"""Each git worktree gets its own dev stack, so parallel sessions can't replace
each other's running code. Builds a throwaway repo with a real worktree and asks
`scripts/dev.sh info` what each checkout would use. No docker needed."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                   check=True, capture_output=True)


def info(checkout, env=None):
    out = subprocess.run([str(checkout / "scripts" / "dev.sh"), "info"], cwd=checkout,
                         check=True, capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "HOME": str(checkout), **(env or {})}).stdout
    return dict(line.split("=", 1) for line in out.strip().splitlines())


@pytest.fixture()
def repo(tmp_path):
    main = tmp_path / "garagebooks"
    (main / "scripts").mkdir(parents=True)
    for name in ("dev.sh", "merged.sh"):
        if (ROOT / "scripts" / name).exists():
            shutil.copy(ROOT / "scripts" / name, main / "scripts" / name)
    (main / ".gitignore").write_text(".dev/\n")   # as in the repository
    git(main, "init", "-q", "-b", "main")
    git(main, "add", ".")
    git(main, "commit", "-q", "-m", "init")
    return main


def worktree(main, name):
    path = main / ".claude" / "worktrees" / name
    git(main, "worktree", "add", "-q", "-b", f"worktree-{name}", str(path))
    return path


def test_main_checkout_keeps_the_standard_names(repo):
    i = info(repo)
    assert i["project"] == "garagebooks-dev"
    assert i["base_path"] == "/garagebooks-dev"
    assert (i["ui_port"], i["grafana_port"]) == ("8089", "8090")
    assert i["image"] == "garagebooks:dev"


def test_worktrees_get_their_own_stack(repo):
    a, b = info(worktree(repo, "fix-odometer")), info(worktree(repo, "Feature_Two"))
    assert a["project"] == "garagebooks-dev-fix-odometer"
    assert a["base_path"] == "/garagebooks-dev/fix-odometer"
    assert b["project"] == "garagebooks-dev-feature-two"   # sanitised for docker
    main = info(repo)
    for key in ("project", "base_path", "ui_port", "grafana_port", "image", "router_suffix"):
        assert len({main[key], a[key], b[key]}) == 3, key


def test_worktree_routes_outrank_the_main_dev_stack(repo):
    main, wt = info(repo), info(worktree(repo, "x"))
    # /garagebooks-dev/ (main) is a prefix of /garagebooks-dev/x/, so the worktree must win.
    assert int(wt["ui_priority"]) > int(main["grafana_priority"]) > int(main["ui_priority"])
    assert int(wt["grafana_priority"]) > int(wt["ui_priority"])


def test_reserved_or_unusable_worktree_names_are_refused(repo):
    for bad in ("grafana", "---"):
        path = worktree(repo, bad)
        r = subprocess.run([str(path / "scripts" / "dev.sh"), "info"], cwd=path,
                           capture_output=True, text=True)
        assert r.returncode != 0 and "DEV_INSTANCE" in r.stderr


def test_instance_can_be_named_explicitly(repo):
    assert info(repo, {"DEV_INSTANCE": "demo"})["base_path"] == "/garagebooks-dev/demo"


def run_destroy(checkout, tmp_path):
    """Run `dev.sh destroy` with a stand-in docker that logs each call and whether .dev/env existed."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "docker"
    fake.write_text('#!/bin/sh\necho "$* env=$([ -f .dev/env ] && echo yes || echo no)" >> "$FAKE_DOCKER_LOG"\n')
    fake.chmod(0o755)
    log = tmp_path / "docker.log"
    subprocess.run([str(checkout / "scripts" / "dev.sh"), "destroy"], cwd=checkout, check=True, capture_output=True,
                   env={"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(checkout), "FAKE_DOCKER_LOG": str(log)})
    return log.read_text().splitlines()


def test_destroy_removes_the_stacks_folder_and_nothing_else(repo, tmp_path):
    wt = worktree(repo, "x")
    (wt / ".dev" / "screenshots").mkdir(parents=True)
    (wt / ".dev" / "screenshots" / "page.png").write_text("png")
    (repo / ".dev").mkdir()
    (repo / ".dev" / "env").write_text("the main checkout's own stack")
    calls = run_destroy(wt, tmp_path)
    assert not (wt / ".dev").exists()
    assert (wt / "scripts" / "dev.sh").exists() and (wt / ".git").exists()
    assert (repo / ".dev" / "env").read_text() == "the main checkout's own stack"
    # The stack comes down first: compose needs the passwords in .dev/env that are then deleted.
    (down,) = [c for c in calls if " down " in f" {c} "]
    assert "-v" in down and down.endswith("env=yes")


def test_destroy_works_when_the_stack_was_never_started(repo, tmp_path):
    wt = worktree(repo, "x")
    assert not (wt / ".dev").exists()
    run_destroy(wt, tmp_path)
    assert not (wt / ".dev").exists()


# ---- the dev stack's invoice folder on a mounted share (DEV_INVOICES_SHARE) -----------

def test_a_share_gives_each_stack_its_own_folder_in_it(repo, tmp_path):
    share = tmp_path / "share"
    env = {"DEV_INVOICES_SHARE": f"{share}/"}                 # a trailing slash makes no difference
    main, a, b = info(repo, env), info(worktree(repo, "fix-odometer"), env), info(worktree(repo, "Feature_Two"), env)
    assert main["invoices"] == f"{share}/main"
    assert a["invoices"] == f"{share}/fix-odometer" and b["invoices"] == f"{share}/feature-two"
    assert len({main["invoices"], a["invoices"], b["invoices"]}) == 3, "stacks must not share a folder"


def test_without_a_share_the_folder_is_the_checkouts_own(repo):
    assert info(repo)["invoices"] == f"{repo}/.dev/invoices"


def test_an_explicit_folder_beats_the_share(repo, tmp_path):
    env = {"DEV_INVOICES_SHARE": str(tmp_path / "share"), "DEV_INVOICES_DIR": str(tmp_path / "chosen")}
    assert info(repo, env)["invoices"] == str(tmp_path / "chosen")


def test_the_demo_stack_never_uses_the_share(repo, tmp_path):
    out = subprocess.run([str(repo / "scripts" / "dev.sh"), "demo", "info"], cwd=repo, check=True, capture_output=True,
                         text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(repo),
                                         "DEV_INVOICES_SHARE": str(tmp_path / "share")}).stdout
    assert f"invoices={repo}/.dev/demo-invoices" in out


def test_a_share_that_is_not_mounted_is_refused_and_nothing_is_made_in_it(repo, tmp_path):
    """The folder is only an empty mount point on the server's own disk: don't fill it."""
    share = tmp_path / "mount-point"
    share.mkdir()
    r = subprocess.run([str(repo / "scripts" / "dev.sh"), "sample-invoices"], cwd=repo, capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(repo), "DEV_INVOICES_SHARE": str(share)})
    assert r.returncode != 0 and "isn't mounted" in r.stderr and str(share) in r.stderr
    assert list(share.iterdir()) == []


