"""The estimated odometer for a car TeslaMate doesn't track (garagebooks.odometer_estimate): from the readings near a
moment, shown beside an expense that has none, and never saved."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from tests.test_app import ORIGIN, category_id, client, form  # noqa: F401  (fixtures)

BRISBANE = ZoneInfo("Australia/Brisbane")


@pytest.fixture()
def wagon(admin):
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Wagon', 'ICE')")
    yield 2
    admin.execute("DELETE FROM garagebooks.expense WHERE car_id = 2")
    admin.execute("DELETE FROM garagebooks.car WHERE id = 2")


def reading(admin, car, day, km):
    admin.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (%s, %s, %s)", (car, day, km))


def estimate(admin, car, day):
    return admin.execute("SELECT garagebooks.odometer_estimate(%s, %s::timestamptz) AS km", (car, day)).fetchone()["km"]


@pytest.mark.parametrize(("readings", "day", "km"), [
    ([("2026-01-01", 10000), ("2026-01-11", 11000)], "2026-01-06", 10500),
    ([("2026-01-01", 10000), ("2026-01-31", 13000)], "2026-02-10", 14000),
    ([("2026-03-01", 10000), ("2026-03-31", 13000)], "2026-02-19", 9000),
    ([("2026-01-01", 10000), ("2026-01-31", 13000)], "2026-08-01", None),
    ([("2026-01-01", 10000)], "2026-01-05", None),
    ([("2026-01-01", 10000), ("2026-01-03", 10600)], "2026-01-05", None),
    ([("2026-01-01", 12000), ("2026-01-11", 11000)], "2026-01-06", None),
    ([], "2026-01-06", None),
], ids=["between two readings", "a little after the last, at its pace", "a little before the first", "long after the last",
        "one reading says nothing of pace", "two readings days apart say too little", "readings that go backwards", "no readings"])
def test_the_estimate(admin, wagon, readings, day, km):
    for at, value in readings:
        reading(admin, wagon, at, value)
    assert estimate(admin, wagon, day) == km


def test_readings_on_expenses_of_any_category_count(admin, wagon):
    for day, km, category in (("2026-01-01", 10000, "Tyres"), ("2026-01-11", 11000, "Insurance")):
        admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km) "
                      "VALUES (%s, %s, %s, 1, %s)", (wagon, category_id(admin, category), day, km))
    assert estimate(admin, wagon, "2026-01-06") == 10500


def test_a_car_teslamate_tracks_gets_no_estimate(admin, wagon):
    reading(admin, wagon, "2026-01-01", 10000)
    reading(admin, wagon, "2026-01-11", 11000)
    admin.execute("UPDATE garagebooks.car SET teslamate_car_id = 99 WHERE id = %s", (wagon,))
    assert estimate(admin, wagon, "2026-01-06") is None
    admin.execute("UPDATE garagebooks.car SET teslamate_car_id = NULL WHERE id = %s", (wagon,))


def test_the_list_and_the_expense_show_the_estimate_as_one_and_save_nothing(client, admin, wagon):
    reading(admin, wagon, "2026-01-01", 10000)
    reading(admin, wagon, "2026-01-11", 11000)
    data = form(admin, car_id=str(wagon), date="2026-01-06", time="00:00", odometer_km="", amount="5")
    assert client.post("/new", data=data, headers=ORIGIN).status_code in (302, 303)
    saved = admin.execute("SELECT id, odometer_km FROM garagebooks.expense").fetchone()
    assert saved["odometer_km"] is None
    for path in ("/", f"/{saved['id']}"):
        html = client.get(path).data.decode()
        assert "≈ 10,4" in html and "estimated" in html, path
