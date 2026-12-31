"""The Add and Edit forms in a real browser: duplicates, links, the odometer, fuel receipts and the delete prompt.

Ported from the stack suite (tests/browser/run.py), which needed the live dev stack: these run in-process on the
demo data (tests/e2e/seed.py) or a bare database, so the stack isn't needed. Everything a test adds is deleted
again in a `finally`, and `admin` starts every test from a clean slate too.
"""

import io
import re

import pytest
from PIL import Image
from playwright.sync_api import expect

from tests.e2e.conftest import expect_layout, tick_all_wheels

VENDOR = "Example Tyre Shop"
INVOICE = "https://example.com/invoice-browser-test.pdf"
CATEGORY = "Insurance"      # one the demo cars have no reminder for, so saving lands back on the list
PHONE = {"width": 360, "height": 780}


def readable_pdf(text):
    """A one-page PDF a viewer will actually draw, with `text` on it."""
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
               b"/Resources << /Font << /F1 5 0 R >> >> >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)


@pytest.fixture()
def invoice_folder(tmp_path, monkeypatch):
    """Turns on keeping invoices in a folder (INVOICES_DIR), which is what draws the Add form's PDF box. Ask for it
    before `page`, so it is set when the app starts. The folder is a throwaway one, never a real share."""
    root = tmp_path / "invoices"
    root.mkdir()
    monkeypatch.setenv("INVOICES_DIR", str(root))
    return root


def fill_tyres(page, amount="246.81", vendor=VENDOR, **more):
    """The Add form with a Tyres expense typed in, not yet sent."""
    page.goto(page.base + "/new")
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.select_option("select[name=category_id]", label=CATEGORY)
    tick_all_wheels(page)
    page.fill("input[name=amount]", amount)
    page.fill("input[name=vendor]", vendor)
    for name, value in more.items():
        page.fill(f"input[name={name}]", value)


def add_expense(page, amount="123.45", **more):
    fill_tyres(page, amount, **more)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(page.base + "/")


def delete_all(page, vendor):
    """Delete every expense of this vendor through the page, as a person would."""
    page.goto(page.base + "/")
    while page.locator(f"tr:has-text('{vendor}') a:has-text('Edit')").count():
        page.locator(f"tr:has-text('{vendor}') a:has-text('Edit')").first.click()
        page.once("dialog", lambda d: d.accept())
        page.click("button.danger")
        page.wait_for_url(re.compile(r"msg=deleted"))


@pytest.fixture()
def shop(invoice_folder, page, demo, live_server):
    """The page, on the demo data, knowing the app's address as `page.base`."""
    page.base = live_server
    return page


def test_duplicate_is_asked_about_before_saving(shop, admin):
    """Adding the same car/amount/date twice: the page asks first (inline, nothing sent), and Save anyway
    saves the second."""
    page = shop
    try:
        add_expense(page, "246.81")                     # nothing like it yet: saves straight away
        fill_tyres(page, "246.81")
        page.click("button[type=submit].button")
        expect(page.locator("#duplicate-warning")).to_be_visible()
        expect(page.locator("#duplicate-list li")).to_have_count(1)
        assert "246.81" in page.inner_text("#duplicate-list")
        assert "/new" in page.url and "msg=" not in page.url        # still on the form, nothing saved
        assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE vendor = %s", (VENDOR,)).fetchone()["n"] == 1
        page.click("#duplicate-save")
        page.wait_for_url(re.compile(r"msg=saved"))
        page.goto(page.base + "/")
        assert page.locator("tbody tr", has_text=VENDOR).count() == 2
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor = %s", (VENDOR,))


def test_duplicate_warning_can_be_dismissed(shop, admin):
    page = shop
    try:
        add_expense(page, "246.81")
        fill_tyres(page, "246.81")
        page.click("button[type=submit].button")
        expect(page.locator("#duplicate-warning")).to_be_visible()
        page.click("#duplicate-cancel")
        expect(page.locator("#duplicate-warning")).to_be_hidden()
        assert page.input_value("input[name=vendor]") == VENDOR      # the form is untouched
        assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE vendor = %s", (VENDOR,)).fetchone()["n"] == 1
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor = %s", (VENDOR,))


@pytest.mark.teslamate
def test_odometer_autofills(page, admin, live_server):
    admin.execute("INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES "
                  "(0, 0, '2025-01-10 00:00', 1000, 1), (0, 0, '2025-06-01 00:00', 5000, 1)")
    page.goto(live_server + "/new")
    expect(page.locator("#odometer-hint")).to_have_text("Filled from TeslaMate.")
    assert float(page.input_value("input[name=odometer_km]")) == 5000


