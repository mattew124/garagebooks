"""Fuel types: adding, renaming and removing them on the Categories page."""

from flask import redirect, request, url_for

from .. import db, validation
from .categories import render_categories_page
from .common import or_404
from .registry import Routes

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.post("/categories/fuel-types")
def fuel_type_add(ctx):
    try:
        name = validation.parse_fuel_type_name(request.form.get("name"))
        with ctx.connect() as conn:
            if db.add_fuel_type(conn, name) is None:
                raise ValueError(f"“{name}” already exists.")
    except ValueError as exc:
        return render_categories_page(ctx, fuel_error=str(exc), status=400)
    return redirect(url_for("categories", msg="fuel_type_saved") + "#fuel-types", 303)


@routes.post("/categories/fuel-types/<int:type_id>/rename")
def fuel_type_rename(ctx, type_id):
    try:
        name = validation.parse_fuel_type_name(request.form.get("name"))
        with ctx.connect() as conn:
            or_404(any(t["id"] == type_id for t in db.fuel_types(conn)))
            if not db.rename_fuel_type(conn, type_id, name):
                raise ValueError(f"“{name}” already exists.")
    except ValueError as exc:
        return render_categories_page(ctx, fuel_error=str(exc), status=400)
    return redirect(url_for("categories", msg="fuel_type_saved") + "#fuel-types", 303)


@routes.post("/categories/fuel-types/<int:type_id>/delete")
def fuel_type_delete(ctx, type_id):
    with ctx.connect() as conn:
        or_404(db.delete_fuel_type(conn, type_id))
    return redirect(url_for("categories", msg="fuel_type_deleted") + "#fuel-types", 303)
