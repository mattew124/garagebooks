"""Reading what the built-in rules couldn't with an LLM (Google Gemini), when the owner turns it on in Settings.

Gemini is never reached: a stand-in transport answers as its REST API does. The receipts are invented.
"""
import io
import json
import logging
from datetime import date
from decimal import Decimal

import psycopg
import pytest
from cryptography.fernet import Fernet
from psycopg.rows import dict_row

from garagebooks import create_app, invoices, llm, secretbox
from tests.test_app import ORIGIN, category_id

pytestmark = pytest.mark.usefixtures("admin")


@pytest.fixture(autouse=True)
def ai_off_afterwards(admin):
    """The setting row is shared: a test that turns reading with AI on must not leave it on for the next."""
    try:
        yield
    finally:
        admin.execute("UPDATE garagebooks.setting SET llm_provider = NULL, llm_model = NULL, llm_api_key = NULL")

KEY = Fernet.generate_key().decode()
API_KEY = "AIza-example-key-0000000000000000000"
CATS = ["Fuel", "Service", "Tyres", "Car wash"]
TODAY = date(2026, 12, 5)

# A receipt the rules can't read: no total line, no labelled date, a heading that is a logo's garble.
RECEIPT = """\
~~ ### ~~
EXAMPLE WASH CO
10 Example Street Exampleton QLD 4000
PH 07 0000 0000   ABN 11 111 111 111
Premium wash            25.00
Tyre shine               5.00
**** **** **** 1234   VISA
ARQC: 3B132CE26D0A0828   AID A0000000031010
APPROVAL CODE 123456   RRN 000000123456
     $30.00 paid   05.12.26
"""


class FakeGemini:
    """Gemini's REST API as far as the app uses it: generateContent and the model list."""

    def __init__(self, answer=None, status=200, models=("gemini-3.5-flash-lite", "gemini-x-pro"), error=None):
        self.answer, self.status, self.models, self.error, self.calls = answer or {}, status, models, error, []

    def __call__(self, method, url, data=None, headers=None, timeout=None):
        self.calls.append({"method": method, "url": url, "body": json.loads(data) if data else None,
                           "headers": headers or {}})
        if self.error:
            raise llm.LlmError(self.error)
        if self.status != 200:
            return self.status, {"error": {"code": self.status, "message": "API key not valid. Please pass a valid API key."}}
        if url.endswith("/models") or "/models?" in url:
            return 200, {"models": [{"name": f"models/{m}", "supportedGenerationMethods": ["generateContent"]}
                                    for m in self.models] + [{"name": "models/embed-1",
                                                              "supportedGenerationMethods": ["embedContent"]}]}
        return 200, {"candidates": [{"content": {"parts": [{"text": json.dumps(self.answer)}]}}]}


# ---- what is sent ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("line", "gone"), [
    ("**** **** **** 1234   VISA", "1234"),
    ("VISA DEBIT xxxx4942 (t)", "4942"),
    ("ARQC: 3B132CE26D0A0828", "3B132CE26D0A0828"),
    ("AID A0000000031010", "A0000000031010"),
    ("APPROVAL CODE 123456", "123456"),
    ("RRN 000000123456", "000000123456"),
    ("MID: 10000001  TID: 20000002", "10000001"),
    ("Card number 4111 1111 1111 1111", "4111"),
    ("BSB 000-000 Account 12345678", "12345678"),
    ("Contact: someone@example.com", "someone@example.com"),
])
def test_card_terminal_and_account_details_are_never_sent(line, gone):
    assert gone not in llm.redact(f"EXAMPLE WASH CO\n{line}\nTOTAL $30.00")


def test_what_reads_the_sale_is_kept():
    kept = llm.redact(RECEIPT)
    for piece in ("EXAMPLE WASH CO", "Premium wash", "25.00", "$30.00 paid", "05.12.26", "Exampleton QLD 4000"):
        assert piece in kept


