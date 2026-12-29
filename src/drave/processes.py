"""Running external tools, and the two we depend on.

Everything Drave does to cloud storage goes through ``rclone``, and everything
it does to revision history goes through ``restic``. Both are wrapped here so
that:

* the knowledge of *how to invoke them* lives in one place rather than being
  re-derived (and re-mistyped) in each command module;
* tests can substitute a :class:`Runner` and assert on the argument vectors
  instead of monkeypatching :mod:`subprocess` globally.

The second point is the reason :class:`Runner` is a protocol at all. Patching
``subprocess.run`` works, but it patches it for the whole interpreter, so a test
that meant to intercept one rclone call also silently intercepts anything else
the code under test happens to spawn.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from drave.errors import ExternalCommandError, MissingDependencyError

#: How to install each external tool, per platform. Shown when one is missing;
#: a "not found on PATH" message that does not say what to do is a dead end.
INSTALL_HINTS = {
    "rclone": "winget install Rclone.Rclone | brew install rclone | apt install rclone",
    "restic": "winget install restic.restic | brew install restic | apt install restic",
}


@dataclass(frozen=True)
class Completed:
    """The outcome of one external command."""

    argv: list[str]
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def output(self) -> str:
        """Whichever stream carried the message, preferring stderr.

        Both tools report problems on stderr and data on stdout, but not
        consistently enough to rely on when all we want is "what went wrong".
        """
        return (self.stderr or self.stdout or "").strip()


#: rclone's documented exit code for "directory not found".
RCLONE_DIRECTORY_NOT_FOUND = 3


class Runner(Protocol):
    """Anything that can run an argument vector."""

    def run(
        self,
        argv: Sequence[str],
        *,
        capture: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        stdin: str | None = None,
    ) -> Completed: ...


@dataclass
class SubprocessRunner:
    """The real thing: :func:`subprocess.run`, normalised.

    Never raises for a non-zero exit — callers decide whether that is fatal.
    A missing executable or a timeout is reported as a non-zero
    :class:`Completed` for the same reason: the decision belongs to the caller,
    not to the plumbing.
    """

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
        try:
            completed = subprocess.run(
                args,
                capture_output=capture,
                text=True,
                env=dict(env) if env is not None else None,
                timeout=timeout,
                input=stdin,
                check=False,
            )
        except FileNotFoundError:
            return Completed(args, 127, stderr=f"{args[0]}: not found")
        except subprocess.TimeoutExpired:
            return Completed(args, 124, stderr=f"{args[0]}: timed out")
        except OSError as exc:
            return Completed(args, 126, stderr=f"{args[0]}: {exc}")
        return Completed(
            args,
            completed.returncode,
            completed.stdout or "",
            completed.stderr or "",
        )


def have_tool(name: str) -> bool:
    return shutil.which(name) is not None


def require_tool(name: str) -> None:
    """Raise a helpful error if *name* is not on PATH."""
    if not have_tool(name):
        raise MissingDependencyError.tool(
            name, install_hint=INSTALL_HINTS.get(name, f"install {name}")
        )


@dataclass
class Rclone:
    """Cloud transfers.

    Drave only ever uses ``rclone copy``, never ``rclone sync``. That single
    choice is what makes the tool non-destructive: ``sync`` makes the
    destination match the source, which means deleting; ``copy`` only ever adds
    and overwrites. Combined with ``--update`` (newer file wins) and
    ``--backup-dir`` (overwritten files are moved aside, not discarded), no
    transfer can lose data on either side.
    """

    runner: Runner = field(default_factory=SubprocessRunner)

    def available(self) -> bool:
        return have_tool("rclone")

    def remotes(self) -> list[str]:
        """Configured remote names, without the trailing colon."""
        result = self.runner.run(["rclone", "listremotes"], capture=True)
        if not result.ok:
            return []
        return [line.strip().rstrip(":") for line in result.stdout.split() if line.strip()]

    def remote_configured(self, name: str) -> bool:
        return name in self.remotes()

    def remote_reachable(self, name: str, *, timeout: float = 20.0) -> Completed:
        """Cheapest call that proves the token still works.

        ``about`` is a single quota request. Listing the top of the remote was
        used before, but on a Drive with a busy root it took anywhere from 5 to
        40 seconds, so the check timed out on a working connection. Backends
        without ``about`` fall back to the listing.
        """
        result = self.runner.run(
            ["rclone", "about", f"{name}:"], capture=True, timeout=timeout
        )
        if result.ok or "support about" not in result.stderr:
            return result
        return self.runner.run(
            ["rclone", "lsd", f"{name}:", "--max-depth", "1"],
            capture=True,
            timeout=timeout,
        )

    def path_exists(self, remote_path: str) -> bool:
        result = self.runner.run(["rclone", "lsf", remote_path], capture=True)
        return result.ok and bool(result.stdout.strip())

    def folder_missing(self, remote_path: str) -> bool:
        """Whether the remote answered that *remote_path* does not exist.

        False for any other failure (network, credentials), so an outage is never
        mistaken for an empty remote.
        """
        result = self.runner.run(
            ["rclone", "lsf", remote_path, "--max-depth", "1"], capture=True
        )
        return result.returncode == RCLONE_DIRECTORY_NOT_FOUND

    def list_files(self, directory: str, *, filter_file: Path) -> Completed:
        """Every file under *directory* that *filter_file* would transfer.

        One relative path per line on stdout. Using rclone rather than a Python
        walk means the answer matches what a transfer would touch exactly.
        """
        return self.runner.run(
            [
                "rclone",
                "lsf",
                directory,
                "--recursive",
                "--files-only",
                "--filter-from",
                str(filter_file),
            ],
            capture=True,
        )

    def delete_remote(self, name: str) -> Completed:
        return self.runner.run(["rclone", "config", "delete", name], capture=True)

    def copy(
        self,
        source: str,
        destination: str,
        *,
        filter_file: Path,
        backup_dir: str,
        log_file: Path,
    ) -> Completed:
        """One-directional, additive transfer.

        ``--create-empty-src-dirs`` keeps deliberately-empty folders (a
        ``.keep`` convention should not be required), and the stats flags keep
        long transfers from looking hung.
        """
        argv = [
            "rclone",
            "copy",
            source,
            destination,
            "--backup-dir",
            backup_dir,
            "--filter-from",
            str(filter_file),
            "--update",
            "--create-empty-src-dirs",
            "--log-file",
            str(log_file),
            "--log-level",
            "INFO",
            "--stats-one-line",
            "--stats",
            "10s",
        ]
        return self.runner.run(argv)


def snapshot_subfolder(snapshot_id: str, recorded_path: str) -> str:
    """restic's ``ID:subfolder`` name for the folder a snapshot was taken of.

    Restoring a whole snapshot recreates every directory above the backed-up
    folder (``C\\Users\\you\\...``, or ``/home/you/...``) and then fails setting
    their timestamps where the user may not: ``C:\\Users`` is read-only to
    restic, ``/home`` belongs to root. Restoring the subfolder writes only the
    folder's own contents, straight into the target.

    Inside a snapshot a Windows path ``C:\\Drave`` is ``/C/Drave``; the
    subfolder syntax wants that form, with forward slashes.
    """
    if recorded_path[1:2] == ":":
        rest = recorded_path[2:].replace("\\", "/").strip("/")
        inner = f"/{recorded_path[0]}/{rest}" if rest else f"/{recorded_path[0]}"
    else:
        # A POSIX path is already in this form, and a backslash in it is part
        # of a file name, not a separator.
        inner = recorded_path.rstrip("/") or "/"
    return f"{snapshot_id}:{inner}"


@dataclass
class Restic:
    """Encrypted, deduplicated snapshots.

    Bound to one repository and one way of supplying its password, because a
    ``Restic`` that could talk to any repository would need the repository
    passed to every method — and the per-folder vaults use a *different*
    password per instance, which is exactly the mistake that binding prevents.
    """

    repository: str
    password_file: Path | None = None
    password: str | None = None
    runner: Runner = field(default_factory=SubprocessRunner)

    def __post_init__(self) -> None:
        if (self.password_file is None) == (self.password is None):
            raise ValueError("supply exactly one of password_file or password")

    def available(self) -> bool:
        return have_tool("restic")

    def environment(self) -> dict[str, str]:
        env = dict(os.environ)
        env["RESTIC_REPOSITORY"] = self.repository
        # Clear whichever mechanism we are not using: a stale RESTIC_PASSWORD
        # inherited from the caller's shell would silently win over our file.
        env.pop("RESTIC_PASSWORD", None)
        env.pop("RESTIC_PASSWORD_FILE", None)
        if self.password_file is not None:
            env["RESTIC_PASSWORD_FILE"] = str(self.password_file)
        else:
            env["RESTIC_PASSWORD"] = self.password or ""
        return env

    def run(
        self,
        *args: str,
        capture: bool = False,
        check: bool = True,
        ok_codes: Sequence[int] = (0,),
        hint: str | None = None,
    ) -> Completed:
        """Invoke restic against this repository.

        *ok_codes* exists for ``restic backup``, which exits 3 when it finished
        the snapshot but could not read some files. Treating that as failure
        would abandon a perfectly good snapshot over one locked file.
        """
        argv = ["restic", *args]
        result = self.runner.run(argv, capture=capture, env=self.environment())
        if check and result.returncode not in ok_codes:
            raise ExternalCommandError(
                argv, result.returncode, output=result.output, hint=hint
            )
        return result

    def can_open(self) -> bool:
        """Whether the repository exists *and* our password opens it."""
        return self.run("cat", "config", capture=True, check=False).ok
