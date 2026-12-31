"""Cars, leases, the FBT report, cost after tax, aCar and Linkt imports, Tesla and reminders, in a real browser.

Ported from the stack suite (tests/browser/run.py), which needed the live dev stack. These run in-process on a
bare database (or the demo data) with the app served on a local port. What they don't carry over is whatever
needed Grafana (the dashboard panels for kilometre pace, after tax and reminders): that stays in the stack suite.
Every car a test adds is deleted again in a `finally`, and `admin` starts every test from a clean slate too.
"""

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import OWNER, USER_HEADER, Problems, tick_all_wheels
from tests.e2e.test_forms import invoice_folder  # noqa: F401  (a fixture: turns on the invoice folder before the app starts)

NAME = "Example Wagon"


@pytest.fixture()
def phone(browser, playwright, live_server):
    """A page on a phone (Pixel 7: touch, a mobile viewport), held to the same rules as the `page` fixture: a console
    error, an uncaught exception, an HTTP 5xx or a failed request fails the test (`phone.problems.expected` lists the
    ones a test asks for)."""
    context = browser.new_context(**playwright.devices["Pixel 7"], locale="en-AU", timezone_id="Australia/Brisbane",
                                  extra_http_headers={USER_HEADER: OWNER})
    page = context.new_page()
    problems = page.problems = Problems()
    page.on("console", lambda m: problems.add(f"console {m.type}: {m.text} ({m.location.get('url')})") if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.add(f"uncaught exception: {e}"))
    page.on("response", lambda r: problems.add(f"HTTP {r.status} for {r.url}") if r.status >= 500 else None)
    page.on("requestfailed", lambda r: problems.add(f"request failed: {r.url} ({r.failure})") if "ERR_ABORTED" not in str(r.failure) else None)
    yield page
    context.close()
    assert not problems.unexpected(), "the browser reported problems:\n" + "\n".join(problems.unexpected())


def no_sideways_scroll(page, what="a phone"):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), f"sideways scroll on {what}"


def add_car(page, base, name=NAME, **fields):
    """A car added by hand on the Cars page. -> its card."""
    page.goto(base + "/cars")
    if name:
        page.fill("#add-car input[name=name]", name)
    for field, value in fields.items():
        if field == "kind":
            page.select_option("#add-car select[name=kind]", value)
        else:
            page.fill(f"#add-car input[name={field}]", value)
    page.click("#add-car button[type=submit]")
    page.wait_for_url(re.compile(r"msg=car_added"))
    return page.locator(".car", has_text=name or fields.get("make"))


def remove_cars(admin):
    """What a stopped run leaves behind: every car added by hand, with its expenses, lease and reminders."""
    admin.execute("DELETE FROM garagebooks.expense WHERE car_id <> 1")
    admin.execute("DELETE FROM garagebooks.reminder WHERE car_id <> 1")
    admin.execute("DELETE FROM garagebooks.lease WHERE car_id <> 1")
    admin.execute("DELETE FROM garagebooks.car WHERE id <> 1")


def lease_budgets(page, base, on):
    """Settings > Track lease budgets: the yearly budget boxes only exist while it is on."""
    page.goto(base + "/settings")
    box = page.locator("input[name=lease_budgets]")
    if box.is_checked() != on:
        box.set_checked(on)
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=settings"))


def open_add_lease(page, car):
    car.get_by_role("link", name="Lease").click()
    page.click("#add-lease-top")
    expect(page.locator("#lease-form")).to_be_visible()


def fill_basic_lease(page, start, term, financier=None):
    """The least a lease needs, typed in: the end date is worked out from the start and the term."""
    if financier:
        page.locator("#f-financier").fill(financier)
    page.get_by_label("Lease start").fill(start)
    page.get_by_label("Term (months)").fill(str(term))
    page.get_by_label("Paid").select_option("monthly")
    page.get_by_label("Pre-tax part, per pay").fill("100")


def lease_form_pdf(lines):
    """A one-page text PDF with one line of `lines` to a row: what `pdftotext -layout` reads back as the
    label and value lines of a provider's lease form (invented figures)."""
    def esc(t):
        return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = ("BT /F1 11 Tf 14 TL 40 760 Td " + " T* ".join(f"({esc(t)}) Tj" for t in lines) + " ET").encode()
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


LEASE_FORM_LINES = [
    "Mail To: Example Packaging Pty Ltd", "Associate Lease Form", "Section B - Vehicle Details",
    "Nominated Annual", "Kilometres 15,000", "FBT Base Cost $ 61,000", "Eligible EV -",
    "Section D - Lease Details", "Annual Lease Payment $13,000.00",
    "Lease Start Date 01-Jun-25", "Lease End Date 31-May-27", "Instalment Amount (ex GST) $ 500.00"]
LEASE_FORM_FILE = {"name": "lease-form.pdf", "mimeType": "application/pdf", "buffer": lease_form_pdf(LEASE_FORM_LINES)}


def this_income_year():
    today = date.today()
    return today.year if today.month >= 7 else today.year - 1


# ---- Tesla and the cars page ------------------------------------------------------------------------------------

def test_tesla_page(phone, live_server):
    """The Tesla invoices page: reachable from the Settings sidebar, and it says how to turn Tesla on (or asks for the app's details)."""
    page = phone
    page.goto(live_server + "/")
    page.get_by_role("button", name="Menu").click()      # the page is phone-sized here
    page.locator("header").get_by_role("link", name="Settings", exact=True).click()
    page.get_by_role("button", name="Settings: General").click()      # the sidebar is folded on a phone
    page.locator(".settings-nav").get_by_role("link", name="Tesla invoices and service history").click()
    page.wait_for_url(re.compile(re.escape(live_server + "/tesla") + r"(\?.*)?$"))
    assert page.locator("h1").text_content() == "Tesla invoices and service history", page.locator("h1").text_content()
    text = page.locator("main").inner_text()
    assert "GARAGEBOOKS_ENCRYPTION_KEY" in text or "Client ID" in text, text


