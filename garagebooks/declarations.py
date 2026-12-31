"""Odometer declarations: every so often, fill the provider's PDF form with the car's readings, sign it, file a copy in
OneDrive and email it (Settings, Claims; docs/odometer-declarations.md). They are how home charging claimed by the
kilometre (an FBT year's choice, car by car) is claimed: the form, and the values that describe the person, can come from the claims connector.

The same email is never sent twice. A declaration is recorded, with its PDFs, before anything leaves the app, and
each step is committed on a connection of its own:

    prepared -> uploaded -> sending -> sent
                                    \\-> failed (known not to have left: tried again)

One that stays in `sending` (the process died, or Microsoft gave no clear answer) may or may not have arrived, so it is
never tried again: the owner marks it sent or discards it. A database lock and a unique index keep two processes (the
web app and the job) from making or sending at once. Each car has its own readings, due date, history and email: one
car's trouble doesn't hold up another.
"""

import base64
import contextlib
import difflib
import hashlib
import logging
import re
import string
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken

from . import claims as claim_lib
from . import db, declfolder, jobs, lease, pdfform, sources, storage
from .onedrive import NotConnected, OneDriveError, SignInExpired, graph_error
from .routes.stores import access_token

log = logging.getLogger("garagebooks.declarations")

KEEP, FIXED = "keep", "text"
PROFILE, STATE = "profile:", "state:"       # a value of the connector's profile; a tick box's or option's state
SOURCES = {KEEP: "Keep as in the template", FIXED: "Fixed text", "opening_date": "Opening date",
           "opening_odometer": "Opening odometer", "closing_date": "Closing date",
           "closing_odometer": "Closing odometer", "date_signed": "Date signed"}
