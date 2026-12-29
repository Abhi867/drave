# Installing Drave

A complete, step-by-step installation for **Windows, macOS and Linux**. Every
command is shown exactly as you type it, every question rclone asks has its
answer, and every error seen during real installs is in the
[troubleshooting table](#troubleshooting) at the end.

Where a step differs by operating system, it has a section for each. Follow only
yours.

**Time needed:** about 20 minutes. **Administrator rights:** not needed on
Windows or macOS; Linux needs `sudo` only to install packages.

---

## Contents

1. [Before you start: rules for the terminal](#before-you-start-rules-for-the-terminal)
2. [What you will install](#what-you-will-install)
3. [Two ways to install](#two-ways-to-install)
4. [Step 1: Install Python and the tools](#step-1-install-python-and-the-tools)
5. [Step 2: Install Drave](#step-2-install-drave)
6. [Step 3: Create the folder to sync](#step-3-create-the-folder-to-sync)
7. [Step 4: Connect Google Drive](#step-4-connect-google-drive)
8. [Step 5: Edit the settings](#step-5-edit-the-settings)
9. [Step 6: Check the setup](#step-6-check-the-setup)
10. [Step 7: Download your files](#step-7-download-your-files)
11. [Step 8: Turn on revision history](#step-8-turn-on-revision-history)
12. [Step 9: Schedule the nightly backup](#step-9-schedule-the-nightly-backup)
13. [Daily use](#daily-use)
14. [Commands you do not need](#commands-you-do-not-need)
15. [Troubleshooting](#troubleshooting)

---

## Before you start: rules for the terminal

Most installation problems come from how commands are copied, not from Drave.

> [!CAUTION]
> **1. Never copy the prompt.** The prompt is the part before the cursor, such as
> `D:\Drave>` on Windows or `you@laptop:~$` on macOS and Linux. Copy only what
> comes after it.
>
> On Windows, `>` means *"write the output into this file"*. Pasting
> `D:\work>"C:\...\python.exe" -c ...` **overwrites `python.exe` with an empty
> file** and Python stops working. If this has happened, see
> [Python stopped working](#python-stopped-working-windows).

**2. Do not paste comments.** Some documentation shows commands like
`rclone config   # create a remote`. On Windows the `#` part is passed to the
program as extra words and causes an error. Every command in this guide is safe
to copy as it is.

**3. Do not type file contents into the terminal.** Lines such as
`"revisions": true` belong *inside* a file you open in an editor (Step 5).

**4. Open a new terminal after installing something.** A newly installed program
is only found by terminal windows opened *after* it was installed.

**Which terminal:**

| OS | Terminal | How to open it |
|---|---|---|
| Windows | Command Prompt | Start menu, type `cmd`, press Enter |
| macOS | Terminal | Spotlight (Cmd+Space), type `Terminal`, press Enter |
| Linux | Terminal | Usually Ctrl+Alt+T |

---

## What you will install

| Program | What it does for Drave | Required? |
|---|---|---|
| **Python 3.12 or newer** | Runs Drave | Yes |
| **Git** | Downloads Drave from GitHub | Yes |
| **rclone** | Copies files to and from Google Drive | Yes |
| **restic** | Keeps encrypted revision history | Yes, for history |
| **Drave** | Ties them together | Yes |

> **rclone and restic are part of Drave.** The installer script (Option A below)
> installs them for you when it can (with winget, Homebrew, or apt/dnf/pacman).
> If it cannot, it says so and shows the install command. The manual route
> (Option B) lists them as their own step.

You also need the **Google account** whose Drive stores your files.

> **Python 3.12 is the minimum.** Older versions (3.11, 3.10, 3.9 …) are refused:
> `pip` will not install Drave on them, and running it from source prints a
> message telling you which version to install. Python 3.12, 3.13 and 3.14 are
> all tested.

---

## Two ways to install

| | **A. Installer script (recommended)** | **B. Step by step** |
|---|---|---|
| Best for | Getting it done quickly | Understanding each part, or when the script stops |
| What it does | Finds Python 3.12+ and **asks before installing it** if missing; **installs rclone and restic automatically**; installs Drave; creates the folder | You run each command yourself |
| Then | Continue at [Step 4](#step-4-connect-google-drive) | Start at [Step 1](#step-1-install-python-and-the-tools) |

### Option A: the installer script

First download Drave with Git. No GitHub account is needed. (If Git itself is
missing, install it as in [Step 1](#step-1-install-python-and-the-tools) first.)

**Windows** (Command Prompt):

```bat
git clone https://github.com/Abhi867/drave %USERPROFILE%\drave-src
```

```bat
powershell -ExecutionPolicy Bypass -File %USERPROFILE%\drave-src\install\install.ps1 D:\Drave
```

**macOS and Linux:**

```bash
git clone https://github.com/Abhi867/drave ~/drave-src
```

```bash
bash ~/drave-src/install/install.sh ~/Drave
```

Replace `D:\Drave` or `~/Drave` with the folder you want synced.

**rclone and restic are installed automatically** if they are missing; you see
`Setting up rclone and restic` followed by `rclone: ready` and `restic: ready`.

**Python is the one thing the script asks about**, because it is a
general-purpose program you may want to install your own way:

```text
warning: found only older Python: C:\...\python.exe (3.11.9)
Drave needs Python 3.12 or newer.
Install Python 3.12 now with winget? [Y/n]
```

Press **Enter** to install it, or type `n` to stop and install it yourself.
Add `-Yes` (Windows) or `--yes` (macOS) to install Python without the question.
On Linux the script does not install Python; it only shows the command.

| OS | How the script installs what is missing |
|---|---|
| Windows | `winget`, no administrator rights needed. Also fixes winget's `restic` name problem |
| macOS | Homebrew (`brew`). Without Homebrew it shows where to get it |
| Linux | `apt`, `dnf` or `pacman` for rclone and restic, which asks for your `sudo` password. For Python it **shows** the command for your distribution rather than running it, because the package name differs between releases |

**When it finishes:**

- **Windows:** open a new terminal.
- **macOS and Linux:** if the script printed `... is not on your PATH`, add the
  `export PATH=...` line it showed to your shell profile (`~/.zshrc` on macOS,
  `~/.bashrc` on Linux), then open a new terminal.

Then continue at [Step 4](#step-4-connect-google-drive).

---

## Step 1: Install Python and the tools

> Using the installer script (Option A)? Skip this step: it installs rclone and
> restic itself and helps with Python.

### Windows

Run these one at a time in Command Prompt. If one says *already installed*, that
is fine.

```bat
winget install --id Python.Python.3.12 -e
```

```bat
winget install --id Git.Git -e
```

```bat
winget install --id Rclone.Rclone -e
```

```bat
winget install --id restic.restic -e
```

**Close the window and open a new Command Prompt**, then check:

```bat
python --version
```

```bat
git --version
```

```bat
rclone version
```

```bat
restic version
```

`python --version` must show **3.12 or higher**. If several Pythons are installed,
this lists them all:

```bat
py -0p
```

<details>
<summary><b>If <code>python</code> opens the Microsoft Store</b></summary>

Windows has a fake `python` that opens the Store. Turn it off: **Settings → Apps
→ Advanced app settings → App execution aliases**, and switch off both
*python.exe* and *python3.exe*. Open a new Command Prompt and try again.

</details>

<details>
<summary><b>If <code>python --version</code> shows an older version (3.11 or below)</b></summary>

Another Python comes first on `PATH` (tools such as ESP-IDF or Anaconda bring
their own). Use the Python launcher to pick 3.12 explicitly in Step 2:
`py -3.12 -m pip install ...` instead of `pip install ...`.

</details>

<details>
<summary><b>If <code>restic</code> is "not recognized"</b></summary>

winget installs restic under a long name such as
`restic_0.18.0_windows_amd64.exe`, so `restic` is not found. (The installer
script in Option A fixes this for you.) Find it:

```bat
dir /s /b "%LOCALAPPDATA%\Microsoft\WinGet\Packages\restic*.exe"
```

Copy the full path it prints, then create a short name for it (replace the second
path with yours):

```bat
mklink /H "%LOCALAPPDATA%\Microsoft\WinGet\Links\restic.exe" "C:\Users\you\AppData\Local\Microsoft\WinGet\Packages\restic.restic_...\restic_0.18.0_windows_amd64.exe"
```

Open a new Command Prompt and run `restic version` again.

</details>

### macOS

Install [Homebrew](https://brew.sh) if you do not have it, then:

```bash
brew install python@3.12 pipx git rclone restic
```

```bash
pipx ensurepath
```

Open a new Terminal, then check:

```bash
python3.12 --version
```

```bash
rclone version
```

```bash
restic version
```

### Linux

Pick your distribution. These install Python, pipx (the recommended way to install
command-line Python tools), Git, rclone and restic.

**Ubuntu 24.04 or newer, Debian 13 or newer:**

```bash
sudo apt update
```

```bash
sudo apt install python3 python3-venv pipx git rclone restic
```

**Ubuntu 22.04 and other releases whose Python is older than 3.12:**

```bash
sudo add-apt-repository ppa:deadsnakes/ppa
```

```bash
sudo apt install python3.12 python3.12-venv pipx git rclone restic
```

**Fedora:**

```bash
sudo dnf install python3 pipx git rclone restic
```

**Arch:**

```bash
sudo pacman -S python python-pipx git rclone restic
```

Then add pipx's folder to your `PATH` and open a new terminal:

```bash
pipx ensurepath
```

Check:

```bash
python3 --version
```

```bash
rclone version
```

```bash
restic version
```

`python3 --version` must show **3.12 or higher**; if it does not, check
`python3.12 --version` (the deadsnakes route installs it under that name).

> Distribution packages of rclone can be a year or more old. If `rclone config`
> later shows different questions from Step 4, install the current release with
> the official script from [rclone.org/install](https://rclone.org/install/).

---

## Step 2: Install Drave

Drave is installed straight from GitHub. It is **not** on PyPI, so
`pip install drave-sync` does not work. No GitHub account or sign-in is needed.

### Windows

```bat
pip install git+https://github.com/Abhi867/drave
```

If `python --version` showed an older Python than 3.12, use this instead:

```bat
py -3.12 -m pip install git+https://github.com/Abhi867/drave
```

### macOS

```bash
pipx install --python python3.12 git+https://github.com/Abhi867/drave
```

(Homebrew's Python refuses a plain `pip install`; pipx is the supported way.)

### Linux

```bash
pipx install git+https://github.com/Abhi867/drave
```

If your default `python3` is older than 3.12 (deadsnakes route):

```bash
pipx install --python python3.12 git+https://github.com/Abhi867/drave
```

### Check it (all systems)

```bash
drave --version
```

It prints `drave 0.1.0`.

> The *package* is called `drave-sync` and the *command* is called `drave`. On
> Windows, `pip show drave-sync` shows package details; `pip show drave` finds
> nothing.

**Updating Drave later:**

| OS | Command |
|---|---|
| Windows | `pip install --upgrade --force-reinstall git+https://github.com/Abhi867/drave` |
| macOS, Linux (installed with pipx, Step 2) | `pipx reinstall drave-sync` |
| macOS, Linux (installed with the installer script) | `git -C ~/drave-src pull`, then `bash ~/drave-src/install/install.sh ~/Drave` (use the same folder as before) |

---

## Step 3: Create the folder to sync

Pick a folder that will hold your synced files. **Use a new, empty folder.**
Everything inside it is uploaded to your Google Drive, except what its
`.gitignore` excludes. `drave init-root` starts that file with common build and
temporary folders, such as `build/`, `dist/`, `out/`, `node_modules/` and
`*.log`. Edit it if you need those uploaded.

**Windows:**

```bat
mkdir D:\Drave
```

```bat
cd /d D:\Drave
```

```bat
drave init-root
```

**macOS and Linux:**

```bash
mkdir -p ~/Drave
```

```bash
cd ~/Drave
```

```bash
drave init-root
```

Expected output (Windows shown; paths differ on other systems):

```text
Drave root created at D:\Drave
    settings: D:\Drave\.drave\settings\settings.json
    safety exclusions added to .gitignore: 5

==> Next steps
    1. rclone config           -- connect your cloud storage (once per PC)
    2. notepad "D:\Drave\.drave\settings\settings.json"
    ...
```

This creates two things:

| Created | Purpose |
|---|---|
| `.drave/settings/settings.json` | This PC's settings. Never uploaded. |
| `.gitignore` | Rules that keep private files (keys, settings) and common build and temporary folders from being uploaded. |

> **Run every later `drave` command from inside this folder** (or a folder below
> it). Drave finds its settings by looking upward from where you are, like Git.

---

## Step 4: Connect Google Drive

This step is the same on every system.

### 4a. Check whether a connection already exists

```bash
rclone listremotes
```

- If it prints **`gdrive:`**, the connection already exists on this PC.
  **Skip to [4c](#4c-test-the-connection).** Do not create another one.
- If it prints nothing, continue with 4b.

### 4b. Create the connection

```bash
rclone config
```

rclone asks a series of questions. Answer them exactly like this. When the answer
says *Enter*, just press the Enter key without typing anything.

| rclone asks | You type | Why |
|---|---|---|
| `n/s/q>` (or `e/n/d/r/c/s/q>` if other remotes exist) | `n` | New remote |
| `name>` | `gdrive` | Drave's settings use this name |
| `Storage>` | `drive` | Google Drive. The number changes between rclone versions, so type the word |
| `client_id>` | *Enter* | Uses rclone's shared Google key |
| `client_secret>` | *Enter* | Same |
| `scope>` | `1` | **Full access.** `2` is read-only and uploads will fail |
| `service_account_file>` | *Enter* | Not used |
| `Edit advanced config?` | `n` | **Always `n`.** None of the advanced options are needed |
| `Use web browser to automatically authenticate?` | `y` | A browser opens: sign in to the Google account that owns the Drive and click *Allow*. On a Linux machine without a desktop, answer `n` and see [running.md §6](running.md#6-a-machine-without-a-browser) |
| `Configure this as a Shared Drive (Team Drive)?` | `n` | |
| `Keep this "gdrive" remote?` | `y` | |
| `e/n/d/r/c/s/q>` | `q` | Quit |

> [!IMPORTANT]
> **Answer `n` to "Edit advanced config?".** Saying `y` leads through about 40
> questions, and one of them, `env_auth`, makes rclone **skip the Google sign-in**
> if set to `2`/`true`. The result looks finished but cannot reach your Drive.

**About `client_id` and `client_secret`:** leaving them empty uses rclone's
shared Google key. It works, but rclone says it is being phased out. To make your
own, follow [rclone's guide](https://rclone.org/drive/#making-your-own-client-id).

### 4c. Test the connection

```bash
rclone lsd gdrive:
```

This lists the top-level folders of your Google Drive. If another PC already uses
Drave you will see a `drave` folder, and this shows what is in it:

```bash
rclone lsd gdrive:drave
```

### 4d. Remove a connection you made by mistake

If you created an extra or wrong remote (for example `drave_test1`):

```bash
rclone config delete drave_test1
```

---

## Step 5: Edit the settings

Open the settings file in a plain-text editor. Use the path `drave init-root`
printed.

**Windows:**

```bat
notepad D:\Drave\.drave\settings\settings.json
```

**macOS and Linux:**

```bash
nano ~/Drave/.drave/settings/settings.json
```

In nano, save with **Ctrl+O** then **Enter**, and exit with **Ctrl+X**.

> **macOS:** do not use TextEdit. It replaces straight quotes `"` with curly
> quotes `“ ”`, which breaks the file.

> **Windows:** in Notepad, keep the encoding (bottom right) as **UTF-8**, not
> *UTF-8 with BOM*. Do not write this file with PowerShell's `Set-Content` or
> `Out-File`, which add a BOM in Windows PowerShell. A BOM makes Drave ignore the
> whole file and push to the default remote. After saving, `drave doctor` must
> show **PASS** on the *Settings* line ([details](configuration.md#save-the-file-as-utf-8-without-bom)).

The file looks like this:

```json
{
  "battery_min": 20,
  "history_base": "gdrive:drave/history",
  "profile": "",
  "push_time": "23:17",
  "remote": "gdrive:drave/current",
  "revision_repo_path": "drave/revisions",
  "revisions": true
}
```

What each line means:

| Setting | Meaning | Change it? |
|---|---|---|
| `remote` | Where your files go: `<remote name>:<folder>`. The part before `:` must match `rclone listremotes` | Only if your remote is not called `gdrive`, or another PC uses a different folder |
| `history_base` | Where replaced files are kept on the Drive | Keep the same on every PC |
| `revision_repo_path` | Folder for the encrypted history on the Drive | Keep the same on every PC |
| `push_time` | When the nightly backup runs, 24-hour clock, e.g. `"23:17"` | Yes, pick a time this PC is usually on. Use a different minute on each PC |
| `battery_min` | Skip the nightly backup below this battery % | Optional |
| `revisions` | `true` to keep revision history, `false` to skip it | See Step 8 |
| `profile` | This PC's name for encrypted folders | Leave `""` unless you use encrypted folders |

Rules for editing:

- Keep the quotes, commas and braces exactly as they are; change only the values.
- `true` and `false` have **no quotes**; times and names **do**.

If the file cannot be read (for example a missing comma, or a BOM), Drave does
not crash, but it **ignores the whole file** and uses the built-in defaults,
including the default remote. `drave doctor` then shows a WARN on the
*Settings* line, with the line and column of the problem. **Do not push** until
`drave doctor` shows PASS on the *Settings* line.

---

## Step 6: Check the setup

```bash
drave doctor
```

A healthy result at this stage:

```text
Drave doctor
  PASS  Python: 3.12.10 (C:\...\python.exe)
  PASS  Drave root: D:\Drave
  PASS  Settings: D:\Drave\.drave\settings\settings.json
  PASS  Safety exclusions: local-only paths are excluded
  PASS  Access manifest: no profile set; everything syncs
  PASS  Python package: yaml: installed
  PASS  Python package: cryptography: installed
  PASS  Remote: connected
  FAIL  Revisions: password file missing ... run 'drave init' ...
  WARN  Scheduler: not registered
  WARN  Last sync activity: no transfer log yet
```

| Line | Meaning now | Fixed by |
|---|---|---|
| `FAIL Revisions` | History is not set up yet | Step 8 |
| `WARN Scheduler` | The nightly backup is not registered yet | Step 9 |
| `WARN Last sync activity` | Nothing has been transferred yet | Step 7 |

Anything **else** that says FAIL must be fixed before you continue; see
[Troubleshooting](#troubleshooting).

---

## Step 7: Download your files

```bash
drave pull --all
```

This downloads everything already on the Drive into your Drave folder. On a
brand-new setup it finishes quickly with nothing to download.

**Do this before using encrypted folders.** It brings down the `.vault` folder.

From now on, whatever you delete inside the Drave folder stops being downloaded
to this PC (the Drive and your other PCs keep it). `drave skip list` shows those
paths.

---

## Step 8: Turn on revision history

Revision history is an encrypted copy of your files, taken each night (and
whenever you run `drave snapshot`), so you can roll back.
It needs one password, **shared by all your PCs**.

```bash
drave init
```

What happens depends on whether any PC has done this before:

| Situation | What `drave init` does | What you do |
|---|---|---|
| **No PC has run it yet** | Creates the history on the Drive and generates a random password | Save the password at once (below). Copy it to your other PCs later |
| **Another PC already ran it** | Finds the existing history and asks for the password | Paste the password from your first PC |

The password is stored on this PC only, and never uploaded:

| OS | Show the password |
|---|---|
| Windows | `type "%LOCALAPPDATA%\drave\revision-password.txt"` |
| macOS | `cat ~/Library/Application\ Support/drave/revision-password.txt` |
| Linux | `cat ~/.local/state/drave/revision-password.txt` |

> [!WARNING]
> **Put this password in a password manager.** Without it the history can never
> be opened. There is no recovery.

**Not wanted on this PC?** (For example, someone else's PC that should not see
your history.) Set `"revisions": false` in the settings (Step 5) and skip
`drave init`. `drave doctor` then shows *Revisions: disabled in settings* as a
PASS.

Check again; `Revisions` should now say **PASS**:

```bash
drave doctor
```

---

## Step 9: Schedule the nightly backup

```bash
drave schedule install
```

Every night at `push_time` this PC uploads its changes, after checking the battery
and the network. Each system uses its own scheduler:

| OS | Where the schedule lives | Expected output |
|---|---|---|
| Windows | Task Scheduler, task **Drave AutoPush** | `scheduled task 'Drave AutoPush' registered daily at 23:17` |
| macOS | launchd, `~/Library/LaunchAgents/io.drave.autopush.plist` | A line saying it is registered daily at your time |
| Linux | Your user's crontab (`crontab -l` shows it) | A line saying it is registered daily at your time |

If you change `push_time` later, run `drave schedule install` again to move it.
`drave schedule status` shows whether it is registered.

Only **one** Drave folder per user account can have the nightly push. Running
`drave schedule install` inside a second Drave folder moves the schedule to that
folder. See [configuration.md](configuration.md#one-scheduled-root-per-user-account).

Final check. Everything should be PASS except possibly *Last sync activity*:

```bash
drave doctor
```

```bash
drave status
```

**Installation complete.**

---

## Daily use

Always from inside your Drave folder:

| When | Command | What it does |
|---|---|---|
| You sit down | `drave pull` | Download newer files from the Drive |
| You finish | `drave push` | Upload your changes |
| Either | `drave sync` | Pull, then push, in the safe order |
| Something seems wrong | `drave doctor` | Health check with clear PASS/FAIL |
| Where do things stand? | `drave status` | Connection, history, schedule, last sync |
| Save a named version | `drave snapshot "before big change"` | Records a revision now |
| See past versions | `drave log` | Lists revisions with their IDs |
| Bring a version back | `drave restore <ID> --to <folder>` | Puts that version in a separate folder to look at |
| Deleted files list | `drave skip list` | What this PC no longer downloads |
| Get a deleted file back | `drave skip remove Work/Old` | Downloads it again on the next pull |

`pull`, `push` and `sync` act on the folder you are in and everything below it.
Add `--all` to act on the whole Drave folder from anywhere inside it.

**Nothing is ever deleted** by these commands, on either side. When two PCs change
the same file, the newer one wins and the older one is kept in the history folder.

---

## Commands you do not need

These came up during installations but are **not needed** for a normal setup.

| Command | Why you can skip it |
|---|---|
| `gh auth login`, `gh auth setup-git` | The GitHub CLI is not used, and installing from GitHub needs no sign-in (Step 2) |
| `install.ps1` / `install.sh` after a manual install | Only exist inside a downloaded copy of the source. Steps 1–9 do everything they do |
| `pip install drave-sync` | Drave is not on PyPI; use Step 2 |
| `pip show drave` | Wrong name; it is `pip show drave-sync` |
| `rclone config` → *Edit advanced config* | Never needed; it can break the connection (Step 4b) |
| `drave autopush` | This is what the nightly schedule runs. Use `drave push` by hand |
| `drave gen-excludes` | Drave builds its exclude rules from `.gitignore` automatically on every run |
| `drave check`, `drave prune` | Maintenance for the history, every few months at most |
| `drave admin …`, `drave vault …`, `drave access …`, `drave unlock`, `drave lock` | Only for **encrypted per-PC folders**. Ignore them unless you set those up; see [setup-new-pc.md, Part 2](setup-new-pc.md#part-2-making-this-pc-the-admin) |
| `drave uninstall` | Only when removing Drave from a PC |
| `drave <command> --help` | Useful for reading, never required. Each shows a one-line description |

---

## Troubleshooting

Find the message you see in the left column.

### Installing

| You see | Cause | Fix |
|---|---|---|
| `ERROR: No matching distribution found for drave-sync` | Drave is not on PyPI | Use the command from Step 2 |
| `ERROR: Package 'drave-sync' requires a different Python: 3.11.9 not in '>=3.12'` | pip ran under an older Python | Install Python 3.12+ (Step 1). Windows: `py -3.12 -m pip install ...`; macOS/Linux: `pipx install --python python3.12 ...` |
| `drave needs Python 3.12 or newer; this is 3.11...` | Drave was started by an older Python | Same as above |
| `remote: Invalid username or token. Password authentication is not supported` | Git sent an old saved GitHub login, which GitHub refused | Remove the old login. On Windows: Start → *Credential Manager* → *Windows Credentials* → remove `git:https://github.com`, then retry |
| `error: externally-managed-environment` | macOS (Homebrew) or Linux Python blocks plain `pip install` | Use `pipx install` as in Step 2 |
| `'gh' is not recognized` / `gh: command not found` | GitHub CLI is not installed, and is not needed | Ignore it |
| `The argument 'install\install.ps1' to the -File parameter does not exist` | The installer is only in a cloned copy of the source | Not needed after a manual install; or clone first (Option A) |
| `drave: command not found` / `'drave' is not recognized` | The install folder is not on `PATH` yet | Open a new terminal. macOS/Linux after Step 2 (pipx): run `pipx ensurepath` and open a new terminal. After the installer script: add the `export PATH=...` line it printed to your shell profile and open a new terminal |

### Using the terminal

| You see | Cause | Fix |
|---|---|---|
| `Command config needs 0 arguments maximum: you provided 5 ... ["#" "create" ...]` | A `# comment` was pasted after the command | Type only `rclone config` |
| `'$EDITOR' is not recognized` | `$EDITOR` is macOS/Linux syntax | Windows: `notepad <path>`; see Step 5 |
| `'"revisions":' is not recognized` | A settings line was typed into the terminal | Put it in the file with an editor (Step 5) |
| `WARN  Settings: ... could not be read (Unexpected UTF-8 BOM ...)` | The file was saved as *UTF-8 with BOM*, so Drave is using the default settings | **Do not push.** Re-save it in Notepad as *UTF-8* (Step 5), then run `drave doctor` again |
| `no Drave root found here or in any parent directory` | You are outside the Drave folder | `cd` into it (Step 3) |

### Python stopped working (Windows)

| You see | Cause |
|---|---|
| `Access is denied` when running `python` | `python.exe` was overwritten |
| `%1 is not a valid Win32 application` | Same |
| `Fatal error in launcher: Unable to create process using ... python.exe` | Same: `drave.exe` starts Python, which is damaged |

**Check:**

```bat
dir "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
```

If the size is **0 bytes**, the file was overwritten, almost always by pasting a
line that included the prompt (`D:\...>`), as described in
[rule 1](#before-you-start-rules-for-the-terminal).

**Fix: repair Python, then reinstall Drave.**

```bat
winget install --id Python.Python.3.12 -e --force
```

If that does not restore it, open **Settings → Apps → Installed apps → Python
3.12 → Modify → Repair**. Then open a new Command Prompt:

```bat
python --version
```

```bat
pip install --force-reinstall git+https://github.com/Abhi867/drave
```

```bat
drave doctor
```

Your Drave folder, settings and Drive files are not affected; only the program
files needed repairing.

### Connecting and syncing

| You see | Cause | Fix |
|---|---|---|
| `FAIL Revisions: password file missing` | History not set up on this PC | Step 8, or set `"revisions": false` |
| `Revisions: restic is not installed` | restic missing or not on `PATH` | Step 1 (Windows: see "If restic is not recognized") |
| `connection: the connection check timed out` | Slow or no network at that moment | Check the internet, run `rclone lsd gdrive:`, then `drave status` again |
| `rclone remote 'gdrive' is not configured` | No remote with that name on this PC | Step 4, or set `remote` to the name `rclone listremotes` shows |
| `cannot reach remote 'gdrive'` | The Google login expired or was revoked | `rclone config reconnect gdrive:` |
| Works for a week, then the nightly push fails | Your own Google client is still in *Testing* | Publish it in the Google Cloud console; see [rclone: making your own client ID](https://rclone.org/drive/#making-your-own-client-id) |
| `pull` stops: `... tracked files in this scope are missing from this machine` | Many files disappeared at once | Reconnect the disk or folder. If you deleted them on purpose: `drave pull --accept-deletions` |
| A file I deleted keeps coming back | It was deleted before this PC's first sync | `drave skip add path/to/it` |
| `WARN Last sync activity: no transfer log yet` | Nothing transferred yet | Normal before the first `drave pull` |
| Nightly backup never runs (Linux) | The computer was asleep or off at `push_time`, or cron is not running | `drave schedule status`; pick a `push_time` when the machine is awake |
| Nightly backup never runs (macOS) | The Mac was switched off at `push_time` (if it was only asleep, it runs when the Mac wakes) | `drave schedule status`; pick a `push_time` when the Mac is usually on |

---

## Related guides

| Guide | Read it for |
|---|---|
| [setup-new-pc.md](setup-new-pc.md) | Encrypted folders, the admin PC, setting up someone else's PC, removing a PC |
| [running.md](running.md) | Your own Google OAuth client, where files live, a machine without a browser |
| [configuration.md](configuration.md) | Every setting in detail, and the skip list file |
