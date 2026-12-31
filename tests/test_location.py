"""An expense's Location: a place or address typed in, found on OpenStreetMap (Nominatim) for the map.

Test data is invented; no real address, plate or invoice.
"""
import json
from decimal import Decimal

import pytest

from garagebooks import geocode, validation
from tests.test_app import ORIGIN, category_id
from tests.test_fuel import client, post, ute  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")


def place_reply(lat="-26.567000", lon="152.950000", name="Exampleton"):
    return [{"lat": lat, "lon": lon, "display_name": name, "address": {"town": name}}]


@pytest.fixture()
def osm(monkeypatch):
    """OpenStreetMap, as a list of what was asked and what it will answer."""
    asked, reply = [], {"body": place_reply()}
    monkeypatch.setattr(geocode, "_get", lambda url, headers: asked.append(url) or json.dumps(reply["body"]).encode())
    monkeypatch.setattr(geocode.time, "sleep", lambda s: None)
    return asked, reply


# ---- what is typed ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    ("", (None, None, None)),
    ("   ", (None, None, None)),
    ("Exampleton, QLD", ("Exampleton, QLD", None, None)),
    ("12 Sample Creek Road, Exampleton QLD 4000", ("12 Sample Creek Road, Exampleton QLD 4000", None, None)),
    ("-30.123456, 150.654321", (None, Decimal("-30.123456"), Decimal("150.654321"))),   # coordinates still work
])
def test_a_location_is_a_place_to_look_up_or_coordinates_to_keep(raw, want):
    assert validation.parse_place(raw) == want


def test_a_location_is_kept_to_a_sensible_length():
    with pytest.raises(ValueError, match="too long"):
        validation.parse_place("x" * 301)


# ---- finding it ------------------------------------------------------------------------------------------

def test_a_place_is_found_on_openstreetmap_and_only_its_text_is_sent():
    sent = []
    lookup = geocode.Lookup("1.2.3", fetch=lambda url, headers: sent.append((url, headers)) or json.dumps(place_reply()).encode(), pause=0)
    assert lookup.find_place("Exampleton, QLD") == (Decimal("-26.567000"), Decimal("152.950000"))
    url, headers = sent[0]
    assert "q=Exampleton%2C+QLD" in url and "countrycodes=au" in url and headers == {"User-Agent": "garagebooks/1.2.3"}
    assert lookup.find_place("Exampleton, QLD") is not None and len(sent) == 1        # answers are kept


@pytest.mark.parametrize("reply", [[], {"error": "x"}, [{"lat": "north", "lon": "1"}], [{"lat": "91", "lon": "1"}]])
def test_a_place_that_isnt_found_or_is_unreadable_finds_nothing(reply):
    lookup = geocode.Lookup("dev", fetch=lambda url, headers: json.dumps(reply).encode(), pause=0)
    assert lookup.find_place("Nowhere") is None


def test_the_lookup_switched_off_finds_nothing():
    asked = []
    assert geocode.Lookup("dev", enabled=False, fetch=lambda u, h: asked.append(u) or b"[]", pause=0).find_place("Exampleton") is None
    assert asked == []


# ---- on the form -----------------------------------------------------------------------------------------

def stored(admin):
    return admin.execute("SELECT place, latitude, longitude FROM garagebooks.expense ORDER BY id DESC LIMIT 1").fetchone()


def test_any_expense_can_have_a_location_found_for_it(client, admin, ute, osm):
    asked, _ = osm
    tyres = category_id(admin, "Tyres")
    assert post(admin, client, category_id=str(tyres), litres="", location="Exampleton, QLD", wheels=["FL", "FR", "RL", "RR"]).status_code == 303
    assert stored(admin) == {"place": "Exampleton, QLD", "latitude": Decimal("-26.567000"), "longitude": Decimal("152.950000")}
    assert len(asked) == 1
    eid = admin.execute("SELECT id FROM garagebooks.expense").fetchone()["id"]
    page = client.get(f"/{eid}/edit").data.decode()
    assert 'name="location"' in page and 'value="Exampleton, QLD"' in page and "latitude, longitude" not in page
    assert "Use my location" not in page


def test_the_location_field_is_not_inside_the_fuel_only_section(client, ute):
    page = client.get("/new").data.decode()
    fuel_only = page[page.index('id="fuel-after"'):page.index("</div>", page.index('id="fuel-after"'))]
    assert 'name="location"' in page and 'name="location"' not in fuel_only


def test_a_place_that_isnt_found_is_still_kept_without_a_map_point(client, admin, ute, osm):
    _, reply = osm
    reply["body"] = []
    assert post(admin, client, location="Nowhere Special").status_code == 303
    assert stored(admin) == {"place": "Nowhere Special", "latitude": None, "longitude": None}


def test_an_edit_that_leaves_the_place_alone_doesnt_ask_again(client, admin, ute, osm):
    asked, _ = osm
    assert post(admin, client, location="Exampleton, QLD").status_code == 303
    eid = admin.execute("SELECT id FROM garagebooks.expense").fetchone()["id"]
    form = {"car_id": "2", "category_id": category_id(admin, "Fuel"), "date": "2026-10-08", "time": "09:00", "amount": "81.00",
            "litres": "40", "location": "Exampleton, QLD"}
    assert client.post(f"/{eid}/edit", data=form, headers=ORIGIN).status_code == 303
    assert len(asked) == 1 and stored(admin)["latitude"] == Decimal("-26.567000")
    asked.clear()
    assert client.post(f"/{eid}/edit", data={**form, "location": "Otherton, QLD"}, headers=ORIGIN).status_code == 303
    assert len(asked) == 1 and stored(admin)["place"] == "Otherton, QLD"
    assert client.post(f"/{eid}/edit", data={**form, "location": ""}, headers=ORIGIN).status_code == 303
    assert stored(admin) == {"place": None, "latitude": None, "longitude": None}


def test_typed_coordinates_are_still_kept_as_they_are(client, admin, ute, osm):
    asked, _ = osm
    assert post(admin, client, location="-30.123456, 150.654321").status_code == 303
    assert stored(admin) == {"place": None, "latitude": Decimal("-30.123456"), "longitude": Decimal("150.654321")} and asked == []
    eid = admin.execute("SELECT id FROM garagebooks.expense").fetchone()["id"]
    assert 'value="-30.123456, 150.654321"' in client.get(f"/{eid}/edit").data.decode()


def test_the_list_shows_where_an_expense_was(client, admin, ute, osm):
    assert post(admin, client, location="Exampleton, QLD").status_code == 303
    assert "Exampleton, QLD" in client.get("/").data.decode()
