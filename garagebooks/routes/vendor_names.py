"""Settings, Vendor names: the names that are one business (Woolworths Caltex, EG Club and Ampol)."""

from flask import redirect, render_template, request, url_for

from .. import db
from ..constants import MESSAGES
from .registry import Routes

routes = Routes()
MAX_NAME = 100


def register(app, ctx):
    routes.install(app, ctx)


def groups(rows):
    """[(the name they stand for, [(alias as written, built in?)])], by the name."""
    by_vendor = {}
    for row in rows:
        by_vendor.setdefault(row["vendor"], []).append((row["alias"], row["builtin"]))
    return sorted(by_vendor.items(), key=lambda item: item[0].lower())


def render_names(ctx, errors=None, sent=None):
    with ctx.connect() as conn:
        rows = db.vendor_aliases(conn)
    return render_template("settings_vendors.html", groups=groups(rows), errors=errors or {}, sent=sent or {},
                           message=MESSAGES.get(request.args.get("msg", ""))), (400 if errors else 200)


@routes.get("/settings/vendors")
def vendor_names_page(ctx):
    return render_names(ctx)


@routes.post("/settings/vendors/add")
def vendor_name_add(ctx):
    """Save a name for a business. Only its own table is written."""
    sent = {"alias": request.form.get("alias", ""), "vendor": request.form.get("vendor", "")}
    alias, vendor = (" ".join(sent[k].split()) for k in ("alias", "vendor"))
    errors = {}
    if not alias or not vendor:
        errors["alias"] = "Give both the name and the business it is."
    elif len(alias) > MAX_NAME or len(vendor) > MAX_NAME:
        errors["alias"] = f"A name is at most {MAX_NAME} characters: that one is too long."
    if not errors:
        with ctx.connect() as conn:
            known = {row["alias"] for row in db.vendor_aliases(conn)}
        if alias.lower() == vendor.lower() and alias.lower() not in known:
            errors["alias"] = "That name and the business are the same already."
    if errors:
        return render_names(ctx, errors, sent)
    with ctx.connect() as conn:
        db.save_vendor_alias(conn, alias.lower(), vendor)
    ctx.log.info("vendor name saved")
    return redirect(url_for("vendor_names_page", msg="vendor_name_saved"), 303)


@routes.post("/settings/vendors/delete")
def vendor_name_delete(ctx):
    with ctx.connect() as conn:
        db.delete_vendor_alias(conn, request.form.get("alias", ""))
    return redirect(url_for("vendor_names_page", msg="learned_deleted"), 303)
