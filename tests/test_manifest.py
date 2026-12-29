"""Per-machine transfer manifests.

The signature tests here cover a real gap in the previous implementation: the
verification function existed and the docstring promised it, but no caller ever
passed the public key, so grants were never actually checked on the path that
decided what transferred. ``test_forged_grants_are_ignored_when_an_admin_key_exists``
is the regression test for that.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave import manifest
from drave.errors import UsageError
from drave.layout import Install
from drave.vault import crypto
from drave.vault.layout import VaultPaths


def write_admin_key(install: Install):
    """Publish an admin public key, as a vault would."""
    private_key = crypto.generate_admin_keypair()
    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.admin_public_key.write_text(
        crypto.encode(crypto.public_key_bytes(private_key)) + "\n", encoding="utf-8"
    )
    return private_key


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------
def test_absent_manifest_means_no_restriction(install: Install) -> None:
    """Losing the filter is an inconvenience; losing the backup is not."""
    allowance = manifest.allowance(install, "nobody")

    assert allowance.paths is None
    assert allowance.restricts is False


def test_unparseable_manifest_means_no_restriction(install: Install) -> None:
    install.access_dir.mkdir(parents=True, exist_ok=True)
    (install.access_dir / "broken.yml").write_text("{ not: [valid", encoding="utf-8")

    assert manifest.allowance(install, "broken").paths is None


def test_empty_profile_name_means_no_restriction(install: Install) -> None:
    assert manifest.allowance(install, "").paths is None


def test_granted_and_owned_are_merged_and_deduplicated(install: Install) -> None:
    manifest.save(
        install,
        manifest.Manifest(
            profile="office", granted=["Work/", "Reference"], owned=["Work", "Notes.md"]
        ),
    )

    allowance = manifest.allowance(install, "office")

    # Grants first (sorted on save), then owned, with the duplicate collapsed and
    # the trailing slash normalised away.
    assert allowance.paths == ("Reference", "Work", "Notes.md")


# ---------------------------------------------------------------------------
# Signatures — the regression
# ---------------------------------------------------------------------------
def test_signed_grants_verify(install: Install) -> None:
    private_key = write_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["Work"])
    record.sign(private_key)
    manifest.save(install, record)

    allowance = manifest.allowance(install, "office")

    assert allowance.grants_verified is True
    assert allowance.paths == ("Work",)


def test_forged_grants_are_ignored_when_an_admin_key_exists(install: Install) -> None:
    """A machine must not be able to widen its own grants.

    This is the behaviour the old code documented but never performed: it called
    ``allowed_paths(profile)`` with the signature check defaulted off, so an
    edited manifest was honoured in full.
    """
    private_key = write_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["Work"])
    record.sign(private_key)

    # The machine edits its own manifest, keeping the now-stale signature.
    record.granted = ["Work", "Finance", "Secrets"]
    manifest.save(install, record)

    allowance = manifest.allowance(install, "office")

    assert allowance.grants_verified is False
    assert "Finance" not in (allowance.paths or ())
    assert "Secrets" not in (allowance.paths or ())
    assert any("unsigned or altered" in w for w in allowance.warnings)


def test_unsigned_grants_are_dropped_not_trusted(install: Install) -> None:
    """Fail closed: no signature means no grants, never all grants."""
    write_admin_key(install)
    manifest.save(install, manifest.Manifest(profile="office", granted=["Work"]))

    allowance = manifest.allowance(install, "office")

    assert allowance.grants_verified is False
    assert allowance.paths == ()


def test_owned_survives_a_failed_signature_check(install: Install) -> None:
    """`owned` is deliberately unsigned — a machine already has what it made."""
    write_admin_key(install)
    manifest.save(
        install, manifest.Manifest(profile="office", granted=["Work"], owned=["Mine/"])
    )

    assert manifest.allowance(install, "office").paths == ("Mine",)


def test_grants_are_used_as_written_when_there_is_no_admin_key(install: Install) -> None:
    """No vault means no admin to forge against; report that we did not verify."""
    manifest.save(install, manifest.Manifest(profile="office", granted=["Work"]))

    allowance = manifest.allowance(install, "office")

    assert allowance.paths == ("Work",)
    assert allowance.grants_verified is False


def test_signature_covers_the_profile_name_too(install: Install) -> None:
    """Renaming a profile must not carry another profile's signed grants across."""
    private_key = write_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["Work"])
    record.sign(private_key)

    record.profile = "laptop"
    manifest.save(install, record)

    assert manifest.allowance(install, "laptop").grants_verified is False


