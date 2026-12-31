"""Confirming an import from a folder or mailbox: the form's rows are read, checked, and only then saved.
Nothing is saved when any ticked row is wrong, so the page comes back with every row as it was and the mistakes shown."""

import functools
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import redirect, request, url_for
from werkzeug.datastructures import MultiDict

from .. import chargelink, db, docinfo, storage, validation, workrules
from ..constants import LEARN_FIELDS
from .common import offer_args
from .leases import lease_from_form_fields
from .expenses import category_wheels, powertrain_errors, ref_category_ids, save_services, wheels_from
from .importing import CAR_KEYS, attach_rows, ctx_folder, import_row, keep_attachment, learn_from, new_car_spec, render_import

MAX_ROWS = 200


# ---- reading the form --------------------------------------------------------------------------------------------

def lookups(ctx, car_id):
    """What the rows are checked against: the cars and categories there are, the settings, the service items, and
    the expenses the car already has (a file can be attached to one of those)."""
    with ctx.connect() as conn:
        car_ids = {c["id"] for c in db.cars(conn)} | ({0} if car_id == 0 else set())
        cat_rows = db.categories(conn)
        settings = db.get_settings(conn)
        items = db.service_items(conn)
        own = {r["id"] for r in conn.execute("SELECT id FROM garagebooks.expense WHERE car_id = %s", (car_id,))}
    return SimpleNamespace(car_ids=car_ids, cat_rows=cat_rows, cat_ids={c["id"] for c in cat_rows}, settings=settings,
                           db_items=items, own=own, cat_names={c["id"]: c["name"] for c in cat_rows},
                           cat_kinds={c["id"]: c["kind"] for c in cat_rows}, cats_by_id={c["id"]: c for c in cat_rows})


def _field(n, key):
    return request.form.get(f"{key}_{n}", "")


def _form_row(n):
    """Row `n` of the form, as the rows of the import page are."""
    f = functools.partial(_field, n)
    services = request.form.getlist(f"service_item_{n}")
    return import_row(n, include=bool(f("include")), skip=bool(f("skip")), rename=bool(f("rename")),
                      date=f("date"), category_id=f("category_id"),
                      vendor=f("vendor"), location=f("location"), amount=f("amount"), odometer_km=f("odometer_km"),
                      notes=f("notes"), service_date=f("service_date"), service_time=f("service_time"), odo_auto=f("odo_auto"), period_start=f("period_start"), period_end=f("period_end"),
                      services=services, gst_amount=f("gst_amount"),
                      wheels=request.form.getlist(f"wheels_{n}"),
                      item_wheels=wheels_from(request.form.getlist, f"service_item_{n}", services),
                      card_payment_ref=f("card_payment_ref"), bpay_biller_code=f("bpay_biller_code"),
                      bpay_ref=f("bpay_ref"), car_fill=bool(f("car_fill")), attach=f("attach"),
                      car_fields=[k for k in CAR_KEYS if f"car_{k}_{n}" in request.form],
                      **{f"car_{k}": f(f"car_{k}") for k in CAR_KEYS},
                      url=f("url"), name=f("name"), folder=f("folder"), id=f("id"),
                      guess={k: f(f"guess_{k}") for k in LEARN_FIELDS})


def _attachment(row, look):
    """-> (row, expense id, odometer) for a file that goes on an expense already saved; ValueError says why not."""
    wanted = row["attach"][1:]
    target = int(wanted) if wanted.isdigit() else None
    if target not in look.own:
        raise ValueError("Choose which expense to attach the invoice to.")
    if not row["url"]:
        raise ValueError("Missing link to the PDF.")
    return row, target, validation.parse_odometer(row["odometer_km"])


