"""A lease's yearly figures use the salary the provider really took (garagebooks.provider_deduction, kept by the
claims sync) for the pays it covers, and the lease form for the rest; lease_income_year(false) is the lease form
alone, for the comparison. All values are invented."""

from decimal import Decimal

from tests.test_associate_tax import associate_lease, choose
from tests.test_claims import ORIGIN, client, fake, make_client  # noqa: F401 - fixtures used by name
from tests.test_provider_check import pay

D = Decimal


def clean(admin):
    admin.execute("DELETE FROM garagebooks.lease")
    admin.execute("DELETE FROM garagebooks.provider_deduction")
    admin.execute("TRUNCATE garagebooks.tax_choice")


def lease(admin, **over):
    return associate_lease(admin, **{"pay_frequency": "fortnightly", "pretax_payment": "100", "posttax_payment": "120",
                                     "admin_fee": "2.60", **over})


def took(admin, day, code, amount, tax="pre", car_id=1):
    admin.execute("INSERT INTO garagebooks.provider_deduction (car_id, day, code, tax, amount) VALUES (%s, %s, %s, %s, %s)",
                  (car_id, day, code, tax, amount))


def two_pays(admin, days=("2026-07-02", "2026-07-16")):
    for day in days:
        took(admin, day, "LEASE", 90)
        took(admin, day, "LEASE", 130, "post")
        took(admin, day, "CONTRIBGST", "11.82")
        took(admin, day, "ADMIN FEE", 2, car_id=None)


def year(admin, use_actual=True, income_year=2026):
    return admin.execute("SELECT * FROM garagebooks.lease_income_year(%s) WHERE income_year = %s",
                         (use_actual, income_year)).fetchone()


def figures(row):
    return (row["payments"], row["contribution"], row["contribution_gst"], row["admin_fees"], row["actual_pays"])


def test_the_pays_the_provider_took_replace_the_lease_forms_and_the_rest_are_projected(admin):
    try:
        lease(admin)
        choose(admin)
        two_pays(admin)
        # 27 fortnightly pays in 2026-27: the first two are the provider's, 25 are still the lease form's
        assert figures(year(admin)) == (D("180.00") + D("260.00") + 25 * D("220.00"), D("260.00") + 25 * D("120.00"),
                                        D("23.64") + D("272.73"), D("4.00") + 25 * D("2.60"), 2)
        form = year(admin, use_actual=False)
        assert figures(form) == (27 * D("220.00"), 27 * D("120.00"), D("294.55"), D("70.20"), 0)
        assert year(admin)["household_cost"] != form["household_cost"]
    finally:
        clean(admin)


def test_a_history_that_starts_late_leaves_the_earlier_pays_to_the_lease_form(admin):
    try:
        lease(admin)
        two_pays(admin, ("2027-06-02", "2027-06-16"))
        row = year(admin)
        assert row["actual_pays"] == 2 and row["contribution"] == D("260.00") + 25 * D("120.00")
    finally:
        clean(admin)


def test_without_deductions_or_for_another_car_the_lease_form_stands(admin):
    try:
        lease(admin, admin_fee="0")
        admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE') ON CONFLICT DO NOTHING")
        took(admin, "2026-07-02", "LEASE", 999, car_id=2)
        took(admin, "2026-07-02", "ADMIN FEE", 2, car_id=None)    # this lease has no fee: the package's isn't its
        assert figures(year(admin)) == figures(year(admin, use_actual=False))
    finally:
        clean(admin)
        admin.execute("DELETE FROM garagebooks.car WHERE id = 2")


def test_the_breakdown_uses_the_real_figures_and_still_adds_up(admin):
    try:
        lease(admin)
        choose(admin)
        two_pays(admin)
        row = admin.execute("SELECT * FROM garagebooks.package_cost_year() WHERE income_year = 2026").fetchone()
        assert row["contribution"] == D("3260.00")
        costs = sum(row[c] for c in ("pretax_payments", "contribution", "provider_fee", "contribution_gst",
                                     "setup_fee", "associate_cost"))
        assert costs - row["payments_received"] - row["tax_saved"] == row["household_cost"]
    finally:
        clean(admin)


def sync(client):
    assert client.post("/claims/sync", headers=ORIGIN).status_code == 303


def stored(admin):
    return admin.execute("SELECT car_id, code, tax, amount FROM garagebooks.provider_deduction ORDER BY day, code, tax").fetchall()


def test_the_claims_sync_keeps_the_lease_deductions_and_replaces_them_next_time(admin, client, fake):
    try:
        lease(admin)
        fake.config["deductions"] = pay("2026-12-02")
        sync(client)
        kept = {(r["code"], r["tax"], r["car_id"], r["amount"]) for r in stored(admin)}
        assert kept == {("LEASE", "pre", 1, D("1000.00")), ("LEASE", "post", 1, D("120.00")),
                        ("CONTRIBGST", "pre", 1, D("10.91")), ("ADMIN FEE", "pre", None, D("2.60"))}   # no running budgets
        sync(client)
        assert len(stored(admin)) == 4
    finally:
        clean(admin)


def test_a_connector_without_deductions_still_syncs_and_keeps_what_was_there(admin, client, fake):
    try:
        lease(admin)
        two_pays(admin)
        fake.config["override"]["deductions"] = (404, {"ok": False, "error": "no such call"})
        sync(client)
        assert len(stored(admin)) == 8
        assert admin.execute("SELECT outcome FROM garagebooks.provider_sync").fetchone()["outcome"] == "synced"
    finally:
        clean(admin)


def test_the_check_page_compares_the_lease_form_with_what_was_really_taken(admin, client, fake):
    try:
        lease(admin)
        choose(admin)
        fake.config["deductions"] = pay("2026-07-02", pre=90.0, post=130.0, gst=11.82, fee=2.0)
        page = client.get("/cars/1/provider-check").data.decode()
        compare = page.split('id="check-compare"')[1].split("</table>")[0]
        assert 'data-compare-year="2026"' in compare
        assert "$3,240.00" in compare and "$3,250.00" in compare      # contribution: lease form, then actual + projected
        assert len(stored(admin)) == 4                                  # looking also keeps what it read
    finally:
        clean(admin)
