"""Browser tests against the running dev stack: `make test-browser`.

Only what needs the running stack is here: the Grafana dashboard and its panels, OneDrive and Outlook, and the
claims connector. Everything that needs only the app is in tests/e2e/ (`make test-e2e`, also run by CI). It drives real Chromium through the UI
and reaches the containers directly on the dev network. Screenshots go
to .dev/screenshots. Everything it creates has a marker vendor and is deleted
again, so test expenses you entered by hand are left alone.
"""

import os
import re
import sys
import time

from playwright.sync_api import expect, sync_playwright
import contextlib

BASE = os.environ.get("BASE_PATH", "/garagebooks-dev")
UI = f"http://garagebooks-dev:8080{BASE}/"
GRAFANA = f"http://dev-grafana:3000{BASE}/grafana/"
OUT = os.environ.get("OUT", "/out")
MARKER = "BROWSER-TEST"
INVOICE = "https://example.com/invoice-browser-test.pdf"
# Writes to a real OneDrive happen only in this folder (make onedrive-link points here).
TEST_FOLDER = "Expenses test"
REQUIRE_ONEDRIVE = os.environ.get("REQUIRE_ONEDRIVE") == "1"
# ONLY=header runs just the steps whose name contains it (for working on one thing; the full run is the check).
ONLY = os.environ.get("ONLY", "")
# Every run saves the names of the steps that failed in OUT/failed.txt. RERUN_FAILED=1 runs only those (and the
# clean-up), so a failure is checked again in a minute, not by the whole suite. A step that needs data an earlier
# step made can fail on its own: then run that step too (ONLY), or the whole suite.
FAILED_FILE = os.path.join(OUT, "failed.txt")
RERUN = None
if os.environ.get("RERUN_FAILED") == "1":
    try:
        with open(FAILED_FILE, encoding="utf-8") as f:
            RERUN = {line.strip() for line in f if line.strip()}
    except FileNotFoundError:
        RERUN = set()
passed, failed, skipped = 0, [], []


class Skip(Exception):
    """This check needs something the stack doesn't have. Reported, and a failure with --onedrive."""


def step(name, fn, *args):
    global passed
    if ONLY and ONLY not in name:
        return
    if RERUN is not None and name not in RERUN:
        return
    try:
        fn(*args)
        passed += 1
        print(f"ok   {name}")
    except Skip as why:
        if REQUIRE_ONEDRIVE:
            failed.append(name)
            print(f"FAIL {name}\n     required, but: {why}")
        else:
            skipped.append(name)
            print(f"SKIP {name}\n     {why}")
    except Exception as exc:  # keep going: report every failure in one run
        failed.append(name)
        print(f"FAIL {name}\n     " + "\n     ".join(str(exc).splitlines()[:12]))


def shot(page, name):
    page.screenshot(path=f"{OUT}/{name}.png", full_page=True)


def tick_all_wheels(page):
    """Tyres must say which wheels."""
    for box in page.locator("input[name=wheels]").all():
        box.check()


def add_expense(page, amount="123.45", category="Tyres"):
    page.goto(UI + "new")
    page.select_option("select[name=category_id]", label=category)
    if category == "Tyres":
        tick_all_wheels(page)
    page.fill("input[name=amount]", amount)
    page.fill("input[name=vendor]", MARKER)
    page.fill("input[name=invoice_url]", INVOICE)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))


def wait_for_import(page, done):
    """Waits for the import page's status to match `done`. The test folder only grows (the app has no
    delete, and each upload check leaves a PDF there), and OneDrive takes seconds per PDF, so the time
    allowed follows the count the page reports ("Reading 3 of 54"), not a fixed limit."""
    status = page.locator("#import-status-text")
    done = re.compile(done)
    expect(status).to_have_text(re.compile(r"Reading \d+ of \d+|" + done.pattern), timeout=120000)   # the folder listed
    total = re.search(r"Reading \d+ of (\d+)", status.inner_text())
    expect(status).to_have_text(done, timeout=max(240000, int(total.group(1)) * 15000) if total else 240000)


def test_import_page_shows_progress(page):
    """The import page opens at once and reports its progress, instead of a blank wait."""
    page.goto(UI + "storage")
    link = page.locator("a[href*='onedrive/import/']").first
    if "Connected as" not in page.inner_text("main") or not link.count():
        raise Skip("dev stack isn't connected to OneDrive with a car folder")
    car = re.search(r"onedrive/import/(\d+)", link.get_attribute("href")).group(1)
    started = time.time()
    page.goto(UI + f"onedrive/import/{car}", wait_until="domcontentloaded")
    assert time.time() - started < 5, "the import page should open at once, not wait for OneDrive"
    expect(page.locator("#import-status-text")).to_be_visible()
    # It ends with a summary (and the form ready) or a plain message saying why there is nothing to do.
    wait_for_import(page, r"^(Read \d+ PDF|Every PDF|No PDFs)")
    if page.locator("#import-form").is_visible():
        assert page.locator("#import-form button[type=submit]").is_enabled()
        shot(page, "import-progress")
        if in_test_folder(page, UI + f"onedrive/import/{car}"):
            page.goto(UI + f"onedrive/import/{car}", wait_until="domcontentloaded")
            wait_for_import(page, r"^Read \d+ PDF")
            assert MARKER in page.content(), "the import preview should list the PDF the upload check left there"
            check_skip_prompt(page)


def check_skip_prompt(page):
    """Pressing Import with files left unticked asks whether to skip them; OK ticks their Skip boxes.
    The POST is aborted, so nothing is saved or skipped in the dev database."""
    boxes = page.locator("#import-form input[name^=include_]")
    for i in range(boxes.count()):
        boxes.nth(i).uncheck()
    page.locator("#import-form input[name^=skip_]").first.check()
    assert page.inner_text("#import-form button[type=submit]") == "Skip 1", "the button should say it only skips"
    page.route("**/onedrive/import/*", lambda route: route.abort() if route.request.method == "POST" else route.continue_())
    asked = []
    page.once("dialog", lambda d: (asked.append(d.message), d.accept()))
    page.click("#import-form button[type=submit]")
    page.unroute("**/onedrive/import/*")
    assert asked and "ticked to import" in asked[0], "Import with nothing ticked should offer to skip the files"
    skips = page.locator("#import-form input[name^=skip_]")
    assert all(skips.nth(i).is_checked() for i in range(skips.count())), "accepting should tick every Skip box"


def in_test_folder(page, back_to=None):
    """Whether every car points inside the test folder, the only place a test may write."""
    page.goto(UI + "storage")
    rows = [t.strip() for t in page.locator("ul.folders small").all_inner_texts()]
    if back_to:
        page.goto(back_to, wait_until="domcontentloaded")
    return bool(rows) and all(r.startswith("OneDrive: /" + TEST_FOLDER) for r in rows)


