"""One encrypted folder vault.

Each shareable folder is its own restic repository whose password is that
folder's DEK. Using restic rather than encrypting files individually buys three
things for free: the repository is encrypted and authenticated, contents are
deduplicated, and every lock/unlock cycle leaves a restorable history of the
folder rather than only its latest state.

Rotation is the interesting operation, and its cost is inherent: re-keying means
decrypting with the old DEK and re-encrypting under a new one, so the whole
folder is rewritten. That is why revocation does not rotate by default — the
admin should decide when to pay it. Rotation also carries over only the latest
snapshot: the folder's earlier history stays in the old repository, and is gone
once that is deleted.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from drave.errors import DraveError
from drave.fsutil import secure_wipe
from drave.processes import Restic, Runner, SubprocessRunner, snapshot_subfolder

#: Tag on snapshots inside a folder vault, to distinguish them from the
#: whole-root revision history that lives in a different repository entirely.
VAULT_TAG = "drave-vault"


@dataclass
class FolderVault:
    """The restic repository holding one folder's ciphertext."""

    repository_dir: Path
    dek: str
    runner: Runner = field(default_factory=SubprocessRunner)

    def _restic(self, dek: str | None = None) -> Restic:
        return Restic(
            repository=str(self.repository_dir),
            password=dek or self.dek,
            runner=self.runner,
        )

    # -- lifecycle ---------------------------------------------------------
    @property
    def exists(self) -> bool:
        return (self.repository_dir / "config").is_file()

    def initialise(self) -> None:
        self.repository_dir.mkdir(parents=True, exist_ok=True)
        self._restic().run("init")

    def store(self, source: Path) -> None:
        """Snapshot *source* into the vault.

        Strict on purpose: callers delete the plaintext once this returns, so a
        partial snapshot (restic's exit 3, some files unreadable) must fail here
        rather than let those files be wiped.
        """
        self._restic().run(
            "backup", str(source), "--tag", VAULT_TAG,
            hint="Nothing was deleted; the plaintext is still in place.",
        )

    def has_snapshot(self, dek: str | None = None) -> bool:
        """Whether the vault holds any snapshot.

        Asked explicitly rather than inferred from a failed restore, because a
        restore can also fail for a lock, a bad password or a corrupt pack, and
        reading any of those as "empty" is how a folder gets thrown away.
        """
        result = self._restic(dek).run("snapshots", "--json", capture=True)
        try:
            return bool(json.loads(result.stdout or "[]"))
        except json.JSONDecodeError as exc:
            raise DraveError(
                f"could not read the snapshot list of {self.repository_dir}"
            ) from exc

    def extract(self, destination: Path) -> bool:
        """Restore the latest snapshot so *destination* holds the folder contents.

        Returns ``False`` for a vault with no snapshot yet, which is a legitimate
        state — a folder created but never written to. Callers present that as an
        empty folder rather than an error. Any other failure raises.
        """
        if not self.has_snapshot():
            return False
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="drave-vault-", dir=destination.parent))
        try:
            self._restore_contents(staging)
            if destination.exists():
                shutil.rmtree(destination, ignore_errors=True)
            try:
                staging.rename(destination)
            except OSError as exc:
                raise DraveError(
                    f"could not stage vault contents at {destination}: {exc}"
                ) from exc
            return True
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _restore_contents(self, target: Path) -> None:
        """Write the latest snapshot's folder contents directly into *target*.

        Each machine snapshots the folder from its own path (its own
        ``unlocked/`` directory), so the subfolder is read from the snapshot
        rather than assumed.
        """
        result = self._restic().run("snapshots", "latest", "--json", capture=True)
        try:
            latest = json.loads(result.stdout or "[]")[0]
            (recorded,) = latest["paths"]
            name = snapshot_subfolder(str(latest["id"]), str(recorded))
        except (ValueError, IndexError, KeyError, TypeError) as exc:
            raise DraveError(
                f"could not read the latest snapshot of {self.repository_dir}"
            ) from exc
        self._restic().run("restore", name, "--target", str(target))

    def rotate(
        self, new_dek: str, destination: Path, *, scratch: Path | None = None
    ) -> FolderVault:
        """Re-key the vault into *destination*: extract under the old DEK, rebuild
        under the new one. Returns the new vault.

        The new repository goes in a directory of its own, never over the old
        one. Sync never deletes, so files of a repository rebuilt in place would
        come back from the remote on the next pull and sit beside the new ones,
        and restic refuses a repository holding snapshots it cannot decrypt.

        It is built under ``<destination>.building`` (which never syncs) and
        renamed into place only once its snapshot succeeded, so any failure
        leaves this vault exactly as it was. This vault is not touched at all:
        until the caller has saved *new_dek* and pointed the policy at
        *destination*, it is the only repository any saved key opens. The caller
        removes it with :meth:`discard` afterwards.

        The plaintext exists on disk in a temporary directory for the duration,
        under *scratch* (the vault's never-synced ``unlocked/`` area, when called
        from the service), and is wiped afterwards. It stays inside the vault
        tree so it inherits whatever disk encryption the vault sits on rather
        than landing in a world-readable ``/tmp``.
        """
        parent = destination.parent
        parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise DraveError(f"{destination} already exists; refusing to rotate into it.")
        building = destination.with_name(destination.name + ".building")
        shutil.rmtree(building, ignore_errors=True)
        scratch = scratch or parent
        scratch.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="drave-rotate-", dir=scratch))
        try:
            had_content = self.has_snapshot()
            if had_content:
                self._restore_contents(staging)
            new = FolderVault(building, new_dek, runner=self.runner)
            new.initialise()
            if had_content:
                new.store(staging)
            building.rename(destination)
        except BaseException:
            shutil.rmtree(building, ignore_errors=True)
            raise
        finally:
            secure_wipe(staging)
        return FolderVault(destination, new_dek, runner=self.runner)

    def discard(self) -> None:
        """Delete this repository, once a rotation no longer needs it."""
        shutil.rmtree(self.repository_dir, ignore_errors=True)
