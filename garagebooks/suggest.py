"""Addresses suggested while a Location is typed, from Photon (OpenStreetMap data, built for search-as-you-type:
Nominatim, which geocode.py uses, forbids that).

Only the text of the Location box is sent (with a box around Australia for an Australian time zone), through the
app, so Photon sees the server and not the browser. ADDRESS_LOOKUP=0 switches it off."""

import json
import logging
import urllib.parse
import urllib.request
from decimal import Decimal

from . import validation

SEARCH_URL = "https://photon.komoot.io/api/"
TIMEOUT_SECONDS = 4
LIMIT = 6
MIN_CHARS = 4
MAX_CHARS = 300
MAX_LABEL = 200
MAX_BYTES = 256 * 1024
KEPT = 500                                # answers kept, so a retyped address isn't asked for again
AUSTRALIA = "112,-44,154,-10"
STATES = {"Queensland": "QLD", "New South Wales": "NSW", "Victoria": "VIC", "South Australia": "SA",
          "Western Australia": "WA", "Tasmania": "TAS", "Northern Territory": "NT",
          "Australian Capital Territory": "ACT"}

log = logging.getLogger("garagebooks.suggest")


def _get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:  # nosec B310 - fixed https address
        return resp.read(MAX_BYTES)


class Suggester:
    def __init__(self, version, enabled=True, tz="", fetch=None):
        self.enabled = enabled
        self._agent = f"garagebooks/{version or 'dev'}"
        self._box = AUSTRALIA if tz.startswith("Australia/") else None
        self._fetch = fetch
        self._answers = {}

    def suggest(self, text):
        """-> [{"label": the address as it would be typed, "point": "lat, lon"}], best first; [] when there is
        nothing to ask or the lookup failed."""
        text = " ".join((text or "").split())
        if not (self.enabled and MIN_CHARS <= len(text) <= MAX_CHARS):
            return []
        if text in self._answers:
            return self._answers[text]
        params = {"q": text, "limit": str(LIMIT), "lang": "en", **({"bbox": self._box} if self._box else {})}
        try:
            body = (self._fetch or _get)(f"{SEARCH_URL}?{urllib.parse.urlencode(params)}", {"User-Agent": self._agent})
            features = list(json.loads(body)["features"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.info("address suggestions failed: %s", type(exc).__name__)
            return []
        found = {}
        for feature in features:
            suggestion = _suggestion(feature)
            if suggestion:
                found.setdefault(suggestion["label"], suggestion)
        if len(self._answers) >= KEPT:
            self._answers.clear()
        self._answers[text] = list(found.values())
        return self._answers[text]


def _suggestion(feature):
    try:
        lon, lat = (Decimal(str(c)).quantize(Decimal("0.000001")) for c in feature["geometry"]["coordinates"][:2])
        label = _label(feature["properties"])
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        return None
    if not (label and abs(lat) <= 90 and abs(lon) <= 180):
        return None
    return {"label": label[:MAX_LABEL], "point": f"{lat}, {lon}"}


def _label(found):
    """"12 Example Road, Suburb, QLD 4000": the form the station lookup reads. A place with no street number keeps
    its name; an address abroad ends with its country."""
    text = {key: " ".join(str(value).split()) for key, value in found.items() if isinstance(value, str)}
    name, street, number = text.get("name", ""), text.get("street", ""), text.get("housenumber", "")
    first = [f"{number} {street}"] if number and street else [name, street]
    suburb = text.get("district") or text.get("locality") or text.get("city") or ""
    australian = text.get("countrycode") == "AU"
    state = STATES.get(text.get("state"), "") if australian else text.get("state", "")
    end = " ".join(part for part in (state, text.get("postcode", "") if australian else "") if part)
    parts = [*first, suburb, end, "" if australian else text.get("country", "")]
    return ", ".join(dict.fromkeys(part for part in parts if part))


def picked_point(form, field, place):
    """The point of the suggestion picked for the `field` box, when its text is still that suggestion.
    -> (latitude, longitude) or None."""
    if not place or " ".join(form.get(f"{field}_point_for", "").split()) != " ".join(place.split()):
        return None
    try:
        _, latitude, longitude = validation.parse_place(form.get(f"{field}_point"))
    except ValueError:
        return None
    return None if latitude is None else (latitude, longitude)
