"""A car's leases: the lease page, the form (with the provider's statement read into it), documents and kilometre pace."""

import functools
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from flask import (abort, g, jsonify, redirect, render_template, request,
                   url_for)

from .. import db, docinfo, invoices, lease, leaseform, sources, storage, tax, validation
from ..constants import LEASE_FOLDER, MESSAGES, STORES
from .registry import Routes
from .common import car_or_404, or_404, today_here
from .stores import connected, store_for, upload_ready

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def lease_context(ctx, car, **extra):
    with ctx.connect() as conn:
        budgets_on = db.lease_budgets_on(conn)
        any_associate = db.any_associate_lease(conn)
        folder = db.car_folders(conn).get(car["id"])
        kind = folder["backend"] if folder and store_for(ctx, folder["backend"]) and connected(conn, folder["backend"]) else None
    return dict(car=car, pools=lease.POOLS, frequencies={k: v[0] for k, v in lease.FREQUENCIES.items()},
                fbt_methods=lease.FBT_METHODS, tax_treatments=lease.TAX_TREATMENTS, budgets_on=budgets_on,
                documents=validation.LEASE_DOCUMENTS, any_associate=any_associate, storage_kind=kind, doc_link=functools.partial(lease_doc_link, ctx),
                message=MESSAGES.get(request.args.get("msg", "")), **extra)


def lease_doc_link(ctx, row, doc):
    """Where a lease's kept document opens: its link, or the app's own address for a file in the folder."""
    if row.get(f"{doc}_url"):
        return row[f"{doc}_url"]
    if row.get(f"{doc}_path") and ctx.local is not None:
        return url_for("local_file", path=row[f"{doc}_path"])
    return None


def lease_view(conn, row, today):
    """A lease with its budgets and the read-only figures worked out from them."""
    budgets = db.lease_budgets(conn, row["id"])
    changes = [b["effective_from"] for b in budgets if row["start_date"] < b["effective_from"] <= today]
    return {**row, "budgets": lease.budgets_in_force(row, budgets, today), "budgets_changed": max(changes, default=None),
            "figures": lease.derived(row, budgets, today)}


def km_pace_for(ctx, conn, car, row, year, today):
    """The kilometre pace of one lease in one FBT year (lease.km_pace) with the odometers it needs, read
    through sources.odometer_at: at the start of the days held, and now, or at their end once that is
    past. Moments are in APP_TZ. `reasons` says why an odometer isn't known; the readings say where
    each came from."""
    zone = ZoneInfo(ctx.tz)
    found = lease.km_pace(row, year, today, None, None)
    found.update(start_reading=None, current_reading=None, reasons=[])
    if found["state"] not in ("current", "past") or found["estimate"] is None:
        return found
    state = ctx.teslamate(conn)
    first, last = found["first"], found["last"]
    start = sources.odometer_at(conn, state, car["id"], datetime.combine(first, dtime.min, zone))
    end = min(datetime.now(zone), datetime.combine(last + timedelta(days=1), dtime.min, zone))
    now = sources.odometer_at(conn, state, car["id"], end)
    found = lease.km_pace(row, year, today, start and start.km, now and now.km)
    held_back = car["teslamate_car_id"] is not None and state.state in (sources.UNAVAILABLE, sources.UNTESTED)
    reasons = []
    for reading, day in ((start, first), (now, min(today, last))):
        if reading is None:
            reasons.append(f"TeslaMate's figures are held back ({state.reason}), so only readings entered by hand count, "
                           f"and none is on or before {day.day} {day:%b %Y}." if held_back else
                           f"No odometer reading is on or before {day.day} {day:%b %Y}.")
    found.update(start_reading=start, current_reading=now, reasons=list(dict.fromkeys(reasons)))
    return found


def km_pace_year(paces, rows, year, today):
    """The FBT year's kilometre pace across its leases (lease.km_pace_year), from each lease's km_pace_for: None
    unless two or more leases with an estimate are held in the year (one lease's own figures are the year's)."""
    parts = [(row, p["start_reading"] and p["start_reading"].km, p["current_reading"] and p["current_reading"].km)
             for row, p in zip(rows, paces, strict=True)]
    found = lease.km_pace_year(parts, year, today)
    if found is None or found["leases"] < 2:
        return None
    found["reasons"] = list(dict.fromkeys(r for p in paces for r in p["reasons"]))
    return found


