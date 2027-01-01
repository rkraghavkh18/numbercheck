"""The MCP server, talked to through the real protocol by an in-memory client."""

from __future__ import annotations

import asyncio
import html
import json
import re
import stat
import sys
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Coroutine
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters

from numbercheck import jobs, mcp_server
from numbercheck.errors import NumberCheckError
from numbercheck.mcp_server import server
from numbercheck.setup_file import Setup

from .golden import FOLDER, part, recipe, recipes, where

DATA = "k,qty\n" + "".join(f"a{i},{i}\n" for i in range(9))
GOOD = [
    recipe("n1", "value", part("count_rows", None)),
    recipe("n2", "value", part("sum", "qty")),
]


@pytest.fixture(autouse=True)
def own_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("NUMBERCHECK_HOME", str(tmp_path / "home"))
    return tmp_path


def alone[T](work: Coroutine[Any, Any, T]) -> T:
    """Run it in a thread of its own: a browser test in the same process keeps an event loop running."""
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, work).result()


def call(*steps: tuple[str, dict[str, Any]]) -> list[Any]:
    """Call tools one after another. "$id" becomes the id of the check. An error is its text."""

    async def run() -> list[Any]:
        out: list[Any] = []
        check_id = ""
        async with Client(server) as client:
            for name, args in steps:
                args = {k: check_id if v == "$id" else v for k, v in args.items()}
                result = await client.call_tool(name, args)
                if result.is_error:
                    out.append(getattr(result.content[0], "text", ""))
                    continue
                assert result.structured_content is not None
                out.append(result.structured_content)
                check_id = result.structured_content.get("check_id", check_id)
        return out

    return alone(run())


def files(
    folder: Path, text: str = "We had 9 shops and sold 36 units."
) -> tuple[str, dict[str, Any]]:
    (folder / "report.md").write_text(text)
    (folder / "sales.csv").write_text(DATA)
    return "start_check", {
        "report_path": str(folder / "report.md"), "data_paths": [str(folder / "sales.csv")]
    }  # fmt: skip


def sending(*given: Any) -> tuple[str, dict[str, Any]]:
    return "submit_recipes", {
        "check_id": "$id", "recipes": [r.model_dump(mode="json") for r in given]
    }  # fmt: skip


RESULTS: tuple[str, dict[str, Any]] = ("get_results", {"check_id": "$id"})


def test_only_a_person_can_confirm_overrule_or_delete() -> None:
    async def names() -> list[str]:
        async with Client(server) as client:
            return sorted(t.name for t in (await client.list_tools()).tools)

    assert alone(names()) == [
        "get_hidden_report", "get_results", "get_review_page", "start_check", "submit_recipes",
    ]  # fmt: skip


def test_the_command_speaks_the_protocol() -> None:
    """The real program, started the way Claude Code starts it."""

    async def run() -> int:
        command = StdioServerParameters(
            command=sys.executable, args=["-m", "numbercheck.cli", "mcp"]
        )
        async with Client(command) as client:
            return len((await client.list_tools()).tools)

    assert alone(run()) == 5


def test_the_golden_example_from_start_to_end() -> None:
    start = "start_check", {
        "report_path": str(FOLDER / "report.md"), "data_paths": [str(FOLDER / "sales.csv")],
        "setup_path": str(FOLDER / "setup.yaml"),
    }  # fmt: skip
    hidden = "get_hidden_report", {"check_id": "$id"}
    started, text, sent, results = call(start, hidden, sending(*recipes()), RESULTS)
    assert (started["numbers"], started["parts"]) == (33, 1)
    assert started["please_ask_the_user"] == []
    assert "₹[[n1]] crore" in text["text"]
    for figure in ("4.57", "39.5", "465.53", "24.75"):
        assert figure not in json.dumps([started, text], ensure_ascii=False)
    assert sent["still_needed"] == 0
    assert results["summary"].startswith("33 numbers: 24 correct, 7 wrong")
    assert results["blindness"] == "not guaranteed blind"
    assert [n["id"] for n in results["numbers"]] == [
        "n5", "n8", "n10", "n11", "n14", "n21", "n23", "n33",
    ]  # fmt: skip


