#!/usr/bin/env python3
"""Test the releases people run against a TeslaMate release, and record those that pass.

  scripts/confirm_releases.py VERSION      e.g. 4.6.0

For the newest stable release and the newest release of all (a candidate): unless its image already lists
VERSION, or compatibility.json already records it, check the tag out, run that release's own suite against
VERSION (its scripts/teslamate-compat.sh) and record a pass in compatibility.json, which the running app
reads (garagebooks/confirmed.py). Exit status 1 if a release failed. Needs git, docker and the network.
"""

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import auto_rc

ROOT = Path(__file__).resolve().parent.parent
RECORD = ROOT / "compatibility.json"


def releases(tags):
    """The newest stable tag and the newest tag, candidates included."""
    ordered = sorted((t for t in tags if auto_rc.TAG.match(t)), key=_key)
    stable = [t for t in ordered if "-rc" not in t]
    return list(dict.fromkeys(stable[-1:] + ordered[-1:]))


def _key(tag):
    major, minor, patch, rc = auto_rc.TAG.match(tag).groups()
    return int(major), int(minor), int(patch), float("inf") if rc is None else int(rc)


def built_in_version(tag):
    """The TeslaMate release a tag's image was tested with."""
    source = subprocess.run(["git", "show", f"{tag}:garagebooks/compat.py"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout
    return re.search(r'^TESTED_TESLAMATE = "([^"]+)"', source, re.MULTILINE)[1]


def test_release(tag, version):
    """Run the tag's own suite against TeslaMate VERSION. -> VERSION's newest migration, or None on a failure."""
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "release"
        subprocess.run(["git", "worktree", "add", "--detach", str(tree), tag], cwd=ROOT, check=True)
        try:
            subprocess.run([sys.executable, "-m", "venv", ".venv"], cwd=tree, check=True)
            subprocess.run([".venv/bin/pip", "install", "-q", "-r", "requirements-dev.txt"], cwd=tree, check=True)
            run = subprocess.run(["scripts/teslamate-compat.sh", version], cwd=tree,
                                 stdout=subprocess.PIPE, text=True, check=False)
            print(run.stdout, flush=True)
            found = re.search(r"newest migration is (\d+)", run.stdout)
            # 0 = passed; 2 = passed, and newer than the release lists.
            return int(found[1]) if found and run.returncode in (0, 2) else None
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(tree)], cwd=ROOT, check=False)


def confirm(version, tags, path, built_in=built_in_version, test=test_release):
    record = json.loads(path.read_text())
    status = 0
    for tag in releases(tags):
        release = tag.removeprefix("v")
        if built_in(tag) == version or record.get(release, {}).get("teslamate") == version:
            continue
        migration = test(tag, version)
        if migration is None:
            print(f"confirm: {tag} FAILED against TeslaMate {version}")
            status = 1
            continue
        record[release] = {"teslamate": version, "migration": migration}
        path.write_text(json.dumps(record, indent=2) + "\n")
        print(f"confirm: {tag} passed against TeslaMate {version}; recorded")
    return status


def main(argv):
    if len(argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[1]):
        sys.exit(__doc__)
    tags = subprocess.run(["git", "tag"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    sys.exit(confirm(argv[1], tags, RECORD))


if __name__ == "__main__":
    main(sys.argv)
