"""Import rows (notes, periods, skipping what isn't an invoice) and the expense's period.

Uses the invoice folder on the server as the source, as test_local does: the row code is shared by
every source, so one is enough. PDF text is canned.
"""

import io
import re

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN, category_id, form, rows
from tests.test_local import app_for, choose, client, root  # noqa: F401  (fixtures)

BROCHURE = "Our new range\nCome and see the showroom\n"
TAX = "TAX INVOICE\nExample Tyres Pty Ltd\nInvoice Date: 24/10/2026\n"
POLICY = ("Period of insurance: from 24/10/2026 to 24/10/2027\nPolicy change: change of address\n"
          "Example Insurer Limited\nTotal   $20.00\n")
GARAGE = TAX.replace("Tyres", "Garage")
ENGINE_FILTER = GARAGE + "Air filter replaced\nTotal   $80.00\n"
CABIN_FILTER = GARAGE + "Cabin air filter replaced\nTotal   $80.00\n"
TEXT = {b"%PDF-brochure": BROCHURE, b"%PDF-tax": TAX, b"%PDF-policy": POLICY,
        b"%PDF-engine": ENGINE_FILTER, b"%PDF-cabin": CABIN_FILTER}


@pytest.fixture()
def stocked(client, root, monkeypatch):  # noqa: F811
    car = root / "Cars" / "Test car"
    (car / "brochure.pdf").write_bytes(b"%PDF-brochure")
    (car / "tax.pdf").write_bytes(b"%PDF-tax")
    (car / "policy.pdf").write_bytes(b"%PDF-policy")
    (car / "engine.pdf").write_bytes(b"%PDF-engine")
    (car / "cabin.pdf").write_bytes(b"%PDF-cabin")
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: TEXT[pdf])
    choose(client)
    return client


def read(client, name, n=0):
    path = f"/Cars/Test car/{name}"
    return client.post("/local/import/1/read", headers=ORIGIN, data={
        "n": str(n), "id": path, "url": path, "name": name, "folder": ""}).data.decode()


def test_a_row_that_is_not_an_invoice_starts_skipped_and_unticked(stocked):
    row = read(stocked, "brochure.pdf")
    assert 'name="skip_0" checked' in row and 'name="include_0" checked' not in row
    assert "Doesn&#39;t look like an invoice" in row


def test_a_row_that_looks_like_an_invoice_but_misses_a_field_is_unticked_not_skipped(stocked):
    row = read(stocked, "tax.pdf")
    assert 'name="skip_0" checked' not in row and 'name="include_0" checked' not in row


def test_the_row_shows_notes_and_the_period_read_from_the_document(stocked, admin):
    row = read(stocked, "policy.pdf")
    assert 'name="notes_0"' in row and "Change of address; policy change" in row
    assert 'name="period_start_0" value="2026-10-24"' in row and 'name="period_end_0" value="2027-10-24"' in row


def test_the_period_is_shown_only_for_a_category_that_has_one(stocked, admin):
    row = read(stocked, "policy.pdf")
    assert f'<option value="{category_id(admin, "Insurance")}" data-period="1"' in row
    assert f'<option value="{category_id(admin, "Tyres")}" data-period="0"' in row


def ticked_items(row):
    """The names of the service items the row has ticked."""
    return re.findall(r'value="\d+" checked> <small>([^<]+)</small>', row)


def test_an_engine_only_service_item_becomes_the_matching_one_that_suits_an_electric_car(stocked, admin):
    """The invoice says "air filter": an electric car has no engine one, so the cabin air filter is ticked for the
    owner to change if it was another kind."""
    assert ticked_items(read(stocked, "engine.pdf")) == ["Cabin air filter"]


def test_a_service_item_that_suits_the_car_is_ticked_and_the_category_is_service(stocked, admin):
    row = read(stocked, "cabin.pdf")
    assert ticked_items(row) == ["Cabin air filter"]
    assert re.search(r'<option value="\d+"[^>]*data-service="1"[^>]*selected', row)


def confirm(client, admin, **over):
    path = "/Cars/Test car/policy.pdf"
    data = {"count": "1", "include_0": "on", "id_0": path, "url_0": path, "name_0": "policy.pdf",
            "date_0": "2026-10-24", "category_id_0": str(category_id(admin, "Insurance")), "amount_0": "20.00",
            "vendor_0": "Example Insurer Limited", "wheels_0": ["FL", "FR", "RL", "RR"], "notes_0": "Change of address",
            "period_start_0": "2026-10-24", "period_end_0": "2027-10-24"}
    data.update(over)
    return client.post("/local/import/1", data=data, headers=ORIGIN)


def test_confirming_saves_the_notes_and_the_period(stocked, admin):
    assert confirm(stocked, admin).status_code == 303
    row = rows(admin)[0]
    assert row["notes"] == "Change of address"
    assert str(row["period_start"]) == "2026-10-24" and str(row["period_end"]) == "2027-10-24"


def test_a_period_that_ends_before_it_starts_is_refused(stocked, admin):
    resp = confirm(stocked, admin, period_end_0="2026-01-01")
    assert resp.status_code == 400 and "can&#39;t be before" in resp.data.decode() and rows(admin) == []


