"""scripts/changelog.py: a release's entry is built from the fragments in changelog.d/ (towncrier), plus the
dependency updates Dependabot merged, which nobody writes a fragment for."""
import importlib.util
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
changelog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(changelog)

OLD = "## 0.4.0-rc1 - 2026-11-15\n\nold\n"


def git(tree, *args, author="Owner"):
    subprocess.run(["git", "-C", str(tree), "-c", "user.name=Owner", "-c", "user.email=o@example.com", *args,
                    *(["--author", f"{author} <a@example.com>"] if args[0] == "commit" else [])],
                   check=True, capture_output=True)


@pytest.fixture()
def tree(tmp_path):
    (tmp_path / "changelog.d").mkdir()
    shutil.copy(ROOT / "changelog.d" / "template.md.jinja", tmp_path / "changelog.d")
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    (tmp_path / "CHANGELOG.md").write_text(f"# Changelog\n\nintro\n\n{changelog.MARKER}\n\n{OLD}")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "deps: bump before-the-tag", author="dependabot[bot]")
    git(tmp_path, "tag", "v0.4.0-rc1")
    return tmp_path


def fragment(tree, name, text):
    (tree / "changelog.d" / name).write_text(text + "\n")


def test_entries_are_grouped_under_subheadings_with_breaking_changes_first(tree):
    for kind in ("dependencies", "security", "fixed", "changed", "added", "breaking"):
        fragment(tree, f"+x.{kind}.md", f"A {kind} entry\nover two lines.")
    changelog.build("0.4.0-rc2", "2026-11-20", root=tree)
    text = (tree / "CHANGELOG.md").read_text()
    entry = text.split(changelog.MARKER)[1].split("## 0.4.0-rc1")[0]
    assert [line for line in entry.splitlines() if line.startswith("#")] == [
        "## 0.4.0-rc2 - 2026-11-20", "### Breaking changes", "### Added", "### Changed",
        "### Fixed", "### Security", "### Dependency updates"]
    assert "### Added\n\n- A added entry\n  over two lines.\n\n### Changed" in entry
    assert entry.endswith("over two lines.\n\n") and text.endswith(OLD)
    assert [p.name for p in (tree / "changelog.d").iterdir()] == ["template.md.jinja"]


def test_dependabot_updates_since_the_last_tag_are_listed_but_not_its_ci_bumps(tree):
    for subject, author in (("deps: bump flask from 1 to 2 (#9)", "dependabot[bot]"),
                            ("ci: bump actions/checkout", "dependabot[bot]"),
                            ("deps: pin something by hand", "Owner")):
        git(tree, "commit", "--allow-empty", "-qm", subject, author=author)
    changelog.build("0.4.0-rc2", "2026-11-20", root=tree)
    entry = (tree / "CHANGELOG.md").read_text().split("## 0.4.0-rc1")[0]
    assert "### Dependency updates\n\n- Bump flask from 1 to 2 (#9)\n" in entry
    for absent in ("before-the-tag", "checkout", "by hand"):
        assert absent not in entry


def test_a_summary_opens_the_entry(tree):
    fragment(tree, "+x.fixed.md", "A fix.")
    changelog.build("0.4.0-rc2", "2026-11-20", summary="Why it matters.", root=tree)
    assert "## 0.4.0-rc2 - 2026-11-20\n\nWhy it matters.\n\n### Fixed\n" in (tree / "CHANGELOG.md").read_text()


@pytest.mark.parametrize("path", sorted((ROOT / "changelog.d").glob("+*")), ids=lambda p: p.name)
def test_each_waiting_fragment_has_a_known_type_and_no_heading_of_its_own(path):
    """The file's name chooses the subheading: towncrier would drop an unknown type, and a label in the text
    ("**Fixed:**") would repeat or contradict the subheading."""
    types = {t["directory"] for t in tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["towncrier"]["type"]}
    assert path.name.split(".")[-2:-1][0] in types and path.suffix == ".md"
    assert not re.match(r"#|\*\*[A-Z]\w+:\*\*", path.read_text())
