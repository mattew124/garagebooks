"""Odometer declarations (declarations.py, pdfform.py): the form is filled and signed, periods split on the tax-year
date, and the same email is never sent twice. Microsoft is FakeGraph, the form is tests/forms.py, all values invented."""

import base64
import io
import json
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

import pikepdf
import pytest
from pyhanko.pdf_utils.reader import PdfFileReader
from pyhanko.sign.validation import validate_pdf_signature
from pyhanko_certvalidator import ValidationContext

from garagebooks import db, declarations, jobs, notices, pdfform
from garagebooks.onedrive import OneDriveError
from tests.fake_connector import Fake
from tests.forms import CHOICES, form
from tests.test_claims import ORIGIN, make_client
from tests.test_onedrive import CLIENT_ID, KEY, SECRET, FakeMicrosoft, sign_in, start_sign_in  # noqa: F401

BRISBANE = ZoneInfo("Australia/Brisbane")
NOW = datetime(2026, 5, 20, 10, 0, tzinfo=BRISBANE)
MAPPING = {"Start date": "opening_date", "Start km": "opening_odometer", "End date": "closing_date",
           "End km": "closing_odometer", "Signed on": "date_signed"}


class FakeGraph(FakeMicrosoft):
    """FakeMicrosoft, and sending mail, looking a file up by name and keeping what is uploaded."""

    def __init__(self):
        super().__init__()
        self.sent, self.files, self.scopes = [], {}, []
        self.send_answer = 202            # a status, or an exception to raise
        self.upload_fails = 0             # how many uploads fail after the file arrives
        self.login = "owner@example.com"  # who signs in

    def __call__(self, method, url, data=None, headers=None, raw=False):
        path = unquote(urlparse(url).path)
        if path.endswith("/oauth2/v2.0/token"):
            sent = parse_qs(data.decode())
            self.scopes.append((sent["grant_type"][0], sent["scope"][0]))
            status, body = super().__call__(method, url, data, headers, raw)
            return status, {**body, "scope": sent["scope"][0]} if status == 200 else body
        if path.endswith("/me/sendMail"):
            self.calls.append((method, url, data, headers))
            if isinstance(self.send_answer, BaseException):
                raise self.send_answer
            if self.send_answer in (200, 202):
                self.sent.append(json.loads(data)["message"])
            return self.send_answer, {}
        if path.endswith("/v1.0/me"):
            return 200, {"displayName": "Sending Owner", "userPrincipalName": self.login}
        if method == "PUT" and path.endswith(":/content"):
            name = path.split(":/")[1].removesuffix(":")
            self.files.setdefault(name, []).append(data)
            if self.upload_fails:
                self.upload_fails -= 1
                raise OneDriveError("Couldn't reach Microsoft: timed out")
            return 201, {"webUrl": f"https://onedrive.live.com?cid=ABC&id=U{len(self.files)}"}
        if method == "GET" and "/me/drive/items/INV:/" in path:
            name = path.split("INV:/")[1]
            if name not in self.files:
                return 404, {}
            return 200, {"size": len(self.files[name][-1]), "webUrl": "https://onedrive.live.com?cid=ABC&id=FOUND"}
        return super().__call__(method, url, data, headers, raw)


@pytest.fixture()
def graph():
    return FakeGraph()


@pytest.fixture()
def client(pg, admin, graph, monkeypatch, tmp_path):
    monkeypatch.setattr(declarations, "now_here", lambda _ctx: NOW)
    return make_client(pg, monkeypatch, tmp_path, None, transport=graph, GARAGEBOOKS_ENCRYPTION_KEY=KEY)


def sent_said(said, note=""):
    return said.startswith(f"Test car: declaration sent{note}, next one due ")


def ctx_of(client):
    """The application context, as the scheduled job gets it."""
    job = client.application.extensions["scheduler"].jobs["declarations"]
    return next(c.cell_contents for c in job.run.__closure__ if hasattr(c.cell_contents, "connect"))


def reading(admin, day, km, car=1):
    admin.execute("INSERT INTO garagebooks.odometer_reading (car_id, read_at, km) VALUES (%s, %s, %s)",
                  (car, datetime.combine(day, datetime.min.time(), BRISBANE) + timedelta(hours=8), km))


def configure(admin, template=None, **values):
    values = {"car_id": 1, "enabled": True, "recipient": "claims@example.com", "signer_name": "Sample Person",
              "previous_date": date(2026, 5, 1), "previous_odometer": 10_000,
              "template": template or form(), "template_name": "form.pdf", "template_at": NOW,
              "fields": {k: {"source": v, "text": ""} for k, v in MAPPING.items()},
              "signature_field": "Signature1", "send_from": "other", **values}
    values.setdefault("mapped_fields", declarations.field_set(pdfform.fields(values["template"])))
    car = values.pop("car_id")
    own = {k: values.pop(k) for k in ("previous_date", "previous_odometer", "folder_id", "folder_path") if k in values}
    with db.psycopg.connect(admin.info.dsn, password=admin.info.password, row_factory=db.dict_row) as conn:
        db.save_declaration_settings(conn, **values)
        db.save_declaration_car(conn, car, **own)