@pytest.mark.teslamate
def test_cars_page_lists_the_teslamate_cars(page, live_server):
    """TeslaMate's cars are in the app's own car list."""
    page.goto(live_server + "/cars")
    expect(page.locator("#teslamate-status")).to_have_attribute("data-state", "ok")
    expect(page.locator(".car small", has_text="from TeslaMate").first).to_be_visible()


@pytest.mark.no_teslamate
def test_cars_page_says_there_is_no_teslamate(page, live_server):
    """With no TeslaMate the page says so, and every car is one added by hand."""
    page.goto(live_server + "/cars")
    expect(page.locator("#teslamate-status")).not_to_have_attribute("data-state", "ok")
    expect(page.locator(".car small", has_text="from TeslaMate")).to_have_count(0)
    expect(page.locator(".car small", has_text="added by hand").first).to_be_visible()


def test_cars_page(phone, live_server, admin):
    """One can be added by hand, given an odometer reading from an expense, sold, and deleted again. The name is
    optional (the make and model name it)."""
    page = phone
    try:
        car = add_car(page, live_server, NAME, kind="ICE", make="Example")
        expect(car).to_contain_text("added by hand")
        expect(car.locator(".car-odometer")).to_contain_text("not recorded")
        page.goto(live_server + "/new")                                   # an odometer reading now comes from an expense
        page.select_option("select[name=car_id]", label=NAME)
        page.wait_for_load_state("networkidle")                           # the odometer fills itself in on choosing a car
        expect(page.locator("select[name=category_id] option", has_text="Charging")).to_be_disabled()   # a petrol car doesn't plug in
        expect(page.locator("select[name=category_id] option", has_text="Fuel")).to_be_enabled()
        page.select_option("select[name=category_id]", label="Tyres")
        tick_all_wheels(page)
        page.fill("input[name=amount]", "50")
        page.fill("input[name=vendor]", NAME)
        page.fill("input[name=odometer_km]", "12,345")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"))
        page.goto(live_server + "/cars")
        car = page.locator(".car", has_text=NAME)
        expect(car.locator(".car-odometer")).to_contain_text("12,345 km")
        no_sideways_scroll(page)
        expect(page.locator("summary", has_text="Odometer readings")).to_have_count(0)   # the readings section is gone
        car.locator("summary", has_text="Sold this car?").click()         # sell it: marked sold, then un-sold
        car.locator(".car-sale input[name=date]").fill("2020-01-02")
        car.locator(".car-sale input[name=price]").fill("-1")
        page.problems.expected.append("400")                             # a refused form is answered with HTTP 400
        car.get_by_role("button", name="Save sale").click()
        expect(page.locator(".car", has_text=NAME).locator(".error", has_text="negative")).to_be_visible()
        car = page.locator(".car", has_text=NAME)
        car.locator(".car-sale input[name=price]").fill("$7,500")
        car.locator(".car-sale input[name=km]").fill("")                 # a car without TeslaMate needs its final odometer
        car.get_by_role("button", name="Save sale").click()
        expect(page.locator(".car", has_text=NAME).locator(".error").first).to_be_visible()
        car = page.locator(".car", has_text=NAME)
        car.locator(".car-sale input[name=km]").fill("13,000")
        car.get_by_role("button", name="Save sale").click()
        page.wait_for_url(re.compile(r"msg=car_sold"))
        car = page.locator(".car", has_text=NAME)
        expect(car.locator(".car-sold")).to_contain_text("Sold 02 Jan 2020 for $7,500.00")
        expect(car.locator(".car-sold")).to_contain_text("13,000 km")
        page.goto(live_server + "/new")
        assert NAME + " (sold)" in page.locator("select[name=car_id]").inner_text()
        page.goto(live_server + "/cars")
        car = page.locator(".car", has_text=NAME)
        car.locator("summary", has_text="Sale").click()
        car.get_by_role("button", name="Clear sale").click()
        page.wait_for_url(re.compile(r"msg=car_unsold"))
        expect(page.locator(".car", has_text=NAME).locator(".car-sold")).to_have_count(0)
        # A car with expenses can't be deleted: the expense goes first, then the car.
        page.goto(live_server + "/")
        page.locator(f"tr:has-text('{NAME}') a:has-text('Edit')").first.click()
        page.once("dialog", lambda d: d.accept())
        page.click("button.danger")
        page.wait_for_url(re.compile(r"msg=deleted"))
        page.goto(live_server + "/cars")
        car = page.locator(".car", has_text=NAME)
        car.locator("summary", has_text="Edit").click()
        page.once("dialog", lambda d: d.accept())
        car.get_by_role("button", name="Delete car").click()
        page.wait_for_url(re.compile(r"msg=car_deleted"))
        expect(page.locator(".car", has_text=NAME)).to_have_count(0)
    finally:
        remove_cars(admin)


def test_car_without_a_name(phone, live_server, admin):
    """A car added with only a make and a model is listed as "Make Model"; a purchase price and date typed
    into its Edit form show on the card as "Bought ... for ..."."""
    page = phone
    try:
        page.goto(live_server + "/cars")
        page.fill("#add-car input[name=make]", "Example")
        page.fill("#add-car input[name=model]", "Model Q")
        assert page.input_value("#add-car input[name=name]") == ""
        page.click("#add-car button[type=submit]")
        page.wait_for_url(re.compile(r"msg=car_added"))
        car = page.locator(".car", has_text="Example Model Q")
        expect(car.locator("h2")).to_contain_text("Example Model Q")
        expect(car.locator(".car-bought")).to_have_count(0)
        car.locator("summary", has_text="Edit").click()
        car.locator("input[name=purchase_price]").fill("$41,234.56")
        car.locator("input[name=purchase_date]").fill("2024-05-06")
        car.locator("input[name=purchase_km]").fill("10")
        car.get_by_role("button", name="Save car").click()
        page.wait_for_url(re.compile(r"msg=car_saved"))
        car = page.locator(".car", has_text="Example Model Q")
        expect(car.locator(".car-bought")).to_contain_text("Bought 06 May 2024 for $41,234.56")
        expect(car.locator("h2")).to_contain_text("Example Model Q")
        # The purchase is an expense of its own, so the list has it.
        page.goto(live_server + "/")
        expect(page.locator("tbody tr", has_text="41,234.56").first).to_be_visible()
    finally:
        remove_cars(admin)


