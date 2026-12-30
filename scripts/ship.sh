#!/usr/bin/env bash
# Merge pull requests, wait for CI to publish the edge image, then run that image on the main dev stack.
#
#   scripts/ship.sh PR [PR...]  squash-merge them in that order, then wait and deploy once, from the last commit
#   scripts/ship.sh --wait SHA  only wait for SHA's edge image and deploy it (what the detached waiter runs)
#
# Nothing merges unless every pull request given is ready: open, not a draft, into main, its required checks passed.
# Several are first merged on trial, here, in a checkout that is thrown away: a conflict stops the batch, and when two
# of them change the same file (docs and the changelog aside), or one changes schema.sql, the test suite runs on
# the combination. GitHub's merge queue would do this, but only an organisation's repository can have one. Each merge
# names the commit that was checked, so a push made since is refused.
#
# The merge returns at once. The waiter is detached (systemd-run --user, or setsid when that is missing), so it
# outlives the terminal or session that started it, and logs to $SHIP_LOG. It waits for the "Edge image"
# workflow (.github/workflows/edge.yml) to finish on that commit, and deploys only if that run succeeded: a
# failed CI run makes the workflow's run "skipped", which `gh run watch` reports as success, so the conclusion is
# checked. A run cancelled because a newer commit was pushed (merges close together make one image) is left to
# that commit's own waiter. Every `gh` call is retried (GitHub answers an HTTP 503 now and then), a run that is not
# finished when `gh run watch` returns is watched again, and a waiter that cannot go on says so through
# SHIP_NOTIFY_CMD: it never dies silently, which would leave the stack on the old image. The deploy moves the main checkout forward to that commit, then runs
# `make up IMAGE=<repository>:sha-<commit>` there: the stack uses the checkout's compose files and scripts, so the
# two must match. A checkout that can't move (another branch, or edits in the way) is reported, left as it is, and
# nothing is deployed. Merges close together
# queue on a lock, and the images can finish in either order: a commit is skipped when a descendant of it was
# already deployed, so the newest image is the one left running. A merge that needs no image (nothing the Dockerfile
# copies changed, so the workflow skips its image job) moves the main checkout forward. The stack is left running,
# unless one of the files it reads from the checkout changed: then it is brought up again on the image it has.
#
# Environment (all optional; dev.env is read if there is one):
#   SHIP_NOTIFY_CMD    run as `CMD info|error "message"` when a deploy finishes or fails
#   SHIP_WAIT_SECONDS  how long to wait for the image run (default 2700)
#   SHIP_LOCK_SECONDS  how long a deploy waits for the one before it (default 1800)
#   SHIP_GH_TRIES      how often a failing `gh` call is tried before giving up (default 6)
#   SHIP_TEST_CMD      what tests a trial merge, run in its checkout (default: pytest without TeslaMate, 3 workers)
#   SHIP_LOG           the waiter's log (default ~/.cache/garagebooks/ship.log)
#   SHIP_LOCK          the lock file (default ~/.cache/garagebooks/ship.lock)
#   SHIP_STATE         the commit last deployed (default ~/.cache/garagebooks/ship.last)
#   SHIP_MAIN          the main checkout (default: found from this script; the tests)
#   SHIP_FOREGROUND=1  run the waiter in this process (the tests)
set -Eeuo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
main="${SHIP_MAIN:-$(dirname "$(git -C "$here" rev-parse --path-format=absolute --git-common-dir)")}"
# shellcheck disable=SC1091
[ -f "$main/dev.env" ] && . "$main/dev.env"

wait_seconds="${SHIP_WAIT_SECONDS:-2700}"
lock_seconds="${SHIP_LOCK_SECONDS:-1800}"
gh_tries="${SHIP_GH_TRIES:-6}"
cache="${XDG_CACHE_HOME:-$HOME/.cache}/garagebooks"
log="${SHIP_LOG:-$cache/ship.log}"
lock="${SHIP_LOCK:-$cache/ship.lock}"
state="${SHIP_STATE:-$cache/ship.last}"
# What the dev stack reads from the checkout rather than from the image.
stack_files=("docker-compose.dev*.yml" scripts/dev.sh grafana/provider.dev.yml tests/fake_connector.py)

say() { printf '%s %s\n' "$(date '+%F %T')" "$*"; }
notified=""
notify() {
    [ "$1" = error ] && notified=1
    say "$1: $2"
    if [ -n "${SHIP_NOTIFY_CMD:-}" ]; then "$SHIP_NOTIFY_CMD" "$1" "$2" || true; fi
}
die() { echo "ship: $*" >&2; exit 1; }

# `gh`, tried again when it fails (a 503 from GitHub, a dropped connection): -> its output, or 1 once it has kept failing.
gh_retry() {
    local try=1 out err
    err="$(mktemp)"
    until out="$(gh "$@" 2>"$err")"; do
        if [ "$try" -ge "$gh_tries" ]; then
            say "gh $1 $2 failed $try times: $(head -c 300 "$err" | tr '\n' ' ')" >&2
            rm -f "$err"
            return 1
        fi
        sleep $((try * 5))
        try=$((try + 1))
    done
    rm -f "$err"
    printf '%s\n' "$out"
}

