"""Award terms and performance from the permitted rows of one chronology snapshot.

``required`` is the instrument's stated or valued award. ``evidenced`` sums
matched cash only; in-kind acts retain their own kind and documented share.
A monetary remainder requires an identified cash obligation and documented
coverage of its performance through the cutoff.
"""
from __future__ import annotations

from collections import defaultdict
from itertools import groupby

from . import totals


def _text(value):
    if value is None:
        return None
    return str(value).strip() or None


def _decimal(value):
    if value is None:
        return None
    return "0" if value.is_zero() else format(value, "f")


def _difference(left, right):
    return totals.exact_sum([left, right.copy_negate()])


def measure_basis(fields):
    chosen = _text(fields.get("award_basis"))
    if chosen:
        return chosen if chosen in ("fixed_amount", "floating_share") else "unsupported"
    if _text(fields.get("amount")) is not None:
        return "amount_and_share" if _text(fields.get("share")) is not None else "fixed_amount"
    return "floating_share" if _text(fields.get("share")) is not None else None


def _balance_non_evidence(row, balances_by_id=None):
    if not row:
        return False
    if row.get("_non_evidence") or row.get("_constants"):
        return True
    if balances_by_id is not None:
        source = balances_by_id.get(row.get("observation"))
        if source is not None and (source.get("_non_evidence") or source.get("_constants")):
            return True
    return False


def valuation(fields, item, request, origin, balances_limited, *, balances_by_id=None):
    """Resolve only the valuation the allocation names, independently of snapshot selections."""
    basis = _text(fields.get("valuation_basis"))
    day = _text(fields.get("valuation_date"))
    wanted = _text(fields.get("valuation_observation"))
    stated = totals.amount(fields.get("valuation_amount"))
    result = {"basis": basis, "date": day, "observation": None, "amount": None, "origin": None,
              "state": "unresolved"}
    if not any((basis, day, wanted)) and stated is None:
        return {**result, "state": "unstated"}
    if not item or (day and day > request["as_of"]):
        return result
    if basis == "as_of" and not (day or wanted) and (item.get("lifetime") or {}).get("state", "in_scope") != "in_scope":
        return result
    currency = _text(fields.get("currency"))
    if currency and currency != request["currency"]:
        return result
    if stated is not None:
        if not (day or wanted) or not currency or not origin.get("origin"):
            return result
        if not wanted:
            return {**result, "amount": _decimal(stated), "origin": origin, "state": "known"}
    if _text(fields.get("component")) != "whole" or not (wanted or day or basis == "as_of"):
        return result
    if balances_limited and not wanted:
        return {**result, "state": "incomplete_coverage"}
    observations = [row for row in item["value_observations"]
                    if row["currency"] == request["currency"] and (not wanted or row["observation"] == wanted)]
    if not day and not wanted:
        day = max((row["date"] for row in observations), default=None)
    candidates = [row for row in observations if not day or row["date"] == day]
    if len(candidates) != 1:
        return result
    row = candidates[0]
    if (row["problems"] or _balance_non_evidence(row, balances_by_id)
            or row["amount"] is None or not row["origin"].get("origin")):
        return result
    if stated is not None and stated != totals.amount(row["amount"]):
        return result
    return {**result, "date": row["date"], "observation": row["observation"], "amount": row["amount"],
            "origin": row["origin"], "state": "known"}


def remainder_value(entries, current):
    """Only subtract allocated amounts from a whole valued on a common basis."""
    valuations = [row["valuation"] for row, _, _ in entries]
    if all(value["state"] == "unstated" for value in valuations):
        return totals.amount(current)
    if all(value["state"] == "known" for value in valuations):
        bases = {(value["date"], totals.amount(value["amount"]), value["basis"], value["observation"])
                 for value in valuations}
        if len(bases) == 1:
            return bases.pop()[1]
    return None


_KINDS = {"payment": "cash", "cash_payment": "cash", "installment": "cash",
          "deed": "title", "retitling": "title", "title_transfer": "title"}
_ACCEPTED_REVIEW = {None, "recorded", "reviewed", "verified", "confirmed"}
_INSTRUMENT_KINDS = {"agreement", "agreed", "order", "ordered", "award", "contract", "instrument", "decree",
                     "judgment", "stipulation", "stipulated"}


def _kind(value):
    key = (_text(value) or "").casefold().replace(" ", "_").replace("-", "_")
    return _KINDS.get(key, key or None)


def _identity(fields):
    return tuple(_text(fields.get(key)) for key in ("item", "component", "party"))


