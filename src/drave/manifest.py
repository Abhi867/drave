"""Per-profile transfer manifests.

One YAML file per profile, kept inside the vault so it reaches every machine::

    profile: office_pc
    machine_id: 9f3c1e…          # identifies; does not authenticate
    granted:                     # written by the admin, Ed25519-signed
      - Work/
      - Reference/
    owned:                       # added by that machine, for what it created
      - Work/notes.md
    baseline: [...]              # what already existed, claimed by nobody
    signature: <base64>          # covers `profile` and `granted` only

What this is, and what it is not
--------------------------------
This is a **transfer filter, not a permission boundary**, and the distinction is
load-bearing. Cloud storage cannot check a machine id or a password: it is
storage behind a single OAuth token and will serve any object to anything
holding that token. Every check in this module runs on the client, so a machine
that edits its own manifest can transfer more.

The real boundary is encryption (:mod:`drave.vault`): a folder a profile has no
key for is ciphertext, and stays unreadable no matter what any manifest says.
Use the manifest to decide what **moves**, and vault keys to decide what
**opens**.

``granted`` is signed so a machine cannot silently widen its own grants and have
another machine honour them. ``owned`` is deliberately unsigned: it is how a
machine records files it made itself, which it already has. The cost: a
machine that edits ``owned`` widens what its profile transfers on every machine
using that profile, and nothing warns. Signatures also carry no version, so an
older signed manifest (from a backup or ``drave/history``) is still accepted.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import platform
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from drave import trust
from drave.errors import IntegrityError, MissingDependencyError, UsageError
from drave.filters import normalise
from drave.layout import INTERNAL_DIRS, Install
from drave.names import is_profile_name, profile_name

if TYPE_CHECKING:  # imported for types only; the runtime path stays lazy
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )

try:  # PyYAML is a declared dependency, but the sync path must survive without it.
    import yaml

    #: PyYAML raises ``YAMLError``, which is **not** a ``ValueError``. Catching
    #: only ``(OSError, ValueError)`` — the obvious guess, and what the previous
    #: implementation did — lets a corrupt manifest escape as an unhandled
    #: exception and abort the backup, which is the one outcome this module
    #: exists to prevent.
    UNREADABLE: tuple[type[BaseException], ...] = (OSError, ValueError, yaml.YAMLError)
except ImportError:  # pragma: no cover - exercised by the degraded-path test
    yaml = None  # type: ignore[assignment]
    UNREADABLE = (OSError, ValueError)

#: Top-level names never considered user content when recording ownership.
UNOWNABLE = INTERNAL_DIRS | {
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    "out",
    "target",
}


def require_yaml() -> None:
    if yaml is None:
        raise MissingDependencyError.package("pyyaml")


def machine_id() -> str:
    """A stable, non-secret identifier for this machine.

    Derived from the hostname so it survives reinstalls and is reproducible
    without storing anything. It **identifies, it does not authenticate** —
    anyone can claim any id, which is precisely why it never guards access.
    """
    node = platform.node() or "unknown"
    return hashlib.sha256(node.encode("utf-8")).hexdigest()[:16]


@dataclass
class Manifest:
    """One profile's transfer manifest."""

    profile: str
    machine_id: str = field(default_factory=machine_id)
    granted: list[str] = field(default_factory=list)
    owned: list[str] = field(default_factory=list)
    baseline: list[str] = field(default_factory=list)
    baseline_taken: bool = False
    signature: str = ""

    # -- serialisation -----------------------------------------------------
    @classmethod
    def from_dict(cls, data: dict, profile: str) -> Manifest:
        def string_list(key: str) -> list[str]:
            value = data.get(key) or []
            if not isinstance(value, list):
                return []
            return [str(item) for item in value if str(item).strip()]

        return cls(
            profile=str(data.get("profile") or profile),
            machine_id=str(data.get("machine_id") or data.get("pc_id") or machine_id()),
            granted=string_list("granted"),
            owned=string_list("owned"),
            baseline=string_list("baseline"),
            baseline_taken=bool(data.get("baseline_taken")),
            signature=str(data.get("signature") or ""),
        )

    def to_dict(self) -> dict:
        return {
            "profile": self.profile,
            "machine_id": self.machine_id,
            "granted": sorted(self.granted),
            "owned": sorted(self.owned),
            "baseline": sorted(self.baseline),
            "baseline_taken": self.baseline_taken,
            "signature": self.signature,
        }

    # -- signing -----------------------------------------------------------
    def signed_payload(self) -> bytes:
        """Stable bytes for the signed portion, independent of key order.

        Only ``profile`` and ``granted`` are covered. Signing ``owned`` too
        would mean a machine could not record its own new files without the
        admin key present, which would make the common case require a secret.
        """
        payload = {"profile": self.profile, "granted": sorted(self.granted)}
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def sign(self, admin_private_key: Ed25519PrivateKey) -> None:
        self.signature = base64.b64encode(
            admin_private_key.sign(self.signed_payload())
        ).decode("ascii")

    def verify(self, admin_public_key: Ed25519PublicKey) -> bool:
        """Whether ``granted`` carries a valid admin signature.

        An unsigned or altered manifest is not trusted for grants — and callers
        must read that as *no grants*, never *all grants*. Fail closed.
        """
        from cryptography.exceptions import InvalidSignature

        if not self.signature:
            return False
        try:
            admin_public_key.verify(
                base64.b64decode(self.signature), self.signed_payload()
            )
        except (InvalidSignature, ValueError):
            return False
        return True


