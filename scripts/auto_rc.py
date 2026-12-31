#!/usr/bin/env python3
"""Which release candidate the TeslaMate compatibility workflow may tag by itself.

  scripts/auto_rc.py record VERSION PREVIOUS   adds the TeslaMate compatibility fragment to changelog.d/.
  scripts/auto_rc.py prepare   builds CHANGELOG.md's entry for the next candidate, and prints
                               its tag (v0.4.0-rc2). Prints nothing, and changes nothing, when the next tag
                               isn't unambiguous: the owner releases then.

The rule (docs/releasing.md): fixes found while testing a candidate go in the next candidate of the same
version, so after a candidate it is the next rcN. A PATCH only follows a stable release, and only a
compatibility entry may go out as one: any other fragment is a feature or a fix the owner
sizes, so the pull request is left for them."""

import re
import subprocess
import sys
from datetime import date

import changelog

SUMMARY = "A release candidate made automatically after the tests passed against the latest TeslaMate release."
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-rc(\d+))?$")
COMPAT_ENTRY = "**TeslaMate "     # what `teslamate-compat.sh --record` writes


def unreleased(root=changelog.ROOT):
    """The entries waiting for a release: the text of each fragment."""
    return [p.read_text() for p in sorted((root / "changelog.d").glob("+*.md"))]


def next_tag(tags, entries):
    """The tag to release, or None when it needs the owner's decision."""
    if not entries:
        return None
    parsed = []
    for tag in tags:
        m = TAG.match(tag)
        if m:       # a stable release sorts after its own candidates
            parsed.append(((int(m[1]), int(m[2]), int(m[3])), float("inf") if m[4] is None else int(m[4])))
    if not parsed:
        return None
    (major, minor, patch), rc = max(parsed)
    if rc != float("inf"):
        return f"v{major}.{minor}.{patch}-rc{rc + 1}"
    if all(entry.startswith(COMPAT_ENTRY) for entry in entries):
        return f"v{major}.{minor}.{patch + 1}-rc1"
    return None


def record(version, previous, root=changelog.ROOT):
    """The fragment `teslamate-compat.sh --record` adds. Not again once a release holds it."""
    if f"**TeslaMate {version}.**" in (root / "CHANGELOG.md").read_text():
        return
    (root / "changelog.d" / f"+teslamate-{version}.changed.md").write_text(
        f"{COMPAT_ENTRY}{version}.** Tested with TeslaMate {version} (it was {previous}). Nothing to do on upgrade: "
        f"pull the new image. A TeslaMate database up to that release no longer has its figures held back.\n")


def main(argv):
    if len(argv) == 4 and argv[1] == "record":
        record(argv[2], argv[3])
        return
    if argv[1:] != ["prepare"]:
        sys.exit(__doc__)
    tags = subprocess.run(["git", "tag"], capture_output=True, text=True, check=True).stdout.split()
    tag = next_tag(tags, unreleased())
    if tag:
        changelog.build(tag.removeprefix("v"), date.today().isoformat(), summary=SUMMARY)
        print(tag)


if __name__ == "__main__":
    main(sys.argv)
