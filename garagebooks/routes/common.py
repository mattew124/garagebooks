"""Small helpers more than one area uses."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from flask import abort

from .. import claims as claim_lib, db, validation


def today_here(ctx):
    return datetime.now(ZoneInfo(ctx.tz)).date()


def local_day(ctx, row):
    return row["occurred_at"].astimezone(ZoneInfo(ctx.tz)).date()


def claim_open_ids(ctx, conn, rows):
    """Ids of the listed expenses that can be claimed now (none when claiming is off)."""
    if ctx.connector is None:
        return set()
    spans = db.lease_spans(conn)
    return {r["id"] for r in rows
            if claim_lib.claimable(r["budget_pool"], r["amount"], claim_lib.covered(spans, r["car_id"], local_day(ctx, r)),
                                   r["claim_provider_id"] is not None or r["provider_matched"])}


def claim_summary(ctx, conn, row):
    """What the edit page says about claiming this expense: the claim recorded, or whether it can be claimed."""
    if ctx.connector is None:
        return None
    return {"claim": row if row["claim_provider_id"] else None,
            "open": row["id"] in claim_open_ids(ctx, conn, [row])}


def or_404(found):
    """`found` (a row, or whether a change reached one), or a 404 when there is nothing."""
    if not found:
        abort(404)
    return found


def car_or_404(ctx, car_id):
    with ctx.connect() as conn:
        return or_404(next((c for c in db.cars(conn) if c["id"] == car_id), None))


def name_example(values):
    """What an uploaded file would be called under the saved (or just-typed, if valid) settings."""
    try:
        date_pattern = validation.parse_date_pattern(values.get("invoice_date_format"))
        template = validation.parse_name_format(values.get("invoice_name_format"))
    except ValueError:
        date_pattern = template = None
    return validation.invoice_filename(datetime(2026, 11, 7, 12, 0), "Tyres", "Tyre Shop", date_pattern, template,
                                       car="Model Y", amount=Decimal("1234.50"))
