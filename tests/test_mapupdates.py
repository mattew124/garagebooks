"""Škoda infotainment map updates: the portal is asked about a car's VIN, and a release not seen before
becomes a reminder. The pages here copy the portal's layout with invented maps."""

from datetime import date

import pytest

from garagebooks import mapupdates
from tests.test_reminders import ORIGIN, connect, start

VIN = "TMBZZZ000X0000000"      # invented


URL = "https://download.updateportal.skoda-auto.com/maps/EXAMPLE_203001.zip"


def page(*maps, system="Amundsen", url=URL):
    blocks = "".join(f'<div class="map-wrapper" style="display:block;">\n<h4>{name}</h4>\n'
                     f"<small>Valid since CW {week}</small>\n<div><small>Use an empty SD card with a capacity at least\n"
                     "<b>32 GB</b></small></div></div>\n<table><tr><td><img /></td></tr><tr><td style=\"x\">\n"
                     "<small>Andorra, Spain</small></td></tr><tr><td><div class=\"map-download-btn\" "
                     f"onclick=\"showEula(event, '{url}', 'EXAMPLE_203001', 'Map')\">\n<i></i>\n17.00GB (zip)\n</div></td></tr></table>"
                     for name, week in maps)
    return f"<html><h2>Update of your system {system}</h2>{blocks}<h4>Radio station logos</h4></html>"


NOT_FOUND = ('<h2>Update of your system </h2><div class="alert bg-white">\n'
             "    Information on this VIN was not found.\n</div>")


def test_the_maps_and_their_system_are_read_from_the_page():
    found = mapupdates.parse(page(("ECE 1 2030.1", "6/2030"), ("ECE &amp; 2 2030.1", "45/2030")))
    assert found.system == "Amundsen"
    assert [(m.name, m.week) for m in found.maps] == [("ECE 1 2030.1", "6/2030"), ("ECE & 2 2030.1", "45/2030")]
    first = found.maps[0]
    assert (first.sd_card, first.countries, first.package, first.size, first.url) == (
        "32 GB", "Andorra, Spain", "EXAMPLE_203001", "17.00GB (zip)", URL)


def test_a_vin_the_portal_does_not_know_has_no_maps():
    assert mapupdates.parse(NOT_FOUND) is None


@pytest.mark.parametrize("text", ["", "<html>Down for maintenance</html>", "<h2>Update of your system Columbus</h2>"],
                         ids=["empty", "other page", "system with no maps"])
def test_a_page_of_another_shape_is_an_error_not_no_update(text):
    with pytest.raises(mapupdates.MapError):
        mapupdates.parse(text)


@pytest.mark.parametrize("vin,ok", [(VIN, True), (VIN.lower(), True), ("XW8ZZZ000X0000000", True),
                                    ("JF1ZZZ000X0000000", False), ("TMB/../etc", False), (None, False)],
                         ids=["czech", "lower case", "russian", "another make", "not a vin", "none"])
def test_only_a_skoda_vin_is_looked_up(vin, ok):
    assert mapupdates.eligible(vin) is ok


class Portal:
    def __init__(self):
        self.pages, self.asked = [], []

    def __call__(self, vin):
        self.asked.append(vin)
        answer = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def setup(empty_db, monkeypatch):
    portal = Portal()
    monkeypatch.setattr(mapupdates, "http", portal)
    client = start(empty_db, monkeypatch)
    client.post("/cars", data={"name": "Wagon", "kind": "ICE"}, headers=ORIGIN)
    with connect(empty_db) as conn:
        car_id = conn.execute("UPDATE garagebooks.car SET vin = %s RETURNING id", (VIN,)).fetchone()["id"]
    return client, empty_db, car_id, portal


def switch(client, car_id, on="1"):
    return client.post(f"/reminders/maps/{car_id}", data={"on": on}, headers=ORIGIN)


def reminders_of(db_url):
    with connect(db_url) as conn:
        return conn.execute("SELECT title, notes, due_date FROM garagebooks.reminder ORDER BY id").fetchall()


def run_job(db_url, portal, today=date(2030, 3, 1)):
    with connect(db_url) as conn:
        return mapupdates.run(conn, portal, today)


