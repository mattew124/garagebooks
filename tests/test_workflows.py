"""Workflows that act on what is released. A scheduled run checks out the default branch unless told otherwise, so these name main explicitly."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def checkouts(name):
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())["jobs"]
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
    assert job["needs"] == "test"
    assert job["if"] == "github.ref_name == github.event.repository.default_branch"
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
    weekly and by hand on main, and puts what it changes in a pull request of its own."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "docs-sync.yml").read_text())
    assert set(workflow[True]) == {"schedule", "workflow_dispatch"}      # YAML reads the key `on` as True
    (step,) = checkouts("docs-sync.yml")
    assert step["with"]["ref"] == "main"
    script = workflow["jobs"]["sync"]["steps"][-1]["run"]
    assert 'git push --force origin "HEAD:docs-sync/weekly"' in script and "gh pr create --base main" in script
