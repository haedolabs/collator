"""Compare a report's current inputs, in both directions, to a separately declared inventory of originals.

The inventory is itself an immutable workspace source. No value in a report is evidence for itself.
An inventory establishes a scope, not the existence or completeness of records outside that scope.
"""
from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime
from decimal import (Context, Decimal, DivisionByZero, InvalidOperation, Overflow,
                     ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, localcontext)

from . import CollatorError, document_formats, original_search, package_reports as reports, package_tables, sources, statement_rows, tables, textfmt
from .locators import SOURCE_ID_RE, parse
from .rules import assistant_mode


# How a publication rounds a computed total to the places it shows. Half-up is a spreadsheet's rounding;
# half-even is the default of many programming languages.
ROUNDING = {"half-up": ROUND_HALF_UP, "half-even": ROUND_HALF_EVEN, "down": ROUND_DOWN, "up": ROUND_UP}
_WITHHELD_OR_UNAVAILABLE = "An input is withheld or unavailable; no reconciled result is available."


def _signed(value: Decimal, sign: int) -> Decimal:
    """Apply +/-1 without consulting ambient decimal precision or creating negative zero."""
    if value.is_zero():
        return value.copy_abs()
    return value.copy_negate() if sign < 0 else value


def _with_signed_measure(projected, measure, value, fields):
    """Normalize measure cells in `projected` so `reports._measure(normalized, measure) == value`."""
    normalized = {k: v for k, v in projected.items() if k not in measure.values()}
    field_name = measure.get("field")
    plus_name = measure.get("plus")
    minus_name = measure.get("minus")
    zero = value.copy_abs() if value.is_zero() else Decimal(0)
    if field_name:
        normalized[field_name] = format(value, "f")
        if ((plus_name and fields.get(plus_name, {}).get("required"))
                or (minus_name and fields.get(minus_name, {}).get("required"))):
            normalized[plus_name] = format(value if value > 0 else zero, "f")
            normalized[minus_name] = format(value.copy_abs() if value < 0 else zero, "f")
    else:
        if value > 0:
            normalized[plus_name] = format(value, "f")
            if fields.get(minus_name, {}).get("required"):
                normalized[minus_name] = "0"
        elif value < 0:
            normalized[minus_name] = format(value.copy_abs(), "f")
            if fields.get(plus_name, {}).get("required"):
                normalized[plus_name] = "0"
        else:
            normalized[plus_name] = format(zero, "f")
            if fields.get(minus_name, {}).get("required"):
                normalized[minus_name] = "0"
    return normalized


class _Blocked(CollatorError):
    def __init__(self, message, statement_evidence=None):
        super().__init__(message)
        self.statement_evidence = statement_evidence


def _require(ok, message):
    if not ok:
        raise _Blocked(message)


def _keys(obj, required, optional=()):
    _require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(required) | set(optional),
             "The originals inventory has missing or unknown fields.")


def _distinct(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs), "Repeated JSON property in the originals inventory.")
    return data


def _plan_header(plan, package, dataset, report, definition):
    _keys(plan, ("schema_version", "package", "dataset", "report", "since", "until", "coverage", "sources"),
           ("assign_from_table", "identify_by", "layouts", "publication", "through"))
    _require(type(plan["schema_version"]) is int and plan["schema_version"] == 1 and plan["package"] == package
             and plan["dataset"] == dataset and plan["report"] == report, "The inventory is for a different report or package version.")
    date_key = definition.get("date")
    report_spec = definition.get("reports", {}).get(report)
    _require(isinstance(date_key, str) and date_key and isinstance(report_spec, dict) and report_spec.get("sum"),
             "Choose a declared, dated, measured report.")
    start, end = reports._bounds(date_key, plan["since"], plan["until"])
    _require(start and end and plan["since"] == start and plan["until"] == end,
             "The inventory needs start and end dates as canonical ISO dates (YYYY-MM-DD).")
    return start, end


def _inventory_key(package, dataset, report, since, until):
    return f"package-originals:{package['id']}:{package['version']}:{dataset}:{report}:{since}:{until}"


def use_inventory(ws, package, dataset, report, sid, why):
    """Remember the person's independent inventory for this precise report, version, and period."""
    from . import packages, records, store
    from .workspace import now_utc, open_workspace

    _require(not assistant_mode(), "Only the person can designate the independent originals for a report.")
    why = records._why(why)
    with ws.writing():
        ws = open_workspace(ws.root)
        manifest = packages.get(ws, package)
        definition = packages.capabilities(manifest).get("datasets", {}).get(dataset, {})
        _require(definition.get("reports", {}).get(report, {}).get("sum") and definition.get("date"), "Choose a declared, dated, measured report.")
        meta, path = _file(ws, sid, ())
        _require(meta["type"] == "json", "The originals inventory must be a registered JSON document.")
        try:
            plan = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_distinct)
        except (ValueError, OSError) as err:
            raise _Blocked("The registered inventory could not be read as JSON.") from err
        version = packages.reference(manifest)
        start, end = _plan_header(plan, version, dataset, report, definition)
        key = _inventory_key(version, dataset, report, start, end)
        old = store.history_entries(ws, key)
        if not old or old[-1]["source"] != sid:
            records._append(ws, {"op": "package_originals", "record": key, "source": sid, "at": now_utc(),
                                 "by": records.who(), "why": why})
    return {"inventory": sid, "since": start, "until": end}


def saved_inventory(ws, package, dataset, report, since, until):
    from . import store

    if since and until:
        entries = store.history_entries(ws, _inventory_key(package, dataset, report, since, until))
        if entries:
            return entries[-1]["source"]
    return None


def _file(ws, sid, boundaries, *, primary=False, allow_partial_pdf=False):
    _require(isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid), "An expected document has no registered source ID.")
    try:
        meta = sources.load_meta(ws, sid)
    except CollatorError:
        if boundaries:
            raise _Blocked(_WITHHELD_OR_UNAVAILABLE) from None
        raise
    # The package view can read permitted native rows, but a second reading of a native table's
    # original file would bypass its individual row fences. Never do that across a boundary.
    _require(not any(ws.profile.keeps_out(meta["fences"], b) for b in boundaries) and not (boundaries and meta.get("table")),
             _WITHHELD_OR_UNAVAILABLE)
    _require(not meta.get("superseded_by") and not ws.profile.keeps_out(meta["fences"], "evidence"),
             "An expected document was superseded or is kept out of evidence.")
    status = meta["coverage"]["status"]
    _require(status == "read" or (allow_partial_pdf and meta["type"] == "pdf" and status == "partial"),
             "An expected document was not read completely.")
    _require(not primary or not meta.get("derived_from"), "A declared primary input is a derived source.")
    _require(not primary or not sources.is_transcription(meta),
             "An OCR transcription cannot stand in for the primary original.")
    folder = ws.sources_dir / sid
    originals = list(folder.glob("original*"))
    _require(not folder.is_symlink() and len(originals) == 1 and not originals[0].is_symlink() and originals[0].is_file(),
             "The registered original is missing or ambiguous.")
    path = originals[0]
    digest = sources.sha256_file(path)
    _require(meta["id"] == sid and digest == meta["sha256"] and sid == "src-" + digest[:12], "An original failed its SHA-256 check.")
    return meta, path


def _csv_entries(path, sid):
    """Each entry of a delimited original with its place. A row's number counts every line after the
    header, as the file's text copy counts them. A line with no cells or only empty ones is no entry.
    Empty cells after the last column (some exports end every line with a comma) carry nothing; any other
    row that does not fit the header stops the reading, since its cells cannot be told apart."""
    with io.StringIO(tables._decode(path.read_bytes()), newline="") as stream:
        reader = csv.reader(stream, dialect="excel-tab" if path.suffix.lower() == ".tsv" else "excel", strict=True)
        header = next(reader, [])
        while header and not header[-1].strip():
            header.pop()
        _require(header and all(header) and len(set(header)) == len(header), "Missing or repeated original column names.")
        for number, row in enumerate(reader, 1):
            if not any(cell.strip() for cell in row):
                continue
            _require(len(row) >= len(header) and not any(cell.strip() for cell in row[len(header):]),
                     f"{sid}#row:{number}: wrong number of cells.")
            yield f"{sid}#row:{number}", dict(zip(header, row))


def _pattern(pattern):
    _require(isinstance(pattern, str) and pattern.strip(), "A statement layout needs a nonempty line pattern.")
    try:
        return re.compile(pattern)
    except re.error as err:
        raise _Blocked(f"Invalid regular expression in statement layout: {err}") from None


def registered_native_pages(ws, meta, path):
    """Return addressable native PDF pages and the numbers of pages that cannot serve as evidence.

    Pin each page to the unchanged registered reading. An OCR-only page, a blank native
    layer, or a different line order cannot supply addresses; unrelated pages still can.
    Callers establishing complete coverage must reject any unread page.
    """
    from extractors import extract

    _require(meta["type"] == "pdf", "This reading requires a PDF original.")
    twin = sources.twin_file(ws, meta)
    _require(twin and not twin.is_symlink(), "There is no registered reading for the original.")
    _, _, saved = sources.read_twin(ws, meta)
    fresh = extract("pdf", path, {"pdf_ocr": "native-only"})
    count = meta["coverage"]["units"]
    _require(count > 0 and fresh.coverage.get("units") == count and
             fresh.coverage.get("status") in ("read", "partial") and len(saved) == len(fresh.blocks) == count,
             "The native PDF and its registered page inventory differ.")
    ocr = {str(n) for cov in (meta["coverage"], fresh.coverage) for n in cov.get("ocr_pages", ())}
    _require(all(cov.get("method") != "ocr" for cov in (meta["coverage"], fresh.coverage)), "The PDF has only OCR.")
    readable, unavailable = [], []
    for i, (old, page) in enumerate(zip(saved, fresh.blocks), 1):
        unit, n = str(i), len(page.lines)
        _require(old.kind == page.kind == "page" and old.unit == page.unit == unit, "The PDF page identities differ.")
        if (unit not in ocr and any(line.strip() for line in page.lines) and old.lines[:n] == page.lines and
                (len(old.lines) == n or textfmt.is_ocr_mark(old.lines[n]))):
            readable.append(page)
        else:
            unavailable.append(unit)
    _require(fresh.coverage["status"] == "read" or unavailable, "The native PDF reports an unexplained partial reading.")
    return readable, unavailable


