"""What the pages' scripts do: the sum and payment calculators, the list's view and sort, drag and drop, the
wheel ticks, and the settings and categories forms.

Ported from the Docker-driven suite (tests/browser/run.py), which ran against a live dev stack. These run in
process against the demo data, on a Pixel 7 unless a test says otherwise.
"""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import tick_all_wheels
from tests.e2e import test_layout as layout
from tests.e2e.test_layout import add_expense, fits_the_screen, phone

marker = layout.marker      # the fixture of that name: a vendor no other test uses


@pytest.fixture()
def uploads(tmp_path, monkeypatch):
    """Keep invoices in a folder on the server, which turns the Add form's file box on. List it before `page`."""
    folder = tmp_path / "invoices"
    folder.mkdir()
    monkeypatch.setenv("INVOICES_DIR", str(folder))


@phone
def test_form(page, demo, live_server):
    page.goto(live_server + "/new")
    expect(page.locator("h1")).to_have_text("Add expense")
    expect(page.locator("select[name=car_id] option")).not_to_have_count(0)
    assert page.locator("select[name=category_id] option").count() >= 7      # the standard categories


@phone
def test_wheel_ticks(page, demo, live_server):
    """Which wheels: offered only under a ticked per-wheel item, or for Tyres. Nothing is saved."""
    page.goto(live_server + "/new")
    tyres = page.locator("form [data-wheels-field]")
    page.select_option("select[name=category_id]", label="Tyres")
    expect(tyres).to_be_visible()
    page.select_option("select[name=category_id]", label="Service")
    expect(tyres).to_be_hidden()
    item = page.locator("#service-fields .service-item", has_text="Brakes").first
    ticks = item.locator(".wheels")
    expect(ticks).to_be_hidden()
    item.get_by_label("Brakes", exact=True).check()
    expect(ticks).to_be_visible()
    ticks.get_by_title("Rear left").click()
    expect(ticks.get_by_label("Rear left")).to_be_checked()
    assert fits_the_screen(page)


@phone
def test_further_service_times_can_be_added_to_the_form(page, demo, live_server):
    """"Add another time" gives a numbered row of its own (the other two tyres, fitted later)."""
    page.goto(live_server + "/new")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.locator("[data-wheels-field]").get_by_title("Front left").click()
    expect(page.locator("[data-visit]")).to_have_count(1)
    page.click("#add-visit")
    expect(page.locator("[data-visit]")).to_have_count(2)
    page.fill("input[name=visit_date_1]", "2027-01-10")
    page.locator("[data-visit]").nth(1).get_by_title("Rear left").click()
    assert page.input_value("input[name=visit_count]") == "2"
    assert fits_the_screen(page)


@phone
def test_amount_calculator(page, demo, live_server, marker):
    page.goto(live_server + "/new")
    amount = page.locator("input[name=amount]")
    amount.fill("100+20.50*2")
    expect(page.locator("#amount-calc")).to_have_text("= $141.00")
    page.press("input[name=amount]", "Enter")             # works it out; doesn't save yet
    expect(amount).to_have_value("141.00")
    assert "/new" in page.url
    amount.fill("")                                       # the keys work from the phone keypad too
    amount.type("90")
    page.click("#amount-keys [data-key='/']")
    amount.type("4")
    page.click("#amount-keys [data-key='=']")
    expect(amount).to_have_value("22.50")
    amount.fill("12+")                                    # half a sum is left alone, never guessed at
    page.locator("input[name=vendor]").click()
    expect(amount).to_have_value("12+")
    amount.fill("-3000+500")                              # a rebate sum comes out negative, and settles
    page.press("input[name=amount]", "Enter")
    expect(amount).to_have_value("-2500.00")
    amount.fill("1000/8+2")                              # and a sum is settled on save
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=vendor]", marker)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(live_server + "/")
    expect(page.locator(f"tr:has-text('{marker}')")).to_contain_text("$127.00")


def fill_part(page, n, face, mode="paid", value=""):
    """Fill row n (from 0) of the payment calculator, adding rows as needed."""
    rows = page.locator("#pay-calc .pay-row")
    while rows.count() <= n:
        page.click("#pay-add")
    row = rows.nth(n)
    row.locator("[data-part=face]").fill(face)
    row.locator("[data-part=mode]").select_option(mode)
    if mode != "cash":
        row.locator("[data-part=value]").fill(value)


