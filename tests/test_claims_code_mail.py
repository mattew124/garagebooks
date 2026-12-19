"""Finding the provider's sign-in code in the connected mailbox (garagebooks.claims.code_from_mail).
All values are invented."""


import re

from garagebooks import claims

SINCE = "2026-12-04T01:00:00+00:00"
# the sender of the provider's code emails: the name says it, the address is Microsoft's
SMART_NAME = "Microsoft on behalf of Smart"
SMART_ADDRESS = "msonlineservicesteam@microsoftonline.com"


SMART_SUBJECT = "Smart account email verification code"


def mail(mid, received, name="Example Provider", address="no-reply@provider.example", subject=""):
    return {"id": mid, "receivedDateTime": received, "subject": subject,
            "from": {"emailAddress": {"name": name, "address": address}}}


def reader(texts):
    return lambda mid: texts[mid]


def test_takes_the_code_from_the_newest_matching_email_after_since():
    msgs = [mail("new", "2026-12-04T01:00:30Z"), mail("old", "2026-12-04T00:50:00Z")]
    found = claims.code_from_mail(msgs, SINCE, "provider.example", reader({"new": "Your code is 123456.", "old": "654321"}))
    assert found == ("new", "123456")


def test_ignores_other_senders_and_older_emails():
    msgs = [mail("friend", "2026-12-04T01:00:30Z", "A Friend", "friend@example.com"), mail("old", "2026-12-04T00:59:00Z")]
    assert claims.code_from_mail(msgs, SINCE, "provider.example", reader({"friend": "111111", "old": "222222"})) is None


def test_matches_the_senders_name_too_and_ignores_case():
    msgs = [mail("m", "2026-12-04T01:01:00Z", "Example PROVIDER", "x@mail.example")]
    assert claims.code_from_mail(msgs, SINCE, "example provider", reader({"m": "Code 000123"})) == ("m", "000123")


def test_a_hint_matches_ignoring_spaces_and_case():
    msgs = [mail("m", "2026-12-04T01:01:00Z", SMART_NAME, SMART_ADDRESS)]
    assert claims.code_from_mail(msgs, SINCE, "smart", reader({"m": "Code 111222"})) == ("m", "111222")
    assert claims.code_from_mail(msgs, SINCE, "On Behalf Of SMART", reader({"m": "Code 111222"})) == ("m", "111222")


def test_the_subject_counts_too_so_a_changed_sender_still_matches():
    msgs = [mail("m", "2026-12-04T01:01:00Z", "Some Other Sender", "noreply@elsewhere.example", SMART_SUBJECT)]
    assert claims.code_from_mail(msgs, SINCE, "smart", reader({"m": "Code 333444"})) == ("m", "333444")
    other = [mail("o", "2026-12-04T01:01:00Z", "A Friend", "f@example.com", "Lunch on Friday")]
    assert claims.code_from_mail(other, SINCE, "smart", reader({"o": "Code 333444"})) is None


def test_wants_exactly_one_six_digit_number():
    msgs = [mail("two", "2026-12-04T01:01:00Z")]
    assert claims.code_from_mail(msgs, SINCE, "provider", reader({"two": "Code 123456, ref 654321"})) is None
    assert claims.code_from_mail(msgs, SINCE, "provider", reader({"two": "Code 12345678"})) is None


def test_no_hint_or_bad_since_finds_nothing():
    msgs = [mail("m", "2026-12-04T01:01:00Z")]
    assert claims.code_from_mail(msgs, SINCE, "", reader({"m": "123456"})) is None
    assert claims.code_from_mail(msgs, "not a time", "provider", reader({"m": "123456"})) is None
    assert claims.code_from_mail(msgs, None, "provider", reader({"m": "123456"})) is None


def test_a_few_seconds_before_since_still_counts_for_clock_differences():
    msgs = [mail("m", "2026-12-04T00:59:57Z")]
    assert claims.code_from_mail(msgs, SINCE, "provider", reader({"m": "123456"})) == ("m", "123456")


# ---- the status check sends the code it finds ----------------------------------------------------------

import pytest  # noqa: E402

from tests.fake_connector import TOKEN, Fake  # noqa: E402
from tests.test_mailbox import (FakeOutlook, connect_mailbox, ms, save_credentials)  # noqa: E402, F401  (fixtures)
from tests.test_onedrive import app_for  # noqa: E402, F401  (fixture)

ORIGIN = {"Origin": "http://localhost"}


@pytest.fixture()
def fake():
    server = Fake()
    server.url = server.start()
    yield server
    server.stop()


def sign_in_page(app_for, ms, fake, monkeypatch, channel="email", mail_from="provider.example"):
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", fake.url)
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)
    client = app_for(ms)
    save_credentials(client)
    connect_mailbox(client, ms)
    fake.config["signed_in"] = False
    body = {"channel": channel, **({"mail_from": mail_from} if mail_from is not None else {})}
    assert client.post("/claims/signin", json=body, headers=ORIGIN).get_json()["ok"]
    return client


