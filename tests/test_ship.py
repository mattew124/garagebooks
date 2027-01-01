"""scripts/ship.sh: merge a pull request, wait for CI to publish the edge image, then put that image on the main dev
stack. `gh` and `make` are stubs on PATH that log their calls; SHIP_FOREGROUND=1 runs the waiter in the foreground."""
import fcntl
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ship.sh"
SHA = "66d191ff2b9ca6e4799dcd627db61be28cdd23d5"      # the one commit of the scratch main checkout: fixed names and dates give a fixed SHA
HEAD = "a" * 40
GIT_ENV = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()

# Answers by sub-command; RUN_CONCLUSION and CHECKS_RC are set per test. `run list` answers nothing for the first
# FIND_AFTER calls, as the run takes a while to appear.
GH = r"""#!/usr/bin/env bash
echo "gh $*" >> "$STUB_LOG"
case "$1 $2" in
  "repo view") echo "mattew124/garagebooks" ;;
  "pr checks") case " ${RED_PRS:-} " in *" $3 "*) exit 1 ;; esac
      n=$(($(cat "$STUB_DIR/c" 2>/dev/null || echo 0) + 1)); echo "$n" > "$STUB_DIR/c"
      [ "$n" -gt "${PENDING_TIMES:-0}" ] || exit 8
      exit "${CHECKS_RC:-0}" ;;
  "pr merge") case " ${STUCK_PRS:-} " in *" $3 "*) echo "not mergeable" >&2; exit 1 ;; esac; exit 0 ;;
  "pr view")
      case "$*" in *mergeCommit*) echo "$MERGE_SHA"; exit 0 ;; esac
      draft=false; case " ${DRAFT_PRS:-} " in *" $3 "*) draft=true ;; esac
      head="PR${3}_HEAD"; echo "OPEN $draft ${PR_BASE:-main} ${!head:-$PR_HEAD}" ;;
  "run list")
      [ -z "${LIST_DOWN:-}" ] || { echo "HTTP 503: No server is available" >&2; exit 1; }
      case "$*" in *headSha*) echo "${NEWEST_SHA:-$MERGE_SHA}"; exit 0 ;; esac
      n=$(($(cat "$STUB_DIR/n" 2>/dev/null || echo 0) + 1)); echo "$n" > "$STUB_DIR/n"
      if [ "$n" -le "${FIND_AFTER:-0}" ]; then echo ""; else echo "4242"; fi ;;
  "run watch") exit 0 ;;
  "run view")
      case "$*" in *jobs*) echo "${IMAGE_JOB:-success}"; exit 0 ;; esac
      n=$(($(cat "$STUB_DIR/v" 2>/dev/null || echo 0) + 1)); echo "$n" > "$STUB_DIR/v"
      if [ "$n" -le "${VIEW_FAILS:-0}" ]; then echo "failed to get run: HTTP 503: No server is available" >&2; exit 1; fi
      if [ "$n" -le $((${VIEW_FAILS:-0} + ${VIEW_PENDING:-0})) ]; then echo ""; else echo "${RUN_CONCLUSION:-success}"; fi ;;
esac
"""
MAKE = ('#!/usr/bin/env bash\necho "make $*" >> "$STUB_LOG"\n'
        '[ -z "${MAKE_SLEEP:-}" ] || { /bin/sleep "$MAKE_SLEEP"; echo "done-make $*" >> "$STUB_LOG"; }\n'
        'exit "${MAKE_RC:-0}"\n')
NOTIFY = '#!/usr/bin/env bash\necho "notify $*" >> "$STUB_LOG"\n'


