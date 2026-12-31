"""The invoice folder on the server, in a real browser: choose the car's folder with the picker, save an expense
with a PDF, open that PDF from the list, pick it again from the Add form, and see it offered by the import.

The folder is a throwaway one (the `invoice_folder` fixture of test_forms.py), so nothing needs putting back."""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import tick_all_wheels
from tests.e2e.test_forms import invoice_folder, readable_pdf  # noqa: F401 - the fixture is used by name
from tests.e2e.test_layout import phone_font  # noqa: F401 - a fixture, used by name

LOCAL_FOLDER = "Browser test"
VENDOR = "E2E-LOCAL-FOLDER"


def no_overflow(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def import_row_on_a_phone(page, ui, car, path):
    """An import row on a phone: Notes, the period and the GST each sit on their own full-width line. The row is read
    from the PDF already in the folder (the read doesn't care that it has an expense) and put into the page."""
    size = page.viewport_size
    page.set_viewport_size({"width": 390, "height": 900})
    try:
        page.goto(ui + f"/local/import/{car}", wait_until="domcontentloaded")
        expect(page.locator("#import-status-text")).to_have_text(re.compile(r"^(Read \d+ PDF|Every PDF)"), timeout=120000)
        html = page.evaluate("""async ([url, path]) => {
            const body = new FormData();
            body.append("n", "0"); body.append("id", path); body.append("url", path);
            body.append("name", path.split("/").pop()); body.append("folder", "");
            return await (await fetch(url, {method: "POST", body})).text();
        }""", [ui + f"/local/import/{car}/read", path])
        page.evaluate("""(html) => {
            const form = document.getElementById("import-form");
            form.hidden = false;
            form.querySelector("tbody").insertAdjacentHTML("beforeend", html);
        }""", html)
        row = page.locator("#import-form tbody tr").last
        row.locator("select[name^=category_id_]").select_option(label="Registration")     # shows the period (and GST)
        boxes = {}
        for name in ("notes_", "period_start_", "period_end_", "gst_amount_"):
            box = row.locator(f"[name^={name}]").first
            if box.count() and box.is_visible():
                boxes[name] = box.bounding_box()
        assert {"notes_", "period_start_", "period_end_"} <= set(boxes), boxes
        tile = row.bounding_box()
        for name, rect in boxes.items():
            assert rect["width"] > tile["width"] * 0.6, (name, rect, tile)           # not squeezed beside another field
        tops = [round(r["y"]) for r in boxes.values()]
        assert len(set(tops)) == len(tops), f"fields share a line on a phone: {boxes}"
        no_overflow(page)
    finally:
        page.set_viewport_size(size)


def attach_to_is_readable(page, ui, car, path):
    """An import row at desktop width: "Attach to" reads as one line, with its list under it wide enough to use."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(ui + f"/local/import/{car}", wait_until="domcontentloaded")
    expect(page.locator("#import-status-text")).to_have_text(re.compile(r"^(Read \d+ PDF|Every PDF)"), timeout=120000)
    page.evaluate("""async ([url, path]) => {
        const body = new FormData();
        body.append("n", "0"); body.append("id", path); body.append("url", path);
        body.append("name", path.split("/").pop()); body.append("folder", "");
        const html = await (await fetch(url, {method: "POST", body})).text();
        const form = document.getElementById("import-form");
        form.hidden = false;
        form.querySelector("tbody").insertAdjacentHTML("beforeend", html);
    }""", [ui + f"/local/import/{car}/read", path])
    row = page.locator("#import-form tbody tr").last
    text = row.locator("label:has(select[name^=attach_]) small").bounding_box()
    select = row.locator("select[name^=attach_]").bounding_box()
    assert text["height"] < 30, f"'Attach to' is wrapped: {text}"
    assert select["width"] > 150, f"the list is too narrow to read: {select}"
    spill = row.evaluate("""(row) => [...row.querySelectorAll("td input, td select")].filter((el) => {
        const box = el.getBoundingClientRect(), cell = el.closest("td").getBoundingClientRect();
        return box.width && (box.left < cell.left - 1 || box.right > cell.right + 1);
    }).map((el) => el.name)""")
    assert spill == [], f"fields spill out of their column: {spill}"


def test_local_folder(invoice_folder, page, demo, live_server, phone_font):  # noqa: F811
    car = demo[0]
    ui = live_server
    try:
        # The storage page offers the car's folder picker.
        page.goto(ui + "/storage")
        link = page.locator("ul.folders a[href*='local/browse/']").first
        expect(page.locator("#local")).to_contain_text("Invoices are kept in")
        assert re.search(r"local/browse/(\d+)", link.get_attribute("href")).group(1) == str(car)

        # The folder picker: from the top of the mount, make the folder, use it.
        page.goto(ui + f"/local/browse/{car}")
        expect(page.locator("h1")).to_contain_text("Folder for")
        expect(page.locator("p.here code")).to_have_text("/")
        expect(page.get_by_text("⬑ Up")).to_have_count(0)                # nothing above the mounted folder
        page.fill("form.new-folder input[name=name]", LOCAL_FOLDER)
        page.click("form.new-folder button")
        expect(page.locator("p.here code")).to_have_text("/" + LOCAL_FOLDER)
        expect(page.get_by_text("⬑ Up")).to_be_visible()
        no_overflow(page)
        page.click("button:has-text('Use ')")
        page.wait_for_url(re.compile(r"/storage\?msg=folders"))
        expect(page.locator("ul.folders small").first).to_have_text(
            re.compile(rf"^Folder on this server: .*/{LOCAL_FOLDER}$"))
        expect(page.get_by_text("Import existing invoices").first).to_be_visible()
        assert (invoice_folder / ".garagebooks").is_file(), "choosing the folder should mark it as the app's"
        no_overflow(page)

        # Save an expense with a PDF: it lands in the folder, and the list links to the app's own copy.
        page.goto(ui + "/new")
        expect(page.locator("#onedrive-pick")).to_contain_text("Choose from the invoice folder")
        page.set_input_files("input[name=invoice_file]", {
            "name": "browser-test.pdf", "mimeType": "application/pdf", "buffer": readable_pdf(VENDOR + " invoice")})
        page.wait_for_load_state("networkidle")
        page.select_option("select[name=car_id]", label="Demo Model 3")
        page.select_option("select[name=category_id]", label="Tyres")
        tick_all_wheels(page)
        page.fill("input[name=amount]", "418.27")
        page.fill("input[name=vendor]", VENDOR)
        page.fill("input[name=invoice_url]", "")
        page.click("button[type=submit].button")
        page.wait_for_url(re.compile(r"msg=saved"))        # the app goes on to the reminders page for a Tyres expense
        page.goto(ui + "/")
        link = page.locator("tbody tr", has_text=VENDOR).locator("a:has-text('PDF')").first
        href = link.get_attribute("href")
        assert re.search(r"/invoice/\d+$", href), f"the list should link to the stored invoice, not {href}"
        assert any(p.suffix == ".pdf" for p in invoice_folder.rglob("*")), "no PDF was written to the folder"

        # The PDF itself: sent inline as a PDF, and the browser's own viewer draws it under the app's CSP.
        resp = page.request.get(ui + href)
        assert resp.status == 200 and resp.headers["content-type"] == "application/pdf"
        assert resp.headers["content-disposition"].startswith("inline") and resp.body().startswith(b"%PDF-")
        assert "default-src 'none'" in resp.headers["content-security-policy"]
        saved = page.request.get(ui + href + "?download=1")
        assert saved.headers["content-disposition"].startswith("attachment")

        # Clicking the link opens the app's own viewer, which draws the PDF with pdf.js under the app's CSP, so the
        # browser's PDF setting doesn't matter (the headless shell used here downloads a PDF, as a browser set to can).
        problems = []
        page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on("response", lambda r: problems.append(f"{r.status} {r.url}")
                if r.status >= 400 and not r.url.endswith("/favicon.ico") else None)
        page.goto(ui + href)
        canvas = page.locator("#pdf-viewer canvas").first
        expect(canvas).to_be_visible(timeout=15000)
        assert page.evaluate("""() => {
            const c = document.querySelector('#pdf-viewer canvas');
            const px = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
            for (let i = 0; i < px.length; i += 4) if (px[i] < 128) return true;      // some dark text
            return false;
        }"""), "the page was drawn blank"
        # It opens at the page's actual size or smaller (never blown up to the width of a big screen), says so as a
        # percentage, and zooms out to 10% and back up.
        zoom = page.locator("#pdf-zoom")
        percent = lambda: int(zoom.inner_text().rstrip("%"))        # noqa: E731
        width = lambda: canvas.bounding_box()["width"]              # noqa: E731
        opened, opened_at = percent(), width()
        assert 10 <= opened <= 100 and opened_at <= 830, (opened, opened_at)
        page.click("[data-zoom='-1']")
        page.wait_for_function("w => document.querySelector('#pdf-viewer canvas').getBoundingClientRect().width < w", arg=opened_at)
        assert percent() < opened
        for _ in range(12):
            page.click("[data-zoom='-1']")
        expect(zoom).to_have_text("10%")
        page.wait_for_function("() => document.querySelector('#pdf-viewer canvas').getBoundingClientRect().width < 100")
        page.click("[data-zoom='1']")
        expect(zoom).to_have_text("25%")
        page.click("[data-zoom='0']")                                # Fit
        expect(zoom).to_have_text(f"{opened}%")
        expect(page.locator("#pdf-status")).to_be_hidden()
        assert page.get_by_role("link", name="Download").get_attribute("href").endswith("download=1")
        assert not problems, f"the viewer reported errors: {problems}"
        page.goto(ui + "/")

        # The edit page names the stored file and offers to remove it.
        page.locator("tbody tr", has_text=VENDOR).locator("a:has-text('Edit')").first.click()
        expect(page.locator("#stored-invoice-link")).to_contain_text(VENDOR)
        expect(page.locator("input[name=remove_invoice]")).not_to_be_checked()

        # The Add form's file picker opens in the car's folder and links a PDF that is already there.
        page.goto(ui + "/new")
        expect(page.locator("#stored-invoice")).to_be_hidden()          # nothing stored yet, so nothing to show
        page.select_option("select[name=car_id]", label="Demo Model 3")      # the picker opens in this car's folder
        page.click("#onedrive-pick")
        dialog = page.locator("#onedrive-picker")
        expect(dialog).to_be_visible()
        expect(dialog.locator("#onedrive-picker-title")).to_contain_text("invoice folder")
        expect(dialog.locator("#onedrive-picker-path")).to_have_text("/" + LOCAL_FOLDER)
        dialog.get_by_role("button", name="📁 Maintenance", exact=True).click()     # where Tyres invoices go
        expect(dialog.locator("#onedrive-picker-path")).to_have_text(f"/{LOCAL_FOLDER}/Maintenance")
        dialog.locator("#onedrive-picker-list li button", has_text="📄").first.click()
        expect(dialog).not_to_be_visible()
        expect(page.locator("input[name=invoice_path]")).to_have_value(
            re.compile(rf"^/{LOCAL_FOLDER}/Maintenance/.+\.pdf$"))
        expect(page.locator("#stored-invoice")).to_be_visible()
        expect(page.locator("#stored-invoice-link")).to_have_attribute("href", re.compile(r"local/file\?path=%2F"))

        # The import reads the folder; the PDF saved above already has its expense, so it isn't offered.
        page.goto(ui + f"/local/import/{car}", wait_until="domcontentloaded")
        expect(page.locator("#import-status-text")).to_have_text(
            "Every PDF in the folder already has an expense.")      # the folder holds just the one saved above
        assert "418.27" not in page.content()

        # An import row, read from the PDF in the folder, fits a phone.
        page.goto(ui + "/new")
        page.select_option("select[name=car_id]", label="Demo Model 3")
        page.click("#onedrive-pick")
        page.locator("#onedrive-picker").get_by_role("button", name="📁 Maintenance", exact=True).click()
        page.locator("#onedrive-picker-list li button", has_text="📄").first.click()
        stored = page.locator("input[name=invoice_path]").input_value()
        import_row_on_a_phone(page, ui, car, stored)
        attach_to_is_readable(page, ui, car, stored)

        # A folder that has lost its marker is an unmounted share: nothing in it is served, even a stored invoice.
        (invoice_folder / ".garagebooks").unlink()
        gone = page.request.get(ui + href)
        assert gone.status == 404 and b"%PDF-" not in gone.body(), f"served from a folder with no marker: {gone.status}"
    finally:
        page.goto(ui + "/")
        while page.locator(f"tr:has-text('{VENDOR}') a:has-text('Edit')").count():
            page.locator(f"tr:has-text('{VENDOR}') a:has-text('Edit')").first.click()
            page.once("dialog", lambda d: d.accept())
            page.click("button.danger")
            page.wait_for_url(re.compile(r"msg=deleted"))