def render_lease(ctx, car, status=200):
    today = today_here(ctx)
    with ctx.connect() as conn:
        current = db.current_lease(conn, car["id"], today)
        views = [lease_view(conn, row, today) for row in db.car_leases(conn, car["id"])]
        shown = next((v for v in views if current and v["id"] == current["id"]), None)
        if shown and shown["figures"]["status"] == "current":
            year = lease.fbt_year(today)
            shown["pace"] = km_pace_for(ctx, conn, car, shown, year, today)
            # The FBT year can hold an earlier (or a later) lease too: the short version then counts the whole year.
            held = [v for v in views if lease.days_held(v, year)]
            if len(held) > 1:
                paces = [shown["pace"] if v is shown else km_pace_for(ctx, conn, car, v, year, today) for v in held]
                shown["pace_year"] = km_pace_year(paces, held, year, today)
    others = [v for v in views if v is not shown]
    return render_template("lease.html", **lease_context(ctx, car, shown=shown, others=others, today=today, fbt_label=lease.fbt_label,
                                                        fbt_start=lease.fbt_start)), status


def render_lease_form(ctx, car, lease_id, values, errors, status=200):
    return render_template("lease_form.html", **lease_context(ctx, car, lease_id=lease_id, values=values, errors=errors)), status


def lease_form_values(row, budgets):
    """A saved lease as the form's text fields."""
    values = {k: ("" if v is None else v) for k, v in row.items()}
    values["associate_lease"] = "on" if row["associate_lease"] else ""
    values["charging_reimbursed"] = "on" if row["charging_reimbursed"] else ""
    values["first_lease"] = "on" if row["first_lease"] else ""
    for pool, amount in budgets.items():
        values[f"budget_{pool}"] = amount
    return values


def parse_lease(ctx, car, lease_id=None):
    """-> (values, errors). A PDF chosen for the lease form or the agreement is saved to the car's folder
    once everything else is right; with no folder to save to, the lease is still saved (g.lease_note)."""
    car_id = car["id"]
    with ctx.connect() as conn:
        budgets_on = db.lease_budgets_on(conn)
    values, errors = validation.parse_lease_form(request.form, lease.POOLS, lease.FREQUENCIES,
                                                 lease.FBT_METHODS, lease.TAX_TREATMENTS, budgets_on,
                                                 electric=car["kind"] == "BEV")
    if not errors:
        with ctx.connect() as conn:
            clash = db.overlapping_lease(conn, car_id, values["start_date"], values["end_date"], lease_id)
        if clash:
            errors["start_date"] = (f"These dates overlap the lease from {clash['start_date']:%d %b %Y} "
                                    f"to {clash['end_date']:%d %b %Y}. A car has one current lease: "
                                    "end that one first, or change these dates.")
    chosen = {}
    for doc in validation.LEASE_DOCUMENTS:
        upload = request.files.get(f"{doc}_file")
        try:
            pdf = validation.parse_invoice_pdf(upload and upload.filename, upload.read() if upload else b"")
        except ValueError as exc:
            errors[f"{doc}_file"] = str(exc)
            continue
        if pdf is not None:
            chosen[doc] = pdf
    if errors:
        for doc in chosen:
            errors.setdefault(f"{doc}_file", "Fix the details below, then choose the PDF again.")
        return values, errors
    if chosen and not upload_ready(ctx, car_id):
        ctx.log.info("lease documents not saved: no invoice storage is set up for car %s", car_id)
        g.lease_note = "not_uploaded"
        return values, errors
    for doc, pdf in chosen.items():
        try:
            store, ref = upload_lease_document(ctx, car, values, doc, pdf)
        except storage.StorageError as exc:
            ctx.log.warning("lease document upload failed: %s", exc)
            errors[f"{doc}_file"] = exc.user_message
            return values, errors
        values[f"{doc}_url"] = values[f"{doc}_path"] = None
        values[f"{doc}_{'path' if store.ref_field == 'invoice_path' else 'url'}"] = ref
        ctx.log.info("lease document (%s) saved to %s (%d bytes)", doc, store.name, len(pdf))
    return values, errors