def new_expense(ctx, row, n, car, car_id, ref_field, look):
    """-> (values, None) for a row that makes a new expense, or (None, the sentence for what is wrong with it)."""
    # A hidden period (the category has none) isn't saved, or checked.
    dated = any(str(c["id"]) == row["category_id"] and c["has_period"] for c in look.cat_rows)
    work = any(str(c["id"]) == row["category_id"] and db.takes_work_date(c) for c in look.cat_rows)
    values, row_errors = validation.parse_expense_form({
        "car_id": car_id, "category_id": row["category_id"], "date": row["date"], "time": "12:00",
        "amount": row["amount"], "odometer_km": row["odometer_km"], "vendor": row["vendor"],
        "location": row["location"], "notes": row["notes"], "service_date": row["service_date"] if work else "",
        "service_time": row["service_time"] if work and row["service_date"] else "", "period_start": row["period_start"] if dated else "",
        "period_end": row["period_end"] if dated else "",
        "gst_amount": row["gst_amount"], "card_payment_ref": row["card_payment_ref"],
        "bpay_biller_code": row["bpay_biller_code"], "bpay_ref": row["bpay_ref"],
        ref_field: row["url"]}, ctx.tz, look.car_ids, look.cat_ids, ref_category_ids(look.cat_rows))
    values["wheels"] = category_wheels(look.cats_by_id, values.get("category_id"), row["wheels"])
    ticked = [i for i in look.db_items if str(i["id"]) in row["services"]]
    values["visits"] = []
    workrules.apply(look.cats_by_id.get(values.get("category_id")), ticked, row["item_wheels"], values, row_errors, ctx.tz)
    if not row["url"]:
        row_errors[ref_field] = "Missing link to the PDF."
    if not row_errors:
        row_errors.update(powertrain_errors(car.get("kind") if car_id else None, values["category_id"],
                                            row["services"], look.cats_by_id, look.db_items))
    if row["car_fill"]:             # the car's details, as confirmed on the row (checked with the row)
        details, detail_errors = validation.parse_car_extras(lambda k, row=row: row[f"car_{k}"])
        row["car_details"] = {k: v for k, v in details.items() if v is not None and f"car_{k}_{n}" in request.form}
        row_errors.update(detail_errors)
    return (None, " ".join(row_errors.values())) if row_errors else (values, None)


def _sort_row(ctx, sub, row, car, car_id, look):
    """Put one row of the form where it belongs in `sub`: skipped, a lease document, to attach, to import (or nowhere,
    when it isn't ticked)."""
    n = row["n"]
    saved = row["attach"].startswith("e")
    if row["attach"] != "" and not saved:          # merged into another row's expense: sorted out below
        return
    if row["skip"] and row["url"]:
        sub.skip_urls.append(row["url"])
    elif _field(n, "lease"):          # a lease form or agreement, kept with its lease: no expense, no rename
        sub.lease_picks.append((_field(n, "lease_id"), _field(n, "lease_doc"), row))
    elif _field(n, "lease_new"):      # a lease form with no lease yet: the lease is made from it
        _lease_from_row(ctx, sub, row, car)
    elif _field(n, "setup_fee"):      # an invoice for a lease's setup fee, kept as that: no expense, no rename
        _setup_fee_from_row(ctx, sub, row)
    elif row["include"] and saved:      # this file goes on an expense that is already saved
        try:
            sub.attaches.append(_attachment(row, look))
        except ValueError as exc:
            sub.errors[n] = str(exc)
    elif row["include"]:
        values, problem = new_expense(ctx, row, n, car, car_id, sub.ref_field, look)
        if problem:
            sub.errors[n] = problem
        else:
            sub.chosen.append((row, values))


