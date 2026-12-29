# Architecture

This document explains how Drave is put together and, more importantly, *why* —
the constraints that produced each decision. If you are changing the code, read
this first; several things that look accidental are load-bearing.

## The organising rule

> **Git owns the code. The cloud owns the data. The OS owns the machine state.**
> Nothing travels by two routes.

Sync tools acquire their worst bugs when the same information can arrive by two
paths, because then two copies can disagree and something has to decide which
wins. Drave removes the question by construction:

| What | Where | How it travels |
|---|---|---|
| The code | site-packages, or a checkout | `pip` / `git pull` |
| Your files | the Drave root | cloud sync |
| Encrypted vaults | `<root>/.vault` | cloud sync (folder data and keybundles as ciphertext) |
| Per-machine settings | `<root>/.drave/settings` | never |
| Logs, filters, repository password | an OS state directory | never |

The repository password is the sharpest case. It is the only key to the encrypted
history, so it lives outside the synced tree — uploading it beside the data it
protects would make the encryption decorative.

## The whole system

```
             ┌─────────────────────────── your machine ───────────────────────────┐
             │                                                                    │
.gitignore ──┼─▶ ignores ──▶ filter file              filters, skiplist, manifest │
files        │   (one parse)  1. .git                 narrow the tail and add     │
             │                2. protected paths      skips on top                │
             │                3. your rules, last first          │                │
             │                4. + /**                           ▼                │
             │                                     sync: pull, then push ─────────┼──▶ rclone copy ──▶ remote: drave/current/
             │                                                                    │    (overwritten files ──▶ drave/history/)
             │   history: restic snapshots of the whole root ─────────────────────┼──▶ encrypted  ──▶ remote: drave/revisions/
             │                                                                    │
             │   vault: one restic repository per folder, keyed by its DEK        │
             │      .vault/vaults/<folder>   ciphertext, synced with your files   │
             │          ▲  lock: backup must fully succeed, then wipe             │
             │          ▼  unlock: list snapshots, restore, wipe on failure       │
             │      .vault/unlocked/<folder> plaintext, never synced              │
             │                                                                    │
             │   scheduler ──▶ autopush (nightly, never prompts)                  │
             └────────────────────────────────────────────────────────────────────┘
```

