# Contributing

Thanks for considering it. Drave is a backup tool, so the bar for "does this risk
someone's data?" is higher than usual — most of what follows is about that.

## Setup

```bash
git clone https://github.com/Abhi867/drave
cd drave
pip install -e ".[dev]"

pytest              # no rclone or restic needed
ruff check .
mypy
```

The suite runs without either external tool and without touching a real Drave
root, so a fresh clone is immediately testable.

## Licensing

Drave is released under the [MIT License](LICENSE). By opening a pull request you
agree that your contribution is licensed under the same terms.

## Before you start

- **Bug fix?** Open a PR. A failing test in the same commit is the clearest
  possible description.
- **New feature or a behaviour change?** Open an issue first. Drave's value comes
  from a small set of guarantees, and the useful conversation is usually about
  whether a feature can be added *without weakening one*.
- **Anything touching `vault/` or the transfer flags?** Please describe the threat
  model or safety implication in the PR. Reviewers will ask.

## The guarantees

These are the product. A change that breaks one is a different tool, not a new
version of this one:

1. **No transfer deletes anything.** `rclone copy`, never `rclone sync`.
2. **Overwritten files are recoverable** via `--backup-dir`.
3. **`sync` pulls before it pushes.**
4. **A malformed settings file cannot stop a backup.**
5. **A machine with no key cannot read a vaulted folder.**
6. **Grant signatures fail closed** — unsigned means no grants, never all grants.
7. **The scheduled run never prompts and never fails for a normal condition.**

Each is pinned by a test. If your change makes one of those tests fail, that is the
test doing its job.

## Code conventions

The existing code is the specification, but the load-bearing ones:

- **Nothing below the CLI calls `sys.exit`.** Raise a `DraveError` subclass;
  `cli.main` is the only place that catches and exits. Attach a `hint=` saying what
  the user should *do*.
- **No new module-level configuration.** Settings are a dataclass passed in, not
  globals read at import.
- **External commands go through `processes.Runner`.** Never call `subprocess`
  directly from a command module — that is what makes it testable.
- **No bare `except Exception`** to paper over a fail-open path. Make the function
  total and return warnings, as `manifest.load` does. Where a broad catch is
  genuinely right, add `# noqa: BLE001` with the reason.
- **Type-annotate everything.** `mypy` runs with `disallow_untyped_defs`.
- **Comments explain *why*.** The what is in the code. If a line looks odd and is
  correct, say why it is correct — most comments in this repo exist because someone
  would otherwise "fix" the line.

## Tests

- Use the `install`, `root`, `runner` and `console` fixtures; do not construct real
  roots or spawn real processes.
- Assert on the argv the code *would* have run — `FakeRunner` records argv,
  environment and stdin.
- Name the test after the behaviour, not the function:
  `test_forged_grants_are_ignored_when_an_admin_key_exists`, not `test_allowance_2`.
- When you fix a bug, the test's docstring should say what the bug was. Several
  existing tests are regression markers for exactly that reason.

## Commits and PRs

- Present tense, imperative: "Fix filter narrowing when scope is disjoint".
- One logical change per PR.
- Update `CHANGELOG.md` under the newest (unreleased) version for anything user-visible.
- CI must be green: pytest on Windows/macOS/Linux across Python 3.12–3.14, plus
  ruff and mypy.

## Docs

- `README.md` — what it does and how to use it.
- `docs/architecture.md` — how it is built and why. Update this when you change a
  decision, not just the code.
- `docs/security-model.md` — what is and is not protected. **If you add a
  limitation, document it here.** Overselling is worse than a missing feature.
