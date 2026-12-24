# Reviewing a pull request

For anyone, person or Claude, reviewing a change to this repository. The rules are in `CLAUDE.md`; this is how
to report against them.

- **A finding is a failure scenario.** Name the input or state, and the wrong result it produces (a wrong figure,
  a crash, a write outside `garagebooks.*`, a private value in a tracked file). "Could be cleaner" is not a finding.
- **Evidence is a file and line.** Quote the line, or the rule in `CLAUDE.md` it breaks.
- **Skip what CI checks.** Lint, dead code, formatting, coverage and the test suites run on every push
  (`docs/workflow.md`); don't repeat them by hand.
- **Look hardest at** what CI can't see: a TeslaMate figure replaced by a zero, a path built from a request that
  doesn't go through `storage.py`, an installation-specific value, a test without the failing run behind it,
  and docs that no longer match the change.
- **At most five nits**, after the findings and marked as nits. Leave out the rest.
