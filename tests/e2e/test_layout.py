"""How the pages are laid out: phones and desktops, light and dark, header, footer, list and history.

Ported from the Docker-driven suite (tests/browser/run.py), which ran against a live dev stack. These run in
process against the demo data. A phone is a Pixel 7 (the old suite's phone) unless a test says otherwise.
"""

import re
import uuid

import pytest
from playwright.sync_api import expect

from garagebooks import settings_nav
from tests.e2e.conftest import expect_layout, tick_all_wheels

PIXEL_7 = {"viewport": {"width": 412, "height": 839}, "device_scale_factor": 2.625, "is_mobile": True, "has_touch": True}
IPHONE_13 = {"viewport": {"width": 390, "height": 664}, "device_scale_factor": 3, "is_mobile": True, "has_touch": True}
phone = pytest.mark.browser_context_args(**PIXEL_7)
DESKTOP = {"width": 1280, "height": 900}      # the size the old suite's desktop steps used

INVOICE = "https://example.com/invoice-browser-test.pdf"


def fits_the_screen(page):
    """The page is no wider than the screen: nothing scrolls sideways. A phone widens its layout viewport to fit
    a page that overflows (so scrollWidth <= innerWidth is true anyway), so the page is also held to the screen's own width."""
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth") and \
        page.evaluate("document.documentElement.scrollWidth") <= page.viewport_size["width"]


def add_expense(page, base, vendor, amount="123.45", category="Tyres"):
    """Add an expense through the form, with an invoice link. the page ends on the list."""
    page.goto(base + "/new")
    page.select_option("select[name=car_id]", label="Demo Model 3")
    page.select_option("select[name=category_id]", label=category)
    tick_all_wheels(page)
    page.fill("input[name=amount]", amount)
    page.fill("input[name=vendor]", vendor)
    page.fill("input[name=invoice_url]", INVOICE)
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=saved"))
    page.goto(base + "/")          # some categories (Tyres, Service) land on their reminders page after saving


@pytest.fixture()
def phone_font(page):
    """Draw text in Liberation Sans (Arial's widths, close to the fonts phones ship) on every page this test opens.

    The page's own font stack ends in `sans-serif`, which a bare Linux box answers with DejaVu Sans: about 4% wider
    than any phone's font, enough to push a 390 px header past the screen. What these tests check is how the page
    fits a phone's text, so they pin one phone-like font rather than whatever the machine has.
    """
    # A constructed stylesheet, because the page's Content-Security-Policy refuses an inline <style>.
    page.context.add_init_script("""document.addEventListener('DOMContentLoaded', () => {
        const sheet = new CSSStyleSheet();
        sheet.replaceSync('*, *::before, *::after { font-family: "Liberation Sans", Arial, sans-serif !important; }');
        document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    });""")


@pytest.fixture()
def marker():
    """A vendor name no other test uses, so the rows of this test can be told from the demo data."""
    return f"Example Layout {uuid.uuid4().hex[:8]}"


def header_rows(page):
    """The distinct rows (by vertical centre) of the header's visible links, button and title."""
    return page.evaluate("""() => {
        const rows = new Set();
        for (const el of document.querySelectorAll('header .brand, header nav a, header .add, header button')) {
            const r = el.getBoundingClientRect();
            if (r.width && r.height) rows.add(Math.round((r.top + r.height / 2) / 10));
        }
        return rows.size;
    }""")


# Every page the header must reach, as (link text, path the page ends at).
HEADER_PAGES = [("Expenses", "/"), ("Cars", "/cars"), ("Reminders", "/reminders"), ("History", "/history"),
                ("Settings", "/settings")]


def go_via_header(page, base, name, path, narrow):
    page.goto(base + "/")
    if narrow:
        page.get_by_role("button", name="Menu").click()
    page.locator("header").get_by_role("link", name=name, exact=True).first.click()
    page.wait_for_url(re.compile(re.escape(base + path) + r"(\?.*)?$"))


@phone
@pytest.mark.parametrize("path", ["/new", "/categories"])
def test_phone_layout_has_no_sideways_scroll(page, demo, live_server, path):
    page.goto(live_server + path)
    expect_layout(page)
    assert fits_the_screen(page), path


