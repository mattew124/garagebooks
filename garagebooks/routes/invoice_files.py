"""The invoice folder on the server: serving an expense's invoice and its extra documents."""


import io
from urllib.parse import urlencode

from flask import (abort, redirect, render_template, request,
                   send_file, url_for)

from .. import db, onedrive, storage, validation
from .registry import Routes
from .common import or_404
from .expenses import list_view, load_or_404
from .stores import store_for

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)
    # For the templates: a link to a OneDrive file goes through the app (/invoice/<id>) instead of out to OneDrive.
    app.jinja_env.globals["drive_served"] = lambda web_url: served_from_drive(ctx, web_url)


def wants_viewer():
    """Is this the browser going to the page (a click on a PDF link)? Then it gets the app's own viewer, which draws the
    PDF with pdf.js, so the browser's PDF setting (some download every PDF) doesn't decide. The viewer fetches the
    bytes from the same address (?raw=1), and ?download=1 saves them. A browser that doesn't say it is navigating
    (Sec-Fetch-Dest, which every current one sends) is just sent the PDF."""
    return (request.headers.get("Sec-Fetch-Dest") == "document" and not request.args.get("raw")
            and not request.args.get("download"))


def viewer(ctx, name, expense=None, note=None):
    """The viewer page for the file at this address, titled as the expense's page is (its vendor or category and its
    amount) when it belongs to one, otherwise by the file's name. `note` is added after the date (an attached
    document's name)."""
    heading = (f"{expense['vendor'] or expense['category']} · {ctx.money(expense['amount'])}" if expense else name)
    query = {**request.args.to_dict(), "raw": "1"}
    raw = f"{request.script_root}{request.path}?{urlencode(query)}"
    download = f"{request.script_root}{request.path}?{urlencode({**request.args.to_dict(), 'download': '1'})}"
    return render_template("pdf_viewer.html", heading=heading, expense=expense, note=note, raw=raw, download=download)


def send_invoice(ctx, ref, expense=None, note=None):
    """A PDF from the invoice folder, shown in the browser's own viewer (?download=1 saves it
    instead). The folder is behind the same forward-auth as every other page."""
    or_404(ctx.local)
    try:
        path = ctx.local.file(ref)
    except storage.StorageError as exc:
        ctx.log.warning("invoice not served: %s", exc)
        return render_template("error.html", title="Invoice not found", text=exc.user_message), 404
    if wants_viewer():
        return viewer(ctx, path.name, expense, note)
    resp = send_file(path, mimetype="application/pdf", download_name=path.name,
                     as_attachment=bool(request.args.get("download")))
    resp.headers["Cache-Control"] = "private, no-cache"   # the browser may keep it, but asks each time
    return resp


def served_from_drive(ctx, web_url):
    """Does the app show this address itself? Only a file in the connected OneDrive: the app signs in and
    fetches it, so the person's browser never has to reach (or be signed in to) OneDrive."""
    return ctx.drive is not None and onedrive.is_drive_url(web_url)


def send_drive_invoice(ctx, web_url, expense=None, note=None):
    """A PDF from OneDrive, fetched by the app with its own sign-in and shown in the browser's viewer
    (?download=1 saves it). Only a real PDF is shown inline: anything else is sent as a plain download, so a
    file that isn't what its name says can't run as a page."""
    store = store_for(ctx, "onedrive")
    or_404(store)
    if wants_viewer():           # the viewer fetches the file itself (?raw=1), so an error shows there
        return viewer(ctx, "Invoice", expense, note)
    try:
        name, content = store.fetch(web_url)
    except onedrive.NotFound as exc:
        return render_template("error.html", title="Invoice not found", text=exc.user_message), 404
    except storage.StorageError as exc:
        ctx.log.warning("OneDrive invoice not served: %s", exc.user_message)
        return render_template("error.html", title="Invoice unavailable", text=exc.user_message), 502
    is_pdf = validation.looks_like_pdf(content)
    resp = send_file(io.BytesIO(content), mimetype="application/pdf" if is_pdf else "application/octet-stream",
                     download_name=name, as_attachment=bool(request.args.get("download")) or not is_pdf)
    resp.headers["Cache-Control"] = "private, no-cache"
    return resp


@routes.get("/invoice/<int:expense_id>")
def invoice(ctx, expense_id):
    """The expense's stored invoice, from the invoice folder or OneDrive: what the list and the Grafana
    dashboard link to."""
    with ctx.connect() as conn:
        row = load_or_404(conn, expense_id)
    if row["invoice_path"]:
        return send_invoice(ctx, row["invoice_path"], row)
    if served_from_drive(ctx, row["invoice_url"]):
        return send_drive_invoice(ctx, row["invoice_url"], row)
    return abort(404)


@routes.get("/document/<int:document_id>")
def document(ctx, document_id):
    """A PDF merged into an expense on the import page: from the invoice folder, or the stored link."""
    with ctx.connect() as conn:
        doc = db.get_document(conn, document_id)
        or_404(doc)
        expense = db.get_expense(conn, doc["expense_id"])
    if doc["invoice_path"]:
        return send_invoice(ctx, doc["invoice_path"], expense, doc["name"])
    if served_from_drive(ctx, doc["invoice_url"]):
        return send_drive_invoice(ctx, doc["invoice_url"], expense, doc["name"])
    return redirect(doc["invoice_url"], 302)        # https only: the table refuses anything else


@routes.post("/<int:expense_id>/documents/<int:document_id>/remove")
def document_remove(ctx, expense_id, document_id):
    """Forget an attached document (the file stays where it is, and is offered for import again)."""
    with ctx.connect() as conn:
        or_404(db.delete_document(conn, expense_id, document_id))
    ctx.log.info("document %s removed from expense %s", document_id, expense_id)
    return redirect(url_for("edit", expense_id=expense_id, **list_view(ctx)), 303)


@routes.get("/local/file")
def local_file(ctx):
    """A PDF in the folder that has no expense yet (the import page links to these)."""
    return send_invoice(ctx, request.args.get("path", ""))
