"""Exact obligation and claim calculations over already selected package rows.

``calculate`` accepts rows returned by ``package_reports.query(...)["rows"]``.
It does not read a workspace, choose the date range, generate charges, or apply claims or
credits on its own. Amounts in the result are decimal strings; a missing or
unresolved amount is null, including when a dataset has no rows.
"""
from __future__ import annotations

import copy
import json
import math
from collections import defaultdict
from decimal import Decimal

from . import package_reports, totals


SCHEMA = "factualfilings.finance-obligations/0.1"
CALCULATOR_VERSION = "0.1.0"
PACKAGE = "financial-chronology"
DATASETS = (
    "obligation_terms", "charges", "payment_allocations",
    "credit_adjustments", "claims", "claim_amounts",
)
IDENTITIES = {
    "obligation_terms": "term",
    "charges": "charge",
    "payment_allocations": "allocation",
    "credit_adjustments": "credit",
    "claims": "claim",
    "claim_amounts": "entry",
}
GROUP_FIELDS = (
    "term", "period", "kind", "payor", "payee", "currency",
    "term_posture", "charge_basis", "scenario_assumed", "scenario",
)


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal_text(value):
    if value is None:
        return None
    if value.is_zero():
        return "0"
    return format(value, "f")


def _amount(value):
    """Read through the core amount grammar, without ever accepting a float."""
    if value is None or isinstance(value, (bool, float)):
        return None
    if isinstance(value, Decimal):
        return totals.amount(format(value, "f")) if value.is_finite() else None
    return totals.amount(value)


def _sum(values):
    values = list(values)
    return totals.exact_sum(values) if values else None


def _subtract(left, right):
    return totals.exact_sum([left, right.copy_negate()])


def _json_safe(value):
    if isinstance(value, Decimal):
        return _decimal_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _canonical(value):
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _origin(dataset, row, identity=None):
    """Keep the package row's place and any richer provenance supplied by its caller."""
    provenance = row.get("provenance")
    origin = copy.deepcopy(provenance) if isinstance(provenance, dict) else {}
    if isinstance(row.get("origin"), dict):
        origin = {**copy.deepcopy(row["origin"]), **origin}
    for key in ("package", "table", "source", "source_sha256", "revision", "revisions"):
        if key in row:
            origin[key] = copy.deepcopy(row[key])
    if not isinstance(row.get("origin"), dict) and "origin" in row:
        origin["origin"] = copy.deepcopy(row.get("origin"))
    origin.setdefault("package", "accounting" if dataset == "payments" else PACKAGE)
    origin.setdefault("dataset", "transactions" if dataset == "payments" else dataset)
    origin["id"] = row.get("id", origin.get("id", identity))
    return _json_safe(origin)


def _origin_sort(origin):
    return (
        _clean(origin.get("dataset")) or "", _clean(origin.get("id")) or "",
        _clean(origin.get("origin")) or "", _canonical(origin),
    )


def _row_sort(row):
    return (_clean(row.get("_identity")) or "", _origin_sort(row["origin"]), _canonical(row["_fields"]))


def _read_rows(value, dataset):
    """Accept either a row sequence or one complete package query result."""
    if value is None:
        value = ()
    coverage = None
    issues = []
    if isinstance(value, dict):
        if "rows" not in value:
            raise TypeError(dataset + " must be a row sequence or a package query result with rows.")
        coverage = value.get("coverage")
        if value.get("reconciliation") is not None:
            coverage = {**dict(coverage or {}), "reconciliation": copy.deepcopy(value["reconciliation"])}
        issues = list(value.get("issues") or [])
        value = value["rows"]
    if isinstance(value, (str, bytes, dict)):
        raise TypeError(dataset + " must contain package row dictionaries.")
    rows = list(value)
    if any(not isinstance(row, dict) or not isinstance(row.get("fields"), dict) for row in rows):
        raise TypeError(dataset + " must contain package row dictionaries with a fields object.")
    return rows, coverage, issues


def _coverage_info(raw, row_count, *, supplied=True):
    if not supplied:
        return {"supplied": False, "rows": 0, "state": "not_supplied", "complete": None}
    info = copy.deepcopy(raw) if isinstance(raw, dict) else {}
    complete = None
    if isinstance(raw, bool):
        complete = raw
    elif isinstance(raw, dict):
        if type(raw.get("complete")) is bool:
            complete = raw["complete"]
        state = _clean(raw.get("state") or raw.get("status"))
        state = state.casefold() if state else None
        if state in ("incomplete", "partial", "blocked", "withheld", "failed", "provisional"):
            complete = False
        elif complete is None and state in ("complete", "matched"):
            complete = True
        for key in ("withheld", "issues", "unreadable", "failed"):
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                complete = False
        reconciliation = raw.get("reconciliation")
        if isinstance(reconciliation, dict) and _clean(reconciliation.get("status")) not in (None, "matched", "ledger-only"):
            complete = False
        if complete is None and state is None and raw.get("withheld") == 0 and raw.get("issues") == 0:
            complete = True
    info.update({
        "supplied": True,
        "rows": row_count,
        "complete": complete,
        "state": "complete" if complete is True else ("incomplete" if complete is False else "unstated"),
    })
    return _json_safe(info)


def _coverage_overrides(value):
    if value is None:
        return {}
    if isinstance(value, bool):
        return {name: value for name in (*DATASETS, "payments")}
    if not isinstance(value, dict):
        raise TypeError("coverage must be a boolean or an object keyed by dataset.")
    nested = value.get("datasets")
    if isinstance(nested, dict):
        value = {**{key: item for key, item in value.items() if key != "datasets"}, **nested}
    if not value:
        return {}
    names = set(DATASETS) | {"payments", "transactions"}
    normalized = {}
    global_keys = {"complete", "state", "status", "withheld", "issues", "unreadable", "failed"}
    if not any(key in names or str(key).split(".")[-1] in names for key in value) and set(value) <= global_keys:
        return {name: copy.deepcopy(value) for name in (*DATASETS, "payments")}
    for key, item in value.items():
        name = str(key).split(".")[-1]
        if name == "transactions":
            name = "payments"
        if name not in (*DATASETS, "payments"):
            raise ValueError("Unknown coverage dataset: " + str(key) + ".")
        normalized[name] = item
    return normalized


