#!/bin/bash
# Claude Code Stop hook (registered in .claude/settings.json): a session may not finish while ruff or
# vulture finds something, the two checks CI's lint job fails on that take under a second here. Exit 2
# hands the findings back to Claude to fix. After three tries in one session it lets the session stop,
# with a message, so a finding it can't fix doesn't loop. tests/test_stop_hook.py covers it.
set -uo pipefail

project="${CLAUDE_PROJECT_DIR:-$PWD}"
cd "$project" || exit 0
[ -x .venv/bin/ruff ] && [ -x .venv/bin/vulture ] || exit 0   # no `make setup` yet: nothing to check with

# The hook's input is JSON on stdin; only the session id is used, reduced to characters safe in a file name.
session="$(sed -n 's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | tr -cd 'A-Za-z0-9_-')"
counter="$project/.dev/stop-hook/${session:-unknown}"

findings="$(.venv/bin/ruff check -q . 2>&1)"; ruff=$?
findings+="$(.venv/bin/vulture 2>&1)"; vulture=$?
if [ "$ruff" -eq 0 ] && [ "$vulture" -eq 0 ]; then
    rm -f "$counter"
    exit 0
fi

mkdir -p "${counter%/*}"
tries=$(( $(cat "$counter" 2>/dev/null || echo 0) + 1 ))
if [ "$tries" -gt 3 ]; then
    rm -f "$counter"
    failed="$( { [ "$ruff" -ne 0 ] && echo ruff; [ "$vulture" -ne 0 ] && echo vulture; } | paste -sd ' ')"
    printf '{"systemMessage": "Stop hook: %s still failing after 3 tries; stopping anyway. CI lint will fail."}\n' "$failed"
    exit 0
fi
echo "$tries" > "$counter"
{
    echo "Lint is not clean (try $tries of 3). Fix these before finishing; CI's lint job fails on them:"
    echo "$findings"
} >&2
exit 2
