"""Import from Linkt: upload the toll account's History CSV, preview the costs it holds, then confirm. Nothing is
saved before confirm. Tolls go in a category called Tolls (made on import when there is none).

A history doesn't say which car it is for, and a household can have several accounts and cars, so each toll is
matched to the cars owned on its day (bought on or before it, not sold before it). With one, that's the car. With
more, the car its tag or plate was confirmed as before is used, and otherwise the person is asked, once for each tag
or plate; Import remembers the answer. A toll from no car's time is left for a car to be chosen or made."""

import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import redirect, request, url_for

from .. import db, linkt, sources, validation
from ..acar import decode
from .acar_import import acar_error_list, import_page, new_category_choice
from .expenses import dup_view, powertrain_errors
from .registry import Routes

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


LINKT_MAX_ROWS = 1000
LINKT_MAX_BYTES = 5 * 1024 * 1024
NEW_CATEGORY = "new:tolls"      # the Tolls category that is made on import when there is none
NEW_CATEGORY_ID = -1            # stands in for it while rows are checked
NEW_CAR = "new"                 # a row's car when it is for the car this import makes
SKIP = "skip"                   # the answer for tolls not to be imported
IDENTIFIER = re.compile(r"(tag|plate):.{1,40}")
SAME_TOLL_DAYS = 1              # an expense this close with the same amount is shown as a possible duplicate


def left_out_text(left_out):
    """'2 payments and 1 account status were left out', or ''."""
    names = {"Payments": ("payment", "payments"), "Account status": ("account change", "account changes"),
             "unreadable": ("row with a date or amount it couldn't read", "rows with a date or amount it couldn't read")}
    parts = [f"{n} {names.get(k, (k.lower(), k.lower()))[0 if n == 1 else 1]}" for k, n in left_out.items()]
    return ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)


@routes.get("/import/linkt")
def linkt_import_page(ctx):
    return import_page(ctx, "linkt_upload.html")


def ownership(ctx, conn):
    """[(car id, day bought, day sold)] for linkt.owner, in the app's time zone; a day the car has none for is None."""
    def day(moment):
        return None if moment is None else moment.astimezone(ZoneInfo(ctx.tz)).date()
    return [(c["id"], day(c["purchased_at"]), day(c["sold_at"])) for c in db.car_details(conn)]


def match_cars(ctx, records):
    """The records oldest first, each with the car it can be told to be: -> [(record, car id or None, candidates)]."""
    with ctx.connect() as conn:
        owned, known = ownership(ctx, conn), db.linkt_vehicles(conn)
    out = []
    for rec in sorted(records, key=lambda r: (r.date, r.time)):
        candidates = linkt.owned_on(rec.date, owned)
        out.append((rec, linkt.car_for(rec.identifiers, candidates, known), candidates))
    return out


def group_key(rec, candidates):
    """Rows asked about together: the same tag and plate, among the same cars."""
    return "|".join(rec.identifiers) + "#" + ",".join(str(c) for c in candidates)


def questions(matched):
    """What has to be asked: one entry for each group of rows whose car can't be told, in order of first date."""
    groups = {}
    for rec, car_id, candidates in matched:
        if car_id is not None or not candidates:
            continue
        group = groups.setdefault(group_key(rec, candidates), {
            "key": group_key(rec, candidates), "candidates": candidates, "first": rec.date, "n": 0, "roads": [],
            "name": ", ".join(f"{kind.capitalize()} {value}" for kind, value in (i.split(":", 1) for i in rec.identifiers))
                    or "No tag or plate (fees and credits)"})
        group["n"] += 1
        group["last"] = rec.date
        if rec.vendor not in group["roads"] and len(group["roads"]) < 4:
            group["roads"].append(rec.vendor)
    return list(groups.values())


def answers(asked):
    """What was chosen on the question page, {group key: car id, NEW_CAR or SKIP}, kept only when it was offered."""
    sent = {request.form.get(f"group_{n}"): request.form.get(f"answer_{n}", "") for n in range(len(asked))}
    got = {}
    for group in asked:
        choice = sent.get(group["key"], "")
        if choice in {NEW_CAR, SKIP} | {str(c) for c in group["candidates"]}:
            got[group["key"]] = choice
    return got


