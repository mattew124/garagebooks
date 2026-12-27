"""The claims sync keeps each lease's yearly budgets up with what the provider holds (POST /v1/budgets): a change is
a new dated row, so earlier figures stay as they were. All values are invented."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from garagebooks import claims
from tests.test_actual_deductions import clean, lease, sync
from tests.test_claims import client, fake, make_client  # noqa: F401 - fixtures used by name

D = Decimal
TODAY = datetime.now(ZoneInfo("Australia/Brisbane")).date()      # the app's APP_TZ in make_client
START = TODAY - timedelta(days=500)
YEAR_START = date(TODAY.year - (TODAY.month < 4), 4, 1)


def budget(pool, amount, car_id=1, **over):
    return {"car_id": car_id, "pool": pool, "yearly_amount": amount, "fbt_year_start": YEAR_START.isoformat(), **over}


def held(admin):
    return [(r["pool"], r["yearly_amount"], r["effective_from"]) for r in admin.execute(
        "SELECT pool, yearly_amount, effective_from FROM garagebooks.lease_budget ORDER BY pool, effective_from")]


def a_lease(admin, **over):
    admin.execute("UPDATE garagebooks.setting SET lease_budgets = true")
    return lease(admin, start_date=START.isoformat(), end_date=(TODAY + timedelta(days=500)).isoformat(), **over)


@pytest.fixture()
def tidy(admin):
    yield
    clean(admin)
    admin.execute("UPDATE garagebooks.setting SET lease_budgets = false")


def test_a_pool_with_no_budget_takes_the_providers_from_the_start_of_its_fbt_year(admin, client, fake, tidy):
    a_lease(admin)
    fake.config["budgets"] = [budget("insurance", 1300), budget("tyres", 0.01)]
    sync(client)
    since = max(START, YEAR_START)
    assert held(admin) == [("insurance", D("1300.00"), since), ("tyres", D("0.01"), since)]


def test_a_changed_budget_is_a_new_row_from_today_and_an_unchanged_one_is_left(admin, client, fake, tidy):
    lease_id = a_lease(admin)
    lease_id = admin.execute("SELECT id FROM garagebooks.lease").fetchone()["id"]
    for pool, amount in (("insurance", 1000), ("tyres", 400)):
        admin.execute("INSERT INTO garagebooks.lease_budget VALUES (%s, %s, %s, %s)", (lease_id, pool, amount, START))
    fake.config["budgets"] = [budget("insurance", 1300), budget("tyres", 400)]
    sync(client)
    assert held(admin) == [("insurance", D("1000.00"), START), ("insurance", D("1300.00"), TODAY),
                           ("tyres", D("400.00"), START)]
    fake.config["budgets"] = [budget("insurance", 1350)]      # changed again the same day: that day's row is corrected
    sync(client)
    assert held(admin)[1] == ("insurance", D("1350.00"), TODAY) and len(held(admin)) == 3
    page = client.get("/cars/1/lease").data.decode()
    assert "$1,350.00" in page and "$1,750.00" in page          # the budgets in force today, and their total
    assert f"changed {TODAY.day} {TODAY:%b %Y}" in page


@pytest.mark.parametrize("state", ["budgets off", "no such call", "no lease today"])
def test_nothing_is_changed(admin, client, fake, tidy, state):
    a_lease(admin)
    fake.config["budgets"] = [budget("insurance", 1300)]
    if state == "budgets off":
        admin.execute("UPDATE garagebooks.setting SET lease_budgets = false")
    elif state == "no such call":
        fake.config["override"]["budgets"] = (404, {"ok": False, "error": "no such call"})
    else:
        admin.execute("UPDATE garagebooks.lease SET end_date = %s", (TODAY - timedelta(days=1),))
    sync(client)
    assert held(admin) == []
    assert admin.execute("SELECT outcome FROM garagebooks.provider_sync").fetchone()["outcome"] == "synced"


@pytest.mark.parametrize("over", [{"pool": "lease"}, {"pool": "something"}, {"yearly_amount": -1},
                                  {"yearly_amount": "x"}, {"car_id": 99}, {"car_id": None}],
                         ids=["lease is no pool", "unknown pool", "negative", "not a number", "unknown car", "no car"])
def test_an_unusable_budget_row_is_dropped(over):
    assert claims.clean_budget({**budget("insurance", 5), **over}, {1}) is None
