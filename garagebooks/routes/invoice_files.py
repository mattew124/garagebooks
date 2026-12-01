"""The invoice folder on the server: serving an expense's invoice and its extra documents."""


from flask import (abort, redirect, render_template, request,
                   send_file, url_for)

from .. import db, storage
from .registry import Routes
from .expenses import list_view, load_or_404

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def send_invoice(ctx, ref):
    """A PDF from the invoice folder, shown in the browser's own viewer (?download=1 saves it
    instead). The folder is behind the same forward-auth as every other page."""
    if ctx.local is None:
        abort(404)
    try:
        path = ctx.local.file(ref)
    except storage.StorageError as exc:
        ctx.log.warning("invoice not served: %s", exc)
        return render_template("error.html", title="Invoice not found", text=exc.user_message), 404
    resp = send_file(path, mimetype="application/pdf", download_name=path.name,
                     as_attachment=bool(request.args.get("download")))
    resp.headers["Cache-Control"] = "private, no-cache"   # the browser may keep it, but asks each time
    return resp


@routes.get("/invoice/<int:expense_id>")
def invoice(ctx, expense_id):
    """The expense's stored invoice: what the list and the Grafana dashboard link to."""
    with ctx.connect() as conn:
        row = load_or_404(conn, expense_id)
    if not row["invoice_path"]:
        abort(404)
    return send_invoice(ctx, row["invoice_path"])


@routes.get("/document/<int:document_id>")
def document(ctx, document_id):
    """A PDF merged into an expense on the import page: from the invoice folder, or the stored link."""
    with ctx.connect() as conn:
        doc = db.get_document(conn, document_id)
    if doc is None:
        abort(404)
    if doc["invoice_path"]:
        return send_invoice(ctx, doc["invoice_path"])
    return redirect(doc["invoice_url"], 302)        # https only: the table refuses anything else


@routes.post("/<int:expense_id>/documents/<int:document_id>/remove")
def document_remove(ctx, expense_id, document_id):
    """Forget an attached document (the file stays where it is, and is offered for import again)."""
    with ctx.connect() as conn:
        if not db.delete_document(conn, expense_id, document_id):
            abort(404)
    ctx.log.info("document %s removed from expense %s", document_id, expense_id)
    return redirect(url_for("edit", expense_id=expense_id, **list_view(ctx)), 303)


@routes.get("/local/file")
def local_file(ctx):
    """A PDF in the folder that has no expense yet (the import page links to these)."""
    return send_invoice(ctx, request.args.get("path", ""))