Everything under `.vault/` except `unlocked/`, the session file and the admin keys
travels with your files. The folder data and the keybundles are ciphertext; the
policy, its signature, `admin.pub`, the access manifests and the audit logs are
readable text. Those protected paths never travel, whatever your `.gitignore`
says, and neither do restic's `locks/` or a rotation's half-built `*.building/`
repository (see [One ignore parser, three emitters](#one-ignore-parser-three-emitters)).

## Module map

Bottom-up. Each layer may import from the ones above it in this list, never below.

```
errors      the exception hierarchy; exit codes. No imports.
names       which folder and profile names are allowed.
trust       pinning the admin public key on each machine.
console     terminal output. One implementation.
processes   Runner protocol, SubprocessRunner, Rclone, Restic.
config      Settings — a frozen dataclass, loaded from an explicit path.
layout      Install — root discovery, and every path derived from it.
fsutil      secure_wipe, private writes, is_dangerous_target.
ignores     one .gitignore parser, three emitters.
filters     narrowing an rclone filter by scope and manifest.
manifest    per-profile transfer manifests; grants signed.
skiplist    what this machine deleted, so it stops downloading it.
sync        SyncEngine: push / pull / sync.
history     RevisionStore: the restic repository.
scheduler   OS scheduler backends; battery and network probes.
vault/      per-profile encrypted folders (see below).
diagnostics status and doctor.
autopush    the guarded scheduled run.
disconnect  removing a machine's access.
uninstall   disconnect, plus the state folder and the package.
cli         one argparse dispatch table.
```

The `vault` package layers the same way:

```
vault/crypto    scrypt, Fernet, Ed25519. No I/O at all.
vault/layout    where files live inside a vault root.
vault/policy    the signed document: which folders and profiles exist.
vault/keys      admin key, admin keystore, profile keybundles.
vault/audit     append-only hash-chained logs, one per machine.
vault/store     one folder's restic repository.
vault/service   unlock / lock / admin, sequenced correctly.
```

## Decisions worth knowing

### Nothing below the CLI calls `sys.exit`

Library code raises; `cli.main` is the only place that catches and exits. This is
what makes the modules importable and testable — a function that exits cannot be
asserted on, and one that exits from inside a loop cannot be recovered from.

Exit codes follow `sysexits.h`, so a shell caller or the OS scheduler can tell
"you configured me wrong" (`78`) from "the network was down" (`69`).

Genuine bugs are deliberately *not* caught. A traceback is the correct output for
"we did not anticipate this"; swallowing it makes the bug someone else's mystery.

### Configuration is data, not module globals

`Settings` is a frozen dataclass loaded from a path you pass in. An earlier design
read the settings file at import time into module-level constants, which meant
tests had to rebind module attributes, and a machine hosting two roots could only
ever see one set of settings — whichever was read first won for the life of the
process.

Loading **never raises.** This file is hand-edited and the scheduled push runs at
23:17 with nobody watching, so a typo must not become weeks of missed backups.
Unparseable JSON, wrong types and unknown keys all degrade to defaults and surface
as warnings in `drave doctor`.

### Root discovery walks up, like git

`locate_root()` walks up from the working directory looking for a `.drave` marker.
That is what lets one installed command serve several roots, acting on whichever
you are standing in.

`DRAVE_ROOT` overrides it, and the scheduler always sets it: a scheduled task has
no meaningful working directory, so directory-walk discovery cannot work there.

### External tools go through an injectable `Runner`

`processes.Runner` is a protocol; `SubprocessRunner` is the real implementation and
tests substitute a fake. The alternative — monkeypatching `subprocess.run` —
patches it for the whole interpreter, so a test meaning to intercept one rclone
call also silently intercepts anything else the code spawns.

`Restic` is bound to one repository and one password at construction, because the
per-folder vaults each use a *different* password. Binding makes mixing them a
type error rather than a silent cross-repository operation.

### One ignore parser, three emitters

The parse is fiddly and the failure mode is silent: a wrong pattern does not raise,
it simply never matches, and the only symptom is that a backup quietly includes
`node_modules`. So the parse happens once into `IgnoreRule` objects, and each
emitter is a pure function of those fields.

This replaced two scripts that each re-implemented the parse. They had already
drifted — only one skipped the `.drave` control directory while walking, so the
control directory's own `.gitignore` (rules about what *git* should track) leaked
into the exclude list deciding which of your files got backed up.

The anchoring rules genuinely differ per tool, which is why each has its own test:

| Tool | Anchoring | Which rule wins |
|---|---|---|
| rclone | leading `/` anchors to the transfer root | first match |
| restic | matches a path *suffix* — a leading `/` would anchor to `C:\` and never match | last match |
| Syncthing | leading `/` anchors to the folder root | first match |

git lets the **last** matching rule win, and a nested `.gitignore` overrides its
parents. So rules are collected shallowest file first, and the first-match emitters
write them in reverse: `*.log` then `!keep.log` becomes `+ keep.log` above
`- *.log`. Writing them in file order silently inverts every negation.

The paths in `ignores.REQUIRED_IGNORE_RULES` (`.drave/`, `.vault/unlocked/`, the
session file and the admin keys) are emitted where no user rule can win: first for
rclone and Syncthing, last for restic. They are also kept in the root `.gitignore`
for git and for readers, but the emitters do not rely on that copy, because a
`!*.key` anywhere in a `.gitignore` would otherwise upload the admin key.
`ignores.PROTECTED_RULES` adds two more the emitters always place there but
`.gitignore` is not required to carry: restic's `locks/` inside each vault (a lock
that reached the remote would come back forever, since sync never deletes) and a
rotation's half-built `*.building/` repository.

```
rclone / Syncthing filter          restic exclude file
─────────────────────────          ───────────────────
.git                               .git
protected paths   ◀── wins         your rules, in file order
your rules, last first             protected paths   ◀── wins
+ /**  (catch-all)
```

### Narrowing rewrites the *tail* of the filter

rclone evaluates rules top to bottom and stops at the first match. The generated
filter ends with `+ /**` ("include everything not already excluded"); to restrict a
transfer, `filters.restrict` replaces that catch-all with explicit includes
followed by `- /**`.

The ignore rules therefore stay **above** the includes, so narrowing a transfer can
never re-include something `.gitignore` excluded. Prepending the includes, or
appending them after a catch-all include, would both break that quietly.

Include rules also emit the parent chain: rclone will not walk into a directory it
has no include rule for, so `+ /Work/client/**` without `+ /Work/` transfers
nothing at all.

### `None` and `[]` mean different things

Throughout the manifest and filter code:

- `None` — no manifest, no restriction.
- `[]` — a manifest exists and permits nothing.

They arrive as the same emptiness from different places, and only the caller knows
which it is holding. That is why `filters.restrict` takes an explicit `apply_empty`
flag rather than guessing: guessing is how a deliberate fail-open default becomes a
fail-closed outage.

### Fail open on the filter, fail closed on the signature

Two opposite defaults, for two different risks.

`manifest.load` is **total**: a missing file, unparseable YAML, or PyYAML not being
installed all return `None`, so a machine that cannot read its manifest keeps
backing up. Losing the filter is an inconvenience; losing the backup is the thing
Drave exists to prevent.

Grant *signatures* fail closed: an unsigned or altered manifest yields **no**
grants, never all of them.

Note that `yaml.YAMLError` is not a `ValueError`. Catching only
`(OSError, ValueError)` — the obvious guess — lets a corrupt manifest escape as an
unhandled exception and abort the backup, which is exactly the outcome the total
function was written to avoid.

### Ownership takes a baseline first

"Owned" must mean "this machine made it", not "this machine can see it". A machine
may hold entries it was never granted: pre-existing data, another profile's
folders, anything left on disk. Claiming every unlisted name on the first run would
hand each machine ownership of everything present and quietly defeat the manifest.

So the first `refresh_owned` records what already exists and claims none of it.
Only names appearing after that baseline are added.

The manifest is per profile, not per machine (`.vault/access/<profile>.yml`).
Machines that share a profile share one `owned` list and one baseline, taken by
whichever of them ran first.

### The scheduler is one module, not three languages

Previously the Windows installer created a scheduled task in PowerShell, the POSIX
installer wrote a crontab line in bash, and `logout` removed both in Python. Three
implementations of "what is this task called" is two too many, and they had drifted
— the removal code carried a hard-coded list of historical task names because the
creation code used to bake the run time into the name.

Now `scheduler.py` defines the name and shape once, with a backend per platform,
and the installers call `drave schedule install`.

Each backend carries what the job cannot find on its own. launchd and cron start
with a bare `PATH` (`/usr/bin:/bin`), which misses Homebrew and `/usr/local/bin`,
so the job gets the directories of the rclone and restic found at install time plus
the installing shell's `PATH`. On Windows the job is one `cmd /c` string, so a root
whose path contains `" % & | < > ^` is refused rather than pasted into it.

The network probe tries several endpoints and needs one to answer: a network that
blocks or hijacks a single well-known address would otherwise skip every night's
push.

### A local deletion becomes a skip entry, not a remote delete

Because transfers only add, a file present after the last run and missing now
was deleted by you. Each run records such paths (collapsed to the topmost
missing folder) in `.drave/settings/skip.txt` *before* building the filter, and
the filter excludes them above every other rule, so no `.gitignore` negation or
scope include can re-admit them. The comparison uses `.drave/known-files.txt`,
refreshed from `rclone lsf` after a successful transfer.

Two details are load-bearing. Only paths in the current scope are compared,
because the known list outside it was not refreshed by this run. And when most
tracked files vanish at once, deletions are not recorded and the known list is
not refreshed: a pull refuses without `--accept-deletions`, while a push (which
cannot resurrect anything) proceeds so the scheduled backup still runs.

### `sync` is pull-then-push

Order is a correctness property. Pulling first means the remote's newer files land
before we upload, so a push cannot overwrite another machine's change with a stale
local copy. Reversing it would make the last machine to run authoritative.

### The scheduled run skips rather than fails

`autopush` exits **zero** when it declines to run. A non-zero exit from a scheduled
task is a red icon in a management console for a condition that is completely
normal — on battery, or off the network.

It also never prompts. Anything needing a password is skipped, because a scheduled
task waiting on stdin hangs until the machine reboots. In particular it will never
generate a repository password: the warning telling you to back it up would go to a
log nobody reads.

A failed revision does not cancel the push. The push is the part that gets your
work off the machine.

### Vault operations fail before they delete

Lock, unlock and rotate each end by deleting something: the plaintext, or a whole
repository. Each one checks restic's result before that step. A fake restic that
always succeeds cannot show that, so `tests/test_vault_store.py` scripts the
failures.

```
lock     backup (exit 0 only) ──fail──▶ stop; plaintext and session kept
           │ ok
           ▼
         wipe .vault/unlocked/
         (a folder no longer in the profile's keybundle is wiped unsaved)

unlock   snapshots? ──none──▶ empty folder
           │ some
           ▼
         restore ──fail──▶ wipe the half-made working copy; no session written

rotate   snapshots? ──▶ restore (old DEK) ──▶ init <folder>@<new>.building (new DEK) ──▶ backup
           │ any failure: old repository untouched, .building removed
           ▼ all ok
         rename .building ──▶ <folder>@<new>
           ▼
         save keystore (new DEK) + policy (points at <folder>@<new>)
           ▼
         delete the old directory here ──▶ re-wrap profile keys
```

- **Partial backups count as failures here.** restic exits 3 when it saved a
  snapshot but could not read some files. For the revision history that is good
  enough; before a wipe it would lose exactly those files.
- **"No snapshot" is asked, not inferred.** Treating any failed restore as "empty"
  turned a held lock or a network error into a deleted folder.
- **A rotated repository gets a new directory.** Rebuilding it in place looked
  tidier, but sync never deletes: the old repository's files came back on the next
  pull and sat beside the new ones, and restic refuses a repository holding
  snapshots it cannot decrypt ("ciphertext verification failed"), so every machine
  lost the folder. Each key generation now lives in `<folder>@<id>`, the policy
  records which one is current, and the old directory left on the remote is
  harmless. `tests/test_real_restic.py` replays exactly that pull against real
  restic. The new directory starts with the latest snapshot only, so the
  folder's earlier versions live only in the old directory.
- **The new key is saved before any prompt.** Re-wrapping asks for each profile's
  password, and an interrupt there used to leave the folder under a key that
  existed only in memory. The keystore and the policy are both written before the
  old directory is deleted, so until then the old key still opens the old folder.
- **The plaintext a rotation stages goes in `unlocked/`,** which never syncs, not
  beside the repositories, which do.

### Restores name the folder, not the snapshot

A restic snapshot records the absolute path it was taken from. Restoring a whole
snapshot recreates every directory above that path and then sets their metadata,
which fails where the user may not change it: `C:\Users`, `/home`. So both the
vault and the revision history restore `ID:/path/of/the/folder` (restic's subfolder
syntax, with `C:\Drave` written `/C/Drave`), which writes the folder's contents
straight into the target. That also removed the Windows staging copy, and a guess
about where the content sat that dropped a level when a vault held one folder.

The revision repository is shared, so `drave restore latest` means the latest
snapshot of *this root from this machine* (`--host`, `--path`). An explicit id is
restored in place only if it is a snapshot of this root; another machine's goes
somewhere else with `--to DIR`.

### Disconnect order is chosen for partial failure

1. **Lock the vault.** Plaintext on disk is the only irreversible exposure, so it
   is handled first — and if it cannot be handled, the operation stops with
   credentials intact rather than leaving decrypted files on a machine that now
   looks disconnected. `--wipe-data` skips this step, because the data folder is
   about to be deleted. If you then decline that delete (or your shell is inside
   the folder), `.vault/unlocked/` stays on disk as plaintext; if you accept,
   unsaved read-write edits are lost.
2. **Delete the rclone remote.** This *is* the logout: the credential is an OAuth
   refresh token stored inside the remote's configuration.
3. **Unregister the schedule.**
4. **Print the revoke link**, because deleting a local token does not invalidate
   it server-side.

Nothing touches remote storage. A logout is not a delete.

## Testing strategy

- Every test builds a root under `tmp_path` and points `DRAVE_STATE_DIR` at a
  temporary directory, so no test can touch a developer's real settings, logs or
  repository password.
- Almost no test spawns a real process, and a fake that only ever succeeds proves
  nothing about the paths that delete: the vault tests script restic failures.
  `tests/support.FakeRunner` records argv, environment and stdin, so tests assert
  on what *would* have been run. Recording the environment and stdin matters: the
  restic password reaches the tool through `RESTIC_PASSWORD_FILE`, and the cron
  backend passes its whole crontab on stdin.
- `tests/test_real_restic.py` is the exception. Some bugs live in what restic
  itself does with a repository, which no fake can show, so it runs the vault
  against the real binary — and is skipped when restic is not installed.
- The suite runs with no rclone or restic installed, and passes on Windows, macOS
  and Linux.

## Extending it

**A different storage backend.** Everything cloud-facing is in `processes.Rclone`
and `Settings.remote`. rclone already covers 70+ providers, so a new backend
usually means a new remote in `rclone config`, not code.

**A different history backend.** `history.RevisionStore` is the only module that
knows about restic snapshots. It would need to keep `ensure_ready`,
`snapshot`, `list_revisions`, `restore`, `check` and `prune`.

**A new exclude dialect.** Add an emitter to `ignores.EMITTERS`; the CLI derives
`--format`'s choices from that mapping, so nothing else changes.

**A new platform scheduler.** Subclass `scheduler.Scheduler` and add it to
`for_platform`. The three-backend parametrised tests will hold it to the same
contract as the others.

## Known gaps

- **Scheduled failures are silent.** A failed nightly push is written to
  `autopush.log` and nowhere else. Surfacing it through a desktop notification is
  the highest-value open improvement.
- **Live-sync data is not encrypted.** Only vaults and revision history are
  ciphertext; ordinary synced files are plaintext to the storage provider.
- **rclone's shared Google OAuth client is being retired.** The docs for using
  your own client ID are commented out for now, so setups use the shared one.
- **Nothing old is ever cleaned up.** `local-history/`, `drave/history/` and a
  rotated vault's previous directory all stay until you remove them.
