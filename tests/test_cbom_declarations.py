"""GarageBooks's side of the CBOM: its declarations still match the code, and the one pinned version of cbom-kit is the
one the Makefile fetches and the workflow calls. The tool itself (and its tests) is cbom-kit's."""
import importlib.util
import json
import re

import pytest

from tests.test_workflows import ROOT, WORKFLOWS

CONFIG = ROOT / "cbom" / "config.json"
KIT = ROOT / ".dev" / "cbom-kit"
REF = (ROOT / "cbom" / "kit.ref").read_text()


def pinned_sha():
    return re.fullmatch(r"([0-9a-f]{40})  # v\d+\.\d+\.\d+\n", REF).group(1)


def test_the_kit_version_is_one_line_a_sha_and_the_release_it_is():
    assert pinned_sha()


def test_the_workflow_calls_the_kit_at_the_pinned_commit():
    uses = WORKFLOWS["cbom.yml"]["jobs"]["generate"]["uses"]
    assert uses == f"mattew124/cbom-kit/.github/workflows/cbom.yml@{pinned_sha()}"
    assert f"# {REF.split('# ')[1].strip()}" in (ROOT / ".github" / "workflows" / "cbom.yml").read_text()


@pytest.mark.skipif(not (KIT / "cbom.py").exists(), reason="run `make cbom-kit` to fetch the kit; the CBOM job in CI checks this too")
def test_every_declaration_still_points_at_code_that_says_what_it_claims():
    """A declared asset names the file and the text that shows it. If the code goes, the declaration must too.
    Also: every crypto module the code imports is covered, and every direct dependency is reviewed."""
    spec = importlib.util.spec_from_file_location("cbom_tool", KIT / "cbom.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert tool.check_problems(tool.load_config(CONFIG)) == []


def test_ci_fetches_the_kit_so_the_declarations_test_runs_there():
    steps = [step.get("run", "") for step in WORKFLOWS["ci.yml"]["jobs"]["test"]["steps"]]
    fetch = steps.index("make cbom-kit")
    assert any(run.startswith("pytest") for run in steps[fetch:])


def test_the_baseline_has_a_reason_for_every_accepted_finding():
    baseline = json.loads((ROOT / "cbom" / "baseline.json").read_text())
    for entry in baseline["accepted"]:
        assert len(entry["justification"]) > 20 and "TODO" not in entry["justification"], entry


def test_every_action_in_the_cbom_workflow_is_pinned_to_a_commit():
    for job in WORKFLOWS["cbom.yml"]["jobs"].values():
        for uses in [job.get("uses"), *(step.get("uses") for step in job.get("steps", []))]:
            if uses:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", uses), uses


def test_a_release_attaches_the_cbom_of_the_image_it_published():
    job = WORKFLOWS["release.yml"]["jobs"]["cbom"]
    assert job["uses"] == "./.github/workflows/cbom.yml"
    assert job["with"] == {"tag": "${{ github.ref_name }}", "digest": "${{ needs.image.outputs.digest }}"}
    for callee in WORKFLOWS["cbom.yml"]["jobs"].values():
        for scope, level in callee["permissions"].items():
            assert job["permissions"].get(scope) in (level, "write"), scope
