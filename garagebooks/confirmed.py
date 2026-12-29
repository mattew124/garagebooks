"""Has the running release been confirmed with a TeslaMate newer than the one it shipped tested with?

A new TeslaMate release doesn't need a new GarageBooks release if the one running already works with
it. The compatibility workflow runs each current release's own test suite against the new TeslaMate
and records the passes in `compatibility.json` on main. This reads that record: one anonymous GET,
only while TeslaMate's database is newer than this image was tested with. Nothing is sent but the
request itself. A build with no release version never asks, UPDATE_CHECK=0 switches it off, and
anything unexpected confirms nothing, so the figures stay held back.
"""

import json
import logging
import time
import urllib.request

from . import updates

URL = f"https://raw.githubusercontent.com/{updates.REPO}/main/compatibility.json"
TTL_SECONDS = 6 * 3600
RETRY_SECONDS = 15 * 60

log = logging.getLogger("garagebooks.confirmed")


def fetch_record(version):
    req = urllib.request.Request(URL, headers={"User-Agent": f"garagebooks/{version}"})
    with urllib.request.urlopen(req, timeout=updates.TIMEOUT_SECONDS) as resp:  # nosec B310 - fixed https address
        return resp.read(updates.MAX_BYTES)


class Confirmed:
    """`migration()`: the newest TeslaMate migration recorded for this release, or None."""

    def __init__(self, version, enabled=True, fetch=None, clock=time.monotonic):
        self.version = version or ""
        self._asks = enabled and updates.parse(self.version) is not None
        self._fetch = fetch or (lambda: fetch_record(self.version))
        self._clock = clock
        self._value = None
        self._valid_until = float("-inf")

    def migration(self):
        if not self._asks or self._clock() < self._valid_until:
            return self._value
        try:
            entry = json.loads(self._fetch()).get(self.version.removeprefix("v"))
            value = entry["migration"] if entry else None
            self._value = value if type(value) is int else None
            self._valid_until = self._clock() + TTL_SECONDS
        except Exception as exc:    # noqa: BLE001 - a failed look must never reach a page
            log.info("compatibility record not read: %s", exc)
            self._valid_until = self._clock() + RETRY_SECONDS
        return self._value