def native_blocks(ws, meta, path):
    """Read the original text layer. Do not run OCR only to discard it."""
    from extractors import extract

    _require(not meta["coverage"].get("ocr_pages") and meta["coverage"].get("method") != "ocr",
             "The intake used OCR in place of native lines. Its locators cannot authenticate this layout.")
    if meta["type"] == "pdf":
        _require(meta["coverage"]["status"] == "read", "The registered PDF reading is incomplete.")
        pages, unread = registered_native_pages(ws, meta, path)
        _require(not unread, "The original could not be read completely from registered native text.")
        return pages
    extracted = extract(meta["type"], path, {"pdf_ocr": "native-only"})
    cov = extracted.coverage
    _require(cov.get("status") == "read" and not cov.get("ocr_pages") and cov.get("method") != "ocr",
             "The original could not be read completely from native text; an OCR transcription alone is insufficient.")
    twin = sources.twin_file(ws, meta)
    _require(twin and not twin.is_symlink(), "The original has no registered reading for its native places.")
    _, _, blocks = sources.read_twin(ws, meta)
    _require(len(blocks) == len(extracted.blocks), "The native places differ from the registered reading.")
    for old, fresh in zip(blocks, extracted.blocks):
        _require(old.tag == fresh.tag and old.lines == fresh.lines,
                 "The native places differ from the registered reading.")
    return extracted.blocks


def period_sections(pages):
    """Group successive pages by their printed period. Preserve unassigned leading pages.

    Each input is (page, set of printed periods). Distinct ranges on a single page have no
    unique assignment. A continuation or repeated header stays in the same section.
    """
    sections = []
    for page, periods in pages:
        _require(len(periods) <= 1, "A page has competing statement periods.")
        period = next(iter(periods), None)
        if not sections or period is not None and period != sections[-1][0]:
            sections.append((period, []))
        sections[-1][1].append(page)
    return sections


def _extended_line_place(first_at, last_at):
    """Join successive native lines without manufacturing a non-native or cross-page range."""
    first, last = parse(first_at), parse(last_at)
    _require(first.kind in ("page", "message", "lines") and last.kind == first.kind
             and first.source_id == last.source_id and first.unit == last.unit
             and first.line_start is not None and last.line_start is not None
             and last.line_start > (first.line_end or first.line_start),
             "A native continuation must stay in one block and move forward.")
    return str(replace(first, line_end=last.line_start))


def _line_group_place(first_at, last_at):
    """Cover evidence shared by postings, allowing two postings on the same native line."""
    first, last = parse(first_at), parse(last_at)
    _require(first.kind in ("page", "message", "lines") and last.kind == first.kind
             and first.source_id == last.source_id and first.unit == last.unit
             and first.line_start is not None and last.line_start is not None
             and last.line_start >= first.line_start
             and (last.line_end or last.line_start) >= (first.line_end or first.line_start),
             "A native line group must stay in one block and move forward.")
    end = max(first.line_end or first.line_start, last.line_end or last.line_start)
    return str(replace(first, line_end=end))


def _continued_fields(previous, match, at, strict_amount=False, amount_fields=("amount",), join_fields=None):
    merged = dict(previous)
    joined_sources = {source for sources in (join_fields or {}).values() for source in sources} - set(join_fields or ())
    for key, value in match.groupdict(default="").items():
        if not value:
            continue
        if key in joined_sources:
            _require(previous.get(key, "") == value, f"{at}: continuation conflicts with joined field {key}.")
            continue
        if key in amount_fields:
            if strict_amount and merged.get(key, "").strip():
                _require(merged[key].strip() == value.strip(), f"{at}: conflicting amount continuation.")
                continue
            merged[key] = value
        else:
            merged[key] = (merged.get(key, "") + " " + value).strip()
    return merged


def _metadata_fields(previous, match, at, join_fields=None, multiple=()):
    merged = dict(previous)
    joined = set(join_fields or ()) | {source for sources in (join_fields or {}).values() for source in sources}
    for key, value in match.groupdict(default="").items():
        if not value:
            continue
        if key in joined:
            _require(previous.get(key, "") == value, f"{at}: continuation conflicts with joined field {key}.")
            continue
        old = merged.get(key, "")
        if key in multiple:
            merged[key] = old + " " + value if old.strip() else value
            continue
        old = old.strip()
        _require(not old or old == value.strip(), f"{at}: conflicting metadata for {key}.")
        if not old:
            merged[key] = value
    return merged


def _joined_entry_fields(raw, join_fields):
    """Compose only declared captures, retaining their exact text and declared order."""
    merged = dict(raw)
    for target, sources in join_fields.items():
        parts = [merged[source] for source in sources if merged.get(source, "") and merged[source].strip()]
        joined = " ".join(parts)
        if target not in sources and merged.get(target, ""):
            _require(merged[target] == joined, f"An entry capture conflicts with joined field {target}.")
        if parts or target in merged:
            merged[target] = joined
    return merged


def _control_check(printed, computed, places):
    """JSON decimals for display; the signed difference is computed minus printed."""
    detail = {"printed": format(printed, "f")}
    if computed is not None:
        detail["computed"] = format(computed, "f")
        detail["difference"] = format(reports._sum([computed, printed.copy_negate()]), "f")
    detail["places"] = list(places)
    return detail


