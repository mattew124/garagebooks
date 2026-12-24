# cbom: a cryptographic bill of materials for a source tree

Writes a [CycloneDX 1.7](https://cyclonedx.org/capabilities/cbom/) CBOM of the cryptography a project's code
can use, and gates it: the build fails on **new** weak or disallowed cryptography, measured against a committed
baseline. Standard-library Python plus CodeQL; nothing here is specific to one project, and nothing needs a
paid service. A project supplies three small files (see `cbom/` in this repository for a worked example).

## Use

```text
tools/cbom/run.sh                    write the CBOM, check, gate, validate (about 35 s)
tools/cbom/run.sh --check            write nothing; fail if the committed CBOM is out of date
tools/cbom/run.sh --image REF        also scan a container image (needs docker); writes a second CBOM
tools/cbom/run.sh --update-baseline  add new findings to the baseline, with a TODO to replace by a reason
```

Needs `python3` and CodeQL (`CODEQL=/path`, or `codeql` on `PATH`). `cyclonedx` (cyclonedx-cli, `CYCLONEDX_CLI`
to name it) validates the output against the schema when present. Environment: `CBOM_WORK` (scratch directory,
default `.dev/cbom`), `CBOM_RAM` and `CBOM_THREADS` (caps for CodeQL).

## What goes in the CBOM, and how each part is labelled

Every asset carries `cbom:basis`:

| Basis | Where it comes from |
|---|---|
| `detected` | CodeQL's cryptography inventory queries, at a file and line |
| `declared` | A reviewed entry in the declarations file, for what no scanner sees (JWT signing, random numbers, TLS clients, database transport, what the platform provides) |
| `declared+detected` | Both agree |
| `image` | The container image: the CA trust store (summarised in one asset) and a probe run inside it for TLS library versions and defaults |

The result says what the code *can* do. It is not a record of what a running service negotiates; scan the live
endpoint for that. `cbom:kind` says which of the two a CBOM is.

## What the project supplies

* `config.json`: which files are the project's own, its requirements files, the CodeQL bundle and queries, the
  modules the tripwire looks for, and, for each file that imports one without needing an entry (say, only an
  exception class), a `reviewed` reason.
* `declared.json`: reviewed assets. Every entry names the file and the text (`contains`, or a regex `matches`)
  that shows it, so `check` fails when the code goes. Entries can refine a detection (`refines`), annotate its purpose
  per occurrence (`annotations`), and review each direct dependency (`dependencies`).
* `baseline.json`: accepted findings, each with a justification. A `TODO` justification fails.

## Checks

* **Tripwire.** Every first-party file that imports or calls a cryptographic module (hashing, HMAC, random numbers,
  TLS, JWT, database connections, HTTP clients) must be covered by a declaration, a detection, or a `reviewed`
  reason. New cryptography cannot slip in unseen.
* **Direct dependencies** must each be reviewed (does it do cryptography, and which asset does it provide?).
* **Policy** (`policy.json`): weak hashes, ciphers and modes, small keys, weak curves, old protocol versions,
  plaintext and unverified transports, insecure random numbers; unknown key sizes and block-cipher modes needing
  review are warnings. Any CodeQL alert from the cryptography queries also counts.
* **Gate**: a finding not in the baseline fails. A baseline entry whose finding has gone is only noted.

The output has no timestamp and a content-derived serial number, sorted, so a diff shows only real change.

## Sharing it between projects

Treat `tools/cbom/` as a vendored, pinned unit: copy the directory whole, record the commit it came from, and
change it only upstream. Projects differ only in their own `cbom/` files. The tests in `tools/cbom/tests` run
against an invented project and need no project data.
