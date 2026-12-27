"""The Odometer declarations settings page: its settings and form template, the preview, sending now, and the history.
What a declaration says and how it is sent is declarations.py."""

import io
import re
from datetime import date, time

from flask import redirect, render_template, request, send_file, url_for

from .. import db, declarations, onedrive, pdfform, storage, validation
from ..constants import MESSAGES
from .common import or_404, today_here
from .registry import Routes
from .stores import store_for

routes = Routes()

EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
STATUS = {"prepared": "Prepared, not sent yet", "uploaded": "Filed, not sent yet", "sending": "Delivery not known",
          "sent": "Sent", "failed": "Not sent: will be tried again", "discarded": "Discarded"}
PICK = {"title": "Folder for declaration copies", "browse": "declarations_browse",
        "choose": "declarations_folder", "cancel": "declarations_page"}


def register(app, ctx):
    routes.install(app, ctx)


def status_label(row):
    if row["status"] == "sent" and not row["email_on"]:
        return "Filed (not emailed)"
    return STATUS[row["status"]]


def render_declarations(ctx, status=200, errors=None, notice=None, sent=None):
    """The settings page. `sent` is a refused form, shown back as it was typed."""
    with ctx.connect() as conn:
        row = db.declaration_settings(conn)
        cars = db.cars(conn)
        account = db.onedrive_account(conn) if ctx.drive is not None else None
        history = db.recent_declarations(conn)
        last = declarations.previous(conn, row) if row["car_id"] else None
        recorded = bool(row["car_id"] and db.last_declared(conn, row["car_id"]))
    fields = declarations.template_fields(row)
    return render_template(
        "settings_declarations.html", row=row, sent=sent, errors=errors or {}, notice=notice, cars=cars,
        message=MESSAGES.get(request.args.get("msg", "")), fetched=request.args.get("fetched"),
        fields=fields, mapping=declarations.mapping(row, fields), signatures=declarations.signature_fields(fields),
        choices=declarations.SOURCES, today=today_here(ctx),
        date_formats=declarations.DATE_FORMATS, default_name=declarations.DEFAULT_NAME,
        default_year_end=declarations.DEFAULT_YEAR_END_NAME, history=history, status_label=status_label,
        last=last, recorded=recorded, due=last and declarations.due_on(last[0], row["every_days"]),
        account=account, can_encrypt=ctx.secret_box is not None,
        registered=bool(account and account["client_id"]), connector=ctx.connector is not None), status


@routes.get("/settings/declarations")
def declarations_page(ctx):
    return render_declarations(ctx)


def _whole(low, high, what):
    def parse(raw):
        value = (raw or "").strip()
        if not value.isdigit() or not low <= int(value) <= high:
            raise ValueError(f"Enter {what} from {low} to {high}.")
        return int(value)
    return parse


def _time(raw):
    try:
        return time.fromisoformat((raw or "").strip())
    except ValueError:
        raise ValueError("Enter a time of day, such as 09:00.") from None


def _address(raw):
    value = (raw or "").strip()
    if value and (len(value) > 254 or not EMAIL.fullmatch(value)):
        raise ValueError("Enter one email address.")
    return value or None


def _line(limit, default=None):
    def parse(raw):
        value = (raw or "").strip()
        if len(value) > limit or "\n" in value or "\r" in value:
            raise ValueError(f"Keep it to one line of {limit} characters or fewer.")
        return value or default
    return parse


def _words(limit, default):
    def parse(raw):
        value = (raw or "").replace("\r\n", "\n").strip()
        if len(value) > limit:
            raise ValueError(f"Keep it to {limit} characters or fewer.")
        return value or default
    return parse


def _stamp(raw):
    value = _words(200, "Signed by {signer}\n{time}")(raw)
    try:
        value.encode("cp1252")        # what the stamp's built-in font can draw
    except UnicodeEncodeError:
        raise ValueError("The stamp can only hold Western European characters.") from None
    return value


