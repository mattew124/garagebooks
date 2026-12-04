"""Reminders work from how often first: the next due date and reading are worked out from when it was last done,
a one-off is what is left when the frequency is cleared, and the service items and bills that have an expense are
offered standard reminders to go with them."""
from datetime import date, datetime

import pytest

from garagebooks import recurrence, reminders, validation
from tests.test_app import ORIGIN, category_id
from tests.test_dev_stack import ROOT
from tests.test_fuel import client, ute  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")
TODAY = date(2026, 12, 5)


# ---- the arithmetic (pure) -----------------------------------------------------------------

@pytest.mark.parametrize(("months", "km", "last_date", "last_km", "now_km", "expected"), [
    pytest.param(12, 15000, date(2026, 3, 31), 90000, 99000, (date(2027, 3, 31), 105000), id="both-from-the-last-time"),
    pytest.param(12, 15000, None, None, 99000, (date(2027, 12, 5), 114000), id="from-today-and-the-odometer-now"),
    pytest.param(12, None, date(2026, 1, 31), None, None, (date(2027, 1, 31), None), id="months-only"),
    pytest.param(1, None, date(2026, 1, 31), None, None, (date(2026, 2, 28), None), id="a-short-month-clamps"),
    pytest.param(None, 10000, date(2026, 1, 1), 5000, None, (None, 15000), id="km-only-ignores-the-date"),
    pytest.param(None, 10000, None, None, None, (None, None), id="km-with-no-reading-anywhere"),
    pytest.param(None, None, date(2026, 1, 1), 5000, 6000, (None, None), id="no-frequency-no-schedule"),
])
def test_first_due(months, km, last_date, last_km, now_km, expected):
    assert recurrence.first_due(months, km, last_date, last_km, TODAY, now_km) == expected


# ---- what the form must say ----------------------------------------------------------------

def parse(**form):
    return validation.parse_reminder_form({"title": "Engine oil", **form}, {1}, set(), 1, today=TODAY, current_km=99000)


def test_a_frequency_alone_is_enough_and_gives_the_next_due():
    values, errors = parse(every_months="12", every_km="15000")
    assert errors == {}
    assert (values["due_date"], values["due_km"]) == (date(2027, 12, 5), 114000)


def test_last_done_moves_the_next_due():
    values, errors = parse(every_months="12", last_date="2026-03-01", last_km="90000", every_km="15000")
    assert errors == {} and (values["due_date"], values["due_km"]) == (date(2027, 3, 1), 105000)


def test_a_due_date_typed_over_the_calculated_one_is_kept():
    values, _ = parse(every_months="12", due_date="2027-01-15")
    assert values["due_date"] == date(2027, 1, 15)


def test_with_no_frequency_it_is_a_one_off_and_needs_its_own_due():
    values, errors = parse(due_date="2027-01-15")
    assert errors == {} and values["every_months"] is None and values["due_date"] == date(2027, 1, 15)
    assert "due_date" in parse()[1]


def test_a_bad_last_done_is_refused():
    assert "last_date" in parse(every_months="12", last_date="soon")[1]


# ---- the pages -----------------------------------------------------------------------------

def test_adding_a_reminder_by_its_frequency_stores_the_due_it_works_out(client, admin, ute):
    resp = client.post("/reminders", data={"car_id": "2", "title": "Cabin air filter", "every_months": "24",
                                           "last_date": "2026-02-10"}, headers=ORIGIN)
    assert resp.status_code == 303
    row = admin.execute("SELECT due_date, every_months FROM garagebooks.reminder").fetchone()
    assert (row["due_date"], row["every_months"]) == (date(2028, 2, 10), 24)


def test_the_form_puts_how_often_before_when_it_is_due():
    html = (ROOT / "garagebooks/templates/_reminder_fields.html").read_text()
    assert html.index('name="every_months"') < html.index('name="last_date"') < html.index('name="due_date"')


# ---- last done, from the car's expenses ----------------------------------------------------

def service_expense(admin, item_name, when="2026-03-01 12:00+10", km=90000, car=2):
    eid = admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km) "
                        "VALUES (%s, %s, %s, 200, %s) RETURNING id", (car, category_id(admin, "Service"), when, km)).fetchone()["id"]
    item = admin.execute("SELECT id FROM garagebooks.service_item WHERE name = %s", (item_name,)).fetchone()["id"]
    admin.execute("INSERT INTO garagebooks.expense_service_item (expense_id, item_id) VALUES (%s, %s)", (eid, item))
    return eid, item


