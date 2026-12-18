"""ntfy set up the way people run it: a server, a topic and an access token, typed in the open and masked
once saved; levels as priority and tags; a short retry. Every address and token here is invented."""

import io
import re
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from garagebooks import jobs, notify
from tests.test_notifications import ORIGIN, Sender, connect, saved, start

SERVER, TOPIC, TOKEN = "https://ntfy.example.invalid", "zq7-topic", "tk_exampleexampleexample"
KEY = Fernet.generate_key().decode()
FORM = {"notify_format": "ntfy", "notify_server": SERVER, "notify_topic": TOPIC, "notify_token": TOKEN}


@pytest.fixture()
def page(empty_db, monkeypatch):
    sender = Sender()
    app = start(empty_db, monkeypatch, sender, GARAGEBOOKS_ENCRYPTION_KEY=KEY)
    yield app.test_client(), empty_db, sender
    with connect(empty_db) as conn:
        conn.execute("UPDATE garagebooks.setting SET notify_url = NULL, notify_format = NULL, notify_token = NULL")


def post(client, **changes):
    return client.post("/settings/notifications", data={**FORM, **changes}, headers=ORIGIN)


def token_of(url):
    with connect(url) as conn:
        return conn.execute("SELECT notify_token FROM garagebooks.setting").fetchone()["notify_token"]


def test_nothing_is_masked_while_it_is_typed(page):
    html = page[0].get("/settings/notifications").data.decode().split("<h1>Notifications</h1>", 1)[1]
    for name in ("notify_server", "notify_topic", "notify_token", "notify_url"):
        assert f'name="{name}"' in html
    assert 'type="password"' not in html


def test_server_and_topic_make_the_address_and_the_token_is_kept_encrypted_and_not_shown(page):
    client, url, sender = page
    assert post(client, notify_server=SERVER + "/").status_code == 303
    assert saved(url)["notify_url"] == f"{SERVER}/{TOPIC}"
    assert token_of(url) and TOKEN not in token_of(url)
    html = client.get("/settings/notifications").data.decode()
    assert TOPIC not in html and TOKEN not in html and "ntfy.example.invalid" in html
    client.post("/settings/notifications/test", headers=ORIGIN)
    assert sender.sent[0]["token"] == TOKEN


def test_blank_boxes_keep_what_is_saved(page):
    client, url, _ = page
    post(client)
    kept = token_of(url)
    post(client, notify_server="", notify_token="", notify_topic="other")
    assert saved(url)["notify_url"] == f"{SERVER}/other" and token_of(url) == kept


def test_the_saved_token_is_not_carried_to_another_server(page):
    client, url, _ = page
    post(client)
    post(client, notify_server="https://elsewhere.example.invalid", notify_token="")
    assert token_of(url) is None


def test_the_remove_box_clears_the_token_too(page):
    client, url, _ = page
    post(client)
    post(client, notify_clear="1")
    assert saved(url)["notify_url"] is None and token_of(url) is None


@pytest.mark.parametrize("changes", [{"notify_topic": "a/b"}, {"notify_topic": "has space"}, {"notify_topic": "x" * 65},
                                     {"notify_topic": ""}, {"notify_server": ""}, {"notify_server": "ntfy.example.invalid"},
                                     {"notify_server": SERVER + "?a=1"}, {"notify_token": "two words"}],
                         ids=["slash", "space", "long", "no-topic", "no-server", "no-scheme", "query", "bad-token"])
def test_a_bad_entry_is_refused_and_nothing_saved(page, changes):
    client, url, _ = page
    assert post(client, **changes).status_code == 400
    assert saved(url)["notify_url"] is None and token_of(url) is None


def test_a_token_needs_the_encryption_key(empty_db, monkeypatch):
    monkeypatch.delenv("GARAGEBOOKS_ENCRYPTION_KEY", raising=False)
    client = start(empty_db, monkeypatch, Sender()).test_client()
    resp = post(client)
    assert resp.status_code == 400 and "GARAGEBOOKS_ENCRYPTION_KEY" in resp.data.decode()
    assert saved(empty_db)["notify_url"] is None


