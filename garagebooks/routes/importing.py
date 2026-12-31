"""What importing invoices from a folder or mailbox shares: the file picker, reading a file into a row, learning from corrections."""

import json
import re
from datetime import datetime, time as dtime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg
from flask import (abort, redirect, render_template, request,
                   url_for)

from .. import db, declfolder, docinfo, dupadvice, invoices, lease, leaseform, onedrive, outlook, sources, storage, validation
from ..constants import LEARN_FIELDS, SOURCES
from .leases import lease_from_form_fields
from .registry import Routes
from .common import car_or_404
from .expenses import dup_view, upload_invoice
from .onedrive_routes import render_storage
from .stores import car_folder, connected, store_for, upload_ready

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


# Why Accept on a New invoice notice opened the invoice to check instead of importing it (?why=).
NOT_ACCEPTED = {
    "missing": "Not imported: something couldn't be read from it. Fill it in below, then import it.",
    "wrong_car": "Not imported: its category doesn't suit this car, so it may be another car's invoice. Check it below.",
    "duplicate": "Not imported: it looks like an expense already saved. Check it below.",
    "not_invoice": "Not imported: it doesn't look like an invoice. Check it below.",
    "invalid": "Not imported: what was read isn't a whole expense. Correct it below, then import it.",
    "wheels": "Not imported: tick which wheels were done below, then import it.",
}


def not_accepted_notice():
    return NOT_ACCEPTED.get(request.args.get("why", ""))


def only_found(ctx, car_id, kind):
    """The link of the one invoice the import page was opened for (?found=, from a New invoice notice), or None."""
    found_id = request.args.get("found", type=int)
    if not found_id:
        return None
    with ctx.connect() as conn:
        found = db.found_invoice(conn, found_id)
    if found is None or found["car_id"] != car_id or found["kind"] != kind:
        abort(404)
    return found["ref"]


NEW_CAR = {"id": 0, "name": "", "kind": "BEV", "make": None, "model": None, "teslamate_car_id": None}


CAR_KEYS = ("make", "model") + db.CAR_DETAIL_FIELDS


def attach_rows(rows, count, ticked, ref_field, errors):
    """Which rows are merged into which expense: {main row n: [the rows attached to it]}. A row attached to a
    row that is itself attached follows the chain to the one that makes the expense. Problems go into `errors`
    (by row number): a row to attach to that doesn't exist, itself, a loop, a main row that isn't ticked, or a
    bad link."""
    pointing = {}
    for row in rows:
        if row["attach"] == "" or row["attach"].startswith("e"):       # "e<id>": a saved expense, not a row
            continue
        try:
            target = int(row["attach"])
        except ValueError:
            target = -1
        if not 0 <= target < count or target == row["n"]:
            errors[row["n"]] = "Choose another row to attach this one to."
        else:
            pointing[row["n"]] = target
    attachments = {}
    for n, target in pointing.items():
        if n in errors:
            continue
        seen = {n}
        while target in pointing and target not in seen:
            seen.add(target)
            target = pointing[target]
        row = rows[n]
        try:
            ref = validation.parse_invoice_path(row["url"]) if ref_field == "invoice_path" else validation.parse_invoice_url(row["url"])
        except ValueError as exc:
            errors[n] = str(exc)
            continue
        if target in seen or target in pointing:
            errors[n] = "These rows are attached to each other in a loop."
        elif not ref or not row["name"]:
            errors[n] = "Missing link to the PDF."
        elif target not in ticked:
            errors[n] = "The row it is attached to isn't ticked for import."
        else:
            attachments.setdefault(target, []).append({"name": row["name"], "url": ref})
    return attachments


def ctx_folder(ctx, kind):
    return new_car_folder(ctx, kind)


