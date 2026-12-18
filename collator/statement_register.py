"""Account registration, statement periods, continuity checks, and coverage grids."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict, deque
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal

from . import (
    CollatorError, document_formats, originals_inventory, package_reports, package_tables, packages, receipts,
    records, sources, store, totals,
)
from .locators import SOURCE_ID_RE, parse
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.statement-register/0.1"
PACKAGE = "statement-ledger"
ACCOUNTING = "accounting"
ACCOUNT_TYPES = {"checking", "savings", "credit_card", "brokerage", "loan", "other"}
REQUEST_FIELDS = {"since", "until", "dataset", "inventories", "check", "boundary", "for_export"}
REGISTER_FIELDS = ("name", "type", "statement_sign", "entity", "institution", "number", "opened", "closed")
CHECK_RANK = {"failed": 0, "not_checked": 1, "unknown": 2, "passed": 3}


class RegisterError(CollatorError):
    """An invalid register request or unsupported installed package."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise RegisterError(code, message)


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _iso(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        _fail("invalid_date_range", label + " must be an ISO calendar date (YYYY-MM-DD).")
    try:
        date.fromisoformat(value)
    except ValueError:
        _fail("invalid_date_range", label + " must be a real ISO calendar date (YYYY-MM-DD).")
    return value


def _request(value):
    if not isinstance(value, dict):
        _fail("invalid_request", "Give the statement-register request as an object.")
    unknown = set(value) - REQUEST_FIELDS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    since = _iso(value.get("since"), "since")
    until = _iso(value.get("until"), "until")
    if since > until:
        _fail("invalid_date_range", "since must not follow until.")
    dataset = value.get("dataset", "transactions")
    if not isinstance(dataset, str) or not _clean(dataset):
        _fail("invalid_request", "dataset must be nonempty text.")
    inventories = value.get("inventories")
    if inventories is not None:
        if not isinstance(inventories, list) or any(not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid)
                                                   for sid in inventories):
            _fail("invalid_request", "inventories must be a list of exact registered source IDs.")
        if len(set(inventories)) != len(inventories):
            _fail("invalid_request", "inventories contains a repeated source ID.")
        inventories = sorted(inventories)
    check = value.get("check", False)
    if type(check) is not bool:
        _fail("invalid_request", "check must be true or false.")
    boundary = value.get("boundary")
    if boundary not in (None, "ai", "local"):
        _fail("invalid_boundary", "The read boundary must be ai or local when supplied.")
    for_export = value.get("for_export", False)
    if type(for_export) is not bool:
        _fail("invalid_request", "for_export must be true or false.")
    return {
        "since": since, "until": until, "dataset": dataset.strip(), "inventories": inventories,
        "check": check, "boundary": boundary, "for_export": for_export,
    }


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _problem(problems, code, message, *, account=None, currency=None, places=()):
    row = {"code": code, "message": message}
    if account is not None:
        row["account"] = account
    if currency is not None:
        row["currency"] = currency
    row["places"] = sorted(set(place for place in places if place))
    problems.append(row)


def _boundaries(request):
    return {value for value in (request["boundary"], "export" if request["for_export"] else None) if value}


def _source_meta(ws, sid, boundaries):
    try:
        meta = sources.load_meta(ws, sid)
    except (CollatorError, OSError, ValueError):
        return None, False
    if any(ws.profile.keeps_out(meta.get("fences", []), boundary) for boundary in boundaries):
        return None, True
    return meta, False


def _ledger_inventories(ws, dataset, catalog):
    """Every declared inventory of one Accounting dataset, whatever dates are in view."""
    found = []
    for entry in catalog["inventories"]:
        wanted = entry["request"] or {}
        if entry["state"] == "available" and (wanted.get("package"), wanted.get("dataset")) == (ACCOUNTING, dataset):
            plan, _ = originals_inventory._declaration(ws, wanted)
            if plan is not None:
                found.append({"entry": entry, "plan": plan, "request": wanted})
    return found


def _select_inventories(ws, request, boundaries, problems, catalog):
    entries = catalog["inventories"]
    by_id = {entry["inventory"]: entry for entry in entries}
    explicit = request["inventories"]
    selected = []
    withheld = catalog.get("withheld", 0)
    if explicit is not None:
        for sid in explicit:
            entry = by_id.get(sid)
            if entry is None:
                if boundaries:
                    withheld += 1
                else:
                    _problem(problems, "inventory_unavailable", "The selected originals inventory is not available.", places=[sid])
                continue
            selected.append(entry)
    else:
        for entry in entries:
            if entry["state"] != "available":
                continue
            inventory_request = entry["request"]
            if inventory_request["package"] != ACCOUNTING or inventory_request["dataset"] != request["dataset"]:
                continue
            if inventory_request["since"] <= request["until"] and inventory_request["until"] >= request["since"]:
                selected.append(entry)

    kept, metas = [], {}
    hidden_sources = set()
    known_period_ids = set()
    for entry in entries:
        if entry["state"] != "available" or entry["request"] is None:
            continue
        inventory_request = entry["request"]
        if inventory_request["package"] != ACCOUNTING or inventory_request["dataset"] != request["dataset"]:
            continue
        series_map = {item["series"]: item["identity"] for item in entry.get("accounts") or []}
        for period in entry.get("periods") or []:
            identity = series_map.get(period["series"]) or {}
            account, currency = _clean(identity.get("account")), _clean(identity.get("currency"))
            if account is None or currency is None or "\x1f" in account or "\x1f" in currency:
                continue
            source = period["source"]
            if source not in metas:
                meta, was_hidden = _source_meta(ws, source, boundaries)
                metas[source] = meta
                if was_hidden:
                    continue
            elif metas[source] is None:
                _, was_hidden = _source_meta(ws, source, boundaries)
                if was_hidden:
                    continue
            known_period_ids.add(_period_id(account, currency, source, period["since"], period["until"]))
    for entry in selected:
        inventory_request = entry["request"]
        if entry["state"] != "available" or inventory_request is None:
            _problem(problems, "inventory_unavailable", entry.get("reason") or "The originals inventory is not available.",
                     places=[entry["inventory"]])
            continue
        if inventory_request["package"] != ACCOUNTING or inventory_request["dataset"] != request["dataset"]:
            _problem(problems, "inventory_dataset_mismatch", "The selected inventory is for a different package or Accounting dataset.",
                     places=[entry["inventory"]])
            continue
        plan, read = originals_inventory._declaration(ws, inventory_request)
        if plan is None:
            _problem(problems, "inventory_unavailable", read["reason"], places=[entry["inventory"]])
            continue
        hidden = False
        for item in plan["sources"]:
            sid = item["source"]
            if sid not in metas:
                meta, was_hidden = _source_meta(ws, sid, boundaries)
                metas[sid] = meta
                if was_hidden:
                    hidden_sources.add(sid)
                    hidden = True
            elif metas[sid] is None:
                _, was_hidden = _source_meta(ws, sid, boundaries)
                if was_hidden:
                    hidden_sources.add(sid)
                    hidden = True
        if hidden:
            continue
        kept.append({"entry": entry, "plan": plan, "request": inventory_request})
    return kept, metas, withheld, hidden_sources, known_period_ids


