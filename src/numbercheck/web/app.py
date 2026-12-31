"""The pages of the web app. Every route asks the engine or the job store and shows the answer."""

from __future__ import annotations

import datetime as dt
import getpass
import threading
from collections import OrderedDict
from collections.abc import Callable
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePath
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from .. import export, limits, run
from ..calc import CannotCheck
from ..claude import Cancelled, Reader, credentials_found, estimate, model_name
from ..definitions import Definition, normal, term_key
from ..engine import FigureResult
from ..errors import NumberCheckError
from ..jobs import Job, JobStore, NoSuchCheck, finished, keep_days
from ..recipe import one_line
from ..review import Mark, Seen, Standing, Term, TermDecision, decide, seen, standing
from ..run import CheckResult, Prepared
from ..setup_file import SCALES, Setup, read_setup, write_setup
from .guard import Access, Guard, opening_key
from .page import grouped, markers, pages, printed
from .tasks import Task, Tasks
from .templating import environment, meaning_text

EXAMPLE = Path(__file__).parent.parent / "examples" / "meridian"
REPORT_TYPES = (".md", ".txt", ".docx", ".pdf")
DATA_TYPES = (".csv", ".xlsx")
MONTHS = [dt.date(2000, m, 1).strftime("%B") for m in range(1, 13)]
ABOUTS = [Decimal(x) for x in (1, 2, 3, 5, 10)]
FUNCTION_WORDS = {
    "sum": "Sum of",
    "avg": "Average of",
    "min": "Smallest",
    "max": "Largest",
    "median": "Median of",
    "count_rows": "Number of rows",
    "count_distinct": "Number of different values in",
}
OPERATOR_WORDS = {
    "=": "is",
    "!=": "is not",
    ">": "is above",
    ">=": "is at least",
    "<": "is below",
    "<=": "is at most",
}
ReaderFactory = Callable[..., Reader]


def _user() -> str:
    try:
        return one_line(getpass.getuser(), 60)
    except (KeyError, OSError):
        return "me"


class Web:
    """What the routes share."""

    def __init__(self, store: JobStore, access: Access, reader: ReaderFactory) -> None:
        self.store = store
        self.access = access
        self.reader = reader
        self.tasks = Tasks()
        self._results: OrderedDict[str, tuple[str, CheckResult]] = OrderedDict()
        self._lock = threading.Lock()
        self.env = environment()

    def html(self, request: Request, name: str, status: int = 200, **values: Any) -> HTMLResponse:
        text = self.env.get_template(name).render(csrf=request.state.csrf or "", **values)
        return HTMLResponse(text, status)

    def message(
        self, request: Request, title: str, text: str, status: int = 200, **more: Any
    ) -> Response:
        """A message on its own page, or in the page that is open when htmx asked."""
        if request.headers.get("hx-request"):
            out = self.html(request, "_problem.html", status, title=title, text=text)
            out.headers.update({"HX-Retarget": "#problem", "HX-Reswap": "innerHTML"})
            return out
        return self.html(request, "message.html", status, title=title, text=text, **more)

    def opened(self, job: Job, wait: float = 1.5) -> tuple[Prepared | None, Task | None]:
        """The job's files, when they are read already or read quickly. Otherwise the task that
        is reading them."""
        if (ready := self.store.peek(job)) is not None:
            return ready, None

        def work(task: Task) -> None:
            task.progress("Reading the files", 0, 0)
            self.store.open(job)

        task = self.tasks.start(job.id, "open", work)
        task.finished.wait(wait)
        if task.state == "done":
            return self.store.peek(job), None
        return None, task

    def result(self, job: Job, prepared: Prepared) -> CheckResult:
        """All results. They are calculated again only when an answer or a meaning changed."""
        answers = answers_of(job)
        key = answers.model_dump_json() + "".join(t.model_dump_json() for t in job.review.terms)
        with self._lock:
            known = self._results.get(job.id)
        if known is None or known[0] != key:
            known = (key, finished(prepared, job, answers))
            with self._lock:
                self._results[job.id] = known
                self._results.move_to_end(job.id)
                while len(self._results) > 4:
                    self._results.popitem(last=False)
        return known[1].model_copy(update={"review": job.review})

    def forget(self, id: str) -> None:
        self.tasks.stop(id)
        self.tasks.forget(id)
        with self._lock:
            self._results.pop(id, None)


