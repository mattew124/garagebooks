"""Fetching a map package into the maps folder (MAPS_DIR), usually a NAS share mounted on the server.

The packages are many gigabytes and Škoda's server gives one connection only a few MB/s, so the file is
asked for as ranges over many connections at once. What has arrived is noted beside the part file, so a
download that stops carries on. A folder without its marker file is taken for a share that didn't mount:
nothing is written in it, and a file that is there is never written over.
"""

import logging
import os
import re
import threading
import urllib.error
import urllib.request
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

MARKER = ".garagebooks-maps"
STREAMS = 16
CHUNK = 4 * 1024 * 1024
TRIES = 5
TIMEOUT_SECONDS = 60
MAX_FILE = 100 * 1024**3

# Only Škoda's own two download hosts, and only a plain .zip name from them.
_URL = re.compile(r"https://(?:download\.updateportal|infotainment-cdn)\.skoda-auto\.com/"
                  r"(?:[A-Za-z0-9_-]+/)*([A-Za-z0-9_-]+\.zip)")

log = logging.getLogger("garagebooks.mapdownload")


class DownloadError(Exception):
    """`str()` is for the owner."""


def file_name(url):
    """The name the package is saved as, or None for an address that isn't fetched."""
    m = _URL.fullmatch(url or "")
    return m.group(1) if m else None


def folder_problem(folder):
    """Why nothing can be downloaded there, or None."""
    if not folder:
        return "No maps folder is set up (MAPS_DIR)."
    path = Path(folder)
    if not path.is_dir():
        return f"The maps folder {folder} isn't there."
    if not (path / MARKER).is_file():
        return f"The maps folder {folder} has no {MARKER} file, so the share is taken to be not mounted."
    if not os.access(path, os.W_OK):
        return f"The app can't write to the maps folder {folder}."
    return None


def http_range(url, start, end):
    """Bytes start..end of url -> (the whole file's size, those bytes)."""
    request = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}", "User-Agent": "garagebooks"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310 - an https address file_name() allowed
        total = re.fullmatch(r"bytes \d+-\d+/(\d+)", response.headers.get("Content-Range", ""))
        if response.status != 206 or not total:
            raise OSError("the server sent no range")
        return int(total.group(1)), response.read(end - start + 1)


def start_thread(work):
    threading.Thread(target=work, name="map-download", daemon=True).start()


def _fetch(get_range, url, start, end):
    attempt = 0
    while True:
        try:
            _total, data = get_range(url, start, end)
            if len(data) != end - start + 1:
                raise OSError("short answer")
            return start, data
        except (urllib.error.URLError, TimeoutError, OSError):
            attempt += 1
            if attempt == TRIES:
                raise
            threading.Event().wait(attempt)


def _arrived(notes, header, part):
    """The offsets already in the part file, if it is of this same file."""
    if not (notes.is_file() and part.is_file()):
        return set()
    lines = notes.read_text().split("\n")
    if lines[0] != header:
        return set()
    return {int(line) for line in lines[1:-1]}      # the last is empty, or cut short by a crash


def download(url, folder, get_range, progress=lambda done, total: None, streams=STREAMS, chunk=CHUNK):
    name = file_name(url)
    problem = "That isn't an address of a Škoda map." if name is None else folder_problem(folder)
    if problem:
        raise DownloadError(problem)
    target, part, notes = (Path(folder) / f"{name}{suffix}" for suffix in ("", ".part", ".part.done"))
    if target.exists():
        raise DownloadError(f"{name} is already in the maps folder.")
    try:
        total, _ = get_range(url, 0, 0)
        if not 0 < total <= MAX_FILE:
            raise DownloadError("The server gave an unbelievable size.")
        header = f"{total} {chunk}"
        have = _arrived(notes, header, part)
        offsets = [o for o in range(0, total, chunk) if o not in have]
        done = total - sum(min(chunk, total - o) for o in offsets)
        notes.write_text("".join(f"{line}\n" for line in [header, *sorted(have)]))
        with part.open("r+b" if have else "wb") as out, notes.open("a") as log_of, ThreadPoolExecutor(streams) as pool:
            waiting = iter(offsets)
            running = set()
            while True:
                for offset in waiting:      # a few ahead only, so a whole map is never held in memory
                    running.add(pool.submit(_fetch, get_range, url, offset, min(offset + chunk, total) - 1))
                    if len(running) >= streams:
                        break
                if not running:
                    break
                finished, running = wait(running, return_when=FIRST_COMPLETED)
                for future in finished:
                    offset, data = future.result()
                    out.seek(offset)
                    out.write(data)
                    out.flush()
                    log_of.write(f"{offset}\n")
                    log_of.flush()
                    done += len(data)
                    progress(done, total)
        if target.exists():
            raise DownloadError(f"{name} is already in the maps folder.")
        part.rename(target)
        notes.unlink()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.warning("download of %s stopped: %s", name, exc)
        raise DownloadError("The download stopped. Press Download again to carry on from where it was.") from None
    return target
