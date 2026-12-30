"""scripts/image-needed.sh: whether a merge needs a new edge image, judged against the commit of the last one."""
import subprocess

import pytest

from tests.test_dev_stack import ROOT
from tests.test_ship import git

SCRIPT = ROOT / "scripts" / "image-needed.sh"


def commit(repo, *paths):
    for path in paths:
        file = repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"{file.read_text() if file.exists() else ''}more\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "garagebooks/db.py")
    return tmp_path


def needed(repo, base, head):
    return subprocess.run(["bash", str(SCRIPT), base, head], cwd=repo, capture_output=True, text=True,
                          check=True).stdout.strip()


@pytest.mark.parametrize(("paths", "answer"), [
    (["docs/setup.md", "README.md", "changelog.d/+x.fixed.md"], "false"),
    (["tests/test_app.py", "tests/fake_connector.py"], "false"),
    (["scripts/dev.sh", "docker-compose.dev.yml", "grafana/provider.dev.yml", "Makefile"], "false"),
    (["docs/setup.md", "garagebooks/db.py"], "true"),
    (["garagebooks/static/leaflet/README.md"], "true"),       # copied into the image with the app
    (["grafana/fuel.json"], "true"),
    (["requirements.txt"], "true"),
    ([".dockerignore"], "true"),
    ([".github/workflows/edge.yml"], "true"),                 # sets the build's arguments
], ids=["docs", "tests", "dev-stack-files", "app", "in-image-markdown", "dashboard", "packages", "ignore-file",
        "build-workflow"])
def test_only_what_goes_into_the_image_needs_one(repo, paths, answer):
    base = git(repo, "rev-parse", "HEAD")
    assert needed(repo, base, commit(repo, *paths)) == answer


def test_everything_the_dockerfile_copies_needs_an_image(repo):
    """A new COPY line must be added to the script, or its changes would never be built."""
    copies = [line.split()[1:-1] for line in (ROOT / "Dockerfile").read_text().splitlines() if line.startswith("COPY ")]
    for source in (path for line in copies for path in line):
        changed = f"{source}/new.py" if (ROOT / source).is_dir() else source
        base = git(repo, "rev-parse", "HEAD")
        assert needed(repo, base, commit(repo, changed)) == "true", source


def test_a_code_merge_before_a_docs_merge_still_gets_its_image(repo):
    """The docs push cancels the code commit's run, so the comparison is with the last image, not the last commit."""
    published = git(repo, "rev-parse", "HEAD")
    commit(repo, "garagebooks/db.py")
    assert needed(repo, published, commit(repo, "docs/setup.md")) == "true"


def test_code_moved_out_of_the_app_needs_an_image(repo):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "docs").mkdir()
    git(repo, "mv", "garagebooks/db.py", "docs/db.py")
    assert needed(repo, base, commit(repo)) == "true"


@pytest.mark.parametrize("base", ["", "f" * 40], ids=["no-image-yet", "unknown-commit"])
def test_an_image_is_built_when_the_last_one_cannot_be_compared(repo, base):
    assert needed(repo, base, git(repo, "rev-parse", "HEAD")) == "true"
