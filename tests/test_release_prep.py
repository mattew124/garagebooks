"""scripts/release_prep.sh: the files of a release's pull request, the changelog entry and the docs screenshots.
`gh` and the changelog script are stubs; the checkout is a scratch repository with an origin."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GH = r"""#!/usr/bin/env bash
echo "gh $*" >> "$STUB_LOG"
case "$1 $2" in
  "workflow run") touch "$STUB_DIR/started" ;;
  "run list") if [ -e "$STUB_DIR/started" ]; then echo 22; else echo 11; fi ;;
  "run watch") exit "${WATCH_RC:-0}" ;;
  "run view") echo "$RUN_SHA" ;;
  "run download") echo new > docs/images/page.png ;;
esac
"""


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=cwd,
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture()
def checkout(tmp_path):
    git(tmp_path, "init", "-q", "--bare", "-b", "main", "origin.git")
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", "origin.git", "repo")
    git(repo, "checkout", "-q", "-B", "main")
    for folder in ("scripts", "docs/images", ".venv/bin"):
        (repo / folder).mkdir(parents=True)
    if (ROOT / "scripts" / "release_prep.sh").exists():
        shutil.copy(ROOT / "scripts" / "release_prep.sh", repo / "scripts" / "release_prep.sh")
    (repo / "docs/images/page.png").write_text("old")
    (repo / "CHANGELOG.md").write_text("old")
    (repo / ".gitignore").write_text(".venv/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "init")
    git(repo, "push", "-q", "origin", "main")
    python = repo / ".venv/bin/python"
    python.write_text('#!/bin/sh\necho "$2" > CHANGELOG.md\n')
    python.chmod(0o755)
    git(repo, "checkout", "-q", "-b", "release/1.2.3")
    return repo


def prep(repo, tmp_path, *args, **env):
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    for name, body in (("gh", GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    log = tmp_path / "log"
    log.touch()
    r = subprocess.run(["bash", "scripts/release_prep.sh", *args], cwd=repo, capture_output=True, text=True, timeout=30,
                       env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "STUB_LOG": str(log),
                            "STUB_DIR": str(tmp_path), "RUN_SHA": git(repo, "rev-parse", "HEAD"), **env}, check=False)
    return r, log.read_text()


def test_it_writes_the_changelog_entry_and_fetches_the_screenshots(checkout, tmp_path):
    r, calls = prep(checkout, tmp_path, "1.2.3")
    assert r.returncode == 0, r.stderr
    assert (checkout / "CHANGELOG.md").read_text().strip() == "1.2.3"
    assert (checkout / "docs/images/page.png").read_text().strip() == "new"
    assert "gh run download 22" in calls, "the run it started, not the one before"
    assert git(checkout, "rev-parse", "HEAD") == git(checkout, "rev-parse", "origin/main"), "you review and commit"


@pytest.mark.parametrize("state", ["on-main", "edited", "behind-main", "no-version"])
def test_it_refuses_to_start_from_anything_but_a_clean_new_branch(checkout, tmp_path, state):
    args = ["1.2.3"]
    if state == "on-main":
        git(checkout, "checkout", "-q", "main")
    elif state == "edited":
        (checkout / "CHANGELOG.md").write_text("mine")
    elif state == "behind-main":
        git(checkout, "commit", "-q", "--allow-empty", "-m", "newer")
        git(checkout, "push", "-q", "origin", "HEAD:main")
        git(checkout, "reset", "-q", "--hard", "HEAD~1")
    else:
        args = []
    before = (checkout / "CHANGELOG.md").read_text()
    r, calls = prep(checkout, tmp_path, *args)
    assert r.returncode != 0 and r.stderr
    assert "workflow run" not in calls
    assert (checkout / "CHANGELOG.md").read_text() == before


@pytest.mark.parametrize("env", [{"WATCH_RC": "1"}, {"RUN_SHA": "f" * 40}], ids=["run-failed", "main-moved-on"])
def test_screenshots_that_failed_or_show_other_code_change_nothing(checkout, tmp_path, env):
    r, _ = prep(checkout, tmp_path, "1.2.3", **env)
    assert r.returncode != 0 and r.stderr
    assert git(checkout, "status", "--porcelain") == ""
