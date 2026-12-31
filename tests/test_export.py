"""Exports say what was checked and by whom, can't carry a script or a formula, and a saved result
can be worked out again without Claude."""

from __future__ import annotations

import csv
import io
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from numbercheck import cli, export
from numbercheck.errors import NumberCheckError
from numbercheck.review import Mark, Review
from numbercheck.run import CheckResult, Prepared, finish, prepare, read_answers
from numbercheck.setup_file import read_setup
from numbercheck.web.templating import when

from .golden import FOLDER

FILES = {n: (FOLDER / n).read_bytes() for n in ("report.md", "sales.csv", "setup.yaml")}
REPORT, DATA = ("report.md", FILES["report.md"]), [("sales.csv", FILES["sales.csv"])]


@pytest.fixture(scope="module")
def golden() -> tuple[Prepared, CheckResult]:
    """The example, reviewed: one term confirmed, one figure overruled, one marked as reviewed."""
    prepared = prepare(REPORT, DATA, read_setup(FILES["setup.yaml"]))
    answers = read_answers((FOLDER / "answers.json").read_bytes())
    term = prepared.terms(answers, Review())[0]
    signed = term.meaning.model_copy(
        update={"confirmed_by": "Asha <b>", "confirmed_on": "2026-10-02"}
    )
    review = Review.model_validate({
        "reviewer": "Asha",
        "terms": [{"key": term.key, "meaning": signed.model_dump(), "changed": False}],
        "marks": {
            "n8": Mark(overruled="=HYPERLINK(\"http://x\") <script>alert(1)</script>",
                       overruled_by="Asha", overruled_at="2026-10-02T10:00:00+00:00"),
            "n5": Mark(reviewed_by="Ben", reviewed_at="2026-10-03T10:00:00+00:00"),
        },
    })  # fmt: skip
    return prepared, finish(prepared, answers, review)


def test_every_export_says_what_was_checked_and_by_whom(
    golden: tuple[Prepared, CheckResult],
) -> None:
    prepared, result = golden
    checked = when(result.created)  # the page writes dates as people do
    assert re.fullmatch(r"\d{1,2} [A-Z][a-z]{2} 20\d\d", checked)
    for content, dates in (
        (export.as_json(result), (result.created[:10], "2026-10-02")),
        (export.as_csv(result), (result.created[:10], "2026-10-02")),
        (export.as_html(result, prepared), (checked, "2 Oct 2026", "3 Oct 2026")),
    ):
        text = content.decode()
        for wanted in (
            result.report.sha256, result.data[0].sha256, "0.1.0", "claude-opus-5-6",
            *dates, "Asha", "Ben", "HYPERLINK", "not guaranteed", "customer satisfaction",
        ):  # fmt: skip
            assert wanted.casefold() in text.casefold(), wanted
        assert re.search(r"not[ _]read", text, re.I)


# HTML ------------------------------------------------------------------------------------------------


def test_the_html_report_is_one_file_that_can_not_run_or_load_anything(
    golden: tuple[Prepared, CheckResult],
) -> None:
    text = export.as_html(golden[1], golden[0]).decode()
    assert "<script" not in text and "javascript:" not in text
    assert not re.search(r"\son\w+\s*=", re.sub(r"&\w+;", "", text))
    assert not re.search(r"""(?:src|href)=["'](?!#)""", text)
    assert "@import" not in text and "url(" not in text
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', text)
    assert policy and policy.group(1).startswith(
        "default-src &#39;none&#39;; style-src &#39;sha256-"
    )
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "Asha &lt;b&gt;" in text


def test_the_html_report_has_every_number_and_every_reason(
    golden: tuple[Prepared, CheckResult],
) -> None:
    text = export.as_html(golden[1], golden[0]).decode()
    for f in golden[1].figures:
        assert text.count(f'id="m-{f.id}"') == text.count(f'id="d-{f.id}"') == 1, f.id
    assert "digits swapped" in text and "numbercheck recheck report-checked.json" in text


# CSV -------------------------------------------------------------------------------------------------


def table(content: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))


