# garagebooks

Expense tracking and total cost of ownership for TeslaMate: a Flask UI
(`garagebooks/`), an `garagebooks` schema in the TeslaMate database (`db/`), and a
Grafana dashboard (`grafana/`). See README.md and `docs/`, the documentation site.

## Rules

- This is a public repository. Nothing specific to one installation goes in a
  tracked file: no hostnames, IPs, personal data or real invoices. Local settings
  belong in `dev.env` or `CLAUDE.local.md` (both gitignored).
- Never write to a real TeslaMate database while developing. The dev stack has its
  own test database; `make` (`scripts/dev.sh`) only ever reads from TeslaMate.
- Test data is invented. When a real invoice, policy, registration notice or lease form shows how a document
  is laid out, copy its layout and labels only: never its file name, plate, VIN, invoice, policy, account or
  customer numbers, ABN, ACN or licence numbers, names, addresses, dates or amounts. Use invented values in the
  same format (ABC123, ABN 11 111 111 111, INV12345, Example Tyres Pty Ltd, round amounts). This applies to
  tests, fixtures, sample data, docs and commit messages.
- Location history stays out of the test database. the dev stack blanks latitude,
  longitude and elevation; don't copy more of `positions` without blanking them.
- The app has no login, so it must only ever be published behind forward-auth.
- TeslaMate is optional. Nothing queries its tables except `garagebooks/sources.py`: a feature asks
  there and handles "no answer" (never a zero standing in for it). No foreign key points at its tables,
  and the suite must pass both ways (`make test-plain` is the plain run).
- The app connects as TeslaMate's own database user and creates its `garagebooks` schema itself
  on start (`garagebooks/schema.sql`, idempotent, no setup scripts). It must only ever touch
  `garagebooks.*` and read `cars`, `positions` and `charging_processes`, with one exception: the Tesla invoice sync (`tesla.py`)
  may set `charging_processes.cost` of a charge it matched, never any other column or table, and not at all while the
  Tesla invoices page's "Set the cost in TeslaMate" is off. `scripts/provision-db.sh`
  and `db/grants.sql` are the optional least-privilege path (`SKIP_MIGRATE=1`): keep them working.
- Invoice files on disk go through `garagebooks/storage.py` (`LocalFolder`), which keeps every path inside
  `INVOICES_DIR`. Never open a path built from a request any other way, never create `INVOICES_DIR`
  itself, and never overwrite or delete a file there. While a car uses it, a folder without its
  `.garagebooks` marker is an unmounted share: read and write nothing in it.
- No TeslaMate schema or code is committed (TeslaMate is AGPL-3.0, this repository MIT). Tests and the dev stack
  get its tables by running the real `teslamate/teslamate` image's migrations; never add a copy of its DDL.
- Reuse before you build: a page that shows what another page shows renders that page's partial and query
  (the expense list is `_expense_list.html` built by `list_context()`), and the shared code gains the feature, so
  both places have it. Never copy a list, filter or table into a second template. See "Reuse before you build"
  in `docs/development.md`.
- Write the failing test first, then the fix. Australian English in docs and UI.
- Linter findings: fix the code if a small change removes the finding (a clearer name, say). If it's
  a reviewed exception, excuse that one line and give the reason: `# nosec B603 - why` or
  `# noqa: B023 - why`; in a Dockerfile, `# hadolint ignore=DL3008` directly above the instruction with
  the reason on the comment line before it. Don't add project-wide ignores for this: they'd also hide
  future findings.
- Docs change with the code: a pull request that changes what a user or installer sees updates `docs/`.
  A new or visibly changed screen also gets a screenshot marker in the page it belongs on (see
  "Documentation and screenshots" in `docs/development.md`). Never publish a screenshot from the dev
  stack: it holds real cars and charging costs. The docs site is public too.

## Standards for every change

- **Reuse the shared modules.** Look for the helper before writing one; a second copy of a route, query or form
  handler becomes one shared function. Route groups live in their own modules (not one giant `create_app`),
  and a function that trips ruff's complexity rules (C901, PLR0912, PLR0915) is split, never excused.
- **Settings pages** are listed in `garagebooks/settings_nav.py` and extend `settings_base.html` (fill
  `block settings`), which gives them the sidebar. A new one never edits `base.html`. Its Save writes only its own
  fields (`db.save_settings(conn, field=value)`).
- **No dead code.** `vulture` (config in `pyproject.toml`, exceptions in `vulture_whitelist.py` with a reason)
  and `ruff check .` must be clean before a push.