def manifest_path(install: Install, profile: str) -> Path:
    """Where *profile*'s manifest lives. The name is checked: it becomes a path."""
    return install.access_dir / f"{profile_name(profile)}.yml"


def load(install: Install, profile: str) -> Manifest | None:
    """Read a profile's manifest, or ``None`` if there is not a usable one.

    Total by design: a missing file, unparseable YAML, or PyYAML not being
    installed all return ``None``. Callers treat that as "no restriction", so a
    machine that cannot read its manifest keeps backing up rather than silently
    stopping. Losing the *filter* is an inconvenience; losing the *backup* is
    the thing we are here to prevent.
    """
    if not profile or yaml is None or not is_profile_name(profile):
        return None
    path = manifest_path(install, profile)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except UNREADABLE:
        return None
    if not isinstance(data, dict):
        return None
    return Manifest.from_dict(data, profile)


def save(install: Install, manifest: Manifest) -> Path:
    require_yaml()
    path = manifest_path(install, manifest.profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(manifest.to_dict(), sort_keys=True, default_flow_style=False),
        encoding="utf-8",
        newline="\n",
    )
    return path


def list_profiles(install: Install) -> list[str]:
    directory = install.access_dir
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.yml"))


# ---------------------------------------------------------------------------
# What a machine may transfer
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Allowance:
    """The transfer allow-list for a profile, and how much to trust it."""

    #: ``None`` means "no manifest, no restriction". An empty tuple means
    #: "a manifest exists and permits nothing" — a real, enforceable answer.
    paths: tuple[str, ...] | None
    warnings: tuple[str, ...] = ()
    #: Whether ``granted`` was checked against the admin public key.
    grants_verified: bool = False

    @property
    def restricts(self) -> bool:
        return self.paths is not None


def _vault_in_play(install: Install) -> bool:
    """Whether this root has (or has had, on this machine) an admin to check against.

    Any one of the three is enough. A missing ``admin.pub`` beside a policy, or on
    a machine that already pinned one, is not "no admin": it is a key that cannot
    be checked, and grants that cannot be checked are not honoured.
    """
    vault = install.vault_dir
    return (
        (vault / "admin.pub").is_file()
        or (vault / "policy.yaml").is_file()
        or install.admin_pin_path.is_file()
    )


def _trusted_admin_key(install: Install) -> tuple[Ed25519PublicKey | None, str]:
    """The admin verification key, or ``None`` and why it cannot be used.

    Never raises: an unusable key must not block a backup. It only stops the
    grants being honoured.
    """
    path = install.vault_dir / "admin.pub"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, f"{path} is missing, so the access grants cannot be checked; ignoring them"
    expected = trust.pinned(install.admin_pin_path)
    if expected is not None and expected != trust.fingerprint(text):
        return None, (
            "the vault's admin key differs from the one this machine trusts; "
            "ignoring the access grants (see: drave vault verify)"
        )
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        return Ed25519PublicKey.from_public_bytes(base64.b64decode(text.strip())), ""
    except Exception:  # noqa: BLE001 - an unusable key must not block a backup
        return None, f"{path} is not a valid key; ignoring the access grants"


def _pin_on_first_use(install: Install) -> None:
    """Pin the admin key once it has verified a signature. Best effort."""
    if trust.pinned(install.admin_pin_path) is not None:
        return
    with contextlib.suppress(OSError, IntegrityError):
        trust.check(
            install.admin_pin_path,
            (install.vault_dir / "admin.pub").read_text(encoding="utf-8"),
        )


