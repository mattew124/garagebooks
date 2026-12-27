"""The FBT year report for a leased car."""

from datetime import datetime, time as dtime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import abort, render_template, request

from .. import db, lease, sources, tax
from .registry import Routes
from .common import car_or_404, today_here
from .leases import km_pace_for, km_pace_year

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def home_charging(ctx, conn, car, leases, year, today):
    """The home charging reimbursement of an FBT year, for an electric car on a lease that has it ticked:
    None when there is nothing to work out, else {"km", "rate", "result"}. The distance is the odometer at the
    end of the days the car was held in the year (or now, if earlier) less the odometer at their start,
    from sources.odometer_at() only: km is None when either reading isn't known, and then there is no result.
    `rate` is (the FBT year whose cents per km it is, cents per km), or None before the first year with one.
    The tax saved is at the marginal rate of each income year the days fall in, weighted by days."""
    if car["kind"] != "BEV":
        return None
    spans = lease.reimbursed_spans([row for row, _ in leases], year, today)
    if not spans:
        return None
    zone, state, now = ZoneInfo(ctx.tz), ctx.teslamate(conn), datetime.now(ZoneInfo(ctx.tz))
    km = Decimal(0)
    for first, last in spans:
        begin = datetime.combine(first, dtime.min, zone)
        end = min(datetime.combine(last + timedelta(days=1), dtime.min, zone), now)
        at_start, at_end = (sources.odometer_at(conn, state, car["id"], when) for when in (begin, end))
        if at_start is None or at_end is None:
            km = None
            break
        km += (Decimal(str(at_end.km)) - Decimal(str(at_start.km))).quantize(Decimal("0.1"))
    ev = lease.ev_rate(db.ev_charging_rates(conn), year)
    positions = db.tax_positions(conn, "employee", {tax.income_year(d) for span in spans for d in span})
    rate = lease.rate_over_days(spans, lambda y: positions[y] and positions[y]["marginal_rate"])
    return {"km": km, "rate": ev, "result": lease.charging_reimbursement(km, ev and ev[1], rate)}


def per_km_pool(ctx, conn, car, leases, year, today):
    """What lease.fbt_report needs for a year with a lease claimed by the kilometre, or None for any other year."""
    reimbursement = home_charging(ctx, conn, car, leases, year, today)
    if reimbursement is None:
        return None
    personal = {}
    for row in db.after_tax_facts(conn, ctx.tz, car_id=car["id"], year=year):
        if row["per_km"]:
            personal[row["category"]] = personal.get(row["category"], Decimal(0)) + row["amount"]
    zone, inside = ZoneInfo(ctx.tz), None
    for first, last in lease.reimbursed_spans([row for row, _ in leases], year, today):
        answer = sources.charging_cost(conn, ctx.teslamate(conn), car["id"], datetime.combine(first, dtime.min, zone),
                                       datetime.combine(last + timedelta(days=1), dtime.min, zone), include_manual=False)
        if answer is None:
            continue
        if inside is None or answer.value is None:
            inside = answer
        elif inside.value is not None:
            inside = sources.Answer(inside.value + answer.value, "")
    km, rate = reimbursement["km"], reimbursement["rate"]
    worked = lease.charging_reimbursement(km, rate and rate[1], 0)      # the amount itself needs no tax bracket
    reason = "" if worked else ("the distance driven isn't known" if km is None else "there is no cents-per-km rate for the year")
    return {"amount": worked and worked["amount"], "reason": reason, "personal": personal, "charging": inside}


