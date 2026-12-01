"""The routes each place invoices come from has (OneDrive, the server's folder, the mailbox): choosing each car's
folder, importing the invoices already in it, and the Add form's file picker. One set of views serves all three;
the mailbox is only read, so it has no new folder and no file picker, and its folder is not where a car's invoices go."""

import io
from zoneinfo import ZoneInfo

from flask import (abort, jsonify, redirect, render_template, request,
                   send_file, url_for)

from .. import db, docinfo, onedrive, outlook, storage, validation
from ..constants import LEARN_FIELDS, SOURCES
from .registry import KindRoutes
from .common import car_or_404
from .expenses import category_wheels, powertrain_errors, ref_category_ids, save_services, wheels_from
from .importing import CAR_KEYS, attach_rows, car_or_new, ctx_folder, file_entry, import_context, import_page, import_row, keep_attachment, learn_from, new_car_spec, pending_files, read_file, render_browse, render_import
from .onedrive_routes import render_storage
from .stores import car_folder, connected, store_for

# PDFs read per page without JavaScript: each is downloaded and text-extracted (OCR for scans) while
# the request waits, so a big folder is worked through in rounds. The normal page reads them all, one request each.
IMPORT_BATCH = 10
# ...and stop reading more files once a round has taken this long (OCR can take 10+ seconds a file,
# and a request that outlasts gunicorn's timeout (180 s, in gunicorn.conf.py) is killed), leaving the rest for the next round.
IMPORT_BUDGET_SECONDS = 75

kinds = KindRoutes()


def register(app, ctx):
    kinds.install(app, ctx, SOURCES)


def need_store(ctx, kind):
    store = store_for(ctx, kind)
    if store is None:
        abort(404)
    return store


@kinds.get("/{kind}/browse/<int:car_id>", endpoint="{kind}_browse")
def browse(ctx, kind, car_id):
    store = need_store(ctx, kind)
    return render_browse(ctx, store, car_or_new(ctx, car_id), request.args.get("folder") or None)


@kinds.post("/{kind}/browse/<int:car_id>/new-folder", endpoint="{kind}_new_folder", skip=("mail",))
def new_folder(ctx, kind, car_id):
    store = need_store(ctx, kind)
    car = car_or_new(ctx, car_id)
    parent_id = request.form.get("parent_id") or None
    try:
        name = validation.parse_folder_name(request.form.get("name"))
        created = store.create_folder(parent_id, name)
    except onedrive.NotConnected:
        return redirect(url_for("storage_page"), 303)
    except (ValueError, storage.StorageError) as exc:
        said = exc.user_message if isinstance(exc, storage.StorageError) else str(exc)   # or the name's ValueError
        return render_browse(ctx, store, car, parent_id, error=said, status=400)
    if kind == "onedrive":
        ctx.drive_folders.add_folder(created)
    return redirect(url_for(f"{kind}_browse", car_id=car_id, folder=created["id"]), 303)


