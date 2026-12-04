"""Tesla's Fleet API: charging invoices (and TeslaMate's cost) and service history.

Tesla is FakeTesla, handed in as the transport, so these run offline and can see what would have been sent.
Its records use invented values.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import psycopg
import pytest
from cryptography.fernet import Fernet
from psycopg.rows import dict_row

from garagebooks import create_app, sources, tesla
from tests.conftest import TESLAMATE
from tests.test_app import ORIGIN, category_id

KEY = Fernet.generate_key().decode()
VIN = "5YJ3E1EA7KF000000"
PDF = b"%PDF-1.4 tesla invoice"
STARTED = "2026-11-20T11:30:00+10:00"


@pytest.fixture(autouse=True)
def teslamate_car_has_the_vin_tesla_reports(admin):
    """TeslaMate's test car (shared by every test) has the VIN TESTVIN. Here it has the one the fake Tesla reports, as a
    car whose VIN is consistent would, and TESTVIN is put back afterwards so no other test sees a changed one."""
    if TESLAMATE:
        admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    yield
    if TESLAMATE:
        admin.execute("UPDATE public.cars SET vin = 'TESTVIN' WHERE id = 1")


def session(sid=1234567, start=STARTED, total=12.5, kwh=30.5, invoice="abc-123-efg", vin=VIN, net=None):
    """A charging session as Tesla's documentation shows one (invented values). `total` is totalDue; netDue is `net`, which
    in Tesla's real records is the total before GST (default: the same)."""
    return {"sessionId": sid, "vin": vin, "siteLocationName": "Example Supercharger", "chargeStartDateTime": start,
            "chargeStopDateTime": "2026-11-20T12:08:35+10:00", "countryCode": "AU",
            "fees": [{"sessionFeeId": 7654321, "feeType": "CHARGING", "currencyCode": "AUD", "pricingType": "PAYMENT",
                      "usageBase": kwh, "totalDue": total, "netDue": total if net is None else net, "uom": "kwh", "isPaid": True, "status": "PAID"},
                     {"sessionFeeId": 87654321, "feeType": "PARKING", "currencyCode": "AUD", "pricingType": "NO_CHARGE",
                      "usageBase": 0, "totalDue": 0, "netDue": 0, "uom": "min", "isPaid": True, "status": "PAID"}],
            "billingType": "IMMEDIATE",
            "invoices": [{"fileName": "ABC-123NN-AU.pdf", "contentId": invoice, "invoiceType": "IMMEDIATE"}] if invoice else [],
            "vehicleMakeType": "TSLA"}