def answers_of(job: Job) -> run.Answers:
    if job.answers is None:
        raise NumberCheckError("This check has no results yet.")
    return job.answers


def go(request: Request, address: str) -> Response:
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Redirect": address})
    return RedirectResponse(address, 303)


def create_app(
    port: int,
    access: Access | None = None,
    store: JobStore | None = None,
    reader: ReaderFactory = Reader,
    extra_hosts: tuple[str, ...] = (),
) -> Guard:
    access = access or Access()
    web = Web(store or JobStore(), access, reader)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    guard = Guard(app, access, port, extra_hosts)
    app.mount("/static", StaticFiles(packages=[("numbercheck.web", "static")]))

    @app.exception_handler(NumberCheckError)
    def refused(request: Request, exc: NumberCheckError) -> Response:
        if isinstance(exc, NoSuchCheck):
            return web.message(request, "This check is not here", str(exc), 404)
        return web.message(request, "NumberCheck could not do that", str(exc), 422)

    @app.exception_handler(RequestValidationError)
    def incomplete(request: Request, exc: RequestValidationError) -> Response:
        return web.message(request, "Something is missing", "Fill in the empty field.", 422)

    @app.exception_handler(Exception)
    def broken(request: Request, exc: Exception) -> Response:
        # the guard writes to the terminal where it happened, without any text from a report
        text = "Something went wrong in NumberCheck. Your files are safe. Load the page again."
        return web.message(request, "That did not work", text, 500)

    @app.exception_handler(HTTPException)
    def not_found(request: Request, exc: HTTPException) -> Response:
        if (
            exc.status_code == 400
        ):  # a form that was refused, with a reason such as "Too many files"
            text = f"{exc.detail} Nothing was kept, and your files are safe."
            return web.message(request, "This can't be taken", text, 400)
        return web.message(
            request, "There is nothing here", "This address does not exist.", exc.status_code
        )

    # Opening and starting ------------------------------------------------------------------------

    @app.get("/open")
    def enter(request: Request, to: str = "") -> Response:
        """The one-time link. It answers with a page of its own instead of a redirect, because a
        strict cookie isn't sent along when the link was clicked in another program or site."""
        session = access.enter(opening_key(request.scope))
        if session is None:
            return web.message(
                request,
                "This link was already used",
                "Each link opens NumberCheck once, for ten minutes. Go to the terminal where "
                "NumberCheck is running and press Enter for a new one. If NumberCheck is already "
                "open in another tab, you can go on there.",
                401,
            )
        out = web.html(request, "opening.html", to=f"/checks/{to}" if web.store.valid(to) else "/")
        out.set_cookie(guard.cookie, session, httponly=True, samesite="strict", path="/")
        return out

    @app.get("/")
    def start(request: Request) -> Response:
        store = web.store
        store.delete_old()  # the app may stay open for weeks
        checks = []
        ids = store.ids()
        for id in ids:
            try:
                checks.append(store.get(id))
            except NumberCheckError:
                continue
        checks.sort(key=lambda j: j.created, reverse=True)
        return web.html(
            request, "start.html", checks=checks, broken=len(ids) - len(checks), signed_in=credentials_found(),
            report_types=REPORT_TYPES, data_types=DATA_TYPES, keep_days=keep_days(),
        )  # fmt: skip

    @app.post("/checks")
    async def create(request: Request) -> Response:
        async with request.form(max_files=25, max_fields=5) as form:

            async def read(name: str) -> list[tuple[str, bytes]]:
                given = [f for f in form.getlist(name) if isinstance(f, UploadFile) and f.filename]
                return [(PurePath(f.filename or "").name, await f.read()) for f in given]

            reports, data, setups = await read("report"), await read("data"), await read("setup")

        def store() -> Job:
            if len(reports) != 1:
                raise NumberCheckError("Choose one report: .md, .txt, .docx or .pdf.")
            if not data:
                raise NumberCheckError("Choose at least one data file: .csv or .xlsx.")
            if len(reports[0][1]) > limits.REPORT_BYTES:
                raise NumberCheckError(
                    f"The report is over {limits.REPORT_BYTES // limits.MB} MB, the limit."
                )
            setup = read_setup(setups[0][1]) if setups else Setup()
            return web.store.create(reports[0], data, setup)

        job = await run_in_threadpool(store)
        return go(request, f"/checks/{job.id}")

    @app.post("/example")
    def example(request: Request) -> Response:
        def load(name: str) -> tuple[str, bytes]:
            return name, (EXAMPLE / name).read_bytes()

        setup = read_setup(load("setup.yaml")[1])
        job = web.store.create(load("report.md"), [load("sales.csv")], setup, example=True)
        return go(request, f"/checks/{job.id}")

    # One check, whatever state it is in ------------------------------------------------------------

    @app.get("/checks/{id}")
    def show(request: Request, id: str) -> Response:
        job = web.store.get(id)
        task = web.tasks.get(id)
        if task and task.state == "running":
            return web.html(request, "working.html", job=job, task=task)
        if task and task.kind == "open" and task.state in ("failed", "stopped"):
            return web.html(request, "unreadable.html", 422, job=job, task=task)
        prepared, opening = web.opened(job)
        if prepared is None and opening is not None:
            if opening.state == "running":
                return web.html(request, "working.html", job=job, task=opening)
            return web.html(request, "unreadable.html", 422, job=job, task=opening)
        if prepared is None:  # it was read, and has already made room for others
            prepared = web.store.open(job)
        if not prepared.check.figures:
            return web.html(request, "no_numbers.html", job=job, check=prepared.check)
        if job.answers is None:
            if job.source == "Claude Code":
                return waiting(request, job, prepared, 0)
            return before(request, job, prepared)
        missing = set(prepared.check.figures) - {r.id for r in job.answers.recipes}
        if job.source == "Claude Code" and missing:
            return waiting(request, job, prepared, len(prepared.check.figures) - len(missing))
        return review(request, job, prepared)

    def waiting(request: Request, job: Job, prepared: Prepared, done: int) -> Response:
        total = len(prepared.check.figures)
        return web.html(request, "waiting.html", job=job, done=done, total=total)

    # Before sending ----------------------------------------------------------------------------------

    def before(request: Request, job: Job, prepared: Prepared, status: int = 200) -> Response:
        check = prepared.check
        asked = prepared.request
        recorded = None
        if job.example:
            answers = run.read_answers((EXAMPLE / "answers.json").read_bytes())
            recorded = answers.fingerprint == asked.fingerprint()
        return web.html(
            request,
            "before.html",
            status,
            job=job,
            check=check,
            request_=asked,
            parts=[markers(asked.message(p)) for p in asked.parts],
            tables=list(check.tables.values()),
            views=prepared.columns,
            notices=prepared.notices,
            by_setup={x.strip().casefold() for x in check.setup.withhold},
            questions=check.questions(),
            guess=estimate(asked, False),
            both=estimate(asked, True),
            model=model_name(),
            signed_in=credentials_found(),
            recorded=recorded,
            months=MONTHS,
            abouts=sorted({*ABOUTS, check.setup.about_within_percent}),
            scales=list(SCALES),
        )

    @app.post("/checks/{id}/facts")
    def facts(
        request: Request,
        id: str,
        fiscal_year_starts: Annotated[str, Form()] = "",
        currency: Annotated[str, Form()] = "",
        scale: Annotated[str, Form()] = "",
        dates: Annotated[str, Form()] = "",
        number_style: Annotated[str, Form()] = "",
        about: Annotated[str, Form()] = "5",
    ) -> Response:
        with web.store.edit(id) as job:
            _may_change(job)
            raw = job.setup.model_dump()
            raw["fiscal_year_starts"] = fiscal_year_starts or None
            raw["dates"] = dates
            raw["number_style"] = number_style or None
            raw["about_within_percent"] = about
            raw["amounts"]["currency"] = currency.strip() or None
            raw["amounts"]["scale"] = scale or None
            try:
                job.setup = Setup.model_validate(raw)
            except ValidationError as exc:
                raise NumberCheckError(
                    "One of these facts is not written right. A currency is a code such as INR or USD."
                ) from exc
        web.forget(id)
        return go(request, f"/checks/{id}")

    @app.post("/checks/{id}/columns")
    def columns(
        request: Request,
        id: str,
        table: Annotated[str, Form()],
        column: Annotated[str, Form()],
        send: Annotated[bool, Form()] = False,
    ) -> Response:
        with web.store.edit(id) as job:
            _may_change(job)
            held = {(t, c) for t, c in job.withheld if (t, c) != (table, column)}
            job.withheld = sorted(held if send else held | {(table, column)})
        return before(request, job, web.store.open(job))

    @app.post("/checks/{id}/send")
    def send(
        request: Request,
        id: str,
        max_cost: Annotated[str, Form()],
        second: Annotated[bool, Form()] = False,
        basis: Annotated[str, Form()] = "",
    ) -> Response:
        job = web.store.get(id)
        _not_answered(job)
        if basis and basis != job.basis():
            raise NumberCheckError(
                "This page is out of date: a fact or a held-back column was changed in another tab. "
                "Nothing was sent. Load the page again to see what Claude would get now."
            )
        try:
            limit = Decimal(max_cost.strip().lstrip("$"))
        except InvalidOperation:
            limit = Decimal(0)
        if not limit.is_finite() or not 0 < limit <= 1000:
            raise NumberCheckError("Write the most this may cost in dollars, such as 1.00.")
        if not credentials_found():
            raise NumberCheckError("No Claude sign-in or API key was found. Nothing was sent.")

        def work(task: Task) -> None:
            prepared = web.store.open(job)
            claude = web.reader(limit, progress=task.progress, cancel=task.cancel)
            try:
                answers = run.ask(prepared, claude, second=second)
                if task.cancel.is_set():
                    raise Cancelled("The check was stopped.")
                if not claude.usage.requests:
                    raise NumberCheckError(
                        f"A limit of ${limit} is too low to read this report, so nothing was sent. "
                        "Set a higher one."
                    )
            except (NumberCheckError, OSError) as exc:
                spent = claude.usage.dollars
                cost = f" About ${spent:.2f} was used." if spent else " Nothing was charged."
                why = "You stopped the check." if isinstance(exc, Cancelled) else str(exc)
                if web.tasks.get(id) is task:  # not when it was sent again in the meantime
                    with web.store.edit(id) as now:
                        now.problem = f"{why}{cost}"
                raise
            with web.store.edit(id) as now:
                # the record has to say what was sent, whatever another tab did in the meantime
                now.setup, now.withheld = job.setup, job.withheld
                now.answers, now.problem = answers, ""

        with web.store.edit(id) as now:
            now.problem = "The last try was interrupted before it was finished."
        web.tasks.start(id, "ask", work, second)
        return go(request, f"/checks/{id}")

    @app.post("/checks/{id}/recorded")
    def recorded(request: Request, id: str) -> Response:
        """The example with the answers that were recorded for it. Nothing is sent."""
        with web.store.edit(id) as job:
            _may_change(job)
            if not job.example:
                raise NumberCheckError("There are recorded answers for the example only.")
            answers = run.read_answers((EXAMPLE / "answers.json").read_bytes())
            run.finish(web.store.open(job), answers)
            job.answers = answers
        return go(request, f"/checks/{id}")

    def _not_answered(job: Job) -> None:
        if job.answers is not None:
            raise NumberCheckError(
                "This check has its results already. To change what it is based on, start a new one."
            )
        if job.source == "Claude Code":
            raise NumberCheckError(
                "Claude Code is reading this report. To change what it is based on, start a new check."
            )

    def _may_change(job: Job) -> None:
        """What Claude is reading right now can't be taken back, and it costs money."""
        _not_answered(job)
        task = web.tasks.get(job.id)
        if task and task.kind == "ask" and task.state == "running":
            raise NumberCheckError(
                "Claude is reading this report right now, so this can't be changed. Wait for the "
                "results, or stop the check first."
            )

    @app.get("/checks/{id}/progress")
    def progress(request: Request, id: str) -> Response:
        task = web.tasks.get(id)
        if task is None or task.state != "running":
            return Response(status_code=204, headers={"HX-Redirect": f"/checks/{id}"})
        return web.html(request, "_progress.html", job=web.store.get(id), task=task)

    @app.post("/checks/{id}/cancel")
    def cancel(request: Request, id: str) -> Response:
        job = web.store.get(id)
        task = web.tasks.get(id)
        if web.tasks.stop(id) and task and task.kind == "ask":
            with web.store.edit(id) as job:
                job.problem = "You stopped the check. What Claude had already been asked may still be charged."
        return go(request, f"/checks/{job.id}")

    # Review ------------------------------------------------------------------------------------------

    def load(id: str) -> tuple[Job, Prepared, CheckResult]:
        job = web.store.get(id)
        answers = answers_of(job)
        prepared = web.store.open(job)
        if job.source == "Claude Code":
            missing = set(prepared.check.figures) - {r.id for r in answers.recipes}
            if missing:
                raise NumberCheckError("Claude Code has not read every number yet.")
        job = _now_shown(job)
        return job, prepared, web.result(job, prepared)

    def _now_shown(job: Job) -> Job:
        """From here on, a new recipe from Claude Code gets the label."""
        if job.source == "Claude Code" and not job.shown:
            with web.store.edit(job.id) as job:
                job.shown = True
        return job

    def review(request: Request, job: Job, prepared: Prepared) -> Response:
        job = _now_shown(job)
        result = web.result(job, prepared)
        return web.html(
            request,
            "review.html",
            blocks=grouped(pages(prepared.check)),
            report_kind=prepared.check.report.kind,
            **_common(job, prepared, result),
        )

    def _common(job: Job, prepared: Prepared, result: CheckResult) -> dict[str, Any]:
        return {
            "job": job,
            "result": result,
            "figures": {f.id: f for f in result.figures},
            "marks": standing(job.review.marks, result.figures),
            "reviewer": job.review.reviewer or _user(),
            "terms": prepared.terms(answers_of(job), job.review),
            "meaning": lambda d: meaning_text(d, prepared.check.setup),
            "many_tables": len(prepared.check.tables) > 1,
            "changes": False,
        }

    def _changed(request: Request, id: str, figure: str = "") -> Response:
        """The parts of the review page that a decision can change, each swapped in its place."""
        job, prepared, result = load(id)
        chosen = {f.id: f for f in result.figures}.get(figure)
        if chosen is None:  # a term or a name can change every figure, so the page is made anew
            return review(request, job, prepared)
        values = _common(job, prepared, result) | _detail(job, prepared, chosen)
        return web.html(request, "_changes.html", figure=chosen, **values | {"changes": True})

    def _detail(job: Job, prepared: Prepared, f: FigureResult) -> dict[str, Any]:
        check = prepared.check
        figure = check.figures[f.id]
        read = prepared.read(answers_of(job).recipes)
        recipe = next(
            (r for r in decide(read.recipes, job.review, set(read.keys)).recipes if r.id == f.id),
            None,
        )
        parts = recipe.parts if recipe and recipe.status == "calculate" else []
        return {
            "f": f,
            "figure_text": printed(check, figure),
            "mark": standing(job.review.marks, [f]).get(f.id, Standing()),
            "seen": seen(f).key(),
            "parts": [(p.name, one_line(p.term, 80)) for p in parts],
            "reason": recipe.reason if recipe else "",
        }

    def _figure(id: str, number: str) -> tuple[Job, Prepared, CheckResult, FigureResult]:
        job, prepared, result = load(id)
        for f in result.figures:
            if f.id == number:
                return job, prepared, result, f
        raise NoSuchCheck("There is no such number in this report.")

    @app.get("/checks/{id}/numbers/{number}")
    def detail(request: Request, id: str, number: str) -> Response:
        job, prepared, _, f = _figure(id, number)
        return web.html(request, "_detail.html", job=job, reviewer=job.review.reviewer or _user(),
                        changes=False, **_detail(job, prepared, f))  # fmt: skip

    @app.get("/checks/{id}/numbers/{number}/rows")
    def rows(request: Request, id: str, number: str, part: str = "a") -> Response:
        job, prepared, _, _ = _figure(id, number)
        read = prepared.read(answers_of(job).recipes)
        recipes = decide(read.recipes, job.review, set(read.keys)).recipes
        parts = {p.name: p for r in recipes if r.id == number for p in r.parts}
        if part not in parts:
            raise NoSuchCheck("There is no such part in this calculation.")
        calculator = prepared.check.calculator
        try:
            value = calculator.part(parts[part])
        except CannotCheck as exc:
            return web.html(request, "_rows.html", names=[], rows=[], total=0, problem=str(exc))
        names, found = calculator.example_rows(value)
        return web.html(
            request, "_rows.html", names=names, rows=found, total=value.rows, problem=""
        )

    def _sign(job: Job) -> tuple[str, str]:
        return job.review.reviewer or _user(), run.now()

    def _still_shown(f: FigureResult, page: str) -> Seen:
        """The result that is being decided on, if it is the one that the page shows."""
        if page and page != seen(f).key():
            raise NumberCheckError(
                f"The result of {f.id} has changed since this page was opened. Load the page again "
                "and look at the new one."
            )
        return seen(f)

    @app.post("/checks/{id}/numbers/{number}/reviewed")
    def reviewed(
        request: Request, id: str, number: str, done: Annotated[bool, Form()] = False,
        page: Annotated[str, Form(alias="seen")] = "",
    ) -> Response:  # fmt: skip
        result = _still_shown(_figure(id, number)[3], page)
        with web.store.edit(id) as job:
            mark = job.review.marks.setdefault(number, Mark())
            mark.reviewed_by, mark.reviewed_at = _sign(job) if done else ("", "")
            mark.reviewed_result = result if done else None
        return _changed(request, id, number)

    @app.post("/checks/{id}/numbers/{number}/overrule")
    def overrule(
        request: Request, id: str, number: str, note: Annotated[str, Form()] = "",
        undo: Annotated[bool, Form()] = False, page: Annotated[str, Form(alias="seen")] = "",
    ) -> Response:  # fmt: skip
        result = _still_shown(_figure(id, number)[3], page)
        note = one_line(note, 1000)
        if not note and not undo:
            raise NumberCheckError("Write a note that says why the verdict does not hold.")
        with web.store.edit(id) as job:
            mark = job.review.marks.setdefault(number, Mark())
            mark.overruled = "" if undo else note
            mark.overruled_by, mark.overruled_at = ("", "") if undo else _sign(job)
            mark.overruled_result = None if undo else result
        return _changed(request, id, number)

    @app.post("/checks/{id}/reviewer")
    def reviewer(request: Request, id: str, name: Annotated[str, Form()] = "") -> Response:
        name = one_line(name, 80)
        if not name:
            raise NumberCheckError("Write the name of the person who reviews this report.")
        with web.store.edit(id) as job:
            job.review.reviewer = name
        return _changed(request, id)

    # Exports -----------------------------------------------------------------------------------------

    def _file(content: bytes, name: str, kind: str) -> Response:
        # `name` is made of plain letters, digits and dashes, whatever the report was called
        head = {"Content-Disposition": f'attachment; filename="{name}"'}
        return Response(content, media_type=kind, headers=head)

    @app.get("/checks/{id}/export/{kind}")
    def export_file(request: Request, id: str, kind: Literal["html", "csv", "json"]) -> Response:
        _, prepared, result = load(id)
        content = {
            "html": lambda: export.as_html(result, prepared),
            "csv": lambda: export.as_csv(result),
            "json": lambda: export.as_json(result),
        }[kind]()
        types = {"html": "text/html", "csv": "text/csv", "json": "application/json"}
        return _file(content, export.file_name(result, kind), types[kind])

    @app.get("/checks/{id}/setup.yaml")
    def setup_file(request: Request, id: str) -> Response:
        job, prepared, _ = load(id)
        content = write_setup(run.next_setup(prepared, job.review))
        return _file(content, "setup.yaml", "application/yaml")

    # Terms -------------------------------------------------------------------------------------------

    def _term(id: str, key: str) -> tuple[Job, Prepared, Term]:
        job, prepared, _ = load(id)
        for term in prepared.terms(answers_of(job), job.review):
            if term.key == key:
                return job, prepared, term
        raise NoSuchCheck("There is no such term in this report.")

    def _decide(id: str, term: Term, meaning: Definition) -> None:
        with web.store.edit(id) as job:
            who, when = _sign(job)
            signed = meaning.model_copy(update={"confirmed_by": who, "confirmed_on": when[:10]})
            changed = term_key(meaning.part()) != term_key(term.first.part())
            rest = [t for t in job.review.terms if t.key != term.key]
            decision = TermDecision(key=term.key, meaning=signed, changed=changed)
            job.review.terms = [*rest, decision]

    @app.post("/checks/{id}/terms/{key}/right")
    def right(request: Request, id: str, key: str) -> Response:
        _, _, term = _term(id, key)
        if (
            term.decision and term.decision.changed
        ):  # the button only stands next to the first meaning
            raise NumberCheckError(
                "This term was changed in another tab. Load the page again to see its meaning."
            )
        _decide(id, term, term.meaning)
        return _changed(request, id)

    @app.post("/checks/{id}/terms/{key}/undo")
    def undo(request: Request, id: str, key: str) -> Response:
        _term(id, key)
        with web.store.edit(id) as job:
            job.review.terms = [t for t in job.review.terms if t.key != key]
        return _changed(request, id)

    @app.get("/checks/{id}/terms/{key}/change")
    def change_form(request: Request, id: str, key: str) -> Response:
        job, prepared, term = _term(id, key)
        table = prepared.check.tables.get(term.first.table)
        if table is None:
            raise NumberCheckError(
                f"This term was read from a table “{one_line(term.first.table, 60)}”, which the data "
                "does not have, so there is nothing to choose from."
            )
        return web.html(
            request, "_term_form.html", job=job, term=term, table=table,
            functions=FUNCTION_WORDS, operators=OPERATOR_WORDS, rows=range(4),
        )  # fmt: skip

    @app.post("/checks/{id}/terms/{key}/change")
    async def change(request: Request, id: str, key: str) -> Response:
        async with request.form(max_files=0, max_fields=60) as form:
            given = {k: [str(v) for v in form.getlist(k)] for k in form}
        return await run_in_threadpool(_change, request, id, key, given)

    def _change(request: Request, id: str, key: str, given: dict[str, list[str]]) -> Response:
        _, prepared, term = _term(id, key)

        def one(name: str) -> str:
            return given.get(name, [""])[0].strip()

        function, combine = one("function"), one("combine") or "none"
        filters = []
        for i in range(4):
            column, op = one(f"column{i}"), one(f"op{i}")
            values = [v.strip() for x in given.get(f"value{i}", []) for v in x.split("\n")]
            values = [v for v in values if v]
            if column and not values:
                raise NumberCheckError(f"Give a value for the condition on “{column}”.")
            if column:
                op = "in" if op == "=" and len(values) > 1 else op
                filters.append({"column": column, "op": op, "values": values})
        try:
            meaning = Definition.model_validate(
                {
                    "name": term.first.name,
                    "synonyms": [s.strip() for s in one("synonyms").split(",") if normal(s)],
                    "table": term.first.table,
                    "function": function,
                    "column": None if function == "count_rows" else one("column"),
                    "combine": combine
                    if function not in ("count_rows", "count_distinct")
                    else "none",
                    "other_column": one("other_column")
                    if combine != "none" and function not in ("count_rows", "count_distinct")
                    else None,
                    "filters": filters,
                }
            )
        except ValidationError as exc:
            raise NumberCheckError(
                "This calculation is not complete. Fill in every choice."
            ) from exc
        try:  # it has to work on the data before it replaces anything
            prepared.check.calculator.part(meaning.part())
        except CannotCheck as exc:
            raise NumberCheckError(f"This does not work with the data. {exc}") from exc
        _decide(id, term, meaning)
        return _changed(request, id)

    # Leaving no trace --------------------------------------------------------------------------------

    @app.post("/checks/{id}/delete")
    def delete(request: Request, id: str) -> Response:
        web.forget(id)
        web.store.delete(id)
        return go(request, "/")

    @app.post("/delete-everything")
    def delete_everything(request: Request) -> Response:
        for id in web.store.ids():
            web.forget(id)
        web.store.delete_all()
        return go(request, "/")

    return guard
