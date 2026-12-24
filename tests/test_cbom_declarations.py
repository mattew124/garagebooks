"""GarageBooks's side of the CBOM: its declarations still match the code, the workflow pins what the config pins,
and the generic tool (tools/cbom) stays free of anything specific to this project."""
import importlib.util
import json
import re

from tests.test_workflows import ROOT, WORKFLOWS

TOOL = ROOT / "tools" / "cbom"
CONFIG = ROOT / "cbom" / "config.json"


def load_tool():
    spec = importlib.util.spec_from_file_location("cbom_tool", TOOL / "cbom.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_declaration_still_points_at_code_that_says_what_it_claims():
    """A declared asset names the file and the text that shows it. If the code goes, the declaration must too.
    Also: every crypto module the code imports is covered, and every direct dependency is reviewed."""
    tool = load_tool()
    config = tool.load_config(CONFIG)
    assert tool.check_problems(config) == []


def test_the_baseline_has_a_reason_for_every_accepted_finding():
    baseline = json.loads((ROOT / "cbom" / "baseline.json").read_text())
    for entry in baseline["accepted"]:
        assert len(entry["justification"]) > 20 and "TODO" not in entry["justification"], entry


def test_the_workflow_runs_the_codeql_bundle_the_config_pins():
    text = (ROOT / ".github" / "workflows" / "cbom.yml").read_text()
    config = json.loads(CONFIG.read_text())
    assert config["codeql"]["bundle"] in text
    assert f"v{config['tools']['codeql']}" in config["codeql"]["bundle"]


def test_the_generic_tool_names_neither_this_project_nor_an_installation():
    for path in TOOL.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text().lower()
            assert "garagebooks" not in text, path
            assert not re.search(r"\b(?:10|192\.168)\.\d+\.\d+", text), path


def test_every_action_in_the_cbom_workflow_is_pinned_to_a_commit():
    for job in WORKFLOWS["cbom.yml"]["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_a_release_attaches_the_cbom_of_the_image_it_published():
    job = WORKFLOWS["release.yml"]["jobs"]["cbom"]
    assert job["uses"] == "./.github/workflows/cbom.yml"
    assert job["with"] == {"tag": "${{ github.ref_name }}", "digest": "${{ needs.image.outputs.digest }}"}
    for callee in WORKFLOWS["cbom.yml"]["jobs"].values():
        for scope, level in callee["permissions"].items():
            assert job["permissions"].get(scope) in (level, "write"), scope