@phone
def test_payment_calculator(page, demo, live_server, marker):
    page.goto(live_server + "/new")
    calc = page.locator("#pay-calc")
    expect(calc.locator(".pay-row").first).to_be_hidden()          # closed until asked for
    calc.locator("summary").click()
    expect(page.locator("#pay-use")).to_be_disabled()               # nothing to use yet
    # A $100 gift card bought for $95 (5% off) plus $42.50 cash: covers $142.50, really cost $137.50.
    fill_part(page, 0, "100", "off", "5")
    fill_part(page, 1, "42.50", "cash")
    expect(page.locator("#pay-covered")).to_have_text("$142.50")
    expect(page.locator("#pay-cost")).to_have_text("$137.50")
    expect(page.locator("#pay-saved")).to_contain_text("$5.00")
    # Amount paid mode, and cents rounding half up: 33.33 at 12.5% off is 29.16375, so 29.16.
    fill_part(page, 0, "100", "paid", "95")
    expect(page.locator("#pay-cost")).to_have_text("$137.50")
    fill_part(page, 0, "33.33", "off", "12.5")
    fill_part(page, 1, "0.10", "cash")
    expect(page.locator("#pay-cost")).to_have_text("$29.26")
    expect(page.locator("#pay-covered")).to_have_text("$33.43")
    # No floating-point slips: 0.1 + 0.2 face is exactly 0.30.
    fill_part(page, 0, "0.1", "cash")
    fill_part(page, 1, "0.2", "cash")
    expect(page.locator("#pay-covered")).to_have_text("$0.30")
    # A half-filled or invalid row stops it, and says why; empty rows are ignored.
    fill_part(page, 1, "20", "off", "150")
    expect(page.locator("#pay-use")).to_be_disabled()
    expect(page.locator("#pay-calc [role=alert]")).to_contain_text("Check")
    page.click("#pay-calc .pay-row >> nth=1 >> [data-part=remove]")
    fill_part(page, 0, "100", "off", "5")
    expect(page.locator("#pay-calc [role=alert]")).to_have_text("")
    assert page.locator("#pay-calc .pay-row").count() == 1
    fill_part(page, 1, "42.50", "cash")
    fill_part(page, 2, "", "cash")                                  # an empty row counts for nothing
    expect(page.locator("#pay-cost")).to_have_text("$137.50")
    # Use this amount puts the true cost in the field, and the form posts only the amount.
    sent = []
    page.on("request", lambda r: sent.append(r.post_data or "") if r.method == "POST" else None)
    page.click("#pay-use")
    expect(page.locator("input[name=amount]")).to_have_value("137.50")
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=vendor]", marker)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    posted = "".join(sent)
    names = set(re.findall(r'name="([^"]+)"', posted))
    assert {"amount", "vendor", "category_id"} <= names, names
    refs = {"card_payment_ref", "bpay_biller_code", "bpay_ref"}      # the payment references are not the calculator's
    assert not any(re.search(r"face|part|pay|mode|discount", n) for n in names - refs), names
    assert "137.50" in posted and "42.50" not in posted, posted
    page.goto(live_server + "/")
    expect(page.locator(f"tr:has-text('{marker}')")).to_contain_text("$137.50")


def test_payment_calculator_on_a_desktop(page, demo, live_server):
    page.set_viewport_size(layout.DESKTOP)
    page.goto(live_server + "/new")
    page.locator("#pay-calc summary").click()
    fill_part(page, 0, "100", "off", "5")
    fill_part(page, 1, "42.50", "cash")
    expect(page.locator("#pay-covered")).to_have_text("$142.50")
    expect(page.locator("#pay-cost")).to_have_text("$137.50")
    assert fits_the_screen(page)


