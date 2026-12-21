"""One business under several names over the years (Woolworths Caltex, EG Club and Ampol; Coles Express and Shell):
a built-in list and the owner's own, used to name a fuel receipt's vendor and to group the dashboard's fuel by vendor.

Business names here are real brands (public trading names); amounts, addresses and receipts are invented.
"""
import io

import pytest

from garagebooks import db, invoices, vendors
from tests.test_app import ORIGIN
from tests.test_fuel import client, fill, ute  # noqa: F401 - fixtures
from tests.test_fuel_receipt import RECEIPT
from tests.test_fuel_types import fills, rows_of  # noqa: F401 - fixtures and helper

pytestmark = pytest.mark.usefixtures("admin")


@pytest.fixture()
def aliases(admin):
    return vendors.alias_map(admin)


@pytest.fixture(autouse=True)
def clean(admin):
    yield
    admin.execute("DELETE FROM garagebooks.vendor_alias")


# ---- the names ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name, want", [
    ("Woolworths Caltex", "Ampol"), ("woolworths   CALTEX ", "Ampol"), ("Caltex Woolworths", "Ampol"), ("EG Club", "Ampol"),
    ("EG Ampol", "Ampol"), ("Caltex", "Ampol"), ("Ampol", "Ampol"),
    ("Coles Shell", "Shell"), ("Shell Coles Express", "Shell"), ("Coles Express", "Shell"), ("Reddy Express", "Shell"),
    ("EG Group", "Ampol"), ("EG Fuel", "Ampol"), ("Liberty Oil", "Liberty"), ("Liberty Fuel", "Liberty"), ("Liberty", "Liberty"),
    ("Example Tyres Pty Ltd", "Example Tyres Pty Ltd"), ("Shell Cove Tyres", "Shell Cove Tyres"), ("", ""),
], ids=lambda v: str(v)[:24])
def test_a_name_is_the_one_its_list_gives_and_anything_else_stays_as_it_is(aliases, name, want):
    assert vendors.canonical(name, aliases) == want


@pytest.mark.parametrize("name, want", [
    ("Woolworths Caltex Exampleton", "Ampol"), ("Liberty Exampleton", "Liberty"), ("EG Club Exampleton", "Ampol"),
    ("Shell Exampleton", "Shell"), ("Coles Express Exampleton", "Shell"), ("Exampleton Servo", "Exampleton Servo"),
], ids=lambda v: str(v)[:24])
def test_on_a_fuel_receipt_the_brand_inside_the_local_name_is_the_vendor(aliases, name, want):
    """A station's own name ("Liberty Exampleton") is the franchise's: the brand is what groups the spending."""
    assert vendors.canonical(name, aliases, fuel=True) == want


def test_an_owners_own_name_beats_the_built_in_one(admin):
    db.save_vendor_alias(admin, "eg club", "EG Club")
    assert vendors.canonical("EG Club", vendors.alias_map(admin)) == "EG Club"
    assert vendors.canonical("Caltex", vendors.alias_map(admin)) == "Ampol"           # the rest are as before


def test_the_database_groups_the_same_way(admin):
    got = [admin.execute("SELECT garagebooks.vendor_group(%s) AS g", (n,)).fetchone()["g"]
           for n in ("Woolworths Caltex", " EG CLUB ", "Example Tyres", "  ", None)]
    assert got == ["Ampol", "Ampol", "Example Tyres", None, None]


def test_the_built_in_names_are_made_again_when_the_schema_runs_but_the_owners_are_kept(admin):
    db.save_vendor_alias(admin, "eg club", "Mine")
    admin.execute("UPDATE garagebooks.vendor_alias_builtin SET vendor = 'Wrong' WHERE alias = 'caltex'")
    admin.execute("DELETE FROM garagebooks.vendor_alias_builtin WHERE alias = 'coles shell'")
    admin.execute(db.SCHEMA_SQL.read_text())
    built_in = {r["alias"]: r["vendor"] for r in admin.execute("SELECT alias, vendor FROM garagebooks.vendor_alias_builtin")}
    assert built_in["caltex"] == "Ampol" and built_in["coles shell"] == "Shell"
    assert vendors.canonical("EG Club", vendors.alias_map(admin)) == "Mine"