class FakeTesla:
    def __init__(self, sessions=(), visits=(), details=None, vehicles=None):
        self.sessions, self.visits, self.details = list(sessions), list(visits), details or {}
        # as Tesla's documentation shows them (GET /api/1/vehicles), with an invented VIN
        self.vehicles = [{"id": 100021, "vehicle_id": 99999, "vin": VIN, "display_name": "Owned", "access_type": "OWNER",
                          "state": "online", "in_service": False}] if vehicles is None else vehicles
        self.calls, self.refreshes, self.fail = [], 0, {}
        self.registered, self.register_status, self.registrations = True, 200, []

    def __call__(self, method, url, data=None, headers=None, timeout=60):
        self.calls.append((method, url))
        u = urlparse(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.endswith("/oauth2/v3/token"):
            form = {k: v[0] for k, v in parse_qs(data.decode()).items()}
            if form["grant_type"] == "refresh_token":
                if form["refresh_token"] != f"refresh-{self.refreshes}":
                    return 400, b"{}"
                self.refreshes += 1
            return 200, json.dumps({"access_token": "access", "refresh_token": f"refresh-{self.refreshes}", "expires_in": 3600}).encode()
        assert headers["Authorization"] == "Bearer access"
        if method == "POST" and u.path.endswith("/api/1/partner_accounts"):
            assert headers["Content-Type"] == "application/json"
            self.registrations.append(json.loads(data))
            if self.register_status != 200:
                return self.register_status, json.dumps({"error": "public key not found"}).encode()
            self.registered = True
            return 200, json.dumps({"response": {"client_id": "client-id-123", "name": "My app", "domain": self.registrations[-1]["domain"]}}).encode()
        if not self.registered:
            return 412, json.dumps({"error": "Unregistered account"}).encode()
        for path, status in self.fail.items():
            if u.path.endswith(path):
                return status, b""
        if u.path.endswith("/api/1/vehicles"):
            return 200, json.dumps({"response": self.vehicles, "count": len(self.vehicles), "pagination": {
                "previous": None, "next": None, "current": 1, "per_page": 100, "count": len(self.vehicles), "pages": 1}}).encode()
        if u.path.endswith("/dx/charging/history"):
            size, page = int(q["pageSize"]), int(q["pageNo"])
            mine = [s for s in self.sessions if q.get("vin") in (None, s["vin"])]
            return 200, json.dumps({"response": {"data": mine[(page - 1) * size:page * size]}}).encode()
        if "/dx/charging/invoice/" in u.path:
            return 200, PDF
        if u.path.endswith("/service_history"):
            return 200, json.dumps({"response": self.visits, "count": len(self.visits), "pagination": {
                "previous": None, "next": None, "current": 1, "per_page": 50, "count": None, "pages": None}}).encode()
        if "/service_history/" in u.path:
            return 200, json.dumps({"response": self.details[u.path.rsplit("/", 1)[1]]}).encode()
        return 404, b""


def fleet(fake):
    return tesla.Fleet(KEY, fake, sleep=lambda s: None)


# ---- reading Tesla's records ----------------------------------------------------------

def test_charge_of_sums_the_fees():
    c = tesla.charge_of(session())
    assert c["amount"] == Decimal("12.50") and c["kwh"] == Decimal("30.500") and c["invoice"] == "abc-123-efg"
    assert c["started_at"] == datetime(2026, 11, 20, 1, 30, tzinfo=UTC) and c["currency"] == "AUD"


def test_charge_of_without_a_session_or_time_is_nothing():
    assert tesla.charge_of({"chargeStartDateTime": STARTED}) is None
    assert tesla.charge_of({"sessionId": 1, "chargeStartDateTime": "not a date"}) is None


def test_charge_without_fees_has_no_amount_rather_than_zero():
    assert tesla.charge_of({"sessionId": 1, "chargeStartDateTime": STARTED})["amount"] is None


def test_records_of_finds_the_list_wherever_tesla_puts_it():
    assert tesla.records_of([{"a": 1}]) == [{"a": 1}]
    assert tesla.records_of({"response": {"data": [{"a": 1}]}}) == [{"a": 1}]      # Tesla's documented shape
    assert tesla.records_of({"nothing": 1}) == []


def test_visit_of_a_warranty_visit_costs_nothing():
    v = tesla.visit_of({"service_visit_id": 1, "completed_at": "2026-10-01T02:00:00Z", "visit_type": "mobile", "status": "delivered"},
                       {"cost": None, "work_items": [{"description": "Replace cabin air filter", "pay_type": "warranty"}]})
    assert v["amount"] == Decimal(0) and v["free"] and v["work"] == ["Replace cabin air filter"]


# ---- the client -----------------------------------------------------------------------

def test_client_pages_through_history_and_asks_for_the_vin():
    fake = FakeTesla([session(i, vin=VIN) for i in range(120)])
    got = fleet(fake).charging_history("NA", "access", VIN)
    assert len(got) == 120
    assert all(urlparse(url).hostname == "fleet-api.prd.na.vn.cloud.tesla.com" and parse_qs(urlparse(url).query)["vin"] == [VIN]
               for _, url in fake.calls)


def test_client_uses_the_eu_host_for_eu():
    fake = FakeTesla([session()])
    fleet(fake).charging_history("EU", "access")
    assert urlparse(fake.calls[0][1]).hostname == "fleet-api.prd.eu.vn.cloud.tesla.com"


def test_client_waits_and_retries_when_rate_limited():
    class Limited(FakeTesla):
        def __call__(self, *a, **kw):
            if not self.calls:
                self.calls.append(("GET", "limited"))
                return 429, b""
            return super().__call__(*a, **kw)
    assert fleet(Limited([session()])).charging_history("NA", "access") == [session()]


def test_client_says_so_when_the_token_or_scope_is_refused():
    fake = FakeTesla()
    fake.fail = {"/history": 401}
    with pytest.raises(tesla.SignInExpired):
        fleet(fake).charging_history("NA", "access")
    fake.fail = {"/history": 403}
    with pytest.raises(tesla.TeslaError, match="scopes"):
        fleet(fake).charging_history("NA", "access")


def test_client_refuses_an_invoice_that_is_not_a_pdf():
    class Html(FakeTesla):
        def __call__(self, method, url, *a, **kw):
            return (200, b"<html>") if "/invoice/" in url else super().__call__(method, url, *a, **kw)
    with pytest.raises(tesla.TeslaError):
        fleet(Html()).invoice_pdf("NA", "access", "abc-123-efg")


def test_service_visits_are_kept_once_when_a_page_repeats_one():
    visit = {"service_visit_id": 7, "completed_at": "2026-10-01T02:00:00Z"}
    assert len(fleet(FakeTesla(visits=[visit, visit])).service_visits("NA", "access", VIN)) == 1


def test_service_visits_start_at_page_one_and_follow_next_until_it_is_null():
    pages = {"1": {"response": [{"service_visit_id": 1}], "pagination": {"next": 2, "current": 1}},
             "2": {"response": [{"service_visit_id": 2}], "pagination": {"next": None, "current": 2}}}

    class Paged(FakeTesla):
        def __call__(self, method, url, *a, **kw):
            if "service_history" in url:
                self.calls.append((method, url))
                return 200, json.dumps(pages[parse_qs(urlparse(url).query).get("page", [None])[0]]).encode()
            return super().__call__(method, url, *a, **kw)
    fake = Paged()
    assert [str(v["service_visit_id"]) for v in fleet(fake).service_visits("NA", "access", VIN)] == ["1", "2"]
    assert [parse_qs(urlparse(u).query)["page"] for _, u in fake.calls] == [["1"], ["2"]]


def test_requests_say_they_are_json_as_tesla_requires():
    seen = []

    class Spy(FakeTesla):
        def __call__(self, method, url, data=None, headers=None, timeout=60):
            seen.append(headers)
            return super().__call__(method, url, data, headers, timeout)
    fleet(Spy([session()])).charging_history("NA", "access")
    assert seen[0]["Content-Type"] == "application/json"


def test_client_lists_the_accounts_vehicles():
    fake = FakeTesla()
    assert [v["vin"] for v in fleet(fake).vehicles("NA", "access")] == [VIN]
    assert urlparse(fake.calls[0][1]).path == "/api/1/vehicles"


# ---- registering the app ---------------------------------------------------------------

def test_a_412_says_the_app_must_be_registered():
    fake = FakeTesla([session()])
    fake.registered = False
    with pytest.raises(tesla.NotRegistered, match="Register"):
        fleet(fake).charging_history("NA", "access")


def test_a_412_names_the_endpoint_that_answered_it():
    fake = FakeTesla([session()])
    fake.registered = False
    with pytest.raises(tesla.NotRegistered, match=r"/api/1/dx/charging/history"):
        fleet(fake).charging_history("NA", "access")


def test_every_api_call_is_logged_at_debug_without_secrets(caplog):
    fake = FakeTesla([session()])
    with caplog.at_level("DEBUG", logger="garagebooks.tesla"):
        client = fleet(fake)
        client.refresh("client-id", "refresh-0")
        client.vehicles("NA", "access")
        client.charging_history("NA", "access")
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "garagebooks.tesla")
    assert "POST /oauth2/v3/token" in text and "refresh_token" in text and "-> 200" in text
    assert "GET /api/1/vehicles" in text and "GET /api/1/dx/charging/history" in text
    assert "refresh-0" not in text and "Bearer" not in text and "access" not in text.replace("access_token", "")


