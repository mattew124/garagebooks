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
REPLIES_CAP = 256 * 1024     # of the replies topic's messages
REPLIES_SINCE = "12h"         # how far back it is read: what ntfy keeps unless told otherwise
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


def _get(url, headers):
    """The real GET of a topic's messages. -> (status, body). Raises OSError (or a subclass) when nothing answered."""
    request = urllib.request.Request(url, headers=headers)  # nosec B310 - scheme checked in _login()
    opener = urllib.request.build_opener(_NoRedirects)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310 - http(s) only, checked in _login()
            return response.status, response.read(REPLIES_CAP)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, b""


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


def _login(url):
    """-> (the address without any login in it, the headers that log in): https://user:password@host/topic is sent as
    Basic auth."""
    try:
        parts = urlsplit(url or "")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("scheme")
        if parts.username is None:
            return url, {}
        login = f"{parts.username}:{parts.password or ''}".encode()
        return (urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2])),
                {"Authorization": "Basic " + base64.b64encode(login).decode()})
    except ValueError:
        raise JobError("The notification address is not a full http:// or https:// address.") from None


def reply_address(url, topic):
    """Where a button posts its command: `topic` on the ntfy server of `url`. Never with a login in it: it is in a notice."""
    return f"{_login(url)[0].rpartition('/')[0]}/{topic}"


def read_replies(url, topic, token=None, fetch=None):
    """What the replies topic on the ntfy server of `url` holds: -> [(time, text)]. `fetch(url, headers) -> (status,
    body)` stands in for the network in tests. Raises jobs.JobError, in words for the owner."""
    headers = {"Authorization": f"Bearer {token}"} if token else _login(url)[1]
    try:
        status, body = (fetch or _get)(f"{reply_address(url, topic)}/json?poll=1&since={REPLIES_SINCE}", headers)
    except (OSError, ValueError):       # an error's text can hold the address: say only that it failed
        raise JobError("The notification service could not be reached for replies.") from None
    if status in (401, 403):
        raise JobError(f"The notification service answered HTTP {status}: check that the access token's user may read "
                       "the replies topic.")
    if status != 200:
        raise JobError(f"The notification service answered HTTP {status} when asked for replies.")
    replies = []
    for line in body.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("event") == "message" and isinstance(event.get("time"), int)
                and isinstance(event.get("message"), str)):
            replies.append((event["time"], event["message"]))
    return replies


def _action(link):
    """One ntfy button: (label, address) opens it, (label, address, command) posts the command there from the phone,
    without opening anything, and clears the notice once it is sent."""
    label, address = _header_text(link[0]), _action_address(link[1])
    if len(link) == 2:
        return f"view, {label}, {address}"
    return f"http, {label}, {address}, method=POST, body='{link[2]}', clear=true"


def _request(url, fmt, title, message, tags, priority, token, links, click):
    """-> (url, headers, body) for one notice. `links` are (label, address), or with a command to post (see _action): buttons in ntfy. `click` is where
    tapping the notice goes (the first that opens when None)."""
    url, headers = _login(url)
    if fmt == "json":
        if links:
            message = "\n".join([message] + [link[1] for link in links if len(link) == 2])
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
    click = click or next((link[1] for link in links if len(link) == 2), None)
    if click:
        headers["Click"] = _action_address(click)
    if links:
        headers["Actions"] = "; ".join(_action(link) for link in links[:MAX_ACTIONS])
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
    further links: more buttons in ntfy (three at most, as ntfy allows), more lines elsewhere.
    An ntfy button can instead post a command to a topic: (label, address, command).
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
