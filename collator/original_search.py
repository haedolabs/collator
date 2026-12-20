"""Locate dated values in registered originals before comparing them to a report.

These are candidate places, not a declaration of source authority, account identity, or
period coverage. The independent inventory and its controls make those determinations.
"""
from __future__ import annotations

import calendar
import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from . import CollatorError, owned, package_reports as reports, sources, tables, textfmt
from .locators import parse


_MONTHS = {word.casefold(): m for m in range(1, 13) for word in (calendar.month_abbr[m], calendar.month_name[m])}
_MONTH = "(?:" + "|".join(_MONTHS) + r")\.?"
_WRITTEN = re.compile(rf"({_MONTH})\s+(\d{{1,2}})(?:,?\s+(\d{{4}}))?", re.I)
_DAY = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/(?:\d{4}|\d{2}))?|" + _WRITTEN.pattern + r")(?=\s|$)", re.I)
_SIGN = r"[+\-−–]"
_NUM = r"(?:[0-9][0-9,.]*|\.[0-9]+)"
_VALUE = re.compile(
    rf"(?<![\w/.,$+\-−–(])"
    rf"(?:\$[ \t]*\([ \t]*{_NUM}[ \t]*\)"
    rf"|\([ \t]*(?:\$[ \t]*)?{_NUM}[ \t]*\)"
    rf"|\$[ \t]*{_SIGN}[ \t]*{_NUM}"
    rf"|{_SIGN}[ \t]*(?:\$[ \t]*)?{_NUM}"
    rf"|(?:\$[ \t]*)?{_NUM}[\-−–]?)"
    rf"(?![\w/.,$+\-−–)])"
)
_EXAMPLES = 4


def _date_key(raw, style):
    """A short date stays yearless. The requested window cannot supply a missing printed year."""
    day = reports._day(raw, style)
    if day:
        return day
    named = _WRITTEN.fullmatch(raw.strip())
    if named:
        try:
            stamp = date(int(named[3] or 2000), _MONTHS[named[1].rstrip(".").casefold()], int(named[2])).isoformat()
        except ValueError:
            return None
        return stamp if named[3] else stamp[4:]
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2}))?", raw.strip())
    if not match or style not in ("mdy", "dmy"):
        return None
    first, second = map(int, match.groups()[:2])
    month, d = (first, second) if style == "mdy" else (second, first)
    try:
        suffix = date(2000, month, d).isoformat()[4:]
    except ValueError:
        return None
    return (match[3] or "") + suffix


def _date_keys(day):
    return (day, day[2:], day[4:])


def _in_window(day, since, until):
    if len(day) == 10:
        return (not since or since <= day) and (not until or day <= until)
    if not since or not until:
        return True
    # Only consider a short printed date if at least one day in the window could be meant.
    for year in range(int(since[:4]), int(until[:4]) + 1):
        full = f"{year:04}{day[-6:]}"
        if full.endswith(day) and since <= full <= until and reports._day(full):
            return True
    return False


