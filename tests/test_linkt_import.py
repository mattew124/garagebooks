"""Importing a Linkt history CSV: upload, preview, confirm."""

import io
import re
from pathlib import Path

import pytest

from tests.test_app import ORIGIN, category_id, client, rows  # noqa: F401  (fixtures)
from tests.test_acar_import import preview_fields, tick_all

FIXTURES = Path(__file__).parent / "fixtures"
CONFIRM = "/import/linkt/confirm"


@pytest.fixture(autouse=True)
def no_tolls_category(admin):
    """Tolls is made by the import (or by a test), and removed again so no other test sees it."""
    yield
    admin.execute("DELETE FROM garagebooks.expense WHERE category_id IN (SELECT id FROM garagebooks.category WHERE name = 'Tolls')")
    admin.execute("DELETE FROM garagebooks.category WHERE name = 'Tolls'")


def upload(client, data=None, **over):
    data = (FIXTURES / "linkt-history.csv").read_bytes() if data is None else data
    return client.post("/import/linkt", data={"file": (io.BytesIO(data), "History.csv"), **over},
                       headers=ORIGIN, content_type="multipart/form-data")


def confirmed(client, admin):
    resp = client.post(CONFIRM, data=tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm")), headers=ORIGIN)
    assert resp.status_code == 303
    return resp


def test_the_upload_page_asks_for_a_file_and_a_car(client):
    html = client.get("/import/linkt").data.decode()
    assert 'name="file"' in html and 'name="car_id"' not in html and "the car you owned on its date" in html
    assert 'class="drop" id="linkt-drop" data-drop-ext=".csv"' in html


def test_the_cars_page_links_to_it(client):
    assert 'href="/import/linkt"' in client.get("/cars").data.decode()


def test_the_preview_lists_every_cost_oldest_first_and_saves_nothing(client, admin):
    resp = upload(client)
    html = resp.data.decode()
    assert resp.status_code == 200
    dates = re.findall(r'name="date_\d+" value="([\d-]+)"', html)
    assert dates == sorted(dates) and len(dates) == 8
    assert "Example Motorway" in html and "3.75" in html and "-1.50" in html
    assert "Left out: 2 payments, 1 account change and 1 row with a date or amount it couldn&#39;t read" in html
    assert rows(admin) == []


def test_the_category_to_be_made_is_offered_and_said(client):
    html = upload(client).data.decode()
    assert "Tolls (new category)" in html and 'name="proposed_category"' in html and "made when" in html


def test_an_existing_tolls_category_is_chosen_for_every_row(client, admin):
    made = admin.execute("INSERT INTO garagebooks.category (name, kind) VALUES ('Tolls', 'running') RETURNING id").fetchone()["id"]
    html = upload(client).data.decode()
    assert "proposed_category" not in html and "(new category)" not in html
    fields = preview_fields(html, "/import/linkt/confirm")
    assert {fields[f"category_id_{n}"] for n in range(8)} == {str(made)}


def test_confirming_saves_the_ticked_rows_in_the_chosen_car_in_local_time(client, admin):
    resp = confirmed(client, admin)
    assert "from=linkt" in resp.headers["Location"] and "new_category=Tolls" in resp.headers["Location"]
    saved = rows(admin)
    tolls = category_id(admin, "Tolls")
    assert len(saved) == 8 and {r["car_id"] for r in saved} == {1} and {r["category_id"] for r in saved} == {tolls}
    (tunnel,) = [r for r in saved if str(r["amount"]) == "7.30"]
    assert tunnel["vendor"] == "Example Tunnel" and "Tunnel East" in tunnel["notes"] and "tag 10000000001" in tunnel["notes"]
    assert tunnel["occurred_at"].strftime("%Y-%m-%d %H:%M") == "2026-03-01 01:40"      # 11:40 in Brisbane, as UTC
    assert tunnel["odometer_km"] is None
    assert sorted(str(r["amount"]) for r in saved if r["vendor"] == "Linkt") == ["-1.50", "0.10"]


def test_the_message_after_importing_says_what_was_made(client, admin):
    resp = client.get(confirmed(client, admin).headers["Location"])
    assert "Imported 8 tolls from Linkt. Created the category Tolls." in resp.data.decode().replace("&#39;", "'")


def test_untouched_rows_are_not_saved(client, admin):
    data = preview_fields(upload(client).data.decode(), "/import/linkt/confirm")
    resp = client.post(CONFIRM, data=data, headers=ORIGIN)
    assert resp.status_code == 400 and "Tick at least one" in resp.data.decode()
    assert rows(admin) == []


def test_a_ticked_row_with_no_category_is_refused_with_the_page_kept(client, admin):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    data["category_id_1"] = ""
    resp = client.post(CONFIRM, data=data, headers=ORIGIN)
    html = resp.data.decode()
    assert resp.status_code == 400 and "Choose a category" in html and 'id="error-summary"' in html
    assert rows(admin) == [] and html.count('name="date_') == 8


def test_importing_again_flags_what_is_saved_and_unticks_it(client, admin):
    confirmed(client, admin)
    html = upload(client).data.decode()
    assert html.count("Possible duplicate") == 8 and "checked" not in re.findall(r'<input type="checkbox" name="include_0"[^>]*>', html)[0]


def test_a_double_submit_saves_once(client, admin):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    client.post(CONFIRM, data=data, headers=ORIGIN)
    again = client.post(CONFIRM, data=data, headers=ORIGIN)
    assert len(rows(admin)) == 8 and "skipped=8" in again.headers["Location"]


@pytest.mark.parametrize(("data", "message"), [
    (b"", "Choose the CSV file"),
    (b"not a history", "doesn't look like a Linkt history"),
    (b"x" * (5 * 1024 * 1024 + 1), "too large"),
], ids=["empty", "wrong file", "too large"])
def test_a_bad_file_is_refused_with_a_sentence(client, data, message):
    resp = upload(client, data)
    assert resp.status_code == 400 and message in resp.data.decode().replace("&#39;", "'")


def test_a_ticked_row_must_have_a_car(client, admin):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    data["car_id_4"] = ""
    resp = client.post(CONFIRM, data=data, headers=ORIGIN)
    assert resp.status_code == 400 and "Choose a car" in resp.data.decode() and rows(admin) == []


def test_a_file_with_no_costs_says_so(client):
    only_payments = b'"Start Date","End Date","Type","Details","LPN","Tag number","Fleet ID","Vehicle class","Amount"\n"01/03/2026 00:17","","Payments","Direct Debit","","","","","10"\n'
    html = upload(client, only_payments).data.decode()
    assert "There are no tolls in that file" in html and "1 payment" in html


def test_a_wrong_amount_or_date_is_said_by_row(client, admin):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    data["amount_2"], data["date_3"] = "abc", ""
    html = client.post(CONFIRM, data=data, headers=ORIGIN).data.decode()
    assert "2 rows need fixing" in html and 'href="#row-2"' in html and 'href="#row-3"' in html
    assert rows(admin) == []


# ---- more than one car: the car owned on the day -----------------------------------------------------------------

def own(admin, car_id, bought):
    """Say a car was bought on `bought` (its Initial purchase expense), as the Cars page does."""
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) VALUES (%s, %s, %s, 20000)",
                  (car_id, category_id(admin, "Initial purchase"), bought))