def _transfer_rows(projection):
    """An unlinked row can raise a question for a matching award, never a credit."""
    by_subject = defaultdict(list)
    for award in projection.allocations:
        by_subject[_identity(award)].append(award)
    rows = projection.data["transfers"]["rows"]
    originals = defaultdict(set)
    for row in rows:
        fields = row["fields"]
        target = _text(fields.get("allocation"))
        if target in projection.allocation_by_id and not _text(fields.get("reverses")):
            originals[_text(fields.get("transfer"))].add(target)
    grouped = defaultdict(list)
    for row in rows:
        fields = row["fields"]
        target = _text(fields.get("allocation"))
        position = _text(fields.get("position"))
        subject = _identity(fields)
        linked = projection.allocation_by_id.get(target)
        targets = set()
        matches = linked is not None and subject == _identity(linked["fields"]) and (
            not position or position == _text(linked["fields"].get("position")))
        if linked is not None:
            targets.add(target)
        if not matches:
            possible = by_subject.get(subject, ())
            if not all(subject):
                possible = (award for key, awards in by_subject.items()
                            if all(not given or given == known for given, known in zip(subject, key))
                            for award in awards)
            targets.update(
                award["allocation"] for award in possible
                if not position or position not in projection.position_by_id or position == award["position"]
            )
        reversal = _text(fields.get("reverses"))
        if reversal:
            targets.update(originals.get(reversal, ()))
        for candidate in targets:
            grouped[candidate].append((row, matches and candidate == target))
    return grouped


def _transfer_detail(projection, row):
    fields = row["fields"]
    item, component, party = _identity(fields)
    position = _text(fields.get("position"))
    allocation = _text(fields.get("allocation"))
    return {
        "transfer": _text(fields.get("transfer")), "date": row["date"], "kind": _text(fields.get("kind")),
        "item": item if item in projection.items else None, "component": component, "party": party,
        "position": position if position in projection.position_by_id else None,
        "allocation": allocation if allocation in projection.allocation_by_id else None,
        "review": _text(fields.get("review")), "currency": _text(fields.get("currency")),
        "amount": _decimal(totals.amount(fields.get("amount"))), "share": _decimal(totals.amount(fields.get("share"))),
        "reverses": None, "origin": projection.origin("financial-chronology", "transfers", row),
    }


def _link_problem(row, matches, detail, award):
    if not matches:
        return "unmatched_link"
    if row.get("problems") or row.get("_non_evidence") or row.get("_constants") or not detail["origin"].get("origin"):
        return "unusable_transfer"
    review = (detail["review"] or "").casefold() or None
    if review not in _ACCEPTED_REVIEW:
        return "disputed" if review == "disputed" else "unreviewed"
    if detail["date"] < (award["effective"] or award["instrument_date"]):
        return "before_effective" if award["effective"] else "before_instrument"
    return None


def _apply(detail, reversal, award, outstanding):
    """Return a reason, or credit one exact act. Reversals draw only on their named original."""
    action = _kind(detail["kind"])
    original = outstanding.get(reversal)
    if reversal:
        if not original or not original["active"] or original["date"] > detail["date"]:
            return "unmatched_reversal"
        if action not in ("reversal", original["action"]):
            return "wrong_performance_kind"
        action = original["action"]
    elif action == "reversal":
        return "unmatched_reversal"
    if award["performance_kind"] and action != award["performance_kind"]:
        return "wrong_performance_kind"
    cash = action == "cash"
    if cash and (not award["currency"] or detail["currency"] != award["currency"]):
        return "currency_mismatch"
    quantity = totals.amount(detail["amount"] if cash else detail["share"])
    if cash and quantity is None:
        return "unknown_amount"
    if not reversal and quantity is not None and quantity < 0:
        return "unmatched_reversal"
    if not cash and quantity is not None and quantity.copy_abs() > 1:
        return "invalid_share"
    if reversal:
        available = original["quantity"]
        if (available is None) != (quantity is None):
            return "unknown_reversal_quantity"
        if quantity is not None:
            if quantity.is_zero():
                return "zero_reversal"
            if quantity.copy_abs() > available:
                return "excess_reversal"
            quantity = quantity.copy_abs().copy_negate()
            original["quantity"] = totals.exact_sum([available, quantity])
        original["active"] = original["quantity"] is not None and original["quantity"] > 0
        detail["reverses"] = reversal
    else:
        outstanding[detail["transfer"]] = {"action": action, "quantity": quantity, "active": True, "date": detail["date"]}
    detail["performance_kind"] = action
    detail["applied_amount"] = _decimal(quantity) if cash else None
    detail["applied_share"] = None if cash else _decimal(quantity)
    return None


