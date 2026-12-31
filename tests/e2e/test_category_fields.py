"""Each category's own fields show for that category and no other, on the Add form, the Edit form and the import rows.

Every visible field is compared, not only the ones a test author thought of: a new field with no rule for when it
shows appears under every category, and fails here until it is listed below (ALWAYS, or the categories it is for)."""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.test_forms import invoice_folder, readable_pdf  # noqa: F401 - the fixture is used by name

ALWAYS = {"car_id", "category_id", "date", "time", "amount", "odometer_km", "vendor", "location", "invoice_url", "notes"}
WHEN_DONE = {"service_date", "service_time"}
# Asked only once some, not all, wheels are ticked (test_further_times_are_offered_only_while_wheels_are_left).
FURTHER = {"visit_date", "visit_time", "visit_odometer", "visit_wheels"}
BY_CATEGORY = {
    "Initial purchase": set(),
    "Insurance": {"period_start", "period_end"},
    "Registration": {"period_start", "period_end", "gst_amount", "card_payment_ref", "bpay_biller_code", "bpay_ref"},
    "Tyres": {"wheels"} | WHEN_DONE,
    "Service": {"service_item"} | WHEN_DONE,
    "Charging": set(),
    "Fuel": {"litres", "unit_price", "fuel_type", "partial", "missed"},
}
CAR_FOR = {"Fuel": "Demo Hatchback"}      # the rest are offered for the electric car

# The names of the fields a person can see in `root`, without their row or item numbers. A closed <details> (payment
# references) is opened first: what it holds is offered.
VISIBLE = """(root) => {
    root.querySelectorAll("details").forEach((d) => { d.open = true; });
    return [...new Set([...root.querySelectorAll("input, select, textarea")]
        .filter((el) => el.name && el.type !== "hidden" && el.checkVisibility())
        .map((el) => el.name.replace(/(_\\d+)+$/, "")))];
}"""


def visible(page, selector):
    return set(page.locator(selector).evaluate(VISIBLE))


def choose(page, category):
    page.select_option("select[name=car_id]", label=CAR_FOR.get(category, "Demo Model 3"))
    page.select_option("select[name=category_id]", label=category)


def test_every_category_is_listed_here(admin, demo):
    names = {r["name"] for r in admin.execute("SELECT name FROM garagebooks.category")}
    assert names == set(BY_CATEGORY), "say which fields the new category shows"


def test_the_add_form_shows_each_categorys_fields_and_no_others(page, demo, live_server):
    page.goto(live_server + "/new")
    # Forwards and back, so a field that shows but is never hidden again is caught too.
    for category in [*BY_CATEGORY, *reversed(BY_CATEGORY)]:
        choose(page, category)
        assert visible(page, "#expense-form") == ALWAYS | BY_CATEGORY[category], category


@pytest.mark.parametrize("category", list(BY_CATEGORY))
def test_the_edit_form_shows_each_categorys_fields_and_no_others(page, demo, live_server, admin, category):
    car = admin.execute("SELECT id FROM garagebooks.car WHERE name = %s", (CAR_FOR.get(category, "Demo Model 3"),)).fetchone()
    eid = admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) SELECT %s, id, now(), 10 "
                        "FROM garagebooks.category WHERE name = %s RETURNING id", (car["id"], category)).fetchone()["id"]
    page.goto(f"{live_server}/{eid}/edit")
    assert visible(page, "#expense-form") == ALWAYS | BY_CATEGORY[category]


def tick(page, scope, *wheels):
    for wheel in wheels:
        page.locator(scope).get_by_title(wheel, exact=True).click()


def test_further_times_are_offered_only_while_wheels_are_left(page, demo, live_server):
    page.goto(live_server + "/new")
    choose(page, "Tyres")
    assert not visible(page, "#expense-form") & FURTHER
    tick(page, "[data-wheels-field]", "Front left", "Front right")
    assert visible(page, "#expense-form") >= FURTHER
    expect(page.locator("[data-visit-subject]").first).to_have_text("Tyres done")
    tick(page, "[data-wheels-field]", "Rear left", "Rear right")
    assert not visible(page, "#expense-form") & FURTHER


def test_a_services_brakes_name_their_wheels_and_offer_further_times(page, demo, live_server):
    page.goto(live_server + "/new")
    choose(page, "Service")
    item = page.locator("#service-fields .service-item", has_text="Brakes").first
    item.get_by_label("Brakes", exact=True).check()
    expect(item.locator(".wheels-for")).to_have_text("Brakes done on:")
    assert not visible(page, "#service-when") & FURTHER
    item.get_by_title("Front left").click()
    assert visible(page, "#service-when") >= FURTHER
    expect(page.locator("[data-visit-subject]").first).to_have_text("Brakes done")
    item.get_by_label("Brakes", exact=True).uncheck()
    assert not visible(page, "#service-when") & FURTHER


