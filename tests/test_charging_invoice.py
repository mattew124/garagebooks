"""A Tesla charging invoice says where the charge was (the "Charging Location" block: the site, its street and its
suburb) and what it cost with GST (the "Total Amount"; the table above it is before GST). The import and the Tesla
sync both read it, and a charge synced before they did is put right once from its invoice.
The layout is Tesla's; every value here is invented."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from garagebooks import db, invoices, sources, tesla
from tests.test_tesla import (  # noqa: F401 - fixtures
    NO_TESLAMATE, PDF, TM, FakeTesla, car, fleet, kept, session, teslamate_car_has_the_vin_tesla_reports, teslamate_charge)

INVOICE_TEXT = """\
                                                                  Tax Invoic e

Tesla Motors Australia Pty Ltd
Level 1, 1 Example St                Invoice Number                        2010P0000000001
2000 Exampletown NSW, AU             Invoice date                                 2026/11/21
ABN: 11 111 111 111                  Reference Number SC000000000000001-1-1700000000
www.tesla.com                        Customer Number                              1000000001

Sold To                                              Charging Location
Example Person                                       Exampleton, NSW
1 Sample Road                                        Example Highway 253
4000 Sampleville QLD, AU                             2450 Exampleton New South Wales, AU
person@example.com                                   S/N: SC000000000000001 - 1 / 130 kW DC

Vehicle Identification Number: 5YJ3E1EA7KF000000

                                           Unit Price                                   Total
Date of Event          Description                          Quantity   GST (%)
                                              (AUD)                                   (AUD)

2026/11/20             Energy fee                   0.64     35 kWh          10        22.27

                                                      Subtotal                          22.27
                                                      Total GST                          2.23
                                                      Total Amount (AUD)               24.50
"""
FULL_PLACE = "253 Example Highway, Exampleton New South Wales 2450"


# ---- reading the invoice ----------------------------------------------------------------------------------------

def test_the_invoice_gives_its_full_location_and_the_total_with_gst():
    got = invoices.charging_details(INVOICE_TEXT)
    assert got == {"location": FULL_PLACE, "total": Decimal("24.50")}


@pytest.mark.parametrize("text, want", [
    ("", {"location": None, "total": None}),
    ("Tax Invoice\nTotal Amount (AUD)  9.90\n", {"location": None, "total": Decimal("9.90")}),
    # a street with no number, and a block cut short, are used as printed, never guessed at
    ("Charging Location\nExampleton, NSW\nThe Big Car Park\n2450 Exampleton New South Wales, AU\n",
     {"location": "The Big Car Park, Exampleton New South Wales 2450", "total": None}),
    ("Charging Location\nExampleton, NSW\n", {"location": None, "total": None}),
], ids=["nothing", "no location block", "street without a number", "block cut short"])
def test_what_an_invoice_lacks_is_none(text, want):
    assert invoices.charging_details(text) == want


# ---- the import ---------------------------------------------------------------------------------------------------

def test_the_import_offers_the_invoices_location_before_the_file_names(monkeypatch):
    from tests import test_import as base
    from garagebooks.routes import importing
    assert importing.charging_location("240110 Charging - Exampleton, QLD.pdf", INVOICE_TEXT) == FULL_PLACE
    assert importing.charging_location("240110 Charging - Exampleton, QLD.pdf", "no block here") == "Exampleton, QLD"
    assert importing.charging_location("scan.pdf", "") == "" and base  # nothing known: left for the person to type


# ---- the sync ------------------------------------------------------------------------------------------------------

def invoice_read(monkeypatch, text=INVOICE_TEXT):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: text if pdf == PDF else "")


def test_a_synced_charge_is_the_invoices_total_with_gst_at_the_invoices_place(admin, car, monkeypatch):
    invoice_read(monkeypatch)
    asked = []
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True,
                        locate=lambda t: asked.append(t) or (Decimal("-26.5"), Decimal("152.9")))
    e = admin.execute("SELECT amount, place, latitude FROM garagebooks.expense").fetchone()
    assert e == {"amount": Decimal("24.50"), "place": FULL_PLACE, "latitude": Decimal("-26.500000")}
    assert asked == [FULL_PLACE]
    assert admin.execute("SELECT amount, checked_at IS NOT NULL AS read FROM garagebooks.tesla_charge").fetchone() == {
        "amount": Decimal("24.50"), "read": True}


def test_an_unreadable_invoice_leaves_teslas_figure_and_the_site(admin, car, monkeypatch):
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True)
    assert admin.execute("SELECT amount, place FROM garagebooks.expense").fetchone() == {
        "amount": Decimal("22.27"), "place": "Example Supercharger"}


def test_a_total_below_teslas_fees_is_not_believed(admin, car, monkeypatch):
    """GST adds to the fees; a smaller figure is a misread (a sub-total, say), so the fees stand."""
    invoice_read(monkeypatch, "Total Amount (AUD)  5.00\n")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True)
    assert admin.execute("SELECT amount FROM garagebooks.expense").fetchone()["amount"] == Decimal("22.27")


# ---- a charge synced before: put right once, from its invoice ---------------------------------------------------

def synced_before(admin, monkeypatch):
    """A charge as an earlier version brought it in: the fees' figure (before GST), the site as the place."""
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True)
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")