def _competing_reversals(details, reversal, award, original):
    """File order cannot decide which of two incompatible same-day reversals took effect."""
    valid = []
    for detail in details:
        trial = dict(detail)
        reason = _apply(trial, reversal, award, {reversal: dict(original)})
        if reason:
            detail["state"] = reason
        else:
            key = "applied_amount" if original["action"] == "cash" else "applied_share"
            valid.append((detail, totals.amount(trial[key])))
    available = original["quantity"]
    if len(valid) > 1 and (available is None or totals.exact_sum(v.copy_abs() for _, v in valid) > available):
        for detail, _ in valid:
            detail["state"] = "conflicting_reversals"


def _posting_group(candidate):
    row, _ = candidate
    return row["date"], _text(row["fields"].get("reverses")) or ""


def _performance(projection, award, candidates):
    outstanding = {}
    details = []
    ordered = sorted(candidates, key=lambda pair: (*_posting_group(pair), pair[0]["id"]))
    for (_, reversal), batch in groupby(ordered, key=_posting_group):
        ready = []
        for row, matches in batch:
            detail = _transfer_detail(projection, row)
            detail["state"] = _link_problem(row, matches, detail, award)
            details.append(detail)
            if not detail["state"]:
                ready.append(detail)
        if len(ready) > 1 and reversal in outstanding:
            _competing_reversals(ready, reversal, award, outstanding[reversal])
        for detail in ready:
            if not detail["state"]:
                detail["state"] = _apply(detail, reversal, award, outstanding) or "matched"
    matched = [row for row in details if row["state"] == "matched"]
    amounts = [totals.amount(row["applied_amount"]) for row in matched if row["applied_amount"] is not None]
    acts = [row for row in matched if row["performance_kind"] != "cash"]
    shares = [totals.amount(row["applied_share"]) for row in acts]
    same_act = len({row["performance_kind"] for row in acts}) == 1
    award.update(
        transfers=[row["transfer"] for row in matched], transfer_details=details,
        evidenced=_decimal(totals.exact_sum(amounts)) if amounts else None,
        evidenced_share=_decimal(totals.exact_sum(shares)) if same_act and None not in shares else None,
    )
    problems = {row["state"] for row in details if row["state"] != "matched"}
    return problems, any(entry["active"] for entry in outstanding.values())


def _coverage(declared, through, cutoff, limited, problems):
    if limited or problems or declared == "incomplete" or (through and through < cutoff):
        return "incomplete"
    return "complete" if through and declared in (None, "complete") else "unknown"


def _state(award, problems, active, cutoff):
    if award["effective"] and cutoff < award["effective"]:
        return "not_effective"
    if "disputed" in problems:
        return "disputed"
    if "superseded" in problems:
        return "superseded"
    if "instrument_terminated" in problems:
        return "terminated"
    if problems:
        return "unresolved"
    if award["coverage"] == "incomplete":
        return "incomplete_coverage"
    if not award["transfers"]:
        return "unknown"
    if award["coverage"] != "complete" or not award["performance_kind"]:
        return "evidenced" if active else "reversed"
    if award["performance_kind"] == "cash":
        required, evidenced = totals.amount(award["required"]), totals.amount(award["evidenced"])
        remaining_key = "remaining"
    else:
        required, evidenced = totals.amount(award["share"]), totals.amount(award["evidenced_share"])
        remaining_key = "remaining_share"
    if required is None or evidenced is None or required < 0:
        return "evidenced" if active else "reversed"
    difference = _difference(required, evidenced)
    award[remaining_key] = _decimal(difference) if difference > 0 else "0"
    if difference < 0:
        award["excess" if remaining_key == "remaining" else "excess_share"] = _decimal(difference.copy_negate())
        return "excess"
    if not difference:
        return "fulfilled"
    if not active:
        return "reversed"
    return "partial" if evidenced else "outstanding"


def _required(allocation, value=None):
    value = allocation["valuation"] if value is None else value
    basis = allocation["award_basis"]
    if basis == "fixed_amount":
        return allocation["projected_amount"]
    if basis == "floating_share":
        return allocation["projected_amount"] if value["state"] == "known" else None
    if basis == "amount_and_share":
        if value["state"] == "unstated":
            return allocation["recorded_amount"] if allocation["currency"] else None
        return allocation["projected_amount"] if value["state"] == "known" else None
    return None


