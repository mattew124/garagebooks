"""When the claims provider is asked for news, and signing in for it (the claims_schedule job, and starting a new
expense). The provider's sign-in lasts about a day and each new one sends an email, so it is only done when there is
something to ask: the payment and deduction sync (fortnightly), the status of claims not yet finalised (daily), or an
expense being started that may be claimed. Settings are on the Claims page."""

import re
import threading
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from . import claims as claim_lib
from . import claims_session, code_email, db, jobs
from .routes import claims as claims_routes

SIGNIN_POLL_SECONDS = 3
SIGNIN_WAIT_SECONDS = 240       # the other scheduled jobs wait behind this one
SIGNIN_RUNNING = ("starting", "code_needed", "checking")
RETRY_AFTER = timedelta(hours=23)       # a sync that didn't happen is tried once a day, not every run
CONFIRMED_FOR = timedelta(minutes=10)   # starting several expenses in a row asks once
FINISHED = re.compile(r"reject|declin|cancel|^renewal requested$", re.IGNORECASE)   # never paid: nothing to wait for


def rested(tried_at, wait):
    return tried_at is None or datetime.now(UTC) - tried_at >= wait


def unfinished_claims(conn):
    return [r["provider_id"] for r in db.claim_rows(conn)
            if r["paid_date"] is None and not FINISHED.search(r["status"] or "")]


def run(ctx):
    """Do what is due. -> what was done, in words for the Scheduled jobs page."""
    if ctx.connector is None:
        return "claims not set up"
    today = datetime.now(ZoneInfo(ctx.tz)).date()
    with ctx.connect() as conn:
        plan = db.get_claims_schedule(conn)
        waiting = unfinished_claims(conn)
    sync = (plan["sync_on"] and (plan["sync_next"] is None or today >= plan["sync_next"])
            and rested(plan["sync_tried_at"], RETRY_AFTER))
    status = bool(plan["status_on"] and waiting
                  and rested(plan["status_tried_at"], timedelta(days=plan["status_days"], hours=-1)))
    if not (sync or status):
        return "nothing due"
    with ctx.connect() as conn:       # committed now, so a failure isn't tried again every hour
        now = datetime.now(UTC)
        db.save_claims_schedule(conn, **({"sync_tried_at": now} if sync else {}),
                                **({"status_tried_at": now} if status else {}))
    problem = ensure_signed_in(ctx)
    if problem:
        return problem
    done, failed = [], []
    if sync:
        outcome, message = sync_history(ctx, today, plan)
        (done if outcome == "synced" else failed).append(message)
    if status:
        outcome, message = claims_routes.check_statuses(ctx, waiting)
        (done if outcome == "checked" else failed).append(message)
    if failed:
        raise jobs.JobError("; ".join(failed))
    return "; ".join(done)


def next_date(planned, days, today):
    """The next sync after today, keeping to the planned day (a pay day, say)."""
    day = planned or today
    while day <= today:
        day += timedelta(days=days)
    return day


def sync_history(ctx, today, plan):
    with ctx.connect() as conn:
        cars = claims_routes.connector_cars(conn)
        since = db.history_since(conn, ctx.tz, today)
        if not db.begin_sync(conn, since):
            return "busy", "a sync is already running"
    outcome, message = claims_routes.finish_sync(ctx, since, cars)
    if outcome != "synced":
        return outcome, message or "The provider needs signing in again."
    with ctx.connect() as conn:
        db.save_claims_schedule(conn, sync_next=next_date(plan["sync_next"], plan["sync_days"], today))
    return outcome, "payments and deductions synced"


def connector_health(ctx):
    reply = ctx.connector.health(timeout=10)
    if not reply.ok:
        raise jobs.JobError(f"The claims connector did not answer: {reply.error}")
    return reply.body


