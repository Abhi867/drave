"""Disconnecting a machine.

What "log out" means here is worth spelling out, because it is not what the phrase
usually means. There is no browser session to end. The credential is an OAuth
refresh token stored *inside the rclone remote configuration*, so deleting that
remote is the actual logout. Everything else is tidying.

Order matters, and it is chosen so a partial failure never leaves data exposed:

1. Lock the vault. Plaintext on disk is the only irreversible exposure here, so it
   is dealt with first — and if it cannot be dealt with, the whole operation stops
   with credentials still intact rather than leaving decrypted files behind on a
   machine that now looks disconnected. With ``--wipe-data`` this step is
   skipped, because the data folder is about to be deleted. If that delete is
   then declined or skipped, ``.vault/unlocked/`` stays on disk as plaintext, and
   unsaved read-write edits are lost if it goes ahead.
2. Delete the rclone remote — the real credential removal.
3. Unregister the schedule, so a disconnected machine does not keep trying.
4. Print the provider's revoke link, because deleting a local token does not
   invalidate it server-side.

Nothing here touches the remote storage, and nothing uninstalls rclone, restic or
Python. Every step is idempotent: running this on a machine that is already half
disconnected reports what it actually did rather than failing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from drave import scheduler
from drave.console import Console
from drave.console import console as default_console
from drave.fsutil import is_dangerous_target, secure_wipe
from drave.layout import Install
from drave.processes import Rclone, Runner, SubprocessRunner, have_tool
from drave.vault import VaultPaths
from drave.vault.service import VaultService

#: Where to revoke the token server-side. Google-specific because rclone's
#: Google Drive backend is the common case; other providers have equivalents.
REVOKE_URL = "https://myaccount.google.com/permissions"


def _cwd_is_within(path: Path) -> bool:
    """Whether this process's working directory is at or below *path*."""
    try:
        current = Path.cwd().resolve()
    except OSError:
        return False
    target = path.expanduser().resolve()
    return current == target or target in current.parents


