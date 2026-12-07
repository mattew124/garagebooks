"""Open reminders are grouped by car; one can be added to a car, a type of car or all of them, never to a sold one."""
import re
from datetime import date

import pytest

from tests.test_app import ORIGIN
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_reminder_frequency import service_expense

pytestmark = pytest.mark.usefixtures("admin")


@pytest.fixture
def fleet(admin, ute):  # noqa: F811
    """Car 1 (electric) and car 2 (petrol or diesel), another electric one, and a sold one."""
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (3, 'Second EV', 'BEV')")
    admin.execute("INSERT INTO garagebooks.car (id, name, kind, sold_at, sale_price) VALUES (4, 'Old Banger', 'ICE', '2025-01-01', 1000)")
    yield
    admin.execute("DELETE FROM garagebooks.expense WHERE car_id IN (3, 4)")
    admin.execute("DELETE FROM garagebooks.car WHERE id IN (3, 4)")


def add(client, car, **extra):  # noqa: F811
    return client.post("/reminders", headers=ORIGIN, data={"car_id": car, "title": "Wipers", "every_months": "12", **extra})


def stored(admin):
    return admin.execute("SELECT car_id, due_date, due_km FROM garagebooks.reminder ORDER BY car_id, id").fetchall()


@pytest.mark.parametrize(("choice", "cars"), [
    pytest.param("2", [2], id="one-car"),
    pytest.param("kind:BEV", [1, 3], id="a-type"),
    pytest.param("kind:ICE", [2], id="a-type-without-its-sold-car"),
    pytest.param("all", [1, 2, 3], id="all-but-sold"),
])
def test_a_reminder_goes_to_the_cars_chosen(client, admin, fleet, choice, cars):  # noqa: F811
    assert add(client, choice).status_code == 303
    assert [r["car_id"] for r in stored(admin)] == cars


@pytest.mark.parametrize("choice", ["4", "kind:HEV", "kind:nonsense", "99"], ids=["sold", "no-such-car-of-type", "bad-type", "unknown"])
def test_a_choice_with_no_car_to_add_to_is_refused(client, admin, fleet, choice):  # noqa: F811
    assert add(client, choice).status_code == 400
    assert stored(admin) == []


def test_each_car_counts_from_its_own_last_time(client, admin, fleet):  # noqa: F811
    _, item = service_expense(admin, "Windscreen wipers", "2026-03-10 12:00+10", 50000, car=2)
    service_expense(admin, "Windscreen wipers", "2026-05-20 12:00+10", 20000, car=3)
    assert add(client, "all", service_item_id=str(item)).status_code == 303
    due = {r["car_id"]: r["due_date"] for r in stored(admin)}
    assert (due[2], due[3]) == (date(2027, 3, 10), date(2027, 5, 20))


def test_a_group_leaves_out_cars_the_service_item_does_not_suit(client, admin, fleet):  # noqa: F811
    item = admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Engine oil'").fetchone()["id"]
    assert add(client, "all", service_item_id=str(item)).status_code == 303
    assert [r["car_id"] for r in stored(admin)] == [2]


def test_one_car_that_cannot_be_counted_adds_none_and_is_named(client, admin, fleet):  # noqa: F811
    service_expense(admin, "Tyre rotation", "2026-03-10 12:00+10", 50000, car=2)
    resp = client.post("/reminders", headers=ORIGIN, data={"car_id": "all", "title": "Rotate", "every_km": "10000"})
    assert resp.status_code == 400 and "Second EV" in resp.data.decode()
    assert stored(admin) == []


def test_open_reminders_are_grouped_by_car(client, admin, fleet):  # noqa: F811
    for car, title in (("2", "A"), ("1", "B"), ("2", "C")):
        add(client, car, title=title)
    page = client.get("/reminders").data.decode()
    groups = re.findall(r'<section class="car-reminders" data-car="([^"]+)">(.*?)</section>', page, re.S)
    got = {name: re.findall(r'data-title="([^"]+)"', body) for name, body in groups}
    assert len(groups) == 2 and sorted(got.values()) == [["A", "C"], ["B"]]


def test_the_form_does_not_offer_a_sold_car(client, admin, fleet):  # noqa: F811
    form = client.get("/reminders").data.decode().split('id="add-reminder"')[1].split("</select>")[0]
    assert "Old Banger" not in form and "Second EV" in form and 'value="kind:BEV"' in form and 'value="all"' in form


def test_resolving_a_sold_cars_repeating_reminder_makes_no_next_one(client, admin, fleet):  # noqa: F811
    rid = admin.execute("INSERT INTO garagebooks.reminder (car_id, title, due_date, every_months) "
                        "VALUES (4, 'Wipers', '2025-01-01', 12) RETURNING id").fetchone()["id"]
    resp = client.post(f"/reminders/{rid}/resolve", headers=ORIGIN, data={"date": "2025-02-01"})
    assert resp.headers["Location"].endswith("msg=reminder_resolved_sold")
    assert len(stored(admin)) == 1


@pytest.mark.parametrize("existing", ["title", "service-item"])
def test_a_group_skips_a_car_that_already_has_it_and_says_so(client, admin, fleet, existing):  # noqa: F811
    item = str(admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Windscreen wipers'").fetchone()["id"])
    first = {"title": "wipers"} if existing == "title" else {"title": "Blades", "service_item_id": item}
    add(client, "2", **first)
    resp = add(client, "all", service_item_id=item)
    assert resp.status_code == 303
    assert [r["car_id"] for r in stored(admin)] == [1, 2, 3]
    name = admin.execute("SELECT name FROM garagebooks.car WHERE id = 2").fetchone()["name"]
    assert f"Already there, so not added again: {name}." in client.get(resp.headers["Location"]).data.decode()


def test_a_group_that_all_have_it_adds_nothing(client, admin, fleet):  # noqa: F811
    add(client, "all")
    resp = add(client, "all")
    assert resp.status_code == 400 and "already has this reminder" in resp.data.decode()
    assert len(stored(admin)) == 3