def _date_format(raw):
    if raw not in declarations.DATE_FORMATS:
        raise ValueError("Choose a date format from the list.")
    return raw


def _previous_date(today):
    def parse(raw):
        value = validation.parse_optional_date(raw)
        if value and value > today:
            raise ValueError("That date is in the future.")
        return value
    return parse


def _odometer(raw):
    value = (raw or "").strip().replace(",", "").replace(" ", "")
    if not value:
        return None
    if not value.isdigit() or int(value) >= 10_000_000:
        raise ValueError("Enter the odometer in whole kilometres.")
    return int(value)


def _parsers(today, row):
    def keeping(name, parse):
        """A field a partial post leaves out keeps what is saved."""
        return lambda raw: row[name] if raw is None else parse(raw)

    return {
        "every_days": keeping("every_days", _whole(1, 366, "a number of days")),
        "send_after": keeping("send_after", _time),
        "recipient": keeping("recipient", _address),
        "subject": keeping("subject", _line(200, "Odometer declaration")),
        "body": keeping("body", _words(5000, "Please find my odometer declaration attached.")),
        "date_format": keeping("date_format", _date_format),
        "account_id_override": keeping("account_id_override", _line(100)),
        "signer_name": keeping("signer_name", _line(64)),
        "stamp_text": keeping("stamp_text", _stamp),
        "name_format": keeping("name_format", lambda raw: declarations.parse_name_pattern(raw, declarations.DEFAULT_NAME)),
        "year_end_name_format": keeping("year_end_name_format", lambda raw: declarations.parse_name_pattern(
            raw, declarations.DEFAULT_YEAR_END_NAME)),
        "split_day": keeping("split_day", _whole(1, 31, "a day")),
        "split_month": keeping("split_month", _whole(1, 12, "a month")),
        "previous_date": keeping("previous_date", _previous_date(today)),
        "previous_odometer": keeping("previous_odometer", _odometer),
    }


def _car(raw, row, cars):
    if raw is None:
        return row["car_id"]
    if not raw:
        return None
    if raw not in {str(c["id"]) for c in cars}:
        raise ValueError("Choose a car from the list.")
    return int(raw)


def _field_choices(row):
    """What each form field takes, from source:<field name> and text:<field name>."""
    chosen, errors = dict(row["fields"]), {}
    for f in declarations.template_fields(row):
        source = request.form.get(f"source:{f.name}")
        if source is None:
            continue
        text = request.form.get(f"text:{f.name}", "").strip()
        if source not in declarations.SOURCES or len(text) > 500:
            errors["fields"] = "Choose what fills each field, with fixed text of at most 500 characters."
            continue
        chosen[f.name] = {"source": source, "text": text}
    return chosen, errors


def _read_settings(ctx, row, cars):
    values, errors = {}, {}
    for name, parse in _parsers(today_here(ctx), row).items():
        try:
            values[name] = parse(request.form.get(name))
        except ValueError as exc:
            errors[name] = str(exc)
    try:
        values["car_id"] = _car(request.form.get("car_id"), row, cars)
    except ValueError as exc:
        errors["car_id"] = str(exc)
    for box in ("enabled", "email_on", "sign_on", "split_on"):
        values[box] = bool(request.form.get(box))
    values["fields"], field_errors = _field_choices(row)
    errors.update(field_errors)
    signature = request.form.get("signature_field", row["signature_field"] or "")
    if signature and signature not in declarations.signature_fields(declarations.template_fields(row)):
        errors["signature_field"] = "Choose a signature field from the list."
    values["signature_field"] = signature or None
    if not errors:
        errors = _cross_check(ctx, values)
    return values, errors


