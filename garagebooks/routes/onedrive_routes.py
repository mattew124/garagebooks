"""OneDrive and the mailbox: the Invoice storage page, the app registration, signing in and out."""

import hmac
from datetime import date, datetime, timedelta, timezone

from flask import (make_response, redirect, render_template, request,
                   url_for)

from .. import code_email, declarations, db, docinfo, drivestore, onedrive, validation
from ..constants import MESSAGES, STORES
from .registry import Routes
from .common import name_example, or_404
from .declarations import render_settings
from .stores import SIGN_INS, access_token, store_for

routes = Routes()


def register(app, ctx):
    routes.install(app, ctx)


STATE_COOKIE = "onedrive_sign_in"


SIGN_IN_MINUTES = 10


def need_drive(ctx):
    or_404(ctx.drive)


def callback_url():
    """Where Microsoft sends the browser back after a sign-in."""
    return url_for("microsoft_callback", _external=True)


@routes.get("/storage")
def storage_page(ctx):
    return render_storage(ctx)


@routes.get("/onedrive")
def onedrive_page():
    """Where OneDrive was set up before every storage shared one page: old links still arrive."""
    return redirect(url_for("storage_page"), 302)


def render_storage(ctx, errors=None, status=200, notice=None):
    """The one page for everywhere invoices can be kept: a card to set up each place, then the
    folder each car uses. `providers` is what the page loops over, in STORES' order."""
    account = None
    with ctx.connect() as conn:
        cars, folders = db.cars(conn), db.car_folders(conn)
        mail_folders = db.car_mail_folders(conn)
        settings_row = db.get_settings(conn)
        if ctx.drive is not None:
            account = db.onedrive_account(conn)
    expires = account and account["secret_expires"]
    # ready: a car's folder can be chosen there now (the folder is mounted; OneDrive is signed in).
    ready = {"local": ctx.local is not None and ctx.local.available(),
             "onedrive": bool(account and account["refresh_token"])}
    providers = [{"kind": kind, **info, "enabled": store_for(ctx, kind) is not None, "ready": ready[kind]}
                 for kind, info in STORES.items()]
    page = {
        "providers": providers, "cars": cars, "folders": folders, "account": account,
        "connected": ready["onedrive"], "callback_url": callback_url() if ctx.drive is not None else None,
        "errors": errors or {}, "values": request.form if errors else {}, "notice": notice,
        "message": MESSAGES.get(request.args.get("msg", "")), "name_example": name_example(settings_row),
        "secret_days_left": (expires - date.today()).days if expires else None,
        "available": ready["local"], "root": str(ctx.local.root) if ctx.local else None,
        "local_shown": ctx.local_shown if ctx.local else None,
        "mail_folders": mail_folders, "mail_connected": bool(account and account["mail_refresh_token"]),
        "allow_send": (declarations.settings(ctx)["send_from"] or "mailbox") == "mailbox",
    }
    return render_template("storage.html", **page), status


@routes.post("/onedrive/credentials")
def onedrive_credentials(ctx):
    need_drive(ctx)
    errors, fields = {}, {}
    for field, fn in (("client_id", validation.parse_client_id),
                      ("secret_expires", validation.parse_optional_date)):
        try:
            fields[field] = fn(request.form.get(field))
        except ValueError as exc:
            errors[field] = str(exc)
    secret = (request.form.get("client_secret") or "").strip()
    if not secret:
        errors["client_secret"] = "Paste the client secret's Value (not its Secret ID)."
    if errors:
        return render_storage(ctx, errors, 400)
    with ctx.connect() as conn:
        # A new registration can't use the old one's sign-in.
        drivestore.wipe(conn)
        drivestore.MailFolderStore.wipe(conn)
        db.save_onedrive_account(conn, client_secret=ctx.drive.encrypt(secret), refresh_token=None,
                                 account=None, auth_state=None, auth_expires_at=None,
                                 signin_lost_at=None, signin_checked_at=None, mail_refresh_token=None,
                                 mail_account=None, mail_signin_lost_at=None, mail_signin_checked_at=None, mail_scope=None,
                                 send_refresh_token=None, send_account=None, send_signin_lost_at=None,
                                 send_signin_checked_at=None, mail_login=None, send_login=None, **fields)
    return redirect(url_for("storage_page", msg="credentials"), 303)