def test_with_no_model_chosen_the_flash_lite_model_is_asked():
    """The free tier's models vary: -latest timed out on a photo, and others were withdrawn or busy; flash-lite answered
    a photo in a couple of seconds."""
    fake = FakeGemini({"amount": "30.00"})
    llm.Gemini(API_KEY, None, fake).read(RECEIPT, ["amount"], CATS)
    assert fake.calls[0]["url"].endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert llm.parse_model("gemini-3.5-flash-lite") is None


def test_the_request_asks_only_for_the_missing_fields_and_keeps_the_key_out_of_the_address():
    fake = FakeGemini({"amount": "30.00"})
    llm.Gemini(API_KEY, "gemini-flash-latest", fake).read(RECEIPT, ["amount", "date"], CATS)
    (call,) = fake.calls
    assert call["url"].endswith("/models/gemini-flash-latest:generateContent") and API_KEY not in call["url"]
    assert call["headers"]["x-goog-api-key"] == API_KEY
    prompt = call["body"]["contents"][0]["parts"][0]["text"]
    assert '"amount"' in prompt and '"date"' in prompt and '"vendor"' not in prompt
    assert "1234" not in prompt and "3B132CE26D0A0828" not in prompt          # redacted before sending
    assert call["body"]["generationConfig"]["responseMimeType"] == "application/json"


@pytest.mark.parametrize(("fake", "says"), [
    pytest.param(FakeGemini(status=400), "API key", id="bad-key"),
    pytest.param(FakeGemini(status=429), "quota", id="quota"),
    pytest.param(FakeGemini(status=404), "model", id="no-such-model"),
    pytest.param(FakeGemini(status=503), "unavailable", id="down"),
    pytest.param(FakeGemini(error="Couldn't reach Gemini: timed out"), "reach", id="network"),
])
def test_a_refusal_is_an_error_in_plain_words(fake, says):
    with pytest.raises(llm.LlmError, match=says):
        llm.Gemini(API_KEY, "gemini-flash-latest", fake).read(RECEIPT, ["amount"], CATS)


@pytest.mark.parametrize("text", ["not json", "[1, 2]", ""])
def test_an_answer_that_isnt_an_object_is_an_error(text):
    def fake(method, url, data=None, headers=None, timeout=None):
        return 200, {"candidates": [{"content": {"parts": [{"text": text}]}}]}

    with pytest.raises(llm.LlmError):
        llm.Gemini(API_KEY, "m", fake).read(RECEIPT, ["amount"], CATS)


def test_an_answer_in_a_code_fence_is_read():
    def fake(method, url, data=None, headers=None, timeout=None):
        return 200, {"candidates": [{"content": {"parts": [{"text": '```json\n{"amount": "30.00"}\n```'}]}}]}

    assert llm.Gemini(API_KEY, "m", fake).read(RECEIPT, ["amount"], CATS) == {"amount": "30.00"}


def test_the_model_list_keeps_those_that_write_text():
    assert llm.Gemini(API_KEY, "m", FakeGemini()).models() == ["gemini-3.5-flash-lite", "gemini-x-pro"]


# ---- what is believed -----------------------------------------------------------------------------------------

def check(found, text=RECEIPT):
    return llm.checked(found, text, CATS, TODAY)


@pytest.mark.parametrize(("found", "kept"), [
    pytest.param({"amount": "30.00"}, {"amount": Decimal("30.00")}, id="printed-amount"),
    pytest.param({"amount": "$30"}, {"amount": Decimal("30.00")}, id="dollar-sign"),
    pytest.param({"amount": "35.00"}, {}, id="amount-not-printed"),
    pytest.param({"amount": "-30.00"}, {}, id="negative"),
    pytest.param({"date": "2026-12-05"}, {"date": date(2026, 12, 5)}, id="date"),
    pytest.param({"date": "2026-12-25"}, {}, id="future-date"),
    pytest.param({"date": "1999-12-05"}, {}, id="ancient-date"),
    pytest.param({"date": "05/12/2026"}, {}, id="not-iso"),
    pytest.param({"time": "17:45"}, {"time": "17:45"}, id="time"),
    pytest.param({"time": "25:00"}, {}, id="bad-time"),
    pytest.param({"vendor": "  Example Wash Co "}, {"vendor": "Example Wash Co"}, id="vendor"),
    pytest.param({"vendor": "x" * 101}, {}, id="vendor-too-long"),
    pytest.param({"category": "car wash"}, {"category": "Car wash"}, id="category-any-case"),
    pytest.param({"category": "Parking"}, {}, id="unknown-category"),
    pytest.param({"odometer_km": "45120"}, {}, id="odometer-not-printed"),
    pytest.param({"amount": None, "vendor": ""}, {}, id="nothing"),
    pytest.param({"colour": "red"}, {}, id="unasked-field"),
])
def test_only_a_plausible_figure_printed_on_the_document_is_believed(found, kept):
    assert check(found) == kept