# ---- leases -----------------------------------------------------------------------------------------------------

def test_lease_page(phone, live_server, admin):
    """A lease for a car added by hand: enter it from a statement, see the figures worked out, edit it,
    delete it. The car is deleted at the end, which takes anything left with it."""
    page = phone
    today = date.today()
    try:
        lease_budgets(page, live_server, True)       # the budget boxes this test fills only exist with the setting on
        car = add_car(page, live_server)
        car.get_by_role("link", name="Lease").click()
        expect(page.locator("#no-lease")).to_be_visible()
        page.click("#add-lease-top")
        expect(page.locator("#f-start_date")).to_have_value("")        # not pre-filled any more
        expect(page.locator("#lease-budgets")).to_be_visible()          # the setting is on
        page.locator("#f-financier").fill("Example Finance")
        page.get_by_label("Lease start").fill((today - timedelta(days=30)).isoformat())
        page.locator("#f-end_date").fill((today + timedelta(days=1065)).isoformat())
        page.get_by_label("Term (months)").fill("36")
        page.get_by_label("Car's cost or financed amount").fill("60000")
        page.get_by_label("Residual percentage of cost").fill("46.875")
        page.get_by_label("Paid").select_option("fortnightly")
        page.get_by_label("Pre-tax part, per pay").fill("300")
        page.get_by_label("Post-tax part, per pay").fill("20")
        page.get_by_label("Provider's admin fee, per pay").fill("-5")
        page.problems.expected.append("400")                              # a refused form is answered with HTTP 400
        page.get_by_role("button", name="Add lease").click()
        expect(page.locator("#e-admin_fee")).to_contain_text("negative")         # the error is beside the field...
        assert page.locator("#f-financier").input_value() == "Example Finance"    # ...and nothing typed is lost
        page.get_by_label("Provider's admin fee, per pay").fill("5")
        page.get_by_label("Pre-tax part, per pay").fill("300")
        page.get_by_label("Tyres").fill("400")
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        body = page.inner_text("body")
        for shown in ("Example Finance", "$326.82", "$8,497.32", "$28,125.00", "46.875%", "not tax advice"):
            assert shown in body, f"{shown!r} is not on the lease page"
        assert re.search(r"10(64|65|66) days remaining", body), "days remaining is not shown"   # the app's date is Brisbane's
        expect(page.locator("[id^=residual-check]")).to_contain_text("meets it")
        no_sideways_scroll(page)
        page.get_by_role("link", name="Edit").click()
        page.locator("#f-financier").fill("Another Finance")
        page.get_by_role("button", name="Save lease").click()
        page.wait_for_url(re.compile(r"msg=lease_saved"))
        expect(page.locator(".lease")).to_contain_text("Another Finance")
        page.once("dialog", lambda d: d.dismiss())                                # asked first: No keeps it
        page.get_by_role("button", name="Delete").click()
        expect(page.locator(".lease")).to_contain_text("Another Finance")
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Delete").click()
        page.wait_for_url(re.compile(r"msg=lease_deleted"))
        expect(page.locator("#no-lease")).to_be_visible()
        page.goto(live_server + "/cars")
        car = page.locator(".car", has_text=NAME)
        car.locator("summary", has_text="Edit").click()
        page.once("dialog", lambda d: d.accept())
        car.get_by_role("button", name="Delete car").click()
        page.wait_for_url(re.compile(r"msg=car_deleted"))
    finally:
        remove_cars(admin)
        admin.execute("UPDATE garagebooks.setting SET lease_budgets = false")


def test_lease_associate(phone, live_server, admin):
    """Associate lease: the financier and residual boxes go, the end follows the start and the term, a lease
    saves with no financier, and the page says what it is. Also the layout of the Add a lease page."""
    page = phone
    try:
        open_add_lease(page, add_car(page, live_server))
        form = page.locator("#lease-form")
        assert form.locator("legend").count() == 0, "a legend is left inside the lease form"
        cards = form.locator("section.card")
        assert cards.count() >= 5
        for i in range(cards.count()):
            expect(cards.nth(i).locator("h2.card-title")).to_be_visible()
        expect(page.locator("#lease-budgets")).to_have_count(0)                  # budgets are off unless the setting is
        expect(page.locator("#f-financier")).to_be_visible()
        expect(page.locator("#f-residual_percent")).to_be_visible()
        page.locator("#f-associate_lease").check()
        expect(page.locator("#f-financier")).to_be_hidden()
        expect(page.locator("#f-residual_amount")).to_be_hidden()
        expect(page.locator("#f-residual_percent")).to_be_hidden()
        page.locator("#f-associate_lease").uncheck()
        expect(page.locator("#f-financier")).to_be_visible()
        page.locator("#f-associate_lease").check()
        fill_basic_lease(page, "2025-06-15", 24)
        expect(page.locator("#f-end_date")).to_have_value("2027-06-14")            # the day before the same date two years on
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        expect(page.locator(".lease .associate")).to_have_text("Associate lease")
        assert page.locator(".lease dt", has_text="Financier").count() == 0
        assert page.locator(".lease dt", has_text="Residual").count() == 0
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the lease page scrolls sideways on a phone"
        # Edit: the box is ticked and the financier stays hidden.
        page.get_by_role("link", name="Edit").first.click()
        expect(page.locator("#f-associate_lease")).to_be_checked()
        expect(page.locator("#f-financier")).to_be_hidden()
    finally:
        remove_cars(admin)


