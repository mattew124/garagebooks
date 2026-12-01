"""Fixtures for the browser suite (tests/e2e/): the real app, served on a local port, driven by Chromium.

What makes it strict, so a page that merely "loads" can't hide a fault:
- every `page` fails its test on a console error, an uncaught page exception, an HTTP 5xx answer or a
  request that failed outright (a test that expects one lists it in `page.expected_errors`);
- every page it opens must carry the core layout (header, main, footer) - see `expect_layout`.

The app has no sign-in of its own: it sits behind a forward-auth proxy (Authentik) that adds identity headers.
The browser context sends the same headers, and the app is started with AUTH_USER_HEADER set as in
production, so the paths a signed-in user takes are the ones exercised.

The database is the throwaway Postgres of tests/conftest.py (`pg`, `admin`), so TEST_TESLAMATE=0 works too.
"""

import re
import threading

import psycopg
import pytest
from playwright.sync_api import expect
from psycopg.rows import dict_row
from werkzeug.serving import make_server

from garagebooks import create_app
from tests.e2e import seed

OWNER = "demo.owner"
# The headers Authentik's proxy outpost adds to each request it lets through.
AUTHENTIK_HEADERS = {
    "X-authentik-username": OWNER,
    "X-authentik-email": "demo.owner@example.com",
    "X-authentik-name": "Demo Owner",
    "X-authentik-groups": "garagebooks",
    "X-authentik-uid": "demo-uid-0001",
}
VIEWPORT = {"width": 1280, "height": 800}      # the one desktop size every screenshot is taken at


def pytest_collection_modifyitems(items):
    for item in items:
        if "tests/e2e/" in item.nodeid.replace("\\", "/"):
            item.add_marker(pytest.mark.e2e)


@pytest.fixture()
def live_server(pg, admin, monkeypatch):
    """The app on 127.0.0.1, in a thread. -> its base address (no trailing slash)."""
    monkeypatch.delenv("BASE_PATH", raising=False)
    monkeypatch.setenv("APP_TZ", "Australia/Brisbane")
    monkeypatch.setenv("AUTH_USER_HEADER", "X-authentik-username")
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=10)
        seed.clear(admin)


@pytest.fixture()
def demo(admin, live_server):
    """The demo data (tests/e2e/seed.py) in the database. -> the car ids."""
    seed.clear(admin)
    return seed.load(admin)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    return {**browser_context_args, "viewport": VIEWPORT, "locale": "en-AU", "timezone_id": "Australia/Brisbane",
            "color_scheme": "light", "device_scale_factor": 2, "extra_http_headers": AUTHENTIK_HEADERS}


class Problems:
    """What went wrong in the browser while a test ran."""

    def __init__(self):
        self.found = []
        self.expected = []        # substrings of a problem the test expects (an error page it asks for on purpose)

    def add(self, what):
        self.found.append(what)

    def unexpected(self):
        return [p for p in self.found if not any(e in p for e in self.expected)]


@pytest.fixture()
def page(context, live_server):
    page = context.new_page()
    problems = Problems()
    page.problems = problems
    page.on("console", lambda m: problems.add(f"console {m.type}: {m.text} ({m.location.get('url')})") if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.add(f"uncaught exception: {e}"))
    page.on("response", lambda r: problems.add(f"HTTP {r.status} for {r.url}") if r.status >= 500 else None)
    # ERR_ABORTED is the browser cancelling a request it no longer needs (a page left while it loaded): not a fault.
    page.on("requestfailed", lambda r: problems.add(f"request failed: {r.url} ({r.failure})") if "ERR_ABORTED" not in str(r.failure) else None)
    yield page
    assert not problems.unexpected(), "the browser reported problems:\n" + "\n".join(problems.unexpected())


def expect_layout(page):
    """The core layout every page shares: the header with its menu and Add button, the main area, the footer."""
    expect(page.locator("header .brand")).to_have_text("GarageBooks")
    expect(page.locator("header #site-menu")).to_be_attached()
    expect(page.locator("header a.add")).to_be_visible()
    expect(page.locator("main")).to_be_visible()
    expect(page.locator("footer")).to_contain_text("Documentation")
    expect(page).to_have_title(re.compile(r"· GarageBooks$"))
