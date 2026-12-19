"""An invoice kept in OneDrive opens through the app (/invoice/<id>): the app fetches it with its own sign-in,
so the browser never needs to reach OneDrive or be signed in to it. All values are invented."""

import re

import pytest

from tests.test_claims import (ONEDRIVE_URL, SHARE_URL, drive_client, expense, fake, lease, ms, said,  # noqa: F401
                               client)
from tests.test_onedrive import an_hour_passes
from tests.test_validation import PDF

GONE_URL = "https://onedrive.live.com?cid=ABC&id=ABC!GONE"


def drive_expense(admin, url=ONEDRIVE_URL):
    return expense(admin, invoice_path=None, invoice_url=url)


@pytest.mark.parametrize("url", [ONEDRIVE_URL, SHARE_URL], ids=["by item id", "by share link"])
def test_a_onedrive_invoice_opens_in_the_browser_as_a_pdf(drive_client, admin, url):
    eid = drive_expense(admin, url)
    resp = drive_client.get(f"/invoice/{eid}")
    assert resp.status_code == 200 and resp.data == PDF and resp.mimetype == "application/pdf"
    assert resp.headers["Content-Disposition"].startswith("inline") and "receipt.pdf" in resp.headers["Content-Disposition"]
    assert resp.headers["Cache-Control"] == "private, no-cache"


def test_download_saves_it_instead(drive_client, admin):
    resp = drive_client.get(f"/invoice/{drive_expense(admin)}?download=1")
    assert resp.data == PDF and resp.headers["Content-Disposition"].startswith("attachment")


def test_the_lists_link_to_the_app_not_to_onedrive(drive_client, admin):
    eid = drive_expense(admin)
    for page in ("/", f"/{eid}", f"/{eid}/edit"):
        html = drive_client.get(page).data.decode()
        assert f'href="/invoice/{eid}' in html, page
        assert 'href="https://onedrive.live.com' not in html, page


def test_without_onedrive_set_up_the_link_stays_a_plain_link(client, admin):
    eid = drive_expense(admin)
    html = client.get("/").data.decode()
    assert f'href="{ONEDRIVE_URL}"'.replace("&", "&amp;") in html and f"/invoice/{eid}" not in html
    assert client.get(f"/invoice/{eid}").status_code == 404


def test_a_link_that_is_not_onedrive_is_left_alone(drive_client, admin):
    eid = drive_expense(admin, "https://example.com/receipt.pdf")
    assert 'href="https://example.com/receipt.pdf"' in drive_client.get("/").data.decode()
    assert drive_client.get(f"/invoice/{eid}").status_code == 404


def test_a_file_that_has_gone_from_onedrive_is_explained(drive_client, admin):
    resp = drive_client.get(f"/invoice/{drive_expense(admin, GONE_URL)}")
    assert resp.status_code == 404 and "isn't in OneDrive any more" in said(resp)


def test_a_lapsed_sign_in_is_explained(drive_client, admin, ms, monkeypatch):
    eid = drive_expense(admin)
    ms.refresh_ok = False
    an_hour_passes(monkeypatch)
    resp = drive_client.get(f"/invoice/{eid}")
    assert resp.status_code == 502 and "OneDrive sign-in has expired" in said(resp)


@pytest.mark.parametrize("preamble", [b"", b"\n\n", b"\xef\xbb\xbf", b"junk " * 100], ids=["none", "newlines", "bom", "500 bytes"])
def test_a_pdf_with_bytes_before_its_header_still_opens_in_the_browser(drive_client, admin, monkeypatch, preamble):
    """Uploads accept %PDF- anywhere in the first 1 KiB (some generators and scanners write a preamble), so the viewer
    must too: it used to send these as a download."""
    eid = drive_expense(admin)
    monkeypatch.setattr("tests.test_onedrive.PDF", preamble + PDF)
    resp = drive_client.get(f"/invoice/{eid}")
    assert resp.mimetype == "application/pdf" and resp.headers["Content-Disposition"].startswith("inline")
    assert resp.data == preamble + PDF


def test_a_file_that_is_not_a_pdf_is_never_shown_as_a_page(drive_client, admin, monkeypatch):
    eid = drive_expense(admin)
    monkeypatch.setattr("tests.test_onedrive.PDF", b"<script>alert(1)</script>")
    resp = drive_client.get(f"/invoice/{eid}")
    assert resp.mimetype == "application/octet-stream" and resp.headers["Content-Disposition"].startswith("attachment")


def test_an_attached_onedrive_document_opens_through_the_app(drive_client, admin):
    eid = drive_expense(admin)
    doc = admin.execute("INSERT INTO garagebooks.expense_document (expense_id, name, invoice_url) "
                        "VALUES (%s, 'Quote.pdf', %s) RETURNING id", (eid, ONEDRIVE_URL)).fetchone()["id"]
    assert f'href="/document/{doc}"' in drive_client.get(f"/{eid}").data.decode()
    resp = drive_client.get(f"/document/{doc}")
    assert resp.status_code == 200 and resp.data == PDF


# ---- what the dashboard reads: is OneDrive signed in ---------------------------------------------------------------

def signed_in(admin):
    return admin.execute("SELECT onedrive_signed_in AS v FROM garagebooks.setting WHERE id = 1").fetchone()["v"]


def test_the_setting_follows_the_saved_sign_in(drive_client, admin):
    assert signed_in(admin) is True                       # the fixture signs in
    admin.execute("UPDATE garagebooks.onedrive_account SET client_id = 'other'")
    assert signed_in(admin) is True                       # another column changing leaves it
    admin.execute("UPDATE garagebooks.onedrive_account SET refresh_token = NULL")
    assert signed_in(admin) is False                      # disconnecting
    admin.execute("UPDATE garagebooks.onedrive_account SET refresh_token = 'x'")
    assert signed_in(admin) is True


