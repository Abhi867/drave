# Setting up Drave on another PC

A step-by-step guide for installing Drave on a Windows PC that is not your main one, including a PC that belongs to someone else. Part 1 sets the PC up to sync. Part 2 is only for the PC that will act as the **admin**. Part 3 covers what changes when the PC belongs to another person, and Part 4 covers removing it later.

Commands are for **PowerShell**. Run them as the person who will use the PC, in their normal Windows account. **No administrator rights are needed**: Python packages install per user, `PATH` is changed for that user only, and the nightly task is registered for that user.

---

## Before you go: checklist

Bring these with you, or have them ready to paste:

| Item | Where you get it | Needed for |
| --- | --- | --- |
| A copy of the Drave code | this repository (see step 2) | installing |
| The Google account password (or the other person signs in) | you | connecting Google Drive |
| The **revision password** | your password manager, or `%LOCALAPPDATA%\drave\revision-password.txt` on a working PC | revision history (optional, see Part 3) |
| The **admin password** | your password manager | Part 2 only |
| `admin.key` and `admin.keystore` | `<root>\.vault\` on the current admin PC, on a USB stick | Part 2, only if you are *moving* the admin role |
| A profile name for this PC, e.g. `pc2` | you decide | encrypted folders and access lists |

> [!NOTE]
> Drave is not published on PyPI yet, so pip install drave-sync will not work. Install from the GitHub repository, github.com/Abhi867/drave, as shown in step 2.

---

## Part 1: Install and connect (every PC)

> For the plain installation with every rclone answer and a troubleshooting table, follow [installation.md](installation.md). The steps below add what matters when the PC is not your own.

### 1. Install the prerequisites

```powershell
winget install Python.Python.3.12
winget install Rclone.Rclone
winget install restic.restic
```

Close PowerShell and open a new window, so the new programs are on `PATH`. Then check:

```powershell
python --version
rclone version
restic version
```

**If** `python` **opens the Microsoft Store:** turn off the alias under *Settings → Apps → Advanced app settings → App execution aliases*, then open a new window.

**If** `restic` **is not found** (a known winget problem: it installs the program as `restic_<version>_windows_amd64.exe`), create a `restic.exe` link next to the other winget links:

```powershell
$exe = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Recurse -Filter "restic*.exe" | Select-Object -First 1
New-Item -ItemType HardLink -Path "$env:LOCALAPPDATA\Microsoft\WinGet\Links\restic.exe" -Target $exe.FullName
```

Open a new window and run `restic version` again.

### 2. Get the Drave code onto the PC

Either:

```powershell
git clone https://github.com/Abhi867/drave C:\Tools\drave
```

or copy the repository folder from a USB stick to `C:\Tools\drave`.

### 3. Run the installer

Choose the folder that will be synced. **Use a new, empty folder**, not the person's Documents or Desktop: everything in it will be uploaded to your Drive.

```powershell
New-Item -ItemType Directory -Force D:\Drave
powershell -ExecutionPolicy Bypass -File C:\Tools\drave\install\install.ps1 D:\Drave
```

The installer:

- checks Python, rclone and restic;
- installs the `drave` command for this Windows user;
- adds it to the user `PATH`;
- runs `drave init-root D:\Drave`, which creates `D:\Drave\.drave\settings\settings.json` and the required safety rules in `D:\Drave\.gitignore`.

It stops with a warning that no rclone remote is configured yet. That is expected. **Open a new PowerShell window** so `drave` is on `PATH`.

### 4. Connect Google Drive

```powershell
rclone config
```

Answer the prompts:

| Prompt | Answer |
| --- | --- |
| `n/s/q>` (or `e/n/d/r/c/s/q>` if a remote already exists) | `n` (new remote) |
| `name>` | `gdrive` (must match what goes in `settings.json`) |
| `Storage>` | `drive` |
| `client_id>` | leave blank (press *Enter*) |
| `client_secret>` | leave blank (press *Enter*) |
| `scope>` | `1` (full access), but see Part 3 if the PC is someone else's |
| `service_account_file>` | leave blank |
| `Edit advanced config?` | `n` |
| `Use web browser to automatically authenticate?` | `y`, then sign in to the Google account that owns the Drive |
| `Configure this as a Shared Drive?` | `n` |
| `Keep this "gdrive" remote?` | `y`, then `q` to quit |

Leaving `client_id` blank uses rclone's shared client. To use your own Google client instead, follow [rclone.org/drive/#making-your-own-client-id](https://rclone.org/drive/#making-your-own-client-id).

Check it works:

```powershell
rclone lsd gdrive:drave
```

You should see `current`, `history` and `revisions` if your other PCs already push there.

### 5. Edit the settings

Open `D:\Drave\.drave\settings\settings.json`:

```json
{
  "remote": "gdrive:drave/current",
  "history_base": "gdrive:drave/history",
  "revision_repo_path": "drave/revisions",
  "push_time": "23:17",
  "battery_min": 20,
  "revisions": true,
  "profile": "pc2"
}
```

- `remote`, `history_base` and `revision_repo_path` must be **the same as on your other PCs**.
- `push_time`: pick a different minute from your other PCs so they don't all push at once.
- `profile`: this PC's name in the vault and access lists. Leave it `""` if you use neither.
- `revisions`: set to `false` if this PC should not have access to your revision history (see Part 3).

This file is per PC and never synced.

Edit it in Notepad and save it as **UTF-8**, not *UTF-8 with BOM*. Don't write it with PowerShell's `Set-Content`. A BOM makes Drave ignore the file and push to the default `gdrive:drave/current`. `drave doctor` in step 6 must show **PASS** for *Settings*.

### 6. Pull your existing data first

> [!IMPORTANT]
> **If this PC belongs to someone else, do Part 3, step 0 first.** Until this PC has an access list for its profile, a pull downloads **everything** on the drive.

```powershell
cd D:\Drave
drave doctor
drave pull --all
```

Pull **before** anything else. It brings down your files and the `.vault` folder (encrypted folders, profiles, access lists). Several later steps depend on it, and `drave admin init` must never run on a PC that has not pulled an existing vault.

The first pull also starts this PC's skip list: from now on, whatever you delete in `D:\Drave` is written to `D:\Drave\.drave\settings\skip.txt` and is not downloaded to this PC again.

### 7. Connect to the revision history (optional)

Skip this if you set `"revisions": false`.

```powershell
drave init
```

Because the repository already exists, Drave asks for the **revision password**. Paste it; Drave checks it against the repository before saving it to `%LOCALAPPDATA%\drave\revision-password.txt`.

> Only run `drave init` on a *new* repository from your very first PC. On every other PC it should find the existing one and ask for the password. If it says it created a new repository, stop and check `revision_repo_path` in `settings.json`.

### 8. Register the nightly push and check everything

```powershell
drave schedule install
drave doctor
drave status
```

`drave doctor` must finish without failures. `drave schedule install` prints `scheduled task 'Drave AutoPush' registered daily at …`, and `drave schedule status` should say `registered daily at …`.

### 9. Daily use on this PC

```powershell
cd D:\Drave
drave pull        # when you sit down
drave push        # when you finish
drave skip list   # what this PC no longer downloads
```

---

## Part 2: Making this PC the admin

The admin PC holds the **admin key**, which signs the vault policy and access lists and is needed to create profiles, create encrypted folders and grant access. It is stored in `.vault\admin.key` and `.vault\admin.keystore`, both encrypted with the admin password. The safety rules in `.gitignore` keep them **off the drive**, so they exist only on the admin PC. **Back both files up offline** (USB stick or password manager attachment). If they are lost, nobody can grant or rotate access again.

There is one admin for the whole setup. Pick the case that applies.

### Case A: no vault exists yet (first-ever admin)

After Part 1 step 6, confirm `D:\Drave\.vault\policy.yaml` does **not** exist. Then:

```powershell
cd D:\Drave
drave admin init
```

Choose a strong admin password and store it in a password manager. There is no recovery.

### Case B: a vault exists and you are moving the admin role here

1. On the old admin PC, copy `<root>\.vault\admin.key` and `<root>\.vault\admin.keystore` to a USB stick.
2. On this PC, after Part 1 step 6, copy both files into `D:\Drave\.vault\`.
3. Check: `drave vault verify` should report a valid signature, and any admin command will now ask for the admin password.
4. Delete the two files from the old PC and the USB stick, unless the stick is your offline backup.

Do **not** run `drave admin init` here. It refuses if a vault exists, which is another reason to pull first.

### Set up profiles, folders and access (on the admin PC)

One profile per PC. Creating a profile asks for **that profile's password**. Let the person who uses that PC type it, or set one and give it to them.

```powershell
drave admin add-profile pc2 --device-hint THEIR-HOSTNAME
drave admin add-profile pc3 --device-hint OTHER-HOSTNAME
```

Find a PC's hostname with `hostname` in PowerShell on that PC.

Create encrypted folders. `--import` copies an existing folder's contents in:

```powershell
drave admin add-folder Finance --import E:\Finance-plain
drave admin add-folder Personal
```

> **Keep the folder you import from outside `D:\Drave`** (a USB stick, or somewhere like `C:\Users\you\Finance-plain`). `--import` *copies*; it does not move or delete the original. If the original is inside `D:\Drave`, the next `drave push` uploads it **unencrypted**, next to the encrypted copy. Once you have checked the encrypted folder with `drave unlock` and `drave lock`, delete the original yourself. To check it, this PC's own profile needs access to the folder first (see below).

`add-folder` without `--import` creates an empty encrypted folder. A new folder is not granted to any profile, so `drave unlock` does not open it yet. To put files in it from this PC:

```powershell
drave admin grant mypc Personal --mode rw    # mypc = this PC's "profile" in settings.json
drave unlock
# copy your files into D:\Drave\.vault\unlocked\Personal
drave lock                                   # encrypts them and deletes the plain copy
```

> [!WARNING]
> `drave lock` saves changes only in folders opened `rw`. In a `ro` folder, files you copied in or changed are **deleted** when you lock. Grant `--mode rw` before you copy anything in.

A normal folder of the same name in `D:\Drave` is **not** encrypted: it stays an ordinary folder and syncs as plain files.

Grant access. This needs the admin password **and** the profile's password:

```powershell
drave admin grant pc2 Finance --mode ro
drave admin grant pc3 Personal --mode rw
```

Decide which ordinary (unencrypted) folders each PC may transfer, then sign:

```powershell
drave access grant pc2 Work Reference
drave admin sign pc2
drave access list           # every profile should show "signed"
```

Push so the other PCs receive the new policy, keybundles and access lists:

```powershell
drave push --all
```

On each other PC, set `"profile"` in its `settings.json` to its name, then:

```powershell
drave pull --all
drave vault verify          # prints the admin key fingerprint
drave unlock                # opens only the folders that profile was granted
drave lock                  # saves changes in rw folders, then deletes the plain copy
```

Changes in a folder granted `ro` (like `Finance` for `pc2` above) are not saved: `drave lock` deletes them.

The first time a PC checks the vault, it remembers the admin key in `.drave\admin.pub.pin` and refuses a different one from then on. So compare the fingerprint `drave vault verify` prints with the one on the admin PC; they must match. If you ever re-create the admin key on purpose, delete that pin file on each PC.

---

## Part 3: When the PC belongs to someone else

Everything in Part 1 still applies. These points change what you should choose, because anything you put on their PC can be read by them and by any program running in their Windows account.

### 0. Make their access list before their first pull

A PC that does not yet have an access list for its profile downloads **everything** on the drive. Its first pull has none, because the access lists arrive inside `.vault` with that pull. So do this **before** Part 1 step 6 on their PC.

On the admin PC (Part 2), with them there to type their profile password (skip the `add-profile` line if `pc2` already exists):

```powershell
cd D:\Drave
drave admin add-profile pc2 --device-hint THEIR-HOSTNAME
drave access grant pc2 Work Reference      # only the folders they need
drave admin sign pc2
drave push --all
```

On their PC, make sure `settings.json` has `"profile": "pc2"`. Then, instead of the first `drave pull --all` in step 6, download only the `.vault` folder (it holds the access lists):

```powershell
New-Item -ItemType Directory -Force D:\Drave\.vault
cd D:\Drave\.vault
drave pull
cd D:\Drave
drave access list          # pc2 must show "signed"
drave pull --all           # now only what pc2 may transfer
```

If `pc2` shows `UNSIGNED`, or is missing, stop and fix it on the admin PC before you pull anything else.

### 1. The Google Drive login gives access to the whole Drive

The rclone token is stored in plain text in `%APPDATA%\rclone\rclone.conf`. With scope `1` it can read, change and delete **everything in that Google Drive**, not just the Drave folder.

Choose one, best first:

1. **Use a separate Google account only for Drave.** Then the token exposes only Drave data. This is the strongest option.
2. **Restrict rclone to the Drave folder** with `root_folder_id` (the ID at the end of the folder's Drive URL). This limits what rclone shows, but the token itself still has full Drive access if someone copies it. It also changes the paths: if `root_folder_id` is the `drave` folder, set `"remote": "gdrive:current"`, `"history_base": "gdrive:history"` and `"revision_repo_path": "revisions"` in that PC's `settings.json`. They point at the same place as `gdrive:drave/...` on your other PCs.
3. **Encrypt the rclone config** (`rclone config` → `s` → set a password). This stops casual reading, but the nightly push then cannot run unattended unless the password is stored on the PC (`RCLONE_CONFIG_PASS`), which defeats the point. Only useful if you will push by hand.

### 2. Decide whether this PC gets your revision history

The revision password together with the Drive token opens **every revision of every file from every PC**, including files this PC's access list excludes.

If the person should not see that, set `"revisions": false` in `settings.json` and **do not run** `drave init` (skip Part 1 step 7). Pushes still work, and your own PCs keep recording revisions.

### 3. Ordinary synced files are not encrypted

The access list (`drave access grant`) only controls what this PC **transfers**. It is not a lock: with the Drive token, someone could read any unencrypted file on the drive directly.

- Anything they must not read belongs in an **encrypted folder** (`drave admin add-folder`) that you do **not** grant to their profile. Without the key, that folder is only ciphertext to them.
- Keep their access list to the folders they actually need.

### 4. Do not make their PC the admin

The admin key is encrypted with the admin password, but the admin password is typed on that PC whenever an admin command runs. Keep the admin role on a PC you control (Part 2 Case A or B on your own PC). On their PC, do Part 1 only.

### 5. Let them choose their own profile password

You need it when creating their profile, each time you grant them a folder or revoke one, and when you re-key a folder they hold. So have them type it during `drave admin add-profile`, `drave admin grant` and `drave admin revoke`. Drave has no command to change a profile password later, so get it right the first time. Never reuse one of your own passwords.

### 6. Use an empty folder, and agree what syncs

Do not point Drave at their existing Documents. Everything in the Drave folder is uploaded to **your** Drive, and what they delete there only stops coming to **their** PC (it stays on the drive and on your PCs).

### 7. Their Windows account and the nightly task

The installer and `drave schedule install` set things up for the Windows user who runs them. The nightly push (`Drave AutoPush`) runs under that account, so set it up while signed in as **them**, not as you. Check it with:

```powershell
drave schedule status
Get-Content "$env:LOCALAPPDATA\drave\autopush.log" -Tail 20
```

### 8. Leave a short note for them

They need only three commands: `drave pull`, `drave push` and `drave status`, run inside `D:\Drave`. Tell them that deleting something there removes it only from their PC, and that `drave skip remove <path>` brings it back.

---

## Part 4: Removing the PC later

### On their PC

```powershell
cd D:\Drave
drave push --all            # optional: upload their last changes first
drave disconnect            # locks the vault, deletes the rclone login, removes the nightly task
```

To also delete the local Drave state and the `D:\Drave` folder, use `--wipe-data` instead. It does **not** lock the vault, and it skips the folder while your shell is inside it. So lock first, then run it from outside the folder:

```powershell
cd D:\Drave
drave lock                                      # only if a vault is unlocked
cd \
drave --root D:\Drave disconnect --wipe-data
```

It asks before each delete; check the path it shows before you confirm.

To remove Drave from the PC entirely, run `drave uninstall` instead. It does everything `drave disconnect` does, then deletes the state folder and uninstalls the program; see [running.md, section 8](running.md#8-uninstall). To delete `D:\Drave` too, run it from outside the folder: `cd \` then `drave --root D:\Drave uninstall --delete-data`.

### Revoke the Google token

`drave disconnect` deletes the token on that PC but cannot cancel it at Google. Go to [myaccount.google.com/permissions](https://myaccount.google.com/permissions).

> [!WARNING]
> If that PC used the same Google account and OAuth client as your own PCs, removing the app there signs out all of them. Afterwards, run `rclone config reconnect gdrive:` on each of your PCs. With a separate Drave Google account (Part 3, point 1), change that account's password instead.

### On the admin PC

```powershell
drave admin revoke pc2 Finance --rotate      # re-key each folder pc2 could open
drave access revoke pc2 Work Reference
drave admin sign pc2
drave push --all
```

Repeat the first line for each encrypted folder pc2 could open. `drave admin revoke` asks for the admin password and **pc2's profile password**. With `--rotate` it then asks for the admin password again, and for the password of every other profile that still has the folder, so it can give them the new key. A profile whose password you skip (press *Enter*) keeps only the old key; give it the new one later with the `drave admin grant NAME FOLDER --mode MODE` line the command prints.

**If you do not have pc2's password**, `drave admin revoke` stops at that prompt. Re-key the folder instead:

```powershell
drave admin rotate Finance
```

At the `Password for pc2:` prompt press *Enter*. pc2 is then left with only the old key, which does not open the new folder. Ignore the message that tells you to re-run `drave admin grant pc2 Finance ...` for pc2. Type the passwords of your other profiles when asked.

`--rotate` and `rotate` re-encrypt the folder with a new key, so a copy of the old key no longer opens new data. Anything they already decrypted is already theirs; Drave cannot take that back.

The re-keyed folder goes into a new directory (`.vault\vaults\Finance@<id>`). The old one stays on the drive, because Drave never deletes there. After `drave push --all`, you can remove it with the `rclone purge ...` line the command printed. The new folder holds only the latest state; the old one is the only copy of the folder's earlier versions, so purge it only if you do not need them.

### Change the revision password (if they had it)

Drave has no command for this, so use restic directly on one of your own PCs. The repository is reached through rclone:

```powershell
$env:RESTIC_REPOSITORY = "rclone:gdrive:drave/revisions"
$env:RESTIC_PASSWORD_FILE = "$env:LOCALAPPDATA\drave\revision-password.txt"
restic key list
restic key add                 # enter the new password
restic key remove <old-key-id> # the ID marked with * in 'key list' is the one in use
```

Run `restic key list` again after `key add` to see the new ID. Remove the old key only after you have switched `RESTIC_PASSWORD_FILE` to a file holding the new password and confirmed `restic key list` still works. Then put the new password into `revision-password.txt` on each of your PCs.

> [!WARNING]
> This stops the old password from opening the repository. It does **not** change the key that encrypts the data. If they could have copied the repository's files while they had the password and the Drive token, they can still decrypt what they copied, and also new revisions if they get at the drive again. To cut them off fully, start a new repository: set a new `revision_repo_path` on every PC and run `drave init` once on your first PC.

---

## Quick reference

| Step | Command | Where |
| --- | --- | --- |
| Install | `install\install.ps1 D:\Drave` | every PC |
| Connect Drive | `rclone config` | every PC |
| Someone else's PC | signed access list first, then pull `.vault` only (Part 3, step 0) | admin PC, then their PC |
| First download | `drave pull --all` | every PC, before anything else |
| Revision history | `drave init` (paste password) | PCs that should have history |
| Nightly push | `drave schedule install` | every PC |
| Health check | `drave doctor` | every PC |
| Create the vault | `drave admin init` | first admin only, once ever |
| New PC profile | `drave admin add-profile NAME` | admin PC |
| Encrypted folder | `drave admin add-folder NAME` | admin PC |
| Give access | `drave admin grant NAME FOLDER` | admin PC |
| Transfer list | `drave access grant NAME PATHS` + `drave admin sign NAME` | admin PC |
| Remove a PC | `drave disconnect`, then `drave admin revoke ... --rotate` (or `drave admin rotate FOLDER`) | their PC, then admin PC |
