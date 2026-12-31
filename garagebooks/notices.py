"""What the owner is told, and when (roadmap item 8). The `notifications` job calls `run()` every 15
minutes; it does nothing, and says "off", until an address is set on the Settings page.

Each thing is told once: what has been sent is a row in garagebooks.notification, keyed by the event.
The key holds what the event was about, so a reminder whose date or odometer is edited is a new event
and is told again. A reminder that is resolved (or deleted) forgets what was told about it, so reopening
it tells again. A notice is recorded only after it was sent, so a failure is tried again next pass.

Told so far:
  * a reminder coming due ("due soon"), and again when it becomes overdue. The odometer is only what
    `sources` knows (TeslaMate's, or a reading by hand): a reminder whose odometer isn't known is told on
    its date alone, never on a zero. A registration the provider renews is not pushed.
  * the Microsoft account's client secret (OneDrive and the mailbox) 30 days and 7 days before its expiry date, and once it has passed
  * the OneDrive sign-in no longer working
  * TeslaMate newer than this release was tested with (opt-in on Settings), once for each new migration
  * emails waiting to be imported from a car's mailbox folder (what the `mail` job last found), once for
    each newest email, and the mailbox sign-in no longer working. Only while "New invoice found" is off: that
    tells each one itself.
  * a new invoice found in a car's mailbox or OneDrive folder (invoicewatch), once: what was read from it, an
    Accept that imports it as it is, and an Open (also the tap) that shows the import page for it alone to check
  * a new expense that can be claimed from the provider (claims connector), once the provider's history has been looked at
    since it was saved, so one the provider already holds is never offered. Only for an expense saved in the last
    CLAIMABLE_DAYS days. It is told, never claimed: Submit is the owner's, on the Claim page.
Still to come, with the roadmap item that makes it: a lease budget heading for a shortfall (L3).
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from . import claims, db, jobs, notify, reminders

MAX_PER_PASS = 10               # the rest next time, so a first run on a long list isn't a flood
KEEP = "1 year"                 # how long a sent notice is remembered
SIGNIN_CHECK_EVERY = timedelta(days=1)
SECRET_LEAD_DAYS = (30, 7)      # before the client secret's expiry date
TITLE_LENGTH = 300              # the column's limit

SOON, OVERDUE = "soon", "overdue"
CLAIMABLE_DAYS = 30             # a new expense is told as claimable for this long after it was saved
FOUND_FOR = "14 days"           # a new invoice not told by then (notices off, say) is left to the import page

# Where a notice is dealt with: (the link's label, the path under the app's address).
REMINDERS = ("Open reminders", "/reminders")
STORAGE = ("Open invoice storage", "/storage")
HOME = ("Open GarageBooks", "/")

# Every kind of notice the app sends, for the Settings page: key -> (name, when it is sent).
KINDS = {
    "reminders": ("Reminders", "A reminder, registration or lease end is due soon, and again when overdue."),
    "map_downloaded": ("Map downloaded", "A map download on the Reminders page finishes."),
    "new_invoice": ("New invoice found", "The scheduled scan finds a new invoice in a car's mailbox or OneDrive folder: "
                    "what was read from it, Accept to import it as it is, and Open to check it first."),
    "declarations": ("Odometer declarations", "A declaration is sent, can't be made or sent, may or may not have been "
                     "delivered, or its sending sign-in stops working."),
    "claimable": ("Expense ready to claim", "A new expense can be claimed from the salary packaging provider and its "
                  "history shows no claim for it yet. Only with a claims connector. Nothing is sent: Review claim opens "
                  "the page where you submit it."),
    "mail_waiting": ("Emails waiting to import", "A car's mailbox folder has invoices not yet imported. Only while "
                     "New invoice found is off, which tells each one itself."),
    "microsoft": ("Microsoft sign-in and secret", "A OneDrive or mailbox sign-in is lost, or the client secret nears its expiry."),
    "teslamate": ("TeslaMate is newer than tested", "TeslaMate is upgraded past what GarageBooks was tested with."),
}


@dataclass(frozen=True)
class Notice:
    key: str
    title: str
    message: str
    level: str = "warn"          # info, warn or error (notify.LEVELS)
    page: tuple = HOME
    buttons: tuple = ()          # (label, path) buttons, when they are not just `page` (which tapping the notice opens); or a notify.Reply
    ref: str | None = None       # what ntfy knows it by, when a later notice is to take its place


def link_to(app_url, page):
    """-> (label, address) for notify.send, or None while the app's address isn't set (Settings)."""
    return (page[0], app_url.rstrip("/") + page[1]) if app_url else None


def _day(d):
    return f"{d.day} {d:%b %Y}"


def _plural(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def _date_words(days_left):
    if days_left == 0:
        return "today"
    return f"in {_plural(days_left, 'day')}" if days_left > 0 else f"{_plural(-days_left, 'day')} overdue"


def _km_words(km_left):
    if km_left == 0:
        return "due now"
    return f"{abs(km_left):,.0f} km over" if km_left < 0 else f"{max(km_left, 1):,.0f} km to go"


def reminder_notices(conn, teslamate, now):
    """-> (the notices wanted now, the ids of the open stored reminders)."""
    wanted, open_ids = [], set()
    for item in reminders.due_items(conn, teslamate, now.date(), now):
        if item["reminder_id"] is not None:
            open_ids.add(item["reminder_id"])
        status = item["status"]
        if status.code not in (reminders.DUE_SOON, reminders.OVERDUE):
            continue      # upcoming, odometer unknown, or one the provider takes care of
        due_date, due_km = item["due_date"], item["due_km"]
        when = SOON if status.code == reminders.DUE_SOON else OVERDUE
        if item["reminder_id"] is not None:     # what it is due on is in the key: edit either and it is a new event
            key = f"reminder:{item['reminder_id']}:{due_date or '-'}:{'-' if due_km is None else f'{float(due_km):g}'}:{when}"
        else:                                   # from the car's lease: registration or lease end
            key = f"{item['kind']}:{item['car_id']}:{due_date}:{when}"
        parts = []
        if due_date is not None:
            parts.append(f"due {_day(due_date)} ({_date_words(status.days_left)})")
        if due_km is not None and status.km_left is not None:      # an odometer not known says nothing
            parts.append(f"due at {float(due_km):,.0f} km ({_km_words(status.km_left)})")
        message = f"{item['car_name']}: " + "; ".join(parts) + "."
        label = "overdue" if when == OVERDUE else "due soon"
        wanted.append(Notice(key, f"{item['title']}: {label} ({item['car_name']})", message,
                             "error" if when == OVERDUE else "warn", REMINDERS))
    return wanted, open_ids


def secret_notices(account, today):
    """The client secret's expiry date, if one was entered: 30 and 7 days before, and when it has passed."""
    expires = account and account["secret_expires"]
    if not expires:
        return []
    left = (expires - today).days
    where = "Enter a new one on the Invoice storage page before OneDrive and the mailbox stop working."
    if left < 0:
        return [Notice(f"onedrive_secret:{expires}:expired", "Microsoft client secret has expired",
                       f"It expired on {_day(expires)}. Enter a new one on the Invoice storage page, then connect OneDrive and the mailbox again.",
                       "error", STORAGE)]
    # The nearest lead reached: one notice, not one for each lead already passed.
    reached = [lead for lead in SECRET_LEAD_DAYS if left <= lead]
    if not reached:
        return []
    lead = min(reached)
    return [Notice(f"onedrive_secret:{expires}:{lead}d", f"Microsoft client secret expires in {_plural(left, 'day')}",
                   f"It expires on {_day(expires)}. {where}", page=STORAGE)]


