"""Read-only Financial Chronology projections over installed Collator packages.

The first projection slice covers stable items, Accounting balances, selected
classifications, positions, allocations, and actual transfers. A request selects
Accounting value observations by their native row IDs and classification and
milestone assertions by their stable IDs::

    project(ws, {
        "as_of": "2090-06-30",
        "currency": "USD",
        "position": "instrument-2",
        "scenario": "reviewed example",
        "selected": {
            "values": ["balances/B17"],
            "classifications": ["classification-4"],
            "milestones": ["milestone-1"],
        },
    })

Without an explicit value selection, Accounting's ``balances/as_of`` report
selects the latest usable observation for the item and requested currency.
Classifications and milestones are never selected automatically. A milestone
named in ``selected.milestones`` may follow ``as_of``; that explicit selection
admits only that milestone, not any other future row. Allocations under a
position later than ``as_of`` are excluded from the snapshot and its input
fingerprint. Allocations, actual transfers, currencies, and classification
postures remain separate. All amounts are exact decimal strings; an unknown
amount is null, never zero.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from itertools import groupby

from . import CollatorError, award_performance, derived, financial_obligations, financial_reversals, package_reports, packages, receipts, records, sources, totals
from . import property_tracing
from .workspace import open_workspace

SCHEMA = "factualfilings.finance-chronology/0.1"
CALCULATOR_VERSION = "0.2.0"
PACKAGE = "financial-chronology"
ACCOUNTING = "accounting"
DATASETS = (
    "items", "milestones", "classifications", "positions", "allocations", "transfers",
    *financial_obligations.DATASETS,
)
ACCOUNTING_DATASETS = ("balances", "transactions")
OBLIGATION_DATASETS = financial_obligations.DATASETS
REQUEST_KEYS = {"as_of", "currency", "scenario", "position", "selected", "boundary", "for_export"}
SELECTION_KEYS = {"values", "classifications", "milestones"}


class ProjectionError(CollatorError):
    """An actionable projection refusal with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(code: str, message: str):
    raise ProjectionError(code, message)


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
    return totals.amount(value)


def _sum(values):
    values = list(values)
    return totals.exact_sum(values) if values else None