- **Meaningful, parameterised tests.** Cases that differ only by input are one `@pytest.mark.parametrize`
  with readable ids. Each test asserts the business effect (the row, the figure, the refusal), not just
  a status code, and covers edge and failure states. Don't add a test for framework behaviour. Coverage is
  branch coverage (`--cov`, floor in `pyproject.toml`); run with `-n auto`.
- **Routes and UI changes update `tests/e2e/` and `docs/images/`.** A new or changed route or screen gets a row
  in `tests/e2e/test_pages.py` (and a workflow in `test_workflows.py` if it changes data), invented data in
  `tests/e2e/seed.py` if it needs some, and, if the docs show it, a row in `SHOTS` in
  `tests/e2e/test_screenshots.py` and a reference in `docs/`. The browser fails a test on any console error,
  page exception or HTTP 5xx. Never edit `docs/images/` by hand for these pages: the *Docs screenshots*
  workflow retakes them on `main`. Run `.venv/bin/python -m pytest -m e2e tests/e2e -q -n 3`
  (`TEST_TESLAMATE=0` as CI does).

## Commands

```bash
make help                        # every target, with a line each
make test                        # pytest; needs docker, starts a throwaway Postgres (FILES=tests/test_x.py)
make up                          # dev stack; also refresh, reset, down, logs, sample-expenses
make codeql                      # CodeQL as in CI; `make codeql-setup` first, once
make test-e2e                    # Playwright e2e suite, no stack; also what CI runs
make test-browser                # Playwright against the dev stack; ONLY=text for one area; screenshots in .dev/screenshots
make docs                        # docs preview; needs requirements-docs.txt
```

