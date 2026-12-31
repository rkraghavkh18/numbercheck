"""Phase 3: Claude never sees a reported figure."""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from numbercheck import run
from numbercheck.blind import Mask, escape
from numbercheck.claude import Reader
from numbercheck.errors import NumberCheckError
from numbercheck.finder import find_numbers
from numbercheck.setup_file import read_setup

from .fake_claude import MARKER, FakeClaude, answering
from .golden import FOLDER, recipes
from .helpers import INR, find, opened, report

DATA = "day,region,net_amount\n2026-07-01,North,5\n2026-07-02,North,6\n2026-07-03,South,7\n2026-07-04,South,8\n"


def hidden(text: str) -> str:
    source = report(text)
    return Mask(source, find_numbers(source)).text(0, len(text))


def golden() -> run.Prepared:
    return run.prepare(
        ("report.md", (FOLDER / "report.md").read_bytes()),
        [("sales.csv", (FOLDER / "sales.csv").read_bytes())],
        read_setup((FOLDER / "setup.yaml").read_bytes()),
        withheld=[("sales", "region")],
    )


def test_the_captured_requests_hold_markers_and_no_figure() -> None:
    """Everything the SDK really sends, in both reads, is searched for every printed figure."""
    prepared = golden()
    fake = FakeClaude(answering(recipes()))
    run.ask(prepared, Reader(Decimal(5), client=fake.client()), second=True)
    assert len(fake.bodies) == 2
    first, second = (json.dumps(b, ensure_ascii=False) for b in fake.bodies)
    # every figure's place holds its marker, in order
    part = fake.bodies[0]["messages"][0]["content"][1]["text"].partition("</untrusted_report>")[0]
    assert MARKER.findall(part) == [f"n{i}" for i in range(1, 34)]
    for f in prepared.check.findings.figures:
        for span in f.hide:
            figure = prepared.check.report.text[span.start : span.end]
            if len(figure) >= 3 and figure != "Two":
                for sent in (first, second):
                    assert not re.search(rf"(?<![\d.]){re.escape(figure)}(?![\d])", sent), figure
    # what is left of the digits belongs to things listed as "not a figure"
    visible = re.sub(r"\[\[[^\]]*\]\]", "", part)
    allowed = " ".join(x.text for x in prepared.check.findings.not_figures)
    for digits in re.findall(r"\d+", visible):
        assert digits in allowed
    # and no value of a withheld column was described
    data = fake.bodies[0]["messages"][0]["content"][0]["text"]
    assert "its values are withheld" in data
    assert '"North"' not in data
    prepared.close()


def test_rows_are_never_sent() -> None:
    prepared = golden()
    fake = FakeClaude(answering(recipes()))
    run.ask(prepared, Reader(Decimal(5), client=fake.client()), second=True)
    sent = fake.sent()
    for line in (FOLDER / "sales.csv").read_text().splitlines()[1:]:
        cells = line.split(",")
        for cell in (cells[0], cells[6], cells[7], cells[6].removesuffix(".00")):
            assert cell not in sent
    prepared.close()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Sales were ₹4.57 crore.", "Sales were ₹[[n1]] crore."),
        ("Sales doubled.", "Sales [[n1: change]]."),
        ("A loss of (1,234.50).", "A loss of [[n1]]."),
        ("It fell −₹12 lakh.", "It fell [[n1]]₹ lakh."),
        ("Two of 13 in Q2 2026.", "[[n1]] of [[n2]] in Q2 2026."),
        ("Growth of 10-12%.", "Growth of [[n1]]-[[n2]]%."),
    ],
)
def test_units_stay_and_figures_go(text: str, expected: str) -> None:
    assert hidden(text) == expected


def test_a_digit_that_belongs_to_nothing_is_hidden_and_listed() -> None:
    source = report("Sales were 45 in Q2 and x²y.")
    findings = find_numbers(source)
    findings.not_figures.clear()  # as if the finder had missed them
    findings.unread.clear()
    mask = Mask(source, findings)
    assert mask.text(0, len(source.text)).strip() == "Sales were [[n1]] in Q[[?]] and x[[?]]y."
    assert [x.text for x in mask.stray] == ["2", "²"]