def test_a_share_that_is_not_there_is_refused_and_never_created(repo, tmp_path):
    share = tmp_path / "gone"
    r = subprocess.run([str(repo / "scripts" / "dev.sh"), "sample-invoices"], cwd=repo, capture_output=True, text=True,
                       env={"PATH": "/usr/bin:/bin", "HOME": str(repo), "DEV_INVOICES_SHARE": str(share)})
    assert r.returncode != 0 and not share.exists()


def test_destroy_does_not_need_the_share_and_leaves_its_files(repo, tmp_path):
    """Taking a stack down must work with the NAS off, and never deletes what is on the share."""
    wt = worktree(repo, "old-branch")
    share = tmp_path / "share"
    (share / "old-branch").mkdir(parents=True)
    (share / "old-branch" / "kept.pdf").write_text("pdf")
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    out = subprocess.run([str(wt / "scripts" / "dev.sh"), "destroy"], cwd=wt, check=True, capture_output=True, text=True,
                         env={"PATH": f"{fake.parent}:/usr/bin:/bin", "HOME": str(wt), "DEV_INVOICES_SHARE": str(share)})
    assert (share / "old-branch" / "kept.pdf").read_text() == "pdf"
    assert "left" in out.stdout and str(share / "old-branch") in out.stdout


def test_down_removes_the_containers_anonymous_volumes_and_keeps_the_test_database(repo, tmp_path):
    """An image with a VOLUME gets an anonymous volume per container, which a plain `compose down` leaves behind."""
    wt = worktree(repo, "waiting")
    env = fake_tools(tmp_path, {})
    r = dev(wt, env, "down")
    assert r.returncode == 0, r.stderr
    calls = [c.split() for c in docker_calls(tmp_path) if c.startswith("compose")]
    removed = next(i for i, c in enumerate(calls) if "rm" in c and {"--stop", "--force", "--volumes"} <= set(c))
    down = next(i for i, c in enumerate(calls) if "down" in c)
    assert removed < down
    assert not {"-v", "--volumes"} & set(calls[down]), "down -v would delete the test database"


