"""Odometer declarations: what is set on Settings, Claims (with the claim sign-in's and schedule's settings), and the
preview, sending now and history on the Claims page. The settings are shared by the cars chosen, each with its own
folder and readings. What a declaration says and how it is sent is declarations.py."""

import io
import re
from datetime import date, time, timedelta

from flask import redirect, render_template, request, send_file, url_for

from .. import claims as claim_lib
from .. import db, declarations, declfolder, formtext, lease, onedrive, pdfform, storage, validation
from ..constants import MESSAGES
from .common import car_or_404, or_404, today_here
from .registry import Routes
from .stores import store_for

routes = Routes()

EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")
STATUS = {"prepared": "Prepared, not sent yet", "uploaded": "Filed, not sent yet", "sending": "Delivery not known",
          "sent": "Sent", "failed": "Not sent: will be tried again", "discarded": "Discarded"}
ELECTRIC = ("BEV", "PHEV")                  # the kinds of car whose home charging can be claimed by the kilometre
MONTHS = [(n, date(2025, n, 1).strftime("%B"), (date(2025 + n // 12, n % 12 + 1, 1) - timedelta(days=1)).day)
          for n in range(1, 13)]           # 2025: February has the days it has every year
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


def _default_folder(ctx, car_id):
    """(the car's own OneDrive folder, its "Charging Submissions" subfolder or None), or (None, None) when the car has no
    OneDrive folder or it can't be listed."""
    store = store_for(ctx, "onedrive")
    with ctx.connect() as conn:
        own = db.car_folders(conn).get(car_id)
    if store is None or not own or own["backend"] != "onedrive":
        return None, None
    try:
        _here, children, _files = store.browse(own["folder_id"])
    except storage.StorageError as exc:
        ctx.log.warning("car %d: its folder couldn't be listed: %s", car_id, exc)
        return None, None
    return own, next((c for c in children if c["name"].lower() == declfolder.DEFAULT_FOLDER.lower()), None)


def _method_years(conn, car_id, today):
    """The FBT years of the car's leases up to this one, each with how home charging is claimed in it."""
    years = lease.fbt_years(db.car_leases(conn, car_id), [])
    return [(y, lease.fbt_label(y), db.charging_method(conn, car_id, y) == "per_km")
            for y in years if y <= lease.fbt_year(today)]


def _car_view(ctx, row, car, kept, connected):
    """What the settings page shows of one electric car."""
    today = today_here(ctx)
    mine = declarations.for_car(row, {**(kept or {}), "car_id": car["id"]})
    view = {"id": car["id"], "name": car["name"] or f"Car {car['id']}", "selected": bool(kept and kept["selected"]),
            "folder_id": mine.get("folder_id"), "folder_path": mine.get("folder_path"),
            "previous_date": mine.get("previous_date"), "previous_odometer": mine.get("previous_odometer"),
            "found": None, "trouble": None, "own_folder": None, "default_exists": False}
    with ctx.connect() as conn:
        view["years"] = _method_years(conn, car["id"], today)
    if not (view["selected"] and connected):
        return view
    if view["folder_id"]:
        try:
            looked = declarations.look_in_folder(ctx, mine)
        except declarations.Refused as exc:
            view["trouble"] = str(exc)
        else:
            if looked["found_name"]:
                view["found"] = (looked["found_name"], looked["found_date"], looked["found_odometer"])
    else:
        view["own_folder"], found = _default_folder(ctx, car["id"])
        view["default_exists"] = found is not None
    return view


def render_settings(ctx, status=200, errors=None, notice=None, sent=None):
    """Settings, Claims. `sent` is a refused declaration form, shown back as it was typed."""
    with ctx.connect() as conn:
        row = db.declaration_settings(conn)
        cars = [c for c in db.cars(conn) if c["kind"] in ELECTRIC]
        kept = db.declaration_car_rows(conn)
        account = db.onedrive_account(conn) if ctx.drive is not None else None
    connected = bool(account and account["refresh_token"])
    mailbox = bool(account and account["mail_refresh_token"])
    today = today_here(ctx)
    patterns = {"name_format": row["name_format"] or declarations.DEFAULT_NAME,
                "year_end_name_format": row["year_end_name_format"] or declarations.DEFAULT_YEAR_END_NAME}
    examples = {k: declarations.example_name(v, k.startswith("year_end"), today) for k, v in patterns.items()}
    return render_template(
        "settings_claims.html", row=row, sent=sent, errors=errors or {}, notice=notice,
        cars=[_car_view(ctx, row, c, kept.get(c["id"]), connected) for c in cars],
        message=MESSAGES.get(request.args.get("msg", "")), fetched=request.args.get("fetched"),
        fields=_form_view(row, sent), signatures=declarations.signature_fields(declarations.template_fields(row)),
        profile=declarations.profile_values(row), today=today, date_formats=declarations.DATE_FORMATS,
        patterns=patterns, examples=examples, months=MONTHS, default_folder=declfolder.DEFAULT_FOLDER,
        signer=declarations.signer_name(row) or "", account=account, mailbox=mailbox,
        may_send=declarations.may_send(account), send_from=row["send_from"] or "mailbox",
        can_encrypt=ctx.secret_box is not None, in_use=in_use(row),
        registered=bool(account and account["client_id"]), connector=ctx.connector is not None), status


def claims_view(ctx, conn):
    """What the Claims page shows of declarations."""
    row = db.declaration_settings(conn)
    now = declarations.now_here(ctx)
    cars = []
    for car in db.declaration_cars(conn):
        mine = declarations.for_car(row, car)
        last = declarations.previous(conn, mine)
        cars.append({"id": car["car_id"], "name": car["car_name"] or f"Car {car['car_id']}", "last": last,
                     "recorded": db.last_declared(conn, car["car_id"]) == last,
                     "file": car["found_name"] if last == (car["found_date"], car["found_odometer"]) else None,
                     "due": declarations.next_due_text(mine, last, now), "problem": car["problem"]})
    return {"row": row, "cars": cars, "history": db.recent_declarations(conn),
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


def _parsers(row):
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
    }


def _read_cars(ctx, cars):
    """The cars ticked, and each electric car's "before GarageBooks" reading -> ({car_id: fields}, errors). A partial
    post (no car list in it) leaves what is saved."""
    with ctx.connect() as conn:
        kept = db.declaration_car_rows(conn)
    electric = {str(c["id"]): c["id"] for c in cars if c["kind"] in ELECTRIC}
    ticked = set(request.form.getlist("cars")) if "cars_posted" in request.form else {
        i for i, car_id in electric.items() if car_id in kept and kept[car_id]["selected"]}
    values, errors = {}, {}
    if ticked - set(electric):
        errors["cars"] = "Choose electric or plug-in hybrid cars from the list."
    for text, car_id in electric.items():
        saved = kept.get(car_id) or {}
        mine = {"selected": text in ticked}
        for name, parse in (("previous_date", _previous_date(today_here(ctx))), ("previous_odometer", _odometer)):
            raw = request.form.get(f"{name}_{car_id}")
            try:
                mine[name] = saved.get(name) if raw is None else parse(raw)
            except ValueError as exc:
                errors[f"{name}_{car_id}"] = str(exc)
        if not errors and (mine["previous_date"] is None) != (mine["previous_odometer"] is None):
            errors[f"previous_odometer_{car_id}"] = "Enter both the date and the odometer, or neither."
        if mine["selected"] or car_id in kept or mine.get("previous_date"):
            values[car_id] = mine
    return values, errors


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
    for name, parse in _parsers(row).items():
        try:
            values[name] = parse(request.form.get(name))
        except ValueError as exc:
            errors[name] = str(exc)
    car_values, car_errors = _read_cars(ctx, cars)
    errors.update(car_errors)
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
        errors = _cross_check(ctx, row, values, car_values)
    return values, car_values, errors


def _cross_check(ctx, row, values, car_values):
    errors = {}
    if values["split_on"]:
        try:
            date(2025, values["split_month"], values["split_day"])      # a day every year has
        except ValueError:
            errors["split_day"] = "That day doesn't exist every year."
    if values["sign_on"] and values["enabled"]:
        if ctx.secret_box is None:
            errors["sign_on"] = "Signing needs GARAGEBOOKS_ENCRYPTION_KEY."
        elif not declarations.signer_name({**row, "signer_name": values["signer_name"]}):
            errors["signer_name"] = "Enter the name to sign as, or turn signing off."
    if values["enabled"]:
        chosen = [car_id for car_id, mine in car_values.items() if mine["selected"]]
        if not chosen:
            errors["cars"] = "Choose the cars the declarations are for."
        if values["email_on"] and not values["recipient"]:
            errors["recipient"] = "Enter the address to send to, or turn email off."
        if chosen:
            with ctx.connect() as conn:
                spans = db.per_km_spans(conn)
            if not any(claim_lib.covered(spans, car_id, today_here(ctx)) for car_id in chosen):
                errors["enabled"] = ("None of the chosen cars claims by the kilometre today: choose cents per km for the "
                                     "FBT year on the car's FBT page (with a lease covering today).")
    return errors


@routes.post("/settings/claims/declaration")
def declarations_save(ctx):
    with ctx.connect() as conn:
        row, cars = db.declaration_settings(conn), db.cars(conn)
        had = {c["car_id"]: c["folder_id"] for c in db.declaration_cars(conn)}
    values, car_values, errors = _read_settings(ctx, row, cars)
    if values.get("enabled") and not values.get("send_from"):
        values["send_from"] = "mailbox"      # turned on without choosing: the default, and asked for as such
    if errors:
        return render_settings(ctx, 400, errors, sent=request.form)
    if values["signer_name"] == declarations.signer_name({**row, "signer_name": None}):
        values["signer_name"] = None        # left as the provider's name, so it follows the profile
    with ctx.connect() as conn:
        db.save_declaration_settings(conn, **values)
        for car_id, mine in car_values.items():
            db.save_declaration_car(conn, car_id, **mine)
            db.note_declaration_problem(conn, car_id, None)       # it is looked at afresh
    for car_id, mine in car_values.items():      # a car newly chosen uses its "Charging Submissions" if it has one
        if mine["selected"] and car_id not in had:
            _use_default_folder(ctx, car_id, create=False)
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
    with ctx.connect() as conn:
        account = db.onedrive_account(conn)
    return start_sign_in(ctx, "send", same=bool(account and account["send_refresh_token"]))


@routes.post("/settings/claims/declaration/disconnect")
def declarations_disconnect(ctx):
    or_404(ctx.drive)
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, send_refresh_token=None, send_account=None, send_signin_lost_at=None, send_login=None,
                                 send_signin_checked_at=None)
    ctx.kept["send"].clear()
    ctx.log.info("sending account disconnected")
    return redirect(url_for("settings_claims", msg="send_disconnected", _anchor="declarations-sender"), 303)


# ---- each car's folder ------------------------------------------------------------------------------------------

def _onedrive(ctx):
    return or_404(store_for(ctx, "onedrive"))


def _electric_car(ctx, car_id):
    return or_404(car_or_404(ctx, car_id)["kind"] in ELECTRIC and car_or_404(ctx, car_id))


def _save_folder(ctx, car_id, chosen):
    """Use a folder for a car's declarations (None: none). The folder's forms are read straight away. -> why it can't be
    used, or None."""
    with ctx.connect() as conn:
        invoices = {f["folder_id"] for f in db.car_folders(conn).values()}
    if chosen and (chosen.get("is_root") or chosen["id"] in invoices):
        return "Choose a folder that holds only declarations, not the top of OneDrive or a car's invoice folder."
    chosen = chosen or {"id": None, "path": None}
    with ctx.connect() as conn:
        db.save_declaration_car(conn, car_id, folder_id=chosen["id"], folder_path=chosen["path"], found_name=None,
                                found_date=None, found_odometer=None)
        car = db.declaration_car_rows(conn)[car_id]
        row = db.declaration_settings(conn)
    try:
        declarations.look_in_folder(ctx, declarations.for_car(row, car))
    except declarations.Refused as exc:
        ctx.log.warning("car %d: %s", car_id, exc)      # the settings page says it too
    return None


def _use_default_folder(ctx, car_id, create):
    """Use the car's "Charging Submissions" folder, making it first only when asked to. -> why it couldn't, or None."""
    own, found = _default_folder(ctx, car_id)
    if own is None:
        return "The car has no OneDrive folder that can be read: choose it on the Invoice storage page."
    if found is None and not create:
        return None
    store = _onedrive(ctx)
    try:
        folder_id = found["id"] if found else store.ensure_subfolder(own["folder_id"], declfolder.DEFAULT_FOLDER)
        chosen = store.folder(folder_id)
    except storage.StorageError as exc:
        return exc.user_message
    if found is None:
        ctx.drive_folders.add_folder(chosen)
    return _save_folder(ctx, car_id, chosen)


@routes.get("/settings/claims/declaration/browse/<int:car_id>")
def declarations_browse(ctx, car_id):
    store, car = _onedrive(ctx), _electric_car(ctx, car_id)
    wanted = request.args.get("folder")
    folder_id = None if wanted in (None, "root") else wanted
    if wanted is None:           # choosing has just started: in the folder chosen before, else the car's own
        with ctx.connect() as conn:
            kept = db.declaration_car_rows(conn).get(car_id) or {}
            own = db.car_folders(conn).get(car_id)
        folder_id = kept.get("folder_id") or (own["folder_id"] if own and own["backend"] == "onedrive" else None)
    try:
        here, children, _ = store.browse(folder_id, fresh=wanted is None)
    except storage.StorageError as exc:
        return render_settings(ctx, 400, notice=exc.user_message)
    pick = {"title": f"Declarations folder for {car['name'] or f'Car {car_id}'}", "browse": "declarations_browse",
            "choose": "declarations_folder", "cancel": "settings_claims", "args": {"car_id": car_id}}
    return render_template("browse.html", kind="onedrive", pick=pick, car=None, here=here, children=children,
                           is_root=folder_id is None or here["is_root"], error=None, new_name="")


@routes.post("/settings/claims/declaration/folder/<int:car_id>")
def declarations_folder(ctx, car_id):
    _electric_car(ctx, car_id)
    chosen = None
    if not request.form.get("clear"):
        try:
            chosen = _onedrive(ctx).folder(request.form.get("folder_id") or None)
        except storage.StorageError as exc:
            return render_settings(ctx, 400, notice=exc.user_message)
    problem = _save_folder(ctx, car_id, chosen)
    if problem:
        return render_settings(ctx, 400, notice=problem)
    return redirect(url_for("settings_claims", msg="declaration_folder", _anchor=f"car-{car_id}"), 303)


@routes.post("/settings/claims/declaration/folder/<int:car_id>/default")
def declarations_default_folder(ctx, car_id):
    """The button on the settings page: use "Charging Submissions" in the car's folder, making it if it isn't there."""
    _electric_car(ctx, car_id)
    problem = _use_default_folder(ctx, car_id, create=True)
    if problem:
        return render_settings(ctx, 400, notice=problem)
    return redirect(url_for("settings_claims", msg="declaration_folder", _anchor=f"car-{car_id}"), 303)


# ---- preview, send now, history ---------------------------------------------------------------------------------

def _refused(ctx, notice, status=400):
    from .claims import render_claims      # it imports this module
    return render_claims(ctx, status=status, notice=notice)


def _preview(ctx):
    """Today's PDFs for one car (?car=), made and thrown away: nothing is saved, sent or uploaded. -> (car, plan, parts,
    why the stored copy of the form was used, or None)."""
    car_id = request.args.get("car", type=int)
    now = declarations.now_here(ctx)
    with ctx.connect() as conn:
        row = declarations.car_settings(conn, car_id)
    row, stored, _new = declarations.latest_form(ctx, row)
    row = declarations.look_in_folder(ctx, row, keep=False)
    with ctx.connect() as conn:
        what = declarations.plan(ctx, conn, row, now)
        return car_id, what, declarations.render(ctx, conn, row, what, now, keep_certificate=False), stored


@routes.get("/claims/declarations/preview")
def declarations_preview(ctx):
    try:
        car_id, what, parts, stored = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return _refused(ctx, str(exc))
    return render_template("declarations_preview.html", car_id=car_id, plan=what, parts=parts, stored=stored)


@routes.get("/claims/declarations/preview/<int:number>.pdf")
def declarations_preview_pdf(ctx, number):
    try:
        _car, _what, parts, _stored = _preview(ctx)
    except (declarations.Refused, pdfform.FormError) as exc:
        return _refused(ctx, str(exc))
    part = or_404(parts[number] if number < len(parts) else None)
    return send_file(io.BytesIO(part["pdf"]), mimetype="application/pdf", download_name=part["filename"])


@routes.post("/claims/declarations/send")
def declarations_send(ctx):
    """For one car (`car`). Without `confirm`, what would be sent; with it (the value that page carried), send it."""
    car_id, expect = request.form.get("car", type=int), request.form.get("confirm")
    try:
        if expect:
            said = declarations.send(ctx, car_id, expect=expect)
            return redirect(url_for("claims_page", declared=said[:1].upper() + said[1:] + ".", _anchor="declarations"), 303)
        now = declarations.now_here(ctx)
        with ctx.connect() as conn:
            row, unfinished = declarations.car_settings(conn, car_id), db.open_declaration(conn, car_id)
            if unfinished and unfinished["status"] == "sending":
                raise declarations.Refused(declarations.UNKNOWN)
            parts = db.declaration_parts(conn, unfinished["id"]) if unfinished else None
        if unfinished:
            token = f"open:{unfinished['id']}"
        else:
            row = declarations.look_in_folder(ctx, row)
            with ctx.connect() as conn:
                what = declarations.plan(ctx, conn, row, now)
            declarations.check_form(ctx, row)
            parts, token = what.parts, what.fingerprint
    except (declarations.Refused, pdfform.FormError) as exc:
        return _refused(ctx, str(exc))
    except onedrive.OneDriveError as exc:
        return _refused(ctx, exc.user_message)
    return render_template("declarations_confirm.html", row=row, car_id=car_id, parts=parts, token=token,
                           resume=unfinished)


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