def _printed_rows(meta, blocks, style):
    """A dated row and its trailing numeric cells, even when the reader wraps a row.

    Keep both dates when a row prints two. Never join pages or different readings.
    A trailing balance, a transaction date, and a receipt's order date are all only leads.
    """
    sid = meta["id"]
    ocr_pages = {str(n) for n in meta["coverage"].get("ocr_pages", ())}
    for block in blocks:
        if block.kind not in ("doc", "page"):
            continue
        native_rows, ocr_rows = [], []
        ocr = block.unit in ocr_pages or meta["coverage"].get("method") == "ocr"
        last_line = len(block.lines)
        start = textfmt.ocr_start(block.lines) if block.kind == "page" else None
        compare = not ocr and start is not None
        if compare:
            last_line = start
        pending = None
        for i, raw in enumerate(block.lines):
            line = raw.strip()
            if textfmt.is_ocr_mark(line) and block.kind == "page":
                pending, ocr = None, True
                last_line = len(block.lines)
                continue
            stamp = _DAY.match(line)
            if stamp:
                days = [_date_key(stamp["date"], style)]
                line = line[stamp.end():].strip()
                second = _DAY.match(line)
                if second:
                    days.append(_date_key(second["date"], style))
                    line = line[second.end():].strip()
                pending = (tuple(dict.fromkeys(days)), i) if all(days) else None
            if not pending:
                continue
            days, start = pending
            if not line or i - start > 3:
                if not stamp or i - start > 3:
                    pending = None
                continue
            cells = list(_VALUE.finditer(line))
            if not cells or line[cells[-1].end():].strip():
                continue
            if compare:
                printed = " ".join(" ".join(block.lines[start:i + 1]).casefold().split())
            end = len(line)
            for cell in reversed(cells):
                if line[cell.end():end].strip():
                    break
                number = reports._amount(cell[0])
                if number is not None:
                    for day in days:
                        hit = Hit(str(textfmt.line_locator(sid, block, i)), number, "ocr" if ocr else "text",
                                  {}, len(days) > 1, last_line)
                        if compare:
                            (ocr_rows if ocr else native_rows).append(((printed, day, number), hit))
                        else:
                            yield day, hit
                end = cell.start()
            pending = None
        # Intake may have retained two readings of the very same PDF page. Compare the
        # complete sequence (including description, sign, order, and multiplicity), never
        # deduplicate transactions by date and magnitude. A different OCR reading stays visible.
        if native_rows and [key for key, _ in native_rows] == [key for key, _ in ocr_rows]:
            for (_, native), (_, supplement) in zip(native_rows, ocr_rows):
                native.same_page_ocr_at = supplement.at
            ocr_rows = []
        for (_, day, _), hit in native_rows + ocr_rows:
            yield day, hit


@dataclass
class Hit:
    at: str
    value: Decimal
    reading: str
    fields: dict
    ambiguous_date: bool = False
    last_line: int = 0
    same_page_ocr_at: str = ""


def _columns(header, definition):
    """Select physical headers by the installed package's fields, never by a ledger value."""
    names = [c.strip().casefold().replace("_", " ") for c in header]
    if not all(names) or len(names) != len(set(names)):
        return None, "ambiguous_headers"
    if set(names) & {n.replace("_", " ") for n in (*tables.SOURCE_NAMES, *tables.LOCATOR_NAMES)}:
        return None, "table_with_its_own_sources"
    fields = definition["fields"]
    columns = {}
    for key in fields:
        aliases = {n.strip().casefold().replace("_", " ") for n in (key, *fields[key].get("aliases", ()))}
        found = [c for c, n in zip(header, names) if n in aliases]
        if len(found) == 1:
            columns[key] = found[0]
    return columns, None


def _unmapped_row(raw, cols, date_key, measure, style):
    """Unrecognized headers: retain only dated numeric cells written as amounts, as leads."""
    days = {_date_key(value, style) for col, value in raw.items() if date_key not in cols or col == cols[date_key]} - {None}
    measures = {cols[k] for k in measure.values() if k in cols}
    for col, raw_value in raw.items():
        if measures and col not in measures:
            continue
        if not measures and not re.search(r"\$|\.\d{2,}(?!\d)", raw_value):
            continue
        value = reports._amount(raw_value)
        if value is not None:
            for day in days:
                yield day, value, col, len(days) > 1