def run(tmp_path, *args, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (("gh", GH), ("make", MAKE), ("notify", NOTIFY), ("sleep", "#!/usr/bin/env bash\nexit 0\n")):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log"
    log.touch()
    main = tmp_path / "main"                     # never this repository's own checkout: a deploy moves it forward
    if "SHIP_MAIN" not in env and not main.exists():
        main.mkdir()
        git(main, "init", "-q", "-b", "main")
        git(main, "commit", "-q", "--allow-empty", "-m", "merged")
        assert git(main, "rev-parse", "HEAD") == SHA
    r = subprocess.run(
        ["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=60,
        env={**os.environ, "SHIP_MAIN": str(main), "PR_HEAD": HEAD, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STUB_LOG": str(log), "STUB_DIR": str(tmp_path),
             "MERGE_SHA": SHA, "SHIP_FOREGROUND": "1", "SHIP_LOCK": str(tmp_path / "lock"),
             "SHIP_QUEUE": str(tmp_path / "queue"),
             "SHIP_STATE": str(tmp_path / "state" / "last"),
             "SHIP_NOTIFY_CMD": str(bin_dir / "notify"), "SHIP_WAIT_SECONDS": "30", **env},
    )
    return r, log.read_text().splitlines()


def test_it_merges_waits_and_deploys_the_commits_image(tmp_path):
    r, calls = run(tmp_path, "123")
    assert r.returncode == 0, r.stderr
    assert any(c.startswith("gh pr merge 123 --squash") for c in calls)
    assert any(c.startswith("gh run watch 4242") for c in calls)
    (deploy,) = [c for c in calls if c.startswith("make ")]
    assert deploy.endswith("up IMAGE=ghcr.io/mattew124/garagebooks:sha-" + SHA[:7])
    assert calls.index(next(c for c in calls if c.startswith("gh pr merge"))) < calls.index(deploy)
    assert any(c.startswith("notify info") for c in calls)


def test_it_refuses_a_pull_request_whose_required_checks_have_not_passed(tmp_path):
    r, calls = run(tmp_path, "123", CHECKS_RC="1")
    assert r.returncode != 0
    assert not any(c.startswith(("gh pr merge", "make ")) for c in calls)


def test_it_keeps_looking_while_the_image_run_has_not_started(tmp_path):
    r, calls = run(tmp_path, "123", FIND_AFTER="3", SHIP_WAIT_SECONDS="600")
    assert r.returncode == 0, r.stderr
    assert len([c for c in calls if c.startswith("gh run list")]) == 4
    assert any(c.startswith("make ") for c in calls)


def test_it_gives_up_when_no_image_run_ever_appears(tmp_path):
    r, calls = run(tmp_path, "123", FIND_AFTER="1000", SHIP_WAIT_SECONDS="0")
    assert r.returncode != 0
    assert not any(c.startswith("make ") for c in calls)
    assert any(c.startswith("notify error") for c in calls)


def test_a_failed_or_skipped_image_run_deploys_nothing(tmp_path):
    """CI failing makes the edge workflow's run 'skipped', and `gh run watch` exits 0 for that."""
    for conclusion in ("failure", "skipped"):
        r, calls = run(tmp_path, "123", RUN_CONCLUSION=conclusion)
        assert r.returncode != 0, conclusion
        assert not any(c.startswith("make ") for c in calls), conclusion
        assert any(c.startswith("notify error") for c in calls), conclusion
        (tmp_path / "log").write_text("")
        (tmp_path / "n").unlink(missing_ok=True)


def test_a_run_cancelled_by_a_newer_merge_is_left_to_the_newer_waiter(tmp_path):
    """The edge workflow cancels the build of an older commit when a newer one is pushed: one image for a burst of
    merges. The newer commit's own waiter deploys it, so this one stops quietly."""
    r, calls = run(tmp_path, "--wait", SHA, RUN_CONCLUSION="cancelled", NEWEST_SHA="f" * 40)
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith(("make ", "notify error")) for c in calls)
    assert "newer" in r.stdout


def test_a_run_cancelled_with_nothing_newer_is_an_error(tmp_path):
    r, calls = run(tmp_path, "--wait", SHA, RUN_CONCLUSION="cancelled")
    assert r.returncode != 0
    assert any(c.startswith("notify error") for c in calls)


def test_a_failed_deploy_is_reported_as_an_error(tmp_path):
    r, calls = run(tmp_path, "123", MAKE_RC="2")
    assert r.returncode != 0
    assert any(c.startswith("notify error") for c in calls)


def history(tmp_path):
    """A scratch checkout with two commits, old then new: what ship.sh asks about ancestry."""
    repo = tmp_path / "checkout"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    shas = []
    for name in ("old", "new"):
        (repo / name).write_text(name)
        for args in (["init", "-q", "-b", "main"] if not shas else [], ["add", name], ["commit", "-q", "-m", name]):
            if args:
                subprocess.run(["git", *args], cwd=repo, check=True, env=env, capture_output=True)
        shas.append(subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, env=env,
                                   capture_output=True, text=True).stdout.strip())
    return repo, shas