def connect_sender(client, graph):
    client.post("/onedrive/credentials", data={"client_id": CLIENT_ID, "client_secret": SECRET}, headers=ORIGIN)
    page = client.post("/settings/claims/declaration/connect", headers=ORIGIN).data.decode()
    href = page.split('id="continue-sign-in" href="', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    query = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    graph.challenge = query["code_challenge"]
    assert query["scope"] == "Mail.Send User.Read offline_access"
    resp = client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}")
    assert resp.status_code == 303 and "declarations" in resp.headers["Location"]


@pytest.fixture()
def ready(client, graph, admin):
    """Configured, the sender connected, the odometer at 10,500 km."""
    connect_sender(client, graph)
    configure(admin)
    per_km_lease(admin)
    reading(admin, date(2026, 5, 19), 10_500)
    return ctx_of(client)


def per_km_lease(admin, reimbursed=True, start="2024-01-01", end="2029-01-01"):
    """Declarations are only for a lease that has its home charging claimed per kilometre."""
    admin.execute("DELETE FROM garagebooks.lease")
    admin.execute("DELETE FROM garagebooks.car_charging_method")
    if reimbursed:
        admin.execute("INSERT INTO garagebooks.car_charging_method VALUES (1, 2023, 'per_km')")
    admin.execute("INSERT INTO garagebooks.lease (car_id, financier, start_date, end_date, term_months, pay_frequency,"
                  " car_cost) VALUES (1, 'Example Finance', %s, %s, 36, 'weekly', 50000)", (start, end))


def folder(client, graph, admin):
    """OneDrive connected (on the registration already saved) and a folder chosen for the copies."""
    query = start_sign_in(client, graph)
    assert client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}").status_code == 303
    admin.execute("UPDATE garagebooks.declaration_car SET folder_id = 'INV', folder_path = '/Declarations'")


def states(admin):
    return [r["status"] for r in admin.execute("SELECT status FROM garagebooks.declaration ORDER BY id")]


def values(pdf):
    return {f.name: f.value for f in _fields_of_signed(pdf)}


def _fields_of_signed(pdf):
    with pikepdf.open(io.BytesIO(pdf)) as opened:
        return [pdfform.Field(name, kind, pdfform._value(value)) for name, kind, value, _o, _w in pdfform._terminals(opened)
                if kind != pdfform.SIGNATURE]


def attachments(message):
    return {a["name"]: base64.b64decode(a["contentBytes"]) for a in message["attachments"]}


def assert_signed(pdf):
    (signature,) = PdfFileReader(io.BytesIO(pdf), strict=False).embedded_signatures
    status = validate_pdf_signature(signature, ValidationContext(trust_roots=[signature.signer_cert]))
    assert status.intact and status.valid and status.trusted
    assert signature.field_name == "Signature1" and status.md_algorithm == "sha384"
    assert signature.signer_cert.subject.native["common_name"] == "Sample Person"


# ---- periods -----------------------------------------------------------------------------------------------------

MARCH = (31, 3)


@pytest.mark.parametrize(("previous", "today", "split", "expected"), [
    pytest.param(date(2026, 5, 1), date(2026, 5, 20), MARCH,
                 [(date(2026, 5, 1), date(2026, 5, 20), False)], id="no-boundary"),
    pytest.param(date(2026, 3, 20), date(2026, 4, 3), MARCH,
                 [(date(2026, 3, 20), date(2026, 3, 31), True), (date(2026, 4, 1), date(2026, 4, 3), False)], id="split"),
    pytest.param(date(2025, 3, 1), date(2026, 4, 3), MARCH,
                 [(date(2025, 3, 1), date(2025, 3, 31), True), (date(2025, 4, 1), date(2026, 3, 31), True),
                  (date(2026, 4, 1), date(2026, 4, 3), False)], id="two-years"),
    pytest.param(date(2026, 3, 20), date(2026, 3, 31), MARCH,
                 [(date(2026, 3, 20), date(2026, 3, 31), True)], id="today-is-the-date"),
    pytest.param(date(2026, 3, 31), date(2026, 4, 14), MARCH,
                 [(date(2026, 4, 1), date(2026, 4, 14), False)], id="follows-a-year-end"),
    pytest.param(date(2026, 3, 20), date(2026, 4, 3), None,
                 [(date(2026, 3, 20), date(2026, 4, 3), False)], id="split-off"),
    pytest.param(date(2025, 6, 20), date(2025, 7, 3), (30, 6),
                 [(date(2025, 6, 20), date(2025, 6, 30), True), (date(2025, 7, 1), date(2025, 7, 3), False)],
                 id="another-date"),
])
def test_periods(previous, today, split, expected):
    assert declarations.periods(previous, today, split) == expected


@pytest.mark.parametrize(("raw", "ok"), [
    ("{closing_date:%y%m%d} - {closing_odo}.pdf", True), ("{run_date:%d %b %Y} ({opening_odo})", True),
    ("{closing_date.__class__}", False), ("{closing_odo[0]}", False), ("{closing_date!r}", False),
    ("{closing_date:%D}", False), ("{closing_date:%y/%m}", False), ("a/b {closing_odo}", False),
    ("a\\b", False), ("{unknown}", False), ("{}", False), ("{closing_odo:>999999}", False),
    ("{closing_date:{run_date}}", False), ("{closing_odo", False),
])
def test_file_name_patterns(raw, ok):
    if ok:
        assert declarations.parse_name_pattern(raw, declarations.DEFAULT_NAME) == raw
    else:
        with pytest.raises(ValueError):
            declarations.parse_name_pattern(raw, declarations.DEFAULT_NAME)