def test_the_database_refuses_a_period_that_ends_before_it_starts(admin):
    import psycopg
    with pytest.raises(psycopg.errors.CheckViolation):
        admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, period_start, period_end)"
                      " VALUES (1, 1, now(), 1, '2026-02-01', '2026-01-01')")


def test_the_categories_that_have_a_period_by_default(admin):
    have = {r["name"] for r in admin.execute("SELECT name FROM garagebooks.category WHERE has_period")}
    assert have == {"Insurance", "Registration"}


def test_a_category_can_be_marked_as_having_a_period(client, admin):  # noqa: F811
    tyres = category_id(admin, "Tyres")
    assert 'name="has_period_' in client.get("/categories").data.decode()
    assert client.post("/categories/save", data={"category_id": str(tyres), f"has_period_{tyres}": "1"},
                       headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT has_period FROM garagebooks.category WHERE id = %s", (tyres,)).fetchone()["has_period"]
    client.post("/categories/save", data={"category_id": str(tyres)}, headers=ORIGIN)       # an unticked box sends nothing
    assert not admin.execute("SELECT has_period FROM garagebooks.category WHERE id = %s", (tyres,)).fetchone()["has_period"]


def test_the_add_and_edit_form_keep_the_period(client, admin):  # noqa: F811
    insurance = category_id(admin, "Insurance")
    page = client.get("/new").data.decode()
    assert 'name="period_start"' in page and f'<option value="{insurance}" data-period="1"' in page
    client.post("/new", data=form(admin, category_id=str(insurance), period_start="2026-11-01", period_end="2027-11-01"),
                headers=ORIGIN)
    expense = rows(admin)[0]
    edit = client.get(f"/{expense['id']}/edit").data.decode()
    assert 'name="period_start" value="2026-11-01"' in edit and 'name="period_end" value="2027-11-01"' in edit
    client.post(f"/{expense['id']}/edit", data=form(admin, category_id=str(insurance), period_start="2026-11-01",
                                                      period_end="2027-12-01"), headers=ORIGIN)
    assert str(rows(admin)[0]["period_end"]) == "2027-12-01"


def test_the_list_shows_the_period(client, admin):  # noqa: F811
    insurance = category_id(admin, "Insurance")
    client.post("/new", data=form(admin, category_id=str(insurance), period_start="2026-11-01", period_end="2027-11-01"),
                headers=ORIGIN)
    page = client.get("/").data.decode()
    assert "01 Nov 2026" in page and "01 Nov 2027" in page


def test_the_notes_and_period_stack_on_a_phone(stocked):
    """On a phone each import row is a tile whose cells are flex rows: the extras must be one block that stacks its
    fields full width, not several flex items squeezed side by side."""
    from pathlib import Path
    row = read(stocked, "policy.pdf")
    assert '<td data-label="Notes" class="extras">' in row and '<div class="row-extras">' in row and "</div></td>" in row
    css = (Path(__file__).parent.parent / "garagebooks" / "static" / "style.css").read_text()
    assert ".row-extras" in css and "td.extras" in css


def period_fields(row):
    """The opening tag of a row's period fields."""
    return re.search(r"<span class=\"period\" data-period-fields[^>]*>", row).group(0)


def test_a_row_hides_the_period_of_a_category_that_has_none(stocked, admin, monkeypatch):
    """A PDF can name a period whatever its category (a quote's "policy period", an "expiry date"). The value is
    kept in the hidden fields, so it appears if the category is changed to one that has a period."""
    monkeypatch.setitem(TEXT, b"%PDF-tax", TAX + "Policy period: 24/10/2026 to 24/10/2027\nTotal   $20.00\n")
    row = read(stocked, "tax.pdf")
    assert "hidden" in period_fields(row)
    assert 'name="period_start_0" value="2026-10-24"' in row


def test_a_row_shows_the_period_of_a_category_that_has_one(stocked, admin):
    admin.execute("UPDATE garagebooks.category SET has_period = true WHERE name = 'Tyres'")
    try:
        resp = confirm(stocked, admin, category_id_0=str(category_id(admin, "Tyres")), amount_0="")
        assert resp.status_code == 400 and "hidden" not in period_fields(resp.data.decode())
    finally:
        admin.execute("UPDATE garagebooks.category SET has_period = false WHERE name = 'Tyres'")


@pytest.mark.parametrize("end", ["2027-10-24", "2026-01-01"])     # the second ends before it starts
def test_an_import_ignores_the_hidden_period_of_a_category_that_has_none(stocked, admin, end):
    assert confirm(stocked, admin, category_id_0=str(category_id(admin, "Tyres")), period_end_0=end).status_code == 303
    row = rows(admin)[0]
    assert row["period_start"] is None and row["period_end"] is None


@pytest.mark.parametrize("category, expected", [("Insurance", "2026-10-24"), ("Tyres", None)])
def test_the_add_form_is_only_prefilled_with_a_period_the_category_has(client, monkeypatch, category, expected):  # noqa: F811
    guess = invoices.propose
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: POLICY)
    monkeypatch.setattr(invoices, "propose", lambda *a, **k: {**guess(*a, **k), "category": category})
    data = client.post("/api/prefill", headers=ORIGIN,
                       data={"invoice_file": (io.BytesIO(b"%PDF-policy"), "policy.pdf")}).get_json()
    assert data["period_start"] == expected
    assert (data["period_end"] is None) == (expected is None)
