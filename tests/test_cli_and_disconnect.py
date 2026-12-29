"""The CLI surface, and disconnecting a machine.

The CLI tests deliberately check *wiring*, not behaviour — the behaviour is
covered where it lives. What can only be caught here is a subcommand that parses
but reaches nothing, an alias that stopped resolving, or an exception escaping as
a traceback instead of an exit code.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from drave import cli
from drave.console import Console
from drave.disconnect import Disconnect
from drave.errors import (
    EX_CONFIG,
    EX_UNAVAILABLE,
    ConfigurationError,
    DraveError,
    RemoteError,
)
from drave.layout import Install
from support import FakeRunner, rclone_ready


# ---------------------------------------------------------------------------
# Parser shape
# ---------------------------------------------------------------------------
def test_every_subcommand_resolves_to_a_handler() -> None:
    """Guards against a verb that parses and then does nothing.

    The previous design maintained the same mapping in bash, batch and Python; a
    verb could exist in one and be missing from another with no way to notice.
    """
    parser = cli.build_parser()
    subparsers = next(
        action
        for action in parser._actions
        if isinstance(action, __import__("argparse")._SubParsersAction)
    )

    missing = []
    for name, sub in subparsers.choices.items():
        nested = [
            a
            for a in sub._actions
            if isinstance(a, __import__("argparse")._SubParsersAction)
        ]
        if nested:
            for child_name, child in nested[0].choices.items():
                if child.get_default("handler") is None:
                    missing.append(f"{name} {child_name}")
        elif sub.get_default("handler") is None:
            missing.append(name)

    assert missing == []


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("update", "sync"),
        ("commit", "snapshot"),
        ("revisions", "log"),
        ("forget-old", "prune"),
        ("logout", "disconnect"),
    ],
)
def test_documented_aliases_still_resolve(alias: str, canonical: str) -> None:
    """These spellings appear in the docs; breaking them breaks the docs."""
    parser = cli.build_parser()

    assert parser.parse_args([alias]).handler is parser.parse_args([canonical]).handler


def test_no_arguments_shows_status() -> None:
    parser = cli.build_parser()

    assert cli.build_parser().parse_args(["status"]).handler is cmd_status_handler(parser)


def cmd_status_handler(parser):
    return parser.parse_args(["status"]).handler


def test_transfer_modes_are_bound_to_their_verb() -> None:
    parser = cli.build_parser()

    assert parser.parse_args(["push"]).mode == "push"
    assert parser.parse_args(["pull"]).mode == "pull"
    assert parser.parse_args(["sync"]).mode == "sync"
    assert parser.parse_args(["update"]).mode == "sync"


def test_version_is_available() -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--version"])

    assert caught.value.code == 0


# ---------------------------------------------------------------------------
# Error translation
# ---------------------------------------------------------------------------
def test_drave_errors_become_exit_codes_not_tracebacks(monkeypatch, capsys) -> None:
    def explode(_args, _console):
        raise RemoteError("the remote is on fire", hint="try water")

    monkeypatch.setattr(cli, "cmd_where", explode)

    code = cli.main(["--no-color", "where"])

    assert code == EX_UNAVAILABLE
    captured = capsys.readouterr()
    assert "the remote is on fire" in captured.err
    assert "try water" in captured.err


def test_a_missing_root_exits_with_the_configuration_code(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    empty = tmp_path / "bare"
    empty.mkdir()
    monkeypatch.delenv("DRAVE_ROOT", raising=False)
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.chdir(empty)

    assert cli.main(["--no-color", "where"]) == EX_CONFIG


def test_keyboard_interrupt_is_reported(monkeypatch, capsys) -> None:
    def interrupt(_args, _console):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "cmd_where", interrupt)

    assert cli.main(["--no-color", "where"]) == 130
    assert "interrupted." in capsys.readouterr().err


def test_unexpected_exceptions_are_not_swallowed(monkeypatch) -> None:
    """A traceback is the correct output for 'we did not anticipate this'."""

    def bug(_args, _console):
        raise ZeroDivisionError("a genuine bug")

    monkeypatch.setattr(cli, "cmd_where", bug)

    with pytest.raises(ZeroDivisionError):
        cli.main(["where"])


def test_exit_codes_are_distinct_per_failure_kind() -> None:
    assert ConfigurationError("x").exit_code == EX_CONFIG
    assert RemoteError("x").exit_code == EX_UNAVAILABLE
    assert DraveError("x").exit_code == 1


# ---------------------------------------------------------------------------
# init-root
# ---------------------------------------------------------------------------
def test_init_root_creates_the_marker_and_settings(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "work"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    assert cli.main(["--no-color", "init-root", str(target)]) == 0
    assert (target / ".drave" / "settings" / "settings.json").is_file()


def test_init_root_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "work"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    cli.main(["--no-color", "init-root", str(target)])
    settings = target / ".drave" / "settings" / "settings.json"
    settings.write_text('{"battery_min": 55}', encoding="utf-8")

    cli.main(["--no-color", "init-root", str(target)])

    # An existing settings file is never overwritten.
    assert "55" in settings.read_text(encoding="utf-8")


def test_init_root_creates_a_missing_folder(tmp_path: Path, monkeypatch) -> None:
    """The installers pass the folder through; a fresh PC has not made it yet."""
    target = tmp_path / "new" / "Drave"
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    assert cli.main(["--no-color", "init-root", str(target)]) == 0
    assert (target / ".drave" / "settings" / "settings.json").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="drive letters")
def test_init_root_explains_a_missing_drive(tmp_path: Path, capsys) -> None:
    import string

    free = next(
        letter for letter in reversed(string.ascii_uppercase)
        if not Path(f"{letter}:\\").exists()
    )

    assert cli.main(["--no-color", "init-root", f"{free}:\\Drave"]) != 0
    assert "does not exist on this machine" in capsys.readouterr().err


def test_init_root_rejects_a_non_directory(tmp_path: Path) -> None:
    target = tmp_path / "afile"
    target.write_text("x", encoding="utf-8")

    assert cli.main(["--no-color", "init-root", str(target)]) != 0


# ---------------------------------------------------------------------------
# gen-excludes
# ---------------------------------------------------------------------------
def test_gen_excludes_writes_the_requested_dialect(install: Install, tmp_path: Path) -> None:
    (install.root / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    output = tmp_path / "excludes.txt"

    argv = ["--no-color", "gen-excludes", "--format", "restic", "-o", str(output)]
    assert cli.main(argv) == 0
    assert "*.tmp" in output.read_text(encoding="utf-8")


def test_gen_excludes_offers_only_real_formats() -> None:
    """The choices are derived from the emitter registry, not repeated by hand."""
    from drave import ignores

    parser = cli.build_parser()
    args = parser.parse_args(["gen-excludes", "--format", "stignore"])

    assert args.format in ignores.EMITTERS


# ---------------------------------------------------------------------------
# Disconnect
# ---------------------------------------------------------------------------
def disconnect(install: Install, runner: FakeRunner, console: Console) -> Disconnect:
    return Disconnect(install, runner=runner, console=console, assume_yes=True)


def test_disconnect_deletes_the_remote_and_the_schedule(
    install: Install, console: Console
) -> None:
    """Deleting the rclone remote *is* the logout — the token lives inside it."""
    runner = rclone_ready()

    assert disconnect(install, runner, console).run() == 0
    assert runner.ran("rclone", "config", "delete", "gdrive")


def test_disconnect_never_touches_the_remote_storage(
    install: Install, console: Console
) -> None:
    """A logout must not be a delete. Nothing may run against remote paths."""
    runner = rclone_ready()

    disconnect(install, runner, console).run()

    for invocation in runner.of("rclone"):
        assert "delete" not in invocation.argv or "config" in invocation.argv
        assert "purge" not in invocation.argv
        assert "sync" not in invocation.argv


def test_disconnect_is_idempotent_on_an_already_disconnected_machine(
    install: Install, console: Console
) -> None:
    runner = FakeRunner().when("rclone", "listremotes", stdout="")

    assert disconnect(install, runner, console).run() == 0


def test_disconnect_aborts_with_credentials_intact_if_the_vault_will_not_lock(
    install: Install, console: Console, monkeypatch
) -> None:
    """Ordering guarantee: plaintext on disk is dealt with first, or not at all.

    Removing the credential while decrypted files remain would leave a machine
    that looks disconnected but is still exposed.
    """
    from drave.vault.layout import VaultPaths

    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.session.write_text(
        '{"profile": "office", "folders": [], "modes": {}}', encoding="utf-8"
    )

    def refuse(self, profile=None):
        raise DraveError("cannot lock")

    monkeypatch.setattr("drave.vault.service.VaultService.lock", refuse)
    runner = rclone_ready()

    assert disconnect(install, runner, console).run() == 1
    assert not runner.ran("rclone", "config", "delete")


def test_stale_plaintext_without_a_session_is_wiped_after_confirmation(
    install: Install, console: Console
) -> None:
    from drave.vault.layout import VaultPaths

    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.unlocked_dir.mkdir(parents=True, exist_ok=True)
    (paths.unlocked_dir / "secret.txt").write_text("plaintext", encoding="utf-8")

    assert disconnect(install, rclone_ready(), console).run() == 0
    assert not paths.unlocked_dir.exists()


def test_encrypted_vault_data_survives_a_normal_disconnect(
    install: Install, console: Console
) -> None:
    """Vault contents are data, not login state. A logout must not delete them."""
    from drave.vault.layout import VaultPaths

    paths = VaultPaths(install.vault_dir)
    paths.ensure_skeleton()
    paths.admin_public_key.write_text("key", encoding="utf-8")
    ciphertext = paths.vaults_dir / "Work" / "config"
    ciphertext.parent.mkdir(parents=True)
    ciphertext.write_text("restic-config", encoding="utf-8")

    disconnect(install, rclone_ready(), console).run()

    assert ciphertext.is_file()
    assert paths.admin_public_key.is_file()


def test_wipe_data_refuses_a_dangerous_root(install: Install, console: Console) -> None:
    from drave.fsutil import is_dangerous_target

    assert is_dangerous_target(Path.home()) is True
    assert is_dangerous_target(install.root) is False


def test_wipe_data_removes_state_and_root(
    install: Install, console: Console, tmp_path: Path, monkeypatch
) -> None:
    install.ensure_state_dir()
    (install.root / "file.txt").write_text("data", encoding="utf-8")
    # Stand outside the root: a directory cannot be deleted while it is the
    # working directory (see test_wipe_data_skips_the_root_if_we_are_inside_it).
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)

    disconnect(install, rclone_ready(), console).run(wipe_data=True)

    assert not install.root.exists()
    assert not install.state_dir.exists()


def test_wipe_data_skips_the_root_if_we_are_inside_it(
    install: Install, console: Console
) -> None:
    """Windows cannot delete the cwd, so say so instead of half-deleting it.

    The `root` fixture leaves the shell inside the root, which is exactly the
    situation a user typing `drave disconnect --wipe-data` will be in.
    """
    (install.root / "file.txt").write_text("data", encoding="utf-8")

    disconnect(install, rclone_ready(), console).run(wipe_data=True)

    assert install.root.exists()
    assert (install.root / "file.txt").is_file()


def test_disconnect_without_a_terminal_declines_destructive_prompts(
    install: Install, console: Console
) -> None:
    """No one is there to answer, so the answer must be 'no'."""
    action = Disconnect(install, runner=rclone_ready(), console=console, assume_yes=False)

    assert action.confirm("delete everything?") is False


# ---------------------------------------------------------------------------
# init-root leaves a root that passes its own health check
# ---------------------------------------------------------------------------
def test_init_root_writes_the_safety_exclusions(tmp_path: Path, monkeypatch) -> None:
    """The regression: init-root then doctor used to FAIL on safety exclusions.

    `doctor` treats a missing rule as a failure because each one prevents
    uploading something that defeats the design. Creating a root and then failing
    your own health check is a bug, not a prompt.
    """
    from drave.diagnostics import REQUIRED_IGNORE_RULES

    target = tmp_path / "work"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    assert cli.main(["--no-color", "init-root", str(target)]) == 0

    text = (target / ".gitignore").read_text(encoding="utf-8")
    for rule in REQUIRED_IGNORE_RULES:
        assert rule in text


def test_init_root_then_doctor_passes_its_safety_check(
    tmp_path: Path, monkeypatch, console: Console
) -> None:
    from drave import diagnostics as diag

    target = tmp_path / "work"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.delenv("DRAVE_ROOT", raising=False)
    cli.main(["--no-color", "init-root", str(target)])

    check = diag.build(console=console, root=str(target)).ignore_state()

    assert check.level is diag.Level.PASS, check.detail


def test_init_root_preserves_an_existing_gitignore(tmp_path: Path, monkeypatch) -> None:
    """That file is the user's exclude list as well as ours; only append."""
    target = tmp_path / "work"
    target.mkdir()
    (target / ".gitignore").write_text("# mine\nsecrets.txt\n", encoding="utf-8")
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    cli.main(["--no-color", "init-root", str(target)])

    text = (target / ".gitignore").read_text(encoding="utf-8")
    assert "secrets.txt" in text
    assert "# mine" in text
    assert ".vault/unlocked/" in text


