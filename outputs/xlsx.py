"""Deterministic, streaming Office Open XML workbooks with no column or product knowledge."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import zipfile
from contextlib import ExitStack
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from collator import CollatorError, totals


MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384
MAX_CELL_XFS = 65_490
MAX_INTEGER_DIGITS = 308
MAX_INTEGER_LIMIT = 10 ** MAX_INTEGER_DIGITS
XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
DECIMAL = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$", re.ASCII)
INTEGER = re.compile(r"^[+-]?\d+$", re.ASCII)
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
SAFE_LINK_SCHEMES = frozenset({"http", "https", "mailto"})
LINK_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
LINK_WHITESPACE = re.compile(r"\s")
BAD_SHEET = re.compile(r"[\[\]:*?/\\\t\n\r]")


def _fail(message):
    raise CollatorError(message)


def _xml(value):
    text = str(value)
    if INVALID_XML.search(text):
        _fail("A workbook cell or name contains a character XML cannot store.")
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _timestamp(created):
    if created is None:
        created = datetime(1980, 1, 1)
    if isinstance(created, str):
        try:
            created = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            _fail("created must be an ISO date or datetime.")
    if isinstance(created, date) and not isinstance(created, datetime):
        created = datetime.combine(created, datetime.min.time())
    if not isinstance(created, datetime):
        _fail("created must be an ISO date or datetime.")
    if created.tzinfo is not None:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    if not 1980 <= created.year <= 2107:
        _fail("ZIP entry timestamps need a year from 1980 through 2107.")
    return created.year, created.month, created.day, created.hour, created.minute, created.second - created.second % 2


def _column_name(number):
    out = []
    while number:
        number, remainder = divmod(number - 1, 26)
        out.append(chr(65 + remainder))
    return "".join(reversed(out))


def _width(value):
    if value is None:
        return None
    if isinstance(value, bool) or (isinstance(value, str) and not value.isascii()):
        _fail("A column width must be positive.")
    try:
        width = Decimal(str(value))
    except Exception:
        _fail("A column width must be positive.")
    if not width.is_finite() or width <= 0:
        _fail("A column width must be positive.")
    text = format(width, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _normalize(sheets):
    if not isinstance(sheets, list) or not sheets:
        _fail("sheets must be a nonempty list.")
    normalized = []
    names = set()
    for sheet in sheets:
        if not isinstance(sheet, dict) or set(sheet) - {"name", "columns", "rows", "freeze_header"}:
            _fail("Each sheet needs name, columns, rows, and optional freeze_header only.")
        name = sheet.get("name")
        if (not isinstance(name, str) or not name or not name.strip() or len(name) > 31
                or BAD_SHEET.search(name) or INVALID_XML.search(name)
                or name.startswith("'") or name.endswith("'") or name.casefold() == "history"):
            _fail(
                "Sheet names need 1 to 31 non-blank characters, none of [ ] : * ? / \\ or control whitespace, "
                "no leading or trailing apostrophe, and cannot be History."
            )
        if name.casefold() in names:
            _fail("Sheet names must be unique without regard to case.")
        names.add(name.casefold())
        columns = sheet.get("columns")
        if not isinstance(columns, list) or not columns or len(columns) > MAX_COLUMNS:
            _fail(f"Each sheet needs 1 to {MAX_COLUMNS} columns.")
        prepared = []
        for column in columns:
            if not isinstance(column, dict) or set(column) - {"header", "kind", "format", "width"}:
                _fail("Each column needs header, kind, format, and width only.")
            header = column.get("header")
            kind = column.get("kind", "text")
            if not isinstance(header, str) or not header or kind not in ("text", "number", "integer", "date"):
                _fail("Each column needs a nonempty header and kind text, number, integer, or date.")
            fmt = column.get("format")
            if fmt is not None and (not isinstance(fmt, str) or not fmt):
                _fail("A column format must be nonempty text or null.")
            prepared.append({
                "header": header, "kind": kind, "format": fmt, "width": _width(column.get("width")),
            })
        freeze = sheet.get("freeze_header", False)
        if type(freeze) is not bool:
            _fail("freeze_header must be true or false.")
        rows = sheet.get("rows")
        if rows is None:
            _fail("Each sheet needs a rows iterable.")
        normalized.append({"name": name, "columns": prepared, "rows": rows, "freeze_header": freeze})
    return normalized


def _styles(sheets):
    custom = []
    formats = {}
    for sheet in sheets:
        for column in sheet["columns"]:
            fmt = column["format"]
            if fmt is None and column["kind"] == "date":
                fmt = "yyyy-mm-dd"
            if fmt is None and column["kind"] == "integer":
                fmt = "0"
            if fmt is not None and fmt not in formats:
                formats[fmt] = 164 + len(custom)
                custom.append(fmt)
            column["num_fmt"] = formats.get(fmt, 0)
    num_fmts = "".join(
        f'<numFmt numFmtId="{formats[fmt]}" formatCode="{_xml(fmt)}"/>' for fmt in custom
    )
    base = [
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>',
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>',
        '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>',
    ]
    style_by_fmt = {0: 0}
    for sheet in sheets:
        for column in sheet["columns"]:
            fmt = column["num_fmt"]
            if fmt not in style_by_fmt:
                style_by_fmt[fmt] = len(base)
                base.append(
                    f'<xf numFmtId="{fmt}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
                )
            column["style_index"] = str(style_by_fmt[fmt])
    if len(base) > MAX_CELL_XFS:
        _fail(f"A workbook cannot exceed {MAX_CELL_XFS} cell styles.")
    return XML_DECLARATION + (
        f'<styleSheet xmlns="{MAIN_NS}">'
        f'<numFmts count="{len(custom)}">{num_fmts}</numFmts>'
        '<fonts count="3">'
        '<font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
        '<font><u/><color rgb="FF0563C1"/><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
        '</fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        f'<cellXfs count="{len(base)}">{"".join(base)}</cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        '</styleSheet>'
    )


def _decimal_cell(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            _fail("A workbook number must be finite.")
        return format(value, "f")
    if not isinstance(value, str) or not DECIMAL.fullmatch(value.strip()) or totals.amount(value) is None:
        _fail("A number cell needs a Decimal or an exact decimal string.")
    return value.strip()


def _integer_cell(value):
    if isinstance(value, bool):
        _fail("An integer cell needs an integer.")
    if isinstance(value, int):
        if value.bit_length() > 1024 or abs(value) >= MAX_INTEGER_LIMIT:
            _fail("An integer cell value is too large for Excel.")
        return str(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            _fail("An integer cell needs a whole number.")
        parts = value.as_tuple()
        if parts.exponent < 0 and any(digit != 0 for digit in parts.digits[parts.exponent:]):
            _fail("An integer cell needs a whole number.")
        if value.is_zero():
            return "0"
        if value.adjusted() >= MAX_INTEGER_DIGITS:
            _fail("An integer cell value is too large for Excel.")
        return str(int(value))
    if not isinstance(value, str) or not INTEGER.fullmatch(value.strip()):
        _fail("An integer cell needs a whole number.")
    text = value.strip()
    if len(text.lstrip("+-0")) > MAX_INTEGER_DIGITS:
        _fail("An integer cell value is too large for Excel.")
    return text


def excel_day(value):
    """Return an ISO day's Excel 1900-system serial, including Excel's fictitious day 60."""
    if not isinstance(value, str) or not ISO_DAY.fullmatch(value):
        _fail("A date cell needs an ISO calendar day (YYYY-MM-DD).")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        _fail("A date cell needs a real ISO calendar day (YYYY-MM-DD).")
    if day < date(1900, 1, 1):
        _fail("Excel dates cannot precede 1900-01-01.")
    return (day - date(1899, 12, 31)).days + int(day >= date(1900, 3, 1))


def _hyperlink(cell, reference, relationships):
    if (set(cell) != {"text", "link"} or not isinstance(cell["text"], str)
            or not isinstance(cell["link"], str) or not cell["link"].strip()):
        _fail("A hyperlink cell needs exactly text and a nonempty link.")
    raw_link = cell["link"]
    if LINK_CONTROL.search(raw_link):
        _fail("A hyperlink target cannot contain control characters.")
    link = raw_link.strip()
    if link.startswith("#"):
        location = link[1:]
        if not location:
            _fail("An internal workbook link needs a location.")
        return f'<hyperlink ref="{reference}" location="{_xml(location)}" display="{_xml(cell["text"])}"/>'
    match = SCHEME.match(link)
    if not match:
        return f'<hyperlink ref="{reference}" location="{_xml(link)}" display="{_xml(cell["text"])}"/>'
    if match.group(1).lower() not in SAFE_LINK_SCHEMES:
        _fail("External workbook hyperlinks must use http, https, or mailto.")
    if LINK_WHITESPACE.search(raw_link):
        _fail("External workbook hyperlinks cannot contain whitespace.")
    rid = "rId" + str(len(relationships) + 1)
    relationships.append((rid, link))
    return f'<hyperlink ref="{reference}" r:id="{rid}"/>'


def _cell(value, column, reference, style, relationships, hyperlinks):
    if isinstance(value, dict):
        hyperlinks.append(_hyperlink(value, reference, relationships))
        return (
            f'<c r="{reference}" s="2" t="inlineStr"><is><t xml:space="preserve">'
            f'{_xml(value["text"])}</t></is></c>'
        )
    if value is None:
        return f'<c r="{reference}" s="{style}"/>'
    kind = column["kind"]
    if kind == "text":
        return (
            f'<c r="{reference}" s="{style}" t="inlineStr"><is><t xml:space="preserve">'
            f'{_xml(value)}</t></is></c>'
        )
    if kind == "number":
        text = _decimal_cell(value)
    elif kind == "integer":
        text = _integer_cell(value)
    else:
        text = str(excel_day(value))
    return f'<c r="{reference}" s="{style}"><v>{text}</v></c>'


def _sheet_xml(stack, sheet):
    stream = stack.enter_context(tempfile.TemporaryFile())
    relationships, hyperlinks = [], []
    columns = sheet["columns"]
    stream.write((XML_DECLARATION + f'<worksheet xmlns="{MAIN_NS}" xmlns:r="{REL_NS}">').encode("utf-8"))
    if sheet["freeze_header"]:
        stream.write(
            b'<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            b'activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
            b'</sheetView></sheetViews>'
        )
    else:
        stream.write(b'<sheetViews><sheetView workbookViewId="0"/></sheetViews>')
    stream.write(b'<sheetFormatPr defaultRowHeight="15"/>')
    widths = [column for column in columns if column["width"] is not None]
    if widths:
        stream.write(b"<cols>")
        for number, column in enumerate(columns, 1):
            if column["width"] is not None:
                stream.write(
                    f'<col min="{number}" max="{number}" width="{column["width"]}" customWidth="1"/>'.encode("utf-8")
                )
        stream.write(b"</cols>")
    stream.write(b"<sheetData>")
    stream.write(b'<row r="1">')
    for number, column in enumerate(columns, 1):
        reference = _column_name(number) + "1"
        stream.write(
            f'<c r="{reference}" s="1" t="inlineStr"><is><t xml:space="preserve">{_xml(column["header"])}'
            f'</t></is></c>'.encode("utf-8")
        )
    stream.write(b"</row>")
    count = 0
    try:
        iterator = iter(sheet["rows"])
    except TypeError:
        _fail("Each sheet's rows must be iterable.")
    for count, values in enumerate(iterator, 1):
        row_number = count + 1
        if row_number > MAX_ROWS:
            _fail(f"A worksheet cannot exceed {MAX_ROWS} rows including its header.")
        if not isinstance(values, (list, tuple)) or len(values) != len(columns):
            _fail("Every workbook row must be a list with exactly one value per column.")
        stream.write(f'<row r="{row_number}">'.encode("utf-8"))
        for number, (value, column) in enumerate(zip(values, columns), 1):
            reference = _column_name(number) + str(row_number)
            stream.write(_cell(value, column, reference, column["style_index"], relationships, hyperlinks).encode("utf-8"))
        stream.write(b"</row>")
    stream.write(b"</sheetData>")
    if hyperlinks:
        stream.write(b"<hyperlinks>")
        for hyperlink in hyperlinks:
            stream.write(hyperlink.encode("utf-8"))
        stream.write(b"</hyperlinks>")
    stream.write(b'<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>')
    stream.write(b"</worksheet>")
    stream.seek(0)
    return stream, relationships, count


def _zip_part(archive, name, body, timestamp):
    info = zipfile.ZipInfo(name, timestamp)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o600 << 16
    if isinstance(body, str):
        body = body.encode("utf-8")
    if hasattr(body, "read"):
        with archive.open(info, "w") as target:
            shutil.copyfileobj(body, target, length=1024 * 1024)
    else:
        archive.writestr(info, body)


def _workbook(sheets):
    entries = "".join(
        f'<sheet name="{_xml(sheet["name"])}" sheetId="{number}" r:id="rId{number}"/>'
        for number, sheet in enumerate(sheets, 1)
    )
    return XML_DECLARATION + (
        f'<workbook xmlns="{MAIN_NS}" xmlns:r="{REL_NS}"><sheets>{entries}</sheets></workbook>'
    )


def _workbook_rels(sheets):
    entries = [
        f'<Relationship Id="rId{number}" Type="{REL_NS}/worksheet" Target="worksheets/sheet{number}.xml"/>'
        for number in range(1, len(sheets) + 1)
    ]
    entries.append(
        f'<Relationship Id="rId{len(sheets) + 1}" Type="{REL_NS}/styles" Target="styles.xml"/>'
    )
    return XML_DECLARATION + (
        f'<Relationships xmlns="{PACKAGE_REL_NS}">{"".join(entries)}</Relationships>'
    )


def _content_types(sheets):
    entries = "".join(
        f'<Override PartName="/xl/worksheets/sheet{number}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for number in range(1, len(sheets) + 1)
    )
    return XML_DECLARATION + (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f'{entries}</Types>'
    )


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write(path, sheets, created=None) -> dict:
    """Write one workbook and return its sheet count, data-row counts, and SHA-256."""
    sheets = _normalize(sheets)
    timestamp = _timestamp(created)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        styles_xml = _styles(sheets)
        counts = {}
        with ExitStack() as stack:
            rendered = []
            for number, sheet in enumerate(sheets, 1):
                stream, relationships, count = _sheet_xml(stack, sheet)
                rendered.append((number, stream, relationships))
                counts[sheet["name"]] = count
            with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
                _zip_part(archive, "[Content_Types].xml", _content_types(sheets), timestamp)
                _zip_part(
                    archive, "_rels/.rels",
                    XML_DECLARATION + f'<Relationships xmlns="{PACKAGE_REL_NS}"><Relationship Id="rId1" '
                    f'Type="{REL_NS}/officeDocument" Target="xl/workbook.xml"/></Relationships>', timestamp,
                )
                _zip_part(archive, "xl/workbook.xml", _workbook(sheets), timestamp)
                _zip_part(archive, "xl/_rels/workbook.xml.rels", _workbook_rels(sheets), timestamp)
                _zip_part(archive, "xl/styles.xml", styles_xml, timestamp)
                for number, stream, relationships in rendered:
                    _zip_part(archive, f"xl/worksheets/sheet{number}.xml", stream, timestamp)
                    if relationships:
                        entries = "".join(
                            f'<Relationship Id="{rid}" Type="{REL_NS}/hyperlink" Target="{_xml(target)}" '
                            'TargetMode="External"/>' for rid, target in relationships
                        )
                        _zip_part(
                            archive, f"xl/worksheets/_rels/sheet{number}.xml.rels",
                            XML_DECLARATION + f'<Relationships xmlns="{PACKAGE_REL_NS}">{entries}</Relationships>',
                            timestamp,
                        )
        digest = _sha256(temporary)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"sheets": len(sheets), "rows": counts, "sha256": digest}