def test_an_older_commit_that_finishes_later_does_not_replace_a_newer_deploy(tmp_path):
    """Two merges close together: both waiters queue on the lock, and the older one can get there second."""
    repo, (old, new) = history(tmp_path)
    kw = {"SHIP_MAIN": str(repo), "SHIP_STATE": str(tmp_path / "last")}
    _, first = run(tmp_path, "--wait", new, **kw)
    assert any(c.endswith(f"sha-{new[:7]}") for c in first if c.startswith("make "))
    r, calls = run(tmp_path, "--wait", old, **kw)
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("make ") for c in calls[len(first):]), calls
    assert (tmp_path / "last").read_text().strip() == new


def test_a_newer_commit_after_an_older_one_deploys(tmp_path):
    repo, (old, new) = history(tmp_path)
    kw = {"SHIP_MAIN": str(repo), "SHIP_STATE": str(tmp_path / "last")}
    run(tmp_path, "--wait", old, **kw)
    _, calls = run(tmp_path, "--wait", new, **kw)
    assert len([c for c in calls if c.startswith("make ")]) == 2
    assert (tmp_path / "last").read_text().strip() == new


def test_it_makes_its_own_state_folder_the_first_time(tmp_path):
    """A fresh machine (or CI runner) has no cache folder yet: the lock and the last-deployed file go in it."""
    cache = tmp_path / "fresh"
    r, calls = run(tmp_path, "--wait", SHA, XDG_CACHE_HOME=str(cache), SHIP_LOCK="", SHIP_STATE="")
    assert r.returncode == 0, r.stderr
    assert (cache / "garagebooks" / "ship.last").read_text().strip() == SHA
    assert any(c.startswith("make ") for c in calls)


def test_wait_mode_skips_the_merge(tmp_path):
    """What the detached waiter runs: the merge is already done."""
    r, calls = run(tmp_path, "--wait", SHA)
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith("gh pr merge") for c in calls)
    assert any(c.startswith("make ") and c.endswith("sha-" + SHA[:7]) for c in calls)


def test_a_merge_with_no_new_image_moves_the_checkout_and_leaves_the_stack_running(tmp_path):
    """A docs-only merge: the edge workflow tests it and skips the image job, so there is nothing to deploy."""
    main, new = behind(tmp_path)
    r, calls = run(tmp_path, "--wait", new, SHIP_MAIN=str(main), IMAGE_JOB="skipped")
    assert r.returncode == 0, r.stderr
    assert not any(c.startswith(("make ", "notify error")) for c in calls)
    assert git(main, "rev-parse", "HEAD") == new
    # Not recorded as deployed: an older merge's waiter, finishing later, must still deploy its image.
    assert not (tmp_path / "state" / "last").exists()


@pytest.mark.parametrize("changed", ["dev/compose.yml", "scripts/dev.sh", "grafana/provider.dev.yml",
                                     "tests/fake_connector.py"])
def test_a_change_to_the_stacks_own_files_restarts_it_on_the_image_it_has(tmp_path, changed):
    """The stack reads these from the checkout, so it is brought up again, with no new image."""
    main, new = behind(tmp_path, changed)
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "last").write_text("1234567890abcdef\n")
    r, calls = run(tmp_path, "--wait", new, SHIP_MAIN=str(main), IMAGE_JOB="skipped")
    assert r.returncode == 0, r.stderr
    (deploy,) = [c for c in calls if c.startswith("make ")]
    assert deploy.endswith("up IMAGE=ghcr.io/mattew124/garagebooks:sha-1234567")
    assert (tmp_path / "state" / "last").read_text().strip() == "1234567890abcdef"


# ---- bursts of merges and a flaky GitHub: nothing is skipped silently, and deploys never overlap ------------------

def test_a_github_error_while_reading_the_run_is_retried(tmp_path):
    """The waiter used to die silently on one HTTP 503 (set -e), leaving the stack on the old image."""
    r, calls = run(tmp_path, "--wait", SHA, VIEW_FAILS="2")
    assert r.returncode == 0, r.stderr
    assert len([c for c in calls if c.startswith("gh run view") and "conclusion --jq .conclusion" in c]) == 3
    assert any(c.startswith("make ") for c in calls) and not any(c.startswith("notify error") for c in calls)


