"""Import from Linkt: upload the toll account's History CSV, preview the costs it holds, then confirm. Nothing is
saved before confirm. Tolls go in a category called Tolls (made on import when there is none). One account can
serve several cars over the years, so each toll is given the car that was owned on its day (bought on or before it,
not sold before it); a toll no car you have owned is left for you to give a car, or to make one for."""

from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import redirect, request, url_for

from .. import db, linkt, validation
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


def linkt_preview_rows(ctx, export, category_names):
    """One row per cost, oldest first, each in the Tolls category (or the one to be made) and for the car owned that
    day. A toll no car was owned for is left unticked, for the new car to be set up; one that looks like an expense the
    car already has (same amount within a day) is flagged and unticked. -> (rows, whether Tolls is to be made)."""
    match = linkt.category_name(category_names)
    value = str(category_names[match]) if match else NEW_CATEGORY
    rows = []
    with ctx.connect() as conn:
        owned = ownership(ctx, conn)
        for n, rec in enumerate(sorted(export.records, key=lambda r: (r.date, r.time))):
            when = datetime.combine(rec.date, rec.time, tzinfo=ZoneInfo(ctx.tz))
            car_id = linkt.owner(rec.date, owned)
            found = [] if car_id is None else db.find_duplicates(conn, car_id, when, rec.amount, window_days=SAME_TOLL_DAYS)
            rows.append({"n": n, "include": car_id is not None and not found, "date": rec.date.isoformat(),
                         "time": rec.time.strftime("%H:%M"), "car_id": NEW_CAR if car_id is None else str(car_id),
                         "category_id": value, "vendor": rec.vendor, "amount": f"{rec.amount:.2f}", "notes": rec.notes,
                         "label": rec.label, "duplicates": dup_view(ctx, found)})
    return rows, match is None and bool(rows)


def unowned(rows):
    """The rows given the new car because no car was owned that day: how many, and the first and last date (or None)."""
    days = sorted(r["date"] for r in rows if r["car_id"] == NEW_CAR)
    return {"n": len(days), "first": days[0], "last": days[-1]} if days else None


def page_lists(categories, rows, with_new, new_car):
    """What the preview shows besides its rows: the categories to choose from (every car's: a row is checked against
    its own car on Import), and the new car's card and the note on it when some tolls need one."""
    return {"categories": categories + ([new_category_choice(NEW_CATEGORY, linkt.CATEGORY)] if with_new else []),
            "car_kind": None, "with_new": with_new, "new_car": new_car, "unowned": unowned(rows), "kinds": db.CAR_KINDS}


def blank_new_car():
    return {"name": "", "kind": "ICE", "make": "", "model": "", "vin": "", "model_year": "", "build_year": "", "body_type": ""}


@routes.post("/import/linkt")
def linkt_import_preview(ctx):
    with ctx.connect() as conn:
        categories = db.categories(conn)
    upload = request.files.get("file")
    data = upload.read(LINKT_MAX_BYTES + 1) if upload and upload.filename else b""
    if not data:
        return import_page(ctx, "linkt_upload.html", error="Choose the CSV file from Linkt's History page.", status=400)
    if len(data) > LINKT_MAX_BYTES:
        return import_page(ctx, "linkt_upload.html", error="That file is too large to be a Linkt history.", status=400)
    try:
        export = linkt.parse(data)
    except linkt.NotAnExport as exc:
        return import_page(ctx, "linkt_upload.html", error=str(exc), status=400)
    if len(export.records) > LINKT_MAX_ROWS:
        return import_page(ctx, "linkt_upload.html", status=400,
                           error=f"That has {len(export.records)} costs, more than one import takes ({LINKT_MAX_ROWS}). "
                                 "Download a shorter period from Linkt and import it in parts.")
    rows, with_new = linkt_preview_rows(ctx, export, {c["name"]: c["id"] for c in categories})
    ctx.log.debug("linkt preview records=%d left_out=%s", len(rows), dict(export.left_out))
    return import_page(ctx, "linkt_preview.html", rows=rows, errors={}, error_list=[], car_errors={},
                       left_out=left_out_text(export.left_out),
                       **page_lists(categories, rows, with_new, blank_new_car() if unowned(rows) else None))


# ---- confirming --------------------------------------------------------------------------------------------------

def _form_row(n):
    def get(key):
        return request.form.get(f"{key}_{n}", "")
    return {"n": n, "include": bool(get("include")), "date": get("date"), "time": get("time"), "category_id": get("category_id"),
            "car_id": get("car_id"), "vendor": get("vendor"), "amount": get("amount"), "notes": get("notes"),
            "label": get("label"), "duplicates": []}


def _check_row(ctx, plan, row):
    """Check a ticked row as the Add page would; its values go to `plan.new`, or its sentence to `plan.errors`."""
    posted = {k: row[k] for k in ("category_id", "date", "time", "amount", "vendor", "notes")}
    if posted["category_id"] == NEW_CATEGORY:
        posted["category_id"] = str(NEW_CATEGORY_ID)
    car_id = "0" if row["car_id"] == NEW_CAR else row["car_id"]
    values, errors = validation.parse_expense_form({"car_id": car_id, **posted}, ctx.tz, set(plan.cars), plan.cat_ids)
    if not errors:
        errors.update(powertrain_errors(plan.cars[values["car_id"]]["kind"], values["category_id"], [], plan.cats_by_id, []))
    if errors:
        plan.errors[row["n"]] = " ".join(errors.values())
    else:
        plan.new.append(values)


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
    return import_page(ctx, "linkt_preview.html", rows=plan.rows, errors=plan.errors, left_out="", status=400, error=notice,
                       error_list=acar_error_list(plan.rows, plan.errors, plan.car_errors), car_errors=plan.car_errors,
                       **page_lists(plan.categories, plan.rows, plan.with_new, plan.new_car))


def save_plan(ctx, plan):
    """Save the confirmed rows. -> (saved, skipped for being saved already, the name of the category made or None,
    the id of the car made or None)."""
    saved = skipped = 0
    tolls = {"id": None, "created": None}
    with ctx.connect() as conn:
        made_car = db.add_car(conn, plan.car_values) if plan.making else None
        for values in plan.new:
            if values["car_id"] == 0:
                values["car_id"] = made_car
            if values["category_id"] == NEW_CATEGORY_ID:
                if tolls["id"] is None:         # made the first time a row needs it
                    made = db.add_category(conn, linkt.CATEGORY)
                    tolls.update(id=made if made is not None else db.category_id_named(conn, linkt.CATEGORY),
                                 created=linkt.CATEGORY if made is not None else None)
                values["category_id"] = tolls["id"]
            if db.expense_exists(conn, values):      # a double submit imports once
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
