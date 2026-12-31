"""Checks that are kept between steps, in ~/.numbercheck, readable by the owner only.

A file name from outside is only ever stored as text. Files are kept under names chosen here, and
a check is found only by an id that was made here.
"""

from __future__ import annotations

import datetime as dt
import filecmp
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePath
from typing import Literal

from pydantic import BaseModel, ValidationError

from .definitions import each_part, find, redefine
from .engine import reading_key, refs
from .errors import NumberCheckError
from .home import clear, lock, root
from .recipe import Part, Recipe, one_line
from .review import Review
from .run import Answers, CheckResult, Prepared, finish, now, prepare
from .setup_file import Setup

KEEP_DAYS = 30  # unless NUMBERCHECK_KEEP_DAYS says otherwise
KEEP_OPEN = 2
_open: OrderedDict[tuple[str, str], Prepared] = OrderedDict()
_opening = threading.Lock()  # guards the two dictionaries; reading files happens outside it
_reading: dict[tuple[str, str], threading.Lock] = {}
_ID = re.compile(r"[A-Za-z0-9_-]{16}")


class NoSuchCheck(NumberCheckError):
    """There is no check with this id."""


class Job(BaseModel):
    id: str
    created: str
    report_name: str
    data_names: list[str]
    setup: Setup
    withheld: list[tuple[str, str]] = []
    source: Literal["Claude API", "Claude Code"] = "Claude API"
    answers: Answers | None = None
    shown: bool = False  # someone has seen results, so later changes are labelled
    review: Review = Review()
    example: bool = False
    problem: str = ""  # why the last try to read the report did not finish

    def basis(self) -> str:
        """What decides, together with the files, what Claude would get. The files of a check
        never change, so a page with another basis is out of date."""
        text = json.dumps([self.setup.model_dump_json(), sorted(self.withheld)])
        return hashlib.sha256(text.encode()).hexdigest()


def home() -> Path:
    """Where checks are kept."""
    jobs = root() / "jobs"
    jobs.mkdir(mode=0o700, exist_ok=True)
    return jobs


def keep_days() -> int:
    given = os.environ.get("NUMBERCHECK_KEEP_DAYS", "").strip()
    if not given:
        return KEEP_DAYS
    if not re.fullmatch(r"[1-9]\d{0,3}", given):
        raise NumberCheckError("NUMBERCHECK_KEEP_DAYS needs a whole number of days, such as 30.")
    return int(given)


def _file_name(name: str) -> str:
    """The name on one line, not too long, and still with the ending that says what it is."""
    name = one_line(PurePath(name).name, 10_000)
    ending = PurePath(name).suffix[:20] if len(name) > 200 else ""
    return one_line(name, 200 - len(ending)) + ending


