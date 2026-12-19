"""The Categories page: add a category, and save every category and service item on the page together."""

import psycopg
from flask import (redirect, render_template, request,
                   url_for)

from .. import db, lease, validation
from ..constants import MESSAGES
from .registry import Routes


routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def render_categories_page(ctx, row_errors=None, overlay=None, error=None, item_error=None, fuel_error=None, status=200, message=None):
    """The Categories page. After a refused save, `overlay` holds what was typed ({"c<id>": {field: value}},
    {"s<id>": name}) so it is shown again, and `row_errors` says which row is wrong ({"c<id>": text})."""
    overlay = overlay or {}
    with ctx.connect() as conn:
        cats = [{**c, **overlay.get(f"c{c['id']}", {})} for c in db.categories(conn)]
        service = [{**i, "name": overlay.get(f"s{i['id']}", i["name"]),
                    "applies_to": overlay.get(f"a{i['id']}", i["applies_to"]),
                    "per_wheel": overlay.get(f"w{i['id']}", i["per_wheel"])} for i in db.service_items(conn)]
        budgets_on = db.lease_budgets_on(conn)
        fuel = db.fuel_types(conn)
    return render_template("categories.html", categories=cats, items=service, error=error, item_error=item_error,
                           fuel_types=fuel, fuel_error=fuel_error,
                           row_errors=row_errors or {}, pools=lease.POOLS, budgets_on=budgets_on, applies_to=db.APPLIES_TO,
                           message=message), status


@routes.route("/categories", methods=["GET", "POST"])
def categories(ctx):
    error = None
    if request.method == "POST":
        try:
            name = validation.parse_category_name(request.form.get("name"))
            with ctx.connect() as conn:
                if db.add_category(conn, name) is None:
                    raise ValueError(f"“{name}” already exists.")
            ctx.log.info("category added")
            return redirect(url_for("categories", msg="category"), 303)
        except ValueError as exc:
            error = str(exc)
    return render_categories_page(ctx, error=error, status=400 if error else 200,
                                  message=MESSAGES.get(request.args.get("msg", "")))


def posted_ids(name):
    """The ids a form lists under `name`, once each; anything that isn't a number is ignored."""
    got = []
    for raw in request.form.getlist(name):
        if raw.strip().isdigit() and int(raw) not in got and int(raw) < 2 ** 31:
            got.append(int(raw))
    return got


def _typed_category(form, cid):
    """A category row as the form carries it: only the fields the form has, as typed."""
    typed = {"gst_free": form.get(f"gst_partial_{cid}") == "1", "has_period": form.get(f"has_period_{cid}") == "1",
             "has_litres": form.get(f"has_litres_{cid}") == "1"}
    for field, key in (("upload_folder", "upload_folder"), ("budget_pool", "budget_pool"), ("applies_to", "applies_to")):
        if f"{key}_{cid}" in form:
            typed[field] = form[f"{key}_{cid}"]
    return typed


def _checked_category(typed):
    """The typed fields, checked (ValueError for the one that is wrong) and put in the form the database holds, in place:
    the row is shown again as it was understood, if another row is refused."""
    checked = typed
    if "upload_folder" in checked:
        checked["upload_folder"] = validation.parse_upload_folder(checked["upload_folder"])
    if "budget_pool" in checked:
        checked["budget_pool"] = checked["budget_pool"].strip() or None
        if checked["budget_pool"] is not None and checked["budget_pool"] not in lease.POOLS:
            raise ValueError("Choose one of the pools listed.")
    if checked.get("applies_to", "all") not in db.APPLIES_TO:
        raise ValueError("Choose which cars it applies to from the list.")
    return checked


def _category_changes(form, cats, overlay, errors):
    """-> {category id: {field: new value}} for the rows that changed. What was typed goes in `overlay`, a row's
    mistake in `errors`."""
    changes = {}
    for cid in (i for i in posted_ids("category_id") if i in cats):
        typed = overlay[f"c{cid}"] = _typed_category(form, cid)
        try:
            checked = _checked_category(typed)
        except ValueError as exc:
            errors[f"c{cid}"] = str(exc)
            continue
        changed = {k: v for k, v in checked.items() if cats[cid][k] != v}
        if changed:
            changes[cid] = changed
    return changes


