"""Narrowing an rclone filter to a subtree.

Two things independently restrict what a transfer touches:

1. **Scope** — running ``drave push`` inside a subdirectory transfers only that
   subtree, the way ``git add .`` stages only what is below you.
2. **The access manifest** — a machine may be limited to certain top-level
   paths (see :mod:`drave.manifest`).

Both end up as the same mechanism: rewriting the tail of the generated rclone
filter. This module owns that rewrite, and nothing else knows the file format.

Why the tail specifically
-------------------------
rclone evaluates filter rules top to bottom and stops at the **first match**.
:func:`drave.ignores.to_rclone_filter` therefore ends its output with
``+ /**`` — "include everything not already excluded". To restrict a transfer we
replace that catch-all with explicit includes followed by ``- /**``.

Order matters and is the whole point: the ignore rules stay *above* the
includes, so narrowing a transfer can never re-include something
``.gitignore`` excluded. Appending includes after a catch-all include, or
prepending them, would both quietly break that guarantee.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from drave import ignores
from drave.errors import DraveError
from drave.layout import Install

_CATCH_ALL = "+ /**"
_CATCH_ALL_COMMENT = "# Include everything not excluded above."


def normalise(path: str) -> str:
    """A relative, forward-slashed, unanchored path fragment."""
    return path.replace("\\", "/").strip().strip("/")


def intersect(scope: str, allowed: Iterable[str]) -> list[str]:
    """The paths that satisfy *both* the cwd scope and the allowed list.

    Three cases, and the third is the one worth stating: if the scope is
    *inside* an allowed path, the scope wins (you asked for less than you are
    permitted). If an allowed path is inside the scope, the allowed path wins
    (you asked for more than you are permitted). Anything disjoint drops out.

    A disjoint result is an empty list, which callers must treat as "transfer
    nothing" rather than "no restriction" — see *apply_empty* in
    :func:`restrict`.
    """
    scope = normalise(scope)
    result: list[str] = []
    for candidate in allowed:
        relative = normalise(candidate)
        if not relative:
            continue
        if relative == scope or relative.startswith(scope + "/"):
            chosen = relative
        elif scope.startswith(relative + "/"):
            chosen = scope
        else:
            continue
        if chosen not in result:
            result.append(chosen)
    return result


def _include_rules(paths: Sequence[str]) -> list[str]:
    """Include rules for *paths*, with the parent directories they need.

    rclone will not walk into a directory it has no include rule for, so
    including ``/Work/client/**`` without also including ``/Work/`` transfers
    nothing at all. Emitting the parent chain is not decoration; it is required.
    """
    lines: list[str] = []
    for relative in paths:
        parts = relative.split("/")
        for depth in range(1, len(parts)):
            parent = "/".join(parts[:depth])
            rule = f"+ /{parent}/"
            if rule not in lines:
                lines.append(rule)
        lines.append(f"+ /{relative}")
        lines.append(f"+ /{relative}/**")
    return lines


def _read_filter(filter_file: Path) -> list[str]:
    """The filter's lines, or raise.

    Both rewrites narrow a transfer. Skipping one because the file could not be
    read would leave the unnarrowed filter in place, and the transfer would then
    move everything -- the opposite of what was asked -- so this is an error.
    """
    try:
        return filter_file.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DraveError(
            f"could not read the generated filter {filter_file}: {exc}",
            hint="Nothing was transferred. Check the state folder is writable.",
        ) from exc


def restrict(
    filter_file: Path,
    paths: Sequence[str],
    label: str,
    *,
    include_vault: bool = False,
    apply_empty: bool = False,
) -> bool:
    """Rewrite *filter_file* so only *paths* may transfer.

    *label* is recorded as a comment so a filter file found in a log directory
    explains itself.

    *include_vault* keeps ``.vault`` transferring even under a restriction: the
    ciphertext and the manifests must reach every machine, or a machine could
    never learn what it was granted. The protected rules at the top of the
    filter (:data:`drave.ignores.PROTECTED_RULES`) still block the plaintext
    staging area and the admin keys.

    *apply_empty* makes an empty *paths* mean "transfer nothing". The default is
    the opposite, because "no manifest configured" and "manifest allows nothing"
    arrive as the same empty list from different places, and only the caller
    knows which it is holding. Guessing here is how a fail-open default becomes
    a fail-closed outage.

    Returns whether the file was changed.
    """
    allowed: list[str] = []
    for path in paths:
        relative = normalise(path)
        if relative and relative not in allowed:
            allowed.append(relative)

    if not allowed and not include_vault and not apply_empty:
        return False

    lines = _read_filter(filter_file)

    # Drop the trailing catch-all (and its comment and any blank padding) so the
    # new rules become the last word.
    while lines and (
        lines[-1].strip() in (_CATCH_ALL, "") or lines[-1].startswith(_CATCH_ALL_COMMENT[:20])
    ):
        lines.pop()

    lines.extend(["", f"# --- restricted to: {label} ---"])
    if include_vault:
        lines.extend(["+ /.vault/", "+ /.vault/**"])
    lines.extend(_include_rules(allowed))
    lines.append("- /**")

    filter_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return True


_GLOB_SPECIALS = "\\*?[]{}"


def exclude_rules(paths: Sequence[str]) -> list[str]:
    """Exclude rules for literal root-relative *paths*, each as file and folder.

    The caller may not know which a path is (a hand-written skip entry does not
    say), and excluding both costs nothing. Glob characters are escaped because
    these are names, not patterns: a folder called ``[draft]`` must not turn into
    a character class.
    """
    rules: list[str] = []
    for path in paths:
        relative = normalise(path)
        if not relative:
            continue
        escaped = "".join(f"\\{c}" if c in _GLOB_SPECIALS else c for c in relative)
        rules.extend([f"- /{escaped}", f"- /{escaped}/**"])
    return rules


def exclude_first(filter_file: Path, rules: Sequence[str], label: str) -> bool:
    """Insert exclude *rules* above every other rule in *filter_file*.

    First match wins, so placing them at the top means no ``!negation`` in a
    ``.gitignore`` and no scope or manifest include below can re-admit them.
    Returns whether the file was changed.
    """
    if not rules:
        return False
    lines = _read_filter(filter_file)

    # Keep the generated header comments on top, so the file still explains itself.
    position = 0
    while position < len(lines) and lines[position].startswith("#"):
        position += 1
    block = ["", f"# --- {label} ---", *rules]
    lines[position:position] = block

    filter_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return True


@dataclass(frozen=True)
class TransferFilter:
    """The filter a transfer will use, and what it was narrowed by."""

    path: Path
    rule_files: int
    restricted: bool
    allowed_paths: tuple[str, ...]
    notes: tuple[str, ...] = ()


def build(
    install: Install,
    *,
    scope: str = "",
    allowed: Sequence[str] | None = None,
    allowed_label: str = "",
    skipped: Sequence[str] = (),
) -> TransferFilter:
    """Generate the ignore filter, then narrow it by scope and manifest.

    *allowed* of ``None`` means "no manifest restriction"; an empty sequence
    means "the manifest permits nothing", and those are handled differently on
    purpose.

    *skipped* is this machine's skip list (see :mod:`drave.skiplist`), excluded
    ahead of everything else.
    """
    install.ensure_state_dir()
    destination = install.sync_filter_path
    rule_set = ignores.write(install.root, destination, fmt="rclone")

    exclude_first(destination, exclude_rules(skipped), "deleted on this machine (skip.txt)")

    notes = [f"{path}: {reason}" for path, reason in rule_set.unreadable]

    manifest_paths = list(allowed) if allowed is not None else None
    if scope and manifest_paths is not None:
        effective = intersect(scope, manifest_paths)
    elif scope:
        effective = [scope]
    else:
        effective = manifest_paths or []

    labels = []
    if scope:
        labels.append(f"cwd {scope}")
    if allowed_label:
        labels.append(allowed_label)

    restricted = False
    if scope or manifest_paths is not None:
        restricted = restrict(
            destination,
            effective,
            "; ".join(labels) or "explicit scope",
            # Only widen for the vault when the manifest is in play at all, and
            # never when a subtree was asked for — 'push this folder' should not
            # quietly also push the vault.
            include_vault=manifest_paths is not None and not scope,
            # A restriction was genuinely requested, so an empty intersection
            # means nothing may move. Falling back to "everything" here would
            # be the worst possible reading.
            apply_empty=True,
        )

    return TransferFilter(
        path=destination,
        rule_files=rule_set.file_count,
        restricted=restricted,
        allowed_paths=tuple(effective),
        notes=tuple(notes),
    )
