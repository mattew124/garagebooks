"""A new invoice found by the scheduled scans (the `mail` job in a car's mailbox folder, the `onedrive_folders` job
in its OneDrive folder) is read once and told: what was read from it, an Accept that opens the import page for that
one invoice, and a link to the file itself. What a folder already held when it was first watched is never told.

Microsoft is the stand-in of test_mailbox and test_onedrive; PDF text is canned. Every value is invented."""

from datetime import datetime, timezone

import pytest

from garagebooks import invoices, notices, sources
from tests.test_app import ORIGIN
from tests.test_mailbox import (TEXT, WEBLINK, choose_mail_folder, client, mailbox, message,  # noqa: F401 (fixtures)
                                ms, pdf_attachment)
from tests.test_notifications import Sender
from tests.test_onedrive import app_for, choose_folder, sign_in  # noqa: F401 (fixtures)

APP = "https://x.example/gb"
NOTIFY = "https://ntfy.example.invalid/topic"
WHEELS_PDF = b"%PDF-mail-wheels"
WHEELS_TEXT = "Invoice Date: 05/11/2026\n  Example Wheels Pty Ltd\n  Tyres\n  Total   $200.00\n"
NOW = datetime(2026, 11, 6, 9, tzinfo=timezone.utc)


def run_job(client, admin, name):
    app = client.application
    with app.app_context():
        return app.extensions["scheduler"].jobs[name].run(admin)


def found(admin, quiet=False):
    return admin.execute("SELECT * FROM garagebooks.found_invoice WHERE quiet = %s ORDER BY id", (quiet,)).fetchall()


def new_email(ms, mid="M9", content=WHEELS_PDF):
    ms.messages.append(message(mid, "Your wheel invoice", "Example Wheels", "2026-11-05T01:00:00Z",
                               [pdf_attachment("A9", "INV67890.pdf", content)]))


@pytest.fixture()
def watched(mailbox, admin, monkeypatch):  # noqa: F811
    """A car's mailbox folder the mail job has looked at once, with notices going to a stand-in."""
    monkeypatch.setitem(TEXT, WHEELS_PDF, WHEELS_TEXT)
    admin.execute("UPDATE garagebooks.setting SET app_url = %s, notify_url = %s", (APP, NOTIFY))
    try:
        run_job(mailbox, admin, "mail")
        yield mailbox
    finally:
        admin.execute("UPDATE garagebooks.setting SET app_url = NULL, notify_url = NULL, notify_off = '{}'")
        admin.execute("DELETE FROM garagebooks.notification")
        admin.execute("DELETE FROM garagebooks.found_invoice")
        admin.execute("DELETE FROM garagebooks.invoice_watch")
        admin.execute("DELETE FROM garagebooks.import_skip")
        admin.execute("DELETE FROM garagebooks.expense WHERE vendor LIKE 'Example %'")


def tell(admin, sender=None):
    sender = sender or Sender()
    notices.run(admin, sender, sources.TeslaMate(sources.ABSENT), NOW, onedrive=True)
    return sender


def test_the_first_look_at_a_folder_only_notes_what_it_already_holds(watched, admin):
    assert len(found(admin, quiet=True)) == 3, "the tyre PDF and the two emails without one"
    assert found(admin) == [] and notices.invoice_notices(admin) == []


def test_a_new_email_is_read_and_told_with_its_summary_accept_and_open(watched, ms, admin):
    new_email(ms)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    assert (row["vendor"], row["amount"], str(row["occurred_on"]), row["category"]) == \
        ("Example Wheels Pty Ltd", 200, "2026-11-05", "Tyres")
    sender = tell(admin)
    (sent,) = [s for s in sender.sent if "invoice" in s["title"].lower()]
    assert sent["title"] == "New invoice: Example Wheels Pty Ltd $200.00 (Test car)"
    assert "5 Nov 2026" in sent["message"] and "Tyres" in sent["message"] and "INV67890.pdf" in sent["message"]
    assert len(row["token"]) >= 20, "Accept carries a secret only the notice has"
    assert sent["link"] == ("Accept", f"{APP}/new-invoices/{row['id']}/accept?token={row['token']}")
    assert sent["more"] == (("Open", f"{APP}/new-invoices/{row['id']}"),)
    assert sent["click"] == f"{APP}/new-invoices/{row['id']}", "tapping the notice opens it to check, never imports"
    assert row["ref"].startswith(WEBLINK.format("M9"))
    assert [s for s in tell(admin).sent if "invoice" in s["title"].lower()] == [], "told once"


