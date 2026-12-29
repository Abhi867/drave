"""Where everything lives, and how a Drave root is found.

The single most important idea in this module is the **split between code, data
and state**, because it is what removes the "which copy is right?" question that
sync tools normally suffer from:

=================================  ==========================  =======================
What                               Where                       How it travels
=================================  ==========================  =======================
The code (this package)            site-packages / a clone     ``pip`` / ``git pull``
Your files                         the Drave root              cloud sync
Encrypted vaults                   ``<root>/.vault``           cloud sync
Per-machine settings               ``<root>/.drave/settings``  never
Logs, filters, revision password   an OS state directory       never
=================================  ==========================  =======================

Nothing travels by two routes, so nothing can arrive twice and disagree.

Root discovery mirrors how ``git`` finds ``.git``: walk up from the current
directory looking for a ``.drave`` marker. That is what lets one installed
``drave`` command serve several roots on the same machine — the command acts on
whichever root you are standing in, not on whichever one was installed first.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from drave.config import Settings
from drave.errors import ConfigurationError

#: Marker directory that identifies a Drave root. Holds per-machine settings.
CONTROL_DIR = ".drave"
#: Encrypted per-profile vaults. Beside the marker, not inside it, because the
#: marker never syncs and the vaults must.
VAULT_DIR = ".vault"

_STATE_DIR_NAME = "drave"

#: Names never treated as user content: skipped when walking for ``.gitignore``
#: files, and when deciding what a machine "owns".
INTERNAL_DIRS = frozenset({CONTROL_DIR, VAULT_DIR, ".git"})


def state_dir() -> Path:
    """Per-machine logs, generated filters and the revision password.

    Deliberately outside the synced tree. These are machine-local facts, and
    the revision password in particular must not be uploaded to the same place
    as the data it encrypts.

    ``DRAVE_STATE_DIR`` overrides it, which is what the test suite uses instead
    of writing to a real user profile.
    """
    override = os.environ.get("DRAVE_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or "~")
    elif sys.platform == "darwin":
        base = Path("~/Library/Application Support")
    else:
        base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state")
    return base.expanduser() / _STATE_DIR_NAME


def locate_root(start: Path | None = None) -> Path | None:
    """Find the Drave root that owns *start*, or ``None``.

    ``DRAVE_ROOT`` wins when set — the OS scheduler needs to name a root
    explicitly, since a scheduled task has no meaningful working directory.
    """
    override = os.environ.get("DRAVE_ROOT")
    if override:
        candidate = Path(override).expanduser()
        return candidate.resolve() if candidate.is_dir() else candidate

    current = (start or Path.cwd()).expanduser().resolve()
    for directory in (current, *current.parents):
        if (directory / CONTROL_DIR).is_dir():
            return directory
    return None


@dataclass(frozen=True)
class Install:
    """One Drave root and the settings that apply to it."""

    root: Path
    settings: Settings
    #: Warnings raised while loading the settings file, for ``doctor`` to show.
    settings_warnings: tuple[str, ...] = ()

    # -- construction ------------------------------------------------------
    @classmethod
    def at(cls, root: Path) -> Install:
        """Build an install for a known root, without searching."""
        root = root.expanduser().resolve()
        settings, warnings = Settings.load(cls._settings_path(root))
        return cls(root=root, settings=settings, settings_warnings=tuple(warnings))

    @classmethod
    def discover(cls, start: Path | None = None) -> Install:
        """Find the owning root, or explain how to make one."""
        root = locate_root(start)
        if root is None:
            raise ConfigurationError(
                "no Drave root found here or in any parent directory.",
                hint=(
                    "Create one with 'drave init-root' in the folder you want "
                    "synced, or set DRAVE_ROOT to an existing root."
                ),
            )
        if not root.is_dir():
            raise ConfigurationError(
                f"DRAVE_ROOT points at {root}, which is not a directory."
            )
        return cls.at(root)

    @staticmethod
    def _settings_path(root: Path) -> Path:
        return root / CONTROL_DIR / "settings" / "settings.json"

    # -- paths inside the root --------------------------------------------
    @property
    def control_dir(self) -> Path:
        return self.root / CONTROL_DIR

    @property
    def settings_path(self) -> Path:
        return self._settings_path(self.root)

    @property
    def skip_list_path(self) -> Path:
        """What this machine will not download. Per machine, hand-editable."""
        return self.control_dir / "settings" / "skip.txt"

    @property
    def known_files_path(self) -> Path:
        """Files this machine had after its last transfer, to spot deletions.

        In the root rather than the state directory because it describes this
        root, and the state directory is shared by every root on the machine.
        """
        return self.control_dir / "known-files.txt"

    @property
    def admin_pin_path(self) -> Path:
        """The admin key this machine trusts (see :mod:`drave.trust`). Never synced."""
        return self.control_dir / "admin.pub.pin"

    @property
    def vault_dir(self) -> Path:
        """Encrypted vaults. ``DRAVE_VAULT_ROOT`` relocates them (portable disks)."""
        override = os.environ.get("DRAVE_VAULT_ROOT")
        if override:
            return Path(override).expanduser().resolve()
        return self.root / VAULT_DIR

    @property
    def access_dir(self) -> Path:
        """Per-profile transfer manifests. Inside the vault, so they sync."""
        return self.vault_dir / "access"

    # -- paths outside the root (machine-local) ---------------------------
    @property
    def state_dir(self) -> Path:
        return state_dir()

    @property
    def sync_filter_path(self) -> Path:
        return self.state_dir / "sync-filter.txt"

    @property
    def revision_excludes_path(self) -> Path:
        return self.state_dir / "revision-excludes.txt"

    @property
    def revision_password_path(self) -> Path:
        """The only key to the encrypted revision history. Never synced."""
        return self.state_dir / "revision-password.txt"

    @property
    def transfer_log_path(self) -> Path:
        return self.state_dir / "last-run.log"

    @property
    def autopush_log_path(self) -> Path:
        return self.state_dir / "autopush.log"

    @property
    def local_history_dir(self) -> Path:
        """Where a pull moves files it is about to overwrite."""
        return self.state_dir / "local-history"

    # -- behaviour ---------------------------------------------------------
    def ensure_state_dir(self) -> Path:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        return self.state_dir

    def scope_for(self, cwd: Path | None = None) -> str:
        """*cwd* as a root-relative, forward-slashed path.

        Empty means "the whole root". This is what lets ``drave push`` inside a
        subdirectory transfer only that subtree while keeping its position in
        the remote layout — the scope becomes an rclone include rule, not a new
        transfer root.
        """
        current = (cwd or Path.cwd()).expanduser().resolve()
        try:
            relative = current.relative_to(self.root)
        except ValueError:
            # Outside the root entirely (e.g. a scheduled task started in
            # C:\Windows\System32). Whole-root scope is the safe reading.
            return ""
        text = relative.as_posix()
        return "" if text == "." else text.strip("/")

    def describe_scope(self, scope: str) -> str:
        return scope or "(whole root)"
