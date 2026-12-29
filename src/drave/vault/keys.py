"""Key storage: the admin key, the admin keystore, and profile keybundles.

Three stores, three jobs:

``admin.key``
    The Ed25519 signing key, encrypted under the admin password. Signs the
    policy and the access manifests. This is the root of trust.

``admin.keystore``
    Every folder DEK, encrypted under the admin password. This is what makes
    granting possible: to hand a profile a folder, the admin must be able to
    produce that folder's key.

``profiles/<name>.keys``
    One profile's DEKs, encrypted under that profile's key. The only thing that
    actually opens data.

Granting therefore requires **both** passwords — the admin's, to read the DEK,
and the profile's, to re-wrap it. That is not an oversight, it is the design: an
admin who could rewrite a profile's keybundle without the profile's password
would be able to lock a profile out of its own data, and a profile key derived
from something the admin holds would make the admin able to read everything.
"""

from __future__ import annotations

import getpass
import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from drave.errors import AuthenticationError, ConfigurationError
from drave.fsutil import write_private
from drave.vault import crypto
from drave.vault.layout import VaultPaths

if TYPE_CHECKING:  # avoids a circular import: policy imports crypto, not keys
    from drave.vault.policy import Policy


@dataclass(frozen=True)
class GrantedFolder:
    """One entry in a profile's keybundle."""

    dek: str
    mode: str  # "ro" or "rw"

    @property
    def writable(self) -> bool:
        return self.mode == "rw"


@dataclass(frozen=True)
class AdminSession:
    """An opened admin identity: the signing key and every folder DEK."""

    private_key: Ed25519PrivateKey
    key: bytes
    keystore: dict[str, str]


def prompt_password(prompt: str) -> str:
    try:
        return getpass.getpass(prompt)
    except (EOFError, KeyboardInterrupt):
        raise AuthenticationError("no password entered.") from None


def prompt_new_password(subject: str) -> str:
    """Ask twice. A mistyped password here is unrecoverable, not inconvenient."""
    first = prompt_password(f"Set the password for {subject}: ")
    if not first:
        raise AuthenticationError("an empty password is not allowed.")
    if prompt_password("Confirm: ") != first:
        raise AuthenticationError("the passwords did not match.")
    return first


# ---------------------------------------------------------------------------
# Admin identity
# ---------------------------------------------------------------------------
def create_admin_identity(paths: VaultPaths, password: str) -> AdminSession:
    """Generate the signing key and an empty keystore."""
    salt = crypto.new_salt()
    admin_key = crypto.derive_key(password, salt)
    private_key = crypto.generate_admin_keypair()

    write_private(
        paths.admin_private_key,
        json.dumps(
            {
                "salt": crypto.encode(salt),
                "private_key": crypto.encrypt(
                    admin_key, crypto.private_key_bytes(private_key)
                ).decode("ascii"),
            },
            indent=2,
        ),
    )
    paths.admin_public_key.write_text(
        crypto.encode(crypto.public_key_bytes(private_key)) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    save_keystore(paths, admin_key, {})
    return AdminSession(private_key=private_key, key=admin_key, keystore={})


def open_admin_identity(paths: VaultPaths, password: str | None = None) -> AdminSession:
    """Decrypt the admin key and keystore."""
    if not paths.admin_private_key.is_file():
        raise ConfigurationError(
            f"no admin key at {paths.admin_private_key}.",
            hint=(
                "This machine is not the admin. The admin key stays on the admin "
                "machine and is never synced."
            ),
        )
    password = password if password is not None else prompt_password("Admin password: ")
    try:
        blob = json.loads(paths.admin_private_key.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigurationError(f"could not read {paths.admin_private_key}: {exc}") from exc

    admin_key = crypto.derive_key(password, crypto.decode(blob["salt"]))
    raw = crypto.decrypt(admin_key, blob["private_key"].encode("ascii"), what="the admin key")
    return AdminSession(
        private_key=crypto.load_private_key(raw),
        key=admin_key,
        keystore=load_keystore(paths, admin_key),
    )


def load_keystore(paths: VaultPaths, admin_key: bytes) -> dict[str, str]:
    if not paths.admin_keystore.is_file():
        return {}
    payload = crypto.decrypt(
        admin_key, paths.admin_keystore.read_bytes(), what="the admin keystore"
    )
    data = json.loads(payload)
    return {str(k): str(v) for k, v in data.items()}


def save_keystore(paths: VaultPaths, admin_key: bytes, keystore: dict[str, str]) -> None:
    write_private(
        paths.admin_keystore,
        crypto.encrypt(admin_key, json.dumps(keystore, sort_keys=True).encode("utf-8")),
    )


# ---------------------------------------------------------------------------
# Profile keybundles
# ---------------------------------------------------------------------------
def load_keybundle(
    paths: VaultPaths, profile: str, profile_key: bytes
) -> dict[str, GrantedFolder]:
    """Open a profile's keybundle.

    A missing bundle is an empty grant set, not an error: a profile can exist
    with nothing granted yet, and that state should read as "nothing to open".
    """
    path = paths.keybundle_for(profile)
    if not path.is_file():
        return {}
    payload = crypto.decrypt(
        profile_key, path.read_bytes(), what=f"the keybundle for '{profile}'"
    )
    data = json.loads(payload)
    return {
        str(folder): GrantedFolder(dek=str(entry["dek"]), mode=str(entry.get("mode", "ro")))
        for folder, entry in data.items()
    }


def save_keybundle(
    paths: VaultPaths,
    profile: str,
    profile_key: bytes,
    bundle: dict[str, GrantedFolder],
) -> Path:
    paths.profiles_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {folder: {"dek": grant.dek, "mode": grant.mode} for folder, grant in bundle.items()},
        sort_keys=True,
    ).encode("utf-8")
    path = paths.keybundle_for(profile)
    write_private(path, crypto.encrypt(profile_key, payload))
    return path


def authenticate_profile(
    paths: VaultPaths,
    policy: Policy,
    profile: str,
    password: str | None = None,
) -> tuple[bytes, dict[str, GrantedFolder]]:
    """Verify a profile password and open its keybundle.

    Returns the derived key alongside the bundle because callers that re-encrypt
    on lock need the key again, and re-deriving it would mean prompting twice.
    """
    record = policy.require_profile(profile)
    password = (
        password if password is not None else prompt_password(f"Password for {profile}: ")
    )
    profile_key = crypto.derive_key(password, crypto.decode(record.salt))
    if not crypto.check_password(profile_key, policy.drive_id, record.verifier):
        raise AuthenticationError(f"wrong password for profile '{profile}'.")
    return profile_key, load_keybundle(paths, profile, profile_key)
