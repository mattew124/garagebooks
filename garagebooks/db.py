"""All SQL lives here. One short-lived connection per request — traffic is one
person entering the odd invoice, a pool would be machinery for nothing."""

import hashlib
import logging
import os
import re
import time
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import lease, linkt, validation


def dsn():
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    return make_conninfo(
        host=os.environ.get("DATABASE_HOST", "database"),
        port=os.environ.get("DATABASE_PORT", "5432"),
        dbname=os.environ["DATABASE_NAME"],
        user=os.environ["DATABASE_USER"],
        password=os.environ["DATABASE_PASS"],
    )


DASHBOARD_UID = "garagebooks-tco"   # uid in grafana/cost-of-ownership.json
TESLAMATE_CHARGE_DASHBOARD = "BHhxFeZRz/charge-details"   # TeslaMate's own "Charge Details" dashboard (uid/slug)


def grafana_charge_url(grafana_url, charge_id, car_id=None, when=None, end=None):
    """Address of TeslaMate's Charge Details dashboard for one charge, on the same Grafana as the saved dashboard link
    (Settings). None without either. The dashboard is TeslaMate's, so it exists only where TeslaMate's dashboards do.
    Its charge variable is charging_process_id (a textbox), it takes TeslaMate's car as car_id, and it opens on the last
    12 hours unless given a range: the charge itself (`when` to `end`) with ten minutes either side, or from an hour
    before `when` to 12 hours after it where the end isn't known."""
    if not grafana_url or not charge_id:
        return None
    base = grafana_url.split("/d/")[0].rstrip("/")
    url = f"{base}/d/{TESLAMATE_CHARGE_DASHBOARD}?orgId=1"
    if when is not None:
        lead, tail = (timedelta(minutes=10), end - when + timedelta(minutes=10)) if end else (timedelta(hours=1), timedelta(hours=12))
        url += f"&from={int((when - lead).timestamp() * 1000)}&to={int((when + tail).timestamp() * 1000)}"
    if car_id:
        url += f"&var-car_id={int(car_id)}"
    return url + f"&var-charging_process_id={int(charge_id)}"


def tesla_charges_by_expense(conn, expense_ids):
    """The Tesla charge behind each of these expenses -> {expense id: {amount, currency, corrected_from}}: what the
    invoice said, and what the Tesla page's check corrected it from (None if it wasn't)."""
    if not expense_ids:
        return {}
    return {r["expense_id"]: r for r in conn.execute(
        "SELECT expense_id, amount, currency, corrected_from FROM garagebooks.tesla_charge "
        "WHERE expense_id = ANY(%s) AND amount IS NOT NULL", (list(expense_ids),))}


def default_urls(env=os.environ):
    """What to put on the Settings page the first time, from FQDN_TM: the same compose
    variable TeslaMate uses for its own address. (None, None) if it is unset or not a bare
    host name. Only ever used once; after that the Settings page is the source of truth."""
    fqdn = (env.get("FQDN_TM") or "").strip()
    if not fqdn or not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:\d{1,5})?", fqdn):
        return None, None
    base = "/" + env.get("BASE_PATH", "").strip("/")
    graf = "/" + env.get("GRAFANA_PATH", "/grafana").strip("/")
    try:
        return (validation.parse_url_setting(f"https://{fqdn}{base.rstrip('/')}/"),
                validation.parse_url_setting(f"https://{fqdn}{graf}/d/{DASHBOARD_UID}"))
    except ValueError:
        return None, None


SCHEMA_SQL = Path(__file__).with_name("schema.sql")
log = logging.getLogger(__name__)   # garagebooks.db: inherits the app's level and handlers
MIGRATE_LOCK = 7_265_171   # arbitrary; stops two workers starting at once from racing


def migrate(wait=60):
    """Create or update the `garagebooks` schema. schema.sql is idempotent, so this is safe on
    every start. Waits for the database to come up, but
    gives up straight away on a permissions problem and says what to do about it."""
    deadline = time.monotonic() + wait
    while True:
        try:
            conn = psycopg.connect(dsn(), connect_timeout=5, autocommit=True)
            break
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                log.error("database still unreachable after %ss; giving up", wait)
                raise
            log.debug("database not ready yet, retrying")
            time.sleep(2)
    try:
        with conn:
            conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATE_LOCK,))
            try:
                with conn.transaction():
                    fresh = conn.execute("SELECT to_regclass('garagebooks.setting') IS NULL "
                                         "AND to_regclass('expenses.setting') IS NULL").fetchone()[0]   # old name: upgraded, not new
                    # Up to 0.4.0-rc1 the schema was `expenses`: schema.sql renames it (see there).
                    renaming = conn.execute("SELECT to_regclass('expenses.setting') IS NOT NULL "
                                            "AND to_regnamespace('garagebooks') IS NULL").fetchone()[0]
                    conn.execute(SCHEMA_SQL.read_text())
                    log.info("schema %s", "created" if fresh else
                             "upgraded: renamed expenses to garagebooks" if renaming else "checked and up to date")
                    if renaming:
                        move_app_url(conn)
                    if fresh:   # first start on this database: pre-fill from FQDN_TM
                        app_url, grafana_url = default_urls()
                        conn.execute("UPDATE garagebooks.setting SET app_url = %s, grafana_url = %s "
                                     "WHERE id = 1", (app_url, grafana_url))
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATE_LOCK,))
    except psycopg.errors.InsufficientPrivilege as exc:
        log.error("the database user cannot create the 'garagebooks' schema")
        raise RuntimeError(
            "The database user cannot create the 'garagebooks' schema. Use TeslaMate's own database "
            "user, or create the schema yourself (scripts/provision-db.sh) and set SKIP_MIGRATE=1. "
            f"({exc})") from exc


def move_app_url(conn, env=os.environ):
    """Once, while upgrading from the old schema: the same release usually moves the app from
    /expenses to /garagebooks, so the saved address (the dashboard's link back to the app)
    follows BASE_PATH, keeping the owner's scheme and host. Unchanged when BASE_PATH is unset
    or already matches, and never on a later start, when the address is the owner's alone."""
    base = env.get("BASE_PATH", "").strip().rstrip("/")
    url = conn.execute("SELECT app_url FROM garagebooks.setting WHERE id = 1").fetchone()[0]
    if not base or not url:
        return
    parts = urlsplit(url)
    if parts.path.rstrip("/") == base:
        return
    try:
        moved = validation.parse_url_setting(urlunsplit((parts.scheme, parts.netloc, base + "/", "", "")))
    except ValueError:
        return
    conn.execute("UPDATE garagebooks.setting SET app_url = %s WHERE id = 1", (moved,))
    log.info("upgraded: the app's address moved from %s to %s", url, moved)


def connect():
    return psycopg.connect(dsn(), row_factory=dict_row, connect_timeout=5)


CAR_KINDS = {"BEV": "Battery electric", "ICE": "Petrol or diesel", "PHEV": "Plug-in hybrid", "HEV": "Hybrid"}

# Which cars a category or service item applies to (its applies_to): cars that plug in, cars with an engine, or all.
APPLIES_TO = {"all": "All cars", "electric": "Cars that plug in", "combustion": "Cars with an engine"}
_APPLIES_KINDS = {"electric": ("BEV", "PHEV"), "combustion": ("ICE", "PHEV", "HEV")}


def applies(applies_to, car_kind):
    """Whether something with this applies_to suits a car of this kind. No car (None): everything does."""
    return car_kind is None or car_kind in _APPLIES_KINDS.get(applies_to, CAR_KINDS)


def cars(conn):
    """The app's own car list: the cars TeslaMate tracks (sources.sync_cars adds them) and those added by hand."""
    return conn.execute("SELECT id, name, kind, make, model, teslamate_car_id, sold_at, sale_price, hybrid_l_per_100km"
                        " FROM garagebooks.car ORDER BY id").fetchall()


_PURCHASES = ("FROM garagebooks.expense e JOIN garagebooks.category k ON k.id = e.category_id "
              "WHERE e.car_id = %s AND k.kind = 'purchase'")


def car_details(conn):
    """The cars as the Cars page shows them: with how many expenses and leases each has, what it cost to buy
    (the expenses in a purchase category: how many, their total, and the first one's date and odometer)
    and the final odometer entered with its sale."""
    return conn.execute(
        "SELECT c.id, c.name, c.kind, c.make, c.model, c.teslamate_car_id, c.sold_at, c.sale_price,"
        " c.vin, c.build_year, c.model_year, c.body_type,"
        " (SELECT count(*) FROM garagebooks.expense e WHERE e.car_id = c.id) AS expenses,"
        " (SELECT count(*) FROM garagebooks.lease l WHERE l.car_id = c.id) AS leases,"
        " p.purchases, p.purchase_price, p.purchased_at, p.purchase_km,"
        " (SELECT r.km FROM garagebooks.odometer_reading r WHERE r.car_id = c.id AND r.read_at = c.sold_at) AS sale_km "
        "FROM garagebooks.car c LEFT JOIN LATERAL ("
        " SELECT count(*) AS purchases, SUM(e.amount) AS purchase_price, MIN(e.occurred_at) AS purchased_at,"
        "  (ARRAY_AGG(e.odometer_km ORDER BY e.occurred_at, e.id))[1] AS purchase_km"
        " FROM garagebooks.expense e JOIN garagebooks.category k ON k.id = e.category_id"
        " WHERE e.car_id = c.id AND k.kind = 'purchase') p ON true ORDER BY c.id").fetchall()


def set_purchase(conn, car_id, v):
    """Record or change what a car cost to buy (`v`: amount, occurred_at, odometer_km). The purchase is an
    expense in a purchase category, as it always was, so the totals need nothing new: a car with none
    gets one, a car with one has it changed. Returns "ok", "several" (more than one purchase expense:
    not ours to merge) or "no_category"."""
    rows = conn.execute(f"SELECT e.id, e.amount, e.occurred_at, e.odometer_km {_PURCHASES} ORDER BY e.id FOR UPDATE OF e",
                        (car_id,)).fetchall()
    if len(rows) > 1:
        return "several"
    if rows:
        old, zone = rows[0], v["occurred_at"].tzinfo
        if (old["amount"], old["occurred_at"].astimezone(zone).date(),
                None if old["odometer_km"] is None else float(old["odometer_km"])) == (
                v["amount"], v["occurred_at"].date(), v["odometer_km"]):
            return "ok"       # saved unchanged with the car's other details: the expense keeps its time of day
        conn.execute("UPDATE garagebooks.expense SET amount = %(amount)s, occurred_at = %(occurred_at)s, "
                     "odometer_km = %(odometer_km)s WHERE id = %(id)s", {**v, "id": rows[0]["id"]})
        return "ok"
    category = conn.execute("SELECT id FROM garagebooks.category WHERE kind = 'purchase' ORDER BY sort_order, id LIMIT 1").fetchone()
    if category is None:
        return "no_category"
    conn.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, odometer_km) "
                 "VALUES (%(car)s, %(category)s, %(occurred_at)s, %(amount)s, %(odometer_km)s)",
                 {**v, "car": car_id, "category": category["id"]})
    return "ok"


def add_car(conn, v):
    """A car entered by hand. Returns its id."""
    return conn.execute(
        "INSERT INTO garagebooks.car (name, kind, make, model, vin, build_year, model_year, body_type) "
        "VALUES (%(name)s, %(kind)s, %(make)s, %(model)s, %(vin)s, %(build_year)s, %(model_year)s, %(body_type)s) "
        "RETURNING id", v).fetchone()["id"]


def update_car(conn, car_id, v):
    """Returns False when there is no such car. A TeslaMate car renamed here keeps the new name."""
    return conn.execute(
        "UPDATE garagebooks.car SET kind = %(kind)s, make = %(make)s, model = %(model)s, vin = %(vin)s, "
        "build_year = %(build_year)s, model_year = %(model_year)s, body_type = %(body_type)s, "
        "name_from_teslamate = name_from_teslamate AND name = %(name)s, name = %(name)s WHERE id = %(id)s",
        {**v, "id": car_id}).rowcount == 1


CAR_DETAIL_FIELDS = ("vin", "build_year", "model_year", "body_type")


def car_blank_details(conn, car_id):
    """Which of the car's own details (CAR_DETAIL_FIELDS) are still empty, for the import to offer. A car that
    doesn't exist yet (id 0) has all of them blank."""
    if car_id == 0:
        return list(CAR_DETAIL_FIELDS)
    row = conn.execute("SELECT vin, build_year, model_year, body_type FROM garagebooks.car WHERE id = %s",
                       (car_id,)).fetchone()
    return [f for f in CAR_DETAIL_FIELDS if row and row[f] is None]


def fill_car_details(conn, car_id, v):
    """Put `v`'s details on the car where it has none. Nothing it already has is replaced, and nothing TeslaMate
    supplies (the name, make and model) is touched."""
    conn.execute(
        "UPDATE garagebooks.car SET vin = COALESCE(vin, %(vin)s), build_year = COALESCE(build_year, %(build_year)s), "
        "model_year = COALESCE(model_year, %(model_year)s), body_type = COALESCE(body_type, %(body_type)s) "
        "WHERE id = %(id)s", {"vin": None, "build_year": None, "model_year": None, "body_type": None, **v, "id": car_id})


def set_sale(conn, car_id, sold_at, sale_price, sale_km=None):
    """Record the sale of a car, or clear it (all None). The final odometer is kept as an odometer reading
    at the moment of the sale, so the distance and the per-km figures end there; the one from an earlier
    entry of the sale is replaced. Returns False when there is no such car."""
    old = conn.execute("SELECT sold_at FROM garagebooks.car WHERE id = %s FOR UPDATE", (car_id,)).fetchone()
    if old is None:
        return False
    if old["sold_at"] is not None:
        conn.execute("DELETE FROM garagebooks.odometer_reading WHERE car_id = %s AND read_at = %s", (car_id, old["sold_at"]))
    conn.execute("UPDATE garagebooks.car SET sold_at = %s, sale_price = %s WHERE id = %s", (sold_at, sale_price, car_id))
    if sold_at is not None and sale_km is not None:
        conn.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (%s, %s, %s) "
                     "ON CONFLICT (car_id, read_at) DO UPDATE SET km = EXCLUDED.km", (car_id, sold_at, sale_km))
    return True


def first_expense_at(conn, car_id):
    return conn.execute("SELECT MIN(occurred_at) AS at FROM garagebooks.expense WHERE car_id = %s", (car_id,)).fetchone()["at"]


def delete_car(conn, car_id):
    """Only a car added by hand that has no expenses. Returns whether it was deleted."""
    return conn.execute(
        "DELETE FROM garagebooks.car c WHERE c.id = %s AND c.teslamate_car_id IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM garagebooks.expense e WHERE e.car_id = c.id)", (car_id,)).rowcount == 1


def has_schema(conn):
    """Whether the schema is this release's (SKIP_MIGRATE=1 leaves that to scripts/provision-db.sh)."""
    return conn.execute("SELECT to_regclass('garagebooks.setting') IS NULL "   # no schema at all: not ours to judge
                        "OR to_regclass('garagebooks.car') IS NOT NULL AS ok").fetchone()["ok"]


def build_ownership(conn, use_teslamate):
    """Put the ownership view in the form that fits: with TeslaMate's figures or without. Returns
    whether they are in it, or None when this database user may not rebuild it."""
    try:
        with conn.transaction():
            return conn.execute("SELECT garagebooks.build_ownership(%s) AS tm", (use_teslamate,)).fetchone()["tm"]
    except psycopg.Error as exc:
        log.warning("the ownership view could not be rebuilt: %s", exc)
        return None


def build_odometer_at(conn, use_teslamate):
    """The same for the SQL odometer function the dashboard's kilometre pace panel uses. Returns whether
    TeslaMate's positions are in it, or None when this database user may not rebuild it."""
    try:
        with conn.transaction():
            return conn.execute("SELECT garagebooks.build_odometer_at(%s) AS tm", (use_teslamate,)).fetchone()["tm"]
    except psycopg.Error as exc:
        log.warning("the odometer function could not be rebuilt: %s", exc)
        return None


def get_settings(conn):
    row = conn.execute("SELECT app_url, grafana_url, invoice_date_format, invoice_name_format, multi_amount, "
                       "lease_budgets FROM garagebooks.setting WHERE id = 1").fetchone()
    return row or {"app_url": None, "grafana_url": None, "invoice_date_format": None,
                   "invoice_name_format": None, "multi_amount": None, "lease_budgets": False}