def _cross_check(ctx, values):
    errors = {}
    if values["split_on"]:
        try:
            date(2025, values["split_month"], values["split_day"])      # a day every year has
        except ValueError:
            errors["split_day"] = "That day doesn't exist every year."
    if (values["previous_date"] is None) != (values["previous_odometer"] is None):
        errors["previous_odometer"] = "Enter both the date and the odometer, or neither."
    if values["sign_on"] and values["enabled"]:
        if ctx.secret_box is None:
            errors["sign_on"] = "Signing needs GARAGEBOOKS_ENCRYPTION_KEY."
        elif not values["signer_name"]:
            errors["signer_name"] = "Enter the name to sign as, or turn signing off."
    if values["enabled"]:
        if values["car_id"] is None:
            errors["car_id"] = "Choose the car the declarations are for."
        if values["email_on"] and not values["recipient"]:
            errors["recipient"] = "Enter the address to send to, or turn email off."
    return errors


@routes.post("/settings/declarations")
def declarations_save(ctx):
    with ctx.connect() as conn:
        row, cars = db.declaration_settings(conn), db.cars(conn)
    values, errors = _read_settings(ctx, row, cars)
    if errors:
        return render_declarations(ctx, 400, errors, sent=request.form)
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, **values)
        db.note_declaration_problem(conn, None)       # it is looked at afresh
    ctx.log.info("odometer declaration settings saved")
    return redirect(url_for("declarations_page", msg="settings"), 303)


@routes.post("/settings/declarations/template")
def declarations_template(ctx):
    upload = request.files.get("template")
    data = upload.read(pdfform.MAX_TEMPLATE_BYTES + 1) if upload else b""
    error = None
    if not data:
        error = "Choose the PDF form to upload."
    elif len(data) > pdfform.MAX_TEMPLATE_BYTES:
        error = f"The form is over {pdfform.MAX_TEMPLATE_BYTES // (1024 * 1024)} MB."
    else:
        name = re.sub(r"[\x00-\x1f\\/]", "-", upload.filename or "form.pdf")[-120:]
        try:
            with ctx.connect() as conn:
                declarations.save_template(conn, db.declaration_settings(conn), name, data)
        except pdfform.FormError as exc:
            error = str(exc)
    if error:
        return render_declarations(ctx, 400, {"template": error})
    declarations.fetch_account_id(ctx)        # so a field already holding it is recognised
    return redirect(url_for("declarations_page", msg="declaration_template"), 303)


@routes.post("/settings/declarations/account")
def declarations_account(ctx):
    said = declarations.fetch_account_id(ctx)
    return redirect(url_for("declarations_page", fetched=said, _anchor="account"), 303)


# ---- the sending account ----------------------------------------------------------------------------------------

@routes.post("/settings/declarations/connect")
def declarations_connect(ctx):
    from .onedrive_routes import start_sign_in      # it imports this module
    return start_sign_in(ctx, "send")


@routes.post("/settings/declarations/disconnect")
def declarations_disconnect(ctx):
    or_404(ctx.drive)
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, send_refresh_token=None, send_account=None, send_signin_lost_at=None,
                                 send_signin_checked_at=None)
    ctx.kept["send"].clear()
    ctx.log.info("sending account disconnected")
    return redirect(url_for("declarations_page", msg="send_disconnected"), 303)


# ---- the folder for copies --------------------------------------------------------------------------------------

def _onedrive(ctx):
    return or_404(store_for(ctx, "onedrive"))


@routes.get("/settings/declarations/browse")
def declarations_browse(ctx):
    store = _onedrive(ctx)
    wanted = request.args.get("folder")
    folder_id = None if wanted in (None, "root") else wanted
    if wanted is None:
        folder_id = declarations.settings(ctx)["folder_id"]
    try:
        here, children, _ = store.browse(folder_id, fresh=wanted is None)
    except storage.StorageError as exc:
        return render_declarations(ctx, 400, notice=exc.user_message)
    return render_template("browse.html", kind="onedrive", pick=PICK, car=None, here=here, children=children,
                           is_root=folder_id is None or here["is_root"], error=None, new_name="")


