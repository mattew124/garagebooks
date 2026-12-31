"""Odometer declarations: what is set on Settings, Claims (with the claim sign-in's and schedule's settings), and the
preview, sending now and history on the Claims page. What a declaration says and how it is sent is declarations.py."""

import io
import re
from datetime import date, time

from flask import redirect, render_template, request, send_file, url_for

from .. import claims as claim_lib
from .. import db, declarations, formtext, onedrive, pdfform, storage, validation
from ..constants import MESSAGES
from .common import or_404, today_here
from .registry import Routes
from .stores import store_for

routes = Routes()

EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
STATUS = {"prepared": "Prepared, not sent yet", "uploaded": "Filed, not sent yet", "sending": "Delivery not known",
          "sent": "Sent", "failed": "Not sent: will be tried again", "discarded": "Discarded"}
PICK = {"title": "Folder for declaration copies", "browse": "declarations_browse",
        "choose": "declarations_folder", "cancel": "settings_claims"}
SENDERS = ("mailbox", "other")


def register(app, ctx):
    routes.install(app, ctx)


def status_label(row):
    if row["status"] == "sent" and not row["email_on"]:
        return "Filed (not emailed)"
    return STATUS[row["status"]]


def in_use(row):
    """Are declarations set up at all (so that the Claims page is worth having without a claims connector)?"""
    return row["template"] is not None or row["enabled"]


def _form_view(row, sent):
    """The form's fields as the page lists them: the words beside each, what can fill it and what is selected."""
    fields = declarations.template_fields(row)
    if not fields:
        return []
    labels, state_labels = formtext.labels(bytes(row["template"]))
    chosen = declarations.mapping(row, fields)
    suggested = declarations.suggestions(row, fields, labels)
    out = []
    for f in declarations.fillable(fields):
        options = declarations.choices(row, f)
        for state in f.options:
            said = state_labels.get((f.name, state))
            options[declarations.STATE + state] = f"Tick: {said or state}"
        source = sent.get(f"source:{f.name}") if sent else suggested.get(f.name, chosen[f.name]["source"])
        if source and source not in options and source.startswith(declarations.PROFILE):
            options[source] = f"{source[len(declarations.PROFILE):]} (not in the provider's profile now)"
        out.append({"name": f.name, "label": labels.get(f.name, ""), "value": f.value, "button": f.kind == pdfform.BUTTON,
                    "options": options, "source": source, "suggested": not sent and f.name in suggested,
                    "text": sent.get(f"text:{f.name}", "") if sent else chosen[f.name]["text"]})
    return out


def render_settings(ctx, status=200, errors=None, notice=None, sent=None):
    """Settings, Claims. `sent` is a refused declaration form, shown back as it was typed."""
    with ctx.connect() as conn:
        row = db.declaration_settings(conn)
        cars = db.cars(conn)
        account = db.onedrive_account(conn) if ctx.drive is not None else None
    reconnect = bool(declarations.mailbox_sends(row) and account and account["mail_refresh_token"]
                     and not declarations.may_send(account))
    return render_template(
        "settings_claims.html", row=row, sent=sent, errors=errors or {}, notice=notice, cars=cars,
        message=MESSAGES.get(request.args.get("msg", "")), fetched=request.args.get("fetched"),
        fields=_form_view(row, sent), signatures=declarations.signature_fields(declarations.template_fields(row)),
        profile=declarations.profile_values(row), today=today_here(ctx), date_formats=declarations.DATE_FORMATS,
        default_name=declarations.DEFAULT_NAME, default_year_end=declarations.DEFAULT_YEAR_END_NAME,
        account=account, reconnect=reconnect, send_from=row["send_from"] or "mailbox",
        can_encrypt=ctx.secret_box is not None, in_use=in_use(row),
        registered=bool(account and account["client_id"]), connector=ctx.connector is not None), status


def claims_view(ctx, conn):
    """What the Claims page shows of declarations."""
    row = db.declaration_settings(conn)
    last = declarations.previous(conn, row) if row["car_id"] else None
    return {"row": row, "last": last, "recorded": bool(row["car_id"] and db.last_declared(conn, row["car_id"])),
            "due": last and declarations.due_on(last[0], row["every_days"]), "history": db.recent_declarations(conn),
            "status_label": status_label, "in_use": in_use(row), "report": declarations.per_km_report(ctx, conn)}


@routes.get("/settings/claims")
def settings_claims(ctx):
    return render_settings(ctx)


