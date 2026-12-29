# Drave

Keep a folder backed up and mirrored across your machines, using cloud storage you already own — with encrypted revision history, and without a sync tool that can ever delete your work.

```console
$ drave sync
==> drave sync -- scope: (whole root)
==> Building ignore rules from your .gitignore files
    7 .gitignore file(s) read
==> Pulling newer files down from the remote
==> Pushing changes up to the remote

drave sync complete  (2026-02-14_09-12-03)
    scope  : (whole root)
    local  : /home/you/work
    remote : gdrive:drave/current
    log    : /home/you/.local/state/drave/last-run.log
```

Drave is a thin, careful layer over two excellent tools: [rclone](https://rclone.org) for transfers and [restic](https://restic.net) for history. It adds the parts they leave to you — a never-destructive transfer policy, `.gitignore` as the single exclude list, an unattended schedule that knows when not to run, and optional per-profile encrypted folders.

---

## Why another sync tool

Most sync tools make the destination match the source. That is the right default for a mirror and the wrong one for your only backup: a local mistake propagates, and a deletion is a deletion everywhere.

Drave makes four guarantees instead, and each is one flag rather than a promise:

| Guarantee | How |
| --- | --- |
| **Nothing is ever deleted** on either side | `rclone copy`, never `rclone sync` |
| **The newer file wins** a conflict | `--update` |
| **Overwritten files are kept**, not discarded | `--backup-dir <timestamped>` |
| `sync` **cannot clobber another machine's work** | pull runs before push, always |

On top of that, `restic` gives you an encrypted, deduplicated history you can roll back to, stored on the same remote and reached through the same credential.

### What Drave is not

- **Not real-time.** It runs when you ask it to and once a day on a schedule. If you want continuous replication, use Syncthing — Drave can even generate its ignore file (`drave gen-excludes --format stignore`).
- **Not a substitute for offsite backup you don't control.** One remote is one remote.
- **Not a multi-user permission system.** See [the honest limits](#honest-limits).

---

## Install

Requires Python 3.12 or newer, [rclone](https://rclone.org), and [restic](https://restic.net) (for revision history and encrypted folders). The installers below find a suitable Python and offer to install anything missing.

```bash
pip install git+https://github.com/Abhi867/drave

cd /path/to/the/folder/you/want/synced
drave init-root
rclone config                  # create a remote, once
$EDITOR .drave/settings/settings.json
drave doctor                   # confirm everything is wired up
drave schedule install         # register the daily push
```

Step-by-step Windows guide with every command and the fix for each common error: [docs/installation.md](docs/installation.md).

Or run the installer. It installs Python (asking first), rclone, restic and Drave, and creates the root. If an rclone remote already exists, it also registers the schedule and runs `drave doctor`. On Windows it also adds `drave` to your `PATH`; on macOS and Linux it prints the line to add:

```bash
./install/install.sh /path/to/folder            # macOS, Linux
powershell -ExecutionPolicy Bypass -File install\install.ps1 D:\folder   # Windows
```

---

## Everyday use

Run these from anywhere inside your Drave root, in any shell.

```bash
drave pull            # when you sit down
drave push            # when you finish
drave sync            # both, in the safe order
drave status          # where things stand
drave doctor          # why isn't it working?
```

**Commands act on the directory you are standing in.** Like `git`, Drave walks up to find the root that owns your current directory. Run `drave push` inside `Work/client` and only that subtree transfers — keeping its position in the remote layout. Add `--all` to act on the whole root regardless.

That also means one installed `drave` serves any number of roots on a machine. `drave where` tells you which one you are in. Only one of them can have the nightly scheduled push, though: see [configuration.md](docs/configuration.md#one-scheduled-root-per-user-account).

### Deleting something on one machine

Drave never deletes, so on its own a file you delete would come back on the next pull. Instead, each run notices what you deleted on this machine since the last one and writes it to `.drave/settings/skip.txt`. This machine then stops downloading it. The remote keeps it, and your other machines keep receiving it.

```bash
drave skip list                   # what this machine no longer downloads
drave skip remove Work/Old        # download it again on the next pull
drave skip add Archive            # stop downloading something without deleting it
```

`skip.txt` is plain text, one path per line, and you can edit it by hand. Recreating a skipped path locally removes it from the list automatically. If most of the tracked files vanish at once (an unplugged disk, a moved folder), `pull` stops and asks for `--accept-deletions` rather than skipping everything.

### Revision history

```bash
drave init                        # create the encrypted repository (first machine)
drave snapshot "before refactor"  # record a revision
drave log                         # list revisions
drave restore 824ccee5            # roll back to one
drave restore 824ccee5 --to /tmp/peek   # or extract it somewhere else
drave check                       # verify repository integrity
drave prune                       # drop old revisions (keeps 7d/8w/12m)
```

> **The repository password is the only key to your history.** The first machine generates a random one and tells you where it is. Put it in a password manager and copy it to your other machines. There is no recovery.

### Encrypted per-profile folders

Optional. Use it when a folder should be readable on your laptop but not on a shared or work machine. Folders you have no key for are not hidden — they are ciphertext.

```bash
drave admin init                          # once, on the admin machine
drave admin add-profile office_desktop
drave admin add-folder Finance --import ~/finance-plain   # copies; source outside the root
drave admin grant office_desktop Finance --mode rw

drave unlock                              # decrypt what this profile may open
drave lock                                # re-encrypt and wipe the plaintext
drave vault audit                         # who opened what, when
```

See [docs/security-model.md](docs/security-model.md) for the scheme and its threat model.

### Which files each machine transfers

Alongside encryption, each profile has a manifest listing what it may *transfer*:

```bash
drave access list
drave access grant office_desktop Work Reference
drave admin sign office_desktop           # grants are Ed25519-signed
```

When `profile` is set, anything you create on a machine is claimed for that profile automatically on the next push, so your own work always syncs without being asked.

---

## Configuration

Per-machine, at `<root>/.drave/settings/settings.json`. **Never synced** — so your laptop can push at a different time, or act as a different profile, without touching your desktop.

```json
{
  "remote": "gdrive:drave/current",
  "history_base": "gdrive:drave/history",
  "revision_repo_path": "drave/revisions",
  "push_time": "23:17",
  "battery_min": 20,
  "revisions": true,
  "profile": ""
}
```

A malformed settings file cannot stop a backup: anything missing, blank or unparseable falls back to the built-in default. Unreadable files, unknown keys and invalid values are reported by `drave doctor`. Keys starting with `_` are treated as comments, since JSON has none.

Full reference: [docs/configuration.md](docs/configuration.md).

---

## How it is laid out

The design rests on one rule: **nothing travels by two routes**, so nothing can arrive twice and disagree.

| What | Where | How it travels |
| --- | --- | --- |
| The code | site-packages | `pip` |
| Your files | the Drave root | cloud sync |
| Encrypted vaults | `<root>/.vault` | cloud sync, as ciphertext |
| Per-machine settings | `<root>/.drave/settings` | never |
| Logs, filters, repository password | an OS state directory | never |

State lives outside the root, per platform:

| OS | State directory |
| --- | --- |
| Windows | `%LOCALAPPDATA%\drave` |
| macOS | `~/Library/Application Support/drave` |
| Linux | `$XDG_STATE_HOME/drave` (or `~/.local/state/drave`) |

### Excludes come from your `.gitignore` files

Drave never asks you to maintain a second exclude list. It reads every `.gitignore` in the tree — root and nested — and translates them for whichever tool is downstream:

```
.gitignore files ──▶ [IgnoreRule] ──┬──▶ rclone --filter-from
                                    ├──▶ restic --exclude-file
                                    └──▶ Syncthing .stignore
                                                 ▲
protected paths ─────────────────────────────────┘
(.drave/, .vault/unlocked/, the session file, the admin keys)
always excluded, placed so that no `!` rule can re-include them
```

Negation works as in git: `*.log` then `!keep.log` keeps `keep.log`, and a nested `.gitignore` overrides the root's.

`.git` directories are always excluded: history is restic's job, and copying a live `.git` through newer-wins/never-delete rules can interleave objects from two machines and corrupt the repository.

Architecture in full: [docs/architecture.md](docs/architecture.md).

### Documentation map

| Document | What it covers |
| --- | --- |
| [docs/installation.md](docs/installation.md) | **Start here on Windows:** every command and rclone answer, plus fixes for real installation errors |
| [docs/running.md](docs/running.md) | The runbook: install, connect storage, verify, daily commands, migration, troubleshooting |
| [docs/setup-new-pc.md](docs/setup-new-pc.md) | Step by step: adding a Windows PC, making it the admin, setting up someone else's PC, and removing it |
| [docs/architecture.md](docs/architecture.md) | How the code is built, and why each decision was made |
| [docs/security-model.md](docs/security-model.md) | What is protected, what is not, and the encryption scheme |
| [docs/configuration.md](docs/configuration.md) | Every setting, environment variable and required ignore rule |

---

## Honest limits

Stated here rather than buried, because a backup tool that oversells itself is worse than one that doesn't.

- **The access manifest is a transfer filter, not a permission boundary.** Cloud storage cannot check which machine is asking — it serves any object to anything holding the token. A machine that edits its own manifest transfers more. *Encryption is the actual boundary.* The manifest is bandwidth control and tidiness.
- **Revocation is not retroactive.** Removing a profile's access denies *future* reads once you rotate the key. A copy it already decrypted is already theirs.
- `secure_wipe` **is best effort.** SSD wear-levelling means the block you overwrote is probably not the block that held the data, and copy-on-write filesystems may keep the original extent in a snapshot. Full-disk encryption is the real defence.
- **The audit log is evidence, not prevention.** The hash chain detects edits and deletions in the middle of the log. Anyone who can write the file can rewrite the chain from an edit forward, and truncating the end leaves a self-consistent prefix.
- `.gitignore` **translation is close, not exact.** git matches per-directory; rclone and restic match full paths. Drave's failure mode is "copied a file you'd rather it skipped", never "skipped a file you needed".
- **Two machines editing one file between syncs**: newer wins, and the overwritten copy is kept rather than merged: in `history_base` on the remote after a push, or in `local-history` in this machine's state directory after a pull.

---

## Development

```bash
git clone https://github.com/Abhi867/drave
cd drave
pip install -e ".[dev]"

pytest                 # ~350 tests, no rclone or restic required
ruff check .
mypy
```

The suite never touches a real Drave root: every test builds a root under `tmp_path`, and most inject a fake command runner, so they assert on *what would have been run*. A few tests start real processes, and the real-restic test is skipped when restic is not installed. See `tests/support.py`.

Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Security issues: [SECURITY.md](SECURITY.md).

---

## License

[MIT](LICENSE). You may use, copy, modify, merge, publish, distribute, sublicense and sell Drave for any purpose, provided the copyright and licence notice is kept. It comes with no warranty: test your backups and restores before you rely on them.