def _setup_fee_from_row(ctx, sub, row):
    """A setup fee's invoice ticked to keep: its date, amount and leases (as edited on the row) are checked as the Setup fees
    page checks them, and kept in `sub.fee_makes` when right, else the row says what is wrong."""
    n = row["n"]
    with ctx.connect() as conn:
        leases = {r["id"]: r for r in db.associate_leases(conn)}
    form = MultiDict([("fee_date", _field(n, "fee_date")), ("amount", _field(n, "fee_amount")),
                      *(("lease_id", i) for i in request.form.getlist(f"fee_lease_{n}"))])
    values, errors = validation.parse_setup_fee(form, leases)
    if errors:
        sub.errors[n] = "Couldn't keep this as a setup fee: " + " ".join(errors.values())
        return
    try:
        values["ref"] = (validation.parse_invoice_path if sub.ref_field == "invoice_path" else validation.parse_invoice_url)(row["url"])
    except ValueError:
        sub.errors[n] = "Missing link to the invoice."
        return
    sub.fee_makes.append(values)


def _lease_from_row(ctx, sub, row, car):
    """A lease form ticked to make its lease: what the form stated (sent back by the page) is checked as the Add a lease
    page checks it, and kept in `sub.lease_makes` when right, else the row says what is wrong."""
    try:
        found = json.loads(_field(row["n"], "lease_fields"))
        ref = (validation.parse_invoice_path if sub.ref_field == "invoice_path" else validation.parse_invoice_url)(row["url"])
    except ValueError:
        sub.errors[row["n"]] = "Couldn't read the lease form's figures again: untick it and add the lease by hand."
        return
    if not isinstance(found, dict) or not all(isinstance(k, str) and isinstance(v, (str, bool)) for k, v in found.items()):
        sub.errors[row["n"]] = "Couldn't read the lease form's figures again: untick it and add the lease by hand."
        return
    values, errors = lease_from_form_fields(ctx, car, found, sub.ref_field, ref)
    if errors:
        sub.errors[row["n"]] = "Couldn't make a lease from this form: " + " ".join(errors.values())
    elif any(v["start_date"] == values["start_date"] for v in sub.lease_makes):
        pass       # a second copy of a form already ticked: the lease is made once, from the first
    elif any(v["start_date"] <= values["end_date"] and values["start_date"] <= v["end_date"] for v in sub.lease_makes):
        sub.errors[row["n"]] = "Another lease form ticked here overlaps these dates: tick only one."
    else:
        sub.lease_makes.append(values)


def read_form(ctx, car, car_id, ref_field, look):
    """The rows of the import form, sorted: -> a namespace of `rows`, the `chosen` (row, expense values) to import,
    the `attaches` to saved expenses, the `skip_urls`, the `lease_picks`, and the `errors` by row number."""
    count = min(request.form.get("count", type=int) or 0, MAX_ROWS)
    sub = SimpleNamespace(ref_field=ref_field, count=count, rows=[], chosen=[], attaches=[], errors={}, skip_urls=[],
                          lease_picks=[], lease_makes=[], fee_makes=[])
    for n in range(count):
        row = _form_row(n)
        row["hidden"] = not (row["name"] or row["url"])       # a copy of the declaration form: no row was shown
        sub.rows.append(row)
        _sort_row(ctx, sub, row, car, car_id, look)
    sub.attachments = attach_rows(sub.rows, count, {r["n"] for r, _ in sub.chosen} | {r["n"] for r, _, _ in sub.attaches},
                                  ref_field, sub.errors)
    return sub


# ---- a car the import makes --------------------------------------------------------------------------------------

def make_car(ctx, kind, car, sub, look, fresh):
    """The new car an import of car 0 builds. -> (car_id, car) or (None, the page to send back instead)."""
    spec, car_errors = new_car_spec(fresh, look.cat_kinds, ctx_folder(ctx, kind))
    if car_errors is not None:
        return None, car_errors
    with ctx.connect() as conn:
        car_id = db.add_car(conn, spec)
        where = ctx_folder(ctx, kind)
        if kind == "mail":
            db.set_car_mail_folder(conn, car_id, where["folder_id"], where["folder_path"])
        else:
            db.set_car_folder(conn, car_id, where["folder_id"], where["folder_path"], kind)
    for _, values in sub.chosen:
        values["car_id"] = car_id
    ctx.log.info("car %s made from an import", car_id)
    return car_id, {**car, "id": car_id, "name": spec["name"]}


