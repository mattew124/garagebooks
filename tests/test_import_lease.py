"""The import offers a lease form (or agreement) PDF as a lease document, never as an expense, and never renames it.

Uses the invoice folder on the server as the source, as test_import_rows does. PDF text is canned: the lease
form is the invented fixture, the invoice is a plain tax invoice.
"""

import html
import re
from datetime import date
from pathlib import Path

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN, rows
from tests.test_local import app_for, choose, client, root  # noqa: F401  (fixtures)

FORM = (Path(__file__).parent / "fixtures" / "associate-lease-form.txt").read_text()
AGREEMENT = "Associate Lease Agreement\nThis agreement is made between Example Packaging Pty Ltd and the lessee.\n"
TAX = "TAX INVOICE\nExample Tyres Pty Ltd\nInvoice Date: 24/10/2026\nTotal   $55.00\n"
SHORT = "Associate Lease Form\nLease start date: 01/07/2026\nLease end date: 30/06/2028\n"      # no payment stated: no lease can be made
TEXT = {b"%PDF-form": FORM, b"%PDF-agreement": AGREEMENT, b"%PDF-tax": TAX, b"%PDF-short": SHORT}
FORM_PATH = "/Cars/Test car/lease form.pdf"


@pytest.fixture()
def stocked(client, root, monkeypatch):  # noqa: F811
    car = root / "Cars" / "Test car"
    (car / "lease form.pdf").write_bytes(b"%PDF-form")
    (car / "lease agreement.pdf").write_bytes(b"%PDF-agreement")
    (car / "tax.pdf").write_bytes(b"%PDF-tax")
    (car / "short form.pdf").write_bytes(b"%PDF-short")
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: TEXT[pdf])
    choose(client)
    return client


def text_of(resp):
    return re.sub(r"<[^>]+>", " ", resp.data.decode())


def read(client, name, n=0):
    path = f"/Cars/Test car/{name}"
    return client.post("/local/import/1/read", headers=ORIGIN, data={
        "n": str(n), "id": path, "url": path, "name": name, "folder": ""}).data.decode()


def add_lease(admin, start="2026-07-01"):
    admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency)"
                  f" VALUES (1, 'F', '{start}', '2028-06-30', 24, 'weekly')")


def lease_row(admin):
    return admin.execute("SELECT * FROM garagebooks.lease WHERE car_id = 1").fetchone()


def test_a_lease_form_matching_a_lease_is_offered_to_attach_and_not_as_an_expense(stocked, admin):
    add_lease(admin)
    row = read(stocked, "lease form.pdf")
    assert 'name="lease_0" checked' in row and "Lease form" in row and "for the lease from 1 Jul 2026" in row
    assert 'name="include_0" checked' not in row and 'name="skip_0" checked' not in row
    assert 'name="rename_0"' not in row          # nothing to rename: the file stays where and as it is


def test_a_lease_form_with_no_lease_offers_to_make_the_lease_from_it(stocked, admin):
    row = read(stocked, "lease form.pdf")
    assert 'name="lease_new_0" checked' in row and "makes the lease from 1 Jul 2026 to 30 Jun 2028" in row
    assert 'name="lease_0"' not in row and 'name="include_0" checked' not in row and 'name="rename_0"' not in row


@pytest.mark.parametrize(("file", "overlapping", "why"), [
    ("short form.pdf", False, "Enter the payment"),                       # the form states no payment: nothing to build a lease from
    ("lease form.pdf", True, "overlap the lease from 01 Jan 2026"),       # another lease already covers those dates
], ids=["form without a payment", "dates of another lease"])
def test_a_lease_form_that_cannot_make_a_lease_offers_to_add_one_by_hand(stocked, admin, file, overlapping, why):
    if overlapping:
        add_lease(admin, start="2026-01-01")
    row = read(stocked, file)
    assert 'name="lease_new_0"' not in row and "Add a lease from this" in row and "/cars/1/lease/new" in row and why in row
    assert 'name="include_0" checked' not in row


def lease_rows(admin):
    return admin.execute("SELECT * FROM garagebooks.lease WHERE car_id = 1 ORDER BY start_date").fetchall()


def make_from_form(client, fields, **over):
    data = {"count": "1", "lease_new_0": "on", "lease_fields_0": fields, "id_0": FORM_PATH, "url_0": FORM_PATH,
            "name_0": "lease form.pdf", "rename_0": "on"}
    return client.post("/local/import/1", headers=ORIGIN, data={**data, **over})


