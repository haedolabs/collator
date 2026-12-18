"""Resolve printed statement dates and native amount places without consulting a working table."""
from __future__ import annotations

import re
from collections import Counter
from datetime import date
from decimal import Decimal


PRECEDING_MAX_DAYS = 45


def period_day(text, since, until, style="mdy", allow_preceding=False):
    """Resolve a printed date within a statement, or the nearest preceding date when explicitly allowed."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?", text.strip())
    if not match or style not in ("mdy", "dmy"):
        return None
    first, last = date.fromisoformat(since), date.fromisoformat(until)
    if first > last:
        return None
    a, b = int(match[1]), int(match[2])
    month, day = (a, b) if style == "mdy" else (b, a)
    hits, preceding, after = [], [], []
    for year in range(first.year - 1, last.year + 2):
        if match[3] and not f"{year:04d}".endswith(match[3]):
            continue
        try:
            current = date(year, month, day)
        except ValueError:
            continue
        if first <= current <= last:
            hits.append(current)
            if len(hits) > 1:
                return None
        elif current < first:
            preceding.append(current)
        elif current > last:
            after.append(current)
    if hits:
        return hits[0].isoformat()
    if not allow_preceding or not preceding:
        return None
    candidate = max(preceding)
    if match[3]:
        return candidate.isoformat() if candidate < first and candidate <= last else None
    before_days = (first - candidate).days
    if not (0 < before_days <= PRECEDING_MAX_DAYS):
        return None
    if after and (min(after) - last).days < before_days:
        return None
    return candidate.isoformat()


_MAGNITUDE = r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}"
_PRICE = re.compile(rf"(?<![\w.,+$()−-])(?:\(\$?{_MAGNITUDE}\)|(?:[+−-]\$?|\$[+−-]){_MAGNITUDE}|\$?{_MAGNITUDE}[−-]?)(?![\w.,+$()−-])")
_WORD = re.compile(r"\w+")


def _number(token):
    value = Decimal(token.strip("()$−-").replace(",", "").replace("$", ""))
    return value.copy_negate() if any(c in token for c in "(-−") else value


def physical_amount_place(physical_row, value, native_page):
    """Locate a physical row's final amount when the native reader emits columns out of order.

    Both readings must be of the same original page. The physical reader supplies row membership;
    native words and the unique signed amount token supply an address in the registered reading.
    Direction in the dataset may be the inverse of the printed amount convention.
    """
    tokens = list(_PRICE.finditer(physical_row))
    if not tokens or physical_row[tokens[-1].end():].strip():
        return None
    printed = _number(tokens[-1][0])
    if printed.copy_abs() != value.copy_abs() or sum(_number(t[0]) == printed for t in tokens) != 1:
        return None
    wanted = Counter(_WORD.findall(physical_row.casefold()))
    present, hits = Counter(), []
    for line, at in native_page:
        present.update(_WORD.findall(line.casefold()))
        hits.extend(at for t in _PRICE.finditer(line) if _number(t[0]) == printed)
    return hits[0] if len(hits) == 1 and not wanted - present else None
