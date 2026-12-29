#!/usr/bin/env bash
# Commit what a workflow changed to BRANCH, open a pull request into main, and merge it once CI passes.
#
#   scripts/merge-bot-pr.sh BRANCH TITLE BODY_FILE
#
# The pull request's CI runs wait for approval (the workflow's bot is a first-time contributor, and main
# requires them). They appear one by one, so keep approving until the required checks are reported:
# asking once, after the first had appeared, found no checks and left pull requests open (#311).
# Needs GH_TOKEN and GITHUB_REPOSITORY, as a GitHub Actions step has.
set -euo pipefail
branch="$1" title="$2" body="$3"
wait="${BOT_PR_WAIT:-10}"

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -q -b "$branch"
git add -A
git commit -qm "$title"
git push -q origin "$branch"
gh pr create --base main --head "$branch" --title "$title" --body-file "$body"

required=0
for _ in $(seq 60); do
    for id in $(gh run list --branch "$branch" --event pull_request --json databaseId,conclusion \
            --jq '.[]|select(.conclusion=="action_required")|.databaseId'); do
        gh api -X POST "repos/$GITHUB_REPOSITORY/actions/runs/$id/approve" --silent || true
    done
    # 8 = checks pending; 0 = passed. Anything else: none reported yet (or one failed, which --watch reports).
    status=0
    gh pr checks "$branch" --required >/dev/null 2>&1 || status=$?
    if [ "$status" = 0 ] || [ "$status" = 8 ]; then required=1; break; fi
    sleep "$wait"
done
[ "$required" = 1 ] || { echo "merge-bot-pr: no required checks on $branch" >&2; exit 1; }
gh pr checks "$branch" --watch --required
gh pr merge "$branch" --squash --delete-branch