def _table(ws, meta, definition, spec, boundaries, accept):
    from .reconciliation import _csv_entries, _file

    sid = meta["id"]
    _, path = _file(ws, sid, boundaries, primary=True)
    entries = _csv_entries(path, sid)
    columns, bad, fallback, found = None, False, False, False
    date_key = definition["date"]
    style = definition["fields"][date_key].get("format", "iso")
    try:
        for at, raw in entries:
            if columns is None:
                columns, reason = _columns(raw, definition)
                if reason:
                    return reason
                fallback = date_key not in columns or not columns.keys() & spec["sum"].values()
            fields = {k: raw[c] for k, c in columns.items()}
            if fallback:
                for day, value, c, ambiguous in _unmapped_row(raw, columns, date_key, spec["sum"], style):
                    accept(day, Hit(at + "/col:" + c, value, "unmapped_table_cell", {}, ambiguous))
                    found = True
                continue
            day = _date_key(fields[date_key], style)
            try:
                if not day or any(fields.get(k, "").strip() and reports._amount(fields[k]) is None for k in spec["sum"].values()):
                    raise ValueError
                value = reports._measure(fields, spec["sum"])
            except ValueError:
                bad = True
                continue
            nonempty = [columns[k] for k in spec["sum"].values() if fields.get(k, "").strip()]
            col = nonempty[0] if len(nonempty) == 1 else None
            accept(day, Hit(at + "/col:" + col if col else at, value, "table",
                            {k: v for k, v in fields.items() if v.strip() and k != date_key and k not in spec["sum"].values()}))
    finally:
        entries.close()
    if columns is None:
        return "empty_table"
    if fallback:
        return "unmapped_dated_cells" if found else "date_or_measure_header_unrecognized"
    return "some_rows_unreadable" if bad else "read"


def _nominated(ws, since, until, cited):
    """Use intake's full-text index to avoid reopening every document for a monthly report.

    Include unindexed sources and cited files regardless; the caller applies fences before
    opening any reading. CSV headers, unlike free text, can be checked directly.
    """
    if not since or not until:
        return None
    first, last = date.fromisoformat(since), date.fromisoformat(until)
    if (last - first).days >= 334:
        return None
    months = {1 + (first.month - 1 + i) % 12 for i in range((last.year - first.year) * 12 + last.month - first.month + 1)}
    tokens = {s for m in months for s in (str(m), f"{m:02}", calendar.month_abbr[m], calendar.month_name[m])}
    query = "body : (" + " OR ".join('"' + word + '"' for word in sorted(tokens)) + ")"
    with owned._connection(ws) as con:
        hits = {sid for sid, in con.execute("select distinct source_id from units where units match ?", (query,))}
    return hits | cited


def _at_reference(ref, hit):
    """Distinguish a matching pinpoint from a recovered line and a contradictory address."""
    if ref.get("unchecked_quote") or ref["status"] in ("invalid-place", "untranslated-pinpoint"):
        return "conflict"
    if not ref.get("at") or ref["status"] == "source-only":
        return "unconfirmed"
    loc, actual = parse(ref["at"]), parse(hit.at)
    if loc.source_id != actual.source_id:
        return "different_source"
    if loc.kind == "lines" and actual.kind == "page":
        return "unconfirmed"
    if loc.kind != actual.kind or loc.unit != actual.unit:
        return "conflict"
    if loc.kind == "row":
        return "at_citation" if not loc.col or loc.col == actual.col else "conflict"
    if loc.kind not in ("page", "lines"):
        return "unconfirmed"
    if hit.same_page_ocr_at and loc.line_start and loc.line_start > hit.last_line:
        extra = parse(hit.same_page_ocr_at)
        if loc.line_start <= extra.line_start <= (loc.line_end or loc.line_start):
            return "unconfirmed"
    if loc.line_start and not loc.line_start <= actual.line_start <= (loc.line_end or loc.line_start):
        return "conflict"
    if loc.line_end and loc.line_end > hit.last_line:
        return "unconfirmed"
    return "at_citation"


