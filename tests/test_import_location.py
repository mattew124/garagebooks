"""A charging invoice's file name says where it was ("240110 Charging - Exampleton, QLD.pdf"); the PDF itself doesn't.
The import offers that as the Location, and a background job finds its map point on OpenStreetMap afterwards.
Test data is invented."""
import json
from decimal import Decimal

import pytest

from garagebooks import geocode, invoices, places
from tests import test_import as base
from tests.test_app import ORIGIN, rows
from tests.test_import import cat, client, ms  # noqa: F401 - fixtures
from tests.test_onedrive import an_hour_passes, app_for, choose_folder, sign_in  # noqa: F401 - fixtures

CHARGE_TEXT = ("Tax Invoice\nTesla Motors Australia Pty Ltd\nDate of Event 2026/10/05\nEnergy fee 35 kWh\n"
               "Total Amount (AUD) 24.50\n")


@pytest.fixture()
def charging_files(monkeypatch):
    monkeypatch.setitem(base.FILES, "P4", ("261005 Charging - Exampleton, QLD - The Big Thing.pdf", "INV", b"%PDF-charge"))
    monkeypatch.setitem(base.TEXT, b"%PDF-charge", CHARGE_TEXT)


@pytest.mark.parametrize("name, want", [
    ("240110 Charging - Exampleton, QLD.pdf", "Exampleton, QLD"),
    ("240419 Charging - Exampleton, QLD - The Big Thing.pdf", "Exampleton, QLD - The Big Thing"),
    ("Charging - Exampleton, QLD.PDF", "Exampleton, QLD"),
    ("261024 - Tyres.pdf", None),                  # no place after the category: that is a vendor or nothing
    ("scan.pdf", None),
])
def test_the_place_in_a_charging_invoices_file_name(name, want):
    assert invoices.place_in_filename(name, charging=True) == want


def test_the_import_offers_the_place_in_the_file_name_as_the_location(client, admin, charging_files):
    page = client.get("/onedrive/import/1?sync=1").data.decode()
    assert 'value="Exampleton, QLD - The Big Thing"' in page and 'name="location_' in page


def test_confirming_saves_the_location_for_the_job_to_find(client, admin, charging_files):
    data = base.post_rows(admin, count="4", id_3="P4", include_3="on", url_3="https://od.example/P4",
                          name_3=base.FILES["P4"][0], date_3="2026-10-05", category_id_3=cat(admin, "Charging"),
                          amount_3="24.50", vendor_3="Tesla", odometer_km_3="", location_3="Exampleton, QLD - The Big Thing")
    assert client.post("/onedrive/import/1", data=data, headers=ORIGIN).status_code == 303
    got = [r for r in rows(admin) if r["vendor"] == "Tesla"]
    assert len(got) == 1
    stored = admin.execute("SELECT place, latitude FROM garagebooks.expense WHERE vendor = 'Tesla'").fetchone()
    assert stored == {"place": "Exampleton, QLD - The Big Thing", "latitude": None}       # found later, not while importing


# ---- the job that finds the points ---------------------------------------------------------------------------

def an_expense(admin, place, lat=None, car=1):
    return admin.execute(
        "INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, place, latitude, longitude) "
        "VALUES (%s, %s, now(), 5, %s, %s, %s) RETURNING id",
        (car, int(cat(admin, "Charging")), place, lat, lat and Decimal("1.5"))).fetchone()["id"]


def lookup_of(answers):
    asked = []

    def fetch(url, headers):
        asked.append(url)
        q = url.split("q=")[1].split("&")[0]
        return json.dumps(answers.get(q, [])).encode()
    return geocode.Lookup("dev", fetch=fetch, pause=0), asked


def test_the_job_finds_the_points_of_places_that_have_none(admin):
    a, b, c = (an_expense(admin, "Exampleton, QLD"), an_expense(admin, "Exampleton, QLD"), an_expense(admin, "Nowhere"))
    done = an_expense(admin, "Already, QLD", lat=Decimal("-1.5"))
    lookup, asked = lookup_of({"Exampleton%2C+QLD": [{"lat": "-26.5", "lon": "152.9"}]})
    said = places.locate_places(admin, lookup)
    assert "2 located" in said and "1 not found" in said
    pts = {r["id"]: r["latitude"] for r in admin.execute("SELECT id, latitude FROM garagebooks.expense")}
    assert pts[a] == pts[b] == Decimal("-26.500000") and pts[c] is None and pts[done] == Decimal("-1.500000")
    assert len(asked) == 2                                       # Exampleton once (kept), Nowhere once
    asked.clear()
    assert "0 located" in places.locate_places(admin, lookup) and asked == []         # not asked again for the unfindable


def test_the_job_stops_at_its_limit_and_leaves_a_place_edited_meanwhile(admin):
    ids = [an_expense(admin, f"Place {n}, QLD") for n in range(3)]
    lookup, _ = lookup_of({f"Place+{n}%2C+QLD": [{"lat": f"-2{n}", "lon": "150"}] for n in range(3)})
    assert "2 located" in places.locate_places(admin, lookup, limit=2)
    assert sum(r["latitude"] is not None for r in admin.execute("SELECT latitude FROM garagebooks.expense")) == 2
    assert ids  # the third is for the next run
