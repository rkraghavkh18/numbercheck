"""A finished check as a file to pass on or to keep: a web page, a table, or everything as JSON.

Each of them says which files were checked, with their SHA-256, by which version and model, when,
who confirmed or overruled what, and what was not read.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import unicodedata
from importlib.resources import files
from pathlib import PurePath

from pydantic import ValidationError

from . import limits
from .document import visible
from .engine import LABELS
from .errors import NumberCheckError
from .recipe import one_line
from .review import Earlier, standing
from .run import VERSION, CheckResult, Prepared, finish, prepare, sha256

_PLAIN = re.compile(r"[-+−]?[\d.,\s]+%?")
_COLUMNS = [
    "Kind", "Name", "In the report", "Result", "From the data", "Should be", "Likely cause",
    "Reason or note", "How it was worked out", "Where it stands", "Rows", "Decided by",
]  # fmt: skip


def file_name(result: CheckResult, ending: str) -> str:
    """A name for the download. Only letters, digits and dashes of the report's name are used."""
    stem = re.sub(r"[^A-Za-z0-9]+", "-", PurePath(result.report.name).stem).strip("-")[:60]
    return f"{stem or 'report'}-checked.{ending}"


def as_json(result: CheckResult) -> bytes:
    return result.model_dump_json(indent=1).encode()


# CSV ---------------------------------------------------------------------------------------------


def cell(text: str) -> str:
    """A cell that a spreadsheet can only show. Text that would start a formula gets an
    apostrophe in front, also behind a semicolon, where some countries' settings cut cells."""
    text = one_line(text, 5_000)
    if _PLAIN.fullmatch(text):
        return text

    def starts_formula(piece: str) -> bool:
        first = unicodedata.normalize("NFKC", piece.lstrip(" \"'")[:1])
        return first in ("=", "+", "-", "@") and first != ""

    pieces = text.split(";")
    return ";".join("'" + p if starts_formula(p) else p for p in pieces)


def _signed(who: str, when: str) -> str:
    return f"{who}, {when[:10]}" if who else ""


def _before(e: Earlier) -> str:
    """A decision that was about another result."""
    then = f" (it was “{e.result}”)" if e.result else ", as far as is known"
    return f"{e.what} by {_signed(e.who, e.at)}, before the result changed{then}"


def _rows(result: CheckResult, meaning: dict[str, str]) -> list[list[str]]:
    marks = standing(result.review.marks, result.figures)
    rows = []
    for f in result.figures:
        mark = marks.get(f.id)
        notes = [r for r in f.reasons if r not in f.headline]
        if f.verdict in ("check", "unchecked", "not_a_figure"):
            notes.insert(0, f.headline)
        notes += f.notes
        if f.changed_after_result:
            notes.append("Changed after the result was shown.")
        decided = []
        if mark and mark.overruled:
            notes.append(f"Overruled: {mark.overruled}")
            decided.append("overruled by " + _signed(mark.overruled_by, mark.overruled_at))
        if mark and mark.reviewed_by:
            decided.append("reviewed by " + _signed(mark.reviewed_by, mark.reviewed_at))
        for e in mark.earlier if mark else []:
            decided.append(_before(e))
            if e.note:
                notes.append(f"Overruled before the result changed: {e.note}")
        rows.append(
            ["number", f.id, f.text, LABELS[f.verdict], f.recalculated,
             f.right if f.verdict == "wrong" else "", f.cause, " ".join(notes), f.explanation,
             f.sentence, str(f.rows) if f.rows else "", "; ".join(decided)]
        )  # fmt: skip

    def about(kind: str, name: str, note: str, by: str = "") -> None:
        rows.append([kind, name, "", "", "", "", "", note, "", "", "", by])

    for t in result.review.terms:
        word = "changed by " if t.changed else "confirmed by "
        by = word + _signed(t.meaning.confirmed_by, t.meaning.confirmed_on)
        about("term", t.meaning.name, meaning[t.key], by)
    for i, d in enumerate(result.setup.definitions):
        by = _signed(d.confirmed_by, d.confirmed_on)
        about("term from the setup", d.name, meaning[f"setup {i}"], by and f"confirmed by {by}")
    for x in result.not_read or ["nothing; every part of the file was read"]:
        about("not read", "", x)
    for y in result.not_figures:
        about("not a figure", y.text, y.reason)
    for note in result.notices:
        about("note", "", note)
    about("report file", result.report.name, f"SHA-256 {result.report.sha256}")
    for file in result.data:
        about("data file", file.name, f"SHA-256 {file.sha256}")
    about("checked", "", result.created)
    about("tool", result.tool, result.version)
    about("read by", result.answers.source, result.answers.blindness)
    for model in result.answers.models:
        about("model", model, "")
    about("second read", "", "no" if result.answers.second is None else "yes")
    if result.withheld:
        about("held back", "", ", ".join(result.withheld))
    return rows


