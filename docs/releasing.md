# Releasing

Releases are tags on `main`. There is no release branch: `main` is always releasable (CI must pass before
anything merges), and the owner decides when to tag it. Pull requests merge straight into `main`.

## Version numbers: `MAJOR.MINOR.PATCH`

Ask "what must an installer do to upgrade?"

| Bump | When | Upgrade means |
|---|---|---|
| **PATCH** `0.2.0` → `0.2.1` | A bug fix, a wording or layout fix, a dependency update, docs. No new setting, no schema change. | Pull the new image. |
| **MINOR** `0.2.1` → `0.3.0` | A new feature or setting, or an **additive** schema change (a new table or column, created idempotently on start). Old configuration keeps working. | Pull the new image. Anyone using the restricted database role (`SKIP_MIGRATE=1`) re-runs `scripts/provision-db.sh` first, because the app won't create the new objects itself. |
| **MAJOR** `0.9.0` → `1.0.0` | A breaking change: a removed or renamed environment variable, a new required one, a schema change that isn't additive or that moves data, a changed URL or `BASE_PATH` behaviour, new database grants beyond what the script gives, or a changed dashboard UID. | Read the release notes and act before upgrading. |

Rules of thumb:

- If a release needs an action from installers, say so in its release notes, whatever the bump.
- When a change is both a feature and a fix, take the larger bump.
- Never reuse or move a published tag. A bad release gets a new PATCH.
- **Before 1.0.0** the project is still settling: a breaking change bumps MINOR instead of MAJOR.
  Release `1.0.0` once it has run in production for a while and the setup and schema have stopped
  moving.

## Candidates and stable releases

1. Pull requests merge into `main`, which the main dev stack runs and the owner tests. Label each pull request (`enhancement`, `bug`,
   `documentation`, `dependencies`, `internal`, or `breaking`): the labels are the groups in the release
   notes. Each pull request adds a file to `changelog.d/` ([its README](https://github.com/mattew124/garagebooks/blob/main/changelog.d/README.md)), with a `breaking`
   one for anything that breaks or needs action on upgrade.
   Before tagging, make a branch from `origin/main` and run `make release-prep VERSION=X.Y.Z-rcN`. It writes the changelog
   entry and fetches fresh docs screenshots for that one pull request. Look at the pictures that changed, and open the entry
   with a short paragraph saying what the release means for an installer and why it is worth having,
   then a **To upgrade** line. That paragraph is the first thing people read in the release notes.
   First run the *Docs sync* workflow (`gh workflow run docs-sync.yml`) and merge what it opens, so the release's
   docs aren't behind.
2. Tag a **release candidate**: `git tag -a v0.3.0-rc1 -m "v0.3.0-rc1" && git push origin v0.3.0-rc1`.
   The Release workflow runs the tests, builds `ghcr.io/<owner>/garagebooks:0.3.0-rc1` for
   amd64 and arm64, and prints the digest in the run summary. A pre-release tag never moves `:latest`.
   It also attaches the image's software bill of materials (SPDX JSON, one file per platform) to the
   GitHub release.
3. Test that digest from a worktree: `make up IMAGE=<ref>@<digest>`, `make onedrive-link`,
   then `make test-browser ONEDRIVE=1` (it fails if the real OneDrive checks can't run), then
   look at the pages yourself.
4. Fix anything on `main` and tag `-rc2`, `-rc3`, and so on. Fixes found while testing a
   candidate go into the next candidate of the same version. Move to the next MINOR only when
   the new work is itself a new feature or an additive schema change. A PATCH (`0.2.1`) only
   follows a version that has been released as stable, never one that has only had candidates.
5. When a candidate passes, tag the **same commit** `v0.3.0`. This publishes `0.3.0` and moves `:latest`.
6. Pin production to the digest of the stable build (the run summary shows it), not to `:latest`.
   The stable tag is a fresh build, so its digest differs from the candidate's: give it the same
   quick check before pinning.
7. Optionally, when you choose to, update TeslaMate's project page if the app's features changed:
   `scripts/teslamate-listing.sh check` shows how the page differs from `.github/teslamate-listing.md`,
   and `scripts/teslamate-listing.sh preview` shows everything a pull request would send.
   `scripts/teslamate-listing.sh propose` sends it, and only after you type yes at a terminal: it
   publishes under your GitHub account, so it never runs from CI or an agent session.

### Candidates for a new TeslaMate release

The daily *TeslaMate compatibility* workflow (`.github/workflows/teslamate-compat.yml`) makes these without you. When a
newer TeslaMate release passes the test suite, it records it in a pull request, runs CI on it, merges it and tags the
next candidate (`scripts/auto_rc.py` chooses the number, only when it is clear: the next `-rcN` of a version that has
had only candidates, or `-rc1` of a PATCH after a stable release when nothing but the compatibility entry is
unreleased). The Release workflow builds it as for any candidate. Test it as in step 3, then tag the stable release
yourself (step 5): the workflow never does.

## Following a channel

| Tag | Moves on | For |
|---|---|---|
| `X.Y.Z-rcN` | never (fixed) | Testing one exact candidate; pin by digest. |
| `rc` | every `-rc` tag | An installation that follows the candidate channel. |
| `latest` | every stable `vX.Y.Z` tag | An installation that follows stable. |
| `X.Y.Z` | never (fixed) | Pinning a stable release. |
| `edge` | every green push to the default branch that changes what the image is built from | The dev stack. Not a release: amd64 only, version `dev-<commit>`, so the app never looks for updates. `sha-<commit>` is the same build, fixed. |

A floating tag only changes what a pull fetches. Whether the running container updates is up
to the installation's own update process. A release that adds tables or columns needs
`scripts/provision-db.sh` re-run first on installations using the restricted role.

## Release notes

The same workflow ends by creating a GitHub Release for the tag. The notes have two parts, as
TeslaMate's do:

1. The tag's entry from `CHANGELOG.md` (`scripts/changelog-entry.sh <tag>`): the summary paragraph, the
   breaking changes, then Added / Changed / Fixed. Nothing is posted for a tag with no entry, so write it first.
2. The merged pull requests since the previous tag, in groups chosen by their labels
   (`.github/release.yml`): new features and improvements, fixes, documentation, dependencies, build and
   internal, and "Other changes" for anything unlabelled. Write a clear pull request title: it is the line.

A tag with a hyphen (`-rc1`) is marked a pre-release and never becomes "latest". These are the notes the
app's footer links to, and the releases it compares with to say whether an installation is up to date.
To fix a release's notes afterwards, edit the changelog entry on `main` and run
`gh release edit <tag> --notes-file <file>` with that entry followed by the generated list.

## How the image is built

No Makefile. The `Dockerfile` in the repository root is the whole recipe, and
`.github/workflows/release.yml` runs on any `v*` tag: tests first (`ci.yml`), then
`docker/build-push-action` pushes to ghcr.io using the workflow's own `GITHUB_TOKEN`
(no stored secrets), attaches the bills of materials (`sbom.yml`), and passes the tag as the `VERSION` build argument, which the image keeps in
`APP_VERSION` (shown in the app's footer). What runs at every other stage is in
[Development and release workflow](workflow.md).