def new_car_spec(fresh, cat_kinds, folder):
    """The new car an import builds -> (the values for db.add_car, None), or (None, errors) when the dialog's
    fields are needed. The purchase invoice, when one is ticked, gives the make, model and details; what the
    dialog was given on top of that wins. A car with no make and model is called by its folder's name."""
    form = request.form
    purchase = next((r for r, v in fresh if cat_kinds.get(v["category_id"]) == "purchase" and r["car_fill"]), None) \
        or next((r for r, v in fresh if cat_kinds.get(v["category_id"]) == "purchase"), None)
    typed = {k: (form.get(f"new_car_{k}") or "").strip() for k in ("name", "kind", "make", "model") + db.CAR_DETAIL_FIELDS}
    if purchase is None and not typed["name"]:
        return None, {"name": "Enter the car's name (or its make and model)."} if form.get("new_car_asked") else {}
    base = {k: purchase.get(f"car_{k}", "") if purchase and purchase["car_fill"] else "" for k in CAR_KEYS}
    data = {**base, **{k: v for k, v in typed.items() if v}}
    data.setdefault("kind", "BEV")
    if not data.get("name") and not (data.get("make") or data.get("model")):
        data["name"] = (folder["folder_path"].rstrip("/").rsplit("/", 1)[-1] if folder else "") or "New car"
    values, errors = validation.parse_car_form(data, db.CAR_KINDS)
    return (values, None) if not errors else (None, errors)


def car_or_new(ctx, car_id):
    return dict(NEW_CAR) if car_id == 0 else car_or_404(ctx, car_id)


def start_folder(ctx, store, car_id):
    """Where choosing a folder starts: one level above this car's folder, or above another car's, as cars'
    folders usually sit side by side. None (the top) when no car has one there, or it has gone."""
    with ctx.connect() as conn:
        if store.kind == "mail":
            chosen = db.car_mail_folders(conn)
        else:
            chosen = {i: f for i, f in db.car_folders(conn).items() if f["backend"] == store.kind}
    if not chosen:
        return None
    folder = chosen.get(car_id) or chosen[min(chosen)]
    try:
        return store.browse(folder["folder_id"])[0]["parent_id"]
    except onedrive.SignInExpired:
        raise
    except storage.StorageError as exc:
        ctx.log.warning("%s folder browse starts at the top: %s", store.kind, exc)
        return None


def render_browse(ctx, store, car, wanted, error=None, status=200):
    """The folder chooser. `wanted` is a folder's id, "root" for the top, or None when choosing has just started."""
    kind = store.kind
    try:
        folder_id = start_folder(ctx, store, car["id"]) if wanted is None else None if wanted == "root" else wanted
        here, children, _ = store.browse(folder_id, fresh=wanted is None)
    except onedrive.NotConnected:
        return redirect(url_for("storage_page"), 303)
    except onedrive.SignInExpired as exc:
        ctx.log.warning("OneDrive sign-in has expired: %s", exc)
        return render_storage(ctx, status=400, notice=exc.user_message)
    except storage.StorageError as exc:
        ctx.log.warning("%s folder browse failed: %s", kind, exc)
        return render_storage(ctx, status=502, notice=exc.user_message)
    return render_template("browse.html", kind=kind, car=car, here=here, children=children,
                           is_root=folder_id is None or here["is_root"], error=error,
                           new_name=request.form.get("name", "") if error else ""), status


def import_row(n, **fields):
    return {"n": n, "hidden": False, "include": False, "skip": False, "date": "", "category_id": "", "vendor": "",
            "amount": "", "odometer_km": "", "url": "", "name": "", "folder": "",
            "note": "", "id": "", "attach": "", "location": "", "car_fill": False, "car_fields": [], "services": [], "wheels": [], "item_wheels": {}, "notes": "", "gst_amount": "", "card_payment_ref": "",
            "bpay_biller_code": "", "bpay_ref": "", "car_vin": "", "car_build_year": "", "car_model_year": "",
            "car_body_type": "", "car_make": "", "car_model": "", "service_date": "", "service_time": "", "odo_auto": "", "period_start": "", "period_end": "", "guess": {}, "new_name": "", "rename": False, "odo_note": "", "duplicates": [], "identical": None, "lease": None, "setup_fee": None,
            "candidates": [], **fields}


def import_page(store, car, **page):
    """The import page's template with what every version of it needs. A row's `url` is the file's
    reference (what the expense will store); `link` turns it into an address to open."""
    # For a car that doesn't exist yet, every request of the page carries the folder it was chosen for.
    link_args = {"folder": request.values.get("folder", "")} if car["id"] == 0 else {}
    if request.args.get("found", type=int):      # opened for one new invoice: so are its scan and rows
        link_args["found"] = request.args.get("found", type=int)
    return render_template("import.html", car=car, kind=store.kind, info=SOURCES[store.kind], link=store.link,
                           learn_after=invoices.LEARN_AFTER, link_args=link_args, kinds=db.CAR_KINDS, **page)


