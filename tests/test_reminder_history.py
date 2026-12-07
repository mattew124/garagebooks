"""Suggested reminders take the owner's own intervals, and each open reminder shows the times it was done before."""
import re
from datetime import date

import pytest

from tests.test_app import ORIGIN
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_reminder_frequency import service_expense

pytestmark = pytest.mark.usefixtures("admin")


def stored(admin):
    return admin.execute("SELECT * FROM garagebooks.reminder ORDER BY id").fetchall()


@pytest.mark.parametrize(("months", "km", "due_date", "due_km"), [
    pytest.param("6", "5000", date(2026, 9, 10), 55000, id="both-changed"),
    pytest.param("6", "", date(2026, 9, 10), None, id="months-only"),
    pytest.param("", "8000", None, 58000, id="km-only"),
])
def test_a_suggestion_is_added_with_the_intervals_chosen(client, admin, ute, months, km, due_date, due_km):  # noqa: F811
    service_expense(admin, "Engine oil", "2026-03-10 12:00+10", 50000)
    resp = client.post("/reminders/suggested", headers=ORIGIN, data={
        "pick": "2:engine_oil", "every_months:2:engine_oil": months, "every_km:2:engine_oil": km})
    assert resp.status_code == 303
    row, = stored(admin)
    assert (row["every_months"], row["every_km"]) == (int(months) if months else None, int(km) if km else None)
    assert (row["due_date"], row["due_km"]) == (due_date, due_km)


@pytest.mark.parametrize(("months", "km"), [
    pytest.param("", "", id="no-interval"),
    pytest.param("soon", "5000", id="not-a-number"),
    pytest.param("6", "-1", id="negative-km"),
])
def test_a_bad_interval_adds_nothing_and_says_so(client, admin, ute, months, km):  # noqa: F811
    service_expense(admin, "Engine oil", "2026-03-10 12:00+10", 50000)
    resp = client.post("/reminders/suggested", headers=ORIGIN, data={
        "pick": "2:engine_oil", "every_months:2:engine_oil": months, "every_km:2:engine_oil": km})
    assert resp.status_code == 400 and 'id="e-s-2-engine_oil"' in resp.data.decode()
    assert stored(admin) == []


def history_of(page, title):
    card = re.search(rf'<li class="reminder card"[^>]*data-status="(?!resolved)[^"]*"[^>]*data-title="{title}">(.*?)\n  </li>', page, re.S)[1]
    found = re.search(r'<details class="history">(.*?)</details>', card, re.S)
    return found[1] if found else None


def test_an_open_reminder_lists_every_time_it_was_done_before(client, admin, ute):  # noqa: F811
    client.post("/reminders", headers=ORIGIN, data={"car_id": "2", "title": "Tyre pressures", "every_months": "1"})
    assert history_of(client.get("/reminders").data.decode(), "Tyre pressures") is None
    for day in ("2026-01-05", "2026-02-06"):
        open_id = stored(admin)[-1]["id"]
        client.post(f"/reminders/{open_id}/resolve", headers=ORIGIN, data={"date": day, "km": "1000"})
    # Done before under the same name but not chained (deleted and added again) counts too; another car's doesn't.
    admin.execute("INSERT INTO garagebooks.reminder (car_id, title, due_date, resolved_at) VALUES "
                  "(2, 'tyre pressures', '2025-12-01', '2025-12-01 12:00+10'), (1, 'Tyre pressures', '2025-11-01', '2025-11-01 12:00+10')")
    shown = history_of(client.get("/reminders").data.decode(), "Tyre pressures")
    assert "Done 3 times" in shown
    assert shown.index("06 Feb 2026") < shown.index("05 Jan 2026") < shown.index("01 Dec 2025")
    assert "01 Nov 2025" not in shown and "without an expense" in shown
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 0


def test_earlier_expenses_for_the_item_are_times_it_was_done(client, admin, ute):  # noqa: F811
    first, item = service_expense(admin, "Engine oil", "2024-03-10 12:00+10", 30000)
    service_expense(admin, "Engine oil", "2025-03-10 12:00+10", 40000)
    service_expense(admin, "Brakes", "2025-04-10 12:00+10", 41000)          # another item: not it
    service_expense(admin, "Engine oil", "2025-05-10 12:00+10", 42000, car=1)
    client.post("/reminders", headers=ORIGIN, data={"car_id": "2", "title": "Oil change", "service_item_id": str(item),
                                                    "every_months": "12"})
    # One of those expenses also resolved an earlier reminder: listed once.
    admin.execute("INSERT INTO garagebooks.reminder (car_id, title, due_date, resolved_at, resolved_expense_id) "
                  "VALUES (2, 'Oil change', '2024-03-01', '2024-03-10 12:00+10', %s)", (first,))
    shown = history_of(client.get("/reminders").data.decode(), "Oil change")
    assert "Done 2 times" in shown
    assert shown.index("10 Mar 2025") < shown.index("10 Mar 2024")
    assert "10 Apr 2025" not in shown and "10 May 2025" not in shown


def test_suggestions_come_before_the_open_reminders(client, admin, ute):  # noqa: F811
    service_expense(admin, "Engine oil")
    page = client.get("/reminders").data.decode()
    assert page.index('id="suggested"') < page.index('id="open-heading"')
