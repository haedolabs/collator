"""Slice-and-dice queries over an invented equipment-cooperative projection."""
import copy
import csv
import json
from pathlib import Path
import tempfile
import unittest

from collator import (
    ROOT, financial_chronology, financial_obligations, financial_query, financial_series,
    package_tables, packages, workspace,
)
from _helpers import TempCache


HUGE = "1000000000000000000000000000000000000000.0100"


def origin(dataset, row_id, source):
    package = "accounting" if dataset == "balances" else "financial-chronology"
    return {
        "package": package,
        "dataset": dataset,
        "id": row_id,
        "table": dataset + "_rows",
        "source": source,
        "origin": source + "#row:1",
        "source_sha256": "a" * 64,
        "revision": None,
        "revisions": [],
    }


def obligation_input(dataset, identity_field, identity, fields, source=None):
    return {
        "id": dataset + "/" + identity,
        "fields": {identity_field: identity, **fields},
        "table": dataset + "_table",
        "source": source or "source-" + dataset,
        "origin": dataset + "#row:" + identity,
        "source_sha256": "d" * 64,
        "revision": 4,
        "problems": [],
    }


def observation(row_id, item, day, amount, currency, owner, source="src-balances"):
    return {
        "observation": row_id,
        "date": day,
        "amount": amount,
        "recorded_amount": amount,
        "currency": currency,
        "accounting_kind": "asset",
        "owner": owner,
        "institution": "Example Bank",
        "description": item + " observation",
        "selected": False,
        "in_request_currency": currency == "USD",
        "problems": [],
        "origin": origin("balances", row_id, source),
    }


def classification(row_id, item, component, label, posture, day, source="src-classifications"):
    return {
        "decision": row_id,
        "item": item,
        "component": component,
        "classification": label,
        "posture": posture,
        "asserted_by": "Reviewer",
        "date": day,
        "reason": "Invented review",
        "reviewer": "R1",
        "review": "checked",
        "selected": True,
        "origin": origin("classifications", row_id, source),
    }


def item(item_id, kind, owner, observations, classifications, selected_observation=None, selected_class=None):
    selected_observation = next(
        (row for row in observations if row["observation"] == selected_observation), None,
    )
    selected_class = next(
        (row for row in classifications if row["decision"] == selected_class), None,
    )
    for row in observations:
        row["selected"] = row is selected_observation
    for row in classifications:
        row["selected"] = row is selected_class
    value = {
        "amount": selected_observation["amount"] if selected_observation else None,
        "currency": selected_observation["currency"] if selected_observation else "USD",
        "date": selected_observation["date"] if selected_observation else None,
        "observation": selected_observation["observation"] if selected_observation else None,
        "basis": "accounting_as_of" if selected_observation else None,
        "state": "known" if selected_observation and selected_observation["amount"] is not None else "missing",
    }
    return {
        "item": item_id,
        "kind": kind,
        "title": item_id.title(),
        "owner": owner,
        "note": "Invented equipment record",
        "origin": origin("items", "row-" + item_id, "src-items"),
        "value": value,
        "value_observations": observations,
        "classification_observations": classifications,
        "classification": selected_class,
        "classification_state": "selected" if selected_class else "missing",
    }


