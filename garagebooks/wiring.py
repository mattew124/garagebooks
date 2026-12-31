"""What `create_app` sets up before any route is registered: the database, TeslaMate, the dashboard file,
the places invoices are kept, the page helpers and the request hooks. Each step puts what it makes on the
application context (routes/context.py) for the views to use."""

import hashlib
import os
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import psycopg
from flask import abort, has_request_context, jsonify, render_template, request, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from . import (claims as claim_lib, confirmed, dashboard, db, drivestore, geocode, icons, jobtext, onedrive, outlook, secretbox, suggest,
               sources, storage, tesla, updates, validation, settings_nav)
from .routes.stores import access_token

TESLAMATE_RECHECK_SECONDS = 60   # how often the app looks again at whether TeslaMate is there and readable


# ---- the database ---------------------------------------------------------------------------------------------

def open_database(app, connect, tz):
    """-> the function that opens a connection. A test hands one in; otherwise the real database is used, its
    schema made (or only checked, with SKIP_MIGRATE=1) and the time zone saved for the dashboard."""
    log = app.logger
    if connect is None:
        connect = db.connect
        if os.environ.get("SKIP_MIGRATE") != "1":
            db.migrate()
        else:
            log.info("SKIP_MIGRATE=1: not touching the schema")
            with db.connect() as conn:
                if not db.has_schema(conn):
                    raise RuntimeError("SKIP_MIGRATE=1, but the 'garagebooks' schema in this database is from an "
                                       "older release. Run scripts/provision-db.sh again, then start the app.")
        with db.connect() as conn:
            db.save_app_tz(conn, tz)
    # Who made a change, for the change history. The sign-in gate in front of the app names the user in
    # a request header; AUTH_USER_HEADER says which. Unset (the default) the header is never read: it is
    # only trustworthy when the proxy strips it from client requests. Every database connection the
    # app opens passes it on, so each write path is covered, and it lasts for that transaction only.
    actor_header = (os.environ.get("AUTH_USER_HEADER") or "").strip()
    if not actor_header:
        return connect

    def connect_as_actor():
        conn = connect()
        actor = validation.parse_actor(request.headers.get(actor_header)) if has_request_context() else None
        if conn is not None and actor:
            conn.execute("SELECT set_config('garagebooks.actor', %s, true)", (actor,))
        return conn
    return connect_as_actor


# ---- TeslaMate -------------------------------------------------------------------------------------------------

class TeslaMateWatch:
    """What is known about TeslaMate, looked at again every so often: it may be installed, upgraded
    or repaired while the app runs. `view` is the form the ownership view was last put in."""

    def __init__(self, log, allow_untested, confirmed=None):
        self.log, self.allow_untested, self.confirmed = log, allow_untested, confirmed
        self.found = sources.TeslaMate(sources.UNAVAILABLE, "The database has not been looked at yet.")
        self.at = self.view = self.logged = None

    def is_due(self):
        return self.at is None or time.monotonic() - self.at > TESLAMATE_RECHECK_SECONDS

    def __call__(self, conn=None, fresh=False):
        """TeslaMate's state (sources.TeslaMate). With a connection, and when it was last looked at over
        a minute ago (or fresh=True), look again: add its new cars to ours, and put the ownership view
        in the form that fits."""
        if conn is None or not (fresh or self.is_due()):
            return self.found
        found = sources.detect(conn, self.allow_untested, self.confirmed)
        self.found, self.at = found, time.monotonic()
        self.say(found)
        sources.sync_cars(conn, found)
        if self.view != found.usable and db.build_ownership(conn, found.usable) is not None:
            self.view = found.usable
            db.build_odometer_at(conn, found.usable)
        return found

    def say(self, found):
        """Log what was found, once each time it changes."""
        if (found.state, found.reason) == self.logged:
            return
        self.logged = (found.state, found.reason)
        if found.state == sources.OK and found.reason:
            self.log.error("ALLOW_UNTESTED_TESLAMATE=1: using TeslaMate's figures anyway. %s", found.reason)
        elif found.state == sources.OK:
            self.log.info("TeslaMate: installed and within what was tested; its odometer and charging figures are used")
        elif found.state == sources.ABSENT:
            self.log.info("TeslaMate: not installed in this database; everything comes from what is entered by hand")
        else:
            self.log.warning("TeslaMate: %s; its figures are held back. %s", found.state, found.reason)


