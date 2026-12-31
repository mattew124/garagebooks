"""The scheduled jobs (jobs.py). Add a job in `schedule_jobs`, with the function that does it. Where they run
is SCHEDULER: in this process (the default), in a worker container, or nowhere."""

import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import (
    ato,
    claims_schedule,
    claims_session,
    db,
    declarations,
    declfolder,
    invoicewatch,
    jobs,
    mapupdates,
    noticeaccept,
    notices,
    notify,
    onedrive,
    outlook,
    places,
    storage,
    tax,
)
from .routes import claims as claims_routes
from .routes.stores import check_signin, store_for
from .routes.tesla_routes import job as tesla_job


def sync_drive_listing(ctx, conn):
    """Bring the listing up to date, then look in each car's OneDrive folder for new invoices (invoicewatch)."""
    if ctx.drive_folders is None or not ctx.drive_folders.connected(conn):
        return "no OneDrive connected"
    try:
        said = ctx.drive_folders.sync()
        found = invoicewatch.look_in_onedrive(ctx, conn, store_for(ctx, "onedrive"))
    except (onedrive.OneDriveError, onedrive.NotConnected) as exc:
        raise jobs.JobError(exc.user_message) from None
    except storage.StorageError as exc:
        raise jobs.JobError(exc.user_message) from None
    return f"{said}; {found} new invoice{'' if found == 1 else 's'} found" if found else said


def _notify_token(ctx, conn):
    return notify.open_token(ctx.secret_box, db.get_notify_token(conn))


def _sender(ctx, conn):
    def send(url, fmt, title, message, **kw):
        ctx.send_notice(url, fmt, title, message, token=_notify_token(ctx, conn), attempts=notify.ATTEMPTS, **kw)
    return send


def run_notices(ctx, conn):
    return notices.run(conn, _sender(ctx, conn), ctx.teslamate(conn), datetime.now(ZoneInfo(ctx.tz)),
                       onedrive=ctx.drive is not None, signin_check=lambda: check_signin(ctx),
                       claiming=ctx.connector is not None)


def _count_waiting(ctx, conn, store, car_id, folder, budget):
    """-> (emails waiting in a car's mailbox folder, None, how many new ones were read) or (0, the reason it couldn't
    be read, 0). The new ones are noted for a notice (invoicewatch), `budget` of them read at most."""
    try:
        items = store.pdfs(folder["folder_id"])
    except onedrive.SignInExpired as exc:
        raise jobs.JobError(exc.user_message) from None
    except storage.StorageError as exc:
        ctx.log.warning("mail folder of car %d not looked in: %s", car_id, exc)
        return 0, exc.user_message, 0
    waiting = invoicewatch.pending(conn, car_id, declfolder.not_declarations(conn, "mail", folder, items))
    read = invoicewatch.look(ctx, conn, store, car_id, folder["folder_id"], waiting, budget)
    waiting = declfolder.not_declarations(conn, "mail", folder, waiting)      # less any that reading showed up
    emails = len({outlook.split_id(f["id"])[0] for f in waiting})
    db.note_mail_waiting(conn, car_id, emails, max((f["received"] for f in waiting if f["received"]), default=None))
    return emails, None, read


def check_mail(ctx, conn):
    """Count what is waiting in each car's mailbox folder, for the storage page and the notifications job.
    Nothing is imported or changed: that is the owner's to do, on the import page."""
    if ctx.mailbox is None:
        return "off"
    account = db.onedrive_account(conn)
    if not (account and account["mail_refresh_token"]):
        return "no mailbox connected"
    store, total, failed, budget = store_for(ctx, "mail"), 0, [], invoicewatch.READ_PER_PASS
    for car_id, folder in sorted(db.car_mail_folders(conn).items()):
        emails, problem, read = _count_waiting(ctx, conn, store, car_id, folder, budget)
        total += emails
        budget -= read
        if problem:
            failed.append(problem)
    said = f"{total} email{'' if total == 1 else 's'} waiting"
    if failed:
        raise jobs.JobError(f"{said}; a folder couldn't be read: {failed[0]}")
    return said


