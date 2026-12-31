"""Accept on a New invoice notice, taken by ntfy: the button posts to the notices' own topic, GarageBooks hears it there
at once (noticeaccept.Listener), imports the invoice, and the notice becomes the answer. No browser, no sign-in.

ntfy is a stand-in (`Ntfy`); Microsoft is test_mailbox's. Every value is invented."""

import contextlib
import io
import json
import threading
import urllib.error

import pytest

from garagebooks import jobs, notify
from tests.test_invoice_watch import (APP, NOTIFY, a_duplicate, app_for, blank_pdf,  # noqa: F401 (fixtures)
                                      client, found, mailbox, ms, run_job, tell, watched, wheels_expenses, wheels_found)

STREAM = f"{NOTIFY}/json?since=12h"


def lines(*events):
    return b"".join(json.dumps(e).encode() + b"\n" for e in events)


def ref_of(row):
    return f"invoice-{row['id']}-{row['token']}"


class Ntfy:
    """Stands in for the ntfy server: the events its topic sends whoever listens, and what was published to it."""

    def __init__(self):
        self.events, self.asked, self.sent, self.down = [], [], [], False

    def open(self, url, _headers):
        self.asked.append(url)
        return io.BytesIO(lines({"event": "open", "time": 1}, *self.events))

    def post(self, _url, headers, body):
        if self.down:
            raise OSError("down")
        self.sent.append({"title": headers["Title"], "message": body.decode(), "actions": headers.get("Actions", ""),
                          "ref": headers.get("X-Sequence-ID")})
        return 200

    def tap(self, row, when=1000, **changes):
        self.events.append({"event": "message", "time": when, "sequence_id": ref_of(row), "message": "Accept", **changes})


@pytest.fixture
def taps(watched, admin, monkeypatch):  # noqa: F811
    """The app with Accept through ntfy on, its ntfy stood in for."""
    admin.execute("UPDATE garagebooks.setting SET notify_accept = true")
    ntfy = Ntfy()
    monkeypatch.setattr(notify, "_open", ntfy.open)
    monkeypatch.setattr(notify, "_post", ntfy.post)
    monkeypatch.setattr(notify, "RETRY_SECONDS", 0)
    try:
        yield ntfy
    finally:
        admin.execute("UPDATE garagebooks.setting SET notify_accept = false")


def listen(client):  # noqa: F811
    """One connection to the topic, until ntfy closes it. -> how long to wait before the next."""
    return client.application.extensions["accept_listener"].listen(threading.Event())


def test_accept_is_a_button_that_answers_through_ntfy(taps, watched, ms, admin):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    (sent,) = [s for s in tell(admin).sent if "New invoice" in s["title"]]
    assert sent["link"] == notify.Reply("Accept", ref_of(row)) and sent["ref"] == ref_of(row)
    assert [label for label, _ in sent["more"]] == ["Open"]


def test_a_tap_imports_the_invoice_and_the_notice_says_so(taps, watched, ms, admin):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    taps.tap(row)
    listen(watched)
    (e,) = wheels_expenses(admin)
    assert (e["amount"], e["category"], e["car_id"]) == (200, "Service", 1)
    assert taps.sent == [{"title": "Imported: Example Wheels Pty Ltd $200.00 (Test car)",
                          "message": "Saved as the notice said.", "actions": f"view, Open, {APP}/{e['id']}", "ref": ref_of(row)}]
    assert taps.asked == [STREAM]


def test_a_tap_is_answered_once_though_ntfy_repeats_it_on_each_connection(taps, watched, ms, admin):  # noqa: F811
    taps.tap(wheels_found(watched, ms, admin))
    listen(watched)
    listen(watched)
    assert len(wheels_expenses(admin)) == 1 and len(taps.sent) == 1


@pytest.mark.parametrize("changes", [
    {"sequence_id": "invoice-{id}-wrong-token-of-a-good-length"}, {"sequence_id": "invoice-999999-{token}"},
    {"sequence_id": "invoice-{id}"}, {"sequence_id": "{token}"}, {"sequence_id": None}, {"sequence_id": 7},
    {"sequence_id": "invoice-9999999999999999999999-{token}"}, {"message": "New invoice"}, {"message": None},
    {"event": "message_delete"}, {"time": "soon"},
], ids=["wrong-secret", "another-invoice", "no-secret", "no-number", "none", "not-text", "huge-number", "our-own-notice",
        "no-message", "a-deletion", "no-time"])