def test_real_upload(page):
    """Saves an expense with a PDF, through the real OneDrive, into the test folder only.
    The expense is deleted again; the file stays (the app has no delete) for the import check."""
    page.goto(UI + "storage")
    if not page.locator("button:has-text('Disconnect')").count():
        raise Skip("dev stack isn't connected to OneDrive (make onedrive-link)")
    if not in_test_folder(page):
        raise Skip(f"cars aren't pointed at /{TEST_FOLDER}, so nothing was written")
    page.goto(UI + "new")
    page.set_input_files("input[name=invoice_file]", {
        "name": "browser-test.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n%%EOF\n"})
    page.wait_for_load_state("networkidle")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=amount]", "371.93")
    page.fill("input[name=vendor]", MARKER)
    page.fill("input[name=invoice_url]", "")
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"), timeout=60000)
    page.goto(UI)
    link = page.locator("tbody tr", has_text=MARKER).locator("a[href^='https://']").first.get_attribute("href")
    assert "example.com" not in link, "the invoice link should be the uploaded file's OneDrive address"
    remove_marked(page)


def test_onedrive_picker(page):
    expect.set_options(timeout=20000)       # real Microsoft takes seconds per folder
    try:
        picker_checks(page)
    finally:
        expect.set_options(timeout=5000)


def picker_checks(page):
    """The Add form's file picker (read-only): opens in the car's folder, goes up and back down,
    and choosing a PDF links it. Needs a connected drive whose car folder holds a PDF."""
    page.goto(UI + "storage")
    if not page.locator("button:has-text('Disconnect')").count():
        raise Skip("dev stack isn't connected to OneDrive (make onedrive-link)")
    # The form's picker opens whichever storage the car uses: only a car on OneDrive tests OneDrive's.
    if not any(t.strip().startswith("OneDrive:") for t in page.locator("ul.folders small").all_inner_texts()):
        raise Skip("no car uses a OneDrive folder (make onedrive-link)")
    page.goto(UI + "new")
    if not page.locator("select[name=car_id]").input_value():
        page.select_option("select[name=car_id]", index=1)
    expect(page.locator("#onedrive-pick")).to_be_visible()
    shot(page, "form-onedrive-button")
    page.click("#onedrive-pick")
    dialog = page.locator("#onedrive-picker")
    expect(dialog).to_be_visible()
    start = dialog.locator("#onedrive-picker-path")
    expect(start).not_to_have_text("")
    if "Choose a OneDrive folder" in dialog.locator("#onedrive-picker-status").inner_text():
        raise Skip("this car has no OneDrive folder")
    here = start.inner_text()
    expect(dialog.get_by_text("⬑ Up")).to_be_visible()    # in the car's folder, so there is a way up
    shot(page, "form-onedrive-picker")                     # before going up: the top of the drive has no Up
    dialog.get_by_text("⬑ Up").click()
    expect(start).not_to_have_text(here)
    expect(dialog.get_by_text("⬑ Up")).to_have_count(0)   # nothing above the top of the drive
    expect(dialog.locator("#onedrive-picker-list li button", has_text="📁").first).to_be_visible()
    dialog.get_by_text("Cancel").click()
    expect(dialog).not_to_be_visible()
    page.click("#onedrive-pick")
    expect(start).to_have_text(here)         # reopening starts at the car's folder again
    items = dialog.locator("#onedrive-picker-list li button")
    pdf = dialog.locator("#onedrive-picker-list li button", has_text="📄")
    if not pdf.count():
        # Uploads go into category subfolders, so look in each folder in turn, as a person would.
        names = [t[2:] for t in items.all_inner_texts() if t.startswith("📁")]
        for name in names:
            dialog.get_by_role("button", name="📁 " + name, exact=True).click()
            expect(dialog.locator("#onedrive-picker-path")).not_to_have_text(here)
            expect(dialog.locator("#onedrive-picker-status")).not_to_have_text("Loading…")
            if pdf.count():
                break
            dialog.get_by_text("⬑ Up").click()
            expect(dialog.locator("#onedrive-picker-path")).to_have_text(here)
    if not pdf.count():
        raise Skip("no PDF in the car's folder or the folders directly in it")
    pdf.first.click()
    expect(page.locator("input[name=invoice_url]")).to_have_value(re.compile(r"^https://"))


# ---- the invoice folder on the server ---------------------------------------------



def remove_expenses(page):
    page.goto(UI)
    while page.locator(f"tr:has-text('{MARKER}') a:has-text('Edit')").count():
        page.locator(f"tr:has-text('{MARKER}') a:has-text('Edit')").first.click()
        if page.locator("#claim-record").count():        # a claimed expense can't be deleted until its record goes
            page.once("dialog", lambda d: d.accept())
            page.click("#claim-record button")
            page.wait_for_url(re.compile(r"msg=claim_forgotten"))
            continue
        page.once("dialog", lambda d: d.accept())
        page.click("button.danger")
        page.wait_for_url(re.compile(r"msg=deleted"))


def remove_marked(page):
    remove_expenses(page)
    page.goto(UI + "cars")                      # and a car a stopped run added by hand
    while page.locator(".car", has_text=MARKER).count():
        car = page.locator(".car", has_text=MARKER).first
        car.locator("summary", has_text="Edit").click()
        page.once("dialog", lambda d: d.accept())
        car.get_by_role("button", name="Delete car").click()
        page.wait_for_url(re.compile(r"msg=car_deleted"))
        page.goto(UI + "cars")


# Every page the header must reach, as (link text, path the page ends at).


def test_onedrive_page(page):
    """The setup steps render on a phone, with the address to register. Only
    invalid details are submitted, so a real registration in the dev database
    is left alone."""
    page.goto(UI + "storage")
    expect(page.locator("h1")).to_have_text("Invoice storage")
    expect(page.locator("#onedrive h2")).to_have_text("OneDrive")
    expect(page.locator("#microsoft h2")).to_have_text("Microsoft account")   # the registration OneDrive and the mailbox share
    expect(page.locator("#mail h2")).to_have_text("Invoices by email")
    expect(page.locator("#cars h2")).to_have_text("Folder per car")       # one page for every storage
    expect(page.locator("#microsoft code.copy")).to_have_text(re.compile(re.escape(BASE) + r"/microsoft/callback$"))
    if not page.locator("#microsoft details[open]").count():
        page.click("#microsoft summary")
    page.fill("input[name=client_id]", "not-a-client-id")
    page.fill("input[name=client_secret]", "x")
    page.click("details button[type=submit]")
    expect(page.locator(".error").first).to_contain_text("Application (client) ID")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    shot(page, "onedrive-phone")
    page.goto(UI + "new")
    expect(page.locator("input[name=invoice_file]")).to_have_attribute("accept", re.compile(r"application/pdf.*image/jpeg"))   # a PDF or a photo
    shot(page, "form-onedrive-phone")


