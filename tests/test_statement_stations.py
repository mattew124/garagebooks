"""Choosing the petrol station of the payments in a bank statement: the stations OpenStreetMap lists in a suburb, or a
point picked on a map, and one choice for every payment to the same retailer in that suburb. Places and coordinates
are invented; nothing reaches the network."""

import json
import re
import urllib.parse
from decimal import Decimal

import pytest

from garagebooks import geocode
from tests.test_app import ORIGIN, category_id, client  # noqa: F401  (fixtures)
from tests.test_statement_match import fill, line, upload

PAGE = "/import/statement/stations"
CENTRE = {"lat": "-30.19", "lon": "150.69", "address": {}}


def station(name, lat, lon, road="Sample Creek Road", kind="fuel", osm_id=1):
    return {"lat": lat, "lon": lon, "category": "amenity", "type": kind, "name": name, "osm_type": "node", "osm_id": osm_id,
            "address": {"road": road}}


STATIONS = [station("Far Servo", "-30.30", "150.80", osm_id=3), station("BP Exampleton", "-30.20", "150.70", osm_id=2),
            station("A Cafe", "-30.19", "150.69", kind="cafe", osm_id=4)]


def osm(stations=STATIONS, centre=(CENTRE,)):
    """OpenStreetMap as it answers: a suburb's point for a place name, the box's petrol stations for "fuel"."""
    def fetch(url, headers):
        params = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        return json.dumps(stations if params["q"] == ["fuel"] else list(centre)).encode()
    return fetch


@pytest.fixture()
def maps(monkeypatch):
    asked = []
    monkeypatch.setattr(geocode, "_get", lambda url, headers: asked.append(url) or osm()(url, headers))
    monkeypatch.setattr(geocode.time, "sleep", lambda s: None)
    return asked


# ---- the lookup ------------------------------------------------------------------------------------------------------

def test_the_petrol_stations_of_a_suburb_come_nearest_first_with_a_link_to_each():
    centre, found = geocode.Lookup("dev", fetch=osm(), pause=0).stations_near("Exampleton, QLD")
    assert centre == (Decimal("-30.190000"), Decimal("150.690000"))
    assert [s["name"] for s in found] == ["BP Exampleton", "Far Servo"]                  # the cafe is no station
    assert found[0]["point"] == (Decimal("-30.200000"), Decimal("150.700000")) and found[0]["road"] == "Sample Creek Road"
    assert found[0]["url"] == "https://www.openstreetmap.org/node/2"


@pytest.mark.parametrize("fetch, enabled", [
    (osm(centre=()), True), (lambda url, headers: b"not json", True), (osm(), False),
], ids=["suburb-unknown", "unreadable-reply", "switched-off"])
def test_a_suburb_with_no_answer_has_no_stations(fetch, enabled):
    assert geocode.Lookup("dev", enabled=enabled, fetch=fetch, pause=0).stations_near("Exampleton, QLD") is None


def test_each_suburb_is_asked_once_however_many_retailers_want_it():
    asked = []
    lookup = geocode.Lookup("dev", fetch=lambda url, headers: asked.append(url) or osm()(url, headers), pause=0)
    lookup.stations_near("Exampleton, QLD")
    lookup.stations_near("Exampleton, QLD")
    assert len(asked) == 2                                               # the suburb's point, and its box


# ---- the page ---------------------------------------------------------------------------------------------------------

def statement(client, admin):
    """Two payments at BP (Exampleton) and one at Shell (Sampleton), each already an expense."""
    ids = [fill(admin, "2026-03-01", "50.00", vendor=None, place="1 A Road, Exampleton QLD"),
           fill(admin, "2026-03-10", "60.00", vendor=None, place="Exampleton, QLD"),
           fill(admin, "2026-03-20", "70.00", vendor=None, place="Sampleton, QLD")]
    text = (line("2/3/2026", "BP (Exampleton)", "-$50.00") + line("11/3/2026", "BP (Exampleton)", "-$60.00")
            + line("21/3/2026", "Shell (Sampleton)", "-$70.00"))
    html = upload(client, text).data.decode()
    return ids, re.search(r'name="csv_text" value="([^"]*)"', html).group(1)


def posted(client, url, csv_text, **fields):
    return client.post(url, data={"csv_text": csv_text, **fields}, headers=ORIGIN)


