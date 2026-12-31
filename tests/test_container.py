"""The Docker image, without building it. CI builds and runs it as well."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from numbercheck.errors import NumberCheckError
from numbercheck.web import server

ROOT = Path(__file__).parent.parent
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_all_addresses_are_only_for_a_container(tmp_path: Path) -> None:
    mark = tmp_path / "mark"
    with pytest.raises(NumberCheckError, match="only works inside a container"):
        server.everywhere((str(mark),))
    mark.touch()
    assert server.everywhere((str(mark),)) == "0.0.0.0"  # noqa: S104


def test_the_image_runs_as_a_normal_user_from_pinned_images() -> None:
    images = re.findall(r"^(?:FROM|COPY --from=)\s*(\S+)", DOCKERFILE, re.MULTILINE)
    assert images
    assert all("@sha256:" in i or i == "build" for i in images)
    assert re.search(r"^USER 1000:1000$", DOCKERFILE, re.MULTILINE)
    assert not re.search(r"API_KEY|^ADD", DOCKERFILE, re.MULTILINE)


@pytest.mark.parametrize("name", ["Dockerfile", "README.md"])
def test_the_documented_command_publishes_to_this_computer_only(name: str) -> None:
    text = (ROOT / name).read_text(encoding="utf-8")
    ports = re.findall(r"-p\s+(\S+)", text)
    assert ports or name == "README.md"
    assert all(p.startswith("127.0.0.1:") for p in ports)
