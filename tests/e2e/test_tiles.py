"""The expense list's tiles, on the All page and the Claims page, hold what a real list holds: a Tesla site's long
address and the note checking its invoice. Nothing in a tile may be cut off or squashed, at any width. The Claims page
runs with a stand-in connector, and lists only what can be, or has been, claimed."""

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import expect_layout
from tests.fake_connector import TOKEN, Fake

SITE = "Tesla 50 Example Road, Exampleville Queensland 4000"

# Which cells of the list's tiles hold more than they can show, and how narrow the vendor's has become.
SQUASHED = """() => [...document.querySelectorAll('.expense-table:not(.history-table) tbody tr')].flatMap(row =>
  [...row.querySelectorAll('td')].filter(td => td.offsetParent && (td.scrollWidth > td.clientWidth + 1
      || (td.classList.contains('vendor') && td.clientWidth < 90)))
    .map(td => `${td.className} ${td.clientWidth}px (needs ${td.scrollWidth}px): ${td.textContent.trim().slice(0, 40)}`))"""


@pytest.fixture()
def connector(monkeypatch):
    server = Fake()
    monkeypatch.setenv("CLAIMS_CONNECTOR_URL", server.start())
    monkeypatch.setenv("CLAIMS_CONNECTOR_TOKEN", TOKEN)
    yield server
    server.stop()


@pytest.fixture()
def live_server(connector, live_server):      # the app reads the connector's address as it starts
    return live_server


@pytest.fixture()
def charges(admin, demo):
    """A lease on the first car and two Tesla site charges in it, each with its invoice's note, a PDF and a TeslaMate
    charge to link to: one that cost money (claimable) and one that cost nothing (not), the latter too far from any
    odometer reading to estimate one. Reminders are overdue, so the header carries its badge.
    -> (claimable id, ineligible id)."""
    admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency)"
                  " VALUES (1, 'Example Finance', '2025-01-01', '2028-01-01', 36, 'fortnightly')")
    before = admin.execute("SELECT grafana_url FROM garagebooks.setting WHERE id = 1").fetchone()["grafana_url"]
    admin.execute("UPDATE garagebooks.setting SET grafana_url = 'https://grafana.example/d/garagebooks-tco' WHERE id = 1")
    for title in ("Wiper blades", "Cabin filter", "Brake fluid"):
        admin.execute("INSERT INTO garagebooks.reminder (car_id, title, due_date) VALUES (1, %s, '2020-01-01')", (title,))
    ids = []
    for n, (amount, day) in enumerate((("9.23", "2025-12-01"), ("0.00", "2026-06-01"))):
        eid = admin.execute(
            "INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor, invoice_url,"
            " teslamate_charge_id) SELECT 1, id, %s::date + time '12:00', %s, %s, 'https://example.com/invoice.pdf', %s"
            " FROM garagebooks.category WHERE name = 'Charging' RETURNING id", (day, amount, SITE, n + 1)).fetchone()["id"]
        admin.execute("INSERT INTO garagebooks.tesla_charge (session_id, car_id, started_at, amount, currency, expense_id,"
                      " corrected_from) VALUES (%s, 1, '2025-12-01 04:00+00', 9.23, 'AUD', %s, 8.39)", (f"session-{n}", eid))
        ids.append(eid)
    yield tuple(ids)
    admin.execute("DELETE FROM garagebooks.tesla_charge")
    admin.execute("DELETE FROM garagebooks.lease")
    admin.execute("UPDATE garagebooks.setting SET grafana_url = %s WHERE id = 1", (before,))


@pytest.mark.parametrize("width", [320, 390, 1280], ids=["small-phone", "phone", "desktop"])
@pytest.mark.parametrize("path", ["/", "/claims"], ids=["all", "claims"])
def test_nothing_in_a_tile_is_squashed_or_off_the_screen(page, charges, live_server, path, width):
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server + path)
    expect_layout(page)
    page.click("[data-view-choice=tiles]")
    tile = page.locator(f"tr[data-expense='{charges[0]}']")
    expect(tile.locator(".charge-check")).to_be_visible()
    assert page.evaluate(SQUASHED) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "the page scrolls sideways"


def test_the_claims_page_leaves_out_what_cannot_be_claimed(page, charges, live_server):
    claimable, free = charges
    page.goto(live_server + "/claims")
    expect(page.locator(f"tr[data-expense='{claimable}']")).to_be_visible()
    expect(page.locator(f"tr[data-expense='{free}']")).to_have_count(0)
    expect(page.locator(".expense-table tr[data-state='blocked']")).to_have_count(0)
    page.goto(live_server + "/")                                        # the All page still lists everything
    expect(page.locator(f"tr[data-expense='{free}']")).to_be_visible()