def _document_entries(meta, layout, blocks, period, date_format, amount_fields=()):
    """Each nonblank native line in the selected statement must have exactly one declared role."""
    _keys(layout, ("entry", "ignore", "controls"),
          ("period", "context", "period_century", "period_month_names", "continuation", "control_continuation", "net_controls",
           "line_groups", "join_fields"))
    mapped_amounts = set(amount_fields) if amount_fields else {"amount"}
    amount_fields = {"amount", *amount_fields}
    join_fields = document_formats.compile_join_fields(layout, amount_fields)
    line_group = document_formats.compile_line_group(layout, amount_fields)
    century = layout.get("period_century")
    _require(century is None or type(century) is int and 0 <= century <= 9900 and century % 100 == 0,
             "A period century must be a whole century such as 2000.")
    entry = _pattern(layout["entry"])
    _require(entry.groupindex and isinstance(layout["ignore"], list), "Declare named entry fields and a list of header/footer patterns.")
    ignore = [_pattern(p) for p in layout["ignore"]]
    continuation_raw = layout.get("continuation", [])
    _require(isinstance(continuation_raw, list), "continuation must be a list of line patterns.")
    continuations = [_pattern(p) for p in continuation_raw]
    control_cont_raw = layout.get("control_continuation", [])
    _require(isinstance(control_cont_raw, list), "control_continuation must be a list of line patterns.")
    control_values = [_pattern(p) for p in control_cont_raw]
    _require(all("value" in p.groupindex for p in control_values), "A control continuation must capture its value.")
    net_groups = layout.get("net_controls", [])
    _require(isinstance(net_groups, list), "Net controls must be a list of entry groups.")
    group_specs = []
    for group in net_groups:
        _require(isinstance(group, dict) and {"name", "entries", "control"} <= group.keys() <=
                 {"name", "entries", "control", "amount_field", "control_sign"},
                 "Each net control needs a name, entry pattern, and printed control pattern.")
        _require(isinstance(group["name"], str) and group["name"], "A net control needs a name.")
        _require(type(group.get("control_sign", 1)) is int and group.get("control_sign", 1) in (-1, 1), "control_sign must be 1 or -1.")
        amount_field = group.get("amount_field", "amount")
        _require(isinstance(amount_field, str) and amount_field in mapped_amounts,
                 "Each net control amount_field must name a mapped amount capture.")
        group_specs.append((group["name"], _pattern(group["entries"]), _pattern(group["control"]),
                            amount_field, group.get("control_sign", 1)))
    _require(len({name for name, _, _, _, _ in group_specs}) == len(group_specs), "Net control names must be unique.")
    controls = layout["controls"]
    _keys(controls, (), ("count", "opening", "closing", "increases", "decreases"))
    _require(("increases" in controls) == ("decreases" in controls), "Increases and decreases controls must be supplied together.")
    _require(group_specs or ("increases" in controls and "decreases" in controls), "A statement needs gross or net controls.")
    _require(("opening" in controls) == ("closing" in controls), "Opening and closing controls must be supplied together.")
    patterns = {k: _pattern(v) for k, v in controls.items()}
    _require(all("value" in p.groupindex for p in patterns.values()), "Each printed control must capture its value.")
    _require(all("value" in control.groupindex for _, _, control, _, _ in group_specs), "Each net control must capture its value.")
    context = layout.get("context", {})
    _require(isinstance(context, dict) and all(isinstance(k, str) and k.strip() for k in context),
             "Printed context must name fields and patterns.")
    headers = {k: _pattern(v) for k, v in context.items()}
    _require(all("value" in p.groupindex for p in headers.values()), "Each context header must capture its printed value.")
    evidence = {"period": [], "context": {}, "controls": {}}
    _require(type(layout.get("period_month_names", False)) is bool, "period_month_names must be true or false.")
    def printed_day(raw, other=None):
        if not isinstance(raw, str):
            return None
        value = reports._day(raw, date_format, century=century)
        if value or not layout.get("period_month_names"):
            return value
        text = raw.strip()
        for fmt in ("%b %d, %Y", "%B %d, %Y"):
            try:
                return datetime.strptime(text, fmt).date().isoformat()
            except ValueError:
                pass
        for fmt in ("%b %d", "%B %d"):
            try:
                parsed = datetime.strptime(text + ", 2000", fmt + ", %Y").date()
                if other is None:
                    return None
                other_date = date.fromisoformat(other)
                year = other_date.year - int(parsed.month > other_date.month)
                return parsed.replace(year=year).isoformat()
            except ValueError:
                pass
        return None
    header = None
    if "period" in layout:
        header = _pattern(layout["period"])
        _require({"since", "until"} <= header.groupindex.keys(), "A printed period must capture since and until.")
        pages = []
        for block in blocks:
            periods = set()
            for raw in block.lines:
                match = header.fullmatch(raw.strip())
                if match:
                    until = printed_day(match["until"])
                    span = (printed_day(match["since"], until), until)
                    _require(all(span) and span[0] <= span[1], "A printed period could not be read.")
                    periods.add(span)
            pages.append((block, periods))
        sections = period_sections(pages)
        _require(all(p is not None for p, _ in sections), "The bundle starts with pages without an identified period.")
        selected = [pages for p, pages in sections if p == period]
        _require(len(selected) == 1, "The declared statement period was not found exactly once in the original.")
        blocks = selected[0]
    found, entries, constants = {}, [], {}
    # Net-control membership belongs to the contribution, not its public locator: two postings can share one line.
    entry_groups, net_found, net_evidence = {}, {}, defaultdict(list)
    active = None
    pending_control = None
    additional_specs = line_group["additional_postings"] if line_group else []

    def add_additional(spec, hit, at, group, block):
        _require(block is group["block"], f"{at}: a native line group cannot cross a native block.")
        primary_at, primary = entries[group["primary"]]
        raw = _joined_entry_fields(hit.groupdict(default=""), join_fields)
        for key in spec["inherits"]:
            value = primary.get(key, "")
            _require(value.strip(), f"{at}: inherited field {key} is missing from the primary entry.")
            own = raw.get(key, "").strip()
            _require(not own or own == value.strip(), f"{at}: additional posting conflicts with inherited field {key}.")
            if not own:
                raw[key] = value
        place = _line_group_place(primary_at, at) if spec["inherits"] else at
        entries.append((place, raw))
        index = len(entries) - 1
        if group["primary"] in entry_groups:
            entry_groups[index] = entry_groups[group["primary"]]
        group["additional"][spec["name"]] = index
        group["members"].append((spec, index))

    def update_primary(group, hit, at, metadata=False):
        index = group["primary"]
        previous_at, previous = entries[index]
        merged = (_metadata_fields(previous, hit, at, join_fields, line_group["metadata_multiple"] if line_group else ())
                  if metadata else
                  _continued_fields(previous, hit, at, strict_amount=line_group is not None,
                                    amount_fields=amount_fields, join_fields=join_fields))
        new_at = _extended_line_place(previous_at, at)
        entries[index] = (new_at, merged)
        # A later wrapped primary line also supplies any fields an additional posting inherited from it.
        for spec, member in group["members"]:
            member_at, fields = entries[member]
            changed = False
            for key in spec["inherits"]:
                if merged.get(key, "") == previous.get(key, ""):
                    continue
                old = previous.get(key, "").strip()
                _require(fields.get(key, "").strip() == old, f"{at}: inherited field {key} changed independently.")
                fields[key] = merged.get(key, "")
                changed = True
            if changed:
                entries[member] = (_line_group_place(member_at, new_at), fields)

    def resolve_group_roles(roles, at):
        """Use actual amount presence to distinguish a completion from amount-shaped metadata."""
        def amounts(role):
            hit = role[1] if role[0] == "primary" else role[2]
            return {key: value for key, value in hit.groupdict(default="").items()
                    if key in amount_fields and value}

        amount_roles = [role for role in roles if role[0] in ("primary", "additional_amount") and amounts(role)]
        metadata = [role for role in roles if role[0] in ("metadata", "additional_metadata")]

        def fills(role):
            member = active["primary"] if role[0] == "primary" else role[1]
            fields = entries[member][1]
            captured = amounts(role)
            missing = [key for key in captured if not fields.get(key, "").strip()]
            conflicting = [key for key, value in captured.items()
                           if fields.get(key, "").strip() and fields[key].strip() != value.strip()]
            return bool(missing) and not conflicting

        completions = [role for role in amount_roles if fills(role)]
        _require(len(completions) <= 1, f"{at}: an amount-only line is ambiguous between postings with missing amounts.")
        if completions:
            chosen = completions[0]
            remaining = [role for role in roles if role != chosen and role not in amount_roles and role not in metadata]
            if chosen[0] == "primary" and len(remaining) == 1 and remaining[0][0] == "additional":
                return [chosen, remaining[0]]
            _require(not remaining, f"{at}: a statement line has no unique role in its layout.")
            return [chosen]
        # Existing amount captures are not completion candidates. One declared metadata role can read the line instead.
        other = [role for role in roles if role not in amount_roles and role not in metadata]
        if len(metadata) == 1 and not other:
            return metadata
        return roles

    for block in blocks:
        for i, raw in enumerate(block.lines):
            line = raw.strip()
            if not line:
                continue
            at = str(textfmt.line_locator(meta["id"], block, i))
            if pending_control:
                kind, key, first_at = pending_control
                match = next((m for pattern in control_values if (m := pattern.fullmatch(line))), None)
                _require(match, f"{first_at}: printed control has no value on the next native line.")
                other_roles = (bool(entry.fullmatch(line)) + sum(bool(pattern.fullmatch(line)) for pattern in patterns.values())
                               + sum(bool(pattern.fullmatch(line)) for pattern in headers.values())
                               + sum(bool(control.fullmatch(line)) for _, _, control, _, _ in group_specs)
                               + bool(header and header.fullmatch(line)))
                if line_group:
                    # The pending label has ended the group. Inactive continuations and metadata are not roles here;
                    # an additional entry remains a genuine conflicting posting.
                    other_roles += sum(bool(spec["entry"].fullmatch(line)) for spec in additional_specs)
                _require(not other_roles, f"{at}: a control continuation has another role in its layout.")
                value = reports._amount(match["value"])
                _require(value is not None, f"{at}: invalid control value.")
                place = _extended_line_place(first_at, at)
                if kind == "base":
                    _require(key not in found or found[key] == value, f"{first_at}: conflicting repeated printed control.")
                    if key in found:
                        evidence.setdefault("control_copies", {}).setdefault(key, []).append(place)
                    else:
                        found[key] = value
                        evidence["controls"][key] = place
                else:
                    _require(key not in net_found or net_found[key] == value, f"{first_at}: conflicting repeated net control.")
                    net_found[key] = value
                    net_evidence[key].append(place)
                pending_control = None
                active = None
                continue
            match = entry.fullmatch(line)
            printed = [(k, m) for k, pattern in patterns.items() if (m := pattern.fullmatch(line))]
            identified = [(k, m) for k, pattern in headers.items() if (m := pattern.fullmatch(line))]
            net_printed = [(name, m) for name, _, pattern, _, _ in group_specs if (m := pattern.fullmatch(line))]
            dated = bool(header and header.fullmatch(line))
            candidate_continuation = next((m for pattern in continuations if (m := pattern.fullmatch(line))), None)
            continued = candidate_continuation if active is not None else None
            implicit_ignore = candidate_continuation is not None and active is None
            group_roles = []
            if active is not None and continued:
                group_roles.append(("primary", continued))
            if line_group and active is not None:
                group_roles.extend(("metadata", m) for pattern in line_group["metadata_continuation"]
                                   if (m := pattern.fullmatch(line)))
                if not match:
                    group_roles.extend(("additional", spec, m) for spec in additional_specs
                                       if (m := spec["entry"].fullmatch(line)))
                for spec in additional_specs:
                    member = active["additional"].get(spec["name"])
                    if member is None:
                        continue
                    group_roles.extend(("additional_amount", member, m) for pattern in spec["continuation"]
                                       if (m := pattern.fullmatch(line)))
                    group_roles.extend(("additional_metadata", member, m) for pattern in spec["metadata_continuation"]
                                       if (m := pattern.fullmatch(line)))
            elif line_group and not match:
                metadata_shapes = [pattern.fullmatch(line) for pattern in line_group["metadata_continuation"]]
                metadata_shapes += [pattern.fullmatch(line) for spec in additional_specs
                                    for pattern in spec["metadata_continuation"]]
                unattached = [spec["entry"].fullmatch(line) for spec in additional_specs]
                amount_shapes = [pattern.fullmatch(line) for spec in additional_specs for pattern in spec["continuation"]]
                explicit_ignore = any(pattern.fullmatch(line) for pattern in ignore)
                standalone_metadata = any(metadata_shapes) and explicit_ignore
                _require(not any(unattached) and (not any(amount_shapes) or standalone_metadata),
                         f"{at}: a line-group role has no active primary entry.")
                # Metadata outside a group is never implicitly ignored; only an ordinary explicit ignore can claim it.
                if any(metadata_shapes):
                    implicit_ignore = False
            if line_group and active is not None and not match:
                group_roles = resolve_group_roles(group_roles, at)
            combined = bool(line_group and len(group_roles) == 2
                            and [role[0] for role in group_roles] == ["primary", "additional"])
            roles = (bool(match) + len(printed) + len(identified) + len(net_printed) + dated
                     + (0 if group_roles else sum(bool(p.fullmatch(line)) for p in ignore))
                     + (1 if combined else len(group_roles)) + implicit_ignore)
            _require(roles == 1, f"{at}: a statement line has no unique role in its layout.")
            if match:
                entries.append((at, _joined_entry_fields(match.groupdict(default=""), join_fields)))
                index = len(entries) - 1
                groups = [name for name, pattern, _, _, _ in group_specs if pattern.fullmatch(line)]
                _require(not group_specs or len(groups) == 1, f"{at}: entry has no unique net control group.")
                if groups:
                    entry_groups[index] = groups[0]
                active = {"primary": index, "block": block, "additional": {}, "members": []}
                shared = [(spec, m) for spec in additional_specs if (m := spec["entry"].fullmatch(line))]
                _require(len(shared) <= 1, f"{at}: additional posting patterns are ambiguous on one native line.")
                if shared:
                    add_additional(*shared[0], at, active, block)
            elif group_roles:
                for role in group_roles:
                    if line_group:
                        _require(block is active["block"], f"{at}: a native line group cannot cross a native block.")
                    if role[0] == "primary":
                        update_primary(active, role[1], at)
                    elif role[0] == "metadata":
                        update_primary(active, role[1], at, metadata=True)
                    elif role[0] == "additional":
                        add_additional(role[1], role[2], at, active, block)
                    else:
                        _, member, hit = role
                        previous_at, previous = entries[member]
                        merged = (_metadata_fields(previous, hit, at, join_fields, line_group["metadata_multiple"])
                                  if role[0] == "additional_metadata" else
                                  _continued_fields(previous, hit, at, strict_amount=True, amount_fields=amount_fields,
                                                    join_fields=join_fields))
                        entries[member] = (_extended_line_place(previous_at, at), merged)
            elif dated:
                evidence["period"].append(at)
                active = None
            elif identified:
                key, hit = identified[0]
                value = (hit["value"] or "").strip()
                _require(value and constants.get(key, value) == value, f"{at}: conflicting printed series identity.")
                constants[key] = value
                evidence["context"].setdefault(key, []).append(at)
                active = None
            elif printed:
                key, hit = printed[0]
                if not hit["value"]:
                    pending_control = ("base", key, at)
                    active = None
                    continue
                value = reports._amount(hit["value"])
                _require(value is not None and (key not in found or found[key] == value), f"{at}: invalid or repeated printed control.")
                if key in found:
                    evidence.setdefault("control_copies", {}).setdefault(key, []).append(at)
                else:
                    found[key] = value
                    evidence["controls"][key] = at
                active = None
            elif net_printed:
                name, hit = net_printed[0]
                if not hit["value"]:
                    pending_control = ("net", name, at)
                    active = None
                    continue
                value = reports._amount(hit["value"])
                _require(value is not None and (name not in net_found or net_found[name] == value),
                         f"{at}: invalid or conflicting repeated net control.")
                net_found[name] = value
                net_evidence[name].append(at)
                active = None
            else:
                active = None
    _require(not pending_control, "A printed statement control has no following value.")
    _require(found.keys() == controls.keys(), "A printed statement control is missing.")
    _require(constants.keys() == headers.keys(), "A printed series identity is missing.")
    # Printed values and every occurrence remain available even if a later control check blocks the source.
    for key, printed in found.items():
        places = [evidence["controls"][key], *evidence.get("control_copies", {}).get(key, ())]
        evidence.setdefault("control_checks", {})[key] = _control_check(printed, None, places)
    for name, _, _, amount_field, control_sign in group_specs:
        values = [reports._amount(raw.get(amount_field)) for index, (at, raw) in enumerate(entries)
                  if entry_groups.get(index) == name]
        _require(all(value is not None for value in values), f"{name}: an entry has no valid amount for its net control.")
        _require(name in net_found, f"{name}: entries disagree with the printed net control.")
        total = reports._sum(values)
        computed = total.copy_negate() if control_sign == -1 else total
        evidence.setdefault("net_controls", {})[name] = net_evidence[name]
        evidence.setdefault("net_control_checks", {})[name] = _control_check(net_found[name], computed, net_evidence[name])
        if computed != net_found[name]:
            raise _Blocked(f"{name}: entries disagree with the printed net control.", evidence)
    return entries, found, constants, evidence


