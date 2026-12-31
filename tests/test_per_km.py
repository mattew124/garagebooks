"""Claiming by the kilometre (a car claiming by the kilometre for that FBT year): charging expenses can't be
claimed and are paid personally, the reimbursement is what the fuel or charging pool spends, and the tax saved on it
reaches the dashboard's figures. All figures invented."""

import json
import re
from datetime import date
from decimal import Decimal

import pytest

from garagebooks import claims as claim_lib
from garagebooks import dashboard, db, lease, notices
from tests.test_after_tax import set_rate
from tests.test_claims import ORIGIN, client, expense, fake, lease as add_lease, said  # noqa: F401 - fixtures
from tests.test_fbt import pool_line, text_of

D = Decimal
TZ = "Australia/Brisbane"


@pytest.fixture(autouse=True)
def rates_put_back(admin):
    """The ATO rates aren't emptied between tests: one that changes them leaves them as it found them."""
    before = admin.execute("SELECT * FROM garagebooks.ev_charging_rate").fetchall()
    yield
    admin.execute("DELETE FROM garagebooks.ev_charging_rate")
    for row in before:
        admin.execute(f"INSERT INTO garagebooks.ev_charging_rate ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
                      list(row.values()))


def reimbursed(admin, start="2025-10-01", end="2028-09-30", ticked=True):
    add_lease(admin, start, end)
    if ticked:          # from the first FBT year on: the later ones follow it
        admin.execute("INSERT INTO garagebooks.car_charging_method (car_id, fbt_year, method) VALUES (1, 2022, 'per_km')")


def charging(admin, amount="100.00", at="2025-11-10 01:00+00"):
    return expense(admin, category="Charging", amount=amount, at=at, vendor="Example Charger")


def readings(admin, *points):
    for day, km in points:
        admin.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (1, %s, %s)",
                      (f"{day} 12:00+10", km))


@pytest.mark.parametrize(("pool", "per_km", "blocked"), [
    ("fuel_charging", True, True), ("fuel_charging", False, False), ("tyres", True, False)])
def test_only_charging_is_blocked_by_claiming_by_the_kilometre(pool, per_km, blocked):
    reason = claim_lib.block_reason(pool, D(10), True, per_km)
    assert (reason is not None and "per kilometre" in reason) == blocked
    assert claim_lib.claimable(pool, D(10), True, False, per_km) == (not blocked)


@pytest.mark.parametrize(("ticked", "kind", "at", "can"), [
    pytest.param(True, "BEV", "2025-11-10 01:00+00", False, id="claimed-by-the-km"),
    pytest.param(False, "BEV", "2025-11-10 01:00+00", True, id="actual-cost"),
    pytest.param(True, "PHEV", "2025-11-10 01:00+00", False, id="plug-in-hybrid"),
    pytest.param(True, "ICE", "2025-11-10 01:00+00", True, id="not-electric"),
    pytest.param(True, "BEV", "2028-09-30 01:00+00", False, id="last-day"),
])
def test_where_a_charging_expense_can_be_claimed(client, admin, fake, ticked, kind, at, can):
    reimbursed(admin, ticked=ticked)
    admin.execute("UPDATE garagebooks.car SET kind = %s WHERE id = 1", (kind,))
    mine = charging(admin, at=at)
    assert (f"/{mine}/claim" in said(client.get("/"))) == can
    assert (f"/{mine}/claim" in said(client.get("/?state=ready"))) == can
    for resp in (client.get(f"/{mine}/claim"), client.post(f"/{mine}/claim", headers=ORIGIN),
                 client.post(f"/{mine}/claim/submit", headers=ORIGIN)):
        assert (resp.status_code == 400 and "per kilometre" in said(resp)) != can
    if not can:
        assert not [c for c in fake.calls if c[1] in ("/v1/preview", "/v1/submit")]


def test_no_ready_to_claim_notice_or_offer_for_charging(client, admin):
    reimbursed(admin)
    mine, tyres = charging(admin), expense(admin, at="2025-11-10 01:00+00")
    admin.execute("UPDATE garagebooks.provider_sync SET started_at = now() + interval '1 hour', outcome = 'synced'")
    keys = [n.key for n in notices.claimable_notices(admin, __import__("zoneinfo").ZoneInfo(TZ))]
    assert keys == [f"claimable:{tyres}"]
    offered = said(client.get(f"/?offer={mine},{tyres}"))
    assert f"/{tyres}/claim" in offered and f"/{mine}/claim" not in offered


def test_a_claim_already_recorded_stays(client, admin):
    reimbursed(admin)
    mine = charging(admin)
    admin.execute("INSERT INTO garagebooks.expense_claim (expense_id, provider, provider_id, reference, amount)"
                  " VALUES (%s, 'Example', 'P1', 'REF9', 100)", (mine,))
    assert "REF9" in said(client.get("/claims"))
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense_claim").fetchone()["n"] == 1


