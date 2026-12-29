# Security policy

Drave handles encryption keys and backup data, so security reports get priority
over everything else.

## Reporting a vulnerability

**Please do not open a public issue** for anything that could let someone read data
they should not, forge a signature, or bypass the encryption boundary.

Use GitHub's private vulnerability reporting: **Security → Report a vulnerability**
on this repository. That creates a private advisory only maintainers can see.

Please include:

- what an attacker gains, and what access they need to start
- the affected version (`drave --version`) and platform
- a reproduction, or the reasoning if it is a design flaw rather than a bug

You can expect an acknowledgement within 7 days and an assessment within 30. If a
fix is warranted we will agree a disclosure timeline with you, and credit you in
the advisory and `CHANGELOG.md` unless you would rather not be named.

## Scope

**In scope** — anything that breaks a claim in
[docs/security-model.md](docs/security-model.md):

- reading vault contents without the corresponding key
- forging a policy or manifest signature that verifies
- unencrypted key material (`admin.key`, `admin.keystore`, the session file, the
  revision password) reaching the remote or any transfer
- a plaintext staging path or session file reaching the remote
- a transfer that deletes data on either side
- a path-traversal or injection issue in exclude generation, restore, or the
  scheduler backends
- an audit-chain break that verification does not detect

**Out of scope** — these are documented limits, not bugs. Please read
[docs/security-model.md](docs/security-model.md#threats-it-does-not-address)
before reporting:

- revocation not being retroactive (rotation is the documented remedy)
- `secure_wipe` not guaranteeing erasure on SSDs or copy-on-write filesystems
- truncating the *end* of the audit log leaving a self-consistent prefix
- a compromised machine while the vault is unlocked
- the access manifest being bypassable locally — it is a transfer filter, not a
  permission boundary, and says so
- a malicious admin, who holds every key by design
- password loss being unrecoverable
- vulnerabilities in rclone or restic themselves (report those upstream)

## Supported versions

Drave is pre-1.0. Fixes land on `main` first and are not backported; install the latest
commit.

## Handling secrets in reports

Never include a real repository password, admin key, keybundle or OAuth token.
Reproductions should use freshly generated throwaway keys.
