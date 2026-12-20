"""Excel workbooks (.xlsx): each sheet's first row names its columns; each later row is a block of `column<TAB>value`, as
a CSV's are, with a first cell `sheet<TAB>name` saying which sheet it is from.

Rows are numbered from 1 straight through the workbook, sheet after sheet, so a locator such as `row:12/col:amount`
names one cell wherever it is. Empty cells are left out. A cell's text is what the workbook stores: a formula's last
computed value, a shared or inline string, TRUE or FALSE, and a number as written (a date stored as a number reads
as Excel's day count; one stored as text reads as its text). Read with the standard library alone.
"""
from __future__ import annotations

import os
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional
from xml.parsers import expat

from collator.textfmt import Block

from . import Extraction, coverage

READER = {"name": "xlsx", "version": 1}
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}
CELL = re.compile(r"^([A-Z]+)([1-9][0-9]*)$", re.ASCII)
ROW_NUMBER = re.compile(r"^[1-9][0-9]*$", re.ASCII)
MAX_MEMBER_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_DECOMPRESSION_RATIO = 100
RATIO_CHECK_MIN_BYTES = 1024 * 1024
MAX_COLUMNS = 16384  # OOXML's last column is XFD
MAX_ROWS = 1048576
_READ_CHUNK = 65536
_MAIN_PREFIX = "{%s}" % NS["m"]
_TAG_C = _MAIN_PREFIX + "c"
_TAG_T = _MAIN_PREFIX + "t"
_TAG_R = _MAIN_PREFIX + "r"


class _Budget:
    def __init__(self) -> None:
        self.total = 0


def check_archive(z: zipfile.ZipFile) -> None:
    """Reject ZIP archives with duplicate member names."""
    names = z.namelist()
    if len(names) != len(set(names)):
        raise ValueError("The workbook archive contains duplicate entries.")


def read_member(z: zipfile.ZipFile, name: str, budget: Optional[_Budget] = None, *,
                max_member_bytes: Optional[int] = None, max_total_bytes: Optional[int] = None) -> bytes:
    """Stream-read one ZIP member under strict per-entry, ratio, and cumulative byte limits."""
    limit_member = MAX_MEMBER_BYTES if max_member_bytes is None else max_member_bytes
    limit_total = MAX_TOTAL_BYTES if max_total_bytes is None else max_total_bytes
    info = z.getinfo(name)
    compressed = info.compress_size
    if isinstance(z.filename, (str, Path)) and os.path.isfile(z.filename):
        compressed = min(compressed, os.path.getsize(z.filename))
    chunks = []
    member_bytes = 0
    with z.open(info, "r") as stream:
        while True:
            chunk = stream.read(_READ_CHUNK)
            if not chunk:
                break
            n = len(chunk)
            member_bytes += n
            if member_bytes > limit_member:
                raise ValueError(f"Workbook entry {name!r} exceeds the per-entry decompression limit.")
            if budget is not None:
                budget.total += n
                if budget.total > limit_total:
                    raise ValueError("Workbook archive exceeds the cumulative decompression limit.")
            if member_bytes > RATIO_CHECK_MIN_BYTES and (
                compressed <= 0 or member_bytes > compressed * MAX_DECOMPRESSION_RATIO
            ):
                raise ValueError(f"Workbook entry {name!r} exceeds the decompression ratio limit.")
            chunks.append(chunk)
    return b"".join(chunks)


def parse_xml(data: bytes) -> ET.Element:
    """Parse XML while forbidding DTD and entity declarations on every supported Python."""
    builder = ET.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    names = {}

    def _forbid(*_args):
        raise ValueError("XML document type declarations and entities are not allowed.")

    def _fix(name: str) -> str:
        fixed = names.get(name)
        if fixed is None:
            fixed = "{" + name if "}" in name else name
            names[name] = fixed
        return fixed

    def _start(tag, attrs):
        fixed_attrs = {_fix(k): v for k, v in attrs.items()} if attrs else {}
        builder.start(_fix(tag), fixed_attrs)

    def _end(tag):
        builder.end(_fix(tag))

    parser.StartDoctypeDeclHandler = _forbid
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.NotationDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    parser.StartElementHandler = _start
    parser.EndElementHandler = _end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except expat.ExpatError as err:
        raise ET.ParseError(str(err)) from err
    return builder.close()


