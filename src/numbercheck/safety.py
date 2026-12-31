"""Checks made on a file before anything parses it."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from . import limits
from .errors import FileRefused

REPORT_TYPES = frozenset({"md", "txt", "docx", "pdf"})
DATA_TYPES = frozenset({"csv", "xlsx"})
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLD = {
    "doc": "Word 97-2003 (.doc)",
    "xls": "Excel 97-2003 (.xls)",
    "xlsb": "binary Excel (.xlsb)",
    "rtf": "Rich Text (.rtf)",
}
_MACRO = frozenset({"docm", "dotm", "xlsm", "xltm", "xlam"})
_MAIN_PART = {"docx": "word/", "xlsx": "xl/"}


def file_type(name: str) -> str:
    suffix = Path(name).suffix.lower().lstrip(".")
    return {"markdown": "md", "text": "txt"}.get(suffix, suffix)


def check_file(name: str, content: bytes, role: str) -> str:
    """Return the file's type, or refuse it with a message that says what to do."""
    kind = file_type(name)
    allowed = REPORT_TYPES if role == "report" else DATA_TYPES
    if kind in _MACRO:
        raise FileRefused(
            f"“.{kind}” files can contain macros, so they are not opened. "
            f"Save the file as .{kind[:-1]}x and try again."
        )
    if kind in _OLD:
        modern = "docx" if kind in ("doc", "rtf") else "xlsx"
        raise FileRefused(
            f"{_OLD[kind]} files are not supported. Save the file as .{modern} and try again."
        )
    if kind not in allowed:
        names = ", ".join(f".{t}" for t in sorted(allowed))
        raise FileRefused(f"A {role} file must be one of {names}. This one is “.{kind or '?'}”.")
    cap = limits.REPORT_BYTES if role == "report" else limits.DATA_BYTES
    if len(content) > cap:
        raise FileRefused(
            f"This file is {len(content) / limits.MB:.0f} MB. "
            f"The limit for a {role} file is {cap // limits.MB} MB."
        )
    if not content:
        raise FileRefused("This file is empty.")
    if kind in _MAIN_PART:
        if content.startswith(_OLE):
            raise FileRefused(
                "This file is protected with a password or is an old Office file with a new "
                "name. Remove the password, or save it again in the current format."
            )
        if not content.startswith(b"PK"):
            raise FileRefused(f"This file ends in .{kind} but its content is something else.")
        check_zip(content, kind)
    elif kind == "pdf":
        if b"%PDF-" not in content[:1024]:
            raise FileRefused("This file ends in .pdf but its content is something else.")
    elif content.startswith((b"PK\x03\x04", _OLE, b"%PDF-")) or (
        b"\x00" in content[:4096] and not content.startswith((b"\xff\xfe", b"\xfe\xff"))
    ):
        raise FileRefused(f"This file ends in .{kind} but its content is not text.")
    return kind


def check_zip(content: bytes, kind: str) -> None:
    """Refuse zip bombs, macros and damaged Office files without unpacking to disk.

    The sizes in a zip's directory can lie, so every entry is really unpacked once, in small
    pieces, with a running total.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError, NotImplementedError) as exc:
        raise FileRefused("This file is damaged and cannot be opened.") from exc
    if len(entries) > limits.ZIP_ENTRIES:
        raise FileRefused("This file has too many parts inside to be opened safely.")
    names = [e.filename for e in entries]
    if len(set(names)) != len(names):
        raise FileRefused("This file has two parts with the same name, so it is not opened.")
    if any(n.lower().endswith("vbaproject.bin") for n in names):
        raise FileRefused(
            "This file contains macros, so it is not opened. Save a copy without them."
        )
    if not any(n.startswith(_MAIN_PART[kind]) for n in names):
        raise FileRefused(f"This file ends in .{kind} but its content is something else.")
    total = 0
    for entry in entries:
        if entry.flag_bits & 0x1:
            raise FileRefused("This file is protected with a password. Remove it and try again.")
        size = 0
        try:
            with archive.open(entry) as part:
                while piece := part.read(limits.MB):
                    size += len(piece)
                    total += len(piece)
                    ratio = size / max(entry.compress_size, 1)
                    if total > limits.ZIP_UNPACKED_BYTES or (
                        size > limits.ZIP_RATIO_FROM and ratio > limits.ZIP_RATIO
                    ):
                        raise FileRefused(
                            "This file unpacks to far more data than its size suggests, "
                            "so it is not opened."
                        )
        except (zipfile.BadZipFile, OSError, EOFError, NotImplementedError, ValueError) as exc:
            raise FileRefused("This file is damaged and cannot be opened.") from exc
        except Exception as exc:
            if isinstance(exc, FileRefused):
                raise
            raise FileRefused("This file is damaged and cannot be opened.") from exc


def decode_text(content: bytes) -> tuple[str, str]:
    """Text files are UTF-8, or UTF-16 with a mark. Older files fall back to Windows-1252.
    Returns the text and a notice, empty when nothing was assumed."""
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return content.decode("utf-16"), ""
        except UnicodeDecodeError as exc:
            raise FileRefused("This text file is damaged and cannot be read.") from exc
    try:
        return content.decode("utf-8-sig"), ""
    except UnicodeDecodeError:
        try:
            text = content.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise FileRefused(
                "This file is not text in a known encoding. Save it as UTF-8."
            ) from exc
        return (
            text,
            "The file is not UTF-8. It was read as Windows-1252; check the special characters.",
        )