def test_anything_but_the_notices_own_accept_is_ignored(taps, watched, ms, admin, changes):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    taps.tap(row, **{k: v.format(id=row["id"], token=row["token"]) if isinstance(v, str) else v for k, v in changes.items()})
    listen(watched)
    assert wheels_expenses(admin) == [] and taps.sent == []


@pytest.mark.parametrize(("arrange", "says", "left"), [
    (blank_pdf, "something couldn't be read", 0),
    (a_duplicate, "already saved", 1),
], ids=["something-unread", "already-entered"])
def test_a_tap_that_cant_be_sure_saves_nothing_and_says_why(taps, watched, ms, admin, monkeypatch, arrange, says, left):  # noqa: F811
    arrange(ms, admin, monkeypatch)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    taps.tap(row)
    listen(watched)
    assert len(wheels_expenses(admin)) == left
    (sent,) = taps.sent
    assert sent["title"].startswith("Not imported: ") and says in sent["message"]
    assert sent["actions"] == f"view, Open, {APP}/new-invoices/{row['id']}"


def test_a_failure_nobody_foresaw_is_told_once_with_accept_to_try_again(taps, watched, ms, admin, monkeypatch):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    with monkeypatch.context() as broken:
        broken.setattr("garagebooks.noticeaccept.import_found", lambda *_a: 1 / 0)
        taps.tap(row, when=1000)
        listen(watched)
        listen(watched)
    (sent,) = taps.sent
    assert sent["title"].startswith("Not imported") and sent["actions"].startswith("http, Accept, ")
    taps.tap(row, when=1060)
    listen(watched)
    assert len(wheels_expenses(admin)) == 1


def test_the_import_stands_when_the_answer_cant_be_sent(taps, watched, ms, admin):  # noqa: F811
    taps.tap(wheels_found(watched, ms, admin))
    taps.down = True
    listen(watched)
    listen(watched)
    assert len(wheels_expenses(admin)) == 1


def test_only_one_process_listens(taps, watched, db_lock):  # noqa: F811
    with db_lock():
        assert listen(watched) > 0 and taps.asked == []
    listen(watched)
    assert taps.asked == [STREAM]


@pytest.fixture
def db_lock(pg):
    @contextlib.contextmanager
    def held():
        from garagebooks.noticeaccept import LOCK
        with pg.admin() as other:
            assert other.execute("SELECT pg_try_advisory_lock(%s) AS got", (LOCK,)).fetchone()["got"]
            yield
    return held


@pytest.mark.parametrize("change", ["notify_accept = false", "notify_url = NULL", "notify_format = 'json'",
                                    "notify_off = '{new_invoice}'"],
                         ids=["not-turned-on", "no-address", "json", "new-invoices-off"])
def test_nothing_is_listened_to_unless_there_could_be_an_accept(taps, watched, admin, change):  # noqa: F811
    admin.execute(f"UPDATE garagebooks.setting SET {change}")
    try:
        assert listen(watched) > 0 and taps.asked == []
    finally:
        admin.execute("UPDATE garagebooks.setting SET notify_format = NULL")


def test_turning_it_off_ends_the_connection(taps, watched, admin, monkeypatch):  # noqa: F811
    read = []

    class Endless:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            read.append("closed")

        def readline(self, _cap):
            read.append("line")
            assert len(read) < 5, "still listening"
            admin.execute("UPDATE garagebooks.setting SET notify_accept = false")
            return lines({"event": "keepalive", "time": 1})

    monkeypatch.setattr(notify, "_open", lambda *_a: Endless())
    listen(watched)
    assert read == ["line", "closed"]


def test_losing_ntfy_is_logged_once_and_tried_again(taps, watched, monkeypatch, caplog):  # noqa: F811
    def refused(_url, _headers):
        raise OSError("https://ntfy.example.invalid/topic")

    monkeypatch.setattr(notify, "_open", refused)
    assert listen(watched) > 0 and listen(watched) > 0
    said = [r.getMessage() for r in caplog.records if "Accept" in r.getMessage()]
    assert len(said) == 1 and "/topic" not in said[0]