@dataclass
class Disconnect:
    """Removes this machine's ability to reach the remote."""

    install: Install
    runner: Runner = field(default_factory=SubprocessRunner)
    console: Console = field(default_factory=lambda: default_console)
    assume_yes: bool = False

    def confirm(self, question: str) -> bool:
        """Ask, unless told not to.

        Without a terminal the answer is **no**. A destructive default of "yes"
        for an unattended caller is how data disappears.
        """
        if self.assume_yes:
            return True
        import sys

        if not (sys.stdin and sys.stdin.isatty()):
            return False
        try:
            return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            self.console.plain("")
            return False

    # -- step 1: the vault -------------------------------------------------
    def secure_vault(self) -> bool:
        """Lock the vault, or explain why we are stopping.

        Returns ``False`` to abort the whole disconnect. Encrypted vault data,
        keybundles, manifests, audit records and admin keys are all *retained* —
        those are data, not login state, and a logout that destroyed them would
        be a delete disguised as a sign-out.
        """
        paths = VaultPaths(self.install.vault_dir)
        if not paths.root.is_dir():
            self.console.ok("No vault on this machine.")
            return True

        service = VaultService(self.install, console=self.console, runner=self.runner)

        if paths.session.is_file():
            self.console.step("Locking the active vault session")
            try:
                service.lock()
            except Exception as exc:  # noqa: BLE001 - any failure must abort safely
                self.console.error(f"the vault could not be locked: {exc}")
                self.console.warn(
                    "stopping here -- credentials and the schedule were left unchanged."
                )
                return False
        elif paths.unlocked_dir.is_dir() and any(paths.unlocked_dir.iterdir()):
            # Plaintext with no session: we cannot re-encrypt it, because the
            # session is what recorded which folder and mode it belongs to.
            self.console.warn(
                "found plaintext in .vault/unlocked with no active session; it "
                "cannot be safely re-encrypted."
            )
            if not self.confirm("Delete this stale plaintext and continue?"):
                self.console.warn("cancelled; nothing was changed.")
                return False

        for target in (paths.session, paths.unlocked_dir):
            try:
                if target.is_dir():
                    secure_wipe(target)
                else:
                    target.unlink(missing_ok=True)
            except OSError as exc:
                self.console.error(f"could not clear {target}: {exc}")
                return False

        self.console.ok("Cleared the local session and any plaintext.")
        self.console.detail("Encrypted vaults, manifests, keys and audit data were kept.")
        return True

    # -- step 2: the credential -------------------------------------------
    def remove_remote(self) -> None:
        name = self.install.settings.remote_name
        self.console.step(f"Removing the rclone '{name}' remote (this machine's token)")
        if not have_tool("rclone"):
            self.console.warn("rclone is not on PATH; nothing to remove here.")
            return
        rclone = Rclone(runner=self.runner)
        if not rclone.remote_configured(name):
            self.console.ok(f"No '{name}' remote present -- already disconnected.")
            return
        if rclone.delete_remote(name).ok:
            self.console.ok(f"Deleted '{name}'. This machine can no longer reach the remote.")
        else:
            self.console.warn(
                f"could not delete the remote; remove it by hand: rclone config delete {name}"
            )

    # -- step 3: the schedule ---------------------------------------------
    def remove_schedule(self) -> None:
        self.console.step("Unregistering the scheduled push")
        removed = scheduler.for_platform(self.install, self.runner).unregister()
        if removed:
            self.console.ok("Removed: " + ", ".join(removed))
        else:
            self.console.ok("No schedule to remove.")

    # -- step 4 (optional): local data ------------------------------------
    def wipe_local_data(self) -> None:
        state = self.install.state_dir
        password = self.install.revision_password_path
        self.console.step("Removing local state and data")

        if state.is_dir():
            if password.exists():
                self.console.warn("the revision repository password lives here:")
                self.console.detail(str(password))
                self.console.warn(
                    "it is the ONLY key to your encrypted history on the remote."
                )
                if not self.confirm("Have you backed it up? Delete the state folder?"):
                    self.console.warn(
                        "keeping the state folder. Back up the password first, then re-run."
                    )
                else:
                    self._remove_tree(state, "state folder")
            else:
                self._remove_tree(state, "state folder")
        else:
            self.console.ok("No state folder to remove.")

        root = self.install.root
        if not root.is_dir():
            self.console.ok("No data folder to remove.")
            return

        # A directory cannot be deleted while it is some process's working
        # directory — strictly on Windows, and partially on POSIX where the
        # entry disappears but the inode lingers. Detected up front so the user
        # gets an instruction instead of a partial delete and a confusing
        # "could not fully remove" at the very end.
        if _cwd_is_within(root):
            self.console.warn(
                f"skipping the data folder: your shell is currently inside {root}."
            )
            self.console.detail(
                "cd somewhere else, then re-run: "
                f"drave --root {root} disconnect --wipe-data"
            )
            return

        if is_dangerous_target(root):
            self.console.warn(
                f"refusing to delete {root} -- it looks like a home directory or a "
                "drive root. Remove it by hand if you really mean to."
            )
            return
        if self.confirm(f"Delete the local data folder {root}?"):
            self._remove_tree(root, "data folder")
        else:
            self.console.warn(f"keeping your data at {root}.")

    @staticmethod
    def _within(path: Path) -> bool:  # pragma: no cover - thin wrapper
        return _cwd_is_within(path)

    def _remove_tree(self, path: Path, label: str) -> None:
        import shutil

        try:
            shutil.rmtree(path)
            self.console.ok(f"Removed the {label}: {path}")
        except OSError as exc:
            self.console.warn(f"could not fully remove the {label} ({path}): {exc}")

    # -- orchestration -----------------------------------------------------
    def run(self, *, wipe_data: bool = False) -> int:
        self.console.step(f"Disconnecting {self.install.root} from the remote")

        # With --wipe-data the vault is being deleted anyway, so re-encrypting it
        # first would be wasted work. Without it, locking is mandatory.
        if not wipe_data and not self.secure_vault():
            return 1

        self.remove_remote()
        self.remove_schedule()
        if wipe_data:
            self.wipe_local_data()

        self.console.plain("")
        self.console.ok("This machine is disconnected.")
        self.console.warn("One step remains on the provider's side -- revoke the token:")
        self.console.detail(f"{REVOKE_URL}   (find 'rclone' and remove access)")
        if not wipe_data:
            self.console.plain("")
            self.console.detail(
                "Encrypted vault data and local files were kept. To remove those too: "
                "drave disconnect --wipe-data"
            )
        self.console.detail("To reconnect later: rclone config, then drave schedule install")
        return 0
