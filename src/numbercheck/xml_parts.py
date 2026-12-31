"""Safe access to the XML parts of a Word or Excel file.

Names are compared without their namespace, because the strict variant of the format uses
different namespace addresses for the same elements. Only the namespaces of the format count:
Word leaves out what it doesn't know, so <other:t> must not pass for the text element <w:t>.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from collections.abc import Iterator
from functools import lru_cache
from typing import Any

from lxml import etree

from .errors import FileRefused

_FORMAT = (
    "http://schemas.openxmlformats.org/",
    "http://purl.oclc.org/ooxml/",
    "urn:schemas-microsoft-com:",
)
_DOCTYPE = "This file contains an XML document type, so it is not opened."
_EXTENSION = "http://schemas.microsoft.com/"
# A comment inside a text element would end the text there, although it isn't part of it
_SAFELY: dict[str, Any] = {
    "resolve_entities": False,
    "no_network": True,
    "load_dtd": False,
    "huge_tree": False,
    "remove_comments": True,
    "remove_pis": True,
}


def _refuse_doctype(content: bytes) -> None:
    head = content[:4096]
    wide = head.decode("utf-16", "ignore") if head[:2] in (b"\xff\xfe", b"\xfe\xff") else ""
    if (
        b"<!DOCTYPE" in head.upper()
        or b"<!ENTITY" in content.upper()
        or "<!DOCTYPE" in wide.upper()
    ):
        raise FileRefused(_DOCTYPE)


def parse(content: bytes) -> Any:
    _refuse_doctype(content)
    parser = etree.XMLParser(recover=False, **_SAFELY)
    try:
        root = etree.fromstring(content, parser)
    except etree.XMLSyntaxError as exc:
        raise FileRefused("This file is damaged and cannot be read.") from exc
    if (
        root.getroottree().docinfo.internalDTD is not None
    ):  # further down than the search above looks
        raise FileRefused(_DOCTYPE)
    return root


@lru_cache(maxsize=4096)
def _name(tag: str) -> str:
    """The name without its namespace. Microsoft's later additions keep an "ms:" in front, and
    names from anywhere else are empty."""
    space, _, name = tag.rpartition("}")
    if not space or space[1:].startswith(_FORMAT):
        return name
    return f"ms:{name}" if space[1:].startswith(_EXTENSION) else ""


def local(element: Any) -> str:
    tag = element.tag
    return _name(tag) if isinstance(tag, str) else ""


def attr(element: Any, name: str) -> str | None:
    for key, value in element.attrib.items():
        if _name(key) == name:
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
        # part names are the same in any capitals
        self._any_case = {name.lower(): name for name in self.names}
        if len(self._any_case) != len(self.names):
            raise FileRefused("This file has two parts with the same name, so it is not opened.")

    def spelled(self, name: str) -> str:
        """The name as the file spells it, or the name itself when there is no such part."""
        return self._any_case.get(name.lower(), name)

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
                tag=tuple("{*}" + tag for tag in tags),
                **_SAFELY,
            ):
                yield element
                element.clear()
                while element.getprevious() is not None:
                    del element.getparent()[0]
        except etree.XMLSyntaxError as exc:
            raise FileRefused("This file is damaged and cannot be read.") from exc

    def relations(self, part: str) -> list[tuple[str, str, str]]:
        """(id, kind, target part) for everything a part points to inside the file."""
        folder, name = posixpath.split(part)
        rels = self.spelled(posixpath.join(folder, "_rels", name + ".rels"))
        if rels not in self.names:
            return []
        out = []
        for rel in self.xml(rels):
            if attr(rel, "TargetMode") == "External":
                continue
            target = attr(rel, "Target") or ""
            path = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
            kind = (attr(rel, "Type") or "").rsplit("/", 1)[-1]
            out.append((attr(rel, "Id") or "", kind, self.spelled(posixpath.normpath(path))))
        return out

    def main_part(self) -> str:
        for _, kind, target in self.relations(""):
            if kind == "officeDocument" and target in self.names:
                return target
        raise FileRefused("This file is damaged: its main part is missing.")