def test_a_watch_that_returns_before_the_run_finished_is_watched_again(tmp_path):
    """`gh run watch` can drop out mid-run; an empty conclusion then looked like a failed image."""
    r, calls = run(tmp_path, "--wait", SHA, VIEW_PENDING="2")
    assert r.returncode == 0, r.stderr
    assert len([c for c in calls if c.startswith("gh run watch")]) == 3
    assert any(c.startswith("make ") for c in calls) and not any(c.startswith("notify error") for c in calls)


def test_a_github_that_stays_down_is_reported_not_swallowed(tmp_path):
    r, calls = run(tmp_path, "--wait", SHA, LIST_DOWN="1", SHIP_GH_TRIES="3")
    assert r.returncode != 0
    assert len([c for c in calls if c.startswith("gh run list")]) == 3
    assert len([c for c in calls if c.startswith("notify error")]) == 1      # told once, not silent and not twice
    assert not any(c.startswith("make ") for c in calls)


def test_a_deploy_that_cannot_get_the_lock_says_so(tmp_path):
    """Another deploy that never ends must not leave every later merge waiting for ever without a word."""
    lock = tmp_path / "lock"
    holder = subprocess.Popen(["flock", str(lock), "/bin/sleep", "20"])
    try:
        for _ in range(100):                     # until the holder has the lock
            if lock.exists():
                break
            time.sleep(0.05)
        r, calls = run(tmp_path, "--wait", SHA, SHIP_LOCK_SECONDS="1")
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode != 0
    assert not any(c.startswith("make ") for c in calls)
    assert any(c.startswith("notify error") and "lock" in c for c in calls)


def test_two_waiters_at_once_deploy_one_after_the_other(tmp_path):
    """Merges close together start a waiter each. Their deploys share the main stack, so they must queue: the second
    `make up` starts only after the first has finished."""
    repo, (old, new) = history(tmp_path)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "STUB_LOG": str(tmp_path / "log"),
           "STUB_DIR": str(tmp_path), "SHIP_FOREGROUND": "1", "SHIP_LOCK": str(tmp_path / "lock"),
           "SHIP_STATE": str(tmp_path / "last"), "SHIP_MAIN": str(repo), "MERGE_SHA": new, "MAKE_SLEEP": "0.6",
           "SHIP_NOTIFY_CMD": str(tmp_path / "bin" / "notify")}
    run(tmp_path, "--wait", new, SHIP_STATE=str(tmp_path / "scratch"), SHIP_MAIN=str(repo))      # writes the stubs
    (tmp_path / "log").write_text("")
    waiters = [subprocess.Popen(["bash", str(SCRIPT), "--wait", sha], env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL) for sha in (old, new)]
    assert [w.wait(timeout=30) for w in waiters] == [0, 0]
    calls = [c for c in (tmp_path / "log").read_text().splitlines() if c.startswith(("make ", "done-make "))]
    assert calls, "nothing was deployed"
    for started, finished in zip(calls[::2], calls[1::2], strict=True):        # each start is followed by its own finish
        assert started.startswith("make ") and finished == started.replace("make ", "done-make ", 1)
    assert (tmp_path / "last").read_text().strip() == new


# ---- the main checkout moves with the image ------------------------------------------------------------------------

def behind(tmp_path, changed="app.txt"):
    """A main checkout one commit behind its origin, as it is right after a merge: -> checkout, the new commit."""
    origin, work, main = tmp_path / "origin.git", tmp_path / "work", tmp_path / "behind"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(work))
    git(work, "checkout", "-q", "-B", "main")
    (work / "app.txt").write_text("old")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "old")
    git(work, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(origin), str(main))
    (work / changed).parent.mkdir(exist_ok=True)
    (work / changed).write_text("new")
    git(work, "add", ".")
    git(work, "commit", "-q", "-m", "new")
    git(work, "push", "-q", "origin", "main")
    return main, git(work, "rev-parse", "HEAD")


def test_the_main_checkout_moves_to_the_commit_it_deploys(tmp_path):
    """The stack runs the image with this checkout's compose files, so the two must be the same commit."""
    main, new = behind(tmp_path)
    r, calls = run(tmp_path, "--wait", new, SHIP_MAIN=str(main))
    assert r.returncode == 0, r.stderr
    assert git(main, "rev-parse", "HEAD") == new and (main / "app.txt").read_text() == "new"
    assert any(c.startswith("make ") for c in calls)


