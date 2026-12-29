"""Registering the unattended daily push with the OS.

This exists as its own module because the previous arrangement split one
responsibility across three languages: the Windows installer created a scheduled
task in PowerShell, the POSIX installer wrote a crontab line in bash, and
``logout`` removed both in Python. Three implementations of "what is this task
called" is two too many, and they had already drifted — the removal code carried
a hard-coded list of historical task names because the creation code used to bake
the run time into the name.

So the *name* and the *shape* of the scheduled job are defined once, here, and
the installers just call ``drave schedule install``.

Each backend registers a command equivalent to::

    DRAVE_ROOT=<root> python -m drave autopush

Passing the root through the environment matters: a scheduled task has no
meaningful working directory, so directory-walk discovery cannot find the root.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from drave.errors import DraveError
from drave.layout import Install
from drave.processes import Runner, SubprocessRunner

#: Windows Task Scheduler task name. Fixed — never encode the time in the name,
#: or every schedule change orphans the previous task.
TASK_NAME = "Drave AutoPush"
#: macOS launchd label. Reverse-DNS, as launchd expects.
LAUNCHD_LABEL = "io.drave.autopush"
#: Marker used to find and remove our line in an existing crontab without
#: disturbing anybody else's entries.
CRON_MARKER = "# drave autopush"
#: Characters cmd.exe reads as syntax inside the scheduled command line.
_CMD_SPECIALS = '"%&|<>^'
#: Endpoints for the connectivity probe, tried in order. More than one, because
#: some networks block or hijack a single well-known address (1.1.1.1 is
#: commonly claimed by home routers), and one blocked probe used to mean a
#: skipped backup every night.
PROBE_ENDPOINTS = (("1.1.1.1", 443), ("8.8.8.8", 443), ("www.google.com", 443))


@dataclass(frozen=True)
class ScheduleStatus:
    registered: bool
    detail: str


@dataclass
class Scheduler(ABC):
    """Registers, removes and inspects the daily push."""

    install: Install
    runner: Runner = field(default_factory=SubprocessRunner)

    # -- the command being scheduled --------------------------------------
    @property
    def python(self) -> str:
        return sys.executable or "python3"

    def command(self) -> list[str]:
        return [self.python, "-m", "drave", "autopush"]

    def environment_note(self) -> str:
        return f"DRAVE_ROOT={self.install.root}"

    def tool_path(self) -> str:
        """A ``PATH`` that finds rclone and restic the way this shell does.

        launchd and cron start jobs with a bare ``/usr/bin:/bin``, so a tool from
        Homebrew (``/opt/homebrew/bin``) or ``/usr/local/bin`` would be "not
        found" every night, and the revision would be skipped without a word.
        The tools' own directories go first, then the PATH of the shell that
        registered the job.
        """
        directories: list[str] = []
        for tool in ("rclone", "restic"):
            found = shutil.which(tool)
            if found:
                directories.append(str(Path(found).resolve().parent))
        directories += (os.environ.get("PATH") or "/usr/bin:/bin").split(os.pathsep)
        unique = [d for i, d in enumerate(directories) if d and d not in directories[:i]]
        return os.pathsep.join(unique)

    @abstractmethod
    def register(self, when: str) -> str:
        """Create or replace the schedule. *when* is ``HH:MM``. Returns a summary."""

    @abstractmethod
    def unregister(self) -> list[str]:
        """Remove the schedule. Returns what was actually removed."""

    @abstractmethod
    def status(self) -> ScheduleStatus: ...


class WindowsTaskScheduler(Scheduler):
    """Windows Task Scheduler, driven through ``schtasks``.

    ``schtasks`` is used rather than the ``ScheduledTasks`` PowerShell module
    because it is present on every edition and needs no execution-policy
    negotiation.
    """

    def register(self, when: str) -> str:
        # /F replaces an existing task of the same name, making this idempotent.
        # cmd.exe is the wrapper because schtasks /TR takes a single string and
        # we need an environment variable set for the duration of the run.
        #
        # That string is parsed by cmd.exe every night, so the two paths pasted
        # into it must not carry anything cmd treats as syntax: a root named
        # `x" & evil.exe & "` would run evil.exe on schedule.
        for label, value in (("Drave root", str(self.install.root)), ("Python", self.python)):
            unsafe = sorted(set(value) & set(_CMD_SPECIALS))
            if unsafe:
                raise DraveError(
                    f"the {label} path {value} contains {' '.join(unsafe)}, which the "
                    "Windows task command cannot carry safely.",
                    hint="Move it to a folder whose name has no \" % & | < > ^ characters.",
                )
        inner = (
            f'cmd /c "set DRAVE_ROOT={self.install.root}&& '
            f'"{self.python}" -m drave autopush"'
        )
        result = self.runner.run(
            [
                "schtasks", "/Create",
                "/TN", TASK_NAME,
                "/TR", inner,
                "/SC", "DAILY",
                "/ST", when,
                "/F",
            ],
            capture=True,
        )
        if not result.ok:
            raise DraveError(
                f"could not register the scheduled task: {result.output}",
                hint="Run the installer from an elevated prompt if this persists.",
            )
        return f"scheduled task '{TASK_NAME}' registered daily at {when}"

    def unregister(self) -> list[str]:
        result = self.runner.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME, "/F"], capture=True
        )
        return [TASK_NAME] if result.ok else []

    def status(self) -> ScheduleStatus:
        result = self.runner.run(["schtasks", "/Query", "/TN", TASK_NAME], capture=True)
        if result.ok:
            return ScheduleStatus(
                True, f"registered daily at {self.install.settings.effective_push_time}"
            )
        return ScheduleStatus(False, "not registered")


class LaunchdScheduler(Scheduler):
    """macOS launchd user agent."""

    @property
    def plist_path(self) -> Path:
        return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"

    def register(self, when: str) -> str:
        hour, _, minute = when.partition(":")
        plist = {
            "Label": LAUNCHD_LABEL,
            "ProgramArguments": self.command(),
            "EnvironmentVariables": {
                "DRAVE_ROOT": str(self.install.root),
                "PATH": self.tool_path(),
            },
            "StartCalendarInterval": {"Hour": int(hour), "Minute": int(minute)},
            # A laptop asleep at the scheduled minute should still run once it
            # wakes, rather than skipping the day entirely.
            "RunAtLoad": False,
            "StandardOutPath": str(self.install.autopush_log_path),
            "StandardErrorPath": str(self.install.autopush_log_path),
        }
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        self.install.ensure_state_dir()
        with self.plist_path.open("wb") as handle:
            plistlib.dump(plist, handle)

        # Unload first so re-registering picks up a changed time.
        self.runner.run(["launchctl", "unload", str(self.plist_path)], capture=True)
        result = self.runner.run(["launchctl", "load", str(self.plist_path)], capture=True)
        if not result.ok:
            raise DraveError(f"launchctl load failed: {result.output}")
        return f"launchd agent '{LAUNCHD_LABEL}' registered daily at {when}"

    def unregister(self) -> list[str]:
        removed: list[str] = []
        if self.plist_path.exists():
            self.runner.run(["launchctl", "unload", str(self.plist_path)], capture=True)
            try:
                self.plist_path.unlink()
                removed.append(LAUNCHD_LABEL)
            except OSError:
                pass
        return removed

    def status(self) -> ScheduleStatus:
        result = self.runner.run(["launchctl", "list", LAUNCHD_LABEL], capture=True)
        if result.ok:
            return ScheduleStatus(
                True, f"registered daily at {self.install.settings.effective_push_time}"
            )
        return ScheduleStatus(False, "not registered")


class CronScheduler(Scheduler):
    """Linux and other POSIX systems, through the user crontab.

    Rewrites the crontab by filtering our own marked line and appending a fresh
    one, so a user's unrelated entries survive both install and removal. That
    care is the reason this is not a one-line ``crontab -l | grep -v`` pipeline.
    """

    def _read(self) -> list[str]:
        result = self.runner.run(["crontab", "-l"], capture=True)
        if not result.ok:
            return []
        return result.stdout.splitlines()

    def _write(self, lines: list[str]) -> None:
        payload = ("\n".join(lines).strip() + "\n") if any(lines) else ""
        result = self.runner.run(["crontab", "-"], capture=True, stdin=payload)
        if not result.ok:
            raise DraveError(f"could not update the crontab: {result.output}")

    def _ours(self, line: str) -> bool:
        return CRON_MARKER in line or "-m drave autopush" in line

    def register(self, when: str) -> str:
        hour, _, minute = when.partition(":")
        command = " ".join(shlex.quote(part) for part in self.command())
        entry = (
            f"{int(minute)} {int(hour)} * * * "
            f"PATH={shlex.quote(self.tool_path())} "
            f"DRAVE_ROOT={shlex.quote(str(self.install.root))} {command} "
            f">> {shlex.quote(str(self.install.autopush_log_path))} 2>&1 {CRON_MARKER}"
        )
        kept = [line for line in self._read() if not self._ours(line)]
        self.install.ensure_state_dir()
        self._write([*kept, entry])
        return f"crontab entry registered daily at {when}"

    def unregister(self) -> list[str]:
        existing = self._read()
        kept = [line for line in existing if not self._ours(line)]
        if len(kept) == len(existing):
            return []
        self._write(kept)
        return ["crontab entry"]

    def status(self) -> ScheduleStatus:
        if any(self._ours(line) for line in self._read()):
            return ScheduleStatus(
                True, f"registered daily at {self.install.settings.effective_push_time}"
            )
        return ScheduleStatus(False, "not registered")


def for_platform(install: Install, runner: Runner | None = None) -> Scheduler:
    """The scheduler backend for the current OS."""
    runner = runner or SubprocessRunner()
    if sys.platform.startswith("win"):
        return WindowsTaskScheduler(install, runner)
    if sys.platform == "darwin":
        return LaunchdScheduler(install, runner)
    return CronScheduler(install, runner)


def battery_percent() -> int | None:
    """Battery charge, or ``None`` on a machine with no battery.

    ``psutil`` is used when installed because it is the only portable answer,
    but it is an optional dependency — Drave should not require a C extension to
    decide whether to run a backup. The per-OS fallbacks cover the rest.
    """
    # Any failure at all — not installed, no sensor, a platform psutil does not
    # support — means "use the per-OS fallback below", so the exception itself
    # carries no information worth logging.
    with contextlib.suppress(Exception):
        import psutil

        battery = psutil.sensors_battery()
        return None if battery is None else int(battery.percent)

    if sys.platform.startswith("win"):
        try:
            completed = subprocess.run(
                [
                    "powershell", "-NoProfile", "-Command",
                    "(Get-CimInstance Win32_Battery | Measure-Object "
                    "-Property EstimatedChargeRemaining -Minimum).Minimum",
                ],
                capture_output=True, text=True, timeout=15, check=False,
            )
            text = completed.stdout.strip()
            return int(text) if text else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    if sys.platform == "darwin":
        try:
            import re

            completed = subprocess.run(
                ["pmset", "-g", "batt"], capture_output=True, text=True, timeout=15, check=False
            )
            match = re.search(r"(\d+)%", completed.stdout)
            return int(match.group(1)) if match else None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return None

    for name in ("BAT0", "BAT1", "BAT2"):
        try:
            return int(Path(f"/sys/class/power_supply/{name}/capacity").read_text().strip())
        except (OSError, ValueError):
            continue
    return None


def network_reachable(
    endpoints: tuple[tuple[str, int], ...] = PROBE_ENDPOINTS, timeout: float = 4.0
) -> bool:
    """Whether the machine has usable connectivity: any one endpoint answering.

    A TCP connect rather than a DNS lookup or a ping: DNS can be answered by a
    captive portal, and ICMP is filtered on many networks. Deliberately not
    aimed at the storage provider, so this stays a network check rather than a
    provider-availability check.
    """
    import socket

    for host, port in endpoints:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False


def scheduled_environment(install: Install) -> dict[str, str]:
    """Environment a scheduled invocation needs. Useful for diagnostics."""
    env = dict(os.environ)
    env["DRAVE_ROOT"] = str(install.root)
    return env
