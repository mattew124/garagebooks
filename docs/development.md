# Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements/dev.txt
.venv/bin/python -m pytest -q     # starts a throwaway postgres:19 container
.venv/bin/python -m pytest -q -n auto   # the same, in parallel: about three times faster on four cores
```

With `-n auto` (pytest-xdist) each worker starts its own Postgres container, so tests never share tables. CI and
`scripts/teslamate-compat.sh` use it. A single test is quicker without it, as each worker pays the container's start-up.

The tests let the real TeslaMate image (the release in `garagebooks/compat.py`) create its tables in a
throwaway database, so docker pulls `teslamate/teslamate` the first time. They then start the app so
it creates its own schema, and also cover the optional `scripts/provision-db.sh` role.

TeslaMate is optional, so the suite runs both ways, and CI runs both (the `test` and `no-teslamate`
jobs). A feature isn't done until its tests pass in each:

```bash
make test-plain   # plain PostgreSQL, no TeslaMate tables at all
```

Mark a test that needs TeslaMate's real tables `@pytest.mark.teslamate` (skipped in that run), and use
the `empty_db` fixture for one about a database with no TeslaMate, which then runs every time. New code
never queries TeslaMate's tables itself: it asks `garagebooks/sources.py` ("which cars?", "what was the
odometer?", "what did charging cost?") and handles "no answer".

## Where the pages are

[Project layout](project-layout.md) says what every file in the repository is for.

`create_app` (`garagebooks/__init__.py`) only wires things together. `wiring.py` sets up the database, TeslaMate,
the invoice storages, the template helpers and the request hooks; `schedule.py` adds the scheduled jobs. Each area's
pages are one module of `garagebooks/routes/` with a `register(app, ctx)`. A view takes the application context
(`ctx`: `ctx.connect()`, `ctx.tz`, `ctx.teslamate()` and so on, see `routes/context.py`) as its first argument and is
put on the app with `@routes.get(...)` / `@routes.post(...)`, so endpoint names stay plain for `url_for`. Keep a view
short: reading the form, checking it and saving are separate functions, because the lint caps a function's branches.

## Reuse before you build

A second page that shows something an existing page already shows uses that page's code, not a copy that
drifts. Before writing a list, a form, a filter, a table or a query, look for the one that exists, and extend
it so both places use it. For example, the expense list (its filters, sort links, rows and tiles, and the live
filtering in `app.js`) is the partial `templates/_expense_list.html`, built by `list_context()` in
`garagebooks/routes/expenses.py`: the All page and the Claims page both render it, and a new filter (a car, say) is
added there once and appears on both. Put a new column or state behind a flag that the partial's callers set,
the way `ledger` adds the claim column. If the existing code can't do what you need without bending it out of
shape, change it first, in its own commit, then use it. Reviewers will ask where the duplicate came from.

## Browser tests (`tests/e2e/`)

The in-process Playwright suite: the real app is served on a local port over the throwaway Postgres of the
unit tests and driven by headless Chromium. It sends one user header (with `AUTH_USER_HEADER` set, as the
forward-auth proxy does) so the change history's "who" is tested, and fails a test on any console
error, uncaught page exception, HTTP 5xx or failed request, and when a page lacks the core layout.

```bash
.venv/bin/playwright install chromium    # make setup does this; run it after upgrading playwright
```

```bash
.venv/bin/python -m pytest -m e2e tests/e2e -q -n 3
```

A plain `pytest` run leaves them out (they need Chromium); CI runs them in the `e2e` job and uploads traces and
screenshots when one fails. `make test-e2e` runs it (`FILES=` and `WORKERS=` are options). This is separate from `make test-browser`, which drives
a running dev stack and holds only what needs it (Grafana, OneDrive, the claims connector) and is run by area (`ONLY=text`). A new route or screen needs a row in `tests/e2e/test_pages.py` (and a
workflow test if it changes data), and a screenshot row if the docs show it.

## Quality gates

CI fails a pull request that does not clear these, and you can run each of them yourself first:

- **Lint and dead code.** `ruff check .` enforces, besides the usual errors, McCabe complexity (15), branches (15),
  statements (60) and the simplification rules (`SIM`, `C4`, `PERF`, `RET`, `PIE`). Split a function that trips
  them; don't raise the limits. `vulture` finds unused code: delete it. A name only a framework calls goes in
  `scripts/vulture_whitelist.py` with the reason.
- **Coverage floor of 90%, branches counted.** `pytest -q --cov -n auto` (xdist, one throwaway Postgres per
  worker) fails under the `fail_under` value in `pyproject.toml`
  (`.venv/bin/coverage report` lists the lines that are not covered). An `if` never taken one way is a gap even
  when its line ran. Write a test for the behaviour, rather than excluding the code.
- **ZAP baseline.** `.github/workflows/zap.yml` runs OWASP ZAP's passive scan against the app filled with the demo
  data. The app has no sign-in of its own, so it needs no credentials. Exceptions go in `.zap/rules.tsv`, each
  with its reason.
- **Property-based tests.** [Hypothesis](https://hypothesis.readthedocs.io) generates the input, so the tests
  in `tests/test_properties.py` (every parser in `validation.py`, the invoice text reading, release tags)
  and `tests/test_properties_routes.py` (every route that takes a form, a query string, JSON or an
  upload) check what must hold for *any* input: a parser returns a value or its `ValueError` and nothing
  else, what it accepts has the shape the app relies on, a value written the way the app writes it reads back
  unchanged, no route answers with a server error, and nothing invalid reaches the database. Add a new input
  to the matching file when you add a field or a route. When Hypothesis finds a failing example, keep it as an
  ordinary test too (as `test_amount_rejected` does), then fix the code. A local run uses 50 examples
  per property; CI sets `HYPOTHESIS_PROFILE=ci` for 200 (the route tests use 15 locally and 40 in CI, as each is a real
  request on a real database). The `.hypothesis/` folder is a cache of what it has found: leave it out of commits.
- **Vulnerability scans.** Ruff and Bandit lint the code, CodeQL analyses it, and Trivy scans the
  dependencies and the image (`.github/workflows/security.yml`, on each pull request and weekly).
- **A software bill of materials.** The release workflow lists what is in each published image (every
  operating system and Python package, with its version) as SPDX JSON, one file per platform, and attaches
  both to the GitHub release as `garagebooks-<tag>-<platform>.spdx.json`. It then attaches CycloneDX ones for the
  image and the source (`.github/workflows/sbom.yml`), with the vulnerabilities known at the time embedded, less
  those the VEX file rules out. Its run summary splits the image's high and critical
  findings, fixed or not, by whether the app loads the package (`scripts/linked-packages.sh`: Python, its compiled
  packages, poppler, tesseract and every library they link), and `usage.json` in the run's `sbom` artefact holds
  the same table. Loaded is not reachable, so it narrows a review rather than replacing one.
- **Vulnerability statements.** `vex/garagebooks.openvex.json` says what each high and critical finding means for
  GarageBooks; scans honour it and each release publishes and attests it. See
  [Vulnerability statements (VEX)](vulnerabilities.md).

## Testing against a TeslaMate release

TeslaMate can change its tables in any release, so each release of this app records the one it was
tested with (`TESTED_TESLAMATE` and `TESTED_MIGRATION` in `garagebooks/compat.py`) and holds
TeslaMate's figures back on a newer database. To try a new TeslaMate, with nothing but docker and the `.venv`:

```bash
scripts/teslamate-compat.sh 4.5.0            # or `latest`; defaults to the recorded release
scripts/teslamate-compat.sh 4.5.0 --record   # after it passes: update compat.py
```

It starts a throwaway Postgres, lets the real `teslamate/teslamate` image migrate it, runs the
whole suite on that schema, and compares the
newest migration with the recorded one. Exit status 0 means tested, 1 means a failure,
2 means it passes but is newer than recorded. `--if-new` exits 0 at once when the release is already the
recorded one. A daily *TeslaMate compatibility* workflow runs it with `--if-new` against the latest release
(so nothing runs unless there is a new one). On a failure (exit 1) it opens an issue. When the tests pass on a
newer release (exit 2) it has already run `--record` in that same run, which updated `compat.py`, the README line and added a `changelog.d/` fragment, opens a
pull request and merges it once CI passes (`scripts/merge-bot-pr.sh`).

Releases already out need no new release when they work. The same workflow runs `scripts/confirm_releases.py`,
which checks out the newest stable release and the newest candidate, runs each one's own suite against the latest
TeslaMate, and records a pass in `compatibility.json`, which the running app reads (`garagebooks/confirmed.py`).
Only when `main` passes and one of those releases does not is a candidate tagged, and only when the next tag is
clear (`scripts/auto_rc.py`: the next `-rcN` of a version that has only had candidates, or `-rc1` of a PATCH after
a stable release when the only unreleased change is the compatibility entry). It never tags a stable release. It
needs *Allow GitHub Actions to create pull requests* turned on in the repository's Actions settings.


## Tax rates for the lease workbook

The [novated lease calculations](lease-calculations.md) workbook takes its tax rates from the ATO's
pages. To rebuild it with today's rates (needs the `.venv`, which has `openpyxl`):

```bash
.venv/bin/python scripts/build_lease_workbook.py   # rewrites docs/assets/lease-calculator-example.xlsx
.venv/bin/python scripts/ato_rates.py              # just print the rates it read, as JSON
```

The tests give both scripts made-up pages and never use the network. Commit the rebuilt workbook
only if the ATO's rates changed.

## The TeslaMate project listing

TeslaMate's "Projects using TeslaMate" page can describe this app. The text we want there is
`.github/teslamate-listing.md`, and its first line records a hash of the README's feature list
that it was written against. A pull request that changes a feature bullet in the README fails
`tests/test_listing.py` until you have checked the listing still describes the app (a new storage
option, say), edited it if not, and set the hash the failure message gives. The pull request's
title and body are `.github/teslamate-listing-pr.md`, reviewed here like any other change.

```bash
scripts/teslamate-listing.sh check     # how TeslaMate's page differs from our entry (read-only)
```

```bash
scripts/teslamate-listing.sh preview   # everything `propose` would send (sends nothing)
```

```bash
scripts/teslamate-listing.sh propose   # shows the preview, then opens or refreshes the pull request if you type yes
```

Proposing it publishes under your GitHub account on `teslamate-org/teslamate`, so it only happens
when you decide to: `propose` refuses to run without a terminal or under CI, and no workflow runs it
(a test checks). It updates the same branch and pull request each time. The entry follows
TeslaMate's trademark policy: no TeslaMate in the name, and its disclaimer word for word (a test
checks both).

## CodeQL before you push

CI runs CodeQL on pull requests (`.github/workflows/codeql.yml`). To get the same answer locally:

```bash
make codeql-setup   # once: downloads the CodeQL bundle (about 1 GB) to ~/.local/share/codeql
make codeql         # analyses python and actions in about 30 seconds; exits 1 on findings
```

It needs the `gh` CLI and `zstd`. Databases and SARIF results go to `.dev/codeql`. Set
`CODEQL_HOME` to install elsewhere, or `CODEQL_VERSION` (a `codeql-bundle-v…` tag) to pin a version.

## Branches

`main` is the default branch. Pull requests go into it, from a branch made from `origin/main`. The
main checkout runs `main` on its dev stack, `/garagebooks-dev/`, and that is where the combined work is tried.
Releases are tagged on `main`
([Releasing](releasing.md)). The whole path, and what runs at each
stage, is in [Development and release workflow](workflow.md).

## Dev stack

The dev stack runs the UI and Grafana on their own test database, not on the TeslaMate
network, so it can't touch live data. It listens on localhost unless `dev.env` says otherwise
(see `dev/env.example`). The scheduled jobs run in the app; set `SCHEDULER=worker` in `dev.env` to run them in a
`dev-worker` container instead, as in production (see [Scheduled jobs](scheduled-jobs.md)).

The test database runs the newest PostgreSQL TeslaMate supports (`POSTGRES_NEWEST` in `garagebooks/compat.py`), and
copies TeslaMate's rows with `COPY`, which works from any supported version. When that version is raised, the next
`make up` upgrades the test database first (`scripts/upgrade-dev-db.sh`): the postgres image won't start on an older
major's data, so the script runs `pg_upgrade` (which needs network access once, to fetch the old version's binaries
from PostgreSQL's own package source) and keeps the old cluster in the volume (as `<major>/pre-upgrade`) until
`make reset`.

Only one `make test-browser` runs at a time on a host (others wait up to an hour for the lock), and its container is
capped at 2 CPUs and 3 GB (`BROWSER_CPUS`, `BROWSER_MEMORY`).

Everything is run with `make` from the checkout's root; `make help` lists every target. The Makefile is the
interface: it calls `scripts/dev.sh`, which holds the Docker and database logic, so you never need to run the
script yourself. Options are variables, because `make` would take a flag for itself
(`make up IMAGE=...`, not `make up --image ...`). Environment variables such as `STAND_IN=1` pass straight through.

```bash
make up                       # http://localhost:8089/garagebooks-dev/ and :8090/garagebooks-dev/grafana/
make test-browser             # Playwright in a container; screenshots in .dev/screenshots
make test-browser FAILED=1    # only the steps the last run failed (seconds, not the whole suite)
make test-browser ONLY=header # only the steps whose name contains "header"
make test-e2e                 # in-process Playwright suite, no stack needed (see "Browser tests")
make refresh                  # re-copy TeslaMate data, keeping your test expenses
make reset                    # wipe the test database
make demo-up                  # second stack of invented data, for screenshots (see below)
make sample-expenses          # add made-up expenses to try the app with; `make sample-expenses-clear` removes them
make sample-invoices          # write made-up invoice PDFs into the stack's invoice folder
make setup                    # in a new worktree: create .venv; again after merging main (new requirements) or moving the checkout
make down                     # stop the stack, keeping its data
make logs                     # follow the app's log (and the worker's, with SCHEDULER=worker in dev.env)
make psql                     # a psql shell on the test database; ARGS='-c "select 1"' runs a statement
make onedrive-save            # save a OneDrive sign-in for the dev stack to reuse
make onedrive-link            # load it into the stack, pointed at the /Expenses test folder
```

The same Makefile runs the checks that aren't about the stack:

```bash
make test                     # pytest (needs docker); FILES=tests/test_x.py runs one file
make test-plain               # pytest with TeslaMate absent, as CI runs it
make test-failed              # rerun only what the last pytest run failed
make codeql-setup             # once: download the CodeQL bundle
make codeql                   # CodeQL as in CI
make docs                     # preview this site
```

Each git worktree gets its own stack and test database at `/garagebooks-dev/<worktree>/`, so
parallel branches never share running code. `make info` shows a checkout's path and
ports, `make list` shows every running dev stack, and `make destroy` removes one (its containers, test database, image and `.dev` folder). `.worktreeinclude`
copies your `dev.env` into new Claude Code worktrees.

Every green push to the default branch also publishes an image, `ghcr.io/<owner>/garagebooks:edge` (and a fixed
`:sha-<commit>`), built by `.github/workflows/edge.yml` after CI passes. A merge that
changes nothing the image is built from (docs, tests, scripts, compose files) is tested but gets no image
(`scripts/image-needed.sh` has the list). `make ship` then moves the main checkout forward, and restarts the stack on
the image it has only if a file the stack reads from the checkout changed. `make ship PR=<number>` squash-merges a
pull request once its required checks pass, then waits in the background for that commit's image and runs it on the
main checkout's stack (`make up IMAGE=...`). Merges close together make one image: a newer push cancels the build
of an older commit, and only the newest is deployed. Its progress is in `~/.cache/garagebooks/ship.log`. Set
`SHIP_NOTIFY_CMD` in `dev.env` to a command that takes a level (`info` or `error`) and a message, to be told when it
finishes or fails. A failed CI run publishes nothing and leaves the stack as it was.

**One queue for every worktree.** `make ship` puts the pull request in a queue that all checkouts on the machine
share, and a single runner, detached from any session, merges from it one at a time, so two sessions no longer race each
other to `main`. A pull request is accepted when its checks have passed or are still running; running checks are waited
for (up to `SHIP_CHECK_SECONDS`, 45 minutes), and one that is ready goes ahead of one that isn't. The command waits for
its own result and exits with it; interrupting it leaves the entry queued, and `make ship PR=<number> WAIT=0` returns as
soon as it is queued. `make ship-status` lists the queue. A push made after queueing is not merged: ship it again. An
entry that fails (a red check, a conflict with `main`) is reported in the log and through `SHIP_NOTIFY_CMD`, dropped,
and the queue carries on. If the runner is lost (a reboot), the next `make ship` starts another, which takes up what is
still queued. The queue orders only `make ship`: a merge made on GitHub, or by a checkout whose `scripts/ship.sh`
predates the queue, doesn't wait in it.

`make ship PRS="12 15 14"` merges several in that order and deploys once. Nothing merges unless all of them are ready
(not a draft, required checks passed) and they merge together without a conflict. When two change the same file, or one
changes `schema.sql`, the test suite runs on the combination first. If GitHub refuses one part way, the batch stops there
and says which merged.

A deploy first moves the main checkout forward to the same commit, because the stack runs the image with that checkout's
compose files and scripts. If it can't (another branch is checked out, or edits are in the way), it says so and
deploys nothing.

Several merges at once are safe. Each starts a waiter of its own, and the deploys take turns on a lock, so two
`make up` never run together; a commit whose image finishes after a newer one was deployed is skipped. A waiter retries
a GitHub error (an HTTP 503, say) and watches a run again if the watch is cut off, and one that has to give up (GitHub
stays down, or the lock is not freed within `SHIP_LOCK_SECONDS`, 30 minutes) reports it through `SHIP_NOTIFY_CMD`
instead of stopping silently.

Stacks add up when several branches are in flight, and each holds a database, Grafana and the app in
memory. Two commands clear away the ones nobody needs:

```bash
make prune DRY_RUN=1   # what prune would remove, and why
make prune             # destroy the stacks of merged branches, and of checkouts that are gone
make auto-prune-on     # run prune every hour from cron; `make auto-prune-off` stops it, `make auto-prune` says which
```

`prune` looks at every dev stack on the machine, not only this checkout's. A worktree's stack (and its
demo stack) goes once the worktree's last commit is in a merged pull request. Pull requests are squash-merged, which
leaves the branch's own commits out of `main`, so `prune` asks GitHub (through `gh`); if it can't, the stack is kept.
A branch just made from `main`, with nothing on it yet, is not merged. A merged worktree that still has
uncommitted changes is kept and named in the output. A stack whose checkout has gone (removed with
`git worktree remove` before `destroy`) is taken down by name, with its test database and its image. The
main checkout's own stacks are never pruned. `prune` removes stacks only: the worktree folders stay, as with
`destroy`. `make auto-prune-on` adds one entry to your crontab that runs the main checkout's `scripts/dev.sh`, so it
outlives every worktree, and logs to `~/.cache/garagebooks/dev-prune.log`.

`scripts/sweep.sh` clears what merged work leaves besides stacks: worktree folders, local and remote branches, and
leftover Docker volumes. It only reports unless given `--apply`. `make auto-sweep-on` runs it with `--apply` every
Sunday at 04:30 from the crontab, logging to `~/.cache/garagebooks/sweep.log`; `make auto-sweep-off` stops it, and
`make auto-sweep` says whether it is on.

Each dev stack creates its own Docker network. Docker's default address pool starts at
`172.17.0.0/16` and moves on to `192.168.0.0/16` after about ten networks, and a network
there (even a stopped one) captures routing for the whole range, which VPN clients and home
LANs commonly use. Keep to `172.16.0.0/12` by setting `default-address-pools` in
`/etc/docker/daemon.json` (for example `{"base": "172.28.0.0/14", "size": 20}`, then restart
Docker), never set a `subnet:` in `192.168.0.0/16`, `10.0.0.0/8` or `100.64.0.0/10`, and run
`make destroy` (or `prune`) for stacks you no longer need. `ip route | grep 192.168` should print
nothing.

The invoice folder is on in the dev stack too: `.dev/invoices` in the checkout stands in for a mounted
share (the app runs as you there, so its files are yours), and `destroy` removes it. Drop PDFs into it
to try the import, or let `sample-invoices` write some made-up ones into `.dev/invoices/Sample invoices`;
then choose that folder for a car on the Invoice storage page. To try it on a real
network share instead, mount the share on the dev machine and set `DEV_INVOICES_SHARE` in `dev.env`
to where it is mounted (see `dev/env.example`). Each stack then keeps its own folder in the share, named
after the stack (`<share>/<worktree name>`, `main` for the main checkout), so worktrees never mix
their test PDFs, and the app writes there as you. `up` makes that folder, but never the share itself:
a share that isn't mounted, only its empty mount point, is refused. `destroy` leaves the folder on
the share, so delete it yourself when you no longer need the test PDFs. `DEV_INVOICES_DIR` names exactly one
folder instead, for every stack. The demo stack never uses either.

OneDrive is on in the dev stack with a throwaway token key in `.dev/env`. To sign in there,
add the dev stack's callback address (shown in the Microsoft account card of its Invoice storage page) as a second redirect URI on
your app registration. A sign-in writes to your real OneDrive, so give each car a test folder.

The claims feature is on in the dev stack against a stand-in connector (`tests/fake_connector.py`, invented
answers, on the stack's private network). The app signs each request to it with a new P-384 key pair that `up` makes
at every start (the stand-in is given only the public half, so nothing there is a secret). To try a real connector
instead, set `DEV_CLAIMS_CONNECTOR_URL` and `DEV_CLAIMS_CONNECTOR_KEY_FILE` (the path of a private key file) in
`dev.env` (see `dev/env.example`). Give it a key pair of its own that you can revoke, not your live one, and remember
that submitting there sends a real claim: preview and sync only, unless you mean it. The address must be reachable
from the stack's containers. `make up` says which connector it uses and refuses a real one with no key file, or one the
user running it can't read. The app runs as you and joins the key file's group, so a key readable only through a
group you are in (`0640`, say) works too. The browser tests submit claims, so they refuse to run while a real
connector is set: use `STAND_IN=1 make up` and `STAND_IN=1 make test-browser` for them.
`make test-browser` also checks the connector the running app is using, and `make onedrive-link` keeps a stack on the stand-in
when it restarts the app.

The seed only reads from TeslaMate. It copies all of `cars` and `charging_processes`, and one
`positions` row per hour with latitude, longitude and elevation blanked. `make up` warns if
TeslaMate's tables no longer match the committed schema. Grafana also lists TeslaMate's bundled
dashboards, which won't work there because the test database only has these three tables.

## Releasing

Pushing a `v*` tag runs the tests and publishes a multi-arch image to
`ghcr.io/mattew124/garagebooks`. Pre-release tags such as `v0.2.0-rc1` don't move `:latest`.
The run summary shows the digest, so what you test is what you deploy:

```bash
git tag v0.2.0-rc1 && git push origin v0.2.0-rc1
make up IMAGE=ghcr.io/mattew124/garagebooks@sha256:...
make test-browser
```

Then pin production to that digest. Schema changes apply when the new version starts.

## Documentation and screenshots

This site is built from `docs/` by [Zensical](https://zensical.org) and published to GitHub Pages
each time `main` changes. To preview it:

```bash
.venv/bin/pip install -r requirements/docs.txt
```

```bash
make docs
```

A pull request that changes what a user or installer sees updates the pages it affects. A new or
visibly changed screen also needs a screenshot in the docs.

**Screenshots must never show real data, so they can't come from the dev stack**, which copies your
real cars and charging costs. They come from invented data only, in two ways:

- **The app's own pages** (the expense list, the Add form, Settings, Invoice storage, Cars, Categories,
  Reminders, History) are taken by the browser suite, `tests/e2e/test_screenshots.py`, from the fixed-date data in
  `tests/e2e/seed.py`. The same bytes come out every run, so an unchanged page gives an unchanged file. They are retaken for
  each release: `make release-prep` fetches them from the *Docs screenshots* workflow into the release's pull request, so
  between releases a picture can be older than the text beside it. Don't edit those files by hand; to see them locally run
  `TEST_TESLAMATE=0 .venv/bin/python -m pytest -m e2e tests/e2e/test_screenshots.py` (files land in
  `.dev/e2e-screenshots`; `TEST_TESLAMATE=0` matches CI, and a run with TeslaMate draws a few pages differently).
  A new page is a new row in `SHOTS` there plus a reference in the docs.
- **Pages that need a whole stack** (the Grafana dashboard, the OneDrive folder picker, the import preview) come from the
  demo stack, below.

**They must not show the OneDrive logo either**: Microsoft's brand terms don't allow it in published
material. The app shows the logo to its own users, so take care with the pages that carry it (the
**Invoice storage** page's OneDrive card, the OneDrive button on the Add form), and leave those out or
crop them. Grafana's logo, which Grafana licenses for this, may appear.

```bash
make demo-up
```

```bash
make demo-screenshots
```

`make demo-up` builds a separate stack (its own database, app and Grafana, at `<path>-demo/`). Each time it is
built, the empty `cars`, `positions` and `charging_processes` tables are created from a fresh schema-only
dump of your live TeslaMate, so the demo can't fall behind TeslaMate's schema; no row is read. The rows
come from `scripts/demo-seed.sql` (one made-up car, three years of odometer readings and charging
sessions) plus the sample expenses. `make demo-reset` rebuilds it, `make demo-destroy` removes it. Files land in
`.dev/demo-screenshots`; copy the ones you want into `docs/images/` and look at each first, as the app
shows your own addresses on some screens (`tests/browser/screenshots.py` swaps those for example ones).
`make demo-screenshots` works only after `make demo-up`, as above. A test fails if an image in `docs/` isn't under `docs/images/`, except the logo and icons in
`docs/assets/`.

Where a page needs a screenshot that hasn't been taken yet, add a marker on its own line, at the place
in the page it belongs: an HTML comment holding `screenshot:`, a short name, a dash and what it should
show, as in `<!-- screenshot: settings-page - The Settings page -->`. Markers don't appear on the
site. To list the screenshots still to take:

```bash
git grep -n '^<!-- screenshot:' -- docs
```

Version numbering and the candidate-to-stable steps are in
[Releasing](releasing.md).

### Keeping the docs in step with the code

Three things check this, from cheapest to most thorough:

- `tests/test_docs_drift.py` fails when the app reads a setting, or the Makefile has a target, that no page mentions.
- The *Docs sync* workflow is run by hand before a release. It reads the code changes since the last release and, if a page has fallen behind, opens one Markdown-only pull request from `docs-sync/release`. It never commits to a feature branch, so each pull request still updates its own docs. It needs a `CLAUDE_CODE_OAUTH_TOKEN` repository secret (from `claude setup-token`).
- `/docs-sync` in Claude Code sweeps the whole repo for drift on demand.
- Claude Code sessions in this repository load `.claude/settings.json`: a Stop hook (`.claude/hooks/on-stop.sh`) that
  won't let a session finish while ruff or vulture finds something (it gives up after three tries), and deny rules
  for what no session should do: skip a hook with `--no-verify`, push to `main`, merge with `--admin`, discard work
  (`git reset --hard`, `git clean`, dropping a stash), edit `docs/images/` or change its own hooks and settings.
  The `verify` skill says which checks a change needs, and `REVIEW.md` how to review one.