def _layout(ws, plan, item):
    resolved = document_formats.apply(ws, item)
    layout = resolved.get("layout")
    if isinstance(layout, str):
        layout = (plan.get("layouts") or {}).get(layout)
    return resolved, layout if isinstance(layout, dict) else None


def _run_comparisons(ws, request, inventories, problems):
    if not request["check"]:
        return {}, defaultdict(deque), 0, 0, {}
    checks, views, reports = {}, defaultdict(deque), {}
    checked = 0
    withheld = 0
    for inventory in inventories:
        req = inventory["request"]
        sid = req["inventory"]
        try:
            report = package_reports.query(
                ws, req["package"], req["dataset"], req["report"], originals=sid,
                since=req["since"], until=req["until"], provisional=True,
                boundary=request["boundary"], for_export=request["for_export"],
            )
        except (CollatorError, OSError, ValueError) as error:
            _problem(problems, "comparison_failed", str(error), places=[sid])
            checks[sid] = {"status": "blocked"}
            continue
        checked += 1
        reports[sid] = report
        withheld = max(withheld, report.get("coverage", {}).get("withheld", 0))
        check = report.get("reconciliation") or {}
        checks[sid] = check
        series, _ = originals_inventory._series_view(inventory["plan"], check)
        for row in series:
            for period in row["periods"]:
                views[(sid, row["series"], period["source"], period["since"], period["until"])].append(period)
    return checks, views, checked, withheld, reports


def _period_id(account, currency, source, since, until):
    parts = (account, currency, source, since, until)
    if any(not isinstance(part, str) or "\x1f" in part for part in parts):
        _fail("invalid_series_identity", "Account period identity fields must be text without U+001F.")
    value = "\x1f".join(parts).encode("utf-8")
    return "ap-" + hashlib.sha256(value).hexdigest()[:12]


def _declares_balances(layout):
    controls = (layout or {}).get("controls") or {}
    return "opening" in controls and "closing" in controls


def _build_periods(ws, request, inventories, metas, checks, views, problems):
    periods = {}
    account_inventories = defaultdict(set)
    resolved_by_account = defaultdict(list)
    for inventory in inventories:
        plan = inventory["plan"]
        sid = inventory["request"]["inventory"]
        identities = {}
        for series, identity in plan["coverage"].items():
            account, currency = _clean(identity.get("account")), _clean(identity.get("currency"))
            if account is None or currency is None or "\x1f" in account or "\x1f" in currency:
                _problem(problems, "invalid_series_identity",
                         "A declared series needs valid account and currency values without U+001F.", places=[sid])
                continue
            identities[series] = (account, currency)
            account_inventories[(account, currency)].add(sid)
        for item in plan["sources"]:
            identity = identities.get(item["series"])
            if identity is None:
                continue
            account, currency = identity
            source, since, until = item["source"], item["since"], item["until"]
            meta = metas.get(source)
            if meta is None:
                _problem(problems, "source_unavailable", "A declared original is not registered.", account=account,
                         currency=currency, places=[source])
            try:
                resolved, layout = _layout(ws, plan, item)
            except (CollatorError, OSError, ValueError) as error:
                _problem(problems, "invalid_format", str(error), account=account, currency=currency, places=[source])
                resolved, layout = item, item.get("layout") if isinstance(item.get("layout"), dict) else None
            resolved_by_account[(account, currency)].append((source, resolved))
            identifier = _period_id(account, currency, source, since, until)
            item_use = item.get("use", "match")
            item_format = item.get("format")
            period = periods.get(identifier)
            if period is None:
                period = {
                    "account_period": identifier, "account": account, "currency": currency, "series": item["series"],
                    "inventories": [], "source": source,
                    "file_name": meta.get("original_name") if meta else None,
                    "source_state": "unknown", "failed_reasons": [], "since": since, "until": until,
                    "use": item_use, "format": item_format,
                    "opening": None, "closing": None,
                    "_declares_balances": _declares_balances(layout), "_controls": [], "_states": [],
                    "_formats": {item_format}, "_uses": {item_use}, "_inventories": {},
                }
                periods[identifier] = period
            else:
                if period["series"] != item["series"]:
                    _problem(problems, "period_series_conflict", "One account period is declared under different series names.",
                             account=account, currency=currency, places=[source])
                period["_formats"].add(item_format)
                if len(period["_formats"]) > 1:
                    _problem(problems, "period_format_conflict", "One account period names different document formats.",
                             account=account, currency=currency, places=[source])
                    period["format"] = None
                period["_uses"].add(item_use)
                if len(period["_uses"]) > 1:
                    _problem(problems, "period_use_conflict", "One account period declares conflicting uses.",
                             account=account, currency=currency, places=[source])
                    period["use"] = None
                period["_declares_balances"] |= _declares_balances(layout)
            status = (checks.get(sid) or {}).get("status") or "not_checked"
            period["_inventories"][sid] = status
            view_queue = views.get((sid, item["series"], source, since, until))
            view = view_queue.popleft() if view_queue else None
            if view is not None:
                period["_states"].append(view["source_state"])
                for failed in view.get("failed_sources") or []:
                    reason = _clean(failed.get("reason"))
                    if reason and reason not in period["failed_reasons"]:
                        period["failed_reasons"].append(reason)
                statement = view.get("statement_place")
                if statement:
                    period["_controls"].append(statement.get("control_checks") or {})
        for series, (account, currency) in identities.items():
            account_inventories[(account, currency)].add(sid)

    for period in periods.values():
        period["inventories"] = [
            {"inventory": inv_sid, "status": inv_status}
            for inv_sid, inv_status in sorted(period["_inventories"].items())
        ]
        if "failed" in period["_states"]:
            period["source_state"] = "failed"
        elif "read" in period["_states"]:
            period["source_state"] = "read"
        period["failed_reasons"].sort()
    return periods, account_inventories, resolved_by_account


