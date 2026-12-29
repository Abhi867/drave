"""Cryptographic primitives for the vault.

Every parameter choice is named and justified here rather than being spread
through the code that uses it, so the scheme can be reviewed in one sitting.

The scheme is **envelope encryption**::

    profile password ──scrypt──▶ Profile Key (PK)
                                     │
                                     ▼  (Fernet)
                            profile keybundle  ──▶  { folder: DEK, mode }
                                                          │
                                                          ▼
                                            restic repository for that folder

A folder's data is encrypted under a random per-folder Data Encryption Key. A
profile can read a folder only if its keybundle contains that folder's DEK, and
the keybundle can only be opened by the key derived from that profile's
password. **No entry means no key means genuinely unreadable** — not hidden, not
filtered, but ciphertext with no way in.

Consequences worth stating plainly:

* Revoking access does not retroactively protect data the profile already
  decrypted. Rotation re-keys the folder so *future* reads are denied; a copy
  already made is already made.
* There is no password recovery. Losing the admin password loses the ability to
  grant and rotate. Losing a profile password loses that profile's keybundle;
  the admin, who holds every DEK, can grant the folders to a new profile.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from drave.errors import AuthenticationError

__all__ = [
    "SCRYPT_N",
    "SCRYPT_P",
    "SCRYPT_R",
    "InvalidSignature",
    "InvalidToken",
    "decrypt",
    "derive_key",
    "encrypt",
    "generate_admin_keypair",
    "load_private_key",
    "load_public_key",
    "new_data_key",
    "new_salt",
    "private_key_bytes",
    "public_key_bytes",
    "verifier",
]

# --- scrypt parameters -----------------------------------------------------
# n=2**15 (32768), r=8, p=1 costs roughly 32 MiB and ~100 ms per derivation on
# current hardware. That is deliberately slow: these keys come from
# human-chosen passwords, and the memory cost is what makes GPU and ASIC
# attacks expensive rather than merely tedious. These values are fixed here and
# not recorded in the policy, so changing them would make every existing
# password, verifier and keybundle unopenable until each password is re-entered.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1

#: Fernet keys are 32 bytes; matching that avoids a second KDF step.
KEY_LENGTH = 32
SALT_LENGTH = 16


def new_salt() -> bytes:
    return secrets.token_bytes(SALT_LENGTH)


def derive_key(password: str, salt: bytes) -> bytes:
    """Stretch a password into a 32-byte key."""
    kdf = Scrypt(salt=salt, length=KEY_LENGTH, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return kdf.derive(password.encode("utf-8"))


def _fernet(key: bytes) -> Fernet:
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(key: bytes, plaintext: bytes) -> bytes:
    """Authenticated encryption. Fernet is AES-128-CBC plus HMAC-SHA256."""
    return _fernet(key).encrypt(plaintext)


def decrypt(key: bytes, token: bytes, *, what: str = "data") -> bytes:
    """Decrypt, translating a failure into a user-facing error.

    Fernet is authenticated, so a wrong key and tampered ciphertext are
    indistinguishable here — both raise ``InvalidToken``. "Wrong password" is
    overwhelmingly the likely cause, so that is what we say.
    """
    try:
        return _fernet(key).decrypt(token)
    except InvalidToken:
        raise AuthenticationError(f"could not open {what} -- wrong password?") from None


def verifier(profile_key: bytes, drive_id: str) -> str:
    """A value that proves a password is right without storing the password.

    An HMAC over a per-drive constant, keyed by the derived key. Storing this
    lets a wrong password be rejected immediately instead of surfacing as a
    confusing decryption failure several steps later. It is domain-separated by
    ``drive_id`` so a verifier copied between two vaults does not validate.
    """
    return hmac.new(
        profile_key, b"drave-verify|" + drive_id.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]


def check_password(profile_key: bytes, drive_id: str, expected: str) -> bool:
    """Constant-time verifier comparison."""
    return hmac.compare_digest(verifier(profile_key, drive_id), expected or "")


def new_data_key() -> str:
    """A random per-folder Data Encryption Key.

    Returned as hex text because it is handed to restic as a repository
    password, and restic takes a string. 32 bytes of entropy, so the DEK is not
    the weak link regardless of how weak a profile password is — a weak password
    exposes only the keybundle, and only for that profile.
    """
    return secrets.token_hex(32)


def new_drive_id() -> str:
    return secrets.token_hex(16)


# --- admin signing key -----------------------------------------------------
def generate_admin_keypair() -> Ed25519PrivateKey:
    """A fresh Ed25519 signing key.

    Ed25519 rather than RSA: 32-byte keys and 64-byte signatures keep the policy
    file and every manifest small, and there are no parameter choices to get
    wrong.
    """
    return Ed25519PrivateKey.generate()


def private_key_bytes(key: Ed25519PrivateKey) -> bytes:
    """Raw 32-byte private scalar.

    ``private_bytes_raw`` requires cryptography >= 40, which the packaging
    metadata pins. The previous code carried a runtime fallback built out of
    ``__import__(..., fromlist=[...])`` calls to support older versions; a
    declared version floor does the same job without the indirection.
    """
    return key.private_bytes_raw()


def public_key_bytes(key: Ed25519PrivateKey | Ed25519PublicKey) -> bytes:
    public = key.public_key() if isinstance(key, Ed25519PrivateKey) else key
    return public.public_bytes_raw()


def load_private_key(raw: bytes) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(raw)


def load_public_key(raw: bytes) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(raw)


def encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def decode(text: str) -> bytes:
    return base64.b64decode(text.strip())