def _write(path: Path, content: bytes) -> None:
    """Readable by the owner only, and never half written."""
    handle, temporary = tempfile.mkstemp(dir=path.parent)  # created with mode 0600
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(content)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class JobStore:
    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or home()

    @staticmethod
    def valid(id: str) -> bool:
        return bool(_ID.fullmatch(id))

    def _path(self, id: str) -> Path:
        if not _ID.fullmatch(id):
            raise NoSuchCheck("There is no such check. It may have been deleted.")
        return self.folder / id

    def create(
        self,
        report: tuple[str, bytes],
        data: list[tuple[str, bytes]],
        setup: Setup,
        withheld: list[tuple[str, str]] | None = None,
        source: Literal["Claude API", "Claude Code"] = "Claude API",
        example: bool = False,
    ) -> Job:
        job = Job(
            id=secrets.token_urlsafe(12),
            created=now(),
            report_name=_file_name(report[0]),
            data_names=[_file_name(name) for name, _ in data],
            setup=setup,
            withheld=withheld or [],
            source=source,
            example=example,
        )
        folder = self._path(job.id)
        folder.mkdir(mode=0o700)
        try:
            _write(folder / "report", report[1])
            for i, (_, content) in enumerate(data):
                _write(folder / f"data{i}", content)
            self.save(job)
        except BaseException:  # such as a full disk; no page would show these copies
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return job

    def get(self, id: str) -> Job:
        try:
            return Job.model_validate_json((self._path(id) / "job.json").read_bytes())
        except FileNotFoundError as exc:
            raise NoSuchCheck("There is no such check. It may have been deleted.") from exc
        except (ValidationError, OSError) as exc:
            raise NumberCheckError("This check can't be opened any more.") from exc

    def save(self, job: Job) -> None:
        _write(self._path(job.id) / "job.json", job.model_dump_json().encode())

    @contextmanager
    def edit(self, id: str) -> Iterator[Job]:
        """Read, change and write a job while nobody else does. The web app and the MCP server
        can be two programs, so the lock is on a file."""
        folder = self._path(id)
        if not folder.is_dir():
            raise NoSuchCheck("There is no such check. It may have been deleted.")
        handle = os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            lock(handle)  # not on Windows; there a job is only edited by one program
            job = self.get(id)
            yield job
            self.save(job)
        finally:
            os.close(handle)  # which also gives the lock back

    def _key(self, job: Job) -> tuple[str, str]:
        return str(self._path(job.id)), job.basis()

    def peek(self, job: Job) -> Prepared | None:
        """The job's files, if they are open already."""
        with _opening:
            return _open.get(self._key(job))

    def open(self, job: Job) -> Prepared:
        """The job's files, read again unless they were opened just now. The caller must not
        close them: the last few stay open, because reading a million rows takes a while."""
        folder = self._path(job.id)
        key = self._key(job)
        with _opening:
            mine = _reading.setdefault(key, threading.Lock())
        try:
            with mine:  # two requests for one check read it once; other checks don't wait
                with _opening:
                    prepared = _open.get(key)
                if prepared is None:
                    prepared = self._read(job, folder)
                with _opening:
                    if not folder.is_dir():  # it was deleted meanwhile, so nothing of it is kept
                        return prepared
                    _open[key] = prepared
                    _open.move_to_end(key)
                    while len(_open) > KEEP_OPEN:
                        _open.popitem(last=False)
                return prepared
        finally:
            with _opening:
                if not mine.locked():
                    _reading.pop(key, None)

    def _read(self, job: Job, folder: Path) -> Prepared:
        return prepare(
            (job.report_name, (folder / "report").read_bytes()),
            [(name, (folder / f"data{i}").read_bytes()) for i, name in enumerate(job.data_names)],
            job.setup,
            job.withheld,
        )

    def delete(self, id: str) -> None:
        folder = self._path(id)
        if folder.is_symlink() or not folder.is_dir():
            raise NoSuchCheck("There is no such check. It may have been deleted.")
        with _opening:
            for key in [k for k in _open if k[0] == str(folder)]:
                del _open[key]
        shutil.rmtree(folder)

    def ids(self) -> list[str]:
        return sorted(
            p.name
            for p in self.folder.iterdir()
            if _ID.fullmatch(p.name) and p.is_dir() and not p.is_symlink()
        )

    def shown_before(self, job: Job) -> dict[str, set[str]]:
        """What other checks of the same report calculated for each number when they showed their
        results. A calculation that had the label then is left out."""
        report = self._path(job.id) / "report"
        out: dict[str, set[str]] = {}
        for id in self.ids():
            try:
                other = self.get(id)
                if id == job.id or not other.shown or other.answers is None:
                    continue
                if not filecmp.cmp(self._path(id) / "report", report, shallow=False):
                    continue
            except (NumberCheckError, OSError):  # it can't be opened, or was deleted just now
                continue
            for recipe in other.answers.recipes:
                known = out.setdefault(recipe.id, set())
                if recipe.id not in other.answers.changed:
                    known.add(_calculation(recipe, other.setup))
        return out

    def delete_all(self) -> int:
        ids = self.ids()
        for id in ids:
            self.delete(id)
        clear()
        return len(ids)

    def delete_old(self) -> int:
        """Remove checks that are too old, and what a program that was stopped has left. A check
        that can't be read is judged by its folder."""
        clear()
        limit = dt.datetime.now(dt.UTC) - dt.timedelta(days=keep_days())
        old = []
        for id in self.ids():
            try:
                created = dt.datetime.fromisoformat(self.get(id).created)
            except (NumberCheckError, ValueError):
                stamp = (self.folder / id).stat().st_mtime
                created = dt.datetime.fromtimestamp(stamp, dt.UTC)
            if created < limit:
                old.append(id)
        for id in old:
            self.delete(id)
        return len(old)


# Recipes that come in from Claude Code ------------------------------------------------------------


class Submitted(BaseModel):
    accepted: list[str]
    refused: dict[str, str]  # id: why
    still_needed: int
    next_needed: list[str]


SHOWN_BEFORE = (
    "An earlier check of this report had already shown its results when this one was read. Numbers "
    "that are calculated in another way than there have the label “changed after the result was shown”."
)


