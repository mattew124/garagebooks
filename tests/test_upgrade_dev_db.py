"""scripts/upgrade-dev-db.sh: a dev stack's test database left on an older PostgreSQL major (when
compat.POSTGRES_NEWEST is raised) is dumped by its own version and loaded into the new one, so its test
data survives. The postgres images (18+) refuse to start while an older cluster sits in the volume.
Runs real postgres containers on a throwaway volume."""

import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "upgrade-dev-db.sh"
OLD, NEW = 18, 19

pytestmark = pytest.mark.skipif(not shutil.which("docker"), reason="needs docker")


def docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check)


def psql(container, sql):
    for _ in range(60):
        result = docker("exec", container, "psql", "-X", "-At", "-U", "teslamate", "-d", "teslamate", "-c", sql,
                        check=False)
        if result.returncode == 0:
            return result.stdout.strip()
        time.sleep(1)
    raise AssertionError(result.stderr)


def start(volume, major):
    name = f"gbtest-pg-{uuid.uuid4().hex[:8]}"
    docker("run", "-d", "--name", name, "-e", "POSTGRES_USER=teslamate", "-e", "POSTGRES_DB=teslamate",
           "-e", "POSTGRES_PASSWORD=test-only", "-v", f"{volume}:/var/lib/postgresql", f"postgres:{major}-trixie")
    return name


def stop(name):
    docker("rm", "-f", "-v", name, check=False)


@pytest.fixture
def volume():
    name = f"gbtest-upgrade-{uuid.uuid4().hex[:8]}"
    docker("volume", "create", name)
    yield name
    docker("volume", "rm", "-f", name, check=False)


@pytest.fixture
def old_database(volume):
    db = start(volume, OLD)
    try:
        psql(db, "CREATE SCHEMA garagebooks; CREATE TABLE garagebooks.expense (amount int);"
                 " INSERT INTO garagebooks.expense VALUES (42); CREATE ROLE reader LOGIN;"
                 # The dev seed copies TeslaMate's cars without the rows they point at, with foreign keys off:
                 # a dump can't be loaded back, so the upgrade must keep the cluster as it is.
                 " CREATE TABLE car_settings (id int PRIMARY KEY);"
                 " CREATE TABLE cars (settings_id int REFERENCES car_settings);"
                 " SET session_replication_role = replica; INSERT INTO cars VALUES (1);")
    finally:
        stop(db)
    return volume


def upgrade(volume, *flags):
    return subprocess.run(["bash", str(SCRIPT), *flags, volume, str(NEW)], capture_output=True, text=True,
                          check=False)


def test_an_older_database_is_upgraded_with_its_data(old_database):
    assert upgrade(old_database, "--needed").returncode == 0
    result = upgrade(old_database)
    assert result.returncode == 0, result.stderr
    db = start(old_database, NEW)
    try:
        assert psql(db, "SELECT amount FROM garagebooks.expense") == "42"
        assert psql(db, "SELECT count(*) FROM pg_roles WHERE rolname = 'reader'") == "1"
        assert psql(db, "SELECT settings_id FROM cars") == "1"
        assert psql(db, "SHOW server_version_num")[:2] == str(NEW)
        # The old cluster is kept, out of the path the image looks in, until the stack is reset.
        kept = docker("run", "--rm", "-v", f"{old_database}:/v", "--entrypoint", "cat", f"postgres:{NEW}-trixie",
                      f"/v/{OLD}/pre-upgrade/PG_VERSION").stdout.strip()
        assert kept == str(OLD)
    finally:
        stop(db)


@pytest.mark.parametrize("state", ["current", "missing"])
def test_nothing_to_do(volume, state):
    if state == "current":
        stop(start(volume, NEW))
    else:
        volume = f"gbtest-none-{uuid.uuid4().hex[:8]}"
    assert upgrade(volume, "--needed").returncode == 1
    result = upgrade(volume)
    assert result.returncode == 0 and result.stdout == ""


def test_it_refuses_while_a_container_uses_the_volume(old_database):
    db = start(old_database, OLD)
    try:
        result = upgrade(old_database)
        assert result.returncode != 0 and "in use" in result.stderr
        assert psql(db, "SELECT amount FROM garagebooks.expense") == "42"
    finally:
        stop(db)


def test_the_dev_stack_upgrades_before_it_starts_the_database():
    body = (ROOT / "scripts" / "dev.sh").read_text().split("prepare_database() {", 1)[1].split("\n}\n", 1)[0]
    assert body.index("upgrade-dev-db.sh") < body.index("compose up -d --wait dev-db")


def test_a_failed_upgrade_changes_nothing(old_database):
    # Not the old cluster's superuser, so pg_upgrade refuses.
    result = subprocess.run(["bash", str(SCRIPT), old_database, str(NEW)], capture_output=True, text=True,
                            check=False, env={"PATH": "/usr/bin:/bin", "DB_USER": "nobody"})
    assert result.returncode != 0 and "nothing was changed" in result.stderr
    left = docker("run", "--rm", "-v", f"{old_database}:/v", "--entrypoint", "ls", f"postgres:{NEW}-trixie",
                  f"/v/{NEW}").stdout.split()
    assert "docker" not in left, "a half-made new cluster was left behind"
    db = start(old_database, OLD)
    try:
        assert psql(db, "SELECT amount FROM garagebooks.expense") == "42"
    finally:
        stop(db)
