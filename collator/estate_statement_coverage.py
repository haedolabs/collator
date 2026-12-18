"""Account-specific statement declarations and uncovered dates in a financial comparison."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from . import CollatorError, package_reports, packages, sources, statement_register

_WINDOW_PROBLEMS = {"invalid_account_window", "invalid_opened", "invalid_closed", "duplicate_account", "invalid_account"}


def _source_status(ws, sid, for_export, cache, ancestors=()):
    """Match financial_estate._Inputs handling, supersession, and derived_from rules."""
    if sid in ancestors:
        return "ineligible", None
    if sid in cache:
        return cache[sid]
    try:
        meta = sources.load_meta(ws, sid)
    except (CollatorError, OSError, ValueError):
        return "missing", None
    profile = ws.profile
    labels = set(meta.get("fences") or ())
    restricted = bool(
        labels - profile.fences.keys()
        or (for_export and (profile.keeps_out(labels, "export")
                            or profile.kept_from(labels, ("court", "opposing-counsel"))))
    )
    ineligible = bool(meta.get("superseded_by") or profile.keeps_out(labels, "evidence"))
    parent = (meta.get("derived_from") or "").partition("#")[0]
    if parent:
        parent_status, _ = _source_status(ws, parent, for_export, cache, (*ancestors, sid))
        if parent_status == "restricted":
            restricted = True
        elif parent_status != "ok":
            ineligible = True
    status = "restricted" if restricted else ("ineligible" if ineligible else "ok")
    result = (status, meta)
    if not ancestors:
        cache[sid] = result
    return result


def _inventory_refs(plan):
    referenced = [item["source"] for item in plan.get("sources") or ()
                  if isinstance(item, dict) and isinstance(item.get("source"), str)]
    for role in ("through", "publication"):
        extra = plan.get(role)
        if isinstance(extra, dict) and isinstance(extra.get("source"), str):
            referenced.append(extra["source"])
    return referenced


def _withheld_inventories(ws, request, for_export, seen, source_cache):
    """Count non-table inventories withheld by handling boundaries for this window."""
    count = 0
    for meta in sources.list_sources(ws):
        sid = meta["id"]
        if sid in seen or meta.get("table") or meta["type"] != "json":
            continue
        status, _ = _source_status(ws, sid, for_export, source_cache)
        if status == "restricted":
            count += 1
            continue
        if status != "ok" or meta["coverage"]["status"] != "read":
            continue
        try:
            path = sources.verified_original(ws, meta)
            plan = json.loads(path.read_text(encoding="utf-8-sig"))
        except (CollatorError, OSError, UnicodeError, ValueError):
            continue
        if not (isinstance(plan, dict) and isinstance(plan.get("coverage"), dict)
                and isinstance(plan.get("sources"), list)):
            continue
        pkg = plan.get("package")
        if (not isinstance(pkg, dict) or pkg.get("id") != statement_register.ACCOUNTING
                or plan.get("dataset") != "transactions"):
            continue
        since, until = plan.get("since"), plan.get("until")
        if not (isinstance(since, str) and isinstance(until, str)
                and since <= request["end"] and until >= request["start"]):
            continue
        if any(_source_status(ws, ref_sid, for_export, source_cache)[0] == "restricted"
               for ref_sid in _inventory_refs(plan)):
            count += 1
    return count


def read(ws, request, items, inputs):
    members = {item["item"] for item in items}
    manifest = next((p for p in packages.installed(ws) if p["id"] == statement_register.PACKAGE), None)
    if not members or not manifest or not {"accounts", "entities"} <= packages.capabilities(manifest).get("datasets", {}).keys():
        return []
    for_export = bool(request["for_export"])
    register_request = statement_register._request({
        "since": request["start"], "until": request["end"], "for_export": for_export, "check": False,
    })
    register, context = statement_register._read(ws, register_request)
    currency = request["currency"]
    registered = {s["id"] for s in register["provenance"]["sources"]}
    expected, declarations = defaultdict(list), defaultdict(list)
    source_cache = {}
    extra_withheld_inventories = 0
    seen_inventories = set()

    def origin(sid, place=""):
        return {"source": sid, "source_sha256": inputs.source_sha(sid), "origin": sid + place}

    for inventory in context["inventories"]:
        plan, sid = inventory["plan"], inventory["request"]["inventory"]
        seen_inventories.add(sid)
        inv_status, _ = _source_status(ws, sid, for_export, source_cache)
        if inv_status != "ok" or any(_source_status(ws, ref_sid, for_export, source_cache)[0] == "restricted"
                                     for ref_sid in _inventory_refs(plan)):
            extra_withheld_inventories += 1
            continue
        series_items = {}
        for series, identity in plan["coverage"].items():
            item = statement_register._clean(identity.get("account"))
            if item not in members or statement_register._clean(identity.get("currency")) != currency:
                continue
            series_items[series] = item
            pointer = series.replace("~", "~0").replace("/", "~1")
            references = [origin(sid, "#json:/" + field) for field in ("coverage/" + pointer, "since", "until")]
            expected[item].append((plan["since"], plan["until"], references))
        for index, row in enumerate(plan["sources"]):
            item = series_items.get(row["series"])
            if item is not None:
                key = (item, row["source"], row["since"], row["until"])
                declarations[key].append(origin(sid, "#json:/sources/" + str(index)))

    inventories_withheld = extra_withheld_inventories + _withheld_inventories(
        ws, request, for_export, seen_inventories, source_cache,
    )
    any_reg_withheld = any(a.get("registered") is None for a in register["accounts"] if a["currency"] == currency)
    accounts_withheld = (package_reports.query(ws, statement_register.PACKAGE, "accounts",
                                               for_export=for_export)["coverage"]["withheld"]
                         if any_reg_withheld else 0)

    rows, kept_periods, period_origins, covered_items = [], [], {}, set()
    for period in register["periods"]:
        item = period["account"]
        if item not in members or period["currency"] != currency:
            continue
        sid = period["source"]
        key = (item, sid, period["since"], period["until"])
        if not declarations[key]:
            continue
        kept_periods.append(period)
        covered_items.add(item)
        origins = list({ref["origin"]: ref for ref in declarations[key]}.values())
        status, meta = _source_status(ws, sid, for_export, source_cache)
        period_withheld = None
        if status == "ok" and sid in registered:
            origins.append(origin(sid))
            reading = meta["coverage"]["status"]
            state = {"read": "declared", "partial": "partially_read", "skipped": "not_read"}.get(reading, "unreadable")
        elif status in ("ineligible", "restricted"):
            state = "withheld"
            period_withheld = max(1, inventories_withheld)
        else:
            state = "missing_original"
        period_origins[period["account_period"]] = origins
        row = {
            "item": item, "currency": currency, "start": max(period["since"], request["start"]),
            "end": min(period["until"], request["end"]), "state": state, "origins": origins,
            "series": period["series"], "declared_start": period["since"], "declared_end": period["until"],
        }
        if period_withheld is not None:
            row["withheld"] = period_withheld
        rows.append(row)

    accounts_by_item = {a["account"]: a for a in register["accounts"] if a["currency"] == currency}
    if extra_withheld_inventories:
        kept_accounts = [a for a in register["accounts"] if a["currency"] == currency and a["account"] in expected]
        gaps = statement_register._gaps(kept_accounts, kept_periods, register_request)
    else:
        gaps = register["gaps"]

    def has_window_problem(item):
        return any(
            problem["code"] in _WINDOW_PROBLEMS
            and problem.get("account") in (None, item)
            and problem.get("currency") in (None, currency)
            for problem in register["problems"]
        )

    for gap in gaps:
        item = gap["account"]
        if item not in members or gap["currency"] != currency or item not in expected:
            continue
        covered_items.add(item)
        account = accounts_by_item.get(item)
        reg_withheld = account is not None and account.get("registered") is None
        window_problem = has_window_problem(item)
        # Interior holes in an inventory's own declared window differ from days outside its coverage.
        start, end = date.fromisoformat(gap["since"]), date.fromisoformat(gap["until"])
        stops = {start}
        for first, last, _ in expected[item]:
            first, last = date.fromisoformat(first), date.fromisoformat(last)
            if start < first <= end:
                stops.add(first)
            if start <= last < end:
                stops.add(last + timedelta(days=1))
        days = sorted(stops)
        for index, day in enumerate(days):
            last = days[index + 1] - timedelta(days=1) if index + 1 < len(days) else end
            active = [refs for first, until, refs in expected[item] if first <= day.isoformat() <= until]
            cited = [ref for refs in active or [refs for _, _, refs in expected[item]] for ref in refs]
            if index == 0:
                cited.extend(period_origins.get(gap["after_period"], ()))
            if index == len(days) - 1:
                cited.extend(period_origins.get(gap["before_period"], ()))
            if reg_withheld or inventories_withheld:
                state = "withheld"
            elif active and not window_problem:
                state = "missing"
            else:
                state = "unknown_coverage"
            row = {
                "item": item, "currency": currency, "start": day.isoformat(), "end": last.isoformat(),
                "state": state,
                "origins": list({ref["origin"]: ref for ref in cited}.values()),
            }
            if state == "withheld":
                row["withheld"] = (accounts_withheld if reg_withheld else 0) + inventories_withheld or 1
            rows.append(row)

    if inventories_withheld:
        for item in sorted(members - covered_items):
            rows.append({
                "item": item, "currency": currency, "start": request["start"], "end": request["end"],
                "state": "withheld", "origins": [], "withheld": inventories_withheld,
            })

    return sorted(rows, key=lambda row: (row["item"], row["start"], row["end"], row["state"], row.get("series", "")))
