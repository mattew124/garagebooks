"""Finding the map points of expenses whose Location was saved without one (an import, or a lookup that failed then).

Done in the background, a few at a time, so no page waits on OpenStreetMap (which asks for no more than a request a
second). A place that OpenStreetMap doesn't know is not asked about again until the app restarts."""

import logging
from decimal import Decimal

from . import vendors

log = logging.getLogger("garagebooks.places")
BATCH = 25
LOOK_AT = 500


def locate_places(conn, lookup, limit=BATCH):
    """Find the point of up to `limit` places that have none. -> a few words for the Jobs page."""
    waiting = conn.execute("SELECT id, place, vendor, litres FROM garagebooks.expense WHERE place IS NOT NULL AND latitude IS NULL "
                           "ORDER BY id LIMIT %s", (LOOK_AT,)).fetchall()
    located = missing = tried = 0
    for row in waiting:
        if lookup.unfound(row["place"]):
            continue
        if tried >= limit:
            break
        tried += 1
        found = lookup.find_place(row["place"], station=row["vendor"] if row["litres"] is not None else None)
        if not found:
            missing += 1
            continue
        # Only if the place is still what was looked up (it may have been edited meanwhile).
        located += conn.execute("UPDATE garagebooks.expense SET latitude = %s, longitude = %s "
                                "WHERE id = %s AND place = %s AND latitude IS NULL",
                                (found[0], found[1], row["id"], row["place"])).rowcount
    return f"{located} located, {missing} not found" + (f", {len(waiting) - tried} still to do" if len(waiting) > tried else "")


SAME_POINT = Decimal("0.0002")        # about 20 m: a point this near its station is already there


def relocate_stations(conn, lookup, aliases, after_id, limit=BATCH):
    """Move the fill-ups saved with an address to the petrol station itself (they were put on the street's middle,
    which can be a kilometre off), up to `limit` of those after expense `after_id`. A station is looked up under the
    vendor's name, then its business's, then its old names (`aliases`): only an OpenStreetMap petrol station on that
    street counts, so a point with none found is left alone. -> {moved, same, not_found, last_id, more}."""
    rows = conn.execute("SELECT id, place, vendor, latitude, longitude FROM garagebooks.expense WHERE id > %s "
                        "AND place IS NOT NULL AND litres IS NOT NULL AND btrim(coalesce(vendor, '')) <> '' "
                        "ORDER BY id LIMIT %s", (after_id, limit + 1)).fetchall()
    more, rows = len(rows) > limit, rows[:limit]
    done = {"moved": 0, "same": 0, "not_found": 0, "last_id": rows[-1]["id"] if rows else after_id, "more": more}
    for row in rows:
        group = vendors.canonical(row["vendor"], aliases, fuel=True)
        olds = sorted(alias for alias, vendor in aliases.items() if vendor == group)
        names = list(dict.fromkeys([row["vendor"], group, *olds]))[:6]
        point = lookup.find_station(row["place"], names)
        if not point:
            done["not_found"] += 1
        elif None not in (row["latitude"], row["longitude"]) and max(
                abs(point[0] - row["latitude"]), abs(point[1] - row["longitude"])) <= SAME_POINT:
            done["same"] += 1
        else:
            done["moved"] += conn.execute("UPDATE garagebooks.expense SET latitude = %s, longitude = %s "
                                          "WHERE id = %s AND place = %s", (point[0], point[1], row["id"], row["place"])).rowcount
    log.info("stations relocated: %s", done)
    return done
