"""The command line — one dispatch table, in one language.

This replaced three. The bash launcher, the Windows batch launcher and the Python
scripts each carried their own subcommand mapping, and they had drifted: the batch
version rebuilt argument lists by hand (``set "REST=%REST% %1"``), which silently
loses quoting, so a path containing a space arrived as two arguments. This
module is now the only place that knows what the verbs are.

Everything below is thin. A subcommand parses arguments, constructs the object
that does the work, and calls one method. If a handler here starts making
decisions, the decision is in the wrong place.
"""

from __future__ import annotations

import argparse
import platform
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from drave import MIN_PYTHON, __version__, diagnostics, ignores, manifest, scheduler, skiplist
from drave.autopush import AutoPush
from drave.console import Console
from drave.disconnect import Disconnect
from drave.errors import ConfigurationError, DraveError, UsageError
from drave.history import RevisionStore
from drave.layout import CONTROL_DIR, Install
from drave.sync import SyncEngine
from drave.uninstall import Uninstall
from drave.vault.service import VaultService

Handler = Callable[[argparse.Namespace, Console], int]


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _install(args: argparse.Namespace) -> Install:
    """The Drave root this invocation acts on.

    ``--root`` beats discovery, which beats ``DRAVE_ROOT``'s absence. This is the
    only place that decides, so every command agrees about which root it is
    touching — the previous launchers each re-derived it, and a second install on
    the same machine could be operated on by accident.
    """
    if getattr(args, "root", None):
        return Install.at(Path(args.root))
    return Install.discover()


def _console(args: argparse.Namespace) -> Console:
    colour = None
    if getattr(args, "no_color", False):
        colour = False
    return Console(colour=colour, quiet=getattr(args, "quiet", False))


# ---------------------------------------------------------------------------
# Handlers: setup and inspection
# ---------------------------------------------------------------------------
def cmd_init_root(args: argparse.Namespace, console: Console) -> int:
    target = Path(args.directory or ".").expanduser().resolve()
    if target.exists() and not target.is_dir():
        raise UsageError(f"not a directory: {target}")
    if not target.exists():
        # The installers pass the folder straight through, so a fresh PC asking
        # for D:\Drave should get that folder, not an error to go and make it.
        if target.anchor and not Path(target.anchor).exists():
            raise UsageError(
                f"{target.anchor} does not exist on this machine, "
                f"so {target} cannot be created.",
                hint="Pick a folder on a drive this machine has, for example C:\\Drave.",
            )
        try:
            target.mkdir(parents=True)
        except OSError as exc:
            raise UsageError(f"could not create {target}: {exc}") from exc
        console.ok(f"Created {target}")

    marker = target / CONTROL_DIR
    existed = marker.is_dir()
    settings_path = diagnostics.write_default_settings(target)
    # Without these, `doctor` fails its safety check immediately -- so setup
    # writes them rather than reporting their absence.
    ignore_path, added = diagnostics.ensure_safety_rules(target)

    if existed:
        console.ok(f"{target} is already a Drave root.")
    else:
        console.ok(f"Drave root created at {target}")
    console.detail(f"settings: {settings_path}")
    if added:
        console.detail(f"safety exclusions added to {ignore_path.name}: {len(added)}")
    else:
        console.detail(f"safety exclusions already present in {ignore_path.name}")
    # A real command for this platform: "$EDITOR" means nothing to cmd.exe, and
    # people copy these lines verbatim.
    editor = "notepad" if sys.platform.startswith("win") else "nano"
    console.plain("")
    console.step("Next steps")
    console.detail("1. rclone config           -- connect your cloud storage (once per PC)")
    console.detail(f'2. {editor} "{settings_path}"')
    console.detail("                              -- set 'remote' to that rclone remote")
    console.detail("3. drave doctor            -- confirm it is all wired up")
    console.detail("4. drave pull --all        -- download what is already on the remote")
    console.detail('5. drave init              -- revision history (or set "revisions": false)')
    console.detail("6. drave schedule install  -- register the daily push")
    return 0


def cmd_status(args: argparse.Namespace, console: Console) -> int:
    # `--root` must be honoured here too. These two are the only commands that
    # tolerate there being no root at all, so they cannot go through _install().
    return diagnostics.build(console=console, root=args.root).status()


def cmd_doctor(args: argparse.Namespace, console: Console) -> int:
    return diagnostics.build(console=console, root=args.root).doctor()


