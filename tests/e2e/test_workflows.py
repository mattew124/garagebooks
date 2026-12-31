"""The things an owner does: add, find, change and delete an expense, keep cars and reminders, and see who did it."""

import json
import re
from datetime import date, timedelta

from playwright.sync_api import expect

from garagebooks import mapupdates
from tests.forms import form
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


def test_add_a_fill_up_found_on_a_bank_statement(page, demo, live_server, admin):
    page.goto(live_server + "/import/statement")
    page.set_input_files("input[name=file]", files=[{"name": "statement.csv", "mimeType": "text/csv",
                                                    "buffer": b"30/10/2025,-92.40,Sample Fuel Stop\n"
                                                              b"20/11/2025,-55.00,Shell (Exampleton)\n"}])
    page.click("button:has-text('Read the file')")
    expect(page.locator("#matched tr", has_text="Sample Fuel Stop")).to_have_count(1)
    row = page.locator("#missing tr", has_text="Shell (Exampleton)")
    row.locator("input[type=checkbox]").check()
    row.locator("select").select_option(label="Demo Hatchback")
    page.click("button:has-text('Save ticked')")
    expect(page.locator("main")).to_contain_text("Added 1 fill-up from the bank statement.")
    saved = admin.execute("SELECT vendor, place, litres FROM garagebooks.expense WHERE amount = 55.00").fetchone()
    assert (saved["vendor"], saved["place"], saved["litres"]) == ("Shell", "Exampleton", None)


PIXEL = bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63fcffff3f0300"
                      "0506010f1e4d2c0000000049454e44ae426082")


def test_choose_the_station_of_a_matched_payment_on_the_map(page, demo, live_server, admin):
    """One choice for a retailer's payments in a suburb: a listed station, or a spot clicked on the map."""
    admin.execute("UPDATE garagebooks.expense SET place = 'Exampleton, QLD', latitude = NULL, longitude = NULL "
                  "WHERE vendor = 'Sample Fuel Stop'")
    stations = {"centre": [-30.19, 150.69], "stations": [
        {"name": "BP Exampleton", "road": "Sample Creek Road", "url": "https://www.openstreetmap.org/node/2",
         "point": [-30.2, 150.7], "match": True}]}
    page.route("**/import/statement/stations/lookup*", lambda route: route.fulfill(json=stations))
    page.route("https://tile.openstreetmap.org/**", lambda route: route.fulfill(body=PIXEL, content_type="image/png"))
    page.goto(live_server + "/import/statement")
    page.set_input_files("input[name=file]", files=[{"name": "statement.csv", "mimeType": "text/csv",
                                                    "buffer": b"30/10/2025,-92.40,BP (Exampleton)\n"}])
    page.click("button:has-text('Read the file')")
    page.click("button:has-text('Find the stations')")
    row = page.locator("#station-groups tbody tr")
    expect(row.locator("input[type=radio]").first).to_be_checked()          # the one BP station is the likely one
    expect(row.locator("a", has_text="on the map")).to_have_attribute("href", "https://www.openstreetmap.org/node/2")
    row.locator("button.pick-on-map").click()
    expect(page.locator("#station-map")).to_be_visible()
    page.locator("#station-map").click(position={"x": 200, "y": 150})
    expect(row.locator(".chosen")).to_contain_text("on the map")
    page.click("button:has-text('Set the points')")
    expect(page.locator("main")).to_contain_text("Set the map point of 1 fill-up.")
    saved = admin.execute("SELECT latitude, longitude FROM garagebooks.expense WHERE vendor = 'Sample Fuel Stop'").fetchone()
    assert saved["latitude"] is not None and saved["longitude"] is not None