def test_a_new_invoice_is_read_once(watched, ms, admin, monkeypatch):
    new_email(ms)
    run_job(watched, admin, "mail")
    reads = []
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: reads.append(pdf) or TEXT[pdf])
    run_job(watched, admin, "mail")
    assert reads == [] and len(found(admin)) == 1


def test_what_couldnt_be_read_is_named_and_left_to_fill_in(watched, ms, admin, monkeypatch):
    monkeypatch.setitem(TEXT, b"%PDF-blank", "")
    new_email(ms, content=b"%PDF-blank")
    run_job(watched, admin, "mail")
    (n,) = notices.invoice_notices(admin)
    assert n.title == "New invoice: Example Wheels (Test car)", "the sender stands in for the vendor"
    assert "Couldn't read the category, amount: open it to fill them in." in n.message
    assert [label for label, _ in n.buttons] == ["Open"], "nothing to accept until it is filled in"


def test_one_with_nothing_read_is_told_by_its_file_name(watched, admin):
    admin.execute("INSERT INTO garagebooks.found_invoice (car_id, kind, ref, name) "
                  "VALUES (1, 'mail', 'https://outlook.example/?ItemID=M8', 'scan.pdf')")
    (n,) = notices.invoice_notices(admin)
    assert n.title == "New invoice: scan.pdf (Test car)" and "date, category, amount" in n.message


def test_open_shows_the_import_page_for_that_invoice_alone_and_importing_it_ends_the_notice(watched, ms, admin):
    new_email(ms)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    resp = watched.get(f"/new-invoices/{row['id']}")
    assert resp.status_code == 303 and resp.headers["Location"].endswith(f"/mail/import/1?found={row['id']}")
    page = watched.get(f"/mail/import/1?found={row['id']}").data.decode()
    assert f"found={row['id']}" in page, "the page asks for that invoice alone"
    listed = watched.get(f"/mail/import/1/scan?found={row['id']}").get_json()
    assert [f["url"] for f in listed["files"]] == [row["ref"]]
    sync = watched.get(f"/mail/import/1?found={row['id']}&sync=1").data.decode()
    assert "INV67890.pdf" in sync and "INV12345.pdf" not in sync
    tyres = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Tyres'").fetchone()["id"]
    resp = watched.post("/mail/import/1", headers=ORIGIN, data={
        "count": 1, "include_0": "1", "date_0": "2026-11-05", "category_id_0": tyres, "vendor_0": "Example Wheels Pty Ltd",
        "amount_0": "200.00", "url_0": row["ref"], "name_0": row["name"], "id_0": "M9 A9", "wheels_0": ["FL", "FR", "RL", "RR"]})
    assert resp.status_code == 303
    assert admin.execute("SELECT count(*) AS n FROM garagebooks.expense WHERE vendor = 'Example Wheels Pty Ltd'"
                         ).fetchone()["n"] == 1
    assert notices.invoice_notices(admin) == [], "imported: nothing left to tell"


def test_a_skipped_invoice_is_not_told(watched, ms, admin):
    new_email(ms)
    run_job(watched, admin, "mail")
    admin.execute("INSERT INTO garagebooks.import_skip (car_id, url) SELECT car_id, ref FROM garagebooks.found_invoice "
                  "WHERE NOT quiet")
    assert notices.invoice_notices(admin) == []


@pytest.mark.parametrize("path", ["/new-invoices/999999", "/new-invoices/0", "/new-invoices/999999/accept?token=x"],
                         ids=["unknown", "zero", "accept-unknown"])
def test_accept_for_an_invoice_never_found_is_not_found(watched, path):
    assert watched.get(path).status_code == 404


@pytest.mark.parametrize(("off", "told"), [
    ("{}", "New invoice"),
    ("{new_invoice}", "waiting to import"),
], ids=["new-invoices-on", "new-invoices-off"])
def test_the_waiting_count_gives_way_to_the_invoice_itself(watched, ms, admin, off, told):
    new_email(ms)
    run_job(watched, admin, "mail")
    admin.execute("UPDATE garagebooks.setting SET notify_off = %s::text[]", (off,))
    titles = tell(admin).titles()
    assert len(titles) == 1 and told in titles[0]