@pytest.mark.parametrize("handset", [
    pytest.param(PIXEL_7, marks=pytest.mark.browser_context_args(**PIXEL_7), id="pixel-7"),
    pytest.param(IPHONE_13, marks=pytest.mark.browser_context_args(**IPHONE_13), id="iphone-13"),
])
def test_header_stays_tidy_on_a_phone(page, demo, live_server, handset, phone_font):
    """A phone shows the title, Cars, Reminders, Add and the menu button on one row; the rest opens from the
    button, with Settings in it, and every page can be reached."""
    page.goto(live_server + "/")
    assert header_rows(page) == 1, "the closed header should be one row"
    visible = [a.inner_text().split("\n")[0].strip() for a in page.locator("header nav a:visible").all()]
    assert visible == ["Cars", "Reminders"], visible
    button = page.get_by_role("button", name="Menu")
    assert button.get_attribute("aria-expanded") == "false"
    assert button.get_attribute("aria-controls") == "site-menu"
    assert fits_the_screen(page)
    button.click()
    assert button.get_attribute("aria-expanded") == "true"
    for name in ("Expenses", "History", "Settings"):
        expect(page.locator("header").get_by_role("link", name=name, exact=True)).to_be_visible()
    assert fits_the_screen(page)
    page.keyboard.press("Escape")
    assert button.get_attribute("aria-expanded") == "false"
    for name, path in HEADER_PAGES:
        go_via_header(page, live_server, name, path, narrow=True)


def test_header_on_a_desktop(page, demo, live_server):
    """One row: title then links on the left, Add on the right, and every page reachable."""
    page.set_viewport_size(DESKTOP)
    page.goto(live_server + "/")
    assert header_rows(page) == 1
    expect(page.get_by_role("button", name="Menu")).to_be_hidden()
    for name, path in HEADER_PAGES:
        go_via_header(page, live_server, name, path, narrow=False)
        assert header_rows(page) == 1, name


def test_settings_sidebar_on_a_desktop(page, demo, live_server):
    """The sidebar is on the left of every settings page, and leads to the others."""
    page.set_viewport_size(DESKTOP)
    page.goto(live_server + "/settings")
    side = page.locator(".settings-nav")
    expect(page.locator(".settings-toggle")).to_be_hidden()
    for name in ("Categories", "Invoice storage", "Tax", "Scheduled jobs", "General"):
        side.get_by_role("link", name=name, exact=True).click()
        expect(side.locator("[aria-current=page]")).to_have_text(name)
        assert side.bounding_box()["x"] + side.bounding_box()["width"] <= page.locator(".settings-body").bounding_box()["x"]
        assert header_rows(page) == 1, name


# Tesla words its own messages, and the Linkt import and the statement check never show one.
OWN_MESSAGES = {"Tesla invoices and service history": ("saved", "Saved."), "Linkt toll import": None,
                "Bank statement check": None}
WITH_MESSAGES = {p.label: OWN_MESSAGES.get(p.label, ("mail_connected", "Mailbox connected")) for p in settings_nav.PAGES}


@pytest.mark.parametrize("name", [name for name, message in WITH_MESSAGES.items() if message])
def test_settings_page_with_a_message_keeps_its_layout(page, demo, live_server, name):
    """A message ("Mailbox connected...") sits above the page, and moves neither the sidebar nor the page."""
    code, text = WITH_MESSAGES[name]
    page.set_viewport_size(DESKTOP)
    page.goto(live_server + "/settings")
    side, body = page.locator(".settings-side"), page.locator(".settings-body")
    side.get_by_role("link", name=name, exact=True).click()
    expect(side.locator("[aria-current=page]")).to_have_text(name)
    place = lambda: [(b["x"], b["y"], b["width"]) for b in (side.bounding_box(), body.bounding_box())]
    usual = place()
    page.goto(page.url.split("?")[0] + f"?msg={code}")
    expect(body.locator("> .notice").filter(has_text=text)).to_be_visible()
    assert place() == usual


@pytest.mark.parametrize("width", [1280, 900])
def test_tax_settings_fit_the_page(page, demo, live_server, admin, width):
    """No table on the tax page scrolls sideways, with both people's brackets (an associate lease) showing."""
    admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency, "
                  "associate_lease) VALUES (1, 'Example Finance', '2025-07-01', '2028-06-30', 36, 'monthly', true)")
    try:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(live_server + "/settings/tax")
        expect(page.locator("#tax-years table")).to_have_count(2)
        wraps = page.locator(".settings-body .table-wrap").evaluate_all("all => all.map(e => [e.clientWidth, e.scrollWidth])")
        assert all(scroll <= shown for shown, scroll in wraps), wraps
        assert fits_the_screen(page)
    finally:
        admin.execute("DELETE FROM garagebooks.lease WHERE financier = 'Example Finance'")


@phone
@pytest.mark.parametrize("path", ["/settings", "/settings/tax", "/storage"])
def test_settings_sidebar_folds_on_a_phone(page, demo, live_server, path):
    page.goto(live_server + path)
    side, button = page.locator(".settings-nav"), page.locator(".settings-toggle")
    expect(side).to_be_hidden()
    assert fits_the_screen(page), path
    button.click()
    expect(side.get_by_role("link", name="Categories")).to_be_visible()
    assert button.get_attribute("aria-expanded") == "true" and fits_the_screen(page)


