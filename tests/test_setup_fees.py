"""The setup fee: the owner's own deductible cost, one invoice that can cover several associate leases (one per car).
It is split between the leases it is linked to, counted in the income year of its date, saves tax at the owner's rate,
and is not the associate's deduction."""

from decimal import Decimal

from tests.test_associate_tax import associate_lease, choose, years

D = Decimal


def fee(conn, amount, day, leases, **over):
    row = conn.execute("INSERT INTO garagebooks.setup_fee (fee_date, amount) VALUES (%s, %s) RETURNING id", (day, amount)).fetchone()
    for lease_id in leases:
        conn.execute("INSERT INTO garagebooks.setup_fee_lease (setup_fee_id, lease_id) VALUES (%s, %s)", (row["id"], lease_id))
    return row["id"]


def clean(conn):
    conn.execute("DELETE FROM garagebooks.setup_fee")
    conn.execute("DELETE FROM garagebooks.lease")
    conn.execute("TRUNCATE garagebooks.tax_choice")
    conn.execute("DELETE FROM garagebooks.car WHERE id = 2")


def test_a_setup_fee_is_the_owners_cost_and_deduction_not_the_associates(admin):
    try:
        lease_id = associate_lease(admin)
        choose(admin)
        without = years(admin, lease_id)[2026]
        fee(admin, "500", "2026-07-20", [lease_id])
        got = years(admin, lease_id)[2026]
        assert got["setup_fee"] == D("500.00") and got["setup_fee_saving"] == D("195.00")      # 39% of 500
        assert got["business_income"] == without["business_income"]                           # the associate's is unchanged
        assert got["associate_cost"] == without["associate_cost"]
        assert got["household_cost"] == without["household_cost"] + D("305.00")               # 500 less the 195 saved
        assert years(admin, lease_id)[2027]["setup_fee"] == D("0.00")                          # one-off: its own year
    finally:
        clean(admin)


def test_one_invoice_is_shared_between_the_leases_it_is_linked_to(admin):
    try:
        one = associate_lease(admin)
        admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE') ON CONFLICT DO NOTHING")
        two = associate_lease(admin, car_id=2, start="2026-10-01", end="2028-09-30")
        choose(admin)
        fee(admin, "600", "2026-10-02", [one, two])
        assert (years(admin, one)[2026]["setup_fee"], years(admin, two)[2026]["setup_fee"]) == (D("300.00"), D("300.00"))
        assert years(admin, two)[2026]["setup_fee_saving"] == D("117.00")
    finally:
        clean(admin)


def test_a_fee_dated_outside_its_lease_counts_in_the_leases_nearest_year(admin):
    try:
        lease_id = associate_lease(admin, start="2026-07-01", end="2028-06-30")
        fee(admin, "100", "2026-06-20", [lease_id])          # invoiced a little before the lease began
        got = years(admin, lease_id)
        assert got[2026]["setup_fee"] == D("100.00") and got[2027]["setup_fee"] == D("0.00")
    finally:
        clean(admin)


def test_a_lease_that_is_not_an_associates_has_the_fee_as_a_plain_cost_less_the_tax_saved(admin):
    try:
        lease_id = associate_lease(admin, associate_lease=False, financier="Example Finance")
        choose(admin)
        without = years(admin, lease_id)[2026]
        fee(admin, "500", "2026-07-20", [lease_id])
        got = years(admin, lease_id)[2026]
        assert got["household_cost"] == without["household_cost"] + D("305.00")
    finally:
        clean(admin)


def test_the_breakdown_counts_the_fee_saving_as_tax_saved_and_still_adds_up(admin):
    try:
        lease_id = associate_lease(admin, posttax_payment="120", admin_fee="2.60")
        choose(admin)
        fee(admin, "500", "2026-07-20", [lease_id])
        row = admin.execute("SELECT * FROM garagebooks.package_cost_year() WHERE income_year = 2026").fetchone()
        costs = sum(row[c] for c in ("pretax_payments", "contribution", "provider_fee", "contribution_gst",
                                     "setup_fee", "associate_cost"))
        assert row["setup_fee"] == D("500.00")
        assert costs - row["payments_received"] - row["tax_saved"] == row["household_cost"]
    finally:
        clean(admin)


# ---- the page ----------------------------------------------------------------------------------------------------

from datetime import date  # noqa: E402

import pytest  # noqa: E402

from garagebooks import lease as lease_module  # noqa: E402
from tests.test_lease import ORIGIN, app, connect, good_form, pdf_upload  # noqa: E402, F401 - app is a fixture


def two_leases(url, car_id):
    """An associate lease on this car and another on a second car, as the add-lease form would save them."""
    with connect(url) as conn:
        conn.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE') ON CONFLICT DO NOTHING")
        return (associate_lease(conn, car_id=car_id, start="2026-10-05", end="2028-10-04"),
                associate_lease(conn, car_id=2, start="2026-10-05", end="2028-10-04"))


def post_fee(client, **over):
    form = {"fee_date": "2026-10-02", "amount": "600", "note": "", **over}
    return client.post("/setup-fees", data=form, headers=ORIGIN, content_type="multipart/form-data")