def _mapping(obj, fields):
    _require(isinstance(obj, dict) and obj.keys() <= fields.keys()
             and all(isinstance(v, str) and v.strip() for v in obj.values()), "Invalid original field mapping or constant.")


def _coverage(plan, definition, start, end):
    """Every declared account/unit (or other source series) must cover every requested day exactly once."""
    series = plan["coverage"]
    _require(isinstance(series, dict) and series, "Declare the expected source series for the entire reporting window.")
    columns = {k for k, v in definition["fields"].items() if v.get("required") and v.get("type", "text") == "text"}
    identities = set()
    periods = defaultdict(list)
    for name, context in series.items():
        _mapping(context, definition["fields"])
        identity = tuple(sorted(context.items()))
        _require(isinstance(name, str) and name.strip() and columns == context.keys() and identity not in identities,
                 "Each expected series needs a distinct identity including all required text fields.")
        identities.add(identity)
    first, last = (date.fromisoformat(day).toordinal() for day in (start, end))
    for item in plan["sources"]:
        _keys(item, ("source", "series", "since", "until"),
              ("map", "set", "parts", "layout", "use", "amount_sign", "select", "allow_preceding_entries", "format", "date_format"))
        _require(isinstance(item["source"], str) and SOURCE_ID_RE.fullmatch(item["source"]),
                 "An expected document has no registered source ID.")
        _require(item.get("use", "match") in ("match", "report-only"), "An original must match ledger entries or supply report-only inputs.")
        if "date_format" in item:
            _require(item["date_format"] in ("iso", "mdy", "dmy"), "An original date_format must be iso, mdy, or dmy.")
        name = item["series"]
        _require(isinstance(name, str) and name in series, "An original names an undeclared source series.")
        lo, hi = reports._bounds(definition["date"], item["since"], item["until"])
        _require(lo and hi and item["since"] == lo and item["until"] == hi and lo <= end and hi >= start,
                 "An original does not cover any part of the requested period or uses non-canonical dates.")
        periods[name].append((max(first, date.fromisoformat(lo).toordinal()), min(last, date.fromisoformat(hi).toordinal())))
    gaps = []
    for name in series:
        next_day = first
        for lo, hi in sorted(periods[name]):
            if lo != next_day:
                gaps.append({"series": name, "reason": "gap" if lo > next_day else "overlap",
                             "since": date.fromordinal(min(lo, next_day)).isoformat(),
                             "until": date.fromordinal(lo - 1 if lo > next_day else min(next_day - 1, hi)).isoformat()})
            next_day = max(next_day, hi + 1)
        if next_day <= last:
            gaps.append({"series": name, "reason": "gap", "since": date.fromordinal(next_day).isoformat(), "until": end})
    return gaps


def _source_entries(ws, item, meta, path, definition, spec, blocks, context):
    fields, measure = definition["fields"], spec["sum"]
    day_key = definition["date"]
    dataset_date_format = fields[day_key].get("format", "iso")
    if "date_format" in item:
        _require(item["date_format"] in ("iso", "mdy", "dmy"), "An original date_format must be iso, mdy, or dmy.")
    item_date_format = item.get("date_format", dataset_date_format)
    amount_sign = item.get("amount_sign", 1)
    _require(type(amount_sign) is int and amount_sign in (-1, 1), "amount_sign must be 1 or -1.")
    selection = item.get("select", {})
    _require(isinstance(selection, dict) and all(isinstance(k, str) and k and isinstance(v, str) and v
                                                for k, v in selection.items()), "Original row selection must name exact printed cells.")
    _require(type(item.get("allow_preceding_entries", False)) is bool, "allow_preceding_entries must be true or false.")
    fixed, parts = item.get("set", {}), item.get("parts")
    _mapping(fixed, fields)
    if "map" in item:
        mapping = item["map"]
    else:
        if "layout" in item:
            layout = item["layout"]
            _require(isinstance(layout, dict) and "entry" in layout, "The original needs a declared entry layout.")
            columns = list(_pattern(layout["entry"]).groupindex)
        else:
            _require(meta["type"] == "csv", "Only a delimited table can supply column names without a layout.")
            columns = package_tables._columns(path)
        # Printed context is read and checked below, separately from entry captures.
        headers = item.get("layout", {}).get("context", {})
        _require(isinstance(headers, dict), "Printed context must name fields and patterns.")
        supplied = {**fixed, **{k: "header" for k in headers}}
        mapping, _ = package_tables._choices(fields, columns, None, supplied)
    _mapping(mapping, fields)
    _require(not mapping.keys() & fixed.keys() and len(set(mapping.values())) == len(mapping)
             and not fixed.keys() & set(measure.values()) and definition["date"] in mapping,
             "The date and measured values must come from distinct original columns or captures.")
    _require(any(key in mapping for key in measure.values()), "No original amount field is mapped.")
    if parts is not None:
        _require(isinstance(parts, list) and parts and measure.get("field"), "A split needs components and a signed measure.")
        for part in parts:
            _keys(part, ("column", "set"))
            _mapping(part["set"], fields)
            groups = set(spec.get("group_by", ())) - set(definition.get("unique_by", ())) - {spec.get("unit")}
            _require(isinstance(part["column"], str) and part["column"] and part["set"].keys() <= groups
                     and all(not fields[k].get("required") and fields[k].get("type", "text") == "text" for k in part["set"]),
                     "Each split may assign only optional text grouping fields, never an identity or unit.")
        components = {p["column"] for p in parts}
        _require(len(components) == len(parts) and components.isdisjoint(mapping.values()),
                 "A split needs distinct original component columns, separate from its posted amount.")
    sid = meta["id"]
    evidence = {}
    if meta["type"] == "csv" and "layout" not in item:
        entries, controls = _csv_entries(path, sid), {}
    else:
        _require(meta["type"] in ("text", "pdf") and "layout" in item, "This original needs a supported statement layout.")
        if sid not in blocks:
            blocks[sid] = native_blocks(ws, meta, path)
        amount_captures = {col for key, col in mapping.items() if key in measure.values()}
        entries, controls, printed, evidence = _document_entries(meta, item["layout"], blocks[sid], (item["since"], item["until"]),
                                                                 item_date_format, amount_captures)
        _require(not printed.keys() & mapping.keys() and all(context.get(k) == v for k, v in printed.items()),
                 "The printed series context contradicts the inventory.")
        fixed = {**fixed, **printed}
    context_aliases = defaultdict(set)
    for k, value in fixed.items():
        for name in (k, *fields[k].get("aliases", ())):
            context_aliases[name.strip().casefold()].add(value)
    control_values, expected, postings, parents = [], [], [], []
    for at, raw in entries:
        _require(all(col in raw for col in (*mapping.values(), *selection)), f"{at}: an original column or capture is missing.")
        if any(raw[column].strip() != wanted for column, wanted in selection.items()):
            continue
        for col, cell in raw.items():
            wanted_values = context_aliases.get(col.strip().casefold())
            if wanted_values:
                text = (cell or "").strip() if isinstance(cell, str) else str(cell).strip()
                _require(not text or all(text == value for value in wanted_values),
                         f"{at}: the printed series context contradicts its declared constant.")
        projected = {**{key: raw[col] for key, col in mapping.items()}, **fixed}
        day = reports._day(projected[day_key], item_date_format)
        if not day and evidence.get("period"):
            day = statement_rows.period_day(projected[day_key], item["since"], item["until"],
                                            item_date_format,
                                            allow_preceding=item.get("allow_preceding_entries", False))
        _require(day is not None, f"{at}: missing or invalid original fields.")
        projected[day_key] = day
        if "date_format" in item:
            for key, spec_field in fields.items():
                if key != day_key and spec_field.get("type") == "date" and key in mapping:
                    raw_date = str(projected.get(key) or "").strip()
                    if raw_date:
                        parsed_date = reports._day(raw_date, item_date_format)
                        _require(parsed_date is not None, f"{at}: missing or invalid original fields.")
                        projected[key] = parsed_date
        _require(not reports._problems(projected, fields), f"{at}: missing or invalid original fields.")
        try:
            raw_value = reports._measure(projected, measure)
        except ValueError as err:
            raise _Blocked(f"{at}: {err}") from None
        value = _signed(raw_value, amount_sign)
        control_values.append(raw_value)
        cols = [col for key, col in mapping.items() if key in measure.values() and raw[col].strip()]
        normalized = _with_signed_measure(projected, measure, value, fields)
        postings.append((at, normalized, value, cols))
        parent = (at, tuple(cols))
        if parts is None:
            expected.append(postings[-1])
            parents.append(parent)
            continue
        component_values = []
        for part in parts:
            column = part["column"]
            amount = reports._amount(raw.get(column))
            _require(amount is not None, f"{at}: missing or invalid split component.")
            component_values.append(amount)
            component = {k: v for k, v in projected.items() if k not in measure.values()}
            signed_amount = _signed(amount, amount_sign)
            expected.append((at, _with_signed_measure({**component, **part["set"]}, measure, signed_amount, fields),
                             signed_amount, [column]))
            parents.append(parent)
        _require(reports._sum(component_values) == raw_value, f"{at}: components do not sum exactly to the posted amount.")
    if controls:
        actual = {"count": Decimal(len(control_values)), "increases": reports._sum([v for v in control_values if v > 0]),
                  "decreases": reports._sum([v.copy_abs() for v in control_values if v < 0])}
        for key, printed in controls.items():
            # Opening has no independent computed value. Closing is opening plus every signed native entry.
            computed = (reports._sum([controls["opening"], *control_values]) if key == "closing" else
                        None if key == "opening" else actual[key])
            places = [evidence["controls"][key], *evidence.get("control_copies", {}).get(key, ())]
            evidence.setdefault("control_checks", {})[key] = _control_check(printed, computed, places)
        if any(controls[key] != actual[key] for key in controls.keys() & actual.keys()):
            raise _Blocked("The extracted rows disagree with the statement's printed controls.", evidence)
        if "opening" in controls and reports._sum([controls["opening"], *control_values]) != controls["closing"]:
            raise _Blocked("Opening balance plus signed entries does not equal closing balance.", evidence)
    _require(expected or controls.get("count") == 0, "An empty original needs an explicit printed zero count.")
    evidence["_contribution_parents"] = parents
    return expected, controls, postings, evidence


