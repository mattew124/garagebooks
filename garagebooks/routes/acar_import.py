"""Import from aCar: upload its CSV export, preview what it holds, then confirm. Nothing is saved before confirm."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import (render_template, request)

from .. import acar, db, validation
from .registry import Routes
from .expenses import dup_view

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


ACAR_MAX_ROWS = 1000
ACAR_MAX_BYTES = 5 * 1024 * 1024
ACAR_CATCHALL = "new:catchall"      # the catch-all category that is made on import when there is none
ACAR_CATCHALL_NAME = "Expenses"
ACAR_CATCHALL_ID = -1               # stands in for it while rows are checked


SAME_LITRES = Decimal("0.05")
SAME_FILL_KM = 5


def acar_left_out(left_out):
    """'1 sale, 1 note and 3 trips were left out', or ''."""
    names = {"Sold": ("sale", "sales"), "Note": ("note", "notes"), "trips": ("trip", "trips"),
             "no amount": ("record with no cost", "records with no cost"),
             "unreadable": ("record with a date it couldn't read", "records with a date it couldn't read")}
    parts = [f"{n} {names.get(k, (k.lower(), k.lower()))[0 if n == 1 else 1]}" for k, n in left_out.items()]
    return "" if not parts else (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0])


def import_page(ctx, template="acar_upload.html", status=200, **page):
    """An import page (aCar's or Linkt's): `template` with the cars to choose from and the car chosen so far."""
    with ctx.connect() as conn:
        cars = db.cars(conn)
    return render_template(template, cars=cars, car_id=page.pop("car_id", request.args.get("car_id", "")),
                           error=page.pop("error", None), **page), status


@routes.get("/import/acar")
def acar_import_page(ctx):
    return import_page(ctx)


def new_category_choice(value, name):
    """The list entry for a category an import makes when Import is pressed: it doesn't exist until then."""
    return {"id": value, "name": f"{name} (new category)", "kind": "running", "applies_to": "all", "has_period": False,
            "gst_free": False, "per_wheel": False, "has_litres": False}


def acar_lists(ctx, categories, car_kind, new_items, with_catchall):
    """The categories and service items the preview offers: what suits the car, plus what the import
    would make (the catch-all and the new service items), which don't exist until Import is pressed."""
    offered = [c for c in categories if db.applies(c["applies_to"], car_kind)]
    if with_catchall:
        offered.append(new_category_choice(ACAR_CATCHALL, ACAR_CATCHALL_NAME))
    with ctx.connect() as conn:
        items = list(db.service_items(conn))
    items += [{"id": f"new:{name}", "name": f"{name} (new)", "applies_to": "all",
               "per_wheel": db.looks_per_wheel(name)} for name in new_items]
    return {"categories": offered, "items": items, "car_kind": car_kind, "new_items": new_items,
            "with_catchall": with_catchall}


def acar_matches(ctx, conn, car_id, when, amount, also=None):
    """-> (expenses that look like this cost, how the preview shows them, the merge choices). `also` is an
    expense already chosen to merge into, kept as a choice even if the row no longer matches it."""
    found = db.find_duplicates(conn, car_id, when, amount) if when is not None and amount is not None else []
    shown = dup_view(ctx, found)
    choices = list(found) if amount else []
    if also is not None and also not in {m["id"] for m in choices}:
        chosen = db.get_expense(conn, also)
        if chosen is not None and chosen["car_id"] == car_id:
            choices.append(chosen)
    candidates = [{"id": m["id"], "text": f"{d['date']} · {d['category']}"
                   + (f" · {d['vendor']}" if d["vendor"] else "") + f" · {d['amount_text']}"
                   + (" · has an invoice" if m["invoice_url"] or m["invoice_path"] else "")
                   + (f" · {m['odometer_km']:.0f} km" if m["odometer_km"] is not None else " · no odometer")
                   + ("" if not m["has_litres"] else f" · {m['litres']:.2f} L" if m["litres"] is not None else " · no litres")}
                  for m, d in zip(choices, dup_view(ctx, choices), strict=True)]
    return found, shown, candidates


def acar_other_fill(rec, m):
    """Whether saved expense `m` is a different fill-up from `rec`, though the amounts match: round
    amounts repeat. The litres settle it where both have them, else the odometer."""
    if rec.litres is None:
        return False
    if m["litres"] is not None:
        return abs(m["litres"] - rec.litres) > SAME_LITRES
    return (m["odometer_km"] is not None and rec.odometer_km is not None
            and abs(float(m["odometer_km"]) - float(rec.odometer_km)) > SAME_FILL_KM)