@kinds.get("/mail/file/<int:car_id>", endpoint="mail_file", only=("mail",))
def mail_file(ctx, kind, car_id):
    """A PDF attached to an email in the car's mailbox folder, shown in the browser's own viewer: the
    import page links to it beside the email, which Outlook on the web opens. Only a PDF is served."""
    store = need_store(ctx, kind)
    car_or_404(ctx, car_id)
    item_id = request.args.get("id", "")
    try:
        if outlook.split_id(item_id)[1] is None:
            abort(404)
        name = store.attachment_name(item_id)
        pdf = validation.parse_invoice_pdf("attachment.pdf", store.download(item_id))
    except (ValueError, storage.StorageError) as exc:
        ctx.log.warning("emailed PDF not served: %s", exc)
        abort(404)
    name = name if name.lower().endswith(".pdf") and validation.safe_folder_name(name) == name else "attachment.pdf"
    resp = send_file(io.BytesIO(pdf), mimetype="application/pdf", download_name=name, as_attachment=False)
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@kinds.post("/{kind}/folders/<int:car_id>", endpoint="{kind}_choose_folder")
def choose_folder(ctx, kind, car_id):
    store = need_store(ctx, kind)
    car_or_new(ctx, car_id)
    try:
        chosen = store.folder(request.form.get("folder_id") or None)
        if kind == "mail" and chosen["is_root"]:
            raise storage.StorageError("Choose a folder in the mailbox, not the top of it.")
        if kind == "local":
            ctx.local.claim()          # from now on, the folder must carry its marker (storage.py)
    except storage.StorageError as exc:
        ctx.log.warning("%s folder choice failed: %s", kind, exc)
        return render_storage(ctx, status=400, notice=f"Couldn't use that folder: {exc.user_message}")
    if car_id == 0:       # a car that doesn't exist yet: its import builds it, and saves the folder with it
        return redirect(url_for(f"{kind}_import", car_id=0, folder=chosen["id"]), 303)
    with ctx.connect() as conn:
        if kind == "mail":
            db.set_car_mail_folder(conn, car_id, chosen["id"], chosen["path"])
        else:
            db.set_car_folder(conn, car_id, chosen["id"], chosen["path"], kind)
    return redirect(url_for("storage_page", msg="folders"), 303)


@kinds.post("/{kind}/folders/<int:car_id>/clear", endpoint="{kind}_clear_folder")
def clear_folder(ctx, kind, car_id):
    need_store(ctx, kind)
    car_or_404(ctx, car_id)
    with ctx.connect() as conn:
        if kind == "mail":
            db.clear_car_mail_folder(conn, car_id)
        else:
            db.clear_car_folder(conn, car_id, kind)
    return redirect(url_for("storage_page", msg="folders"), 303)


@kinds.get("/{kind}/import/<int:car_id>", endpoint="{kind}_import")
def import_start(ctx, kind, car_id):
    """The page comes up at once, with a progress bar: its script then asks for the file list
    (/scan) and for each file in turn (/read), so nothing waits on the storage or OCR. With
    ?sync=1 (no JavaScript) everything is read before the page is sent."""
    store = need_store(ctx, kind)
    car = car_or_new(ctx, car_id)
    imp = import_context(ctx, car_id, kind)
    if not imp["folder"] or not imp["connected"]:
        return redirect(url_for("storage_page"), 303)
    if not request.args.get("sync"):
        with ctx.connect() as conn:
            skipped = len(db.skipped_import_urls(conn, car_id))
        return import_page(store, car, rows=[], remaining=0, errors={}, scanning=True, skipped=skipped,
                           categories=imp["categories"], notice=None)
    try:
        files, pending, skipped = pending_files(ctx, store, imp, car_id)
        ctx.log.debug("import scan car=%d listed=%d already_imported=%d pending=%d batch=%d", car_id, len(files),
                  len(files) - len(pending), len(pending), min(len(pending), IMPORT_BATCH))
        rows, round_timer = [], docinfo.Timer()
        for n, f in enumerate(pending[:IMPORT_BATCH]):
            if n and round_timer.ms > IMPORT_BUDGET_SECONDS * 1000:
                ctx.log.debug("import scan stopped after %d files: over the %ds budget", n, IMPORT_BUDGET_SECONDS)
                break
            rows.append(read_file(ctx, store, car, imp, n, file_entry(f)))
    except onedrive.NotConnected:
        return redirect(url_for("storage_page"), 303)
    except onedrive.SignInExpired as exc:
        return render_storage(ctx, status=400, notice=exc.user_message)
    except storage.StorageError as exc:
        return render_storage(ctx, status=502, notice=exc.user_message)
    return render_import(ctx, store, car, rows, remaining=len(pending) - len(rows), skipped=skipped, status=200,
                         notice=None if files else ("No emails found in that folder." if kind == "mail"
                                                    else "No PDFs found in that folder."))