def test_create_the_topic_saves_and_publishes_the_first_message(page):
    client, url, sender = page
    resp = post(client, notify_create="1")
    assert resp.status_code == 200 and "Topic created" in resp.data.decode()
    assert saved(url)["notify_url"] == f"{SERVER}/{TOPIC}"
    (notice,) = sender.sent
    assert notice["url"] == f"{SERVER}/{TOPIC}" and notice["token"] == TOKEN


def test_a_refused_create_says_why_without_the_topic(page):
    client, _, sender = page
    sender.fail = jobs.JobError("The notification service answered HTTP 403.")
    resp = post(client, notify_create="1")
    assert "HTTP 403" in resp.data.decode() and TOPIC not in resp.data.decode()


class Answers:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, headers, body):
        self.calls.append(headers)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_the_token_is_sent_as_bearer_with_the_priority():
    fetch = Answers(200)
    notify.send(f"{SERVER}/{TOPIC}", "ntfy", "t", "m", token=TOKEN, priority="high", fetch=fetch)
    assert fetch.calls[0]["Authorization"] == f"Bearer {TOKEN}" and fetch.calls[0]["Priority"] == "high"


@pytest.mark.parametrize("answers, calls, arrives", [((OSError(), 502, 200), 3, True), ((500, 500, 500), 3, False),
                                                     ((403,), 1, False)], ids=["recovers", "gives-up", "refused"])
def test_a_passing_fault_is_tried_three_times_and_a_refusal_once(monkeypatch, answers, calls, arrives):
    monkeypatch.setattr(notify, "RETRY_SECONDS", 0)
    fetch = Answers(*answers)
    if arrives:
        notify.send(f"{SERVER}/{TOPIC}", "ntfy", "t", "m", attempts=3, fetch=fetch)
    else:
        with pytest.raises(jobs.JobError):
            notify.send(f"{SERVER}/{TOPIC}", "ntfy", "t", "m", attempts=3, fetch=fetch)
    assert len(fetch.calls) == calls


def accept_on(url):
    with connect(url) as conn:
        return conn.execute("SELECT notify_accept FROM garagebooks.setting").fetchone()["notify_accept"]


@pytest.fixture
def topic(monkeypatch):
    """The topic as ntfy answers a read of it: `status` is what it says, `asked` who asked."""
    asked = SimpleNamespace(status=200, seen=[])

    def opened(url, headers):
        asked.seen.append((url, headers.get("Authorization")))
        if asked.status != 200:
            raise urllib.error.HTTPError(url, asked.status, "", {}, None)
        return io.BytesIO(b"")

    monkeypatch.setattr(notify, "_open", opened)
    return asked


def test_accept_is_turned_on_once_the_topic_can_be_read(page, topic):
    client, url, _ = page
    assert post(client, notify_accept="1").status_code == 303 and accept_on(url)
    assert topic.seen == [(f"{SERVER}/{TOPIC}/json?poll=1&since=12h", f"Bearer {TOKEN}")]
    html = client.get("/settings/notifications").data.decode()
    assert re.search(r'name="notify_accept"[^>]*checked', html)
    topic.status = 500          # nothing about it changed, so ntfy being down doesn't stop another setting being saved
    assert post(client, notify_accept="1", notify_server="", notify_topic="", notify_token="").status_code == 303
    assert post(client).status_code == 303 and not accept_on(url)


def test_accept_is_refused_with_how_to_allow_it_when_the_token_cant_read_the_topic(page, topic):
    client, url, _ = page
    topic.status = 403
    html = post(client, notify_accept="1")
    assert html.status_code == 400 and "link above" in html.data.decode() and "HTTP 403" in html.data.decode()
    assert not accept_on(url)


def test_accept_needs_a_token_not_a_login_in_the_address(page, topic):
    """The button carries what it logs in with, and a password is never put in a notice."""
    client, url, _ = page
    resp = post(client, notify_accept="1", notify_server="https://me:secret@ntfy.example.invalid", notify_token="")
    assert resp.status_code == 400 and "access token" in resp.data.decode()
    assert not accept_on(url) and topic.seen == []


def test_the_page_links_to_how_to_set_accept_up(page):
    """The link goes to a heading the docs have."""
    html = page[0].get("/settings/notifications").data.decode()
    assert "notifications/#accept-without-opening-the-browser" in html
    assert "\n### Accept without opening the browser\n" in Path("docs/notifications.md").read_text()
