# Configuration reference

Per-machine settings live at `<root>/.drave/settings/settings.json` and are
**never synced**. Each machine keeps its own, so a laptop can push at a different
time or act as a different profile without touching your desktop.

```json
{
  "_comment": "keys starting with _ are ignored, since JSON has no comments",
  "remote": "gdrive:drave/current",
  "history_base": "gdrive:drave/history",
  "revision_repo_path": "drave/revisions",
  "push_time": "23:17",
  "battery_min": 20,
  "revisions": true,
  "profile": ""
}
```

## Keys

| Key | Type | Default | Meaning |
|---|---|---|---|
| `remote` | string | `gdrive:drave/current` | Where live files go, as `<rclone remote>:<path>`. |
| `history_base` | string | `gdrive:drave/history` | Where files overwritten by a push are moved instead of discarded. |
| `revision_repo_path` | string | `drave/revisions` | Path *within* the remote for the restic repository. |
| `push_time` | `"HH:MM"` | `23:17` | Local time, 24-hour, for the unattended push. |
| `battery_min` | int 0–100 | `20` | Skip the unattended push below this charge. Machines with no battery always pass. |
| `revisions` | bool | `true` | Whether the unattended push records a revision first. |
| `profile` | string | `""` | Which vault profile this machine claims to be. |

### `profile` is a selector, not a grant

Naming a profile grants nothing. It says which keybundle to *attempt*; that
profile's password is what actually opens anything. This is why it is safe to keep
in a plain-text, hand-editable file.

### Changing `push_time`

The time is stored in the OS scheduler, so editing the file alone does not move it:

```bash
drave schedule install          # re-registers; prints the time it registered
```

`drave schedule status` cannot confirm the time. It checks only that the task
exists, and shows the `push_time` from `settings.json`, not the time stored in the
OS scheduler.

### One scheduled root per user account

There is one schedule per user account: the Windows task `Drave AutoPush`, the
launchd job `io.drave.autopush`, or one crontab line. Running `drave schedule
install` in a second root **replaces** the first root's schedule. And `drave
schedule status` and `drave doctor` only check that the schedule exists, not which
root it pushes, so they say "registered" in every root on the machine.

To see which root the Windows task pushes, look for `DRAVE_ROOT=` in its command:

```powershell
schtasks /Query /TN "Drave AutoPush" /V /FO LIST | Select-String "Task To Run"
```

Push any other roots by hand with `drave push --all`.

### Save the file as UTF-8 *without* BOM

Some Windows tools put an invisible byte-order mark (BOM) at the start of a
UTF-8 file: Windows PowerShell 5.1's `Set-Content -Encoding utf8` and
`Out-File -Encoding utf8`, and Notepad's *UTF-8 with BOM* option. Drave cannot
read a file that starts with one. It then uses **every default**, including
`remote: gdrive:drave/current`, and `push` sends your files there without a
warning. `drave doctor` shows it as:

```text
WARN  Settings: ...settings.json could not be read (Unexpected UTF-8 BOM ...); using built-in defaults
```

Notepad on Windows 10 and 11 saves plain *UTF-8* by default, which is correct. If
you write the file from a script, use
`[IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding $false))`.
Run `drave doctor` after every edit; the *Settings* line must be **PASS**.

## Tolerance

Loading settings **never fails**. This file is hand-edited and the scheduled push
runs unattended, so refusing to start would turn a typo into weeks of missed
backups. Instead:

- Unparseable JSON, a file that starts with a UTF-8 BOM (see above), or a
  top-level value that is not an object → all defaults. All defaults includes
  the default `remote`, so check `drave doctor` before you push.
- An unknown key → ignored, with a warning.
- A key starting with `_` → treated as a comment, silently.
- `null` or `""` → that key falls back to its default, so deleting a line and
  emptying it mean the same thing.
- A wrong type → default, with a warning. Quoted numbers (`"20"`) are coerced;
  `"no"`, `"off"` and `"false"` are read as `false`, which naive truthiness would
  get backwards.
- An out-of-range `battery_min`, a malformed `push_time`, or a `remote` with no
  colon → warned about. An unusable `push_time` falls back to the default when
  registering the schedule.

Every warning is shown by `drave status` and `drave doctor`. If something is not
behaving as configured, `drave doctor` is the first thing to run.

## The skip list

`<root>/.drave/settings/skip.txt` lists what this machine will not download. Like
`settings.json` it is per machine and never synced. Drave appends to it when you
delete something locally; you can also edit it by hand or use `drave skip`.

```text
# Paths this PC will not download from the remote.
Work/Old/
Reference/manual.pdf
```

- One path per line, relative to the root. A leading `/` and a trailing `/` are
  both optional, and `\` works as a separator.
- Each line excludes that path as a file and as a folder, matched literally (no
  wildcards).
- Lines starting with `#` are comments. Invalid lines (`..`, drive letters,
  `.drave`, `.vault`, `.git`) are ignored.
- Delete a line and the next pull downloads that path again.

`.drave/known-files.txt` (in `.drave`, not `.drave/settings`) is machine-written:
the files present after the last successful transfer, used to spot deletions. If
you delete it, the next run starts tracking afresh, but files you deleted since
the last transfer are not noticed: the next pull downloads them again.

## Environment variables

| Variable | Effect |
|---|---|
| `DRAVE_ROOT` | Act on this root instead of walking up from the working directory. The scheduler always sets it, since a scheduled task has no meaningful cwd. |
| `DRAVE_STATE_DIR` | Relocate logs, generated filters and the revision password. Used by the test suite so tests cannot touch a real profile. |
| `DRAVE_VAULT_ROOT` | Relocate the encrypted vaults, e.g. onto a portable disk. |
| `NO_COLOR` | Disable coloured output ([no-color.org](https://no-color.org)). `--no-color` does the same. |

`--root DIR` on the command line beats `DRAVE_ROOT`. It does not change the
others.

## Required `.gitignore` rules

The root `.gitignore` must exclude the paths that would defeat the design if they
travelled. `drave doctor` reports a **FAIL** if any is missing:

```gitignore
.drave/
.vault/unlocked/
.vault/.session.json
.vault/admin.key
.vault/admin.keystore
```

Drave also excludes these paths on its own, in a position no other rule can
override, so a `!*.key` or `!*.pdf` elsewhere cannot upload them. The rules are
still required in the file so that git, and anyone reading it, sees them too.

Everything else in your `.gitignore` files is used as the exclude list for both the
live sync and the revision history — you never maintain a second list. Negation and
nesting behave as in git: the last matching rule wins, and a nested `.gitignore`
overrides its parents.
