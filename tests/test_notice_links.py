"""Every notice links to the page where it is dealt with, built from the app's address in Settings.
Every address is invented, and nothing reaches the network."""

from datetime import timedelta

import pytest

from tests.test_notifications import (ORIGIN, TODAY, connect, remind, secret_expiring, tell,
                                      world)  # noqa: F401 - world is a fixture

APP = "https://x.example/gb"


@pytest.fixture()
def linked(world):  # noqa: F811
    app, url, sender = world

    def set_app_url(value):
        with connect(url) as conn:
            conn.execute("UPDATE garagebooks.setting SET app_url = %s", (value,))

    with connect(url) as conn:
        before = conn.execute("SELECT app_url FROM garagebooks.setting").fetchone()["app_url"]
    set_app_url(APP)
    try:
        yield app, url, sender, set_app_url
    finally:
        set_app_url(before)
        with connect(url) as conn:
            conn.execute("DELETE FROM garagebooks.car_mail_folder")
            conn.execute("UPDATE garagebooks.setting SET notify_off = '{}'")


def reminder_due(url):
    remind(url, due_date=TODAY + timedelta(days=3))


def secret_due(url):
    secret_expiring(url, TODAY + timedelta(days=3))


def signin_lost(url):
    secret_expiring(url, None, signin_lost_at=TODAY)


def mailbox_lost(url):
    secret_expiring(url, None, mail_signin_lost_at=TODAY)


def mail_waiting(url):
    with connect(url) as conn:
        conn.execute("UPDATE garagebooks.setting SET notify_off = '{new_invoice}'")    # else each is told itself
        conn.execute("INSERT INTO garagebooks.car_mail_folder (car_id, folder_id, folder_path, waiting, newest_at) "
                     "VALUES (1500, 'f', '/Invoices', 2, %s)", (TODAY,))


@pytest.mark.parametrize(("arrange", "label", "path"), [
    (reminder_due, "Open reminders", "/reminders"),
    (secret_due, "Open invoice storage", "/storage"),
    (signin_lost, "Open invoice storage", "/storage"),
    (mailbox_lost, "Open invoice storage", "/storage"),
    (mail_waiting, "Import emails", "/mail/import/1500"),
], ids=["reminder", "secret", "onedrive-signin", "mailbox-signin", "mail-waiting"])
def test_a_notice_links_to_where_it_is_dealt_with(linked, arrange, label, path):
    app, url, sender, _ = linked
    arrange(url)
    tell(url, sender, onedrive=True)
    assert [s["link"] for s in sender.sent] == [(label, APP + path)]
    assert path in {r.rule.replace("<int:car_id>", "1500") for r in app.url_map.iter_rules()}   # the page exists


def test_with_no_app_address_the_notice_goes_without_a_link(linked):
    _, url, sender, set_app_url = linked
    set_app_url(None)
    reminder_due(url)
    assert tell(url, sender) == "1 sent" and sender.sent[0]["link"] is None


def test_the_test_notice_links_back_to_the_notification_settings(linked):
    app, _, sender, _ = linked
    app.test_client().post("/settings/notifications/test", headers=ORIGIN)
    assert [s["link"] for s in sender.sent] == [("Open GarageBooks", APP + "/settings/notifications")]
