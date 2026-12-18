"""A file whose bytes match a PDF already imported, attached or uploaded is recognised as that file, whatever its name,
folder, link or source (OneDrive, the mailbox, the invoice folder, the Add form), and is skipped."""

import pytest

from garagebooks import db, invoices
from tests.test_app import ORIGIN, category_id, rows
from tests.test_import_merge import post, stocked  # noqa: F401  (stocked: fixture)
from tests.test_local import app_for, client, root  # noqa: F401  (fixtures)

SAME = b"%PDF-invoice"


def read(client, name):
    data = {"n": "0", "id": f"/Cars/Test car/{name}", "url": f"/Cars/Test car/{name}", "name": name, "folder": ""}
    return client.post("/local/import/1/read", headers=ORIGIN, data=data).data.decode()


def import_invoice(client, admin):
    """Read invoice.pdf, then import it, as the page does."""
    read(client, "invoice.pdf")
    assert post(client, admin, files=("invoice.pdf",)).status_code == 303
    return rows(admin)[0]


@pytest.fixture()
def copies(stocked, root):  # noqa: F811
    folder = root / "Cars" / "Test car"
    (folder / "copy.pdf").write_bytes(SAME)                 # the same bytes under another name
    (folder / "other.pdf").write_bytes(b"%PDF-report")      # a different document
    return stocked


def test_an_identical_file_is_skipped_with_a_link_to_its_expense(copies, admin):
    expense = import_invoice(copies, admin)
    row = read(copies, "copy.pdf")
    assert "Identical file already imported" in row and f'href="/{expense["id"]}/edit"' in row
    assert 'name="skip_0" checked' in row and 'name="include_0" checked' not in row


def test_a_different_file_is_not_flagged(copies, admin):
    import_invoice(copies, admin)
    assert "Identical file" not in read(copies, "other.pdf")


def test_nothing_is_flagged_until_the_first_is_imported(copies, admin):
    read(copies, "invoice.pdf")
    assert "Identical file" not in read(copies, "copy.pdf")


def test_a_deleted_expense_no_longer_flags_its_file(copies, admin):
    expense = import_invoice(copies, admin)
    admin.execute("DELETE FROM garagebooks.expense WHERE id = %s", (expense["id"],))
    assert "Identical file" not in read(copies, "copy.pdf")


def test_a_file_attached_to_a_saved_expense_counts_too(copies, admin):
    eid = admin.execute("INSERT INTO garagebooks.expense (car_id, category_id, occurred_at, amount, vendor) "
                        "VALUES (1, %s, '2026-10-24 02:00+00', 300, 'Example Garage Pty Ltd') RETURNING id",
                        (category_id(admin, "Service"),)).fetchone()["id"]
    read(copies, "invoice.pdf")
    post(copies, admin, files=("invoice.pdf",), attach_0=f"e{eid}", include_0="on")
    assert f'href="/{eid}/edit"' in read(copies, "copy.pdf")


def test_a_file_uploaded_on_the_add_form_counts_too(copies, admin, monkeypatch):
    from tests.test_local import upload
    monkeypatch.setattr(invoices, "extract_text", lambda pdf: "")
    assert upload(copies, admin, content=SAME).status_code == 303
    [expense] = rows(admin)
    assert f'href="/{expense["id"]}/edit"' in read(copies, "copy.pdf")


def test_a_file_that_changed_is_hashed_again(copies, admin, root):
    expense = import_invoice(copies, admin)
    (root / "Cars" / "Test car" / "copy.pdf").write_bytes(b"%PDF-report")
    data = {"n": "0", "id": "/Cars/Test car/copy.pdf", "url": "/Cars/Test car/copy.pdf", "name": "copy.pdf", "folder": "", "size": "7"}
    assert "Identical file" not in copies.post("/local/import/1/read", headers=ORIGIN, data=data).data.decode()
    assert expense["id"]


def test_files_are_known_by_a_sha_384_hash(admin):
    import hashlib

    import psycopg
    digest = db.file_digest(SAME)
    assert digest == hashlib.sha384(SAME).hexdigest() and len(digest) == 96
    db.record_file_hash(admin, "/a.pdf", digest)
    assert db.file_hash(admin, "/a.pdf") == digest
    with pytest.raises(psycopg.errors.CheckViolation):                  # a shorter hash is not what the table holds
        admin.execute("INSERT INTO garagebooks.file_hash (ref, sha384) VALUES ('/b.pdf', %s)", (digest[:64],))