def _control_values(details, key):
    values = defaultdict(list)
    for detail in details:
        raw = detail.get(key)
        if raw is None:
            continue
        amount = totals.amount(raw)
        identity = ("decimal", amount) if amount is not None else ("raw", str(raw))
        values[identity].append(raw)
    return values


def _control(period, key, problems):
    details = [checks[key] for checks in period["_controls"] if isinstance(checks.get(key), dict)]
    printed = _control_values(details, "printed")
    if len(printed) > 1:
        _problem(problems, "control_conflict", "One account period has conflicting printed " + key + " controls.",
                 account=period["account"], currency=period["currency"], places=[period["source"]])
        return None, details
    if not printed:
        return None, details
    places = sorted({place for detail in details for place in detail.get("places") or []})
    texts = next(iter(printed.values()))
    return {"printed": sorted(texts, key=str)[0], "places": places}, details


def _attach_balance_checks(periods, request, problems):
    for period in periods.values():
        opening = closing = None
        sum_check = {"state": "not_checked", "printed": None, "computed": None, "difference": None,
                     "plug": None, "adjusted": None, "difference_after_plug": None}
        if request["check"]:
            opening, _ = _control(period, "opening", problems)
            closing, details = _control(period, "closing", problems)
            period["opening"], period["closing"] = opening, closing
            if not period["_declares_balances"]:
                sum_check["state"] = "not_declared"
            else:
                sum_check["state"] = "not_computed"
                if closing is not None:
                    sum_check["printed"] = closing["printed"]
                    computed = _control_values(details, "computed")
                    if len(computed) == 1:
                        computed_text = sorted(next(iter(computed.values())), key=str)[0]
                        printed_value = totals.amount(closing["printed"])
                        computed_value = totals.amount(computed_text)
                        if printed_value is not None and computed_value is not None:
                            difference = totals.exact_sum([computed_value, printed_value.copy_negate()])
                            sum_check.update(
                                state="passed" if difference == 0 else "failed", computed=computed_text,
                                difference=format(difference, "f"),
                            )
                    elif len(computed) > 1:
                        _problem(problems, "control_conflict", "One account period has conflicting computed closing controls.",
                                 account=period["account"], currency=period["currency"], places=[period["source"]])
        period["checks"] = {
            "date_gap": {"state": "first_period", "previous": None, "missing_days": 0},
            "sum": sum_check,
            "previous_balance": {"state": "not_checked", "previous_closing": None, "opening": None, "difference": None},
        }


def _continuity(periods, request):
    by_account = defaultdict(list)
    for period in periods.values():
        by_account[(period["account"], period["currency"])].append(period)
    for members in by_account.values():
        members.sort(key=lambda row: (row["since"], row["until"], row["source"], row["account_period"]))
        frontier = []
        max_until = None
        for period in members:
            period_end = date.fromisoformat(period["until"])
            if not frontier:
                if request["check"]:
                    period["checks"]["previous_balance"]["state"] = "first_period"
                frontier = [period]
                max_until = period_end
                continue
            start = date.fromisoformat(period["since"])
            days = (start - max_until).days - 1
            state = "passed" if days == 0 else ("gap" if days > 0 else "overlap")
            previous = frontier[0] if len(frontier) == 1 else None
            period["checks"]["date_gap"] = {
                "state": state,
                "previous": previous["account_period"] if previous is not None else None,
                "missing_days": days,
            }
            if request["check"]:
                previous_check = period["checks"]["previous_balance"]
                previous_closing = (previous["closing"] or {}).get("printed") if previous is not None else None
                opening = (period["opening"] or {}).get("printed")
                previous_check.update(previous_closing=previous_closing, opening=opening)
                if state == "gap":
                    previous_check["state"] = "gap"
                elif previous is None or state == "overlap" or previous_closing is None or opening is None:
                    previous_check["state"] = "unknown"
                else:
                    prior_value, opening_value = totals.amount(previous_closing), totals.amount(opening)
                    if prior_value is None or opening_value is None:
                        previous_check["state"] = "unknown"
                    else:
                        difference = totals.exact_sum([opening_value, prior_value.copy_negate()])
                        previous_check.update(
                            state="passed" if difference == 0 else "failed", difference=format(difference, "f"),
                        )
            if period_end > max_until:
                frontier = [period]
                max_until = period_end
            elif period_end == max_until:
                frontier.append(period)


def _date_field(row, field, account, currency, problems):
    raw = _clean(row["fields"].get(field))
    if raw is None:
        return None
    value = package_reports._day(raw, "mdy")
    if value is None:
        _problem(problems, "invalid_" + field, "The account's " + field + " date is not a readable calendar day.",
                 account=account, currency=currency, places=[row.get("origin") or row.get("source")])
    return value


def _dropped_issues(data, code, problems):
    visible = {row["id"] for row in data.get("rows") or []}
    for issue in data.get("issues") or []:
        if issue.get("id") in visible:
            continue
        reasons = [str(reason) for reason in issue.get("reasons") or [] if reason]
        message = "; ".join(reasons) or "A register table row could not be read."
        _problem(problems, code, message, places=[issue.get("origin")])


