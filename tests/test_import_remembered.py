"""The import remembers what it read of each file or email, so a later session does not read it again, and it says what
to do with a possible duplicate: skip it, attach the file, or import it on its own."""

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from garagebooks import db, dupadvice, invoices
from tests.test_app import ORIGIN, category_id
from tests.test_import_merge import INVOICE, path, read_invoice_row, saved, stocked  # noqa: F401  (stocked: fixture)
from tests.test_local import app_for, client, root  # noqa: F401  (fixtures)

# ---- remembering what was read ---------------------------------------------------------


@pytest.fixture()
def reads(monkeypatch):
    """How many times a PDF's text was extracted (the slow part: OCR)."""
    calls = []
    real = invoices.extract_text
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: calls.append(pdf) or real(pdf))
    return calls


def read(client, name="invoice.pdf", size=None):
    data = {"n": "0", "id": path(name), "url": path(name), "name": name, "folder": ""}
    if size is not None:
        data["size"] = str(size)
    return client.post("/local/import/1/read", headers=ORIGIN, data=data).data.decode()


def test_a_file_read_once_is_not_read_again(stocked, reads):
    first = read(stocked, size=12)
    assert read(stocked, size=12) == first
    assert len(reads) == 1


def test_a_file_that_changed_is_read_again(stocked, reads, root):
    read(stocked, size=12)
    (root / "Cars" / "Test car" / "invoice.pdf").write_bytes(b"%PDF-invoice")
    read(stocked, size=99)
    assert len(reads) == 2


def test_a_newer_reading_method_reads_again(stocked, reads, monkeypatch):
    read(stocked, size=12)
    monkeypatch.setattr(invoices, "READ_VERSION", invoices.READ_VERSION + 1)
    read(stocked, size=12)
    assert len(reads) == 2


def test_the_proposal_follows_the_current_rules_not_the_remembered_one(stocked, reads, monkeypatch):
    """Only the reading is remembered: a change to how the text is understood shows at once, with no new reading."""
    assert 'value="300.00"' in read(stocked, size=12)
    real = invoices.propose
    monkeypatch.setattr(invoices, "propose", lambda *a, **k: {**real(*a, **k), "amount": Decimal("1.25")})
    assert 'value="1.25"' in read(stocked, size=12)
    assert len(reads) == 1


def test_a_reading_with_no_text_is_not_remembered(stocked, monkeypatch, admin):
    """No text may mean OCR isn't installed yet: try again next time."""
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: "")
    read(stocked, size=12)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.import_read").fetchone()["n"] == 0


def test_the_remembered_email_keeps_when_it_arrived(admin):
    when = datetime(2026, 10, 24, 1, 30, tzinfo=timezone.utc)
    email = {"subject": "Receipt", "sender": "shop@example.com", "received": when, "text": "hi", "web_url": None}
    db.remember_read(admin, "https://x.example/a", invoices.READ_VERSION, 5, "text", email)
    got = db.remembered_read(admin, "https://x.example/a", invoices.READ_VERSION, 5)
    assert got["text"] == "text" and got["email"]["received"] == when and got["email"]["subject"] == "Receipt"
    assert db.remembered_read(admin, "https://x.example/a", invoices.READ_VERSION, 6) is None
    assert db.remembered_read(admin, "https://x.example/a", invoices.READ_VERSION + 1, 5) is None


# ---- saying what to do with a possible duplicate -----------------------------------------

DAY = datetime(2026, 10, 24, 2, 0, tzinfo=timezone.utc)      # 12:00 in Brisbane


def expense(**over):
    return {"occurred_at": DAY, "amount": Decimal("300.00"), "category": "Service", "vendor": "Example Garage",
            "odometer_km": 12000, "invoice_url": None, "invoice_path": "/old.pdf", **over}


def file_says(**over):
    return {"date": date(2026, 10, 24), "amount": Decimal("300.00"), "category": "Service", "vendor": "Example Garage",
            "odometer_km": None, **over}