def signin_notices(account, tz_now):
    lost = account and account["signin_lost_at"]
    if not lost:
        return []
    return [Notice(f"onedrive_signin:{lost.astimezone(tz_now.tzinfo).date()}", "OneDrive sign-in lost",
                   "OneDrive no longer accepts the saved sign-in, so invoices can't be uploaded. "
                   "Connect again on the Invoice storage page.", "error", STORAGE)]


def mail_signin_notices(account, tz_now):
    lost = account and account["mail_signin_lost_at"]
    if not lost:
        return []
    return [Notice(f"mail_signin:{lost.astimezone(tz_now.tzinfo).date()}", "Mailbox sign-in lost",
                   "Outlook no longer accepts the saved mailbox sign-in, so emailed invoices aren't being looked for. "
                   "Connect the mailbox again on the Invoice storage page.", "error", STORAGE)]


def mail_notices(conn):
    """Emails in a car's mailbox folder not yet imported, as the mail job last counted them. Keyed by the
    newest one, so a new email is told again and the same ones are not."""
    found = conn.execute(
        "SELECT f.car_id, f.waiting, f.newest_at, c.name FROM garagebooks.car_mail_folder f "
        "JOIN garagebooks.car c ON c.id = f.car_id WHERE f.waiting > 0 AND f.newest_at IS NOT NULL "
        "ORDER BY f.car_id").fetchall()
    return [Notice(f"mail:{r['car_id']}:{r['newest_at']:%Y%m%dT%H%M%S}",
                   f"{_plural(r['waiting'], 'email')} waiting to import ({r['name'] or 'Car ' + str(r['car_id'])})",
                   "Check and import them from the car's mailbox folder on the Invoice storage page.", "info",
                   ("Import emails", f"/mail/import/{r['car_id']}"))
            for r in found]