def render_import(ctx, store, car, rows, remaining=0, errors=None, status=200, notice=None, skipped=None, **extra):
    with ctx.connect() as conn:
        categories = db.categories(conn)
        if skipped is None:
            skipped = len(db.skipped_import_urls(conn, car["id"]))
    by_n = {r["n"]: r for r in rows}
    error_list = [{"href": f"#row-{n}", "text": f"{by_n[n]['name']}: {message}"} for n, message in sorted((errors or {}).items())]
    return import_page(store, car, rows=rows, remaining=remaining, errors=errors or {}, error_list=error_list, categories=categories,
                       notice=notice, skipped=skipped, **extra), status


def new_car_folder(ctx, kind):
    """The folder chosen for a car that doesn't exist yet (the request's `folder`), or None."""
    store = store_for(ctx, kind)
    wanted = request.values.get("folder")
    if store is None or not wanted:
        return None
    try:
        here = store.folder(wanted)
    except (storage.StorageError, onedrive.NotConnected, onedrive.SignInExpired):
        return None
    return {"folder_id": here["id"], "folder_path": here["path"], "backend": kind}


def import_context(ctx, car_id, kind):
    """What reading a file needs: the folder, category names, learned labels and settings."""
    with ctx.connect() as conn:
        return {"folder": car_folder(conn, car_id, kind) if car_id else new_car_folder(ctx, kind),
                "categories": db.categories(conn),
                "learned": db.learned(conn, invoices.LEARN_AFTER), "settings": db.get_settings(conn),
                "connected": connected(conn, kind)}


def pending_files(ctx, store, imp, car_id):
    """-> (all PDFs in the folder, those with no expense yet and not skipped, how many were skipped)."""
    listed = store.pdfs(imp["folder"]["folder_id"])
    with ctx.connect() as conn:
        files = declfolder.not_declarations(conn, store.kind, imp["folder"], listed)
        known = db.known_invoices(conn, [f["web_url"] for f in files])
        skipped = db.skipped_import_urls(conn, car_id)
    left = [f for f in files if f["web_url"] not in known]
    pending = [f for f in left if f["web_url"] not in skipped]
    only = only_found(ctx, car_id, store.kind)
    if only is not None:
        return files, [f for f in pending if f["web_url"] == only], 0
    return files, pending, len(left) - len(pending)


def read_document(ctx, store, item_id, ref="", size=None):
    """-> (text, the PDF's bytes or None, the email or None) of one thing to import. From a mailbox, an
    attached PDF is read with its email (for the refund words and what to fall back on), and an email
    with none is read from its subject and text.

    What was read is kept by `ref` (the file's or email's link), so the same file offered in a later session isn't
    downloaded and read again: the bytes are then None. Only a reading that found text is kept, and it is read again
    when the file's `size` changes or invoices.READ_VERSION is raised."""
    # What the page sends is only a hint: a link too long for the table, or a size no file has, is read but not kept.
    ref = ref if 0 < len(ref) <= db.MAX_READ_REF else ""
    size = size if size is not None and 0 <= size < 2 ** 63 else None
    if ref:
        with ctx.connect() as conn:
            kept = db.remembered_read(conn, ref, invoices.READ_VERSION, size)
        if kept is not None:
            ctx.log.debug("import file=%s read before: not read again", docinfo.quote(ref))
            return kept["text"], None, kept["email"]
    text, pdf, email = read_fresh(store, item_id)
    if ref:
        try:
            with ctx.connect() as conn:
                db.remember_read(conn, ref, invoices.READ_VERSION, size, text, email)
                declfolder.note_read(conn, ref, pdf)
                if pdf is not None:       # its bytes, so the same PDF is known under any other name or link
                    db.record_file_hash(conn, ref, db.file_digest(pdf))
        except psycopg.Error as exc:       # keeping a reading is an extra: never lose the read itself
            ctx.log.warning("import reading of %s not kept: %s", docinfo.quote(ref), exc)
    return text, pdf, email