def test_nothing_is_sent_until_the_car_is_switched_on(setup):
    client, db_url, _car_id, portal = setup
    assert "Check for map updates" in client.get("/reminders").get_data(as_text=True)
    assert run_job(db_url, portal) == "no car is checked"
    assert portal.asked == [] and reminders_of(db_url) == []


def test_switching_on_checks_at_once_and_only_a_new_release_makes_another_reminder(setup):
    client, db_url, car_id, portal = setup
    portal.pages = [page(("ECE 1 2030.1", "6/2030"))]
    assert switch(client, car_id).status_code == 303
    assert portal.asked == [VIN]
    [first] = reminders_of(db_url)
    assert first["title"] == "Map update: Amundsen ECE 1 2030.1"
    assert "CW 6/2030" in first["notes"] and mapupdates.PORTAL in first["notes"] and VIN not in first["notes"]

    assert run_job(db_url, portal) == "no new maps"
    assert len(reminders_of(db_url)) == 1

    portal.pages = [page(("ECE 1 2030.2", "30/2030"))]
    assert run_job(db_url, portal, date(2030, 8, 1)) == "1 reminder added"
    second = reminders_of(db_url)[1]
    assert (second["title"], second["due_date"]) == ("Map update: Amundsen ECE 1 2030.2", date(2030, 8, 1))


def test_switched_off_the_car_is_no_longer_asked_about(setup):
    client, db_url, car_id, portal = setup
    portal.pages = [NOT_FOUND]
    switch(client, car_id)
    assert "has no maps for this VIN" in client.get("/reminders").get_data(as_text=True)
    switch(client, car_id, "0")
    portal.asked.clear()
    run_job(db_url, portal)
    assert portal.asked == [] and reminders_of(db_url) == []


def test_a_portal_that_cannot_be_read_says_so_and_adds_nothing(setup):
    client, db_url, car_id, portal = setup
    portal.pages = [mapupdates.MapError("The Škoda portal couldn't be reached.")]
    assert switch(client, car_id).status_code == 303
    assert "couldn&#39;t be reached" in client.get("/reminders").get_data(as_text=True)
    with pytest.raises(mapupdates.jobs.JobError):
        run_job(db_url, portal)
    assert reminders_of(db_url) == []


@pytest.mark.parametrize("change", ["vin = 'JF1ZZZ000X0000000'", "vin = NULL", "sold_at = now(), sale_price = 1"],
                         ids=["another make", "no vin", "sold"])
def test_a_car_that_cannot_be_checked_is_not_offered_or_asked_about(setup, change):
    client, db_url, car_id, portal = setup
    with connect(db_url) as conn:
        conn.execute(f"UPDATE garagebooks.car SET map_check = true, {change}")
    assert "map updates" not in client.get("/reminders").get_data(as_text=True).lower()
    assert switch(client, car_id).status_code == 404
    run_job(db_url, portal)
    assert portal.asked == []


def test_the_job_is_scheduled_weekly(setup):
    client, *_ = setup
    assert client.application.extensions["scheduler"].jobs["map_updates"].every.days == 7


def test_several_new_maps_make_one_reminder_with_a_short_title():
    found = mapupdates.parse(page(*((f"ECE {n} 2030.1", "6/2030") for n in range(1, 9))))
    made = mapupdates.reminder_for(1, found, list(found.maps), date(2030, 3, 1))
    assert made["title"] == "Map update: Amundsen ECE 1 2030.1 and 7 more"
    assert all(m.name in made["notes"] for m in found.maps)


@pytest.mark.parametrize("package,version,region", [("HIGH2_P433_ROW_202545", "P433", "ROW"),
                                                    ("HIGH12_P310_EU_202245", "P310", "EU"), ("STD2_2610_EU1_2026", "", ""), ("", "", "")],
                         ids=["ROW", "EU", "another naming", "none"])
def test_the_version_the_car_shows_is_read_from_the_package_name(package, version, region):
    url = f"https://download.updateportal.skoda-auto.com/maps/{package}.zip" if package else ""
    [m] = mapupdates.parse(page(("MRM 2030", "45/2030"), url=url).replace("EXAMPLE_203001", package)).maps
    assert (m.version, m.region) == (version, region)
    title = mapupdates.reminder_for(1, mapupdates.Found("Columbus", (m,)), [m], date(2030, 3, 1))["title"]
    assert title == "Map update: Columbus MRM 2030" + (f" ({version})" if version else "")
