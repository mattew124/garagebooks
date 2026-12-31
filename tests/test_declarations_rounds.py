"""Declarations for several cars, by FBT year: when one is due, what it carries on from, what is left alone, and the
Microsoft permissions they need. All values invented."""

import html
import json
from datetime import date, datetime, time, timedelta
from urllib.parse import parse_qs, urlparse

import psycopg
import pytest

from garagebooks import db, declarations, declfolder, jobs, pdfform, storage
from tests.forms import form
from tests.test_declarations import (BRISBANE, NOW, attachments, client, configure, connect_mailbox,  # noqa: F401
                                     ctx_of, folder as connect_drive, graph, per_km_lease, reading, ready, sent_said, states, values)
from tests.test_claims import ORIGIN, lease as add_lease
from tests.test_import import FILES, TEXT, choose_folder, client as import_client, ms, sign_in  # noqa: F401
from tests.test_onedrive import CHILDREN, FOLDERS, app_for, start_sign_in  # noqa: F401
from tests.test_sources import start


@pytest.mark.parametrize(("at", "sends"), [
    pytest.param(datetime(2026, 5, 14, 23, 49), False, id="due-date-before-the-time"),
    pytest.param(datetime(2026, 5, 15, 23, 49), False, id="a-minute-early"),
    pytest.param(datetime(2026, 5, 15, 23, 50), True, id="at-the-moment"),
    pytest.param(datetime(2026, 5, 16, 0, 10), True, id="next-morning"),
    pytest.param(datetime(2026, 5, 20, 10, 0), True, id="days-later"),
])
def test_due_is_a_moment_not_a_time_of_day(ready, admin, graph, monkeypatch, at, sends):
    configure(admin, send_after=time(23, 50))          # due 15 May (1 May + 14 days) at 23:50
    reading(admin, date(2026, 5, 14), 10_400)
    monkeypatch.setattr(declarations, "now_here", lambda _ctx: at.replace(tzinfo=BRISBANE))
    declarations.scheduled(ready)
    assert len(graph.sent) == (1 if sends else 0)


# ---- the claim method, per car and FBT year -------------------------------------------------------------------------

def method(admin, year, car=1):
    return admin.execute("SELECT garagebooks.charging_method(%s, %s) AS m", (car, year)).fetchone()["m"]


def test_a_year_with_no_choice_follows_the_latest_earlier_one_and_starts_as_actual_cost(admin):
    assert method(admin, 2025) == "actual"
    admin.execute("INSERT INTO garagebooks.car_charging_method VALUES (1, 2024, 'per_km'), (1, 2026, 'actual')")
    assert [method(admin, y) for y in range(2023, 2028)] == ["actual", "per_km", "per_km", "actual", "actual"]


def chosen(conn):
    return {(r["car_id"], r["fbt_year"]): r["method"]
            for r in conn.execute("SELECT * FROM garagebooks.car_charging_method")}


def test_the_lease_tick_and_the_single_cars_settings_move_over_once(empty_db, monkeypatch):
    start(empty_db, monkeypatch)
    with psycopg.connect(empty_db, row_factory=db.dict_row, autocommit=True) as conn:
        conn.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (7, 'Invented', 'BEV')")
        for begin, end, ticked in (("2022-05-01", "2023-03-31", False), ("2023-04-01", "2025-03-31", True)):
            conn.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months,"
                         " pay_frequency, charging_reimbursed) VALUES (7, 'Example Finance', %s, %s, 12, 'weekly', %s)",
                         (begin, end, ticked))
        conn.execute("UPDATE garagebooks.setting SET charging_method_migrated = false")
        conn.execute("UPDATE garagebooks.declaration_setting SET car_id = 7, folder_id = 'F', folder_path = '/Old',"
                     " previous_date = '2025-01-02', previous_odometer = 1234")
    start(empty_db, monkeypatch)
    with psycopg.connect(empty_db, row_factory=db.dict_row, autocommit=True) as conn:
        assert chosen(conn) == {(7, 2022): "actual", (7, 2023): "per_km", (7, 2024): "per_km"}
        (car,) = db.declaration_cars(conn)
        assert (car["car_id"], car["folder_path"], car["previous_odometer"]) == (7, "/Old", 1234)
        conn.execute("UPDATE garagebooks.car_charging_method SET method = 'actual' WHERE fbt_year = 2023")
        conn.execute("UPDATE garagebooks.declaration_car SET folder_path = '/New'")
    start(empty_db, monkeypatch)
    with psycopg.connect(empty_db, row_factory=db.dict_row) as conn:
        assert chosen(conn)[7, 2023] == "actual"                          # the later choice stays
        assert db.declaration_cars(conn)[0]["folder_path"] == "/New"