def test_connect_reaches_microsoft(page):
    """Real Chromium enforces the CSP, so this is where a blocked redirect shows.
    The request to Microsoft is answered locally and never sent. Runs only when
    the dev database has an app registration saved."""
    page.goto(UI + "storage")
    button = page.locator("button:has-text('Connect OneDrive')")
    if not button.count():
        if page.locator("button:has-text('Disconnect')").count():
            print("     (not applicable: already connected)")
            return
        raise Skip("no app registration saved")
    reached = []

    def stub(route):
        reached.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body="<p>stub Microsoft sign-in</p>")
    page.route("https://login.microsoftonline.com/**", stub)
    button.click()
    page.wait_for_url(re.compile(r"^https://login\.microsoftonline\.com/consumers/oauth2/v2\.0/authorize\?"))
    assert reached and "code_challenge=" in reached[0]
    page.unroute("https://login.microsoftonline.com/**")


def test_folder_browser(page):
    """Read-only: when the dev stack is connected to a real OneDrive, open the
    folder browser for the first car. Creates nothing and changes no choice."""
    page.goto(UI + "storage")
    if not page.locator("button:has-text('Disconnect')").count():
        raise Skip("dev stack isn't connected to OneDrive")
    page.locator("ul.folders a[href*='onedrive/browse']").first.click()
    expect(page.locator("h1")).to_contain_text("Folder for")
    expect(page.locator("form.new-folder input[name=name]")).to_be_visible()
    expect(page.locator("button:has-text('Use ')")).to_be_visible()
    # Opening a folder and going back swaps the listing in place: a mark left on the window survives. Only the
    # test folder is opened from the top of the drive; elsewhere, going up.
    page.evaluate("window.samePage = true")
    here, start = page.locator("p.here code").inner_text(), page.url
    links = page.locator("ul.folder-list a")
    link = links.filter(has_text="Up" if here != "/" else "Expenses test").first
    expect(link).to_be_visible()
    link.click()
    expect(page.locator("p.here code")).not_to_have_text(here)
    assert page.evaluate("window.samePage"), "opening a folder loaded a new page"
    assert page.url != start
    page.go_back()
    expect(page.locator("p.here code")).to_have_text(here)
    assert page.evaluate("window.samePage"), "going back loaded a new page"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    shot(page, "folder-browser-phone")


def add_marked_car(page):
    page.goto(UI + "cars")
    page.fill("#add-car input[name=name]", MARKER)
    page.click("#add-car button[type=submit]")
    page.wait_for_url(re.compile(r"msg=car_added"))
    return page.locator(".car", has_text=MARKER)


def test_fbt_report(page):
    try:
        fbt_checks(page)
    finally:
        remove_marked(page)       # the expense, then the car, even when a check failed


def fbt_checks(page):
    """The per-FBT-year report for a car added by hand, with a lease and one expense: the current FBT year,
    the taxable value, the pool the expense falls in, and the year links. The car is deleted at the end."""
    from datetime import date, timedelta
    today = date.today()
    add_marked_car(page).get_by_role("link", name="Lease").click()
    expect(page.locator("#no-lease")).to_be_visible()
    page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
    expect(page.locator("#fbt-nolease")).to_be_visible()          # no lease yet: a helpful message, not an error
    page.go_back()
    page.click("#add-lease-top")
    page.locator("#f-financier").fill("Example Finance")
    page.get_by_label("Lease start").fill((today - timedelta(days=60)).isoformat())
    page.locator("#f-end_date").fill((today + timedelta(days=1035)).isoformat())
    page.get_by_label("Term (months)").fill("36")
    page.get_by_label("Paid").select_option("fortnightly")
    page.get_by_label("Pre-tax part, per pay").fill("300")
    page.get_by_label("Post-tax part, per pay").fill("20")
    page.get_by_label("FBT base value").fill("62000")
    page.locator("#f-estimated_km_per_year").fill("15000")
    page.get_by_role("button", name="Add lease").click()
    page.wait_for_url(re.compile(r"msg=lease_added"))
    expect(page.locator("#lease-km-pace")).to_contain_text("not known")       # no odometer reading yet: not 0
    page.goto(UI + "new")                                        # an expense in the Insurance pool, today
    page.select_option("select[name=car_id]", label=MARKER)
    page.select_option("select[name=category_id]", label="Insurance")
    page.fill("input[name=amount]", "321.00")
    page.fill("input[name=vendor]", MARKER)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(UI + "cars")
    page.locator(".car", has_text=MARKER).get_by_role("link", name="Lease").click()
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
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
    shot(page, "fbt-phone")
    km_pace_checks(page, today, year)
    page.goto(f"{page.url}?year={year - 3}")                        # a year before the lease: nothing held, still a page
    expect(page.locator("#fbt-notheld")).to_be_visible()
    assert page.get_by_role("link", name=re.compile(r"FBT \d{4}–\d\d →")).count() == 1, "no link on to a year with data"


def this_income_year():
    from datetime import date
    today = date.today()
    return today.year if today.month >= 7 else today.year - 1


def set_tax_year(page, bracket, medicare="not_exempt"):
    """Settings > Cost after tax: this income year's bracket (by its first dollar; "" follows the year before) and
    Medicare levy status. -> what they were before."""
    year = this_income_year()
    page.goto(UI + "settings/tax")
    pick, levy = (page.locator(f"select[name=tax_employee_{year}_{part}]") for part in ("bracket", "medicare"))
    before = (pick.input_value(), levy.input_value())
    pick.select_option(bracket)
    levy.select_option(medicare)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=settings"))
    return before


def after_tax_dashboard_checks(page):
    """With a rate and a lease the dashboard has both after-tax panels, and they sit below the Kilometre pace row
    without covering it (a tall viewport: Grafana only draws the panels in view)."""
    car_id = re.search(r"/cars/(\d+)/", page.url).group(1)
    wide = page.context.browser.new_context(viewport={"width": 1280, "height": 3600})   # down to the after-tax TCO row
    graf = wide.new_page()
    try:
        for _ in range(12):      # Grafana re-reads the provisioned dashboard every 60 seconds
            graf.goto(GRAFANA + f"d/garagebooks-tco/cost-of-ownership?var-car_id={car_id}")
            graf.wait_for_load_state("networkidle")
            graf.wait_for_timeout(2000)
            if graf.get_by_text("After tax by FBT year", exact=True).count():
                break
            graf.wait_for_timeout(10000)
        shot(graf, "after-tax-dashboard")
        expect(graf.get_by_text("Running costs after tax", exact=True).first).to_be_visible(timeout=30000)
        expect(graf.get_by_text("After tax by FBT year", exact=True).first).to_be_visible()
        for title in ("After-tax cost by income year", "Household cost after tax", "Lease after tax by income year",
                      "After tax by category and FBT year"):
            expect(graf.get_by_text(title, exact=True).first).to_be_visible()
    finally:
        wide.close()


