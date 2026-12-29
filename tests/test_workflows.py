"""Workflows that act on what is released. A scheduled run checks out the default branch unless told otherwise, so these name main explicitly."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


WORKFLOWS = {p.name: yaml.safe_load(p.read_text()) for p in sorted((ROOT / ".github" / "workflows").glob("*.yml"))}


def events(name):
    """What starts a workflow. YAML reads the key `on` as True."""
    on = WORKFLOWS[name][True]
    return on if isinstance(on, dict) else dict.fromkeys([on] if isinstance(on, str) else on)


def stages(name):
    """The same, in the words docs/workflow.md uses."""
    on = events(name)
    push = on.get("push") or {}
    words = {"PR": "pull_request" in on, "Merge": "branches" in push, "Tag": "tags" in push,
             "Schedule": "schedule" in on, "By hand": "workflow_dispatch" in on, "Called": "workflow_call" in on}
    return {word for word, starts in words.items() if starts}


def checkouts(name):
    jobs = WORKFLOWS[name]["jobs"]
    return [s for job in jobs.values() for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]


def test_the_teslamate_check_records_and_tags_from_main():
    """It branches from what it checked out, opens a pull request into main and can tag a candidate: from
    another branch that would carry its unreleased work into a release."""
    (step,) = checkouts("teslamate-compat.yml")
    assert step["with"]["ref"] == "main"


def test_the_weekly_security_scan_looks_at_the_released_code():
    (step,) = checkouts("security.yml")
    assert "schedule" in step["with"]["ref"] and "main" in step["with"]["ref"]


def test_the_edge_workflow_publishes_a_dev_build_and_never_a_release_tag():
    """Every green push to the default branch gets an image for the main dev stack. It must never take a tag an
    installation follows (rc, latest, a version), and it carries a dev version so the app doesn't look for updates."""
    text = (ROOT / ".github" / "workflows" / "edge.yml").read_text()
    workflow = yaml.safe_load(text)
    trigger = workflow.get("on", workflow.get(True))
    assert set(trigger) == {"push"}, "a push only: no pull request or workflow_run runs this with untrusted code"
    jobs = workflow["jobs"]
    assert jobs["test"]["uses"] == "./.github/workflows/ci.yml"
    # Merges close together make one image: a newer push cancels the run still building an older one.
    assert workflow["concurrency"] == {"group": "edge-image", "cancel-in-progress": True}
    job = jobs["image"]
    assert job["needs"] == ["test", "changes"]
    assert job["if"] == ("github.ref_name == github.event.repository.default_branch"
                         " && needs.changes.outputs.image == 'true'")
    decide = jobs["changes"]["steps"]
    assert decide[0]["with"]["fetch-depth"] == 0            # the last image's commit may be many merges back
    assert "scripts/image-needed.sh" in decide[-1]["run"] and ":edge" in decide[-1]["run"]
    assert job["permissions"]["packages"] == "write"
    for forbidden in (":latest", "value=latest", "latest=true", "type=semver", "value=rc"):
        assert forbidden not in text
    assert "type=raw,value=edge" in text and "type=raw,value=sha-" in text
    assert "linux/amd64" in text and "arm64" not in text
    assert "version=dev-" in text and "VERSION=${{ steps.version.outputs.version }}" in text
    pushes = [i for i, s in enumerate(job["steps"]) if s.get("with", {}).get("push") is True]
    scans = [i for i, s in enumerate(job["steps"]) if "trivy" in str(s.get("run", "")).lower()]
    assert scans and pushes and min(scans) < min(pushes)


def test_docs_sync_never_commits_to_a_feature_branch():
    """A bot commit on a pull request's branch left the author behind it, with CI waiting for approval. It runs
    by hand before a release, on main, and puts what it changes in a pull request of its own."""
    assert set(events("docs-sync.yml")) == {"workflow_dispatch"}
    (step,) = checkouts("docs-sync.yml")
    assert step["with"]["ref"] == "main"
    script = WORKFLOWS["docs-sync.yml"]["jobs"]["sync"]["steps"][-1]["run"]
    assert 'git push --force origin "HEAD:docs-sync/release"' in script and "gh pr create --base main" in script