def teslamate_km(ctx, conn, car_id, when):
    """TeslaMate's odometer for a toll, whose time is only to the minute: its last reading by two minutes after."""
    reading = sources.odometer_at(conn, ctx.teslamate(conn), car_id, when + timedelta(minutes=2), manual=False)
    return None if reading is None else reading.km


def odometer_hint(ctx, conn, car, when):
    """What a row's blank odometer box says for its car (a row's `car` value): TeslaMate's reading, which Import saves
    unless one is typed, or else an estimate, which is only shown. -> {"km": ..., "estimate": ...}, each or None."""
    hint = {"km": None, "estimate": None}
    if car.isdigit() and when is not None:
        km = teslamate_km(ctx, conn, int(car), when)
        if km is not None:
            hint["km"] = f"{km:.0f}"
        else:
            hint["estimate"] = db.odometer_estimate(conn, int(car), when)
    return hint


def linkt_preview_rows(ctx, matched, chosen, category_names):
    """One row per cost, each in the Tolls category (or the one to be made) and for its car, as matched or as chosen.
    A toll from no car's time is left unticked, for the new car to be set up; one that looks like an expense the car
    already has (same amount within a day) is flagged and unticked. -> (rows, whether Tolls is to be made)."""
    match = linkt.category_name(category_names)
    value = str(category_names[match]) if match else NEW_CATEGORY
    rows = []
    with ctx.connect() as conn:
        for n, (rec, car_id, candidates) in enumerate(matched):
            when = datetime.combine(rec.date, rec.time, tzinfo=ZoneInfo(ctx.tz))
            if car_id is not None:
                car = str(car_id)
            elif candidates:
                car = chosen[group_key(rec, candidates)]
            else:
                car = NEW_CAR
            found = (db.find_duplicates(conn, int(car), when, rec.amount, window_days=SAME_TOLL_DAYS)
                     if car.isdigit() else [])
            rows.append({"n": n, "include": bool(candidates) and car != SKIP and not found, "date": rec.date.isoformat(),
                         "time": rec.time.strftime("%H:%M"), "car_id": "" if car == SKIP else car,
                         "unowned": not candidates, "ids": "|".join(rec.identifiers), "category_id": value,
                         "vendor": rec.vendor, "amount": f"{rec.amount:.2f}", "notes": rec.notes, "label": rec.label,
                         "duplicates": dup_view(ctx, found), "odometer_km": "", "hint": odometer_hint(ctx, conn, car, when)})
    return rows, match is None and bool(rows)


def unowned(rows):
    """The rows given the new car because no car was owned that day: how many, and the first and last date (or None)."""
    days = sorted(r["date"] for r in rows if r["car_id"] == NEW_CAR and r["unowned"])
    return {"n": len(days), "first": days[0], "last": days[-1]} if days else None


def page_lists(categories, rows, with_new, new_car):
    """What the preview shows besides its rows: the categories to choose from (every car's: a row is checked against
    its own car on Import), and the new car's card and the note on it when some tolls need one."""
    return {"categories": categories + ([new_category_choice(NEW_CATEGORY, linkt.CATEGORY)] if with_new else []),
            "car_kind": None, "with_new": with_new, "new_car": new_car, "unowned": unowned(rows), "kinds": db.CAR_KINDS}


def blank_new_car():
    return {"name": "", "kind": "ICE", "make": "", "model": "", "vin": "", "model_year": "", "build_year": "", "body_type": ""}


def upload_error(ctx, message):
    return import_page(ctx, "linkt_upload.html", error=message, status=400)


def read_upload(ctx):
    """The file sent (or carried over from the question page), read: -> (bytes, export, None) or (None, None, page)."""
    upload = request.files.get("file")
    data = upload.read(LINKT_MAX_BYTES + 1) if upload and upload.filename else request.form.get("csv_text", "").encode()
    if not data:
        return None, None, upload_error(ctx, "Choose the CSV file from Linkt's History page.")
    if len(data) > LINKT_MAX_BYTES:
        return None, None, upload_error(ctx, "That file is too large to be a Linkt history.")
    try:
        export = linkt.parse(data)
    except linkt.NotAnExport as exc:
        return None, None, upload_error(ctx, str(exc))
    if len(export.records) > LINKT_MAX_ROWS:
        return None, None, upload_error(ctx, f"That has {len(export.records)} costs, more than one import takes "
                                             f"({LINKT_MAX_ROWS}). Download a shorter period from Linkt and import it in parts.")
    return data, export, None


