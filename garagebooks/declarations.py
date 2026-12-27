"""Odometer declarations: every so often, fill the provider's PDF form with the car's readings, sign it, file a copy in
OneDrive and email it (Settings, Odometer declarations; docs/odometer-declarations.md).

The same email is never sent twice. A declaration is recorded, with its PDFs, before anything leaves the app, and
each step is committed on a connection of its own:

    prepared -> uploaded -> sending -> sent
                                    \\-> failed (known not to have left: tried again)

One that stays in `sending` (the process died, or Microsoft gave no clear answer) may or may not have arrived, so it is
never tried again: the owner marks it sent or discards it. A database lock and a unique index keep two processes (the
web app and the job) from making or sending at once.
"""

import base64
import contextlib
import logging
import re
import string
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from cryptography.fernet import InvalidToken

from . import claims as claim_lib
from . import db, jobs, pdfform, sources, storage
from .onedrive import NotConnected, OneDriveError, SignInExpired, graph_error
from .routes.stores import access_token

log = logging.getLogger("garagebooks.declarations")

KEEP, FIXED, ACCOUNT = "keep", "text", "account_id"
SOURCES = {KEEP: "Keep as in the template", FIXED: "Fixed text", "opening_date": "Opening date",
           "opening_odometer": "Opening odometer", "closing_date": "Closing date",
           "closing_odometer": "Closing odometer", "date_signed": "Date signed", ACCOUNT: "Provider account id"}
