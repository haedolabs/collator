"""Read-only comparison of an edited statement workbook with the current ledger."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.etree import ElementTree as ET
import zipfile

from . import CollatorError, category_rules, item_matching, relations, statement_ledger, totals, transfer_matching
from .rules import assistant_mode
from .workspace import open_workspace
from extractors.xlsx import (
    CELL, NS, ROW_NUMBER, _Budget, _col, _flat, _sheets, _text,
    check_archive, decode_cell, read_xml, string_entries,
)
from outputs.xlsx import excel_day


SCHEMA = "factualfilings.workbook-sync/0.1"
MANIFEST_SCHEMA = "factualfilings.statement-workbook/0.1"
CATEGORY_EDITABLE = {"category_1", "category_2", "category_3"}
CUSTOM_EDITABLE = {f"custom_{number}" for number in range(1, 10)}
EDITABLE = CATEGORY_EDITABLE | CUSTOM_EDITABLE | {"stories", "verdict"}
AMOUNT_KEYS = {
    "amount", "statement_amount", "base.official_rate", "base.calculated_amount",
    "base.statement_rate", "base.statement_amount", "base.rate_delta",
}
PROTECTED = AMOUNT_KEYS | set(statement_ledger.ROW_FIELDS) | {
    "id", "date", "account", "currency", "account_period", "source", "file_name", "place", "page",
    "sequence", "table", "match", "statement_sign", "check_number", "transfer_pair", "transfer_state",
    "transfer_account", "transfer_entity", "base.currency", "base.state",
}
SCIENTIFIC_DECIMAL = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)[eE][+-]?\d{1,4}$", re.ASCII)


class SyncError(CollatorError):
    pass


def _load_manifest(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SyncError("The workbook manifest must be readable JSON.") from error
    if (not isinstance(value, dict) or value.get("schema") != MANIFEST_SCHEMA
            or not isinstance(value.get("sheets"), list) or not value["sheets"]):
        raise SyncError("The manifest must use " + MANIFEST_SCHEMA + " and name its sheets.")
    if not isinstance(value.get("request"), dict) or not isinstance(value.get("record_head"), dict):
        raise SyncError("The manifest needs the ledger request and record_head so the current ledger can be reproduced.")
    sheets, names = [], set()
    for raw in value["sheets"]:
        if not isinstance(raw, dict) or set(raw) - {"name", "row_id", "columns"}:
            raise SyncError("Each manifest sheet needs name, row_id, and columns only.")
        name, row_id, columns = raw.get("name"), raw.get("row_id"), raw.get("columns")
        if (not isinstance(name, str) or not name or not isinstance(row_id, str) or not row_id or row_id == "sheet"
                or not isinstance(columns, list)):
            raise SyncError("A manifest sheet needs a name and a row-ID header.")
        if name.casefold() in names:
            raise SyncError("Manifest sheet names must be unique.")
        names.add(name.casefold())
        mapping = []
        headers, keys = set(), set()
        for column in columns:
            if not isinstance(column, dict) or set(column) != {"header", "key"}:
                raise SyncError("Each manifest column needs exactly header and key.")
            header, key = column["header"], column["key"]
            if (not isinstance(header, str) or not header or header in headers or header == "sheet"
                    or not isinstance(key, str) or key not in EDITABLE | PROTECTED or key in keys
                    or (header == row_id and key != "id")):
                raise SyncError("Manifest columns need distinct headers and supported field keys.")
            headers.add(header)
            keys.add(key)
            mapping.append((header, key))
        sheets.append({"name": name, "row_id": row_id, "columns": mapping})
    return value, sheets


def _location(sheet, unit, header):
    return f"{sheet}!row:{unit}/col:{header}"


def _parse_sheet(book, name, part, spec, shared, budget, start_unit):
    root = read_xml(book, part, budget)
    sheet_datas = root.findall("m:sheetData", NS)
    if len(sheet_datas) != 1:
        raise SyncError(name + ": the edited workbook must contain exactly one sheetData section.")
    sheet_data = sheet_datas[0]
    direct_rows = sheet_data.findall("m:row", NS)
    all_rows = list(root.iter("{%s}row" % NS["m"]))
    if len(sheet_data) != len(direct_rows) or len(all_rows) != len(direct_rows) or any(
        a is not b for a, b in zip(all_rows, direct_rows)
    ):
        raise SyncError(name + ": the edited workbook contains rows outside sheetData.")
    if not direct_rows or direct_rows[0].get("r") != "1":
        raise SyncError(name + ": the header row is missing.")

    parsed_rows = {}
    seen_rows = set()
    max_col = -1
    inspected_cells = 0
    for row in direct_rows:
        raw_r = row.get("r", "")
        if not ROW_NUMBER.fullmatch(raw_r):
            raise SyncError(name + ": the edited workbook contains an invalid or repeated row number.")
        row_num = int(raw_r)
        if row_num in seen_rows:
            raise SyncError(name + ": the edited workbook contains an invalid or repeated row number.")
        seen_rows.add(row_num)
        seen_cols = set()
        row_cells = {}
        for cell in row.findall("m:c", NS):
            inspected_cells += 1
            address = cell.get("r", "")
            matched = CELL.fullmatch(address)
            if not matched or int(matched[2]) != row_num:
                raise SyncError(name + ": the edited workbook contains an invalid or repeated cell address.")
            col_idx = _col(matched[1])
            if col_idx in seen_cols:
                raise SyncError(name + ": the edited workbook contains an invalid or repeated cell address.")
            seen_cols.add(col_idx)
            if cell.find("m:f", NS) is not None:
                raise SyncError(name + "!" + address + ": formulas cannot be reviewed.")
            if cell.get("t") == "e":
                raise SyncError(name + "!" + address + ": error cells cannot be reviewed.")
            try:
                raw_value, _ = decode_cell(cell, shared)
            except ValueError as error:
                raise SyncError(name + "!" + address + ": " + str(error)) from error
            flat_value = _flat(raw_value)
            if col_idx > max_col:
                max_col = col_idx
            row_cells[col_idx] = flat_value
        parsed_rows[row_num] = row_cells

    if root.find(".//m:f", NS) is not None:
        raise SyncError(name + ": formulas cannot be reviewed.")
    all_cells = sum(1 for _ in root.iter("{%s}c" % NS["m"]))
    if inspected_cells != all_cells:
        raise SyncError(name + ": the edited workbook contains cells outside sheetData rows.")

    header_row = parsed_rows.get(1)
    if header_row is None:
        raise SyncError(name + ": the header row is missing.")
    headers = set()
    header_by_col = {}
    for col_idx in sorted(header_row):
        header = header_row[col_idx].strip()
        if not header:
            continue
        if header in headers or header == "sheet":
            raise SyncError(name + ": a header is repeated or reserved.")
        headers.add(header)
        header_by_col[col_idx] = header
    for col_idx in range(max_col + 1):
        if col_idx not in header_by_col and f"column {col_idx + 1}" in headers:
            raise SyncError(name + ": a blank header collides with column " + str(col_idx + 1) + ".")
    required = {spec["row_id"], *(header for header, _ in spec["columns"])}
    missing = required - headers
    if missing:
        raise SyncError(name + "!row:1/col:" + sorted(missing)[0] + ": a required header is missing.")

    out = {}
    unit = start_unit
    for row_num in sorted(parsed_rows):
        if row_num == 1:
            continue
        raw_cells = parsed_rows[row_num]
        if not any(val.strip() for val in raw_cells.values()):
            continue
        unit += 1
        cells = {
            header_by_col[col_idx]: val
            for col_idx, val in raw_cells.items()
            if col_idx in header_by_col and val.strip()
        }
        if spec["row_id"] not in cells:
            raise SyncError(_location(name, unit, spec["row_id"]) + ": the row ID is missing.")
        rid = cells[spec["row_id"]].strip()
        if not rid:
            raise SyncError(_location(name, unit, spec["row_id"]) + ": the row ID is empty.")
        key = (name, rid)
        if key in out:
            raise SyncError(_location(name, unit, spec["row_id"]) + ": the row ID is repeated.")
        out[key] = {"sheet": name, "row": rid, "cells": cells, "unit": unit}
    return out, unit


def _rows(path, sheets):
    expected = {sheet["name"]: sheet for sheet in sheets}
    out = {}
    try:
        with zipfile.ZipFile(path) as book:
            check_archive(book)
            budget = _Budget()
            archive_names = set(book.namelist())
            entries = _sheets(book, budget)
            if (len(entries) != len(expected)
                    or {name for name, _ in entries} != expected.keys()
                    or len({part for _, part in entries}) != len(entries)):
                raise SyncError("The edited workbook does not have the manifest's sheets.")
            workbook_xml = read_xml(book, "xl/workbook.xml", budget)
            settings = workbook_xml.find("m:workbookPr", NS)
            if settings is not None and settings.get("date1904") in ("1", "true"):
                raise SyncError("The edited workbook must use the Excel 1900 date system.")
            shared = [_text(cell) for cell in string_entries(book, budget)]
            unit = 0
            for name, part in entries:
                if part not in archive_names:
                    raise SyncError("The edited workbook is missing sheet " + name + ".")
                sheet_rows_map, unit = _parse_sheet(book, name, part, expected[name], shared, budget, unit)
                out.update(sheet_rows_map)
    except SyncError:
        raise
    except (OSError, ValueError, KeyError, ET.ParseError, zipfile.BadZipFile) as error:
        raise SyncError(f"The edited workbook could not be read as XLSX: {error}") from error
    return out


def _protected(current, key):
    if key.startswith("base."):
        return (current.get("base") or {}).get(key[5:])
    return current.get(key)


def _numeric(value):
    parsed = totals.amount(value)
    if parsed is not None:
        return parsed
    if isinstance(value, str):
        text = value.strip()
        if SCIENTIFIC_DECIMAL.fullmatch(text):
            try:
                decimal_value = Decimal(text)
            except InvalidOperation:
                return None
            if decimal_value.is_finite():
                return decimal_value
    return None


def _different(current, supplied, key):
    text = supplied.strip()
    if key in AMOUNT_KEYS:
        if not text:
            return current is not None and str(current).strip() != ""
        right = _numeric(text)
        left = _numeric(current)
        return right is None or left is None or left != right
    if key == "date" and current and text.isascii() and text.isdecimal():
        return current < "1900-01-01" or int(text) != excel_day(current)
    return ("" if current is None else _flat(str(current)).strip()) != text


def _category(value, allowed):
    text = value.strip()
    if not text:
        return None, None
    main, separator, sub = text.partition(":")
    pair = (main.strip(), sub.strip() if separator else None)
    if not pair[0] or pair not in allowed:
        raise ValueError("category is outside the declared taxonomy")
    return pair


def _stories(value, declarations):
    labels = set()
    for raw in value.split("|"):
        raw = raw.strip()
        if raw:
            name = raw.removeprefix("label:").strip()
            if not name:
                raise ValueError("story label needs a name")
            labels.add(relations.label(name))
    if any(label not in declarations for label in labels):
        raise ValueError("story label is not declared")
    return labels


def _pending_relationships(row):
    pending = []
    if row.get("transfer_state") == "to_approve":
        if row.get("transfer_pair"):
            pending.append(row["transfer_pair"])
        for rival in row.get("transfer_rivals") or []:
            if rival and rival not in pending:
                pending.append(rival)
    for item in row.get("items") or []:
        if item.get("match") == "to_approve":
            rel_id = item.get("relation")
            if rel_id and rel_id not in pending:
                pending.append(rel_id)
    return pending


def sync(ws, supplied_request) -> dict:
    """Return reviewable changes only; no workbook, table, relationship, or log is written."""
    if not isinstance(supplied_request, dict) or set(supplied_request) != {"workbook", "manifest"}:
        raise SyncError("Name exactly one edited workbook and its export manifest.")
    if assistant_mode():
        raise SyncError("Only the person can compare an edited statement workbook.")
    for key in ("workbook", "manifest"):
        if not isinstance(supplied_request[key], str) or not supplied_request[key].strip():
            raise SyncError("The workbook and manifest paths must be nonempty text.")
    manifest, sheets = _load_manifest(supplied_request["manifest"])
    with ws.reading():
        ws = open_workspace(ws.root)
        ledger = statement_ledger.ledger(ws, manifest["request"])
        current_head = ledger["provenance"]["record_head"]
        if current_head != manifest["record_head"]:
            raise SyncError("The record changed since this workbook was saved. Export a fresh workbook before reviewing edits.")
        edited = _rows(supplied_request["workbook"], sheets)
        current = {row["id"]: row for row in ledger["rows"]}
        if manifest.get("complete") is True and any(
            {rid for sheet, rid in edited if sheet == spec["name"]} != current.keys() for spec in sheets
        ):
            raise SyncError("The edited workbook does not contain exactly the exported transaction rows.")
        scope = {key: manifest["request"][key] for key in ("boundary", "for_export") if key in manifest["request"]}
        taxonomy_data = category_rules._data(ws, "category_taxonomy", **scope)
        category_assignments_data = category_rules._data(ws, "category_assignments", **scope)
        category_withheld = bool(
            taxonomy_data["coverage"]["withheld"] or category_assignments_data["coverage"]["withheld"]
        )
        category_pairs = category_rules._pairs(taxonomy_data["rows"])
        custom_vocab_data = category_rules._data(ws, "custom_field_values", **scope)
        custom_values_data = category_rules._data(ws, "custom_values", **scope)
        custom_withheld = bool(
            custom_vocab_data["coverage"]["withheld"] or custom_values_data["coverage"]["withheld"]
        )
        custom_allowed = defaultdict(set)
        for row in custom_vocab_data["rows"]:
            slot = category_rules._clean(row["fields"].get("slot"))
            value = category_rules._clean(row["fields"].get("value"))
            if slot in category_rules.CUSTOM_SLOTS and value is not None:
                custom_allowed[slot].add(value)
        transfer_endpoints = {}
        confirmed_endpoints = {}
        for pair_id, src, dst, state in transfer_matching.pair_links(ws):
            if state == "live":
                confirmed_endpoints[src] = pair_id
                confirmed_endpoints[dst] = pair_id
            else:
                transfer_endpoints[pair_id] = (src, dst)
        item_endpoints = {}
        confirmed_items = {}
        confirmed_check_txns = {}
        item_is_check = {}
        for rel_id, src_item, dst_txn, state in item_matching.item_links(ws):
            if src_item not in item_is_check:
                stored = item_matching._stored_item(ws, src_item, respect_ai=False)
                item_is_check[src_item] = bool(stored and stored["type"] == "check")
            if state == "live":
                confirmed_items[src_item] = rel_id
                if item_is_check[src_item]:
                    confirmed_check_txns[dst_txn] = rel_id
            else:
                item_endpoints[rel_id] = (src_item, dst_txn)
        story_declarations = {story["story"]: story for story in ledger.get("stories") or []}
        story_labels = {story["label"] for story in ledger.get("stories") or []}
        category_changes, custom_changes, verdicts = [], [], []
        story_add, story_remove = [], []
        desired_categories, desired_custom, desired_stories = {}, {}, {}
        decisions = {}
        approved_endpoints = {}
        approved_items = {}
        approved_check_txns = {}
        for spec in sheets:
            for (sheet, rid), edited_row in edited.items():
                if sheet != spec["name"]:
                    continue
                if rid not in current:
                    raise SyncError(sheet + ": unknown row ID " + rid + ".")
                row = current[rid]
                cells = edited_row["cells"]
                for header, key in spec["columns"]:
                    if key in EDITABLE:
                        continue
                    supplied = cells.get(header, "")
                    if _different(_protected(row, key), supplied, key):
                        raise SyncError(_location(sheet, edited_row["unit"], header) + ": a protected value changed.")
                for header, key in spec["columns"]:
                    supplied = cells.get(header, "")
                    location = _location(sheet, edited_row["unit"], header)
                    try:
                        if key in CATEGORY_EDITABLE:
                            if category_withheld:
                                if supplied.strip():
                                    raise ValueError("category taxonomy is withheld; category values cannot be verified")
                                main, sub = None, None
                            else:
                                main, sub = _category(supplied, category_pairs)
                            desired_key = (rid, key)
                            if desired_key in desired_categories:
                                if desired_categories[desired_key] != (main, sub):
                                    raise ValueError("conflicting category values across sheets")
                            else:
                                desired_categories[desired_key] = (main, sub)
                                old = (row.get("categories") or {}).get(key) or {}
                                if (old.get("main"), old.get("sub")) != (main, sub):
                                    if category_withheld:
                                        raise ValueError("category taxonomy is withheld; category changes cannot be verified")
                                    category_changes.append({"row": rid, "slot": key, "main": main, "sub": sub, "basis": "person"})
                        elif key in CUSTOM_EDITABLE:
                            slot = key[len("custom_"):]
                            value = supplied.strip() or None
                            if value is not None:
                                if custom_withheld:
                                    raise ValueError("custom field vocabulary is withheld; custom values cannot be verified")
                                if slot in custom_allowed and value not in custom_allowed[slot]:
                                    raise ValueError("custom value is outside the declared vocabulary")
                            desired_key = (rid, slot)
                            if desired_key in desired_custom:
                                if desired_custom[desired_key] != value:
                                    raise ValueError("conflicting custom values across sheets")
                            else:
                                desired_custom[desired_key] = value
                                old = (row.get("custom") or {}).get(slot) or {}
                                if old.get("value") != value:
                                    if custom_withheld:
                                        raise ValueError("custom field vocabulary is withheld; custom changes cannot be verified")
                                    custom_changes.append({"row": rid, "slot": slot, "value": value, "basis": "person"})
                        elif key == "stories":
                            desired = _stories(supplied, story_labels)
                            if rid in desired_stories:
                                if desired_stories[rid] != desired:
                                    raise ValueError("conflicting story labels across sheets")
                            else:
                                desired_stories[rid] = desired
                                old = {story_declarations[story["story"]]["label"] for story in row.get("stories") or []}
                                for story in sorted(desired - old):
                                    story_add.append({"row": rid, "label": story})
                                for story in sorted(old - desired):
                                    story_remove.append({"row": rid, "label": story})
                        elif key == "verdict":
                            verdict = supplied.strip().casefold()
                            if verdict not in ("", "yes", "no"):
                                raise ValueError("verdict must be yes, no, or empty")
                            pending = _pending_relationships(row)
                            if verdict:
                                if not pending:
                                    raise ValueError("no pending relationship accepts a verdict")
                                if len(pending) > 1:
                                    raise ValueError("multiple pending relationships touch this row")
                                pair = pending[0]
                                if pair in decisions and decisions[pair] != verdict:
                                    raise ValueError("conflicting verdicts for the same relationship")
                                if verdict == "yes" and pair in transfer_endpoints:
                                    for endpoint in transfer_endpoints[pair]:
                                        owner = approved_endpoints.get(endpoint) or confirmed_endpoints.get(endpoint)
                                        if owner is not None and owner != pair:
                                            raise ValueError("conflicting transfer approvals claim the same transaction")
                                if verdict == "yes" and pair in item_endpoints:
                                    src_item, dst_txn = item_endpoints[pair]
                                    owner = approved_items.get(src_item) or confirmed_items.get(src_item)
                                    if owner is not None and owner != pair:
                                        raise ValueError("conflicting item approvals claim the same item")
                                    if item_is_check.get(src_item):
                                        txn_owner = approved_check_txns.get(dst_txn) or confirmed_check_txns.get(dst_txn)
                                        if txn_owner is not None and txn_owner != pair:
                                            raise ValueError("conflicting check approvals claim the same transaction")
                                if pair not in decisions:
                                    decisions[pair] = verdict
                                    verdicts.append({"relationship": pair, "verdict": verdict})
                                    if verdict == "yes" and pair in transfer_endpoints:
                                        for endpoint in transfer_endpoints[pair]:
                                            approved_endpoints[endpoint] = pair
                                    if verdict == "yes" and pair in item_endpoints:
                                        src_item, dst_txn = item_endpoints[pair]
                                        approved_items[src_item] = pair
                                        if item_is_check.get(src_item):
                                            approved_check_txns[dst_txn] = pair
                    except (ValueError, relations.RelationError) as error:
                        raise SyncError(location + ": " + str(error)) from error
        return {
            "schema": SCHEMA,
            "request": {"workbook": supplied_request["workbook"], "manifest": supplied_request["manifest"]},
            "category_assignments": category_changes,
            "custom_values": custom_changes,
            "story_labels": {"add": story_add, "remove": story_remove},
            "verdicts": verdicts,
            "record_head": {
                "changed": current_head != manifest["record_head"],
                "manifest": manifest["record_head"], "current": current_head,
            },
            "written": False,
        }
