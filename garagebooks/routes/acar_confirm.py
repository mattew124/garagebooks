"""Confirming an aCar import: the preview's rows are read and checked, and only when every ticked row is right is
anything saved. A row is a new expense, a merge into an expense the car has, or the car's sale."""

import functools
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import abort, redirect, request, url_for

from .. import db, validation
from .acar_import import (ACAR_CATCHALL, ACAR_CATCHALL_ID, ACAR_CATCHALL_NAME, ACAR_MAX_ROWS, acar_error_list,
                          acar_lists, acar_matches, import_page)
from .expenses import category_wheels, powertrain_errors, save_services, wheels_from
from .registry import Routes

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


# ---- reading the form --------------------------------------------------------------------------------------------

def _target_car(cars):
    """Which car the rows are for: -> a namespace of `car_id`, `car_ids`, `making`, and for a car to be made, what was
    typed (`new_car`) and what it came to (`car_values`, `car_errors`). The car is made only once every row is
    right, so the checks use id 0 for it."""
    car_ids = set(cars)
    making = request.form.get("car_id") == "new"
    target = SimpleNamespace(making=making, new_car=None, car_values=None, car_errors={}, car_ids=car_ids)
    if making:
        target.car_id, target.car_ids = 0, car_ids | {0}
        target.new_car = {k: request.form.get(f"car_{k}", "") for k in ("name", "kind", "make", "model", "vin", "build_year", "model_year", "body_type")}
        target.car_values, target.car_errors = validation.parse_car_form(dict(target.new_car), db.CAR_KINDS)
        cars[0] = {"id": 0, "kind": target.car_values["kind"] if "kind" not in target.car_errors else None, "sold_at": None}
    else:
        target.car_id = request.form.get("car_id", type=int)
        if target.car_id not in car_ids:
            abort(400)
    return target


def _field(n, key):
    return request.form.get(f"{key}_{n}", "")


def _form_row(n):
    f = functools.partial(_field, n)
    row = {"n": n, "kind": f("kind") if f("kind") == "sale" else "expense", "include": bool(f("include")), "date": f("date"),
           "time": f("time"), "category_id": f("category_id"), "vendor": f("vendor"), "amount": f("amount"),
           "odometer_km": f("odometer_km"), "notes": f("notes"), "label": f("label"), "action": f("action") or "new",
           "services": request.form.getlist(f"service_item_{n}"), "duplicates": [], "candidates": [], "note": "",
           "wheels": request.form.getlist(f"wheels_{n}"), "litres": f("litres"), "unit_price": f("unit_price"),
           "partial": bool(f("partial")), "missed": bool(f("missed"))}
    row["item_wheels"] = wheels_from(request.form.getlist, f"service_item_{n}", row["services"])
    return row


def _check_sale(ctx, plan, row):
    values, row_errors = validation.parse_sale({"date": row["date"], "price": row["amount"], "km": row["odometer_km"]},
                                               ctx.tz, plan.now)
    if row_errors:
        plan.errors[row["n"]] = " ".join(row_errors.values())
    elif plan.sales:
        plan.errors[row["n"]] = "Only one sale can be imported."
    else:
        plan.sales.append(values)


def _merge_adds(plan, row, target):
    """What a merge adds to the expense: the odometer, litres and price; ValueError when it can't."""
    adds = {"odometer_km": validation.parse_odometer(row["odometer_km"]),
            "litres": validation.parse_litres(row["litres"]),
            "unit_price": validation.parse_unit_price(row["unit_price"])}
    if target not in plan.own:
        raise ValueError("That expense is not this car's.")
    if any(target == other[0] for other in plan.merges):
        raise ValueError("Another row already merges into that expense. Choose a different one, "
                         "or add this as a new expense.")
    if all(value is None for value in adds.values()):
        raise ValueError("There is no odometer reading or litres to add.")
    return adds


def _check_merge(plan, row):
    try:
        target = int(row["action"])
    except ValueError:
        plan.errors[row["n"]] = "Choose which expense to merge into."
        return
    try:
        adds = _merge_adds(plan, row, target)
    except ValueError as exc:
        plan.errors[row["n"]] = str(exc)
    else:
        adds.update(full_tank=not row["partial"], missed_fill=row["missed"])
        plan.merges.append((target, adds, row["vendor"].strip()[:validation.MAX_TEXT_LEN], row))