def test_pick_a_suggested_address(page, demo, live_server, admin):
    """The address picked from the list is what is saved, with its point on the map."""
    place = "12 Sample Creek Road, Exampleton, NSW 2999"
    page.route("**/places/suggest*", lambda route: route.fulfill(
        json={"suggestions": [{"label": place, "point": "-30.200000, 150.700000"}]}))
    expense = admin.execute("SELECT id FROM garagebooks.expense WHERE vendor = 'Sample Fuel Stop'").fetchone()["id"]
    page.goto(f"{live_server}/{expense}/edit")
    page.fill("input[name=location]", "12 Sample")
    expect(page.get_by_role("option", name=place)).to_be_visible()
    page.press("input[name=location]", "ArrowDown")
    page.press("input[name=location]", "Enter")             # picks the address; the form isn't sent
    expect(page.locator("input[name=location]")).to_have_value(place)
    expect(page.get_by_role("listbox")).to_be_hidden()
    page.click("button[type=submit].button")
    expect(page.locator("main")).to_contain_text("Sample Fuel Stop")
    saved = admin.execute("SELECT place, latitude FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()
    assert saved["place"] == place and float(saved["latitude"]) == -30.2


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


def test_resolving_without_an_expense_keeps_the_history_on_the_next_one(page, demo, live_server, admin):
    count = "SELECT count(*) AS n FROM garagebooks.expense"
    before = admin.execute(count).fetchone()["n"]
    page.goto(live_server + "/reminders")
    card = page.locator('.reminder[data-title="Renew registration"]:not([data-status="resolved"])')
    card.locator("summary", has_text="Resolve").click()
    card.get_by_role("button", name="Resolve").click()
    card.get_by_text("Done 1 time before").click()
    expect(card.locator(".history li")).to_contain_text("Resolved without an expense.")
    assert admin.execute(count).fetchone()["n"] == before


def test_check_a_skoda_for_map_updates(page, demo, live_server, admin, monkeypatch):
    monkeypatch.setattr(mapupdates, "http", lambda vin: (
        '<h2>Update of your system Amundsen</h2><div class="map-wrapper"><h4>ECE 1 2030.1</h4>'
        "<small>Valid since CW 6/2030</small></div>"))
    car = admin.execute("SELECT id FROM garagebooks.car WHERE name = 'Demo Model 3'").fetchone()["id"]
    try:
        admin.execute("UPDATE garagebooks.car SET vin = 'TMBZZZ000X0000000' WHERE id = %s", (car,))
        page.goto(live_server + "/reminders")
        card = page.locator("#map-updates")
        card.get_by_role("button", name="Check for map updates").click()
        expect(card).to_contain_text("Latest: ECE 1 2030.1")
        expect(page.locator(".reminder", has_text="Map update: Amundsen ECE 1 2030.1")).to_be_visible()
        card.get_by_role("button", name="Turn off weekly check").click()
        expect(card.get_by_role("button", name="Check for map updates")).to_be_visible()
    finally:
        admin.execute("UPDATE garagebooks.car SET vin = NULL, map_check = false, map_seen = '{}', map_checked_at = NULL,"
                      " map_result = NULL WHERE id = %s", (car,))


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


def test_clicking_an_expense_opens_it_for_viewing(page, demo, live_server):
    """A click anywhere on a row or tile (not on a link of its own) opens the read-only page; Edit is still there."""
    page.goto(live_server + "/")
    row = page.locator("tr[data-expense]", has_text="Sample Mutual Insurance").first
    row.locator("td.cat").click()
    expect(page).to_have_url(re.compile(r"/\d+(\?.*)?$"))
    expect(page.locator("main h1")).to_contain_text("Expense")
    expect(page.locator("main")).to_contain_text("Sample Mutual Insurance")
    page.get_by_role("link", name="Edit").first.click()
    expect(page).to_have_url(re.compile(r"/\d+/edit"))


def test_fuel_types_are_edited_on_the_categories_page_and_chosen_on_a_fill_up(page, demo, live_server):
    """Add a type, see it on the Add form's fuel type list, rename it, then delete it."""
    page.goto(live_server + "/categories")
    section = page.locator("#fuel-types")
    expect(section).to_be_visible()
    page.fill("form[action$='/categories/fuel-types'] input[name=name]", "Premium Diesel")
    page.click("form[action$='/categories/fuel-types'] button")
    expect(page.locator("#fuel-types ~ ul input[value='Premium Diesel']")).to_have_count(1)
    page.goto(live_server + "/new")
    expect(page.locator("select[name=fuel_type] option", has_text="Premium Diesel")).to_have_count(1)
    page.goto(live_server + "/categories")
    row = page.locator("li[id^=fuel-type-]", has=page.locator("input[value='Premium Diesel']"))
    row.locator("input[name=name]").fill("Diesel Plus")
    row.get_by_role("button", name="Rename").click()
    expect(page.locator("input[value='Diesel Plus']")).to_have_count(1)
    page.once("dialog", lambda d: d.accept())
    page.locator("li[id^=fuel-type-]", has=page.locator("input[value='Diesel Plus']")).get_by_role("button", name="Delete Diesel Plus").click()
    expect(page.locator("input[value='Diesel Plus']")).to_have_count(0)


def test_a_map_download_updates_its_own_progress(page, demo, live_server, admin):
    car = admin.execute("SELECT id FROM garagebooks.car WHERE name = 'Demo Model 3'").fetchone()["id"]
    url = "https://download.updateportal.skoda-auto.com/maps/EXAMPLE_203001.zip"
    details = json.dumps({"system": "Columbus", "maps": [{"name": "MRM 2030", "week": "45/2030", "url": url, "version": "",
                          "region": "", "size": "17.00GB (zip)", "sd_card": "32 GB", "package": "", "countries": ""}]})
    try:
        admin.execute("UPDATE garagebooks.car SET vin = 'TMBZZZ000X0000000', map_check = true, map_details = %s WHERE id = %s",
                      (details, car))
        admin.execute("INSERT INTO garagebooks.map_download (file, state, done_bytes, total_bytes) "
                      "VALUES ('EXAMPLE_203001.zip', 'running', 10, 100)")
        page.goto(live_server + "/reminders")
        card = page.locator("#map-updates")
        expect(card).to_contain_text("10%")
        admin.execute("UPDATE garagebooks.map_download SET done_bytes = 60, updated_at = now()")
        expect(card).to_contain_text("60%", timeout=10000)
        admin.execute("UPDATE garagebooks.map_download SET state = 'done', done_bytes = 100, updated_at = now()")
        expect(card).to_contain_text("Downloaded to the maps folder", timeout=10000)
    finally:
        admin.execute("DELETE FROM garagebooks.map_download")
        admin.execute("UPDATE garagebooks.car SET vin = NULL, map_check = false, map_details = NULL WHERE id = %s", (car,))


def test_add_a_reminder_to_every_car(page, demo, live_server, admin):
    page.goto(live_server + "/reminders")
    form = page.locator("#add-reminder")
    form.locator("input[name=title]").fill("Check tyre pressures")
    form.locator("input[name=every_months]").fill("1")
    form.locator("select[name=car_id]").select_option("all")
    expect(form.locator("input[name=due_date]")).to_have_value("")          # each car's own, worked out on saving
    form.get_by_role("button", name="Add reminder").click()
    expect(page.locator(".car-reminders .reminder", has_text="Check tyre pressures").first).to_be_visible()
    got = admin.execute("SELECT count(DISTINCT car_id) AS n FROM garagebooks.reminder WHERE title = 'Check tyre pressures'").fetchone()["n"]
    assert got == admin.execute("SELECT count(*) AS n FROM garagebooks.car WHERE sold_at IS NULL").fetchone()["n"]


def test_the_jobs_page_moves_fill_ups_to_their_station_and_says_what_it_did(page, demo, live_server):
    """Settings > Scheduled jobs > Fuel station points: the button runs one batch and reports it, whatever it found."""
    page.goto(live_server + "/settings/jobs")
    with page.expect_navigation():
        page.get_by_role("button", name="Move fill-ups to their station").click()
    expect(page.locator(".settings-body > .notice")).to_contain_text("moved to their petrol station")


def test_the_odometer_is_estimated_from_recent_readings_for_a_car_teslamate_does_not_track(page, demo, live_server):
    page.goto(live_server + "/new")
    page.select_option("select[name=car_id]", label="Demo Hatchback")
    page.fill("input[name=date]", "2025-11-10")
    page.fill("input[name=time]", "09:00")
    page.click("#estimate-odometer")
    expect(page.locator("#odometer-hint")).to_contain_text("Estimated from this car's recent readings")
    estimate = float(page.input_value("input[name=odometer_km]"))
    assert 81020 < estimate < 83000            # carried on past the last reading at the pace of the earlier ones
    page.fill("input[name=date]", "2015-01-01")                                 # no reading within 90 days of it
    page.click("#estimate-odometer")
    expect(page.locator("#odometer-hint")).to_contain_text("Not enough readings")


def test_set_up_an_odometer_declaration_preview_and_file_it(page, demo, live_server, admin):
    admin.execute("DELETE FROM garagebooks.lease WHERE car_id = 1")
    admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency)"
                  " VALUES (1, 'Example Finance', current_date - 365, current_date + 365, 24, 'weekly')")
    page.goto(live_server + "/cars/1/fbt")                                      # home charging in cents per km this year
    page.select_option("#charging select[name=method]", label="Cents per km")
    page.click("button:has-text('Save claim method')")
    expect(page.locator("#charging-method")).to_have_text("cents per km")
    admin.execute("INSERT INTO garagebooks.car_charging_method VALUES (1, 2020, 'per_km') ON CONFLICT DO NOTHING")   # and before
    page.goto(live_server + "/settings/claims")
    page.set_input_files("input[name=template]",
                         files=[{"name": "declaration.pdf", "mimeType": "application/pdf", "buffer": form()}])
    page.click("button:has-text('Upload form')")
    expect(page.locator("main")).to_contain_text("Form uploaded")
    page.get_by_label("Demo Model 3").check()
    reading = admin.execute("SELECT km FROM garagebooks.odometer_reading WHERE car_id = 1 ORDER BY read_at DESC LIMIT 1").fetchone()
    admin.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (1, now() - interval '1 minute', %s)",
                  ((reading["km"] if reading else 0) + 90_000,))
    page.fill("input[name=previous_date_1]", (date.today() - timedelta(days=200)).isoformat())
    page.fill("input[name=previous_odometer_1]", "100")
    page.uncheck("input[name=email_on]")
    page.uncheck("input[name=split_on]")
    for field, source in (("Start date", "Opening date"), ("Start km", "Opening odometer"),
                          ("End date", "Closing date"), ("End km", "Closing odometer")):
        page.select_option(f'select[name="source:{field}"]', label=source)
    page.click("button:has-text('Save declarations')")
    expect(page.locator("main")).to_contain_text("Settings saved")

    page.goto(live_server + "/claims")
    page.click("a:has-text('Preview')")
    expect(page.locator("main")).to_contain_text("Form.pdf")
    expect(page.locator("main")).to_contain_text("Nothing has been saved")
    page.goto(live_server + "/claims")
    page.click("button:has-text('Send now')")
    expect(page.locator("main h1")).to_have_text("Send this declaration?")
    page.click("button:has-text('File it')")
    row = page.locator("#history tbody tr")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Filed (not emailed)")
    with page.expect_download() as download:
        row.locator("a").first.click()
    assert download.value.suggested_filename.endswith("Form.pdf")