# ---- the form ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("data", "said"), [
    pytest.param(b"not a pdf", "can't|isn't a PDF", id="not-a-pdf"),
    pytest.param(form(text={}, signatures=(), tick=False), "no form fields", id="no-fields"),
])
def test_a_template_that_cant_be_used_is_refused(client, admin, data, said):
    resp = client.post("/settings/claims/declaration/template", headers=ORIGIN, content_type="multipart/form-data",
                       data={"template": (io.BytesIO(data), "form.pdf")})
    assert resp.status_code == 400
    assert any(s in resp.data.decode().replace("&#39;", "'") for s in said.split("|"))
    assert admin.execute("SELECT template FROM garagebooks.declaration_setting").fetchone()["template"] is None


def upload(client, data):
    return client.post("/settings/claims/declaration/template", headers=ORIGIN, content_type="multipart/form-data",
                       data={"template": (io.BytesIO(data), "form.pdf")})


def select_of(page, name):
    return page.split(f'name="source:{name}"', 1)[1].split("</select>", 1)[0]


PROFILE = {"provider": "Example Salary Packaging",
           "values": [{"key": "member_no", "label": "Member number", "value": "AB12345"},
                      {"key": "holder", "label": "Member name", "value": "Sample Person"}]}


def keep_profile(admin):
    admin.execute("UPDATE garagebooks.declaration_setting SET profile = %s, profile_at = now()", (json.dumps(PROFILE),))


def test_fields_are_listed_by_the_words_beside_them_and_choices_survive_a_new_upload(client, admin):
    labels = {"Start km": "Opening reading (km)", "End km": "Closing reading (km)"}
    assert upload(client, form(labels=labels)).status_code == 303
    page = client.get("/settings/claims").data.decode()
    assert "Opening reading (km)" in page and "Closing reading (km)" in page
    assert 'name="source:End km"' in page and "End km" in page          # the field's own name is still shown
    client.post("/settings/claims/declaration", headers=ORIGIN,
                data={"source:End km": "closing_odometer", "source:Comment": "text", "text:Comment": "Hello"})
    assert upload(client, form(text={"End km": "", "New one": ""})).status_code == 303
    row = admin.execute("SELECT fields, signature_field FROM garagebooks.declaration_setting").fetchone()
    assert row == {"fields": {"End km": {"source": "closing_odometer", "text": ""}}, "signature_field": "Signature1"}


@pytest.mark.parametrize(("labels", "field", "suggested"), [
    pytest.param({}, "Customer", "profile:member_no", id="value-already-in-the-form"),
    pytest.param({"Comment": "Member Number:"}, "Comment", "profile:member_no", id="label-matches"),
    pytest.param({"Comment": "Name of member"}, "Comment", "profile:holder", id="same-words-in-another-order"),
    pytest.param({"Comment": "Vehicle colour"}, "Comment", "keep", id="nothing-alike"),
])
def test_a_field_never_chosen_is_suggested_and_only_applies_once_saved(client, admin, labels, field, suggested):
    keep_profile(admin)
    assert upload(client, form(labels=labels)).status_code == 303
    admin.execute("UPDATE garagebooks.declaration_setting SET profile = %s", (json.dumps(PROFILE),))
    page = client.get("/settings/claims").data.decode()
    assert f'<option value="{suggested}" selected>' in select_of(page, field)
    row = admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone()
    assert row["fields"] == {} and (field not in declarations.mapping(row, declarations.template_fields(row))
                                    or declarations.mapping(row, declarations.template_fields(row))[field]["source"] == "keep")
    assert (f'data-suggested="{field}"' in page) == (suggested != "keep")


def test_the_profile_values_are_the_connectors_own_keys_and_labels(client, admin):
    keep_profile(admin)
    upload(client, form())
    options = select_of(client.get("/settings/claims").data.decode(), "Comment")
    assert "Member number (AB12345)" in options and "Member name (Sample Person)" in options
    assert 'value="profile:holder"' in options


@pytest.mark.parametrize(("chosen", "ticked", "use"), [
    pytest.param({}, "Yes", "Off", id="as-the-template"),
    pytest.param({"Agreed": "state:Off", "Use": "state:1"}, "Off", "1", id="chosen"),
])
def test_tick_boxes_and_option_groups_can_be_set(ready, admin, graph, client, chosen, ticked, use):
    data = form(choices=CHOICES)
    assert upload(client, data).status_code == 303
    page = client.get("/settings/claims").data.decode()
    assert "Vehicle use" in page and "Private and business" in select_of(page, "Use") and "I agree" in page
    post = {f"source:{k}": v for k, v in {**MAPPING, **chosen}.items()}
    assert client.post("/settings/claims/declaration", headers=ORIGIN, data={
        **post, "enabled": "1", "email_on": "1", "sign_on": "1", "split_on": "1", "cars": "1", "cars_posted": "1"}).status_code == 303
    assert sent_said(declarations.scheduled(ready))
    ((_name, pdf),) = attachments(graph.sent[0]).items()
    with pikepdf.open(io.BytesIO(pdf)) as opened:
        found = {name: (str(obj.V)[1:], [str(w.AS)[1:] for w in widgets])
                 for name, kind, _v, obj, widgets in pdfform._terminals(opened) if kind == "button"}
    assert found["Agreed"] == (ticked, [ticked])
    assert found["Use"] == (use, ["Off", "Off"] if use == "Off" else ["Off", "1"])


