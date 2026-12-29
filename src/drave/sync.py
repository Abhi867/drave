"""The transfer engine: push, pull, sync.

The safety properties, and the single flag each one comes from:

===============================  ==========================================
Nothing is ever deleted          ``rclone copy``, never ``rclone sync``
The newer file wins a conflict   ``--update``
Overwritten files are kept       ``--backup-dir <timestamped>``
Ignored files never travel       ``--filter-from`` (see :mod:`drave.ignores`)
===============================  ==========================================

``sync`` is pull-then-push, in that order. Pulling first means the remote's
newer files land before we upload, so a push can never overwrite a change made
on another machine with an older local copy. Reversing the order would make the
last machine to run authoritative, which is not a property anyone wants.

Because nothing is deleted, a file you delete here would come back on the next
pull. Each run therefore first notices what you deleted since the last one and
adds it to this machine's skip list (:mod:`drave.skiplist`), which the filter
excludes. The remote and the other machines are unaffected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from drave import filters, manifest, skiplist
from drave.console import Console
from drave.console import console as default_console
from drave.errors import ConfigurationError, DraveError, RemoteError, UsageError
from drave.layout import Install
from drave.processes import RCLONE_DIRECTORY_NOT_FOUND, Rclone

#: The three real modes. ``update`` is kept as an alias by the CLI only.
MODES = ("push", "pull", "sync")


@dataclass(frozen=True)
class TransferResult:
    mode: str
    scope: str
    stamp: str
    filter_path: Path
    log_path: Path
    restricted: bool


@dataclass
class SyncEngine:
    """Moves files between the Drave root and the remote."""

    install: Install
    rclone: Rclone = field(default_factory=Rclone)
    console: Console = field(default_factory=lambda: default_console)

    # -- preflight ---------------------------------------------------------
    def preflight(self) -> None:
        """Fail before touching anything, with an actionable message.

        Every check here answers a question the user would otherwise have to
        answer by reading an rclone stack trace.
        """
        if not self.install.root.is_dir():
            raise ConfigurationError(f"Drave root not found: {self.install.root}")

        if not self.rclone.available():
            from drave.processes import require_tool

            require_tool("rclone")

        name = self.install.settings.remote_name
        if not self.rclone.remote_configured(name):
            raise RemoteError(
                f"rclone remote '{name}' is not configured.",
                hint=f"Set it up once with: rclone config  (create a remote named {name})",
            )

        reachable = self.rclone.remote_reachable(name)
        if not reachable.ok:
            raise RemoteError(
                f"cannot reach remote '{name}': {reachable.output or 'no response'}",
                hint=f"Re-authorise it with: rclone config reconnect {name}:",
            )

    # -- filter assembly ---------------------------------------------------
    def build_filter(self, scope: str) -> filters.TransferFilter:
        """Generate the ignore filter and narrow it by scope and manifest.

        Note there is no ``try``/``except`` around the manifest lookup.
        :func:`drave.manifest.allowance` is a total function that reports
        problems as warnings, so this code path has nothing to defend against.
        The previous design wrapped the whole block in ``except Exception``,
        which meant a genuine bug and a missing optional dependency produced the
        same shrug.
        """
        profile = self.install.settings.profile
        allowance = manifest.allowance(self.install, profile)
        for warning in allowance.warnings:
            self.console.warn(warning)

        transfer_filter = filters.build(
            self.install,
            scope=scope,
            allowed=list(allowance.paths) if allowance.paths is not None else None,
            allowed_label=f"access manifest {profile}" if allowance.restricts else "",
            skipped=skiplist.load(self.install),
        )
        for note in transfer_filter.notes:
            self.console.warn(f"could not read {note}")
        return transfer_filter

    # -- transfers ---------------------------------------------------------
    def run(
        self, mode: str, *, scope: str | None = None, accept_deletions: bool = False
    ) -> TransferResult:
        if mode not in MODES:
            raise DraveError(f"unknown transfer mode: {mode}")

        scope = self.install.scope_for() if scope is None else scope
        self.console.step(f"drave {mode} -- scope: {self.install.describe_scope(scope)}")

        self.preflight()
        self.install.ensure_state_dir()
        self.install.local_history_dir.mkdir(parents=True, exist_ok=True)

        tracking = self._note_deletions(mode, scope, accept_deletions)

        self.console.step("Building ignore rules from your .gitignore files")
        transfer_filter = self.build_filter(scope)
        self.console.detail(f"{transfer_filter.rule_files} .gitignore file(s) read")
        if transfer_filter.restricted:
            self.console.detail(
                f"{len(transfer_filter.allowed_paths)} allowed path(s) after narrowing"
            )
            if not transfer_filter.allowed_paths:
                self.console.warn(
                    "the current directory and this machine's access manifest do "
                    "not overlap -- nothing will transfer."
                )

        stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        if mode in ("pull", "sync"):
            self._pull(transfer_filter.path, stamp)
        if mode in ("push", "sync"):
            self._push(transfer_filter.path, stamp)
            self._record_ownership()
        if tracking:
            self._remember_files(transfer_filter.path, scope)

        return TransferResult(
            mode=mode,
            scope=scope,
            stamp=stamp,
            filter_path=transfer_filter.path,
            log_path=self.install.transfer_log_path,
            restricted=transfer_filter.restricted,
        )

    def _pull(self, filter_path: Path, stamp: str) -> None:
        self.console.step("Pulling newer files down from the remote")
        # Overwritten local files are moved into machine-local history rather
        # than into the synced tree, so recovering from a bad pull never itself
        # becomes something that syncs.
        backup_dir = self.install.local_history_dir / f"{stamp}-pull"
        result = self.rclone.copy(
            self.install.settings.remote,
            str(self.install.root),
            filter_file=filter_path,
            backup_dir=str(backup_dir),
            log_file=self.install.transfer_log_path,
        )
        # Before the first push the remote folder does not exist, which is not a
        # failure: there is just nothing to pull. The exit code alone does not
        # prove that, since a folder vanishing mid-transfer gives the same one.
        remote = self.install.settings.remote
        if result.returncode == RCLONE_DIRECTORY_NOT_FOUND and self.rclone.folder_missing(
            remote
        ):
            self.console.warn(f"{remote} does not exist yet, so there is nothing to pull.")
            self.console.detail(
                "Normal before the first push. Otherwise check 'remote' in settings.json."
            )
            return
        self._check(result.returncode, "pull")

    def _push(self, filter_path: Path, stamp: str) -> None:
        self.console.step("Pushing changes up to the remote")
        backup_dir = f"{self.install.settings.history_base}/{stamp}/from-machine"
        result = self.rclone.copy(
            str(self.install.root),
            self.install.settings.remote,
            filter_file=filter_path,
            backup_dir=backup_dir,
            log_file=self.install.transfer_log_path,
        )
        self._check(result.returncode, "push")

    def _check(self, returncode: int, phase: str) -> None:
        if returncode == 0:
            return
        self._tail_log()
        raise RemoteError(
            f"{phase} failed (rclone exited {returncode}).",
            hint=(
                f"Nothing was deleted. Full log: {self.install.transfer_log_path}"
            ),
        )

    def _tail_log(self, lines: int = 20) -> None:
        try:
            tail = self.install.transfer_log_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()[-lines:]
        except OSError:
            return
        for line in tail:
            self.console.detail(line)

    # -- the skip list ----------------------------------------------------
    def _note_deletions(self, mode: str, scope: str, accept: bool) -> bool:
        """Add what was deleted here since the last run to the skip list.

        Runs before the filter is built, so this very pull already leaves those
        paths alone. Returns whether the known-files list may be refreshed
        afterwards; it must not be when deletions were left unrecorded, or the
        evidence of them would be forgotten.
        """
        for entry in skiplist.restored(self.install):
            self.console.detail(f"{entry} exists here again, so it syncs again")

        found = skiplist.find_deleted(self.install, scope)
        if not found.entries:
            return True

        if found.suspicious and not accept:
            message = (
                f"{found.missing} of {found.tracked} tracked files in this scope "
                "are missing from this machine."
            )
            hint = (
                "If you deleted them on purpose, re-run with --accept-deletions. "
                "If a disk is unplugged or the folder moved, fix that first."
            )
            if mode == "push":
                # A push never downloads, so going ahead cannot resurrect anything,
                # and the scheduled push must still get work off this machine.
                self.console.warn(f"{message} Not recording them as deletions.")
                self.console.detail(hint)
                return False
            raise UsageError(f"{message} Nothing was transferred.", hint=hint)

        added = skiplist.add(self.install, found.entries, folders=found.folders)
        if added:
            self.console.step("Deleted on this machine; it will no longer download these")
            for entry in added:
                suffix = "/" if entry in found.folders else ""
                self.console.detail(f"{entry}{suffix}")
            self.console.detail(
                "The remote keeps them. To get one back: drave skip remove PATH"
            )
        return True

    def _remember_files(self, filter_path: Path, scope: str) -> None:
        """Record what this machine now has, so the next run can spot deletions."""
        listing = self.rclone.list_files(str(self.install.root), filter_file=filter_path)
        if not listing.ok:
            self.console.warn(
                "could not list local files; deletions made before the next "
                "successful run will not be noticed."
            )
            return
        skiplist.save_known(self.install, scope, listing.stdout.splitlines())

    def _record_ownership(self) -> None:
        """Claim entries this machine created, after a successful transfer.

        Runs last on purpose: a failed push must not rewrite the manifest, or a
        machine could grow its allow-list on the strength of transfers that
        never happened.
        """
        profile = self.install.settings.profile
        if not profile:
            return
        update = manifest.refresh_owned(self.install, profile)
        if update.baseline_recorded is not None:
            self.console.detail(
                f"access manifest: baseline recorded for {profile} "
                f"({update.baseline_recorded} existing entries left unclaimed)"
            )
        elif update.added:
            self.console.detail(
                f"access manifest: claimed {len(update.added)} new entry(ies) for {profile}"
            )

    def report(self, result: TransferResult) -> None:
        self.console.plain("")
        self.console.ok(f"drave {result.mode} complete  ({result.stamp})")
        self.console.detail(f"scope  : {self.install.describe_scope(result.scope)}")
        self.console.detail(f"local  : {self.install.root}")
        self.console.detail(f"remote : {self.install.settings.remote}")
        self.console.detail(f"log    : {result.log_path}")
