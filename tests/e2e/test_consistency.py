"""One look across the app: on a desktop every page shares the header's left edge and gutters, and none scrolls sideways.

The page width is set per kind of page (full width, a narrow column, the settings layout), so these run every
primary page at several desktop widths and compare them, rather than checking one page's own CSS.
"""

import pytest

from tests.e2e.test_pages import PAGES

WIDTHS = [1280, 1920, 2560]
GUTTER_PX = 20        # 1.25rem, the padding of the header bar, the page and the footer


def measure(page):
    """Left edge of each part of the layout, and whether the page is wider than the window."""
    return page.evaluate("""() => {
        const left = sel => { const e = document.querySelector(sel); return e ? Math.round(e.getBoundingClientRect().left) : null; };
        const box = sel => { const r = document.querySelector(sel).getBoundingClientRect(); return [Math.round(r.left), Math.round(r.right)]; };
        return {
            brand: left('header .brand'), content: left('main > :first-child'), footer: left('footer > *'),
            main: box('main'), bar: box('header .bar'), foot: box('footer'),
            wide: document.documentElement.scrollWidth - window.innerWidth,
        };
    }""")


@pytest.mark.parametrize("width", WIDTHS)
def test_every_page_lines_up_with_the_header(page, demo, live_server, width):
    """Logo, the page's first content (the settings sidebar, or the heading) and footer start at the same left edge, one gutter in, whatever the kind of page."""
    page.set_viewport_size({"width": width, "height": 900})
    off = []
    for path, _ in PAGES:
        page.goto(live_server + path)
        m = measure(page)
        if {m["brand"], m["content"], m["footer"]} != {GUTTER_PX}:
            off.append(f"{path}: logo {m['brand']}px, content {m['content']}px, footer {m['footer']}px")
    assert not off, "pages whose content or footer does not start at the logo's edge:\n" + "\n".join(off)


@pytest.mark.parametrize("width", WIDTHS)
def test_no_page_scrolls_sideways_on_a_desktop(page, demo, live_server, width):
    page.set_viewport_size({"width": width, "height": 900})
    wide = []
    for path, _ in PAGES:
        page.goto(live_server + path)
        if (over := measure(page)["wide"]) > 0:
            wide.append(f"{path}: {over}px wider than the window")
    assert not wide, "\n".join(wide)


@pytest.mark.parametrize("width", WIDTHS)
def test_header_page_and_footer_share_the_same_width(page, demo, live_server, width):
    """The header bar, page area and footer span the same edges (a page may be a narrower column, never wider)."""
    page.set_viewport_size({"width": width, "height": 900})
    off = []
    for path, _ in PAGES:
        page.goto(live_server + path)
        m = measure(page)
        if m["bar"] != m["foot"] or m["main"][0] != m["bar"][0] or m["main"][1] > m["bar"][1]:
            off.append(f"{path}: header {m['bar']}, page {m['main']}, footer {m['foot']}")
    assert not off, "\n".join(off)


def test_the_full_width_pages_fill_the_screen_up_to_the_gutters(page, demo, live_server):
    """The expense list uses the room there is: its content runs from one gutter to the other at any width."""
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        page.goto(live_server + "/")
        left, right = page.evaluate("""() => { const r = document.querySelector('main h1').closest('main').getBoundingClientRect();
            const s = getComputedStyle(document.querySelector('main')); return [r.left + parseFloat(s.paddingLeft), r.right - parseFloat(s.paddingRight)]; }""")
        assert (round(left), round(right)) == (GUTTER_PX, width - GUTTER_PX)


@pytest.mark.parametrize(("path", "cap_rem"), [("/cars", 42), ("/reminders", 42), ("/settings", 66)])
def test_reading_pages_keep_a_readable_column(page, demo, live_server, path, cap_rem):
    """A column page is not stretched across a wide screen: it keeps its own width, on the left."""
    page.set_viewport_size({"width": 2560, "height": 900})
    page.goto(live_server + path)
    left, right = measure(page)["main"]
    assert left == 0
    assert right - left == cap_rem * 16
