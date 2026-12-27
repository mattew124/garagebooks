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
    return claim_lib.ready_ids(rows, db.lease_spans(conn), db.per_km_spans(conn), ZoneInfo(ctx.tz))


OFFER_MAX = 40       # expenses one offer can name: it rides in the address


def offer_args(ctx, ids):
    """The address arguments that make the list offer to claim these new expenses (none when claiming is off)."""
    ids = list(ids)[:OFFER_MAX]
    return {"offer": ",".join(str(i) for i in ids)} if ids and ctx.connector is not None else {}


def claim_offer(ctx, conn, raw):
    """The expenses a list's `offer` argument names that can be claimed now, newest first: what was just saved.
    Anything in it that isn't an id, or isn't found, or has been claimed, is left out."""
    if ctx.connector is None or not raw:
        return []
    ids = [int(x) for x in raw.split(",")[:OFFER_MAX] if x.isdigit() and int(x) < 2 ** 31]
    rows = db.expenses_by_id(conn, ids) if ids else []
    ready = claim_open_ids(ctx, conn, rows)
    return [r for r in rows if r["id"] in ready]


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