def make_leases(ctx, car_id, sub):
    """Add the leases ticked from their forms. -> how many were made."""
    made = 0
    for values in sub.lease_makes:
        with ctx.connect() as conn:
            made += db.add_lease(conn, car_id, values) is not None      # None: another lease took those dates meanwhile
    if made:
        ctx.log.info("import made %d lease(s) for car %s from their forms", made, car_id)
        ctx.refresh_dashboard()
    return made


def make_setup_fees(ctx, sub):
    """Save the invoices ticked as setup fees, with the leases they cover. -> how many were."""
    for values in sub.fee_makes:
        with ctx.connect() as conn:
            fee_id = db.save_setup_fee(conn, None, values)
            db.set_setup_fee_invoice(conn, fee_id, sub.ref_field, values["ref"])
    if sub.fee_makes:
        ctx.log.info("import kept %d invoice(s) as setup fees", len(sub.fee_makes))
        ctx.refresh_dashboard()
    return len(sub.fee_makes)


def keep_lease_documents(ctx, car_id, sub):
    """Save the files ticked as a lease's documents against that lease. -> how many were."""
    kept = 0
    for lease_id, doc, row in sub.lease_picks:
        try:
            ref = (validation.parse_invoice_path if sub.ref_field == "invoice_path" else validation.parse_invoice_url)(row["url"])
        except ValueError:
            continue
        if car_id and ref and lease_id.isdigit() and doc in validation.LEASE_DOCUMENTS:
            with ctx.connect() as conn:
                kept += db.set_lease_document(conn, car_id, int(lease_id), doc, sub.ref_field, ref)
    if kept:
        ctx.log.info("import kept %d file(s) as lease documents of car %s", kept, car_id)
    return kept


# ---- saving ------------------------------------------------------------------------------------------------------