@pytest.mark.parametrize(("claimed", "choice", "packaged"), [
    pytest.param(False, None, False, id="paid-personally"),
    pytest.param(True, None, True, id="already-claimed"),
    pytest.param(False, True, True, id="the-owners-own-choice"),
])
def test_an_unclaimable_charging_expense_is_not_packaged(admin, claimed, choice, packaged):
    reimbursed(admin)
    mine, tyres = charging(admin), expense(admin, at="2025-11-10 01:00+00")
    admin.execute("UPDATE garagebooks.expense SET packaged = %s WHERE id = %s", (choice, mine))
    if claimed:
        admin.execute("INSERT INTO garagebooks.expense_claim (expense_id, provider, provider_id, amount)"
                      " VALUES (%s, 'Example', 'P1', 100)", (mine,))
    in_sql = {r["expense_id"]: r["packaged"] for r in admin.execute(
        "SELECT * FROM garagebooks.expense_after_tax(%s)", (TZ,))}
    in_app = {r["id"]: lease.is_packaged(r["packaged"], r["lease_id"] is not None, r["kind"], r["per_km"])
              for r in db.after_tax_facts(admin, TZ)}
    assert in_sql == in_app == {mine: packaged, tyres: True}


def test_the_fuel_pool_spends_the_reimbursement_not_the_charging(client, admin):
    reimbursed(admin)
    charging(admin)                                                     # per km: paid personally
    charging(admin, amount="30.00", at="2025-09-15 01:00+00")           # before the lease
    readings(admin, ("2025-09-30", 10000), ("2026-03-31", 12000))       # 2,000 km x 4.20 c = $84.00
    set_rate(client)
    client.post("/settings", data={"lease_budgets": "1"}, headers=ORIGIN)
    body = client.get("/cars/1/fbt?year=2025").data.decode()
    assert "$114.00" in pool_line(body, "fuel_charging")
    foot = text_of(re.search(r"<tfoot>.*?</tfoot>", body.split('id="fbt-pools"')[1], re.S).group(0))
    assert "$100.00" in foot and "paid yourself" in foot.lower()


def test_an_unknown_distance_leaves_the_pool_unavailable(client, admin):
    reimbursed(admin)
    charging(admin)
    client.post("/settings", data={"lease_budgets": "1"}, headers=ORIGIN)
    line = pool_line(client.get("/cars/1/fbt?year=2025").data.decode(), "fuel_charging")
    assert "unavailable" in line and "$100.00" not in line


def year_rows(admin, function):
    return {r["income_year"]: r for r in admin.execute(f"SELECT * FROM garagebooks.{function} ORDER BY income_year")}


@pytest.fixture()
def two_years(client, admin):
    """A reimbursed lease from 1 October 2025; 1,000 km in FBT 2025 up to 30 June, 1,000 km from April to June 2026
    (FBT 2026, income year 2025) and 500 km after 1 July."""
    reimbursed(admin)
    set_rate(client)
    admin.execute("INSERT INTO garagebooks.ev_charging_rate (fbt_year, cents_per_km) VALUES (2025, 4.20), (2026, 5.00)"
                  " ON CONFLICT (fbt_year) DO UPDATE SET cents_per_km = excluded.cents_per_km")
    readings(admin, ("2025-09-30", 10000), ("2026-03-31", 11000), ("2026-06-30", 12000), ("2026-09-30", 12500))
    return client


def test_the_dashboard_counts_the_tax_saved_on_the_reimbursement(two_years, admin):
    found = year_rows(admin, "home_charging_year('Australia/Brisbane')")
    # 2025-26: 1,000 km x 4.20 c + 1,000 km x 5.00 c = 92.00, at 32%; 2026-27: 500 km x 5.00 c = 25.00
    assert (found[2025]["amount"], found[2025]["tax_saved"]) == (D("92.00"), D("29.44"))
    assert found[2026]["amount"] == D("25.00")
    after = year_rows(admin, "after_tax_by_income_year('Australia/Brisbane')")
    assert after[2025]["running_after_tax"] == -found[2025]["tax_saved"]
    package = year_rows(admin, "package_cost_year()")
    assert package[2025]["tax_saved"] >= found[2025]["tax_saved"]
    assert package[2025]["household_cost"] == after[2025]["lease_household"] - found[2025]["tax_saved"]


def test_an_unknown_odometer_is_unknown_on_the_dashboard_too(client, admin):
    reimbursed(admin)
    set_rate(client)
    charging(admin)
    row = year_rows(admin, "home_charging_year('Australia/Brisbane')")[2025]
    assert row["km"] is None and row["tax_saved"] is None
    assert year_rows(admin, "after_tax_by_income_year('Australia/Brisbane')")[2025]["running_after_tax"] is None


