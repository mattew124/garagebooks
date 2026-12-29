"""scripts/confirm_releases.py: which releases need testing against a TeslaMate, and what gets recorded."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import confirm_releases  # noqa: E402

TAGS = ["v0.5.0", "v0.6.0", "v0.6.1-rc1", "v0.7.0-rc1", "v0.7.0-rc2", "not-a-release"]


@pytest.mark.parametrize(("tags", "expected"), [
    (TAGS, ["v0.6.0", "v0.7.0-rc2"]), (["v0.6.0", "v0.5.0"], ["v0.6.0"]), (["v0.1.0-rc1"], ["v0.1.0-rc1"]), ([], []),
], ids=["stable-and-newest-candidate", "stable-is-newest", "candidates-only", "none"])
def test_the_releases_people_run_are_the_newest_stable_and_the_newest_of_all(tags, expected):
    assert confirm_releases.releases(tags) == expected


@pytest.mark.parametrize(("built_in", "record", "runs", "status"), [
    ("4.6.0", {}, False, 0),
    ("4.5.0", {"0.7.0": {"teslamate": "4.6.0", "migration": 2}}, False, 0),
    ("4.5.0", {}, True, 0),
    ("4.5.0", {"0.7.0": {"teslamate": "4.5.1", "migration": 1}}, True, 0),
    ("4.5.0", {}, True, 1),
], ids=["built-in", "already-recorded", "passes", "older-entry", "fails"])
def test_only_a_release_that_passes_is_recorded(tmp_path, built_in, record, runs, status):
    path = tmp_path / "compatibility.json"
    path.write_text(json.dumps(record))
    tested = []

    def test_release(tag, version):
        tested.append(tag)
        return 20261208120000 if status == 0 else None

    result = confirm_releases.confirm("4.6.0", ["v0.7.0"], path, lambda tag: built_in, test_release)
    assert result == status and bool(tested) is runs
    entry = json.loads(path.read_text()).get("0.7.0")
    if runs and status == 0:
        assert entry == {"teslamate": "4.6.0", "migration": 20261208120000}
    else:
        assert entry == record.get("0.7.0")
