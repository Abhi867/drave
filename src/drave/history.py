"""Encrypted, deduplicated revision history, backed by restic.

Why restic rather than git
--------------------------
The obvious instinct is to put the synced folder in git and let history come for
free. That fails on all four axes that matter here:

* **Encryption.** A git repository on cloud storage is plaintext to whoever
  holds the storage. A restic repository is encrypted at rest, so the provider
  holds ciphertext.
* **Binaries.** Personal folders are largely PDFs, images and archives. git
  stores a full compressed copy of every version; restic deduplicates at the
  chunk level, so an edited 200 MB file costs the changed chunks.
* **Corruption risk.** Copying a live ``.git`` directory through a
  newer-wins / never-delete file sync can interleave objects written on two
  machines and leave an unusable repository. This is why the sync filter
  excludes ``.git`` outright — history is restic's job, not the file sync's.
* **Restorability.** Every restic snapshot is an independent, complete,
  restorable state, so "roll back to Tuesday" needs no replay.

restic reaches the same cloud remote through rclone, so it inherits the OAuth
token that is already configured and adds no second credential to manage.

The password
------------
The repository is shared by every machine, so it is encrypted with one password
stored per-machine outside the synced tree. **Without it the backups cannot be
decrypted.** The first machine generates a random one and says so loudly; a
later machine that finds an existing repository prompts for it and verifies it
against the live repository before saving, because a wrong password written to
disk fails confusingly much later instead of immediately.
"""

from __future__ import annotations

import base64
import json
import os
import platform
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from drave import ignores
from drave.console import Console, stdin_is_interactive
from drave.console import console as default_console
from drave.errors import AuthenticationError, ConfigurationError, DraveError
from drave.fsutil import write_private
from drave.layout import Install
from drave.processes import Restic, Runner, SubprocessRunner, require_tool, snapshot_subfolder

#: Tag applied to every snapshot Drave makes, so ``restic snapshots`` can be
#: filtered even if the same repository is shared with other tooling.
SNAPSHOT_TAG = "drave"

#: Retention for ``drave prune``. Generous on purpose: storage is deduplicated,
#: so keeping more history costs far less than the one time you needed it.
KEEP_POLICY = ("--keep-daily", "7", "--keep-weekly", "8", "--keep-monthly", "12")


def _generate_password() -> str:
    """A 192-bit URL-safe password. Long enough that nobody tries to memorise it."""
    return base64.urlsafe_b64encode(secrets.token_bytes(24)).decode("ascii").rstrip("=")


