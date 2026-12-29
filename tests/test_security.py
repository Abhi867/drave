"""The hardening fixes: names, the pinned admin key, private files, the scheduler.

Each test here pins down one way an attacker with the storage token, or another
account on the machine, could otherwise get further than the design intends.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

from drave import manifest, scheduler, trust
from drave.errors import DraveError, IntegrityError, UsageError
from drave.fsutil import write_private
from drave.layout import Install
from drave.names import folder_name, profile_name
from drave.vault import crypto, keys
from drave.vault import policy as policy_module
from drave.vault.audit import AuditTrail
from drave.vault.layout import VaultPaths
from support import FakeRunner


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["Work", "Work/Client A", "tax-2025", "a.b_c"])
def test_ordinary_folder_names_are_accepted(name: str) -> None:
    assert folder_name(name) == name


@pytest.mark.parametrize(
    "name", ["..", "../x", "Work/../..", ".hidden", "C:", "a__b", "", "trailing.", "/"]
)
def test_folder_names_that_could_leave_the_vault_are_refused(name: str) -> None:
    with pytest.raises(UsageError):
        folder_name(name)


@pytest.mark.parametrize("name", ["..", "../pc", "pc 2", "pc/2", ".", ""])
def test_unsafe_profile_names_are_refused(name: str) -> None:
    with pytest.raises(UsageError):
        profile_name(name)


def test_a_repository_path_outside_the_vault_is_refused(tmp_path: Path) -> None:
    paths = VaultPaths(tmp_path / "vault")
    for escape in ("vaults/../../home", "../outside", "vaults/a/b", "vaults/.."):
        with pytest.raises(IntegrityError):
            paths.repository("Work", {"vault": escape})
    assert paths.repository("Work", {"vault": "vaults/Work@01"}).name == "Work@01"


def test_a_signed_policy_with_an_unsafe_name_is_still_refused(tmp_path: Path) -> None:
    paths = VaultPaths(tmp_path / "vault")
    paths.ensure_skeleton()
    admin = keys.create_admin_identity(paths, "pw")
    policy = policy_module.Policy(drive_id=crypto.new_drive_id())
    policy.folders["../../etc"] = {"vault": "vaults/x"}
    policy_module.save_signed(paths, policy, admin.private_key)

    with pytest.raises(IntegrityError, match="unsafe"):
        policy_module.load(paths)


def test_manifest_paths_refuse_an_unsafe_profile(install: Install) -> None:
    with pytest.raises(UsageError):
        manifest.manifest_path(install, "../../escape")
    assert manifest.load(install, "../../escape") is None


# ---------------------------------------------------------------------------
# The pinned admin key
# ---------------------------------------------------------------------------
def _vault_with_admin(tmp_path: Path) -> tuple[VaultPaths, keys.AdminSession]:
    paths = VaultPaths(tmp_path / "vault", pin=tmp_path / "pin")
    paths.ensure_skeleton()
    admin = keys.create_admin_identity(paths, "pw")
    policy_module.save_signed(
        paths, policy_module.Policy(drive_id=crypto.new_drive_id()), admin.private_key
    )
    return paths, admin


def test_the_first_verified_key_is_pinned_and_a_swapped_one_refused(tmp_path: Path) -> None:
    """A re-signed policy under a new key passes the signature check; the pin stops it."""
    paths, _admin = _vault_with_admin(tmp_path)
    policy_module.load(paths)
    assert trust.pinned(paths.pin) is not None

    # Someone with the storage token replaces admin.pub and re-signs with their key.
    forger = crypto.generate_admin_keypair()
    paths.admin_public_key.write_text(
        crypto.encode(crypto.public_key_bytes(forger)) + "\n", encoding="utf-8"
    )
    policy_module.sign(paths, policy_module.load(paths, verify=False), forger)

    with pytest.raises(IntegrityError, match="admin key changed"):
        policy_module.load(paths)


def _publish_admin_key(install: Install):
    private_key = crypto.generate_admin_keypair()
    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.admin_public_key.write_text(
        crypto.encode(crypto.public_key_bytes(private_key)) + "\n", encoding="utf-8"
    )
    return private_key


def test_signed_grants_pin_the_key_and_a_swapped_key_drops_them(install: Install) -> None:
    key = _publish_admin_key(install)
    record = manifest.Manifest(profile="office", granted=["Work"])
    record.sign(key)
    manifest.save(install, record)

    assert manifest.allowance(install, "office").grants_verified
    assert install.admin_pin_path.is_file()

    forger = _publish_admin_key(install)
    record.sign(forger)
    manifest.save(install, record)
    allowance = manifest.allowance(install, "office")

    assert not allowance.grants_verified
    assert allowance.paths == ()
    assert any("differs" in w for w in allowance.warnings)


def test_a_deleted_admin_key_beside_a_policy_drops_the_grants(install: Install) -> None:
    """Deleting admin.pub used to mean 'no admin', so grants were used unchecked."""
    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.policy.write_text("version: 1\n", encoding="utf-8")
    manifest.save(install, manifest.Manifest(profile="office", granted=["Everything"]))

    allowance = manifest.allowance(install, "office")

    assert allowance.paths == ()
    assert any("missing" in w for w in allowance.warnings)


# ---------------------------------------------------------------------------
# Private files
# ---------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX permission bits")
def test_keys_are_created_readable_only_by_their_owner(tmp_path: Path) -> None:
    paths = VaultPaths(tmp_path / "vault")
    paths.ensure_skeleton()
    keys.create_admin_identity(paths, "pw")
    keys.save_keybundle(paths, "pc2", crypto.derive_key("p", crypto.new_salt()), {})

    for path in (paths.admin_private_key, paths.admin_keystore, paths.keybundle_for("pc2")):
        assert path.stat().st_mode & 0o077 == 0, path


@pytest.mark.skipif(sys.platform.startswith("win"), reason="POSIX permission bits")
def test_write_private_tightens_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "secret"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)

    write_private(target, "new")

    assert target.read_text(encoding="utf-8") == "new"
    assert target.stat().st_mode & 0o077 == 0


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ['x" & calc.exe & "', "100%", "a|b", "a^b"])
def test_windows_refuses_a_root_cmd_would_parse_as_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    from drave.config import Settings

    install = Install(root=tmp_path / bad, settings=Settings())
    runner = FakeRunner()

    with pytest.raises(DraveError, match="cannot carry safely"):
        scheduler.WindowsTaskScheduler(install, runner).register("23:17")
    assert not runner.ran("schtasks")


def test_cron_and_launchd_carry_a_path_that_finds_the_tools(
    install: Install, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """cron and launchd start with /usr/bin:/bin, which misses Homebrew."""
    tools = tmp_path / "opt" / "bin"
    monkeypatch.setattr(
        "drave.scheduler.shutil.which",
        lambda name: str(tools / name) if name in ("rclone", "restic") else None,
    )
    runner = FakeRunner().when("crontab", "-l", stdout="")
    scheduler.CronScheduler(install, runner).register("23:17")
    written = next(i.stdin for i in runner.invocations if i.argv[:2] == ["crontab", "-"])

    assert "PATH=" in written and str(tools.resolve()) in written

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    launchd = scheduler.LaunchdScheduler(install, FakeRunner())
    launchd.register("23:17")
    import plistlib

    plist = plistlib.loads(launchd.plist_path.read_bytes())
    assert str(tools.resolve()) in plist["EnvironmentVariables"]["PATH"]


def test_the_network_probe_tries_the_next_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """A network that blocks 1.1.1.1 used to skip the backup every night."""
    tried: list[str] = []

    class Connected:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def connect(address, timeout=None):
        tried.append(address[0])
        if address[0] == "1.1.1.1":
            raise OSError("blocked")
        return Connected()

    monkeypatch.setattr(socket, "create_connection", connect)

    assert scheduler.network_reachable() is True
    assert tried == ["1.1.1.1", "8.8.8.8"]


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------
def test_each_machine_appends_to_its_own_audit_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One shared file synced newer-wins lost the other machine's entries."""
    trail = AuditTrail(tmp_path / "audit")
    monkeypatch.setattr("drave.vault.audit.platform.node", lambda: "desk")
    trail.record("UNLOCK")
    monkeypatch.setattr("drave.vault.audit.platform.node", lambda: "laptop")
    trail.record("LOCK")
    trail.record("UNLOCK")

    assert sorted(p.name for p in (tmp_path / "audit").iterdir()) == [
        "desk.jsonl",
        "laptop.jsonl",
    ]
    assert trail.verify() == 3
    assert [r["event"] for r in trail.tail(10)] == ["UNLOCK", "LOCK", "UNLOCK"]


def test_an_edited_machine_log_names_the_file(tmp_path: Path, monkeypatch) -> None:
    trail = AuditTrail(tmp_path / "audit")
    monkeypatch.setattr("drave.vault.audit.platform.node", lambda: "desk")
    trail.record("A")
    trail.record("B")
    log = tmp_path / "audit" / "desk.jsonl"
    log.write_text(log.read_text(encoding="utf-8").splitlines()[1] + "\n", encoding="utf-8")

    with pytest.raises(IntegrityError, match=r"desk.jsonl"):
        trail.verify()


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        (r"C:\Users\me\Drave", "abc:/C/Users/me/Drave"),
        ("D:\\", "abc:/D"),
        ("/home/me/Drave/", "abc:/home/me/Drave"),
        (r"/home/me/odd\name", r"abc:/home/me/odd\name"),
    ],
)
def test_snapshot_subfolder_names_the_folder_inside_the_snapshot(
    recorded: str, expected: str
) -> None:
    from drave.processes import snapshot_subfolder

    assert snapshot_subfolder("abc", recorded) == expected
