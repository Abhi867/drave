"""The OS scheduler backends, and the guarded push they run.

Consolidating the scheduler into one module is only a win if the backends
actually agree, so these test all three against the same expectations rather than
testing whichever one this machine happens to run.
"""

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from drave import scheduler
from drave.autopush import AutoPush
from drave.layout import Install
from drave.scheduler import (
    CRON_MARKER,
    LAUNCHD_LABEL,
    TASK_NAME,
    CronScheduler,
    LaunchdScheduler,
    WindowsTaskScheduler,
)
from support import FakeRunner, rclone_ready


# ---------------------------------------------------------------------------
# Every backend
# ---------------------------------------------------------------------------
def backends(install: Install, runner: FakeRunner) -> list:
    return [
        WindowsTaskScheduler(install, runner),
        LaunchdScheduler(install, runner),
        CronScheduler(install, runner),
    ]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_every_backend_passes_the_root_through_the_environment(
    install: Install, index: int, monkeypatch, tmp_path
) -> None:
    """A scheduled task has no meaningful cwd, so discovery cannot find the root."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    runner = FakeRunner()
    backend = backends(install, runner)[index]

    backend.register("23:17")

    if isinstance(backend, LaunchdScheduler):
        with backend.plist_path.open("rb") as handle:
            plist = plistlib.load(handle)
        assert plist["EnvironmentVariables"]["DRAVE_ROOT"] == str(install.root)
    else:
        # cron sends its payload on stdin, Windows in the argv — check both.
        assert str(install.root) in runner.everything()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_every_backend_invokes_the_module_not_a_script_path(
    install: Install, index: int, monkeypatch, tmp_path
) -> None:
    """``python -m drave`` works from a virtualenv that is not on PATH."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    runner = FakeRunner()
    backend = backends(install, runner)[index]

    backend.register("06:30")

    if isinstance(backend, LaunchdScheduler):
        with backend.plist_path.open("rb") as handle:
            arguments = plistlib.load(handle)["ProgramArguments"]
        assert arguments[-3:] == ["-m", "drave", "autopush"]
    else:
        assert "-m drave autopush" in runner.everything()


# ---------------------------------------------------------------------------
# Windows
# ---------------------------------------------------------------------------
def test_windows_task_name_is_fixed(install: Install) -> None:
    """Never encode the run time in the name.

    The previous design did, so every schedule change orphaned the old task — and
    the removal code had to carry a hard-coded list of historical names to clean
    up after itself.
    """
    runner = FakeRunner()
    WindowsTaskScheduler(install, runner).register("23:17")

    call = runner.calls[0]
    assert call[call.index("/TN") + 1] == TASK_NAME
    assert "23:17" not in TASK_NAME


def test_windows_registration_replaces_an_existing_task(install: Install) -> None:
    runner = FakeRunner()
    WindowsTaskScheduler(install, runner).register("23:17")

    assert "/F" in runner.calls[0]


def test_windows_registration_failure_is_reported(install: Install) -> None:
    from drave.errors import DraveError

    runner = FakeRunner().when("schtasks", "/Create", returncode=1, stderr="access denied")

    with pytest.raises(DraveError, match="could not register"):
        WindowsTaskScheduler(install, runner).register("23:17")


def test_windows_unregister_reports_what_it_removed(install: Install) -> None:
    runner = FakeRunner()
    assert WindowsTaskScheduler(install, runner).unregister() == [TASK_NAME]

    absent = FakeRunner().when("schtasks", "/Delete", returncode=1)
    assert WindowsTaskScheduler(install, absent).unregister() == []


