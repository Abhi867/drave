"""Terminal output — one implementation, used everywhere.

This file exists because the alternative kept happening: every script grew its
own ``_c()`` / ``step()`` / ``ok()`` helpers, and they drifted. One checked
``os.environ.get("NO_COLOR") is None``, another ``"NO_COLOR" not in os.environ``
(the same thing, spelled twice), and a third forgot to check ``isatty`` at all,
so redirecting its output produced escape codes in a log file.

The :class:`Console` is a plain object rather than module-level functions so
tests can capture output by constructing one over a :class:`io.StringIO`.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import TextIO

#: Semantic name -> SGR parameter. Named so call sites read as intent, not colour.
_STYLES = {
    "step": "36",     # cyan — "starting a phase of work"
    "ok": "32",       # green — "this succeeded"
    "warn": "33",     # yellow — "worth knowing, not fatal"
    "error": "31",    # red — "this failed"
    "muted": "90",    # grey — supporting detail
}


def supports_colour(stream: TextIO) -> bool:
    """Whether it is polite to emit ANSI escapes on *stream*.

    Honours the ``NO_COLOR`` convention (https://no-color.org) and the
    ``TERM=dumb`` convention, and never colours a non-tty — a redirected log
    should contain text, not escape sequences.
    """
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


#: Typographic characters and their ASCII fallbacks, written as escape sequences
#: so this table contains no ambiguous glyphs of its own.
#:
#: Runtime output strings in this package are deliberately ASCII already, so this
#: exists for text that arrives from *outside*: a remote name, a path, or an error
#: message quoted back from rclone or restic.
_ASCII_FALLBACKS = {
    "—": "--",   # em dash
    "–": "-",    # en dash
    "‘": "'",    # left single quote
    "’": "'",    # right single quote
    "“": '"',    # left double quote
    "”": '"',    # right double quote
    "…": "...",  # ellipsis
    "→": "->",   # rightwards arrow
    " ": " ",    # non-breaking space
}


def to_ascii(text: str) -> str:
    """Best-effort ASCII rendering, for consoles that cannot encode the original."""
    for original, replacement in _ASCII_FALLBACKS.items():
        text = text.replace(original, replacement)
    return text.encode("ascii", "replace").decode("ascii")


@dataclass
class Console:
    """Writes progress and results for a human reader."""

    stream: TextIO | None = None
    error_stream: TextIO | None = None
    colour: bool | None = None
    quiet: bool = False

    def __post_init__(self) -> None:
        self._out = self.stream if self.stream is not None else sys.stdout
        self._err = self.error_stream if self.error_stream is not None else sys.stderr
        if self.colour is None:
            self.colour = supports_colour(self._out)

    # -- primitives --------------------------------------------------------
    def _style(self, name: str, text: str) -> str:
        if not self.colour:
            return text
        return f"\033[{_STYLES[name]}m{text}\033[0m"

    def _write(self, stream: TextIO, text: str) -> None:
        try:
            stream.write(text + "\n")
        except UnicodeEncodeError:
            # A Windows console using a legacy code page (cp437, cp1252) cannot
            # encode an em dash, so a message containing one raises here and the
            # command dies partway through its output. Transliterating is the only
            # option that keeps the text readable: reconfiguring the caller's
            # stdout would be an invasive global side effect, and `errors=
            # "replace"` would print the mojibake we are trying to avoid.
            stream.write(to_ascii(text) + "\n")
        stream.flush()

    # -- the vocabulary ----------------------------------------------------
    def step(self, message: str) -> None:
        """A phase of work is starting."""
        if not self.quiet:
            self._write(self._out, self._style("step", f"==> {message}"))

    def ok(self, message: str) -> None:
        if not self.quiet:
            self._write(self._out, self._style("ok", message))

    def warn(self, message: str) -> None:
        # Warnings go to stderr so piping stdout somewhere useful does not
        # swallow them.
        self._write(self._err, self._style("warn", f"warning: {message}"))

    def error(self, message: str) -> None:
        self._write(self._err, self._style("error", message))

    def detail(self, message: str) -> None:
        """Indented supporting information under a previous line."""
        if not self.quiet:
            self._write(self._out, self._style("muted", f"    {message}"))

    def plain(self, message: str = "") -> None:
        """Unstyled output. Use for data the user may want to copy or pipe."""
        self._write(self._out, message)

    def failure(self, message: str, *, hint: str | None = None) -> None:
        """Render a terminal failure consistently, wherever it was raised."""
        self._write(self._err, "")
        self._write(self._err, self._style("error", f"failed: {message}"))
        if hint:
            self._write(self._err, self._style("warn", f"  {hint}"))


#: The default console. Commands accept one explicitly; this is the fallback so
#: helper code does not have to thread it through every signature.
console = Console()


def stdin_is_interactive() -> bool:
    """Whether a person can answer a prompt on standard input.

    ``isatty()`` alone is not enough on Windows: ``NUL`` is a character device,
    so ``drave init < NUL`` (or a script that closes its input) reads as a
    terminal, and the password prompt then waits on a console nobody watches.
    A real console is one ``GetConsoleMode`` accepts.
    """
    stream = sys.stdin
    try:
        if stream is None or not stream.isatty():
            return False
        if sys.platform != "win32":
            return True
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except (OSError, ValueError, AttributeError):
        return False
