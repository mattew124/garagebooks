"""The claims connector's provider sign-in: keeping its saved session in the database, encrypted (the claims_session
job), and signing in again when it is lost (the claims_signin job).

The session is as sensitive as the provider password: it is encrypted with the same key as the other saved
secrets, and never logged, shown or put in an error. The connector's own copy wins: ours is put back only when
the connector has none saved."""

import time

from cryptography.fernet import InvalidToken

from . import claims as claim_lib
from . import db, jobs
from .routes.claims import code_from_mailbox

SIGNIN_POLL_SECONDS = 3
SIGNIN_WAIT_SECONDS = 240       # the other scheduled jobs wait behind this one
SIGNIN_RUNNING = ("starting", "code_needed", "checking")


def keep(ctx, conn):
    """Copy the connector's session into the database when it changed, or give the connector ours back when it has
    none. -> what was done, in words for the Scheduled jobs page."""
    if ctx.connector is None:
        return "claims not set up"
    if ctx.secret_box is None:
        return "no encryption key set (GARAGEBOOKS_ENCRYPTION_KEY): nothing kept"
    try:
        health = ctx.connector.health(timeout=10)
        if not health.ok:
            raise jobs.JobError(f"The claims connector did not answer: {health.error}")
        if health.body.get("session_saved") is not True:
            return restore(ctx, conn)
        if health.body.get("session_valid") is False:
            return "the provider refuses the connector's saved sign-in: not kept"
        reply = ctx.connector.session()
    except claim_lib.ConnectorError as exc:
        raise jobs.JobError(exc.user_message) from None
    if reply.status == 404:
        return "the connector does not support keeping its session outside itself"
    if not reply.ok or not isinstance(reply.body.get("session"), str):
        raise jobs.JobError(f"The connector would not give its session: {reply.error}")
    kept = readable(ctx, conn)
    if kept == reply.body["session"]:
        return "session unchanged"
    db.save_claims_session(conn, ctx.secret_box.encrypt(reply.body["session"].encode()).decode())
    return "session saved"


def readable(ctx, conn):
    """The kept session as text, or None when none is kept or it can't be decrypted (the key changed)."""
    value = db.get_claims_session(conn)
    if value is None:
        return None
    try:
        return ctx.secret_box.decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return None


def restore(ctx, conn):
    """The connector has no session: put ours back if there is one."""
    if db.get_claims_session(conn) is None:
        return "no session saved by the connector and none kept: sign in"
    session = readable(ctx, conn)
    if session is None:
        raise jobs.JobError("The kept sign-in cannot be read (was the encryption key changed?): sign in again.")
    try:
        reply = ctx.connector.restore_session(session)
    except claim_lib.ConnectorError as exc:
        raise jobs.JobError(exc.user_message) from None
    if not reply.ok:
        raise jobs.JobError(f"The connector would not take the kept sign-in: {reply.error}")
    return "session restored to the connector"


def sign_in(ctx, conn):
    """Sign the connector in to the provider when its sign-in is lost, with the code the provider emails, read from
    the connected mailbox. One try a run: each one makes the provider send an email. -> what was done."""
    if ctx.connector is None:
        return "claims not set up"
    if db.get_claims_code(conn)[0] != "email":
        return "the sign-in code comes by SMS: choose Email on the Claims page to sign in by itself"
    if not (ctx.mailbox and (db.onedrive_account(conn) or {}).get("mail_refresh_token")):
        return "no mailbox connected to read the code from"
    try:
        health = connector_health(ctx)
        if health.get("session_saved") is True and health.get("session_valid") is not False:
            return "already signed in"
        if (health.get("signin") or {}).get("state") in SIGNIN_RUNNING:
            return "a sign-in is already under way"
        if health.get("session_saved") is not True and readable(ctx, conn) is not None:
            return restore(ctx, conn)
        reply = ctx.connector.signin("email")
        if not reply.ok:
            raise jobs.JobError(f"The connector would not start a sign-in: {reply.error}")
        wait_for_sign_in(ctx)
    except claim_lib.ConnectorError as exc:
        raise jobs.JobError(exc.user_message) from None
    return "signed in" if ctx.secret_box is None else f"signed in; {keep(ctx, conn)}"


def connector_health(ctx):
    reply = ctx.connector.health(timeout=10)
    if not reply.ok:
        raise jobs.JobError(f"The claims connector did not answer: {reply.error}")
    return reply.body


def wait_for_sign_in(ctx):
    """Follow the sign-in just started, sending the emailed code when it arrives, until the connector says how it
    went. Raises JobError unless it signed in."""
    deadline = time.monotonic() + SIGNIN_WAIT_SECONDS
    waiting_for_code = False
    while time.monotonic() < deadline:
        signin = connector_health(ctx).get("signin") or {}
        if signin.get("state") == "signed_in":
            return
        if signin.get("state") == "failed":
            raise jobs.JobError(f"Sign-in failed: {claim_lib.text(signin.get('error'), 300) or 'no reason given'}")
        waiting_for_code = signin.get("state") == "code_needed"
        if waiting_for_code:
            code_from_mailbox(ctx, signin)
        time.sleep(SIGNIN_POLL_SECONDS)
    raise jobs.JobError("No code email arrived in time." if waiting_for_code else "The sign-in did not finish in time.")
