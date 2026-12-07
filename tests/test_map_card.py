"""scripts/map_card.py, the host's helper that unzips a downloaded map onto an SD card, and the app's side of it:
the request it leaves in the maps folder, what it shows, and the notification when a download finishes."""

import contextlib
import importlib.util
import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from garagebooks import mapcard, mapdownload, notify
from garagebooks.routes import reminders
from tests.test_dev_stack import ROOT
from tests.test_mapdownload import NAME, Server, folder  # noqa: F401
from tests.test_mapupdates import page, setup, switch  # noqa: F401
from tests.test_notifications import Sender
from tests.test_reminders import ORIGIN, connect

spec = importlib.util.spec_from_file_location("map_card", ROOT / "scripts" / "map_card.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def beat(folder):
    (folder / mapcard.DIR).mkdir(exist_ok=True)
    (folder / mapcard.DIR / "helper").touch()


BIG = 31_914_983_424      # what a "32 GB" card really holds


def disk(name, tran="usb", rm=True, fstype="exfat", table="dos", size=BIG, mounted=None):
    return {"path": f"/dev/{name}", "type": "disk", "tran": tran, "rm": rm, "fstype": None, "pttype": table, "size": size,
            "model": "Example Reader", "mountpoint": None,
            "children": [{"path": f"/dev/{name}1", "type": "part", "tran": None, "rm": rm, "fstype": fstype, "pttype": table,
                          "size": size, "mountpoint": mounted}]}


@pytest.mark.parametrize("disks,found", [([disk("sdb")], ["/dev/sdb1"]), ([disk("sdb", fstype="vfat")], ["/dev/sdb1"]),
                                         ([disk("sda", tran="sata", rm=False)], []), ([disk("sdb", rm=False)], []),
                                         ([disk("sdb", table="gpt")], []), ([disk("sdb", size=16_000_000_000)], []),
                                         ([disk("sdb", fstype="ext4")], []), ([disk("sdb"), disk("sdc")], ["/dev/sdb1", "/dev/sdc1"])],
                         ids=["exFAT", "FAT32", "the system disk", "a fixed usb drive", "GPT", "16 GB", "ext4", "two cards"])
def test_only_a_removable_usb_card_with_mbr_and_32_gb_counts(disks, found):
    assert helper.cards(disks) == found


@pytest.mark.parametrize("one,words", [(disk("sdb", table="gpt"), "MBR"), (disk("sdb", table=None), "MBR"),
                                       (disk("sdb", size=16_000_000_000), "32 GB"), (disk("sdb", fstype="ext4"), "exFAT"),
                                       (disk("sdb"), None), (disk("sdb", size=0), None)],
                         ids=["GPT", "no partition table", "too small", "ext4", "right", "an empty reader"])
def test_a_card_that_will_not_do_says_why(one, words):
    got = helper.unsuitable([one])
    assert got is None if words is None else words in got


@pytest.mark.parametrize("disks,device,words", [
    ([disk("sda", tran="sata", rm=False)], "/dev/sda", "removable USB"), ([disk("sdb", size=16_000_000_000)], None, "32 GB"),
    ([disk("sdb"), disk("sdc")], None, "More than one"), ([disk("sdb", mounted="/media/x")], None, "mounted"), ([], None, "No ")],
    ids=["the system disk", "too small", "two", "in use", "none"])
def test_formatting_refuses_anything_but_the_one_card(disks, device, words):
    ran = []
    with pytest.raises(helper.CardError, match=words):
        helper.format_card(device, disks=lambda: disks, command=lambda *a, **k: ran.append(a), confirm=lambda _t: True)
    assert ran == []


@pytest.mark.parametrize("agreed", [True, False])
def test_formatting_makes_an_mbr_exfat_card_only_once_agreed(agreed):
    ran = []
    before = disk("sdb", table="gpt", fstype="vfat")

    def look():
        return [disk("sdb") if any(c[0] == "mkfs.exfat" for c, _ in ran) else before]

    done = helper.format_card(None, disks=look, command=lambda *a, **k: ran.append((a, k)), confirm=lambda _t: agreed)
    assert done is agreed
    if not agreed:
        assert ran == []
        return
    programs = [c[0] for c, _ in ran]
    assert programs.index("wipefs") < programs.index("sfdisk") < programs.index("mkfs.exfat")
    assert "label: dos" in next(k["feed"] for c, k in ran if c[0] == "sfdisk")


@pytest.mark.parametrize("held,ok", [([], True), (["System Volume Information", ".Trashes"], True),
                                     (["Mib1", "Mib2", "metainfo2.txt"], True), (["DCIM"], False)],
                         ids=["empty", "system folders", "an older map", "photos"])
def test_a_card_with_other_things_on_it_is_not_written(tmp_path, held, ok):
    for name in held:
        (tmp_path / name).mkdir()
    assert (helper.card_problem(tmp_path, needed=1) is None) is ok


def test_the_helper_waits_for_a_card_then_copies_and_clears_the_request(folder, tmp_path_factory):  # noqa: F811
    card = tmp_path_factory.mktemp("card")
    (folder / NAME).write_bytes(b"zip")
    mapcard.request(folder, NAME)
    present = []
    copied = []

    def step():
        helper.step(folder, find=lambda: present, unsuited=lambda: None, mounted=lambda _device: contextlib.nullcontext(card), size=lambda z: 1,
                    extract=lambda z, to, progress: copied.append((z.name, to)))
        return mapcard.status(folder)

    assert step()["state"] == "waiting" and copied == []
    present.append("/dev/sdb1")
    assert step()["state"] == "done"
    assert copied == [(NAME, card)]
    assert step()["state"] == "done" and len(copied) == 1      # asked once, copied once


@pytest.mark.parametrize("asked", ["../etc/passwd", "gone.zip"])
def test_the_helper_copies_only_a_zip_that_is_in_the_folder(folder, asked):  # noqa: F811
    (folder / mapcard.DIR).mkdir()
    (folder / mapcard.DIR / "request").write_text(asked)
    helper.step(folder, find=lambda: pytest.fail("looked for a card"))
    assert mapcard.status(folder)["state"] == "failed"


def test_a_link_in_the_notice_is_a_button_for_ntfy():
    sent = []
    notify.send("https://ntfy.example/t", "ntfy", "T", "M", link=("Copy to SD card", "https://x.example/reminders#map-updates"),
                fetch=lambda url, headers, body: sent.append(headers) or 200)
    assert sent[0]["Actions"] == "view, Copy to SD card, https://x.example/reminders#map-updates"


def test_the_button_appears_once_the_helper_runs_and_leaves_it_a_request(setup, folder, monkeypatch):  # noqa: F811
    client, db_url, car_id, portal = setup
    monkeypatch.setenv("MAPS_DIR", str(folder))
    portal.pages = [page(("MRM 2030", "45/2030"))]
    switch(client, car_id)
    (folder / NAME).write_bytes(b"zip")
    with connect(db_url) as conn:
        conn.execute("INSERT INTO garagebooks.map_download (file, state) VALUES (%s, 'done')", (NAME,))
    assert "Copy to SD card" not in client.get("/reminders").get_data(as_text=True)
    beat(folder)
    assert "Copy to SD card" in client.get("/reminders").get_data(as_text=True)
    assert client.post(f"/reminders/maps/{car_id}/card", data={"file": NAME}, headers=ORIGIN).status_code == 303
    assert (folder / mapcard.DIR / "request").read_text() == NAME
    assert client.get(f"/reminders/maps/card?file={NAME}").get_json() == {"state": "running", "text": "Waiting for the SD card"}
    (folder / mapcard.DIR / "status.json").write_text(json.dumps({"file": NAME, "state": "done"}))
    assert "safe to remove" in client.get("/reminders").get_data(as_text=True)


def test_a_finished_download_sends_a_notice_with_the_way_to_copy_it(setup, folder, monkeypatch):  # noqa: F811
    client, db_url, car_id, portal = setup
    sent = []
    monkeypatch.setattr(notify, "_post", lambda url, headers, body: sent.append(headers) or 200)
    monkeypatch.setenv("MAPS_DIR", str(folder))
    monkeypatch.setattr(mapdownload, "http_range", Server())
    monkeypatch.setattr(mapdownload, "start_thread", lambda work: work())
    with connect(db_url) as conn:
        conn.execute("UPDATE garagebooks.setting SET notify_url = 'https://ntfy.example/t', app_url = 'https://x.example/gb'")
    portal.pages = [page(("MRM 2030", "45/2030"))]
    switch(client, car_id)
    client.post(f"/reminders/maps/{car_id}/download", data={"file": NAME}, headers=ORIGIN)
    assert [h["Click"] for h in sent] == ["https://x.example/gb/reminders#map-updates"]


def test_the_downloaded_notice_carries_the_access_token(setup):  # noqa: F811
    db_url = setup[1]
    box, sender = Fernet(Fernet.generate_key()), Sender()
    with connect(db_url) as conn:
        conn.execute("UPDATE garagebooks.setting SET notify_url = 'https://ntfy.example/t', notify_token = %s",
                     (box.encrypt(b"tk_invented").decode(),))
    ctx = SimpleNamespace(connect=lambda: connect(db_url), send_notice=sender, secret_box=box)
    try:
        reminders.tell_downloaded(ctx, NAME)
    finally:
        with connect(db_url) as conn:
            conn.execute("UPDATE garagebooks.setting SET notify_url = NULL, notify_token = NULL")
    assert [(s["title"], s["token"], s["priority"]) for s in sender.sent] == [("Map downloaded", "tk_invented", "default")]


def card_with(tmp_path, *names):
    for name in names:
        (tmp_path / name).mkdir() if "." not in name else (tmp_path / name).write_text("old")
    return tmp_path


def run_step(folder, card, **kw):
    told = []
    kw.setdefault("find", lambda: ["/dev/sdb1"])
    helper.step(folder, mounted=lambda _d: contextlib.nullcontext(card), size=lambda z: 1,
                extract=lambda z, to, progress: (to / "new.txt").write_text("map"),
                hook=lambda *a: told.append(a), unsuited=lambda: None, **kw)
    return told


def test_an_earlier_map_is_wiped_before_the_new_one_is_copied(folder, tmp_path_factory):  # noqa: F811
    card = card_with(tmp_path_factory.mktemp("card"), "Mib1", "Mib2", "metainfo2.txt", "System Volume Information")
    (card / "Mib1" / "old.bin").write_text("old")
    (folder / NAME).write_bytes(b"zip")
    mapcard.request(folder, NAME)
    told = run_step(folder, card)
    assert sorted(p.name for p in card.iterdir()) == ["System Volume Information", "new.txt"]
    assert [t[:2] for t in told] == [("new-map", NAME), ("done", NAME)]


def test_a_card_with_other_files_is_left_as_it_is_and_the_owner_is_told(folder, tmp_path_factory):  # noqa: F811
    card = card_with(tmp_path_factory.mktemp("card"), "Mib1", "photos")
    (folder / NAME).write_bytes(b"zip")
    mapcard.request(folder, NAME)
    told = run_step(folder, card)
    assert sorted(p.name for p in card.iterdir()) == ["Mib1", "photos"]
    event, name, message = told[-1]
    assert (event, name) == ("failed", NAME) and "yourself" in message


def test_each_new_map_is_announced_once(folder, tmp_path):  # noqa: F811
    (folder / NAME).write_bytes(b"zip")
    (folder / "half.zip.part").write_bytes(b"zi")
    assert [t[:2] for t in run_step(folder, tmp_path)] == [("new-map", NAME)]
    assert run_step(folder, tmp_path) == []


def test_an_unsuitable_card_is_reported_rather_than_waited_for(folder):  # noqa: F811
    (folder / NAME).write_bytes(b"zip")
    mapcard.request(folder, NAME)
    helper.step(folder, find=list, unsuited=lambda: "The card isn't MBR.", size=lambda z: 1)
    got = mapcard.status(folder)
    assert got["state"] == "failed" and "MBR" in got["message"]
