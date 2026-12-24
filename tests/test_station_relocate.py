"""Fuel expenses already saved are moved to their petrol station's own point, and a station's suburb stays out of
its vendor name. Addresses and coordinates are invented; nothing reaches the network."""
import io
from decimal import Decimal

import pytest

from garagebooks import places, vendors
from tests.test_app import ORIGIN, category_id
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_llm import turn_on, web  # noqa: F401 - fixtures
from tests.test_llm_photo import FUEL, read_photo, reset  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")
STREET = "12 Sample Creek Road, Exampleton, QLD 4000"


class Stations:
    """A lookup that knows some stations: {(street address, name in lower case): (lat, lon)}."""

    def __init__(self, known):
        self.known, self.asked = known, []

    def find_station(self, place, names):
        self.asked.append((place, tuple(names)))
        return next((self.known[(place, n.lower())] for n in names if (place, n.lower()) in self.known), None)


def a_fill_up(admin, vendor, place=STREET, lat=Decimal("-30.5"), lon=Decimal("150.5"), litres=40):
    return admin.execute(
        "INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor, place, latitude, longitude, litres) "
        "VALUES (2, %s, now(), 80, %s, %s, %s, %s, %s) RETURNING id",
        (category_id(admin, "Fuel"), vendor, place, lat, lon, litres)).fetchone()["id"]


def point(admin, expense_id):
    row = admin.execute("SELECT latitude, longitude FROM garagebooks.expense WHERE id = %s", (expense_id,)).fetchone()
    return row["latitude"], row["longitude"]


def test_a_fill_up_is_moved_to_its_station_and_one_already_there_or_unknown_is_left(client, ute, admin):
    far, there, unknown = a_fill_up(admin, "Ampol"), a_fill_up(admin, "Ampol", lat=Decimal("-30.1"), lon=Decimal("150.1")), a_fill_up(admin, "Nobody")
    lookup = Stations({(STREET, "ampol"): (Decimal("-30.1"), Decimal("150.1"))})
    result = places.relocate_stations(admin, lookup, {}, after_id=0, limit=25)
    assert point(admin, far) == (Decimal("-30.100000"), Decimal("150.100000"))
    assert point(admin, there) == (Decimal("-30.100000"), Decimal("150.100000"))
    assert point(admin, unknown) == (Decimal("-30.500000"), Decimal("150.500000"))      # no station found: the point stays
    assert (result["moved"], result["same"], result["not_found"], result["more"]) == (1, 1, 1, False)


def test_a_stations_old_names_are_tried_when_its_own_is_not_on_the_map(client, ute, admin):
    fill = a_fill_up(admin, "Ampol")
    lookup = Stations({(STREET, "eg club"): (Decimal("-30.2"), Decimal("150.2"))})
    aliases = {"eg club": "Ampol", "caltex": "Ampol", "coles express": "Shell"}
    places.relocate_stations(admin, lookup, aliases, after_id=0, limit=25)
    assert point(admin, fill)[0] == Decimal("-30.200000")
    assert {n.lower() for n in lookup.asked[0][1]} == {"ampol", "eg club", "caltex"}


@pytest.mark.parametrize(("vendor", "place", "litres"), [
    pytest.param("Ampol", None, 40, id="no-address"),
    pytest.param("", STREET, 40, id="no-vendor"),
    pytest.param("Ampol", STREET, None, id="not-a-fill-up"),
])
def test_a_row_without_an_address_a_vendor_or_litres_is_not_looked_up(client, ute, admin, vendor, place, litres):
    a_fill_up(admin, vendor, place=place, litres=litres)
    lookup = Stations({})
    places.relocate_stations(admin, lookup, {}, after_id=0, limit=25)
    assert lookup.asked == []


