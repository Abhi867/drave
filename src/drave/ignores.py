"""``.gitignore`` as the single source of truth for "do not copy this".

Drave never asks you to maintain a second exclude list. Whatever git ignores —
``node_modules``, build output, virtualenvs, logs — is exactly what should stay
out of a backup, and you have already written it down. So this module reads
every ``.gitignore`` in the tree (root *and* nested) and translates the union
into whatever the tool downstream wants.

Structure
---------
There is one parser and several emitters::

    .gitignore files ──▶ [IgnoreRule] ──┬──▶ rclone --filter-from
                                        ├──▶ restic --exclude-file
                                        └──▶ Syncthing .stignore

This replaced two separate scripts that each re-implemented the parse. They had
already drifted: only one of them skipped the ``.drave`` control directory while
walking, so the control directory's *own* ``.gitignore`` — rules about which
source files git should track — leaked into the exclude list that decided which
of your files got backed up.

Honest limits
-------------
git matches patterns per-directory against the path relative to the
``.gitignore`` that declared them. rclone, restic and Syncthing match against
the full path. Common rules translate exactly; a deeply-anchored nested pattern
is emitted with its directory prefix, which covers real-world usage but is not a
bit-perfect reimplementation of git's matcher. Drave's failure mode here is
"copies a file you would rather it skipped", never "skips a file you needed".
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from drave.layout import INTERNAL_DIRS

#: Directories never descended into when collecting rules.
#:
#: ``.git`` because its contents are not user content, and ``.drave`` because
#: its ``.gitignore`` describes what *git* should track in the tooling repo,
#: which has nothing to do with which of your files reach the cloud.
SKIP_DIRS = INTERNAL_DIRS - {".vault"}

#: Paths that must never leave the machine, whatever any ``.gitignore`` says.
#: Each one would defeat the design if it travelled:
#:
#: ``.drave/``            per-machine settings, and the marker itself
#: ``.vault/unlocked/``   decrypted plaintext
#: ``.vault/.session*``   which folders are currently open
#: ``.vault/admin.*``     the root of trust
#:
#: They are also written into the root ``.gitignore`` so git and a reader see
#: them, but the emitters do not rely on that copy: a ``!`` line elsewhere could
#: re-include them, so every emitter places these where no user rule can win.
REQUIRED_IGNORE_RULES = (
    ".drave/",
    ".vault/unlocked/",
    ".vault/.session.json",
    ".vault/admin.key",
    ".vault/admin.keystore",
)

#: Further paths no emitter lets through, which are not demanded in the root
#: ``.gitignore`` (an existing root would otherwise fail ``doctor`` until
#: re-initialised). Neither is ever worth syncing:
#:
#: ``*.building/``   a rotated repository still being written
#: ``locks/``        restic's lock files. Sync never deletes, so a lock that
#:                   reached the remote would keep coming back and block the
#:                   folder on every machine. restic recreates the directory.
PROTECTED_RULES = (
    *REQUIRED_IGNORE_RULES,
    ".vault/vaults/*.building/",
    ".vault/vaults/*/locks/",
)


@dataclass(frozen=True)
class IgnoreRule:
    """One parsed ``.gitignore`` line, normalised.

    Keeping this as data rather than immediately emitting strings is what makes
    three output formats cheap: each emitter is a pure function of these fields,
    and the fiddly parsing is tested once.
    """

    #: Root-relative directory of the declaring file: ``""`` or ``"web/app/"``.
    prefix: str
    #: The pattern with ``!``, leading ``/`` and trailing ``/`` removed.
    body: str
    #: ``!pattern`` — re-includes something an earlier rule excluded.
    negated: bool
    #: ``pattern/`` — matches directories only.
    dir_only: bool
    #: Whether the pattern is fixed to *prefix* rather than matching at any depth.
    anchored: bool


def parse_line(line: str, prefix: str = "") -> IgnoreRule | None:
    """Parse one ``.gitignore`` line, or ``None`` for blanks and comments."""
    text = line.rstrip("\n").rstrip("\r").strip()
    if not text or text.startswith("#"):
        return None

    negated = text.startswith("!")
    body = text[1:] if negated else text

    # git lets you escape a leading '#' or '!' that you meant literally.
    if body.startswith(("\\#", "\\!")):
        body = body[1:]

    dir_only = body.endswith("/")
    body = body.rstrip("/")
    if not body:
        return None

    # git anchors a pattern to the declaring directory when it contains a
    # slash anywhere other than at the end. "docs/build" is anchored;
    # "build" matches at any depth.
    leading_slash = body.startswith("/")
    has_internal_slash = "/" in body
    if leading_slash:
        body = body[1:]
    if not body:
        return None

    return IgnoreRule(
        prefix=prefix,
        body=body,
        negated=negated,
        dir_only=dir_only,
        anchored=leading_slash or has_internal_slash,
    )


def _relative_prefix(directory: Path, root: Path) -> str:
    """Root-relative prefix for a declaring directory: ``""`` or ``"web/app/"``."""
    relative = directory.resolve().relative_to(root.resolve()).as_posix()
    if relative in (".", ""):
        return ""
    return relative.rstrip("/") + "/"


def iter_ignore_files(root: Path, *, skip: Iterable[str] = SKIP_DIRS) -> Iterator[Path]:
    """Yield every ``.gitignore`` under *root*, skipping internal directories."""
    skip_set = set(skip)
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = list(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir() and not entry.is_symlink():
                if entry.name not in skip_set:
                    stack.append(entry)
            elif entry.name == ".gitignore":
                yield entry


@dataclass(frozen=True)
class RuleSet:
    """Every rule found under a root, with the files they came from."""

    rules: tuple[IgnoreRule, ...]
    sources: tuple[Path, ...]
    #: Files that existed but could not be read, so callers can warn.
    unreadable: tuple[tuple[Path, str], ...] = ()

    @property
    def file_count(self) -> int:
        return len(self.sources)


def _depth_then_path(path: Path) -> tuple[int, Path]:
    return len(path.parts), path


def collect(root: Path, *, skip: Iterable[str] = SKIP_DIRS) -> RuleSet:
    """Parse every ``.gitignore`` under *root* into one rule set."""
    root = root.expanduser().resolve()
    rules: list[IgnoreRule] = []
    sources: list[Path] = []
    unreadable: list[tuple[Path, str]] = []

    # Shallowest first, so a nested file's rules come later and, as in git,
    # take precedence over the root's.
    for ignore_file in sorted(iter_ignore_files(root, skip=skip), key=_depth_then_path):
        try:
            content = ignore_file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            unreadable.append((ignore_file, str(exc)))
            continue
        sources.append(ignore_file)
        prefix = _relative_prefix(ignore_file.parent, root)
        for line in content.splitlines():
            rule = parse_line(line, prefix)
            if rule is not None:
                rules.append(rule)

    return RuleSet(tuple(rules), tuple(sources), tuple(unreadable))


# ---------------------------------------------------------------------------
# Emitters
#
# Each returns the complete file contents as a list of lines. They differ in
# how they anchor, and getting that wrong fails silently — a pattern that never
# matches simply backs up more than you wanted — so each is covered by tests.
# ---------------------------------------------------------------------------

_GENERATED_BY = "# Generated by drave. Do not edit; regenerated on every run."
_SOURCE_NOTE = "# Source of truth: the .gitignore files in your Drave root."


def _required_rules() -> list[IgnoreRule]:
    return [rule for line in PROTECTED_RULES if (rule := parse_line(line)) is not None]


def _dedupe(lines: Iterable[str], seen: set[str]) -> Iterator[str]:
    for line in lines:
        if line not in seen:
            seen.add(line)
            yield line


def to_rclone_filter(rule_set: RuleSet) -> list[str]:
    """An rclone ``--filter-from`` file.

    rclone evaluates rules top to bottom, **first match wins**, against the
    path relative to the transfer root with a leading ``/`` anchoring there.
    The file therefore ends with ``+ /**`` so anything not explicitly excluded
    is included; :mod:`drave.filters` replaces that catch-all when it needs to
    narrow a transfer to a subtree.

    git is the opposite, **last match wins**, so the ``.gitignore`` rules are
    emitted in reverse: a later ``!keep.log`` then precedes the ``*.log`` it
    overrides. :data:`REQUIRED_IGNORE_RULES` go before all of them, where no
    ``!`` line can re-include them.
    """
    seen: set[str] = set()
    out = [
        _GENERATED_BY,
        _SOURCE_NOTE,
        "",
        "# Version history belongs to restic, so loose .git objects never travel.",
        "# Copying a live .git as ordinary files under newer-wins rules can",
        "# interleave objects from two machines and corrupt the repository.",
    ]
    out.extend(_dedupe(["- /**/.git/**", "- /**/.git"], seen))
    out.append("")
    out.append("# Never transferred, whatever any .gitignore says.")
    for rule in _required_rules():
        out.extend(_dedupe(_rclone_globs(rule, "-"), seen))
    out.append("")
    out.append("# .gitignore rules, last first: git lets the last match win.")

    current_source: str | None = None
    for rule, source in _rules_with_sources(rule_set, reverse=True):
        if source != current_source:
            out.append(f"# --- from {source} ---")
            current_source = source
        sign = "+" if rule.negated else "-"
        out.extend(_dedupe(_rclone_globs(rule, sign), seen))

    out.extend(["", "# Include everything not excluded above.", "+ /**"])
    return out


