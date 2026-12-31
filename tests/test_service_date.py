"""The service time: when the work was done, apart from the invoice's date and time (which claims and financing go by),
and further visits for work done in parts (four tyres bought, two fitted now and two later). Reminders and the
odometer go by the work, and a blank service time means the invoice's."""
from datetime import date, datetime
from decimal import Decimal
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
    client.post("/new", data=form(admin, wheels=["FL", "FR"], service_date="2026-11-20", service_time="09:30", visit_count="1",
                                  visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"], visit_odometer_0="58,100"),
                headers=ORIGIN)
    page = client.get(f"/{rows(admin)[0]['id']}/edit").data.decode()
    assert 'name="service_date" value="2026-11-20"' in page and 'name="service_time" value="09:30"' in page
    assert 'name="visit_date_0" value="2026-12-05"' in page and 'name="visit_odometer_0" inputmode="decimal" value="58100.0"' in page


def test_further_visits_are_saved_replaced_and_blank_rows_dropped(client, admin):  # noqa: F811
    client.post("/new", data=form(admin, wheels=["FL", "FR"], visit_count="3", visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"],
                                  visit_odometer_0="58100", visit_date_2="", visit_wheels_2=[]), headers=ORIGIN)
    got = visits(admin)
    assert [(v["service_at"], v["wheels"], v["odometer_km"]) for v in got] == [(at((2026, 12, 5)), ["RL", "RR"], 58100)]
    eid = rows(admin)[0]["id"]
    assert client.post(f"/{eid}/edit", data=form(admin, wheels=["FL", "FR"], visit_count="1", visit_date_0="2026-12-20",
                                                    visit_wheels_0=["RL", "RR"]), headers=ORIGIN).status_code == 303
    assert [v["service_at"] for v in visits(admin)] == [at((2026, 12, 20))]


def test_a_further_visit_with_no_date_is_refused(client, admin):  # noqa: F811
    resp = client.post("/new", data=form(admin, wheels=["FL", "FR"], visit_count="1", visit_wheels_0=["RL"]), headers=ORIGIN)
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


# ---- each wheel's last time -----------------------------------------------------------------------------------

def tyre_expense(admin, day, wheels, km, car=1):
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Tyres'").fetchone()["id"]
    return admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km, wheels) "
                         "VALUES (%s, %s, %s, 800, %s, %s) RETURNING id", (car, cat, f"{day} 12:00+10", km, wheels)).fetchone()["id"]


def test_each_wheels_last_time_is_the_latest_expense_or_visit_that_names_it(admin):
    from garagebooks import db
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Tyres'").fetchone()["id"]
    old = tyre_expense(admin, "2024-01-10", ["FL", "FR", "RL", "RR"], 30000)
    new = tyre_expense(admin, "2026-11-07", ["FL", "FR"], 57000)
    admin.execute("UPDATE garagebooks.expense SET service_at = '2026-11-20 09:00+10' WHERE id = %s", (new,))
    admin.execute("INSERT INTO garagebooks.expense_service_visit (expense_id, service_at, wheels, odometer_km) "
                  "VALUES (%s, '2026-12-05 12:00+10', ARRAY['RL', 'RR'], 58100)", (new,))
    got = db.wheel_last_done(admin, 1, category_id=cat)
    assert {w: (a.astimezone(TZ).date(), km) for w, (a, km) in got.items()} == {
        "FL": (date(2026, 11, 20), 57000), "FR": (date(2026, 11, 20), 57000),
        "RL": (date(2026, 12, 5), 58100), "RR": (date(2026, 12, 5), 58100)}
    assert old and db.wheel_last_done(admin, 2, category_id=cat) == {}            # another car's: nothing


def test_a_wheel_never_done_is_left_out_and_no_subject_means_nothing(admin):
    from garagebooks import db
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Tyres'").fetchone()["id"]
    tyre_expense(admin, "2026-11-07", ["FL", "FR"], 57000)
    assert set(db.wheel_last_done(admin, 1, category_id=cat)) == {"FL", "FR"}
    assert db.wheel_last_done(admin, 1) == {}


