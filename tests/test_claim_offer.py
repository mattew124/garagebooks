"""Offering to claim a new expense: the link after Add expense and after an import, and the notice that follows once
the provider's history has been looked at (and the job that looks). Nothing is ever sent to the provider here: the
offer only leads to the Claim page, where the owner presses Submit. Values are invented; the connector is
tests/fake_connector.py on 127.0.0.1."""

from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest

from garagebooks import notices
from tests.test_app import ORIGIN, form
from tests.test_claims import (  # noqa: F401 - fixtures
    category_id, claim_rows, client, expense, fake, lease, make_client, said, tyres)
from tests.test_import import client as import_client, ms, post_rows  # noqa: F401 - fixtures
from tests.test_onedrive import FakeMicrosoft, an_hour_passes, app_for  # noqa: F401 - fixtures
from tests.test_notifications import NOW, Sender, URL


def offered(location):
    return parse_qs(urlparse(location).query).get("offer", [""])[0]


# ---- after Add expense ------------------------------------------------------------------------------

def test_saving_a_claimable_expense_offers_to_claim_it(client, admin):
    lease(admin)
    resp = client.post("/new", data=form(admin), headers=ORIGIN)
    eid = admin.execute("SELECT max(id) AS id FROM garagebooks.expense").fetchone()["id"]
    assert offered(resp.headers["Location"]) == str(eid)
    page = said(client.get(resp.headers["Location"]))
    assert "claim-offer" in page and f'href="/{eid}/claim"' in page and "Tyre Shop" in page
    assert claim_rows(admin) == []                       # offered, never sent


@pytest.mark.parametrize("why,over,leased", [
    ("no lease covers the date", {}, False),
    ("a category with no pool", {"category": "Initial purchase"}, True),
    ("a refund", {"amount": "-50"}, True)])
def test_an_expense_that_cannot_be_claimed_is_not_offered(client, admin, why, over, leased):
    if leased:
        lease(admin)
    data = form(admin, **{k: (str(category_id(admin, v)) if k == "category" else v) for k, v in over.items()})
    if "category" in data:
        data["category_id"] = data.pop("category")
    page = said(client.get(client.post("/new", data=data, headers=ORIGIN).headers["Location"]))
    assert "claim-offer" not in page, why


def test_an_offer_for_an_expense_already_claimed_shows_nothing(client, admin, tyres):
    admin.execute("INSERT INTO garagebooks.expense_claim (expense_id, provider, provider_id) VALUES (%s, 'X', 'P1')", (tyres,))
    assert "claim-offer" not in said(client.get(f"/?offer={tyres}"))


def test_an_offer_ignores_what_is_not_an_id(client, admin, tyres):
    page = said(client.get(f"/?offer=abc,{tyres},99999999,-1"))
    assert page.count('class="claim-offer"') == 1 and f'href="/{tyres}/claim"' in page


def test_with_no_connector_there_is_no_offer(pg, admin, monkeypatch, tmp_path):
    lease(admin)
    plain = make_client(pg, monkeypatch, tmp_path, None)
    resp = plain.post("/new", data=form(admin), headers=ORIGIN)
    assert offered(resp.headers["Location"]) == ""
    assert "claim-offer" not in said(plain.get("/?offer=1"))


# ---- after an import --------------------------------------------------------------------------------

@pytest.fixture()
def connector_set(monkeypatch):
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", "http://127.0.0.1:9")       # nothing is called: an offer is only a link
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", "x")


def test_an_import_offers_the_claimable_ones_together(connector_set, admin, import_client):
    lease(admin, start="2025-01-01", end="2029-01-01")
    resp = import_client.post("/onedrive/import/1", data=post_rows(admin), headers=ORIGIN)
    ids = offered(resp.headers["Location"])
    assert len(ids.split(",")) == 2


# ---- the notice ---------------------------------------------------------------------------------------