def resync(admin, teslamate=NO_TESLAMATE, locate=None):
    return tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), teslamate, True,
                               locate=locate)


def test_an_earlier_charge_gets_the_total_with_gst_and_the_full_place(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    invoice_read(monkeypatch)
    assert "1 put right" in resync(admin)
    e = admin.execute("SELECT amount, place, latitude FROM garagebooks.expense").fetchone()
    assert e == {"amount": Decimal("24.50"), "place": FULL_PLACE, "latitude": None}     # the places job finds the point again
    assert admin.execute("SELECT amount FROM garagebooks.tesla_charge").fetchone()["amount"] == Decimal("24.50")
    assert "0 put right" in resync(admin)                                              # read once, not every run


def test_a_place_the_person_typed_stays(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    admin.execute("UPDATE garagebooks.expense SET place = 'My shorthand', latitude = 1, longitude = 2")
    invoice_read(monkeypatch)
    resync(admin)
    e = admin.execute("SELECT place, latitude, amount FROM garagebooks.expense").fetchone()
    assert (e["place"], e["latitude"], e["amount"]) == ("My shorthand", Decimal("1.000000"), Decimal("24.50"))


def test_an_amount_the_person_changed_stays(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    admin.execute("UPDATE garagebooks.expense SET amount = 23")
    invoice_read(monkeypatch)
    resync(admin)
    assert admin.execute("SELECT amount FROM garagebooks.expense").fetchone()["amount"] == Decimal("23.00")
    assert admin.execute("SELECT amount FROM garagebooks.tesla_charge").fetchone()["amount"] == Decimal("24.50")


@pytest.mark.teslamate
def test_teslamates_cost_and_the_expenses_note_are_corrected_together(admin, car, monkeypatch):
    tm_id = teslamate_charge(admin)
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), TM, True)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("22.27")
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")
    invoice_read(monkeypatch)
    assert "1 put right" in resync(admin, TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("24.50")
    e = admin.execute("SELECT amount, notes FROM garagebooks.expense").fetchone()
    assert e["amount"] == 0 and "Invoiced $24.50 AUD" in e["notes"] and "22.27" not in e["notes"]
    assert f"charge {tm_id}" in e["notes"]


@pytest.mark.teslamate
def test_a_teslamate_cost_the_person_set_is_left_alone(admin, car, monkeypatch):
    tm_id = teslamate_charge(admin)
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), TM, True)
    admin.execute("UPDATE charging_processes SET cost = 24.40 WHERE id = %s", (tm_id,))     # their own figure
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")
    invoice_read(monkeypatch)
    resync(admin, TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("24.40")
    assert "Invoiced $24.50 AUD" in admin.execute("SELECT notes FROM garagebooks.expense").fetchone()["notes"]


def test_the_correction_reads_a_few_invoices_a_run(admin, car, monkeypatch):
    invoice_read(monkeypatch, "")
    rows = [session(sid=1000 + n, start=f"2026-11-{10 + n}T10:00:00+10:00", total=10 + n, invoice=f"inv-{n}") for n in range(4)]
    tesla.sync_charging(admin, fleet(FakeTesla(rows)), "NA", "access", kept(admin), NO_TESLAMATE, True)
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")
    monkeypatch.setattr(tesla, "CHECKS_PER_RUN", 3)
    invoice_read(monkeypatch)
    assert "3 put right" in tesla.sync_charging(admin, fleet(FakeTesla(rows)), "NA", "access", kept(admin), NO_TESLAMATE, True)
    assert "1 put right" in tesla.sync_charging(admin, fleet(FakeTesla(rows)), "NA", "access", kept(admin), NO_TESLAMATE, True)


# ---- the Grafana link ---------------------------------------------------------------------------------------------

def test_the_link_spans_the_charge_itself():
    start = datetime(2026, 11, 20, 1, 30, tzinfo=UTC)
    got = db.grafana_charge_url("https://example.com/grafana/", 42, 7, start, start + timedelta(minutes=40))
    lo, hi = int((start - timedelta(minutes=10)).timestamp() * 1000), int((start + timedelta(minutes=50)).timestamp() * 1000)
    assert f"&from={lo}&to={hi}&" in got and got.endswith("&var-charging_process_id=42")


@pytest.mark.teslamate
def test_the_charges_own_times_come_from_teslamate(admin, car):
    tm_id = teslamate_charge(admin, start="2026-11-20 01:33:00")
    admin.execute("UPDATE charging_processes SET end_date = '2026-11-20 02:10:00' WHERE id = %s", (tm_id,))
    got = sources.charge_times(admin, TM, [tm_id, 999999])
    assert got == {tm_id: (datetime(2026, 11, 20, 1, 33, tzinfo=UTC), datetime(2026, 11, 20, 2, 10, tzinfo=UTC))}


def test_without_teslamate_there_are_no_charge_times(admin):
    assert sources.charge_times(admin, NO_TESLAMATE, [1]) == {}