@phone
def test_list_toggle_sort_and_return(page, demo, live_server, marker):
    add_expense(page, live_server, marker, "10.00", "Tyres")
    add_expense(page, live_server, marker, "30.00", "Insurance")
    add_expense(page, live_server, marker, "20.00", "Tyres")
    page.goto(live_server + "/")
    box = page.locator("html")
    expect(box).to_have_attribute("data-view", "tiles")           # a phone starts on tiles
    page.click("[data-view-choice=rows]")
    expect(box).to_have_attribute("data-view", "rows")
    assert page.locator("thead").is_visible()
    page.reload()
    expect(box).to_have_attribute("data-view", "rows")            # remembered
    page.click("[data-view-choice=tiles]")
    expect(page.locator("thead")).to_be_hidden()
    page.click("[data-view-choice=rows]")
    amounts = lambda: [t.strip() for t in page.locator(f"tr:has-text('{marker}') td.num:nth-child(4)").all_inner_texts()]
    # Changing a filter swaps the list in place: no reload, and nothing beside the box moves.
    page.evaluate("window.__same = 1")
    spots = lambda: page.evaluate("""[...document.querySelectorAll('.filter select, .view-toggle, .page-head .total')]
        .map(e => { const r = e.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width)]; })""")
    before = spots()
    page.select_option("select[name=sort]", "amount")
    page.wait_for_url(re.compile(r"sort=amount"))
    assert page.evaluate("window.__same") == 1, "the page reloaded"
    assert spots()[:-1] == before[:-1], (before, spots())
    columns = lambda: page.evaluate("[...document.querySelectorAll('thead th')].map(t => Math.round(t.getBoundingClientRect().width))")
    wide = columns()
    page.select_option("select[name=dir]", "asc")
    page.wait_for_url(re.compile(r"dir=asc"))
    assert amounts() == ["$10.00", "$20.00", "$30.00"], amounts()
    # on a phone the table scrolls sideways: sorting from a far column must not snap it back to the left
    # (the Odometer heading is no longer the last column, so bring it into view rather than scrolling to the end)
    page.evaluate("document.querySelector('th a.sort[href*=odometer]').scrollIntoView({inline: 'end', block: 'nearest'})")
    far = page.evaluate("document.querySelector('.table-wrap').scrollLeft")
    assert far > 0, "rows view should scroll sideways on a phone"
    page.click("th a.sort:has-text('Odometer')")
    page.wait_for_url(re.compile(r"sort=odometer"))
    assert page.evaluate("document.querySelector('.table-wrap').scrollLeft") == far, "scroll snapped back"
    page.click("th a.sort:has-text('Amount')")                    # a new column starts largest first
    page.wait_for_url(re.compile(r"sort=amount&dir=desc"))
    assert amounts() == ["$30.00", "$20.00", "$10.00"], amounts()
    # editing and saving, or cancelling, comes back to this category and order
    page.select_option("select[name=category]", label="Tyres")
    page.wait_for_url(re.compile(r"category=\d+"))
    assert columns() == wide, "columns changed width with the rows shown"
    assert page.evaluate("window.__same") == 1
    page.go_back()                                                # the browser's Back steps through the views
    page.wait_for_function("!location.search.includes('category')")
    page.go_forward()
    page.wait_for_url(re.compile(r"category=\d+"))
    back = page.url
    # Back then Forward asks for two lists: the one shown must be the last one asked for, whichever arrived first.
    expect(page.locator("select[name=category] option:checked")).to_have_text("Tyres")
    expect(page.locator(f"tr:has-text('{marker}') a:has-text('Edit')").first).to_have_attribute("href", re.compile(r"category=\d+"))
    page.locator(f"tr:has-text('{marker}') a:has-text('Edit')").first.click()
    page.click("text=Cancel")
    page.wait_for_url(back)
    page.locator(f"tr:has-text('{marker}') a:has-text('Edit')").first.click()
    page.fill("input[name=amount]", "25")
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"category=\d+.*sort=amount.*dir=desc.*msg=updated"))
    expect(page.locator("select[name=category] option:checked")).to_have_text("Tyres")
    page.evaluate("localStorage.clear()")                          # the choice is remembered: don't leave it for other tests


@phone
@pytest.mark.parametrize(("status", "answer", "says", "ends"), [
    pytest.param(200, {"amount": "50.00", "vendor": "Example Tyre Shop"}, "Filled from the invoice: amount, vendor", "done",
                 id="read"),
    pytest.param(400, {"error": "That isn't a PDF."}, "That isn't a PDF.", "failed", id="refused"),
])
def test_reading_a_pdf_shows_it_is_busy_and_holds_save(uploads, page, demo, live_server, status, answer, says, ends):
    """A scan takes seconds to read: until then the hint is a box saying so with the seconds so far, and Save
    waits. Then the box says what was found (or why nothing was), and Save works again."""
    page.problems.expected.append(str(status))
    held = []
    page.route("**/api/prefill", lambda route: held.append(route))     # unanswered until the test answers it
    page.goto(live_server + "/new")
    page.set_input_files("#invoice-file", files=[{"name": "scan.pdf", "mimeType": "application/pdf",
                                                  "buffer": b"%PDF-1.4\n%%EOF\n"}])
    hint, save, form = page.locator("#prefill-hint"), page.locator("#expense-form button.button"), page.locator("#expense-form")
    expect(hint).to_have_class(re.compile(r"\breading\b"))
    expect(hint).to_contain_text("Reading the invoice")
    expect(hint.locator(".elapsed")).to_contain_text("1 s")      # the clock runs
    expect(save).to_be_disabled()
    expect(form).to_have_attribute("aria-busy", "true")
    held[0].fulfill(status=status, json=answer)
    expect(hint).to_contain_text(says)
    expect(hint).to_have_class(re.compile(rf"\b{ends}\b"))
    expect(hint).not_to_have_class(re.compile(r"\breading\b"))
    expect(save).to_be_enabled()
    expect(form).not_to_have_attribute("aria-busy", "true")