def test_associate_lease_setup_fee_and_tax_return_depreciation(phone, live_server, admin):
    """An associate lease with a setup fee: the FBT year report lists it, and the depreciation from the tax return
    replaces the calculated one (and a blank amount puts the calculation back)."""
    page = phone
    try:
        open_add_lease(page, add_car(page, live_server))
        page.locator("#f-associate_lease").check()
        fill_basic_lease(page, "2025-08-15", 36)
        page.locator("#f-depreciation_value").fill("40000")
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        page.get_by_role("link", name="Setup fees").click()
        form = page.locator("form[action$='/setup-fees']")
        form.locator("input[name=fee_date]").fill("2025-08-10")
        form.locator("input[name=amount]").fill("350")
        form.locator("input[name=lease_id]").first.check()
        form.get_by_role("button", name="Add").click()
        page.wait_for_url(re.compile(r"msg=setup_fee_saved"))
        page.go_back()
        page.go_back()
        page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
        page.goto(re.sub(r"\?.*", "", page.url) + "?year=2026")
        row = page.locator("#fbt-associate tr[data-income-year='2025']")
        expect(row).to_contain_text("$350.00")                                     # the setup fee, in the year it was paid
        page.locator("#fbt-associate summary").click()
        form = page.locator("#fbt-associate form[data-depreciation-year='2025']")
        form.locator("input[name=amount]").fill("1234.50")
        form.get_by_role("button", name="Save").click()
        page.wait_for_url(re.compile(r"msg=depreciation_saved"))
        expect(page.locator("#fbt-associate tr[data-income-year='2025']")).to_contain_text("$1,234.50")
        expect(page.locator("#fbt-associate tr[data-income-year='2025']")).to_contain_text("tax return")
        page.locator("#fbt-associate summary").click()
        page.locator("#fbt-associate form[data-depreciation-year='2025'] input[name=amount]").fill("")
        page.locator("#fbt-associate form[data-depreciation-year='2025']").get_by_role("button", name="Save").click()
        page.wait_for_url(re.compile(r"msg=depreciation_saved"))
        expect(page.locator("#fbt-associate tr[data-income-year='2025']")).not_to_contain_text("tax return")
    finally:
        remove_cars(admin)


def test_lease_form_import(invoice_folder, phone, live_server, admin):  # noqa: F811 - the fixture, asked for first
    """A lease form PDF chosen on the Add a lease page fills the boxes; with an invoice folder, the form and
    an agreement are kept and linked on the lease page."""
    page = phone
    (invoice_folder / "Cars" / NAME).mkdir(parents=True)
    origin = {"Origin": live_server}
    try:
        car = add_car(page, live_server)
        car_id = car.get_attribute("id").removeprefix("car-")
        chosen = page.request.post(f"{live_server}/local/folders/{car_id}", headers=origin, form={"folder_id": f"/Cars/{NAME}"})
        assert chosen.ok, f"couldn't choose the car's folder: HTTP {chosen.status}"
        page.goto(live_server + "/cars")
        open_add_lease(page, page.locator(".car", has_text=NAME))
        # What the app reads from the PDF, before looking at the page.
        read = page.request.post(live_server + "/api/lease-prefill", headers=origin, multipart={"form_file": LEASE_FORM_FILE})
        assert read.ok, f"/api/lease-prefill: HTTP {read.status}"
        fields = read.json()["fields"]
        assert fields.get("start_date") == "2025-06-01" and fields.get("term_months") == "24", fields
        page.set_input_files("#f-form_file", LEASE_FORM_FILE)
        expect(page.locator("#lease-form [data-lease-document=form] [data-doc-hint]")).to_contain_text("Filled from the lease form")
        expect(page.locator("#f-start_date")).to_have_value("2025-06-01")
        expect(page.locator("#f-end_date")).to_have_value("2027-05-31")
        expect(page.locator("#f-term_months")).to_have_value("24")
        expect(page.locator("#f-pay_frequency")).to_have_value("fortnightly")
        expect(page.locator("#f-pretax_payment")).to_have_value("500.00")
        expect(page.locator("#f-fbt_base_value")).to_have_value("61000.00")
        expect(page.locator("#f-package_name")).to_have_value("Example Packaging")
        expect(page.locator("#f-estimated_km_per_year")).to_have_value("15000")
        expect(page.locator("#f-associate_lease")).to_be_checked()               # the form is an associate lease form
        expect(page.locator("#f-financier")).to_be_hidden()
        page.set_input_files("#f-agreement_file", {"name": "lease-agreement.pdf", "mimeType": "application/pdf",
                                                   "buffer": lease_form_pdf(["Example lease agreement"])})
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        docs = page.locator(".lease-documents")
        expect(docs.locator("li[data-document=form] a")).to_be_visible()
        expect(docs.locator("li[data-document=agreement] a")).to_be_visible()
        for doc in ("form", "agreement"):
            href = docs.locator(f"li[data-document={doc}] a").get_attribute("href")
            resp = page.request.get(live_server + href)
            assert resp.status == 200 and resp.headers["content-type"] == "application/pdf", f"{doc}: HTTP {resp.status}"
    finally:
        remove_cars(admin)


def test_lease_periods(phone, live_server, admin):
    """Two lease periods on one car, one after the other: the one that isn't current is folded away under
    "Other lease periods"."""
    page = phone
    try:
        open_add_lease(page, add_car(page, live_server))
        fill_basic_lease(page, "2023-03-15", 24, financier="Example Finance")
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        page.click("#add-lease-top")
        fill_basic_lease(page, "2025-06-01", 24, financier="Second Finance")
        page.get_by_role("button", name="Add lease").click()
        page.wait_for_url(re.compile(r"msg=lease_added"))
        expect(page.locator("section.lease")).to_have_count(2)
        expect(page.locator("h2.lease-others")).to_have_text("Other lease periods")
        period = page.locator("details.lease-period")
        expect(period).to_have_count(1)
        assert period.get_attribute("open") is None, "the other period should be folded"
        expect(period.locator("summary")).to_contain_text("15 Mar 2023 to 14 Mar 2025")
        expect(page.locator("#lease-form")).to_have_count(0)
        expect(page.locator(".lease").first).to_contain_text("Second Finance")      # the current one is on show
        expect(period.locator(".lease")).to_be_hidden()
        period.locator("summary").click()
        expect(period.locator(".lease")).to_be_visible()
        expect(period.locator(".lease")).to_contain_text("Example Finance")
        no_sideways_scroll(page)
    finally:
        remove_cars(admin)


