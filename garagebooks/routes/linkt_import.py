"""Import from Linkt: upload the toll account's History CSV, preview the costs it holds, then confirm. Nothing is
saved before confirm. Tolls go in a category called Tolls (made on import when there is none)."""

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
SAME_TOLL_DAYS = 1              # an expense this close with the same amount is shown as a possible duplicate


def left_out_text(left_out):
    """'2 payments and 1 account status were left out', or ''."""
    names = {"Payments": ("payment", "payments"), "Account status": ("account change", "account changes"),
             "unreadable": ("row with a date or amount it couldn't read", "rows with a date or amount it couldn't read")}
    parts = [f"{n} {names.get(k, (k.lower(), k.lower()))[0 if n == 1 else 1]}" for k, n in left_out.items()]
    return ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)


def tolls_lists(categories, car_kind, with_new):
    """The categories the preview offers: what suits the car, plus Tolls where it will be made on Import."""
    offered = [c for c in categories if db.applies(c["applies_to"], car_kind)]
    if with_new:
        offered.append(new_category_choice(NEW_CATEGORY, linkt.CATEGORY))
    return {"categories": offered, "car_kind": car_kind, "with_new": with_new}


@routes.get("/import/linkt")
def linkt_import_page(ctx):
    return import_page(ctx, "linkt_upload.html")


def linkt_preview_rows(ctx, export, car, category_names):
    """One row per cost, oldest first, each in the Tolls category (or the one to be made) and unticked when it looks
    like an expense the car already has (same amount within a day). -> (rows, whether Tolls is to be made)."""
    match = linkt.category_name(category_names)
    value = str(category_names[match]) if match else NEW_CATEGORY
    rows = []
    with ctx.connect() as conn:
        for n, rec in enumerate(sorted(export.records, key=lambda r: (r.date, r.time))):
            when = datetime.combine(rec.date, rec.time, tzinfo=ZoneInfo(ctx.tz))
            found = db.find_duplicates(conn, car["id"], when, rec.amount, window_days=SAME_TOLL_DAYS)
            rows.append({"n": n, "include": not found, "date": rec.date.isoformat(), "time": rec.time.strftime("%H:%M"),
                         "category_id": value, "vendor": rec.vendor, "amount": f"{rec.amount:.2f}", "notes": rec.notes,
                         "label": rec.label, "duplicates": dup_view(ctx, found)})
    return rows, match is None and bool(rows)


@routes.post("/import/linkt")
def linkt_import_preview(ctx):
    with ctx.connect() as conn:
        cars = {c["id"]: c for c in db.cars(conn)}
        categories = db.categories(conn)
    car_id = request.form.get("car_id", type=int)
    keep = {"car_id": request.form.get("car_id", "")}
    if car_id not in cars:
        return import_page(ctx, "linkt_upload.html", error="Choose a car.", status=400, **keep)
    upload = request.files.get("file")
    data = upload.read(LINKT_MAX_BYTES + 1) if upload and upload.filename else b""
    if not data:
        return import_page(ctx, "linkt_upload.html", error="Choose the CSV file from Linkt's History page.", status=400, **keep)
    if len(data) > LINKT_MAX_BYTES:
        return import_page(ctx, "linkt_upload.html", error="That file is too large to be a Linkt history.", status=400, **keep)
    try:
        export = linkt.parse(data)
    except linkt.NotAnExport as exc:
        return import_page(ctx, "linkt_upload.html", error=str(exc), status=400, **keep)
    if len(export.records) > LINKT_MAX_ROWS:
        return import_page(ctx, "linkt_upload.html", status=400, **keep,
                           error=f"That has {len(export.records)} costs, more than one import takes ({LINKT_MAX_ROWS}). "
                                 "Download a shorter period from Linkt and import it in parts.")
    car = cars[car_id]
    offered = {c["name"]: c["id"] for c in categories if db.applies(c["applies_to"], car["kind"])}
    rows, with_new = linkt_preview_rows(ctx, export, car, offered)
    ctx.log.debug("linkt preview car=%d records=%d left_out=%s", car_id, len(rows), dict(export.left_out))
    return import_page(ctx, "linkt_preview.html", rows=rows, errors={}, error_list=[],
                       left_out=left_out_text(export.left_out), **tolls_lists(categories, car["kind"], with_new), **keep)


