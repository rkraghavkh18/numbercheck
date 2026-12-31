"""What the documents claim: every test they name exists, and what they say about packages holds."""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SECURITY = (ROOT / "docs" / "SECURITY.md").read_text(encoding="utf-8")
RISKS = (
    "Prompt Injection", "Sensitive Information Disclosure", "Excessive Agency", "Supply Chain",
    "Data and Model Poisoning", "Unbounded Consumption", "Misinformation",
    "Hidden Context Exposure", "Vector and Embedding Weaknesses", "Improper Output Handling",
)  # fmt: skip


def claims() -> list[tuple[str, str]]:
    part = SECURITY.split("## Each claim and its test")[1].split("\n## ")[0]
    rows = [line.strip("| ").split(" | ") for line in part.splitlines() if line.startswith("| ")]
    return [(claim, tests) for claim, tests in rows if claim != "Claim"]


def test_every_security_claim_names_a_test_that_exists() -> None:
    assert len(claims()) > 35
    for claim, tests in claims():
        named = re.findall(r"`(test_\w+\.py)::(test_\w+)`", tests)
        assert named and tests.count("`") == 2 * len(named), claim
        for file, test in named:
            assert f"def {test}(" in (ROOT / "tests" / file).read_text(encoding="utf-8"), test


def test_no_test_is_skipped() -> None:
    for file in (ROOT / "tests").glob("*.py"):
        if file.name != Path(__file__).name:
            text = file.read_text(encoding="utf-8")
            assert not re.search(r"mark\.(skip|xfail)|pytest\.(skip|xfail|importorskip)", text), (
                file
            )


def test_the_risks_have_their_names_of_2026() -> None:
    rows = re.findall(r"^\| LLM(\d\d) ([^|]+) \|", SECURITY, re.M)
    assert rows == [(f"{i:02}", name) for i, name in enumerate(RISKS, 1)]


def test_every_package_is_fixed_by_its_hash() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    for package in lock["package"]:
        if package["name"] == "numbercheck":
            continue
        assert package["source"] == {"registry": "https://pypi.org/simple"}, package["name"]
        files = [*package.get("wheels", []), *([package["sdist"]] if "sdist" in package else [])]
        assert files and all(f["hash"].startswith("sha256:") for f in files), package["name"]


@pytest.mark.parametrize(
    ("path", "sha256"),
    [
        # from the npm packages htmx.org 2.0.11 and axe-core 4.14.1 (tests only)
        ("src/numbercheck/web/static/htmx.min.js", "d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717"),
        ("tests/vendor/axe.min.js", "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c"),
    ],
)  # fmt: skip
def test_the_scripts_kept_here_are_the_published_ones(path: str, sha256: str) -> None:
    assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == sha256
