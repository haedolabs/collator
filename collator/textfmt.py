"""The plain-text twin of a source: blocks of lines, each block headed by its place.

    #! collator text 1 src-0123456789ab
    === p1
    first line of page 1
    === p2
    ...

Blocks are pages (p<N>), messages (m<N>), table rows (row:<N>), a data file (json), or a whole
text or Word file (doc). A content line that would look like a header is escaped with a backslash.
Row lines are `column<TAB>value`; data lines are `pointer<TAB>value`. On a PDF page that has a text
layer and was also read by OCR, the lines after a line holding only OCR_MARK are the OCR reading. The
lines after a line holding only FAST_OCR_MARK are a reading by the fast OCR pass: on a page with a text
layer whose accurate pass found nothing, or kept beside a page's own reading that it holds clearly more
than. Either mark begins a page's OCR lines.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .locators import Locator

HEADER = "#! collator text 1"
LEGACY_HEADERS = ("#! evidence-engine text 1",)  # text copies written before 0.12, read as they are
OCR_MARK = "[OCR]"
FAST_OCR_MARK = "[fast OCR]"
OCR_MARKS = (OCR_MARK, FAST_OCR_MARK)
_ESCAPED_OCR_MARK = re.compile(r"^\\+(\[OCR\]|\[fast OCR\])$")


def guard_page_line(line: str) -> str:
    """Escape a content line that would otherwise collide with OCR_MARK or FAST_OCR_MARK."""
    if line in OCR_MARKS or _ESCAPED_OCR_MARK.fullmatch(line):
        return "\\" + line
    return line


def is_ocr_mark(line: str) -> bool:
    return line in OCR_MARKS


def ocr_start(lines) -> Optional[int]:
    """The index of a page's first line holding only an OCR mark, where its OCR lines begin, or None."""
    return next((i for i, line in enumerate(lines) if is_ocr_mark(line)), None)


FAST_NOTE = re.compile(r"fast OCR was tried on pages ([\d, ]+)\.")
MISSED_NOTE = re.compile(r"Neither OCR pass returned a reading on pages ([\d, ]+);")


def fallback_pages(cov) -> Tuple[List[int], List[int]]:
    """(pages read by fast OCR, pages with no OCR reading), where the accurate pass returned none. A reading made
    before these lists were kept names the same pages in its coverage notes."""
    cov = cov or {}
    if "fast_ocr_pages" in cov or "no_ocr_pages" in cov:
        return list(cov.get("fast_ocr_pages", ())), list(cov.get("no_ocr_pages", ()))
    notes = " ".join(cov.get("notes") or ())
    found = [pattern.search(notes) for pattern in (FAST_NOTE, MISSED_NOTE)]
    fast, missed = ([int(n) for n in re.findall(r"\d+", match.group(1))] if match else [] for match in found)
    return fast, missed


def fast_ocr_line(cov, unit, lines, index: int) -> bool:
    """Whether line `index` (from 0) of page `unit` holds text read by fast OCR: it follows FAST_OCR_MARK, or the
    page's OCR reading came from the fast pass, which is its whole text when the page was read by OCR alone. A
    reading made before FAST_OCR_MARK names those pages in its coverage, and their OCR lines follow OCR_MARK."""
    if not 0 <= index < len(lines) or is_ocr_mark(lines[index]):
        return False
    try:
        page = int(str(unit))
    except ValueError:
        page = None
    cov = cov or {}
    if FAST_OCR_MARK in lines[:index]:
        if page is not None and "fast_ocr_pages" in cov and "fast_kept_pages" in cov:
            return page in cov.get("fast_ocr_pages", ()) or page in cov.get("fast_kept_pages", ())
        return True
    if page is None or page not in fallback_pages(cov)[0]:
        return False
    start = ocr_start(lines)
    return page in cov.get("ocr_pages", ()) or (start is not None and index > start)