def _successors(projection):
    successors = defaultdict(list)
    for row in projection.data["positions"]["rows"]:
        fields = row["fields"]
        previous = _text(fields.get("supersedes"))
        kind = (_text(fields.get("kind")) or "").casefold()
        if previous and (kind in _INSTRUMENT_KINDS or not kind or row.get("problems")):
            successors[previous].append({
                "position": _text(fields.get("position")), "instrument_date": row["date"],
                "effective": _text(fields.get("effective")) if kind in _INSTRUMENT_KINDS and not row.get("problems") else None,
                "origin": projection.origin("financial-chronology", "positions", row),
            })
    return successors


def calculate(projection):
    """One row per visible instrument allocation in the selected position and currency."""
    cutoff = projection.request["as_of"]
    currency = projection.request["currency"]
    selected = projection.request["position"]
    limited = any(
        projection.data[name]["coverage"]["withheld"]
        or any(issue.get("id") not in projection.rows_by_id[name] for issue in projection.data[name]["issues"])
        for name in ("items", "positions", "allocations", "transfers")
    )
    candidates = _transfer_rows(projection)
    successors = _successors(projection)
    balances_by_id = projection.rows_by_id.get("balances", {})
    results = []
    for allocation in projection.allocations:
        position = projection.position_by_id.get(allocation["position"])
        item = projection.items.get(allocation["item"])
        if not position or not item or (selected and selected != allocation["position"]):
            continue
        if allocation["currency"] and allocation["currency"] != currency:
            continue
        if (allocation["position_kind"] or "").casefold() not in _INSTRUMENT_KINDS:
            continue
        fields = projection.allocation_by_id[allocation["allocation"]]["fields"]
        value = allocation["valuation"]
        if value["state"] == "known" and _balance_non_evidence(value, balances_by_id):
            value = {
                "basis": value["basis"], "date": _text(fields.get("valuation_date")),
                "observation": None, "amount": None, "origin": None, "state": "unresolved",
            }
        observed = next((row for row in item["value_observations"] if row["selected"]), {})
        if _balance_non_evidence(observed, balances_by_id):
            observed = {}
        position_origin = projection.origin("financial-chronology", "positions", position)
        unit = allocation["currency"]
        if not unit and (allocation["recorded_amount"] is None or allocation["award_basis"] == "floating_share"):
            unit = currency
        award = {
            **{key: allocation[key] for key in ("allocation", "position", "position_kind", "item", "component", "party", "share")},
            "currency": unit,
            "instrument_date": position["date"], "effective": _text(position["fields"].get("effective")),
            "termination": _text(position["fields"].get("termination")), "successors": successors[allocation["position"]],
            "due": _text(fields.get("due")), "basis": allocation["award_basis"],
            "valuation_basis": value["basis"], "valuation_date": value["date"], "valuation_amount": value["amount"],
            "valuation_observation": value["observation"], "valuation_state": value["state"],
            "valuation_origin": value["origin"],
            "observed_party": observed.get("owner"), "observed_date": observed.get("date"),
            "observed_observation": observed.get("observation"), "observed_amount": observed.get("amount"),
            "performance_kind": _kind(fields.get("performance_kind")), "as_of": cutoff,
            "required": _required(allocation, value), "remaining": None, "remaining_share": None,
            "coverage_through": _text(fields.get("coverage_through")),
        }
        problems, active = _performance(projection, award, candidates[award["allocation"]])
        source_limited = limited or not allocation["origin"]["origin"] or not position_origin["origin"]
        declared = (_text(fields.get("performance_coverage")) or "").casefold() or None
        award["coverage"] = _coverage(declared, award["coverage_through"], cutoff, source_limited, problems)
        if award["termination"] and award["termination"] <= cutoff:
            problems.add("instrument_terminated")
        for successor in award["successors"]:
            if not successor["effective"]:
                problems.add("replacement_effective_unknown")
            elif successor["effective"] <= cutoff:
                problems.add("superseded")
        review = (_text(fields.get("review")) or "").casefold() or None
        if review not in _ACCEPTED_REVIEW:
            problems.add("disputed" if review == "disputed" else "unreviewed_award")
        if award["basis"] == "unsupported":
            problems.add("invalid_award_basis")
        if award["performance_kind"] == "cash":
            if award["basis"] == "amount_and_share" and value["state"] != "known":
                problems.add("unverified_amount_and_share")
            elif award["required"] is None:
                problems.add("required_amount_unknown")
        award["problems"] = sorted(problems)
        award["state"] = _state(award, problems, active, cutoff)
        origins = [position_origin, allocation["origin"], item["origin"], value["origin"], observed.get("origin")]
        origins.extend(row["origin"] for row in award["successors"])
        origins.extend(row["origin"] for row in award["transfer_details"])
        award["origins"] = list({(ref["dataset"], ref["id"]): ref for ref in origins if ref}.values())
        results.append(award)
    return results
