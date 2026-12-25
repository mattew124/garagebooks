"""The yearly savings of a lease, per car and income year (1 July to 30 June): the one-off setup fee of a lease
(a cost, deductible by the associate and not through the salary packaging provider), the depreciation the
owner's tax return (MyTax) shows in place of the calculated one, the GST on the post-tax contribution (paid
from pre-tax salary), and the breakdown the charts draw (garagebooks.package_cost_year()). The post-tax
contribution itself is set by the car's value and comes in as the lease's post-tax payment. All figures are
invented, on the worked example of tests/test_associate_tax.py: a car valued at $40,000 leased from
1 July 2026 for $1,000 a month; you at 39% (37% and not exempt), the associate at 30% + 2% (stands for $90,000.50).
"""

import re
from decimal import Decimal

import psycopg
import pytest

from tests.test_associate_tax import associate_lease, choose, years
from tests.test_lease import ORIGIN, app, connect, good_form  # noqa: F401 - app is a fixture

D = Decimal


def clean(conn):
    conn.execute("DELETE FROM garagebooks.lease")           # takes the depreciation overrides with it
    conn.execute("TRUNCATE garagebooks.tax_choice")


def test_a_setup_fee_is_deducted_by_the_associate_and_is_a_cost_of_the_household(admin):
    try:
        lease_id = associate_lease(admin, setup_fee="500")
        choose(admin)
        first, second = years(admin, lease_id)[2026], years(admin, lease_id)[2027]
        # 12,000 payments - 10,000 depreciation - 500 setup fee = 1,500 of business income, taxed at 30% + 2%
        assert first["setup_fee"] == D("500.00") and first["business_income"] == D("1500.00")
        assert (first["associate_tax"], first["associate_medicare"], first["small_business_offset"]) == (
            D("450.00"), D("30.00"), D("47.13"))
        assert first["associate_cost"] == D("432.87")
        assert first["household_cost"] == D("500.00") + D("432.87") - D("4680.00")     # the fee, their tax, your saving
        assert second["setup_fee"] == D("0.00")                                         # one-off: the first year only
    finally:
        clean(admin)


def test_a_setup_fee_is_in_the_income_year_of_its_date(admin):
    try:
        lease_id = associate_lease(admin, setup_fee="500", setup_fee_date="2027-08-15")
        choose(admin)
        got = years(admin, lease_id)
        assert (got[2026]["setup_fee"], got[2027]["setup_fee"]) == (D("0.00"), D("500.00"))
        assert got[2027]["business_income"] == D("12000.00") - D("7500.00") - D("500.00")
    finally:
        clean(admin)


def test_a_setup_fee_on_a_lease_that_is_not_an_associate_lease_is_a_plain_cost(admin):
    try:
        plain = associate_lease(admin, associate_lease=False, financier="Example Finance")
        with_fee = associate_lease(admin, associate_lease=False, financier="Example Finance", setup_fee="500")
        choose(admin)
        assert years(admin, with_fee)[2026]["household_cost"] - years(admin, plain)[2026]["household_cost"] == D("500.00")
    finally:
        clean(admin)


def test_a_lease_without_a_setup_fee_has_none(admin):
    try:
        lease_id = associate_lease(admin)
        choose(admin)
        assert years(admin, lease_id)[2026]["setup_fee"] == D("0.00")
    finally:
        clean(admin)


def test_the_tax_return_depreciation_replaces_the_calculated_one_and_carries_forward(admin):
    try:
        lease_id = associate_lease(admin)
        admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount, note)"
                      " VALUES (%s, 2026, 9000, 'per MyTax')", (lease_id,))
        choose(admin)
        got = years(admin, lease_id)
        first, second = got[2026], got[2027]
        assert (first["depreciation"], first["depreciation_calculated"], first["depreciation_source"]) == (
            D("9000.00"), D("10000.00"), "mytax")
        assert first["business_income"] == D("3000.00") and first["associate_cost"] == D("864.93")
        # the next year starts from 40,000 - 9,000, so 31,000 x 25%
        assert (second["depreciation"], second["depreciation_calculated"], second["depreciation_source"]) == (
            D("7750.00"), D("7750.00"), "calculated")
    finally:
        clean(admin)


def test_a_depreciation_figure_for_a_year_the_lease_is_not_held_changes_nothing(admin):
    try:
        lease_id = associate_lease(admin)
        admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount) VALUES (%s, 2030, 1)", (lease_id,))
        choose(admin)
        got = years(admin, lease_id)
        assert set(got) == {2026, 2027} and got[2026]["depreciation_source"] == "calculated"
    finally:
        clean(admin)


