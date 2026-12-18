"""Exact daily statement balances and Accounting monthly cashflow."""
from __future__ import annotations

import copy
import json
from collections import defaultdict
from datetime import date, timedelta

from . import (
    CollatorError, document_formats, package_reports, package_tables, reconciliation, statement_ledger,
    statement_register, totals,
)
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.daily-balances/0.1"


class DailyBalanceError(CollatorError):
    """An invalid daily-balance request."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _days(start, end):
    day = date.fromisoformat(start)
    last = date.fromisoformat(end)
    while day <= last:
        yield day.isoformat()
        if day == last:
            break
        day += timedelta(days=1)


def _zero_safe(value):
    return value.copy_abs() if value == 0 else value


def _matched(period):
    statuses = [row["status"] for row in period["inventories"]]
    return bool(statuses) and all(status == "matched" for status in statuses)


def _period_declarations(ws, periods):
    """Read resolved source signs and allow_preceding_entries for each selected period."""
    info = {
        identifier: {"signs": set(), "invalid_sign": False, "allow_preceding": False, "preceding_inventories": {}}
        for identifier in periods
    }
    inventory_ids = sorted({
        item["inventory"]
        for period in periods.values()
        for item in period.get("inventories") or []
        if item.get("inventory")
    })
    for sid in inventory_ids:
        try:
            _, path = reconciliation._file(ws, sid, ())
            plan = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=reconciliation._distinct)
        except (CollatorError, OSError, UnicodeError, ValueError):
            for identifier, period in periods.items():
                if any(item.get("inventory") == sid for item in period.get("inventories") or []):
                    info[identifier]["invalid_sign"] = True
            continue
        coverage = plan.get("coverage") or {}
        plan_since = plan.get("since")
        for item in plan.get("sources") or []:
            identity = coverage.get(item.get("series"), {})
            account = statement_ledger._clean(identity.get("account"))
            currency = statement_ledger._clean(identity.get("currency"))
            if account is None or currency is None:
                continue
            identifier = statement_register._period_id(
                account, currency, item["source"], item["since"], item["until"],
            )
            if identifier not in info:
                continue
            try:
                resolved = document_formats.apply(ws, item)
            except (CollatorError, OSError, ValueError):
                info[identifier]["invalid_sign"] = True
                continue
            amount_sign = resolved.get("amount_sign", 1)
            if type(amount_sign) is int and amount_sign in (-1, 1):
                info[identifier]["signs"].add(str(amount_sign))
            else:
                info[identifier]["invalid_sign"] = True
            if resolved.get("allow_preceding_entries", False) is True:
                info[identifier]["allow_preceding"] = True
                if isinstance(plan_since, str):
                    info[identifier]["preceding_inventories"][sid] = plan_since
    return info


def _sign(account, rows, decl):
    if decl.get("invalid_sign"):
        return None
    source_signs = decl.get("signs") or set()
    if len(source_signs) != 1:
        return None
    source_sign = next(iter(source_signs))
    registered = account.get("registered")
    if registered is None:
        return None
    if registered is True:
        if account.get("statement_sign") != source_sign:
            return None
        sign = source_sign
    else:
        sign = source_sign
    for row in rows:
        row_sign = row.get("statement_sign")
        if row_sign is not None and row_sign != sign:
            return None
    return sign


def _unknown_day(account, day, period_id):
    return {
        "account": account["account"], "currency": account["currency"], "date": day,
        "account_period": period_id, "statement_balance": None, "balance": None,
        "inflows": None, "outflows": None, "entries": None, "statement_sign": None, "state": "unknown",
    }


def _member_statement_amount(row, sign):
    amount = totals.amount(row.get("amount"))
    if amount is None:
        return None
    expected = _zero_safe(amount if sign == "1" else amount.copy_negate())
    raw_statement = row.get("statement_amount")
    if raw_statement is None:
        return expected
    stated = totals.amount(raw_statement)
    if stated is None or stated != expected:
        return None
    return _zero_safe(stated)


def _compute_period(period, account, members, request, decl):
    opening = totals.amount((period.get("opening") or {}).get("printed"))
    closing = totals.amount((period.get("closing") or {}).get("printed"))
    sum_check = (period.get("checks") or {}).get("sum") or {}
    sign = _sign(account, members, decl)
    if (not _matched(period) or sum_check.get("state") != "passed" or period.get("plug") is not None
            or opening is None or closing is None or sign is None or period["since"] < request["since"]):
        return {}, None
    statement_amounts_by_id = {}
    for row in members:
        if not row.get("date") or row["date"] > period["until"]:
            return {}, None
        stmt_amount = _member_statement_amount(row, sign)
        if stmt_amount is None:
            return {}, None
        statement_amounts_by_id[row["id"]] = stmt_amount
    members.sort(key=lambda row: (row["sequence"] is None, row["sequence"] or 0, row["id"]))
    by_day = defaultdict(list)
    preceding = []
    for row in members:
        if row["date"] < period["since"]:
            preceding.append(row)
        else:
            by_day[row["date"]].append(row)
    if preceding and not decl.get("allow_preceding"):
        return {}, None
    running = _zero_safe(totals.exact_sum([
        opening, *(statement_amounts_by_id[row["id"]] for row in preceding),
    ]))
    computed = {}
    end = min(period["until"], request["until"])
    last_balance = None
    for day in _days(period["since"], period["until"]):
        entries = by_day.get(day, [])
        amounts = [totals.amount(row["amount"]) for row in entries]
        statement_amounts = [statement_amounts_by_id[row["id"]] for row in entries]
        running = _zero_safe(totals.exact_sum([running, *statement_amounts]))
        if day <= end:
            balance = _zero_safe(running if sign == "1" else running.copy_negate())
            inflows = _zero_safe(totals.exact_sum([value for value in amounts if value > 0]))
            outflows = _zero_safe(totals.exact_sum([value.copy_negate() for value in amounts if value < 0]))
            computed[day] = {
                "account": period["account"], "currency": period["currency"], "date": day,
                "account_period": period["account_period"], "statement_balance": format(running, "f"),
                "balance": format(balance, "f"), "inflows": format(inflows, "f"),
                "outflows": format(outflows, "f"), "entries": len(entries), "statement_sign": sign,
                "state": "computed",
            }
        last_balance = running
    if last_balance is None:
        return {}, None
    difference = _zero_safe(totals.exact_sum([last_balance, closing.copy_negate()]))
    if difference != 0:
        return {}, None
    summary = None
    if end == period["until"]:
        summary = {
            "last_day": end, "computed_last_day": format(last_balance, "f"),
            "difference": format(difference, "f"), "state": "computed",
        }
    return computed, summary


def _issue_in_scope(issue, raw_by_id, row_ids, selected_accounts):
    if selected_accounts is None:
        return True
    if issue.get("id") in row_ids:
        return True
    raw = raw_by_id.get(issue.get("id"))
    if raw is None or raw.get("misfit"):
        return True
    fields = raw.get("fields") or {}
    account = statement_ledger._clean(fields.get("account"))
    currency = statement_ledger._clean(fields.get("currency"))
    if account is not None and currency is not None:
        return (account, currency) in selected_accounts
    if account is not None:
        return account in {acct for acct, _ in selected_accounts}
    if currency is not None:
        return currency in {curr for _, curr in selected_accounts}
    return True


def _monthly(ws, request, ledger):
    accounts = {(row["account"], row["currency"]) for row in ledger["accounts"]}
    selected_list = (ledger.get("request") or {}).get("accounts")
    selected_accounts = (
        {(item["account"], item["currency"]) for item in selected_list}
        if selected_list is not None else None
    )
    row_ids = {row["id"] for row in ledger["rows"]}
    report = package_reports.query(
        ws, statement_register.ACCOUNTING, "transactions", "monthly",
        since=request["since"], until=request["until"], ledger_only=True,
        boundary=request["boundary"], for_export=request["for_export"],
    )
    groups = []
    for group in report["groups"]:
        if ((group.get("by") or {}).get("account"), group.get("unit")) not in accounts:
            continue
        item = copy.deepcopy(group)
        item["inflows"], item["outflows"] = item["increases"], item["decreases"]
        groups.append(item)
    raw_issues = report.get("issues") or []
    raw_by_id = {}
    if raw_issues and selected_accounts is not None:
        raw_data = package_tables.read_rows(
            ws, statement_register.ACCOUNTING, "transactions",
            boundary=request["boundary"], for_export=request["for_export"],
        )
        raw_by_id = {row["id"]: row for row in raw_data["rows"]}
    issues = [
        copy.deepcopy(issue) for issue in raw_issues
        if _issue_in_scope(issue, raw_by_id, row_ids, selected_accounts)
    ]
    included = sum(group["count"] for group in groups)
    in_range_issues = sum(1 for issue in issues if issue.get("date"))
    coverage = copy.deepcopy(report["coverage"])
    coverage["included"] = included
    coverage["issues"] = len(issues)
    coverage["selected"] = included + in_range_issues
    return {
        "state": "ledger_only", "groups": groups,
        "issues": issues,
        "coverage": coverage,
        "reconciliation": copy.deepcopy(report["reconciliation"]),
    }


def _assign_member(row, periods, declarations, members, seen_members):
    if row.get("match") not in ("matched", "report_only"):
        return
    identifier = row.get("account_period")
    if identifier not in periods:
        return
    if row["id"] not in seen_members[identifier]:
        seen_members[identifier].add(row["id"])
        members[identifier].append(row)


def _extra_request(supplied_request, since, until, inventories):
    extra = {"since": since, "until": until, "inventories": sorted(inventories)}
    for key in ("accounts", "boundary", "for_export"):
        if key in supplied_request and supplied_request[key] is not None:
            extra[key] = supplied_request[key]
    return extra


def balances(ws, supplied_request) -> dict:
    """Read one consistent ledger and arrange exact daily balances without carrying across gaps."""
    try:
        request, _ = statement_ledger._request(supplied_request)
    except statement_ledger.LedgerError as error:
        raise DailyBalanceError(error.code, str(error)) from error
    if assistant_mode():
        raise DailyBalanceError("person_only", "Only the person can read daily balances in the native app.")
    with ws.reading():
        ws = open_workspace(ws.root)
        ledger = statement_ledger.ledger(ws, supplied_request)
        accounts = {(row["account"], row["currency"]): row for row in ledger["accounts"]}
        periods = {row["account_period"]: row for row in ledger["periods"]}
        declarations = _period_declarations(ws, periods)
        members = defaultdict(list)
        seen_members = defaultdict(set)
        for row in ledger["rows"]:
            _assign_member(row, periods, declarations, members, seen_members)
        before_inventories, min_before = set(), None
        after_inventories, max_after = set(), None
        for identifier, period in periods.items():
            sum_check = (period.get("checks") or {}).get("sum") or {}
            if (not _matched(period) or sum_check.get("state") != "passed"
                    or period.get("plug") is not None or period["since"] < request["since"]):
                continue
            decl = declarations[identifier]
            for sid, inv_since in decl["preceding_inventories"].items():
                if inv_since < request["since"]:
                    before_inventories.add(sid)
                    min_before = inv_since if min_before is None else min(min_before, inv_since)
            if period["until"] > request["until"]:
                for inv in period.get("inventories") or []:
                    if inv.get("inventory"):
                        after_inventories.add(inv["inventory"])
                max_after = period["until"] if max_after is None else max(max_after, period["until"])
        if before_inventories and min_before is not None:
            prev_day = (date.fromisoformat(request["since"]) - timedelta(days=1)).isoformat()
            if min_before <= prev_day:
                extra = statement_ledger.ledger(ws, _extra_request(supplied_request, min_before, prev_day, before_inventories))
                for row in extra["rows"]:
                    _assign_member(row, periods, declarations, members, seen_members)
        if after_inventories and max_after is not None:
            next_day = (date.fromisoformat(request["until"]) + timedelta(days=1)).isoformat()
            if next_day <= max_after:
                extra = statement_ledger.ledger(ws, _extra_request(supplied_request, next_day, max_after, after_inventories))
                for row in extra["rows"]:
                    if row.get("account_period") in periods:
                        _assign_member(row, periods, declarations, members, seen_members)
        starts, ends = defaultdict(list), defaultdict(list)
        computed = {}
        summaries = {}
        for identifier, period in periods.items():
            key = (period["account"], period["currency"])
            starts[(key, max(request["since"], period["since"]))].append(identifier)
            ends[(key, min(request["until"], period["until"]))].append(identifier)
            values, summary = _compute_period(period, accounts[key], members[identifier], request, declarations[identifier])
            computed[identifier] = values
            summaries[identifier] = summary
        days = []
        counts = {"computed": 0, "unknown": 0}
        for key, account in sorted(accounts.items()):
            active = set()
            for day in _days(request["since"], request["until"]):
                active.update(starts.get((key, day), ()))
                identifier = next(iter(active)) if len(active) == 1 else None
                known = computed[identifier].get(day) if identifier is not None else None
                row = known if known is not None else _unknown_day(account, day, identifier)
                counts[row["state"]] += 1
                days.append(row)
                active.difference_update(ends.get((key, day), ()))
        period_rows = []
        for identifier, period in sorted(periods.items(), key=lambda item: (
                item[1]["account"], item[1]["currency"], item[1]["since"], item[1]["account_period"])):
            summary = summaries[identifier] or {}
            period_rows.append({
                "account_period": identifier, "account": period["account"], "currency": period["currency"],
                "printed_closing": (period.get("closing") or {}).get("printed"),
                "last_day": summary.get("last_day"), "computed_last_day": summary.get("computed_last_day"),
                "difference": summary.get("difference"), "state": summary.get("state", "unknown"),
            })
        return {
            "schema": SCHEMA,
            "request": copy.deepcopy(ledger["request"]),
            "days": days,
            "periods": period_rows,
            "cashflow": _monthly(ws, request, ledger),
            "coverage": {
                "days": len(days), "computed": counts["computed"], "unknown": counts["unknown"],
                "withheld": ledger["coverage"]["withheld"],
            },
            "provenance": copy.deepcopy(ledger["provenance"]),
        }