def test_choosing_another_folder_starts_again_without_telling_what_is_in_it(watched, ms, admin):
    new_email(ms)
    admin.execute("UPDATE garagebooks.invoice_watch SET folder_id = 'ANOTHER'")
    run_job(watched, admin, "mail")
    assert found(admin) == [] and len(found(admin, quiet=True)) == 4


def test_a_new_pdf_in_a_cars_onedrive_folder_is_told(app_for, admin, monkeypatch):  # noqa: F811
    from tests.test_onedrive import FakeMicrosoft, save_credentials
    from tests.test_validation import PDF
    microsoft = FakeMicrosoft()
    client = app_for(microsoft)
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: WHEELS_TEXT if pdf == PDF else "")
    save_credentials(client)
    sign_in(client, microsoft)
    assert choose_folder(client).status_code == 303
    admin.execute("UPDATE garagebooks.setting SET app_url = %s", (APP,))
    # watched before receipt.pdf arrived, so it is new
    admin.execute("INSERT INTO garagebooks.invoice_watch (car_id, kind, folder_id) VALUES (1, 'onedrive', 'INV')")
    try:
        run_job(client, admin, "onedrive_folders")
        (n,) = notices.invoice_notices(admin)
        assert n.title == "New invoice: Example Wheels Pty Ltd $200.00 (Test car)"
        assert [label for label, _ in n.buttons] == ["Accept", "Open"]
        assert client.get(n.page[1]).headers["Location"].endswith(f"/onedrive/import/1?found={found(admin)[0]['id']}")
    finally:
        admin.execute("UPDATE garagebooks.setting SET app_url = NULL")
        admin.execute("DELETE FROM garagebooks.found_invoice")
        admin.execute("DELETE FROM garagebooks.invoice_watch")


# ---- Accept: the details in the notice are right, so import it ----------------------------------------------------

def wheels_found(watched, ms, admin):
    new_email(ms)
    run_job(watched, admin, "mail")
    admin.execute("UPDATE garagebooks.found_invoice SET category = 'Service' WHERE id = (SELECT id FROM "
                  "garagebooks.found_invoice WHERE NOT quiet AND category = 'Tyres')")
    (row,) = found(admin)
    return row


def accept(client, row, token=None):
    return client.post(f"/new-invoices/{row['id']}/accept", headers=ORIGIN,
                       data={"token": row["token"] if token is None else token})


def wheels_expenses(admin):
    return admin.execute("SELECT e.*, c.name AS category FROM garagebooks.expense e JOIN garagebooks.category c "
                         "ON c.id = e.category_id WHERE e.vendor LIKE 'Example Wheels%'").fetchall()


def test_accept_opens_a_page_that_sends_itself_and_never_imports_on_the_open(watched, ms, admin):
    row = wheels_found(watched, ms, admin)
    page = watched.get(f"/new-invoices/{row['id']}/accept?token={row['token']}")
    html = page.data.decode()
    assert page.status_code == 200 and "data-send-now" in html and row["token"] in html
    assert "Example Wheels Pty Ltd" in html and "$200.00" in html
    assert wheels_expenses(admin) == [], "a GET (a link preview, a prefetch) imports nothing"


def test_accept_imports_what_the_notice_said_and_ends_the_notice(watched, ms, admin):
    row = wheels_found(watched, ms, admin)
    resp = accept(watched, row)
    assert resp.status_code == 303 and "msg=imported" in resp.headers["Location"] and "n=1" in resp.headers["Location"]
    (e,) = wheels_expenses(admin)
    assert (e["vendor"], e["amount"], e["category"], e["car_id"]) == ("Example Wheels Pty Ltd", 200, "Service", 1)
    assert e["occurred_at"].astimezone().date().isoformat() == "2026-11-05"
    assert admin.execute("SELECT expense_id FROM garagebooks.mail_import WHERE ref = %s", (row["ref"],)
                         ).fetchone()["expense_id"] == e["id"], "the email is known as imported"
    assert notices.invoice_notices(admin) == []


