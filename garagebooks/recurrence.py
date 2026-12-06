"""The date and odometer arithmetic of a repeating reminder: pure, shared by the form's checks, the reminders
that follow a resolved one and the standard ones offered for a serviced item."""

import calendar
from datetime import date


def add_months(start, months):
    """Calendar months later, clamped to the end of a shorter month (31 Jan + 1 month = 28 Feb)."""
    index = start.year * 12 + (start.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def first_due(every_months, every_km, last_date, last_km, today, current_km):
    """-> (due date, due odometer) of a reminder that repeats, counted from when it was last done: `last_date`
    (else today) and `last_km` (else the odometer now, `current_km`). Each is None where there is no frequency for it,
    or, for the odometer, nothing to count from."""
    due_date = add_months(last_date or today, every_months) if every_months else None
    base = last_km if last_km is not None else current_km
    due_km = round(float(base) + float(every_km), 1) if every_km and base is not None else None
    return due_date, due_km
