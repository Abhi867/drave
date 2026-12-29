"""Drave — never-destructive folder sync with encrypted revision history.

Drave keeps a folder backed up and mirrored across your machines using cloud
storage you already own (via `rclone`), and keeps an encrypted, deduplicated
revision history of it (via `restic`). Optionally, individual subfolders can be
sealed into per-profile vaults so a given machine can only open what its
profile holds keys for.

The public API is deliberately small. Everything a caller normally needs is:

    >>> from drave import Install
    >>> install = Install.discover()
    >>> install.root
    PosixPath('/home/you/work')

Command implementations live in the modules named after them (`sync`, `history`,
`manifest`, `vault`, …) and are wired together by :mod:`drave.cli`.
"""

from __future__ import annotations

from drave.config import Settings
from drave.errors import DraveError
from drave.layout import Install

__all__ = ["MIN_PYTHON", "Install", "Settings", "DraveError", "__version__"]

__version__ = "0.1.0"

#: The oldest Python Drave supports. Keep in step with ``requires-python`` in
#: pyproject.toml and the checks in install/install.ps1 and install/install.sh.
MIN_PYTHON = (3, 12)
