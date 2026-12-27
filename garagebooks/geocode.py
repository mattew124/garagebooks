"""Where is it? An address or place, looked up on OpenStreetMap (Nominatim).

Only an address is sent: what invoices.station_queries read off a fuel receipt (the station's street, suburb, state
and postcode), or what was typed into an expense's Location. Nothing else from the receipt or the installation goes
with it (OpenStreetMap sees the server's address and a User-Agent naming this app and its version). ADDRESS_LOOKUP=0
switches it off. Nominatim's usage policy asks for a named User-Agent, at most a request a second and no repeats:
answers are kept for the process's life.

A receipt's address is only believed when it is on the street that was asked for. A fuel receipt also names its
station: that name is searched for on the street, and only an OpenStreetMap petrol station (amenity=fuel) on that
street is believed, because the street's own point can be a kilometre from the pumps. A failed or refused lookup finds
nothing, and the expense is saved with the place as typed and no point on the map.
"""

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

SEARCH_URL = "https://nominatim.openstreetmap.org/search"
TIMEOUT_SECONDS = 5
PAUSE_SECONDS = 1.0
MAX_QUERIES = 4
STATION_RESULTS = 5          # a station search's answers looked through for a petrol station
NEARBY = Decimal("0.06")      # degrees (about 6 km) each way around a suburb's point, for a station tagged without one
NEARBY_RESULTS = 10
FUEL_LIST = 40               # the petrol stations of a box listed when the vendor's other names are tried
MAX_BYTES = 256 * 1024
_AU_STATE = re.compile(r", (?:QLD|NSW|VIC|SA|WA|TAS|NT|ACT)(?: \d{4})?$")

log = logging.getLogger("garagebooks.geocode")


def _get(url, headers):
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:  # nosec B310 - fixed https address
        return resp.read(MAX_BYTES)