def _item_change(form, iid, item, overlay, errors, changes):
    """Read one service item's row: its new name, wheel flag and cars, into `changes` (names, wheels, applies)."""
    names, wheel_changes, applies_changes = changes
    overlay[f"s{iid}"] = form.get(f"item_name_{iid}", "")
    if f"item_per_wheel_asked_{iid}" in form:
        ticked = form.get(f"item_per_wheel_{iid}") == "1"
        overlay[f"w{iid}"] = ticked
        if ticked != item["per_wheel"]:
            wheel_changes[iid] = ticked
    if f"item_applies_to_{iid}" in form:
        value = overlay[f"a{iid}"] = form[f"item_applies_to_{iid}"]
        if value not in db.APPLIES_TO:
            errors[f"s{iid}"] = "Choose which cars it applies to from the list."
            return
        if value != item["applies_to"]:
            applies_changes[iid] = value
    try:
        names[iid] = validation.parse_service_item_name(form.get(f"item_name_{iid}"))
    except ValueError as exc:
        errors[f"s{iid}"] = str(exc)


def _clashing_names(service, names, errors):
    """Mark in `errors` a service item whose name another has: the one that was edited, not one left alone."""
    taken = {}
    for iid, name in {**{i: n for i, n in service.items() if i not in names}, **names}.items():
        other = taken.setdefault(name.lower(), iid)
        if other != iid:
            later = iid if iid in names else other
            errors.setdefault(f"s{later}", f"“{name}” already exists.")


def _write_changes(ctx, category_changes, renames, applies_changes, wheel_changes):
    """Save the changes together. False, with nothing saved, if a service item's new name is one another request
    saved after it was checked: the unique index on the name is what decides, not the check."""
    try:
        with ctx.connect() as conn:
            for cid, changed in category_changes.items():
                db.update_category(conn, cid, **changed)
            db.rename_service_items(conn, renames)
            db.set_service_items_applies(conn, applies_changes)
            db.set_service_items_per_wheel(conn, wheel_changes)
    except psycopg.errors.UniqueViolation:
        return False
    return True


@routes.post("/categories/save")
def categories_save(ctx):
    """Every category and service item on the page, saved together: each changed row, or nothing if any row
    is wrong. A field the form doesn't carry (the folder box without uploads, the pool without budgets) is
    left alone, and so is a row that is no longer there."""
    form = request.form
    with ctx.connect() as conn:
        cats = {c["id"]: c for c in db.categories(conn)}
        items = {i["id"]: i for i in db.service_items(conn)}
    errors, overlay = {}, {}
    category_changes = _category_changes(form, cats, overlay, errors)
    names, applies_changes, wheel_changes = {}, {}, {}
    for iid in (i for i in posted_ids("item_id") if i in items):
        _item_change(form, iid, items[iid], overlay, errors, (names, wheel_changes, applies_changes))
    current = {i: item["name"] for i, item in items.items()}
    _clashing_names(current, names, errors)
    renames = {i: n for i, n in names.items() if n != current[i] and f"s{i}" not in errors}
    if errors:
        return render_categories_page(ctx, row_errors=errors, overlay=overlay, status=400)
    if not _write_changes(ctx, category_changes, renames, applies_changes, wheel_changes):
        # Another request took a name between the check above and the write: the unique index refused it.
        with ctx.connect() as conn:
            _clashing_names({i["id"]: i["name"] for i in db.service_items(conn)}, names, errors)
        for iid in renames:
            errors.setdefault(f"s{iid}", "That name was just taken: try another.")
        return render_categories_page(ctx, row_errors=errors, overlay=overlay, status=400)
    ctx.log.info("categories saved: %d categories, %d service items changed", len(category_changes),
                 len(set(renames) | set(applies_changes) | set(wheel_changes)))
    return redirect(url_for("categories", msg="categories_saved"), 303)
