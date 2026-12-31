"""Rules for work on the car: which wheels is compulsory, work can't be done in the future, further times exist only
while some wheels are still to do, and the list shows when the work was done."""
from datetime import date, timedelta

import pytest

from tests.test_app import ORIGIN, category_id, form, rows
from tests.test_fuel import client, ute  # noqa: F401 - fixtures

ALL = ["FL", "FR", "RL", "RR"]
FUTURE = (date.today() + timedelta(days=40)).isoformat()


def brakes(admin):
    return str(admin.execute("SELECT id FROM garagebooks.service_item WHERE name = 'Brakes'").fetchone()["id"])


def visits(admin):
    return admin.execute("SELECT * FROM garagebooks.expense_service_visit ORDER BY service_at").fetchall()


def post(client, admin, **over):  # noqa: F811
    return client.post("/new", data=form(admin, **over), headers=ORIGIN)


@pytest.mark.parametrize(("over", "words"), [
    pytest.param(lambda a: {"wheels": []}, "Tick which wheels", id="tyres-without-wheels"),
    pytest.param(lambda a: {"category_id": str(category_id(a, "Service")), "service_item": [brakes(a)]},
                 "Tick which wheels for Brakes", id="brakes-without-wheels"),
    pytest.param(lambda a: {"wheels": ["FL", "FR"], "visit_count": "1", "visit_date_0": "2026-12-05"},
                 "Tick which wheels for each further time", id="further-time-without-wheels"),
])
def test_which_wheels_is_compulsory(client, admin, over, words):  # noqa: F811
    resp = post(client, admin, **over(admin))
    assert resp.status_code == 400 and words in resp.data.decode() and rows(admin) == []


@pytest.mark.parametrize("over", [
    pytest.param({"service_date": FUTURE}, id="service-date"),
    pytest.param({"wheels": ["FL"], "visit_count": "1", "visit_date_0": FUTURE, "visit_wheels_0": ["FR"]}, id="further-time"),
    pytest.param({"date": FUTURE}, id="invoice-date-standing-for-the-service-date"),
])
def test_work_cant_be_done_in_the_future(client, admin, over):  # noqa: F811
    resp = post(client, admin, **over)
    assert resp.status_code == 400 and "in the future" in resp.data.decode() and rows(admin) == []


def test_a_registration_can_be_dated_in_the_future(client, admin):  # noqa: F811
    assert post(client, admin, category_id=str(category_id(admin, "Registration")), date=FUTURE).status_code == 303


@pytest.mark.parametrize(("wheels", "kept"), [
    pytest.param(["FL", "FR"], 1, id="two-left-to-do"),
    pytest.param(ALL, 0, id="all-four-done"),
])
def test_further_times_are_kept_only_while_some_wheels_are_left(client, admin, wheels, kept):  # noqa: F811
    resp = post(client, admin, wheels=wheels, visit_count="1", visit_date_0="2026-12-05", visit_wheels_0=["RL", "RR"])
    assert resp.status_code == 303 and len(visits(admin)) == kept


def test_a_service_with_no_per_wheel_item_has_no_further_times(client, admin):  # noqa: F811
    resp = post(client, admin, category_id=str(category_id(admin, "Service")), visit_count="1", visit_date_0="2026-12-05")
    assert resp.status_code == 303 and visits(admin) == []


def test_the_list_shows_when_the_work_was_done(client, admin):  # noqa: F811
    post(client, admin, wheels=["FL", "FR"], service_date="2026-11-20", visit_count="1", visit_date_0="2026-12-05",
         visit_wheels_0=["RL", "RR"])
    cell = client.get("/").data.decode().split('class="date"')[1].split("</td>")[0]
    assert "07 Nov 2026" in cell and "done 20 Nov 2026" in cell and "also 05 Dec 2026" in cell