# ---- the FBT report and cost after tax --------------------------------------------------------------------------

def add_report_lease(page, today, extra=None):
    """A fortnightly lease from 60 days ago on the car whose lease page is open, with the FBT base value typed in."""
    page.click("#add-lease-top")
    page.locator("#f-financier").fill("Example Finance")
    page.get_by_label("Lease start").fill((today - timedelta(days=60)).isoformat())
    page.locator("#f-end_date").fill((today + timedelta(days=1035)).isoformat())
    page.get_by_label("Term (months)").fill("36")
    page.get_by_label("Paid").select_option("fortnightly")
    page.get_by_label("Pre-tax part, per pay").fill("300")
    page.get_by_label("Post-tax part, per pay").fill("20")
    page.get_by_label("FBT base value").fill("62000")
    for field in (extra or []):
        field()
    page.get_by_role("button", name="Add lease").click()
    page.wait_for_url(re.compile(r"msg=lease_added"))


def add_expense(page, base, category, amount, **more):
    page.goto(base + "/new")
    page.select_option("select[name=car_id]", label=NAME)
    page.select_option("select[name=category_id]", label=category)
    page.fill("input[name=amount]", amount)
    page.fill("input[name=vendor]", NAME)
    for name, value in more.items():
        page.fill(f"input[name={name}]", value)
    tick_all_wheels(page)


def test_fbt_report(phone, live_server, admin):
    """The per-FBT-year report for a car added by hand, with a lease and one expense: the current FBT year,
    the taxable value, the pool the expense falls in, and the year links. The car is deleted at the end."""
    page = phone
    today = date.today()
    try:
        add_car(page, live_server).get_by_role("link", name="Lease").click()
        expect(page.locator("#no-lease")).to_be_visible()
        page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
        expect(page.locator("#fbt-nolease")).to_be_visible()          # no lease yet: a helpful message, not an error
        page.go_back()
        add_report_lease(page, today, [lambda: page.locator("#f-estimated_km_per_year").fill("15000")])
        expect(page.locator("#lease-km-pace")).to_contain_text("not known")       # no odometer reading yet: not 0
        add_expense(page, live_server, "Insurance", "321.00")        # an expense in the Insurance pool, today
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"))
        page.goto(live_server + "/cars")
        page.locator(".car", has_text=NAME).get_by_role("link", name="Lease").click()
        page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
        year = today.year if today.month >= 4 else today.year - 1
        expect(page.locator("#fbt-year")).to_have_text(f"FBT {year}–{(year + 1) % 100:02d}")
        body = page.inner_text("body")
        for shown in ("Taxable value", "Contribution required", "Expected by the end of the year", "$321.00",
                      "not tax advice", "Running costs"):
            assert shown in body, f"{shown!r} is not on the FBT report"
        expect(page.locator("#fbt-pools")).to_have_count(0)                  # budgets are off: costs by category only
        expect(page.locator("#fbt-categories tr", has_text="Insurance")).to_contain_text("$321.00")
        expect(page.locator("#purchases")).to_contain_text("No purchases")
        expect(page.locator("#pool-total")).to_contain_text("$321.00")
        no_sideways_scroll(page)
        km_pace(page, live_server, today)
        page.goto(f"{page.url}?year={year - 3}")                        # a year before the lease: nothing held, still a page
        expect(page.locator("#fbt-notheld")).to_be_visible()
        assert page.get_by_role("link", name=re.compile(r"FBT \d{4}–\d\d →")).count() == 1, "no link on to a year with data"
    finally:
        remove_cars(admin)


def km_pace(page, base, today):
    """On the FBT report of the car test_fbt_report made (lease from 60 days ago, 15,000 km a year): with no reading
    at the start the figures that need one say not known; a Purchase expense the day before the lease, with an
    odometer, gives the start reading, and the figures follow. Then the lease page's short version."""
    report = page.url
    section = page.locator("#km-pace")
    expect(section).to_be_visible()
    expect(section.locator('[data-figure="expected"]')).to_contain_text("km")
    expect(section.locator('[data-figure="start-odometer"]')).to_contain_text("not known")
    expect(section.locator('[data-figure="driven"]')).to_contain_text("not known")
    add_expense(page, base, "Initial purchase", "1.00", odometer_km="10000", date=(today - timedelta(days=61)).isoformat())
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(report)
    expect(section.locator('[data-figure="start-odometer"]')).to_have_text("10,000 km")
    expect(section.locator('[data-figure="driven"]')).to_have_text("0 km")
    assert "not known" not in section.inner_text(), "a kilometre pace figure is still not known"
    no_sideways_scroll(page)
    page.goto(report.split("/fbt")[0] + "/lease")
    expect(page.locator("#lease-km-pace")).to_contain_text("0 km driven so far")
    page.goto(report)                    # back where the caller was


def set_tax_year(page, base, bracket, medicare="not_exempt"):
    """Settings > Cost after tax: this income year's bracket (by its first dollar) and Medicare levy status."""
    year = this_income_year()
    page.goto(base + "/settings/tax")
    page.locator(f"select[name=tax_employee_{year}_bracket]").select_option(bracket)
    page.locator(f"select[name=tax_employee_{year}_medicare]").select_option(medicare)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=settings"))


