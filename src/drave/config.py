"""Per-machine settings.

Two rules shape this module.

**Settings are data, not globals.** The previous design read the settings file
at import time into module-level constants (``REMOTE``, ``PROFILE``, …). That
made the values impossible to vary: tests had to reach in and rebind module
attributes, and a machine hosting two Drave roots could only ever see one set of
settings, because whichever was read first won for the life of the process.
:class:`Settings` is a frozen dataclass loaded from an explicit path instead.

**A bad settings file must never stop a backup.** This file is hand-edited, and
the scheduled push runs unattended at 23:17 with nobody watching. So loading
*never* raises: unparseable JSON, wrong types and unknown keys all degrade to
the built-in defaults and are reported as warnings, which ``drave doctor``
surfaces. Refusing to run would turn a typo into weeks of missed backups.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields, replace
from pathlib import Path

_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class Settings:
    """What this machine does, as opposed to what every machine does.

    This file is deliberately never synced. Each machine keeps its own, so a
    laptop can push at a different time, or act as a different profile, without
    editing anything on the desktop.
    """

    #: Where live files go. ``<rclone remote>:<path>``.
    remote: str = "gdrive:drave/current"
    #: Where files overwritten by a transfer are moved, instead of discarded.
    history_base: str = "gdrive:drave/history"
    #: Path *within* the remote for the restic repository.
    revision_repo_path: str = "drave/revisions"
    #: Local time, 24-hour, for the unattended push.
    push_time: str = "23:17"
    #: Skip the unattended push below this battery percentage.
    battery_min: int = 20
    #: Whether the unattended push also records a revision first.
    revisions: bool = True
    #: Which vault profile this machine claims to be.
    #:
    #: A *selector only*. It names the keybundle to attempt; the profile's
    #: password is what actually opens anything. Editing this line grants
    #: nothing, which is why it is safe to keep in a plain-text file.
    profile: str = ""

    # -- derived ----------------------------------------------------------
    @property
    def remote_name(self) -> str:
        """The rclone remote alone, e.g. ``gdrive`` from ``gdrive:drave/current``."""
        return self.remote.split(":", 1)[0]

    @property
    def revision_repository(self) -> str:
        """The restic repository URL, reusing the rclone remote as its backend.

        Going through rclone means restic inherits the OAuth token that is
        already configured, so there is no second credential to manage and no
        ``.git``-style metadata directory riding along inside the synced tree.
        """
        return f"rclone:{self.remote_name}:{self.revision_repo_path}"

    # -- loading ----------------------------------------------------------
    @classmethod
    def load(cls, path: Path) -> tuple[Settings, list[str]]:
        """Read *path* over the defaults.

        Returns the settings and a list of human-readable warnings. Never
        raises.
        """
        warnings: list[str] = []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls(), [f"no settings file at {path}; using built-in defaults"]
        except (OSError, ValueError) as exc:
            return cls(), [
                f"{path} could not be read ({exc}); using built-in defaults"
            ]

        if not isinstance(raw, dict):
            return cls(), [f"{path} must contain a JSON object; using defaults"]

        known = {f.name: f for f in fields(cls)}
        accepted: dict[str, object] = {}
        for key, value in raw.items():
            # JSON has no comment syntax, so an underscore prefix is the usual
            # convention for annotating a settings file. Treat those keys as
            # comments rather than nagging about them on every command.
            if key.startswith("_"):
                continue
            field_def = known.get(key)
            if field_def is None:
                warnings.append(f"unknown setting '{key}' ignored")
                continue
            # A blank value means "I do not care", not "use empty string".
            # Deleting a line and emptying it should behave the same way.
            if value is None or value == "":
                continue
            coerced, problem = _coerce(key, value, field_def.type)
            if problem:
                warnings.append(problem)
                continue
            accepted[key] = coerced

        settings = replace(cls(), **accepted)  # type: ignore[arg-type]
        return settings, warnings + settings.validate()

    def validate(self) -> list[str]:
        """Warnings about values that parsed but do not make sense."""
        problems: list[str] = []
        if ":" not in self.remote:
            problems.append(
                f"remote '{self.remote}' has no ':' -- expected <remote>:<path>"
            )
        if not _TIME_PATTERN.match(self.push_time):
            problems.append(
                f"push_time '{self.push_time}' is not a 24-hour HH:MM time; "
                f"the scheduler will fall back to {Settings.push_time}"
            )
        if not 0 <= self.battery_min <= 100:
            problems.append(f"battery_min {self.battery_min} is outside 0-100")
        return problems

    @property
    def effective_push_time(self) -> str:
        """``push_time`` if usable, otherwise the default.

        The scheduler needs a value it can hand to the OS, and an invalid one
        would otherwise surface as an opaque error from ``schtasks``/``cron``.
        """
        return self.push_time if _TIME_PATTERN.match(self.push_time) else Settings.push_time

    def to_json(self) -> str:
        return json.dumps(
            {f.name: getattr(self, f.name) for f in fields(self)},
            indent=2,
            sort_keys=True,
        )


def _coerce(key: str, value: object, expected: object) -> tuple[object, str | None]:
    """Best-effort type coercion with an explanation when it fails.

    JSON gives us bool/int/str already, so this only has to catch genuine
    mistakes — ``"battery_min": "20"`` from someone quoting everything, or
    ``"revisions": "no"``, which is the interesting one: naive truthiness would
    read that as *enabled*.
    """
    name = expected if isinstance(expected, str) else getattr(expected, "__name__", "str")

    if name == "bool":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"true", "yes", "y", "1", "on"}:
                return True, None
            if lowered in {"false", "no", "n", "0", "off"}:
                return False, None
        return None, f"setting '{key}' must be true or false (got {value!r})"

    if name == "int":
        if isinstance(value, bool):  # bool is an int subclass; almost never meant
            return None, f"setting '{key}' must be a number (got {value!r})"
        if isinstance(value, int):
            return value, None
        try:
            return int(str(value).strip()), None
        except ValueError:
            return None, f"setting '{key}' must be a number (got {value!r})"

    if not isinstance(value, str):
        return None, f"setting '{key}' must be text (got {value!r})"
    return value, None
