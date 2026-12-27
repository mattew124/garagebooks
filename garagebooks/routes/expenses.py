"""The expenses: the list, adding, editing and deleting one, and the form's helpers."""

import contextlib
import functools
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import (g, redirect, render_template, request,
                   url_for)
from psycopg import errors as pg_errors

from .. import chargelink, claims as claim_lib, db, docinfo, lease, reminders, sources, storage, tesla, validation, vendors
from ..constants import MESSAGES
from .registry import Routes
from .common import claim_offer, claim_summary, local_day, offer_args, or_404, today_here
from .stores import store_for, upload_ready

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def ref_category_ids(categories):
    """The categories whose expenses keep a notice's payment references: those paid from the registration pool."""
    return {c["id"] for c in categories if c["budget_pool"] == claim_lib.RENEWAL_POOL}


LIST_STATES = ("ready", "claimed", "unpaid", "blocked")


def after_tax_view(rows, rate_set):
    """What the list shows of the cost after tax, from db.after_tax_facts rows: each packaged expense's cost
    ({id: cost}), how many are packaged, and the total of every expense after tax (None while a packaged one
    can't be worked out, which is whenever no tax bracket is chosen for its income year or an earlier one).
    `rate_set` is whether any bracket is chosen at all."""
    costs, packaged, total, needs_gst = {}, 0, Decimal(0), set()
    for row in rows:
        paid_from_package = lease.is_packaged(row["packaged"], row["lease_id"] is not None, row["kind"], row["per_km"])
        cost = lease.effective_cost(row["amount"], paid_from_package, row["gst_free"], row["marginal_rate"],
                                    gst_amount=row["gst_amount"])
        if paid_from_package:
            packaged += 1
            costs[row["id"]] = cost
            if row["gst_free"] and row["gst_amount"] is None:       # GST only partly applies: it must be entered
                needs_gst.add(row["id"])
        total = None if cost is None or total is None else total + cost
    return {"costs": costs, "packaged": packaged, "total": total, "rate_set": rate_set, "needs_gst": needs_gst}


def form_context(ctx, values=None, errors=None, expense_id=None):
    with ctx.connect() as conn:
        account = db.onedrive_account(conn) if ctx.drive else None
        folders = db.car_folders(conn)
        return {
            # Which storage each car's invoices go to, for the file picker: only where it can be used.
            "car_storage": {car_id: f["backend"] for car_id, f in folders.items() if store_for(ctx, f["backend"])},
            "default_storage": "onedrive" if ctx.drive else "local",
            "cars": sorted(db.cars(conn), key=lambda c: c["sold_at"] is not None),   # sold cars last (the sort is stable)
            # The cars "Fill from TeslaMate" can answer for: ones TeslaMate tracks, while its figures are usable.
            "teslamate_cars": {c["id"] for c in db.cars(conn) if c["teslamate_car_id"] is not None}
                              if ctx.teslamate(conn).usable else set(),
            "categories": db.categories(conn),
            "fuel_types": db.fuel_types(conn),
            "values": values or {},
            "errors": errors or {},
            "view": list_view(ctx),
            "expense_id": expense_id,
            "documents": db.documents(conn, expense_id) if expense_id else [],
            "onedrive_connected": bool(account and account["refresh_token"]),
        }


def dup_view(ctx, matches):
    """Possible duplicates as the page and the JSON endpoint show them."""
    return [{"id": m["id"], "date": m["occurred_at"].astimezone(ZoneInfo(ctx.tz)).strftime("%d %b %Y"),
             "category": m["category"], "vendor": m["vendor"] or "", "amount": f"{m['amount']:.2f}",
             "amount_text": ctx.money(m["amount"]), "edit_url": url_for("edit", expense_id=m["id"])}
            for m in matches]


