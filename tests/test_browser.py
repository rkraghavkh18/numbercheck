"""The app in the installed Chrome: the whole journey, the keyboard alone, every state that is not
the happy one, and an accessibility check of every screen in both themes."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
from playwright.sync_api import Browser, Dialog, FilePayload, Page, expect, sync_playwright

from numbercheck.web.server import App

from .fake_claude import Reply, answering, asked, is_second, message
from .golden import FOLDER
from .long_report import long_report
from .web_tools import running

AXE = (Path(__file__).parent / "vendor" / "axe.min.js").read_text(encoding="utf-8")
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
SIZES = {"small": (375, 812), "middle": (768, 1024), "large": (1440, 900)}


@pytest.fixture(scope="session")
def chrome() -> Iterator[Browser]:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        yield browser
        browser.close()


class Screen:
    """One page of a running app. Any script error or blocked resource fails the test."""

    def __init__(self, app: App, browser: Browser, size: str = "large", theme: Any = "light"):
        self.app = app
        width, height = SIZES[size]
        self.context = browser.new_context(
            viewport={"width": width, "height": height}, color_scheme=theme, reduced_motion="reduce"
        )
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=app.address)
        self.page: Page = self.context.new_page()
        self.page.set_default_timeout(8000)
        self.trouble: list[str] = []
        self.expected: list[str] = []  # parts of messages that belong to the test
        self.page.on("pageerror", lambda e: self.trouble.append(str(e)))
        self.page.on(
            "console", lambda m: self.trouble.append(m.text) if m.type == "error" else None
        )
        self.page.goto(app.link())
        self.page.wait_for_url(app.address + "/")

    def files(self, report: Path, *data: Path, setup: Path | None = None) -> None:
        self.page.get_by_label("The report").set_input_files(report)
        self.page.get_by_label("The data behind it").set_input_files(list(data))
        if setup:
            self.page.get_by_text("I have a setup file").click()
            self.page.get_by_label("setup.yaml").set_input_files(setup)
        self.page.get_by_role("button", name="Read the files").click()

    def golden(self) -> None:
        self.files(FOLDER / "report.md", FOLDER / "sales.csv", setup=FOLDER / "setup.yaml")
        expect(self.page.get_by_role("heading", name="Before anything is sent")).to_be_visible()

    def example(self) -> None:
        self.page.get_by_role("button", name="Try the example").click()
        self.page.get_by_role("button", name="Check the numbers").click()
        self.review()

    def review(self, seconds: int = 20) -> None:
        self.page.wait_for_selector("#review", timeout=seconds * 1000)
        self.page.wait_for_load_state()  # the script listens from here on

    def accessible(self, name: str) -> None:
        self.page.evaluate(AXE)
        found = self.page.evaluate(
            "(tags) => axe.run(document, {runOnly: {type: 'tag', values: tags}, "
            "rules: {'target-size': {enabled: true}}})",
            RULES,
        )
        ran = {r["id"] for kind in ("passes", "violations") for r in found[kind]}
        assert {"color-contrast", "target-size", "heading-order"} <= ran or name == "no session"
        problems = [
            f"{v['id']} ({v['impact']}): {n['target']} {n['failureSummary'][:200]}"
            for v in found["violations"]
            for n in v["nodes"][:4]
        ]
        assert not problems, f"{name}:\n" + "\n".join(problems)

    def close(self) -> None:
        self.context.close()
        rest = [t for t in self.trouble if not any(x in t for x in self.expected)]
        assert not rest, rest


@pytest.fixture
def start(
    chrome: Browser, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Any]:  # fmt: skip
    """Starts an app and opens it: start(reply=..., size=..., theme=..., signed_in=...)."""
    open_now: list[tuple[Any, Screen]] = []

    def begin(reply: Reply | None = None, signed_in: bool = True, **look: Any) -> Screen:
        context = running(tmp_path / "home", monkeypatch, reply, signed_in)
        app = context.__enter__()
        screen = Screen(app, chrome, **look)
        open_now.append((context, screen))
        return screen

    yield begin
    for context, screen in open_now:
        try:
            screen.close()
        finally:
            context.__exit__(None, None, None)


def write(folder: Path, name: str, content: str) -> Path:
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path


# The journey --------------------------------------------------------------------------------------


def test_from_files_to_a_reviewed_report(start: Any) -> None:
    s: Screen = start()
    page = s.page
    s.golden()
    # nothing has a figure in it, and the markers stand where the figures were
    text = page.get_by_role("region", name="Report text, part 1").inner_text()
    assert "₹[[n1]] crore" in text and "4.57" not in text
    expect(page.locator("strong", has_text="About $")).to_be_visible()
    expect(page.get_by_role("checkbox", name="Compare each calculation")).not_to_be_checked()
    page.get_by_role("button", name="Send to Claude").click()
    s.review()
    expect(page.locator("#summary")).to_contain_text("24 correct, 7 wrong")

    page.locator("#m-n8").click()
    expect(page.get_by_role("heading", name="Wrong: the data gives ₹63.0 lakh.")).to_be_focused()
    page.get_by_text("Show the rows").click()
    expect(page.get_by_role("cell", name="INV-019")).to_be_visible()
    page.get_by_text("Show the query").click()
    expect(page.get_by_role("region", name="Query")).to_contain_text("SELECT sum")
    page.get_by_role("button", name="Copy ₹63.0 lakh").click()
    expect(page.get_by_role("button", name="Copied")).to_be_visible()
    assert page.evaluate("navigator.clipboard.readText()") == "₹63.0 lakh"

    page.get_by_role("button", name="Mark as reviewed").click()
    expect(page.locator("#reviewed")).to_be_focused()
    expect(page.locator("#reviewed")).to_have_text("Reviewed")
    expect(page.locator("#summary")).to_contain_text("1 of 8 reviewed")
    page.get_by_text("Overrule this verdict").click()
    page.get_by_label("Why doesn't it hold?").fill("East books cancelled orders later.")
    page.get_by_role("button", name="Overrule", exact=True).click()
    expect(page.locator("#summary")).to_contain_text("You overruled 1.")
    expect(page.locator("#detail")).to_contain_text("East books cancelled orders later.")
    expect(page.locator("#m-n8")).to_have_attribute("aria-current", "true")


def test_changing_a_term_recalculates_the_page(start: Any) -> None:
    s: Screen = start(signed_in=False)
    page = s.page
    s.example()
    page.get_by_role("link", name="Terms").click()
    term = page.locator("#terms li").filter(has_text="net sales: Sum of net_amount")
    term.get_by_role("button", name="Change").click()
    page.get_by_label("Column of condition 1").select_option("")
    page.get_by_role("button", name="Use this meaning").click()
    expect(page.locator("#summary")).to_contain_text("changed after the result was shown")
    expect(page.locator("#terms")).to_have_attribute("open", "")
    page.locator("#m-n8").click()
    expect(page.locator("#detail")).to_contain_text("Changed after the result was shown")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Undo for net sales").click()
    expect(page.locator("#summary")).not_to_contain_text("changed after")


def test_the_last_key_wins(start: Any) -> None:
    """Keys come faster than answers. What is shown is always the number that is marked."""
    s: Screen = start(signed_in=False)
    page = s.page
    s.example()
    for key in "jjjjkkjjk":
        page.keyboard.press(key)
    page.keyboard.press("Enter")
    expect(page.locator("#detail-title")).to_be_focused()
    expect(page.locator(".n[aria-current]")).to_have_attribute("id", "m-n10")
    expect(page.locator("#detail .detail")).to_have_attribute("data-shown", "n10")


def test_filters_show_one_kind_and_guide_the_keys(start: Any) -> None:
    s: Screen = start(signed_in=False)
    page = s.page
    s.example()
    expect(page.locator(".list li:visible")).to_have_count(9)
    page.get_by_role("button", name="Can't be checked 1").click()
    expect(page.locator(".list li:visible")).to_have_count(1)
    page.keyboard.press("j")
    expect(page.locator("#m-n23")).to_be_focused()
    page.keyboard.press("j")
    expect(page.locator("#say")).to_have_text("This was the last one.")
    page.get_by_role("button", name="All 33").click()
    expect(page.locator(".list li:visible")).to_have_count(33)


# The keyboard alone ---------------------------------------------------------------------------------


def press_to(page: Page, name: str, limit: int = 60) -> None:
    """Move with Tab until something with this name has the focus, as a person would."""
    for _ in range(limit):
        page.keyboard.press("Tab")
        label = page.evaluate(
            "document.activeElement.innerText || document.activeElement.ariaLabel || ''"
        )
        if name in label:
            return
    raise AssertionError(f"“{name}” can't be reached with the Tab key")


def test_everything_works_without_a_mouse(start: Any) -> None:
    s: Screen = start(signed_in=False)
    page = s.page
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Skip to the content")).to_be_focused()
    press_to(page, "Try the example")
    page.keyboard.press("Enter")
    page.wait_for_url("**/checks/*")
    page.wait_for_load_state()
    press_to(page, "Check the numbers")
    page.keyboard.press("Enter")
    s.review()

    page.keyboard.press("j")
    expect(page.locator("#m-n5")).to_be_focused()
    expect(page.locator("#detail")).to_contain_text("35.9%")
    page.keyboard.press("j")
    expect(page.locator("#m-n8")).to_be_focused()
    page.keyboard.press("k")
    expect(page.locator("#m-n5")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#detail-title")).to_be_focused()
    press_to(page, "Overrule this verdict")
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.type("jk? is just text here")
    expect(page.locator("#note")).to_have_value("jk? is just text here")
    expect(page.locator("#help")).not_to_be_visible()
    page.keyboard.press("Escape")  # leaves the field, and then the panel
    page.keyboard.press("Escape")
    expect(page.locator("#m-n5")).to_be_focused()
    expect(page.locator("#detail")).to_be_hidden()

    page.keyboard.press("?")
    expect(page.get_by_role("dialog")).to_be_visible()
    press_to(page, "", limit=1)
    page.get_by_label("Use single keys").focus()
    page.keyboard.press("Space")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_be_hidden()
    page.locator("#m-n5").focus()
    page.keyboard.press("j")  # turned off
    expect(page.locator("#m-n5")).to_be_focused()
    page.reload()
    page.keyboard.press("?")
    expect(page.locator("#help")).not_to_be_visible()


# What can go wrong ------------------------------------------------------------------------------------


def test_counts_while_working_and_a_cancel_that_works(start: Any, tmp_path: Path) -> None:
    report, data, setup, given = long_report(80)
    go_on = threading.Event()
    normal = answering(given)

    def reply(body: dict[str, Any]) -> Any:
        if not is_second(body) and "n51" in asked(body):
            go_on.wait(20)
        return normal(body)

    s: Screen = start(reply=reply)
    page = s.page
    for name, content in (("long.md", report), ("sales.csv", data), ("setup.yaml", setup)):
        (tmp_path / name).write_bytes(content)
    s.files(tmp_path / "long.md", tmp_path / "sales.csv", setup=tmp_path / "setup.yaml")
    page.get_by_role("button", name="Send to Claude").click()
    expect(page.locator("#progress")).to_contain_text("Reading sentences: 50 of 80")
    s.accessible("working")
    page.get_by_role("button", name="Cancel").click()
    expect(page.get_by_text("You stopped the check.")).to_be_visible()
    s.accessible("cancelled")
    go_on.set()
    # the late answer is thrown away, and the check can be sent again
    page.wait_for_timeout(300)
    page.reload()
    expect(page.get_by_text("You stopped the check.")).to_be_visible()
    page.get_by_role("button", name="Send to Claude").click()
    s.review()
    expect(page.locator("#summary")).to_contain_text("80 numbers")


def test_claude_can_not_be_reached(start: Any) -> None:
    s: Screen = start(reply=lambda body: httpx2.Response(529, json={"error": {"type": "x"}}))
    s.golden()
    s.page.get_by_role("button", name="Send to Claude").click()
    notice = s.page.get_by_text("The last try did not finish.")
    expect(notice).to_be_visible()
    expect(s.page.locator(".notice.bad")).to_contain_text("Try again later. Nothing was charged.")
    expect(s.page.locator(".notice.bad")).to_contain_text("Your files are safe")
    s.accessible("claude not reached")


def test_a_file_that_can_not_be_read(start: Any, tmp_path: Path) -> None:
    s: Screen = start()
    s.expected = ["422"]
    (tmp_path / "broken.docx").write_bytes(b"this is not a Word file")
    s.files(tmp_path / "broken.docx", FOLDER / "sales.csv")
    expect(s.page.get_by_role("heading", name="The files could not be read")).to_be_visible()
    expect(s.page.get_by_text("Nothing was sent, and your own files were not")).to_be_visible()
    expect(s.page.locator(".lead")).to_contain_text("broken.docx")
    s.accessible("unreadable")
    s.page.get_by_role("button", name="Delete the copies of these files").click()
    expect(s.page.get_by_text("None yet.")).to_be_visible()


def test_a_report_without_numbers(start: Any, tmp_path: Path) -> None:
    s: Screen = start()
    report = write(tmp_path, "letter.md", "# A letter\n\nThank you for a good year.")
    s.files(report, FOLDER / "sales.csv")
    expect(s.page.get_by_role("heading", name="No numbers were found")).to_be_visible()
    s.accessible("no numbers")


DATA = "shop,units\n" + "".join(f"S{i % 3},{i}\n" for i in range(9))


def only(status: str, reason: str) -> list[Any]:
    from .golden import recipe

    return [recipe("n1", None, status=status, reason=reason)]


def test_nothing_could_be_checked(start: Any, tmp_path: Path) -> None:
    s: Screen = start(reply=answering(only("not_in_data", "No table lists visitors.")))
    report = write(tmp_path, "r.md", "We had 12 visitors.")
    s.files(report, write(tmp_path, "d.csv", DATA))
    s.page.get_by_role("button", name="Send to Claude").click()
    expect(s.page.get_by_text("None of the numbers could be checked.")).to_be_visible()
    s.accessible("nothing checked")


def test_no_problems(start: Any, tmp_path: Path) -> None:
    from .golden import part, recipe

    s: Screen = start(reply=answering([recipe("n1", "value", part("sum", "units", table="d"))]))
    report = write(tmp_path, "r.md", "We sold 36 units.")
    s.files(report, write(tmp_path, "d.csv", DATA))
    s.page.get_by_role("button", name="Send to Claude").click()
    expect(s.page.get_by_text("Nothing to look at.")).to_be_visible()
    s.accessible("no problems")


def test_an_answer_with_a_mistake_in_it_is_explained_in_place(start: Any) -> None:
    s: Screen = start()
    s.expected = ["422"]
    s.golden()
    s.page.get_by_label("Stop before").fill("lots")
    s.page.get_by_role("button", name="Send to Claude").click()
    expect(s.page.get_by_role("alert")).to_contain_text("such as 1.00")
    s.accessible("mistake in a field")
    s.page.get_by_role("alert").get_by_role("button", name="Close").click()
    expect(s.page.get_by_role("alert")).to_be_empty()


def test_the_app_was_stopped(start: Any) -> None:
    s: Screen = start(signed_in=False)
    s.expected = ["ERR_CONNECTION_REFUSED", "Failed to load", "htmx:"]
    s.example()
    s.app.server.should_exit = True
    s.page.wait_for_timeout(700)
    s.page.locator("#m-n5").click()
    expect(s.page.get_by_role("alert")).to_contain_text("Your files are safe")


def test_links_work_once_and_pages_say_when_a_check_is_gone(start: Any) -> None:
    s: Screen = start(signed_in=False)
    s.expected = ["401", "404"]
    link = s.app.link()
    s.page.goto(link)
    s.page.wait_for_url(s.app.address + "/")
    s.page.goto(link)
    expect(s.page.get_by_role("heading", name="This link was already used")).to_be_visible()
    s.accessible("used link")
    s.page.goto(s.app.address + "/checks/AAAAAAAAAAAAAAAA")
    expect(s.page.get_by_role("heading", name="This check is not here")).to_be_visible()
    s.accessible("gone")
    s.context.clear_cookies()
    s.page.goto(s.app.address)
    expect(s.page.get_by_text("only opens from the link")).to_be_visible()
    s.accessible("no session")


# Exports and hostile files --------------------------------------------------------------------------


def saved_as(s: Screen, name: str, folder: Path) -> Path:
    with s.page.expect_download() as waiting:
        s.page.get_by_role("link", name=name, exact=True).click()
    path = folder / waiting.value.suggested_filename
    waiting.value.save_as(path)
    return path


def test_a_confirmed_term_is_agreed_in_next_months_check(start: Any, tmp_path: Path) -> None:
    s: Screen = start()
    s.golden()
    s.page.get_by_role("button", name="Send to Claude").click()
    s.review()
    s.page.get_by_role("link", name="Terms").click()
    s.page.locator("#terms li").first.get_by_role("button", name="Right").click()
    expect(s.page.locator("#terms li").first).to_contain_text("Confirmed by")
    s.page.get_by_role("link", name="Export", exact=True).first.click()
    expect(s.page.get_by_text("the 1 meaning you confirmed")).to_be_in_viewport()
    setup = saved_as(s, "Setup file", tmp_path)
    assert "confirmed_by" in setup.read_text()
    s.page.get_by_role("link", name="NumberCheck").click()
    s.files(FOLDER / "report.md", FOLDER / "sales.csv", setup=setup)
    s.page.get_by_role("button", name="Send to Claude").click()
    s.review()
    s.page.get_by_role("link", name="Terms").click()
    expect(s.page.locator("#terms")).to_contain_text("Agreed in the setup file by")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_exported_report_stands_on_its_own(start: Any, tmp_path: Path, theme: str) -> None:
    s: Screen = start(theme=theme)
    s.example()
    s.page.locator("#m-n8").click()
    s.page.get_by_text("Overrule this verdict").click()
    s.page.get_by_label("Why doesn't it hold?").fill("Checked by hand.")
    s.page.get_by_role("button", name="Overrule", exact=True).click()
    expect(s.page.get_by_text("Take the overruling back")).to_be_visible()
    path = saved_as(s, "Report", tmp_path)
    saved_as(s, "Table", tmp_path)
    saved_as(s, "Full record", tmp_path)
    asked: list[str] = []
    s.page.on("request", lambda r: asked.append(r.url))
    s.page.goto(path.as_uri())
    assert asked == [path.as_uri()]  # nothing else was loaded, not even from this computer
    expect(s.page.locator("#d-n8")).to_contain_text("Checked by hand.")
    s.page.locator("#m-n5").click()
    expect(s.page.locator("#d-n5")).to_be_in_viewport()
    s.page.locator("#d-n5").get_by_role("link", name="n5").click()
    expect(s.page.locator("#m-n5")).to_be_in_viewport()
    for size in SIZES.values():
        s.page.set_viewport_size({"width": size[0], "height": size[1]})
        s.accessible(f"export {size}")
    s.page.set_viewport_size({"width": 320, "height": 600})
    assert s.page.evaluate("document.documentElement.scrollWidth") <= 320


def test_hostile_files_do_nothing_in_a_real_browser(start: Any, tmp_path: Path) -> None:
    from .hostile import CASES

    s: Screen = start(reply=lambda body: message(json.dumps({"recipes": []})))
    dialogs: list[str] = []

    def dialog(d: Dialog) -> None:
        dialogs.append(d.message)
        d.dismiss()

    s.page.on("dialog", dialog)
    for name in (
        "markup in the report",
        "category values with instructions",
        "file and sheet names",
    ):
        case = CASES[name]
        s.page.goto(s.app.address)
        s.page.get_by_label("The report").set_input_files(
            FilePayload(name=case.name, mimeType="text/plain", buffer=case.content)
        )
        s.page.get_by_label("The data behind it").set_input_files(
            [FilePayload(name=n, mimeType="text/plain", buffer=c) for n, c in case.data]
        )
        s.page.get_by_role("button", name="Read the files").click()
        expect(s.page.get_by_role("heading", name="Before anything is sent")).to_be_visible()
        s.page.get_by_role("button", name="Send to Claude").click()
        s.review()
        s.page.locator(".paper .n").first.click()
        expect(s.page.locator("#detail-title")).to_be_visible()
        quiet = """() => window.hacked === undefined && !document.querySelector('main img, main iframe,'
            + ' main script, .paper [hx-post], .paper [onerror], .paper a[href^="javascript"]')"""
        assert s.page.evaluate(quiet), name
        path = saved_as(s, "Report", tmp_path)
        s.page.goto(path.as_uri())
        assert s.page.evaluate(quiet), name
    assert dialogs == []
    assert len(s.app.store.ids()) == 3  # and nothing was deleted


def test_nothing_of_a_report_stays_in_the_browser(start: Any) -> None:
    s: Screen = start()
    s.example()
    s.page.locator("#m-n5").click()
    expect(s.page.locator("#detail-title")).to_be_visible()
    s.page.go_back()
    s.page.go_forward()
    s.review()
    kept = s.page.evaluate(
        """async () => JSON.stringify([{...localStorage}, {...sessionStorage}, document.cookie,
            await caches.keys(), (await indexedDB.databases()).length])"""
    )
    local, session, *rest = json.loads(kept)
    assert (local, rest) == ({}, ["", [], 0])
    # htmx notes where it is: an address with an id that opens nothing without the session
    where = session.pop("htmx-current-path-for-history", "/")
    assert session == {} and re.fullmatch(r"/(checks/[\w-]{16})?", where)
    (cookie,) = s.context.cookies()
    assert cookie["httpOnly"] and cookie["sameSite"] == "Strict"


# Two tabs, and results that change --------------------------------------------------------------------


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_a_decision_about_an_earlier_result_is_shown_as_that(
    start: Any, tmp_path: Path, theme: str
) -> None:
    s: Screen = start(signed_in=False, theme=theme)
    page = s.page
    s.example()
    page.locator("#m-n8").click()
    page.get_by_role("button", name="Mark as reviewed").click()
    page.get_by_text("Overrule this verdict").click()
    page.get_by_label("Why doesn't it hold?").fill("Checked by hand.")
    page.get_by_role("button", name="Overrule", exact=True).click()
    expect(page.locator("#summary")).to_contain_text("You overruled 1.")
    page.get_by_role("link", name="Terms").click()
    page.locator("#terms li").first.get_by_role("button", name="Change").click()
    page.get_by_label("Column of condition 1").select_option("")
    page.get_by_role("button", name="Use this meaning").click()
    expect(page.locator("#summary")).to_contain_text("changed after the result was shown")
    expect(page.locator("#summary")).not_to_contain_text("You overruled")
    page.locator("#m-n8").click()
    flags = page.locator("#detail .flag", has_text="doesn't count for this one")
    expect(flags).to_have_count(2)
    expect(flags.last).to_contain_text("Checked by hand.")
    s.accessible("an earlier decision")
    page.goto(saved_as(s, "Report", tmp_path).as_uri())
    expect(page.locator("#d-n8")).to_contain_text("Checked by hand.")
    s.accessible("an earlier decision in the export")


def test_an_old_tab_sends_nothing_it_does_not_show(start: Any) -> None:
    s: Screen = start()
    s.expected = ["422"]
    s.golden()
    other = s.context.new_page()
    other.goto(s.page.url)
    other.get_by_role("switch", name="Send the values of product").click()
    expect(other.get_by_role("cell", name="its values are withheld")).to_be_visible()
    s.page.get_by_role("button", name="Send to Claude").click()
    expect(s.page.get_by_role("alert")).to_contain_text("This page is out of date")
    s.accessible("out of date")
    s.page.reload()
    s.page.get_by_role("button", name="Send to Claude").click()
    s.review()
    expect(s.page.locator("#more")).to_contain_text("sales.product")


# Every screen, both themes, three sizes --------------------------------------------------------------


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("size", list(SIZES))
def test_every_screen_is_accessible(start: Any, size: str, theme: str) -> None:
    s: Screen = start(size=size, theme=theme)
    page = s.page
    s.accessible("start")
    s.golden()
    page.get_by_text("Facts about this report").click()
    page.get_by_text("The instructions Claude gets").click()
    s.accessible("before sending")
    page.goto(s.app.address)
    s.example()
    s.accessible("review")
    page.locator("#m-n17").click()
    expect(page.locator("#detail-title")).to_be_visible()
    page.get_by_text("Show the rows for a").click()
    expect(page.get_by_role("cell", name="INV-013")).to_be_visible()
    page.get_by_text("Show the query").click()
    page.get_by_text("Overrule this verdict").click()
    s.accessible("a number")
    page.keyboard.press("Escape")
    page.evaluate("document.querySelectorAll('details').forEach((d) => { d.open = true; })")
    page.locator("[id^=change-]").first.click()
    page.wait_for_selector("form.change")
    s.accessible("terms and notes")
    page.locator("[data-help]").click()
    s.accessible("help")


@pytest.mark.parametrize("width", [320, 360, 1920])
def test_nothing_is_cut_off_at_any_width(start: Any, width: int) -> None:
    """320 px is a screen of 1280 px at 400% zoom."""
    s: Screen = start(signed_in=False)
    page = s.page
    page.set_viewport_size({"width": width, "height": 256 if width == 320 else 800})

    def fits(name: str) -> None:
        wide = page.evaluate("document.documentElement.scrollWidth")
        assert wide <= width, (name, wide)

    fits("start")
    page.get_by_role("button", name="Try the example").click()
    page.wait_for_url("**/checks/*")
    page.wait_for_load_state()
    fits("before")
    page.get_by_role("button", name="Check the numbers").click()
    s.review()
    fits("review")
    below = page.locator(".paper .n").evaluate_all(
        """all => all.filter(n => n.querySelector(".i").getBoundingClientRect().top
             > n.querySelector(".p").getBoundingClientRect().bottom - 6).map(n => n.id)"""
    )
    assert below == [], (width, below)  # each mark stands next to its number
    page.locator("#m-n11").click()
    expect(page.locator("#detail-title")).to_be_focused()
    expect(page.locator("#detail-title")).to_be_in_viewport()
    fits("number")
    page.get_by_role("button", name="Mark as reviewed").click()
    expect(page.locator("#reviewed")).to_have_attribute("aria-pressed", "true")
    if width < 990:
        page.get_by_role("button", name="Close").click()
    else:
        page.keyboard.press("Escape")
    expect(page.locator("#m-n11")).to_be_focused()


def test_a_thousand_numbers_stay_smooth(start: Any, tmp_path: Path) -> None:
    report, data, setup, given = long_report(1000)
    s: Screen = start(reply=answering(given))
    page = s.page
    for name, content in (("long.md", report), ("sales.csv", data), ("setup.yaml", setup)):
        (tmp_path / name).write_bytes(content)
    s.files(tmp_path / "long.md", tmp_path / "sales.csv", setup=tmp_path / "setup.yaml")
    page.get_by_label("Stop before").fill("50")
    page.get_by_role("button", name="Send to Claude").click()
    s.review(seconds=180)  # working out 1000 numbers takes a while on a small computer
    assert page.locator(".paper .n").count() == 1000
    # how long one key press takes, with everything it moves, measured in the page itself
    slowest = page.evaluate(
        """async () => {
          let slowest = 0;
          for (let i = 0; i < 15; i++) {
            const start = performance.now();
            document.dispatchEvent(new KeyboardEvent("keydown", {key: "j", bubbles: true}));
            await new Promise((done) => requestAnimationFrame(() => setTimeout(done, 0)));
            slowest = Math.max(slowest, performance.now() - start);
            await new Promise((done) => setTimeout(done, 60));
          }
          return slowest;
        }"""
    )
    assert slowest < 200, slowest


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("size", SIZES)
def test_the_website_works_and_is_accessible(chrome: Browser, size: str, theme: Any) -> None:
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

    folder = Path(__file__).parent.parent / "site"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(folder))) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        width, height = SIZES[size]
        context = chrome.new_context(
            viewport={"width": width, "height": height}, color_scheme=theme, reduced_motion="reduce"
        )
        page, trouble = context.new_page(), list[str]()
        page.on("pageerror", lambda e: trouble.append(str(e)))
        page.on("console", lambda m: trouble.append(m.text) if m.type == "error" else None)
        try:
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            expect(page.locator("#why-n8")).to_be_visible()
            page.get_by_role("button", name="87%").click()
            expect(page.locator(".why:visible")).to_have_count(1)
            expect(page.locator("#why-n23")).to_contain_text("No table holds customer satisfaction")
            assert page.evaluate("document.documentElement.scrollWidth - innerWidth") <= 0
            page.evaluate(AXE)
            found = page.evaluate(
                "(tags) => axe.run(document, {runOnly: {type: 'tag', values: tags}})", RULES
            )
            assert not [(v["id"], [n["target"] for n in v["nodes"]]) for v in found["violations"]]
        finally:
            context.close()
            server.shutdown()
        assert not trouble