@pytest.mark.parametrize(("found", "kept"), [
    pytest.param({"litres": "40.00", "unit_price": "2.000", "amount": "80.00"},
                 {"litres": Decimal("40.00"), "unit_price": Decimal("2.000"), "amount": Decimal("80.00")}, id="adds-up"),
    pytest.param({"litres": "40.00", "unit_price": "2.500", "amount": "80.00"}, {"amount": Decimal("80.00")},
                 id="does-not-add-up"),
])
def test_litres_and_price_are_only_believed_when_they_multiply_out(found, kept):
    text = "PUMP 2  ULP\n40.00 L  2.000 2.500\nPAID 80.00\n05/12/2026"
    assert check(found, text) == kept


# ---- on the Add page ------------------------------------------------------------------------------------------

@pytest.fixture()
def web(pg, monkeypatch):
    """The app with the encryption key, and Gemini's stand-in (its answer set per test)."""
    monkeypatch.delenv("BASE_PATH", raising=False)
    monkeypatch.setenv("GARAGEBOOKS_ENCRYPTION_KEY", KEY)
    fake = FakeGemini()
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row), llm_transport=fake)
    app.testing = True
    return app.test_client(), fake


def turn_on(client, **extra):
    form = {"llm_provider": "gemini", "llm_model": llm.DEFAULT_MODEL, "llm_api_key": API_KEY, **extra}
    return client.post("/settings/ai", data=form, headers=ORIGIN)


def prefill(client, monkeypatch, text=RECEIPT):
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: text)
    return client.post("/api/prefill", data={"invoice_file": (io.BytesIO(b"%PDF-1.4 x"), "Scan.pdf")},
                       headers=ORIGIN).get_json()


def test_gemini_fills_what_the_rules_left_blank_and_says_which(web, admin, monkeypatch):
    client, fake = web
    turn_on(client)
    fake.answer = {"amount": "30.00", "date": "2026-12-05", "vendor": "Example Wash Co", "category": "Service"}
    got = prefill(client, monkeypatch)
    assert (got["amount"], got["date"], got["vendor"]) == ("30.00", "2026-12-05", "Example Wash Co")
    assert got["category_id"] == category_id(admin, "Service")
    assert set(got["ai_fields"]) >= {"amount", "date", "vendor", "category_id"} and got["ai_by"] == "Gemini"
    asked = fake.calls[-1]["body"]["contents"][0]["parts"][0]["text"]
    assert '"amount"' in asked and "1234" not in asked


def test_a_field_the_rules_read_is_never_replaced(web, monkeypatch):
    client, fake = web
    turn_on(client)
    fake.answer = {"amount": "25.00", "date": "2026-12-05"}
    got = prefill(client, monkeypatch, RECEIPT + "TOTAL $30.00\n")
    assert got["amount"] == "30.00" and "amount" not in got["ai_fields"]
    assert '"amount"' not in fake.calls[-1]["body"]["contents"][0]["parts"][0]["text"]


def test_nothing_is_sent_while_it_is_off_or_nothing_is_missing(web, monkeypatch):
    client, fake = web
    prefill(client, monkeypatch)                                  # off: never turned on
    turn_on(client)
    full = "Example Motors Pty Ltd\nTAX INVOICE\nInvoice date: 05/12/2026\nService\nTOTAL $300.00\n"
    got = prefill(client, monkeypatch, full)
    assert [c for c in fake.calls if "generateContent" in c["url"]] == [] and got["ai_fields"] == []


