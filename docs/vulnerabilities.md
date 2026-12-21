# Vulnerability statements (VEX)

A scanner lists every known vulnerability in every package in the image, whether or not GarageBooks can reach it.
Most of the image's high and critical findings are in Debian packages that no fixed version exists for yet, and
many are in packages the app never loads. A list of findings alone can't say which matter.

`vex/garagebooks.openvex.json` says, for each high and critical finding, what it means for GarageBooks. It is an
[OpenVEX](https://openvex.dev) document (Vulnerability Exploitability eXchange): one statement per vulnerability,
naming the packages it is about and one status.

| Status | Meaning | Must also give |
|---|---|---|
| `not_affected` | GarageBooks can't be harmed by it | a `justification`, or an `impact_statement` saying why |
| `affected` | It can, and something is to be done | an `action_statement`: what, and by when |
| `fixed` | A newer image no longer has it | |
| `under_investigation` | Not yet assessed | (a `status_notes` saying so) |

Justifications are OpenVEX's: `component_not_present`, `vulnerable_code_not_present`,
`vulnerable_code_not_in_execute_path`, `vulnerable_code_cannot_be_controlled_by_adversary` and
`inline_mitigations_already_exist`.

## Where it is used

- **Scans honour it.** The Security workflow's image scan reads it, so a finding stated `not_affected` doesn't fail
  a pull request. Every other status still does, when a fix exists.
- **Every SBOM run reports against it.** The run's summary counts the findings with each status, and lists any
  finding with no statement yet, and any statement that needs another look (below). The run's `sbom` artefact holds
  the file, Trivy's report (`report-image.json`) and which flagged packages the app loads (`usage.json`).
- **The SBOMs carry the vulnerabilities.** Each published SBOM embeds the vulnerabilities known when it was made,
  all severities, less those stated `not_affected` here, so a viewer such as
  [CycloneDX Sunshine](https://cyclonedx.github.io/Sunshine/) shows them. The list is as of that run: scan the SBOM
  again (`trivy sbom --vex vex/garagebooks.openvex.json <file>`) for today's. Sunshine's circular-dependency
  warnings are real: a few Debian packages depend on each other (`libc6` and `libgcc-s1`, `libssl3t64` and
  `openssl-provider-legacy`), which is harmless.
- **Each release publishes it.** The release has it attached as `garagebooks-<tag>.openvex.json`, and it is attested
  against the published image's digest, beside the SBOM, so anyone can check it belongs to that image:

```bash
gh attestation verify oci://ghcr.io/mattew124/garagebooks:<tag> --repo mattew124/garagebooks --predicate-type https://openvex.dev/ns/v0.2.0
```

Together with the SBOM, it is the evidence for a vulnerability management statement: what is in the image, which
known vulnerabilities apply to it, why the rest don't, and what is being done about those that do. Each statement
carries its own date, and the file's history in git shows who changed what, and when.

## How statements are made

`scripts/vex.py triage <report-image.json> <usage.json>` gives every finding without a statement one, and never
changes a statement that exists:

- **A package the app never loads** gets `not_affected`, `vulnerable_code_not_in_execute_path`, with an
  `impact_statement` that starts "Never loaded by the app". The evidence is `scripts/linked-packages.sh`, which every
  SBOM run repeats inside the image: it lists the packages behind Python, its compiled packages, poppler and
  tesseract, and every library they load. If a later image loads the package, the SBOM run lists that statement under
  **Needs review**.
- **A package the app loads** gets `under_investigation`. Loaded is not the same as reachable, so a person assesses it:
  what the flaw needs (a crafted file, network access, a local user), whether anything GarageBooks does could supply
  that, and what limits it (the container's unprivileged user, the forward-auth in front of the app). The statement
  then becomes `not_affected` with the reason, or `affected` with the action. In Claude Code, the `vex-triage` skill
  walks through this.

`scripts/vex.py check` keeps the file well formed; a test runs it on every pull request. Products are package PURLs
without a version or qualifiers (`pkg:deb/debian/libxml2`): that is what Trivy matches when it scans the SBOM, and it
keeps a statement in force across rebuilds until someone changes it. When a statement's reason stops being true,
change the statement.
