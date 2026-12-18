"""Questions left open by a scoped household reconciliation."""
from __future__ import annotations

import hashlib
from decimal import Context, DecimalException, MAX_EMAX, MAX_PREC, MIN_EMIN, localcontext

from . import (
    CollatorError, household_cashflow, package_reports, package_tables, statement_ledger,
    statement_register, totals, transfer_matching,
)
from .workspace import open_workspace


def _finding(kind, question, *, places=(), impact=None, **context):
    finding = dict(kind=kind, question=question, impact=impact, places=sorted(set(places)), **context)
    digest = hashlib.sha256(statement_register._canonical(finding).encode()).hexdigest()
    return {"id": "finding-" + digest[:20], **finding}


def _anonymous():
    return [_finding("evidence", "Verify the permitted inputs before reconciling this scope.")]


def _key(item):
    return item["account"], item["currency"]


def _context(item):
    return {"account": item["account"], "currency": item["currency"]}


def _questions(ws, request, report):
    selected = {_key(item) for item in request["accounts"]}
    normalized, _ = household_cashflow._request(request)
    register, context = statement_register._read(ws, normalized)
    if (register["coverage"]["withheld"] or
            any(p["code"] in {"comparison_failed", "inventory_unavailable", "source_unavailable", "invalid_format"}
                for p in register["problems"]) or
            any(p["source_state"] != "read" for p in register["periods"] if _key(p) in selected)):
        return _anonymous()
    findings = []
    accounts = {_key(row): row for row in register["accounts"] if _key(row) in selected}
    registrations = package_tables.read_rows(ws, "statement-ledger", "accounts", for_evidence=True, for_export=True)
    if registrations["withheld"] or registrations["withheld_binding"]:
        return _anonymous()
    for row in registrations["rows"]:
        key = household_cashflow._key(row["fields"])
        if key in selected and key not in accounts:
            accounts[key] = {"account": key[0], "currency": key[1], "registered": True,
                             "opened": package_reports._day(row["fields"].get("opened"), "mdy"),
                             "closed": package_reports._day(row["fields"].get("closed"), "mdy")}
    if selected - accounts.keys():
        findings.append(_finding("record", "Supply an account registration and statement for the unidentified selection."))
    for account in accounts.values():
        if not account["registered"]:
            findings.append(_finding("record", "Supply the registration for this statement account.", **_context(account)))
    for problem in register["problems"]:
        if problem["code"] == "duplicate_account" and _key(problem) in selected:
            findings.append(_finding("judgment", "Identify the current registration for this account.",
                                     **_context(problem), places=problem["places"]))

    all_periods = {p["account_period"]: p for p in register["periods"]}
    periods = {pid: p for pid, p in all_periods.items() if _key(p) in selected}
    # Household cash flow requires statements spanning the full requested window regardless of opened/closed dates.
    unclipped = [{**account, "opened": None, "closed": None} for account in accounts.values()]
    for gap in statement_register._gaps(unclipped, periods.values(), normalized):
        action = f"Supply the {gap['account']} ({gap['currency']}) statement covering {gap['since']} through {gap['until']}."
        findings.append(_finding("record", action,
                                 **_context(gap), since=gap["since"], until=gap["until"]))
    for period in periods.values():
        previous = periods.get(period["checks"]["date_gap"]["previous"])
        balance = period["checks"]["previous_balance"]
        if previous and period["checks"]["date_gap"]["state"] == "overlap":
            findings.append(_finding("evidence", "Identify which statement covers the overlapping dates.",
                                     **_context(period), places=[previous["source"], period["source"]],
                                     since=max(previous["since"], period["since"], request["since"]),
                                     until=min(previous["until"], period["until"], request["until"])))
        elif previous and balance["state"] == "failed":
            findings.append(_finding("evidence", "Reconcile the prior closing balance to the next opening balance.",
                                     impact=format(totals.amount(balance["difference"]).copy_abs(), "f"),
                                     places=previous["closing"]["places"] + period["opening"]["places"],
                                     **_context(period), since=previous["until"], until=period["since"]))
        if (period["plug"] or period["checks"]["sum"]["state"] != "passed"
                or not all(p and p["places"] for p in (period["opening"], period["closing"]))):
            findings.append(_finding("evidence", "Verify the opening and closing balances against original postings.",
                                     places=[period["source"]], **_context(period)))

    posted = {p["id"]: p for p in report["postings"]}
    links = transfer_matching.pair_links(ws) if posted else ()
    touching = {rid for _, debit, credit, _ in links for rid in (debit, credit) if rid in posted}
    for posting in posted.values():
        if posting["treatment"] == "unresolved":
            action = (f"Review the transfer match for {posting['id']}." if posting["id"] in touching else
                      f"Determine the cash-flow classification of {posting['id']} from the original posting.")
            findings.append(_finding("judgment", action, places=[posting["place"]], account=posting["account"],
                                     currency=report["currency"], row=posting["id"],
                                     reason="Magnitude of the original posting under review; its treatment is unresolved.",
                                     impact=format(totals.amount(posting["amount"]).copy_abs(), "f")))

    # Resolve source ownership before filtering: one document may contain several accounts.
    declarations = household_cashflow._declarations(ws, context["inventories"], all_periods)
    missing = statement_ledger._missing(normalized, context["inventories"], context["reports"], declarations, all_periods)
    for entry in missing:
        period = periods.get(entry["account_period"])
        if period and entry["date"] and request["since"] <= entry["date"] <= request["until"]:
            findings.append(_finding("evidence", "Match the original posting to its transaction row.",
                                     places=[entry["place"]], **_context(period)))
    data = package_tables.read_rows(ws, "accounting", "transactions", for_evidence=True, for_export=True)
    if data["withheld"] or data["withheld_binding"]:
        return _anonymous()
    for row in data["rows"]:
        fields = row["fields"]
        account, currency = household_cashflow._key(fields)
        day = package_reports._day(fields.get("date"), "mdy")
        if ((account, currency) in selected and day and request["since"] <= day <= request["until"]
                and row["id"] not in posted):
            findings.append(_finding("evidence", "Identify the original posting for this transaction row.",
                                     places=[row["origin"]] if row.get("origin") else [],
                                     row=row["id"], account=account, currency=currency))
    if not findings:
        return [_finding("evidence", "Verify the statement controls and transaction matches against the originals.")]
    unique = {finding["id"]: finding for finding in findings}
    ordered = sorted(unique.values(), key=lambda f: (
        f["kind"], f.get("account", ""), f.get("since", ""), f.get("row", ""), f["id"],
    ))
    # Keep every requested statement range. Bound the posting queue without hiding its size.
    result = [finding for finding in ordered if finding["kind"] == "record" or "since" in finding]
    for kind in ("evidence", "judgment"):
        details = [finding for finding in ordered if finding["kind"] == kind and "since" not in finding]
        result.extend(details[:5])
        if len(details) > 5:
            result.append(_finding(kind, f"Review {len(details) - 5} additional {kind} questions in this scope."))
    return result


def collect(ws, scope, cashflow) -> list[dict]:
    household_cashflow.require_person()
    if not cashflow.get("request", {}).get("accounts"):
        return _anonymous()
    try:
        _, request = household_cashflow._request({**scope, "for_export": True})
        if request != {**cashflow["request"], "for_export": True}:
            return _anonymous()
        with ws.reading(), localcontext(Context(prec=MAX_PREC, Emin=MIN_EMIN, Emax=MAX_EMAX)):
            ws = open_workspace(ws.root)
            # Standalone callers can hold a report from before a fence or an evidence change.
            report = household_cashflow.report(ws, request)
            if not report["request"]["accounts"] or (
                cashflow["request"].get("for_export") and report["proof_sha256"] != cashflow.get("proof_sha256")
            ):
                return _anonymous()
            if report["status"] == "complete":
                return []
            return _questions(ws, request, report)
    except (CollatorError, DecimalException, OSError, ValueError):
        return _anonymous()