def _rclone_globs(rule: IgnoreRule, sign: str) -> list[str]:
    if rule.anchored:
        base = f"/{rule.prefix}{rule.body}"
        if rule.dir_only:
            return [f"{sign} {base}/**"]
        # Could name a file or a directory; cover both.
        return [f"{sign} {base}", f"{sign} {base}/**"]

    deep = f"/{rule.prefix}**/{rule.body}"
    shallow = f"/{rule.prefix}{rule.body}"
    if rule.dir_only:
        return [f"{sign} {deep}/**", f"{sign} {shallow}/**"]
    return [
        f"{sign} {deep}",
        f"{sign} {deep}/**",
        f"{sign} {shallow}",
        f"{sign} {shallow}/**",
    ]


def to_restic_excludes(rule_set: RuleSet) -> list[str]:
    """A restic ``--exclude-file``.

    restic matches each pattern against a path *suffix*, not against a
    root-anchored path. A leading ``/`` would anchor to the filesystem root
    (``C:\\``, ``/``) and never match anything, so these patterns carry no
    leading slash — a bare name matches at any depth, and ``prefix/body``
    matches that suffix wherever it occurs.

    restic, like git, lets the last matching pattern win, so the rules keep
    their order and :data:`REQUIRED_IGNORE_RULES` come last.
    """
    seen: set[str] = set()
    out = [
        _GENERATED_BY,
        _SOURCE_NOTE,
        "",
        "# restic owns version history, so never snapshot loose .git objects.",
    ]
    out.extend(_dedupe([".git"], seen))
    out.append("")

    current_source: str | None = None
    for rule, source in _rules_with_sources(rule_set):
        if source != current_source:
            out.append(f"# --- from {source} ---")
            current_source = source
        out.extend(_dedupe(_restic_patterns(rule), seen))

    out.extend(["", "# Never snapshotted, whatever any .gitignore says."])
    for rule in _required_rules():
        # Not deduplicated: an earlier copy of a line would not be the last word.
        out.extend(_restic_patterns(rule))
    return out