def lease_from_form_fields(ctx, car, found, ref_field=None, ref=None):
    """A lease made from what `leaseform.read` found in a provider's lease form, checked as the Add a lease page checks it
    (an overlap with the car's other leases included). `ref` is the form's own link or path (`ref_field` says which),
    kept with the lease. -> (values, errors); `errors` says what the form lacked (the payment, say), and then no lease can be made."""
    form = {"fbt_method": "statutory", "statutory_percent": "20", "tax_treatment": "employee_contribution",
            **{k: ("on" if v is True else v) for k, v in found.items()}}
    form.setdefault("financier", found.get("package_name", ""))         # the package's provider names the lease
    if ref:
        form["form_url" if ref_field == "invoice_url" else "form_path"] = ref
    with ctx.connect() as conn:
        budgets_on = db.lease_budgets_on(conn)
    values, errors = validation.parse_lease_form(form, lease.POOLS, lease.FREQUENCIES, lease.FBT_METHODS,
                                                 lease.TAX_TREATMENTS, budgets_on, electric=car["kind"] == "BEV")
    if not errors:
        with ctx.connect() as conn:
            clash = db.overlapping_lease(conn, car["id"], values["start_date"], values["end_date"])
        if clash:
            errors["start_date"] = (f"These dates overlap the lease from {clash['start_date']:%d %b %Y} "
                                    f"to {clash['end_date']:%d %b %Y}.")
    return values, errors


def upload_lease_document(ctx, car, values, doc, pdf):
    """Save a lease document in the "Lease" subfolder of the car's folder. -> (the storage, the file's reference)."""
    return upload_lease_file(ctx, car, values["start_date"], validation.LEASE_DOCUMENTS[doc],
                             values.get("package_name") or values.get("financier"), pdf)


def upload_lease_file(ctx, car, day, label, supplier, pdf):
    """Save a PDF named for `day`, `label` and `supplier` in the "Lease" subfolder of the car's folder.
    -> (the storage, the file's reference). Raises storage.StorageError."""
    with ctx.connect() as conn:
        folder = db.car_folders(conn).get(car["id"])
        store = store_for(ctx, folder["backend"]) if folder else None
        settings_row = db.get_settings(conn)
    if store is None:
        raise storage.StorageError("Choose a folder for this car on the Invoice storage page first.")
    name = validation.invoice_filename(
        datetime(day.year, day.month, day.day), label, supplier, settings_row["invoice_date_format"],
        settings_row["invoice_name_format"], car=car["name"])
    return store, store.upload(store.ensure_subfolder(folder["folder_id"], LEASE_FOLDER), name, pdf)


def lease_msg(base):
    return base + "_not_uploaded" if getattr(g, "lease_note", None) else base


@routes.get("/cars/<int:car_id>/lease")
def car_lease(ctx, car_id):
    return render_lease(ctx, car_or_404(ctx, car_id))


@routes.get("/cars/<int:car_id>/lease/new")
def car_lease_new(ctx, car_id):
    car = car_or_404(ctx, car_id)
    return render_lease_form(ctx, car, None, {"fbt_method": "statutory", "statutory_percent": "20",
                                         "tax_treatment": "employee_contribution"}, {})


@routes.post("/cars/<int:car_id>/lease/new")
def car_lease_create(ctx, car_id):
    car = car_or_404(ctx, car_id)
    values, errors = parse_lease(ctx, car)
    if errors:
        return render_lease_form(ctx, car, None, request.form, errors, 400)
    with ctx.connect() as conn:
        lease_id = db.add_lease(conn, car_id, values)
    if lease_id is None:      # another lease was added between the check and the save
        return render_lease_form(ctx, car, None, request.form, {"start_date": "These dates overlap another lease of this car."}, 400)
    ctx.log.info("lease %s added to car %s", lease_id, car_id)
    ctx.refresh_dashboard()
    return redirect(url_for("car_lease", car_id=car_id, msg=lease_msg("lease_added")), 303)


def lease_or_404(ctx, car_id, lease_id):
    with ctx.connect() as conn:
        row = db.get_lease(conn, lease_id, car_id)
        budgets = db.lease_budgets(conn, lease_id) if row else []
    return or_404(row), lease.initial_budgets(row, budgets)


@routes.get("/cars/<int:car_id>/lease/<int:lease_id>/edit")
def car_lease_edit(ctx, car_id, lease_id):
    car = car_or_404(ctx, car_id)
    row, first = lease_or_404(ctx, car_id, lease_id)
    values = lease_form_values(row, {b["pool"]: b["yearly_amount"] for b in first})
    return render_lease_form(ctx, car, lease_id, values, {})


