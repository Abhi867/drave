"""Narrowing a transfer, and the ordering guarantee that makes it safe."""

from __future__ import annotations

from pathlib import Path

import pytest

from drave import filters
from drave.errors import DraveError
from drave.layout import Install


# ---------------------------------------------------------------------------
# intersect
# ---------------------------------------------------------------------------
def test_scope_inside_an_allowed_path_yields_the_scope() -> None:
    assert filters.intersect("Work/client", ["Work"]) == ["Work/client"]


def test_allowed_path_inside_the_scope_yields_the_allowed_path() -> None:
    assert filters.intersect("Work", ["Work/client"]) == ["Work/client"]


def test_disjoint_scope_and_grants_yield_nothing() -> None:
    """Empty is a real answer here: 'you may transfer nothing from where you are'."""
    assert filters.intersect("Personal", ["Work", "Reference"]) == []


def test_intersection_covers_both_directions_at_once() -> None:
    assert filters.intersect(
        "Work/client", ["Work", "Reference", "Work/client/private"]
    ) == ["Work/client", "Work/client/private"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("/Work/", "Work"), ("Work\\client", "Work/client"), ("  Work  ", "Work")],
)
def test_normalise_handles_separators_and_padding(raw: str, expected: str) -> None:
    assert filters.normalise(raw) == expected


# ---------------------------------------------------------------------------
# restrict
# ---------------------------------------------------------------------------
def _filter_file(tmp_path: Path) -> Path:
    path = tmp_path / "filter.txt"
    path.write_text(
        "- /**/.git\n- /**/*.tmp\n\n# Include everything not excluded above.\n+ /**\n",
        encoding="utf-8",
    )
    return path


def test_restriction_replaces_the_catch_all_with_a_deny_all(tmp_path: Path) -> None:
    path = _filter_file(tmp_path)

    assert filters.restrict(path, ["Work"], "cwd Work") is True

    text = path.read_text(encoding="utf-8")
    assert text.rstrip().endswith("- /**")
    assert "+ /**\n" not in text


def test_ignore_rules_stay_above_the_includes(tmp_path: Path) -> None:
    """The core safety property: narrowing can never re-include an ignored file.

    rclone stops at the first matching rule, so an exclude that appears before an
    include wins. If the includes were prepended instead, ``drave push`` inside a
    directory would start uploading its ``node_modules``.
    """
    path = _filter_file(tmp_path)
    filters.restrict(path, ["Work"], "cwd Work")

    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines.index("- /**/*.tmp") < lines.index("+ /Work")


def test_parent_directories_are_included_or_rclone_never_descends(tmp_path: Path) -> None:
    path = _filter_file(tmp_path)
    filters.restrict(path, ["Work/client/deep"], "cwd")

    text = path.read_text(encoding="utf-8")
    assert "+ /Work/" in text
    assert "+ /Work/client/" in text
    assert "+ /Work/client/deep/**" in text


def test_empty_paths_are_ignored_unless_apply_empty(tmp_path: Path) -> None:
    """"No manifest" and "manifest allows nothing" must not be confused."""
    path = _filter_file(tmp_path)

    assert filters.restrict(path, [], "no restriction") is False
    assert path.read_text(encoding="utf-8").rstrip().endswith("+ /**")


def test_apply_empty_produces_a_deny_all(tmp_path: Path) -> None:
    path = _filter_file(tmp_path)

    assert filters.restrict(path, [], "disjoint", apply_empty=True) is True

    text = path.read_text(encoding="utf-8")
    assert text.rstrip().endswith("- /**")
    assert "- /**/*.tmp" in text


def test_include_vault_lets_ciphertext_through_a_restriction(tmp_path: Path) -> None:
    path = _filter_file(tmp_path)
    filters.restrict(path, ["Work"], "manifest", include_vault=True)

    text = path.read_text(encoding="utf-8")
    assert "+ /.vault/**" in text


def test_an_unreadable_filter_stops_the_transfer(tmp_path: Path) -> None:
    """Skipping the narrowing would leave a filter that lets everything through."""
    with pytest.raises(DraveError, match="could not read the generated filter"):
        filters.restrict(tmp_path / "absent.txt", ["Work"], "label")
    with pytest.raises(DraveError):
        filters.exclude_first(tmp_path / "absent.txt", ["- /x"], "label")


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def test_build_without_scope_or_manifest_leaves_the_filter_open(install: Install) -> None:
    (install.root / ".gitignore").write_text("*.tmp\n", encoding="utf-8")

    result = filters.build(install)

    assert result.restricted is False
    assert result.path.read_text(encoding="utf-8").rstrip().endswith("+ /**")


def test_build_with_scope_narrows_to_that_subtree(install: Install) -> None:
    (install.root / "Work" / "client").mkdir(parents=True)

    result = filters.build(install, scope="Work/client")

    assert result.restricted is True
    assert result.allowed_paths == ("Work/client",)
    assert "+ /Work/client/**" in result.path.read_text(encoding="utf-8")


def test_build_with_a_manifest_that_allows_nothing_denies_everything(
    install: Install,
) -> None:
    result = filters.build(install, allowed=[], allowed_label="access manifest test")

    assert result.restricted is True
    assert result.allowed_paths == ()
    assert result.path.read_text(encoding="utf-8").rstrip().endswith("- /**")


def test_build_intersects_scope_with_the_manifest(install: Install) -> None:
    result = filters.build(
        install, scope="Work/client", allowed=["Work"], allowed_label="manifest"
    )

    assert result.allowed_paths == ("Work/client",)
