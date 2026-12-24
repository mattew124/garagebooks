"""Where a fuel receipt's station is: its address is read off the receipt and looked up on OpenStreetMap.

The addresses and coordinates are invented. Nothing here reaches the network.
"""
import io
import json
import urllib.parse
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import dict_row

from garagebooks import create_app, geocode, invoices
from tests.test_app import ORIGIN
from tests.test_fuel import client, ute  # noqa: F401 - fixtures
from tests.test_fuel_receipt import RECEIPT

pytestmark = pytest.mark.usefixtures("admin")

# A till's heading: the company, "<store number> <suburb> PH: ...", then the street; the suburb and state
# again on the card slip.
HEADED = RECEIPT.replace("     TAX INVOICE", """   10000 Exampleton  PH: 07 0000 0000
            12 Sample Creek Road
     TAX INVOICE""").replace("  PURCHASE", "       EXAMPLETON    QLD\n  PURCHASE")


def found(road="Sample Creek Road", suburb="Exampleton", house="12"):
    address = {"road": road, "suburb": suburb, "state": "Queensland"}
    if house:
        address["house_number"] = house
    return [{"lat": "-30.1234561", "lon": "150.6543219", "address": address,
             "display_name": f"{house or ''} {road}, {suburb}, Queensland"}]


def test_the_stations_address_is_read_off_the_receipt():
    assert invoices.station_queries(HEADED)[0] == "12 Sample Creek Road, Exampleton, QLD"


def test_a_suburb_line_under_the_street_and_one_line_addresses_are_read():
    top = "SHELL\nPUMP #1 UNLEADED 91\n"
    assert invoices.station_queries(top + "12 Sample Creek Rd\nExampleton QLD 4000\nTAX INVOICE")[0] == \
        "12 Sample Creek Rd, Exampleton, QLD 4000"
    assert invoices.station_queries(top + "Cnr 12 Sample Highway, Exampleton NSW 2000\n")[0] == \
        "12 Sample Highway, Exampleton, NSW 2000"


def test_ocrs_old_for_qld_and_a_second_reading_of_the_street_are_used():
    garbled = HEADED.replace("12 Sample Creek Road", "12 Sample Creek Roac").replace("EXAMPLETON    QLD", "EXAMPLETON    OLD")
    garbled = garbled.replace("Exampleton  PH:", "Eranpleton  Pi:")
    assert invoices.station_queries(garbled) == []                       # no street to go on
    assert invoices.station_queries(garbled + "\x1eSHELL\n12 Sample Creek Road\n")[0] == "12 Sample Creek Road, Exampleton, QLD"


@pytest.mark.parametrize("text", [
    RECEIPT,                                                                       # no address
    "Example Motors\n12 Sample Creek Road\nExampleton QLD 4000\nTAX INVOICE Tyres",  # not a fuel receipt
    "SHELL\nPUMP #1 UNLEADED 91\n12 Sample Creek Road\nTAX INVOICE",                 # a street alone could be anywhere
])
def test_nothing_is_looked_up_without_a_fuel_receipts_full_address(text):
    assert invoices.station_queries(text) == []


def test_the_lookup_sends_only_the_address_and_names_only_the_app():
    sent = []

    def fetch(url, headers):
        sent.append((url, headers))
        return json.dumps(found()).encode()

    got = geocode.Lookup("1.2.3", fetch=fetch, pause=0).find(["12 Sample Creek Road, Exampleton, QLD"])
    assert (got["location"], got["exact"]) == ("-30.123456, 150.654322", True)
    url, headers = sent[0]
    assert url.startswith("https://nominatim.openstreetmap.org/search?") and headers == {"User-Agent": "garagebooks/1.2.3"}
    params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert params["q"] == ["12 Sample Creek Road, Exampleton, QLD"] and params["countrycodes"] == ["au"]
    assert set(params) == {"q", "format", "limit", "addressdetails", "countrycodes"}


