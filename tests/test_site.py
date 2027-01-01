"""The website in site/: it says what the program says, and loads nothing from anywhere else."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from lxml import html

from numbercheck.cli import main

ROOT = Path(__file__).parent.parent
SITE = ROOT / "site"
PAGE: Any = html.fromstring((SITE / "index.html").read_text(encoding="utf-8"))


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("demo")
    main(["demo", "--json", str(folder / "r.json"), "--html", str(folder / "r.html")])
    return folder


def test_the_marked_report_is_the_result_of_the_program(demo: Path) -> None:
    result = json.loads((demo / "r.json").read_text(encoding="utf-8"))
    figures = {f["id"]: f for f in result["figures"]}
    buttons = PAGE.xpath("//button[@data-why]")
    assert len(buttons) == 15
    for button in buttons:
        figure = figures[button.get("data-why")]
        assert button.text == figure["text"]
        assert button.get("class") == f"n {figure['verdict']}"
        (why,) = PAGE.xpath(f"//*[@id='why-{figure['id']}']")
        text = plain(why.text_content())
        for part in (figure["headline"], figure["cause"], figure["explanation"]):
            assert plain(part or "") in text, figure["id"]
    assert {figures[b.get("data-why")]["verdict"] for b in buttons} == {
        "correct", "wrong", "check", "unchecked", "limit",
    }  # fmt: skip


def test_the_full_example_is_the_export_of_today(demo: Path) -> None:
    def shown(path: Path) -> str:
        page: Any = html.fromstring(path.read_text(encoding="utf-8"))
        text = plain(page.text_content())
        return re.sub(
            r"\d{1,2} \w+ 20\d\d,? \d\d:\d\d( UTC)?|20\d\d-\d\d-\d\d[T ][\d:]+Z?", "", text
        )

    assert shown(SITE / "example.html") == shown(demo / "r.html")


def test_the_results_are_those_of_the_documents() -> None:
    results = (ROOT / "docs" / "RESULTS.md").read_text(encoding="utf-8")
    rows = [[plain(c.text_content()) for c in row] for row in PAGE.xpath("//tbody/tr")]
    named = {"NumberCheck": "**NumberCheck, one read**", "The same AI with the files": "Claude alone",
             "The same AI with Python": "Claude with Python"}  # fmt: skip
    assert [r[0] for r in rows] == list(named)
    for name, found, confirmed, cost in rows:
        (line,) = [
            x for x in results.split("## More data")[0].splitlines()
            if x.startswith(f"| {named[name]}") and "$" in x
        ]  # fmt: skip
        assert f"| {found} |" in line and f"| {confirmed} |" in line
        assert cost.removeprefix("about ") in line


@pytest.mark.parametrize("name", ["index.html", "example.html"])
def test_the_website_loads_nothing_from_elsewhere(name: str) -> None:
    page: Any = html.fromstring((SITE / name).read_text(encoding="utf-8"))
    (policy,) = page.xpath("//meta[@http-equiv='Content-Security-Policy']/@content")
    assert policy.startswith("default-src 'none'") and "unsafe" not in policy
    assert "http" not in policy and "base-uri 'none'" in policy and "form-action 'none'" in policy
    assert not page.xpath("//iframe|//form|//object|//embed|//script[not(@src)]")
    assert not page.xpath("//@*[starts-with(name(), 'on')]")
    for loaded in page.xpath("//script/@src|//img/@src|//link[@rel!='canonical']/@href"):
        assert (SITE / loaded).is_file(), loaded
    for link in page.xpath("//a/@href"):
        if link.startswith("#"):
            assert page.xpath(f"//*[@id='{link[1:]}']"), link
        else:
            assert link.startswith("https://") or (SITE / link).is_file(), link


def test_links_to_the_repository_lead_to_files_that_exist() -> None:
    start = "https://github.com/rkraghavkh18/numbercheck/blob/main/"
    links = [x for x in PAGE.xpath("//a/@href") if x.startswith(start)]
    assert len(links) >= 3
    for link in links:
        assert (ROOT / link.removeprefix(start)).is_file(), link