def _entities(data, problems):
    grouped = defaultdict(list)
    for row in sorted(data["rows"], key=lambda value: value["id"]):
        entity = _clean(row["fields"].get("entity"))
        if entity is None:
            _problem(problems, "invalid_entity", "An entity row needs entity, name, and kind.",
                     places=[row.get("origin") or row.get("source")])
            continue
        grouped[entity].append(row)
    out = []
    for entity in sorted(grouped):
        members = grouped[entity]
        if len(members) > 1:
            _problem(problems, "duplicate_entity", "An entity ID has more than one visible registration row.",
                     places=[row.get("origin") or row.get("source") for row in members])
            out.append({"entity": entity, "name": None, "kind": None})
            continue
        row = members[0]
        name, kind = _clean(row["fields"].get("name")), _clean(row["fields"].get("kind"))
        if not name or not kind:
            _problem(problems, "invalid_entity", "An entity row needs entity, name, and kind.",
                     places=[row.get("origin") or row.get("source")])
            continue
        out.append({"entity": entity, "name": name, "kind": kind})
    return out


def _accounts(account_inventories, registrations, registrations_withheld, problems):
    grouped = defaultdict(list)
    for row in registrations["rows"]:
        account, currency = _clean(row["fields"].get("account")), _clean(row["fields"].get("currency"))
        if not account or not currency or "\x1f" in account or "\x1f" in currency:
            _problem(problems, "invalid_account",
                     "An account registration row needs valid account and currency values without U+001F.",
                     account=account if account and "\x1f" not in account else None,
                     currency=currency if currency and "\x1f" not in currency else None,
                     places=[row.get("origin") or row.get("source")])
            continue
        grouped[(account, currency)].append(row)
    out = []
    for account, currency in sorted(account_inventories):
        row = {
            "account": account, "currency": currency, "registered": False,
            **{key: None for key in REGISTER_FIELDS},
            "inventories": sorted(account_inventories[(account, currency)]),
        }
        members = grouped.get((account, currency), [])
        if not members:
            row["registered"] = None if registrations_withheld else False
            out.append(row)
            continue
        row["registered"] = True
        if len(members) > 1:
            _problem(problems, "duplicate_account", "An account and currency pair has more than one visible registration row.",
                     account=account, currency=currency,
                     places=[member.get("origin") or member.get("source") for member in members])
            out.append(row)
            continue
        member = members[0]
        fields = member["fields"]
        places = [member.get("origin") or member.get("source")]
        row["name"] = _clean(fields.get("name"))
        account_type = _clean(fields.get("type"))
        if account_type in ACCOUNT_TYPES:
            row["type"] = account_type
        else:
            _problem(problems, "invalid_account_type", "The account type must be checking, savings, credit_card, brokerage, loan, or other.",
                     account=account, currency=currency, places=places)
        sign = totals.amount(fields.get("statement_sign"))
        if sign in (Decimal(1), Decimal(-1)):
            row["statement_sign"] = "1" if sign == 1 else "-1"
        else:
            _problem(problems, "invalid_statement_sign", "The account's statement_sign must be 1 or -1.",
                     account=account, currency=currency, places=places)
        for key in ("entity", "institution", "number"):
            row[key] = _clean(fields.get(key))
        row["opened"] = _date_field(member, "opened", account, currency, problems)
        row["closed"] = _date_field(member, "closed", account, currency, problems)
        if row["opened"] and row["closed"] and row["opened"] > row["closed"]:
            _problem(problems, "invalid_account_window", "The account's opened date follows its closed date.",
                     account=account, currency=currency, places=places)
            row["opened"] = None
            row["closed"] = None
        out.append(row)
    return out


def _sign_conflicts(accounts, resolved_by_account, problems):
    signs = {(row["account"], row["currency"]): row["statement_sign"] for row in accounts}
    seen = set()
    for key, declarations in resolved_by_account.items():
        statement_sign = signs.get(key)
        if statement_sign is None:
            continue
        for source, resolved in declarations:
            amount_sign = resolved.get("amount_sign", 1)
            if type(amount_sign) is not int or amount_sign not in (-1, 1):
                marker = (key, source, "invalid")
                if marker not in seen:
                    _problem(problems, "invalid_source_sign", "A source amount_sign must be 1 or -1.",
                             account=key[0], currency=key[1], places=[source])
                    seen.add(marker)
                continue
            marker = (key, source, amount_sign, statement_sign)
            if str(amount_sign) != statement_sign and marker not in seen:
                _problem(problems, "sign_conflict", "The account statement_sign and the source amount_sign disagree.",
                         account=key[0], currency=key[1], places=[source])
                seen.add(marker)


def _gap(account, currency, kind, since, until, after=None, before=None):
    days = (until - since).days + 1
    return {
        "account": account, "currency": currency, "class": kind, "since": since.isoformat(), "until": until.isoformat(),
        "days": days,
        "after_period": after, "before_period": before,
    }


def _expected_window(account, request):
    start, end = date.fromisoformat(request["since"]), date.fromisoformat(request["until"])
    if account["opened"]:
        start = max(start, date.fromisoformat(account["opened"]))
    if account["closed"]:
        end = min(end, date.fromisoformat(account["closed"]))
    return (start, end) if start <= end else (None, None)


def _gaps(accounts, periods, request):
    by_account = defaultdict(list)
    for period in periods:
        by_account[(period["account"], period["currency"])].append(period)
    out = []
    for account in accounts:
        key = (account["account"], account["currency"])
        start, end = _expected_window(account, request)
        if start is None:
            continue
        members = []
        for period in by_account.get(key, []):
            lo = max(start, date.fromisoformat(period["since"]))
            hi = min(end, date.fromisoformat(period["until"]))
            if lo <= hi:
                members.append((lo, hi, period))
        members.sort(key=lambda value: (value[0], value[1], value[2]["account_period"]))
        if not members:
            out.append(_gap(key[0], key[1], "no_statements", start, end))
            continue
        cursor = start
        last = None
        for lo, hi, period in members:
            if lo > cursor:
                kind = "prior_to" if last is None else "gap"
                out.append(_gap(key[0], key[1], kind, cursor, lo - timedelta(days=1),
                                after=last and last["account_period"], before=period["account_period"]))
            if last is None or hi > date.fromisoformat(last["until"]):
                last = period
            cursor = max(cursor, hi + timedelta(days=1))
        if cursor <= end:
            out.append(_gap(key[0], key[1], "after", cursor, end, after=last and last["account_period"]))
    out.sort(key=lambda row: (row["account"], row["currency"], row["since"], row["class"]))
    return out


