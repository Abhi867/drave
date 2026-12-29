"""Test doubles.

Kept out of ``conftest.py`` so test modules can import these by name. Importing
from a conftest works but is discouraged — pytest collects conftest rather than
importing it as a module, which makes the import order subtle.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from drave.processes import Completed


@dataclass
class Invocation:
    """One recorded external command, with everything the code passed it.

    Recording the environment and stdin as well as the argv matters: two of the
    things most worth asserting on are never in the argv. The restic password
    reaches the tool through ``RESTIC_PASSWORD_FILE``, and the cron backend hands
    its whole crontab to ``crontab -`` on standard input.
    """

    argv: list[str]
    env: dict[str, str] = field(default_factory=dict)
    stdin: str | None = None

    @property
    def line(self) -> str:
        return " ".join(self.argv)

    @property
    def program(self) -> str:
        return Path(self.argv[0]).stem if self.argv else ""


@dataclass
class FakeRunner:
    """Records invocations; answers from scripted matchers.

    This exists instead of monkeypatching :func:`subprocess.run`, which patches
    the whole interpreter: a test meaning to intercept one rclone call would also
    silently intercept anything else the code happened to spawn. Injecting a
    runner keeps the interception scoped to the object under test, and turns
    "what would this have run?" into a plain assertion.
    """

    handlers: list[tuple[Callable[[list[str]], bool], Completed]] = field(
        default_factory=list
    )
    invocations: list[Invocation] = field(default_factory=list)
    default_returncode: int = 0

    def when(
        self,
        *fragments: str,
        returncode: int = 0,
        stdout: str = "",
        stderr: str = "",
    ) -> FakeRunner:
        """Respond to any argv containing all *fragments*, in order.

        Unmatched commands return success with no output rather than raising, so a
        test need not script every incidental probe the code makes.
        """

        def matches(argv: list[str]) -> bool:
            joined = " ".join(argv)
            position = 0
            for fragment in fragments:
                found = joined.find(fragment, position)
                if found < 0:
                    return False
                position = found + len(fragment)
            return True

        self.handlers.append(
            (matches, Completed(list(fragments), returncode, stdout, stderr))
        )
        return self

    def run(
        self,
        argv: Sequence[str],
        *,
        capture: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        stdin: str | None = None,
    ) -> Completed:
        args = [str(a) for a in argv]
        self.invocations.append(
            Invocation(argv=args, env=dict(env) if env else {}, stdin=stdin)
        )
        for matches, response in self.handlers:
            if matches(args):
                return Completed(args, response.returncode, response.stdout, response.stderr)
        return Completed(args, self.default_returncode)

    # -- views over what happened ------------------------------------------
    @property
    def calls(self) -> list[list[str]]:
        return [invocation.argv for invocation in self.invocations]

    @property
    def environments(self) -> list[dict[str, str]]:
        return [invocation.env for invocation in self.invocations]

    def of(self, program: str) -> list[Invocation]:
        return [i for i in self.invocations if i.program == program]

    def ran(self, *fragments: str) -> bool:
        return any(
            all(fragment in invocation.line for fragment in fragments)
            for invocation in self.invocations
        )

    def written(self) -> str:
        """Everything the code passed on standard input, concatenated."""
        return "\n".join(i.stdin for i in self.invocations if i.stdin)

    def everything(self) -> str:
        """Every argv and every stdin payload, for coarse 'did X appear' checks."""
        return "\n".join(
            [*(i.line for i in self.invocations), *(i.stdin or "" for i in self.invocations)]
        )


def rclone_ready() -> FakeRunner:
    """A runner whose rclone preflight probes all succeed."""
    return (
        FakeRunner()
        .when("rclone", "listremotes", stdout="gdrive:\n")
        .when("rclone", "about", stdout="")
    )