def _restic_patterns(rule: IgnoreRule) -> list[str]:
    negate = "!" if rule.negated else ""
    if rule.anchored:
        base = f"{rule.prefix}{rule.body}"
        patterns = [f"{negate}{base}"]
        if rule.dir_only:
            patterns.append(f"{negate}{base}/**")
        return patterns
    # Any depth: the bare name, plus the name scoped under a nested prefix.
    return [f"{negate}{rule.body}", f"{negate}{rule.prefix}**/{rule.body}"]


def to_stignore(rule_set: RuleSet) -> list[str]:
    """A Syncthing ``.stignore`` file.

    Provided because Syncthing is the obvious peer-to-peer alternative to a
    cloud remote, and the translation is free once the parse exists. Syncthing
    anchors a leading ``/`` to the *folder* root, so unlike restic these keep
    the leading slash.

    Syncthing lets the first match win, so this is ordered like the rclone
    filter: required rules first, then the ``.gitignore`` rules in reverse.
    """
    seen: set[str] = set()
    out = [_GENERATED_BY, _SOURCE_NOTE, ""]
    out.extend(_dedupe(["/**/.git", "/**/.git/**"], seen))
    out.append("")
    out.append("# Never synced, whatever any .gitignore says.")
    for rule in _required_rules():
        out.extend(_dedupe(_stignore_patterns(rule), seen))
    out.append("")
    out.append("# .gitignore rules, last first: git lets the last match win.")

    current_source: str | None = None
    for rule, source in _rules_with_sources(rule_set, reverse=True):
        if source != current_source:
            out.append(f"# --- from {source} ---")
            current_source = source
        out.extend(_dedupe(_stignore_patterns(rule), seen))

    return out


def _stignore_patterns(rule: IgnoreRule) -> list[str]:
    negate = "!" if rule.negated else ""
    if rule.anchored:
        base = f"/{rule.prefix}{rule.body}"
        patterns = [f"{negate}{base}"]
        if rule.dir_only:
            patterns.append(f"{negate}{base}/**")
        return patterns

    shallow = f"/{rule.prefix}{rule.body}"
    deep = f"/{rule.prefix}**/{rule.body}"
    patterns = [f"{negate}{shallow}", f"{negate}{deep}"]
    if rule.dir_only:
        patterns.extend([f"{negate}{shallow}/**", f"{negate}{deep}/**"])
    return patterns


def _rules_with_sources(
    rule_set: RuleSet, *, reverse: bool = False
) -> Iterator[tuple[IgnoreRule, str]]:
    """Pair each rule with a readable label for the file it came from."""
    for rule in reversed(rule_set.rules) if reverse else rule_set.rules:
        label = f"{rule.prefix}.gitignore" if rule.prefix else ".gitignore"
        yield rule, label


#: ``format name -> emitter``. Keeps ``drave gen-excludes --format`` honest:
#: the CLI choices are derived from this mapping rather than repeated.
EMITTERS = {
    "rclone": to_rclone_filter,
    "restic": to_restic_excludes,
    "stignore": to_stignore,
}


def write(
    root: Path,
    destination: Path,
    *,
    fmt: str = "rclone",
    skip: Iterable[str] = SKIP_DIRS,
) -> RuleSet:
    """Collect rules under *root* and write them to *destination* as *fmt*."""
    emitter = EMITTERS.get(fmt)
    if emitter is None:
        raise ValueError(f"unknown format {fmt!r}; expected one of {sorted(EMITTERS)}")
    rule_set = collect(root, skip=skip)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(emitter(rule_set)) + "\n", encoding="utf-8", newline="\n")
    return rule_set


def rule_lines(rule_set: RuleSet, fmt: str) -> Sequence[str]:
    """The emitted lines without writing a file. Convenient in tests."""
    return EMITTERS[fmt](rule_set)