def test_the_leases_a_fee_most_likely_covers_are_the_ones_beginning_near_its_date_else_those_active():
    row = lambda i, start, end, associate=True: {"id": i, "associate_lease": associate, "start_date": start, "end_date": end}  # noqa: E731
    leases = [row(1, date(2024, 1, 1), date(2026, 1, 4)), row(2, date(2026, 1, 5), date(2028, 1, 4)),
              row(3, date(2026, 11, 20), date(2028, 11, 19)), row(4, date(2027, 6, 1), date(2029, 5, 31)),
              row(5, date(2026, 10, 1), date(2028, 9, 30), associate=False)]
    assert lease_module.setup_fee_leases(leases, date(2026, 10, 2)) == [3]       # 3 begins 49 days later; 5 is no associate lease
    assert lease_module.setup_fee_leases(leases, date(2025, 12, 31)) == [2]      # 2 began 5 days later
    assert lease_module.setup_fee_leases(leases, date(2027, 3, 1)) == [2, 3]     # none begins near: the ones active


def test_adding_a_fee_links_it_to_the_leases_ticked_and_changes_the_yearly_figures(app):
    client, url, car_id = app
    try:
        one, two = two_leases(url, car_id)
        assert post_fee(client, lease_id=[str(one), str(two)]).status_code == 303
        with connect(url) as conn:
            fee = conn.execute("SELECT * FROM garagebooks.setup_fee").fetchone()
            linked = [r["lease_id"] for r in conn.execute("SELECT lease_id FROM garagebooks.setup_fee_lease ORDER BY 1")]
            assert (fee["amount"], str(fee["fee_date"]), linked) == (D("600.00"), "2026-10-02", [one, two])
            shares = conn.execute("SELECT setup_fee FROM garagebooks.lease_income_year() WHERE income_year = 2026").fetchall()
            assert [r["setup_fee"] for r in shares] == [D("300.00"), D("300.00")]
        page = client.get("/setup-fees").data.decode()
        assert "$600.00" in page and "Second car" in page and 'data-setup-fee="' in page
    finally:
        with connect(url) as conn:
            clean(conn)


def test_changing_a_fee_moves_its_links_and_deleting_it_leaves_the_leases(app):
    client, url, car_id = app
    try:
        one, two = two_leases(url, car_id)
        post_fee(client, lease_id=[str(one), str(two)])
        with connect(url) as conn:
            fee_id = conn.execute("SELECT id FROM garagebooks.setup_fee").fetchone()["id"]
        edit = client.post(f"/setup-fees/{fee_id}", data={"fee_date": "2026-10-03", "amount": "450", "lease_id": [str(two)]},
                           headers=ORIGIN, content_type="multipart/form-data")
        assert edit.status_code == 303
        with connect(url) as conn:
            row = conn.execute("SELECT amount, fee_date FROM garagebooks.setup_fee").fetchone()
            assert (row["amount"], str(row["fee_date"])) == (D("450.00"), "2026-10-03")
            assert [r["lease_id"] for r in conn.execute("SELECT lease_id FROM garagebooks.setup_fee_lease")] == [two]
        assert client.post(f"/setup-fees/{fee_id}/delete", headers=ORIGIN).status_code == 303
        with connect(url) as conn:
            assert conn.execute("SELECT count(*) AS n FROM garagebooks.setup_fee").fetchone()["n"] == 0
            assert conn.execute("SELECT count(*) AS n FROM garagebooks.lease").fetchone()["n"] == 2
        assert client.post(f"/setup-fees/{fee_id}/delete", headers=ORIGIN).status_code == 404
    finally:
        with connect(url) as conn:
            clean(conn)


@pytest.mark.parametrize("over", [{"amount": "0"}, {"amount": "abc"}, {"fee_date": ""}, {"fee_date": "31/02/2026"}, {"lease_id": []}],
                         ids=["nothing", "not a number", "no date", "bad date", "no lease"])
def test_a_bad_fee_is_refused_and_nothing_is_saved(app, over):
    client, url, car_id = app
    try:
        one, _two = two_leases(url, car_id)
        bad = post_fee(client, **{"lease_id": [str(one)], **over})
        assert bad.status_code == 400
        assert "Some details need another look" in bad.data.decode()
        with connect(url) as conn:
            assert conn.execute("SELECT count(*) AS n FROM garagebooks.setup_fee").fetchone()["n"] == 0
    finally:
        with connect(url) as conn:
            clean(conn)


def test_a_lease_that_is_not_an_associates_cannot_be_linked(app):
    client, url, car_id = app
    try:
        with connect(url) as conn:
            plain = associate_lease(conn, car_id=car_id, associate_lease=False, financier="Example Finance")
        assert post_fee(client, lease_id=[str(plain)]).status_code == 400
    finally:
        with connect(url) as conn:
            clean(conn)


def test_an_invoice_is_not_kept_when_no_car_has_a_folder_but_the_fee_is(app):
    client, url, car_id = app
    try:
        one, _two = two_leases(url, car_id)
        resp = post_fee(client, lease_id=[str(one)], invoice_file=pdf_upload("fee.pdf", b"%PDF-1.4\n%%EOF\n"))
        assert resp.status_code == 303 and resp.headers["Location"].endswith("msg=setup_fee_saved_not_uploaded")
        with connect(url) as conn:
            fee = conn.execute("SELECT * FROM garagebooks.setup_fee").fetchone()
        assert fee["invoice_path"] is None and fee["invoice_url"] is None
    finally:
        with connect(url) as conn:
            clean(conn)