@pytest.mark.parametrize(("answer", "says", "marked", "unmarked"), [
    pytest.param({"vendor": "Example Wash Co", "amount": "30.00", "ai_fields": ["amount"], "ai_by": "Gemini"},
                 "Filled from the invoice: vendor. Read by Gemini (marked): amount.", "amount", "vendor", id="some-by-ai"),
    pytest.param({"vendor": "Example Wash Co", "ai_fields": [], "ai_note": "Gemini couldn't help: quota used up."},
                 "Filled from the invoice: vendor. Check them before saving. Gemini couldn't help: quota used up.",
                 None, "vendor", id="ai-refused"),
])
def test_what_an_ai_read_is_named_and_marked_until_edited(uploads, page, demo, live_server, answer, says, marked,
                                                          unmarked):
    """Fields the AI (Settings) filled are named apart from what the rules read, and outlined until edited; when
    it couldn't help, the box says why."""
    page.route("**/api/prefill", lambda route: route.fulfill(json=answer))
    page.goto(live_server + "/new")
    page.set_input_files("#invoice-file", files=[{"name": "scan.pdf", "mimeType": "application/pdf",
                                                  "buffer": b"%PDF-1.4\n%%EOF\n"}])
    expect(page.locator("#prefill-hint")).to_contain_text(says)
    expect(page.locator(f"#expense-form [name={unmarked}]")).not_to_have_class(re.compile(r"\bfrom-ai\b"))
    if marked:
        field = page.locator(f"#expense-form [name={marked}]")
        expect(field).to_have_class(re.compile(r"\bfrom-ai\b"))
        field.fill("31.00")
        expect(field).not_to_have_class(re.compile(r"\bfrom-ai\b"))


def test_pdf_can_be_dropped_on_the_form(uploads, page, demo, live_server):
    """Dropping a PDF onto the invoice box chooses it, as the file button would, and reads it."""
    page.problems.expected.append("400")      # the dropped file is a stub, not a readable invoice: the app says so
    page.goto(live_server + "/new")
    expect(page.locator("#invoice-drop")).to_be_attached()
    expect(page.locator("#invoice-drop-hint")).to_be_visible()
    page.evaluate("""() => {
        const drop = new DataTransfer();
        drop.items.add(new File(["%PDF-1.4\\n%%EOF\\n"], "dropped.pdf", {type: "application/pdf"}));
        document.getElementById("invoice-drop").dispatchEvent(
            new DragEvent("drop", {dataTransfer: drop, bubbles: true, cancelable: true}));
    }""")
    assert page.evaluate("[...document.querySelector('input[name=invoice_file]').files].map(f => f.name)") == ["dropped.pdf"]
    expect(page.locator("#prefill-hint")).not_to_have_text(re.compile("^Choose the PDF"))


def photo_bytes(fmt="JPEG"):
    """A small picture of invented text, as a phone would save it."""
    import io

    from PIL import Image, ImageDraw
    page = Image.new("RGB", (240, 160), "white")
    ImageDraw.Draw(page).text((8, 8), "Example Car Wash  TOTAL $25.00", fill="black")
    out = io.BytesIO()
    page.save(out, fmt)
    return out.getvalue()