def test_cost_after_tax(page):
    """This income year's tax bracket in Settings, "Paid from" on the form, the after-tax figure in the list and the
    After tax part of the FBT year report. The year's choice is put back as it was, and the car (and its expense)
    deleted, at the end."""
    before = set_tax_year(page, "45001")                 # $45,001 - $135,000 (30%), not exempt: 32%
    try:
        cost_after_tax_checks(page)
    finally:
        remove_marked(page)
        set_tax_year(page, *before)


def cost_after_tax_checks(page):
    from datetime import date, timedelta
    today = date.today()
    year = this_income_year()
    assert page.input_value(f"select[name=tax_employee_{year}_bracket]") == "45001", "the bracket wasn't kept"
    expect(page.locator("#tax-years")).to_contain_text("$45,001 – $135,000 (30%)")
    expect(page.locator("#ev-rates")).to_contain_text("FBT 2026–27")        # the ATO's rates are listed, as data
    expect(page.locator("#ev-rates input")).to_have_count(0)                # and not edited here
    shot(page, "settings-after-tax")
    add_marked_car(page).get_by_role("link", name="Lease").click()
    page.click("#add-lease-top")
    page.locator("#f-financier").fill("Example Finance")
    page.get_by_label("Lease start").fill((today - timedelta(days=60)).isoformat())
    page.locator("#f-end_date").fill((today + timedelta(days=1035)).isoformat())
    page.get_by_label("Term (months)").fill("36")
    page.get_by_label("Paid").select_option("fortnightly")
    page.get_by_label("Pre-tax part, per pay").fill("300")
    page.get_by_label("Post-tax part, per pay").fill("20")
    page.get_by_label("FBT base value").fill("62000")
    page.get_by_role("button", name="Add lease").click()
    page.wait_for_url(re.compile(r"msg=lease_added"))
    page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
    page.select_option("#charging select[name=method]", label="Cents per km")   # the marked car is battery electric
    page.click("button:has-text('Save claim method')")
    expect(page.locator("#charging-method")).to_have_text("cents per km")
    page.goto(UI + "new")
    page.select_option("select[name=car_id]", label=MARKER)
    expect(page.locator("#paid-from-field")).to_have_count(0)              # every expense in a lease is packaged: no choice
    page.select_option("select[name=category_id]", label="Insurance")
    page.fill("input[name=amount]", "1100.00")
    page.fill("input[name=vendor]", MARKER)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    row = page.locator("tr", has_text=MARKER)
    expect(row.locator("small.after-tax")).to_contain_text("$680.00 after tax")
    expect(page.locator("#after-tax-total")).to_contain_text("after tax")
    shot(page, "list-after-tax")
    page.goto(UI + "cars")
    page.locator(".car", has_text=MARKER).get_by_role("link", name="Lease").click()
    page.get_by_role("link", name="Costs, taxable value and contributions by FBT year").click()
    after = page.locator("#fbt-after-tax")
    expect(after.locator("#fbt-after-tax-running")).to_contain_text("$680.00")
    expect(after.locator("#fbt-reimbursement")).to_contain_text("Not known")     # no odometer: never counted as nothing
    expect(after.locator("#fbt-after-tax-total")).to_contain_text("unavailable")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
    shot(page, "fbt-after-tax")
    after_tax_dashboard_checks(page)
    # (With no year chosen at all the pages say so and show nothing: tests/test_after_tax.py. The dev stack may hold
    # earlier years' choices, which a later year follows, so it isn't tried here.)


def km_pace_checks(page, today, year):
    """On the FBT report of the car fbt_checks made (lease from 60 days ago, 15,000 km a year): with no reading at the
    start the figures that need one say not known; a Purchase expense the day before the lease, with an odometer, gives
    the start reading, and the figures follow. Then the lease page's short version."""
    from datetime import timedelta
    report = page.url
    section = page.locator("#km-pace")
    expect(section).to_be_visible()
    expect(section.locator('[data-figure="expected"]')).to_contain_text("km")
    expect(section.locator('[data-figure="start-odometer"]')).to_contain_text("not known")
    expect(section.locator('[data-figure="driven"]')).to_contain_text("not known")
    page.goto(UI + "new")
    page.select_option("select[name=car_id]", label=MARKER)
    page.select_option("select[name=category_id]", label="Initial purchase")
    page.fill("input[name=date]", (today - timedelta(days=61)).isoformat())
    page.fill("input[name=amount]", "1.00")
    page.fill("input[name=odometer_km]", "10000")
    page.fill("input[name=vendor]", MARKER)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(report)
    expect(section.locator('[data-figure="start-odometer"]')).to_have_text("10,000 km")
    expect(section.locator('[data-figure="driven"]')).to_have_text("0 km")
    assert "not known" not in section.inner_text(), "a kilometre pace figure is still not known"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
    shot(page, "km-pace-phone")
    page.goto(report.split("/fbt")[0] + "/lease")
    expect(page.locator("#lease-km-pace")).to_contain_text("0 km driven so far")
    shot(page, "km-pace-lease-phone")
    car_id = re.search(r"/cars/(\d+)/", report).group(1)
    wide = page.context.browser.new_context(viewport={"width": 1280, "height": 3600})   # Grafana only draws the panels in view
    graf = wide.new_page()
    for _ in range(12):      # Grafana re-reads the provisioned dashboard every 60 seconds: wait for the new panel
        graf.goto(GRAFANA + f"d/garagebooks-tco/cost-of-ownership?var-car_id={car_id}")
        graf.wait_for_load_state("networkidle")
        graf.wait_for_timeout(2000)
        if graf.get_by_text("Km per day needed from today", exact=True).count():
            break
        graf.wait_for_timeout(10000)
    shot(graf, "km-pace-dashboard")
    expect(graf.get_by_text("Kilometre pace", exact=True).first).to_be_visible(timeout=30000)
    expect(graf.get_by_text("Expected km", exact=True).first).to_be_visible()
    expect(graf.get_by_text("Driven so far", exact=True).first).to_be_visible()
    wide.close()
    page.goto(report)                    # back where the caller was


def test_reminders(page):
    try:
        reminder_checks(page)
    finally:
        remove_marked(page)       # takes the car, its reminders and the test expense with it