def test_the_workflow_page_says_when_each_workflow_runs():
    """docs/workflow.md explains the process; the workflow files are the process. This keeps the two the same."""
    page = (ROOT / "docs" / "workflow.md").read_text()
    table = page[page.index("## What runs when"):]
    header = next(line for line in table.splitlines() if line.startswith("| Workflow"))
    columns = [c.strip() for c in header.strip("|").split("|")]
    documented = {}
    for line in table.splitlines():
        name = re.search(r"`([a-z-]+\.yml)`", line)
        if line.startswith("|") and name:
            cells = [c.strip() for c in line.strip("|").split("|")]
            documented[name.group(1)] = {col for col, cell in zip(columns, cells, strict=True) if cell == "yes"}
    assert documented == {name: stages(name) for name in WORKFLOWS}


def test_a_merge_starts_only_what_needs_the_merged_code():
    """The pull request ran the checks. A merge tests the combination once (edge), keeps CodeQL's baseline for later
    pull requests, and publishes changed docs. Anything else belongs to the release or a schedule."""
    assert {name for name in WORKFLOWS if "Merge" in stages(name)} == {"edge.yml", "codeql.yml", "docs.yml"}


def test_no_workflow_commits_to_main():
    """main takes pull requests only. A bot's own commits there also put every open pull request behind."""
    for name in WORKFLOWS:
        text = (ROOT / ".github" / "workflows" / name).read_text()
        assert not re.search(r"git .*push .*\b(HEAD:)?main\b", text), name
        assert "SCREENSHOTS_TOKEN" not in text, name


@pytest.mark.parametrize("name", ["ci.yml", "codeql.yml", "security.yml", "zap.yml"])
def test_a_new_push_to_a_pull_request_cancels_the_outdated_run_and_nothing_else(name):
    concurrency = WORKFLOWS[name]["concurrency"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    # Outside a pull request every run is its own group, so a release's or a merge's tests are never cancelled here.
    assert "github.event.pull_request.number || github.run_id" in concurrency["group"]
    assert "github.workflow" in concurrency["group"]


def test_a_release_attaches_the_bill_of_materials_of_the_image_it_published():
    """GitHub starts no workflow for a release made with a workflow's own token, so waiting for the `release` event
    never ran. The release calls it, with the digest it pushed."""
    assert "release" not in events("sbom.yml")
    job = WORKFLOWS["release.yml"]["jobs"]["sbom"]
    assert job["uses"] == "./.github/workflows/sbom.yml"
    assert set(job["needs"]) == {"image", "notes"}       # the release must exist before files are attached to it
    assert job["with"] == {"tag": "${{ github.ref_name }}", "digest": "${{ needs.image.outputs.digest }}"}
    for callee in WORKFLOWS["sbom.yml"]["jobs"].values():   # a called workflow can't hold more than its caller gives
        for scope, level in callee["permissions"].items():
            assert job["permissions"].get(scope) in (level, "write"), scope


def sbom_step(name):
    return next(s for s in WORKFLOWS["sbom.yml"]["jobs"]["sbom"]["steps"] if s.get("name") == name)


def test_the_published_boms_carry_their_vulnerabilities_less_those_the_vex_file_rules_out():
    """Viewers such as CycloneDX Sunshine show only what a BOM holds, so each published one embeds its findings, and
    a finding stated not_affected in vex/garagebooks.openvex.json is left out (that file says why)."""
    run = sbom_step("Add the vulnerabilities to each BOM")["run"]
    for bom in ("sbom-source.cdx.json", "sbom-image.cdx.json"):
        assert bom in run
    assert "--scanners vuln" in run and "--vex /vex/garagebooks.openvex.json" in run
    steps = [s.get("name") for s in WORKFLOWS["sbom.yml"]["jobs"]["sbom"]["steps"]]
    # Findings and usage are worked out from the inventory before it is replaced; the schema check sees the result.
    assert steps.index("Which flagged packages the app loads") < steps.index("Add the vulnerabilities to each BOM")
    assert steps.index("Add the vulnerabilities to each BOM") < steps.index(
        "Validate against the CycloneDX 1.7 schema (the version Trivy writes)")
    assert "A copy with vulnerabilities, for viewing" not in steps