def run(admin, sender, **kw):
    admin.execute("UPDATE garagebooks.setting SET notify_url = %s", (URL,))
    from tests.test_notifications import NO_TESLAMATE
    return notices.run(admin, sender, NO_TESLAMATE, NOW, claiming=True, **kw)


def synced(admin, after_minutes=1):
    admin.execute("UPDATE garagebooks.provider_sync SET outcome = 'synced', started_at = now() + make_interval(mins => %s),"
                  " finished_at = now() + make_interval(mins => %s)", (after_minutes, after_minutes + 1))


def test_a_claimable_expense_is_told_once_after_a_sync_has_looked(admin, tyres):
    sender = Sender()
    admin.execute("UPDATE garagebooks.setting SET app_url = 'https://x.example/gb'")
    assert run(admin, sender) == "nothing new"             # never synced: the provider may already have it
    synced(admin)
    assert run(admin, sender) == "1 sent"
    sent = sender.sent[0]
    assert "Example Tyres Pty Ltd" in sent["title"] and "$1,200.00" in sent["title"]
    assert sent["link"] == ("Review claim", f"https://x.example/gb/{tyres}/claim")
    assert run(admin, sender) == "nothing new"             # each is told once


def test_an_expense_saved_after_the_last_sync_waits_for_the_next(admin, tyres):
    synced(admin, after_minutes=-10)
    assert run(admin, Sender()) == "nothing new"


@pytest.mark.parametrize("how", ["claimed", "matched", "refund", "old", "unleased"])
def test_what_is_claimed_or_cannot_be_claimed_is_not_told(admin, tyres, how):
    if how == "claimed":
        admin.execute("INSERT INTO garagebooks.expense_claim (expense_id, provider, provider_id) VALUES (%s, 'X', 'P1')", (tyres,))
    elif how == "matched":
        admin.execute("INSERT INTO garagebooks.provider_claim (provider, provider_id, occurred_on, car_id, amount, expense_id)"
                      " VALUES ('X', 'P9', '2026-11-07', 1, 1200, %s)", (tyres,))
    elif how == "refund":
        admin.execute("UPDATE garagebooks.expense SET amount = -5 WHERE id = %s", (tyres,))
    elif how == "old":
        admin.execute("UPDATE garagebooks.expense SET created_at = now() - interval '40 days'")
    else:
        admin.execute("DELETE FROM garagebooks.lease")
    synced(admin)
    assert run(admin, Sender()) == "nothing new"


def test_the_notice_can_be_turned_off_in_settings(admin, tyres):
    synced(admin)
    admin.execute("UPDATE garagebooks.setting SET notify_off = ARRAY['claimable']")
    try:
        assert run(admin, Sender()) == "nothing new"
    finally:
        admin.execute("UPDATE garagebooks.setting SET notify_off = '{}'")


def test_without_a_connector_nothing_is_told(admin, tyres):
    synced(admin)
    admin.execute("UPDATE garagebooks.setting SET notify_url = %s", (URL,))
    from tests.test_notifications import NO_TESLAMATE
    assert notices.run(admin, Sender(), NO_TESLAMATE, NOW) == "nothing new"


# ---- the job that looks ----------------------------------------------------------------------------------

def job(client, admin):
    return client.application.extensions["scheduler"].jobs["claims_watch"].run(admin)


def test_the_job_syncs_when_there_is_something_new_to_claim(client, admin, fake, tyres):
    assert "synced" in job(client, admin)
    assert any(c[1] == "/v1/transactions" for c in fake.calls)
    assert job(client, admin) == "nothing new to look for"        # that expense has now been looked for


def test_the_job_leaves_the_provider_alone_when_nothing_is_new(client, admin, fake):
    assert job(client, admin) == "nothing new to look for"
    assert not [c for c in fake.calls if c[1] == "/v1/transactions"]


def test_the_job_does_not_sync_while_signed_out(client, admin, fake, tyres):
    fake.config["signed_in"] = False
    assert "not signed in" in job(client, admin)
    assert not [c for c in fake.calls if c[1] == "/v1/transactions"]