def test_a_sign_in_the_app_has_no_key_for_is_not_offered_to_the_dashboard(drive_client, admin, pg, monkeypatch, tmp_path):
    from tests.test_claims import make_client
    assert signed_in(admin) is True
    monkeypatch.delenv("GARAGEBOOKS_ENCRYPTION_KEY")
    make_client(pg, monkeypatch, tmp_path / "again", None)   # started again without GARAGEBOOKS_ENCRYPTION_KEY
    assert signed_in(admin) is False


# ---- the viewer page: drawn by the app, so the browser's own PDF setting doesn't matter ---------------------------

NAVIGATE = {"Sec-Fetch-Dest": "document"}


def test_clicking_a_onedrive_invoice_opens_the_apps_viewer_not_the_file(drive_client, admin, ms):
    """A browser set to download PDFs (Brave can be) must still show it: the page is HTML that draws the PDF itself."""
    eid = drive_expense(admin)
    resp = drive_client.get(f"/invoice/{eid}", headers=NAVIGATE)
    html = resp.data.decode()
    assert resp.status_code == 200 and resp.mimetype == "text/html"
    assert f'data-src="/invoice/{eid}?raw=1"' in html and f'href="/invoice/{eid}?download=1"' in html
    assert "pdf-viewer.js" in html and "pdfjs/pdf.min.mjs" in html and "pdfjs/pdf.worker.min.mjs" in html
    assert not [c for c in ms.calls if "/me/drive/items/" in c[1] or "/shares/" in c[1]]      # the page fetched no file


def test_the_viewer_gets_the_bytes_from_the_same_address(drive_client, admin):
    eid = drive_expense(admin)
    resp = drive_client.get(f"/invoice/{eid}?raw=1", headers=NAVIGATE)       # a navigation can still ask for the file
    assert resp.mimetype == "application/pdf" and resp.data == PDF
    assert drive_client.get(f"/invoice/{eid}").data == PDF                   # no Sec-Fetch-Dest: the file, as before


def test_download_is_never_the_viewer(drive_client, admin):
    resp = drive_client.get(f"/invoice/{drive_expense(admin)}?download=1", headers=NAVIGATE)
    assert resp.headers["Content-Disposition"].startswith("attachment") and resp.data == PDF


def test_the_viewer_page_is_not_offered_for_an_expense_without_a_file(client, admin):
    assert client.get(f"/invoice/{drive_expense(admin)}", headers=NAVIGATE).status_code == 404


def test_the_viewer_serves_its_own_scripts_under_the_csp(drive_client, admin):
    """The CSP allows scripts from the app only, so pdf.js and its worker are served by the app itself."""
    html = drive_client.get(f"/invoice/{drive_expense(admin)}", headers=NAVIGATE).data.decode()
    srcs = re.findall(r'(?:src|data-lib|data-worker)="(/static/[^"]+\.m?js[^"]*)"', html)
    assert {s.split("?")[0] for s in srcs} >= {"/static/pdf-viewer.js", "/static/pdfjs/pdf.min.mjs", "/static/pdfjs/pdf.worker.min.mjs"}
    for src in srcs:
        resp = drive_client.get(src)
        assert resp.status_code == 200 and resp.mimetype in ("text/javascript", "application/javascript"), src
    assert "script-src 'self'" in drive_client.get("/").headers["Content-Security-Policy"]


def heading(resp):
    return re.search(r'<h1 class="card-title">(.*?)</h1>', resp.data.decode(), re.S).group(1)


def test_the_viewer_is_titled_as_the_expense_is_not_just_invoice(drive_client, admin):
    eid = drive_expense(admin)
    resp = drive_client.get(f"/invoice/{eid}", headers=NAVIGATE)
    assert "Example Tyres Pty Ltd · $1,200.00" in heading(resp) and "07 Nov 2026" in heading(resp)
    assert "<title>Example Tyres Pty Ltd · $1,200.00" in resp.data.decode()


def test_an_attached_document_is_titled_by_its_expense_and_its_own_name(drive_client, admin):
    eid = drive_expense(admin)
    doc = admin.execute("INSERT INTO garagebooks.expense_document (expense_id, name, invoice_url) "
                        "VALUES (%s, 'Quote.pdf', %s) RETURNING id", (eid, ONEDRIVE_URL)).fetchone()["id"]
    text = heading(drive_client.get(f"/document/{doc}", headers=NAVIGATE))
    assert "Example Tyres Pty Ltd · $1,200.00" in text and "Quote.pdf" in text


def test_the_viewer_preloads_pdfjs_and_the_page_zoom_has_its_readout(drive_client, admin):
    html = drive_client.get(f"/invoice/{drive_expense(admin)}", headers=NAVIGATE).data.decode()
    assert 'rel="modulepreload"' in html and 'id="pdf-zoom"' in html
    for step in ("-1", "1", "0"):
        assert f'data-zoom="{step}"' in html                    # out, in, fit


def test_a_versioned_static_file_is_kept_by_the_browser_for_good(drive_client):
    """pdf.js is 1.7 MB: its address carries a hash of the file, so a changed file is a new address."""
    versioned = drive_client.get("/static/pdfjs/pdf.worker.min.mjs?v=abc123")
    assert versioned.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert drive_client.get("/static/pdfjs/pdf.worker.min.mjs").headers["Cache-Control"] != versioned.headers["Cache-Control"]