def test_it_works_a_few_at_a_time_and_says_where_to_go_on(client, ute, admin):
    ids = [a_fill_up(admin, "Ampol", place=f"{n} Sample Creek Road, Exampleton, QLD") for n in range(1, 4)]
    lookup = Stations({})
    first = places.relocate_stations(admin, lookup, {}, after_id=0, limit=2)
    assert first["more"] and first["last_id"] == ids[1]
    second = places.relocate_stations(admin, lookup, {}, after_id=first["last_id"], limit=2)
    assert not second["more"] and second["not_found"] == 1


def test_the_jobs_page_button_runs_it_and_reports(client, ute, admin, monkeypatch):
    from garagebooks import geocode
    fill = a_fill_up(admin, "Ampol")
    monkeypatch.setattr(geocode.Lookup, "find_station", lambda self, place, names: (Decimal("-30.1"), Decimal("150.1")))
    page = client.post("/settings/jobs/stations", data={"after_id": "0"}, headers=ORIGIN).data.decode()
    assert "1 moved" in page and point(admin, fill)[0] == Decimal("-30.100000")


@pytest.mark.parametrize(("name", "place", "want"), [
    ("Example Fuel Exampleton", STREET, "Example Fuel"),
    ("Example Fuel Exampleton QLD", STREET, "Example Fuel"),
    ("Example Fuel", STREET, "Example Fuel"),
    ("Exampleton", STREET, "Exampleton"),                            # the suburb alone is not removed: it is all there is
    ("Example Fuel Exampleton", None, "Example Fuel Exampleton"),    # no address to know the suburb from
    ("Example Fuel Elsewhere", STREET, "Example Fuel Elsewhere"),
])
def test_the_suburb_is_taken_off_the_end_of_a_station_name(name, place, want):
    assert vendors.without_suburb(name, place) == want


def test_a_photos_station_name_loses_its_suburb_and_a_local_liberty_stays_liberty(web, admin, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {**FUEL, "vendor": "Liberty Exampleton", "address": STREET}
    got = read_photo(client, monkeypatch)
    assert got["vendor"] == "Liberty"
    fake.answer = {**FUEL, "vendor": "Example Fuel Exampleton", "address": STREET}
    from garagebooks import llm
    llm.PHOTO_ANSWERS.clear()
    assert read_photo(client, monkeypatch, size=(61, 40))["vendor"] == "Example Fuel"


def test_a_photo_is_asked_for_its_address_and_odometer_and_the_address_is_looked_up(web, monkeypatch):
    from garagebooks import geocode
    seen = []
    monkeypatch.setattr(geocode.Lookup, "find", lambda self, queries, station=None: seen.append((queries, station)))
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {**FUEL, "vendor": "Liberty Exampleton", "address": STREET, "odometer_km": "104006"}
    got = read_photo(client, monkeypatch)
    asked = [c for c in fake.calls if "generateContent" in c["url"]][0]["body"]["contents"][0]["parts"][0]["text"]
    assert '"address"' in asked and '"odometer_km"' in asked and "never a suburb" in asked
    assert seen == [([STREET], ["Liberty", "liberty fuel", "liberty oil"])] and got["odometer_km"] == "104006"
    assert "location" not in got["ai_fields"] and "address" not in got["ai_fields"]


@pytest.mark.parametrize(("vendor", "want"), [
    pytest.param("Ampol", ["Ampol", "caltex", "eg australia", "eg club"], id="a-brand-and-its-old-names"),
    pytest.param("EG Club", ["EG Club", "Ampol", "caltex", "eg australia"], id="an-old-name-leads-with-itself"),
    pytest.param("Metro Petroleum", ["Metro Petroleum"], id="a-brand-with-no-old-names"),
    pytest.param("  ", [], id="no-vendor"),
    pytest.param(None, [], id="none"),
])
def test_the_names_a_station_may_be_on_the_map_under(vendor, want):
    aliases = {"caltex": "Ampol", "eg club": "Ampol", "eg australia": "Ampol", "coles express": "Shell"}
    assert vendors.station_names(vendor, aliases) == want
