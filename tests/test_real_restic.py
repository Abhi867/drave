"""Folder vaults against the real restic binary.

The rest of the suite uses a fake runner, which cannot show what restic itself
does with a repository. The rotation bug this file guards against only exists in
restic's behaviour: a repository rebuilt in place, with the old files brought
back by a never-delete pull, refuses to restore ("ciphertext verification
failed"). Skipped when restic is not installed, so the suite still runs anywhere.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from drave.errors import ExternalCommandError
from drave.processes import SubprocessRunner
from drave.vault.layout import VaultPaths
from drave.vault.store import FolderVault

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")


def test_a_rotated_vault_still_opens_after_the_old_files_come_back(tmp_path: Path) -> None:
    paths = VaultPaths(tmp_path / ".vault")
    source = tmp_path / "plain"
    source.mkdir()
    (source / "notes.txt").write_text("before rotation", encoding="utf-8")

    old = FolderVault(paths.vault_for("Work"), "old-key", runner=SubprocessRunner())
    old.initialise()
    old.store(source)
    remote = tmp_path / "remote-copy"
    shutil.copytree(old.repository_dir, remote)  # what the remote still holds

    new = old.rotate("new-key", paths.new_generation("Work"), scratch=tmp_path / "unlocked")
    old.discard()
    # The next pull: sync never deletes, so the old repository comes back.
    shutil.copytree(remote, old.repository_dir)

    out = tmp_path / "out" / "Work"
    out.parent.mkdir()
    assert new.extract(out) is True
    assert (out / "notes.txt").read_text(encoding="utf-8") == "before rotation"
    # The new repository is not readable with the revoked key.
    with pytest.raises(ExternalCommandError):
        FolderVault(new.repository_dir, "old-key").has_snapshot()
    # The plaintext staged for the rotation is gone.
    assert not list((tmp_path / "unlocked").iterdir())


def test_a_vault_holding_one_folder_keeps_that_level(tmp_path: Path) -> None:
    """Descending through single-child directories used to drop 'Docs/' here."""
    source = tmp_path / "plain"
    (source / "Docs").mkdir(parents=True)
    (source / "Docs" / "a.txt").write_text("a", encoding="utf-8")
    vault = FolderVault(tmp_path / "repo", "key", runner=SubprocessRunner())
    vault.initialise()
    vault.store(source)

    out = tmp_path / "out" / "Work"
    out.parent.mkdir()
    vault.extract(out)

    assert (out / "Docs" / "a.txt").read_text(encoding="utf-8") == "a"
