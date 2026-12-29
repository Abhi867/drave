"""Settings loading and root discovery.

The theme: both must be **total**. A malformed settings file or an odd working
directory has to degrade to something usable, because the unattended push runs
with nobody watching and refusing to start would turn a typo into weeks of
missing backups.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave.config import Settings
from drave.errors import ConfigurationError
from drave.layout import Install, locate_root, state_dir


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def test_missing_file_yields_defaults_and_a_warning(tmp_path: Path) -> None:
    settings, warnings = Settings.load(tmp_path / "absent.json")

    assert settings == Settings()
    assert any("no settings file" in w for w in warnings)


def test_malformed_json_never_raises(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{ this is not json", encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings == Settings()
    assert any("could not be read" in w for w in warnings)


def test_non_object_json_is_rejected_gracefully(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('["a", "list"]', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings == Settings()
    assert any("JSON object" in w for w in warnings)


def test_known_keys_override_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"remote": "box:mine/current", "battery_min": 45}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings.remote == "box:mine/current"
    assert settings.battery_min == 45
    assert warnings == []


def test_blank_values_fall_back_to_defaults(tmp_path: Path) -> None:
    """Deleting a line and emptying it should mean the same thing."""
    path = tmp_path / "settings.json"
    path.write_text('{"push_time": "", "profile": null}', encoding="utf-8")

    settings, _ = Settings.load(path)

    assert settings.push_time == Settings.push_time
    assert settings.profile == ""


def test_underscore_keys_are_treated_as_comments(tmp_path: Path) -> None:
    """JSON has no comments, so `_note` keys are the established workaround."""
    path = tmp_path / "settings.json"
    path.write_text('{"_comment": "hi", "_help": "x", "battery_min": 30}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings.battery_min == 30
    assert warnings == []


def test_unknown_keys_warn_but_do_not_fail(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"whoops": 1, "battery_min": 30}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings.battery_min == 30
    assert any("whoops" in w for w in warnings)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("no", False), ("false", False), ("off", False), ("yes", True), ("1", True)],
)
def test_string_booleans_are_read_correctly(tmp_path: Path, raw: str, expected: bool) -> None:
    """The interesting case: naive truthiness reads "no" as enabled."""
    path = tmp_path / "settings.json"
    path.write_text(f'{{"revisions": "{raw}"}}', encoding="utf-8")

    settings, _ = Settings.load(path)

    assert settings.revisions is expected


def test_quoted_numbers_are_coerced(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"battery_min": "35"}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings.battery_min == 35
    assert warnings == []


def test_wrong_type_warns_and_keeps_the_default(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"battery_min": "loads"}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert settings.battery_min == Settings.battery_min
    assert any("battery_min" in w for w in warnings)


@pytest.mark.parametrize("bad", ["24:00", "9:5", "noon", "23:60"])
def test_invalid_push_time_warns_and_falls_back(tmp_path: Path, bad: str) -> None:
    path = tmp_path / "settings.json"
    path.write_text(f'{{"push_time": "{bad}"}}', encoding="utf-8")

    settings, warnings = Settings.load(path)

    assert any("push_time" in w for w in warnings)
    # The scheduler must still receive something it can register.
    assert settings.effective_push_time == Settings.push_time


def test_out_of_range_battery_is_flagged(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"battery_min": 150}', encoding="utf-8")

    _settings, warnings = Settings.load(path)

    assert any("0-100" in w for w in warnings)


def test_remote_without_a_colon_is_flagged(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"remote": "justapath"}', encoding="utf-8")

    _settings, warnings = Settings.load(path)

    assert any("remote" in w for w in warnings)


def test_derived_remote_and_repository() -> None:
    settings = Settings(remote="gdrive:drave/current", revision_repo_path="drave/revisions")

    assert settings.remote_name == "gdrive"
    assert settings.revision_repository == "rclone:gdrive:drave/revisions"


def test_settings_round_trip_through_json(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    original = Settings(remote="box:x/y", battery_min=42, revisions=False)
    path.write_text(original.to_json(), encoding="utf-8")

    loaded, warnings = Settings.load(path)

    assert loaded == original
    assert warnings == []


# ---------------------------------------------------------------------------
# Root discovery
# ---------------------------------------------------------------------------
def test_root_is_found_by_walking_up(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    nested = root / "Work" / "client"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    assert locate_root() == root.resolve()


def test_env_override_wins_over_the_walk(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scheduler needs this: a scheduled task has no meaningful cwd."""
    other = tmp_path / "elsewhere"
    (other / ".drave").mkdir(parents=True)
    monkeypatch.setenv("DRAVE_ROOT", str(other))

    assert locate_root() == other.resolve()


def test_no_root_anywhere_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "bare"
    empty.mkdir()
    monkeypatch.delenv("DRAVE_ROOT", raising=False)
    monkeypatch.chdir(empty)

    # tmp_path has no .drave marker above it in any realistic test environment.
    assert locate_root() is None


def test_discover_raises_with_a_usable_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "bare"
    empty.mkdir()
    monkeypatch.delenv("DRAVE_ROOT", raising=False)
    monkeypatch.chdir(empty)

    with pytest.raises(ConfigurationError) as caught:
        Install.discover()

    assert "init-root" in (caught.value.hint or "")


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------
def test_scope_is_root_relative_and_posix(install: Install) -> None:
    nested = install.root / "Work" / "client"
    nested.mkdir(parents=True)

    assert install.scope_for(nested) == "Work/client"
    assert install.scope_for(install.root) == ""


def test_scope_outside_the_root_means_the_whole_root(install: Install, tmp_path: Path) -> None:
    """A scheduled task may start anywhere; whole-root is the safe reading."""
    outside = tmp_path / "outside"
    outside.mkdir()

    assert install.scope_for(outside) == ""


def test_state_dir_honours_the_test_override(state_dir: Path) -> None:
    assert state_dir_matches(state_dir)


def state_dir_matches(expected: Path) -> bool:
    return state_dir() == expected.resolve()


def test_state_dir_is_outside_the_root(install: Install) -> None:
    """The revision password lives here; it must never be inside the synced tree."""
    assert install.root not in install.revision_password_path.parents