@pytest.mark.parametrize(("previous", "spans", "expected"), [
    pytest.param(date(2026, 3, 20), [(date(2026, 4, 1), date(2027, 3, 31))],
                 [(date(2026, 4, 1), date(2026, 4, 10), False, date(2026, 3, 31))], id="per-km-starts"),
    pytest.param(date(2026, 3, 20), [(date(2025, 4, 1), date(2026, 3, 31))],
                 [(date(2026, 3, 20), date(2026, 3, 31), True, None)], id="per-km-ends"),
    pytest.param(date(2026, 3, 20), [(date(2025, 4, 1), date(2026, 3, 31)), (date(2026, 4, 1), date(2027, 3, 31))],
                 [(date(2026, 3, 20), date(2026, 3, 31), True, None), (date(2026, 4, 1), date(2026, 4, 10), False, None)],
                 id="both-years"),
    pytest.param(date(2026, 3, 20), [], [], id="never"),
])
def test_only_the_days_claimed_by_the_kilometre_are_declared(previous, spans, expected):
    assert declarations.claimed_periods(previous, date(2026, 4, 10), spans, (31, 3)) == expected


# ---- several cars -----------------------------------------------------------------------------------------------

def second_car(admin):
    """Another electric car, set up like the first, with its own readings."""
    admin.execute("INSERT INTO garagebooks.car (id, name, kind) VALUES (2, 'Other car', 'BEV')")
    add_lease(admin, "2024-01-01", "2029-01-01", car=2)
    admin.execute("INSERT INTO garagebooks.car_charging_method VALUES (2, 2023, 'per_km')")
    admin.execute("INSERT INTO garagebooks.declaration_car (car_id, previous_date, previous_odometer)"
                  " VALUES (2, '2026-05-01', 500)")
    reading(admin, date(2026, 5, 19), 900, car=2)


def sending(admin, car):
    admin.execute("INSERT INTO garagebooks.declaration (car_id, car_name, status, closing_date, closing_odometer,"
                  " total_km, email_on) VALUES (%s, 'x', 'sending', '2026-05-02', 1, 1, true)", (car,))


def test_each_car_gets_its_own_declaration_and_email(ready, admin, graph):
    second_car(admin)
    said = declarations.scheduled(ready)
    assert "Test car: declaration sent" in said and "Other car: declaration sent" in said
    assert len(graph.sent) == 2
    assert [r["total_km"] for r in admin.execute("SELECT total_km FROM garagebooks.declaration ORDER BY car_id")] == [500, 400]


def test_one_cars_unknown_delivery_doesnt_hold_up_another(ready, admin, graph):
    second_car(admin)
    sending(admin, 1)
    with pytest.raises(jobs.JobError, match="Test car: It isn't known.*Other car: declaration sent"):
        declarations.scheduled(ready)
    assert len(graph.sent) == 1


def test_one_cars_missing_reading_doesnt_hold_up_another(ready, admin, graph):
    second_car(admin)
    admin.execute("DELETE FROM garagebooks.odometer_reading WHERE car_id = 2")
    with pytest.raises(jobs.JobError, match="Other car: .*odometer"):
        declarations.scheduled(ready)
    assert len(graph.sent) == 1
    problems = {r["car_id"]: r["problem"] for r in admin.execute("SELECT car_id, problem FROM garagebooks.declaration_car")}
    assert problems[1] is None and "odometer" in problems[2]


def test_one_unfinished_declaration_for_each_car(ready, admin):
    second_car(admin)
    sending(admin, 1)
    sending(admin, 2)
    with pytest.raises(psycopg.errors.UniqueViolation):
        sending(admin, 2)


# ---- the car's folder -------------------------------------------------------------------------------------------

