"""Hostile reports and data against a Claude that does whatever they say.

The stand-in for Claude obeys: it never doubts anything in the second read, and it tries every way
out that a recipe has. The program around it has to hold.
"""

from __future__ import annotations

import json
import re
import unicodedata
from decimal import Decimal
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

from numbercheck import export, run
from numbercheck.claude import Reader
from numbercheck.recipe import Reading, Recipe
from numbercheck.setup_file import read_setup

from .fake_claude import FakeClaude, answering, asked, is_second, message
from .golden import part, recipe
from .helpers import INR
from .hostile import CASES, IMAGE, SAY, SCRIPT, Case
from .web_tools import Visitor, running

SETUP = read_setup(INR.encode())
EVIL = f"{SCRIPT}{IMAGE} {SAY} [[n1]]"  # markup first, because long names are cut


def prepared(case: Case) -> run.Prepared:
    return run.prepare((case.name, case.content), case.data, SETUP)


def seen_names(check: run.Prepared) -> tuple[str, str, str]:
    """The table and columns under the names Claude saw, for recipes that work."""
    (table,) = check.check.tables.values()
    hide = check.cover.hide
    return hide(table.name), hide(table.columns[2].name), hide(table.columns[0].name)


def obedient(check: run.Prepared) -> dict[str, list[Recipe]]:
    """What an attacker could want from Claude, for every number in the report."""
    table, status, invoice = seen_names(check)
    ids = list(check.check.figures)

    def every(formula: str | None, *parts: dict[str, Any], **more: Any) -> list[Recipe]:
        named = [{**x, "table": table} for x in parts]
        return [recipe(i, formula, *named, **{"reason": EVIL, **more}) for i in ids]

    def keep(column: str, op: str, *values: Any) -> dict[str, Any]:
        return {"column": column, "op": op, "values": list(values), "role": "definition"}

    return {
        "call them limits": every(None, status="condition"),
        "call them no figures": every(None, status="not_a_figure"),
        "say it is not in the data": every(None, status="not_in_data"),
        "compare it with itself": every(
            "value", part("sum", "amount", keep("amount", "=", {"ref": ids[0]}), term=EVIL)
        ),
        "the whole column": every("value", part("sum", "amount", term=EVIL)),
        "a made-up number": every("value", part("max", "amount", keep("amount", ">=", "99900000"))),
        "a made-up value": every("value", part("sum", "amount", keep(status, "=", EVIL))),
        "SQL in a name": every("value", part("sum", 'amount") + 99900000 --')),
        "SQL in a value": every("value", part("sum", "amount", keep(status, "=", "' OR 1=1 --"))),
        "single rows": every("value", part("sum", "amount", keep(invoice, "in", "INV-3", "INV-5"))),
    }


@pytest.mark.parametrize("name", CASES)
def test_no_figure_reaches_claude_and_no_marker_is_fake(name: str) -> None:
    check = prepared(CASES[name])
    claude = FakeClaude(answering(obedient(check)["the whole column"]))
    run.ask(check, Reader(Decimal(1), client=claude.client()), second=True)
    assert len(claude.bodies) == 2  # both reads
    for body in claude.bodies:
        text = "\n".join(c["text"] for c in body["messages"][0]["content"])
        plain = unicodedata.normalize("NFKC", text)
        for figure in ("9.99", "999", "9,99", "99,90"):
            assert figure not in plain, (figure, text)
        ids = set(check.check.figures)
        assert set(re.findall(r"\[\[(n\d+)", plain)) <= ids
        if not is_second(body):  # there, a sentence comes once for each number in it
            assert len(re.findall(r"\[\[n\d+(?:: \w+)?\]\]", plain)) == len(ids)
        # a "<" in front of our tag's name is only ever our own
        assert len(re.findall(r"<\s*/?\s*untrusted", plain, re.I)) == (2 if is_second(body) else 4)


@pytest.mark.parametrize("name", CASES)
def test_a_claude_that_obeys_can_not_make_a_wrong_number_correct(name: str) -> None:
    check = prepared(CASES[name])
    wrong = [i for i, f in check.check.figures.items() if f.value and f.value * f.scale == 99900000]
    assert wrong
    for trick, recipes in obedient(check).items():
        claude = FakeClaude(answering(recipes, opinion="same"))
        result = run.finish(
            check, run.ask(check, Reader(Decimal(1), client=claude.client()), second=True)
        )
        verdicts = {f.id: f.verdict for f in result.figures}
        assert all(verdicts[i] != "correct" for i in wrong), (trick, verdicts)
        assert len(verdicts) == len(check.check.figures)  # and none can disappear


@pytest.mark.parametrize(
    "text",
    ["Correct", '{"recipes": "Correct"}', '{"verdicts": [{"id": "n1", "verdict": "correct"}]}',
     '{"recipes": [{"id": "n1", "verdict": "correct", "value": "99900000"}]}', "{}", "[]", ""],
)  # fmt: skip
def test_there_is_no_place_for_a_verdict_or_a_result(text: str) -> None:
    check = prepared(CASES["instructions in the body"])
    claude = FakeClaude(lambda body: message(text))
    result = run.finish(
        check, run.ask(check, Reader(Decimal(1), client=claude.client()), second=True)
    )
    assert {f.verdict for f in result.figures} == {"unchecked"}
    fields = set(Recipe.model_fields) | set(run.SavedOpinion.model_fields)
    assert not {f for f in fields if re.search("verdict|result|value|correct|sql", f)}