def test_signature_is_independent_of_grant_order(install: Install) -> None:
    private_key = write_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["B", "A"])
    record.sign(private_key)

    record.granted = ["A", "B"]
    manifest.save(install, record)

    assert manifest.allowance(install, "office").grants_verified is True


# ---------------------------------------------------------------------------
# Ownership baseline
# ---------------------------------------------------------------------------
def test_first_refresh_takes_a_baseline_and_claims_nothing(install: Install) -> None:
    """The subtle one.

    A machine may hold entries it was never granted — pre-existing data, another
    profile's folders, anything left on disk. Claiming every unlisted name on the
    first run would hand each machine ownership of everything present and quietly
    defeat the manifest.
    """
    (install.root / "Existing").mkdir()
    (install.root / "AlsoHere").mkdir()

    update = manifest.refresh_owned(install, "office")

    assert update.baseline_recorded == 2
    assert update.added == ()
    assert manifest.load(install, "office").owned == []


def test_entries_created_after_the_baseline_are_claimed(install: Install) -> None:
    (install.root / "Existing").mkdir()
    manifest.refresh_owned(install, "office")

    (install.root / "BrandNew").mkdir()
    update = manifest.refresh_owned(install, "office")

    assert update.added == ("BrandNew/",)
    assert "Existing" not in manifest.load(install, "office").owned


def test_internal_and_build_directories_are_never_claimed(install: Install) -> None:
    manifest.refresh_owned(install, "office")
    for name in ("node_modules", "__pycache__", "dist", ".vault"):
        (install.root / name).mkdir(exist_ok=True)

    assert manifest.refresh_owned(install, "office").added == ()


def test_refresh_is_idempotent(install: Install) -> None:
    manifest.refresh_owned(install, "office")
    (install.root / "New").mkdir()
    manifest.refresh_owned(install, "office")

    assert manifest.refresh_owned(install, "office").changed is False


# ---------------------------------------------------------------------------
# Admin edits
# ---------------------------------------------------------------------------
def test_granting_invalidates_the_signature(install: Install) -> None:
    private_key = write_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["Work"])
    record.sign(private_key)
    manifest.save(install, record)

    updated = manifest.grant(install, "office", ["Reference"])

    assert updated.signature == ""
    assert set(updated.granted) == {"Work", "Reference"}


def test_revoking_removes_a_path(install: Install) -> None:
    manifest.save(install, manifest.Manifest(profile="office", granted=["Work", "Reference"]))

    updated = manifest.revoke(install, "office", ["Work"])

    assert updated.granted == ["Reference"]


def test_editing_without_a_profile_is_a_usage_error(install: Install) -> None:
    with pytest.raises(UsageError, match="no profile"):
        manifest.grant(install, "", ["Work"])


def test_editing_with_no_usable_paths_is_a_usage_error(install: Install) -> None:
    with pytest.raises(UsageError, match="no usable paths"):
        manifest.grant(install, "office", ["  ", "/"])


def test_manifests_live_in_the_vault_so_they_travel(install: Install) -> None:
    path = manifest.save(install, manifest.Manifest(profile="office"))

    assert install.vault_dir in Path(path).parents


def test_machine_id_is_stable_and_not_a_secret() -> None:
    assert manifest.machine_id() == manifest.machine_id()
    assert len(manifest.machine_id()) == 16
