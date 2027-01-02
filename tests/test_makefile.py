"""The Makefile is the front door to the dev tooling: every `scripts/dev.sh` command has a target, the
arguments pass through, and the docs name `make`, not the script. Dry runs only (`make -n`): no docker."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# dev.sh commands whose make target has another name.
RENAMED = {"screenshots": "demo-screenshots"}


def make(*args):
    return subprocess.run(["make", "-n", *args], cwd=ROOT, capture_output=True, text=True, check=False)


def dev_commands():
    script = (ROOT / "scripts/dev.sh").read_text()
    case = script[script.rindex('case "${1'):]
    return set(re.findall(r"^\s{4}([a-z][a-z-]+)\)", case, re.M))


def test_every_dev_command_has_a_target():
    missing = [c for c in sorted(dev_commands()) if make(RENAMED.get(c, c)).returncode != 0]
    assert missing == []


def test_every_target_is_listed_by_help():
    text = (ROOT / "Makefile").read_text()
    targets = re.findall(r"^([a-z][a-z-]*):.*## ", text, re.M)
    assert targets, "targets carry a `## description` comment"
    helped = subprocess.run(["make", "help"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    assert [t for t in targets if not re.search(rf"^\s*{t}\s", helped, re.M)] == []


def test_arguments_pass_through():
    assert "dev.sh up --image ghcr.io/x/y@sha256:1" in make("up", "IMAGE=ghcr.io/x/y@sha256:1").stdout
    out = make("test-browser", "ONEDRIVE=1", "FAILED=1", "ONLY=header").stdout
    assert "--onedrive" in out and "--failed" in out and "--only header" in out
    assert "sample-expenses clear" in make("sample-expenses-clear").stdout
    assert "prune --dry-run" in make("prune", "DRY_RUN=1").stdout
    assert "auto-prune on" in make("auto-prune-on").stdout
    assert "auto-sweep on" in make("auto-sweep-on").stdout
    assert "dev.sh demo up" in make("demo-up").stdout
    assert "ship.sh 12" in make("ship", "PR=12").stdout
    assert "ship.sh  12 15 14" in make("ship", "PRS=12 15 14").stdout


def test_docs_use_make_not_the_script():
    for name in ("CLAUDE.md", ".github/CONTRIBUTING.md", "docs/releasing.md", "docs/development.md", ".github/pull_request_template.md"):
        text = (ROOT / name).read_text()
        # The script is named once, where development.md explains what sits behind the Makefile.
        allowed = 3 if name == "docs/development.md" else 0
        assert len(re.findall(r"scripts/dev\.sh \w", text)) <= allowed, name
