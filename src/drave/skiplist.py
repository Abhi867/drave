"""Per-machine skip lists: what you deleted here stays deleted here.

Drave never deletes, so a file you delete locally is still on the remote, and
the next pull would bring it straight back. This module remembers that you
deleted it, so this machine stops downloading it. Nothing else changes: the
remote keeps the file, and every other machine keeps receiving it.

Two files, both inside ``.drave/`` and so never synced::

    .drave/settings/skip.txt    what this machine will not download. Plain
                                text, one root-relative path per line, and
                                safe to edit by hand.
    .drave/known-files.txt      every file this machine had after its last
                                successful transfer. Machine-written.

How a deletion is noticed
-------------------------
A path in the known list that no longer exists on disk was deleted here, since
transfers only ever add files. It is recorded under its **topmost missing
folder**, so deleting ``Work/Old`` writes one line, ``Work/Old/``, not one per
file it contained. Only paths inside the current scope are checked, because the
known list for the rest of the root was not refreshed by this run.

Bringing something back
-----------------------
Remove its line (``drave skip remove PATH``) and the next pull downloads it.
Recreating the path locally does the same thing automatically: a path that
exists again is clearly wanted again.

The mass-deletion guard
-----------------------
If most of the tracked files in scope have vanished at once, that is more
likely an unmounted disk or a moved folder than a decision. Recording them all
would quietly stop this machine downloading everything, so Drave stops and asks
for ``--accept-deletions`` instead.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from drave.filters import normalise
from drave.layout import INTERNAL_DIRS, Install

SKIP_HEADER = (
    "# Paths this PC will not download from the remote.",
    "# Drave adds a line when you delete something here; the remote and your",
    "# other PCs keep it. Delete a line (or run 'drave skip remove PATH') and",
    "# the next pull downloads it again. One path per line, relative to the root.",
)

#: The guard trips when more than this share of tracked files vanished...
MASS_DELETION_RATIO = 0.5
#: ...and at least this many did, so tidying a small folder never trips it.
MASS_DELETION_MINIMUM = 25


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
def clean(path: str) -> str | None:
    """A safe root-relative path, or ``None`` if it may not be skipped.

    A leading ``/`` is read as "from the root", the way ``.gitignore`` reads it.
    Drive letters, ``..`` and Drave's own folders are refused: a skip rule for
    ``.vault`` would stop this machine receiving its own keys.
    """
    text = normalise(path)
    if not text or ":" in text.split("/")[0]:
        return None
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    if parts[0] in INTERNAL_DIRS:
        return None
    return text


def within(path: str, scope: str) -> bool:
    return not scope or path == scope or path.startswith(scope + "/")


def covered(path: str, entries: Iterable[str]) -> bool:
    """Whether *path* is an entry, or inside one."""
    return any(path == entry or path.startswith(entry + "/") for entry in entries)


def _exists(root: Path, relative: str) -> bool:
    # lexists, so a dangling symlink still counts as present rather than deleted.
    return os.path.lexists(root / relative)


# ---------------------------------------------------------------------------
# The skip list
# ---------------------------------------------------------------------------
def load(install: Install) -> list[str]:
    """Every valid entry in ``skip.txt``. Missing or unreadable means empty."""
    try:
        lines = install.skip_list_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    entries: list[str] = []
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        entry = clean(line)
        if entry is not None and entry not in entries:
            entries.append(entry)
    return entries


def _write(install: Install, lines: Sequence[str]) -> None:
    path = install.skip_list_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _read_lines(install: Install) -> list[str]:
    try:
        return install.skip_list_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return [*SKIP_HEADER, ""]


def add(install: Install, paths: Iterable[str], *, folders: Iterable[str] = ()) -> list[str]:
    """Append *paths* not already covered. Returns what was actually added.

    Entries in *folders* are written with a trailing ``/`` so the file reads
    naturally; the slash is cosmetic and both forms behave the same.
    """
    folder_set = set(folders)
    existing = load(install)
    added: list[str] = []
    for raw in paths:
        entry = clean(raw)
        if entry is None or covered(entry, existing + added):
            continue
        added.append(entry)
    if added:
        lines = _read_lines(install)
        lines.extend(f"{entry}/" if entry in folder_set else entry for entry in added)
        _write(install, lines)
    return added


def remove(install: Install, paths: Iterable[str]) -> list[str]:
    """Remove the lines for *paths*. Returns what was actually removed.

    Comments and unrelated lines are kept exactly, since this file is meant to be
    hand-edited.
    """
    targets = {entry for entry in (clean(p) for p in paths) if entry is not None}
    if not targets:
        return []
    kept: list[str] = []
    removed: list[str] = []
    for line in _read_lines(install):
        entry = None if line.lstrip().startswith("#") else clean(line)
        if entry is not None and entry in targets:
            removed.append(entry)
            continue
        kept.append(line)
    if removed:
        _write(install, kept)
    return removed


def restored(install: Install) -> list[str]:
    """Drop entries whose path exists locally again, and return them."""
    back = [entry for entry in load(install) if _exists(install.root, entry)]
    return remove(install, back)


# ---------------------------------------------------------------------------
# Known files and deletion detection
# ---------------------------------------------------------------------------
def load_known(install: Install) -> list[str] | None:
    """The known-files list, or ``None`` if this machine has never recorded one."""
    try:
        text = install.known_files_path.read_text(encoding="utf-8")
    except OSError:
        return None
    return [line for line in text.splitlines() if line.strip()]


def save_known(install: Install, scope: str, listed: Iterable[str]) -> int:
    """Merge a fresh listing of *scope* into the known list.

    Outside the scope the old entries are kept untouched, because this run did
    not look there. Inside it, the listing replaces whatever was known, apart
    from files that are still on disk but were not listed (excluded by a filter
    this time): forgetting those would hide a later deletion.
    """
    root = install.root
    merged = {
        path
        for path in (load_known(install) or [])
        if not within(path, scope) or _exists(root, path)
    }
    for raw in listed:
        path = normalise(raw)
        if path and path.split("/")[0] not in INTERNAL_DIRS:
            merged.add(path)
    target = install.known_files_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(f"{p}\n" for p in sorted(merged)), encoding="utf-8", newline="\n")
    return len(merged)


@dataclass(frozen=True)
class Deletions:
    """What disappeared from this machine since its last transfer."""

    #: Collapsed entries, ready for the skip list: ``Work/Old`` or ``a/b.txt``.
    entries: tuple[str, ...]
    #: Of those, which are folders.
    folders: tuple[str, ...]
    #: Files that vanished, before collapsing.
    missing: int
    #: Tracked files in scope, for the mass-deletion guard.
    tracked: int

    @property
    def suspicious(self) -> bool:
        return (
            self.missing >= MASS_DELETION_MINIMUM
            and self.missing > self.tracked * MASS_DELETION_RATIO
        )


def find_deleted(install: Install, scope: str) -> Deletions:
    """Tracked files in *scope* that no longer exist, collapsed to folders."""
    root = install.root
    tracked = [p for p in (load_known(install) or []) if within(p, scope)]
    missing = [p for p in tracked if not _exists(root, p)]

    entries: list[str] = []
    folders: list[str] = []
    for path in missing:
        parts = path.split("/")
        entry = path
        # The first ancestor that is gone is what you actually deleted.
        for depth in range(1, len(parts)):
            ancestor = "/".join(parts[:depth])
            if not _exists(root, ancestor):
                entry = ancestor
                break
        if entry not in entries:
            entries.append(entry)
            if entry != path:
                folders.append(entry)

    return Deletions(
        entries=tuple(entries),
        folders=tuple(folders),
        missing=len(missing),
        tracked=len(tracked),
    )
