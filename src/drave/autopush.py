"""The unattended daily push.

Runs from the OS scheduler with nobody watching, which changes what "correct"
means. Two rules follow from that:

**Skip rather than fail.** On battery, or off the network, the right answer is to
log why and exit zero. A non-zero exit from a scheduled task is a red icon in a
management console for a condition that is completely normal.

**Never prompt.** Anything needing a password is skipped, not blocked. A
scheduled task waiting on stdin is a task that hangs until the machine reboots.

Guards, in the order applied:

1. Battery above ``battery_min`` (machines with no battery always pass) — so a
   laptop on its last 10% is not spending it uploading.
2. Network reachable — a five-minute rclone timeout wastes nothing but looks
   alarming in a log.
3. A revision first, if enabled and set up, so the push has a rollback point.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from drave import scheduler
from drave.console import Console
from drave.console import console as default_console
from drave.errors import DraveError
from drave.history import RevisionStore
from drave.layout import Install
from drave.processes import Rclone, Runner, SubprocessRunner, have_tool
from drave.sync import SyncEngine


@dataclass
class AutoPush:
    """One scheduled run."""

    install: Install
    runner: Runner = field(default_factory=SubprocessRunner)
    console: Console = field(default_factory=lambda: default_console)

    def log(self, message: str) -> None:
        """Record to the autopush log *and* stdout.

        Both, deliberately: the log is what you read tomorrow, and stdout is what
        the scheduler captures today. Writing only one of them means the
        information is missing from wherever you happen to look.
        """
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"{stamp}  {message}"
        self.install.ensure_state_dir()
        try:
            with self.install.autopush_log_path.open(
                "a", encoding="utf-8", newline="\n"
            ) as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        self.console.plain(line)

    # -- guards ------------------------------------------------------------
    def battery_allows(self) -> bool:
        percent = scheduler.battery_percent()
        minimum = self.install.settings.battery_min
        if percent is None:
            self.log("no battery detected (desktop); battery check skipped")
            return True
        if percent < minimum:
            self.log(f"skipping: battery {percent}% is below {minimum}%")
            return False
        self.log(f"battery {percent}% is above the {minimum}% threshold")
        return True

    def network_allows(self) -> bool:
        if not scheduler.network_reachable():
            self.log("skipping: no usable network connection")
            return False
        self.log("network reachable")
        return True

    def revisions_ready(self) -> bool:
        """Whether a revision can be recorded without prompting.

        Requires the user to have opted in *and* completed setup. A scheduled run
        must never be the thing that generates a new repository password, because
        the warning telling you to back it up would go to a log nobody reads.
        """
        if not self.install.settings.revisions:
            self.log("revision history is disabled in settings")
            return False
        if not have_tool("restic"):
            self.log("restic is not installed; skipping the revision")
            return False
        store = self._revision_store()
        if not store.has_password():
            self.log("no repository password on this machine; skipping the revision")
            return False
        return True

    # -- work --------------------------------------------------------------
    def _revision_store(self) -> RevisionStore:
        return RevisionStore(
            self.install,
            runner=self.runner,
            console=self.console,
            interactive=False,
        )

    def run(self) -> int:
        self.log(f"autopush starting for {self.install.root}")

        if not self.battery_allows() or not self.network_allows():
            return 0

        if self.revisions_ready():
            self.log("recording a revision")
            try:
                self._revision_store().snapshot()
                self.log("revision recorded")
            except DraveError as exc:
                # Best effort: a failed revision must not cancel the file push.
                # The push is the part that gets your work off this machine.
                self.log(f"revision failed ({exc}); continuing with the push")

        self.log("pushing")
        engine = SyncEngine(
            self.install, rclone=Rclone(runner=self.runner), console=self.console
        )
        try:
            # Whole root, not the working directory: a scheduled task's cwd is
            # arbitrary, and a nightly backup of an arbitrary subtree is a trap.
            engine.run("push", scope="")
        except DraveError as exc:
            self.log(f"push failed: {exc}")
            return exc.exit_code
        self.log("push complete")
        return 0