def read_xml(z: zipfile.ZipFile, name: str, budget: Optional[_Budget] = None) -> ET.Element:
    return parse_xml(read_member(z, name, budget))


def _flat(s: str) -> str:
    return " ".join(s.replace("\t", " ").split()) if "\n" in s or "\r" in s or "\t" in s else s


def _col(letters: str) -> int:
    if len(letters) > 3 or (len(letters) == 3 and letters > "XFD"):
        raise ValueError(f"Worksheet column {letters!r} exceeds OOXML's last column, XFD.")
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _text(el) -> str:
    """Visible OOXML CT_Rst text: direct <t> and <r>/<t> children only, excluding <rPh> phonetic runs."""
    if el is None:
        return ""
    if el.tag == _TAG_C:
        el = el.find("m:is", NS)
        if el is None:
            return ""
    parts = []
    for child in el:
        if child.tag == _TAG_T:
            parts.append(child.text or "")
        elif child.tag == _TAG_R:
            for sub in child:
                if sub.tag == _TAG_T:
                    parts.append(sub.text or "")
    return "".join(parts)


def _unique_columns(raw_headers, reserved=()):
    used = set(reserved)
    counts = {}
    names = []
    for i, raw in enumerate(raw_headers):
        base = (raw or "").strip() or f"column {i + 1}"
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


def _sheets(z: zipfile.ZipFile, budget: Optional[_Budget] = None):
    """(name, path in the archive) for each sheet, in the workbook's order."""
    check_archive(z)
    if budget is None:
        budget = _Budget()
    wb = read_xml(z, "xl/workbook.xml", budget)
    rels = {}
    archive_names = set(z.namelist())
    if "xl/_rels/workbook.xml.rels" in archive_names:
        for r in read_xml(z, "xl/_rels/workbook.xml.rels", budget).findall("rel:Relationship", NS):
            if r.get("TargetMode") == "External":
                continue
            target = (r.get("Target") or "").replace("\\", "/")
            if not target:
                continue
            rels[r.get("Id")] = (
                posixpath.normpath(target.lstrip("/"))
                if target.startswith("/")
                else posixpath.normpath(posixpath.join("xl", target))
            )
    out = []
    for i, s in enumerate(wb.findall("m:sheets/m:sheet", NS), 1):
        path = rels.get(s.get("{%s}id" % NS["r"])) or f"xl/worksheets/sheet{i}.xml"
        out.append((s.get("name") or f"Sheet{i}", path))
    return out


def string_entries(z, budget: Optional[_Budget] = None):
    check_archive(z)
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    return read_xml(z, "xl/sharedStrings.xml", budget).findall("m:si", NS)


def decode_cell(c, shared):
    """Decode one worksheet <c> cell's stored value strictly; return (value, uncached_formula)."""
    kind = c.get("t")
    v = c.find("m:v", NS)
    has_formula = c.find("m:f", NS) is not None
    if kind == "s":
        raw = v.text if v is not None and v.text is not None else None
        if raw is None or not raw.isascii() or not raw.isdecimal():
            raise ValueError("Invalid shared string index in worksheet cell.")
        idx = int(raw)
        if idx >= len(shared):
            raise ValueError(f"Shared string index {idx} is out of bounds.")
        value = shared[idx]
    elif kind == "inlineStr":
        value = _text(c)
    elif kind == "b":
        if v is None or v.text is None:
            value = ""
        elif v.text in ("0", "1"):
            value = "TRUE" if v.text == "1" else "FALSE"
        else:
            raise ValueError("Invalid boolean cell value in worksheet.")
    else:
        value = v.text if v is not None and v.text is not None else ""
    uncached = False
    if has_formula:
        if kind == "inlineStr":
            uncached = not value.strip()
        elif kind == "str":
            uncached = v is None
        else:
            uncached = v is None or not (v.text or "").strip()
    return value, uncached


