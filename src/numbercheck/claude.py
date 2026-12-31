"""The only place that talks to Claude.

Every answer is discarded unless it is complete, valid and about the numbers that were asked
for. What can't be answered stays unanswered; nothing is filled in.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

import anthropic
from anthropic import transform_schema
from anthropic.types.beta import BetaContentBlockParam
from pydantic import BaseModel

from .blind import ReportPart, Request
from .errors import NumberCheckError
from .prices import FALLBACK, cost, price_of, tokens
from .recipe import Answer, Recipe
from .second_read import Opinion, Opinions, Question, SecondRequest

DEFAULT_MODEL = "claude-opus-5-6"
EFFORT: Literal["medium"] = "medium"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WITH_FALLBACK = ("claude-opus-5", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-5")
MOST_OUTPUT = 100_000
AT_ONCE = 4
NO_CREDENTIALS = "No Claude sign-in or API key was found on this computer."

# What one number costs, in tokens with thinking included. Used for estimates only.
# output tokens for each figure: room for a long answer, and for the estimate the highest measured
PER_RECIPE, USUAL_RECIPE = 550, 360
PER_OPINION, USUAL_OPINION = 120, 45
FORMAT_TOKENS = 1_500  # the answer format and the note the API adds about it

Progress = Callable[[str, int, int], None]
Message = Callable[[list[str]], str]  # writes the request for some of a part's numbers


class Cancelled(NumberCheckError):
    """The user stopped the check."""


class CannotAsk(NumberCheckError):
    """Claude can't be reached at all: no key, no permission, no connection."""


def model_name() -> str:
    return os.environ.get("NUMBERCHECK_MODEL", "").strip() or DEFAULT_MODEL


def _has_credentials(client: anthropic.Anthropic) -> bool:
    return bool(client.api_key or client.auth_token or client.credentials)


def credentials_found() -> bool:
    """Whether the SDK's normal lookup finds a key or a sign-in. Neither is shown or stored."""
    try:
        with anthropic.Anthropic() as client:
            return _has_credentials(client)
    except Exception:  # any trouble with the lookup means there is nothing to use
        return False


class Estimate(BaseModel):
    dollars: Decimal
    figures: int
    requests: int


class Usage(BaseModel):
    dollars: Decimal = Decimal(0)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0
    models: list[str] = []  # which models really answered
    problems: list[str] = []


def estimate(request: Request, second: bool, model: str = "") -> Estimate:
    """Worked out on this computer, from the length of the text and the number of figures."""
    price = price_of(model or model_name())
    figures = sum(len(p.ids) for p in request.parts)
    fixed = tokens(request.instructions) + tokens(request.data_message) + FORMAT_TOKENS
    text = sum(tokens(request.message(p)) for p in request.parts)
    total = cost(price, input=text, output=figures * USUAL_RECIPE)
    if request.parts:
        total += cost(price, 0, 0, fixed * (len(request.parts) - 1), fixed)
    calls = len(request.parts)
    if second and figures:
        total += cost(price, input=FORMAT_TOKENS + figures * 130, output=figures * USUAL_OPINION)
        calls += (figures + 99) // 100
    return Estimate(dollars=total.quantize(Decimal("0.01")), figures=figures, requests=calls)


class Budget:
    """Keeps the total under the limit, also while several requests are running: each reserves
    the most it could cost before it starts."""

    def __init__(self, limit: Decimal) -> None:
        self.limit = limit
        self.usage = Usage()
        self._reserved = Decimal(0)
        self._change = threading.Condition()

    def reserve(self, least: Decimal, most: Decimal) -> Decimal:
        """Up to `most` dollars, or zero when `least` will never fit."""
        with self._change:
            while True:
                left = self.limit - self.usage.dollars - self._reserved
                if left >= most or (left >= least and not self._reserved):
                    got = min(left, most)
                    self._reserved += got
                    return got
                if not self._reserved:
                    return Decimal(0)
                self._change.wait()

    def settle(self, reserved: Decimal, used: Usage) -> None:
        with self._change:
            self._reserved -= reserved
            total = self.usage
            total.dollars += used.dollars
            total.input_tokens += used.input_tokens
            total.output_tokens += used.output_tokens
            total.cache_read_tokens += used.cache_read_tokens
            total.cache_write_tokens += used.cache_write_tokens
            total.requests += used.requests
            total.models += [m for m in used.models if m not in total.models]
            total.problems += [p for p in used.problems if p not in total.problems]
            self._change.notify_all()


class _Answer(Protocol):
    @property
    def id(self) -> str: ...


@dataclass
class _Job[Item: _Answer]:
    """What is asked, and how an answer is read."""

    step: str
    system: str
    shared: str  # sent first and cached, the same for every part
    per_item: int  # tokens to expect for each number
    form: type[BaseModel]
    items: Callable[[Any], list[Item]]