def test_results_wait_until_every_number_has_a_recipe(own_home: Path) -> None:
    _, early, first, still, second, done = call(
        files(own_home), RESULTS, sending(GOOD[0]), RESULTS, sending(GOOD[1]), RESULTS
    )
    assert "2 numbers have no recipe yet" in early
    assert first["next_needed"] == ["n2"]
    assert "1 numbers have no recipe yet: n2" in still
    assert second["still_needed"] == 0
    assert done["summary"] == "2 numbers: 2 correct"


def test_recipes_lock_and_later_changes_are_labelled(own_home: Path) -> None:
    text = "We had 9 shops and sold 8 units."
    fitted = recipe("n2", "value", part("max", "qty"))  # chosen to match after seeing the result
    _, _, locked, before, changed, after = call(
        files(own_home, text), sending(*GOOD), sending(fitted), RESULTS, sending(fitted), RESULTS
    )
    assert locked["accepted"] == []
    assert "locked" in locked["refused"]["n2"]
    assert before["summary"] == "2 numbers: 1 correct, 1 wrong"
    assert before["numbers"][0]["changed_after_result"] is False
    assert changed["accepted"] == ["n2"]
    assert after["summary"] == "2 numbers: 2 correct, 1 changed after the result was shown"
    assert [(n["id"], n["changed_after_result"]) for n in after["numbers"]] == [("n2", True)]


def test_a_recipe_with_a_mistake_in_its_form_can_be_corrected(own_home: Path) -> None:
    bad = recipe("n2", "value", part("sum", "quantity"))
    stranger = recipe("n9", "value", part("sum", "qty"))
    _, sent, again = call(files(own_home), sending(GOOD[0], bad, stranger), sending(GOOD[1]))
    assert sent["accepted"] == ["n1"]
    assert "no column “quantity”" in sent["refused"]["n2"]
    assert "no such number" in sent["refused"]["n9"]
    assert again["still_needed"] == 0


def test_open_questions_are_for_the_user(own_home: Path) -> None:
    name, args = files(own_home, "Sales in Q2 FY27 were ₹5.")
    (own_home / "sales.csv").write_text("day,sales\n2026-07-01,5\n")
    first, second = call(
        (name, args),
        (name, {**args, "fiscal_year_starts": "April", "currency": "INR", "amounts_in": "units"}),
    )
    assert len(first["please_ask_the_user"]) == 3
    assert second["please_ask_the_user"] == []


@pytest.mark.parametrize("id", ["../../etc", "x", "", "aaaaaaaaaaaaaaaa", "a/../aaaaaaaaaaa"])
def test_an_id_that_was_not_made_here_opens_nothing(id: str) -> None:
    (answer,) = call(("get_results", {"check_id": id}))
    assert "no such check" in answer


def test_a_missing_file_is_explained(own_home: Path) -> None:
    (answer,) = call(("start_check", {"report_path": "/nope/r.md", "data_paths": ["/nope/d.csv"]}))
    assert "No such file" in answer


# Storage ----------------------------------------------------------------------------------------------


def test_checks_are_kept_where_only_the_owner_can_read(own_home: Path) -> None:
    call(files(own_home), sending(*GOOD))
    root = own_home / "home"
    found = [root, *root.rglob("*")]
    assert len(found) > 5
    for path in found:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o700 if path.is_dir() else 0o600), path


def test_a_file_name_is_never_used_as_a_path(own_home: Path) -> None:
    store = jobs.JobStore()
    job = store.create(
        ("../../evil.md", b"It was 5."), [("/etc/passwd.csv", DATA.encode())], Setup()
    )
    assert (job.report_name, job.data_names) == ("evil.md", ["passwd.csv"])
    names = sorted(p.name for p in (store.folder / job.id).iterdir())
    assert names == ["data0", "job.json", "report"]
    prepared = store.open(job)
    assert list(prepared.check.tables) == ["passwd"]
    assert store.open(job) is prepared  # kept open for the next step
    store.delete(job.id)
    with pytest.raises(FileNotFoundError):
        store.open(job)