class Lookup:
    def __init__(self, version, enabled=True, fetch=None, pause=PAUSE_SECONDS):
        self.enabled = enabled
        self._agent = f"garagebooks/{version or 'dev'}"
        self._fetch, self._pause = fetch, pause
        self._lock = threading.Lock()
        self._last = float("-inf")
        self._answers = {}
        self._lists = {}

    def find(self, queries, station=None):
        """The first of `queries` ("12 Example Road, Suburb, QLD") OpenStreetMap knows.
        -> {"location": "lat, lon", "query": the one that matched, "exact": the building, not just the street},
        or None. When none is known and the receipt named its `station`, the petrol station of that name on the
        street is searched for instead."""
        if not self.enabled:
            return None
        for query in queries[:MAX_QUERIES]:
            try:
                place = self._ask(query)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                log.info("address lookup failed: %s", exc)
                return None                  # unreachable or unreadable: the others would fare no better
            found = _believe(place, query)
            if found:
                return found
        for query in queries[:MAX_QUERIES] if station else ():
            point = self._station(query, station)
            if point:
                return {"location": f"{point[0]}, {point[1]}", "query": query, "exact": True}
        return None

    def stations_near(self, suburb):
        """The petrol stations (amenity=fuel) in a box around `suburb` ("Exampleton, QLD"), nearest first.
        -> ((latitude, longitude) of the suburb, [{"name", "road", "point", "url"}]), or None when the suburb isn't
        known or the lookup is off or failed. Only the suburb's name is sent; the box's listing is kept, so a second
        retailer in the same suburb costs nothing."""
        text = " ".join((suburb or "").split())
        if not (self.enabled and text):
            return None
        try:
            place = self._ask(text)
            if place is None:
                return None
            centre = Decimal(str(place["lat"])), Decimal(str(place["lon"]))
            box = f"{centre[1] - NEARBY},{centre[0] + NEARBY},{centre[1] + NEARBY},{centre[0] - NEARBY}"
            listed = self._search("fuel", FUEL_LIST, box)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            log.info("stations lookup failed: %s", type(exc).__name__)
            return None
        found = []
        for item in listed:
            try:
                if item["category"] != "amenity" or item["type"] != "fuel":
                    continue
                point = Decimal(str(item["lat"])).quantize(Decimal("0.000001")), Decimal(str(item["lon"])).quantize(Decimal("0.000001"))
                if not all(c.is_finite() for c in point) or abs(point[0]) > 90 or abs(point[1]) > 180:
                    continue
            except (KeyError, TypeError, ArithmeticError):
                continue
            where = f"{item['osm_type']}/{item['osm_id']}" if item.get("osm_type") in ("node", "way", "relation") and \
                isinstance(item.get("osm_id"), int) else f"?mlat={point[0]}&mlon={point[1]}"
            found.append({"name": str(item.get("name") or "Petrol station")[:80], "point": point,
                          "road": str((item.get("address") or {}).get("road") or "")[:80],
                          "url": f"https://www.openstreetmap.org/{where}"})
        found.sort(key=lambda s: (s["point"][0] - centre[0]) ** 2 + (s["point"][1] - centre[1]) ** 2)
        return (centre[0].quantize(Decimal("0.000001")), centre[1].quantize(Decimal("0.000001"))), found

    def unfound(self, text):
        """True when OpenStreetMap was already asked about this text and didn't know it."""
        text = " ".join((text or "").split())
        return text in self._answers and self._answers[text] is None

    def find_place(self, text, station=None):
        """Where a place or address typed in (Exampleton, QLD) is, as OpenStreetMap's first answer.
        -> (latitude, longitude) as Decimals, or None. Unlike `find` it takes any place, not just a street. With
        the `station` a fuel receipt named, the petrol station of that name on the address's street comes first."""
        text = " ".join((text or "").split())
        if not self.enabled or not text:
            return None
        point = self._station(text, station)
        if point:
            return point
        try:
            place = self._ask(text)
            if place is None and " - " in text:            # "Exampleton, QLD - The Big Thing": the town will do
                place = self._ask(text.split(" - ")[0].strip())
                self._answers[text] = place
            if place is None:
                return None
            lat, lon = Decimal(str(place["lat"])), Decimal(str(place["lon"]))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            log.info("place lookup failed: %s", type(exc).__name__)
            return None
        if not (lat.is_finite() and lon.is_finite() and abs(lat) <= 90 and abs(lon) <= 180):
            return None
        return lat.quantize(Decimal("0.000001")), lon.quantize(Decimal("0.000001"))

    def find_station(self, place, names):
        """The point of the petrol station at `place` ("12 Example Road, Suburb QLD") under the first of its `names`
        OpenStreetMap knows, or None. Never falls back to the street: a point already saved is better than that."""
        return self._station(" ".join((place or "").split()), list(names))

    def _station(self, address, station):
        """The petrol station called `station` on the street of `address` ("12 Example Road, Suburb QLD") as
        (latitude, longitude) Decimals, or None: only an amenity=fuel result on that street is believed. Asked with
        the suburb first; a station OpenStreetMap tags with no suburb isn't matched that way, so it is then searched
        for by name in a box around the suburb."""
        names = [station] if isinstance(station, str) else list(station or ())
        names = list(dict.fromkeys(" ".join((n or "").split())[:60] for n in names if (n or "").strip()))
        station = names[0] if names else ""
        street, _, rest = (part.strip() for part in address.partition(","))
        words = street.split()
        if not (words and words[0][0].isdigit()):
            return None                      # a town or suburb, not a street address: nothing to find a station on
        while words and (any(c.isdigit() for c in words[0]) or words[0] in ("-", "\u2013")):
            words.pop(0)                     # the number (or range) is the building's; the station is what is asked for
        if not (self.enabled and station and words and rest):
            return None
        name = _words(" ".join(words) + " x")
        try:
            found = self._fuel_on_street(self._search(f"{station}, {' '.join(words)}, {rest}", STATION_RESULTS), name, None)
            if found:
                return found
            centre = self._ask(rest)
            if centre is None:
                return None
            lat, lon = Decimal(str(centre["lat"])), Decimal(str(centre["lon"]))
            box = f"{lon - NEARBY},{lat + NEARBY},{lon + NEARBY},{lat - NEARBY}"
            found = self._fuel_on_street(self._search(station, NEARBY_RESULTS, box), name, (lat, lon))
            if found or len(names) < 2:
                return found
            # The business has other names (EG Australia became Ampol, say) and the map may still use one of them:
            # the box's petrol stations are listed, and the nearest on that street under any of them is believed.
            return self._fuel_on_street(self._search("fuel", FUEL_LIST, box), name, (lat, lon), names)
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError, ArithmeticError) as exc:
            log.info("station lookup failed: %s", type(exc).__name__)
            return None

    @staticmethod
    def _fuel_on_street(places, name, centre, names=None):
        """The petrol station among `places` on the street whose words are `name`: the first, or with a `centre`
        the one nearest it. With `names`, only one called by one of them."""
        best = None
        for place in places:
            try:
                road = place["address"]["road"].lower()
                lat, lon = Decimal(str(place["lat"])), Decimal(str(place["lon"]))
                fuel = place["category"] == "amenity" and place["type"] == "fuel"
            except (KeyError, TypeError, ArithmeticError, AttributeError):
                continue
            if not (fuel and name and all(re.search(rf"\b{re.escape(w)}\b", road) for w in name)
                    and lat.is_finite() and lon.is_finite() and abs(lat) <= 90 and abs(lon) <= 180):
                continue
            if names and not any(re.search(rf"(?<!\w){re.escape(n.lower())}(?!\w)", str(place.get("name", "")).lower())
                                 for n in names):
                continue
            point = lat.quantize(Decimal("0.000001")), lon.quantize(Decimal("0.000001"))
            if centre is None:
                return point
            away = (lat - centre[0]) ** 2 + (lon - centre[1]) ** 2
            if best is None or away < best[0]:
                best = (away, point)
        return best[1] if best else None

    def _search(self, query, limit, box=None):
        """Up to `limit` of OpenStreetMap's answers to `query`, best first (only inside `box`, "west,north,east,south",
        when given); kept for the process's life."""
        with self._lock:
            if (query, limit, box) in self._lists:
                return self._lists[(query, limit, box)]
            time.sleep(max(0.0, self._last + self._pause - time.monotonic()))
            params = {"q": query, "format": "jsonv2", "limit": str(limit), "addressdetails": "1"}
            if box:
                params.update(viewbox=box, bounded="1", countrycodes="au")
            elif _AU_STATE.search(query):
                params["countrycodes"] = "au"
            try:
                body = (self._fetch or _get)(f"{SEARCH_URL}?{urllib.parse.urlencode(params)}",
                                             {"User-Agent": self._agent})
            finally:
                self._last = time.monotonic()
            places = json.loads(body)
            if not isinstance(places, list):
                raise ValueError("unexpected reply")
            self._lists[(query, limit, box)] = places
            return places

    def _ask(self, query):
        with self._lock:
            if query in self._answers:
                return self._answers[query]
            time.sleep(max(0.0, self._last + self._pause - time.monotonic()))
            params = {"q": query, "format": "jsonv2", "limit": "1", "addressdetails": "1"}
            if _AU_STATE.search(query):
                params["countrycodes"] = "au"
            try:
                body = (self._fetch or _get)(f"{SEARCH_URL}?{urllib.parse.urlencode(params)}",
                                             {"User-Agent": self._agent})
            finally:
                self._last = time.monotonic()
            places = json.loads(body)
            if not isinstance(places, list):
                raise ValueError("unexpected reply")
            self._answers[query] = places[0] if places else None
            return self._answers[query]


def _words(text):
    """A street's name without its number and its kind ("12 Sample Creek Rd" -> ["sample", "creek"])."""
    return re.findall(r"[a-z']+", text.lower())[:-1]


def _believe(place, query):
    try:
        address = place["address"]
        lat, lon = float(place["lat"]), float(place["lon"])
        road = address["road"].lower()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    name = _words(query.split(",")[0])
    if not (abs(lat) <= 90 and abs(lon) <= 180 and name and all(re.search(rf"\b{re.escape(w)}\b", road) for w in name)):
        return None
    return {"location": f"{lat:.6f}, {lon:.6f}", "query": query, "exact": bool(address.get("house_number"))}