def submit(
    prepared: Prepared, job: Job, recipes: list[Recipe], before: dict[str, set[str]] | None = None
) -> Submitted:
    """Take recipes for a job. A recipe locks when it is accepted. Once results were shown, a
    new one is still possible, but it carries a label from then on. `before` holds what earlier
    checks of the same report have shown: a new start doesn't take the label away."""
    if job.source != "Claude Code" or (job.answers and job.answers.source != "Claude Code"):
        raise NumberCheckError(
            "This check is read through the Claude API, which sees no figure. So it takes no recipes "
            "from Claude Code. To read the report here, start a check with start_check."
        )
    before = before or {}
    figures = prepared.check.figures
    answers = job.answers or Answers(
        source="Claude Code",
        blindness="blindness requested, not guaranteed",
        fingerprint=prepared.request.fingerprint(),
        recipes=[],
    )
    known = {r.id: r for r in answers.recipes}
    accepted: dict[str, Recipe] = {}
    refused: dict[str, str] = {}
    for recipe in recipes:
        if recipe.id not in figures:
            refused[one_line(recipe.id, 20)] = "There is no such number in this report."
        elif recipe.id in accepted:
            refused[recipe.id] = "It was sent twice. The first one counts."
        elif recipe.id in known and not job.shown:
            refused[recipe.id] = "It is locked: a recipe for this number was already accepted."
        elif problem := _problem(prepared, recipe):
            refused[recipe.id] = problem
        else:
            accepted[recipe.id] = recipe
    changed = {
        id
        for id, recipe in accepted.items()
        if job.shown or (id in before and _calculation(recipe, job.setup) not in before[id])
    }
    if changed and not job.shown and SHOWN_BEFORE not in answers.notes:
        answers.notes.append(SHOWN_BEFORE)
    for id in changed & set(known):  # what points at a number decides whether it counts as a limit
        changed |= (refs(accepted[id]) ^ refs(known[id])) & set(figures)
    answers.changed = sorted({*answers.changed, *changed}, key=lambda i: int(i[1:]))
    known.update(accepted)
    answers.recipes = [known[i] for i in figures if i in known]
    answers.created = now()
    job.answers = answers
    missing = [i for i in figures if i not in known]
    return Submitted(
        accepted=list(accepted),
        refused=refused,
        still_needed=len(missing),
        next_needed=missing[:50],
    )


def _calculation(recipe: Recipe, setup: Setup) -> str:
    """The same for two recipes that calculate a number in the same way, whatever they call it."""

    def agreed(part: Part) -> Part:
        meaning = find(setup.definitions, part)
        return redefine(part, meaning, part.function) if meaning else part

    recipe = each_part(recipe, agreed)
    others = sorted(reading_key(r) for r in recipe.other_readings)
    return json.dumps([recipe.status, reading_key(recipe), recipe.direction, others])


def _problem(prepared: Prepared, recipe: Recipe) -> str:
    """What is wrong with the form of a recipe. Nothing here depends on the data's values, so it
    says nothing about the result. Names are given as Claude knows them, with figures covered."""
    if recipe.status != "calculate":
        return ""
    if recipe.formula is None:
        return "The status is calculate, but there is no formula."
    real = prepared.names.restore(recipe)

    def name(text: str) -> str:
        return one_line(prepared.cover.hide(text), 60)

    for part in [*real.parts, *(p for r in real.other_readings for p in r.parts)]:
        table = prepared.check.tables.get(part.table)
        if table is None:
            return f"There is no table “{name(part.table)}”."
        columns = [part.column, part.other_column, *(f.column for f in part.filters)]
        for column in columns:
            if column is not None and table.column(column) is None:
                return f"The table “{name(table.name)}” has no column “{name(column)}”."
    return ""


def results(prepared: Prepared, job: Job) -> CheckResult:
    """The results of a job, only once every number has a recipe: otherwise the first results
    could steer the recipes that are still missing."""
    given = {r.id for r in job.answers.recipes} if job.answers else set()
    missing = [i for i in prepared.check.figures if i not in given]
    if job.answers is None or missing:
        raise NumberCheckError(
            f"{len(missing)} numbers have no recipe yet: {', '.join(missing[:20])}. Results are "
            "shown when every number has one."
        )
    return finished(prepared, job, job.answers)


def finished(prepared: Prepared, job: Job, answers: Answers) -> CheckResult:
    """The files and the settings of a check stay as they are once it is answered. So when the
    answers don't fit any more, the program has changed."""
    if answers.fingerprint != prepared.request.fingerprint():
        raise NumberCheckError(
            "This check was read by another version of NumberCheck, which described the files to "
            "Claude in another way. Its answers can't be used any more. Start a new check with the "
            "same files."
        )
    return finish(prepared, answers, job.review)