def read_fresh(store, item_id):
    if store.kind != "mail":
        pdf = store.download(item_id)
        return invoices.extract_text(pdf), pdf, None
    message_id, attachment_id = outlook.split_id(item_id)
    email = store.message(message_id)
    if attachment_id is None:
        return f"{email['subject']}\n\n{email['text']}", None, email
    pdf = store.download(item_id)
    return invoices.extract_text(pdf), pdf, email


def from_email(ctx, guess, email, text):
    """What an email adds to the guesses from its text or PDF: a refund is a negative amount (the figure
    beside "refunded" first), and the day it arrived and who sent it stand in for a date and vendor
    that couldn't be read."""
    if invoices.is_refund(email["subject"], text):
        amount = invoices.refund_amount(text)
        amount = amount if amount is not None else guess["amount"]
        guess["amount"] = -abs(amount) if amount is not None else None
    if guess["date"] is None and email["received"]:
        guess["date"] = email["received"].astimezone(ZoneInfo(ctx.tz)).date()
    guess["vendor"] = guess["vendor"] or email["sender"] or None
    guess["missing"] = [f for f in ("date", "category", "amount") if guess[f] is None]
    return guess


def lease_document_row(ctx, car, text):
    """What the import offers for a PDF that is a lease form or agreement, or None for any other PDF:
    {doc, label, lease_id (the lease it can be kept with, or None), add_url, note}. A lease matches by the
    start date its form states (an agreement states none: it matches when the car has one lease)."""
    doc = leaseform.document_kind(text)
    if doc is None or car["id"] == 0:
        return None
    start = leaseform.parse_date(leaseform.read(text).get("start_date"))
    label = validation.LEASE_DOCUMENTS[doc]
    with ctx.connect() as conn:
        leases = db.car_leases(conn, car["id"])
    match = next((x for x in leases if start and x["start_date"] == start), None)
    if match is None and doc == "agreement" and len(leases) == 1:
        match = leases[0]
    found = {"doc": doc, "label": label, "lease_id": None, "add_url": url_for("car_lease_new", car_id=car["id"]),
             "kept": False, "lease_start": "", "lease_end": ""}
    if match is not None:
        started = f"{match['start_date']:%d %b %Y}".lstrip("0")
        kept = bool(match[f"{doc}_url"] or match[f"{doc}_path"])
        found.update(lease_id=None if kept else match["id"], kept=kept, lease_start=started)
    problem = ""
    if match is None and doc == "form":        # no lease for it yet: make one from the figures the form states
        fields = leaseform.read(text)
        values, errors = lease_from_form_fields(ctx, car, fields)
        if errors:
            problem = " Couldn't make a lease from it: " + " ".join(errors.values())
        else:
            found.update(create=json.dumps(fields), lease_start=f"{values['start_date']:%d %b %Y}".lstrip("0"),
                         lease_end=f"{values['end_date']:%d %b %Y}".lstrip("0"))
    found["note"] = (
        f"This looks like a {label.lower()}, not an invoice, so it isn't offered as an expense. "
        + (f"The lease from {found['lease_start']} already has one." if found["kept"] else
           f"Tick it to keep it with the lease from {found['lease_start']}; the file isn't renamed or moved."
           if found["lease_id"] else
           f"Tick it to make the lease from {found['lease_start']} to {found['lease_end']} from it, with the figures it states "
           "(check them on the lease page afterwards); the file isn't renamed or moved." if "create" in found else
           "No lease matches it yet: add one from it first." + problem))
    return found


def setup_fee_row(ctx, text, guess):
    """What the import offers for an invoice that charges an associate lease's setup fee, or None for any other file:
    {amount, date (the invoice's), leases (every associate lease, with `ticked` for those the date suggests), note}.
    Nothing is offered when no associate lease is entered, since there is nothing to link it to."""
    amount = leaseform.setup_fee_amount(text)
    if amount is None or not leaseform.INVOICE_WORDS.search(text):
        return None
    with ctx.connect() as conn:
        leases = db.associate_leases(conn)
    if not leases:
        return None
    day = guess["date"]
    guessed = set(lease.setup_fee_leases(leases, day)) if day else set()
    return {"amount": amount, "date": day.isoformat() if day else "",
            "leases": [{**row, "ticked": row["id"] in guessed} for row in leases],
            "note": "This looks like the invoice for a lease's setup fee, so it isn't offered as an expense. Tick it to keep it "
                    "as a setup fee for the leases ticked (guessed from its date: change them if that is wrong); the file isn't "
                    "renamed or moved."}


