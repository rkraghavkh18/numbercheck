"""Everything that stands between the app and other programs, other pages and other people."""

from __future__ import annotations

import re
import socket
import stat
import time
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute

from numbercheck import limits
from numbercheck.errors import NumberCheckError
from numbercheck.jobs import JobStore
from numbercheck.setup_file import Setup
from numbercheck.web import guard
from numbercheck.web.guard import Access
from numbercheck.web.server import App

from .web_tools import GOLDEN, Visitor, running

POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    with pytest.MonkeyPatch.context() as patch, running(tmp_path_factory.mktemp("h"), patch) as app:
        yield app


@pytest.fixture(scope="module")
def check(app: App) -> str:
    return Visitor(app).enter().golden()


@pytest.fixture
def me(app: App) -> Visitor:
    return Visitor(app).enter()


def addresses(app: App, check: str, method: str) -> list[str]:
    """Every address the app has, taken from the app itself, so that a new one can't be forgotten."""
    inner: Any = app.server.config.app
    out = []
    for route in inner.app.routes:
        if isinstance(route, APIRoute) and method in (route.methods or ()):
            path = route.path.replace("/checks/{id}", check)
            for name, value in (("number", "n5"), ("key", "0" * 16), ("kind", "html")):
                path = path.replace("{" + name + "}", value)
            assert "{" not in path
            out.append(path)
    assert len(out) > 5
    return out


# Where it listens ------------------------------------------------------------------------------------


def test_it_listens_on_this_computer_only(app: App) -> None:
    assert app._socket.getsockname()[0] == "127.0.0.1"
    others = {i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    for address in others - {"127.0.0.1"}:
        with pytest.raises(OSError), socket.create_connection((str(address), app.port), timeout=2):
            pass


@pytest.mark.parametrize(
    "host",
    ["evil.example", "127.0.0.1", "127.0.0.1:1", "evil.example:{port}", "127.0.0.1:{port}.evil.example",
     "0.0.0.0:{port}", "[::1]:{port}", "127.0.0.1:{port}, evil.example"],
)  # fmt: skip
def test_another_name_for_this_address_is_refused(app: App, me: Visitor, host: str) -> None:
    """A web page can point its own name at 127.0.0.1. The browser then sends that name."""
    for path in ("/", "/static/app.css", "/open?key=x"):
        got = me.ask("GET", path, Host=host.format(port=app.port))
        assert got.status == 421, path


def test_a_request_without_or_with_two_hosts_is_refused(app: App, me: Visitor) -> None:
    assert me.ask("GET", "/", drop=("Host",)).status in (400, 421)
    with socket.create_connection(("127.0.0.1", app.port), timeout=5) as raw:
        host = f"Host: 127.0.0.1:{app.port}\r\n"
        raw.sendall(f"GET / HTTP/1.1\r\n{host}Host: evil.example\r\n\r\n".encode())
        assert re.match(rb"HTTP/1.1 4\d\d", raw.recv(200))
    assert me.ask("GET", "/", Host=f"LOCALHOST:{app.port}").status == 200


# The one-time link and the session --------------------------------------------------------------------


def test_a_link_works_once_and_sets_a_strict_cookie(app: App) -> None:
    visitor = Visitor(app)
    link = app.link().removeprefix(app.address)
    first = visitor.ask("GET", link)
    cookie = first.headers["set-cookie"]
    assert first.status == 200
    assert re.fullmatch(
        rf"numbercheck_{app.port}=[\w-]{{43}}; HttpOnly; Path=/; SameSite=strict", cookie
    )
    again = visitor.ask("GET", link)
    assert again.status == 401 and "set-cookie" not in again.headers


def test_a_link_ends_by_itself_and_when_a_newer_one_is_made(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    access = Access()
    old, new = access.link(), access.link()
    assert access.enter(old) is None
    assert access.enter(new) is not None
    late = access.link()
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + guard.LINK_SECONDS + 1)
    assert access.enter(late) is None


def test_nothing_opens_without_the_session(app: App, check: str) -> None:
    stranger = Visitor(app)
    for method in ("GET", "POST"):
        for path in addresses(app, check, method):
            if path == "/open":
                continue
            for cookie in ("", f"numbercheck_{app.port}=guess", "numbercheck_1=x", "a=b; c"):
                got = stranger.ask(method, path, Cookie=cookie)
                assert got.status == 401, (method, path, cookie)
                assert "4.57" not in got.text and "sales" not in got.text
    assert stranger.ask("GET", "/nothing-here").status == 401  # not even which pages exist


# Changing something --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("drop", "headers"),
    [
        (("X-CSRF-Token",), {}),
        ((), {"X_CSRF_Token": "wrong"}),
        ((), {"X_CSRF_Token": "\xe9"}),
        (("Origin",), {}),
        ((), {"Origin": "null"}),
        ((), {"Origin": "http://evil.example"}),
        ((), {"Origin": "http://127.0.0.1:1"}),
        ((), {"Origin": "https://127.0.0.1:{port}"}),
        ((), {"Origin": "http://localhost:{port}"}),
        ((), {"Sec_Fetch_Site": "cross-site"}),
        ((), {"Sec_Fetch_Site": "same-site"}),  # another program on another port
        ((), {"Sec_Fetch_Site": "none"}),
    ],
)
def test_every_change_needs_the_token_and_the_same_origin(
    app: App, me: Visitor, check: str, drop: tuple[str, ...], headers: dict[str, str]
) -> None:
    headers = {k: v.format(port=app.port) for k, v in headers.items()}
    for path in addresses(app, check, "POST"):
        assert me.ask("POST", path, b"", drop, **headers).status == 403, path
    assert me.get(check).status == 200  # it is still there


