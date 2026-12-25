"""Checking a bank statement against the expenses: upload a CSV, see which expense and car each line is, add the
fill-ups that are missing."""

import io
from datetime import date
from decimal import Decimal

import pytest

from garagebooks import statement
from tests.test_acar_import import preview_fields
from tests.test_app import ORIGIN, category_id, client, rows  # noqa: F401  (fixtures)

PAGE = "/import/statement"
CONFIRM = "/import/statement/confirm"


@pytest.fixture(autouse=True)
def petrol_car(admin):
    admin.execute("UPDATE garagebooks.car SET kind = 'ICE' WHERE id = 1")


def fill(admin, day, amount, litres=40, car=1, vendor="Shell", place=None):
    return admin.execute(
        "INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, litres, vendor, place) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (car, category_id(admin, "Fuel"), f"{day} 12:00+10", amount, litres, vendor, place)).fetchone()["id"]


def stored(admin, expense):
    return admin.execute("SELECT vendor, place, amount FROM garagebooks.expense WHERE id = %s", (expense,)).fetchone()


def upload(client, text):
    return client.post(PAGE, data={"file": (io.BytesIO(text.encode()), "statement.csv")}, headers=ORIGIN,
                       content_type="multipart/form-data")


def line(day, description, amount, category="Fuel"):
    return f"{day}\t{description}\t{category}\t{amount}\n"


def add(client, html, *ticked):
    data = preview_fields(html, CONFIRM)
    data.update({f"include_{n}": "on" for n in ticked})
    return client.post(CONFIRM, data=data, headers=ORIGIN)


# ---- reading the file ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "1/3/2026\tEG Group (Exampleton)\tFuel\t-$80.00\n",
    "Date,Amount,Description,Balance\n01/03/2026,-80.00,EG Group (Exampleton),1000.00\n",
    '01/03/2026,"-80.00","EG Group (Exampleton)","+1000.00"\n',
    "Date,Description,Debit,Credit\n2026-03-01,EG Group (Exampleton),80.00,\n",
    "1 Mar 2026;EG Group (Exampleton);-80.00\n",
], ids=["tabbed", "headed-with-balance", "headerless-with-balance", "debit-column", "semicolons"])
def test_the_common_bank_layouts_are_read(text):
    (found,) = statement.parse(text.encode()).lines
    assert (found.date, found.spent, found.description) == (date(2026, 3, 1), Decimal("80.00"), "EG Group (Exampleton)")


def test_money_in_is_not_a_spend_and_unreadable_rows_are_counted():
    read = statement.parse(b"1/3/2026\tRefund\t$5.00\n2/3/2026\tShell\t-$5.00\nnot a date\tx\t-$1.00\n")
    assert [line.spent for line in read.lines] == [Decimal("-5.00"), Decimal("5.00")] and read.unreadable == 1


def test_a_file_with_no_minus_signs_is_all_spending():
    assert [line.spent for line in statement.parse(b"1/3/2026,Shell,80.00\n").lines] == [Decimal("80.00")]


@pytest.mark.parametrize("data", [b"", b"just,some,words\n", b"\x00\x01\x02"], ids=["empty", "words", "binary"])
def test_a_file_that_is_no_statement_is_refused(data):
    with pytest.raises(statement.NotAStatement):
        statement.parse(data)


# ---- matching ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("paid, found", [("1/3/2026", True), ("4/3/2026", True), ("28/2/2026", True),
                                         ("5/3/2026", False), ("25/2/2026", False)],
                         ids=["same-day", "three-days-later", "day-before", "four-days-later", "four-days-before"])
def test_a_line_matches_an_expense_of_its_amount_within_three_days(client, admin, paid, found):
    expense = fill(admin, "2026-03-01", "80.00")
    html = upload(client, line(paid, "Shell (Exampleton)", "-$80.00")).data.decode()
    assert (f'href="/{expense}"' in html.split('id="matched"')[1].split("</table>")[0]
            if 'id="matched"' in html else False) is found
    assert rows(admin)[0]["amount"] == Decimal("80.00") and len(rows(admin)) == 1


def test_a_matched_line_names_the_expenses_car_and_each_expense_is_used_once(client, admin):
    fill(admin, "2026-03-01", "50.00")
    html = upload(client, line("2/3/2026", "Shell", "-$50.00") + line("3/3/2026", "Shell", "-$50.00")).data.decode()
    matched = html.split('id="matched"')[1].split("</table>")[0]
    assert matched.count("<tr") == 2 and "Test car" in matched          # the header and one line
    assert 'id="missing"' in html