@routes.post("/import/linkt")
def linkt_import_preview(ctx):
    data, export, refused = read_upload(ctx)
    if refused:
        return refused
    matched = match_cars(ctx, export.records)
    asked = questions(matched)
    chosen = answers(asked)
    if len(chosen) < len(asked):
        return import_page(ctx, "linkt_which.html", groups=asked, chosen=chosen, csv_text=decode(data),
                           status=400 if "csv_text" in request.form else 200,
                           error="Answer every question." if "csv_text" in request.form else None)
    with ctx.connect() as conn:
        categories = db.categories(conn)
    rows, with_new = linkt_preview_rows(ctx, matched, chosen, {c["name"]: c["id"] for c in categories})
    ctx.log.debug("linkt preview records=%d asked=%d left_out=%s", len(rows), len(asked), dict(export.left_out))
    needs_car = any(r["car_id"] == NEW_CAR for r in rows)
    return import_page(ctx, "linkt_preview.html", rows=rows, errors={}, error_list=[], car_errors={},
                       left_out=left_out_text(export.left_out),
                       **page_lists(categories, rows, with_new, blank_new_car() if needs_car else None))


# ---- confirming --------------------------------------------------------------------------------------------------

def _form_row(n):
    def get(key):
        return request.form.get(f"{key}_{n}", "")
    return {"n": n, "include": bool(get("include")), "date": get("date"), "time": get("time"), "category_id": get("category_id"),
            "car_id": get("car_id"), "vendor": get("vendor"), "amount": get("amount"), "notes": get("notes"),
            "label": get("label"), "odometer_km": get("odometer_km"), "ids": get("ids"), "unowned": bool(get("unowned")), "duplicates": []}


def _check_row(ctx, plan, row):
    """Check a ticked row as the Add page would; its values go to `plan.new`, or its sentence to `plan.errors`."""
    posted = {k: row[k] for k in ("category_id", "date", "time", "amount", "odometer_km", "vendor", "notes")}
    if posted["category_id"] == NEW_CATEGORY:
        posted["category_id"] = str(NEW_CATEGORY_ID)
    car_id = "0" if row["car_id"] == NEW_CAR else row["car_id"]
    values, errors = validation.parse_expense_form({"car_id": car_id, **posted}, ctx.tz, set(plan.cars), plan.cat_ids)
    if not errors:
        errors.update(powertrain_errors(plan.cars[values["car_id"]]["kind"], values["category_id"], [], plan.cats_by_id, []))
    if errors:
        plan.errors[row["n"]] = " ".join(errors.values())
    else:
        plan.new.append((values, [i for i in row["ids"].split("|") if IDENTIFIER.fullmatch(i)]))


def _new_car(plan):
    """Read the new car's card, once a ticked row is for it (`plan.making`), and let the rows be checked against it."""
    plan.new_car = {k: request.form.get(f"car_{k}", "") for k in blank_new_car()}
    plan.car_values, plan.car_errors = validation.parse_car_form(dict(plan.new_car), db.CAR_KINDS)
    plan.cars[0] = {"id": 0, "kind": plan.car_values["kind"] if "kind" not in plan.car_errors else None, "sold_at": None}


def read_form(ctx):
    """The preview form, checked: -> a namespace of every `rows` as sent, the `new` expenses the ticked rows came to,
    and `errors` (a sentence for each wrong row, by number) and `car_errors` (the new car's, when a row is for it)."""
    with ctx.connect() as conn:
        cars = {c["id"]: c for c in db.cars(conn)}
        categories = db.categories(conn)
    cats = {c["id"]: c for c in categories}
    cats[NEW_CATEGORY_ID] = {"id": NEW_CATEGORY_ID, "name": linkt.CATEGORY, "applies_to": "all"}
    count = min(request.form.get("count", type=int) or 0, LINKT_MAX_ROWS)
    rows = [_form_row(n) for n in range(count)]
    plan = SimpleNamespace(cars=cars, categories=categories, cats_by_id=cats, cat_ids=set(cats), rows=rows, new=[], errors={},
                           with_new=bool(request.form.get("proposed_category")), car_errors={}, car_values=None,
                           new_car=blank_new_car() if any(r["car_id"] == NEW_CAR for r in rows) else None,
                           making=any(r["include"] and r["car_id"] == NEW_CAR for r in rows))
    if plan.new_car is not None:
        _new_car(plan)
    for row in rows:
        if row["include"]:
            _check_row(ctx, plan, row)
    return plan