def report_fields(definition, spec, filtered=()):
    """The fields that decide where an amount is counted: its date, the dataset's identity and required
    fields, whatever the report groups, excludes, or takes the latest by, its unit, and any field a query
    filters on. A working table must agree with the original on each of them or leave it empty."""
    keys = {definition["date"], *definition.get("unique_by", ()), *spec.get("group_by", ()), *spec.get("exclude", ()),
            *spec.get("latest_by", ()), *filtered}
    if spec.get("unit"):
        keys.add(spec["unit"])
    keys.update(k for k, field in definition["fields"].items() if field.get("required"))
    return keys & definition["fields"].keys()


def _signature(fields, keys, definition, value):
    """The compared fields as written, dates and decimals by their values, and the signed measure once."""
    out = []
    for key in keys:
        field = definition["fields"][key]
        raw = str(fields.get(key) or "").strip()
        if raw and field.get("type") == "date":
            raw = reports._day(raw, field.get("format", "iso"))
        elif raw and field.get("type") == "decimal":
            raw = reports._amount(raw)
        out.append(raw)
    return (*out, value)


def _citation(refs, at, columns, identified, line_counts):
    """A comparable, contradictory pinpoint is never repaired by agreement on fields."""
    if not refs:
        return "by_fields" if identified else None
    method = "declared"
    for ref in refs:
        if not ref["at"] or ref["sources"] != [at.partition("#")[0]] or ref.get("unchecked_quote"):
            return None
        if ref["at"] == at or ref["at"] in {at + "/col:" + col for col in columns}:
            continue
        original, given = parse(at), parse(ref["at"])
        if identified and original.kind == given.kind and original.unit == given.unit and original.kind in ("page", "lines") and (
                not given.line_start or given.line_start <= original.line_start <= (given.line_end or given.line_start)):
            if given.line_end and given.line_end > line_counts.get((original.source_id, original.unit), 0):
                method = "recovered"
            continue
        if identified and (given.kind == "source" or (given.kind == "lines" and original.kind == "page")):
            method = "recovered"
        else:
            return None
    return method


def _compare_rows(data, definition, spec, expected, direct, start, end, assigned, identify_by, blocks, through=None,
                  corroborations=None, filtered=(), line_group_passes=None, entry_periods=None,
                  contribution_parents=None, split_contributions=None):
    """Match each working row in the window to one original contribution, and each contribution to one row.

    A row is compared on every field its original states and on every field that decides where the amount
    is counted (report_fields). A field the working table alone carries, and the report does not use, is
    listed as not compared. Entries the original states identically are paired in file order when the
    working table has exactly as many rows for them: no total depends on which row takes which entry.
    """
    date_key, measure = definition["date"], spec["sum"]
    date_format = definition["fields"][date_key].get("format", "iso")
    measured = set(measure.values())
    always = report_fields(definition, spec, filtered) | (set(identify_by) & definition["fields"].keys())
    candidates, key_places, split_keys = defaultdict(lambda: defaultdict(list)), defaultdict(set), set()
    line_counts = {(sid, block.unit or None): len(block.lines) for sid, readings in blocks.items() for block in readings}
    unique = definition.get("unique_by", [])
    # An enumeration is only an internal claim key. It never becomes a transaction ID or public evidence place.
    contribution_places = [(at, tuple(columns)) for at, _, _, columns in expected]
    contribution_parents = contribution_parents or {}
    parent_places = [contribution_parents.get(identity, place) for identity, place in enumerate(contribution_places)]
    split_contributions = split_contributions or set()
    for identity, (at, fields, value, columns) in enumerate(expected):
        classification = {k: fields[k] for k in assigned if k in fields}
        keys = tuple(sorted(((always | fields.keys()) & definition["fields"].keys()) - measured - set(assigned)))
        candidates[keys][_signature(fields, keys, definition, value)].append((identity, classification))
    split_parents = defaultdict(set)
    for identity, (at, fields, _, _) in enumerate([*expected, *direct]):
        key = reports._unique_key(fields, unique, definition["fields"]) if unique else ()
        if key and all(value is not None for value in key):
            key_places[key].add(at)
            if identity < len(expected) and identity in split_contributions:
                split_parents[key].add(parent_places[identity])
    split_keys = {key for key, parents in split_parents.items() if len(parents) == 1}
    problems = []
    if any(len(places) > 1 for places in key_places.values()):
        problems.append("A declared identity occurs more than once in the independent originals.")
    claims, pins, matched, discrepancies, pending = defaultdict(list), defaultdict(set), {}, [], []
    carried, working_keys = set(), defaultdict(list)
    for row in data["rows"]:
        fields = row["fields"]
        day = reports._day(fields.get(date_key), date_format)
        if row.get("misfit"):  # its date cell may be another column's: the window cannot be put to it
            discrepancies.append({"row": row["id"], "reason": reports.MISFIT})
            continue
        if day and not start <= day <= end:
            continue
        key = reports._unique_key(fields, unique, definition["fields"]) if unique else ()
        complete = bool(key) and all(value is not None for value in key)
        if complete:  # another period's rows answer to that period's originals
            working_keys[key].append(row["id"])
        carried.update(k for k, v in fields.items() if (v or "").strip())
        for ref in row.get("references", []):
            if ref.get("at"):
                pins[ref["at"]].add(row["id"])
        try:
            if not day or reports._row_problems(row, definition["fields"]):
                raise ValueError("Invalid analysis fields.")
            value = reports._measure(fields, measure)
        except ValueError as err:
            discrepancies.append({"row": row["id"], "reason": str(err)})
            continue
        keyed = complete and len(key_places.get(key, ())) == 1
        members = [m for keys, table in candidates.items() for m in table.get(_signature(fields, keys, definition, value), ())]
        # Agreement on fields can name an entry only where the inventory says which fields identify one.
        nameable = keyed or bool(identify_by and all(reports._values(fields, identify_by)))
        identified = keyed or (nameable and len(members) == 1)
        refs = row.get("references", [])
        also_supported = []
        if keyed and key not in split_keys and corroborations:
            refs, also_supported = original_search.corroborated_references(refs, key, day, value, fields, corroborations)
        if through is not None:
            via = through.get(row["id"])
            if not via:
                discrepancies.append({"row": row["id"], "reason": "No uniquely verified intermediate row for this contribution."})
                continue
            members = [m for m in members if parent_places[m[0]] ==
                       (via["original"]["at"], tuple(via["original"]["columns"]))]
            refs = [ref for ref in refs if not (not ref.get("unchecked_quote") and ref["sources"] == [via["row"].partition("#")[0]]
                    and ref.get("at") in (via["row"], *via["amount_cells"]))]
            identified = True
        agreeing = [(identity, contribution_places[identity]) for identity, classification in members
                    if all((fields.get(k) or "").strip() == v.strip() for k, v in classification.items())]
        matches = [(identity, how) for identity, (at, cols) in agreeing
                   if (how := _citation(refs, at, cols, identified, line_counts))]
        if len(matches) == 1:
            identity, how = matches[0]
            claims[identity].append((row["id"], how, also_supported, None))
            continue
        # Several entries the original states identically: any of them the row's own citation allows.
        possible = {identity: how for identity, (at, cols) in agreeing
                    if (how := _citation(refs, at, cols, True, line_counts))} if nameable else {}
        if len(possible) > 1 or (possible and not matches):
            pending.append((row["id"], possible, also_supported))
        else:
            discrepancies.append({"row": row["id"], "reason": "No unique independent original entry agrees with this row."})
    pools, shared = defaultdict(list), defaultdict(int)
    for rid, possible, also_supported in pending:
        pools[frozenset(possible)].append((rid, possible, also_supported))
    for places in pools:
        for place in places:
            shared[place] += 1
    for places, rows in pools.items():
        free = sorted(place for place in places if place not in claims)
        if len(rows) != len(free) or any(shared[place] > 1 for place in places):
            reason = (f"{len(rows)} row{'s share' if len(rows) != 1 else ' has'} one description of {len(free)} identical "
                      f"original entr{'y' if len(free) == 1 else 'ies'} that no other row has taken.")
            discrepancies.extend({"row": rid, "reason": reason} for rid, _, _ in rows)
            continue
        identical = [contribution_places[place][0] for place in sorted(places)]
        for (rid, possible, also_supported), place in zip(rows, free):
            claims[place].append((rid, "paired" if len(places) > 1 else possible[place], also_supported, identical))
    # A row may cite the same native line as another genuine posting from the same line_groups pass.
    # Only another sole, agreeing claim from that same pass at that exact public place excuses its pin;
    # an otherwise unaccounted citation still blocks the match.
    sole_claimants = defaultdict(set)
    if line_group_passes:
        for identity, users in claims.items():
            pass_id = line_group_passes.get(identity)
            if pass_id is not None and len(users) == 1:
                sole_claimants[(pass_id, contribution_places[identity])].add(users[0][0])
    for identity, users in claims.items():
        at, cols = contribution_places[identity]
        ids = {user[0] for user in users}
        also = pins.get(at, set()).union(*(pins.get(at + "/col:" + c, ()) for c in cols))
        pass_id = line_group_passes.get(identity) if line_group_passes else None
        shared_pins = (sole_claimants[(pass_id, (at, cols))] - ids) if pass_id is not None else set()
        if len(users) == 1 and not also - ids - shared_pins:
            rid, how, also_supported, identical = users[0]
            matched[rid] = {"at": at, "columns": list(cols)}
            if identity in split_contributions:
                parent_at, parent_cols = parent_places[identity]
                matched[rid]["component_of"] = {"at": parent_at, "columns": list(parent_cols)}
            if entry_periods and identity in entry_periods:
                matched[rid]["period"] = dict(entry_periods[identity])
            if also_supported:
                matched[rid]["corroborating_places"] = also_supported
            if how == "recovered":
                matched[rid]["citation"] = "original_entry_recovered"
            elif how == "paired":
                matched[rid].update(citation="one_of_identical_entries", identical_entries=identical)
        else:
            discrepancies.extend({"row": rid, "reason": "An original contribution was used more than once."} for rid in ids)
    for key, rids in working_keys.items():
        if len(rids) < 2:
            continue
        families = set()
        for rid in rids:
            component = (matched.get(rid) or {}).get("component_of")
            if component is None:
                families = set()
                break
            families.add((component["at"], tuple(component["columns"])))
        if len(families) != 1:
            problems.append("A declared identity occurs more than once in the analysis rows.")
    missing = [{"at": at, "columns": list(columns), "date": reports._day(fields[date_key], date_format), "value": format(value, "f"),
                **({"unit": (fields.get(spec["unit"]) or "").strip()} if spec.get("unit") else {}),
                **({"period": dict(entry_periods[identity])} if entry_periods and identity in entry_periods else {})}
               for identity, (at, fields, value, columns) in enumerate(expected) if identity not in claims]
    if discrepancies or missing:
        problems.append("The originals and analysis rows do not match one to one.")
    compared = ((always & definition["fields"].keys()) - measured - set(assigned)) | {k for keys in candidates for k in keys}
    fields_used = {"compared": sorted(compared), "measure": sorted(measured & definition["fields"].keys()),
                   "assigned_from_table": sorted(assigned),
                   "not_compared": sorted((carried & definition["fields"].keys()) - compared - measured - set(assigned))}
    return matched, missing, discrepancies, problems, fields_used


