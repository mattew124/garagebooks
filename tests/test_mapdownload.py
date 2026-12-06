"""Downloading a map package to the maps folder: many ranges at once, resumed after a failure, never over a
file that is there, and nothing written while the folder (usually a NAS share) isn't mounted."""

import threading

import pytest

from garagebooks import mapdownload
from tests.test_mapupdates import URL, VIN, page, setup, switch  # noqa: F401
from tests.test_reminders import ORIGIN, connect

DATA = bytes(range(256)) * 40      # 10,240 bytes
NAME = "EXAMPLE_203001.zip"


class Server:
    def __init__(self, data=DATA, fail_at=()):
        self.data, self.fail_at, self.asked, self.lock = data, set(fail_at), [], threading.Lock()

    def __call__(self, url, start, end):
        with self.lock:
            self.asked.append(start)
        if start in self.fail_at:
            raise OSError("cut off")
        return len(self.data), self.data[start:end + 1]


@pytest.fixture
def folder(tmp_path):
    (tmp_path / mapdownload.MARKER).touch()
    return tmp_path


def get(folder, server, **kw):
    return mapdownload.download(URL, folder, server, chunk=1000, **kw)


def test_the_file_arrives_whole_from_many_ranges(folder):
    seen = []
    server = Server()
    get(folder, server, progress=lambda done, total: seen.append((done, total)))
    assert (folder / NAME).read_bytes() == DATA
    assert len(server.asked) > 10 and seen[-1] == (len(DATA), len(DATA))
    assert sorted(p.name for p in folder.iterdir()) == [mapdownload.MARKER, NAME]


def test_a_failed_download_is_resumed_not_started_again(folder):
    with pytest.raises(mapdownload.DownloadError):
        get(folder, Server(fail_at={5000}), streams=1)
    assert not (folder / NAME).exists()
    again = Server()
    get(folder, again)
    assert (folder / NAME).read_bytes() == DATA
    assert 0 not in again.asked[1:] and 5000 in again.asked      # the first ask only learns the size


def test_a_file_already_there_is_left_alone(folder):
    (folder / NAME).write_bytes(b"keep me")
    server = Server()
    with pytest.raises(mapdownload.DownloadError, match="already"):
        get(folder, server)
    assert (folder / NAME).read_bytes() == b"keep me" and server.asked == []


@pytest.mark.parametrize("which,words", [("unset", "MAPS_DIR"), ("missing", "isn't there"), ("unmarked", "not mounted")])
def test_a_folder_that_is_not_ready_says_why_and_gets_nothing(tmp_path, which, words):
    where = {"unset": "", "missing": str(tmp_path / "gone"), "unmarked": str(tmp_path)}[which]
    assert words in mapdownload.folder_problem(where)
    with pytest.raises(mapdownload.DownloadError):
        mapdownload.download(URL, where, Server())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("url", ["http://download.updateportal.skoda-auto.com/maps/a.zip", "https://example.com/a.zip",
                                 "https://download.updateportal.skoda-auto.com/maps/../a.exe",
                                 "https://download.updateportal.skoda-auto.com.example.com/a.zip", ""])
def test_only_a_zip_from_skoda_is_fetched(url):
    assert mapdownload.file_name(url) is None


def test_the_button_downloads_the_map_the_portal_offered(setup, folder, monkeypatch):  # noqa: F811
    client, db_url, car_id, portal = setup
    monkeypatch.setenv("MAPS_DIR", str(folder))
    monkeypatch.setattr(mapdownload, "http_range", Server())
    monkeypatch.setattr(mapdownload, "start_thread", lambda work: work())
    portal.pages = [page(("MRM 2030", "45/2030"))]
    switch(client, car_id)
    html = client.get("/reminders").get_data(as_text=True)
    for detail in ("MRM 2030", "CW 45/2030", "32 GB", "17.00GB (zip)", "EXAMPLE_203001", "Download to the maps folder"):
        assert detail in html, detail
    assert client.post(f"/reminders/maps/{car_id}/download", data={"file": NAME}, headers=ORIGIN).status_code == 303
    assert (folder / NAME).read_bytes() == DATA
    with connect(db_url) as conn:
        assert conn.execute("SELECT state FROM garagebooks.map_download WHERE file = %s", (NAME,)).fetchone()["state"] == "done"
    assert "Downloaded" in client.get("/reminders").get_data(as_text=True)


def test_only_a_file_offered_for_that_car_can_be_asked_for(setup, folder, monkeypatch):  # noqa: F811
    client, _db_url, car_id, portal = setup
    monkeypatch.setenv("MAPS_DIR", str(folder))
    portal.pages = [page(("MRM 2030", "45/2030"))]
    switch(client, car_id)
    resp = client.post(f"/reminders/maps/{car_id}/download", data={"file": "other.zip"}, headers=ORIGIN)
    assert resp.status_code == 404


def test_with_no_folder_the_page_says_how_to_set_one_up(setup, monkeypatch):  # noqa: F811
    client, _db_url, car_id, portal = setup
    monkeypatch.delenv("MAPS_DIR", raising=False)
    portal.pages = [page(("MRM 2030", "45/2030"))]
    switch(client, car_id)
    html = client.get("/reminders").get_data(as_text=True)
    assert "MAPS_DIR" in html and "/etc/fstab" in html and "Download to the maps folder" not in html
    assert VIN not in html.split('id="map-updates"')[1].split("</section>")[0]
