# Development and release workflow

How a change gets from an idea to a running installation. The files in
[`.github/workflows/`](https://github.com/mattew124/garagebooks/tree/main/.github/workflows) are the process: GitHub runs
exactly what they say. This page explains them, and a test fails when its table and those files disagree.

```text
 your machine                       GitHub
 ------------                       ------
 branch from origin/main
 make test, make test-e2e
 git push  ----------------------->  pull request: CI, CodeQL, Security, ZAP
                                         |
 make ship PR=n  ----------------->  squash merge into main
                                         |
                                         v
                                     Edge image: the same tests on the merged code, then the image
 main dev stack runs it  <------------   :edge and :sha-<commit>

 make release-prep VERSION=x  ---->  Docs screenshots
 release pull request, merged
 git tag vX.Y.Z-rcN  ------------->  Release: tests, image (amd64, arm64), GitHub release, SBOM, CBOM
 test that digest, then tag vX.Y.Z
```

## The steps

1. **Change.** Work on a branch from `origin/main`. Each worktree gets its own dev stack and test database
   ([Development](development.md#dev-stack)). Run the tests of what you touched.
2. **Pull request.** GitHub tests the branch *merged with `main` as it is at that moment*. A new push cancels the run on
   the commit it replaces.
3. **Merge.** `make ship PR=<number>` squash-merges once the required checks have passed.
4. **Edge image.** The merge runs the tests again, because `main` may have moved since the pull request was tested: two changes
   that each pass can fail together. Only a pass publishes an image, and the main dev stack then runs it. A merge
   that changes only docs or tests publishes none, and the stack keeps running.
5. **Release candidate.** Run the *Docs sync* workflow and merge what it opens. Then, on a new branch,
   `make release-prep VERSION=X.Y.Z-rcN` writes the changelog entry and fetches fresh screenshots. Merge that, and tag it.
6. **Stable release.** When a candidate has passed its testing, the same commit is tagged `vX.Y.Z`.
   [RELEASING.md](https://github.com/mattew124/garagebooks/blob/main/RELEASING.md) has the version rules and every step.

## What runs when

**Merge** is a push to `main`, **Tag** is a `v*` tag, and **Called** means another workflow runs it.

| Workflow | What it does | PR | Merge | Tag | Schedule | By hand | Called |
|---|---|---|---|---|---|---|---|
| CI, `ci.yml` | Lint, and the test suite four ways (below) | yes | | | | | yes |
| Edge image, `edge.yml` | Calls CI on the merged code, then builds, scans and publishes the dev image | | yes | | | | |
| CBOM, `cbom.yml` | Lists the cryptography the code and the image use, and fails on new weak or disallowed crypto that [`cbom/baseline.json`](cbom.md) does not accept. Attaches it to the release. On a pull request only if `cbom/` or this file change; `main` is checked weekly on the maintainer's machine | yes | | | | yes | yes |
| CodeQL, `codeql.yml` | Security analysis of the code. A merge updates the baseline pull requests are compared with | yes | yes | | yes | | |
| Security, `security.yml` | Trivy: known vulnerabilities, secrets and misconfiguration | yes | | | yes | yes | |
| ZAP baseline, `zap.yml` | Passive web scan of the running app | yes | | | yes | yes | |
| Docs, `docs.yml` | Builds this site, and publishes it from `main`. Only when the docs change | yes | yes | | | yes | |
| Docs sync, `docs-sync.yml` | Claude compares the docs with the code and opens a pull request | | | | | yes | |
| Docs screenshots, `docs-screenshots.yml` | Takes the pictures for `make release-prep` | | | | | yes | |
| Release, `release.yml` | Calls CI, publishes the image and the GitHub release, then calls SBOM and CBOM | | | yes | | yes | |
| SBOM, `sbom.yml` | Lists every component of the image and source, reports which flagged packages the app loads and the VEX statements against the findings, and attaches the lists and the VEX file to the release. On a pull request only if this file, the VEX file or the scripts it runs change | yes | | | | yes | yes |
| Scorecard, `scorecard.yml` | OpenSSF's rating of the repository's security practices | | | | yes | yes | |
| TeslaMate compatibility, `teslamate-compat.yml` | Tests the newest TeslaMate release: confirms the current releases that pass, and tags a candidate only if one does not | | | | yes | yes | |

### The jobs in CI

All six must pass before a merge.

| Job | What it checks |
|---|---|
| `lint` | Changelog entry, ruff, vulture (dead code), Bandit (security lint), Hadolint (Dockerfiles) |
| `test` | The suite with TeslaMate's tables, with the coverage floor, and that the image builds |
| `no-teslamate` | The suite with no TeslaMate at all, as it is optional |
| `postgres-oldest` | The suite on the oldest PostgreSQL TeslaMate supports; every other job runs on the newest |
| `teslamate-recorded` | The suite on the real schema of the TeslaMate release this version names as tested |
| `e2e` | The app in a real browser: every page and main workflow |

### The jobs in Edge image

| Job | What it does |
|---|---|
| `test` | Calls CI: the six jobs above, on `main` as merged |
| `changes` | Decides whether the merge changes anything in the image or the dev stack, compared with the last published image |
| `image` | Skipped for a docs or tests only merge. Builds the image, scans it with Trivy, and only then publishes `:edge` and `:sha-<commit>` |

Merges close together cancel the older run, so a burst of merges makes one image.

## What runs on your machine

Nothing here is required by GitHub, which runs its own copy. It is for finding a problem before a push.

| Command | Same as |
|---|---|
| `make test FILES=...`, `make test-plain` | `test`, `no-teslamate` |
| `make test-e2e` | `e2e` |
| `.venv/bin/ruff check .`, `.venv/bin/vulture` | part of `lint` |
| The Claude Code Stop hook (`.claude/hooks/on-stop.sh`), when a session finishes | ruff and vulture, part of `lint` |
| `make codeql` | CodeQL |
| `make test-browser` | Nothing: Grafana, OneDrive and the claims connector need a running stack, so this is only ever local |

Trivy, ZAP, Hadolint and the image's bill of materials run only on GitHub.

## Settings that are not in a file

These live in the repository's settings on GitHub:

- `main` takes pull requests only, and needs the six CI jobs above. A branch need not be up to date with `main`: the edge
  run tests the combination.
- Workflows get a read-only token unless a job asks for more.
