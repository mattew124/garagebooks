"""scripts/dev.sh keeps CLAUDE.local.md a copy of CLAUDE_LOCAL_SOURCE in the main checkout only. A worktree under it
loads that copy as an ancestor file, so a copy of its own would load the same notes twice."""
import os
import subprocess

import pytest

from tests.test_dev_setup import make_checkout


def run_setup(cwd, stubs, source, log):
    env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "STUB_LOG": str(log), "CLAUDE_LOCAL_SOURCE": str(source)}
    env.pop("PUBLIC_HOST", None)
    result = subprocess.run(["bash", "scripts/dev.sh", "setup"], cwd=cwd, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def trees(tmp_path):
    tree, stubs = make_checkout(tmp_path)
    (tree / ".gitignore").write_text("CLAUDE.local.md\n.venv\n.dev\n")
    git(tree, "add", ".")
    git(tree, "commit", "-q", "-m", "x")
    worktree = tmp_path / "wt"
    git(tree, "worktree", "add", "-q", "-b", "feature", str(worktree))
    source = tmp_path / "notes.md"
    source.write_text("private notes\n")
    return tree, worktree, stubs, source, tmp_path / "log"


def test_the_main_checkout_gets_a_copy_of_the_notes(trees):
    tree, _, stubs, source, log = trees
    run_setup(tree, stubs, source, log)
    assert (tree / "CLAUDE.local.md").read_text() == "private notes\n"


def test_a_worktree_gets_no_copy(trees):
    _, worktree, stubs, source, log = trees
    run_setup(worktree, stubs, source, log)
    assert not (worktree / "CLAUDE.local.md").exists()


def test_a_worktrees_leftover_identical_copy_is_removed(trees):
    _, worktree, stubs, source, log = trees
    (worktree / "CLAUDE.local.md").write_text("private notes\n")
    out = run_setup(worktree, stubs, source, log)
    assert not (worktree / "CLAUDE.local.md").exists()
    assert "removed" in out


def test_a_worktrees_own_different_notes_are_left_alone(trees):
    _, worktree, stubs, source, log = trees
    (worktree / "CLAUDE.local.md").write_text("my own notes\n")
    run_setup(worktree, stubs, source, log)
    assert (worktree / "CLAUDE.local.md").read_text() == "my own notes\n"