# ---------------------------------------------------------------------------
# launchd
# ---------------------------------------------------------------------------
def test_launchd_writes_a_calendar_interval(install: Install, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    backend = LaunchdScheduler(install, FakeRunner())

    backend.register("06:45")

    with backend.plist_path.open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist["Label"] == LAUNCHD_LABEL
    assert plist["StartCalendarInterval"] == {"Hour": 6, "Minute": 45}


def test_launchd_reload_picks_up_a_changed_time(
    install: Install, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    runner = FakeRunner()

    LaunchdScheduler(install, runner).register("06:45")

    verbs = [call[1] for call in runner.calls if call[0] == "launchctl"]
    assert verbs == ["unload", "load"]


# ---------------------------------------------------------------------------
# cron
# ---------------------------------------------------------------------------
def test_cron_preserves_unrelated_entries(install: Install) -> None:
    """Removing or adding our line must not disturb anyone else's."""
    existing = "0 5 * * * /usr/bin/backup-something\n@reboot /usr/bin/other"
    runner = FakeRunner().when("crontab", "-l", stdout=existing)

    CronScheduler(install, runner).register("23:17")

    payload = runner.written()
    assert "/usr/bin/backup-something" in payload
    assert "@reboot /usr/bin/other" in payload


def test_cron_entry_is_marked_so_it_can_be_found_again(install: Install) -> None:
    runner = FakeRunner().when("crontab", "-l", stdout="0 5 * * * /usr/bin/other\n")

    CronScheduler(install, runner).register("23:17")

    payload = runner.written()
    assert CRON_MARKER in payload
    assert "17 23 * * *" in payload  # cron order is minute then hour


def test_cron_unregister_reports_nothing_when_absent(install: Install) -> None:
    runner = FakeRunner().when("crontab", "-l", stdout="0 5 * * * /usr/bin/other\n")

    assert CronScheduler(install, runner).unregister() == []


def test_cron_unregister_removes_only_our_line(install: Install) -> None:
    existing = f"0 5 * * * /usr/bin/other\n17 23 * * * python -m drave autopush {CRON_MARKER}\n"
    runner = FakeRunner().when("crontab", "-l", stdout=existing)

    assert CronScheduler(install, runner).unregister() == ["crontab entry"]


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------
def test_network_check_uses_a_tcp_connect(monkeypatch) -> None:
    """Not DNS (a captive portal answers it) and not ICMP (widely filtered)."""
    calls: list[tuple] = []

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def fake_connect(address, timeout=None):
        calls.append((address, timeout))
        return FakeSocket()

    monkeypatch.setattr("socket.create_connection", fake_connect)

    assert scheduler.network_reachable() is True
    assert calls[0][0][1] == 443


def test_network_check_reports_failure_rather_than_raising(monkeypatch) -> None:
    def refuse(*_args, **_kwargs):
        raise OSError("unreachable")

    monkeypatch.setattr("socket.create_connection", refuse)

    assert scheduler.network_reachable() is False


# ---------------------------------------------------------------------------
# AutoPush
# ---------------------------------------------------------------------------
def autopush(install: Install, runner: FakeRunner, console) -> AutoPush:
    return AutoPush(install, runner=runner, console=console)


def test_low_battery_skips_cleanly(install: Install, console, monkeypatch) -> None:
    """Exit zero: a scheduled task failing red for a normal condition is noise."""
    monkeypatch.setattr(scheduler, "battery_percent", lambda: 5)
    runner = rclone_ready()

    assert autopush(install, runner, console).run() == 0
    assert not runner.ran("rclone", "copy")


def test_no_network_skips_cleanly(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr(scheduler, "battery_percent", lambda: None)
    monkeypatch.setattr(scheduler, "network_reachable", lambda **_kwargs: False)
    runner = rclone_ready()

    assert autopush(install, runner, console).run() == 0
    assert not runner.ran("rclone", "copy")


def test_a_desktop_with_no_battery_proceeds(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr(scheduler, "battery_percent", lambda: None)
    monkeypatch.setattr(scheduler, "network_reachable", lambda **_kwargs: True)
    runner = rclone_ready()

    assert autopush(install, runner, console).run() == 0
    assert runner.ran("rclone", "copy")


def test_revisions_are_skipped_without_a_password_rather_than_prompting(
    install: Install, console, monkeypatch
) -> None:
    """A scheduled run must never generate a repository password.

    The warning telling you to back it up would go to a log nobody reads.
    """
    monkeypatch.setattr(scheduler, "battery_percent", lambda: None)
    monkeypatch.setattr(scheduler, "network_reachable", lambda **_kwargs: True)
    monkeypatch.setattr("drave.autopush.have_tool", lambda _name: True)
    runner = rclone_ready()

    autopush(install, runner, console).run()

    assert not runner.ran("restic", "backup")
    assert not install.revision_password_path.exists()


def test_the_push_always_covers_the_whole_root(install: Install, console, monkeypatch) -> None:
    """A nightly backup of whatever directory the scheduler happened to start in
    would be a trap."""
    monkeypatch.setattr(scheduler, "battery_percent", lambda: None)
    monkeypatch.setattr(scheduler, "network_reachable", lambda **_kwargs: True)
    (install.root / "Work").mkdir()
    monkeypatch.chdir(install.root / "Work")
    runner = rclone_ready()

    autopush(install, runner, console).run()

    copy = next(call for call in runner.calls if call[:2] == ["rclone", "copy"])
    assert copy[2] == str(install.root)


def test_a_failed_revision_does_not_cancel_the_push(
    install: Install, console, monkeypatch
) -> None:
    """The push is the part that gets work off this machine."""
    monkeypatch.setattr(scheduler, "battery_percent", lambda: None)
    monkeypatch.setattr(scheduler, "network_reachable", lambda **_kwargs: True)
    monkeypatch.setattr("drave.autopush.have_tool", lambda _name: True)
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    install.ensure_state_dir()
    install.revision_password_path.write_text("pw\n", encoding="utf-8")

    runner = rclone_ready()
    runner.when("restic", "cat", "config", stdout="{}")
    runner.when("restic", "backup", returncode=1)

    assert autopush(install, runner, console).run() == 0
    assert runner.ran("rclone", "copy")


def test_the_run_is_logged_for_later_reading(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr(scheduler, "battery_percent", lambda: 5)

    autopush(install, rclone_ready(), console).run()

    assert "battery" in install.autopush_log_path.read_text(encoding="utf-8")
