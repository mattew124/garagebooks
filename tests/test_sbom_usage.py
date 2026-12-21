"""scripts/sbom_usage.py and scripts/linked-packages.sh: of the image's HIGH and CRITICAL findings, which are in
a package the app actually loads (Python, its compiled packages, poppler, tesseract and every library they link),
and which are only installed. The SBOM workflow prints this beside its report. Data here is invented."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("sbom_usage", ROOT / "scripts" / "sbom_usage.py")
sbom_usage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sbom_usage)


def vuln(pkg, severity, fixed=None, cve="CVE-2000-0001"):
    return {"VulnerabilityID": cve, "PkgName": pkg, "Severity": severity, "InstalledVersion": "1.0",
            **({"FixedVersion": fixed} if fixed else {})}


REPORT = {"Results": [
    {"Target": "image (debian 13)", "Vulnerabilities": [
        vuln("libexample1", "CRITICAL", cve="CVE-2000-0001"),
        vuln("libexample1", "HIGH", fixed="1.1", cve="CVE-2000-0002"),
        vuln("unused-tool", "HIGH", cve="CVE-2000-0003"),
        vuln("libexample1", "MEDIUM", cve="CVE-2000-0004"),
    ]},
    {"Target": "Python", "Vulnerabilities": None},
]}


def test_findings_are_split_by_whether_the_app_loads_the_package():
    rows = sbom_usage.classify(REPORT, {"libexample1", "libc6"})
    assert rows == [
        {"package": "libexample1", "critical": 1, "high": 1, "fixable": 1, "loaded": True},
        {"package": "unused-tool", "critical": 0, "high": 1, "fixable": 0, "loaded": False},
    ]


def test_medium_and_low_are_left_out():
    rows = sbom_usage.classify(REPORT, set())
    assert sum(r["critical"] + r["high"] for r in rows) == 3


@pytest.mark.parametrize(("loaded", "expected"), [
    ({"libexample1"}, "2 of 3 HIGH and CRITICAL findings are in packages the app loads"),
    (set(), "0 of 3 HIGH and CRITICAL findings are in packages the app loads"),
], ids=["some-loaded", "none-loaded"])
def test_the_summary_counts_findings(loaded, expected):
    assert expected in sbom_usage.markdown(sbom_usage.classify(REPORT, loaded))


def test_the_table_lists_loaded_packages_first():
    text = sbom_usage.markdown(sbom_usage.classify(REPORT, {"unused-tool"}))
    assert text.index("| unused-tool |") < text.index("| libexample1 |")


def test_no_findings_says_so():
    assert "No HIGH or CRITICAL findings." in sbom_usage.markdown([])


def test_the_command_line_writes_markdown_and_json(tmp_path):
    (tmp_path / "report.json").write_text(json.dumps(REPORT))
    (tmp_path / "loaded.txt").write_text("libexample1:amd64\nlibc6\n")
    out = subprocess.run(["python3", str(ROOT / "scripts" / "sbom_usage.py"), str(tmp_path / "report.json"),
                          str(tmp_path / "loaded.txt"), str(tmp_path / "usage.json")],
                         capture_output=True, text=True, check=True).stdout
    assert "| libexample1 | 1 | 1 | 1 | yes |" in out
    assert json.loads((tmp_path / "usage.json").read_text())[0]["package"] == "libexample1"


@pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")
def test_linked_packages_lists_what_python_loads_and_not_what_it_doesnt():
    script = ROOT / "scripts" / "linked-packages.sh"
    out = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{script}:/linked.sh:ro",
                          "--entrypoint", "sh", "python:3.15-slim", "/linked.sh"],
                         capture_output=True, text=True, check=True).stdout.split()
    assert "libc6" in out          # every binary links it
    assert "util-linux" not in out  # installed in the image, but nothing the app runs loads it
