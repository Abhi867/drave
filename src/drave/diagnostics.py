"""``drave status`` and ``drave doctor`` — read-only, and safe to run anywhere.

``status`` answers "is this working?" in one screen. ``doctor`` answers "why
isn't it?" as a checklist with a non-zero exit code when something is broken, so
it is usable from a monitoring script and not only by a human.

Neither command changes your files or settings. That is a hard rule: the command
you reach for when something is already wrong must not be able to make it worse.
The one write is ``.drave/admin.pub.pin``: checking the access manifest pins the
admin key the first time it verifies a signature (see :mod:`drave.trust`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from drave import MIN_PYTHON, manifest, scheduler
from drave.config import Settings
from drave.console import Console
from drave.console import console as default_console
from drave.errors import ConfigurationError
from drave.history import RevisionStore
from drave.ignores import REQUIRED_IGNORE_RULES
from drave.layout import Install, locate_root
from drave.processes import Rclone, Runner, SubprocessRunner, have_tool

_MIN = ".".join(str(part) for part in MIN_PYTHON)


class Level(StrEnum):
    PASS = "PASS"  # noqa: S105 - a check level, not a password
    WARN = "WARN"
    FAIL = "FAIL"


@dataclass(frozen=True)
class Check:
    level: Level
    name: str
    detail: str


@dataclass
class Diagnostics:
    install: Install | None
    console: Console = field(default_factory=lambda: default_console)
    runner: Runner = field(default_factory=SubprocessRunner)

    # -- individual probes -------------------------------------------------
    def _rclone(self) -> Rclone:
        return Rclone(runner=self.runner)

    def remote_state(self) -> tuple[str, bool]:
        if self.install is None:
            return "no Drave root", False
        if not have_tool("rclone"):
            return "rclone is not installed", False
        name = self.install.settings.remote_name
        rclone = self._rclone()
        if not rclone.remote_configured(name):
            return f"remote '{name}' is not configured", False
        result = rclone.remote_reachable(name)
        if result.returncode == 124:
            return "the connection check timed out", False
        if not result.ok:
            return f"unreachable -- run: rclone config reconnect {name}:", False
        return "connected", True

    def revision_state(self, *, deep: bool = False) -> tuple[str, bool]:
        if self.install is None:
            return "no Drave root", False
        if not self.install.settings.revisions:
            return "disabled in settings", True
        if not have_tool("restic"):
            return "restic is not installed", False
        store = RevisionStore(self.install, runner=self.runner, console=self.console)
        if not store.has_password():
            return (
                f"password file missing: {store.password_path} -- run 'drave init', "
                'or set "revisions": false in settings.json'
            ), False
        if deep and not store.can_open():
            return "the repository could not be opened with the local password", False
        return "ready", True

    def vault_state(self) -> str:
        if self.install is None:
            return "no Drave root"
        from drave.vault import VaultPaths

        paths = VaultPaths(self.install.vault_dir)
        if not paths.exists():
            return "not configured"
        if not paths.session.is_file():
            return "locked"
        from drave.vault.service import VaultService

        session = VaultService(self.install, console=self.console).current_session()
        if session is None:
            return "locked"
        return f"unlocked as {session.profile} ({len(session.folders)} folder(s))"

    def schedule_state(self) -> scheduler.ScheduleStatus:
        if self.install is None:
            return scheduler.ScheduleStatus(False, "no Drave root")
        return scheduler.for_platform(self.install, self.runner).status()

    def settings_state(self) -> Check:
        if self.install is None:
            return Check(Level.FAIL, "Settings", "no Drave root")
        if not self.install.settings_path.is_file():
            return Check(
                Level.WARN,
                "Settings",
                f"no file at {self.install.settings_path}; built-in defaults are active",
            )
        if self.install.settings_warnings:
            return Check(
                Level.WARN, "Settings", "; ".join(self.install.settings_warnings)
            )
        return Check(Level.PASS, "Settings", str(self.install.settings_path))

    def ignore_state(self) -> Check:
        """Check the safety rules that keep secrets out of the transfer."""
        if self.install is None:
            return Check(Level.FAIL, "Safety exclusions", "no Drave root")
        path = self.install.root / ".gitignore"
        if not path.is_file():
            return Check(
                Level.FAIL,
                "Safety exclusions",
                f"missing {path} -- required rules are not in effect",
            )
        try:
            present = {
                line.strip().replace("\\", "/")
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            }
        except OSError as exc:
            return Check(Level.FAIL, "Safety exclusions", f"cannot read {path}: {exc}")
        missing = [rule for rule in REQUIRED_IGNORE_RULES if rule not in present]
        if missing:
            return Check(
                Level.FAIL, "Safety exclusions", "missing rules: " + ", ".join(missing)
            )
        return Check(Level.PASS, "Safety exclusions", "local-only paths are excluded")

    def manifest_state(self) -> Check:
        if self.install is None:
            return Check(Level.WARN, "Access manifest", "no Drave root")
        profile = self.install.settings.profile
        if not profile:
            return Check(Level.PASS, "Access manifest", "no profile set; everything syncs")
        allowance = manifest.allowance(self.install, profile)
        if allowance.warnings:
            return Check(Level.WARN, "Access manifest", "; ".join(allowance.warnings))
        if allowance.paths is None:
            return Check(
                Level.WARN,
                "Access manifest",
                f"profile '{profile}' has no manifest; everything syncs",
            )
        signed = "signed" if allowance.grants_verified else "unsigned grants"
        return Check(
            Level.PASS,
            "Access manifest",
            f"{profile}: {len(allowance.paths)} allowed path(s), {signed}",
        )

    # -- commands ----------------------------------------------------------
    def status(self) -> int:
        if self.install is None:
            self.console.error("No Drave root found here or in any parent directory.")
            self.console.detail("Create one with: drave init-root")
            return ConfigurationError("").exit_code

        install = self.install
        remote, _ = self.remote_state()
        revisions, _ = self.revision_state()

        self.console.plain("Drave")
        self.console.plain(f"  root      : {install.root}")
        self.console.plain(f"  scope     : {install.describe_scope(install.scope_for())}")
        self.console.plain(f"  remote    : {install.settings.remote}")
        self.console.plain(f"  connection: {remote}")
        self.console.plain(f"  profile   : {install.settings.profile or '(none)'}")
        self.console.plain(f"  revisions : {revisions}")
        self.console.plain(f"  vault     : {self.vault_state()}")
        self.console.plain(f"  schedule  : {self.schedule_state().detail}")
        self.console.plain(f"  last sync : {_modified(install.transfer_log_path)}")
        self.console.plain(f"  last auto : {_modified(install.autopush_log_path)}")

        for warning in install.settings_warnings:
            self.console.warn(warning)
        return 0

    def doctor(self) -> int:
        checks: list[Check] = []

        import sys

        version = ".".join(str(part) for part in sys.version_info[:3])
        checks.append(
            Check(
                Level.PASS if sys.version_info >= MIN_PYTHON else Level.FAIL,
                "Python",
                f"{version} ({sys.executable})"
                + ("" if sys.version_info >= MIN_PYTHON else f"; Drave needs {_MIN} or newer"),
            )
        )

        if self.install is None:
            checks.append(
                Check(Level.FAIL, "Drave root", "not found; run 'drave init-root'")
            )
            return self._render(checks)

        install = self.install
        checks.append(
            Check(
                Level.PASS if install.root.is_dir() else Level.FAIL,
                "Drave root",
                str(install.root),
            )
        )
        checks.append(self.settings_state())
        checks.append(self.ignore_state())
        checks.append(self.manifest_state())

        for package in ("yaml", "cryptography"):
            try:
                __import__(package)
                checks.append(Check(Level.PASS, f"Python package: {package}", "installed"))
            except ImportError:
                checks.append(
                    Check(
                        Level.WARN,
                        f"Python package: {package}",
                        "missing -- vault and manifest features are unavailable",
                    )
                )

        if not have_tool("rclone"):
            checks.append(Check(Level.FAIL, "rclone", "not found on PATH"))
        else:
            detail, ready = self.remote_state()
            checks.append(
                Check(Level.PASS if ready else Level.FAIL, "Remote", detail)
            )

        detail, ready = self.revision_state(deep=True)
        if ready:
            level = Level.PASS
        elif not install.settings.revisions:
            level = Level.WARN
        else:
            level = Level.FAIL
        checks.append(Check(level, "Revisions", detail))

        schedule = self.schedule_state()
        checks.append(
            Check(
                Level.PASS if schedule.registered else Level.WARN,
                "Scheduler",
                schedule.detail,
            )
        )

        log = install.transfer_log_path
        checks.append(
            Check(
                Level.PASS if log.is_file() else Level.WARN,
                "Last sync activity",
                _modified(log) if log.is_file() else "no transfer log yet",
            )
        )
        return self._render(checks)

    def _render(self, checks: list[Check]) -> int:
        self.console.plain("Drave doctor")
        for check in checks:
            line = f"  {check.level.value:4}  {check.name}: {check.detail}"
            if check.level is Level.FAIL:
                self.console.error(line)
            elif check.level is Level.WARN:
                self.console.plain(line)
            else:
                self.console.plain(line)

        failures = sum(1 for c in checks if c.level is Level.FAIL)
        warnings = sum(1 for c in checks if c.level is Level.WARN)
        self.console.plain("")
        if failures:
            self.console.error(f"{failures} failure(s), {warnings} warning(s).")
            return 1
        self.console.ok(f"Healthy ({warnings} warning(s)).")
        return 0


def _modified(path: Path) -> str:
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return "never"
    return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d %H:%M:%S")


def build(
    console: Console | None = None,
    runner: Runner | None = None,
    root: str | Path | None = None,
) -> Diagnostics:
    """A :class:`Diagnostics` that tolerates there being no Drave root.

    Every other command may reasonably refuse to run without a root. `status` and
    `doctor` must still work, because "I have no root" is one of the answers the
    user came here for — which is why these two cannot go through the usual
    discovery helper, and why `root` is accepted explicitly rather than being
    read from the environment.
    """
    located = Path(root).expanduser() if root else locate_root()
    install = Install.at(located) if located is not None and located.is_dir() else None
    return Diagnostics(
        install=install,
        console=console or default_console,
        runner=runner or SubprocessRunner(),
    )


def write_default_settings(root: Path) -> Path:
    """Create ``<root>/.drave/settings/settings.json`` if it is absent."""
    path = root / ".drave" / "settings" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(Settings().to_json() + "\n", encoding="utf-8", newline="\n")
    return path


#: Starter exclusions written alongside the required safety rules. These are the
#: things nobody wants backed up and everybody forgets to exclude.
STARTER_IGNORE_RULES = (
    "node_modules/",
    "__pycache__/",
    ".venv/",
    "venv/",
    "dist/",
    "build/",
    "out/",
    "*.log",
    "*.tmp",
    ".DS_Store",
    "Thumbs.db",
)


def ensure_safety_rules(root: Path) -> tuple[Path, list[str]]:
    """Guarantee the root ``.gitignore`` carries the required exclusions.

    ``doctor`` treats a missing rule here as a FAIL, because each one prevents
    uploading something that would defeat the design -- per-machine settings, the
    decrypted plaintext staging area, or the admin keys. Setup must therefore
    *provide* them: creating a root and then immediately failing your own health
    check is a bug, not a prompt.

    Appends only what is missing, and never rewrites an existing file's contents,
    since that file is the user's exclude list as well as ours.

    Returns the path and the rules that were added.
    """
    path = root / ".gitignore"
    try:
        existing_text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        existing_text = ""

    present = {
        line.strip().replace("\\", "/")
        for line in existing_text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    missing = [rule for rule in REQUIRED_IGNORE_RULES if rule not in present]
    if not missing:
        return path, []

    block = [
        "",
        "# --- required by drave: these must never reach the remote ---",
        "# .drave/           per-machine settings and the root marker",
        "# .vault/unlocked/  decrypted plaintext while a vault is open",
        "# .vault/.session*  which folders are currently open",
        "# .vault/admin.*    the root of trust; admin machine only",
        *missing,
    ]
    if not existing_text.strip():
        # A brand new file: seed the usual suspects too, so the first backup does
        # not carry a node_modules tree.
        block += [
            "",
            "# --- starter exclusions: edit freely, these are only a default ---",
            *STARTER_IGNORE_RULES,
        ]

    separator = "" if existing_text.endswith("\n") or not existing_text else "\n"
    path.write_text(
        existing_text + separator + "\n".join(block) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return path, missing
