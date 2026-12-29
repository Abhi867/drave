"""Per-machine skip lists.

The promise under test: delete something on one machine and that machine stops
downloading it, while the remote keeps it and nothing else changes. The guard
matters as much as the feature: an unplugged disk must not be read as "the user
deleted everything".
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave import filters, skiplist
from drave.cli import main
from drave.errors import UsageError
from drave.layout import Install
from drave.processes import Rclone
from drave.sync import SyncEngine
from support import FakeRunner


def engine(install: Install, runner: FakeRunner, console) -> SyncEngine:
    return SyncEngine(install, rclone=Rclone(runner=runner), console=console)


def make(root: Path, *paths: str) -> None:
    for relative in paths:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")


def listing(runner: FakeRunner, *paths: str) -> FakeRunner:
    """Script the post-transfer `rclone lsf` to report *paths*."""
    return runner.when("rclone", "lsf", stdout="".join(f"{p}\n" for p in paths))


def filter_text(install: Install) -> str:
    return install.sync_filter_path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The feature end to end
# ---------------------------------------------------------------------------
def test_deleted_folder_is_recorded_once_and_excluded_from_the_next_pull(
    install: Install, runner: FakeRunner, console
) -> None:
    root = install.root
    make(root, "Work/Old/a.txt", "Work/Old/deep/b.txt", "Work/keep.txt")
    listing(runner, "Work/Old/a.txt", "Work/Old/deep/b.txt", "Work/keep.txt")
    engine(install, runner, console).run("sync", scope="")

    for name in ("Work/Old/deep/b.txt", "Work/Old/a.txt"):
        (root / name).unlink()
    (root / "Work/Old/deep").rmdir()
    (root / "Work/Old").rmdir()

    engine(install, runner, console).run("pull", scope="")

    assert skiplist.load(install) == ["Work/Old"]
    assert "Work/Old/" in install.skip_list_path.read_text(encoding="utf-8")
    text = filter_text(install)
    assert "- /Work/Old/**" in text
    # Above everything else, so no include further down can re-admit it.
    assert text.index("- /Work/Old/**") < text.index("+ /**")


def test_deleted_file_is_recorded_as_a_file(
    install: Install, runner: FakeRunner, console
) -> None:
    make(install.root, "Work/report.pdf", "Work/keep.txt")
    listing(runner, "Work/report.pdf", "Work/keep.txt")
    engine(install, runner, console).run("sync", scope="")

    (install.root / "Work/report.pdf").unlink()
    engine(install, runner, console).run("sync", scope="")

    assert skiplist.load(install) == ["Work/report.pdf"]


def test_skip_list_never_touches_the_remote(
    install: Install, runner: FakeRunner, console
) -> None:
    """The whole point: this machine stops downloading; nothing is deleted."""
    make(install.root, "Old/a.txt")
    listing(runner, "Old/a.txt")
    engine(install, runner, console).run("sync", scope="")
    (install.root / "Old/a.txt").unlink()
    (install.root / "Old").rmdir()

    engine(install, runner, console).run("sync", scope="")

    rclone_verbs = {call[1] for call in runner.calls if call[0] == "rclone"}
    assert rclone_verbs <= {"listremotes", "about", "lsd", "lsf", "copy"}


def test_first_run_records_nothing(install: Install, runner: FakeRunner, console) -> None:
    make(install.root, "a.txt")
    engine(install, runner, console).run("pull", scope="")

    assert skiplist.load(install) == []
    assert skiplist.load_known(install) == []


def test_recreating_a_skipped_path_unskips_it(
    install: Install, runner: FakeRunner, console
) -> None:
    skiplist.add(install, ["Work/Old"], folders=["Work/Old"])
    make(install.root, "Work/Old/new.txt")

    engine(install, runner, console).run("pull", scope="")

    assert skiplist.load(install) == []
    assert "Work/Old" not in filter_text(install)


def test_only_the_current_scope_is_checked(
    install: Install, runner: FakeRunner, console
) -> None:
    make(install.root, "Work/a.txt", "Home/b.txt")
    listing(runner, "Work/a.txt", "Home/b.txt")
    engine(install, runner, console).run("sync", scope="")

    (install.root / "Home/b.txt").unlink()
    engine(install, runner, console).run("pull", scope="Work")

    assert skiplist.load(install) == []
    # ...and the out-of-scope entry is still known, so a later run catches it.
    assert "Home/b.txt" in (skiplist.load_known(install) or [])


# ---------------------------------------------------------------------------
# The mass-deletion guard
# ---------------------------------------------------------------------------
def _track_many(install: Install, runner: FakeRunner, console, count: int) -> list[str]:
    names = [f"Data/f{i}.txt" for i in range(count)]
    make(install.root, *names)
    listing(runner, *names)
    engine(install, runner, console).run("sync", scope="")
    return names


def _delete_all(install: Install, names: list[str]) -> None:
    for name in names:
        (install.root / name).unlink()
    (install.root / "Data").rmdir()


def test_pull_refuses_when_most_files_vanished(
    install: Install, runner: FakeRunner, console
) -> None:
    names = _track_many(install, runner, console, 40)
    _delete_all(install, names)
    copies_before = sum(1 for c in runner.calls if c[:2] == ["rclone", "copy"])

    with pytest.raises(UsageError, match="missing from this machine"):
        engine(install, runner, console).run("pull", scope="")

    assert skiplist.load(install) == []
    assert sum(1 for c in runner.calls if c[:2] == ["rclone", "copy"]) == copies_before


def test_push_continues_but_does_not_record_or_forget(
    install: Install, runner: FakeRunner, console
) -> None:
    """The scheduled push must still run, and the evidence must survive it."""
    names = _track_many(install, runner, console, 40)
    _delete_all(install, names)

    engine(install, runner, console).run("push", scope="")

    assert skiplist.load(install) == []
    assert set(names) <= set(skiplist.load_known(install) or [])


def test_accept_deletions_records_them(
    install: Install, runner: FakeRunner, console
) -> None:
    names = _track_many(install, runner, console, 40)
    _delete_all(install, names)

    engine(install, runner, console).run("pull", scope="", accept_deletions=True)

    assert skiplist.load(install) == ["Data"]


# ---------------------------------------------------------------------------
# The file itself
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "path", ["", "/", "../outside", "a/../b", ".drave/x", ".vault", ".git/x", "C:/x"]
)
def test_unsafe_entries_are_refused(path: str) -> None:
    assert skiplist.clean(path) is None


def test_leading_slash_means_from_the_root() -> None:
    assert skiplist.clean("/Work/Old/") == "Work/Old"


def test_hand_edits_survive_and_bad_lines_are_ignored(install: Install) -> None:
    install.skip_list_path.parent.mkdir(parents=True, exist_ok=True)
    install.skip_list_path.write_text(
        "# mine\nWork\\Old\\\n../escape\n\nnotes.txt\n", encoding="utf-8"
    )

    assert skiplist.load(install) == ["Work/Old", "notes.txt"]

    skiplist.remove(install, ["notes.txt"])
    text = install.skip_list_path.read_text(encoding="utf-8")
    assert "# mine" in text and "notes.txt" not in text


def test_entries_inside_a_skipped_folder_are_not_added_twice(install: Install) -> None:
    skiplist.add(install, ["Work"])
    assert skiplist.add(install, ["Work/sub/file.txt", "Other"]) == ["Other"]


def test_exclude_rules_escape_glob_characters() -> None:
    assert filters.exclude_rules(["Work/[draft] {v2}"]) == [
        "- /Work/\\[draft\\] \\{v2\\}",
        "- /Work/\\[draft\\] \\{v2\\}/**",
    ]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def test_cli_skip_add_list_remove(install: Install, capsys) -> None:
    assert main(["--no-color", "skip", "add", "Work/Old"]) == 0
    assert main(["--no-color", "skip", "list"]) == 0
    assert "Work/Old" in capsys.readouterr().out

    assert main(["--no-color", "skip", "remove", "Work/Old"]) == 0
    assert skiplist.load(install) == []


def test_cli_skip_remove_unknown_path_fails(install: Install) -> None:
    assert main(["--no-color", "skip", "remove", "nope"]) != 0