def filled(day, km):
    return pdfform.fill(form(), {"End date": day, "End km": str(km)}, "Signature1", {})


class Folder:
    """The car's folder as the store gives it: {name: bytes}."""

    def __init__(self, files):
        self.files = files

    def pdfs(self, folder_id):
        if isinstance(self.files, Exception):
            raise self.files
        return [{"id": n, "name": n, "folder": "", "web_url": f"https://od.example/{n}", "size": len(d)}
                for n, d in self.files.items()]

    def download(self, item_id):
        return self.files[item_id]


def look(ready, admin, monkeypatch, files):
    admin.execute("UPDATE garagebooks.declaration_car SET folder_id = 'INV', folder_path = '/Declarations'")
    monkeypatch.setattr(declfolder, "store_for", lambda _ctx, _kind: Folder(files))
    with ready.connect() as conn:
        row = declarations.car_settings(conn, 1)
    found = declarations.look_in_folder(ready, row)
    return found["found_name"], found["found_date"], found["found_odometer"]


JUNK = b"%PDF-not a form"


@pytest.mark.parametrize(("files", "expected"), [
    pytest.param({}, (None, None, None), id="empty"),
    pytest.param({"260401 - 9,000 Form.pdf": JUNK, "notes.pdf": JUNK},
                 ("260401 - 9,000 Form.pdf", date(2026, 4, 1), 9000), id="form-name"),
    pytest.param({"260410 - 31 Mar (8900).pdf": JUNK},
                 ("260410 - 31 Mar (8900).pdf", date(2026, 3, 31), 8900), id="year-end-name"),
    pytest.param({"scan.pdf": "filled", "260401 - 9000 Form.pdf": JUNK},
                 ("scan.pdf", date(2026, 4, 30), 9500), id="fields"),
    pytest.param({"260401 - 9000 Form.pdf": JUNK, "260501 - 9999 Form REJECTED.pdf": JUNK},
                 ("260401 - 9000 Form.pdf", date(2026, 4, 1), 9000), id="rejected"),
    pytest.param({"260401 - 9000 Form.pdf": JUNK, "260415 - 9100 Form.pdf": JUNK},
                 ("260415 - 9100 Form.pdf", date(2026, 4, 15), 9100), id="newest"),
])
def test_the_newest_accepted_form_in_the_folder(ready, admin, monkeypatch, files, expected):
    files = {name: filled("30/04/26", 9500) if data == "filled" else data for name, data in files.items()}
    assert look(ready, admin, monkeypatch, files) == expected


def test_our_own_discarded_file_isnt_carried_on_from(ready, admin, monkeypatch):
    new = admin.execute("INSERT INTO garagebooks.declaration (car_id, car_name, status, closing_date, closing_odometer,"
                        " total_km, email_on) VALUES (1, 'x', 'discarded', '2026-05-02', 1, 1, true) RETURNING id").fetchone()["id"]
    admin.execute("INSERT INTO garagebooks.declaration_part (declaration_id, seq, opening_date, opening_odometer,"
                  " closing_date, closing_odometer, year_end, filename, pdf, uploaded_url) VALUES (%s, 0, '2026-04-20', 0,"
                  " '2026-05-02', 1, false, '260502 - 1 Form.pdf', 'x', 'https://od.example/260502 - 1 Form.pdf')", (new,))
    assert look(ready, admin, monkeypatch, {"260502 - 1 Form.pdf": JUNK}) == (None, None, None)


def test_the_next_declaration_carries_on_from_a_newer_form_in_the_folder(ready, client, admin, graph, monkeypatch):
    connect_drive(client, graph, admin)
    look(ready, admin, monkeypatch, {"260505 - 10100 Form.pdf": JUNK})
    declarations.scheduled(ready)
    part = admin.execute("SELECT opening_date, opening_odometer FROM garagebooks.declaration_part").fetchone()
    assert (part["opening_date"], part["opening_odometer"]) == (date(2026, 5, 5), 10_100)


def test_a_folder_that_cant_be_read_sends_nothing(ready, admin, graph, monkeypatch):
    admin.execute("UPDATE garagebooks.declaration_car SET folder_id = 'INV'")
    monkeypatch.setattr(declfolder, "store_for",
                        lambda _ctx, _kind: Folder(storage.StorageError("Microsoft is out of reach.")))
    with pytest.raises(jobs.JobError, match="couldn't be read.*out of reach"):
        declarations.scheduled(ready)
    assert graph.sent == [] and states(admin) == []


