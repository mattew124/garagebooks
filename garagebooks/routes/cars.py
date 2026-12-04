"""The cars page: add, edit, record a sale, delete."""

from datetime import datetime
from zoneinfo import ZoneInfo

from flask import (redirect, render_template, request,
                   url_for)

from .. import db, sources, validation
from ..constants import MESSAGES
from .registry import Routes
from .common import car_or_404

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def render_cars(ctx, errors=None, values=None, status=200):
    now = datetime.now(ZoneInfo(ctx.tz))
    with ctx.connect() as conn:
        state = ctx.teslamate(conn)
        cars = db.car_details(conn)
        for car in cars:
            car["odometer"] = sources.odometer_at(conn, state, car["id"], min(car["sold_at"] or now, now))
    return render_template("cars.html", cars=cars, kinds=db.CAR_KINDS, teslamate=state, errors=errors or {},
                           values=values or {}, today=now.date().isoformat(),
                           message=MESSAGES.get(request.args.get("msg", ""))), status


@routes.get("/cars")
def cars_page(ctx):
    return render_cars(ctx)


def parse_car(ctx):
    """The car's own details and, when a price is entered, its purchase. -> (values, purchase, errors)."""
    values, errors = validation.parse_car_form(request.form, db.CAR_KINDS)
    purchase, more = validation.parse_purchase(request.form, ctx.tz, datetime.now(ZoneInfo(ctx.tz)))
    return values, purchase, {**errors, **more}


def save_purchase(conn, car_id, purchase):
    """-> an error for the price box, or None. Nothing entered leaves the purchase as it is."""
    if purchase is None:
        return None
    outcome = db.set_purchase(conn, car_id, purchase)
    if outcome == "several":
        return "This car has more than one purchase expense, so the total can't be changed here: edit them in the expense list."
    if outcome == "no_category":
        return "There is no purchase category to record it in."
    return None


@routes.post("/cars")
def car_add(ctx):
    values, purchase, errors = parse_car(ctx)
    if errors:
        return render_cars(ctx, {"new": errors}, {"new": request.form}, 400)
    with ctx.connect() as conn:
        car_id = db.add_car(conn, values)
        save_purchase(conn, car_id, purchase)
    ctx.refresh_dashboard()
    ctx.log.info("car %s added by hand", car_id)
    return redirect(url_for("cars_page", msg="car_added"), 303)


@routes.post("/cars/<int:car_id>")
def car_update(ctx, car_id):
    car_or_404(ctx, car_id)
    values, purchase, errors = parse_car(ctx)
    if not errors:
        try:
            with ctx.connect() as conn:
                db.update_car(conn, car_id, values)
                problem = save_purchase(conn, car_id, purchase)
                if problem:
                    raise ValueError(problem)       # nothing is saved: the car's details wait with the price
        except ValueError as exc:
            errors["purchase_price"] = str(exc)
    if errors:
        return render_cars(ctx, {car_id: errors}, {car_id: request.form}, 400)
    ctx.refresh_dashboard()
    ctx.log.info("car %s updated", car_id)
    return redirect(url_for("cars_page", msg="car_saved"), 303)


@routes.post("/cars/<int:car_id>/sale")
def car_sale(ctx, car_id):
    car = car_or_404(ctx, car_id)
    now = datetime.now(ZoneInfo(ctx.tz))
    if request.form.get("action") == "clear":
        values, errors = {"sold_at": None, "sale_price": None, "sale_km": None}, {}
    else:
        # The final odometer is asked for; a car TeslaMate tracks may leave it to TeslaMate.
        values, errors = validation.parse_sale(request.form, ctx.tz, now,
                                               km_required=car["teslamate_car_id"] is None)
    if errors:
        return render_cars(ctx, {car_id: errors}, {car_id: request.form}, 400)
    with ctx.connect() as conn:
        db.set_sale(conn, car_id, values["sold_at"], values["sale_price"], values["sale_km"])
        first = db.first_expense_at(conn, car_id)
    ctx.refresh_dashboard()
    ctx.log.info("car %s sale %s", car_id, "recorded" if values["sold_at"] else "cleared")
    if values["sold_at"] is None:
        msg = "car_unsold"
    elif first is not None and values["sold_at"] < first:
        msg = "car_sold_early"
    else:
        msg = "car_sold"
    return redirect(url_for("cars_page", msg=msg), 303)


@routes.post("/cars/<int:car_id>/delete")
def car_delete(ctx, car_id):
    car_or_404(ctx, car_id)
    with ctx.connect() as conn:
        deleted = db.delete_car(conn, car_id)
    if not deleted:
        return render_cars(ctx, {car_id: {"delete": "Only a car added by hand that has no expenses can be deleted."}},
                           status=400)
    ctx.log.info("car %s deleted", car_id)
    return redirect(url_for("cars_page", msg="car_deleted"), 303)
