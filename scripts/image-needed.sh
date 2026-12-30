#!/usr/bin/env bash
# Does this commit need a new edge image? Prints true or false. .github/workflows/edge.yml asks before building,
# and scripts/ship.sh deploys no new image when the answer was false.
#
#   scripts/image-needed.sh BASE HEAD    BASE: the commit of the last published image, not just the one before HEAD
#                                        (a newer merge cancels an older one's run, so that code has no image yet)
#
# Only what goes into the image (the Dockerfile's COPY lines) or changes how it is built is listed. A BASE that is
# missing or not in HEAD's history also means true. Files the dev stack reads from the checkout need no image:
# scripts/ship.sh restarts the stack for those.
set -euo pipefail
base="${1:-}" head="${2:?usage: image-needed.sh BASE HEAD}"

if [ -z "$base" ] || ! git merge-base --is-ancestor "$base" "$head" 2>/dev/null; then echo true; exit 0; fi

# --no-renames: a file moved out of the app counts as removed from it. A list, not a pipe: a failed diff must stop.
files="$(git diff --name-only --no-renames "$base" "$head")"
while IFS= read -r file; do
    case "$file" in
        garagebooks/*|grafana/*.json|gunicorn.conf.py|requirements.txt|Dockerfile|.dockerignore|.github/workflows/edge.yml)
            echo true
            exit 0 ;;
    esac
done <<<"$files"
echo false
