"""The change history page, and what the app has learned from corrections."""

from datetime import datetime
from decimal import Decimal

from flask import (redirect, render_template, request,
                   url_for)

from .. import db, invoices
from ..constants import MESSAGES
from .registry import Routes


routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


history_fields = {
    "expense": (("car_id", "Car"), ("category_id", "Category"), ("occurred_at", "Date and time"), ("service_at", "Service date and time"),
                ("amount", "Amount"), ("odometer_km", "Odometer"), ("wheels", "Wheels"), ("vendor", "Vendor"), ("notes", "Notes"),
                ("invoice_url", "Invoice link"), ("invoice_path", "Invoice file"), ("packaged", "Paid from"),
                ("period_start", "Period start"), ("period_end", "Period end"), ("gst_amount", "GST"),
                ("litres", "Litres"), ("unit_price", "Price per litre"), ("place", "Location"), ("latitude", "Latitude"), ("longitude", "Longitude"), ("full_tank", "Filled the tank"), ("missed_fill", "Missed a fuel-up")),
    "category": (("name", "Name"), ("kind", "Kind"), ("sort_order", "Sort order"),
                 ("upload_folder", "Invoice subfolder"), ("gst_free", "GST only partly applies"), ("has_period", "Has a period"),
                 ("has_litres", "Records litres")),
    "expense_claim": (("provider", "Provider"), ("reference", "Reference"), ("status", "Status"),
                      ("amount", "Amount"), ("gst", "GST"), ("approved_amount", "Approved amount"),
                      ("paid_date", "Paid on")),
}


def history_entries(ctx, entries, car_names, category_names):
    def show(field, value):
        if field == "packaged":
            return {None: "Automatic", True: "The package", False: "Personally"}.get(value, str(value))
        if field in ("gst_free", "full_tank", "missed_fill", "has_litres"):
            return "Yes" if value else "No"
        if value is None or value == "":
            return "—"
        if field == "car_id":
            return car_names.get(value, f"car {value}")
        if field == "category_id":
            return category_names.get(value, f"category {value}")
        if field in ("amount", "gst", "approved_amount", "gst_amount"):
            return ctx.money(Decimal(str(value)))
        if field == "odometer_km":
            return ctx.km(value)
        if field == "occurred_at":
            try:
                return ctx.when(datetime.fromisoformat(value))
            except (TypeError, ValueError):
                return str(value)
        return str(value)

    quiet = {"full_tank": True, "missed_fill": False, "has_litres": False}      # not worth a line when added
    out = []
    for e in entries:
        before, after = e["before_row"] or {}, e["after_row"] or {}
        row = after or before
        fields = history_fields[e["table_name"]]
        if e["operation"] == "update":
            # A row logged before a column existed has no value for it: that is the column's default.
            changed = [(label, show(f, before.get(f, quiet.get(f))), show(f, after.get(f, quiet.get(f))))
                       for f, label in fields if before.get(f, quiet.get(f)) != after.get(f, quiet.get(f))]
        else:
            changed = [(label, None, show(f, row.get(f))) for f, label in fields
                       if row.get(f) not in (None, "") and not (f == "gst_free" and row.get(f) is False)
                       and not (f in quiet and row.get(f) == quiet[f])]
        if e["table_name"] == "expense":
            title = "Expense: " + " · ".join(
                x for x in (category_names.get(row.get("category_id")), car_names.get(row.get("car_id")),
                            row.get("vendor")) if x)
        elif e["table_name"] == "expense_claim":
            title = f"Claim: {row.get('reference') or row.get('provider_id', '')}"
        else:
            title = f"Category: {row.get('name', '')}"
        out.append({"when": e["changed_at"], "actor": e["actor"], "operation": e["operation"],
                    "label": {"insert": "Added", "update": "Edited", "delete": "Deleted"}[e["operation"]],
                    "title": title, "row_id": e["row_id"], "table": e["table_name"], "fields": changed})
    return out


@routes.get("/history")
def history_page(ctx):
    filters = {}
    car = request.args.get("car", type=int)
    if car:
        filters["car"] = car
    if request.args.get("table") in db.HISTORY_TABLES:
        filters["table"] = request.args["table"]
    if request.args.get("operation") in db.HISTORY_OPERATIONS:
        filters["operation"] = request.args["operation"]
    with ctx.connect() as conn:
        entries, page, pages = db.history(conn, car, filters.get("table"), filters.get("operation"),
                                          request.args.get("page", 1, type=int))
        cars = db.cars(conn)
        cats = db.categories(conn)
    shown = history_entries(ctx, entries, {c["id"]: c["name"] for c in cars}, {c["id"]: c["name"] for c in cats})
    return render_template("history.html", entries=shown, cars=cars, filters=filters, page=page, pages=pages,
                           page_link=lambda n: url_for("history_page", **filters, **({"page": n} if n > 1 else {})))


@routes.get("/learned")
def learned_page(ctx):
    with ctx.connect() as conn:
        label_rows, vendor_rows = db.learned_rows(conn)
    return render_template("learned.html", labels=label_rows, vendors=vendor_rows, after=invoices.LEARN_AFTER,
                           message=MESSAGES.get(request.args.get("msg", "")))


@routes.post("/learned/label/delete")
def learned_label_delete(ctx):
    with ctx.connect() as conn:
        db.delete_label(conn, request.form.get("field", ""), request.form.get("label", ""))
    return redirect(url_for("learned_page", msg="learned_deleted"), 303)


@routes.post("/learned/vendor/delete")
def learned_vendor_delete(ctx):
    with ctx.connect() as conn:
        db.delete_vendor(conn, request.form.get("vendor", ""))
    return redirect(url_for("learned_page", msg="learned_deleted"), 303)
