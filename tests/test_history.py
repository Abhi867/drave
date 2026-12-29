"""The revision store.

These assert on the restic invocations rather than running restic. The parts most
worth pinning are the ones that are easy to get subtly wrong and hard to notice:
the exit-code-3 tolerance, the password bootstrap paths, and the Windows restore
staging.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from drave.errors import AuthenticationError, ConfigurationError, DraveError
from drave.history import SNAPSHOT_TAG, RevisionStore
from drave.layout import Install
from drave.processes import snapshot_subfolder
from support import FakeRunner


def store(install: Install, runner: FakeRunner, console, **kwargs) -> RevisionStore:
    return RevisionStore(install, runner=runner, console=console, interactive=False, **kwargs)


def restic_calls(runner: FakeRunner) -> list[list[str]]:
    return [call for call in runner.calls if call and call[0] == "restic"]


@pytest.fixture
def ready_runner() -> FakeRunner:
    """A runner where the repository opens cleanly."""
    return FakeRunner().when("restic", "cat", "config", stdout="{}")


def with_password(install: Install) -> None:
    install.ensure_state_dir()
    install.revision_password_path.write_text("test-password\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def test_repository_url_routes_restic_through_rclone(install: Install) -> None:
    """Reusing the rclone remote means one credential, not two."""
    assert install.settings.revision_repository == "rclone:gdrive:drave/revisions"


def test_password_lives_outside_the_synced_tree(install: Install) -> None:
    """It is the only key to the ciphertext; uploading it beside the data is fatal."""
    assert install.root not in install.revision_password_path.parents


def test_environment_carries_the_repository_and_password_file(
    install: Install, ready_runner: FakeRunner, console
) -> None:
    with_password(install)
    store(install, ready_runner, console).can_open()

    env = ready_runner.environments[-1]
    assert env["RESTIC_REPOSITORY"] == install.settings.revision_repository
    assert env["RESTIC_PASSWORD_FILE"] == str(install.revision_password_path)


def test_an_inherited_restic_password_cannot_win(
    install: Install, ready_runner: FakeRunner, console, monkeypatch
) -> None:
    """A stale RESTIC_PASSWORD in the caller's shell would silently take priority."""
    monkeypatch.setenv("RESTIC_PASSWORD", "leaked-from-the-shell")
    with_password(install)

    store(install, ready_runner, console).can_open()

    assert "RESTIC_PASSWORD" not in ready_runner.environments[-1]


# ---------------------------------------------------------------------------
# Password bootstrap
# ---------------------------------------------------------------------------
def test_first_machine_generates_a_password_and_initialises(
    install: Install, console, monkeypatch
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    runner = FakeRunner()
    # No repository on the remote, and `cat config` fails until `init` runs.
    runner.when("rclone", "lsf", returncode=1)
    runner.when("restic", "cat", "config", returncode=1)

    store(install, runner, console).ensure_ready()

    assert install.revision_password_path.is_file()
    assert runner.ran("restic", "init")


def test_generated_passwords_are_long_and_unique(install: Install) -> None:
    from drave.history import _generate_password

    generated = {_generate_password() for _ in range(20)}

    assert len(generated) == 20
    assert all(len(password) >= 30 for password in generated)


def test_non_interactive_machine_refuses_to_guess_an_existing_password(
    install: Install, console, monkeypatch
) -> None:
    """A scheduled run must never invent a second password for an existing repo."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    runner = FakeRunner()
    runner.when("rclone", "lsf", stdout="config\n")   # repository exists remotely

    with pytest.raises(AuthenticationError) as caught:
        store(install, runner, console).ensure_ready()

    assert "cannot be decrypted" in (caught.value.hint or "")
    assert not install.revision_password_path.exists()


def test_a_wrong_local_password_is_reported_not_overwritten(
    install: Install, console, monkeypatch
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = FakeRunner()
    runner.when("rclone", "lsf", stdout="config\n")
    runner.when("restic", "cat", "config", returncode=1)

    with pytest.raises(AuthenticationError, match="does not open it"):
        store(install, runner, console).ensure_ready()


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------
def test_snapshot_tags_and_excludes(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    (install.root / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    runner = FakeRunner().when("restic", "cat", "config", stdout="{}")

    store(install, runner, console).snapshot("before the big refactor")

    backup = next(c for c in restic_calls(runner) if "backup" in c)
    assert SNAPSHOT_TAG in backup
    assert "before the big refactor" in backup
    assert "--exclude-file" in backup
    assert install.revision_excludes_path.is_file()


def test_exit_code_three_is_a_warning_not_a_failure(
    install: Install, console, monkeypatch
) -> None:
    """restic exits 3 when it finished but could not read some files.

    Abandoning an otherwise-good snapshot because one file was locked would be
    the wrong trade — and on Windows something is always locked.
    """
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "backup", returncode=3)
    )

    store(install, runner, console).snapshot()  # must not raise


def test_a_genuine_backup_failure_does_raise(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "backup", returncode=1)
    )

    with pytest.raises(DraveError, match="failed"):
        store(install, runner, console).snapshot()


def test_snapshot_without_a_root_is_a_configuration_error(
    install: Install, ready_runner, console, tmp_path
) -> None:
    broken = Install(root=tmp_path / "absent", settings=install.settings)

    with pytest.raises(ConfigurationError, match="root not found"):
        store(broken, ready_runner, console).snapshot()


# ---------------------------------------------------------------------------
# Listing and restore
# ---------------------------------------------------------------------------
def test_log_on_an_unopened_repository_advises_rather_than_failing(
    install: Install, console, monkeypatch
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    runner = FakeRunner().when("restic", "cat", "config", returncode=1)

    store(install, runner, console).list_revisions()

    assert not runner.ran("restic", "snapshots")


def test_restore_rejects_an_unknown_revision_before_touching_files(
    install: Install, console, monkeypatch
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", "bogus", returncode=1)
    )

    with pytest.raises(DraveError, match="unknown revision"):
        store(install, runner, console).restore("bogus")

    assert not runner.ran("restic", "restore")


def test_restore_to_an_explicit_target_passes_it_through(
    install: Install, console, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", stdout=snapshot_of(install.root))
    )
    target = tmp_path / "elsewhere"

    store(install, runner, console).restore("latest", target)

    restore = next(c for c in restic_calls(runner) if "restore" in c)
    assert restore[restore.index("--target") + 1] == str(target)


def test_in_place_restore_writes_the_roots_contents_into_the_root(
    install: Install, console, monkeypatch
) -> None:
    """The snapshot's folder, not the whole tree: restoring every directory above
    the root fails setting timestamps on ones like C:\\Users or /home."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", stdout=snapshot_of(install.root))
    )

    store(install, runner, console).restore("latest")

    restore = next(c for c in restic_calls(runner) if "restore" in c)
    assert restore[restore.index("--target") + 1] == str(install.root)
    assert restore[restore.index("restore") + 1] == snapshot_subfolder("abc", str(install.root))