def fixture():
    camera_values = [
        observation("balance-B1", "camera", "2090-05-01", "100.0000", "USD", "Aster"),
        observation("balance-B2", "camera", "2090-05-02", "200.00", "EUR", "Aster", "src-balances-alt"),
        observation("balance-B3", "camera", None, None, None, None),
    ]
    camera_classes = [classification("class-C1", "camera", "whole", "operating", "reviewed", "2090-05-02")]
    sensor_values = [observation("balance-B4", "sensor", "2090-05-01", "0.20", "USD", "Aster")]
    sensor_classes = [classification("class-C2", "sensor", "whole", "operating", "reviewed", "2090-05-03")]
    loan_classes = [classification("class-C4", "loan", "whole", "financing", "asserted", "2090-05-02")]
    items = [
        item("camera", "asset", "Aster", camera_values, camera_classes, "balance-B1", "class-C1"),
        item("sensor", "asset", "Aster", sensor_values, sensor_classes, "balance-B4", "class-C2"),
        item("loan", "debt", "Birch", [], loan_classes, selected_class="class-C4"),
    ]
    positions = [
        {
            "position": "position-proposed",
            "date": "2090-05-03",
            "kind": "proposed",
            "party": "Aster",
            "version": "1",
            "supersedes": None,
            "superseded_by": [],
            "note": "Invented proposal",
            "selected": False,
            "origin": origin("positions", "position-P1", "src-positions"),
        },
        {
            "position": "position-ordered",
            "date": "2090-05-04",
            "kind": "ordered",
            "party": None,
            "version": "1",
            "supersedes": None,
            "superseded_by": [],
            "note": "Invented instrument",
            "selected": True,
            "origin": origin("positions", "position-P2", "src-positions"),
        },
    ]
    allocations = [
        {
            "allocation": "A1",
            "position": "position-proposed",
            "position_kind": "proposed",
            "item": "camera",
            "component": "whole",
            "party": "Aster",
            "share": None,
            "recorded_amount": HUGE,
            "currency": "USD",
            "derived_share_amount": None,
            "projected_amount": HUGE,
            "projected_currency": "USD",
            "projection_basis": "amount",
            "classification_decision": "class-C1",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("allocations", "allocation-A1", "src-allocations"),
        },
        {
            "allocation": "A2",
            "position": "position-ordered",
            "position_kind": "ordered",
            "item": "camera",
            "component": "whole",
            "party": "Aster",
            "share": "0.2500",
            "recorded_amount": None,
            "currency": None,
            "derived_share_amount": "25.0000",
            "projected_amount": "25.0000",
            "projected_currency": "USD",
            "projection_basis": "share",
            "classification_decision": "class-C1",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("allocations", "allocation-A2", "src-allocations"),
        },
        {
            "allocation": "A5",
            "position": "position-ordered",
            "position_kind": "ordered",
            "item": "sensor",
            "component": "whole",
            "party": "Aster",
            "share": "1.0000",
            "recorded_amount": None,
            "currency": None,
            "derived_share_amount": "0.2000",
            "projected_amount": "0.2000",
            "projected_currency": "USD",
            "projection_basis": "share",
            "classification_decision": "class-C2",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("allocations", "allocation-A5", "src-allocations"),
        },
        {
            "allocation": "A3",
            "position": "position-ordered",
            "position_kind": "ordered",
            "item": "sensor",
            "component": "whole",
            "party": "Birch",
            "share": None,
            "recorded_amount": "30.00",
            "currency": "EUR",
            "derived_share_amount": None,
            "projected_amount": "30.00",
            "projected_currency": "EUR",
            "projection_basis": "amount",
            "classification_decision": "class-C2",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("allocations", "allocation-A3", "src-allocations-alt"),
        },
        {
            "allocation": "A4",
            "position": "position-ordered",
            "position_kind": "ordered",
            "item": "untracked",
            "component": None,
            "party": None,
            "share": None,
            "recorded_amount": None,
            "currency": None,
            "derived_share_amount": None,
            "projected_amount": None,
            "projected_currency": None,
            "projection_basis": None,
            "classification_decision": None,
            "classification": None,
            "classification_posture": None,
            "note": None,
            "origin": origin("allocations", "allocation-A4", "src-allocations"),
        },
    ]
    transfers = [
        {
            "transfer": "T1",
            "position": "position-proposed",
            "position_kind": "proposed",
            "allocation": "A1",
            "item": "camera",
            "component": "whole",
            "party": "Aster",
            "date": "2090-05-10",
            "kind": "payment",
            "amount": "5.0000",
            "currency": "USD",
            "value_state": "known",
            "classification_decision": "class-C1",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("transfers", "transfer-T1", "src-transfers"),
        },
        {
            "transfer": "T2",
            "position": "position-ordered",
            "position_kind": "ordered",
            "allocation": "A2",
            "item": "camera",
            "component": "whole",
            "party": "Birch",
            "date": "2090-05-11",
            "kind": "payment",
            "amount": "2.50",
            "currency": "USD",
            "value_state": "known",
            "classification_decision": "class-C1",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("transfers", "transfer-T2", "src-transfers"),
        },
        {
            "transfer": "T3",
            "position": "position-ordered",
            "position_kind": "ordered",
            "allocation": "A3",
            "item": "sensor",
            "component": "whole",
            "party": "Birch",
            "date": "2090-05-12",
            "kind": "payout",
            "amount": "30.00",
            "currency": "EUR",
            "value_state": "known",
            "classification_decision": "class-C2",
            "classification": "operating",
            "classification_posture": "reviewed",
            "note": None,
            "origin": origin("transfers", "transfer-T3", "src-transfers"),
        },
    ]
    events = []
    for entry in items:
        for row in entry["value_observations"]:
            events.append({
                "event": "value_observation",
                "date": row["date"],
                "package": "accounting",
                "dataset": "balances",
                "id": row["observation"],
                "item": entry["item"],
                "amount": row["amount"],
                "currency": row["currency"],
                "origin": row["origin"],
            })
        for row in entry["classification_observations"]:
            events.append({
                "event": "classification",
                "date": row["date"],
                "package": "financial-chronology",
                "dataset": "classifications",
                "id": "event-" + row["decision"],
                "decision": row["decision"],
                "item": entry["item"],
                "component": row["component"],
                "classification": row["classification"],
                "posture": row["posture"],
                "selected": row["selected"],
                "origin": row["origin"],
            })
    for row in positions:
        events.append({
            "event": "position",
            "date": row["date"],
            "package": "financial-chronology",
            "dataset": "positions",
            "id": "event-" + row["position"],
            "position": row["position"],
            "position_kind": row["kind"],
            "party": row["party"],
            "version": row["version"],
            "supersedes": None,
            "selected": row["selected"],
            "origin": row["origin"],
        })
    for row in transfers:
        events.append({
            "event": "actual_transfer",
            "date": row["date"],
            "package": "financial-chronology",
            "dataset": "transfers",
            "id": "event-" + row["transfer"],
            "transfer": row["transfer"],
            "position": row["position"],
            "allocation": row["allocation"],
            "item": row["item"],
            "component": row["component"],
            "party": row["party"],
            "transfer_kind": row["kind"],
            "amount": row["amount"],
            "currency": row["currency"],
            "origin": row["origin"],
        })
    events.append({
        "event": "milestone",
        "date": "2090-05-02",
        "package": "financial-chronology",
        "dataset": "milestones",
        "id": "milestone-M1",
        "milestone": "review-complete",
        "milestone_kind": "review",
        "posture": "agreed",
        "asserted_by": "Reviewer",
        "selected": True,
        "after_as_of": False,
        "origin": origin("milestones", "milestone-M1", "src-milestones"),
    })

    def total(measure, refs, **fields):
        row = {
            "party": "Aster",
            "kind": "asset",
            "classification": "operating",
            "classification_posture": "reviewed",
            "currency": "USD",
            "known_count": len(refs),
            "unknown_count": 0,
            "complete": True,
        }
        if measure == "values":
            row["items"] = refs
            row["amount"] = "100.2000"
        elif measure == "allocations":
            row["allocations"] = refs
            row["items"] = sorted({"camera" if value in ("A1", "A2") else "sensor" for value in refs})
            row["amount"] = HUGE if refs == ["A1"] else ("25.2000" if refs == ["A2", "A5"] else "30.00")
        else:
            row["transfers"] = refs
            row["items"] = ["camera" if refs != ["T3"] else "sensor"]
            row["amount"] = {"T1": "5.0000", "T2": "2.50", "T3": "30.00"}[refs[0]]
        row["known_amount"] = row["amount"]
        row.update(fields)
        return row

    value_refs = [
        {"item": "camera", "value_observation": "balance-B1", "classification_decision": "class-C1"},
        {"item": "sensor", "value_observation": "balance-B4", "classification_decision": "class-C2"},
    ]
    totals = {
        "values": [
            total("values", value_refs, party_basis="balance_owner"),
            total("values", [{"item": "loan", "value_observation": None, "classification_decision": "class-C4"}],
                  party="Birch", party_basis="item_owner", kind="debt", classification="financing",
                  classification_posture="asserted", amount=None, known_amount=None, known_count=0,
                  unknown_count=1, complete=False),
        ],
        "allocations": [
            total("allocations", ["A1"], position="position-proposed", position_kind="proposed",
                  party_basis="allocated_party", component="whole"),
            total("allocations", ["A2", "A5"], position="position-ordered", position_kind="ordered",
                  party_basis="allocated_party", component="whole"),
            total("allocations", ["A3"], position="position-ordered", position_kind="ordered", party="Birch",
                  party_basis="allocated_party", component="whole", currency="EUR"),
        ],
        "actual_transfers": [
            total("actual_transfers", ["T1"], position="position-proposed", position_kind="proposed",
                  transfer_kind="payment", party_basis="recipient", component="whole"),
            total("actual_transfers", ["T2"], position="position-ordered", position_kind="ordered", party="Birch",
                  transfer_kind="payment", party_basis="recipient", component="whole"),
            total("actual_transfers", ["T3"], position="position-ordered", position_kind="ordered", party="Birch",
                  transfer_kind="payout", party_basis="recipient", component="whole", currency="EUR"),
        ],
    }
    return {
        "schema": "factualfilings.finance-chronology/0.1",
        "calculator": {"id": "financial-chronology", "version": "0.2.0"},
        "request": {
            "as_of": "2090-06-30",
            "currency": "USD",
            "scenario": "equipment cooperative research snapshot",
            "position": "position-ordered",
            "selected": {"values": [], "classifications": [], "milestones": ["review-complete"]},
            "boundary": None,
            "for_export": False,
        },
        "items": items,
        "positions": positions,
        "allocations": allocations,
        "transfers": transfers,
        "totals": totals,
        "events": events,
        "provenance": {
            "record_head": {"changes": 10, "sha256": "b" * 64},
            "input_sha256": "c" * 64,
            "packages": [{"id": "financial-chronology", "version": "0.2.0"}],
            "sources": [
                {"id": source, "sha256": "a" * 64}
                for source in sorted({
                    "src-items", "src-balances", "src-balances-alt", "src-classifications", "src-positions",
                    "src-allocations", "src-allocations-alt", "src-transfers", "src-milestones",
                })
            ],
        },
    }


