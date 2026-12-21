"""Checking a lease's figures against the salary the provider really took (POST /v1/deductions): per pay, the
post-tax contribution, the GST on it, the pre-tax lease payment and the admin fee, beside what the lease form says.
Read only: nothing is stored. The connector is tests/fake_connector.py; all values are invented."""

from datetime import date
from decimal import Decimal

import pytest

from garagebooks import claims
from tests.test_claims import client, fake, make_client  # noqa: F401 - fixtures used by name

D = Decimal


def deduction(day, code, amount, tax="pre-tax", car_id=1, **extra):
    return {"provider_id": f"{day}-{code}-{tax}-{car_id}", "date": day, "amount": amount, "gst": None, "status": "processed",
            "description": code.title(), "benefit_code": code, "tax_type": tax, "car_id": car_id, **extra}


def pay(day, pre=1000.0, post=120.0, gst=10.91, fee=2.6, car_id=1):
    return [deduction(day, "LEASE", pre), deduction(day, "LEASE", post, "post-tax"), deduction(day, "CONTRIBGST", gst),
            deduction(day, "ADMIN FEE", fee, car_id=None)] + ([deduction(day, "LEASEFUEL", 50.0)] if car_id else [])


def lease(admin, **over):
    cols = {"car_id": 1, "financier": "Example Finance", "start_date": "2026-07-01", "end_date": "2028-06-30",
            "term_months": 24, "pay_frequency": "fortnightly", "pretax_payment": "1000", "posttax_payment": "120",
            "admin_fee": "2.60", **over}
    admin.execute(f"INSERT INTO garagebooks.lease ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", list(cols.values()))


def page_of(client, fake, rows, **config):
    fake.config["deductions"] = rows
    fake.config.update(config)
    resp = client.get("/cars/1/provider-check")
    assert resp.status_code == 200, resp.data
    return resp.data.decode()


def check_row(page, key):
    import re
    found = re.search(rf'<tr[^>]*data-check="{key}"[^>]*>.*?</tr>', page, re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", found.group(0))) if found else ""


def test_without_a_connector_there_is_no_check(pg, monkeypatch, tmp_path):
    assert make_client(pg, monkeypatch, tmp_path, None).get("/cars/1/provider-check").status_code == 404


def test_the_latest_pay_is_set_against_the_lease_form(admin, client, fake):
    lease(admin)
    page = page_of(client, fake, pay("2026-11-18") + pay("2026-12-02"))
    assert 'data-pay-date="2026-12-02"' in page
    for key, provider, form in (("posttax", "$120.00", "$120.00"), ("gst", "$10.91", "$10.91"),
                                ("pretax", "$1,000.00", "$1,000.00"), ("fee", "$2.60", "$2.60")):
        row = check_row(page, key)
        assert provider in row and form in row and 'data-differs="no"' in page.split(f'data-check="{key}"')[1][:80], key


def test_a_figure_that_differs_from_the_lease_form_is_flagged_with_the_difference(admin, client, fake):
    lease(admin, posttax_payment="100", admin_fee="2.00")
    page = page_of(client, fake, pay("2026-12-02"))
    assert "$20.00" in check_row(page, "posttax") and 'data-differs="yes"' in page.split('data-check="posttax"')[1][:80]
    assert "$0.60" in check_row(page, "fee")
    assert 'data-differs="no"' in page.split('data-check="pretax"')[1][:80]


def test_the_years_show_what_the_provider_took_in_total_and_leave_out_other_cars_and_benefits(admin, client, fake):
    lease(admin)
    page = page_of(client, fake, pay("2026-11-18") + pay("2026-12-02") + pay("2027-07-14", post=121.0)
                   + [deduction("2026-12-02", "LEASE", 999.0, car_id=2)])
    year = page.split('data-income-year="2026"')[1].split("</tr>")[0]
    assert "$240.00" in year and "$21.82" in year and "$2,000.00" in year and "$5.20" in year
    assert "$121.00" in page.split('data-income-year="2027"')[1].split("</tr>")[0]


def test_a_car_without_a_lease_says_so(admin, client, fake):
    page = page_of(client, fake, pay("2026-12-02"))
    assert "no lease" in page.lower() and 'data-check="posttax"' not in page


@pytest.mark.parametrize("override, words", [
    ((409, {"ok": False, "error": "Not signed in to the provider.", "needs": "signin"}), "sign in"),
    ((500, {"ok": False, "error": "The provider is down."}), "The provider is down."),
    ((404, {"ok": False, "error": "no such call"}), "salary deductions yet"),
], ids=["signed out", "error", "old connector"])
def test_a_connector_that_cannot_answer_is_explained(admin, client, fake, override, words):
    lease(admin)
    resp = client.get("/cars/1/provider-check") if fake.config["override"].update(deductions=override) is None else None
    assert resp.status_code == 200 and words.lower() in resp.data.decode().lower()


@pytest.mark.parametrize("item, kept", [
    (deduction("2026-12-02", "LEASE", 120.0, "post-tax"), True),
    (deduction("2026-12-02", "LEASE", 120.0, "Post-Tax"), True),
    (deduction("2026-12-02", "LEASE", 120.0, None), True),
    (deduction("not a date", "LEASE", 120.0), False),
    (deduction("2026-12-02", "LEASE", "x"), False),
    ("junk", False),
], ids=["post-tax", "any case", "no tax type", "bad date", "bad amount", "not a row"])
def test_a_deduction_row_is_read_or_dropped(item, kept):
    row = claims.clean_deduction(item, {1})
    assert (row is not None) is kept
    if kept:
        assert row["day"] == date(2026, 12, 2) and row["amount"] == D("120.00") and row["car_id"] == 1


def test_the_provider_pay_adds_a_pay_dates_deductions_by_kind():
    rows = [claims.clean_deduction(d, {1}) for d in pay("2026-12-02") + pay("2026-11-18", post=99.0)]
    figures = claims.provider_pay(rows, 1, date(2026, 12, 2))
    assert figures == {"posttax": D("120.00"), "gst": D("10.91"), "pretax": D("1000.00"), "fee": D("2.60")}
