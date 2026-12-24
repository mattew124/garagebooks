---
name: vex-triage
description: Assess the image's vulnerability findings and update the VEX statements (vex/garagebooks.openvex.json). Use when asked to triage, review or explain vulnerability findings, CVEs in the image, the SBOM run's VEX report, or statements left under_investigation or flagged "Needs review".
---

Read `docs/vulnerabilities.md` first. A statement is a claim others rely on (it is published with each release and
suppresses findings in the Security workflow), so every `not_affected` needs evidence a reviewer can check.
`CLAUDE.md` still applies: branch, failing test first if code changes, pull request.

## 1. Get the current findings

Download the latest SBOM run's artefact (`gh run list --workflow sbom.yml --limit 1`, then
`gh run download <id> -n sbom -D /tmp/sbom-<id>`). It holds `report-image.json` (Trivy), `usage.json` (which flagged
packages the app loads) and the VEX file that run used. Then:

```bash
python3 scripts/vex.py triage /tmp/sbom-<id>/report-image.json /tmp/sbom-<id>/usage.json
python3 scripts/vex.py report /tmp/sbom-<id>/report-image.json /tmp/sbom-<id>/usage.json
```

`triage` only adds statements for findings that have none. It never edits one.

## 2. Assess each statement that needs it

Work on `under_investigation` statements and anything under **Needs review**, most severe first. For each:

1. **What the flaw needs.** Read the advisory (the CVE record, Debian's security tracker entry for the package). Note
   the attack vector: a crafted file, a network request, a local user, a particular function or option.
2. **How GarageBooks uses the package.** Find what loads it (`ldd` inside the image, or the Python package that pulls
   it in) and which code calls it. For example, libxml2 is loaded by tesseract through libarchive; check whether
   anything the app passes tesseract reaches the vulnerable code.
3. **Who can supply the input.** Invoices and photos come from signed-in users, OneDrive and the mailbox; the app sits
   behind forward-auth; the container runs as an unprivileged user.
4. **Decide**, and write it in the statement:
   - `not_affected` with the matching justification, and an `impact_statement` giving the evidence (file and line, the
     command run and its result). Don't use "Never loaded by the app" as the start of a hand-written statement: that
     phrase marks the automatic ones.
   - `affected` with an `action_statement`: what will be done (rebuild when Debian ships a fix, remove the package,
     a code change) and by when.
   - Leave it `under_investigation` if the evidence isn't conclusive; say what is missing in `status_notes`.
5. Update that statement's `timestamp`. Never mark something `not_affected` because a fix is unavailable, or because
   it is only a denial of service: that is a severity judgement, not a VEX status.

Bump the document's `version` and `timestamp` once per change, run `python3 scripts/vex.py check`, and run
`tests/test_vex.py`.

## 3. Report

List each statement changed: the CVE, the package, the old and new status, and the evidence in one line. Say which
remain `under_investigation` and why.