class Saver:
    """Saves what an import confirmed, and counts what happened for the message that follows."""

    def __init__(self, ctx, kind, store, car, sub, look):
        self.ctx, self.kind, self.store, self.car, self.sub, self.look = ctx, kind, store, car, sub, look
        self.ref_field = sub.ref_field
        self.counts = SimpleNamespace(renamed=0, rename_failed=0, attached=0, copied=0, copy_failed=0)
        self.imported, self.expense_ids = [], []

    def _target_name(self, when, category, vendor, amount):
        settings = self.look.settings
        return validation.invoice_filename(
            when.astimezone(ZoneInfo(self.ctx.tz)), category, vendor, settings["invoice_date_format"],
            settings["invoice_name_format"], car=self.car["name"], amount=amount)

    def _rename(self, row, target):
        """Rename the file in the storage. -> the new reference, or None when it couldn't be."""
        try:
            new_ref = self.store.rename(row["id"], target)
        except storage.StorageError as exc:
            self.counts.rename_failed += 1           # import it anyway, still pointing at the old name
            self.ctx.log.warning("import rename item=%s to=%s failed: %s", row["id"], docinfo.quote(target), exc)
            return None
        self.counts.renamed += 1
        return new_ref

    def _rename_file(self, row, when, category, vendor, amount):
        """Rename the file to the template, by the values the expense has. -> the new reference, or the old one."""
        target = self._target_name(when, category, vendor, amount)
        if not (row["rename"] and row["id"] and target != row["name"]):
            return row["url"]
        new_ref = self._rename(row, target)
        return row["url"] if new_ref is None else new_ref

    def attach(self, car_id, known):
        """Put each file that goes on a saved expense on it: as its invoice when it has none, else as one of its
        documents (an invoice is never replaced)."""
        for row, target_id, km in self.sub.attaches:
            if row["url"] in known:          # the file is attached somewhere already (a double submit)
                continue
            with self.ctx.connect() as conn:
                existing = db.get_expense(conn, target_id)
            if existing is None:
                continue
            bare = not (existing["invoice_url"] or existing["invoice_path"])
            field, ref = self._attach_file(row, existing, bare)
            with self.ctx.connect() as conn:
                if bare:
                    self.counts.attached += db.attach_invoice(conn, car_id, target_id, field, ref, km, row["vendor"].strip())
                else:
                    db.add_document(conn, target_id, row["name"], field, ref)
                    self.counts.attached += 1
                db.link_file_hash(conn, row["url"], target_id)
                if self.kind == "mail":
                    db.record_mail_import(conn, car_id, row["url"], target_id)
                for extra in self.sub.attachments.get(row["n"], []):
                    db.add_document(conn, target_id, extra["name"], self.ref_field, extra["url"])
                    db.link_file_hash(conn, extra["url"], target_id)

    def _attach_file(self, row, existing, bare):
        """-> (field, reference) the saved expense will point at. An email's PDF is copied into the car's storage;
        a file that becomes the invoice is renamed from the expense's own values, if asked."""
        if self.kind == "mail":
            values = {**existing, "occurred_at": existing["occurred_at"].astimezone(ZoneInfo(self.ctx.tz)),
                      "invoice_url": row["url"], "invoice_path": None}
            self._store_file(row, values)
            field = "invoice_path" if values["invoice_path"] else "invoice_url"
            return field, values[field]
        if not bare:
            return self.ref_field, row["url"]
        return self.ref_field, self._rename_file(row, existing["occurred_at"], existing["category"], existing["vendor"],
                                                 existing["amount"])

    def _store_file(self, row, values):
        """Get the file where the expense will point at it: an email's PDF copied into the car's storage, any other
        file renamed to the template."""
        if self.kind == "mail":      # an email's PDF is copied into the car's storage, not renamed
            outcome = keep_attachment(self.ctx, self.store, row, values)
            self.counts.copied += outcome == "copied"
            self.counts.copy_failed += outcome == "failed"
            return
        target = self._target_name(values["occurred_at"], self.look.cat_names[values["category_id"]], values["vendor"],
                                   values["amount"])
        if row["rename"] and row["id"] and target != row["name"]:
            new_ref = self._rename(row, target)
            if new_ref is not None:
                values[self.ref_field] = new_ref
                if self.kind == "local":
                    row["id"] = new_ref    # there the reference is where the file is

    def _insert(self, car_id, row, values, attachments):
        with self.ctx.connect() as conn:
            expense_id = db.insert_expense(conn, values)
            db.link_file_hash(conn, row["url"], expense_id)
            chargelink.link(self.ctx, conn, expense_id)
            if self.kind == "mail":
                db.record_mail_import(conn, car_id, row["url"], expense_id)
            save_services(conn, expense_id, values["category_id"], row["services"], row["item_wheels"])
            if row["car_fill"] and row.get("car_details"):      # blanks only: never replaces what the car has
                db.fill_car_details(conn, car_id, row["car_details"])
            for extra in attachments.get(row["n"], []):         # the other PDFs of this expense
                db.add_document(conn, expense_id, extra["name"], self.ref_field, extra["url"])
                db.link_file_hash(conn, extra["url"], expense_id)
        self.expense_ids.append(expense_id)

    def create(self, car_id, known):
        """Make an expense of each chosen row not already imported."""
        for row, values in self.sub.chosen:
            if values[self.ref_field] in known:   # a double submit imports once
                continue
            self._store_file(row, values)
            self._insert(car_id, row, values, self.sub.attachments)
            self.imported.append((row, values))


def save_import(ctx, kind, store, car, car_id, sub, look):
    """Save the rows of a confirmed import. -> the Saver, with what it imported and how many of each thing."""
    saver = Saver(ctx, kind, store, car, sub, look)
    with ctx.connect() as conn:
        known = db.known_invoices(conn, [v[sub.ref_field] for _, v in sub.chosen] + [r["url"] for r, _, _ in sub.attaches])
    saver.attach(car_id, known)
    saver.create(car_id, known)
    return saver