def test_an_amount_that_is_nearly_right_is_shown_and_left_unticked(client, admin):
    expense = fill(admin, "2026-03-01", "80.50")
    html = upload(client, line("2/3/2026", "Shell", "-$80.00")).data.decode()
    missing = html.split('id="missing"')[1].split("</table>")[0]
    assert f'href="/{expense}"' in missing and "checked" not in missing


@pytest.mark.parametrize("paid, shown", [("2/3/2026", True), ("9/3/2026", False)], ids=["next-day", "a-week-later"])
def test_a_payment_beside_an_unclaimed_fill_up_of_another_amount_shows_it(client, admin, paid, shown):
    """The rest of a fill-up part paid by gift card looks like a fill-up of its own."""
    expense = fill(admin, "2026-03-01", "80.00")
    html = upload(client, line(paid, "Shell", "-$6.00")).data.decode()
    missing = html.split('id="missing"')[1].split("</table>")[0]
    assert (f'href="/{expense}"' in missing) is shown


@pytest.mark.parametrize("description, amount, why", [
    ("Woolworths Caltex Gift Card", "-$95.00", "gift card"),
    ("Airbnb - EV Charging", "-$12.00", "charging"),
    ("Example Family Fuel", "$30.00", "money in"),
], ids=["gift-card", "charging", "money-in"])
def test_lines_that_are_no_fill_up_are_not_offered(client, admin, description, amount, why):
    spend = line("3/3/2026", "Example Grocer", "-$1.00", "Groceries")     # so that minus means money out
    html = upload(client, line("2/3/2026", description, amount) + spend).data.decode()
    assert 'name="include_0"' not in html and why in html.split('id="other"')[1].lower()


def test_an_unmatched_line_that_is_not_fuel_is_only_listed(client):
    html = upload(client, line("2/3/2026", "Example Grocer", "-$80.00", "Groceries")).data.decode()
    assert 'name="include_0"' not in html and "Example Grocer" in html.split('id="other"')[1]


# ---- which car ------------------------------------------------------------------------------------------------------

def test_with_two_cars_the_one_with_fill_ups_near_the_date_is_chosen(client, admin):
    other = admin.execute("INSERT INTO garagebooks.car (name, kind) VALUES ('Old ute', 'ICE') RETURNING id").fetchone()["id"]
    fill(admin, "2026-03-01", "70.00")
    fill(admin, "2025-03-01", "70.00", car=other)
    html = upload(client, line("9/3/2025", "Shell", "-$60.00")).data.decode()
    assert preview_fields(html, CONFIRM)["car_id_0"] == str(other)


def test_an_electric_car_is_never_given_a_fill_up(client, admin):
    admin.execute("UPDATE garagebooks.car SET kind = 'BEV' WHERE id = 1")
    html = upload(client, line("9/3/2026", "Shell", "-$60.00")).data.decode()
    assert preview_fields(html, CONFIRM)["car_id_0"] == ""


# ---- adding ---------------------------------------------------------------------------------------------------------

def test_ticked_lines_are_added_with_the_business_as_vendor_and_the_suburb_as_location(client, admin):
    html = upload(client, line("9/3/2026", "EG Group (Exampleton)", "-$60.00")
                  + line("20/3/2026", "Shell", "-$70.00")).data.decode()
    assert rows(admin) == []
    resp = add(client, html, 0)
    assert resp.status_code == 303
    (saved,) = rows(admin)
    assert (saved["vendor"], saved["place"], saved["amount"], saved["car_id"]) == ("Ampol", "Exampleton", Decimal("60.00"), 1)
    assert saved["category_id"] == category_id(admin, "Fuel") and saved["litres"] is None
    assert saved["occurred_at"].strftime("%Y-%m-%d") == "2026-03-09" and "bank statement" in saved["notes"]
    assert "Added 1 fill-up" in client.get(resp.headers["Location"]).data.decode()


def test_adding_twice_adds_once(client, admin):
    html = upload(client, line("9/3/2026", "Shell", "-$60.00")).data.decode()
    add(client, html, 0)
    add(client, html, 0)
    assert len(rows(admin)) == 1


def test_the_next_fill_up_with_litres_is_marked_as_following_a_missed_one(client, admin):
    before, after = fill(admin, "2026-03-01", "70.00"), fill(admin, "2026-03-20", "75.00")
    later = fill(admin, "2026-04-01", "76.00")
    add(client, upload(client, line("9/3/2026", "Shell", "-$60.00")).data.decode(), 0)
    missed = {r["id"]: r["missed_fill"] for r in rows(admin)}
    assert (missed[before], missed[after], missed[later]) == (False, True, False)