def _request(request):
    if not isinstance(request, dict):
        _fail("invalid_request", "Give the projection request as an object.")
    unknown = set(request) - REQUEST_KEYS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    as_of = request.get("as_of")
    if not isinstance(as_of, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", as_of):
        _fail("invalid_as_of", "Give as_of as an ISO calendar date (YYYY-MM-DD).")
    try:
        date.fromisoformat(as_of)
    except ValueError:
        _fail("invalid_as_of", "Give as_of as a real ISO calendar date (YYYY-MM-DD).")
    raw_currency = request.get("currency")
    if raw_currency is None:
        _fail("currency_required", "Choose one currency. Currencies are never converted or combined automatically.")
    if not isinstance(raw_currency, str):
        _fail("invalid_request", "currency must be nonempty text.")
    currency = _clean(raw_currency)
    if currency is None:
        _fail("currency_required", "Choose one currency. Currencies are never converted or combined automatically.")
    normalized = {
        "as_of": as_of,
        "currency": currency,
        "scenario": None,
        "position": None,
        "selected": {name: [] for name in sorted(SELECTION_KEYS)},
        "boundary": request.get("boundary"),
        "for_export": request.get("for_export", False),
    }
    for key in ("scenario", "position"):
        value = request.get(key)
        if value is not None and not isinstance(value, str):
            _fail("invalid_request", key + " must be text or null.")
        normalized[key] = _clean(value)
    if normalized["boundary"] not in (None, "ai", "local"):
        _fail("invalid_boundary", "The read boundary must be ai or local when supplied.")
    if type(normalized["for_export"]) is not bool:
        _fail("invalid_request", "for_export must be true or false.")
    selected = request.get("selected", {})
    if not isinstance(selected, dict) or set(selected) - SELECTION_KEYS:
        _fail("invalid_selection", "selected may contain only values, classifications, and milestones lists.")
    for name in sorted(SELECTION_KEYS):
        values = selected.get(name, [])
        if not isinstance(values, list) or any(not isinstance(v, str) or not _clean(v) for v in values):
            _fail("invalid_selection", "selected." + name + " must be a list of nonempty IDs.")
        values = [_clean(v) for v in values]
        if len(set(values)) != len(values):
            _fail("invalid_selection", "selected." + name + " contains a repeated ID.")
        normalized["selected"][name] = sorted(values)
    return normalized


def _read(ws, manifest, dataset, request, *, all_dates=False):
    dataset_spec = packages.capabilities(manifest)["datasets"][dataset]
    until = request["as_of"] if dataset_spec.get("date") and not all_dates else None
    result = package_reports.query(
        ws, manifest["id"], dataset, until=until,
        boundary=request["boundary"], for_export=request["for_export"],
    )
    return _filtered(result, lambda row: True) if until is not None else result


def _filtered(result, keep, *, keep_issue=None):
    """Remove out-of-scope rows and their findings without retaining their identities."""
    rows = [row for row in result["rows"] if keep(row)]
    kept_ids = {row["id"] for row in rows}
    removed = {
        row["id"] for row in result["rows"]
        if row["id"] not in kept_ids and not (keep_issue and keep_issue(row))
    }
    issues = [issue for issue in result.get("issues", []) if issue.get("id") not in removed]
    coverage = dict(result["coverage"])
    coverage.update(visible=len(rows), selected=len(rows), issues=len(issues))
    return {**result, "rows": rows, "issues": issues, "coverage": coverage}


class _Projection:
    def __init__(self, ws, request, financial, accounting, data, balance_report, all_positions, all_charges, all_transactions):
        self.ws = ws
        self.request = request
        self.financial = financial
        self.accounting = accounting
        self.data = data
        self.balance_report = balance_report
        self.declared_position_ids = {
            _clean(row["fields"].get("position")) for row in all_positions["rows"]
            if _clean(row["fields"].get("position")) is not None
        }
        as_of_positions = {
            _clean(row["fields"].get("position")) for row in all_positions["rows"]
            if not (row.get("date") and row["date"] > request["as_of"])
        } - {None}
        future_positions = {
            _clean(row["fields"].get("position")) for row in all_positions["rows"]
            if row.get("date") and row["date"] > request["as_of"]
        } - {None} - as_of_positions
        self.data["allocations"] = _filtered(
            self.data["allocations"],
            lambda row: _clean(row["fields"].get("position")) not in future_positions,
        )
        as_of_charges = {
            _clean(row["fields"].get("charge")) for row in all_charges["rows"]
            if not (row.get("date") and row["date"] > request["as_of"])
        } - {None}
        future_charges = {
            _clean(row["fields"].get("charge")) for row in all_charges["rows"]
            if row.get("date") and row["date"] > request["as_of"]
        } - {None} - as_of_charges
        tx_dates_by_payment = defaultdict(list)
        for row in all_transactions["rows"]:
            payment = _clean(row["fields"].get("transaction_id"))
            if payment is not None:
                tx_dates_by_payment[payment].append(row.get("date"))
        future_payments = {
            payment for payment, dates in tx_dates_by_payment.items()
            if dates and all(day is not None and day > request["as_of"] for day in dates)
        }
        self.data["payment_allocations"] = _filtered(
            self.data["payment_allocations"],
            lambda row: (
                _clean(row["fields"].get("charge")) not in future_charges
                and _clean(row["fields"].get("payment")) not in future_payments
            ),
        )
        self.data["credit_adjustments"] = _filtered(
            self.data["credit_adjustments"],
            lambda row: _clean(row["fields"].get("charge")) not in future_charges,
        )
        self.issues = []
        self.events = []
        self.origins = {}
        self.source_hashes = {}
        self.revision_cache = {}
        self.rows_by_id = {
            dataset: {row["id"]: row for row in result["rows"]}
            for dataset, result in data.items()
        }
        self.items = {}
        self.invalid_items = False
        self.explicit_values = {}
        self.selected_classifications = {}
        self.classification_by_id = {}
        self.position_by_id = {}
        self.allocation_by_id = {}

    def origin(self, package, dataset, row):
        key = (package, dataset, row["id"])
        if key in self.origins:
            return dict(self.origins[key])
        sid = row.get("source")
        if sid and sid not in self.source_hashes:
            self.source_hashes[sid] = sources.load_meta(self.ws, sid)["sha256"]
        rid = row["id"]
        if rid not in self.revision_cache:
            history = records.history(self.ws, rid)
            self.revision_cache[rid] = [entry["seq"] for entry in history if isinstance(entry.get("seq"), int)]
        revisions = self.revision_cache[rid]
        origin = {
            "package": package,
            "dataset": dataset,
            "id": rid,
            "table": row.get("table"),
            "source": sid,
            "origin": row.get("origin"),
            "source_sha256": self.source_hashes.get(sid) if sid else None,
            "revision": revisions[-1] if revisions else None,
            "revisions": revisions,
        }
        self.origins[key] = origin
        return dict(origin)

    def issue(self, code, message, *, package=PACKAGE, dataset=None, origin=None, severity="warning", **details):
        entry = {"code": code, "severity": severity, "message": message}
        if package is not None:
            entry["package"] = package
        if dataset is not None:
            entry["dataset"] = dataset
        if origin is not None:
            entry["origin"] = origin
        entry.update(details)
        self.issues.append(entry)

    def usable(self, dataset):
        return [row for row in self.data[dataset]["rows"] if not row.get("problems")]

    def _value_defaults(self):
        defaults = {}
        for group in self.balance_report["groups"]:
            for ref in group["rows"]:
                row = self.rows_by_id["balances"].get(ref["id"])
                if row is None:
                    continue
                item = _clean(row["fields"].get("account"))
                currency = _clean(row["fields"].get("currency"))
                if item and currency:
                    key = (item, currency)
                    if key in defaults and defaults[key] != row["id"]:
                        self.issue(
                            "accounting_selection_conflict",
                            "Accounting returned more than one latest balance for an item and currency.",
                            package=ACCOUNTING, dataset="balances", item=item, currency=currency,
                        )
                        defaults[key] = None
                    else:
                        defaults[key] = row["id"]
        return {key: value for key, value in defaults.items() if value is not None}

    def _unplaced_balances(self):
        balance_by_id = self.rows_by_id["balances"]
        return any(
            issue.get("id") not in balance_by_id
            for issue in self.data["balances"].get("issues", [])
        ) or any(
            _clean(row["fields"].get("account")) is None
            or _clean(row["fields"].get("currency")) is None
            for row in self.data["balances"]["rows"]
        )

    def _balance_tie_resolved(self, problem):
        reasons = list(problem.get("reasons") or [])
        if "Multiple entries for the same identity on the latest date." not in reasons:
            return False
        row = self.rows_by_id["balances"].get(problem.get("id"))
        item = _clean(row["fields"].get("account")) if row is not None else None
        item_row = self.items.get(item) if item is not None else None
        selected_obs = item_row["value"]["observation"] if item_row is not None else None
        return bool(selected_obs is not None and item in self.explicit_values)

    def _build_items_and_values(self):
        lifetimes = property_tracing.lifetimes(self)
        usable_items = property_tracing.item_rows(self.data)
        if len(usable_items) != len(self.data["items"]["rows"]):
            self.invalid_items = True
        for row in usable_items:
            fields = row["fields"]
            item = _clean(fields.get("item"))
            kind = (_clean(fields.get("kind")) or "").casefold()
            origin = self.origin(PACKAGE, "items", row)
            if kind not in ("asset", "debt"):
                self.invalid_items = True
                self.issue(
                    "invalid_item_kind", "A stable item kind must be asset or debt.",
                    dataset="items", origin=origin, item=item,
                )
                continue
            self.items[item] = {
                "item": item,
                "kind": kind,
                "title": _clean(fields.get("title")),
                "owner": _clean(fields.get("owner")),
                "note": _clean(fields.get("note")),
                "origin": origin,
            }

        balances = self.data["balances"]["rows"]
        balance_by_id = self.rows_by_id["balances"]
        for row in balances:
            reasons = property_tracing.amount_problems(row, "balance")
            if not reasons:
                continue
            self.issue(
                "value_evidence_required",
                "A notes-fenced or constant-supplied balance cannot establish a stock amount.",
                package=ACCOUNTING, dataset="balances", origin=self.origin(ACCOUNTING, "balances", row),
                item=_clean(row["fields"].get("account")), reasons=reasons,
            )
        for selected_id in self.request["selected"]["values"]:
            row = balance_by_id.get(selected_id)
            if row is None:
                _fail(
                    "invalid_value_selection",
                    "Selected value " + selected_id + " is not a visible Accounting balance through the as_of date.",
                )
            item = _clean(row["fields"].get("account"))
            if item not in self.items:
                _fail("invalid_value_selection", "Selected value " + selected_id + " does not belong to a usable stable item.")
            currency = _clean(row["fields"].get("currency"))
            if currency != self.request["currency"]:
                _fail(
                    "currency_mismatch",
                    "Selected value " + selected_id + " is not in the requested currency; request that currency separately.",
                )
            if item in self.explicit_values:
                _fail("conflicting_value_selection", "Choose at most one value observation for each item and projection.")
            self.explicit_values[item] = selected_id

        defaults = self._value_defaults()
        withheld_balances = (
            self.data["balances"]["coverage"].get("withheld", 0) > 0
            or self.balance_report["coverage"].get("withheld", 0) > 0
        )
        unplaced_balances = self._unplaced_balances()
        balances_limited = withheld_balances or unplaced_balances
        candidates = defaultdict(list)
        for row in balances:
            item = _clean(row["fields"].get("account"))
            if item in self.items:
                candidates[item].append(row)

        for item_id in sorted(self.items):
            item = self.items[item_id]
            observations = []
            item_candidates = sorted(candidates[item_id], key=lambda row: (row.get("date") or "", row["id"]))
            for row in item_candidates:
                fields = row["fields"]
                amount = None if property_tracing.amount_problems(row) else _amount(fields.get("balance"))
                currency = _clean(fields.get("currency"))
                observation = {
                    "observation": row["id"],
                    "date": row.get("date"),
                    "amount": _decimal_text(amount),
                    "recorded_amount": fields.get("balance"),
                    "currency": currency,
                    "accounting_kind": _clean(fields.get("kind")),
                    "owner": _clean(fields.get("owner")),
                    "institution": _clean(fields.get("institution")),
                    "description": _clean(fields.get("description")),
                    "selected": False,
                    "in_request_currency": currency == self.request["currency"],
                    "problems": list(row.get("problems") or []),
                    "origin": self.origin(ACCOUNTING, "balances", row),
                }
                if row.get("_non_evidence"):
                    observation["_non_evidence"] = True
                if row.get("_constants"):
                    observation["_constants"] = list(row["_constants"])
                observations.append(observation)
                self.events.append({
                    "event": "value_observation",
                    "date": row.get("date"),
                    "package": ACCOUNTING,
                    "dataset": "balances",
                    "id": row["id"],
                    "item": item_id,
                    "amount": _decimal_text(amount),
                    "currency": currency,
                    "origin": self.origin(ACCOUNTING, "balances", row),
                })

            selected_id = self.explicit_values.get(item_id)
            basis = "request" if selected_id else None
            if selected_id is None and not balances_limited:
                selected_id = defaults.get((item_id, self.request["currency"]))
                basis = "accounting_as_of" if selected_id else None
            selected_row = balance_by_id.get(selected_id) if selected_id else None
            if selected_row is not None:
                amount = None if property_tracing.amount_problems(selected_row) else _amount(selected_row["fields"].get("balance"))
                value = {
                    "amount": _decimal_text(amount),
                    "currency": _clean(selected_row["fields"].get("currency")),
                    "date": selected_row.get("date"),
                    "observation": selected_id,
                    "basis": basis,
                    "state": "known" if amount is not None else "unknown",
                }
            else:
                in_currency = [
                    row for row in item_candidates
                    if _clean(row["fields"].get("currency")) == self.request["currency"]
                ]
                withheld_coverage = withheld_balances
                if withheld_coverage:
                    state = "unresolved_withheld"
                elif unplaced_balances:
                    state = "unresolved"
                elif not item_candidates:
                    state = "missing"
                elif not in_currency:
                    state = "unavailable_in_currency"
                else:
                    state = "unresolved"
                value = {
                    "amount": None,
                    "currency": self.request["currency"],
                    "date": None,
                    "observation": None,
                    "basis": None,
                    "state": state,
                    "withheld_coverage": bool(withheld_coverage),
                }
            for observation in observations:
                observation["selected"] = observation["observation"] == selected_id
            other_currencies = sorted({
                observation["currency"] for observation in observations
                if observation["currency"] and observation["currency"] != self.request["currency"]
            })
            if other_currencies:
                self.issue(
                    "currency_separated",
                    "Observations in other currencies remain separate and are not converted.",
                    package=ACCOUNTING, dataset="balances", item=item_id,
                    currency=self.request["currency"], other_currencies=other_currencies, severity="info",
                )
            item["value"] = value
            item["value_observations"] = observations
            property_tracing.snapshot_scope(item, lifetimes[item_id], self.request["as_of"])
            if item["value"]["observation"] is None:
                if item_id in self.explicit_values:
                    del self.explicit_values[item_id]
                if item["lifetime"]["state"] == "in_scope":
                    if item["value"]["state"] == "missing":
                        if withheld_balances:
                            item["value"]["state"] = "unresolved_withheld"
                            item["value"]["withheld_coverage"] = True
                        elif unplaced_balances:
                            item["value"]["state"] = "unresolved"
                elif item["lifetime"]["state"] == "unresolved_withheld":
                    item["value"]["withheld_coverage"] = True
                elif "withheld_coverage" in item["value"]:
                    item["value"]["withheld_coverage"] = False
            if item["lifetime"]["state"] == "in_scope" and withheld_balances:
                item["value"]["withheld_coverage"] = True
                self.issue(
                    "value_coverage_withheld",
                    "Withheld Accounting balances prevent a complete value conclusion for this item.",
                    package=ACCOUNTING, dataset="balances", item=item_id,
                    currency=self.request["currency"],
                )
            selected_row = balance_by_id.get(item["value"]["observation"])
            item["stable_owner"] = item["owner"]
            item["observed_owner"] = _clean(selected_row["fields"].get("owner")) if selected_row is not None else None
            item["party"] = item["observed_owner"] if selected_row is not None else item["stable_owner"]
            item["party_basis"] = "balance_owner" if selected_row is not None else "item_owner"

    def _build_classifications(self):
        for row in self.usable("classifications"):
            fields = row["fields"]
            decision = _clean(fields.get("decision"))
            item = _clean(fields.get("item"))
            if item not in self.items:
                self.issue(
                    "unknown_item", "A classification names no usable stable item.",
                    dataset="classifications", origin=self.origin(PACKAGE, "classifications", row), item=item,
                )
                continue
            self.classification_by_id[decision] = row
        for decision in self.request["selected"]["classifications"]:
            row = self.classification_by_id.get(decision)
            if row is None:
                _fail(
                    "invalid_classification_selection",
                    "Selected classification " + decision + " is not a usable visible assertion through the as_of date.",
                )
            item = _clean(row["fields"].get("item"))
            component = _clean(row["fields"].get("component"))
            key = (item, component)
            if key in self.selected_classifications:
                _fail(
                    "conflicting_classification_selection",
                    "Choose at most one classification assertion for each item and component.",
                )
            self.selected_classifications[key] = decision

        for item_id in sorted(self.items):
            observations = []
            for row in self.usable("classifications"):
                fields = row["fields"]
                if _clean(fields.get("item")) != item_id:
                    continue
                decision = _clean(fields.get("decision"))
                component = _clean(fields.get("component"))
                if decision not in self.classification_by_id:
                    continue
                observation = {
                    "decision": decision,
                    "item": item_id,
                    "component": component,
                    "classification": _clean(fields.get("classification")),
                    "posture": _clean(fields.get("posture")),
                    "asserted_by": _clean(fields.get("asserted_by")),
                    "date": row.get("date"),
                    "reason": _clean(fields.get("reason")),
                    "reviewer": _clean(fields.get("reviewer")),
                    "review": _clean(fields.get("review")),
                    "selected": self.selected_classifications.get((item_id, component)) == decision,
                    "origin": self.origin(PACKAGE, "classifications", row),
                }
                observation["review_eligible"] = property_tracing.classification_permitted(row)
                if observation["selected"] and not observation["review_eligible"]:
                    self.issue(
                        "classification_review_required",
                        "This assertion remains visible but cannot classify an amount without eligible review and evidence.",
                        dataset="classifications", origin=observation["origin"], item=item_id,
                        component=component, decision=decision,
                    )
                observations.append(observation)
                self.events.append({
                    "event": "classification",
                    "date": row.get("date"),
                    "package": PACKAGE,
                    "dataset": "classifications",
                    "id": row["id"],
                    "decision": decision,
                    "item": item_id,
                    "component": component,
                    "classification": observation["classification"],
                    "posture": observation["posture"],
                    "review": observation["review"],
                    "review_eligible": observation["review_eligible"],
                    "selected": observation["selected"],
                    "origin": observation["origin"],
                })
            observations.sort(key=lambda o: (o["date"] or "", o["component"] or "", o["decision"] or ""))
            self.items[item_id]["classification_observations"] = observations
            by_component = defaultdict(list)
            for observation in observations:
                by_component[observation["component"]].append(observation)
            for component, choices in sorted(by_component.items()):
                selected = next((o for o in choices if o["selected"]), None)
                permitted = selected is not None and self._classification_for(item_id, component)[0] is not None
                if len(choices) > 1:
                    self.issue(
                        "competing_classifications",
                        "Competing classification assertions remain visible until one is explicitly selected.",
                        dataset="classifications", origin=(selected or choices[0])["origin"],
                        item=item_id, component=component,
                        decisions=[o["decision"] for o in choices], resolved=permitted,
                        severity="info" if permitted else "warning",
                    )
                if selected is None:
                    self.issue(
                        "classification_unselected", "No classification assertion is selected for this item and component.",
                        dataset="classifications", origin=choices[0]["origin"], item=item_id, component=component,
                    )
            whole_id, _, _ = self._classification_for(item_id, "whole")
            whole = next((o for o in observations if o["decision"] == whole_id), None)
            whole_candidates = [o for o in observations if o["component"] == "whole"]
            self.items[item_id]["classification"] = whole
            self.items[item_id]["classification_state"] = (
                "selected" if whole else ("unselected" if whole_candidates else "missing")
            )

    def _build_milestones(self):
        usable = {_clean(row["fields"].get("milestone")): row for row in self.usable("milestones")}
        for milestone in self.request["selected"]["milestones"]:
            if milestone not in usable:
                _fail(
                    "invalid_milestone_selection",
                    "Selected milestone " + milestone + " is not a usable visible assertion; selected milestones may follow as_of.",
                )
        selected = set(self.request["selected"]["milestones"])
        for milestone, row in sorted(usable.items()):
            fields = row["fields"]
            self.events.append({
                "event": "milestone",
                "date": row.get("date"),
                "package": PACKAGE,
                "dataset": "milestones",
                "id": row["id"],
                "milestone": milestone,
                "milestone_kind": _clean(fields.get("kind")),
                "posture": _clean(fields.get("posture")),
                "asserted_by": _clean(fields.get("asserted_by")),
                "selected": milestone in selected,
                "after_as_of": bool(row.get("date") and row["date"] > self.request["as_of"]),
                "origin": self.origin(PACKAGE, "milestones", row),
            })

    def _build_positions(self):
        for row in self.usable("positions"):
            position = _clean(row["fields"].get("position"))
            self.position_by_id[position] = row
        selected = self.request["position"]
        if selected is not None and selected not in self.position_by_id:
            _fail("invalid_position_selection", "The selected position is not usable and visible through the as_of date.")
        self.positions = []
        for position, row in sorted(self.position_by_id.items()):
            fields = row["fields"]
            superseded_by = sorted(
                other for other, candidate in self.position_by_id.items()
                if _clean(candidate["fields"].get("supersedes")) == position
            )
            supersedes = _clean(fields.get("supersedes"))
            origin = self.origin(PACKAGE, "positions", row)
            if supersedes and supersedes not in self.position_by_id:
                self.issue(
                    "unknown_superseded_position",
                    "A position names an earlier position that is not visible through the as_of date.",
                    dataset="positions", origin=origin,
                    position=position, supersedes=supersedes,
                )
            elif supersedes:
                seen = [position]
                visited = {position}
                cursor = supersedes
                while cursor and cursor in self.position_by_id:
                    if cursor in visited:
                        if cursor == position:
                            self.issue(
                                "position_supersession_cycle",
                                "A position cannot supersede itself or participate in a supersession cycle.",
                                dataset="positions", origin=origin,
                                position=position, supersedes=supersedes, cycle=[*seen, cursor],
                            )
                        break
                    visited.add(cursor)
                    seen.append(cursor)
                    cursor = _clean(self.position_by_id[cursor]["fields"].get("supersedes"))
            effective = _clean(fields.get("effective"))
            termination = _clean(fields.get("termination"))
            eff_day = package_reports._day(effective) if effective else None
            term_day = package_reports._day(termination) if termination else None
            if eff_day and term_day and eff_day > term_day:
                self.issue(
                    "position_date_order_conflict",
                    "A position's effective date follows its termination date.",
                    dataset="positions", origin=origin,
                    position=position, effective=eff_day, termination=term_day,
                )
            out = {
                "position": position,
                "date": row.get("date"),
                "effective": effective,
                "termination": termination,
                "kind": _clean(fields.get("kind")),
                "party": _clean(fields.get("party")),
                "version": _clean(fields.get("version")),
                "supersedes": supersedes,
                "superseded_by": superseded_by,
                "note": _clean(fields.get("note")),
                "selected": position == selected,
                "origin": origin,
            }
            self.positions.append(out)
            self.events.append({
                "event": "position",
                "date": row.get("date"),
                "effective": out["effective"],
                "termination": out["termination"],
                "package": PACKAGE,
                "dataset": "positions",
                "id": row["id"],
                "position": position,
                "position_kind": out["kind"],
                "party": out["party"],
                "version": out["version"],
                "supersedes": supersedes,
                "selected": out["selected"],
                "origin": out["origin"],
            })
            if out["selected"] and superseded_by:
                self.issue(
                    "position_superseded",
                    "The selected position has a later version; it remains the explicit projection choice.",
                    dataset="positions", origin=out["origin"], position=position,
                    superseded_by=superseded_by, severity="info",
                )

    def _classification_for(self, item, component):
        decision = self.selected_classifications.get((item, component))
        row = self.classification_by_id.get(decision) if decision else None
        if not property_tracing.classification_permitted(row):
            return None, None, None
        return decision, _clean(row["fields"].get("classification")), _clean(row["fields"].get("posture"))

    def _build_allocations(self):
        self.allocations = []
        self.allocation_states = {}
        remainder_groups = defaultdict(list)
        total_groups = defaultdict(list)
        balance_data = self.data["balances"]
        balances_limited = bool(
            balance_data["coverage"].get("withheld", 0)
            or self.balance_report["coverage"].get("withheld", 0)
            or self._unplaced_balances()
        )
        for row in self.usable("allocations"):
            fields = row["fields"]
            allocation = _clean(fields.get("allocation"))
            self.allocation_by_id[allocation] = row
            position = _clean(fields.get("position"))
            item = _clean(fields.get("item"))
            component = _clean(fields.get("component"))
            party = _clean(fields.get("party"))
            share = _amount(fields.get("share")) if _clean(fields.get("share")) is not None else None
            explicit = _amount(fields.get("amount")) if _clean(fields.get("amount")) is not None else None
            currency = _clean(fields.get("currency"))
            origin = self.origin(PACKAGE, "allocations", row)
            item_row = self.items.get(item)
            position_row = self.position_by_id.get(position)
            review = _clean(fields.get("review"))
            eligible = ((review or "").casefold() or None) in award_performance._ACCEPTED_REVIEW
            if not eligible:
                self.issue("allocation_review_required", "An unconfirmed allocation is excluded from projected amounts.",
                           dataset="allocations", origin=origin, allocation=allocation)
            award_basis = award_performance.measure_basis(fields)
            valuation = award_performance.valuation(
                fields, item_row, self.request, origin, balances_limited,
                balances_by_id=self.rows_by_id["balances"],
            )
            projected = None
            projected_currency = None
            basis = None
            derived_amount = None
            if item_row is None:
                self.issue("unknown_item", "An allocation names no usable stable item.", dataset="allocations", origin=origin, item=item)
            if position_row is None:
                orphan = position not in self.declared_position_ids
                self.issue(
                    "orphan_position" if orphan else "unknown_position",
                    "An allocation names no declared position." if orphan else
                    "An allocation names a position that is not usable through the as_of date.",
                    dataset="allocations", origin=origin, position=position,
                )
            foreign_currency = currency is not None and currency != self.request["currency"]
            negative_share = share is not None and share < 0
            if negative_share:
                self.issue(
                    "invalid_allocation_share", "An allocation share must be nonnegative.",
                    dataset="allocations", origin=origin, allocation=allocation, share=_decimal_text(share),
                )
            if eligible and item_row is not None and position_row is not None:
                value = _amount(valuation["amount"])
                if valuation["state"] == "unstated" and not _clean(fields.get("award_basis")) and component == "whole":
                    selected_obs = next((obs for obs in item_row["value_observations"] if obs["selected"]), None)
                    if not award_performance._balance_non_evidence(selected_obs, self.rows_by_id["balances"]):
                        value = _amount(item_row["value"]["amount"])
                if not foreign_currency and not negative_share and share is not None and value is not None:
                    derived_amount = derived._exact_multiply(value, share)
                if share is None and explicit is None:
                    self.issue(
                        "allocation_without_measure", "An allocation has neither an explicit amount nor a share.",
                        dataset="allocations", origin=origin, allocation=allocation,
                    )
                elif not foreign_currency and not negative_share and component != "whole" and share is not None and value is None:
                    self.issue(
                        "component_share_unverified" if explicit is not None else "component_value_unavailable",
                        "A component share is not applied to the whole item's value.",
                        dataset="allocations", origin=origin, allocation=allocation, component=component,
                    )
                if (award_basis == "unsupported" or (award_basis == "fixed_amount" and explicit is None)
                        or (award_basis == "floating_share" and share is None)):
                    self.issue(
                        "invalid_award_basis", "The stated award basis needs a corresponding amount or share.",
                        dataset="allocations", origin=origin, allocation=allocation,
                    )
                elif foreign_currency:
                    self.issue(
                        "allocation_currency_mismatch", "An allocation in another currency is not converted or combined.",
                        dataset="allocations", origin=origin, allocation=allocation,
                        currency=currency, requested_currency=self.request["currency"],
                    )
                elif negative_share:
                    pass
                elif explicit is not None and award_basis != "floating_share":
                    if currency is None:
                        self.issue(
                            "allocation_currency_missing", "An explicit allocation amount needs a currency.",
                            dataset="allocations", origin=origin, allocation=allocation,
                        )
                    elif award_basis == "amount_and_share" and (component == "whole" or valuation["state"] != "unstated"):
                        if valuation["state"] == "unstated" and derived_amount != explicit:
                            self.issue(
                                "allocation_consistency_unknown", "The instrument states an amount and share without a valuation to compare them.",
                                dataset="allocations", origin=origin, allocation=allocation, severity="info",
                            )
                            projected, projected_currency, basis = explicit, currency, "amount"
                            derived_amount = None
                        elif value is None:
                            self.issue(
                                "allocation_consistency_unknown",
                                "The amount and share cannot be checked while the selected whole value is unknown.",
                                dataset="allocations", origin=origin, allocation=allocation,
                            )
                        elif derived_amount != explicit:
                            self.issue(
                                "allocation_measure_conflict", "The explicit amount and share times the selected value disagree.",
                                dataset="allocations", origin=origin, allocation=allocation,
                                share_amount=_decimal_text(derived_amount), explicit_amount=_decimal_text(explicit),
                            )
                        else:
                            projected, projected_currency, basis = explicit, currency, "amount_and_share"
                    else:
                        projected, projected_currency, basis = explicit, currency, "amount"
                elif share is not None and (component == "whole" or value is not None):
                    if value is None:
                        self.issue(
                            "allocation_value_unknown", "A share has no exact amount while the selected whole value is unknown.",
                            dataset="allocations", origin=origin, allocation=allocation,
                        )
                    else:
                        projected, projected_currency, basis = derived_amount, self.request["currency"], "share"

            decision, classification, posture = self._classification_for(item, component)
            out = {
                "allocation": allocation,
                "position": position,
                "position_kind": _clean(position_row["fields"].get("kind")) if position_row else None,
                "item": item,
                "component": component,
                "party": party,
                "share": _decimal_text(share),
                "recorded_amount": _decimal_text(explicit),
                "review": review, "review_eligible": eligible,
                "currency": currency,
                "award_basis": award_basis,
                "valuation": valuation,
                "derived_share_amount": _decimal_text(derived_amount),
                "projected_amount": _decimal_text(projected),
                "projected_currency": projected_currency,
                "projection_basis": basis,
                "classification_decision": decision,
                "classification": classification,
                "classification_posture": posture,
                "note": _clean(fields.get("note")),
                "origin": origin,
            }
            self.allocations.append(out)
            in_total_scope = (
                eligible and item_row is not None and position_row is not None
                and not foreign_currency
            )
            self.allocation_states[allocation] = {"amount": projected, "in_total_scope": in_total_scope}
            if item_row is not None and position_row is not None and not foreign_currency:
                # Leave an unknown term in the denominator. Excluding a dispute from
                # the total does not mean its share is available for reassignment.
                valid_share = share if (eligible and not negative_share) else None
                remainder_groups[(position, item, component)].append((out, valid_share, projected))
                if in_total_scope:
                    key = (
                        position, out["position_kind"], party, item_row["kind"], component,
                        classification, posture, self.request["currency"],
                    )
                    total_groups[key].append((out, projected))

        self.allocations.sort(key=lambda a: (
            a["position"] or "", a["item"] or "", a["component"] or "", a["party"] or "", a["allocation"] or "",
        ))
        self.remainders = self._remainders(remainder_groups)
        self.allocation_totals = self._allocation_totals(total_groups)

    def _remainders(self, groups):
        out = []
        by_position_item = defaultdict(dict)

        def exceeds(total, whole):
            return whole is not None and total is not None and (
                (whole > 0 and total > whole)
                or (whole < 0 and total < whole)
                or (whole == 0 and total != 0)
            )

        for (position, item, component), entries in sorted(groups.items()):
            by_position_item[(position, item)][component] = entries
            item_row = self.items[item]
            position_row = self.position_by_id[position]
            shares = [share for _, share, _ in entries]
            known_shares = [share for share in shares if share is not None]
            known_share_total = _sum(known_shares)
            share_total = known_share_total if all(share is not None for share in shares) else None
            unallocated_share = (
                totals.exact_sum([Decimal(1), share_total.copy_negate()]) if share_total is not None else None
            )
            amounts = [amount for _, _, amount in entries if amount is not None]
            known_allocated = _sum(amounts)
            whole_value = item_row["value"]["amount"] if component == "whole" else None
            if whole_value is not None:
                selected_obs = next((obs for obs in item_row["value_observations"] if obs["selected"]), None)
                if award_performance._balance_non_evidence(selected_obs, self.rows_by_id["balances"]):
                    whole_value = None
            value = award_performance.remainder_value(entries, whole_value)
            complete = value is not None and len(amounts) == len(entries)
            allocated = _sum(amounts) if complete else None
            unallocated = (
                totals.exact_sum([value, allocated.copy_negate()]) if complete else None
            )
            row = {
                "position": position,
                "position_kind": _clean(position_row["fields"].get("kind")),
                "item": item,
                "component": component,
                "currency": self.request["currency"],
                "value": _decimal_text(value),
                "share": _decimal_text(share_total),
                "unallocated_share": _decimal_text(unallocated_share),
                "allocated_amount": _decimal_text(allocated),
                "known_allocated_amount": _decimal_text(known_allocated),
                "unallocated_amount": _decimal_text(unallocated),
                "allocation_count": len(entries),
                "unknown_allocations": len(entries) - len(amounts),
                "state": "known" if unallocated is not None else ("partial" if amounts else "unknown"),
                "allocations": [entry["allocation"] for entry, _, _ in sorted(entries, key=lambda e: e[0]["allocation"])],
            }
            out.append(row)
            known_same_sign_excess = (
                value is not None and known_allocated is not None and (
                    (value > 0 and all(amount >= 0 for amount in amounts) and known_allocated > value)
                    or (value < 0 and all(amount <= 0 for amount in amounts) and known_allocated < value)
                    or (value == 0 and known_allocated != 0 and len(amounts) == len(entries))
                )
            )
            excessive_amount = exceeds(allocated, value) or known_same_sign_excess
            excessive_share = (
                (unallocated_share is not None and unallocated_share < 0)
                or (known_share_total is not None and known_share_total > Decimal(1))
            )
            if excessive_amount or excessive_share:
                self.issue(
                    "overallocated", "Explicit allocations exceed the selected whole; the remainder is not clamped.",
                    dataset="allocations", position=position, item=item, component=component,
                    unallocated_amount=_decimal_text(unallocated), unallocated_share=_decimal_text(unallocated_share),
                )

        for (position, item), comp_map in sorted(by_position_item.items()):
            has_subcomponent = any(comp != "whole" for comp in comp_map)
            if not has_subcomponent:
                continue
            if "whole" in comp_map:
                self.issue(
                    "overlapping_component_allocations",
                    "Allocations for the same position and item mix the whole item with sub-components.",
                    dataset="allocations", position=position, item=item,
                    components=sorted(comp for comp in comp_map if comp is not None),
                )
            whole_value = _amount(self.items[item]["value"]["amount"])
            known_amounts = [
                amount for entries in comp_map.values() for _, _, amount in entries if amount is not None
            ]
            if whole_value is not None and known_amounts:
                combined = _sum(known_amounts)
                if exceeds(combined, whole_value):
                    self.issue(
                        "overallocated",
                        "Combined component allocations exceed the selected whole item value.",
                        dataset="allocations", position=position, item=item,
                        components=sorted(comp for comp in comp_map if comp is not None),
                        allocated_amount=_decimal_text(combined),
                        value=_decimal_text(whole_value),
                    )
        return out

    def _total_amounts(self, row, entries, amounts, *, coverage_complete=True):
        known = [amount for amount in amounts if amount is not None]
        known_amount = _sum(known)
        unknown = len(amounts) - len(known)
        row["known_count"] = len(known)
        row["unknown_count"] = unknown
        row["known_amount"] = _decimal_text(known_amount)
        complete = bool(entries) and not unknown and coverage_complete
        row["amount"] = _decimal_text(known_amount) if complete else None
        row["complete"] = complete
        return row

    def _value_group(self, item):
        classification = item["classification"]
        return (
            item["party"], item["party_basis"],
            classification["classification"] if classification else None,
            classification["posture"] if classification else None,
            self.request["currency"],
        )

    def _value_coverage_complete(self, items):
        """Whether every balance that could still change these items' values is open, placed, and readable."""
        item_result = self.data["items"]
        item_ids = {row["id"] for row in item_result["rows"]}
        in_use = {}
        for item in items:
            row = self.rows_by_id["balances"].get(item["value"]["observation"])
            in_use[item["item"]] = (row.get("date") if row is not None else None) or ""

        def could_change(row):
            # A balance older than the one in use, or in another currency, cannot change it, whatever is wrong with it.
            fields, day = row["fields"], row.get("date")
            account = _clean(fields.get("account"))
            if _clean(fields.get("currency")) not in (None, self.request["currency"]):
                return False
            return any(day is None or day >= since for item, since in in_use.items() if account in (None, item))

        def issue_in_scope(issue):
            row = self.rows_by_id["balances"].get(issue.get("id"))
            return row is None or could_change(row)

        return not (
            self.invalid_items
            or item_result["coverage"].get("withheld", 0)
            or any(issue.get("id") not in item_ids for issue in item_result.get("issues", ()))
            or self.data["balances"]["coverage"].get("withheld", 0)
            or self.balance_report["coverage"].get("withheld", 0)
            or self._unplaced_balances()
            or any((row.get("problems") or property_tracing.amount_problems(row)) and could_change(row)
                   for row in self.data["balances"]["rows"])
            or any(issue_in_scope(issue) and not self._balance_tie_resolved(issue)
                   for issue in self.balance_report.get("issues", ()))
        )

    def _value_totals(self):
        groups = defaultdict(list)
        for item in self.items.values():
            if item["value"]["state"] in property_tracing.INACTIVE:
                continue
            party, party_basis, classification, posture, currency = self._value_group(item)
            groups[(party, item["kind"], classification, posture, currency)].append(item)
        out = []
        for (party, kind, classification, posture, currency), items in sorted(
            groups.items(), key=lambda pair: tuple(str(v or "") for v in pair[0])
        ):
            amounts = [Decimal(item["value"]["amount"]) if item["value"]["amount"] is not None else None for item in items]
            bases = {self._value_group(item)[1] for item in items}
            row = {
                "party": party,
                "party_basis": bases.pop() if len(bases) == 1 else "mixed_owner",
                "kind": kind,
                "classification": classification,
                "classification_posture": posture,
                "currency": currency,
                "items": [{
                    "item": item["item"],
                    "value_observation": item["value"]["observation"],
                    "classification_decision": item["classification"]["decision"] if item["classification"] else None,
                } for item in sorted(items, key=lambda i: i["item"])],
            }
            out.append(self._total_amounts(row, items, amounts,
                                           coverage_complete=self._value_coverage_complete(items)))
        return out

    def _net_totals(self):
        groups = defaultdict(list)
        for item in self.items.values():
            if item["value"]["state"] in property_tracing.INACTIVE:
                continue
            party, party_basis, classification, posture, currency = self._value_group(item)
            groups[(party, classification, posture, currency)].append(item)
        out = []
        for (party, classification, posture, currency), items in sorted(
            groups.items(), key=lambda pair: tuple(str(v or "") for v in pair[0])
        ):
            amounts = []
            for item in items:
                amount = Decimal(item["value"]["amount"]) if item["value"]["amount"] is not None else None
                amounts.append(amount.copy_negate() if amount is not None and item["kind"] == "debt" else amount)
            bases = {self._value_group(item)[1] for item in items}
            row = {
                "party": party,
                "party_basis": bases.pop() if len(bases) == 1 else "mixed_owner",
                "classification": classification,
                "classification_posture": posture,
                "currency": currency,
                "items": [{
                    "item": item["item"],
                    "kind": item["kind"],
                    "value_observation": item["value"]["observation"],
                    "classification_decision": item["classification"]["decision"] if item["classification"] else None,
                } for item in sorted(items, key=lambda i: i["item"])],
            }
            out.append(self._total_amounts(row, items, amounts,
                                           coverage_complete=self._value_coverage_complete(items)))
        return out

    def _allocation_totals(self, groups):
        out = []
        for key, entries in sorted(groups.items(), key=lambda pair: tuple(str(v or "") for v in pair[0])):
            position, position_kind, party, kind, component, classification, posture, currency = key
            entries = sorted(entries, key=lambda pair: pair[0]["allocation"])
            row = {
                "position": position,
                "position_kind": position_kind,
                "party": party,
                "party_basis": "allocated_party",
                "kind": kind,
                "component": component,
                "classification": classification,
                "classification_posture": posture,
                "currency": currency,
                "allocations": [entry["allocation"] for entry, _ in entries],
                "items": sorted({entry["item"] for entry, _ in entries}),
            }
            out.append(self._total_amounts(row, entries, [amount for _, amount in entries]))
        return out

    def _build_transfers(self):
        self.transfers = []
        groups = defaultdict(list)
        outstanding = {}
        deferred_unmatched = []
        reversal_messages = {
            "unmatched_reversal": "A reversal must match one active earlier transfer with compatible scope.",
            "reversal_kind_mismatch": "A reversal kind disagrees with the transfer it reverses.",
            "reversal_currency_mismatch": "A reversal currency disagrees with the transfer it reverses.",
            "unknown_reversal_quantity": "A reversal must state a quantity consistent with the transfer it reverses.",
            "excess_reversal": "A reversal exceeds the remaining quantity of the transfer it reverses.",
            "conflicting_reversals": "Competing same-day reversals exceed the remaining quantity of the transfer they reverse.",
            "invalid_transfer_share": "A transfer share must be between 0 and 1.",
        }

        _check_reversal = financial_reversals.check

        def _posting_key(row):
            return row.get("date") or "", _clean(row["fields"].get("reverses")) or ""

        ordered = sorted(self.usable("transfers"), key=lambda row: (*_posting_key(row), row["id"]))
        visible_transfers = {
            _clean(row["fields"].get("transfer")) for row in self.data["transfers"]["rows"]
        } - {None}
        for (_, reversal_target), batch in groupby(ordered, key=_posting_key):
            ready = []
            for row in batch:
                fields = row["fields"]
                transfer = _clean(fields.get("transfer"))
                item = _clean(fields.get("item"))
                component = _clean(fields.get("component"))
                position = _clean(fields.get("position"))
                allocation = _clean(fields.get("allocation"))
                party = _clean(fields.get("party"))
                kind = _clean(fields.get("kind"))
                reverses = _clean(fields.get("reverses"))
                visible_reverses = reverses if reverses in visible_transfers else None
                is_reversal = bool(reverses) or award_performance._kind(kind) == "reversal"
                amount = _amount(fields.get("amount")) if _clean(fields.get("amount")) is not None else None
                share = _amount(fields.get("share")) if _clean(fields.get("share")) is not None else None
                currency = _clean(fields.get("currency"))
                origin = self.origin(PACKAGE, "transfers", row)
                item_row = self.items.get(item)
                position_row = self.position_by_id.get(position) if position else None
                link_valid = True
                if item_row is None:
                    self.issue("unknown_item", "An actual transfer names no usable stable item.", dataset="transfers", origin=origin, item=item)
                    link_valid = False
                if position and position_row is None:
                    self.issue(
                        "unknown_position", "An actual transfer names no usable position through the as_of date.",
                        dataset="transfers", origin=origin, position=position,
                    )
                    link_valid = False
                linked = self.allocation_by_id.get(allocation) if allocation else None
                if allocation and linked is None:
                    self.issue(
                        "unknown_allocation", "An actual transfer names no usable allocation.",
                        dataset="transfers", origin=origin, allocation=allocation,
                    )
                    link_valid = False
                elif linked is not None:
                    linked_fields = linked["fields"]
                    expected = (
                        _clean(linked_fields.get("item")), _clean(linked_fields.get("component")),
                        _clean(linked_fields.get("party")),
                    )
                    if expected != (item, component, party) or (
                        position and _clean(linked_fields.get("position")) != position
                    ):
                        self.issue(
                            "transfer_link_mismatch", "An actual transfer and its linked allocation disagree.",
                            dataset="transfers", origin=origin, transfer=transfer, allocation=allocation,
                        )
                        link_valid = False
                missing_currency = amount is not None and currency is None
                if missing_currency:
                    self.issue(
                        "transfer_currency_missing", "An actual transfer amount needs a currency.",
                        dataset="transfers", origin=origin, transfer=transfer,
                    )
                decision, classification, posture = self._classification_for(item, component)
                review = _clean(fields.get("review"))
                eligible = property_tracing.transfer_supported(row)
                if not eligible:
                    self.issue("transfer_review_required", "An unconfirmed transfer is excluded from actual transfer totals.",
                               dataset="transfers", origin=origin, transfer=transfer)
                out = {
                    "transfer": transfer,
                    "review": review, "review_eligible": eligible,
                    "position": position,
                    "position_kind": _clean(position_row["fields"].get("kind")) if position_row else None,
                    "allocation": allocation,
                    "item": item,
                    "component": component,
                    "party": party,
                    "date": row.get("date"),
                    "kind": kind,
                    "reverses": visible_reverses,
                    "is_reversal": is_reversal,
                    "amount": _decimal_text(amount),
                    "share": _decimal_text(share),
                    "currency": currency,
                    "value_state": "known" if amount is not None else ("share_known" if share is not None else "missing"),
                    "classification_decision": decision,
                    "classification": classification,
                    "classification_posture": posture,
                    "note": _clean(fields.get("note")),
                    "origin": origin,
                }
                self.transfers.append(out)
                self.events.append({
                    "event": "actual_transfer",
                    "review": review, "review_eligible": eligible,
                    "date": row.get("date"),
                    "package": PACKAGE,
                    "dataset": "transfers",
                    "id": row["id"],
                    "transfer": transfer,
                    "position": position,
                    "allocation": allocation,
                    "item": item,
                    "component": component,
                    "party": party,
                    "transfer_kind": kind,
                    "is_reversal": is_reversal,
                    "amount": _decimal_text(amount),
                    "share": _decimal_text(share),
                    "currency": currency,
                    "origin": origin,
                })
                if not eligible:
                    continue
                if not link_valid:
                    if reverses:
                        details = {"reverses": visible_reverses} if visible_reverses is not None else {}
                        self.issue(
                            "unmatched_reversal", reversal_messages["unmatched_reversal"],
                            dataset="transfers", origin=origin, transfer=transfer, **details,
                        )
                        target = outstanding.get(reverses)
                        if target is not None and target["group_key"] is not None:
                            groups[target["group_key"]].append((out, None))
                        elif target is None:
                            deferred_unmatched.append((reverses, out, None))
                    continue
                in_requested_scope = currency == self.request["currency"] or missing_currency
                group_key = (
                    position, out["position_kind"], kind, party, item_row["kind"], component,
                    classification, posture, self.request["currency"],
                ) if in_requested_scope else None
                entry = {
                    "transfer": transfer, "date": row.get("date"), "kind": kind,
                    "action": award_performance._kind(kind), "reverses": reverses,
                    "position": position, "position_kind": out["position_kind"],
                    "allocation": allocation, "item": item, "item_kind": item_row["kind"],
                    "component": component, "party": party,
                    "classification": classification, "posture": posture,
                    "amount": amount, "share": share, "currency": currency,
                    "missing_currency": missing_currency, "group_key": group_key,
                    "origin": origin, "out": out,
                }
                if not reversal_target:
                    if entry["action"] == "reversal":
                        self.issue(
                            "unmatched_reversal", "A reversal must name the earlier transfer it reverses.",
                            dataset="transfers", origin=origin, transfer=transfer,
                        )
                        if group_key is not None:
                            groups[group_key].append((out, None))
                    elif (amount is not None and amount < 0) or (share is not None and share < 0):
                        self.issue(
                            "unmatched_reversal", "A negative transfer must name the earlier transfer it reverses.",
                            dataset="transfers", origin=origin, transfer=transfer,
                        )
                        if group_key is not None:
                            groups[group_key].append((out, None))
                    elif share is not None and share.copy_abs() > 1:
                        self.issue(
                            "invalid_transfer_share", reversal_messages["invalid_transfer_share"],
                            dataset="transfers", origin=origin, transfer=transfer,
                        )
                        if group_key is not None:
                            groups[group_key].append((out, None))
                    else:
                        outstanding[transfer] = {
                            **entry,
                            "active": True,
                        }
                        if group_key is not None:
                            groups[group_key].append((out, None if missing_currency else amount))
                else:
                    ready.append(entry)

            if not ready:
                continue
            original = outstanding.get(reversal_target)
            errors = {}
            if len(ready) > 1 and original is not None:
                valid_entries = []
                for entry in ready:
                    reason = _check_reversal(entry, original)
                    if reason:
                        errors[id(entry)] = reason
                    else:
                        valid_entries.append(entry)
                if len(valid_entries) > 1:
                    conflict = False
                    if original["action"] == "cash":
                        if original["amount"] is None or _sum(e["amount"].copy_abs() for e in valid_entries) > original["amount"]:
                            conflict = True
                    else:
                        if original["share"] is None:
                            if original["amount"] is None or any(e["amount"] is None for e in valid_entries):
                                conflict = True
                            elif _sum(e["amount"].copy_abs() for e in valid_entries) > original["amount"]:
                                conflict = True
                        elif _sum(e["share"].copy_abs() for e in valid_entries) > original["share"]:
                            conflict = True
                        if not conflict and original["amount"] is not None:
                            amt_entries = [e["amount"].copy_abs() for e in valid_entries if e["amount"] is not None]
                            if amt_entries and _sum(amt_entries) > original["amount"]:
                                conflict = True
                    if conflict:
                        for entry in valid_entries:
                            errors[id(entry)] = "conflicting_reversals"
            for entry in ready:
                reason = errors.get(id(entry)) or _check_reversal(entry, original)
                if reason:
                    visible_target = reversal_target if reversal_target in visible_transfers else None
                    details = {"reverses": visible_target} if visible_target is not None else {}
                    self.issue(
                        reason, reversal_messages[reason],
                        dataset="transfers", origin=entry["origin"],
                        transfer=entry["transfer"], **details,
                    )
                    if original is not None and original["group_key"] is not None:
                        groups[original["group_key"]].append((entry["out"], None))
                    elif original is None:
                        deferred_unmatched.append((reversal_target, entry["out"], entry["group_key"]))
                    elif entry["group_key"] is not None:
                        groups[entry["group_key"]].append((entry["out"], None))
                    continue
                applied_amount = entry["amount"].copy_abs().copy_negate() if entry["amount"] is not None else None
                applied_share = entry["share"].copy_abs().copy_negate() if entry["share"] is not None else None
                if applied_amount is not None and original["amount"] is not None:
                    original["amount"] = totals.exact_sum([original["amount"], applied_amount])
                if applied_share is not None and original["share"] is not None:
                    original["share"] = totals.exact_sum([original["share"], applied_share])
                if original["action"] == "cash":
                    original["active"] = original["amount"] is not None and original["amount"] > 0
                elif original["share"] is not None:
                    original["active"] = original["share"] > 0
                elif original["amount"] is not None:
                    original["active"] = original["amount"] > 0
                else:
                    original["active"] = False
                if original["group_key"] is not None:
                    groups[original["group_key"]].append((entry["out"], None if entry["missing_currency"] else applied_amount))

        for target_id, out, fallback_key in deferred_unmatched:
            target = outstanding.get(target_id)
            if target is not None and target["group_key"] is not None:
                groups[target["group_key"]].append((out, None))
            elif fallback_key is not None:
                groups[fallback_key].append((out, None))

        self.transfers.sort(key=lambda t: (t["date"] or "", t["transfer"] or ""))
        self.transfer_totals = []
        for key, entries in sorted(groups.items(), key=lambda pair: tuple(str(v or "") for v in pair[0])):
            position, position_kind, transfer_kind, party, kind, component, classification, posture, currency = key
            entries = sorted(entries, key=lambda pair: pair[0]["transfer"])
            row = {
                "position": position,
                "position_kind": position_kind,
                "transfer_kind": transfer_kind,
                "party": party,
                "party_basis": "recipient",
                "kind": kind,
                "component": component,
                "classification": classification,
                "classification_posture": posture,
                "currency": currency,
                "transfers": [entry["transfer"] for entry, _ in entries],
                "items": sorted({entry["item"] for entry, _ in entries}),
            }
            self.transfer_totals.append(self._total_amounts(row, entries, [amount for _, amount in entries]))

    def _obligation_query(self, dataset):
        package = ACCOUNTING if dataset in ACCOUNTING_DATASETS else PACKAGE
        result = self.data[dataset]
        rows = []
        for row in result["rows"]:
            enriched = dict(row)
            enriched["origin"] = self.origin(package, dataset, row)
            rows.append(enriched)
        return {**result, "rows": rows}

    def _calculate_obligations(self):
        inputs = {dataset: self._obligation_query(dataset) for dataset in OBLIGATION_DATASETS}
        self.obligations = financial_obligations.calculate(
            **inputs, payments=self._obligation_query("transactions"),
        )

    def _package_issues(self):
        seen = set()
        for dataset, query in self.data.items():
            package = query["package"]["id"]
            results = [query]
            if dataset == "balances":
                results.append(self.balance_report)
            for result in results:
                for problem in result.get("issues", []):
                    reasons = list(problem.get("reasons") or [])
                    key = (package, dataset, problem.get("id"), problem.get("origin"), tuple(reasons))
                    if key in seen:
                        continue
                    seen.add(key)
                    tied = "Multiple entries for the same identity on the latest date." in reasons
                    if tied:
                        code = "tied_values"
                    elif dataset == "balances":
                        code = "invalid_value_observation"
                    else:
                        code = "invalid_" + dataset.rstrip("s")
                    row = self.rows_by_id[dataset].get(problem.get("id"))
                    origin = self.origin(package, dataset, row) if row is not None else {
                        "package": package, "dataset": dataset,
                        "id": problem.get("id"), "origin": problem.get("origin"),
                    }
                    item = _clean(row["fields"].get("account")) if row is not None and dataset == "balances" else None
                    resolved = tied and self._balance_tie_resolved(problem)
                    self.issue(
                        code, "; ".join(reasons), package=package, dataset=dataset, origin=origin,
                        severity="info" if resolved else "warning",
                        **({"item": item, "resolved": resolved} if tied else {}),
                    )

    def _provenance(self, traces):
        inputs = []
        fingerprint_rows = []
        withheld = {}
        dropped_issues = []
        seen_dropped = set()
        for dataset, query in sorted(self.data.items()):
            package = query["package"]["id"]
            withheld[package + "." + dataset] = query["coverage"].get("withheld", 0)
            kept_ids = self.rows_by_id[dataset]
            for row in sorted(query["rows"], key=lambda row: row["id"]):
                origin = self.origin(package, dataset, row)
                inputs.append(origin)
                fingerprint_rows.append({
                    **origin, "fields": row["fields"], "problems": list(row.get("problems") or []),
                    "non_evidence": bool(row.get("_non_evidence")),
                    "constants": sorted(row.get("_constants") or ()),
                })
            results = [query, self.balance_report] if dataset == "balances" else [query]
            for result in results:
                for problem in result.get("issues", []):
                    if problem.get("id") in kept_ids:
                        continue
                    reasons = list(problem.get("reasons") or [])
                    key = (package, dataset, problem.get("id"), problem.get("origin"), tuple(reasons))
                    if key in seen_dropped:
                        continue
                    seen_dropped.add(key)
                    dropped_issues.append({
                        "package": package, "dataset": dataset,
                        "id": problem.get("id"), "origin": problem.get("origin"),
                        "reasons": reasons,
                    })
        withheld["accounting.balances.as_of"] = self.balance_report["coverage"].get("withheld", 0)
        inputs.sort(key=lambda o: (o["package"], o["dataset"], o["id"]))
        fingerprint_rows.sort(key=lambda o: (o["package"], o["dataset"], o["id"]))
        dropped_issues.sort(key=lambda item: (
            item["package"], item["dataset"], item["id"] or "", item["origin"] or "", tuple(item["reasons"]),
        ))
        package_refs = [packages.reference(self.accounting), packages.reference(self.financial)]
        if "accounts" in self.data:
            package_refs.append(self.data["accounts"]["package"])
        digest_body = {
            "request": self.request, "packages": package_refs, "inputs": fingerprint_rows,
            "withheld": withheld, "dropped_issues": dropped_issues,
            "property_traces": hashlib.sha256(receipts.canonical(traces)).hexdigest(),
        }
        return {
            "record_head": receipts.log_head(self.ws),
            "input_sha256": hashlib.sha256(receipts.canonical(digest_body)).hexdigest(),
            "packages": package_refs,
            "inputs": inputs,
            "sources": [
                {"id": sid, "sha256": self.source_hashes[sid]} for sid in sorted(self.source_hashes)
            ],
        }

    def build(self):
        self._build_items_and_values()
        self._build_classifications()
        self._build_milestones()
        self._build_positions()
        self._build_allocations()
        self._build_transfers()
        self._calculate_obligations()
        self._package_issues()
        self.events.sort(key=lambda e: (
            e.get("date") or "", e["event"], e["package"], e["dataset"], e["id"],
        ))
        self.issues.sort(key=lambda i: (
            i["code"], i.get("package") or "", i.get("dataset") or "",
            (i.get("origin") or {}).get("id") or "", i["message"],
        ))
        items = [self.items[item] for item in sorted(self.items)]
        selected_values = [{
            "item": item["item"], "observation": item["value"]["observation"], "basis": item["value"]["basis"],
        } for item in items if item["value"]["observation"] is not None]
        selected_classes = [{
            "item": item, "component": component, "decision": decision,
        } for (item, component), decision in sorted(self.selected_classifications.items())]
        value_states = Counter(item["value"]["state"] for item in items)
        classification_states = Counter(item["classification_state"] for item in items)
        dataset_coverage = {
            result["package"]["id"] + "." + dataset: dict(result["coverage"])
            for dataset, result in self.data.items()
        }
        financial_datasets = packages.capabilities(self.financial)["datasets"]
        coverage = {
            "datasets": dataset_coverage,
            "accounting_as_of": {
                "coverage": dict(self.balance_report["coverage"]),
                "reconciliation": dict(self.balance_report["reconciliation"]),
            },
            "items": {
                "total": len(items),
                "value_states": {key: value_states[key] for key in sorted(value_states)},
                "classification_states": {key: classification_states[key] for key in sorted(classification_states)},
            },
            "unknowns": {
                "item_values": sum(item["value"]["amount"] is None and item["value"]["state"] not in property_tracing.INACTIVE
                                   for item in items),
                "allocations": sum(a["projected_amount"] is None for a in self.allocations),
                "actual_transfers": sum(t["amount"] is None and t["share"] is None for t in self.transfers),
            },
            "events": len(self.events),
            "issues": len(self.issues),
            "projected_datasets": list(dataset_coverage),
            "not_projected_datasets": sorted(PACKAGE + "." + name for name in set(financial_datasets) - self.data.keys()),
        }
        traces = property_tracing.build(self)
        return {
            "schema": SCHEMA,
            "calculator": {"id": PACKAGE, "version": CALCULATOR_VERSION},
            "package": packages.reference(self.financial),
            "accounting": packages.reference(self.accounting),
            "request": self.request,
            "selection": {
                "position": self.request["position"],
                "values": selected_values,
                "classifications": selected_classes,
                "milestones": self.request["selected"]["milestones"],
                "milestone_date_rule": "only explicitly selected milestones may follow as_of",
            },
            "items": items,
            "property_traces": traces,
            "positions": self.positions,
            "allocations": self.allocations,
            "award_performance": award_performance.calculate(self),
            "remainders": self.remainders,
            "transfers": self.transfers,
            "totals": {
                "values": self._value_totals(),
                "net": self._net_totals(),
                "allocations": self.allocation_totals,
                "actual_transfers": self.transfer_totals,
            },
            "events": self.events,
            "obligations": self.obligations,
            "issues": self.issues,
            "coverage": coverage,
            "provenance": self._provenance(traces),
        }


def project(ws, request) -> dict:
    """Return one deterministic, read-consistent projection without writing the workspace."""
    request = _request(request)
    with ws.reading():
        ws = open_workspace(ws.root)
        financial = packages.get(ws, PACKAGE)
        accounting = packages.get(ws, ACCOUNTING)
        extension = financial.get("extensions", {}).get("io.factualfilings.finance", {})
        if extension.get("contract") != SCHEMA:
            _fail("unsupported_package", "The installed Financial Chronology package does not implement " + SCHEMA + ".")
        required_accounting = financial.get("requires", {}).get(ACCOUNTING)
        if required_accounting is not None and accounting["version"] != required_accounting:
            _fail(
                "unsupported_package",
                "This projection requires Accounting " + required_accounting + "; the installed version is " + accounting["version"] + ".",
            )
        capabilities = packages.capabilities(financial)
        missing = [name for name in DATASETS if name not in capabilities.get("datasets", {})]
        accounting_datasets = packages.capabilities(accounting).get("datasets", {})
        if missing or any(name not in accounting_datasets for name in ACCOUNTING_DATASETS):
            _fail("unsupported_package", "The installed packages do not expose the datasets required by this projection.")
        data = {dataset: _read(ws, accounting, dataset, request) for dataset in ACCOUNTING_DATASETS}
        selected_milestones = set(request["selected"]["milestones"])
        for dataset in DATASETS:
            if dataset == "milestones":
                milestones = _read(ws, financial, dataset, request, all_dates=True)
                data[dataset] = _filtered(
                    milestones,
                    lambda row: row.get("date") is not None and (
                        row["date"] <= request["as_of"]
                        or _clean(row["fields"].get("milestone")) in selected_milestones
                    ),
                    keep_issue=lambda row: row.get("date") is None,
                )
            else:
                data[dataset] = _read(ws, financial, dataset, request)
        property_tracing.read_optional(ws, request, financial, data, installed=packages.installed(ws), attributions=True)
        all_positions = _read(ws, financial, "positions", request, all_dates=True)
        all_charges = _read(ws, financial, "charges", request, all_dates=True)
        all_transactions = _read(ws, accounting, "transactions", request, all_dates=True)
        balance_report = package_reports.query(
            ws, ACCOUNTING, "balances", "as_of", until=request["as_of"], ledger_only=True,
            boundary=request["boundary"], for_export=request["for_export"],
        )
        return _Projection(
            ws, request, financial, accounting, data, balance_report, all_positions, all_charges, all_transactions,
        ).build()
