"""OpenVEX statements about the image's HIGH and CRITICAL findings: vex/garagebooks.openvex.json.

    python3 scripts/vex.py check  [vex.json]                                is the file well formed
    python3 scripts/vex.py triage <trivy.json> <usage.json> [vex.json]      a statement for each finding without one
    python3 scripts/vex.py report <trivy.json> <usage.json> [vex.json]      Markdown for the SBOM run's summary

<trivy.json> is Trivy's JSON for the image's SBOM, <usage.json> what scripts/sbom_usage.py wrote (which packages the
app loads). `triage` never changes a statement that exists: it adds one per finding without one, `not_affected` for a
package the app never loads (that statement's impact_statement starts with NOT_LOADED, and `report` flags it once the
package is loaded) and `under_investigation` for the rest, which a person (or the vex-triage skill) then assesses.

Products are package PURLs without a version or qualifiers (pkg:deb/debian/libxml2): that is what Trivy matches when it
scans an SBOM, and it keeps a statement true across rebuilds until someone changes it. See docs/vulnerabilities.md.
"""

import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "vex" / "garagebooks.openvex.json"
CONTEXT = "https://openvex.dev/ns/v0.2.0"
SEVERITIES = ("CRITICAL", "HIGH")
STATUSES = ("not_affected", "affected", "fixed", "under_investigation")
JUSTIFICATIONS = ("component_not_present", "vulnerable_code_not_present", "vulnerable_code_not_in_execute_path",
                  "vulnerable_code_cannot_be_controlled_by_adversary", "inline_mitigations_already_exist")
NOT_LOADED = "Never loaded by the app"
NOT_LOADED_TEXT = (f"{NOT_LOADED}: the package comes with the image's Debian base, and neither Python, its compiled "
                   "packages, poppler nor tesseract loads it (scripts/linked-packages.sh, checked on every SBOM run). "
                   "Reaching it needs code already running in the container, which runs as an unprivileged user.")
UNASSESSED = ("Loaded by the app (scripts/linked-packages.sh), so it may be reachable; not yet assessed. "
              "See docs/vulnerabilities.md.")


def base_purl(purl):
    """The package's PURL without version, qualifiers or subpath: what a statement names."""
    return purl.split("#", 1)[0].split("?", 1)[0].split("@", 1)[0]


def findings(report):
    """(CVE, package PURL, package name) for each HIGH or CRITICAL finding, once each."""
    seen = {}
    for result in report.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            purl = (vuln.get("PkgIdentifier") or {}).get("PURL")
            if vuln["Severity"] in SEVERITIES and purl:
                seen[(vuln["VulnerabilityID"], base_purl(purl))] = vuln["PkgName"]
    return [(cve, purl, name) for (cve, purl), name in sorted(seen.items())]


def statement_for(doc):
    """(CVE, product) -> its statement."""
    return {(s["vulnerability"]["name"], p["@id"]): s for s in doc["statements"] for p in s["products"]}


def loaded_packages(usage):
    return {row["package"] for row in usage if row["loaded"]}


def triage(doc, report, usage, now=None):
    """Adds a statement for each finding that has none, grouping a CVE's packages; returns how many it covered."""
    now = now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    known, loaded, added = statement_for(doc), loaded_packages(usage), 0
    for cve, purl, name in findings(report):
        if (cve, purl) in known:
            continue
        if name in loaded:
            fields = {"status": "under_investigation", "status_notes": UNASSESSED}
        else:
            fields = {"status": "not_affected", "justification": "vulnerable_code_not_in_execute_path",
                      "impact_statement": NOT_LOADED_TEXT}
        group = next((s for s in doc["statements"] if s["vulnerability"]["name"] == cve
                      and s.get("timestamp") == now and all(s.get(k) == v for k, v in fields.items())), None)
        if group is None:
            group = {"vulnerability": {"name": cve}, "timestamp": now, "products": [], **fields}
            doc["statements"].append(group)
        group["products"].append({"@id": purl})
        known[(cve, purl)] = group
        added += 1
    if added:
        doc["version"] += 1
        doc["timestamp"] = now
    return added