def test_a_412_is_logged_with_its_endpoint_and_teslas_reason(caplog):
    fake = FakeTesla([session()])
    fake.registered = False
    with caplog.at_level("DEBUG", logger="garagebooks.tesla"), pytest.raises(tesla.NotRegistered):
        fleet(fake).vehicles("NA", "access")
    text = "\n".join(r.getMessage() for r in caplog.records if r.name == "garagebooks.tesla")
    assert "GET /api/1/vehicles -> 412" in text and "refused with 412: Unregistered account" in text


def test_other_errors_carry_teslas_own_short_reason():
    class Teapot(FakeTesla):
        def __call__(self, method, url, data=None, headers=None, timeout=60):
            return (418, b'{"error": "client too old"}') if "/history" in url else super().__call__(method, url, data, headers, timeout)
    with pytest.raises(tesla.TeslaError, match="HTTP 418: client too old"):
        fleet(Teapot()).charging_history("NA", "access")


def test_an_error_body_that_is_not_plain_short_text_is_not_shown():
    assert tesla.error_text(b'{"error": "' + b"x" * 300 + b'"}') == ""
    assert tesla.error_text(b"<html>") == "" and tesla.error_text(b'{"error": "a\nb"}') == ""


def test_registering_gets_a_partner_token_then_posts_the_domain():
    fake = FakeTesla()
    token = fleet(fake).partner_token("client-id-123", "s3cret", "NA")
    assert token == "access"
    assert fleet(fake).register("NA", token, "example.com") == "My app"
    assert fake.registrations == [{"domain": "example.com"}]


def test_a_refused_registration_says_where_the_key_must_be():
    fake = FakeTesla()
    fake.register_status = 424
    with pytest.raises(tesla.TeslaError) as err:
        fleet(fake).register("NA", "access", "example.com")
    assert "HTTP 424: public key not found" in err.value.user_message
    assert "https://example.com/.well-known/appspecific/com.tesla.3p.public-key.pem" in err.value.user_message


# ---- finding the car by VIN -----------------------------------------------------------

TM_OK = sources.TeslaMate(sources.OK, charging=True)


def link(admin, fake=None, teslamate=TM_OK):
    return tesla.link_vehicles(admin, fleet(fake or FakeTesla()), "NA", "access", teslamate)


@pytest.mark.teslamate
def test_a_vehicle_is_matched_to_the_car_teslamate_has_that_vin_for(admin):
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    assert link(admin) == (1, [])
    assert admin.execute("SELECT vin FROM garagebooks.car WHERE id = 1").fetchone()["vin"] == VIN
    assert link(admin) == (0, [])        # already matched: nothing more to do


@pytest.mark.teslamate
def test_a_car_matched_by_teslamates_vin_is_then_synced(admin):
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    link(admin)
    sync(admin, FakeTesla([session()]), kept(admin), TM_OK)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 1


@pytest.mark.teslamate
def test_the_vin_is_matched_whatever_its_case_or_spacing(admin):
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (" " + VIN.lower(),))
    assert link(admin)[0] == 1


@pytest.mark.teslamate
def test_a_vehicle_teslamate_has_no_car_for_is_reported_and_nothing_is_written(admin):
    admin.execute("UPDATE public.cars SET vin = '5YJ3E1EA7KF999999' WHERE id = 1")
    linked, notes = link(admin)
    assert linked == 0 and len(notes) == 1 and "ending 0000" in notes[0] and "Owned" in notes[0]
    assert admin.execute("SELECT vin FROM garagebooks.car WHERE id = 1").fetchone()["vin"] is None


@pytest.mark.teslamate
def test_a_stored_vin_that_disagrees_with_teslamate_is_left_alone_and_not_synced(admin):
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    admin.execute("UPDATE garagebooks.car SET vin = '5YJ3E1EA7KF999999' WHERE id = 1")
    linked, notes = link(admin)
    assert linked == 0 and "different" in notes[0]
    fake = FakeTesla([session()])
    sync(admin, fake, kept(admin), TM_OK)
    assert not fake.calls and admin.execute("SELECT count(*) AS n FROM garagebooks.tesla_charge").fetchone()["n"] == 0


