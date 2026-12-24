"""Which of the image's HIGH and CRITICAL findings are in a package the app loads.

    python3 scripts/sbom_usage.py <trivy-report.json> <loaded-packages.txt> [usage.json]

The report is Trivy's JSON for the image's SBOM; the package list is what scripts/linked-packages.sh printed
inside the image. Prints a Markdown table for the workflow's summary (loaded packages first) and, if asked,
writes the same rows as JSON for a later review. Report only: it never fails a run.
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

SEVERITIES = ("CRITICAL", "HIGH")


def classify(report, loaded):
    """One row per package with a HIGH or CRITICAL finding: counts, how many have a fix, and whether it's loaded."""
    rows = defaultdict(lambda: {"critical": 0, "high": 0, "fixable": 0})
    for result in report.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            if vuln["Severity"] not in SEVERITIES:
                continue
            row = rows[vuln["PkgName"]]
            row[vuln["Severity"].lower()] += 1
            row["fixable"] += bool(vuln.get("FixedVersion"))
    return [{"package": name, **counts, "loaded": name in loaded} for name, counts in sorted(rows.items())]


def markdown(rows):
    total = sum(r["critical"] + r["high"] for r in rows)
    if not total:
        return "## Are the flagged packages used?\n\nNo HIGH or CRITICAL findings.\n"
    used = sum(r["critical"] + r["high"] for r in rows if r["loaded"])
    lines = [
        "## Are the flagged packages used?",
        "",
        f"{used} of {total} HIGH and CRITICAL findings are in packages the app loads (Python, its compiled "
        "packages, poppler, tesseract and the libraries they link). The rest are only installed. Loaded is "
        "not the same as reachable: review those before acting on them.",
        "",
        "| Package | Critical | High | With a fix | Loaded |",
        "|---|---|---|---|---|",
    ]
    lines.extend(f"| {r['package']} | {r['critical']} | {r['high']} | {r['fixable']} | {'yes' if r['loaded'] else 'no'} |"
                 for r in sorted(rows, key=lambda r: (not r["loaded"], -r["critical"], -r["high"], r["package"])))
    return "\n".join(lines) + "\n"


def main(argv):
    report = json.loads(Path(argv[1]).read_text())
    loaded = {line.strip().split(":")[0] for line in Path(argv[2]).read_text().splitlines() if line.strip()}
    rows = classify(report, loaded)
    print(markdown(rows), end="")
    if len(argv) > 3:
        Path(argv[3]).write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main(sys.argv)
