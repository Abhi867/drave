"""Removing Drave from a machine.

``drave uninstall`` is :mod:`drave.disconnect` plus everything the installer
added: the state folder, the package itself and, if asked, rclone and restic.

It asks for the revision password before doing anything. That is a guard against
a casual uninstall, but mostly it is a check: uninstalling deletes the state
folder, which holds the only local copy of that password, and the password is the
only key to the encrypted history on the remote. Typing it proves it is saved
somewhere else. A machine without revision history asks for a typed confirmation
instead.

Order follows disconnect's reasoning — the vault first, and nothing else if it
cannot be locked — and the package goes last, because it is the tool that can
undo every earlier step by hand. Nothing on the remote is touched, and the Drave
root is kept unless ``--delete-data`` is given.
"""

from __future__ import annotations

import getpass
import hmac
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from drave import scheduler
from drave.console import Console
from drave.console import console as default_console
from drave.disconnect import REVOKE_URL, Disconnect
from drave.layout import Install, state_dir
from drave.processes import Runner, SubprocessRunner, have_tool

PACKAGE = "drave-sync"
CONFIRM_WORD = "uninstall"
PASSWORD_ATTEMPTS = 3

#: Where install.sh puts Drave when the user site is unavailable (PEP 668).
POSIX_VENV = Path.home() / ".local" / "share" / "drave" / "venv"

#: winget package ids, as install.ps1 installs them.
WINGET_TOOLS = ("Rclone.Rclone", "restic.restic")

# Run detached after drave exits. On Windows the running drave.exe launcher is
# locked, so pip cannot remove it from inside this process: the child waits for
# this process (and the launcher that started it) to exit, then uninstalls.
_WINDOWS_REMOVER = """
import ctypes, subprocess, sys, time
kernel32 = ctypes.windll.kernel32
for pid in sys.argv[2:]:
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if handle:
        kernel32.WaitForSingleObject(handle, 30000)
        kernel32.CloseHandle(handle)
time.sleep(1)
with open(sys.argv[1], "w", encoding="utf-8") as log:
    subprocess.run(
        [sys.executable, "-m", "pip", "uninstall", "--yes", "drave-sync"],
        stdout=log, stderr=subprocess.STDOUT,
    )
"""