@pytest.fixture()
def second_car(admin):
    """The test car is bought on 1 January 2026 and sold on 9 March; a second is bought on 10 March."""
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Second car', 'ICE')")
    own(admin, 1, "2026-01-01 12:00+10")
    own(admin, 2, "2026-03-10 12:00+10")
    admin.execute("UPDATE garagebooks.car SET sold_at = '2026-03-09 00:00+10', sale_price = 1000 WHERE id = 1")
    yield
    admin.execute("DELETE FROM garagebooks.expense WHERE car_id = 2")
    admin.execute("DELETE FROM garagebooks.car WHERE id = 2")
    admin.execute("UPDATE garagebooks.car SET sold_at = NULL, sale_price = NULL WHERE id = 1")


def test_each_toll_is_for_the_car_owned_on_its_day(client, admin, second_car):
    data = preview_fields(upload(client).data.decode(), "/import/linkt/confirm")
    cars = {data[f"date_{n}"]: data[f"car_id_{n}"] for n in range(8)}
    assert cars["2026-02-10"] == cars["2026-03-01"] == "1"
    assert cars["2026-03-16"] == cars["2026-03-18"] == "2"
    client.post(CONFIRM, data=tick_all(data), headers=ORIGIN)
    tolls = admin.execute("SELECT car_id, count(*) AS n FROM garagebooks.expense e JOIN garagebooks.category k ON k.id = e.category_id "
                          "WHERE k.name = 'Tolls' GROUP BY car_id ORDER BY car_id").fetchall()
    assert [(r["car_id"], r["n"]) for r in tolls] == [(1, 4), (2, 4)]