# ---- prune: removing the stacks of branches that have merged ----------------------------

def fake_tools(tmp_path, stacks, images=None, files=("dev/compose.yml", "dev/compose.traefik.yml")):
    """A stand-in docker (compose ls answers with `stacks`, {name: folder}) and crontab, logging each call."""
    import json
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    listing = tmp_path / "compose-ls.json"
    listing.write_text(json.dumps([{"Name": n, "Status": "running(3)",
                                    "ConfigFiles": ",".join(f"{d}/{name}" for name in files)}
                                   for n, d in stacks.items()]))
    (tmp_path / "images").write_text("\n".join(images or []))
    docker = bindir / "docker"
    docker.write_text(f"""#!/bin/sh
echo "$*" >> "{tmp_path}/docker.log"
case "$*" in
    "compose ls"*) cat "{listing}" ;;
    "ps -a"*) cat "{tmp_path}/images" ;;
esac
""")
    crontab = bindir / "crontab"
    crontab.write_text(f"""#!/bin/sh
if [ "$1" = -l ]; then [ -f "{tmp_path}/crontab" ] || exit 1; cat "{tmp_path}/crontab"
else cat > "{tmp_path}/crontab"; fi
""")
    docker.chmod(0o755)
    crontab.chmod(0o755)
    return {"PATH": f"{bindir}:/usr/bin:/bin", "HOME": str(tmp_path / "home")}


def dev(checkout, env, *args):
    return subprocess.run([str(checkout / "scripts" / "dev.sh"), *args], cwd=checkout, capture_output=True,
                          text=True, env=env)


def docker_calls(tmp_path):
    log = tmp_path / "docker.log"
    return log.read_text().splitlines() if log.exists() else []


def merged_worktree(main, name):
    """A worktree whose branch has a commit of its own, merged into main the way a pull request is."""
    wt = worktree(main, name)
    (wt / f"{name}.txt").write_text("work")
    git(wt, "add", ".")
    git(wt, "commit", "-q", "-m", "work")
    git(main, "merge", "-q", "--no-ff", "-m", "Merge pull request", f"worktree-{name}")
    (wt / ".dev").mkdir()
    (wt / ".dev" / "env").write_text("DEV_ADMIN_DB_PASS=x\n")
    return wt


def downs(tmp_path):
    return [c for c in docker_calls(tmp_path) if c.startswith("compose") and " down " in f"{c} "]


def test_prune_removes_the_stack_of_a_merged_branch(repo, tmp_path):
    wt = merged_worktree(repo, "done")
    env = fake_tools(tmp_path, {"garagebooks-dev-done": wt})
    r = dev(repo, env, "prune")
    assert r.returncode == 0, r.stderr
    assert any("-p garagebooks-dev-done" in c and "-v" in c.split() for c in downs(tmp_path))
    assert not (wt / ".dev").exists()
    assert (wt / "done.txt").exists(), "the checkout itself stays"
    assert "garagebooks-dev-done" in r.stdout


@pytest.mark.parametrize(("in_merged_pr", "pruned"), [("1", True), ("0", False)], ids=["squash-merged", "still-open"])
def test_prune_asks_github_about_a_branch_whose_commits_are_not_in_main(repo, tmp_path, in_merged_pr, pruned):
    """Pull requests are squash-merged, which leaves the branch's own commits out of main."""
    wt = worktree(repo, "squashed")
    (wt / "squashed.txt").write_text("work")
    git(wt, "add", ".")
    git(wt, "commit", "-q", "-m", "work")
    (wt / ".dev").mkdir()
    (wt / ".dev" / "env").write_text("DEV_ADMIN_DB_PASS=x\n")
    env = fake_tools(tmp_path, {"garagebooks-dev-squashed": wt})
    gh = tmp_path / "bin" / "gh"
    gh.write_text(f"#!/bin/sh\necho {in_merged_pr}\n")
    gh.chmod(0o755)
    r = dev(repo, env, "prune")
    assert r.returncode == 0, r.stderr
    assert bool(downs(tmp_path)) is pruned


def test_prune_keeps_branches_that_have_not_merged(repo, tmp_path):
    wip = worktree(repo, "wip")
    (wip / "wip.txt").write_text("work")
    git(wip, "add", ".")
    git(wip, "commit", "-q", "-m", "not merged yet")
    fresh = worktree(repo, "fresh")   # just made from main: its tip is main's own commit, not a merge
    env = fake_tools(tmp_path, {"garagebooks-dev-wip": wip, "garagebooks-dev-fresh": fresh,
                                "garagebooks-dev": repo, "garagebooks-dev-demo": repo})
    r = dev(repo, env, "prune")
    assert r.returncode == 0, r.stderr
    assert downs(tmp_path) == []


