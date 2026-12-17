"""New invoices in a car's mailbox or OneDrive folder, found by the scheduled scans (the `mail` and `onedrive_folders`
jobs), read once, and kept in garagebooks.found_invoice for a notice to tell (notices.invoice_notices): what was read,
an Accept that imports it as it is, and an Open that shows the import page for it alone (routes.new_invoices).

Nothing is imported or changed here: the owner accepts on the import page, which saves as any import does. The first
look at a folder (or at a folder chosen anew) only notes what it holds, so a folder of old invoices isn't a flood of
notices. A file is read the way the import page reads it (routes.importing.read_document, which keeps the reading,
so the import page doesn't download it again)."""

import secrets

from . import db, docinfo, invoices, leaseform, onedrive, storage
from .routes.importing import from_email, read_document

READ_PER_PASS = 10          # files read in one run; the rest are read the next


def _watching(conn, car_id, kind, folder_id):
    """Has this folder been looked at before? A first look (or another folder) starts watching it now."""
    row = conn.execute("SELECT folder_id FROM garagebooks.invoice_watch WHERE car_id = %s AND kind = %s",
                       (car_id, kind)).fetchone()
    if row is not None and row["folder_id"] == folder_id:
        return True
    conn.execute("INSERT INTO garagebooks.invoice_watch (car_id, kind, folder_id) VALUES (%s, %s, %s) "
                 "ON CONFLICT (car_id, kind) DO UPDATE SET folder_id = EXCLUDED.folder_id, started_at = now()",
                 (car_id, kind, folder_id))
    return False


def _clip(text, length):
    return text[:length] if text else None


def _amount(value):
    return value if value is not None and abs(value) < 10 ** 10 else None


def _note(conn, car_id, kind, f, quiet=False, guess=None):
    guess = guess or {}
    conn.execute(
        "INSERT INTO garagebooks.found_invoice (car_id, kind, ref, name, quiet, occurred_on, category, vendor, amount, "
        "token) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (car_id, kind, ref) DO NOTHING",
        (car_id, kind, f["web_url"], f["name"][:400], quiet, guess.get("date"), _clip(guess.get("category"), 100),
         _clip(guess.get("vendor"), 200), _amount(guess.get("amount")), None if quiet else secrets.token_urlsafe(24)))


def propose(ctx, conn, store, car_id, f):
    """What the import page would propose for this file: -> (guess, quiet). quiet is True for a file that isn't an
    invoice to tell about (a lease form or agreement, a brochure). A file that can't be read is told by its name.
    As there, a category that doesn't suit the car (charging for a petrol car) isn't proposed."""
    try:
        text, _pdf, email = read_document(ctx, store, f["id"], f["web_url"], f.get("size"))
    except onedrive.SignInExpired:
        raise
    except storage.StorageError as exc:
        ctx.log.warning("new invoice %s not read: %s", docinfo.quote(f["name"]), exc)
        return {}, False
    if email is None and leaseform.document_kind(text):
        return {}, True
    categories = db.categories(conn)
    guess = invoices.propose(f["folder"], f["name"], text, [c["name"] for c in categories],
                             db.learned(conn, invoices.LEARN_AFTER), db.get_settings(conn)["multi_amount"])
    if email is not None:
        guess = from_email(ctx, guess, email, text)
    kind = next((c["kind"] for c in db.cars(conn) if c["id"] == car_id), None)
    guessed = next((c for c in categories if c["name"] == guess["category"]), None)
    if guessed and not db.applies(guessed["applies_to"], kind):
        guess["category"] = None
    return guess, bool(guess["suggest_skip"])


def look(ctx, conn, store, car_id, folder_id, pending, budget):
    """Note what is new among `pending` (a folder's files not yet imported or skipped), reading at most `budget` of
    them. -> how many were read."""
    kind = store.kind
    if not _watching(conn, car_id, kind, folder_id):
        for f in pending:
            _note(conn, car_id, kind, f, quiet=True)
        return 0
    seen = {r["ref"] for r in conn.execute(
        "SELECT ref FROM garagebooks.found_invoice WHERE car_id = %s AND kind = %s", (car_id, kind))}
    fresh = [f for f in pending if f["web_url"] not in seen and len(f["web_url"]) <= db.MAX_READ_REF][:budget]
    for f in fresh:
        guess, quiet = propose(ctx, conn, store, car_id, f)
        _note(conn, car_id, kind, f, quiet=quiet, guess=guess)
    if fresh:
        ctx.log.info("car %d: %d new %s file(s) found", car_id, len(fresh), kind)
    return len(fresh)


def pending(conn, car_id, items):
    """The files of a folder not yet imported and not skipped."""
    known = db.known_invoices(conn, [f["web_url"] for f in items])
    skipped = db.skipped_import_urls(conn, car_id)
    return [f for f in items if f["web_url"] not in known and f["web_url"] not in skipped]


def look_in_onedrive(ctx, conn, store):
    """Each car's OneDrive folder, for the onedrive_folders job. -> how many new files were read."""
    budget = READ_PER_PASS
    for car_id, folder in sorted(db.car_folders(conn).items()):
        if folder["backend"] != "onedrive" or budget <= 0:
            continue
        try:
            items = store.pdfs(folder["folder_id"])
        except onedrive.SignInExpired:
            raise
        except storage.StorageError as exc:
            ctx.log.warning("OneDrive folder of car %d not looked in: %s", car_id, exc)
            continue
        budget -= look(ctx, conn, store, car_id, folder["folder_id"], pending(conn, car_id, items), budget)
    return READ_PER_PASS - budget