# ---- confirming --------------------------------------------------------------------------------------------------

def _form_row(n):
    def get(key):
        return request.form.get(f"{key}_{n}", "")
    return {"n": n, "include": bool(get("include")), "date": get("date"), "time": get("time"), "category_id": get("category_id"),
            "vendor": get("vendor"), "amount": get("amount"), "notes": get("notes"), "label": get("label"),
            "duplicates": []}


def _check_row(ctx, plan, row):
    """Check a ticked row as the Add page would; its values go to `plan.new`, or its sentence to `plan.errors`."""
    posted = {k: row[k] for k in ("category_id", "date", "time", "amount", "vendor", "notes")}
    if posted["category_id"] == NEW_CATEGORY:
        posted["category_id"] = str(NEW_CATEGORY_ID)
    values, errors = validation.parse_expense_form({"car_id": plan.car_id, **posted}, ctx.tz, {plan.car_id}, plan.cat_ids)
    if not errors:
        errors.update(powertrain_errors(plan.car_kind, values["category_id"], [], plan.cats_by_id, []))
    if errors:
        plan.errors[row["n"]] = " ".join(errors.values())
    else:
        plan.new.append(values)


def read_form(ctx):
    """The preview form, checked: -> a namespace of the car, every `rows` as sent, the `new` expenses the ticked
    rows came to, and `errors` (a sentence for each wrong row, by number)."""
    with ctx.connect() as conn:
        cars = {c["id"]: c for c in db.cars(conn)}
        categories = db.categories(conn)
    car_id = request.form.get("car_id", type=int)
    if car_id not in cars:
        return None
    cats = {c["id"]: c for c in categories}
    cats[NEW_CATEGORY_ID] = {"id": NEW_CATEGORY_ID, "name": linkt.CATEGORY, "applies_to": "all"}
    plan = SimpleNamespace(car_id=car_id, car_kind=cars[car_id]["kind"], categories=categories, cats_by_id=cats,
                           cat_ids=set(cats), with_new=bool(request.form.get("proposed_category")), rows=[], new=[], errors={})
    for n in range(min(request.form.get("count", type=int) or 0, LINKT_MAX_ROWS)):
        plan.rows.append(_form_row(n))
        if plan.rows[-1]["include"]:
            _check_row(ctx, plan, plan.rows[-1])
    return plan


def again(ctx, plan, notice=None):
    """The preview as it was sent, with its choices, to put right."""
    with ctx.connect() as conn:
        for row in plan.rows:
            try:
                when = validation.parse_local_datetime(row["date"], row["time"], ctx.tz)
                found = db.find_duplicates(conn, plan.car_id, when, validation.parse_amount(row["amount"]), window_days=SAME_TOLL_DAYS)
            except ValueError:
                found = []
            row["duplicates"] = dup_view(ctx, found)
    return import_page(ctx, "linkt_preview.html", rows=plan.rows, errors=plan.errors, left_out="", status=400, error=notice,
                       error_list=acar_error_list(plan.rows, plan.errors, {}), car_id=str(plan.car_id),
                       **tolls_lists(plan.categories, plan.car_kind, plan.with_new))


def save_plan(ctx, plan):
    """Save the confirmed rows. -> (saved, skipped for being saved already, the name of the category made or None)."""
    saved = skipped = 0
    tolls = {"id": None, "created": None}
    with ctx.connect() as conn:
        for values in plan.new:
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
    return saved, skipped, tolls["created"]


@routes.post("/import/linkt/confirm")
def linkt_import_confirm(ctx):
    plan = read_form(ctx)
    if plan is None:
        return import_page(ctx, "linkt_upload.html", error="Choose a car.", status=400)
    if plan.errors:
        return again(ctx, plan)
    if not plan.new:
        return again(ctx, plan, "Tick at least one cost to import.")
    saved, skipped, created = save_plan(ctx, plan)
    ctx.log.info("linkt import car=%d saved=%d skipped=%d new_category=%s", plan.car_id, saved, skipped, bool(created))
    ctx.refresh_dashboard()
    extra = {"new_category": created} if created else {}
    return redirect(url_for("index", msg="imported", n=saved, skipped=skipped, **extra, **{"from": "linkt"}), 303)
