#!/usr/bin/env bash
# The files of a release's pull request: the CHANGELOG.md entry and the docs screenshots (docs/releasing.md).
#
#   scripts/release_prep.sh VERSION    say 0.7.0-rc3; `make release-prep VERSION=...` runs it
#
# Run it on a new branch made from origin/main, with nothing changed. The screenshots are taken by the "Docs
# screenshots" workflow on main, not here: this machine's fonts would change every picture. It commits nothing, so you
# see what it did and add the entry's opening paragraph first. Nothing changes unless the screenshots succeeded.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

die() { echo "release-prep: $*" >&2; exit 1; }
newest_run() { gh run list --workflow docs-screenshots.yml --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId // empty'; }

version="${1:-}"
[ -n "$version" ] || die "which version? make release-prep VERSION=X.Y.Z-rcN"
[ "$(git symbolic-ref -q --short HEAD || true)" != main ] || die "main takes pull requests only: make a branch first, git switch -c release/$version origin/main"
[ -z "$(git status --porcelain)" ] || die "this checkout has uncommitted changes"
git fetch -q origin main
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || die "this branch is not at origin/main: start the release from a new branch"

before="$(newest_run)"
gh workflow run docs-screenshots.yml --ref main >/dev/null
echo "Taking the docs screenshots (about two minutes)..."
run=""
for _ in $(seq 30); do
    run="$(newest_run)"
    [ "$run" != "$before" ] && break
    run=""
    sleep 4
done
[ -n "$run" ] || die "the Docs screenshots workflow did not start"
gh run watch "$run" --exit-status >/dev/null || die "the screenshots failed: gh run view $run --log-failed"
[ "$(gh run view "$run" --json headSha --jq .headSha)" = "$(git rev-parse HEAD)" ] \
    || die "main moved on while they were taken: update this branch and run it again"
gh run download "$run" --name docs-screenshots --dir docs/images

.venv/bin/python scripts/changelog.py "$version"
git status --short
cat <<EOF

Look at the pictures that changed, and add the opening paragraph to the new CHANGELOG.md entry (docs/releasing.md).
Then commit, push and open the pull request. When it has merged, tag it: that step stays yours.
EOF
