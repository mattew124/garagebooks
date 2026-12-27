"""Screenshots of the app's own pages for the documentation, from the invented data in tests/e2e/seed.py.

Always runs (so the pages are proven to draw), writing to .dev/e2e-screenshots. With E2E_SCREENSHOTS_DIR set
(the *Docs screenshots* workflow does, for `make release-prep`) the same files are written there instead. Same viewport,
same data, fixed dates and times: an unchanged page gives the same bytes.

Not here: the Grafana dashboard, the OneDrive picker and the import preview, which need a whole stack
(`scripts/dev.sh demo screenshots`). The OneDrive card is removed before the Invoice storage shot: it carries
Microsoft's logo, which their brand terms don't allow in published material (docs/development.md).
"""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import expect_layout

OUT = Path(os.environ.get("E2E_SCREENSHOTS_DIR") or Path(__file__).resolve().parents[2] / ".dev" / "e2e-screenshots")

# file name, path, full page?
SHOTS = [
    ("expense-list-rows", "/", False),
    ("expense-form", "/new", False),
    ("settings-page", "/settings", True),
    ("storage-page", "/storage", True),
    ("cars-page", "/cars", True),
    ("categories-page", "/categories", True),
    ("reminders-page", "/reminders", True),
    ("history-page", "/history", False),
    ("vendor-names", "/settings/vendors", True),
    ("claim-settings", "/settings/claims", True),
    ("setup-fees-page", "/setup-fees", True),
]


@pytest.fixture(autouse=True)
def out_dir():
    OUT.mkdir(parents=True, exist_ok=True)


@pytest.fixture()
def fixed_history(admin, demo):
    """The change history at a fixed time. Its rows are stamped as the data loads, and the table is append-only."""
    admin.execute("ALTER TABLE garagebooks.change_log DISABLE TRIGGER append_only")
    admin.execute("UPDATE garagebooks.change_log SET changed_at = '2026-03-02 09:30+10'")
    admin.execute("ALTER TABLE garagebooks.change_log ENABLE TRIGGER append_only")


def settle(page):
    page.wait_for_load_state("networkidle")
    page.evaluate("document.fonts.ready")


@pytest.mark.parametrize(("name", "path", "full"), SHOTS, ids=[s[0] for s in SHOTS])
def test_screenshot(page, fixed_history, live_server, name, path, full):
    page.goto(live_server + path)
    expect_layout(page)
    if name == "storage-page":
        page.evaluate("document.querySelector('#onedrive')?.remove(); document.querySelector('#microsoft')?.remove()")
    if name == "settings-page":     # this run's address is no use to a reader: show an example one, unsaved
        for field, value in (("grafana_url", "https://teslamate.example.com/grafana/d/garagebooks-tco/cost-of-ownership"),
                             ("app_url", "https://teslamate.example.com/garagebooks/")):
            if page.locator(f"[name={field}]").count():
                page.fill(f"[name={field}]", value)
    if name == "expense-form":      # it opens at the current date and time
        page.fill("form [name=date]", "2026-03-02")
        page.fill("form [name=time]", "09:30")
        page.evaluate("document.activeElement.blur()")
    settle(page)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=full, animations="disabled", caret="hide")


def test_tiles_screenshot(page, demo, live_server):
    page.goto(live_server + "/")
    page.click("[data-view-choice=tiles]")
    expect(page.locator("html")).to_have_attribute("data-view", "tiles")
    settle(page)
    page.screenshot(path=str(OUT / "expense-list-tiles.png"), animations="disabled", caret="hide")
    page.evaluate("localStorage.clear()")