repo() { gh_retry repo view --json nameWithOwner --jq .nameWithOwner; }

# The id of the edge image run for this commit, once it exists (it starts with the push; the image job waits for the tests).
find_run() {
    gh_retry run list --workflow edge.yml --commit "$1" --limit 1 --json databaseId --jq '.[0].databaseId // empty'
}

# The commit of the newest edge run: when it isn't this one, a newer merge has replaced it.
newest_run_sha() {
    gh_retry run list --workflow edge.yml --limit 1 --json headSha --jq '.[0].headSha // empty'
}

# The main checkout at this commit, or a newer one it already has. Only ever a fast-forward.
move_main_checkout() {
    [ "$(git -C "$main" symbolic-ref -q --short HEAD)" = main ] || return 1
    git -C "$main" merge -q --ff-only "$1"
}

wait_and_deploy() {
    local sha="$1" short image run waited=0 conclusion last name built before
    short="${sha:0:7}"
    # Anything this function cannot recover from is told, once: `notified` stops a second message after a reported one.
    trap '[ -n "$notified" ] || notify error "the waiter for $short stopped unexpectedly (line $LINENO); the dev stack may be unchanged"' ERR
    name="$(repo)" || { notify error "could not ask GitHub for the repository; the dev stack is unchanged"; return 1; }
    image="ghcr.io/$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]'):sha-$short"
    say "waiting for the edge image of $short"
    while :; do
        run="$(find_run "$sha")" || { notify error "could not ask GitHub for the edge image run of $short; the dev stack is unchanged"; return 1; }
        [ -n "$run" ] && break
        if [ "$waited" -ge "$wait_seconds" ]; then
            notify error "no edge image run for $short after ${wait_seconds}s (CI failed, or never started)"
            return 1
        fi
        sleep 20
        waited=$((waited + 20))
    done
    waited=0
    while :; do
        gh run watch "$run" --exit-status >/dev/null 2>&1 || true
        conclusion="$(gh_retry run view "$run" --json conclusion --jq .conclusion)" || {
            notify error "could not read the edge image run of $short; the dev stack is unchanged"; return 1; }
        [ -n "$conclusion" ] && break          # empty: the run is not finished (the watch was cut off), so watch again
        if [ "$waited" -ge "$wait_seconds" ]; then
            notify error "the edge image run of $short did not finish within ${wait_seconds}s; the dev stack is unchanged"
            return 1
        fi
        sleep 20
        waited=$((waited + 20))
    done
    if [ "$conclusion" = "cancelled" ] && [ "$(newest_run_sha || true)" != "$sha" ]; then
        say "the edge image of $short was cancelled because a newer commit was pushed; that commit's image is deployed instead"
        return 0
    fi
    if [ "$conclusion" != "success" ]; then
        notify error "the edge image of $short did not publish ($conclusion); the dev stack is unchanged"
        return 1
    fi
    built="$(gh_retry run view "$run" --json jobs --jq '.jobs[] | select(.name == "image") | .conclusion')" || {
        notify error "could not read the edge image run of $short; the dev stack is unchanged"; return 1; }
    mkdir -p "$(dirname "$lock")" "$(dirname "$state")"
    (
        flock -w "$lock_seconds" 9 || { notify error "the deploy of $short waited ${lock_seconds}s for the lock ($lock) and gave up; the dev stack is unchanged"; exit 1; }
        git -C "$main" fetch -q origin 2>/dev/null || true
        last="$(cat "$state" 2>/dev/null || true)"
        if [ -n "$last" ] && [ "$last" != "$sha" ] && git -C "$main" merge-base --is-ancestor "$sha" "$last" 2>/dev/null; then
            say "skipping $short: a newer commit (${last:0:7}) is already deployed"
            exit 0
        fi
        before="$(git -C "$main" rev-parse HEAD)"
        if ! move_main_checkout "$sha"; then
            notify error "the main checkout ($main) can't move to $short (another branch, or edits in the way), so it was not deployed; the dev stack is unchanged"
            exit 1
        fi
        if [ "$built" = skipped ]; then
            if git -C "$main" diff --quiet "$before" "$sha" -- "${stack_files[@]}"; then
                notify info "$short needed no new image; the dev stack keeps running as it is"
                exit 0
            fi
            image="${image%:*}:edge"                     # nothing recorded yet: the last published image
            [ -z "$last" ] || image="${image%:*}:sha-${last:0:7}"
        fi
        say "deploying $image"
        if make -C "$main" up IMAGE="$image"; then
            # Not for a skipped image: $state names a commit that has one, and an older merge's waiter that finishes
            # later must still deploy its image.
            [ "$built" = skipped ] || echo "$sha" > "$state"
            notify info "dev stack is running $image"
        else
            notify error "deploying $image failed; see $log"
            exit 1
        fi
    ) 9>"$lock" || { notified=1; return 1; }       # the deploy said what went wrong itself
}