def test_prune_keeps_a_merged_checkout_with_uncommitted_changes(repo, tmp_path):
    wt = merged_worktree(repo, "dirty")
    (wt / "done.txt").write_text("still editing")
    env = fake_tools(tmp_path, {"garagebooks-dev-dirty": wt})
    r = dev(repo, env, "prune")
    assert downs(tmp_path) == [] and (wt / ".dev").exists()
    assert "uncommitted" in r.stdout


def test_prune_removes_the_demo_stack_of_a_merged_branch_too(repo, tmp_path):
    wt = merged_worktree(repo, "done")
    env = fake_tools(tmp_path, {"garagebooks-dev-done-demo": wt})
    dev(repo, env, "prune")
    assert any("-p garagebooks-dev-done-demo" in c for c in downs(tmp_path))


def test_prune_removes_a_stack_whose_checkout_is_gone(repo, tmp_path):
    gone = tmp_path / "removed-worktree"
    (gone / "grafana").mkdir(parents=True)      # all docker left behind: not a checkout any more
    env = fake_tools(tmp_path, {"garagebooks-dev-gone": gone, "teslamate-expenses-dev-old": tmp_path / "nowhere"},
                     images=["garagebooks:dev-gone", "postgres:18-trixie"])
    r = dev(repo, env, "prune")
    assert r.returncode == 0, r.stderr
    calls = docker_calls(tmp_path)
    assert any(c.startswith("compose -p garagebooks-dev-gone down -v") for c in calls)
    assert any(c.startswith("compose -p teslamate-expenses-dev-old down -v") for c in calls)
    assert "image rm garagebooks:dev-gone" in calls
    assert not any("image rm postgres" in c for c in calls), "only the stack's own build is removed"


def test_prune_dry_run_changes_nothing(repo, tmp_path):
    wt = merged_worktree(repo, "done")
    env = fake_tools(tmp_path, {"garagebooks-dev-done": wt, "garagebooks-dev-gone": tmp_path / "nowhere"})
    r = dev(repo, env, "prune", "--dry-run")
    assert r.returncode == 0, r.stderr
    assert downs(tmp_path) == [] and (wt / ".dev").exists()
    assert "garagebooks-dev-done" in r.stdout and "garagebooks-dev-gone" in r.stdout


@pytest.mark.parametrize("command, job", [("auto-prune", '/scripts/dev.sh" prune'), ("auto-sweep", '/scripts/sweep.sh" --apply')],
                         ids=["prune", "sweep"])
def test_a_cleanup_command_adds_and_removes_its_own_cron_entry_only(repo, tmp_path, command, job):
    env = fake_tools(tmp_path, {})
    (tmp_path / "crontab").write_text("0 6 * * * /opt/other-job.sh\n")
    wt = worktree(repo, "anywhere")
    other = "auto-sweep" if command == "auto-prune" else "auto-prune"
    assert dev(wt, env, command, "on").returncode == 0
    assert dev(wt, env, command, "on").returncode == 0      # twice: still one entry
    assert f"{other} off" in dev(wt, env, other).stdout
    tab = (tmp_path / "crontab").read_text()
    assert "/opt/other-job.sh" in tab
    jobs = [line for line in tab.splitlines() if str(repo) in line]
    # The main checkout's script: a worktree's folder goes away when it is removed.
    assert len(jobs) == 1 and f'"{repo}{job}' in jobs[0]
    assert f"{command} on" in dev(wt, env, command).stdout
    assert dev(wt, env, command, "off").returncode == 0
    assert (tmp_path / "crontab").read_text() == "0 6 * * * /opt/other-job.sh\n"


@pytest.mark.parametrize("files", [("dev/compose.yml",), ("docker-compose.dev.yml",)], ids=["now", "older-checkout"])
def test_prune_finds_a_stacks_checkout_from_its_compose_file(repo, tmp_path, files):
    """Stacks started before the dev files moved to dev/ are still listed with the old path."""
    path = repo / ".claude" / "worktrees" / "gone"
    env = fake_tools(tmp_path, {"garagebooks-dev-gone": path}, files=files)
    out = subprocess.run(["bash", str(repo / "scripts" / "dev.sh"), "prune", "--dry-run"], cwd=repo, env=env,
                         capture_output=True, text=True, check=True).stdout
    assert f"its checkout {path} is gone" in out
