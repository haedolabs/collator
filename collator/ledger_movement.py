"""Gross signed activity in a frozen estate window. No matching or income classification by sign."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from . import totals
from .financial_series import _decimal_text, _sum


def _periods(start, end, phases):
    # Dating and the rest of the premarital window share one column only when a wedding is documented.
    wedding = next((row["since"] for row in phases if row["id"] == "marriage"), None)
    boundaries = [row for row in phases if row["id"] != "dating"]
    if not boundaries:
        return
    first = boundaries[0]["since"]
    if start < first:
        yield ("before_marriage" if wedding == first else "earlier", start,
               min(end, (date.fromisoformat(first) - timedelta(days=1)).isoformat()))
    for phase in boundaries:
        since, until = phase["since"], phase["until"]
        if since > end or until and until <= start:
            continue
        through = (date.fromisoformat(until) - timedelta(days=1)).isoformat() if until else end
        yield phase["id"], max(start, since), min(end, through)


def movement(comparison):
    request = comparison["request"]
    rows = comparison["flows"]
    amounts = [totals.amount(row["signed_amount"]) for row in rows]
    coverage = comparison["after"]["coverage"]["datasets"]["accounting.transactions"]
    complete = not coverage.get("withheld", 0)
    order = sorted(range(len(rows)), key=lambda i: (
        amounts[i] is not None, amounts[i].copy_abs().copy_negate() if amounts[i] is not None else None,
        rows[i]["date"], rows[i]["id"]))

    def summarize(indices):
        # Indices refer to the ordered rows already bound by the comparison input digest.
        values = [amounts[i] for i in indices]
        if not complete:
            state = "unknown_coverage"
        elif not values:
            state = "no_contributors"
        elif None in values:
            state = "partial" if any(v is not None for v in values) else "unknown"
        else:
            state = "complete"
        result = dict(indices=indices, state=state, credits=None, debits=None, net=None)
        if state == "complete":
            result.update(credits=_decimal_text(_sum(v for v in values if v > 0)),
                          debits=_decimal_text(_sum(v.copy_abs() for v in values if v < 0)),
                          net=_decimal_text(totals.exact_sum(values)))
        return result

    def by(field):
        groups = defaultdict(list)
        for i in order:
            groups[rows[i].get(field) or None].append(i)
        # Rank by gross volume without netting opposite postings or rounding large decimals.
        def volume(indices):
            return totals.exact_sum([amounts[i].copy_abs() for i in indices if amounts[i] is not None])
        return [dict(name=name, **summarize(indices)) for name, indices in
                sorted(groups.items(), key=lambda pair: volume(pair[1]), reverse=True)]

    phases = [dict(name=name, start=start, end=end,
                   **summarize([i for i in order if start <= rows[i]["date"] <= end]))
              for name, start, end in _periods(request["start"], request["end"], comparison["phases"])]
    return {
        "schema": "factualfilings.ledger-movement/0.1",
        "input_sha256": comparison["provenance"]["input_sha256"],
        "start": request["start"], "end": request["end"], "currency": request["currency"],
        "total": summarize(order), "phase": phases,
        "account": by("account"), "category": by("category"), "payee": by("payee"),
    }
