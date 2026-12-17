"""One look across the app: on a desktop every page is centred in the same container, and none scrolls sideways.

The page width is set per kind of page (full width, a narrow column, the settings layout), so these run every
primary page at several desktop widths and compare them, rather than checking one page's own CSS.
"""

import pytest

from tests.e2e.test_pages import PAGES

WIDTHS = [1280, 1920, 2560]
PAGE_MAX_PX = 90 * 16       # --page-max: the container the header, page and footer share


def measure(page):
    """The box of each part of the layout (left, right), and how far the page or the list overflows the window."""
    return page.evaluate("""() => {
        const box = sel => { const e = document.querySelector(sel); if (!e) return null; const r = e.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right)]; };
        const wrap = document.querySelector('.table-wrap');
        return {
            width: window.innerWidth, bar: box('header .bar'), main: box('main'), foot: box('footer'),
            page_over: document.documentElement.scrollWidth - window.innerWidth,
            list_over: wrap ? wrap.scrollWidth - wrap.clientWidth : 0,
        };
    }""")


def centred(box, width):
    return abs(box[0] - (width - box[1])) <= 1


@pytest.mark.parametrize("width", WIDTHS)
def test_header_page_and_footer_are_centred_in_one_container(page, demo, live_server, width):
    """The header bar and the footer are the same box, and the page is that box or a narrower column centred in it."""
    page.set_viewport_size({"width": width, "height": 900})
    off = []
    for path, _ in PAGES:
        page.goto(live_server + path)
        m = measure(page)
        container = min(width, PAGE_MAX_PX)
        if (m["bar"] != m["foot"] or m["bar"][1] - m["bar"][0] != container or not centred(m["bar"], width)
                or not centred(m["main"], width) or m["main"][1] - m["main"][0] > container):
            off.append(f"{path}: header {m['bar']}, page {m['main']}, footer {m['foot']}")
    assert not off, "pages that are not centred in the shared container:\n" + "\n".join(off)


@pytest.mark.parametrize("width", WIDTHS)
def test_no_page_scrolls_sideways_on_a_desktop(page, demo, live_server, width):
    """Neither the page nor the expense list scrolls sideways at a desktop width."""
    page.set_viewport_size({"width": width, "height": 900})
    wide = []
    for path, _ in PAGES:
        page.goto(live_server + path)
        m = measure(page)
        if m["page_over"] > 0 or m["list_over"] > 0:
            wide.append(f"{path}: page {m['page_over']}px, list {m['list_over']}px too wide")
    assert not wide, "\n".join(wide)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_expense_list_fills_the_container(page, demo, live_server, width):
    """The expense list uses the room there is, up to the shared container's width."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(live_server + "/")
    left, right = measure(page)["main"]
    assert right - left == min(width, PAGE_MAX_PX)


@pytest.mark.parametrize(("path", "column_rem"), [("/cars", 42), ("/reminders", 42), ("/settings", 66)])
def test_reading_pages_keep_a_readable_column(page, demo, live_server, path, column_rem):
    """A column page is not stretched across a wide screen: it keeps its own width, centred."""
    page.set_viewport_size({"width": 2560, "height": 900})
    page.goto(live_server + path)
    m = measure(page)
    assert m["main"][1] - m["main"][0] == column_rem * 16
    assert centred(m["main"], 2560)