def read_file(ctx, store, car, imp, n, f):
    """proposed_row() of one PDF (or email), or None for a copy of the declaration form, which is never imported."""
    row = proposed_row(ctx, store, car, imp, n, f)
    with ctx.connect() as conn:      # known only once it has been read
        return None if f["url"] in db.declaration_refs(conn) else row


def proposed_row(ctx, store, car, imp, n, f):
    """Read one PDF (or email) and propose its expense: an import row. A file that can't be fetched
    becomes a row saying why, never an error for the whole page."""
    by_name = {c["name"]: c["id"] for c in imp["categories"]}
    row = import_row(n, url=f["url"], name=f["name"], folder=f["folder"], id=f["id"])
    timer = docinfo.Timer()
    try:
        text, pdf, email = read_document(ctx, store, f["id"], f["url"], f.get("size"))
        lease_doc = lease_document_row(ctx, car, text) if email is None else None
        if lease_doc:
            # A lease form or agreement is kept with its lease, not imported as an expense, and the file is
            # never renamed or moved: the row has no rename option at all.
            row.update(lease=lease_doc, note=lease_doc["note"])
            return row
        guess = invoices.propose(f["folder"], f["name"], text, list(by_name), imp["learned"],
                                 imp["settings"]["multi_amount"])
        if email is not None:
            guess = from_email(ctx, guess, email, text)
    except storage.StorageError as exc:
        ctx.log.warning("import file=%s folder=%s skipped: %s", docinfo.quote(f["name"]), docinfo.quote(f["folder"]), exc)
        row["note"] = exc.user_message
        return row
    fee = setup_fee_row(ctx, text, guess)
    if fee:                  # a setup fee's invoice is kept as that, not imported as an expense, and never renamed
        row.update(setup_fee=fee, note=fee["note"])
        return row
    have, missing = docinfo.found(guess)
    # The bytes actually read, not the size the page sent back: that is only what the listing said.
    content = pdf if pdf is not None else text.encode()     # (the text, when it was read in an earlier session)
    ctx.log.debug("import file=%s folder=%s bytes=%d sha384=%s found=%s missing=%s ms=%d", docinfo.quote(f["name"]),
              docinfo.quote(f["folder"]), len(content), docinfo.sha12(content), have, missing, timer.ms)
    guessed = next((c for c in imp["categories"] if c["name"] == guess["category"]), None)
    if guessed and not db.applies(guessed["applies_to"], car.get("kind") if car["id"] else None):
        guess = {**guess, "category": None}       # a guess that doesn't suit this car (fuel for an EV) isn't offered
    row.update(
        date=guess["date"].isoformat() if guess["date"] else "",
        category_id=str(by_name.get(guess["category"], "")),
        vendor=guess["vendor"] or "", odometer_km=guess["odometer_km"] or "",
        amount=f"{guess['amount']:.2f}" if guess["amount"] is not None else "",
        include=not guess["missing"], notes=guess["notes"],
        gst_amount=f"{guess['gst_amount']:.2f}" if guess["gst_amount"] is not None else "",
        card_payment_ref=guess["card_payment_ref"] or "", bpay_biller_code=guess["bpay_biller_code"] or "",
        bpay_ref=guess["bpay_ref"] or "",
        service_date=(guess["service_date"].isoformat()
                      if guess["service_date"] and guess["service_date"] != guess["date"] else ""),
        period_start=guess["period_start"].isoformat() if guess["period_start"] else "",
        period_end=guess["period_end"].isoformat() if guess["period_end"] else "",
        note=("Couldn't read the " + ", ".join(guess["missing"]) + ": fill in to import."
              if guess["missing"] else ""))
    kinds = {c["name"]: c["kind"] for c in imp["categories"]}
    if guess["car_details"] and kinds.get(guess["category"]) == "purchase":
        with ctx.connect() as conn:           # only what the car doesn't have yet (a new car has nothing)
            blank = db.car_blank_details(conn, car["id"])
        offered = [k for k in guess["car_details"] if k in blank or (car["id"] == 0 and k in ("make", "model"))]
        if offered:
            row["car_fill"], row["car_fields"] = True, offered
            row.update({f"car_{k}": str(guess["car_details"][k]) for k in offered})
    with ctx.connect() as conn:         # the service items this PDF names: shown when the category is Service
        items = db.service_items(conn)
    row["services"] = service_items_for(text, items, car.get("kind") if car["id"] else None)
    service = by_name.get(db.SERVICE_CATEGORY)
    if row["services"] and not row["category_id"] and service:       # work done with no category read: it is a service
        row["category_id"] = str(service)
    if guess["suggest_skip"]:        # a brochure or letter: not offered again unless the owner un-ticks Skip
        row.update(skip=True, include=False,
                   note="Doesn't look like an invoice (no amount, no invoice words): skipped. Untick Skip to import it.")
    if guess["date"] and not row["odometer_km"]:
        # The odometer is for when the work was done, where the category is work that can have its own date.
        done_on = (guess["service_date"] if guessed and db.takes_work_date(guessed) else None) or guess["date"]
        with ctx.connect() as conn:
            reading = sources.odometer_at(conn, ctx.teslamate(), car["id"],
                                          datetime.combine(done_on, dtime(12), ZoneInfo(ctx.tz)), manual=False)
        if reading is not None:
            row["odometer_km"] = f"{reading.km:.1f}".rstrip("0").rstrip(".")
            row["odo_note"], row["odo_auto"] = "from TeslaMate", "1"      # re-read if the service date changes
    if guess["date"]:
        offer_saved_expenses(ctx, car, row, guess)
    if guess["date"] and guess["category"] and store.kind != "mail":    # an email's PDF is copied, not renamed
        target = validation.invoice_filename(
            datetime.combine(guess["date"], dtime(12)), guess["category"], guess["vendor"],
            imp["settings"]["invoice_date_format"], imp["settings"]["invoice_name_format"],
            car=car["name"], amount=guess["amount"])
        row["new_name"] = "" if target == f["name"] else target
    # What was proposed, sent back with the form so confirming can tell what the owner changed.
    if guessed and guessed["kind"] == "energy" and not guessed["has_litres"]:       # a charging invoice says where it was
        row["location"] = charging_location(f["name"], text)
    skip_identical(ctx, car, row)
    row["guess"] = {k: row[k] for k in LEARN_FIELDS}
    return row