def test_the_next_address_is_tried_and_a_place_somewhere_else_is_refused():
    replies = [[], found(road="Other Street"), found(house=None)]
    lookup = geocode.Lookup("dev", fetch=lambda url, headers: json.dumps(replies.pop(0)).encode(), pause=0)
    got = lookup.find(["12 Sample Creek Roac, Exampleton, QLD", "12 Sample Creek Road, Exampleton, QLD",
                       "12 Sample Creek Road, Exampleton, QLD 4000"])
    assert got["exact"] is False and not replies


@pytest.mark.parametrize("reply", [OSError("offline"), b"<html>", b"{}", b'[{"lat": "x"}]', b'[{"lat": "99", "lon": "1", "address": {"road": "Sample Creek Road"}}]'])
def test_a_lookup_that_fails_finds_nothing(reply):
    def fetch(url, headers):
        if isinstance(reply, Exception):
            raise reply
        return reply

    assert geocode.Lookup("dev", fetch=fetch, pause=0).find(["12 Sample Creek Road, Exampleton, QLD"]) is None


def test_at_most_four_addresses_are_asked_about():
    asked = []
    lookup = geocode.Lookup("dev", fetch=lambda url, headers: asked.append(url) or b"[]", pause=0)
    assert lookup.find([f"{n} Sample Road, Exampleton, QLD" for n in range(9)]) is None and len(asked) == 4


def prefill(client, monkeypatch, text, reply):
    asked = []
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: text)
    monkeypatch.setattr(invoices, "_ocr", lambda pdf, dpi, psm: "")
    monkeypatch.setattr(geocode, "_get", lambda url, headers: asked.append(url) or json.dumps(reply).encode())
    resp = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf")}, headers=ORIGIN)
    return resp.get_json(), asked


def test_prefill_gives_the_location_of_the_receipts_address(client, monkeypatch):
    got, asked = prefill(client, monkeypatch, HEADED, found())
    assert got["location"] == "12 Sample Creek Road, Exampleton, QLD" and len(asked) == 1     # the address; the point is found on save
    assert "receipt's address" in got["location_note"] and "OpenStreetMap" in got["location_note"]


def test_prefill_points_to_the_current_location_when_the_address_isnt_found(client, monkeypatch):
    got, _ = prefill(client, monkeypatch, HEADED, [])
    assert got["location"] is None and "type the station" in got["location_note"]
    got, asked = prefill(client, monkeypatch, RECEIPT, found())
    assert got["location"] is None and "type the station" in got["location_note"] and asked == []


def test_the_lookup_can_be_switched_off(pg, admin, monkeypatch):
    monkeypatch.setenv("ADDRESS_LOOKUP", "0")
    monkeypatch.delenv("BASE_PATH", raising=False)
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    got, asked = prefill(app.test_client(), monkeypatch, HEADED, found())
    assert got["location"] is None and asked == []


# ---- the station itself: a fuel station of that name on that street, not the street's middle -------------

def fuel_station(road="Sample Creek Road", name="Example Fuel", lat="-30.2", lon="150.7", kind="fuel", category="amenity"):
    return {"lat": lat, "lon": lon, "category": category, "type": kind, "name": name,
            "address": {"road": road, "suburb": "Exampleton"}}


def street_only():
    """The street's own point, a kilometre from the station: what a plain address search gives."""
    return {"lat": "-30.1", "lon": "150.6", "category": "highway", "type": "primary",
            "address": {"road": "Sample Creek Road", "suburb": "Exampleton"}}


def osm_with(station_replies, plain=None):
    """A fetch that answers a search naming the station from `station_replies` and any other from `plain`; and
    the queries asked."""
    asked = []

    def fetch(url, headers):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["q"][0]
        asked.append(q)
        return json.dumps(station_replies if "Ampol" in q else (plain or [])).encode()

    return fetch, asked


