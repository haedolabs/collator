"""Activity sections arranged from the register, ledger, and daily balances without new arithmetic."""
from __future__ import annotations

import copy
import hashlib
import json
from collections import defaultdict

from . import CollatorError, daily_balances, sources, statement_ledger
from .locators import parse
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.activity-report/0.1"
SECTION_ORDER = (
    "accounts", "activity_summary", "statements_summary", "statements_detail",
    "transfers", "date_gaps", "files", "stories",
)


class ActivityError(CollatorError):
    pass


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _identifier(section, value):
    return section + "/" + hashlib.sha256((section + "\x1f" + _canonical(value)).encode()).hexdigest()[:16]


def _row(section, native_id, cells, evidence_ids=()):
    return {"id": _identifier(section, native_id), "cells": copy.deepcopy(cells),
            "evidence": sorted({identifier for identifier in evidence_ids if identifier is not None})}


def _source_id(place):
    if not isinstance(place, str) or not place:
        return None
    try:
        return parse(place).source_id
    except (CollatorError, ValueError):
        return None


def _add_evidence(registry, place, file_name=None, page=None):
    if not isinstance(place, str) or not place:
        return None
    try:
        loc = parse(place)
    except (CollatorError, ValueError):
        return None
    source = loc.source_id
    resolved_page = int(loc.unit) if loc.kind == "page" else page
    key = (source, place)
    if key not in registry:
        registry[key] = {
            "id": "evidence-" + hashlib.sha256((source + "\x1f" + place).encode()).hexdigest()[:16],
            "source": source, "file_name": file_name,
            "page": resolved_page, "place": place,
        }
    else:
        if registry[key]["file_name"] is None and file_name is not None:
            registry[key]["file_name"] = file_name
        if registry[key]["page"] is None and resolved_page is not None:
            registry[key]["page"] = resolved_page
    return registry[key]["id"]


def _item_evidence(registry, item):
    file_name = item.get("file_name")
    return _add_evidence(registry, item.get("source_place"), file_name, item.get("page")) if file_name else None


def _visible_source_meta(ws, request, ledger, cashflow):
    boundaries = {value for value in (request.get("boundary"), "export" if request.get("for_export") else None) if value}
    if assistant_mode():
        boundaries.add("ai")
    cited = set()
    for group in cashflow.get("groups") or []:
        for row in group.get("rows") or []:
            sid = _source_id(row.get("origin"))
            if sid:
                cited.add(sid)
    for issue in cashflow.get("issues") or []:
        sid = _source_id(issue.get("origin"))
        if sid:
            cited.add(sid)
    for row in ledger.get("rows") or []:
        for item in row.get("items") or []:
            if item.get("file_name"):
                sid = _source_id(item.get("source_place"))
                if sid:
                    cited.add(sid)
    for item in ledger.get("unlinked_items") or []:
        if item.get("file_name"):
            sid = _source_id(item.get("source_place"))
            if sid:
                cited.add(sid)
    out = {}
    for sid in sorted(cited):
        try:
            meta = sources.load_meta(ws, sid)
        except (CollatorError, OSError, ValueError):
            continue
        if any(ws.profile.keeps_out(meta.get("fences", []), label) for label in boundaries):
            continue
        out[sid] = meta
    return out


