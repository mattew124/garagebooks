"""The Trips and tolls dashboard: its queries run with and without TeslaMate, and its figures are the tolls'."""

import json

import pytest

from garagebooks import dashboard, linkt, sources
from tests.test_sources import queries, runnable

SHIPPED = json.loads(dashboard.TRIPS_SOURCE.read_text())


@pytest.fixture()
def tolls(admin):
    admin.execute("INSERT INTO garagebooks.category (name, kind) VALUES ('Tolls', 'running')")
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor, notes, latitude, longitude) "
                  "SELECT 1, id, '2026-03-01 11:40+10', a, 'Example Tunnel', 'Linkt toll: Tunnel East. tag 1', -10.5, 120.25 "
                  "FROM garagebooks.category, unnest(ARRAY[7.00, 3.00]) a WHERE name = 'Tolls'")
    yield
    admin.execute("DELETE FROM garagebooks.expense")
    admin.execute("DELETE FROM garagebooks.category WHERE name = 'Tolls'")


@pytest.mark.parametrize("state", [pytest.param(sources.OK, marks=pytest.mark.teslamate), sources.ABSENT],
                         ids=["with TeslaMate", "without"])
def test_every_panel_runs(admin, tolls, state):
    dash = dashboard.render_trips("UTC", "", teslamate=sources.TeslaMate(state))
    for sql in queries(dash):
        admin.execute(runnable(sql)).fetchall()
    assert ("positions" in json.dumps(dash)) == (state == sources.OK)


def test_the_figures_are_the_tolls(admin, tolls):
    dash = dashboard.render_trips("UTC", "", teslamate=sources.TeslaMate(sources.ABSENT))

    def first(title, ref="A"):
        panel = next(p for p in dash["panels"] if p["title"] == title)
        return admin.execute(runnable(next(t["rawSql"] for t in panel["targets"] if t["refId"] == ref))).fetchall()

    assert first("Toll cost")[0]["cost"] == 10 and list(first("Tolls per 100 km")[0].values()) == [None]
    assert [(r["Road"], r["Charges"], r["Cost"]) for r in first("By road")] == [("Example Tunnel", 2, 10)]
    marker = first("Where tolls were charged", "B")[0]
    assert marker["Gantry"] == "Tunnel East" and float(marker["latitude"]) == -10.5


def test_it_names_tolls_as_the_import_does():
    text = json.dumps(SHIPPED)
    assert all(f"'{name}'" in text for name in linkt.CATEGORY_NAMES)
    ids = [p["id"] for p in SHIPPED["panels"]]
    assert len(ids) == len(set(ids))


def test_it_is_written_only_once_there_is_a_toll(tmp_path):
    dashboard.export(tmp_path, "UTC", "")
    assert not (tmp_path / dashboard.TRIPS_FILENAME).exists()
    dashboard.export(tmp_path, "UTC", "", trips=True)
    assert json.loads((tmp_path / dashboard.TRIPS_FILENAME).read_text())["uid"] == "garagebooks-trips"
    main = json.loads((tmp_path / dashboard.FILENAME).read_text())
    assert any(link.get("tags") == ["garagebooks"] for link in main["links"])