@pytest.fixture()
def drive_folders():
    snapshot = ({k: dict(v) for k, v in FOLDERS.items()}, {k: list(v) for k, v in CHILDREN.items()})
    yield
    FOLDERS.clear(); FOLDERS.update(snapshot[0])
    CHILDREN.clear(); CHILDREN.update(snapshot[1])


def test_the_charging_submissions_folder_is_offered_and_made_only_when_asked(client, graph, admin, drive_folders):
    client.post("/onedrive/credentials", data={"client_id": "11111111-2222-3333-4444-555555555555",
                                               "client_secret": "s3cret~value"}, headers=ORIGIN)
    query = start_sign_in(client, graph)
    client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}")
    client.post("/onedrive/folders/1", data={"folder_id": "TESTCAR"}, headers=ORIGIN)
    assert client.post("/settings/claims/declaration", headers=ORIGIN,
                       data={"cars_posted": "1", "cars": "1"}).status_code == 303
    page = client.get("/settings/claims").data.decode()
    assert "Charging Submissions" in page and "/settings/claims/declaration/folder/1/default" in page
    assert graph.created == []
    assert client.post("/settings/claims/declaration/folder/1/default", headers=ORIGIN).status_code == 303
    assert graph.created == [("TESTCAR", "Charging Submissions")]
    row = admin.execute("SELECT folder_path FROM garagebooks.declaration_car").fetchone()
    assert row["folder_path"].endswith("/Charging Submissions")


# ---- the importer -----------------------------------------------------------------------------------------------

def test_the_import_page_leaves_declarations_out(import_client, admin, monkeypatch):
    copy = filled("30/04/26", 9500)
    monkeypatch.setitem(FILES, "D1", ("copy of a form.pdf", "INV", copy))
    monkeypatch.setitem(TEXT, copy, "Total $5.00")
    admin.execute("UPDATE garagebooks.declaration_setting SET template = %s", (form(),))
    admin.execute("INSERT INTO garagebooks.declaration_car (car_id, folder_id, folder_path)"
                  " VALUES (1, 'SUB', '/Cars/Test car/Invoices/Insurance')")
    admin.execute("INSERT INTO garagebooks.found_invoice (car_id, kind, ref, name)"
                  " VALUES (1, 'onedrive', 'https://od.example/P3', '250105 - Insurer cert.pdf')")
    page = import_client.get("/onedrive/import/1?sync=1").data.decode()
    assert "261024 - Tyres.pdf" in page and "250105 - Insurer cert.pdf" not in page    # in the declarations folder
    assert "copy of a form.pdf" not in page                                              # the form, wherever it is
    assert admin.execute("SELECT quiet FROM garagebooks.found_invoice").fetchone()["quiet"]
    assert "copy of a form.pdf" not in import_client.get("/onedrive/import/1?sync=1").data.decode()


# ---- the settings ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("spec", "expected"), [
    ("yyyymmdd", "20260305"), ("yymmdd", "260305"), ("yymmd", "26035"), ("d mmm yyyy", "5 Mar 2026"),
    ("yyyy-mm-dd", "2026-03-05"), ("m.d.yy", "3.5.26"), ("%d %B %Y", "05 March 2026"),
])
def test_the_date_in_a_file_name(spec, expected):
    pattern = declarations.parse_name_pattern("{closing_date:" + spec + "}.pdf", declarations.DEFAULT_NAME)
    part = declarations.Part(date(2026, 3, 1), 1, date(2026, 3, 5), 2, False)
    assert declarations.file_name(pattern, part, date(2026, 3, 5)) == expected + ".pdf"


@pytest.mark.parametrize("spec", ["yyy", "hh", "yy/mm", "today"])
def test_a_date_format_that_means_nothing_is_refused(spec):
    with pytest.raises(ValueError):
        declarations.parse_name_pattern("{closing_date:" + spec + "}", declarations.DEFAULT_NAME)


