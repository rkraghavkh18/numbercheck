"""A running app with a stand-in for Claude, for the web and browser tests."""

from __future__ import annotations

import functools
import http.client
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from numbercheck.claude import Reader
from numbercheck.web import app as web_app
from numbercheck.web.server import App

from .fake_claude import FakeClaude, Reply, answering
from .golden import FOLDER, recipes

GOLDEN = {name: (FOLDER / name).read_bytes() for name in ("report.md", "sales.csv", "setup.yaml")}


@contextmanager
def running(
    home: Path, patch: pytest.MonkeyPatch, reply: Reply | None = None, signed_in: bool = True
) -> Iterator[App]:
    """The app on a free port, with its own folder. `reply` answers for Claude."""
    patch.setenv("NUMBERCHECK_HOME", str(home))
    patch.setattr(web_app, "credentials_found", lambda: signed_in)
    fake = FakeClaude(reply or answering(recipes()))
    app = App(0, reader=functools.partial(Reader, client=fake.client()))
    app.start()
    end = time.monotonic() + 10
    while not app.server.started and time.monotonic() < end:
        time.sleep(0.01)
    try:
        yield app
    finally:
        app.server.should_exit = True


class Answer(NamedTuple):
    status: int
    headers: dict[str, str]
    text: str


class Visitor:
    """Plain HTTP, so that a test can send exactly what a browser never would."""

    def __init__(self, app: App) -> None:
        self.app = app
        self.cookie = ""
        self.csrf = ""

    def ask(
        self, method: str, path: str, body: bytes = b"", drop: tuple[str, ...] = (), **headers: str
    ) -> Answer:
        """`headers` replace the usual ones; an underscore stands for a dash. `drop` leaves one out."""
        usual = {
            "Host": f"127.0.0.1:{self.app.port}",
            "Cookie": self.cookie,
            "Origin": self.app.address,
            "X-CSRF-Token": self.csrf,
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        usual |= {k.replace("_", "-"): v for k, v in headers.items()}
        connection = http.client.HTTPConnection("127.0.0.1", self.app.port, timeout=20)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in usual.items():
                if value and name not in drop:
                    connection.putheader(name, value)
            if method == "POST" and "Content-Length" not in usual:
                connection.putheader("Content-Length", str(len(body)))
            connection.endheaders(body or None)
            got = connection.getresponse()
            text = got.read().decode()
            return Answer(got.status, {k.lower(): v for k, v in got.getheaders()}, text)
        finally:
            connection.close()

    def enter(self) -> Visitor:
        got = self.ask("GET", self.app.link().removeprefix(self.app.address))
        assert got.status == 200, got.text
        self.cookie = got.headers["set-cookie"].split(";")[0]
        found = re.search(r'"X-CSRF-Token": "([\w-]+)"', self.ask("GET", "/").text)
        assert found
        self.csrf = found.group(1)
        return self

    def get(self, path: str) -> Answer:
        return self.ask("GET", path)

    def post(self, path: str, **fields: str) -> Answer:
        from urllib.parse import urlencode

        return self.ask("POST", path, urlencode(fields).encode(), HX_Request="true")

    def upload(self, report: tuple[str, bytes], *data: tuple[str, bytes], setup: bytes = b"") -> Answer:  # fmt: skip
        files = [("report", *report), *[("data", *d) for d in data]]
        if setup:
            files.append(("setup", "setup.yaml", setup))
        line = "----numbercheck-test"
        body = b""
        for field, name, content in files:
            shown = name.replace('"', "%22")
            body += (
                f'--{line}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{shown}"\r\nContent-Type: application/octet-stream\r\n\r\n'
            ).encode() + content + b"\r\n"  # fmt: skip
        body += f"--{line}--\r\n".encode()
        kind = f"multipart/form-data; boundary={line}"
        return self.ask("POST", "/checks", body, Content_Type=kind, HX_Request="true")

    def golden(self) -> str:
        """The golden example as an uploaded check, with its results. Returns its address."""
        got = self.upload(
            ("report.md", GOLDEN["report.md"]),
            ("sales.csv", GOLDEN["sales.csv"]),
            setup=GOLDEN["setup.yaml"],
        )
        address = got.headers["hx-redirect"]
        self.settle(address)
        assert self.post(f"{address}/send", max_cost="1.00", second="true").status == 204
        self.settle(address)
        assert 'id="review"' in self.get(address).text
        return address

    def settle(self, address: str) -> None:
        end = time.monotonic() + 20
        while 'id="progress"' in self.get(address).text:
            assert time.monotonic() < end
            time.sleep(0.03)


def ids(text: str) -> list[str]:
    return re.findall(r'id="m-(n\d+)"', text)


def body_of(answer: Answer) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", answer.text))


Json = dict[str, Any]
