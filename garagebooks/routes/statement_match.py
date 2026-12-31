"""Checking a bank statement against the expenses: upload its CSV, see which expense and car each line is, and add
the fill-ups that are missing. Only ticked rows are saved.

The statement isn't kept: the preview sends its lines back with the form, and confirming matches them again, so a
line that has become an expense since (a second press of the button) is left alone."""

import re
from collections import Counter
from datetime import timedelta
from zoneinfo import ZoneInfo

from flask import redirect, request, url_for

from .. import db, linkt, statement, suggest, validation, vendors
from .acar_import import import_page
from .expenses import powertrain_errors
from .linkt_import import ownership
from .registry import Routes

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


MAX_BYTES = 1024 * 1024
MAX_LINES = 2000
GUESS_DAYS = 60                     # a car's fill-up this close says it is the one being filled then
NOTE = "From the bank statement: "
OTHER_REASONS = {"money_in": "Money in", "gift_card": "Gift card: no fill-up of its own", "charging": "Charging",
                 "other": "Not fuel, and no expense of this amount"}


@routes.get("/import/statement")
def statement_page(ctx):
    return import_page(ctx, "statement_upload.html")


def refused(ctx, message):
    return import_page(ctx, "statement_upload.html", error=message, status=400)


def fill_categories(categories):
    """The categories a fill-up can go in, Fuel first."""
    return sorted((c for c in categories if c["has_litres"] and db.applies(c["applies_to"], "ICE")),
                  key=lambda c: c["name"] != "Fuel")


def cross_reference(ctx, conn, lines):
    """What each line is: -> (kinds, {line: expense}, the expenses around the statement's dates)."""
    zone = ZoneInfo(ctx.tz)
    around = timedelta(days=GUESS_DAYS)
    expenses = db.list_expenses(conn, limit=100000, start=lines[0].date - around, end=lines[-1].date + around, tz=ctx.tz)
    for expense in expenses:
        expense["day"] = expense["occurred_at"].astimezone(zone).date()
    aliases = vendors.alias_map(conn)
    kinds = [statement.kind(line, vendors.from_heading(line.description, aliases)) for line in lines]
    return kinds, statement.match(lines, expenses, kinds), expenses


def guess_car(day, cars, owned, expenses):
    """The car a fill-up on `day` was for, as a string, or '': the only one with an engine owned then, else the one
    with a fill-up nearest the date."""
    candidates = [c for c in linkt.owned_on(day, owned) if db.applies("combustion", cars[c]["kind"])]
    if len(candidates) == 1:
        return str(candidates[0])
    near = [(abs((e["day"] - day).days), e["car_id"]) for e in expenses
            if e["has_litres"] and e["car_id"] in candidates]
    days, car_id = min(near, default=(None, None))
    return str(car_id) if days is not None and days <= GUESS_DAYS else ""


def state_of_places(expenses):
    """The state most of the places already saved end with ("QLD"), or ''."""
    states = Counter(m.group(1) for e in expenses if (m := re.search(r"\b(QLD|NSW|VIC|SA|WA|TAS|NT|ACT)(?: \d{4})?$", e["place"] or "")))
    return states.most_common(1)[0][0] if states else ""


def read_line(line, aliases, state):
    """The retailer and the suburb a payment's description gives (the suburb with the state, for a place): ('', '')
    for what it doesn't say."""
    suburb = statement.place_from(line.description, vendors.without_names(line.description, aliases))
    return vendors.from_heading(line.description, aliases) or "", f"{suburb}, {state}" if suburb and state else suburb


def matched_row(n, line, expense, aliases, state):
    """A line that is an expense already, with the vendor and place it could give the expense: only where it has none."""
    brand, place = read_line(line, aliases, state)
    return {"n": n, "line": line, "expense": expense,
            "vendor": brand if not (expense["vendor"] or "").strip() else "",
            "place": place if not (expense["place"] or "").strip() else ""}


def station_groups(lines, matched, aliases, state):
    """The matched payments by retailer and suburb: [{"vendor", "suburb", "ids"}] with the expenses they are, in order.
    A payment that names no retailer or no suburb is in none."""
    groups = {}
    for n, expense in matched.items():
        vendor, place = read_line(lines[n], aliases, state)
        if vendor and place:
            groups.setdefault((vendor, place), []).append(expense["id"])
    return [{"vendor": v, "suburb": p, "ids": ids} for (v, p), ids in sorted(groups.items())]


def missing_row(ctx, n, line, cars, owned, expenses, matched, aliases):
    """A fuel line that is no expense yet, as the preview offers it."""
    name, place = statement.suburb(line.description)
    close = statement.near(line, expenses, matched)
    car_id = guess_car(line.date, cars, owned, expenses)
    return {"n": n, "line": line, "car_id": car_id, "vendor": vendors.canonical(name, aliases, fuel=True),
            "place": place, "near": close, "include": False}


