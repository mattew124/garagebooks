# garagebooks developer tooling. `make help` lists every target.
#
# This is the one place to start: the dev stack, the tests, CodeQL and the docs preview all run from here.
# The stack targets call scripts/dev.sh, which holds the Docker and database logic (see docs/development.md).
# Options are variables, not flags (make would take a flag for itself):
#
#   make up IMAGE=ghcr.io/mattew124/garagebooks@sha256:...    run a released image, not this tree
#   make test-browser FAILED=1 | ONLY=header | ONEDRIVE=1      rerun failed steps | steps by name | real OneDrive
#   make sample-expenses-clear, make prune DRY_RUN=1, make psql ARGS='-c "select 1"'
#   STAND_IN=1 make up                                          environment variables pass straight through

SHELL := /bin/bash
DEV := scripts/dev.sh
PY := .venv/bin/python

.DEFAULT_GOAL := help

# ---- the dev stack ------------------------------------------------------------------------------

.PHONY: setup info up refresh reset down destroy list logs psql
setup: ## First run in a checkout: venv and local files; run again after merging main
	$(DEV) setup
info: ## This checkout's stack: name, URL path, ports
	$(DEV) info
up: ## Start the stack (first run builds and seeds the test DB); IMAGE=ref runs a released image
	$(DEV) up $(if $(IMAGE),--image $(IMAGE))
refresh: ## Re-copy TeslaMate data, keeping the test expenses
	$(DEV) refresh
reset: ## Wipe the test DB, test expenses included, and start again
	$(DEV) reset
down: ## Stop the stack, keeping the test DB
	$(DEV) down
destroy: ## Remove this checkout's stack, test DB, image and .dev folder
	$(DEV) destroy
list: ## Every dev stack on this machine
	$(DEV) list
logs: ## Follow the app's logs (and the worker's, with SCHEDULER=worker)
	$(DEV) logs
psql: ## psql on the test database; ARGS='-c "select 1"' passes arguments
	$(DEV) psql $(ARGS)

# ---- sample data --------------------------------------------------------------------------------

.PHONY: sample-expenses sample-expenses-clear sample-invoices
sample-expenses: ## Add made-up expenses to the test DB (re-run to refresh them)
	$(DEV) sample-expenses
sample-expenses-clear: ## Remove only the made-up expenses
	$(DEV) sample-expenses clear
sample-invoices: ## Write made-up invoice PDFs into the stack's invoice folder
	$(DEV) sample-invoices

# ---- releasing ----------------------------------------------------------------------------------

.PHONY: release-prep changelog
release-prep: ## On a new branch from main: the changelog entry and fresh docs screenshots for a release; VERSION=X.Y.Z-rcN
	scripts/release_prep.sh $(VERSION)
changelog: ## Only the CHANGELOG.md entry, from changelog.d/ (release-prep runs it); VERSION=X.Y.Z-rcN
	.venv/bin/python scripts/changelog.py $(VERSION)

# ---- browser tests and OneDrive -----------------------------------------------------------------

.PHONY: test-browser onedrive-save onedrive-link
test-browser: ## Playwright against the stack; FAILED=1, ONLY=text, ONEDRIVE=1 (needs STAND_IN=1 on a real connector); screenshots in .dev/screenshots
	$(DEV) test-browser $(if $(ONEDRIVE),--onedrive) $(if $(FAILED),--failed) $(if $(ONLY),--only $(ONLY))
onedrive-save: ## Keep this stack's OneDrive sign-in in a private file outside the repository
	$(DEV) onedrive-save
onedrive-link: ## Load that sign-in into this stack, pointed at the /Expenses test folder
	$(DEV) onedrive-link

# ---- the demo stack (invented data, for screenshots) --------------------------------------------

.PHONY: demo-up demo-reset demo-down demo-destroy demo-info demo-logs demo-psql demo-screenshots
demo-up: ## Start the demo stack of invented data
	$(DEV) demo up
demo-reset: ## Rebuild the demo stack's data
	$(DEV) demo reset
demo-down: ## Stop the demo stack
	$(DEV) demo down
demo-destroy: ## Remove the demo stack
	$(DEV) demo destroy
demo-info: ## The demo stack's name, URL path, ports
	$(DEV) demo info
demo-logs: ## Follow the demo app's logs
	$(DEV) demo logs