def reminder_checks(page):
    """A car added by hand with an odometer reading: add a repeating reminder that is nearly due, see it
    on the page, the nav and the dashboard, resolve it from the expense that did the job, see the next one
    made, then reopen it."""
    title = f"{MARKER} tyre rotation"
    page.goto(UI + "cars")
    page.fill("#add-car input[name=name]", MARKER)
    page.click("#add-car button[type=submit]")
    page.wait_for_url(re.compile(r"msg=car_added"))
    car = page.locator(".car", has_text=MARKER)
    car_id = car.get_attribute("id").removeprefix("car-")
    from datetime import date, timedelta
    page.goto(UI + "new")                                                             # the odometer comes from an expense
    page.select_option("select[name=car_id]", label=MARKER)
    page.wait_for_load_state("networkidle")
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=date]", (date.today() - timedelta(days=3)).isoformat())     # before the expense below
    page.fill("input[name=amount]", "40")
    page.fill("input[name=vendor]", MARKER)
    page.fill("input[name=odometer_km]", "12,345")
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))

    page.goto(UI + "reminders")
    page.select_option("#add-reminder select[name=car_id]", label=MARKER)
    standard = page.locator("#standard-reminder select")                              # standard reminders, by the car's type
    expect(standard).to_be_visible()
    assert page.locator("#standard-reminder option", has_text="Engine oil").evaluate("o => o.disabled || o.hidden"), \
        "a battery electric car shouldn't be offered an engine oil change"
    standard.select_option(label="Tyre rotation")
    expect(page.get_by_label("What is it for?")).to_have_value("Tyre rotation")
    expect(page.get_by_label("Every (km)")).to_have_value("10000")
    shot(page, "reminders-add-phone")
    page.get_by_label("What is it for?").fill(title)
    expect(page.get_by_label("Category")).to_have_value(                             # the standard one chose both
        page.locator("#f-category_id option", has_text="Service").get_attribute("value"))
    expect(page.locator("#f-service_item_id option:checked")).to_have_text("Tyre rotation")
    page.get_by_role("group", name="Next due").get_by_label("At this odometer reading (km)").fill("12800")   # Last done has its own
    page.get_by_label("Every (km)").fill("10000")
    page.get_by_label("Warn me this many days before").fill("-3")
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
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
    shot(page, "reminders-phone")
    page.goto(UI)
    expect(page.locator("#reminder-notice")).to_contain_text("due soon")

    wide = page.context.browser.new_context(viewport={"width": 1280, "height": 2200})   # Grafana only draws the panels in view
    graf = wide.new_page()
    graf.goto(GRAFANA + f"d/garagebooks-tco/cost-of-ownership?var-car_id={car_id}")
    graf.wait_for_load_state("networkidle")
    graf.wait_for_timeout(2000)
    shot(graf, "reminders-dashboard")
    expect(graf.get_by_text(title).first).to_be_visible(timeout=30000)
    expect(graf.get_by_text("Due soon", exact=True).first).to_be_visible()
    wide.close()

    page.goto(UI + "new")                                                             # the job is done: an expense for it
    page.select_option("select[name=car_id]", label=MARKER)
    page.select_option("select[name=category_id]", label="Service")
    page.locator("#service-fields label", has_text="Tyre rotation").locator("input").check()
    page.fill("input[name=amount]", "90")
    page.fill("input[name=vendor]", MARKER)
    page.fill("input[name=odometer_km]", "12,820")
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"/reminders\?msg=saved"))                           # the car has an open reminder: offered
    expect(page.get_by_label(re.compile(title))).to_be_checked()                      # its service item is ticked
    shot(page, "reminders-offer-phone")
    page.get_by_role("button", name="Resolve ticked").click()
    page.wait_for_url(re.compile(r"msg=reminder_resolved_next"))
    items = page.locator(".reminder[data-status=upcoming]", has_text=title)
    expect(items).to_have_count(1)                                                    # the next one: 10,000 km on from 12,820
    expect(items.first).to_contain_text("22,820 km")
    resolved = page.locator("#resolved .reminder", has_text=title)
    expect(resolved).to_have_count(1)
    expect(resolved).to_contain_text(MARKER)                                          # the expense that did it
    shot(page, "reminders-resolved-phone")

    page.once("dialog", lambda d: d.accept())                                         # resolved by mistake: reopen it
    resolved.get_by_role("button", name="Reopen").click()
    page.wait_for_url(re.compile(r"msg=reminder_reopened"))
    expect(page.locator(".reminder[data-status=upcoming]", has_text=title)).to_have_count(0)   # the next one went again
    expect(page.locator(".reminder[data-status=overdue]", has_text=title)).to_have_count(1)    # 12,820 is past 12,800
    expect(page.locator("#resolved .reminder", has_text=title)).to_have_count(0)


def test_dashboard(page):
    add_expense(page, "62000", "Initial purchase")
    add_expense(page, "1500", "Tyres")
    errors = []
    page.on("response", lambda r: errors.append(f"{r.status} {r.url}")
            if "/api/ds/query" in r.url and r.status >= 400 else None)
    page.set_viewport_size({"width": 1600, "height": 2800})
    page.goto(GRAFANA + "d/garagebooks-tco/cost-of-ownership")
    # Stat titles appear, and a value comes back from the datasource.
    expect(page.get_by_text("Total cost", exact=True)).to_be_visible(timeout=30000)
    expect(page.get_by_text("Cost per km — running")).to_be_visible()
    expect(page.get_by_text("Running costs per month")).to_be_visible()
    expect(page.get_by_text("Running costs per FBT year")).to_be_visible()
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(2000)
    shot(page, "dashboard")
    assert not errors, errors
    assert page.locator("[data-testid='data-testid Panel status error']").count() == 0, "a panel shows an error"
    body = page.inner_text("body")
    assert "Reminders" in body, "the Reminders panel is missing"
    assert "No data" not in body.split("Reminders")[0], "a headline panel has no data"
    assert MARKER in body, "expenses table did not list the test row"
    assert "$62,000.00" in body, "amounts must show in full, grouped, not rescaled"
    assert " Mm" not in body and not re.search(r"\$\d+(\.\d+)?K", body), "units were auto-scaled"
    table_link = page.locator(f"a[href='{INVOICE}']").first
    expect(table_link).to_be_visible()


