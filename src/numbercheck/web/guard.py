"""What stands between the app and everything else on the computer and the web.

The app listens on this computer only, but other programs and any web page in the same browser can
still reach that address. So every request is checked before the app sees it: the address it was
sent to, the session cookie, and for anything that changes something, the origin and a token.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sys
import threading
import time
import traceback
from pathlib import Path
from urllib.parse import parse_qs

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .. import limits

LINK_SECONDS = 600
SAFE = ("GET", "HEAD")
UPLOAD_BYTES = limits.REPORT_BYTES + limits.DATA_BYTES + limits.SETUP_BYTES + limits.MB
POLICY = "; ".join(
    [
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self'",
        "font-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ]
)
HEADERS = {
    "content-security-policy": POLICY,
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cache-control": "no-store",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Access:
    """One-time links and the sessions they open. Only hashes are kept, only in memory."""

    def __init__(self) -> None:
        self._links: dict[str, float] = {}
        self._sessions: dict[str, str] = {}  # hash of the cookie: CSRF token
        self._lock = threading.Lock()

    def link(self) -> str:
        """A new key for one visit to /open. Older unused keys stop working."""
        key = secrets.token_urlsafe(32)
        with self._lock:
            self._links = {_hash(key): time.monotonic() + LINK_SECONDS}
        return key

    def enter(self, key: str) -> str | None:
        """Use up a key. Returns the value for the session cookie."""
        with self._lock:
            until = self._links.pop(_hash(key), 0.0)
            if time.monotonic() > until:
                return None
            session = secrets.token_urlsafe(32)
            self._sessions[_hash(session)] = secrets.token_urlsafe(32)
            return session

    def csrf(self, session: str) -> str | None:
        with self._lock:
            return self._sessions.get(_hash(session))


class _TooLarge(Exception):
    pass


class Guard:
    def __init__(self, app: ASGIApp, access: Access, port: int, extra_hosts: tuple[str, ...] = ()):
        self.app = app
        self.access = access
        names = ("127.0.0.1", "localhost", *extra_hosts)
        self.hosts = {f"{name}:{port}" for name in names}
        self.cookie = f"numbercheck_{port}"  # cookies are shared by all ports of one address

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return  # there are no web sockets here
        started = False
        size = 0

        async def guarded_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                given = [(k, v) for k, v in message.get("headers", []) if k.decode() not in HEADERS]
                ours = [(k.encode(), v.encode()) for k, v in HEADERS.items()]
                message = {**message, "headers": [*given, *ours]}
            await send(message)

        async def counted_receive() -> Message:
            nonlocal size
            message = await receive()
            size += len(message.get("body", b""))
            if size > UPLOAD_BYTES:
                raise _TooLarge
            return message

        try:
            refused = self._refused(scope)
            if refused:
                await plain(guarded_send, *refused)
                return
            await self.app(scope, counted_receive, guarded_send)
        except _TooLarge:
            if not started:
                await plain(guarded_send, 413, "These files are too large.")
        except Exception as exc:
            log(exc)
            if not started:
                await plain(
                    guarded_send, 500, "Something went wrong in NumberCheck. Your files are safe."
                )

    def _refused(self, scope: Scope) -> tuple[int, str] | None:
        """Why a request is not let through, or None. Sets the session's CSRF token."""
        headers: dict[str, list[str]] = {}
        for name, value in scope["headers"]:
            headers.setdefault(name.decode("latin-1").lower(), []).append(value.decode("latin-1"))
        host = headers.get("host", [])
        if len(host) != 1 or host[0].lower() not in self.hosts:
            return 421, "NumberCheck does not answer to this address."
        scope.setdefault("state", {})["csrf"] = None
        method, path = scope["method"], scope["path"]
        if path.startswith("/static/") and method in SAFE:
            return None
        if path == "/open" and method == "GET":
            return None
        token = self._session(headers.get("cookie", []))
        if token is None:
            return 401, NO_SESSION
        scope["state"]["csrf"] = token
        site = headers.get("sec-fetch-site", ["same-origin"])[0]
        if method in SAFE:
            # a page elsewhere can't read an answer, but it has no business asking either
            if site == "cross-site" and headers.get("sec-fetch-mode", [""])[0] != "navigate":
                return 403, "This request came from another page."
            return None
        if method != "POST":
            return 405, "This is not possible."
        if headers.get("origin", []) != [f"http://{host[0]}"] or site != "same-origin":
            return 403, "This request came from another page."
        given = headers.get("x-csrf-token", [""])[0]
        if not hmac.compare_digest(given.encode(), token.encode()):
            return 403, "This page is out of date. Load it again."
        length = headers.get("content-length", [""])[0]
        if length.isascii() and length.isdigit() and int(length) > UPLOAD_BYTES:
            return 413, "These files are too large."
        return None

    def _session(self, cookies: list[str]) -> str | None:
        """Other programs on this computer can set cookies for this address too, in any form and
        even with our name. So every cookie is looked at on its own."""
        for pair in ";".join(cookies).split(";"):
            name, _, value = pair.strip().partition("=")
            if name == self.cookie and (token := self.access.csrf(value)):
                return token
        return None


NO_SESSION = (
    "This page only opens from the link that NumberCheck gives. Go to the terminal where "
    "NumberCheck is running and press Enter for a new link. Your files are safe."
)


def opening_key(scope: Scope) -> str:
    query: bytes = scope.get("query_string", b"")
    return parse_qs(query.decode("latin-1")).get("key", [""])[0]


async def plain(send: Send, status: int, text: str) -> None:
    """A page without anything from a file on it, so no template is needed."""
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width"><title>NumberCheck</title>'
        '<link rel="stylesheet" href="/static/app.css"><link rel="icon" href="/static/icon.svg">'
        '</head><body class="plain"><main>'
        f"<h1>NumberCheck</h1><p>{text}</p></main></body></html>"
    ).encode()
    headers = [
        (b"content-type", b"text/html; charset=utf-8"),
        (b"content-length", str(len(body)).encode()),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


def log(exc: BaseException) -> None:
    """Where something broke, without the message: it could hold text from a report."""
    own = Path(__file__).parent.parent
    places = [
        f"{Path(f.filename).name}:{f.lineno}"
        for f in traceback.extract_tb(exc.__traceback__)
        if own in Path(f.filename).parents
    ]
    print(f"NumberCheck: {type(exc).__name__} at {' > '.join(places[-4:])}", file=sys.stderr)
