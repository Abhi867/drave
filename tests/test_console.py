"""Terminal output.

Small module, but two of these are regression tests for real breakage: a Windows
console using a legacy code page killed commands mid-output, and warnings written
to stdout were lost when stdout was piped.
"""

from __future__ import annotations

import io

import pytest

from drave.console import Console, supports_colour, to_ascii


class LegacyConsole(io.StringIO):
    """A stream that rejects anything outside a legacy code page.

    Reproduces what a Windows console does when it cannot encode a character:
    `write` raises rather than substituting, so the command dies partway through
    its output.

    Note that cp1252 *can* encode an em dash but *not* a rightwards arrow, and
    cp437 encodes neither. Rather than pick one and be subtly wrong, this uses
    ASCII — the strictest case, and the one that proves the fallback works for
    every code page.
    """

    def write(self, text: str) -> int:
        text.encode("ascii")  # raises UnicodeEncodeError on any typographic glyph
        return super().write(text)


def test_output_survives_a_legacy_code_page_console() -> None:
    """The regression this fix was written for.

    Non-ASCII reached the console from two directions: Drave's own messages (now
    ASCII by policy, enforced by ``test_runtime_strings_are_ascii``) and text
    quoted back from outside — a path, a remote name, or an rclone error. The
    second cannot be fixed by policy, so the writer degrades instead of dying.
    """
    stream = LegacyConsole()
    console = Console(stream=stream, error_stream=stream, colour=False)

    console.ok("restored ‘Café Notes’ → done")

    assert "restored 'Caf? Notes' -> done" in stream.getvalue()


def test_runtime_strings_are_ascii() -> None:
    """Drave's own output must be ASCII, so it cannot depend on the fallback.

    A typographic dash in a message is invisible until someone runs the tool in a
    console with a legacy code page, where it either mojibakes or raises. Catching
    it here is cheaper than catching it in a bug report.
    """
    import ast
    import pathlib

    import drave

    package = pathlib.Path(drave.__file__).parent
    offenders: list[str] = []

    for path in sorted(package.rglob("*.py")):
        if path.name == "console.py":
            continue  # holds the ASCII fallback table by design
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            )
            and getattr(node, "body", None)
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and any(ord(char) > 127 for char in node.value)
            ):
                offenders.append(f"{path.name}:{node.lineno}")

    assert offenders == [], (
        "non-ASCII in runtime strings (use plain ASCII in anything printed): "
        + ", ".join(offenders)
    )


def test_ascii_fallback_covers_the_characters_we_emit() -> None:
    assert to_ascii("a — b – c … d → e") == "a -- b - c ... d -> e"
    assert to_ascii("it's “quoted”") == "it's \"quoted\""


def test_ascii_fallback_never_raises_on_unknown_characters() -> None:
    """Anything not in the table degrades rather than propagating."""
    assert to_ascii("emoji \U0001f600 here") == "emoji ? here"


def test_warnings_go_to_stderr() -> None:
    """`drave log | head` must not swallow a warning about a broken manifest."""
    out, err = io.StringIO(), io.StringIO()
    console = Console(stream=out, error_stream=err, colour=False)

    console.warn("something is off")

    assert "something is off" in err.getvalue()
    assert out.getvalue() == ""


def test_quiet_suppresses_progress_but_not_problems() -> None:
    out, err = io.StringIO(), io.StringIO()
    console = Console(stream=out, error_stream=err, colour=False, quiet=True)

    console.step("working")
    console.ok("done")
    console.warn("careful")
    console.error("broken")

    assert out.getvalue() == ""
    assert "careful" in err.getvalue()
    assert "broken" in err.getvalue()


def test_colour_is_off_for_a_non_tty() -> None:
    """A redirected log should contain text, not escape sequences."""
    assert supports_colour(io.StringIO()) is False


def test_no_color_env_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setenv("NO_COLOR", "1")

    assert supports_colour(Tty()) is False


def test_dumb_terminal_gets_no_colour(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")

    assert supports_colour(Tty()) is False


def test_a_tty_without_no_color_gets_colour(monkeypatch: pytest.MonkeyPatch) -> None:
    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("TERM", raising=False)

    assert supports_colour(Tty()) is True


def test_failure_renders_the_hint() -> None:
    err = io.StringIO()
    console = Console(stream=io.StringIO(), error_stream=err, colour=False)

    console.failure("the remote is unreachable", hint="run: rclone config reconnect")

    text = err.getvalue()
    assert "failed: the remote is unreachable" in text
    assert "run: rclone config reconnect" in text


def test_redirected_input_is_not_a_person() -> None:
    """On Windows ``NUL`` passes ``isatty()``; a prompt there used to wait forever."""
    import subprocess
    import sys

    script = "from drave.console import stdin_is_interactive as f; print(f())"
    result = subprocess.run(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=True,
    )
    assert result.stdout.strip() == "False"