def acar_gains(rec, m):
    """Whether merging `rec` into `m` would add a figure it lacks (see db.merge_into_expense)."""
    return bool((rec.odometer_km is not None and m["odometer_km"] is None)
                or (rec.litres is not None and m["has_litres"] and m["litres"] is None))


def acar_default_merges(pending):
    """Which rows merge, and into what: `pending` is (row, record, when, matches). Each saved expense goes
    to one row only, the closest in time first. A row is left unticked when an expense it matches could be
    it; one whose matches are all other fill-ups, or are taken by other rows, is a new cost."""
    pairs = sorted((abs((m["occurred_at"] - when).total_seconds()), row["n"], m["id"])
                   for row, rec, when, found in pending if rec.amount
                   for m in found if acar_gains(rec, m) and not acar_other_fill(rec, m))
    chosen, taken = {}, set()
    for _, n, expense_id in pairs:
        if n not in chosen and expense_id not in taken:
            chosen[n] = expense_id
            taken.add(expense_id)
    for row, rec, _, found in pending:
        if row["n"] in chosen:
            row["action"], row["include"] = str(chosen[row["n"]]), True
        else:
            row["include"] = all(m["id"] in taken or acar_other_fill(rec, m) for m in found)


def acar_preview_rows(ctx, export, car, categories):
    """One row per record, oldest first, every one with a category (what fits none goes to the catch-all)
    and, for a service, its service items ticked. A cost that matches an expense already saved (same
    amount, within the duplicate window) is offered as a merge where that would add an odometer reading,
    and is otherwise left unticked. -> (rows, the new service items' names, whether a catch-all is to be made)."""
    offered = [c for c in categories if db.applies(c["applies_to"], car["kind"])]
    names = {c["name"]: c["id"] for c in offered}
    own = acar.catch_all([c["name"] for c in offered if c["kind"] == "running"])
    catch_value = str(names[own]) if own else ACAR_CATCHALL
    fuel_category = next((c["name"] for c in offered if c["has_litres"]), None)
    out, new_items, pending = [], {}, []
    with ctx.connect() as conn:
        items = {i["name"]: i for i in db.service_items(conn)}
        for n, rec in enumerate(sorted(export.records, key=lambda r: (r.date, r.time))):
            when = datetime.combine(rec.date, rec.time, tzinfo=ZoneInfo(ctx.tz))
            row = {"n": n, "kind": "sale" if rec.kind == "sale" else "expense", "include": True, "action": "new",
                   "date": rec.date.isoformat(), "time": rec.time.strftime("%H:%M"), "category_id": "", "vendor": rec.vendor,
                   "amount": f"{rec.amount:.2f}", "odometer_km": "" if rec.odometer_km is None else f"{rec.odometer_km:.1f}",
                   "notes": rec.notes, "label": rec.label, "duplicates": [], "candidates": [], "services": [], "note": "",
                   "wheels": [], "item_wheels": {}, "litres": "", "unit_price": "", "partial": False, "missed": False}
            if rec.kind == "sale":
                row["include"] = car["sold_at"] is None
                row["note"] = "" if row["include"] else "This car already has a sale recorded; importing this replaces it."
                out.append(row)
                continue
            match = acar.match_category(rec, list(names))
            if match is None and rec.kind == "fillup":
                match = fuel_category       # under whatever name the person gave it
            row["category_id"] = str(names[match]) if match else catch_value
            # Litres only where the category records them: a car that takes no fuel keeps them in the notes.
            if match and next(c for c in offered if c["name"] == match)["has_litres"]:
                row["litres"] = "" if rec.litres is None else f"{rec.litres:.2f}"
                row["unit_price"] = "" if rec.unit_price is None else f"{rec.unit_price:.3f}"
                row["partial"], row["missed"] = not rec.full_tank, rec.missed_fill
                if rec.volume_unit_unknown:
                    row["note"] = (f"aCar has this volume in {rec.volume_unit_unknown!r}, which could be more than one "
                                   "size: enter the litres yourself.")
            if match and next(c for c in offered if c["name"] == match)["per_wheel"]:
                row["wheels"] = acar.wheels_in(rec.subtypes) or []
            if match == db.SERVICE_CATEGORY:
                for subtype in rec.service_subtypes:
                    known = acar.match_service_item(subtype, list(items))
                    if known is None:
                        name = acar.new_item_name(subtype)
                        value = "new:" + new_items.setdefault(name.lower(), name)
                    elif db.applies(items[known]["applies_to"], car["kind"]):
                        value = str(items[known]["id"])
                    else:
                        continue        # the notes still say it was done
                    if value not in row["services"]:
                        row["services"].append(value)
                    sides = acar.wheels_in([subtype])
                    asks = items[known]["per_wheel"] if known else db.looks_per_wheel(value[4:])
                    if sides and asks:      # front and rear named separately add up
                        both = set(row["item_wheels"].get(value, [])) | set(sides)
                        row["item_wheels"][value] = validation.parse_wheels(both)
            found, row["duplicates"], row["candidates"] = acar_matches(ctx, conn, car["id"], when, rec.amount)
            pending.append((row, rec, when, found))
            out.append(row)
    acar_default_merges(pending)
    return out, list(new_items.values()), any(r["category_id"] == ACAR_CATCHALL for r in out)


