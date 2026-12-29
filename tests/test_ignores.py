"""The ignore parser and its three emitters.

These tests carry more weight than their size suggests. A wrong pattern here does
not raise — it silently never matches, and the only symptom is that a backup
quietly includes ``node_modules``. So each emitter's anchoring rules are pinned
explicitly, including the two that differ between tools.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from drave import ignores


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("line", ["", "   ", "# a comment", "#", "\n"])
def test_blank_and_comment_lines_are_skipped(line: str) -> None:
    assert ignores.parse_line(line) is None


def test_trailing_slash_marks_directory_only() -> None:
    rule = ignores.parse_line("build/")
    assert rule is not None
    assert rule.body == "build"
    assert rule.dir_only is True
    assert rule.anchored is False


def test_bang_marks_negation() -> None:
    rule = ignores.parse_line("!keep.txt")
    assert rule is not None
    assert rule.negated is True
    assert rule.body == "keep.txt"


def test_internal_slash_anchors_the_pattern() -> None:
    """git anchors a pattern containing a slash; a bare name matches any depth."""
    assert ignores.parse_line("docs/build").anchored is True
    assert ignores.parse_line("/build").anchored is True
    assert ignores.parse_line("build").anchored is False


def test_escaped_leading_hash_is_a_literal_pattern() -> None:
    rule = ignores.parse_line("\\#notacomment")
    assert rule is not None
    assert rule.body == "#notacomment"


def test_a_bare_slash_is_not_a_rule() -> None:
    assert ignores.parse_line("/") is None


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------
def test_nested_gitignores_are_collected_with_their_prefix(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    nested = tmp_path / "app"
    nested.mkdir()
    (nested / ".gitignore").write_text("cache/\n", encoding="utf-8")

    rule_set = ignores.collect(tmp_path)

    assert rule_set.file_count == 2
    prefixes = {rule.prefix for rule in rule_set.rules}
    assert prefixes == {"", "app/"}


def test_internal_directories_are_never_walked(tmp_path: Path) -> None:
    """The regression this module was consolidated to fix.

    The control directory's own ``.gitignore`` describes what *git* should track
    in the tooling repo. Letting it leak into the sync filter would change which
    of the user's files get backed up. One of the two previous translators
    skipped it and the other did not.
    """
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    for internal in (".drave", ".git"):
        directory = tmp_path / internal
        directory.mkdir()
        (directory / ".gitignore").write_text("LEAKED\n", encoding="utf-8")

    rule_set = ignores.collect(tmp_path)

    assert rule_set.file_count == 1
    assert all(rule.body != "LEAKED" for rule in rule_set.rules)
    for fmt in ignores.EMITTERS:
        assert "LEAKED" not in "\n".join(ignores.rule_lines(rule_set, fmt))


def test_unreadable_files_are_reported_not_raised(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")

    def explode(*_args, **_kwargs):
        raise OSError("permission denied")

    monkeypatch.setattr(Path, "read_text", explode)
    rule_set = ignores.collect(tmp_path)

    assert rule_set.rules == ()
    assert len(rule_set.unreadable) == 1


# ---------------------------------------------------------------------------
# Emitters
# ---------------------------------------------------------------------------
def _lines(root: Path, fmt: str) -> str:
    return "\n".join(ignores.rule_lines(ignores.collect(root), fmt))


def test_rclone_filter_ends_with_the_catch_all(tmp_path: Path) -> None:
    """The tail matters: drave.filters replaces exactly this line to narrow."""
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    assert _lines(tmp_path, "rclone").rstrip().endswith("+ /**")


def test_rclone_excludes_git_before_anything_else(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    text = _lines(tmp_path, "rclone")
    assert text.index("- /**/.git") < text.index("- /**/*.tmp")


def test_restic_patterns_carry_no_leading_slash(tmp_path: Path) -> None:
    """restic matches a path suffix; a leading '/' would anchor to C:\\ and never hit."""
    (tmp_path / ".gitignore").write_text("docs/build/\n", encoding="utf-8")
    for line in _lines(tmp_path, "restic").splitlines():
        if line and not line.startswith("#"):
            assert not line.startswith("/"), line


def test_stignore_patterns_keep_the_leading_slash(tmp_path: Path) -> None:
    """Syncthing anchors a leading '/' to the folder root, unlike restic."""
    (tmp_path / ".gitignore").write_text("docs/build/\n", encoding="utf-8")
    body = [
        line
        for line in _lines(tmp_path, "stignore").splitlines()
        if line and not line.startswith("#")
    ]
    assert body
    assert all(line.startswith(("/", "!")) for line in body)


def test_nested_rule_is_scoped_to_its_directory(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / ".gitignore").write_text("cache/\n", encoding="utf-8")

    assert "app/**/cache" in _lines(tmp_path, "restic")
    assert "/app/**/cache/**" in _lines(tmp_path, "rclone")


def test_negation_flips_the_sign_per_dialect(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.log\n!keep.log\n", encoding="utf-8")

    assert "+ /**/keep.log" in _lines(tmp_path, "rclone")
    assert "!keep.log" in _lines(tmp_path, "restic")


def _rclone_includes(filter_lines: str, path: str) -> bool:
    """Evaluate an rclone filter for one root-relative path: first match wins."""
    for line in filter_lines.splitlines():
        if not line.startswith(("+ ", "- ")):
            continue
        sign, glob = line[0], line[2:]
        pattern = re.escape(glob).replace(r"/\*\*/", "/(?:.*/)?").replace(r"\*\*", ".*")
        pattern = pattern.replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
        if re.fullmatch(pattern, "/" + path):
            return sign == "+"
    return True


def test_a_later_negation_overrides_an_earlier_rule(tmp_path: Path) -> None:
    """git lets the last match win; rclone the first. keep.log must survive."""
    (tmp_path / ".gitignore").write_text("*.log\n!keep.log\n", encoding="utf-8")
    rclone = _lines(tmp_path, "rclone")

    assert _rclone_includes(rclone, "keep.log")
    assert not _rclone_includes(rclone, "other.log")
    assert _rclone_includes(rclone, "notes.txt")


def test_a_nested_gitignore_overrides_the_root(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (tmp_path / "-app").mkdir()  # sorts before ".gitignore" by name
    (tmp_path / "-app" / ".gitignore").write_text("!*.log\n", encoding="utf-8")
    rclone = _lines(tmp_path, "rclone")

    assert _rclone_includes(rclone, "-app/run.log")
    assert not _rclone_includes(rclone, "run.log")


@pytest.mark.parametrize(
    "path",
    [
        ".vault/admin.key",
        ".vault/admin.keystore",
        ".vault/.session.json",
        ".vault/unlocked/work/secret.pdf",
        ".drave/settings/settings.json",
        ".vault/vaults/work/locks/0123abcd",
        ".vault/vaults/work@3f9a01bc.building/config",
    ],
)
def test_no_negation_can_re_include_a_protected_path(tmp_path: Path, path: str) -> None:
    (tmp_path / ".gitignore").write_text(
        "!*.key\n!*.keystore\n!*.pdf\n!*.json\n!.vault/**\n!.drave/**\n"
        + "\n".join(ignores.REQUIRED_IGNORE_RULES)
        + "\n!*.key\n!*.pdf\n",
        encoding="utf-8",
    )
    rclone = _lines(tmp_path, "rclone")
    restic = _lines(tmp_path, "restic").splitlines()
    stignore = _lines(tmp_path, "stignore").splitlines()

    assert not _rclone_includes(rclone, path)
    # restic: last match wins, so the protected patterns must close the file.
    protected = [
        p for rule in ignores._required_rules() for p in ignores._restic_patterns(rule)
    ]
    assert restic[-len(protected) :] == protected
    # Syncthing: first match wins, so they must open it.
    first_rule = next(
        line for line in stignore if line and not line.startswith(("#", "/**/.git"))
    )
    assert first_rule == ignores._stignore_patterns(ignores._required_rules()[0])[0]


def test_duplicate_rules_are_emitted_once(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n*.tmp\n", encoding="utf-8")
    lines = _lines(tmp_path, "rclone").splitlines()
    assert lines.count("- /**/*.tmp") == 1


def test_write_creates_parent_directories(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    destination = tmp_path / "deep" / "nested" / "filter.txt"

    ignores.write(tmp_path, destination, fmt="rclone")

    assert destination.is_file()
    assert destination.read_text(encoding="utf-8").endswith("+ /**\n")


def test_unknown_format_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="unknown format"):
        ignores.write(tmp_path, tmp_path / "out.txt", fmt="nope")