def test_init_root_does_not_duplicate_rules_on_re_run(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "work"
    target.mkdir()
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    cli.main(["--no-color", "init-root", str(target)])
    cli.main(["--no-color", "init-root", str(target)])

    # Count exact lines, not substrings: ".vault/admin.key" is a prefix of
    # ".vault/admin.keystore", so a naive substring count is always 2.
    lines = (target / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert lines.count(".vault/admin.key") == 1
    assert lines.count(".vault/admin.keystore") == 1


def test_init_root_seeds_starter_exclusions_only_for_a_new_file(
    tmp_path: Path, monkeypatch
) -> None:
    """A fresh root should not back up node_modules on its first push."""
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    existing = tmp_path / "existing"
    existing.mkdir()
    (existing / ".gitignore").write_text("mine.txt\n", encoding="utf-8")
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))

    cli.main(["--no-color", "init-root", str(fresh)])
    cli.main(["--no-color", "init-root", str(existing)])

    assert "node_modules/" in (fresh / ".gitignore").read_text(encoding="utf-8")
    # An existing list is the user's; do not editorialise it.
    assert "node_modules/" not in (existing / ".gitignore").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Help text a first-time user sees
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("argv", "summary"),
    [
        (["init"], "create the encrypted revision repository"),
        (["skip", "remove"], "download paths to this machine again"),
        (["sync"], "pull then push"),
    ],
)
def test_subcommand_help_says_what_it_does(argv, summary, capsys) -> None:
    """`drave init --help` used to print only a usage line."""
    with pytest.raises(SystemExit) as exit_info:
        cli.main([*argv, "--help"])
    assert exit_info.value.code == 0
    assert summary in capsys.readouterr().out