@pytest.mark.teslamate
def test_odometer_button_for_past_date(page, admin, live_server):
    admin.execute("INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES "
                  "(0, 0, '2025-01-10 00:00', 1000, 1), (0, 0, '2025-06-01 00:00', 5000, 1)")
    page.goto(live_server + "/new")
    expect(page.locator("#odometer-hint")).to_have_text("Filled from TeslaMate.")
    latest = float(page.input_value("input[name=odometer_km]"))
    page.fill("input[name=date]", "2025-01-15")
    page.fill("input[name=time]", "12:00")
    page.fill("input[name=odometer_km]", "")
    page.click("#fill-odometer")
    expect(page.locator("input[name=odometer_km]")).not_to_have_value("")
    assert float(page.input_value("input[name=odometer_km]")) < latest
    assert float(page.input_value("input[name=odometer_km]")) == 1000


def test_add_form_runs_without_the_teslamate_button(invoice_folder, page, demo, live_server):
    """The Fill from TeslaMate button isn't drawn without a car TeslaMate tracks (or while TeslaMate isn't usable).
    The form's script must carry on past that: reading a chosen PDF and the duplicate warning come after it. The
    button is removed as the page loads, so this is the same whether or not this run has TeslaMate."""
    page.add_init_script("new MutationObserver(() => { const b = document.getElementById('fill-odometer'); if (b) b.remove(); })"
                         ".observe(document, {childList: true, subtree: true});")
    page.goto(live_server + "/new")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#fill-odometer")).to_have_count(0)
    # Carried on past the missing button: a chosen PDF is read (the page's own error check fails on a script error).
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.set_input_files("#invoice-file", files=[{"name": "invoice.pdf", "mimeType": "application/pdf",
                                                  "buffer": readable_pdf("Example Tyre Shop INV12345 Total $50.00")}])
    expect(page.locator("#prefill-hint")).not_to_be_empty()
    page.locator("input[name=invoice_file]").set_input_files([])
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.fill("input[name=amount]", "50")
    page.fill("input[name=vendor]", VENDOR)
    page.click("button[type=submit].button")                      # and a form that submits is a form whose script ran
    page.wait_for_url(re.compile(r"msg=saved"))


@pytest.mark.no_teslamate
def test_add_form_has_no_teslamate_button_without_teslamate(page, demo, live_server):
    """With no TeslaMate tables at all the button isn't drawn, nothing is looked up, and the form still works."""
    page.goto(live_server + "/new")
    page.wait_for_load_state("networkidle")
    expect(page.locator("#fill-odometer")).to_have_count(0)
    expect(page.locator("#odometer-hint")).to_be_empty()
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=amount]", "50")
    page.fill("input[name=vendor]", VENDOR)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))


def test_bad_link_is_explained(shop):
    page = shop
    page.problems.expected.append("400")      # the app answers a refused form with HTTP 400; the browser logs it
    page.set_viewport_size(PHONE)
    fill_tyres(page, "10", vendor=VENDOR + " keep me", invoice_url="http://example.com/x.pdf")
    page.click("button[type=submit].button")
    expect(page.locator(".error")).to_contain_text("https://")
    expect(page.locator("input[name=vendor]")).to_have_value(VENDOR + " keep me")
    expect_layout(page)


def test_add_list_edit_delete(shop, admin):
    page = shop
    try:
        add_expense(page, invoice_url=INVOICE)
        row = page.locator(f"tr:has-text('{VENDOR}')")
        expect(row).to_contain_text("$123.45")
        link = row.locator("a:has-text('PDF')")
        expect(link).to_have_attribute("href", INVOICE)
        expect(link).to_have_attribute("target", "_blank")
        expect(link).to_have_attribute("rel", "noopener noreferrer")
        row.locator("a:has-text('Edit')").click()
        page.fill("input[name=amount]", "200")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=updated"))
        expect(page.locator(f"tr:has-text('{VENDOR}')")).to_contain_text("$200.00")
        delete_all(page, VENDOR)
        expect(page.locator(f"tr:has-text('{VENDOR}')")).to_have_count(0)
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor = %s", (VENDOR,))


def test_delete_can_be_cancelled(shop, admin):
    page = shop
    try:
        add_expense(page, "50")
        page.locator(f"tr:has-text('{VENDOR}') a:has-text('Edit')").click()
        page.once("dialog", lambda d: d.dismiss())
        page.click("button.danger")
        page.goto(page.base + "/")
        expect(page.locator(f"tr:has-text('{VENDOR}')")).to_have_count(1)
        assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE vendor = %s", (VENDOR,)).fetchone()["n"] == 1
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor = %s", (VENDOR,))