def test_footer_links_to_the_docs_and_names_the_build(page, demo, live_server):
    """Every page ends with the docs link and the version: a released image names its version, a local build
    says it is a development build."""
    page.set_viewport_size(DESKTOP)
    page.goto(live_server + "/")
    footer = page.locator("footer")
    docs = footer.get_by_role("link", name="Documentation")
    assert docs.get_attribute("href") == "https://mattew124.github.io/garagebooks/"
    assert docs.get_attribute("rel") == "noopener noreferrer"
    assert re.search(r"Development build|Version \d+\.\d+\.\d+", footer.inner_text()), footer.inner_text()


@phone
def test_list_shows_key_fields_on_a_phone(page, demo, live_server, marker):
    add_expense(page, live_server, marker)
    row = page.locator(f"tr:has-text('{marker}')")
    width = page.viewport_size["width"]
    for text in ("$123.45", "Edit", "PDF"):
        box = row.get_by_text(text, exact=False).first.bounding_box()
        assert box and box["x"] >= 0 and box["x"] + box["width"] <= width, f"{text} is off-screen: {box}"
    assert fits_the_screen(page)


@phone
def test_rows_on_a_phone_show_whole_values(page, demo, live_server, marker, phone_font):
    """Rows view on a phone: the date, the category and the amount are never cut short at the usual widths."""
    add_expense(page, live_server, marker, "1234.56", "Registration")          # the longest standard category names
    add_expense(page, live_server, marker, "64990.00", "Initial purchase")
    page.goto(live_server + "/")
    page.click("[data-view-choice=rows]")
    assert page.locator(f"tr:has-text('{marker}')").count() == 2
    cut = page.evaluate("""marker => [...document.querySelectorAll('tbody tr')].filter(r => r.textContent.includes(marker))
        .flatMap(r => [...r.querySelectorAll('td.date, td.cat .chip, td.amount, td.odo, td.inv, td.actions')])
        .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.className + ': ' + e.textContent.trim())""", marker)
    assert cut == [], f"cut short: {cut}"
    assert not re.search(r"\d\d:\d\d", page.locator(f"tr:has-text('{marker}') td.date").first.inner_text())


def test_rows_keep_the_edit_link_in_line_with_the_row(page, demo, live_server, marker):
    """Rows view: the Edit cell is a table cell like the rest, so it spans the row and its link lines up with the
    date beside it. (A `display: flex` meant for button groups once turned it into a box that sat off the row.)"""
    page.set_viewport_size(DESKTOP)
    add_expense(page, live_server, marker, "1180.00", "Tyres")
    page.goto(live_server + "/")
    page.click("[data-view-choice=rows]")
    row = page.locator(f"tr:has-text('{marker}')").first
    expect(row).to_be_visible()
    assert row.locator("td.actions").evaluate("e => getComputedStyle(e).display") == "table-cell"
    cell, date = row.locator("td.actions").bounding_box(), row.locator("td.date").bounding_box()
    assert (cell["y"], cell["height"]) == (date["y"], date["height"]), f"Edit cell {cell} is off the row {date}"
    link, text = row.locator("td.actions a").bounding_box(), row.locator("td.date").evaluate(
        "e => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect().toJSON(); }")
    assert abs((link["y"] + link["height"] / 2) - (text["y"] + text["height"] / 2)) <= 2, f"Edit {link} vs date {text}"