def test_cost_after_tax(phone, live_server, admin):
    """This income year's tax bracket in Settings, "Paid from" on the form, the after-tax figure in the list and the
    After tax part of the FBT year report. The car (and its expense) is deleted, and the year's choice cleared, at
    the end. (The Grafana panels are the stack suite's.)"""
    page = phone
    today = date.today()
    year = this_income_year()
    try:
        set_tax_year(page, live_server, "45001")                 # $45,001 - $135,000 (30%), not exempt: 32%
        assert page.input_value(f"select[name=tax_employee_{year}_bracket]") == "45001", "the bracket wasn't kept"
        expect(page.locator("#tax-years")).to_contain_text("$45,001 – $135,000 (30%)")
        expect(page.locator("#ev-rates")).to_contain_text("FBT 2026–27")        # the ATO's rates are listed, as data
        expect(page.locator("#ev-rates input")).to_have_count(0)                # and not edited here
        add_car(page, live_server).get_by_role("link", name="Lease").click()
        add_report_lease(page, today)
        page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
        page.select_option("#charging select[name=method]", label="Cents per km")   # the car is battery electric
        page.click("button:has-text('Save claim method')")
        expect(page.locator("#charging-method")).to_have_text("cents per km")
        page.goto(live_server + "/new")
        page.select_option("select[name=car_id]", label=NAME)
        expect(page.locator("#paid-from-field")).to_have_count(0)              # every expense in a lease is packaged: no choice
        page.select_option("select[name=category_id]", label="Insurance")
        page.fill("input[name=amount]", "1100.00")
        page.fill("input[name=vendor]", NAME)
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"))
        row = page.locator("tr", has_text=NAME)
        expect(row.locator("small.after-tax")).to_contain_text("$680.00 after tax")
        expect(page.locator("#after-tax-total")).to_contain_text("after tax")
        page.goto(live_server + "/cars")
        page.locator(".car", has_text=NAME).get_by_role("link", name="Lease").click()
        page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
        after = page.locator("#fbt-after-tax")
        expect(after.locator("#fbt-after-tax-running")).to_contain_text("$680.00")
        expect(after.locator("#fbt-reimbursement")).to_contain_text("Not known")     # no odometer: never counted as nothing
        expect(after.locator("#fbt-after-tax-total")).to_contain_text("unavailable")
        no_sideways_scroll(page)
    finally:
        remove_cars(admin)
        admin.execute("TRUNCATE garagebooks.tax_choice")


# ---- aCar import ------------------------------------------------------------------------------------------------

ACAR_CSV = (
    '﻿Metadata\n"Date Format","Time Format"\n"d/M/yyyy","HH:mm"\n\n\nVehicles\n"Name","Make","Model","Year"\n'
    '"Example","Example","Hatch","2020"\n\n\nFill-Up Records\n'
    '"Vehicle","Date","Time","Odometer Reading","Distance Unit","Volume","Volume Unit","Price per Unit","Total Cost",'
    '"Partial Fill-Up?"\n"Example","1/3/2026","08:00","19,400","km","40.000","L","$2.000","$80.00","Yes"\n\n\nEvent Records\n'
    '"Vehicle","Date","Time","Odometer Reading","Distance Unit","Type","Sub Types","Total Cost","Payment","Place Name","Notes"\n'
    '"Example","19/2/2026","14:10","19,281","km","Service","Engine Oil, Inspection","$429.30","","Example Garage",""\n'
    '"Example","1/6/2026","23:59","20,500","km","Sold","","$2,500.00","","",""\n')


def test_acar_import_layout(page, live_server):
    """A car with many service items, on a phone that chose Rows for the expense list and on a desktop:
    the ticks wrap, the form stays inside the screen, and on a phone each cost is a card whose fields
    are as wide as it is. Nothing is saved."""
    items = ", ".join(f"Example Part {n}" for n in range(1, 19))
    csv = ACAR_CSV.replace('"Engine Oil, Inspection"', f'"{items}"')

    def preview(tab):
        tab.goto(live_server + "/import/acar")
        tab.select_option("select[name=car_id]", value="new")
        tab.set_input_files("input[name=file]", {"name": "aCar-records.csv", "mimeType": "text/csv", "buffer": csv.encode()})
        tab.click("button[type=submit]")
        expect(tab.locator("tr#row-0 [data-service-fields]")).to_be_visible()

    def width(tab, selector):
        return tab.locator(selector).first.bounding_box()["width"]

    page.goto(live_server + "/")
    page.evaluate("localStorage.setItem('expenses-view', 'rows')")
    page.set_viewport_size({"width": 360, "height": 780})
    preview(page)
    # The fill-up's litres, price and partial tick came across, and fit the card.
    tab_fuel = page.locator("tr#row-1 [data-fuel-fields]")
    expect(tab_fuel).to_be_visible()
    assert (page.input_value("input[name=litres_1]"), page.input_value("input[name=unit_price_1]")) == ("40.00", "2.000")
    expect(page.locator("input[name=partial_1]")).to_be_checked()
    assert tab_fuel.bounding_box()["width"] <= 360
    # Another cost shows them only while its category records litres; a figure keeps them in view.
    other = page.locator("tr#row-0 [data-fuel-fields]")
    expect(other).to_be_hidden()
    page.select_option("select[name=category_id_0]", label="Fuel")
    expect(other).to_be_visible()
    page.select_option("select[name=category_id_0]", label="Service")
    expect(other).to_be_hidden()
    page.select_option("select[name=category_id_1]", label="Tyres")
    expect(tab_fuel).to_be_visible()
    table = width(page, "table.import-table")
    assert table <= 360, f"on a phone the table is {table}px wide"
    for field in ("select[name=category_id_0]", "input[name=vendor_0]", "input[name=amount_0]", "tr#row-0 .file"):
        assert width(page, field) <= 360, field
    for field in ("select[name=category_id_0]", "input[name=vendor_0]", "tr#row-0 .file"):
        assert width(page, field) >= 260, f"{field} is squeezed to {width(page, field)}px"
    assert page.evaluate("localStorage.getItem('expenses-view')") == "rows"      # the list's choice is kept

    page.set_viewport_size({"width": 1280, "height": 900})
    preview(page)
    table, wrap = width(page, "table.import-table"), width(page, ".import .table-wrap")
    assert table <= wrap + 1, f"on a desktop the table is {table}px in {wrap}px"
    assert width(page, "tr#row-0 .file") >= 120, "the What column is squeezed"


