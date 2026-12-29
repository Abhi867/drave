# Security model

What Drave protects, how, and — at least as importantly — what it does not
protect. If a claim here is not backed by a mechanism, it is marked as such.

## Two layers, doing different jobs

Drave has two things that look like access control. Confusing them is the easiest
way to misuse it.

| | Access manifest | Vault encryption |
|---|---|---|
| Decides | what **moves** | what **opens** |
| Enforced by | the client, before transfer | cryptography |
| Defeated by | editing your own manifest | nothing short of the key |
| Purpose | bandwidth, tidiness | actual confidentiality |

**The manifest is not a security boundary.** Cloud storage cannot check which
machine is asking: it is storage behind a single OAuth token and will serve any
object to anything holding that token. Every manifest check runs on the client, so
a machine that edits its own manifest transfers more.

Grant signing (Ed25519, admin key) means a machine cannot silently widen its grants
and have *another* machine honour them — verification fails loudly. It does not stop
a machine from ignoring the manifest locally. Only `profile` and `granted` are signed: the
`owned` list is not, a root with no vault checks nothing, and an older signed
manifest can be put back (see [Threats it does not address](#threats-it-does-not-address)).

Use the manifest to decide what moves. Use vault keys to decide what opens.

### The admin key is pinned on each machine

A signature is only as good as the key it is checked against, and `admin.pub`
syncs with everything else. Someone holding the storage token could replace it,
re-sign the policy and the manifests with their own key, and every check would pass.

So each machine remembers the admin key it first verified, as a fingerprint in
`.drave/admin.pub.pin` (never synced). A different key from then on is refused:
the policy fails to load, and manifest grants are ignored. Once a vault exists, a
*missing* `admin.pub` also means grants are ignored, not trusted unchecked.

This is trust on first use. A machine that joins after the key was already swapped
pins the attacker's key, so when you set up a new machine, compare the fingerprint
`drave vault verify` prints with the one on the admin machine. If you re-create the
admin key on purpose, delete the pin file on each machine afterwards.

## The encryption scheme

Envelope encryption:

```
profile password ──scrypt──▶ Profile Key (PK)
                                 │
                                 ▼  Fernet
                        profile keybundle  ──▶  { folder: DEK, mode }
                                                      │
                                                      ▼
                                    restic repository for that folder
```

- Each shareable folder is a restic repository whose password is a random 256-bit
  **Data Encryption Key**.
- Each profile has a password stretched by scrypt into a **Profile Key**. That key
  opens the profile's keybundle, a Fernet blob holding the DEKs it may use and the
  mode (`ro`/`rw`) for each.
- **No entry means no key means genuinely unreadable.** Not hidden, not filtered —
  ciphertext with no way in.
- **`ro` and `rw` are not enforced by cryptography.** A read-only profile holds the
  same DEK as a read-write one, because reading a restic repository needs the key
  that also writes it. `drave lock` discards a read-only profile's changes, but
  someone with that profile's password and restic could still add a snapshot, and
  it would sync to everyone. Treat `ro` as "trusted not to write", and give a
  profile you do not trust in that way no access to the folder at all.
- The admin holds an Ed25519 key that signs the policy and the manifests, plus a
  keystore containing every DEK so grants and rotation are possible.

A weak profile password exposes only that profile's keybundle, and only for that
profile. The DEKs themselves are 256 bits of `secrets` output, so they are never
the weak link.

### Parameters

| Choice | Value | Why |
|---|---|---|
| KDF | scrypt, n=2¹⁵, r=8, p=1 | ~32 MiB and ~100 ms per derivation. The memory cost is what makes GPU/ASIC attacks expensive rather than merely tedious. |
| Symmetric | Fernet (AES-128-CBC + HMAC-SHA256) | Authenticated, so tampering fails loudly instead of decrypting to junk. |
| Signing | Ed25519 | 32-byte keys, 64-byte signatures, no parameters to get wrong. |
| Folder data | restic | Encrypted and authenticated at rest, deduplicated, and every lock/unlock leaves restorable history (a rotation keeps only the latest state). |
| Verifier | HMAC-SHA256, truncated to 128 bits | Rejects a wrong password immediately rather than surfacing as a confusing decryption failure later. Domain-separated by `drive_id` so a verifier copied between vaults does not validate. |

The scrypt parameters are fixed in the code and not recorded in the policy.
Changing them would make every existing verifier and keybundle unopenable until
each password is entered again.

### Granting requires two passwords

To grant a profile access, the admin needs their *own* password (to read the DEK
from the keystore) **and** that profile's password (to re-wrap it into the
profile's keybundle).

This is deliberate. An admin who could rewrite a keybundle without the profile's
password could lock a profile out of its own data; a profile key derived from
something the admin held would let the admin read everything.

Revoking needs both passwords too, because it rewrites the profile's keybundle.
To cut off a profile whose password you do not have, run
`drave admin rotate <folder>` and fail that profile's password prompt: it is
left without the new key.

## What is stored where

| File | Contents | Synced? |
|---|---|---|
| `.vault/policy.yaml` + `.sig` | folders, profiles, salts, verifiers | yes |
| `.vault/admin.pub` | admin verification key | yes |
| `.vault/vaults/*` | folder ciphertext, one directory per key generation | yes |
| `.vault/vaults/*/locks/` | restic's lock files | **no** |
| `.vault/audit/<machine>.jsonl` | that machine's audit chain | yes |
| `.vault/profiles/*.keys` | per-profile keybundles (encrypted) | yes |
| `.vault/access/*.yml` | transfer manifests | yes |
| `.vault/admin.key` | admin signing key (encrypted) | **no** |
| `.vault/admin.keystore` | every DEK (encrypted) | **no** |
| `.vault/unlocked/` | decrypted plaintext | **no** |
| `.vault/.session.json` | which folders are open | **no** |
| `.drave/admin.pub.pin` | the admin key this machine trusts | **no** |
| state dir `/revision-password.txt` | the revision repository password | **no** |

The admin key, the keystore, the keybundles, the session file and the revision
password are created readable by their owner only (mode `600`), and `unlocked/` as
`700`, so another account on the same Linux or macOS machine cannot read them. On
Windows those modes mean little; what protects the files there is the folder's
access list. The state folder is inside your user profile, but a Drave root on
another drive (`D:\Drave`) inherits that drive's permissions, which often let
every local user read it. Use a root inside your profile, or tighten the folder's
permissions, if other people sign in to the PC.

Ciphertext must sync — a machine that never received it cannot open the folder even
with the right key. The admin key and keystore stay on the admin machine and an
offline backup. The plaintext staging area and session must never leave the machine. Drave excludes
them, and the admin keys, ahead of every `.gitignore` rule, so no negation can
re-include them; `drave doctor` also fails if the root `.gitignore` is missing them.
These rules name `.vault/` inside the root. If `DRAVE_VAULT_ROOT` moves the vault
to another folder inside the root, they do not cover it.

`drave lock` wipes the plaintext only after every read-write folder was re-encrypted
in full. If restic fails, or could not read a file, the lock stops and the plaintext
stays where it was. One exception: a folder whose grant was removed while it was
open is wiped without being saved.

The session file deliberately holds **no DEKs**, which is why `drave lock` prompts
for the password again. That is a real cost in convenience and the right trade: a
session file with live keys means an unlocked vault is one readable file away from
being a permanently open one.

## Threats it addresses

- **A lost or stolen machine, for locked vault folders only.** Locked folders are
  ciphertext. Your ordinary files are plaintext on the disk, and so is the
  revision password (in the OS state directory) and the rclone token, so whoever
  has the disk can read the whole revision history. Full-disk encryption is what
  protects the rest.
- **The storage provider reading vault contents and revisions.** These are
  encrypted client-side. Ordinary synced files, the overwritten copies in
  `drave/history/`, and the vault's metadata (folder and profile names,
  hostnames in the policy and audit logs) are plaintext to the provider.
- **A machine that should not read a folder.** It has no DEK. It can hold the
  bytes indefinitely and still not open them.
- **Silent policy tampering.** The policy is Ed25519-signed and verification fails
  closed; Drave refuses to act on an altered policy.
- **Silent grant escalation.** Manifest grants are signed. Editing them locally
  makes other machines reject them.
- **A swapped admin key.** Each machine pins the key it first verified, so a
  replaced `admin.pub` and a re-signed policy are refused (see above).
- **Names that climb out of the vault.** Profile names are restricted to
  letters, digits, `.`, `-` and `_`. Folder names may also hold spaces, with `/`
  between levels (`__` is refused). A policy naming a repository
  outside `.vault/vaults/` is refused even when signed, since those paths are
  later wiped.
- **Other accounts on the same machine** (Linux, macOS): keys and plaintext are
  created private to their owner.
- **A crafted Drave path running commands.** The Windows scheduled task refuses a
  root whose path contains characters `cmd.exe` would read as syntax.
- **Quiet log editing.** The audit chain detects edits and deletions in the middle
  of a log (not at its end, and not a deleted file; see below).
- **A local mistake propagating.** Transfers are `rclone copy` with `--update` and
  `--backup-dir`, so no transfer deletes and no overwrite discards.

## Threats it does not address

Each of these is a real limit, not a caveat to skim.

- **Revocation is not retroactive.** Removing a grant denies *future* reads once
  you `--rotate`. A copy the profile already decrypted is already theirs.
  Rotation re-keys the folder into a new directory, which rewrites all of it. The
  old directory stays on the remote until you remove it (the command prints the
  `rclone purge` line); it holds only what the old key could already read.
- **Rotation keeps only the latest state.** The new directory starts from the
  latest snapshot. The folder's earlier versions exist only in the old directory,
  so purging it deletes that history.
- **Trust on first use.** The admin-key pin protects a machine from a key swapped
  *after* it joined, not before.
- **`secure_wipe` does not guarantee erasure.** SSD wear-levelling means the block
  you overwrote is probably not the block that held the data, and copy-on-write
  filesystems (APFS, Btrfs, ZFS) may keep the original extent in a snapshot. It
  overwrites only the first 1 MiB of each file, so the rest of a larger file can
  still be recovered. **Full-disk encryption is the real defence.**
- **The audit log is evidence, not prevention.** Anyone who can write the file can
  rewrite the chain from an edit forward and produce a self-consistent forgery, and
  truncating the *end* leaves a valid prefix. Each machine writes its own file,
  and deleting a whole file is not detected either. Detecting these needs the
  head hash published somewhere the writer cannot reach, which Drave does not do.
- **The manifest's `owned` list is unsigned.** A machine that edits it widens what
  its profile transfers on every machine using that profile, with no warning.
- **Without a vault, grants are not checked.** When the root has no `admin.pub`,
  no policy and no pin, manifest grants are used as written (`drave access list`
  shows them as `UNSIGNED`).
- **Old signed documents can be replayed.** Signatures carry no version or
  counter. Someone with the storage token can put back an older signed policy or
  manifest (for example from `drave/history/`), and it is accepted.
- **A compromised machine while unlocked** has the plaintext and the profile key in
  memory. Nothing here helps.
- **A malicious admin** holds every DEK by design.
- **`machine_id` identifies, it does not authenticate.** It is a hash of the
  hostname. Anyone can claim any id, which is exactly why it never guards access.
- **No protection against a malicious storage provider serving different bytes to
  different machines.** restic authenticates its own repository; the live file sync
  trusts what it downloads.
- **Passwords cannot be recovered.** Losing the admin password loses the ability to
  grant and rotate. Losing a profile password loses that profile's keybundle; the
  admin, who holds every DEK, can grant its folders to a new profile. Losing
  the revision repository password loses the entire history.

## Reporting a vulnerability

See [SECURITY.md](../SECURITY.md). Please do not open a public issue for anything
that would let someone read data they should not.
