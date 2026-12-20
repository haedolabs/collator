"""Tables (.csv, .tsv): the first row names the columns; each later row is a block of `column<TAB>value`.

Empty cells are left out of the twin. Row numbers count data rows from 1, so a locator such as
`row:5/col:amount` names one cell.
"""
from __future__ import annotations

import csv
import io
import sys

from collator.textfmt import Block

from . import Extraction, coverage

READER = {"name": "table", "version": 1}

try:
    csv.field_size_limit(sys.maxsize)
except OverflowError:
    csv.field_size_limit(2**31 - 1)


def _decode(raw: bytes):
    """Strict decoding without silent U+FFFD substitution that merges distinct identities."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), []
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16"), []
    try:
        return raw.decode("utf-8"), []
    except UnicodeDecodeError:
        return raw.decode("cp1252"), ["not UTF-8; read as Windows-1252"]


def _flat(s: str) -> str:
    return s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")


def column_names(header) -> list:
    """Each column's name in a cell's address (`row:5/col:amount`): trimmed, a blank one named by its
    position, and a repeated one numbered, so that every cell of a row has an address of its own."""
    names, used, counts = [], set(), {}
    for i, h in enumerate(header):
        base = _flat(h).strip() or f"column {i + 1}"
        if base not in used:
            used.add(base)
            counts[base] = 1
            names.append(base)
        else:
            n = counts.get(base, 1) + 1
            while f"{base} ({n})" in used:
                n += 1
            candidate = f"{base} ({n})"
            used.add(candidate)
            counts[base] = n
            names.append(candidate)
    return names


def extract(path) -> Extraction:
    text, notes = _decode(path.read_bytes())
    if not text.strip():
        return Extraction(coverage=coverage("unread", 0, 0, "table", notes + ["empty file"]), extractor=READER)
    dialect = "excel-tab" if path.suffix.lower() == ".tsv" else "excel"
    reader = csv.reader(io.StringIO(text, newline=""), dialect=dialect, strict=True)
    rows = list(reader)
    start = next((i for i, row in enumerate(rows) if any(cell.strip() for cell in row)), None)
    if start is None:
        return Extraction(coverage=coverage("unread", 0, 0, "table", notes + ["empty file"]), extractor=READER)
    header, body = rows[start], rows[start + 1:]
    max_width = max([len(header), *(len(row) for row in body)])
    names = column_names(list(header) + [""] * (max_width - len(header)))
    blocks, with_text = [], 0
    for r, row in enumerate(body, 1):
        lines = []
        for c, value in enumerate(row):
            v = _flat(value)
            if v.strip():
                lines.append(f"{names[c]}\t{v}")
        blocks.append(Block("row", str(r), lines))
        with_text += 1 if lines else 0
    if start:
        notes = notes + [f"skipped {start} leading blank row(s); the first nonempty row was read as column names"]
    else:
        notes = notes + ["the first row was read as column names"]
    status = "read" if with_text else "unread"
    return Extraction(blocks=blocks, coverage=coverage(status, len(body), with_text, "table", notes), extractor=READER)