NEEDED = ("closing_date", "closing_odometer")      # a form sent without them declares nothing
DATE_FORMATS = ("%d/%m/%y", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d")
DEFAULT_NAME = "{closing_date:%y%m%d} - {closing_odo} Form.pdf"
DEFAULT_YEAR_END_NAME = "{run_date:%y%m%d} - {closing_date:%d %b} ({closing_odo}).pdf"
NAME_DATES = ("closing_date", "opening_date", "run_date")
NAME_NUMBERS = ("closing_odo", "opening_odo")
NAME_DATE_CODES = "yYmdbBaAjHM%"             # none of these can put a slash or a colon in a name
NAME_FORBIDDEN = '"*:<>?/\\|'
NAME_LENGTH = 120
TOKEN = "yyyy|yy|mmm|mm|m|dd|d"             # the plain way to write a date in a name: {closing_date:yymmd}
TOKENS = re.compile(f"(?:{TOKEN}|[ ._-])+")
MAX_ATTACHMENT_BYTES = 3 * 1024 * 1024       # sendMail takes about 4 MB with the files written out as text
PROFILE_AGE = timedelta(days=1)
SENDER_CHECK_EVERY = timedelta(days=1)

CHANGED = ("The form's fields have changed since you chose what fills them, so nothing was sent. Check the mapping "
           "under Settings, Claims, and save it.")
STORED = "The stored copy of the form was used"
UNKNOWN = ("It isn't known whether this declaration was delivered, so it won't be sent again. Check the sending "
           "account's Sent Items, then mark it sent or discard it.")


class Refused(Exception):
    """Why a declaration can't be made, in words for the owner."""


class NotSent(Refused):
    """A recorded declaration didn't go, and is known not to have left: it can be tried again."""


class Unknown(Refused):
    """It may or may not have been delivered."""


@dataclass(frozen=True)
class Part:
    opening_date: date
    opening_odometer: int
    closing_date: date
    closing_odometer: int
    year_end: bool         # it closes on the tax-year split date


@dataclass(frozen=True)
class Plan:
    car_id: int
    car_name: str
    parts: tuple

    @property
    def total_km(self):
        return sum(p.closing_odometer - p.opening_odometer for p in self.parts)

    @property
    def fingerprint(self):
        """What the confirmation page showed: a send is refused if it no longer holds."""
        return f"{self.car_id}:" + ";".join(
            f"{p.opening_date},{p.opening_odometer},{p.closing_date},{p.closing_odometer}" for p in self.parts)


def settings(ctx):
    with ctx.connect() as conn:
        return db.declaration_settings(conn)


def for_car(row, car):
    """The settings as they apply to one car: the shared ones, with its folder, readings and name."""
    return {**row, **(car or {})}


def car_settings(conn, car_id):
    """for_car() for a car declarations are made for. Raises Refused."""
    car = next((c for c in db.declaration_cars(conn) if c["car_id"] == car_id), None)
    if car is None:
        raise Refused("Choose the cars the declarations are for under Settings, Claims.")
    return for_car(db.declaration_settings(conn), car)


def signer_name(row):
    """The name to sign as: the one saved, else the provider's given name and surname."""
    profile = profile_values(row)
    return row["signer_name"] or " ".join(
        profile[k]["value"] for k in ("given_name", "surname") if k in profile) or None


def now_here(ctx):
    return datetime.now(ZoneInfo(ctx.tz))


def mailbox_sends(row):
    """Was the mailbox chosen to send from? (Until something is saved it is only the default, and not asked for.)"""
    return row["send_from"] == "mailbox" and row["email_on"]


def sender(row):
    """The sign-in that sends: "mail" (the connected mailbox) or "send" (a different account)."""
    return "send" if row["send_from"] == "other" else "mail"


def may_send(account):
    """Was the mailbox's sign-in granted Mail.Send?"""
    return bool(account and account["mail_refresh_token"] and "Mail.Send" in (account["mail_scope"] or ""))


# ---- dates -----------------------------------------------------------------------------------------------------

def split_of(row):
    return (row["split_day"], row["split_month"]) if row["split_on"] else None


def is_split_day(day, split):
    return bool(split) and (day.day, day.month) == split


def periods(previous, today, split):
    """The periods from the last declaration's closing date to today -> [(opening date, closing date, closes on the
    split date)]. One, unless the tax-year split date `split` ((day, month), or None) falls between: then one for each
    side of it, the next opening the day after. A period that follows one closed on the split date opens the next day
    too."""
    opening = previous + timedelta(days=1) if is_split_day(previous, split) and previous < today else previous
    found = []
    if split:
        for year in range(previous.year, today.year + 1):
            boundary = date(year, split[1], split[0])
            if previous < boundary < today:
                found.append((opening, boundary, True))
                opening = boundary + timedelta(days=1)
    found.append((opening, today, is_split_day(today, split)))
    return found


def due_on(previous_date, every_days):
    return previous_date + timedelta(days=every_days)


def due_at(row, previous_date, zone):
    """The moment the next declaration is due: the due date at the time of day chosen. Any look at or after it sends."""
    return datetime.combine(due_on(previous_date, row["every_days"]), row["send_after"], zone)


def claimed_periods(previous, today, spans, split):
    """The periods to declare from the last declaration's closing date to today, over the days claimed by the kilometre
    (`spans`, [(first, last)]) only -> [(opening date, closing date, closes on the split date, the day the opening
    reading is taken at or None to carry on from the one before)]."""
    runs = []
    for first, last in sorted(spans):
        if runs and first <= runs[-1][1] + timedelta(days=1):
            runs[-1][1] = max(runs[-1][1], last)
        else:
            runs.append([first, last])
    found = []
    for first, last in runs:
        end = min(last, today)
        base = first - timedelta(days=1)
        if end <= previous or end < first:
            continue
        gap = base > previous          # days before these weren't claimed: they start from their own reading
        for n, (opening, closing, year_end) in enumerate(periods(base if gap else previous, end, split)):
            found.append((max(opening, first), closing, year_end, base if gap and n == 0 else None))
    return found


# ---- readings --------------------------------------------------------------------------------------------------

def previous(conn, row):
    """(date, odometer) the next declaration carries on from: the newest of the car's last one sent and the newest
    accepted form in its folder, or else the one entered on the settings page. None when there is none."""
    known = [x for x in (db.last_declared(conn, row["car_id"]),
                         (row["found_date"], row["found_odometer"]) if row["found_date"] else None) if x]
    if known:
        return max(known)
    if row["previous_date"] is None or row["previous_odometer"] is None:
        return None
    return row["previous_date"], row["previous_odometer"]


def look_in_folder(ctx, row, keep=True):
    """`row` with the newest accepted form of the car's folder as it is now (found_name, found_date, found_odometer),
    saved unless keep is False. Raises Refused when the folder can't be read: nothing is guessed."""
    found = None
    if row["folder_id"]:
        chosen = mapping(row, template_fields(row))
        named = lambda source: [name for name, c in chosen.items() if c["source"] == source]   # noqa: E731
        reads = (named("closing_date"), named("closing_odometer"), (row["date_format"], *DATE_FORMATS))
        try:
            found = declfolder.newest(ctx, row, reads, now_here(ctx).date())
        except declfolder.FolderError as exc:
            raise Refused(str(exc)) from None
    values = dict(zip(("found_name", "found_date", "found_odometer"), found or (None, None, None), strict=True))
    if keep:
        with ctx.connect() as conn:
            db.save_declaration_car(conn, row["car_id"], **values)
    return {**row, **values}


def _reading(ctx, conn, car_id, when, since):
    """The odometer (whole km) at `when`. A reading entered by hand must be newer than `since`, the last declaration:
    an older one says nothing about the distance covered since."""
    found = sources.odometer_at(conn, ctx.teslamate(conn), car_id, when)
    if found is None or (found.source == "manual" and found.at.astimezone(when.tzinfo).date() <= since):
        raise Refused(f"The odometer on {when:%d/%m/%Y} isn't known. Enter a reading for the car, then try again.")
    return round(found.km)


def plan(ctx, conn, row, now):
    """What today's declaration for the car of `row` would say. Raises Refused."""
    car = next((c for c in db.cars(conn) if c["id"] == row["car_id"]), None)
    if car is None or car["kind"] not in ("BEV", "PHEV"):
        raise Refused("Choose the electric or plug-in hybrid cars the declarations are for.")
    last = previous(conn, row)
    if last is None:
        raise Refused(f"Nothing says where {car['name']}'s declarations start: no form is in its folder and none was "
                      "sent. Enter the date and odometer of the last declaration made before GarageBooks.")
    since, odometer = last
    today = now.date()
    if since >= today:
        raise Refused(f"The car is already declared up to {since:%d/%m/%Y}.")
    wanted = claimed_periods(since, today, db.per_km_spans(conn).get(car["id"], ()), split_of(row))
    if not wanted:
        raise Refused(nothing_to_declare(car["name"], since))
    parts = []
    for opening, closing, year_end, base in wanted:
        if base is not None:
            odometer = _reading(ctx, conn, car["id"], datetime.combine(base, time(23, 59, 59), now.tzinfo), since)
        when = now if closing == today else datetime.combine(closing, time(23, 59, 59), now.tzinfo)
        km = _reading(ctx, conn, car["id"], when, since)
        if km < odometer:
            raise Refused(f"The odometer on {closing:%d/%m/%Y} ({km:,} km) is lower than the opening reading "
                          f"({odometer:,} km). Correct the readings, then try again.")
        parts.append(Part(opening, odometer, closing, km, year_end))
        odometer = km
    return Plan(car["id"], car["name"], tuple(parts))


def nothing_to_declare(name, since):
    return (f"{name} has no day after {since:%d/%m/%Y} that is claimed by the kilometre: choose cents per km for the FBT "
            "year on the car's FBT page (and the days must be in a lease).")


# ---- the form --------------------------------------------------------------------------------------------------

def template_fields(row):
    return pdfform.fields(bytes(row["template"])) if row["template"] else []


def field_set(fields):
    """What a mapping is made for: the form's fields, as stored in mapped_fields."""
    return sorted([f.name, f.kind, list(f.options)] for f in fields)


def profile_values(row):
    """{key: {label, value}} of the connector's last profile."""
    return {v["key"]: v for v in (row["profile"] or {}).get("values", [])}


def choices(row, field):
    """What can fill this field -> {source: label}, given the state labels too by the caller."""
    if field.kind == pdfform.BUTTON:
        return {KEEP: SOURCES[KEEP], STATE + "Off": "Nothing ticked",
                **{STATE + s: f"Tick: {s}" for s in field.options}}
    return {**SOURCES, **{PROFILE + key: f"{v['label']} ({v['value']})" for key, v in profile_values(row).items()}}


def fillable(fields):
    return [f for f in fields if f.kind in (pdfform.TEXT, pdfform.CHOICE) or (f.kind == pdfform.BUTTON and f.options)]


def mapping(row, fields):
    """What fills each field -> {name: {"source", "text"}}: what the owner saved, else kept as it is."""
    return {f.name: row["fields"].get(f.name) or {"source": KEEP, "text": ""} for f in fillable(fields)}


def _words_of(label):
    return frozenset(w for w in re.findall(r"[a-z0-9]+", label.lower()) if w not in ("of", "the", "a", "your"))


def _alike(label, other):
    mine, theirs = _words_of(label), _words_of(other)
    return bool(mine) and (mine == theirs or difflib.SequenceMatcher(
        None, " ".join(sorted(mine)), " ".join(sorted(theirs))).ratio() >= 0.85)


def suggestions(row, fields, labels):
    """For each text field never chosen, a profile value it probably takes -> {name: source}: the template already
    holds that value, or the words beside the field are close to the value's label. Offered only: saving applies it."""
    values, out = profile_values(row), {}
    for f in fields:
        if f.kind not in (pdfform.TEXT, pdfform.CHOICE) or f.name in row["fields"]:
            continue
        found = next((k for k, v in values.items() if f.value and f.value == v["value"]), None) or next(
            (k for k, v in values.items() if _alike(labels.get(f.name, ""), v["label"])), None)
        if found:
            out[f.name] = PROFILE + found
    return out


def signature_fields(fields):
    return [f.name for f in fields if f.kind == pdfform.SIGNATURE]


def save_template(conn, row, name, data):
    """Keep a form. Choices made for fields of the same name stay. Raises pdfform.FormError."""
    fields = pdfform.fields(data)
    signatures = signature_fields(fields)
    signature = row["signature_field"] if row["signature_field"] in signatures else (
        signatures[0] if len(signatures) == 1 else None)
    names = {f.name for f in fields}
    db.save_declaration_settings(conn, template=data, template_name=name, template_at=datetime.now(timezone.utc),
                                 fields={k: v for k, v in row["fields"].items() if k in names},
                                 signature_field=signature)
    db.forget_reads(conn)          # so a copy of this form read before is recognised
    return fields


def parse_name_pattern(raw, default):
    """A file name pattern -> itself, or None for the default. Only the named values, and a date format for the dates:
    no attributes, indexes, conversions or path separators. Raises ValueError."""
    value = (raw or "").strip()
    if not value or value == default:
        return None
    if len(value) > NAME_LENGTH:
        raise ValueError(f"The pattern is too long (max {NAME_LENGTH} characters).")
    try:
        pieces = list(string.Formatter().parse(value))
    except ValueError:
        raise ValueError("Check the { and } in the pattern.") from None
    for literal, field, spec, conversion in pieces:
        if any(c in NAME_FORBIDDEN or ord(c) < 32 for c in literal):
            raise ValueError(f"A file name can't hold any of {NAME_FORBIDDEN}")
        if field is None:
            continue
        if field not in NAME_DATES + NAME_NUMBERS or conversion:
            raise ValueError("Use only " + ", ".join(f"{{{n}}}" for n in NAME_DATES + NAME_NUMBERS) + ".")
        if spec and (field in NAME_NUMBERS or not _date_spec_ok(spec)):
            raise ValueError(f"The format in {{{field}:…}} isn't allowed.")
    return value


def _date_spec_ok(spec):
    if "%" not in spec:
        return TOKENS.fullmatch(spec) is not None
    codes = re.findall(r"%(.?)", spec)
    plain = re.sub(r"%.?", "", spec)
    return all(c and c in NAME_DATE_CODES for c in codes) and re.fullmatch(r"[A-Za-z0-9 ._()-]*", plain) is not None


def date_text(day, spec):
    """A date as a name's format says: friendly tokens (yyyy yy mmm mm m dd d), or a strftime format."""
    if "%" in spec:
        return day.strftime(spec)
    words = {"yyyy": f"{day.year:04d}", "yy": f"{day.year % 100:02d}", "mmm": day.strftime("%b"),
             "mm": f"{day.month:02d}", "m": str(day.month), "dd": f"{day.day:02d}", "d": str(day.day)}
    return re.sub(TOKEN, lambda m: words[m[0]], spec)


def example_name(pattern, year_end, today):
    """What a file would be called, with invented readings."""
    closing = date(today.year, 3, 31) if year_end else today
    return file_name(pattern, Part(closing - timedelta(days=14), 12000, closing, 12500, year_end), today)


def file_name(pattern, part, run_date):
    """The part's file name, from a pattern parse_name_pattern has passed."""
    values = {"closing_date": part.closing_date, "opening_date": part.opening_date, "run_date": run_date,
              "closing_odo": part.closing_odometer, "opening_odo": part.opening_odometer}
    out = []
    for literal, field, spec, _conversion in string.Formatter().parse(pattern):
        out.append(literal)
        if field is not None:
            value = values[field]
            out.append(date_text(value, spec or "%y%m%d") if field in NAME_DATES else str(value))
    name = "".join(out).strip(" .")
    return name if name.lower().endswith(".pdf") else name + ".pdf"


def certificate(ctx, conn, row, keep):
    """The signing certificate and key, made the first time (and again when the signer's name changes). With
    keep=False (a preview) a new one is used and not saved."""
    name = signer_name(row)
    if row["signing_cert"] and pdfform.certificate_name(row["signing_cert"]) == name:
        try:
            return row["signing_cert"], ctx.secret_box.decrypt(row["signing_key"].encode()).decode()
        except InvalidToken:
            log.warning("the signing key can't be read with GARAGEBOOKS_ENCRYPTION_KEY: making a new one")
    cert, key = pdfform.new_certificate(name)
    if keep:
        db.save_declaration_settings(conn, signing_cert=cert,
                                     signing_key=ctx.secret_box.encrypt(key.encode()).decode())
    return cert, key


def check_form(ctx, row):
    """Raise Refused unless the form can be filled and signed. -> its field mapping."""
    if not row["template"]:
        raise Refused("Upload the provider's PDF form first.")
    fields = template_fields(row)
    if row["mapped_fields"] is not None and row["mapped_fields"] != field_set(fields):
        raise Refused(CHANGED)
    chosen = mapping(row, fields)
    used = {c["source"] for c in chosen.values()}
    missing = [SOURCES[s].lower() for s in NEEDED if s not in used]
    if missing:
        raise Refused(f"Choose which form field takes the {' and the '.join(missing)}.")
    for source in sorted(used):
        if source.startswith(PROFILE) and source[len(PROFILE):] not in profile_values(row):
            raise Refused(f"A field takes \"{source[len(PROFILE):]}\" from the provider's profile, which isn't known. "
                          "Fetch the profile under Settings, Claims, or choose something else.")
    if row["sign_on"]:
        if ctx.secret_box is None:
            raise Refused("Signing needs GARAGEBOOKS_ENCRYPTION_KEY, which keeps the signing key encrypted.")
        if not signer_name(row):
            raise Refused("Enter the signer's name, or turn signing off.")
    return chosen


def render(ctx, conn, row, what, now, keep_certificate):
    """The PDFs of a plan -> [{filename, pdf, and the part's own figures}]."""
    chosen = check_form(ctx, row)
    signing = certificate(ctx, conn, row, keep_certificate) if row["sign_on"] else None
    today, form = now.date(), bytes(row["template"])
    signature = row["signature_field"]
    out, names = [], set()
    for part in what.parts:
        figures = {"opening_date": part.opening_date, "opening_odometer": part.opening_odometer,
                   "closing_date": part.closing_date, "closing_odometer": part.closing_odometer}
        values = {**figures, "date_signed": today,
                  **{PROFILE + key: v["value"] for key, v in profile_values(row).items()}}
        texts, states = {}, {}
        for name, choice in chosen.items():
            source = choice["source"]
            if source == KEEP:
                continue
            if source.startswith(STATE):
                states[name] = source[len(STATE):]
                continue
            value = choice["text"] if source == FIXED else values[source]
            texts[name] = value.strftime(row["date_format"]) if isinstance(value, date) else str(value)
        pdf = pdfform.fill(form, texts, signature, states)
        if signing:
            stamp = row["stamp_text"].replace("{signer}", signer_name(row)).replace("{time}", f"{now:%d/%m/%Y %H:%M}")
            pdf = pdfform.sign(pdf, *signing, signature, stamp)
        pattern = (row["year_end_name_format"] or DEFAULT_YEAR_END_NAME) if part.year_end else (
            row["name_format"] or DEFAULT_NAME)
        name = base = file_name(pattern, part, today)
        for n in range(2, 100):
            if name.lower() not in names:
                break
            name = f"{base[:-4]} ({n}).pdf"
        names.add(name.lower())
        out.append({**figures, "year_end": part.year_end, "filename": name, "pdf": pdf})
    return out


# ---- what the claims connector gives: the profile and the form ---------------------------------------------------

def fetch_profile(ctx):
    """Ask the connector for the provider's values and keep them -> what happened, in words. Whatever goes wrong,
    the ones already kept stay."""
    if ctx.connector is None:
        return "No claims connector is set up."
    try:
        reply = ctx.connector.profile()
    except claim_lib.ConnectorError as exc:
        return exc.user_message
    if reply.needs_signin:
        return "The provider needs signing in (Claims page) before its values can be fetched."
    if reply.status == 404:
        return "This claims connector can't give the provider's values."
    items = reply.body.get("values") if reply.ok else None
    if not isinstance(items, list):
        return "The claims connector didn't give the provider's values."
    values = {}
    for item in items[:50]:
        if not isinstance(item, dict):
            continue
        key, value = claim_lib.text(item.get("key"), 60), claim_lib.text(item.get("value"), 500)
        if key and value:
            values[key] = {"key": key, "label": claim_lib.text(item.get("label"), 100) or key, "value": value}
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, profile={"provider": claim_lib.text(reply.body.get("provider"), 100),
                                                    "values": list(values.values())},
                                     profile_at=datetime.now(timezone.utc))
    return "Provider's values fetched."