def test_removing_the_owners_name_brings_the_built_in_one_back(admin):
    db.save_vendor_alias(admin, "eg club", "Mine")
    db.delete_vendor_alias(admin, "eg club")
    assert vendors.canonical("EG Club", vendors.alias_map(admin)) == "Ampol"


# ---- the page ------------------------------------------------------------------------------------------------

def test_the_page_lists_each_name_with_its_group(client):
    page = client.get("/settings/vendors").get_data(as_text=True)
    assert "Ampol" in page and "Woolworths Caltex" in page and "Coles Express" in page and "Shell" in page


def test_a_name_is_added_and_removed(client, admin):
    assert client.post("/settings/vendors/add", data={"alias": "  Example Servo  ", "vendor": "Ampol"}, headers=ORIGIN).status_code == 303
    assert [(r["alias"], r["vendor"]) for r in admin.execute("SELECT * FROM garagebooks.vendor_alias")] == [("example servo", "Ampol")]
    assert "Example Servo" in client.get("/settings/vendors").get_data(as_text=True)
    assert client.post("/settings/vendors/delete", data={"alias": "example servo"}, headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.vendor_alias").fetchone()["n"] == 0


@pytest.mark.parametrize("form, why", [
    ({"alias": "", "vendor": "Ampol"}, "a name"), ({"alias": "Servo", "vendor": ""}, "a name"),
    ({"alias": "Ampol", "vendor": "ampol"}, "same"), ({"alias": "x" * 101, "vendor": "Ampol"}, "too long"),
])
def test_a_name_that_cant_work_is_refused_and_nothing_is_saved(client, admin, form, why):
    resp = client.post("/settings/vendors/add", data=form, headers=ORIGIN)
    assert resp.status_code == 400 and why in resp.get_data(as_text=True).lower()
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.vendor_alias").fetchone()["n"] == 0


def test_a_built_in_name_cant_be_removed_only_overridden(client, admin):
    assert client.post("/settings/vendors/delete", data={"alias": "caltex"}, headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT vendor FROM garagebooks.vendor_alias_builtin WHERE alias = 'caltex'").fetchone()["vendor"] == "Ampol"
    assert client.post("/settings/vendors/add", data={"alias": "Caltex", "vendor": "Caltex"}, headers=ORIGIN).status_code == 303
    assert vendors.canonical("Caltex", vendors.alias_map(admin)) == "Caltex"
    assert "built in" not in client.get("/settings/vendors").get_data(as_text=True).split("<h2>Caltex</h2>")[1].split("</div>")[0]


# ---- on the Add page and the dashboard ---------------------------------------------------------------------------------

def prefill(client, monkeypatch, text):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: text)
    monkeypatch.setattr(invoices, "_ocr", lambda pdf, dpi, psm: "")
    return client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf")}, headers=ORIGIN).get_json()


@pytest.mark.parametrize("heading, want", [("CALTEX WOOLWORTHS", "Ampol"), ("EG CLUB", "Ampol"), ("COLES EXPRESS", "Shell"),
                                           ("SHELL", "Shell")])
def test_a_fuel_receipt_gets_the_brand_it_has_become(client, monkeypatch, heading, want):
    assert prefill(client, monkeypatch, RECEIPT.replace("SHELL", heading, 1))["vendor"] == want


def test_the_vendor_pie_groups_names_that_are_one_business(admin, fills):
    one, two, three = fills
    admin.execute("UPDATE garagebooks.expense SET vendor = 'Woolworths Caltex' WHERE id = %s", (one,))
    admin.execute("UPDATE garagebooks.expense SET vendor = 'EG Club' WHERE id = %s", (two,))
    admin.execute("UPDATE garagebooks.expense SET vendor = 'Ampol' WHERE id = %s", (three,))
    got = {r["Vendor"]: float(r["Fuel cost"]) for r in rows_of(admin, "Fuel by vendor")}
    assert got == {"Ampol": 180.0}
