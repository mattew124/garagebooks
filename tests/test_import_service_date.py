"""An invoice that says when the work was done: the import row offers that as the service date, and saving keeps it
apart from the invoice's date. Uses the invoice folder on the server as the source, as test_import_rows does."""

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN, category_id, rows
from tests.test_local import app_for, choose, client, root  # noqa: F401  (fixtures)

INVOICE = "TAX INVOICE\nExample Garage Pty Ltd\nInvoice Date: 24/10/2026\nCabin air filter replaced\nTotal   $80.00\n"
TEXT = {b"%PDF-plain": INVOICE, b"%PDF-later": INVOICE + "Date of service: 05/11/2026\n"}


@pytest.fixture()
def stocked(client, root, monkeypatch):  # noqa: F811
    car = root / "Cars" / "Test car"
    (car / "plain.pdf").write_bytes(b"%PDF-plain")
    (car / "later.pdf").write_bytes(b"%PDF-later")
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: TEXT[pdf])
    choose(client)
    return client


def read(client, name):
    path = f"/Cars/Test car/{name}"
    return client.post("/local/import/1/read", headers=ORIGIN, data={
        "n": "0", "id": path, "url": path, "name": name, "folder": ""}).data.decode()


def test_the_row_offers_the_service_date_the_invoice_says(stocked, admin):
    assert 'name="service_date_0" value="2026-11-05"' in read(stocked, "later.pdf")      # the invoice is dated 24/10/2026
    assert 'name="service_date_0" value=""' in read(stocked, "plain.pdf")


def test_saving_the_row_keeps_the_service_date_apart_from_the_invoice_date(stocked, admin):
    path = "/Cars/Test car/later.pdf"
    resp = stocked.post("/local/import/1", headers=ORIGIN, data={
        "count": "1", "include_0": "on", "id_0": path, "url_0": path, "name_0": "later.pdf", "date_0": "2026-10-24",
        "service_date_0": "2026-11-05", "category_id_0": str(category_id(admin, "Service")), "amount_0": "80.00",
        "vendor_0": "Example Garage Pty Ltd"})
    assert resp.status_code == 303
    row = rows(admin)[0]
    assert str(row["service_at"].date()) == "2026-11-05" and str(row["occurred_at"].date()) == "2026-10-24"