def get_llm(conn):
    """The LLM that reads what the rules can't (Settings): {provider, model, api_key (encrypted), image, daily_limit},
    provider None = off. `image`: the photo itself may be sent when its text gave no amount."""
    row = conn.execute("SELECT llm_provider AS provider, llm_model AS model, llm_api_key AS api_key, "
                       "llm_image AS image, llm_daily_limit AS daily_limit FROM garagebooks.setting WHERE id = 1").fetchone()
    return row or {"provider": None, "model": None, "api_key": None, "image": False, "daily_limit": 20}


def save_llm(conn, provider, model, api_key, image=False, daily_limit=20):
    conn.execute("UPDATE garagebooks.setting SET llm_provider = %s, llm_model = %s, llm_api_key = %s, llm_image = %s, "
                 "llm_daily_limit = %s WHERE id = 1", (provider, model, api_key, image, daily_limit))


def take_llm_request(conn, day, limit):
    """Count one request to the LLM on `day`; False (and nothing counted) once `limit` have been sent that day."""
    conn.execute("DELETE FROM garagebooks.llm_use WHERE day < %s", (day - timedelta(days=30),))
    row = conn.execute("INSERT INTO garagebooks.llm_use (day, requests) VALUES (%s, 1) "
                       "ON CONFLICT (day) DO UPDATE SET requests = garagebooks.llm_use.requests + 1 "
                       "WHERE garagebooks.llm_use.requests < %s RETURNING requests", (day, limit)).fetchone()
    return row is not None


def get_claims_code(conn):
    """How the claims provider's sign-in code arrives (chosen on the sign-in card): -> (channel, mail_from)."""
    row = conn.execute("SELECT claims_code_channel, claims_code_mail_from FROM garagebooks.setting WHERE id = 1").fetchone()
    return (row["claims_code_channel"] or "sms", row["claims_code_mail_from"] or "") if row else ("sms", "")


def get_claims_code_delete(conn):
    """Whether the sign-in code email is deleted once used (code_email.py)."""
    row = conn.execute("SELECT claims_code_delete FROM garagebooks.setting WHERE id = 1").fetchone()
    return bool(row and row["claims_code_delete"])


def save_claims_code_delete(conn, delete):
    conn.execute("UPDATE garagebooks.setting SET claims_code_delete = %s WHERE id = 1", (delete,))


def take_code_email(conn):
    """The email whose code was last sent, forgotten in the same statement so only one caller gets it. Or None."""
    row = conn.execute("UPDATE garagebooks.claims_schedule s SET code_email = NULL FROM (SELECT id, code_email FROM"
                       " garagebooks.claims_schedule FOR UPDATE) old WHERE s.id = old.id RETURNING old.code_email").fetchone()
    return row["code_email"] if row else None


def save_claims_code(conn, channel, mail_from):
    conn.execute("UPDATE garagebooks.setting SET claims_code_channel = %s, claims_code_mail_from = %s WHERE id = 1",
                 (channel, mail_from or None))


def get_notify(conn):
    """The notification address and format (Settings), or None and 'ntfy'. Only the notifications job and
    the test button read the address; a page shows notify.host_of(address), never the address."""
    row = conn.execute("SELECT notify_url, notify_format FROM garagebooks.setting WHERE id = 1").fetchone()
    return (row["notify_url"], row["notify_format"] or "ntfy") if row else (None, "ntfy")


def get_notify_token(conn):
    """The ntfy access token as stored (encrypted), or None."""
    row = conn.execute("SELECT notify_token FROM garagebooks.setting WHERE id = 1").fetchone()
    return row["notify_token"] if row else None


def get_notify_accept(conn):
    """Whether Accept on a New invoice notice is posted to the notices' ntfy topic (noticeaccept)."""
    row = conn.execute("SELECT notify_accept FROM garagebooks.setting WHERE id = 1").fetchone()
    return bool(row and row["notify_accept"])


def save_notify_accept(conn, on):
    conn.execute("UPDATE garagebooks.setting SET notify_accept = %s WHERE id = 1", (bool(on),))


CLAIMS_SCHEDULE = {"sync_on": True, "sync_days": 14, "sync_next": None, "sync_tried_at": None, "status_on": True,
                   "status_days": 1, "status_tried_at": None, "signin_on_new": True, "signin_tried_at": None,
                   "balance": None, "balance_at": None, "code_email": None}


def get_claims_schedule(conn):
    """When the claims provider is asked for news (claims_schedule.py), and its last balance."""
    row = conn.execute(f"SELECT {', '.join(CLAIMS_SCHEDULE)} FROM garagebooks.claims_schedule").fetchone()
    return dict(row) if row else dict(CLAIMS_SCHEDULE)


def save_claims_schedule(conn, **fields):
    """Set these fields of the schedule, leaving the rest."""
    if not fields or not set(fields) <= set(CLAIMS_SCHEDULE):
        raise ValueError(f"not fields of the claims schedule: {sorted(fields)}")
    names = ", ".join(fields)
    conn.execute(f"INSERT INTO garagebooks.claims_schedule ({names}) VALUES ({', '.join(f'%({n})s' for n in fields)})"  # nosec B608 - names are CLAIMS_SCHEDULE's
                 f" ON CONFLICT (id) DO UPDATE SET {', '.join(f'{n} = EXCLUDED.{n}' for n in fields)}", fields)


def get_claims_session(conn):
    """The connector's saved provider session as stored (encrypted), or None."""
    row = conn.execute("SELECT session FROM garagebooks.claims_session").fetchone()
    return row["session"] if row else None


def save_claims_session(conn, session):
    """Keep the encrypted session, the only one."""
    conn.execute("INSERT INTO garagebooks.claims_session (session) VALUES (%s) ON CONFLICT (id) DO UPDATE"
                 " SET session = EXCLUDED.session, saved_at = now()", (session,))


def save_notify(conn, url, fmt, token=None):
    conn.execute("UPDATE garagebooks.setting SET notify_url = %s, notify_format = %s, notify_token = %s WHERE id = 1",
                 (url, fmt, token))


def get_notify_off(conn):
    row = conn.execute("SELECT notify_off FROM garagebooks.setting WHERE id = 1").fetchone()
    return set(row["notify_off"]) if row else set()


def save_notify_off(conn, kinds):
    conn.execute("UPDATE garagebooks.setting SET notify_off = %s::text[] WHERE id = 1", (sorted(kinds),))


def recent_notices(conn, limit=20):
    return conn.execute("SELECT title, sent_at FROM garagebooks.notification ORDER BY sent_at DESC LIMIT %s", (limit,)).fetchall()


def record_notice(conn, key, title):
    conn.execute("INSERT INTO garagebooks.notification (key, title) VALUES (%s, %s) "
                 "ON CONFLICT (key) DO UPDATE SET sent_at = now()", (key[:200], title[:300]))


def get_notify_teslamate(conn):
    """Whether to send a notice when TeslaMate is newer than the tested release (Settings). Off by default."""
    row = conn.execute("SELECT notify_teslamate FROM garagebooks.setting WHERE id = 1").fetchone()
    return bool(row and row["notify_teslamate"])


def save_notify_teslamate(conn, on):
    conn.execute("UPDATE garagebooks.setting SET notify_teslamate = %s WHERE id = 1", (bool(on),))


def save_app_tz(conn, tz):
    """Keep APP_TZ in the settings, so the database's views (the reminders derived from a lease) judge "today" on
    the app's day, not the server's. Done on every start. False, and nothing saved, if the database does not know
    the zone or can't save it (it then uses its own day, as before)."""
    try:
        with conn.transaction():
            conn.execute("SELECT now() AT TIME ZONE %s", (tz,))
            conn.execute("UPDATE garagebooks.setting SET app_tz = %s WHERE id = 1 AND app_tz IS DISTINCT FROM %s",
                         (tz, tz))
        return True
    except psycopg.Error as exc:       # a zone the database doesn't know, or a schema from before this column
        log.warning("APP_TZ (%s) could not be saved for the database's views, which use the server's day: %s", tz, exc)
        return False


def lease_budgets_on(conn):
    """Whether the owner tracks the provider's yearly budget pools (Settings). Off unless turned on."""
    return bool(get_settings(conn)["lease_budgets"])


SETTING_FIELDS = ("app_url", "grafana_url", "invoice_date_format", "invoice_name_format", "multi_amount", "lease_budgets")


def save_settings(conn, **changes):
    """Save the settings named, and no others: each settings page holds only some of them."""
    unknown = set(changes) - set(SETTING_FIELDS)
    if unknown:
        raise ValueError(f"not a setting: {', '.join(sorted(unknown))}")
    columns = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in changes)
    conn.execute(sql.SQL("UPDATE garagebooks.setting SET {} WHERE id = 1").format(columns), list(changes.values()))


def tax_brackets(conn):
    """The ATO's income tax brackets, every year: rows of income_year, lower_income, threshold, base_tax, rate and
    checked_at, oldest year and lowest bracket first."""
    return conn.execute("SELECT * FROM garagebooks.tax_bracket ORDER BY income_year, lower_income").fetchall()


def replace_tax_year(conn, year, rows, checked_at):
    """Put one income year's brackets in place of what is there (rows of lower_income, threshold, base_tax, rate),
    noting when they were read. A year whose brackets are unchanged only has checked_at moved."""
    known = [(r["lower_income"], r["threshold"], r["base_tax"], r["rate"]) for r in conn.execute(
        "SELECT * FROM garagebooks.tax_bracket WHERE income_year = %s ORDER BY lower_income", (year,))]
    if known != [(r["lower_income"], r["threshold"], r["base_tax"], r["rate"]) for r in rows]:
        conn.execute("DELETE FROM garagebooks.tax_bracket WHERE income_year = %s", (year,))
        for r in rows:
            conn.execute("INSERT INTO garagebooks.tax_bracket (income_year, lower_income, threshold, base_tax, rate) "
                         "VALUES (%s, %s, %s, %s, %s)", (year, r["lower_income"], r["threshold"], r["base_tax"], r["rate"]))
    conn.execute("UPDATE garagebooks.tax_bracket SET checked_at = %s WHERE income_year = %s", (checked_at, year))
    return known != [(r["lower_income"], r["threshold"], r["base_tax"], r["rate"]) for r in rows]


def tax_choices(conn):
    """Each person's chosen bracket and Medicare status by income year: {(person, year): row}. Never a salary."""
    return {(r["person"], r["income_year"]): r for r in conn.execute("SELECT * FROM garagebooks.tax_choice")}


def set_tax_choice(conn, person, year, bracket_lower, medicare):
    """Choose a person's bracket (by its first dollar) and Medicare status for an income year; bracket_lower None
    removes the year's choice, so it follows the latest earlier one."""
    if bracket_lower is None:
        conn.execute("DELETE FROM garagebooks.tax_choice WHERE person = %s AND income_year = %s", (person, year))
        return
    conn.execute("INSERT INTO garagebooks.tax_choice (person, income_year, bracket_lower, medicare) VALUES (%s, %s, %s, %s) "
                 "ON CONFLICT (person, income_year) DO UPDATE SET bracket_lower = excluded.bracket_lower, medicare = excluded.medicare",
                 (person, year, bracket_lower, medicare))


def tax_positions(conn, person, years):
    """garagebooks.tax_position() for each year: {year: row or None}."""
    return {y: conn.execute("SELECT * FROM garagebooks.tax_position(%s, %s)", (person, y)).fetchone() for y in years}


def any_associate_lease(conn):
    return conn.execute("SELECT EXISTS (SELECT 1 FROM garagebooks.lease WHERE associate_lease) AS x").fetchone()["x"]


def lease_years(conn, car_id, use_actual=True):
    """garagebooks.lease_income_year() for one car's leases, by lease and income year. Without `use_actual`, the lease
    form's figures alone."""
    return conn.execute("SELECT * FROM garagebooks.lease_income_year(%s) WHERE car_id = %s ORDER BY income_year, lease_id",
                        (use_actual, car_id)).fetchall()


def any_tax_choice(conn, person="employee"):
    return conn.execute("SELECT EXISTS (SELECT 1 FROM garagebooks.tax_choice WHERE person = %s) AS x", (person,)).fetchone()["x"]


def ev_charging_rates(conn):
    """The ATO's home charging rates: {FBT year: cents per km}."""
    return {r["fbt_year"]: r["cents_per_km"] for r in conn.execute(
        "SELECT fbt_year, cents_per_km FROM garagebooks.ev_charging_rate ORDER BY fbt_year")}


def ev_charging_table(conn):
    """The home charging rates with where they came from and when they were last checked, newest year first."""
    return conn.execute("SELECT * FROM garagebooks.ev_charging_rate ORDER BY fbt_year DESC").fetchall()


def set_ev_charging_rate(conn, year, cents_per_km, source_url=None, checked_at=None):
    """Add a year's rate, or change it (the ato_rates job, with where it read it and when)."""
    conn.execute("INSERT INTO garagebooks.ev_charging_rate (fbt_year, cents_per_km, source_url, checked_at) VALUES (%s, %s, %s, %s) "
                 "ON CONFLICT (fbt_year) DO UPDATE SET cents_per_km = excluded.cents_per_km, source_url = excluded.source_url,"
                 " checked_at = excluded.checked_at", (year, cents_per_km, source_url, checked_at))


def categories(conn):
    return conn.execute(
        "SELECT id, name, kind, upload_folder, budget_pool, gst_free, has_period, applies_to, has_litres, per_wheel FROM garagebooks.category "
        "ORDER BY sort_order, name"
    ).fetchall()


CATEGORY_FIELDS = ("upload_folder", "gst_free", "has_period", "budget_pool", "applies_to", "has_litres")


def update_category(conn, category_id, **fields):
    """Set some of a category's editable fields (CATEGORY_FIELDS). False if no such category."""
    if not fields or not set(fields) <= set(CATEGORY_FIELDS):
        raise ValueError(f"not editable category fields: {fields}")
    sets = ", ".join(f"{name} = %({name})s" for name in fields)
    return conn.execute(f"UPDATE garagebooks.category SET {sets} WHERE id = %(id)s",  # noqa: S608 - names checked above
                        {**fields, "id": category_id}).rowcount == 1