`Makefile` is the front door to all of it; `scripts/dev.sh` is the engine behind the stack targets, and you
don't call it directly. Options are variables (`make up IMAGE=<ref>`, `make test-browser FAILED=1 ONLY=header
ONEDRIVE=1`, `make prune DRY_RUN=1`); a new `dev.sh` command gets a target in the same change.


First-time setup: `python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`.

Test a change as "Tests" below says (CI is the full pytest run), and look at the screenshots
after any UI or dashboard change.

## Working in a worktree

Parallel sessions each get a git worktree under `.claude/worktrees/<name>/`, and
`make` (through `scripts/dev.sh`) gives each worktree its own dev stack and test database at
`/garagebooks-dev/<name>/`, so you never test another session's code.

1. Start with `make setup` (creates `.venv`), then `make up`.
   `make info` shows this checkout's stack, path and ports.
2. One feature or fix per worktree, branched from `origin/main`. Commit on its branch, push it, and open a
   pull request into `main` (`gh pr create --base main`) so CI runs. Merging and releasing happen from
   the main checkout.
3. Anything touching OneDrive needs a real-account run before it's done, and you run it yourself, without
   asking: `make onedrive-link`, then `make test-browser ONEDRIVE=1`. The link loads a saved sign-in from a private file outside
   the repository (`onedrive-save` writes it; `ONEDRIVE_DEV_FILE` moves it) and points this stack at the
   `/Expenses test` folder. Never commit that file, and never point a test at a folder holding real invoices.
4. When the branch is merged or abandoned, run `make destroy` before the
   worktree is removed. `make list` shows every dev stack still running, and
   `make prune` destroys those of merged branches and removed worktrees
   (`make auto-prune-on` runs it hourly). Take a stack `down` while its branch waits for review:
   a host running many stacks at once runs out of memory.
   Each stack creates a Docker network, and Docker's default address pool runs into
   `192.168.0.0/16` once enough exist. A leftover bridge there, even a stopped one,
   hijacks routing to that whole range (VPN clients and other LANs use it). Never pin a
   `subnet:` in `192.168.0.0/16`, `10.0.0.0/8` or `100.64.0.0/10`, and after `make up`
   check `ip route | grep 192.168` prints nothing.

## Releasing

A `v*` tag publishes the image to ghcr.io. Test with a candidate tag first, by digest:
`make up IMAGE=<ref>`, then `make test-browser`. Pin
production to the digest that passed. Version numbering and the
candidate-to-stable steps are in RELEASING.md.

## Branches

- `main` is the default branch: where pull requests merge (`gh pr create` targets it), what releases are tagged on
  (RELEASING.md), and what the main checkout and its dev stack (`/garagebooks-dev/`) run: that is the stack the
  owner tests on (Microsoft sign-in is registered for its address only). A worktree's stack is for its own branch.
- A fix found while testing `main` gets its own branch from `origin/main` and a pull request into `main`.
  Never push to `main` directly.
- A pull request is merged once CI is green and the browser steps it touches have passed (see Tests); the
  full stack browser suite runs on the main stack after a batch of merges. Retarget a stacked pull request to
  `main` when its base merges.

## Several branches at once

Parallel work (sub-agents, stacked pull requests) collides in the same few files. To keep merges small:

- Put new schema in one contiguous block, appended at the end of `schema.sql` (or after the block it
  depends on). Never reformat existing lines. Add view columns at the end only.
- Dashboard panel ids are unique across the file. Before adding a panel, list the ids on `main` and the
  open branches (`git grep '"id":' origin/<branch> -- grafana`), and take the next free number. Add new
  panels as a row below existing ones, and don't move existing panels.
- A changelog entry is its own file in `changelog.d/` (`+<topic>.<type>.md`, see its README). Never edit
  `CHANGELOG.md` outside a release (`make changelog VERSION=...`).
- A branch that depends on another is stacked on it (`gh pr create --base <that branch>`), says so at
  the top of its pull request, and is retargeted to `main` when the base merges.
- Give each `gh pr create` its own body file (`--body-file`) with a unique name: `/tmp/pr_body.md` is
  shared between sessions, and one session's text ended up in another's pull request.
- To try branches together, merge their pull requests into `main`. Don't make `integration/*` branches:
  fixes made on one never reached a pull request.

## Tests

- Failing test first means it was run and seen to fail. Say so in the pull request. Writing tests
  and code together doesn't count.
- Don't run a whole suite twice for one change. CI runs the full pytest suite on every push, three ways
  (with TeslaMate and `--cov`, `TEST_TESLAMATE=0`, and on the recorded TeslaMate schema): it is the gate for
  pytest. Locally, run the test files your change touches (`make test FILES=tests/test_x.py`), then `make test-failed`
  after a failure. Run a whole pytest suite locally only for a change that reaches across the app (schema,
  `conftest.py`, `create_app`).
- Two browser suites, so each pull request runs only what it needs (a full run of the stack suite is heavy:
  a stack, a Grafana and Chromium, and several sessions at once exhaust the host):
  - `tests/e2e/` (`make test-e2e`, no stack) covers every primary page and the add, edit, delete, filter, car,
    reminder and history workflows. CI runs it on every push, so it is the gate for those; locally run it for a
    change to a route, template or form (`FILES=tests/e2e/test_pages.py` for one file).
  - `tests/browser/` (`make up`, then `make test-browser`) drives a running stack and covers what e2e can't:
    the Grafana dashboard (and the reminders, FBT and after-tax steps that check its panels), OneDrive and
    Outlook (`ONEDRIVE=1`), and the claims connector. Everything else it once held (layout, calculators, drag,
    uploads, the lease, FBT, aCar and Tesla pages, forms) is in `tests/e2e/`. It isn't in CI.
    A pull request runs only the steps for what it touches (`ONLY=TEXT` runs the steps whose name contains
    TEXT, and may be given for each area), and none when it touches nothing they cover. The whole suite runs
    once, on the main stack, after a batch of merges and before a release (the `test-stack` skill). Runs are
    queued one at a time on the host and capped in CPU and memory by `scripts/dev.sh`.
  - When steps fail, fix them and run `make test-browser FAILED=1`, which reruns only the steps that failed.
    Never rerun the whole suite for one failure. A step that fails once and passes on `--failed` with no
    change is load or timing: say so in the pull request and don't chase it.
- After merging `main` into a branch, rerun nothing locally if only docs conflicted: CI
  checks the merge. If code conflicted, run the tests of the files involved.
- Browser tests: select within one form (`form[action$="/readings"] input[name=date]`), not
  `.car input[name=date]`, because a card holds several forms. Clean up what a test adds in a
  `finally`, and make the clean-up sweep what an aborted earlier run left. Grafana only draws panels in
  view, so keep the dashboard test's viewport tall enough for the whole dashboard.
- A new panel, view or page is not done until a test runs its SQL or renders it with TeslaMate
  present, absent, and held back.
- A test that inserts into a shared table must undo it in `finally`, or in the `admin` fixture. One
  leftover row fails other tests far from the cause.

## Delegating to sub-agents

- Brief each agent with the files to read first, the rules it must follow (this file), the exact checks
  to run and report, and the branch and pull request base to use. Self-contained items go to cheaper
  models. Anything the rest is built on (a schema or interface change) is done by the main session.
- An agent's report is a claim: review the diff of anything the rest builds on.
- Screenshots in the docs come from `make demo-screenshots`, never the dev stack. Agents can
  only add the markers, so list the outstanding ones in the final report.
