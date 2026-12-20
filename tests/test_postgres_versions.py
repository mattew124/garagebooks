"""The PostgreSQL versions this app supports are the ones TeslaMate supports, and are written down once
(garagebooks/compat.py). The suite runs on the newest by default and CI runs it again on the oldest,
so every image pinned in the repository, and what the README and setup page say, must agree with them."""

import re
from pathlib import Path

import pytest
import yaml

from garagebooks import compat

ROOT = Path(__file__).resolve().parent.parent
OLDEST = f"postgres:{compat.POSTGRES_OLDEST}-trixie"


def test_the_range_runs_from_oldest_to_newest():
    assert compat.POSTGRES_OLDEST <= compat.POSTGRES_NEWEST


def test_the_suite_runs_on_the_newest_by_default():
    source = (ROOT / "tests" / "conftest.py").read_text()
    assert 'os.environ.get("TEST_PG_IMAGE", f"postgres:{compat.POSTGRES_NEWEST}-trixie")' in source


def test_ci_runs_the_suite_on_the_oldest():
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    job = jobs["postgres-oldest"]
    run = [step for step in job["steps"] if "pytest" in step.get("run", "")]
    assert run, "postgres-oldest runs no tests"
    assert run[0]["env"]["TEST_PG_IMAGE"] == OLDEST


@pytest.mark.parametrize("path", [
    "scripts/teslamate-compat.sh",
    ".github/workflows/zap.yml",
    "docker-compose.dev.yml",
    "docs/development.md",
], ids=lambda p: p)
def test_every_pinned_image_is_the_newest(path):
    pins = set(re.findall(r"postgres:\d+", (ROOT / path).read_text()))
    assert pins == {f"postgres:{compat.POSTGRES_NEWEST}"}, f"{path} pins {sorted(pins)}"


@pytest.mark.parametrize("path", ["README.md", "docs/setup.md"], ids=lambda p: p)
def test_the_docs_state_the_range(path):
    text = (ROOT / path).read_text()
    assert f"PostgreSQL {compat.POSTGRES_OLDEST} to {compat.POSTGRES_NEWEST}" in text
