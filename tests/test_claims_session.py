"""Keeping the connector's saved provider session, encrypted, in the database (claims_session job), and putting it
back when the connector has lost it. The connector is tests/fake_connector.py; every value is invented."""

import json

import pytest

from garagebooks import jobs, secretbox
from tests.test_claims import fake, make_client  # noqa: F401 - fixture
from tests.test_onedrive import KEY

SESSION = json.dumps({"cookies": [{"name": "SSESSexample", "value": "cookie-value-1", "domain": "example.test"}],
                      "origins": []})
NEWER = SESSION.replace("cookie-value-1", "cookie-value-2")


@pytest.fixture()
def client(pg, admin, fake, monkeypatch, tmp_path):
    return make_client(pg, monkeypatch, tmp_path, fake.url, GARAGEBOOKS_ENCRYPTION_KEY=KEY)


def run(client, admin):
    app = client.application
    with app.app_context():
        return app.extensions["scheduler"].jobs["claims_session"].run(admin)


def stored(admin):
    row = admin.execute("SELECT session FROM garagebooks.claims_session").fetchone()
    return row["session"] if row else None


def keep(admin, text):
    admin.execute("INSERT INTO garagebooks.claims_session (session) VALUES (%s) ON CONFLICT (id) DO UPDATE"
                  " SET session = EXCLUDED.session", (secretbox.SecretBox(KEY).encrypt(text.encode()).decode(),))


def test_the_connectors_session_is_kept_encrypted(client, admin, fake):
    fake.config["session"] = SESSION
    assert "saved" in run(client, admin)
    value = stored(admin)
    assert value.startswith("gb2.") and "cookie-value-1" not in value and "SSESS" not in value
    assert secretbox.SecretBox(KEY).decrypt(value.encode()).decode() == SESSION


def test_an_unchanged_session_is_not_saved_again(client, admin, fake):
    fake.config["session"] = SESSION
    run(client, admin)
    first = admin.execute("SELECT saved_at FROM garagebooks.claims_session").fetchone()["saved_at"]
    assert "unchanged" in run(client, admin)
    assert admin.execute("SELECT saved_at FROM garagebooks.claims_session").fetchone()["saved_at"] == first


def test_a_renewed_session_replaces_the_kept_one(client, admin, fake):
    keep(admin, SESSION)
    fake.config["session"] = NEWER
    run(client, admin)
    assert secretbox.SecretBox(KEY).decrypt(stored(admin).encode()).decode() == NEWER


@pytest.mark.parametrize("health", [{"session_valid": False}], ids=["provider refuses it"])
def test_a_session_the_provider_refuses_is_not_kept(client, admin, fake, health):
    fake.config.update(health)
    assert "refuses" in run(client, admin)
    assert stored(admin) is None


def test_a_lost_session_is_put_back(client, admin, fake):
    keep(admin, SESSION)
    fake.config["signed_in"] = False
    assert "restored" in run(client, admin)
    put = [c for c in fake.calls if c[0] == "PUT"]
    assert len(put) == 1 and put[0][1] == "/v1/session" and put[0][3] == {"session": SESSION}
    assert fake.config["signed_in"] is True and fake.config["session"] == SESSION


def test_a_session_the_connector_holds_is_never_overwritten(client, admin, fake):
    keep(admin, SESSION)
    fake.config["session"] = NEWER
    run(client, admin)
    assert not [c for c in fake.calls if c[0] == "PUT"]
    assert fake.config["session"] == NEWER


def test_nothing_is_put_back_when_none_was_kept(client, admin, fake):
    fake.config["signed_in"] = False
    assert "none kept" in run(client, admin)
    assert not [c for c in fake.calls if c[0] == "PUT"]


def test_a_kept_session_that_cannot_be_read_is_reported_not_sent(client, admin, fake):
    admin.execute("INSERT INTO garagebooks.claims_session (session) VALUES ('gb2.not-a-real-value')")
    fake.config["signed_in"] = False
    with pytest.raises(jobs.JobError, match="cannot be read"):
        run(client, admin)
    assert not [c for c in fake.calls if c[0] == "PUT"]


def test_a_connector_that_cannot_be_reached_is_a_failed_job(pg, admin, monkeypatch, tmp_path):
    client = make_client(pg, monkeypatch, tmp_path, "http://127.0.0.1:9", GARAGEBOOKS_ENCRYPTION_KEY=KEY)
    with pytest.raises(jobs.JobError):
        run(client, admin)


def test_without_an_encryption_key_nothing_is_kept(pg, admin, fake, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.delenv("GARAGEBOOKS_ENCRYPTION_KEY", raising=False)
    client = make_client(pg, monkeypatch, tmp_path, fake.url)
    assert "encryption key" in run(client, admin)
    assert stored(admin) is None and not fake.calls


def test_without_a_connector_the_job_does_nothing(pg, admin, monkeypatch, tmp_path):
    client = make_client(pg, monkeypatch, tmp_path, None, GARAGEBOOKS_ENCRYPTION_KEY=KEY)
    assert "not set up" in run(client, admin)


def test_the_session_never_reaches_the_log_or_the_report(client, admin, fake, caplog):
    fake.config["session"] = SESSION
    with caplog.at_level("DEBUG"):
        said = run(client, admin)
    assert "cookie-value-1" not in said + caplog.text


def test_a_connector_without_the_session_calls_is_left_alone(client, admin, fake):
    fake.config["override"] = {"session": (404, {"ok": False, "error": "no such endpoint"})}
    assert "does not support" in run(client, admin)
    assert stored(admin) is None
