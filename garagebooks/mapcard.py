"""The app's side of copying a map onto an SD card. A container can't see a card, so a helper on the host
does the copy (scripts/map_card.py), and the two talk through files in the maps folder:

    .card/request      written here: the name of the zip to copy
    .card/status.json  written by the helper: {"file", "state": waiting|copying|done|failed, "percent", "message"}
    .card/helper       touched by the helper each time round, so the button only shows while one is running
"""

import json
import time
from pathlib import Path

DIR = ".card"
ALIVE_SECONDS = 300


def _dir(folder):
    return Path(folder) / DIR


def helper_running(folder):
    try:
        return time.time() - (_dir(folder) / "helper").stat().st_mtime < ALIVE_SECONDS
    except OSError:
        return False


def request(folder, name):
    _dir(folder).mkdir(exist_ok=True)
    (_dir(folder) / "request").write_text(name)
    (_dir(folder) / "status.json").write_text(json.dumps({"file": name, "state": "waiting"}))


def status(folder):
    """What the helper last said, or {}."""
    try:
        got = json.loads((_dir(folder) / "status.json").read_text())
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def words(got):
    """The line shown while a copy is wanted or going."""
    if got.get("state") == "copying":
        return f"Copying to the SD card: {int(got.get('percent') or 0)}%"
    return "Waiting for the SD card"
