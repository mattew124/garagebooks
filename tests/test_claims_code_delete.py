"""Deleting the provider's sign-in code email once it has signed the connector in (moved to Deleted Items). It needs
Mail.ReadWrite, asked for only while it is wanted. Stand-ins and invented values throughout."""

import json

import pytest

from garagebooks import claims_schedule
from tests.fake_connector import TOKEN
from tests.test_claims_code_mail import ORIGIN, code_email, fake  # noqa: F401 - fixture
from tests.test_mailbox import connect_mailbox, ms, save_credentials  # noqa: F401 - fixture
from tests.test_onedrive import app_for  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(claims_schedule, "SIGNIN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(claims_schedule, "SIGNIN_WAIT_SECONDS", 1)


@pytest.fixture()
def setup(app_for, ms, fake, admin, monkeypatch):
    """-> make(channel=, delete=): an app whose mailbox was connected with those choices, signed out, code waiting."""
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", fake.url)
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)

    def make(channel="email", delete=True):
        client = app_for(ms)
        choose(admin, channel, delete)
        save_credentials(client)
        asked = connect_mailbox(client, ms)
        fake.config["signed_in"] = False
        ms.messages = [code_email("2026-12-04T01:00:20Z")]
        return client, asked["scope"].split()
    return make


def choose(admin, channel="email", delete=True):
    admin.execute("UPDATE garagebooks.setting SET claims_code_channel = %s, claims_code_mail_from = 'provider.example',"
                  " claims_code_delete = %s WHERE id = 1", (channel, delete))


def sign_in_by_the_page(client):
    assert client.post("/claims/signin", json={}, headers=ORIGIN).get_json()["ok"]
    client.get("/claims/signin/status")                       # reads the email and sends its code
    return client.get("/claims/signin/status").get_json()     # the provider accepted it


def moved(ms):
    return [(c[1].split("/me/messages/")[1], json.loads(c[2])["destinationId"])
            for c in ms.calls if c[0] == "POST" and "/me/messages/" in c[1]]


@pytest.mark.parametrize("channel, delete, permission", [
    ("email", True, "Mail.ReadWrite"), ("email", False, "Mail.Read"), ("sms", True, "Mail.Read"),
], ids=["wanted", "turned off", "code by SMS"])
def test_the_mailbox_asks_to_write_only_while_a_code_email_is_to_be_deleted(setup, channel, delete, permission):
    _, scopes = setup(channel, delete)
    assert [s for s in scopes if s.startswith("Mail.")] == [permission]


def test_the_code_email_goes_to_deleted_items_once_the_provider_accepts_it(setup, ms):
    client, _ = setup()
    assert sign_in_by_the_page(client)["signin"]["state"] == "signed_in"
    assert moved(ms) == [("CODE1/move", "deleteditems")]
    client.get("/claims/signin/status")
    assert len(moved(ms)) == 1, "once"


def test_a_scheduled_sign_in_deletes_it_too(setup, ms, admin):
    client, _ = setup()
    with client.application.app_context():
        client.application.extensions["scheduler"].jobs["claims_schedule"].run(admin)
    assert moved(ms) == [("CODE1/move", "deleteditems")]


@pytest.mark.parametrize("choices, mail_text", [
    ({"delete": False}, "Your code is 123456"), ({}, "Your code is 999999"),
], ids=["turned off", "code refused"])
def test_the_email_is_left_alone(setup, ms, choices, mail_text):
    client, _ = setup(**choices)
    ms.messages = [code_email("2026-12-04T01:00:20Z", text=mail_text)]
    sign_in_by_the_page(client)
    assert moved(ms) == []


def test_a_mailbox_connected_to_read_only_is_left_alone_and_the_settings_say_to_reconnect(setup, ms, admin):
    client, _ = setup(channel="sms")
    choose(admin, "email")
    assert sign_in_by_the_page(client)["signin"]["state"] == "signed_in"
    assert moved(ms) == []
    page = client.get("/settings/claims").data.decode()
    assert "Reconnect the mailbox" in page


def test_an_email_that_cannot_be_deleted_does_not_fail_the_sign_in(setup, ms):
    client, _ = setup()
    ms.move_status = 403
    assert sign_in_by_the_page(client)["signin"]["state"] == "signed_in"
    assert len(moved(ms)) == 1


@pytest.mark.parametrize("ticked", [True, False], ids=["ticked", "cleared"])
def test_the_choice_is_saved_with_the_sign_in_code_settings(setup, admin, ticked):
    client, _ = setup()
    data = {"channel": "email", "mail_from": "smart", **({"delete_email": "1"} if ticked else {})}
    assert client.post("/settings/claims/code", data=data, headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT claims_code_delete FROM garagebooks.setting").fetchone()["claims_code_delete"] is ticked
