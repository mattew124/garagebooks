"""Claims: sending an expense and its invoice to a claims connector, a small service that knows how to
claim it from the owner's salary packaging provider (protocol v1: docs/claims-connector.md).

Nothing here touches the database or Flask. It is the client for the connector, and the rules for which
expenses can be claimed. The whole feature is off unless CLAIMS_CONNECTOR_URL is set.
"""

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlparse

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from . import lease

log = logging.getLogger("garagebooks.claims")

# The provider's budget pools that are claimed back by hand. The lease payment is paid by the provider.
CLAIMABLE_POOLS = ("fuel_charging", "tyres", "maintenance", "insurance", "registration", "other")
MAX_INVOICE_BYTES = 10 * 1024 * 1024
# A connector drives a browser, and a call can take a minute. Gunicorn's own timeout (gunicorn.conf.py)
# is longer, so the page shows this module's message rather than a killed worker.
TIMEOUT_SECONDS = 150
SYNC_TIMEOUT_SECONDS = 900   # a full history sync; it runs in the background, not in a web request
# What the connector may ask for in a 422, and how each is typed. Anything else is ignored.
FIELD_KEYS = ("policy_number", "start", "end", "description", "provider", "invoice_date")
# What a registration renewal request takes: the renewal notice's own figures, and who is renewing.
RENEWAL_FIELD_LABELS = {"card_payment_ref": "Card payment reference", "bpay_biller_code": "BPAY biller code",
                        "bpay_ref": "BPAY reference", "ctp_gst": "GST on the CTP insurance",
                        "customer_number": "Customer number", "licence_number": "Driver licence number"}
# How an expense goes to the provider: claimed back once paid, or (a registration only) the provider asked to pay it.
METHODS = ("reimburse", "renewal")
RENEWAL_POOL = "registration"
DECLARATION_LIMIT = 6000
FIELD_TYPES = ("date", "text")
SIGNIN_STATES = ("idle", "starting", "code_needed", "checking", "signed_in", "failed")
FIELD_LIMIT = 500
# The signed token (docs/claims-connector.md, "Authorising requests"): short-lived, one per request.
TOKEN_ISSUER, TOKEN_AUDIENCE, TOKEN_LIFETIME = "garagebooks", "claims-connector", 60
MAX_MONEY = Decimal(10) ** 10   # what numeric(12, 2) can hold, with room: a bigger figure is not a money value


CODE_IN_TEXT = re.compile(r"(?<!\d)\d{6}(?!\d)")
MAIL_CLOCK_SLACK = timedelta(seconds=5)   # the mailbox's clock and the connector's are not the same clock


DEFAULT_MAIL_WORD = "smart"   # the provider's code emails come from "Microsoft on behalf of Smart", subject "Smart account email verification code"


def mail_word(saved):
    """The word to look for in the sender or subject: the saved one, or the default when it is blank or still the
    old default 'smartsalary', which the provider's emails no longer contain."""
    word = (saved or "").strip()
    return DEFAULT_MAIL_WORD if word.lower() in ("", "smartsalary") else word


def mail_from_sender(message, sender_hint):
    """True when the hint (spaces and case ignored) appears in the email's sender name, sender address or subject."""
    hint = "".join((sender_hint or "").lower().split())      # spaces and case don't matter: "smartsalary" finds "Smart Salary"
    address = ((message.get("from") or {}).get("emailAddress") or {})
    who = "".join(f"{address.get('name', '')} {address.get('address', '')} {message.get('subject', '')}".lower().split())
    return bool(hint) and hint in who