def test_the_table_has_a_row_for_each_number_and_each_fact(
    golden: tuple[Prepared, CheckResult],
) -> None:
    rows = table(export.as_csv(golden[1]))
    numbers = [r for r in rows if r["Kind"] == "number"]
    assert [r["Name"] for r in numbers] == [f"n{i}" for i in range(1, 34)]
    n5 = numbers[4]
    assert (n5["Result"], n5["Should be"], n5["Likely cause"]) == (
        "Wrong",
        "35.9%",
        "digits swapped",
    )
    assert n5["Decided by"] == "reviewed by Ben, 2026-10-03"
    kinds = {r["Kind"] for r in rows}
    assert {"term", "report file", "data file", "tool", "model", "checked", "read by"} <= kinds
    assert None not in rows[0] and len({len(r) for r in rows}) == 1


@pytest.mark.parametrize(
    "text",
    [
        "=1+1", "+1+cmd|' /C calc'!A0", "-2+3+cmd|' /C calc'!A0", "@SUM(A1:A9)", "  =1+1", "\t=1+1",
        "\r\n=1+1", '"=1+1', "'=1+1", "＝1+1", "＋1", "＠SUM(1)", "a;=1+1", "a; =1+1", 'a;"=1+1',
        "=HYPERLINK(\"http://x\",\"y\")", "\u200b=1+1", "\ufeff=1+1",
    ],
)  # fmt: skip
def test_no_cell_can_become_a_formula(text: str) -> None:
    """Whether a program cuts cells at commas or, as in many countries, at semicolons."""
    line = io.StringIO()
    csv.writer(line, quoting=csv.QUOTE_ALL).writerow(["a", export.cell(text), "b"])
    for cut in (",", ";"):
        for piece in next(csv.reader(io.StringIO(line.getvalue()), delimiter=cut)):
            seen = piece.lstrip(' \t\r\n"\u200b\ufeff')
            assert not seen or seen[0] not in "=+-@＝＋－＠", (cut, piece)


@pytest.mark.parametrize(
    "text", ["-5.8%", "−5.8%", "+3", "₹4.57 crore", "(a − b) ÷ b", "", "1,23,456"]
)
def test_figures_stay_as_they_are(text: str) -> None:
    assert export.cell(text) == text


def test_the_overrule_note_and_the_report_text_are_neutral_in_the_table(
    golden: tuple[Prepared, CheckResult],
) -> None:
    for row in table(export.as_csv(golden[1])):
        for value in row.values():
            assert not value or value[0] not in "=+@", value


@pytest.mark.parametrize(
    ("report", "name"),
    [
        ("report.md", "report-checked.csv"),
        ('../../etc/pass"wd\r\nX: y.docx', "pass-wd-X-y-checked.csv"),
        ("提案.pdf", "report-checked.csv"),
        ("a" * 300 + ".md", "a" * 60 + "-checked.csv"),
    ],
)
def test_a_download_has_a_harmless_name(
    golden: tuple[Prepared, CheckResult], report: str, name: str
) -> None:
    changed = golden[1].model_copy(deep=True)
    changed.report.name = report
    assert export.file_name(changed, "csv") == name


# Recheck --------------------------------------------------------------------------------------------


def saved(result: CheckResult, change: Callable[[Any], None] = lambda d: None) -> CheckResult:
    content = json.loads(export.as_json(result))
    change(content)
    return export.read_result(json.dumps(content).encode())


def test_a_saved_result_comes_out_the_same(golden: tuple[Prepared, CheckResult]) -> None:
    assert export.recheck(saved(golden[1]), REPORT, DATA) == []
    # the file may have another name by now; what is in it counts
    assert export.recheck(saved(golden[1]), ("x.md", REPORT[1]), [("y.csv", DATA[0][1])]) == []


def _set(path: str, value: Any) -> Callable[[Any], None]:
    def change(content: Any) -> None:
        *way, last = path.split(".")
        for step in way:
            content = content[int(step)] if step.isdigit() else content[step]
        content[int(last) if last.isdigit() else last] = value

    return change


