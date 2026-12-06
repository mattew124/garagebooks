"""Reading a Linkt (toll account) history CSV: the "History" export from the Linkt website.

Pure functions, no database or Flask. One header row, then a row per entry: `Trips` (a toll), `Adjustments` (a fee
or a credit), `Payments` (a top-up, which is money moved and not a cost) and `Account status`. Columns are found by
name. A trip's and a fee's `Amount` is negative when charged; here a cost is positive and a credit negative, as on
an expense. Payments and account changes are counted in `left_out` so the page can say so. The tag number and plate
go in the notes, so a swapped tag can be told apart; neither is logged.
"""

import csv
import io
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal

from .acar import decode, number

MAX_VENDOR = 500
MAX_NOTES = 2000
REQUIRED = ("Start Date", "Type", "Details", "Amount")
COSTS = {"Trips": "trip", "Adjustments": "fee"}      # the Type values that are costs, and what each is
OWN_VENDOR = "Linkt"
# The category toll costs belong in, by the names a person is likely to have used.
CATEGORY = "Tolls"
CATEGORY_NAMES = ("tolls", "toll", "road tolls", "road toll")


class NotAnExport(ValueError):
    """The file isn't a Linkt history. The message is for the person."""


@dataclass
class Record:
    kind: str                   # "trip" or "fee" (an adjustment: a surcharge, or a credit)
    date: date
    time: time
    amount: Decimal             # positive for a charge, negative for a credit
    vendor: str                 # the toll road, or Linkt for its own fees
    label: str                  # the gantry or trip, or the adjustment's name
    notes: str = ""


@dataclass
class Export:
    records: list
    left_out: Counter


def category_name(names):
    """The name in `names` that is the Tolls category, or None."""
    by_name = {n.strip().lower(): n for n in names}
    return next((by_name[n] for n in CATEGORY_NAMES if n in by_name), None)


def owner(day, owned):
    """The car that was the person's on `day`. `owned` is [(car id, first day or None, last day or None)]: the day it
    was bought and the day it was sold, either unknown (open). The car you bought most recently is the one in use, as
    an old car is sold when its replacement arrives; None when no car was owned that day."""
    held = [(start or date.min, -car_id, car_id) for car_id, start, end in owned
            if (start is None or start <= day) and (end is None or day <= end)]
    return max(held)[2] if held else None


def _when(raw):
    """'18/03/2026 17:05' (day first) -> (date, time); ValueError when it isn't one."""
    parsed = datetime.strptime((raw or "").strip(), "%d/%m/%Y %H:%M")
    return parsed.date(), parsed.time()


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _notes(kind, label, row):
    """What the row's notes say: Linkt's own words, when a trip ended if later, and the tag or plate."""
    notes = [f"Linkt {'toll' if kind == 'trip' else 'fee'}: {label}"]
    try:
        started, ended = _when(row["Start Date"]), _when(row["End Date"])
    except ValueError:
        started = ended = None
    if started and ended and ended != started:
        notes.append(f"ended {ended[1].strftime('%H:%M')}" + ("" if ended[0] == started[0] else f" on {ended[0].strftime('%d/%m/%Y')}"))
    if row["Tag number"]:
        notes.append(f"tag {row['Tag number']}")
    if row["LPN"]:
        notes.append(f"plate {row['LPN']}")
    return ". ".join(notes)


def _record(kind, when, amount, row):
    """A trip or a fee row as a Record: a trip's `Details` is 'Road  (spaces or a tab)  gantry or trip'."""
    parts = [p.strip() for p in re.split(r"\s{2,}|\t", row["Details"].strip()) if p.strip()]
    road, label = (parts[0], " ".join(parts[1:])) if len(parts) > 1 else ("", parts[0] if parts else "")
    return Record(kind, *when, -amount, _clip(road if kind == "trip" and road else OWN_VENDOR, MAX_VENDOR), label,
                  _clip(_notes(kind, label, row), MAX_NOTES))


def parse(data):
    """Read a history. Raises NotAnExport when it isn't one. A row with no readable date or amount is counted in
    `left_out` under "unreadable", and a type that isn't a cost (Payments, Account status) under its own name."""
    rows = csv.DictReader(io.StringIO(decode(data)))
    if not rows.fieldnames or any(name not in rows.fieldnames for name in REQUIRED):
        raise NotAnExport("That doesn't look like a Linkt history. Use the CSV from History on the Linkt website "
                          "(it has Start Date, Type, Details and Amount columns).")
    records, left_out = [], Counter()
    for raw in rows:
        row = {k: (v or "").strip() for k, v in raw.items() if k}
        row.setdefault("End Date", "")
        row.setdefault("Tag number", "")
        row.setdefault("LPN", "")
        kind = COSTS.get(row["Type"])
        if kind is None:
            left_out[row["Type"] or "unreadable"] += 1
            continue
        amount = number(row["Amount"])
        try:
            when = _when(row["Start Date"])
        except ValueError:
            when = None
        if when is None or amount is None:
            left_out["unreadable"] += 1
            continue
        records.append(_record(kind, when, amount, row))
    return Export(records, left_out)
