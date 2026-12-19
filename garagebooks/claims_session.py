"""Keeping the claims connector's saved provider session in the database, encrypted (the claims_session job).

The session is as sensitive as the provider password: it is encrypted with the same key as the other saved
secrets, and never logged, shown or put in an error. The connector's own copy wins: ours is put back only when
the connector has none saved."""

from cryptography.fernet import InvalidToken

from . import claims as claim_lib
from . import db, jobs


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