detach() {
    mkdir -p "$(dirname "$log")"
    if [ -n "${SHIP_FOREGROUND:-}" ]; then
        wait_and_deploy "$1"
    elif command -v systemd-run >/dev/null 2>&1 && systemd-run --user --quiet --collect \
            --unit="garagebooks-ship-${1:0:7}" --property=StandardOutput="append:$log" \
            --property=StandardError="append:$log" "$0" --wait "$1" 2>/dev/null; then
        echo "Merged. Waiting for the image in the background: tail -f $log"
    else
        setsid nohup "$0" --wait "$1" >>"$log" 2>&1 </dev/null &
        echo "Merged. Waiting for the image in the background: tail -f $log"
    fi
}

# ---- merging -----------------------------------------------------------------------------------------------------

declare -A head=()          # pull request -> the commit that was checked

check_ready() {
    local pr="$1" state draft base
    read -r state draft base "head[$pr]" < <(gh_retry pr view "$pr" --json state,isDraft,baseRefName,headRefOid \
        --jq '"\(.state) \(.isDraft) \(.baseRefName) \(.headRefOid)"') || die "could not read pull request $pr"
    [ "$state" = OPEN ] || die "pull request $pr is not open ($state)"
    [ "$draft" = false ] || die "pull request $pr is a draft; mark it ready first: gh pr ready $pr"
    [ "$base" = main ] || die "pull request $pr goes into $base, not main"
    gh pr checks "$pr" --required >/dev/null || die "pull request $pr has required checks that have not passed"
}

# Merge them all here, in order, without touching any branch or checkout. Sets $trial to the resulting commit, and
# $together when the combination needs its own test run.
trial_merge() {
    local pr out tree file files
    local -A seen=()
    together=""
    git -C "$main" fetch -q origin main || die "could not fetch main"
    trial="$(git -C "$main" rev-parse origin/main)"
    for pr in "$@"; do
        git -C "$main" fetch -q origin "refs/pull/$pr/head" || die "could not fetch pull request $pr"
        out="$(git -C "$main" merge-tree --write-tree --name-only --no-messages "$trial" "${head[$pr]}")" \
            || die "pull request $pr conflicts with main or one before it, in: $(tail -n +2 <<<"$out" | paste -sd' '). Nothing was merged"
        tree="$(head -n 1 <<<"$out")"
        files="$(git -C "$main" diff --name-only "origin/main...${head[$pr]}")"
        while IFS= read -r file; do
            case "$file" in ""|docs/*|changelog.d/*|*.md) continue ;; esac
            [ -z "${seen[$file]:-}" ] && [ "${file##*/}" != schema.sql ] || together=1
            seen[$file]=1
        done <<<"$files"
        trial="$(git -C "$main" -c user.name=ship -c user.email=ship@localhost commit-tree "$tree" \
            -p "$trial" -p "${head[$pr]}" -m "Trial merge of #$pr")"
    done
}

test_trial() {
    local dir rc=0
    dir="$(mktemp -d)"
    git -C "$main" worktree add -q --detach "$dir/trial" "$trial" || { rm -rf "$dir"; die "could not check out the trial merge"; }
    echo "These pull requests can affect each other: testing them together before merging."
    (cd "$dir/trial" && bash -c "${SHIP_TEST_CMD:-TEST_TESLAMATE=0 '$main/.venv/bin/python' -m pytest -q -n 3}") || rc=1
    git -C "$main" worktree remove --force "$dir/trial"
    rm -rf "$dir"
    [ "$rc" = 0 ] || die "the pull requests fail their tests together. Nothing was merged"
}

ship_prs() {
    local pr sha="" done="" failed=""
    for pr in "$@"; do [[ "$pr" =~ ^[0-9]+$ ]] || die "not a pull request number: $pr"; done
    for pr in "$@"; do check_ready "$pr"; done
    if [ "$#" -gt 1 ]; then
        trial_merge "$@"
        [ -z "$together" ] || test_trial
    fi
    for pr in "$@"; do
        # Tried again: GitHub takes a moment to work out that the next one still merges after the one before it.
        if ! gh_retry pr merge "$pr" --squash --match-head-commit "${head[$pr]}"; then failed="$pr"; break; fi
        done="$done $pr"
        sha="$(gh_retry pr view "$pr" --json mergeCommit --jq .mergeCommit.oid)" || sha=""
    done
    [ -z "$failed" ] || echo "ship: pull request $failed did not merge, so the batch stopped there. Merged:${done:- none}" >&2
    [ -n "$done" ] || exit 1
    [ -n "$sha" ] || die "merged$done, but GitHub has no merge commit for the last one yet; run: ship.sh --wait <commit>"
    detach "$sha"
    [ -z "$failed" ]
}

# Everything below is one function and the last line runs it and exits, so bash has read the whole script before it
# starts: a waiter keeps working when this file changes under it (a git pull in the main checkout, say).
ship() {
    case "${1:-}" in
        "") die "usage: ship.sh PR [PR...] | ship.sh --wait SHA" ;;
        --wait) [ -n "${2:-}" ] || die "--wait needs a commit"; wait_and_deploy "$2" ;;
        *) ship_prs "$@" ;;
    esac
}
ship "$@"; exit $?
