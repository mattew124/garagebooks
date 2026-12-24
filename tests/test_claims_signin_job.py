"""Signing the claims connector in by itself (claims_signin job), with the code read from the connected mailbox.
The connector is tests/fake_connector.py, the mailbox test_mailbox's fake; every value is invented."""

import pytest

from garagebooks import claims_session, jobs, secretbox
from tests.fake_connector import TOKEN
from tests.test_claims_code_mail import code_email, fake, sent_codes  # noqa: F401 - fixture
from tests.test_mailbox import connect_mailbox, ms, save_credentials  # noqa: F401 - fixture
from tests.test_onedrive import KEY, app_for  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(claims_session, "SIGNIN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(claims_session, "SIGNIN_WAIT_SECONDS", 1)


@pytest.fixture()
def setup(app_for, ms, fake, admin, monkeypatch):
    """-> make(channel=, mailbox=): an app with the connector signed out and the code email waiting."""
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", fake.url)
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)

    def make(channel="email", mailbox=True):
        client = app_for(ms)
        if mailbox:
            save_credentials(client)
            connect_mailbox(client, ms)
        admin.execute("UPDATE garagebooks.setting SET claims_code_channel = %s, claims_code_mail_from = %s"
                      " WHERE id = 1", (channel, "provider.example"))
        fake.config["signed_in"] = False
        ms.messages = [code_email("2026-12-04T01:00:20Z")]
        return client
    return make


def run(client, admin):
    app = client.application
    with app.app_context():
        return app.extensions["scheduler"].jobs["claims_signin"].run(admin)


def signins(fake):
    return [c[3] for c in fake.calls if c[1] == "/v1/signin"]


@pytest.mark.parametrize("state", [{"signed_in": False}, {"signed_in": True, "session_valid": False}],
                         ids=["no session saved", "provider refuses the saved one"])
def test_signs_in_with_the_emailed_code_and_keeps_the_session(setup, admin, fake, state):
    client = setup()
    fake.config.update(state)
    assert "signed in" in run(client, admin)
    assert signins(fake) == [{"channel": "email"}] and sent_codes(fake) == ["123456"]
    kept = admin.execute("SELECT session FROM garagebooks.claims_session").fetchone()["session"]
    assert secretbox.SecretBox(KEY).decrypt(kept.encode()).decode() == fake.config["session"]


@pytest.mark.parametrize("options, health, says", [
    ({}, {"signed_in": True}, "already signed in"),
    ({}, {"signed_in": True, "session_valid": True}, "already signed in"),
    ({"channel": "sms"}, {}, "SMS"),
    ({"mailbox": False}, {}, "no mailbox"),
    ({}, {"signin": {"state": "code_needed", "since": "2026-12-04T01:00:00+00:00"}}, "already under way"),
], ids=["signed in", "checked and valid", "code by SMS", "no mailbox", "someone is signing in"])
def test_leaves_the_provider_alone(setup, admin, fake, options, health, says):
    client = setup(**options)
    fake.config.update(health)
    assert says in run(client, admin)
    assert signins(fake) == [] and sent_codes(fake) == []


def test_a_kept_session_is_put_back_instead_of_signing_in(setup, admin, fake):
    client = setup()
    admin.execute("INSERT INTO garagebooks.claims_session (session) VALUES (%s)",
                  (secretbox.SecretBox(KEY).encrypt(b'{"cookies": [], "origins": []}').decode(),))
    assert "restored" in run(client, admin)
    assert signins(fake) == []


@pytest.mark.parametrize("mail_text, says", [("No number here", "No code"), ("Your code is 999999", "not accepted")],
                         ids=["no code email", "code refused"])
def test_a_sign_in_that_does_not_finish_fails_the_job(setup, admin, ms, fake, mail_text, says):
    client = setup()
    ms.messages = [code_email("2026-12-04T01:00:20Z", text=mail_text)]
    with pytest.raises(jobs.JobError, match=says):
        run(client, admin)
    assert len(signins(fake)) == 1, "one try a run, never a retry loop"
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.claims_session").fetchone()["n"] == 0


def test_a_connector_that_does_not_answer_fails_the_job(setup, admin, fake):
    client = setup()
    fake.stop()
    with pytest.raises(jobs.JobError):
        run(client, admin)


def test_it_runs_once_a_day_at_most(setup):
    client = setup()
    assert client.application.extensions["scheduler"].jobs["claims_signin"].every.days == 1


def test_does_nothing_while_claims_are_not_set_up(app_for, ms, admin):
    assert run(app_for(ms), admin) == "claims not set up"