SOURCE_NAMES = {"mail": "the mailbox", "onedrive": "OneDrive"}


def _money(amount):
    return f"-${-amount:,.2f}" if amount < 0 else f"${amount:,.2f}"


def summary(found):
    """A found invoice in a title: its vendor and amount, or the file's name when neither was read."""
    amount = None if found["amount"] is None else _money(found["amount"])
    return " ".join(x for x in (found["vendor"], amount) if x) or found["name"]


def car_name(conn, car_id):
    name = next((c["name"] for c in db.cars(conn) if c["id"] == car_id), None)
    return name or f"Car {car_id}"


def invoice_ref(found):
    """What ntfy knows a found invoice's notice by: its Accept comes back under it, and the answer takes its place."""
    return f"invoice-{found['id']}-{found['token']}"


def _accept_button(found, heard):
    """Accept: posted to the notices' topic when the app listens to it (`heard`, see noticeaccept), else a page of the app
    that imports it, in the browser."""
    if heard:
        return notify.Reply("Accept", invoice_ref(found))
    return "Accept", f"/new-invoices/{found['id']}/accept?token={found['token']}"


def invoice_notices(conn, heard=False):
    """Each new invoice the scans found (invoicewatch) and that is still waiting: not imported, not skipped."""
    rows = conn.execute(
        "SELECT f.*, c.name AS car_name, c.kind AS car_kind, g.applies_to FROM garagebooks.found_invoice f "
        "JOIN garagebooks.car c ON c.id = f.car_id LEFT JOIN garagebooks.category g ON g.name = f.category "
        f"WHERE NOT f.quiet AND f.found_at > now() - interval '{FOUND_FOR}' ORDER BY f.id").fetchall()
    done = db.known_invoices(conn, [r["ref"] for r in rows]) | db.declaration_refs(conn)
    skipped = {car_id: db.skipped_import_urls(conn, car_id) for car_id in {r["car_id"] for r in rows}}
    found = []
    for r in rows:
        if r["ref"] in done or r["ref"] in skipped[r["car_id"]]:
            continue
        car = r["car_name"] or f"Car {r['car_id']}"
        read = [x for x in (r["occurred_on"] and _day(r["occurred_on"]), r["category"], r["vendor"],
                            None if r["amount"] is None else _money(r["amount"])) if x]
        missing = [k for k, v in (("date", r["occurred_on"]), ("category", r["category"]), ("amount", r["amount"]))
                   if v is None]
        lines = [" · ".join(read)] if read else []
        lines.append(f"From {SOURCE_NAMES[r['kind']]}: {r['name']}.")
        wrong_car = r["applies_to"] is not None and not db.applies(r["applies_to"], r["car_kind"])
        if wrong_car:
            lines.append(f"{r['category']} doesn't suit {car} ({db.CAR_KINDS[r['car_kind']].lower()}), so this may be "
                         "another car's invoice. Nothing is imported; Open shows it to check.")
        else:
            lines.append(f"Couldn't read the {', '.join(missing)}: open it to fill them in." if missing
                         else "Accept imports it as it is; Open shows it with the invoice to check first.")
        heading = "Invoice in the wrong car's folder?" if wrong_car else "New invoice"
        page = ("Open", f"/new-invoices/{r['id']}")
        sure = not missing and not wrong_car and r["token"]
        buttons = ((_accept_button(r, heard),) if sure else ()) + (page,)
        found.append(Notice(f"invoice:{r['id']}", f"{heading}: {summary(r)} ({car})", "\n".join(lines),
                            "info", page, buttons, invoice_ref(r) if sure and heard else None))
    return found