@routes.post("/settings/claims/code")
def claims_code_save(ctx):
    or_404(ctx.connector)
    channel, mail_from = request.form.get("channel"), request.form.get("mail_from", "").strip()
    if channel not in ("sms", "email") or len(mail_from) > 200:
        return render_settings(ctx, 400, notice="Choose SMS or email, and give the word in 200 characters or fewer.")
    with ctx.connect() as conn:
        db.save_claims_code(conn, channel, mail_from or claim_lib.mail_word(None))
        db.save_claims_code_delete(conn, request.form.get("delete_email") == "1")
    return redirect(url_for("settings_claims", msg="claims_code_saved", _anchor="signin-code"), 303)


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


def _form_url(raw):
    value = (raw or "").strip()
    if value and (len(value) > 2000 or not re.fullmatch(r"https?://[^\s]+", value)):
        raise ValueError("Enter a web address starting with https://.")
    return value or None


def _send_from(raw):
    if raw not in SENDERS:
        raise ValueError("Choose which account sends.")
    return raw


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
        "form_url": keeping("form_url", _form_url),
        "send_from": keeping("send_from", _send_from),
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
    """What each form field takes, from source:<field name> and text:<field name>. -> (the choices, errors, was any
    posted)."""
    chosen, errors, posted = dict(row["fields"]), {}, False
    for f in declarations.fillable(declarations.template_fields(row)):
        source = request.form.get(f"source:{f.name}")
        if source is None:
            continue
        posted = True
        text = request.form.get(f"text:{f.name}", "").strip()
        known = source in declarations.choices(row, f) or source == chosen.get(f.name, {}).get("source")
        if not known or len(text) > 500:
            errors["fields"] = "Choose what fills each field, with fixed text of at most 500 characters."
            continue
        chosen[f.name] = {"source": source, "text": text}
    return chosen, errors, posted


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
    values["fields"], field_errors, posted = _field_choices(row)
    errors.update(field_errors)
    if posted:       # the fields these choices were made for: a form with others isn't sent until looked at
        values["mapped_fields"] = declarations.field_set(declarations.template_fields(row))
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
        if values["car_id"] is not None:
            with ctx.connect() as conn:
                per_km = declarations.per_km_on(conn, values["car_id"], today_here(ctx))
            if not per_km:
                errors["enabled"] = ("Declarations need a current lease for this car with home charging reimbursed at "
                                     "the ATO's cents-per-km rate: tick it on the lease first.")
    return errors


@routes.post("/settings/claims/declaration")
def declarations_save(ctx):
    with ctx.connect() as conn:
        row, cars = db.declaration_settings(conn), db.cars(conn)
    values, errors = _read_settings(ctx, row, cars)
    if values.get("enabled") and not values.get("send_from"):
        values["send_from"] = "mailbox"      # turned on without choosing: the default, and asked for as such
    if errors:
        return render_settings(ctx, 400, errors, sent=request.form)
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, **values)
        db.note_declaration_problem(conn, None)       # it is looked at afresh
    ctx.log.info("odometer declaration settings saved")
    return redirect(url_for("settings_claims", msg="settings", _anchor="declarations"), 303)


@routes.post("/settings/claims/declaration/template")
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
        return render_settings(ctx, 400, {"template": error})
    if ctx.connector is not None:
        declarations.fetch_profile(ctx)        # so that fields can be suggested
    return redirect(url_for("settings_claims", msg="declaration_template", _anchor="form-fields"), 303)


@routes.post("/settings/claims/declaration/profile")
def declarations_profile(ctx):
    said = declarations.fetch_profile(ctx)
    return redirect(url_for("settings_claims", fetched=said, _anchor="form"), 303)


@routes.post("/settings/claims/declaration/form")
def declarations_form(ctx):
    said = declarations.fetch_form(ctx)
    if ctx.connector is not None:
        declarations.fetch_profile(ctx)
    return redirect(url_for("settings_claims", fetched=said, _anchor="form"), 303)


@routes.get("/settings/claims/declaration/form.pdf")
def declarations_form_pdf(ctx):
    """The form as stored, to look at beside its fields."""
    row = declarations.settings(ctx)
    or_404(row["template"])
    return send_file(io.BytesIO(bytes(row["template"])), mimetype="application/pdf", download_name=row["template_name"])


# ---- the sending account ----------------------------------------------------------------------------------------

@routes.post("/settings/claims/declaration/connect")
def declarations_connect(ctx):
    from .onedrive_routes import start_sign_in      # it imports this module
    return start_sign_in(ctx, "send")


@routes.post("/settings/claims/declaration/disconnect")
def declarations_disconnect(ctx):
    or_404(ctx.drive)
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, send_refresh_token=None, send_account=None, send_signin_lost_at=None,
                                 send_signin_checked_at=None)
    ctx.kept["send"].clear()
    ctx.log.info("sending account disconnected")
    return redirect(url_for("settings_claims", msg="send_disconnected", _anchor="declarations-sender"), 303)