def test_the_fuel_fields_show_only_for_a_category_that_records_litres(shop):
    """Litres, $/L and the tank's figures are for fuel: no other category shows them (the grid layout of the card
    once overrode `hidden`, so they sat under every category)."""
    page = shop
    page.goto(page.base + "/new")
    page.select_option("select[name=car_id]", label="Demo Hatchback")
    for fields in ("#litres-fields", "#fuel-after"):
        expect(page.locator(fields)).to_be_hidden()
    page.select_option("select[name=car_id]", label="Demo Model 3")           # an electric car takes charging, not fuel
    page.select_option("select[name=category_id]", label="Charging")
    expect(page.locator("#litres-fields")).to_be_hidden()
    page.select_option("select[name=car_id]", label="Demo Hatchback")
    page.select_option("select[name=category_id]", label="Fuel")
    expect(page.locator("#litres-fields")).to_be_visible()
    page.select_option("select[name=category_id]", label="Service")
    expect(page.locator("#litres-fields")).to_be_hidden()


def test_fuel_receipt(shop, admin):
    """A service station receipt fills the Add form, litres and price sit before the odometer, the Location is typed
    (coordinates here, so nothing is looked up), and all of it is kept."""
    page = shop
    receipt = readable_pdf("SHELL PUMP #1 PREMIUM 95) Tj 0 -30 Td (40.00L @ $2.000/L 80.00) Tj 0 -30 Td (TOTAL $77.00) "
                           "Tj 0 -30 Td (05/03/26 07:45")
    pdf = [{"name": "receipt.pdf", "mimeType": "application/pdf", "buffer": receipt}]
    try:
        page.goto(page.base + "/new")
        # An electric car doesn't take fuel: the category stays unchosen.
        page.select_option("select[name=car_id]", label="Demo Model 3")
        page.set_input_files("#invoice-file", files=pdf)
        expect(page.locator("#prefill-hint")).to_contain_text("doesn't take fuel")
        expect(page.locator("select[name=category_id]")).to_have_value("")
        page.goto(page.base + "/new")
        page.select_option("select[name=car_id]", label="Demo Hatchback")
        page.set_input_files("#invoice-file", files=pdf)
        expect(page.locator("input[name=litres]")).to_have_value("40.00")
        expect(page.locator("input[name=unit_price]")).to_have_value("2.000")
        expect(page.locator("select[name=fuel_type] option:checked")).to_have_text("Premium 95")      # read from the pump line
        expect(page.locator("input[name=amount]")).to_have_value("77.00")
        expect(page.locator("input[name=date]")).to_have_value("2026-03-05")
        expect(page.locator("input[name=time]")).to_have_value("07:45")
        expect(page.locator("select[name=category_id] option:checked")).to_have_text("Fuel")
        # This receipt has no address, so nothing is looked up and the person is asked to type the place.
        expect(page.locator("#location-hint")).to_contain_text("type the station")

        def top(name):
            return page.locator(f"input[name={name}]").bounding_box()["y"]
        assert top("litres") < top("odometer_km") < top("location")
        page.fill("input[name=location]", "-30.123456, 150.654321")
        page.fill("input[name=odometer_km]", "90000")
        expect(page.locator("#fuel-summary")).not_to_be_empty()
        page.fill("input[name=vendor]", "Example Fuel Stop")
        page.fill("input[name=invoice_url]", INVOICE)
        page.locator("input[name=invoice_file]").set_input_files([])
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"))
        page.goto(page.base + "/")
        page.locator("tr:has-text('Example Fuel Stop') a:has-text('Edit')").first.click()
        expect(page.locator("input[name=location]")).to_have_value("-30.123456, 150.654321")
        expect(page.locator("input[name=unit_price]")).to_have_value("2.000")
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor = 'Example Fuel Stop'")


FUEL_RECEIPT = ("SHELL PUMP #1 PREMIUM 95) Tj 0 -30 Td (40.00L @ $2.000/L 80.00) Tj 0 -30 Td (TOTAL $77.00) "
                "Tj 0 -30 Td (05/03/26 07:45")


def saved_fuel_expense(admin, **fields):
    """A fuel expense for the hatchback with only its amount and date, as a quick entry would leave it."""
    car = admin.execute("SELECT id FROM garagebooks.car WHERE name = 'Demo Hatchback'").fetchone()["id"]
    cat = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Fuel'").fetchone()["id"]
    cols = {"car_id": car, "category_id": cat, "occurred_at": "2026-03-05 07:45+10", "amount": 77, "vendor": VENDOR, **fields}
    return admin.execute(f"INSERT INTO garagebooks.expense ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
                         list(cols.values())).fetchone()["id"]