def test_the_token_of_another_session_does_not_fit(app: App, me: Visitor, check: str) -> None:
    other = Visitor(app).enter()
    assert me.ask("POST", f"{check}/delete", X_CSRF_Token=other.csrf).status == 403


def test_only_get_and_post_exist(me: Visitor, check: str) -> None:
    for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
        assert me.ask(method, check).status == 405, method


def test_reading_changes_nothing(app: App, me: Visitor, check: str) -> None:
    folder = app.store.folder / check.rsplit("/", 1)[1]
    before = (folder / "job.json").read_bytes()
    for path in addresses(app, check, "GET"):
        if path != "/open":
            assert me.get(path).status in (200, 204, 404), path
    assert (folder / "job.json").read_bytes() == before


def test_another_page_can_not_even_ask(me: Visitor, check: str) -> None:
    for mode in ("no-cors", "cors", "same-origin"):
        assert me.ask("GET", check, Sec_Fetch_Site="cross-site", Sec_Fetch_Mode=mode).status == 403


# Headers ---------------------------------------------------------------------------------------------------


def test_every_answer_carries_the_same_strict_headers(app: App, me: Visitor, check: str) -> None:
    answers = [me.get(p) for p in addresses(app, check, "GET")]
    answers += [
        me.get(p) for p in ("/static/app.js", "/static/htmx.min.js", "/static/none", "/none")
    ]
    answers += [Visitor(app).get("/"), me.ask("GET", "/", Host="evil.example"), me.ask("PUT", "/")]
    answers += [me.post(f"{check}/send", max_cost="x"), me.get("/checks/../../etc/passwd")]
    for got in answers:
        assert got.headers["content-security-policy"] == POLICY
        assert got.headers["x-content-type-options"] == "nosniff"
        assert got.headers["referrer-policy"] == "no-referrer"
        assert got.headers["cache-control"] == "no-store"
        assert "access-control-allow-origin" not in got.headers
        assert "server" not in got.headers


def test_no_page_has_a_script_or_a_style_in_it(app: App, me: Visitor, check: str) -> None:
    sources = {
        p.name: p.read_text() for p in Path(str(files("numbercheck.web") / "templates")).iterdir()
    }
    export = sources.pop("export.html")  # a file of its own, tested with the exports
    assert "<script" not in export
    # nothing goes around the escaping, except the export's own style sheet
    assert re.findall(r"\S*\|\s*safe|Markup|autoescape", "".join([*sources.values(), export])) == [
        "style|safe"
    ]
    pages = {p: me.get(p).text for p in addresses(app, check, "GET") if "export" not in p}
    for name, text in (sources | pages).items():
        assert not re.search(r"<script(?![^>]*\ssrc=)", text), name
        assert not re.search(r"<style|\sstyle=|\son[a-z]+=|javascript:|hx-on", text), name
        assert not re.search(
            r"""(?:src|href)=["'](?:https?:)?//(?!platform\.claude\.com/docs/)""", text
        ), name


def test_htmx_is_switched_to_its_safest_settings(me: Visitor) -> None:
    text = me.get("/").text
    for setting in ('"allowEval":false', '"allowScriptTags":false', '"includeIndicatorStyles":false',
                    '"historyCacheSize":0', '"selfRequestsOnly":true'):  # fmt: skip
        assert setting in text


# Uploads and other input -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["../../evil.csv", "/etc/evil.csv", "..\\..\\evil.csv", "a/../../evil.csv", ".csv", "con.csv",
     "x\x00y.csv", "report", "job.json.csv", "~/evil.csv", "%2e%2e%2fevil.csv", "é" * 200 + ".csv"],
)  # fmt: skip
def test_a_file_name_is_only_ever_text(app: App, me: Visitor, name: str) -> None:
    home = app.store.folder.parent
    before = {p for p in home.parent.rglob("*") if "jobs" not in p.parts}
    got = me.upload(("../../../report.md", b"We had 9 shops."), (name, b"k,qty\na,1\nb,2\n"))
    if got.status == 204:
        folder = app.store.folder / got.headers["hx-redirect"].rsplit("/", 1)[1]
        assert {p.name for p in folder.iterdir()} <= {"report", "data0", "job.json", "lock"}
    assert {p for p in home.parent.rglob("*") if "jobs" not in p.parts} == before


@pytest.mark.parametrize(
    "id", ["..", "../..", "%2e%2e", "A" * 15, "A" * 17, "A" * 15 + "/", "AAAAAAAAAAAAAAA%00"]
)
def test_an_id_is_never_a_path(me: Visitor, id: str) -> None:
    for method, path in (("GET", f"/checks/{id}"), ("POST", f"/checks/{id}/delete")):
        assert me.ask(method, path).status in (404, 405, 307), path