@dataclass
class Block:
    kind: str  # page, message, row, json, doc
    unit: str = ""
    lines: List[str] = field(default_factory=list)

    @property
    def tag(self) -> str:
        if self.kind == "page":
            return f"p{self.unit}"
        if self.kind == "message":
            return f"m{self.unit}"
        if self.kind == "row":
            return f"row:{self.unit}"
        if self.kind in ("json", "doc"):
            return self.kind
        raise ValueError(f"unknown block kind {self.kind!r}")


def _escape(line: str) -> str:
    return "\\" + line if line.startswith("=== ") or line.startswith("\\") else line


def _unescape(line: str) -> str:
    return line[1:] if line.startswith("\\") else line


def _clean(line: str) -> str:
    return line.replace("\r", "").replace("\n", " ")


def dumps(source_id: str, blocks: List[Block]) -> str:
    out = [f"{HEADER} {source_id}"]
    for b in blocks:
        out.append(f"=== {b.tag}")
        out.extend(_escape(_clean(line)) for line in b.lines)
    return "\n".join(out) + "\n"


def loads(text: str):
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    header = next((h for h in (HEADER, *LEGACY_HEADERS) if lines and lines[0].startswith(h)), None)
    if header is None:
        raise ValueError("not a text twin")
    source_id = lines[0][len(header):].strip()
    blocks: List[Block] = []
    current = None
    for raw in lines[1:]:
        if raw.startswith("=== "):
            current = _parse_tag(raw[4:])
            blocks.append(current)
        else:
            if current is None:
                raise ValueError("text before the first block")
            current.lines.append(_unescape(raw))
    return source_id, blocks


def _parse_tag(tag: str) -> Block:
    if tag in ("doc", "json"):
        return Block(tag)
    if tag.startswith("row:"):
        return Block("row", tag[4:])
    if tag[:1] == "p" and tag[1:].isdigit():
        return Block("page", tag[1:])
    if tag[:1] == "m" and tag[1:].isdigit():
        return Block("message", tag[1:])
    raise ValueError(f"unknown block {tag!r}")


def display(block: Block, line: str) -> str:
    """A line as a person reads it: `column: value` for rows, `pointer = value` for data."""
    if block.kind == "row":
        col, _, value = line.partition("\t")
        return f"{col}: {value}"
    if block.kind == "json":
        ptr, _, value = line.partition("\t")
        return f"{ptr} = {value}"
    if block.kind == "page" and _ESCAPED_OCR_MARK.fullmatch(line):
        return line[1:]
    return line


def line_locator(source_id: str, block: Block, index: int) -> Locator:
    """The locator of one line of a block (index counts from 0)."""
    n = index + 1
    if block.kind == "page":
        return Locator(source_id, "page", block.unit, n)
    if block.kind == "message":
        return Locator(source_id, "message", block.unit, n)
    if block.kind == "doc":
        return Locator(source_id, "lines", None, n)
    if block.kind == "row":
        return Locator(source_id, "row", block.unit, col=block.lines[index].partition("\t")[0])
    if block.kind == "json":
        return Locator(source_id, "json", block.lines[index].partition("\t")[0])
    raise ValueError(block.kind)


def lines_at(loc: Locator, blocks):
    """The (block, line index) pairs at a place, before column names or JSON pointers are added for display."""
    for block in blocks:
        if loc.kind == "source":
            indices = range(len(block.lines))
        elif ((loc.kind == "lines" and block.kind == "doc") or
              (loc.kind in ("page", "message") and block.kind == loc.kind and block.unit == loc.unit)):
            start, end = loc.line_start, loc.line_end or loc.line_start
            indices = range(start - 1, min(end, len(block.lines))) if start else range(len(block.lines))
        elif loc.kind == "row" and block.kind == "row" and block.unit == loc.unit:
            indices = (i for i, line in enumerate(block.lines) if loc.col is None or line.partition("\t")[0] == loc.col)
        elif loc.kind == "json" and block.kind == "json":
            ptr = loc.unit or ""
            indices = (i for i, line in enumerate(block.lines)
                       if not ptr or line.partition("\t")[0] == ptr or line.startswith(ptr + "/"))
        else:
            continue
        for i in indices:
            yield block, i