def fbt_after_tax(ctx, conn, car, leases, report, year, today, budgets_on):
    """The report's "After tax" part: each line the report has with its invoice total and what it costs after
    tax, TeslaMate's charging (paid personally), the reimbursement, and the year's after-tax cost. With no
    tax bracket chosen there are no figures. A total that depends on something unknown is None, never a number
    standing in for it. Purchases are left out, as in the running costs."""
    if not db.any_tax_choice(conn):
        return {"rate_set": False}
    rows = [r for r in db.after_tax_facts(conn, ctx.tz, car_id=car["id"], year=year) if r["kind"] != "purchase"]
    if budgets_on:
        names = {**lease.POOLS, lease.NO_POOL: "Not in a pool"}
        found = lease.after_tax_lines(rows, lambda r: r["budget_pool"] or lease.NO_POOL)
        order = [k for k in names if k in found]
    else:
        names = {}
        found = lease.after_tax_lines(rows, lambda r: r["category"])
        order = sorted(found)
    lines = [{"key": k, "label": names.get(k, k), **found[k]} for k in order]
    invoice = sum((line["invoice"] for line in lines), Decimal(0))
    effective = None if any(line["effective"] is None for line in lines) else sum((line["effective"] for line in lines), Decimal(0))
    charging = report["teslamate_charging"]
    if charging:
        if charging["value"] is None:
            invoice = effective = None
        else:
            invoice = None if invoice is None else invoice + Decimal(charging["value"])
            effective = None if effective is None else effective + Decimal(charging["value"])
    reimbursement = home_charging(ctx, conn, car, leases, year, today)
    total = effective
    if reimbursement is not None:
        total = None if reimbursement["result"] is None or effective is None else effective - reimbursement["result"]["tax_saved"]
    return {"rate_set": True, "lines": lines, "charging": charging, "invoice": invoice, "effective": effective,
            "reimbursement": reimbursement, "total": total}


@routes.get("/cars/<int:car_id>/fbt")
def car_fbt(ctx, car_id):
    car = car_or_404(ctx, car_id)
    today = today_here(ctx)
    try:
        year = int(request.args["year"]) if "year" in request.args else lease.fbt_year(today)
    except ValueError:
        abort(404)
    if not 1990 <= year <= 2200:
        abort(404)
    zone = ZoneInfo(ctx.tz)
    with ctx.connect() as conn:
        rows = db.car_leases(conn, car_id)
        if not rows:
            return render_template("fbt.html", car=car, report=None, today=today)
        budgets_on = db.lease_budgets_on(conn)
        leases = [(row, db.lease_budgets(conn, row["id"]) if budgets_on else []) for row in rows]
        costs = db.fbt_costs(conn, car_id, year, ctx.tz)
        years = lease.fbt_years(rows, db.fbt_years_with_expenses(conn, car_id, ctx.tz))
        # TeslaMate's charging for the year (only its part: what was entered by hand is already in the costs)
        charging = sources.charging_cost(conn, ctx.teslamate(conn), car_id, datetime(year, 4, 1, tzinfo=zone),
                                         datetime(year + 1, 4, 1, tzinfo=zone), include_manual=False)
        per_km = per_km_pool(ctx, conn, car, leases, year, today) if budgets_on else None
        report = lease.fbt_report(leases, costs, charging, year, today, per_km)
        after = fbt_after_tax(ctx, conn, car, leases, report, year, today, budgets_on)
        # An associate lease's household figures for the income years this FBT year runs across (L7).
        associate = [r for r in db.lease_years(conn, car_id) if r["associate"] and r["income_year"] in (year - 1, year)]
        paces = [km_pace_for(ctx, conn, car, row, year, today) for row, _budgets, _figures in report["leases"]]
        pace_year = km_pace_year(paces, [row for row, _b, _f in report["leases"]], year, today)
    earlier, later = [y for y in years if y < year], [y for y in years if y > year]
    return render_template("fbt.html", car=car, report=report, paces=paces, today=today, budgets_on=budgets_on, frequencies={k: v[0] for k, v in lease.FREQUENCIES.items()},
                           previous=earlier[-1] if earlier else None, following=later[0] if later else None,
                           label=lease.fbt_label, after=after, associate=associate, tax_label=tax.year_label, pace_year=pace_year)
