"""The small JSON endpoints the pages' scripts call: prefill, duplicates, fuel, odometer, and the import lists."""

import base64
from zoneinfo import ZoneInfo

from flask import jsonify, request

from .. import claims as claim_lib, db, docinfo, fuel, images, invoices, llm, sources, storage, validation, vendors
from ..constants import STORES
from .registry import Routes
from .expenses import dup_view
from .stores import store_for
from .common import today_here

PHOTO_SUFFIX = {"jpeg": ".jpg", "png": ".png", "webp": ".webp", "heic": ".heic"}   # the debug copy of a photo

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.get("/api/import-lists")
def api_import_lists(ctx):
    """The categories and service items as they are now, so an open import page picks up what was added
    elsewhere without losing what has been typed on it."""
    with ctx.connect() as conn:
        return jsonify(categories=[category_json(c) for c in db.categories(conn)],
                       service_items=[{"id": i["id"], "name": i["name"], "applies": i["applies_to"], "per_wheel": i["per_wheel"]}
                                      for i in db.service_items(conn)])


@routes.post("/api/categories")
def api_categories(ctx):
    """Add a category from an import page's dialog. One that exists (ignoring case) is returned as it is."""
    body = request.get_json(silent=True)
    raw = body.get("name") if isinstance(body, dict) else None
    try:
        name = validation.parse_category_name(raw if isinstance(raw, str) else "")
    except ValueError:      # a fixed message: nothing from an exception goes into the response
        return jsonify(error=f"Enter a category name of up to {validation.MAX_CATEGORY_LEN} characters."), 400
    with ctx.connect() as conn:
        made = db.add_category(conn, name)
        wanted = made if made is not None else db.category_id_named(conn, name)
        row = next(c for c in db.categories(conn) if c["id"] == wanted)
    if made is None:
        return jsonify(**category_json(row), existing=True)
    ctx.log.info("category added")
    ctx.refresh_dashboard()
    return jsonify(**category_json(row)), 201


def category_json(c):
    """A category with what an import row's choice needs to know about it (see _category_choice.html)."""
    return {"id": c["id"], "name": c["name"], "applies": c["applies_to"], "period": bool(c["has_period"]),
            "service": c["name"] == db.SERVICE_CATEGORY, "wheels": bool(c["per_wheel"]), "work": db.takes_work_date(c), "litres": bool(c["has_litres"]),
            "gstfree": bool(c["gst_free"]), "purchase": c["kind"] == "purchase"}


@routes.get("/api/reminder-last")
def api_reminder_last(ctx):
    """When a reminder's subject was last done, from the car's expenses: the reminder form counts its next due from it."""
    car_id = request.args.get("car_id", type=int)
    if car_id is None:
        return jsonify(error="car_id required"), 400
    with ctx.connect() as conn:
        row = db.last_done(conn, car_id, request.args.get("category_id", type=int), request.args.get("service_item_id", type=int))
    if row is None:
        return jsonify(date=None, km=None)
    return jsonify(date=row["resolved_at"].astimezone(ZoneInfo(ctx.tz)).date().isoformat(),
                   km=None if row["resolved_km"] is None else float(row["resolved_km"]))


def keep_photo_as_taken(ctx, data):
    """At debug, keep a photo as it was sent (not the PDF made from it), so a crop or straightening that went wrong
    can be reproduced."""
    kind = images.kind_of(data)
    if kind and (kept := invoices.keep_for_debug(data, PHOTO_SUFFIX[kind])):
        ctx.log.debug("prefill original kept=%s", kept)