demo-psql: ## psql on the demo database; ARGS=... passes arguments
	$(DEV) demo psql $(ARGS)
demo-screenshots: ## Take the documentation screenshots (demo stack only, never the dev stack)
	$(DEV) demo screenshots

# ---- housekeeping across stacks -----------------------------------------------------------------

.PHONY: ship
ship: ## Squash-merge: PR=<number>, or PRS="<number> <number>" in that order (checked together first), in one queue for all worktrees; WAIT=0 returns once queued. Then deploys once to the main dev stack in the background (log ~/.cache/garagebooks/ship.log)
	@test -n "$(PR)$(PRS)" || { echo 'usage: make ship PR=<number>, or PRS="<number> <number>"'; exit 2; }
	scripts/ship.sh $(PR) $(PRS)

.PHONY: ship-status
ship-status: ## What is queued to ship, from every worktree
	scripts/ship.sh --status

.PHONY: prune auto-prune auto-prune-on auto-prune-off auto-sweep auto-sweep-on auto-sweep-off
prune: ## Destroy stacks of merged branches and removed checkouts; DRY_RUN=1 only lists them
	$(DEV) prune $(if $(DRY_RUN),--dry-run)
auto-prune: ## Say whether the hourly prune is on
	$(DEV) auto-prune
auto-prune-on: ## Run prune hourly from cron
	$(DEV) auto-prune on
auto-prune-off: ## Stop the hourly prune
	$(DEV) auto-prune off
auto-sweep: ## Say whether the weekly sweep of merged worktrees and branches is on
	$(DEV) auto-sweep
auto-sweep-on: ## Run scripts/sweep.sh --apply weekly from cron
	$(DEV) auto-sweep on
auto-sweep-off: ## Stop the weekly sweep
	$(DEV) auto-sweep off

# ---- tests, analysis and docs -------------------------------------------------------------------

.PHONY: test test-plain test-failed test-e2e codeql codeql-setup cbom-kit cbom cbom-check docs
test: ## pytest (needs docker); FILES='tests/test_x.py' limits it
	$(PY) -m pytest -q $(FILES)
test-plain: ## pytest with TeslaMate absent (TEST_TESLAMATE=0), as CI runs it
	TEST_TESLAMATE=0 $(PY) -m pytest -q $(FILES)
test-failed: ## Rerun only what the last pytest run failed
	$(PY) -m pytest -q --lf
test-e2e: ## Playwright e2e suite (tests/e2e, no stack needed); FILES='tests/e2e/test_pages.py' limits it, WORKERS=3
	$(PY) -m pytest -m e2e -q -n $(or $(WORKERS),3) $(or $(FILES),tests/e2e)
codeql: ## CodeQL as in CI (run codeql-setup once)
	scripts/codeql.sh
codeql-setup: ## Download the CodeQL bundle, once
	scripts/codeql.sh setup
# The CBOM tool is cbom-kit, at the commit pinned in cbom/kit.ref (the same line CI reads). It is fetched into .dev/.
cbom-kit:
	@sha=$$(sed -n 's/^\([0-9a-f]\{40\}\).*/\1/p' cbom/kit.ref); \
	[ -d .dev/cbom-kit/.git ] || git clone -q https://github.com/mattew124/cbom-kit .dev/cbom-kit; \
	[ "$$(git -C .dev/cbom-kit rev-parse HEAD)" = "$$sha" ] || { git -C .dev/cbom-kit fetch -q origin && git -C .dev/cbom-kit checkout -q --detach "$$sha"; }
cbom: cbom-kit ## Rewrite cbom/cbom.cdx.json; IMAGE=ref also scans an image. Fails on new weak crypto (docs/cbom.md)
	.dev/cbom-kit/run.sh $(if $(IMAGE),--image $(IMAGE))
cbom-check: cbom-kit ## Fail if the committed CBOM is out of date or the crypto gate fails (what CI runs)
	.dev/cbom-kit/run.sh --check
docs: ## Preview the documentation site (needs requirements/docs.txt)
	.venv/bin/zensical serve

.PHONY: help
help: ## This list
	@echo "usage: make <target> [VAR=value ...]   Run from the checkout's root. Options are variables, never --flags;"
	@echo "environment variables (STAND_IN=1) pass through. More: docs/development.md"
	@echo
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z0-9-]*:.*## / {printf "  %-22s %s\n", $$1, $$2}' $(MAKEFILE_LIST)
