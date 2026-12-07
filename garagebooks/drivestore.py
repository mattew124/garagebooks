"""The folders and PDFs of the signed-in OneDrive, kept in the database so that browsing waits for nothing.

One Graph `delta` query from the drive root lists everything, a page at a time. That takes minutes on a drive with
tens of thousands of files (delta has no way to ask for folders only), so it runs in the background: each page is
saved with the address of the next, and a listing cut short carries on from there. Its last page gives a delta link,
which from then on answers with only what has changed. Both web workers read the same rows.

Until the first listing is complete, browse() answers None and the caller asks Graph for the one folder.

The mailbox's folders are kept the same way (MailFolderStore), in tables of their own with the same columns.
"""

import logging
import threading
import uuid

from . import db
from .onedrive import GRAPH, OneDrive, OneDriveError, ResyncNeeded

log = logging.getLogger("garagebooks.onedrive")

FIRST_PAGE = (f"{GRAPH}/me/drive/root/delta"
              "?$select=id,name,size,folder,file,webUrl,parentReference,root,deleted&$top=1000")
MAX_PAGES = 2000        # in one run, about two million items
LEASE_SECONDS = 300     # a run that saves no page for this long is taken to have died
ON_OPEN_SECONDS = 10    # someone starting to browse gets a check for changes, unless one ran this recently
MAX_AGE_SECONDS = 300   # a click gets one when the last is this old
RETRY_SECONDS = 300     # after a failure
MAX_DEPTH = 100         # folders above one another


def wipe(conn):
    """Forget the drive's listing (disconnected, or another registration): a sync that is running stops writing."""
    DriveStore.wipe(conn)


def in_background(work):
    threading.Thread(target=work, daemon=True, name="drive-sync").start()