@pytest.mark.parametrize(("pattern", "part"), [
    pytest.param(declarations.DEFAULT_NAME, True, id="normal"),
    pytest.param(declarations.DEFAULT_YEAR_END_NAME, True, id="year-end"),
])
def test_no_default_file_name_is_tied_to_a_split_date(pattern, part):
    closing = date(2025, 6, 30)
    name = declarations.file_name(pattern, declarations.Part(date(2025, 6, 1), 1, closing, 2, part), date(2025, 7, 3))
    assert "Mar" not in name and "31 Mar" not in pattern


# ---- the profile and the form from the connector -------------------------------------------------------------------

@pytest.fixture()
def fake():
    server = Fake()
    server.url = server.start()
    yield server
    server.stop()


@pytest.fixture()
def linked(pg, admin, graph, fake, monkeypatch, tmp_path):
    """A client with the claims connector, the sender connected and an invented lease and reading."""
    monkeypatch.setattr(declarations, "now_here", lambda _ctx: NOW)
    client = make_client(pg, monkeypatch, tmp_path, fake.url, transport=graph, GARAGEBOOKS_ENCRYPTION_KEY=KEY)
    connect_sender(client, graph)
    per_km_lease(admin)
    reading(admin, date(2026, 5, 19), 10_500)
    return client


@pytest.mark.parametrize(("override", "kept"), [
    pytest.param(None, ["member_no", "holder"], id="fetched"),
    pytest.param((404, {"ok": False}), ["old"], id="unsupported"),
    pytest.param((409, {"ok": False, "needs": "signin"}), ["old"], id="needs-signin"),
])
def test_the_profile_comes_from_the_connector(linked, fake, admin, override, kept):
    admin.execute("UPDATE garagebooks.declaration_setting SET profile = %s",
                  (json.dumps({"provider": "p", "values": [{"key": "old", "label": "Old", "value": "1"}]}),))
    if override:
        fake.config["override"] = {"profile": override}
    assert linked.post("/settings/claims/declaration/profile", headers=ORIGIN).status_code == 303
    row = admin.execute("SELECT profile FROM garagebooks.declaration_setting").fetchone()
    assert [v["key"] for v in row["profile"]["values"]] == kept


def set_up_from_connector(linked, admin):
    """The form's address saved, the form fetched, and its fields mapped on the page."""
    assert linked.post("/settings/claims/declaration", headers=ORIGIN,
                       data={"form_url": "https://provider.example/forms/declaration"}).status_code == 303
    assert linked.post("/settings/claims/declaration/form", headers=ORIGIN).status_code == 303
    assert linked.post("/settings/claims/declaration", headers=ORIGIN, data={
        "enabled": "1", "email_on": "1", "sign_on": "1", "cars": "1", "cars_posted": "1", "recipient": "claims@example.com",
        "send_from": "other", "signer_name": "Sample Person", "previous_date_1": "2026-05-01",
        "previous_odometer_1": "10000", "signature_field": "sign", "source:f1": "opening_date",
        "source:f2": "opening_odometer", "source:f3": "closing_date", "source:f4": "closing_odometer",
        "source:f5": "profile:member_no", "source:tick": "state:Yes"}).status_code == 303
    admin.execute("UPDATE garagebooks.declaration_setting SET send_after = '09:00'")
    return ctx_of(linked)


def test_the_form_is_fetched_again_for_each_declaration_and_filled(linked, fake, admin, graph):
    ctx = set_up_from_connector(linked, admin)
    before = len([c for c in fake.calls if c[1] == "/v1/form"])
    assert sent_said(declarations.scheduled(ctx))
    assert len([c for c in fake.calls if c[1] == "/v1/form"]) == before + 1
    ((_name, pdf),) = attachments(graph.sent[0]).items()
    filled = values(pdf)
    assert (filled["f2"], filled["f4"], filled["f5"], filled["tick"]) == ("10000", "10500", "AB12345", "Yes")


def test_a_form_whose_fields_changed_is_not_sent_until_the_mapping_is_checked(linked, fake, admin, graph):
    ctx = set_up_from_connector(linked, admin)
    fake.config["form_fields"] = fake.config["form_fields"] + [["f6", "Something new"]]
    with pytest.raises(jobs.JobError, match="fields have changed"):
        declarations.scheduled(ctx)
    assert graph.sent == [] and states(admin) == []
    (told,) = notices.declaration_notices(admin, NOW)
    assert "check" in told.message.lower()
    assert "Something new" in linked.get("/settings/claims").data.decode()       # the new form, to map
    assert linked.post("/settings/claims/declaration", headers=ORIGIN, data={
        "enabled": "1", "email_on": "1", "sign_on": "1", "cars": "1", "cars_posted": "1", "source:f6": "keep"}).status_code == 303
    assert sent_said(declarations.scheduled(ctx))


