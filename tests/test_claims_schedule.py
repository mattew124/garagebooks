"""The claims provider's schedule (claims_schedule job and the check when a new expense is started): the fortnightly
payment and deduction sync, the claim status check, signing in only when there is something to ask, and the balance.
The connector is tests/fake_connector.py, the mailbox test_mailbox's fake; every value is invented."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from garagebooks import claims_schedule, db, jobs, secretbox
from tests.fake_connector import TOKEN
from tests.test_claims_code_mail import ORIGIN, code_email, fake, sent_codes  # noqa: F401 - fixture
from tests.test_mailbox import connect_mailbox, ms, save_credentials  # noqa: F401 - fixture
from tests.test_onedrive import KEY, app_for  # noqa: F401 - fixture


def today():
    return datetime.now(ZoneInfo("Australia/Brisbane")).date()


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(claims_schedule, "SIGNIN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(claims_schedule, "SIGNIN_WAIT_SECONDS", 1)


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
        return app.extensions["scheduler"].jobs["claims_schedule"].run(admin)


def called(fake, path):
    return [c[3] for c in fake.calls if c[1] == path]


def schedule(admin, **fields):
    db.save_claims_schedule(admin, **fields)


def a_claim(admin, status="Submitted", paid=None, provider_id="P0001"):
    car = admin.execute("SELECT id FROM garagebooks.car ORDER BY id LIMIT 1").fetchone()["id"]
    category = admin.execute("SELECT id FROM garagebooks.category ORDER BY id LIMIT 1").fetchone()["id"]
    expense = admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount)"
                            " VALUES (%s, %s, now(), 100) RETURNING id", (car, category)).fetchone()["id"]
    admin.execute("INSERT INTO garagebooks.expense_claim (expense_id, provider, provider_id, status, paid_date)"
                  " VALUES (%s, 'Example', %s, %s, %s)", (expense, provider_id, status, paid))


def test_the_first_run_signs_in_syncs_and_sets_the_next_date_a_fortnight_on(setup, admin, fake):
    client = setup()
    assert "synced" in run(client, admin)
    assert called(fake, "/v1/signin") == [{"channel": "email"}] and sent_codes(fake) == ["123456"]
    assert len(called(fake, "/v1/transactions")) == 1
    kept = db.get_claims_schedule(admin)
    assert kept["sync_next"] == today() + timedelta(days=14)
    assert kept["balance"] == 500 and kept["balance_at"] is not None
    session = admin.execute("SELECT session FROM garagebooks.claims_session").fetchone()["session"]
    assert secretbox.SecretBox(KEY).decrypt(session.encode()).decode() == fake.config["session"]


@pytest.mark.parametrize("fields", [{"sync_next": "later"}, {"sync_on": False}], ids=["not due yet", "turned off"])
def test_nothing_due_leaves_the_provider_alone(setup, admin, fake, fields):
    client = setup()
    if fields.get("sync_next"):
        fields = {"sync_next": today() + timedelta(days=3)}
    schedule(admin, **fields)
    fake.calls.clear()
    assert run(client, admin) == "nothing due"
    assert fake.calls == []


def test_the_next_date_keeps_its_day_of_the_fortnight(setup, admin, fake):
    client = setup()
    schedule(admin, sync_next=today() - timedelta(days=15))
    run(client, admin)
    assert db.get_claims_schedule(admin)["sync_next"] == today() + timedelta(days=13)


@pytest.mark.parametrize("claim, asked", [
    ({"status": "Submitted"}, True), ({"status": "Approved"}, True), ({"status": "Rejected"}, False),
    ({"status": "Cancelled"}, False), ({"status": "Renewal requested"}, False),
    ({"status": "Paid", "paid": "2026-12-01"}, False),
], ids=["submitted", "approved", "rejected", "cancelled", "a renewal", "paid"])
def test_statuses_are_asked_only_while_a_claim_is_not_finalised(setup, admin, fake, claim, asked):
    client = setup()
    schedule(admin, sync_on=False)
    a_claim(admin, **claim)
    fake.calls.clear()
    run(client, admin)
    assert bool(called(fake, "/v1/status")) is asked
    assert bool(called(fake, "/v1/signin")) is asked, "a finalised claim never costs a sign-in"


@pytest.mark.parametrize("fields, ago, asked", [
    ({}, timedelta(hours=2), False), ({}, timedelta(days=1), True),
    ({"status_days": 3}, timedelta(days=2), False), ({"status_on": False}, timedelta(days=9), False),
], ids=["asked today", "a day on", "every 3 days", "turned off"])
def test_the_status_check_waits_its_turn(setup, admin, fake, fields, ago, asked):
    client = setup()
    schedule(admin, sync_on=False, status_tried_at=datetime.now(ZoneInfo("UTC")) - ago, **fields)
    a_claim(admin)
    run(client, admin)
    assert bool(called(fake, "/v1/status")) is asked


@pytest.mark.parametrize("mail_text, says", [("No number here", "No code"), ("Your code is 999999", "not accepted")],
                         ids=["no code email", "code refused"])
def test_a_failed_sign_in_is_not_tried_again_the_same_day(setup, admin, ms, fake, mail_text, says):
    client = setup()
    ms.messages = [code_email("2026-12-04T01:00:20Z", text=mail_text)]
    with pytest.raises(jobs.JobError, match=says):
        run(client, admin)
    assert run(client, admin) == "nothing due"
    assert len(called(fake, "/v1/signin")) == 1, "each try sends an email"


@pytest.mark.parametrize("options, health, says", [
    ({"channel": "sms"}, {}, "SMS"),
    ({"mailbox": False}, {}, "no mailbox"),
    ({}, {"signin": {"state": "code_needed", "since": "2026-12-04T01:00:00+00:00"}}, "already under way"),
], ids=["code by SMS", "no mailbox", "someone is signing in"])
def test_when_it_cannot_sign_in_it_says_why(setup, admin, fake, options, health, says):
    client = setup(**options)
    fake.config.update(health)
    assert says in run(client, admin)
    assert called(fake, "/v1/signin") == [] and called(fake, "/v1/transactions") == []


def test_an_older_connector_without_a_balance_still_syncs(setup, admin, fake):
    client = setup()
    fake.config.update(signed_in=True, override={"balance": (404, {"ok": False, "error": "no such call"})})
    assert "synced" in run(client, admin)
    assert called(fake, "/v1/signin") == [] and db.get_claims_schedule(admin)["balance"] is None


@pytest.mark.parametrize("override", [{}, {"balance": (404, {"ok": False, "error": "no such call"})}],
                         ids=["asked by the balance", "an older connector, asked by the history"])
def test_a_lapsed_session_the_health_check_still_calls_valid_is_signed_in_again(setup, admin, fake, override):
    client = setup()
    fake.config.update(signed_in=True, session_valid=True, lapsed=True, override=override)
    assert "synced" in run(client, admin)
    assert len(called(fake, "/v1/signin")) == 1


def ensure(client):
    return client.post("/claims/session", headers=ORIGIN).get_json()


def test_starting_a_new_expense_signs_in(setup, fake):
    client = setup()
    page = client.get("/new").data.decode()
    assert 'data-claim-session="/claims/session"' in page
    assert ensure(client)["state"] == "signed_in"
    assert len(called(fake, "/v1/signin")) == 1
    assert ensure(client)["state"] == "recent", "confirmed a moment ago: not asked again"
    assert len(called(fake, "/v1/signin")) == 1


def test_a_new_expense_does_not_sign_in_when_turned_off(setup, admin, fake):
    client = setup()
    schedule(admin, signin_on_new=False)
    fake.calls.clear()
    assert ensure(client)["state"] == "off"
    assert fake.calls == []


def test_the_claims_page_shows_the_balance_and_its_settings_the_schedule(setup, admin, fake):
    client = setup()
    fake.config["signed_in"] = True
    run(client, admin)
    page = client.get("/claims").data.decode()
    assert "Available to reimburse" in page and "$500.00" in page
    settings = client.get("/settings/claims").data.decode()
    assert 'id="schedule"' in settings and 'name="sync_days"' in settings and 'value="14"' in settings
    jobs_page = client.get("/settings/jobs").data.decode()
    assert 'href="/settings/claims#schedule"' in jobs_page


@pytest.mark.parametrize("override, expected", [({}, 500),
    ({"balance": (502, {"ok": False, "error": "the provider is down"})}, None)], ids=["read", "not answered"])
def test_syncing_by_hand_reads_the_balance_too(setup, admin, fake, override, expected):
    client = setup()
    fake.config.update(signed_in=True, override=override)
    client.post("/claims/sync", headers=ORIGIN)
    assert db.get_claims_schedule(admin)["balance"] == expected
    assert db.sync_state(admin)["outcome"] == "synced"          # the balance is extra: without it the sync still counts


def test_the_schedule_is_saved_from_the_claims_settings(setup, admin):
    client = setup()
    reply = client.post("/settings/claims/schedule", headers=ORIGIN, data={
        "sync_days": "7", "sync_next": "2027-01-06", "status_on": "1", "status_days": "2"})
    assert reply.status_code == 303
    kept = db.get_claims_schedule(admin)
    assert (kept["sync_on"], kept["sync_days"], str(kept["sync_next"])) == (False, 7, "2027-01-06")
    assert (kept["status_on"], kept["status_days"], kept["signin_on_new"]) == (True, 2, False)


@pytest.mark.parametrize("bad", [{"sync_days": "0"}, {"sync_days": "x"}, {"status_days": "31"}, {"sync_next": "soon"}],
                         ids=["no days", "not a number", "too long", "not a date"])
def test_a_schedule_that_makes_no_sense_is_refused(setup, admin, bad):
    client = setup()
    data = {"sync_on": "1", "sync_days": "14", "status_days": "1", **bad}
    assert client.post("/settings/claims/schedule", headers=ORIGIN, data=data).status_code == 400
    assert db.get_claims_schedule(admin)["sync_days"] == 14


def test_does_nothing_while_claims_are_not_set_up(app_for, ms, admin):
    assert run(app_for(ms), admin) == "claims not set up"
