"""Where the vault keeps its files."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path

from drave.errors import IntegrityError
from drave.names import folder_name, profile_name

#: Separates a folder's directory from its key generation, e.g. ``Work@3f9a01bc``.
GENERATION_MARK = "@"


@dataclass(frozen=True)
class VaultPaths:
    """Every path inside a vault root.

    Split out so the modules below can be tested against a temporary directory
    without constructing an :class:`~drave.layout.Install`, and so that "what is
    stored where" is answerable by reading one short file.

    Which of these sync, and why:

    ``vaults/``, ``profiles/``, ``access/``, ``policy.yaml``, ``admin.pub``
        Ciphertext and public data. These *must* reach every machine — a machine
        that never received the ciphertext cannot open a folder even with the
        right key.

    ``admin.key``, ``admin.keystore``
        The root of trust. Excluded from sync by the protected rules: they
        belong on the admin machine and an offline backup, nowhere else.

    ``unlocked/``, ``.session.json``
        Plaintext staging and live session state. Machine-local by definition,
        and excluded from sync — uploading the plaintext would defeat the entire
        scheme.

    *pin* is where this machine remembers the admin key it trusts (see
    :mod:`drave.trust`). It lives outside the vault, because the vault syncs.
    ``None`` skips pinning, for tests of the formats alone.
    """

    root: Path
    pin: Path | None = None

    @property
    def policy(self) -> Path:
        return self.root / "policy.yaml"

    @property
    def policy_signature(self) -> Path:
        return self.root / "policy.yaml.sig"

    @property
    def admin_public_key(self) -> Path:
        return self.root / "admin.pub"

    @property
    def admin_private_key(self) -> Path:
        """Password-encrypted Ed25519 signing key."""
        return self.root / "admin.key"

    @property
    def admin_keystore(self) -> Path:
        """Every folder DEK, encrypted under the admin key. Needed to grant."""
        return self.root / "admin.keystore"

    @property
    def vaults_dir(self) -> Path:
        return self.root / "vaults"

    @property
    def profiles_dir(self) -> Path:
        return self.root / "profiles"

    @property
    def access_dir(self) -> Path:
        return self.root / "access"

    @property
    def unlocked_dir(self) -> Path:
        return self.root / "unlocked"

    @property
    def session(self) -> Path:
        return self.root / ".session.json"

    @property
    def audit_dir(self) -> Path:
        return self.root / "audit"

    @property
    def audit_log(self) -> Path:
        """The single shared log older versions wrote. Still read and verified."""
        return self.audit_dir / "log.jsonl"

    # -- per-item paths ----------------------------------------------------
    def vault_for(self, folder: str) -> Path:
        """The first-generation repository directory for *folder*.

        Slashes become ``__`` so a nested logical name stays one flat directory.
        Keeping vault directories flat means listing them cannot be confused by
        a folder named like a path.
        """
        return self.vaults_dir / folder_name(folder).replace("/", "__")

    def new_generation(self, folder: str) -> Path:
        """A fresh repository directory for *folder*, for a rotation.

        A rotated repository must not reuse the old directory. Sync never
        deletes, so the old repository's files would come back on the next pull
        and mix with the new ones, which restic cannot read past.
        """
        return self.vault_for(folder).with_name(
            f"{self.vault_for(folder).name}{GENERATION_MARK}{secrets.token_hex(4)}"
        )

    def repository(self, folder: str, entry: dict | None) -> Path:
        """Where *folder*'s current repository is, according to its policy entry.

        The entry's ``vault`` path is checked to name a directory directly inside
        ``vaults/``: the policy is signed, but a path that climbs out of the vault
        is refused even so, since it would be handed to a wipe.
        """
        relative = (entry or {}).get("vault")
        if not relative:
            return self.vault_for(folder)
        candidate = self.root / str(relative)
        if candidate.parent != self.vaults_dir or candidate.name in ("", ".", ".."):
            raise IntegrityError(f"the policy puts folder '{folder}' outside the vault.")
        return candidate

    def keybundle_for(self, profile: str) -> Path:
        return self.profiles_dir / f"{profile_name(profile)}.keys"

    def exists(self) -> bool:
        return self.policy.is_file()

    def ensure_skeleton(self) -> None:
        for directory in (
            self.root,
            self.vaults_dir,
            self.profiles_dir,
            self.access_dir,
            self.audit_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
