---
name: release
description: Release garagebooks by tagging a candidate, testing it by digest and pinning production. Use when asked to tag, release, publish an image or move production to a new version.
---

# Releasing

A `v*` tag publishes the image to ghcr.io. Test with a candidate tag first, by digest:
`make up IMAGE=<ref>`, then `make test-browser`. Pin
production to the digest that passed. Version numbering and the
candidate-to-stable steps are in docs/releasing.md.

Merging and releasing happen from the main checkout. A release tag needs the owner's go.

`CLAUDE.md` still applies.