@pytest.mark.parametrize("override", [
    pytest.param((409, {"ok": False, "needs": "signin"}), id="signed-out"),
    pytest.param((500, {"ok": False, "error": "boom"}), id="broken"),
    pytest.param((404, {"ok": False, "error": "no form"}), id="gone"),
    pytest.param((200, {"ok": True, "name": "x.pdf", "data_base64": "bm90IGEgcGRm", "sha256": "0" * 64}), id="damaged"),
])
def test_the_stored_form_is_used_when_the_connector_cant_give_it_and_that_is_said(linked, fake, admin, graph, override):
    ctx = set_up_from_connector(linked, admin)
    fake.config["override"] = {"form": override}
    preview = linked.get("/claims/declarations/preview?car=1").data.decode()
    assert "stored copy" in preview
    assert sent_said(declarations.scheduled(ctx), " (the stored copy of the form was used)")
    assert len(graph.sent) == 1


def test_a_preview_fetches_the_form_but_saves_nothing(linked, fake, admin):
    set_up_from_connector(linked, admin)
    before = admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone()
    assert linked.get("/claims/declarations/preview?car=1").status_code == 200
    assert admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone() == before


# ---- which account sends -------------------------------------------------------------------------------------------

READ_ONLY_MAIL = "Mail.Read User.Read offline_access"
READ_AND_SEND = "Mail.Read Mail.Send User.Read offline_access"


def connect_mailbox(client, graph):
    client.post("/onedrive/credentials", data={"client_id": CLIENT_ID, "client_secret": SECRET}, headers=ORIGIN)
    page = client.post("/mail/connect", headers=ORIGIN).data.decode()
    href = page.split('id="continue-sign-in" href="', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    query = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    graph.challenge, graph.granted = query["code_challenge"], query["scope"]
    assert client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}").status_code == 303
    return query["scope"]


@pytest.mark.parametrize(("chosen", "scope"), [
    pytest.param({}, READ_ONLY_MAIL, id="never-chosen"),
    pytest.param({"send_from": "other"}, READ_ONLY_MAIL, id="another-account"),
    pytest.param({"send_from": "mailbox", "email_on": "1"}, READ_AND_SEND, id="the-mailbox"),
])
def test_the_mailbox_asks_to_send_only_when_chosen(client, graph, chosen, scope):
    if chosen:
        assert client.post("/settings/claims/declaration", headers=ORIGIN, data=chosen).status_code == 303
    assert connect_mailbox(client, graph) == scope


@pytest.fixture()
def mailbox_ready(client, graph, admin):
    configure(admin, send_from="mailbox")
    per_km_lease(admin)
    reading(admin, date(2026, 5, 19), 10_500)
    return ctx_of(client)


def test_the_connected_mailbox_sends(mailbox_ready, client, graph, admin):
    connect_mailbox(client, graph)
    assert sent_said(declarations.scheduled(mailbox_ready))
    assert len(graph.sent) == 1
    assert [s for g, s in graph.scopes if g == "refresh_token"][-1] == READ_AND_SEND


def test_a_mailbox_connected_to_read_only_is_told_to_reconnect(mailbox_ready, client, graph, admin):
    admin.execute("UPDATE garagebooks.declaration_setting SET send_from = NULL")
    connect_mailbox(client, graph)
    admin.execute("UPDATE garagebooks.declaration_setting SET send_from = 'mailbox'")
    assert "Allow sending from" in client.get("/settings/claims").data.decode()
    with pytest.raises(jobs.JobError, match="Allow sending from the mailbox"):
        declarations.scheduled(mailbox_ready)
    assert graph.sent == [] and states(admin) == []
    connect_mailbox(client, graph)
    assert "Allow sending from" not in client.get("/settings/claims").data.decode()
    assert sent_said(declarations.scheduled(mailbox_ready))


# ---- one settings page ---------------------------------------------------------------------------------------------

def test_the_claims_settings_hold_what_claiming_configures_and_the_claims_page_the_actions(linked, admin):
    set_up_from_connector(linked, admin)
    settings_page = linked.get("/settings/claims").data.decode()
    for name in ("sync_on", "sync_days", "channel", "mail_from", "enabled", "recipient", "form_url", "send_from"):
        assert f'name="{name}"' in settings_page, name
    claims_page = linked.get("/claims").data.decode()
    assert 'name="sync_on"' not in claims_page and 'href="/settings/claims' in claims_page
    assert 'id="declarations"' in claims_page and "Send now" in claims_page and "Preview" in claims_page
    assert linked.get("/settings/declarations").status_code == 404


def test_the_sign_in_code_settings_are_saved_on_the_settings_page(linked, admin):
    assert linked.post("/settings/claims/code", headers=ORIGIN,
                       data={"channel": "email", "mail_from": "packager"}).status_code == 303
    row = admin.execute("SELECT claims_code_channel, claims_code_mail_from FROM garagebooks.setting").fetchone()
    assert (row["claims_code_channel"], row["claims_code_mail_from"]) == ("email", "packager")


