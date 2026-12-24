---
name: verify
description: Decide which garagebooks checks and tests to run for a change, run them, and report the results. Use before pushing or opening a pull request, after fixing a failure, after merging main into a branch, or when asked to verify, test or check a change.
---

Run what the change needs, not every suite. CI is the gate for the full runs (`docs/workflow.md` lists its jobs);
this machine is for finding a problem before a push. `CLAUDE.md` still applies.

## 1. Always

- `.venv/bin/ruff check .` and `.venv/bin/vulture` (the Stop hook runs these too).
- The test files the change touches: `make test FILES=tests/test_x.py`; after a failure, `make test-failed`.
- A new test was run and seen to fail before the fix. The pull request says so.

## 2. Only when the change needs it

| The change touches | Also run |
|---|---|
| Something across the app: `schema.sql`, `conftest.py`, `create_app` | The whole suite once: `.venv/bin/python -m pytest -q -n auto` |
| A route, template or form | `make test-e2e` (`FILES=tests/e2e/test_pages.py` for one file) |
| The Grafana dashboard, reminders, FBT or after-tax panels | `make up`, then `make test-browser ONLY=<step text>` |
| OneDrive or Outlook | `make onedrive-link`, then `make test-browser ONEDRIVE=1` (see `CLAUDE.md`, "Working in a worktree") |
| The claims connector | `make up`, then `make test-browser ONLY=<step text>`, on the stand-in connector |
| A screen the docs show | Add or keep its row in `SHOTS`; never edit `docs/images/` (`make release-prep` makes them) |
| Nothing the browser suites cover | No browser run |

Never run a whole suite twice for one change: CI runs every pytest job on each push. The full stack browser suite
runs on the main stack after a batch of merges (the `test-stack` skill), not for one pull request. Runs on this
host are queued one at a time and capped in CPU and memory by `scripts/dev.sh`.

## 3. After a failure

- Browser steps: fix, then `make test-browser FAILED=1`, which reruns only the steps that failed. A step that fails
  once and passes on the rerun with no change is load or timing: say so in the pull request and don't chase it.
- After merging `main` into a branch: if only docs conflicted, run nothing (CI checks the merge); if code
  conflicted, run the tests of the files involved.

## 4. Report

List each command run and its result (passed, or the failing test names with the first error line). Say what was
not run and why (for example, "no browser steps: touches no screen").
