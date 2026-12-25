"""Setup fees: the one-off fee for setting an associate lease up. It is your own cost and tax deduction, one invoice can
cover the leases of several cars, and the invoice is kept with it (docs/leases.md "Setup fees")."""

from flask import abort, redirect, render_template, request, url_for

from .. import db, lease, storage, validation
from ..constants import MESSAGES
from .registry import Routes
from .leases import upload_lease_file
from .stores import upload_ready

routes = Routes()

SETUP_FEE_LABEL = "Setup fee"


def register(app, ctx):
    routes.install(app, ctx)


def page(ctx, status=200, values=None, errors=None, open_id=None):
    with ctx.connect() as conn:
        fees = db.setup_fees(conn)
        leases = db.associate_leases(conn)
    by_id = {row["id"]: row for row in leases}
    return render_template("setup_fees.html", fees=fees, invoice_link=lambda fee: invoice_link(ctx, fee), leases=leases, by_id=by_id, values=values or {}, errors=errors or {},
                           open_id=open_id, message=MESSAGES.get(request.args.get("msg", "")),
                           guess=lease.setup_fee_leases, window=lease.SETUP_FEE_WINDOW_DAYS), status


def invoice_link(ctx, fee):
    """Where a fee's invoice opens: its link, or the app's own address for a file in the folder."""
    if fee["invoice_url"]:
        return fee["invoice_url"]
    if fee["invoice_path"] and ctx.local is not None:
        return url_for("local_file", path=fee["invoice_path"])
    return None


def keep_invoice(ctx, fee_id, values, leases_by_id):
    """Save an uploaded invoice PDF in the "Lease" folder of the first linked lease's car that has storage, and keep it with
    the fee. -> an error text, "not_uploaded" when no linked car has storage set up, else None."""
    upload = request.files.get("invoice_file")
    try:
        pdf = validation.parse_invoice_pdf(upload and upload.filename, upload.read() if upload else b"")
    except ValueError as exc:
        return str(exc)
    if pdf is None:
        return None
    cars = {leases_by_id[i]["car_id"]: leases_by_id[i]["car_name"] for i in values["lease_ids"]}
    for car_id, car_name in cars.items():
        if upload_ready(ctx, car_id):
            try:
                store, ref = upload_lease_file(ctx, {"id": car_id, "name": car_name}, values["fee_date"], SETUP_FEE_LABEL, None, pdf)
            except storage.StorageError as exc:
                ctx.log.warning("setup fee invoice upload failed: %s", exc)
                return exc.user_message
            with ctx.connect() as conn:
                db.set_setup_fee_invoice(conn, fee_id, store.ref_field, ref)
            ctx.log.info("setup fee %s: invoice saved to %s (%d bytes)", fee_id, store.name, len(pdf))
            return None
    return "not_uploaded"


def save(ctx, fee_id):
    with ctx.connect() as conn:
        leases = db.associate_leases(conn)
    by_id = {row["id"]: row for row in leases}
    values, errors = validation.parse_setup_fee(request.form, by_id)
    if errors:
        return page(ctx, 400, request.form, errors, open_id=fee_id)
    with ctx.connect() as conn:
        saved = db.save_setup_fee(conn, fee_id, values)
    if saved is None:
        abort(404)
    ctx.log.info("setup fee %s saved, linked to leases %s", saved, values["lease_ids"])
    problem = keep_invoice(ctx, saved, values, by_id)
    ctx.refresh_dashboard()
    if problem and problem != "not_uploaded":
        return page(ctx, 400, request.form, {"invoice_file": problem}, open_id=saved)
    return redirect(url_for("setup_fees_page", msg="setup_fee_saved_not_uploaded" if problem else "setup_fee_saved"), 303)


@routes.get("/setup-fees")
def setup_fees_page(ctx):
    return page(ctx)


@routes.post("/setup-fees")
def setup_fee_create(ctx):
    return save(ctx, None)


@routes.post("/setup-fees/<int:fee_id>")
def setup_fee_update(ctx, fee_id):
    return save(ctx, fee_id)


@routes.post("/setup-fees/<int:fee_id>/delete")
def setup_fee_delete(ctx, fee_id):
    with ctx.connect() as conn:
        deleted = db.delete_setup_fee(conn, fee_id)
    if not deleted:
        abort(404)
    ctx.log.info("setup fee %s deleted", fee_id)
    ctx.refresh_dashboard()
    return redirect(url_for("setup_fees_page", msg="setup_fee_deleted"), 303)