def _index(ws, definition, spec, since, until, boundaries, cited, compiled, register=None):
    date_key = definition["date"]
    style = definition["fields"][date_key].get("format", "iso")
    nominated = _nominated(ws, since, until, cited)
    by_key, documents, read_counts = defaultdict(dict), {}, Counter()
    keyed_places = defaultdict(list)
    competing_editions = defaultdict(set)
    unique = definition.get("unique_by", ())
    by_source_day = set()
    in_window = {}
    catalog = sources.list_sources(ws)
    for meta in catalog:
        if meta["id"] in cited and (any(ws.profile.keeps_out(meta["fences"], b) for b in (*boundaries, "evidence"))
                                    or boundaries and meta.get("table")):
            raise CollatorError("An input is withheld; no source comparison is available.")
    for meta in catalog:
        sid = meta["id"]
        kind = meta["type"]
        if sid in compiled or meta.get("derived_from") or meta.get("superseded_by") or kind not in ("pdf", "text", "csv"):
            continue
        if any(ws.profile.keeps_out(meta["fences"], b) for b in (*boundaries, "evidence")) or (boundaries and meta.get("table")):
            continue
        if sources.is_transcription(meta):
            continue
        record = register.documents.get(sid, {}) if register else {}
        state = record.get("status", "source_document")
        # CSVs which cite other files already have a physical-header check in _table.
        check_working_header = state == "working_document" and kind == "csv" and record.get("has_source_column")
        check_edition_key = state == "possible_copy_or_revision" and kind == "csv" and bool(unique)
        if state != "source_document" and not (check_working_header or check_edition_key):
            if sid in cited:
                documents[sid] = state
            read_counts[state] += 1
            continue
        if (kind != "csv" and nominated is not None and sid not in nominated
                and not ws.profile.keeps_out(meta["fences"], "index") and not meta.get("table")
                and meta["coverage"]["status"] in ("read", "partial")):
            continue
        local = defaultdict(list)
        local_keys = []

        def accept(day, hit):
            key = reports._values(hit.fields, unique)
            if hit.reading == "table" and key and all(key):
                local_keys.append((key, day, hit))
            if check_edition_key:
                return  # This file may explain an unresolved identity, but it cannot supply a posting.
            if day not in in_window:
                in_window[day] = _in_window(day, since, until)
            if in_window[day]:
                local[day, hit.value.copy_abs()].append(hit)

        try:
            if kind == "csv":
                status = _table(ws, meta, definition, spec, boundaries, accept)
                if check_working_header:
                    local.clear()
                    local_keys.clear()
                    status = "table_with_its_own_sources"
            else:
                twin = sources.twin_file(ws, meta)
                if twin is None or twin.is_symlink() or meta["coverage"]["status"] not in ("read", "partial"):
                    status = "reading_unavailable"
                else:
                    _, _, blocks = sources.read_twin(ws, meta)
                    for day, hit in _printed_rows(meta, blocks, style):
                        accept(day, hit)
                    status = "partial_reading" if meta["coverage"]["status"] == "partial" else "read"
        except (CollatorError, OSError, UnicodeError, ValueError, csv.Error):
            local.clear()
            local_keys.clear()
            status = "reading_unavailable"
        for key, day, hit in local_keys:
            if check_edition_key:
                if status == "read":
                    competing_editions[key].add(sid)
            else:
                keyed_places[key].append((day, sid, hit, status))
        if check_edition_key:
            status = state
        read_counts[status] += 1
        if sid in cited or local:
            documents[sid] = status
        for key, places in local.items():
            by_source_day.add((sid, key[0]))
            by_key[key][sid] = places
    return by_key, by_source_day, documents, read_counts, keyed_places, competing_editions


def _example(day, hit, fields, value):
    def norm(text):
        return " ".join(text.casefold().split())
    common = [k for k in hit.fields if (fields.get(k) or "").strip()]
    return {"at": hit.at, "reading": hit.reading, **({"same_page_ocr_at": hit.same_page_ocr_at} if hit.same_page_ocr_at else {}),
            "full_date": len(day) == 10, "multiple_dates": hit.ambiguous_date,
            "signed_values_agree": value == hit.value,
            "agreeing_fields": [k for k in common if norm(fields[k]) == norm(hit.fields[k])],
            "conflicting_fields": [k for k in common if norm(fields[k]) != norm(hit.fields[k])]}


def corroborating_tables(ws, rows, register, definition, spec, excluded, boundaries):
    """Read cited originals outside the coverage inventory only for their independently printed entry keys."""
    unique = definition.get("unique_by")
    wanted = defaultdict(set)
    if unique:
        for row in rows:
            key = reports._values(row["fields"], unique)
            if all(key):
                for ref in row.get("references", ()):
                    if len(ref["sources"]) == 1:
                        sid = ref["sources"][0]
                        doc = register.documents.get(sid, {})
                        if sid not in excluded and doc.get("status") == "source_document" and doc["format"] == "csv":
                            wanted[sid].add(key)
    found = {}
    for sid, keys in wanted.items():
        entries = defaultdict(list)

        def accept(day, hit):
            key = reports._values(hit.fields, unique)
            if hit.reading == "table" and key in keys:
                entries[key].append((day, hit))

        try:
            if _table(ws, sources.load_meta(ws, sid), definition, spec, boundaries, accept) == "read":
                found[sid] = entries
        except (CollatorError, OSError, UnicodeError, ValueError, csv.Error):
            continue
    return found