@pytest.mark.parametrize("state", ["another-branch", "edited-file"])
def test_a_checkout_that_cannot_move_is_reported_and_nothing_is_deployed(tmp_path, state):
    main, new = behind(tmp_path)
    if state == "another-branch":
        git(main, "checkout", "-q", "-b", "other")
    else:
        (main / "app.txt").write_text("someone's work")
    before = (git(main, "rev-parse", "HEAD"), (main / "app.txt").read_text())
    r, calls = run(tmp_path, "--wait", new, SHIP_MAIN=str(main))
    assert r.returncode != 0
    assert not any(c.startswith("make ") for c in calls)
    assert len([c for c in calls if c.startswith("notify error")]) == 1
    assert (git(main, "rev-parse", "HEAD"), (main / "app.txt").read_text()) == before


# ---- several pull requests in one go -------------------------------------------------------------------------------

def pulls(tmp_path, **files):
    """A main checkout whose origin has a pull request per keyword (pr1={"a.txt": "x"}), each made from main."""
    main, _ = behind(tmp_path)
    work = tmp_path / "work"
    env = {"SHIP_MAIN": str(main), "SHIP_TEST_CMD": f"echo tested >> {tmp_path / 'log'}", "MERGE_SHA": ""}
    for name, changes in files.items():
        git(work, "checkout", "-q", "-B", name, "main")
        for path, text in changes.items():
            (work / path).write_text(text)
        git(work, "add", ".")
        git(work, "commit", "-q", "-m", name)
        git(work, "push", "-q", "origin", f"HEAD:refs/pull/{name[2:]}/head")
        env[f"PR{name[2:]}_HEAD"] = git(work, "rev-parse", "HEAD")
    env["MERGE_SHA"] = git(work, "rev-parse", "main")
    return env


def merged(calls):
    return [c.split()[3] for c in calls if c.startswith("gh pr merge")]


def test_a_batch_merges_in_the_order_given_and_deploys_once(tmp_path):
    env = pulls(tmp_path, pr1={"a.py": "1"}, pr2={"b.py": "2"})
    r, calls = run(tmp_path, "2", "1", **env)
    assert r.returncode == 0, r.stderr
    assert merged(calls) == ["2", "1"]
    for n in ("1", "2"):       # a push after the checks passed must not slip in
        assert any(f"pr merge {n} " in c and f"--match-head-commit {env[f'PR{n}_HEAD']}" in c for c in calls)
    assert len([c for c in calls if c.startswith("make ")]) == 1
    assert "tested" not in calls, "nothing shared: each was tested on its own"


@pytest.mark.parametrize("env", [{"DRAFT_PRS": "2"}, {"RED_PRS": "2"}, {"PR_BASE": "other"}],
                         ids=["draft", "red-checks", "not-into-main"])
def test_one_pull_request_that_is_not_ready_stops_the_whole_batch(tmp_path, env):
    r, calls = run(tmp_path, "1", "2", **{**pulls(tmp_path, pr1={"a.py": "1"}, pr2={"b.py": "2"}), **env})
    assert r.returncode != 0
    assert merged(calls) == []


def test_a_batch_that_conflicts_merges_nothing_and_names_the_pull_request(tmp_path):
    r, calls = run(tmp_path, "1", "2", **pulls(tmp_path, pr1={"a.py": "1"}, pr2={"a.py": "2"}))
    assert r.returncode != 0
    assert merged(calls) == []
    assert "2" in r.stderr and "a.py" in r.stderr


SHARED = "".join(f"line {n}\n" for n in range(20))


