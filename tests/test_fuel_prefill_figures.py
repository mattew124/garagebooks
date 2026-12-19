"""A fuel receipt's third figure is worked out from the other two, and Gemini is asked for the fuel type."""
import io
from decimal import Decimal as D

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN
from tests.test_fuel_receipt import RECEIPT
from tests.test_llm import turn_on, web  # noqa: F401 - fixtures
from tests.test_llm_photo import FUEL, generate_calls, read_photo, reset  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")


@pytest.mark.parametrize(("have", "want"), [
    pytest.param({"amount": D("95.80"), "litres": D("48.02")}, {"unit_price": D("1.995")}, id="price-from-amount-and-litres"),
    pytest.param({"amount": D("95.80"), "unit_price": D("1.995")}, {"litres": D("48.02")}, id="litres-from-amount-and-price"),
    pytest.param({"litres": D("48.02"), "unit_price": D("1.995")}, {"amount": D("95.80")}, id="amount-from-litres-and-price"),
    pytest.param({"amount": D("95.80")}, {}, id="one-figure-gives-nothing"),
    pytest.param({}, {}, id="no-figure-gives-nothing"),
    pytest.param({"amount": D("95.80"), "litres": D("0")}, {}, id="zero-litres-are-not-divided-by"),
    pytest.param({"amount": D("95.80"), "litres": D("48.02"), "unit_price": D("2.100")}, {}, id="all-three-are-left-as-read"),
])
def test_the_missing_one_of_amount_litres_and_price_is_worked_out_from_the_other_two(have, want):
    guess = {"amount": None, "litres": None, "unit_price": None, **have}
    invoices.complete_fuel_figures(guess)
    assert {k: v for k, v in guess.items() if v is not None and k not in have} == want
    assert {k: guess[k] for k in have} == have


def test_a_photo_with_only_the_amount_and_litres_gets_its_price(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {k: v for k, v in FUEL.items() if k != "unit_price"}
    got = read_photo(client, monkeypatch)
    assert (got["amount"], got["litres"], got["unit_price"]) == ("95.80", "48.02", "1.995")


def test_a_photo_with_only_the_amount_and_price_gets_its_litres(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {k: v for k, v in FUEL.items() if k != "litres"}
    got = read_photo(client, monkeypatch)
    assert (got["amount"], got["litres"], got["unit_price"]) == ("95.80", "48.02", "1.995")


def test_a_photo_with_only_litres_and_price_gets_its_amount(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {k: v for k, v in FUEL.items() if k != "amount"}
    got = read_photo(client, monkeypatch)
    assert (got["amount"], got["litres"], got["unit_price"]) == ("95.80", "48.02", "1.995")


def test_the_fuel_type_on_a_photo_is_asked_for_and_filled_in(web, admin, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {**FUEL, "fuel_grade": "premium 95"}
    got = read_photo(client, monkeypatch)
    (premium,) = [r["id"] for r in admin.execute("SELECT id FROM garagebooks.fuel_type WHERE name = 'Premium 95'")]
    assert got["fuel_type_id"] == premium and "fuel_type" in got["ai_fields"]
    (call,) = generate_calls(fake)
    asked = call["body"]["contents"][0]["parts"][0]["text"]
    assert '"fuel_grade"' in asked and "Premium 95" in asked and "Diesel" in asked


@pytest.mark.parametrize("answer", ["Super Duper 120", "", None], ids=["not-in-the-list", "empty", "null"])
def test_a_fuel_type_that_is_not_in_the_list_is_left_blank(web, monkeypatch, answer):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {**FUEL, "fuel_grade": answer}
    got = read_photo(client, monkeypatch)
    assert got["fuel_type_id"] is None and "fuel_type" not in got["ai_fields"]


def test_the_fuel_type_is_not_asked_when_the_receipt_text_already_names_it(web, monkeypatch):
    client, fake = web
    turn_on(client)
    fake.answer = {"odometer_km": "104006"}
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: RECEIPT)
    got = client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf")},
                      headers=ORIGIN).get_json()
    assert got["fuel_type_id"] is not None
    for call in generate_calls(fake):
        assert '"fuel_grade"' not in call["body"]["contents"][0]["parts"][0]["text"]