def corroborated_references(refs, key, day, value, fields, tables_by_source):
    """Keep every unproved or contradictory citation for the primary-input check; never add a contribution."""
    primary, places = [], set()
    observed = defaultdict(set)
    for ref in refs:
        sid = ref["sources"][0] if len(ref["sources"]) == 1 else None
        matches = tables_by_source.get(sid, {}).get(key, ())
        if len(matches) != 1:
            primary.append(ref)
            continue
        stamp, hit = matches[0]
        example = _example(stamp, hit, fields, value)
        if (not ref.get("at") or stamp != day or not example["signed_values_agree"] or example["conflicting_fields"]
                or _at_reference(ref, hit) not in ("at_citation", "unconfirmed")):
            primary.append(ref)
            continue
        for k, v in hit.fields.items():
            observed[k].add(" ".join(v.casefold().split()))
        places.add(hit.at)
    if any(len(values) > 1 for values in observed.values()):
        return refs, []
    return primary, sorted(places)


def _locate(note, day, value, fields, index, used, unique):
    by_key, by_source_day, documents, _, keyed_places, competing_editions = index
    refs = note["references"]
    row_sources = {sid for ref in refs for sid in ref["sources"]}
    keys = [(k, value.copy_abs()) for k in _date_keys(day)]
    matches = [(key, sid, hits) for key in keys for sid, hits in by_key.get(key, {}).items()]
    within = [hit for hit in matches if hit[1] in row_sources]
    chosen = within or matches
    note["cited_candidates"] = sum(len(hits) for _, _, hits in within)
    note["other_candidates"] = sum(len(hits) for _, sid, hits in matches if sid not in row_sources)
    key = reports._values(fields, unique)
    if key in competing_editions:
        note["competing_editions"] = sorted(competing_editions[key])
        return "original_identity_has_competing_editions"
    identified = keyed_places.get(key, ()) if key and all(key) else ()
    if identified:
        note["identity_candidates"] = sorted(h.at for _, _, h, _ in identified)
        sources_with_key = {s for _, s, _, _ in identified}
        if len(identified) != len(sources_with_key):
            return "original_identity_reused_within_one_source"
        observed = defaultdict(set)
        for d, sid, hit, status in identified:
            for k, v in hit.fields.items():
                observed[k].add(v.strip().casefold())
            if d != day or hit.value != value or status != "read" or _example(d, hit, fields, value)["conflicting_fields"]:
                return "original_identity_has_conflicting_or_incomplete_fields"
        if any(len(values) > 1 for values in observed.values()):
            return "original_identity_has_conflicting_or_incomplete_fields"
        if any(len(ref["sources"]) != 1 or ref["sources"][0] not in sources_with_key for ref in refs):
            return "declared_source_does_not_establish_original_identity"
        source_hits = {sid: hit for _, sid, hit, _ in identified}
        citations = [_at_reference(ref, source_hits[ref["sources"][0]]) for ref in refs]
        if "conflict" in citations:
            return "pinpoint_conflict"
        _, _, hit, _ = min(identified, key=lambda item: (item[1] not in row_sources, item[2].at))
        note.update(identity_fields=list(unique), corroborating_places=sorted(h.at for _, _, h, _ in identified),
                    unique_candidate=hit.at, places=[_example(day, hit, fields, value)])
        used.update(note["corroborating_places"])
        if len(identified) == 1 and citations and all(c == "at_citation" for c in citations):
            return "at_citation"
        return "original_entry_identified_by_declared_key"
    if not chosen:
        if any((sid, key[0]) in by_source_day for key in keys for sid in row_sources):
            return "date_found_without_amount"
        if not refs:
            return "no_citation_or_candidate"
        if any(len(ref["sources"]) != 1 for ref in refs):
            return "cited_source_unresolved"
        statuses = {documents.get(sid, "source_not_read_as_original") for sid in row_sources}
        if statuses == {"read"}:
            return "no_dated_amount_found"
        return statuses.pop() if len(statuses) == 1 else "multiple_source_readings"
    examples = []
    for key, sid, hits in chosen:
        used.update(hit.at for hit in hits)
        for hit in hits[:_EXAMPLES - len(examples)]:
            examples.append(_example(key[0], hit, fields, value))
    note["places"] = examples
    if len(chosen) != 1 or len(chosen[0][2]) != 1:
        return "several_possible_places"
    example, = examples
    note["unique_candidate"] = example["at"]
    if within:
        if len(refs) != 1 or len(refs[0]["sources"]) != 1:
            return "citation_not_unique"
        place = _at_reference(refs[0], chosen[0][2][0])
        if place == "conflict":
            return "pinpoint_conflict"
    if not example["signed_values_agree"]:
        return "sign_differs_at_candidate"
    if example["conflicting_fields"]:
        return "fields_differ_at_candidate"
    if not within:
        return "in_other_source"
    return "at_citation" if place == "at_citation" else "in_cited_source"