class FinancialQueryTests(unittest.TestCase):
    def setUp(self):
        self.projection = fixture()

    def obligations_output(self):
        terms = [obligation_input("obligation_terms", "term", "term-a", {
            "instrument": "instrument-shared", "version": "1", "kind": "equipment support",
            "payor": "North Workshop", "payee": "Tool Library", "start": "2090-01-01",
            "end": "2090-12-31", "amount": "1000.00", "currency": "USD",
            "frequency": "monthly", "posture": "ordered", "note": "invented term",
        })]
        charges = [obligation_input("charges", "charge", "charge-a", {
            "term": "term-a", "period": "2090-01", "due": "2090-01-31",
            "amount": "1000.00", "currency": "USD", "basis": "ordered", "note": "invented charge",
        })]
        applications = [
            obligation_input("payment_allocations", "allocation", "app-reviewed", {
                "payment": "payment-reviewed", "charge": "charge-a", "amount": "1200.00", "currency": "USD",
                "reviewer": "Reviewer A", "review": "reviewed", "note": "invented reviewed application",
            }),
            obligation_input("payment_allocations", "allocation", "app-pending", {
                "payment": "payment-pending", "charge": "charge-a", "amount": "50.00", "currency": "USD",
                "reviewer": "Reviewer B", "review": "pending", "scenario": "planning-case",
                "note": "invented pending application",
            }),
        ]
        credits = [obligation_input("credit_adjustments", "credit", "credit-a", {
            "term": "term-a", "charge": "charge-a", "effective": "2090-02-01",
            "amount": "25.00", "currency": "USD", "posture": "ordered", "note": "invented credit",
        })]
        payments = [
            obligation_input("payments", "transaction_id", "payment-reviewed", {
                "date": "2090-02-01", "account": "Operating account", "currency": "USD", "amount": "-1200.00",
                "owner": "North Workshop", "kind": "expense", "description": "invented reviewed payment",
            }),
            obligation_input("payments", "transaction_id", "payment-pending", {
                "date": "2090-02-02", "account": "Operating account", "currency": "USD", "amount": "-50.00",
                "owner": "North Workshop", "kind": "expense", "description": "invented pending payment",
            }),
        ]
        claims = [obligation_input("claims", "claim", "claim-a", {
            "kind": "reimbursement", "claimant": "North Workshop", "against": "Tool Library",
            "posture": "asserted", "date": "2090-03-01", "note": "invented claim",
        })]
        claim_amounts = [
            obligation_input("claim_amounts", "entry", "entry-asserted", {
                "claim": "claim-a", "amount_kind": "asserted", "amount": "500.00", "currency": "USD",
                "date": "2090-03-01", "basis": "recorded observation", "note": "invented asserted amount",
            }),
            obligation_input("claim_amounts", "entry", "entry-unknown", {
                "claim": "claim-a", "amount_kind": "remaining", "amount": None, "currency": "USD",
                "date": "2090-03-02", "basis": "unresolved observation", "note": "invented unknown amount",
            }),
        ]
        coverage = {name: True for name in (*financial_obligations.DATASETS, "payments")}
        return financial_obligations.calculate(
            obligation_terms=terms, charges=charges, payment_allocations=applications,
            credit_adjustments=credits, claims=claims, claim_amounts=claim_amounts,
            payments=payments, coverage=coverage,
        )

    def series_output(self, unknown=False):
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "workspace", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")

            def take(package, dataset, headings, rows):
                path = root / (dataset + ".csv")
                with path.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(headings)
                    writer.writerows(rows)
                package_tables.import_table(
                    ws, package, dataset, path, table=dataset + "_rows", why="invented series query integration",
                )

            if unknown:
                take(
                    "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
                    [["I1", "unknown", "asset", "Unknown", "Workshop", ""]],
                )
                take(
                    "accounting", "balances",
                    ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                    [["B1", "2090-01-02", "unknown", "USD", "not readable", "asset", "Workshop", "", ""]],
                )
                return financial_series.series(ws, {
                    "start": "2090-01-02", "end": "2090-01-02", "currency": "USD", "interval": "day",
                    "selected": {"values": [], "classifications": [], "milestones": []},
                })

            take(
                "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
                [
                    ["I1", "camera", "asset", "Camera", "Aster Stable", ""],
                    ["I2", "sensor", "asset", "Sensor", "Aster Stable", ""],
                    ["I3", "loan", "debt", "Equipment loan", "Birch Stable", ""],
                ],
            )
            take(
                "accounting", "balances",
                ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                [
                    ["B1", "2090-01-01", "camera", "USD", "100.0000", "asset", "Aster Current", "", ""],
                    ["B2", "2090-01-01", "sensor", "USD", "50.0000", "asset", "Birch Current", "", ""],
                    ["B3", "2090-01-02", "loan", "USD", "25.0000", "liability", "Birch Current", "", ""],
                ],
            )
            take(
                "accounting", "transactions",
                ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
                 "category", "kind", "owner", "transaction_id"],
                [
                    ["N1", "2090-01-01", "operating", "USD", "600.00", "", "", "Employer", "income", "Pay",
                     "income", "Aster Current", "income-a"],
                    ["N2", "2090-01-02", "operating", "USD", "-200.00", "", "", "Supplier", "expense", "Parts",
                     "expense", "Birch Current", "expense-a"],
                    ["N3", "2090-01-03", "operating", "USD", "0.02", "", "", "Employer", "income", "Pay",
                     "income", "Aster Current", "income-b"],
                    ["N4", "2090-01-03", "operating", "USD", "-2.50", "", "", "Supplier", "expense", "Parts",
                     "expense", "Birch Current", "expense-b"],
                ],
            )
            take(
                "financial-chronology", "classifications",
                ["id", "decision", "item", "component", "classification", "posture", "asserted_by", "date",
                 "reason", "reviewer", "review"],
                [
                    ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-01-01", "", "R", "checked"],
                    ["C2", "class-sensor", "sensor", "whole", "operating", "reviewed", "Reviewer", "2090-01-01", "", "R", "checked"],
                    ["C3", "class-loan", "loan", "whole", "financing", "reviewed", "Reviewer", "2090-01-02", "", "R", "checked"],
                ],
            )
            take(
                "financial-chronology", "milestones", ["id", "milestone", "date", "kind", "asserted_by", "posture", "note"],
                [
                    ["M1", "separation-a", "2090-01-02", "separation", "Reviewer", "asserted", ""],
                    ["M2", "inspection-a", "2090-01-03", "inspection", "Reviewer", "reviewed", ""],
                ],
            )
            take(
                "financial-chronology", "positions", ["id", "position", "date", "kind", "party", "version", "supersedes", "note"],
                [
                    ["P1", "position-proposed", "2090-01-02", "proposed", "Aster Current", "1", "", ""],
                    ["P2", "position-ordered", "2090-01-03", "ordered", "Birch Current", "1", "", ""],
                ],
            )
            take(
                "financial-chronology", "transfers",
                ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
                 "amount", "currency", "note"],
                [["T1", "transfer-camera", "position-ordered", "", "camera", "whole", "Birch Current",
                  "2090-01-03", "payment", "5.0000", "USD", ""]],
            )
            return financial_series.series(ws, {
                "start": "2090-01-01", "end": "2090-01-03", "currency": "USD", "interval": "day",
                "scenario": "invented equipment series",
                "selected": {
                    "values": [],
                    "classifications": ["class-camera", "class-sensor", "class-loan"],
                    "milestones": ["separation-a"],
                },
            })

    def test_multi_dimension_slice_and_contains_matching(self):
        filters = {
            "party": {"exact": "Aster", "include_unknown": False},
            "item": "camera",
            "kind": "asset",
            "classification": {"contains": "perat"},
            "classification_posture": "reviewed",
            "position": "position-ordered",
            "instrument": {"contains": "der"},
            "currency": "USD",
            "date": {"from": "2090-05-01", "to": "2090-05-31"},
        }
        result = financial_query.query(self.projection, {"filters": filters, "group_by": ["item", "currency"]})
        self.assertEqual(result["contributing_ids"]["allocations"], ["A2"])
        self.assertEqual(result["rows"]["allocations"][0]["projected_amount"], "25.0000")
        self.assertEqual(result["counts"]["totals.allocations"], 0)
        allocation_group = next(group for group in result["groups"] if group["collection"] == "allocations")
        self.assertEqual(allocation_group["key"], {"item": "camera", "currency": "USD"})
        self.assertEqual(allocation_group["row_ids"], ["A2"])
        self.assertNotIn("amount", allocation_group)
        self.assertNotIn("total_rows", allocation_group)

        filters.pop("item")
        exact = financial_query.query(self.projection, {"filters": filters})
        self.assertEqual(exact["contributing_ids"]["allocations"], ["A2", "A5"])
        self.assertEqual(len(exact["rows"]["totals"]["allocations"]), 1)
        self.assertEqual(exact["rows"]["totals"]["allocations"][0]["amount"], "25.2000")
        self.assertEqual(exact["contributing_ids"]["totals.allocations"], ["A2", "A5"])

    def test_unknown_values_survive_and_can_be_explicitly_excluded(self):
        result = financial_query.query(self.projection, {"filters": {"currency": "USD"}})
        observation_ids = result["contributing_ids"]["value_observations"]
        self.assertEqual(observation_ids, ["balance-B1", "balance-B3", "balance-B4"])
        self.assertNotIn("balance-B2", observation_ids)
        unknown = next(row for row in result["rows"]["value_observations"] if row["observation"] == "balance-B3")
        self.assertIsNone(unknown["amount"])
        self.assertIsNone(unknown["currency"])
        self.assertIn("A4", result["contributing_ids"]["allocations"])

        strict = financial_query.query(self.projection, {
            "filters": {"currency": {"exact": "USD", "include_unknown": False}},
        })
        self.assertEqual(strict["contributing_ids"]["value_observations"], ["balance-B1", "balance-B4"])
        self.assertNotIn("A4", strict["contributing_ids"]["allocations"])
        unknown_only = financial_query.query(self.projection, {"filters": {"party": {"exact": None}}})
        self.assertEqual(unknown_only["contributing_ids"]["value_observations"], ["balance-B3"])

    def test_exact_decimal_strings_and_input_projection_are_untouched(self):
        before = copy.deepcopy(self.projection)
        request = {"filters": {"position": "position-proposed"}, "group_by": ["currency"]}
        result = financial_query.query(self.projection, request)
        self.assertEqual(self.projection, before)
        self.assertEqual(financial_query.query(self.projection, request), result)
        allocation = next(row for row in result["rows"]["allocations"] if row["allocation"] == "A1")
        self.assertEqual(allocation["recorded_amount"], HUGE)
        self.assertEqual(allocation["projected_amount"], HUGE)
        self.assertEqual(result["rows"]["totals"]["allocations"][0]["amount"], HUGE)
        observation = next(
            row for row in result["rows"]["value_observations"] if row["observation"] == "balance-B1"
        )
        self.assertEqual(observation["amount"], "100.0000")
        json.dumps(result, allow_nan=False)

    def test_invalid_fields_matchers_and_dates_are_refused(self):
        cases = [
            ({"filters": {"expression": "1 + 1"}}, "invalid_field"),
            ({"group_by": ["owner"]}, "invalid_field"),
            ({"filters": {"item": {"expression": "row['item']"}}}, "invalid_filter"),
            ({"filters": {"item": {"exact": "camera", "contains": "cam"}}}, "invalid_filter"),
            ({"filters": {"date": {"from": "2090-02-30"}}}, "invalid_date_range"),
            ({"filters": {"date": {"from": "2090-05-02", "to": "2090-05-01"}}}, "invalid_date_range"),
        ]
        for request, code in cases:
            with self.subTest(code=code), self.assertRaises(financial_query.QueryError) as caught:
                financial_query.query(self.projection, request)
            self.assertEqual(caught.exception.code, code)

    def test_currency_and_position_states_stay_separate_when_grouped(self):
        result = financial_query.query(self.projection, {
            "filters": {"kind": {"exact": "asset", "include_unknown": False}},
            "group_by": ["instrument", "currency"],
        })
        allocation_groups = [group for group in result["groups"] if group["collection"] == "allocations"]
        by_key = {(group["key"]["instrument"], group["key"]["currency"]): group for group in allocation_groups}
        self.assertEqual(set(by_key), {("proposed", "USD"), ("ordered", "USD"), ("ordered", "EUR")})
        self.assertEqual(by_key[("ordered", "USD")]["row_ids"], ["A2", "A5"])
        self.assertEqual(by_key[("ordered", "EUR")]["row_ids"], ["A3"])
        self.assertTrue(all("amount" not in group for group in allocation_groups))

        total_groups = [group for group in result["groups"] if group["collection"] == "totals.allocations"]
        totals_by_key = {
            (group["key"]["instrument"], group["key"]["currency"]): group["total_rows"] for group in total_groups
        }
        self.assertEqual(totals_by_key[("proposed", "USD")][0]["amount"], HUGE)
        self.assertEqual(totals_by_key[("ordered", "USD")][0]["amount"], "25.2000")
        self.assertEqual(totals_by_key[("ordered", "EUR")][0]["amount"], "30.00")
        self.assertEqual(len(totals_by_key[("ordered", "USD")][0]["allocations"]), 2)

        transfer_keys = {
            (group["key"]["instrument"], group["key"]["currency"])
            for group in result["groups"] if group["collection"] == "transfers"
        }
        self.assertEqual(transfer_keys, {("proposed", "USD"), ("ordered", "USD"), ("ordered", "EUR")})

    def test_total_rows_require_every_original_contributor(self):
        result = financial_query.query(self.projection, {"filters": {"item": "camera"}})
        self.assertEqual(result["rows"]["totals"]["values"], [])
        self.assertEqual(
            [row["allocations"] for row in result["rows"]["totals"]["allocations"]], [["A1"]],
        )
        self.assertNotIn("100.0000", [
            row["amount"] for row in result["rows"]["totals"]["values"]
        ])
        self.assertEqual(result["contributing_ids"]["items"], ["camera"])

    def test_owner_source_event_and_inclusive_date_dimensions(self):
        owners = financial_query.query(self.projection, {
            "filters": {"recorded_owner": {"exact": "Aster", "include_unknown": False}},
        })
        self.assertEqual(owners["contributing_ids"]["items"], ["camera", "sensor"])

        sources = financial_query.query(self.projection, {
            "filters": {"source": {"contains": "balances-alt", "include_unknown": False}},
        })
        self.assertEqual(sources["contributing_ids"]["value_observations"], ["balance-B2"])

        events = financial_query.query(self.projection, {
            "filters": {
                "event_lane": {"exact": "milestone", "include_unknown": False},
                "event_kind": {"contains": "rev", "include_unknown": False},
            },
        })
        self.assertEqual(events["contributing_ids"]["events"], ["milestone-M1"])

        dated = financial_query.query(self.projection, {
            "filters": {"date": {"from": "2090-05-02", "to": "2090-05-04", "include_unknown": False}},
        })
        self.assertTrue(dated["rows"]["events"])
        self.assertTrue(all("2090-05-02" <= row["date"] <= "2090-05-04" for row in dated["rows"]["events"]))
        self.assertNotIn("balance-B3", dated["contributing_ids"]["value_observations"])
        self.assertIn("event-position-ordered", dated["contributing_ids"]["events"])

    def test_invented_research_archive_result_is_versioned_and_traceable(self):
        result = financial_query.query(self.projection, {"filters": {"item": "camera"}})
        self.assertEqual(result["schema"], "collator.financial-query/0.1")
        self.assertEqual(result["query"]["version"], "0.3.0")
        self.assertEqual(result["projection"]["request"]["scenario"], "equipment cooperative research snapshot")
        self.assertEqual(result["filters"]["item"], {"exact": "camera", "include_unknown": True})
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["counts"]["items"], 1)
        self.assertEqual(result["provenance"]["projection_input_sha256"], "c" * 64)
        provenance_ids = {row["id"] for row in result["provenance"]["inputs"]}
        self.assertIn("row-camera", provenance_ids)
        self.assertIn("balance-B1", provenance_ids)
        self.assertNotIn("row-sensor", provenance_ids)
        self.assertNotIn("balance-B4", provenance_ids)
        self.assertTrue(all("event" not in row for row in result["provenance"]["inputs"]))
        self.assertEqual(result["provenance"]["record_head"], {"changes": 10, "sha256": "b" * 64})

    def test_obligation_calculate_integration_preserves_difference_and_claim_separation(self):
        output = self.obligations_output()
        original_total = output["totals"]["obligations"][0]
        self.assertEqual(original_total["charged"], "1000.00")
        self.assertEqual(original_total["reviewed_paid"], "1200.00")
        self.assertEqual(original_total["difference"], "200.00")
        self.assertEqual(original_total["overpayment"], "200.00")
        self.assertFalse(output["rules"]["claims_in_actual_net"])

        result = financial_query.query(output)
        obligation_rows = result["rows"]["obligations"]
        self.assertEqual(result["query"]["version"], "0.3.0")
        self.assertEqual(result["projection"]["schema"], financial_obligations.SCHEMA)
        self.assertEqual(obligation_rows["totals"]["obligations"], [original_total])
        claim_totals = {row["amount_kind"]: row for row in obligation_rows["totals"]["claims"]}
        self.assertEqual(claim_totals["asserted"]["amount"], "500.00")
        self.assertIsNone(claim_totals["remaining"]["amount"])
        self.assertFalse(claim_totals["remaining"]["complete"])
        self.assertEqual(obligation_rows["coverage"]["unknown_amounts"]["claim_amounts"], 1)
        self.assertFalse(obligation_rows["rules"]["claims_in_actual_net"])
        self.assertFalse(any("net" in row for row in obligation_rows["totals"]["obligations"]))
        self.assertFalse(any("net" in row for row in obligation_rows["totals"]["claims"]))
        original_refs = {(row["dataset"], row["id"]) for row in output["provenance"]["inputs"]}
        query_refs = {(row["dataset"], row["id"]) for row in result["provenance"]["inputs"]}
        self.assertEqual(query_refs, original_refs)
        section_refs = {(row["dataset"], row["id"]) for row in obligation_rows["provenance"]["inputs"]}
        self.assertEqual(section_refs, original_refs)
        json.dumps(result, allow_nan=False)

        nested_input = copy.deepcopy(self.projection)
        nested_input["obligations"] = output
        nested = financial_query.query(nested_input)
        self.assertEqual(nested["rows"]["obligations"], obligation_rows)
        self.assertEqual(nested["projection"]["obligations"]["schema"], financial_obligations.SCHEMA)

    def test_obligation_multi_dimension_dates_and_exact_total_selection(self):
        output = self.obligations_output()
        result = financial_query.query(output, {
            "filters": {
                "party": {"contains": "Workshop"},
                "payor": "North Workshop",
                "payee": "Tool Library",
                "obligation": "term-a",
                "term": {"contains": "term-"},
                "charge": "charge-a",
                "period": "2090-01",
                "posture": "ordered",
                "basis": "ordered",
                "currency": "USD",
                "date": {"from": "2090-01-01", "to": "2090-02-28"},
            },
            "group_by": ["term", "currency"],
        })
        rows = result["rows"]["obligations"]
        self.assertEqual(result["contributing_ids"]["obligations.terms"], ["term-a"])
        self.assertEqual(result["contributing_ids"]["obligations.charges"], ["charge-a"])
        self.assertEqual(result["contributing_ids"]["obligations.applications"], ["app-pending", "app-reviewed"])
        self.assertEqual(result["contributing_ids"]["obligations.credits"], ["credit-a"])
        self.assertEqual(result["contributing_ids"]["obligations.payments"], ["payment-pending", "payment-reviewed"])
        self.assertEqual(rows["claims"], [])
        self.assertEqual(rows["totals"]["claims"], [])
        self.assertEqual(rows["totals"]["obligations"], output["totals"]["obligations"])
        self.assertEqual(rows["totals"]["charges"], output["totals"]["charges"])
        self.assertEqual(rows["totals"]["periods"], output["totals"]["periods"])
        self.assertEqual(rows["totals"]["obligations"][0]["difference"], "200.00")
        total_groups = [
            group for group in result["groups"] if group["collection"] == "obligations.totals.obligations"
        ]
        self.assertEqual(len(total_groups), 1)
        self.assertEqual(total_groups[0]["key"], {"term": "term-a", "currency": "USD"})
        self.assertEqual(total_groups[0]["total_rows"], output["totals"]["obligations"])

    def test_obligation_review_source_scenario_and_amount_kind_slices(self):
        output = self.obligations_output()
        reviewed = financial_query.query(output, {
            "filters": {"review": "reviewed"},
            "group_by": ["review", "currency"],
        })
        self.assertEqual(reviewed["contributing_ids"]["obligations.applications"], ["app-reviewed"])
        self.assertEqual(reviewed["contributing_ids"]["obligations.payments"], ["payment-reviewed"])
        for scope in ("charges", "periods", "obligations"):
            self.assertEqual(reviewed["rows"]["obligations"]["totals"][scope], [])
        application_group = next(
            group for group in reviewed["groups"] if group["collection"] == "obligations.applications"
        )
        self.assertEqual(application_group["row_ids"], ["app-reviewed"])
        self.assertEqual(application_group["key"], {"review": "reviewed", "currency": "USD"})
        self.assertNotIn("total_rows", application_group)

        sourced = financial_query.query(output, {
            "filters": {"source": {"exact": "source-payment_allocations", "include_unknown": False}},
        })
        self.assertEqual(sourced["contributing_ids"]["obligations.applications"], ["app-pending", "app-reviewed"])
        self.assertEqual(sourced["rows"]["obligations"]["payments"], [])
        for scope in ("charges", "periods", "obligations"):
            self.assertEqual(sourced["rows"]["obligations"]["totals"][scope], [])

        scenario = financial_query.query(output, {
            "filters": {"scenario": {"exact": "planning-case", "include_unknown": False}},
        })
        self.assertEqual(scenario["contributing_ids"]["obligations.applications"], ["app-pending"])
        self.assertEqual(scenario["contributing_ids"]["obligations.payments"], ["payment-pending"])
        self.assertEqual(scenario["rows"]["obligations"]["totals"]["obligations"], [])

        asserted = financial_query.query(output, {"filters": {"amount_kind": "asserted"}})
        self.assertEqual(asserted["contributing_ids"]["obligations.claim_amounts"], ["entry-asserted"])
        self.assertEqual(
            [row["entry"] for row in asserted["rows"]["obligations"]["claims"][0]["amounts"]], ["entry-asserted"],
        )
        self.assertEqual(asserted["rows"]["obligations"]["totals"]["claims"][0]["amount"], "500.00")
        self.assertEqual(asserted["rows"]["obligations"]["totals"]["obligations"][0]["difference"], "200.00")
        self.assertNotIn("500.00", [
            row["difference"] for row in asserted["rows"]["obligations"]["totals"]["obligations"]
        ])

        remaining = financial_query.query(output, {"filters": {"amount_kind": "remaining"}})
        self.assertEqual(remaining["contributing_ids"]["obligations.claim_amounts"], ["entry-unknown"])
        self.assertEqual(
            [row["entry"] for row in remaining["rows"]["obligations"]["claims"][0]["amounts"]], ["entry-unknown"],
        )
        self.assertIsNone(remaining["rows"]["obligations"]["totals"]["claims"][0]["amount"])
        self.assertFalse(remaining["rows"]["obligations"]["totals"]["claims"][0]["complete"])
        self.assertEqual(remaining["rows"]["obligations"]["totals"]["obligations"][0]["difference"], "200.00")

    def test_series_integration_marker_selection_and_event_dimensions(self):
        output = self.series_output()
        self.assertEqual([row["milestone"] for row in output["markers"]], ["separation-a"])
        self.assertEqual(output["markers"][0]["milestone_kind"], "separation")
        result = financial_query.query(output)
        rows = result["rows"]["series"]
        self.assertEqual(result["query"]["version"], "0.3.0")
        self.assertEqual(result["projection"]["schema"], financial_series.SCHEMA)
        self.assertEqual(rows["points"], output["points"])
        self.assertEqual(rows["markers"], output["markers"])
        self.assertEqual(rows["events"], output["events"])
        self.assertEqual(rows["issues"], output["issues"])
        self.assertEqual(rows["coverage"], output["coverage"])
        self.assertEqual(rows["rules"], output["rules"])
        third = rows["points"][2]
        self.assertTrue(third["complete"])
        self.assertEqual(third["state"], "complete")
        self.assertFalse(rows["points"][0]["complete"])
        self.assertEqual(rows["points"][0]["state"], "partial")
        camera = next(row for row in third["items"] if row["item"] == "camera")
        self.assertEqual(camera["value"]["amount"], "100.0000")
        self.assertEqual(camera["stable_owner"], "Aster Stable")
        self.assertEqual(camera["observed_owner"], "Aster Current")
        original_refs = {(row["dataset"], row["id"]) for row in output["provenance"]["inputs"]}
        self.assertEqual({(row["dataset"], row["id"]) for row in result["provenance"]["inputs"]}, original_refs)
        self.assertEqual({(row["dataset"], row["id"]) for row in rows["provenance"]["inputs"]}, original_refs)
        json.dumps(result, allow_nan=False)

        nested_input = copy.deepcopy(self.projection)
        nested_input["series"] = output
        nested = financial_query.query(nested_input)
        self.assertEqual(nested["rows"]["series"], rows)
        self.assertEqual(nested["projection"]["series"]["schema"], financial_series.SCHEMA)

        selected = financial_query.query(output, {
            "filters": {"marker_kind": {"exact": "separation", "include_unknown": False}},
        })
        self.assertEqual([row["date"] for row in selected["rows"]["series"]["points"]], ["2090-01-02"])
        self.assertEqual([row["milestone"] for row in selected["rows"]["series"]["markers"]], ["separation-a"])
        self.assertTrue(selected["rows"]["series"]["markers"][0]["selected"])
        self.assertEqual(
            selected["rows"]["series"]["points"][0]["marker_ids"], [output["markers"][0]["id"]],
        )
        self.assertFalse(any(row["milestone"] == "inspection-a" for row in selected["rows"]["series"]["markers"]))

        positioned = financial_query.query(output, {
            "filters": {
                "event_kind": {"exact": "ordered", "include_unknown": False},
                "position": {"exact": "position-ordered", "include_unknown": False},
            },
        })
        self.assertEqual([row["date"] for row in positioned["rows"]["series"]["points"]], ["2090-01-03"])
        self.assertEqual([row["position"] for row in positioned["rows"]["series"]["events"]], ["position-ordered"])
        self.assertEqual(positioned["rows"]["series"]["events"][0]["position_kind"], "ordered")

    def test_series_zoom_and_calendar_grouping_preserve_measures(self):
        output = self.series_output()
        zoom = financial_query.query(output, {
            "filters": {
                "date": {"from": "2090-01-02", "to": "2090-01-03", "include_unknown": False},
                "interval": "day", "currency": "USD",
            },
            "group_by": ["month"],
        })
        rows = zoom["rows"]["series"]
        self.assertEqual([row["date"] for row in rows["points"]], ["2090-01-02", "2090-01-03"])
        self.assertEqual([row["id"] for row in rows["flows"]], ["transactions_rows/N2", "transactions_rows/N4", "transactions_rows/N3"])
        self.assertEqual([row["milestone"] for row in rows["markers"]], ["separation-a"])
        self.assertEqual(len(rows["events"]), 3)
        self.assertEqual(rows["points"][1]["totals"]["assets"]["amount"], "150.0000")
        self.assertEqual(rows["points"][1]["totals"]["spending"]["signed_amount"], "-2.50")
        point_groups = [group for group in zoom["groups"] if group["collection"] == "series.points"]
        self.assertEqual(len(point_groups), 1)
        self.assertEqual(point_groups[0]["key"], {"month": "2090-01"})
        self.assertEqual(point_groups[0]["row_ids"], ["2090-01-02", "2090-01-03"])
        self.assertNotIn("amount", point_groups[0])

        for dimension, expected in (("day", 3), ("month", 1), ("year", 1)):
            with self.subTest(dimension=dimension):
                grouped = financial_query.query(output, {"group_by": [dimension]})
                point_groups = [group for group in grouped["groups"] if group["collection"] == "series.points"]
                self.assertEqual(len(point_groups), expected)
                self.assertTrue(all("amount" not in group for group in grouped["groups"]))
                self.assertTrue(all("total_rows" not in group for group in grouped["groups"]))
                self.assertEqual(grouped["rows"]["series"]["points"], output["points"])

    def test_series_current_stable_parties_and_contributor_safe_measures(self):
        output = self.series_output()
        current_aster = financial_query.query(output, {
            "filters": {"current_owner": {"exact": "Aster Current", "include_unknown": False}},
        })
        third = current_aster["rows"]["series"]["points"][2]
        self.assertEqual([row["party"] for row in third["parties"]], ["Aster Current"])
        self.assertEqual(third["stable_parties"], [])
        self.assertEqual(third["parties"][0]["assets"]["amount"], "100.0000")
        self.assertEqual(third["parties"][0]["net"]["amount"], "100.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["camera"])
        self.assertEqual([row["transaction"] for row in third["flows"]], ["income-b"])

        current_birch = financial_query.query(output, {
            "filters": {"current_owner": {"exact": "Birch Current", "include_unknown": False}},
        })
        third = current_birch["rows"]["series"]["points"][2]
        self.assertEqual([row["party"] for row in third["parties"]], ["Birch Current"])
        self.assertEqual(third["parties"][0]["assets"]["amount"], "50.0000")
        self.assertEqual(third["parties"][0]["debts"]["amount"], "25.0000")
        self.assertEqual(third["parties"][0]["net"]["amount"], "25.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["loan", "sensor"])
        self.assertEqual([row["transaction"] for row in third["flows"]], ["expense-b"])

        stable_aster = financial_query.query(output, {
            "filters": {"stable_owner": {"exact": "Aster Stable", "include_unknown": False}},
        })
        third = stable_aster["rows"]["series"]["points"][2]
        self.assertEqual(third["parties"], [])
        self.assertEqual([row["party"] for row in third["stable_parties"]], ["Aster Stable"])
        self.assertEqual(third["stable_parties"][0]["assets"]["amount"], "150.0000")
        self.assertEqual(third["stable_parties"][0]["net"]["amount"], "150.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["camera", "sensor"])
        self.assertEqual(third["flows"], [])
        stable_class = next(
            row for row in third["stable_party_classifications"] if row["party"] == "Aster Stable"
        )
        self.assertEqual(stable_class["assets"]["amount"], "150.0000")

        camera = financial_query.query(output, {"filters": {"item": "camera"}})
        measures = camera["rows"]["series"]["measures"]
        self.assertFalse([row for row in measures if row["scope"] == "overall" and row["measure"] == "assets"])
        self.assertFalse([
            row for row in measures
            if row["scope"] == "stable_party" and row["measure"] == "assets" and row["items"]
        ])
        party_assets = [
            row for row in measures if row["scope"] == "party" and row["measure"] == "assets" and row["items"]
        ]
        self.assertEqual(len(party_assets), 3)
        self.assertTrue(all(row["party"] == "Aster Current" for row in party_assets))
        self.assertTrue(all(row["amount"] == "100.0000" for row in party_assets))
        self.assertEqual(
            {row["item"] for row in camera["rows"]["series"]["item_values"]}, {"camera"},
        )

        assets = financial_query.query(output, {
            "filters": {"kind": {"exact": "asset", "include_unknown": False}},
        })
        third = assets["rows"]["series"]["points"][2]
        self.assertEqual(third["totals"]["assets"]["amount"], "150.0000")
        self.assertEqual(set(third["totals"]), {"assets"})
        self.assertEqual([row["item"] for row in third["items"]], ["camera", "sensor"])
        self.assertEqual(third["flows"], [])

        debts = financial_query.query(output, {
            "filters": {"kind": {"exact": "debt", "include_unknown": False}},
        })
        self.assertEqual(debts["rows"]["series"]["points"][0]["totals"]["debts"]["state"], "unknown")
        self.assertIsNone(debts["rows"]["series"]["points"][0]["totals"]["debts"]["amount"])
        self.assertEqual(debts["rows"]["series"]["points"][2]["totals"]["debts"]["amount"], "25.0000")

        expenses = financial_query.query(output, {
            "filters": {"flow_kind": {"exact": "expense", "include_unknown": False}},
        })
        self.assertEqual(
            [row["date"] for row in expenses["rows"]["series"]["points"]], ["2090-01-02", "2090-01-03"],
        )
        self.assertEqual(
            [row["signed_amount"] for row in expenses["rows"]["series"]["flows"]], ["-200.00", "-2.50"],
        )
        overall_spending = [
            row for row in expenses["rows"]["series"]["measures"]
            if row["scope"] == "overall" and row["transactions"]
        ]
        self.assertEqual([row["measure"] for row in overall_spending], ["spending", "spending"])
        self.assertEqual([row["amount"] for row in overall_spending], ["200.00", "2.50"])

    def test_series_source_classification_posture_and_party_slices(self):
        output = self.series_output()
        classified = financial_query.query(output, {
            "filters": {"classification": "operating", "posture": "reviewed", "component": "whole"},
        })
        third = classified["rows"]["series"]["points"][2]
        self.assertEqual([row["classification"] for row in third["classifications"]], ["operating"])
        self.assertEqual(third["classifications"][0]["assets"]["amount"], "150.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["camera", "sensor"])
        self.assertNotIn("debts", third["totals"])
        self.assertNotIn("net", third["totals"])
        self.assertEqual(third["totals"]["assets"]["amount"], "150.0000")
        self.assertEqual(classified["rows"]["series"]["markers"], [])

        party = financial_query.query(output, {
            "filters": {"party": {"exact": "Birch Current", "include_unknown": False}},
        })
        third = party["rows"]["series"]["points"][2]
        self.assertEqual([row["party"] for row in third["parties"]], ["Birch Current"])
        self.assertEqual(third["stable_parties"], [])
        self.assertEqual([row["item"] for row in third["items"]], ["loan", "sensor"])
        self.assertEqual(
            {row["party"] for row in party["rows"]["series"]["events"]}, {"Birch Current"},
        )

        flow_source = output["points"][0]["flows"][0]["origin"]["source"]
        sourced = financial_query.query(output, {
            "filters": {"source": {"exact": flow_source, "include_unknown": False}},
        })
        rows = sourced["rows"]["series"]
        self.assertEqual(len(rows["flows"]), 4)
        self.assertEqual(rows["item_values"], [])
        self.assertEqual(rows["markers"], [])
        self.assertEqual(rows["events"], [])
        self.assertTrue(rows["measures"])
        self.assertTrue(all(row["transactions"] for row in rows["measures"]))
        self.assertTrue(all(
            origin.get("source") == flow_source for origin in sourced["provenance"]["inputs"]
        ))

    def test_series_unknown_state_and_provenance_survive(self):
        output = self.series_output(unknown=True)
        result = financial_query.query(output, {
            "filters": {"date": {"from": "2090-01-02", "to": "2090-01-02", "include_unknown": False}},
        })
        rows = result["rows"]["series"]
        self.assertEqual(rows["points"][0]["state"], "unknown")
        self.assertFalse(rows["points"][0]["complete"])
        self.assertEqual(rows["item_values"][0]["value"]["state"], "unknown")
        self.assertIsNone(rows["item_values"][0]["value"]["amount"])
        assets = next(row for row in rows["measures"] if row["scope"] == "overall" and row["measure"] == "assets")
        self.assertEqual(assets["state"], "unknown")
        self.assertIsNone(assets["amount"])
        self.assertIsNone(assets["known_amount"])
        self.assertEqual(rows["coverage"], output["coverage"])
        self.assertEqual(rows["points"][0]["interval"], output["points"][0]["interval"])
        original_refs = {(row["dataset"], row["id"]) for row in output["provenance"]["inputs"]}
        self.assertEqual({(row["dataset"], row["id"]) for row in result["provenance"]["inputs"]}, original_refs)

    def test_direct_financial_chronology_integration(self):
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "workspace", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")
            tables = [
                (
                    "financial-chronology",
                    "items",
                    ["id", "item", "kind", "title", "owner", "note"],
                    [
                        ["I1", "camera", "asset", "Camera", "Aster", ""],
                        ["I2", "sensor", "asset", "Sensor", "Aster", ""],
                    ],
                ),
                (
                    "accounting",
                    "balances",
                    ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                    [
                        ["B1", "2090-05-01", "camera", "USD", "10.0000", "asset", "Aster", "", ""],
                        ["B2", "2090-05-01", "sensor", "USD", "20.0000", "asset", "Aster", "", ""],
                    ],
                ),
            ]
            for package, dataset, headings, rows in tables:
                path = root / (dataset + ".csv")
                with path.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(headings)
                    writer.writerows(rows)
                package_tables.import_table(
                    ws, package, dataset, path, table=dataset + "_rows", why="invented query integration",
                )
            projection = financial_chronology.project(ws, {
                "as_of": "2090-06-30",
                "currency": "USD",
                "selected": {"values": [], "classifications": [], "milestones": []},
            })
            result = financial_query.query(projection, {
                "filters": {
                    "party": {"exact": "Aster", "include_unknown": False},
                    "kind": "asset",
                    "currency": "USD",
                    "date": {"from": "2090-05-01", "to": "2090-05-01"},
                },
                "group_by": ["kind", "currency"],
            })
            self.assertEqual(result["contributing_ids"]["items"], ["camera", "sensor"])
            self.assertEqual(result["rows"]["totals"]["values"][0]["amount"], "30.0000")
            self.assertEqual(result["rows"]["totals"]["net"][0]["amount"], "30.0000")
            self.assertEqual(result["counts"]["groups"], 5)
            self.assertEqual(result["provenance"]["projection_input_sha256"], projection["provenance"]["input_sha256"])

    def test_obligation_source_filter_suppresses_totals_and_excluded_payment_provenance(self):
        terms = [obligation_input("obligation_terms", "term", "term-a", {
            "instrument": "instrument-shared", "version": "1", "kind": "equipment support",
            "payor": "North Workshop", "payee": "Tool Library", "start": "2090-01-01",
            "end": "2090-12-31", "amount": "1000.00", "currency": "USD",
            "frequency": "monthly", "posture": "ordered", "note": "invented term",
        }, source="src-order")]
        charges = [obligation_input("charges", "charge", "charge-a", {
            "term": "term-a", "period": "2090-01", "due": "2090-01-31",
            "amount": "1000.00", "currency": "USD", "basis": "ordered", "note": "invented charge",
        }, source="src-order")]
        applications = [obligation_input("payment_allocations", "allocation", "app-a", {
            "payment": "pay-a", "charge": "charge-a", "amount": "1000.00", "currency": "USD",
            "reviewer": "Reviewer A", "review": "reviewed", "note": "invented app",
        }, source="src-order")]
        payments = [obligation_input("payments", "transaction_id", "pay-a", {
            "date": "2090-02-01", "account": "Operating account", "currency": "USD", "amount": "-1000.00",
            "owner": "North Workshop", "kind": "expense", "description": "invented payment",
        }, source="src-bank")]
        coverage = {name: True for name in (*financial_obligations.DATASETS, "payments")}
        output = financial_obligations.calculate(
            obligation_terms=terms, charges=charges, payment_allocations=applications,
            payments=payments, coverage=coverage,
        )
        filtered = financial_query.query(output, {
            "filters": {"source": {"exact": "src-order", "include_unknown": False}},
        })
        self.assertEqual(filtered["rows"]["obligations"]["payments"], [])
        for scope in ("charges", "periods", "obligations"):
            self.assertEqual(filtered["rows"]["obligations"]["totals"][scope], [], scope)
        self.assertEqual(filtered["contributing_ids"]["obligations.applications"], ["app-a"])
        self.assertIsNone(filtered["rows"]["obligations"]["applications"][0]["payment_origin"])
        self.assertEqual([row["id"] for row in filtered["provenance"]["sources"]], ["src-order"])
        self.assertTrue(all(origin.get("source") == "src-order" for origin in filtered["provenance"]["inputs"]))
        self.assertTrue(all(
            origin.get("source") == "src-order"
            for origin in filtered["rows"]["obligations"]["provenance"]["inputs"]
        ))

        # Excluding only the obligation_terms source also suppresses totals.
        terms_other = [obligation_input("obligation_terms", "term", "term-a", {
            "instrument": "instrument-shared", "version": "1", "kind": "equipment support",
            "payor": "North Workshop", "payee": "Tool Library", "start": "2090-01-01",
            "end": "2090-12-31", "amount": "1000.00", "currency": "USD",
            "frequency": "monthly", "posture": "ordered", "note": "invented term",
        }, source="src-terms")]
        payments_same = [obligation_input("payments", "transaction_id", "pay-a", {
            "date": "2090-02-01", "account": "Operating account", "currency": "USD", "amount": "-1000.00",
            "owner": "North Workshop", "kind": "expense", "description": "invented payment",
        }, source="src-order")]
        output_other = financial_obligations.calculate(
            obligation_terms=terms_other, charges=charges, payment_allocations=applications,
            payments=payments_same, coverage=coverage,
        )
        filtered_other = financial_query.query(output_other, {
            "filters": {"source": {"exact": "src-order", "include_unknown": False}},
        })
        self.assertEqual(filtered_other["rows"]["obligations"]["terms"], [])
        for scope in ("charges", "periods", "obligations"):
            self.assertEqual(filtered_other["rows"]["obligations"]["totals"][scope], [], scope)
        self.assertEqual([row["id"] for row in filtered_other["provenance"]["sources"]], ["src-order"])

    def test_series_strict_measure_filter_retains_stock_measures_and_excludes_other_kinds(self):
        output = self.series_output()
        assets_strict = financial_query.query(output, {
            "filters": {"measure": {"exact": "assets", "include_unknown": False}},
        })
        third = assets_strict["rows"]["series"]["points"][2]
        self.assertEqual(set(third["totals"]), {"assets"})
        self.assertEqual(third["totals"]["assets"]["amount"], "150.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["camera", "sensor"])

        assets_default = financial_query.query(output, {"filters": {"measure": "assets"}})
        self.assertEqual(
            {row["item"] for row in assets_default["rows"]["series"]["item_values"]},
            {"camera", "sensor"},
        )

        debts_strict = financial_query.query(output, {
            "filters": {"measure": {"exact": "debts", "include_unknown": False}},
        })
        third = debts_strict["rows"]["series"]["points"][2]
        self.assertEqual(set(third["totals"]), {"debts"})
        self.assertEqual(third["totals"]["debts"]["amount"], "25.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["loan"])

        net_strict = financial_query.query(output, {
            "filters": {"measure": {"exact": "net", "include_unknown": False}},
        })
        third = net_strict["rows"]["series"]["points"][2]
        self.assertEqual(set(third["totals"]), {"net"})
        self.assertEqual(third["totals"]["net"]["amount"], "125.0000")
        self.assertEqual([row["item"] for row in third["items"]], ["camera", "loan", "sensor"])

    def test_chronology_and_obligation_calendar_dimensions_posture_marker_kind_and_totals_net(self):
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "workspace", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")

            def take(package, dataset, headings, rows):
                path = root / (dataset + ".csv")
                with path.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(headings)
                    writer.writerows(rows)
                package_tables.import_table(
                    ws, package, dataset, path, table=dataset + "_rows", why="invented chronology query fixture",
                )

            take("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"], [
                ["I1", "camera", "asset", "Camera", "Aster Stable", ""],
                ["I2", "loan", "debt", "Loan", "Birch Stable", ""],
            ])
            take("accounting", "balances",
                 ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"], [
                     ["B1", "2085-05-01", "camera", "USD", "50.00", "asset", "Aster Current", "", "earlier"],
                     ["B2", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster Current", "", "current"],
                     ["B3", "2090-05-01", "loan", "USD", "25.00", "liability", "Aster Current", "", "current debt"],
                 ])
            take("financial-chronology", "classifications",
                 ["id", "decision", "item", "component", "classification", "posture", "asserted_by", "date",
                  "reason", "reviewer", "review"], [
                     ["C1", "class-cam", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-01", "", "R", "checked"],
                 ])
            take("financial-chronology", "milestones",
                 ["id", "milestone", "date", "kind", "asserted_by", "posture", "note"], [
                     ["M1", "sep-1", "2090-05-02", "separation", "Reviewer", "agreed", ""],
                 ])
            projection = financial_chronology.project(ws, {
                "as_of": "2090-06-30", "currency": "USD",
                "selected": {"values": [], "classifications": ["class-cam"], "milestones": ["sep-1"]},
            })

        year_default = financial_query.query(projection, {"filters": {"year": "2090"}})
        self.assertEqual(
            [row["date"] for row in year_default["rows"]["value_observations"]],
            ["2090-05-01", "2090-05-01"],
        )
        year_strict = financial_query.query(projection, {
            "filters": {"year": {"exact": "2090", "include_unknown": False}},
        })
        self.assertEqual(len(year_strict["rows"]["value_observations"]), 2)
        self.assertTrue(year_strict["rows"]["events"])

        grouped = financial_query.query(projection, {"group_by": ["month"]})
        obs_months = {
            group["key"]["month"] for group in grouped["groups"] if group["collection"] == "value_observations"
        }
        self.assertEqual(obs_months, {"2085-05", "2090-05"})

        posture = financial_query.query(projection, {
            "filters": {"posture": {"exact": "reviewed", "include_unknown": False}},
        })
        self.assertEqual(posture["contributing_ids"]["classifications"], ["class-cam"])
        self.assertTrue(any(row["event"] == "classification" for row in posture["rows"]["events"]))

        marker = financial_query.query(projection, {
            "filters": {"marker_kind": {"exact": "separation", "include_unknown": False}},
        })
        self.assertEqual(marker["contributing_ids"]["events"], ["milestones_rows/M1"])

        stable = financial_query.query(projection, {
            "filters": {"stable_owner": {"exact": "Aster Stable", "include_unknown": False}},
        })
        self.assertEqual(stable["contributing_ids"]["items"], ["camera"])

        current = financial_query.query(projection, {
            "filters": {"current_owner": {"exact": "Aster Current", "include_unknown": False}},
        })
        self.assertEqual(current["contributing_ids"]["items"], ["camera", "loan"])

        full = financial_query.query(projection)
        self.assertEqual(full["rows"]["totals"]["net"], projection["totals"]["net"])
        self.assertEqual(len(full["rows"]["totals"]["net"]), 2)

        # Obligations strict calendar month filter.
        obligations = self.obligations_output()
        jan = financial_query.query(obligations, {
            "filters": {"month": {"exact": "2090-01", "include_unknown": False}},
        })
        self.assertEqual(jan["contributing_ids"]["obligations.charges"], ["charge-a"])
        self.assertEqual(jan["contributing_ids"]["obligations.terms"], ["term-a"])

    def test_multi_origin_claim_filtering_and_scalar_total_group_keys(self):
        output = self.obligations_output()
        claim = copy.deepcopy(output["claims"][0])
        claim["origins"] = [
            {**claim["origin"], "source": "src-1"},
            {**claim["origin"], "id": "claims/claim-a-dup", "source": "src-2"},
        ]
        claim["origin"] = {**claim["origin"], "source": "src-1"}
        claim["amounts"][0]["origin"] = {**claim["amounts"][0]["origin"], "source": "src-3"}
        modified = copy.deepcopy(output)
        modified["claims"] = [claim]
        exact = financial_query.query(modified, {
            "filters": {"source": {"exact": "src-1", "include_unknown": False}},
        })
        self.assertEqual(exact["contributing_ids"]["obligations.claims"], ["claim-a"])
        contains = financial_query.query(modified, {
            "filters": {"source": {"contains": "rc-2", "include_unknown": False}},
        })
        self.assertEqual(contains["contributing_ids"]["obligations.claims"], ["claim-a"])

        grouped = financial_query.query(self.projection, {"group_by": ["recorded_owner"]})
        item_keys = {
            group["key"]["recorded_owner"] for group in grouped["groups"] if group["collection"] == "items"
        }
        total_keys = {
            group["key"]["recorded_owner"] for group in grouped["groups"] if group["collection"] == "totals.values"
        }
        self.assertEqual(item_keys, {"Aster", "Birch"})
        self.assertEqual(total_keys, {"Aster", "Birch"})

    def test_filtered_points_handles_missing_id_and_date_keys(self):
        output = copy.deepcopy(self.series_output())
        output["points"][0].pop("date", None)
        output["markers"][0].pop("id", None)
        output["events"][0].pop("id", None)
        result = financial_query.query(output)
        self.assertEqual(len(result["rows"]["series"]["points"]), 3)
        self.assertEqual(result["rows"]["series"]["points"][0]["marker_ids"], [])
        self.assertNotIn(None, result["rows"]["series"]["points"][2]["event_ids"])


if __name__ == "__main__":
    unittest.main()