class Reader:
    """Asks Claude for recipes and opinions, within a budget."""

    def __init__(
        self,
        max_cost: Decimal,
        client: anthropic.Anthropic | None = None,
        progress: Progress | None = None,
        cancel: threading.Event | None = None,
        model: str = "",
    ) -> None:
        self.model = model or model_name()
        self.budget = Budget(max_cost)
        self._client = client
        self._progress = progress or (lambda step, done, total: None)
        self._cancel = cancel or threading.Event()
        self._price = price_of(self.model)

    @property
    def usage(self) -> Usage:
        return self.budget.usage

    def read(self, request: Request) -> list[Recipe]:
        def message(part: ReportPart) -> Message:
            return lambda ids: request.message(part, ids)

        job = _Job[Recipe](
            step="Reading sentences",
            system=request.instructions,
            shared=request.data_message,
            per_item=PER_RECIPE,
            form=Answer,
            items=lambda raw: Answer.model_validate(raw).recipes,
        )
        return self._all(job, [(p.ids, message(p)) for p in request.parts])

    def compare(self, request: SecondRequest) -> list[Opinion]:
        def message(questions: list[Question]) -> Message:
            return lambda ids: request.message([q for q in questions if q.id in ids])

        job = _Job[Opinion](
            step="Second read",
            system=request.instructions,
            shared="",
            per_item=PER_OPINION,
            form=Opinions,
            items=lambda raw: Opinions.model_validate(raw).opinions,
        )
        return self._all(job, [([q.id for q in part], message(part)) for part in request.parts()])

    # running the parts

    def _all[Item: _Answer](
        self, job: _Job[Item], parts: list[tuple[list[str], Message]]
    ) -> list[Item]:
        total = sum(len(ids) for ids, _ in parts)
        counts = [0] * len(parts)
        lock = threading.Lock()

        def run(index: int) -> list[Item]:
            ids, message = parts[index]

            def seen(n: int) -> None:
                with lock:
                    counts[index] = max(counts[index], min(n, len(ids)))
                    self._progress(job.step, sum(counts), total)

            try:
                return self._part(job, ids, message, seen)
            except CannotAsk as exc:
                if not self.usage.models:
                    raise  # nothing was answered yet, so the user should hear about it now
                self._problem(str(exc))
                return []

        self._progress(job.step, 0, total)
        if not parts:
            return []
        out = run(0)  # alone, so that the parts after it find its cache
        with ThreadPoolExecutor(AT_ONCE) as pool:
            for answers in pool.map(run, range(1, len(parts))):
                out += answers
        return out

    def _part[Item: _Answer](
        self, job: _Job[Item], ids: list[str], message: Message,
        seen: Callable[[int], None],
    ) -> list[Item]:  # fmt: skip
        """Ask once, and once more for what is missing when that makes sense."""
        good: dict[str, Item] = {}
        for _ in range(2):
            missing = [i for i in ids if i not in good]
            if not missing:
                break
            items, again = self._ask(job, missing, message(missing), lambda n: seen(n + len(good)))
            good.update(items)
            if not again:
                break
        return list(good.values())

    def _ask[Item: _Answer](
        self, job: _Job[Item], ids: list[str], message: str, seen: Callable[[int], None]
    ) -> tuple[dict[str, Item], bool]:
        """One request. Returns the usable answers and whether asking again could help."""
        if self._cancel.is_set():
            raise Cancelled("The check was stopped.")
        input_tokens = tokens(job.system) + tokens(job.shared) + tokens(message) + FORMAT_TOKENS
        expected = len(ids) * job.per_item + 1_000
        # A refused request can be billed twice: once for the model that declined, once for the
        # one that took over. The fallback is on when the budget can carry both.
        fallback = self.model.startswith(WITH_FALLBACK)
        plans = [True, False] if fallback else [False]
        for with_fallback in plans:
            prices = [self._price, FALLBACK] if with_fallback else [self._price]
            entry = sum((cost(p, 0, 0, cache_write=input_tokens) for p in prices), Decimal(0))
            per_token = sum((p.output for p in prices), Decimal(0)) / 1_000_000
            reserved = self.budget.reserve(
                entry + per_token * expected, entry + per_token * min(MOST_OUTPUT, expected * 3)
            )
            if reserved:
                break
        else:
            self._problem("The cost limit was reached.")
            return {}, False
        used = Usage(requests=1)
        try:
            return self._send(
                job, ids, message, seen, int((reserved - entry) / per_token), with_fallback, used
            )
        except _Interrupted:
            used.dollars = reserved  # what it cost is not known, so the most is counted
            self._problem("The connection to Claude was interrupted.")
            return {}, True
        finally:
            self.budget.settle(reserved, used)

    def _send[Item: _Answer](
        self, job: _Job[Item], ids: list[str], message: str, seen: Callable[[int], None],
        max_tokens: int, fallback: bool, used: Usage,
    ) -> tuple[dict[str, Item], bool]:  # fmt: skip
        content: list[BetaContentBlockParam] = []
        if job.shared:
            content.append(
                {"type": "text", "text": job.shared, "cache_control": {"type": "ephemeral"}}
            )
        content.append({"type": "text", "text": message})
        extra: dict[str, Any] = (
            {"betas": [FALLBACK_BETA], "fallbacks": "default"} if fallback else {}
        )
        client = self._connect()
        text = ""
        started = False
        try:
            with client.beta.messages.stream(
                model=self.model,
                max_tokens=max_tokens,
                system=[{"type": "text", "text": job.system}],
                messages=[{"role": "user", "content": content}],
                output_config={
                    "effort": EFFORT,
                    "format": {"type": "json_schema", "schema": transform_schema(job.form)},
                },
                **extra,
            ) as stream:
                started = True
                for event in stream:
                    if self._cancel.is_set():
                        raise Cancelled("The check was stopped.")
                    if event.type == "text":
                        text += event.text
                        seen(len(re.findall(r'"id"\s*:', text)))
                response = stream.get_final_message()
            if response.stop_reason is None:
                raise _Interrupted  # the connection ended before the answer did
        except anthropic.APIStatusError as exc:
            if started:  # it broke off in the middle, and what was written so far is billed
                used.dollars = self._begun(job, message, text)
            raise _explained(exc, self.model) from exc
        except anthropic.APIConnectionError as exc:
            if started:
                raise _Interrupted from exc
            raise CannotAsk("Claude could not be reached. Check the internet connection.") from exc
        except Cancelled:
            used.dollars = self._begun(job, message, text)
            raise
        except (anthropic.AnthropicError, ValueError, OSError) as exc:
            raise _Interrupted from exc  # a stream that broke off or was not valid
        _count(response, used)
        return self._usable(job, ids, response)

    def _begun[Item: _Answer](self, job: _Job[Item], message: str, text: str) -> Decimal:
        """What an answer without its final count may have cost."""
        sent = tokens(job.system) + tokens(job.shared) + tokens(message) + FORMAT_TOKENS
        return cost(self._price, 0, tokens(text) * 2 + 500, cache_write=sent)

    def _usable[Item: _Answer](
        self, job: _Job[Item], ids: list[str], response: Any
    ) -> tuple[dict[str, Item], bool]:
        reason = response.stop_reason
        if reason == "refusal":
            self._problem("Claude declined to read part of the report.")
            return {}, False
        if reason in ("max_tokens", "schema_enforcement_failed"):
            self._problem("An answer from Claude was not complete.")
            return {}, True
        if reason != "end_turn":
            self._problem(f"Claude stopped early ({reason}).")
            return {}, False
        blocks = [b.text for b in response.content if b.type == "text"]
        try:
            items = job.items(json.loads(blocks[-1]))
        except (IndexError, ValueError):  # a ValidationError is a ValueError
            self._problem("An answer from Claude did not have the agreed form.")
            return {}, True
        out: dict[str, Item] = {}
        twice = set()
        for item in items:
            if item.id in out:
                twice.add(item.id)
            if item.id in ids:
                out[item.id] = item
        return {i: item for i, item in out.items() if i not in twice}, True

    def _problem(self, text: str) -> None:
        if text not in self.usage.problems:
            self.usage.problems.append(text)

    def _connect(self) -> anthropic.Anthropic:
        if self._client is None:
            try:
                self._client = anthropic.Anthropic()
            except anthropic.AnthropicError as exc:
                raise CannotAsk(NO_CREDENTIALS) from exc
        if not _has_credentials(self._client):
            raise CannotAsk(NO_CREDENTIALS)
        return self._client


