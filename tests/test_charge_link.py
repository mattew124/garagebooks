"""A charging receipt that isn't Tesla's (AmpCharge, say) is linked to the TeslaMate charge of its day when exactly one
fits, so its row shows a Charge link like a Tesla receipt's. Only the link is made: the amount stays, and TeslaMate's
cost is never written (that is the Tesla invoice sync's alone)."""

from decimal import Decimal

import pytest

from tests.test_app import category_id, rows
from tests.test_import_merge import post, stocked  # noqa: F401  (stocked: fixture)
from tests.test_local import app_for, client, root  # noqa: F401  (fixtures)
from tests.test_tesla import teslamate_charge

pytestmark = pytest.mark.teslamate

# Brisbane is UTC+10, so the 24th there runs from 14:00 UTC on the 23rd.
ON_THE_DAY = "2026-10-24 01:00:00"


def import_charge(client, admin, category="Charging"):
    return post(client, admin, files=("invoice.pdf",), category_id_0=str(category_id(admin, category)))


@pytest.mark.parametrize(("charges", "linked", "why"), [
    pytest.param([ON_THE_DAY], True, "the-one-charge-that-day", id="one-charge"),
    pytest.param(["2026-10-23 15:00:00"], True, "after-midnight-in-brisbane", id="late-start-is-still-the-day-here"),
    pytest.param([ON_THE_DAY, "2026-10-24 09:00:00"], False, "two-charges-cannot-be-told-apart", id="two-charges"),
    pytest.param(["2026-10-25 01:00:00"], False, "another-day", id="other-day"),
    pytest.param([], False, "no-charge", id="no-charge"),
])
def test_a_charging_receipt_links_to_its_days_one_charge(stocked, admin, charges, linked, why):
    ids = [teslamate_charge(admin, start=s) for s in charges]
    import_charge(stocked, admin)
    [e] = rows(admin)
    assert e["teslamate_charge_id"] == (ids[0] if linked else None), why
    assert e["amount"] == Decimal("300.00")
    assert all(c["cost"] is None for c in admin.execute("SELECT cost FROM charging_processes").fetchall())


def test_a_charge_that_another_expense_has_is_not_linked_twice(stocked, admin):
    taken = teslamate_charge(admin, start=ON_THE_DAY)
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, teslamate_charge_id) "
                  "VALUES (1, %s, '2026-10-24 03:00+00', 0, %s)", (category_id(admin, "Charging"), taken))
    import_charge(stocked, admin)
    assert [e["teslamate_charge_id"] for e in rows(admin)] == [taken, None]


def test_an_expense_that_is_not_charging_is_not_linked(stocked, admin):
    teslamate_charge(admin, start=ON_THE_DAY)
    import_charge(stocked, admin, category="Service")
    assert rows(admin)[0]["teslamate_charge_id"] is None


def test_the_list_shows_the_charge_link(stocked, admin):
    admin.execute("UPDATE garagebooks.setting SET grafana_url = 'https://example.com/grafana/d/garagebooks-tco'")
    tm_id = teslamate_charge(admin, start=ON_THE_DAY)
    import_charge(stocked, admin)
    assert f"var-charging_process_id={tm_id}" in stocked.get("/").get_data(as_text=True)


def test_the_expense_page_links_to_the_charges_own_times(stocked, admin):
    """The page for one expense opens Charge Details on the charge's start to end (ten minutes either side), as the list
    and the edit form do, not on a window round the invoice's date."""
    admin.execute("UPDATE garagebooks.setting SET grafana_url = 'https://example.com/grafana/d/garagebooks-tco'")
    tm_id = teslamate_charge(admin, start="2026-10-24 01:00:00")
    admin.execute("UPDATE charging_processes SET end_date = '2026-10-24 02:30:00' WHERE id = %s", (tm_id,))
    import_charge(stocked, admin)
    [e] = rows(admin)
    page = stocked.get(f"/{e['id']}").get_data(as_text=True)
    # 00:50 to 02:40 UTC on 24 Oct 2026
    assert "from=1792803000000&amp;to=1792809600000" in page, page