def _new_service_item_errors(row):
    """The problem with a service item typed new on the row (its name), as {"service_item": sentence}, or {}."""
    try:
        for value in row["services"]:
            if value.startswith("new:"):
                validation.parse_service_item_name(value[4:])
    except ValueError as exc:
        return {"service_item": str(exc)}
    return {}


def _check_new(ctx, plan, row):
    posted = {k: row[k] for k in ("category_id", "date", "time", "amount", "odometer_km", "vendor", "notes",
                                  "litres", "unit_price")}
    posted.update({k: "1" for k in ("partial", "missed") if row[k]})
    if posted["category_id"] == ACAR_CATCHALL:
        posted["category_id"] = str(ACAR_CATCHALL_ID)
    values, row_errors = validation.parse_expense_form({"car_id": plan.car_id, **posted}, ctx.tz, plan.car_ids, plan.cat_ids)
    if not row_errors:
        row_errors.update(powertrain_errors(plan.car_kind, values["category_id"], row["services"], plan.cats_by_id, plan.items))
    if not row_errors and values["category_id"] == plan.service_category:
        row_errors.update(_new_service_item_errors(row))
    if row_errors:
        plan.errors[row["n"]] = " ".join(row_errors.values())
    else:
        values["wheels"] = category_wheels(plan.cats_by_id, values["category_id"], row["wheels"])
        plan.new.append((values, row))


def _check_row(ctx, plan, row):
    if not row["include"]:
        return
    if row["kind"] == "sale":
        _check_sale(ctx, plan, row)
    elif row["action"] != "new":
        _check_merge(plan, row)
    else:
        _check_new(ctx, plan, row)


def read_form(ctx):
    """The preview form, checked: -> a namespace with the target car, every `rows` as sent, and what each ticked row
    came to: `new` expenses, `merges`, `sales`, or its sentence in `errors` (by row number)."""
    with ctx.connect() as conn:
        cars = {c["id"]: c for c in db.cars(conn)}
        all_categories = db.categories(conn)
    plan = _target_car(cars)
    cats_by_id = {c["id"]: c for c in all_categories}
    cats_by_id[ACAR_CATCHALL_ID] = {"id": ACAR_CATCHALL_ID, "name": ACAR_CATCHALL_NAME, "applies_to": "all"}
    with ctx.connect() as conn:
        own = {r["id"] for r in conn.execute("SELECT id FROM garagebooks.expense WHERE car_id = %s", (plan.car_id,))}
        items = list(db.service_items(conn))
        service_category = db.service_category_id(conn)
    plan = SimpleNamespace(
        **vars(plan), all_categories=all_categories, car_kind=cars[plan.car_id]["kind"], cats_by_id=cats_by_id, cat_ids=set(cats_by_id),
        proposed=request.form.getlist("proposed_item")[:ACAR_MAX_ROWS],
        with_catchall=bool(request.form.get("proposed_catchall")), own=own, items=items, service_category=service_category,
        now=datetime.now(ZoneInfo(ctx.tz)), rows=[], new=[], merges=[], sales=[], errors={})
    for n in range(min(request.form.get("count", type=int) or 0, ACAR_MAX_ROWS)):
        plan.rows.append(_form_row(n))
        _check_row(ctx, plan, plan.rows[-1])
    return plan


def again(ctx, plan, notice=None):
    """The preview as it was sent, with its choices, to put right."""
    with ctx.connect() as conn:
        for row in plan.rows:
            if row["kind"] == "sale":
                continue
            try:
                when = validation.parse_local_datetime(row["date"], row["time"], ctx.tz)
                amount = validation.parse_amount(row["amount"])
            except ValueError:
                when = amount = None
            also = int(row["action"]) if row["action"].isdigit() else None
            _, row["duplicates"], row["candidates"] = acar_matches(ctx, conn, plan.car_id, when, amount, also)
    return import_page(ctx, "acar_preview.html", rows=plan.rows,
                       **acar_lists(ctx, plan.all_categories, plan.car_kind, plan.proposed, plan.with_catchall),
                       errors=plan.errors, car_errors=plan.car_errors,
                       error_list=acar_error_list(plan.rows, plan.errors, plan.car_errors),
                       left_out="", vehicle="", status=400, error=notice, new_car=plan.new_car, kinds=db.CAR_KINDS,
                       car_id="new" if plan.making else str(plan.car_id))


# ---- saving ------------------------------------------------------------------------------------------------------