def test_a_ticked_line_with_no_car_is_refused_and_nothing_saved(client, admin):
    admin.execute("UPDATE garagebooks.car SET kind = 'BEV' WHERE id = 1")
    resp = add(client, upload(client, line("9/3/2026", "Shell", "-$60.00")).data.decode(), 0)
    assert resp.status_code == 400 and "Choose a car." in resp.data.decode() and rows(admin) == []


@pytest.mark.parametrize("data, message", [(b"", "Choose"), (b"just words\n", "couldn&#39;t find")], ids=["none", "words"])
def test_a_bad_upload_says_why(client, data, message):
    resp = client.post(PAGE, data={"file": (io.BytesIO(data), "s.csv" if data else "")}, headers=ORIGIN,
                       content_type="multipart/form-data")
    assert resp.status_code == 400 and message in resp.data.decode()


def test_the_settings_sidebar_lists_it(client):
    menu = client.get("/settings").data.decode().split('class="settings-nav"')[1].split("</nav>")[0]
    assert 'href="/import/statement"' in menu


# ---- filling in the vendor and location of the expenses a line matched ----------------------------------------------

@pytest.mark.parametrize("description, vendor, place", [
    ("BP (Exampleton)", "BP", "Exampleton"),
    ("Caltex Woolworths (Sampleton)", "Ampol", "Sampleton"),
    ("7-eleven 1234 Exampleton", "7-Eleven", "Exampleton"),
    ("AMPOL EXAMPLETON 10000F 01JAN21 ATM000 07:00:00 0000 VISA AUD", "Ampol", "Exampleton"),
    ("SHELL COLES EXPRESS 1234 AU", "Shell", ""),
], ids=["brackets", "old-name", "store-number", "terminal-text", "brand-only"])
def test_a_matched_fill_up_with_no_vendor_or_place_is_offered_both(client, admin, description, vendor, place):
    fill(admin, "2026-03-01", "80.00", vendor=None)
    fields = preview_fields(upload(client, line("2/3/2026", description, "-$80.00")).data.decode(), CONFIRM)
    assert (fields["vendor_0"], fields["place_0"]) == (vendor, place)


def test_ticked_matches_get_the_blanks_filled_and_nothing_else_changed(client, admin):
    blank, named = fill(admin, "2026-03-01", "80.00", vendor=None), fill(admin, "2026-03-10", "60.00", vendor="Old Name", place="1 A Road, Elsewhere QLD")
    html = upload(client, line("2/3/2026", "BP (Exampleton)", "-$80.00") + line("11/3/2026", "BP (Exampleton)", "-$60.00")).data.decode()
    assert 'name="include_0"' in html and 'checked' in html.split('id="matched"')[1]
    resp = add(client, html, 0, 1)
    assert resp.status_code == 303
    assert (stored(admin, blank)["vendor"], stored(admin, blank)["place"]) == ("BP", "Exampleton, QLD")     # the other place ends in QLD
    assert (stored(admin, named)["vendor"], stored(admin, named)["place"]) == ("Old Name", "1 A Road, Elsewhere QLD")
    assert "Filled in the vendor or location of 1 fill-up" in client.get(resp.headers["Location"]).data.decode()


def test_the_suburb_takes_the_state_the_other_places_have(client, admin):
    fill(admin, "2026-02-01", "50.00", place="12 Example Road, Exampleton QLD 4000")
    fill(admin, "2026-03-01", "80.00", vendor=None)
    fields = preview_fields(upload(client, line("2/3/2026", "BP (Exampleton)", "-$80.00")).data.decode(), CONFIRM)
    assert fields["place_0"] == "Exampleton, QLD"


def test_an_unticked_match_is_left_alone(client, admin):
    expense = fill(admin, "2026-03-01", "80.00", vendor=None)
    add(client, upload(client, line("2/3/2026", "BP (Exampleton)", "-$80.00")).data.decode())
    assert stored(admin, expense)["vendor"] is None


# ---- fill-ups of a car that isn't here ---------------------------------------------------------------------------------

def test_no_missing_payment_is_ticked_to_start_with_and_there_are_buttons_for_all_of_them(client):
    html = upload(client, line("9/3/2026", "Shell", "-$60.00")).data.decode()
    assert "checked" not in html.split('id="missing"')[1].split("</table>")[0]
    assert 'data-tick-all="#missing"' in html and 'data-untick-all="#missing"' in html