class DriveStore:
    # Fixed names, put into the SQL by _sql(): where the listing is kept, and which sign-in it belongs to.
    items, syncs = "drive_item", "drive_sync"
    signed_in, refresh_token = "signed_in_at", "refresh_token"
    first_page = FIRST_PAGE
    label = "drive"

    def __init__(self, connect, drive, access_token, start=None):
        self.connect, self.drive, self.access_token = connect, drive, access_token
        self.start = start or in_background
        self.running = threading.Lock()      # this worker's; across workers it is the lease in the database

    @classmethod
    def _sql(cls, query):
        return query.format(items=f"garagebooks.{cls.items}", syncs=f"garagebooks.{cls.syncs}", signed_in=cls.signed_in)

    @classmethod
    def wipe(cls, conn):
        """Forget the listing: a sync that is running stops writing."""
        conn.execute(cls._sql("DELETE FROM {syncs}"))
        conn.execute(cls._sql("DELETE FROM {items}"))

    def _state(self, conn):
        """The sync row, if it belongs to the current sign-in, with how long ago it synced and failed (seconds)."""
        return conn.execute(self._sql(
            "SELECT s.*, EXTRACT(EPOCH FROM now() - s.synced_at) AS synced_ago,"
            " EXTRACT(EPOCH FROM now() - s.failed_at) AS failed_ago"
            " FROM {syncs} s JOIN garagebooks.onedrive_account a"
            " ON a.{signed_in} IS NOT DISTINCT FROM s.signed_in_at")).fetchone()

    def _fetch(self, url):
        """One page of changes."""
        return self.drive._get(self.access_token(), url)

    def _save(self, conn, changes):
        """Apply one page of delta. An item can appear more than once: the last one counts."""
        latest = {c["id"]: c for c in changes if c.get("id")}
        keep, gone = [], []
        for fid, c in latest.items():
            if "deleted" in c or not ("folder" in c or OneDrive._is_listed_pdf(c)):
                gone.append(fid)
            else:
                parent = None if "root" in c else (c.get("parentReference") or {}).get("id")
                keep.append((fid, parent, c.get("name", ""), "folder" in c, c.get("size", 0), c.get("webUrl")))
        self._delete(conn, gone)
        self._upsert(conn, keep)

    def _delete(self, conn, ids):
        if ids:
            conn.execute(self._sql("DELETE FROM {items} WHERE id = ANY(%s)"), (ids,))

    def _upsert(self, conn, rows):
        """rows of (id, parent_id, name, is_folder, size, web_url)."""
        if rows:
            with conn.cursor() as cur:
                cur.executemany(self._sql(
                    "INSERT INTO {items} (id, parent_id, name, is_folder, size, web_url)"
                    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET parent_id = EXCLUDED.parent_id,"
                    " name = EXCLUDED.name, is_folder = EXCLUDED.is_folder, size = EXCLUDED.size,"
                    " web_url = EXCLUDED.web_url"), rows)

    # ---- syncing --------------------------------------------------------------

    def _claim(self, mine):
        """Take the sync for this run. -> the sync row, or None when another run holds it."""
        with self.connect() as conn:
            conn.execute(self._sql(
                "DELETE FROM {syncs} s USING garagebooks.onedrive_account a"
                " WHERE a.{signed_in} IS DISTINCT FROM s.signed_in_at"))
            if conn.execute(self._sql("SELECT 1 FROM {syncs}")).fetchone() is None:
                conn.execute(self._sql("DELETE FROM {items}"))
                conn.execute(self._sql("INSERT INTO {syncs} (signed_in_at)"
                                       " SELECT {signed_in} FROM garagebooks.onedrive_account ON CONFLICT (id) DO NOTHING"))
            return conn.execute(self._sql(
                "UPDATE {syncs} SET lease_token = %s, lease_until = now() + make_interval(secs => %s)"
                " WHERE lease_until IS NULL OR lease_until < now() RETURNING cursor, complete"),
                (mine, LEASE_SECONDS)).fetchone()

    def sync(self):
        """List the drive, carry on a listing, or apply what has changed since the last one. -> what was done."""
        mine = uuid.uuid4().hex
        row = self._claim(mine)
        if row is None:
            return "already running"
        url, complete, pages, count, resynced = row["cursor"] or self.first_page, row["complete"], 0, 0, False
        try:
            while pages < MAX_PAGES:
                try:
                    body = self._fetch(url)
                except ResyncNeeded:
                    if resynced:
                        raise
                    resynced, url, complete = True, self.first_page, False
                    with self.connect() as conn:
                        if not conn.execute(self._sql("UPDATE {syncs} SET cursor = NULL, complete = false"
                                                      " WHERE lease_token = %s RETURNING id"), (mine,)).fetchone():
                            return "stopped: the listing was cleared"
                        conn.execute(self._sql("DELETE FROM {items}"))
                    continue
                following = str(body.get("@odata.nextLink") or "")
                done = not following
                url = str(body.get("@odata.deltaLink") or "") if done else following
                if not url.startswith(GRAPH + "/"):      # the access token goes with it: only Graph is asked
                    raise OneDriveError("OneDrive didn't finish listing the drive.")
                changes = body.get("value", [])
                pages, count = pages + 1, count + len(changes)
                with self.connect() as conn:
                    # The row first: it is locked until the page is saved, and gone if the listing was cleared.
                    if not conn.execute(self._sql(
                            "UPDATE {syncs} SET cursor = %(url)s, complete = %(complete)s,"
                            " synced_at = CASE WHEN %(done)s THEN now() ELSE synced_at END, failed_at = NULL,"
                            " lease_until = now() + make_interval(secs => %(lease)s)"
                            " WHERE lease_token = %(mine)s RETURNING id"),
                            {"url": url, "complete": complete or done, "done": done, "lease": LEASE_SECONDS,
                             "mine": mine}).fetchone():
                        return "stopped: the listing was cleared"
                    self._save(conn, changes)
                if done:
                    return f"{count} changes, {pages} pages"
            return f"{count} changes, {pages} pages: more to come"
        except Exception:
            with self.connect() as conn:
                conn.execute(self._sql("UPDATE {syncs} SET failed_at = now() WHERE lease_token = %s"), (mine,))
            raise
        finally:
            with self.connect() as conn:
                conn.execute(self._sql("UPDATE {syncs} SET lease_token = NULL, lease_until = NULL"
                                       " WHERE lease_token = %s"), (mine,))

    def _sync_quietly(self):
        try:
            done = self.sync()
            log.log(logging.DEBUG if done == "already running" else logging.INFO, "%s listing synced: %s", self.label, done)
        except OneDriveError as exc:
            log.warning("%s listing not synced: %s", self.label, exc)
        except Exception:     # noqa: BLE001 - a background thread: say what happened rather than die silently
            log.exception("%s listing not synced", self.label)
        finally:
            self.running.release()

    def sync_soon(self):
        """Sync in the background, unless this worker already is."""
        if self.running.acquire(blocking=False):
            self.start(self._sync_quietly)

    # ---- reading --------------------------------------------------------------

    def browse(self, folder_id=None, fresh=False):
        """A folder as OneDrive.contents() gives it, from what is stored, or None when it isn't there to give
        (no complete listing yet, or a folder it doesn't hold). Never waits for Graph: any sync this calls for
        runs afterwards. `fresh`: someone has just started browsing."""
        with self.connect() as conn:
            state = self._state(conn)
            found = self._read(conn, folder_id) if state and state["complete"] else None
        if state is None:
            due = True
        elif state["failed_ago"] is not None and state["failed_ago"] < RETRY_SECONDS:
            due = False
        elif not state["complete"] or found is None:
            due = True
        else:
            due = state["synced_ago"] >= (ON_OPEN_SECONDS if fresh else MAX_AGE_SECONDS)
        if due:
            self.sync_soon()
        return found

    def _read(self, conn, folder_id):
        where = "id = %s" if folder_id else "parent_id IS NULL AND %s::text IS NULL"
        here = conn.execute(self._sql("SELECT id, parent_id, name FROM {items} WHERE is_folder AND ") + where,
                            (folder_id,)).fetchone()
        if here is None:
            return None
        names = conn.execute(self._sql(
            "WITH RECURSIVE up AS (SELECT id, parent_id, name, 0 AS depth FROM {items} WHERE id = %s"
            " UNION ALL SELECT i.id, i.parent_id, i.name, up.depth + 1 FROM {items} i"
            " JOIN up ON i.id = up.parent_id WHERE up.depth < %s)"
            " SELECT name FROM up WHERE parent_id IS NOT NULL ORDER BY depth DESC"), (here["id"], MAX_DEPTH)).fetchall()
        inside = conn.execute(self._sql("SELECT id, name, is_folder, size, web_url FROM {items}"
                                        " WHERE parent_id = %s ORDER BY lower(name)"), (here["id"],)).fetchall()
        info = {"id": here["id"], "name": here["name"], "path": "/" + "/".join(r["name"] for r in names),
                "parent_id": here["parent_id"], "is_root": here["parent_id"] is None}
        return (info, [{"id": r["id"], "name": r["name"]} for r in inside if r["is_folder"]],
                [{"id": r["id"], "name": r["name"], "size": r["size"], "web_url": r["web_url"]}
                 for r in inside if not r["is_folder"]])

    def add_folder(self, folder):
        """A folder the app has just made ({id, name, parent_id}), so it is listed before the next sync."""
        with self.connect() as conn:
            if self._state(conn) and folder.get("parent_id"):
                self._save(conn, [{"id": folder["id"], "name": folder["name"], "folder": {},
                              "parentReference": {"id": folder["parent_id"]}}])

    def connected(self, conn):
        account = db.onedrive_account(conn)
        return bool(account and account[self.refresh_token])


