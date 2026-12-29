"""Filesystem helpers with sharp edges, kept in one place.

The wipe and the dangerous-target check can destroy data, which is exactly why
they are not inlined at their call sites. The private writers are here for the
same reason in reverse: a key written with default permissions is readable by
every account on the machine.
"""

from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path

#: How much of each file is overwritten: the first megabyte only, so a wipe never
#: rewrites gigabytes. Anything past it in a larger file is not overwritten.
_OVERWRITE_LIMIT = 1 << 20


def secure_wipe(path: Path) -> None:
    """Overwrite then delete a tree, best effort.

    **This is not a guarantee, and saying so is the point.** On SSDs,
    wear-levelling means the block you overwrote is very likely not the block
    that held the data; on copy-on-write filesystems (APFS, Btrfs, ZFS) the
    original extent may survive in a snapshot. Full-disk encryption is the real
    defence, and this is a best-effort tidy-up of a plaintext staging area that
    should not have existed for long anyway.

    Only the first 1 MiB of each file is overwritten, so the rest of a larger
    file can still be recovered from the disk. It is still worth doing: it
    destroys small files and the start of large ones, and removes the plaintext
    from the filesystem's view immediately.
    """
    if not path.exists():
        return
    for directory, _subdirs, filenames in os.walk(path):
        for name in filenames:
            target = Path(directory) / name
            try:
                size = target.stat().st_size
                with target.open("r+b", buffering=0) as handle:
                    handle.write(os.urandom(min(size, _OVERWRITE_LIMIT)))
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                # A file we cannot open is a file we cannot overwrite; the
                # removal below is still worth attempting.
                continue
    shutil.rmtree(path, ignore_errors=True)


def write_private(path: Path, data: str | bytes) -> None:
    """Write *data* to a file only the current user can read.

    For a new file the mode is set when it is created, not after, so there is
    no moment at which a key sits on disk readable by other users. An existing
    file is written under its old mode first and tightened afterwards. On Windows the mode
    only controls the read-only flag; the per-user profile directory is what
    keeps the file private there.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(payload)
    # An existing file keeps its old mode through O_CREAT, so tighten it too.
    with contextlib.suppress(OSError):
        path.chmod(0o600)


def make_private_dir(path: Path) -> None:
    """Create *path* (and parents) so only the current user can list or enter it."""
    path.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        path.chmod(0o700)


def is_dangerous_target(path: Path) -> bool:
    """Whether deleting *path* would obviously be a catastrophe.

    Guards against a misconfigured root pointing at a home directory or a drive
    root. Not a complete safety net — nothing can be — but it catches the
    failure mode that an empty or unset configuration value actually produces.
    """
    resolved = path.expanduser().resolve()
    home = Path.home().resolve()
    if resolved == home:
        return True
    if resolved == Path(resolved.anchor):
        return True
    # A path with nothing below the drive/root anchor is a root by another name.
    return len(resolved.parts) <= 1