@pytest.mark.parametrize(("pr1", "pr2"), [
    ({"app.txt": "first\n" + SHARED}, {"app.txt": SHARED + "last\n"}),
    ({"schema.sql": "x"}, {"b.py": "2"}),
], ids=["same-file", "schema"])
@pytest.mark.parametrize("passes", [True, False], ids=["tests-pass", "tests-fail"])
def test_pull_requests_that_may_affect_each_other_are_tested_together_first(tmp_path, pr1, pr2, passes):
    env = pulls(tmp_path)
    work = tmp_path / "work"
    git(work, "checkout", "-q", "main")
    (work / "app.txt").write_text(SHARED)
    git(work, "commit", "-q", "-am", "shared")
    git(work, "push", "-q", "origin", "main")
    for n, changes in (("1", pr1), ("2", pr2)):
        git(work, "checkout", "-q", "-B", f"pr{n}", "main")
        for path, text in changes.items():
            (work / path).write_text(text)
        git(work, "add", ".")
        git(work, "commit", "-q", "-m", n)
        git(work, "push", "-q", "origin", f"HEAD:refs/pull/{n}/head")
        env[f"PR{n}_HEAD"] = git(work, "rev-parse", "HEAD")
    env["MERGE_SHA"] = git(work, "rev-parse", "main")
    env["SHIP_TEST_CMD"] = " && ".join([f"ls > {tmp_path / 'tested'}", "true" if passes else "false"])
    r, calls = run(tmp_path, "1", "2", **env)
    assert set(pr1) | set(pr2) <= set((tmp_path / "tested").read_text().split()), "the tree tested holds both"
    assert merged(calls) == (["1", "2"] if passes else [])
    assert (r.returncode == 0) is passes
    assert len(git(Path(env["SHIP_MAIN"]), "worktree", "list").splitlines()) == 1, "the trial checkout is removed"


def test_a_batch_that_stops_part_way_says_so_and_deploys_what_merged(tmp_path):
    r, calls = run(tmp_path, "1", "2", STUCK_PRS="2", SHIP_GH_TRIES="2",
                   **pulls(tmp_path, pr1={"a.py": "1"}, pr2={"b.py": "2"}))
    assert r.returncode != 0
    assert "2" in r.stderr and "1" in r.stderr
    assert len([c for c in calls if c.startswith("make ")]) == 1


# ---- one queue for every worktree ----------------------------------------------------------------------------------

@pytest.fixture
def another_ship(tmp_path):
    """Another checkout's ship is running: it holds the queue's runner lock until the test calls this."""
    (tmp_path / "queue").mkdir()
    with open(tmp_path / "queue" / ".runner", "w") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        yield lambda: fcntl.flock(holder, fcntl.LOCK_UN)


def test_a_ship_while_another_runs_is_queued_and_merged_by_the_runner_in_order(tmp_path, another_ship):
    for number in ("7", "8"):
        r, calls = run(tmp_path, number, WAIT="0")
        assert r.returncode == 0, r.stderr
        assert "queued" in r.stdout and "not merged yet" in r.stdout
        assert merged(calls) == []
    status, _ = run(tmp_path, "--status")
    assert status.stdout.index("#7") < status.stdout.index("#8")
    another_ship()
    r, calls = run(tmp_path, "--run")
    assert r.returncode == 0, r.stderr
    assert merged(calls) == ["7", "8"]
    assert "empty" in run(tmp_path, "--status")[0].stdout


def test_a_queued_pull_request_that_fails_does_not_hold_up_the_next(tmp_path, another_ship):
    run(tmp_path, "7", WAIT="0")
    run(tmp_path, "8", WAIT="0")
    another_ship()
    _, calls = run(tmp_path, "--run", RED_PRS="7")
    assert merged(calls) == ["8"]
    assert any(c.startswith("notify error") and "#7" in c for c in calls)


def test_a_push_after_queueing_is_not_merged(tmp_path, another_ship):
    run(tmp_path, "7", WAIT="0")
    another_ship()
    r, calls = run(tmp_path, "--run", PR_HEAD="b" * 40)
    assert merged(calls) == []
    assert "pushed" in r.stderr


def test_queueing_the_same_pull_request_twice_merges_it_once(tmp_path, another_ship):
    run(tmp_path, "7", WAIT="0")
    run(tmp_path, "7", WAIT="0")
    another_ship()
    _, calls = run(tmp_path, "--run")
    assert merged(calls) == ["7"]


def test_running_checks_are_waited_for(tmp_path):
    r, calls = run(tmp_path, "123", PENDING_TIMES="3")
    assert r.returncode == 0, r.stderr
    assert merged(calls) == ["123"]
    assert len([c for c in calls if c.startswith("gh pr checks")]) >= 4


def test_checks_that_never_finish_are_given_up_on(tmp_path):
    r, calls = run(tmp_path, "123", PENDING_TIMES="1000", SHIP_CHECK_SECONDS="0")
    assert r.returncode != 0
    assert merged(calls) == []
    assert "have not passed" in r.stderr
