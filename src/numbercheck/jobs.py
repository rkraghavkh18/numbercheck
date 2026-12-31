"""Checks that are kept between steps, in ~/.numbercheck, readable by the owner only.

A file name from outside is only ever stored as text. Files are kept under names chosen here, and
a check is found only by an id that was made here.
"""

from __future__ import annotations

import datetime as dt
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

from .errors import NumberCheckError
from .recipe import Recipe, one_line
from .review import Review
from .run import Answers, CheckResult, Prepared, finish, now, prepare
from .setup_file import Setup

KEEP_DAYS = 30  # unless NUMBERCHECK_KEEP_DAYS says otherwise
KEEP_OPEN = 2
_open: OrderedDict[tuple[str, str, str], Prepared] = OrderedDict()
_opening = threading.Lock()  # guards the two dictionaries; reading files happens outside it
_reading: dict[tuple[str, str, str], threading.Lock] = {}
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


def home() -> Path:
    """Where checks are kept. Only the owner may look inside."""
    path = Path(os.environ.get("NUMBERCHECK_HOME") or Path.home() / ".numbercheck")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    jobs = path / "jobs"
    jobs.mkdir(mode=0o700, exist_ok=True)
    return jobs


def keep_days() -> int:
    given = os.environ.get("NUMBERCHECK_KEEP_DAYS", "").strip()
    if not given:
        return KEEP_DAYS
    if not re.fullmatch(r"[1-9]\d{0,3}", given):
        raise NumberCheckError("NUMBERCHECK_KEEP_DAYS needs a whole number of days, such as 30.")
    return int(given)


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


def _lock_file(handle: int) -> None:
    try:
        import fcntl
    except ImportError:  # Windows has no fcntl; there a job is only edited by one program
        return
    fcntl.flock(handle, fcntl.LOCK_EX)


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
            report_name=one_line(PurePath(report[0]).name, 200),
            data_names=[one_line(PurePath(name).name, 200) for name, _ in data],
            setup=setup,
            withheld=withheld or [],
            source=source,
            example=example,
        )
        folder = self._path(job.id)
        folder.mkdir(mode=0o700)
        _write(folder / "report", report[1])
        for i, (_, content) in enumerate(data):
            _write(folder / f"data{i}", content)
        self.save(job)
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
            _lock_file(handle)
            job = self.get(id)
            yield job
            self.save(job)
        finally:
            os.close(handle)  # which also gives the lock back

    def _key(self, job: Job) -> tuple[str, str, str]:
        folder = str(self._path(job.id))
        return folder, job.setup.model_dump_json(), json.dumps(sorted(job.withheld))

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

    def delete_all(self) -> int:
        ids = self.ids()
        for id in ids:
            self.delete(id)
        return len(ids)

    def delete_old(self) -> int:
        """Remove checks that are too old. One that can't be read is judged by its folder."""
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


def submit(prepared: Prepared, job: Job, recipes: list[Recipe]) -> Submitted:
    """Take recipes for a job. A recipe locks when it is accepted. Once results were shown, a
    new one is still possible, but it carries a label from then on."""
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
    if job.shown:
        answers.changed = sorted({*answers.changed, *accepted}, key=lambda i: int(i[1:]))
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


def _problem(prepared: Prepared, recipe: Recipe) -> str:
    """What is wrong with the form of a recipe. Nothing here depends on the data's values, so it
    says nothing about the result."""
    if recipe.status != "calculate":
        return ""
    if recipe.formula is None:
        return "The status is calculate, but there is no formula."
    real = prepared.names.restore(recipe)
    for part in [*real.parts, *(p for r in real.other_readings for p in r.parts)]:
        table = prepared.check.tables.get(part.table)
        if table is None:
            return f"There is no table “{one_line(part.table, 60)}”."
        names = [part.column, part.other_column, *(f.column for f in part.filters)]
        for name in names:
            if name is not None and table.column(name) is None:
                return f"The table “{table.name}” has no column “{one_line(name, 60)}”."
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
    return finish(prepared, job.answers, job.review)