def _keep_profile_fresh(ctx, row):
    if ctx.connector is None or (row["profile_at"] and datetime.now(timezone.utc) - row["profile_at"] < PROFILE_AGE):
        return row
    log.debug("provider profile: %s", fetch_profile(ctx))
    fresh = settings(ctx)
    return {**row, "profile": fresh["profile"], "profile_at": fresh["profile_at"]}


def _form_from_connector(ctx, url):
    """-> (name, PDF bytes), or a ValueError saying why there is none."""
    try:
        reply = ctx.connector.form(url)
    except claim_lib.ConnectorError as exc:
        raise ValueError(exc.user_message) from None
    if reply.needs_signin:
        raise ValueError("The provider needs signing in (Claims page).")
    if reply.status == 404:
        raise ValueError("The connector has no form for that address, or can't fetch forms.")
    if not reply.ok:
        raise ValueError(reply.error)
    try:
        data = base64.b64decode(str(reply.body.get("data_base64") or ""), validate=True)
    except ValueError:
        data = b""
    if not data or hashlib.sha256(data).hexdigest() != reply.body.get("sha256") or len(data) > pdfform.MAX_TEMPLATE_BYTES:
        raise ValueError("The connector's copy of the form is damaged or too large.")
    pdfform.fields(data)       # a FormError is a ValueError
    name = re.sub(r"[\x00-\x1f\\/]", "-", claim_lib.text(reply.body.get("name"), 120) or "form.pdf")
    return name, data


