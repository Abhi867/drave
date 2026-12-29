"""``drave uninstall``: the password guard, and what is removed in which order.

The package removal itself is replaced in every test: a test that really ran
``pip uninstall`` would remove Drave from the developer's own environment.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from drave import cli
from drave.console import Console
from drave.layout import Install
from drave.uninstall import Uninstall
from support import FakeRunner, rclone_ready

PASSWORD = "correct horse battery staple"  # noqa: S105 - a test value


@pytest.fixture(autouse=True)
def no_real_removal(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    removed: list[str] = []
    monkeypatch.setattr(Uninstall, "remove_package", lambda _self: removed.append("package"))
    monkeypatch.setattr("drave.disconnect.have_tool", lambda _name: True)
    return removed


@pytest.fixture
def password_file(install: Install) -> Path:
    path = install.revision_password_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(PASSWORD + "\n", encoding="utf-8")
    return path


def answers(*values: str) -> object:
    """A prompt that returns *values* in turn."""
    it: Iterator[str] = iter(values)
    return lambda _prompt: next(it)


def uninstall(
    install: Install | None,
    console: Console,
    runner: FakeRunner | None = None,
    *,
    typed: tuple[str, ...] = (),
    secret: tuple[str, ...] = (),
    assume_yes: bool = False,
) -> Uninstall:
    return Uninstall(
        install,
        runner=runner or rclone_ready(),
        console=console,
        assume_yes=assume_yes,
        ask=answers(*typed),  # type: ignore[arg-type]
        ask_secret=answers(*secret),  # type: ignore[arg-type]
    )


def test_the_right_password_removes_drave(
    install: Install, console: Console, password_file: Path, no_real_removal: list[str]
) -> None:
    runner = rclone_ready()

    assert uninstall(install, console, runner, secret=(PASSWORD,)).run() == 0

    assert runner.ran("rclone", "config", "delete", "gdrive")
    assert not install.state_dir.exists()
    assert no_real_removal == ["package"]
    assert install.root.is_dir(), "the Drave folder is kept without --delete-data"


def test_a_wrong_password_changes_nothing(
    install: Install, console: Console, password_file: Path, no_real_removal: list[str]
) -> None:
    runner = rclone_ready()

    code = uninstall(install, console, runner, secret=("guess", "guess", "guess")).run()

    assert code == 1
    assert password_file.is_file()
    assert not runner.ran("rclone", "config", "delete")
    assert no_real_removal == []


def test_yes_does_not_skip_the_password(
    install: Install, console: Console, password_file: Path, no_real_removal: list[str]
) -> None:
    code = uninstall(
        install, console, secret=("no", "no", "no"), assume_yes=True
    ).run()

    assert code == 1
    assert no_real_removal == []


def test_without_history_a_typed_word_confirms(
    install: Install, console: Console, no_real_removal: list[str]
) -> None:
    assert uninstall(install, console, typed=("nope",)).run() == 1
    assert no_real_removal == []

    assert uninstall(install, console, typed=("uninstall",)).run() == 0
    assert no_real_removal == ["package"]


def test_a_vault_that_will_not_lock_stops_everything(
    install: Install, console: Console, password_file: Path,
    no_real_removal: list[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("drave.disconnect.Disconnect.secure_vault", lambda _self: False)
    runner = rclone_ready()

    assert uninstall(install, console, runner, secret=(PASSWORD,)).run() == 1

    assert password_file.is_file()
    assert not runner.ran("rclone", "config", "delete")
    assert no_real_removal == []


def test_without_a_root_the_state_and_package_still_go(
    state_dir: Path, console: Console, no_real_removal: list[str],
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    (state_dir / "last-run.log").write_text("", encoding="utf-8")
    runner = FakeRunner()

    assert uninstall(None, console, runner, assume_yes=True).run() == 0

    assert not state_dir.exists()
    assert not runner.ran("rclone", "config", "delete")
    assert no_real_removal == ["package"]


@pytest.mark.parametrize("argv", [["uninstall"], ["--uninstall"]])
def test_both_spellings_reach_the_command(
    argv: list[str], root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict[str, bool]] = []
    monkeypatch.setattr(
        Uninstall, "run", lambda _self, **flags: calls.append(flags) or 0
    )

    assert cli.main([*argv, "--remove-tools"]) == 0
    assert calls == [{"remove_tools": True, "delete_data": False}]
