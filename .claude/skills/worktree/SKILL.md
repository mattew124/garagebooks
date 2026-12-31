---
name: worktree
description: Set up, run, test and clean up a git worktree and its dev stack in garagebooks. Use before starting a feature or fix, before make up or make destroy, when a change touches OneDrive or Outlook, or when Docker networking or memory suffers from too many dev stacks.
---

# Working in a worktree

Parallel sessions each get a git worktree under `.claude/worktrees/<name>/`, and
`make` (through `scripts/dev.sh`) gives each worktree its own dev stack and test database at
`/garagebooks-dev/<name>/`, so you never test another session's code.

1. Start with `make setup` (creates `.venv`), then `make up`.
   `make info` shows this checkout's stack, path and ports.
2. One feature or fix per worktree, branched from `origin/main`. Commit on its branch, push it, and open a
   pull request into `main` (`gh pr create --base main`) so CI runs. Merging and releasing happen from
   the main checkout.
3. Anything touching OneDrive needs a real-account run before it's done, and you run it yourself, without
   asking: `make onedrive-link`, then `make test-browser ONEDRIVE=1`. The link loads a saved sign-in from a private file outside
   the repository (`onedrive-save` writes it; `ONEDRIVE_DEV_FILE` moves it) and points this stack at the
   `/Expenses test` folder. Never commit that file, and never point a test at a folder holding real invoices.
4. When the branch is merged or abandoned, run `make destroy` before the
   worktree is removed. `make list` shows every dev stack still running, and
   `make prune` destroys those of merged branches and removed worktrees
   (`make auto-prune-on` runs it hourly). Take a stack `down` while its branch waits for review:
   a host running many stacks at once runs out of memory.
   Each stack creates a Docker network, and Docker's default address pool runs into
   `192.168.0.0/16` once enough exist. A leftover bridge there, even a stopped one,
   hijacks routing to that whole range (VPN clients and other LANs use it). Never pin a
   `subnet:` in `192.168.0.0/16`, `10.0.0.0/8` or `100.64.0.0/10`, and after `make up`
   check `ip route | grep 192.168` prints nothing.

`CLAUDE.md` still applies.
