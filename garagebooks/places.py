"""Finding the map points of expenses whose Location was saved without one (an import, or a lookup that failed then).

Done in the background, a few at a time, so no page waits on OpenStreetMap (which asks for no more than a request a
second). A place that OpenStreetMap doesn't know is not asked about again until the app restarts."""

import logging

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
