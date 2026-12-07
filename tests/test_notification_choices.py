"""Settings, Notifications: every kind of notice is listed and can be switched off, with what is set to notify and
what was sent."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from garagebooks import mapcard, mapdownload, mapupdates, notices, notify, sources
from tests.test_mapdownload import NAME, Server
from tests.test_mapupdates import VIN, page
from tests.test_reminders import ORIGIN, connect, day, form, start

TZ = ZoneInfo("Australia/Brisbane")


@pytest.fixture
def setup(empty_db, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "_post", lambda url, headers, body: sent.append(headers["Title"]) or 200)
    client = start(empty_db, monkeypatch)
    client.post("/cars", data={"name": "Wagon", "kind": "ICE"}, headers=ORIGIN)
    with connect(empty_db) as conn:
        car_id = conn.execute("SELECT id FROM garagebooks.car").fetchone()["id"]
        conn.execute("UPDATE garagebooks.setting SET notify_url = 'https://ntfy.example/t'")
    client.post("/reminders", data=form(car_id, title="Wiper blades", due_date=day(3)), headers=ORIGIN)
    return client, empty_db, sent


def save(client, *on):
    data = {"notify_format": "ntfy", "notify_kinds_shown": "1", "notify_kind": list(on)}
    assert client.post("/settings/notifications", data=data, headers=ORIGIN).status_code == 303


def run(db_url):
    with connect(db_url) as conn:
        return notices.run(conn, notify.send, sources.TeslaMate("absent"), datetime.now(TZ))


def test_every_kind_is_listed_with_what_is_set_to_notify(setup):
    client, _db_url, _sent = setup
    html = client.get("/settings/notifications").get_data(as_text=True)
    for key, (label, _help) in notices.KINDS.items():
        assert f'value="{key}"' in html and label in html, key
    assert "Wiper blades" in html and "Nothing sent yet" in html


def test_a_kind_switched_off_is_not_sent_until_it_is_on_again(setup):
    client, db_url, sent = setup
    save(client, "map_downloaded")
    assert run(db_url) == "nothing new" and sent == []
    save(client, "reminders")
    run(db_url)
    assert len(sent) == 1 and "Wiper blades" in sent[0]
    assert "Wiper blades" in client.get("/settings/notifications").get_data(as_text=True).split("Recently sent")[1]


@pytest.mark.parametrize("on,told", [(("map_downloaded",), 1), (("reminders",), 0)], ids=["on", "off"])
def test_the_map_notice_follows_its_box(setup, tmp_path, monkeypatch, on, told):
    client, db_url, sent = setup
    (tmp_path / mapdownload.MARKER).touch()
    monkeypatch.setenv("MAPS_DIR", str(tmp_path))
    monkeypatch.setattr(mapdownload, "http_range", Server())
    monkeypatch.setattr(mapdownload, "start_thread", lambda work: work())
    monkeypatch.setattr(mapupdates, "http", lambda vin: page(("MRM 2030", "45/2030")))
    with connect(db_url) as conn:
        car_id = conn.execute("UPDATE garagebooks.car SET vin = %s RETURNING id", (VIN,)).fetchone()["id"]
    save(client, *on)
    client.post(f"/reminders/maps/{car_id}", data={"on": "1"}, headers=ORIGIN)
    client.post(f"/reminders/maps/{car_id}/download", data={"file": NAME}, headers=ORIGIN)
    assert sent.count("Map downloaded") == told


def test_with_the_card_helper_running_the_page_warns_of_a_second_alert(setup, tmp_path, monkeypatch):
    client, *_ = setup
    (tmp_path / mapcard.DIR).mkdir()
    (tmp_path / mapcard.DIR / "helper").touch()
    monkeypatch.setenv("MAPS_DIR", str(tmp_path))
    assert "two alerts" in client.get("/settings/notifications").get_data(as_text=True)
    monkeypatch.setenv("MAPS_DIR", "")
    assert "two alerts" not in client.get("/settings/notifications").get_data(as_text=True)