def _coverage_complete(coverage, names):
    states = [coverage[name]["complete"] for name in names]
    if any(state is False for state in states):
        return False
    if all(state is True for state in states):
        return True
    return None


def _assumed(value):
    text = _clean(value)
    if text is None:
        return False
    return text.casefold().replace("_", "-").replace(" ", "-") in ("assumed", "scenario-assumed")


def _scenario(fields, *status_fields):
    explicit = fields.get("scenario_assumed")
    assumed = explicit is True or (isinstance(explicit, str) and explicit.strip().casefold() in ("true", "yes"))
    assumed = assumed or any(_assumed(fields.get(name)) for name in status_fields)
    return assumed, _clean(fields.get("scenario"))


def _base(dataset, row):
    fields = row["fields"]
    identity_field = IDENTITIES[dataset]
    identity = _clean(fields.get(identity_field))
    problems = [str(problem) for problem in (row.get("problems") or [])]
    if row.get("_non_evidence"):
        problems.append("The row is fenced out of evidence.")
    if row.get("_constants"):
        problems.append("The row relies on table-level constants without row references.")
    amount = _amount(fields.get("amount"))
    out = {
        identity_field: identity,
        "amount": _decimal_text(amount),
        "currency": _clean(fields.get("currency")),
        "note": _clean(fields.get("note")),
        "problems": problems,
        "duplicate_identity": False,
        "identity_conflict": False,
        "usable": False,
        "origin": _origin(dataset, row, identity),
        "_dataset": dataset,
        "_fields": fields,
        "_identity": identity,
        "_amount": amount,
        "_duplicate": False,
        "_has_amount": dataset != "claims",
    }
    return out


