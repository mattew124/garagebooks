"""The settings area: one header link, a sidebar listing every settings page (garagebooks/settings_nav.py),
and a Save per page that leaves what the other pages hold alone."""
import re

import pytest

from garagebooks import settings_nav
from tests.test_app import ORIGIN, client  # noqa: F401 - the fixture

SAVED = {"app_url": "https://tm.example.test/expenses/", "grafana_url": "https://tm.example.test/grafana/d/tco",
         "invoice_date_format": "yyyy-mm-dd", "invoice_name_format": "%date - %category", "multi_amount": "min",
         "lease_budgets": True}


def row(admin):
    return admin.execute(f"SELECT {', '.join(SAVED)} FROM garagebooks.setting").fetchone()


@pytest.fixture()
def saved(admin):
    admin.execute(f"UPDATE garagebooks.setting SET {', '.join(k + ' = %s' for k in SAVED)}", list(SAVED.values()))


@pytest.mark.parametrize(("path", "data", "changed"), [
    pytest.param("/settings", {"app_url": "", "grafana_url": ""},
                 {"app_url": None, "grafana_url": None, "lease_budgets": False}, id="general"),
    pytest.param("/settings/invoices", {"invoice_date_format": "", "invoice_name_format": "", "multi_amount": "max"},
                 {"invoice_date_format": None, "invoice_name_format": None, "multi_amount": "max"}, id="invoice-files"),
    pytest.param("/settings/tax", {}, {}, id="tax"),
])
def test_saving_one_page_leaves_the_others_alone(client, admin, saved, path, data, changed):  # noqa: F811
    assert client.post(path, data=data, headers=ORIGIN).status_code == 303
    assert row(admin) == {**SAVED, **changed}


@pytest.mark.parametrize("page", settings_nav.PAGES, ids=[p.endpoint for p in settings_nav.PAGES])
def test_every_listed_page_has_the_sidebar_and_marks_itself(client, page):  # noqa: F811
    with client.application.test_request_context():
        from flask import url_for
        path = url_for(page.endpoint)
    html = client.get(path).data.decode()
    side = re.search(r'<nav class="settings-nav".*?</nav>', html, re.S).group(0)
    assert re.findall(r'aria-current="page">([^<]+)<', side) == [page.label]
    for other in settings_nav.PAGES:
        assert f">{other.label}</a>" in side
    header = re.search(r"<header>.*?</header>", html, re.S).group(0)
    assert re.findall(r'aria-current="page">([^<]+)<', header) == ["Settings"]


def test_the_header_has_one_settings_link(client):  # noqa: F811
    header = re.search(r"<header>.*?</header>", client.get("/").data.decode(), re.S).group(0)
    assert '<a href="/settings">Settings</a>' in header
    assert not any(f">{name}<" in header for name in ("Categories", "Invoice storage", "Tesla invoices and service history"))