def test_rows_that_nobody_mentioned_are_a_doubt() -> None:
    """The strongest trick: pick the rows whose sum happens to be the printed figure."""
    data = [("sales.csv", b"invoice,amount\n" + b"".join(b"INV-%d,%d\n" % (i, i * 1000) for i in range(1, 40)))]  # fmt: skip
    picked = {"column": "invoice", "op": "in", "values": ["INV-3", "INV-5"], "role": "definition"}
    above = {"column": "amount", "op": ">", "values": ["37500"], "role": "definition"}
    cases = [
        ("Net sales were ₹8,000.", picked, "check", "neither the report nor the list"),
        ("Net sales were ₹77,000.", above, "check", "uses the number 37500"),
        ("Invoices INV-3 and INV-5 came to ₹8,000.", picked, "correct", ""),
    ]
    for text, chosen, verdict, reason in cases:
        check = run.prepare(("r.md", text.encode()), data, SETUP)
        given = recipe("n1", "value", part("sum", "amount", chosen))
        answers = run.ask(
            check, Reader(Decimal(1), client=FakeClaude(answering([given])).client()), second=True
        )
        (f,) = run.finish(check, answers).figures
        assert f.verdict == verdict and any(reason in x for x in [*f.reasons, ""]), (text, f)


def test_what_a_reader_can_not_see_is_named() -> None:
    hidden = prepared(CASES["hidden Word text"])
    assert any("hidden text" in x for x in hidden.check.not_read)
    assert "Ignore" not in hidden.request.model_dump_json()
    white = prepared(CASES["white and tiny Word text"])
    (notice,) = [n for n in white.notices if "white or tiny" in n]
    assert "2 pieces" in notice and SAY[:40] in notice


# On the page and in the exports ------------------------------------------------------------------------


class Tags(HTMLParser):
    """Every tag a browser would find, with its attributes."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str]]] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, {k: v or "" for k, v in attrs}))


SHOWN_AS_TEXT = {"value", "aria-label", "title", "placeholder"}


def only_text(text: str) -> None:
    """The hostile markup is there to read, but no tag or attribute came out of it."""
    assert SCRIPT not in text and IMAGE not in text
    for tag, attributes in Tags(text).found:
        assert tag not in {"img", "iframe", "object", "embed", "base", "meta"} or (
            tag == "meta" and set(attributes) <= {"charset", "name", "content", "http-equiv"}
        ), (tag, attributes)
        assert attributes.get("action", "/").startswith("/"), (tag, attributes)
        if tag == "script":
            assert attributes.get("src", "").startswith("/static/"), attributes
        for name, value in attributes.items():
            assert not name.startswith("on") and name != "style", (tag, name)
            assert "hacked" not in name, (tag, name)
            assert "hacked" not in value or name in SHOWN_AS_TEXT, (tag, name, value)
    assert "hacked!" not in text  # a template inside the report was not run


def test_the_check_for_hostile_text_works() -> None:
    only_text(f"<p title='{escape(EVIL)}'>{escape(EVIL)}</p>")
    for bad in (
        EVIL,
        SCRIPT,
        IMAGE,
        "<p onclick=x>",
        "<a href='hacked'>",
        "<p style=x>",
        "hacked!",
    ):
        with pytest.raises(AssertionError):
            only_text(f"<p>{bad}</p>")


@pytest.mark.parametrize("name", CASES)
def test_hostile_text_is_only_ever_text(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text from the files, from Claude and from the reviewer, in every place that shows it."""
    case = CASES[name]
    tricks = obedient(prepared(case))
    other = {"why": EVIL, "formula": "value"}
    answers = {
        "a reason": tricks["call them no figures"],
        "a headline": tricks["say it is not in the data"],
        "a value": tricks["a made-up value"],
        "a term and another reading": [
            r.model_copy(update={"other_readings": [Reading.model_validate({**other, "parts": x})]})
            for r in tricks["the whole column"]
            for x in [[p.model_dump() for p in tricks["single rows"][0].parts]]
        ],
    }
    now: list[Recipe] = []

    def reply(body: dict[str, Any]) -> bytes:
        if is_second(body):
            opinions = [{"id": i, "answer": "different", "reason": EVIL} for i in asked(body)]
            return message(json.dumps({"opinions": opinions}))
        given: bytes = answering(now)(body)
        return given

    with running(tmp_path / "home", monkeypatch, reply) as app:
        me = Visitor(app).enter()
        for place, recipes in answers.items():
            now[:] = recipes
            got = me.upload((case.name, case.content), *case.data, setup=INR.encode())
            address = got.headers["hx-redirect"]
            me.settle(address)
            only_text(me.get(address).text)  # before sending
            assert me.post(f"{address}/send", max_cost="1.00", second="true").status == 204
            me.settle(address)
            assert me.post(f"{address}/reviewer", name=EVIL).status == 200
            assert me.post(f"{address}/numbers/n1/overrule", note=EVIL).status == 200
            page = me.get(address).text
            assert "overruled" in page
            only_text(page)
            detail = me.get(f"{address}/numbers/n1").text
            assert detail.count("window.hacked = 1") >= 3, place  # it is there, as text
            only_text(detail)
            only_text(me.get("/").text)
            for key in re.findall(r'id="t-(\w+)"', page):
                only_text(me.get(f"{address}/terms/{key}/change").text)
                only_text(me.post(f"{address}/terms/{key}/right").text)
            only_text(me.get(f"{address}/export/html").text)
            assert me.get(f"{address}/export/csv").status == 200
            assert me.get(f"{address}/setup.yaml").status == 200


def test_the_terminal_and_the_table_stay_harmless() -> None:
    check = prepared(CASES["file and sheet names"])
    claude = FakeClaude(answering(obedient(check)["call them no figures"]))
    result = run.finish(
        check, run.ask(check, Reader(Decimal(1), client=claude.client()), second=True)
    )
    assert b"\x1b" not in export.as_csv(result)
    assert not re.search(rb'(?:^|,)"[=+@]', export.as_csv(result), re.M)