def _through(ws, item, intermediate, compiled, data, dataset, definition, spec, postings, start, end, identify_by, blocks,
             register, selected, excluded, boundaries, posting_line_group_passes=None):
    """Prove the intermediate's posted amount first, then join its physical row to each compiled contribution."""
    _keys(item, ("source", "map", "join"), ("set", "reference"))
    mapping, fixed, join = item["map"], item.get("set", {}), item["join"]
    fields, measured, day_key = definition["fields"], spec["sum"], definition["date"]
    _mapping(mapping, fields)
    _mapping(fixed, fields)
    contexts = {k for k, field in fields.items() if field.get("required") and field.get("type", "text") == "text"}
    _require(fixed.keys() <= contexts and not fixed.keys() & mapping.keys() and len(set(mapping.values())) == len(mapping)
             and contexts <= (mapping.keys() | fixed.keys()) and day_key in mapping and set(measured.values()) & mapping.keys()
             and set(identify_by) <= mapping.keys(), "The intermediate needs its posted date, measure, series, and identifying fields.")
    _require(isinstance(join, dict) and set(mapping.values()) <= join.keys()
             and all(isinstance(v, str) and v.strip() for v in join.values()) and len(set(join.values())) == len(join),
             "Join the intermediate to distinct physical compilation columns, including its original posted fields.")
    header = package_tables._columns(intermediate)
    _require(join.keys() <= set(header), "An intermediate join column is absent.")
    reference = item.get("reference")
    if reference is not None:
        _keys(reference, ("source",), ("locator",))
        _require(all(isinstance(c, str) and c in header for c in reference.values()), "A declared intermediate reference column is absent.")
    else:
        source_col = next((c for c in tables.SOURCE_NAMES if c in header), None)
        loc_col = next((c for c in tables.LOCATOR_NAMES if c in header), None)
        reference = {"source": source_col} if source_col else None
        if reference and loc_col:
            reference["locator"] = loc_col
    finder = tables.SourceFinder(ws)
    schema = {"rests_on": [reference] if reference else []}
    subset = {**definition, "fields": {k: fields[k] for k in fields if k in mapping or k in fixed}}
    rows, keys, amount_cells = [], defaultdict(list), {}
    for at, raw in _csv_entries(intermediate, item["source"]):
        projected = {**{k: raw[col] for k, col in mapping.items()}, **fixed}
        day = reports._day(projected[day_key], fields[day_key].get("format", "iso"))
        if day and not start <= day <= end:
            continue
        for k, value in fixed.items():
            aliases = {name.casefold() for name in (k, *fields[k].get("aliases", ()))}
            _require(all(not v.strip() or v.strip() == value for c, v in raw.items() if c.strip().casefold() in aliases),
                     "A printed intermediate field contradicts its declared context.")
        refs = tables.declared_references(raw, schema, finder, (), ())
        refs = [register.reference(ref, selected) for ref in refs]
        rows.append({"id": at, "fields": projected, "references": refs})
        keys[tuple(raw[c].strip() for c in join)].append(at)
        amount_cells[at] = [at + "/col:" + c for k, c in mapping.items() if k in measured.values() and raw[c].strip()]
    corroborations = original_search.corroborating_tables(ws, rows, register, definition, spec, excluded, boundaries)
    matched, missing, differences, problems, _ = _compare_rows({"rows": rows}, subset, spec, postings, [], start, end, [], identify_by,
                                                               blocks, corroborations=corroborations,
                                                               line_group_passes=posting_line_group_passes)
    bindings = package_tables._bindings(ws, data["package"]["id"], dataset)
    wanted = defaultdict(dict)
    for row in data["rows"]:
        d = reports._day(row["fields"].get(day_key), fields[day_key].get("format", "iso"))
        if not d or start <= d <= end:
            wanted[row["source"]][row["origin"]] = row
    links, used = {}, set()
    for sid, targets in wanted.items():
        _require(None not in targets and sid in compiled and set(join.values()) <= set(package_tables._columns(compiled[sid])),
                 "A compiled row or join column has no physical origin.")
        for at, raw in _csv_entries(compiled[sid], sid):
            row = targets.get(at)
            if row is None:
                continue
            key = tuple(raw[c].strip() for c in join.values())
            candidates = keys.get(key, [])
            if len(candidates) != 1 or candidates[0] not in matched:
                continue
            binding = bindings[row["table"]]["mapping"]
            if any((row["fields"].get(k) or "").strip() != raw[c].strip() for k, c in binding.items()):
                continue
            via = candidates[0]
            links[row["id"]] = {"row": via, "amount_cells": amount_cells[via], "original": matched[via],
                                "compiled_amount_cells": [at + "/col:" + c for k, c in binding.items()
                                                          if k in measured.values() and raw[c].strip()]}
            used.add(via)
    unused = sorted(matched.keys() - used)
    if unused:
        problems.append("Verified intermediate rows have no compiled disposition.")
    return links, {"source": item["source"], "matched": len(matched), "missing_originals": missing,
                   "discrepancies": differences, "unused_rows": unused}, problems


def _assignments(ws, data, definition, dataset, spec, plan, compiled, start, end):
    """An inventory may name the immutable compilation as the authority for its report classifications only."""
    keys = plan.get("assign_from_table", [])
    eligible = {k for k in (*spec.get("group_by", ()), *spec.get("exclude", ())) if k != spec.get("unit")
                and k not in definition.get("unique_by", ()) and not definition["fields"][k].get("required")
                and definition["fields"][k].get("type", "text") == "text"}
    _require(isinstance(keys, list) and all(isinstance(k, str) and k in eligible for k in keys) and len(keys) == len(set(keys)),
             "Only optional text classifications used for grouping or exclusion may be assigned from a table.")
    if not keys:
        return []
    bindings = package_tables._bindings(ws, data["package"]["id"], dataset)
    date_key = definition["date"]
    date_format = definition["fields"][date_key].get("format", "iso")
    required = defaultdict(dict)
    for row in data["rows"]:
        d = reports._day(row["fields"].get(date_key), date_format)
        if d and not start <= d <= end:
            continue
        loc = parse(row.get("origin") or "")
        _require(loc.kind == "row" and loc.source_id == row["source"] and row["origin"] not in required[loc.source_id],
                 "A compiled classification needs a distinct original table row.")
        required[loc.source_id][row["origin"]] = row
    for sid, wanted in required.items():
        path = compiled[sid]
        _require(path.suffix.lower() in (".csv", ".tsv"), "Classifications must cite original CSV or TSV cells.")
        for at, cells in _csv_entries(path, sid):
            row = wanted.pop(at, None)
            if row is None:
                continue
            mapping = bindings[row["table"]]["mapping"]
            places = {}
            for k in keys:
                col = mapping.get(k)
                _require(col in cells and (row["fields"].get(k) or "").strip() == cells[col].strip(),
                         f"{at}: a report classification is missing or differs from its compiled cell.")
                places[k] = at + "/col:" + col
            row["assignments"] = places
        _require(not wanted, "A compiled assignment row is missing.")
    return keys