class MailFolderStore(DriveStore):
    """The mailbox's folders (never its emails). One `delta` query lists them all, at every depth, without the
    top of the mailbox, which is asked for and added at the start of a listing."""

    items, syncs = "mail_folder", "mail_folder_sync"
    signed_in, refresh_token = "mail_signed_in_at", "mail_refresh_token"
    first_page = f"{GRAPH}/me/mailFolders/delta?$select=displayName,parentFolderId"
    label = "mailbox folder"

    def __init__(self, connect, mailbox, access_token, start=None):
        super().__init__(connect, mailbox.drive, access_token, start)
        self.mailbox = mailbox

    def _fetch(self, url):
        token = self.access_token()
        body = self.mailbox.folder_changes(token, url)
        if url == self.first_page:
            top = {"id": self.mailbox.folder(token)["id"], "displayName": "Mailbox", "top": True}
            body = {**body, "value": [top, *body.get("value", [])]}
        return body

    def _save(self, conn, changes):
        latest = {c["id"]: c for c in changes if c.get("id")}
        self._delete(conn, [fid for fid, c in latest.items() if "@removed" in c])
        whole = []
        for fid, c in latest.items():
            if "@removed" in c:
                continue
            name, parent = c.get("displayName"), c.get("parentFolderId")
            if c.get("top") or (name and parent):
                whole.append((fid, parent, name, True, 0, None))
            else:          # a change that names only what is different
                conn.execute(self._sql("UPDATE {items} SET name = COALESCE(%s, name),"
                                       " parent_id = COALESCE(%s, parent_id) WHERE id = %s"), (name, parent, fid))
        self._upsert(conn, whole)