def test_without_teslamate_a_vin_stored_on_the_car_is_enough_and_an_unknown_one_is_reported(admin, car):
    assert link(admin, teslamate=NO_TESLAMATE) == (0, [])
    linked, notes = link(admin, FakeTesla(vehicles=[{"vin": "5YJ3E1EA7KF111111", "display_name": "Other"}]), NO_TESLAMATE)
    assert linked == 0 and "matches no car" in notes[0]


# ---- syncing into the database --------------------------------------------------------

@pytest.fixture()
def car(admin):
    admin.execute("UPDATE garagebooks.car SET vin = %s WHERE id = 1", (VIN,))
    return 1


def kept(admin):
    """What the upload stand-in is asked to keep."""
    calls = []

    def upload(car_id, when, vendor, amount, pdf):
        calls.append((car_id, when, vendor, amount, pdf))
        return "invoice_path", f"/Charging/{len(calls)}.pdf"
    upload.calls = calls
    return upload


NO_TESLAMATE = sources.TeslaMate()


def sync(admin, fake, upload, teslamate=NO_TESLAMATE, write_cost=True):
    return tesla.sync_charging(admin, fleet(fake), "NA", "access", upload, teslamate, write_cost)


def test_a_charge_becomes_an_expense_with_its_invoice(admin, car):
    up = kept(admin)
    sync(admin, FakeTesla([session()]), up)
    e = admin.execute("SELECT * FROM garagebooks.expense").fetchone()
    assert e["amount"] == Decimal("12.50") and e["vendor"] == "Tesla" and e["place"] == "Example Supercharger" and e["invoice_path"] == "/Charging/1.pdf"
    assert e["category_id"] == category_id(admin, "Charging") and "30.500 kWh" in e["notes"] and "1234567" in e["notes"]
    assert up.calls[0][4] == PDF and up.calls[0][2] == "Tesla"
    link = admin.execute("SELECT * FROM garagebooks.tesla_charge").fetchone()
    assert link["expense_id"] == e["id"] and link["invoice_id"] == "abc-123-efg"


def test_a_charge_is_brought_in_once(admin, car):
    fake, up = FakeTesla([session()]), kept(admin)
    sync(admin, fake, up)
    sync(admin, fake, up)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 1 and len(up.calls) == 1


def test_a_deleted_expense_does_not_come_back(admin, car):
    fake, up = FakeTesla([session()]), kept(admin)
    sync(admin, fake, up)
    admin.execute("DELETE FROM garagebooks.expense")
    sync(admin, fake, up)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 0


def test_no_invoice_folder_still_makes_the_expense(admin, car):
    sync(admin, FakeTesla([session()]), lambda *a: None)
    e = admin.execute("SELECT invoice_path, invoice_url FROM garagebooks.expense").fetchone()
    assert e == {"invoice_path": None, "invoice_url": None}


def test_a_failing_storage_does_not_lose_the_charge(admin, car):
    def broken(*a):
        raise OSError("disk full")
    sync(admin, FakeTesla([session()]), broken)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 1


def test_an_expense_already_entered_gets_the_invoice_not_a_twin(admin, car):
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount) VALUES (1, %s, %s, 12.50)",
                  (category_id(admin, "Charging"), datetime(2026, 11, 20, 2, 0, tzinfo=UTC)))
    sync(admin, FakeTesla([session()]), kept(admin))
    rows = admin.execute("SELECT invoice_path FROM garagebooks.expense").fetchall()
    assert rows == [{"invoice_path": "/Charging/1.pdf"}]
    assert admin.execute("SELECT expense_id FROM garagebooks.tesla_charge").fetchone()["expense_id"] is not None


def test_a_free_session_makes_no_expense(admin, car):
    sync(admin, FakeTesla([session(total=0)]), kept(admin))
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 0
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.tesla_charge").fetchone()["n"] == 1


def test_a_car_without_a_vin_is_not_asked_about(admin):
    fake = FakeTesla([session()])
    sync(admin, fake, kept(admin))
    assert not fake.calls


def test_another_cars_session_is_ignored(admin, car):
    sync(admin, FakeTesla([session(vin="5YJ3E1EA7KF999999")]), kept(admin))
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.tesla_charge").fetchone()["n"] == 0


# ---- TeslaMate's cost -----------------------------------------------------------------

TM = sources.TeslaMate(sources.OK, charging=True)


def teslamate_charge(admin, start="2026-11-20 01:33:00", cost=None):
    admin.execute("INSERT INTO positions (latitude, longitude, date, odometer, car_id) VALUES (0, 0, %s, 1000, 1)", (start,))
    return admin.execute("INSERT INTO charging_processes (start_date, position_id, cost, car_id) "
                         "VALUES (%s, (SELECT max(id) FROM positions), %s, 1) RETURNING id", (start, cost)).fetchone()["id"]


