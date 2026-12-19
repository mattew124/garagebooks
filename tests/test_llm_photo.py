"""Reading a photo with the LLM when the text read from it gave no amount (Settings, off unless ticked), thriftily:
once per photo, within a daily limit, and not again for a while after Google says its quota is used up."""

import base64
import io
import json
from datetime import date, timedelta

import pytest
from PIL import Image

from garagebooks import db, images, invoices, llm
from tests.test_app import ORIGIN, category_id
from tests.test_images import photo
from tests.test_llm import API_KEY, FakeGemini, turn_on, web  # noqa: F401 - fixtures

pytestmark = pytest.mark.usefixtures("admin")

FUEL = {"amount": "95.80", "date": "2026-12-02", "vendor": "Example Fuel", "category": "Fuel",
        "litres": "48.02", "unit_price": "1.995", "time": "08:17"}


def clear_ai_state(admin):
    admin.execute("UPDATE garagebooks.setting SET llm_provider = NULL, llm_model = NULL, llm_api_key = NULL, "
                  "llm_image = false, llm_daily_limit = 20")
    admin.execute("DELETE FROM garagebooks.llm_use")


@pytest.fixture(autouse=True)
def reset(admin):
    """The setting row, the day's count and what is remembered are shared: start every test clean (another test file
    on the same worker may have left a count behind, which stops the asking) and leave none of it for the next."""
    llm.PAUSED.clear()
    llm.PHOTO_ANSWERS.clear()
    clear_ai_state(admin)
    try:
        yield
    finally:
        clear_ai_state(admin)


def read_photo(client, monkeypatch, size=(60, 40), text="", name="IMG_0001.jpg", fmt="JPEG"):
    """Choose a photo on the Add page whose text can't be read (`text`)."""
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: text)
    return client.post("/api/prefill", headers=ORIGIN,
                       data={"invoice_file": (io.BytesIO(photo(fmt, size=size)), name, "image/jpeg")}).get_json()


def generate_calls(fake):
    return [c for c in fake.calls if "generateContent" in c["url"]]


def sent_image(call):
    (part,) = [p for p in call["body"]["contents"][0]["parts"] if "inline_data" in p]
    return part["inline_data"]


