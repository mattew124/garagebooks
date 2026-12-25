"""The import offers an invoice for an associate lease's setup fee as a setup fee, never as an expense, and guesses which
leases it covers from its date. Uses the invoice folder on the server as the source, as test_import_lease does. PDF
text is canned and invented."""

import re

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN, rows
from tests.test_local import app_for, choose, client, root  # noqa: F401  (fixtures)

FEE = "TAX INVOICE\nExample Lease Services Pty Ltd\nInvoice Date: 02/10/2026\nAssociate lease setup fee   $600.00\nTotal   $660.00\n"
TAX = "TAX INVOICE\nExample Tyres Pty Ltd\nInvoice Date: 24/10/2026\nTotal   $55.00\n"
NOFEE = "TAX INVOICE\nExample Lease Services Pty Ltd\nInvoice Date: 02/10/2026\nSet-up fee   $0.00\nTotal   $0.00\n"
TEXT = {b"%PDF-fee": FEE, b"%PDF-tax": TAX, b"%PDF-nofee": NOFEE}
FEE_PATH = "/Cars/Test car/setup fee.pdf"


@pytest.fixture()
def stocked(client, root, monkeypatch, admin):  # noqa: F811
    car = root / "Cars" / "Test car"
    (car / "setup fee.pdf").write_bytes(b"%PDF-fee")
    (car / "tax.pdf").write_bytes(b"%PDF-tax")
    (car / "no fee.pdf").write_bytes(b"%PDF-nofee")
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: TEXT[pdf])
    choose(client)
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE') ON CONFLICT DO NOTHING")
    for car_id, start, end in ((1, "2026-10-05", "2028-10-04"), (2, "2026-10-05", "2028-10-04"), (2, "2024-01-01", "2026-10-04")):
        admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency, associate_lease)"
                      " VALUES (%s, 'F', %s, %s, 24, 'fortnightly', true)", (car_id, start, end))
    yield client
    admin.execute("DELETE FROM garagebooks.setup_fee")
    admin.execute("DELETE FROM garagebooks.lease")
    admin.execute("DELETE FROM garagebooks.car WHERE id = 2")


def read(client, name, n=0):
    path = f"/Cars/Test car/{name}"
    return client.post("/local/import/1/read", headers=ORIGIN, data={
        "n": str(n), "id": path, "url": path, "name": name, "folder": ""}).data.decode()


def test_a_setup_fee_invoice_is_offered_as_a_setup_fee_with_its_leases_guessed_by_date(stocked, admin):
    row = read(stocked, "setup fee.pdf")
    assert 'name="setup_fee_0" checked' in row and "Setup fee" in row
    assert 'name="fee_date_0" value="2026-10-02"' in row and 'inputmode="decimal" value="600.00"' in row
    assert 'name="include_0" checked' not in row and 'name="rename_0"' not in row         # no expense, nothing renamed
    boxes = re.findall(r'<input type="checkbox" name="fee_lease_0" value="(\d+)"( checked)?', row)
    ids = [str(r["id"]) for r in admin.execute("SELECT id FROM garagebooks.lease ORDER BY id")]
    assert {i: bool(c) for i, c in boxes} == dict(zip(ids, (True, True, False), strict=True))      # the third began long before the invoice


def test_an_ordinary_invoice_or_a_nil_fee_is_not_offered_as_a_setup_fee(stocked):
    assert "setup_fee_0" not in read(stocked, "tax.pdf")
    assert "setup_fee_0" not in read(stocked, "no fee.pdf")


def confirm(client, admin, **over):
    ids = [str(r["id"]) for r in admin.execute("SELECT id FROM garagebooks.lease ORDER BY id")]
    data = {"count": "1", "setup_fee_0": "on", "fee_date_0": "2026-10-02", "fee_amount_0": "600.00", "id_0": FEE_PATH,
            "url_0": FEE_PATH, "name_0": "setup fee.pdf", "rename_0": "on", "fee_lease_0": ids[:2], **over}
    return client.post("/local/import/1", headers=ORIGIN, data=data)


def fees(admin):
    return admin.execute("SELECT * FROM garagebooks.setup_fee").fetchall()


def test_confirming_keeps_the_invoice_as_a_setup_fee_for_the_leases_ticked_and_changes_nothing_else(stocked, admin, root):
    resp = confirm(stocked, admin)
    assert resp.status_code == 303
    (made,) = fees(admin)
    assert (str(made["fee_date"]), made["amount"], made["invoice_path"]) == ("2026-10-02", 600, FEE_PATH)
    linked = [r["lease_id"] for r in admin.execute("SELECT lease_id FROM garagebooks.setup_fee_lease ORDER BY 1")]
    assert len(linked) == 2
    assert rows(admin) == [] and (root / "Cars" / "Test car" / "setup fee.pdf").exists()     # no expense; the file stays
    assert "setup_fee.pdf" not in [f["name"] for f in stocked.get("/local/import/1/scan").get_json()["files"]]


def test_the_leases_can_be_changed_before_confirming(stocked, admin):
    leases = [r["id"] for r in admin.execute("SELECT id FROM garagebooks.lease ORDER BY id")]
    assert confirm(stocked, admin, fee_lease_0=[str(leases[0])]).status_code == 303
    assert [r["lease_id"] for r in admin.execute("SELECT lease_id FROM garagebooks.setup_fee_lease")] == [leases[0]]


@pytest.mark.parametrize("over", [{"fee_lease_0": []}, {"fee_amount_0": "0"}, {"fee_date_0": "nope"}],
                         ids=["no lease", "no amount", "bad date"])
def test_a_setup_fee_row_that_is_wrong_saves_nothing_and_says_so(stocked, admin, over):
    resp = confirm(stocked, admin, **over)
    assert resp.status_code == 400 and fees(admin) == []
