"""A Tesla charging invoice says where the charge was (the "Charging Location" block: the site, its street and its
suburb) and what it cost with GST (the "Total Amount"; the table above it is before GST). The import and the Tesla
sync both read it, and a charge synced before they did is put right once from its invoice.
The layout is Tesla's; every value here is invented."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from garagebooks import db, invoices, sources, tesla
from tests.test_app import ORIGIN
from tests.test_tesla import (  # noqa: F401 - fixtures
    NO_TESLAMATE, PDF, TM, FakeTesla, car, fleet, kept, session, teslamate_car_has_the_vin_tesla_reports, teslamate_charge, web, connect_tesla)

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


def test_a_charges_amount_is_teslas_totaldue_which_includes_gst_not_netdue(admin, car):
    """Checked against Tesla's real records: totalDue (= totalBase) is what the invoice's Total Amount says, with GST, and
    netDue is that divided by 1.1."""
    assert tesla.charge_of(session(total=24.50, net=22.27))["amount"] == Decimal("24.50")
    assert tesla.charge_of({**session(total=24.50, net=22.27), "fees": [{"totalDue": None, "netDue": 3}]})["amount"] == Decimal("3.00")


def test_a_synced_charge_is_the_invoices_total_with_gst_at_the_invoices_place(admin, car, monkeypatch):
    invoice_read(monkeypatch)
    asked = []
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=24.50, net=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True,
                        locate=lambda t: asked.append(t) or (Decimal("-26.5"), Decimal("152.9")))
    e = admin.execute("SELECT amount, place, latitude FROM garagebooks.expense").fetchone()
    assert e == {"amount": Decimal("24.50"), "place": FULL_PLACE, "latitude": Decimal("-26.500000")}
    assert asked == [FULL_PLACE]
    assert admin.execute("SELECT amount, checked_at IS NOT NULL AS read FROM garagebooks.tesla_charge").fetchone() == {
        "amount": Decimal("24.50"), "read": True}


def test_an_unreadable_invoice_leaves_the_amount_and_the_site(admin, car, monkeypatch):
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=24.50, net=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True)
    assert admin.execute("SELECT amount, place FROM garagebooks.expense").fetchone() == {
        "amount": Decimal("24.50"), "place": "Example Supercharger"}


# ---- a charge synced before: checked once, when asked, never by the sync ---------------------------------------------

def synced_before(admin, monkeypatch, teslamate=NO_TESLAMATE):
    """A charge as an earlier version brought it in: the fees' figure (before GST), the site as the place, never read."""
    invoice_read(monkeypatch, "")
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), teslamate, True)
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")


def check(admin, teslamate=NO_TESLAMATE, limit=tesla.CHECK_LIMIT, locate=None, sessions=None):
    return tesla.check_charges(admin, fleet(FakeTesla(sessions or [session(total=22.27)])), "NA", "access", teslamate, True, locate, limit)