def any_fuel(conn):
    """Does any car run on fuel (anything but a battery electric one), or have a fill-up recorded? Then the Fuel
    dashboard is written."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM garagebooks.car WHERE kind <> 'BEV') "
                        "OR EXISTS (SELECT 1 FROM garagebooks.fuel_fill) AS used").fetchone()["used"]


SERVICE_CATEGORY = "Service"


def service_items(conn):
    return conn.execute("SELECT id, name, applies_to, per_wheel FROM garagebooks.service_item "
                        "ORDER BY sort_order, lower(name)").fetchall()


def fuel_types(conn):
    return conn.execute("SELECT id, name FROM garagebooks.fuel_type ORDER BY sort_order, lower(name)").fetchall()


def add_fuel_type(conn, name):
    """The new type, or None if the name exists (ignoring case)."""
    return conn.execute("INSERT INTO garagebooks.fuel_type (name) VALUES (%s) ON CONFLICT DO NOTHING RETURNING id, name",
                        (name,)).fetchone()


def rename_fuel_type(conn, type_id, name):
    """Whether it was renamed: False for a type that doesn't exist or a name another type has (ignoring case).
    The unique index on lower(name) is the check: a lookup first would let two requests with the same name both
    pass it, and the second would fail on the index."""
    try:
        with conn.transaction():
            return conn.execute("UPDATE garagebooks.fuel_type SET name = %s WHERE id = %s", (name, type_id)).rowcount == 1
    except psycopg.errors.UniqueViolation:
        return False


def delete_fuel_type(conn, type_id):
    return conn.execute("DELETE FROM garagebooks.fuel_type WHERE id = %s", (type_id,)).rowcount == 1


def service_item_named(conn, name):
    return conn.execute("SELECT id, name, per_wheel FROM garagebooks.service_item WHERE lower(name) = lower(%s)",
                        (name,)).fetchone()


def looks_per_wheel(name):
    """Whether a new item with this name is one that is done wheel by wheel."""
    text = name.lower()
    if re.search(r"fluid|alignment|rotation|balanc|pressure|hand ?brake|park(ing)? brake", text):
        return False
    return bool(re.search(r"\bbrakes?\b|\bwheel (bearing|repair|stud)s?\b|\bshock|\bstrut", text))


def add_service_item(conn, name):
    """The new item, or None if the name exists (ignoring case)."""
    return conn.execute("INSERT INTO garagebooks.service_item (name, per_wheel) VALUES (%s, %s) ON CONFLICT DO NOTHING "
                        "RETURNING id, name, per_wheel", (name, looks_per_wheel(name))).fetchone()


def set_service_items_per_wheel(conn, per_wheel):
    """{item id: whether it asks which wheels}, each saved."""
    for item_id, value in per_wheel.items():
        conn.execute("UPDATE garagebooks.service_item SET per_wheel = %s WHERE id = %s", (value, item_id))


def wheels_text(wheels):
    """['RL', 'RR'] -> 'rear'; four -> 'all four'; anything else wheel by wheel. '' for none."""
    got = set(wheels or [])
    for text, group in (("all four", "FL FR RL RR"), ("front", "FL FR"), ("rear", "RL RR"), ("left", "FL RL"), ("right", "FR RR")):
        if got == set(group.split()):
            return text
    return ", ".join(label.lower() for code, label in validation.WHEELS.items() if code in got)


def rename_service_items(conn, names):
    """Rename items together: {item id: new name}. The names must already be checked as a set (no two the
    same, none another item's), so two items can swap names: each goes to a placeholder first, because the
    names are unique at every step."""
    if len(names) > 1:
        for item_id in names:
            conn.execute("UPDATE garagebooks.service_item SET name = %s WHERE id = %s", (f"~renaming {item_id}", item_id))
    for item_id, name in names.items():
        conn.execute("UPDATE garagebooks.service_item SET name = %s WHERE id = %s", (name, item_id))


def set_service_items_applies(conn, applies_to):
    """{item id: applies_to}, each saved."""
    for item_id, value in applies_to.items():
        conn.execute("UPDATE garagebooks.service_item SET applies_to = %s WHERE id = %s", (value, item_id))


def delete_service_item(conn, item_id):
    return conn.execute("DELETE FROM garagebooks.service_item WHERE id = %s", (item_id,)).rowcount == 1


def set_expense_services(conn, expense_id, item_ids, wheels=None):
    """Replace an expense's service items with `item_ids`; `wheels` is {item id: wheels} for per-wheel ones."""
    conn.execute("DELETE FROM garagebooks.expense_service_item WHERE expense_id = %s", (expense_id,))
    for item_id in sorted(set(item_ids)):
        conn.execute("INSERT INTO garagebooks.expense_service_item (expense_id, item_id, wheels) VALUES (%s, %s, %s) "
                     "ON CONFLICT DO NOTHING", (expense_id, item_id, (wheels or {}).get(item_id)))


def expense_services(conn, expense_ids=None):
    """-> {expense_id: [item names in list order]}, for some expenses or all."""
    got = {}
    for r in conn.execute(
            "SELECT l.expense_id, i.name, l.wheels FROM garagebooks.expense_service_item l "
            "JOIN garagebooks.service_item i ON i.id = l.item_id "
            "WHERE (%(ids)s::bigint[] IS NULL OR l.expense_id = ANY(%(ids)s)) ORDER BY i.sort_order, lower(i.name)",
            {"ids": None if expense_ids is None else list(expense_ids)}):
        where = wheels_text(r["wheels"])
        got.setdefault(r["expense_id"], []).append(f"{r['name']} ({where})" if where else r["name"])
    return got


def takes_work_date(category):
    """Whether a category is work on the car, which can be done on another day than it is invoiced, or in parts:
    a service, or one that says which wheels (tyres). Only these have a service date and further times."""
    return category["name"] == SERVICE_CATEGORY or bool(category.get("per_wheel"))


def service_category_id(conn):
    row = conn.execute("SELECT id FROM garagebooks.category WHERE name = %s", (SERVICE_CATEGORY,)).fetchone()
    return row["id"] if row else None


def expense_service_ids(conn, expense_id):
    return [r["item_id"] for r in conn.execute(
        "SELECT item_id FROM garagebooks.expense_service_item WHERE expense_id = %s", (expense_id,))]


def category_id_named(conn, name):
    row = conn.execute("SELECT id FROM garagebooks.category WHERE lower(name) = lower(%s)", (name,)).fetchone()
    return row["id"] if row else None


def expense_service_wheels(conn, expense_id):
    """-> {item id: wheels} for the items of an expense that say which."""
    return {r["item_id"]: r["wheels"] for r in conn.execute(
        "SELECT item_id, wheels FROM garagebooks.expense_service_item WHERE expense_id = %s AND wheels IS NOT NULL",
        (expense_id,))}


def add_category(conn, name):
    """Returns the id, or None if the name already exists (case-insensitive)."""
    existing = conn.execute(
        "SELECT id FROM garagebooks.category WHERE lower(name) = lower(%s)", (name,)
    ).fetchone()
    if existing:
        return None
    row = conn.execute(
        "INSERT INTO garagebooks.category (name, kind) VALUES (%s, 'running') "
        "ON CONFLICT (name) DO NOTHING RETURNING id",
        (name,),
    ).fetchone()
    return row["id"] if row else None      # no row: another request added the name since the check


_SELECT = """
    SELECT e.id, e.car_id, c.name AS car_name, e.category_id, cat.name AS category,
           cat.kind, e.occurred_at, e.amount, e.odometer_km, e.vendor, e.notes,
           e.invoice_url, e.invoice_path, e.teslamate_charge_id, c.teslamate_car_id, e.packaged, e.period_start, e.period_end,
           e.gst_amount, e.card_payment_ref, e.bpay_biller_code, e.bpay_ref, e.wheels, e.service_at,
           (SELECT array_agg(v.service_at ORDER BY v.service_at) FROM garagebooks.expense_service_visit v WHERE v.expense_id = e.id) AS visit_times,
           cat.has_period, cat.has_litres,
           CASE WHEN e.odometer_km IS NULL THEN garagebooks.odometer_estimate(e.car_id, COALESCE(e.service_at, e.occurred_at)) END AS odometer_estimate,
           e.litres, e.full_tank, e.missed_fill, e.unit_price, e.fuel_type_id, ft.name AS fuel_type, e.latitude, e.longitude, e.place, ff.distance_km AS fuel_distance_km, ff.tank_km AS fuel_tank_km,
           ff.tank_litres AS fuel_tank_litres, ff.l_per_100km AS fuel_l_per_100km, ff.price_per_litre,
           c.make AS car_make, c.model AS car_model, cat.budget_pool,
           cl.provider AS claim_provider, cl.provider_id AS claim_provider_id, cl.reference AS claim_reference,
           cl.status AS claim_status, cl.paid_date AS claim_paid_date, cl.approved_amount AS claim_approved,
           cl.fields ->> 'method' AS claim_method,
           (EXISTS (SELECT 1 FROM garagebooks.provider_claim pc WHERE pc.expense_id = e.id)
            OR EXISTS (SELECT 1 FROM garagebooks.provider_transaction pt WHERE pt.expense_id = e.id AND pt.kind = 'direct_payment')) AS provider_matched,
           e.created_at
    FROM garagebooks.expense e
    JOIN garagebooks.car c ON c.id = e.car_id
    JOIN garagebooks.category cat ON cat.id = e.category_id
    LEFT JOIN garagebooks.expense_claim cl ON cl.expense_id = e.id
    LEFT JOIN garagebooks.fuel_fill ff ON ff.id = e.id
    LEFT JOIN garagebooks.fuel_type ft ON ft.id = e.fuel_type_id
"""

# What the cost after tax needs of an expense (lease.effective_cost works it out): its own choice, its
# category's pool, kind and GST status, the lease covering its date in time zone %(tz)s, and the
# marginal rate for the income year of that date (None when no tax bracket is chosen for it or before it).
_AFTER_TAX_SELECT = """
    SELECT e.id, e.car_id, e.category_id, cat.name AS category, cat.kind, cat.budget_pool, cat.gst_free, e.amount,
           e.gst_amount, e.occurred_at, e.packaged, l.id AS lease_id,
           garagebooks.per_km_personal(e.id, %(tz)s) AS per_km,
           garagebooks.marginal_rate('employee', (e.occurred_at AT TIME ZONE %(tz)s)::date) AS marginal_rate
    FROM garagebooks.expense e
    JOIN garagebooks.category cat ON cat.id = e.category_id
    LEFT JOIN LATERAL (SELECT * FROM garagebooks.lease l WHERE l.car_id = e.car_id
                       AND (e.occurred_at AT TIME ZONE %(tz)s)::date BETWEEN l.start_date AND l.end_date
                       ORDER BY l.start_date LIMIT 1) l ON true
"""


def after_tax_facts(conn, tz, car_id=None, category_id=None, year=None, expense_ids=None):
    """Expenses with what lease.effective_cost() needs, newest first. Narrowed to a car, a category, an FBT
    year (by each expense's date in `tz`) or some expense ids."""
    if any(v is not None and not 0 <= v <= 32767 for v in (car_id, category_id)):
        return []                   # ids are smallint: nothing can match one outside it
    where = ["(%(car)s::bigint IS NULL OR e.car_id = %(car)s)", "(%(cat)s::bigint IS NULL OR e.category_id = %(cat)s)",
             "(%(year)s::integer IS NULL OR garagebooks.fbt_year((e.occurred_at AT TIME ZONE %(tz)s)::date) = %(year)s)",
             "(%(ids)s::bigint[] IS NULL OR e.id = ANY(%(ids)s))"]
    return conn.execute(f"{_AFTER_TAX_SELECT} WHERE {' AND '.join(where)} ORDER BY e.occurred_at DESC, e.id DESC",
                        {"tz": tz, "car": car_id, "cat": category_id, "year": year,
                         "ids": None if expense_ids is None else list(expense_ids)}).fetchall()


def lease_car_ids(conn):
    """The cars that have at least one lease."""
    return {r["car_id"] for r in conn.execute("SELECT DISTINCT car_id FROM garagebooks.lease")}


# What the list can be sorted by: the name in the address -> the SQL it means. Never built from user text.
SORTS = {"date": "e.occurred_at", "category": "cat.name", "vendor": "NULLIF(lower(e.vendor), '')",
         "amount": "e.amount", "odometer": "e.odometer_km"}


def _filters(category_id, car_id, start, end, tz):
    where, params = [], []
    if category_id:
        where.append("e.category_id = %s")
        params.append(category_id)
    if car_id:
        where.append("e.car_id = %s")
        params.append(car_id)
    if start:
        where.append("(e.occurred_at AT TIME ZONE %s)::date >= %s")
        params += [tz, start]
    if end:
        where.append("(e.occurred_at AT TIME ZONE %s)::date <= %s")
        params += [tz, end]
    return ("WHERE " + " AND ".join(where)) if where else "", params


def list_expenses(conn, category_id=None, limit=1000, sort="date", direction="desc", car_id=None, start=None, end=None,
                  tz="UTC"):
    """Sorted either way, optionally one category's or one car's and between two local dates. Blank vendors and
    odometers always come last, whichever way round."""
    order = SORTS.get(sort, SORTS["date"])
    way = "ASC" if direction == "asc" else "DESC"
    where, params = _filters(category_id, car_id, start, end, tz)
    params.append(limit)
    return conn.execute(
        f"{_SELECT} {where} ORDER BY {order} {way} NULLS LAST, e.occurred_at {way}, e.id {way} LIMIT %s", params
    ).fetchall()


def totals(conn, category_id=None, car_id=None, start=None, end=None, tz="UTC"):
    where, params = _filters(category_id, car_id, start, end, tz)
    return conn.execute(
        f"SELECT COALESCE(SUM(e.amount), 0) AS total, COUNT(*) AS n FROM garagebooks.expense e {where}", params,
    ).fetchone()


def expenses_by_id(conn, ids):
    """The expenses with these ids, as the list shows them."""
    return conn.execute(f"{_SELECT} WHERE e.id = ANY(%s) ORDER BY e.occurred_at DESC, e.id DESC", (list(ids),)).fetchall()


def recent_unclaimed(conn, days):
    """Expenses saved in the last `days` days that have no claim recorded, newest first."""
    return conn.execute(f"{_SELECT} WHERE cl.expense_id IS NULL AND e.created_at > now() - make_interval(days => %s)"
                        " ORDER BY e.id DESC", (days,)).fetchall()


def history_looked_at(conn):
    """When the last finished sync of the provider's history began, or None if none has finished well. An expense
    saved before then was in that history's reach, so a claim for it would have been found."""
    row = conn.execute("SELECT started_at FROM garagebooks.provider_sync WHERE id = 1 AND outcome = 'synced'").fetchone()
    return row["started_at"] if row else None


def get_expense(conn, expense_id):
    return conn.execute(f"{_SELECT} WHERE e.id = %s", (expense_id,)).fetchone()


_FIELDS = ("car_id", "category_id", "occurred_at", "amount", "odometer_km",
           "vendor", "notes", "invoice_url", "invoice_path", "packaged", "period_start", "period_end",
           "gst_amount", "card_payment_ref", "bpay_biller_code", "bpay_ref", "litres", "full_tank", "missed_fill",
           "unit_price", "latitude", "longitude", "place", "wheels", "fuel_type_id", "service_at")

_DEFAULTS = {"fuel_type_id": None, "unit_price": None, "latitude": None, "longitude": None, "place": None, "litres": None, "full_tank": True, "missed_fill": False, "invoice_path": None, "packaged": None, "period_start": None, "period_end": None, "gst_amount": None,
             "card_payment_ref": None, "bpay_biller_code": None, "bpay_ref": None, "wheels": None, "service_at": None}


def mark_missed_fill(conn, car_id, after):
    """A fill-up without litres was recorded at `after`: the next one with litres can't be measured from the one
    before it, which is what missed_fill says."""
    conn.execute(
        "UPDATE garagebooks.expense SET missed_fill = true WHERE id = (SELECT id FROM garagebooks.expense "
        "WHERE car_id = %s AND litres IS NOT NULL AND occurred_at > %s ORDER BY occurred_at, id LIMIT 1)",
        (car_id, after))


def fill_vendor_and_place(conn, expense_id, vendor, place, point=None):
    """Give an expense the vendor and place it has none of: what it has already is kept. Blank values change nothing.
    `point` (latitude, longitude) is the place's, and is saved only with it."""
    return conn.execute(
        "UPDATE garagebooks.expense SET "
        "vendor = CASE WHEN btrim(coalesce(vendor, '')) = '' THEN coalesce(%(vendor)s, vendor) ELSE vendor END, "
        "place = CASE WHEN btrim(coalesce(place, '')) = '' THEN coalesce(%(place)s, place) ELSE place END, "
        "latitude = CASE WHEN btrim(coalesce(place, '')) = '' AND latitude IS NULL THEN %(lat)s::numeric ELSE latitude END, "
        "longitude = CASE WHEN btrim(coalesce(place, '')) = '' AND latitude IS NULL THEN %(lon)s::numeric ELSE longitude END "
        "WHERE id = %(id)s AND ((btrim(coalesce(vendor, '')) = '' AND %(vendor)s::text IS NOT NULL) "
        "OR (btrim(coalesce(place, '')) = '' AND %(place)s::text IS NOT NULL))", {"id": expense_id, "vendor": vendor or None, "place": place or None,
         "lat": point[0] if point else None, "lon": point[1] if point else None}).rowcount


def set_points(conn, expense_ids, latitude, longitude):
    """Put these expenses on the map. One saved with a street address is left alone: that address finds its own
    station. -> how many were set."""
    return conn.execute(
        "UPDATE garagebooks.expense SET latitude = %s, longitude = %s WHERE id = ANY(%s) AND coalesce(place, '') !~ '^\\s*\\d'",
        (latitude, longitude, list(expense_ids))).rowcount


def insert_expense(conn, v):
    expense_id = conn.execute(
        f"INSERT INTO garagebooks.expense ({', '.join(_FIELDS)}) "
        f"VALUES ({', '.join('%(' + f + ')s' for f in _FIELDS)}) RETURNING id",
        {**_DEFAULTS, **v},
    ).fetchone()["id"]
    for ref in (v.get("invoice_url"), v.get("invoice_path")):      # a PDF stored by the app has its hash noted already
        if ref:
            link_file_hash(conn, ref, expense_id)
    return expense_id


def set_expense_charge(conn, expense_id, charge_id):
    """Link an expense to TeslaMate's charge, only if it has no link yet. Nothing else about it changes."""
    conn.execute("UPDATE garagebooks.expense SET teslamate_charge_id = %s WHERE id = %s AND teslamate_charge_id IS NULL",
                 (charge_id, expense_id))


def fuel_preview(conn, v, expense_id=None):
    """What a fill-up would show once saved: its row of garagebooks.fuel_fill (distance since the last fuel-up,
    L/100 km of the tank), worked out by saving it and undoing that. `v` is a parsed expense form; an
    `expense_id` previews an edit of that expense. Litres not yet typed count as 1 so the distance can be shown
    before them (the caller leaves out the figure that needs them). -> the row, or None."""
    with conn.transaction(force_rollback=True):
        args = {**_DEFAULTS, **v, "litres": v.get("litres") or Decimal(1), "id": expense_id}
        if expense_id is None:
            expense_id = conn.execute(
                f"INSERT INTO garagebooks.expense ({', '.join(_FIELDS)}) "
                f"VALUES ({', '.join('%(' + f + ')s' for f in _FIELDS)}) RETURNING id", args).fetchone()["id"]
        elif not update_expense(conn, expense_id, args):
            return None
        return conn.execute("SELECT * FROM garagebooks.fuel_fill WHERE id = %s", (expense_id,)).fetchone()


def learned(conn, after):
    """What the importer trusts: labels confirmed `after`+ times, and for each vendor
    its clear-cut category. -> {"labels": {field: {label}}, "vendors": {vendor: category}}."""
    labels = {}
    for r in conn.execute("SELECT field, label FROM garagebooks.learned_label WHERE hits >= %s", (after,)):
        labels.setdefault(r["field"], set()).add(r["label"])
    vendors, seen = {}, {}
    for r in conn.execute(
            "SELECT l.vendor, c.name, l.hits FROM garagebooks.learned_vendor l "
            "JOIN garagebooks.category c ON c.id = l.category_id WHERE l.hits >= %s "
            "ORDER BY l.vendor, l.hits DESC", (after,)):
        if r["vendor"] not in seen:
            seen[r["vendor"]] = r["hits"]
            vendors[r["vendor"]] = r["name"]
        elif seen[r["vendor"]] == r["hits"]:
            vendors.pop(r["vendor"], None)   # two categories tied: no clear answer
    return {"labels": labels, "vendors": vendors}


def record_label(conn, field, label):
    conn.execute("INSERT INTO garagebooks.learned_label (field, label) VALUES (%s, %s) "
                 "ON CONFLICT (field, label) DO UPDATE SET hits = garagebooks.learned_label.hits + 1",
                 (field, label))


def record_vendor(conn, vendor, category_id):
    conn.execute("INSERT INTO garagebooks.learned_vendor (vendor, category_id) VALUES (%s, %s) "
                 "ON CONFLICT (vendor, category_id) DO UPDATE SET hits = garagebooks.learned_vendor.hits + 1",
                 (vendor, category_id))


def learned_rows(conn):
    return (conn.execute("SELECT field, label, hits FROM garagebooks.learned_label ORDER BY field, label").fetchall(),
            conn.execute("SELECT l.vendor, c.name AS category, l.hits FROM garagebooks.learned_vendor l "
                         "JOIN garagebooks.category c ON c.id = l.category_id ORDER BY l.vendor, c.name").fetchall())


def delete_label(conn, field, label):
    conn.execute("DELETE FROM garagebooks.learned_label WHERE field = %s AND label = %s", (field, label))


def delete_vendor(conn, vendor):
    conn.execute("DELETE FROM garagebooks.learned_vendor WHERE vendor = %s", (vendor,))


def vendor_aliases(conn):
    """Every name and the one it stands for, built-in and the owner's (the owner's wins an alias both have):
    [{alias, vendor, builtin}], by the vendor."""
    return conn.execute(
        "SELECT * FROM (SELECT alias, vendor, false AS builtin FROM garagebooks.vendor_alias UNION ALL "
        "SELECT alias, vendor, true FROM garagebooks.vendor_alias_builtin b "
        "WHERE NOT EXISTS (SELECT 1 FROM garagebooks.vendor_alias a WHERE a.alias = b.alias)) names "
        "ORDER BY lower(vendor), alias").fetchall()


def save_vendor_alias(conn, alias, vendor):
    """The owner's name for `alias` (it wins over a built-in one)."""
    conn.execute("INSERT INTO garagebooks.vendor_alias (alias, vendor) VALUES (%s, %s) "
                 "ON CONFLICT (alias) DO UPDATE SET vendor = EXCLUDED.vendor", (alias, vendor))


def delete_vendor_alias(conn, alias):
    """Remove one of the owner's names (a built-in one is not theirs to remove; it comes back if it was replaced)."""
    conn.execute("DELETE FROM garagebooks.vendor_alias WHERE alias = %s", (alias,))


DUPLICATE_WINDOW_DAYS = 14
# A bill kept for a stretch of time (insurance, registration) is dated when it was issued in one place and when
# it was paid in another, weeks apart, and its amount can shift a little between the two. Those get a longer
# window and a small tolerance; everything else (fuel above all, whose round amounts repeat) keeps the tight one.
PERIOD_DUPLICATE_WINDOW_DAYS = 45
PERIOD_DUPLICATE_TOLERANCE = Decimal("0.01")


def find_duplicates(conn, car_id, occurred_at, amount, window_days=DUPLICATE_WINDOW_DAYS, exclude_id=None):
    """Expenses that look like this one: same car, exactly the same amount, within `window_days`
    either side; or, for a category with a period, within PERIOD_DUPLICATE_WINDOW_DAYS and 1% of the amount
    (the same sign: a refund is not the premium). Closest first, at most five. Category and vendor are shown, not
    required to match: the same bill is often filed under a different category or vendor spelling."""
    return conn.execute(
        f"{_SELECT} WHERE e.car_id = %(car)s "
        "AND ((e.amount = %(amount)s "
        "      AND e.occurred_at BETWEEN %(when)s - make_interval(days => %(days)s) AND %(when)s + make_interval(days => %(days)s)) "
        "  OR (cat.has_period AND sign(e.amount) = sign(%(amount)s::numeric) AND %(amount)s::numeric <> 0 "
        "      AND abs(e.amount - %(amount)s::numeric) <= abs(%(amount)s::numeric) * %(tolerance)s "
        "      AND e.occurred_at BETWEEN %(when)s - make_interval(days => %(period_days)s) "
        "                            AND %(when)s + make_interval(days => %(period_days)s))) "
        "AND (%(skip)s::bigint IS NULL OR e.id <> %(skip)s) "
        "ORDER BY abs(extract(epoch FROM e.occurred_at - %(when)s)), e.id LIMIT 5",
        {"car": car_id, "amount": amount, "when": occurred_at, "days": window_days, "skip": exclude_id,
         "period_days": max(window_days, PERIOD_DUPLICATE_WINDOW_DAYS), "tolerance": PERIOD_DUPLICATE_TOLERANCE}).fetchall()


ATTACH_VENDOR_WINDOW_DAYS = 14


def attach_candidates(conn, car_id, occurred_at, amount, vendor):
    """The saved expenses a file being imported could belong to: its possible duplicates (when its amount is known),
    then those of the same vendor within ATTACH_VENDOR_WINDOW_DAYS (a service report states another amount, or none).
    Charging and fuel are left out of the second: one vendor has many. At most five."""
    found = find_duplicates(conn, car_id, occurred_at, amount) if amount is not None else []
    name = (vendor or "").strip().lower()
    if name:
        found += conn.execute(
            f"{_SELECT} WHERE e.car_id = %(car)s AND cat.kind <> 'energy' AND btrim(e.vendor) <> '' "
            "AND (starts_with(lower(btrim(e.vendor)), %(name)s) OR starts_with(%(name)s, lower(btrim(e.vendor)))) "
            "AND e.occurred_at BETWEEN %(when)s - make_interval(days => %(days)s) AND %(when)s + make_interval(days => %(days)s) "
            "AND e.id <> ALL(%(have)s::bigint[]) "
            "ORDER BY abs(extract(epoch FROM e.occurred_at - %(when)s)), e.id LIMIT 5",
            {"car": car_id, "name": name, "when": occurred_at, "days": ATTACH_VENDOR_WINDOW_DAYS,
             "have": [m["id"] for m in found]}).fetchall()
    return found[:5]


def linkt_vehicles(conn):
    """{Linkt tag or plate: the ids of the cars it has been confirmed to be}."""
    known = {}
    for r in conn.execute("SELECT identifier, car_id FROM garagebooks.linkt_vehicle"):
        known.setdefault(r["identifier"], set()).add(r["car_id"])
    return known


def learn_linkt_vehicle(conn, identifier, car_id, owned_then):
    """Remember that `identifier` was `car_id`. Any other car owned that day (`owned_then`) it was thought to be is
    forgotten, so a correction replaces a mistake; a car it was at another time is kept."""
    conn.execute("DELETE FROM garagebooks.linkt_vehicle WHERE identifier = %s AND car_id = ANY(%s::smallint[]) AND car_id <> %s",
                 (identifier, list(owned_then), car_id))
    conn.execute("INSERT INTO garagebooks.linkt_vehicle (identifier, car_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                 (identifier, car_id))


def odometer_estimate(conn, car_id, when):
    """An estimate (km) for a car TeslaMate doesn't track, from the readings near `when`; None when there is none."""
    return conn.execute("SELECT garagebooks.odometer_estimate(%s, %s) AS km", (car_id, when)).fetchone()["km"]


def gantry_position(conn, gantry):
    """Where a toll gantry is, from any saved toll that has it (`gantry`: how its notes begin, 'Linkt toll: Name').
    -> (latitude, longitude) or None."""
    row = conn.execute(
        "SELECT latitude, longitude FROM garagebooks.expense WHERE latitude IS NOT NULL "
        "AND (notes = %(g)s OR starts_with(notes, %(g)s || '. ')) ORDER BY occurred_at DESC LIMIT 1", {"g": gantry}).fetchone()
    return None if row is None else (row["latitude"], row["longitude"])


def any_tolls(conn):
    """Whether any expense is a toll, which is when the Trips and tolls dashboard has something to show."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM garagebooks.expense e JOIN garagebooks.category c ON c.id = e.category_id "
                        "WHERE lower(c.name) = ANY(%s)) AS yes", (list(linkt.CATEGORY_NAMES),)).fetchone()["yes"]


def fill_saved(conn, v):
    """Give an expense already saved (as expense_exists finds it) the odometer and coordinates it lacks. -> rows changed."""
    return conn.execute(
        "UPDATE garagebooks.expense SET odometer_km = COALESCE(odometer_km, %(odometer_km)s), "
        "latitude = COALESCE(latitude, %(latitude)s), longitude = COALESCE(longitude, %(longitude)s), updated_at = now() "
        "WHERE car_id = %(car_id)s AND category_id = %(category_id)s AND occurred_at = %(occurred_at)s AND amount = %(amount)s "
        "AND ((odometer_km IS NULL AND %(odometer_km)s::numeric IS NOT NULL) "
        "     OR (latitude IS NULL AND %(latitude)s::numeric IS NOT NULL))", v).rowcount


def expense_exists(conn, v):
    """Whether this very expense is saved already: same car, category, moment and amount."""
    return conn.execute("SELECT 1 FROM garagebooks.expense WHERE car_id = %(car_id)s AND category_id = %(category_id)s "
                        "AND occurred_at = %(occurred_at)s AND amount = %(amount)s LIMIT 1", v).fetchone() is not None


def fill_wheels(conn, car_id, expense_id, wheels):
    """Say which wheels on an expense of a per-wheel category that doesn't yet. -> how many changed (0 or 1)."""
    return conn.execute(
        "UPDATE garagebooks.expense e SET wheels = %(wheels)s, updated_at = now() FROM garagebooks.category k "
        "WHERE e.id = %(id)s AND e.car_id = %(car)s AND k.id = e.category_id AND k.per_wheel AND e.wheels IS NULL",
        {"wheels": wheels, "id": expense_id, "car": car_id}).rowcount


def merge_into_expense(conn, car_id, expense_id, odometer_km, vendor="", litres=None, unit_price=None,
                       full_tank=True, missed_fill=False):
    """Add what an import knows to an expense that is already saved, without changing anything it has: the
    odometer reading, the vendor, the litres and the price per litre, each only where it is blank. The fuel
    figures go only on a category that records litres, and "partial" and "missed" only come with the litres
    (they say nothing without them). Its category, amount, date and invoice stay as they are. Returns how many
    expenses changed (0 or 1)."""
    return conn.execute(
        "UPDATE garagebooks.expense e SET odometer_km = COALESCE(e.odometer_km, %(km)s::numeric), "
        "vendor = COALESCE(NULLIF(btrim(e.vendor), ''), NULLIF(%(vendor)s, '')), "
        "litres = COALESCE(e.litres, CASE WHEN k.has_litres THEN %(litres)s::numeric END), "
        "unit_price = COALESCE(e.unit_price, CASE WHEN k.has_litres THEN %(price)s::numeric END), "
        "full_tank = CASE WHEN k.has_litres AND e.litres IS NULL AND %(litres)s::numeric IS NOT NULL "
        "THEN %(full)s ELSE e.full_tank END, "
        "missed_fill = CASE WHEN k.has_litres AND e.litres IS NULL AND %(litres)s::numeric IS NOT NULL "
        "THEN %(missed)s ELSE e.missed_fill END, updated_at = now() "
        "FROM garagebooks.category k WHERE k.id = e.category_id AND e.id = %(id)s AND e.car_id = %(car)s "
        "AND ((e.odometer_km IS NULL AND %(km)s::numeric IS NOT NULL) "
        "OR (COALESCE(btrim(e.vendor), '') = '' AND %(vendor)s <> '') "
        "OR (k.has_litres AND ((e.litres IS NULL AND %(litres)s::numeric IS NOT NULL) "
        "OR (e.unit_price IS NULL AND %(price)s::numeric IS NOT NULL))))",
        {"km": odometer_km, "vendor": vendor, "litres": litres, "price": unit_price, "full": full_tank,
         "missed": missed_fill, "id": expense_id, "car": car_id}).rowcount


def attach_invoice(conn, car_id, expense_id, ref_field, ref, odometer_km=None, vendor=""):
    """Put an invoice file on an expense that is already saved and has none. It never replaces an invoice,
    and changes nothing else except a blank odometer and a blank vendor, which it fills. `ref_field` is
    'invoice_url' or 'invoice_path'. Returns how many expenses changed (0 or 1)."""
    if ref_field not in ("invoice_url", "invoice_path"):
        raise ValueError(ref_field)
    return conn.execute(
        f"UPDATE garagebooks.expense SET {ref_field} = %(ref)s, odometer_km = COALESCE(odometer_km, %(km)s), "
        "vendor = COALESCE(NULLIF(btrim(vendor), ''), NULLIF(%(vendor)s, '')), updated_at = now() "
        "WHERE id = %(id)s AND car_id = %(car)s AND invoice_url IS NULL AND invoice_path IS NULL",
        {"ref": ref, "km": odometer_km, "vendor": vendor, "id": expense_id, "car": car_id}).rowcount


def known_invoices(conn, refs):
    """Which of these invoices an expense already has: links, or paths in the folder on the server
    (a path starts with '/', a link with https://, so one can't be taken for the other)."""
    if not refs:
        return set()
    rows = conn.execute("SELECT invoice_url AS ref FROM garagebooks.expense WHERE invoice_url = ANY(%(refs)s) "
                        "UNION SELECT invoice_path FROM garagebooks.expense WHERE invoice_path = ANY(%(refs)s) "
                        # An email whose PDF was copied into the car's storage: its expense links the copy.
                        "UNION SELECT ref FROM garagebooks.mail_import WHERE ref = ANY(%(refs)s) "
                        "UNION SELECT invoice_url FROM garagebooks.expense_document WHERE invoice_url = ANY(%(refs)s) "
                        "UNION SELECT invoice_path FROM garagebooks.expense_document WHERE invoice_path = ANY(%(refs)s) "
                        # A lease form or agreement kept with a lease.
                        "UNION SELECT form_url FROM garagebooks.lease WHERE form_url = ANY(%(refs)s) "
                        "UNION SELECT form_path FROM garagebooks.lease WHERE form_path = ANY(%(refs)s) "
                        "UNION SELECT agreement_url FROM garagebooks.lease WHERE agreement_url = ANY(%(refs)s) "
                        "UNION SELECT agreement_path FROM garagebooks.lease WHERE agreement_path = ANY(%(refs)s)",
                        {"refs": list(refs)}).fetchall()
    return {r["ref"] for r in rows}


def add_document(conn, expense_id, name, ref_field, ref):
    """Attach a PDF to an expense. `ref_field` is 'invoice_url' or 'invoice_path'; one already attached is left alone."""
    column = "invoice_path" if ref_field == "invoice_path" else "invoice_url"
    conn.execute(f"INSERT INTO garagebooks.expense_document (expense_id, name, {column}) VALUES (%s, %s, %s) "
                 "ON CONFLICT DO NOTHING", (expense_id, name[:300], ref))


def documents(conn, expense_id):
    return conn.execute("SELECT id, name, invoice_url, invoice_path FROM garagebooks.expense_document "
                        "WHERE expense_id = %s ORDER BY id", (expense_id,)).fetchall()


def get_document(conn, document_id):
    return conn.execute("SELECT id, expense_id, name, invoice_url, invoice_path FROM garagebooks.expense_document "
                        "WHERE id = %s", (document_id,)).fetchone()


def delete_document(conn, expense_id, document_id):
    return conn.execute("DELETE FROM garagebooks.expense_document WHERE id = %s AND expense_id = %s",
                        (document_id, expense_id)).rowcount == 1


def skipped_import_urls(conn, car_id):
    return {r["url"] for r in conn.execute("SELECT url FROM garagebooks.import_skip WHERE car_id = %s", (car_id,))}


def skip_imports(conn, car_id, urls):
    for url in urls:
        conn.execute("INSERT INTO garagebooks.import_skip (car_id, url) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                     (car_id, url))


MAX_READ_REF = 4000       # what garagebooks.import_read.ref allows
MAX_READ_TEXT = 1_000_000


def remembered_read(conn, ref, version, size):
    """What the import read of this file or email before: {text, email}, or None when it never has, read it with an
    older method (`version`), or the file's size has changed since (an unknown size, None, matches any). An email's `received` is a datetime again."""
    row = conn.execute("SELECT text, email FROM garagebooks.import_read WHERE ref = %s AND version = %s "
                       "AND (%s::bigint IS NULL OR size IS NULL OR size = %s)", (ref, version, size, size)).fetchone()
    if row is None:
        return None
    email = row["email"]
    if email is not None and email.get("received"):
        email = {**email, "received": datetime.fromisoformat(email["received"])}
    return {"text": row["text"], "email": email}


def remember_read(conn, ref, version, size, text, email=None):
    """Keep what was read of a file or email, replacing an older reading of it. Nothing is kept when no text was read
    (OCR may not be installed yet), or the file is too big a text for the table."""
    if not text.strip() or len(text) > MAX_READ_TEXT or "\x00" in text or "\x00" in str(email):
        return
    kept = None if email is None else {**email, "received": email["received"].isoformat() if email.get("received") else None}
    conn.execute("INSERT INTO garagebooks.import_read (ref, version, size, text, email) VALUES (%s, %s, %s, %s, %s) "
                 "ON CONFLICT (ref) DO UPDATE SET version = EXCLUDED.version, size = EXCLUDED.size, "
                 "text = EXCLUDED.text, email = EXCLUDED.email, read_at = now()",
                 (ref, version, size, text, None if kept is None else Jsonb(kept)))


def file_digest(pdf):
    """The hash a PDF is known by: SHA-384, as hex."""
    return hashlib.sha384(pdf).hexdigest()


def record_file_hash(conn, ref, sha384):
    """Note the hash of the PDF at `ref`. A file whose bytes have changed since forgets the expense it was linked to."""
    if not ref or len(ref) > MAX_READ_REF:
        return
    conn.execute("INSERT INTO garagebooks.file_hash (ref, sha384) VALUES (%s, %s) ON CONFLICT (ref) DO UPDATE SET "
                 "expense_id = CASE WHEN file_hash.sha384 = EXCLUDED.sha384 THEN file_hash.expense_id END, "
                 "sha384 = EXCLUDED.sha384, read_at = now()", (ref, sha384))


def file_hash(conn, ref):
    row = conn.execute("SELECT sha384 FROM garagebooks.file_hash WHERE ref = %s", (ref,)).fetchone()
    return row["sha384"] if row else None


def link_file_hash(conn, ref, expense_id):
    """The PDF at `ref` now belongs to this expense (a file never read has no hash to link: nothing happens)."""
    conn.execute("UPDATE garagebooks.file_hash SET expense_id = %s WHERE ref = %s", (expense_id, ref))


def expense_with_file(conn, car_id, sha384, ref):
    """The car's expense that an identical PDF (same bytes) went to, other than the file at `ref` itself: its row, or None."""
    return conn.execute(
        f"{_SELECT} WHERE e.id = (SELECT h.expense_id FROM garagebooks.file_hash h "
        "JOIN garagebooks.expense x ON x.id = h.expense_id WHERE h.sha384 = %s AND h.ref <> %s AND x.car_id = %s "
        "ORDER BY h.read_at LIMIT 1)", (sha384, ref, car_id)).fetchone()


def clear_skipped_imports(conn, car_id):
    conn.execute("DELETE FROM garagebooks.import_skip WHERE car_id = %s", (car_id,))


def update_expense(conn, expense_id, v):
    sets = ", ".join(f"{f} = %({f})s" for f in _FIELDS)
    cur = conn.execute(
        f"UPDATE garagebooks.expense SET {sets}, updated_at = now() WHERE id = %(id)s",
        {**_DEFAULTS, **v, "id": expense_id},
    )
    return cur.rowcount == 1


def delete_expense(conn, expense_id):
    return conn.execute("DELETE FROM garagebooks.expense WHERE id = %s", (expense_id,)).rowcount == 1


# ---- invoice storage -----------------------------------------------------------

def car_folders(conn):
    """-> {car_id: {folder_id, folder_path, backend}}. backend is 'onedrive' or 'local'."""
    return {r["car_id"]: r for r in
            conn.execute("SELECT car_id, folder_id, folder_path, backend FROM garagebooks.car_folder")}


def set_car_folder(conn, car_id, folder_id, folder_path, backend="onedrive"):
    """A car has one folder: choosing one in the other storage replaces it."""
    conn.execute(
        "INSERT INTO garagebooks.car_folder (car_id, folder_id, folder_path, backend) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (car_id) DO UPDATE SET folder_id = EXCLUDED.folder_id, "
        "folder_path = EXCLUDED.folder_path, backend = EXCLUDED.backend",
        (car_id, folder_id, folder_path, backend))


def clear_car_folder(conn, car_id, backend):
    conn.execute("DELETE FROM garagebooks.car_folder WHERE car_id = %s AND backend = %s", (car_id, backend))


def onedrive_account(conn, lock=False):
    """The single sign-in row, or None. lock=True holds it until commit, so two
    uploads at once can't both spend the same (single-use) refresh token."""
    return conn.execute(
        "SELECT * FROM garagebooks.onedrive_account" + (" FOR UPDATE" if lock else "")
    ).fetchone()


def set_onedrive_signed_in(conn, usable):
    """Tell the dashboard whether OneDrive invoices can open through the app. A trigger follows the saved sign-in; this
    is for the start, to switch it off when the app has no key to use the sign-in with."""
    conn.execute("UPDATE garagebooks.setting SET onedrive_signed_in = %s WHERE id = 1 AND onedrive_signed_in IS DISTINCT FROM %s",
                 (usable, usable))


def save_onedrive_account(conn, **fields):
    """Upsert the given columns of the sign-in row."""
    cols = ", ".join(fields)
    vals = ", ".join(f"%({f})s" for f in fields)
    sets = ", ".join(f"{f} = EXCLUDED.{f}" for f in fields)
    conn.execute(
        f"INSERT INTO garagebooks.onedrive_account (id, {cols}) VALUES (true, {vals}) "
        f"ON CONFLICT (id) DO UPDATE SET {sets}, updated_at = now()",
        fields)



def tesla_account(conn, lock=False):
    """The single Tesla sign-in row, or None. lock=True holds it until commit: Tesla's refresh tokens are single use."""
    return conn.execute("SELECT * FROM garagebooks.tesla_account" + (" FOR UPDATE" if lock else "")).fetchone()


def save_tesla_account(conn, **fields):
    """Upsert the given columns of the Tesla sign-in row."""
    cols = ", ".join(fields)
    vals = ", ".join(f"%({f})s" for f in fields)
    sets = ", ".join(f"{f} = EXCLUDED.{f}" for f in fields)
    conn.execute(f"INSERT INTO garagebooks.tesla_account (id, {cols}) VALUES (true, {vals}) "
                 f"ON CONFLICT (id) DO UPDATE SET {sets}, updated_at = now()", fields)


def note_signin_lost(conn, mail=False, send=False):
    """Microsoft refused the saved sign-in (the mailbox's, with mail=True): remember when it was first
    noticed (the notifications job tells the owner once). Cleared by connecting again, new credentials,
    disconnecting or a refresh that works."""
    p = "send_" if send else "mail_" if mail else ""
    conn.execute(f"UPDATE garagebooks.onedrive_account SET {p}signin_lost_at = COALESCE({p}signin_lost_at, now()), "
                 f"{p}signin_checked_at = now() WHERE {p}refresh_token IS NOT NULL")


# ---- invoices by email -----------------------------------------------------------

def car_mail_folders(conn):
    """-> {car_id: {folder_id, folder_path, waiting, newest_at, checked_at}}."""
    return {r["car_id"]: r for r in conn.execute("SELECT * FROM garagebooks.car_mail_folder")}


def set_car_mail_folder(conn, car_id, folder_id, folder_path):
    """A new folder starts with nothing counted: the mail job counts it on its next run."""
    conn.execute(
        "INSERT INTO garagebooks.car_mail_folder (car_id, folder_id, folder_path) VALUES (%s, %s, %s) "
        "ON CONFLICT (car_id) DO UPDATE SET folder_id = EXCLUDED.folder_id, folder_path = EXCLUDED.folder_path, "
        "waiting = NULL, newest_at = NULL, checked_at = NULL", (car_id, folder_id, folder_path))


def clear_car_mail_folder(conn, car_id):
    conn.execute("DELETE FROM garagebooks.car_mail_folder WHERE car_id = %s", (car_id,))


def note_mail_waiting(conn, car_id, waiting, newest_at):
    conn.execute("UPDATE garagebooks.car_mail_folder SET waiting = %s, newest_at = %s, checked_at = now() "
                 "WHERE car_id = %s", (waiting, newest_at, car_id))


def found_invoice(conn, found_id):
    """A new invoice a scheduled scan found (invoicewatch), or None."""
    return conn.execute("SELECT * FROM garagebooks.found_invoice WHERE id = %s", (found_id,)).fetchone()


def record_mail_import(conn, car_id, ref, expense_id):
    conn.execute("INSERT INTO garagebooks.mail_import (ref, car_id, expense_id) VALUES (%s, %s, %s) "
                 "ON CONFLICT (ref) DO NOTHING", (ref, car_id, expense_id))


# ---- leases (roadmap L1) -------------------------------------------------------------

LEASE_FIELDS = ("package_name", "financier", "start_date", "end_date", "refinance_date", "term_months",
                "pay_frequency", "pretax_payment", "posttax_payment", "admin_fee", "car_cost",
                "residual_amount", "residual_percent", "fbt_base_value", "fbt_method", "statutory_percent",
                "ev_exempt", "tax_treatment", "tax_treatment_note", "estimated_km_per_year",
                "rego_expiry", "rego_renewed_by_provider", "associate_lease", "first_lease", "depreciation_value",
                "form_url", "form_path", "agreement_url", "agreement_path")


def car_leases(conn, car_id):
    """Every lease of a car, newest first. A row per lease with all its columns."""
    return conn.execute("SELECT * FROM garagebooks.lease WHERE car_id = %s ORDER BY start_date DESC, id DESC",
                        (car_id,)).fetchall()


def set_lease_document(conn, car_id, lease_id, doc, ref_field, ref):
    """Keep a file already in the car's storage as a lease's form or agreement (`doc`). Nothing about the
    file changes. Replaces a link of the other kind. False when there is no such lease for the car."""
    if doc not in ("form", "agreement"):
        raise ValueError(doc)
    url, path = (ref, None) if ref_field == "invoice_url" else (None, ref)
    done = conn.execute(f"UPDATE garagebooks.lease SET {doc}_url = %s, {doc}_path = %s WHERE id = %s AND car_id = %s",
                        (url, path, lease_id, car_id))
    return done.rowcount == 1


def get_lease(conn, lease_id, car_id=None):
    """One lease, or None. With `car_id`, only if it is that car's."""
    return conn.execute("SELECT * FROM garagebooks.lease WHERE id = %s AND (%s::smallint IS NULL OR car_id = %s)",
                        (lease_id, car_id, car_id)).fetchone()


def current_lease(conn, car_id, on):
    """The lease that covers the date `on` (both ends included), else the next one to start, else
    None. At most one lease of a car covers a day: the app refuses overlapping ranges."""
    return conn.execute(
        "SELECT * FROM garagebooks.lease WHERE car_id = %(car)s AND end_date >= %(on)s "
        "ORDER BY start_date LIMIT 1", {"car": car_id, "on": on}).fetchone()


def any_estimated_km(conn):
    """Whether any lease has an estimated km per year: only then does the dashboard have a kilometre pace to show."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM garagebooks.lease WHERE estimated_km_per_year IS NOT NULL) AS found").fetchone()["found"]


def lease_budgets(conn, lease_id):
    """Every yearly budget of a lease: rows of pool, yearly_amount, effective_from (earliest first).
    A later re-budget is another row for the pool; lease.budget_on() picks the one in force on a date."""
    return conn.execute("SELECT pool, yearly_amount, effective_from FROM garagebooks.lease_budget "
                        "WHERE lease_id = %s ORDER BY effective_from, pool", (lease_id,)).fetchall()


def overlapping_lease(conn, car_id, start, end, exclude_id=None):
    """A lease of this car whose dates share a day with start..end, or None."""
    return conn.execute(
        "SELECT * FROM garagebooks.lease WHERE car_id = %(car)s AND start_date <= %(end)s AND end_date >= %(start)s "
        "AND (%(skip)s::integer IS NULL OR id <> %(skip)s) ORDER BY start_date LIMIT 1",
        {"car": car_id, "start": start, "end": end, "skip": exclude_id}).fetchone()


def _save_budgets(conn, lease_id, start, budgets):
    for pool, amount in budgets.items():
        conn.execute("INSERT INTO garagebooks.lease_budget (lease_id, pool, yearly_amount, effective_from) "
                     "VALUES (%s, %s, %s, %s)", (lease_id, pool, amount, start))


def add_lease(conn, car_id, v):
    """Add a lease with its first budgets (effective from its start). Returns its id, or None when its dates
    overlap another lease of the car (checked while the car's row is held, so two at once can't both pass)."""
    conn.execute("SELECT id FROM garagebooks.car WHERE id = %s FOR UPDATE", (car_id,))
    if overlapping_lease(conn, car_id, v["start_date"], v["end_date"]):
        return None
    cols = ", ".join(LEASE_FIELDS)
    marks = ", ".join(f"%({f})s" for f in LEASE_FIELDS)
    lease_id = conn.execute(f"INSERT INTO garagebooks.lease (car_id, {cols}) VALUES (%(car_id)s, {marks}) RETURNING id",
                            {**v, "car_id": car_id}).fetchone()["id"]
    _save_budgets(conn, lease_id, v["start_date"], v["budgets"] or {})
    return lease_id


def update_lease(conn, car_id, lease_id, v):
    """Change a lease and its first budgets (the rows effective from its start; a later re-budget stays).
    Returns "missing" (no such lease for this car), "overlap" or "ok"."""
    conn.execute("SELECT id FROM garagebooks.car WHERE id = %s FOR UPDATE", (car_id,))
    old = get_lease(conn, lease_id, car_id)
    if old is None:
        return "missing"
    if overlapping_lease(conn, car_id, v["start_date"], v["end_date"], exclude_id=lease_id):
        return "overlap"
    sets = ", ".join(f"{f} = %({f})s" for f in LEASE_FIELDS)
    conn.execute(f"UPDATE garagebooks.lease SET {sets} WHERE id = %(id)s", {**v, "id": lease_id})
    if v["budgets"] is None:      # lease budgets are turned off: the first set is kept, and follows the start date
        conn.execute("UPDATE garagebooks.lease_budget SET effective_from = %s WHERE lease_id = %s AND effective_from = %s",
                     (v["start_date"], lease_id, old["start_date"]))
        return "ok"
    conn.execute("DELETE FROM garagebooks.lease_budget WHERE lease_id = %s AND effective_from = %s",
                 (lease_id, old["start_date"]))
    _save_budgets(conn, lease_id, v["start_date"], v["budgets"])
    return "ok"


def associate_leases(conn):
    """Every associate lease with its car's name, by car and start date: what a setup fee can be linked to."""
    return conn.execute("SELECT l.id, l.car_id, c.name AS car_name, l.start_date, l.end_date, l.package_name, l.associate_lease "
                        "FROM garagebooks.lease l JOIN garagebooks.car c ON c.id = l.car_id WHERE l.associate_lease "
                        "ORDER BY c.name, l.start_date").fetchall()


def setup_fees(conn):
    """Every setup fee, newest first, each with `lease_ids` (the leases it is linked to)."""
    fees = conn.execute("SELECT * FROM garagebooks.setup_fee ORDER BY fee_date DESC, id DESC").fetchall()
    links = {}
    for row in conn.execute("SELECT setup_fee_id, lease_id FROM garagebooks.setup_fee_lease ORDER BY lease_id"):
        links.setdefault(row["setup_fee_id"], []).append(row["lease_id"])
    return [{**fee, "lease_ids": links.get(fee["id"], [])} for fee in fees]


def save_setup_fee(conn, fee_id, v):
    """Add (fee_id None) or change a setup fee and the leases it is linked to. -> its id, or None if there is no such fee."""
    if fee_id is None:
        fee_id = conn.execute("INSERT INTO garagebooks.setup_fee (fee_date, amount, note) VALUES (%s, %s, %s) RETURNING id",
                              (v["fee_date"], v["amount"], v["note"])).fetchone()["id"]
    elif not conn.execute("UPDATE garagebooks.setup_fee SET fee_date = %s, amount = %s, note = %s WHERE id = %s",
                          (v["fee_date"], v["amount"], v["note"], fee_id)).rowcount:
        return None
    conn.execute("DELETE FROM garagebooks.setup_fee_lease WHERE setup_fee_id = %s", (fee_id,))
    for lease_id in v["lease_ids"]:
        conn.execute("INSERT INTO garagebooks.setup_fee_lease (setup_fee_id, lease_id) VALUES (%s, %s)", (fee_id, lease_id))
    return fee_id


def set_setup_fee_invoice(conn, fee_id, ref_field, ref):
    """Keep a file already in storage (or just uploaded) as a setup fee's invoice. Nothing about the file changes.
    False when there is no such fee."""
    url, path = (ref, None) if ref_field == "invoice_url" else (None, ref)
    return conn.execute("UPDATE garagebooks.setup_fee SET invoice_url = %s, invoice_path = %s WHERE id = %s",
                        (url, path, fee_id)).rowcount == 1


def delete_setup_fee(conn, fee_id):
    return conn.execute("DELETE FROM garagebooks.setup_fee WHERE id = %s", (fee_id,)).rowcount == 1


def set_lease_depreciation(conn, lease_id, income_year, amount, note):
    """The depreciation your tax return shows for a lease's income year, in place of the calculated one.
    A blank amount (None) takes it away."""
    if amount is None:
        conn.execute("DELETE FROM garagebooks.lease_depreciation WHERE lease_id = %s AND income_year = %s",
                     (lease_id, income_year))
        return
    conn.execute("INSERT INTO garagebooks.lease_depreciation (lease_id, income_year, amount, note) VALUES (%s, %s, %s, %s) "
                 "ON CONFLICT (lease_id, income_year) DO UPDATE SET amount = EXCLUDED.amount, note = EXCLUDED.note",
                 (lease_id, income_year, amount, note))


def save_deductions(conn, rows, since):
    """Keep what the provider took for the leases (claims.clean_deduction rows) from `since`, in place of what was
    kept from then. Only the rows the yearly figures read are kept. Nothing to keep leaves what was there."""
    keep = [r for r in rows if (r["code"] == "ADMIN FEE" and r["car_id"] is None)
            or (r["car_id"] is not None and (r["code"] == "CONTRIBGST" or (r["code"] == "LEASE" and r["tax"])))]
    if not keep:
        return
    conn.execute("DELETE FROM garagebooks.provider_deduction WHERE %s::date IS NULL OR day >= %s", (since, since))
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO garagebooks.provider_deduction (car_id, day, code, tax, amount) VALUES (%s, %s, %s, %s, %s)",
                        [(r["car_id"], r["day"], r["code"], r["tax"], r["amount"]) for r in keep
                         if since is None or r["day"] >= since])


def deductions_since(conn, sync_since):
    """Where a sync should read deductions from: the first lease's start while none are kept, else the sync's own
    date. None with no lease: nothing to read."""
    start = conn.execute("SELECT min(start_date) AS d FROM garagebooks.lease").fetchone()["d"]
    if start is None:
        return None
    if sync_since is None or not conn.execute("SELECT 1 FROM garagebooks.provider_deduction LIMIT 1").fetchone():
        return start
    return max(sync_since, start)


def apply_budgets(conn, rows, today):
    """Keep each car's current lease up with the provider's budgets (claims.clean_budget rows). A budget that
    differs from the one in force is a new row from today, so what stood before is kept; a pool with none yet
    takes it from the start of the provider's budget year (or of the lease, if later). A car with no lease today
    is left alone."""
    for r in rows:
        held = conn.execute("SELECT id, start_date FROM garagebooks.lease WHERE car_id = %s AND %s BETWEEN start_date AND end_date "
                            "ORDER BY start_date DESC LIMIT 1", (r["car_id"], today)).fetchone()
        if held is None:
            continue
        budgets = lease_budgets(conn, held["id"])
        if lease.budget_on(budgets, r["pool"], today) == r["amount"]:
            continue
        since = today
        if not any(b["pool"] == r["pool"] for b in budgets):
            since = min(max(r["year_start"] or today, held["start_date"]), today)
        conn.execute("INSERT INTO garagebooks.lease_budget (lease_id, pool, yearly_amount, effective_from) VALUES (%s, %s, %s, %s) "
                     "ON CONFLICT (lease_id, pool, effective_from) DO UPDATE SET yearly_amount = EXCLUDED.yearly_amount",
                     (held["id"], r["pool"], r["amount"], since))


def delete_lease(conn, car_id, lease_id):
    return conn.execute("DELETE FROM garagebooks.lease WHERE id = %s AND car_id = %s", (lease_id, car_id)).rowcount == 1


# ---- the FBT year report (roadmap L2) ---------------------------------------------------

def fbt_costs(conn, car_id, year, tz):
    """A car's expenses in one FBT year, by category: rows of category, kind, budget_pool, total and count.
    The year is decided by each expense's date in time zone `tz`, through garagebooks.fbt_year()."""
    return conn.execute(
        "SELECT c.name AS category, c.kind, c.budget_pool, c.sort_order, SUM(e.amount) AS total, count(*) AS n "
        "FROM garagebooks.expense e JOIN garagebooks.category c ON c.id = e.category_id "
        "WHERE e.car_id = %(car)s AND garagebooks.fbt_year((e.occurred_at AT TIME ZONE %(tz)s)::date) = %(year)s "
        "GROUP BY c.id ORDER BY c.sort_order, c.name", {"car": car_id, "year": year, "tz": tz}).fetchall()


def fbt_years_with_expenses(conn, car_id, tz):
    """The FBT years (the year each starts in) in which this car has an expense, oldest first."""
    return [r["y"] for r in conn.execute(
        "SELECT DISTINCT garagebooks.fbt_year((occurred_at AT TIME ZONE %(tz)s)::date) AS y "
        "FROM garagebooks.expense WHERE car_id = %(car)s ORDER BY 1", {"car": car_id, "tz": tz}).fetchall()]


# ---- infotainment map updates ---------------------------------------------------------

def map_cars(conn):
    """The unsold cars with a VIN, and how their map check stands."""
    return conn.execute("SELECT id, name, vin, map_check, map_checked_at, map_result, map_details FROM garagebooks.car "
                        "WHERE vin IS NOT NULL AND sold_at IS NULL ORDER BY id").fetchall()


def set_map_check(conn, car_id, on):
    conn.execute("UPDATE garagebooks.car SET map_check = %s WHERE id = %s", (on, car_id))


def map_seen(conn, car_id):
    """The map releases already told of, with the car locked until commit."""
    return set(conn.execute("SELECT map_seen FROM garagebooks.car WHERE id = %s FOR UPDATE", (car_id,)).fetchone()["map_seen"])


def note_map_check(conn, car_id, result, new_releases):
    conn.execute("UPDATE garagebooks.car SET map_checked_at = now(), map_result = %s, map_seen = map_seen || %s::text[] "
                 "WHERE id = %s", (result, new_releases, car_id))


def keep_map_details(conn, car_id, details):
    conn.execute("UPDATE garagebooks.car SET map_details = %s WHERE id = %s", (Jsonb(details), car_id))


def claim_map_download(conn, file):
    """Mark a download as running, unless one of that file already is (and has been heard from lately)."""
    return conn.execute(
        "INSERT INTO garagebooks.map_download (file, state) VALUES (%s, 'running') ON CONFLICT (file) DO UPDATE "
        "SET state = 'running', message = NULL, updated_at = now() WHERE map_download.state <> 'running' "
        "OR map_download.updated_at < now() - interval '3 minutes' RETURNING file", (file,)).fetchone() is not None


def note_map_download(conn, file, state, done=None, total=None, message=None):
    conn.execute("UPDATE garagebooks.map_download SET state = %s, done_bytes = COALESCE(%s, done_bytes), "
                 "total_bytes = COALESCE(%s, total_bytes), message = %s, updated_at = now() WHERE file = %s",
                 (state, done, total, message, file))


def map_downloads(conn):
    return {r["file"]: r for r in conn.execute(
        "SELECT *, state = 'running' AND updated_at < now() - interval '3 minutes' AS stalled "
        "FROM garagebooks.map_download").fetchall()}


# ---- reminders (roadmap item 4) --------------------------------------------------------

REMINDER_FIELDS = ("car_id", "title", "category_id", "service_item_id", "due_date", "due_km", "lead_days", "lead_km",
                   "every_months", "every_km", "notes")


def open_reminders(conn, car_id=None):
    """Every open reminder, stored and derived from a lease (see the reminder_due view), with the car's
    name, the category's name and, for a stored one, its notes and recurrence. Not sorted."""
    return conn.execute(
        "SELECT d.*, c.name AS car_name, cat.name AS category, si.name AS service_item, r.notes, r.every_months, "
        "       r.every_km, r.edited_at, NULL::timestamptz AS resolved_at "
        "FROM garagebooks.reminder_due d JOIN garagebooks.car c ON c.id = d.car_id "
        "LEFT JOIN garagebooks.category cat ON cat.id = d.category_id "
        "LEFT JOIN garagebooks.service_item si ON si.id = d.service_item_id "
        "LEFT JOIN garagebooks.reminder r ON r.id = d.reminder_id "
        "WHERE (%(car)s::bigint IS NULL OR d.car_id = %(car)s)", {"car": car_id}).fetchall()


def get_reminder(conn, reminder_id, lock=False):
    """One stored reminder, or None. lock=True holds it until commit, so two resolutions at once can't both succeed."""
    return conn.execute("SELECT * FROM garagebooks.reminder WHERE id = %s" + (" FOR UPDATE" if lock else ""),
                        (reminder_id,)).fetchone()


def add_reminder(conn, v):
    """Add a reminder. `v` has the REMINDER_FIELDS (and optionally previous_id). Returns its id."""
    cols = REMINDER_FIELDS + ("previous_id",)
    return conn.execute(
        f"INSERT INTO garagebooks.reminder ({', '.join(cols)}) VALUES ({', '.join('%(' + c + ')s' for c in cols)}) RETURNING id",
        {"previous_id": None, **v}).fetchone()["id"]


def update_reminder(conn, reminder_id, v):
    """Change an open reminder (its car stays). False if there is none."""
    sets = ", ".join(f"{f} = %({f})s" for f in REMINDER_FIELDS if f != "car_id")
    return conn.execute(f"UPDATE garagebooks.reminder SET {sets}, edited_at = now() "
                        "WHERE id = %(id)s AND resolved_at IS NULL", {**v, "id": reminder_id}).rowcount == 1


def delete_reminder(conn, reminder_id):
    """Delete a reminder that is still open: a resolved one is kept. False if there is none."""
    return conn.execute("DELETE FROM garagebooks.reminder WHERE id = %s AND resolved_at IS NULL",
                        (reminder_id,)).rowcount == 1


def mark_resolved(conn, reminder_id, resolved_at, expense_id, km):
    conn.execute("UPDATE garagebooks.reminder SET resolved_at = %s, resolved_expense_id = %s, resolved_km = %s WHERE id = %s",
                 (resolved_at, expense_id, km, reminder_id))


def mark_open(conn, reminder_id):
    conn.execute("UPDATE garagebooks.reminder SET resolved_at = NULL, resolved_expense_id = NULL, resolved_km = NULL "
                 "WHERE id = %s", (reminder_id,))


def following_reminder(conn, reminder_id):
    """The reminder created when this one was resolved, or None."""
    return conn.execute("SELECT * FROM garagebooks.reminder WHERE previous_id = %s ORDER BY id LIMIT 1",
                        (reminder_id,)).fetchone()


_RESOLVED = (
    "SELECT r.id, r.previous_id, r.title, r.car_id, c.name AS car_name, r.resolved_at, r.resolved_km, r.resolved_expense_id, "
    "       e.occurred_at AS expense_at, e.vendor, e.amount, cat.name AS expense_category "
    "FROM garagebooks.reminder r JOIN garagebooks.car c ON c.id = r.car_id "
    "LEFT JOIN garagebooks.expense e ON e.id = r.resolved_expense_id "
    "LEFT JOIN garagebooks.category cat ON cat.id = e.category_id "
    "WHERE r.resolved_at IS NOT NULL ORDER BY r.resolved_at DESC, r.id DESC")


def resolved_reminders(conn, limit=None, offset=0):
    """-> (rows, total): resolved reminders, newest resolution first, with the expense that did the job.
    With no limit, every one."""
    rows = conn.execute(f"{_RESOLVED} LIMIT %s OFFSET %s", (limit, offset)).fetchall()
    total = conn.execute("SELECT count(*) AS n FROM garagebooks.reminder WHERE resolved_at IS NOT NULL").fetchone()["n"]
    return rows, total


def previous_reminder_ids(conn):
    """{reminder id: the id of the one it followed}, for every reminder that followed one."""
    return {r["id"]: r["previous_id"] for r in conn.execute(
        "SELECT id, previous_id FROM garagebooks.reminder WHERE previous_id IS NOT NULL").fetchall()}


def stored_open_reminders(conn, car_id):
    """A car's open reminders that can be resolved (not the ones derived from its lease)."""
    return conn.execute("SELECT r.id, r.title, r.category_id, r.service_item_id, r.due_date, r.due_km FROM garagebooks.reminder r "
                        "WHERE r.car_id = %s AND r.resolved_at IS NULL ORDER BY r.due_date NULLS LAST, r.id",
                        (car_id,)).fetchall()


# The latest time an expense's work was done, and the odometer then: the later of its own (the service time, else the
# invoice's) and its further visits'.
_LATEST_SERVICE = ("(SELECT at, km FROM (SELECT COALESCE(e.service_at, e.occurred_at) AS at, e.odometer_km AS km "
                   "UNION ALL SELECT v.service_at, v.odometer_km FROM garagebooks.expense_service_visit v "
                   "WHERE v.expense_id = e.id) x ORDER BY at DESC LIMIT 1)")


def done_expenses(conn, car_id, category_id=None, service_item_id=None, limit=None):
    """A car's expenses for what a reminder is about, newest first: those with the service item ticked, else those in
    the category, else none. With the columns a resolved reminder has, so the two can be listed together.
    It was done when its work last was (`resolved_at`, with the odometer then): its service time or a later visit,
    else when it was invoiced."""
    if service_item_id is not None:
        about, value = "EXISTS (SELECT 1 FROM garagebooks.expense_service_item s WHERE s.expense_id = e.id AND s.item_id = %s)", service_item_id
    elif category_id is not None:
        about, value = "e.category_id = %s", category_id
    else:
        return []
    return conn.execute(
        "SELECT e.id, e.occurred_at, d.km AS odometer_km, d.at AS resolved_at, d.km AS resolved_km, "
        "       e.id AS resolved_expense_id, e.occurred_at AS expense_at, e.vendor, e.amount, cat.name AS expense_category "
        "FROM garagebooks.expense e JOIN garagebooks.category cat ON cat.id = e.category_id "
        f"CROSS JOIN LATERAL {_LATEST_SERVICE} d "
        f"WHERE e.car_id = %s AND {about} ORDER BY d.at DESC, e.id DESC LIMIT %s", (car_id, value, limit)).fetchall()


def last_done(conn, car_id, category_id=None, service_item_id=None):
    """The latest of done_expenses, or None."""
    return next(iter(done_expenses(conn, car_id, category_id, service_item_id, limit=1)), None)


def wheel_last_done(conn, car_id, category_id=None, service_item_id=None):
    """-> {wheel: (when, odometer km)}: when each wheel (FL, FR, RL, RR) of a car was last done for a per-wheel item
    (else category), by an expense's own wheels at its service time (else invoice time) or by a further visit's.
    A wheel never done is left out; with neither item nor category, {}."""
    if service_item_id is not None:
        own = ("SELECT unnest(l.wheels) AS w, COALESCE(e.service_at, e.occurred_at) AS at, e.odometer_km AS km "
               "FROM garagebooks.expense e JOIN garagebooks.expense_service_item l ON l.expense_id = e.id AND l.item_id = %(subject)s "
               "WHERE e.car_id = %(car)s")
        later = ("SELECT unnest(v.wheels), v.service_at, v.odometer_km FROM garagebooks.expense_service_visit v "
                 "JOIN garagebooks.expense e ON e.id = v.expense_id "
                 "JOIN garagebooks.expense_service_item l ON l.expense_id = e.id AND l.item_id = %(subject)s WHERE e.car_id = %(car)s")
    elif category_id is not None:
        own = ("SELECT unnest(e.wheels) AS w, COALESCE(e.service_at, e.occurred_at) AS at, e.odometer_km AS km "
               "FROM garagebooks.expense e WHERE e.car_id = %(car)s AND e.category_id = %(subject)s")
        later = ("SELECT unnest(v.wheels), v.service_at, v.odometer_km FROM garagebooks.expense_service_visit v "
                 "JOIN garagebooks.expense e ON e.id = v.expense_id WHERE e.car_id = %(car)s AND e.category_id = %(subject)s")
    else:
        return {}
    rows = conn.execute(f"SELECT DISTINCT ON (w) w, at, km FROM ({own} UNION ALL {later}) x ORDER BY w, at DESC",
                        {"car": car_id, "subject": service_item_id if service_item_id is not None else category_id}).fetchall()
    return {r["w"]: (r["at"], r["km"]) for r in rows}


def latest_service(conn, expense_id):
    """-> the row (`at`, `km`) of when an expense's work was last done and the odometer then (see _LATEST_SERVICE)."""
    return conn.execute(f"SELECT d.at, d.km FROM garagebooks.expense e CROSS JOIN LATERAL {_LATEST_SERVICE} d "
                        "WHERE e.id = %s", (expense_id,)).fetchone()


def expense_visits(conn, expense_id):
    """An expense's further service visits, earliest first."""
    return conn.execute("SELECT id, service_at, wheels, odometer_km FROM garagebooks.expense_service_visit "
                        "WHERE expense_id = %s ORDER BY service_at, id", (expense_id,)).fetchall()


def set_expense_visits(conn, expense_id, visits):
    """Replace an expense's further visits with `visits` (dicts of service_at, wheels, odometer_km)."""
    conn.execute("DELETE FROM garagebooks.expense_service_visit WHERE expense_id = %s", (expense_id,))
    for v in visits:
        conn.execute("INSERT INTO garagebooks.expense_service_visit (expense_id, service_at, wheels, odometer_km) "
                     "VALUES (%s, %s, %s, %s)", (expense_id, v["service_at"], v["wheels"], v["odometer_km"]))


def recent_expenses(conn, car_id, limit=20):
    """A car's latest expenses, for choosing the one that resolves a reminder."""
    return conn.execute(f"{_SELECT} WHERE e.car_id = %s ORDER BY e.occurred_at DESC, e.id DESC LIMIT %s",
                        (car_id, limit)).fetchall()
# ---- change history ------------------------------------------------------------

HISTORY_PAGE = 50
HISTORY_TABLES = ("expense", "category", "expense_claim")
HISTORY_OPERATIONS = ("insert", "update", "delete")


def history(conn, car_id=None, table=None, operation=None, page=1):
    """One page of the change log, newest first, filtered. -> (entries, page, pages). A car filter
    means that car's expenses (a category belongs to no car). The page is clamped to the last one."""
    where, params = [], {}
    if car_id:
        where.append("table_name = 'expense' AND COALESCE(after_row, before_row) ->> 'car_id' = %(car)s")
        params["car"] = str(car_id)
    if table in HISTORY_TABLES:
        where.append("table_name = %(table)s")
        params["table"] = table
    if operation in HISTORY_OPERATIONS:
        where.append("operation = %(operation)s")
        params["operation"] = operation
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(f"SELECT count(*) AS n FROM garagebooks.change_log {clause}", params).fetchone()["n"]
    pages = max(1, -(-total // HISTORY_PAGE))
    page = min(max(page, 1), pages)
    entries = conn.execute(
        f"SELECT id, changed_at, actor, table_name, row_id, operation, before_row, after_row "
        f"FROM garagebooks.change_log {clause} ORDER BY changed_at DESC, id DESC LIMIT %(limit)s OFFSET %(offset)s",
        {**params, "limit": HISTORY_PAGE, "offset": (page - 1) * HISTORY_PAGE}).fetchall()
    return entries, page, pages


# ---- claims (roadmap L3: what was sent to the salary packaging provider) ------------------------------

def per_km_spans(conn):
    """-> {car_id: [(start_date, end_date)]} of the days claimed by the kilometre: what a lease of an electric or plug-in
    hybrid car covers in the FBT years whose method is cents per km. Charging expenses dated in them aren't claimed."""
    spans = {}
    for row in conn.execute(
            "SELECT l.car_id, greatest(l.start_date, make_date(y, 4, 1)) AS first_day,"
            " least(l.end_date, make_date(y + 1, 3, 31)) AS last_day"
            " FROM garagebooks.lease l JOIN garagebooks.car c ON c.id = l.car_id AND c.kind IN ('BEV', 'PHEV')"
            " CROSS JOIN LATERAL generate_series(garagebooks.fbt_year(l.start_date), garagebooks.fbt_year(l.end_date)) y"
            " WHERE garagebooks.charging_method(l.car_id, y) = 'per_km' ORDER BY 1, 2"):
        spans.setdefault(row["car_id"], []).append((row["first_day"], row["last_day"]))
    return spans


def charging_methods(conn, car_id):
    """The car's own choices: {FBT year: 'actual' or 'per_km'}."""
    return {r["fbt_year"]: r["method"] for r in conn.execute(
        "SELECT fbt_year, method FROM garagebooks.car_charging_method WHERE car_id = %s ORDER BY fbt_year", (car_id,))}


def charging_method(conn, car_id, year):
    return conn.execute("SELECT garagebooks.charging_method(%s::integer, %s::integer) AS method",
                        (car_id, year)).fetchone()["method"]


def set_charging_method(conn, car_id, year, method):
    """Choose for one FBT year; None takes the choice away, so the year follows the earlier ones again."""
    if method is None:
        conn.execute("DELETE FROM garagebooks.car_charging_method WHERE car_id = %s AND fbt_year = %s", (car_id, year))
    else:
        conn.execute("INSERT INTO garagebooks.car_charging_method (car_id, fbt_year, method) VALUES (%s, %s, %s) "
                     "ON CONFLICT (car_id, fbt_year) DO UPDATE SET method = EXCLUDED.method", (car_id, year, method))


def set_hybrid_consumption(conn, car_id, litres_per_100km):
    conn.execute("UPDATE garagebooks.car SET hybrid_l_per_100km = %s WHERE id = %s", (litres_per_100km, car_id))


def petrol_litres(conn, car_id, first, last, tz):
    """The petrol bought for a car from `first` to `last` (both included) -> (fill-ups, litres, whether any of them
    leaves the total unknown: no litres, or one missed before it)."""
    row = conn.execute(
        "SELECT count(*) AS fills, COALESCE(sum(e.litres), 0) AS litres,"
        " COALESCE(bool_or(e.litres IS NULL OR e.missed_fill), false) AS bad"
        " FROM garagebooks.expense e JOIN garagebooks.category k ON k.id = e.category_id AND k.budget_pool = 'fuel_charging'"
        " WHERE e.car_id = %s AND (k.has_litres OR e.litres IS NOT NULL)"
        " AND (e.occurred_at AT TIME ZONE %s)::date BETWEEN %s AND %s", (car_id, tz, first, last)).fetchone()
    return row["fills"], row["litres"], row["bad"]


def lease_spans(conn):
    """-> {car_id: [(start_date, end_date)]} of every lease, both ends included: which days a lease covers."""
    spans = {}
    for row in conn.execute("SELECT car_id, start_date, end_date FROM garagebooks.lease"):
        spans.setdefault(row["car_id"], []).append((row["start_date"], row["end_date"]))
    return spans


CLAIM_FIELDS = ("provider", "provider_id", "reference", "status", "amount", "gst", "fields")


def add_claim(conn, expense_id, v):
    """Record that an expense was claimed. False if it already has a claim (nothing is changed then)."""
    cur = conn.execute(
        f"INSERT INTO garagebooks.expense_claim (expense_id, {', '.join(CLAIM_FIELDS)}) "
        f"VALUES (%(expense_id)s, {', '.join('%(' + f + ')s' for f in CLAIM_FIELDS)}) ON CONFLICT DO NOTHING",
        {"gst": None, "fields": None, **v, "expense_id": expense_id})
    return cur.rowcount == 1


def claim_rows(conn):
    """Every recorded claim with its expense, newest first, for the claims page."""
    return conn.execute(
        "SELECT cl.*, e.occurred_at, e.amount AS expense_amount, e.vendor, e.car_id, c.name AS car_name,"
        " cat.name AS category FROM garagebooks.expense_claim cl"
        " JOIN garagebooks.expense e ON e.id = cl.expense_id JOIN garagebooks.car c ON c.id = e.car_id"
        " JOIN garagebooks.category cat ON cat.id = e.category_id ORDER BY cl.submitted_at DESC, cl.expense_id DESC"
    ).fetchall()


def save_claim_status(conn, provider_id, status, reference=None, approved_amount=None, paid_date=None):
    """What a status refresh learned about a claim. The provider's reference is only filled in when it
    was missing. -> the number of rows changed."""
    return conn.execute(
        "UPDATE garagebooks.expense_claim SET status = %s, reference = COALESCE(reference, %s),"
        " approved_amount = %s, paid_date = %s, status_checked_at = now() WHERE provider_id = %s",
        (status, reference, approved_amount, paid_date, provider_id)).rowcount


def touch_claim_check(conn, provider_id):
    conn.execute("UPDATE garagebooks.expense_claim SET status_checked_at = now() WHERE provider_id = %s",
                 (provider_id,))


def delete_claim(conn, expense_id):
    return conn.execute("DELETE FROM garagebooks.expense_claim WHERE expense_id = %s", (expense_id,)).rowcount == 1


# ---- the provider's transaction history (a cache of what the claims connector says) ---------------------------

TRANSACTION_COLUMNS = ("provider_id", "occurred_on", "amount", "gst", "type", "status", "description", "payee",
                       "kind", "car_id", "claim_provider_id", "reference")


def save_transactions(conn, provider, rows, since=None):
    """Make the cache the connector's current answer for the period asked about (from `since`, or all of it): add
    or refresh these rows (its key is what makes a row the same one) and drop any in that period it no longer
    reports, or reported under another name. -> how many."""
    conn.execute("DELETE FROM garagebooks.provider_transaction WHERE provider <> %s"
                 " OR (occurred_on >= COALESCE(%s::date, '-infinity') AND NOT (provider_id = ANY(%s)))",
                 (provider, since, [r["provider_id"] for r in rows]))
    for row in rows:
        conn.execute(
            f"INSERT INTO garagebooks.provider_transaction (provider, {', '.join(TRANSACTION_COLUMNS)}) "
            f"VALUES (%(provider)s, {', '.join('%(' + c + ')s' for c in TRANSACTION_COLUMNS)}) "
            "ON CONFLICT (provider, provider_id) DO UPDATE SET "
            + ", ".join(f"{c} = EXCLUDED.{c}" for c in TRANSACTION_COLUMNS[1:]) + ", synced_at = now()",
            {**row, "provider": provider})
    return len(rows)


CLAIM_LINE_COLUMNS = ("reference", "occurred_on", "amount", "approved_amount", "status", "paid_date", "description", "car_id")


def save_claim_lines(conn, provider, rows, since=None):
    """Make the cached claim lines the connector's current answer for the period (like save_transactions)."""
    conn.execute("DELETE FROM garagebooks.provider_claim WHERE provider <> %s"
                 " OR (occurred_on >= COALESCE(%s::date, '-infinity')"
                 "     AND NOT ((provider_id, line_id) IN (SELECT * FROM unnest(%s::text[], %s::text[]))))",
                 (provider, since, [r["provider_id"] for r in rows], [r["line_id"] for r in rows]))
    for row in rows:
        conn.execute(
            f"INSERT INTO garagebooks.provider_claim (provider, provider_id, line_id, {', '.join(CLAIM_LINE_COLUMNS)}) "
            f"VALUES (%(provider)s, %(provider_id)s, %(line_id)s, {', '.join('%(' + c + ')s' for c in CLAIM_LINE_COLUMNS)}) "
            "ON CONFLICT (provider, provider_id, line_id) DO UPDATE SET "
            + ", ".join(f"{c} = EXCLUDED.{c}" for c in CLAIM_LINE_COLUMNS) + ", synced_at = now()",
            {**row, "provider": provider})
    return len(rows)


# How closely a provider's claim line, or a payment it made itself, must agree with an expense to be taken as the same
# thing, tried in this order (each only pairs what is unambiguous): the same day and amount; the same amount within a
# month (the provider dates a claim from its own form, not from the invoice); a direct payment within two weeks and
# 15% (its amount carries the provider's own fees).
CLAIM_TIERS = ((0, "0"), (30, "0"))
DIRECT_TIER = (14, "0.15")
RENEWAL_TIER = (90, "0.15")


def rematch(conn, tz, match_by_figures):
    """Line the provider's history up with the expenses again. A claim line belongs to the expense claimed from
    here with its claim id, else to the one expense that fits its car, day and amount (see CLAIM_TIERS). A payment
    follows its claim to that expense, so a part payment is no problem. A payment the provider made itself with no
    claim belongs to the one expense that fits it (DIRECT_TIER). Per-km charging and other rows never match: they
    have no expense."""
    conn.execute("UPDATE garagebooks.provider_claim SET expense_id = NULL WHERE expense_id IS NOT NULL")
    conn.execute("UPDATE garagebooks.provider_transaction SET expense_id = NULL WHERE expense_id IS NOT NULL")
    conn.execute(
        "UPDATE garagebooks.provider_claim pc SET expense_id = cl.expense_id FROM garagebooks.expense_claim cl"
        " WHERE pc.provider_id = cl.provider_id")

    def free_expenses():
        return [(r["id"], r["car_id"], r["day"], r["amount"]) for r in conn.execute(
            "SELECT e.id, e.car_id, (e.occurred_at AT TIME ZONE %s)::date AS day, e.amount FROM garagebooks.expense e"
            " WHERE NOT EXISTS (SELECT 1 FROM garagebooks.expense_claim cl WHERE cl.expense_id = e.id)"
            " AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_claim pc WHERE pc.expense_id = e.id)"
            " AND NOT EXISTS (SELECT 1 FROM garagebooks.provider_transaction pt WHERE pt.expense_id = e.id)", (tz,))]

    from decimal import Decimal
    for days, tolerance in CLAIM_TIERS:
        lines = [(r["id"], r["car_id"], r["occurred_on"], r["amount"]) for r in conn.execute(
            "SELECT id, car_id, occurred_on, amount FROM garagebooks.provider_claim WHERE expense_id IS NULL")]
        for lid, eid in match_by_figures(lines, free_expenses(), days, Decimal(tolerance)).items():
            conn.execute("UPDATE garagebooks.provider_claim SET expense_id = %s WHERE id = %s", (eid, lid))
    unpaid_payments = ("SELECT id, car_id, occurred_on, amount FROM garagebooks.provider_transaction"
                       " WHERE kind = 'direct_payment' AND claim_provider_id IS NULL AND expense_id IS NULL")

    def direct():
        return [(r["id"], r["car_id"], r["occurred_on"], r["amount"]) for r in conn.execute(unpaid_payments)]

    # First the renewals the provider was asked to pay from here: it pays when the registration falls due, which
    # can be weeks after the notice the expense is dated by.
    renewals = [(r["id"], r["car_id"], r["day"], r["amount"]) for r in conn.execute(
        "SELECT e.id, e.car_id, (e.occurred_at AT TIME ZONE %s)::date AS day, e.amount FROM garagebooks.expense e"
        " JOIN garagebooks.expense_claim cl ON cl.expense_id = e.id WHERE cl.fields ->> 'method' = 'renewal'", (tz,))]
    for pid, eid in match_by_figures(direct(), renewals, RENEWAL_TIER[0], Decimal(RENEWAL_TIER[1])).items():
        conn.execute("UPDATE garagebooks.provider_transaction SET expense_id = %s WHERE id = %s", (eid, pid))
    payments = direct()
    for pid, eid in match_by_figures(payments, free_expenses(), DIRECT_TIER[0], Decimal(DIRECT_TIER[1])).items():
        conn.execute("UPDATE garagebooks.provider_transaction SET expense_id = %s WHERE id = %s", (eid, pid))
    conn.execute(
        "UPDATE garagebooks.provider_transaction pt SET expense_id = x.expense_id FROM"
        " (SELECT provider_id, min(expense_id) AS expense_id FROM garagebooks.provider_claim"
        "  WHERE expense_id IS NOT NULL GROUP BY provider_id) x"
        " WHERE x.provider_id = pt.claim_provider_id AND pt.kind = 'claim_payment'")
    conn.execute(
        "UPDATE garagebooks.provider_transaction pt SET expense_id = cl.expense_id FROM garagebooks.expense_claim cl"
        " WHERE pt.expense_id IS NULL AND cl.provider_id = pt.claim_provider_id AND pt.kind = 'claim_payment'")


def direct_payments(conn):
    """-> {expense_id: row}: the payments the provider made itself that were matched to an expense."""
    return {r["expense_id"]: r for r in conn.execute(
        "SELECT expense_id, occurred_on, amount, description FROM garagebooks.provider_transaction"
        " WHERE kind = 'direct_payment' AND expense_id IS NOT NULL ORDER BY occurred_on").fetchall()}


def reimbursements(conn):
    """-> {expense_id: {claim, reference, expected, received}}: for each expense with a claim in the provider's
    history, what the whole claim should pay (the approved amounts, else the amounts claimed) and what the
    payments in the history say was paid for it."""
    rows = conn.execute(
        "SELECT l.expense_id, c.provider_id AS claim, c.reference, c.expected, COALESCE(p.received, 0) AS received"
        " FROM (SELECT DISTINCT expense_id, provider_id FROM garagebooks.provider_claim WHERE expense_id IS NOT NULL) l"
        " JOIN (SELECT provider_id, min(reference) AS reference, sum(COALESCE(approved_amount, amount)) AS expected"
        "       FROM garagebooks.provider_claim GROUP BY provider_id) c ON c.provider_id = l.provider_id"
        " LEFT JOIN (SELECT claim_provider_id, sum(abs(amount)) AS received FROM garagebooks.provider_transaction"
        "            WHERE kind = 'claim_payment' AND claim_provider_id IS NOT NULL GROUP BY claim_provider_id) p"
        "   ON p.claim_provider_id = l.provider_id").fetchall()
    return {r["expense_id"]: r for r in rows}


def transaction_rows(conn, car_id=None, start=None, end=None, match=None):
    """The cached transactions, newest first, with the expense each belongs to. `match`: 'matched', 'unmatched'
    (a claim payment or direct payment with no expense), 'per_km' or 'other' (deductions and the like, which belong to
    no expense). With none of them the list leaves out 'other'."""
    where, params = [], []
    if car_id:
        where.append("pt.car_id = %s")
        params.append(car_id)
    if start:
        where.append("pt.occurred_on >= %s")
        params.append(start)
    if end:
        where.append("pt.occurred_on <= %s")
        params.append(end)
    where.append({"matched": "pt.expense_id IS NOT NULL",
                  "unmatched": "pt.expense_id IS NULL AND pt.kind IN ('claim_payment', 'direct_payment')",
                  "per_km": "pt.kind = 'per_km_charging'",
                  "other": "pt.kind = 'other'"}.get(match, "pt.kind <> 'other'"))
    return conn.execute(
        "SELECT pt.*, c.name AS car_name, cat.name AS expense_category, e.vendor AS expense_vendor"
        " FROM garagebooks.provider_transaction pt LEFT JOIN garagebooks.car c ON c.id = pt.car_id"
        " LEFT JOIN garagebooks.expense e ON e.id = pt.expense_id"
        " LEFT JOIN garagebooks.category cat ON cat.id = e.category_id"
        f" WHERE {' AND '.join(where)} ORDER BY pt.occurred_on DESC, pt.id DESC", params).fetchall()


def last_synced(conn):
    """When the provider's history was last fetched, or None if it never has been (or it was empty)."""
    return conn.execute(
        "SELECT max(at) AS at FROM (SELECT synced_at AS at FROM garagebooks.provider_transaction"
        " UNION ALL SELECT synced_at FROM garagebooks.provider_claim) x").fetchone()["at"]


def history_since(conn, tz, today, margin_days=90, full=False):
    """The date to fetch the provider's history from. The first time, back to the earliest expense (a month
    before it); after that only the last few months, which is what a sync needs to catch up and is quick."""
    latest = conn.execute(
        "SELECT max(d) AS d FROM (SELECT max(occurred_on) AS d FROM garagebooks.provider_transaction"
        " UNION ALL SELECT max(occurred_on) FROM garagebooks.provider_claim) x").fetchone()["d"]
    if latest and not full:
        return latest - timedelta(days=margin_days)
    first = conn.execute("SELECT (min(occurred_at) AT TIME ZONE %s)::date AS d FROM garagebooks.expense", (tz,)).fetchone()["d"]
    return (first - timedelta(days=30)) if first else today - timedelta(days=365)


def sync_state(conn):
    """-> the one provider_sync row (state, started_at, finished_at, outcome, message, since). 'running' for more
    than half an hour counts as dead."""
    return conn.execute(
        "SELECT state, started_at, finished_at, outcome, message, since,"
        " (state = 'running' AND started_at > now() - interval '30 minutes') AS running"
        " FROM garagebooks.provider_sync WHERE id = 1").fetchone()


def begin_sync(conn, since):
    """Claim the right to run a sync. False if one is already running."""
    return conn.execute(
        "UPDATE garagebooks.provider_sync SET state = 'running', started_at = now(), finished_at = NULL,"
        " outcome = NULL, message = NULL, since = %s"
        " WHERE state <> 'running' OR started_at < now() - interval '30 minutes'", (since,)).rowcount == 1


def end_sync(conn, outcome, message=None):
    conn.execute("UPDATE garagebooks.provider_sync SET state = 'idle', finished_at = now(), outcome = %s, message = %s"
                 " WHERE id = 1", (outcome, message))


# ---- odometer declarations (declarations.py) ----------------------------------------------------------------

DECLARATION_OPEN = ("prepared", "uploaded", "sending", "failed")
DECLARATION_LOCK = 7_265_172      # held while a declaration is being made and sent: one process at a time


def declaration_settings(conn):
    return conn.execute("SELECT * FROM garagebooks.declaration_setting").fetchone()


def save_declaration_settings(conn, **fields):
    """Save the columns named, and no others."""
    columns = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields)
    values = [Jsonb(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    conn.execute(sql.SQL("UPDATE garagebooks.declaration_setting SET {}").format(columns), values)


def declaration_cars(conn):
    """The cars declarations are made for, with their names and kinds, in the cars' order."""
    return conn.execute("SELECT d.*, c.name AS car_name, c.kind AS car_kind FROM garagebooks.declaration_car d "
                        "JOIN garagebooks.car c ON c.id = d.car_id WHERE d.selected ORDER BY d.car_id").fetchall()


def declaration_car_rows(conn):
    """{car_id: what is kept for it}, chosen now or not."""
    return {r["car_id"]: r for r in conn.execute("SELECT * FROM garagebooks.declaration_car")}


def save_declaration_car(conn, car_id, **fields):
    """Save the columns named for one car, and no others."""
    names = list(fields)
    conn.execute(sql.SQL("INSERT INTO garagebooks.declaration_car (car_id, {}) VALUES (%s, {}) "
                         "ON CONFLICT (car_id) DO UPDATE SET {}").format(
        sql.SQL(", ").join(map(sql.Identifier, names)), sql.SQL(", ").join(sql.Placeholder() * len(names)),
        sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(n)) for n in names)),
        [car_id, *fields.values()])


def note_declaration_problem(conn, car_id, problem):
    """Why a car's declaration can't go ahead (None: it can). problem_at stays when this problem was first seen."""
    conn.execute("UPDATE garagebooks.declaration_car SET problem_at = CASE WHEN %(p)s::text IS NULL THEN NULL "
                 "WHEN problem IS NOT DISTINCT FROM %(p)s THEN problem_at ELSE now() END, problem = %(p)s "
                 "WHERE car_id = %(car)s", {"p": problem, "car": car_id})


def open_declaration(conn, car_id):
    return conn.execute("SELECT * FROM garagebooks.declaration WHERE car_id = %s AND status = ANY(%s)",
                        (car_id, list(DECLARATION_OPEN))).fetchone()


def unsent_declaration_files(conn, car_id):
    """The files of a car's declarations that never went, or were set aside."""
    return conn.execute(
        "SELECT p.filename, p.uploaded_url, p.upload_tried, length(p.pdf) AS size FROM garagebooks.declaration_part p "
        "JOIN garagebooks.declaration d ON d.id = p.declaration_id WHERE d.car_id = %s AND d.status <> 'sent'",
        (car_id,)).fetchall()


def declaration_folder_paths(conn):
    return [r["folder_path"] for r in conn.execute(
        "SELECT folder_path FROM garagebooks.declaration_car WHERE folder_path IS NOT NULL")]


def note_declaration_files(conn, refs, declaration):
    conn.execute("INSERT INTO garagebooks.declaration_file (ref, declaration) SELECT ref, %s FROM unnest(%s::text[]) ref "
                 "ON CONFLICT (ref) DO UPDATE SET declaration = EXCLUDED.declaration", (declaration, list(set(refs))))


def declaration_refs(conn):
    """The links of the files known to be declarations, the app's own uploads among them."""
    return {r["ref"] for r in conn.execute(
        "SELECT ref FROM garagebooks.declaration_file WHERE declaration "
        "UNION SELECT uploaded_url FROM garagebooks.declaration_part WHERE uploaded_url IS NOT NULL")}


def quiet_found_invoices(conn, refs):
    """Drop the New invoice notices of these files (they stay noted, so they aren't found again)."""
    conn.execute("UPDATE garagebooks.found_invoice SET quiet = true, token = NULL WHERE ref = ANY(%s) AND NOT quiet",
                 (list(refs),))


def forget_reads(conn):
    """Read every file afresh next time: what is looked for in them has changed."""
    conn.execute("DELETE FROM garagebooks.import_read")


def get_declaration(conn, declaration_id):
    return conn.execute("SELECT * FROM garagebooks.declaration WHERE id = %s", (declaration_id,)).fetchone()


def last_declared(conn, car_id):
    """(date, odometer) the car's newest sent declaration closed at, or None."""
    row = conn.execute("SELECT closing_date, closing_odometer FROM garagebooks.declaration "
                       "WHERE car_id = %s AND status = 'sent' ORDER BY closing_date DESC, id DESC LIMIT 1",
                       (car_id,)).fetchone()
    return (row["closing_date"], row["closing_odometer"]) if row else None


def sent_declaration_parts(conn):
    """Every part of every sent declaration, newest first, with its car."""
    return conn.execute("SELECT d.car_id, d.car_name, p.* FROM garagebooks.declaration d "
                        "JOIN garagebooks.declaration_part p ON p.declaration_id = d.id WHERE d.status = 'sent' "
                        "ORDER BY p.closing_date DESC, p.id DESC").fetchall()


def per_km_payments(conn):
    """The provider's per-kilometre charging payments, from the synced history."""
    return conn.execute("SELECT car_id, occurred_on, amount FROM garagebooks.provider_transaction "
                        "WHERE kind = 'per_km_charging' ORDER BY occurred_on").fetchall()


def add_declaration(conn, values, parts):
    """A prepared declaration with its PDFs -> its id. The unique index refuses a second unfinished one."""
    columns = ", ".join(values)
    row = conn.execute(f"INSERT INTO garagebooks.declaration ({columns}) VALUES "
                       f"({', '.join(f'%({c})s' for c in values)}) RETURNING id", values).fetchone()
    for seq, part in enumerate(parts):
        part = {**part, "declaration_id": row["id"], "seq": seq}
        conn.execute(f"INSERT INTO garagebooks.declaration_part ({', '.join(part)}) VALUES "
                     f"({', '.join(f'%({c})s' for c in part)})", part)
    return row["id"]


def move_declaration(conn, declaration_id, to, from_states, error=None, **fields):
    """Change a declaration's state, only from one of `from_states` -> whether it was in one."""
    extra = "".join(f", {name} = %({name})s" for name in fields)
    sent = ", sent_at = now()" if to == "sent" else ""
    return conn.execute(
        f"UPDATE garagebooks.declaration SET status = %(to)s, error = %(error)s, updated_at = now(){sent}{extra} "
        "WHERE id = %(id)s AND status = ANY(%(from)s)",
        {"to": to, "error": error, "id": declaration_id, "from": list(from_states), **fields}).rowcount == 1


def declaration_parts(conn, declaration_id):
    return conn.execute("SELECT * FROM garagebooks.declaration_part WHERE declaration_id = %s ORDER BY seq",
                        (declaration_id,)).fetchall()


def declaration_part(conn, part_id):
    return conn.execute("SELECT filename, pdf FROM garagebooks.declaration_part WHERE id = %s", (part_id,)).fetchone()


def note_upload(conn, part_id, url=None):
    """An upload of this part is about to be tried (url None), or gave this address."""
    conn.execute("UPDATE garagebooks.declaration_part SET upload_tried = true, uploaded_url = %s WHERE id = %s",
                 (url, part_id))


def recent_declarations(conn, limit=50):
    """Newest first, each with its parts (without their PDFs)."""
    rows = conn.execute("SELECT * FROM garagebooks.declaration ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    parts = conn.execute(
        "SELECT id, declaration_id, opening_date, opening_odometer, closing_date, closing_odometer, filename, "
        "uploaded_url FROM garagebooks.declaration_part WHERE declaration_id = ANY(%s) ORDER BY seq",
        ([r["id"] for r in rows],)).fetchall()
    return [{**r, "parts": [p for p in parts if p["declaration_id"] == r["id"]]} for r in rows]


def declaration_news(conn):
    """What a notice is made from: declarations of the last 14 days that were sent or that have a problem."""
    return conn.execute(
        "SELECT d.*, (SELECT string_agg(p.filename, ', ' ORDER BY p.seq) FROM garagebooks.declaration_part p "
        " WHERE p.declaration_id = d.id) AS files FROM garagebooks.declaration d "
        "WHERE d.updated_at > now() - interval '14 days' "
        "AND (d.status = 'sent' OR (d.status IN ('failed', 'sending') AND d.error IS NOT NULL)) ORDER BY d.id").fetchall()
