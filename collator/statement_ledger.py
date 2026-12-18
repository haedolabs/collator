"""Statement-ordered Accounting rows with exact original places and unaccounted entries."""
from __future__ import annotations

import copy
from collections import Counter, defaultdict
from datetime import date, timedelta

from . import (
    CollatorError, base_currency, category_rules, item_matching, package_reports, package_tables, packages,
    reconciliation, sources, statement_register, story_matching, totals, transfer_matching,
)
from .locators import parse
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.statement-ledger/0.1"
AUXILIARY_DATASETS = (
    "items", "category_taxonomy", "category_assignments", "custom_field_definitions",
    "custom_field_values", "custom_values", "stories",
)
REQUEST_FIELDS = {"since", "until", "accounts", "inventories", "boundary", "for_export", "base"}
ROW_FIELDS = ("transaction_id", "description", "payee", "category", "kind", "owner", "affidavit_line")
BASIS_RANK = {"statement": 0, "table": 1}


class LedgerError(CollatorError):
    """An invalid statement-ledger request."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise LedgerError(code, message)


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _request(value):
    if not isinstance(value, dict):
        _fail("invalid_request", "Give the statement-ledger request as an object.")
    unknown = set(value) - REQUEST_FIELDS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    try:
        request = statement_register._request({
            "since": value.get("since"), "until": value.get("until"), "dataset": "transactions",
            "inventories": value.get("inventories"), "check": True,
            "boundary": value.get("boundary"), "for_export": value.get("for_export", False),
        })
    except statement_register.RegisterError as error:
        raise LedgerError(error.code, str(error)) from error
    accounts = value.get("accounts")
    if accounts is not None:
        if not isinstance(accounts, list):
            _fail("invalid_request", "accounts must be a list of account and currency objects.")
        normalized = []
        for item in accounts:
            if not isinstance(item, dict) or set(item) != {"account", "currency"}:
                _fail("invalid_request", "Each accounts entry needs exactly account and currency.")
            raw_account, raw_currency = item.get("account"), item.get("currency")
            if not isinstance(raw_account, str) or not isinstance(raw_currency, str):
                _fail("invalid_request", "Each accounts entry needs nonempty text account and currency values.")
            account, currency = _clean(raw_account), _clean(raw_currency)
            if account is None or currency is None or "\x1f" in account or "\x1f" in currency:
                _fail("invalid_request", "Each accounts entry needs nonempty account and currency values.")
            normalized.append({"account": account, "currency": currency})
        keys = {(item["account"], item["currency"]) for item in normalized}
        if len(keys) != len(normalized):
            _fail("invalid_request", "accounts contains a repeated account and currency pair.")
        accounts = sorted(normalized, key=lambda item: (item["account"], item["currency"]))
    if "base" in value:
        raw_base = value["base"]
        if (not isinstance(raw_base, dict) or set(raw_base) != {"currency", "decimal_places", "rounding"}
                or not isinstance(raw_base.get("currency"), str)
                or not isinstance(raw_base.get("rounding"), str)):
            _fail("invalid_request", "base needs string currency and rounding, and 0 to 12 decimal places.")
        try:
            request["base"] = base_currency.request(raw_base)
        except CollatorError as error:
            raise LedgerError("invalid_request", str(error)) from error
    return request, accounts


def _locator(value):
    try:
        return parse(value or "")
    except CollatorError:
        return None


def _page(loc):
    return int(loc.unit) if loc is not None and loc.kind == "page" else None


def _declarations(ws, inventories, periods):
    out = []
    for inventory in inventories:
        plan, req = inventory["plan"], inventory["request"]
        for item in plan["sources"]:
            identity = plan["coverage"].get(item["series"], {})
            account, currency = _clean(identity.get("account")), _clean(identity.get("currency"))
            if account is None or currency is None or "\x1f" in account or "\x1f" in currency:
                continue
            identifier = statement_register._period_id(
                account, currency, item["source"], item["since"], item["until"],
            )
            if identifier not in periods:
                continue
            try:
                resolved, _ = statement_register._layout(ws, plan, item)
            except (CollatorError, OSError, ValueError):
                resolved = item
            out.append({
                "inventory": req["inventory"], "account": account, "currency": currency,
                "source": item["source"], "since": item["since"], "until": item["until"],
                "account_period": identifier, "amount_sign": resolved.get("amount_sign", 1),
                "use": item.get("use", "match"),
                "allow_preceding": resolved.get("allow_preceding_entries") is True,
            })
    return out


def _raw_agreements(ws, request, inventory, *, report=None):
    """Retain agreements that report grouping, exclusion, or publication mismatch would otherwise omit."""
    req, plan = inventory["request"], inventory["plan"]
    manifest = packages.get(ws, req["package"])
    definition = packages.capabilities(manifest)["datasets"][req["dataset"]]
    spec = definition["reports"][req["report"]]
    direct = any(item.get("use") == "report-only" for item in plan["sources"])
    reconciliation_view = (report.get("reconciliation") or {}) if report is not None else {}
    blocked_after_match = (
        reconciliation_view.get("status") == "blocked" and (reconciliation_view.get("matched") or 0) > 0
    )
    if not (spec.get("exclude") or spec.get("latest_by") or direct or plan.get("through")
            or plan.get("publication") or blocked_after_match):
        return None
    data = package_tables.read_rows(
        ws, req["package"], req["dataset"], boundary=request["boundary"],
        for_export=request["for_export"], for_evidence=True,
    )
    reconciliation.compare(
        ws, data, definition, req["dataset"], req["report"], req["inventory"], req["since"], req["until"],
        boundary=request["boundary"], for_export=request["for_export"], provisional=True,
    )
    return data["rows"]


def _agreements(ws, request, inventories, reports):
    matches = defaultdict(list)
    raw_rows = {}
    for inventory in inventories:
        sid = inventory["request"]["inventory"]
        report = reports.get(sid)
        if report is None:
            continue
        raw = _raw_agreements(ws, request, inventory, report=report)
        if raw is not None:
            report_only_counts = Counter(
                row["id"] for row in raw if (row.get("original") or {}).get("use") == "report-only"
            )
            report_only_seen = defaultdict(int)
            for row in raw:
                original = row.get("original")
                is_report_only = (original or {}).get("use") == "report-only"
                rid = row["id"]
                if is_report_only and report_only_counts[rid] > 1:
                    report_only_seen[rid] += 1
                    rid = f"{rid}/posting:{report_only_seen[rid]}"
                    row = {**row, "id": rid}
                if original:
                    matches[rid].append((sid, original))
                if is_report_only:
                    raw_rows.setdefault(rid, row)
            continue
        for group in report.get("groups") or []:
            for row in group.get("rows") or []:
                if row.get("original"):
                    matches[row["id"]].append((sid, row["original"]))
        check = report.get("reconciliation") or {}
        for row in check.get("not_in_groups") or []:
            if row.get("original"):
                matches[row["id"]].append((sid, row["original"]))
    return matches, raw_rows


def _match_key(original):
    return (
        original.get("at"), tuple(original.get("columns") or []), original.get("citation"),
        original.get("use"),
    )


def _period_key(original):
    period = original.get("period")
    if isinstance(period, dict) and period.get("since") and period.get("until"):
        return period["since"], period["until"]
    return None


def _choose_match_details(choices):
    grouped = defaultdict(list)
    for sid, original in choices:
        grouped[_match_key(original)].append((sid, original))
    entries = []
    for members in grouped.values():
        members.sort(key=lambda value: value[0])
        sids = tuple(dict.fromkeys(sid for sid, _ in members))
        periods = {}
        for sid, original in members:
            pkey = _period_key(original)
            if pkey is not None and sid not in periods:
                periods[sid] = pkey
        entries.append((members[0][0], members[0][1], sids, periods))
    entries.sort(key=lambda value: (value[1].get("at") or "", value[0]))
    sid, original, sids, periods = entries[0]
    return (sid, original), len(entries) > 1, sids, periods


def _choose_match(choices):
    chosen, multiple, _, _ = _choose_match_details(choices)
    return chosen, multiple


def _period_for(account, currency, day, declarations, *, inventory=None, inventories=None, source=None,
                preceding=False, period=None, periods_by_inventory=None):
    if day is None:
        return None, False
    matched = [
        item for item in declarations
        if item["account"] == account and item["currency"] == currency
        and (inventories is None or item["inventory"] in inventories)
        and (inventories is not None or inventory is None or item["inventory"] == inventory)
        and (source is None or item["source"] == source)
    ]
    if not preceding:
        if isinstance(period, dict) and period.get("since") and period.get("until"):
            p_since, p_until = period["since"], period["until"]
            candidates = [
                item for item in matched
                if item["since"] == p_since and item["until"] == p_until
                and item["since"] <= day <= item["until"]
            ]
        else:
            candidates = [item for item in matched if item["since"] <= day <= item["until"]]
    else:
        by_inventory = defaultdict(list)
        for item in matched:
            by_inventory[item["inventory"]].append(item)
        candidates = []
        fallback_period = (period["since"], period["until"]) if (
            isinstance(period, dict) and period.get("since") and period.get("until")
        ) else None
        for inv_id, items in by_inventory.items():
            inv_period = (periods_by_inventory.get(inv_id) if periods_by_inventory is not None
                          else fallback_period)
            if inv_period is not None:
                p_since, p_until = inv_period
                candidates.extend(
                    item for item in items
                    if item["since"] == p_since and item["until"] == p_until
                    and (item["since"] <= day <= item["until"] or (item["allow_preceding"] and day <= item["until"]))
                )
            else:
                exact = [item for item in items if item["since"] <= day <= item["until"]]
                if exact:
                    candidates.extend(exact)
                else:
                    candidates.extend(item for item in items if item["allow_preceding"] and day <= item["until"])
    identifiers = {item["account_period"] for item in candidates}
    if len(identifiers) == 1:
        return next(iter(identifiers)), True
    return None, bool(candidates)


def _normalize_zero(value):
    if value is None:
        return None
    return value.copy_abs() if value.is_zero() else value


def _resolve_statement_sign(accounts, signs, account, currency, period_id):
    registration = accounts.get((account, currency))
    if registration is not None and registration.get("registered") is True:
        return registration.get("statement_sign")
    if registration is not None and registration.get("registered") is False and period_id is not None:
        available = signs.get(period_id, set())
        if len(available) == 1:
            return str(next(iter(available)))
    return None


def _apply_sign(value, statement_sign):
    if value is None or statement_sign not in ("1", "-1"):
        return None
    shown = value if statement_sign == "1" else value.copy_negate()
    return _normalize_zero(shown)


def _measure(row):
    try:
        return package_reports._measure(row["fields"], {"field": "amount", "plus": "credit", "minus": "debit"})
    except ValueError:
        return None


def _source_signs(declarations):
    signs = defaultdict(set)
    for item in declarations:
        sign = item["amount_sign"]
        if type(sign) is int and sign in (-1, 1):
            signs[item["account_period"]].add(sign)
    return signs


def _row(ws, row, declarations, accounts, signs, choices, multiple, discrepancies, meta_cache, *,
         match_inventories=None, match_periods=None):
    fields = row["fields"]
    account, currency = _clean(fields.get("account")), _clean(fields.get("currency"))
    day = row.get("date") or package_reports._day(fields.get("date"), "mdy")
    original = choices[1] if choices else None
    inventory = choices[0] if choices else None
    at = (original or {}).get("at")
    loc = _locator(at) if at else None
    inventories = match_inventories if match_inventories is not None else ((inventory,) if inventory is not None else None)
    period_id, covered = _period_for(
        account, currency, day, declarations,
        inventories=inventories, source=loc.source_id if loc else None,
        preceding=original is not None,
        period=(original or {}).get("period"),
        periods_by_inventory=match_periods,
    )
    if period_id is None and original is None:
        period_id, covered = _period_for(account, currency, day, declarations)
    if original:
        match = "report_only" if original.get("use") == "report-only" else "matched"
    else:
        match = "unmatched" if covered else "no_inventory"
    place = at or row.get("origin")
    loc = _locator(place)
    if loc is None and row.get("origin"):
        loc = _locator(row["origin"])
    source = loc.source_id if loc else row.get("source")
    if source not in meta_cache:
        try:
            meta_cache[source] = sources.load_meta(ws, source)
        except (CollatorError, OSError, ValueError):
            meta_cache[source] = None
    meta = meta_cache[source]
    amount = _normalize_zero(_measure(row))
    statement_sign = _resolve_statement_sign(accounts, signs, account, currency, period_id)
    shown = _apply_sign(amount, statement_sign)
    statement_amount = format(shown, "f") if shown is not None else None
    problems = [str(problem) for problem in row.get("problems") or []]
    problems.extend(str(problem) for problem in discrepancies.get(row["id"], []))
    if multiple:
        problems.append("More than one distinct inventory agreement remains for this row.")
    if covered and period_id is None:
        problems.append("More than one account period covers this row.")
    if amount is not None and statement_sign not in ("1", "-1") and match != "no_inventory":
        problems.append("No unambiguous statement sign is available.")
    sequence = None
    sequence_basis = None
    if original is None and loc is not None and loc.kind == "row":
        sequence = int(loc.unit)
        sequence_basis = "table"
    result = {
        "id": row["id"], "table": row.get("table"), "transaction_id": _clean(fields.get("transaction_id")),
        "date": day, "account": account, "currency": currency,
        "amount": format(amount, "f") if amount is not None else None,
        "statement_amount": statement_amount, "statement_sign": statement_sign,
        **{name: _clean(fields.get(name)) for name in ROW_FIELDS},
        "account_period": period_id, "source": source, "file_name": meta.get("original_name") if meta else None,
        "place": place, "page": _page(loc), "sequence": sequence, "sequence_basis": sequence_basis,
        "match": match, "citation": (original or {}).get("citation"), "problems": list(dict.fromkeys(problems)),
        "_loc": loc, "_columns": tuple((original or {}).get("columns") or []),
    }
    return result


def _missing(request, inventories, reports, declarations, periods):
    out = {}
    for inventory in inventories:
        sid = inventory["request"]["inventory"]
        report = reports.get(sid) or {}
        check = report.get("reconciliation") or {}
        seen_in_inventory = defaultdict(int)
        for entry in check.get("missing") or []:
            day = entry.get("date")
            if day is not None and day > request["until"]:
                continue
            at = entry.get("at")
            loc = _locator(at)
            if loc is None:
                continue
            in_window = day is None or request["since"] <= day <= request["until"]
            period_hint = entry.get("period")
            if isinstance(period_hint, dict) and period_hint.get("since") and period_hint.get("until"):
                candidates = [
                    item for item in declarations
                    if item["inventory"] == sid and item["source"] == loc.source_id
                    and item["since"] == period_hint["since"] and item["until"] == period_hint["until"]
                    and (day is None or item["since"] <= day <= item["until"]
                         or item["allow_preceding"] and day <= item["until"])
                ]
            else:
                candidates = [
                    item for item in declarations if item["inventory"] == sid and item["source"] == loc.source_id
                    and (day is None or item["since"] <= day <= item["until"]
                         or item["allow_preceding"] and day <= item["until"])
                ]
                if day is not None:
                    exact = [item for item in candidates if item["since"] <= day <= item["until"]]
                    if exact:
                        candidates = exact
            identifiers = {item["account_period"] for item in candidates} & periods.keys()
            if len(identifiers) != 1:
                continue
            period_id = next(iter(identifiers))
            if not in_window:
                period = periods[period_id]
                if not (any(item["allow_preceding"] and item["account_period"] == period_id for item in candidates)
                        and request["since"] <= period["since"] and day < period["since"]):
                    continue
            unit = entry.get("unit")
            base_key = (period_id, at, day, entry.get("value"), unit, tuple(entry.get("columns") or []))
            seen_in_inventory[base_key] += 1
            key = (*base_key, seen_in_inventory[base_key])
            if key in out:
                continue
            out[key] = {
                "account_period": period_id, "place": at, "page": _page(loc), "sequence": None,
                "date": day, "value": entry.get("value"), "unit": unit,
                "_loc": loc, "_columns": tuple(entry.get("columns") or []),
                "_id": f"{at}/missing:{seen_in_inventory[base_key]}",
            }
    return list(out.values())


def _sequence(rows, missing):
    grouped = defaultdict(list)
    for row in rows:
        if row["account_period"] and row["match"] in ("matched", "report_only") and row["_loc"] is not None:
            grouped[row["account_period"]].append(row)
    for entry in missing:
        grouped[entry["account_period"]].append(entry)

    def key(item):
        loc = item["_loc"]
        page = int(loc.unit) if loc.kind in ("page", "message") else 0
        if loc.kind == "row":
            place = int(loc.unit)
        else:
            place = loc.line_start or 0
        return page, place, tuple(sorted(item["_columns"])), item.get("id") or item.get("_id") or ""

    for members in grouped.values():
        members.sort(key=key)
        for number, item in enumerate(members, 1):
            item["sequence"] = number
            if "match" in item:
                item["sequence_basis"] = "statement"


def _plug_rows(context, periods, accounts, signs, meta_cache, ws):
    out = []
    for item in context:
        period = periods.get(item["period"])
        if period is None:
            continue
        row, detail = item["row"], item["detail"]
        source = row.get("source")
        if source and source not in meta_cache:
            try:
                meta_cache[source] = sources.load_meta(ws, source)
            except (CollatorError, OSError, ValueError):
                meta_cache[source] = None
        currency = detail["currency"]
        raw_amount = _normalize_zero(totals.amount(detail["amount"]))
        problems = list(item["problems"])
        if raw_amount is None or currency != period["currency"]:
            amount_text = None
            statement_amount_text = None
            shown_sign = None
        else:
            statement_sign = _resolve_statement_sign(
                accounts, signs, period["account"], period["currency"], item["period"],
            )
            statement_amount_text = format(raw_amount, "f")
            accounting_amount = _apply_sign(raw_amount, statement_sign)
            amount_text = format(accounting_amount, "f") if accounting_amount is not None else None
            shown_sign = statement_sign if statement_sign in ("1", "-1") else None
            if shown_sign is None:
                problems.append("No unambiguous statement sign is available.")
        out.append({
            "id": row["id"], "table": row.get("table"), "transaction_id": None, "date": None,
            "account": period["account"], "currency": currency,
            "amount": amount_text, "statement_amount": statement_amount_text, "statement_sign": shown_sign,
            "description": detail["reason"], "payee": None, "category": None, "kind": "plug", "owner": None,
            "affidavit_line": None, "account_period": item["period"], "source": None, "file_name": None,
            "place": None, "page": None, "sequence": None, "sequence_basis": None,
            "match": "plug", "citation": None, "problems": list(dict.fromkeys(problems)),
            "plug": detail["plug"], "reason": detail["reason"], "reviewer": detail["reviewer"],
        })
    return out


def _public(value):
    return {key: item for key, item in value.items() if not key.startswith("_")}


def _sort_rows(rows):
    placed = [row for row in rows if row["account_period"]]
    rest = [row for row in rows if not row["account_period"]]
    placed.sort(key=lambda row: (
        row["account_period"],
        BASIS_RANK.get(row.get("sequence_basis"), 2),
        row["page"] is None, row["page"] or 0,
        row["sequence"] is None, row["sequence"] or 0,
        row["id"],
    ))
    rest.sort(key=lambda row: (row["account"] or "", row["currency"] or "", row["date"] or "", row["id"]))
    return placed + rest


def ledger(ws, supplied_request) -> dict:
    """Read every visible Accounting transaction once and arrange it by its statement evidence."""
    request, selected_accounts = _request(supplied_request)
    if assistant_mode():
        _fail("person_only", "Only the person can read the statement ledger in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        provenance_datasets = [(statement_register.PACKAGE, name) for name in AUXILIARY_DATASETS]
        if request.get("base") is not None:
            provenance_datasets.append((statement_register.PACKAGE, "fx_rates"))
        register, context = statement_register._read(
            ws, {key: value for key, value in request.items() if key != "base"},
            provenance_datasets=provenance_datasets,
        )
        allowed = None if selected_accounts is None else {
            (item["account"], item["currency"]) for item in selected_accounts
        }

        def wanted(account, currency):
            return allowed is None or (account, currency) in allowed

        accounts = {
            (row["account"], row["currency"]): row for row in register["accounts"]
            if wanted(row["account"], row["currency"])
        }
        periods = {
            row["account_period"]: row for row in register["periods"]
            if wanted(row["account"], row["currency"])
        }
        declarations = _declarations(ws, context["inventories"], periods)
        reports = context["reports"]
        matches, raw_rows = _agreements(ws, request, context["inventories"], reports)
        data = package_reports.query(
            ws, statement_register.ACCOUNTING, "transactions", since=request["since"], until=request["until"],
            boundary=request["boundary"], for_export=request["for_export"],
        )
        discrepancies = defaultdict(list)
        for report in reports.values():
            check = report.get("reconciliation") or {}
            for finding in check.get("discrepancies") or []:
                reason = _clean(finding.get("reason"))
                if reason and reason not in discrepancies[finding.get("row")]:
                    discrepancies[finding.get("row")].append(reason)
        signs = _source_signs(declarations)
        meta_cache = {}
        rows = []
        known = set()
        source_rows = [row for row in data["rows"] if wanted(
            _clean(row["fields"].get("account")), _clean(row["fields"].get("currency")),
        )]
        for row in source_rows:
            row_choices = matches.get(row["id"], [])
            choices, multiple, match_inventories, match_periods = (
                _choose_match_details(row_choices) if row_choices else ((None, None), False, None, None)
            )
            rows.append(_row(
                ws, row, declarations, accounts, signs, choices, multiple, discrepancies, meta_cache,
                match_inventories=match_inventories, match_periods=match_periods,
            ))
            known.add(row["id"])
        preceding_periods = {
            item["account_period"] for item in declarations
            if item["allow_preceding"] and request["since"] <= periods[item["account_period"]]["since"]
        }
        earlier_withheld = 0
        pending_matched = {rid for rid in matches if rid not in known and rid not in raw_rows}
        if preceding_periods and pending_matched and request["since"] > "0001-01-01":
            before_start = (date.fromisoformat(request["since"]) - timedelta(days=1)).isoformat()
            earlier_data = package_reports.query(
                ws, statement_register.ACCOUNTING, "transactions", until=before_start,
                boundary=request["boundary"], for_export=request["for_export"],
            )
            earlier_withheld = earlier_data["coverage"]["withheld"]
            for row in earlier_data["rows"]:
                rid = row["id"]
                if rid not in pending_matched or rid in known:
                    continue
                fields = row["fields"]
                if not wanted(_clean(fields.get("account")), _clean(fields.get("currency"))):
                    continue
                choices, multiple, match_inventories, match_periods = _choose_match_details(matches[rid])
                probe_cache = dict(meta_cache)
                built = _row(
                    ws, row, declarations, accounts, signs, choices, multiple, discrepancies, probe_cache,
                    match_inventories=match_inventories, match_periods=match_periods,
                )
                if (built["match"] == "matched"
                        and built["account_period"] in preceding_periods
                        and built["date"] is not None
                        and built["date"] < periods[built["account_period"]]["since"]):
                    if built["source"] in probe_cache:
                        meta_cache[built["source"]] = probe_cache[built["source"]]
                    rows.append(built)
                    known.add(rid)
        for rid, row in raw_rows.items():
            if rid in known:
                continue
            fields = row["fields"]
            if not wanted(_clean(fields.get("account")), _clean(fields.get("currency"))):
                continue
            day = row.get("date") or package_reports._day(fields.get("date"), "mdy")
            if day is None or day > request["until"]:
                continue
            in_window = request["since"] <= day <= request["until"]
            if not in_window and not preceding_periods:
                continue
            row_choices = matches.get(rid, [])
            choices, multiple, match_inventories, match_periods = (
                _choose_match_details(row_choices) if row_choices else ((None, None), False, None, None)
            )
            prepared = {
                **row, "table": row.get("table"), "date": day, "problems": row.get("problems") or [],
            }
            probe_cache = dict(meta_cache)
            built = _row(
                ws, prepared, declarations, accounts, signs, choices, multiple, discrepancies, probe_cache,
                match_inventories=match_inventories, match_periods=match_periods,
            )
            if not in_window and not (
                built["account_period"] in preceding_periods
                and day < periods[built["account_period"]]["since"]
            ):
                continue
            if built["source"] in probe_cache:
                meta_cache[built["source"]] = probe_cache[built["source"]]
            rows.append(built)
        missing = _missing(request, context["inventories"], reports, declarations, periods)
        rows.extend(_plug_rows(context.get("plugs") or [], periods, accounts, signs, meta_cache, ws))
        _sequence(rows, missing)
        rows = _sort_rows(rows)
        public_rows = [_public(row) for row in rows]
        visible_ids = {row["id"] for row in public_rows}
        transfer_states = transfer_matching.for_rows(ws, public_rows)
        for row in public_rows:
            row.update(transfer_states.get(row["id"]) or {
                "transfer_pair": None, "transfer_state": None, "transfer_account": None,
                "transfer_entity": None, "transfer_rivals": [],
            })
        item_states, unlinked_items = item_matching.for_rows(
            ws, public_rows, boundary=request["boundary"], for_export=request["for_export"],
            include_unlinked=selected_accounts is None or not request["for_export"],
        )
        items_withheld = 0
        statement_datasets = packages.capabilities(packages.get(ws, statement_register.PACKAGE)).get("datasets", {})
        if "items" in statement_datasets:
            items_withheld = package_reports.query(
                ws, statement_register.PACKAGE, "items",
                boundary=request["boundary"], for_export=request["for_export"],
            )["coverage"]["withheld"]
        extracted_numbers = item_matching.logged_numbers(ws)
        for row in public_rows:
            row["items"] = item_states.get(row["id"], [])
            row["check_number"] = extracted_numbers.get(row["id"])
        category_view = category_rules.projection(
            ws, boundary=request["boundary"], for_export=request["for_export"],
        )
        category_problems = [
            problem for problem in category_view["problems"]
            if problem.get("row") is None or problem.get("row") in visible_ids
        ]
        for row in public_rows:
            row["categories"] = {
                slot: category_view["categories"].get(row["id"], {}).get(slot)
                for slot in category_rules.CATEGORY_SLOTS
            }
            row["custom"] = {
                slot: category_view["custom"].get(row["id"], {}).get(slot)
                for slot in category_rules.CUSTOM_SLOTS
            }
        story_states, story_view = story_matching.for_rows(
            ws, public_rows, boundary=request["boundary"], for_export=request["for_export"],
        )
        for row in public_rows:
            row["stories"] = story_states.get(row["id"], [])
        rate_rows, rate_withheld = ({}, 0)
        if request.get("base") is not None:
            rate_rows, rate_withheld = base_currency.rates(
                ws, boundary=request["boundary"], for_export=request["for_export"],
            )
        for row in public_rows:
            row["base"] = (base_currency.convert(row, request["base"], rate_rows)
                           if request.get("base") is not None else None)
        for choices in rate_rows.values():
            for _, place in choices:
                loc = _locator(place)
                if loc is not None and loc.source_id not in meta_cache:
                    try:
                        meta_cache[loc.source_id] = sources.load_meta(ws, loc.source_id)
                    except (CollatorError, OSError, ValueError):
                        meta_cache[loc.source_id] = None
        visible_auxiliary = set(AUXILIARY_DATASETS)
        if items_withheld:
            visible_auxiliary.discard("items")
        if category_view["withheld"]:
            visible_auxiliary.difference_update({
                "category_taxonomy", "category_assignments", "custom_field_definitions",
                "custom_field_values", "custom_values",
            })
        if story_view["withheld"]:
            visible_auxiliary.discard("stories")
        if request.get("base") is not None and not rate_withheld:
            visible_auxiliary.add("fx_rates")
        boundaries = {value for value in (request["boundary"], "export" if request["for_export"] else None) if value}
        for name in sorted(visible_auxiliary):
            for binding in package_tables._bindings(ws, statement_register.PACKAGE, name).values():
                sid = binding["source"]
                if sid not in meta_cache:
                    try:
                        meta_cache[sid] = sources.load_meta(ws, sid)
                    except (CollatorError, OSError, ValueError):
                        meta_cache[sid] = None
        public_missing = [_public(entry) for entry in missing]
        public_missing.sort(key=lambda row: (row["account_period"], row["page"] is None, row["page"] or 0,
                                             row["sequence"] or 0, row["place"]))
        provenance = copy.deepcopy(register["provenance"])
        period_sources = {period["source"] for period in periods.values()}
        source_hashes = {
            row["id"]: row["sha256"] for row in provenance.get("sources") or []
            if allowed is None or row["id"] in period_sources
        }
        for sid, meta in meta_cache.items():
            if meta and not any(ws.profile.keeps_out(meta.get("fences", []), boundary) for boundary in boundaries):
                source_hashes[sid] = meta["sha256"]
        provenance["sources"] = [{"id": sid, "sha256": source_hashes[sid]} for sid in sorted(source_hashes)]
        output_request = {"since": request["since"], "until": request["until"]}
        if selected_accounts is not None:
            output_request["accounts"] = selected_accounts
        if request["inventories"] is not None:
            output_request["inventories"] = register["request"]["inventories"]
        if request.get("base") is not None:
            output_request["base"] = request["base"]
        if request["boundary"] is not None:
            output_request["boundary"] = request["boundary"]
        if request["for_export"]:
            output_request["for_export"] = True
        return {
            "schema": SCHEMA,
            "request": output_request,
            "order": ["account_period", "page", "sequence"],
            "entities": copy.deepcopy(register["entities"]),
            "accounts": copy.deepcopy(list(accounts.values())),
            "periods": copy.deepcopy(list(periods.values())),
            "gaps": [copy.deepcopy(gap) for gap in register["gaps"] if wanted(gap["account"], gap["currency"])],
            "rows": public_rows,
            "unaccounted_originals": public_missing,
            "unlinked_items": unlinked_items,
            "custom_fields": category_view["custom_fields"],
            "category_problems": category_problems,
            "stories": story_view["stories"],
            "problems": copy.deepcopy(register["problems"]),
            "story_problems": copy.deepcopy(story_view["problems"]),
            "coverage": {
                "visible": len(public_rows),
                "withheld": max(data["coverage"]["withheld"], earlier_withheld, register["coverage"]["withheld"],
                                category_view["withheld"], story_view["withheld"], rate_withheld, items_withheld),
                "matched": sum(row["match"] in ("matched", "report_only") for row in public_rows),
                "unmatched": sum(row["match"] == "unmatched" for row in public_rows),
                "no_inventory": sum(row["match"] == "no_inventory" for row in public_rows),
            },
            "provenance": provenance,
        }