@pytest.mark.parametrize(("month", "day", "ok"), [("6", "30", True), ("2", "28", True), ("2", "29", False),
                                                 ("2", "31", False), ("13", "1", False)])
def test_the_tax_year_split_is_a_day_every_year_has(client, admin, month, day, ok):
    page = client.get("/settings/claims").data.decode()
    assert '<select name="split_month"' in page and '<select name="split_day"' in page
    resp = client.post("/settings/claims/declaration", headers=ORIGIN,
                       data={"split_on": "1", "split_month": month, "split_day": day})
    assert (resp.status_code == 303) == ok


def test_the_signer_is_the_profiles_name_until_one_is_saved(client, admin):
    profile = {"provider": "p", "values": [{"key": k, "label": k, "value": v}
                                           for k, v in (("given_name", "Sam"), ("surname", "Example"))]}
    admin.execute("UPDATE garagebooks.declaration_setting SET profile = %s", (json.dumps(profile),))
    assert 'value="Sam Example"' in client.get("/settings/claims").data.decode()
    client.post("/settings/claims/declaration", headers=ORIGIN, data={"signer_name": "Sam Example"})
    assert admin.execute("SELECT signer_name FROM garagebooks.declaration_setting").fetchone()["signer_name"] is None
    client.post("/settings/claims/declaration", headers=ORIGIN, data={"signer_name": "S. Example"})
    assert admin.execute("SELECT signer_name FROM garagebooks.declaration_setting").fetchone()["signer_name"] == "S. Example"


# ---- Microsoft's permissions ------------------------------------------------------------------------------------

def link_of(resp):
    href = resp.data.decode().split('id="continue-sign-in" href="', 1)[1].split('"', 1)[0]
    return {k: v[0] for k, v in parse_qs(urlparse(html.unescape(href)).query).items()}


@pytest.mark.parametrize(("ticked", "asks"), [(True, True), (False, False)])
def test_the_first_connection_can_ask_to_send_too(client, graph, ticked, asks):
    client.post("/onedrive/credentials", data={"client_id": "11111111-2222-3333-4444-555555555555",
                                               "client_secret": "s3cret~value"}, headers=ORIGIN)
    assert 'name="allow_send"' in client.get("/storage").data.decode()
    query = link_of(client.post("/mail/connect", headers=ORIGIN,
                                data={"allow_send_asked": "1", **({"allow_send": "1"} if ticked else {})}))
    assert ("Mail.Send" in query["scope"]) == asks and query["prompt"] == "select_account"


@pytest.mark.parametrize(("who", "allowed"), [("owner@example.com", True), ("someone@example.com", False)])
def test_adding_the_send_permission_is_for_the_same_account(client, graph, admin, who, allowed):
    configure(admin, send_from=None)
    connect_mailbox(client, graph)
    admin.execute("UPDATE garagebooks.declaration_setting SET send_from = 'mailbox'")
    page = client.get("/settings/claims").data.decode()
    assert "Allow sending from" in page and "/settings/claims/declaration/connect" not in page
    query = link_of(client.post("/mail/connect", headers=ORIGIN, data={"upgrade": "1"}))
    assert (query["login_hint"], query["prompt"]) == ("owner@example.com", "consent")
    assert "Mail.Send" in query["scope"]
    graph.login, graph.challenge, graph.granted = who, query["code_challenge"], query["scope"]
    resp = client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}")
    assert resp.status_code == (303 if allowed else 400)
    scope = admin.execute("SELECT mail_scope FROM garagebooks.onedrive_account").fetchone()["mail_scope"]
    assert ("Mail.Send" in scope) == allowed
    assert allowed or "different account" in resp.data.decode()


def test_connecting_the_sending_account_again_names_it(client, graph, admin):
    configure(admin, send_from="other")
    client.post("/onedrive/credentials", data={"client_id": "11111111-2222-3333-4444-555555555555",
                                               "client_secret": "s3cret~value"}, headers=ORIGIN)
    query = link_of(client.post("/settings/claims/declaration/connect", headers=ORIGIN))
    assert "login_hint" not in query
    graph.challenge = query["code_challenge"]
    client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}")
    query = link_of(client.post("/settings/claims/declaration/connect", headers=ORIGIN))
    assert (query["login_hint"], query["prompt"]) == ("owner@example.com", "consent")
