"""Shared fixtures.

Two principles shape the whole suite:

**No real Drave root, ever.** Every test builds one under ``tmp_path`` and points
``DRAVE_STATE_DIR`` at a temporary directory, so nothing can touch the
developer's own settings, logs or revision password.

**No real subprocesses.** :class:`~tests.support.FakeRunner` records argument
vectors and returns scripted results, so tests assert on *what would have been
run* — the interesting part — without needing rclone or restic installed, and
without being able to move anyone's data.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from drave.config import Settings
from drave.console import Console
from drave.layout import Install
from support import FakeRunner, rclone_ready

#: Every module that asks whether a tool is installed, by the name it imported.
_HAVE_TOOL_USERS = (
    "drave.processes",
    "drave.autopush",
    "drave.diagnostics",
    "drave.disconnect",
    "drave.uninstall",
)


@pytest.fixture(autouse=True)
def tools_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report rclone and restic as installed, whether or not they are.

    Commands never really run them (the runner is fake), but they check for them
    first. Without this the suite passed on a machine with rclone installed and
    failed on CI's runners, which have neither. Other tools (winget, brew) are
    reported missing, so nothing reaches for them. A test about a missing tool
    patches ``have_tool`` itself, which overrides this.
    """
    for module in _HAVE_TOOL_USERS:
        monkeypatch.setattr(f"{module}.have_tool", lambda name: name in ("rclone", "restic"))


@pytest.fixture
def runner() -> FakeRunner:
    """A runner whose rclone preflight probes succeed."""
    return rclone_ready()


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect machine-local state away from the real user profile."""
    target = tmp_path / "state"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(target))
    return target


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state_dir: Path) -> Path:
    """A Drave root with the required safety rules in place."""
    target = tmp_path / "root"
    (target / ".drave" / "settings").mkdir(parents=True)
    (target / ".gitignore").write_text(
        "\n".join(
            [
                ".drave/",
                ".vault/unlocked/",
                ".vault/.session.json",
                ".vault/admin.key",
                ".vault/admin.keystore",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    # Discovery must never wander up into the developer's own tree.
    monkeypatch.delenv("DRAVE_ROOT", raising=False)
    monkeypatch.delenv("DRAVE_VAULT_ROOT", raising=False)
    monkeypatch.chdir(target)
    return target


def write_settings(root: Path, **values: object) -> Path:
    path = root / ".drave" / "settings" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(values, indent=2), encoding="utf-8")
    return path


@pytest.fixture
def install(root: Path) -> Install:
    write_settings(
        root,
        remote="gdrive:drave/current",
        history_base="gdrive:drave/history",
        revision_repo_path="drave/revisions",
    )
    return Install.at(root)


@pytest.fixture
def console() -> Console:
    """A console that never colours and never writes to the real terminal."""
    return Console(stream=io.StringIO(), error_stream=io.StringIO(), colour=False)


@pytest.fixture
def default_settings() -> Settings:
    return Settings()
