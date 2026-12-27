"""Choosing the petrol station of the payments a bank statement matched: one choice for each retailer and suburb, from
the stations OpenStreetMap lists in the suburb or a point picked on a map, put on every expense those payments are.

The page lists the retailer and suburb pairs at once and the browser asks for each one's stations in turn
(`statement_station_lookup`): OpenStreetMap allows a request a second, so they arrive as they are found."""

from flask import jsonify, redirect, request, url_for

from .. import db, statement, validation, vendors
from .acar_import import import_page
from .registry import Routes
from .statement_match import MAX_LINES, cross_reference, refused, state_of_places, station_groups

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


MAX_NAME = 100


def read_groups(ctx):
    """The statement the form carried, as its station groups: -> (groups, None), or (None, the page to show instead)."""
    try:
        lines = statement.parse(request.form.get("csv_text", "").encode(), delimiter="\t").lines[:MAX_LINES]
    except statement.NotAStatement:
        return None, refused(ctx, "Choose the CSV file from your bank again.")
    with ctx.connect() as conn:
        _, matched, expenses = cross_reference(ctx, conn, lines)
        aliases = vendors.alias_map(conn)
    return station_groups(lines, matched, aliases, state_of_places(expenses)), None


def stations_page(ctx, groups, error=None):
    """The groups with a choice each. The form's own `point_<n>` (put back after a mistake) is each one's starting point."""
    for n, group in enumerate(groups):
        group["n"], group["point"] = n, request.form.get(f"point_{n}", "")
    return import_page(ctx, "statement_stations.html", groups=groups, csv_text=request.form.get("csv_text", ""),
                       error=error, status=400 if error else 200)


@routes.post("/import/statement/stations")
def statement_stations(ctx):
    groups, refusal = read_groups(ctx)
    return refusal or stations_page(ctx, groups)


@routes.get("/import/statement/stations/lookup")
def statement_station_lookup(ctx):
    """The petrol stations in a suburb, nearest first, those that may be the retailer's first: {"centre", "stations"}."""
    suburb, vendor = (request.args.get(k, "").strip() for k in ("suburb", "vendor"))
    if not suburb or max(len(suburb), len(vendor)) > MAX_NAME:
        return jsonify(error="Give a suburb."), 400
    found = ctx.stations.stations_near(suburb)
    if found is None:
        return jsonify(centre=None, stations=[])
    with ctx.connect() as conn:
        names = [n.lower() for n in vendors.station_names(vendor, vendors.alias_map(conn))]
    stations = [{"name": s["name"], "road": s["road"], "url": s["url"], "point": [float(c) for c in s["point"]],
                 "match": any(n in s["name"].lower() for n in names)} for s in found[1]]
    stations.sort(key=lambda s: not s["match"])             # a stable sort: each kind stays nearest first
    return jsonify(centre=[float(c) for c in found[0]], stations=stations)


@routes.post("/import/statement/stations/apply")
def statement_stations_apply(ctx):
    groups, refusal = read_groups(ctx)
    if refusal:
        return refusal
    chosen, bad = [], False
    for n, group in enumerate(groups):
        raw = request.form.get(f"point_{n}", "").strip()
        if not raw:
            continue
        try:
            _, lat, lon = validation.parse_place(raw)
        except ValueError:
            lat = None
        if lat is None:
            bad = True
        else:
            chosen.append((group["ids"], lat, lon))
    if bad:
        return stations_page(ctx, groups, "A choice isn't a point on the map. Pick a station or a spot on the map again.")
    with ctx.connect() as conn:
        located = sum(db.set_points(conn, ids, lat, lon) for ids, lat, lon in chosen)
    return redirect(url_for("index", msg="imported", n=0, located=located, **{"from": "statement"}), 303)
