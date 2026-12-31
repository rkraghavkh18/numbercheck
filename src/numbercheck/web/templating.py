"""The templates, with escaping always on. Used for the pages and for the exported report."""

from __future__ import annotations

import datetime as dt
from functools import cache

from jinja2 import Environment, PackageLoader, StrictUndefined

from .. import run
from ..definitions import Definition
from ..document import visible
from ..engine import LABELS
from ..explain import part_text
from ..periods import day
from ..recipe import one_line
from ..setup_file import Setup

PROBLEMS = ("wrong", "check", "unchecked")


def when(text: str, time: bool = False) -> str:
    """A saved date as people write it. Anything that isn't a date is shown as it stands."""
    try:
        moment = dt.datetime.fromisoformat(text)
    except ValueError:
        return visible(text)
    if moment.tzinfo:
        moment = moment.astimezone(dt.UTC)
    return day(moment.date()) + (f", {moment:%H:%M} UTC" if time and moment.tzinfo else "")


@cache
def environment() -> Environment:
    env = Environment(
        loader=PackageLoader("numbercheck.web"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["clean"] = visible
    env.filters["short"] = one_line
    env.filters["when"] = when
    env.globals.update(LABELS=LABELS, VERSION=run.VERSION, PROBLEMS=PROBLEMS)
    return env


def meaning_text(meaning: Definition, setup: Setup) -> str:
    part = meaning.part()
    text = part_text(part, setup, str)
    return text.removesuffix(f" in {part.table}") if part.function == "count_rows" else text
