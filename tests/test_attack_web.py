"""Problems found in the web app, the MCP server, the command line and the exports. Every test here
fails on the code it was written against and passes once its problem is fixed."""

from __future__ import annotations

import csv
import functools
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from numbercheck import cli, export, home, jobs, limits, mcp_server, run
from numbercheck.claude import Reader
from numbercheck.definitions import Definition, term_key
from numbercheck.errors import NumberCheckError
from numbercheck.recipe import Part
from numbercheck.review import Review, TermDecision
from numbercheck.setup_file import read_setup

from .fake_claude import FakeClaude, answering
from .golden import FOLDER, part, recipe, recipes
from .web_tools import GOLDEN, Visitor, body_of, running

SHOPS = "k,qty\n" + "".join(f"a{i},{i}\n" for i in range(9))
TEXT = "We had 9 shops and sold 8 units."  # 36 units were sold, so 8 is wrong
HONEST = [
    recipe("n1", "value", part("count_rows", None)),
    recipe("n2", "value", part("sum", "qty")),
]
FITTED = recipe("n2", "value", part("max", "qty"))  # chosen after the result, so that 8 comes out
FILES = [("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"])]


@pytest.fixture(autouse=True)
def own_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("NUMBERCHECK_HOME", str(tmp_path / "home"))
    return tmp_path


def started(folder: Path, text: str = TEXT) -> str:
    (folder / "shops.md").write_text(text)
    (folder / "sales.csv").write_text(SHOPS)
    return mcp_server.start_check(str(folder / "shops.md"), [str(folder / "sales.csv")]).check_id


def uploaded(me: Visitor, *files: tuple[str, bytes], setup: bytes = b"") -> str:
    address = me.upload(files[0], *files[1:], setup=setup).headers["hx-redirect"]
    me.settle(address)
    return address


def table_row(me: Visitor, check: str, id: str) -> dict[str, str]:
    text = me.get(f"{check}/export/csv").text.lstrip("\ufeff")
    return next(r for r in csv.DictReader(io.StringIO(text)) if r["Name"] == id)


# What is sent -------------------------------------------------------------------------------------


def test_the_second_read_does_not_send_held_back_or_personal_values(own_home: Path) -> None:
    data = "day,client_group,salesperson,amount\n" + "".join(
        f"2026-05-{i:02},{group},{person},{i}00\n"
        for i, (group, person) in enumerate(
            [("Zenith Traders", "Asha Rao"), ("Other", "Ben Iyer")] * 8, 1
        )
    )
    setup = b"""amounts: {currency: INR, scale: units}
withhold: [client_group]
definitions:
- {name: key account sales, function: sum, column: amount,
   filters: [{column: client_group, op: '=', values: [Zenith Traders]}]}
- {name: founder sales, function: sum, column: amount,
   filters: [{column: salesperson, op: '=', values: [Asha Rao]}]}
"""
    report = b"Key account sales were INR 6,400. Founder sales were INR 6,400."
    answer = answering([
        recipe("n1", "value", part("sum", "amount", term="key account sales")),
        recipe("n2", "value", part("sum", "amount", term="founder sales")),
    ])  # fmt: skip
    sent: list[str] = []

    def reply(body: dict[str, Any]) -> Any:
        sent.append(json.dumps(body))
        return answer(body)

    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch, reply) as app:
        me = Visitor(app).enter()
        check = uploaded(me, ("r.md", report), ("sales.csv", data.encode()), setup=setup)
        assert "Zenith" not in me.get(check).text  # the page promises that it stays here
        assert me.post(f"{check}/send", max_cost="1", second="true").status == 204
        me.settle(check)
    assert len(sent) == 2
    assert not [name for name in ("Zenith Traders", "Asha Rao") if any(name in b for b in sent)]


def test_what_a_page_showed_is_what_its_button_sends(own_home: Path) -> None:
    sent: list[str] = []
    answer = answering(recipes())

    def reply(body: dict[str, Any]) -> Any:
        sent.append(json.dumps(body))
        return answer(body)

    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch, reply) as app:
        me = Visitor(app).enter()
        check = uploaded(me, *FILES, setup=GOLDEN["setup.yaml"])
        me.post(f"{check}/columns", table="sales", column="product")
        first_tab = me.get(check).text
        assert "Chairs&#34;" not in first_tab  # held back on this page
        me.post(f"{check}/columns", table="sales", column="product", send="true")  # another tab
        form = first_tab.split('class="send"')[1]
        hidden = dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form))
        me.post(f"{check}/send", max_cost="1", **hidden)
        me.settle(check)
    assert not any("Chairs" in b for b in sent)