def snapshot_of(path: Path, host: str = "this-pc") -> str:
    return json.dumps([{"id": "abc", "paths": [str(path)], "hostname": host}])


def test_latest_means_this_root_from_this_machine(
    install: Install, console, monkeypatch, tmp_path
) -> None:
    """Unfiltered, 'latest' is whichever machine pushed last."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    monkeypatch.setattr("drave.history.platform.node", lambda: "this-pc")
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", stdout=snapshot_of(install.root))
    )

    store(install, runner, console).restore("latest", tmp_path / "out")

    probe = next(c for c in restic_calls(runner) if "snapshots" in c and "latest" in c)
    assert probe[probe.index("--host") + 1] == "this-pc"
    assert probe[probe.index("--path") + 1] == str(install.root)
    restore = next(c for c in restic_calls(runner) if "restore" in c)
    assert restore[restore.index("restore") + 1].startswith("abc:/")


def test_latest_with_nothing_from_this_machine_restores_nothing(
    install: Install, console, monkeypatch
) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", stdout="[]")
    )

    with pytest.raises(DraveError, match="from this machine"):
        store(install, runner, console).restore("latest")
    assert not runner.ran("restic", "restore")


def test_another_folders_revision_is_not_restored_in_place(
    install: Install, console, monkeypatch, tmp_path
) -> None:
    """On POSIX it would land at the other machine's absolute path."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    elsewhere = tmp_path / "someone-else" / "Drave"
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "snapshots", stdout=snapshot_of(elsewhere, host="other-pc"))
    )

    with pytest.raises(DraveError, match="other-pc") as caught:
        store(install, runner, console).restore("abc")
    assert "--to DIR" in (caught.value.hint or "")
    assert not runner.ran("restic", "restore")

    store(install, runner, console).restore("abc", tmp_path / "out")
    assert runner.ran("restic", "restore", "abc")


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------
def test_prune_keeps_a_generous_policy(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = FakeRunner().when("restic", "cat", "config", stdout="{}")

    store(install, runner, console).prune()

    forget = next(c for c in restic_calls(runner) if "forget" in c)
    assert "--keep-daily" in forget
    assert "--prune" in forget
    assert SNAPSHOT_TAG in forget


def test_check_requires_an_existing_repository(install: Install, console, monkeypatch) -> None:
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    runner = FakeRunner().when("restic", "cat", "config", returncode=1)

    with pytest.raises(ConfigurationError) as caught:
        store(install, runner, console).check()

    assert "drave init" in (caught.value.hint or "")


@pytest.mark.parametrize("command", ["check", "prune"])
def test_a_failing_check_or_prune_is_an_error(
    install: Install, console, monkeypatch, command: str
) -> None:
    """Exiting 0 on damage would hide it from scripts and scheduled jobs."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    with_password(install)
    runner = (
        FakeRunner()
        .when("restic", "cat", "config", stdout="{}")
        .when("restic", "check", returncode=1)
        .when("restic", "forget", returncode=1)
    )

    with pytest.raises(DraveError):
        getattr(store(install, runner, console), command)()


def test_a_failed_init_does_not_leave_a_generated_password(
    install: Install, console, monkeypatch
) -> None:
    """Otherwise the next run reports a password that opens nothing."""
    monkeypatch.setattr("drave.history.require_tool", lambda _name: None)
    runner = (
        FakeRunner()
        .when("rclone", "lsf", returncode=1)
        .when("restic", "cat", "config", returncode=1)
        .when("restic", "init", returncode=1)
    )

    with pytest.raises(DraveError):
        store(install, runner, console).ensure_ready()
    assert not install.revision_password_path.exists()