@dataclass
class Uninstall:
    """Removes Drave from this machine."""

    #: The root to disconnect, or ``None`` when none could be found.
    install: Install | None
    runner: Runner = field(default_factory=SubprocessRunner)
    console: Console = field(default_factory=lambda: default_console)
    assume_yes: bool = False
    ask: Callable[[str], str] = input
    ask_secret: Callable[[str], str] = getpass.getpass

    @property
    def state(self) -> Path:
        return self.install.state_dir if self.install else state_dir()

    @property
    def revision_password(self) -> Path:
        return self.state / "revision-password.txt"

    # -- the guard ---------------------------------------------------------
    def verify(self) -> bool:
        """Ask for the revision password, or a typed confirmation without one.

        ``--yes`` skips only the typed confirmation. The password is always
        asked: it is the one thing this command destroys that cannot be
        recovered from anywhere.
        """
        try:
            expected = self.revision_password.read_text(encoding="utf-8").strip()
        except OSError:
            expected = ""

        try:
            if not expected:
                if self.assume_yes:
                    return True
                answer = self.ask(
                    f"Type '{CONFIRM_WORD}' to remove Drave from this machine: "
                )
                if answer.strip().lower() == CONFIRM_WORD:
                    return True
                self.console.warn("cancelled; nothing was changed.")
                return False

            self.console.plain(
                "Uninstalling deletes this machine's copy of the revision password,"
            )
            self.console.plain("the only key to your encrypted history on the remote.")
            for attempt in range(1, PASSWORD_ATTEMPTS + 1):
                entered = self.ask_secret("Revision password: ").strip()
                if hmac.compare_digest(entered.encode(), expected.encode()):
                    return True
                remaining = PASSWORD_ATTEMPTS - attempt
                if remaining:
                    self.console.warn(f"that is not the password; {remaining} more tries.")
        except (EOFError, KeyboardInterrupt):
            self.console.plain("")
            self.console.warn("cancelled; nothing was changed.")
            return False

        self.console.warn("wrong password; nothing was changed.")
        self.console.detail(
            f"The password is in {self.revision_password}. Save it in a password "
            "manager, then run 'drave uninstall' again."
        )
        return False

    # -- steps -------------------------------------------------------------
    def remove_state(self) -> None:
        self.console.step(f"Removing the state folder {self.state}")
        if not self.state.is_dir():
            self.console.ok("No state folder to remove.")
            return
        try:
            shutil.rmtree(self.state)
            self.console.ok("Removed the state folder.")
        except OSError as exc:
            self.console.warn(f"could not fully remove {self.state}: {exc}")

    def remove_tools(self) -> None:
        self.console.step("Uninstalling rclone and restic")
        if sys.platform.startswith("win"):
            if not have_tool("winget"):
                self.console.warn(
                    "winget is not available; uninstall rclone and restic by hand."
                )
                return
            for package in WINGET_TOOLS:
                result = self.runner.run(
                    ["winget", "uninstall", "--id", package, "-e",
                     "--accept-source-agreements"],
                    capture=True,
                )
                if result.ok:
                    self.console.ok(f"Uninstalled {package}.")
                else:
                    self.console.warn(f"winget could not uninstall {package}.")
            # install.ps1 makes this hard link when winget's own alias is missing.
            local = os.environ.get("LOCALAPPDATA")
            if local:
                link = Path(local, "Microsoft", "WinGet", "Links", "restic.exe")
                link.unlink(missing_ok=True)
        elif sys.platform == "darwin" and have_tool("brew"):
            if self.runner.run(["brew", "uninstall", "rclone", "restic"]).ok:
                self.console.ok("Uninstalled rclone and restic.")
            else:
                self.console.warn("brew could not uninstall rclone and restic.")
        else:
            # Removing system packages needs sudo, which a tool should not run
            # on its own; say what to type instead.
            self.console.warn("remove them with your package manager, for example:")
            self.console.detail("sudo apt remove rclone restic")

    def remove_package(self) -> None:
        self.console.step(f"Uninstalling the {PACKAGE} package")
        if sys.platform.startswith("win"):
            self._remove_package_after_exit()
            return
        result = self.runner.run(
            [sys.executable, "-m", "pip", "uninstall", "--yes", PACKAGE], capture=True
        )
        if result.ok:
            self.console.ok(f"Uninstalled {PACKAGE}.")
        else:
            self.console.warn(f"pip could not uninstall {PACKAGE}: {result.output}")
        # install.sh's fallback virtualenv, if that is what is running.
        if Path(sys.prefix).resolve() == POSIX_VENV.resolve() and POSIX_VENV.is_dir():
            shutil.rmtree(POSIX_VENV, ignore_errors=True)
            self.console.ok(f"Removed {POSIX_VENV}.")

    def _remove_package_after_exit(self) -> None:
        log = Path(tempfile.gettempdir()) / "drave-uninstall.log"
        waits = [str(os.getpid())]
        # Started through the drave.exe launcher, which holds the file open.
        if Path(sys.argv[0]).suffix.lower() == ".exe":
            waits.append(str(os.getppid()))
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        subprocess.Popen(
            [sys.executable, "-c", _WINDOWS_REMOVER, str(log), *waits],
            creationflags=flags,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        self.console.ok(f"{PACKAGE} will be removed a moment after this window returns.")
        self.console.detail(f"Its output goes to {log}.")

    # -- orchestration -----------------------------------------------------
    def run(self, *, remove_tools: bool = False, delete_data: bool = False) -> int:
        where = self.install.root if self.install else "this machine"
        self.console.step(f"Uninstalling Drave from {where}")
        if not self.verify():
            return 1

        disconnect: Disconnect | None = None
        if self.install is not None:
            disconnect = Disconnect(
                self.install, runner=self.runner, console=self.console,
                assume_yes=self.assume_yes,
            )
            if not disconnect.secure_vault():
                self.console.warn("nothing was uninstalled.")
                return 1
            disconnect.remove_remote()
            disconnect.remove_schedule()
        else:
            self.console.warn(
                "no Drave root found here, so no vault or rclone remote was touched."
            )
            self.console.detail(
                "Run this from inside the Drave folder, or use: drave --root DIR uninstall"
            )
            removed = scheduler.for_platform(Install.at(Path.cwd()), self.runner).unregister()
            if removed:
                self.console.ok("Removed the schedule: " + ", ".join(removed))

        self.remove_state()
        if delete_data and disconnect is not None:
            # The state folder is gone, so this only reaches the data folder,
            # which it still confirms and still refuses for a home or drive root.
            disconnect.wipe_local_data()
        if remove_tools:
            self.remove_tools()
        self.remove_package()

        self.console.plain("")
        self.console.ok("Drave is uninstalled from this machine.")
        if not delete_data:
            self.console.detail("Your files in the Drave folder were kept.")
        self.console.detail("Nothing on the remote was touched.")
        self.console.warn("one step remains on the provider's side -- revoke the token:")
        self.console.detail(f"{REVOKE_URL}   (find 'rclone' and remove access)")
        return 0
