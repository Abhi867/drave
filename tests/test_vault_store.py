"""Folder vaults when restic fails.

The vault's destructive steps — wiping plaintext on lock, replacing a repository
on rotate — are only safe if every restic failure stops them. A fake restic that
always succeeds cannot show that, so each test here scripts a failure and checks
that nothing was deleted.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave.console import Console
from drave.errors import ExternalCommandError, VaultStateError
from drave.layout import Install
from drave.vault.keys import GrantedFolder
from drave.vault.service import Session, VaultService
from drave.vault.store import FolderVault
from support import FakeRunner

ONE_SNAPSHOT = '[{"id": "abc", "paths": ["/home/me/Drave/.vault/unlocked/work"]}]'


def _vault(tmp_path: Path, runner: FakeRunner) -> FolderVault:
    repository = tmp_path / "vaults" / "work"
    repository.mkdir(parents=True)
    (repository / "config").write_text("old repository", encoding="utf-8")
    return FolderVault(repository, "old-dek", runner=runner)


# ---------------------------------------------------------------------------
# store / extract
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("returncode", [1, 3])
def test_store_raises_when_the_snapshot_is_incomplete(tmp_path: Path, returncode: int) -> None:
    """Exit 3 is a partial snapshot; the unread files would be lost on wipe."""
    runner = FakeRunner().when("restic", "backup", returncode=returncode)
    with pytest.raises(ExternalCommandError):
        _vault(tmp_path, runner).store(tmp_path)


def test_an_empty_vault_extracts_as_nothing(tmp_path: Path) -> None:
    runner = FakeRunner().when("restic", "snapshots", stdout="[]")
    assert _vault(tmp_path, runner).extract(tmp_path / "out") is False
    assert not runner.ran("restore")


def test_a_failed_restore_is_an_error_not_an_empty_folder(tmp_path: Path) -> None:
    runner = (
        FakeRunner()
        .when("restic", "snapshots", stdout=ONE_SNAPSHOT)
        .when("restic", "restore", returncode=1)
    )
    with pytest.raises(ExternalCommandError):
        _vault(tmp_path, runner).extract(tmp_path / "out")


def test_an_unreadable_snapshot_list_is_an_error(tmp_path: Path) -> None:
    """A wrong password or a held lock must not read as "no snapshots"."""
    runner = FakeRunner().when("restic", "snapshots", returncode=1)
    with pytest.raises(ExternalCommandError):
        _vault(tmp_path, runner).extract(tmp_path / "out")


# ---------------------------------------------------------------------------
# rotate
# ---------------------------------------------------------------------------
def _generation(vault: FolderVault) -> Path:
    return vault.repository_dir.with_name("work@0001")


def test_rotation_keeps_the_vault_when_the_restore_fails(tmp_path: Path) -> None:
    runner = (
        FakeRunner()
        .when("restic", "snapshots", stdout=ONE_SNAPSHOT)
        .when("restic", "restore", returncode=1)
    )
    vault = _vault(tmp_path, runner)

    with pytest.raises(ExternalCommandError):
        vault.rotate("new-dek", _generation(vault))

    assert (vault.repository_dir / "config").read_text(encoding="utf-8") == "old repository"
    assert vault.dek == "old-dek"
    assert sorted(p.name for p in vault.repository_dir.parent.iterdir()) == ["work"]


def test_rotation_keeps_the_vault_when_the_new_snapshot_fails(tmp_path: Path) -> None:
    runner = (
        FakeRunner()
        .when("restic", "snapshots", stdout=ONE_SNAPSHOT)
        .when("restic", "backup", returncode=1)
    )
    vault = _vault(tmp_path, runner)

    with pytest.raises(ExternalCommandError):
        vault.rotate("new-dek", _generation(vault))

    assert (vault.repository_dir / "config").read_text(encoding="utf-8") == "old repository"
    assert vault.dek == "old-dek"
    assert sorted(p.name for p in vault.repository_dir.parent.iterdir()) == ["work"]


def test_rotation_builds_a_new_directory_and_leaves_the_old_one(tmp_path: Path) -> None:
    """Rebuilt in place, the old repository's files would come back on the next pull."""
    runner = FakeRunner().when("restic", "snapshots", stdout=ONE_SNAPSHOT)
    vault = _vault(tmp_path, runner)
    destination = _generation(vault)

    new = vault.rotate("new-dek", destination, scratch=tmp_path / "unlocked")

    assert new.repository_dir == destination and new.dek == "new-dek"
    assert destination.is_dir()
    assert (vault.repository_dir / "config").read_text(encoding="utf-8") == "old repository"
    backup = next(i for i in runner.invocations if "backup" in i.argv)
    assert backup.env["RESTIC_PASSWORD"] == "new-dek"  # noqa: S105 - a test key
    assert backup.env["RESTIC_REPOSITORY"] == str(destination.with_name("work@0001.building"))
    # The plaintext was staged outside the synced vault tree, and wiped.
    assert list((tmp_path / "unlocked").iterdir()) == []

    vault.discard()
    assert not vault.repository_dir.exists()