def latest_form(ctx, row):
    """The form as the connector has it now -> (the settings with that form, None, whether it differs from the stored
    one), or the stored settings and why the stored copy is used."""
    if ctx.connector is None or not row["form_url"]:
        return row, None, False
    try:
        name, data = _form_from_connector(ctx, row["form_url"])
    except ValueError as exc:
        log.warning("the latest form wasn't fetched: %s", exc)
        return row, f"{STORED}: {exc}", False
    new = row["template"] is None or bytes(row["template"]) != data
    if not new:
        return row, None, False
    signatures = signature_fields(pdfform.fields(data))
    signature = row["signature_field"] if row["signature_field"] in signatures else (
        signatures[0] if len(signatures) == 1 else None)
    return {**row, "template": data, "template_name": name, "signature_field": signature}, None, True


def fetch_form(ctx):
    """Fetch the form from the saved address and keep it -> what happened, in words."""
    row = settings(ctx)
    if ctx.connector is None or not row["form_url"]:
        return "Save the form's address first." if ctx.connector is not None else "No claims connector is set up."
    found, why, new = latest_form(ctx, row)
    if why:
        return why + (" Nothing changed." if row["template"] else "")
    if not new:
        return "The form is unchanged."
    with ctx.connect() as conn:
        save_template(conn, row, found["template_name"], found["template"])
    return "Latest form fetched. Check what fills each field, then save."


