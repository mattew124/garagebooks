"""The Claude Code Stop hook (.claude/hooks/on-stop.sh): a session may not finish while ruff or vulture
finds something, but it gives up after three tries so a session can't loop on a finding it can't fix.
Run against a scratch project whose .venv holds stub linters."""

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".claude" / "hooks" / "on-stop.sh"
SETTINGS = ROOT / ".claude" / "settings.json"


@pytest.fixture
def project(tmp_path):
    bin_dir = tmp_path / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    for tool in ("ruff", "vulture"):
        stub = bin_dir / tool
        # Fails, printing a finding, while a file named <tool>.fail exists in the project.
        stub.write_text(f'#!/bin/sh\nif [ -f "{tmp_path}/{tool}.fail" ]; then echo "x.py:1: {tool} finding"; exit 1; fi\n')
        stub.chmod(0o755)
    return tmp_path


def stop(project, session="s1"):
    return subprocess.run(["bash", str(HOOK)], input=json.dumps({"session_id": session, "hook_event_name": "Stop"}),
                          capture_output=True, text=True, cwd=project, env={"PATH": "/usr/bin:/bin",
                                                                             "CLAUDE_PROJECT_DIR": str(project)},
                          check=False)


@pytest.mark.parametrize("failing", [[], ["ruff"], ["vulture"], ["ruff", "vulture"]],
                         ids=["clean", "ruff", "vulture", "both"])
def test_a_finding_keeps_the_session_going(project, failing):
    for tool in failing:
        (project / f"{tool}.fail").touch()
    result = stop(project)
    assert result.returncode == (2 if failing else 0)
    for tool in ("ruff", "vulture"):
        assert (f"{tool} finding" in result.stderr) == (tool in failing)


def test_no_venv_lets_the_session_stop(tmp_path):
    result = stop(tmp_path)
    assert result.returncode == 0
    assert result.stderr == ""


def test_it_gives_up_after_three_tries_and_says_so(project):
    (project / "ruff.fail").touch()
    assert [stop(project).returncode for _ in range(3)] == [2, 2, 2]
    result = stop(project)
    assert result.returncode == 0
    assert "ruff" in json.loads(result.stdout)["systemMessage"]


def test_each_session_counts_its_own_tries(project):
    (project / "ruff.fail").touch()
    for _ in range(3):
        stop(project, "s1")
    assert stop(project, "s2").returncode == 2


def test_a_clean_stop_resets_the_count(project):
    (project / "ruff.fail").touch()
    for _ in range(3):
        stop(project)
    (project / "ruff.fail").unlink()
    assert stop(project).returncode == 0
    (project / "ruff.fail").touch()
    assert stop(project).returncode == 2


def test_a_session_id_cannot_name_a_path_outside_the_counter_folder(project):
    (project / "ruff.fail").touch()
    stop(project, "../../escape")
    assert not (project.parent / "escape").exists()
    assert not any(project.parent.glob("*escape*"))


def test_settings_run_the_hook_on_stop():
    hooks = json.loads(SETTINGS.read_text())["hooks"]["Stop"]
    commands = [(h["command"], h.get("args")) for entry in hooks for h in entry["hooks"]]
    assert ("bash", ["${CLAUDE_PROJECT_DIR}/.claude/hooks/on-stop.sh"]) in commands


@pytest.mark.parametrize("rule", [
    "Bash(git push --no-verify*)",
    "Bash(git reset --hard*)",
    "Bash(gh pr merge * --admin*)",
    "Bash(git push * main)",
    "Edit(/docs/images/**)",
    "Edit(/.claude/hooks/**)",
    "Edit(/.claude/settings*.json)",
    "Read(./.env)",
])
def test_settings_deny(rule):
    assert rule in json.loads(SETTINGS.read_text())["permissions"]["deny"]


def test_merging_is_not_denied():
    """Merging into main is pre-approved once CI is green (make ship); only the bypass is denied."""
    deny = json.loads(SETTINGS.read_text())["permissions"]["deny"]
    assert not [rule for rule in deny if rule.startswith("Bash(gh pr merge") and "--admin" not in rule]
