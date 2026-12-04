"""Tesla's Fleet API: charging invoices and service history.

Two things come from Tesla and are kept here, both read-only on Tesla's side:

  * Charging history, with each session's invoice PDF (Superchargers and Tesla-billed destination
    chargers). Each session becomes an energy expense with its invoice attached, and the cost is
    written to the matching TeslaMate charge (see `sync_charging`).
  * Service history: each finished visit becomes a Service expense, with the work done as its notes
    and the matching service items ticked (see `sync_service`).

Acknowledgement: the charging history and invoice endpoints, and the shape of their records, were
learned from deece's tesla_invoice_downloader (https://github.com/deece/tesla_invoice_downloader,
Copyright 2025 Alastair D'Silva, GPLv3). That script's code is not used here: this module is written
afresh against the Fleet API, because GarageBooks is MIT licensed. Thank you to its author for working
out how to reach Tesla's invoices.

The client takes a `transport(method, url, data=None, headers=None, timeout=60)` -> (status, body) so
tests can stand in for Tesla. Nothing here touches Flask.
"""

import json
import logging
import re
import secrets
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urljoin, urlparse

import psycopg
from cryptography.fernet import InvalidToken

from . import db, invoices, onedrive

log = logging.getLogger("garagebooks.tesla")

AUTHORIZE_URL = "https://auth.tesla.com/oauth2/v3/authorize"
OAUTH_ENDPOINT = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"
API_HOSTS = {"NA": "https://fleet-api.prd.na.vn.cloud.tesla.com", "EU": "https://fleet-api.prd.eu.vn.cloud.tesla.com"}
REGIONS = tuple(API_HOSTS)
VENDOR = "Tesla"   # who a charging expense is paid to (Superchargers and Tesla-billed destination chargers alike)
# Tesla's scope table (developer.tesla.com/docs/fleet-api/authentication/overview): vehicle_charging_cmds covers
# "vehicle charging history, billed amount"; vehicle_device_data (Vehicle Information) covers "service history".
# Both are ticked when the app is registered at developer.tesla.com (docs/tesla.md).
SCOPES = "openid offline_access vehicle_charging_cmds vehicle_device_data"
PAGE_SIZE = 50
MAX_PAGES = 200          # a runaway "next" never makes this loop for ever
MAX_PDF_BYTES = 10 * 1024 * 1024
RETRIES = 3
MATCH_WINDOW = timedelta(minutes=20)   # how far TeslaMate's start of a charge may be from Tesla's
CHECK_LIMIT = 200        # charges checked against their invoice by one press of the button
RECHECK_DAYS = 14        # a session TeslaMate hadn't logged yet is looked for again for this long
CHARGING_CATEGORY = "Charging"
PAGE = "Tesla invoices and service history"     # the settings page, as the menu names it
KEY_PATH = "/.well-known/appspecific/com.tesla.3p.public-key.pem"   # where Tesla looks for the app's public key
CURRENCY_SYMBOLS = {"AUD": "$", "USD": "$", "CAD": "$", "NZD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "CNY": "¥"}


class TeslaError(Exception):
    """Tesla couldn't be reached or refused. `user_message` is written for the person and is the only part
    that may be shown on a page."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


class NotConnected(TeslaError):
    def __init__(self):
        super().__init__(f"Tesla is not connected. Enter the app's details and press Connect Tesla on the {PAGE} page.")


class NotRegistered(TeslaError):
    """Tesla answered 412: the app isn't registered in this region yet (partner_accounts, see `Fleet.register`)."""

    def __init__(self, path=""):
        super().__init__(f"Tesla says this app isn't registered yet{f' (HTTP 412 on {path})' if path else ''}. "
                         f"Do step 2, Register, on the {PAGE} page.")


class SignInExpired(TeslaError):
    """Tesla refused the saved sign-in (or it can't be decrypted): signing in again is the only fix."""


def http(method, url, data=None, headers=None, timeout=60):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310  # nosec B310 - the URL is built from the https constants above, never from a request
            return resp.status, resp.read(MAX_PDF_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(65536)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TeslaError(f"Couldn't reach Tesla: {type(exc).__name__}") from None


def _log_call(method, path, status, body, note=""):
    size = len(body) if isinstance(body, bytes | str) else 0
    log.debug("Tesla API: %s %s%s -> %s (%d bytes)", method, path, f" ({note})" if note else "", status, size)


def _json(body):
    try:
        return json.loads(body or b"{}")
    except ValueError:
        return {}


def error_text(body):
    """What Tesla says is wrong, as ': <its short error>' for a message, or '' (its `error` field is a short code or
    sentence, never shown unless it is plain text of a sensible length)."""
    got = _json(body) if isinstance(body, bytes | str) else body
    said = got.get("error") if isinstance(got, dict) else None
    if isinstance(said, str) and said.strip() and len(said) <= 160 and said.isprintable():
        return f": {said.strip()}"
    return ""


class Fleet:
    def __init__(self, key, transport=None, sleep=time.sleep):
        self.box = onedrive.token_box(key)
        self.transport = transport or http
        self.sleep = sleep

    def encrypt(self, text):
        return self.box.encrypt(text.encode()).decode()

    def decrypt(self, token):
        try:
            return self.box.decrypt(token.encode()).decode()
        except InvalidToken:
            raise SignInExpired("The saved Tesla details can't be read (was GARAGEBOOKS_ENCRYPTION_KEY changed?). "
                                f"Enter the client secret and connect again on the {PAGE} page.") from None

    # ---- sign-in --------------------------------------------------------------------

    @staticmethod
    def new_state():
        return secrets.token_urlsafe(32)

    @staticmethod
    def authorize_url(client_id, redirect_uri, state):
        return AUTHORIZE_URL + "?" + urlencode({"response_type": "code", "client_id": client_id,
                                                "redirect_uri": redirect_uri, "scope": SCOPES, "state": state,
                                                "prompt": "login", "require_requested_scopes": "true",
                                                "prompt_missing_scopes": "true"})

    def _send(self, method, url, data=None, headers=None, timeout=60):
        """Every call to the Fleet API goes through here, so each is logged at debug: method, path, status and size
        (Tesla's reason for a refusal is logged by `get`). Never the query, the headers, the body or any token."""
        status, body = self.transport(method, url, data, headers, timeout)
        _log_call(method, urlparse(url).path, status, body)
        return status, body

    def _token(self, form, note):
        # `note` is written by the caller (grant and audience only), never built from the form, which holds the secret
        status, body = self.transport("POST", OAUTH_ENDPOINT, urlencode(form).encode(),
                                      {"Content-Type": "application/x-www-form-urlencoded"})
        _log_call("POST", "/oauth2/v3/" + "token", status, body, note)
        got = _json(body) if isinstance(body, bytes | str) else body
        if status != 200 or not got.get("access_token"):
            if form.get("grant_type") == "refresh_token" and status in (400, 401):
                raise SignInExpired(f"Tesla no longer accepts the saved sign-in. Connect Tesla again on the {PAGE} page.")
            raise TeslaError(f"Tesla refused the sign-in (HTTP {status}{error_text(body)}). Check the client ID and secret.")
        return got

    def partner_token(self, client_id, client_secret, region):
        """A token for the app itself (client credentials), which registering needs."""
        return self._token({"grant_type": "client_credentials", "client_id": client_id, "client_secret": client_secret,
                            "audience": API_HOSTS[region], "scope": "openid vehicle_device_data vehicle_charging_cmds"},
                           f"grant_type=client_credentials audience={API_HOSTS[region]}")["access_token"]

    def register(self, region, partner_token, domain):
        """Register the app in a region (POST /api/1/partner_accounts): Tesla fetches the public key from
        https://<domain>/.well-known/appspecific/com.tesla.3p.public-key.pem. Each app must do this once per region
        before general API access, or Tesla answers 412. -> Tesla's name for the app."""
        status, body = self._send("POST", API_HOSTS[region] + "/api/1/partner_accounts",
                                  json.dumps({"domain": domain}).encode(),
                                  {"Authorization": f"Bearer {partner_token}", "Content-Type": "application/json"}, 60)
        if status != 200:
            raise TeslaError(f"Tesla refused to register the app (HTTP {status}{error_text(body)}). "
                             f"Its public key must be reachable at https://{domain}{KEY_PATH} and the domain must match an allowed origin.")
        got = _json(body) if isinstance(body, bytes | str) else body
        return str((got.get("response") or {}).get("name") or "")

    def redeem_code(self, client_id, client_secret, code, redirect_uri, region):
        return self._token({"grant_type": "authorization_code", "client_id": client_id, "client_secret": client_secret,
                            "code": code, "redirect_uri": redirect_uri, "audience": API_HOSTS[region]},
                           f"grant_type=authorization_code audience={API_HOSTS[region]}")

    def refresh(self, client_id, refresh_token):
        return self._token({"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token},
                           "grant_type=refresh_token audience=none")

    # ---- the API --------------------------------------------------------------------

    def get(self, region, token, path, params=None, raw=False):
        """GET a Fleet API path. Retries a 429 a few times, waiting longer each time."""
        url = urljoin(API_HOSTS[region], path) + ("?" + urlencode(params) if params else "")
        for attempt in range(RETRIES):
            status, body = self._send("GET", url, None, {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, 90)
            if status == 429 and attempt < RETRIES - 1:
                self.sleep(2 ** attempt)
                continue
            break
        if status != 200:       # Tesla's short reason, from an API reply (never a token reply, which can hold tokens)
            log.debug("Tesla API: GET %s refused with %s%s", urlparse(url).path, status, error_text(body))
        if status == 401:
            raise SignInExpired(f"Tesla refused the access token. Connect Tesla again on the {PAGE} page.")
        if status == 403:
            raise TeslaError("Tesla says this app may not read that (HTTP 403): check the app's scopes at developer.tesla.com.")
        if status == 412:
            raise NotRegistered(urlparse(url).path)
        if status != 200:
            raise TeslaError(f"Tesla answered HTTP {status}{error_text(body)}.")
        return body if raw else (_json(body) if isinstance(body, bytes | str) else body)

    def charging_history(self, region, token, vin=None, since=None):
        """Charging sessions, newest first, a page at a time. With `since` (a datetime), stops after the first
        page that holds nothing newer. -> list of records as Tesla sends them."""
        records = []
        for page in range(1, MAX_PAGES + 1):
            params = {"pageNo": page, "pageSize": PAGE_SIZE, **({"vin": vin} if vin else {})}
            got = self.get(region, token, "/api/1/dx/charging/history", params)
            batch = records_of(got)
            records.extend(batch)
            if len(batch) < PAGE_SIZE:
                break
            if since is not None and not any((started(r) or datetime.max.replace(tzinfo=UTC)) >= since for r in batch):
                break
        return records

    def invoice_pdf(self, region, token, content_id):
        pdf = self.get(region, token, "/api/1/dx/charging/invoice/" + str(content_id), raw=True)
        if not isinstance(pdf, bytes) or not pdf.startswith(b"%PDF") or len(pdf) > MAX_PDF_BYTES:
            raise TeslaError("Tesla's invoice wasn't a PDF the app could keep.")
        return pdf

    def service_visits(self, region, token, vin, stop_before=None):
        """The finished service visits of a car (service_history), newest first. Pages are read until
        `pagination.next` is null, or (with `stop_before`, a datetime) until a visit older than that. A visit that
        completes mid-read can show twice, so each id is kept once. -> list of visit summaries."""
        seen, visits, params = set(), [], {"per_page": PAGE_SIZE, "page": 1}
        path = f"/api/1/vehicles/{vin}/service_history"
        for _ in range(MAX_PAGES):
            got = self.get(region, token, path, params)
            # Tesla's sample: {"response": [visit, ...], "pagination": {"next": 2, "current": 1, ...}, "count": 2}
            items = got.get("response") if isinstance(got, dict) else None
            older = False
            for v in items if isinstance(items, list) else []:
                vid = str(v.get("service_visit_id") or "")
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                visits.append(v)
                done = parse_time(v.get("completed_at"))
                older = older or bool(stop_before and done and done < stop_before)
            # Tesla: "read pages until pagination.next is null", from page 1: next is the next page number.
            nxt = (got.get("pagination") or {}).get("next") if isinstance(got, dict) else None
            if nxt in (None, "") or older:
                return visits
            params = {"per_page": PAGE_SIZE, "page": nxt}
        return visits

    def vehicles(self, region, token):
        """The vehicles on the Tesla account (GET /api/1/vehicles), every page. Tesla's sample:
        {"response": [{"vin": ..., "display_name": ..., "access_type": "OWNER", ...}], "pagination": {"next": null, ...}}."""
        found, params = [], {"per_page": 100, "page": 1}
        for _ in range(MAX_PAGES):
            got = self.get(region, token, "/api/1/vehicles", params)
            items = got.get("response") if isinstance(got, dict) else None
            found.extend(v for v in items if isinstance(v, dict)) if isinstance(items, list) else None
            nxt = (got.get("pagination") or {}).get("next") if isinstance(got, dict) else None
            if nxt in (None, ""):
                break
            params = {"per_page": 100, "page": nxt}
        return found

    def service_visit(self, region, token, vin, visit_id):
        got = self.get(region, token, f"/api/1/vehicles/{vin}/service_history/{visit_id}")
        body = got.get("response", got) if isinstance(got, dict) else {}
        return body if isinstance(body, dict) else {}


# ---- reading Tesla's records ---------------------------------------------------------

def records_of(got):
    """A charging-history page -> its list of sessions. Tesla's sample is {"response": {"data": [session, ...]}}."""
    body = got.get("response", got) if isinstance(got, dict) else got
    if isinstance(body, dict):
        body = body.get("data")
    return body if isinstance(body, list) else []


def parse_time(text):
    try:
        when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)


def started(record):
    return parse_time(record.get("chargeStartDateTime"))


def money(value):
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def charge_of(record):
    """A charging-history record -> {session_id, vin, started_at, site, kwh, amount, currency, invoice}, or None
    when it has no session id or start time. amount is the sum of the fees' totalDue, which includes GST (None if none was given; netDue is that before GST, checked against Tesla's real records and invoices, so it is used only where totalDue is missing);
    kwh the sum of the charging fees' usageBase; invoice the first invoice's content id."""
    sid, when = record.get("sessionId"), started(record)
    if not sid or when is None:
        return None
    fees = record.get("fees") or []
    dues = [money(f.get("totalDue") if f.get("totalDue") is not None else f.get("netDue")) for f in fees
            if f.get("netDue") is not None or f.get("totalDue") is not None]
    kwh = sum((Decimal(str(f["usageBase"])) for f in fees if f.get("feeType") == "CHARGING" and f.get("usageBase") is not None),
              Decimal(0))
    inv = (record.get("invoices") or record.get("Invoices") or [{}])[0]
    return {"session_id": str(sid), "vin": record.get("vin"), "started_at": when,
            "site": str(record.get("siteLocationName") or "")[:120],
            "kwh": kwh.quantize(Decimal("0.001")) if kwh else None,
            "amount": sum(dues, Decimal(0)) if dues and None not in dues else None,
            "currency": (fees[0].get("currencyCode") if fees else None) or "",
            "invoice": str(inv.get("contentId") or inv.get("id") or "") or None}


def visit_of(summary, detail):
    """A service visit (summary from the list, detail from the visit itself) -> what an expense needs."""
    cost = detail.get("cost") or {}
    items = detail.get("work_items") or []
    return {"visit_id": str(summary["service_visit_id"]), "completed_at": parse_time(summary.get("completed_at")),
            "visit_type": str(summary.get("visit_type") or ""), "status": str(summary.get("status") or ""),
            "location": str((summary.get("location") or detail.get("location") or {}).get("name") or "")[:120],
            "amount": money(cost.get("total")) if cost.get("total") is not None else Decimal(0),
            "currency": str(cost.get("currency") or detail.get("currency") or ""),
            "work": [str(i.get("description") or i.get("correction_code") or "").strip() for i in items
                     if i.get("description") or i.get("correction_code")],
            "free": cost.get("total") is None}


# Tesla's wording for work -> the names of this app's service items (American spelling, and "Filter - Cabin").
WORK_WORDS = ((r"\btire(s?)\b", r"tyre\1"), (r"\bfilter - cabin\b", "cabin air filter"), (r"\bfilter - air\b", "air filter"),
              (r"\bfilter - fuel\b", "fuel filter"), (r"\bfilter - oil\b", "oil filter"),
              (r"\b(wiper blades?|windshield wipers?)\b", "windscreen wipers"), (r"\bwindshield washer\b", "windscreen washer fluid"))


def work_text(work):
    """The work done, with Tesla's words turned into the app's, so service_items_in can find its items."""
    text = "; ".join(dict.fromkeys(work)).lower()
    for theirs, ours in WORK_WORDS:
        text = re.sub(theirs, ours, text)
    return text


VISIT_NAMES = {"service_center": "Tesla Service Centre", "mobile": "Tesla Mobile Service", "body_shop": "Tesla body shop",
               "collision_partner": "Tesla collision partner"}


# ---- syncing -------------------------------------------------------------------------

def _teslamate_vins(conn, teslamate):
    """{GarageBooks car id: the VIN TeslaMate has for its car} for the cars TeslaMate tracks that have one. {} when
    TeslaMate can't be read: a car is then matched by the VIN stored on it alone."""
    if not teslamate.usable:
        return {}
    try:
        with conn.transaction():
            return {r["id"]: r["vin"].strip().upper() for r in conn.execute(
                "SELECT c.id, t.vin FROM garagebooks.car c JOIN public.cars t ON t.id = c.teslamate_car_id "
                "WHERE btrim(coalesce(t.vin, '')) <> ''")}
    except psycopg.Error as exc:
        log.warning("TeslaMate's VINs could not be read: %s", exc)
        return {}


def _cars_with_vin(conn, teslamate=None):
    """The cars to ask Tesla about: unsold, with a VIN, and (for one TeslaMate tracks) the same VIN as TeslaMate's, so
    the invoices are matched to the car TeslaMate logged the charge for. A car whose stored VIN disagrees with
    TeslaMate's is left out and logged: neither is guessed to be right."""
    theirs = _teslamate_vins(conn, teslamate) if teslamate else {}
    cars = []
    for car in conn.execute("SELECT id, name, vin, teslamate_car_id FROM garagebooks.car "
                            "WHERE btrim(coalesce(vin, '')) <> '' AND sold_at IS NULL ORDER BY id").fetchall():
        if car["id"] in theirs and theirs[car["id"]] != car["vin"].strip().upper():
            log.warning("Tesla sync skips car %s: its VIN doesn't match TeslaMate's for that car", car["id"])
            continue
        cars.append(car)
    return cars


def link_vehicles(conn, client, region, token, teslamate):
    """Match the Tesla account's vehicles to cars by VIN, and store the VIN on a car that has none. A vehicle is
    matched to the car that already has its VIN, else to the car TeslaMate says has it (TeslaMate's cars.vin), never
    by name or model. With no `client`, Tesla isn't asked: the VINs TeslaMate has are used (the service history is
    read by VIN and needs nothing more). -> (cars given a VIN, notes on what couldn't be matched)."""
    theirs = _teslamate_vins(conn, teslamate)
    linked, notes = 0, []
    try:
        if client is None:
            raise NotRegistered("")
        vehicles = client.vehicles(region, token)
    except NotRegistered:
        # Tesla can refuse the vehicle list (it needs the app registered) while the charging history still works,
        # so fall back to the VINs TeslaMate has: a wrong one just gets no charges back from Tesla.
        vehicles = [{"vin": vin, "display_name": "TeslaMate's car"} for vin in dict.fromkeys(theirs.values())]
        if client is not None:
            notes.append("Tesla refused its vehicle list (the app isn't registered): cars were matched by TeslaMate's VINs instead")
    for v in vehicles:
        vin = str(v.get("vin") or "").strip().upper()
        if not vin:
            continue
        label = f"{v.get('display_name') or 'vehicle'} ending {vin[-4:]}"
        if conn.execute("SELECT 1 FROM garagebooks.car WHERE upper(btrim(vin)) = %s", (vin,)).fetchone():
            continue
        match = [car_id for car_id, their in theirs.items() if their == vin]
        if len(match) != 1:
            notes.append(f"Tesla's {label} matches no car (TeslaMate has no car with that VIN; add it on the Cars page)")
            continue
        done = conn.execute("UPDATE garagebooks.car SET vin = %s WHERE id = %s AND btrim(coalesce(vin, '')) = ''",
                            (vin, match[0])).rowcount
        if done:
            linked += 1
        else:
            notes.append(f"Tesla's {label} is TeslaMate's car {match[0]}, whose stored VIN is different: left alone")
    return linked, notes


def teslamate_match(conn, teslamate_car_id, when, kwh=None):
    """TeslaMate's charge for this car that started within MATCH_WINDOW of `when` -> (id, cost) of the closest, or
    None. Ambiguous when two start equally close (taken as no match: a wrong cost is worse than none)."""
    rows = conn.execute(
        "SELECT id, cost, abs(extract(epoch FROM start_date - (%(when)s AT TIME ZONE 'UTC'))) AS gap "
        "FROM public.charging_processes WHERE car_id = %(car)s "
        "AND start_date BETWEEN (%(when)s AT TIME ZONE 'UTC') - %(win)s AND (%(when)s AT TIME ZONE 'UTC') + %(win)s "
        "ORDER BY gap, id LIMIT 2", {"car": teslamate_car_id, "when": when, "win": MATCH_WINDOW}).fetchall()
    if not rows or (len(rows) == 2 and rows[0]["gap"] == rows[1]["gap"]):
        return None
    return rows[0]["id"], rows[0]["cost"]


def _set_teslamate_cost(conn, tm_id, amount):
    """Write the invoiced amount to TeslaMate's charge. The one place this app writes to a TeslaMate table, and
    only the cost column of a charge it matched (see docs/tesla.md)."""
    with conn.transaction():
        return conn.execute("UPDATE public.charging_processes SET cost = %s WHERE id = %s", (amount, tm_id)).rowcount == 1


def _charging_category(conn):
    row = conn.execute("SELECT id FROM garagebooks.category WHERE lower(name) = lower(%s) AND kind = 'energy'",
                       (CHARGING_CATEGORY,)).fetchone() or conn.execute(
        "SELECT id FROM garagebooks.category WHERE kind = 'energy' ORDER BY sort_order, id LIMIT 1").fetchone()
    return row["id"] if row else None


def sync_charging(conn, client, region, token, upload, teslamate, write_cost=True, now=None, limit=500, locate=None):
    """Bring each car's Tesla charging sessions in. For a session not yet seen: download its invoice, keep it with
    `upload(car_id, when, vendor, amount, pdf)` -> (ref_field, ref) or None (no storage ready: the expense is
    still made), add the energy expense, and (write_cost, a TeslaMate car, TeslaMate readable) set the
    matching TeslaMate charge's cost to the invoiced amount. The expense of a charge TeslaMate now holds the
    cost of is then zero-valued and linked to it (teslamate_charge_id), so the totals count it once. A session TeslaMate hadn't
    logged yet is matched on a later run. `locate(text)` -> (latitude, longitude) or None finds a site's map point (its
    name is the expense's Location); without it the Location is kept with no point. -> a few words for the Jobs page."""
    now = now or datetime.now(UTC)
    category = _charging_category(conn)
    if category is None:
        raise TeslaError("No charging category to keep the invoices in: add one on the Categories page.")
    counts = {"new": 0, "cost": 0, "invoices": 0}
    _put_places_right(conn, locate)
    for car in _cars_with_vin(conn, teslamate):
        have = {r["session_id"] for r in conn.execute("SELECT session_id FROM garagebooks.tesla_charge WHERE car_id = %s",
                                                      (car["id"],))}
        latest = conn.execute("SELECT max(started_at) AS t FROM garagebooks.tesla_charge WHERE car_id = %s", (car["id"],)).fetchone()["t"]
        for record in client.charging_history(region, token, car["vin"], latest and latest - timedelta(days=2))[:limit]:
            charge = charge_of(record)
            if charge is None or charge["session_id"] in have or (charge["vin"] and charge["vin"] != car["vin"]):
                continue
            have.add(charge["session_id"])
            _add_charge(conn, client, region, token, upload, car, charge, category, counts, locate)
        counts["cost"] += _match_costs(conn, teslamate, car, write_cost, now)
    return f"{counts['new']} new charges, {counts['invoices']} invoices kept, {counts['cost']} costs set in TeslaMate"


def unchecked_charges(conn):
    """How many charges were brought in before the sync read their invoice's GST-inclusive total and address."""
    return conn.execute("SELECT count(*) AS n FROM garagebooks.tesla_charge WHERE checked_at IS NULL AND invoice_id IS NOT NULL").fetchone()["n"]


def check_charges(conn, client, region, token, teslamate, write_cost=True, locate=None, limit=CHECK_LIMIT):
    """Only when asked (the Tesla page's button), never in the sync: read the invoice of each charge brought in before
    the sync did, and put its amount (with GST) and full address right. The old figure is kept in `corrected_from`,
    so the expense says it was corrected. The amount is changed everywhere it was kept, but only where it is still what
    the sync wrote: a figure or Location the person changed stays, and so does a TeslaMate cost that isn't the sync's.
    A charge whose invoice can't be fetched is given up on. -> (charges corrected, charges whose invoice already agreed)."""
    corrected = agreed = 0
    for row in conn.execute(
            "SELECT session_id, amount, currency, site, invoice_id, expense_id, teslamate_charge_id, cost_set_at "
            "FROM garagebooks.tesla_charge WHERE checked_at IS NULL AND invoice_id IS NOT NULL "
            "ORDER BY started_at DESC LIMIT %s", (limit,)).fetchall():
        try:
            details = _read_invoice(client.invoice_pdf(region, token, row["invoice_id"]))
        except SignInExpired:
            raise
        except TeslaError as exc:
            log.warning("Tesla invoice for session %s couldn't be read again: %s", row["session_id"], exc)
            details = {"location": None, "total": None}
        conn.execute("UPDATE garagebooks.tesla_charge SET checked_at = now() WHERE session_id = %s", (row["session_id"],))
        amount = _with_gst(row["amount"], details["total"])
        moved = amount != row["amount"]
        if moved:
            _put_amount_right(conn, row, amount, teslamate, write_cost)
        _put_place_right(conn, row, details["location"], locate)
        corrected += moved
        agreed += not moved
    return corrected, agreed


def _put_amount_right(conn, row, amount, teslamate, write_cost):
    """Carry a charge's corrected amount to the expense and (if the sync set it and it is unchanged) TeslaMate's cost."""
    old = row["amount"]
    conn.execute("UPDATE garagebooks.tesla_charge SET amount = %s, corrected_from = %s, corrected_at = now() WHERE session_id = %s",
                 (amount, old, row["session_id"]))
    expense = row["expense_id"] and conn.execute("SELECT amount, notes FROM garagebooks.expense WHERE id = %s", (row["expense_id"],)).fetchone()
    if expense and old is not None:
        said, now_said = (f"Invoiced {money_text(v, row['currency'])}" for v in (old, amount))
        if expense["amount"] == old:
            conn.execute("UPDATE garagebooks.expense SET amount = %s, updated_at = now() WHERE id = %s", (amount, row["expense_id"]))
        elif said in (expense["notes"] or ""):       # held at nothing by TeslaMate's cost: its note says what was invoiced
            conn.execute("UPDATE garagebooks.expense SET notes = replace(notes, %s, %s), updated_at = now() WHERE id = %s",
                         (said, now_said, row["expense_id"]))
    if row["teslamate_charge_id"] and row["cost_set_at"] and old is not None and write_cost and teslamate.usable and teslamate.charging:
        try:
            with conn.transaction():
                conn.execute("UPDATE public.charging_processes SET cost = %s WHERE id = %s AND cost = %s",
                             (amount, row["teslamate_charge_id"], old))
        except psycopg.Error as exc:
            log.warning("TeslaMate's charge cost could not be corrected: %s", exc)
    return True


def _put_place_right(conn, row, location, locate):
    """The invoice's full address for an expense whose place is still the site's name. -> whether it changed."""
    if not (location and row["expense_id"]):
        return False
    lat, lon = _point(location, locate)
    return conn.execute("UPDATE garagebooks.expense SET place = %s, latitude = %s, longitude = %s, updated_at = now() "
                        "WHERE id = %s AND place = %s AND place <> %s", (location, lat, lon, row["expense_id"], row["site"], location)).rowcount == 1


def _point(site, locate):
    """-> (latitude, longitude) for a site's name, or (None, None)."""
    return (locate(site) if locate and site else None) or (None, None)


def _put_places_right(conn, locate):
    """A charge brought in before the site was its Location has the site as its vendor. Give it the Location (and its
    map point), and Tesla as the vendor, but only where the vendor is still exactly the site: a name the person gave it
    stays, and so does a Location they typed."""
    for row in conn.execute(
            "SELECT e.id, c.site, e.vendor FROM garagebooks.tesla_charge c JOIN garagebooks.expense e ON e.id = c.expense_id "
            "WHERE e.place IS NULL AND btrim(coalesce(c.site, '')) <> ''").fetchall():
        lat, lon = _point(row["site"], locate)
        conn.execute("UPDATE garagebooks.expense SET place = %s, latitude = coalesce(latitude, %s), longitude = coalesce(longitude, %s), "
                     "vendor = CASE WHEN vendor = %s THEN %s ELSE vendor END, updated_at = now() WHERE id = %s",
                     (row["site"], lat, lon, row["site"], VENDOR, row["id"]))


def _read_invoice(pdf):
    """What a charging invoice's text says -> {location, total} (see invoices.charging_details)."""
    return invoices.charging_details(invoices.extract_text(pdf))


def _with_gst(fees, total):
    """The amount to keep: the invoice's Total Amount, which includes the GST that the fees (Tesla's table) leave out.
    GST only adds, so a total below the fees is a misread and the fees stand."""
    return total if total is not None and (fees is None or total > fees) else fees


def _add_charge(conn, client, region, token, upload, car, charge, category, counts, locate=None):
    amount, ref_field, ref, expense_id, read = charge["amount"], None, None, None, False
    charge["place"] = charge["site"]
    if charge["invoice"]:
        try:
            pdf = client.invoice_pdf(region, token, charge["invoice"])
            details, read = _read_invoice(pdf), True
            charge["place"] = details["location"] or charge["site"]
            kept = upload(car["id"], charge["started_at"], VENDOR, amount, pdf)
        except TeslaError as exc:
            if isinstance(exc, SignInExpired):
                raise
            log.warning("Tesla invoice for session %s skipped: %s", charge["session_id"], exc)
            kept = None
        except Exception as exc:     # noqa: BLE001 - a storage that fails mustn't lose the charge; it is kept without a file
            log.warning("Tesla invoice for session %s couldn't be stored: %s", charge["session_id"], type(exc).__name__)
            kept = None
        if kept:
            ref_field, ref = kept
            counts["invoices"] += 1
    if amount is not None and amount > 0:
        expense_id = _link_expense(conn, car, charge, category, amount, ref_field, ref, locate)
    conn.execute(
        "INSERT INTO garagebooks.tesla_charge (session_id, car_id, started_at, site, kwh, amount, currency, invoice_id, expense_id, checked_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END) ON CONFLICT (session_id) DO NOTHING",
        (charge["session_id"], car["id"], charge["started_at"], charge["site"], charge["kwh"], amount,
         charge["currency"], charge["invoice"], expense_id, read))
    counts["new"] += 1


def _link_expense(conn, car, charge, category, amount, ref_field, ref, locate=None):
    """The expense for a charge: one already entered for the same amount close to its time gets the invoice (if it
    has none) rather than a twin; otherwise a new one. -> its id."""
    for twin in db.find_duplicates(conn, car["id"], charge["started_at"], amount, window_days=1):
        if ref_field and ref:
            db.attach_invoice(conn, car["id"], twin["id"], ref_field, ref)
        return twin["id"]
    # The vendor is who was paid; where it was goes in the notes (the app has no place field for a charge, and Tesla's
    # history has a site name, not coordinates).
    notes = "Tesla charging" + (f", {charge['kwh']} kWh" if charge["kwh"] else "") + f" (session {charge['session_id']})"
    lat, lon = _point(charge["place"], locate)
    values = {"car_id": car["id"], "category_id": category, "occurred_at": charge["started_at"], "amount": amount,
              "odometer_km": None, "vendor": VENDOR, "notes": notes, "place": charge["place"] or None,
              "latitude": lat, "longitude": lon,
              "invoice_url": ref if ref_field == "invoice_url" else None,
              "invoice_path": ref if ref_field == "invoice_path" else None}
    return db.insert_expense(conn, values)


def cost_state(invoiced, teslamate_cost):
    """Does TeslaMate's cost for a charge agree with its invoice? -> "match", "differs", or None where either is unknown."""
    if invoiced is None or teslamate_cost is None:
        return None
    return "match" if abs(Decimal(invoiced) - Decimal(teslamate_cost)) < Decimal("0.005") else "differs"


def check_text(state, invoiced, teslamate_cost, currency, corrected_from=None):
    """What an expense says about its Tesla charge: the invoice's figure beside TeslaMate's, and what it was corrected from."""
    parts = [f"Invoice {money_text(invoiced, currency)}"]
    if teslamate_cost is not None:
        parts.append(f"TeslaMate ${Decimal(teslamate_cost):.2f}" + (" ✓" if state == "match" else " ≠ invoice" if state == "differs" else ""))
    if corrected_from is not None:
        parts.append(f"corrected from {money_text(corrected_from, currency)} (GST added)")
    return " · ".join(parts)


def money_text(amount, currency):
    """An amount as the notes say it: its symbol where known, and its code (the dollars share a symbol), "$12.50 AUD"."""
    code = (currency or "").strip().upper()
    return f"{CURRENCY_SYMBOLS.get(code, '')}{Decimal(amount):.2f}" + (f" {code}" if code else "")


def _match_costs(conn, teslamate, car, write_cost, now):
    """Set TeslaMate's cost for this car's recent unmatched sessions. -> how many were set."""
    if not (write_cost and car["teslamate_car_id"] and teslamate.usable and teslamate.charging):
        return 0
    set_ = 0
    for row in conn.execute(
            "SELECT session_id, started_at, amount, currency, expense_id FROM garagebooks.tesla_charge "
            "WHERE car_id = %s AND teslamate_charge_id IS NULL AND amount > 0 AND created_at > %s",
            (car["id"], now - timedelta(days=RECHECK_DAYS))).fetchall():
        try:
            found = teslamate_match(conn, car["teslamate_car_id"], row["started_at"])
            if found is None or not _set_teslamate_cost(conn, found[0], row["amount"]):
                continue
        except psycopg.Error as exc:
            log.warning("TeslaMate's charge cost could not be set: %s", exc)
            return set_
        tm_id = found[0]
        conn.execute("UPDATE garagebooks.tesla_charge SET teslamate_charge_id = %s, cost_set_at = now() WHERE session_id = %s",
                     (tm_id, row["session_id"]))
        if row["expense_id"]:
            # TeslaMate's charge now carries the cost, so the expense keeps the invoice at nothing (or the totals would
            # count the charge twice) and says what was invoiced and which charge holds it.
            conn.execute("UPDATE garagebooks.expense SET amount = 0, teslamate_charge_id = %s, updated_at = now(), "
                         "notes = left(concat_ws(E'\\n', NULLIF(notes, ''), %s::text), 1000) WHERE id = %s",
                         (tm_id, f"Invoiced {money_text(row['amount'], row['currency'])}; the cost is held in TeslaMate's charge {tm_id}.", row["expense_id"]))
        set_ += 1
    return set_


def sync_service(conn, client, region, token, teslamate=None, now=None):
    """Bring each car's finished Tesla service visits in as Service expenses: amount is the final invoice's
    total (0.00 for warranty or goodwill work), notes the work done, and the service items the work mentions
    ticked. A visit is added once. -> a few words for the Jobs page."""
    category = db.service_category_id(conn)
    if category is None:
        raise TeslaError("There is no Service category to add visits to.")
    names = {i["name"]: i["id"] for i in db.service_items(conn)}
    added = 0
    for car in _cars_with_vin(conn, teslamate):
        have = {r["visit_id"] for r in conn.execute("SELECT visit_id FROM garagebooks.tesla_service_visit WHERE car_id = %s", (car["id"],))}
        latest = conn.execute("SELECT max(completed_at) AS t FROM garagebooks.tesla_service_visit WHERE car_id = %s", (car["id"],)).fetchone()["t"]
        for summary in client.service_visits(region, token, car["vin"], latest and latest - timedelta(days=2)):
            vid = str(summary["service_visit_id"])
            if vid in have:
                continue
            visit = visit_of(summary, client.service_visit(region, token, car["vin"], vid))
            if visit["completed_at"] is None:
                continue
            work = "; ".join(dict.fromkeys(visit["work"]))
            expense_id = db.insert_expense(conn, {
                "car_id": car["id"], "category_id": category, "occurred_at": visit["completed_at"],
                "amount": visit["amount"], "odometer_km": None,
                "vendor": visit["location"] or VISIT_NAMES.get(visit["visit_type"], "Tesla service"),
                "notes": (f"Tesla service visit {vid}" + (f": {work}" if work else "") + (" (no charge)" if visit["free"] else ""))[:1000],
                "invoice_url": None, "invoice_path": None})
            db.set_expense_services(conn, expense_id, [names[n] for n in invoices.service_items_in(work_text(visit["work"]), list(names))])
            conn.execute("INSERT INTO garagebooks.tesla_service_visit (visit_id, car_id, completed_at, visit_type, status, expense_id) "
                         "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (visit_id) DO NOTHING",
                         (vid, car["id"], visit["completed_at"], visit["visit_type"], visit["status"], expense_id))
            added += 1
    return f"{added} new service visits"


__all__ = ["link_vehicles", "Fleet", "TeslaError", "NotConnected", "SignInExpired", "sync_charging", "sync_service"]