def test_accepting_twice_imports_once(watched, ms, admin):
    row = wheels_found(watched, ms, admin)
    accept(watched, row)
    again = accept(watched, row)
    assert again.status_code == 303 and f"found={row['id']}" in again.headers["Location"]
    assert len(wheels_expenses(admin)) == 1


@pytest.mark.parametrize("token", ["", "wrong-token-of-a-good-length"], ids=["none", "wrong"])
def test_accept_without_the_notices_secret_imports_nothing(watched, ms, admin, token):
    row = wheels_found(watched, ms, admin)
    assert accept(watched, row, token).status_code == 404
    assert watched.get(f"/new-invoices/{row['id']}/accept?token={token}").status_code == 404
    assert wheels_expenses(admin) == []


def blank_pdf(ms, admin, monkeypatch):
    monkeypatch.setitem(TEXT, b"%PDF-blank", "")
    new_email(ms, content=b"%PDF-blank")


def a_duplicate(ms, admin, monkeypatch):
    new_email(ms)
    tyres = admin.execute("SELECT id FROM garagebooks.category WHERE name = 'Tyres'").fetchone()["id"]
    admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor) "
                  "VALUES (1, %s, '2026-11-05 02:00+00', 200, 'Example Wheels (entered by hand)')", (tyres,))


@pytest.mark.parametrize(("arrange", "why", "left"), [
    (blank_pdf, "missing", 0),
    (a_duplicate, "duplicate", 1),
], ids=["something-unread", "already-entered"])
def test_accept_that_cant_be_sure_opens_it_to_check_instead(watched, ms, admin, monkeypatch, arrange, why, left):
    arrange(ms, admin, monkeypatch)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    resp = accept(watched, row)
    assert resp.status_code == 303 and resp.headers["Location"].endswith(f"/mail/import/1?found={row['id']}&why={why}")
    assert len(wheels_expenses(admin)) == left, "nothing more saved"
    page = watched.get(f"/mail/import/1?found={row['id']}&why={why}").data.decode()
    assert "Not imported" in page


def test_accepting_tyres_opens_it_to_say_which_wheels(watched, ms, admin):
    new_email(ms)
    run_job(watched, admin, "mail")
    (row,) = found(admin)
    resp = accept(watched, row)
    assert resp.status_code == 303 and resp.headers["Location"].endswith(f"/mail/import/1?found={row['id']}&why=wheels")
    assert wheels_expenses(admin) == []
    assert "tick which wheels were done" in watched.get(resp.headers["Location"]).get_data(as_text=True)


@pytest.fixture
def charge_for_petrol_car(watched, ms, admin, monkeypatch):
    """A charging invoice found in the folder of a car that burns petrol."""
    monkeypatch.setitem(TEXT, WHEELS_PDF, WHEELS_TEXT.replace("Tyres", "Charging"))
    kind = admin.execute("SELECT kind FROM garagebooks.car WHERE id = 1").fetchone()["kind"]
    admin.execute("UPDATE garagebooks.car SET kind = 'ICE' WHERE id = 1")
    try:
        yield wheels_found(watched, ms, admin)
    finally:
        admin.execute("UPDATE garagebooks.car SET kind = %s WHERE id = 1", (kind,))


def test_a_charge_in_a_petrol_cars_folder_is_told_as_the_wrong_car(charge_for_petrol_car, admin):
    """It isn't offered as that car's expense: the notice says why, and has no Accept."""
    (n,) = notices.invoice_notices(admin)
    assert n.title.startswith("Invoice in the wrong car's folder?")
    assert "Charging doesn't suit" in n.message and "Couldn't read" not in n.message
    assert [label for label, _ in n.buttons] == ["Open"]


def test_accepting_a_charge_for_a_petrol_car_opens_it_and_saves_nothing(watched, charge_for_petrol_car, admin):
    """A notice sent while the car was set up as electric still has its Accept."""
    r = accept(watched, charge_for_petrol_car)
    assert r.status_code == 303 and "why=wrong_car" in r.headers["Location"]
    assert wheels_expenses(admin) == []
    assert "doesn&#39;t suit this car" in watched.get(r.headers["Location"]).get_data(as_text=True)