def test_the_sync_never_touches_a_charge_it_brought_in_before(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    invoice_read(monkeypatch)
    tesla.sync_charging(admin, fleet(FakeTesla([session(total=22.27)])), "NA", "access", kept(admin), NO_TESLAMATE, True)
    assert admin.execute("SELECT amount, place FROM garagebooks.expense").fetchone() == {
        "amount": Decimal("22.27"), "place": "Example Supercharger"}
    assert tesla.unchecked_charges(admin) == 1


def test_the_check_gives_the_total_with_gst_the_full_place_and_remembers_the_old_figure(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    invoice_read(monkeypatch)
    assert check(admin) == (1, 0)
    e = admin.execute("SELECT amount, place, latitude FROM garagebooks.expense").fetchone()
    assert e == {"amount": Decimal("24.50"), "place": FULL_PLACE, "latitude": None}     # the places job finds the point again
    charge = admin.execute("SELECT amount, corrected_from, corrected_at IS NOT NULL AS at FROM garagebooks.tesla_charge").fetchone()
    assert charge == {"amount": Decimal("24.50"), "corrected_from": Decimal("22.27"), "at": True}
    assert tesla.unchecked_charges(admin) == 0 and check(admin) == (0, 0)             # read once


def test_an_invoice_that_already_agrees_is_not_marked_corrected(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    invoice_read(monkeypatch, "Total Amount (AUD)  22.27\n")
    assert check(admin) == (0, 1)
    assert admin.execute("SELECT corrected_from, corrected_at FROM garagebooks.tesla_charge").fetchone() == {
        "corrected_from": None, "corrected_at": None}


def test_a_place_the_person_typed_stays(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    admin.execute("UPDATE garagebooks.expense SET place = 'My shorthand', latitude = 1, longitude = 2")
    invoice_read(monkeypatch)
    check(admin)
    e = admin.execute("SELECT place, latitude, amount FROM garagebooks.expense").fetchone()
    assert (e["place"], e["latitude"], e["amount"]) == ("My shorthand", Decimal("1.000000"), Decimal("24.50"))


def test_an_amount_the_person_changed_stays(admin, car, monkeypatch):
    synced_before(admin, monkeypatch)
    admin.execute("UPDATE garagebooks.expense SET amount = 23")
    invoice_read(monkeypatch)
    check(admin)
    assert admin.execute("SELECT amount FROM garagebooks.expense").fetchone()["amount"] == Decimal("23.00")
    assert admin.execute("SELECT amount FROM garagebooks.tesla_charge").fetchone()["amount"] == Decimal("24.50")


@pytest.mark.teslamate
def test_teslamates_cost_and_the_expenses_note_are_corrected_together(admin, car, monkeypatch):
    tm_id = teslamate_charge(admin)
    synced_before(admin, monkeypatch, TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("22.27")
    invoice_read(monkeypatch)
    assert check(admin, TM) == (1, 0)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("24.50")
    e = admin.execute("SELECT amount, notes FROM garagebooks.expense").fetchone()
    assert e["amount"] == 0 and "Invoiced $24.50 AUD" in e["notes"] and "22.27" not in e["notes"]
    assert f"charge {tm_id}" in e["notes"]


@pytest.mark.teslamate
def test_a_teslamate_cost_the_person_set_is_left_alone(admin, car, monkeypatch):
    tm_id = teslamate_charge(admin)
    synced_before(admin, monkeypatch, TM)
    admin.execute("UPDATE charging_processes SET cost = 24.40 WHERE id = %s", (tm_id,))     # their own figure
    invoice_read(monkeypatch)
    check(admin, TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("24.40")
    assert "Invoiced $24.50 AUD" in admin.execute("SELECT notes FROM garagebooks.expense").fetchone()["notes"]


def test_the_check_stops_at_its_limit(admin, car, monkeypatch):
    invoice_read(monkeypatch, "")
    rows = [session(sid=1000 + n, start=f"2026-11-{10 + n}T10:00:00+10:00", total=10 + n, invoice=f"inv-{n}") for n in range(4)]
    tesla.sync_charging(admin, fleet(FakeTesla(rows)), "NA", "access", kept(admin), NO_TESLAMATE, True)
    admin.execute("UPDATE garagebooks.tesla_charge SET checked_at = NULL")
    invoice_read(monkeypatch)
    assert check(admin, limit=3, sessions=rows) == (3, 0) and tesla.unchecked_charges(admin) == 1


# ---- what the expense says: the invoice beside TeslaMate's figure -------------------------------------------------

@pytest.mark.parametrize("invoiced, cost, state", [
    ("24.50", "24.50", "match"), ("24.50", "24.499", "match"), ("24.50", "22.27", "differs"), ("24.50", None, None), (None, "24.50", None)])
def test_teslamates_cost_agrees_with_the_invoice_or_not(invoiced, cost, state):
    d = lambda v: v and Decimal(v)  # noqa: E731
    assert tesla.cost_state(d(invoiced), d(cost)) == state


def test_the_expenses_note_puts_the_invoice_beside_teslamate_and_says_what_was_corrected():
    assert tesla.check_text("match", Decimal("24.50"), Decimal("24.50"), "AUD") == "Invoice $24.50 AUD · TeslaMate $24.50 ✓"
    assert tesla.check_text("differs", Decimal("24.50"), Decimal("22.27"), "AUD", Decimal("22.27")) == (
        "Invoice $24.50 AUD · TeslaMate $22.27 ≠ invoice · corrected from $22.27 AUD (GST added)")
    assert tesla.check_text(None, Decimal("24.50"), None, "AUD") == "Invoice $24.50 AUD"


@pytest.mark.teslamate
def test_the_expense_list_and_edit_page_show_the_check(web, admin, car, monkeypatch):
    client, _ = web
    tm_id = teslamate_charge(admin)
    synced_before(admin, monkeypatch, TM)
    invoice_read(monkeypatch)
    check(admin, TM)
    eid = admin.execute("SELECT id FROM garagebooks.expense").fetchone()["id"]
    want = "Invoice $24.50 AUD · TeslaMate $24.50 ✓ · corrected from $22.27 AUD (GST added)"
    assert want in client.get("/").get_data(as_text=True) and want in client.get(f"/{eid}/edit").get_data(as_text=True)
    admin.execute("UPDATE charging_processes SET cost = 22.27 WHERE id = %s", (tm_id,))      # someone changes it back
    assert "TeslaMate $22.27 ≠ invoice" in client.get("/").get_data(as_text=True)


def test_the_tesla_page_offers_the_check_until_it_is_done(web, admin, car, monkeypatch):
    client, _ = web
    connect_tesla(client)
    synced_before(admin, monkeypatch)
    page = client.get("/tesla").get_data(as_text=True)
    assert "1 charge came in before" in page and "/tesla/check" in page
    invoice_read(monkeypatch)
    said = client.post("/tesla/check", headers=ORIGIN).get_data(as_text=True)
    assert "1 corrected, 0 already right" in said and "1 charge came in before" not in said
    assert "Corrected for GST" in said


# ---- the Grafana link ---------------------------------------------------------------------------------------------

def test_the_link_spans_the_charge_itself():
    start = datetime(2026, 11, 20, 1, 30, tzinfo=UTC)
    got = db.grafana_charge_url("https://example.com/grafana/", 42, 7, start, start + timedelta(minutes=40))
    lo, hi = int((start - timedelta(minutes=10)).timestamp() * 1000), int((start + timedelta(minutes=50)).timestamp() * 1000)
    assert f"&from={lo}&to={hi}&" in got and got.endswith("&var-charging_process_id=42")


@pytest.mark.teslamate
def test_the_charges_own_times_and_cost_come_from_teslamate(admin, car):
    tm_id = teslamate_charge(admin, start="2026-11-20 01:33:00")
    admin.execute("UPDATE charging_processes SET end_date = '2026-11-20 02:10:00' WHERE id = %s", (tm_id,))
    got = sources.charge_facts(admin, TM, [tm_id, 999999])
    assert got == {tm_id: {"start": datetime(2026, 11, 20, 1, 33, tzinfo=UTC), "end": datetime(2026, 11, 20, 2, 10, tzinfo=UTC),
                           "cost": None}}


def test_without_teslamate_there_are_no_charge_facts(admin):
    assert sources.charge_facts(admin, NO_TESLAMATE, [1]) == {}