def code_from_mail(messages, since, sender_hint, read):
    """The provider's sign-in code from the connected mailbox, or None: -> (message id, digits).

    `messages` are Graph emails, newest first; `since` is when the connector asked for the code (its sign-in
    state's `since`); `sender_hint` is a word (the app uses 'smart' when none is given) that must appear
    in the sender's name or address or in the subject, ignoring spaces and case. The match is loose on purpose,
    so a provider changing its sender or wording doesn't stop it; the real test is the body, which must hold
    exactly one six-digit number. Only emails received after `since` are opened (`read(id)` gives the text)."""
    try:
        floor = datetime.fromisoformat(str(since)) - MAIL_CLOCK_SLACK
    except ValueError:
        return None
    if not (sender_hint or "").strip() or floor.tzinfo is None:
        return None
    for message in messages:
        try:
            when = datetime.fromisoformat(str(message.get("receivedDateTime", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None or when < floor or not mail_from_sender(message, sender_hint) or not message.get("id"):
            continue
        codes = CODE_IN_TEXT.findall(str(read(message["id"]) or ""))
        if len(codes) == 1:
            return message["id"], codes[0]
    return None


class ConnectorError(Exception):
    """The connector couldn't be reached, or answered with something that isn't protocol v1."""

    def __init__(self, user_message):
        super().__init__(user_message)
        self.user_message = user_message


@dataclass
class Reply:
    status: int
    body: dict

    @property
    def ok(self):
        return self.status == 200 and self.body.get("ok") is True

    @property
    def error(self):
        return text(self.body.get("error")) or f"The connector answered {self.status}."

    @property
    def needs_signin(self):
        return self.status == 409 and self.body.get("needs") == "signin"

    @property
    def needs_fields(self):
        """-> [{key, label, type}] the connector wants filled in, or [] (a 422 without usable fields too)."""
        if self.status != 422:
            return []
        return [{"key": item["key"], "label": text(item.get("label")) or item["key"],
                 "type": item.get("type") if item.get("type") in FIELD_TYPES else "text"}
                for item in self.body.get("needs_fields") or []
                if isinstance(item, dict) and item.get("key") in (*FIELD_KEYS, *RENEWAL_FIELD_LABELS)]


def b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def thumbprint(public_key):
    """A public key's RFC 7638 JWK thumbprint: the `kid` of the tokens it verifies, which the connector works out for
    itself from its copy of the key. SHA-384 for a P-384 key (the ISM's minimum), SHA-256 for Ed25519 (RFC 8037)."""
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        numbers = public_key.public_numbers()
        x, y = (b64url(n.to_bytes(48, "big")) for n in (numbers.x, numbers.y))
        return b64url(hashlib.sha384(f'{{"crv":"P-384","kty":"EC","x":"{x}","y":"{y}"}}'.encode()).digest())
    raw = public_key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url(hashlib.sha256(b'{"crv":"Ed25519","kty":"OKP","x":"' + b64url(raw).encode() + b'"}').digest())


def text(value, limit=2000):
    """Whatever the connector sent as a plain, bounded string (None for anything else)."""
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return None


def number(value):
    """A money value from the connector as a Decimal to the cent, or None."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = Decimal(str(value))
        if not out.is_finite() or abs(out) >= MAX_MONEY:
            return None
        return out.quantize(Decimal("0.01"))
    except ArithmeticError:
        return None


class Connector:
    """The client. `url` has no trailing /v1. With `key_file` (a P-384 private key in PEM form, or an Ed25519 one
    while keys are rotated, read at each
    request so it can be rotated without a restart) every request carries a fresh signed token. Otherwise
    (deprecated) it sends the shared `token`, or the one in the file `token_file`."""

    def __init__(self, url, token=None, token_file=None, timeout=TIMEOUT_SECONDS, key_file=None):
        self.url = url.rstrip("/")
        self.token, self.token_file, self.key_file, self.timeout = token, token_file, key_file, timeout
        self.kid = None          # of the key last used, for the message on a refusal

    def _signed(self):
        """A new token, valid for a minute, signed with the key file's key."""
        try:
            with open(self.key_file, "rb") as handle:
                pem = handle.read()
        except OSError as exc:
            raise ConnectorError("The claims connector's signing key file can't be read. "
                                 "Check CLAIMS_CONNECTOR_KEY_FILE.") from exc
        not_usable = ConnectorError("The claims connector's signing key file isn't an unencrypted P-384 private key "
                                    "in PEM form (or an Ed25519 one). Check CLAIMS_CONNECTOR_KEY_FILE.")
        try:
            key = serialization.load_pem_private_key(pem, password=None)
        except (ValueError, TypeError) as exc:
            raise not_usable from exc
        if isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP384R1):
            algorithm = "ES384"
        elif isinstance(key, ed25519.Ed25519PrivateKey):
            algorithm = "EdDSA"
        else:
            raise not_usable
        if algorithm == "EdDSA" and not warned_ed25519:
            warned_ed25519.append(True)
            log.warning("The claims connector's signing key (CLAIMS_CONNECTOR_KEY_FILE) is Ed25519, which the ISM does "
                        "not approve: replace it with a P-384 key (docs: Claims connector, Authorising requests).")
        self.kid = thumbprint(key.public_key())
        now = int(time.time())
        return jwt.encode({"iss": TOKEN_ISSUER, "aud": TOKEN_AUDIENCE, "iat": now, "exp": now + TOKEN_LIFETIME,
                           "jti": secrets.token_urlsafe(16)}, key, algorithm=algorithm, headers={"kid": self.kid})

    def _token(self):
        if self.key_file:
            return self._signed()
        if self.token_file:
            try:
                with open(self.token_file, encoding="utf-8") as handle:
                    return handle.read().strip()
            except OSError as exc:
                raise ConnectorError("The claims connector's token file can't be read. "
                                     "Check CLAIMS_CONNECTOR_TOKEN_FILE.") from exc
        return (self.token or "").strip()

    def _refused(self):
        if self.key_file:
            return ConnectorError(
                "The claims connector refused the signed token. Check that CLAIMS_CONNECTOR_KEY_FILE is the key "
                f"whose public key the connector lists (key id {self.kid}), and that the clocks of both machines "
                "are right.")
        return ConnectorError("The claims connector refused the token. Check CLAIMS_CONNECTOR_TOKEN.")

    def call(self, method, path, body=None, timeout=None):
        """-> Reply. A connector's own error answers (4xx, 5xx with a JSON body) are replies, not exceptions."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # nosec B310 - the URL is the installer's own CLAIMS_CONNECTOR_URL, http(s) only
            f"{self.url}/v1/{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {self._token()}", "Accept": "application/json",
                     **({"Content-Type": "application/json"} if data is not None else {})})
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as resp:  # nosec B310 - see above
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        except TimeoutError as exc:
            raise ConnectorError("The claims connector took too long to answer. The claim may still have "
                                 "gone through at the provider: check there before trying again.") from exc
        except (urllib.error.URLError, OSError) as exc:
            log.warning("claims connector unreachable: %s", getattr(exc, "reason", exc))
            raise ConnectorError("The claims connector can't be reached. Check that it is running and that "
                                 "CLAIMS_CONNECTOR_URL is right.") from exc
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            if status in (401, 403):
                raise self._refused()
            raise ConnectorError(f"The claims connector answered {status} with something other than JSON.")
        if status in (401, 403):
            raise self._refused()
        return Reply(status, parsed)

    def profile(self):
        """The values the provider holds about the person, to fill forms with."""
        return self.call("GET", "profile")

    def form(self, url):
        """The provider's blank form at `url`, fetched by the connector (with its sign-in)."""
        return self.call("POST", "form", {"url": url})

    def health(self, timeout=None):
        return self.call("GET", "health", timeout=timeout)

    def transactions(self, cars, since=None):
        """The provider's claim and transaction history from `since` (a date; the connector chooses when None),
        with each row's car given as one of `cars` ([{id, name, make, model}]) where the connector can tell.
        The provider's own site is slow (minutes for years of history), so this waits much longer than the rest."""
        body = {"cars": list(cars), **({"since": since.isoformat()} if since else {})}
        return self.call("POST", "transactions", body, timeout=SYNC_TIMEOUT_SECONDS)

    def deductions(self, cars, since=None):
        """The salary the provider took for the package from `since` (a date; the connector chooses when None): a row
        for each benefit, car and pay date (docs/claims-connector.md, POST /v1/deductions). Read only. A connector
        that only knows claims answers 404."""
        body = {"cars": list(cars), **({"since": since.isoformat()} if since else {})}
        return self.call("POST", "deductions", body, timeout=SYNC_TIMEOUT_SECONDS)

    def budgets(self, cars):
        """Each car's yearly budget pools as the provider holds them now (docs/claims-connector.md, POST
        /v1/budgets). Read only. A connector that doesn't offer it answers 404."""
        return self.call("POST", "budgets", {"cars": list(cars)}, timeout=SYNC_TIMEOUT_SECONDS)

    def preview(self, expense, invoice):
        return self.call("POST", "preview", {"expense": expense, "invoice": invoice})

    def submit(self, expense, invoice):
        return self.call("POST", "submit", {"expense": expense, "invoice": invoice, "confirm": True})

    def renewal_preview(self, expense, invoice):
        """A registration the provider is to pay. Its own calls, so a connector that only knows claims answers
        404 and can never take it for money to pay back."""
        return self.call("POST", "renewal/preview", {"expense": expense, "invoice": invoice})

    def renewal_submit(self, expense, invoice):
        return self.call("POST", "renewal/submit",
                         {"expense": expense, "invoice": invoice, "confirm": True, "accept_declaration": True})

    def balance(self):
        """What the provider says can be reimbursed now, read live: 409 needs signin when its session has lapsed. A
        connector without the call answers 404."""
        return self.call("GET", "balance", timeout=60)

    def status(self, provider_ids):
        return self.call("POST", "status", {"provider_ids": list(provider_ids)})

    def session(self):
        """The connector's saved provider session (an opaque string, as sensitive as the password): never log it."""
        return self.call("GET", "session", timeout=30)

    def restore_session(self, session):
        """Give the connector a session it kept before. It is installed only when asked, and never over a live one."""
        return self.call("PUT", "session", {"session": session}, timeout=30)

    def signin(self, channel="sms"):
        return self.call("POST", "signin", {"channel": channel})

    def signin_code(self, code):
        return self.call("POST", "signin/code", {"code": code})


warned_legacy = []   # the deprecation is logged once per process
warned_ed25519 = []  # so is the Ed25519 key's


def from_env(environ=os.environ):
    """The connector the installer configured, or None (the feature is then invisible)."""
    url = (environ.get("CLAIMS_CONNECTOR_URL") or "").strip()
    if not url:
        return None
    if urlparse(url).scheme not in ("http", "https") or not urlparse(url).netloc:
        raise RuntimeError("CLAIMS_CONNECTOR_URL must be an http:// or https:// address, such as http://host:8765")
    key_file = (environ.get("CLAIMS_CONNECTOR_KEY_FILE") or "").strip() or None
    token_file = (environ.get("CLAIMS_CONNECTOR_TOKEN_FILE") or "").strip() or None
    token = environ.get("CLAIMS_CONNECTOR_TOKEN")
    if key_file:
        if token or token_file:
            log.warning("CLAIMS_CONNECTOR_KEY_FILE is set, so CLAIMS_CONNECTOR_TOKEN and CLAIMS_CONNECTOR_TOKEN_FILE "
                        "are ignored. Remove them.")
        return Connector(url, key_file=key_file)
    if ((token or "").strip() or token_file) and not warned_legacy:
        warned_legacy.append(True)
        log.warning("CLAIMS_CONNECTOR_TOKEN and CLAIMS_CONNECTOR_TOKEN_FILE are deprecated: switch to "
                    "CLAIMS_CONNECTOR_KEY_FILE, which signs a fresh token for every request.")
    return Connector(url, token=token, token_file=token_file)


def covered(spans, car_id, day):
    """Does a lease of this car cover the day? `spans` maps car id to [(start, end)] (both ends included)."""
    return any(start <= day <= end for start, end in spans.get(car_id, ()))


def per_km_blocks(spans, row, day):
    """Is this expense (a row of db.list_expenses) one paid for by the kilometre instead: dated in such days (`spans`,
    db.per_km_spans) and not petrol, which a plug-in hybrid still claims?"""
    return covered(spans, row["car_id"], day) and not (row["has_litres"] or row["litres"] is not None)


def claimable(pool, amount, has_lease, claimed, per_km=False):
    """May this expense be claimed? Nothing in the way (block_reason) and not claimed already."""
    return block_reason(pool, amount, has_lease, per_km) is None and not claimed


def ready_ids(rows, spans, per_km, tz):
    """Ids of the expenses among `rows` (as db.list_expenses gives them) that can be claimed now: in a claimable pool,
    money spent, inside a lease of the car, and neither claimed from here nor found in the provider's history.
    `spans` is db.lease_spans(), `per_km` db.per_km_spans(); `tz` is the time zone an expense's day is read in."""
    found = set()
    for r in rows:
        day = r["occurred_at"].astimezone(tz).date()
        if claimable(r["budget_pool"], r["amount"], covered(spans, r["car_id"], day),
                     r["claim_provider_id"] is not None or r["provider_matched"], per_km_blocks(per_km, r, day)):
            found.add(r["id"])
    return found


def expense_payload(row, local_day, fields=None):
    """The EXPENSE object of the protocol, from an expense row (db.get_expense). `local_day` is the date
    in APP_TZ. Only fields the owner or the connector asked for are sent."""
    return {"id": row["id"],
            "car": {"id": row["car_id"], "name": row["car_name"], "make": row.get("car_make"),
                    "model": row.get("car_model")},
            "pool": row["budget_pool"], "category": row["category"], "date": local_day.isoformat(),
            "amount": float(row["amount"]), "vendor": row["vendor"], "notes": row["notes"],
            "fields": {k: v for k, v in (fields or {}).items() if v}}


def stored_fields(row, method="reimburse"):
    """The protocol fields an expense already holds. To claim it back: the GST stated on its document, and the
    period an insurance policy or a registration covers. For a renewal request: the notice's payment references
    and its GST, which on a registration is the CTP insurance's."""
    out = {}
    if method == "renewal":
        out = {key: row[key] for key in ("card_payment_ref", "bpay_biller_code", "bpay_ref") if row.get(key)}
        if row.get("gst_amount") is not None:
            out["ctp_gst"] = f"{row['gst_amount']:.2f}"
        return out
    if row.get("gst_amount") is not None:
        out["gst"] = f"{row['gst_amount']:.2f}"
    for key, column in (("start", "period_start"), ("end", "period_end")):
        if row.get(column):
            out[key] = row[column].isoformat()
    return out


def invoice_payload(name, content, content_type="application/pdf"):
    return {"name": name, "content_type": content_type, "data_base64": base64.b64encode(content).decode("ascii")}


def clean_renewal_fields(form):
    """What the claim page's form sent for a renewal request -> (fields, errors). The CTP GST is a money value."""
    out, errors = {}, []
    for key in RENEWAL_FIELD_LABELS:
        value = (form.get(f"field_{key}") or "").strip()[:FIELD_LIMIT]
        if value:
            out[key] = value
    if "ctp_gst" in out:
        amount = number(out["ctp_gst"].replace("$", "").replace(",", ""))
        if amount is None or amount < 0:
            errors.append("The GST on the CTP insurance must be an amount such as 12.34.")
        else:
            out["ctp_gst"] = str(amount)
    return out, errors


def declaration_text(value):
    """The provider's declaration as the page shows it: its lines kept, bounded. None if there is none."""
    return text(value, DECLARATION_LIMIT)


def clean_fields(form):
    """What the claim page's form sent for the connector's fields -> (fields, errors). Known keys only,
    trimmed and bounded. GST is a money value, or blank to leave it to the connector."""
    out, errors = {}, []
    for key in FIELD_KEYS:
        value = (form.get(f"field_{key}") or "").strip()[:FIELD_LIMIT]
        if value:
            out[key] = value
    gst = (form.get("field_gst") or "").strip().replace("$", "").replace(",", "")
    if gst:
        amount = number(gst)
        if amount is None or amount < 0:
            errors.append("GST must be an amount such as 12.34, or left empty.")
        else:
            out["gst"] = str(amount)
    return out, errors


# ---- the claims page: where each expense stands, and the provider's transaction history ----------------------

TRANSACTION_KINDS = ("claim_payment", "per_km_charging", "direct_payment", "other")
MAX_TRANSACTIONS = 20000


PER_KM_REASON = ("home charging is claimed per kilometre in this FBT year, so charging expenses aren't claimed: the "
                 "odometer declarations are")


def block_reason(pool, amount, has_lease, per_km=False):
    """Why an expense can't be claimed (a phrase), or None. Whether it was claimed already is not asked here."""
    if pool not in CLAIMABLE_POOLS:
        return "its category isn't one of the provider's claimable budget pools"
    if amount is None or amount <= 0:
        return "only money spent can be claimed, not a refund"
    if not has_lease:
        return "no lease for this car covers its date"
    if per_km and pool == "fuel_charging":
        return PER_KM_REASON
    return None


def expense_state(pool, amount, has_lease, claimed, provider_matched, per_km=False):
    """-> (state, reason): 'claimed' (claimed from here, or the provider's claim history has it), 'ready' (can be
    claimed now) or 'blocked' (with the reason)."""
    if claimed or provider_matched:
        return "claimed", None
    reason = block_reason(pool, amount, has_lease, per_km)
    return ("blocked", reason) if reason else ("ready", None)


def reimbursement(expected, received):
    """Has the provider paid a claim in full? -> (state, difference): 'paid', 'part' (received something, less than
    expected), 'unpaid' (nothing yet) or 'over' (more than expected). A cent either way is rounding."""
    expected, received = Decimal(expected or 0), Decimal(received or 0)
    gap = (expected - received).quantize(Decimal("0.01"))
    if received <= 0:
        return "unpaid", expected
    if gap > Decimal("0.01"):
        return "part", gap
    if gap < Decimal("-0.01"):
        return "over", -gap
    return "paid", Decimal(0)


def clean_transaction(item, car_ids):
    """One row of the connector's transaction list as the cache keeps it, or None if it is unusable.
    `car_ids` is the set of car ids the app has: a car the app doesn't know is dropped to None."""
    if not isinstance(item, dict):
        return None
    provider_id = text(item.get("provider_id"), 200)
    amount = number(item.get("amount"))
    try:
        day = date.fromisoformat(str(item.get("date"))[:10])
    except ValueError:
        return None
    if not provider_id or amount is None:
        return None
    car_id = item.get("car_id")
    return {"provider_id": provider_id, "occurred_on": day, "amount": amount, "gst": number(item.get("gst")),
            "type": text(item.get("type"), 200), "status": text(item.get("status"), 200),
            "description": text(item.get("description"), 500), "payee": text(item.get("payee"), 300),
            "kind": item.get("kind") if item.get("kind") in TRANSACTION_KINDS else "other",
            "car_id": car_id if isinstance(car_id, int) and not isinstance(car_id, bool) and car_id in car_ids else None,
            "claim_provider_id": text(item.get("claim_provider_id"), 200), "reference": text(item.get("reference"), 200)}


def clean_deduction(item, car_ids):
    """One row of the connector's deductions as the provider check reads it, or None if it is unusable:
    {day, amount, code (the benefit code, upper case), tax ('pre', 'post' or None), car_id}. A car the app doesn't know is None."""
    if not isinstance(item, dict):
        return None
    amount = number(item.get("amount"))
    try:
        day = date.fromisoformat(str(item.get("date"))[:10])
    except ValueError:
        return None
    if amount is None:
        return None
    word = (text(item.get("tax_type"), 50) or "").lower().replace("-", "").replace(" ", "")
    car_id = item.get("car_id")
    return {"day": day, "amount": amount, "code": (text(item.get("benefit_code"), 50) or "").upper(),
            "tax": {"pretax": "pre", "posttax": "post"}.get(word),
            "car_id": car_id if isinstance(car_id, int) and not isinstance(car_id, bool) and car_id in car_ids else None}


def clean_budget(item, car_ids):
    """One row of the connector's budgets, or None if it is unusable: {car_id, pool (one of lease.POOLS),
    amount, year_start (the first day of the provider's budget year, or None)}."""
    if not isinstance(item, dict):
        return None
    amount, car_id, pool = number(item.get("yearly_amount")), item.get("car_id"), item.get("pool")
    if amount is None or amount < 0 or not isinstance(car_id, int) or car_id not in car_ids or pool not in lease.POOLS:
        return None
    try:
        start = date.fromisoformat(str(item.get("fbt_year_start"))[:10])
    except ValueError:
        start = None
    return {"car_id": car_id, "pool": pool, "amount": amount, "year_start": start}


def provider_pay(rows, car_id, day):
    """What the provider took on one pay date for a car: {posttax, gst, pretax, fee}, from clean_deduction rows. The
    post-tax and pre-tax parts are the car's LEASE lines, the GST its CONTRIBGST line and the fee the package's
    ADMIN FEE line (it belongs to no car). A line whose tax type the provider doesn't give is left out of both parts."""
    out = {"posttax": Decimal("0.00"), "gst": Decimal("0.00"), "pretax": Decimal("0.00"), "fee": Decimal("0.00")}
    for r in rows:
        if r["day"] != day:
            continue
        if r["code"] == "ADMIN FEE" and r["car_id"] is None:
            out["fee"] += r["amount"]
        elif r["car_id"] == car_id and r["code"] == "CONTRIBGST":
            out["gst"] += r["amount"]
        elif r["car_id"] == car_id and r["code"] == "LEASE" and r["tax"]:
            out[r["tax"] + "tax"] += r["amount"]
    return out


def match_by_figures(lines, expenses, days=0, tolerance=Decimal(0)):
    """Pair each claim line (or payment) with the one expense it must be: the same car (or any, if the connector
    couldn't say), within `days` of its day, and within `tolerance` (a fraction, 0.15 = 15%) of its amount. Only a
    pair where exactly one expense fits the line and exactly one line fits the expense is made: anything ambiguous
    is left alone. `lines`, `expenses`: [(id, car_id, day, amount)] -> {line id: expense id}."""
    def fits(line, exp):
        (_l, lcar, lday, lamount), (_e, ecar, eday, eamount) = line, exp
        return ((lcar is None or lcar == ecar) and abs((lday - eday).days) <= days
                and abs(abs(lamount) - abs(eamount)) <= abs(eamount) * Decimal(tolerance))
    fitting = {ln[0]: [e[0] for e in expenses if fits(ln, e)] for ln in lines}
    wanted = defaultdict(list)
    for lid, eids in fitting.items():
        for eid in eids:
            wanted[eid].append(lid)
    return {lid: eids[0] for lid, eids in fitting.items() if len(eids) == 1 and len(wanted[eids[0]]) == 1}


def clean_claim_line(item, car_ids):
    """One claim line of the connector's claim history as the cache keeps it, or None if it is unusable."""
    if not isinstance(item, dict):
        return None
    provider_id = text(item.get("provider_id"), 200)
    amount = number(item.get("amount"))
    try:
        day = date.fromisoformat(str(item.get("date"))[:10])
    except ValueError:
        return None
    if not provider_id or amount is None:
        return None
    try:
        paid = date.fromisoformat(str(item.get("paid_date"))[:10]) if item.get("paid_date") else None
    except ValueError:
        paid = None
    car_id = item.get("car_id")
    return {"provider_id": provider_id, "line_id": text(item.get("line_id"), 200) or "", "reference": text(item.get("reference"), 200),
            "occurred_on": day, "amount": amount, "approved_amount": number(item.get("approved_amount")),
            "status": text(item.get("status"), 200), "paid_date": paid, "description": text(item.get("description"), 500),
            "car_id": car_id if isinstance(car_id, int) and not isinstance(car_id, bool) and car_id in car_ids else None}