def test_an_unreadable_photo_is_sent_to_gemini_when_ticked_and_its_answer_filled_in(web, admin, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = FUEL
    got = read_photo(client, monkeypatch)
    assert (got["amount"], got["date"], got["vendor"]) == ("95.80", "2026-12-02", "Example Fuel")
    assert got["litres"] == "48.02" and got["category_id"] == category_id(admin, "Fuel")
    assert {"amount", "date", "vendor"} <= set(got["ai_fields"]) and got["ai_by"] == "Gemini"
    (call,) = generate_calls(fake)
    image = sent_image(call)
    assert image["mime_type"] == "image/jpeg" and base64.b64decode(image["data"])[:3] == b"\xff\xd8\xff"
    assert API_KEY not in json.dumps(call["url"])


def test_the_photo_is_not_sent_while_the_option_is_off(web, monkeypatch):
    client, fake = web
    turn_on(client)
    fake.answer = FUEL
    read_photo(client, monkeypatch, text="")
    assert not [c for c in generate_calls(fake) if "inline_data" in json.dumps(c["body"])]


def test_the_photo_is_sent_whenever_a_field_is_still_blank_even_if_the_text_gave_the_amount(web, monkeypatch):
    """OCR rarely gets everything (the fuel type, a handwritten odometer): with the option ticked the photo goes too."""
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {"fuel_grade": "Premium 95", "odometer_km": "104006"}
    got = read_photo(client, monkeypatch, text="Example Fuel\nTOTAL $95.80\n")
    (call,) = generate_calls(fake)
    assert sent_image(call)["mime_type"] == "image/jpeg"
    assert got["amount"] == "95.80" and got["odometer_km"] == "104006" and got["fuel_type_id"] is not None


def test_a_pdf_is_never_sent_as_an_image(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: "")
    client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf", "application/pdf")})
    assert generate_calls(fake) == []


def test_a_large_photo_is_shrunk_before_it_is_sent(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = FUEL
    read_photo(client, monkeypatch, size=(3200, 2400))
    sent = Image.open(io.BytesIO(base64.b64decode(sent_image(generate_calls(fake)[0])["data"])))
    assert max(sent.size) == images.READING_SIDE


def test_the_same_photo_is_asked_about_once(web, monkeypatch):
    """Choosing it again, or ticking "as taken", must not spend another request."""
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = FUEL
    first = read_photo(client, monkeypatch)
    again = read_photo(client, monkeypatch)
    assert len(generate_calls(fake)) == 1 and again["amount"] == first["amount"] == "95.80"


def test_the_daily_limit_stops_the_asking_and_says_so(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1", llm_daily_limit="2")
    fake.answer = FUEL
    got = [read_photo(client, monkeypatch, size=(60 + n, 40)) for n in range(3)]
    assert len(generate_calls(fake)) == 2
    assert got[1]["amount"] == "95.80" and got[2]["amount"] is None
    assert "limit" in got[2]["ai_note"] and "2" in got[2]["ai_note"]


def test_the_limit_counts_text_requests_too(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_daily_limit="1")
    fake.answer = {"amount": "30.00"}
    for _ in range(2):
        monkeypatch.setattr(invoices, "extract_text", lambda pdf: "EXAMPLE WASH CO\n  30.00 paid\n")
        client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf")})
    assert len(generate_calls(fake)) == 1


def test_after_google_says_the_quota_is_used_up_nothing_more_is_sent_for_a_while(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.status = 429
    read_photo(client, monkeypatch, size=(60, 40))
    fake.status = 200
    fake.answer = FUEL
    got = read_photo(client, monkeypatch, size=(61, 40))
    assert len(generate_calls(fake)) == 1 and got["amount"] is None and "quota" in got["ai_note"]


def test_an_answer_that_does_not_add_up_keeps_the_amount_but_not_the_fuel_figures(web, monkeypatch):
    client, fake = web
    turn_on(client, llm_image="1")
    fake.answer = {**FUEL, "unit_price": "2.500"}
    got = read_photo(client, monkeypatch)
    assert got["amount"] == "95.80" and got["litres"] is None and got["unit_price"] is None


# ---- Settings, and the count ----------------------------------------------------------------------------------

def test_the_photo_option_and_limit_are_saved_and_shown(web, admin):
    client, _ = web
    turn_on(client, llm_image="1", llm_daily_limit="15")
    assert admin.execute("SELECT llm_image, llm_daily_limit FROM garagebooks.setting").fetchone() == {"llm_image": True, "llm_daily_limit": 15}
    page = client.get("/settings/ai").get_data(as_text=True)
    assert 'name="llm_image"' in page and "checked" in page.split('name="llm_image"')[1][:80] and 'value="15"' in page


@pytest.mark.parametrize("limit", ["0", "-3", "abc", "5000"])
def test_a_daily_limit_that_cant_work_is_refused(web, admin, limit):
    client, _ = web
    resp = turn_on(client, llm_daily_limit=limit)
    assert resp.status_code == 400 and "limit" in resp.get_data(as_text=True).lower()
    assert admin.execute("SELECT llm_provider FROM garagebooks.setting").fetchone()["llm_provider"] is None


def test_a_request_is_only_taken_within_the_days_limit(admin):
    today = date(2026, 12, 17)
    taken = [db.take_llm_request(admin, today, 2) for _ in range(3)]
    assert taken == [True, True, False]
    assert db.take_llm_request(admin, today + timedelta(days=1), 2) is True
    assert admin.execute("SELECT requests FROM garagebooks.llm_use WHERE day = %s", (today,)).fetchone()["requests"] == 2