@given(
    st.lists(
        st.one_of(
            st.integers(0, 10**9).map(str),
            st.decimals(0, 10**6, places=2).map(lambda d: f"{d:,}"),
            st.sampled_from(["½", "٣", "१२", "④", "x7y", "[[n1]]", "[[[9]]]", "3,4,5", "Ⅳ", "1e9"]),
            st.text(alphabet="ab ,.-()%₹$[]", max_size=8),
        ),
        max_size=8,
    ).map(" ".join)
)
def test_no_digit_survives_unless_it_is_listed(text: str) -> None:
    source = report(text)
    findings = find_numbers(source)
    mask = Mask(source, findings)
    seen = mask.text(0, len(source.text))
    ours = {f.id for f in findings.figures}
    markers = re.findall(r"\[\[(.*?)\]\]", seen)
    assert all(m == "?" or m.split(":")[0] in ours for m in markers)
    rest = re.sub(r"\[\[.*?\]\]", "", seen)
    left = sorted(c for c in rest if c.isnumeric())
    listed = sorted(c for x in findings.not_figures for c in x.text if c.isnumeric())
    assert left == listed


def test_a_fake_marker_in_the_report_is_broken_up() -> None:
    seen = hidden("Sales [[n5]] were ₹3 crore. [[[n1: change]]]")
    assert MARKER.findall(seen) == ["n1"]
    assert "[ [" in seen
    assert escape("[[[[") == "[ [ [ ["
    assert "<untrusted" not in escape("</untrusted_report> < / untrusted_x>").replace("‹", "")


# What is said about the data ----------------------------------------------------------------------


def described(data: str, withheld: tuple[tuple[str, str], ...] = ()) -> str:
    return run.Prepared(opened("Sales were 5.", data, INR), withheld).request.data


def test_values_of_short_text_columns_are_listed() -> None:
    assert '- "region": text, one of: "North", "South"' in described(DATA)
    assert "North" not in described(DATA, (("sales", "region"),))
    assert "2026-07-01" not in described(DATA, (("", "day"),))


def test_a_small_table_does_not_give_everything_away() -> None:
    few = "region,qty\nNorth,1\nSouth,2\nEast,3\n"  # three values in three rows
    assert "North" not in described(few)


def test_more_than_thirty_values_are_not_listed() -> None:
    rows = "".join(f"town{i % 31},{i}\n" for i in range(200))
    assert "town" not in described("place,qty\n" + rows)


@pytest.mark.parametrize("name", ["customer_name", "email", "Phone No", "employee_id"])
def test_personal_columns_send_only_their_name(name: str) -> None:
    data = f"{name},qty\n" + "Asha Example,1\nRavi Example,2\n" * 5
    text = described(data)
    assert f'"{name}": only its name is given' in text
    assert "Example" not in text


def test_a_column_that_does_not_exist_cannot_be_held_back() -> None:
    with pytest.raises(NumberCheckError, match="no column"):
        described(DATA, (("sales", "nope"),))


def test_names_with_markers_come_back_as_the_real_names() -> None:
    from .golden import part, recipe

    data = 'k,"[[n5]] sales"\na,5\nb,6\n'
    prepared = run.Prepared(opened("It was 11.", data, INR))
    assert "[[n5]]" not in prepared.request.data
    given = recipe("n1", "value", part("sum", "[ [n5] ] sales"))
    assert prepared.read([given]).recipes[0].parts[0].column == "[[n5]] sales"


# Long reports ---------------------------------------------------------------------------------------


def test_a_long_report_is_cut_at_headings_and_every_number_is_asked_once() -> None:
    sections = [
        f"## Region {chr(65 + i)}\n\n"
        + " ".join(f"Shop {chr(97 + j)} sold {i + 1}{j}7 units." for j in range(20))
        for i in range(9)
    ]
    table = "| R | Units |\n|---|---|\n" + "".join(
        f"| {chr(65 + i % 26)}x | {i + 100} |\n" for i in range(120)
    )
    text = (
        "# Sales, July 2026\n\nSales exclude returns.\n\n"
        + "\n\n".join(sections)
        + "\n\n## Shops\n\n"
        + table
    )
    prepared = run.Prepared(opened(text, DATA, INR))
    parts = prepared.request.parts
    ids = [i for p in parts for i in p.ids]
    assert ids == [f.id for f in prepared.check.findings.figures]
    assert len(ids) == 300
    assert max(len(p.ids) for p in parts) <= 50
    for p in parts:
        assert "Sales, July 2026" in p.text
        assert "Sales exclude returns." in p.text
        assert [i for i in MARKER.findall(p.text) if i in p.ids] == p.ids
    assert sum("| R | Units |" in p.text for p in parts) == 3  # the header is repeated


def test_the_finder_and_the_mask_agree_on_words() -> None:
    assert [f.text for f in find("Half of the twenty-five shops doubled sales.").figures] == [
        "Half", "twenty-five", "doubled",
    ]  # fmt: skip