def settle(ctx, car_id, sub, saver):
    """What follows a save: the log line, the dashboard and the learning."""
    counts = saver.counts
    ctx.log.debug("import confirm car=%d rows=%d imported=%d attached=%d skipped_known=%d renamed=%d rename_failed=%d", car_id,
                  len(sub.chosen) + len(sub.attaches), len(saver.imported), counts.attached,
                  len(sub.chosen) - len(saver.imported), counts.renamed, counts.rename_failed)
    ctx.refresh_dashboard()
    learn_from(ctx, saver.store, saver.imported)


def finish(ctx, kind, car_id, sub, saver, kept, made):
    """What follows a save, and the redirect that says what happened."""
    settle(ctx, car_id, sub, saver)
    counts = saver.counts
    more = {"store": kind} if kind == "local" else {}
    if counts.copied or counts.copy_failed:
        more.update(copied=counts.copied, copy_failed=counts.copy_failed)
    if kept:
        more.update(leases=kept)
    if made:
        more.update(leases_made=made)
    return redirect(url_for("index", msg="imported", n=len(saver.imported), attached=counts.attached,
                            renamed=counts.renamed, rename_failed=counts.rename_failed, **offer_args(ctx, saver.expense_ids),
                            **more), 303)


# ---- the whole confirmation --------------------------------------------------------------------------------------

def _nothing_to_import(ctx, kind, store, car, car_id, sub, kept, made, fees):
    """The response when no row was ticked to import or attach: lease documents kept, leases made, setup fees kept or files
    skipped are done, and anything else is a mistake."""
    if fees and not (kept or made) and not sub.skip_urls:
        return redirect(url_for("setup_fees_page", msg="setup_fee_saved"), 303)
    if (kept or made) and len(sub.lease_picks) + len(sub.lease_makes) == kept + made and not sub.skip_urls and not fees:
        return redirect(url_for("car_lease", car_id=car_id, msg="lease_made" if made else "lease_document_kept"), 303)
    if sub.skip_urls or kept or made or fees:
        return redirect(url_for(f"{kind}_import", car_id=car_id), 303)
    return render_import(ctx, store, car, sub.rows, status=400, notice="Tick at least one invoice to import.")


def confirm_import(ctx, kind, store, car, car_id):
    """Save what the import form ticked, or send the page back with what is wrong. A car that doesn't exist yet
    (car_id 0) is made from the import."""
    look = lookups(ctx, car_id)
    sub = read_form(ctx, car, car_id, store.ref_field, look)
    if sub.errors:
        return render_import(ctx, store, car, sub.rows, errors=sub.errors, status=400)
    if car_id == 0:
        with ctx.connect() as conn:
            known = db.known_invoices(conn, [v[sub.ref_field] for _, v in sub.chosen])
        fresh = [row_values for row_values in sub.chosen if row_values[1][sub.ref_field] not in known]
        if not fresh:
            return render_import(ctx, store, car, sub.rows, status=400, notice="Tick at least one invoice to import."
                                 if not sub.chosen else "Those invoices were already imported.")
        new_id, made = make_car(ctx, kind, car, sub, look, fresh)
        if new_id is None:
            return render_import(ctx, store, car, sub.rows, status=400, needs_car=True, new_car=request.form,
                                 car_errors=made, notice=None)
        car_id, car = new_id, made
    if sub.skip_urls:
        with ctx.connect() as conn:
            db.skip_imports(conn, car_id, sub.skip_urls)
    made = make_leases(ctx, car_id, sub)
    kept = keep_lease_documents(ctx, car_id, sub)
    fees = make_setup_fees(ctx, sub)
    if not sub.chosen and not sub.attaches:
        return _nothing_to_import(ctx, kind, store, car, car_id, sub, kept, made, fees)
    saver = save_import(ctx, kind, store, car, car_id, sub, look)
    return finish(ctx, kind, car_id, sub, saver, kept, made)
