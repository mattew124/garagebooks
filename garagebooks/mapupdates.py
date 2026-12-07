"""New infotainment maps for a car, from its maker's portal. Škoda only so far.

A car is checked only once its owner switches that on (the Reminders page), because the check sends its
VIN to the maker. The portal has no API: its page for a VIN is read, and a map release not seen on that
car before becomes a reminder, so the notifications carry it like any other.
"""

import html
import logging
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass

from . import db, jobs, reminders

PORTAL = "https://updateportal.skoda-auto.com/"
TIMEOUT_SECONDS = 15
MAX_BYTES = 2 * 1024 * 1024
# The makers' codes the portal's own search box accepts. Nothing else is ever sent.
SKODA_VIN = re.compile(r"(TMB|XW8|XWW)[A-HJ-NPR-Z0-9]{14}")

_SYSTEM = re.compile(r"<h2>\s*Update of your system([^<]*)</h2>")
_MAP = re.compile(r'^[^>]*>\s*<h4>([^<]+)</h4>\s*<small>\s*Valid since CW\s*(\d{1,2}/\d{4})\s*</small>')
_SD_CARD = re.compile(r"capacity at least\s*<b>([^<]+)</b>")
_COUNTRIES = re.compile(r"<td[^>]*>\s*<small>([^<]*)</small>")
_DOWNLOAD = re.compile(r"showEula\(event,\s*'([^']*)',\s*'([^']*)'")
# HIGH2_P433_ROW_202545: the system's generation, the version the car shows, the region, and the year and week.
_PACKAGE = re.compile(r"[A-Z0-9]+_(P\d+)_([A-Z0-9]+)_\d{6}")
_SIZE = re.compile(r"(\d+[.,]\d+\s*[GM]B[^<]*?)\s*</div>")
_NOT_FOUND = "Information on this VIN was not found"

log = logging.getLogger("garagebooks.mapupdates")


class MapError(Exception):
    """The portal couldn't be asked or read. `str()` is for the owner and never holds the VIN."""


@dataclass(frozen=True)
class Map:
    """One map as the portal lists it. Anything it doesn't say is ""."""
    name: str
    week: str          # "week/year" it is valid from
    sd_card: str = ""
    countries: str = ""
    package: str = ""
    size: str = ""
    url: str = ""
    version: str = ""
    region: str = ""


@dataclass(frozen=True)
class Found:
    system: str        # the infotainment system, such as Amundsen ("" if the page doesn't say)
    maps: tuple        # of Map


def eligible(vin):
    return bool(SKODA_VIN.fullmatch((vin or "").strip().upper()))


def http(vin):
    """The portal's page for one VIN."""
    request = urllib.request.Request(f"{PORTAL}en-US/Updates/{vin}", headers={"User-Agent": "garagebooks"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310 - fixed https address
            return response.read(MAX_BYTES).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise MapError("The Škoda portal couldn't be reached.") from None


def _map(block):
    """One map's part of the page -> Map, or None if it doesn't start as a map does."""
    head = _MAP.search(block)
    if not head:
        return None
    first = {key: (m.groups() if (m := pattern.search(block)) else ("", "")) for key, pattern in
             (("sd", _SD_CARD), ("countries", _COUNTRIES), ("download", _DOWNLOAD), ("size", _SIZE))}
    text = [html.unescape(v).strip() for v in (head.group(1), head.group(2), first["sd"][0], first["countries"][0],
                                                first["download"][1], first["size"][0], first["download"][0])]
    package = _PACKAGE.fullmatch(text[4])
    return Map(*text, *(package.groups() if package else ()))


def parse(page):
    """-> Found, or None when the portal doesn't know the VIN. Raises MapError for a page of another shape,
    so a redesign is reported and never read as "nothing new"."""
    if _NOT_FOUND in page:
        return None
    system = _SYSTEM.search(page)
    maps = tuple(m for m in map(_map, page.split('class="map-wrapper"')[1:]) if m)
    if not system or not maps:
        raise MapError("The Škoda portal's page has changed, so it couldn't be read.")
    return Found(html.unescape(system.group(1)).strip(), maps)


def _described(m):
    extra = [m.version and f"version {m.version} ({m.region})", f"valid since CW {m.week}", m.size and f"download {m.size}", m.sd_card and f"SD card of at least {m.sd_card}",
             m.package and f"package {m.package}"]
    return f"{m.name}: {', '.join(filter(None, extra))}"


def reminder_for(car_id, found, new, today):
    names = new[0].name + (f" ({new[0].version})" if new[0].version else "") + (f" and {len(new) - 1} more" if len(new) > 1 else "")
    title = f"Map update: {' '.join(filter(None, (found.system, names)))}"
    listed = "\n".join(_described(m) for m in new)
    ending = f"\nCheck the version in the car, then download from the Reminders page or {PORTAL}"
    return {**dict.fromkeys(db.REMINDER_FIELDS), "previous_id": None, "car_id": car_id,
            "title": title if len(title) <= 100 else title[:99] + "…", "due_date": today,
            "lead_days": reminders.DEFAULT_LEAD_DAYS, "lead_km": reminders.DEFAULT_LEAD_KM,
            "notes": listed[:2000 - len(ending)] + ending}


def check_car(conn, car, fetch, today):
    """Ask about one car, keep what was learnt, and add a reminder for maps not seen on it before.
    -> whether one was added. Raises MapError (after keeping it as the car's result)."""
    try:
        found = parse(fetch(car["vin"].strip().upper()))
    except MapError as exc:
        db.note_map_check(conn, car["id"], str(exc), [])
        log.warning("map check of car %s: %s", car["id"], exc)
        raise
    if found is None:
        db.note_map_check(conn, car["id"], "The Škoda portal has no maps for this VIN.", [])
        return False
    keys = {f"{m.name}|{m.week}": m for m in found.maps}
    # Locked, so a check by hand and the job's can't both add the same reminder.
    seen = db.map_seen(conn, car["id"])
    new = [value for key, value in keys.items() if key not in seen]
    if new:
        db.add_reminder(conn, reminder_for(car["id"], found, new, today))
        log.info("map check of car %s: %d new map(s)", car["id"], len(new))
    latest = ", ".join(m.name for m in found.maps)
    db.note_map_check(conn, car["id"], f"Latest: {latest}"[:500], sorted(keys.keys() - seen))
    db.keep_map_details(conn, car["id"], {"system": found.system, "maps": [asdict(m) for m in found.maps]})
    return bool(new)


def run(conn, fetch, today):
    """The weekly job. One car failing doesn't lose another's reminder: it fails only if every car did."""
    cars = [c for c in db.map_cars(conn) if c["map_check"] and eligible(c["vin"])]
    if not cars:
        return "no car is checked"
    added, failed = 0, []
    for car in cars:
        try:
            added += check_car(conn, car, fetch, today)
        except MapError as exc:
            failed.append(str(exc))
    if len(failed) == len(cars):
        raise jobs.JobError(failed[0])
    said = f"{added} reminder{'' if added == 1 else 's'} added" if added else "no new maps"
    return f"{said}; {len(failed)} car(s) couldn't be checked" if failed else said