def test_duplicates_are_looked_for_in_the_cars_own_expenses(client, admin, second_car):
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) VALUES (2, %s, '2026-03-18 17:05+10', 3.75)",
                  (category_id(admin, "Tyres"),))
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) VALUES (1, %s, '2026-03-18 17:05+10', 2.25)",
                  (category_id(admin, "Tyres"),))      # another car's, and not a toll's amount for it: neither is flagged
    html = upload(client).data.decode()
    assert html.count("Possible duplicate") == 1


@pytest.fixture()
def bought_late(admin):
    """The test car is bought on 1 March 2026: the tolls before that are from no car here."""
    own(admin, 1, "2026-03-01 00:00+10")


def test_tolls_from_before_any_car_say_so_and_offer_a_new_car_unticked(client, admin, bought_late):
    html = upload(client).data.decode()
    assert "2 tolls are" in html and "2026-02-10" in html and 'id="new-car"' in html and "New car (set up above)" in html
    data = preview_fields(html, "/import/linkt/confirm")
    assert [data[f"car_id_{n}"] for n in range(2)] == ["new"] * 2 and data["car_id_2"] == "1"
    assert not re.search(r'name="include_0"[^>]*checked', html) and re.search(r'name="include_2"[^>]*checked', html)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.car").fetchone()["n"] == 1


def test_a_new_car_is_made_when_a_toll_for_it_is_ticked(client, admin, bought_late):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    data.update(car_name="Old wagon", car_kind="ICE")
    resp = client.post(CONFIRM, data=data, headers=ORIGIN)
    assert resp.status_code == 303 and "new_car=Old+wagon" in resp.headers["Location"]
    made = admin.execute("SELECT id, kind FROM garagebooks.car WHERE name = 'Old wagon'").fetchone()
    assert made["kind"] == "ICE"
    assert [r["car_id"] for r in rows(admin)].count(made["id"]) == 2
    assert len([r for r in rows(admin) if r["car_id"] == 1 and str(r["amount"]) != "20000.00"]) == 6
    admin.execute("DELETE FROM garagebooks.expense WHERE car_id = %s", (made["id"],))
    admin.execute("DELETE FROM garagebooks.car WHERE id = %s", (made["id"],))


def test_a_new_car_with_no_details_is_refused_and_nothing_is_saved(client, admin, bought_late):
    data = tick_all(preview_fields(upload(client).data.decode(), "/import/linkt/confirm"))
    resp = client.post(CONFIRM, data=data, headers=ORIGIN)
    html = resp.data.decode()
    assert resp.status_code == 400 and "Enter the make and model, or a name for the car." in html
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.car").fetchone()["n"] == 1
    assert len(rows(admin)) == 1     # only the purchase


def test_a_new_car_is_not_made_when_no_ticked_toll_is_for_it(client, admin, bought_late):
    data = preview_fields(upload(client).data.decode(), "/import/linkt/confirm")
    data["include_2"] = "on"
    assert client.post(CONFIRM, data=data, headers=ORIGIN).status_code == 303
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.car").fetchone()["n"] == 1