@routes.post("/api/prefill")
def api_prefill(ctx):
    """Read an invoice (a PDF, or a photo of one) and propose the form's fields, for the Add page: the one just chosen
    on the computer, or one already in a storage (onedrive_id or local_id, and name)."""
    timer = docinfo.Timer()
    upload = request.files.get("invoice_file")
    filename = upload and upload.filename
    data = upload.read() if upload else b""
    kind = next((k for k in STORES if request.form.get(f"{k}_id") and store_for(ctx, k)), None)
    if not upload and kind:
        filename = request.form.get("name", "")
        try:
            data = store_for(ctx, kind).download(request.form[f"{kind}_id"])
        except storage.StorageError as exc:
            ctx.log.warning("prefill from %s failed: %s", STORES[kind]["label"], exc)
            return jsonify(error=exc.user_message), 502
    try:
        # A chosen file may be a photo; one already in a storage is a PDF, or it wouldn't be there.
        if upload:
            keep_photo_as_taken(ctx, data)
            pdf = validation.parse_invoice_upload(filename, data, tidy=not request.form.get("photo_as_taken"))
        else:
            pdf = validation.parse_invoice_pdf(filename, data)
    except validation.Invalid as exc:
        ctx.log.debug("prefill file=%s refused: %s", docinfo.quote(filename), exc)
        return jsonify(error=exc.user_message), 400
    if pdf is None:
        ctx.log.debug("prefill refused: no file sent")
        return jsonify(error="The file didn't arrive. Check the connection and choose it again."), 400
    with ctx.connect() as conn:
        categories = db.categories(conn)
        fuel_types = db.fuel_types(conn)
        learned = db.learned(conn, invoices.LEARN_AFTER)
        multi_amount = db.get_settings(conn)["multi_amount"]
    filename = validation.pdf_name(filename) if upload else filename
    text = invoices.extract_text(pdf)
    again = invoices.reread_fuel(pdf, text)
    guess = invoices.propose("", filename, text, [c["name"] for c in categories], learned, multi_amount,
                             fuel_category=next((c["name"] for c in categories if c["has_litres"]), None),
                             fuel_text=again)
    ai = ask_ai(ctx, text + again, guess, categories, photo=data if upload and images.kind_of(data) else None,
                fuel_types=[t["name"] for t in fuel_types])
    invoices.complete_fuel_figures(guess)       # any two of the amount, litres and price give the third
    with ctx.connect() as conn:
        names = vendors.alias_map(conn)
    fuel_names = {c["name"] for c in categories if c["has_litres"]}
    if guess["litres"] is not None or guess["category"] in fuel_names:      # a fuel receipt: its heading's brand, as it is now
        guess["vendor"] = vendors.from_heading(text + again, names) or vendors.canonical(guess["vendor"], names, fuel=True)
    else:
        guess["vendor"] = vendors.canonical(guess["vendor"], names)
    # A fuel receipt says where it was bought: its station's address, looked up for the heat map.
    location, location_note = None, None
    if guess["time"] or guess["litres"] is not None:
        queries = invoices.station_queries(text + again) or ([guess["address"]] if guess.get("address") else [])
        if guess["vendor"] and queries:             # a station's suburb is not part of its name
            guess["vendor"] = vendors.without_suburb(guess["vendor"], queries[0])
        place = ctx.stations.find(queries, station=vendors.station_names(guess["vendor"], names))
        if place:
            location = place["query"]
            location_note = (f"From the receipt's address{'' if place['exact'] else ' (the street, not the exact spot)'}. "
                             "Map data © OpenStreetMap contributors. ")
        else:
            location_note = "The receipt's address wasn't looked up or found: type the station's town or address. "
    have, missing = docinfo.found(guess)
    ctx.log.debug("prefill file=%s bytes=%d sha384=%s found=%s missing=%s ms=%d", docinfo.quote(filename), len(pdf),
              docinfo.sha12(pdf), have, missing, timer.ms)
    by_name = {c["name"]: c["id"] for c in categories}
    # The form shows any period it holds, so it is only given one its category has.
    if not any(c["name"] == guess["category"] and c["has_period"] for c in categories):
        guess.update(period_start=None, period_end=None)
    if not any(c["name"] == guess["category"] and c["budget_pool"] == claim_lib.RENEWAL_POOL for c in categories):
        guess.update(card_payment_ref=None, bpay_biller_code=None, bpay_ref=None)
    return jsonify(
        preview=_preview(pdf) if upload and images.kind_of(data) else None,
        date=guess["date"].isoformat() if guess["date"] else None,
        category_id=by_name.get(guess["category"]), vendor=guess["vendor"],
        fuel_type_id=next((t["id"] for t in fuel_types if t["name"].lower() == (guess["fuel_grade"] or "").lower()), None),
        amount=f"{guess['amount']:.2f}" if guess["amount"] is not None else None,
        odometer_km=guess["odometer_km"], notes=guess["notes"] or None, time=guess["time"],
        location=location, location_note=location_note,
        litres=None if guess["litres"] is None else f"{guess['litres']:.2f}",
        unit_price=None if guess["unit_price"] is None else f"{guess['unit_price']:.3f}",
        gst_amount=f"{guess['gst_amount']:.2f}" if guess["gst_amount"] is not None else None,
        card_payment_ref=guess["card_payment_ref"], bpay_biller_code=guess["bpay_biller_code"],
        bpay_ref=guess["bpay_ref"],
        period_start=guess["period_start"].isoformat() if guess["period_start"] else None,
        period_end=guess["period_end"].isoformat() if guess["period_end"] else None,
        ai_fields=ai["fields"], ai_by=ai["by"], ai_note=ai["note"])


