"""Starts the app on this computer only, and opens it with a one-time link."""

from __future__ import annotations

import os
import socket
import sys
import tempfile
import threading
import webbrowser
from html import escape
from pathlib import Path

import uvicorn

from ..claude import Reader
from ..errors import NumberCheckError
from ..jobs import JobStore
from .app import ReaderFactory, create_app
from .guard import Access

PORT = 8717


def everywhere(marks: tuple[str, ...] = ("/.dockerenv", "/run/.containerenv")) -> str:
    """All addresses, which only a container may use: from outside, it is reached through the one
    port that was published. On a normal computer this would open the app to the whole network."""
    if not any(Path(mark).exists() for mark in marks):
        raise NumberCheckError(
            "--in-container only works inside a container. Without it, NumberCheck listens on "
            "this computer only."
        )
    return "0.0.0.0"  # noqa: S104


def listen(port: int, address: str = "127.0.0.1") -> socket.socket:
    """The socket is opened here, so the port is known, and taken, before a link is made."""
    out = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    out.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        out.bind((address, port))
    except OSError as exc:
        out.close()
        raise NumberCheckError(
            f"Port {port} is in use. NumberCheck may be running already; otherwise choose another "
            "port with --port."
        ) from exc
    return out


class App:
    """One running app."""

    def __init__(
        self,
        port: int = PORT,
        address: str = "127.0.0.1",
        hosts: tuple[str, ...] = (),
        reader: ReaderFactory = Reader,
    ) -> None:
        self.access = Access()
        self.store = JobStore()
        self.store.delete_old()
        for left in self.store.folder.parent.glob("open-*.html"):  # from a run that was cut off
            left.unlink(missing_ok=True)
        self._socket = listen(port, address)
        self.port: int = self._socket.getsockname()[1]
        self.address = f"http://127.0.0.1:{self.port}"
        app = create_app(self.port, self.access, self.store, reader, hosts)
        # no access log: addresses hold one-time keys; no error log: it could hold report text
        config = uvicorn.Config(
            app, log_config=None, access_log=False, log_level="critical", server_header=False,
            timeout_graceful_shutdown=2, ws="none",
        )  # fmt: skip
        self.server = uvicorn.Server(config)

    def link(self, check: str = "") -> str:
        to = f"&to={check}" if check else ""
        return f"{self.address}/open?key={self.access.link()}{to}"

    def open_browser(self, check: str = "") -> bool:
        """Open the link through a small file that only the owner can read. As an argument of a
        command, the link would be visible to every user of this computer."""
        link = escape(self.link(check))
        page = f'<!doctype html><meta http-equiv="refresh" content="0;url={link}"><title>NumberCheck</title>'
        handle, name = tempfile.mkstemp(
            dir=self.store.folder.parent, prefix="open-", suffix=".html"
        )
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(page)
        later = threading.Timer(30, lambda: Path(name).unlink(missing_ok=True))
        later.daemon = True
        later.start()
        try:
            return webbrowser.open(Path(name).as_uri())
        except webbrowser.Error:
            return False

    def run(self) -> None:
        self.server.run(sockets=[self._socket])

    def start(self) -> None:
        """In the background, for the MCP server and for tests."""
        threading.Thread(target=self.run, daemon=True).start()


def serve(port: int, browser: bool, address: str, hosts: tuple[str, ...]) -> None:
    app = App(port, address, hosts)
    if address == "127.0.0.1":
        reach = "for this computer only"
    else:
        reach = f"if the container was started with -p 127.0.0.1:{app.port}:{app.port}"
    print(f"NumberCheck runs at {app.address}, {reach}. Press Ctrl+C to stop it.")
    if browser and app.open_browser():
        print("It opened in your browser. For a new link, press Enter here.")
    else:
        print(f"Open this link; it works once, for ten minutes:\n  {app.link()}")
    if sys.stdin.isatty():
        threading.Thread(target=_new_links, args=(app,), daemon=True).start()
    app.run()


def _new_links(app: App) -> None:
    for _ in sys.stdin:
        print(f"This link works once, for ten minutes:\n  {app.link()}")
