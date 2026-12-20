"""Spreadsheet-safe cells for generated CSV reports, not raw table exports."""
from __future__ import annotations


_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def cell(value) -> str:
    text = "" if value is None else str(value)
    if text and (text[0] in _FORMULA_STARTS or text.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@")):
        return "'" + text
    return text