def powertrain_errors(car_kind, category_id, raw_items, categories, items, stored=None):
    """What a category or service item that doesn't suit the car's powertrain (db.applies) is refused with, as
    {field: text}. `stored` is (car_id, category_id, item ids, car id now) of an expense being edited: what it
    already has is kept even when it no longer applies, so only a change is checked."""
    errors, category = {}, categories.get(category_id)
    same_car = stored is not None and stored[0] == stored[3]
    if category and not db.applies(category["applies_to"], car_kind) and not (same_car and stored[1] == category_id):
        errors["category_id"] = f"{category['name']} does not apply to this kind of car."
    if category and category["name"] == db.SERVICE_CATEGORY:
        kept = set(stored[2]) if same_car else set()
        bad = [i["name"] for i in items if str(i["id"]) in {str(r) for r in raw_items}
               and not db.applies(i["applies_to"], car_kind) and i["id"] not in kept]
        if bad:
            errors["service_item"] = ", ".join(bad) + (" does not" if len(bad) == 1 else " do not") + " apply to this kind of car."
    return errors


def work_fields_for(category, ticked_items, values, errors):
    """Drop what the category doesn't ask for (the form hides it, so whatever it holds was typed for another one):
    the service date and further times unless it is work on the car, their wheels unless there is a wheel to say."""
    if category is None or not db.takes_work_date(category):
        values.update(service_at=None, visits=[])
        errors.pop("service_date", None)
        errors.pop("visits", None)
    elif not (category["per_wheel"] or any(i["per_wheel"] for i in ticked_items)):
        for visit in values["visits"]:
            visit["wheels"] = None


def parse(ctx, form, check_duplicates=False, stored=None):
    """-> (values, errors). With check_duplicates, a likely duplicate is reported as
    errors["_duplicates"] (before anything is uploaded) unless the owner has said to save anyway.
    `stored` is (car id, category id, service item ids) of the expense being edited."""
    with ctx.connect() as conn:
        cars = {c["id"]: c for c in db.cars(conn)}
        cats = {c["id"]: c for c in db.categories(conn)}
        items = db.service_items(conn)
        fuel_ids = {t["id"] for t in db.fuel_types(conn)}
    car_ids, cat_ids = set(cars), set(cats)
    values, errors = validation.parse_expense_form(form, ctx.tz, car_ids, cat_ids, ref_category_ids(cats.values()))
    values["wheels"] = category_wheels(cats, values.get("category_id"), form.getlist("wheels"))
    values["visits"], visit_error = validation.parse_visits(visit_rows_of(form), ctx.tz)
    if visit_error:
        errors["visits"] = visit_error
    ticked = set(form.getlist("service_item"))
    work_fields_for(cats.get(values.get("category_id")), [i for i in items if str(i["id"]) in ticked], values, errors)
    try:
        values["fuel_type_id"] = validation.parse_fuel_type(form.get("fuel_type"), fuel_ids)
    except ValueError as exc:
        errors["fuel_type"] = str(exc)
    if values.get("litres") is None:       # a type says what the litres were: without litres there is nothing to say
        values["fuel_type_id"] = None
    if not errors:
        car_now = values["car_id"]
        errors.update(powertrain_errors(cars[car_now].get("kind"), values["category_id"], form.getlist("service_item"),
                                        cats, items, stored and (*stored, car_now)))
    if check_duplicates and not errors and not form.get("confirm_duplicate"):
        with ctx.connect() as conn:
            matches = db.find_duplicates(conn, values["car_id"], values["occurred_at"], values["amount"])
        if matches:
            ctx.log.debug("duplicate check: %d possible duplicate(s) of car=%d, held for confirmation", len(matches),
                      values["car_id"])
            return values, {"_duplicates": dup_view(ctx, matches)}
    if form.get("remove_invoice"):
        values["invoice_path"] = None       # the file itself stays in the folder
    if not (ctx.drive or ctx.local):
        return values, errors
    upload = request.files.get("invoice_file")
    try:
        pdf = validation.parse_invoice_upload(upload and upload.filename, upload.read() if upload else b"",
                                              tidy=not request.form.get("photo_as_taken"))
    except ValueError as exc:
        errors["invoice_file"] = str(exc)
        return values, errors
    if pdf is None:
        return values, errors
    if errors:
        errors["invoice_file"] = "Fix the fields above, then choose the file again."
        return values, errors
    if not upload_ready(ctx, values["car_id"]):
        # No folder for this car, or its storage isn't connected: that must not stop the expense being saved.
        ctx.log.info("invoice upload skipped: no invoice storage is set up for car %s", values["car_id"])
        g.invoice_note = "not_uploaded"
        return values, errors
    had_invoice = bool(values["invoice_url"] or values["invoice_path"])
    try:
        store, ref = upload_invoice(ctx, values, pdf)
    except storage.StorageError as exc:
        ctx.log.warning("invoice upload failed: %s", exc)
        errors["invoice_file"] = exc.user_message
        return values, errors
    # The new file is the expense's invoice, wherever the one before it was.
    values["invoice_url"] = values["invoice_path"] = None
    values[store.ref_field] = ref
    g.invoice_note = "replaced" if had_invoice else "uploaded"
    ctx.log.info("invoice uploaded to %s (%d bytes)", store.name, len(pdf))
    return values, errors


