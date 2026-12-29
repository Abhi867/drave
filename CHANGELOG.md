# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] — 2026-12-29

First packaged release, restructured from a personal collection of scripts into an
installable, tested project.

### Security

- **The admin key is pinned on each machine.** `admin.pub` syncs, so someone with
  the storage token could replace it and re-sign the policy and manifests with
  their own key. Each machine now remembers the key it first verified
  (`.drave/admin.pub.pin`) and refuses a different one; once a vault exists, a
  missing `admin.pub` drops the manifest grants instead of trusting them
  unchecked. `drave vault verify` prints the fingerprint to compare.
- **Folder and profile names are validated.** A name like `..` or `../x` could
  point a repository, and the wipe that follows a lock or rotation, outside the
  vault. Folder names are now letters, digits, spaces, `.`, `-` and `_`; profile
  names the same without spaces; both start with a letter or digit. A policy
  naming a repository outside `.vault/vaults/` is refused even when signed.
- **Keys and plaintext are private to their owner.** The admin key and keystore,
  keybundles, the session file and the revision password are created with mode
  `600`, and `unlocked/` with `700`, instead of the default that let other
  accounts on a Linux or macOS machine read them.
- **The Windows scheduled task cannot be turned into a command.** A root whose
  path contains `" % & | < > ^` is refused instead of being pasted into the
  task's `cmd /c` line.
- **A rotation's plaintext no longer sits where it syncs.** It is staged in
  `unlocked/`, and the half-built repository and restic's `locks/` are never
  transferred.
- GitHub Actions are pinned to commit SHAs, with Dependabot proposing updates.
- `security-model.md` now says plainly that `ro` access is not enforced by
  cryptography: a read-only profile holds the key that can write.

### Added

- **`drave uninstall`** (also `drave --uninstall`) removes Drave from a machine:
  it locks the vault, deletes the rclone remote and the schedule, removes the
  state folder and uninstalls the package. It first asks for the revision
  password, since the state folder holds the only local copy of it.
  `--remove-tools` also uninstalls rclone and restic, and `--delete-data` the
  Drave folder. Replaces the separate uninstall scripts.

- **Per-machine skip lists.** Deleting a file or folder on one machine no longer
  brings it back on the next pull. Each run records local deletions in
  `.drave/settings/skip.txt` and excludes them from that machine's transfers; the
  remote and other machines are unaffected. New `drave skip list|add|remove`,
  and `--accept-deletions` on `push`/`pull`/`sync` for the mass-deletion guard.

- **Open source under the MIT License.** Added `LICENSE`, the `license` field and
  classifier in `pyproject.toml`, and the real repository URLs
  (`github.com/Abhi867/drave`) in place of the `OWNER` placeholder.

- **A real Python package** with `pyproject.toml`, a `drave` console-script entry
  point, declared dependencies (`PyYAML`, `cryptography`), an optional `battery`
  extra (`psutil`), and a `py.typed` marker.
- **A single CLI** (`drave.cli`) with one argparse dispatch table, replacing the
  separate bash and batch launchers.
- **`drave init-root`** — create a Drave root in any directory. Roots are now
  discovered by walking up for a `.drave` marker, like git, so one installed
  command serves any number of roots on a machine.
- **`drave schedule install|remove|status`** — the OS scheduler is now driven from
  Python, with Windows Task Scheduler, launchd and cron backends behind one
  interface.
- **`drave gen-excludes --format rclone|restic|stignore`** — the ignore translator
  is exposed directly, including a Syncthing dialect.
- **`--root DIR`, `--no-color`, `--quiet`** global options.
- **A test suite** of about 350 tests that need neither rclone nor restic, and never
  touch a real Drave root. The vault and crypto code had no tests at all previously.
- **CI** across Windows, macOS and Linux on Python 3.12–3.14, plus `ruff` and
  `mypy`.
- **Docs for an outside reader**: `README.md`, `docs/running.md`,
  `docs/architecture.md`, `docs/security-model.md`, `docs/configuration.md`.
- **`docs/running.md`** -- the runbook, replacing the pre-0.1.0 `how_to_run.md`
  with correct paths and commands. Adds two things that document assumed: where a
  Google OAuth client ID and secret come from, and that an OAuth app left in
  *Testing* expires refresh tokens after 7 days, which silently kills an
  unattended nightly backup. Also documents migration from the script version and
  a troubleshooting table.
- **Repository invariant tests** (`tests/test_packaging.py`): shell scripts must be
  pure ASCII and correctly line-ended, the version must agree between the package
  and `pyproject.toml`, and the ignore rules `doctor` enforces must be the ones the
  docs describe.

### Changed

- **Python 3.12 or newer is required** (was 3.9). `requires-python`, the
  classifiers, ruff's target, mypy and the CI matrix (3.12–3.14) all moved
  together, and `drave.MIN_PYTHON` is the single constant the code checks. Running
  from source on an older Python prints which version to install instead of
  failing obscurely; `drave doctor` reports it as a FAIL.