# ---- the folder for copies --------------------------------------------------------------------------------------

def _onedrive(ctx):
    return or_404(store_for(ctx, "onedrive"))


@routes.get("/settings/claims/declaration/browse")
def declarations_browse(ctx):
    store = _onedrive(ctx)
    wanted = request.args.get("folder")
    folder_id = None if wanted in (None, "root") else wanted
    if wanted is None:
        folder_id = declarations.settings(ctx)["folder_id"]
    try:
        here, children, _ = store.browse(folder_id, fresh=wanted is None)
    except storage.StorageError as exc:
        return render_settings(ctx, 400, notice=exc.user_message)
    return render_template("browse.html", kind="onedrive", pick=PICK, car=None, here=here, children=children,
                           is_root=folder_id is None or here["is_root"], error=None, new_name="")


@routes.post("/settings/claims/declaration/folder")
def declarations_folder(ctx):
    if request.form.get("clear"):
        chosen = {"id": None, "path": None}
    else:
        try:
            chosen = _onedrive(ctx).folder(request.form.get("folder_id") or None)
        except storage.StorageError as exc:
            return render_settings(ctx, 400, notice=exc.user_message)
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, folder_id=chosen["id"], folder_path=chosen["path"])
    return redirect(url_for("settings_claims", msg="declaration_folder", _anchor="folder"), 303)


# ---- preview, send now, history ---------------------------------------------------------------------------------

def _refused(ctx, notice, status=400):
    from .claims import render_claims      # it imports this module
    return render_claims(ctx, status=status, notice=notice)


def _preview(ctx):
    """Today's PDFs, made and thrown away: nothing is saved, sent or uploaded. -> (plan, parts, why the stored copy of
    the form was used, or None)."""
    now = declarations.now_here(ctx)
    row, stored, _new = declarations.latest_form(ctx, declarations.settings(ctx))
    with ctx.connect() as conn:
        what = declarations.plan(ctx, conn, row, now)
        return what, declarations.render(ctx, conn, row, what, now, keep_certificate=False), stored


@routes.get("/claims/declarations/preview")
def declarations_preview(ctx):
    try:
        what, parts, stored = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return _refused(ctx, str(exc))
    return render_template("declarations_preview.html", plan=what, parts=parts, stored=stored)


@routes.get("/claims/declarations/preview/<int:number>.pdf")
def declarations_preview_pdf(ctx, number):
    try:
        _what, parts, _stored = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return _refused(ctx, str(exc))
    part = or_404(parts[number] if number < len(parts) else None)
    return send_file(io.BytesIO(part["pdf"]), mimetype="application/pdf", download_name=part["filename"])


@routes.post("/claims/declarations/send")
def declarations_send(ctx):
    """Without `confirm`, what would be sent; with it (the value that page carried), send it."""
    expect = request.form.get("confirm")
    try:
        if expect:
            said = declarations.send(ctx, expect=expect)
            return redirect(url_for("claims_page", declared=said[:1].upper() + said[1:] + ".", _anchor="declarations"), 303)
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
        return _refused(ctx, str(exc))
    except onedrive.OneDriveError as exc:
        return _refused(ctx, exc.user_message)
    return render_template("declarations_confirm.html", row=row, parts=parts, token=token, resume=unfinished)


def _resolve(ctx, declaration_id, sent):
    with ctx.connect() as conn:
        or_404(db.get_declaration(conn, declaration_id))
    try:
        done = declarations.resolve(ctx, declaration_id, sent)
    except declarations.Refused as exc:
        return _refused(ctx, str(exc), 409)
    if not done:
        return _refused(ctx, "That declaration has moved on: check its status below.", 409)
    ctx.log.info("declaration %d %s by the owner", declaration_id, "marked sent" if sent else "discarded")
    return redirect(url_for("claims_page", msg="declaration_marked" if sent else "declaration_discarded",
                            _anchor="declarations"), 303)


@routes.post("/claims/declarations/<int:declaration_id>/sent")
def declarations_mark_sent(ctx, declaration_id):
    return _resolve(ctx, declaration_id, True)


@routes.post("/claims/declarations/<int:declaration_id>/discard")
def declarations_discard(ctx, declaration_id):
    return _resolve(ctx, declaration_id, False)


@routes.get("/claims/declarations/file/<int:part_id>.pdf")
def declarations_file(ctx, part_id):
    with ctx.connect() as conn:
        part = or_404(db.declaration_part(conn, part_id))
    return send_file(io.BytesIO(bytes(part["pdf"])), mimetype="application/pdf", as_attachment=True,
                     download_name=part["filename"])