def test_last_done_is_the_latest_expense_with_that_item(client, admin, ute):
    service_expense(admin, "Engine oil", "2025-01-01 12:00+10", 70000)
    service_expense(admin, "Engine oil", "2026-03-01 12:00+10", 90000)
    service_expense(admin, "Brakes", "2026-09-01 12:00+10", 99000)          # another item: not it
    item = admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Engine oil'").fetchone()["id"]
    got = client.get("/api/reminder-last", query_string={"car_id": 2, "service_item_id": item}).get_json()
    assert got == {"date": "2026-03-01", "km": 90000.0}
    assert client.get("/api/reminder-last", query_string={"car_id": 2}).get_json() == {"date": None, "km": None}


# ---- suggestions ---------------------------------------------------------------------------

def titles(conn, **kw):
    return sorted(s["title"] for s in reminders.suggestions(conn, TODAY, **kw))


def test_a_serviced_item_is_suggested_with_the_standard_interval_from_its_last_expense(admin, ute):
    service_expense(admin, "Engine oil")
    got = {s["title"]: s for s in reminders.suggestions(admin, TODAY)}
    oil = got["Engine oil"]
    assert (oil["months"], oil["km"], oil["due_date"], oil["due_km"]) == (12, 15000, date(2027, 3, 1), 105000)
    assert "Oil filter" not in got and "Engine air filter" not in got       # nothing was spent on those


def test_the_standard_intervals_are_the_ones_the_owner_asked_for():
    standard = {s["key"]: s for s in reminders.STANDARD}
    assert [(standard[k]["months"], standard[k]["km"]) for k in ("engine_oil", "oil_filter", "air_filter")] == \
        [(12, 15000), (12, 15000), (24, 30000)]


def test_an_open_reminder_for_the_item_or_a_car_that_cant_use_it_means_no_suggestion(client, admin, ute):
    service_expense(admin, "Engine oil")
    service_expense(admin, "Engine oil", car=1)                              # car 1 is electric: no engine oil
    assert titles(admin) == ["Engine oil"]
    assert {s["car_id"] for s in reminders.suggestions(admin, TODAY)} == {2}
    item = admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Engine oil'").fetchone()["id"]
    client.post("/reminders", data={"car_id": "2", "title": "Oil", "service_item_id": str(item), "every_months": "12"}, headers=ORIGIN)
    assert titles(admin) == []


def test_a_bill_is_suggested_by_its_category(admin, ute):
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) VALUES (2, %s, '2026-02-10 12:00+10', 900)",
                  (category_id(admin, "Insurance"),))
    got = {s["title"]: s for s in reminders.suggestions(admin, TODAY)}
    assert got["Insurance renewal"]["due_date"] == date(2027, 2, 10)


def test_the_page_offers_them_and_adding_ticked_ones_creates_the_reminders(client, admin, ute):
    service_expense(admin, "Engine oil")
    page = client.get("/reminders").data.decode()
    assert 'id="suggested"' in page and "Engine oil" in page
    resp = client.post("/reminders/suggested", data={"pick": "2:engine_oil"}, headers=ORIGIN)
    assert resp.status_code == 303
    row = admin.execute("SELECT title, due_date, every_months, every_km, service_item_id FROM garagebooks.reminder").fetchone()
    assert (row["title"], row["due_date"], row["every_months"], row["every_km"]) == ("Engine oil", date(2027, 3, 1), 12, 15000)
    assert row["service_item_id"] is not None
    assert 'id="suggested"' not in client.get("/reminders").data.decode()   # nothing left to suggest


def test_an_unknown_pick_creates_nothing(client, admin, ute):
    assert client.post("/reminders/suggested", data={"pick": "2:no_such"}, headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.reminder").fetchone()["n"] == 0


def test_saving_a_serviced_expense_goes_on_to_the_suggestions(client, admin, ute):
    item = admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Engine oil'").fetchone()["id"]
    resp = client.post("/new", data={"car_id": "2", "category_id": str(category_id(admin, "Service")), "date": "2026-10-08",
                                     "time": "09:00", "amount": "200", "service_item": str(item)}, headers=ORIGIN)
    assert resp.status_code == 303 and "/reminders" in resp.headers["Location"]
    assert "Engine oil" in client.get(resp.headers["Location"]).data.decode()