def saved_msg(base):
    """The notice after saving: says what happened to an uploaded invoice, if one was chosen."""
    note = getattr(g, "invoice_note", None)
    if note == "not_uploaded":
        return base + "_not_uploaded"
    if note == "replaced" and base == "updated":
        return "updated_replaced"
    return base + "_uploaded" if note else base


def upload_invoice(ctx, values, pdf):
    """Save the PDF in the car's folder, in its category's subfolder. -> (the storage it went to,
    the file's reference there)."""
    with ctx.connect() as conn:
        folder = db.car_folders(conn).get(values["car_id"])
        store = store_for(ctx, folder["backend"]) if folder else None
        category_row = next(c for c in db.categories(conn) if c["id"] == values["category_id"])
        category = category_row["name"]
        settings_row = db.get_settings(conn)
        car_name = next((c["name"] for c in db.cars(conn) if c["id"] == values["car_id"]), None)
    if store is None:      # parse() checks upload_ready first; the folder was cleared in between
        raise storage.StorageError("Choose a folder for this car on the Invoice storage page first.")
    name = validation.invoice_filename(
        values["occurred_at"], category, values["vendor"], settings_row["invoice_date_format"],
        settings_row["invoice_name_format"], car=car_name, amount=values["amount"])
    timer = docinfo.Timer()
    subfolder = validation.safe_folder_name(category_row["upload_folder"] or category)
    ref = store.upload(store.ensure_subfolder(folder["folder_id"], subfolder), name, pdf)
    with ctx.connect() as conn:       # the stored copy is recognised by its bytes (the expense takes it on saving)
        db.record_file_hash(conn, ref, db.file_digest(pdf))
    ctx.log.debug("upload name=%s to=%s subfolder=%s bytes=%d sha256=%s category=%r ms=%d", docinfo.quote(name),
              store.kind, subfolder, len(pdf), docinfo.sha12(pdf), category, timer.ms)
    return store, ref


def wheels_from(getlist, prefix, item_values):
    """{service item value: wheels} from a form's ticks, named `<prefix>_wheels_<value>`."""
    got = {str(v): validation.parse_wheels(getlist(f"{prefix}_wheels_{v}")) for v in item_values}
    return {v: w for v, w in got.items() if w}


def category_wheels(categories_by_id, category_id, raw):
    """The wheels ticked for the expense itself, only where its category asks which."""
    return validation.parse_wheels(raw) if (categories_by_id.get(category_id) or {}).get("per_wheel") else None


def save_services(conn, expense_id, category_id, raw_ids, wheels=None):
    """Keep the service items ticked for an expense: only for the Service category, and only real items."""
    ids = []
    if category_id == db.service_category_id(conn):
        items = db.service_items(conn)
        ids = validation.parse_service_ids(raw_ids, {i["id"] for i in items})
    else:
        items = []
    per_wheel = {i["id"] for i in items if i["per_wheel"]}
    db.set_expense_services(conn, expense_id, ids,
                            {i: (wheels or {}).get(str(i)) for i in ids if i in per_wheel})


def fill_visit_odometers(ctx, conn, car_id, visits):
    """A further visit with no odometer typed gets TeslaMate's reading for its time, when the car has one."""
    for v in visits:
        if v["odometer_km"] is None:
            found = sources.odometer_at(conn, ctx.teslamate(conn), car_id, v["service_at"], manual=False)
            v["odometer_km"] = None if found is None else found.km


def visit_rows_of(form):
    """The further service visits typed on a form."""
    return validation.visit_rows(form.get, form.getlist, form.get("visit_count", type=int) or 0)