def _preview(pdf):
    """The page made from a photo, as it will be saved, for the form to show."""
    jpeg = invoices.preview(pdf)
    return None if jpeg is None else "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()


# What the AI is asked for when the rules leave it blank: these always, the fuel figures for a fuel receipt (or one
# whose category is unknown), and the odometer only alongside the others (a receipt rarely prints one).
_AI_ALWAYS = ("date", "amount", "vendor", "category")
_AI_FUEL = ("time", "litres", "unit_price")


def ask_ai(ctx, text, guess, categories, photo=None, fuel_types=()):
    """Fill what the rules left blank in `guess` from the LLM set up in Settings, believing only what llm.checked
    does. `photo` is the upload as taken, when it is a photo: it is sent whenever Settings allows it and any field is
    still blank, because OCR rarely reads everything (the fuel type, a handwritten odometer). Every request counts
    against the daily limit. -> {"fields": the form's names of what it filled, "by": its name, "note": why it couldn't, or None}."""
    done = {"fields": [], "by": None, "note": None}
    with ctx.connect() as conn:
        settings = db.get_llm(conn)
        reader = llm.reader(settings, ctx.secret_box, ctx.llm_transport)
    use_photo = bool(photo) and settings["image"]
    fuel_names = {c["name"] for c in categories if c["has_litres"]}
    wanted = [f for f in _AI_ALWAYS if guess[f] is None]
    fuel = guess["category"] is None or guess["category"] in fuel_names
    if fuel:
        wanted += [f for f in _AI_FUEL if guess[f] is None]
        wanted += ["fuel_grade"] if guess["fuel_grade"] is None and fuel_types else []
        wanted += ["address"] if not invoices.station_queries(text) else []     # the rules read none: for the station's point
    # A receipt rarely prints the odometer, so it is asked for alongside others, or on a fuel receipt (written by hand).
    wanted += ["odometer_km"] if guess["odometer_km"] is None and (wanted or fuel) else []
    if reader is None or not wanted or not (text.strip() or use_photo):
        return done
    names = [c["name"] for c in categories]
    with ctx.connect() as conn:
        allowed = db.take_llm_request(conn, today_here(ctx), settings["daily_limit"])
    if not allowed:
        return {**done, "note": f"Not asked: today's limit of {settings['daily_limit']} requests to {reader.name} is used. "
                                "Change it under Settings, Reading with AI."}
    timer = docinfo.Timer()
    try:
        if use_photo:
            found = llm.checked(reader.read_photo(images.for_reading(photo), wanted, names, fuel_types), None, names,
                                today_here(ctx), guess["amount"], fuel_types)
        else:
            found = llm.checked(reader.read(text, wanted, names, fuel_types), text, names, today_here(ctx), guess["amount"],
                                fuel_types)
    except (llm.LlmError, images.ImageRefused) as exc:
        ctx.log.warning("prefill ai=%s failed: %s", reader.name, exc)
        return {**done, "note": f"{reader.name} couldn't help: {exc.user_message}."}
    for field, value in found.items():
        guess[field] = str(int(value)) if field == "odometer_km" else value
    found.pop("address", None)          # the station's address is looked up for the map, not shown as an AI-filled field
    ctx.log.info("prefill ai=%s photo=%d asked=%s filled=%s ms=%d", reader.name, use_photo,
                 ",".join(wanted), ",".join(found), timer.ms)
    form_name = {"category": "category_id", "fuel_grade": "fuel_type"}
    return {**done, "by": reader.name, "fields": [form_name.get(f, f) for f in found]}