def test_the_expense_page_says_when_each_wheel_was_last_done(client, admin):  # noqa: F811
    eid = tyre_expense(admin, "2026-11-07", ["FL", "FR"], 57000)
    admin.execute("INSERT INTO garagebooks.expense_service_visit (expense_id, service_at, wheels) "
                  "VALUES (%s, '2026-12-05 12:00+10', ARRAY['RL', 'RR'])", (eid,))
    page = client.get(f"/{eid}").data.decode()
    assert "Each wheel last done" in page and "Rear left" in page and "05 Dec 2026" in page and "07 Nov 2026" in page


# ---- a visit's odometer from TeslaMate --------------------------------------------------------------------------

def test_a_visit_without_an_odometer_gets_the_teslamate_reading_for_its_time(client, admin, monkeypatch):  # noqa: F811
    from garagebooks import sources
    asked = []

    def reading(conn, teslamate, car_id, when, manual=True):
        asked.append((car_id, when, manual))
        return sources.Reading(58123.4, "teslamate")
    monkeypatch.setattr(sources, "odometer_at", reading)
    client.post("/new", data=form(admin, wheels=["FL", "FR"], visit_count="2", visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"], visit_date_1="2026-12-06", visit_wheels_1=["RL", "RR"],
                                  visit_odometer_1="58200"), headers=ORIGIN)
    assert [(v["service_at"].astimezone(TZ).date(), v["odometer_km"]) for v in visits(admin)] == [
        (date(2026, 12, 5), Decimal("58123.4")), (date(2026, 12, 6), 58200)]               # typed readings are kept
    assert asked == [(1, at((2026, 12, 5)), False)]                              # only asked for the blank one, TeslaMate's only


def test_a_visit_stays_blank_when_there_is_no_reading(client, admin, monkeypatch):  # noqa: F811
    from garagebooks import sources
    monkeypatch.setattr(sources, "odometer_at", lambda *a, **k: None)
    client.post("/new", data=form(admin, wheels=["FL", "FR"], visit_count="1", visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"]), headers=ORIGIN)
    assert [v["odometer_km"] for v in visits(admin)] == [None]


# ---- a service date read from the invoice ---------------------------------------------------------------------------

@pytest.mark.parametrize(("line", "expected"), [
    pytest.param("Date of service: 05/12/2026", date(2026, 12, 5), id="date-of-service"),
    pytest.param("Service Date 5 Dec 2026", date(2026, 12, 5), id="service-date-in-words"),
    pytest.param("Work completed on 05.12.2026", date(2026, 12, 5), id="work-completed-on"),
    pytest.param("Date completed: 05-12-2026", date(2026, 12, 5), id="date-completed"),
    pytest.param("Invoice Date: 05/12/2026", None, id="an-invoice-date-is-not-it"),
])
def test_the_invoice_can_say_when_the_work_was_done(line, expected):
    from garagebooks import invoices
    got = invoices.propose("", "inv.pdf", f"TAX INVOICE\nInvoice Date: 10/12/2026\n{line}\nTotal $80.00\n", [])
    assert got["service_date"] == expected


@pytest.mark.parametrize(("category", "kept"), [("Service", True), ("Tyres", True), ("Insurance", False), ("Registration", False)])
def test_only_work_on_the_car_keeps_a_service_date_and_further_times(client, admin, category, kept):  # noqa: F811
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = %s", (category,)).fetchone()["id"]
    data = form(admin, wheels=["FL", "FR"], category_id=str(cat), service_date="2026-11-20", visit_count="1", visit_date_0="2026-12-05",
                visit_wheels_0=["RL", "RR"])
    if category == "Service":       # only a per-wheel item part done leaves wheels for a further time
        brakes = str(admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Brakes'").fetchone()["id"])
        data.update({"service_item": [brakes], f"service_item_wheels_{brakes}": ["FL", "FR"]})
    assert client.post("/new", data=data, headers=ORIGIN).status_code == 303
    assert (rows(admin)[0]["service_at"] is not None) is kept and len(visits(admin)) == int(kept)