class _Interrupted(Exception):
    pass


def _count(response: Any, used: Usage) -> None:
    """Tokens and dollars of every attempt, each at the price of the model that made it."""
    attempts = response.usage.iterations or [response.usage]
    for a in attempts:
        name = getattr(a, "model", None) or response.model
        read, write = a.cache_read_input_tokens or 0, a.cache_creation_input_tokens or 0
        used.dollars += cost(price_of(name), a.input_tokens, a.output_tokens, read, write)
        used.input_tokens += a.input_tokens
        used.output_tokens += a.output_tokens
        used.cache_read_tokens += read
        used.cache_write_tokens += write
    used.models.append(response.model)


def _explained(exc: anthropic.APIStatusError, model: str) -> CannotAsk:
    """Plain words for the user. The API's own message could repeat what was sent, so it is not
    shown."""
    # an error in the middle of an answer comes with the status 200, so its type counts as well
    if isinstance(exc, anthropic.AuthenticationError) or exc.type == "authentication_error":
        return CannotAsk("Claude did not accept the sign-in or API key.")
    if isinstance(exc, anthropic.PermissionDeniedError) or exc.type == "permission_error":
        return CannotAsk(f"This account may not use {model}.")
    if isinstance(exc, anthropic.NotFoundError):
        return CannotAsk(f"There is no model called {model}.")
    if isinstance(exc, anthropic.RateLimitError) or exc.type == "rate_limit_error":
        return CannotAsk(
            "Claude is receiving too many requests from this account. Try again later."
        )
    if exc.status_code >= 500 or exc.type in ("overloaded_error", "api_error", "timeout_error"):
        return CannotAsk("Claude is not available right now. Try again later.")
    if exc.status_code == 402 or exc.type == "billing_error" or "credit balance" in str(exc):
        return CannotAsk("This Claude account has no credit left.")
    return CannotAsk(
        f"Claude did not accept the request (error {exc.status_code}). If this account keeps no data "
        f"(zero data retention), {model} may not be available to it."
    )
