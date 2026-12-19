"""The service time: when the work was done, apart from the invoice's date and time (which claims and financing go by),
and further visits for work done in parts (four tyres bought, two fitted now and two later). Reminders and the
odometer go by the work, and a blank service time means the invoice's."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from tests.test_app import ORIGIN, form, rows
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_reminder_frequency import service_expense

TZ = ZoneInfo("Australia/Brisbane")


def at(day, hour=12, minute=0):
    return datetime(*day, hour, minute, tzinfo=TZ)


def visits(admin):
    return admin.execute("SELECT * FROM garagebooks.expense_service_visit ORDER BY service_at").fetchall()


@pytest.mark.parametrize(("typed", "saved"), [
    pytest.param({"service_date": "2026-11-20", "service_time": "09:30"}, at((2026, 11, 20), 9, 30), id="date-and-time"),
    pytest.param({"service_date": "2026-11-01"}, at((2026, 11, 1)), id="no-time-means-noon"),
    pytest.param({"service_date": ""}, None, id="blank-means-the-invoice"),
])
def test_the_form_saves_the_service_time_apart_from_the_invoice(client, admin, typed, saved):  # noqa: F811
    assert client.post("/new", data=form(admin, **typed), headers=ORIGIN).status_code == 303
    row = rows(admin)[0]
    assert row["service_at"] == saved
    assert row["occurred_at"].astimezone(TZ).date() == date(2026, 11, 7)           # the invoice's moment is untouched


@pytest.mark.parametrize("bad", [
    pytest.param({"service_date": "last week"}, id="not-a-date"),
    pytest.param({"service_time": "09:30"}, id="a-time-without-a-date"),
])
def test_a_service_time_that_cant_be_read_is_refused(client, admin, bad):  # noqa: F811
    resp = client.post("/new", data=form(admin, **bad), headers=ORIGIN)
    assert resp.status_code == 400 and rows(admin) == []


def test_the_edit_page_shows_the_saved_service_time_and_visits(client, admin):  # noqa: F811
    client.post("/new", data=form(admin, service_date="2026-11-20", service_time="09:30", visit_count="1",
                                  visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"], visit_odometer_0="58,100"),
                headers=ORIGIN)
    page = client.get(f"/{rows(admin)[0]['id']}/edit").data.decode()
    assert 'name="service_date" value="2026-11-20"' in page and 'name="service_time" value="09:30"' in page
    assert 'name="visit_date_0" value="2026-12-05"' in page and 'name="visit_odometer_0" inputmode="decimal" value="58100.0"' in page


def test_further_visits_are_saved_replaced_and_blank_rows_dropped(client, admin):  # noqa: F811
    client.post("/new", data=form(admin, visit_count="3", visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"],
                                  visit_odometer_0="58100", visit_date_2="", visit_wheels_2=[]), headers=ORIGIN)
    got = visits(admin)
    assert [(v["service_at"], v["wheels"], v["odometer_km"]) for v in got] == [(at((2026, 12, 5)), ["RL", "RR"], 58100)]
    eid = rows(admin)[0]["id"]
    assert client.post(f"/{eid}/edit", data=form(admin, visit_count="1", visit_date_0="2027-01-10"), headers=ORIGIN).status_code == 303
    assert [v["service_at"] for v in visits(admin)] == [at((2027, 1, 10))]


def test_a_further_visit_with_no_date_is_refused(client, admin):  # noqa: F811
    resp = client.post("/new", data=form(admin, visit_count="1", visit_wheels_0=["RL"]), headers=ORIGIN)
    assert resp.status_code == 400 and "date of each further visit" in resp.data.decode() and rows(admin) == []


def test_last_done_goes_by_the_service_time_then_a_later_visit(client, admin, ute):  # noqa: F811
    eid, item = service_expense(admin, "Engine oil", "2026-03-01 12:00+10", 90000)
    admin.execute("UPDATE garagebooks.expense SET service_at = '2026-03-20 12:00+10' WHERE id = %s", (eid,))
    got = client.get("/api/reminder-last", query_string={"car_id": 2, "service_item_id": item}).get_json()
    assert got == {"date": "2026-03-20", "km": 90000.0}
    admin.execute("INSERT INTO garagebooks.expense_service_visit (expense_id, service_at, odometer_km) "
                  "VALUES (%s, '2026-05-02 12:00+10', 91500)", (eid,))
    got = client.get("/api/reminder-last", query_string={"car_id": 2, "service_item_id": item}).get_json()
    assert got == {"date": "2026-05-02", "km": 91500.0}


def test_resolving_a_repeating_reminder_counts_from_when_the_work_was_done(client, admin, ute):  # noqa: F811
    eid, item = service_expense(admin, "Engine oil", "2026-03-01 12:00+10", 90000)
    admin.execute("UPDATE garagebooks.expense SET service_at = '2026-03-20 12:00+10' WHERE id = %s", (eid,))
    rid = admin.execute("INSERT INTO garagebooks.reminder (car_id, title, service_item_id, due_date, every_months) "
                        "VALUES (2, 'Oil', %s, '2026-03-01', 12) RETURNING id", (item,)).fetchone()["id"]
    resp = client.post(f"/{eid}/reminders", headers=ORIGIN, data={"reminder_id": str(rid)})
    assert resp.status_code in (200, 303)
    done, following = admin.execute("SELECT resolved_at, resolved_km, due_date FROM garagebooks.reminder ORDER BY id").fetchall()
    assert done["resolved_at"].astimezone(TZ).date() == date(2026, 3, 20)
    assert following["due_date"] == date(2027, 3, 20)


def test_the_odometer_estimate_is_for_the_service_time_not_the_invoice(admin):
    """garagebooks.odometer_estimate is asked about the service time: readings near the invoice don't answer for it."""
    from garagebooks import db
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (7, 'Estimate car', 'ICE') ON CONFLICT DO NOTHING")
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Service'").fetchone()["id"]
    for day, km in (("2026-01-01", 1000), ("2026-02-01", 2000)):
        admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km) "
                      "VALUES (7, %s, %s, 1, %s)", (cat, f"{day} 12:00+10", km))
    eid = admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, service_at) "
                        "VALUES (7, %s, '2026-02-01 12:00+10', 1, '2026-01-01 12:00+10') RETURNING id", (cat,)).fetchone()["id"]
    try:
        assert db.get_expense(admin, eid)["odometer_estimate"] == 1000
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE car_id = 7")
        admin.execute("DELETE FROM garagebooks.car WHERE id = 7")