def test_sold_panel(page, dash_page):
    """The dashboard has a "Sold" panel only once some car is sold: the app rewrites the dashboard when a sale
    is saved, and Grafana re-reads its provisioned files on an interval, so it can take a little while."""
    page.goto(UI + "cars")
    if page.locator(".car-sold").count():
        raise Skip("a car in this stack is already sold")
    dash_page.set_viewport_size({"width": 1600, "height": 2800})
    url = GRAFANA + "d/garagebooks-tco/cost-of-ownership"
    dash_page.goto(url)
    expect(dash_page.get_by_text("Total cost", exact=True)).to_be_visible(timeout=30000)
    dash_page.wait_for_timeout(2000)
    assert dash_page.get_by_text("Sold", exact=True).count() == 0, "the Sold panel shows with no car sold"
    try:
        car = add_marked_car(page)
        car.locator("summary", has_text="Sold this car?").click()
        car.locator(".car-sale input[name=date]").fill("2020-01-02")
        car.locator(".car-sale input[name=price]").fill("7500")
        car.locator(".car-sale input[name=km]").fill("13000")
        car.get_by_role("button", name="Save sale").click()
        page.wait_for_url(re.compile(r"msg=car_sold"))
        appeared = False
        for _ in range(12):                              # Grafana looks at the file again every few seconds
            dash_page.wait_for_timeout(8000)
            dash_page.goto(url)
            try:
                expect(dash_page.get_by_text("Sold", exact=True).first).to_be_visible(timeout=8000)
                appeared = True
                break
            except AssertionError:
                continue
        assert appeared, "the Sold panel didn't appear within two minutes of a sale"
        shot(dash_page, "dashboard-sold")
    finally:
        page.goto(UI + "cars")                           # un-sell it, so the dashboard goes back to having no Sold panel
        sold = page.locator(".car", has_text=MARKER)
        if sold.locator(".car-sold").count():
            sold.locator("summary", has_text="Sale").click()
            sold.get_by_role("button", name="Clear sale").click()
            page.wait_for_url(re.compile(r"msg=car_unsold"))
        remove_marked(page)


# The stand-in claims connector (tests/fake_connector.py): the dev stack's own service, never a real provider.
FAKE_CONNECTOR = "http://dev-claims-connector:8765"


def fake_connector(page, config=None):
    """Reset the stand-in connector, then change what it answers. Skips when this stack has none."""
    import json
    try:
        assert page.request.post(FAKE_CONNECTOR + "/_fake/reset").ok
        if config:
            assert page.request.post(FAKE_CONNECTOR + "/_fake/config", data=json.dumps(config),
                                     headers={"Content-Type": "application/json"}).ok
    except Exception as exc:
        raise Skip(f"no stand-in claims connector on this stack ({str(exc)[:80]})") from exc


def check_mailbox_hint_catches_up(page):
    """Linking the mailbox in the other tab: coming back to this one updates the hint, without a reload."""
    channel = page.locator("#claim-signin select[name=channel]")
    channel.select_option("email")
    link = page.locator("#claim-signin").get_by_role("link", name="Connect your mailbox")
    if link.count():   # a stack with a mailbox already linked has nothing to catch up on
        page.route("**/claims/signin/status", lambda route: route.fulfill(json={"ok": True, "mail_connected": True}))
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(link).to_have_count(0)
        expect(page.locator("#claim-signin [data-signin-from-hint]")).to_contain_text("read from your connected mailbox")
        page.unroute("**/claims/signin/status")
    channel.select_option("sms")


def add_claimable_expense(page, today, amount="1200.00"):
    """A marked car with a lease covering today, and a tyres expense on it: one the Claim link is offered for."""
    from datetime import timedelta
    car = add_marked_car(page)
    car.get_by_role("link", name="Lease").click()
    page.click("#add-lease-top")
    page.locator("#f-financier").fill("Example Finance")
    page.get_by_label("Lease start").fill((today - timedelta(days=30)).isoformat())
    page.locator("#f-end_date").fill((today + timedelta(days=1065)).isoformat())
    page.get_by_label("Term (months)").fill("36")
    page.get_by_label("Paid").select_option("fortnightly")
    page.get_by_label("Pre-tax part, per pay").fill("300")
    page.get_by_role("button", name="Add lease").click()
    page.wait_for_url(re.compile(r"msg=lease_added"))
    page.goto(UI + "new")
    page.select_option("select[name=car_id]", label=MARKER)
    page.select_option("select[name=category_id]", label="Tyres")
    tick_all_wheels(page)
    page.fill("input[name=amount]", amount)
    page.fill("input[name=vendor]", MARKER)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))


def test_list_with_a_claim_link_fits_a_phone(page):
    """Claiming is on and a lease covers the expense, so the row has a Claim link: it must not push the amount or
    the Edit link off a phone's screen, in tiles or in rows (the link has a cell of its own)."""
    from datetime import date
    fake_connector(page)
    try:
        add_claimable_expense(page, date.today(), "1234.56")
        page.goto(UI)
        row = page.locator(f"tr:has-text('{MARKER}')")
        expect(row.locator("a.claim-link")).to_have_count(1)
        width = page.viewport_size["width"]
        for choice in ("tiles", "rows"):
            page.click(f"[data-view-choice={choice}]")
            if choice == "tiles":
                for text in ("$1,234.56", "Edit", "Claim"):
                    box = row.get_by_text(text, exact=False).first.bounding_box()
                    assert box and box["x"] >= 0 and box["x"] + box["width"] <= width, f"{text} is off-screen in tiles: {box}"
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                shot(page, "list-phone-claim")
            else:
                cut = page.evaluate("""marker => [...document.querySelectorAll('tbody tr')].filter(r => r.textContent.includes(marker))
                    .flatMap(r => [...r.querySelectorAll('td.date, td.cat .chip, td.amount, td.actions, td.claim-state')])
                    .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className + ': ' + e.textContent.trim())""", MARKER)
                assert cut == [], f"cut short in rows: {cut}"
        page.evaluate("localStorage.clear()")
    finally:
        remove_marked(page)


def test_real_onedrive_claim(page):
    """An expense whose invoice is in the real OneDrive (the test folder only) is claimed with that file: the claim
    page downloads it and previews through the stand-in connector, rather than asking for the file. Nothing is
    submitted. The car, lease and expenses are removed at the end; the uploaded PDF stays in the test folder."""
    from datetime import date
    page.goto(UI + "storage")
    if not page.locator("button:has-text('Disconnect')").count():
        raise Skip("dev stack isn't connected to OneDrive (make onedrive-link)")
    if not in_test_folder(page):
        raise Skip(f"cars aren't pointed at /{TEST_FOLDER}, so nothing was written")
    fake_connector(page)
    try:
        page.goto(UI + "new")                 # uploaded through a car whose folder is the test folder
        page.set_input_files("input[name=invoice_file]", {
            "name": "browser-test-claim.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4\n%%EOF\n"})
        page.wait_for_load_state("networkidle")
        page.select_option("select[name=category_id]", label="Tyres")
        tick_all_wheels(page)
        page.fill("input[name=amount]", "371.94")
        page.fill("input[name=vendor]", MARKER)
        page.fill("input[name=invoice_url]", "")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"), timeout=60000)
        page.goto(UI)
        link = page.locator("tbody tr", has_text=MARKER).locator("a[href^='https://']").first.get_attribute("href")
        assert "onedrive" in link or "1drv" in link, f"not a OneDrive address: {link[:40]}"

        add_claimable_expense(page, date.today())
        page.goto(UI)
        row = page.locator("tbody tr", has_text=MARKER).filter(has_text="$1,200.00")
        row.locator("a:has-text('Edit')").first.click()
        page.fill("input[name=invoice_url]", link)
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=updated"))
        page.goto(UI)
        page.locator("tbody tr", has_text=MARKER).filter(has_text="$1,200.00").locator("a.claim-link").click()
        expect(page.locator("#claim-preview")).to_contain_text("Claim $1200.00 for Tyres", timeout=60000)
        body = page.locator("main").inner_text()
        assert "only a link" not in body and "No invoice is attached" not in body, "the OneDrive invoice wasn't sent"
        expect(page.get_by_role("button", name="Submit claim")).to_be_visible()
        shot(page, "claim-preview-onedrive")
    finally:
        remove_marked(page)


