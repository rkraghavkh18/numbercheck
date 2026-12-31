"""List prices in dollars per million tokens, to estimate and record what a check costs."""

from __future__ import annotations

from decimal import Decimal
from typing import NamedTuple

MILLION = Decimal(1_000_000)
CHARS_PER_TOKEN = Decimal(3)  # careful: ordinary English is nearer to four


class Price(NamedTuple):
    input: Decimal
    output: Decimal
    cache_read: Decimal


def _price(input: str, output: str, cache_read: str) -> Price:
    return Price(Decimal(input), Decimal(output), Decimal(cache_read))


PRICES = {
    "claude-fable-5-2": _price("8", "40", "0.20"),
    "claude-fable-5-1": _price("10", "50", "0.25"),
    "claude-fable-5": _price("10", "50", "1.00"),
    "claude-opus-5-6": _price("4", "20", "0.20"),
    "claude-opus-5-5": _price("4", "20", "0.20"),
    "claude-opus-5": _price("5", "25", "0.50"),
    "claude-opus-4-8": _price("5", "25", "0.50"),
    "claude-opus-4-7": _price("5", "25", "0.50"),
    "claude-opus-4-6": _price("5", "25", "0.50"),
    "claude-sonnet-5-6": _price("2", "10", "0.10"),
    "claude-sonnet-5-5": _price("2", "10", "0.10"),
    "claude-sonnet-5": _price("2", "10", "0.20"),
    "claude-sonnet-4-6": _price("3", "15", "0.30"),
    "claude-haiku-5-5": _price("0.50", "2.50", "0.05"),  # the price for long requests
}
DEAREST = _price("10", "50", "1.00")
FALLBACK = PRICES["claude-opus-4-8"]  # what a refused request may be answered by


def price_of(model: str) -> Price:
    """A model that is not listed is counted at the highest price, never as free."""
    if model in PRICES:
        return PRICES[model]
    dated = next((p for name, p in PRICES.items() if model.startswith(name + "-20")), None)
    return dated or DEAREST


def cost(
    price: Price, input: int, output: int, cache_read: int = 0, cache_write: int = 0
) -> Decimal:
    return (
        price.input * input
        + price.output * output
        + price.cache_read * cache_read
        + price.input * Decimal("1.25") * cache_write
    ) / MILLION


def tokens(text: str) -> int:
    """A careful guess. Letters of other scripts can take a token each or more, and emoji take
    several, so they are counted by the bytes they need."""
    plain = sum(c.isascii() for c in text)
    other = len(text.encode("utf-8", "replace")) - plain
    return int(plain / CHARS_PER_TOKEN) + (other + 1) // 2 + 1