@routes.post("/onedrive/connect")
def onedrive_connect(ctx):
    return start_sign_in(ctx, "drive")


@routes.post("/mail/connect")
def mail_connect(ctx):
    """Connect the mailbox. `upgrade`: the connected one again, only to add a permission (sending). The Invoice storage
    page says with `allow_send` whether to ask for sending too."""
    if request.form.get("upgrade"):
        return start_sign_in(ctx, "mail", same=True, send=True)
    send = bool(request.form.get("allow_send")) if request.form.get("allow_send_asked") else None
    return start_sign_in(ctx, "mail", send=send)


def _known_login(ctx, purpose, account):
    """The address of the account a sign-in is for, asked of Microsoft where it isn't kept yet, or None."""
    column = f"{purpose}_login"
    if account[column]:
        return account[column]
    try:
        login = ctx.mailbox.login(access_token(ctx, **{purpose: True}))
    except onedrive.OneDriveError as exc:
        ctx.log.warning("the connected account couldn't be asked who it is: %s", type(exc).__name__)
        return None
    if login:
        with ctx.connect() as conn:
            db.save_onedrive_account(conn, **{column: login})
    return login


def start_sign_in(ctx, purpose, same=False, send=None):
    """Send the browser to Microsoft to sign in, for OneDrive ("drive"), the mailbox ("mail") or sending mail
    ("send"). All use
    the one app registration and come back to the one callback address; the pending sign-in remembers
    which it was for. `same`: the account already connected, and no other. `send`: whether the mailbox asks to send too
    (None: as the settings say)."""
    need_drive(ctx)
    with ctx.connect() as conn:
        account = db.onedrive_account(conn)
    if not account or not account["client_id"]:
        return redirect(url_for("storage_page"), 303)
    login = None
    if same:
        login = _known_login(ctx, purpose, account)
        if not login:
            notice = ("Microsoft couldn't say which account is connected, so nothing was changed. Disconnect it and "
                      "connect it again.")
            if purpose == "send":
                return render_settings(ctx, status=400, notice=notice)
            return render_storage(ctx, status=400, notice=notice)
    if send is None and purpose == "mail":
        send = declarations.mailbox_sends(declarations.settings(ctx)) or declarations.may_send(account)
    flags = ("same," if same else "") + ("send" if send else "nosend")
    state, verifier, challenge = onedrive.new_pkce()
    with ctx.connect() as conn:
        db.save_onedrive_account(
            conn, auth_state=ctx.drive.encrypt(f"{state} {verifier} {purpose} {flags}"),
            auth_expires_at=datetime.now(timezone.utc) + timedelta(minutes=SIGN_IN_MINUTES))
    scopes = sign_in_scopes(ctx, purpose, send)
    # Not a redirect: Chrome applies form-action to a form POST's redirect.
    # A link (followed by app.js) is a plain navigation, as n8n does it.
    resp = make_response(render_template(
        "connecting.html",
        sign_in_url=ctx.drive.authorize_url(account["client_id"], callback_url(), state, challenge, scopes,
                                            login_hint=login)))
    # Ties the sign-in to this browser: the callback must come back to the one that started it.
    resp.set_cookie(STATE_COOKIE, state, max_age=SIGN_IN_MINUTES * 60, httponly=True,
                    samesite="Lax", secure=request.is_secure, path=request.script_root or "/")
    return resp


def sign_in_scopes(ctx, purpose, send):
    """What a sign-in asks for. `send`: the mailbox asks to send too."""
    if purpose != "mail":
        return SIGN_INS[purpose][1]
    with ctx.connect() as conn:
        write = code_email.wanted(ctx, conn)
    return onedrive.mail_scopes(write=write, send=send)