@pytest.mark.parametrize(("name", "mime", "fmt"), [
    pytest.param("IMG_0001.jpg", "image/jpeg", "JPEG", id="jpeg"),
    pytest.param("Screenshot.png", "image/png", "PNG", id="png"),
])
def test_a_photo_chosen_on_the_form_is_read_like_a_pdf(uploads, page, demo, live_server, name, mime, fmt):
    """A photo is an invoice too: choosing it sends it for reading, and the hint says what came of it."""
    page.goto(live_server + "/new")
    expect(page.locator("label[for=invoice-file]")).to_have_text("Invoice (PDF or photo)")
    expect(page.locator("#invoice-file")).to_have_attribute("accept", re.compile("image/jpeg"))
    with page.expect_response("**/api/prefill") as sent:
        page.set_input_files("#invoice-file", files=[{"name": name, "mimeType": mime, "buffer": photo_bytes(fmt)}])
    assert sent.value.status == 200, "a photo was refused instead of being read"
    expect(page.locator("#prefill-hint")).not_to_have_text(re.compile("^Choose the PDF"))
    expect(page.locator("#prefill-hint")).not_to_have_class(re.compile(r"\breading\b"))


def test_a_photo_can_be_dropped_on_the_form(uploads, page, demo, live_server):
    """Dropping a photo onto the invoice box chooses it, as it does a PDF; a file of another kind is ignored."""
    page.problems.expected.append("400")      # the dropped file is a stub, not a readable photo: the app says so
    page.goto(live_server + "/new")
    page.evaluate("""() => {
        const drop = new DataTransfer();
        drop.items.add(new File(["x"], "notes.txt", {type: "text/plain"}));
        drop.items.add(new File(["x"], "IMG_0002.HEIC", {type: ""}));
        document.getElementById("invoice-drop").dispatchEvent(
            new DragEvent("drop", {dataTransfer: drop, bubbles: true, cancelable: true}));
    }""")
    assert page.evaluate("[...document.querySelector('input[name=invoice_file]').files].map(f => f.name)") == ["IMG_0002.HEIC"]


def test_large_pdf_is_accepted(page, demo, live_server):
    """Uploads over 500 KB are spooled to a temporary file, and the answer is still the proposed fields."""
    big = b"%PDF-1.4\n" + b"0" * (900 * 1024) + b"\n%%EOF\n"
    resp = page.request.post(live_server + "/api/prefill", headers={"Origin": live_server}, multipart={
        "invoice_file": {"name": "large.pdf", "mimeType": "application/pdf", "buffer": big}})
    assert resp.status == 200, f"HTTP {resp.status}: a large PDF upload crashed the app"
    assert set(resp.json()) >= {"date", "amount", "vendor", "category_id", "odometer_km"}


def service_item_cleanup(page, base, names):
    """Delete the service items a test added (and any an aborted earlier run left)."""
    page.goto(base + "/categories")
    for n in names:
        btn = page.get_by_role("button", name=f"Delete {n}", exact=True)
        if btn.count():
            asked = []
            page.once("dialog", lambda d, asked=asked: (asked.append(d.message), d.accept()))
            btn.click()
            page.wait_for_url(re.compile(r"msg=service_deleted"))
            assert asked and asked[0].startswith(f"Delete {n} "), asked
            page.wait_for_load_state()


@phone
def test_categories_save_together_and_delete_is_a_small_button(page, demo, live_server):
    """One Save for the whole page, and a service item's x stays on its row, on a phone too."""
    page.goto(live_server + "/categories")
    expect(page.get_by_role("button", name="Save", exact=True)).to_have_count(1)
    name, original = "Example test item", page.viewport_size
    page.fill("input[name=name][placeholder='e.g. Spark plugs']", name)
    page.get_by_role("button", name="Add item").click()
    try:
        row = page.locator("li", has=page.locator(f"input[value='{name}']"))
        delete = row.get_by_role("button", name=f"Delete {name}")
        for size in ({"width": 360, "height": 740}, {"width": 1200, "height": 800}):
            page.set_viewport_size(size)
            field, button = row.locator("input[name^=item_name_]").bounding_box(), delete.bounding_box()
            assert abs((field["y"] + field["height"] / 2) - (button["y"] + button["height"] / 2)) < 6, (size, field, button)
            assert button["width"] < 60, button
        row.locator("input[name^=item_name_]").fill(name + " 2")
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.locator(f"input[value='{name} 2']")).to_have_count(1)
    finally:
        page.set_viewport_size(original)
        service_item_cleanup(page, live_server, (name, name + " 2"))
    expect(page.locator(f"input[value^='{name}']")).to_have_count(0)


