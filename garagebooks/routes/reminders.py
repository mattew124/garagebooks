"""Reminders: the page, adding, editing, resolving, and the ones tied to an expense."""

import os
import time
from contextlib import suppress
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import (abort, g, jsonify, redirect, render_template, request,
                   url_for)

from .. import db, jobs, mapcard, mapdownload, mapupdates, notices, notify, reminders, sources, validation
from ..constants import MESSAGES
from .registry import Routes
from .common import or_404, today_here
from .expenses import load_or_404

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


def open_items(ctx, conn, car_id=None):
    """Every open reminder with its status. Worked out when asked, once per request for all cars."""
    if car_id is None and "reminder_items" in g:
        return g.reminder_items
    now = datetime.now(ZoneInfo(ctx.tz))
    items = reminders.due_items(conn, ctx.teslamate(conn), now.date(), now, car_id)
    if car_id is None:
        g.reminder_items = items
    return items


@routes.context_processor
def reminder_badge(ctx):
    """What the header's Reminders link and the list's notice say: how many are overdue or need a look.
    A failure to work it out must not take the page down."""
    try:
        with ctx.connect() as conn:
            overdue, attention = reminders.attention(open_items(ctx, conn))
    except Exception:      # noqa: BLE001 - the page itself will say the database is down
        return {"reminder_attention": None}
    return {"reminder_attention": {"overdue": overdue, "total": attention}}


def reminder_form_context(ctx, conn):
    now = datetime.now(ZoneInfo(ctx.tz))
    cars = db.cars(conn)
    state = ctx.teslamate(conn)
    # Each car's odometer now, so a standard reminder's first due reading can be worked out on the page.
    odometers = {c["id"]: sources.odometer_at(conn, state, c["id"], now) for c in cars}
    return {"cars": cars, "car_groups": reminders.car_groups(cars), "categories": db.categories(conn), "item_choices": db.service_items(conn), "lead_days": reminders.DEFAULT_LEAD_DAYS,
                "lead_km": reminders.DEFAULT_LEAD_KM, "standard": reminders.STANDARD,
                "odometers": {k: v.km for k, v in odometers.items() if v}, "today_iso": now.date().isoformat()}