def _published_cells(ws, plan, spec, start, end, boundaries, inputs):
    """Read the separately registered publication. Its measured column cannot identify a group."""
    item = plan["publication"]
    _keys(item, ("source", "by", "net"), ("unit", "month", "decimal_places", "rounding"))
    sid = item["source"]
    meta, path = _file(ws, sid, boundaries)
    _require(meta["type"] == "csv" and sid not in inputs, "The publication must be a separate registered CSV or TSV.")
    groups = list(spec.get("group_by", ()))
    _require(isinstance(item["by"], dict) and item["by"].keys() == set(groups)
             and bool(spec.get("unit")) == ("unit" in item) and bool(spec.get("month")) == ("month" in item),
             "The publication must identify every report group, unit, and month.")
    digits = item.get("decimal_places")
    _require(digits is None or (type(digits) is int and 0 <= digits <= 12), "Invalid publication decimal places.")
    rounding = item.get("rounding", "half-up")
    _require(isinstance(rounding, str) and rounding in ROUNDING and ("rounding" not in item or digits is not None),
             "A publication rounds half-up, half-even, down, or up, at its declared decimal_places.")
    columns = [item["net"], *(item[k] for k in ("unit", "month") if k in item), *(item["by"][k] for k in groups)]
    _require(all(isinstance(c, str) and c.strip() for c in columns) and len(columns) == len(set(columns)),
             "Publication fields need distinct physical columns.")
    printed = {}
    for at, row in _csv_entries(path, sid):
        _require(set(columns) <= row.keys(), "A declared publication column is absent.")
        month = row[item["month"]].strip() if "month" in item else ""
        if "month" in item:
            _require(bool(re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month)), "A publication month is missing or invalid.")
            if not start[:7] <= month <= end[:7]:
                continue
        unit = row[item["unit"]].strip() if "unit" in item else ""
        key = (month, unit, tuple(row[item["by"][k]].strip() for k in groups))
        value = reports._amount(row[item["net"]])
        _require(value is not None and key not in printed, "The publication has an invalid net or a repeated group.")
        printed[key] = (value, at + "/col:" + item["net"])
    return printed, digits, rounding


def check_publication(groups, printed, digits, rounding, by):
    """Compare both directions before releasing groups; retain each agreeing published cell."""
    remaining = dict(printed)
    cells, different, absent = [], [], 0
    for group in groups:
        key = (group["month"] or "", group["unit"] or "", tuple(group["by"][k] for k in by))
        target = remaining.pop(key, None)
        if target is None:
            absent += 1
            continue
        value = Decimal(group["net"])
        if digits is not None:
            parts = value.as_tuple()
            prec = max(28, len(parts.digits) + digits + 2, value.adjusted() + digits + 3)
            emax = max(999999, value.adjusted() + digits + 2)
            emin = min(-999999, value.adjusted() - len(parts.digits) - digits - 2)
            ctx = Context(prec=prec, rounding=ROUNDING[rounding], Emin=emin, Emax=emax,
                          traps=[InvalidOperation, DivisionByZero, Overflow])
            with localcontext(ctx):
                value = value.quantize(Decimal(1).scaleb(-digits), rounding=ROUNDING[rounding])
            if value.is_zero():
                value = value.copy_abs()
        printed_value, place = target
        if value == printed_value:
            cells.append(place)
            group["published_at"] = place
        else:
            different.append(place)
    result = {"status": "differs" if absent or different or remaining else "reproduced", "matched": len(cells),
              "different_cells": different, "groups_not_published": absent, "unexplained_cells": [v[1] for v in remaining.values()]}
    if digits is not None:
        result.update(decimal_places=digits, rounding=rounding)
    return result