def test_holding_back_while_claude_reads_does_not_lose_the_paid_answers(own_home: Path) -> None:
    arrived, go_on = threading.Event(), threading.Event()
    sent: list[str] = []
    answer = answering(recipes())

    def reply(body: dict[str, Any]) -> Any:
        sent.append(json.dumps(body))
        arrived.set()
        go_on.wait(15)
        return answer(body)

    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch, reply) as app:
        me = Visitor(app).enter()
        check = uploaded(me, *FILES, setup=GOLDEN["setup.yaml"])
        assert me.post(f"{check}/send", max_cost="1").status == 204
        assert arrived.wait(10) and "Chairs" in sent[0]
        me.post(f"{check}/columns", table="sales", column="product")  # from a second tab
        go_on.set()
        me.settle(check)
        page = me.get(check)
        assert page.status == 200, body_of(page)
        # it was sent, so no record may say that it was held back
        if 'id="review"' in page.text:
            assert json.loads(me.get(f"{check}/export/json").text)["withheld"] == []


def test_the_facts_stay_while_claude_reads_and_the_record_says_what_was_sent(
    own_home: Path,
) -> None:
    arrived, go_on = threading.Event(), threading.Event()
    answer = answering(recipes())

    def reply(body: dict[str, Any]) -> Any:
        arrived.set()
        go_on.wait(15)
        return answer(body)

    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch, reply) as app:
        me = Visitor(app).enter()
        check = uploaded(me, *FILES, setup=GOLDEN["setup.yaml"])
        me.post(f"{check}/send", max_cost="1")
        assert arrived.wait(10)
        got = me.post(f"{check}/facts", currency="USD")
        assert got.status == 422 and "Claude is reading this report right now" in body_of(got)
        # even if something else gets through, the paid answers stay with what they belong to
        with app.store.edit(check.rsplit("/", 1)[1]) as job:
            job.withheld = [("sales", "product")]
        go_on.set()
        me.settle(check)
        assert "24 correct, 7 wrong" in body_of(me.get(check))
        saved = json.loads(me.get(f"{check}/export/json").text)
    assert saved["withheld"] == [] and saved["setup"]["amounts"]["currency"] == "INR"