def form_values(form):
    """Echo the raw submission back into the form after a validation error."""
    items = form.getlist("service_item")
    return {"service_item": items, "wheels": form.getlist("wheels"), "visits": visit_rows_of(form),
            "item_wheels": wheels_from(form.getlist, "service_item", items), **{k: form.get(k, "") for k in (
        "car_id", "category_id", "date", "time", "amount", "odometer_km",
        "vendor", "notes", "invoice_url", "invoice_path", "packaged", "service_date", "service_time", "period_start", "period_end", "gst_amount",
    "card_payment_ref", "bpay_biller_code", "bpay_ref", "litres", "unit_price", "partial", "missed", "location", "fuel_type")}}


def list_view(ctx):
    """How the list was being looked at: its category filter and sort order, read from the address or
    the form. Only what differs from the default is kept, so plain links stay plain. It rides along
    to the edit page and back, so saving or cancelling returns to the same view."""
    view = {}
    category = request.values.get("category", type=int)
    if category:
        view["category"] = category
    sort = request.values.get("sort")
    way = request.values.get("dir")
    sort = sort if sort in db.SORTS else "date"
    way = way if way in ("asc", "desc") else "desc"
    if (sort, way) != ("date", "desc"):
        view["sort"], view["dir"] = sort, way
    car = request.values.get("car", type=int)
    if car:
        view["car"] = car
    for key in ("from", "to"):
        with contextlib.suppress(ValueError):
            view[key] = date.fromisoformat(request.values.get(key, "")).isoformat()
    if request.values.get("source") == "tesla":
        view["source"] = "tesla"
    if ctx.connector is not None and request.values.get("state") in LIST_STATES:
        view["state"] = request.values["state"]
    return view


def tesla_charge_view(conn, ctx, rows):
    """For expenses that came from a Tesla charge or are matched to a TeslaMate one -> ({charge id: (start, end)} for
    the Grafana link, {expense id: what to say}): the invoice's figure beside TeslaMate's cost for the charge, and
    whether the sync's check corrected it."""
    facts = sources.charge_facts(conn, ctx.teslamate(conn), [e["teslamate_charge_id"] for e in rows])
    invoiced, checks = db.tesla_charges_by_expense(conn, [e["id"] for e in rows]), {}
    for e in rows:
        charge = invoiced.get(e["id"])
        if charge is None:
            continue
        cost = facts.get(e["teslamate_charge_id"], {}).get("cost")
        state = tesla.cost_state(charge["amount"], cost)
        checks[e["id"]] = {"state": state or "unknown",
                           "text": tesla.check_text(state, charge["amount"], cost, charge["currency"], charge["corrected_from"])}
    return {k: (v["start"], v["end"]) for k, v in facts.items()}, checks


