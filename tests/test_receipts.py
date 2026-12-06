"""Till receipts that aren't fuel: a car wash, parking, a tyre or parts shop's EFTPOS slip, a Square-style slip.

What #172 taught the app about a fuel receipt (the sale's own date, the figure paid by card, never a
subtotal or the change) holds for any receipt. Each layout is invented, and each rule has a trap: the largest
figure on a receipt is often the cash handed over, and a later date is often an expiry or the next service.
"""
from datetime import date
from decimal import Decimal

import pytest

from garagebooks import invoices

CATS = ["Fuel", "Car wash", "Parking", "Tyres", "Parts"]

CAR_WASH = """\
        Example Car Wash Pty Ltd
        12 Example Street
        Exampleton QLD 4000
        ABN 11 111 111 111
 TAX INVOICE
 Premium Wash                         $25.00
 Subtotal                             $25.00
 GST included                          $2.27
 Total AUD $25.00
 Cash tendered                        $50.00
 Change                               $25.00
 2 Dec 2026
"""

PARKING = """\
          EXAMPLE PARKING
     Exampleton Central Car Park
        TAX INVOICE / RECEIPT
 Entry     2026-12-02 07:05
 Exit      2026-12-02 08:17
 Duration  1h 12m
 Amount                               $12.00
 Cash tendered                        $20.00
 Change                                $8.00
"""

TYRE_SHOP = """\
        Example Tyres Pty Ltd
        12 Example Street, Exampleton QLD 4000
 TAX INVOICE
 Tue 02/12/2026 8:17am     Receipt R1234
 Tyre x1                             $380.00
 Subtotal                            $345.45
 GST                                  $34.55
 TOTAL: $380.00
 EFTPOS                              $380.00
 Rounding                              $0.00
 Next rotation due 02/06/2027
"""

SQUARE = """\
 Example Auto Parts
 12 Example Street
 Exampleton QLD 4000
 Receipt #R1234
 02-Dec-2026
 Brake pads x1                        $80.00
 Subtotal                             $80.00
 Tax                                   $8.00
 Amount paid                          $88.00
 Card                                 $88.00
 Visa ending 1111
"""

CASH_ONLY = """\
 Example Car Wash
 RECEIPT
 2026-12-02 08:17
 Wash                                 $23.50
 Cash                                 $50.00
 Change                               $26.50
 Amount                               $23.50
"""

EXPIRY_AFTER = """\
 Example Car Wash Pty Ltd
 TAX INVOICE
 Wash and wax                         $60.00
 Total $60.00
 EFTPOS $60.00
 2 Dec 2026
 Voucher valid until 2 Dec 2027
"""

EXPIRY_BEFORE = """\
 Example Car Wash Pty Ltd
 TAX INVOICE
 Wash pass expires 2 Dec 2027
 Wash pass                            $60.00
 Total $60.00
 Card $60.00
 Paid 2 Dec 2026 at the counter
"""

NO_FIGURE_PAID = """\
 Example Car Wash Pty Ltd
 TAX INVOICE / RECEIPT
 2 Dec 2026
 Subtotal                             $80.00
 GST                                   $8.00
 Cash tendered                       $100.00
 Change                               $12.00
"""

A_QUOTE = """\
 Example Tyres Pty Ltd
 Quote prepared on 2 Dec 2026 for the owner of ABC123
 Tyre x4                           $1,200.00
 TOTAL $1,200.00
"""

D = date(2026, 12, 2)

RECEIPTS = [
    pytest.param(CAR_WASH, D, "25.00", "Example Car Wash Pty Ltd", id="car-wash-total-aud-cash-and-change"),
    pytest.param(PARKING, D, "12.00", "EXAMPLE PARKING", id="parking-amount-with-no-total"),
    pytest.param(TYRE_SHOP, D, "380.00", "Example Tyres Pty Ltd", id="tyre-shop-eftpos-weekday-and-next-service"),
    pytest.param(SQUARE, D, "88.00", "Example Auto Parts", id="square-amount-paid-and-card"),
    pytest.param(CASH_ONLY, D, "23.50", "Example Car Wash", id="paid-in-cash-change-is-not-the-amount"),
    pytest.param(EXPIRY_AFTER, D, "60.00", "Example Car Wash Pty Ltd", id="a-later-expiry-is-not-the-date"),
    pytest.param(EXPIRY_BEFORE, D, "60.00", "Example Car Wash Pty Ltd", id="an-earlier-expiry-is-not-the-date"),
    pytest.param(NO_FIGURE_PAID, D, None, "Example Car Wash Pty Ltd", id="subtotal-gst-and-change-are-never-the-amount"),
]


@pytest.mark.parametrize(("text", "when", "amount", "vendor"), RECEIPTS)
def test_a_till_receipt_gives_its_date_amount_and_vendor(text, when, amount, vendor):
    got = invoices.propose("", "Scan.pdf", text, CATS)
    assert (got["date"], got["amount"], got["vendor"]) == (when, Decimal(amount) if amount else None, vendor)