def test_a_saved_fuel_receipts_point_is_the_petrol_station_not_the_streets_middle():
    fetch, asked = osm_with([street_only(), fuel_station()], plain=[street_only()])
    got = geocode.Lookup("dev", fetch=fetch, pause=0).find_place("12 - 14 Sample Creek Road, Exampleton QLD", station="Ampol")
    assert got == (Decimal("-30.200000"), Decimal("150.700000"))       # the amenity=fuel result, skipping the street's
    assert asked == ["Ampol, Sample Creek Road, Exampleton QLD"]       # the number is dropped: the station is what is asked for


@pytest.mark.parametrize("replies, why", [
    ([fuel_station(road="Other Street")], "a station on another street"),
    ([fuel_station(kind="restaurant")], "not a petrol station"),
    ([fuel_station(category="shop", kind="convenience")], "a shop, not a petrol station"),
    ([], "nothing"),
])
def test_only_a_petrol_station_on_that_street_is_believed(replies, why):
    fetch, asked = osm_with(replies, plain=[street_only()])
    got = geocode.Lookup("dev", fetch=fetch, pause=0).find_place("12 Sample Creek Road, Exampleton QLD", station="Ampol")
    assert got == (Decimal("-30.100000"), Decimal("150.600000")), why     # back to the street's point, as before
    assert asked[0].startswith("Ampol,")


def test_with_no_station_name_the_address_is_asked_as_before():
    fetch, asked = osm_with([fuel_station()], plain=[street_only()])
    geocode.Lookup("dev", fetch=fetch, pause=0).find_place("12 Sample Creek Road, Exampleton QLD")
    assert asked == ["12 Sample Creek Road, Exampleton QLD"]


def test_when_the_address_isnt_found_the_station_is_searched_for():
    fetch, asked = osm_with([fuel_station()], plain=[])
    lookup = geocode.Lookup("dev", fetch=fetch, pause=0)
    assert lookup.find(["12 Sample Creek Road, Exampleton, QLD"]) is None                    # the old way: nothing
    got = lookup.find(["12 Sample Creek Road, Exampleton, QLD"], station="Ampol")
    assert got == {"location": "-30.200000, 150.700000", "query": "12 Sample Creek Road, Exampleton, QLD", "exact": True}
    assert "Ampol, Sample Creek Road, Exampleton, QLD" in asked


def test_a_station_search_is_asked_once_per_station_and_street():
    fetch, asked = osm_with([fuel_station()])
    lookup = geocode.Lookup("dev", fetch=fetch, pause=0)
    for _ in range(3):
        lookup.find_place("12 Sample Creek Road, Exampleton QLD", station="Ampol")
    assert len(asked) == 1


def test_a_saved_fuel_expense_is_located_by_its_vendor(client, admin, ute, monkeypatch):
    fetch, asked = osm_with([fuel_station()], plain=[street_only()])
    monkeypatch.setattr(geocode, "_get", fetch)
    monkeypatch.setattr(geocode.time, "sleep", lambda s: None)
    form = {"car_id": "2", "category_id": admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Fuel'").fetchone()["id"],
            "date": "2026-10-08", "time": "09:00", "amount": "81.00", "litres": "40", "vendor": "Ampol",
            "location": "12 Sample Creek Road, Exampleton QLD"}
    assert client.post("/new", data=form, headers=ORIGIN).status_code == 303
    row = admin.execute("SELECT latitude, longitude FROM garagebooks.expense").fetchone()
    assert (row["latitude"], row["longitude"]) == (Decimal("-30.200000"), Decimal("150.700000")) and asked[0].startswith("Ampol,")


@pytest.mark.parametrize("text", ["Exampleton, QLD", "Sample Creek Road, Exampleton QLD", "Exampleton"])
def test_a_town_or_street_without_a_number_is_not_searched_for_a_station(text):
    fetch, asked = osm_with([fuel_station()], plain=[])
    geocode.Lookup("dev", fetch=fetch, pause=0).find_place(text, station="Ampol")
    assert not [q for q in asked if q.startswith("Ampol")]


