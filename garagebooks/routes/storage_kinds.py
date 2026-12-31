"""The routes each place invoices come from has (OneDrive, the server's folder, the mailbox): choosing each car's
folder, importing the invoices already in it, and the Add form's file picker. One set of views serves all three;
the mailbox is only read, so it has no new folder and no file picker, and its folder is not where a car's invoices go."""

import io

from flask import (abort, jsonify, redirect, render_template, request,
                   send_file, url_for)

from .. import db, docinfo, onedrive, outlook, storage, validation
from ..constants import SOURCES
from .registry import KindRoutes
from .common import car_or_404, or_404
from .import_confirm import confirm_import
from .importing import (car_or_new, file_entry, import_context, import_page, import_row, not_accepted_notice, pending_files,
                        read_file, render_browse, render_import)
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
    return or_404(store_for(ctx, kind))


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
        return render_browse(ctx, store, car, parent_id or "root", error=said, status=400)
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
                           categories=imp["categories"], notice=not_accepted_notice())
    try:
        files, pending, skipped = pending_files(ctx, store, imp, car_id)
        ctx.log.debug("import scan car=%d listed=%d already_imported=%d pending=%d batch=%d", car_id, len(files),
                  len(files) - len(pending), len(pending), min(len(pending), IMPORT_BATCH))
        rows, round_timer = [], docinfo.Timer()
        for n, f in enumerate(pending[:IMPORT_BATCH]):
            if n and round_timer.ms > IMPORT_BUDGET_SECONDS * 1000:
                ctx.log.debug("import scan stopped after %d files: over the %ds budget", n, IMPORT_BUDGET_SECONDS)
                break
            rows.append(read_file(ctx, store, car, imp, n, file_entry(f)) or import_row(n, hidden=True))
    except onedrive.NotConnected:
        return redirect(url_for("storage_page"), 303)
    except onedrive.SignInExpired as exc:
        return render_storage(ctx, status=400, notice=exc.user_message)
    except storage.StorageError as exc:
        return render_storage(ctx, status=502, notice=exc.user_message)
    return render_import(ctx, store, car, rows, remaining=len(pending) - len(rows), skipped=skipped, status=200,
                         notice=gone_notice(pending) or not_accepted_notice() or (None if files else ("No emails found in that folder." if kind == "mail"
                                                                             else "No PDFs found in that folder.")))


def gone_notice(pending):
    """What the page says when it was opened for one new invoice (?found=) that is no longer waiting."""
    if request.args.get("found", type=int) and not pending:
        return "That invoice has already been imported or skipped, or is no longer in the folder."
    return None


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
                   remaining=0, files=[file_entry(f) for f in pending], notice=gone_notice(pending))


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
    if row is None:
        return ""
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
    return confirm_import(ctx, kind, store, car_or_new(ctx, car_id), car_id)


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