def as_csv(result: CheckResult) -> bytes:
    """One row for each number, then one for each term, file and other fact, in the same columns."""
    from .web.templating import meaning_text

    meaning = {t.key: meaning_text(t.meaning, result.setup) for t in result.review.terms}
    for i, d in enumerate(result.setup.definitions):
        meaning[f"setup {i}"] = meaning_text(d, result.setup)
    out = io.StringIO()
    writer = csv.writer(out, quoting=csv.QUOTE_ALL)
    writer.writerow(_COLUMNS)
    writer.writerows([cell(x) for x in row] for row in _rows(result, meaning))
    return b"\xef\xbb\xbf" + out.getvalue().encode()  # the mark makes Excel read it as UTF-8


# HTML --------------------------------------------------------------------------------------------


def as_html(result: CheckResult, prepared: Prepared) -> bytes:
    """One file without scripts and without anything loaded from elsewhere. Its own policy allows
    exactly its own styles and nothing else."""
    from .web.page import grouped, pages
    from .web.templating import environment, meaning_text

    static = files("numbercheck.web") / "static"
    style = "\n" + "".join((static / n).read_text("utf-8") for n in ("app.css", "export.css"))
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    review = result.review
    text = (
        environment()
        .get_template("export.html")
        .render(
            result=result,
            style=style,
            policy=f"default-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; form-action 'none'",
            blocks=grouped(pages(prepared.check)),
            report_kind=prepared.check.report.kind,
            figures={f.id: f for f in result.figures},
            marks=standing(review.marks, result.figures),
            terms=prepared.terms(result.answers, review),
            meaning=lambda d: meaning_text(d, result.setup),
            many_tables=len(prepared.check.tables) > 1,
            json_name=file_name(result, "json"),
        )
    )
    return text.encode()


# Checking a saved result again -----------------------------------------------------------------------


def read_result(content: bytes) -> CheckResult:
    if len(content) > limits.RESULT_BYTES:
        raise NumberCheckError("This file is too large to be a NumberCheck result.")
    try:
        return CheckResult.model_validate(json.loads(content))
    except (ValueError, RecursionError, ValidationError) as exc:
        raise NumberCheckError("This is not a NumberCheck result, or it is damaged.") from exc


def recheck(saved: CheckResult, report: tuple[str, bytes], data: list[tuple[str, bytes]]) -> list[str]:  # fmt: skip
    """Work everything out again from the files and the saved recipes, without Claude. Returns
    what is different now; an empty list means that nothing is."""
    changed = []
    if sha256(report[1]) != saved.report.sha256:
        changed.append(f"The report {visible(report[0])} is not the file that was checked.")
    given = {sha256(content): content for _, content in data}
    wanted = {f.sha256 for f in saved.data}
    changed += [
        f"The data file {visible(name)} is not one of the files that were used."
        for name, content in data
        if sha256(content) not in wanted
    ]
    changed += [
        f"The data file {visible(f.name)}, as it was then, is missing."
        for f in saved.data
        if f.sha256 not in given
    ]
    if changed:
        return changed
    # the saved names and order count, because tables are called after their files
    files = [(f.name, given[f.sha256]) for f in saved.data]
    prepared = prepare((saved.report.name, report[1]), files, saved.setup)
    try:
        prepared = Prepared(prepared.check, _held_back(saved, prepared))
        now = finish(prepared, saved.answers, saved.review)
    except NumberCheckError as exc:
        if saved.version == VERSION:
            return [f"The settings or the answers in the file were changed. {exc}"]
        raise NumberCheckError(
            f"This result was made by NumberCheck {one_line(saved.version, 30)}, and this is "
            f"{VERSION}. Use that version to check it again."
        ) from exc
    finally:
        prepared.close()
    return _differences(saved, now)


def _held_back(saved: CheckResult, prepared: Prepared) -> list[tuple[str, str]]:
    columns = {
        f"{t.name}.{c.name}": (t.name, c.name)
        for t in prepared.check.tables.values()
        for c in t.columns
    }
    return [columns.get(name, ("", name)) for name in saved.withheld]


def _differences(saved: CheckResult, now: CheckResult) -> list[str]:
    out = []
    then = {f.id: f for f in saved.figures}
    current = {f.id: f for f in now.figures}
    if list(then) != list(current) or len(saved.figures) != len(then):
        out.append("The list of numbers is not the same.")
    for id, f in current.items():
        old = then.get(id)
        if old is None or old == f:
            continue
        if old.verdict != f.verdict:
            out.append(
                f"{id} ({f.text}): the file says “{LABELS[old.verdict]}”, but it is "
                f"“{LABELS[f.verdict]}”. {f.headline}"
            )
        elif old.recalculated != f.recalculated or old.value != f.value:
            out.append(
                f"{id} ({f.text}): the file says the data gives {old.recalculated or 'nothing'}, "
                f"but it gives {f.recalculated or 'nothing'}."
            )
        else:
            out.append(f"{id} ({f.text}): the explanation in the file is not the one it gets now.")
    names = {
        "summary": "The summary", "not_figures": "The list of what is not a figure",
        "not_read": "The list of what was not read", "notices": "The notes",
        "questions": "The open questions", "withheld": "The list of held-back columns",
    }  # fmt: skip
    for field, words in names.items():
        if getattr(saved, field) != getattr(now, field):
            out.append(f"{words} in the file is not what it is now.")
    return out
