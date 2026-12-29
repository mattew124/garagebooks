#!/usr/bin/env bash
# Does this commit need a new edge image? Prints true or false. .github/workflows/edge.yml asks before building,
# and scripts/ship.sh leaves the dev stack alone when the answer was false.
#
#   scripts/image-needed.sh BASE HEAD    BASE: the commit of the last published image, not just the one before HEAD
#                                        (a newer merge cancels an older one's run, so that code has no image yet)
#
# Only files that reach neither the image nor the running dev stack are listed. Anything else, a BASE that is
# missing or not in HEAD's history, means true.
set -euo pipefail
base="${1:-}" head="${2:?usage: image-needed.sh BASE HEAD}"

if [ -z "$base" ] || ! git merge-base --is-ancestor "$base" "$head" 2>/dev/null; then echo true; exit 0; fi

# --no-renames: a file moved out of the app counts as removed from it. A list, not a pipe: a failed diff must stop.
files="$(git diff --name-only --no-renames "$base" "$head")"
while IFS= read -r file; do
    case "$file" in
        garagebooks/*) ;;                       # all of it is copied into the image, its Markdown included
        tests/fake_connector.py) ;;             # the dev stack's stand-in runs it from the checkout
        ""|docs/*|changelog.d/*|tests/*|*.md|LICENSE|zensical.toml|requirements-docs.txt) continue ;;
    esac
    echo true
    exit 0
done <<<"$files"
echo false