@pytest.mark.parametrize("date_format, shown", [("%d/%m/%y", "20/05/26"), ("%d %B %Y", "20 May 2026")])
def test_the_sent_pdf_is_filled_and_signed(ready, admin, graph, date_format, shown):
    keep_profile(admin)
    admin.execute("UPDATE garagebooks.declaration_setting SET date_format = %s, fields = fields ||"
                  " '{\"Customer\": {\"source\": \"profile:holder\", \"text\": \"\"}}'", (date_format,))
    assert sent_said(declarations.scheduled(ready))
    (message,) = graph.sent
    ((name, pdf),) = attachments(message).items()
    assert name == "260520 - 10500 Form.pdf"
    assert message["toRecipients"][0]["emailAddress"]["address"] == "claims@example.com"
    filled = values(pdf)
    assert filled == {"Start date": date(2026, 5, 1).strftime(date_format), "Start km": "10000", "End date": shown,
                      "End km": "10500", "Signed on": shown, "Customer": "Sample Person", "Comment": "Kept as it is",
                      "Agreed": "Yes"}
    assert_signed(pdf)
    with pikepdf.open(io.BytesIO(pdf)) as opened:
        # pyHanko drops NeedAppearances when it signs, so each filled field must carry its own drawing.
        assert all("/AP" in w for _n, kind, _v, _o, widgets in pdfform._terminals(opened) if kind == "text" for w in widgets)
        sig = next(o for n, k, _v, o, _w in pdfform._terminals(opened) if k == "signature")
        assert int(sig.Ff) & 1


def test_an_unsigned_pdf_asks_viewers_to_draw_the_values(ready, admin, graph):
    admin.execute("UPDATE garagebooks.declaration_setting SET sign_on = false")
    declarations.scheduled(ready)
    ((_name, pdf),) = attachments(graph.sent[0]).items()
    assert not PdfFileReader(io.BytesIO(pdf), strict=False).embedded_signatures
    with pikepdf.open(io.BytesIO(pdf)) as opened:
        assert bool(opened.Root.AcroForm.NeedAppearances)


def test_split_sends_one_email_with_a_pdf_for_each_side(client, graph, admin, monkeypatch):
    connect_sender(client, graph)
    configure(admin, previous_date=date(2025, 3, 20), previous_odometer=1000)
    per_km_lease(admin)
    for day, km in ((date(2025, 3, 30), 1100), (date(2026, 3, 30), 9000), (date(2026, 5, 19), 9500)):
        reading(admin, day, km)
    declarations.scheduled(ctx_of(client))
    (message,) = graph.sent
    sent = attachments(message)
    assert list(sent) == ["260520 - 31 Mar (1100).pdf", "260520 - 31 Mar (9000).pdf", "260520 - 9500 Form.pdf"]
    assert [(v["Start date"], v["Start km"], v["End date"], v["End km"]) for v in map(values, sent.values())] == [
        ("20/03/25", "1000", "31/03/25", "1100"), ("01/04/25", "1100", "31/03/26", "9000"),
        ("01/04/26", "9000", "20/05/26", "9500")]
    for pdf in sent.values():
        assert_signed(pdf)


# ---- due, and refusals ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("change", "said", "sent"), [
    pytest.param({"enabled": False}, "off", 0, id="off"),
    pytest.param({"previous_date": date(2026, 5, 10)}, "Test car: next one due 24 May 2026 09:00", 0, id="not-due"),
    pytest.param({"previous_date": date(2026, 5, 10), "every_days": 10},
                 "Test car: declaration sent, next one due 30 May 2026 09:00", 1, id="due-on-the-day"),
    pytest.param({"previous_date": date(2026, 5, 6), "send_after": "11:00"},
                 "Test car: next one due 20 May 2026 11:00", 0, id="too-early"),
])
def test_when_the_job_sends(ready, admin, graph, change, said, sent):
    configure(admin, **change)
    assert declarations.scheduled(ready) == said
    assert len(graph.sent) == sent and len(states(admin)) == sent


@pytest.mark.parametrize(("change", "km", "said"), [
    pytest.param({"previous_date": None, "previous_odometer": None}, 10_500, "before GarageBooks", id="no-previous"),
    pytest.param({}, 9_000, "lower than the opening", id="went-backwards"),
    pytest.param({}, None, "isn't known", id="no-reading"),
    pytest.param({"fields": {}}, 10_500, "Choose which form field", id="nothing-mapped"),
    pytest.param({"signer_name": None}, 10_500, "signer's name", id="no-signer"),
])
def test_what_cant_be_declared_is_refused_and_told(client, graph, admin, change, km, said):
    connect_sender(client, graph)
    configure(admin, **change)
    per_km_lease(admin)
    if km:
        reading(admin, date(2026, 5, 19), km)
    else:
        reading(admin, date(2026, 4, 1), 9_999)      # from before the last declaration: says nothing about today
    with pytest.raises(jobs.JobError, match=said):
        declarations.scheduled(ctx_of(client))
    assert graph.sent == [] and states(admin) == []
    (told,) = notices.declaration_notices(admin, NOW)
    assert said in told.message