def test_deleting() -> None:
    store = jobs.JobStore()
    kept, old, broken = (
        store.create(("r.md", b"5"), [("d.csv", b"a\n1\n")], Setup()) for _ in range(3)
    )
    old.created = "2020-01-01T00:00:00+00:00"
    store.save(old)
    (store.folder / broken.id / "job.json").write_text("{")
    assert store.delete_old() == 1
    assert store.ids() == sorted([kept.id, broken.id])
    store.delete(kept.id)
    with pytest.raises(NumberCheckError, match="no such check"):
        store.get(kept.id)
    assert store.delete_all() == 1
    assert store.ids() == []


def test_the_review_page_opens_without_a_key_in_the_conversation(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []

    def browser(address: str) -> bool:
        opened.append(address)
        return True

    monkeypatch.setattr(webbrowser, "open", browser)
    monkeypatch.setattr(mcp_server, "_app", None)
    start, args = files(own_home)
    given = {"recipes": [r.model_dump(mode="json") for r in GOOD]}
    _, _, page, nothing = call(
        (start, args), ("submit_recipes", {"check_id": "$id", **given}),
        ("get_review_page", {"check_id": "$id"}), ("get_review_page", {"check_id": "A" * 16}),
    )  # fmt: skip
    assert page["opened"] and "key" not in json.dumps(page)
    assert "no such check" in nothing
    # the browser gets the one-time link through a file that only the owner can read
    file = Path(opened[0].removeprefix("file://"))
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    link = re.search(r"url=([^\"]+)", file.read_text())
    assert link
    with urllib.request.urlopen(html.unescape(link.group(1))) as answer:  # noqa: S310
        assert page["address"].rsplit("/", 1)[1] in answer.read().decode()
        cookie = answer.headers["set-cookie"].split(";")[0]
    asked = urllib.request.Request(page["address"], headers={"Cookie": cookie})  # noqa: S310
    with urllib.request.urlopen(asked) as answer:  # noqa: S310
        assert "We had" in answer.read().decode()
    with pytest.raises(urllib.error.HTTPError):  # Claude Code itself has no way in
        urllib.request.urlopen(page["address"])  # noqa: S310


def test_held_back_values_do_not_come_out_with_the_results(tmp_path: Path) -> None:
    """Neither through a meaning that was agreed, nor through the likely cause of a mistake."""
    rows = [("Zenith Traders", 10), ("Orbit Foods", 30), ("Asha Stores", 5)] * 4
    data = "client,region,amount\n" + "".join(f"{c},North,{n}\n" for c, n in rows)
    (tmp_path / "sales.csv").write_text(data)
    (tmp_path / "r.md").write_text("Key account sales were INR 120. Sales in the North were 120.")
    (tmp_path / "setup.yaml").write_text(
        "amounts: {currency: INR, scale: units}\nwithhold: [client]\ndefinitions:\n"
        "- {name: key account sales, function: sum, column: amount,\n"
        "   filters: [{column: client, op: '=', values: [Zenith Traders]}]}\n"
    )
    answers = [
        recipe("n1", "value", part("sum", "amount", term="key account sales")),
        recipe("n2", "value", part("sum", "amount", where("region", "North"))),
    ]
    start = {
        "report_path": str(tmp_path / "r.md"),
        "data_paths": [str(tmp_path / "sales.csv")],
        "setup_path": str(tmp_path / "setup.yaml"),
    }
    out = call(
        ("start_check", start),
        ("submit_recipes", {"check_id": "$id", "recipes": [r.model_dump() for r in answers]}),
        ("get_results", {"check_id": "$id", "only_problems": False}),
    )
    told = json.dumps(out[2])
    assert "2 wrong" in told and "the figure for (a value" in told, told
    for name in ("zenith", "orbit", "asha stores"):
        assert name not in json.dumps(out).lower(), told
    assert "a value that is not shown" in told
    assert "North" in told  # what Claude wrote itself stays readable
