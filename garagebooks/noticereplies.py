"""Accept on a New invoice notice, answered through ntfy. The button posts `accept <id> <secret>` to a replies topic
(Settings, Notifications) from the phone; the `notice_replies` job reads that topic each minute, imports the invoice
as its notice said (routes.new_invoices.import_found, the same save as the import page) and sends back how it went.
No browser and no sign-in: the secret is in that invoice's notice and nowhere else.

ntfy hands back the same messages for hours, so the time of the last one answered is kept with the invoice: each tap
is answered once, and a later tap tries again."""

import hmac
import re
from datetime import datetime, timezone

from . import db, jobs, notices, notify
from .routes.new_invoices import import_found

COMMAND = re.compile(r"accept (\d{1,18}) ([A-Za-z0-9_-]{20,100})")
# Why an invoice wasn't imported (import_found), for the notice that answers the tap.
WHY = {
    "missing": "something couldn't be read from it.",
    "wrong_car": "its category doesn't suit this car, so it may be another car's invoice.",
    "duplicate": "it looks like an expense already saved.",
    "not_invoice": "it doesn't look like an invoice.",
    "invalid": "what was read isn't a whole expense.",
    "gone": "it has already been imported or skipped, or is no longer in the folder.",
    "storage": "its storage couldn't be read. Accept it again later, or open it to see why.",
    "failed": "something went wrong: the app's log says what.",
}


def _taps(conn, messages):
    """The accepts among `messages` ((time, text) pairs) that carry their invoice's secret and haven't been answered.
    -> [(found invoice, when)], one for each invoice."""
    latest = {}
    for sent, text in messages:
        said = COMMAND.fullmatch(text.strip())
        if not said:
            continue
        found = db.found_invoice(conn, int(said[1]))
        if not (found and found["token"] and hmac.compare_digest(found["token"], said[2])):
            continue
        when = datetime.fromtimestamp(sent, timezone.utc)
        if (found["answered_at"] is None or when > found["answered_at"]) and when >= latest.get(found["id"], (None, when))[1]:
            latest[found["id"]] = (found, when)
    return list(latest.values())


def _accept(ctx, found):
    """Import it. -> (the new expense's id, None) or (None, why not)."""
    try:
        with ctx.app.test_request_context():        # reading a file builds the import page's links, which need a request
            done = import_found(ctx, found)
    except Exception:       # noqa: BLE001 - whatever went wrong, the owner is told and the other taps are answered
        ctx.log.exception("new invoice %d not imported from its notice", found["id"])
        return None, "failed"
    return (None, done.why) if done.why else (done.saver.expense_ids[0], None)


def _answer(ctx, conn, send, found, expense_id, why):
    """Send back how the tap went. The import stands whether or not this arrives."""
    title = f"{'Not imported' if why else 'Imported'}: {notices.summary(found)} ({notices.car_name(conn, found['car_id'])})"
    message = f"Not imported: {WHY[why]} Open it to check." if why else "Saved as the notice said."
    page = ("Open", f"/new-invoices/{found['id']}" if why else f"/{expense_id}")
    priority, tag = notify.LEVELS["warn" if why else "info"]
    url, fmt = db.get_notify(conn)
    try:
        send(url, fmt, title, message, tags=(tag,), priority=priority,
             link=notices.link_to(db.get_settings(conn)["app_url"], page))
    except jobs.JobError as exc:
        ctx.log.warning("new invoice %d: its answer was not sent: %s", found["id"], exc)


def run(ctx, conn, send, token):
    """One look at the replies topic. `send` is as for notices.run, `token()` the saved ntfy access token."""
    url, _ = db.get_notify(conn)
    topic = db.get_notify_reply_topic(conn)
    if not (url and topic):
        return "off"
    if not db.acceptable_invoices(conn, notices.FOUND_FOR):
        return "nothing to answer"
    imported = refused = 0
    for found, when in _taps(conn, notify.read_replies(url, topic, token())):
        expense_id, why = _accept(ctx, found)
        conn.execute("UPDATE garagebooks.found_invoice SET answered_at = %s WHERE id = %s", (when, found["id"]))
        _answer(ctx, conn, send, found, expense_id, why)
        imported, refused = imported + (why is None), refused + (why is not None)
    said = [f"{n} {what}" for n, what in ((imported, "imported"), (refused, "not imported")) if n]
    return ", ".join(said) or "nothing new"
