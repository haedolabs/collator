"""The primary Accounting date and an independently recorded transaction day."""
from __future__ import annotations

import re

from . import locators, package_reports, tables


POSTING = re.compile(r"(?:post(?:ed|ing)?[ _-]*date|date[ _-]*posted)", re.I)
TRANSACTION = re.compile(
    r"(?:(?:transaction|trans\.?|txn\.?)[ _-]*date|date[ _-]*of[ _-]*transaction|date[ _-]*transacted)", re.I)


def _headers(columns, role):
    return [column for column in columns if role.fullmatch(column.strip())]


def primary_headers(columns, aliases):
    """Resolve a new automatic binding; explicit mappings and saved bindings never come here."""
    posted = _headers(columns, POSTING)
    transacted = _headers(columns, TRANSACTION)
    if transacted:
        primary = posted or [column for column in columns if column.strip().casefold() == "date"]
        if primary:
            return primary
        if len(transacted) > 1:
            return transacted
    declared = [column for column in columns if column.strip().casefold() in aliases]
    return declared or posted


def reader(columns, binding, original, date_format):
    """Read one separate physical column from live rows; certify a cell only if the original agrees."""
    candidates = _headers(columns, TRANSACTION)
    if len(candidates) != 1 or candidates[0] in binding["mapping"].values():
        return None
    column, = candidates
    printed = None

    def read(record):
        nonlocal printed
        raw = record["fields"].get(column)
        day = package_reports._day(raw, date_format)
        if not day or record.get("misfit"):
            return {}
        result = {"transaction_date": day, "transaction_date_column": column}
        origin = locators.parse(record["origin"]) if record.get("origin") else None
        if (origin and origin.source_id == binding["source"] and origin.kind == "row"
                and column == column.rstrip() and column.isprintable()):
            if printed is None:
                printed = {place: fields.get(column) for place, fields, misfit in tables.placed_rows(original) if not misfit}
            if printed.get(int(origin.unit)) == raw:
                result["transaction_date_at"] = str(locators.Locator(origin.source_id, "row", origin.unit, col=column))
        return result

    return read
