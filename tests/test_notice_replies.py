"""Accept on a New invoice notice, taken by ntfy: the button posts a command to a replies topic, and the
notice_replies job reads it there, imports the invoice and says how it went. No browser, no sign-in.

ntfy is a stand-in (`Replies`); Microsoft is test_mailbox's. Every value is invented."""

import json
import logging

import pytest

from garagebooks import jobs, notices, notify
from tests.test_invoice_watch import (APP, NOTIFY, a_duplicate, app_for, blank_pdf,  # noqa: F401 (fixtures)
                                      client, found, mailbox, ms, run_job, tell, watched, wheels_expenses, wheels_found)

TOPIC = "example-replies"
ANSWERS = f"{NOTIFY.rpartition('/')[0]}/{TOPIC}"


class Ntfy:
    """Stands in for the ntfy server: what its replies topic holds, as (time, text), and what was published to it."""

    def __init__(self):
        self.held, self.asked, self.sent, self.down = [], [], [], False

    def get(self, url, _headers):
        self.asked.append(url)
        return 200, "\n".join(json.dumps({"event": "message", "time": t, "message": m}) for t, m in self.held).encode()

    def post(self, _url, headers, body):
        if self.down:
            raise OSError("down")
        self.sent.append({"title": headers["Title"], "message": body.decode(), "actions": headers.get("Actions", "")})
        return 200


@pytest.fixture
def taps(watched, admin, monkeypatch):  # noqa: F811
    """The app with a replies topic set, its ntfy stood in for."""
    admin.execute("UPDATE garagebooks.setting SET notify_reply_topic = %s", (TOPIC,))
    ntfy = Ntfy()
    monkeypatch.setattr(notify, "_get", ntfy.get)
    monkeypatch.setattr(notify, "_post", ntfy.post)
    monkeypatch.setattr(notify, "RETRY_SECONDS", 0)
    try:
        yield ntfy
    finally:
        admin.execute("UPDATE garagebooks.setting SET notify_reply_topic = NULL")


def tap(taps, row, when=1000, token=None):
    taps.held.append((when, f"accept {row['id']} {token or row['token']}"))


def test_accept_is_a_button_that_answers_through_ntfy(taps, watched, ms, admin):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    (sent,) = [s for s in tell(admin).sent if "New invoice" in s["title"]]
    assert sent["link"] == ("Accept", ANSWERS, f"accept {row['id']} {row['token']}")
    assert [label for label, _ in sent["more"]] == ["Open"]


def test_a_tap_imports_the_invoice_and_says_so(taps, watched, ms, admin):  # noqa: F811
    tap(taps, wheels_found(watched, ms, admin))
    assert run_job(watched, admin, "notice_replies") == "1 imported"
    (e,) = wheels_expenses(admin)
    assert (e["amount"], e["category"], e["car_id"]) == (200, "Tyres", 1)
    (sent,) = taps.sent
    assert sent["title"] == "Imported: Example Wheels Pty Ltd $200.00 (Test car)"
    assert sent["actions"] == f"view, Open, {APP}/{e['id']}"


def test_a_tap_is_answered_once_though_ntfy_still_holds_it(taps, watched, ms, admin):  # noqa: F811
    tap(taps, wheels_found(watched, ms, admin))
    run_job(watched, admin, "notice_replies")
    run_job(watched, admin, "notice_replies")
    assert len(wheels_expenses(admin)) == 1 and len(taps.sent) == 1


@pytest.mark.parametrize("text", ["accept {id} wrong-token-of-a-good-length", "accept 999999 {token}", "accept {id}",
                                  "{token}", "accept {id} {token} now", "", "accept 99999999999999999999999 {token}"],
                         ids=["wrong-secret", "another-invoice", "no-secret", "no-command", "more-words", "empty", "huge-id"])
def test_anything_but_the_notices_own_command_is_ignored(taps, watched, ms, admin, text):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    taps.held.append((1000, text.format(id=row["id"], token=row["token"])))
    run_job(watched, admin, "notice_replies")
    assert wheels_expenses(admin) == [] and taps.sent == []


@pytest.mark.parametrize(("arrange", "says", "left"), [
    (blank_pdf, "something couldn't be read", 0),
    (a_duplicate, "already saved", 1),
], ids=["something-unread", "already-entered"])
def test_a_tap_that_cant_be_sure_saves_nothing_and_says_why(taps, watched, ms, admin, monkeypatch, arrange, says, left):  # noqa: F811
    arrange(ms, admin, monkeypatch)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    tap(taps, row)
    assert run_job(watched, admin, "notice_replies") == "1 not imported"
    assert len(wheels_expenses(admin)) == left
    (sent,) = taps.sent
    assert sent["title"].startswith("Not imported: ") and says in sent["message"]
    assert sent["actions"] == f"view, Open, {APP}/new-invoices/{row['id']}"


