"""The yearly savings of a lease, per car and income year (1 July to 30 June): the one-off setup fee of a lease
(a cost, deductible by the associate and not through the salary packaging provider), the depreciation the
owner's tax return (MyTax) shows in place of the calculated one, the GST on the post-tax contribution (paid
from pre-tax salary), and the breakdown the charts draw (garagebooks.package_cost_year()). The post-tax
contribution itself is set by the car's value and comes in as the lease's post-tax payment. All figures are
invented, on the worked example of tests/test_associate_tax.py: a car valued at $40,000 leased from
1 July 2026 for $1,000 a month; you at 39% (37% and not exempt), the associate at 30% + 2% (stands for $90,000.50).
"""

from decimal import Decimal

import psycopg
import pytest

from tests.test_associate_tax import associate_lease, choose, years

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