def schedule_jobs(ctx, background_jobs, real_start, ato_fetch):
    """Make the scheduler with every job and the listener for Accept on a notice, and start their threads where this
    process is the one to run them."""
    log = ctx.log
    scheduler = ctx.scheduler = jobs.Scheduler(ctx.connect, log)
    scheduler.add("teslamate", timedelta(hours=1), lambda conn: f"TeslaMate: {ctx.teslamate(conn, fresh=True).state}",
                  "Looks at TeslaMate again: adds its new cars, and holds its figures back or lets them through.")
    scheduler.add("dashboard", timedelta(hours=6), lambda _conn: ctx.refresh_dashboard(),
                  "Rewrites the Grafana dashboard, so its time range and panels follow the data.")
    scheduler.add("ato_rates", timedelta(days=7), lambda conn: tax.refresh(conn, ato_fetch or ato.get, datetime.now(timezone.utc)),
                  "Reads the income tax brackets and the home charging rate for an electric car from the ATO's pages. If a page "
                  "can't be read or has changed, the rates already kept stay as they are.")
    scheduler.add("onedrive_folders", timedelta(hours=1), lambda conn: sync_drive_listing(ctx, conn),
                  "Keeps the app's listing of your OneDrive folders and PDFs up to date, so browsing them doesn't wait "
                  "for Microsoft, and reads each new PDF in a car's folder for the New invoice notice. The first listing "
                  "of a large drive takes a few minutes.")
    scheduler.add("notifications", timedelta(minutes=15), lambda conn: run_notices(ctx, conn),
                  "Sends the notices you have asked for (Settings, Notifications): a reminder coming due, the OneDrive "
                  "client secret nearing its expiry, the OneDrive sign-in lost. Each is sent once.")
    scheduler.add("mail", timedelta(minutes=30), lambda conn: check_mail(ctx, conn),
                  "Looks in each car's mailbox folder for emails not yet imported, for the Invoice storage page and "
                  "a notice, and reads each new one for the New invoice notice. It only reads: importing is done on the "
                  "import page.")
    scheduler.add("claims_session", timedelta(hours=1), lambda conn: claims_session.keep(ctx, conn),
                  "Keeps the claims connector's saved provider sign-in, encrypted, and gives it back if the connector "
                  "loses it, so a restart doesn't need another emailed code. Does nothing while claims aren't set up.")
    scheduler.add("claims_schedule", timedelta(hours=1), lambda _conn: claims_schedule.run(ctx),
                  "Fetches the claims provider's payments and deductions, and the status of claims not yet finalised, on the "
                  "schedule set under Settings, Claims, signing in first with the emailed code when needed.",
                  configure=("settings_claims", "schedule") if ctx.connector is not None else None)
    scheduler.add("declarations", timedelta(hours=1), lambda _conn: declarations.scheduled(ctx),
                  "Every hour, checks whether any car's odometer declaration is due (as set under Settings, Claims) and "
                  "if so makes, signs, files and emails it; tries one that didn't go again; and once a day checks that the "
                  "sending sign-in still works. It doesn't send more often than you set. Does nothing while they are off.",
                  configure=("settings_claims", "declarations"))
    scheduler.add("claims_watch", timedelta(minutes=20), lambda conn: claims_routes.watch_claims(ctx, conn),
                  "Fetches the claims provider's history when an expense saved lately could be claimed, so the "
                  "Expense ready to claim notice is only sent for one the provider doesn't already hold. Does nothing "
                  "while claims aren't set up, nothing is new, or the provider isn't signed in.")
    scheduler.add("places", timedelta(minutes=10), lambda conn: places.locate_places(conn, ctx.stations),
                  "Finds the map point of expenses saved with a Location but no point yet (an import, say), on "
                  "OpenStreetMap: a few at a time, never faster than a request a second. Does nothing if address lookup is off.")
    scheduler.add("tesla_charging", timedelta(hours=1), tesla_job(ctx, "charging"),
                  "Brings in new Tesla charging sessions with their invoices, adds each as a charging expense, and sets the "
                  "cost of the matching TeslaMate charge. Says no Tesla connected until Tesla is.")
    scheduler.add("tesla_service", timedelta(hours=12), tesla_job(ctx, "service"),
                  "Brings in Tesla's finished service visits as Service expenses. Says no Tesla connected until Tesla is.")
    scheduler.add("map_updates", timedelta(days=7),
                  lambda conn: mapupdates.run(conn, mapupdates.http, datetime.now(ZoneInfo(ctx.tz)).date()),
                  "Asks Škoda's update portal for new infotainment maps for the cars switched on at the Reminders page, "
                  "and adds a reminder for a new release. This sends the car's VIN to Škoda.")
    ctx.app.extensions["scheduler"] = scheduler
    listener = ctx.app.extensions["accept_listener"] = noticeaccept.Listener(
        ctx, lambda conn: _sender(ctx, conn), lambda conn: _notify_token(ctx, conn))
    try:
        ctx.jobs_mode = jobs.mode(os.environ)
    except ValueError as exc:
        log.error("%s Running the scheduled jobs in the app, as if it were unset.", exc)
        ctx.jobs_mode = "app"
    ctx.app.extensions["scheduler_mode"] = ctx.jobs_mode
    if real_start and background_jobs and ctx.jobs_mode == "app":
        listener.start_thread(scheduler.start_thread())
    log.info("scheduled jobs: %s", {"app": "run by this process", "off": "switched off (SCHEDULER=off)",
                                    "worker": "left to a worker (SCHEDULER=worker)"}[ctx.jobs_mode]
             if background_jobs else "this is the worker")