def test_the_next_one_carries_on_from_the_last_sent(ready, admin, graph, monkeypatch):
    declarations.scheduled(ready)
    later = NOW + timedelta(days=14)
    monkeypatch.setattr(declarations, "now_here", lambda _ctx: later)
    reading(admin, date(2026, 6, 2), 10_900)
    declarations.scheduled(ready)
    filled = values(next(iter(attachments(graph.sent[1]).values())))
    assert (filled["Start date"], filled["Start km"], filled["End km"]) == ("20/05/26", "10500", "10900")
    assert [n.title for n in notices.declaration_notices(admin, later)] == ["Odometer declaration sent (Test car)"] * 2


# ---- never twice ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("answer", "state"), [
    pytest.param(OneDriveError("timed out"), "sending", id="no-answer"),
    pytest.param(RuntimeError("boom"), "sending", id="crash"),
    pytest.param(503, "sending", id="server-error"),
    pytest.param(408, "sending", id="request-timeout"),
    pytest.param(403, "failed", id="refused"),
    pytest.param(429, "failed", id="throttled"),
])
def test_only_a_clear_refusal_is_tried_again(ready, admin, graph, answer, state):
    graph.send_answer = answer
    with pytest.raises(jobs.JobError):
        declarations.scheduled(ready)
    assert states(admin) == [state]
    graph.send_answer = 202
    if state == "failed":
        assert sent_said(declarations.scheduled(ready))
        assert len(graph.sent) == 1 and states(admin) == ["sent"]
    else:
        for _ in range(3):
            with pytest.raises(jobs.JobError, match="isn't known whether"):
                declarations.scheduled(ready)
        assert graph.sent == [] and states(admin) == ["sending"]
        with pytest.raises(declarations.Refused):
            declarations.send(ready, 1)
        assert [n.title for n in notices.declaration_notices(admin, NOW)] == [
            "Odometer declaration may not have been delivered"]


def test_a_process_that_died_while_sending_is_not_repeated(ready, admin, graph, monkeypatch):
    class Killed(BaseException):
        pass
    graph.send_answer = Killed()
    with pytest.raises(Killed):
        declarations.scheduled(ready)
    assert states(admin) == ["sending"]
    graph.send_answer = 202
    with pytest.raises(jobs.JobError):
        declarations.scheduled(ready)
    assert graph.sent == []


@pytest.mark.parametrize("step", ["_upload", "_message", "_email"])
def test_a_process_that_died_before_sending_resumes_without_duplicates(ready, client, admin, graph, monkeypatch, step):
    folder(client, graph, admin)

    class Killed(BaseException):
        pass

    def die(*_args):
        raise Killed()
    with monkeypatch.context() as patch:
        patch.setattr(declarations, step, die)
        with pytest.raises(Killed):
            declarations.scheduled(ready)
    assert graph.sent == [] and states(admin)[0] in ("prepared", "uploaded")
    assert sent_said(declarations.scheduled(ready))
    assert len(graph.sent) == 1 and states(admin) == ["sent"]
    assert {k: len(v) for k, v in graph.files.items()} == {"260520 - 10500 Form.pdf": 1}


def test_a_lost_answer_to_an_upload_doesnt_upload_twice(ready, client, admin, graph):
    folder(client, graph, admin)
    graph.upload_fails = 1
    with pytest.raises(jobs.JobError):
        declarations.scheduled(ready)
    assert states(admin) == ["failed"] and graph.sent == []
    declarations.scheduled(ready)
    assert len(graph.files["260520 - 10500 Form.pdf"]) == 1 and len(graph.sent) == 1
    assert admin.execute("SELECT uploaded_url FROM garagebooks.declaration_part").fetchone()["uploaded_url"].endswith("FOUND")


def test_two_processes_cannot_both_send(ready, admin, graph):
    with declarations.exclusive(ready) as mine:
        assert mine
        assert declarations.scheduled(ready) == "a declaration is being sent"
        with pytest.raises(declarations.Refused, match="right now"):
            declarations.send(ready, 1)
    assert graph.sent == [] and states(admin) == []


def test_the_database_refuses_a_second_unfinished_declaration(admin):
    insert = ("INSERT INTO garagebooks.declaration (car_id, car_name, status, closing_date, closing_odometer, total_km, email_on)"
              " VALUES (1, 'Test car', %s, '2026-05-20', 1, 1, true)")
    admin.execute(insert, ("sending",))
    with pytest.raises(db.psycopg.errors.UniqueViolation):
        admin.execute(insert, ("prepared",))


@pytest.mark.parametrize(("action", "state"), [("sent", "sent"), ("discard", "discarded")])
def test_the_owner_settles_one_of_unknown_fate(ready, client, admin, graph, action, state):
    graph.send_answer = 503
    with pytest.raises(jobs.JobError):
        declarations.scheduled(ready)
    (row,) = admin.execute("SELECT id FROM garagebooks.declaration").fetchall()
    assert client.post(f"/claims/declarations/{row['id']}/{action}", headers=ORIGIN).status_code == 303
    assert states(admin) == [state]


# ---- preview, send now, the sender ----------------------------------------------------------------------------------