@routes.post("/settings/declarations/folder")
def declarations_folder(ctx):
    if request.form.get("clear"):
        chosen = {"id": None, "path": None}
    else:
        try:
            chosen = _onedrive(ctx).folder(request.form.get("folder_id") or None)
        except storage.StorageError as exc:
            return render_declarations(ctx, 400, notice=exc.user_message)
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, folder_id=chosen["id"], folder_path=chosen["path"])
    return redirect(url_for("declarations_page", msg="declaration_folder"), 303)


# ---- preview, send now, history ---------------------------------------------------------------------------------

def _preview(ctx):
    """Today's PDFs, made and thrown away: nothing is saved, sent or uploaded."""
    now = declarations.now_here(ctx)
    with ctx.connect() as conn:
        row = db.declaration_settings(conn)
        what = declarations.plan(ctx, conn, row, now)
        return what, declarations.render(ctx, conn, row, what, now, keep_certificate=False)


@routes.get("/settings/declarations/preview")
def declarations_preview(ctx):
    try:
        what, parts = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return render_declarations(ctx, 400, notice=str(exc))
    return render_template("declarations_preview.html", plan=what, parts=parts)


@routes.get("/settings/declarations/preview/<int:number>.pdf")
def declarations_preview_pdf(ctx, number):
    try:
        _what, parts = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return render_declarations(ctx, 400, notice=str(exc))
    part = or_404(parts[number] if number < len(parts) else None)
    return send_file(io.BytesIO(part["pdf"]), mimetype="application/pdf", download_name=part["filename"])


@routes.post("/settings/declarations/send")
def declarations_send(ctx):
    """Without `confirm`, what would be sent; with it (the value that page carried), send it."""
    expect = request.form.get("confirm")
    try:
        if expect:
            said = declarations.send(ctx, expect=expect)
            return redirect(url_for("declarations_page", fetched=said[:1].upper() + said[1:] + "."), 303)
        now = declarations.now_here(ctx)
        with ctx.connect() as conn:
            row, unfinished = db.declaration_settings(conn), db.open_declaration(conn)
            if unfinished and unfinished["status"] == "sending":
                raise declarations.Refused(declarations.UNKNOWN)
            if unfinished:
                what, parts = None, db.declaration_parts(conn, unfinished["id"])
                token = f"open:{unfinished['id']}"
            else:
                what = declarations.plan(ctx, conn, row, now)
                declarations.check_form(ctx, row)
                parts, token = what.parts, what.fingerprint
    except (declarations.Refused, pdfform.FormError) as exc:
        return render_declarations(ctx, 400, notice=str(exc))
    except onedrive.OneDriveError as exc:
        return render_declarations(ctx, 400, notice=exc.user_message)
    return render_template("declarations_confirm.html", row=row, parts=parts, token=token, resume=unfinished)


def _resolve(ctx, declaration_id, sent):
    with ctx.connect() as conn:
        or_404(db.get_declaration(conn, declaration_id))
    try:
        done = declarations.resolve(ctx, declaration_id, sent)
    except declarations.Refused as exc:
        return render_declarations(ctx, 409, notice=str(exc))
    if not done:
        return render_declarations(ctx, 409, notice="That declaration has moved on: check its status below.")
    ctx.log.info("declaration %d %s by the owner", declaration_id, "marked sent" if sent else "discarded")
    return redirect(url_for("declarations_page", msg="declaration_marked" if sent else "declaration_discarded"), 303)


@routes.post("/settings/declarations/<int:declaration_id>/sent")
def declarations_mark_sent(ctx, declaration_id):
    return _resolve(ctx, declaration_id, True)


@routes.post("/settings/declarations/<int:declaration_id>/discard")
def declarations_discard(ctx, declaration_id):
    return _resolve(ctx, declaration_id, False)


@routes.get("/settings/declarations/file/<int:part_id>.pdf")
def declarations_file(ctx, part_id):
    with ctx.connect() as conn:
        part = or_404(db.declaration_part(conn, part_id))
    return send_file(io.BytesIO(bytes(part["pdf"])), mimetype="application/pdf", as_attachment=True,
                     download_name=part["filename"])