def test_too_much_is_refused_before_it_is_kept(app: App, me: Visitor) -> None:
    before = app.store.ids()
    declared = me.ask("POST", "/checks", b"x", Content_Length=str(guard.UPLOAD_BYTES + 1))
    assert declared.status == 413
    big = me.upload(("r.md", b"9 " * (limits.REPORT_BYTES // 2 + 1)), ("d.csv", b"a\n1\n"))
    assert big.status == 422
    many = me.upload(("r.md", b"9 shops"), *[(f"{i}.csv", b"a\n1\n") for i in range(30)])
    assert many.status in (400, 422)
    assert app.store.ids() == before


def test_a_mistake_inside_the_app_tells_nothing(
    app: App, me: Visitor, check: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:  # fmt: skip
    def broken(*_: Any) -> None:
        raise ValueError("secret text: net sales were 4.57 crore")

    monkeypatch.setattr(JobStore, "get", broken)
    got = me.get(check)
    assert got.status == 500 and "secret" not in got.text and "ValueError" not in got.text
    written, end = "", time.monotonic() + 5
    while "ValueError at" not in written and time.monotonic() < end:
        written += "".join(capsys.readouterr())  # it is written just after the answer went out
        time.sleep(0.02)
    assert "ValueError at" in written and "secret" not in written


# What stays on the computer --------------------------------------------------------------------------------


def test_only_the_owner_can_read_what_is_kept(app: App, me: Visitor, check: str) -> None:
    home = app.store.folder.parent
    for path in [home, *home.rglob("*")]:
        wanted = 0o700 if path.is_dir() else 0o600
        assert stat.S_IMODE(path.stat().st_mode) == wanted, path


def test_a_whole_check_writes_nothing_to_the_terminal_and_calls_nobody(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """No text, no value, no key in any output, and no connection except to this computer. Claude
    is a stand-in here, so any other call would be telemetry."""
    called: list[Any] = []
    connect = socket.socket.connect

    def watched(self: socket.socket, address: Any) -> None:
        called.append(address)
        connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", watched)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
    with running(tmp_path / "home", monkeypatch) as app:
        me = Visitor(app).enter()
        address = me.golden()
        me.post(f"{address}/numbers/n5/overrule", note="A private note")
        assert me.get(f"{address}/export/json").status == 200
        me.get("/checks/none")
        me.post(f"{address}/numbers/n5/overrule")
        me.post(f"{address}/delete")
    written = capfd.readouterr()
    assert written.out + written.err == ""
    assert {a[0] for a in called} == {"127.0.0.1"}
    for path in (tmp_path / "home").rglob("*"):
        assert not path.is_file() or b"sk-ant" not in path.read_bytes()


def test_the_key_is_never_kept_or_shown(
    app: App, me: Visitor, check: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
    for path in addresses(app, check, "GET"):
        assert "sk-ant" not in me.get(path).text
    for file in app.store.folder.rglob("*"):
        assert not file.is_file() or b"sk-ant" not in file.read_bytes()


def test_deleting_everything_leaves_an_empty_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running(tmp_path / "home", monkeypatch) as app:
        me = Visitor(app).enter()
        for _ in range(2):
            assert me.post("/example").status == 204
        assert len(app.store.ids()) == 2
        assert me.post("/delete-everything").status == 204
        assert [p for p in (tmp_path / "home").rglob("*") if p.name != "jobs"] == []


def test_old_checks_go_by_themselves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = JobStore(tmp_path)

    def aged(created: str) -> str:
        job = store.create(("r.md", b"9 shops"), [("d.csv", b"a\n1\n")], Setup())
        job.created = created
        store.save(job)
        return job.id

    from datetime import UTC, datetime, timedelta

    day = [(datetime.now(UTC) - timedelta(days=n)).isoformat() for n in (0, 6, 29, 31)]
    ids = [aged(d) for d in day]
    assert store.delete_old() == 1 and set(store.ids()) == set(ids[:3])
    monkeypatch.setenv("NUMBERCHECK_KEEP_DAYS", "7")
    assert store.delete_old() == 1 and set(store.ids()) == set(ids[:2])
    for bad in ("0", "-1", "x", "1.5", "99999"):
        monkeypatch.setenv("NUMBERCHECK_KEEP_DAYS", bad)
        with pytest.raises(NumberCheckError, match="NUMBERCHECK_KEEP_DAYS"):
            store.delete_old()
    assert set(store.ids()) == set(ids[:2])


def test_the_app_says_what_is_sent_and_for_how_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    with running(tmp_path / "home", monkeypatch) as app:
        me = Visitor(app).enter()
        assert "stay on this computer" in me.get("/").text and "after 30 days" in me.get("/").text
        got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]))
        me.settle(got.headers["hx-redirect"])
        text = me.get(got.headers["hx-redirect"]).text
        assert "It goes to Anthropic" in text and "30 days" in text and "claude-opus-5-6" in text
