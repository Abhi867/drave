"""Which folder and profile names are allowed.

Both kinds of name end up as file paths — a profile names its keybundle and its
access manifest, a folder names its repository and its unlocked copy, which are
later wiped — so anything that could climb out of its directory is refused
rather than cleaned up.
"""

from __future__ import annotations

import re

from drave.errors import UsageError

#: One segment of a folder name. Starts with a letter or digit, so ``.`` and
#: ``..`` can never be one, and ends with neither a dot nor a space, which
#: Windows silently strips (two names would then share one directory).
_FOLDER_SEGMENT = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9 ._-]*[A-Za-z0-9_-])?$")
#: A profile name becomes a file name in two places, so it gets no spaces.
_PROFILE_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9_-])?$")


def folder_name(name: str) -> str:
    """*name* as a folder vault name, or raise.

    ``__`` is refused because nested names are flattened with it, and ``a/b``
    would otherwise share a directory with ``a__b``.
    """
    cleaned = name.strip().strip("/")
    segments = cleaned.split("/")
    if not cleaned or "__" in cleaned or not all(_FOLDER_SEGMENT.match(s) for s in segments):
        raise UsageError(
            f"'{name}' is not a usable folder name.",
            hint="Use letters, digits, spaces, '.', '-' and '_', with '/' between levels.",
        )
    return cleaned


def profile_name(name: str) -> str:
    """*name* as a profile name, or raise."""
    cleaned = name.strip()
    if not _PROFILE_NAME.match(cleaned):
        raise UsageError(
            f"'{name}' is not a usable profile name.",
            hint="Use letters, digits, '.', '-' and '_', for example pc2 or office-laptop.",
        )
    return cleaned


def is_profile_name(name: str) -> bool:
    return bool(_PROFILE_NAME.match(name.strip()))
