"""The things an owner does: add, find, change and delete an expense, keep cars and reminders, and see who did it."""

import re

from playwright.sync_api import expect

from tests.e2e.conftest import OWNER, expect_layout


def add_expense(page, base, **fields):
    page.goto(base + "/new")
    page.select_option("select[name=car_id]", label=fields.pop("car", "Demo Model 3"))
    page.select_option("select[name=category_id]", label=fields.pop("category", "Service"))
    for name, value in fields.items():
        page.fill(f"main form [name={name}]", value)
    with page.expect_navigation():
        page.click("button[type=submit].button")
    page.wait_for_load_state()


def test_add_an_expense_and_find_it_in_the_list(page, demo, live_server):
    add_expense(page, live_server, date="2025-11-20", time="09:00", amount="123.45", vendor="Example Workshop", notes="Brake check")
    page.goto(live_server + "/")         # saving a Service expense lands on its reminders page
    expect_layout(page)
    row = page.locator("tr", has_text="Example Workshop")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("123.45")


def test_the_list_filters_by_category_and_changes_layout(page, demo, live_server):
    page.goto(live_server + "/")
    expect(page.locator("tr", has_text="Sample Fuel Stop")).to_have_count(1)
    page.select_option("select[name=category]", label="Insurance")
    expect(page).to_have_url(re.compile(r"category="))
    expect(page.locator("tr", has_text="Sample Fuel Stop")).to_have_count(0)
    expect(page.locator("tr", has_text="Sample Mutual Insurance").first).to_be_visible()
    page.click("[data-view-choice=tiles]")
    expect(page.locator("html")).to_have_attribute("data-view", "tiles")
    page.evaluate("localStorage.clear()")


def test_edit_an_expense(page, demo, live_server, admin):
    expense = admin.execute("SELECT id FROM garagebooks.expense WHERE vendor = 'Sample Fuel Stop'").fetchone()["id"]
    page.goto(f"{live_server}/{expense}/edit")
    page.fill("input[name=vendor]", "Example Fuel Stop")
    page.click("button[type=submit].button")
    expect(page.locator("tr", has_text="Example Fuel Stop")).to_have_count(1)
    assert admin.execute("SELECT vendor FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()["vendor"] == "Example Fuel Stop"


def test_delete_an_expense_after_confirming(page, demo, live_server, admin):
    expense = admin.execute("SELECT id FROM garagebooks.expense WHERE vendor = 'Sample Fuel Stop'").fetchone()["id"]
    page.goto(f"{live_server}/{expense}/edit")
    page.once("dialog", lambda dialog: dialog.accept())
    page.click("button.danger")
    expect(page.locator("tr", has_text="Sample Fuel Stop")).to_have_count(0)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()["n"] == 0


def test_a_bad_amount_is_refused_with_the_form_kept(page, demo, live_server, admin):
    page.problems.expected.append("400")      # the app answers a refused form with HTTP 400; the browser logs it
    before = admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"]
    add_expense(page, live_server, date="2025-11-20", time="09:00", amount="not money", vendor="Example Workshop")
    expect(page.locator(".error").first).to_be_visible()
    expect(page.locator("input[name=vendor]")).to_have_value("Example Workshop")
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == before


def test_add_a_car(page, demo, live_server, admin):
    page.goto(live_server + "/cars")
    form = page.locator("#add-car")
    form.locator("input[name=name]").fill("Example Wagon")
    form.locator("button[type=submit]").click()
    expect(page.locator("main")).to_contain_text("Example Wagon")
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.car WHERE name = 'Example Wagon'").fetchone()["n"] == 1


def test_add_a_reminder(page, demo, live_server, admin):
    page.goto(live_server + "/reminders")
    form = page.locator("#add-reminder")
    form.locator("select[name=car_id]").select_option(label="Demo Model 3")
    form.locator("input[name=title]").fill("Wiper blades")
    form.locator("input[name=due_date]").fill("2027-01-31")
    form.locator("button[type=submit]").click()
    expect(page.locator("main")).to_contain_text("Wiper blades")
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.reminder WHERE title = 'Wiper blades'").fetchone()["n"] == 1


def test_the_history_names_the_user_the_proxy_signed_in(page, demo, live_server):
    add_expense(page, live_server, category="Insurance", date="2025-11-21", time="10:00", amount="10.00", vendor="Example Workshop")
    page.goto(live_server + "/history")
    expect(page.locator("main")).to_contain_text(OWNER)


def test_the_reminder_form_counts_the_next_due_from_how_often(page, demo, live_server):
    """Typing a frequency fills the next due; clearing it makes the reminder a one-off; a due typed over is kept."""
    page.goto(live_server + "/reminders")
    form = page.locator("#add-reminder")
    form.locator("select[name=car_id]").select_option(label="Demo Hatchback")
    form.locator("input[name=last_date]").fill("2026-03-31")
    form.locator("input[name=every_months]").fill("12")
    expect(form.locator("input[name=due_date]")).to_have_value("2027-03-31")
    expect(page.locator("#due-legend")).to_have_text("Next due")
    form.locator("input[name=every_months]").fill("")
    expect(form.locator("input[name=due_date]")).to_have_value("")
    expect(page.locator("#due-legend")).to_have_text("Due (one-off)")
    form.locator("input[name=every_months]").fill("6")
    form.locator("input[name=due_date]").fill("2027-01-15")          # typed over
    form.locator("input[name=every_months]").fill("12")
    expect(form.locator("input[name=due_date]")).to_have_value("2027-01-15")
    form.locator("input[name=title]").fill("Cabin air filter")
    form.get_by_role("button", name="Add reminder").click()
    expect(page.locator(".reminder", has_text="Cabin air filter")).to_contain_text("15 Jan 2027")
