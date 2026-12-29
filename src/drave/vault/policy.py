"""The access policy: which profiles exist, and what each may open.

The policy is a signed YAML document. What the signature does and does not buy
is worth being precise about, because it is easy to overstate:

* It **does** give tamper evidence. A policy edited outside the admin tool fails
  verification and Drave refuses to act on it, so audit records and stated
  intent stay trustworthy.
* It does **not** provide confidentiality. Someone who edits the policy to grant
  themselves a folder still does not hold that folder's DEK, so the ciphertext
  remains ciphertext. Encryption is the boundary; the signature protects the
  *record* of decisions.

Verification therefore fails closed: an unsigned or altered policy is an error,
not a warning.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from drave import trust
from drave.errors import ConfigurationError, IntegrityError, UsageError
from drave.names import folder_name, profile_name
from drave.vault import crypto
from drave.vault.layout import VaultPaths

#: Bumped only when the on-disk shape changes incompatibly.
POLICY_VERSION = 1


@dataclass
class ProfileRecord:
    """One profile: how to check its password, and what it was granted."""

    salt: str
    verifier: str
    device_hint: str = ""
    #: Mirrors the keybundle for human inspection. The *keybundle* is
    #: authoritative — this list is a readable record, not an access decision.
    access: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "salt": self.salt,
            "verifier": self.verifier,
            "device_hint": self.device_hint,
            "access": sorted(self.access, key=lambda entry: entry.get("path", "")),
        }

    @classmethod
    def from_dict(cls, data: dict) -> ProfileRecord:
        access = data.get("access") or []
        return cls(
            salt=str(data.get("salt", "")),
            verifier=str(data.get("verifier", "")),
            device_hint=str(data.get("device_hint") or ""),
            access=[dict(entry) for entry in access if isinstance(entry, dict)],
        )


@dataclass
class Policy:
    """The whole policy document."""

    drive_id: str
    version: int = POLICY_VERSION
    folders: dict[str, dict] = field(default_factory=dict)
    profiles: dict[str, ProfileRecord] = field(default_factory=dict)

    # -- serialisation -----------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "drive_id": self.drive_id,
            "folders": self.folders,
            "profiles": {name: record.to_dict() for name, record in self.profiles.items()},
        }

    @classmethod
    def from_dict(cls, data: dict) -> Policy:
        return cls(
            drive_id=str(data.get("drive_id", "")),
            version=int(data.get("version", POLICY_VERSION)),
            folders=dict(data.get("folders") or {}),
            profiles={
                name: ProfileRecord.from_dict(value)
                for name, value in (data.get("profiles") or {}).items()
            },
        )

    def canonical_bytes(self) -> bytes:
        """Byte-stable representation for signing.

        JSON with sorted keys rather than the YAML we store: YAML has too many
        ways to spell the same document, and a signature over a
        formatting-sensitive encoding breaks the first time the serialiser
        changes its quoting.
        """
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )

    # -- queries -----------------------------------------------------------
    def profile_for_hostname(self, hostname: str) -> str | None:
        """The profile whose device hint matches *hostname*.

        A convenience selector so ``drave unlock`` can guess which profile you
        mean. It selects, it never authorises — the password still has to be
        right.
        """
        for name, record in self.profiles.items():
            if hostname and record.device_hint and hostname in record.device_hint:
                return name
        return None

    def require_profile(self, name: str) -> ProfileRecord:
        record = self.profiles.get(name)
        if record is None:
            raise ConfigurationError(f"unknown profile: {name}")
        return record

    def require_folder(self, name: str) -> dict:
        folder = self.folders.get(name)
        if folder is None:
            raise ConfigurationError(f"unknown folder: {name}")
        return folder


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def load(paths: VaultPaths, *, verify: bool = True) -> Policy:
    """Read and (by default) verify the policy."""
    if not paths.policy.is_file():
        raise ConfigurationError(
            f"no vault policy at {paths.policy}.",
            hint="Create one with: drave admin init",
        )
    try:
        data = yaml.safe_load(paths.policy.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError) as exc:
        # yaml.YAMLError is not a ValueError. Omitting it lets a hand-edited
        # policy surface as a raw parser traceback instead of a clear message.
        raise ConfigurationError(f"could not read {paths.policy}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigurationError(f"{paths.policy} must contain a mapping")

    policy = Policy.from_dict(data)
    if policy.version > POLICY_VERSION:
        raise ConfigurationError(
            f"{paths.policy} was written by a newer Drave (policy version "
            f"{policy.version}, this build understands {POLICY_VERSION}).",
            hint="Upgrade Drave on this machine.",
        )
    if verify:
        verify_signature(paths, policy)
    _check_names(paths, policy)
    return policy


def _check_names(paths: VaultPaths, policy: Policy) -> None:
    """Refuse a policy whose names or repository paths could leave the vault.

    The admin tool never writes one, but these names become paths that are
    later wiped, so a policy from anywhere else is checked before it is used.
    """
    try:
        for name in policy.profiles:
            profile_name(name)
        for name, entry in policy.folders.items():
            folder_name(name)
            paths.repository(name, entry)
    except UsageError as exc:
        raise IntegrityError(f"{paths.policy} names something unsafe: {exc.message}") from None


def save(paths: VaultPaths, policy: Policy) -> None:
    paths.policy.parent.mkdir(parents=True, exist_ok=True)
    paths.policy.write_text(
        yaml.safe_dump(policy.to_dict(), sort_keys=True, default_flow_style=False),
        encoding="utf-8",
        newline="\n",
    )


def sign(paths: VaultPaths, policy: Policy, admin_private_key: Ed25519PrivateKey) -> None:
    signature = admin_private_key.sign(policy.canonical_bytes())
    paths.policy_signature.write_text(
        crypto.encode(signature) + "\n", encoding="utf-8", newline="\n"
    )


def verify_signature(paths: VaultPaths, policy: Policy) -> None:
    """Raise unless the policy carries a valid admin signature."""
    if not paths.admin_public_key.is_file() or not paths.policy_signature.is_file():
        raise IntegrityError(
            "the vault policy is not signed (admin.pub or the signature is missing).",
            hint=(
                "Restore admin.pub and policy.yaml.sig from a backup (or from "
                "drave/history on the remote), then check with: drave vault verify"
            ),
        )
    public_text = paths.admin_public_key.read_text(encoding="utf-8")
    public_key = crypto.load_public_key(crypto.decode(public_text))
    signature = crypto.decode(paths.policy_signature.read_text(encoding="utf-8"))
    try:
        public_key.verify(signature, policy.canonical_bytes())
    except crypto.InvalidSignature:
        raise IntegrityError(
            "the vault policy signature is INVALID -- it was modified outside the "
            "admin tool. Refusing to proceed.",
            hint=(
                "Restore policy.yaml and policy.yaml.sig from a backup (or from "
                "drave/history on the remote), then check with: drave vault verify"
            ),
        ) from None
    # Only after the signature holds: pinning a key on first use is worth
    # something only if that key at least signed what it came with.
    if paths.pin is not None:
        trust.check(paths.pin, public_text)


def save_signed(
    paths: VaultPaths, policy: Policy, admin_private_key: Ed25519PrivateKey
) -> None:
    """Write and sign in one step, so the two can never drift apart."""
    save(paths, policy)
    sign(paths, policy, admin_private_key)