def preview(ctx, lines, unreadable=0, posted=None, errors=None):
    """The cross-reference page. `posted` is the form as sent, to keep its choices when a row was wrong."""
    with ctx.connect() as conn:
        kinds, matched, expenses = cross_reference(ctx, conn, lines)
        cars = {c["id"]: c for c in db.cars(conn)}
        owned, aliases = ownership(ctx, conn), vendors.alias_map(conn)
        categories = fill_categories(db.categories(conn))
    missing, other = [], []
    for n, line in enumerate(lines):
        if n in matched:
            continue
        if kinds[n] != "fuel":
            other.append((line, OTHER_REASONS[kinds[n]]))
            continue
        row = missing_row(ctx, n, line, cars, owned, expenses, matched, aliases)
        if posted is not None:
            row.update(include=bool(posted.get(f"include_{n}")), car_id=posted.get(f"car_id_{n}", ""),
                       vendor=posted.get(f"vendor_{n}", ""))
        missing.append(row)
    state = state_of_places(expenses)
    matches = [matched_row(n, lines[n], matched[n], aliases, state) for n in sorted(matched)]
    if posted is not None:
        for row in matches:
            row.update(vendor=posted.get(f"vendor_{row['n']}", ""), place=posted.get(f"place_{row['n']}", ""))
    for row in matches:
        row["include"] = bool(posted.get(f"include_{row['n']}")) if posted is not None else bool(row["vendor"] or row["place"])
    groups = station_groups(lines, matched, aliases, state)
    ctx.log.debug("statement lines=%d matched=%d missing=%d other=%d", len(lines), len(matched), len(missing), len(other))
    return import_page(ctx, "statement_preview.html", status=400 if errors else 200,
                       matched=matches, missing=missing, other=other,
                       categories=categories, category_id=(posted or {}).get("category_id", ""),
                       unreadable=unreadable, errors=errors or {}, csv_text=statement.carried(lines),
                       stations=len(groups))


@routes.post("/import/statement")
def statement_preview(ctx):
    upload = request.files.get("file")
    data = upload.read(MAX_BYTES + 1) if upload and upload.filename else b""
    if not data:
        return refused(ctx, "Choose the CSV file from your bank.")
    if len(data) > MAX_BYTES:
        return refused(ctx, "That file is too large: download a shorter period.")
    try:
        read = statement.parse(data)
    except statement.NotAStatement as exc:
        return refused(ctx, str(exc))
    if len(read.lines) > MAX_LINES:
        return refused(ctx, f"That has {len(read.lines)} lines, more than one check takes ({MAX_LINES}). "
                            "Download a shorter period and check it in parts.")
    return preview(ctx, read.lines, read.unreadable)


def check_row(ctx, n, line, cars, cats):
    """A ticked row, checked as the Add page would: -> (the expense's values, None) or (None, what is wrong)."""
    car_id = request.form.get(f"car_id_{n}", "")
    _, place = statement.suburb(line.description)
    values, errors = validation.parse_expense_form(
        {"car_id": car_id, "category_id": request.form.get("category_id", ""), "date": line.date.isoformat(),
         "time": "12:00", "amount": f"{line.spent:.2f}", "vendor": request.form.get(f"vendor_{n}", ""),
         "location": place, "notes": NOTE + line.description[:statement.CARRIED_LENGTH]},
        ctx.tz, set(cars), set(cats))
    if not errors:
        errors = powertrain_errors(cars[values["car_id"]]["kind"], values["category_id"], [], cats, [])
    return (None, " ".join(errors.values())) if errors else (values, None)


@routes.post("/import/statement/confirm")
def statement_confirm(ctx):
    try:
        lines = statement.parse(request.form.get("csv_text", "").encode(), delimiter="\t").lines[:MAX_LINES]
    except statement.NotAStatement:
        return refused(ctx, "Choose the CSV file from your bank again.")
    with ctx.connect() as conn:
        kinds, matched, _ = cross_reference(ctx, conn, lines)
        cars = {c["id"]: c for c in db.cars(conn)}
        cats = {c["id"]: c for c in fill_categories(db.categories(conn))}
    new, fills, errors, skipped = [], [], {}, 0
    for n, line in enumerate(lines):
        if not request.form.get(f"include_{n}") or kinds[n] != "fuel":
            continue
        if n in matched and f"car_id_{n}" in request.form:         # a row to add, saved since the preview
            skipped += 1
        elif n in matched:
            try:
                place = validation.parse_place(request.form.get(f"place_{n}"))[0]
                fills.append((matched[n]["id"], request.form.get(f"vendor_{n}", "")[:validation.MAX_TEXT_LEN], place,
                              suggest.picked_point(request.form, f"place_{n}", place)))
            except ValueError as exc:
                errors[n] = str(exc)
        else:
            values, wrong = check_row(ctx, n, line, cars, cats)
            if wrong:
                errors[n] = wrong
            else:
                new.append(values)
    if errors:
        return preview(ctx, lines, posted=request.form, errors=errors)
    with ctx.connect() as conn:
        for values in new:
            db.insert_expense(conn, values)
        for values in new:
            db.mark_missed_fill(conn, values["car_id"], values["occurred_at"])
        filled = sum(db.fill_vendor_and_place(conn, *fill) for fill in fills)
    return redirect(url_for("index", msg="imported", n=len(new), filled=filled, skipped=skipped, **{"from": "statement"}), 303)