def start_teslamate(ctx):
    record = confirmed.Confirmed(os.environ.get("APP_VERSION", ""),
                                 enabled=os.environ.get("UPDATE_CHECK", "1").strip() != "0")
    ctx.teslamate = TeslaMateWatch(ctx.log, os.environ.get("ALLOW_UNTESTED_TESLAMATE") == "1", record.migration)
    try:
        with ctx.connect() as conn:
            ctx.teslamate(conn, fresh=True)
    except Exception as exc:    # noqa: BLE001 - no database yet: looked at again on the first request
        ctx.log.info("TeslaMate not looked for at start: %s", exc)


# ---- the Grafana dashboard -------------------------------------------------------------------------------------

def _quietly(ctx, ask, default):
    """`ask(conn)` on a fresh connection, or `default` when there is no database yet."""
    try:
        with ctx.connect() as conn:
            return ask(conn)
    except Exception:           # noqa: BLE001 - no database yet: the panel is left out until there is something to show
        return default


def _dashboard_facts(ctx):
    """What decides which panels the dashboard has: the earliest data (its time range starts there), and
    whether there is a sale, a tax bracket with a lease, a lease estimate, or a fuel car."""
    try:
        with ctx.connect() as conn:
            start = sources.first_activity(conn, ctx.teslamate(conn))
    except Exception as exc:    # no data yet, or no database: Grafana's own default range then
        ctx.log.info("Dashboard time range left at its default (%s)", exc)
        start = None
    return {
        "start": start,
        "sold": _quietly(ctx, lambda conn: any(car["sold_at"] is not None for car in db.cars(conn)), False),
        # The cost-after-tax panels have nothing to show without a tax bracket chosen and a lease.
        "after_tax": _quietly(ctx, lambda conn: db.any_tax_choice(conn) and bool(db.lease_car_ids(conn)), False),
        "pace": _quietly(ctx, db.any_estimated_km, False),
        "fuel": _quietly(ctx, db.any_fuel, False),
        "trips": _quietly(ctx, db.any_tolls, False),
    }


def make_dashboard_refresher(ctx):
    dashboard_dir = os.environ.get("DASHBOARD_DIR")

    def refresh_dashboard():
        """Write the dashboard with a time range that starts at the earliest data. Run on start and
        after every expense change, so a purchase dated before TeslaMate's first record shows at once."""
        if not dashboard_dir:
            return
        try:
            wrote = dashboard.export(dashboard_dir, ctx.tz, os.environ.get("BASE_PATH", "").rstrip("/"),
                                     teslamate=ctx.teslamate.found, **_dashboard_facts(ctx))
            ctx.log.info("Grafana dashboard %s in %s", "written" if wrote else "already up to date", dashboard_dir)
        except OSError as exc:
            ctx.log.warning("Could not write the Grafana dashboard to %s: %s", dashboard_dir, exc)
    return refresh_dashboard


# ---- where invoices are kept -----------------------------------------------------------------------------------

def setup_onedrive(ctx, transport):
    """GARAGEBOOKS_ENCRYPTION_KEY turns OneDrive on; everything else is set up in the UI. Its name up
    to 0.4.0-rc1, EXPENSES_ENCRYPTION_KEY, still works, so an upgrade doesn't turn OneDrive off."""
    ctx.drive = None
    key = os.environ.get("GARAGEBOOKS_ENCRYPTION_KEY") or os.environ.get("EXPENSES_ENCRYPTION_KEY")
    if key:
        ctx.drive = onedrive.OneDrive(key, transport)
    elif os.environ.get("ONEDRIVE_TOKEN_KEY"):
        ctx.log.warning("ONEDRIVE_TOKEN_KEY was renamed GARAGEBOOKS_ENCRYPTION_KEY; OneDrive stays off until it is set.")
    # The mailbox uses OneDrive's app registration and encryption key, with a sign-in of its own.
    ctx.mailbox = outlook.Mailbox(ctx.drive) if ctx.drive else None
    if ctx.drive is None:      # a saved sign-in is no use without the key: the dashboard must not link through the app
        _quietly(ctx, lambda conn: db.set_onedrive_signed_in(conn, False), None)
    # The OneDrive folder listing kept in the database, which browsing reads.
    ctx.drive_folders = (drivestore.DriveStore(ctx.connect, ctx.drive, lambda: access_token(ctx))
                         if ctx.drive else None)
    ctx.mail_folders = (drivestore.MailFolderStore(ctx.connect, ctx.mailbox, lambda: access_token(ctx, mail=True))
                        if ctx.drive else None)


