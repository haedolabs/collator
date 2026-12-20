"""Field values: each is checked against its type in the profile and stored as text.

Types: text, date (day, month, year, or approximate), number (kept as written), category (from a
list), link (to another record), and quote (evidence, handled by the records module).
"""
from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from . import CollatorError

DATE_RE = re.compile(r"^(?P<about>about |~ ?)?(?P<y>\d{4})(?:-(?P<m>\d{1,2})(?:-(?P<d>\d{1,2}))?)?$", re.I)
NUMBER_RE = re.compile(r"^[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?$")
MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


class FieldError(CollatorError):
    pass


@dataclass(frozen=True)
class DateValue:
    year: int
    month: Optional[int] = None
    day: Optional[int] = None
    approximate: bool = False

    @property
    def precision(self) -> str:
        return "day" if self.day is not None else ("month" if self.month is not None else "year")

    @property
    def text(self) -> str:
        s = f"{self.year:04d}"
        if self.month is not None:
            s += f"-{self.month:02d}"
            if self.day is not None:
                s += f"-{self.day:02d}"
        return ("about " if self.approximate else "") + s

    def sort_key(self):
        return (self.year, self.month or 0, self.day or 0, 1 if self.approximate else 0)

    def display(self) -> str:
        if self.day is not None:
            s = f"{MONTHS[self.month - 1]} {self.day}, {self.year}"
        elif self.month is not None:
            s = f"{MONTHS[self.month - 1]} {self.year}"
        else:
            s = str(self.year)
        return ("about " if self.approximate else "") + s


def parse_date(raw: str) -> DateValue:
    m = DATE_RE.match(raw.strip())
    if not m:
        raise FieldError(f"{raw!r} is not a date Collator reads: write 2026-03-03, 2026-03, 2026, or about 1985")
    year = int(m["y"])
    month = int(m["m"]) if m["m"] is not None else None
    day = int(m["d"]) if m["d"] is not None else None
    try:
        if year < 1:
            raise ValueError
        if day is not None:
            _dt.date(year, month, day)
        elif month is not None and not 1 <= month <= 12:
            raise ValueError
    except ValueError:
        raise FieldError(f"{raw!r} is not a real date")
    return DateValue(year, month, day, bool(m["about"]))


def parse_number(raw: str) -> Decimal:
    """The number a field holds, exactly as written: a table's rules compare amounts to the cent at any size."""
    s = raw.strip()
    if not s or not NUMBER_RE.match(s) or not re.search(r"\d", s):
        raise FieldError(
            f"{raw!r} is not a number: write it without its unit or symbol (such as 1850, -0.04, or 4,250.00), "
            "and put the unit in its own field"
        )
    return Decimal(s.replace(",", "").replace("−", "-"))


def category_values(profile_data: dict, spec: dict):
    values = spec.get("values")
    if isinstance(values, str) and values.startswith("@"):
        return profile_data.get("vocabularies", {}).get(values[1:], [])
    return values or []


def normalize(profile_data: dict, name: str, spec: dict, raw, records: dict) -> str:
    """Checks one value against its field type and returns the text to store."""
    if raw is None:
        raise FieldError(f"{name}: no value")
    value = str(raw).strip()
    ftype = spec["type"]
    if ftype == "quote":
        raise FieldError(f"{name} is evidence: give it with --quote and --at, not --set")
    if not value:
        raise FieldError(f"{name}: empty")
    if ftype == "text":
        return value
    if ftype == "date":
        return parse_date(value).text
    if ftype == "number":
        parse_number(value)
        return value
    if ftype == "category":
        allowed = category_values(profile_data, spec)
        for v in allowed:
            if v.lower() == value.lower():
                return v
        raise FieldError(f"{name}: {value!r} is not one of {', '.join(allowed)}")
    if ftype == "link":
        target = records.get(value)
        if target is None:
            raise FieldError(f"{name}: no record {value}")
        if target["type"] != spec["link_to"]:
            raise FieldError(f"{name}: {value} is a {target['type']}, not a {spec['link_to']}")
        return value
    raise FieldError(f"{name}: unknown field type {ftype}")