@routes.get("/microsoft/callback")
def microsoft_callback(ctx):
    """Microsoft sends the browser back here after a sign-in, for OneDrive or the mailbox."""
    need_drive(ctx)
    with ctx.connect() as conn:
        account = db.onedrive_account(conn)
    state = request.args.get("state", "")
    try:
        pending = account and account["auth_state"] and ctx.drive.decrypt(account["auth_state"]).split(" ")
    except onedrive.SignInExpired:
        pending = None
    if (not pending or account["auth_expires_at"] < datetime.now(timezone.utc)
            or not hmac.compare_digest(pending[0], state)
            or not hmac.compare_digest(request.cookies.get(STATE_COOKIE, ""), state)):
        return render_storage(ctx, status=400, notice=(
            "This sign-in wasn't started from this browser, or took longer than "
            f"{SIGN_IN_MINUTES} minutes. Press Connect OneDrive to try again."))
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, auth_state=None, auth_expires_at=None)
    purpose = (pending[2:] or ["drive"])[0]     # a sign-in started before the mailbox existed has no third part
    purpose = purpose if purpose in SIGN_INS else "drive"
    flags = (pending[3:] or [""])[0].split(",")
    p, scopes = SIGN_INS[purpose][0], sign_in_scopes(ctx, purpose, "send" in flags)
    what = {"drive": "OneDrive", "mail": "the mailbox", "send": "the sending account"}[purpose]

    def refused(notice):
        if purpose == "send":
            return render_settings(ctx, status=400, notice=notice)
        return render_storage(ctx, status=400, notice=notice)

    if request.args.get("error"):
        ctx.log.warning("Microsoft didn't connect %s: %s", what, docinfo.quote(request.args["error"]))
        return refused(f"Microsoft didn't connect {what}: "
                       + (request.args.get("error_description") or request.args["error"]))
    try:
        tokens = ctx.drive.redeem_code(account["client_id"], ctx.drive.decrypt(account["client_secret"]),
                                       request.args.get("code", ""), callback_url(), pending[1], scopes)
    except onedrive.OneDriveError as exc:
        ctx.log.warning("%s sign-in failed: %s", what, exc)
        return refused(exc.user_message)
    # OneDrive names its owner from the drive; the other two ask who is signed in (User.Read).
    name = ((ctx.drive if purpose == "drive" else ctx.mailbox).account_name(tokens["access_token"])
            or "your Microsoft account")
    fields = {f"{p}refresh_token": ctx.drive.encrypt(tokens["refresh_token"]), f"{p}account": name,
              f"{p}signin_lost_at": None, f"{p}signin_checked_at": None}
    if purpose != "drive":
        login = ctx.mailbox.login(tokens["access_token"])
        if "same" in flags and (login or "").lower() != (account[f"{p}login"] or "").lower():
            ctx.log.warning("%s: a different account signed in, so nothing was changed", what)
            return refused(f"You signed in as a different account ({login or 'unknown'}), not {account[f'{p}login']}, so "
                           "nothing was changed.")
        fields[f"{p}login"] = login
    if purpose != "send":      # the listings are kept by when the sign-in was made
        fields[f"{p}signed_in_at"] = datetime.now(timezone.utc)
    if purpose == "mail":
        fields["mail_scope"] = tokens.get("scope") or scopes
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, **fields)
        if purpose == "mail":
            drivestore.MailFolderStore.wipe(conn)
        elif purpose == "drive":
            drivestore.wipe(conn)
    ctx.log.info("%s connected", what)
    page, said = {"drive": ("storage_page", "connected"), "mail": ("storage_page", "mail_connected"),
                  "send": ("settings_claims", "send_connected")}[purpose]
    resp = redirect(url_for(page, msg=said, _anchor="declarations-sender" if purpose == "send" else None), 303)
    resp.delete_cookie(STATE_COOKIE, path=request.script_root or "/")
    return resp


@routes.post("/onedrive/disconnect")
def onedrive_disconnect(ctx):
    need_drive(ctx)
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, refresh_token=None, account=None, signin_lost_at=None, signin_checked_at=None)
        drivestore.wipe(conn)
    ctx.log.info("OneDrive disconnected")
    return redirect(url_for("storage_page", msg="disconnected"), 303)


@routes.post("/mail/disconnect")
def mail_disconnect(ctx):
    """Forget the mailbox's sign-in. Each car's mailbox folder is kept, for when it is connected again."""
    need_drive(ctx)
    with ctx.connect() as conn:
        db.save_onedrive_account(conn, mail_refresh_token=None, mail_account=None, mail_signin_lost_at=None,
                                 mail_signin_checked_at=None, mail_scope=None, mail_login=None)
        drivestore.MailFolderStore.wipe(conn)
    ctx.log.info("mailbox disconnected")
    return redirect(url_for("storage_page", msg="mail_disconnected"), 303)