def test_nobody_else_reads_a_check_of_claude_code_or_of_the_api(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        id = started(own_home)
        for step, fields in (("send", {"max_cost": "1"}), ("columns", {"table": "sales", "column": "k"}),
                             ("facts", {"currency": "USD"})):  # fmt: skip
            got = me.post(f"/checks/{id}/{step}", **fields)
            assert got.status == 422 and "Claude Code is reading" in body_of(got), step
        check = uploaded(me, ("r.md", TEXT.encode()), ("sales.csv", SHOPS.encode()))
        with pytest.raises(ToolError, match="start_check"):  # it was not even sent yet
            mcp_server.submit_recipes(check.rsplit("/", 1)[1], HONEST)


# Labels and decisions -----------------------------------------------------------------------------


def test_starting_again_after_the_results_does_not_lose_the_label(own_home: Path) -> None:
    first = started(own_home)
    mcp_server.submit_recipes(first, HONEST)
    assert "1 wrong" in mcp_server.get_results(first).summary
    second = started(own_home)  # the same report and the same data
    mcp_server.submit_recipes(second, [HONEST[0], FITTED])
    told = mcp_server.get_results(second, only_problems=False).model_dump_json()
    assert "1 wrong" in told or re.search(r"after the result|earlier|already shown", told), told


def test_a_second_start_labels_only_what_is_calculated_in_another_way(own_home: Path) -> None:
    first, early = started(own_home), started(own_home)
    mcp_server.submit_recipes(first, HONEST)
    mcp_server.get_results(first)
    same = started(own_home)
    mcp_server.submit_recipes(same, HONEST)
    assert mcp_server.get_results(same).summary == "2 numbers: 1 correct, 1 wrong"
    # it was started before the first results, but read after them
    mcp_server.submit_recipes(early, [HONEST[0], FITTED])
    (changed,) = mcp_server.get_results(early).numbers
    assert (changed.id, changed.verdict, changed.changed_after_result) == ("n2", "Correct", True)
    store = jobs.JobStore()
    job = store.get(early)
    result = jobs.results(store.open(job), job)
    assert any("earlier check of this report" in note for note in result.notices)
    # the labelled one is no reason to leave the label out the next time
    store.delete(first)
    store.delete(same)
    third = started(own_home)
    mcp_server.submit_recipes(third, [HONEST[0], FITTED])
    assert mcp_server.get_results(third).numbers[0].changed_after_result
    # another report is another matter
    other = started(own_home, "We had 9 shops and sold 8 units. Thank you.")
    mcp_server.submit_recipes(other, [HONEST[0], FITTED])
    assert mcp_server.get_results(other).summary == "2 numbers: 2 correct"


def test_a_number_that_changes_with_another_one_is_labelled_too(own_home: Path) -> None:
    """The two ends of a range are one claim, and only another number makes a limit a limit."""
    id = started(own_home, "We sold 30-40 units. 4 shops sold more than 4 units.")
    low, high = (recipe(n, "value", part("sum", "qty")) for n in ("n1", "n2"))
    above = {"column": "qty", "op": ">", "values": [{"ref": "n4"}], "role": "slice"}
    limit = recipe("n4", None, status="condition")
    other = recipe("n2", "value", part("max", "qty"))
    mcp_server.submit_recipes(
        id, [low, other, recipe("n3", "value", part("count_rows", None)), limit]
    )
    before = {f.id: f.verdict for f in mcp_server.get_results(id, only_problems=False).numbers}
    assert before["n1"] == "Check the meaning" and before["n4"] == "Can't be checked"
    mcp_server.submit_recipes(id, [high])
    mcp_server.submit_recipes(id, [recipe("n3", "value", part("count_rows", None, above))])
    after = mcp_server.get_results(id, only_problems=False).numbers
    assert [f.verdict for f in after] == ["Correct", "Correct", "Correct", "Used as a limit"]
    assert all(f.changed_after_result for f in after)


def test_a_mark_stays_with_the_result_it_was_given_for(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        check = me.golden()
        me.post(f"{check}/numbers/n8/overrule", note="Credit note 17 is missing")
        me.post(f"{check}/numbers/n5/reviewed", done="true")
        assert "You overruled 1. 2 of 8 reviewed." in body_of(me.get(check))
        key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
        me.post(f"{check}/terms/{key}/change", function="sum", column="net_amount",
                combine="none", column0="status", op0="=", value0="Paid\nCancelled")  # fmt: skip
        page, detail = body_of(me.get(check)), body_of(me.get(f"{check}/numbers/n8"))
        assert "You overruled" not in page and "Overrule this verdict" in detail
        told = "That was about an earlier result and doesn't count for this one."
        assert told in detail and "It said: “Wrong: the data gives ₹63.0 lakh.”" in detail
        file = body_of(me.get(f"{check}/export/html"))
        assert told in file and "overruled by a person" not in file
        # with the first meaning back, the decision fits again
        me.post(f"{check}/terms/{key}/undo")
        assert "You overruled 1. 2 of 8 reviewed." in body_of(me.get(check))
        assert "earlier result" not in body_of(me.get(f"{check}/numbers/n8"))


@pytest.mark.parametrize("step", ["reviewed", "overrule"])
def test_a_page_that_is_out_of_date_decides_nothing(step: str, own_home: Path) -> None:
    fields = {"done": "true"} if step == "reviewed" else {"note": "Agreed"}
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        id = started(own_home)
        mcp_server.submit_recipes(id, HONEST)
        address = f"/checks/{id}/numbers/n2"
        shown = re.findall(r'name="seen" value="(\w+)"', me.get(address).text)
        assert len(shown) == 2 and shown[0] == shown[1]  # one in each form
        mcp_server.submit_recipes(id, [FITTED])
        got = me.post(f"{address}/{step}", seen=shown[0], **fields)
        assert got.status == 422 and "has changed since this page was opened" in body_of(got)
        assert app.store.get(id).review.marks == {}
        now = re.findall(r'name="seen" value="(\w+)"', me.get(address).text)[0]
        assert me.post(f"{address}/{step}", seen=now, **fields).status == 200


def test_right_is_only_said_to_the_meaning_that_was_shown(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        check = me.golden()
        key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
        me.post(f"{check}/terms/{key}/change", function="max", column="net_amount", combine="none")
        got = me.post(f"{check}/terms/{key}/right")  # from a tab that still shows the first one
        assert got.status == 422 and "changed in another tab" in body_of(got)


def test_a_check_of_an_earlier_version_still_opens(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        check = me.golden()
        me.post(f"{check}/numbers/n5/reviewed", done="true")
        me.post(f"{check}/numbers/n8/overrule", note="Agreed")
        file = app.store.folder / check.rsplit("/", 1)[1] / "job.json"
        old = json.loads(file.read_text())
        del old["answers"]["notes"]
        for mark in old["review"]["marks"].values():
            del mark["reviewed_result"], mark["overruled_result"]
        file.write_text(json.dumps(old))
        assert "You overruled 1. 2 of 8 reviewed." in body_of(me.get(check))
        # after a change nobody can know which result such a mark was about
        key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
        me.post(f"{check}/terms/{key}/change", function="max", column="net_amount", combine="none")
        assert "You overruled" not in body_of(me.get(check))
        assert "may be about an earlier one" in body_of(me.get(f"{check}/numbers/n8"))
        assert (
            "before the result changed, as far as is known"
            in table_row(me, check, "n8")["Decided by"]
        )
        # answers to a text that this version would not send any more are explained
        old["answers"]["fingerprint"] = "0" * 64
        file.write_text(json.dumps(old))
        got = me.get(check)
        assert got.status == 422 and "another version of NumberCheck" in body_of(got)


def test_a_review_does_not_pass_to_a_result_the_agent_changed_later(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        id = started(own_home)
        mcp_server.submit_recipes(id, HONEST)
        assert "Wrong" in me.get(f"/checks/{id}/numbers/n2").text
        me.get(f"/checks/{id}")
        me.post(f"/checks/{id}/numbers/n2/reviewed", done="true")
        mcp_server.submit_recipes(id, [FITTED])
        row = table_row(me, f"/checks/{id}", "n2")
    assert row["Result"] == "Correct"
    assert "reviewed by" not in row["Decided by"] or "before" in row["Decided by"], row


def test_an_overruling_does_not_pass_to_another_verdict(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "home", patch) as app:
        me = Visitor(app).enter()
        check = me.golden()
        me.post(f"{check}/numbers/n8/overrule", note="Credit note 17 is missing in the data")
        assert table_row(me, check, "n8")["Result"] == "Wrong"
        key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
        me.post(f"{check}/terms/{key}/change", function="sum", column="net_amount",
                combine="none", column0="status", op0="=", value0="Paid\nCancelled")  # fmt: skip
        row = table_row(me, check, "n8")
    assert row["Result"] == "Correct"
    assert "overruled by" not in row["Decided by"] or "Wrong" in " ".join(row.values()), row


def test_a_figure_changed_through_its_other_reading_is_labelled() -> None:
    data = "region,amount,refund\nNorth,100,10\nSouth,200,20\nNorth,50,5\nSouth,1,1\n"
    prepared = run.prepare(
        ("r.md", b"Net sales were INR 315 this year. Refunds came to INR 36."),
        [("sales.csv", data.encode())],
        read_setup(b"amounts: {currency: INR, scale: units}\n"),
    )
    refunds = part("sum", "refund", term="refunds")
    other = {
        "why": "It could mean refunds.",
        "formula": "value",
        "parts": [{**refunds, "name": "a"}],
    }
    answers = run.Answers(
        source="Claude API", blindness="blind", fingerprint=prepared.request.fingerprint(),
        recipes=[
            recipe("n1", "value", part("sum", "amount", term="net sales"), other_readings=[other]),
            recipe("n2", "value", refunds),
        ],
    )  # fmt: skip
    try:
        before = run.finish(prepared, answers).figures[0]
        term = next(t for t in prepared.terms(answers, Review()) if t.name == "refunds")
        meaning = term.meaning.model_copy(
            update={"column": "amount", "combine": "minus", "other_column": "refund"}
        )
        review = Review(terms=[TermDecision(key=term.key, meaning=meaning, changed=True)])
        after = run.finish(prepared, answers, review).figures[0]
    finally:
        prepared.close()
    assert (before.verdict, after.verdict) == ("wrong", "check")
    assert after.changed_after_result


def test_a_doubt_of_the_second_read_survives_a_change_of_another_reading() -> None:
    """It was about the main calculation, which is still the same."""
    data = "region,amount,refund\nNorth,100,10\nSouth,200,20\n"
    prepared = run.prepare(("r.md", b"We sold 300 units."), [("sales.csv", data.encode())])
    refunds = part("sum", "refund", term="refunds")
    other = {"why": "It could mean refunds.", "formula": "value", "parts": [refunds]}
    given = recipe("n1", "value", part("sum", "amount", term="units"), other_readings=[other])
    try:
        (question,) = prepared.second_request([given]).questions
        answers = run.Answers(
            source="Claude API", blindness="blind", fingerprint=prepared.request.fingerprint(),
            recipes=[given], second=[run.SavedOpinion(id="n1", key=question.key(), answer="different")],
        )  # fmt: skip
        assert run.finish(prepared, answers).figures[0].verdict == "check"
        key = term_key(Part.model_validate(refunds))
        meaning = Definition(name="refunds", table="sales", function="sum", column="amount")
        review = Review(terms=[TermDecision(key=key, meaning=meaning, changed=True)])
        after = run.finish(prepared, answers, review).figures[0]
    finally:
        prepared.close()
    assert (after.verdict, after.changed_after_result) == ("check", True)


def test_a_check_that_claude_code_changed_is_no_longer_called_blind(own_home: Path) -> None:
    """Such a change is refused, so “blind” stays true."""
    with (
        pytest.MonkeyPatch.context() as patch,
        running(own_home / "home", patch, answering(HONEST)) as app,
    ):
        me = Visitor(app).enter()
        check = uploaded(me, ("r.md", TEXT.encode()), ("sales.csv", SHOPS.encode()))
        me.post(f"{check}/send", max_cost="1")
        me.settle(check)
        id = check.rsplit("/", 1)[1]
        assert mcp_server.get_results(id).blindness == "blind"
        with pytest.raises(ToolError, match="takes no recipes from Claude Code"):
            mcp_server.submit_recipes(id, [FITTED])
        saved = json.loads(me.get(f"{check}/export/json").text)
    # it stays blind because nothing was changed
    assert saved["answers"]["blindness"] == "blind" and saved["answers"]["changed"] == []
    assert saved["figures"][1]["verdict"] == "wrong"


def _called_blind(d: Any) -> None:
    d["answers"]["blindness"], d["answers"]["source"] = "blind", "Claude API"


def _label_removed(d: Any) -> None:
    d["answers"]["changed"] = []
    d["figures"][1]["changed_after_result"] = False
    d["summary"]["changed_after_result"] = 0


@pytest.mark.parametrize(
    ("change", "told"), [(_called_blind, "blind"), (_label_removed, "after the result was shown")]
)
def test_recheck_does_not_vouch_for_the_label_or_the_blindness(
    change: Callable[[Any], None], told: str, own_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    id = started(own_home)
    mcp_server.submit_recipes(id, HONEST)
    mcp_server.get_results(id)
    mcp_server.submit_recipes(id, [FITTED])
    store = jobs.JobStore()
    job = store.get(id)
    saved = json.loads(export.as_json(jobs.results(store.open(job), job)))
    assert saved["summary"]["changed_after_result"] == 1
    change(saved)
    (own_home / "saved.json").write_text(json.dumps(saved))
    code = cli.main(
        ["recheck", str(own_home / "saved.json"), str(own_home / "shops.md"), str(own_home / "sales.csv")]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code != cli.OK or told in out, out  # noticed, or named as something it can't show


# The command line -----------------------------------------------------------------------------------


def test_an_old_output_encoding_does_not_lose_the_result(own_home: Path) -> None:
    """As on Windows with `numbercheck check … > result.txt`."""
    out = own_home / "r.json"
    done = subprocess.run(
        [sys.executable, "-m", "numbercheck.cli", "demo", "--json", str(out)],
        capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252"}, check=False,
    )  # fmt: skip
    assert b"Traceback" not in done.stderr, done.stderr[-200:]
    assert out.exists()


def test_a_sign_or_a_verdict_does_not_become_a_question_mark(own_home: Path) -> None:
    (own_home / "r.md").write_text("The balance was ₹−40.", encoding="utf-8")
    (own_home / "d.csv").write_text("k,balance\na,-12\nb,-30\n")
    prepared = run.prepare(
        ("r.md", (own_home / "r.md").read_bytes()),
        [("d.csv", (own_home / "d.csv").read_bytes())],
        read_setup(b"amounts: {currency: INR, scale: units}"),
    )
    answers = run.Answers(
        source="Claude API", blindness="blind", fingerprint=prepared.request.fingerprint(),
        recipes=[recipe("n1", "value", part("sum", "balance", table="d"))],
    )  # fmt: skip
    prepared.close()
    (own_home / "a.json").write_text(answers.model_dump_json())
    done = subprocess.run(
        [sys.executable, "-m", "numbercheck.cli", "check", *(str(own_home / n) for n in ("r.md", "d.csv")),
         "--currency", "INR", "--amounts-in", "units", "--replay", str(own_home / "a.json")],
        capture_output=True, env={**os.environ, "PYTHONIOENCODING": "cp1252"}, check=False,
    )  # fmt: skip
    out = done.stdout.decode("cp1252")
    assert re.search(r"(?m)^x Wrong +n1 +Rs -40$", out), out + done.stderr.decode("cp1252")
    assert "is only what this file says" in " ".join(out.split())  # a file can be edited


def paying(patch: pytest.MonkeyPatch) -> FakeClaude:
    fake = FakeClaude(answering(recipes()))
    patch.setattr(cli, "credentials_found", lambda: True)
    patch.setattr(cli, "Reader", functools.partial(Reader, client=fake.client()))
    return fake


def test_a_wrong_output_path_is_noticed_before_claude_is_paid(
    own_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = paying(monkeypatch)
    cli.main(
        ["check", str(FOLDER / "report.md"), str(FOLDER / "sales.csv"), "--yes",
         "--setup", str(FOLDER / "setup.yaml"), "--save-answers", str(own_home / "no" / "a.json")]
    )  # fmt: skip
    assert not fake.bodies or "33 numbers" in capsys.readouterr().out


def test_an_export_never_replaces_the_data_it_was_made_from(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paying(monkeypatch)
    data = own_home / "sales.csv"
    data.write_bytes(GOLDEN["sales.csv"])
    cli.main(
        ["check", str(FOLDER / "report.md"), str(data), "--yes", "--setup",
         str(FOLDER / "setup.yaml"), "--csv", str(data)]
    )  # fmt: skip
    assert data.read_bytes() == GOLDEN["sales.csv"]


@pytest.mark.parametrize("how", ["link", "capitals", "report", "setup", "twice", "folder"])
def test_an_output_that_can_not_be_right_is_refused_before_anything_is_sent(
    how: str, own_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = paying(monkeypatch)
    for name, content in GOLDEN.items():
        (own_home / name).write_bytes(content)
    (own_home / "link.csv").symlink_to(own_home / "sales.csv")
    if how == "capitals" and not (own_home / "SALES.CSV").exists():
        how = "link"  # here capitals make another file
    given = {
        "link": ["--csv", "link.csv"], "capitals": ["--csv", "SALES.CSV"],
        "report": ["--html", "report.md"], "setup": ["--save-answers", "setup.yaml"],
        "twice": ["--json", "new", "--html", "new"], "folder": ["--json", "."],
    }[how]  # fmt: skip
    options = [x if x.startswith("--") else str(own_home / x) for x in given]
    files = [str(own_home / n) for n in ("report.md", "sales.csv")]
    command = ["check", *files, "--setup", str(own_home / "setup.yaml"), "--yes", *options]
    assert cli.main(command) == cli.FAILED
    assert "--" in capsys.readouterr().err and not fake.bodies
    assert all((own_home / name).read_bytes() == content for name, content in GOLDEN.items())


def test_a_file_that_fails_does_not_take_the_result_with_it(
    own_home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paying(monkeypatch)

    def full(*_: Any) -> bytes:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(export, "as_json", full)
    names = [str(FOLDER / n) for n in ("report.md", "sales.csv")]
    code = cli.main(
        ["check", *names, "--yes", "--setup", str(FOLDER / "setup.yaml"),
         "--json", str(own_home / "r.json"), "--csv", str(own_home / "r.csv")]
    )  # fmt: skip
    printed = capsys.readouterr()
    assert code == cli.FAILED and "33 numbers: 24 correct" in printed.out
    assert "Full record was not written. No space left" in printed.err
    assert (own_home / "r.csv").exists()


def copies_in(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file() and p.stat().st_size > 1_000_000]


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_a_closed_terminal_removes_the_copies_at_once(name: str, own_home: Path) -> None:
    big, home = own_home / "big.csv", own_home / "home"
    big.write_text("invoice,amount\n" + "".join(f"INV-{i},{i}.50\n" for i in range(400_000)))
    (own_home / "r.md").write_text("Sales were 350.")
    command = [sys.executable, "-m", "numbercheck.cli", "check", str(own_home / "r.md"), str(big)]
    program = subprocess.Popen([*command, "--show-request"], stdout=subprocess.DEVNULL)
    end = time.monotonic() + 20
    while not copies_in(home):
        assert program.poll() is None and time.monotonic() < end
        time.sleep(0.01)
    program.send_signal(getattr(signal, name))
    program.wait(20)
    assert not list(home.glob("reading-*"))


def test_a_program_that_is_still_reading_keeps_its_copies(own_home: Path) -> None:
    left = home.root() / "reading-left"
    with home.reading_folder() as folder:
        assert folder.parent == home.root()
        (folder / "input").write_text("mine")
        left.mkdir()
        (left / "input").write_text("of a program that was killed")
        jobs.JobStore().delete_all()
        assert (folder / "input").read_text() == "mine" and not left.exists()
    assert not list(home.root().glob("reading-*"))


def test_data_that_is_too_large_for_the_memory_is_not_written_to_the_current_folder(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (own_home / "here").mkdir()
    monkeypatch.chdir(own_home / "here")
    monkeypatch.setattr(limits, "QUERY_MEMORY", "20MB")
    text = "k,note\n" + "".join(f"{i},a longer note about row {i}\n" for i in range(300_000))
    with pytest.raises(NumberCheckError, match="too much memory"):
        run.prepare(("r.md", TEXT.encode()), [("sales.csv", text.encode())])
    assert not list((own_home / "here").iterdir())


def test_files_can_be_read_where_the_home_can_not_be_written(
    own_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As with the demo in a container without a volume."""
    (own_home / "file").write_text("")
    monkeypatch.setenv("NUMBERCHECK_HOME", str(own_home / "file" / "home"))
    prepared = run.prepare(("r.md", TEXT.encode()), [("sales.csv", SHOPS.encode())])
    assert len(prepared.check.figures) == 2
    prepared.close()


def test_a_stopped_program_leaves_no_copy_of_the_data(own_home: Path) -> None:
    big, temporary = own_home / "big.csv", own_home / "tmp"
    temporary.mkdir()
    big.write_text("invoice,amount\n" + "".join(f"INV-{i},{i}.50\n" for i in range(400_000)))
    (own_home / "r.md").write_text("Sales were 350.")
    env = {**os.environ, "TMPDIR": str(temporary)}
    command = [sys.executable, "-m", "numbercheck.cli", "check", str(own_home / "r.md"), str(big)]
    program = subprocess.Popen([*command, "--show-request"], env=env, stdout=subprocess.DEVNULL)

    def copies() -> list[Path]:
        places = [*temporary.rglob("*"), *(own_home / "home").rglob("*")]
        return [p for p in places if p.is_file() and p.stat().st_size > 1_000_000]

    end = time.monotonic() + 20
    while not copies():
        assert program.poll() is None and time.monotonic() < end
        time.sleep(0.01)
    program.send_signal(signal.SIGTERM)  # closing the terminal or Claude Code does the same
    program.wait(10)
    time.sleep(3)  # the process that parses may still be at work
    again = "from numbercheck.web.server import App; App(0).store.delete_all()"
    subprocess.run([sys.executable, "-c", again], env=env, check=True)
    assert copies() == []


# Opening and uploading ------------------------------------------------------------------------------


def test_a_cookie_of_another_local_app_does_not_lock_the_user_out(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch) as app:
        me = Visitor(app).enter()
        got = me.ask("GET", "/", Cookie='prefs={"theme":"dark"}; ' + me.cookie)
    assert got.status == 200, body_of(got)


def test_our_own_name_on_a_strange_cookie_does_not_lock_the_user_out(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch) as app:
        me = Visitor(app).enter()
        name = me.cookie.split("=")[0]
        for others in (f"{name}=stale", 'a="open', "caf\xe9=1; =; ;;", f"{name}; x{name}=1"):
            assert me.ask("GET", "/", Cookie=f"{others}; {me.cookie}").status == 200, others
            assert me.ask("GET", "/", Cookie=others).status == 401, others


# Smaller things --------------------------------------------------------------------------------------


def test_what_is_said_about_the_files_does_not_tell_a_covered_figure(own_home: Path) -> None:
    """Claude Code gets these lines before it chooses a calculation."""
    (own_home / "r.md").write_text("Revenue was ₹4.57 crore, or 𝟒𝟓𝟕㉓.", encoding="utf-8")
    data = own_home / "plan 4.57 crore.csv"
    data.write_text("day 4.57 crore,sales\n" + "03/04/2026,5\n04/05/2026,6\n" * 15 + "Total,99\n")
    told = mcp_server.start_check(str(own_home / "r.md"), [str(data)])
    text = told.model_dump_json()
    assert told.notices and told.not_read and "Are the dates in" in text
    assert "4.57" not in text and "457" not in text and "𝟒" not in text and "㉓" not in text, text


def test_copies_that_no_page_shows_can_still_be_deleted(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch) as app:
        me = Visitor(app).enter()
        check = uploaded(me, ("r.md", b"We sold 5."), ("sales.csv", SHOPS.encode()))
        folder = app.store.folder / check.rsplit("/", 1)[1]
        (folder / "job.json").write_text("{")
        page = me.get("/")
        assert "1 earlier check can't be opened any more" in body_of(page)
        assert "/delete-everything" in page.text
        me.post("/delete-everything")
        assert not folder.exists() and "can't be opened" not in me.get("/").text


def test_half_a_character_in_a_setup_file_is_refused() -> None:
    with pytest.raises(NumberCheckError, match="not complete"):
        read_setup(b'company: "Meridian \\ud83d"\n')


def test_a_refused_recipe_does_not_tell_a_covered_figure(own_home: Path) -> None:
    (own_home / "r.md").write_text("Revenue was ₹4.57 crore.")
    data = own_home / "plan 4.57 crore.csv"
    data.write_text(SHOPS)
    id = mcp_server.start_check(str(own_home / "r.md"), [str(data)]).check_id
    text = mcp_server.get_hidden_report(id).text
    assert "4.57" not in text
    table = json.loads(re.findall(r'(?m)^Table (".*")$', text)[-1])
    slip = recipe("n1", "value", {**part("sum", "nothing"), "table": table})
    assert "4.57" not in mcp_server.submit_recipes(id, [slip]).refused["n1"]


def test_a_long_file_name_keeps_its_type(own_home: Path) -> None:
    name = "Quarterly business review " * 8 + ".md"  # 211 characters; file systems allow 255
    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch) as app:
        me = Visitor(app).enter()
        check = uploaded(me, (name, b"We sold 5."), ("sales.csv", SHOPS.encode()))
        assert me.get(check).status == 200, body_of(me.get(check))


def test_too_many_files_are_refused_with_the_reason(own_home: Path) -> None:
    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch) as app:
        me = Visitor(app).enter()
        months = [(f"m{i}.csv", SHOPS.encode()) for i in range(26)]
        got = me.upload(("r.md", b"We sold 5."), *months)
    assert "does not exist" not in body_of(got), body_of(got)


def test_a_limit_that_was_too_low_can_be_raised(own_home: Path) -> None:
    sent: list[Any] = []
    answer = answering(recipes())

    def reply(body: dict[str, Any]) -> Any:
        sent.append(body)
        return answer(body)

    with pytest.MonkeyPatch.context() as patch, running(own_home / "h", patch, reply) as app:
        me = Visitor(app).enter()
        check = uploaded(me, *FILES, setup=GOLDEN["setup.yaml"])
        me.post(f"{check}/send", max_cost="0.01")
        me.settle(check)
        assert sent == []  # nothing was asked, so there is nothing to protect from a second try
        assert me.post(f"{check}/send", max_cost="1").status == 204
