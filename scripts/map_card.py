#!/usr/bin/env python3
"""Unzip a Škoda map onto an SD card. Runs on the host (needs 7-Zip, `apt install 7zip`), not in the container.

    map_card.py copy MAP.zip /path/to/mounted/card     copy once, by hand
    map_card.py watch /path/to/maps/folder             wait for GarageBooks' Copy to SD card button (as root,
                                                       so it can mount the card)

It writes only to a removable USB drive formatted FAT and never formats anything. An earlier map on the card is
deleted first; a card holding anything else is left untouched. With --hook COMMAND, `watch` runs
`COMMAND event file message` for the events new-map, done and failed, to send a notification of your own.
Standard library only.
"""

import argparse
import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess  # nosec B404 - fixed programs, no shell
import sys
import tempfile
import threading
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9_-]+\.zip")
MAP_FILES = {"mib1", "mib2", "metainfo2.txt"}
SYSTEM_FILES = {"system volume information"}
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


def other_filesystem(disks=None):
    """Whether a removable USB drive is in that holds something other than FAT (an exFAT card, say)."""
    return any(v.get("fstype") not in (None, "vfat") for d in (block_devices() if disks is None else disks)
               if d.get("tran") == "usb" and d.get("rm") in (True, "1") for v in [d, *d.get("children", [])])


def clear_old_map(card):
    for entry in Path(card).iterdir():
        if entry.name.lower() in MAP_FILES:
            shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()


def card_problem(card, needed):
    others = sorted(p.name for p in Path(card).iterdir()
                    if p.name.lower() not in {*MAP_FILES, *SYSTEM_FILES} and not p.name.startswith("."))
    if others:
        return f"The card holds other files ({', '.join(others[:3])}). Nothing was touched: empty or format it yourself."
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


def announce(folder, hook):
    """Tell of each map zip that has arrived, once."""
    record = folder / ".card" / "announced"
    told = set(record.read_text().split()) if record.is_file() and not record.is_symlink() else set()
    new = sorted(p.name for p in folder.glob("*.zip") if NAME.fullmatch(p.name) and p.name not in told)
    for name in new:
        hook("new-map", name, f"{name} is ready to copy to an SD card.")
    if new:
        handle, temp = tempfile.mkstemp(dir=record.parent)
        with os.fdopen(handle, "w") as out:
            out.write("\n".join(sorted(told | set(new))))
        os.replace(temp, record)


def step(folder, find=cards, mounted=mount, size=unzipped_size, extract=unzip, hook=None, foreign=other_filesystem):
    """One look: copy the map that was asked for, if a card is in."""
    folder = Path(folder)
    inbox = folder / ".card"
    if inbox.is_symlink() or not (folder / ".garagebooks-maps").is_file():
        return
    inbox.mkdir(exist_ok=True)
    (inbox / "helper").touch()
    if hook:
        announce(folder, hook)
    request = inbox / "request"
    if request.is_symlink() or not request.is_file():
        return
    name = request.read_text()[:200].strip()
    archive = folder / name
    try:
        if not NAME.fullmatch(name) or not archive.is_file():
            raise CardError("That map isn't in the maps folder.")
        devices = find()
        if not devices and foreign():
            raise CardError("The card isn't formatted as FAT32. Format it yourself, then press Copy again.")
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
            clear_old_map(card)
            extract(archive, card, lambda percent: (say(folder, name, "copying", percent=percent), (inbox / "helper").touch()))
        outcome = ("done", f"{name} is on the SD card. It is safe to remove.")
    except CardError as exc:
        outcome = ("failed", str(exc))
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"map_card: {exc}", file=sys.stderr)
        outcome = ("failed", "The copy failed: see the helper's log on the server.")
    say(folder, name, outcome[0], **({} if outcome[0] == "done" else {"message": outcome[1]}))
    request.unlink(missing_ok=True)
    if hook:
        hook(outcome[0], name, outcome[1])


def command_hook(command):
    """A hook that runs the owner's command. Its failing never stops a copy."""
    def tell(event, name, message):
        try:
            subprocess.run([*shlex.split(command), event, name, message], check=False, timeout=60)  # nosec B603
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"map_card: the hook failed: {exc}", file=sys.stderr)
    return tell


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("copy")
    one.add_argument("archive", type=Path)
    one.add_argument("card", type=Path)
    watch = sub.add_parser("watch")
    watch.add_argument("folder", type=Path)
    watch.add_argument("--hook", help="run as `HOOK event file message`")
    args = parser.parse_args()
    if not shutil.which("7z"):
        sys.exit("map_card: 7-Zip isn't installed (apt install 7zip).")
    if args.command == "copy":
        problem = card_problem(args.card, unzipped_size(args.archive))
        if problem:
            sys.exit(f"map_card: {problem}")
        clear_old_map(args.card)
        unzip(args.archive, args.card, lambda percent: print(f"{percent}%", flush=True))
        print("Done. Eject the card before removing it.")
        return
    hook = command_hook(args.hook) if args.hook else None
    while True:
        try:
            step(args.folder, hook=hook)
        except OSError as exc:       # the share is away for a moment
            print(f"map_card: {exc}", file=sys.stderr)
        threading.Event().wait(EVERY_SECONDS)


if __name__ == "__main__":
    main()