def _months(request):
    start, end = date.fromisoformat(request["since"]), date.fromisoformat(request["until"])
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        following = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)
        yield cursor.strftime("%Y-%m"), max(start, cursor), min(end, following - timedelta(days=1))
        cursor = following


def _cell_checks(periods):
    states = []
    for period in periods:
        for name, check in period["checks"].items():
            state = check["state"]
            if state == "passed_with_plug":
                state = "passed"
            elif name == "date_gap" and state == "first_period" or name == "previous_balance" and state == "first_period":
                state = "passed"
            elif state in ("gap", "overlap"):
                state = "failed"
            elif state not in CHECK_RANK:
                state = "unknown"
            states.append(state)
    if not states:
        return None
    return min(states, key=lambda state: CHECK_RANK[state])


def _grid(accounts, periods, request):
    months = list(_months(request))
    by_account = defaultdict(list)
    for period in periods:
        by_account[(period["account"], period["currency"])].append(period)
    rows = []
    for account in accounts:
        key = (account["account"], account["currency"])
        cells = []
        for month, month_start, month_end in months:
            start, end = _expected_window(account, request)
            start, end = max(start, month_start) if start else None, min(end, month_end) if end else None
            members = [period for period in by_account.get(key, [])
                       if date.fromisoformat(period["since"]) <= month_end
                       and date.fromisoformat(period["until"]) >= month_start]
            if start is None or start > end:
                coverage = "outside"
            else:
                days = set()
                for period in members:
                    lo = max(start, date.fromisoformat(period["since"]))
                    hi = min(end, date.fromisoformat(period["until"]))
                    for ordinal in range(lo.toordinal(), hi.toordinal() + 1):
                        days.add(ordinal)
                expected = (end - start).days + 1
                coverage = "covered" if len(days) == expected else ("partial" if days else "missing")
            cells.append({
                "month": month, "coverage": coverage,
                "account_periods": [period["account_period"] for period in members],
                "checks": _cell_checks(members),
            })
        rows.append({"account": key[0], "currency": key[1], "cells": cells})
    return {"months": [month for month, _, _ in months], "rows": rows}