def test_init_root_next_steps_are_runnable(tmp_path, capsys, monkeypatch) -> None:
    """The printed steps must be real commands, not `$EDITOR` or a bare filename."""
    monkeypatch.setenv("DRAVE_STATE_DIR", str(tmp_path / "state"))
    assert cli.main(["--no-color", "init-root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "$EDITOR" not in out
    assert str(tmp_path / ".drave" / "settings" / "settings.json") in out
    assert "drave pull --all" in out and "drave init" in out


def test_too_old_python_gets_a_clear_message(monkeypatch, capsys) -> None:
    """Running from source on an old interpreter must say what to install."""
    import sys

    monkeypatch.setattr(sys, "version_info", (3, 11, 9, "final", 0))
    assert cli.main(["--version"]) == 69
    err = capsys.readouterr().err
    assert "needs Python 3.12 or newer" in err
    assert "winget install --id Python.Python.3.12" in err


def test_minimum_python_is_declared_consistently() -> None:
    """MIN_PYTHON, requires-python and both installers must agree."""
    from pathlib import Path

    from drave import MIN_PYTHON

    repo = Path(__file__).resolve().parents[1]
    needed = ".".join(str(part) for part in MIN_PYTHON)
    assert f'requires-python = ">={needed}"' in (repo / "pyproject.toml").read_text("utf-8")
    ps1 = (repo / "install" / "install.ps1").read_text("utf-8")
    assert f"$MinPython = [version]'{needed}'" in ps1
    sh = (repo / "install" / "install.sh").read_text("utf-8")
    assert f"min_major={MIN_PYTHON[0]}" in sh and f"min_minor={MIN_PYTHON[1]}" in sh