def allowance(install: Install, profile: str | None = None) -> Allowance:
    """Everything *profile* may transfer: ``granted`` + ``owned``.

    Grants are verified against the admin public key **whenever that key is
    present**. This closes a gap in the previous design, where the verification
    function existed and was documented but no caller ever passed the key, so
    signatures were never actually checked on the path that mattered.

    The key must also match the one this machine pinned (:mod:`drave.trust`),
    since ``admin.pub`` syncs and anyone with the storage token could swap it.
    Once a vault exists, a key that is missing, unreadable or different means the
    grants are ignored, never trusted unchecked.

    When the root has no vault at all, there is no admin to forge against, and
    grants are used as written — reported through ``grants_verified`` so ``drave
    access list`` can say so rather than imply a guarantee it did not check.
    """
    profile = profile if profile is not None else install.settings.profile
    if not profile:
        return Allowance(paths=None)
    if not is_profile_name(profile):
        return Allowance(
            paths=None,
            warnings=(
                f"profile '{profile}' is not a usable name; the access manifest was ignored",
            ),
        )
    if yaml is None:
        return Allowance(
            paths=None,
            warnings=("pyyaml is not installed; the access manifest was ignored",),
        )

    manifest = load(install, profile)
    if manifest is None:
        return Allowance(paths=None)

    warnings: list[str] = []
    granted = [normalise(item) for item in manifest.granted]
    granted = [item for item in granted if item]

    verified = False
    if granted and _vault_in_play(install):
        admin_key, problem = _trusted_admin_key(install)
        if admin_key is not None:
            verified = manifest.verify(admin_key)
            if not verified:
                problem = (
                    f"grants for '{profile}' are unsigned or altered; ignoring them "
                    f"(re-sign with: drave admin sign {profile})"
                )
            else:
                _pin_on_first_use(install)
        if not verified:
            warnings.append(problem or f"grants for '{profile}' could not be checked")
            granted = []

    owned = [item for item in (normalise(x) for x in manifest.owned) if item]

    ordered: list[str] = []
    for item in [*granted, *owned]:
        if item not in ordered:
            ordered.append(item)

    return Allowance(
        paths=tuple(ordered), warnings=tuple(warnings), grants_verified=verified
    )


# ---------------------------------------------------------------------------
# "Files I created stay mine"
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class OwnershipUpdate:
    added: tuple[str, ...] = ()
    baseline_recorded: int | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added) or self.baseline_recorded is not None


def refresh_owned(install: Install, profile: str) -> OwnershipUpdate:
    """Record top-level entries *created on this machine* since setup.

    "Owned" must mean "this machine made it", not "this machine can see it" —
    those are very different. A machine may hold entries it was never granted:
    pre-existing data, another profile's folders, anything left on disk. If we
    simply claimed every unlisted name, the first sync would hand each machine
    ownership of everything present and quietly defeat the manifest.

    So the first call takes a **baseline**: it records what already exists
    without claiming any of it. Only names appearing after that are added. Items
    pulled from the remote are unaffected — they arrived through the filter, so
    they are already granted or owned.

    Only top-level names are tracked; listing every file would make the manifest
    unreadable and rewrite it on every push.
    """
    if yaml is None or not profile or not is_profile_name(profile):
        return OwnershipUpdate()

    manifest = load(install, profile) or Manifest(profile=profile)

    try:
        entries = sorted(
            entry.name + ("/" if entry.is_dir() else "")
            for entry in install.root.iterdir()
            if entry.name not in UNOWNABLE and not entry.name.startswith(".")
        )
    except OSError:
        return OwnershipUpdate()

    bare = [name.rstrip("/") for name in entries]

    if not manifest.baseline_taken:
        manifest.baseline = bare
        manifest.baseline_taken = True
        manifest.machine_id = machine_id()
        save(install, manifest)
        return OwnershipUpdate(baseline_recorded=len(bare))

    known = {normalise(item).split("/")[0] for item in [*manifest.granted, *manifest.owned]}
    known |= set(manifest.baseline)

    added = [entry for entry in entries if entry.rstrip("/") not in known]
    if not added:
        return OwnershipUpdate()

    manifest.owned = sorted({*manifest.owned, *added})
    manifest.machine_id = machine_id()
    save(install, manifest)
    return OwnershipUpdate(added=tuple(added))


# ---------------------------------------------------------------------------
# Admin edits
# ---------------------------------------------------------------------------
def grant(install: Install, profile: str, paths: list[str]) -> Manifest:
    """Widen a profile's grants. Invalidates the signature."""
    return _edit_grants(install, profile, paths, add=True)


def revoke(install: Install, profile: str, paths: list[str]) -> Manifest:
    """Narrow a profile's grants. Invalidates the signature."""
    return _edit_grants(install, profile, paths, add=False)


def _edit_grants(install: Install, profile: str, paths: list[str], *, add: bool) -> Manifest:
    require_yaml()
    if not profile:
        raise UsageError("no profile given, and none is set in settings.json.")
    cleaned = {normalise(p) for p in paths if normalise(p)}
    if not cleaned:
        raise UsageError("no usable paths given.")

    manifest = load(install, profile) or Manifest(profile=profile)
    current = set(manifest.granted)
    manifest.granted = sorted(current | cleaned if add else current - cleaned)
    # Any edit to `granted` breaks the signature by construction. Blanking it is
    # honest: the alternative is leaving a signature that no longer matches,
    # which verification would reject anyway but far less clearly.
    manifest.signature = ""
    save(install, manifest)
    return manifest
