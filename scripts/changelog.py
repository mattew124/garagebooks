#!/usr/bin/env python3
"""A release's CHANGELOG.md entry, from the fragments in changelog.d/ (towncrier, set up in pyproject.toml).

  scripts/changelog.py VERSION    writes the entry (`make changelog VERSION=0.7.0-rc1`) and removes the
                                  fragments. Then add the opening paragraph by hand (docs/releasing.md).

Dependabot writes no fragment, so its package updates since the last tag are read from git."""

import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKER = "<!-- towncrier release notes start -->"


def _run(root, *args):
    return subprocess.run(args, cwd=root, check=True, capture_output=True, text=True).stdout


def dependency_updates(root):
    """Dependabot's "deps:" commits since the last tag. Its "ci:" bumps change nothing an installer runs."""
    tag = _run(root, "git", "describe", "--tags", "--abbrev=0").strip()
    subjects = _run(root, "git", "log", f"{tag}..HEAD", r"--author=dependabot\[bot\]", "--reverse", "--format=%s")
    updates = [s.removeprefix("deps: ") for s in subjects.splitlines() if s.startswith("deps: ")]
    return [u[:1].upper() + u[1:] for u in updates]


def build(version, today, summary="", root=ROOT):
    for number, update in enumerate(dependency_updates(root)):
        (root / "changelog.d" / f"+dependabot-{number:03}.dependencies.md").write_text(update + "\n")
    _run(root, sys.executable, "-m", "towncrier", "build", "--yes", "--version", version, "--date", today)
    if summary:
        path = root / "CHANGELOG.md"
        heading = f"## {version} - {today}\n\n"
        path.write_text(path.read_text().replace(heading, f"{heading}{summary}\n\n", 1))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    build(sys.argv[1].removeprefix("v"), date.today().isoformat())
