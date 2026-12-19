"""At LOG_LEVEL=debug the document a read was made from is kept in memory (tmpfs), so a read that found nothing can be
reproduced. Off at any other level, and capped so debugging can't fill memory."""

import io
import logging

import pytest

from garagebooks import invoices
from tests.test_app import ORIGIN
from tests.test_images import photo
from tests.test_local import app_for, client, root  # noqa: F401 - fixtures


@pytest.fixture
def keep_dir(tmp_path, monkeypatch):
    folder = tmp_path / "garagebooks-debug"
    monkeypatch.setattr(invoices, "DEBUG_KEEP_DIR", folder)
    monkeypatch.setattr(invoices, "_run", lambda cmd, timeout: "")
    return folder


def test_a_document_is_kept_at_debug_and_its_path_is_logged(keep_dir, caplog):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    pdf = b"%PDF-1.4 a receipt"
    invoices.extract_text(pdf)
    (kept,) = keep_dir.iterdir()
    assert kept.read_bytes() == pdf and kept.suffix == ".pdf"
    assert any(f"kept={kept}" in r.getMessage() for r in caplog.records)


def test_the_same_document_is_kept_once(keep_dir, caplog):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    invoices.extract_text(b"%PDF-1.4 same")
    invoices.extract_text(b"%PDF-1.4 same")
    assert len(list(keep_dir.iterdir())) == 1


@pytest.mark.parametrize("level", [logging.INFO, logging.WARNING])
def test_nothing_is_kept_above_debug(keep_dir, caplog, level):
    caplog.set_level(level, logger="garagebooks")
    invoices.extract_text(b"%PDF-1.4 private")
    assert not keep_dir.exists()


def test_only_the_newest_few_are_kept(keep_dir, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    monkeypatch.setattr(invoices, "DEBUG_KEEP_MAX", 3)
    for n in range(5):
        invoices.extract_text(b"%PDF-1.4 " + str(n).encode())
    kept = sorted(p.read_bytes() for p in keep_dir.iterdir())
    assert kept == [b"%PDF-1.4 2", b"%PDF-1.4 3", b"%PDF-1.4 4"]


def test_an_unwritable_keep_folder_never_breaks_a_read(tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    blocker = tmp_path / "file"
    blocker.write_text("not a folder")
    monkeypatch.setattr(invoices, "DEBUG_KEEP_DIR", blocker / "sub")
    monkeypatch.setattr(invoices, "_run", lambda cmd, timeout: "x" * 100)
    assert invoices.extract_text(b"%PDF-1.4") == "x" * 100


# ---- the photo as taken: what the tidy-up started from, so a crop that went wrong can be reproduced ----------------

@pytest.mark.usefixtures("admin")
@pytest.mark.parametrize(("fmt", "suffix"), [("JPEG", ".jpg"), ("PNG", ".png")])
def test_a_photo_is_kept_as_taken_beside_the_pdf_made_from_it(client, keep_dir, caplog, fmt, suffix):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    original = photo(fmt)
    client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(original), "IMG_0001", "image/x")})
    kept = {p.suffix: p.read_bytes() for p in keep_dir.iterdir()}
    assert kept[suffix] == original and kept[".pdf"].startswith(b"%PDF-")
    assert any("prefill original kept=" in r.getMessage() and suffix in r.getMessage() for r in caplog.records)


@pytest.mark.usefixtures("admin")
def test_a_pdf_upload_has_no_separate_original(client, keep_dir, caplog):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(b"%PDF-1.4 tyres"), "a.pdf", "application/pdf")})
    assert [p.suffix for p in keep_dir.iterdir()] == [".pdf"]


@pytest.mark.usefixtures("admin")
def test_a_photo_is_not_kept_above_debug(client, keep_dir, caplog):
    caplog.set_level(logging.INFO, logger="garagebooks")
    client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(photo("JPEG")), "IMG_0001", "image/jpeg")})
    assert not keep_dir.exists()


@pytest.mark.usefixtures("admin")
def test_the_cap_counts_photos_and_pdfs_together(client, keep_dir, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG, logger="garagebooks")
    monkeypatch.setattr(invoices, "DEBUG_KEEP_MAX", 3)
    for size in ((60, 40), (61, 40), (62, 40)):
        client.post("/api/prefill", headers=ORIGIN, data={"invoice_file": (io.BytesIO(photo("JPEG", size=size)), "p", "image/jpeg")})
    assert len(list(keep_dir.iterdir())) == 3