def test_a_receipts_clock_comes_with_its_date():
    got = invoices.propose("", "Scan.pdf", TYRE_SHOP, CATS)
    assert got["time"] == "08:17" and got["litres"] is None


@pytest.mark.parametrize("text", [
    pytest.param(A_QUOTE, id="quote"),
    pytest.param("Example Tyres Pty Ltd\nInvoice for ABC123 prepared 2 Dec 2026\nTotal $55.00\n", id="invoice-without-a-label"),
])
def test_a_document_that_is_not_a_receipt_keeps_the_stricter_date_rules(text):
    """Only a receipt's own layout is trusted for a bare date: prose elsewhere may date something else."""
    assert invoices.propose("", "Scan.pdf", text, CATS)["date"] is None


@pytest.mark.parametrize(("text", "paid"), [
    pytest.param(PARKING, "12.00", id="amount-line"),
    pytest.param(SQUARE, "88.00", id="card-and-amount-paid"),
    pytest.param("RECEIPT\nVISA  $19.00\nCash tendered $50.00\n", "19.00", id="card-slip"),
    pytest.param("TAX INVOICE\nSubtotal $19.00\nGST $1.73\nChange $1.00\n", None, id="no-payment-line"),
])
def test_the_figure_paid_by_card_for_a_receipt_with_no_total(text, paid):
    assert invoices._paid_by_card(text) == (Decimal(paid) if paid else None)


@pytest.mark.parametrize(("text", "reads_as_a_receipt"), [
    pytest.param(PARKING, True, id="receipt-with-payment-lines"),
    pytest.param(SQUARE, True, id="square"),
    pytest.param(A_QUOTE, False, id="quote"),
    pytest.param("TAX INVOICE\nTyres $380.00\nTotal $380.00\n", False, id="invoice-with-no-payment-line"),
])
def test_what_reads_as_a_receipt(text, reads_as_a_receipt):
    assert invoices._is_receipt(text) is reads_as_a_receipt


# ---- a sideways photo or scan -----------------------------------------------------------------------

SIDEWAYS = "|l ~~ ,, .. i1 ;; ~~ |l ,, .. i1 ;; ~~ |l ,, .. i1 ;; ~~ |l ,, .."      # what OCR makes of a page on its side


class FakeTools:
    """poppler and tesseract, as the app calls them: the page is a 30 x 20 picture lying on its side, and
    tesseract reads it only once it stands up (20 x 30)."""

    def __init__(self, monkeypatch, turn="90"):
        self.turn, self.calls = turn, []
        monkeypatch.setattr(invoices.shutil, "which", lambda name: "/usr/bin/" + name)
        monkeypatch.setattr(invoices, "_run", self)

    def __call__(self, cmd, timeout):
        from PIL import Image
        self.calls.append(cmd)
        if cmd[0] == "pdftotext":
            return ""
        if cmd[0] == "pdftoppm":
            Image.new("L", (30, 20), 255).save(cmd[-1] + "-1.pgm")
            return ""
        if cmd[-1] == "0" and cmd[-2] == "--psm":                      # orientation and script detection
            return f"Page number: 0\nOrientation in degrees: 90\nRotate: {self.turn}\nOrientation confidence: 9.00\n"
        with Image.open(cmd[1]) as page:
            return self.page_text(page)

    @staticmethod
    def page_text(page):
        return SIDEWAYS if page.width > page.height else "Example Car Wash Pty Ltd\nTOTAL $25.00\n2 Dec 2026\n"

    def readings(self):
        return [c for c in self.calls if c[0] == "tesseract" and c[-1] == "6"]

    def detections(self):
        return [c for c in self.calls if c[0] == "tesseract" and c[-1] == "0"]


def test_a_sideways_scan_is_turned_upright_and_read(monkeypatch):
    tools = FakeTools(monkeypatch)
    assert "TOTAL $25.00" in invoices.extract_text(b"%PDF-1.4 scan")
    assert len(tools.detections()) == 1 and len(tools.readings()) == 2


def test_a_scan_that_reads_fine_is_not_looked_at_twice(monkeypatch):
    tools = FakeTools(monkeypatch)
    tools.page_text = lambda page: "Example Car Wash Pty Ltd\nTOTAL $25.00\n2 Dec 2026\n"
    assert "TOTAL $25.00" in invoices.extract_text(b"%PDF-1.4 scan")
    assert tools.detections() == [] and len(tools.readings()) == 1


def test_a_scan_the_detector_calls_upright_is_not_read_again(monkeypatch):
    """The detector says 0 degrees: nothing to turn, so no second reading."""
    tools = FakeTools(monkeypatch, turn="0")
    assert "TOTAL" not in invoices.extract_text(b"%PDF-1.4 scan")
    assert len(tools.detections()) == 1 and len(tools.readings()) == 1


def test_a_failed_detector_leaves_the_first_reading(monkeypatch):
    tools = FakeTools(monkeypatch, turn="not a number")
    assert invoices.extract_text(b"%PDF-1.4 scan") == SIDEWAYS
    assert len(tools.readings()) == 1