@pytest.mark.parametrize(("found", "saved_as", "verdict", "words"), [
    pytest.param({}, {}, "skip", "safe to skip", id="identical"),
    pytest.param({"vendor": "EXAMPLE GARAGE"}, {}, "skip", "safe to skip", id="vendor-case"),
    pytest.param({"vendor": "Example Garage Pty Ltd"}, {}, "skip", "safe to skip", id="vendor-longer-name"),
    pytest.param({"vendor": None}, {}, "skip", "safe to skip", id="file-names-no-vendor"),
    pytest.param({}, {"invoice_path": None}, "attach", "has no invoice", id="expense-has-no-invoice"),
    pytest.param({"category": "Tyres"}, {"invoice_path": None}, "attach", "category", id="no-invoice-but-differs"),
    pytest.param({"odometer_km": 12050.0}, {"odometer_km": None}, "merge", "odometer", id="file-adds-an-odometer"),
    pytest.param({}, {"vendor": ""}, "merge", "vendor", id="file-adds-a-vendor"),
    pytest.param({"odometer_km": 12050.0}, {}, "skip", "safe to skip", id="expense-keeps-its-own-odometer"),
    pytest.param({"category": "Tyres"}, {}, "different", "category", id="other-category"),
    pytest.param({"category": None}, {}, "different", "couldn't read the category", id="file-has-no-category"),
    pytest.param({"vendor": "Other Tyres"}, {}, "different", "vendor", id="other-vendor"),
    pytest.param({"date": date(2026, 10, 20)}, {}, "different", "date", id="other-day"),
    pytest.param({"amount": Decimal("301.00")}, {}, "different", "amount", id="other-amount"),
])
def test_what_to_do_with_a_possible_duplicate(found, saved_as, verdict, words):
    advice = dupadvice.advise(file_says(**found), expense(**saved_as), "Australia/Brisbane")
    assert advice["verdict"] == verdict
    assert words in (advice["action"] + " " + advice["detail"]).lower()


def test_a_date_near_midnight_is_compared_in_the_owners_zone():
    late = expense(occurred_at=datetime(2026, 10, 23, 15, 0, tzinfo=timezone.utc))          # 01:00 on the 24th in Brisbane
    assert dupadvice.advise(file_says(), late, "Australia/Brisbane")["verdict"] == "skip"


def teach_service(admin):
    """The vendor is known as a Service one, so the file's category is read."""
    for _ in range(invoices.LEARN_AFTER):
        db.record_vendor(admin, "example garage pty ltd", category_id(admin, "Service"))


def test_an_exact_match_is_ticked_to_skip_on_the_page(stocked, admin):
    teach_service(admin)
    saved(admin, vendor="Example Garage Pty Ltd", day="2026-10-24", amount="300.00", invoice="/old.pdf")
    row = read_invoice_row(stocked)
    assert "Exact match" in row and "safe to skip" in row
    assert 'name="skip_0" checked' in row and 'name="include_0" checked' not in row


def test_a_match_that_differs_is_left_for_the_owner_with_what_differs(stocked, admin):
    teach_service(admin)
    saved(admin, vendor="Example Garage Pty Ltd", day="2026-10-24", amount="300.00", invoice="/old.pdf",
          category="Tyres")
    row = read_invoice_row(stocked)
    assert "differs in" in row.lower() and "category" in row
    assert 'name="skip_0" checked' not in row and 'name="include_0" checked' not in row


def test_a_match_without_an_invoice_is_chosen_to_attach_to(stocked, admin):
    teach_service(admin)
    eid = saved(admin, vendor="Example Garage Pty Ltd", day="2026-10-24", amount="300.00")
    row = read_invoice_row(stocked)
    assert "Attach this file" in row and f'value="e{eid}" selected' in row


@pytest.mark.parametrize(("over", "why"), [
    pytest.param({"size": "9223372036854775808"}, "size-beyond-bigint", id="huge-size"),
    pytest.param({"size": "-5"}, "negative-size", id="negative-size"),
    pytest.param({"url": "/" + "a" * 5000}, "link-too-long-to-keep", id="long-link"),
])
def test_a_reading_that_cannot_be_kept_still_reads(stocked, over, why):
    """Remembering is only an optimisation: whatever the page sends, the file is read and the row comes back."""
    data = {"n": "0", "id": path("invoice.pdf"), "url": path("invoice.pdf"), "name": "invoice.pdf", "folder": "", **over}
    resp = stocked.post("/local/import/1/read", headers=ORIGIN, data=data)
    assert resp.status_code == 200 and 'value="300.00"' in resp.data.decode(), why


def test_text_a_table_cannot_hold_is_not_kept_but_is_read(stocked, monkeypatch, admin):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: INVOICE + "\x00")
    assert 'value="300.00"' in read(stocked, size=12)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.import_read").fetchone()["n"] == 0
