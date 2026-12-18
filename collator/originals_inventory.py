"""One-off, person-run report reconciliation with a normalized declared-series view."""
from __future__ import annotations

import copy
import csv
import json
import re
from collections import defaultdict, deque

from . import VERSION, CollatorError, package_reports, packages, receipts, reconciliation, sources
from .locators import SOURCE_ID_RE
from .rules import assistant_mode
from .workspace import now_utc, open_workspace


SCHEMA = "factualfilings.originals-inventory/0.1"
CATALOG_SCHEMA = "factualfilings.originals-inventory-catalog/0.1"
_REQUEST_FIELDS = {"package", "dataset", "report", "inventory", "since", "until"}
_READ_ERRORS = (CollatorError, csv.Error, OSError, UnicodeError, ValueError, re.error)


def _request(value):
    if not isinstance(value, dict) or set(value) - _REQUEST_FIELDS - {"provisional"} or not _REQUEST_FIELDS <= value.keys():
        raise CollatorError(
            "Name package, dataset, report, inventory, since, and until; provisional is the only optional switch."
        )
    request = {}
    for name in sorted(_REQUEST_FIELDS):
        supplied = value[name]
        if not isinstance(supplied, str) or not supplied.strip():
            raise CollatorError(f"The originals-inventory request needs a nonempty {name}.")
        request[name] = supplied.strip()
    if not SOURCE_ID_RE.fullmatch(request["inventory"]):
        raise CollatorError("Choose an exact registered inventory source ID.")
    provisional = value.get("provisional", False)
    if type(provisional) is not bool:
        raise CollatorError("provisional must be true or false.")
    request["provisional"] = provisional
    return request


def _declaration(ws, request):
    """Read only the selected immutable inventory; never locate or designate one implicitly."""
    try:
        manifest = packages.get(ws, request["package"])
        definition = packages.capabilities(manifest).get("datasets", {}).get(request["dataset"])
        if definition is None:
            raise CollatorError(f"No dataset {request['dataset']!r} in package {request['package']!r}.")
        if not definition.get("date"):
            raise CollatorError(f"Dataset {request['dataset']!r} has no declared date field.")
        report_spec = definition.get("reports", {}).get(request["report"])
        if not isinstance(report_spec, dict) or not report_spec.get("sum"):
            raise CollatorError(f"No measured report {request['report']!r} in dataset {request['dataset']!r}.")
        meta, path = reconciliation._file(ws, request["inventory"], ())
        if meta["type"] != "json":
            raise CollatorError("The originals inventory must be a registered JSON document.")
        plan = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reconciliation._distinct)
        start, end = reconciliation._plan_header(
            plan, packages.reference(manifest), request["dataset"], request["report"], definition,
        )
        if (start, end) != (request["since"], request["until"]):
            raise CollatorError("The report and inventory date windows must agree.")
        if not isinstance(plan["sources"], list) or not plan["sources"]:
            raise CollatorError("The inventory declares no expected originals.")
        reconciliation._coverage(plan, definition, start, end)
        return plan, {"state": "available", "reason": None}
    except _READ_ERRORS as error:
        return None, {"state": "unavailable", "reason": str(error)}


def catalog(ws, *, boundary=None, for_export=False):
    """Describe registered inventories for native presentation without reconciling or selecting one."""
    if assistant_mode():
        raise CollatorError("Only the person can read the originals-inventory catalog in the native app.")
    if boundary not in (None, "ai", "local"):
        raise CollatorError("The originals-inventory catalog boundary must be ai or local.")
    if type(for_export) is not bool:
        raise CollatorError("for_export must be true or false.")
    boundaries = {value for value in (boundary, "export" if for_export else None) if value}
    return _catalog(ws, sources.list_sources(ws), boundaries)


def _revision(ws, metas):
    # Edition selection uses the registered readings of other sources as well as the inventory.
    head = receipts.log_head(ws)
    digest = receipts.seal_digest({
        "workspace": ws.id, "engine": VERSION, "record_head": head, "profile": ws.profile.data,
        "sources": sorted(metas, key=lambda meta: meta["id"]),
    })
    return {"workspace_id": ws.id, "record_head": head, "input_sha256": digest}


