"""The two buttons of a New invoice notice (notices.invoice_notices), for an invoice the scheduled scans found
(invoicewatch):

  * Open (also tapping the notice): the car's import page for that invoice alone, to check it and import it.
  * Accept: the owner has read what the notice says and it is right, so it is imported as it is, through the same
    save as the import page. With Accept through ntfy on, the app hears the tap from ntfy and does it
    (noticeaccept), without this page. Otherwise it is a link to the page here. That link carries the found invoice's secret, so only the notice can do this; opening it
    shows a page that sends itself (a POST), so a link preview or prefetch never imports anything. Anything that
    makes the import less than certain (something not read, a likely duplicate, not an invoice) opens the invoice to
    check instead, saying why, and saves nothing.
"""

import hmac
from types import SimpleNamespace

from flask import abort, redirect, render_template, request, url_for

from .. import db, declfolder, onedrive, storage
from .common import car_or_404, or_404
from .import_confirm import finish, lookups, new_expense, save_import
from .importing import NOT_ACCEPTED, file_entry, import_context, read_file
from .registry import Routes
from .stores import store_for

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def _found(ctx, found_id):
    with ctx.connect() as conn:
        return or_404(db.found_invoice(conn, found_id))


def _with_token(ctx, found_id, token):
    """The found invoice, or a 404 unless `token` is its secret."""
    found = _found(ctx, found_id)
    if not (found["token"] and token and hmac.compare_digest(found["token"], token)):
        abort(404)
    return found


def _review(found, why=None):
    """Open the invoice on its import page to check, saying why it wasn't imported."""
    extra = {"why": why} if why else {}
    return redirect(url_for(f"{found['kind']}_import", car_id=found["car_id"], found=found["id"], **extra), 303)


@routes.get("/new-invoices/<int:found_id>")
def new_invoice(ctx, found_id):
    """Open: the import page of the invoice's car, for that invoice alone."""
    return _review(_found(ctx, found_id))


@routes.get("/new-invoices/<int:found_id>/accept")
def accept_invoice_page(ctx, found_id):
    """A page that sends the Accept at once (app.js), with a button for a browser without script."""
    found = _with_token(ctx, found_id, request.args.get("token", ""))
    car = car_or_404(ctx, found["car_id"])
    return render_template("accept_invoice.html", found=found, car=car)


@routes.post("/new-invoices/<int:found_id>/accept")
def accept_invoice(ctx, found_id):
    found = _with_token(ctx, found_id, request.form.get("token", ""))
    done = import_found(ctx, found)
    if done.why:        # for the others the import page says it itself: the storage's trouble, or that it has gone
        return _review(found, done.why if done.why in NOT_ACCEPTED else None)
    return finish(ctx, found["kind"], found["car_id"], done.sub, done.saver, 0, 0)


def _file(ctx, store, found, folder):
    """The found invoice as the folder lists it now, or None when it has been imported, skipped or taken away."""
    with ctx.connect() as conn:
        if db.known_invoices(conn, [found["ref"]]) or found["ref"] in db.skipped_import_urls(conn, found["car_id"]):
            return None
    listed = store.pdfs(folder["folder_id"])
    with ctx.connect() as conn:
        files = declfolder.not_declarations(conn, store.kind, folder, listed)
    return next((f for f in files if f["web_url"] == found["ref"]), None)


def _accepted_row(row, found, car, categories):
    """The row read from the file, with what the notice said put in it. -> (row, None) or (None, why not)."""
    if row["lease"] or row["skip"]:
        return None, "not_invoice"
    if row["duplicates"]:
        return None, "duplicate"
    category = next((c for c in categories if c["name"] == found["category"]), None)
    if category is None:                                 # gone since it was found
        return None, "missing"
    if not db.applies(category["applies_to"], car["kind"]):
        return None, "wrong_car"
    row.update(include=True, attach="", car_fill=False, rename=False, date=found["occurred_on"].isoformat(),
               category_id=str(category["id"]), vendor=found["vendor"] or "", amount=f"{found['amount']:.2f}")
    return row, None


def _not_imported(why):
    return SimpleNamespace(why=why)


def import_found(ctx, found):
    """Import a found invoice as its notice said. Needs no request: the Accept page and noticeaccept share it.
    -> a namespace: `why` it wasn't imported (None when it was), and then the `sub` and `saver` of the save."""
    if None in (found["occurred_on"], found["category"], found["amount"]):
        return _not_imported("missing")
    try:
        return _import(ctx, found)
    except (storage.StorageError, onedrive.NotConnected) as exc:
        ctx.log.warning("new invoice %d not imported: %s", found["id"], exc)
        return _not_imported("storage")


def _import(ctx, found):
    kind, car_id = found["kind"], found["car_id"]
    store = or_404(store_for(ctx, kind))
    car = car_or_404(ctx, car_id)
    imp = import_context(ctx, car_id, kind)
    if not imp["folder"] or not imp["connected"]:
        return _not_imported("storage")
    f = _file(ctx, store, found, imp["folder"])
    if f is None:
        return _not_imported("gone")
    read = read_file(ctx, store, car, imp, 0, file_entry(f))
    if read is None:
        return _not_imported("gone")
    row, why = _accepted_row(read, found, car, imp["categories"])
    if why:
        return _not_imported(why)
    look = lookups(ctx, car_id)
    values, problem = new_expense(ctx, row, 0, car, car_id, store.ref_field, look)
    if problem:
        return _not_imported("wheels" if "which wheels" in problem else "invalid")
    sub = SimpleNamespace(ref_field=store.ref_field, chosen=[(row, values)], attaches=[], attachments={})
    saver = save_import(ctx, kind, store, car, car_id, sub, look)
    if not saver.imported:
        return _not_imported("gone")        # imported by another request in the meantime
    ctx.log.info("new invoice %d accepted from its notice", found["id"])
    return SimpleNamespace(why=None, sub=sub, saver=saver)
