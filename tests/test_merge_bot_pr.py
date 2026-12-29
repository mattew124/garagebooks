"""scripts/merge-bot-pr.sh: it keeps approving a bot pull request's runs until the required checks are there.
`git` and `gh` are stand-ins that log what they were asked."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "merge-bot-pr.sh"

# `gh pr checks --required` reports nothing (exit 1) until the runs have been looked at APPEARS times.
GH = """#!/bin/sh
echo "gh $*" >> "$STUB_LOG"
case "$*" in
    "run list"*) echo 7 ;;
    "pr checks"*--watch*) exit 0 ;;
    "pr checks"*) [ "$(grep -c '^gh run list' "$STUB_LOG")" -ge "$APPEARS" ] && exit 8; exit 1 ;;
esac
"""


def run(tmp_path, appears):
    for name, body in (("gh", GH), ("git", '#!/bin/sh\necho "git $*" >> "$STUB_LOG"\n')):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    log = tmp_path / "log"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "STUB_LOG": str(log), "APPEARS": str(appears),
           "GITHUB_REPOSITORY": "o/r", "BOT_PR_WAIT": "0"}
    result = subprocess.run([str(SCRIPT), "compat/x", "Title", "body.md"], env=env, capture_output=True,
                            text=True, check=False)
    return result, log.read_text().splitlines()


@pytest.mark.parametrize("appears", [1, 3], ids=["at-once", "after-a-while"])
def test_it_merges_once_the_required_checks_appear_approving_each_time(tmp_path, appears):
    result, log = run(tmp_path, appears)
    assert result.returncode == 0, result.stderr
    assert sum("/runs/7/approve" in line for line in log) == appears
    assert log[-1].startswith("gh pr merge compat/x --squash")


def test_it_does_not_merge_when_no_check_is_ever_reported(tmp_path):
    result, log = run(tmp_path, 1000)
    assert result.returncode == 1 and "no required checks" in result.stderr
    assert not [line for line in log if line.startswith("gh pr merge")]