# ---- making and sending ----------------------------------------------------------------------------------------

@contextlib.contextmanager
def exclusive(ctx):
    """Yields whether this process has the declarations to itself, for as long as the block runs."""
    conn = ctx.connect()
    try:
        conn.commit()
        conn.autocommit = True
        yield conn.execute("SELECT pg_try_advisory_lock(%s) AS got", (db.DECLARATION_LOCK,)).fetchone()["got"]
    finally:
        conn.close()          # which gives the lock up


BUSY = "A declaration is being made or sent right now. Try again in a minute."


def _ready_to_email(ctx, conn, row):
    if not row["email_on"]:
        return
    if not row["recipient"]:
        raise Refused("Enter the address the declarations are emailed to, or turn email off.")
    account = db.onedrive_account(conn) if ctx.drive is not None else None
    if sender(row) == "send":
        if not (account and account["send_refresh_token"]):
            raise Refused("Connect the sending account first (Settings, Claims).")
    elif not (account and account["mail_refresh_token"]):
        raise Refused("Connect the mailbox (Settings, Invoice storage), or choose a different account to send from.")
    elif not may_send(account):
        raise Refused("Allow sending from the mailbox (Settings, Claims): it may read mail, but not yet send it.")


def send(ctx, car_id, now=None, expect=None):
    """Send the car's unfinished declaration, or make today's and send it -> what happened. `expect` is what the
    confirmation page showed (its fingerprint, or "open:<id>"). Raises Refused."""
    with exclusive(ctx) as mine:
        if not mine:
            raise Refused(BUSY)
        with ctx.connect() as conn:
            row = car_settings(conn, car_id)
        return _send(ctx, row, now or now_here(ctx), expect)


