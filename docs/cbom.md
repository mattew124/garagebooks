# Cryptographic bill of materials (CBOM)

GarageBooks publishes a list of the cryptography it can use: which algorithms, what for, and where in the code.
[CycloneDX](https://cyclonedx.org/capabilities/cbom/) 1.7 is the format, so other tools can read it. It is
generated from the code, not written by hand, and CI fails when the list is out of date or when the code gains
weak cryptography nobody has accepted.

The list says what the code **can** do. What a running installation actually negotiates (the TLS version and
ciphers a browser gets) depends on how it is published; scan that endpoint with a tool such as `sslyze`.

## What it holds

* **Stored secrets**: AES-256-GCM, with a key derived from `GARAGEBOOKS_ENCRYPTION_KEY` using HKDF-SHA-384. An older
  Fernet format (AES-128-CBC with HMAC-SHA-256) is read only, and rewritten as AES-256-GCM on start.
* **Odometer declarations**: the PDF is signed with SHA-384 and a self-signed ECDSA P-384 certificate the app makes,
  its private key kept as a stored secret.
* **Claims connector tokens**: ES384 (ECDSA P-384 with SHA-384) signed JWTs; Ed25519 keys are still accepted
  while a connector is being moved.
* **Random numbers and comparisons**: the operating system's CSPRNG, and constant-time comparison for tokens.
* **Outbound TLS** to Microsoft, Tesla, the AI service and the other fixed services, through Python's defaults
  (certificate and host name checked, TLS 1.2 or newer).
* **Transports an installer chooses**: the claims connector address, the notification address and the database
  connection. Each can be plain or protected; the CBOM lists them as plaintext-possible and the baseline says why
  that is accepted.
* **TLS for the app itself** is provided by the reverse proxy in front of it, so it appears as a platform
  dependency.
* **Bundled PDF reader**: pdf.js carries the legacy algorithms the PDF format requires for opening
  password-protected files.
* **The image**: the CA bundle (summarised) and the OpenSSL, `cryptography` and `libpq` versions.

## Commands

```bash
make cbom
```

Rewrites `cbom/cbom.cdx.json`. Needs CodeQL (`make codeql-setup` installs the bundle the repository uses; or set
`CODEQL`). Commit the result with the change that caused it.

```bash
make cbom-check
```

What CI runs: fails if the file is out of date, a declaration no longer matches the code, or the gate finds weak
cryptography the baseline does not accept.

A use is known by its file, function and statement, not its line, so code that only moves or is laid out differently
passes. A failure names each statement that changed. For line numbers, see `.dev/cbom/cbom-lines.cdx.json`.

```bash
make cbom IMAGE=garagebooks:dev
```

Also scans a built image and writes `.dev/cbom/cbom-image.cdx.json` (not committed: the base image changes it).

## The files

| File | What it is |
|---|---|
| `cbom/cbom.cdx.json` | The generated CBOM of the source |
| `cbom/declared.json` | Reviewed entries for what no scanner sees. Each names the file and text that proves it, and a test fails if that code goes |
| `cbom/baseline.json` | Findings accepted, each with a reason. Add one only with a real justification |
| `cbom/config.json` | Which code is scanned, which CodeQL queries run, which modules the tripwire watches |
| `cbom/kit.ref` | The one pinned version of [cbom-kit](https://github.com/mattew124/cbom-kit), the generic tool. `make cbom` fetches it into `.dev/`, and CI calls its reusable workflow at the same commit. To update it, change this line |

If `make cbom-check` reports an unreviewed module, new cryptography has appeared: add a declaration (and, if the
gate then flags it, either fix the code or accept it in the baseline with a reason).

## In CI and releases

`cbom.yml` runs on pull requests that touch these files, by hand, and from the release. `main` is also checked
weekly on the maintainer's machine with `make cbom-check`. The release's
image gets its CBOM attached to the GitHub release and attested (signed provenance, same as the
[SBOM](workflow.md)). It uses standard GitHub-hosted runners only.

## How the tools compared

CodeQL's cryptography inventory found the most of any open tool tried here, but not everything: it does not see
JWT signing, random number sources, TLS settings, database transport, cookies or bundled JavaScript. The
declarations file covers those, and the tripwire fails if code uses such a module that nobody has declared.
