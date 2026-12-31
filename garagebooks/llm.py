"""Reading what the built-in rules couldn't, with an LLM (Google Gemini): off unless the owner turns it on in Settings.

Only the text already read from the document is sent, never the file, and only after `redact` has taken out card,
terminal, approval and account numbers. Only the fields the rules left blank are asked for, and an answer is only
believed where `checked` finds it plausible: a figure must be printed in the text, litres times the price must come
to the amount, a date can't be in the future, a category must be one the owner has.
"""

import base64
import contextlib
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from cryptography.fernet import InvalidToken

from .errors import UserError
from .validation import MAX_AMOUNT, MAX_ODOMETER

API = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
PROVIDERS = {"gemini": "Google Gemini"}
TIMEOUT = 30
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")

# What may be asked for, as the question puts it.
FIELDS = {
    "date": "the date of the sale or invoice, as YYYY-MM-DD (dates on Australian documents are day/month/year)",
    "time": "the time of the sale, as HH:MM on a 24-hour clock",
    "vendor": "the business the money was paid to, as it is known: its brand or trading name only, never a suburb or town",
    "amount": "the total paid, including GST, as a number",
    "category": "which of these categories it is: {categories}",
    "litres": "the litres of fuel bought, as a number",
    "unit_price": "the fuel's price per litre in dollars, as a number",
    "fuel_grade": "which of these fuel types the receipt names: {fuel_types}",
    "address": "the street address of the business where the sale was made, as printed (number, street, suburb, state)",
    "odometer_km": "the car's odometer in kilometres, as a whole number",
}


# Google's free tiers allow few requests, so a photo is asked about once, and after "quota used up" nothing is sent for a while.
PAUSE_SECONDS = 900
PAUSED = {}              # provider name -> time.monotonic() until which it isn't asked
PHOTO_ANSWERS = {}       # (hash of the photo, fields asked) -> the answer as given, newest last
PHOTO_ANSWERS_KEPT = 32


class LlmError(UserError):
    """The LLM couldn't be asked or gave no usable answer; the message is for the owner (it never holds the key)."""


# ---- what is sent ----------------------------------------------------------------------------------------------

# Lines that carry a payment's or a terminal's identifiers, which nothing here needs: dropped whole.
_SECRET_LINE = re.compile(
    r"\b(?:ARQC|APSN|ATC|AID|TVR|TSI|CVM|MID|TID|RRN|STAN|AUTH(?:ORI[SZ]ATION)?|APPR(?:OVAL)?|POS\s+REF|TRANS(?:ACTION)?\s*(?:ID|NO|#)"
    r"|CARD\s*(?:NO|NUMBER|#)|PAN|ACC(?:OUN)?T\s*(?:NO|NUMBER|#)|ACCOUNT\s+\d|BSB|MEMBER\s*(?:NO|NUMBER|#)|LOYALTY)\b", re.I)
