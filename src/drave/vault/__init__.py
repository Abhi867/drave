"""Per-profile encrypted folders.

The problem this solves: you want one synced folder across several machines, but
some subfolders should be readable on your own laptop and not on a shared or work
machine. Hiding them is not enough — the bytes are on the disk either way.

So a vaulted folder is a restic repository encrypted under a random per-folder
key, and a machine can open it only if its profile's keybundle holds that key.
A machine without the key downloads the ciphertext and cannot read it. Nothing
about that depends on the storage provider cooperating, on a filter being
applied, or on the machine behaving.

Read :mod:`drave.vault.crypto` first — it states the scheme and every parameter
choice. Then :mod:`drave.vault.service` for how the operations are sequenced.

Layers, bottom up::

    crypto   primitives: scrypt, Fernet, Ed25519. No I/O.
    layout   where files live inside a vault root.
    policy   the signed document: which folders and profiles exist.
    keys     admin key, admin keystore, profile keybundles.
    audit    append-only hash-chained event log.
    store    one folder's restic repository.
    service  unlock / lock / admin, sequenced correctly.
"""

from __future__ import annotations

from drave.vault.layout import VaultPaths
from drave.vault.service import Session, VaultService

__all__ = ["Session", "VaultPaths", "VaultService"]