@pytest.mark.teslamate
def test_the_invoice_sets_teslamates_cost_and_the_expense_holds_it_at_zero(admin, car):
    tm_id = teslamate_charge(admin, cost=Decimal("9.99"))
    sync(admin, FakeTesla([session()]), kept(admin), TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("12.50")
    e = admin.execute("SELECT amount, teslamate_charge_id, invoice_path, notes FROM garagebooks.expense").fetchone()
    assert e["teslamate_charge_id"] == tm_id and e["amount"] == 0 and e["invoice_path"] == "/Charging/1.pdf"
    assert "Invoiced $12.50 AUD" in e["notes"] and f"charge {tm_id}" in e["notes"] and "30.500 kWh" in e["notes"]
    assert admin.execute("SELECT teslamate_charge_id, cost_set_at FROM garagebooks.tesla_charge").fetchone()["teslamate_charge_id"] == tm_id
    # the charge is in the total once: TeslaMate's, not the expense's
    admin.execute("SELECT garagebooks.build_ownership(true)")
    assert admin.execute("SELECT charging_total FROM garagebooks.ownership WHERE car_id = 1").fetchone()["charging_total"] == Decimal("12.50")
    assert sources.charging_cost(admin, TM, 1).value == Decimal("12.50")


@pytest.mark.teslamate
def test_a_charge_teslamate_has_not_logged_yet_is_matched_later(admin, car):
    fake, up = FakeTesla([session()]), kept(admin)
    sync(admin, fake, up, TM)
    assert admin.execute("SELECT teslamate_charge_id FROM garagebooks.tesla_charge").fetchone()["teslamate_charge_id"] is None
    tm_id = teslamate_charge(admin)
    assert admin.execute("SELECT amount FROM garagebooks.expense").fetchone()["amount"] == Decimal("12.50")   # counted until TeslaMate has it
    sync(admin, fake, up, TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("12.50")
    assert admin.execute("SELECT amount FROM garagebooks.expense").fetchone()["amount"] == 0


@pytest.mark.teslamate
def test_a_charge_far_from_the_session_is_not_matched(admin, car):
    tm_id = teslamate_charge(admin, start="2026-11-20 03:00:00", cost=Decimal("1.00"))
    sync(admin, FakeTesla([session()]), kept(admin), TM)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] == Decimal("1.00")


@pytest.mark.teslamate
def test_two_equally_close_charges_are_not_guessed_between(admin, car):
    a = teslamate_charge(admin, start="2026-11-20 01:25:00")
    b = teslamate_charge(admin, start="2026-11-20 01:35:00")
    sync(admin, FakeTesla([session()]), kept(admin), TM)
    assert [r["cost"] for r in admin.execute("SELECT cost FROM charging_processes WHERE id IN (%s, %s)", (a, b))] == [None, None]


@pytest.mark.teslamate
def test_with_the_setting_off_teslamate_is_left_alone_and_the_expense_counts(admin, car):
    tm_id = teslamate_charge(admin)
    sync(admin, FakeTesla([session()]), kept(admin), TM, write_cost=False)
    assert admin.execute("SELECT cost FROM charging_processes WHERE id = %s", (tm_id,)).fetchone()["cost"] is None
    e = admin.execute("SELECT amount, teslamate_charge_id FROM garagebooks.expense").fetchone()
    assert e == {"amount": Decimal("12.50"), "teslamate_charge_id": None}


@pytest.mark.teslamate
def test_the_app_role_may_set_only_the_cost(pg, admin):
    with psycopg.connect(pg.app_url, autocommit=True) as conn:
        conn.execute("UPDATE public.charging_processes SET cost = 1 WHERE false")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE public.charging_processes SET car_id = 2 WHERE false")


# ---- service history ------------------------------------------------------------------

VISIT = {"service_visit_id": 12345679, "service_visit_number": "SV12345679", "status": "delivered", "visit_type": "service_center",
         "checked_in_at": "2026-09-30T23:02:11Z", "completed_at": "2026-10-01T02:00:00Z", "location": {"name": "Example Service Centre"}}
DETAIL = {"12345679": {**VISIT, "work_items": [
    {"correction_code": "33031200", "description": "Brake Fluid Check", "pay_type": "customer_pay"},
    {"correction_code": "34010105", "description": "Tire Rotation", "pay_type": "customer_pay"},
    {"correction_code": "18100102", "description": "Filter - Cabin (Remove & Replace)", "pay_type": "customer_pay"}],
    "cost": {"currency": "AUD", "subtotal": 100, "tax": 10, "total": 110, "paid": 110, "due": 0}}}


def service(admin, fake):
    return tesla.sync_service(admin, fleet(fake), "NA", "access")


def test_a_service_visit_becomes_a_service_expense(admin, car):
    service(admin, FakeTesla(visits=[VISIT], details=DETAIL))
    e = admin.execute("SELECT e.*, c.name AS category FROM garagebooks.expense e JOIN garagebooks.category c ON c.id = e.category_id").fetchone()
    assert e["category"] == "Service" and e["amount"] == Decimal("110.00") and e["vendor"] == "Example Service Centre"
    assert "12345679" in e["notes"] and "Cabin (Remove & Replace)" in e["notes"]
    assert e["occurred_at"] == datetime(2026, 10, 1, 2, 0, tzinfo=UTC)


def test_the_service_items_the_work_names_are_ticked(admin, car):
    service(admin, FakeTesla(visits=[VISIT], details=DETAIL))
    names = [r["item"] for r in admin.execute("SELECT item FROM garagebooks.expense_service")]
    assert sorted(names) == ["Brake fluid", "Cabin air filter", "Tyre rotation"]      # Tesla's "Tire Rotation", "Filter - Cabin"


def test_a_warranty_visit_is_recorded_at_nothing(admin, car):
    detail = {"12345679": {**DETAIL["12345679"], "cost": None}}
    service(admin, FakeTesla(visits=[VISIT], details=detail))
    e = admin.execute("SELECT amount, notes FROM garagebooks.expense").fetchone()
    assert e["amount"] == 0 and "no charge" in e["notes"]


def test_a_visit_is_brought_in_once(admin, car):
    fake = FakeTesla(visits=[VISIT], details=DETAIL)
    service(admin, fake)
    service(admin, fake)
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 1


# ---- the page and the sign-in ---------------------------------------------------------

@pytest.fixture()
def web(pg, admin, monkeypatch):
    monkeypatch.delenv("BASE_PATH", raising=False)
    monkeypatch.setenv("APP_TZ", "Australia/Brisbane")
    monkeypatch.setenv("GARAGEBOOKS_ENCRYPTION_KEY", KEY)
    fake = FakeTesla([session()], [VISIT], DETAIL)
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row), tesla_transport=fake)
    app.testing = True
    app.fake = fake
    return app.test_client(), fake


