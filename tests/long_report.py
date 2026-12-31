"""A made-up report of about 40 pages, with its data and the recipes for it."""

from __future__ import annotations

import random

from numbercheck.recipe import Recipe

from .golden import part, recipe

SETUP = b"fiscal_year_starts: January\namounts: {currency: USD, scale: units}\n"


def long_report(numbers: int) -> tuple[bytes, bytes, bytes, list[Recipe]]:
    chance = random.Random(7)  # noqa: S311 - the same report every time
    shops = [f"Shop {a}{b}" for a in "ABCDEFGHJK" for b in "MNPQRSTUVW"]
    kinds = ["Bread", "Cakes", "Drinks", "Fruit", "Snacks"]
    rows = [(s, k, chance.randint(10, 900)) for s in shops for k in kinds for _ in range(2)]
    data = "shop,kind,units\n" + "".join(f"{s},{k},{u}\n" for s, k, u in rows)
    lines = ["# Corner Shops: units sold", ""]
    given: list[Recipe] = []
    while len(given) < numbers:
        shop = shops[len(given) // 5 % len(shops)]
        if len(given) % 50 == 0:
            lines += [f"## District {chr(65 + len(given) // 50 % 26)}", ""]
        sentence = []
        for kind in kinds[: numbers - len(given)]:
            true = sum(u for s, k, u in rows if (s, k) == (shop, kind))
            said = true if chance.random() > 0.1 else true + 10
            sentence.append(f"{said} units of {kind.lower()}")
            filters = [
                {"column": "shop", "op": "=", "values": [shop], "role": "slice"},
                {"column": "kind", "op": "=", "values": [kind], "role": "slice"},
            ]
            id = f"n{len(given) + 1}"
            given.append(recipe(id, "value", part("sum", "units", *filters, term="units sold")))
        filler = "The team kept the shelves full and the queues short all through the season. " * 2
        lines += [f"{shop} sold {', '.join(sentence)}. {filler}", ""]
    return "\n".join(lines).encode(), data.encode(), SETUP, given