def _send(ctx, row, now, expect=None):
    car_id = row["car_id"]
    with ctx.connect() as conn:
        unfinished = db.open_declaration(conn, car_id)
    if unfinished and unfinished["status"] == "sending":
        _mark_unknown(ctx, unfinished)
        raise Unknown(UNKNOWN)
    if unfinished:
        if expect and expect != f"open:{unfinished['id']}":
            raise Refused("The figures have changed since you looked: check them and confirm again.")
        return deliver(ctx, unfinished["id"])
    row = _keep_profile_fresh(ctx, row)
    fetched, stored, new = latest_form(ctx, row)
    if new:           # kept before anything is checked, so a changed form can be mapped on the settings page
        with ctx.connect() as conn:
            save_template(conn, row, fetched["template_name"], fetched["template"])
    row = look_in_folder(ctx, {**fetched})
    with ctx.connect() as conn:
        what = plan(ctx, conn, row, now)
        if expect and expect != what.fingerprint:
            raise Refused("The figures have changed since you looked: check them and confirm again.")
        _ready_to_email(ctx, conn, row)
        parts = render(ctx, conn, row, what, now, keep_certificate=True)
        new_id = db.add_declaration(conn, {
            "car_id": what.car_id, "car_name": what.car_name, "closing_date": parts[-1]["closing_date"],
            "closing_odometer": parts[-1]["closing_odometer"], "total_km": what.total_km, "email_on": row["email_on"],
            "recipient": row["recipient"] if row["email_on"] else None, "subject": row["subject"]}, parts)
    log.info("declaration %d prepared: %d file(s)", new_id, len(parts))
    said = deliver(ctx, new_id)
    return f"{said} ({STORED.lower()})" if stored else said


def _move(ctx, declaration_id, to, from_states, **fields):
    with ctx.connect() as conn:
        return db.move_declaration(conn, declaration_id, to, from_states, **fields)


NOT_YET_SENT = ("prepared", "uploaded", "failed")


def deliver(ctx, declaration_id):
    """File and email a recorded declaration that has not left yet (the caller holds `exclusive`)."""
    with ctx.connect() as conn:
        declared = db.get_declaration(conn, declaration_id)
        row = for_car(db.declaration_settings(conn), db.declaration_car_rows(conn).get(declared["car_id"]))
    try:
        _upload(ctx, row, declaration_id)
        if not row["email_on"]:
            _move(ctx, declaration_id, "sent", NOT_YET_SENT, email_on=False, recipient=None)
            return "declaration filed (email is off)"
        token, message = _message(ctx, row, declaration_id)
    except Exception as exc:      # nothing has left: whatever it was, it can be tried again
        if isinstance(exc, (storage.StorageError, Refused)):
            said = getattr(exc, "user_message", None) or str(exc)
        else:
            log.exception("declaration %d not sent", declaration_id)
            said = f"{type(exc).__name__}: see the log"
        _move(ctx, declaration_id, "failed", NOT_YET_SENT, error=said[:500])
        raise NotSent(said) from None
    return _email(ctx, row, declaration_id, token, message)


def _upload(ctx, row, declaration_id):
    """File each PDF not yet filed. One whose upload was tried before is looked for first, so a retry after a lost
    answer doesn't leave two copies."""
    with ctx.connect() as conn:
        parts = db.declaration_parts(conn, declaration_id)
    waiting = [p for p in parts if not p["uploaded_url"]]
    if not row.get("folder_id") or not waiting:
        return
    if ctx.drive is None:
        raise NotConnected()
    token = access_token(ctx)
    for part in waiting:
        content = bytes(part["pdf"])
        found = ctx.drive.child(token, row["folder_id"], part["filename"]) if part["upload_tried"] else None
        if found and found["size"] == len(content):
            url = found["web_url"]
        else:
            with ctx.connect() as conn:
                db.note_upload(conn, part["id"])
            url = ctx.drive.upload(token, row["folder_id"], part["filename"], content)
        with ctx.connect() as conn:
            db.note_upload(conn, part["id"], url)
    _move(ctx, declaration_id, "uploaded", NOT_YET_SENT)