def connect_tesla(client):
    client.post("/tesla/credentials", headers=ORIGIN, data={"client_id": "client-id-123", "client_secret": "s3cret", "region": "NA"})
    page = client.post("/tesla/connect", headers=ORIGIN)
    url = [u for u in page.get_data(as_text=True).split('"')
           if urlparse(u.replace("&amp;", "&")).hostname == "auth.tesla.com"][0].replace("&amp;", "&")
    q = parse_qs(urlparse(url).query)
    return client.get("/tesla/callback", query_string={"code": "abc", "state": q["state"][0]}), q


def test_the_page_says_how_to_turn_it_on_without_the_key(pg, admin, monkeypatch):
    monkeypatch.delenv("GARAGEBOOKS_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("EXPENSES_ENCRYPTION_KEY", raising=False)
    app = create_app(connect=lambda: psycopg.connect(pg.app_url, row_factory=dict_row))
    app.testing = True
    page = app.test_client().get("/tesla")
    assert page.status_code == 200 and b"GARAGEBOOKS_ENCRYPTION_KEY" in page.data
    assert app.test_client().post("/tesla/connect", headers=ORIGIN).status_code == 404


def test_sign_in_stores_the_refresh_token_encrypted(web, admin):
    client, fake = web
    r, q = connect_tesla(client)
    assert r.status_code == 303
    assert q["client_id"] == ["client-id-123"] and q["redirect_uri"] == ["http://localhost/tesla/callback"]
    assert "vehicle_charging_cmds" in q["scope"][0] and "offline_access" in q["scope"][0]
    row = admin.execute("SELECT * FROM garagebooks.tesla_account").fetchone()
    assert "refresh-0" not in row["refresh_token"] and "s3cret" not in row["client_secret"] and row["auth_state"] is None


def test_a_callback_from_another_browser_is_refused(web, admin):
    client, _ = web
    client.post("/tesla/credentials", headers=ORIGIN, data={"client_id": "client-id-123", "client_secret": "s", "region": "NA"})
    client.post("/tesla/connect", headers=ORIGIN)
    client.delete_cookie("tesla_sign_in")
    assert client.get("/tesla/callback", query_string={"code": "abc", "state": "guess"}).status_code == 400
    assert admin.execute("SELECT refresh_token FROM garagebooks.tesla_account").fetchone()["refresh_token"] is None


def test_the_sync_button_brings_both_in_and_rotates_the_refresh_token(web, admin, car):
    client, fake = web
    connect_tesla(client)
    page = client.post("/tesla/sync", headers=ORIGIN)
    assert page.status_code == 200 and b"1 new charges" in page.data and b"1 new service visits" in page.data
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 2
    assert fake.refreshes == 1 and tesla.Fleet(KEY).decrypt(
        admin.execute("SELECT refresh_token FROM garagebooks.tesla_account").fetchone()["refresh_token"]) == "refresh-1"


def test_a_refused_sign_in_is_recorded_and_said(web, admin, car):
    client, fake = web
    connect_tesla(client)
    fake.refreshes = 5          # Tesla no longer knows the stored token
    page = client.post("/tesla/sync", headers=ORIGIN)
    assert b"no longer accepts" in page.data
    assert admin.execute("SELECT signin_lost_at FROM garagebooks.tesla_account").fetchone()["signin_lost_at"] is not None


def test_disconnect_keeps_what_was_brought_in(web, admin, car):
    client, _ = web
    connect_tesla(client)
    client.post("/tesla/sync", headers=ORIGIN)
    client.post("/tesla/disconnect", headers=ORIGIN)
    assert admin.execute("SELECT refresh_token FROM garagebooks.tesla_account").fetchone()["refresh_token"] is None
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense").fetchone()["n"] == 2


def test_the_jobs_do_nothing_until_tesla_is_connected(web, admin):
    client, _ = web
    scheduler = client.application.extensions["scheduler"]
    assert {"tesla_charging", "tesla_service"} <= set(scheduler.jobs)
    assert scheduler.jobs["tesla_charging"].run(admin) == "no Tesla connected"


@pytest.mark.parametrize(("amount", "currency", "said"), [
    (Decimal("12.5"), "AUD", "$12.50 AUD"), (Decimal("9"), "GBP", "£9.00 GBP"), (Decimal("3"), "EUR", "€3.00 EUR"),
    (Decimal("4"), "XYZ", "4.00 XYZ"), (Decimal("5"), "", "5.00")])
def test_an_amount_is_said_in_its_own_currency(amount, currency, said):
    assert tesla.money_text(amount, currency) == said


@pytest.mark.teslamate
def test_the_sync_button_finds_the_car_by_teslamates_vin_when_none_is_stored(web, admin):
    client, _ = web
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    admin.execute("UPDATE garagebooks.car SET vin = NULL WHERE id = 1")
    connect_tesla(client)
    page = client.post("/tesla/sync", headers=ORIGIN)
    assert b"1 cars matched by VIN" in page.data and b"1 new charges" in page.data and b"1 new service visits" in page.data
    assert admin.execute("SELECT vin FROM garagebooks.car WHERE id = 1").fetchone()["vin"] == VIN


@pytest.mark.teslamate
def test_when_tesla_refuses_the_vehicle_list_cars_are_linked_from_teslamates_vin(web, admin):
    """/api/1/vehicles can answer 412 while the charging history works (the CLI never calls it)."""
    client, fake = web
    fake.fail["/api/1/vehicles"] = 412
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    admin.execute("UPDATE garagebooks.car SET vin = NULL WHERE id = 1")
    connect_tesla(client)
    page = client.post("/tesla/sync", headers=ORIGIN)
    assert b"1 new charges" in page.data and b"1 cars matched by VIN" in page.data
    assert admin.execute("SELECT vin FROM garagebooks.car WHERE id = 1").fetchone()["vin"] == VIN


@pytest.mark.teslamate
def test_cars_can_be_matched_by_teslamates_vin_without_asking_tesla(admin):
    """Service history is read by VIN, so its sync matches from TeslaMate alone (no /api/1/vehicles, which needs registration)."""
    admin.execute("UPDATE public.cars SET vin = %s WHERE id = 1", (VIN,))
    admin.execute("UPDATE garagebooks.car SET vin = NULL WHERE id = 1")
    fake = FakeTesla()
    assert tesla.link_vehicles(admin, None, "NA", "access", TM_OK) == (1, [])
    assert not fake.calls
    assert admin.execute("SELECT vin FROM garagebooks.car WHERE id = 1").fetchone()["vin"] == VIN


def test_only_the_charging_sync_asks_tesla_for_the_vehicle_list(web, admin, car):
    client, fake = web
    connect_tesla(client)
    client.post("/tesla/sync", headers=ORIGIN)
    assert sum(url.endswith("/api/1/vehicles") or "/api/1/vehicles?" in url for _, url in fake.calls) == 1


def test_a_412_on_the_vehicle_list_doesnt_stop_charging_from_syncing(web, admin, car):
    client, fake = web
    fake.fail["/api/1/vehicles"] = 412
    connect_tesla(client)
    page = client.post("/tesla/sync", headers=ORIGIN)
    assert b"1 new charges" in page.data and b"refused its vehicle list" in page.data


def test_a_charges_site_is_its_location_found_on_openstreetmap(admin, car):
    asked = []

    def locate(text):
        asked.append(text)
        return Decimal("-26.567000"), Decimal("152.950000")
    tesla.sync_charging(admin, fleet(FakeTesla([session()])), "NA", "access", kept(admin), NO_TESLAMATE, True, locate=locate)
    e = admin.execute("SELECT vendor, place, latitude, longitude FROM garagebooks.expense").fetchone()
    assert e == {"vendor": "Tesla", "place": "Example Supercharger", "latitude": Decimal("-26.567000"), "longitude": Decimal("152.950000")}
    assert asked == ["Example Supercharger"]


def test_a_site_that_isnt_found_is_still_the_location(admin, car):
    tesla.sync_charging(admin, fleet(FakeTesla([session()])), "NA", "access", kept(admin), NO_TESLAMATE, True, locate=lambda t: None)
    e = admin.execute("SELECT place, latitude FROM garagebooks.expense").fetchone()
    assert e == {"place": "Example Supercharger", "latitude": None}
    sync(admin, FakeTesla([session(sid=222, start="2026-11-25T10:00:00+10:00", total=20.0)]), kept(admin))                      # and with no lookup at all
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE place = 'Example Supercharger'").fetchone()["n"] == 2


def test_charges_brought_in_earlier_get_their_location_and_vendor_put_right(admin, car):
    """Before, the site name was the vendor. Only an expense still showing exactly that is changed."""
    sync(admin, FakeTesla([session(), session(sid=222, start="2026-11-25T10:00:00+10:00", total=20.0)]), kept(admin))
    admin.execute("UPDATE garagebooks.expense SET vendor = 'Example Supercharger', place = NULL")
    admin.execute("UPDATE garagebooks.expense SET vendor = 'My own name' WHERE id = (SELECT min(id) FROM garagebooks.expense)")
    tesla.sync_charging(admin, fleet(FakeTesla([session(), session(sid=222, start="2026-11-25T10:00:00+10:00", total=20.0)])), "NA", "access", kept(admin), NO_TESLAMATE, True,
                        locate=lambda t: (Decimal("-26.5"), Decimal("152.9")))
    rows = admin.execute("SELECT vendor, place, latitude FROM garagebooks.expense ORDER BY id").fetchall()
    assert rows == [{"vendor": "My own name", "place": "Example Supercharger", "latitude": Decimal("-26.500000")},
                    {"vendor": "Tesla", "place": "Example Supercharger", "latitude": Decimal("-26.500000")}]


def test_the_tesla_page_links_to_the_expenses_it_brought_in(web, admin, car):
    client, _ = web
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor) VALUES (1, %s, %s, 9.00, 'Plain Garage')",
                  (category_id(admin, "Charging"), datetime(2026, 10, 1, 2, 0, tzinfo=UTC)))
    connect_tesla(client)
    assert b"1 new charges" in client.post("/tesla/sync", headers=ORIGIN).data
    page = client.get("/tesla").get_data(as_text=True)
    assert 'href="/?source=tesla"' in page
    shown = client.get("/?source=tesla").get_data(as_text=True)
    assert "Tesla" in shown and "Plain Garage" not in shown
    assert "from Tesla" in shown and "Plain Garage" in client.get("/").get_data(as_text=True)


