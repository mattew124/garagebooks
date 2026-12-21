"""scripts/vex.py and vex/garagebooks.openvex.json: the OpenVEX statements saying what each of the image's HIGH
and CRITICAL findings means for GarageBooks. Findings here are invented."""

import copy
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
VEX_FILE = ROOT / "vex" / "garagebooks.openvex.json"
spec = importlib.util.spec_from_file_location("vex", ROOT / "scripts" / "vex.py")
vex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vex)


def finding(cve, pkg, severity="HIGH", fixed=None):
    return {"VulnerabilityID": cve, "PkgName": pkg, "Severity": severity, "InstalledVersion": "1.0",
            "PkgIdentifier": {"PURL": f"pkg:deb/debian/{pkg}@1.0?arch=amd64&distro=debian-13.8"},
            **({"FixedVersion": fixed} if fixed else {})}


REPORT = {"Results": [{"Target": "image", "Vulnerabilities": [
    finding("CVE-2000-0001", "libloaded1", "CRITICAL"),
    finding("CVE-2000-0002", "unused-tool"),
    finding("CVE-2000-0002", "unused-tool-data"),
    finding("CVE-2000-0003", "libloaded1", "MEDIUM"),
]}]}
USAGE = [{"package": "libloaded1", "loaded": True}, {"package": "unused-tool", "loaded": False},
         {"package": "unused-tool-data", "loaded": False}]


def empty_doc():
    return {"@context": "https://openvex.dev/ns/v0.2.0", "@id": "https://example.invalid/vex", "author": "Test",
            "timestamp": "2026-01-01T00:00:00Z", "version": 1, "statements": []}


def triaged():
    doc = empty_doc()
    vex.triage(doc, REPORT, USAGE, now="2026-02-01T00:00:00Z")
    return doc


def test_the_repository_file_is_valid():
    assert vex.check(json.loads(VEX_FILE.read_text())) == []


@pytest.mark.parametrize("purl", ["pkg:deb/debian/libxml2@2.9.14?arch=amd64", "pkg:deb/debian/libxml2?arch=amd64",
                                  "pkg:deb/debian/libxml2@2.9.14", "pkg:deb/debian/libxml2"],
                         ids=["version-and-qualifiers", "qualifiers", "version", "bare"])
def test_a_finding_is_matched_on_the_package_alone(purl):
    assert vex.base_purl(purl) == "pkg:deb/debian/libxml2"


def test_triage_gives_every_finding_a_statement():
    doc = triaged()
    by_cve = {s["vulnerability"]["name"]: s for s in doc["statements"]}
    assert set(by_cve) == {"CVE-2000-0001", "CVE-2000-0002"}   # MEDIUM is out of scope
    loaded = by_cve["CVE-2000-0001"]
    assert loaded["status"] == "under_investigation"
    assert [p["@id"] for p in loaded["products"]] == ["pkg:deb/debian/libloaded1"]
    unused = by_cve["CVE-2000-0002"]
    assert unused["status"] == "not_affected"
    assert unused["justification"] == "vulnerable_code_not_in_execute_path"
    assert unused["impact_statement"].startswith(vex.NOT_LOADED)
    assert [p["@id"] for p in unused["products"]] == ["pkg:deb/debian/unused-tool", "pkg:deb/debian/unused-tool-data"]
    assert doc["version"] == 2 and doc["timestamp"] == "2026-02-01T00:00:00Z"
    assert vex.check(doc) == []


def test_triage_never_changes_a_statement_someone_wrote():
    doc = triaged()
    doc["statements"][0].update(status="affected", action_statement="Upgrade when Debian ships a fix.")
    before = copy.deepcopy(doc)
    assert vex.triage(doc, REPORT, USAGE, now="2026-03-01T00:00:00Z") == 0
    assert doc == before    # nothing new, so not even the version moves


def test_report_counts_each_status_and_lists_what_has_no_statement():
    doc = triaged()
    doc["statements"] = [s for s in doc["statements"] if s["vulnerability"]["name"] != "CVE-2000-0001"]
    text = vex.report(doc, REPORT, USAGE)
    assert "| not_affected | 2 |" in text
    assert "| no statement | 1 |" in text
    assert "CVE-2000-0001 in libloaded1" in text


def test_report_flags_a_not_loaded_statement_once_the_package_is_loaded():
    doc = triaged()
    now_loaded = [dict(u, loaded=True) if u["package"] == "unused-tool" else u for u in USAGE]
    text = vex.report(doc, REPORT, now_loaded)
    assert "Needs review" in text and "CVE-2000-0002 in unused-tool" in text
    assert "unused-tool-data" not in text.split("Needs review", 1)[1]


def test_report_counts_statements_no_finding_matches_any_more():
    doc = triaged()
    fixed_report = {"Results": [{"Target": "image", "Vulnerabilities": [finding("CVE-2000-0001", "libloaded1")]}]}
    assert "2 statements match no current finding" in vex.report(doc, fixed_report, USAGE)


@pytest.mark.parametrize(("change", "error"), [
    (lambda s: s.update(status="maybe"), "status"),
    (lambda s: s.pop("justification") and s.pop("impact_statement"), "justification or an impact_statement"),
    (lambda s: s.update(status="affected"), "action_statement"),
    (lambda s: s["products"].append({"@id": "pkg:deb/debian/x@1.0"}), "version"),
    (lambda s: s["vulnerability"].pop("name"), "vulnerability"),
], ids=["unknown-status", "not-affected-without-reason", "affected-without-action", "versioned-product",
        "no-vulnerability"])
def test_check_refuses_a_bad_statement(change, error):
    doc = triaged()
    change(next(s for s in doc["statements"] if s["status"] == "not_affected"))
    assert any(error in e for e in vex.check(doc))


def test_check_refuses_two_statements_for_the_same_finding():
    doc = triaged()
    doc["statements"].append(copy.deepcopy(doc["statements"][0]))
    assert any("more than one statement" in e for e in vex.check(doc))


def test_the_command_line_triages_a_file_in_place(tmp_path):
    (tmp_path / "report.json").write_text(json.dumps(REPORT))
    (tmp_path / "usage.json").write_text(json.dumps(USAGE))
    (tmp_path / "vex.json").write_text(json.dumps(empty_doc()))
    script = str(ROOT / "scripts" / "vex.py")
    out = subprocess.run(["python3", script, "triage", str(tmp_path / "report.json"), str(tmp_path / "usage.json"),
                          str(tmp_path / "vex.json")], capture_output=True, text=True, check=True).stdout
    assert "3 findings given a statement" in out
    assert subprocess.run(["python3", script, "check", str(tmp_path / "vex.json")], check=False).returncode == 0