def sync_provider_history(page):
    """Press Sync provider history: it starts in the background, the page shows it running and reloads itself when done."""
    page.get_by_role("button", name="Sync provider history").click()
    page.wait_for_url(re.compile(r"msg=claims_sync_started"))
    expect(page.locator("#sync-running")).to_have_count(0, timeout=40000)


def test_claim_renewal(page):
    """A registration sent as a renewal request through the stand-in connector: the choice of who pays, the notice's
    figures in view, the payment references following the category on the form, and the declaration to accept."""
    from datetime import date
    fake_connector(page)
    try:
        add_claimable_expense(page, date.today())
        page.goto(UI)
        page.locator("tbody tr", has_text=MARKER).get_by_role("link", name="Edit").click()
        refs = page.locator("details.payment-refs")
        expect(refs).to_be_hidden()                                       # tyres have none
        page.select_option("select[name=category_id]", label="Registration")
        expect(refs).to_be_visible()
        refs.locator("summary").click()
        page.fill("input[name=card_payment_ref]", "1111 2222 33")
        page.fill("input[name=bpay_biller_code]", "12345")
        page.fill("input[name=bpay_ref]", "9876 5432")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=updated"))
        page.goto(UI)
        page.locator("tbody tr", has_text=MARKER).locator("a.claim-link").click()
        expect(page.locator("#claim-method")).to_be_visible()
        page.get_by_role("link", name="Ask the provider to pay it").click()
        expect(page.get_by_label("BPAY biller code")).to_have_value("12345")
        expect(page.locator("#claim-declaration")).to_contain_text("Example declaration")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
        shot(page, "claim-renewal")
        page.get_by_role("button", name="Check again").click()            # without accepting: only checking
        expect(page.locator("#claim-declaration")).to_be_visible()
        page.get_by_label("I accept the declaration above").check()
        page.get_by_role("button", name="Send renewal request").click()
        page.wait_for_url(re.compile(r"msg=renewal_requested"))
        expect(page.locator("tbody tr", has_text=MARKER).locator("a.claim-badge")).to_contain_text("Renewal requested")
        page.locator("tbody tr", has_text=MARKER).get_by_role("link", name="Edit").click()
        expect(page.locator("#claim-record")).to_contain_text("Renewal requested from")
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Remove claim record").click()
        page.wait_for_url(re.compile(r"msg=claim_forgotten"))
    finally:
        remove_marked(page)


