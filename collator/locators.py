"""One way of pointing into any source: `<source id>#<place>`.

Places:
  p12          page 12              p12:l4-7    lines 4 to 7 of page 12
  m3           message 3            m3:l2-5     lines 2 to 5 of message 3
  l10-12       lines 10 to 12 of a text or Word file
  row:5        data row 5 of a table (the header is not a row)
  row:5/col:amount                  one cell
  json:/main/r                      a JSON Pointer (RFC 6901) into a data file; `json:` is the whole file
  image, frame:1250                  the upright photo, or a video frame at 1,250 milliseconds
  frame:1250/obs:2                   its second visual observation (reviewable, not a text passage)

Page, message, row, and line numbers start at 1. A source id with no place means the whole source.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from . import CollatorError

SOURCE_ID_RE = re.compile(r"^src-[0-9a-f]{12}$")
_LINES = r"(?::l(?P<l1>[0-9]+)(?:-(?P<l2>[0-9]+))?)?"
_OBS = r"(?:/obs:(?P<obs>[1-9][0-9]*))?"
_PATTERNS = (
    ("image", re.compile(r"^image" + _OBS + r"$", re.ASCII)),
    ("frame", re.compile(r"^frame:(?P<unit>[0-9]{1,15})" + _OBS + r"$", re.ASCII)),
    ("page", re.compile(r"^p(?P<unit>[0-9]+)" + _LINES + r"$", re.ASCII)),
    ("message", re.compile(r"^m(?P<unit>[0-9]+)" + _LINES + r"$", re.ASCII)),
    ("lines", re.compile(r"^l(?P<l1>[0-9]+)(?:-(?P<l2>[0-9]+))?$", re.ASCII)),
    ("row", re.compile(r"^row:(?P<unit>[0-9]+)(?:/col:(?P<col>.+))?$", re.ASCII)),
    ("json", re.compile(r"^json:(?P<unit>(?:/.*)?)$", re.ASCII)),
)


class LocatorError(CollatorError):
    pass


@dataclass(frozen=True)
class Locator:
    source_id: str
    kind: str  # source, page, message, lines, row, json
    unit: Optional[str] = None  # page, message, or row number; or a JSON Pointer
    line_start: Optional[int] = None
    line_end: Optional[int] = None
    col: Optional[str] = None
    observation: Optional[int] = None

    @property
    def visual(self) -> bool:
        return self.kind in ("image", "frame")

    @property
    def place(self) -> str:
        k = self.kind
        if k == "source":
            return ""
        if self.visual:
            base = "image" if k == "image" else f"frame:{self.unit}"
            return base + (f"/obs:{self.observation}" if self.observation else "")
        if k in ("page", "message"):
            return ("p" if k == "page" else "m") + str(self.unit) + _lines(self.line_start, self.line_end, ":l")
        if k == "lines":
            return _lines(self.line_start, self.line_end, "l")
        if k == "row":
            return f"row:{self.unit}" + (f"/col:{self.col}" if self.col else "")
        if k == "json":
            return f"json:{self.unit or ''}"
        raise LocatorError(f"unknown kind of place: {k}")

    def __str__(self) -> str:
        place = self.place
        return self.source_id + ("#" + place if place else "")

    def block(self) -> "Locator":
        """The same place without its lines or column."""
        if self.kind in ("page", "message", "row") or self.visual:
            return Locator(self.source_id, self.kind, self.unit)
        return self


def _lines(a: Optional[int], b: Optional[int], prefix: str) -> str:
    if a is None:
        return ""
    if b is None or b == a:
        return f"{prefix}{a}"
    return f"{prefix}{a}-{b}"


def parse(text: str) -> Locator:
    s = text.strip()
    sid, sep, place = s.partition("#")
    if not SOURCE_ID_RE.fullmatch(sid):
        raise LocatorError(f"not a source id: {sid!r} (source ids look like src-0123456789ab)")
    if not sep:
        return Locator(sid, "source")
    if not place:
        raise LocatorError(f"not a place Collator knows: {place!r}")
    for kind, rx in _PATTERNS:
        m = rx.fullmatch(place)
        if not m:
            continue
        gd = m.groupdict()
        l1 = int(gd["l1"]) if gd.get("l1") else None
        l2 = int(gd["l2"]) if gd.get("l2") else None
        if l1 is not None and (l1 < 1 or (l2 is not None and l2 < l1)):
            raise LocatorError(f"lines must count up from 1: {place!r}")
        unit = gd.get("unit")
        if kind in ("page", "message", "row"):
            if int(unit) < 1:
                raise LocatorError(f"pages, messages, and rows count from 1: {place!r}")
            unit = str(int(unit))
        if kind == "frame":
            unit = str(int(unit))
        obs = int(gd["obs"]) if gd.get("obs") else None
        return Locator(sid, kind, unit, l1, l2, gd.get("col"), obs)
    raise LocatorError(f"not a place Collator knows: {place!r}")