def test_grafana_charge_link_is_built_from_the_dashboard_setting():
    """TeslaMate's Charge Details dashboard (uid BHhxFeZRz, read from TeslaMate's own source): its charge variable is
    charging_process_id, and it needs the car and a time range round the charge (it opens on the last 12 hours)."""
    from garagebooks import db
    when = datetime(2026, 3, 13, 1, 0, tzinfo=UTC)
    want = ("https://example.com/grafana/d/BHhxFeZRz/charge-details?orgId=1&from=1773360000000&to=1773406800000"
            "&var-car_id=7&var-charging_process_id=42")
    assert db.grafana_charge_url("https://example.com/grafana/d/garagebooks-tco", 42, 7, when) == want
    assert db.grafana_charge_url("https://example.com/grafana/", 42, 7, when) == want
    assert db.grafana_charge_url("https://example.com/grafana/", 42, None, when).endswith("&var-charging_process_id=42")
    assert "var-car_id" not in db.grafana_charge_url("https://example.com/grafana/", 42, None, when)
    assert db.grafana_charge_url(None, 42, 7, when) is None and db.grafana_charge_url("https://example.com/grafana/", None, 7, when) is None


def test_an_expense_matched_to_a_teslamate_charge_links_to_it_in_grafana(web, admin, car):
    client, _ = web
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor, teslamate_charge_id) "
                  "VALUES (1, %s, %s, 0, 'Linked Supercharger', 42)", (category_id(admin, "Charging"), datetime(2026, 10, 1, 2, 0, tzinfo=UTC)))
    admin.execute("UPDATE garagebooks.setting SET grafana_url = NULL")             # whatever FQDN_TM filled in
    assert "charge-details" not in client.get("/").get_data(as_text=True)          # no Grafana address saved
    admin.execute("UPDATE garagebooks.setting SET grafana_url = 'https://example.com/grafana/d/garagebooks-tco'")
    page = client.get("/").get_data(as_text=True)
    assert "/d/BHhxFeZRz/charge-details?orgId=1&amp;from=" in page and "&amp;var-charging_process_id=42" in page
    eid = admin.execute("SELECT id FROM garagebooks.expense WHERE teslamate_charge_id = 42").fetchone()["id"]
    assert "var-charging_process_id=42" in client.get(f"/{eid}/edit").get_data(as_text=True)