def list_context(ctx, conn, view):
    """Everything the expense list needs, for the All page and the Claims page alike: the filtered, sorted
    expenses (with where each stands on claiming, when that is on), their total, the categories and cars."""
    category_id, car_id = view.get("category"), view.get("car")
    start = date.fromisoformat(view["from"]) if view.get("from") else None
    end = date.fromisoformat(view["to"]) if view.get("to") else None
    rows = db.list_expenses(conn, category_id, sort=view.get("sort", "date"), direction=view.get("dir", "desc"),
                            car_id=car_id, start=start, end=end, tz=ctx.tz)
    if view.get("source") == "tesla":     # only what the Tesla sync brought in (its charges and service visits)
        brought = {r["expense_id"] for r in conn.execute(
            "SELECT expense_id FROM garagebooks.tesla_charge UNION SELECT expense_id FROM garagebooks.tesla_service_visit")}
        rows = [e for e in rows if e["id"] in brought]
    claim_open = set()
    if ctx.connector is not None:
        spans, paid, direct = db.lease_spans(conn), db.reimbursements(conn), db.direct_payments(conn)
        per_km = db.per_km_spans(conn)
        annotated = []
        for e in rows:
            state, reason = claim_lib.expense_state(
                e["budget_pool"], e["amount"], claim_lib.covered(spans, e["car_id"], local_day(ctx, e)),
                e["claim_provider_id"] is not None, e["provider_matched"],
                claim_lib.covered(per_km, e["car_id"], local_day(ctx, e)))
            pay = None
            if e["id"] in paid:
                p = paid[e["id"]]
                pstate, gap = claim_lib.reimbursement(p["expected"], p["received"])
                pay = {"state": pstate, "gap": gap, "reference": p["reference"]}
            annotated.append({**e, "state": state, "pay": pay, "direct": direct.get(e["id"]), "reason": reason and reason[0].upper() + reason[1:]})
        wanted = view.get("state")
        rows = [e for e in annotated if wanted is None or e["state"] == wanted
                or (wanted == "unpaid" and e["state"] == "claimed" and (e["pay"] is None or e["pay"]["state"] != "paid")
                    # A renewal the provider has paid itself owes the owner nothing.
                    and not (e["claim_method"] == "renewal" and e["direct"]))]
        claim_open = {e["id"] for e in rows if e["state"] == "ready"}
    if view.get("state") or view.get("source"):
        totals = {"n": len(rows), "total": sum((e["amount"] for e in rows), Decimal(0))}
    else:
        totals = db.totals(conn, category_id, car_id, start, end, ctx.tz)
    after = after_tax_view(db.after_tax_facts(conn, ctx.tz, expense_ids=[e["id"] for e in rows]), db.any_tax_choice(conn))
    services = db.expense_services(conn, [e["id"] for e in rows])
    charge_times, charge_checks = tesla_charge_view(conn, ctx, rows)
    return {"view": view, "charge_times": charge_times, "charge_checks": charge_checks, "sort_link": functools.partial(sort_link, ctx), "expenses": rows, "after": after, "services": services,
            "history_synced": ctx.connector is not None and db.last_synced(conn) is not None, "totals": totals, "claim_open": claim_open,
            "sorts": {"date": "Date", "category": "Category", "vendor": "Vendor", "amount": "Amount",
                      "odometer": "Odometer"},
            "categories": db.categories(conn), "cars": db.cars(conn), "category_id": category_id}


def sort_link(ctx, column):
    """Address of the list ordered by this column: the other way round if it already is."""
    view = list_view(ctx)
    current = (view.get("sort", "date"), view.get("dir", "desc"))
    if current[0] == column:
        way = "asc" if current[1] == "desc" else "desc"
    else:
        way = "desc" if column in ("date", "amount", "odometer") else "asc"
    return url_for(request.endpoint if request.endpoint in ("index", "claims_page") else "index",
                   **{**view, "sort": column, "dir": way})


@routes.get("/")
def index(ctx):
    view = list_view(ctx)
    with ctx.connect() as conn:
        page = {**list_context(ctx, conn, view), "message": MESSAGES.get(request.args.get("msg", "")),
                "claim_offer": claim_offer(ctx, conn, request.args.get("offer", ""))}
    if request.args.get("msg") == "imported":
        page["message"] = import_message()
    if request.args.get("msg") == "claimed":
        page["message"] = ("Claim submitted. The provider's reference is "
                          f"{request.args.get('ref', '')[:100] or 'not known yet'}.")
    return render_template("index.html", **page)


def linkt_message(n):
    skipped = request.args.get("skipped", 0, type=int)
    text = (f"Created the car {request.args.get('new_car', '')[:100]}. " if request.args.get("new_car") else "") \
        + f"Imported {n} toll{'' if n == 1 else 's'} from Linkt."
    if skipped:
        text += f" Left {skipped} that {'was' if skipped == 1 else 'were'} already saved."
    if request.args.get("new_category"):
        text += f" Created the category {request.args['new_category'][:60]}."
    return text


def statement_message(n):
    skipped = request.args.get("skipped", 0, type=int)
    filled = request.args.get("filled", 0, type=int)
    text = f"Filled in the vendor or location of {filled} fill-up{'' if filled == 1 else 's'}. " if filled else ""
    located = request.args.get("located", 0, type=int)
    text += f"Added {n} fill-up{'' if n == 1 else 's'} from the bank statement." if n or not (filled or located) else ""
    if skipped:
        text += f" Left {skipped} that {'was' if skipped == 1 else 'were'} already saved."
    located = request.args.get("located", 0, type=int)
    if located:
        text += f" Set the map point of {located} fill-up{'' if located == 1 else 's'}."
    return text.strip()