@kinds.get("/{kind}/import/<int:car_id>/scan", endpoint="{kind}_import_scan")
def import_scan(ctx, kind, car_id):
    """The files still to import, listed but not read: {listed, already_imported, remaining, files}."""
    store = need_store(ctx, kind)
    car_or_new(ctx, car_id)
    imp = import_context(ctx, car_id, kind)
    if not imp["folder"]:
        return jsonify(error=SOURCES[kind]["choose_first"], url=url_for("storage_page")), 409
    try:
        files, pending, skipped = pending_files(ctx, store, imp, car_id)
    except onedrive.NotConnected as exc:
        return jsonify(error=exc.user_message, url=url_for("storage_page")), 409
    except onedrive.SignInExpired as exc:
        return jsonify(error=exc.user_message, url=url_for("storage_page")), 400
    except storage.StorageError as exc:
        ctx.log.warning("import scan failed: %s", exc)
        return jsonify(error=exc.user_message), 502
    # Every file, not a batch: the page reads them one request at a time, so none waits on the others.
    ctx.log.debug("import scan car=%d listed=%d already_imported=%d skipped=%d pending=%d", car_id, len(files),
              len(files) - len(pending) - skipped, skipped, len(pending))
    return jsonify(listed=len(files), already_imported=len(files) - len(pending) - skipped, skipped=skipped,
                   remaining=0, files=[file_entry(f) for f in pending])


@kinds.post("/{kind}/import/<int:car_id>/read", endpoint="{kind}_import_read")
def import_read(ctx, kind, car_id):
    """One file's row (an HTML fragment) for the page to add to the table."""
    store = need_store(ctx, kind)
    car = car_or_new(ctx, car_id)
    n = request.form.get("n", type=int)
    f = {k: request.form.get(k, "") for k in ("id", "name", "folder", "url")}
    f["size"] = request.form.get("size", type=int)    # only logged; a number, so it can't forge a line
    if n is None or n < 0 or not f["id"] or not f["name"]:
        abort(400)
    imp = import_context(ctx, car_id, kind)
    try:
        row = read_file(ctx, store, car, imp, n, f)
    except storage.StorageError as exc:
        row = import_row(n, name=f["name"], folder=f["folder"], url=f["url"], note=exc.user_message)
    return render_template("_import_row.html", r=row, n=n, categories=imp["categories"], errors={},
                           kind=kind, link=store.link, car=car)


@kinds.post("/{kind}/import/<int:car_id>/unskip", endpoint="{kind}_import_unskip")
def import_unskip(ctx, kind, car_id):
    """Offer the skipped files again."""
    need_store(ctx, kind)
    car_or_404(ctx, car_id)
    with ctx.connect() as conn:
        db.clear_skipped_imports(conn, car_id)
    return redirect(url_for(f"{kind}_import", car_id=car_id), 303)