def _statement_errors(i, s):
    where = f"statement {i + 1}"
    if not (s.get("vulnerability") or {}).get("name"):
        yield f"{where}: no vulnerability name"
    if not s.get("products"):
        yield f"{where}: no products"
    for p in s.get("products", []):
        if not p.get("@id", "").startswith("pkg:") or base_purl(p["@id"]) != p["@id"]:
            yield f"{where}: product {p.get('@id')!r} must be a package PURL with no version or qualifiers"
    status = s.get("status")
    if status not in STATUSES:
        yield f"{where}: unknown status {status!r}"
    if status == "not_affected" and not (s.get("justification") in JUSTIFICATIONS or s.get("impact_statement")):
        yield f"{where}: not_affected needs a justification or an impact_statement"
    if status == "affected" and not s.get("action_statement"):
        yield f"{where}: affected needs an action_statement"


def check(doc):
    """What's wrong with the document, as sentences; empty when it's fine."""
    errors = [f"missing {key}" for key in ("@id", "author", "timestamp") if not doc.get(key)]
    if not isinstance(doc.get("statements"), list):
        errors.append("missing statements")
    if doc.get("@context") != CONTEXT:
        errors.append(f"@context must be {CONTEXT}")
    if not isinstance(doc.get("version"), int):
        errors.append("version must be a whole number")
    pairs = Counter()
    for i, s in enumerate(doc.get("statements") or []):
        errors.extend(_statement_errors(i, s))
        pairs.update((s.get("vulnerability", {}).get("name"), p.get("@id")) for p in s.get("products", []))
    errors.extend(f"more than one statement for {cve} in {purl}" for (cve, purl), n in pairs.items() if n > 1)
    return errors


def report(doc, trivy, usage):
    """Markdown: how many findings have each status, which have none, and which need another look."""
    known, loaded = statement_for(doc), loaded_packages(usage)
    current = findings(trivy)
    counts = Counter(known[(cve, purl)]["status"] if (cve, purl) in known else "no statement"
                     for cve, purl, _ in current)
    missing = [f"{cve} in {name}" for cve, purl, name in current if (cve, purl) not in known]
    recheck = [f"{cve} in {name}" for cve, purl, name in current if name in loaded and (cve, purl) in known
               and known[(cve, purl)].get("impact_statement", "").startswith(NOT_LOADED)]
    stale = len(set(known) - {(cve, purl) for cve, purl, _ in current})
    lines = ["## VEX: what each finding means for GarageBooks", "",
             f"{len(current)} HIGH and CRITICAL findings, against `vex/garagebooks.openvex.json`.", "",
             "| Status | Findings |", "|---|---|"]
    lines += [f"| {status} | {counts[status]} |" for status in (*STATUSES, "no statement") if counts[status]]
    if missing:
        lines += ["", "**No statement yet** (run `scripts/vex.py triage`):", "", *[f"- {m}" for m in missing]]
    if recheck:
        lines += ["", "**Needs review**: said to be never loaded, but the app loads it now:", "",
                  *[f"- {r}" for r in recheck]]
    if stale:
        lines += ["", f"{stale} statements match no current finding (fixed or removed since); they stay as a record."]
    return "\n".join(lines) + "\n"


def _load(path):
    return json.loads(Path(path).read_text())


def main(argv):
    command, args = argv[1], argv[2:]
    if command == "check":
        errors = check(_load(args[0] if args else DEFAULT_FILE))
        print("\n".join(errors) or "OK")
        return 1 if errors else 0
    trivy, usage = _load(args[0]), _load(args[1])
    path = Path(args[2]) if len(args) > 2 else DEFAULT_FILE
    doc = _load(path)
    if command == "triage":
        added = triage(doc, trivy, usage)
        path.write_text(json.dumps(doc, indent=2) + "\n")
        print(f"{added} findings given a statement")
    else:
        print(report(doc, trivy, usage), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