@routes.post("/cars/<int:car_id>/lease/<int:lease_id>/edit")
def car_lease_update(ctx, car_id, lease_id):
    car = car_or_404(ctx, car_id)
    lease_or_404(ctx, car_id, lease_id)
    values, errors = parse_lease(ctx, car, lease_id)
    if errors:
        return render_lease_form(ctx, car, lease_id, request.form, errors, 400)
    with ctx.connect() as conn:
        outcome = db.update_lease(conn, car_id, lease_id, values)
    if outcome == "missing":
        abort(404)
    if outcome == "overlap":
        return render_lease_form(ctx, car, lease_id, request.form, {"start_date": "These dates overlap another lease of this car."}, 400)
    ctx.log.info("lease %s of car %s updated", lease_id, car_id)
    ctx.refresh_dashboard()
    return redirect(url_for("car_lease", car_id=car_id, msg=lease_msg("lease_saved")), 303)


@routes.post("/cars/<int:car_id>/lease/<int:lease_id>/delete")
def car_lease_delete(ctx, car_id, lease_id):
    car_or_404(ctx, car_id)
    with ctx.connect() as conn:
        or_404(db.delete_lease(conn, car_id, lease_id))
    ctx.log.info("lease %s of car %s deleted", lease_id, car_id)
    ctx.refresh_dashboard()
    return redirect(url_for("car_lease", car_id=car_id, msg="lease_deleted"), 303)


@routes.post("/cars/<int:car_id>/lease/<int:lease_id>/depreciation")
def car_lease_depreciation(ctx, car_id, lease_id):
    """An associate lease's depreciation for an income year as the tax return shows it (blank: back to the calculation)."""
    car_or_404(ctx, car_id)
    row, _budgets = lease_or_404(ctx, car_id, lease_id)
    if not row["associate_lease"]:
        abort(404)
    try:
        income_year = int(request.form.get("income_year", ""))
        amount = validation.depreciation_amount(request.form.get("amount"))
    except ValueError:
        abort(400)
    if not tax.income_year(row["start_date"]) <= income_year <= tax.income_year(row["end_date"]):
        abort(400)
    note = " ".join((request.form.get("note") or "").split())[:200] or None
    with ctx.connect() as conn:
        db.set_lease_depreciation(conn, lease_id, income_year, amount, note)
    ctx.log.info("lease %s: tax return depreciation for %s set", lease_id, income_year)
    ctx.refresh_dashboard()
    fbt_year = request.form.get("fbt_year", "")
    return redirect(url_for("car_fbt", car_id=car_id, msg="depreciation_saved",
                            **({"year": int(fbt_year)} if fbt_year.isdigit() else {})), 303)


@routes.post("/api/lease-prefill")
def api_lease_prefill(ctx):
    """Read a provider's lease form and propose the Add a lease page's fields: the PDF just chosen on the
    computer, or one already in a storage (onedrive_id or local_id). Only the lease's own figures are
    read (leaseform.py); nothing is saved here."""
    upload = request.files.get("form_file")
    filename = upload and upload.filename
    data = upload.read() if upload else b""
    kind = next((k for k in STORES if request.form.get(f"{k}_id") and store_for(ctx, k)), None)
    if not upload and kind:
        filename = request.form.get("name", "")
        try:
            data = store_for(ctx, kind).download(request.form[f"{kind}_id"])
        except storage.StorageError as exc:
            ctx.log.warning("lease prefill from %s failed: %s", STORES[kind]["label"], exc)
            return jsonify(error=exc.user_message), 502
    try:
        pdf = validation.parse_invoice_pdf(filename, data)
    except validation.Invalid as exc:
        return jsonify(error=exc.user_message), 400
    if pdf is None:
        return jsonify(error="Choose a PDF first."), 400
    found = leaseform.read(invoices.extract_text(pdf))
    with ctx.connect() as conn:
        if not db.lease_budgets_on(conn):
            found = {k: v for k, v in found.items() if not k.startswith("budget_")}
    ctx.log.debug("lease prefill file=%s bytes=%d found=%s", docinfo.quote(filename), len(pdf), sorted(found))
    return jsonify(fields=found)