def _message(ctx, row, declaration_id):
    """-> (access token, the Graph message), everything that can fail before the send."""
    if not row["recipient"]:
        raise Refused("No recipient address is set.")
    with ctx.connect() as conn:
        parts = db.declaration_parts(conn, declaration_id)
    if sum(len(p["pdf"]) for p in parts) > MAX_ATTACHMENT_BYTES:
        raise Refused("The PDFs are too large to email together (over 3 MB). Use a smaller form template.")
    if ctx.drive is None:
        raise NotConnected.sender()
    message = {"subject": row["subject"], "body": {"contentType": "Text", "content": row["body"]},
               "toRecipients": [{"emailAddress": {"address": row["recipient"]}}],
               "attachments": [{"@odata.type": "#microsoft.graph.fileAttachment", "name": p["filename"],
                                "contentType": "application/pdf",
                                "contentBytes": base64.b64encode(bytes(p["pdf"])).decode()} for p in parts]}
    return access_token(ctx, **{sender(row): True}), message


def _email(ctx, row, declaration_id, token, message):
    """The one POST. It is recorded as `sending` first, so whatever happens next it is never posted again unless
    Microsoft clearly refused it."""
    if not _move(ctx, declaration_id, "sending", NOT_YET_SENT, recipient=row["recipient"], subject=row["subject"],
                 email_on=True):
        raise Refused("That declaration is no longer waiting to be sent.")
    try:
        status, body = ctx.drive.send_mail(token, message)
    except Exception as exc:     # noqa: BLE001 - a timeout or a dropped line: it may have arrived
        log.warning("declaration %d: no answer to the send (%s)", declaration_id, type(exc).__name__)
        _move(ctx, declaration_id, "sending", ("sending",), error=UNKNOWN)
        raise Unknown(UNKNOWN) from None
    if status in (200, 202):
        _move(ctx, declaration_id, "sent", ("sending",))
        log.info("declaration %d sent", declaration_id)
        return "declaration sent"
    log.warning("declaration %d: Microsoft answered %s", declaration_id, graph_error(status, body))
    if 400 <= status < 500 and status != 408:      # refused outright: nothing was sent
        said = f"Microsoft refused the email: {graph_error(status, body)}"[:500]
        _move(ctx, declaration_id, "failed", ("sending",), error=said)
        raise NotSent(said)
    _move(ctx, declaration_id, "sending", ("sending",), error=UNKNOWN)
    raise Unknown(UNKNOWN)


def _mark_unknown(ctx, unfinished):
    """A declaration left in `sending` by a process that has gone (we hold the lock): say so, once."""
    if not unfinished["error"]:
        _move(ctx, unfinished["id"], "sending", ("sending",), error=UNKNOWN)


def resolve(ctx, declaration_id, sent):
    """The owner's word on an unfinished declaration: mark one of unknown fate sent, or discard any unfinished one
    -> whether it was in a state that allows it."""
    with exclusive(ctx) as mine:
        if not mine:
            raise Refused(BUSY)
        if sent:
            return _move(ctx, declaration_id, "sent", ("sending",))
        return _move(ctx, declaration_id, "discarded", db.DECLARATION_OPEN)


# ---- what was declared against what the provider paid -------------------------------------------------------------

def _hybrid_years(ctx, conn, lines, rates):
    """{(car, FBT year): the reimbursement expected, or None} of the plug-in hybrids among `lines`, whose own expected
    figures are dropped: petrol bought in one declaration's days isn't what was burnt in them."""
    cars = {c["id"]: c for c in db.cars(conn) if c["kind"] == "PHEV"}
    out = {}
    for car_id, year in {(x["car_id"], x["year"]) for x in lines if x["car_id"] in cars}:
        mine = [x for x in lines if (x["car_id"], x["year"]) == (car_id, year)]
        for x in mine:
            x["expected"], x["by_year"] = None, True
        total = None if any(x["km"] is None for x in mine) else sum(x["km"] for x in mine)
        bought = [db.petrol_litres(conn, car_id, x["from"], x["to"], ctx.tz) for x in mine]
        km, _why = lease.electric_km(total, sum(b[0] for b in bought), sum(b[1] for b in bought),
                                     any(b[2] for b in bought), cars[car_id]["hybrid_l_per_100km"])
        rate = lease.ev_rate(rates, year)
        worked = lease.charging_reimbursement(km, rate and rate[1], 0)
        out[car_id, year] = worked and worked["amount"]
    return out


def per_km_report(ctx, conn):
    """For the Claims page: each sent declaration's kilometres at the ATO's rate of their FBT year (cut at 31 March),
    and each year's expected reimbursement beside the provider's per-kilometre payments in it. A plug-in hybrid is paid
    for its electric kilometres only, worked out over the year's declarations together."""
    rates, lines = db.ev_charging_rates(conn), []
    zone = ZoneInfo(ctx.tz)
    for part in db.sent_declaration_parts(conn):
        first, last = lease.fbt_year(part["opening_date"]), lease.fbt_year(part["closing_date"])
        start = part["opening_odometer"]
        for year in range(first, last + 1):
            since = max(part["opening_date"], lease.fbt_start(year))
            until = min(part["closing_date"], lease.fbt_end(year))
            if year == last:
                end = part["closing_odometer"]
            else:
                found = sources.odometer_at(conn, ctx.teslamate(conn), part["car_id"],
                                            datetime.combine(until, time(23, 59, 59), zone))
                end = None if found is None else round(found.km)
            km = None if start is None or end is None else end - start
            rate = lease.ev_rate(rates, year)
            worked = lease.charging_reimbursement(km, rate and rate[1], 0)
            lines.append({"car_id": part["car_id"], "car_name": part["car_name"], "from": since, "to": until,
                          "year": year, "km": km, "cents": rate and rate[1], "expected": worked and worked["amount"],
                          "by_year": False})
            start = end
    hybrids = _hybrid_years(ctx, conn, lines, rates)
    paid = {}
    for row in db.per_km_payments(conn):
        year = lease.fbt_year(row["occurred_on"])
        paid[year] = paid.get(year, 0) + row["amount"]
    years = []
    for year in sorted({line["year"] for line in lines} | set(paid), reverse=True):
        mine = [line["expected"] for line in lines if line["year"] == year and not line["by_year"]]
        mine += [amount for (_car, of), amount in hybrids.items() if of == year]
        expected = None if any(x is None for x in mine) else sum(mine)
        years.append({"year": year, "label": lease.fbt_label(year), "expected": expected, "paid": paid.get(year, 0),
                      "difference": None if expected is None else paid.get(year, 0) - expected})
    lines.sort(key=lambda line: line["to"], reverse=True)
    expected = [y["expected"] for y in years]
    total = None if any(x is None for x in expected) else sum(expected)
    return {"lines": lines, "years": years, "expected": total, "paid": sum(paid.values())} if lines or paid else None