@pytest.mark.parametrize("title", ["Running costs after tax", "After tax by FBT year", "After tax by category and FBT year"])
def test_the_dashboard_panels_take_the_reimbursement_in(title):
    panels = json.loads(dashboard.SOURCE.read_text())["panels"]
    (panel,) = [p for p in panels if p["title"] == title]
    assert "garagebooks.home_charging_segments('$tz')" in panel["targets"][0]["rawSql"]


def test_the_claims_page_sets_what_was_declared_against_what_was_paid(client, admin):
    reimbursed(admin)
    admin.execute("INSERT INTO garagebooks.ev_charging_rate (fbt_year, cents_per_km) VALUES (2025, 4.20), (2026, 5.00)"
                  " ON CONFLICT (fbt_year) DO UPDATE SET cents_per_km = excluded.cents_per_km")
    readings(admin, ("2026-03-31", 11000))
    declared = admin.execute(
        "INSERT INTO garagebooks.declaration (car_id, car_name, status, closing_date, closing_odometer, total_km, email_on,"
        " sent_at) VALUES (1, 'Test car', 'sent', '2026-04-10', 11200, 500, true, now()) RETURNING id").fetchone()["id"]
    admin.execute("INSERT INTO garagebooks.declaration_part (declaration_id, seq, opening_date, opening_odometer,"
                  " closing_date, closing_odometer, year_end, filename, pdf) VALUES (%s, 0, '2026-03-20', 10700,"
                  " '2026-04-10', 11200, false, 'a.pdf', 'x')", (declared,))
    admin.execute("INSERT INTO garagebooks.provider_transaction (provider, provider_id, occurred_on, amount, kind, car_id)"
                  " VALUES ('Example', 'T1', '2026-04-20', 10.00, 'per_km_charging', 1)")
    box = text_of(re.search(r'id="per-km".*?</section>', said(client.get("/claims")), re.S).group(0))
    assert "300 km" in box and "4.20" in box and "$12.60" in box      # up to 31 March
    assert "200 km" in box and "5.00" in box and "$10.00" in box      # from 1 April
    assert "$22.60" in box and "$10.00" in box


@pytest.mark.parametrize(("ticked", "saved"), [(True, True), (False, False)])
def test_declarations_can_only_be_turned_on_for_a_car_claiming_by_the_kilometre(client, admin, ticked, saved):
    today = date.today()
    reimbursed(admin, f"{today.year - 1}-01-01", f"{today.year + 1}-12-31", ticked)
    resp = client.post("/settings/claims/declaration", headers=ORIGIN, data={
        "enabled": "1", "cars_posted": "1", "cars": "1", "recipient": "claims@example.com"})
    assert (resp.status_code == 303) == saved
    assert saved or "claims by the kilometre today" in said(resp)


# ---- a plug-in hybrid: only charging is paid personally, and only the electric kilometres are paid for --------------

@pytest.mark.parametrize(("per_100km", "litres", "km"), [
    pytest.param(2.0, 20, D("1000.0"), id="known"),
    pytest.param(None, 20, None, id="no-consumption-figure"),
    pytest.param(2.0, None, None, id="no-fill-up"),
])
def test_a_plug_in_hybrids_electric_kilometres(client, admin, per_100km, litres, km):
    reimbursed(admin)
    set_rate(client)
    admin.execute("UPDATE garagebooks.car SET kind = 'PHEV', hybrid_l_per_100km = %s WHERE id = 1", (per_100km,))
    readings(admin, ("2025-09-30", 10000), ("2026-03-31", 12000))          # 2,000 km in FBT 2025
    if litres:
        fill = expense(admin, category="Fuel", at="2025-11-10 01:00+00")
        admin.execute("UPDATE garagebooks.expense SET litres = %s WHERE id = %s", (litres, fill))
        assert f"/{fill}/claim" in said(client.get("/"))                   # petrol is still claimed
    mine = charging(admin)
    assert f"/{mine}/claim" not in said(client.get("/"))
    segments = admin.execute("SELECT km, amount FROM garagebooks.home_charging_segments(%s) WHERE fbt_year = 2025", (TZ,)).fetchall()
    found = None if any(r["km"] is None for r in segments) else sum(r["km"] for r in segments)
    assert found == km
    box = text_of(re.search(r'id="fbt-reimbursement".*?</div>', said(client.get("/cars/1/fbt?year=2025")), re.S).group(0))
    assert ("$42.00" in box) == (km is not None)
    assert ("not known" in box.lower()) == (km is None)
