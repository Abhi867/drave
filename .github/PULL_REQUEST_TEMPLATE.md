## What this changes

<!-- One or two sentences. Link the issue if there is one. -->

## Why

<!-- What problem does this solve? For a bug, what was the incorrect behaviour? -->

## Checklist

- [ ] `pytest` passes
- [ ] `ruff check .` and `mypy` are clean
- [ ] Tests added or updated (a bug fix should include a failing-before test)
- [ ] `CHANGELOG.md` updated under the newest (unreleased) version if user-visible

## Guarantees

Drave's value is a small set of promises. Confirm this change keeps them, or
explain why the change is still right:

- [ ] No transfer can delete data (`rclone copy`, never `sync`)
- [ ] Overwritten files remain recoverable (`--backup-dir`)
- [ ] `sync` still pulls before it pushes
- [ ] A malformed settings file still cannot stop a backup
- [ ] A machine without a key still cannot read a vaulted folder
- [ ] Grant signature checks still fail closed
- [ ] The scheduled run still never prompts

## Security and docs

- [ ] If this touches `vault/`, crypto, or the transfer flags, the PR describes the
      security implication
- [ ] If this adds a limitation, `docs/security-model.md` says so
- [ ] If this changes a design decision, `docs/architecture.md` reflects it
