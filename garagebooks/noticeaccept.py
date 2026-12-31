"""Accept on a New invoice notice, answered through ntfy. The button posts `Accept` to the notices' own topic from the
phone, under the notice's reference: `invoice-<id>-<secret>`. GarageBooks holds a connection to that topic, so ntfy
hands it over at once; the invoice is imported as its notice said (routes.new_invoices.import_found, the same save as
the import page), and the answer is sent under the same reference, so it takes the notice's place on the phone.
No browser and no sign-in: the secret is in that invoice's notice and nowhere else.

One process listens, whichever holds the database lock. ntfy repeats the last hours' messages on each connection, so a
tap made while nobody listened isn't lost; the time of the last one answered is kept with the invoice, so each is
answered once and a later tap tries again."""

import hmac
import re
import threading
from datetime import datetime, timezone

from . import db, jobs, notices, notify
from .routes.new_invoices import import_found

REF = re.compile(r"invoice-(\d{1,18})-([A-Za-z0-9_-]{20,64})")
LOCK = 7261094417               # the advisory lock of the process that listens: any number nothing else uses
AGAIN_SECONDS = 30              # before looking again: at the settings, for the lock, or for an ntfy that was lost
# Why an invoice wasn't imported (import_found), for the answer.
WHY = {
    "missing": "something couldn't be read from it.",
    "wrong_car": "its category doesn't suit this car, so it may be another car's invoice.",
    "duplicate": "it looks like an expense already saved.",
    "not_invoice": "it doesn't look like an invoice.",
    "invalid": "what was read isn't a whole expense.",
    "wheels": "tick which wheels were done.",
    "gone": "it has already been imported or skipped, or is no longer in the folder.",
    "storage": "its storage couldn't be read.",
    "failed": "something went wrong: the app's log says what.",
}
TRY_AGAIN = ("storage", "failed")       # the same tap may work later


def _tapped(conn, event):
    """-> (the found invoice, when) if this event of the topic is an Accept of it not yet answered, else None."""
    ref, sent = event.get("sequence_id"), event.get("time")
    said = REF.fullmatch(ref) if isinstance(ref, str) else None
    if not (said and event.get("event") == "message" and event.get("message") == notify.ACCEPT and isinstance(sent, int)):
        return None
    found = db.found_invoice(conn, int(said[1]))
    if not (found and found["token"] and hmac.compare_digest(found["token"], said[2])):
        return None
    when = datetime.fromtimestamp(sent, timezone.utc)
    return (found, when) if found["answered_at"] is None or when > found["answered_at"] else None


class Listener:
    """Listens to the topic while Accept is on (Settings, Notifications). `sender(conn)` gives notify.send with the
    saved token; `token(conn)` the token itself."""

    def __init__(self, ctx, sender, token):
        self.ctx, self.sender, self.token = ctx, sender, token
        self.trouble = None         # the last failure logged, so a long one is logged once

    def _settings(self, conn):
        """What to listen to, or None while there could be no Accept."""
        url, fmt = db.get_notify(conn)
        if not (url and fmt == "ntfy" and db.get_notify_accept(conn)) or "new_invoice" in db.get_notify_off(conn):
            return None
        return url, db.get_notify_token(conn)

    def listen(self, stop):
        """One connection, until it ends, the settings change or `stop` is set. -> seconds to wait before the next."""
        with self.ctx.connect() as conn:
            conn.autocommit = True
            wanted = self._settings(conn)
            if wanted is None or not conn.execute("SELECT pg_try_advisory_lock(%s) AS got", (LOCK,)).fetchone()["got"]:
                return AGAIN_SECONDS        # the lock goes with the connection, so it is never left behind
            try:
                for event in notify.events(wanted[0], self.token(conn)):
                    self.trouble = None
                    tapped = _tapped(conn, event)
                    if tapped:
                        self._answer(conn, *tapped)
                    if stop.is_set() or self._settings(conn) != wanted:     # asked at each keepalive too
                        return 0
            except jobs.JobError as exc:
                if str(exc) != self.trouble:
                    self.ctx.log.warning("Accept on a notice isn't heard for now: %s", exc)
                self.trouble = str(exc)
        return AGAIN_SECONDS

    def _accept(self, found):
        """Import it. -> (the new expense's id, None) or (None, why not)."""
        try:
            with self.ctx.app.test_request_context():       # reading a file builds the import page's links, which need one
                done = import_found(self.ctx, found)
        except Exception:       # noqa: BLE001 - whatever went wrong, the owner is told and the next tap is heard
            self.ctx.log.exception("new invoice %d not imported from its notice", found["id"])
            return None, "failed"
        return (None, done.why) if done.why else (done.saver.expense_ids[0], None)

    def _answer(self, conn, found, when):
        """Import it and say how that went. The import stands whether or not the answer arrives."""
        expense_id, why = self._accept(found)
        conn.execute("UPDATE garagebooks.found_invoice SET answered_at = %s WHERE id = %s", (when, found["id"]))
        car = notices.car_name(conn, found["car_id"])
        title = f"{'Not imported' if why else 'Imported'}: {notices.summary(found)} ({car})"
        message = f"Not imported: {WHY[why]} Open it to check." if why else "Saved as the notice said."
        page = ("Open", f"/new-invoices/{found['id']}" if why else f"/{expense_id}")
        ref = notices.invoice_ref(found)
        links = [notify.Reply("Accept", ref)] if why in TRY_AGAIN else []
        links += [link for link in [notices.link_to(db.get_settings(conn)["app_url"], page)] if link]
        priority, tag = notify.LEVELS["warn" if why else "info"]
        url, fmt = db.get_notify(conn)
        try:
            self.sender(conn)(url, fmt, title, message, tags=(tag,), priority=priority, more=tuple(links), ref=ref)
        except jobs.JobError as exc:
            self.ctx.log.warning("new invoice %d: its answer was not sent: %s", found["id"], exc)

    def run_forever(self, stop):
        while not stop.is_set():
            wait = AGAIN_SECONDS
            try:
                wait = self.listen(stop)
            except Exception:       # noqa: BLE001 - whatever went wrong, the next connection may go better
                self.ctx.log.exception("listening for Accept failed; trying again later")
            stop.wait(wait)

    def start_thread(self, stop):
        """Listen in the background of this process until `stop` is set."""
        threading.Thread(target=self.run_forever, args=(stop,), name="accept-listener", daemon=True).start()
