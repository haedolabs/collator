"""Word (.docx): the body's paragraphs, one per line, in order. Deleted tracked changes are left out.

Headers, footers, footnotes, endnotes, and comments are not read yet; coverage says so when they exist.
"""
from __future__ import annotations

import re
import zipfile

from collator.textfmt import Block

from . import Extraction, coverage
from . import xlsx as archive

READER = {"name": "docx", "version": 1}
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SKIP = {W + "delText", W + "instrText"}
_OTHER_PARTS = re.compile(r"^word/(header|footer)\d*\.xml$|^word/(footnotes|endnotes|comments)\.xml$")


def extract(path) -> Extraction:
    with zipfile.ZipFile(path) as z:
        archive.check_archive(z)
        xml = archive.read_member(z, "word/document.xml", archive._Budget())
        others = sorted({re.sub(r"\d*\.xml$", "", n.split("/", 1)[1]) for n in z.namelist() if _OTHER_PARTS.match(n)})
    root = archive.parse_xml(xml)
    lines = []
    _walk(root, lines)
    notes = []
    if others:
        notes.append("not read yet: " + ", ".join(others))
    if not any(line.strip() for line in lines):
        return Extraction(coverage=coverage("unread", 1, 0, "docx", notes + ["no text in the body"]), extractor=READER)
    return Extraction(blocks=[Block("doc", "", lines)], coverage=coverage("read", 1, 1, "docx", notes), extractor=READER)


def _walk(el, out) -> None:
    if el.tag == W + "p":
        parts = []
        _collect(el, parts, out)
        out.extend("".join(parts).split("\n"))
    else:
        for child in el:
            _walk(child, out)


def _collect(el, parts, out) -> None:
    for child in el:
        tag = child.tag
        if tag == W + "p":  # a paragraph inside a text box: its own line
            _walk(child, out)
        elif tag == W + "t":
            parts.append(child.text or "")
        elif tag == W + "tab":
            parts.append("\t")
        elif tag in (W + "br", W + "cr"):
            parts.append("\n")
        elif tag in _SKIP:
            continue
        else:
            _collect(child, parts, out)