# ---- the scheduled job -----------------------------------------------------------------------------------------

def _check_sender(ctx, row):
    """While nothing is due, ask Microsoft once a day whether the sending sign-in still works, so a broken one is
    known before the day it is needed."""
    if not row["email_on"]:
        return
    with ctx.connect() as conn:
        _ready_to_email(ctx, conn, {**row, "recipient": row["recipient"] or "-"})
        account = db.onedrive_account(conn)
    who = sender(row)
    if account[f"{who}_signin_lost_at"]:
        raise NotSent("The sending account's sign-in has stopped working: connect it again.")
    checked = account[f"{who}_signin_checked_at"]
    if checked and datetime.now(timezone.utc) - checked < SENDER_CHECK_EVERY:
        return
    ctx.kept[who].clear()
    try:
        access_token(ctx, **{who: True})
    except SignInExpired as exc:
        raise NotSent(exc.user_message) from None
    except OneDriveError as exc:          # Microsoft out of reach: asked again next time
        log.info("sending sign-in check: %s", exc)


def next_due_text(row, last, now):
    """When the car's next declaration is due, in words."""
    if last is None:
        return "not known: nothing says where to carry on from"
    due = due_at(row, last[0], now.tzinfo)
    return f"{due:%d %b %Y %H:%M}" if due > now else "now"


def _send_and_say(ctx, row, now):
    said = _send(ctx, row, now)
    with ctx.connect() as conn:
        last = previous(conn, {**row, **db.declaration_car_rows(conn)[row["car_id"]]})
    return f"{said}, next one due {next_due_text(row, last, now)}"


def _car_tick(ctx, row, now):
    """One car's part of the hourly run -> (what happened, whether it only waited)."""
    with ctx.connect() as conn:
        unfinished = db.open_declaration(conn, row["car_id"])
        last = previous(conn, row)
    if unfinished:
        if unfinished["status"] == "sending":
            _mark_unknown(ctx, unfinished)
            raise Unknown(UNKNOWN)
        return _send_and_say(ctx, row, now), False
    if last and now < due_at(row, last[0], now.tzinfo):
        return f"next one due {next_due_text(row, last, now)}", True
    row = look_in_folder(ctx, row)          # it may hold a later form than the app knows of
    with ctx.connect() as conn:
        last = previous(conn, row)
        spans = db.per_km_spans(conn).get(row["car_id"], ())
    if last:
        if now < due_at(row, last[0], now.tzinfo):
            return f"next one due {next_due_text(row, last, now)}", True
        if not claimed_periods(last[0], now.date(), spans, split_of(row)):
            return "no period claimed by the kilometre to declare", True
    return _send_and_say(ctx, row, now), False


def scheduled(ctx):
    """The hourly run: for each car, send its declaration when one is due (or one is waiting to be tried again) -> a few
    words for the Scheduled jobs page. One car's trouble doesn't stop the next."""
    row = settings(ctx)
    if not row["enabled"]:
        return "off"
    now = now_here(ctx)
    with exclusive(ctx) as mine:
        if not mine:
            return "a declaration is being sent"
        with ctx.connect() as conn:
            cars = db.declaration_cars(conn)
        if not cars:
            raise jobs.JobError("Choose the cars the declarations are for under Settings, Claims.")
        said, errors, waited = [], [], False
        for car in cars:
            mine_row, name = for_car(row, car), car["car_name"] or f"Car {car['car_id']}"
            try:
                what, quiet = _car_tick(ctx, mine_row, now)
                said.append(f"{name}: {what}")
                waited = waited or quiet
                problem = None
            except (NotSent, Unknown) as exc:          # told through the declaration or the sign-in itself
                errors.append(f"{name}: {exc}")
                continue
            except (Refused, pdfform.FormError) as exc:
                errors.append(f"{name}: {exc}")
                problem = str(exc)
            with ctx.connect() as conn:
                db.note_declaration_problem(conn, car["car_id"], problem)
        if waited:
            try:
                _check_sender(ctx, row)
            except (NotSent, Refused) as exc:
                errors.append(str(exc))
    if errors:
        raise jobs.JobError("; ".join(errors + said))
    return "; ".join(said)