def _normalize(dataset, rows):
    out = []
    for row in rows:
        fields = row["fields"]
        item = _base(dataset, row)
        if dataset == "obligation_terms":
            item.update({
                "instrument": _clean(fields.get("instrument")), "version": _clean(fields.get("version")),
                "kind": _clean(fields.get("kind")), "payor": _clean(fields.get("payor")),
                "payee": _clean(fields.get("payee")), "start": _clean(fields.get("start")),
                "end": _clean(fields.get("end")), "frequency": _clean(fields.get("frequency")),
                "posture": _clean(fields.get("posture")),
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "posture")
        elif dataset == "charges":
            item.update({
                "term": _clean(fields.get("term")), "period": _clean(fields.get("period")),
                "due": _clean(fields.get("due")), "basis": _clean(fields.get("basis")),
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "basis")
        elif dataset == "payment_allocations":
            item.update({
                "payment": _clean(fields.get("payment")), "charge": _clean(fields.get("charge")),
                "reviewer": _clean(fields.get("reviewer")), "review": _clean(fields.get("review")),
                "term": None, "period": None,
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "review")
            item["reviewed"] = (_clean(fields.get("review")) or "").casefold() == "reviewed"
            item["counts_toward_reviewed_paid"] = False
            item["payment_verification"] = "not_supplied"
            item["payment_date"] = None
            item["payment_origin"] = None
            if item["_amount"] is not None and item["_amount"] < 0:
                item["problems"].append("A payment application amount must be nonnegative.")
        elif dataset == "credit_adjustments":
            item.update({
                "term": _clean(fields.get("term")), "charge": _clean(fields.get("charge")),
                "period": None, "effective": _clean(fields.get("effective")),
                "posture": _clean(fields.get("posture")),
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "posture")
        elif dataset == "claims":
            item.pop("amount")
            item.pop("currency")
            item.update({
                "kind": _clean(fields.get("kind")), "claimant": _clean(fields.get("claimant")),
                "against": _clean(fields.get("against")), "posture": _clean(fields.get("posture")),
                "date": _clean(fields.get("date")) or _clean(row.get("date")), "amounts": [],
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "posture")
        elif dataset == "claim_amounts":
            amount_kind = _clean(fields.get("amount_kind"))
            item.update({
                "claim": _clean(fields.get("claim")), "amount_kind": amount_kind.casefold() if amount_kind else None,
                "date": _clean(row.get("date")) or _clean(fields.get("date")),
                "basis": _clean(fields.get("basis")),
            })
            item["scenario_assumed"], item["scenario"] = _scenario(fields, "posture", "review", "basis")
        if item["_has_amount"] and item["currency"] is None:
            item["problems"].append("Missing currency.")
        item["problems"] = list(dict.fromkeys(item["problems"]))
        out.append(item)
    out.sort(key=_row_sort)
    return out


def _payment_rows(rows):
    out = []
    for row in rows:
        fields = row["fields"]
        payment = _clean(fields.get("transaction_id"))
        problems = [str(problem) for problem in (row.get("problems") or [])]
        if row.get("_non_evidence"):
            problems.append("The payment is fenced out of evidence.")
        if row.get("_constants"):
            problems.append("The payment relies on table-level constants without row references.")
        currency = _clean(fields.get("currency"))
        if currency is None:
            problems.append("Missing currency.")
        try:
            signed = package_reports.transaction_amount(fields)
        except ValueError as error:
            signed = None
            problems.append(str(error))
        day = package_reports._day(row.get("date") or fields.get("date"), "mdy")
        if day is None:
            problems.append("The payment has no usable posting date.")
        payment_amount = signed.copy_negate() if signed is not None else None
        out.append({
            "payment": payment, "date": day,
            "account": _clean(fields.get("account")), "owner": _clean(fields.get("owner")),
            "kind": _clean(fields.get("kind")), "amount": _decimal_text(signed),
            "payment_amount": _decimal_text(payment_amount),
            "currency": currency, "note": _clean(fields.get("description")),
            "problems": list(dict.fromkeys(problems)), "origin": _origin("payments", row, payment),
            "_fields": fields, "_identity": payment, "_signed": signed,
            "_payment_amount": payment_amount,
        })
    out.sort(key=_row_sort)
    return out


def _issue(issues, code, message, dataset=None, origin=None, **details):
    entry = {"code": code, "message": message}
    if dataset is not None:
        entry["dataset"] = dataset
    if origin is not None:
        entry["origin"] = copy.deepcopy(origin)
    entry.update(_json_safe(details))
    issues.append(entry)


def _duplicate_identities(rows, issues):
    groups = defaultdict(list)
    for row in rows:
        if row["_identity"] is not None:
            groups[row["_identity"]].append(row)
    for identity, entries in groups.items():
        if len(entries) == 1:
            continue
        signatures = {_canonical(entry["_fields"]) for entry in entries}
        for entry in entries:
            entry["duplicate_identity"] = True
            entry["identity_conflict"] = len(signatures) > 1
            entry["_duplicate"] = True
        origins = sorted((copy.deepcopy(entry["origin"]) for entry in entries), key=_origin_sort)
        _issue(
            issues, "duplicate_identity", "A declared stable identity occurs on more than one supplied row.",
            entries[0]["_dataset"], origins[0], identity=identity, conflicting=len(signatures) > 1, origins=origins,
        )


def _finish_usable(rows, issues):
    for row in rows:
        if row["_identity"] is None:
            _issue(issues, "missing_identity", "The row lacks its declared stable identity.", row["_dataset"], row["origin"])
        if row["_has_amount"] and row["_amount"] is None:
            _issue(issues, "unknown_amount", "The row has no readable exact decimal amount.", row["_dataset"], row["origin"])
        if row["problems"]:
            _issue(issues, "invalid_row", "The supplied package row has unresolved problems.", row["_dataset"], row["origin"], reasons=row["problems"])
        row["usable"] = bool(
            row["_identity"] is not None and not row["_duplicate"] and not row["problems"]
            and (not row["_has_amount"] or row["_amount"] is not None)
        )


def _unique_usable(rows):
    groups = defaultdict(list)
    for row in rows:
        if row["usable"]:
            groups[row["_identity"]].append(row)
    return {identity: entries[0] for identity, entries in groups.items() if len(entries) == 1}


def _measure(values):
    values = list(values)
    known = [value for value in values if value is not None]
    known_amount = _sum(known)
    complete = bool(values) and len(known) == len(values)
    return {
        "amount": _decimal_text(known_amount) if complete else None,
        "known_amount": _decimal_text(known_amount),
        "count": len(values), "known_count": len(known),
        "unknown_count": len(values) - len(known), "complete": complete,
    }


def _meta(term, term_id, charge_basis, period, currency, scenario_assumed=False, scenario=None):
    return {
        "term": term_id, "period": period,
        "kind": term.get("kind") if term else None,
        "payor": term.get("payor") if term else None,
        "payee": term.get("payee") if term else None,
        "currency": currency,
        "term_posture": term.get("posture") if term else None,
        "charge_basis": charge_basis,
        "scenario_assumed": bool(scenario_assumed), "scenario": scenario,
    }


def _meta_key(meta, charge=None):
    return (charge,) + tuple(meta.get(name) for name in GROUP_FIELDS)


def _charge_meta(charge, terms):
    term = terms.get(charge.get("term"))
    assumed = charge["scenario_assumed"] or bool(term and term["scenario_assumed"])
    scenario = charge.get("scenario") or (term.get("scenario") if term else None)
    return _meta(term, charge.get("term"), charge.get("basis"), charge.get("period"), charge.get("currency"), assumed, scenario)


def _link_rows(terms, charges, applications, credits, issues):
    term_map = _unique_usable(terms)
    charge_map = _unique_usable(charges)
    for charge in charges:
        term = term_map.get(charge.get("term"))
        charge["_term_row"] = term
        charge["_group_conflict"] = term is None
        charge["currency_conflict"] = bool(
            term and charge.get("currency") != term.get("currency")
        )
        if term is None:
            charge["_group_conflict"] = True
            _issue(issues, "unknown_term", "A charge does not resolve to one usable obligation term.", "charges", charge["origin"], term=charge.get("term"))
        else:
            charge["scenario_assumed"] = charge["scenario_assumed"] or term["scenario_assumed"]
            charge["scenario"] = charge["scenario"] or term.get("scenario")
        if charge["currency_conflict"]:
            charge["_group_conflict"] = True
            _issue(
                issues, "currency_mismatch", "A charge and its term use different currencies; neither is converted.",
                "charges", charge["origin"], expected=term.get("currency"), actual=charge.get("currency"),
            )

    for application in applications:
        charge = charge_map.get(application.get("charge"))
        application["_charge_row"] = charge
        application["_group_conflict"] = charge is None or charge["_group_conflict"]
        application["term"] = charge.get("term") if charge else None
        application["period"] = charge.get("period") if charge else None
        application["currency_conflict"] = bool(charge and application.get("currency") != charge.get("currency"))
        if charge is None:
            _issue(issues, "unknown_charge", "A payment application does not resolve to one usable charge.", "payment_allocations", application["origin"], charge=application.get("charge"))
        else:
            meta = _charge_meta(charge, term_map)
            application["scenario_assumed"] = application["scenario_assumed"] or meta["scenario_assumed"]
            application["scenario"] = application["scenario"] or meta["scenario"]
        if application["currency_conflict"]:
            application["_group_conflict"] = True
            _issue(
                issues, "currency_mismatch", "A payment application and its charge use different currencies; neither is converted.",
                "payment_allocations", application["origin"], expected=charge.get("currency"), actual=application.get("currency"),
            )
        usable_amount = application["usable"] and not application["currency_conflict"]
        application["_state_value"] = application["_amount"] if usable_amount else None

    for credit in credits:
        charge = charge_map.get(credit.get("charge")) if credit.get("charge") else None
        term = term_map.get(credit.get("term"))
        credit["_charge_row"] = charge
        credit["_term_row"] = term
        credit["period"] = charge.get("period") if charge else None
        link_conflict = bool(credit.get("charge") and charge is None)
        if credit.get("charge") and charge is None:
            _issue(issues, "unknown_charge", "A credit does not resolve to one usable charge.", "credit_adjustments", credit["origin"], charge=credit.get("charge"))
        if term is None:
            link_conflict = True
            _issue(issues, "unknown_term", "A credit does not resolve to one usable obligation term.", "credit_adjustments", credit["origin"], term=credit.get("term"))
        if charge and credit.get("term") != charge.get("term"):
            link_conflict = True
            _issue(issues, "credit_link_mismatch", "A credit and its charge name different obligation terms.", "credit_adjustments", credit["origin"])
        if charge is not None:
            meta = _charge_meta(charge, term_map)
            credit["scenario_assumed"] = credit["scenario_assumed"] or meta["scenario_assumed"]
            credit["scenario"] = credit["scenario"] or meta["scenario"]
        if term is not None:
            credit["scenario_assumed"] = credit["scenario_assumed"] or term["scenario_assumed"]
            credit["scenario"] = credit["scenario"] or term.get("scenario")
        expected_currency = charge.get("currency") if charge else (term.get("currency") if term else None)
        credit["currency_conflict"] = bool(expected_currency is not None and credit.get("currency") != expected_currency)
        if credit["currency_conflict"]:
            _issue(
                issues, "currency_mismatch", "A credit and its obligation use different currencies; neither is converted.",
                "credit_adjustments", credit["origin"], expected=expected_currency, actual=credit.get("currency"),
            )
        credit["_link_conflict"] = link_conflict
        credit["_state_value"] = credit["_amount"] if credit["usable"] and not link_conflict and not credit["currency_conflict"] else None
    return term_map, charge_map


def _grouped_payments(payment_rows, applications, coverage, issues, payments_supplied):
    by_payment = defaultdict(list)
    anonymous = []
    for row in payment_rows:
        if row["payment"] is None:
            anonymous.append(row)
            _issue(issues, "missing_payment_identity", "A supplied Accounting payment lacks transaction_id.", "payments", row["origin"])
        else:
            by_payment[row["payment"]].append(row)
    applications_by_payment = defaultdict(list)
    for application in applications:
        payment = application["payment"]
        if payment is None:
            application["payment_verification"] = "missing_payment_identity"
        elif payment in by_payment:
            applications_by_payment[payment].append(application)
        elif payments_supplied:
            application["payment_verification"] = "unmatched"
            if application["reviewed"] and not application["scenario_assumed"]:
                _issue(
                    issues, "unmatched_payment", "No supplied posting matches this reviewed application.",
                    "payment_allocations", application["origin"], payment=payment, charge=application["charge"],
                )
    out = []
    payment_coverage = _coverage_complete(coverage, ("payment_allocations", "payments"))
    for payment, rows in by_payment.items():
        rows = sorted(rows, key=_row_sort)
        linked = applications_by_payment[payment]
        ambiguous = len(rows) != 1
        payment_amount = rows[0]["_payment_amount"] if not ambiguous and not rows[0]["problems"] else None
        currency = rows[0].get("currency") if not ambiguous else None
        if ambiguous:
            _issue(
                issues, "ambiguous_payment", "A payment reference does not resolve to one usable supplied Accounting row.",
                "payments", rows[0]["origin"], payment=payment,
                origins=[row["origin"] for row in rows],
            )
        elif rows[0]["problems"]:
            _issue(
                issues, "invalid_payment", "The posting has unresolved problems.", "payments",
                rows[0]["origin"], payment=payment, reasons=rows[0]["problems"],
            )
        states = defaultdict(list)
        payment_values = []
        unresolved_charge = False
        for application in linked:
            currency_match = currency is not None and application.get("currency") == currency
            value = application["_amount"] if application["usable"] and currency_match else None
            key = (application.get("review"), application["scenario_assumed"], application.get("scenario"), application.get("currency"))
            states[key].append((application, value))
            if application["reviewed"] and not application["scenario_assumed"]:
                payment_values.append(value)
                unresolved_charge = unresolved_charge or application["_group_conflict"]
            if currency is not None and not currency_match:
                _issue(
                    issues, "currency_mismatch", "A payment application and its Accounting payment use different currencies.",
                    "payment_allocations", application["origin"], expected=currency, actual=application.get("currency"),
                )
        measure = _measure(payment_values)
        reviewed_sum = Decimal(measure["known_amount"]) if measure["known_amount"] is not None else None
        sign_conflict = payment_amount is not None and payment_amount < 0
        unresolved = payment_amount is None or currency is None or measure["unknown_count"] > 0
        overallocated = (payment_amount is not None and not sign_conflict
                         and reviewed_sum is not None and reviewed_sum > payment_amount)
        difference = None
        if not unresolved and not sign_conflict:
            allocated = reviewed_sum if reviewed_sum is not None else Decimal(0)
            difference = _subtract(payment_amount, allocated)
        for application in linked:
            if ambiguous:
                verification = "ambiguous"
            elif overallocated:
                verification = "overallocated"
            elif currency is not None and application.get("currency") != currency:
                verification = "currency_mismatch"
            elif unresolved or sign_conflict or not application["usable"]:
                verification = "unresolved"
            else:
                verification = "verified"
            application["payment_verification"] = verification
            if not ambiguous:
                application["payment_date"] = rows[0]["date"]
                application["payment_origin"] = rows[0]["origin"]
            application["counts_toward_reviewed_paid"] = (
                verification == "verified" and application["reviewed"] and not application["scenario_assumed"]
                and not application["_group_conflict"]
            )
        if sign_conflict:
            _issue(issues, "payment_sign_unresolved", "The Accounting row is not an outgoing payment; no unallocated payment is inferred.", "payments", rows[0]["origin"], payment=payment)
        if overallocated:
            _issue(
                issues, "payment_overallocated", "Reviewed applications exceed the supplied payment amount.",
                "payments", rows[0]["origin"], payment=payment, currency=currency,
                payment_amount=_decimal_text(payment_amount), reviewed_application_amount=_decimal_text(reviewed_sum),
                allocation_difference=_decimal_text(difference),
                origins=[row["origin"] for row in rows] + [app["origin"] for app in linked],
            )
        if payment_coverage is not True or unresolved_charge:
            difference = None
        state = "overallocated" if overallocated else "unresolved"
        if difference is not None:
            state = "overallocated" if difference < 0 else ("fully_allocated" if difference.is_zero() else "unallocated")
        application_states = []
        for (review, assumed, scenario, application_currency), entries in states.items():
            entries = sorted(entries, key=lambda pair: _row_sort(pair[0]))
            measured = _measure(value for _, value in entries)
            application_states.append({
                "review": review, "scenario_assumed": assumed, "scenario": scenario,
                "currency": application_currency, **measured,
                "applications": [app["allocation"] for app, _ in entries],
                "origins": [app["origin"] for app, _ in entries],
            })
        application_states.sort(key=lambda row: _canonical({key: value for key, value in row.items() if key != "origins"}))
        out.append({
            "payment": payment, "date": rows[0]["date"] if not ambiguous else None,
            "account": rows[0].get("account") if not ambiguous else None,
            "owner": rows[0].get("owner") if not ambiguous else None,
            "kind": rows[0].get("kind") if not ambiguous else None,
            "amount": _decimal_text(rows[0]["_signed"]) if not ambiguous else None,
            "payment_amount": _decimal_text(payment_amount), "currency": currency,
            "row_count": len(rows), "ambiguous": ambiguous,
            "recorded_rows": [{
                "date": row["date"], "amount": row["amount"], "payment_amount": row["payment_amount"],
                "currency": row.get("currency"), "account": row.get("account"),
                "problems": row["problems"], "origin": row["origin"],
            } for row in rows],
            "applications": [app["allocation"] for app in linked],
            "application_states": application_states,
            "reviewed_application": measure["amount"],
            "known_reviewed_application": measure["known_amount"],
            "allocation_difference": _decimal_text(difference),
            "unallocated_amount": _decimal_text(difference),
            "coverage_complete": payment_coverage, "state": state,
            "origins": [row["origin"] for row in rows],
        })
    for row in anonymous:
        out.append({
            "payment": None, "date": row.get("date"), "account": row.get("account"),
            "owner": row.get("owner"), "kind": row.get("kind"), "amount": row["amount"],
            "payment_amount": row["payment_amount"], "currency": row.get("currency"),
            "row_count": 1, "ambiguous": True,
            "recorded_rows": [{"amount": row["amount"], "payment_amount": row["payment_amount"], "currency": row.get("currency"),
                               "account": row.get("account"), "problems": row["problems"], "origin": row["origin"]}],
            "applications": [], "application_states": [], "reviewed_application": None,
            "known_reviewed_application": None, "allocation_difference": None, "unallocated_amount": None,
            "coverage_complete": False, "state": "unresolved", "origins": [row["origin"]],
        })
    out.sort(key=lambda row: (row.get("payment") or "", _canonical(row["origins"])))
    return out


def _new_group(meta, charge=None):
    return {
        "meta": meta, "charge": charge, "charge_values": [], "charge_ids": [], "applications": [], "credits": [],
        "conflict": False, "origins": [], "term_origins": [],
    }


def _obligation_totals(terms, charges, applications, credits, term_map, coverage, scope):
    groups = {}

    def get(meta, charge=None):
        if scope == "obligations":
            meta = {**meta, "period": None}
        key = _meta_key(meta, charge if scope == "charges" else None)
        if key not in groups:
            groups[key] = _new_group(meta, charge if scope == "charges" else None)
        return groups[key]

    if scope == "obligations":
        charge_terms = {charge.get("term") for charge in charges if charge.get("term")}
        credit_terms = {credit.get("term") for credit in credits if not credit.get("charge") and credit.get("term")}
        for term in terms:
            if term.get("term") in charge_terms or term.get("term") in credit_terms:
                continue
            meta = _meta(term if term["usable"] else None, term.get("term"), None, None, term.get("currency"), term["scenario_assumed"], term.get("scenario"))
            group = get(meta)
            group["term_origins"].append(term["origin"])
            group["conflict"] = group["conflict"] or not term["usable"]

    for charge in charges:
        meta = _charge_meta(charge, term_map)
        if scope == "periods" and not meta["period"]:
            continue
        if scope == "obligations" and not meta["term"]:
            continue
        group = get(meta, charge.get("charge"))
        group["charge_values"].append(charge["_amount"] if charge["usable"] else None)
        group["charge_ids"].append(charge.get("charge"))
        group["conflict"] = group["conflict"] or charge["_group_conflict"]
        group["origins"].append(charge["origin"])
        if charge.get("_term_row"):
            group["term_origins"].append(charge["_term_row"]["origin"])

    for application in applications:
        charge = application.get("_charge_row")
        if charge:
            meta = _charge_meta(charge, term_map)
            charge_id = charge.get("charge")
        else:
            if scope != "charges":
                continue
            meta = _meta(None, None, None, None, application.get("currency"), application["scenario_assumed"], application.get("scenario"))
            charge_id = application.get("charge")
        if scope == "periods" and not meta["period"]:
            continue
        if scope == "obligations" and not meta["term"]:
            continue
        group = get(meta, charge_id)
        group["applications"].append(application)
        group["origins"].append(application["origin"])
        if application["counts_toward_reviewed_paid"]:
            group["origins"].append(application["payment_origin"])
        if application["reviewed"] and not application["scenario_assumed"]:
            group["conflict"] = group["conflict"] or application["_group_conflict"] or application["payment_verification"] in (
                "ambiguous", "overallocated", "currency_mismatch",
            )

    for credit in credits:
        charge = credit.get("_charge_row")
        if credit.get("charge") and not charge:
            if scope != "charges":
                continue
            meta = _meta(None, None, None, None, credit.get("currency"), credit["scenario_assumed"], credit.get("scenario"))
            charge_id = credit.get("charge")
        elif charge:
            meta = _charge_meta(charge, term_map)
            charge_id = charge.get("charge")
        else:
            if scope == "periods":
                continue
            term = credit.get("_term_row")
            assumed = credit["scenario_assumed"] or bool(term and term["scenario_assumed"])
            scenario = credit.get("scenario") or (term.get("scenario") if term else None)
            meta = _meta(term, credit.get("term"), None, None, credit.get("currency"), assumed, scenario)
            charge_id = None
        if scope == "periods" and not meta["period"]:
            continue
        if scope == "obligations" and not meta["term"]:
            continue
        group = get(meta, charge_id)
        group["credits"].append(credit)
        group["origins"].append(credit["origin"])
        if credit.get("_term_row"):
            group["term_origins"].append(credit["_term_row"]["origin"])

    out = []
    for group in groups.values():
        meta = group["meta"]
        charged = _measure(group["charge_values"])
        state_groups = defaultdict(list)
        for application in group["applications"]:
            key = (application.get("review"), application["scenario_assumed"], application.get("scenario"))
            state_groups[key].append(application)
        application_states = []
        reviewed_apps = [app for app in group["applications"] if app["reviewed"] and not app["scenario_assumed"]]
        reviewed = _measure(app["_amount"] if app["counts_toward_reviewed_paid"] else None for app in reviewed_apps)
        for (review, assumed, scenario), entries in state_groups.items():
            entries = sorted(entries, key=_row_sort)
            measured = _measure(app["_state_value"] for app in entries)
            state = {
                "review": review, "scenario_assumed": assumed, "scenario": scenario, **measured,
                "applications": [app["allocation"] for app in entries],
                "origins": [app["origin"] for app in entries],
            }
            application_states.append(state)
        application_states.sort(key=lambda row: (row.get("review") or "", row["scenario_assumed"], row.get("scenario") or ""))
        credit_groups = defaultdict(list)
        for credit in group["credits"]:
            key = (credit.get("posture"), credit["scenario_assumed"], credit.get("scenario"))
            credit_groups[key].append(credit)
        credit_states = []
        for (posture, assumed, scenario), entries in credit_groups.items():
            entries = sorted(entries, key=_row_sort)
            credit_states.append({
                "posture": posture, "scenario_assumed": assumed, "scenario": scenario,
                **_measure(credit["_state_value"] for credit in entries),
                "credits": [credit["credit"] for credit in entries],
                "origins": [credit["origin"] for credit in entries],
            })
        credit_states.sort(key=lambda row: (row.get("posture") or "", row["scenario_assumed"], row.get("scenario") or ""))
        charged_amount = Decimal(charged["amount"]) if charged["amount"] is not None else None
        reviewed_amount = Decimal(reviewed["amount"]) if reviewed["amount"] is not None else None
        difference = None
        paid_charges = {app["charge"] for app in reviewed_apps if app["counts_toward_reviewed_paid"]}
        if (charged_amount is not None and reviewed_amount is not None and not group["conflict"]
                and paid_charges.issuperset(group["charge_ids"])):
            difference = _subtract(reviewed_amount, charged_amount)
        coverage_complete = _coverage_complete(coverage, ("obligation_terms", "charges", "payment_allocations", "payments"))
        complete = difference is not None and coverage_complete is True and not meta["scenario_assumed"]
        overpayment = underpayment = None
        payment_state = "scenario_assumed" if meta["scenario_assumed"] else "unresolved"
        direction = None
        if difference is not None:
            direction = "positive" if difference > 0 else ("negative" if difference < 0 else "zero")
            if complete:
                if difference > 0:
                    overpayment, underpayment, payment_state = _decimal_text(difference), "0", "overpayment"
                elif difference < 0:
                    overpayment, underpayment, payment_state = "0", _decimal_text(difference.copy_negate()), "underpayment"
                else:
                    overpayment = underpayment = "0"
                    payment_state = "balanced"
            else:
                payment_state = "coverage_incomplete" if coverage_complete is False else "coverage_unknown"
        origins = group["origins"] + group["term_origins"]
        origins = sorted((copy.deepcopy(origin) for origin in origins), key=_origin_sort)
        origins = list({_canonical(origin): origin for origin in origins}.values())
        row = {
            **{name: meta[name] for name in GROUP_FIELDS},
            "charged": charged["amount"], "known_charged": charged["known_amount"],
            "charge_count": charged["count"], "unknown_charge_count": charged["unknown_count"],
            "reviewed_paid": reviewed["amount"], "known_reviewed_paid": reviewed["known_amount"],
            "reviewed_application_count": reviewed["count"], "unknown_reviewed_application_count": reviewed["unknown_count"],
            "application_states": application_states, "credits": credit_states,
            "difference": _decimal_text(difference), "difference_direction": direction,
            "overpayment": overpayment, "underpayment": underpayment, "payment_state": payment_state,
            "coverage_complete": coverage_complete, "complete": complete, "conflicted": group["conflict"],
            "charge_ids": sorted({identity for identity in group["charge_ids"] if identity is not None}),
            "origins": origins,
        }
        if scope == "charges":
            row["charge"] = group["charge"]
        out.append(row)
    for row in out:
        row["application_ids"] = sorted({
            application for state in row["application_states"] for application in state["applications"] if application is not None
        })
        row["credit_ids"] = sorted({credit for state in row["credits"] for credit in state["credits"] if credit is not None})
    out.sort(key=lambda row: _canonical({key: value for key, value in row.items() if key not in ("origins", "application_states", "credits")}))
    return out


def _remaining_observations(entries, issues):
    dated = [(package_reports._day(entry["date"]), entry) for entry in entries]
    latest = max((day for day, _ in dated if day), default=None)
    candidates = [entry for day, entry in dated if day is None or day == latest]
    undated = [entry for day, entry in dated if day is None]
    if undated:
        origin = undated[0]["origin"]
        code, reason = "undated_remaining", "A remaining balance has no usable observation date."
    elif len(candidates) > 1:
        origin = candidates[0]["origin"]
        code, reason = "tied_remaining", "More than one remaining balance shares the latest observation date."
    else:
        return candidates, False
    _issue(issues, code, reason, "claim_amounts", origin,
           claim=candidates[0]["claim"], currency=candidates[0]["currency"],
           origins=[entry["origin"] for entry in candidates])
    return candidates, True


def _claim_totals(claims, claim_amounts, coverage, issues):
    claim_map = _unique_usable(claims)
    for amount in claim_amounts:
        claim = claim_map.get(amount.get("claim"))
        amount["_claim_row"] = claim
        amount["_reference_conflict"] = claim is None
        if claim is None:
            _issue(issues, "unknown_claim", "A claim amount does not resolve to one usable claim.", "claim_amounts", amount["origin"], claim=amount.get("claim"))
        else:
            amount["scenario_assumed"] = amount["scenario_assumed"] or claim["scenario_assumed"]
            amount["scenario"] = amount["scenario"] or claim.get("scenario")
    amounts_by_claim = defaultdict(list)
    for amount in claim_amounts:
        amounts_by_claim[amount.get("claim")].append(amount)
    for claim in claims:
        entries = sorted(amounts_by_claim.get(claim.get("claim"), []), key=_row_sort)
        claim["amounts"] = [_public(entry) for entry in entries]
    groups = defaultdict(list)
    for amount in claim_amounts:
        claim = amount.get("_claim_row")
        assumed = amount["scenario_assumed"] or bool(claim and claim["scenario_assumed"])
        scenario = amount.get("scenario") or (claim.get("scenario") if claim else None)
        key = (
            amount.get("claim"), amount.get("amount_kind"), amount.get("currency"),
            assumed, scenario,
            claim.get("kind") if claim else None, claim.get("claimant") if claim else None,
            claim.get("against") if claim else None, claim.get("posture") if claim else None,
        )
        groups[key].append(amount)
    out = []
    for key, entries in groups.items():
        claim_id, amount_kind, currency, assumed, scenario, kind, claimant, against, posture = key
        entries = sorted(entries, key=_row_sort)
        selection_conflict = False
        if amount_kind == "remaining":
            entries, selection_conflict = _remaining_observations(entries, issues)
        measured = _measure(
            entry["_amount"] if entry["usable"] and not entry["_reference_conflict"] and not selection_conflict else None
            for entry in entries
        )
        coverage_complete = _coverage_complete(coverage, ("claims", "claim_amounts"))
        if amount_kind == "remaining" and coverage_complete is not True:
            measured["amount"] = None
        conflicted = selection_conflict or any(entry["_reference_conflict"] for entry in entries)
        origins = [entry["origin"] for entry in entries]
        claim = entries[0].get("_claim_row")
        if claim:
            origins.append(claim["origin"])
        out.append({
            "claim": claim_id, "kind": kind, "claimant": claimant, "against": against,
            "claim_posture": posture, "amount_kind": amount_kind, "currency": currency,
            "scenario_assumed": assumed, "scenario": scenario, **measured,
            "coverage_complete": coverage_complete,
            "complete": measured["complete"] and coverage_complete is True and not conflicted,
            "conflicted": conflicted,
            "basis": sorted({entry.get("basis") for entry in entries if entry.get("basis") is not None}),
            "dates": sorted({entry.get("date") for entry in entries if entry.get("date") is not None}),
            "entries": [entry["entry"] for entry in entries],
            "origins": sorted(origins, key=_origin_sort),
        })
    out.sort(key=lambda row: _canonical({key: value for key, value in row.items() if key != "origins"}))
    return out


def _public(row):
    return copy.deepcopy({key: _json_safe(value) for key, value in row.items() if not key.startswith("_")})


def _package_issues(dataset, supplied_issues, issues):
    for problem in supplied_issues:
        if not isinstance(problem, dict):
            _issue(issues, "package_row_issue", str(problem), dataset)
            continue
        origin = problem.get("origin") if isinstance(problem.get("origin"), dict) else {
            "package": "accounting" if dataset == "payments" else PACKAGE,
            "dataset": "transactions" if dataset == "payments" else dataset,
            "id": problem.get("id"), "origin": problem.get("origin"),
        }
        _issue(issues, "package_row_issue", "; ".join(problem.get("reasons") or []) or "The package query reported an issue.", dataset, origin)


def calculate(
    obligation_terms=(), charges=(), payment_allocations=(), credit_adjustments=(),
    claims=(), claim_amounts=(), *, payments=None, coverage=None,
) -> dict:
    """Calculate one deterministic, JSON-serializable obligation and claim section.

    Every dataset is a sequence of package rows or a query result containing
    ``rows``, ``coverage``, and ``issues``. ``payments`` supplies the Accounting
    transactions posted through the caller's cutoff. Explicit
    ``coverage`` entries override query coverage and accept ``complete`` booleans.

    ``reviewed_paid`` counts only reviewed, non-scenario applications matched to
    usable postings. An unresolved application or a charge without a reviewed
    payment prevents a difference. Overpayment and underpayment require complete
    term, charge, application, and payment coverage. Credits and claims stay out
    of the difference. A remaining claim balance comes from its latest dated
    observation; individual payments and credits remain additive.
    """
    raw = {}
    query_coverages = {}
    supplied_issues = {}
    for dataset, value in (
        ("obligation_terms", obligation_terms), ("charges", charges),
        ("payment_allocations", payment_allocations), ("credit_adjustments", credit_adjustments),
        ("claims", claims), ("claim_amounts", claim_amounts),
    ):
        raw[dataset], query_coverages[dataset], supplied_issues[dataset] = _read_rows(value, dataset)
    payment_rows, payment_coverage, supplied_issues["payments"] = _read_rows(payments, "payments")
    payments_supplied = payments is not None
    overrides = _coverage_overrides(coverage)
    coverage_out = {}
    for dataset in DATASETS:
        selected = overrides.get(dataset, query_coverages[dataset])
        coverage_out[dataset] = _coverage_info(selected, len(raw[dataset]))
    selected = overrides.get("payments", payment_coverage)
    coverage_out["payments"] = _coverage_info(selected, len(payment_rows), supplied=payments_supplied)

    issues = []
    terms = _normalize("obligation_terms", raw["obligation_terms"])
    charge_rows = _normalize("charges", raw["charges"])
    applications = _normalize("payment_allocations", raw["payment_allocations"])
    credits = _normalize("credit_adjustments", raw["credit_adjustments"])
    claim_rows = _normalize("claims", raw["claims"])
    claim_amount_rows = _normalize("claim_amounts", raw["claim_amounts"])
    payment_input = _payment_rows(payment_rows)
    for dataset, rows in (
        ("obligation_terms", terms), ("charges", charge_rows), ("payment_allocations", applications),
        ("credit_adjustments", credits), ("claims", claim_rows), ("claim_amounts", claim_amount_rows),
    ):
        _duplicate_identities(rows, issues)
        _finish_usable(rows, issues)
        _package_issues(dataset, supplied_issues[dataset], issues)
    _package_issues("payments", supplied_issues["payments"], issues)
    term_map, _ = _link_rows(terms, charge_rows, applications, credits, issues)
    payment_out = _grouped_payments(payment_input, applications, coverage_out, issues, payments_supplied)
    claim_totals = _claim_totals(claim_rows, claim_amount_rows, coverage_out, issues)
    totals_out = {
        "charges": _obligation_totals(terms, charge_rows, applications, credits, term_map, coverage_out, "charges"),
        "periods": _obligation_totals(terms, charge_rows, applications, credits, term_map, coverage_out, "periods"),
        "obligations": _obligation_totals(terms, charge_rows, applications, credits, term_map, coverage_out, "obligations"),
        "claims": claim_totals,
    }
    issues.sort(key=lambda issue: _canonical(issue))
    public_rows = {
        "obligation_terms": terms, "charges": charge_rows, "payment_allocations": applications,
        "credit_adjustments": credits, "claims": claim_rows, "claim_amounts": claim_amount_rows,
    }
    provenance_rows = list(terms) + charge_rows + applications + credits + claim_rows + claim_amount_rows + payment_input
    inputs = sorted((copy.deepcopy(row["origin"]) for row in provenance_rows), key=_origin_sort)
    coverage_out = {name: coverage_out[name] for name in (*DATASETS, "payments")}
    coverage_out["unknown_amounts"] = {
        dataset: sum(row["_amount"] is None for row in rows)
        for dataset, rows in public_rows.items() if dataset != "claims"
    }
    coverage_out["unresolved_rows"] = {
        dataset: sum(not row["usable"] for row in rows) for dataset, rows in public_rows.items()
    }
    coverage_out["unresolved_rows"]["payment_allocations"] = sum(
        not app["usable"] or app["_group_conflict"]
        or (app["reviewed"] and not app["scenario_assumed"] and not app["counts_toward_reviewed_paid"])
        for app in applications
    )
    coverage_out["issues"] = len(issues)
    return {
        "schema": SCHEMA,
        "calculator": {"id": "financial-obligations", "version": CALCULATOR_VERSION},
        "rules": {
            "difference": "reviewed_paid - charged",
            "reviewed_paid": "reviewed applications matched to posted outgoing payments",
            "remaining_claim": "latest dated observation per claim, currency, and scenario",
            "credits_in_difference": False, "claims_in_actual_net": False,
            "schedule_generation": False, "currency_conversion": False,
        },
        "terms": [_public(row) for row in terms],
        "charges": [_public(row) for row in charge_rows],
        "applications": [_public(row) for row in applications],
        "credits": [_public(row) for row in credits],
        "payments": payment_out,
        "claims": [_public(row) for row in claim_rows],
        "totals": totals_out,
        "issues": issues,
        "coverage": coverage_out,
        "provenance": {"inputs": inputs},
    }
