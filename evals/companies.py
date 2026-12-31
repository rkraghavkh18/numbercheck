"""Three made-up companies: their data, their words and how they write money.

A web search on 31 December 2026 found no company with any of these names.
"""

from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass
from fractions import Fraction

from .truth import Month


@dataclass(frozen=True)
class Company:
    key: str
    name: str
    currency: str
    sign: str
    style: str  # how numbers are written
    fiscal: int  # the month in which the year starts
    # the main table
    table: str
    id: str
    who: str
    date: str
    place: str
    places: tuple[str, ...]
    kind: str
    kinds: tuple[str, ...]
    status: str
    good: str
    bad: tuple[tuple[str, int], ...]  # left out of the figures, with their share in percent
    units: str
    money: str
    cost: str
    prices: tuple[int, int]
    cents: int  # the smallest step of an amount, as a part of one: 100 for cents, 1 for whole
    # words
    term: str
    was: str
    it: str
    also: tuple[str, ...]  # other names for the term, agreed in a setup file
    record: str
    records: str
    good_word: str
    bad_word: str
    unit_word: str
    who_word: str
    at: str
    kind_words: tuple[str, ...]
    cost_word: str
    left_out: str
    targets: bool = False


ALDERWICK = Company(
    key="alderwick", name="Alderwick Stays", currency="GBP", sign="£", style="western", fiscal=1,
    table="bookings", id="booking_ref", who="guest_id", date="check_in",
    place="hotel", places=("Harbour House", "Mill Lane", "Old Station", "Orchard Court"),
    kind="channel", kinds=("Direct", "Agency", "Corporate"),
    status="status", good="Completed", bad=(("Cancelled", 9), ("No-show", 4)),
    units="nights", money="room_revenue", cost="running_cost", prices=(1_800, 46_000), cents=1,
    term="room revenue", was="was", it="it", also=("revenue", "takings"),
    record="booking", records="bookings", good_word="completed", bad_word="cancelled",
    unit_word="room nights", who_word="guests", at="at",
    kind_words=("Direct bookings", "Agency bookings", "Corporate bookings"),
    cost_word="running costs", left_out="cancelled bookings and no-shows", targets=True,
)  # fmt: skip

TARNBROOK = Company(
    key="tarnbrook", name="Tarnbrook Freight", currency="USD", sign="$", style="western", fiscal=7,
    table="shipments", id="shipment_no", who="customer_id", date="shipped_on",
    place="lane", places=("Coastal", "Inland", "Northern", "Island"),
    kind="service", kinds=("Express", "Standard", "Bulk"),
    status="status", good="Delivered", bad=(("Returned", 11),),
    units="pallets", money="freight_charge", cost="handling_cost", prices=(3_000, 92_000), cents=100,
    term="freight income", was="was", it="it", also=("income", "turnover"),
    record="shipment", records="shipments", good_word="delivered", bad_word="returned",
    unit_word="pallets", who_word="customers", at="on",
    kind_words=("Express shipments", "Standard shipments", "Bulk shipments"),
    cost_word="handling costs", left_out="returned shipments",
)  # fmt: skip

INDRAVAN = Company(
    key="indravan", name="Indravan Agro", currency="INR", sign="₹", style="indian", fiscal=4,
    table="orders", id="order_no", who="dealer_code", date="order_date",
    place="state", places=("Gujarat", "Karnataka", "Maharashtra", "Telangana"),
    kind="category", kinds=("Pumps", "Seeds", "Sprayers", "Tools"),
    status="status", good="Confirmed", bad=(("Cancelled", 12),),
    units="units", money="net_amount", cost="cost_amount", prices=(90_000, 3_200_000), cents=1,
    term="net sales", was="were", it="they", also=("sales", "turnover"),
    record="order", records="orders", good_word="confirmed", bad_word="cancelled",
    unit_word="units", who_word="dealers", at="in",
    kind_words=("Pumps", "Seeds", "Sprayers", "Tools"),
    cost_word="product costs", left_out="cancelled orders",
)  # fmt: skip

COMPANIES = {c.key: c for c in (ALDERWICK, TARNBROOK, INDRAVAN)}


def add_months(month: Month, by: int) -> Month:
    index = month[0] * 12 + month[1] - 1 + by
    return index // 12, index % 12 + 1


def rows(company: Company, months: list[Month], each: int, chance: random.Random) -> str:
    """The main table as CSV. Every place and kind has its own weight, which drifts with time."""
    weights = {name: chance.uniform(0.6, 1.8) for name in (*company.places, *company.kinds)}
    who = [f"{company.who[0].upper()}{chance.randrange(1000, 9999)}" for _ in range(each * 3)]
    lines = [
        ",".join(
            [company.id, company.date, company.who, company.place, company.kind, company.status,
             company.units, company.money, company.cost]
        )
    ]  # fmt: skip
    number = chance.randrange(1_000, 40_000)
    for month in months:
        for name in weights:
            weights[name] *= chance.uniform(0.85, 1.2)
        level = chance.uniform(0.85, 1.2)
        days = sorted(chance.randrange(1, 28) for _ in range(each + chance.randrange(-3, 4)))
        for day in days:
            number += chance.randrange(1, 4)
            place = chance.choices(company.places, [weights[p] for p in company.places])[0]
            kind = chance.choices(company.kinds, [weights[k] for k in company.kinds])[0]
            status, draw = company.good, chance.randrange(100)
            for name, share in company.bad:
                if draw < share:
                    status = name
                    break
                draw -= share
            low, high = company.prices
            size = chance.betavariate(1.4, 3.2)
            money = Fraction(
                int((low + (high - low) * size * level) * company.cents), company.cents
            )
            cost = Fraction(int(money * Fraction(chance.randrange(52, 88), 100) * company.cents), company.cents)  # fmt: skip
            units = max(1, round(size * chance.uniform(20, 60)))
            lines.append(
                ",".join(
                    [f"{company.id[0].upper()}-{number}", dt.date(*month, day).isoformat(),
                     chance.choice(who), place, kind, status, str(units), plain(money, company.cents),
                     plain(cost, company.cents)]
                )
            )  # fmt: skip
    return "\n".join(lines) + "\n"


def targets(company: Company, months: list[Month], each: int, chance: random.Random) -> str:
    """What each place was meant to earn in a month."""
    low, high = company.prices
    usual = (low + (high - low) * 0.3) * each / len(company.places)
    lines = [f"month_start,{company.place},revenue_target"]
    for month in months:
        for place in company.places:
            lines.append(
                f"{dt.date(*month, 1).isoformat()},{place},{round(usual * chance.uniform(0.7, 1.4), -2):.0f}"
            )
    return "\n".join(lines) + "\n"


def plain(value: Fraction, cents: int) -> str:
    whole, rest = divmod(value * cents, cents)
    return f"{int(whole)}" if cents == 1 else f"{int(whole)}.{int(rest):02d}"