def test_acar_import_preview(phone, live_server, admin):
    """Upload an aCar CSV: the preview shows the costs and the sale, and nothing is saved."""
    page = phone
    page.goto(live_server + "/import/acar")
    page.select_option("select[name=car_id]", index=2)      # after "Choose a car…" and "Create a new car from this file"
    # The file box works as the Add page's does: its hint appears, and a file dropped on it is the one chosen.
    expect(page.locator("#acar-drop-hint")).to_have_text("You can also drop the CSV file onto this box.")
    page.evaluate("""(csv) => {
        const box = document.getElementById("acar-drop");
        const data = new DataTransfer();
        data.items.add(new File([csv], "aCar-records.csv", {type: "text/csv"}));
        box.dispatchEvent(new DragEvent("drop", {dataTransfer: data, bubbles: true, cancelable: true}));
    }""", ACAR_CSV)
    assert page.evaluate("document.querySelector('input[name=file]').files[0].name") == "aCar-records.csv"
    page.click("button[type=submit]")
    expect(page.locator("table.import-table tbody tr")).to_have_count(3)
    assert "Sale of the car" in page.inner_text("table.import-table")
    no_sideways_scroll(page)
    # The service items sit under the category, not beside it, and what doesn't suit the car stays hidden.
    cell = page.locator("tr#row-0 td[data-label=Category]")
    under, above = cell.locator("[data-service-fields]").bounding_box(), cell.locator("select[name^=category_id_]").bounding_box()
    assert under["y"] >= above["y"] + above["height"] and above["height"] < 60, (above, under)
    assert page.evaluate("""[...document.querySelectorAll('.service-items label[hidden]')]
        .every((label) => label.offsetParent === null && label.parentElement.offsetParent === null)""")  # no empty gap left

    # A category made from a row's own list: saved, chosen on that row and offered on the others, nothing lost.
    # The two requests are answered here, so this test makes no real category.
    def made(name, ident):
        return {"id": ident, "name": name, "applies": "all", "period": False, "service": False, "gstfree": False, "purchase": False}
    page.route("**/api/categories", lambda route: route.fulfill(status=201, json=made("Example new category", 32001)))
    page.route("**/api/import-lists", lambda route: route.fulfill(json={
        "categories": [made("Example elsewhere", 32002)], "service_items": []}))
    first = page.locator("table.import-table tbody tr").first
    first.locator("input[name^=vendor_]").fill("Typed before adding")
    first.locator("select[name^=category_id_]").select_option(value="__new__")
    expect(page.locator("#category-dialog")).to_be_visible()
    page.fill("#category-dialog input[name=name]", "Example new category")
    page.click("#category-dialog button[type=submit]")
    expect(page.locator("#category-dialog")).to_be_hidden()
    expect(first.locator("select[name^=category_id_] option:checked")).to_have_text("Example new category")
    assert first.locator("input[name^=vendor_]").input_value() == "Typed before adding"
    # One made elsewhere turns up when the page comes back into view.
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(first.locator("select[name^=category_id_] option", has_text="Example elsewhere")).to_have_count(1)

    # A wrong row: the page comes back at the list of errors, whose link goes to the row. Nothing is saved.
    first.locator("input[name^=include_]").check()
    first.locator("input[name^=amount_]").fill("abc")
    page.problems.expected.append("400")                  # a refused form is answered with HTTP 400
    page.get_by_role("button", name=re.compile("^Import")).click()
    expect(page.locator("#error-summary")).to_be_focused()
    page.locator("#error-summary a").first.click()
    expect(page.locator("tr#row-0")).to_be_in_viewport()

    page.unroute("**/api/categories")
    page.unroute("**/api/import-lists")

    page.goto(live_server + "/import/acar")                     # and again, making the car from the file
    page.select_option("select[name=car_id]", value="new")
    page.set_input_files("input[name=file]", {"name": "aCar-records.csv", "mimeType": "text/csv", "buffer": ACAR_CSV.encode()})
    page.click("button[type=submit]")
    expect(page.locator("#new-car input[name=car_name]")).to_have_value("Example")
    expect(page.locator("#new-car input[name=car_make]")).to_have_value("Example")
    page.goto(live_server + "/")
    assert page.locator("tbody tr", has_text="Example Garage").count() == 0
    page.goto(live_server + "/cars")
    assert page.locator(".car", has_text="Hatch").count() == 0      # previewing made no car
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 0


# ---- Linkt import -----------------------------------------------------------------------------------------------

LINKT_CSV = (
    '"Start Date","End Date","Type","Details","LPN","Tag number","Fleet ID","Vehicle class","Amount"\n'
    '"10/03/2026 00:17","","Payments","Direct Debit","","","","","10"\n'
    '"09/03/2026 13:00","09/03/2026 13:00","Trips","Example Motorway  \t  Northgate West","","10000000001","","Car","-3.75"\n'
    '"09/03/2026 12:50","09/03/2026 12:50","Trips","Example Motorway  \t  Southgate West","","10000000001","","Car","-2.25"\n')