def claimable_notices(conn, tz):
    """Each recent expense that can be claimed and that the provider's history, looked at since it was saved, doesn't
    hold (db.history_looked_at: before that, it may simply not have been fetched yet)."""
    looked = db.history_looked_at(conn)
    if looked is None:
        return []
    rows = [r for r in db.recent_unclaimed(conn, CLAIMABLE_DAYS) if r["created_at"] < looked]
    ready = claims.ready_ids(rows, db.lease_spans(conn), db.per_km_spans(conn), tz)
    found = []
    for r in reversed([r for r in rows if r["id"] in ready]):
        what = " ".join(x for x in (r["vendor"], _money(r["amount"])) if x)
        car = r["car_name"] or f"Car {r['car_id']}"
        page = ("Review claim", f"/{r['id']}/claim")
        found.append(Notice(f"claimable:{r['id']}", f"Ready to claim: {what} ({car})",
                            f"{r['category']}, {_day(r['occurred_at'].astimezone(tz).date())}. The provider's history doesn't "
                            "show a claim for it. Review claim opens it; nothing is sent until you press Submit.", "info", page))
    return found


DECLARATIONS = ("Open declarations", "/claims")


def declaration_notices(conn, tz_now):
    """Each declaration sent or in trouble (once each), why the next one can't be made, and the sending sign-in lost."""
    found = []
    for d in db.declaration_news(conn):
        if d["status"] == "sent":
            done = "sent" if d["email_on"] else "filed"
            found.append(Notice(f"declaration:{d['id']}:sent", f"Odometer declaration {done} ({d['car_name']})",
                                f"{d['files']}: {d['total_km']:,} km, odometer now {d['closing_odometer']:,} km.",
                                "info", DECLARATIONS))
        else:
            unknown = d["status"] == "sending"
            found.append(Notice(f"declaration:{d['id']}:{d['status']}",
                                "Odometer declaration may not have been delivered" if unknown
                                else "Odometer declaration not sent",
                                f"{d['car_name']}: {d['error']}", "error", DECLARATIONS))
    row = db.declaration_settings(conn)
    if row and row["enabled"]:
        found.extend(Notice(f"declaration_problem:{car['car_id']}:{car['problem_at']:%Y%m%dT%H%M%S}",
                            f"Odometer declaration can't be made ({car['car_name'] or car['car_id']})",
                            car["problem"], "error", DECLARATIONS)
                     for car in db.declaration_cars(conn) if car["problem"])
    account = db.onedrive_account(conn)
    lost = account and account["send_signin_lost_at"]
    if lost and row and row["enabled"] and row["send_from"] == "other":   # the mailbox's is told as its own
        found.append(Notice(f"send_signin:{lost.astimezone(tz_now.tzinfo).date()}", "Sending sign-in lost",
                            "Microsoft no longer accepts the sign-in that emails odometer declarations. Connect the "
                            "sending account again.", "error", DECLARATIONS))
    return found