@pytest.mark.parametrize(
    ("change", "told"),
    [
        (
            _set("figures.4.verdict", "correct"),
            "n5 (39.5%): the file says “Correct”, but it is “Wrong”",
        ),
        (_set("figures.0.recalculated", "₹1"), "n1 (₹4.57 crore): the file says the data gives ₹1"),
        (_set("figures.0.explanation", "Trust me."), "the explanation in the file"),
        (_set("summary.wrong", 0), "The summary"),
        (_set("not_read", ["nothing important"]), "what was not read"),
        (_set("notices", ["all fine"]), "The notes"),
        (lambda d: d["figures"].pop(4), "The list of numbers"),
        (_set("answers.recipes.4.formula", "difference"), "n5"),
        (_set("answers.second", None), "n17"),
        (_set("setup.number_style", "western"), "n1"),
        (_set("withheld", ["sales.product"]), "were changed"),
        (_set("answers.fingerprint", "0" * 64), "were changed"),
    ],
)
def test_a_changed_result_is_noticed(
    golden: tuple[Prepared, CheckResult], change: Callable[[Any], None], told: str
) -> None:
    found = export.recheck(saved(golden[1], change), REPORT, DATA)
    assert any(told in x for x in found), found


def test_a_changed_file_is_noticed(golden: tuple[Prepared, CheckResult]) -> None:
    result = saved(golden[1])
    other = (REPORT[0], REPORT[1] + b" ")
    assert "not the file that was checked" in export.recheck(result, other, DATA)[0]
    data = [("sales.csv", DATA[0][1].replace(b"3150000.00", b"3150000.01"))]
    assert len(export.recheck(result, REPORT, data)) == 2  # one is new and one is missing
    assert (
        "not one of the files" in export.recheck(result, REPORT, [*DATA, ("b.csv", b"a\n1\n")])[0]
    )


def test_held_back_columns_and_changed_terms_survive(tmp_path: Path) -> None:
    prepared = prepare(REPORT, DATA, read_setup(FILES["setup.yaml"]), [("sales", "status")])
    answers = read_answers((FOLDER / "answers.json").read_bytes())
    answers.fingerprint, answers.second = prepared.request.fingerprint(), None
    term = prepared.terms(answers, Review())[0]
    changed = term.meaning.model_copy(update={"filters": [], "confirmed_by": "Asha"})
    review = Review.model_validate(
        {"terms": [{"key": term.key, "meaning": changed.model_dump(), "changed": True}]}
    )
    result = finish(prepared, answers, review)
    prepared.close()
    assert result.summary.changed_after_result
    assert export.recheck(saved(result), REPORT, DATA) == []


@pytest.mark.parametrize(
    "content", [b"", b"{}", b"[" * 100_000, b"\xff", b'{"format": 2}', b"null"]
)
def test_something_else_is_not_a_result(content: bytes) -> None:
    with pytest.raises(NumberCheckError, match="not a NumberCheck result"):
        export.read_result(content)


def test_an_older_version_is_named(golden: tuple[Prepared, CheckResult]) -> None:
    def old(content: Any) -> None:
        content["version"], content["answers"]["fingerprint"] = "0.0.1", "0" * 64

    with pytest.raises(NumberCheckError, match=r"made by NumberCheck 0\.0\.1"):
        export.recheck(saved(golden[1], old), REPORT, DATA)


def test_the_command_line_writes_and_rechecks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = {kind: tmp_path / f"r.{kind}" for kind in ("json", "html", "csv")}
    options = [x for kind, path in out.items() for x in (f"--{kind}", str(path))]
    assert cli.main(["demo", *options]) == cli.PROBLEMS
    assert out["html"].read_text().lstrip().startswith("<!doctype html>")
    assert out["csv"].read_bytes().startswith(b"\xef\xbb\xbf")
    files = [str(FOLDER / "report.md"), str(FOLDER / "sales.csv")]
    capsys.readouterr()
    assert cli.main(["recheck", str(out["json"]), *files]) == cli.OK
    assert "The same: 33 numbers" in capsys.readouterr().out
    text = out["json"].read_text().replace('"verdict": "wrong"', '"verdict": "correct"')
    out["json"].write_text(text)
    assert cli.main(["recheck", str(out["json"]), *files]) == cli.PROBLEMS
    assert "n5 (39.5%)" in capsys.readouterr().out
    assert cli.main(["recheck", files[0], *files]) == cli.FAILED
