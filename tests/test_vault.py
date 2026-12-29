"""The vault: primitives, policy signing, keybundles and the audit chain.

The previous codebase had **no tests at all** for this code, which was both the
highest-risk and the least-covered part of the project. These cover the
properties that matter: a wrong password cannot open anything, an altered policy
is refused, a profile without a key genuinely cannot read a folder, and an edited
audit log is detectable.

Nothing here shells out to restic — that is covered separately. These are the
pure-crypto and file-format guarantees.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave.errors import AuthenticationError, ConfigurationError, IntegrityError
from drave.vault import crypto, keys
from drave.vault import policy as policy_module
from drave.vault.audit import AuditLog
from drave.vault.layout import VaultPaths


@pytest.fixture
def paths(tmp_path: Path) -> VaultPaths:
    vault = VaultPaths(tmp_path / "vault")
    vault.ensure_skeleton()
    return vault


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------
def test_derived_key_is_deterministic_for_a_salt() -> None:
    salt = crypto.new_salt()

    assert crypto.derive_key("hunter2", salt) == crypto.derive_key("hunter2", salt)


def test_same_password_with_a_different_salt_gives_a_different_key() -> None:
    """Salting is what stops one cracked password opening every profile."""
    assert crypto.derive_key("pw", crypto.new_salt()) != crypto.derive_key(
        "pw", crypto.new_salt()
    )


def test_round_trip_encryption() -> None:
    key = crypto.derive_key("pw", crypto.new_salt())

    assert crypto.decrypt(key, crypto.encrypt(key, b"secret")) == b"secret"


def test_wrong_key_is_reported_as_a_wrong_password() -> None:
    salt = crypto.new_salt()
    token = crypto.encrypt(crypto.derive_key("right", salt), b"secret")

    with pytest.raises(AuthenticationError, match="wrong password"):
        crypto.decrypt(crypto.derive_key("wrong", salt), token)


def test_tampered_ciphertext_is_rejected() -> None:
    """Fernet is authenticated, so a flipped byte fails rather than decoding to junk."""
    key = crypto.derive_key("pw", crypto.new_salt())
    token = bytearray(crypto.encrypt(key, b"secret"))
    token[-1] ^= 0x01

    with pytest.raises(AuthenticationError):
        crypto.decrypt(key, bytes(token))


def test_verifier_is_domain_separated_by_drive() -> None:
    """A verifier copied between two vaults must not validate."""
    key = crypto.derive_key("pw", crypto.new_salt())

    assert crypto.verifier(key, "drive-a") != crypto.verifier(key, "drive-b")


def test_check_password_accepts_only_the_right_key() -> None:
    salt = crypto.new_salt()
    right = crypto.derive_key("right", salt)
    expected = crypto.verifier(right, "drive")

    assert crypto.check_password(right, "drive", expected) is True
    assert crypto.check_password(crypto.derive_key("wrong", salt), "drive", expected) is False


def test_data_keys_are_unique_and_long() -> None:
    generated = {crypto.new_data_key() for _ in range(50)}

    assert len(generated) == 50
    assert all(len(key) == 64 for key in generated)  # 32 bytes as hex


def test_admin_keypair_round_trips_through_raw_bytes() -> None:
    """No `__import__` fallback needed; the version floor guarantees these APIs."""
    private_key = crypto.generate_admin_keypair()
    raw = crypto.private_key_bytes(private_key)
    reloaded = crypto.load_private_key(raw)

    signature = reloaded.sign(b"payload")
    crypto.load_public_key(crypto.public_key_bytes(private_key)).verify(signature, b"payload")


# ---------------------------------------------------------------------------
# Admin identity and keystore
# ---------------------------------------------------------------------------
def test_admin_identity_round_trip(paths: VaultPaths) -> None:
    created = keys.create_admin_identity(paths, "admin-pw")
    created.keystore["Work"] = crypto.new_data_key()
    keys.save_keystore(paths, created.key, created.keystore)

    reopened = keys.open_admin_identity(paths, "admin-pw")

    assert reopened.keystore == created.keystore


def test_wrong_admin_password_cannot_open_the_identity(paths: VaultPaths) -> None:
    keys.create_admin_identity(paths, "admin-pw")

    with pytest.raises(AuthenticationError):
        keys.open_admin_identity(paths, "not-it")


def test_missing_admin_key_explains_that_this_is_not_the_admin_machine(
    paths: VaultPaths,
) -> None:
    with pytest.raises(ConfigurationError) as caught:
        keys.open_admin_identity(paths, "whatever")

    assert "admin" in (caught.value.hint or "").lower()


def test_admin_private_key_is_not_stored_in_the_clear(paths: VaultPaths) -> None:
    keys.create_admin_identity(paths, "admin-pw")

    blob = paths.admin_private_key.read_text(encoding="utf-8")

    assert "salt" in blob
    # A Fernet token, not raw key material.
    assert blob.count("gAAAAA") == 1


# ---------------------------------------------------------------------------
# Profile keybundles — the actual access boundary
# ---------------------------------------------------------------------------
def test_keybundle_round_trip(paths: VaultPaths) -> None:
    profile_key = crypto.derive_key("profile-pw", crypto.new_salt())
    bundle = {"Work": keys.GrantedFolder(dek="deadbeef", mode="rw")}

    keys.save_keybundle(paths, "office", profile_key, bundle)

    assert keys.load_keybundle(paths, "office", profile_key) == bundle


def test_a_profile_without_the_key_cannot_read_the_bundle(paths: VaultPaths) -> None:
    """The whole scheme in one assertion: no key, no access."""
    salt = crypto.new_salt()
    keys.save_keybundle(
        paths,
        "office",
        crypto.derive_key("right", salt),
        {"Work": keys.GrantedFolder(dek="secret-dek", mode="ro")},
    )

    with pytest.raises(AuthenticationError):
        keys.load_keybundle(paths, "office", crypto.derive_key("wrong", salt))


def test_missing_keybundle_is_an_empty_grant_set(paths: VaultPaths) -> None:
    """A profile with nothing granted should read as 'nothing to open'."""
    key = crypto.derive_key("pw", crypto.new_salt())

    assert keys.load_keybundle(paths, "never-created", key) == {}


def test_the_dek_never_appears_in_plaintext_on_disk(paths: VaultPaths) -> None:
    dek = crypto.new_data_key()
    profile_key = crypto.derive_key("pw", crypto.new_salt())

    path = keys.save_keybundle(
        paths, "office", profile_key, {"Work": keys.GrantedFolder(dek=dek, mode="ro")}
    )

    assert dek.encode() not in path.read_bytes()


def test_writable_flag_reflects_the_mode() -> None:
    assert keys.GrantedFolder(dek="x", mode="rw").writable is True
    assert keys.GrantedFolder(dek="x", mode="ro").writable is False


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------
def _signed_policy(paths: VaultPaths) -> tuple[policy_module.Policy, object]:
    admin = keys.create_admin_identity(paths, "admin-pw")
    policy = policy_module.Policy(drive_id=crypto.new_drive_id())
    policy.folders["Work"] = {"vault": "vaults/Work"}
    policy_module.save_signed(paths, policy, admin.private_key)
    return policy, admin.private_key


def test_signed_policy_loads(paths: VaultPaths) -> None:
    original, _ = _signed_policy(paths)

    loaded = policy_module.load(paths)

    assert loaded.drive_id == original.drive_id
    assert "Work" in loaded.folders


def test_altered_policy_is_refused(paths: VaultPaths) -> None:
    """Tamper evidence: an edit outside the admin tool stops the tool cold."""
    _signed_policy(paths)
    text = paths.policy.read_text(encoding="utf-8")
    paths.policy.write_text(text.replace("Work", "Wxrk"), encoding="utf-8")

    with pytest.raises(IntegrityError, match="INVALID"):
        policy_module.load(paths)


def test_unsigned_policy_is_refused(paths: VaultPaths) -> None:
    policy = policy_module.Policy(drive_id="abc")
    policy_module.save(paths, policy)

    with pytest.raises(IntegrityError, match="not signed"):
        policy_module.load(paths)


def test_canonical_bytes_ignore_key_order(paths: VaultPaths) -> None:
    """Signing over a formatting-sensitive encoding would break on a serialiser change."""
    a = policy_module.Policy(drive_id="x", folders={"A": {}, "B": {}})
    b = policy_module.Policy(drive_id="x", folders={"B": {}, "A": {}})

    assert a.canonical_bytes() == b.canonical_bytes()


def test_a_newer_policy_version_is_refused_with_an_upgrade_hint(paths: VaultPaths) -> None:
    _policy, private_key = _signed_policy(paths)
    future = policy_module.Policy(drive_id="x", version=policy_module.POLICY_VERSION + 1)
    policy_module.save_signed(paths, future, private_key)

    with pytest.raises(ConfigurationError) as caught:
        policy_module.load(paths)

    assert "Upgrade" in (caught.value.hint or "")


def test_missing_policy_points_at_admin_init(paths: VaultPaths) -> None:
    with pytest.raises(ConfigurationError) as caught:
        policy_module.load(paths)

    assert "admin init" in (caught.value.hint or "")


def test_unknown_profile_and_folder_are_reported(paths: VaultPaths) -> None:
    policy = policy_module.Policy(drive_id="x")

    with pytest.raises(ConfigurationError, match="unknown profile"):
        policy.require_profile("ghost")
    with pytest.raises(ConfigurationError, match="unknown folder"):
        policy.require_folder("ghost")


def test_hostname_hint_selects_a_profile_but_grants_nothing() -> None:
    policy = policy_module.Policy(drive_id="x")
    policy.profiles["office"] = policy_module.ProfileRecord(
        salt="", verifier="", device_hint="office-desktop"
    )

    assert policy.profile_for_hostname("office-desktop") == "office"
    assert policy.profile_for_hostname("someone-else") is None


# ---------------------------------------------------------------------------
# Audit chain
# ---------------------------------------------------------------------------
def test_chain_verifies_after_appends(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "log.jsonl")
    log.record("AUTH_OK", profile="office")
    log.record("ACCESS", profile="office", folder="Work")

    assert log.verify() == 2


def test_empty_log_verifies(tmp_path: Path) -> None:
    assert AuditLog(tmp_path / "log.jsonl").verify() == 0


def test_a_deleted_middle_entry_breaks_the_chain(tmp_path: Path) -> None:
    """What the chain is for: quietly removing one line is detectable."""
    path = tmp_path / "log.jsonl"
    log = AuditLog(path)
    for index in range(4):
        log.record("EVENT", index=index)

    lines = path.read_text(encoding="utf-8").splitlines()
    del lines[2]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(IntegrityError, match="breaks at entry"):
        log.verify()


def test_an_edited_entry_breaks_the_chain(tmp_path: Path) -> None:
    path = tmp_path / "log.jsonl"
    log = AuditLog(path)
    log.record("AUTH_OK", profile="office")
    log.record("ACCESS", profile="office")

    text = path.read_text(encoding="utf-8").replace("office", "admin_", 1)
    path.write_text(text, encoding="utf-8")

    with pytest.raises(IntegrityError):
        log.verify()


def test_truncation_is_not_detected_and_that_is_documented(tmp_path: Path) -> None:
    """An honest limit.

    Removing entries from the *end* leaves a self-consistent prefix. Detecting
    that needs the head hash published somewhere the writer cannot reach, which
    Drave does not do. The docstring says so; this test stops the claim from
    silently growing.
    """
    path = tmp_path / "log.jsonl"
    log = AuditLog(path)
    for index in range(4):
        log.record("EVENT", index=index)

    lines = path.read_text(encoding="utf-8").splitlines()[:2]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert log.verify() == 2


def test_recording_never_raises_on_an_unwritable_path(tmp_path: Path) -> None:
    """An audit log that can abort the operation it records is a lockout risk."""
    log = AuditLog(tmp_path / "file-not-dir" / "log.jsonl")
    (tmp_path / "file-not-dir").write_text("in the way", encoding="utf-8")

    log.record("EVENT")  # must not raise


def test_tail_returns_the_most_recent_entries(tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "log.jsonl")
    for index in range(10):
        log.record("EVENT", index=index)

    tail = log.tail(3)

    assert [entry["index"] for entry in tail] == [7, 8, 9]