def discover(ws, data, definition, spec, since, until, boundaries, bindings, register=None):
    """Index original occurrences once, then join all visible report rows. No total is released."""
    date_key = definition["date"]
    style = definition["fields"][date_key].get("format", "iso")
    rows = [(r, reports._day(r["fields"].get(date_key), style)) for r in data["rows"]]
    rows = [(r, d) for r, d in rows if not d or _in_window(d, since, until)]
    cited = {sid for row, _ in rows for ref in row.get("references", ()) for sid in ref["sources"]}
    compiled = {b["source"] for b in bindings.values()}
    row_refs = {r["id"]: [register.reference(ref) if register else ref for ref in r.get("references", ())] for r, _ in rows}
    cited.update(s for refs in row_refs.values() for ref in refs for s in ref["sources"])
    index = _index(ws, definition, spec, since, until, boundaries, cited, compiled, register)
    by_key, _, documents, read_counts, _, _ = index
    results, counts, used = [], Counter(), set()
    claimants = defaultdict(list)
    for row, day in rows:
        fields = row["fields"]
        refs = row_refs[row["id"]]
        note = {"row": row["id"], "origin": row.get("origin"), "references": refs}
        mapping = bindings[row["table"]]["mapping"]
        if row.get("origin"):
            note["measured_cells"] = [row["origin"] + "/col:" + mapping[k] for k in spec["sum"].values()
                                      if k in mapping and (fields.get(k) or "").strip()]
            note["group_cells"] = {k: row["origin"] + "/col:" + mapping[k] for k in spec.get("group_by", ()) if k in mapping}
        try:
            value = reports._measure(fields, spec["sum"])
        except ValueError:
            value = None
        status = "invalid_date_or_measure"
        if day and value is not None:
            status = _locate(note, day, value, fields, index, used, definition.get("unique_by", ()))
        note["status"] = status
        if "unique_candidate" in note:
            for place in note.get("corroborating_places", (note["unique_candidate"],)):
                claimants[place].append(note)
        results.append(note)
    for claims in claimants.values():
        if len(claims) > 1:
            for note in claims:
                note["rows_at_candidate"] = len(claims)
                if note["status"] in ("at_citation", "in_cited_source", "in_other_source", "original_entry_identified_by_declared_key"):
                    note.update(citation_status=note["status"], status="place_claimed_by_several_rows")
    counts.update(note["status"] for note in results)
    all_places = {h.at for files in by_key.values() for hits in files.values() for h in hits}
    unmatched = all_places - used
    return {"status": "candidates", "rows": results, "row_counts": dict(sorted(counts.items())),
            "source_counts": dict(sorted(read_counts.items())), "documents": documents, "rows_examined": len(results),
            "candidate_places_in_window": len(all_places),
            "candidate_places_outside_selected_matches": len(unmatched), "unclaimed_places": sorted(unmatched)}