def test_rotation_refuses_an_existing_destination(tmp_path: Path) -> None:
    vault = _vault(tmp_path, FakeRunner())
    _generation(vault).mkdir()

    with pytest.raises(Exception, match="already exists"):
        vault.rotate("new-dek", _generation(vault))
    assert (vault.repository_dir / "config").is_file()


def test_rotation_moves_the_folder_in_the_policy_before_dropping_the_old_one(
    install: Install, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keystore and policy must both name the new repository before the old goes."""
    from drave.vault import keys
    from drave.vault.policy import Policy

    policy = Policy(drive_id="d", folders={"work": {"vault": "vaults/work"}})
    admin = keys.AdminSession(private_key=None, key=b"", keystore={"work": "old-dek"})  # type: ignore[arg-type]
    svc = VaultService(install, console=console, runner=FakeRunner())
    old_dir = svc.paths.vault_for("work")
    old_dir.mkdir(parents=True)
    (old_dir / "config").write_text("old", encoding="utf-8")

    committed: list[tuple[str, str]] = []
    monkeypatch.setattr(svc, "_open_admin", lambda: (policy, admin))
    monkeypatch.setattr(
        svc, "_commit",
        lambda pol, adm: committed.append((pol.folders["work"]["vault"], adm.keystore["work"])),
    )
    monkeypatch.setattr("drave.vault.service.require_tool", lambda _name: None)
    monkeypatch.setattr(
        FolderVault, "rotate",
        lambda _self, dek, dest, scratch=None: (dest.mkdir(), FolderVault(dest, dek))[1],  # noqa: ARG005
    )
    monkeypatch.setattr(
        FolderVault, "discard",
        lambda self: committed.append(("discarded", self.repository_dir.name)),
    )

    svc.admin_rotate_folder("work")

    moved, new_key = committed[0]
    assert moved.startswith("vaults/work@") and new_key != "old-dek"
    assert committed[1] == ("discarded", "work")


# ---------------------------------------------------------------------------
# lock / unlock
# ---------------------------------------------------------------------------
@pytest.fixture
def service(
    install: Install, console: Console, monkeypatch: pytest.MonkeyPatch
) -> VaultService:
    svc = VaultService(install, console=console, runner=FakeRunner())
    bundle = {"work": GrantedFolder(dek="dek", mode="rw")}
    monkeypatch.setattr(svc, "_load_policy", lambda: None)
    monkeypatch.setattr(svc, "_authenticate", lambda _policy, _profile: ("me", b"", bundle))
    svc.paths.root.mkdir(parents=True, exist_ok=True)
    return svc


def test_lock_keeps_the_plaintext_when_re_encryption_fails(service: VaultService) -> None:
    service.runner = FakeRunner().when("restic", "backup", returncode=1)
    edited = service.paths.unlocked_dir / "work" / "notes.txt"
    edited.parent.mkdir(parents=True)
    edited.write_text("unsaved edit", encoding="utf-8")
    service._write_session(Session(profile="me", folders=("work",), modes={"work": "rw"}))

    with pytest.raises(VaultStateError, match="nothing was wiped"):
        service.lock()

    assert edited.read_text(encoding="utf-8") == "unsaved edit"
    assert service.current_session() is not None


def test_a_failed_unlock_leaves_no_plaintext_behind(service: VaultService) -> None:
    service.runner = (
        FakeRunner()
        .when("restic", "snapshots", stdout=ONE_SNAPSHOT)
        .when("restic", "restore", returncode=1)
    )
    repository = service.paths.vault_for("work")
    repository.mkdir(parents=True)
    (repository / "config").write_text("", encoding="utf-8")

    with pytest.raises(ExternalCommandError):
        service.unlock()

    assert not service.paths.unlocked_dir.exists()
    assert service.current_session() is None