_MASKED_CARD = re.compile(r"[*xX•#]{2,}[\s*xX•#-]*\d{2,4}")
_LONG_NUMBER = re.compile(r"(?<![\d.])\d(?:[ -]?\d){8,}(?![\d.])")        # 9+ digits: card, account, phone, ABN
_HEX_CODE = re.compile(r"\b(?=[0-9A-F]*\d)(?=[0-9A-F]*[A-F])[0-9A-F]{10,}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def redact(text):
    """`text` without what identifies a card, an account or a person: lines of payment and terminal codes go, and
    long numbers, masked card numbers, codes and email addresses are blanked. The sale itself (who, what, how
    much, when) stays."""
    lines = [line for line in text.splitlines() if not _SECRET_LINE.search(line)]
    out = "\n".join(lines)
    for pattern, blank in ((_EMAIL, "[email]"), (_MASKED_CARD, "[card]"), (_HEX_CODE, "[code]"), (_LONG_NUMBER, "[number]")):
        out = pattern.sub(blank, out)
    return out


def _asked(wanted, categories, fuel_types):
    return "\n".join(f'- "{f}": ' + FIELDS[f].format(categories="; ".join(categories), fuel_types="; ".join(fuel_types))
                     for f in wanted)


def question(text, wanted, categories, fuel_types=()):
    """The prompt: the wanted fields, how to give them, and the redacted text."""
    asked = _asked(wanted, categories, fuel_types)
    return ("You read Australian receipts and invoices for a car's expense log. The text below was read from one "
            "by OCR, so it may have mistakes; card and account numbers were removed on purpose.\n"
            "Answer with one JSON object holding only these keys:\n" + asked + "\n"
            "Give each value as a string, or null when the text doesn't state it. Never guess, and never work a figure "
            "out: give only what is printed.\n\n----- document text -----\n" + redact(text))


def photo_question(wanted, categories, fuel_types=()):
    """The prompt for a photo: the wanted fields and how to give them. The picture is not redacted, so only what the
    receipt is for is asked."""
    asked = _asked(wanted, categories, fuel_types)
    return ("You read Australian receipts and invoices for a car's expense log. The attached photo is of one; it may be "
            "small, blurred or at an angle.\nAnswer with one JSON object holding only these keys:\n" + asked + "\n"
            "Give each value as a string, or null when the photo doesn't show it. Never guess, and never work a figure "
            "out: give only what is printed.")


# ---- asking Gemini ---------------------------------------------------------------------------------------------

def http(method, url, data=None, headers=None, timeout=TIMEOUT):
    """-> (status, parsed JSON body). Raises LlmError when Gemini can't be reached."""
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - a fixed https address (API above)
            status, body = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LlmError(f"Couldn't reach Gemini: {getattr(exc, 'reason', exc)}") from None
    try:
        return status, json.loads(body or b"{}")
    except ValueError:
        return status, {}


_REFUSALS = {
    400: "Gemini refused the request: check the API key under Settings, Reading with AI",
    401: "Gemini refused the API key: check it under Settings, Reading with AI",
    403: "Gemini refused the API key: check it under Settings, Reading with AI",
    404: "Gemini doesn't know that model: press Test under Settings, Reading with AI to see the ones the key can use",
    429: "Gemini's quota is used up for now (the free tier allows a few requests a minute); try again later",
}


class Gemini:
    name = "Gemini"

    def __init__(self, api_key, model, transport=None):
        self.api_key, self.model, self.transport = api_key, model or DEFAULT_MODEL, transport or http

    def _call(self, method, path, body=None):
        if PAUSED.get(self.name, 0) > time.monotonic():
            minutes = max(1, round((PAUSED[self.name] - time.monotonic()) / 60))
            raise LlmError(f"Gemini's quota was used up a moment ago, so nothing is sent for about {minutes} more minutes")
        headers = {"x-goog-api-key": self.api_key}        # in a header, so it is never in an address or a log line
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, got = self.transport(method, API + path, json.dumps(body).encode() if body is not None else None,
                                     headers, TIMEOUT)
        if status == 429:
            PAUSED[self.name] = time.monotonic() + PAUSE_SECONDS
        if status != 200:
            said = got.get("error", {}).get("message", "") if isinstance(got, dict) else ""
            if status == 400 and "api key" not in said.lower():
                raise LlmError(f"Gemini refused the request ({status})")
            raise LlmError(_REFUSALS.get(status, f"Gemini is unavailable just now ({status}); try again later"))
        return got

    def read(self, text, wanted, categories, fuel_types=()):
        """-> {field: the answer as given}, for the `wanted` fields of FIELDS. Raises LlmError."""
        return self._ask([{"text": question(text, wanted, categories, fuel_types)}], wanted)

    def read_photo(self, jpeg, wanted, categories, fuel_types=()):
        """-> {field: the answer as given}, read from a JPEG of the document. The same photo is asked about once: a second
        time the first answer is given. Raises LlmError."""
        key = (hashlib.sha256(jpeg).hexdigest(), tuple(wanted))
        if key in PHOTO_ANSWERS:
            return PHOTO_ANSWERS[key]
        found = self._ask([{"text": photo_question(wanted, categories, fuel_types)},
                           {"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}}], wanted)
        PHOTO_ANSWERS[key] = found
        while len(PHOTO_ANSWERS) > PHOTO_ANSWERS_KEPT:
            del PHOTO_ANSWERS[next(iter(PHOTO_ANSWERS))]
        return found

    def _ask(self, parts, wanted):
        body = {"contents": [{"role": "user", "parts": parts}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0}}
        got = self._call("POST", f"/models/{self.model}:generateContent", body)
        try:
            answer = "".join(p.get("text", "") for p in got["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError, TypeError):
            raise LlmError("Gemini gave no answer for this document") from None
        answer = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", answer)
        try:
            found = json.loads(answer)
        except ValueError:
            found = None
        if not isinstance(found, dict):
            raise LlmError("Gemini's answer wasn't the fields asked for")
        return {k: v for k, v in found.items() if k in wanted}

    def models(self):
        """The models this key may use to write text (no document is sent). Raises LlmError."""
        got = self._call("GET", "/models?pageSize=1000")
        return [m["name"].removeprefix("models/") for m in got.get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])]


def reader(settings, box, transport=None):
    """The configured reader from db.get_llm's row, or None while it is off, has no key, or the key can't be read."""
    if not settings or settings["provider"] != "gemini" or not settings["api_key"] or box is None:
        return None
    try:
        key = box.decrypt(settings["api_key"].encode()).decode()
    except InvalidToken:
        return None
    return Gemini(key, settings["model"], transport)


# ---- what is believed ------------------------------------------------------------------------------------------

_FIGURE = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?:\.\d+)?|(?<![\d.,])\d+(?:[.,]\d+)?")


def _printed(text):
    """Every number printed in `text` (1,234.50 and 48,02 as OCR reads a decimal comma)."""
    found = set()
    for raw in _FIGURE.findall(text):
        for plain in {raw.replace(",", ""), raw.replace(",", ".")}:
            with contextlib.suppress(InvalidOperation):
                found.add(Decimal(plain))
    return found


def _number(value, places):
    """A positive figure from an answer ('$1,234.50', 30, '30.00'), rounded to `places`; None otherwise."""
    try:
        figure = Decimal(str(value).replace("$", "").replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None
    if not figure.is_finite() or figure <= 0:
        return None
    return figure.quantize(Decimal(1).scaleb(-places))


def _date(value, today):
    try:
        day = date.fromisoformat(str(value).strip())
    except ValueError:
        return None
    return day if date(2000, 1, 1) <= day <= today + timedelta(days=1) else None


def _time(value):
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(value).strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def _vendor(value):
    name = " ".join(str(value).split())
    return name if 2 <= len(name) <= 100 and name.isprintable() else None


def checked(found, text, categories, today, amount=None, fuel_types=()):
    """The answers in `found` that are plausible for this document's `text`, as the form's values: a figure only if
    it is printed in the text, litres and price only if they multiply out to the amount (the one found, else the
    `amount` the rules read). Anything else is dropped. With no `text` (the answer was read from a photo, whose text
    couldn't be) a figure can't be looked up, so those checks that need no text still apply and the form marks the
    fields for review."""
    printed = None if text is None else _printed(text)
    by_lower = {c.lower(): c for c in categories}
    grades = {t.lower(): t for t in fuel_types}
    out = {}
    for field, value in found.items():
        if value in (None, ""):
            continue
        if field in ("amount", "litres", "unit_price", "odometer_km"):
            places = {"amount": 2, "litres": 2, "unit_price": 3, "odometer_km": 0}[field]
            figure = _number(value, places)
            limit = {"amount": MAX_AMOUNT, "odometer_km": Decimal(MAX_ODOMETER)}.get(field, Decimal(1000))
            if figure is not None and figure <= limit and (printed is None or figure in printed):
                out[field] = figure
        elif field == "date":
            out[field] = _date(value, today)
        elif field == "time":
            out[field] = _time(value)
        elif field == "vendor":
            out[field] = _vendor(value)
        elif field == "address":
            out[field] = " ".join(str(value).split())[:200] or None
        elif field == "category":
            out[field] = by_lower.get(str(value).strip().lower())
        elif field == "fuel_grade":
            out[field] = grades.get(str(value).strip().lower())
    out = {k: v for k, v in out.items() if v is not None}
    if not _adds_up(out.get("litres"), out.get("unit_price"), out.get("amount", amount)):
        out.pop("litres", None)
        out.pop("unit_price", None)
    return out


def _adds_up(litres, price, amount):
    """Not both litres and price and an amount, or all three and they come to the amount (within 5 cents): one
    figure alone, or two with no amount to check them against, has nothing to contradict it."""
    if None in (litres, price, amount):
        return True
    return abs(litres * price - amount) <= Decimal("0.05")


# ---- the Settings card -----------------------------------------------------------------------------------------

def parse_provider(raw):
    """'' (off) -> None, or a known provider's key. Raises ValueError."""
    raw = (raw or "").strip()
    if raw and raw not in PROVIDERS:
        raise ValueError("Choose a provider from the list, or Off.")
    return raw or None


DAILY_LIMITS = (1, 1000)


def parse_daily_limit(value):
    """-> the most requests a day to ask of the provider, as a whole number from 1 to 1000. Raises ValueError."""
    try:
        limit = int(str(value).strip())
    except ValueError:
        limit = 0
    if not DAILY_LIMITS[0] <= limit <= DAILY_LIMITS[1]:
        raise ValueError(f"The daily limit is a whole number of requests from {DAILY_LIMITS[0]} to {DAILY_LIMITS[1]}")
    return limit


def parse_model(raw):
    """A model name, or None for the default. Raises ValueError."""
    raw = (raw or "").strip()
    if raw and not MODEL_NAME.fullmatch(raw):
        raise ValueError("A model name is letters, digits, dots, dashes and underscores, such as gemini-3.5-flash-lite.")
    return None if raw in ("", DEFAULT_MODEL) else raw