@dataclass
class RevisionStore:
    """The restic repository for one Drave root."""

    install: Install
    runner: Runner = field(default_factory=SubprocessRunner)
    console: Console = field(default_factory=lambda: default_console)
    #: Whether we may prompt. False for scheduled runs, which have no terminal.
    interactive: bool | None = None

    def __post_init__(self) -> None:
        if self.interactive is None:
            self.interactive = stdin_is_interactive()

    # -- plumbing ----------------------------------------------------------
    @property
    def repository(self) -> str:
        return self.install.settings.revision_repository

    @property
    def password_path(self) -> Path:
        return self.install.revision_password_path

    def _restic(self) -> Restic:
        return Restic(
            repository=self.repository,
            password_file=self.password_path,
            runner=self.runner,
        )

    def require_tools(self) -> None:
        require_tool("restic")
        # restic reaches the remote *through* rclone, so a missing rclone shows
        # up as an opaque backend error rather than a missing dependency.
        require_tool("rclone")

    # -- repository state --------------------------------------------------
    def exists_remotely(self) -> bool:
        """Whether a repository is already on the remote.

        Checked with rclone rather than restic because it must work *before* we
        have a password — that is the whole point of the check.
        """
        from drave.processes import Rclone

        remote = self.install.settings.remote_name
        path = self.install.settings.revision_repo_path
        return Rclone(runner=self.runner).path_exists(f"{remote}:{path}/config")

    def can_open(self) -> bool:
        """Whether the local password actually opens the repository."""
        if not self.password_path.is_file():
            return False
        return self._restic().can_open()

    def has_password(self) -> bool:
        return self.password_path.is_file()

    # -- password management -----------------------------------------------
    def _write_password(self, secret: str) -> None:
        # Created private rather than tightened afterwards. Windows ACLs do not
        # map onto POSIX modes; the state directory is user-scoped there.
        write_private(self.password_path, secret + "\n")

    def _prompt_for_existing_password(self) -> None:
        """Ask for the password of a repository that already exists.

        Verified against the live repository before it is kept, and a failed
        attempt is removed from disk immediately — a stored wrong password would
        turn every later command into a confusing failure.
        """
        import getpass

        self.console.step("This machine needs the password for the existing repository")
        self.console.plain(
            "Find it in your password manager, or in this file on a machine that "
            "already works:"
        )
        self.console.detail(str(self.password_path))

        for remaining in (2, 1, 0):
            try:
                secret = getpass.getpass("Repository password (hidden): ").strip()
            except (EOFError, KeyboardInterrupt):
                self.console.plain("")
                raise AuthenticationError(
                    "no password entered.",
                    hint=(
                        f"Copy the password file to {self.password_path}, "
                        "then run: drave init"
                    ),
                ) from None
            if not secret:
                self.console.warn("nothing entered")
                continue

            self._write_password(secret)
            if self._restic().can_open():
                self.console.ok("Password verified against the repository.")
                return
            self.password_path.unlink(missing_ok=True)
            if remaining:
                self.console.warn(
                    f"that password does not open it; {remaining} attempt(s) left"
                )

        raise AuthenticationError(
            "could not verify the password after 3 attempts.",
            hint=f"Copy the password file from a working machine to {self.password_path}",
        )

    def ensure_ready(self) -> None:
        """Guarantee a password file and an initialised repository exist."""
        self.require_tools()
        remote_exists = self.exists_remotely()

        generated = False
        if not self.password_path.is_file():
            if remote_exists:
                if not self.interactive:
                    raise AuthenticationError(
                        "a revision repository exists on the remote, but this "
                        f"machine has no password file at {self.password_path}.",
                        hint=(
                            "Copy that file from a machine that already works. "
                            "Without it the backups cannot be decrypted."
                        ),
                    )
                self._prompt_for_existing_password()
                return
            self.console.step("First-time setup: generating a repository password")
            self._write_password(_generate_password())
            generated = True

        if self._restic().can_open():
            return

        if remote_exists:
            raise AuthenticationError(
                "found a repository on the remote, but the local password does not open it.",
                hint=f"Replace {self.password_path} with the correct password file.",
            )
        self.console.step(f"Initialising repository at {self.repository}")
        try:
            self._restic().run("init")
        except BaseException:
            # A generated password that opens nothing would turn the next run
            # into "the local password does not open it" -- and if the remote
            # was only unreachable, that run would be talking to a real
            # repository this password never belonged to.
            if generated:
                self.password_path.unlink(missing_ok=True)
            raise
        self.console.ok("Repository initialised.")
        if generated:
            self.console.warn(
                f"a NEW random password was saved to {self.password_path} -- back it up "
                "in a password manager and copy it to your other machines. Without "
                "it, your encrypted history is unrecoverable."
            )

    # -- exclude generation ------------------------------------------------
    def write_excludes(self) -> Path:
        """Regenerate the restic exclude file from the tree's ``.gitignore``s."""
        destination = self.install.revision_excludes_path
        ignores.write(self.install.root, destination, fmt="restic")
        return destination

    # -- commands ----------------------------------------------------------
    def snapshot(self, message: str | None = None) -> None:
        if not self.install.root.is_dir():
            raise ConfigurationError(f"Drave root not found: {self.install.root}")
        self.ensure_ready()
        excludes = self.write_excludes()

        args = [
            "backup",
            str(self.install.root),
            "--exclude-file",
            str(excludes),
            "--host",
            platform.node() or "unknown",
            "--tag",
            SNAPSHOT_TAG,
        ]
        if message:
            args += ["--tag", message]

        self.console.step(f"Recording a revision of {self.install.root}")
        # restic exits 3 when the snapshot completed but some files could not be
        # read (locked by another process, typically). Abandoning a good
        # snapshot over one locked file would be the wrong trade.
        result = self._restic().run(*args, check=False)
        if result.returncode == 3:
            self.console.warn("some files could not be read; the revision was still recorded")
        elif result.returncode != 0:
            raise DraveError(
                f"recording the revision failed (restic exited {result.returncode})."
            )
        self.console.ok("Revision recorded. List revisions with: drave log")

    def list_revisions(self, limit: int = 30) -> None:
        self.require_tools()
        if not self.can_open():
            self.console.warn("no revisions yet -- record one with: drave snapshot")
            return
        self._restic().run(
            "snapshots", "--tag", SNAPSHOT_TAG, "--latest", str(limit), check=False
        )
        self.console.plain("")
        self.console.step("Restore any of these with: drave restore <id>")

    def check(self) -> None:
        self.require_tools()
        if not self.can_open():
            raise ConfigurationError("no repository yet.", hint="Create one with: drave init")
        self.console.step("Verifying repository integrity")
        # Raises on failure: a check that reports damage and still exits 0 is
        # one a script or a scheduled job will never notice.
        self._restic().run(
            "check", hint="restic's output above says what is wrong; see 'restic repair'."
        )
        self.console.ok("Repository is intact.")

    def prune(self) -> None:
        self.ensure_ready()
        self.console.step("Pruning old revisions (keeping 7 daily, 8 weekly, 12 monthly)")
        self._restic().run(
            "forget", "--tag", SNAPSHOT_TAG, *KEEP_POLICY, "--prune",
            hint="Nothing was pruned past the point restic reported.",
        )
        self.console.ok("Old revisions pruned.")

    def restore(self, reference: str = "latest", target: Path | None = None) -> None:
        """Put files back to a revision.

        restic writes the files from that revision back; it does **not** delete
        local files added since. That is stated plainly rather than silently
        assumed, because "restore" reads as "make it identical" to most people
        and it does not mean that here.
        """
        self.require_tools()
        if not self.can_open():
            raise ConfigurationError(
                "no revisions yet.", hint="Record one with: drave snapshot"
            )

        name = self._select(reference, in_place=target is None)

        destination = target or self.install.root
        self.console.warn(f"restoring revision '{reference}' into {destination}")
        self.console.warn(
            "files added since that revision are left in place; remove them by hand "
            "if you want an exact match."
        )

        # The snapshot's folder, not the whole snapshot: restoring the whole one
        # recreates every directory above the root and fails setting their
        # timestamps (see processes.snapshot_subfolder). It also means the files
        # land directly in the target, on every platform, with no staging copy.
        self._restic().run("restore", name, "--target", str(destination), check=True)
        if target is not None:
            self.console.ok(f"Revision {reference} written under {target}")
            return

        self.console.ok(f"Your files now match revision {reference}.")
        self.console.detail("Earlier and later revisions are all still in: drave log")
        self.console.detail("Send this state to the remote with: drave push")

    def _select(self, reference: str, *, in_place: bool) -> str:
        """restic's name for the folder in the revision to restore, checked first.

        Every machine shares one repository, and a snapshot records the absolute
        path it was taken from. So ``latest`` means the latest snapshot of *this
        root from this machine* -- unfiltered, it would be whichever machine
        pushed last, restored on POSIX to that machine's path. An explicit id
        restores in place only if it is a snapshot of this root.
        """
        root = str(self.install.root)
        if reference == "latest":
            host = platform.node() or "unknown"
            found = self._snapshot_info(["latest", "--host", host, "--path", root])
            if found is None:
                raise DraveError(
                    f"no revision of {root} from this machine yet.",
                    hint=(
                        "List every machine's with: drave log. Restore one of "
                        "those with: drave restore <id> --to DIR"
                    ),
                )
            info = found
        else:
            found = self._snapshot_info([reference])
            if found is None:
                raise DraveError(
                    f"unknown revision: {reference}", hint="List them with: drave log"
                )
            info = found
        paths = [str(p) for p in info.get("paths") or []]
        if len(paths) != 1:
            raise DraveError(f"revision {reference} is not a snapshot of one Drave root.")
        if in_place and not _same_path(paths[0], root):
            raise DraveError(
                f"revision {reference} is of {paths[0]} "
                f"(from {info.get('hostname', 'another machine')}), not of {root}.",
                hint=f"Restore it beside your files with: drave restore {reference} --to DIR",
            )
        return snapshot_subfolder(str(info.get("id", reference)), paths[0])

    def _snapshot_info(self, selector: list[str]) -> dict | None:
        """restic's description of the snapshot *selector* names, or ``None``."""
        probe = self._restic().run("snapshots", *selector, "--json", capture=True, check=False)
        if not probe.ok:
            return None
        try:
            found = json.loads(probe.stdout or "[]")
        except ValueError:
            return None
        if isinstance(found, list) and found and isinstance(found[0], dict):
            return found[0]
        return None


def _same_path(recorded: str, root: str) -> bool:
    """Whether a snapshot's recorded path is *root*, as this OS compares paths."""
    return os.path.normcase(os.path.normpath(recorded)) == os.path.normcase(
        os.path.normpath(root)
    )
