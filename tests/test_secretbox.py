"""How the saved secrets are encrypted: AES-256-GCM under a key derived with HKDF-SHA-384, and the upgrade of the
Fernet values older versions saved. All keys and values here are invented."""

import base64
import hashlib
import hmac
import os

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from garagebooks import onedrive, secretbox

KEY = Fernet.generate_key().decode()           # what GARAGEBOOKS_ENCRYPTION_KEY holds: 32 random bytes, url-safe base64
OTHER = Fernet.generate_key().decode()


def hkdf_sha384(ikm, salt, info, length):
    """RFC 5869 from hmac and hashlib alone, so the box's key derivation is checked against something
    that doesn't share its code."""
    prk = hmac.new(salt, ikm, hashlib.sha384).digest()
    out, block = b"", b""
    for i in range(1, -(-length // 48) + 1):
        block = hmac.new(prk, block + info + bytes([i]), hashlib.sha384).digest()
        out += block
    return out[:length]


def test_a_secret_round_trips_and_is_not_readable_in_what_is_stored():
    box = secretbox.SecretBox(KEY)
    stored = box.encrypt(b"refresh-token-123")
    assert stored.startswith(secretbox.PREFIX) and b"refresh-token-123" not in stored
    assert box.decrypt(stored) == b"refresh-token-123"


def test_the_same_secret_is_stored_differently_each_time():
    box = secretbox.SecretBox(KEY)
    assert box.encrypt(b"same") != box.encrypt(b"same")


def test_the_stored_value_is_aes_256_gcm_under_an_hkdf_sha384_key():
    """An independent AES-256-GCM, with a key derived by an independent HKDF-SHA-384, opens what the box wrote."""
    stored = secretbox.SecretBox(KEY).encrypt(b"opened from outside")
    raw = base64.urlsafe_b64decode(stored[len(secretbox.PREFIX):])
    nonce, sealed = raw[:12], raw[12:]
    assert len(sealed) == len(b"opened from outside") + 16, "a 128-bit tag"
    key = hkdf_sha384(base64.urlsafe_b64decode(KEY), secretbox.SALT, secretbox.INFO, 32)
    assert AESGCM(key).decrypt(nonce, sealed, secretbox.AAD) == b"opened from outside"


def test_a_changed_value_is_refused_not_decrypted_to_something_else():
    box = secretbox.SecretBox(KEY)
    stored = bytearray(box.encrypt(b"do not alter"))
    at = len(secretbox.PREFIX) + 24                         # inside the ciphertext, not the base64 padding
    stored[at] = ord("A") if stored[at] != ord("A") else ord("B")
    with pytest.raises(InvalidToken):
        box.decrypt(bytes(stored))


@pytest.mark.parametrize("value", [b"", b"gb2.", b"gb2.!!!", b"gb2." + base64.urlsafe_b64encode(b"short"), b"plain text",
                                   b"gAAAnot-really-fernet"], ids=["empty", "no body", "not base64", "too short", "plain", "fake fernet"])
def test_anything_that_is_not_one_of_our_values_is_refused(value):
    with pytest.raises(InvalidToken):
        secretbox.SecretBox(KEY).decrypt(value)


def test_another_key_cannot_read_it():
    with pytest.raises(InvalidToken):
        secretbox.SecretBox(OTHER).decrypt(secretbox.SecretBox(KEY).encrypt(b"x"))


@pytest.mark.parametrize("key", ["", "short", base64.urlsafe_b64encode(os.urandom(16)).decode(), "!" * 44],
                         ids=["empty", "short", "128 bits", "not base64"])
def test_a_key_that_is_not_256_bits_is_refused_by_name(key):
    with pytest.raises(ValueError, match="GARAGEBOOKS_ENCRYPTION_KEY"):
        secretbox.SecretBox(key)


def test_values_saved_by_older_versions_are_still_read_and_are_not_written_again():
    old = Fernet(KEY).encrypt(b"saved by 0.7").decode().encode()
    box = secretbox.SecretBox(KEY)
    assert box.decrypt(old) == b"saved by 0.7"
    assert box.decrypt(box.encrypt(b"saved now")) == b"saved now"


def test_the_apps_token_box_is_this_box():
    assert isinstance(onedrive.token_box(KEY), secretbox.SecretBox)
    with pytest.raises(ValueError, match="GARAGEBOOKS_ENCRYPTION_KEY"):
        onedrive.token_box("nonsense")


# ---- moving what is already saved to the new format ---------------------------------------------------------

def test_saved_secrets_are_moved_to_the_new_format_once_and_the_rest_left_alone(admin):
    from garagebooks import db
    box = secretbox.SecretBox(KEY)
    old = lambda text: Fernet(KEY).encrypt(text.encode()).decode()      # noqa: E731 - what 0.7 wrote
    foreign = Fernet(OTHER).encrypt(b"another key's").decode()
    db.save_onedrive_account(admin, client_id="id", client_secret=old("the secret"), refresh_token=old("the refresh"),
                             mail_refresh_token=box.encrypt(b"already new").decode(), auth_state=foreign)
    db.save_tesla_account(admin, client_id="id", client_secret=old("tesla secret"), refresh_token=None)
    admin.execute("UPDATE garagebooks.setting SET llm_api_key = %s", (old("an api key"),))

    assert secretbox.upgrade_stored_secrets(admin, box) == (4, 1)        # moved, and one left because it can't be read

    row = admin.execute("SELECT * FROM garagebooks.onedrive_account").fetchone()
    assert box.decrypt(row["client_secret"].encode()) == b"the secret" and row["client_secret"].startswith("gb2.")
    assert box.decrypt(row["refresh_token"].encode()) == b"the refresh"
    assert row["auth_state"] == foreign, "a value this key cannot read is not touched"
    assert box.decrypt(admin.execute("SELECT client_secret FROM garagebooks.tesla_account").fetchone()["client_secret"].encode()) == b"tesla secret"
    assert box.decrypt(admin.execute("SELECT llm_api_key FROM garagebooks.setting").fetchone()["llm_api_key"].encode()) == b"an api key"
    assert secretbox.upgrade_stored_secrets(admin, box) == (0, 1), "the second run has nothing to move"
    admin.execute("DELETE FROM garagebooks.onedrive_account")
    admin.execute("DELETE FROM garagebooks.tesla_account")
    admin.execute("UPDATE garagebooks.setting SET llm_api_key = NULL")


def test_starting_the_app_moves_what_an_older_version_saved_and_says_so(admin, caplog):
    import contextlib
    import logging
    from types import SimpleNamespace

    from garagebooks import wiring
    caplog.set_level(logging.INFO, logger="test-upgrade")
    box = secretbox.SecretBox(KEY)
    admin.execute("UPDATE garagebooks.setting SET llm_api_key = %s, notify_token = %s",
                  (Fernet(KEY).encrypt(b"an api key").decode(), Fernet(OTHER).encrypt(b"not ours").decode()))
    ctx = SimpleNamespace(secret_box=box, connect=lambda: contextlib.nullcontext(admin), log=logging.getLogger("test-upgrade"))
    wiring.upgrade_secrets(ctx)
    assert any("re-encrypted with AES-256-GCM: 1" in m for m in caplog.messages)
    assert any("1 saved secret(s) can't be read" in m for m in caplog.messages)
    assert box.decrypt(admin.execute("SELECT llm_api_key FROM garagebooks.setting").fetchone()["llm_api_key"].encode()) == b"an api key"
    wiring.upgrade_secrets(SimpleNamespace(secret_box=None, connect=None, log=None))      # no key: nothing to do, nothing asked
    admin.execute("UPDATE garagebooks.setting SET llm_api_key = NULL, notify_token = NULL")