@routes.get("/api/duplicates")
def api_duplicates(ctx):
    """Likely duplicates of the expense being entered: the Add page asks before it submits."""
    car_id = request.args.get("car_id", type=int)
    if car_id is None:
        return jsonify(error="car_id required"), 400
    try:
        when = validation.parse_local_datetime(request.args.get("date"), request.args.get("time"), ctx.tz)
        amount = validation.parse_amount(request.args.get("amount"))
    except validation.Invalid as exc:
        return jsonify(error=exc.user_message), 400
    with ctx.connect() as conn:
        return jsonify(matches=dup_view(ctx, db.find_duplicates(conn, car_id, when, amount)))


@routes.get("/api/fuel")
def api_fuel(ctx):
    """What a fill-up would show once saved, for the form to display while it is being filled in: the distance
    since the last fuel-up, then L/100 km of the tank. The same view the list reads, run on the fill-up and
    undone (see db.fuel_preview), so the two can't disagree. Nothing is saved."""
    with ctx.connect() as conn:
        car_ids = {c["id"] for c in db.cars(conn)}
        cat_ids = {c["id"] for c in db.categories(conn)}
    args = request.args.to_dict()
    args["amount"] = args.get("amount") or "0"
    try:
        validation.parse_amount(args["amount"])
    except ValueError:
        args["amount"] = "0"       # still being typed: the distance can be shown without it
    values, errors = validation.parse_expense_form(args, ctx.tz, car_ids, cat_ids)
    if errors:      # a fixed message: the form says what is wrong with each field when it is saved
        return jsonify(error="Check the car, category, date, time, odometer, litres and price per litre."), 400
    expense_id = request.args.get("expense_id", type=int)
    with ctx.connect() as conn:
        row = db.fuel_preview(conn, values, expense_id)
    if row is None:
        return jsonify(error="No such expense."), 404
    row = {**row, "litres": values.get("litres"), "odometer_km": values.get("odometer_km")}
    figure = row["l_per_100km"] if values.get("litres") is not None else None
    return jsonify(
        distance_km=None if row["distance_km"] is None else float(row["distance_km"]),
        l_per_100km=None if figure is None else float(figure),
        lines=([f"{values['litres']:,.2f} L, worked out from the amount and the price per litre. After a "
                "discount, enter the litres instead."] if values["litres_worked_out"] else []) + fuel.describe(row))


@routes.get("/api/odometer")
def api_odometer(ctx):
    """Odometer at a given local date/time — drives the form's auto-fill. With `estimate=1`, for a car TeslaMate doesn't track:
    the estimate worked out from the readings near that date (garagebooks.odometer_estimate), or null when they give none."""
    car_id = request.args.get("car_id", type=int)
    if car_id is None:
        return jsonify(error="car_id required"), 400
    try:
        when = validation.parse_local_datetime(
            request.args.get("date"), request.args.get("time"), ctx.tz)
    except validation.Invalid as exc:
        return jsonify(error=exc.user_message), 400
    if request.args.get("estimate"):
        with ctx.connect() as conn:
            return jsonify(odometer_km=db.odometer_estimate(conn, car_id, when))
    # Only TeslaMate's: an older reading entered by hand is not the odometer on this day.
    with ctx.connect() as conn:
        reading = sources.odometer_at(conn, ctx.teslamate(), car_id, when, manual=False)
    return jsonify(odometer_km=reading.km if reading else None)