def read_balance(ctx):
    """Ask the provider what can be reimbursed and keep it. -> False when it wants a new sign-in. This is also the
    live check of the session: the connector's own is up to a day old."""
    reply = ctx.connector.balance()
    if reply.needs_signin:
        return False
    if reply.status == 404:       # a connector without the call: today's history is the live check instead
        return not ctx.connector.transactions([], since=datetime.now(ZoneInfo(ctx.tz)).date()).needs_signin
    if not reply.ok:
        raise jobs.JobError(f"The provider's balance couldn't be read: {reply.error}")
    amount = claim_lib.number(reply.body.get("available_reimbursement"))
    if amount is not None:
        with ctx.connect() as conn:
            db.save_claims_schedule(conn, balance=amount, balance_at=datetime.now(UTC))
    return True


def why_not_by_itself(ctx, conn):
    if db.get_claims_code(conn)[0] != "email":
        return "the sign-in code comes by SMS: choose Email on the Claims page to sign in by itself"
    if not (ctx.mailbox and (db.onedrive_account(conn) or {}).get("mail_refresh_token")):
        return "no mailbox connected to read the code from"
    return None


def ensure_signed_in(ctx):
    """Sign the connector in if the provider no longer accepts its session, with the emailed code read from the
    connected mailbox. -> None when signed in, else why it can't be done here. JobError when a sign-in failed."""
    try:
        health = connector_health(ctx)
        if (health.get("signin") or {}).get("state") in SIGNIN_RUNNING:
            return "a sign-in is already under way"
        if health.get("session_saved") is not True and ctx.secret_box is not None:
            with ctx.connect() as conn:
                if claims_session.readable(ctx, conn) is not None:
                    claims_session.restore(ctx, conn)
        if read_balance(ctx):
            return None
        with ctx.connect() as conn:
            problem = why_not_by_itself(ctx, conn)
            if problem:
                return problem
            db.save_claims_schedule(conn, signin_tried_at=datetime.now(UTC))
        code_email.finish(ctx, False)
        reply = ctx.connector.signin("email")
        if not reply.ok:
            raise jobs.JobError(f"The connector would not start a sign-in: {reply.error}")
        wait_for_sign_in(ctx)
        if ctx.secret_box is not None:
            with ctx.connect() as conn:
                claims_session.keep(ctx, conn)
        if not read_balance(ctx):
            raise jobs.JobError("Signed in, but the provider still asks for a sign-in.")
    except claim_lib.ConnectorError as exc:
        raise jobs.JobError(exc.user_message) from None
    return None


def wait_for_sign_in(ctx):
    """Follow the sign-in just started, sending the emailed code when it arrives, until the connector says how it
    went. Raises JobError unless it signed in."""
    deadline = time.monotonic() + SIGNIN_WAIT_SECONDS
    waiting_for_code = False
    while time.monotonic() < deadline:
        signin = connector_health(ctx).get("signin") or {}
        if signin.get("state") in ("signed_in", "failed"):
            code_email.finish(ctx, signin["state"] == "signed_in")
        if signin.get("state") == "signed_in":
            return
        if signin.get("state") == "failed":
            raise jobs.JobError(f"Sign-in failed: {claim_lib.text(signin.get('error'), 300) or 'no reason given'}")
        waiting_for_code = signin.get("state") == "code_needed"
        if waiting_for_code:
            claims_routes.code_from_mailbox(ctx, signin)
        time.sleep(SIGNIN_POLL_SECONDS)
    raise jobs.JobError("No code email arrived in time." if waiting_for_code else "The sign-in did not finish in time.")


def check_for_new_expense(ctx):
    """A new expense is being started: sign in now, so it can be claimed as soon as it is saved. It runs in the
    background (not under test). -> 'off', 'recent' (asked a moment ago), 'checking', 'signed_in' or 'signed_out'."""
    with ctx.connect() as conn:
        plan = db.get_claims_schedule(conn)
    if not plan["signin_on_new"]:
        return "off"
    if not (rested(plan["balance_at"], CONFIRMED_FOR) and rested(plan["signin_tried_at"], CONFIRMED_FOR)):
        return "recent"

    def check():
        try:
            return "signed_out" if ensure_signed_in(ctx) else "signed_in"
        except jobs.JobError as exc:
            ctx.log.warning("checking the sign-in for a new expense: %s", exc)
            return "signed_out"
    if ctx.app.testing:
        return check()
    threading.Thread(target=check, daemon=True, name="claims-signin").start()
    return "checking"