def test_the_preview_offers_the_stations_step_only_when_something_was_matched(client, admin):
    html = upload(client, line("2/3/2026", "BP (Exampleton)", "-$50.00")).data.decode()
    assert f'action="{PAGE}"' not in html
    statement(client, admin)
    assert 'Find the stations' in upload(client, line("2/3/2026", "BP (Exampleton)", "-$50.00")).data.decode()


def test_one_row_for_each_retailer_and_suburb_says_how_many_payments_it_covers(client, admin):
    _, csv_text = statement(client, admin)
    html = posted(client, PAGE, csv_text).data.decode()
    rows = re.findall(r'data-vendor="([^"]*)" data-suburb="([^"]*)" data-count="(\d+)"', html)
    assert rows == [("BP", "Exampleton, QLD", "2"), ("Shell", "Sampleton, QLD", "1")]
    assert 'id="station-map"' in html and "leaflet.js" in html


def test_the_lookup_gives_the_suburbs_stations_as_json_and_names_the_ones_that_match_the_retailer(client, maps):
    got = client.get("/import/statement/stations/lookup?suburb=Exampleton,+QLD&vendor=BP").get_json()
    assert [(s["name"], s["match"]) for s in got["stations"]] == [("BP Exampleton", True), ("Far Servo", False)]
    assert got["centre"] == [-30.19, 150.69] and got["stations"][0]["point"] == [-30.2, 150.7]
    assert all("suburb" not in url and "BP" not in url for url in maps)          # only the suburb's name goes out


@pytest.mark.parametrize("query", ["", "?suburb=" + "x" * 200 + "&vendor=BP"], ids=["none", "too-long"])
def test_the_lookup_refuses_what_is_no_suburb(client, query):
    assert client.get("/import/statement/stations/lookup" + query).status_code == 400


def img_sources(response):
    policy = response.headers["Content-Security-Policy"]
    return next(d.split()[1:] for d in policy.split(";") if d.strip().startswith("img-src"))


def test_only_the_stations_page_may_load_openstreetmaps_tiles(client, admin):
    _, csv_text = statement(client, admin)
    assert img_sources(posted(client, PAGE, csv_text)) == ["'self'", "data:", "https://tile.openstreetmap.org"]
    assert img_sources(client.get("/import/statement")) == ["'self'", "data:"]


# ---- applying ----------------------------------------------------------------------------------------------------------

def points(admin):
    return [(r["id"], r["latitude"], r["longitude"]) for r in
            admin.execute("SELECT id, latitude, longitude FROM garagebooks.expense ORDER BY id")]


def test_a_chosen_point_goes_on_every_payment_to_that_retailer_in_that_suburb(client, admin):
    ids, csv_text = statement(client, admin)
    resp = posted(client, PAGE + "/apply", csv_text, point_0="-30.200000, 150.700000", point_1="")
    assert resp.status_code == 303
    got = {i: (lat, lon) for i, lat, lon in points(admin)}
    # The first has a street address of its own: it is left to the street-level lookup.
    assert got[ids[0]] == (None, None) and got[ids[1]] == (Decimal("-30.200000"), Decimal("150.700000"))
    assert got[ids[2]] == (None, None)                                         # no choice for Shell: left alone
    assert "Set the map point of 1 fill-up" in client.get(resp.headers["Location"]).data.decode()


@pytest.mark.parametrize("point", ["somewhere", "-95, 150", "-30.2"], ids=["words", "off-the-map", "one-number"])
def test_a_point_that_is_none_is_refused_and_nothing_saved(client, admin, point):
    _, csv_text = statement(client, admin)
    resp = posted(client, PAGE + "/apply", csv_text, point_0=point)
    assert resp.status_code == 400 and "point" in resp.data.decode().lower()
    assert {(lat, lon) for _, lat, lon in points(admin)} == {(None, None)}


def test_the_expenses_are_found_again_from_the_statement_not_from_the_form(client, admin):
    ids, csv_text = statement(client, admin)
    other = fill(admin, "2026-03-01", "999.00", vendor=None, place="Exampleton, QLD")
    posted(client, PAGE + "/apply", csv_text, point_0="-30.2, 150.7", expense_ids=str(other))
    assert {i: lat for i, lat, _ in points(admin)}[other] is None