def test_claims(page):
    """Claim an expense through the stand-in connector: preview, a field it asks for, the sign-in with its
    code, submit, the badge and the reference, refusing to delete a claimed expense, refreshing the status,
    and removing the record. The car, lease and expense are made here and removed at the end."""
    from datetime import date, timedelta
    fake_connector(page)
    today = date.today()
    try:
        add_claimable_expense(page, today)

        row = page.locator("tbody tr", has_text=MARKER)
        expect(row.locator("a.claim-link")).to_have_count(1)
        row.locator("a.claim-link").click()
        expect(page.locator("#claim-preview")).to_contain_text("Claim $1200.00 for Tyres")
        expect(page.locator("#claim-preview")).to_contain_text("$1,090.91")
        expect(page.get_by_text("No invoice is attached")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "sideways scroll on a phone"
        shot(page, "claim-preview")

        # The provider wants something more: the box has its own label, and the preview comes back with it.
        fake_connector(page, {"needs_fields": [{"key": "description", "label": "What was it for?", "type": "text"}]})
        page.reload()
        expect(page.get_by_label("What was it for?")).to_be_visible()
        expect(page.get_by_role("button", name="Submit claim")).to_have_count(0)
        shot(page, "claim-needs-field")
        page.get_by_label("What was it for?").fill("New tyres")
        page.get_by_role("button", name="Check again").click()
        expect(page.get_by_role("button", name="Submit claim")).to_be_visible()

        # The automatic sync is set under Settings, Claims: saved, shown again, then put back.
        preview = page.url.split("?")[0]
        page.goto(UI + "settings/claims#schedule")
        for days in ("7", "14"):
            page.fill("#schedule [name=sync_days]", days)
            page.locator("#schedule").get_by_role("button", name="Save").click()
            expect(page.locator("main")).to_contain_text("Automatic sync saved.")
            expect(page.locator("#schedule [name=sync_days]")).to_have_value(days)
        shot(page, "claim-schedule")
        page.goto(preview)

        # Signed out: sign in on the page, with the code the provider sends.
        fake_connector(page, {"signed_in": False})
        page.goto(page.url.split("?")[0])
        expect(page.locator("#claim-signin")).to_be_visible()
        check_mailbox_hint_catches_up(page)
        page.get_by_role("button", name="Sign in").click()
        code = page.locator("#claim-signin input[name=code]")
        expect(code).to_be_visible(timeout=15000)
        shot(page, "claim-signin")
        code.fill("123456")
        page.get_by_role("button", name="Send code").click()
        expect(page.get_by_role("button", name="Submit claim")).to_be_visible(timeout=30000)   # signed in, back on the preview

        page.get_by_role("button", name="Submit claim").click()
        page.wait_for_url(re.compile(r"msg=claimed"))
        expect(page.locator(".notice:not(#no-tax-rate)")).to_contain_text("REF0001")
        row = page.locator("tbody tr", has_text=MARKER)
        expect(row.locator("a.claim-badge")).to_contain_text("REF0001")
        expect(row.locator("a.claim-link")).to_have_count(0)
        shot(page, "claim-submitted")

        # A claimed expense isn't deleted by accident.
        row.get_by_role("link", name="Edit").click()
        expect(page.locator("#claim-record")).to_contain_text("REF0001")
        page.once("dialog", lambda d: d.accept())
        page.click("button.danger")
        expect(page.get_by_role("heading", name="This expense has been claimed")).to_be_visible()

        # Refresh: the provider says it is paid.
        fake_connector(page, {"signed_in": True, "statuses": {"P0001": {
            "provider_id": "P0001", "reference": "REF0001", "status": "Paid", "approved_amount": 1100.0,
            "paid_date": today.isoformat()}}})
        # (the reset above also forgot the stand-in's own counter, so P0001 is the only id it knows)
        page.goto(UI + "claims")
        expect(page.locator("tr[data-expense]", has_text="REF0001")).to_have_count(1)
        page.get_by_role("button", name="Refresh claim statuses").click()
        page.wait_for_url(re.compile(r"msg=claims_refreshed"))
        expect(page.locator("tr[data-expense]", has_text="REF0001")).to_contain_text("Paid")
        expect(page.locator("tr[data-expense]", has_text="REF0001")).to_contain_text("$1,100.00")

        # The ledger: the provider's status, its history synced into the database and lined up with the expenses.
        fake_connector(page, {"signed_in": True, "transactions": [
            {"provider_id": "T1", "date": today.isoformat(), "amount": 600.0, "gst": 0, "type": "Reimbursement",
             "status": "Paid", "description": "Tyres", "payee": "Example Tyres Pty Ltd", "kind": "claim_payment",
             "car_id": None, "claim_provider_id": "P0001", "reference": "REF0001"},
            {"provider_id": "T2", "date": today.isoformat(), "amount": 500.0, "gst": 0, "type": "Reimbursement",
             "status": "Paid", "description": "Tyres", "payee": None, "kind": "claim_payment",
             "car_id": None, "claim_provider_id": "P0001", "reference": "REF0001"},
            {"provider_id": "K1", "date": today.isoformat(), "amount": 42.0, "gst": 0, "type": "Reimbursement",
             "status": "Paid", "description": "Home charging per km", "payee": None, "kind": "per_km_charging",
             "car_id": None, "claim_provider_id": None, "reference": None},
            {"provider_id": "T9", "date": today.isoformat(), "amount": 7.0, "gst": 0, "type": "Reimbursement",
             "status": "Paid", "description": "Example parking", "payee": None, "kind": "claim_payment",
             "car_id": None, "claim_provider_id": None, "reference": None}],
            "claims": [{"provider_id": "P0001", "reference": "REF0001", "line_id": "L1", "date": today.isoformat(),
                        "amount": 1200.0, "approved_amount": 1100.0, "status": "Approved",
                        "paid_date": today.isoformat(), "description": "Tyres", "car_id": None}]})
        page.goto(UI + "claims")
        expect(page.locator("#provider-status")).to_contain_text("Signed in")
        sync_provider_history(page)
        expect(page.locator("tr[data-tx=K1]")).to_contain_text("no expense needed")
        expect(page.locator("tr[data-tx=T9]")).to_contain_text("No matching expense")
        expect(page.locator("tr[data-tx=T1] a")).to_have_count(1)             # matched through its claim
        expect(page.locator("tr[data-tx=T2] a")).to_have_count(1)             # a part payment of the same claim
        expect(page.locator("tr[data-expense]", has_text="REF0001")).to_contain_text("Reimbursed in full")   # $600 + $500 of $1,100
        page.goto(UI + "claims?tx=unmatched")
        expect(page.locator("tr[data-tx]")).to_have_count(1)
        shot(page, "claims-page")

        # The record can be removed (the claim stays with the provider), after which it can be claimed again.
        page.goto(UI)
        page.locator("tbody tr", has_text=MARKER).get_by_role("link", name="Edit").click()
        page.once("dialog", lambda d: d.accept())
        page.get_by_role("button", name="Remove claim record").click()
        page.wait_for_url(re.compile(r"msg=claim_forgotten"))
        # The provider's own history still has that claim, which matches the expense: not offered again.
        expect(page.locator("tbody tr", has_text=MARKER).locator("a.claim-link")).to_have_count(0)
        # Once the provider's history no longer has it (the stand-in is reset), a sync frees the expense.
        fake_connector(page)
        page.goto(UI + "claims")
        sync_provider_history(page)
        page.goto(UI)
        expect(page.locator("tbody tr", has_text=MARKER).locator("a.claim-link")).to_have_count(1)
    finally:
        with contextlib.suppress(Skip):
            fake_connector(page)
        remove_marked(page)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        phone = browser.new_context(**p.devices["Pixel 7"])
        page = phone.new_page()
        problems = []
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        remove_marked(page)

        step("reminders: add, see them due, resolve from an expense, next one made, reopen",
             test_reminders, page)
        step("FBT year report: taxable value, costs by pool, year links", test_fbt_report, page)
        step("cost after tax: the rate, Paid from, the list and the FBT year report", test_cost_after_tax, page)
        step("a Claim link in the list still fits a phone", test_list_with_a_claim_link_fits_a_phone, page)
        step("claims: preview, needed field, sign-in code, submit, status refresh, remove record", test_claims, page)
        step("claims: a registration renewal request, its references and declaration", test_claim_renewal, page)
        step("OneDrive page and upload field", test_onedrive_page, page)
        step("Connect OneDrive goes to Microsoft", test_connect_reaches_microsoft, page)
        step("folder browser (read-only)", test_folder_browser, page)
        step("real upload to the OneDrive test folder", test_real_upload, page)
        step("a claim sends an invoice kept in the real OneDrive", test_real_onedrive_claim, page)
        step("OneDrive file picker on the Add form", test_onedrive_picker, page)
        step("import page shows progress", test_import_page_shows_progress, page)
        # The built-in PDF viewer only exists in full Chromium, not the headless shell the rest uses.
        viewer = p.chromium.launch(channel="chromium")
        viewer.close()
        # Expected 400s from the deliberate bad submissions above aren't script errors.
        # (and the 409 of a claimed expense that the app refuses to delete)
        real = [t for t in problems if "400" not in t and "409" not in t]
        step("no script or CSP errors", lambda: (_ for _ in ()).throw(AssertionError(real)) if real else None)

        desktop = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        dash_page = desktop.new_page()
        step("dashboard renders with data and invoice links", test_dashboard, dash_page)
        step("dashboard: the Sold panel appears once a car is sold", test_sold_panel, page, dash_page)
        remove_marked(page)
        browser.close()
    print(f"\n{passed} passed, {len(failed)} failed, {len(skipped)} skipped")
    if not ONLY:     # a run of one step leaves the list of the last full (or rerun) run as it was
        with open(FAILED_FILE, "w", encoding="utf-8") as f:
            f.writelines(f"{name}\n" for name in failed)
    if failed:
        print("Run only these again: make test-browser FAILED=1")
    sys.exit(1 if failed else 0)


main()
