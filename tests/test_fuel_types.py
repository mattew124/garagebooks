"""Fuel types: a list the owner edits, chosen on a fill-up, shown with it, and read from a receipt's pump line."""
import pytest

from garagebooks import db, invoices
from tests.test_app import ORIGIN, category_id
from tests.test_fuel import client, post, ute  # noqa: F401 - fixtures
from tests.test_fuel_receipt import RECEIPT

pytestmark = pytest.mark.usefixtures("admin")


def names(admin):
    return [r["name"] for r in admin.execute("SELECT name FROM garagebooks.fuel_type ORDER BY sort_order, lower(name)")]


def type_id(admin, name):
    return admin.execute("SELECT id FROM garagebooks.fuel_type WHERE name = %s", (name,)).fetchone()["id"]


def stored(admin):
    return admin.execute("SELECT e.fuel_type_id, t.name FROM garagebooks.expense e "
                         "LEFT JOIN garagebooks.fuel_type t ON t.id = e.fuel_type_id ORDER BY e.id DESC LIMIT 1").fetchone()


def test_the_list_starts_with_the_common_australian_grades(admin):
    assert names(admin) == ["Unleaded 91", "Premium 95", "Premium 98", "E10", "Diesel", "LPG"]


def test_the_type_chosen_on_a_fill_up_is_kept_shown_again_and_listed(client, admin, ute):
    diesel = type_id(admin, "Diesel")
    assert post(admin, client, fuel_type=str(diesel)).status_code == 303
    assert stored(admin)["name"] == "Diesel"
    eid = admin.execute("SELECT id FROM garagebooks.expense").fetchone()["id"]
    assert f'<option value="{diesel}" selected' in client.get(f"/{eid}/edit").data.decode()
    assert "Diesel" in client.get("/").data.decode() and "Diesel" in client.get(f"/{eid}").data.decode()


@pytest.mark.parametrize(("over", "why"), [
    pytest.param({"litres": "", "unit_price": ""}, "no litres to say what was bought", id="no-litres"),
    pytest.param({"fuel_type": "99999"}, "not one of the types", id="unknown-type"),
])
def test_a_type_is_only_kept_with_litres_and_only_from_the_list(client, admin, ute, over, why):
    resp = post(admin, client, **{"fuel_type": str(type_id(admin, "LPG")), **over})
    if over.get("fuel_type"):
        assert resp.status_code == 400
    else:
        assert resp.status_code == 303 and stored(admin)["fuel_type_id"] is None, why


def test_a_type_can_be_added_renamed_and_removed_and_a_removed_one_leaves_its_fill_ups_without(client, admin, ute):
    assert client.post("/categories/fuel-types", data={"name": " Premium  Diesel "}, headers=ORIGIN).status_code == 303
    assert "Premium Diesel" in names(admin)
    assert client.post("/categories/fuel-types", data={"name": "premium diesel"}, headers=ORIGIN).status_code == 400   # same, ignoring case
    pid = type_id(admin, "Premium Diesel")
    assert client.post(f"/categories/fuel-types/{pid}/rename", data={"name": "Diesel Plus"}, headers=ORIGIN).status_code == 303
    assert "Diesel Plus" in names(admin) and "Premium Diesel" not in names(admin)
    assert client.post(f"/categories/fuel-types/{pid}/rename", data={"name": "diesel"}, headers=ORIGIN).status_code == 400
    assert post(admin, client, fuel_type=str(pid)).status_code == 303
    assert client.post(f"/categories/fuel-types/{pid}/delete", headers=ORIGIN).status_code == 303
    assert "Diesel Plus" not in names(admin) and stored(admin)["fuel_type_id"] is None


def test_the_categories_page_lists_the_types(client, admin):
    page = client.get("/categories").data.decode()
    assert 'id="fuel-types"' in page and "Premium 98" in page


@pytest.mark.parametrize(("text", "expected"), [
    pytest.param(RECEIPT, "Premium 95", id="premium-95-on-the-pump-line"),
    pytest.param("BP\nPUMP 3\nUNLEADED\n30.00L @ $2.000/L 60.00", "Unleaded 91", id="unleaded-is-91"),
    pytest.param("Ampol\nPUMP 2\nE10\n30.00L @ $2.000/L 60.00", "E10", id="e10"),
    pytest.param("Shell\nPUMP 2\nV-Power 98\nDIESEL", "Diesel", id="diesel-wins-over-a-number"),
    pytest.param("Shell\nPUMP 2\nP98 30.00L", "Premium 98", id="p98"),
    pytest.param("Ampol\nPUMP 2\nULP91", "Unleaded 91", id="ulp91"),
    pytest.param("Bob's Tyres invoice 4 tyres", None, id="not-a-fuel-receipt"),
])
def test_the_grade_on_a_receipt_names_the_fuel_type(text, expected):
    assert invoices.fuel_grade(text) == expected


def test_the_prefill_proposes_the_type_by_its_id(client, admin, ute):
    import io
    from tests.e2e.test_forms import readable_pdf
    pdf = readable_pdf("SHELL PUMP #1 PREMIUM 95) Tj 0 -30 Td (40.00L @ $2.000/L 80.00) Tj 0 -30 Td (TOTAL $77.00) Tj 0 -30 Td (05/03/26 07:45")
    got = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(pdf), "r.pdf")}, headers=ORIGIN).get_json()
    assert got["fuel_type_id"] == type_id(admin, "Premium 95")