def build(ledger, daily, *, source_meta=None) -> dict:
    """Arrange one ledger and its daily result; no amount is calculated here."""
    registry = {}
    sections = {name: [] for name in SECTION_ORDER}
    file_names = {}
    if source_meta:
        for sid, meta in source_meta.items():
            if meta and meta.get("original_name"):
                file_names[sid] = meta["original_name"]

    for row in ledger["accounts"]:
        sections["accounts"].append(_row("accounts", [row["account"], row["currency"]], row))
    periods_by_source = defaultdict(list)
    period_files = {}
    for period in ledger["periods"]:
        periods_by_source[period["source"]].append(period)
        period_files[period["account_period"]] = period.get("file_name")
        if period.get("source") and period.get("file_name"):
            file_names.setdefault(period["source"], period["file_name"])
        evidence = []
        for control in (period.get("opening"), period.get("closing")):
            for place in (control or {}).get("places") or []:
                evidence.append(_add_evidence(registry, place, period.get("file_name"), None))
        sections["statements_summary"].append(_row("statements_summary", period["account_period"], period, evidence))
    for row in ledger["rows"]:
        if row.get("source") and row.get("file_name"):
            file_names.setdefault(row["source"], row["file_name"])
        evidence = [_add_evidence(registry, row.get("place"), row.get("file_name"), row.get("page"))]
        for item in row.get("items") or []:
            if item.get("file_name"):
                sid = _source_id(item.get("source_place"))
                if sid:
                    file_names.setdefault(sid, item["file_name"])
            evidence.append(_item_evidence(registry, item))
        sections["statements_detail"].append(_row("statements_detail", row["id"], row, evidence))
        if row.get("transfer_state") in ("confirmed", "to_approve", "possible_transfer"):
            sections["transfers"].append(_row("transfers", row["id"], row, evidence))
    cashflow = daily["cashflow"]
    for group in cashflow["groups"]:
        evidence = [
            _add_evidence(registry, row.get("origin"), file_names.get(_source_id(row.get("origin"))))
            for row in group.get("rows") or []
        ]
        sections["activity_summary"].append(_row(
            "activity_summary", [group["month"], group.get("by"), group.get("unit")],
            {**group, "state": cashflow["state"]}, evidence,
        ))
    issues = []
    for issue in cashflow.get("issues") or []:
        origin = issue.get("origin")
        evidence = _add_evidence(registry, origin, file_names.get(_source_id(origin)))
        issues.append({**copy.deepcopy(issue), "evidence": [evidence] if evidence else []})
    for gap in ledger.get("gaps") or []:
        sections["date_gaps"].append(_row("date_gaps", gap, gap))
    for story in ledger.get("stories") or []:
        sections["stories"].append(_row("stories", story["story"], story))
    unaccounted = []
    for row in ledger.get("unaccounted_originals") or []:
        evidence = _add_evidence(registry, row.get("place"), period_files.get(row.get("account_period")), row.get("page"))
        unaccounted.append({**copy.deepcopy(row), "evidence": [evidence] if evidence else []})
    unlinked = []
    for item in ledger.get("unlinked_items") or []:
        evidence = _item_evidence(registry, item)
        unlinked.append({**copy.deepcopy(item), "evidence": [evidence] if evidence else []})
    provenance = copy.deepcopy(ledger["provenance"])
    source_hashes = {source["id"]: source["sha256"] for source in provenance.get("sources") or []}
    if source_meta:
        for entry in registry.values():
            sid = entry["source"]
            if sid not in source_hashes and sid in source_meta and source_meta[sid].get("sha256"):
                source_hashes[sid] = source_meta[sid]["sha256"]
    provenance["sources"] = [{"id": sid, "sha256": source_hashes[sid]} for sid in sorted(source_hashes)]
    for source in provenance["sources"]:
        sections["files"].append(_row("files", source["id"], {
            **source, "periods": periods_by_source.get(source["id"], []),
        }))
    return {
        "schema": SCHEMA,
        "request": copy.deepcopy(ledger["request"]),
        "sections": [{"id": name, "rows": sections[name]} for name in SECTION_ORDER],
        "coverage": copy.deepcopy(ledger.get("coverage") or {}),
        "cashflow_coverage": copy.deepcopy(cashflow.get("coverage") or {}),
        "issues": issues,
        "problems": copy.deepcopy(ledger.get("problems") or []),
        "story_problems": copy.deepcopy(ledger.get("story_problems") or []),
        "unaccounted_originals": unaccounted,
        "unlinked_items": unlinked,
        "evidence": [registry[key] for key in sorted(registry, key=lambda key: registry[key]["id"])],
        "provenance": provenance,
    }


def report(ws, supplied_request) -> dict:
    """Arrange the ledger and its monthly groups from one workspace revision."""
    try:
        request, _ = statement_ledger._request(supplied_request)
    except statement_ledger.LedgerError as error:
        raise ActivityError(error.code, str(error)) from error
    if assistant_mode():
        raise ActivityError("person_only", "Only the person can read the activity report in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        ledger = statement_ledger.ledger(ws, supplied_request)
        cashflow = daily_balances._monthly(ws, request, ledger)
        source_meta = _visible_source_meta(ws, request, ledger, cashflow)
        return build(ledger, {"cashflow": cashflow}, source_meta=source_meta)
