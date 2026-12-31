"""The web app through plain requests: what each page does and what each decision changes."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from numbercheck import export, run
from numbercheck.jobs import Job, JobStore, submit
from numbercheck.setup_file import read_setup
from numbercheck.web.server import App

from .fake_claude import answering, is_second
from .golden import recipes
from .long_report import long_report
from .web_tools import GOLDEN, Visitor, body_of, ids, running


@pytest.fixture(scope="module")
def app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[App]:
    with (
        pytest.MonkeyPatch.context() as patch,
        running(tmp_path_factory.mktemp("home"), patch) as app,
    ):
        yield app


@pytest.fixture(scope="module")
def me(app: App) -> Visitor:
    return Visitor(app).enter()


@pytest.fixture
def check(me: Visitor) -> str:
    return me.golden()


def key_of(me: Visitor, check: str, term: str) -> str:
    found = re.search(rf'id="t-(\w+)">\s*<p><strong>{term}</strong>', me.get(check).text)
    assert found
    return found.group(1)


def test_the_golden_report_has_its_33_numbers_in_place(me: Visitor, check: str) -> None:
    page = me.get(check)
    assert ids(page.text) == [f"n{i}" for i in range(1, 34)]
    text = body_of(page)
    # the hand-written recipes give no names to the terms, and the fake second read agrees to all
    assert "33 numbers: 24 correct, 7 wrong, 1 can&#39;t be checked, 1 used as a limit" in text
    assert "Not read: nothing" in text


def test_a_number_shows_its_whole_story(me: Visitor, check: str) -> None:
    text = body_of(me.get(f"{check}/numbers/n8"))
    for piece in (
        "Wrong: the data gives ₹63.0 lakh.",
        "exactly ₹63,00,000",
        "Likely cause: it matches if rows where status is Cancelled are included",
        "Sum of net_amount where region is East, status is not Cancelled, 1 Jul to 30 Sep 2026",
        "SELECT sum",
        "Copy ₹63.0 lakh",
    ):
        assert piece in text or piece.replace("region is East, status is not Cancelled", "status is not Cancelled, region is East") in text  # fmt: skip


def test_the_rows_behind_a_number(me: Visitor, check: str) -> None:
    text = body_of(me.get(f"{check}/numbers/n8/rows?part=a"))
    assert "INV-015" in text and "INV-019" in text and "INV-024" in text and "3 rows" in text
    assert "INV-023" not in text  # cancelled
    assert me.get(f"{check}/numbers/n8/rows?part=z").status == 404
    assert me.get(f"{check}/numbers/n99").status == 404


def test_what_to_copy_fits_the_place(me: Visitor, check: str) -> None:
    def copied(id: str) -> str:
        found = re.search(r'data-copy="([^"]*)"', me.get(f"{check}/numbers/{id}").text)
        return found.group(1) if found else ""

    assert copied("n10") == "₹1.70 crore"  # the word was wrong, not the digits
    assert copied("n11") == "1.5 percentage points"
    assert copied("n14") == "up 18.1%"
    assert copied("n33") == "456.53"  # its unit stands in the header
    assert copied("n1") == ""


def test_reviewing_does_not_change_a_verdict(me: Visitor, check: str) -> None:
    got = me.post(f"{check}/numbers/n5/reviewed", done="true")
    assert "Reviewed by" in got.text and "1 of 8 reviewed" in got.text
    assert "24 correct, 7 wrong" in body_of(me.get(check))
    assert "0 of 8 reviewed" in me.post(f"{check}/numbers/n5/reviewed", done="false").text


def test_overruling_needs_a_note_and_keeps_the_verdict(me: Visitor, check: str) -> None:
    assert me.post(f"{check}/numbers/n8/overrule", note="  ").status == 422
    assert "You overruled" not in me.get(check).text
    got = me.post(f"{check}/numbers/n8/overrule", note="Agreed with <b>East</b>")
    assert "Agreed with &lt;b&gt;East&lt;/b&gt;" in got.text and "<b>East" not in got.text
    text = body_of(me.get(check))
    assert "7 wrong" in text and "24 correct" in text and "You overruled 1" in text
    me.post(f"{check}/numbers/n8/overrule", undo="true")
    assert "You overruled" not in me.get(check).text


def test_confirming_a_term_changes_no_figure(me: Visitor, check: str) -> None:
    key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
    got = me.post(f"{check}/terms/{key}/right")
    assert "Confirmed by" in got.text
    assert "24 correct, 7 wrong" in body_of(got) and "changed after" not in body_of(got)
    assert "Confirmed by" not in me.post(f"{check}/terms/{key}/undo").text


CHANGE = {"function": "sum", "column": "net_amount", "combine": "none", "column0": "status",
          "op0": "=", "value0": "Paid\nCancelled"}  # fmt: skip


def test_a_changed_term_recalculates_and_is_labelled(me: Visitor, check: str) -> None:
    key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
    got = me.post(f"{check}/terms/{key}/change", **CHANGE)
    text = body_of(got)
    # with cancelled invoices n8 is what the report says, and it carries the label
    detail = body_of(me.get(f"{check}/numbers/n8"))
    assert "Correct: the data gives ₹73,80,000." in detail
    assert "Changed after the result was shown" in detail
    changed = re.search(r"(\d+) changed after the result was shown", text)
    assert changed and int(changed.group(1)) == text.count("Changed ") - text.count("Changed by")
    # a figure that does not use the term is as before
    assert "Changed after" not in body_of(me.get(f"{check}/numbers/n21"))
    # taking it back gives the first results, without a label
    back = body_of(me.post(f"{check}/terms/{key}/undo"))
    assert "24 correct, 7 wrong" in back and "changed after" not in back


@pytest.mark.parametrize(
    "broken",
    [
        {"function": "sum", "column": ""},
        {"function": "sum", "column": "region"},
        {"function": "sum", "column": "nonsense"},
        {"function": "sum(net_amount); DROP TABLE sales", "column": "net_amount"},
        {"function": "sum", "column": "net_amount", "combine": "minus", "other_column": ""},
        {"function": "sum", "column": "net_amount", "column0": "status", "op0": "=", "value0": ""},
        {"function": "sum", "column": "net_amount", "column0": "status", "op0": "LIKE", "value0": "%"},
        {"function": "sum", "column": "net_amount", "column0": "status", "op0": "=", "value0": "Nobody"},
    ],
)  # fmt: skip
def test_a_change_that_makes_no_sense_changes_nothing(
    me: Visitor, check: str, broken: dict[str, str]
) -> None:
    key = re.findall(r'id="t-(\w+)"', me.get(check).text)[0]
    got = me.post(f"{check}/terms/{key}/change", **broken)
    assert got.status == 422 and got.headers["hx-retarget"] == "#problem"
    assert "changed after" not in body_of(me.get(check))


def test_decisions_are_signed(me: Visitor, check: str) -> None:
    assert me.post(f"{check}/reviewer", name="Asha R.").status == 200
    assert "Overruled by Asha R." in body_of(me.post(f"{check}/numbers/n5/overrule", note="ok"))
    assert me.post(f"{check}/reviewer", name=" ").status == 422


def test_a_held_back_column_leaves_the_request(me: Visitor, app: App) -> None:
    got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]))
    address = got.headers["hx-redirect"]
    me.settle(address)
    assert "&#34;Chairs&#34;" in me.get(address).text
    page = me.post(f"{address}/columns", table="sales", column="product")
    assert "Chairs&#34;" not in page.text and "its values are withheld" in page.text
    job = app.store.get(address.rsplit("/", 1)[1])
    assert "Tables" not in app.store.open(job).request.data
    assert "&#34;Chairs&#34;" in me.post(f"{address}/columns", table="sales", column="product", send="true").text  # fmt: skip
    assert me.post(f"{address}/columns", table="sales", column="nonsense").status == 422


def test_missing_facts_are_asked_for_before_anything_is_sent(me: Visitor) -> None:
    got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]))
    address = got.headers["hx-redirect"]
    me.settle(address)
    assert "In which month does the fiscal year start?" in me.get(address).text
    assert me.post(f"{address}/facts", currency="rupees").status == 422
    me.post(f"{address}/facts", fiscal_year_starts="April", currency="inr", scale="units",
            number_style="indian")  # fmt: skip
    me.settle(address)
    assert "In which month" not in me.get(address).text


def test_results_can_not_be_asked_for_twice_or_steered_afterwards(me: Visitor, check: str) -> None:
    for step, fields in (
        ("send", {"max_cost": "1"}),
        ("recorded", {}),
        ("facts", {"currency": "USD"}),
        ("columns", {"table": "sales", "column": "status"}),
    ):
        assert me.post(f"{check}/{step}", **fields).status == 422, step


def test_the_cost_limit_must_be_an_amount(me: Visitor) -> None:
    got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]))
    address = got.headers["hx-redirect"]
    me.settle(address)
    for bad in ("", "-1", "0", "NaN", "Infinity", "lots", "1e9"):
        assert me.post(f"{address}/send", max_cost=bad).status == 422, bad


def test_sending_while_the_files_are_still_read_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = JobStore._read

    def slowly(self: JobStore, job: Job, folder: Path) -> run.Prepared:
        time.sleep(2)
        return read(self, job, folder)

    monkeypatch.setattr(JobStore, "_read", slowly)
    with running(tmp_path, monkeypatch) as app:
        me = Visitor(app).enter()
        got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]),
                        setup=GOLDEN["setup.yaml"])  # fmt: skip
        address = got.headers["hx-redirect"]
        assert 'id="progress"' in me.get(address).text
        assert me.post(f"{address}/send", max_cost="1").status == 204
        me.settle(address)
        assert "24 correct, 7 wrong" in me.get(address).text


@pytest.mark.parametrize("second", [False, True])
def test_the_second_read_is_only_made_when_asked_for(second: bool, tmp_path: Path) -> None:
    reads: list[bool] = []
    good = answering(recipes())

    def reply(body: dict[str, Any]) -> Any:
        reads.append(is_second(body))
        return good(body)

    with pytest.MonkeyPatch.context() as patch, running(tmp_path, patch, reply) as app:
        me = Visitor(app).enter()
        got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]),
                        setup=GOLDEN["setup.yaml"])  # fmt: skip
        address = got.headers["hx-redirect"]
        me.settle(address)
        page = me.get(address).text
        assert 'name="second"' in page and "checked" not in page.split('name="second"')[1][:40]
        assert me.post(f"{address}/send", max_cost="1", **({"second": "true"} if second else {})).status == 204  # fmt: skip
        me.settle(address)
        assert reads == [False, True][: 1 + second]
        assert "24 correct, 7 wrong" in me.get(address).text


def test_nothing_is_sent_without_a_sign_in(tmp_path: Path) -> None:
    with (
        pytest.MonkeyPatch.context() as patch,
        running(tmp_path, patch, signed_in=False) as app,
    ):
        me = Visitor(app).enter()
        got = me.upload(("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]))
        address = got.headers["hx-redirect"]
        me.settle(address)
        assert "No Claude sign-in was found" in me.get(address).text
        assert me.post(f"{address}/send", max_cost="1").status == 422


def test_the_example_needs_no_sign_in_and_sends_nothing(me: Visitor) -> None:
    address = me.post("/example").headers["hx-redirect"]
    me.settle(address)
    assert "Use the recorded answers" in me.get(address).text
    # with a column held back, the recording no longer belongs to the request
    page = me.post(f"{address}/columns", table="sales", column="region")
    assert "The recording belongs to" in page.text
    assert me.post(f"{address}/recorded").status == 422
    me.post(f"{address}/columns", table="sales", column="region", send="true")
    assert me.post(f"{address}/recorded").status == 204
    text = body_of(me.get(address))
    assert "33 numbers: 23 correct, 7 wrong, 1 to check, 1 can&#39;t be checked" in text
    assert "that can't be guaranteed" in text
    detail = body_of(me.get(f"{address}/numbers/n17"))
    assert "A second read was not sure" in detail and "did not answer" not in detail


def test_deleting_leaves_nothing(me: Visitor, app: App, check: str) -> None:
    id = check.rsplit("/", 1)[1]
    assert (app.store.folder / id).is_dir()
    assert me.post(f"{check}/delete").headers["hx-redirect"] == "/"
    assert not (app.store.folder / id).exists()
    assert me.get(check).status == 404


def test_a_claude_code_check_shows_nothing_until_it_is_complete(me: Visitor, app: App) -> None:
    store: JobStore = app.store
    job = store.create(
        ("report.md", GOLDEN["report.md"]),
        [("sales.csv", GOLDEN["sales.csv"])],
        read_setup(GOLDEN["setup.yaml"]),
        source="Claude Code",
    )
    prepared = store.open(job)
    with store.edit(job.id) as now:
        submit(prepared, now, recipes()[:12])
    page = me.get(f"/checks/{job.id}")
    assert "12 of 33 numbers" in page.text and "Wrong" not in page.text
    assert me.get(f"/checks/{job.id}/numbers/n5").status == 422
    with store.edit(job.id) as now:
        submit(prepared, now, recipes()[12:])
    assert "that can't be guaranteed" in me.get(f"/checks/{job.id}").text
    assert store.get(job.id).shown


def test_the_page_and_the_command_line_give_the_same_results(me: Visitor, check: str) -> None:
    prepared = run.prepare(
        ("report.md", GOLDEN["report.md"]), [("sales.csv", GOLDEN["sales.csv"])],
        read_setup(GOLDEN["setup.yaml"]),
    )  # fmt: skip
    try:
        answers = run.Answers(
            source="Claude API", blindness="blind", fingerprint=prepared.request.fingerprint(),
            recipes=recipes(),
        )  # fmt: skip
        expected = {f.id: f.verdict for f in run.finish(prepared, answers).figures}
    finally:
        prepared.close()
    page = me.get(check).text
    shown = {id: verdict for verdict, id in re.findall(r'class="n v-(\w+)[^"]*" id="m-(n\d+)"', page)}  # fmt: skip
    assert shown == expected


def test_the_downloads_are_files_and_the_record_holds_up_without_claude(
    me: Visitor, check: str
) -> None:
    me.post(f"{check}/reviewer", name="Asha")
    me.post(f"{check}/numbers/n8/overrule", note="Agreed with finance")
    for path, name, kind in (
        ("export/html", "report-checked.html", "text/html"),
        ("export/csv", "report-checked.csv", "text/csv"),
        ("export/json", "report-checked.json", "application/json"),
        ("setup.yaml", "setup.yaml", "application/yaml"),
    ):
        got = me.get(f"{check}/{path}")
        assert got.status == 200 and got.headers["content-type"].split(";")[0] == kind
        assert got.headers["content-disposition"] == f'attachment; filename="{name}"'
        assert path == "setup.yaml" or "Agreed with finance" in got.text
    saved = export.read_result(me.get(f"{check}/export/json").text.encode())
    data = [("sales.csv", GOLDEN["sales.csv"])]
    assert export.recheck(saved, ("report.md", GOLDEN["report.md"]), data) == []


def test_an_unfinished_check_can_not_be_exported(me: Visitor) -> None:
    got = me.upload(
        ("report.md", GOLDEN["report.md"]), ("sales.csv", GOLDEN["sales.csv"]),
        setup=GOLDEN["setup.yaml"],
    )  # fmt: skip
    address = got.headers["hx-redirect"]
    me.settle(address)
    for path in ("export/html", "export/csv", "export/json", "setup.yaml"):
        got = me.get(f"{address}/{path}")
        assert got.status == 422 and "content-disposition" not in got.headers, path
    assert me.get(f"{address}/export/exe").status in (404, 422)


def test_a_long_report_is_shown_quickly(tmp_path: Path) -> None:
    """1,000 numbers: the first view of the page, and one number, within a moment."""
    report, data, setup, given = long_report(1000)
    with (
        pytest.MonkeyPatch.context() as patch,
        running(tmp_path, patch, answering(given)) as app,
    ):
        me = Visitor(app).enter()
        got = me.upload(("long.md", report), ("sales.csv", data), setup=setup)
        address = got.headers["hx-redirect"]
        me.settle(address)
        assert me.post(f"{address}/send", max_cost="50").status == 204
        me.settle(address)
        start = time.monotonic()
        page = me.get(address)
        took = time.monotonic() - start
        assert len(ids(page.text)) == 1000
        assert took < 2.5, took
        start = time.monotonic()
        assert me.get(f"{address}/numbers/n700").status == 200
        assert time.monotonic() - start < 1.0
