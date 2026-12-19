"""Linking a charging receipt to TeslaMate's charge, so its row has a Charge link like a Tesla invoice's has.

The Tesla invoice sync matches by the minute a session started. Other receipts (AmpCharge, a home charger's) give a
day, so one is linked when TeslaMate has exactly one charge for that car that day not already linked to an expense.
Only garagebooks.expense.teslamate_charge_id is set: the amount stays, and TeslaMate's cost is never written."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from . import db, sources


def link(ctx, conn, expense_id):
    """Link a saved electric-charging expense to its day's TeslaMate charge. -> the charge's id, or None (not charging,
    already linked, or no single charge fits)."""
    e = db.get_expense(conn, expense_id)
    if e is None or e["kind"] != "energy" or e["has_litres"] or e["teslamate_charge_id"]:
        return None
    day = e["occurred_at"].astimezone(ZoneInfo(ctx.tz)).date()
    start = datetime.combine(day, time.min, ZoneInfo(ctx.tz))
    charge = sources.charge_on_day(conn, ctx.teslamate(conn), e["car_id"], start, start + timedelta(days=1))
    if charge is not None:
        db.set_expense_charge(conn, expense_id, charge)
    return charge
