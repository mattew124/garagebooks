"""How the sign-ins and keys the app saves are encrypted (OneDrive, the mailbox, Tesla, the AI key, the ntfy token,
the claims session,
the key that signs odometer declarations).

AES-256-GCM, the authenticated mode: a changed or swapped value fails to open instead of decrypting to something
else (XTS, the disk-sector mode, has no authentication and suits whole volumes, not saved values). The AES key is
derived from GARAGEBOOKS_ENCRYPTION_KEY (256 random bits) with HKDF-SHA-384, so the key you give is never used
directly. Every value gets its own random 96-bit nonce and a 128-bit tag. A saved value reads
`gb2.<base64url of nonce + ciphertext + tag>`.

Up to 0.7 the values were Fernet (AES-128-CBC with HMAC-SHA-256). They are still read, and `upgrade_stored_secrets`
saves them again in the format above when the app starts.
"""

import base64
import binascii
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from psycopg import sql

PREFIX = b"gb2."
SALT = b"garagebooks"
INFO = b"garagebooks saved secrets: AES-256-GCM key, version 2"
AAD = b"garagebooks saved secret"        # authenticated with every value, so one from elsewhere does not open here
NONCE_BYTES, TAG_BYTES = 12, 16
LEGACY_PREFIX = b"gAAA"                   # every Fernet token starts so

# Where the app saves encrypted values, so `upgrade_stored_secrets` can find them: table -> columns.
SECRET_COLUMNS = {
    "onedrive_account": ("client_secret", "refresh_token", "auth_state", "mail_refresh_token",
                         "send_refresh_token"),
    "tesla_account": ("client_secret", "refresh_token", "auth_state"),
    "setting": ("llm_api_key", "notify_token"),
    "declaration_setting": ("signing_key",),
}


class SecretBox:
    """encrypt(bytes) -> bytes and decrypt(bytes) -> bytes (InvalidToken when it can't be opened), the shape of the
    Fernet object it replaces."""

    def __init__(self, key):
        try:
            raw = base64.urlsafe_b64decode(key.encode() if isinstance(key, str) else key)
        except (binascii.Error, ValueError, AttributeError):
            raw = b""
        if len(raw) != 32:
            raise ValueError("GARAGEBOOKS_ENCRYPTION_KEY must be 32 random bytes, url-safe base64 encoded "
                             "(see https://mattew124.github.io/garagebooks/onedrive/)")
        self._aead = AESGCM(HKDF(algorithm=hashes.SHA384(), length=32, salt=SALT, info=INFO).derive(raw))
        self._legacy = Fernet(base64.urlsafe_b64encode(raw))

    def encrypt(self, data):
        nonce = os.urandom(NONCE_BYTES)
        return PREFIX + base64.urlsafe_b64encode(nonce + self._aead.encrypt(nonce, data, AAD))

    def decrypt(self, token):
        if token.startswith(LEGACY_PREFIX):
            return self._legacy.decrypt(token)
        if not token.startswith(PREFIX):
            raise InvalidToken
        try:
            raw = base64.urlsafe_b64decode(token[len(PREFIX):])
        except (binascii.Error, ValueError):
            raise InvalidToken from None
        if len(raw) < NONCE_BYTES + TAG_BYTES:
            raise InvalidToken
        try:
            return self._aead.decrypt(raw[:NONCE_BYTES], raw[NONCE_BYTES:], AAD)
        except Exception:  # noqa: BLE001 - cryptography's InvalidTag; whatever it is, the value does not open
            raise InvalidToken from None


def upgrade_stored_secrets(conn, box):
    """Save every Fernet value in the database again in the current format, so none is left in the old one.
    A value this key can't read is left as it is. -> (moved, left unreadable). Safe to run again."""
    moved = unreadable = 0
    for table, columns in SECRET_COLUMNS.items():
        for column in columns:
            ident = {"t": sql.Identifier("garagebooks", table), "c": sql.Identifier(column)}
            old = conn.execute(sql.SQL("SELECT DISTINCT {c} AS value FROM {t} WHERE {c} LIKE 'gAAA%%'").format(**ident)).fetchall()
            for row in old:
                try:
                    new = box.encrypt(box.decrypt(row["value"].encode())).decode()
                except InvalidToken:
                    unreadable += 1
                    continue
                conn.execute(sql.SQL("UPDATE {t} SET {c} = %s WHERE {c} = %s").format(**ident), (new, row["value"]))
                moved += 1
    return moved, unreadable
