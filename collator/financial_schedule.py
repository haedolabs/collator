"""Deterministic, source-linked schedules from a selected financial projection.

The projection owns selection and arithmetic. This module arranges its exact
values, totals, differences, contributors, coverage, and findings for a local
work product. It never recalculates a financial amount or supplies an owner,
classification, allocation, split, or coverage conclusion.
"""
from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter

from . import CollatorError, financial_chronology, financial_obligations, receipts, totals


SCHEMA = "factualfilings.financial-schedule/0.1"
APPENDIX_SCHEMA = "factualfilings.financial-evidence-appendix/0.1"
SCHEDULE_VERSION = "0.1.0"
PROJECTION_SCHEMA = financial_chronology.SCHEMA


class ScheduleError(CollatorError):
    """An invalid projection or schedule request."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise ScheduleError(code, message)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _period_key(period):
    return _canonical({name: period.get(name) for name in financial_obligations.GROUP_FIELDS})


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _cell(value):
    if value is None:
        return None
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, (list, tuple)):
        return "; ".join(str(item) for item in value)
    _fail("invalid_projection", "A schedule cell must be text, an integer, a boolean, a list, or null.")


def _amount(row, key):
    value = row.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or totals.amount(value) is None:
        _fail("invalid_projection", f"{key} must be an exact decimal string or null.")
    return value


def _columns(*names):
    return [
        {"key": name, "label": label, "kind": kind}
        for name, label, kind in names
    ]


def _text_column(name, label):
    return name, label, "text"


def _amount_column(name, label):
    return name, label, "amount"


def _count_column(name, label):
    return name, label, "count"


TEXT = _text_column
AMOUNT = _amount_column
COUNT = _count_column


class _Build:
    def __init__(self, projection):
        self.projection = projection
        self.tables = []
        self.coverage_tables = []
        self.evidence = {}
        self.row_ids = set()
        self.account_rows = {}
        self.account_origins = {}
        self.position_rows = {}
        self.position_origins = {}
        self.allocation_rows = {}
        self.allocation_origins = {}
        self.transfer_rows = {}
        self.transfer_origins = {}
        self.term_rows = {}
        self.charge_rows = {}
        self.application_rows = {}
        self.credit_rows = {}
        self.claim_amount_rows = {}
        self.period_rows = {}
        self.gap_rows = []
        self.exclusion_rows = []
        self.reconciliations = []
        self.status_reasons = set()
        self.obligations = projection.get("obligations")
        self.selected_position = (projection.get("request") or {}).get("position")
        self.sources = {
            row.get("id"): row.get("sha256")
            for row in (projection.get("provenance") or {}).get("sources", [])
            if isinstance(row, dict)
        }

    def rows(self, key, section=None):
        source = self.projection if section is None else section
        value = source.get(key) if isinstance(source, dict) else None
        if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
            _fail("invalid_projection", f"{key} must be a list of objects.")
        return value

    def table(self, identifier, title, columns, *, supplied=True, coverage=False):
        table = {
            "id": identifier,
            "title": title,
            "state": "supplied" if supplied else "not_supplied",
            "columns": _columns(*columns),
            "rows": [],
        }
        (self.coverage_tables if coverage else self.tables).append(table)
        return table

    @staticmethod
    def finish_table(table):
        if table["state"] == "supplied":
            table["state"] = "rows" if table["rows"] else "empty"

    def evidence_ids(self, origins, used_by):
        found = set()
        for original in origins:
            if not isinstance(original, dict) or not original:
                continue
            origin = copy.deepcopy(original)
            key = _canonical(origin)
            identifier = "evidence-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
            existing = self.evidence.get(identifier)
            if existing is not None and _canonical(existing["origin"]) != key:
                _fail("evidence_identity_conflict", "Two evidence entries have the same shortened identifier.")
            if existing is None:
                existing = {"origin": origin, "used_by": set()}
                self.evidence[identifier] = existing
            existing["used_by"].add(used_by)
            found.add(identifier)
        return sorted(found)

    def add_row(self, table, cells, *, key=None, origins=(), contributors=()):
        stem = _clean(key) or f"{len(table['rows']) + 1:04d}"
        identifier = table["id"] + "/" + stem
        if identifier in self.row_ids:
            number = 2
            while identifier + "#" + str(number) in self.row_ids:
                number += 1
            identifier += "#" + str(number)
        self.row_ids.add(identifier)
        contributors = [dict(item) for item in contributors if item is not None]
        row = {
            "id": identifier,
            "cells": {column["key"]: _cell(cells.get(column["key"])) for column in table["columns"]},
            "contributors": contributors,
            "evidence": self.evidence_ids(origins, identifier),
        }
        table["rows"].append(row)
        return row

    @staticmethod
    def reference(table, row_id):
        return {"table": table, "row": row_id} if row_id is not None else None

    def references(self, table, mapping, identities):
        seen = set()
        out = []
        for identity in identities or ():
            if identity is None:
                continue
            values = mapping.get(identity)
            for row_id in (values if isinstance(values, list) else [values]):
                if row_id is not None and row_id not in seen:
                    seen.add(row_id)
                    out.append(self.reference(table, row_id))
        return out

    def origin_at(self, at, **extra):
        at = _clean(at)
        if at is None:
            return None
        source = at.partition("#")[0]
        origin = {"source": source, "origin": at, **extra}
        if source in self.sources:
            origin["source_sha256"] = self.sources[source]
        return origin

    def add_gap(self, code, *, state=None, scope=None, message=None, item=None, period=None,
                count=None, origins=(), **details):
        cells = {
            "code": code, "state": state, "scope": scope, "message": message,
            "item": item, "period": period, "count": count,
            **details,
        }
        row = self.add_row(self.gaps, cells, origins=origins)
        self.gap_rows.append(row)
        if state not in ("info", "not_applicable"):
            self.status_reasons.add("known_gaps")
        return row

    def add_exclusion(self, code, *, collection=None, identifier=None, reason=None, origins=(), **details):
        self.add_row(
            self.exclusions,
            {"code": code, "collection": collection, "id": identifier, "reason": reason, **details},
            key=identifier,
            origins=origins,
        )

    def selected_observation(self, item):
        selected = (item.get("value") or {}).get("observation")
        return next(
            (row for row in item.get("value_observations") or [] if row.get("observation") == selected),
            None,
        )

    def build_accounts(self):
        table = self.table("account-values", "Selected account and item values", [
            TEXT("item", "Item"), TEXT("title", "Title"), TEXT("kind", "Kind"),
            TEXT("stable_owner", "Stable owner"), TEXT("observed_owner", "Observed owner"),
            TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"),
            TEXT("classification_state", "Classification state"), TEXT("value_state", "Value state"),
            TEXT("value_date", "Value date"), AMOUNT("amount", "Amount"), TEXT("currency", "Currency"),
            TEXT("selection_basis", "Selection basis"), TEXT("observation", "Value observation"),
        ])
        for item in self.rows("items"):
            value = item.get("value")
            if not isinstance(value, dict):
                _fail("invalid_projection", "Every item needs a value object.")
            observations = item.get("value_observations") or []
            if not isinstance(observations, list) or any(not isinstance(row, dict) for row in observations):
                _fail("invalid_projection", "Item value_observations must be a list of objects.")
            selected = self.selected_observation(item)
            origins = [item.get("origin"), (selected or {}).get("origin")]
            if selected is None:
                dates = [row.get("date") for row in observations if row.get("date") and row.get("in_request_currency") is not False]
                latest = max(dates) if dates else None
                origins.extend(row.get("origin") for row in observations if latest is not None and row.get("date") == latest)
            classification = item.get("classification")
            if isinstance(classification, dict):
                origins.append(classification.get("origin"))
            cells = {
                "item": item.get("item"), "title": item.get("title"), "kind": item.get("kind"),
                "stable_owner": item.get("owner"), "observed_owner": (selected or {}).get("owner"),
                "classification": (classification or {}).get("classification") if isinstance(classification, dict) else None,
                "classification_posture": (classification or {}).get("posture") if isinstance(classification, dict) else None,
                "classification_state": item.get("classification_state"), "value_state": value.get("state"),
                "value_date": value.get("date"), "amount": _amount(value, "amount"), "currency": value.get("currency"),
                "selection_basis": value.get("basis"), "observation": value.get("observation"),
            }
            row = self.add_row(table, cells, key=item.get("item"), origins=origins)
            item_id = item.get("item")
            if item_id is not None:
                self.account_rows[item_id] = row["id"]
                self.account_origins[item_id] = origins
            state = value.get("state")
            if state in ("not_yet_held", "no_longer_held"):
                self.add_exclusion(
                    "item_" + state, collection="items", identifier=item_id,
                    reason="not_applicable", item=item_id, origins=origins,
                )
            elif state != "known":
                self.add_gap(
                    "account_value_" + str(state or "unknown"), state=state or "unknown", scope="accounting.balances",
                    item=item_id, origins=origins,
                )
            for observation in observations:
                if observation.get("selected") is True or observation.get("observation") == value.get("observation"):
                    continue
                code = "other_currency" if observation.get("in_request_currency") is False else (
                    "unresolved_value_observation" if observation.get("problems") else "unselected_value_observation"
                )
                self.add_exclusion(
                    code, collection="value_observations", identifier=observation.get("observation"),
                    reason="not_selected_for_snapshot", item=item_id, date=observation.get("date"),
                    currency=observation.get("currency"), amount=_amount(observation, "amount"),
                    problems=observation.get("problems") or [],
                    origins=[observation.get("origin")],
                )
            classifications = item.get("classification_observations") or []
            if not isinstance(classifications, list) or any(not isinstance(row, dict) for row in classifications):
                _fail("invalid_projection", "Item classification_observations must be a list of objects.")
            for decision in classifications:
                if decision.get("selected") is True:
                    continue
                self.add_exclusion(
                    "unselected_classification", collection="classifications", identifier=decision.get("decision"),
                    reason="not_selected_for_projection", item=item_id, component=decision.get("component"),
                    classification=decision.get("classification"), posture=decision.get("posture"),
                    origins=[decision.get("origin")],
                )
        self.finish_table(table)

    def total_origins(self, references, mapping):
        return [origin for reference in references or () for origin in mapping.get(reference, [])]

    def build_value_totals(self):
        totals_out = self.projection.get("totals")
        if not isinstance(totals_out, dict):
            _fail("invalid_projection", "The projection needs a totals object.")
        for name in ("values", "net", "allocations", "actual_transfers"):
            self.rows(name, totals_out)
        for measure, identifier, title in (
            ("values", "value-totals", "Selected value totals"),
            ("net", "net-totals", "Net totals: assets minus debts"),
        ):
            table = self.table(identifier, title, [
                TEXT("party", "Party"), TEXT("party_basis", "Party basis"), TEXT("kind", "Kind"),
                TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"),
                TEXT("currency", "Currency"), AMOUNT("amount", "Amount"), AMOUNT("known_amount", "Known subtotal"),
                COUNT("known_count", "Known count"), COUNT("unknown_count", "Unknown count"), TEXT("complete", "Complete"),
                TEXT("contributing_items", "Contributing items"),
            ])
            for total in self.rows(measure, totals_out):
                references = [(row.get("item"), row.get("value_observation")) for row in total.get("items") or []]
                items = [item for item, _ in references]
                origins = self.total_origins(items, self.account_origins)
                cells = {
                    key: total.get(key) for key in (
                        "party", "party_basis", "kind", "classification", "classification_posture", "currency",
                        "known_count", "unknown_count", "complete",
                    )
                }
                cells.update(
                    amount=_amount(total, "amount"), known_amount=_amount(total, "known_amount"),
                    contributing_items=[item for item in items if item is not None],
                )
                self.add_row(
                    table, cells, origins=origins,
                    contributors=[self.reference("account-values", self.account_rows.get(item)) for item in items],
                )
            self.finish_table(table)

    def build_positions(self):
        table = self.table("positions", "Positions in the projection", [
            TEXT("position", "Position"), TEXT("date", "Position date"), TEXT("effective", "Effective date"),
            TEXT("kind", "Kind"), TEXT("party", "Party"), TEXT("version", "Version"),
            TEXT("supersedes", "Supersedes"), TEXT("superseded_by", "Superseded by"), TEXT("selected", "Selected"),
            TEXT("note", "Note"),
        ])
        for position in self.rows("positions"):
            identity = position.get("position")
            origins = [position.get("origin")]
            row = self.add_row(table, {key: position.get(key) for key in (
                "position", "date", "effective", "kind", "party", "version", "supersedes", "superseded_by", "selected", "note",
            )}, key=identity, origins=origins)
            self.position_rows[identity] = row["id"]
            self.position_origins[identity] = origins
        self.finish_table(table)

    def build_allocations(self):
        table = self.table("allocations", "Allocations by position", [
            TEXT("position", "Position"), TEXT("position_kind", "Position kind"), TEXT("selected_position", "Selected position"),
            TEXT("allocation", "Allocation"), TEXT("item", "Item"), TEXT("component", "Component"), TEXT("party", "Party"),
            AMOUNT("share", "Share"), AMOUNT("recorded_amount", "Recorded amount"),
            AMOUNT("derived_share_amount", "Share-derived amount"), AMOUNT("projected_amount", "Projected amount"),
            TEXT("projected_currency", "Projected currency"), TEXT("projection_basis", "Projection basis"),
            TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"), TEXT("note", "Note"),
        ])
        for allocation in self.rows("allocations"):
            identity = allocation.get("allocation")
            valuation = allocation.get("valuation")
            valuation_origin = valuation.get("origin") if isinstance(valuation, dict) else None
            origins = [
                allocation.get("origin"),
                valuation_origin,
                *self.position_origins.get(allocation.get("position"), []),
                *self.account_origins.get(allocation.get("item"), []),
            ]
            row = self.add_row(table, {
                **{key: allocation.get(key) for key in (
                    "position", "position_kind", "allocation", "item", "component", "party", "projected_currency",
                    "projection_basis", "classification", "classification_posture", "note",
                )},
                "selected_position": allocation.get("position") == self.selected_position if self.selected_position else False,
                "share": _amount(allocation, "share"), "recorded_amount": _amount(allocation, "recorded_amount"),
                "derived_share_amount": _amount(allocation, "derived_share_amount"),
                "projected_amount": _amount(allocation, "projected_amount"),
            }, key=identity, origins=origins, contributors=[
                self.reference("positions", self.position_rows.get(allocation.get("position"))),
                self.reference("account-values", self.account_rows.get(allocation.get("item"))),
            ])
            self.allocation_rows[identity] = row["id"]
            self.allocation_origins[identity] = origins
        self.finish_table(table)

        table = self.table("allocation-totals", "Allocation totals", [
            TEXT("position", "Position"), TEXT("position_kind", "Position kind"), TEXT("party", "Party"),
            TEXT("party_basis", "Party basis"), TEXT("kind", "Kind"), TEXT("component", "Component"),
            TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"),
            TEXT("currency", "Currency"), AMOUNT("amount", "Amount"), AMOUNT("known_amount", "Known subtotal"),
            COUNT("known_count", "Known count"), COUNT("unknown_count", "Unknown count"), TEXT("complete", "Complete"),
            TEXT("allocations", "Contributing allocations"), TEXT("items", "Contributing items"),
        ])
        for total in self.rows("allocations", self.projection["totals"]):
            identities = total.get("allocations") or []
            origins = self.total_origins(identities, self.allocation_origins)
            self.add_row(table, {
                **{key: total.get(key) for key in (
                    "position", "position_kind", "party", "party_basis", "kind", "component", "classification",
                    "classification_posture", "currency", "known_count", "unknown_count", "complete", "allocations", "items",
                )},
                "amount": _amount(total, "amount"), "known_amount": _amount(total, "known_amount"),
            }, origins=origins, contributors=self.references("allocations", self.allocation_rows, identities))
        self.finish_table(table)

        table = self.table("allocation-remainders", "Allocation remainders", [
            TEXT("position", "Position"), TEXT("position_kind", "Position kind"), TEXT("item", "Item"),
            TEXT("component", "Component"), TEXT("currency", "Currency"), AMOUNT("value", "Selected value"),
            AMOUNT("share", "Allocated share"), AMOUNT("unallocated_share", "Unallocated share"),
            AMOUNT("allocated_amount", "Allocated amount"), AMOUNT("known_allocated_amount", "Known allocated subtotal"),
            AMOUNT("unallocated_amount", "Unallocated amount"), COUNT("allocation_count", "Allocation count"),
            COUNT("unknown_allocations", "Unknown allocations"), TEXT("state", "State"), TEXT("allocations", "Contributing allocations"),
        ])
        for remainder in self.rows("remainders"):
            identities = remainder.get("allocations") or []
            origins = self.total_origins(identities, self.allocation_origins)
            origins += self.account_origins.get(remainder.get("item"), []) + self.position_origins.get(remainder.get("position"), [])
            self.add_row(table, {
                **{key: remainder.get(key) for key in (
                    "position", "position_kind", "item", "component", "currency", "allocation_count", "unknown_allocations",
                    "state", "allocations",
                )},
                **{key: _amount(remainder, key) for key in (
                    "value", "share", "unallocated_share", "allocated_amount", "known_allocated_amount", "unallocated_amount",
                )},
            }, origins=origins, contributors=self.references("allocations", self.allocation_rows, identities))
        self.finish_table(table)

    def build_transfers(self):
        table = self.table("actual-transfers", "Actual transfers", [
            TEXT("transfer", "Transfer"), TEXT("date", "Date"), TEXT("position", "Position"),
            TEXT("position_kind", "Position kind"), TEXT("allocation", "Linked allocation"), TEXT("item", "Item"),
            TEXT("component", "Component"), TEXT("party", "Recipient"), TEXT("kind", "Transfer kind"),
            AMOUNT("amount", "Amount"), AMOUNT("share", "Share"), TEXT("reverses", "Reverses"),
            TEXT("is_reversal", "Is reversal"), TEXT("review", "Review"), TEXT("review_eligible", "Review eligible"),
            TEXT("currency", "Currency"), TEXT("value_state", "Value state"),
            TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"), TEXT("note", "Note"),
        ])
        schedule_rows = {}
        for transfer in self.rows("transfers"):
            identity = transfer.get("transfer")
            origins = [
                transfer.get("origin"),
                *self.account_origins.get(transfer.get("item"), []),
                *self.position_origins.get(transfer.get("position"), []),
                *self.allocation_origins.get(transfer.get("allocation"), []),
            ]
            row = self.add_row(table, {
                **{key: transfer.get(key) for key in (
                    "transfer", "date", "position", "position_kind", "allocation", "item", "component", "party", "kind",
                    "reverses", "is_reversal", "review", "review_eligible", "currency", "value_state",
                    "classification", "classification_posture", "note",
                )},
                "amount": _amount(transfer, "amount"), "share": _amount(transfer, "share"),
            }, key=identity, origins=origins, contributors=[
                self.reference("positions", self.position_rows.get(transfer.get("position"))),
                self.reference("allocations", self.allocation_rows.get(transfer.get("allocation"))),
                self.reference("account-values", self.account_rows.get(transfer.get("item"))),
            ])
            self.transfer_rows[identity] = row["id"]
            self.transfer_origins[identity] = origins
            schedule_rows[identity] = row
        for transfer in self.rows("transfers"):
            target = self.transfer_rows.get(transfer.get("reverses"))
            if target is None:
                continue
            reference = self.reference("actual-transfers", target)
            contributors = schedule_rows[transfer.get("transfer")]["contributors"]
            if reference not in contributors:
                contributors.append(reference)
        self.finish_table(table)

        table = self.table("actual-transfer-totals", "Actual transfer totals", [
            TEXT("position", "Position"), TEXT("position_kind", "Position kind"), TEXT("transfer_kind", "Transfer kind"),
            TEXT("party", "Recipient"), TEXT("party_basis", "Party basis"), TEXT("kind", "Kind"), TEXT("component", "Component"),
            TEXT("classification", "Classification"), TEXT("classification_posture", "Classification posture"),
            TEXT("currency", "Currency"), AMOUNT("amount", "Amount"), AMOUNT("known_amount", "Known subtotal"),
            COUNT("known_count", "Known count"), COUNT("unknown_count", "Unknown count"), TEXT("complete", "Complete"),
            TEXT("transfers", "Contributing transfers"), TEXT("items", "Contributing items"),
        ])
        for total in self.rows("actual_transfers", self.projection["totals"]):
            identities = total.get("transfers") or []
            origins = self.total_origins(identities, self.transfer_origins)
            self.add_row(table, {
                **{key: total.get(key) for key in (
                    "position", "position_kind", "transfer_kind", "party", "party_basis", "kind", "component", "classification",
                    "classification_posture", "currency", "known_count", "unknown_count", "complete", "transfers", "items",
                )},
                "amount": _amount(total, "amount"), "known_amount": _amount(total, "known_amount"),
            }, origins=origins, contributors=self.references("actual-transfers", self.transfer_rows, identities))
        self.finish_table(table)

    def obligation_table(self, identifier, title, columns):
        return self.table(identifier, title, columns, supplied=isinstance(self.obligations, dict))

    def obligation_rows(self, key):
        if not isinstance(self.obligations, dict):
            return []
        return self.rows(key, self.obligations)

    def build_obligation_terms_and_charges(self):
        table = self.obligation_table("obligation-terms", "Obligation terms", [
            TEXT("term", "Term"), TEXT("instrument", "Instrument"), TEXT("version", "Version"), TEXT("kind", "Kind"),
            TEXT("payor", "Payor"), TEXT("payee", "Payee"), TEXT("start", "Start"), TEXT("end", "End"),
            AMOUNT("amount", "Recorded periodic amount"), TEXT("currency", "Currency"), TEXT("frequency", "Frequency"),
            TEXT("posture", "Posture"), TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"),
            TEXT("problems", "Problems"), TEXT("note", "Note"),
        ])
        for term in self.obligation_rows("terms"):
            term_id = term.get("term")
            row = self.add_row(table, {
                **{key: term.get(key) for key in (
                    "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "currency", "frequency",
                    "posture", "scenario_assumed", "scenario", "problems", "note",
                )}, "amount": _amount(term, "amount"),
            }, key=term_id, origins=[term.get("origin")])
            if term_id is not None:
                self.term_rows.setdefault(term_id, []).append(row["id"])
        self.finish_table(table)

        table = self.obligation_table("obligation-charges", "Explicit obligation charges", [
            TEXT("charge", "Charge"), TEXT("term", "Term"), TEXT("period", "Period"), TEXT("due", "Due"),
            AMOUNT("amount", "Charged amount"), TEXT("currency", "Currency"), TEXT("basis", "Basis"),
            TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"), TEXT("problems", "Problems"),
            TEXT("note", "Note"),
        ])
        for charge in self.obligation_rows("charges"):
            charge_id = charge.get("charge")
            row = self.add_row(table, {
                **{key: charge.get(key) for key in (
                    "charge", "term", "period", "due", "currency", "basis", "scenario_assumed", "scenario", "problems", "note",
                )}, "amount": _amount(charge, "amount"),
            }, key=charge_id, origins=[charge.get("origin")], contributors=self.references(
                "obligation-terms", self.term_rows, [charge.get("term")],
            ))
            if charge_id is not None:
                self.charge_rows.setdefault(charge_id, []).append(row["id"])
        self.finish_table(table)

    def build_applications_payments_and_credits(self):
        table = self.obligation_table("payment-applications", "Payment applications", [
            TEXT("allocation", "Application"), TEXT("payment", "Payment"), TEXT("charge", "Charge"), TEXT("term", "Term"),
            TEXT("period", "Period"), AMOUNT("amount", "Applied amount"), TEXT("currency", "Currency"),
            TEXT("review", "Review"), TEXT("reviewer", "Reviewer"), TEXT("reviewed", "Counts as reviewed paid"),
            TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"),
            TEXT("payment_verification", "Payment verification"), TEXT("problems", "Problems"), TEXT("note", "Note"),
        ])
        for application in self.obligation_rows("applications"):
            identity = application.get("allocation")
            row = self.add_row(table, {
                **{key: application.get(key) for key in (
                    "allocation", "payment", "charge", "term", "period", "currency", "review", "reviewer",
                    "scenario_assumed", "scenario", "payment_verification", "problems", "note",
                )},
                "amount": _amount(application, "amount"), "reviewed": application.get("counts_toward_reviewed_paid"),
            }, key=identity, origins=[application.get("origin")], contributors=self.references(
                "obligation-charges", self.charge_rows, [application.get("charge")],
            ))
            if identity is not None:
                self.application_rows.setdefault(identity, []).append(row["id"])
        self.finish_table(table)

        table = self.obligation_table("payment-coverage", "Payment allocation coverage", [
            TEXT("payment", "Payment"), TEXT("date", "Date"), TEXT("account", "Account"), TEXT("owner", "Recorded owner"),
            TEXT("kind", "Kind"), AMOUNT("amount", "Signed accounting amount"), AMOUNT("payment_amount", "Outgoing payment amount"),
            TEXT("currency", "Currency"), COUNT("row_count", "Recorded row count"), TEXT("ambiguous", "Ambiguous"),
            AMOUNT("reviewed_application", "Reviewed application total"), AMOUNT("known_reviewed_application", "Known reviewed subtotal"),
            AMOUNT("allocation_difference", "Payment minus reviewed applications"), AMOUNT("unallocated_amount", "Unallocated amount"),
            TEXT("coverage_complete", "Coverage complete"), TEXT("state", "State"), TEXT("applications", "Applications"),
        ])
        for payment in self.obligation_rows("payments"):
            identities = payment.get("applications") or []
            origins = list(payment.get("origins") or [])
            origins += [row.get("origin") for row in payment.get("recorded_rows") or [] if isinstance(row, dict)]
            self.add_row(table, {
                **{key: payment.get(key) for key in (
                    "payment", "date", "account", "owner", "kind", "currency", "row_count", "ambiguous",
                    "coverage_complete", "state", "applications",
                )},
                **{key: _amount(payment, key) for key in (
                    "amount", "payment_amount", "reviewed_application", "known_reviewed_application",
                    "allocation_difference", "unallocated_amount",
                )},
            }, key=payment.get("payment"), origins=origins,
                contributors=self.references("payment-applications", self.application_rows, identities))
        self.finish_table(table)

        table = self.obligation_table("credit-adjustments", "Credit adjustments kept separate", [
            TEXT("credit", "Credit"), TEXT("term", "Term"), TEXT("charge", "Charge"), TEXT("period", "Period"),
            TEXT("effective", "Effective date"), AMOUNT("amount", "Signed adjustment"), TEXT("currency", "Currency"),
            TEXT("posture", "Posture"), TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"),
            TEXT("problems", "Problems"), TEXT("note", "Note"),
        ])
        for credit in self.obligation_rows("credits"):
            identity = credit.get("credit")
            row = self.add_row(table, {
                **{key: credit.get(key) for key in (
                    "credit", "term", "charge", "period", "effective", "currency", "posture", "scenario_assumed",
                    "scenario", "problems", "note",
                )}, "amount": _amount(credit, "amount"),
            }, key=identity, origins=[credit.get("origin")], contributors=[
                *self.references("obligation-terms", self.term_rows, [credit.get("term")]),
                *self.references("obligation-charges", self.charge_rows, [credit.get("charge")]),
            ])
            if identity is not None:
                self.credit_rows.setdefault(identity, []).append(row["id"])
            self.add_exclusion(
                "credit_not_applied_to_difference", collection="credit_adjustments", identifier=identity,
                reason="reviewed_paid_minus_charged_excludes_credits", amount=_amount(credit, "amount"),
                currency=credit.get("currency"), origins=[credit.get("origin")],
            )
        self.finish_table(table)

    def build_obligation_periods_and_claims(self):
        totals_out = self.obligations.get("totals") if isinstance(self.obligations, dict) else None
        if isinstance(self.obligations, dict):
            if not isinstance(totals_out, dict):
                _fail("invalid_projection", "The obligations section needs a totals object.")
            for name in ("periods", "claims"):
                self.rows(name, totals_out)
        table = self.obligation_table("obligation-periods", "Obligation totals by period", [
            TEXT("term", "Term"), TEXT("period", "Period"), TEXT("kind", "Kind"), TEXT("payor", "Payor"), TEXT("payee", "Payee"),
            TEXT("currency", "Currency"), TEXT("term_posture", "Term posture"), TEXT("charge_basis", "Charge basis"),
            TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"),
            AMOUNT("charged", "Charged"), AMOUNT("known_charged", "Known charged subtotal"),
            COUNT("charge_count", "Charge count"), COUNT("unknown_charge_count", "Unknown charge count"),
            AMOUNT("reviewed_paid", "Reviewed paid"), AMOUNT("known_reviewed_paid", "Known reviewed subtotal"),
            COUNT("reviewed_application_count", "Reviewed application count"),
            COUNT("unknown_reviewed_application_count", "Unknown reviewed application count"),
            AMOUNT("difference", "Reviewed paid minus charged"), TEXT("difference_direction", "Difference direction"),
            AMOUNT("overpayment", "Overpayment"), AMOUNT("underpayment", "Underpayment"), TEXT("payment_state", "Payment state"),
            TEXT("coverage_complete", "Coverage complete"), TEXT("complete", "Complete"), TEXT("conflicted", "Conflicted"),
            TEXT("charge_ids", "Contributing charges"), TEXT("application_ids", "Contributing applications"),
            TEXT("credit_ids", "Separate credits"),
        ])
        for period in self.rows("periods", totals_out) if isinstance(totals_out, dict) else []:
            row = self.add_row(table, {
                **{key: period.get(key) for key in (
                    "term", "period", "kind", "payor", "payee", "currency", "term_posture", "charge_basis", "scenario_assumed",
                    "scenario", "charge_count", "unknown_charge_count", "reviewed_application_count",
                    "unknown_reviewed_application_count", "difference_direction", "payment_state", "coverage_complete", "complete",
                    "conflicted", "charge_ids", "application_ids", "credit_ids",
                )},
                **{key: _amount(period, key) for key in (
                    "charged", "known_charged", "reviewed_paid", "known_reviewed_paid", "difference", "overpayment", "underpayment",
                )},
            }, key=period.get("period"), origins=period.get("origins") or [], contributors=[
                *self.references("obligation-charges", self.charge_rows, period.get("charge_ids")),
                *self.references("payment-applications", self.application_rows, period.get("application_ids")),
                *self.references("credit-adjustments", self.credit_rows, period.get("credit_ids")),
            ])
            self.period_rows.setdefault(_period_key(period), []).append(row["id"])
            if period.get("conflicted"):
                self.add_gap(
                    "conflicted_obligation_period", state="unresolved", scope="financial-chronology.obligations",
                    item=period.get("term"), period=period.get("period"), origins=period.get("origins") or [],
                )
        self.finish_table(table)

        amount_table = self.obligation_table("claim-amounts", "Claim amount observations", [
            TEXT("claim", "Claim"), TEXT("kind", "Claim kind"), TEXT("claimant", "Claimant"), TEXT("against", "Against"),
            TEXT("claim_posture", "Claim posture"), TEXT("entry", "Entry"), TEXT("amount_kind", "Amount kind"),
            AMOUNT("amount", "Amount"), TEXT("currency", "Currency"), TEXT("date", "Date"), TEXT("basis", "Basis"),
            TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"), TEXT("problems", "Problems"), TEXT("note", "Note"),
        ])
        for claim in self.obligation_rows("claims"):
            for amount in claim.get("amounts") or []:
                identity = amount.get("entry")
                row = self.add_row(amount_table, {
                    **{key: claim.get(key) for key in ("claim", "kind", "claimant", "against")},
                    "claim_posture": claim.get("posture"),
                    **{key: amount.get(key) for key in (
                        "entry", "amount_kind", "currency", "date", "basis", "scenario_assumed", "scenario", "problems", "note",
                    )}, "amount": _amount(amount, "amount"),
                }, key=identity, origins=[claim.get("origin"), amount.get("origin")])
                if identity is not None:
                    self.claim_amount_rows.setdefault(identity, []).append(row["id"])
        self.finish_table(amount_table)

        table = self.obligation_table("claim-totals", "Claim totals by amount kind", [
            TEXT("claim", "Claim"), TEXT("kind", "Claim kind"), TEXT("claimant", "Claimant"), TEXT("against", "Against"),
            TEXT("claim_posture", "Claim posture"), TEXT("amount_kind", "Amount kind"), TEXT("currency", "Currency"),
            AMOUNT("amount", "Amount"), AMOUNT("known_amount", "Known subtotal"), COUNT("count", "Entry count"),
            COUNT("known_count", "Known count"), COUNT("unknown_count", "Unknown count"), TEXT("complete", "Complete"),
            TEXT("coverage_complete", "Coverage complete"), TEXT("conflicted", "Conflicted"),
            TEXT("scenario_assumed", "Scenario assumed"), TEXT("scenario", "Scenario"), TEXT("basis", "Basis"),
            TEXT("dates", "Dates"), TEXT("entries", "Contributing entries"),
        ])
        for claim in self.rows("claims", totals_out) if isinstance(totals_out, dict) else []:
            identities = claim.get("entries") or []
            self.add_row(table, {
                **{key: claim.get(key) for key in (
                    "claim", "kind", "claimant", "against", "claim_posture", "amount_kind", "currency", "count", "known_count",
                    "unknown_count", "complete", "coverage_complete", "conflicted", "scenario_assumed", "scenario", "basis", "dates", "entries",
                )}, "amount": _amount(claim, "amount"), "known_amount": _amount(claim, "known_amount"),
            }, origins=claim.get("origins") or [],
                contributors=self.references("claim-amounts", self.claim_amount_rows, identities))
        self.finish_table(table)

    def build_reconciliation(self):
        coverage = self.projection.get("coverage")
        if not isinstance(coverage, dict):
            _fail("invalid_projection", "The projection needs a coverage object.")
        datasets = coverage.get("datasets") or {}
        if not isinstance(datasets, dict):
            _fail("invalid_projection", "coverage.datasets must be an object.")
        balance = coverage.get("accounting_as_of") or {}
        balance_reconciliation = balance.get("reconciliation") or {"status": "not_supplied"}
        balance_status = balance_reconciliation.get("status")
        balance_coverage = datasets.get("accounting.balances") or {}
        account_applicable = bool(
            self.account_rows
            or balance_coverage.get("visible")
            or balance_coverage.get("withheld")
            or balance_status not in (None, "not_supplied", "not_applicable")
        )
        if account_applicable:
            self.reconciliations.append(("accounting.balances.as_of", balance_reconciliation))
        transaction_rows = bool(self.obligation_rows("payments") or self.obligation_rows("applications"))
        transaction_coverage = datasets.get("accounting.transactions") or {}
        transaction_reconciliation = transaction_coverage.get("reconciliation")
        if transaction_reconciliation is None:
            transaction_reconciliation = {"status": "not_run" if transaction_rows else "not_applicable"}
        if transaction_rows or transaction_reconciliation.get("status") != "not_applicable":
            self.reconciliations.append(("accounting.transactions", transaction_reconciliation))

        table = self.table("reconciliation", "Originals reconciliation", [
            TEXT("scope", "Scope"), TEXT("status", "Status"), TEXT("inventory", "Inventory"),
            TEXT("inventory_designated", "Designated inventory"), COUNT("problem_count", "Problems"),
            COUNT("missing_count", "Missing original contributions"), COUNT("discrepancy_count", "Discrepancies"),
            COUNT("period_gap_count", "Period gaps"), TEXT("publication_status", "Publication status"),
        ], coverage=True)
        for scope, reconciliation in self.reconciliations:
            status = reconciliation.get("status") or "unknown"
            origins = []
            for key in ("missing", "discrepancies", "period_gaps", "not_in_groups"):
                for finding in reconciliation.get(key) or []:
                    if not isinstance(finding, dict):
                        continue
                    origin = finding.get("origin")
                    if not isinstance(origin, dict):
                        origin = self.origin_at(finding.get("at") or (finding.get("original") or {}).get("at"))
                    if origin:
                        origins.append(origin)
            self.add_row(table, {
                "scope": scope, "status": status, "inventory": reconciliation.get("inventory"),
                "inventory_designated": reconciliation.get("inventory_designated"),
                "problem_count": len(reconciliation.get("problems") or []),
                "missing_count": len(reconciliation.get("missing") or []),
                "discrepancy_count": len(reconciliation.get("discrepancies") or []),
                "period_gap_count": len(reconciliation.get("period_gaps") or []),
                "publication_status": (reconciliation.get("publication") or {}).get("status"),
            }, origins=origins)
            if status == "blocked":
                self.status_reasons.add("reconciliation_blocked")
            elif status not in ("matched", "not_applicable"):
                self.status_reasons.add("originals_not_reconciled")
            for problem in reconciliation.get("problems") or []:
                self.add_gap("reconciliation_problem", state=status, scope=scope, message=str(problem), origins=origins)
            for gap in reconciliation.get("period_gaps") or []:
                self.add_gap(
                    "period_gap", state=status, scope=scope, message=gap.get("reason"), period=gap.get("series"),
                    since=gap.get("since"), until=gap.get("until"), origins=origins,
                )
            for missing in reconciliation.get("missing") or []:
                origin = self.origin_at(missing.get("at"))
                self.add_gap(
                    "missing_original_contribution", state=status, scope=scope, item=missing.get("at"),
                    date=missing.get("date"), amount=missing.get("value"), unit=missing.get("unit"),
                    origins=[origin] if origin else [],
                )
            for discrepancy in reconciliation.get("discrepancies") or []:
                origin = discrepancy.get("origin") if isinstance(discrepancy.get("origin"), dict) else self.origin_at(discrepancy.get("at"))
                self.add_gap(
                    "reconciliation_discrepancy", state=status, scope=scope, item=discrepancy.get("row"),
                    message=discrepancy.get("reason"), origins=[origin] if origin else [],
                )
            for omitted in reconciliation.get("not_in_groups") or []:
                original = omitted.get("original") or {}
                origin = omitted.get("origin") if isinstance(omitted.get("origin"), dict) else self.origin_at(original.get("at"))
                self.add_exclusion(
                    "reconciled_row_not_in_group", collection=scope, identifier=omitted.get("id"),
                    reason=omitted.get("reason"), amount=omitted.get("value"), origins=[origin] if origin else [],
                )
        self.finish_table(table)
        return datasets

    def build_coverage(self, datasets):
        accounts = self.rows("items")
        states = Counter((item.get("value") or {}).get("state") or "unknown" for item in accounts)
        zero = sum((item.get("value") or {}).get("amount") == "0" for item in accounts)
        table = self.table("account-coverage", "Account and item coverage", [
            TEXT("state", "Value state"), COUNT("count", "Item count"), COUNT("zero_count", "Known zero values"),
        ], coverage=True)
        for state in sorted(set(states) | {"known", "missing", "unknown", "unresolved", "unresolved_withheld"}):
            self.add_row(table, {"state": state, "count": states[state], "zero_count": zero if state == "known" else 0}, key=state)
        self.finish_table(table)

        payments = self.obligation_rows("payments")
        payment_accounts = {}
        for payment in payments:
            payment_accounts.setdefault(payment.get("account"), []).append(payment)
        table = self.table("payment-account-coverage", "Transaction account coverage", [
            TEXT("account", "Recorded account"), TEXT("currencies", "Currencies"), COUNT("payment_rows", "Payment rows"),
            COUNT("ambiguous_rows", "Ambiguous rows"), COUNT("unresolved_rows", "Unresolved rows"),
        ], coverage=True, supplied=isinstance(self.obligations, dict))
        for account in sorted(payment_accounts, key=lambda value: "" if value is None else value):
            members = payment_accounts[account]
            currencies = sorted({member.get("currency") for member in members if member.get("currency") is not None})
            origins = [origin for member in members for origin in member.get("origins") or []]
            self.add_row(table, {
                "account": account, "currencies": currencies or None, "payment_rows": len(members),
                "ambiguous_rows": sum(member.get("ambiguous") is True for member in members),
                "unresolved_rows": sum(member.get("state") == "unresolved" for member in members),
            }, key=account, origins=origins)
        self.finish_table(table)

        periods = []
        if isinstance(self.obligations, dict):
            periods = self.rows("periods", self.obligations["totals"])
        table = self.table("period-coverage", "Obligation period coverage", [
            TEXT("term", "Term"), TEXT("period", "Period"), TEXT("currency", "Currency"),
            TEXT("coverage_complete", "Coverage complete"), TEXT("complete", "Complete"), TEXT("payment_state", "Payment state"),
            COUNT("charge_count", "Charge count"), COUNT("unknown_charge_count", "Unknown charges"),
            COUNT("reviewed_application_count", "Reviewed applications"),
            COUNT("unknown_reviewed_application_count", "Unknown reviewed applications"),
        ], coverage=True)
        for period in periods:
            key = _period_key(period)
            self.add_row(table, {name: period.get(name) for name in (
                "term", "period", "currency", "coverage_complete", "complete", "payment_state", "charge_count",
                "unknown_charge_count", "reviewed_application_count", "unknown_reviewed_application_count",
            )}, key=period.get("period"), contributors=self.references("obligation-periods", self.period_rows, [key]),
                origins=period.get("origins") or [])
        self.finish_table(table)

        table = self.table("dataset-coverage", "Projected dataset coverage", [
            TEXT("dataset", "Dataset"), COUNT("visible", "Visible rows"), COUNT("selected", "Selected rows"),
            COUNT("included", "Included rows"), COUNT("withheld", "Withheld rows"),
            COUNT("excluded_by_report", "Excluded by report"), COUNT("issues", "Issues"),
        ], coverage=True)
        withheld = 0
        for name in sorted(datasets):
            row = datasets[name]
            if not isinstance(row, dict):
                _fail("invalid_projection", "Every dataset coverage entry must be an object.")
            count = row.get("withheld") or 0
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                _fail("invalid_projection", "Dataset withheld counts must be nonnegative integers.")
            withheld += count
            self.add_row(table, {"dataset": name, **{key: row.get(key) for key in (
                "visible", "selected", "included", "withheld", "excluded_by_report", "issues",
            )}}, key=name)
            if count:
                self.add_gap("withheld_rows", state="withheld", scope=name, count=count)
                self.status_reasons.add("withheld_rows")
        self.finish_table(table)
        for name in self.projection.get("coverage", {}).get("not_projected_datasets") or []:
            self.add_exclusion("dataset_not_projected", collection="datasets", identifier=name, reason="not_in_projection")
        return {
            "accounts": {
                "rows": len(accounts), "known": states["known"], "zero": zero,
                **{state: states[state] for state in sorted(states) if state != "known"},
            },
            "periods": {
                "rows": len(periods),
                "complete": sum(row.get("complete") is True for row in periods),
                "incomplete": sum(row.get("complete") is False for row in periods),
                "unknown_coverage": sum(row.get("coverage_complete") is None for row in periods),
            },
            "transaction_accounts": {
                "payment_rows": len(payments), "known_accounts": sum(account is not None for account in payment_accounts),
                "missing_account_rows": len(payment_accounts.get(None, [])),
            },
            "withheld": withheld,
            "as_of": (self.projection.get("request") or {}).get("as_of"),
            "currency": (self.projection.get("request") or {}).get("currency"),
            "datasets": copy.deepcopy(datasets),
            "not_projected_datasets": copy.deepcopy(self.projection.get("coverage", {}).get("not_projected_datasets") or []),
        }

    def build_issues(self):
        for issue in self.rows("issues"):
            origins = []
            if isinstance(issue.get("origin"), dict):
                origins.append(issue["origin"])
            origins += [origin for origin in issue.get("origins") or [] if isinstance(origin, dict)]
            self.add_gap(
                issue.get("code") or "projection_issue", state=issue.get("severity") or "warning",
                scope=".".join(str(value) for value in (issue.get("package"), issue.get("dataset")) if value),
                message=issue.get("message"), item=issue.get("item"), period=issue.get("period"),
                origins=origins,
            )
        if not isinstance(self.obligations, dict):
            self.add_gap("obligations_not_supplied", state="not_supplied", scope="financial-chronology.obligations")
        elif isinstance(self.obligations.get("issues"), list):
            for issue in self.obligations["issues"]:
                if not isinstance(issue, dict):
                    continue
                origins = []
                if isinstance(issue.get("origin"), dict):
                    origins.append(issue["origin"])
                origins += [origin for origin in issue.get("origins") or [] if isinstance(origin, dict)]
                self.add_gap(
                    issue.get("code") or "obligation_issue", state="warning", scope="financial-chronology.obligations",
                    message=issue.get("message"), item=issue.get("term"), period=issue.get("period"),
                    origins=origins,
                )

    def evidence_appendix(self, withheld):
        entries = []
        for identifier in sorted(self.evidence):
            origin = self.evidence[identifier]["origin"]
            locator = origin.get("origin")
            source = origin.get("source")
            citation = locator or source or origin.get("id")
            locator_state = "native_locator" if locator else ("source_only" if source else "row_only")
            if not citation:
                locator_state = "missing"
            entries.append({
                "id": identifier,
                "package": origin.get("package"), "dataset": origin.get("dataset"), "row_id": origin.get("id"),
                "table": origin.get("table"), "source": source, "native_locator": locator,
                "citation": citation, "source_sha256": origin.get("source_sha256"),
                "revision": _cell(origin.get("revision")), "revisions": [_cell(value) for value in origin.get("revisions") or []],
                "locator_state": locator_state, "used_by": sorted(self.evidence[identifier]["used_by"]),
            })
        return {
            "schema": APPENDIX_SCHEMA,
            "entries": entries,
            "withheld": withheld,
            "missing_native_locators": sum(entry["native_locator"] is None for entry in entries),
            "missing_sources": sum(entry["source"] is None for entry in entries),
        }

    def build(self):
        if not isinstance(self.projection, dict) or self.projection.get("schema") != PROJECTION_SCHEMA:
            _fail("unsupported_projection", "The schedule supports only " + PROJECTION_SCHEMA + ".")
        if not isinstance(self.projection.get("request"), dict) or not isinstance(self.projection.get("provenance"), dict):
            _fail("invalid_projection", "The projection needs request and provenance objects.")
        self.gaps = self.table("known-gaps", "Known gaps and findings", [
            TEXT("code", "Code"), TEXT("state", "State"), TEXT("scope", "Scope"), TEXT("item", "Item"),
            TEXT("period", "Period or series"), COUNT("count", "Count"), TEXT("message", "Finding"),
            TEXT("since", "From"), TEXT("until", "Through"), TEXT("date", "Date"), AMOUNT("amount", "Amount"),
            TEXT("unit", "Unit"),
        ])
        self.exclusions = self.table("exclusions", "Explicit exclusions", [
            TEXT("code", "Code"), TEXT("collection", "Collection"), TEXT("id", "Excluded ID"), TEXT("reason", "Reason"),
            TEXT("item", "Item"), TEXT("component", "Component"), TEXT("classification", "Classification"),
            TEXT("posture", "Posture"), TEXT("date", "Date"), TEXT("currency", "Currency"),
            AMOUNT("amount", "Amount"), TEXT("problems", "Problems"),
        ])
        self.build_accounts()
        self.build_value_totals()
        self.build_positions()
        self.build_allocations()
        self.build_transfers()
        self.build_obligation_terms_and_charges()
        self.build_applications_payments_and_credits()
        self.build_obligation_periods_and_claims()
        datasets = self.build_reconciliation()
        coverage = self.build_coverage(datasets)
        self.build_issues()
        self.finish_table(self.gaps)
        self.finish_table(self.exclusions)
        if any(
            row["cells"].get("complete") == "false"
            or row["cells"].get("conflicted") == "true"
            or (
                table["id"] == "payment-coverage"
                and (
                    row["cells"].get("ambiguous") == "true"
                    or row["cells"].get("coverage_complete") != "true"
                    or row["cells"].get("state") in ("unresolved", "overallocated")
                )
            )
            for table in self.tables for row in table["rows"]
        ):
            self.status_reasons.add("incomplete_or_conflicted_rows")
        status = "blocked" if "reconciliation_blocked" in self.status_reasons else (
            "provisional" if self.status_reasons else "complete"
        )
        provenance = self.projection["provenance"]
        package_refs = provenance.get("packages") or [
            value for value in (self.projection.get("accounting"), self.projection.get("package")) if isinstance(value, dict)
        ]
        return {
            "schema": SCHEMA,
            "schedule": {"id": "financial-schedule", "version": SCHEDULE_VERSION},
            "status": status,
            "status_reasons": sorted(self.status_reasons),
            "request": copy.deepcopy(self.projection["request"]),
            "rules": {
                "financial_arithmetic": "selected_projection_only",
                "owner_inference": False, "classification_inference": False, "allocation_inference": False,
                "equal_split": False, "currency_conversion": False, "missing_is_zero": False,
                "complete_coverage_inference": False, "credits_applied_to_difference": False,
                "filing_record": False, "service_record": False, "acceptance_record": False,
            },
            "tables": [table for table in self.tables if table not in (self.exclusions, self.gaps)],
            "coverage_tables": self.coverage_tables,
            "coverage": coverage,
            "exclusions": self.exclusions,
            "gaps": self.gaps,
            "reconciliation": [
                {"scope": scope, **copy.deepcopy(reconciliation)} for scope, reconciliation in self.reconciliations
            ],
            "evidence_appendix": self.evidence_appendix(coverage["withheld"]),
            "provenance": {
                "schedule_input_sha256": hashlib.sha256(receipts.canonical(self.projection)).hexdigest(),
                "projection_input_sha256": provenance.get("input_sha256"),
                "record_head": copy.deepcopy(provenance.get("record_head")),
                "packages": copy.deepcopy(package_refs),
                "sources": copy.deepcopy(provenance.get("sources") or []),
                "projection_calculator": copy.deepcopy(self.projection.get("calculator")),
            },
        }


def build(projection) -> dict:
    """Arrange an existing projection without opening or changing a workspace."""
    return _Build(projection).build()


def schedule(ws, request) -> dict:
    """Read one selected projection and return its deterministic local schedule."""
    projection = financial_chronology.project(ws, request)
    return build(projection)