def test_a_receipt_added_to_a_saved_fuel_expense_fills_what_is_empty(shop, admin):
    """The receipt's litres and price go into the blanks of a saved expense; its amount, date and the odometer it has stay."""
    page = shop
    expense = saved_fuel_expense(admin, odometer_km=91000)
    try:
        page.goto(f"{page.base}/{expense}/edit")
        page.set_input_files("#invoice-file", files=[{"name": "receipt.pdf", "mimeType": "application/pdf",
                                                      "buffer": readable_pdf(FUEL_RECEIPT)}])
        expect(page.locator("input[name=litres]")).to_have_value("40.00")
        expect(page.locator("input[name=unit_price]")).to_have_value("2.000")
        expect(page.locator("#prefill-hint")).to_contain_text("Filled from the invoice")
        expect(page.locator("input[name=amount]")).to_have_value("77.00")
        expect(page.locator("input[name=odometer_km]")).to_have_value("91000.0")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=updated"))
        row = admin.execute("SELECT litres, unit_price, amount, odometer_km FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()
        assert (float(row["litres"]), float(row["unit_price"]), float(row["amount"]), float(row["odometer_km"])) == (40.0, 2.0, 77.0, 91000.0)
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE id = %s", (expense,))


def test_a_receipt_that_disagrees_with_a_saved_expense_offers_its_figure(shop, admin):
    """What the expense already has is never overwritten; where the receipt differs, a button offers its figure."""
    page = shop
    expense = saved_fuel_expense(admin, litres=35)
    try:
        page.goto(f"{page.base}/{expense}/edit")
        page.set_input_files("#invoice-file", files=[{"name": "receipt.pdf", "mimeType": "application/pdf",
                                                      "buffer": readable_pdf(FUEL_RECEIPT)}])
        expect(page.locator("input[name=unit_price]")).to_have_value("2.000")
        expect(page.locator("input[name=litres]")).to_have_value("35.00")
        page.get_by_role("button", name="Use 40.00 for litres").click()
        expect(page.locator("input[name=litres]")).to_have_value("40.00")
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE id = %s", (expense,))


def test_editing_an_expense_with_an_invoice_shows_it_as_a_link(shop, admin):
    """The saved invoice is a link, not a file box or a text field; replacing it waits behind a disclosure, and the link is kept on save."""
    page = shop
    expense = saved_fuel_expense(admin, invoice_url=INVOICE)
    try:
        page.goto(f"{page.base}/{expense}/edit")
        expect(page.locator("#invoice-current")).to_have_attribute("href", INVOICE)
        expect(page.locator("input[name=invoice_url][type=text], input[name=invoice_url][type=url]")).to_have_count(0)
        expect(page.locator("#invoice-file")).to_be_hidden()
        page.locator(".replace-invoice summary").click()
        expect(page.locator("#invoice-file")).to_be_visible()
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=updated"))
        assert admin.execute("SELECT invoice_url FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()["invoice_url"] == INVOICE
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE id = %s", (expense,))


@pytest.mark.teslamate
def test_fill_from_teslamate_is_only_visible_for_a_teslamate_car(page, admin, demo, live_server):
    """The button is hidden for a car added by hand even though another car is tracked: a plain `hidden`
    attribute loses to a button's own display rule, so the page must really hide it."""
    admin.execute("UPDATE garagebooks.car SET teslamate_car_id = 1 WHERE name = 'Demo Model 3'")
    try:
        page.goto(live_server + "/new")
        page.select_option("select[name=car_id]", label="Demo Hatchback")
        expect(page.locator("#fill-odometer")).to_be_hidden()
        page.select_option("select[name=car_id]", label="Demo Model 3")
        expect(page.locator("#fill-odometer")).to_be_visible()
    finally:
        admin.execute("UPDATE garagebooks.car SET teslamate_car_id = NULL WHERE name = 'Demo Model 3'")


def test_a_photo_is_shown_as_the_page_it_will_be_saved_as(shop):
    page = shop
    picture = io.BytesIO()
    Image.new("RGB", (60, 90), "white").save(picture, "JPEG")
    page.goto(page.base + "/new")
    expect(page.locator("#photo-take")).to_be_hidden()          # a computer with a mouse has no camera button
    expect(page.locator("#photo-preview")).to_be_hidden()
    page.set_input_files("#invoice-file", files=[{"name": "IMG_0001.jpg", "mimeType": "image/jpeg", "buffer": picture.getvalue()}])
    expect(page.locator("#photo-preview img")).to_be_visible()
    with page.expect_response("**/api/prefill") as again:        # ticking it reads the photo again, as taken
        page.check("input[name=photo_as_taken]")
    assert again.value.json()["preview"].startswith("data:image/jpeg;base64,")
    expect(page.locator("#photo-preview img")).to_be_visible()


def test_a_touch_screen_has_a_camera_button(invoice_folder, browser, demo, live_server):
    context = browser.new_context(has_touch=True, is_mobile=True, viewport={"width": 390, "height": 844})
    try:
        page = context.new_page()
        page.goto(live_server + "/new")
        with page.expect_file_chooser() as chooser:
            page.click("#photo-take")
        assert chooser.value.element.get_attribute("capture") == "environment"
    finally:
        context.close()