@pytest.mark.parametrize("amount, year", [(-1, 2026), (1, 1800)], ids=["negative", "year-out-of-range"])
def test_the_depreciation_figure_is_checked(admin, amount, year):
    try:
        lease_id = associate_lease(admin)
        with pytest.raises(psycopg.errors.CheckViolation):
            admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount) VALUES (%s, %s, %s)",
                          (lease_id, year, amount))
    finally:
        clean(admin)


def test_the_gst_on_the_post_tax_contribution_is_paid_from_pre_tax_salary(admin):
    try:
        lease_id = associate_lease(admin, associate_lease=False, financier="Example Finance", posttax_payment="120")
        choose(admin)
        first = years(admin, lease_id)[2026]
        assert first["contribution"] == D("1440.00") and first["contribution_gst"] == D("130.91")   # 120 / 11 x 12 pays
        assert first["pretax"] == D("12130.91") and first["employee_saving"] == D("4731.05")        # x 39%
        # payments 13,440 + the GST 130.91 - what it saves
        assert first["household_cost"] == D("13440.00") + D("130.91") - D("4731.05")
    finally:
        clean(admin)


def test_no_post_tax_payment_means_no_contribution_gst(admin):
    try:
        lease_id = associate_lease(admin)
        choose(admin)
        first = years(admin, lease_id)[2026]
        assert (first["contribution"], first["contribution_gst"]) == (D("0.00"), D("0.00"))
    finally:
        clean(admin)


COMPONENTS = ("pretax_payments", "contribution", "provider_fee", "contribution_gst", "setup_fee", "associate_cost")


def breakdown(conn, lease_id):
    return {r["income_year"]: r for r in conn.execute(
        "SELECT * FROM garagebooks.package_cost_year() WHERE lease_id = %s ORDER BY income_year", (lease_id,))}


@pytest.mark.parametrize("over", [
    {"setup_fee": "500", "posttax_payment": "120", "admin_fee": "2.60"},                        # an associate lease with it all
    {"associate_lease": False, "financier": "Example Finance", "posttax_payment": "120", "admin_fee": "2.60",
     "setup_fee": "300"},                                                                           # a novated lease
    {}], ids=["associate", "novated", "plain"])
def test_the_chart_breakdown_adds_up_to_the_household_cost(admin, over):
    try:
        lease_id = associate_lease(admin, **over)
        admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount) VALUES (%s, 2027, 7000)", (lease_id,))
        choose(admin)
        for year, row in breakdown(admin, lease_id).items():
            costs = sum(row[c] for c in COMPONENTS)
            assert costs - row["payments_received"] - row["tax_saved"] == row["household_cost"], year
            assert row["household_cost"] == years(admin, lease_id)[year]["household_cost"]
    finally:
        clean(admin)


def test_the_chart_breakdown_shows_the_contribution_as_a_cost_the_associate_receives_back(admin):
    try:
        lease_id = associate_lease(admin, posttax_payment="120", admin_fee="2.60", setup_fee="500")
        choose(admin)
        first = breakdown(admin, lease_id)[2026]
        assert (first["pretax_payments"], first["contribution"], first["provider_fee"]) == (
            D("12000.00"), D("1440.00"), D("31.20"))
        assert first["setup_fee"] == D("500.00") and first["contribution_gst"] == D("130.91")
        assert first["payments_received"] == D("13440.00")           # pre-tax + post-tax payments: the associate's income
        novated = associate_lease(admin, associate_lease=False, financier="Example Finance", start="2026-07-01")
        assert breakdown(admin, novated)[2026]["payments_received"] == D("0.00")    # nobody receives them back
    finally:
        clean(admin)


def test_the_chart_breakdown_is_unknown_without_the_brackets_never_zero(admin):
    try:
        lease_id = associate_lease(admin)
        row = breakdown(admin, lease_id)[2026]
        assert row["tax_saved"] is None and row["household_cost"] is None
        assert row["pretax_payments"] == D("12000.00")                # what needs no bracket is still shown
    finally:
        clean(admin)


def test_the_restricted_role_can_read_the_new_things(pg, admin):
    with psycopg.connect(pg.app_url) as conn:                          # one transaction, rolled back
        conn.execute("SELECT * FROM garagebooks.package_cost_year()").fetchall()
        conn.execute("SELECT * FROM garagebooks.lease_depreciation").fetchall()
        conn.execute("UPDATE garagebooks.lease SET setup_fee = 1")
        conn.rollback()
    assert pg.provision().returncode == 0


# ---- the lease form ---------------------------------------------------------------------------------------------

def test_the_lease_form_saves_the_setup_fee_and_its_date(app):
    client, url, car_id = app
    assert 'name="setup_fee"' in client.get(f"/cars/{car_id}/lease/new").data.decode()
    form = good_form(setup_fee="500", setup_fee_date="2026-07-20")
    assert client.post(f"/cars/{car_id}/lease/new", data=form, headers=ORIGIN).status_code == 303
    with connect(url) as conn:
        row = conn.execute("SELECT setup_fee, setup_fee_date FROM garagebooks.lease").fetchone()
    assert (row["setup_fee"], str(row["setup_fee_date"])) == (D("500.00"), "2026-07-20")


