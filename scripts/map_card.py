#!/usr/bin/env python3
"""Unzip a Škoda map onto an SD card. Runs on the host (needs 7-Zip, `apt install 7zip`), not in the container.

    map_card.py copy MAP.zip /path/to/mounted/card     copy once, by hand
    map_card.py watch /path/to/maps/folder             wait for GarageBooks' Copy to SD card button (as root,
                                                       so it can mount the card)

It writes only to a removable USB drive formatted FAT, never formats anything, and refuses a card holding
anything but an earlier map. Standard library only.
"""

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 - fixed programs, no shell
import sys
import tempfile
import threading
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9_-]+\.zip")
OF_A_MAP = {"mib1", "mib2", "metainfo2.txt", "system volume information"}
EVERY_SECONDS = 5


class CardError(Exception):
    pass


def run(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # nosec B603 - fixed programs


def block_devices():
    return json.loads(run("lsblk", "--json", "-o", "PATH,TYPE,TRAN,RM,FSTYPE"))["blockdevices"]


def cards(disks=None):
    """The FAT volumes on removable USB drives."""
    found = []
    for disk in block_devices() if disks is None else disks:
        if disk.get("tran") != "usb" or disk.get("rm") not in (True, "1"):
            continue
        found += [v["path"] for v in [disk, *disk.get("children", [])] if v.get("fstype") == "vfat"]
    return found


def card_problem(card, needed):
    others = sorted(p.name for p in Path(card).iterdir() if p.name.lower() not in OF_A_MAP and not p.name.startswith("."))
    if others:
        return f"The card holds other files ({', '.join(others[:3])}). Use an empty card."
    usage = shutil.disk_usage(card)
    if usage.total < needed:
        return f"The card is too small: the map needs {needed / 1e9:.1f} GB."
    return None


def unzipped_size(archive):
    return sum(int(line[7:]) for line in run("7z", "l", "-slt", str(archive)).splitlines()
               if line.startswith("Size = ") and line[7:].isdigit())


def unzip(archive, card, progress):
    """7-Zip, because the maps use Deflate64, which Python can't read. Progress is how full the card gets."""
    total, before = unzipped_size(archive), shutil.disk_usage(card).used
    with subprocess.Popen(["7z", "x", "-y", "-bso0", "-bsp0", f"-o{card}", str(archive)]) as process:  # nosec B603 B607
        while True:
            try:
                code = process.wait(timeout=EVERY_SECONDS)
                break
            except subprocess.TimeoutExpired:
                progress(min(99, max(0, 100 * (shutil.disk_usage(card).used - before) // max(total, 1))))
    if code:
        raise CardError("7-Zip couldn't unzip the map.")
    os.sync()


@contextlib.contextmanager
def mount(device):
    where = Path(tempfile.mkdtemp(prefix="map-card-"))
    try:
        run("mount", "-t", "vfat", "-o", "nosuid,nodev,noexec", device, str(where))
        try:
            yield where
        finally:
            run("umount", str(where))
    finally:
        where.rmdir()


def say(folder, name, state, **more):
    """Replace the status file whole, never writing through a link someone else left there."""
    handle, temp = tempfile.mkstemp(dir=folder / ".card")
    with os.fdopen(handle, "w") as out:
        json.dump({"file": name, "state": state, **more}, out)
    os.chmod(temp, 0o644)  # nosec B103 - the app reads it
    os.replace(temp, folder / ".card" / "status.json")


def step(folder, find=cards, mounted=mount, size=unzipped_size, extract=unzip):
    """One look: copy the map that was asked for, if a card is in."""
    folder = Path(folder)
    inbox = folder / ".card"
    if inbox.is_symlink() or not (folder / ".garagebooks-maps").is_file():
        return
    inbox.mkdir(exist_ok=True)
    (inbox / "helper").touch()
    request = inbox / "request"
    if request.is_symlink() or not request.is_file():
        return
    name = request.read_text()[:200].strip()
    archive = folder / name
    try:
        if not NAME.fullmatch(name) or not archive.is_file():
            raise CardError("That map isn't in the maps folder.")
        devices = find()
        if not devices:
            say(folder, name, "waiting")
            return
        if len(devices) > 1:
            raise CardError("More than one SD card or USB drive is plugged in. Leave only the card.")
        with mounted(devices[0]) as card:
            problem = card_problem(card, size(archive))
            if problem:
                raise CardError(problem)
            say(folder, name, "copying", percent=0)
            extract(archive, card, lambda percent: (say(folder, name, "copying", percent=percent), (inbox / "helper").touch()))
        say(folder, name, "done")
    except CardError as exc:
        say(folder, name, "failed", message=str(exc))
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"map_card: {exc}", file=sys.stderr)
        say(folder, name, "failed", message="The copy failed: see the helper's log on the server.")
    request.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("copy")
    one.add_argument("archive", type=Path)
    one.add_argument("card", type=Path)
    sub.add_parser("watch").add_argument("folder", type=Path)
    args = parser.parse_args()
    if not shutil.which("7z"):
        sys.exit("map_card: 7-Zip isn't installed (apt install 7zip).")
    if args.command == "copy":
        problem = card_problem(args.card, unzipped_size(args.archive))
        if problem:
            sys.exit(f"map_card: {problem}")
        unzip(args.archive, args.card, lambda percent: print(f"{percent}%", flush=True))
        print("Done. Eject the card before removing it.")
        return
    while True:
        try:
            step(args.folder)
        except OSError as exc:       # the share is away for a moment
            print(f"map_card: {exc}", file=sys.stderr)
        threading.Event().wait(EVERY_SECONDS)


if __name__ == "__main__":
    main()
