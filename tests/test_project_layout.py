"""docs/project-layout.md names every tracked file, and nothing that isn't there."""
import re
import subprocess

from tests.test_dev_stack import ROOT

# Folders described as a whole: their files are one of a kind and come and go.
AS_A_WHOLE = ("changelog.d/+", "docs/images/")


def listed():
    """The page's paths: a `## `folder/`` heading, then a table row per file in it."""
    folder, paths = "", []
    for line in (ROOT / "docs/project-layout.md").read_text().splitlines():
        if line.startswith("## "):
            heading = re.match(r"## `(.+/)`", line)
            folder = heading[1] if heading else ""
        elif row := re.match(r"\| `([^`]+)` \|", line):
            paths.append(folder + row[1])
    return paths


def tracked():
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return {path for path in out.splitlines() if (ROOT / path).exists()}


def test_every_file_is_in_the_project_layout():
    assert sorted(p for p in tracked() - set(listed()) if not p.startswith(AS_A_WHOLE)) == []


def test_the_project_layout_names_only_files_that_exist_once():
    paths = listed()
    assert sorted(p for p in paths if p not in tracked()) == []
    assert sorted({p for p in paths if paths.count(p) > 1}) == []
