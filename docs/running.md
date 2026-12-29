# Running Drave

The operational runbook: installing, connecting to cloud storage, verifying, and
the day-to-day commands.

New to Drave on Windows? [installation.md](installation.md) is the step-by-step
guide. For adding another Windows PC, including one that
belongs to someone else, see [setup-new-pc.md](setup-new-pc.md).

---

## 1. Install a new machine

Requires **Python 3.12 or newer**, [rclone](https://rclone.org), and — for revision history
— [restic](https://restic.net).

```bash
python -m pip install git+https://github.com/Abhi867/drave

cd /path/to/the/folder/you/want/synced
drave init-root
```

`drave init-root` creates `<root>/.drave/settings/settings.json` and appends the
required safety exclusions to the root `.gitignore`. It never rewrites an existing
`.gitignore`; it only adds what is missing.

Then connect storage and register the schedule:

```bash
rclone config                       # create a remote (see section 3)
$EDITOR .drave/settings/settings.json
drave doctor                        # confirm it is all wired up
drave schedule install              # register the daily push
```

Or let the installer do the install part. It installs rclone and restic if they
are missing, installs the package, and runs `drave init-root`. You still run
`rclone config` and edit `settings.json` yourself:

```bash
./install/install.sh /path/to/folder                                      # macOS, Linux
powershell -ExecutionPolicy Bypass -File install\install.ps1 D:\folder    # Windows
```

> On Windows the installer adds `drave` to your user `PATH`. Open a **new**
> terminal afterwards, or `drave` will not be found. On macOS and Linux it does
> not change `PATH`; if it prints an `export PATH=...` line, add that line to your
> shell profile, then open a new terminal.

### Additional machines

Same steps, plus the revision password (section 3). There is no "second machine"
mode: every machine installs the package, creates or pulls into its own root, and
points at the same remote.

You may have **several roots on one machine**. Commands act on whichever root
contains your working directory; `drave where` prints the one in effect.

---

## 2. Where things live

| What | Path |
|---|---|
| Per-machine settings | `<root>/.drave/settings/settings.json` |
| Encrypted vaults, manifests | `<root>/.vault/` |
| Generated rclone filter | `<state>/sync-filter.txt` |
| Generated restic excludes | `<state>/revision-excludes.txt` |
| **Revision repository password** | `<state>/revision-password.txt` |
| Last transfer log | `<state>/last-run.log` |
| Scheduled-run log | `<state>/autopush.log` |
| Files a pull overwrote | `<state>/local-history/<timestamp>-pull/` |

`<state>` is per platform, and never synced:

| OS | `<state>` |
|---|---|
| Windows | `%LOCALAPPDATA%\drave` |
| macOS | `~/Library/Application Support/drave` |
| Linux | `$XDG_STATE_HOME/drave`, or `~/.local/state/drave` |

On the remote, with the default settings:

| Path | What |
|---|---|
| `gdrive:drave/current/` | the live copy |
| `gdrive:drave/history/<timestamp>/from-machine/` | files a push overwrote |
| `gdrive:drave/revisions/` | the encrypted restic repository |

All three are configurable — `remote`, `history_base` and `revision_repo_path` in
`settings.json`. Point them at existing paths if you are migrating.

---

## 3. Authentication

### Cloud storage (rclone)

`rclone config` walks you through creating a remote. Choose the storage type,
complete the browser sign-in, and name it — then put that name in `settings.json`
as `remote`, e.g. `gdrive:drave/current`.

The OAuth token is stored in **rclone's** configuration, per machine. Signing in on
a new machine does not sign out the others.

Leaving `client_id` blank in `rclone config` uses rclone's shared Google client.
To use your own client instead, follow
[rclone.org/drive/#making-your-own-client-id](https://rclone.org/drive/#making-your-own-client-id).

### The revision repository password

One password is shared by every machine, stored per machine at
`<state>/revision-password.txt`, and **never synced**.

- **First machine:** `drave init` generates a random password and tells you where
  it is. **Back it up in a password manager.**
- **Later machines:** `drave init` detects the existing repository and prompts you
  to paste the password, verifying it against the repository before saving. You can
  instead copy `revision-password.txt` into the new machine's `<state>` directory
  by hand.

> Without this password the encrypted revisions cannot be decrypted. There is no
> recovery. A non-interactive run will refuse to invent a second password rather
> than leave you with an unopenable repository.

### The vault profile

If you use encrypted per-profile folders, set this machine's profile in
`settings.json`:

```json
{ "profile": "office_desktop" }
```

Leave it blank if you use neither vaults nor access manifests. The name is only a
**selector** — it says which keybundle to try; the password is what opens it, so
editing this line grants nothing.

---

## 4. Verify the installation

```bash
drave status
drave doctor
drave pull
```

`drave doctor` exits non-zero when something is broken, so it works from a
monitoring script as well as by hand. It checks the Python version, the root,
settings validity, the safety exclusions, the access manifest, the required Python
packages (PyYAML, cryptography), the remote's configuration and reachability, the
revision repository, the scheduler registration, and when the last transfer ran.

To list what actually reached the remote:

```bash
rclone lsd gdrive:drave
rclone lsf -R gdrive:drave/current | head
```

---

## 5. Daily commands

```bash
drave pull                    # when you sit down
drave push                    # when you finish
drave sync                    # pull then push, in the safe order
```

Commands act on your working directory and everything below it, keeping each
file's position in the remote layout. Add `-a` / `--all` to act on the whole root
regardless of where you are standing.

| Command | Does |
|---|---|
| `drave status` | connection, revisions, vault, schedule, last activity |
| `drave doctor` | health checks; non-zero exit if unhealthy |
| `drave where` | which root this shell acts on |
| `drave snapshot ["message"]` | record a revision |
| `drave log [-n N]` | list revisions |
| `drave restore <id> [--to DIR]` | roll back, or extract elsewhere |
| `drave check` | verify repository integrity |
| `drave prune` | drop old revisions (keeps 7 daily / 8 weekly / 12 monthly) |
| `drave unlock` / `drave lock` | open / re-seal this profile's vault folders |
| `drave vault ls \| audit \| verify` | inspect the vault |
| `drave access list \| show \| grant \| revoke` | per-machine transfer manifests |
| `drave admin ...` | vault administration (see the security model) |
| `drave schedule install \| remove \| status` | the unattended daily push |
| `drave gen-excludes --format restic` | write exclude rules from your `.gitignore`s |
| `drave disconnect [--wipe-data]` | remove this machine's access |
| `drave uninstall [--remove-tools] [--delete-data]` | remove Drave from this machine (section 8) |

`drave update`, `drave commit`, `drave revisions`, `drave forget-old` and
`drave logout` remain as aliases for `sync`, `snapshot`, `log`, `prune` and
`disconnect`.

Global options: `--root DIR`, `--no-color`, `-q`/`--quiet`, `--version`.

### The habit that keeps this simple

Pull when you sit down, push when you finish. Drave's conflict handling is
newer-file-wins with the older copy preserved in the history folder — it never
merges. Working on one machine at a time avoids needing to think about it.

---

## 6. A machine without a browser

Authorise on a machine that *has* a browser:

```bash
rclone authorize "drive"
```

Copy the JSON token it prints. On the headless machine, run `rclone config`, create
the remote, answer **no** to "Use auto config?", and paste the token.

If you use your own Google client, enter the **same** `client_id` and
`client_secret` on the headless machine, or the pasted token will not work.

Then confirm and register:

```bash
drave doctor
drave schedule install
```

---

## 7. Migrating from the script version

Drave used to be a git clone at `<root>/.drave` containing the tooling. It is now a
pip-installed package, and `.drave` is only a marker directory holding per-machine
settings.

Your **data on the remote is unaffected.** Nothing needs re-uploading.

1. Note your existing settings from `.drave/settings/settings.json`.
2. Remove the old scheduled job, so two schedules do not both run:
   - Windows: `schtasks /Delete /TN "Drave AutoPush" /F`
   - macOS: `launchctl unload ~/Library/LaunchAgents/com.personal.sync.autopush.plist`
   - Linux: `crontab -e` and delete the `auto_update.py` line
3. **Copy the revision password** from the old state directory to the new one —
   this is the only irreplaceable file:
   - `%LOCALAPPDATA%\personal-backup\restic-password.txt` -> `%LOCALAPPDATA%\drave\revision-password.txt`
   - `~/Library/Application Support/personal-backup/…` -> `…/drave/revision-password.txt`
   - `~/.local/state/personal-backup/…` -> `~/.local/state/drave/revision-password.txt`
4. `pip install git+https://github.com/Abhi867/drave`, then `drave init-root` in the same root.
5. Carry your old settings across, renaming `restic_repo_path` to
   `revision_repo_path`. Keep `remote` and `history_base` pointing at your existing
   remote paths, e.g. `gdrive:personal-sync/current`.
6. `drave doctor`, then `drave schedule install`.
7. Once satisfied, delete the old `.drave/files/` tooling. Keep `.drave/settings/`.

---

## 8. Uninstall

From inside the Drave folder:

```
drave uninstall
```

`drave --uninstall` works too. It asks for the **revision password** first: the
uninstall deletes this machine's copy of it, and it is the only key to your encrypted
history, so typing it proves you have it saved somewhere else. A machine without
revision history asks you to type `uninstall` instead. If a vault is unlocked, it is
locked first, which asks for the profile password; if it cannot be locked, nothing
is removed.

Then, on this machine only, it deletes the rclone remote (the Google login),
removes the nightly task, deletes the state folder and uninstalls the package.

| Option | Effect |
|---|---|
| `--remove-tools` | also uninstall rclone and restic |
| `--delete-data` | also delete the Drave folder and the files in it (asks first, unless `-y`) |
| `-y`, `--yes` | skip the confirmations; the revision password is still asked |

`--delete-data` skips the Drave folder while your shell is inside it. To delete
the folder too, run the uninstall from outside it:

```
cd \
drave --root D:\Drave uninstall --delete-data
```

Kept unless you ask: your files, everything on the remote, Python and Git. Finally,
revoke the token at <https://myaccount.google.com/permissions>.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `drave: command not found` | `PATH` change needs a new terminal, or the Scripts directory is not on `PATH` |
| `no Drave root found` | You are outside any root. `cd` into one, or pass `--root DIR` |
| `doctor` says Remote "unreachable" | The Google login expired or was revoked. Run `rclone config reconnect gdrive:` |
| `doctor` fails "Safety exclusions" | Re-run `drave init-root` in the root to append the missing rules |
| `revisions: password file missing` | Run `drave init`, or copy `revision-password.txt` from a working machine |
| Nothing transfers under a subdirectory | The cwd and the access manifest do not overlap; `drave access show` |
| Scheduled push never runs | `drave schedule status`; check `<state>/autopush.log` for a battery or network skip |
| A file keeps coming back after deleting it | It was deleted before this PC's first sync, so Drave never knew it was here. Run `drave skip add PATH` |
| A deleted file is still on my other PCs | By design: a deletion only stops it downloading to the PC where you deleted it. Delete it there too |
| `pull` stops with "tracked files … are missing" | Many files vanished at once. Reconnect the disk, or re-run with `--accept-deletions` if you deleted them on purpose |