def again(ctx, plan, notice=None):
    """The preview as it was sent, with its choices, to put right."""
    with ctx.connect() as conn:
        for row in plan.rows:
            try:
                when = validation.parse_local_datetime(row["date"], row["time"], ctx.tz)
                found = db.find_duplicates(conn, int(row["car_id"]), when, validation.parse_amount(row["amount"]),
                                           window_days=SAME_TOLL_DAYS)
            except ValueError:
                found = []
            row["duplicates"] = dup_view(ctx, found)
            try:
                when = validation.parse_local_datetime(row["date"], row["time"], ctx.tz)
            except ValueError:
                when = None
            row["hint"] = odometer_hint(ctx, conn, row["car_id"], when)
    return import_page(ctx, "linkt_preview.html", rows=plan.rows, errors=plan.errors, left_out="", status=400, error=notice,
                       error_list=acar_error_list(plan.rows, plan.errors, plan.car_errors), car_errors=plan.car_errors,
                       **page_lists(plan.categories, plan.rows, plan.with_new, plan.new_car))


def add_readings(ctx, conn, values):
    """What the car and the gantry say about a toll: TeslaMate's odometer (unless one was typed), and where it was:
    TeslaMate's position then, else where the same gantry was recorded before."""
    teslamate = ctx.teslamate(conn)
    if values["odometer_km"] is None:
        values["odometer_km"] = teslamate_km(ctx, conn, values["car_id"], values["occurred_at"])
    notes = values["notes"] or ""
    if notes.startswith("Linkt toll: "):          # a fee or a credit happened nowhere
        spot = (sources.position_at(conn, teslamate, values["car_id"], values["occurred_at"])
                or db.gantry_position(conn, notes.split(". ", 1)[0]))
        if spot:
            values["latitude"], values["longitude"] = spot


def save_plan(ctx, plan):
    """Save the confirmed rows. -> (saved, skipped for being saved already, the name of the category made or None,
    the id of the car made or None)."""
    saved = skipped = 0
    tolls = {"id": None, "created": None}
    with ctx.connect() as conn:
        owned = ownership(ctx, conn)
        made_car = db.add_car(conn, plan.car_values) if plan.making else None
        tracked = {c["id"] for c in plan.cars.values() if c.get("teslamate_car_id") is not None}
        # TeslaMate's cars first, so the gantries they passed are known to the others in the same import.
        for values, identifiers in sorted(plan.new, key=lambda item: item[0]["car_id"] not in tracked):
            if values["car_id"] == 0:
                values["car_id"] = made_car
            if values["category_id"] == NEW_CATEGORY_ID:
                if tolls["id"] is None:         # made the first time a row needs it
                    made = db.add_category(conn, linkt.CATEGORY)
                    tolls.update(id=made if made is not None else db.category_id_named(conn, linkt.CATEGORY),
                                 created=linkt.CATEGORY if made is not None else None)
                values["category_id"] = tolls["id"]
            day = values["occurred_at"].astimezone(ZoneInfo(ctx.tz)).date()
            for identifier in identifiers:         # what was confirmed, for next time
                db.learn_linkt_vehicle(conn, identifier, values["car_id"], linkt.owned_on(day, owned))
            add_readings(ctx, conn, values)
            if db.expense_exists(conn, values):      # a double submit imports once
                db.fill_saved(conn, values)
                skipped += 1
                continue
            db.insert_expense(conn, values)
            saved += 1
    return saved, skipped, tolls["created"], made_car


@routes.post("/import/linkt/confirm")
def linkt_import_confirm(ctx):
    plan = read_form(ctx)
    if plan.errors or (plan.making and plan.car_errors):
        return again(ctx, plan)
    if not plan.new:
        return again(ctx, plan, "Tick at least one cost to import.")
    saved, skipped, created, made_car = save_plan(ctx, plan)
    ctx.log.info("linkt import saved=%d skipped=%d new_category=%s new_car=%s", saved, skipped, bool(created), made_car is not None)
    ctx.refresh_dashboard()
    extra = {"new_category": created} if created else {}
    if made_car is not None:
        extra["new_car"] = plan.car_values["name"]
    return redirect(url_for("index", msg="imported", n=saved, skipped=skipped, **extra, **{"from": "linkt"}), 303)
