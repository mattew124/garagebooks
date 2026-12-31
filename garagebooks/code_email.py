"""Deleting the claims provider's sign-in code email once it has signed the connector in. The email goes to the
mailbox's Deleted Items. It needs Mail.ReadWrite, so the mailbox asks for that only while this is wanted, and an
email is left alone until it has been granted."""

from . import db, onedrive
from .routes.stores import access_token


def wanted(ctx, conn):
    """Claims are set up, the code comes by email, and the owner wants the email gone afterwards."""
    return bool(ctx.connector is not None and db.get_claims_code(conn)[0] == "email" and db.get_claims_code_delete(conn))


def granted(account):
    return bool(account and account["mail_refresh_token"] and "Mail.ReadWrite" in (account["mail_scope"] or ""))


def finish(ctx, signed_in):
    """The sign-in the last emailed code was for has ended: delete that email if it worked, and forget it either way.
    Never raises: a mailbox that says no must not undo a sign-in."""
    with ctx.connect() as conn:
        message_id = db.take_code_email(conn)
        if not (message_id and signed_in and db.get_claims_code_delete(conn) and granted(db.onedrive_account(conn))):
            return
    try:
        ctx.mailbox.discard(access_token(ctx, mail=True), message_id)
    except onedrive.OneDriveError as exc:
        ctx.log.warning("the sign-in code email wasn't deleted: %s", type(exc).__name__)
        return
    ctx.log.info("sign-in code email moved to Deleted Items")
