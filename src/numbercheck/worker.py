"""Parsing happens here, in a separate process with limits on time and memory, so a file that
is made to hang or to fill the memory cannot take the app with it.

`run` is called by the app. `main` is the other side: it reads a job from standard input and
writes the answer to a file.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import limits
from .data_model import DataFile, DateOrder
from .document import Report
from .errors import FileRefused
from .finder import Findings, find_numbers
from .home import reading_folder
from .numerals import NumberStyle

_CRASH = "This file could not be read. It may be damaged."


def _call(job: dict[str, Any], content: bytes, folder: Path, seconds: float) -> dict[str, Any]:
    source = folder / "input"
    source.write_bytes(content)
    answer = folder / "answer.json"
    keep = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT")
    }
    try:
        done = subprocess.run(  # noqa: S603 - our own module, no shell, no user text in the arguments
            [sys.executable, "-I", "-m", "numbercheck.worker", str(folder)],
            input=json.dumps(job).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=keep,
            cwd=folder,
            timeout=seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise FileRefused(
            f"This file took longer than {seconds:g} seconds to read, so it was stopped."
        ) from exc
    finally:
        source.unlink(missing_ok=True)
    if done.returncode != 0 or not answer.exists():
        raise FileRefused(_CRASH)
    out: dict[str, Any] = json.loads(answer.read_text(encoding="utf-8"))
    if "refused" in out:
        raise FileRefused(out["refused"])
    return out


def read_figures(
    name: str,
    content: bytes,
    style: NumberStyle = "western",
    seconds: float = limits.PARSE_SECONDS,
) -> tuple[Report, Findings]:
    """A report and every number in it. The numbers are looked for in the same process, because a
    text can be made so that this takes long too."""
    with reading_folder() as folder:
        job = {"role": "report", "name": name, "style": style}
        out = _call(job, content, folder, seconds)
    report = Report.model_validate(out["report"])
    report.sha256 = hashlib.sha256(content).hexdigest()
    return report, Findings.model_validate(out["findings"])


def read_report(name: str, content: bytes, seconds: float = limits.PARSE_SECONDS) -> Report:
    return read_figures(name, content, seconds=seconds)[0]


@contextlib.contextmanager
def read_data(
    name: str,
    content: bytes,
    style: NumberStyle = "western",
    dates: DateOrder = "",
    seconds: float = limits.PARSE_SECONDS,
) -> Iterator[DataFile]:
    """The tables of a data file. Their normalised copies exist only inside the `with`."""
    with reading_folder() as folder:
        job = {"role": "data", "name": name, "style": style, "dates": dates}
        out = _call(job, content, folder, seconds)
        file = DataFile.model_validate(out["data"])
        file.sha256 = hashlib.sha256(content).hexdigest()
        yield file


def _limit_resources() -> None:
    with contextlib.suppress(ImportError, ValueError, OSError):
        import resource

        # macOS does not enforce an address-space limit, so there the time limit is the guard
        for name, value in (
            ("RLIMIT_AS", limits.PARSE_MEMORY_BYTES),
            ("RLIMIT_CPU", int(limits.PARSE_SECONDS)),
            ("RLIMIT_CORE", 0),
        ):
            with contextlib.suppress(ValueError, OSError):
                resource.setrlimit(getattr(resource, name), (value, value))


def _work(job: dict[str, Any], content: bytes, folder: Path) -> dict[str, Any]:
    from .safety import check_file

    name = str(job["name"])
    kind = check_file(name, content, str(job["role"]))
    if job["role"] == "report":
        if kind in ("md", "txt"):
            from .text_reader import read_text_report

            report = read_text_report(name, kind, content)
        elif kind == "docx":
            from .word_reader import read_word

            report = read_word(name, content)
        else:
            from .pdf_reader import read_pdf

            report = read_pdf(name, content)
        if len(report.text) > limits.REPORT_CHARS:
            raise FileRefused("This report has more text than NumberCheck can handle.")
        if not report.text.strip():
            raise FileRefused("This report has no text in it.")
        findings = find_numbers(report, job.get("style", "western"))
        return {
            "report": report.model_dump(mode="json"),
            "findings": findings.model_dump(mode="json"),
        }
    from . import data_reader

    options = data_reader.Options(job.get("style", "western"), job.get("dates", ""))
    reader = data_reader.read_csv if kind == "csv" else data_reader.read_xlsx
    tables, not_read = reader(name, content, options, folder)
    file = DataFile(name=name, sha256="", tables=tables, not_read=not_read)
    return {"data": file.model_dump(mode="json")}


def main() -> int:
    _limit_resources()
    folder = Path(sys.argv[1])
    job = json.loads(sys.stdin.buffer.read())
    content = (folder / "input").read_bytes()
    try:
        out = _work(job, content, folder)
    except FileRefused as exc:
        out = {"refused": str(exc)}
    except MemoryError:
        out = {"refused": "This file needs too much memory to read."}
    except RecursionError:
        out = {"refused": "This file is nested too deeply to read."}
    (folder / "answer.json").write_text(json.dumps(out), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
