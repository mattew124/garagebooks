"""Address suggestions as a Location is typed (Photon), and the map point of the one picked."""

import json
import urllib.error
from decimal import Decimal

import pytest

from garagebooks import suggest
from tests.test_app import ORIGIN, category_id, client  # noqa: F401  (fixtures)
from tests.test_statement_match import CONFIRM, fill, line, preview_fields, upload

SUGGEST = "/places/suggest"


def feature(lat=-30.2, lon=150.7, **properties):
    return {"geometry": {"type": "Point", "coordinates": [lon, lat]},
            "properties": {"countrycode": "AU", "state": "New South Wales", "country": "Australia", **properties}}


@pytest.fixture
def photon(monkeypatch):
    """Stand in for Photon: -> (the addresses asked for, the features it answers with)."""
    asked, features = [], [feature(housenumber="12", street="Sample Creek Road", district="Exampleton", postcode="2999")]
    monkeypatch.setattr(suggest, "_get", lambda url, headers: asked.append(url) or json.dumps({"features": features}).encode())
    return asked, features


# ---- what is suggested ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("properties", "label"), [
    ({"housenumber": "12", "street": "Sample Creek Road", "district": "Exampleton", "postcode": "2999",
      "name": "Sample Servo"}, "12 Sample Creek Road, Exampleton, NSW 2999"),
    ({"name": "Sample Servo", "street": "Sample Creek Road", "city": "Exampleton"},
     "Sample Servo, Sample Creek Road, Exampleton, NSW"),
    ({"name": "Exampleton", "postcode": "2999"}, "Exampleton, NSW 2999"),
    ({"name": "Sample Street", "city": "Testville", "countrycode": "NZ", "state": "Otago", "country": "New Zealand"},
     "Sample Street, Testville, Otago, New Zealand"),
], ids=["street-address", "named-place", "suburb", "abroad"])
def test_a_suggestion_is_written_as_an_address(properties, label):
    reply = json.dumps({"features": [feature(**properties)]}).encode()
    found = suggest.Suggester("dev", fetch=lambda url, headers: reply).suggest("sample")
    assert found == [{"label": label, "point": "-30.200000, 150.700000"}]


@pytest.mark.parametrize(("tz", "bounded"), [("Australia/Brisbane", True), ("Europe/London", False)])
def test_an_australian_installation_is_offered_australian_addresses(tz, bounded):
    asked = []
    suggest.Suggester("dev", tz=tz, fetch=lambda url, headers: asked.append(url) or b'{"features": []}').suggest("12 Sample")
    assert ("bbox=" in asked[0]) is bounded


@pytest.mark.parametrize("fail", [
    lambda url, headers: (_ for _ in ()).throw(urllib.error.URLError("down")),
    lambda url, headers: b"not json",
    lambda url, headers: b'{"features": [{"geometry": null}]}',
], ids=["unreachable", "unreadable", "no-point"])
def test_a_failed_lookup_suggests_nothing(fail):
    assert suggest.Suggester("dev", fetch=fail).suggest("12 Sample") == []


@pytest.mark.parametrize(("text", "enabled"), [("12", True), ("   ", True), ("12 Sample Creek", False)],
                         ids=["too-short", "blank", "switched-off"])
def test_nothing_is_sent(text, enabled):
    asked = []
    found = suggest.Suggester("dev", enabled=enabled, fetch=lambda url, headers: asked.append(url)).suggest(text)
    assert (found, asked) == ([], [])


def test_the_page_is_given_suggestions_and_the_same_text_is_asked_once(client, photon):
    for _ in range(2):
        reply = client.get(SUGGEST + "?q=12+Sample+Creek")
    assert [s["label"] for s in reply.get_json()["suggestions"]] == ["12 Sample Creek Road, Exampleton, NSW 2999"]
    assert len(photon[0]) == 1


def test_text_too_long_to_be_an_address_is_refused(client, photon):
    assert client.get(SUGGEST + "?q=" + "x" * 301).status_code == 400
    assert photon[0] == []


# ---- the point of the one picked -----------------------------------------------------------------------------------

def add_expense(client, admin, **fields):
    form = {"car_id": "1", "category_id": str(category_id(admin, "Registration")), "date": "2026-03-01", "time": "12:00",
            "amount": "10.00", "vendor": "Sample Parking", **fields}
    assert client.post("/new", data=form, headers=ORIGIN).status_code == 303
    return admin.execute("SELECT place, latitude, longitude FROM garagebooks.expense WHERE vendor = 'Sample Parking'").fetchone()


def test_a_picked_suggestion_saves_its_point(client, admin):
    place = "12 Sample Creek Road, Exampleton, NSW 2999"
    saved = add_expense(client, admin, location=place, location_point="-30.200000, 150.700000", location_point_for=place)
    assert saved == {"place": place, "latitude": Decimal("-30.200000"), "longitude": Decimal("150.700000")}


@pytest.mark.parametrize("point", ["-30.200000, 150.700000", "999, 999", "junk"], ids=["edited", "off-the-globe", "junk"])
def test_a_point_that_is_not_of_this_text_is_not_saved(client, admin, monkeypatch, point):
    from garagebooks import geocode
    monkeypatch.setattr(geocode, "_get", lambda url, headers: b"[]")
    typed = "Somewhere Else, NSW"
    saved = add_expense(client, admin, location=typed, location_point=point,
                        location_point_for="Picked Before, NSW" if point.startswith("-") else typed)
    assert saved == {"place": typed, "latitude": None, "longitude": None}


@pytest.mark.parametrize("had_place", [False, True], ids=["blank", "has-a-place"])
def test_the_statement_check_saves_the_point_with_the_place_it_fills_in(client, admin, had_place):
    expense = fill(admin, "2026-03-01", "80.00", place="Kept, NSW" if had_place else None, vendor=None)
    html = upload(client, line("1/3/2026", "Shell (Exampleton)", "-$80.00")).get_data(as_text=True)
    place = "12 Sample Creek Road, Exampleton, NSW 2999"
    data = preview_fields(html, CONFIRM)
    data.update({"include_0": "on", "vendor_0": "Shell", "place_0": place, "place_0_point": "-30.200000, 150.700000",
                 "place_0_point_for": place})
    assert client.post(CONFIRM, data=data, headers=ORIGIN).status_code == 303
    saved = admin.execute("SELECT place, latitude FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()
    assert saved == ({"place": "Kept, NSW", "latitude": None} if had_place
                     else {"place": place, "latitude": Decimal("-30.200000")})
