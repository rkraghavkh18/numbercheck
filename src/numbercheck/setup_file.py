"""setup.yaml: the facts about a customer's reports that must be known and not guessed."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, ValidationError, model_validator

from . import limits
from .data_model import DateOrder
from .definitions import Definition
from .errors import SetupError
from .numerals import BILLION, CRORE, ISO_CURRENCIES, LAKH, MILLION, THOUSAND, NumberStyle

_MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
ScaleName = Literal["units", "thousands", "lakhs", "millions", "crores", "billions"]
SCALES: dict[ScaleName, Decimal] = {
    "units": Decimal(1),
    "thousands": THOUSAND,
    "lakhs": LAKH,
    "millions": MILLION,
    "crores": CRORE,
    "billions": BILLION,
}


def _month(value: Any) -> Any:
    if isinstance(value, str):
        matches = [
            i for i, m in enumerate(_MONTHS, 1) if len(value) >= 3 and m.startswith(value.lower())
        ]
        if len(matches) != 1:
            raise ValueError("write a month, such as April")
        return matches[0]
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 12:
        raise ValueError("write a month, such as April")
    return value


def _currency(value: Any) -> Any:
    if not isinstance(value, str) or value.upper() not in ISO_CURRENCIES:
        raise ValueError("write a currency code, such as INR or USD")
    return value.upper()


def _percent(value: Any) -> Any:
    try:
        number = Decimal(str(value)) if not isinstance(value, bool) else Decimal(0)
    except InvalidOperation:
        number = Decimal(0)
    if not number.is_finite() or not 0 < number <= 20:
        raise ValueError("write a percentage above 0 and up to 20, such as 5")
    return number


Month = Annotated[int, BeforeValidator(_month)]
Currency = Annotated[str, BeforeValidator(_currency)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ColumnAmount(_Strict):
    currency: Currency | None = None
    scale: ScaleName | None = None


class Amounts(_Strict):
    currency: Currency | None = None
    scale: ScaleName | None = None
    columns: dict[str, ColumnAmount] = {}  # only for columns that differ from the rest


class Setup(_Strict):
    company: str = ""
    fiscal_year_starts: Month | None = None
    fiscal_year_named_after: Literal["end", "start"] = "end"  # FY27 ends in 2027
    number_style: NumberStyle | None = None
    dates: DateOrder = ""
    amounts: Amounts = Amounts()
    about_within_percent: Annotated[Decimal, BeforeValidator(_percent)] = Decimal(5)
    withhold: list[str] = []  # columns whose values are never sent
    definitions: list[Definition] = []

    @model_validator(mode="after")
    def _one_meaning_each(self) -> Setup:
        seen: set[tuple[str, str]] = set()
        for d in self.definitions:
            for name in d.names:
                if (name, d.table) in seen:
                    raise ValueError(f"“{name}” is defined twice")
                seen.add((name, d.table))
        return self

    @property
    def about(self) -> Decimal:
        return self.about_within_percent / 100

    @property
    def style(self) -> NumberStyle:
        return self.number_style or "western"


class _NoAliases(yaml.SafeLoader):
    """Safe YAML without anchors, which can make a small file expand without end, and without
    repeated keys, where the reader would silently keep only the last one."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise SetupError("The setup file uses YAML aliases (*name), which are not allowed.")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        keys = [self.construct_object(k, deep=True) for k, _ in node.value]
        for key in keys:
            if not isinstance(key, str):
                raise SetupError("Every name in the setup file must be text.")
            if keys.count(key) > 1:
                raise SetupError(f"The setup file sets {key!r} twice.")
        return super().construct_mapping(node, deep=deep)


def _as_written(loader: _NoAliases, node: yaml.ScalarNode) -> str:
    return str(node.value)


for _tag in ("float", "timestamp", "value"):  # 2.5, 2026-10-05 and a plain = stay as written
    _NoAliases.add_constructor(f"tag:yaml.org,2002:{_tag}", _as_written)


def read_setup(content: bytes) -> Setup:
    if len(content) > limits.SETUP_BYTES:
        raise SetupError("The setup file is too large.")
    try:
        raw = yaml.load(content.decode("utf-8-sig"), Loader=_NoAliases)  # noqa: S506 - a SafeLoader
    except UnicodeDecodeError as exc:
        raise SetupError("The setup file is not UTF-8 text.") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise SetupError(f"The setup file is not valid YAML{where}.") from exc
    except RecursionError as exc:
        raise SetupError("The setup file is nested too deeply.") from exc
    if raw is None:
        return Setup()
    if not isinstance(raw, dict):
        raise SetupError("The setup file must be a list of names and values.")
    try:
        return Setup.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        name = ".".join(str(x) for x in first["loc"]) or "the file"
        message = first["msg"].removeprefix("Value error, ")
        if first["type"] == "extra_forbidden":
            message = "this name is not known"
        raise SetupError(f"Setup file, {name}: {message}.") from exc


class _Dumper(yaml.SafeDumper):
    pass


_Dumper.add_representer(
    Decimal, lambda dumper, v: dumper.represent_scalar("tag:yaml.org,2002:float", f"{v:f}")
)


_BREAKS = re.compile("[\x85\u2028\u2029]")  # rare line breaks, which YAML only keeps when escaped

_Dumper.add_representer(
    str,
    lambda dumper, v: dumper.represent_scalar(
        "tag:yaml.org,2002:str", v, style='"' if _BREAKS.search(v) else None
    ),
)


def write_setup(setup: Setup) -> bytes:
    """The setup as a setup.yaml that can be read again. Only what was set is written."""
    raw = setup.model_dump(mode="json", exclude_defaults=True)
    if setup.fiscal_year_starts:
        raw["fiscal_year_starts"] = _MONTHS[setup.fiscal_year_starts - 1].capitalize()
    if (about := raw.get("about_within_percent")) is not None:
        exact = Decimal(about)
        raw["about_within_percent"] = int(exact) if exact == exact.to_integral() else exact
    text = yaml.dump(raw, Dumper=_Dumper, allow_unicode=True, sort_keys=False, width=100)
    return b"# Facts and agreed meanings for NumberCheck.\n" + text.encode()