def import_message():
    n, renamed, failed = (request.args.get(k, 0, type=int) for k in ("n", "renamed", "rename_failed"))
    if request.args.get("from") == "linkt":
        return linkt_message(n)
    if request.args.get("from") == "statement":
        return statement_message(n)
    if request.args.get("from") == "acar":
        merged, sale = request.args.get("merged", 0, type=int), request.args.get("sale", 0, type=int)
        text = (f"Created the car {request.args.get('new_car', '')[:100]}. " if request.args.get("new_car") else "") \
            + f"Imported {n} cost{'' if n == 1 else 's'} from aCar."
        if merged:
            text += f" Added what was missing to {merged} existing expense{'' if merged == 1 else 's'}."
        skipped = request.args.get("skipped", 0, type=int)
        if skipped:
            text += f" Left {skipped} that {'was' if skipped == 1 else 'were'} already saved."
        text += " Recorded the sale." if sale else ""
        if request.args.get("new_category"):
            text += f" Created the category {request.args['new_category'][:60]}."
        made = [name[:60] for name in request.args.getlist("new_item")]
        if made:
            text += f" Created {len(made)} new service item{'' if len(made) == 1 else 's'}: {', '.join(made)}."
        return text
    attached = request.args.get("attached", 0, type=int)
    text = f"Imported {n} invoice{'' if n == 1 else 's'}." if n else ("" if attached else MESSAGES["imported"])
    if attached:
        text = (text + " " if text else "") + f"Attached {attached} to expenses you already had."
    if renamed:
        text += f" Renamed {renamed}{'' if request.args.get('store') == 'local' else ' in OneDrive'}."
    if failed:
        text += f" Couldn't rename {failed} (a file with that name may already exist): imported with the old name."
    kept = request.args.get("leases", 0, type=int)
    if kept:
        text += f" Kept {kept} lease document{'' if kept == 1 else 's'} with {'its' if kept == 1 else 'their'} lease."
    made = request.args.get("leases_made", 0, type=int)
    if made:
        text += f" Made {made} lease{'' if made == 1 else 's'} from {'its' if made == 1 else 'their'} form{'' if made == 1 else 's'}."
    copied, not_copied = (request.args.get(k, 0, type=int) for k in ("copied", "copy_failed"))
    if copied:
        text += f" Saved {copied} attached PDF{'' if copied == 1 else 's'} in the car's invoice storage."
    if not_copied:
        text += (f" Couldn't save {not_copied} attached PDF{'' if not_copied == 1 else 's'} in the car's invoice "
                 "storage: those expenses link to the email instead.")
    return text


def locate(ctx, values, current=None):
    """Find the map point of the place typed as the Location (OpenStreetMap), unless the expense already has it for
    this very place. A place that isn't found is kept as typed, with no point. Typed coordinates have nothing to find."""
    place = values.get("place")
    if not place:
        return
    if current and current["place"] == place and current["latitude"] is not None:
        values["latitude"], values["longitude"] = current["latitude"], current["longitude"]
        return
    station = None
    if values.get("litres") is not None:
        with ctx.connect() as conn:
            station = vendors.station_names(values.get("vendor"), vendors.alias_map(conn))
    found = ctx.stations.find_place(place, station=station)
    values["latitude"], values["longitude"] = found if found else (None, None)


@routes.get("/new")
def new(ctx):
    now = datetime.now(ZoneInfo(ctx.tz))
    values = {"date": now.strftime("%Y-%m-%d"), "time": now.strftime("%H:%M")}
    page = form_context(ctx, values)
    if len(page["cars"]) == 1:
        values["car_id"] = str(page["cars"][0]["id"])
    return render_template("form.html", **page, claim_check=ctx.connector is not None)