def acar_error_list(rows, errors, car_errors):
    """What is wrong, in page order, each with where to go: for the summary at the top of the preview."""
    listed = [{"href": "#new-car", "text": f"New car: {message}"} for message in (car_errors or {}).values()]
    by_n = {r["n"]: r for r in rows}
    for n in sorted(errors):
        r = by_n[n]
        listed.append({"href": f"#row-{n}", "text": f"{r['label'] or 'Row ' + str(n + 1)} · {r['date'] or 'no date'} · "
                                                     f"{r['amount'] or 'no amount'}: {errors[n]}"})
    return listed


@routes.post("/import/acar")
def acar_import_preview(ctx):
    with ctx.connect() as conn:
        cars = db.cars(conn)
        categories = db.categories(conn)
    car_ids = {c["id"] for c in cars}
    making = request.form.get("car_id") == "new"
    car_id = 0 if making else request.form.get("car_id", type=int)
    keep = {"car_id": request.form.get("car_id", "")}
    if not making and car_id not in car_ids:
        return import_page(ctx, error="Choose a car, or create a new one from the file.", status=400, **keep)
    upload = request.files.get("file")
    data = upload.read(ACAR_MAX_BYTES + 1) if upload and upload.filename else request.form.get("csv_text", "").encode()
    if not data:
        return import_page(ctx, error="Choose the CSV file aCar exported.", status=400, **keep)
    if len(data) > ACAR_MAX_BYTES:
        return import_page(ctx, error="That file is too large to be an aCar export.", status=400, **keep)
    fill_ups = bool(request.form.get("fill_ups"))
    vehicle = request.form.get("vehicle") or None
    try:
        export = acar.parse(data, vehicle=vehicle, fill_ups=fill_ups)
    except acar.NotAnExport as exc:
        return import_page(ctx, error=str(exc), status=400, **keep)
    if vehicle is None and len(export.vehicles) > 1:
        return import_page(ctx, vehicles=export.vehicles, csv_text=data.decode("utf-8", "replace").lstrip("\ufeff"),
                           fill_ups=fill_ups, **keep)
    if len(export.records) > ACAR_MAX_ROWS:
        return import_page(ctx, error=f"That has {len(export.records)} costs, more than one import takes "
                                 f"({ACAR_MAX_ROWS}). Leave the fill-ups out, or import one vehicle at a time.",
                           status=400, **keep)
    first = next((v for v in export.vehicles if v["name"] == vehicle), None) or (export.vehicles[0] if export.vehicles else None)
    new_car = None
    if making:
        first = first or {}
        new_car = {"name": first.get("name", ""), "kind": first.get("kind", "ICE"), "make": first.get("make", ""),
                   "model": first.get("model", ""), "vin": first.get("vin", ""), "model_year": first.get("year", ""),
                   "build_year": "", "body_type": first.get("body_type", "")}
        car = {"id": 0, "kind": new_car["kind"], "sold_at": None}
    else:
        car = next(c for c in cars if c["id"] == car_id)
    rows, new_items, with_catchall = acar_preview_rows(ctx, export, car, categories)
    ctx.log.debug("acar preview car=%d records=%d left_out=%s new_items=%d", car_id, len(rows), dict(export.left_out), len(new_items))
    return import_page(ctx, "acar_preview.html", rows=rows, **acar_lists(ctx, categories, car["kind"], new_items, with_catchall),
                       errors={}, error_list=[], left_out=acar_left_out(export.left_out),
                       vehicle=vehicle or (export.vehicles[0]["name"] if export.vehicles else ""), new_car=new_car,
                       car_errors={}, kinds=db.CAR_KINDS, **keep)