def test_a_station_openstreetmap_gives_no_suburb_is_found_near_the_suburb():
    """The address's suburb is in the query, so a station tagged without one isn't matched by it: it is then searched
    for by name in a box around the suburb, and the one nearest the suburb's point on that street is believed."""
    far = [{"lat": "-30.9", "lon": "150.9", "category": "amenity", "type": "fuel", "name": "Ampol",
            "address": {"road": "Sample Creek Road"}}]
    near = [{"lat": "-30.2", "lon": "150.7", "category": "amenity", "type": "fuel", "name": "Ampol",
             "address": {"road": "Sample Creek Road"}}, far[0]]
    seen = []

    def fetch(url, headers):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        seen.append(params)
        if "viewbox" in params:
            return json.dumps(near).encode()
        if params["q"][0] == "Exampleton, QLD 4000":
            return json.dumps([{"lat": "-30.19", "lon": "150.69", "address": {}}]).encode()
        return b"[]"                                       # "Ampol, Sample Creek Road, Exampleton, QLD 4000": not matched

    got = geocode.Lookup("dev", fetch=fetch, pause=0).find_place("12 Sample Creek Road, Exampleton, QLD 4000", station="Ampol")
    assert got == (Decimal("-30.200000"), Decimal("150.700000"))
    boxed = [p for p in seen if "viewbox" in p]
    assert boxed and boxed[0]["q"] == ["Ampol"] and boxed[0]["bounded"] == ["1"]
    west, north, east, south = (float(x) for x in boxed[0]["viewbox"][0].split(","))
    assert west < 150.69 < east and south < -30.19 < north            # a box around the suburb's point


def _equivalents_fetch(stations):
    """OpenStreetMap as it names things: a text search for the vendor's name finds nothing, a search of the box for
    "fuel" lists `stations`."""
    seen = []

    def fetch(url, headers):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        seen.append(params)
        if "viewbox" in params and params["q"] == ["fuel"]:
            return json.dumps(stations).encode()
        if params["q"][0] == "Exampleton, QLD 4000":
            return json.dumps([{"lat": "-30.19", "lon": "150.69", "address": {}}]).encode()
        return b"[]"
    return fetch, seen


def _fuel_named(name, road="Sample Creek Road", lat="-30.2", lon="150.7"):
    return {"lat": lat, "lon": lon, "category": "amenity", "type": "fuel", "name": name, "address": {"road": road}}


def test_a_station_still_named_for_its_old_brand_on_the_map_is_found_by_an_equivalent_name():
    """EG Australia became Ampol at that site: OpenStreetMap still says EG Australia, so the vendor's old names count."""
    fetch, seen = _equivalents_fetch([_fuel_named("Shell", lat="-30.1", lon="150.6"), _fuel_named("EG Australia")])
    got = geocode.Lookup("dev", fetch=fetch, pause=0).find_place(
        "12 Sample Creek Road, Exampleton, QLD 4000", station=["Ampol", "EG Australia", "Caltex"])
    assert got == (Decimal("-30.200000"), Decimal("150.700000"))          # not the Shell next to it, nearer the suburb
    assert [p["q"] for p in seen if "viewbox" in p and p["q"] == ["fuel"]]


@pytest.mark.parametrize("stations, why", [
    ([_fuel_named("Shell")], "a station of another brand"),
    ([_fuel_named("EG Australia", road="Other Street")], "an equivalent name on another street"),
])
def test_an_equivalent_name_only_counts_for_a_station_that_is_one(stations, why):
    fetch, _ = _equivalents_fetch(stations)
    got = geocode.Lookup("dev", fetch=fetch, pause=0).find_place(
        "12 Sample Creek Road, Exampleton, QLD 4000", station=["Ampol", "EG Australia"])
    assert got is None, why