def test_the_form_wont_send_without_wheels_or_with_a_future_service_date(page, demo, live_server):
    page.goto(live_server + "/new")
    choose(page, "Tyres")
    page.fill("input[name=amount]", "10")
    page.click("button[type=submit].button")
    assert page.url.endswith("/new")
    assert page.eval_on_selector("[data-wheels-field] input", "(box) => box.validationMessage") == "Tick which wheels were done."
    page.fill("input[name=service_date]", "2999-01-01")
    assert not page.eval_on_selector("input[name=service_date]", "(el) => el.validity.valid")


def odometer_stub(page):
    """Make the electric car one TeslaMate tracks, and answer its odometer by the date asked. -> what was asked."""
    asked = []

    def answer(route):
        asked.append(route.request.url)
        route.fulfill(json={"odometer_km": 61000 if "date=2026-12-05" in route.request.url else 59000})
    page.route("**/api/odometer?*", answer)
    return asked


def test_the_odometer_follows_the_service_date_and_each_further_time_can_fill_its_own(page, demo, live_server):
    page.goto(live_server + "/new")
    odometer_stub(page)
    page.eval_on_selector_all("select[name=car_id] option", "(os) => os.forEach((o) => { o.dataset.teslamate = '1'; })")
    choose(page, "Tyres")
    page.fill("input[name=service_date]", "2026-12-05")
    page.locator("input[name=service_date]").dispatch_event("change")
    expect(page.locator("input[name=odometer_km]")).to_have_value("61000")
    tick(page, "[data-wheels-field]", "Front left")
    page.fill("input[name=visit_date_0]", "2026-12-05")
    page.locator("[data-visit-fill]").first.click()
    expect(page.locator("input[name=visit_odometer_0]")).to_have_value("61000")


def test_an_import_row_shows_each_categorys_fields_and_no_others(invoice_folder, page, demo, live_server):  # noqa: F811
    folder = invoice_folder / "Browser test"
    folder.mkdir()
    (folder / "notice.pdf").write_bytes(readable_pdf("Example Garage Pty Ltd Tax Invoice Total $80.00"))
    car = demo[0]
    page.request.post(f"{live_server}/local/folders/{car}", form={"folder_id": "/Browser test"}, headers={"Origin": live_server})
    page.goto(f"{live_server}/local/import/{car}", wait_until="domcontentloaded")
    expect(page.locator("#import-status-text")).to_have_text(re.compile(r"^(Read \d+ PDF|Every PDF)"), timeout=120000)
    row = "#row-0"
    select = f"{row} select[name=category_id_0]"
    offered = [c for c in BY_CATEGORY if c != "Fuel"]          # the electric car's
    conditional = set().union(*BY_CATEGORY.values())
    page.select_option(select, label="Initial purchase")
    common = visible(page, row)
    assert not common & (conditional - {"odometer_km"}), common
    for category in [*offered, *reversed(offered)]:
        page.select_option(select, label=category)
        # A row has no payment references (they are carried unseen), and one date for when the work was done.
        mine = BY_CATEGORY[category] - {"card_payment_ref", "bpay_biller_code", "bpay_ref"}
        assert visible(page, row) == common | mine, category


def test_an_import_rows_service_time_rereads_the_odometer(invoice_folder, page, demo, live_server):  # noqa: F811
    folder = invoice_folder / "Browser test"
    folder.mkdir()
    (folder / "notice.pdf").write_bytes(readable_pdf("Example Garage Pty Ltd Tax Invoice Total $80.00"))
    car = demo[0]
    page.request.post(f"{live_server}/local/folders/{car}", form={"folder_id": "/Browser test"}, headers={"Origin": live_server})
    page.goto(f"{live_server}/local/import/{car}", wait_until="domcontentloaded")
    expect(page.locator("#import-status-text")).to_have_text(re.compile(r"^(Read \d+ PDF|Every PDF)"), timeout=120000)
    asked = odometer_stub(page)
    page.select_option("#row-0 select[name=category_id_0]", label="Service")
    page.fill("#row-0 input[name=service_date_0]", "2026-12-05")
    page.fill("#row-0 input[name=service_time_0]", "09:30")
    page.locator("#row-0 input[name=service_time_0]").dispatch_event("change")
    expect(page.locator("#row-0 input[name=odometer_km_0]")).to_have_value("61000")
    assert "time=09%3A30" in asked[-1]