def test_confirming_makes_the_lease_from_its_form_and_keeps_the_form_with_it(stocked, admin, root):
    fields = re.search(r'name="lease_fields_0" value="([^"]*)"', read(stocked, "lease form.pdf")).group(1)
    resp = make_from_form(stocked, html.unescape(fields))
    assert resp.status_code == 303
    made = lease_rows(admin)
    assert len(made) == 1
    assert (made[0]["start_date"], made[0]["end_date"], made[0]["term_months"]) == (date(2026, 7, 1), date(2028, 6, 30), 24)
    assert (made[0]["pretax_payment"], made[0]["pay_frequency"], made[0]["associate_lease"]) == (500, "fortnightly", True)
    assert made[0]["form_path"] == FORM_PATH and (root / "Cars" / "Test car" / "lease form.pdf").exists()
    assert rows(admin) == []                                                   # a lease form is never an expense
    assert "lease form.pdf" not in [f["name"] for f in stocked.get("/local/import/1/scan").get_json()["files"]]
    assert "Made the lease from its form" in text_of(stocked.get(resp.headers["Location"]))


@pytest.mark.parametrize(("fields", "why"), [
    ("not json", "Couldn't read the lease form's figures"),
    ('["a list"]', "Couldn't read the lease form's figures"),
    ('{"start_date": "2026-07-01", "end_date": "2028-06-30"}', "Couldn't make a lease from this form"),
], ids=["not JSON", "not an object", "figures missing"])
def test_a_lease_form_whose_figures_cannot_be_used_makes_no_lease(stocked, admin, fields, why):
    resp = make_from_form(stocked, fields)
    assert resp.status_code == 400 and why in html.unescape(resp.data.decode())
    assert lease_rows(admin) == []


def two_forms(client, second_fields):
    fields = html.unescape(re.search(r'name="lease_fields_0" value="([^"]*)"', read(client, "lease form.pdf")).group(1))
    return client.post("/local/import/1", headers=ORIGIN, data={
        "count": "2", "lease_new_0": "on", "lease_fields_0": fields, "id_0": FORM_PATH, "url_0": FORM_PATH, "name_0": "a.pdf",
        "lease_new_1": "on", "lease_fields_1": second_fields(fields), "id_1": "/Cars/Test car/other form.pdf",
        "url_1": "/Cars/Test car/other form.pdf", "name_1": "b.pdf"})


def test_a_second_copy_of_a_lease_form_makes_the_lease_once(stocked, admin):
    assert two_forms(stocked, lambda fields: fields).status_code == 303
    made = lease_rows(admin)
    assert len(made) == 1 and made[0]["form_path"] == FORM_PATH             # from the first copy


def test_two_forms_with_overlapping_dates_make_no_lease_and_say_so(stocked, admin):
    resp = two_forms(stocked, lambda fields: fields.replace("2026-07-01", "2027-01-01"))
    assert resp.status_code == 400 and "overlaps these dates" in html.unescape(resp.data.decode())
    assert lease_rows(admin) == []                                            # nothing is made when a row is wrong


def test_the_import_page_has_tick_all_and_untick_all_for_import_and_skip(stocked):
    page = stocked.get("/local/import/1").data.decode()
    for column in ("include", "skip"):
        for to in ("1", "0"):
            assert f'data-bulk="{column}" data-to="{to}"' in page


def test_an_agreement_is_offered_as_the_lease_agreement(stocked, admin):
    add_lease(admin, start="2026-01-01")
    row = read(stocked, "lease agreement.pdf")
    assert "Lease agreement" in row and 'name="include_0" checked' not in row


def test_confirming_attaches_the_file_where_it_is_and_it_is_not_offered_again(stocked, admin, root):
    add_lease(admin)
    lease_id = lease_row(admin)["id"]
    resp = stocked.post("/local/import/1", headers=ORIGIN, data={
        "count": "1", "lease_0": "on", "lease_id_0": str(lease_id), "lease_doc_0": "form", "id_0": FORM_PATH, "url_0": FORM_PATH,
        "name_0": "lease form.pdf", "rename_0": "on"})        # even a stray rename is ignored for a lease document
    assert resp.status_code == 303
    assert lease_row(admin)["form_path"] == FORM_PATH
    assert (root / "Cars" / "Test car" / "lease form.pdf").exists()      # not renamed, not moved
    assert rows(admin) == []                                              # no expense made from it
    files = stocked.get("/local/import/1/scan").get_json()["files"]
    assert "lease form.pdf" not in [f["name"] for f in files]


def test_an_invoice_is_unchanged_and_renaming_is_off_by_default(stocked, admin):
    row = read(stocked, "tax.pdf")
    assert 'name="lease_0"' not in row and "Add a lease from this" not in row
    assert 'name="rename_0"' in row and 'name="rename_0" checked' not in row