@routes.post("/new")
def create(ctx):
    values, errors = parse(ctx, request.form, check_duplicates=True)
    if "_duplicates" in errors:
        upload = request.files.get("invoice_file")
        page = form_context(ctx, form_values(request.form), {})
        return render_template("form.html", **page, duplicates=errors["_duplicates"],
                               had_file=bool(upload and upload.filename)), 409
    if errors:
        return render_template("form.html", **form_context(ctx, form_values(request.form), errors)), 400
    locate(ctx, values)
    with ctx.connect() as conn:
        expense_id = db.insert_expense(conn, values)
        fill_visit_odometers(ctx, conn, values["car_id"], values["visits"])
        db.set_expense_visits(conn, expense_id, values["visits"])
        chargelink.link(ctx, conn, expense_id)
        save_services(conn, expense_id, values["category_id"], request.form.getlist("service_item"),
                      wheels_from(request.form.getlist, "service_item", request.form.getlist("service_item")))
    ctx.refresh_dashboard()
    ctx.log.info("expense %s saved (car %s, category %s)", expense_id, values["car_id"], values["category_id"])
    with ctx.connect() as conn:
        offer = bool(db.stored_open_reminders(conn, values["car_id"])) or any(
            s["expense_id"] == expense_id and s["service_item_id"] for s in reminders.suggestions(conn, today_here(ctx), car_id=values["car_id"],
                                                                         tz=ZoneInfo(ctx.tz)))
    if offer:       # the car has open reminders, or this serviced item merits one: offer to resolve and to set them (a bill's are on the Reminders page, never in the way of saving)
        return redirect(url_for("expense_reminders", expense_id=expense_id, msg=saved_msg("saved")), 303)
    return redirect(url_for("index", **list_view(ctx), msg=saved_msg("saved"), **offer_args(ctx, [expense_id])), 303)


def load_or_404(conn, expense_id):
    return or_404(db.get_expense(conn, expense_id))


def wheel_history(conn, row, expense_id):
    """[(what, {wheel: (when, km)})]: for the per-wheel category an expense is in, and each per-wheel service item it
    has, when each wheel of its car was last done."""
    out = []
    if next((c for c in db.categories(conn) if c["id"] == row["category_id"] and c["per_wheel"]), None):
        out.append((row["category"], db.wheel_last_done(conn, row["car_id"], category_id=row["category_id"])))
    ticked = set(db.expense_service_ids(conn, expense_id))
    out += [(item["name"], db.wheel_last_done(conn, row["car_id"], service_item_id=item["id"]))
            for item in db.service_items(conn) if item["per_wheel"] and item["id"] in ticked]
    return [(what, last) for what, last in out if last]


@routes.get("/<int:expense_id>")
def view_expense(ctx, expense_id):
    """One expense, read-only: what a click on the list's row or tile opens. Edit and Delete are on it."""
    view = list_view(ctx)
    with ctx.connect() as conn:
        row = load_or_404(conn, expense_id)
        after = after_tax_view(db.after_tax_facts(conn, ctx.tz, expense_ids=[expense_id]), db.any_tax_choice(conn))
        spans, _ = tesla_charge_view(conn, ctx, [row])
        page = {"e": row, "view": view, "after_cost": after["costs"].get(expense_id), "charge_times": spans,
                "services": db.expense_services(conn, [expense_id]).get(expense_id, []), "visits": db.expense_visits(conn, expense_id),
                "wheel_history": wheel_history(conn, row, expense_id),
                "documents": db.documents(conn, expense_id), "claim": claim_summary(ctx, conn, row)}
    return render_template("expense_view.html", **page)


def visit_rows_for_edit(conn, expense_id, zone):
    """A saved expense's further visits as the form's rows."""
    return [{"date": v["service_at"].astimezone(zone).strftime("%Y-%m-%d"), "time": v["service_at"].astimezone(zone).strftime("%H:%M"),
             "wheels": v["wheels"] or [], "odometer_km": "" if v["odometer_km"] is None else f"{v['odometer_km']:.1f}"}
            for v in db.expense_visits(conn, expense_id)]