def setup_llm(ctx, transport):
    """What an LLM's API key is kept with (the encryption key, as for OneDrive and Tesla), and how it is reached.
    Without the key the Settings card says what is needed and nothing is ever sent."""
    key = os.environ.get("GARAGEBOOKS_ENCRYPTION_KEY") or os.environ.get("EXPENSES_ENCRYPTION_KEY")
    ctx.secret_box = onedrive.token_box(key) if key else None
    ctx.llm_transport = transport


def upgrade_secrets(ctx):
    """Save the secrets an older version encrypted (Fernet) again in the current format (secretbox.py). Needs
    the key; a value it can't read is left and named in the log, never a reason to stop."""
    if not ctx.secret_box:
        return
    with ctx.connect() as conn:
        moved, unreadable = secretbox.upgrade_stored_secrets(conn, ctx.secret_box)
    if moved:
        ctx.log.info("saved sign-ins re-encrypted with AES-256-GCM: %d", moved)
    if unreadable:
        ctx.log.warning("%d saved secret(s) can't be read with GARAGEBOOKS_ENCRYPTION_KEY and were left as they are", unreadable)


def setup_tesla(ctx, transport):
    """Tesla's Fleet API, on with the same encryption key as OneDrive (its sign-in is kept encrypted too)."""
    key = os.environ.get("GARAGEBOOKS_ENCRYPTION_KEY") or os.environ.get("EXPENSES_ENCRYPTION_KEY")
    ctx.fleet = tesla.Fleet(key, transport) if key else None


def _local_in_use(ctx):
    """Does any car keep its invoices in the folder? Then the folder must carry its marker."""
    with ctx.connect() as conn:
        return any(f["backend"] == "local" for f in db.car_folders(conn).values())


def _check_invoice_folder(ctx, local, invoices_dir, required):
    """Look at the folder once at start; with INVOICES_REQUIRED=1 an unusable one stops the app."""
    try:
        problem = local.problem()
    except Exception as exc:   # noqa: BLE001 - the database isn't up yet; the folder is checked again on every use
        ctx.log.info("invoice folder not fully checked at start: %s", exc)
        problem = None
    if problem and required:
        # Stopping here makes gunicorn exit, so the container stops; with a restart policy it tries again,
        # and starts once the share is mounted.
        ctx.log.error("INVOICES_DIR %s can't be used, and INVOICES_REQUIRED=1, so the app won't start: %s",
                      invoices_dir, problem)
        raise RuntimeError(f"INVOICES_REQUIRED=1 and the invoice folder can't be used: {problem}")
    if problem:
        ctx.log.warning("INVOICES_DIR %s can't be used; the app runs without it until it can (INVOICES_REQUIRED=1 "
                        "would stop it instead): %s", invoices_dir, problem)


def setup_local_folder(ctx):
    """INVOICES_DIR turns on keeping invoices in a folder on the server: a host folder (a NAS share,
    say) mounted into the container. The app serves those PDFs itself, at /invoice/<id>."""
    ctx.local = None
    invoices_dir = os.environ.get("INVOICES_DIR", "").strip()
    # INVOICES_REQUIRED=1: don't run without the folder. The app won't start when it can't be used, and
    # /healthz fails if it stops being usable, so a share that didn't mount is seen, not worked around.
    ctx.invoices_required = os.environ.get("INVOICES_REQUIRED", "0").strip() == "1"
    if not invoices_dir:
        return
    ctx.local = storage.LocalFolder(invoices_dir, link=lambda ref: url_for("local_file", path=ref),
                                    in_use=lambda: _local_in_use(ctx))
    # Only for showing: where that folder is on the server itself, which the container can't see.
    ctx.local_shown = (os.environ.get("INVOICES_HOST_DIR", "").strip() or invoices_dir).rstrip("/")
    _check_invoice_folder(ctx, ctx.local, invoices_dir, ctx.invoices_required)