def sheet_rows(root, shared, *, uncached=None):
    """Physical header and row numbers, column labels, and nonempty cells in locator order."""
    sheet_datas = root.findall("m:sheetData", NS)
    if len(sheet_datas) > 1:
        raise ValueError("Worksheet contains multiple sheetData sections.")
    all_rows = list(root.iter("{%s}row" % NS["m"]))
    if not sheet_datas:
        if all_rows:
            raise ValueError("Worksheet contains rows outside sheetData.")
        return
    direct_rows = sheet_datas[0].findall("m:row", NS)
    if len(all_rows) != len(direct_rows) or any(a is not b for a, b in zip(all_rows, direct_rows)):
        raise ValueError("Worksheet contains rows outside sheetData.")
    rows = {}
    seen_rows = set()
    next_row = 1
    for row in direct_rows:
        raw_r = row.get("r")
        if raw_r is not None:
            if not ROW_NUMBER.fullmatch(raw_r):
                raise ValueError(f"Invalid worksheet row number {raw_r!r}.")
            row_num = int(raw_r)
            if row_num > MAX_ROWS:
                raise ValueError(f"Worksheet row {row_num} exceeds OOXML's last row, {MAX_ROWS}.")
        else:
            row_num = None
        next_col = 0
        row_cells = {}
        seen_cols = set()
        for c in row.findall("m:c", NS):
            raw_ref = c.get("r")
            if raw_ref is not None:
                m = CELL.fullmatch(raw_ref)
                if not m:
                    raise ValueError(f"Invalid worksheet cell address {raw_ref!r}.")
                col = _col(m.group(1))
                cell_row = int(m.group(2))
                if cell_row > MAX_ROWS:
                    raise ValueError(f"Worksheet row {cell_row} exceeds OOXML's last row, {MAX_ROWS}.")
                if row_num is None:
                    row_num = cell_row
                elif cell_row != row_num:
                    raise ValueError(f"Worksheet cell address {raw_ref!r} does not match row {row_num}.")
            else:
                if row_num is None:
                    row_num = next_row
                col = next_col
            if col >= MAX_COLUMNS:
                raise ValueError("Worksheet column exceeds OOXML's last column, XFD.")
            if col in seen_cols:
                raise ValueError(f"Duplicate cell address in row {row_num}.")
            seen_cols.add(col)
            next_col = col + 1
            value, is_uncached = decode_cell(c, shared)
            if is_uncached and uncached is not None:
                uncached.append((row_num, col))
            if value.strip():
                row_cells[col] = _flat(value)
        if row_num is None:
            row_num = next_row
        if row_num > MAX_ROWS:
            raise ValueError(f"Worksheet row {row_num} exceeds OOXML's last row, {MAX_ROWS}.")
        if row_num in seen_rows:
            raise ValueError(f"Duplicate worksheet row number {row_num}.")
        seen_rows.add(row_num)
        next_row = row_num + 1
        if row_cells:
            rows[row_num] = row_cells
    if not rows:
        return
    order = sorted(rows)
    header = rows[order[0]]
    width = max(max(r) for r in rows.values()) + 1
    names = _unique_columns([header.get(i) or "" for i in range(width)], reserved=("sheet",))
    for r in order[1:]:
        yield order[0], names, r, rows[r]


def extract(path) -> Extraction:
    with zipfile.ZipFile(path) as z:
        check_archive(z)
        budget = _Budget()
        names = set(z.namelist())
        shared = [_text(si) for si in string_entries(z, budget)]
        blocks, with_text, sheets_read, missing, uncached = [], 0, 0, [], []
        for sheet, part in _sheets(z, budget):
            if part not in names:
                missing.append(sheet)
                continue
            sheets_read += 1
            root = read_xml(z, part, budget)
            for _, names_, _, cells in sheet_rows(root, shared, uncached=uncached):
                lines = [f"sheet\t{sheet}"] + [f"{names_[i]}\t{cells[i]}" for i in sorted(cells)]
                blocks.append(Block("row", str(len(blocks) + 1), lines))
                with_text += 1
    notes = [f"{sheets_read} sheet(s), {len(blocks)} row(s)"]
    if missing:
        notes.append(f"sheet(s) not found in the file: {', '.join(missing)}")
    if uncached:
        notes.append(f"{len(uncached)} formula cell(s) had no cached value")
    if not blocks:
        return Extraction(coverage=coverage("unread", 0, 0, "xlsx", ["no rows with text"] + notes[1:]), extractor=READER)
    status = "partial" if (missing or uncached) else "read"
    return Extraction(blocks=blocks, coverage=coverage(status, len(blocks), with_text, "xlsx", notes), extractor=READER)