def review_catalog(ws):
    """Read declarations and the revision for reopening person-only checks, without running a report."""
    if assistant_mode():
        raise CollatorError("Only the person can read the originals-inventory catalog in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        metas = sources.list_sources(ws)
        return {**_catalog(ws, metas, set(), require_readable=True), "state": "available", "provenance": _revision(ws, metas)}


def _catalog(ws, metas, boundaries, *, require_readable=False):
    entries = []
    withheld = 0
    hidden = {meta["id"] for meta in metas
              if boundaries and (meta.get("table") or any(ws.profile.keeps_out(meta["fences"], b) for b in boundaries))}
    for meta in metas:
        if meta["id"] in hidden:
            withheld += int(meta["type"] == "json")
            continue
        if (meta["type"] != "json" or meta.get("superseded_by") or meta["coverage"]["status"] != "read"
                or ws.profile.keeps_out(meta["fences"], "evidence")):
            continue
        sid = meta["id"]
        try:
            _, path = reconciliation._file(ws, sid, ())
            text = path.read_text(encoding="utf-8-sig")
        except _READ_ERRORS:
            if require_readable:
                raise
            continue
        try:
            plan = json.loads(text, object_pairs_hook=reconciliation._distinct)
        except _READ_ERRORS:
            continue
        if not (isinstance(plan, dict) and isinstance(plan.get("coverage"), dict)
                and isinstance(plan.get("sources"), list)
                and {"schema_version", "package", "dataset", "report"} & plan.keys()):
            continue
        if hidden and any(isinstance(item, dict) and isinstance(item.get("source"), str)
                          and item["source"] in hidden for item in
                          [*plan["sources"], plan.get("through"), plan.get("publication")]):
            withheld += 1
            continue
        entry = {
            "inventory": sid,
            "name": meta["original_name"],
            "state": "unavailable",
            "reason": None,
            "request": None,
            "accounts": [],
            "periods": [],
            "source_count": 0,
        }
        package = plan.get("package")
        supplied = {
            "package": package.get("id") if isinstance(package, dict) else None,
            "dataset": plan.get("dataset"),
            "report": plan.get("report"),
            "inventory": sid,
            "since": plan.get("since"),
            "until": plan.get("until"),
            "provisional": False,
        }
        try:
            request = _request(supplied)
            validated, inventory_read = _declaration(ws, request)
        except _READ_ERRORS as error:
            request, validated = None, None
            inventory_read = {"state": "unavailable", "reason": str(error)}
        if validated is None:
            entry["reason"] = inventory_read["reason"]
        else:
            entry.update(
                state="available",
                request=request,
                accounts=[{"series": name, "identity": copy.deepcopy(identity)}
                          for name, identity in sorted(validated["coverage"].items())],
                periods=[{
                    "series": item["series"],
                    "source": item["source"],
                    "since": item["since"],
                    "until": item["until"],
                    "use": item.get("use", "match"),
                } for item in validated["sources"]],
                source_count=len(validated["sources"]),
            )
        entries.append(entry)
    entries.sort(key=lambda entry: (entry["name"].casefold(), entry["inventory"]))
    result = {"schema": CATALOG_SCHEMA, "inventories": entries}
    if boundaries:
        result["withheld"] = withheld
    return result


def _zero_controls(statement, since, until):
    start, end = (package_reports._day(statement.get(key)) for key in ("since", "until"))
    if not (SOURCE_ID_RE.fullmatch(statement.get("source") or "") and start and end and start <= end
            and start <= until and end >= since):
        return False
    controls = statement.get("controls") or {}
    checks = statement.get("control_checks") or {}
    net = statement.get("net_control_checks") or {}
    if ("count" not in controls or controls.keys() != checks.keys()
            or (statement.get("control_copies") or {}).keys() - controls.keys()
            or (statement.get("net_controls") or {}).keys() != net.keys()):
        return False

    def zero(detail, opening=False):
        if not detail.get("places") or package_reports._amount(detail.get("printed")) != 0:
            return False
        if opening and "computed" not in detail and "difference" not in detail:
            return True
        return all(package_reports._amount(detail.get(field)) == 0 for field in ("computed", "difference"))

    return (all(zero(detail, opening=name == "opening") for name, detail in checks.items())
            and all(zero(detail) for detail in net.values()))


def _activity_state(check):
    statements = check.get("statement_places") or []
    since, until = (package_reports._day(check.get(key)) for key in ("since", "until"))
    no_activity = (
        check.get("status") == "matched"
        and check.get("matched") == 0
        and check.get("report_only") == 0
        and SOURCE_ID_RE.fullmatch(check.get("inventory") or "") and since and until and since <= until
        and not any(check.get(key) for key in ("failed_sources", "period_gaps", "missing", "discrepancies", "problems"))
        and type(check.get("documents")) is int
        and check["documents"] > 0
        and check["documents"] == len(statements)
        and all(_zero_controls(statement, since, until) for statement in statements)
    )
    if no_activity:
        return "no_activity"
    if check.get("status") == "matched" and (check.get("matched") or check.get("report_only")):
        return "activity_present"
    return "unknown"


def _series_view(plan, check):
    """Attach evidence only to the declared series, original, and period that produced it."""
    def key(row):
        return tuple(row.get(field) for field in ("series", "source", "since", "until"))

    sources_list = plan["sources"]
    superseded = {entry["source"] for entry in (check.get("superseded_inputs") or [])
                  if isinstance(entry, dict) and entry.get("source")}
    equivalent = {entry["source"] for entry in (check.get("equivalent_inputs") or [])
                  if isinstance(entry, dict) and entry.get("source")}
    skipped = superseded | equivalent
    seen_decls = set()
    duplicates = set()
    for idx, item in enumerate(sources_list):
        if item["source"] in skipped:
            continue
        signature = json.dumps(item, sort_keys=True)
        if signature in seen_decls:
            duplicates.add(idx)
        else:
            seen_decls.add(signature)

    statements = check.get("statement_places") or []
    statement_by_index = {}
    unindexed_statements = defaultdict(deque)
    for index, statement in enumerate(statements):
        decl = statement.get("declaration_index")
        if type(decl) is int:
            if (0 <= decl < len(sources_list) and key(statement) == key(sources_list[decl])
                    and decl not in statement_by_index and decl not in duplicates
                    and sources_list[decl]["source"] not in skipped):
                statement_by_index[decl] = index
        else:
            unindexed_statements[key(statement)].append(index)

    failures_by_index = defaultdict(list)
    unindexed_failures = defaultdict(list)
    for failure in check.get("failed_sources") or []:
        decl = failure.get("declaration_index")
        if type(decl) is int:
            if 0 <= decl < len(sources_list) and key(failure) == key(sources_list[decl]):
                failures_by_index[decl].append(failure)
        else:
            unindexed_failures[key(failure)].append(failure)

    active_period_counts = defaultdict(int)
    for idx, item in enumerate(sources_list):
        if item["source"] not in skipped and idx not in duplicates:
            active_period_counts[key(item)] += 1

    used = set()
    periods = {}
    compared = check.get("inventory") is not None
    for idx, item in enumerate(sources_list):
        period = key(item)
        source = item["source"]
        statement = None
        failures = []
        if source in superseded:
            source_state = "superseded"
        elif source in equivalent:
            source_state = "equivalent"
        elif idx in duplicates:
            source_state = "duplicate"
        else:
            if idx in statement_by_index:
                statement_index = statement_by_index[idx]
                used.add(statement_index)
                statement = copy.deepcopy(statements[statement_index])
            elif active_period_counts[period] == 1 and unindexed_statements[period]:
                statement_index = unindexed_statements[period].popleft()
                used.add(statement_index)
                statement = copy.deepcopy(statements[statement_index])
            failures = copy.deepcopy(failures_by_index[idx])
            ambiguous_failure = False
            if unindexed_failures[period]:
                if active_period_counts[period] == 1:
                    failures.extend(copy.deepcopy(unindexed_failures[period]))
                else:
                    ambiguous_failure = True
            source_state = "failed" if failures else ("unknown" if (not compared or ambiguous_failure) else "read")
        periods.setdefault(item["series"], []).append({
            "source": source,
            "since": item["since"],
            "until": item["until"],
            "use": item.get("use", "match"),
            "source_state": source_state,
            "statement_state": "supplied" if statement is not None else "not_supplied",
            "failed_sources": failures,
            "statement_place": statement,
        })

    status = check.get("status") or "unknown"
    gaps = check.get("period_gaps") or []
    rows = []
    for name in sorted(plan["coverage"]):
        own_gaps = [copy.deepcopy(gap) for gap in gaps if gap.get("series") == name]
        reasons = {gap.get("reason") for gap in own_gaps}
        coverage_state = ("missing" if "gap" in reasons else
                          "overlap" if "overlap" in reasons else
                          "covered" if check.get("inventory") is not None else "unknown")
        rows.append({
            "series": name,
            "identity": copy.deepcopy(plan["coverage"][name]),
            "reconciliation_state": status,
            "coverage_state": coverage_state,
            "period_gaps": own_gaps,
            "periods": periods.get(name, []),
        })
    unmatched = [copy.deepcopy(statement) for index, statement in enumerate(statements) if index not in used]
    return rows, unmatched


def reconcile(ws, supplied_request):
    """Run the existing bidirectional engine once, without saving an inventory or changing the ordinary projection."""
    request = _request(supplied_request)
    if assistant_mode():
        raise CollatorError("Only the person can run this originals-inventory reconciliation in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        plan, inventory_read = _declaration(ws, request)
        report = package_reports.query(
            ws,
            request["package"],
            request["dataset"],
            request["report"],
            originals=request["inventory"],
            since=request["since"],
            until=request["until"],
            provisional=request["provisional"],
        )
        check = report.get("reconciliation") or {}
        series, unmatched = _series_view(plan, check) if plan is not None else ([], [])
        return {
            "schema": SCHEMA,
            "request": request,
            "one_off": True,
            "checked_at": now_utc(),
            "provenance": _revision(ws, sources.list_sources(ws)),
            "inventory_read": inventory_read,
            "report": report,
            "series": series,
            "unmatched_statement_places": unmatched,
            "activity_state": _activity_state(check),
        }