def test_linkt_import(phone, live_server, admin):
    """Upload a Linkt history on a phone with two cars owned: the page asks which car the tag is, then lists the tolls
    (the payment is left out). One is unticked, and importing saves the other for that car in a Tolls category made for
    it, then says so and remembers the tag."""
    page = phone
    try:
        admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE')")
        page.goto(live_server + "/import/linkt")
        expect(page.locator("#linkt-drop-hint")).to_have_text("You can also drop the CSV file onto this box.")
        page.set_input_files("input[name=file]", {"name": "History.csv", "mimeType": "text/csv", "buffer": LINKT_CSV.encode()})
        page.click("button[type=submit]")
        expect(page.locator("main h1")).to_have_text("Which car?")
        no_sideways_scroll(page)
        page.select_option("select[name=answer_0]", label="Second car")
        page.get_by_role("button", name="Show the tolls").click()
        expect(page.locator("table.import-table tbody tr")).to_have_count(2)
        expect(page.locator("#new-category-notice")).to_be_visible()
        expect(page.locator("#unowned-notice")).to_have_count(0)            # both cars are owned throughout
        expect(page.locator("select[name=car_id_0] option:checked")).to_have_text("Second car")
        assert "1 payment" in page.inner_text("main")
        no_sideways_scroll(page)
        assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 0
        page.locator("input[name=include_0]").uncheck()               # the older one, Southgate West
        page.get_by_role("button", name=re.compile("^Import")).click()
        expect(page.locator(".notice")).to_contain_text("Imported 1 toll from Linkt. Created the category Tolls.")
        saved = admin.execute("SELECT e.amount, e.vendor, k.name FROM garagebooks.expense e JOIN garagebooks.category k "
                              "ON k.id = e.category_id").fetchall()
        assert [(str(r["amount"]), r["vendor"], r["name"]) for r in saved] == [("3.75", "Example Motorway", "Tolls")]
        assert admin.execute("SELECT car_id FROM garagebooks.linkt_vehicle").fetchone()["car_id"] == 2
    finally:
        admin.execute("DELETE FROM garagebooks.expense WHERE category_id IN (SELECT id FROM garagebooks.category WHERE name = 'Tolls')")
        admin.execute("DELETE FROM garagebooks.category WHERE name = 'Tolls'")
        admin.execute("DELETE FROM garagebooks.car WHERE id = 2")


# ---- reminders --------------------------------------------------------------------------------------------------

def test_reminders(phone, live_server, admin):
    """A car added by hand with an odometer reading: add a repeating reminder that is nearly due, see it
    on the page and in the nav, resolve it from the expense that did the job, see the next one made, then
    reopen it. (The dashboard's reminders table is the stack suite's.)"""
    page = phone
    title = f"{NAME} tyre rotation"
    try:
        add_car(page, live_server)
        add_expense(page, live_server, "Tyres", "40", odometer_km="12,345", date=(date.today() - timedelta(days=3)).isoformat())
        page.wait_for_load_state("networkidle")
        page.click("button[type=submit].button")                                        # the odometer comes from an expense
        page.wait_for_url(re.compile(r"msg=saved"))

        page.goto(live_server + "/reminders")
        page.select_option("#add-reminder select[name=car_id]", label=NAME)
        standard = page.locator("#standard-reminder select")                              # standard reminders, by the car's type
        expect(standard).to_be_visible()
        assert page.locator("#standard-reminder option", has_text="Engine oil").evaluate("o => o.disabled || o.hidden"), \
            "a battery electric car shouldn't be offered an engine oil change"
        standard.select_option(label="Tyre rotation")
        expect(page.get_by_label("What is it for?")).to_have_value("Tyre rotation")
        expect(page.get_by_label("Every (km)")).to_have_value("10000")
        page.get_by_label("What is it for?").fill(title)
        expect(page.get_by_label("Category")).to_have_value(                             # the standard one chose both
            page.locator("#f-category_id option", has_text="Service").get_attribute("value"))
        expect(page.locator("#f-service_item_id option:checked")).to_have_text("Tyre rotation")
        page.locator("#f-due_km").fill("12800")
        page.get_by_label("Every (km)").fill("10000")
        page.get_by_label("Warn me this many days before").fill("-3")
        page.problems.expected.append("400")                                              # a refused form is answered with HTTP 400
        page.get_by_role("button", name="Add reminder").click()
        expect(page.locator("#e-lead_days")).to_contain_text("whole number")             # the error is beside the field...
        assert page.get_by_label("What is it for?").input_value() == title               # ...and nothing typed is lost
        page.get_by_label("Warn me this many days before").fill("30")
        page.get_by_role("button", name="Add reminder").click()
        page.wait_for_url(re.compile(r"msg=reminder_added"))
        item = page.locator(".reminder", has_text=title).first
        expect(item).to_have_attribute("data-status", "due_soon")
        expect(item).to_contain_text("Due soon")                                          # a word, not only a colour
        expect(item).to_contain_text("455 km to go")
        expect(item).to_contain_text("12,345 km")                                         # the car's odometer, and where it is from
        expect(item).to_contain_text("entered")
        expect(page.locator("header nav a", has_text="Reminders").locator(".count")).to_be_visible()
        no_sideways_scroll(page)
        page.goto(live_server + "/")
        expect(page.locator("#reminder-notice")).to_contain_text("due soon")

        add_expense(page, live_server, "Service", "90", odometer_km="12,820")             # the job is done: an expense for it
        page.locator("#service-fields label", has_text="Tyre rotation").locator("input").check()
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"/reminders\?msg=saved"))                           # the car has an open reminder: offered
        expect(page.get_by_label(re.compile(title))).to_be_checked()                      # its service item is ticked
        page.get_by_role("button", name="Resolve ticked").click()
        page.wait_for_url(re.compile(r"msg=reminder_resolved_next"))
        items = page.locator(".reminder[data-status=upcoming]", has_text=title)
        expect(items).to_have_count(1)                                                    # the next one: 10,000 km on from 12,820
        expect(items.first).to_contain_text("22,820 km")
        resolved = page.locator("#resolved .reminder", has_text=title)
        expect(resolved).to_have_count(1)
        expect(resolved).to_contain_text(NAME)                                            # the expense that did it

        page.once("dialog", lambda d: d.accept())                                         # resolved by mistake: reopen it
        resolved.get_by_role("button", name="Reopen").click()
        page.wait_for_url(re.compile(r"msg=reminder_reopened"))
        expect(page.locator(".reminder[data-status=upcoming]", has_text=title)).to_have_count(0)   # the next one went again
        expect(page.locator(".reminder[data-status=overdue]", has_text=title)).to_have_count(1)    # 12,820 is past 12,800
        expect(page.locator("#resolved .reminder", has_text=title)).to_have_count(0)
    finally:
        remove_cars(admin)