def teslamate_notices(teslamate):
    """TeslaMate has moved past what this release was tested with, so its figures are held back."""
    if teslamate.state != "untested" or teslamate.migration is None:
        return []
    return [Notice(f"teslamate:{teslamate.migration}:untested", "TeslaMate is newer than GarageBooks has been tested with",
                   "TeslaMate's odometer and charging figures are held back until GarageBooks is upgraded to a release "
                   "that lists this TeslaMate. Everything you entered is unaffected.")]


def forget_resolved(conn, open_ids):
    """Forget what was told about reminders that are no longer open (resolved or deleted), so one that is
    reopened is told again."""
    for row in conn.execute("SELECT key FROM garagebooks.notification WHERE key LIKE 'reminder:%'").fetchall():
        match = re.match(r"reminder:(\d+):", row["key"])
        if match and int(match.group(1)) not in open_ids:
            conn.execute("DELETE FROM garagebooks.notification WHERE key = %s", (row["key"],))


def run(conn, send, teslamate, now, onedrive=False, signin_check=None, claiming=False):
    """One pass. `send(url, fmt, title, message, tags=..., priority=..., link=...)` is notify.send (or a stand-in), `now` is aware,
    `onedrive` says whether OneDrive is set up in this install, `claiming` whether a claims connector is, and `signin_check()` is how to find out
    whether the saved sign-in still works (it records a loss itself). -> a few words for the Settings page;
    raises jobs.JobError when the very first send of the pass failed."""
    url, fmt = db.get_notify(conn)
    if not url:
        return "off"
    off = db.get_notify_off(conn)
    wanted = []
    account = None
    if onedrive:
        account = db.onedrive_account(conn)
        checked = account and account["signin_checked_at"]
        if (signin_check is not None and account and account["refresh_token"] and not account["signin_lost_at"]
                and (checked is None or checked < now - SIGNIN_CHECK_EVERY)):
            signin_check()      # at most once a day: asking Microsoft is the only way to know
            account = db.onedrive_account(conn)
        if "microsoft" not in off:
            wanted += signin_notices(account, now) + secret_notices(account, now.date()) + mail_signin_notices(account, now)
        if "new_invoice" not in off:
            wanted += invoice_notices(conn, heard=fmt == "ntfy" and db.get_notify_accept(conn))
        elif "mail_waiting" not in off:      # each new invoice is told itself while that is on
            wanted += mail_notices(conn)
    if "declarations" not in off:
        wanted += declaration_notices(conn, now)
    if claiming and "claimable" not in off:
        wanted += claimable_notices(conn, now.tzinfo)
    if db.get_notify_teslamate(conn):
        wanted += teslamate_notices(teslamate)
    found, open_ids = reminder_notices(conn, teslamate, now)
    if "reminders" not in off:
        wanted += found
    forget_resolved(conn, open_ids)
    conn.execute(f"DELETE FROM garagebooks.notification WHERE sent_at < now() - interval '{KEEP}'")
    told = {r["key"] for r in conn.execute("SELECT key FROM garagebooks.notification").fetchall()}
    app_url = db.get_settings(conn)["app_url"]
    done = 0
    for notice in [n for n in wanted if n.key not in told][:MAX_PER_PASS]:
        try:
            priority, tag = notify.LEVELS[notice.level]
            click = link_to(app_url, notice.page)
            buttons = [b for b in (p if isinstance(p, notify.Reply) else link_to(app_url, p) for p in notice.buttons or (notice.page,)) if b]
            send(url, fmt, notice.title, notice.message, tags=(tag,), priority=priority,
                 link=buttons[0] if buttons else None, more=tuple(buttons[1:]), click=click and click[1], ref=notice.ref)
        except jobs.JobError as exc:
            if not done:
                raise
            return f"{done} sent, then it stopped: {exc}"      # what was sent stays recorded: the job returns
        conn.execute("INSERT INTO garagebooks.notification (key, title) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
                     (notice.key, notice.title[:TITLE_LENGTH]))
        done += 1
    return f"{done} sent" if done else "nothing new"