def service_items_for(text, items, car_kind):
    """The ids of the service items the text names that suit the car. A name that doesn't suit it (an engine's "Air
    filter" on an electric car) stands for the items that do and contain it ("Cabin air filter"): the owner changes
    the one chosen if the work was another kind."""
    ids = {i["name"]: str(i["id"]) for i in items}
    suits = {i["name"] for i in items if db.applies(i["applies_to"], car_kind)}
    chosen = []
    for name in invoices.service_items_in(text, list(ids)):
        stand_in = [name] if name in suits else [
            n for n in suits if re.search(r"\b" + re.escape(name.lower()) + r"\b", n.lower())]
        chosen += [ids[n] for n in stand_in if ids[n] not in chosen]
    return chosen


def skip_identical(ctx, car, row):
    """A file whose bytes match a PDF already imported (or attached, or uploaded) for this car is that file again, under
    another name, link or source: say which expense has it and skip it, so it is never offered again. Untick Skip to
    import it anyway."""
    with ctx.connect() as conn:
        sha = db.file_hash(conn, row["url"])
        match = db.expense_with_file(conn, car["id"], sha, row["url"]) if sha and car["id"] else None
    if match is None:
        return
    row["identical"] = dup_view(ctx, [match])[0]
    row.update(skip=True, include=False, attach="")