def sent_codes(fake):
    return [c[3]["code"] for c in fake.calls if c[1] == "/v1/signin/code"]


def code_email(received, text="Your sign-in code is 123456", address="no-reply@provider.example"):
    return {"id": "CODE1", "subject": "Your code", "from": {"emailAddress": {"name": "Provider", "address": address}},
            "receivedDateTime": received, "hasAttachments": False, "webLink": "https://outlook.live.com/x",
            "attachments": [], "_body": text}


def test_the_sign_in_request_carries_the_chosen_channel_and_remembers_it(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    assert [c[3] for c in fake.calls if c[1] == "/v1/signin"] == [{"channel": "email"}]
    again = client.post("/claims/signin", json={}, headers=ORIGIN).get_json()
    assert again["ok"], "no choice sent: the saved one is used"
    assert [c[3] for c in fake.calls if c[1] == "/v1/signin"][-1] == {"channel": "email"}


def test_sms_is_the_default_and_other_channels_are_refused(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch, channel="sms", mail_from=None)
    assert [c[3] for c in fake.calls if c[1] == "/v1/signin"] == [{"channel": "sms"}]
    for bad in ({"channel": "fax"}, {"channel": "email", "mail_from": "x" * 201}, {"mail_from": 5}):
        resp = client.post("/claims/signin", json=bad, headers=ORIGIN)
        assert resp.status_code == 400, bad
    assert len([c for c in fake.calls if c[1] == "/v1/signin"]) == 1


def test_the_sign_in_card_offers_the_choice_and_shows_what_was_saved(app_for, ms, fake, monkeypatch, admin):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    fake.config["signed_in"] = False
    page = client.get("/claims").data.decode()
    assert 'name="channel"' in page and 'value="email" selected' in page and 'value="provider.example"' in page


def test_the_word_box_starts_with_smart_as_a_real_value_and_keeps_what_was_saved(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch, channel="sms", mail_from="")
    page = client.get("/claims").data.decode()
    assert 'name="mail_from"' in page and 'value="smart"' in page, "a value you can edit, not a placeholder"
    client.post("/claims/signin", json={"channel": "email", "mail_from": "Example Words"}, headers=ORIGIN)
    assert 'value="Example Words"' in client.get("/claims").data.decode()


def test_the_email_only_parts_of_the_card_are_hidden_for_sms_even_against_the_label_styling(app_for, ms, fake, monkeypatch):
    from pathlib import Path
    client = sign_in_page(app_for, ms, fake, monkeypatch, channel="sms")
    page = client.get("/claims").data.decode()
    assert re.search(r"<label data-signin-from hidden>", page) and re.search(r"data-signin-from-hint hidden", page)
    css = (Path(claims.__file__).parent / "static" / "style.css").read_text()
    assert re.search(r"#claim-signin \[hidden\]\s*\{\s*display:\s*none", css), "label{display:grid} would otherwise show it"


def test_the_status_check_reads_the_code_from_the_inbox_and_sends_it_once(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    ms.messages = [code_email("2026-12-04T01:00:20Z")]
    first = client.get("/claims/signin/status").get_json()
    assert first["signin"]["state"] == "checking" and sent_codes(fake) == ["123456"]
    fake.config["signin"] = {"state": "code_needed", "since": "2026-12-04T01:00:00+00:00"}   # the connector wants one again
    client.get("/claims/signin/status")
    assert sent_codes(fake) == ["123456"], "the same email's code is not sent twice"


def test_the_status_says_when_it_has_found_the_email_and_sent_its_code_so_the_page_can_say_so(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    before = client.get("/claims/signin/status").get_json()
    assert before["signin"]["state"] == "code_needed" and before["from_mailbox"] is False
    ms.messages = [code_email("2026-12-04T01:00:20Z")]
    found = client.get("/claims/signin/status").get_json()
    assert found["signin"]["state"] == "checking" and found["from_mailbox"] is True
    assert "email" in found["signin"]["message"].lower() and "123456" not in found["signin"]["message"]


def test_a_blank_sender_means_smart_and_only_that_email_counts(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch, mail_from="")
    ms.messages = [code_email("2026-12-04T01:00:20Z", address="no-reply@provider.example"),
                   dict(code_email("2026-12-04T01:00:30Z", text="Code 999888"), id="S1", subject=SMART_SUBJECT,
                        **{"from": {"emailAddress": {"name": SMART_NAME, "address": SMART_ADDRESS}}})]
    client.get("/claims/signin/status")
    assert sent_codes(fake) == ["999888"], "only the Smart Salary email counts, not the other sender's"


def test_the_old_default_word_smartsalary_still_finds_the_providers_current_email(app_for, ms, fake, monkeypatch):
    """2026-12-16: the saved word was 'smartsalary', but the email now reads 'Microsoft on behalf of Smart' /
    'Smart account email verification code', so no code was ever found and the sign-in timed out."""
    client = sign_in_page(app_for, ms, fake, monkeypatch, mail_from="smartsalary")
    ms.messages = [dict(code_email("2026-12-04T01:00:30Z", text="Your code is 999888"), id="S1", subject=SMART_SUBJECT,
                        **{"from": {"emailAddress": {"name": SMART_NAME, "address": SMART_ADDRESS}}})]
    client.get("/claims/signin/status")
    assert sent_codes(fake) == ["999888"]
    assert 'value="smart"' in client.get("/claims").data.decode(), "the box shows the word that is really used"


def test_nothing_is_read_when_the_choice_is_sms(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch, channel="sms", mail_from="provider.example")
    ms.messages = [code_email("2026-12-04T01:00:20Z")]
    ms.calls.clear()
    assert client.get("/claims/signin/status").get_json()["signin"]["state"] == "code_needed"
    assert sent_codes(fake) == [] and [c for c in ms.calls if "/messages" in c[1]] == []


def test_a_poll_that_finds_no_code_says_why_once_without_the_email_or_code(app_for, ms, fake, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="garagebooks")
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    ms.messages = [code_email("2026-12-04T01:00:20Z", address="friend@example.com"),
                   code_email("2026-12-04T01:00:25Z", text="Codes 123456 and 654321")]
    for _ in range(3):
        client.get("/claims/signin/status")
    said = [m for m in caplog.messages if "sign-in code" in m]
    assert len(said) == 1, "the same finding is not logged on every poll"
    assert "2 emails" in said[0] and "1 from the expected sender" in said[0]
    assert "123456" not in said[0] and "friend@example.com" not in said[0]
    ms.messages = []
    client.get("/claims/signin/status")
    assert any("no emails" in m for m in caplog.messages if "sign-in code" in m)


# ---- as soon as it arrives -----------------------------------------------------------------------------------

def mail_calls(ms):
    return [c for c in ms.calls if "/messages" in c[1]]


def test_a_poll_before_the_email_finds_nothing_and_the_next_poll_after_it_sends_the_code(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    ms.messages = []
    assert client.get("/claims/signin/status").get_json()["signin"]["state"] == "code_needed"
    assert sent_codes(fake) == []
    ms.messages = [code_email("2026-12-04T01:00:41Z")]            # it arrives between two polls
    assert client.get("/claims/signin/status").get_json()["signin"]["state"] == "checking"
    assert sent_codes(fake) == ["123456"]


def test_each_poll_is_one_small_filtered_call_and_reads_the_preview_not_the_whole_email(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    ms.messages = [code_email("2026-12-04T01:00:41Z")]
    ms.calls.clear()
    client.get("/claims/signin/status")
    calls = mail_calls(ms)
    assert len(calls) == 1, "the preview carries the code: the email is not opened"
    url = calls[0][1]
    assert "receivedDateTime%20ge%202026-12-04T00%3A59%3A55" in url or "receivedDateTime ge 2026-12-04T00:59:55" in url
    assert "$top=10" in url and "attachments" not in url and "bodyPreview" in url


def test_a_code_past_the_preview_is_found_by_opening_the_email(app_for, ms, fake, monkeypatch):
    client = sign_in_page(app_for, ms, fake, monkeypatch)
    long_text = "Hello. " * 60 + "Your sign-in code is 123456"        # past the 255-character preview
    ms.messages = [code_email("2026-12-04T01:00:41Z", text=long_text)]
    client.get("/claims/signin/status")
    assert sent_codes(fake) == ["123456"]


@pytest.mark.parametrize("connected", [False, True], ids=["not connected", "connected"])
def test_the_card_links_to_the_mailbox_setup_in_a_new_tab_only_while_it_is_not_connected(app_for, ms, fake, monkeypatch, connected):
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", fake.url)
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)
    client = app_for(ms)
    save_credentials(client)
    if connected:
        connect_mailbox(client, ms)
    fake.config["signed_in"] = False
    page = client.get("/claims").data.decode()
    link = re.search(r'<a href="/storage#mail" target="_blank" rel="noopener">Connect your mailbox', page)
    assert bool(link) is not connected


@pytest.mark.parametrize("connected", [False, True], ids=["not connected", "connected"])
def test_the_status_says_whether_the_mailbox_is_connected_so_the_open_page_can_catch_up(app_for, ms, fake, monkeypatch, connected):
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", fake.url)
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)
    client = app_for(ms)
    save_credentials(client)
    if connected:
        connect_mailbox(client, ms)
    assert client.get("/claims/signin/status").get_json()["mail_connected"] is connected
