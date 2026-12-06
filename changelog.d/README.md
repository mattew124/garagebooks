# Changelog entries

One file per change, so that two pull requests never edit the same lines. Name it
`+<branch-or-topic>.<type>.md` and write the entry as plain Markdown, without a leading `-`. The name alone
chooses the subheading, so don't label the text ("**Fixed:**"). A pull request with a feature and a fix adds two
files.

| Type | Heading in the release |
|---|---|
| `breaking` | Breaking changes (say what the installer must do) |
| `added` | Added |
| `changed` | Changed |
| `fixed` | Fixed |
| `security` | Security |
| `dependencies` | Dependency updates |

Dependabot needs no file: its package updates are listed from git when the release is built. A pull request
that needs no entry gets the `skip-changelog` label. `make changelog VERSION=X.Y.Z-rcN` builds the entry
(RELEASING.md).