- **The installers set up everything Drave needs.** rclone and restic are
  installed automatically when missing, since Drave cannot work without them:
  winget on Windows, Homebrew on macOS, apt, dnf or pacman on Linux. Python and
  Git are general-purpose, so the installers ask first. `install.ps1` searches
  `py -3`, `python`, `python3` and the per-user install folders for 3.12+
  (`-Yes` installs a missing Python without asking); `install.sh` offers
  Homebrew's Python on macOS and shows the right command per Linux
  distribution. Both now work as a single downloaded
  file, installing from GitHub.

- **`private_data.py` (820 lines) split** into `vault/crypto`, `vault/layout`,
  `vault/policy`, `vault/keys`, `vault/audit`, `vault/store` and `vault/service`.
- **The two `.gitignore` translators merged** into one parser with pluggable
  emitters. They had copy-pasted `norm`, `anchored_prefix` and `translate_line`.
- **Modules call functions instead of spawning subprocesses.** The sync engine,
  revision store and scheduled run previously invoked each other via
  `sys.executable`.
- **Settings are a frozen dataclass** loaded from an explicit path, not module
  globals read at import. Loading never raises; problems surface as warnings in
  `drave doctor`. Keys beginning with `_` are treated as comments.
- **Library code raises instead of exiting.** `DraveError` subclasses carry
  `sysexits.h` exit codes and an actionable `hint`; `cli.main` is the only place
  that catches and exits.
- **External tools go through an injectable `Runner`**, so tests assert on argv
  instead of monkeypatching `subprocess`.
- **The console helpers exist once.** The `_c`/`step`/`ok`/`warn`/`err` block had
  been copy-pasted into five modules, with `have()` in three and two different
  `restic()` runners.
- **Scheduler naming**: the Windows task keeps the fixed name `Drave AutoPush`
  (the script version had already stopped encoding the run time in it, after that
  orphaned a task on every schedule change); the launchd label is now
  `io.drave.autopush`; cron entries carry a marker so unrelated crontab lines
  survive both install and removal.
- **Type hints throughout**, checked by `mypy` with `disallow_untyped_defs`.
- The `cryptography` version floor replaced a runtime fallback built from
  `__import__(..., fromlist=[...])` calls for pre-38 releases.

### Fixed

- **The first `drave sync` or `drave pull` on a new setup no longer fails.** The
  remote folder does not exist until the first push, and that was reported as
  "directory not found". It now counts as nothing to pull. Any other pull failure
  still stops the run before the push.
- **The connection check no longer times out on a working Google Drive.** It
  listed the top of the remote, which on a busy Drive took 5 to 40 seconds and
  failed `push`, `autopush` and `doctor` after 20. It now makes one quota
  request (`rclone about`), and lists only on backends that lack it.
- **`drave init` no longer hangs when input is redirected on Windows.** `NUL`
  passes `isatty()`, so the password prompt waited on a console nobody was
  watching. It now refuses with the hint to copy the password file.
- **Rotating a folder key no longer breaks the folder on every machine.** The new
  repository was built in place of the old one, and because sync never deletes,
  the next pull brought the old repository's files back beside the new ones;
  restic then refused to restore ("ciphertext verification failed"). Each key
  generation now gets its own directory (`<folder>@<id>`), recorded in the
  policy. The old one is left on the remote, and the command prints the
  `rclone purge` line that removes it. Rotation also checks restic's results
  before deleting anything, and saves the new key before prompting for profile
  passwords.
- **Vault and revision restores work for a root under `C:\Users` or `/home`.**
  Restoring a whole snapshot recreated every parent folder and failed setting the
  timestamp on `C:\Users` ("Access is denied"). Restores now name the folder
  inside the snapshot and write its contents straight into the target. A vault
  holding a single folder no longer comes back one level too shallow.
- **`drave restore latest` restores this machine's revision of this root.** It
  took the newest snapshot from any machine, and on Linux and macOS wrote it to
  that machine's path. An explicit revision of another folder is now restored
  only with `--to DIR`.
- **The nightly job on macOS and Linux finds rclone and restic.** launchd and cron
  start with `PATH=/usr/bin:/bin`; the job now carries the tools' directories.
- **`drave check` and `drave prune` exit non-zero when restic fails.**
- **A failed `drave init` no longer leaves a password that opens nothing.**
- **The audit log keeps every machine's entries.** Each machine appends to its
  own `audit/<machine>.jsonl`; one shared file synced newer-wins lost the other
  machine's lines. The old `log.jsonl` is still read and verified.
- **The nightly network check tries more than one endpoint**, so a network that
  blocks `1.1.1.1` no longer skips every backup.
- **An unreadable generated filter stops the transfer** instead of letting
  everything through.
- **`drave lock` no longer wipes edits when re-encryption fails.** A failed or
  partial restic backup (exit 3) now stops the lock before the plaintext is
  wiped, and says where the edits are. A failed `drave unlock` no longer leaves
  half a working copy behind with no session to lock it.