def _lock_head(value):
    try:
        head = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        head = None
    if not isinstance(head, dict) or set(head) not in (
            {"changes", "last_line_sha256"}, {"changes", "last_line_sha256", "sources_sha256"}):
        raise ValueError("record_head must be the register's record_head JSON object.")
    changes = head["changes"]
    last = head["last_line_sha256"]
    if type(changes) is not int or changes < 0 or (
            changes == 0 and last is not None) or (
            changes > 0 and (not isinstance(last, str) or not re.fullmatch(r"[0-9a-f]{64}", last))):
        raise ValueError("record_head is not a valid register record head.")
    out = {"changes": changes, "last_line_sha256": last}
    if "sources_sha256" in head:
        digest = head["sources_sha256"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("record_head is not a valid register record head.")
        out["sources_sha256"] = digest
    return out


def _head_at(ws, count):
    if count == 0:
        return {"changes": 0, "last_line_sha256": None}
    if not ws.records_log.is_file():
        return None
    seen = 0
    with ws.records_log.open("rb") as stream:
        for raw in stream:
            if not raw.strip():
                continue
            seen += 1
            if seen == count:
                return {"changes": count, "last_line_sha256": hashlib.sha256(raw.rstrip(b"\n")).hexdigest()}
    return None


def _relevant_datasets(dataset):
    return {
        (ACCOUNTING, dataset), (PACKAGE, "accounts"),
        (PACKAGE, "entities"), (PACKAGE, "plugs"),
    }


def _sources_snapshot(metas, relevant):
    """Fingerprint exactly these relevant sources, as they stand."""
    relevant_ids = set(relevant["sources"])
    relevant_metas = [meta for meta in metas if meta["id"] in relevant_ids]
    relevant_metas.sort(key=lambda meta: meta["id"])
    missing = sorted(relevant_ids - {meta["id"] for meta in metas})
    snapshot = {"sources": relevant_metas}
    if missing:
        # An exact locator can precede registration. Its later arrival or fence must change the head.
        snapshot["unregistered_sources"] = missing
    return receipts.seal_digest(snapshot)


def _earlier_sources_snapshot(ws, dataset, metas):
    """The fingerprint a lock made before 0.38.0 holds: every source that is no table, and the bound tables."""
    bound = {
        binding["source"]
        for package, name in _relevant_datasets(dataset)
        for binding in package_tables._bindings(ws, package, name).values()
    }
    return receipts.seal_digest({"sources": sorted(
        (meta for meta in metas if not meta.get("table") or meta["id"] in bound), key=lambda meta: meta["id"])})


def _read_sources_journal(ws):
    path = store.journal_path(ws)
    if not path.is_file():
        return []
    entries = []
    try:
        with path.open("r", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
    except OSError:
        return []
    return entries


def _relevant_inputs(ws, request, inventories, extra_datasets=()):
    sources_in = {inventory["request"]["inventory"] for inventory in inventories}
    format_packages = {ACCOUNTING, PACKAGE}
    for inventory in inventories:
        plan = inventory["plan"]
        for item in plan["sources"]:
            sources_in.add(item["source"])
            fmt = item.get("format")
            if isinstance(fmt, str):
                try:
                    pkg_name, _, _ = document_formats.reference(fmt)
                    format_packages.add(pkg_name)
                except CollatorError:
                    prefix = fmt.partition("@")[0].strip()
                    if prefix:
                        format_packages.add(prefix)
        for role in ("through", "publication"):
            extra = plan.get(role)
            if isinstance(extra, dict) and isinstance(extra.get("source"), str):
                sources_in.add(extra["source"])
    datasets = _relevant_datasets(request["dataset"]) | set(extra_datasets)
    tables_in = set()
    bindings_in = defaultdict(list)
    for package, dataset in datasets:
        for table, binding in package_tables._bindings(ws, package, dataset).items():
            tables_in.add(table)
            bindings_in[table].append(binding)
            sources_in.add(binding["source"])
    records_in = set()
    if tables_in:
        store.sync(ws)
        with closing(store.connect(ws)) as con:
            for table in sorted(tables_in):
                lo, hi = table + "/", table + "0"
                for src, dst in con.execute(
                    "select src, dst from rels where (src >= ? and src < ?) or (dst >= ? and dst < ?)",
                    (lo, hi, lo, hi),
                ):
                    for endpoint in (src, dst):
                        base = str(endpoint or "").split("#", 1)[0]
                        if SOURCE_ID_RE.fullmatch(base):
                            sources_in.add(base)
                        elif base and not base.startswith("label:") and base.partition("/")[0] not in tables_in:
                            records_in.add(base)
                for rec in store.table_rows(ws, table, con):
                    for binding in bindings_in.get(table) or [None]:
                        fields = rec.get("fields") or {}
                        if binding is None:
                            source_place = fields.get("source_place")
                        elif "source_place" in binding["constants"]:
                            source_place = binding["constants"]["source_place"]
                        elif "source_place" in binding["mapping"]:
                            source_place = fields.get(binding["mapping"]["source_place"])
                        else:
                            source_place = fields.get("source_place")
                        if isinstance(source_place, str) and source_place.strip():
                            try:
                                loc = parse(source_place.strip())
                            except (CollatorError, ValueError):
                                loc = None
                            if loc is not None and SOURCE_ID_RE.fullmatch(loc.source_id):
                                sources_in.add(loc.source_id)
                    for ref in rec.get("references") or ():
                        for sid in ref.get("sources") or ():
                            if isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid):
                                sources_in.add(sid)
                    for ev in rec.get("evidence") or ():
                        at = (ev or {}).get("at")
                        if isinstance(at, str):
                            sid = at.split("#", 1)[0]
                            if SOURCE_ID_RE.fullmatch(sid):
                                sources_in.add(sid)
    return {
        "sources": sources_in, "tables": tables_in, "datasets": datasets,
        "packages": format_packages, "records": records_in,
    }


def _touches_relevant(item, relevant):
    if not isinstance(item, str) or not item:
        return False
    base = item.split("#", 1)[0]
    if base in relevant["sources"] or base in relevant["records"]:
        return True
    table, sep, _ = base.partition("/")
    return bool(sep and table in relevant["tables"])


def _rel_index(entries):
    out = {}
    for entry in entries:
        if entry.get("op") == "relate" and entry.get("record"):
            out[entry["record"]] = (entry.get("from"), entry.get("to"))
    return out


def _relevant_change(entry, relevant, rel_by_id=None):
    op = entry.get("op")
    if op == "row":
        return entry.get("table") in relevant["tables"]
    if op == "fence":
        record = str(entry.get("record") or "")
        return record.partition("/")[0] in relevant["tables"] or record in relevant["records"]
    if op == "table":
        return str(entry.get("record") or "").removeprefix("table:") in relevant["tables"]
    if op == "package_table":
        return (entry.get("package"), entry.get("dataset")) in relevant["datasets"]
    if op == "package":
        return entry.get("record") in {"package:" + name for name in relevant["packages"]}
    if op in ("source_version", "source_fence"):
        return entry.get("record") in relevant["sources"] or entry.get("supersedes") in relevant["sources"]
    if op == "fence_policy":
        return True
    if op == "document_edition":
        parts = str(entry.get("record") or "").split(":")
        if len(parts) >= 4 and (parts[1], parts[3]) in relevant["datasets"]:
            return True
        members = set(entry.get("members") or ())
        if entry.get("source"):
            members.add(entry["source"])
        return bool(members & relevant["sources"])
    if op == "package_originals":
        parts = str(entry.get("record") or "").split(":")
        return len(parts) >= 4 and (parts[1], parts[3]) in relevant["datasets"]
    if op == "relate":
        return _touches_relevant(entry.get("from"), relevant) or _touches_relevant(entry.get("to"), relevant)
    if op in ("unrelate", "confirm"):
        endpoints = (rel_by_id or {}).get(entry.get("record"))
        if endpoints is None:
            return False
        return _touches_relevant(endpoints[0], relevant) or _touches_relevant(endpoints[1], relevant)
    if op == "lead_judge":
        for verdict in entry.get("verdicts") or ():
            link = verdict.get("link") or ()
            if len(link) >= 3 and (_touches_relevant(link[1], relevant) or _touches_relevant(link[2], relevant)):
                return True
        return False
    if op in ("add_evidence", "remove_evidence", "update", "retire"):
        return _touches_relevant(entry.get("record"), relevant)
    return False


def _non_log_source_change_after_lock(lock_row, head, entries, relevant, journal, metas_by_id):
    """Detect sources.add_paths / reread after a legacy 2-key lock CSV import."""
    if not lock_row or not lock_row.get("origin"):
        return False
    lock_source = lock_row.get("source")
    lock_table = lock_row.get("table")
    if not lock_source or not lock_table:
        return False
    imported_after_head = any(
        e.get("op") == "table" and e.get("record") == "table:" + lock_table and e.get("source") == lock_source
        for e in entries[head["changes"]:]
    )
    if not imported_after_head:
        return False
    lock_idx = None
    for idx, item in enumerate(journal):
        if item.get("id") == lock_source:
            lock_idx = idx
    if lock_idx is None:
        return False
    for item in journal[lock_idx + 1:]:
        sid = item.get("id")
        why = item.get("why")
        meta = metas_by_id.get(sid)
        if meta is None:
            continue
        if sid in relevant["sources"] and not meta.get("table") and why in (
                "added", "read", "read again", "named", "supersedes", "superseded"):
            return True
        if sid in relevant["sources"] and why == "read again":
            return True
    return False


def _changed_since_lock(ws, head, entries, relevant, *, sources_stand=None, lock_row=None,
                        rel_by_id=None, journal=None, metas_by_id=None):
    if "sources_sha256" in head:
        if sources_stand is not None and not sources_stand(head["sources_sha256"]):
            return True
    elif _non_log_source_change_after_lock(
        lock_row, head, entries, relevant, journal or (), metas_by_id or {},
    ):
        return True
    log_part = {"changes": head["changes"], "last_line_sha256": head["last_line_sha256"]}
    if receipts.log_head(ws) == log_part:
        return False
    if _head_at(ws, head["changes"]) != log_part:
        return True
    if rel_by_id is None:
        rel_by_id = _rel_index(entries)
    return any(_relevant_change(entry, relevant, rel_by_id) for entry in entries[head["changes"]:])


def _locks(ws, rows, periods, known_period_ids, entries, relevant, problems, *,
           sources_stand=None, journal=None, metas_by_id=None):
    grouped = defaultdict(list)
    for row in rows:
        identifier = _clean(row["fields"].get("account_period"))
        if not identifier:
            _problem(problems, "invalid_period_lock", "A period lock needs an account_period.",
                     places=[row.get("origin") or row.get("source")])
            continue
        grouped[identifier].append(row)
    rel_by_id = _rel_index(entries) if grouped else {}
    for identifier, members in grouped.items():
        places = [row.get("origin") or row.get("source") for row in members]
        period = periods.get(identifier)
        if period is None:
            if identifier not in known_period_ids:
                _problem(problems, "unknown_account_period", "A period lock names no known account period.", places=places)
            continue
        if len(members) != 1:
            _problem(problems, "duplicate_period_lock", "An account period has more than one visible lock row.", places=places)
            continue
        row = members[0]
        fields = row["fields"]
        try:
            head = _lock_head(fields.get("record_head"))
            locked_by, why = _clean(fields.get("locked_by")), _clean(fields.get("why"))
            locked_on = package_reports._day(fields.get("locked_on"), "mdy")
            if locked_by is None or why is None or locked_on is None:
                raise ValueError("A lock needs locked_by, locked_on, and why.")
        except ValueError as error:
            _problem(problems, "invalid_period_lock", str(error), places=places)
            continue
        period["lock"] = {
            "locked_by": locked_by, "locked_on": locked_on, "record_head": head, "why": why,
        }
        period["changed_since_lock"] = _changed_since_lock(
            ws, head, entries, relevant,
            sources_stand=sources_stand, lock_row=row,
            rel_by_id=rel_by_id, journal=journal, metas_by_id=metas_by_id,
        )


def _plugs(rows, periods, known_period_ids, problems, *, withheld=0):
    grouped = defaultdict(list)
    counts = {}
    for row in rows:
        identifier = _clean(row["fields"].get("account_period"))
        plug = _clean(row["fields"].get("plug"))
        if plug:
            counts[plug] = counts.get(plug, 0) + 1
        if not identifier:
            _problem(problems, "invalid_plug", "A plug needs an account_period.",
                     places=[row.get("origin") or row.get("source")])
            continue
        grouped[identifier].append(row)
    context = []
    for identifier, members in grouped.items():
        places = [row.get("origin") or row.get("source") for row in members]
        period = periods.get(identifier)
        if period is None:
            if identifier not in known_period_ids:
                _problem(problems, "unknown_account_period", "A plug names no known account period.", places=places)
            continue
        details = []
        amounts = []
        complete = not withheld
        for row in members:
            fields = row["fields"]
            plug = _clean(fields.get("plug"))
            amount = totals.amount(fields.get("amount"))
            currency = _clean(fields.get("currency"))
            reason, reviewer = _clean(fields.get("reason")), _clean(fields.get("reviewer"))
            row_problems = []
            if not plug or counts.get(plug) != 1:
                row_problems.append("A plug needs a unique nonempty plug ID.")
            if amount is None:
                row_problems.append("A plug needs an exact decimal amount.")
            if currency != period["currency"]:
                row_problems.append("A plug currency must equal its account period currency.")
            if reason is None or reviewer is None:
                row_problems.append("A plug needs a reason and reviewer.")
            if row_problems:
                complete = False
                for message in row_problems:
                    _problem(problems, "invalid_plug", message, account=period["account"],
                             currency=period["currency"], places=[row.get("origin") or row.get("source")])
            else:
                amounts.append(amount)
            detail = {
                "plug": plug, "amount": format(amount, "f") if amount is not None else None,
                "currency": currency, "reason": reason, "reviewer": reviewer,
            }
            details.append(detail)
            context.append({"row": row, "period": identifier, "detail": detail, "problems": row_problems})
        total = totals.exact_sum(amounts) if complete and amounts else None
        period["plug"] = {
            "amount": format(total, "f") if total is not None else None,
            "currency": period["currency"], "plugs": details,
        }
        check = period["checks"]["sum"]
        check["plug"] = format(total, "f") if total is not None else None
        if total is not None and check["state"] in ("passed", "failed"):
            printed, computed = totals.amount(check["printed"]), totals.amount(check["computed"])
            if printed is not None and computed is not None:
                adjusted = totals.exact_sum([computed, total])
                difference = totals.exact_sum([adjusted, printed.copy_negate()])
                check.update(
                    state="passed_with_plug" if difference == 0 else "failed",
                    adjusted=format(adjusted, "f"), difference_after_plug=format(difference, "f"),
                )
    return context


def _public_period(period):
    return {key: value for key, value in period.items() if not key.startswith("_")}


def _read(ws, request, provenance_datasets=()):
    """Build a normalized register request under the caller's shared read lock."""
    statement_package = packages.get(ws, PACKAGE)
    accounting = packages.get(ws, ACCOUNTING)
    required = statement_package.get("requires", {}).get(ACCOUNTING)
    if required is not None and accounting["version"] != required:
        _fail("unsupported_package", "This register requires Accounting " + required + "; the installed version is "
              + accounting["version"] + ".")
    capabilities = packages.capabilities(statement_package).get("datasets", {})
    if not {"entities", "accounts"} <= capabilities.keys():
        _fail("unsupported_package", "The installed statement-ledger package does not expose entities and accounts.")
    problems = []
    boundaries = _boundaries(request)
    catalog = originals_inventory.catalog(ws, boundary=request["boundary"], for_export=request["for_export"])
    inventories, metas, withheld, hidden_sources, known_period_ids = _select_inventories(
        ws, request, boundaries, problems, catalog,
    )
    checks, views, checked, transaction_withheld, reports = _run_comparisons(ws, request, inventories, problems)
    periods_by_id, account_inventories, resolved = _build_periods(
        ws, request, inventories, metas, checks, views, problems,
    )
    known_period_ids |= periods_by_id.keys()
    periods = [
        period for period in periods_by_id.values()
        if period["since"] <= request["until"] and period["until"] >= request["since"]
    ]
    _attach_balance_checks(periods_by_id, request, problems)
    _continuity(periods_by_id, request)
    entity_data = package_reports.query(
        ws, PACKAGE, "entities", boundary=request["boundary"], for_export=request["for_export"],
    )
    account_data = package_reports.query(
        ws, PACKAGE, "accounts", boundary=request["boundary"], for_export=request["for_export"],
    )
    _dropped_issues(entity_data, "invalid_entity", problems)
    _dropped_issues(account_data, "invalid_account", problems)
    entities = _entities(entity_data, problems)
    accounts = _accounts(account_inventories, account_data, account_data["coverage"]["withheld"], problems)
    _sign_conflicts(accounts, resolved, problems)
    public_periods = [_public_period(period) for period in periods]
    public_periods.sort(key=lambda row: (row["account"], row["currency"], row["since"], row["until"],
                                         row["source"], row["account_period"]))
    for period in public_periods:
        period["lock"] = None
        period["changed_since_lock"] = None
        period["plug"] = None
    period_map = {period["account_period"]: period for period in public_periods}
    empty_data = {"rows": [], "issues": [], "coverage": {"withheld": 0}}
    lock_data = package_reports.query(
        ws, PACKAGE, "period_locks", boundary=request["boundary"], for_export=request["for_export"],
    ) if "period_locks" in capabilities else empty_data
    plug_data = package_reports.query(
        ws, PACKAGE, "plugs", boundary=request["boundary"], for_export=request["for_export"],
    ) if "plugs" in capabilities else empty_data
    _dropped_issues(lock_data, "invalid_period_lock", problems)
    _dropped_issues(plug_data, "invalid_plug", problems)
    plug_context = _plugs(
        plug_data["rows"], period_map, known_period_ids, problems,
        withheld=plug_data["coverage"]["withheld"],
    )
    all_metas = sources.list_sources(ws)
    sources_sha256 = {}
    if provenance_datasets:
        # A ledger's head covers what that response was made from, its auxiliary tables included.
        sources_sha256["response"] = _sources_snapshot(
            all_metas, _relevant_inputs(ws, request, inventories, provenance_datasets))
    if lock_data["rows"] or not provenance_datasets:
        # A lock stores the register's head, so that head covers the whole ledger's inputs: every declared inventory,
        # whatever dates or permissions are in view. A neighboring statement counts, since balances carry over.
        relevant = _relevant_inputs(ws, request, _ledger_inventories(
            ws, request["dataset"], originals_inventory.catalog(ws) if boundaries else catalog))
        sources_sha256["ledger"] = _sources_snapshot(all_metas, relevant)
    if lock_data["rows"]:
        def sources_stand(locked):
            if locked != sources_sha256["ledger"] and "earlier" not in sources_sha256:
                sources_sha256["earlier"] = _earlier_sources_snapshot(ws, request["dataset"], all_metas)
            return locked in (sources_sha256["ledger"], sources_sha256.get("earlier"))

        entries = records.read_log(ws)
        journal = _read_sources_journal(ws)
        metas_by_id = {meta["id"]: meta for meta in all_metas}
        _locks(
            ws, lock_data["rows"], period_map, known_period_ids, entries, relevant, problems,
            sources_stand=sources_stand, journal=journal, metas_by_id=metas_by_id,
        )
    gaps = _gaps(accounts, public_periods, request)
    grid = _grid(accounts, public_periods, request)
    unique_problems = {_canonical(problem): problem for problem in problems}
    problem_list = [unique_problems[key] for key in sorted(unique_problems)]
    source_rows = []
    seen_sources = set()
    for sid in sorted({period["source"] for period in public_periods}):
        meta = metas.get(sid)
        if meta:
            source_rows.append({"id": sid, "sha256": meta["sha256"]})
            seen_sources.add(sid)
    for row in lock_data["rows"] + plug_data["rows"]:
        sid = row.get("source")
        if not sid or sid in seen_sources:
            continue
        try:
            meta = sources.load_meta(ws, sid)
        except (CollatorError, OSError, ValueError):
            continue
        source_rows.append({"id": sid, "sha256": meta["sha256"]})
        seen_sources.add(sid)
    source_rows.sort(key=lambda row: row["id"])
    withheld += len(hidden_sources) + transaction_withheld
    withheld += entity_data["coverage"]["withheld"] + account_data["coverage"]["withheld"]
    withheld += lock_data["coverage"]["withheld"] + plug_data["coverage"]["withheld"]
    record_head = {**receipts.log_head(ws), "sources_sha256": sources_sha256.get("response") or sources_sha256["ledger"]}
    output_request = {
        "since": request["since"], "until": request["until"], "dataset": request["dataset"],
        "inventories": sorted(inventory["request"]["inventory"] for inventory in inventories),
        "check": request["check"],
    }
    if request["boundary"] is not None:
        output_request["boundary"] = request["boundary"]
    if request["for_export"]:
        output_request["for_export"] = True
    result = {
        "schema": SCHEMA,
        "request": output_request,
        "entities": entities, "accounts": accounts, "periods": public_periods,
        "gaps": gaps, "grid": grid, "problems": problem_list,
        "coverage": {
            "inventories": len(inventories), "periods": len(public_periods), "checked": checked,
            "withheld": withheld,
        },
        "provenance": {
            "record_head": record_head,
            "packages": [packages.reference(accounting), packages.reference(statement_package)],
            "sources": source_rows,
        },
    }
    return result, {"inventories": inventories, "reports": reports, "plugs": plug_context}


def register(ws, supplied_request) -> dict:
    """Read the selected declarations once, optionally reconciling each under the caller's boundaries."""
    request = _request(supplied_request)
    if assistant_mode():
        _fail("person_only", "Only the person can read the statement register in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        result, _ = _read(ws, request)
        return result