def test_preview_changes_nothing(ready, client, admin, graph):
    before = admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone()
    calls = len(graph.calls)
    page = client.get("/claims/declarations/preview?car=1").data.decode()
    assert "260520 - 10500 Form.pdf" in page and "Nothing has been saved" in page
    pdf = client.get("/claims/declarations/preview/0.pdf?car=1")
    assert pdf.mimetype == "application/pdf"
    assert_signed(pdf.data)
    assert client.get("/claims/declarations/preview/1.pdf?car=1").status_code == 404
    assert admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone() == before
    assert states(admin) == [] and len(graph.calls) == calls


def test_send_now_shows_what_it_will_send_and_sends_once(ready, client, admin, graph):
    configure(admin, previous_date=date(2026, 5, 18), enabled=False)      # not due: the owner may still send
    page = client.post("/claims/declarations/send", data={"car": "1"}, headers=ORIGIN).data.decode()
    assert "10,000 km" in page and "10,500 km" in page and "claims@example.com" in page
    assert graph.sent == []
    token = page.split('name="confirm" value="', 1)[1].split('"', 1)[0]
    assert client.post("/claims/declarations/send", data={"car": "1", "confirm": token}, headers=ORIGIN).status_code == 303
    again = client.post("/claims/declarations/send", data={"car": "1", "confirm": token}, headers=ORIGIN)
    assert again.status_code == 400 and "already declared" in again.data.decode()
    assert len(graph.sent) == 1 and states(admin) == ["sent"]


def test_send_now_refuses_figures_that_moved_since_confirmation(ready, client, admin, graph):
    page = client.post("/claims/declarations/send", data={"car": "1"}, headers=ORIGIN).data.decode()
    token = page.split('name="confirm" value="', 1)[1].split('"', 1)[0]
    reading(admin, date(2026, 5, 20), 10_600)
    resp = client.post("/claims/declarations/send", data={"car": "1", "confirm": token}, headers=ORIGIN)
    assert resp.status_code == 400 and "changed since" in resp.data.decode()
    assert graph.sent == [] and states(admin) == []


def test_email_off_files_the_declaration_without_a_sender(client, graph, admin):
    configure(admin, email_on=False, recipient=None)
    per_km_lease(admin)
    reading(admin, date(2026, 5, 19), 10_500)
    assert declarations.scheduled(ctx_of(client)).startswith("Test car: declaration filed (email is off), next one due ")
    assert states(admin) == ["sent"] and graph.sent == []


def test_a_broken_sender_is_told_before_anything_is_due(ready, admin, graph):
    configure(admin, previous_date=date(2026, 5, 18))
    graph.refresh_ok = False
    with pytest.raises(jobs.JobError, match="expired"):
        declarations.scheduled(ready)
    row = admin.execute("SELECT * FROM garagebooks.onedrive_account").fetchone()
    assert row["send_signin_lost_at"] and not row["signin_lost_at"]
    assert [n.title for n in notices.declaration_notices(admin, NOW)] == ["Sending sign-in lost"]


def test_the_sender_is_asked_once_a_day(ready, admin, graph):
    configure(admin, previous_date=date(2026, 5, 18))
    for _ in range(3):
        declarations.scheduled(ready)
    assert [s for g, s in graph.scopes if g == "refresh_token"] == ["Mail.Send User.Read offline_access"]


def test_the_sender_leaves_the_other_sign_ins_alone(client, graph, admin):
    sign_in(client, graph)
    before = admin.execute("SELECT refresh_token, account, signed_in_at FROM garagebooks.onedrive_account").fetchone()
    connect_sender_only = client.post("/settings/claims/declaration/connect", headers=ORIGIN).data.decode()
    href = connect_sender_only.split('id="continue-sign-in" href="', 1)[1].split('"', 1)[0].replace("&amp;", "&")
    query = {k: v[0] for k, v in parse_qs(urlparse(href).query).items()}
    graph.challenge = query["code_challenge"]
    client.get(f"/microsoft/callback?code=AUTH-CODE&state={query['state']}")
    row = admin.execute("SELECT * FROM garagebooks.onedrive_account").fetchone()
    assert {k: row[k] for k in before} == before
    assert row["send_account"] == "Sending Owner" and row["send_refresh_token"].startswith("gb2.")
    client.post("/settings/claims/declaration/disconnect", headers=ORIGIN)
    row = admin.execute("SELECT * FROM garagebooks.onedrive_account").fetchone()
    assert row["send_refresh_token"] is None and row["refresh_token"] == before["refresh_token"]


@pytest.mark.parametrize(("data", "said"), [
    ({"recipient": "a@b.com, c@d.com"}, "one email address"),
    ({"split_on": "1", "split_day": "29", "split_month": "2"}, "every year"),
    ({"name_format": "{closing_date.year}"}, "Use only"),
    ({"previous_date_1": "2026-05-01", "previous_odometer_1": ""}, "both the date and the odometer"),
    ({"enabled": "1"}, "Choose the cars"),
])
def test_settings_that_cant_work_are_refused(client, admin, data, said):
    before = admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone()
    resp = client.post("/settings/claims/declaration", data=data, headers=ORIGIN)
    assert resp.status_code == 400 and said in resp.data.decode()
    assert admin.execute("SELECT * FROM garagebooks.declaration_setting").fetchone() == before