def offer_saved_expenses(ctx, car, row, guess):
    """Flag the row's possible duplicates, and list the saved expenses its file could be attached to."""
    when = datetime.combine(guess["date"], dtime(12), ZoneInfo(ctx.tz))
    with ctx.connect() as conn:
        same = db.find_duplicates(conn, car["id"], when, guess["amount"]) if guess["amount"] is not None else []
        similar = db.attach_candidates(conn, car["id"], when, guess["amount"], guess["vendor"])
    row["candidates"] = [{"id": m["id"], "text": f"{d['date']} · {d['category']}"
                          + (f" · {d['vendor']}" if d["vendor"] else "") + f" · {d['amount_text']}"
                          + (" · has an invoice" if m["invoice_url"] or m["invoice_path"] else "")}
                         for m, d in zip(similar, dup_view(ctx, similar), strict=True)]
    if same:
        found = {"date": guess["date"], "amount": guess["amount"], "category": guess["category"],
                 "vendor": guess["vendor"], "odometer_km": float(row["odometer_km"]) if row["odometer_km"] != "" else None}
        row["duplicates"] = [{**d, **dupadvice.advise(found, m, ctx.tz)} for m, d in zip(same, dup_view(ctx, same), strict=True)]
        row["include"] = False          # the owner decides, not the default
        # What the closest match calls for is chosen, unless the file is missing something: a file that adds
        # nothing to an expense that has its invoice is skipped (never offered again); one an expense takes
        # (it has no invoice yet, an aCar import say, or the file fills a blank) is attached instead of making a second.
        best = row["duplicates"][0]
        if guess["missing"]:
            return
        if best["verdict"] == dupadvice.SKIP:
            row["skip"] = True
        elif best["verdict"] in (dupadvice.ATTACH, dupadvice.MERGE):
            row["attach"], row["include"] = f"e{best['id']}", True


def charging_location(name, text):
    """Where a charge was: the full address the invoice itself prints, else the place in its file name
    ("240110 Charging - Exampleton, QLD.pdf"), else '' for the person to type."""
    return invoices.charging_details(text)["location"] or invoices.place_in_filename(name, charging=True) or ""


def file_entry(f):
    return {"id": f["id"], "name": f["name"], "folder": f["folder"], "url": f["web_url"], "size": f["size"]}


def learn_from(ctx, store, imported):
    """Remember what the owner's corrections show: the label printed beside a value they
    changed, and which category a vendor's invoices get. Best effort: whatever goes
    wrong here must never undo or block the import that has just been saved."""
    try:
        with ctx.connect() as conn:
            for row, values in imported:
                if row["vendor"]:
                    db.record_vendor(conn, row["vendor"].strip().lower()[:100], values["category_id"])
                typed = {"amount": values["amount"], "odometer_km": values["odometer_km"],
                         "date": values["occurred_at"].astimezone(ZoneInfo(ctx.tz)).date()}
                guess = row["guess"]
                changed = [f for f in invoices.LEARNABLE if typed[f] is not None and not same_value(f, typed[f], guess.get(f))]
                if not changed or not row["id"]:
                    continue
                text = read_document(ctx, store, row["id"], row["url"])[0]
                for field in changed:
                    for label in invoices.find_labels(text, field, typed[field]):
                        db.record_label(conn, field, label)
                        ctx.log.debug("learned field=%s label=%r file=%s", field, label, docinfo.quote(row["name"]))
    except Exception:
        ctx.log.warning("learning from the import failed", exc_info=True)


def same_value(field, typed, guessed):
    """Did the owner keep what was proposed? (guess is the form text it was shown as)"""
    try:
        if field == "amount":
            return Decimal(guessed) == typed
        if field == "date":
            return guessed == typed.isoformat()
        return float(guessed) == float(typed)
    except (ArithmeticError, ValueError, TypeError):
        return False


def keep_attachment(ctx, store, row, values):
    """An email's PDF goes into the car's invoice storage like an uploaded one (category subfolder, the
    file name template), and the expense links that copy. -> "copied", "failed" (it links the email
    instead), or None when there is nothing to copy (no PDF, or no storage folder for the car)."""
    if outlook.split_id(row["id"])[1] is None or not upload_ready(ctx, values["car_id"]):
        return None
    try:
        pdf = validation.parse_invoice_pdf(row["name"] if row["name"].lower().endswith(".pdf") else "attachment.pdf",
                                           store.download(row["id"]))
        kept_in, ref = upload_invoice(ctx, values, pdf)
    except (ValueError, storage.StorageError) as exc:
        ctx.log.warning("emailed PDF %s not saved in the car's storage: %s", docinfo.quote(row["name"]), exc)
        return "failed"
    values["invoice_url"] = values["invoice_path"] = None
    values[kept_in.ref_field] = ref
    return "copied"
