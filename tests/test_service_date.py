"""The service date: the day the work was done, apart from the invoice's date (which claims and financing go by).
Reminders count from it, and a blank one means the invoice's date."""
from datetime import date
from zoneinfo import ZoneInfo

import pytest

from tests.test_app import ORIGIN, form, rows
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_reminder_frequency import service_expense

TZ = "Australia/Brisbane"


@pytest.mark.parametrize(("typed", "saved"), [
    pytest.param("2026-11-20", date(2026, 11, 20), id="a-later-day-than-the-invoice"),
    pytest.param("2026-11-01", date(2026, 11, 1), id="an-earlier-day"),
    pytest.param("", None, id="blank-means-the-invoice-date"),
])
def test_the_form_saves_the_service_date_apart_from_the_invoice_date(client, admin, typed, saved):  # noqa: F811
    assert client.post("/new", data=form(admin, service_date=typed), headers=ORIGIN).status_code == 303
    row = rows(admin)[0]
    assert row["service_date"] == saved
    assert row["occurred_at"].astimezone(ZoneInfo(TZ)).date() == date(2026, 11, 7)           # the invoice's date is untouched


def test_a_service_date_that_is_not_a_date_is_refused(client, admin):  # noqa: F811
    resp = client.post("/new", data=form(admin, service_date="last week"), headers=ORIGIN)
    assert resp.status_code == 400 and rows(admin) == []


def test_the_edit_page_shows_the_saved_service_date(client, admin):  # noqa: F811
    client.post("/new", data=form(admin, service_date="2026-11-20"), headers=ORIGIN)
    page = client.get(f"/{rows(admin)[0]['id']}/edit").data.decode()
    assert 'name="service_date" value="2026-11-20"' in page


def test_last_done_counts_from_the_service_date_not_the_invoice(client, admin, ute):  # noqa: F811
    eid, item = service_expense(admin, "Engine oil", "2026-03-01 12:00+10", 90000)
    admin.execute("UPDATE garagebooks.expense SET service_date = '2026-03-20' WHERE id = %s", (eid,))
    got = client.get("/api/reminder-last", query_string={"car_id": 2, "service_item_id": item}).get_json()
    assert got == {"date": "2026-03-20", "km": 90000.0}


def test_resolving_a_repeating_reminder_with_an_expense_counts_from_its_service_date(client, admin, ute):  # noqa: F811
    eid, item = service_expense(admin, "Engine oil", "2026-03-01 12:00+10", 90000)
    admin.execute("UPDATE garagebooks.expense SET service_date = '2026-03-20' WHERE id = %s", (eid,))
    rid = admin.execute("INSERT INTO garagebooks.reminder (car_id, title, service_item_id, due_date, every_months) "
                        "VALUES (2, 'Oil', %s, '2026-03-01', 12) RETURNING id", (item,)).fetchone()["id"]
    resp = client.post(f"/{eid}/reminders", headers=ORIGIN, data={"reminder_id": str(rid)})
    assert resp.status_code in (200, 303)
    done, following = (admin.execute("SELECT resolved_at, due_date FROM garagebooks.reminder ORDER BY id").fetchall())
    assert done["resolved_at"].astimezone().date() == date(2026, 3, 20)
    assert following["due_date"] == date(2027, 3, 20)
