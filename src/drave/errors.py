"""The exception hierarchy Drave reports to the user.

Design note
-----------
Nothing below the CLI layer calls :func:`sys.exit`. Library code raises, and
:func:`drave.cli.main` is the single place that turns an exception into a
message and a process exit code. That is what makes these modules importable
and testable: a function that exits cannot be asserted on, and a function that
exits *from inside a loop* cannot be recovered from either.

Exit codes follow ``sysexits.h``, so shell callers and the OS scheduler can
tell "you configured me wrong" apart from "the network was down".
"""

from __future__ import annotations

# sysexits.h — the conventional meanings, spelled out so the mapping below is
# reviewable without a man page.
EX_USAGE = 64        # command line usage error
EX_DATAERR = 65      # user data was malformed
EX_UNAVAILABLE = 69  # a required service or tool is unavailable
EX_NOPERM = 77       # permission / authentication denied
EX_CONFIG = 78       # configuration error


class DraveError(Exception):
    """Base class for every expected, user-facing failure.

    An *expected* failure is one where we know what went wrong and can say
    something useful. Anything else (a genuine bug) is left to propagate as a
    traceback, because hiding it behind a friendly message is how bugs survive.
    """

    exit_code = 1

    def __init__(self, message: str, *, hint: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        #: An optional follow-up line telling the user what to *do* about it.
        self.hint = hint

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.message


class UsageError(DraveError):
    """The command line itself did not make sense."""

    exit_code = EX_USAGE


class ConfigurationError(DraveError):
    """Drave is installed but not correctly set up (no root, bad settings)."""

    exit_code = EX_CONFIG


class MissingDependencyError(DraveError):
    """An external tool or optional Python package is not available."""

    exit_code = EX_UNAVAILABLE

    @classmethod
    def tool(cls, name: str, *, install_hint: str) -> MissingDependencyError:
        return cls(
            f"{name} was not found on PATH.",
            hint=f"Install it and re-run: {install_hint}",
        )

    @classmethod
    def package(cls, *names: str) -> MissingDependencyError:
        joined = " ".join(names)
        return cls(
            f"Missing required Python package(s): {joined}.",
            hint=f"pip install {joined}",
        )


class RemoteError(DraveError):
    """The cloud remote is unreachable, unconfigured, or refused us."""

    exit_code = EX_UNAVAILABLE


class ExternalCommandError(DraveError):
    """An external command exited non-zero.

    Keeps the invocation and captured output so the CLI can show *why* rather
    than only that something failed.
    """

    exit_code = EX_UNAVAILABLE

    def __init__(
        self,
        argv: list[str],
        returncode: int,
        *,
        output: str = "",
        hint: str | None = None,
    ) -> None:
        program = argv[0] if argv else "command"
        detail = f"{program} exited {returncode}"
        if len(argv) > 1:
            detail += f" (running: {' '.join(argv[:3])}...)" if len(argv) > 3 else (
                f" (running: {' '.join(argv)})"
            )
        super().__init__(detail, hint=hint)
        self.argv = argv
        self.returncode = returncode
        self.output = output.strip()


class AuthenticationError(DraveError):
    """A password, keybundle, or profile check failed."""

    exit_code = EX_NOPERM


class IntegrityError(DraveError):
    """Signed or hash-chained data did not verify.

    Raised for a broken audit chain or an altered policy file. These are
    deliberately loud: they mean data was changed outside the tool.
    """

    exit_code = EX_DATAERR


class VaultStateError(DraveError):
    """The vault is in the wrong state for the requested operation."""

    exit_code = EX_CONFIG