# ---- the other services ----------------------------------------------------------------------------------------

def setup_services(ctx, release_fetch, icon_fetch):
    """The update check, the address lookup, the claims connector and the provider icons."""
    # The image is built with its release version in APP_VERSION; anything else is a development build.
    ctx.version = os.environ.get("APP_VERSION", "")
    ctx.update_check = updates.UpdateCheck(ctx.version, fetch=release_fetch,
                                           enabled=os.environ.get("UPDATE_CHECK", "1").strip() != "0")
    ctx.app.extensions["update_check"] = ctx.update_check
    lookups = os.environ.get("ADDRESS_LOOKUP", "1").strip() != "0"
    ctx.stations = geocode.Lookup(ctx.version, enabled=lookups)
    ctx.suggester = suggest.Suggester(ctx.version, enabled=lookups, tz=ctx.tz)
    # CLAIMS_CONNECTOR_URL turns on claiming an expense from the salary packaging provider, through a
    # separate service that knows how to talk to it (docs/claims-connector.md). Unset, nothing shows.
    ctx.connector = claim_lib.from_env()
    ctx.icon_cache = icons.IconCache(fetch=icon_fetch, enabled=os.environ.get("PROVIDER_ICONS", "1").strip() != "0")


# ---- page helpers ----------------------------------------------------------------------------------------------

def add_template_helpers(ctx):
    app, tz = ctx.app, ctx.tz

    @app.template_filter("money")
    def money(value):
        return f"-${-value:,.2f}" if value < 0 else f"${value:,.2f}"

    @app.template_filter("charge_link")
    def charge_link(charge_id, grafana_url, car_id=None, when=None, end=None):
        return db.grafana_charge_url(grafana_url, charge_id, car_id, when, end)

    @app.template_filter("km")
    def km(value):
        return "—" if value is None else f"{float(value):,.0f} km"

    @app.template_filter("percent")
    def percent(value):
        return "—" if value is None else f"{Decimal(value).normalize():f}%"

    @app.template_filter("when")
    def when(value):
        return value.astimezone(ZoneInfo(tz)).strftime("%d %b %Y %H:%M")

    @app.template_filter("isodate")
    def isodate(value):
        return value.astimezone(ZoneInfo(tz)).date().isoformat()

    @app.template_filter("day")
    def day(value):
        """A date as the lists show it: a timestamp in the app's time zone, or a plain date as it is."""
        if isinstance(value, datetime):
            value = value.astimezone(ZoneInfo(tz))
        return value.strftime("%d %b %Y")

    ctx.money, ctx.km, ctx.when = money, km, when
    app.jinja_env.globals["applies"] = db.applies
    app.jinja_env.globals["takes_work_date"] = db.takes_work_date
    app.jinja_env.globals["today_iso"] = lambda: datetime.now(ZoneInfo(tz)).date().isoformat()     # the latest day work can be done
    app.jinja_env.globals["wheel_names"] = validation.WHEELS
    app.jinja_env.globals["wheels_text"] = db.wheels_text
    app.jinja_env.filters["model_year"] = validation.model_year_text
    app.jinja_env.filters["every"] = jobtext.every_in_words
    app.jinja_env.filters["job_state"] = jobtext.state


def add_static_versions(app):
    """A browser holding the previous release's app.js/style.css must not mix them with the new page,
    so each static URL carries a hash of its file: a changed file is a new URL, refetched for certain."""
    static_versions = {}

    @app.url_defaults
    def version_static(endpoint, values):
        if endpoint != "static" or "v" in values or not values.get("filename"):
            return
        path = Path(app.static_folder) / values["filename"]
        try:
            stat = path.stat()
        except OSError:
            return
        key = (values["filename"], stat.st_mtime_ns, stat.st_size)
        if key not in static_versions:
            static_versions[key] = hashlib.sha384(path.read_bytes()).hexdigest()[:10]
        values["v"] = static_versions[key]


def _claims_nav(ctx):
    """Is there a Claims page to link to? With a claims connector, or once declarations are set up."""
    if ctx.connector is not None:
        return True
    try:
        with ctx.connect() as conn:
            row = db.declaration_settings(conn)
    except psycopg.Error:
        return False            # an error page must still render with the database away
    return row["template"] is not None or row["enabled"]


