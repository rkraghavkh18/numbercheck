"""Safe access to the XML parts of a Word or Excel file.

Names are compared without their namespace, because the strict variant of the format uses
different namespace addresses for the same elements.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from collections.abc import Iterator
from typing import Any

from lxml import etree

from .errors import FileRefused


def _refuse_doctype(content: bytes) -> None:
    head = content[:4096]
    wide = head.decode("utf-16", "ignore") if head[:2] in (b"\xff\xfe", b"\xfe\xff") else ""
    if (
        b"<!DOCTYPE" in head.upper()
        or b"<!ENTITY" in content.upper()
        or "<!DOCTYPE" in wide.upper()
    ):
        raise FileRefused("This file contains an XML document type, so it is not opened.")


def parse(content: bytes) -> Any:
    _refuse_doctype(content)
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, recover=False
    )
    try:
        return etree.fromstring(content, parser)
    except etree.XMLSyntaxError as exc:
        raise FileRefused("This file is damaged and cannot be read.") from exc


def local(element: Any) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def attr(element: Any, name: str) -> str | None:
    for key, value in element.attrib.items():
        if key.rsplit("}", 1)[-1] == name:
            return str(value)
    return None


def switched_on(element: Any | None) -> bool:
    """An on/off property is on when it is present, unless it says otherwise."""
    if element is None:
        return False
    return (attr(element, "val") or "true").lower() not in ("0", "false", "off", "none")


def child(element: Any, name: str) -> Any | None:
    return next((c for c in element if local(c) == name), None)


class Package:
    """The parts of an Office file and the relationships between them."""

    def __init__(self, content: bytes) -> None:
        self.archive = zipfile.ZipFile(io.BytesIO(content))
        self.names = set(self.archive.namelist())

    def read(self, name: str) -> bytes:
        return self.archive.read(name)

    def xml(self, name: str) -> Any:
        return parse(self.read(name))

    def stream(self, name: str, tags: tuple[str, ...]) -> Iterator[Any]:
        """Elements of a large part, one at a time. The caller must not keep them."""
        content = self.read(name)
        _refuse_doctype(content)
        try:
            for _, element in etree.iterparse(
                io.BytesIO(content),
                events=("end",),
                resolve_entities=False,
                no_network=True,
                load_dtd=False,
                huge_tree=False,
            ):
                if local(element) in tags:
                    yield element
                    element.clear()
                    while element.getprevious() is not None:
                        del element.getparent()[0]
        except etree.XMLSyntaxError as exc:
            raise FileRefused("This file is damaged and cannot be read.") from exc

    def relations(self, part: str) -> list[tuple[str, str, str]]:
        """(id, kind, target part) for everything a part points to inside the file."""
        folder, name = posixpath.split(part)
        rels = posixpath.join(folder, "_rels", name + ".rels")
        if rels not in self.names:
            return []
        out = []
        for rel in self.xml(rels):
            if attr(rel, "TargetMode") == "External":
                continue
            target = attr(rel, "Target") or ""
            path = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
            kind = (attr(rel, "Type") or "").rsplit("/", 1)[-1]
            out.append((attr(rel, "Id") or "", kind, posixpath.normpath(path)))
        return out

    def main_part(self) -> str:
        for _, kind, target in self.relations(""):
            if kind == "officeDocument" and target in self.names:
                return target
        raise FileRefused("This file is damaged: its main part is missing.")