def render_reminders(ctx, errors=None, values=None, status=200):
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    with ctx.connect() as conn:
        items = open_items(ctx, conn)
        done, total = db.resolved_reminders(conn, reminders.RESOLVED_PAGE, (page - 1) * reminders.RESOLVED_PAGE)
        choices = {i["car_id"]: db.recent_expenses(conn, i["car_id"]) for i in items if i["reminder_id"]}
        earlier = reminders.occurrences(conn, items, ctx.tz)
        form = reminder_form_context(ctx, conn)
        suggested = reminders.suggestions(conn, today_here(ctx), tz=ZoneInfo(ctx.tz))
        map_cars = checkable_cars(conn)
        downloads = db.map_downloads(conn)
    return render_template("reminders.html", items=items, suggested=suggested, resolved=done, page=page,
                           pages=-(-total // reminders.RESOLVED_PAGE) or 1, resolved_total=total, choices=choices, earlier=earlier, grouped=reminders.by_car(items),
                           map_cars=map_cars, downloads=downloads, maps_dir=maps_dir(), card=mapcard.status(maps_dir()) if maps_dir() else {},
                           card_words=mapcard.words, card_helper=bool(maps_dir()) and mapcard.helper_running(maps_dir()),
                           # Not looked at while a download is writing to it: a busy share can be slow to answer.
                           maps_problem=None if any(d["state"] == "running" and not d["stalled"] for d in downloads.values())
                           else mapdownload.folder_problem(maps_dir()),
                           errors=errors or {}, values=values or {}, today=today_here(ctx).isoformat(),
                           message=added_message(), **form), status


def checkable_cars(conn):
    cars = [c for c in db.map_cars(conn) if mapupdates.eligible(c["vin"])]
    for car in cars:
        for m in (car["map_details"] or {}).get("maps", []):
            m["file"] = mapdownload.file_name(m["url"])
    return cars


@routes.post("/reminders/maps/<int:car_id>")
def reminder_map_check(ctx, car_id):
    """Switch a car's map check on (and check at once) or off."""
    on = request.form.get("on") == "1"
    with ctx.connect() as conn:
        car = next((c for c in checkable_cars(conn) if c["id"] == car_id), None)
        or_404(car is not None)
        db.set_map_check(conn, car_id, on)
    if on:
        # A failure is swallowed after being kept as the car's result, which the page shows; the commit still happens.
        with ctx.connect() as conn, suppress(mapupdates.MapError):
            mapupdates.check_car(conn, car, mapupdates.http, today_here(ctx))
    ctx.log.info("map check %s for car %s", "on" if on else "off", car_id)
    return redirect(url_for("reminders_page") + "#map-updates", 303)


def maps_dir():
    return os.environ.get("MAPS_DIR", "").strip()


def download_map(ctx, url, folder, name):
    """The download itself, in its own thread, noting how far it has got every few seconds."""
    last = [0.0]

    def note(state, **kw):
        with ctx.connect() as conn:
            db.note_map_download(conn, name, state, **kw)

    def progress(done, total):
        if done == total or time.monotonic() - last[0] > 3:
            last[0] = time.monotonic()
            note("running", done=done, total=total)

    try:
        mapdownload.download(url, folder, mapdownload.http_range, progress)
    except mapdownload.DownloadError as exc:
        note("failed", message=str(exc))
        return
    except Exception:
        note("failed", message="The download failed: see the log.")
        raise
    note("done")
    ctx.log.info("map %s downloaded", name)
    tell_downloaded(ctx, name)


def tell_downloaded(ctx, name):
    """The notification, with the way to the page that copies it to a card: the copy is started there, behind
    the same sign-in as the rest of the app, when the owner is ready with the card."""
    with ctx.connect() as conn:
        (url, fmt), app_url = db.get_notify(conn), db.get_settings(conn)["app_url"]
        stored = db.get_notify_token(conn)
        off = db.get_notify_off(conn)
    if not url or "map_downloaded" in off:
        return
    link = notices.link_to(app_url, ("Copy to SD card", "/reminders#map-updates"))
    with suppress(jobs.JobError):      # logged by notify; the download is done either way
        ctx.send_notice(url, fmt, "Map downloaded", f"{name} is in the maps folder.", tags=("floppy_disk",), link=link,
                        priority="default", token=notify.open_token(ctx.secret_box, stored), attempts=notify.ATTEMPTS)
        with ctx.connect() as conn:
            db.record_notice(conn, f"map:{name}", f"Map downloaded: {name}")


@routes.get("/reminders/maps/progress")
def reminder_map_progress(ctx):
    """How far a download has got, for the page to show without reloading."""
    with ctx.connect() as conn:
        d = db.map_downloads(conn).get(request.args.get("file", ""))
    or_404(d is not None)
    return jsonify(state="stalled" if d["stalled"] else d["state"],
                   percent=round(100 * d["done_bytes"] / d["total_bytes"]) if d["total_bytes"] else 0)


@routes.get("/reminders/maps/card")
def reminder_map_card_progress():
    got = mapcard.status(maps_dir()) if maps_dir() else {}
    or_404(got and got.get("file") == request.args.get("file"))
    busy = got.get("state") in ("waiting", "copying")
    return jsonify(state="running" if busy else got.get("state"), text=mapcard.words(got))


@routes.post("/reminders/maps/<int:car_id>/card")
def reminder_map_card(ctx, car_id):
    """Ask the host's helper to unzip a downloaded map onto the SD card, once one is in."""
    wanted, folder = request.form.get("file", ""), maps_dir()
    with ctx.connect() as conn:
        car = next((c for c in checkable_cars(conn) if c["id"] == car_id), None)
        offered = {m["file"] for m in ((car or {}).get("map_details") or {}).get("maps", [])}
        done = db.map_downloads(conn).get(wanted, {}).get("state") == "done"
    or_404(wanted in offered and done and mapdownload.folder_problem(folder) is None)
    mapcard.request(folder, wanted)
    ctx.log.info("copy of map %s to a card asked for", wanted)
    return redirect(url_for("reminders_page") + "#map-updates", 303)


@routes.post("/reminders/maps/<int:car_id>/download")
def reminder_map_download(ctx, car_id):
    """Start fetching one of the packages the portal listed for this car. The address is the one kept from
    the portal's page, never one from the request."""
    wanted, folder = request.form.get("file", ""), maps_dir()
    with ctx.connect() as conn:
        car = next((c for c in checkable_cars(conn) if c["id"] == car_id), None)
        offered = ((car or {}).get("map_details") or {}).get("maps", [])
        url = next((m["url"] for m in offered if mapdownload.file_name(m["url"]) == wanted), None)
        or_404(wanted and url)
        started = mapdownload.folder_problem(folder) is None and db.claim_map_download(conn, wanted)
    if started:
        mapdownload.start_thread(lambda: download_map(ctx, url, folder, wanted))
    return redirect(url_for("reminders_page") + "#map-updates", 303)


def chosen_intervals(suggestion, form, today):
    """The suggestion at the intervals typed beside it (the usual ones when the form has none).
    ValueError when they are unusable."""
    pick = f"{suggestion['car_id']}:{suggestion['key']}"
    typed = [form.get(f"every_{unit}:{pick}", str(suggestion[unit] or "")) for unit in ("months", "km")]
    changed = reminders.with_intervals(suggestion, *validation.parse_intervals(*typed), today)
    if changed["due_date"] is None and changed["due_km"] is None:
        raise ValueError("That expense has no odometer reading to count km from: enter months.")
    return changed


@routes.post("/reminders/suggested")
def reminders_add_suggested(ctx):
    """Add the standard reminders ticked on the suggestions list, at the intervals beside each. A pick that is no
    longer offered is skipped; one unusable interval adds none."""
    wanted = set(request.form.getlist("pick"))
    today = today_here(ctx)
    chosen, errors = [], {}
    with ctx.connect() as conn:
        for s in reminders.suggestions(conn, today, tz=ZoneInfo(ctx.tz)):
            pick = f"{s['car_id']}:{s['key']}"
            if pick in wanted:
                try:
                    chosen.append(chosen_intervals(s, request.form, today))
                except ValueError as exc:
                    errors[pick] = str(exc)
        if not errors:
            for s in chosen:
                db.add_reminder(conn, reminders.suggested_reminder(s))
    if errors:
        return render_reminders(ctx, {"suggested": errors}, {"suggested": request.form}, 400)
    ctx.log.info("%d suggested reminder(s) added", len(chosen))
    return redirect(url_for("reminders_page", msg="reminder_added"), 303)


@routes.get("/reminders")
def reminders_page(ctx):
    return render_reminders(ctx)


def parse_reminder(ctx, car_id=None):
    now = datetime.now(ZoneInfo(ctx.tz))
    with ctx.connect() as conn:
        car_ids = {c["id"] for c in db.cars(conn)}
        category_ids = {c["id"] for c in db.categories(conn)}
        item_ids = {i["id"] for i in db.service_items(conn)}
        chosen = car_id if car_id is not None else request.form.get("car_id", type=int)
        reading = sources.odometer_at(conn, ctx.teslamate(conn), chosen, now) if chosen in car_ids else None
    return validation.parse_reminder_form(request.form, car_ids, category_ids, car_id, item_ids,
                                          today=now.date(), current_km=reading.km if reading else None)


def chosen_cars(conn, choice):
    """The unsold cars the add form's choice means: one car's id, a type ("kind:BEV") or "all". -> (cars, grouped)."""
    cars = [c for c in db.cars(conn) if not c["sold_at"]]
    for value, _, members in reminders.car_groups(cars):
        if value == choice:
            return members, True
    return [c for c in cars if str(c["id"]) == choice], False


def already_has(conn, car_id, title, item_id):
    """Whether a car has an open reminder for this: the same title, or the same service item."""
    return any(r["title"].casefold() == title.casefold() or (item_id and r["service_item_id"] == item_id)
               for r in db.stored_open_reminders(conn, car_id))


def without_duplicates(conn, cars, form):
    """-> (cars still to add to, names of those that already have it)."""
    title, item = " ".join(form.get("title", "").split()), form.get("service_item_id", type=int)
    have = {c["id"] for c in cars if title and already_has(conn, c["id"], title, item)}
    return [c for c in cars if c["id"] not in have], [c["name"] for c in cars if c["id"] in have]


def parse_for(ctx, conn, car, grouped):
    """The add form's values for one car. For a group, a last time left empty is that car's own latest expense."""
    now = datetime.now(ZoneInfo(ctx.tz))
    form = request.form.to_dict()
    item_id, category_id = request.form.get("service_item_id", type=int), request.form.get("category_id", type=int)
    if grouped and not (form.get("last_date") or form.get("last_km")):
        last = db.last_done(conn, car["id"], category_id, item_id, tz=ctx.tz)
        if last:
            form["last_date"] = last["resolved_at"].astimezone(ZoneInfo(ctx.tz)).date().isoformat()
            form["last_km"] = "" if last["odometer_km"] is None else str(last["odometer_km"])
    reading = sources.odometer_at(conn, ctx.teslamate(conn), car["id"], now)
    return validation.parse_reminder_form(form, {car["id"]}, {c["id"] for c in db.categories(conn)}, car["id"],
                                          {i["id"] for i in db.service_items(conn)},
                                          today=now.date(), current_km=reading.km if reading else None)


@routes.post("/reminders")
def reminder_add(ctx):
    """Add a reminder to a car, or one each to a group of cars. A group leaves out cars the service item doesn't suit;
    a problem with any car adds none."""
    errors, added, skipped = {}, [], []
    with ctx.connect() as conn:
        cars, grouped = chosen_cars(conn, request.form.get("car_id", ""))
        if grouped:
            item = request.form.get("service_item_id", type=int)
            suits = next((i["applies_to"] for i in db.service_items(conn) if i["id"] == item), "all")
            cars = [c for c in cars if db.applies(suits, c["kind"])]
            cars, skipped = without_duplicates(conn, cars, request.form)
        parsed = []
        for car in cars:
            values, wrong = parse_for(ctx, conn, car, grouped)
            parsed.append(values)
            for field, message in wrong.items():
                errors.setdefault(field, f"{car['name']}: {message}" if grouped else message)
        if not cars:
            errors["car_id"] = ("Every one of those cars already has this reminder." if skipped
                                else "That service item suits none of those cars." if grouped
                                else "Choose the car. A sold one can't be added to.")
        if not errors:
            added = [db.add_reminder(conn, values) for values in parsed]
    if errors:
        return render_reminders(ctx, {"new": errors}, {"new": request.form}, 400)
    ctx.log.info("%d reminder(s) added", len(added))
    return redirect(url_for("reminders_page", msg="reminder_added", skipped=skipped), 303)


def added_message():
    """The page's notice, naming the cars a group add left alone."""
    message = MESSAGES.get(request.args.get("msg", ""))
    skipped = request.args.getlist("skipped")
    return f"{message} Already there, so not added again: {', '.join(skipped)}." if message and skipped else message


def open_reminder_or_404(ctx, reminder_id):
    with ctx.connect() as conn:
        row = db.get_reminder(conn, reminder_id)
    or_404(row is not None and row["resolved_at"] is None)
    return row


def render_reminder_edit(ctx, row, values, errors, status=200):
    with ctx.connect() as conn:
        page = reminder_form_context(ctx, conn)
    car = next(c for c in page["cars"] if c["id"] == row["car_id"])
    return render_template("reminder_edit.html", reminder=row, car=car, values=values, errors=errors, **page), status


@routes.get("/reminders/<int:reminder_id>/edit")
def reminder_edit(ctx, reminder_id):
    row = open_reminder_or_404(ctx, reminder_id)
    values = {k: ("" if v is None else v) for k, v in row.items()}
    return render_reminder_edit(ctx, row, values, {})


@routes.post("/reminders/<int:reminder_id>/edit")
def reminder_update(ctx, reminder_id):
    row = open_reminder_or_404(ctx, reminder_id)
    values, errors = parse_reminder(ctx, row["car_id"])
    if errors:
        return render_reminder_edit(ctx, row, request.form, errors, 400)
    with ctx.connect() as conn:
        or_404(db.update_reminder(conn, reminder_id, values))
    ctx.log.info("reminder %s updated", reminder_id)
    return redirect(url_for("reminders_page", msg="reminder_saved"), 303)


@routes.post("/reminders/<int:reminder_id>/delete")
def reminder_delete(ctx, reminder_id):
    with ctx.connect() as conn:
        or_404(db.delete_reminder(conn, reminder_id))
    ctx.log.info("reminder %s deleted", reminder_id)
    return redirect(url_for("reminders_page", msg="reminder_deleted"), 303)


def resolved_message(results):
    if any(r.next_id for r in results):
        return "reminder_resolved_next"
    notes = sorted({r.next_note for r in results if r.next_note})
    return f"reminder_resolved_{notes[0]}" if notes else "reminder_resolved"


@routes.post("/reminders/<int:reminder_id>/resolve")
def reminder_resolve(ctx, reminder_id):
    row = open_reminder_or_404(ctx, reminder_id)
    now = datetime.now(ZoneInfo(ctx.tz))
    values, errors = validation.parse_resolve_form(request.form, now.date())
    expense = None
    if values["expense_id"] is not None:
        with ctx.connect() as conn:
            expense = db.get_expense(conn, values["expense_id"])
        if expense is None or expense["car_id"] != row["car_id"]:
            errors["expense_id"] = "That expense is not one of this car's."
    if errors:
        return render_reminders(ctx, {reminder_id: errors}, {reminder_id: request.form}, 400)
    moment = None if expense else reminders.resolution_moment(values["date"], ZoneInfo(ctx.tz), now)
    with ctx.connect() as conn:
        result = reminders.resolve(conn, ctx.teslamate(conn), reminder_id, ZoneInfo(ctx.tz), expense, moment, values["km"])
    if result.outcome != "resolved":      # resolved by someone else meanwhile
        abort(404)
    ctx.log.info("reminder %s resolved%s", reminder_id, f", next {result.next_id}" if result.next_id else "")
    return redirect(url_for("reminders_page", msg=resolved_message([result])), 303)


@routes.post("/reminders/<int:reminder_id>/unresolve")
def reminder_unresolve(ctx, reminder_id):
    with ctx.connect() as conn:
        outcome = reminders.unresolve(conn, reminder_id)
    if outcome is None:
        abort(404)
    ctx.log.info("reminder %s reopened", reminder_id)
    return redirect(url_for("reminders_page", msg="reminder_reopened_kept" if outcome[1] else "reminder_reopened"), 303)


def render_expense_reminders(ctx, expense_id, errors=None, status=200):
    with ctx.connect() as conn:
        expense = load_or_404(conn, expense_id)
        open_ones = db.stored_open_reminders(conn, expense["car_id"])
        items = set(db.expense_service_ids(conn, expense_id))
        suggested = [s for s in reminders.suggestions(conn, today_here(ctx), car_id=expense["car_id"], tz=ZoneInfo(ctx.tz))
                     if s["expense_id"] == expense_id]
    return render_template("expense_reminders.html", expense=expense, open_ones=open_ones, errors=errors or {}, suggested=suggested,
                           expense_items=items,
                           message=MESSAGES.get(request.args.get("msg", ""))), status


@routes.get("/<int:expense_id>/reminders")
def expense_reminders(ctx, expense_id):
    return render_expense_reminders(ctx, expense_id)


@routes.post("/<int:expense_id>/reminders")
def expense_reminders_resolve(ctx, expense_id):
    with ctx.connect() as conn:
        expense = load_or_404(conn, expense_id)
        ids = request.form.getlist("reminder_id")
        rows = [db.get_reminder(conn, int(i)) if i.isdigit() and int(i) < 2 ** 31 else None for i in ids]
    if not ids:
        return redirect(url_for("index"), 303)
    if any(r is None or r["car_id"] != expense["car_id"] or r["resolved_at"] is not None for r in rows):
        return render_expense_reminders(ctx, expense_id, {"reminder_id": "Choose from this car's open reminders."}, 400)
    with ctx.connect() as conn:
        results = [reminders.resolve(conn, ctx.teslamate(conn), r["id"], ZoneInfo(ctx.tz), expense) for r in rows]
    ctx.log.info("expense %s resolved %d reminder(s)", expense_id, len(results))
    return redirect(url_for("reminders_page", msg=resolved_message(results)), 303)