def test_a_synced_charge_shows_no_fuel_fields_and_keeps_the_site_out_of_the_vendor(web, admin, car):
    client, _ = web
    connect_tesla(client)
    assert b"1 new charges" in client.post("/tesla/sync", headers=ORIGIN).data
    row = admin.execute("SELECT id, vendor, place FROM garagebooks.expense").fetchone()
    assert row["vendor"] == "Tesla" and row["place"] == "Example Supercharger"
    page = client.get(f"/{row['id']}/edit").get_data(as_text=True)
    assert 'id="litres-fields"' in page and re.search(r'id="litres-fields"[^>]*hidden', page)
    assert re.search(r'id="fuel-after"[^>]*hidden', page)


def test_register_on_the_page_saves_the_domain_and_clears_the_412(web, admin, car):
    client, fake = web
    fake.registered = False
    connect_tesla(client)
    assert b"registered yet" in client.post("/tesla/sync", headers=ORIGIN).data       # Tesla's 412, said plainly
    r = client.post("/tesla/register", headers=ORIGIN, data={"domain": "Example.com"})
    assert r.status_code == 303 and fake.registrations == [{"domain": "example.com"}]
    row = admin.execute("SELECT domain, registered_at FROM garagebooks.tesla_account").fetchone()
    assert row["domain"] == "example.com" and row["registered_at"] is not None
    assert b"1 new charges" in client.post("/tesla/sync", headers=ORIGIN).data


def test_a_bad_domain_is_refused_before_tesla_is_asked(web, admin):
    client, fake = web
    connect_tesla(client)
    for bad in ("https://example.com", "example.com/path", "nodots", "a..b.com", ""):
        r = client.post("/tesla/register", headers=ORIGIN, data={"domain": bad})
        assert r.status_code == 400 and b"such as example.com" in r.data
    assert fake.registrations == []


def test_a_refused_registration_shows_teslas_reason_and_is_not_marked_registered(web, admin):
    client, fake = web
    connect_tesla(client)
    fake.register_status = 424
    r = client.post("/tesla/register", headers=ORIGIN, data={"domain": "example.com"})
    assert r.status_code == 400 and b"public key not found" in r.data
    assert admin.execute("SELECT registered_at FROM garagebooks.tesla_account").fetchone()["registered_at"] is None