def test_a_refusal_leaves_the_form_as_the_rules_read_it_and_says_why(web, monkeypatch, caplog):
    client, fake = web
    turn_on(client)
    fake.status = 429
    got = prefill(client, monkeypatch)
    assert got["amount"] is None and got["ai_fields"] == [] and "quota" in got["ai_note"]
    assert API_KEY not in caplog.text


# ---- Settings -------------------------------------------------------------------------------------------------

def stored(admin):
    return admin.execute("SELECT llm_provider, llm_model, llm_api_key FROM garagebooks.setting").fetchone()


def test_the_key_is_kept_encrypted_and_never_shown_again(web, admin):
    client, _ = web
    assert turn_on(client).status_code == 303
    row = stored(admin)
    assert row["llm_provider"] == "gemini" and row["llm_model"] is None        # the default: follows the app's
    assert row["llm_api_key"] and API_KEY not in row["llm_api_key"]
    assert secretbox.SecretBox(KEY).decrypt(row["llm_api_key"].encode()).decode() == API_KEY
    page = client.get("/settings/ai").get_data(as_text=True)
    assert API_KEY not in page and "A key is saved" in page and f'value="{llm.DEFAULT_MODEL}"' in page


def test_a_blank_key_keeps_the_saved_one_and_remove_clears_it(web, admin):
    client, _ = web
    turn_on(client)
    before = stored(admin)["llm_api_key"]
    assert turn_on(client, llm_api_key="", llm_model="gemini-x-pro").status_code == 303
    assert stored(admin)["llm_api_key"] == before and stored(admin)["llm_model"] == "gemini-x-pro"
    assert client.post("/settings/ai", data={"llm_provider": "", "llm_clear": "1"}, headers=ORIGIN).status_code == 303
    assert stored(admin)["llm_provider"] is None and stored(admin)["llm_api_key"] is None


@pytest.mark.parametrize(("form", "says"), [
    pytest.param({"llm_provider": "gemini", "llm_model": "gemini-flash-latest", "llm_api_key": ""}, "API key", id="no-key"),
    pytest.param({"llm_provider": "openai", "llm_api_key": API_KEY}, "provider", id="unknown-provider"),
    pytest.param({"llm_provider": "gemini", "llm_model": "bad model/../x", "llm_api_key": API_KEY}, "model", id="bad-model"),
])
def test_a_setting_that_cant_work_is_refused(web, admin, form, says):
    client, _ = web
    page = client.post("/settings/ai", data=form, headers=ORIGIN)
    assert page.status_code == 400 and says in page.get_data(as_text=True)
    assert stored(admin)["llm_provider"] is None


def test_without_the_encryption_key_the_card_says_what_is_needed(pg, monkeypatch):
    monkeypatch.delenv("GARAGEBOOKS_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("EXPENSES_ENCRYPTION_KEY", raising=False)
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    app.testing = True
    client = app.test_client()
    assert "GARAGEBOOKS_ENCRYPTION_KEY" in client.get("/settings/ai").get_data(as_text=True)
    assert turn_on(client).status_code == 400


@pytest.mark.parametrize(("fake", "says"), [
    pytest.param(FakeGemini(), "gemini-3.5-flash-lite is available", id="works"),
    pytest.param(FakeGemini(models=("gemini-x-pro",)), "among the models it can use", id="model-missing"),
    pytest.param(FakeGemini(status=400), "API key", id="bad-key"),
])
def test_the_test_button_lists_what_the_key_can_use(pg, monkeypatch, fake, says, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("GARAGEBOOKS_ENCRYPTION_KEY", KEY)
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row), llm_transport=fake)
    app.testing = True
    client = app.test_client()
    turn_on(client)
    page = client.post("/settings/ai/test", headers=ORIGIN).get_data(as_text=True)
    assert says in page and API_KEY not in page and API_KEY not in caplog.text
    assert all("generateContent" not in c["url"] for c in fake.calls)          # no document is sent to test
