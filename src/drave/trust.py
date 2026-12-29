"""Pinning the admin public key on each machine.

``admin.pub`` travels with the vault, so anyone holding the storage token could
replace it, re-sign the policy and the manifests with their own key, and every
signature check would pass. Checking a signature only means something if the key
it is checked against came from somewhere the attacker cannot write.

So each machine remembers the key it first saw, in ``.drave/admin.pub.pin``
(never synced), and refuses a different one from then on. That is trust on first
use: it does not protect a machine that joins after the key was already swapped,
which is why ``drave vault verify`` prints the fingerprint for you to compare
with the admin machine.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from drave.errors import IntegrityError


def fingerprint(public_key_text: str) -> str:
    """A short, comparable digest of the admin public key."""
    digest = hashlib.sha256(public_key_text.strip().encode("ascii")).hexdigest()
    return ":".join(digest[i : i + 4] for i in range(0, 32, 4))


def pinned(pin_path: Path) -> str | None:
    """The fingerprint this machine pinned, or ``None`` before the first use."""
    try:
        text = pin_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def check(pin_path: Path, public_key_text: str) -> bool:
    """Accept *public_key_text* if it matches the pin, pinning it on first use.

    Returns whether the key was pinned just now. Raises on a mismatch: a changed
    admin key is either an attack or a deliberate re-initialisation, and only a
    person can tell which.
    """
    seen = fingerprint(public_key_text)
    expected = pinned(pin_path)
    if expected is None:
        pin_path.parent.mkdir(parents=True, exist_ok=True)
        pin_path.write_text(seen + "\n", encoding="utf-8", newline="\n")
        return True
    if expected != seen:
        raise IntegrityError(
            f"the vault's admin key changed (pinned {expected}, found {seen}). "
            "Refusing to trust it.",
            hint=(
                "If you replaced the admin key on purpose, compare the fingerprint "
                "with 'drave vault verify' on the admin machine, then delete "
                f"{pin_path}. Otherwise someone with access to the drive replaced it."
            ),
        )
    return False