@pytest.mark.parametrize("over, field", [({"setup_fee": "-5"}, "setup_fee"), ({"setup_fee": "abc"}, "setup_fee"),
                                         ({"setup_fee": "5", "setup_fee_date": "31/02"}, "setup_fee_date")],
                         ids=["negative", "not a number", "bad date"])
def test_the_lease_form_refuses_a_bad_setup_fee(app, over, field):
    client, url, car_id = app
    bad = client.post(f"/cars/{car_id}/lease/new", data=good_form(**over), headers=ORIGIN)
    assert bad.status_code == 400
    with connect(url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM garagebooks.lease").fetchone()["n"] == 0


# ---- entering the tax return's depreciation -----------------------------------------------------------------------

def post_depreciation(client, car_id, lease_id, **form):
    return client.post(f"/cars/{car_id}/lease/{lease_id}/depreciation", data=form, headers=ORIGIN)


def test_the_fbt_page_takes_the_tax_returns_depreciation_and_shows_it_beside_the_calculated_one(app):
    client, url, car_id = app
    with connect(url) as conn:
        lease_id = associate_lease(conn, car_id=car_id, value="40000")
        choose(conn)
    page = client.get(f"/cars/{car_id}/fbt?year=2027").data.decode()
    assert f'action="/cars/{car_id}/lease/{lease_id}/depreciation"' in page
    assert post_depreciation(client, car_id, lease_id, income_year="2026", amount="9,000", note="per MyTax",
                             fbt_year="2027").status_code == 303
    with connect(url) as conn:
        assert years(conn, lease_id)[2026]["depreciation"] == D("9000.00")
        assert conn.execute("SELECT note FROM garagebooks.lease_depreciation").fetchone()["note"] == "per MyTax"
    page = client.get(f"/cars/{car_id}/fbt?year=2027").data.decode()
    assert "9,000.00" in page and "10,000.00" in page                     # the figure from the return, and the calculated
    assert post_depreciation(client, car_id, lease_id, income_year="2026", amount="", fbt_year="2027").status_code == 303
    with connect(url) as conn:                                              # blank puts the calculation back
        assert years(conn, lease_id)[2026]["depreciation_source"] == "calculated"
        assert conn.execute("SELECT count(*) AS n FROM garagebooks.lease_depreciation").fetchone()["n"] == 0


@pytest.mark.parametrize("form", [{"income_year": "2026", "amount": "-1"}, {"income_year": "2026", "amount": "abc"},
                                  {"income_year": "1800", "amount": "5"}, {"income_year": "x", "amount": "5"},
                                  {"income_year": "2031", "amount": "5"}],
                         ids=["negative", "not a number", "year out of range", "not a year", "year the lease isn't held"])
def test_a_bad_tax_return_depreciation_is_refused_and_changes_nothing(app, form):
    client, url, car_id = app
    with connect(url) as conn:
        lease_id = associate_lease(conn, car_id=car_id, value="40000")
    assert post_depreciation(client, car_id, lease_id, **form).status_code == 400
    with connect(url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM garagebooks.lease_depreciation").fetchone()["n"] == 0


def test_the_depreciation_of_another_cars_or_a_plain_lease_is_not_found(app):
    client, url, car_id = app
    with connect(url) as conn:
        plain = associate_lease(conn, car_id=car_id, associate_lease=False, financier="Example Finance")
    assert post_depreciation(client, car_id, plain, income_year="2026", amount="5").status_code == 404
    assert post_depreciation(client, car_id, 999999, income_year="2026", amount="5").status_code == 404


def test_a_lease_with_no_value_for_the_car_has_no_depreciation_not_the_car_limits(admin):
    try:
        lease_id = associate_lease(admin, cost=None)
        choose(admin)
        first = years(admin, lease_id)[2026]
        assert first["depreciation"] is None and first["associate_cost"] is None and first["household_cost"] is None
    finally:
        clean(admin)


def test_the_cost_of_the_car_is_not_a_value_for_depreciation_only_the_tax_returns_figures_are(admin):
    try:
        lease_id = associate_lease(admin, cost="40000", depreciation_value=None)            # a cost, no value for depreciation
        choose(admin)
        assert years(admin, lease_id)[2026]["depreciation"] is None
        admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount) VALUES (%s, 2026, 9000)", (lease_id,))
        first = years(admin, lease_id)
        assert (first[2026]["depreciation"], first[2026]["depreciation_source"]) == (D("9000.00"), "mytax")
        assert first[2026]["household_cost"] is not None
        assert first[2027]["depreciation"] is None                  # nothing is worked out from a value: enter the next year's
    finally:
        clean(admin)


# ---- the first lease: the FBT base value is the car's value for depreciation; renewals carry on from it -------------

def first(admin, base="40000", **over):
    return associate_lease(admin, depreciation_value=None, fbt_base_value=base, first_lease=True, **over)


def test_a_first_lease_depreciates_from_its_fbt_base_value(admin):
    try:
        lease_id = first(admin)
        choose(admin)
        rows = years(admin, lease_id)
        assert (rows[2026]["depreciation"], rows[2027]["depreciation"]) == (D("10000.00"), D("7500.00"))
        assert rows[2026]["depreciation_source"] == "calculated"
    finally:
        clean(admin)


def test_the_fbt_base_value_above_the_car_limit_is_limited_to_it(admin):
    try:
        lease_id = first(admin, base="100000")
        assert years(admin, lease_id)[2026]["depreciation"] == D("17418.50")        # 25% of the limit
    finally:
        clean(admin)


def test_a_lease_that_is_not_the_first_works_nothing_out_from_its_fbt_base_value(admin):
    try:
        lease_id = associate_lease(admin, depreciation_value=None, fbt_base_value="40000")
        assert years(admin, lease_id)[2026]["depreciation"] is None
    finally:
        clean(admin)


def test_a_renewal_carries_on_from_the_value_the_first_lease_ended_with_and_a_tax_return_figure_resets_it(admin):
    try:
        one = first(admin, start="2026-07-01", end="2027-06-30")
        two = associate_lease(admin, depreciation_value=None, fbt_base_value="50000", start="2027-07-01", end="2029-06-30")
        choose(admin)
        assert years(admin, one)[2026]["depreciation"] == D("10000.00")
        assert [years(admin, two)[y]["depreciation"] for y in (2027, 2028)] == [D("7500.00"), D("5625.00")]
        admin.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount) VALUES (%s, 2027, 6000)", (two,))
        rest = years(admin, two)
        assert (rest[2027]["depreciation"], rest[2027]["depreciation_source"], rest[2028]["depreciation"]) == (
            D("6000.00"), "mytax", D("6000.00"))                    # 30,000 - 6,000 = 24,000 x 25%
    finally:
        clean(admin)