def compare(ws, data, definition, dataset, report, inventory, since, until, *, boundary=None, for_export=False,
            filtered=(), provisional=False):
    """Release all the scoped rows together, or none. Never return values or source identities from withheld inputs.

    `filtered` names the fields a query filters on: they decide what is counted, so they are compared too.
    With `provisional`, a comparison that ran and did not pass still marks each row that agrees with one
    original contribution, for a breakdown that is labeled as such and is never a reconciled result.
    """
    result = {"status": "blocked", "problems": []}
    try:
        _require(not data["withheld"] and not data.get("withheld_binding"),
                 "Some inputs are withheld; the whole selection cannot be reconciled.")
        spec = definition.get("reports", {}).get(report)
        _require(isinstance(spec, dict) and spec.get("sum") and definition.get("date"),
                 "This check requires a dated dataset and a measured report.")
        boundaries = {b for b in (boundary, "export" if for_export else None, "ai" if assistant_mode() else None) if b}
        from . import source_documents
        if inventory is None:
            bindings = package_tables._bindings(ws, data["package"]["id"], dataset)
            _require(bindings or not boundaries, "No analysis table is bound to this dataset.")
            compiled = {b["source"] for b in bindings.values()}
            register = source_documents.for_report(ws, data["package"], dataset, definition, compiled, boundaries)
            result["discovery"] = original_search.discover(ws, data, definition, spec, since, until, boundaries, bindings, register)
            if not boundaries:
                result["document_register"], result["document_counts"] = register.finish([])
                rows = result["discovery"]["rows"]
                relevant = {sid for row in rows for ref in row["references"] for sid in ref["sources"]}
                relevant.update(sid for row in rows for sid in row.get("competing_editions", ()))
                result["next_confirmation"] = register.next_confirmation(relevant)
                result["document_counts"]["material_document_confirmations_remaining"] = sum(1 for _ in register.pending_confirmations(relevant))
            result["problems"] = ["No independent full-period inventory. Located entries are candidates; no total is released."]
            if not bindings:
                result["problems"].append("No analysis table is bound to this dataset. The document register is available independently.")
            return result
        meta, path = _file(ws, inventory, boundaries)
        _require(meta["type"] == "json", "The originals inventory must be a registered JSON document.")
        plan = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_distinct)
        start, end = _plan_header(plan, data["package"], dataset, report, definition)
        _require(since in (None, start) and until in (None, end), "The report and inventory date windows must agree.")
        _require(isinstance(plan["sources"], list) and plan["sources"], "The inventory declares no expected originals.")
        gaps = _coverage(plan, definition, start, end)
        layouts = plan.get("layouts", {})
        _require(isinstance(layouts, dict), "Named layouts must be an object.")
        compiled = {b["source"] for b in package_tables._bindings(ws, data["package"]["id"], dataset).values()}
        _require(compiled, "No analysis table is bound to this dataset.")
        reserved = {inventory, *compiled}
        inputs, seen = [], set()
        intermediate = None
        if "through" in plan:
            via = plan["through"]
            _require(isinstance(via, dict) and isinstance(via.get("source"), str) and via["source"] not in reserved,
                     "The intermediate ledger must be separate from the inventory and bound compilations.")
            mid = via["source"]
            meta, intermediate = _file(ws, mid, boundaries)
            _require(meta["type"] == "csv", "The intermediate ledger must be a registered CSV or TSV.")
            reserved.add(mid)
        sections = defaultdict(list)
        declarations = set()
        # Resolve all permissions before returning any source-specific diagnostic.
        for declaration_index, raw_item in enumerate(plan["sources"]):
            item = document_formats.apply(ws, raw_item)
            sid = item["source"]
            _require(isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid), "An expected document has no registered source ID.")
            if (ws.sources_dir / sid / "meta.json").is_file():
                try:
                    info = sources.load_meta(ws, sid)
                except CollatorError:
                    if boundaries:
                        raise _Blocked(_WITHHELD_OR_UNAVAILABLE) from None
                    raise
                _require(not any(ws.profile.keeps_out(info["fences"], b) for b in boundaries | {"evidence"})
                         and not (boundaries and info.get("table")), _WITHHELD_OR_UNAVAILABLE)
            elif boundaries:
                raise _Blocked(_WITHHELD_OR_UNAVAILABLE)
            if isinstance(item.get("layout"), str):
                _require(item["layout"] in layouts, "An original names an unknown layout.")
                item = {**item, "layout": layouts[item["layout"]]}
            declaration = json.dumps(item, sort_keys=True)
            if declaration in declarations:
                continue
            declarations.add(declaration)
            _require(sid not in reserved,
                     "A declared original is a bound compilation, the inventory itself, or a repeated input.")
            bounded = isinstance(item.get("layout"), dict) and "period" in item["layout"]
            _require(sid not in seen or bool(item.get("select")) or (bounded and sections[sid] and all(
                layout == item["layout"] and (lo > item["until"] or hi < item["since"]) for lo, hi, layout in sections[sid])),
                "A declared original is a bound compilation, the inventory itself, or a repeated input.")
            if bounded:
                sections[sid].append((item["since"], item["until"], item["layout"]))
            seen.add(sid)
            inputs.append((declaration_index, item))
        publication = _published_cells(ws, plan, spec, start, end, boundaries, seen | reserved) if "publication" in plan else None
        downstream = {inventory, *compiled}
        if intermediate:
            downstream.add(mid)
        if "publication" in plan:
            downstream.add(plan["publication"]["source"])
        register = source_documents.for_report(ws, data["package"], dataset, definition, downstream, boundaries)
        relevant = {item["source"] for _, item in inputs}
        if not boundaries:
            result["next_confirmation"] = register.next_confirmation(relevant)
        # One declared source supplies coverage and amounts for a family. An exact citation to an
        # old edition stays attached to it; only verified equivalents share the selected file's addresses.
        representatives, per_source, families = {}, defaultdict(list), defaultdict(list)
        for _, item in inputs:
            sid = item["source"]
            per_source[sid].append(json.dumps({k: v for k, v in item.items() if k != "source"}, sort_keys=True))
        for sid in sorted(relevant):
            representative = register.representatives.get(sid, sid)
            record = register.documents.get(representative, {})
            status = record.get("status")
            if status in ("possible_copy_or_revision", "working_document", "not_issued_or_withdrawn", "verified_transcription", "unverified_transcription"):
                raise _Blocked("The declared source is not the current primary document: " + status.replace("_", " ") + ".")
            current = record.get("current_edition") or record.get("confirmed_primary") or representative
            families[current].append(sid)
        redundant = set()
        for current, members in families.items():
            primary = [sid for sid in members if register.representatives.get(sid, sid) == current]
            _require(primary, "The inventory declares an earlier edition without its current primary document.")
            chosen = current if current in primary else primary[0]
            representatives[current] = chosen
            for sid in members:
                if sid == chosen:
                    continue
                _require(sorted(per_source[sid]) == sorted(per_source[chosen]),
                         "Equivalent files have conflicting inventory declarations." if sid in primary else
                         "The current and earlier editions have conflicting inventory declarations.")
                redundant.add(sid)
                key = "equivalent_inputs" if sid in primary else "superseded_inputs"
                result.setdefault(key, []).append({"source": sid, "represented_by": chosen})
        if redundant:
            inputs = [(idx, item) for idx, item in inputs if item["source"] not in redundant]
        if len(inputs) != len(plan["sources"]):
            gaps = _coverage({**plan, "sources": [item for _, item in inputs]}, definition, start, end)
        for row in data["rows"]:
            row["references"] = [register.reference(ref, representatives) for ref in row.get("references", ())]
        # Only the visible working rows may supply classifications; use their immutable original cells.
        paths = {sid: _file(ws, sid, ())[1] for sid in compiled}
        assigned = _assignments(ws, data, definition, dataset, spec, plan, paths, start, end)
        identify_by = plan.get("identify_by", [])
        _require(isinstance(identify_by, list) and all(isinstance(k, str) and k in definition["fields"]
                 and definition["fields"][k].get("type", "text") == "text" and k not in assigned
                 and k not in plan["coverage"][next(iter(plan["coverage"]))] for k in identify_by)
                 and len(identify_by) == len(set(identify_by)),
                 "Additional identifying fields must be original text fields, distinct from series context and assigned classifications.")
        expected, direct, postings, evidence = [], [], [], []
        expected_parents, split_contributions = {}, set()
        line_group_passes, posting_line_group_passes = {}, {}
        source_periods = defaultdict(set)
        for _, item in inputs:
            source_periods[item["source"]].add((item["since"], item["until"]))
        expected_periods, direct_periods = {}, {}
        claimed_cells = {}
        date_key = definition["date"]
        date_format = definition["fields"][date_key].get("format", "iso")
        failed, blocks, originals = [], {}, {}
        for declaration_index, item in inputs:
            context = plan["coverage"][item["series"]]
            period = {key: item[key] for key in ("series", "source", "since", "until")}
            period["declaration_index"] = declaration_index
            places = None
            try:
                fixed = item.get("set", {})
                _mapping(fixed, definition["fields"])
                _require(all(k in context and context[k] == v for k, v in fixed.items()),
                         "Constants may supply only declared series context, never a transaction identity or measured value.")
                sid = item["source"]
                if sid not in originals:
                    originals[sid] = _file(ws, sid, boundaries, primary=True)
                original, path = originals[sid]
                entries, controls, raw_postings, places = _source_entries(ws, item, original, path, definition, spec, blocks, context)
                entry_parents = places.pop("_contribution_parents")
                _require(len(entry_parents) == len(entries), "The original's contribution identities are incomplete.")
                item_date_format = item.get("date_format", date_format)
                scoped, scoped_parents = [], []
                for entry_index, entry in enumerate(entries):
                    at, fields, _, _ = entry
                    day = reports._day(fields[date_key], item_date_format)
                    _require(day and (item.get("allow_preceding_entries", False) or item["since"] <= day) and day <= item["until"]
                             and all(fields.get(k) == v for k, v in context.items()),
                             f"{at}: entry outside its declared period or series.")
                    if start <= day <= end:
                        scoped.append(entry)
                        scoped_parents.append(entry_parents[entry_index])
                _require(scoped or entries or controls.get("count") == 0,
                         "No entries or printed zero count establish activity in an expected source period.")
                is_csv = original["type"] == "csv"
                item_keys = set()
                at_in_scope = {entry[0] for entry in scoped}
                for at, _, _, cols in scoped:
                    physical = [(sid, "place", at, tuple(cols)), *((sid, "cell", at, col) for col in cols)]
                    if is_csv:
                        physical.append((sid, "row", at))
                    else:
                        loc = parse(at)
                        if loc.line_start is not None:
                            physical.extend((sid, "line", loc.kind, loc.unit, line_no)
                                            for line_no in range(loc.line_start, (loc.line_end or loc.line_start) + 1))
                        else:
                            physical.append((sid, "loc", at))
                    for key in physical:
                        owner = claimed_cells.get(key)
                        _require(owner is None or owner == declaration_index,
                                 f"{at}: an original entry was claimed by more than one inventory declaration.")
                        item_keys.add(key)
                if is_csv:
                    for at, _, _, pcols in raw_postings:
                        if at not in at_in_scope:
                            continue
                        for key in ((sid, "row", at), *((sid, "cell", at, col) for col in pcols)):
                            owner = claimed_cells.get(key)
                            _require(owner is None or owner == declaration_index,
                                     f"{at}: an original entry was claimed by more than one inventory declaration.")
                            item_keys.add(key)
                for key in item_keys:
                    claimed_cells[key] = declaration_index
                is_line_group = isinstance(item.get("layout"), dict) and "line_groups" in item["layout"]
                period_tag = (
                    {"since": item["since"], "until": item["until"]}
                    if len(source_periods[sid]) > 1 or item.get("allow_preceding_entries", False)
                    else None
                )
                if item.get("use") == "report-only":
                    start_direct = len(direct)
                    direct.extend(scoped)
                    if period_tag is not None:
                        for idx in range(start_direct, len(direct)):
                            direct_periods[idx] = period_tag
                else:
                    start_idx = len(expected)
                    expected.extend(scoped)
                    for offset, parent in enumerate(scoped_parents):
                        expected_parents[start_idx + offset] = parent
                        if item.get("parts") is not None:
                            split_contributions.add(start_idx + offset)
                    if is_line_group:
                        for idx in range(start_idx, len(expected)):
                            line_group_passes[idx] = declaration_index
                    if period_tag is not None:
                        for idx in range(start_idx, len(expected)):
                            expected_periods[idx] = period_tag
                if item.get("use") != "report-only" and intermediate:
                    start_post = len(postings)
                    postings.extend(entry for entry in raw_postings if entry[0] in at_in_scope)
                    if is_line_group:
                        for idx in range(start_post, len(postings)):
                            posting_line_group_passes[idx] = declaration_index
            except (CollatorError, csv.Error, OSError, UnicodeError, ValueError, re.error) as err:
                reason = str(err) if isinstance(err, CollatorError) else "The original or its mapping could not be read."
                failed.append({**period, "reason": reason})
                places = getattr(err, "statement_evidence", None) or places
            if places:
                evidence.append({**period, **places})
        links, via_problems = None, []
        declared = relevant | downstream
        if intermediate:
            links, result["through"], via_problems = _through(ws, via, intermediate, paths, data, dataset, definition, spec, postings,
                                                             start, end, identify_by, blocks, register, representatives, declared,
                                                             boundaries, posting_line_group_passes=posting_line_group_passes)
        corroborations = original_search.corroborating_tables(ws, data["rows"], register, definition, spec, declared, boundaries)
        matched, missing, discrepancies, problems, fields_used = _compare_rows(
            data, definition, spec, expected, direct, start, end, assigned, identify_by, blocks, links, corroborations,
            filtered, line_group_passes=line_group_passes, entry_periods=expected_periods,
            contribution_parents=expected_parents, split_contributions=split_contributions)
        problems.extend(via_problems)
        if links is not None:
            for rid, original in matched.items():
                original["through"] = links[rid]
        if evidence:
            result["statement_places"] = evidence
        problems[:0] = (["A required source period is missing or overlaps another original."] if gaps else []) + [
            f["reason"] for f in failed]
        result.update(inventory=inventory, since=start, until=end, documents=len(inputs), matched=len(matched),
                      failed_sources=failed, period_gaps=gaps, report_only=len(direct), missing=missing,
                      discrepancies=discrepancies, problems=problems, fields=fields_used)
        if not problems or provisional:
            for row in data["rows"]:
                if row["id"] in matched:
                    row["original"] = matched[row["id"]]
            direct_bases = [
                at + "/col:" + cols[0] if at.split("#", 1)[1].startswith("row:") and len(cols) == 1 else at
                for at, _, _, cols in direct
            ]
            direct_totals = defaultdict(int)
            for base in direct_bases:
                direct_totals[base] += 1
            direct_seen = defaultdict(int)
            for direct_idx, (at, fields, _, cols) in enumerate(direct):
                sid, place = at.split("#", 1)
                base = direct_bases[direct_idx]
                direct_seen[base] += 1
                rid = base + f"/posting:{direct_seen[base]}" if direct_totals[base] > 1 else base
                orig = {"at": at, "columns": cols, "use": "report-only"}
                if direct_idx in direct_periods:
                    orig["period"] = dict(direct_periods[direct_idx])
                data["rows"].append({"id": rid, "source": sid, "origin": at, "fields": fields,
                                     "original": orig})
        if not problems:
            result["status"] = "matched"
            if publication is not None:
                data["published_cells"] = publication
        elif provisional:
            result["status"] = "provisional"
        else:
            result["matched_rows"] = matched
    except (CollatorError, csv.Error, OSError, UnicodeError, ValueError, re.error) as err:
        result["problems"] = [str(err) if isinstance(err, CollatorError) else "An original or its declared mapping could not be read."]
    return result
