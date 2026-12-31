"""A car's declarations folder in OneDrive: the newest accepted form in it, which the next declaration carries on from,
and keeping declarations (that folder's files, and copies of the form anywhere) out of the importer and its notices."""

import logging
import re
from datetime import date, datetime

from . import db, pdfform, storage
from .routes.stores import store_for

log = logging.getLogger("garagebooks.declarations")

DEFAULT_FOLDER = "Charging Submissions"
REJECTED = "rejected"                      # a form the provider sent back: not one to carry on from
MAX_ODOMETER = 10_000_000
NAME_DAY = re.compile(r"^(\d{6})\b")
# "YYMMDD - <km> Form.pdf" closes on the date it starts with; "YYMMDD - 31 Mar (<km>).pdf" on the named day before it.
CLOSING_NAME = re.compile(r"^(\d{6}) - (\d[\d, ]*?)(?: ?km)? Form(?: \(?\d+\)?)?\.pdf$", re.IGNORECASE)
YEAR_END_NAME = re.compile(r"^(\d{6}) - (\d{1,2} [A-Za-z]{3,9}) \((\d[\d, ]*?)(?: ?km)?\)(?: \(?\d+\)?)?\.pdf$",
                           re.IGNORECASE)


class FolderError(ValueError):
    """The folder can't be read: nothing is assumed about what is in it."""


def _parsed(text, *formats):
    for wanted in formats:
        try:
            return datetime.strptime(text.strip(), wanted).date()
        except ValueError:
            continue
    return None


def _odometer(text):
    digits = re.sub(r"[,\s]|km", "", str(text), flags=re.IGNORECASE)
    return int(digits) if digits.isdigit() and int(digits) < MAX_ODOMETER else None


def name_day(name):
    """The date a file name starts with (YYMMDD), or None."""
    found = NAME_DAY.match(name)
    return _parsed(found[1], "%y%m%d") if found else None


def from_name(name):
    """(closing date, odometer) a form's file name states, or None."""
    day = name_day(name)
    closing = CLOSING_NAME.match(name)
    if day and closing:
        km = _odometer(closing[2])
        return None if km is None else (day, km)
    year_end = YEAR_END_NAME.match(name)
    if not (day and year_end):
        return None
    km = _odometer(year_end[3])
    for year in (day.year, day.year - 1):          # the newest such day not after the one the form was made
        closed = _parsed(f"{year_end[2]} {year}", "%d %b %Y", "%d %B %Y")
        if closed and closed <= day:
            return None if km is None else (closed, km)
    return None


def from_fields(data, date_fields, odometer_fields, formats):
    """(closing date, odometer) a filled form's fields hold, or None when it isn't one or they can't be read."""
    try:
        values = {f.name: f.value for f in pdfform.fields(data)}
    except pdfform.FormError:
        return None
    day = next((d for d in (_parsed(str(values.get(n) or ""), *formats) for n in date_fields) if d), None)
    km = next((k for k in (_odometer(values.get(n) or "") for n in odometer_fields) if k is not None), None)
    return None if day is None or km is None else (day, km)


def _ours_unsent(f, unsent):
    """Is this file one of our own declarations that never went (or was discarded)?"""
    for part in unsent:
        if part["uploaded_url"]:
            if part["uploaded_url"] == f["web_url"]:
                return True
        elif part["upload_tried"] and f["name"] == part["filename"] and f.get("size") == part["size"]:
            return True
    return False


def newest(ctx, row, reads, today):
    """The newest accepted form in the folder of `row` (a car's declaration settings) -> (file name, closing date,
    odometer), or None when it holds none. `reads` is (date field names, odometer field names, date formats). Every
    file of the folder is noted as a declaration on the way. Raises FolderError."""
    store = store_for(ctx, "onedrive")
    if store is None:
        raise FolderError("OneDrive isn't set up, so the car's declarations folder can't be read.")
    try:
        files = store.pdfs(row["folder_id"])
        with ctx.connect() as conn:
            keep_out(conn, [f["web_url"] for f in files])
            unsent = db.unsent_declaration_files(conn, row["car_id"])
        best = None
        usable = [f for f in files if REJECTED not in f"{f['folder']}/{f['name']}".lower() and not _ours_unsent(f, unsent)]
        # Those without a date in their name first, then the newest: a form closes no later than the date on it.
        for f in sorted(usable, key=lambda f: name_day(f["name"]) or date.max, reverse=True):
            day = name_day(f["name"])
            if day and best and day < best[1]:
                break
            found = from_fields(store.download(f["id"]), *reads) or from_name(f["name"])
            if found and found[0] <= today and (best is None or found > best[1:]):
                best = (f["name"], *found)
    except storage.StorageError as exc:
        raise FolderError(f"The car's declarations folder couldn't be read, so nothing was assumed: "
                          f"{exc.user_message}") from None
    return best


def keep_out(conn, refs):
    """These files are declarations: never imported, and any New invoice notice of one is dropped."""
    if refs:
        db.note_declaration_files(conn, refs, True)
        db.quiet_found_invoices(conn, refs)


def is_form(template, data):
    """Do this PDF's form fields match the stored template's (a filled copy of it, then)?"""
    try:
        theirs, ours = pdfform.fields(data), pdfform.fields(template)
    except pdfform.FormError:
        return False
    return {(f.name, f.kind) for f in theirs} == {(f.name, f.kind) for f in ours}


def note_read(conn, ref, pdf):
    """A PDF has just been read for the importer: is it a copy of the declaration form?"""
    template = db.declaration_settings(conn)["template"]
    if ref and pdf is not None and template is not None and is_form(bytes(template), pdf):
        keep_out(conn, [ref])


def _inside(path, folders):
    path = path.rstrip("/").lower()
    return any(path == f or path.startswith(f + "/") for f in folders)


def not_declarations(conn, kind, folder, files):
    """The files of a listing (of `folder`, a car's folder row, in storage `kind`) that aren't declarations. Those in a
    declarations folder are noted as such."""
    if kind == "onedrive":
        folders = [p.rstrip("/").lower() for p in db.declaration_folder_paths(conn)]
        keep_out(conn, [f["web_url"] for f in files
                        if _inside(f"{folder['folder_path'].rstrip('/')}/{f['folder']}", folders)])
    ours = db.declaration_refs(conn)
    return [f for f in files if f["web_url"] not in ours]