NEEDED = ("closing_date", "closing_odometer")      # a form sent without them declares nothing
DATE_FORMATS = ("%d/%m/%y", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d")
DEFAULT_NAME = "{closing_date:%y%m%d} - {closing_odo} Form.pdf"
DEFAULT_YEAR_END_NAME = "{run_date:%y%m%d} - 31 Mar ({closing_odo}).pdf"
NAME_DATES = ("closing_date", "opening_date", "run_date")
NAME_NUMBERS = ("closing_odo", "opening_odo")
NAME_DATE_CODES = "yYmdbBaAjHM%"             # none of these can put a slash or a colon in a name
NAME_FORBIDDEN = '"*:<>?/\\|'
NAME_LENGTH = 120
MAX_ATTACHMENT_BYTES = 3 * 1024 * 1024       # sendMail takes about 4 MB with the files written out as text
ACCOUNT_ID_AGE = timedelta(days=1)
SENDER_CHECK_EVERY = timedelta(days=1)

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


def now_here(ctx):
    return datetime.now(ZoneInfo(ctx.tz))


def account_id(row):
    return row["account_id_override"] or row["account_id"]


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


# ---- readings --------------------------------------------------------------------------------------------------

def previous(conn, row):
    """(date, odometer) the next declaration carries on from: the car's last one sent, or else the one entered on the
    settings page as made before GarageBooks. None when there is neither."""
    found = db.last_declared(conn, row["car_id"])
    if found:
        return found
    if row["previous_date"] is None or row["previous_odometer"] is None:
        return None
    return row["previous_date"], row["previous_odometer"]


def _reading(ctx, conn, car_id, when, since):
    """The odometer (whole km) at `when`. A reading entered by hand must be newer than `since`, the last declaration:
    an older one says nothing about the distance covered since."""
    found = sources.odometer_at(conn, ctx.teslamate(conn), car_id, when)
    if found is None or (found.source == "manual" and found.at.astimezone(when.tzinfo).date() <= since):
        raise Refused(f"The odometer on {when:%d/%m/%Y} isn't known. Enter a reading for the car, then try again.")
    return round(found.km)


def plan(ctx, conn, row, now):
    """What today's declaration would say. Raises Refused."""
    car = next((c for c in db.cars(conn) if c["id"] == row["car_id"]), None)
    if car is None:
        raise Refused("Choose the car the declarations are for.")
    last = previous(conn, row)
    if last is None:
        raise Refused("Enter the date and odometer of the last declaration made before GarageBooks: the first one "
                      "carries on from it.")
    since, odometer = last
    today = now.date()
    if since >= today:
        raise Refused(f"The car is already declared up to {since:%d/%m/%Y}.")
    parts = []
    for opening, closing, year_end in periods(since, today, split_of(row)):
        when = now if closing == today else datetime.combine(closing, time(23, 59, 59), now.tzinfo)
        km = _reading(ctx, conn, car["id"], when, since)
        if km < odometer:
            raise Refused(f"The odometer on {closing:%d/%m/%Y} ({km:,} km) is lower than the opening reading "
                          f"({odometer:,} km). Correct the readings, then try again.")
        parts.append(Part(opening, odometer, closing, km, year_end))
        odometer = km
    return Plan(car["id"], car["name"], tuple(parts))


# ---- the form --------------------------------------------------------------------------------------------------

def template_fields(row):
    return pdfform.fields(bytes(row["template"])) if row["template"] else []


def mapping(row, fields):
    """What fills each text and choice field -> {name: {"source", "text"}}: what the owner chose, and for one never
    chosen, the provider account id where the template already holds it, else left as it is."""
    out = {}
    for f in fields:
        if f.kind not in (pdfform.TEXT, pdfform.CHOICE):
            continue
        chosen = row["fields"].get(f.name)
        if chosen is None:
            chosen = {"source": ACCOUNT if account_id(row) and f.value == account_id(row) else KEEP, "text": ""}
        out[f.name] = chosen
    return out


def signature_fields(fields):
    return [f.name for f in fields if f.kind == pdfform.SIGNATURE]


def save_template(conn, row, name, data):
    """Keep an uploaded form. Choices made for fields of the same name stay. Raises pdfform.FormError."""
    fields = pdfform.fields(data)
    signatures = signature_fields(fields)
    signature = row["signature_field"] if row["signature_field"] in signatures else (
        signatures[0] if len(signatures) == 1 else None)
    names = {f.name for f in fields}
    db.save_declaration_settings(conn, template=data, template_name=name, template_at=datetime.now(timezone.utc),
                                 fields={k: v for k, v in row["fields"].items() if k in names},
                                 signature_field=signature)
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
    codes = re.findall(r"%(.?)", spec)
    plain = re.sub(r"%.?", "", spec)
    return all(c and c in NAME_DATE_CODES for c in codes) and re.fullmatch(r"[A-Za-z0-9 ._()-]*", plain) is not None


def file_name(pattern, part, run_date):
    """The part's file name, from a pattern parse_name_pattern has passed."""
    values = {"closing_date": part.closing_date, "opening_date": part.opening_date, "run_date": run_date,
              "closing_odo": part.closing_odometer, "opening_odo": part.opening_odometer}
    out = []
    for literal, field, spec, _conversion in string.Formatter().parse(pattern):
        out.append(literal)
        if field is not None:
            value = values[field]
            out.append(value.strftime(spec or "%y%m%d") if field in NAME_DATES else str(value))
    name = "".join(out).strip(" .")
    return name if name.lower().endswith(".pdf") else name + ".pdf"


def certificate(ctx, conn, row, keep):
    """The signing certificate and key, made the first time (and again when the signer's name changes). With
    keep=False (a preview) a new one is used and not saved."""
    if row["signing_cert"] and pdfform.certificate_name(row["signing_cert"]) == row["signer_name"]:
        try:
            return row["signing_cert"], ctx.secret_box.decrypt(row["signing_key"].encode()).decode()
        except InvalidToken:
            log.warning("the signing key can't be read with GARAGEBOOKS_ENCRYPTION_KEY: making a new one")
    cert, key = pdfform.new_certificate(row["signer_name"])
    if keep:
        db.save_declaration_settings(conn, signing_cert=cert,
                                     signing_key=ctx.secret_box.encrypt(key.encode()).decode())
    return cert, key


def check_form(ctx, row):
    """Raise Refused unless the form can be filled and signed. -> its field mapping."""
    if not row["template"]:
        raise Refused("Upload the provider's PDF form first.")
    chosen = mapping(row, template_fields(row))
    used = {c["source"] for c in chosen.values()}
    missing = [SOURCES[s].lower() for s in NEEDED if s not in used]
    if missing:
        raise Refused(f"Choose which form field takes the {' and the '.join(missing)}.")
    if ACCOUNT in used and not account_id(row):
        raise Refused("A field takes the provider account id, which isn't known. Enter it under Provider account id.")
    if row["sign_on"]:
        if ctx.secret_box is None:
            raise Refused("Signing needs GARAGEBOOKS_ENCRYPTION_KEY, which keeps the signing key encrypted.")
        if not row["signer_name"]:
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
        values = {**figures, "date_signed": today, ACCOUNT: account_id(row)}
        texts = {}
        for name, choice in chosen.items():
            if choice["source"] == KEEP:
                continue
            value = choice["text"] if choice["source"] == FIXED else values[choice["source"]]
            texts[name] = value.strftime(row["date_format"]) if isinstance(value, date) else str(value)
        pdf = pdfform.fill(form, texts, signature)
        if signing:
            stamp = row["stamp_text"].replace("{signer}", row["signer_name"]).replace("{time}", f"{now:%d/%m/%Y %H:%M}")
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


# ---- the provider account id -----------------------------------------------------------------------------------

def fetch_account_id(ctx):
    """Ask the claims connector for the provider's account id and keep it -> what happened, in words. Whatever goes
    wrong, the one already kept stays."""
    if ctx.connector is None:
        return "No claims connector is set up."
    try:
        reply = ctx.connector.account()
    except claim_lib.ConnectorError as exc:
        return exc.user_message
    if reply.needs_signin:
        return "The provider needs signing in (Claims page) before the account id can be fetched."
    if reply.status == 404:
        return "This claims connector can't give the account id."
    found = claim_lib.text(reply.body.get("account_id"), 100) if reply.ok else None
    if not found:
        return "The claims connector didn't give an account id."
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, account_id=found, account_id_at=datetime.now(timezone.utc))
    return "Account id fetched."


