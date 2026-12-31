"""Every primary page opens, cleanly, with the core layout and its demo data on it."""

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import expect_layout

# path, text that shows the page is the right one and is populated, not an empty shell
PAGES = [
    ("/", "Sample Mutual Insurance"),
    ("/new", "Vendor / shop"),
    ("/categories", "Initial purchase"),
    ("/cars", "Demo Hatchback"),
    ("/import/linkt", "Linkt history CSV file"),
    ("/import/statement", "Statement CSV file"),
    ("/reminders", "Renew registration"),
    ("/history", "Demo Model 3"),
    ("/learned", "learned"),
    ("/settings/vendors", "Vendor names"),
    ("/storage", "Invoice storage"),
    ("/settings", "Grafana dashboard URL"),
    ("/settings/invoices", "Invoice file name"),
    ("/settings/tax", "Cost after tax"),
    ("/settings/claims", "Claims"),
    ("/settings/notifications", "Notification address"),
    ("/settings/ai", "Reading with AI"),
    ("/settings/jobs", "Scheduled jobs"),
    ("/tesla", "Tesla"),
    ("/cars/1/lease", "Demo Model 3"),
    ("/cars/1/fbt", "FBT year: Demo Model 3"),
    ("/setup-fees", "Setup fees"),
]


@pytest.mark.parametrize(("path", "text"), PAGES, ids=[p for p, _ in PAGES])
def test_page_opens_with_layout_and_data(page, demo, live_server, path, text):
    response = page.goto(live_server + path)
    assert response.status == 200
    expect_layout(page)
    expect(page.locator("main")).to_contain_text(text, ignore_case=True)


def test_the_menu_reaches_every_section(page, demo, live_server):
    page.goto(live_server + "/")
    for link, heading in [("Cars", "Cars"), ("Reminders", "Reminders"), ("History", "Change history"), ("Settings", "General")]:
        page.locator("#site-menu").get_by_role("link", name=link).first.click()
        expect(page.locator("main h1").first).to_contain_text(heading)
        expect_layout(page)


def test_health_check_answers_without_the_browser_layout(page, live_server):
    response = page.goto(live_server + "/healthz")
    assert response.status == 200
    assert page.inner_text("body").strip() == "ok"


def test_unknown_page_is_a_404_not_a_crash(page, live_server):
    page.problems.expected.append("404")      # the browser logs a failed load as a console error
    response = page.goto(live_server + "/no-such-page")
    assert response.status == 404
    expect(page.locator("h1")).to_have_text("Not Found")


def test_menu_leads_with_cars_and_keeps_it_on_a_phone(page, demo, live_server):
    """Cars comes first, and on a phone it stays in the bar (with Reminders) while the rest wait behind the menu button."""
    page.goto(live_server + "/")
    names = [a.inner_text().split("\n")[0].strip() for a in page.locator("#site-menu > a").all()]
    assert names[:4] == ["Cars", "Expenses", "Reminders", "History"]
    page.set_viewport_size({"width": 375, "height": 700})
    page.goto(live_server + "/")
    menu = page.locator("#site-menu")
    expect(menu.get_by_role("link", name="Cars")).to_be_visible()
    expect(menu.get_by_role("link", name="Reminders")).to_be_visible()
    expect(menu.get_by_role("link", name="History")).to_be_hidden()
    page.click(".menu-toggle")
    expect(menu.get_by_role("link", name="Expenses")).to_be_visible()


def test_new_invoice_notices_can_be_chosen_and_start_on(page, demo, live_server):
    """The New invoice notice (from the mailbox and OneDrive scans) is one of the notices to choose, ticked at first."""
    page.goto(live_server + "/settings/notifications")
    expect(page.locator("label[for=kind-new_invoice]")).to_contain_text("New invoice found")
    expect(page.locator("#kind-new_invoice")).to_be_checked()


@pytest.mark.parametrize("path", ["/new-invoices/999999", "/new-invoices/999999/accept?token=x"], ids=["open", "accept"])
def test_a_notice_button_for_an_invoice_never_found_is_a_404(page, live_server, path):
    page.problems.expected.append("404")      # the browser logs a failed load as a console error
    assert page.goto(live_server + path).status == 404