def _ticked_items(conn, row, created_items):
    """(ids, {id: wheels}) of a row's ticked service items, making the new ones now they are needed."""
    ids, wheels = [], {}
    for value in row["services"]:
        ident = value
        if value.startswith("new:"):
            name = validation.parse_service_item_name(value[4:])
            made = db.add_service_item(conn, name)
            if made is not None:
                created_items.append(made["name"])
            ident = str((made or db.service_item_named(conn, name))["id"])
        ids.append(ident)
        if value in row["item_wheels"]:
            wheels[ident] = row["item_wheels"][value]
    return ids, wheels


def _catchall_id(conn, done):
    """The catch-all category's id, made the first time it is needed (`done` is its state: {"id", "created"})."""
    if done["id"] is None:
        made = db.add_category(conn, ACAR_CATCHALL_NAME)
        done["created"] = ACAR_CATCHALL_NAME if made is not None else None
        done["id"] = made if made is not None else db.category_id_named(conn, ACAR_CATCHALL_NAME)
    return done["id"]


def _save_new(conn, plan, car_id, result):
    """Insert the new expenses. -> how many were saved and how many were already there."""
    saved = skipped = 0
    catchall = {"id": None, "created": None}
    for values, row in plan.new:
        values["car_id"] = car_id
        if values["category_id"] == ACAR_CATCHALL_ID:
            values["category_id"] = _catchall_id(conn, catchall)
        if db.expense_exists(conn, values):      # a double submit imports once
            skipped += 1
            continue
        expense_id = db.insert_expense(conn, values)
        if values["category_id"] == db.service_category_id(conn):
            save_services(conn, expense_id, values["category_id"], *_ticked_items(conn, row, result.created_items))
        saved += 1
    result.created_category = catchall["created"]
    return saved, skipped


def _merge_one(conn, car_id, target, adds, vendor, row, result):
    """Add what a row holds to an expense the car has (blanks only). -> 1 if anything changed, else 0."""
    changed = db.merge_into_expense(conn, car_id, target, vendor=vendor, **adds)
    wheels = validation.parse_wheels(row["wheels"])
    if wheels and db.fill_wheels(conn, car_id, target, wheels):
        changed = 1
    existing = db.get_expense(conn, target)
    if (row["services"] and existing is not None and existing["category"] == db.SERVICE_CATEGORY
            and not db.expense_service_ids(conn, target)):      # blank only, like the rest of a merge
        save_services(conn, target, existing["category_id"], *_ticked_items(conn, row, result.created_items))
        changed = 1
    return changed


def save_plan(ctx, plan):
    """Save what the preview confirmed. -> a namespace of `car_id`, `saved`, `merged`, `skipped`, `created_items` and
    `created_category`."""
    result = SimpleNamespace(car_id=plan.car_id, created_items=[], created_category=None)
    with ctx.connect() as conn:
        if plan.making:
            result.car_id = db.add_car(conn, plan.car_values)
        result.saved, result.skipped = _save_new(conn, plan, result.car_id, result)
        result.merged = sum(_merge_one(conn, result.car_id, target, adds, vendor, row, result)
                            for target, adds, vendor, row in plan.merges)
        for sale in plan.sales:
            db.set_sale(conn, result.car_id, sale["sold_at"], sale["sale_price"], sale["sale_km"])
    return result


@routes.post("/import/acar/confirm")
def acar_import_confirm(ctx):
    plan = read_form(ctx)
    if plan.errors or plan.car_errors:
        return again(ctx, plan)
    if not (plan.new or plan.merges or plan.sales):
        return again(ctx, plan, "Tick at least one cost to import.")
    done = save_plan(ctx, plan)
    ctx.log.info("acar import car=%d%s saved=%d merged=%d sale=%d new_items=%d new_category=%s", done.car_id,
                 " (made)" if plan.making else "", done.saved, done.merged, len(plan.sales), len(done.created_items),
                 bool(done.created_category))
    ctx.refresh_dashboard()
    extra = {"new_car": plan.car_values["name"]} if plan.making else {}
    if done.created_items:
        extra["new_item"] = done.created_items
    if done.created_category:
        extra["new_category"] = done.created_category
    return redirect(url_for("index", msg="imported", n=done.saved, merged=done.merged, sale=len(plan.sales),
                            skipped=done.skipped, **extra, **{"from": "acar"}), 303)
