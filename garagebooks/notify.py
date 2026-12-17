"""Sending a notice: one POST to an address the owner chose (an ntfy topic, an Apprise API, a Home
Assistant webhook). Standard library only.

The address is a secret for most of these services (a topic name, a webhook id), so it never leaves
this module except in the request itself: it is not logged (only its host is), not put in an error
message, not shown on a page. A failure says what happened in words ("answered HTTP 403", "could not
be reached") and nothing else. What the other end answers is never read beyond a small cap and never
shown. Redirects are not followed: a notice goes where the owner said, and nowhere else.

The owner chooses this address and the app has no login of its own, so a host on the local network (a
self-hosted ntfy) is allowed; only http and https are.
"""

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from cryptography.fernet import InvalidToken

from .jobs import JobError

log = logging.getLogger("garagebooks.notify")

FORMATS = {"ntfy": "ntfy", "json": "JSON (Apprise API, Home Assistant)"}
TIMEOUT_SECONDS = 10
READ_CAP = 1024              # of the answer: enough to finish the exchange, never kept or shown
ATTEMPTS = 3                 # for a scheduled notice: a server restarting or a blip is tried again
RETRY_SECONDS = 2
MAX_ACTIONS = 3              # the most buttons ntfy shows on a notice
# What a notice's level means to ntfy: (priority, tag).
LEVELS = {"info": ("min", "white_check_mark"), "warn": ("default", "warning"), "error": ("high", "rotating_light")}


def host_of(url):
    """The host (and port) of an address, to name it in a log or on a page without giving the rest away."""
    try:
        parts = urlsplit(url or "")
        return (parts.netloc.rpartition("@")[2] or "an address") if parts.hostname else "an address"
    except ValueError:
        return "an address"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, _fp, code, msg, headers, _newurl):
        return None


def _post(url, headers, body):
    """The real POST. -> the HTTP status. Raises OSError (or a subclass) when nothing answered."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # nosec B310 - scheme checked in send()
    opener = urllib.request.build_opener(_NoRedirects)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310 - http(s) only, checked in send()
            response.read(READ_CAP)
            return response.status
    except urllib.error.HTTPError as exc:       # a status other than 2xx, a redirect included
        exc.close()
        return exc.code


def _header_text(text):
    """A value fit for an HTTP header: one line, and ASCII (RFC 2047 encoded words when it is not, which
    is what ntfy documents for a non-ASCII title)."""
    one_line = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).strip()
    if one_line.isascii():
        return one_line
    return "=?UTF-8?B?" + base64.b64encode(one_line.encode()).decode() + "?="


def _tag(tag):
    return re.sub(r"[^a-z0-9_+-]", "", str(tag).lower())


def open_token(box, stored):
    """The saved (encrypted) access token as text, or None when there is none."""
    if not stored:
        return None
    try:
        if box is not None:
            return box.decrypt(stored.encode()).decode()
    except InvalidToken:
        pass
    raise JobError("The saved access token can't be read: check GARAGEBOOKS_ENCRYPTION_KEY, or enter the token again.")


def _action_address(address):
    """A link fit for an ntfy action: a comma or semicolon would be read as the next part of the action."""
    return _header_text(address).replace(",", "%2C").replace(";", "%3B")


def _request(url, fmt, title, message, tags, priority, token, links, click):
    """-> (url, headers, body) for one notice. `links` are (label, address): buttons in ntfy. `click` is where
    tapping the notice goes (the first link when None)."""
    try:
        parts = urlsplit(url or "")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("scheme")
        headers = {}
        if parts.username is not None:      # https://user:password@host/topic: sent as Basic auth, not in the address
            login = f"{parts.username}:{parts.password or ''}".encode()
            headers["Authorization"] = "Basic " + base64.b64encode(login).decode()
            url = urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))
    except ValueError:
        raise JobError("The notification address is not a full http:// or https:// address.") from None
    if fmt == "json":
        if links:
            message = "\n".join([message] + [address for _, address in links])
        headers["Content-Type"] = "application/json"
        return url, headers, json.dumps({"title": title, "message": message, "body": message}).encode()
    headers["Content-Type"] = "text/plain; charset=utf-8"
    headers["Title"] = _header_text(title)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if priority:
        headers["Priority"] = priority
    clean = [t for t in (_tag(t) for t in tags) if t]
    if clean:
        headers["Tags"] = ",".join(clean)
    if click or links:
        headers["Click"] = _action_address(click or links[0][1])
    if links:
        headers["Actions"] = "; ".join(f"view, {_header_text(label)}, {_action_address(address)}"
                                       for label, address in links[:MAX_ACTIONS])
    return url, headers, message.encode()


def _failure(status):
    hint = ""
    if status in (401, 403):
        hint = " (check the access token, and that it may publish to this topic)"
    elif 300 <= status < 400:
        hint = " (a redirect: use the address it redirects to)"
    return f"The notification service answered HTTP {status}{hint}."


def send(url, fmt, title, message, tags=(), priority=None, token=None, attempts=1, fetch=None, link=None, more=(), click=None):
    """Post one notice. `fetch(url, headers, body) -> status` stands in for the network in tests. Nothing
    answering, or a server error, is tried `attempts` times; a refusal is not.
    `link` is (label, address): a button and a tap-through in ntfy, a line of the message elsewhere. `more` are
    further (label, address) links: more buttons in ntfy (three at most, as ntfy allows), more lines elsewhere.
    `click` is where tapping the notice in ntfy goes, when that isn't the first link.
    Raises jobs.JobError, in words for the owner, when it didn't arrive."""
    fetch = fetch or _post
    links = ([link] if link else []) + list(more)
    url, headers, body = _request(url, fmt, str(title), str(message), tags, priority, token, links, click)
    host = host_of(url)
    for attempt in range(1, attempts + 1):
        try:
            status = fetch(url, headers, body)
        except (OSError, ValueError):       # an error's text can hold the address: say only that it failed
            status = None
        if status is not None and 200 <= status < 300:
            log.info("notice sent to %s", host)
            return
        log.warning("notice to %s: %s", host, "could not be reached" if status is None else f"answered HTTP {status}")
        if attempt == attempts or (status is not None and status < 500):
            break
        time.sleep(RETRY_SECONDS)
    raise JobError("The notification service could not be reached." if status is None else _failure(status)) from None
