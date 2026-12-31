"""The places invoices are kept: which storage a kind names, a car's folder in it, and the OneDrive access token."""

import functools
import time
from datetime import datetime, timezone


from .. import db, onedrive, storage
from ..constants import TOKEN_MARGIN_SECONDS


def store_for(ctx, kind):
    """The storage of that kind, or None when this installation doesn't have it."""
    if kind == "onedrive" and ctx.drive is not None:
        return storage.OneDriveStore(ctx.drive, functools.partial(access_token, ctx), ctx.drive_folders)
    if kind == "mail" and ctx.mailbox is not None:
        return storage.MailStore(ctx.mailbox, lambda: access_token(ctx, mail=True), ctx.mail_folders)
    return ctx.local if kind == "local" else None


def car_folder(conn, car_id, kind):
    """The car's folder, if it is in that storage (for "mail", its mailbox folder)."""
    if kind == "mail":
        return db.car_mail_folders(conn).get(car_id)
    folder = db.car_folders(conn).get(car_id)
    return folder if folder and folder["backend"] == kind else None


def connected(conn, kind):
    """Ready to use? OneDrive and the mailbox need their sign-ins; the folder on the server needs nothing."""
    return kind == "local" or bool((db.onedrive_account(conn) or {}).get(
        "mail_refresh_token" if kind == "mail" else "refresh_token"))


# Each sign-in on the one app registration: the columns' prefix, what it may do, what it is called, where it is made.
SIGN_INS = {"drive": ("", onedrive.SCOPES, "OneDrive", "the Invoice storage page"),
            "mail": ("mail_", onedrive.MAIL_SCOPES, "mailbox", "the Invoice storage page"),
            "send": ("send_", onedrive.SEND_SCOPES, "sending account", "the Claims settings page")}


def not_connected(purpose):
    if purpose == "mail":
        return onedrive.NotConnected.mailbox()
    if purpose == "send":
        return onedrive.NotConnected.sender()
    return onedrive.NotConnected()


def access_token(ctx, mail=False, send=False):
    """An access token for Graph: OneDrive's, with mail=True the mailbox's (its own sign-in on the same
    app registration, outlook.py), or with send=True the one that sends declarations. Microsoft's last about an hour,
    so one is kept and reused until
    shortly before it expires (a refresh costs most of a second). It is only reused while the stored
    refresh token is the one it came with: disconnecting, signing in again or new credentials all
    change that, so none of them leaves a kept token in use. Otherwise: spend the stored refresh token
    and store the one Microsoft hands back. A sign-in Microsoft refuses is noted (signin_lost_at), so
    the notifications job can say so; a refresh that works clears it."""
    purpose = "send" if send else "mail" if mail else "drive"
    p, scopes, what, where = SIGN_INS[purpose]
    mine = ctx.kept[purpose]
    lost = None
    with ctx.connect() as conn:
        account = db.onedrive_account(conn, lock=True)
        if not account or not account[f"{p}refresh_token"]:
            mine.clear()
            raise not_connected(purpose)
        if mine.get("key") == account[f"{p}refresh_token"] and mine["until"] > time.monotonic():
            return mine["token"]
        try:
            if purpose == "mail":       # only what was consented to can be asked for
                had = account["mail_scope"] or ""
                scopes = onedrive.mail_scopes(write="Mail.ReadWrite" in had, send="Mail.Send" in had)
            tokens = ctx.drive.refresh(account["client_id"], ctx.drive.decrypt(account["client_secret"]),
                                       ctx.drive.decrypt(account[f"{p}refresh_token"]),
                                       scopes=scopes, what=what, where=where)
        except onedrive.SignInExpired as exc:
            lost = exc
        else:
            key = account[f"{p}refresh_token"]
            if tokens.get("refresh_token"):
                key = ctx.drive.encrypt(tokens["refresh_token"])
            db.save_onedrive_account(conn, **{f"{p}refresh_token": key, f"{p}signin_lost_at": None,
                                              f"{p}signin_checked_at": datetime.now(timezone.utc)})
    if lost is not None:        # after the transaction above, which holds the row
        mine.clear()
        with ctx.connect() as conn:
            db.note_signin_lost(conn, mail=mail, send=send)
        raise lost
    lifetime = tokens.get("expires_in", 0) - TOKEN_MARGIN_SECONDS
    mine.clear()
    if lifetime > 0:
        mine.update(key=key, token=tokens["access_token"], until=time.monotonic() + lifetime)
    return tokens["access_token"]


def check_signin(ctx):
    """Does Microsoft still accept the saved sign-in? Asked by the notifications job at most once a day
    (a refresh is the only way to know). The answer is recorded by access_token; this just asks."""
    try:
        access_token(ctx)
    except onedrive.OneDriveError as exc:      # lost (recorded), not connected, or Microsoft out of reach: tried again later
        ctx.log.info("OneDrive sign-in check: %s", exc)


def upload_ready(ctx, car_id):
    """Has this car a folder, in a storage this installation has and can use right now?"""
    with ctx.connect() as conn:
        folder = db.car_folders(conn).get(car_id)
        return bool(folder and store_for(ctx, folder["backend"]) and connected(conn, folder["backend"]))