def test_the_first_lease_tick_is_kept_on_an_associate_lease_only(app):
    client, url, car_id = app
    for associate, kept in (("on", True), ("", False)):
        form = good_form(first_lease="on", **({"associate_lease": associate} if associate else {}))
        form.pop("financier", None) if associate else None
        assert client.post(f"/cars/{car_id}/lease/new", data={**form, "financier": "Example Finance" if not associate else ""}, headers=ORIGIN).status_code == 303
        with connect(url) as conn:
            assert conn.execute("SELECT first_lease FROM garagebooks.lease ORDER BY id DESC LIMIT 1").fetchone()["first_lease"] is kept
            conn.execute("DELETE FROM garagebooks.lease")


# ---- the admin fee is one fee for the package, shared by the leases active on a pay -----------------------------

def test_the_providers_admin_fee_is_shared_by_the_leases_active_on_a_pay_not_charged_twice(admin):
    try:
        one = associate_lease(admin, package_name="Example package", admin_fee="2.00", start="2026-07-01", end="2026-12-31")
        admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE') ON CONFLICT DO NOTHING")
        two = associate_lease(admin, car_id=2, package_name="Example package", admin_fee="2.00", start="2026-10-01", end="2027-06-30")
        by = {}
        for row in admin.execute("SELECT lease_id, sum(admin_fees) AS fees FROM garagebooks.lease_income_year() GROUP BY lease_id"):
            by[row["lease_id"]] = row["fees"]
        # monthly pays: Jul-Sep alone (3 x 2.00) + Oct-Dec shared (3 x 1.00) = 9.00; Oct-Dec shared (3 x 1.00) + Jan-Jun alone (6 x 2.00) = 15.00
        assert (by[one], by[two]) == (D("9.00"), D("15.00"))
    finally:
        clean(admin)
        admin.execute("DELETE FROM garagebooks.car WHERE id = 2")


def test_an_associate_lease_keeps_no_car_cost_and_a_first_lease_no_opening_value(app):
    client, url, car_id = app
    form = good_form(associate_lease="on", car_cost="60,000", first_lease="on", depreciation_value="30,000", financier="")
    assert client.post(f"/cars/{car_id}/lease/new", data=form, headers=ORIGIN).status_code == 303
    with connect(url) as conn:
        row = conn.execute("SELECT car_cost, depreciation_value, first_lease FROM garagebooks.lease").fetchone()
    assert (row["car_cost"], row["depreciation_value"], row["first_lease"]) == (None, None, True)
    page = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", client.get(f"/cars/{car_id}/lease").data.decode()))
    assert "Depreciation starts from the FBT base value" in page and "Car's cost" not in page
