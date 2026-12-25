"""Each category's own fields show for that category and no other, on the Add form, the Edit form and the import rows.

Every visible field is compared, not only the ones a test author thought of: a new field with no rule for when it
shows appears under every category, and fails here until it is listed below (ALWAYS, or the categories it is for)."""

import re

import pytest
from playwright.sync_api import expect

from tests.e2e.test_forms import invoice_folder, readable_pdf  # noqa: F401 - the fixture is used by name

ALWAYS = {"car_id", "category_id", "date", "time", "amount", "odometer_km", "vendor", "location", "invoice_url", "notes"}
WHEN_DONE = {"service_date", "service_time", "visit_date", "visit_time", "visit_odometer"}
BY_CATEGORY = {
    "Initial purchase": set(),
    "Insurance": {"period_start", "period_end"},
    "Registration": {"period_start", "period_end", "gst_amount", "card_payment_ref", "bpay_biller_code", "bpay_ref"},
    "Tyres": {"wheels", "visit_wheels"} | WHEN_DONE,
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


def test_a_services_further_times_ask_which_wheels_only_for_a_per_wheel_item(page, demo, live_server):
    page.goto(live_server + "/new")
    choose(page, "Service")
    brakes = page.locator("#service-fields").get_by_label("Brakes", exact=True)
    brakes.check()
    assert "visit_wheels" in visible(page, "#service-when")
    brakes.uncheck()
    assert "visit_wheels" not in visible(page, "#service-when")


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
        mine = BY_CATEGORY[category] - {"card_payment_ref", "bpay_biller_code", "bpay_ref", "service_time",
                                        "visit_date", "visit_time", "visit_odometer", "visit_wheels"}
        assert visible(page, row) == common | mine, category