def _keep_account_id_fresh(ctx, row):
    if ctx.connector is None or row["account_id_override"]:
        return row
    if row["account_id_at"] and datetime.now(timezone.utc) - row["account_id_at"] < ACCOUNT_ID_AGE:
        return row
    log.debug("provider account id: %s", fetch_account_id(ctx))
    return settings(ctx)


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
    if not (account and account["send_refresh_token"]):
        raise Refused("Connect the sending account first (Odometer declarations settings page).")


def send(ctx, now=None, expect=None):
    """Send the unfinished declaration, or make today's and send it -> what happened. `expect` is what the
    confirmation page showed (its fingerprint, or "open:<id>"). Raises Refused."""
    with exclusive(ctx) as mine:
        if not mine:
            raise Refused(BUSY)
        return _send(ctx, now or now_here(ctx), expect)


def _send(ctx, now, expect=None):
    with ctx.connect() as conn:
        row, unfinished = db.declaration_settings(conn), db.open_declaration(conn)
    if unfinished and unfinished["status"] == "sending":
        _mark_unknown(ctx, unfinished)
        raise Unknown(UNKNOWN)
    if unfinished:
        if expect and expect != f"open:{unfinished['id']}":
            raise Refused("The figures have changed since you looked: check them and confirm again.")
        return deliver(ctx, unfinished["id"])
    row = _keep_account_id_fresh(ctx, row)
    with ctx.connect() as conn:
        what = plan(ctx, conn, row, now)
        if expect and expect != what.fingerprint:
            raise Refused("The figures have changed since you looked: check them and confirm again.")
        _ready_to_email(ctx, conn, row)
        parts = render(ctx, conn, row, what, now, keep_certificate=True)
        new = db.add_declaration(conn, {
            "car_id": what.car_id, "car_name": what.car_name, "closing_date": parts[-1]["closing_date"],
            "closing_odometer": parts[-1]["closing_odometer"], "total_km": what.total_km, "email_on": row["email_on"],
            "recipient": row["recipient"] if row["email_on"] else None, "subject": row["subject"]}, parts)
    log.info("declaration %d prepared: %d file(s)", new, len(parts))
    return deliver(ctx, new)


def _move(ctx, declaration_id, to, from_states, **fields):
    with ctx.connect() as conn:
        return db.move_declaration(conn, declaration_id, to, from_states, **fields)


NOT_YET_SENT = ("prepared", "uploaded", "failed")


def deliver(ctx, declaration_id):
    """File and email a recorded declaration that has not left yet (the caller holds `exclusive`)."""
    with ctx.connect() as conn:
        row = db.declaration_settings(conn)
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
    if not row["folder_id"] or not waiting:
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
    return access_token(ctx, send=True), message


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


# ---- the scheduled job -----------------------------------------------------------------------------------------

def _check_sender(ctx, row):
    """While nothing is due, ask Microsoft once a day whether the sending sign-in still works, so a broken one is
    known before the day it is needed."""
    if not row["email_on"]:
        return
    with ctx.connect() as conn:
        _ready_to_email(ctx, conn, {**row, "recipient": row["recipient"] or "-"})
        account = db.onedrive_account(conn)
    if account["send_signin_lost_at"]:
        raise NotSent("The sending account's sign-in has stopped working: connect it again.")
    checked = account["send_signin_checked_at"]
    if checked and datetime.now(timezone.utc) - checked < SENDER_CHECK_EVERY:
        return
    ctx.kept["send"].clear()
    try:
        access_token(ctx, send=True)
    except SignInExpired as exc:
        raise NotSent(exc.user_message) from None
    except OneDriveError as exc:          # Microsoft out of reach: asked again next time
        log.info("sending sign-in check: %s", exc)


def scheduled(ctx):
    """The hourly job: send when one is due and the time of day has come -> a few words for the Scheduled jobs page."""
    row = settings(ctx)
    if not row["enabled"]:
        return "off"
    now = now_here(ctx)
    with exclusive(ctx) as mine:
        if not mine:
            return "a declaration is being sent"
        try:
            with ctx.connect() as conn:
                unfinished = db.open_declaration(conn)
                last = previous(conn, row)
            if unfinished and unfinished["status"] == "sending":
                _mark_unknown(ctx, unfinished)
                raise Unknown(UNKNOWN)
            if not unfinished and last and now.date() < due_on(last[0], row["every_days"]):
                said = f"next one due {due_on(last[0], row['every_days']):%d %b %Y}"
            elif now.time() < row["send_after"]:
                said = f"waiting until {row['send_after']:%H:%M}"
            else:
                said = None
            if said:
                _check_sender(ctx, row)
            else:
                said = _send(ctx, now)
        except (NotSent, Unknown) as exc:          # told through the declaration or the sign-in itself
            raise jobs.JobError(str(exc)) from None
        except (Refused, pdfform.FormError) as exc:
            with ctx.connect() as conn:
                db.note_declaration_problem(conn, str(exc))
            raise jobs.JobError(str(exc)) from None
    with ctx.connect() as conn:
        db.note_declaration_problem(conn, None)
    return said