def test_a_failure_nobody_foresaw_is_told_once_and_a_second_tap_tries_again(taps, watched, ms, admin, monkeypatch):  # noqa: F811
    row = wheels_found(watched, ms, admin)
    with monkeypatch.context() as broken:
        broken.setattr("garagebooks.noticereplies.import_found", lambda *_a: 1 / 0)
        tap(taps, row, when=1000)
        run_job(watched, admin, "notice_replies")
        run_job(watched, admin, "notice_replies")
    assert [s["title"].split(":")[0] for s in taps.sent] == ["Not imported"]
    tap(taps, row, when=1060)
    assert run_job(watched, admin, "notice_replies") == "1 imported" and len(wheels_expenses(admin)) == 1


def test_the_import_stands_when_the_answer_cant_be_sent(taps, watched, ms, admin):  # noqa: F811
    tap(taps, wheels_found(watched, ms, admin))
    taps.down = True
    assert run_job(watched, admin, "notice_replies") == "1 imported"
    run_job(watched, admin, "notice_replies")
    assert len(wheels_expenses(admin)) == 1


def test_ntfy_is_only_asked_while_there_is_an_accept_to_answer(taps, watched, ms, admin):  # noqa: F811
    run_job(watched, admin, "notice_replies")
    assert taps.asked == []
    wheels_found(watched, ms, admin)
    run_job(watched, admin, "notice_replies")
    assert taps.asked == [f"{ANSWERS}/json?poll=1&since=12h"]


def test_without_a_replies_topic_accept_opens_the_browser_and_nothing_is_asked(taps, watched, ms, admin):  # noqa: F811
    admin.execute("UPDATE garagebooks.setting SET notify_reply_topic = NULL")
    wheels_found(watched, ms, admin)
    assert run_job(watched, admin, "notice_replies") == "off" and taps.asked == []
    (n,) = notices.invoice_notices(admin)
    assert "/accept?token=" in n.buttons[0][1]


def test_a_job_that_runs_every_minute_stays_out_of_the_log(watched, caplog):  # noqa: F811
    scheduler = watched.application.extensions["scheduler"]
    assert scheduler.jobs["notice_replies"].quiet
    quiet = jobs.Scheduler(scheduler.connect, logging.getLogger("garagebooks"))
    quiet.add("quiet_example", jobs.SHORTEST, lambda _conn: "nothing", quiet=True)
    with caplog.at_level(logging.INFO, "garagebooks"):
        assert quiet.run_due() == ["quiet_example"]
    assert "quiet_example" not in caplog.text


# ---- what goes to ntfy, and what is read from it ----------------------------------------------------------------

def test_the_button_is_an_ntfy_http_action_without_any_login():
    calls = []
    notify.send("https://me:secret@ntfy.example/topic", "ntfy", "T", "M", token=None,
                fetch=lambda *a: calls.append(a) or 200, link=("Accept", notify.reply_address(
                    "https://me:secret@ntfy.example/topic", TOPIC), "accept 7 abc_-"), more=[("Open", "https://x.example/7")])
    headers = calls[0][1]
    assert headers["Actions"] == ("http, Accept, https://ntfy.example/example-replies, method=POST, body='accept 7 abc_-', "
                                  "clear=true; view, Open, https://x.example/7")
    assert headers["Click"] == "https://x.example/7", "a command is never where a tap goes"


def ntfy_lines(*events):
    return "\n".join(json.dumps(e) for e in events).encode() + b"\nnot json\n[1]\n"


def test_replies_are_read_from_the_topic_with_the_saved_token():
    calls = []

    def fetch(url, headers):
        calls.append((url, headers))
        return 200, ntfy_lines({"event": "open", "time": 1}, {"event": "message", "time": 5, "message": "accept 1 x"},
                               {"event": "message", "time": "x", "message": "bad time"}, {"event": "message", "time": 6})

    assert notify.read_replies("https://ntfy.example/topic", TOPIC, "tk_1", fetch) == [(5, "accept 1 x")]
    assert calls == [("https://ntfy.example/example-replies/json?poll=1&since=12h", {"Authorization": "Bearer tk_1"})]


@pytest.mark.parametrize(("answer", "says"), [(403, "may read the replies topic"), (500, "HTTP 500"), (None, "could not be reached")])
def test_replies_that_cant_be_read_say_why_without_the_topic(answer, says):
    def fetch(_url, _headers):
        if answer is None:
            raise OSError("https://ntfy.example/example-replies")
        return answer, b""

    with pytest.raises(jobs.JobError, match=says) as caught:
        notify.read_replies("https://ntfy.example/topic", TOPIC, None, fetch)
    assert TOPIC not in str(caught.value)