- **A `!` line in a `.gitignore` can no longer upload vault keys or plaintext.**
  The rclone and Syncthing emitters put the required exclusions first, where no
  later rule can override them, and restic's file ends with them. `.gitignore`
  rules are now emitted in the order each tool needs for git's
  last-match-wins semantics, so `*.log` then `!keep.log` keeps `keep.log` (it
  was excluded before), and a nested `.gitignore` overrides the root's.
- **winget's restic is aliased on Windows.** The package installs
  `restic_<version>_windows_amd64.exe` and its `WinGet\Links` alias is
  unreliable; `install.ps1` now creates a `restic.exe` hard link when `restic`
  is not found.
- **`cryptography>=40` is required**; 38 and 39 lack the Ed25519 raw-bytes API the
  vault uses.

- **Access-manifest grant signatures were never verified.** `allowed_paths()` took
  `require_signature` and `admin_pub` parameters that no caller ever passed, so the
  Ed25519 verification the docstring promised did not run on the path that decided
  what transferred — a machine could widen its own grants by editing its manifest.
  Grants are now verified whenever an admin public key is present, and fail closed.
- **A corrupt manifest or policy aborted the operation instead of degrading.**
  `yaml.YAMLError` is not a `ValueError`, so `except (OSError, ValueError)` let
  parse errors escape. A machine that could not read its manifest would fail its
  backup rather than falling back to "no restriction".
- **The `.drave` control directory leaked into restic excludes.** The rclone
  translator skipped it while walking for `.gitignore` files and the restic
  translator did not, so rules about what *git* should track in the tooling
  repository affected which of your files were backed up. Both now share one
  parser with one skip list.
- **`drave --root DIR status|doctor` ignored `--root`** and reported on whichever
  root the working directory pointed at.
- **`drave disconnect --wipe-data` run from inside the root** failed with a
  confusing "could not fully remove" on Windows, where a directory cannot be
  deleted while it is a process's working directory. It now detects this and says
  what to do.
- Dead parameters removed: `append_profile_rules(..., personal_dir)` and
  `_record_ownership(mode)` were both accepted and never used.
- **`drave init-root` left a root that failed `drave doctor`.** It wrote
  `settings.json` but not the `.gitignore` safety rules that `doctor` treats as a
  FAIL, so a correctly-followed setup reported itself broken. It now appends the
  required rules (and starter exclusions, for a new file), never rewriting an
  existing `.gitignore`.
- **An em dash in `install/install.ps1`.** PowerShell 5.1 launched as
  `powershell.exe -File` reads the script as ANSI, so a single non-ASCII character
  breaks parsing of the whole file — which would have broken every Windows
  install. The pre-0.1.0 design document warned about exactly this; prose did not prevent the
  regression, so `tests/test_packaging.py` now enforces it.
- **Non-ASCII in terminal output.** `->` in a message raises `UnicodeEncodeError`
  on a Windows console using cp1252, killing the command mid-output. Runtime
  strings are now ASCII (enforced by a test), with transliteration for text
  arriving from outside, such as a path or an rclone error.

### Removed

- Hard-coded personal residue: historical Windows task names
  (`PersonalSync 1117PM`, `PersonalSync 330PM`, …), the
  `com.personal.sync.autopush` launchd label, and snapshots tagged `"project"`.
- The portable-drive vault discovery path (`PRIVATE_ROOT`, a remembered pointer
  file, and an upward walk for a `Private/` directory). It contradicted its own
  docstring and predated vaults syncing as ciphertext. `DRAVE_VAULT_ROOT` covers
  the remaining use.

### Documentation

- **Known pitfalls are documented.** A `settings.json` saved with a UTF-8 BOM is
  ignored in favour of the defaults; `add-folder --import` copies and leaves a
  plain source behind, which uploads unencrypted if it is inside the root; and
  only one root per user account can have the scheduled push.
- Corrected many statements in the docs that did not match the code (disconnect,
  revoke, encrypted-folder setup, settings parsing, security model claims).

### Known gaps carried over from the script version

- **A failed scheduled push is silent** beyond `autopush.log`.
- **Ordinary synced files are not encrypted** — only vaults and revision history.
- **rclone's shared Google OAuth client is being retired**; the docs for using
  your own client ID are commented out for now.

### Migration from the script version

Not automatic — this is a new package rather than an upgrade.

| Then | Now |
|---|---|
| `PERSONAL_DIR` | `DRAVE_ROOT` |
| `%LOCALAPPDATA%\personal-backup` | `%LOCALAPPDATA%\drave` |
| `restic-password.txt` | `revision-password.txt` — **copy this file across; it is the only key to your history** |
| `restic_repo_path` setting | `revision_repo_path` |
| `drave logout` | `drave disconnect` (`logout` still works) |
| `drave forget-old` | `drave prune` (`forget-old` still works) |
| `drave admin init-drive` | `drave admin init` |
| `drave admin rotate-folder` | `drave admin rotate` |
| `drave access sign` | `drave admin sign` |

Existing remote data is unaffected: `remote`, `history_base` and the restic
repository are all configurable, so point the new settings at your current paths.