@kinds.post("/{kind}/import/<int:car_id>", endpoint="{kind}_import_confirm")
def import_confirm(ctx, kind, car_id):
    store = need_store(ctx, kind)
    car = car_or_new(ctx, car_id)
    ref_field = store.ref_field
    with ctx.connect() as conn:
        car_ids = {c["id"] for c in db.cars(conn)} | ({0} if car_id == 0 else set())
        cat_rows = db.categories(conn)
        cat_ids = {c["id"] for c in cat_rows}
        settings_row = db.get_settings(conn)
    cat_names = {c["id"]: c["name"] for c in cat_rows}
    cat_kinds = {c["id"]: c["kind"] for c in cat_rows}
    cats_by_id = {c["id"]: c for c in cat_rows}
    with ctx.connect() as conn:
        db_items = db.service_items(conn)
    count = min(request.form.get("count", type=int) or 0, 200)
    rows, chosen, attaches, errors, skip_urls, lease_picks = [], [], [], {}, [], []
    with ctx.connect() as conn:
        own = {r["id"] for r in conn.execute("SELECT id FROM garagebooks.expense WHERE car_id = %s", (car_id,))}
    for n in range(count):
        def f(key, n=n):
            return request.form.get(f"{key}_{n}", "")

        row = import_row(n, include=bool(f("include")), skip=bool(f("skip")), rename=bool(f("rename")), action=f("action") or "new", date=f("date"), category_id=f("category_id"),
                         vendor=f("vendor"), amount=f("amount"), odometer_km=f("odometer_km"),
                         notes=f("notes"), period_start=f("period_start"), period_end=f("period_end"),
                         services=request.form.getlist(f"service_item_{n}"), gst_amount=f("gst_amount"),
                         wheels=request.form.getlist(f"wheels_{n}"),
                         item_wheels=wheels_from(request.form.getlist, f"service_item_{n}", request.form.getlist(f"service_item_{n}")),
                         card_payment_ref=f("card_payment_ref"), bpay_biller_code=f("bpay_biller_code"),
                         bpay_ref=f("bpay_ref"), car_fill=bool(f("car_fill")), attach=f("attach"),
                         car_fields=[k for k in CAR_KEYS if f"car_{k}_{n}" in request.form],
                         **{f"car_{k}": f(f"car_{k}") for k in CAR_KEYS},
                         url=f("url"), name=f("name"), folder=f("folder"), id=f("id"),
                         guess={k: f(f"guess_{k}") for k in LEARN_FIELDS})
        rows.append(row)
        if row["attach"] != "":          # merged into another row's expense: sorted out below
            continue
        if row["skip"] and row["url"]:
            skip_urls.append(row["url"])
            continue
        if f("lease"):          # a lease form or agreement, kept with its lease: no expense, no rename
            lease_picks.append((f("lease_id"), f("lease_doc"), row))
            continue
        if not row["include"]:
            continue
        if row["action"] != "new":      # this file goes on an expense that is already saved
            target = int(row["action"]) if row["action"].isdigit() else None
            try:
                if target not in own:
                    raise ValueError("Choose which expense to attach the invoice to.")
                if not row["url"]:
                    raise ValueError("Missing link to the PDF.")
                attaches.append((row, target, validation.parse_odometer(row["odometer_km"])))
            except ValueError as exc:
                errors[n] = str(exc)
            continue
        # A hidden period (the category has none) isn't saved, or checked.
        dated = any(str(c["id"]) == row["category_id"] and c["has_period"] for c in cat_rows)
        values, row_errors = validation.parse_expense_form({
            "car_id": car_id, "category_id": row["category_id"], "date": row["date"], "time": "12:00",
            "amount": row["amount"], "odometer_km": row["odometer_km"], "vendor": row["vendor"],
            "notes": row["notes"], "period_start": row["period_start"] if dated else "",
            "period_end": row["period_end"] if dated else "",
            "gst_amount": row["gst_amount"], "card_payment_ref": row["card_payment_ref"],
            "bpay_biller_code": row["bpay_biller_code"], "bpay_ref": row["bpay_ref"],
            ref_field: row["url"]}, ctx.tz, car_ids, cat_ids, ref_category_ids(cat_rows))
        values["wheels"] = category_wheels(cats_by_id, values.get("category_id"), row["wheels"])
        if not row["url"]:
            row_errors[ref_field] = "Missing link to the PDF."
        if not row_errors:
            row_errors.update(powertrain_errors(car.get("kind") if car_id else None, values["category_id"],
                                                row["services"], cats_by_id, db_items))
        if row["car_fill"]:             # the car's details, as confirmed on the row (checked with the row)
            details, detail_errors = validation.parse_car_extras(lambda k, row=row: row[f"car_{k}"])
            row["car_details"] = {k: v for k, v in details.items() if v is not None and f"car_{k}_{n}" in request.form}
            row_errors.update(detail_errors)
        if row_errors:
            errors[n] = " ".join(row_errors.values())
        else:
            chosen.append((row, values))
    attachments = attach_rows(rows, count, {r["n"] for r, _ in chosen}, ref_field, errors)
    if errors:
        return render_import(ctx, store, car, rows, errors=errors, status=400)
    with ctx.connect() as conn:
        known = db.known_invoices(conn, [v[ref_field] for _, v in chosen])
    fresh = [row_values for row_values in chosen if row_values[1][ref_field] not in known]
    if car_id == 0:
        if not fresh:
            return render_import(ctx, store, car, rows, status=400, notice="Tick at least one invoice to import."
                                 if not chosen else "Those invoices were already imported.")
        spec, car_errors = new_car_spec(fresh, cat_kinds, ctx_folder(ctx, kind))
        if car_errors is not None:
            return render_import(ctx, store, car, rows, status=400, needs_car=True, new_car=request.form,
                                 car_errors=car_errors, notice=None)
        with ctx.connect() as conn:
            car_id = db.add_car(conn, spec)
            where = ctx_folder(ctx, kind)
            if kind == "mail":
                db.set_car_mail_folder(conn, car_id, where["folder_id"], where["folder_path"])
            else:
                db.set_car_folder(conn, car_id, where["folder_id"], where["folder_path"], kind)
        car = {**car, "id": car_id, "name": spec["name"]}
        for _, values in chosen:
            values["car_id"] = car_id
        ctx.log.info("car %s made from an import", car_id)
    if skip_urls:
        with ctx.connect() as conn:
            db.skip_imports(conn, car_id, skip_urls)
    kept = 0
    for lease_id, doc, row in lease_picks:
        try:
            ref = (validation.parse_invoice_path if ref_field == "invoice_path" else validation.parse_invoice_url)(row["url"])
        except ValueError:
            continue
        if car_id and ref and lease_id.isdigit() and doc in validation.LEASE_DOCUMENTS:
            with ctx.connect() as conn:
                kept += db.set_lease_document(conn, car_id, int(lease_id), doc, ref_field, ref)
    if kept:
        ctx.log.info("import kept %d file(s) as lease documents of car %s", kept, car_id)
    if not chosen and not attaches:
        if kept and len(lease_picks) == kept and not skip_urls:
            return redirect(url_for("car_lease", car_id=car_id, msg="lease_document_kept"), 303)
        if skip_urls or kept:
            return redirect(url_for(f"{kind}_import", car_id=car_id), 303)
        return render_import(ctx, store, car, rows, status=400, notice="Tick at least one invoice to import.")
    imported, renamed, rename_failed, attached, copied, copy_failed = [], 0, 0, 0, 0, 0
    with ctx.connect() as conn:
        known = db.known_invoices(conn, [v[ref_field] for _, v in chosen] + [r["url"] for r, _, _ in attaches])

    def rename_file(row, when, category, vendor, amount):
        """Rename the file to the template, by the values the expense has. -> the new reference, or the old one."""
        nonlocal renamed, rename_failed
        target = validation.invoice_filename(
            when.astimezone(ZoneInfo(ctx.tz)), category, vendor, settings_row["invoice_date_format"],
            settings_row["invoice_name_format"], car=car["name"], amount=amount)
        if not (row["rename"] and row["id"] and target != row["name"]):
            return row["url"]
        try:
            new_ref = store.rename(row["id"], target)
            renamed += 1
            return new_ref
        except storage.StorageError as exc:
            rename_failed += 1           # import it anyway, still pointing at the old name
            ctx.log.warning("import rename item=%s to=%s failed: %s", row["id"], docinfo.quote(target), exc)
            return row["url"]

    for row, target_id, km in attaches:
        if row["url"] in known:          # the file is attached somewhere already (a double submit)
            continue
        with ctx.connect() as conn:
            existing = db.get_expense(conn, target_id)
        if existing is None or existing["invoice_url"] or existing["invoice_path"]:
            continue                      # an invoice is never replaced
        ref = rename_file(row, existing["occurred_at"], existing["category"], existing["vendor"], existing["amount"])
        with ctx.connect() as conn:
            attached += db.attach_invoice(conn, car_id, target_id, ref_field, ref, km, row["vendor"].strip())
    for row, values in chosen:
        if values[ref_field] in known:   # a double submit imports once
            continue
        if kind == "mail":      # an email's PDF is copied into the car's storage, not renamed
            outcome = keep_attachment(ctx, store, row, values)
            copied += outcome == "copied"
            copy_failed += outcome == "failed"
        target = validation.invoice_filename(
            values["occurred_at"].astimezone(ZoneInfo(ctx.tz)), cat_names[values["category_id"]], values["vendor"],
            settings_row["invoice_date_format"], settings_row["invoice_name_format"],
            car=car["name"], amount=values["amount"])
        if kind != "mail" and row["rename"] and row["id"] and target != row["name"]:
            try:
                values[ref_field] = store.rename(row["id"], target)
                if kind == "local":
                    row["id"] = values[ref_field]    # there the reference is where the file is
                renamed += 1
            except storage.StorageError as exc:
                rename_failed += 1           # import it anyway, still pointing at the old name
                ctx.log.warning("import rename item=%s to=%s failed: %s", row["id"], docinfo.quote(target), exc)
        with ctx.connect() as conn:
            expense_id = db.insert_expense(conn, values)
            if kind == "mail":
                db.record_mail_import(conn, car_id, row["url"], expense_id)
            save_services(conn, expense_id, values["category_id"], row["services"], row["item_wheels"])
            if row["car_fill"] and row.get("car_details"):      # blanks only: never replaces what the car has
                db.fill_car_details(conn, car_id, row["car_details"])
            for extra in attachments.get(row["n"], []):         # the other PDFs of this expense
                db.add_document(conn, expense_id, extra["name"], ref_field, extra["url"])
        imported.append((row, values))
    ctx.log.debug("import confirm car=%d rows=%d imported=%d attached=%d skipped_known=%d renamed=%d rename_failed=%d", car_id,
              len(chosen) + len(attaches), len(imported), attached, len(chosen) - len(imported), renamed, rename_failed)
    ctx.refresh_dashboard()
    learn_from(ctx, store, imported)
    more = {"store": kind} if kind == "local" else {}
    if copied or copy_failed:
        more.update(copied=copied, copy_failed=copy_failed)
    if kept:
        more.update(leases=kept)
    return redirect(url_for("index", msg="imported", n=len(imported), attached=attached, renamed=renamed,
                            rename_failed=rename_failed, **more), 303)