def test_without_it_accept_opens_the_browser(taps, watched, ms, admin):  # noqa: F811
    wheels_found(watched, ms, admin)
    admin.execute("UPDATE garagebooks.setting SET notify_accept = false")
    (sent,) = [s for s in tell(admin).sent if "New invoice" in s["title"]]
    assert "/accept?token=" in sent["link"][1] and sent["ref"] is None


def test_the_listener_runs_until_stopped_and_outlives_a_failure(watched, monkeypatch):  # noqa: F811
    listener, stop, tries = watched.application.extensions["accept_listener"], threading.Event(), []

    def look(_stop):
        tries.append(1)
        if len(tries) == 2:
            stop.set()
            return 0
        raise ValueError("unforeseen")

    monkeypatch.setattr(listener, "listen", look)
    monkeypatch.setattr("garagebooks.noticeaccept.AGAIN_SECONDS", 0)
    listener.run_forever(stop)
    assert len(tries) == 2


# ---- what goes to ntfy, and what is read from it ----------------------------------------------------------------

def publish(url, fmt="ntfy", token="tk_1", **kw):
    calls = []
    notify.send(url, fmt, "T", "M", token=token, fetch=lambda *a: calls.append(a) or 200, **kw)
    return calls[0]


@pytest.mark.parametrize(("token", "login"), [("tk_1", "headers.Authorization=Bearer tk_1, "), (None, "")],
                         ids=["token", "open-server"])
def test_the_button_posts_to_the_notices_own_topic(token, login):
    headers = publish("https://ntfy.example/topic", token=token, link=notify.Reply("Accept", "invoice-7-abc_-"),
                      more=[("Open", "https://x.example/7")], ref="invoice-7-abc_-")[1]
    assert headers["Actions"] == (
        f"http, Accept, https://ntfy.example/topic, method=POST, {login}headers.X-Sequence-ID=invoice-7-abc_-, "
        "headers.Title=Accepted: importing it now, headers.Priority=min, body=Accept; view, Open, https://x.example/7")
    assert headers["Click"] == "https://x.example/7", "Accept is never where a tap on the notice goes"
    assert headers["X-Sequence-ID"] == "invoice-7-abc_-", "so the answer takes the notice's place"


def test_a_password_is_never_in_a_button():
    headers = publish("https://me:secret@ntfy.example/topic", token=None, link=notify.Reply("Accept", "invoice-7-a"))[1]
    assert "secret" not in headers["Actions"] and "Basic" not in headers["Actions"]


def test_json_services_get_no_accept_they_couldnt_use():
    body = publish("https://apprise.example/notify/x", fmt="json", link=notify.Reply("Accept", "invoice-7-a"),
                   more=[("Open", "https://x.example/7")])[2]
    assert json.loads(body)["message"] == "M\nhttps://x.example/7"


def test_the_topics_events_are_read_and_anything_else_is_passed_over(monkeypatch):
    monkeypatch.setattr(notify, "_open", lambda *_a: io.BytesIO(b'{"event": "open"}\nnot json\n[1]\n{"event": "message"}\n'))
    assert [e.get("event") for e in notify.events("https://ntfy.example/topic", "tk_1")] == ["open", None, None, "message"]


@pytest.mark.parametrize(("error", "says"), [
    (urllib.error.HTTPError("https://ntfy.example/topic", 403, "", {}, None), "HTTP 403.*may read this topic"),
    (urllib.error.HTTPError("https://ntfy.example/topic", 500, "", {}, None), "HTTP 500"),
    (OSError("https://ntfy.example/topic"), "could not be reached"),
], ids=["refused", "failing", "unreachable"])
def test_a_topic_that_cant_be_read_says_why_without_its_name(monkeypatch, error, says):
    def fail(*_a):
        raise error

    monkeypatch.setattr(notify, "_open", fail)
    with pytest.raises(jobs.JobError, match=says) as caught:
        list(notify.events("https://ntfy.example/topic", None))
    assert "/topic" not in str(caught.value)
