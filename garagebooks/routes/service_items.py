"""Service items: adding and removing them, and the endpoint the form's script uses."""


from flask import (g, jsonify, redirect, request,
                   url_for)

from .. import db, validation
from .registry import Routes
from .common import or_404
from .categories import render_categories_page

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


@routes.context_processor
def service_items_for_templates(ctx):
    """The service items, for the forms that offer them: read once per request, and only if a page asks."""
    def service_items():
        if "service_items" not in g:
            with ctx.connect() as conn:
                g.service_items = db.service_items(conn)
        return g.service_items
    return {"service_items": service_items}


@routes.post("/categories/services")
def service_item_add(ctx):
    try:
        name = validation.parse_service_item_name(request.form.get("name"))
        with ctx.connect() as conn:
            if db.add_service_item(conn, name) is None:
                raise ValueError(f"“{name}” already exists.")
    except ValueError as exc:
        return render_categories_page(ctx, item_error=str(exc), status=400)
    return redirect(url_for("categories", msg="service_added"), 303)


@routes.post("/categories/services/<int:item_id>/delete")
def service_item_delete(ctx, item_id):
    with ctx.connect() as conn:
        or_404(db.delete_service_item(conn, item_id))
    return redirect(url_for("categories", msg="service_deleted"), 303)


@routes.post("/api/service-items")
def api_service_items(ctx):
    """Add a service item from the import page's dialog, so nothing typed there is lost. An item that exists
    (ignoring case) is returned as it is, marked `existing`, so the page just ticks it."""
    body = request.get_json(silent=True)
    raw = body.get("name") if isinstance(body, dict) else None
    try:
        name = validation.parse_service_item_name(raw if isinstance(raw, str) else "")
    except validation.Invalid as exc:
        return jsonify(error=exc.user_message), 400
    with ctx.connect() as conn:
        item = db.add_service_item(conn, name)
        if item is not None:
            return jsonify(id=item["id"], name=item["name"], per_wheel=item["per_wheel"]), 201
        item = db.service_item_named(conn, name)
    return jsonify(id=item["id"], name=item["name"], per_wheel=item["per_wheel"], existing=True)