@routes.get("/<int:expense_id>/edit")
def edit(ctx, expense_id):
    with ctx.connect() as conn:
        row = load_or_404(conn, expense_id)
    local = row["occurred_at"].astimezone(ZoneInfo(ctx.tz))
    service_local = row["service_at"] and row["service_at"].astimezone(ZoneInfo(ctx.tz))
    values = {
        "car_id": str(row["car_id"]), "category_id": str(row["category_id"]),
        "date": local.strftime("%Y-%m-%d"), "time": local.strftime("%H:%M"),
        "amount": f"{row['amount']:.2f}",
        "odometer_km": "" if row["odometer_km"] is None else f"{row['odometer_km']:.1f}",
        "vendor": row["vendor"] or "", "notes": row["notes"] or "",
        "invoice_url": row["invoice_url"] or "", "invoice_path": row["invoice_path"] or "",
        "packaged": {None: "auto", True: "package", False: "personal"}[row["packaged"]],
        "service_date": service_local.strftime("%Y-%m-%d") if service_local else "",
        "service_time": service_local.strftime("%H:%M") if service_local else "",
        "period_start": row["period_start"].isoformat() if row["period_start"] else "",
        "period_end": row["period_end"].isoformat() if row["period_end"] else "",
        "gst_amount": "" if row["gst_amount"] is None else f"{row['gst_amount']:.2f}",
        "card_payment_ref": row["card_payment_ref"] or "", "bpay_biller_code": row["bpay_biller_code"] or "",
        "bpay_ref": row["bpay_ref"] or "",
        "litres": "" if row["litres"] is None else f"{row['litres']:.2f}",
        "unit_price": "" if row["unit_price"] is None else f"{row['unit_price']:.3f}",
        "location": row["place"] or ("" if row["latitude"] is None else f"{row['latitude']:.6f}, {row['longitude']:.6f}"),
        "partial": "" if row["full_tank"] else "1", "missed": "1" if row["missed_fill"] else "",
        "fuel_type": "" if row["fuel_type_id"] is None else str(row["fuel_type_id"]),
    }
    with ctx.connect() as conn:
        spans, checks = tesla_charge_view(conn, ctx, [row])
        span = spans.get(row["teslamate_charge_id"])
        offer = bool(db.stored_open_reminders(conn, row["car_id"]))
        claim = claim_summary(ctx, conn, row)
        values["service_item"] = [str(i) for i in db.expense_service_ids(conn, expense_id)]
        values["item_wheels"] = {str(i): w for i, w in db.expense_service_wheels(conn, expense_id).items()}
        values["wheels"] = row["wheels"] or []
        values["visits"] = visit_rows_for_edit(conn, expense_id, ZoneInfo(ctx.tz))
    return render_template("form.html", **form_context(ctx, values, expense_id=expense_id), reminder_offer=offer,
                           claim=claim, charge_id=row["teslamate_charge_id"], charge_car=row["teslamate_car_id"],
                           charge_when=span[0] if span else row["occurred_at"], charge_end=span and span[1],
                           charge_check=checks.get(expense_id))


@routes.post("/<int:expense_id>/edit")
def update(ctx, expense_id):
    with ctx.connect() as conn:
        current = db.get_expense(conn, expense_id)
        stored = current and (current["car_id"], current["category_id"], db.expense_service_ids(conn, expense_id))
    values, errors = parse(ctx, request.form, stored=stored)
    if errors:
        page = form_context(ctx, form_values(request.form), errors, expense_id)
        return render_template("form.html", **page), 400
    locate(ctx, values, current)
    with ctx.connect() as conn:
        or_404(db.update_expense(conn, expense_id, values))
        fill_visit_odometers(ctx, conn, values["car_id"], values["visits"])
        db.set_expense_visits(conn, expense_id, values["visits"])
        save_services(conn, expense_id, values["category_id"], request.form.getlist("service_item"),
                      wheels_from(request.form.getlist, "service_item", request.form.getlist("service_item")))
    ctx.refresh_dashboard()
    ctx.log.info("expense %s updated", expense_id)
    return redirect(url_for("index", **list_view(ctx), msg=saved_msg("updated")), 303)


@routes.post("/<int:expense_id>/delete")
def delete(ctx, expense_id):
    try:
        with ctx.connect() as conn:
            or_404(db.delete_expense(conn, expense_id))
    except (pg_errors.RestrictViolation, pg_errors.ForeignKeyViolation):
        # A claim points at it (expense_claim.expense_id is ON DELETE RESTRICT): say so, don't fail.
        return render_template("error.html", title="This expense has been claimed",
                               text="This expense has been claimed from the provider, so it can't be deleted "
                                    "while the claim is recorded. Open it with Edit and use Remove claim "
                                    "record first, then delete it."), 409
    ctx.refresh_dashboard()
    ctx.log.info("expense %s deleted", expense_id)
    return redirect(url_for("index", **list_view(ctx), msg="deleted"), 303)