@phone
def test_notifications_settings(page, demo, live_server):
    """The Notifications section: the address is never shown back, a bad one is refused, and the test button
    says how it went. The address is a closed port on this machine (nothing leaves it), and is removed again."""
    page.problems.expected.append("400")      # the bad address is refused with HTTP 400, which the browser logs
    topic = "example-secret-topic"
    address = f"http://127.0.0.1:9/{topic}"
    page.goto(live_server + "/settings/notifications")
    section = page.locator("form[action$='/settings/notifications']")
    try:
        page.locator("form[action$='/settings/notifications/test'] button").click()
        expect(page.locator("main")).to_contain_text("Save an address first")
        section = page.locator("form[action$='/settings/notifications']")
        section.locator("input[name=notify_server]").fill("ftp://example.invalid")
        section.locator("button:has-text('Save notifications')").click()
        expect(page.locator(".error", has_text="Enter a full address")).to_be_visible()
        section = page.locator("form[action$='/settings/notifications']")
        section.locator("select[name=notify_format]").select_option("json")
        expect(section.locator("input[name=notify_topic]")).to_be_hidden()
        section.locator("input[name=notify_url]").fill(address)
        section.locator("button:has-text('Save notifications')").click()
        expect(page.locator(".notice")).to_contain_text("Notification settings saved")
        html = page.content()
        assert topic not in html, "the saved address was shown back"
        expect(page.locator("form[action$='/settings/notifications'] p", has_text="Sending to")).to_contain_text("127.0.0.1:9")
        assert page.locator("input[name=notify_url]").get_attribute("type") == "text"
        page.locator("form[action$='/settings/notifications/test'] button").click()
        expect(page.locator("form[action$='/settings/notifications/test'] .error")).to_contain_text("could not be reached")
        assert topic not in page.content()
    finally:
        page.goto(live_server + "/settings/notifications")
        section = page.locator("form[action$='/settings/notifications']")
        if section.locator("input[name=notify_clear]").count():
            section.locator("input[name=notify_clear]").check()
            section.locator("button:has-text('Save notifications')").click()
            expect(page.locator(".notice")).to_contain_text("Notification settings saved")
    page.goto(live_server + "/settings/notifications")
    expect(page.locator("input[name=notify_clear]")).to_have_count(0)


@phone
def test_settings_file_name_defaults_can_be_edited(page, demo, live_server):
    """The defaults are real text, so typing adds to them instead of wiping a placeholder. Nothing is saved."""
    page.goto(live_server + "/settings/invoices")
    field = page.locator("input[name=invoice_name_format]")
    default = field.input_value()
    assert default == "%date %category - %vendor", default
    assert page.locator("input[name=invoice_date_format]").input_value() == "yymmdd"
    field.click()
    page.keyboard.press("End")
    page.keyboard.type(" %car")
    assert field.input_value() == default + " %car"


@phone
def test_settings_lists_the_scheduled_jobs(page, demo, live_server):
    """Settings > Scheduled jobs: each built-in job with how often it runs and how its last run went. Read-only."""
    page.goto(live_server + "/settings/jobs")
    section = page.locator("#scheduled-jobs")
    assert page.locator("h1").text_content() == "Scheduled jobs", page.locator("h1").text_content()
    assert section.locator("#jobs-where").inner_text().strip(), "it says where the jobs run"
    names = section.locator("li[data-job]").evaluate_all("els => els.map(e => e.dataset.job)")
    assert names == ["ato_rates", "claims_schedule", "claims_session", "claims_watch", "dashboard", "declarations", "mail", "map_updates", "notifications", "onedrive_folders", "places", "tesla_charging", "tesla_service", "teslamate"], names
    states = section.locator("li[data-job]").evaluate_all("els => els.map(e => e.dataset.state)")
    assert set(states) <= {"never", "ok", "failed", "running"}, states
    assert "every hour" in section.locator('li[data-job="teslamate"]').inner_text()
    assert section.locator("button, input, form").count() == 0


def test_an_upload_that_fails_on_the_way_says_so(uploads, page, demo, live_server):
    """A photo that never reaches the app (a dropped connection) is not "couldn't read the invoice": the hint says the
    file didn't upload, so the person knows to choose it again."""
    page.problems.expected.append("ERR_FAILED")
    page.route("**/api/prefill", lambda route: route.abort())
    page.goto(live_server + "/new")
    page.set_input_files("#invoice-file", files=[{"name": "IMG_0003.jpg", "mimeType": "image/jpeg", "buffer": photo_bytes()}])
    expect(page.locator("#prefill-hint")).to_contain_text("didn't upload")
    expect(page.locator("#prefill-hint")).to_have_class(re.compile(r"\bfailed\b"))
