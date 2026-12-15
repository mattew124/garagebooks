"""At LOG_LEVEL=debug the document a read was made from is kept in memory (tmpfs), so a read that found nothing can be
reproduced. Off at any other level, and capped so debugging can't fill memory."""

import logging

import pytest

from garagebooks import invoices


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