def cmd_where(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    console.plain(str(install.root))
    return 0


# ---------------------------------------------------------------------------
# Handlers: transfers
# ---------------------------------------------------------------------------
def cmd_transfer(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)

    # `pull --snapshot ID` is a documented spelling of `restore ID`. Kept as an
    # alias rather than reimplemented, so there is one restore code path.
    if getattr(args, "snapshot", None):
        if args.mode != "pull":
            raise UsageError("--snapshot is only valid with 'pull'")
        target = Path(args.to).expanduser().resolve() if args.to else None
        RevisionStore(install, console=console).restore(args.snapshot, target)
        return 0
    if getattr(args, "to", None):
        raise UsageError("--to requires --snapshot")

    scope = "" if args.all else install.scope_for()
    engine = SyncEngine(install, console=console)
    result = engine.run(args.mode, scope=scope, accept_deletions=args.accept_deletions)
    engine.report(result)
    return 0


# ---------------------------------------------------------------------------
# Handlers: skip list
# ---------------------------------------------------------------------------
def _relative_paths(install: Install, paths: Sequence[str]) -> list[str]:
    """Paths as typed, made root-relative when they point inside the root.

    Lets `drave skip remove Old` work from inside `Work/`, the way the transfer
    commands act on the directory you are standing in.
    """
    relative: list[str] = []
    for raw in paths:
        candidate = (Path.cwd() / raw).resolve()
        try:
            relative.append(candidate.relative_to(install.root).as_posix())
        except ValueError:
            relative.append(raw)
    return relative


def cmd_skip_list(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    entries = skiplist.load(install)
    if not entries:
        console.plain("This machine downloads everything; nothing is skipped.")
        console.detail(f"skip list: {install.skip_list_path}")
        return 0
    console.plain(f"Not downloaded to this machine ({len(entries)}):")
    for entry in entries:
        console.plain(f"  {entry}")
    console.detail(f"skip list: {install.skip_list_path}")
    return 0


def cmd_skip_add(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    added = skiplist.add(install, _relative_paths(install, args.paths))
    if not added:
        console.ok("Nothing new to skip (already listed, or not a valid path).")
        return 0
    console.ok(f"This machine will no longer download: {', '.join(added)}")
    console.detail("Local copies are left alone; delete them yourself if you want.")
    return 0


def cmd_skip_remove(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    removed = skiplist.remove(install, _relative_paths(install, args.paths))
    if not removed:
        raise UsageError(
            "none of those paths are in the skip list.",
            hint="See what is listed with: drave skip list",
        )
    console.ok(f"Removed from the skip list: {', '.join(removed)}")
    console.detail("The next 'drave pull' downloads them again.")
    return 0


# ---------------------------------------------------------------------------
# Handlers: revision history
# ---------------------------------------------------------------------------
def _store(args: argparse.Namespace, console: Console) -> RevisionStore:
    return RevisionStore(_install(args), console=console)


def cmd_revisions_init(args: argparse.Namespace, console: Console) -> int:
    store = _store(args, console)
    store.ensure_ready()
    console.ok(f"Revision repository ready: {store.repository}")
    console.warn(f"copy {store.password_path} to your other machines")
    return 0


def cmd_snapshot(args: argparse.Namespace, console: Console) -> int:
    _store(args, console).snapshot(" ".join(args.message) if args.message else None)
    return 0


def cmd_log(args: argparse.Namespace, console: Console) -> int:
    _store(args, console).list_revisions(args.limit)
    return 0


def cmd_restore(args: argparse.Namespace, console: Console) -> int:
    target = Path(args.to).expanduser().resolve() if args.to else None
    _store(args, console).restore(args.revision, target)
    return 0


def cmd_check(args: argparse.Namespace, console: Console) -> int:
    _store(args, console).check()
    return 0


def cmd_prune(args: argparse.Namespace, console: Console) -> int:
    _store(args, console).prune()
    return 0


# ---------------------------------------------------------------------------
# Handlers: vault
# ---------------------------------------------------------------------------
def _vault(args: argparse.Namespace, console: Console) -> VaultService:
    return VaultService(_install(args), console=console)


def cmd_unlock(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).unlock(args.profile)
    return 0


def cmd_lock(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).lock(args.profile)
    return 0


def cmd_vault_status(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).status()
    return 0


def cmd_vault_ls(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).list_folders(args.profile)
    return 0


def cmd_vault_audit(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).show_audit(args.limit)
    return 0


def cmd_vault_verify(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).verify()
    return 0


def cmd_admin_init(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_init()
    return 0


def cmd_admin_add_folder(args: argparse.Namespace, console: Console) -> int:
    source = Path(args.import_from).expanduser() if args.import_from else None
    _vault(args, console).admin_add_folder(args.name, source)
    return 0


def cmd_admin_add_profile(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_add_profile(args.name, args.device_hint)
    return 0


def cmd_admin_grant(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_grant(args.profile, args.folder, args.mode)
    return 0


def cmd_admin_revoke(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_revoke(args.profile, args.folder, rotate=args.rotate)
    return 0


def cmd_admin_rotate(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_rotate_folder(args.folder)
    return 0


def cmd_admin_sign(args: argparse.Namespace, console: Console) -> int:
    _vault(args, console).admin_sign_manifest(args.profile)
    return 0


# ---------------------------------------------------------------------------
# Handlers: access manifests
# ---------------------------------------------------------------------------
def cmd_access_list(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    profiles = manifest.list_profiles(install)
    if not profiles:
        console.plain(f"No manifests yet ({install.access_dir} is empty or absent).")
        console.detail("Create one with: drave access grant <profile> <path>")
        return 0
    for name in profiles:
        allowance = manifest.allowance(install, name)
        record = manifest.load(install, name)
        granted = len(record.granted) if record else 0
        owned = len(record.owned) if record else 0
        signed = "signed" if allowance.grants_verified else "UNSIGNED"
        console.plain(f"{name:20s} granted={granted:<4} owned={owned:<4} {signed}")
    return 0


def cmd_access_show(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    profile = args.profile or install.settings.profile
    if not profile:
        raise UsageError("no profile given, and none is set in settings.json")
    record = manifest.load(install, profile)
    if record is None:
        console.plain(f"No manifest for '{profile}'.")
        return 0
    allowance = manifest.allowance(install, profile)
    console.plain(f"profile   : {record.profile}")
    console.plain(f"machine id: {record.machine_id}")
    console.plain(f"signature : {'valid' if allowance.grants_verified else 'unverified'}")
    console.plain("granted:")
    for path in sorted(record.granted) or ["  (none)"]:
        console.plain(f"  {path}")
    console.plain("owned:")
    for path in sorted(record.owned) or ["  (none)"]:
        console.plain(f"  {path}")
    return 0


def cmd_access_grant(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    profile = args.profile or install.settings.profile
    manifest.grant(install, profile, args.paths)
    console.ok(f"Granted to '{profile}': {', '.join(args.paths)}")
    console.warn(f"grants are now unsigned -- re-sign with: drave admin sign {profile}")
    return 0


def cmd_access_revoke(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    profile = args.profile or install.settings.profile
    manifest.revoke(install, profile, args.paths)
    console.ok(f"Revoked from '{profile}': {', '.join(args.paths)}")
    console.warn(f"grants are now unsigned -- re-sign with: drave admin sign {profile}")
    return 0


def cmd_access_refresh(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    profile = args.profile or install.settings.profile
    if not profile:
        raise UsageError("no profile given, and none is set in settings.json")
    update = manifest.refresh_owned(install, profile)
    if update.baseline_recorded is not None:
        console.ok(
            f"Baseline recorded for '{profile}': "
            f"{update.baseline_recorded} existing entry(ies) left unclaimed."
        )
    elif update.added:
        console.ok(f"Claimed {len(update.added)} new entry(ies) for '{profile}'.")
        for entry in update.added:
            console.detail(entry)
    else:
        console.ok(f"Nothing new to claim for '{profile}'.")
    return 0


# ---------------------------------------------------------------------------
# Handlers: schedule, autopush, disconnect, utilities
# ---------------------------------------------------------------------------
def cmd_schedule_install(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    when = args.at or install.settings.effective_push_time
    summary = scheduler.for_platform(install).register(when)
    console.ok(summary)
    console.detail(scheduler.for_platform(install).environment_note())
    return 0


def cmd_schedule_remove(args: argparse.Namespace, console: Console) -> int:
    removed = scheduler.for_platform(_install(args)).unregister()
    console.ok("Removed: " + ", ".join(removed) if removed else "Nothing to remove.")
    return 0


def cmd_schedule_status(args: argparse.Namespace, console: Console) -> int:
    console.plain(scheduler.for_platform(_install(args)).status().detail)
    return 0


def cmd_autopush(args: argparse.Namespace, console: Console) -> int:
    return AutoPush(_install(args), console=console).run()


def cmd_disconnect(args: argparse.Namespace, console: Console) -> int:
    return Disconnect(
        _install(args), console=console, assume_yes=args.yes
    ).run(wipe_data=args.wipe_data)


def cmd_uninstall(args: argparse.Namespace, console: Console) -> int:
    # Works from anywhere: without a root there is no vault or remote to
    # disconnect, but the schedule, state and package can still go.
    try:
        install: Install | None = _install(args)
    except ConfigurationError:
        install = None
    return Uninstall(install, console=console, assume_yes=args.yes).run(
        remove_tools=args.remove_tools, delete_data=args.delete_data
    )


def cmd_gen_excludes(args: argparse.Namespace, console: Console) -> int:
    install = _install(args)
    destination = (
        Path(args.output).expanduser()
        if args.output
        else (
            install.sync_filter_path
            if args.format == "rclone"
            else install.revision_excludes_path
        )
    )
    rule_set = ignores.write(install.root, destination, fmt=args.format)
    console.ok(f"Wrote {args.format} rules to {destination}")
    console.detail(f"{rule_set.file_count} .gitignore file(s), {len(rule_set.rules)} rule(s)")
    for path, reason in rule_set.unreadable:
        console.warn(f"could not read {path}: {reason}")
    return 0


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drave",
        description=(
            "Never-destructive folder sync with encrypted revision history. "
            "Commands act on the Drave root containing your current directory."
        ),
        epilog=(
            "The habit that keeps this simple: 'drave pull' when you sit down, "
            "'drave push' when you finish."
        ),
    )
    parser.add_argument("--version", action="version", version=f"drave {__version__}")
    parser.add_argument(
        "--root",
        metavar="DIR",
        help="act on this Drave root instead of discovering one from the cwd",
    )
    parser.add_argument("--no-color", action="store_true", help="disable coloured output")
    parser.add_argument("-q", "--quiet", action="store_true", help="only report problems")

    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # -- setup and inspection ---------------------------------------------
    p = sub.add_parser("init-root", help="mark the current directory as a Drave root")
    p.add_argument("directory", nargs="?", help="directory to initialise (default: .)")
    p.set_defaults(handler=cmd_init_root, needs_root=False)

    p = sub.add_parser("status", help="show connection, revision, vault and schedule state")
    p.set_defaults(handler=cmd_status, needs_root=False)

    p = sub.add_parser("doctor", help="diagnose setup problems; non-zero exit if unhealthy")
    p.set_defaults(handler=cmd_doctor, needs_root=False)

    p = sub.add_parser("where", help="print the Drave root this shell acts on")
    p.set_defaults(handler=cmd_where)

    # -- transfers ---------------------------------------------------------
    for mode, help_text in (
        ("push", "upload the current directory and below"),
        ("pull", "download the current directory and below"),
        ("sync", "pull then push (the safe order)"),
    ):
        p = sub.add_parser(
            mode,
            aliases=["update"] if mode == "sync" else [],
            help=help_text,
        )
        p.add_argument(
            "-a", "--all", action="store_true",
            help="act on the whole root regardless of the current directory",
        )
        p.add_argument(
            "--accept-deletions", action="store_true",
            help="record a large number of missing files as deleted on purpose",
        )
        if mode == "pull":
            p.add_argument("--snapshot", metavar="ID", help="restore this revision instead")
            p.add_argument("--to", metavar="DIR", help="with --snapshot, restore into DIR")
        p.set_defaults(handler=cmd_transfer, mode=mode)

    # -- skip list -------------------------------------------------------
    skip = sub.add_parser(
        "skip", help="paths this machine will not download (filled in when you delete)"
    ).add_subparsers(dest="skip_command", metavar="<subcommand>", required=True)
    skip.add_parser("list", help="show what this machine skips").set_defaults(
        handler=cmd_skip_list
    )
    p = skip.add_parser("add", help="stop downloading paths to this machine")
    p.add_argument("paths", nargs="+")
    p.set_defaults(handler=cmd_skip_add)
    p = skip.add_parser("remove", help="download paths to this machine again")
    p.add_argument("paths", nargs="+")
    p.set_defaults(handler=cmd_skip_remove)

    # -- revision history --------------------------------------------------
    p = sub.add_parser("init", help="create the encrypted revision repository")
    p.set_defaults(handler=cmd_revisions_init)

    p = sub.add_parser("snapshot", aliases=["commit"], help="record the current state")
    p.add_argument("message", nargs="*", help="optional label for the revision")
    p.set_defaults(handler=cmd_snapshot)

    p = sub.add_parser("log", aliases=["revisions"], help="list revisions")
    p.add_argument("-n", "--limit", type=int, default=30)
    p.set_defaults(handler=cmd_log)

    p = sub.add_parser("restore", help="put files back to a revision")
    p.add_argument("revision", nargs="?", default="latest")
    p.add_argument("--to", metavar="DIR", help="restore into DIR instead of in place")
    p.set_defaults(handler=cmd_restore)

    p = sub.add_parser("check", help="verify revision repository integrity")
    p.set_defaults(handler=cmd_check)

    p = sub.add_parser("prune", aliases=["forget-old"], help="drop old revisions")
    p.set_defaults(handler=cmd_prune)

    # -- vault -------------------------------------------------------------
    p = sub.add_parser("unlock", help="decrypt the folders this profile may open")
    p.add_argument("profile", nargs="?")
    p.set_defaults(handler=cmd_unlock)

    p = sub.add_parser("lock", help="re-encrypt changes and wipe the plaintext")
    p.add_argument("profile", nargs="?")
    p.set_defaults(handler=cmd_lock)

    vault = sub.add_parser("vault", help="inspect the vault").add_subparsers(
        dest="vault_command", metavar="<subcommand>", required=True
    )
    vault.add_parser("status", help="folders, profiles, locked/unlocked").set_defaults(
        handler=cmd_vault_status
    )
    p = vault.add_parser("ls", help="folders this profile may open")
    p.add_argument("profile", nargs="?")
    p.set_defaults(handler=cmd_vault_ls)
    p = vault.add_parser("audit", help="recent vault events")
    p.add_argument("-n", "--limit", type=int, default=20)
    p.set_defaults(handler=cmd_vault_audit)
    vault.add_parser("verify", help="check the policy signature and audit chain").set_defaults(
        handler=cmd_vault_verify
    )

    admin = sub.add_parser("admin", help="vault administration").add_subparsers(
        dest="admin_command", metavar="<subcommand>", required=True
    )
    admin.add_parser("init", help="create the vault and the admin key").set_defaults(
        handler=cmd_admin_init
    )
    p = admin.add_parser("add-folder", help="create an encrypted folder vault")
    p.add_argument("name")
    p.add_argument("--import", dest="import_from", metavar="DIR",
                   help="seed the vault from an existing directory")
    p.set_defaults(handler=cmd_admin_add_folder)
    p = admin.add_parser("add-profile", help="create a profile")
    p.add_argument("name")
    p.add_argument("--device-hint", help="hostname of the machine that will use it")
    p.set_defaults(handler=cmd_admin_add_profile)
    p = admin.add_parser("grant", help="give a profile access to a folder")
    p.add_argument("profile")
    p.add_argument("folder")
    p.add_argument("--mode", choices=["ro", "rw"], default="ro")
    p.set_defaults(handler=cmd_admin_grant)
    p = admin.add_parser("revoke", help="remove a profile's access to a folder")
    p.add_argument("profile")
    p.add_argument("folder")
    p.add_argument("--rotate", action="store_true",
                   help="also re-key the folder, denying future reads")
    p.set_defaults(handler=cmd_admin_revoke)
    p = admin.add_parser("rotate", help="re-key a folder")
    p.add_argument("folder")
    p.set_defaults(handler=cmd_admin_rotate)
    p = admin.add_parser("sign", help="sign a profile's access manifest")
    p.add_argument("profile")
    p.set_defaults(handler=cmd_admin_sign)

    # -- access manifests --------------------------------------------------
    access = sub.add_parser(
        "access", help="per-profile transfer manifests (what moves, not what opens)"
    ).add_subparsers(dest="access_command", metavar="<subcommand>", required=True)
    access.add_parser("list", help="every profile's manifest").set_defaults(
        handler=cmd_access_list
    )
    p = access.add_parser("show", help="one profile in detail")
    p.add_argument("profile", nargs="?")
    p.set_defaults(handler=cmd_access_show)
    p = access.add_parser("grant", help="allow a profile to transfer paths")
    p.add_argument("profile")
    p.add_argument("paths", nargs="+")
    p.set_defaults(handler=cmd_access_grant)
    p = access.add_parser("revoke", help="stop a profile transferring paths")
    p.add_argument("profile")
    p.add_argument("paths", nargs="+")
    p.set_defaults(handler=cmd_access_revoke)
    p = access.add_parser("refresh", help="claim entries created on this machine")
    p.add_argument("profile", nargs="?")
    p.set_defaults(handler=cmd_access_refresh)

    # -- schedule ----------------------------------------------------------
    schedule = sub.add_parser("schedule", help="the unattended daily push").add_subparsers(
        dest="schedule_command", metavar="<subcommand>", required=True
    )
    p = schedule.add_parser("install", help="register with the OS scheduler")
    p.add_argument("--at", metavar="HH:MM", help="override the time in settings.json")
    p.set_defaults(handler=cmd_schedule_install)
    schedule.add_parser("remove", help="unregister").set_defaults(handler=cmd_schedule_remove)
    schedule.add_parser("status", help="is it registered?").set_defaults(
        handler=cmd_schedule_status
    )

    # -- the scheduled entry point itself ---------------------------------
    p = sub.add_parser(
        "autopush",
        help="the guarded push the scheduler runs (battery and network aware)",
    )
    p.set_defaults(handler=cmd_autopush)

    # -- disconnect --------------------------------------------------------
    p = sub.add_parser(
        "disconnect", aliases=["logout"], help="remove this machine's access to the remote"
    )
    p.add_argument("--wipe-data", action="store_true",
                   help="also delete local state and the data folder")
    p.add_argument("-y", "--yes", action="store_true", help="do not prompt")
    p.set_defaults(handler=cmd_disconnect)

    p = sub.add_parser(
        "uninstall",
        help="remove Drave from this machine (asks for the revision password)",
    )
    p.add_argument("--remove-tools", action="store_true",
                   help="also uninstall rclone and restic")
    p.add_argument("--delete-data", action="store_true",
                   help="also delete the Drave folder and the files in it")
    p.add_argument("-y", "--yes", action="store_true",
                   help="skip confirmations (the revision password is still asked)")
    p.set_defaults(handler=cmd_uninstall)

    # -- utilities ---------------------------------------------------------
    p = sub.add_parser("gen-excludes", help="write exclude rules from your .gitignore files")
    p.add_argument(
        "--format", choices=sorted(ignores.EMITTERS), default="rclone",
        help="output dialect (default: rclone)",
    )
    p.add_argument("-o", "--output", metavar="FILE")
    p.set_defaults(handler=cmd_gen_excludes)

    _describe_subcommands(parser)
    return parser


def _describe_subcommands(parser: argparse.ArgumentParser) -> None:
    """Show each subcommand's one-line help at the top of its own ``--help``.

    argparse only puts ``help=`` in the parent's command list, so ``drave init
    --help`` printed a bare usage line and never said what the command does.
    """
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        summaries = {choice.dest: choice.help for choice in action._choices_actions}
        for name, child in action.choices.items():
            if child.description is None and summaries.get(name):
                child.description = summaries[name]
            _describe_subcommands(child)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    """Parse, dispatch, and translate exceptions into exit codes.

    The only place that turns a :class:`DraveError` into an exit code, and the
    only place that exits. A genuine bug is deliberately *not* caught — a traceback is
    the correct output for "we did not anticipate this", and swallowing it would
    make the bug someone else's mystery.
    """
    if sys.version_info < MIN_PYTHON:
        # pip refuses to install on an older Python, so this only catches running
        # from a source checkout. Say what to do instead of failing obscurely.
        needed = ".".join(str(part) for part in MIN_PYTHON)
        sys.stderr.write(
            f"drave needs Python {needed} or newer; this is "
            f"{platform.python_version()} ({sys.executable}).\n"
            "Install a newer Python from https://www.python.org/downloads/ "
            f"(Windows: winget install --id Python.Python.{needed} -e).\n"
        )
        return 69

    parser = build_parser()
    argv = list(argv) if argv is not None else sys.argv[1:]
    # `drave --uninstall` reads like an installer flag, so accept it as the verb.
    argv = ["uninstall" if arg == "--uninstall" else arg for arg in argv]
    # No arguments is the most common invocation, and 'show me where things
    # stand' is the most useful thing it could mean.
    args = parser.parse_args(argv)
    if getattr(args, "handler", None) is None:
        args = parser.parse_args(["status"])

    console = _console(args)
    try:
        # argparse defaults are untyped, so the handler comes back as Any.
        exit_code: int = args.handler(args, console)
        return exit_code
    except DraveError as exc:
        console.failure(exc.message, hint=exc.hint)
        return exc.exit_code
    except KeyboardInterrupt:
        console.plain("")
        console.warn("interrupted.")
        return 130
    except BrokenPipeError:  # pragma: no cover - `drave log | head`
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
