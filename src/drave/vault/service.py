"""Vault operations: unlock, lock, and the admin commands.

This is the orchestration layer. It holds no cryptography and no file formats —
those live in :mod:`~drave.vault.crypto`, :mod:`~drave.vault.policy`,
:mod:`~drave.vault.keys`, :mod:`~drave.vault.store` and
:mod:`~drave.vault.audit` — and its job is to sequence them correctly.

The sequencing is where the risk actually is. Two examples that shape the code:

* **Lock must re-encrypt before it wipes.** Wiping first would discard the
  session's changes with no way back.
* **Lock re-authenticates.** The session file deliberately does not store DEKs,
  so locking prompts for the password again. That is a real cost in convenience
  and it is the right trade: a session file holding live keys would mean an
  unlocked vault is one readable file away from being a permanently open one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from drave import trust
from drave.console import Console
from drave.console import console as default_console
from drave.errors import (
    AuthenticationError,
    ConfigurationError,
    DraveError,
    UsageError,
    VaultStateError,
)
from drave.fsutil import make_private_dir, secure_wipe, write_private
from drave.layout import VAULT_DIR, Install
from drave.names import folder_name, profile_name
from drave.processes import Runner, SubprocessRunner, require_tool
from drave.vault import crypto, keys
from drave.vault import policy as policy_module
from drave.vault.audit import AuditTrail
from drave.vault.keys import GrantedFolder
from drave.vault.layout import VaultPaths
from drave.vault.store import FolderVault

VALID_MODES = ("ro", "rw")


@dataclass(frozen=True)
class Session:
    """What is currently unlocked."""

    profile: str
    folders: tuple[str, ...]
    modes: dict[str, str]

    def to_dict(self) -> dict:
        return {"profile": self.profile, "folders": list(self.folders), "modes": self.modes}

    @classmethod
    def from_dict(cls, data: dict) -> Session:
        return cls(
            profile=str(data.get("profile", "")),
            folders=tuple(str(f) for f in data.get("folders") or []),
            modes={str(k): str(v) for k, v in (data.get("modes") or {}).items()},
        )


@dataclass
class VaultService:
    """Everything ``drave unlock`` / ``lock`` / ``admin`` does."""

    install: Install
    console: Console = field(default_factory=lambda: default_console)
    runner: Runner = field(default_factory=SubprocessRunner)

    # -- plumbing ----------------------------------------------------------
    @property
    def paths(self) -> VaultPaths:
        return VaultPaths(self.install.vault_dir, pin=self.install.admin_pin_path)

    @property
    def audit(self) -> AuditTrail:
        return AuditTrail(self.paths.audit_dir)

    def _vault(
        self, folder: str, dek: str, policy: policy_module.Policy | None = None
    ) -> FolderVault:
        """*folder*'s current repository, which a rotation may have moved."""
        entry = policy.folders.get(folder) if policy is not None else None
        return FolderVault(self.paths.repository(folder, entry), dek, runner=self.runner)

    def _load_policy(self) -> policy_module.Policy:
        return policy_module.load(self.paths)

    def _resolve_profile(self, policy: policy_module.Policy, explicit: str | None) -> str:
        """Work out which profile to authenticate as.

        Order: what was asked for, then what this machine declares in its
        settings, then a hostname hint, then ask. Every step of that is a
        *selector* — the password decides whether it opens.
        """
        if explicit:
            return profile_name(explicit)
        if self.install.settings.profile:
            self.console.detail(
                f"this machine is configured as profile '{self.install.settings.profile}'"
            )
            return self.install.settings.profile
        import platform

        guessed = policy.profile_for_hostname(platform.node() or "")
        if guessed:
            self.console.detail(f"this machine matches profile '{guessed}'")
            return guessed
        answer = input("Profile name: ").strip()
        if not answer:
            raise UsageError("no profile given.")
        return answer

    def _authenticate(
        self, policy: policy_module.Policy, profile: str | None
    ) -> tuple[str, bytes, dict[str, GrantedFolder]]:
        name = self._resolve_profile(policy, profile)
        if name not in policy.profiles:
            self.audit.record("AUTH_FAIL", profile=name, reason="unknown_profile")
            raise ConfigurationError(f"unknown profile: {name}")
        try:
            profile_key, bundle = keys.authenticate_profile(self.paths, policy, name)
        except AuthenticationError:
            self.audit.record("AUTH_FAIL", profile=name, reason="bad_password")
            raise
        self.audit.record("AUTH_OK", profile=name)
        return name, profile_key, bundle

    # -- session -----------------------------------------------------------
    def current_session(self) -> Session | None:
        if not self.paths.session.is_file():
            return None
        try:
            return Session.from_dict(json.loads(self.paths.session.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            # A corrupt session file must not wedge the vault permanently; the
            # caller treats this as "unlocked, details unknown".
            return Session(profile="unknown", folders=(), modes={})

    def _write_session(self, session: Session) -> None:
        write_private(self.paths.session, json.dumps(session.to_dict(), indent=2))

    # -- user commands -----------------------------------------------------
    def status(self) -> None:
        if not self.paths.exists():
            self.console.warn(f"no vault at {self.paths.root}")
            self.console.detail("Create one with: drave admin init")
            return
        policy = self._load_policy()
        self.console.plain(f"Vault root : {self.paths.root}")
        self.console.plain(f"Folders    : {len(policy.folders)}")
        self.console.plain(f"Profiles   : {', '.join(sorted(policy.profiles)) or '(none)'}")
        session = self.current_session()
        if session is None:
            self.console.plain("State      : locked (every folder is ciphertext)")
        else:
            opened = ", ".join(session.folders) or "(none)"
            self.console.ok(f"State      : UNLOCKED as {session.profile} -> {opened}")

    def list_folders(self, profile: str | None = None) -> None:
        policy = self._load_policy()
        name, _key, bundle = self._authenticate(policy, profile)
        self.console.plain(f"\nFolders '{name}' may open:")
        if not bundle:
            self.console.plain("  (none granted)")
            return
        for folder, grant in sorted(bundle.items()):
            self.console.plain(f"  {grant.mode:3}  /{folder}")

    def unlock(self, profile: str | None = None) -> None:
        require_tool("restic")
        policy = self._load_policy()
        if self.paths.session.is_file():
            raise VaultStateError("already unlocked.", hint="Run 'drave lock' first.")

        name, _key, bundle = self._authenticate(policy, profile)
        if not bundle:
            self.console.warn(f"profile '{name}' has no granted folders; nothing to unlock.")
            return

        # Private from the start: what lands in here is plaintext.
        make_private_dir(self.paths.unlocked_dir)
        opened: list[str] = []
        try:
            for folder, grant in sorted(bundle.items()):
                vault = self._vault(folder, grant.dek, policy)
                if not vault.exists:
                    self.console.warn(f"the vault for /{folder} is missing here; skipping.")
                    continue
                self.console.step(f"unlocking /{folder} ({grant.mode})")
                destination = self.paths.unlocked_dir / folder
                if not vault.extract(destination):
                    # No snapshot yet: present an empty folder rather than nothing.
                    destination.mkdir(parents=True, exist_ok=True)
                opened.append(folder)
                self.audit.record("ACCESS", profile=name, folder=folder, mode=grant.mode)
        except BaseException:
            # Nothing has been edited yet, so the half-made working copy is safe
            # to drop, and leaving it would be plaintext with no session to lock.
            secure_wipe(self.paths.unlocked_dir)
            raise

        self._write_session(
            Session(
                profile=name,
                folders=tuple(opened),
                modes={folder: bundle[folder].mode for folder in opened},
            )
        )
        self.console.ok(f"\nUnlocked {len(opened)} folder(s) under {self.paths.unlocked_dir}")
        self.console.warn("plaintext is on disk while unlocked -- run 'drave lock' when done.")

    def lock(self, profile: str | None = None) -> None:
        policy = self._load_policy()
        session = self.current_session()
        if session is None:
            self.console.warn("already locked.")
            return

        name, _key, bundle = self._authenticate(policy, profile or session.profile)

        for folder in session.folders:
            source = self.paths.unlocked_dir / folder
            if not source.is_dir():
                continue
            mode = session.modes.get(folder, "ro")
            grant = bundle.get(folder)
            if grant is None:
                self.console.warn(f"/{folder} is no longer granted; discarding changes.")
                continue
            if mode == "rw":
                self.console.step(f"re-encrypting /{folder}")
                try:
                    self._vault(folder, grant.dek, policy).store(source)
                except DraveError as exc:
                    raise VaultStateError(
                        f"could not re-encrypt /{folder}, so nothing was wiped: {exc}",
                        hint=f"Your edits are still in {self.paths.unlocked_dir}. "
                        "Fix the problem and run 'drave lock' again.",
                    ) from exc
                self.audit.record("WRITE", profile=name, folder=folder)
            else:
                self.console.detail(f"/{folder} is read-only -- discarding changes")

        self.console.step("wiping the plaintext working copy")
        secure_wipe(self.paths.unlocked_dir)
        self.paths.session.unlink(missing_ok=True)
        self.audit.record("LOCK", profile=name)
        self.console.ok("Locked. Every folder is encrypted again.")

    def show_audit(self, count: int = 20) -> None:
        records = self.audit.tail(count)
        if not records:
            self.console.warn("no audit entries yet.")
            return
        for record in records:
            extra = " ".join(
                f"{k}={v}"
                for k, v in sorted(record.items())
                if k not in ("timestamp", "event", "previous", "host")
            )
            stamp = record.get("timestamp", "?")
            event = record.get("event", "?")
            self.console.plain(f"{stamp}  {event:10}  {extra}")

    def verify(self) -> None:
        policy = self._load_policy()  # raises unless the signature is valid
        self.console.ok("policy signature: valid")
        self.console.detail(
            "admin key fingerprint: "
            + trust.fingerprint(self.paths.admin_public_key.read_text(encoding="utf-8"))
        )
        self.console.detail("Compare it with the admin machine's; it must be the same.")
        count = self.audit.verify()
        self.console.ok(f"audit chain: intact ({count} entries)")
        self.console.detail(
            f"{len(policy.folders)} folder(s), {len(policy.profiles)} profile(s)"
        )

    # -- admin commands ----------------------------------------------------
    def admin_init(self) -> None:
        if self.paths.exists():
            raise VaultStateError(f"a vault already exists at {self.paths.root}.")
        require_tool("restic")
        self.paths.ensure_skeleton()

        password = keys.prompt_new_password("the vault admin")
        session = keys.create_admin_identity(self.paths, password)
        policy = policy_module.Policy(drive_id=crypto.new_drive_id())
        policy_module.save_signed(self.paths, policy, session.private_key)
        if self.paths.pin is not None:
            # The admin machine trusts the key it just made, from the start.
            self.paths.pin.unlink(missing_ok=True)
            trust.check(self.paths.pin, self.paths.admin_public_key.read_text(encoding="utf-8"))
        self.audit.record("VAULT_INIT")

        self.console.ok(f"Vault initialised at {self.paths.root}")
        self.console.warn(
            "back up the admin password -- it is the root of trust and cannot be recovered."
        )

    def _open_admin(self) -> tuple[policy_module.Policy, keys.AdminSession]:
        policy = self._load_policy()
        return policy, keys.open_admin_identity(self.paths)

    def _commit(
        self, policy: policy_module.Policy, admin: keys.AdminSession
    ) -> None:
        """Persist keystore and policy together.

        Keystore first: a keystore holding a DEK that the policy does not mention
        is harmless, while a policy naming a folder whose DEK was never saved is
        an unopenable folder.
        """
        keys.save_keystore(self.paths, admin.key, admin.keystore)
        policy_module.save_signed(self.paths, policy, admin.private_key)

    def admin_add_folder(self, name: str, import_from: Path | None = None) -> None:
        require_tool("restic")
        folder = folder_name(name)
        policy, admin = self._open_admin()
        if folder in policy.folders:
            raise UsageError(f"folder already exists: {folder}")

        dek = crypto.new_data_key()
        vault = self._vault(folder, dek)
        vault.initialise()
        if import_from is not None:
            if not import_from.is_dir():
                raise UsageError(f"import directory not found: {import_from}")
            vault.store(import_from.resolve())

        admin.keystore[folder] = dek
        policy.folders[folder] = {
            "vault": self.paths.vault_for(folder).relative_to(self.paths.root).as_posix()
        }
        self._commit(policy, admin)
        self.audit.record("ADD_FOLDER", folder=folder)
        self.console.ok(f"Folder vault '{folder}' created.")

    def admin_add_profile(self, name: str, device_hint: str | None = None) -> None:
        name = profile_name(name)
        policy, admin = self._open_admin()
        if name in policy.profiles:
            raise UsageError(f"profile already exists: {name}")

        password = keys.prompt_new_password(f"profile '{name}'")
        salt = crypto.new_salt()
        profile_key = crypto.derive_key(password, salt)
        hint = device_hint if device_hint is not None else input(
            "Device hint (that machine's hostname, optional): "
        ).strip()

        policy.profiles[name] = policy_module.ProfileRecord(
            salt=crypto.encode(salt),
            verifier=crypto.verifier(profile_key, policy.drive_id),
            device_hint=hint,
        )
        keys.save_keybundle(self.paths, name, profile_key, {})
        self._commit(policy, admin)
        self.audit.record("ADD_PROFILE", profile=name)
        self.console.ok(f"Profile '{name}' created.")

    def admin_grant(self, profile: str, folder: str, mode: str = "ro") -> None:
        if mode not in VALID_MODES:
            raise UsageError(f"mode must be one of {', '.join(VALID_MODES)}")
        profile = profile_name(profile)
        folder = folder_name(folder)
        policy, admin = self._open_admin()
        policy.require_profile(profile)
        policy.require_folder(folder)
        if folder not in admin.keystore:
            raise ConfigurationError(
                f"the admin keystore has no key for '{folder}'.",
                hint="The keystore and policy have drifted; restore from a backup.",
            )

        # Re-wrapping the keybundle needs the profile's own password. The admin
        # cannot write into a bundle they cannot open — see the module docstring.
        profile_key, bundle = keys.authenticate_profile(self.paths, policy, profile)
        bundle[folder] = GrantedFolder(dek=admin.keystore[folder], mode=mode)
        keys.save_keybundle(self.paths, profile, profile_key, bundle)

        record = policy.profiles[profile]
        record.access = [e for e in record.access if e.get("path") != f"/{folder}"]
        record.access.append({"path": f"/{folder}", "mode": mode})
        self._commit(policy, admin)
        self.audit.record("GRANT", profile=profile, folder=folder, mode=mode)
        self.console.ok(f"Granted '{profile}' {mode} access to /{folder}.")

    def admin_revoke(self, profile: str, folder: str, *, rotate: bool = False) -> None:
        profile = profile_name(profile)
        folder = folder_name(folder)
        policy, admin = self._open_admin()
        policy.require_profile(profile)

        profile_key, bundle = keys.authenticate_profile(self.paths, policy, profile)
        bundle.pop(folder, None)
        keys.save_keybundle(self.paths, profile, profile_key, bundle)

        record = policy.profiles[profile]
        record.access = [e for e in record.access if e.get("path") != f"/{folder}"]
        self._commit(policy, admin)
        self.audit.record("REVOKE", profile=profile, folder=folder)
        self.console.ok(f"Revoked '{profile}' access to /{folder}.")

        if rotate:
            self.admin_rotate_folder(folder)
        else:
            self.console.warn(
                "the folder key was NOT rotated, so a copy that profile already "
                "decrypted is still readable to them. Use --rotate to re-key the "
                "folder and deny future reads."
            )

    def admin_rotate_folder(self, folder: str) -> None:
        require_tool("restic")
        folder = folder_name(folder)
        policy, admin = self._open_admin()
        entry = policy.require_folder(folder)
        if folder not in admin.keystore:
            raise ConfigurationError(f"the admin keystore has no key for '{folder}'.")

        new_dek = crypto.new_data_key()
        self.console.step(f"re-keying /{folder} (the whole folder is rewritten)")
        old = self._vault(folder, admin.keystore[folder], policy)
        destination = self.paths.new_generation(folder)
        old.rotate(new_dek, destination, scratch=self.paths.unlocked_dir)
        admin.keystore[folder] = new_dek
        entry["vault"] = destination.relative_to(self.paths.root).as_posix()
        # Save the new key and the new location before re-wrapping, which
        # prompts for passwords and can be interrupted. Until both land, the old
        # repository is the only one a saved key opens, so it goes only after.
        self._commit(policy, admin)
        old.discard()

        # Every profile that still holds this folder needs its bundle re-wrapped,
        # which needs that profile's password. A profile whose password is not
        # supplied is left without the new key and told how to fix it, rather
        # than silently keeping a stale one that no longer opens anything.
        stale: dict[str, str] = {}
        for name, record in policy.profiles.items():
            granted = [e for e in record.access if e.get("path") == f"/{folder}"]
            if not granted:
                continue
            self.console.step(f"re-wrapping the key for profile '{name}'")
            try:
                profile_key, bundle = keys.authenticate_profile(self.paths, policy, name)
            except AuthenticationError:
                stale[name] = str(granted[0].get("mode") or "ro")
                continue
            if folder in bundle:
                bundle[folder] = GrantedFolder(dek=new_dek, mode=bundle[folder].mode)
                keys.save_keybundle(self.paths, name, profile_key, bundle)

        self._commit(policy, admin)
        self.audit.record(
            "ROTATE_FOLDER", folder=folder, stale_profiles=list(stale) or None
        )
        self.console.ok(f"Re-keyed /{folder}.")
        # Sync never deletes, so the old repository stays on the remote and comes
        # back on the next pull. It is harmless (nothing points at it any more,
        # and it holds only what the old key could already read), but it is
        # removed only by hand. It is also the only place the folder's earlier
        # versions survive: the rotation carried over the latest state only.
        retired = f"{self.install.settings.remote}/{VAULT_DIR}/vaults/{old.repository_dir.name}"
        self.console.detail(
            "The old copy is still on the remote. After 'drave push', remove it with:"
        )
        self.console.detail(f"  rclone purge {retired}")
        for name, mode in stale.items():
            self.console.warn(
                f"profile '{name}' still holds the old key; re-run "
                f"'drave admin grant {name} {folder} --mode {mode}' with its "
                "password to hand over the new one."
            )

    def admin_sign_manifest(self, profile: str) -> None:
        """Sign a profile's transfer manifest so other machines honour its grants."""
        from drave import manifest as manifest_module

        profile = profile_name(profile)
        _policy, admin = self._open_admin()
        record = manifest_module.load(self.install, profile)
        if record is None:
            raise ConfigurationError(f"no access manifest for '{profile}'.")
        record.sign(admin.private_key)
        path = manifest_module.save(self.install, record)
        self.audit.record("SIGN_MANIFEST", profile=profile)
        self.console.ok(f"Signed the access manifest for '{profile}'.")
        self.console.detail(str(path))
