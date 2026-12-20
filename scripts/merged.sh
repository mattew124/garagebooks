# shellcheck shell=bash
# Sourced by scripts/sweep.sh and scripts/dev.sh (prune): is this work in main already?
#
# Pull requests are squash-merged: main gets one new commit and the branch's own never appear in it, so git alone
# can't tell. GitHub can: it lists the pull requests a commit belongs to. A commit added to the branch after the
# merge belongs to no merged one, so that branch is kept.

# in_merged_pr DIR SHA: a pull request merged into main holds this commit. "No" when GitHub can't be asked
# (no gh, not signed in, offline), so whatever is uncertain is kept.
in_merged_pr() {
    local dir="$1" sha="$2" count
    command -v gh >/dev/null 2>&1 || return 1
    count="$(cd "$dir" && gh api "repos/{owner}/{repo}/commits/$sha/pulls" \
        --jq '[.[] | select(.merged_at != null and .base.ref == "main")] | length' 2>/dev/null </dev/null)" || return 1
    [ "${count:-0}" -gt 0 ] 2>/dev/null
}