def add_template_context(ctx):
    """The values every template can use: what is switched on, the footer, and the Grafana link."""
    app = ctx.app

    @app.context_processor
    def onedrive_flag():
        # `storage` is the provider the app is set up with: its name and icon for the pages. Another
        # provider (Google Drive, say) is another entry here, not another edit to every template.
        provider = {"name": "OneDrive", "icon": url_for("provider_icon", name="onedrive"),
                    "credit": icons.CREDIT} if ctx.drive else None
        return {"claims_enabled": ctx.connector is not None, "claims_nav": _claims_nav(ctx),
                "onedrive_enabled": ctx.drive is not None, "local_enabled": ctx.local is not None,
                "uploads_enabled": bool(ctx.drive or ctx.local), "storage": provider, "icon_credit": icons.CREDIT,
                # The Microsoft account's and Outlook's marks, for their cards and buttons (with OneDrive only).
                "marks": {n: url_for("provider_icon", name=n) for n in ("microsoft", "outlook")} if ctx.drive else {}}

    @app.context_processor
    def settings_area():
        """The settings sidebar's pages, and the one this request belongs to (None outside the settings area)."""
        return {"settings_pages": settings_nav.PAGES, "settings_page": settings_nav.current(request.endpoint)}

    @app.context_processor
    def footer():
        """The docs link, the running version and whether a newer release exists (never waits for GitHub)."""
        return {"docs_url": updates.DOCS_URL, "about": ctx.update_check.status()}

    @app.context_processor
    def dashboards_link():
        """The header's link to Grafana. A failure to read it must not take the page down."""
        try:
            with ctx.connect() as conn:
                return {"grafana_url": db.get_settings(conn)["grafana_url"]}
        except Exception:
            return {"grafana_url": None}


# ---- request hooks ---------------------------------------------------------------------------------------------

# The pages that draw a map: only they may load OpenStreetMap's tiles (the browser then asks that server for them).
MAP_PAGES = {"statement_stations", "statement_stations_apply"}


def add_request_hooks(ctx):
    app = ctx.app

    @app.after_request
    def security_headers(resp):
        tiles = " https://tile.openstreetmap.org" if request.endpoint in MAP_PAGES else ""
        resp.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; script-src 'self'; "
            f"img-src 'self' data:{tiles}; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        resp.headers.setdefault("Cache-Control", "no-store")
        if request.endpoint == "static" and request.args.get("v"):
            # The address carries a hash of the file (add_static_versions), so a changed file is a new address: it is
            # kept for good, which matters for pdf.js (1.7 MB).
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_exc):
        return render_template("error.html", title="File too large",
                               text="Invoice file is too large (max 20 MB). Go back and choose a smaller file."), 413

    @app.before_request
    def refuse_nul_bytes():
        """Postgres text can't hold a NUL (and the file system won't take one in a path), so one in any
        field or query value is refused here with a 400, rather than failing later as a server error."""
        for source in (request.args, request.form):
            if any("\x00" in key or "\x00" in value for key, value in source.items(multi=True)):
                text = "That request contains a character the app can't store. Go back and remove it."
                if request.path.startswith("/api/"):
                    return jsonify(error=text), 400
                return render_template("error.html", title="Invalid request", text=text), 400
        return None

    @app.before_request
    def same_origin_posts():
        """CSRF guard: a state-changing request must come from this site's own
        pages. Behind a forward-auth gate the browser's cookies are sent
        automatically, so without this any other site could POST on the user's
        behalf."""
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if not source or urlparse(source).netloc != request.host:
            abort(403)

    @app.before_request
    def look_for_teslamate():
        """Once a minute at most: has TeslaMate appeared, gone or changed? The dashboard follows."""
        if request.endpoint in (None, "static", "healthz", "provider_icon") or not ctx.teslamate.is_due():
            return
        before = ctx.teslamate.found
        try:
            with ctx.connect() as conn:
                ctx.teslamate(conn)
        except Exception as exc:    # noqa: BLE001 - the page itself will say the database is down
            ctx.log.debug("TeslaMate not looked for: %s", exc)
            return
        if ctx.teslamate.found != before:
            ctx.refresh_dashboard()