def test_every_cell_of_a_row_sits_in_the_row(page, demo, live_server, marker):
    """Rows view: each cell of each row is a table cell that spans the row, and what is in it stays inside it.
    A stray `display` (a `flex` meant for button groups once hit the Edit cell) takes a cell out of the table
    layout, so it sits off its row."""
    page.set_viewport_size(DESKTOP)
    add_expense(page, live_server, marker, "1180.00", "Tyres")
    add_expense(page, live_server, marker, "-300.00", "Insurance")
    page.goto(live_server + "/")
    page.click("[data-view-choice=rows]")
    expect(page.locator(f"tr:has-text('{marker}')")).to_have_count(2)
    off = page.evaluate("""() => [...document.querySelectorAll('.expense-table tbody tr')].flatMap(row => {
        const top = row.getBoundingClientRect(), cells = [...row.children];
        return cells.flatMap(td => {
            const box = td.getBoundingClientRect(), name = td.className || td.tagName, problems = [];
            if (getComputedStyle(td).display !== 'table-cell') problems.push('display ' + getComputedStyle(td).display);
            if (Math.abs(box.top - top.top) > 1 || Math.abs(box.height - top.height) > 1)
                problems.push(`box y ${box.top}+${box.height} vs row ${top.top}+${top.height}`);
            for (const el of td.children) {
                const inner = el.getBoundingClientRect();
                if (inner.top < box.top - 1 || inner.bottom > box.bottom + 1) problems.push(el.tagName + ' outside the cell');
            }
            return problems.map(p => name + ': ' + p);
        });
    })""")
    assert off == [], f"cells out of line with their row: {off}"


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_desktop_look(page, demo, live_server, marker, scheme):
    """The list and the form at desktop width, light and dark."""
    page.set_viewport_size(DESKTOP)
    add_expense(page, live_server, marker, "1180.00", "Tyres")
    add_expense(page, live_server, marker, "-300.00", "Insurance")
    page.emulate_media(color_scheme=scheme)
    page.goto(live_server + "/")
    expect(page.locator("html")).to_have_attribute("data-view", "rows")     # a desktop starts on rows
    expect(page.locator(f"tr:has-text('{marker}')")).to_have_count(2)
    card = page.locator(".card.list").bounding_box()
    assert card["width"] <= DESKTOP["width"] and fits_the_screen(page)
    page.click("[data-view-choice=tiles]")
    expect(page.locator("html")).to_have_attribute("data-view", "tiles")
    page.evaluate("localStorage.clear()")
    for path in ("/new", "/categories", "/settings", "/storage"):
        page.goto(live_server + path)
        expect_layout(page)
        assert fits_the_screen(page), path


@phone
def test_history_page(page, demo, live_server, marker):
    """Add, edit and delete an expense, then see all three on the History page, newest first, with the edit
    shown as old -> new. (The log is append-only, so the entries are found by this test's own vendor.)"""
    add_expense(page, live_server, marker)
    page.locator(f"tr:has-text('{marker}') a:has-text('Edit')").first.click()
    page.fill("input[name=amount]", "200")
    page.click("button[type=submit].button")
    page.wait_for_url(re.compile(r"msg=updated"))
    page.locator(f"tr:has-text('{marker}') a:has-text('Edit')").first.click()
    page.once("dialog", lambda d: d.accept())
    page.click("button.danger")
    page.wait_for_url(re.compile(r"msg=deleted"))
    page.get_by_role("button", name="Menu").click()   # on a phone History is in the menu
    page.click("header nav a:has-text('History')")
    expect(page.locator("h1")).to_have_text("Change history")
    first = page.locator("li.change").first
    expect(first).to_contain_text("Deleted")
    expect(first).to_contain_text(marker)
    mine = page.locator(f"li.change:has-text('{marker}')")
    expect(mine).to_have_count(3)
    expect(mine.nth(1)).to_contain_text("$123.45 \u2192 $200.00")
    expect(mine.nth(2)).to_contain_text("Added")
    assert fits_the_screen(page), "sideways scroll"
    page.select_option("select[name=operation]", "delete")
    page.wait_for_url(re.compile(r"operation=delete"))
    expect(page.locator("li.change:has-text('Edited')")).to_have_count(0)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_history_desktop(page, demo, live_server, marker, scheme):
    """The History page at desktop width, light and dark."""
    page.set_viewport_size(DESKTOP)
    add_expense(page, live_server, marker)
    page.emulate_media(color_scheme=scheme)
    page.goto(live_server + "/history")
    expect(page.locator("li.change").first).to_be_visible()
    assert fits_the_screen(page)


def test_column_widths_can_be_dragged(page, demo, live_server):
    """Dragging a heading's edge changes that column only, is remembered, and a double-click undoes it."""
    page.set_viewport_size(DESKTOP)
    page.goto(live_server + "/")
    widths = lambda: page.evaluate("[...document.querySelectorAll('thead th')].map(t => Math.round(t.getBoundingClientRect().width))")
    usual = widths()
    handle = page.locator("thead th").nth(2).locator(".col-resize")       # Vendor
    box = handle.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 120, y, steps=4)
    page.mouse.up()
    wider = widths()
    assert abs(wider[2] - (usual[2] + 120)) <= 3, (usual, wider)
    assert all(abs(a - b) <= 2 for i, (a, b) in enumerate(zip(usual, wider, strict=True)) if i != 2), (usual, wider)
    assert "sort=" not in page.url, "dragging the edge must not sort the column"
    page.reload()
    assert widths() == wider, "the widths were not remembered"
    page.select_option("select[name=sort]", "amount")                      # and they survive the list being swapped
    page.wait_for_url(re.compile(r"sort=amount"))
    assert widths() == wider
    page.locator("thead th").nth(2).locator(".col-resize").focus()
    page.keyboard.press("ArrowLeft")
    assert widths()[2] == wider[2] - 16
    page.locator("thead th").nth(2).locator(".col-resize").dblclick()
    assert widths() == usual
    page.reload()
    assert widths() == usual
    page.evaluate("localStorage.clear()")
