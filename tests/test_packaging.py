"""Repository-level invariants.

These do not test Python behaviour — they test facts about the files that are easy
to break silently and only fail on someone else's machine.

The ASCII rule is here because it caught a real defect. Windows PowerShell 5.1,
launched as ``powershell.exe -File``, reads the script as ANSI rather than UTF-8 —
so a single em dash breaks parsing of the whole file. During the 0.1.0 restructure
an em dash had crept into ``install/install.ps1`` anyway. A prose warning in a
design document did not prevent it; this test does.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

#: Files read by an interpreter that may not assume UTF-8.
#:
#: ``.ps1``  — PowerShell 5.1 with ``-File`` reads ANSI.
#: ``.cmd``  — cmd.exe reads the console OEM code page.
#: ``.sh``   — safe in practice, included so the whole shell surface is one rule.
ENCODING_SENSITIVE = ("*.ps1", "*.cmd", "*.bat", "*.sh")


def _scripts() -> list[Path]:
    found: list[Path] = []
    for pattern in ENCODING_SENSITIVE:
        found.extend(REPO.glob(f"**/{pattern}"))
    return sorted(p for p in found if ".git" not in p.parts and "dist" not in p.parts)


def test_shell_scripts_exist_to_be_checked() -> None:
    """Guard the guard: a glob that matches nothing passes vacuously."""
    names = {p.name for p in _scripts()}
    assert {"install.ps1", "install.sh"} <= names


@pytest.mark.parametrize("script", _scripts(), ids=lambda p: p.name)
def test_shell_scripts_are_pure_ascii(script: Path) -> None:
    """No non-ASCII in a script an interpreter may read as ANSI or OEM.

    See the module docstring. This is the regression test for an em dash in
    install.ps1 that would have broken every Windows install.
    """
    text = script.read_bytes().decode("utf-8")
    offenders = [
        (number, line)
        for number, line in enumerate(text.splitlines(), start=1)
        if any(ord(char) > 127 for char in line)
    ]
    assert offenders == [], (
        f"{script.relative_to(REPO)} contains non-ASCII: "
        + "; ".join(f"line {n}" for n, _ in offenders)
        + " -- use plain ASCII ('--' not an em dash); PowerShell 5.1 reads .ps1 as ANSI"
    )


def test_inline_python_in_powershell_has_no_double_quotes() -> None:
    """Windows PowerShell 5.1 strips double quotes from native-command arguments.

    ``-c 'get_path("scripts")'`` reaches Python as ``get_path(scripts)``, a
    NameError. That broke install.ps1 on a fresh PC, after Drave had installed.
    """
    for script in _scripts():
        if script.suffix.lower() != ".ps1":
            continue
        for number, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1):
            for code in re.findall(r"-c '([^']*)'", line):
                assert '"' not in code, f"{script.name}:{number} passes double quotes to -c"


def test_windows_scripts_use_crlf() -> None:
    """cmd.exe can mis-parse a .cmd with LF endings, e.g. around goto labels.

    ``.gitattributes`` pins this, but a file written by a tool that ignores it
    would not be caught until someone ran it on Windows.
    """
    for script in _scripts():
        if script.suffix.lower() not in (".cmd", ".bat", ".ps1"):
            continue
        raw = script.read_bytes()
        assert b"\r\n" in raw, f"{script.relative_to(REPO)} should use CRLF endings"


def test_posix_scripts_use_lf() -> None:
    """A shebang with a trailing \\r fails as: /bin/bash^M: bad interpreter."""
    for script in _scripts():
        if script.suffix.lower() not in (".sh", ""):
            continue
        raw = script.read_bytes()
        assert b"\r\n" not in raw, (
            f"{script.relative_to(REPO)} must use LF endings, not CRLF"
        )


def test_posix_scripts_start_with_a_shebang() -> None:
    for script in _scripts():
        if script.suffix.lower() not in (".sh", ""):
            continue
        assert script.read_bytes().startswith(b"#!"), f"{script.name} needs a shebang"


def test_console_script_entry_point_resolves() -> None:
    """`pyproject.toml` names `drave.cli:main`; confirm that target exists."""
    from drave.cli import main

    assert callable(main)


def test_version_is_consistent_between_package_and_pyproject() -> None:
    """Two places state the version. They drift the moment nobody is looking."""
    import drave

    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"', text, re.MULTILINE)

    assert match is not None
    assert match.group(1) == drave.__version__


def test_changelog_mentions_the_current_version() -> None:
    import drave

    changelog = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")

    assert drave.__version__ in changelog


def test_required_ignore_rules_are_documented_and_enforced_consistently() -> None:
    """The rules `doctor` demands must be the ones the docs tell you to write.

    A mismatch here means `drave doctor` fails on a correctly-followed README.
    """
    from drave.diagnostics import REQUIRED_IGNORE_RULES

    documented = (REPO / "docs" / "configuration.md").read_text(encoding="utf-8")
    for rule in REQUIRED_IGNORE_RULES:
        assert rule in documented, f"{rule} is enforced but not documented"


def test_license_is_declared_consistently() -> None:
    """The LICENSE file, the package metadata and the README must agree.

    A wheel whose metadata names a different licence from the file it ships with
    leaves users unsure which terms apply.
    """
    license_text = (REPO / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("MIT License")

    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'license = { text = "MIT" }' in pyproject
    assert "License :: OSI Approved :: MIT License" in pyproject
    assert '"LICENSE"' in pyproject, "the sdist must ship the licence file"

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "[MIT](LICENSE)" in readme


def test_no_placeholder_repository_urls() -> None:
    """The OWNER placeholder must not survive in anything users read."""
    for path in [REPO / "pyproject.toml", REPO / "README.md", REPO / "CONTRIBUTING.md",
                 REPO / ".github" / "ISSUE_TEMPLATE" / "config.yml"]:
        assert "github.com/OWNER/" not in path.read_text(encoding="utf-8"), path


@pytest.mark.skipif(
    not (REPO / ".git").exists(), reason="not a git checkout"
)
def test_no_tracked_file_looks_like_key_material() -> None:
    """A repository holding a real key is the worst possible failure here."""
    result = subprocess.run(
        [
            "git", "-C", str(REPO), "grep", "-lI", "-E",
            r"BEGIN [A-Z ]*PRIVATE KEY|refresh_token|client_secret *=",
            # This file contains the pattern it searches for, so it always
            # matches itself. Excluding it is not weakening the check.
            "--", ".", ":(exclude)tests/test_packaging.py",
        ],
        capture_output=True, text=True, check=False,
    )
    # git grep exits 1 when nothing matches, which is the outcome we want.
    assert result.stdout.strip() == "", f"possible key material in: {result.stdout}"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_posix_scripts_are_executable() -> None:
    for script in _scripts():
        if script.suffix.lower() in (".sh", ""):
            import os

            assert os.access(script, os.X_OK), f"{script.name} is not executable"
