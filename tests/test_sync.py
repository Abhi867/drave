"""The transfer engine.

What these tests actually pin down is the set of promises the README makes:
copy-never-sync, newer-wins, overwritten-files-kept, and pull-before-push. Each
is one rclone flag, and each is asserted on the argv rather than trusted.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from drave.errors import RemoteError
from drave.layout import Install
from drave.processes import Rclone
from drave.sync import SyncEngine
from support import FakeRunner


def engine(install: Install, runner: FakeRunner, console) -> SyncEngine:
    return SyncEngine(install, rclone=Rclone(runner=runner), console=console)


def copy_calls(runner: FakeRunner) -> list[list[str]]:
    return [c for c in runner.calls if c[:2] == ["rclone", "copy"]]


# ---------------------------------------------------------------------------
# The safety promises
# ---------------------------------------------------------------------------
def test_transfers_use_copy_and_never_sync(
    install: Install, runner: FakeRunner, console
) -> None:
    """The single most important assertion in the suite.

    ``rclone sync`` makes the destination match the source, which means deleting.
    ``rclone copy`` only ever adds and overwrites. Every non-destructive claim
    Drave makes rests on this one word.
    """
    engine(install, runner, console).run("sync", scope="")

    assert copy_calls(runner)
    assert not any("sync" in call[1:2] for call in runner.calls if call[0] == "rclone")


def test_newer_file_wins(install: Install, runner: FakeRunner, console) -> None:
    engine(install, runner, console).run("push", scope="")

    assert "--update" in copy_calls(runner)[0]


def test_overwritten_files_are_moved_aside_not_discarded(
    install: Install, runner: FakeRunner, console
) -> None:
    engine(install, runner, console).run("push", scope="")

    call = copy_calls(runner)[0]
    assert "--backup-dir" in call
    backup = call[call.index("--backup-dir") + 1]
    assert install.settings.history_base in backup


def test_sync_pulls_before_it_pushes(install: Install, runner: FakeRunner, console) -> None:
    """Order is a correctness property, not a preference.

    Pulling first means a push cannot overwrite another machine's newer change
    with a stale local copy.
    """
    engine(install, runner, console).run("sync", scope="")

    calls = copy_calls(runner)
    assert len(calls) == 2
    first, second = calls
    assert first[2] == install.settings.remote      # pull: remote -> local
    assert second[3] == install.settings.remote     # push: local -> remote


def test_pull_backs_up_into_machine_local_history(
    install: Install, runner: FakeRunner, console
) -> None:
    """A bad pull must be recoverable without the recovery copy itself syncing."""
    engine(install, runner, console).run("pull", scope="")

    call = copy_calls(runner)[0]
    backup = Path(call[call.index("--backup-dir") + 1])
    assert install.state_dir in backup.parents


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------
def test_scope_narrows_the_filter_but_not_the_transfer_root(
    install: Install, runner: FakeRunner, console
) -> None:
    """The subtree keeps its position in the remote layout.

    Transferring from the root with an include rule (rather than pointing rclone
    at the subdirectory) is what preserves the root-relative path remotely.
    """
    (install.root / "Work" / "client").mkdir(parents=True)

    result = engine(install, runner, console).run("push", scope="Work/client")

    call = copy_calls(runner)[0]
    assert call[2] == str(install.root)
    assert result.restricted is True
    assert "+ /Work/client/**" in result.filter_path.read_text(encoding="utf-8")


def test_gitignore_rules_reach_the_filter(
    install: Install, runner: FakeRunner, console
) -> None:
    (install.root / ".gitignore").write_text("*.tmp\nnode_modules/\n", encoding="utf-8")

    result = engine(install, runner, console).run("push", scope="")

    text = result.filter_path.read_text(encoding="utf-8")
    assert "- /**/*.tmp" in text
    assert "node_modules" in text


# ---------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------
def test_unconfigured_remote_fails_before_any_transfer(install: Install, console) -> None:
    runner = FakeRunner().when("rclone", "listremotes", stdout="")

    with pytest.raises(RemoteError, match="not configured"):
        engine(install, runner, console).run("push", scope="")

    assert copy_calls(runner) == []


def test_unreachable_remote_suggests_reconnecting(install: Install, console) -> None:
    runner = (
        FakeRunner()
        .when("rclone", "listremotes", stdout="gdrive:\n")
        .when("rclone", "about", returncode=1, stderr="token expired")
    )

    with pytest.raises(RemoteError) as caught:
        engine(install, runner, console).run("push", scope="")

    assert "reconnect" in (caught.value.hint or "")


def test_reachability_is_one_quota_call_not_a_listing() -> None:
    """Listing a busy Drive root took up to 40 s and timed out a working remote."""
    runner = FakeRunner()

    assert Rclone(runner=runner).remote_reachable("gdrive").ok
    assert runner.calls == [["rclone", "about", "gdrive:"]]


def test_reachability_falls_back_to_a_listing_without_about() -> None:
    runner = FakeRunner().when(
        "rclone", "about", returncode=1, stderr="sftp remote doesn't support about"
    )

    assert Rclone(runner=runner).remote_reachable("box").ok
    assert runner.calls[-1] == ["rclone", "lsd", "box:", "--max-depth", "1"]


def test_a_real_failure_is_not_retried_as_a_listing() -> None:
    runner = FakeRunner().when("rclone", "about", returncode=1, stderr="token expired")

    assert not Rclone(runner=runner).remote_reachable("gdrive").ok
    assert len(runner.calls) == 1


def test_a_failed_transfer_reports_that_nothing_was_deleted(
    install: Install, console
) -> None:
    runner = (
        FakeRunner()
        .when("rclone", "listremotes", stdout="gdrive:\n")
        .when("rclone", "about", stdout="")
        .when("rclone", "copy", returncode=7)
    )

    with pytest.raises(RemoteError) as caught:
        engine(install, runner, console).run("push", scope="")

    assert "Nothing was deleted" in (caught.value.hint or "")


def test_first_sync_pushes_when_the_remote_folder_does_not_exist_yet(
    install: Install, runner: FakeRunner, console
) -> None:
    """A new setup has an empty remote; `drave sync` must create it, not fail."""
    remote = install.settings.remote
    runner.when(f"rclone copy {remote}", returncode=3)
    runner.when(f"rclone lsf {remote}", returncode=3)

    engine(install, runner, console).run("sync", scope="")

    assert [call[3] for call in copy_calls(runner)] == [str(install.root), remote]


def test_first_pull_from_a_missing_remote_folder_succeeds(
    install: Install, runner: FakeRunner, console
) -> None:
    remote = install.settings.remote
    runner.when(f"rclone copy {remote}", returncode=3)
    runner.when(f"rclone lsf {remote}", returncode=3)

    assert engine(install, runner, console).run("pull", scope="").mode == "pull"


@pytest.mark.parametrize("probe", [0, 1], ids=["folder-exists", "remote-unreachable"])
def test_not_found_during_a_real_pull_still_fails_and_never_pushes(
    install: Install, runner: FakeRunner, console, probe: int
) -> None:
    """Only a remote folder confirmed missing is excused."""
    remote = install.settings.remote
    runner.when(f"rclone copy {remote}", returncode=3)
    runner.when(f"rclone lsf {remote}", returncode=probe)

    with pytest.raises(RemoteError, match="pull failed"):
        engine(install, runner, console).run("sync", scope="")

    assert len(copy_calls(runner)) == 1


def test_missing_root_is_a_configuration_error(
    install: Install, runner, console, tmp_path
) -> None:
    from drave.errors import ConfigurationError

    broken = Install(root=tmp_path / "gone", settings=install.settings)

    with pytest.raises(ConfigurationError, match="root not found"):
        engine(broken, runner, console).run("push", scope="")


def test_unknown_mode_is_rejected(install: Install, runner, console) -> None:
    from drave.errors import DraveError

    with pytest.raises(DraveError, match="unknown transfer mode"):
        engine(install, runner, console).run("teleport", scope="")
