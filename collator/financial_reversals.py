"""Shared exact matching for actual-transfer reversals.

Rows remain visible even when they cannot reverse anything. Only eligible,
compatible reversals change the remaining quantity of their named original.
"""
from __future__ import annotations

from itertools import groupby

from . import award_performance, property_tracing, totals


def _text(value):
    if value is None:
        return None
    return str(value).strip() or None


def entry(row):
    """Normalize the fields used by reversal matching without inferring amounts."""
    fields = row["fields"]
    kind = _text(fields.get("kind"))
    return {
        "transfer": _text(fields.get("transfer")),
        "date": row.get("date"),
        "kind": kind,
        "action": award_performance._kind(kind),
        "reverses": _text(fields.get("reverses")),
        "position": _text(fields.get("position")),
        "allocation": _text(fields.get("allocation")),
        "item": _text(fields.get("item")),
        "component": _text(fields.get("component")),
        "party": _text(fields.get("party")),
        "amount": totals.amount(fields.get("amount")) if _text(fields.get("amount")) is not None else None,
        "share": totals.amount(fields.get("share")) if _text(fields.get("share")) is not None else None,
        "currency": _text(fields.get("currency")),
        "row": row,
    }


def check(entry, original):
    """Return why a reversal cannot draw on this active original, or None."""
    if original is None or not original["active"]:
        return "unmatched_reversal"
    if original["date"] and entry["date"] and original["date"] > entry["date"]:
        return "unmatched_reversal"
    if (entry["item"], entry["component"], entry["party"], entry["allocation"]) != (
        original["item"], original["component"], original["party"], original["allocation"],
    ):
        return "unmatched_reversal"
    if entry["allocation"]:
        if entry["position"] and original["position"] and entry["position"] != original["position"]:
            return "unmatched_reversal"
    elif entry["position"] != original["position"]:
        return "unmatched_reversal"
    if entry["action"] not in ("reversal", original["action"]):
        return "reversal_kind_mismatch"
    if (original["currency"] is not None or entry["currency"] is not None) and entry["currency"] != original["currency"]:
        return "reversal_currency_mismatch"
    if entry["share"] is not None and entry["share"].copy_abs() > 1:
        return "invalid_transfer_share"
    if original["action"] == "cash":
        if (original["amount"] is None) != (entry["amount"] is None):
            return "unknown_reversal_quantity"
        if entry["amount"] is not None and entry["amount"].copy_abs() > original["amount"]:
            return "excess_reversal"
    else:
        if (original["share"] is None) != (entry["share"] is None):
            return "unknown_reversal_quantity"
        if entry["share"] is not None and entry["share"].copy_abs() > original["share"]:
            return "excess_reversal"
        if entry["amount"] is not None:
            if original["amount"] is None:
                return "unknown_reversal_quantity"
            if entry["amount"].copy_abs() > original["amount"]:
                return "excess_reversal"
    return None


def _conflicting(entries, original):
    """Reject same-day batches whose combined quantity exceeds the original."""
    if original["action"] == "cash":
        return original["amount"] is None or totals.exact_sum(
            entry["amount"].copy_abs() for entry in entries
        ) > original["amount"]
    if original["share"] is None:
        if original["amount"] is None or any(entry["amount"] is None for entry in entries):
            return True
        if totals.exact_sum(entry["amount"].copy_abs() for entry in entries) > original["amount"]:
            return True
    elif totals.exact_sum(entry["share"].copy_abs() for entry in entries) > original["share"]:
        return True
    if original["amount"] is not None:
        amounts = [entry["amount"].copy_abs() for entry in entries if entry["amount"] is not None]
        if amounts and totals.exact_sum(amounts) > original["amount"]:
            return True
    return False


def fully_reversed(rows, *, link_valid=None):
    """Return stable IDs of originals reduced to zero by validated reversals."""
    link_valid = link_valid or (lambda row: True)
    eligible = [
        row for row in rows
        if not row.get("problems") and property_tracing.transfer_supported(row)
        and _text(row["fields"].get("transfer")) and row.get("date")
    ]
    ordered = sorted(
        (entry(row) for row in eligible),
        key=lambda entry: (entry["date"] or "", entry["reverses"] or "", entry["row"]["id"]),
    )
    outstanding = {}
    reversed_ids = set()
    for (_, target), batch in groupby(ordered, key=lambda entry: (entry["date"] or "", entry["reverses"] or "")):
        ready = []
        for current in batch:
            if not link_valid(current["row"]):
                continue
            if target:
                ready.append(current)
                continue
            if current["action"] == "reversal":
                continue
            if ((current["amount"] is not None and current["amount"] < 0)
                    or (current["share"] is not None and current["share"] < 0)
                    or (current["share"] is not None and current["share"].copy_abs() > 1)):
                continue
            outstanding[current["transfer"]] = {**current, "active": True}
        if not ready:
            continue
        original = outstanding.get(target)
        valid = []
        for current in ready:
            if check(current, original) is None:
                valid.append(current)
        if len(valid) > 1 and _conflicting(valid, original):
            valid = []
        for current in valid:
            # A preceding member of the batch may have exhausted the original.
            if check(current, original) is not None:
                continue
            if current["amount"] is not None and original["amount"] is not None:
                original["amount"] = totals.exact_sum([
                    original["amount"], current["amount"].copy_abs().copy_negate(),
                ])
            if current["share"] is not None and original["share"] is not None:
                original["share"] = totals.exact_sum([
                    original["share"], current["share"].copy_abs().copy_negate(),
                ])
            if original["action"] == "cash":
                original["active"] = original["amount"] is not None and original["amount"] > 0
            elif original["share"] is not None:
                original["active"] = original["share"] > 0
            elif original["amount"] is not None:
                original["active"] = original["amount"] > 0
            else:
                original["active"] = False
            if not original["active"]:
                reversed_ids.add(target)
    return reversed_ids