@kinds.get("/api/{kind}/browse/<int:car_id>", endpoint="api_{kind}_browse", skip=("mail",))
def api_browse(ctx, kind, car_id):
    """One folder for the Add form's file picker. Starts in the car's folder; ?folder=<id> goes
    elsewhere (up included) and ?folder=root is the top of the storage."""
    store = need_store(ctx, kind)
    car_or_404(ctx, car_id)
    wanted = request.args.get("folder")
    with ctx.connect() as conn:
        folder = car_folder(conn, car_id, kind)
        ready = connected(conn, kind)
    if not ready:
        return jsonify(error=onedrive.NotConnected().user_message, url=url_for("storage_page")), 409
    if not wanted and not folder:
        return jsonify(error=SOURCES[kind]["choose_first"], url=url_for("storage_page")), 409
    folder_id = None if wanted == "root" else (wanted or folder["folder_id"])
    try:
        here, folders, files = store.browse(folder_id, fresh=not wanted)
    except onedrive.SignInExpired as exc:
        return jsonify(error=exc.user_message, url=url_for("storage_page")), 409
    except storage.StorageError as exc:
        ctx.log.warning("%s file picker failed: %s", kind, exc)
        return jsonify(error=exc.user_message), 502
    return jsonify(id=here["id"], path=here["path"], parent_id=here["parent_id"], is_root=here["is_root"],
                   folders=folders, files=files)
