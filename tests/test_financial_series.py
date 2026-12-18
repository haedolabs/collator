"""Exact financial time series over invented generic and divorce records."""
import csv
from contextlib import contextmanager
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, financial_series, owned, package_reports, package_tables, packages, records, sources, workspace
from _helpers import TempCache


class FinancialSeriesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.root = Path(self.directory.name)
        self.ws = workspace.init(self.root / "workspace", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.tables = {}

    def take(self, package, dataset, headings, rows):
        path = self.root / (dataset + ".csv")
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(headings)
            writer.writerows(rows)
        result = package_tables.import_table(
            self.ws, package, dataset, path, table=dataset + "_rows", why="invented series fixture",
        )
        self.tables[(package, dataset)] = result["table"]
        return result

    def items(self, rows):
        return self.take(
            "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"], rows,
        )

    def balances(self, rows):
        return self.take(
            "accounting", "balances",
            ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"], rows,
        )

    def transactions(self, rows):
        return self.take(
            "accounting", "transactions",
            ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
             "category", "kind", "owner", "affidavit_line", "transaction_id"], rows,
        )

    def classifications(self, rows):
        return self.take(
            "financial-chronology", "classifications",
            ["id", "decision", "item", "component", "classification", "posture", "asserted_by", "date",
             "reason", "reviewer", "review"], rows,
        )

    def milestones(self, rows):
        return self.take(
            "financial-chronology", "milestones",
            ["id", "milestone", "date", "kind", "asserted_by", "posture", "note"], rows,
        )

    def positions(self, rows):
        return self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note", "effective"], rows,
        )

    def transfers(self, rows):
        return self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "note"], rows,
        )

    def rowid(self, package, dataset, key):
        return self.tables[(package, dataset)] + "/" + key

    def request(self, *, start="2090-01-01", end="2090-01-03", interval="day", currency="USD",
                classes=(), milestones=(), values=(), **extra):
        return {
            "start": start, "end": end, "currency": currency, "interval": interval,
            "selected": {"values": list(values), "classifications": list(classes), "milestones": list(milestones)},
            **extra,
        }

    def series(self, **kwargs):
        return financial_series.series(self.ws, self.request(**kwargs))

    def point(self, result, day):
        return next(point for point in result["points"] if point["date"] == day)

    def party(self, point, party, stable=False):
        rows = point["stable_parties" if stable else "parties"]
        return next(row for row in rows if row["party"] == party)

    def classification(self, point, value):
        return next(row for row in point["classifications"] if row["classification"] == value)

    def test_exact_daily_series_flow_kinds_provenance_and_one_reading(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Original owner", "stable inventory owner"],
            ["I2", "loan", "debt", "Equipment loan", "Original owner", ""],
        ])
        self.balances([
            ["B1", "2089-12-31", "camera", "USD", "90.00", "asset", "Original owner", "", "earlier"],
            ["B2", "2090-01-01", "camera", "USD", "100.00", "asset", "Current owner", "", "selected"],
            ["B3", "2090-01-02", "loan", "USD", "40.00", "liability", "Current owner", "", "selected"],
        ])
        self.transactions([
            ["N1", "2090-01-01", "operating", "USD", "6000", "", "", "Employer", "income", "Pay", "income", "Current owner", "", "income-1"],
            ["N2", "2090-01-01", "operating", "USD", "-1200", "", "", "Supplier", "expense", "Parts", "expense", "Current owner", "", "expense-1"],
            ["N3", "2090-01-02", "operating", "USD", "-2.50", "", "2.50", "Supplier", "directional expense", "Parts", "expense", "Current owner", "", "expense-2"],
            ["N4", "2090-01-02", "operating", "USD", "-999", "", "", "Other", "explicitly not spending", "Support", "support", "Current owner", "", "support-1"],
            ["N5", "2090-01-03", "operating", "USD", "-500", "", "", "Unknown", "sign alone is not a kind", "", "", "Current owner", "", "unknown-kind"],
            ["N6", "2090-01-03", "operating", "USD", "0.02", "", "", "Refund", "exact income", "Pay", "INCOME", "Current owner", "", "income-2"],
            ["N7", "2090-01-01", "operating", "EUR", "999", "", "", "Employer", "separate currency", "Pay", "income", "Current owner", "", "income-eur"],
        ])
        before = self.ws.records_log.read_bytes()
        real_reading = self.ws.reading
        reads = []

        @contextmanager
        def counted_reading():
            reads.append(1)
            with real_reading():
                yield

        self.ws.reading = counted_reading
        result = self.series(scenario="invented exact series")
        self.assertEqual(len(reads), 1)
        self.assertEqual(self.series(scenario="invented exact series"), result)
        self.assertEqual(len(reads), 2)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["schema"], "factualfilings.finance-series/0.1")
        self.assertEqual(result["calculator"], {"id": "financial-series", "version": "0.3.0"})
        self.assertEqual(result["request"]["scenario"], "invented exact series")
        self.assertEqual([point["date"] for point in result["points"]], ["2090-01-01", "2090-01-02", "2090-01-03"])

        first = self.point(result, "2090-01-01")
        current = self.party(first, "Current owner")
        self.assertEqual(current["assets"]["amount"], "100.00")
        self.assertEqual(current["debts"]["state"], "no_contributors")
        self.assertIsNone(current["debts"]["amount"])
        self.assertEqual(current["net"]["amount"], "100.00")
        self.assertEqual(current["income"]["amount"], "6000")
        self.assertEqual(current["spending"]["amount"], "1200")
        self.assertEqual(current["spending"]["signed_amount"], "-1200")
        self.assertEqual(current["income"]["transaction_ids"], ["income-1"])
        self.assertNotIn("income-eur", _canonical(result["points"]))

        second = self.point(result, "2090-01-02")
        current = self.party(second, "Current owner")
        self.assertEqual(
            (current["assets"]["amount"], current["debts"]["amount"], current["net"]["amount"]),
            ("100.00", "40.00", "60.00"),
        )
        self.assertEqual(current["spending"]["amount"], "2.50")
        self.assertEqual(current["spending"]["signed_amount"], "-2.50")
        self.assertNotIn("support-1", _canonical(result["points"]))

        third = self.point(result, "2090-01-03")
        current = self.party(third, "Current owner")
        self.assertEqual(current["income"]["known_amount"], "0.02")
        self.assertIsNone(current["income"]["amount"])
        self.assertFalse(current["income"]["complete"])
        self.assertFalse(current["income"]["coverage_complete"])
        self.assertEqual(current["income"]["state"], "unknown_coverage")
        self.assertEqual(current["spending"]["state"], "unknown_coverage")
        self.assertIsNone(current["spending"]["known_amount"])
        self.assertIsNone(current["spending"]["amount"])
        self.assertNotIn("unknown-kind", _canonical(result["points"]))
        self.assertIn("invalid_transaction", {issue["code"] for issue in result["issues"]})
        self.assertIn("currency_separated", {issue["code"] for issue in result["issues"]})
        self.assertEqual(first["items"][0]["stable_owner"], "Original owner")
        self.assertEqual(first["items"][0]["observed_owner"], "Current owner")
        self.assertTrue(all(len(source["sha256"]) == 64 for source in result["provenance"]["sources"]))
        self.assertEqual(len(result["provenance"]["input_sha256"]), 64)

    def test_day_month_and_year_interval_boundaries_are_inclusive_and_clipped(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "10", "asset", "Aster", "", ""]])
        self.transactions([
            ["N1", "2090-01-30", "operating", "USD", "0.50", "", "", "", "before clipped start", "", "income", "Aster", "", "n1"],
            ["N2", "2090-01-31", "operating", "USD", "1", "", "", "", "start", "", "income", "Aster", "", "n2"],
            ["N3", "2090-02-01", "operating", "USD", "2", "", "", "", "February start", "", "income", "Aster", "", "n3"],
            ["N4", "2090-02-28", "operating", "USD", "4", "", "", "", "February end", "", "income", "Aster", "", "n4"],
            ["N5", "2090-03-01", "operating", "USD", "8", "", "", "", "end", "", "income", "Aster", "", "n5"],
            ["N6", "2090-03-02", "operating", "USD", "16", "", "", "", "within later year", "", "income", "Aster", "", "n6"],
        ])
        daily = self.series(start="2090-01-31", end="2090-02-01", interval="day")
        self.assertEqual([point["date"] for point in daily["points"]], ["2090-01-31", "2090-02-01"])
        self.assertEqual([point["totals"]["income"]["amount"] for point in daily["points"]], ["1", "2"])
        self.assertTrue(all(point["interval"]["complete_period"] for point in daily["points"]))

        monthly = self.series(start="2090-01-31", end="2090-03-01", interval="month")
        self.assertEqual([point["date"] for point in monthly["points"]], ["2090-01-31", "2090-02-28", "2090-03-01"])
        self.assertEqual([point["totals"]["income"]["amount"] for point in monthly["points"]], ["1", "6", "8"])
        self.assertEqual(
            [point["interval"] for point in monthly["points"]],
            [
                {"start": "2090-01-31", "end": "2090-01-31", "period_start": "2090-01-01", "period_end": "2090-01-31", "complete_period": False},
                {"start": "2090-02-01", "end": "2090-02-28", "period_start": "2090-02-01", "period_end": "2090-02-28", "complete_period": True},
                {"start": "2090-03-01", "end": "2090-03-01", "period_start": "2090-03-01", "period_end": "2090-03-31", "complete_period": False},
            ],
        )

        yearly = self.series(start="2090-01-01", end="2091-01-01", interval="year")
        self.assertEqual([point["date"] for point in yearly["points"]], ["2090-12-31", "2091-01-01"])
        self.assertEqual(yearly["points"][0]["totals"]["income"]["amount"], "31.50")
        self.assertIsNone(yearly["points"][1]["totals"]["income"]["amount"])

        span, = self.series(start="2090-01-31", end="2090-03-01", interval="range")["points"]
        self.assertEqual(span["interval"], {
            "start": "2090-01-31", "end": "2090-03-01", "period_start": "2090-01-31", "period_end": "2090-03-01",
            "complete_period": True,
        })
        self.assertEqual(span["date"], "2090-03-01")
        self.assertEqual(span["totals"]["income"]["amount"], "15")
        self.assertEqual(span["totals"]["income"]["transaction_ids"], ["n2", "n3", "n4", "n5"])
        self.assertEqual(span["items"][0]["value"]["date"], "2090-01-01")

    def test_directional_postings_agree_with_accounting_and_preserve_conflicts(self):
        def posting(key, day, amount, credit, debit, kind):
            return [key, "2090-01-" + day, "operating", "USD", amount, credit, debit, "Workshop", "", "",
                    kind, "Aster", "", key]

        self.transactions([
            posting("deposit", "01", "", "100.00", "0", "income"),
            posting("purchase", "01", "-12.34001", "0.00", "12.34001", "expense"),
            posting("zero", "01", "0", "0.00", "0.00", "income"),
            posting("two-sides", "02", "", "4", "3", "income"),
            posting("disagrees", "02", "-1", "1", "0", "income"),
            posting("negative-debit", "02", "", "", "-5", "expense"),
            posting("invalid-credit", "02", "-1", "unreadable", "1", "expense"),
        ])
        result = self.series(end="2090-01-02")
        first, second = result["points"]
        self.assertEqual((first["totals"]["income"]["amount"], first["totals"]["spending"]["amount"]), ("100.00", "12.34001"))
        self.assertTrue(first["totals"]["income"]["complete"])
        accounting = package_reports.query(self.ws, "accounting", "transactions", "monthly", ledger_only=True)
        group, = accounting["groups"]
        self.assertEqual((group["count"], group["net"]), (3, "87.65999"))
        self.assertEqual(len(accounting["issues"]), 4)
        self.assertEqual(second["totals"]["income"]["unknown_count"], 2)
        self.assertEqual(second["totals"]["spending"]["unknown_count"], 2)
        self.assertTrue(all(flow["signed_amount"] is None for flow in second["flows"]))

    def test_missing_unreadable_other_currency_and_no_flows_are_not_zero(self):
        self.items([
            ["I1", "zero", "asset", "Zero", "Aster", ""],
            ["I2", "missing", "asset", "Missing", "Aster", ""],
            ["I3", "unknown", "asset", "Unknown", "Aster", ""],
            ["I4", "foreign", "asset", "Foreign", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-01-01", "zero", "USD", "0.00", "asset", "Aster", "", ""],
            ["B2", "2090-01-01", "unknown", "USD", "7.00", "asset", "Aster", "", "earlier valid value"],
            ["B3", "2090-01-02", "unknown", "USD", "not a number", "asset", "Aster", "", "latest unreadable"],
            ["B4", "2090-01-01", "foreign", "EUR", "20.00", "asset", "Aster", "", "other currency"],
        ])
        result = self.series(start="2090-01-02", end="2090-01-02")
        point = result["points"][0]
        assets = point["totals"]["assets"]
        self.assertIsNone(assets["amount"])
        self.assertEqual(assets["known_amount"], "0")
        self.assertEqual((assets["count"], assets["known_count"], assets["unknown_count"]), (4, 1, 3))
        self.assertFalse(assets["complete"])
        values = {item["item"]: item["value"] for item in point["items"]}
        self.assertEqual(values["zero"]["amount"], "0")
        self.assertEqual(values["missing"]["state"], "missing")
        self.assertEqual(values["unknown"]["state"], "unknown")
        self.assertIsNone(values["unknown"]["amount"])
        self.assertEqual(values["unknown"]["observation"], self.rowid("accounting", "balances", "B3"))
        self.assertEqual(values["foreign"]["state"], "unavailable_in_currency")
        for name in ("income", "spending"):
            self.assertEqual(point["totals"][name]["state"], "no_contributors")
            self.assertIsNone(point["totals"][name]["amount"])
            self.assertEqual(point["totals"][name]["signed_amount"], None)

    def test_tied_latest_values_and_invalid_flow_rows_stay_unresolved(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "5.00", "asset", "Aster", "", "earlier"],
            ["B2", "2090-01-02", "camera", "USD", "10.00", "asset", "Aster", "", "tie"],
            ["B3", "2090-01-02", "camera", "USD", "12.00", "asset", "Aster", "", "tie"],
        ])
        self.transactions([
            ["N1", "2090-01-02", "", "USD", "8", "", "", "", "missing account", "", "income", "Aster", "", "bad-income"],
            ["N2", "2090-01-02", "operating", "USD", "-3", "", "", "", "valid expense", "", "expense", "Aster", "", "good-expense"],
            ["N3", "2090-01-02", "operating", "USD", "-2", "", "4", "", "conflicting directions", "", "expense", "Aster", "", "bad-expense"],
        ])
        result = self.series(start="2090-01-02", end="2090-01-02")
        point = result["points"][0]
        value = point["items"][0]["value"]
        self.assertEqual(value["state"], "unresolved")
        self.assertIsNone(value["amount"])
        self.assertIsNone(value["observation"])
        self.assertEqual(len(value["competing_origins"]), 2)
        self.assertIsNone(point["totals"]["assets"]["amount"])
        self.assertIsNone(point["totals"]["income"]["amount"])
        self.assertEqual(point["totals"]["spending"]["known_amount"], "3")
        self.assertEqual(point["totals"]["spending"]["known_signed_amount"], "-3")
        self.assertIsNone(point["totals"]["spending"]["amount"])
        self.assertEqual(point["totals"]["spending"]["state"], "partial")
        self.assertIn("tied_values", {issue["code"] for issue in result["issues"]})
        self.assertIn("invalid_flow_amount", {issue["code"] for issue in result["issues"]})

    def test_milestones_require_explicit_selection(self):
        self.milestones([
            ["M1", "separation-a", "2090-01-02", "separation", "Aster", "asserted", ""],
            ["M2", "inspection-a", "2090-01-03", "inspection", "Reviewer", "reviewed", ""],
        ])
        unselected = self.series()
        self.assertEqual(unselected["markers"], [])
        self.assertNotIn("separation-a", _canonical(unselected["provenance"]))
        selected = self.series(milestones=["separation-a"])
        self.assertEqual(len(selected["markers"]), 1)
        marker = selected["markers"][0]
        self.assertEqual(marker["milestone"], "separation-a")
        self.assertEqual(marker["milestone_kind"], "separation")
        self.assertEqual(marker["point"], "2090-01-02")
        self.assertTrue(marker["selected"])
        self.assertIsNotNone(marker["origin"]["origin"])
        self.assertEqual(self.point(selected, "2090-01-02")["marker_ids"], [marker["id"]])
        self.assertNotIn("inspection-a", _canonical(selected["markers"]))
        with self.assertRaises(financial_series.SeriesError) as caught:
            self.series(milestones=["not-visible"])
        self.assertEqual(caught.exception.code, "invalid_milestone_selection")

    def test_order_entry_effective_date_and_provenance_stay_distinct(self):
        self.positions([
            ["P1", "order-entered", "2090-09-15", "ordered", "", "1", "", "invented order", "2090-11-01"],
            ["P2", "position-no-effective", "2090-09-16", "proposed", "Aster", "1", "", "no stated effective date", ""],
        ])
        canonical = financial_series.receipts.canonical
        bodies = []

        def capture(body):
            bodies.append(body)
            return canonical(body)

        with patch.object(financial_series.receipts, "canonical", side_effect=capture):
            result = self.series(start="2090-09-01", end="2090-09-30", interval="month")
        self.assertEqual([point["date"] for point in result["points"]], ["2090-09-30"])
        order, no_effective = result["events"]
        self.assertEqual(order["position"], "order-entered")
        self.assertEqual(order["date"], "2090-09-15")
        self.assertEqual(order["effective"], "2090-11-01")
        self.assertEqual(order["point"], "2090-09-30")
        self.assertIsNone(no_effective["effective"], "an absent effective date is not inferred from another field")
        self.assertFalse([event for event in result["events"] if event["date"] == "2090-11-01"])
        self.assertEqual(result["points"][0]["event_ids"], [order["id"], no_effective["id"]])
        self.assertEqual(result["request"]["selected"]["milestones"], [])

        fingerprint_body = next(
            body for body in reversed(bodies)
            if isinstance(body, dict) and body.get("request", {}).get("start") == "2090-09-01"
        )
        order_input = next(
            row for row in fingerprint_body["inputs"]
            if row["dataset"] == "positions" and row["id"] == self.rowid("financial-chronology", "positions", "P1")
        )
        self.assertEqual(order_input["fields"]["date"], "2090-09-15")
        self.assertEqual(order_input["fields"]["effective"], "2090-11-01")
        self.assertEqual(order["origin"]["origin"], order_input["origin"])

    def test_order_event_keeps_its_original_reference(self):
        original = self.root / "order.txt"
        original.write_text("Invented order. The split is effective November 1, 2090.\n")
        sid = sources.add_paths(self.ws, [original]).added[0]["id"]
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note", "effective", "source", "locator"],
            [["P1", "order-entered", "2090-09-15", "order", "", "1", "", "invented order", "2090-11-01", sid, sid + "#l1"]],
        )
        result = self.series(start="2090-09-01", end="2090-11-30", interval="month")
        event = next(row for row in result["events"] if row["position"] == "order-entered")
        self.assertEqual(event["references"], [{"column": "source", "sources": [sid], "at": sid + "#l1", "status": "declared"}])

    def test_future_rows_cannot_change_an_earlier_series(self):
        bindings = {}
        bindings["items"] = self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        bindings["balances"] = self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "current"],
        ])
        bindings["transactions"] = self.transactions([
            ["N1", "2090-05-05", "operating", "USD", "5", "", "", "", "current income", "", "income", "Aster", "", "current-income"],
        ])
        bindings["classifications"] = self.classifications([
            ["C1", "class-current", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-01", "", "R", "checked"],
        ])
        bindings["milestones"] = self.milestones([
            ["M1", "milestone-current", "2090-05-15", "review", "Reviewer", "agreed", ""],
        ])
        bindings["positions"] = self.positions([
            ["P1", "position-current", "2090-05-10", "proposed", "Aster", "1", "", "", ""],
        ])
        bindings["transfers"] = self.transfers([
            ["T1", "transfer-current", "position-current", "", "camera", "whole", "Aster", "2090-05-11", "payment", "1", "USD", ""],
        ])
        for name, binding in bindings.items():
            if name != "items":
                owned.own(self.ws, binding["table"], why="maintain invented series inputs")
        request = self.request(
            start="2090-05-01", end="2090-05-31", interval="month",
            classes=["class-current"], milestones=["milestone-current"],
        )
        first = financial_series.series(self.ws, request)
        owned.write(self.ws, bindings["balances"]["table"], "add", "B2", {
            "date": "2090-06-01", "account": "camera", "currency": "USD", "balance": "99", "kind": "asset", "owner": "Future",
        }, why="add future invented balance")
        owned.write(self.ws, bindings["transactions"]["table"], "add", "N2", {
            "date": "2090-06-01", "account": "operating", "currency": "USD", "amount": "99", "kind": "income",
            "owner": "Future", "transaction_id": "future-income",
        }, why="add future invented flow")
        owned.write(self.ws, bindings["classifications"]["table"], "add", "C2", {
            "decision": "class-future", "item": "camera", "component": "whole", "classification": "stored",
            "posture": "asserted", "date": "2090-06-01",
        }, why="add future invented classification")
        owned.write(self.ws, bindings["milestones"]["table"], "add", "M2", {
            "milestone": "milestone-future", "date": "2090-06-01", "kind": "review", "posture": "asserted",
        }, why="add future invented milestone")
        owned.write(self.ws, bindings["positions"]["table"], "add", "P2", {
            "position": "position-future", "date": "2090-06-01", "kind": "ordered", "version": "1",
        }, why="add future invented position")
        owned.write(self.ws, bindings["transfers"]["table"], "add", "T2", {
            "transfer": "transfer-future", "item": "camera", "component": "whole", "party": "Future",
            "date": "2090-06-01", "kind": "payment", "amount": "9", "currency": "USD",
        }, why="add future invented transfer")
        second = financial_series.series(self.ws, request)
        for key in ("points", "markers", "events", "issues", "coverage"):
            self.assertEqual(second[key], first[key], key)
        self.assertEqual(second["provenance"]["input_sha256"], first["provenance"]["input_sha256"])
        self.assertNotEqual(second["provenance"]["record_head"], first["provenance"]["record_head"])
        serialized = _canonical(second["provenance"])
        for value in ("B2", "N2", "C2", "M2", "P2", "T2", "future-income", "Future"):
            self.assertNotIn(value, serialized)

    def test_fences_withhold_amounts_and_identities_before_series_output(self):
        self.items([["I1", "camera", "asset", "Visible camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "10.00", "asset", "Aster", "", "withheld balance memo"],
        ])
        self.transactions([
            ["N1", "2090-01-01", "operating", "USD", "5", "", "", "", "withheld flow memo", "", "income", "Aster", "", "withheld-income"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("accounting", "balances", "B1"), ["restricted"], why="withhold invented balance")
        records.set_fences(self.ws, self.rowid("accounting", "transactions", "N1"), ["restricted"], why="withhold invented flow")
        for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            with self.subTest(options=options):
                result = self.series(start="2090-01-01", end="2090-01-01", **options)
                serialized = _canonical(result)
                for value in ("withheld balance memo", "withheld flow memo", "withheld-income", "/B1", "/N1"):
                    self.assertNotIn(value, serialized)
                point = result["points"][0]
                self.assertEqual(point["items"][0]["value"]["state"], "unresolved_withheld")
                self.assertEqual(point["totals"]["assets"]["state"], "unknown_coverage")
                self.assertEqual(point["totals"]["income"]["state"], "unknown_coverage")
                self.assertIsNone(point["totals"]["assets"]["amount"])
                self.assertIsNone(point["totals"]["income"]["amount"])
                self.assertEqual(result["coverage"]["datasets"]["accounting.balances"]["withheld"], 1)
                self.assertEqual(result["coverage"]["datasets"]["accounting.transactions"]["withheld"], 1)
                self.assertEqual(result["coverage"]["withheld"], 2)

    def test_later_withheld_balance_posting_and_transfer_leave_earlier_series_unchanged(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        balance = self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", "current"]])
        posting = self.transactions([
            ["N1", "2090-01-05", "operating", "USD", "5.00", "", "", "Inventor", "current", "", "income",
             "Aster", "", "current-income"],
        ])
        transfer = self.transfers([
            ["T1", "transfer-current", "", "", "camera", "whole", "Aster", "2090-01-06", "payment", "1.00", "USD", ""],
        ])
        for binding in (balance, posting, transfer):
            owned.own(self.ws, binding["table"], why="maintain invented dated rows")
        workspace.set_fence_policy(self.ws.root, "financial", [])
        before = self.series(start="2090-01-01", end="2090-01-31", interval="range", boundary="ai")
        self.assertEqual(before["points"][0]["totals"]["income"]["amount"], "5.00")

        owned.write(self.ws, balance["table"], "add", "B2", {
            "date": "2090-02-01", "account": "camera", "currency": "USD", "balance": "900.00", "kind": "asset",
            "owner": "Aster", "description": "future restricted balance canary",
        }, why="add future invented balance")
        owned.write(self.ws, posting["table"], "add", "N2", {
            "date": "2090-02-05", "account": "operating", "currency": "USD", "amount": "500.00",
            "payee": "Future Inventor", "description": "future restricted posting canary", "kind": "income",
            "owner": "Aster", "transaction_id": "future-income",
        }, why="add future invented posting")
        owned.write(self.ws, transfer["table"], "add", "T2", {
            "transfer": "transfer-future", "item": "camera", "component": "whole", "party": "Aster",
            "date": "2090-02-06", "kind": "payment", "amount": "200.00", "currency": "USD",
            "note": "future restricted transfer canary",
        }, why="add future invented transfer")
        future_ids = [self.rowid("accounting", "balances", "B2"), self.rowid("accounting", "transactions", "N2"),
                      self.rowid("financial-chronology", "transfers", "T2")]
        for rid in future_ids:
            records.set_fences(self.ws, rid, ["restricted"], why="withhold future invented row")

        after = self.series(start="2090-01-01", end="2090-01-31", interval="range", boundary="ai")
        for key in ("points", "markers", "events", "issues", "coverage"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["provenance"]["input_sha256"], before["provenance"]["input_sha256"])
        self.assertNotEqual(after["provenance"]["record_head"], before["provenance"]["record_head"])
        serialized = _canonical(after)
        for private in (*future_ids, "future restricted balance canary", "future restricted posting canary",
                        "future restricted transfer canary"):
            self.assertNotIn(private, serialized)

        later = self.series(start="2090-01-01", end="2090-02-28", interval="range", boundary="ai")
        for dataset in ("accounting.balances", "accounting.transactions", "financial-chronology.transfers"):
            self.assertEqual(later["coverage"]["datasets"][dataset]["withheld"], 1, dataset)
        self.assertEqual(later["coverage"]["withheld"], 3)
        point = later["points"][0]
        self.assertEqual(point["items"][0]["value"]["state"], "unresolved_withheld")
        self.assertIsNone(point["totals"]["income"]["amount"])
        self.assertFalse(point["totals"]["income"]["coverage_complete"])

    def test_non_divorce_generic_vocabulary_needs_no_adapter(self):
        self.assertEqual({manifest["id"] for manifest in packages.installed(self.ws)}, {"accounting", "financial-chronology"})
        self.items([["I1", "camera", "asset", "Camera", "Workshop", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "10.00", "asset", "Workshop", "", ""]])
        self.classifications([
            ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-01-01", "", "R", "checked"],
        ])
        self.milestones([["M1", "inspection-1", "2090-01-02", "inspection", "Reviewer", "agreed", ""]])
        self.positions([["P1", "position-1", "2090-01-02", "proposed", "Workshop", "1", "", "", ""]])
        self.transfers([
            ["T1", "transfer-1", "position-1", "", "camera", "whole", "Tool Library", "2090-01-03", "payment", "2.00", "USD", ""],
        ])
        result = self.series(classes=["class-camera"], milestones=["inspection-1"])
        point = self.point(result, "2090-01-03")
        self.assertEqual(self.classification(point, "operating")["assets"]["amount"], "10.00")
        self.assertEqual(result["markers"][0]["milestone_kind"], "inspection")
        self.assertEqual([event["event"] for event in result["events"]], ["position", "actual_transfer"])
        self.assertEqual(result["events"][0]["position_kind"], "proposed")
        self.assertEqual(result["events"][1]["amount"], "2.00")
        self.assertNotIn("marital", _canonical(result))

    def test_request_and_selection_refusals_are_stable(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.classifications([
            ["C1", "class-a", "camera", "whole", "operating", "asserted", "Aster", "2090-01-01", "", "", ""],
            ["C2", "class-b", "camera", "whole", "stored", "reviewed", "Reviewer", "2090-01-01", "", "R", "reviewed"],
        ])
        cases = [
            (self.request(start="2090-02-30"), "invalid_date_range"),
            (self.request(start="2090-01-04", end="2090-01-03"), "invalid_date_range"),
            (self.request(interval="week"), "invalid_interval"),
            ({**self.request(), "unknown": True}, "invalid_request"),
            (self.request(values=["balances_rows/B1"]), "value_selection_unsupported"),
            (self.request(classes=["not-visible"]), "invalid_classification_selection"),
            (self.request(classes=["class-a", "class-b"]), "conflicting_classification_selection"),
            (self.request(boundary="person"), "invalid_boundary"),
        ]
        without_currency = self.request()
        del without_currency["currency"]
        cases.append((without_currency, "currency_required"))
        for request, code in cases:
            with self.subTest(code=code), self.assertRaises(financial_series.SeriesError) as caught:
                financial_series.series(self.ws, request)
            self.assertEqual(caught.exception.code, code)

    def test_corrupted_misfit_bad_date_missing_account_and_invalid_items_fail_closed(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        bal_path = self.root / "corrupt_balances.csv"
        bal_path.write_text(
            "id,date,account,currency,balance,kind,owner,institution,description\n"
            "B1,2090-01-01,camera,USD,100.00,asset,Aster,,valid\n"
            "B2,2090-02-30,camera,USD,999.00,asset,Aster,,bad date\n"
            "B3,2090-01-01,camera,USD,888.00,asset,Aster,,misfit,extra-cell\n"
            "B4,2090-01-01,,USD,777.00,asset,Aster,,missing account\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "balances", bal_path, table="balances_rows", why="invented corrupt balances",
        )
        tx_path = self.root / "corrupt_transactions.csv"
        tx_path.write_text(
            "id,date,account,currency,amount,credit,debit,payee,description,category,kind,owner,affidavit_line,transaction_id\n"
            "N1,2090-01-01,operating,USD,500.00,,,Employer,valid,Pay,income,Aster,,n1\n"
            "N2,2090-02-30,operating,USD,9999.00,,,Employer,bad date,Pay,income,Aster,,n2\n"
            "N3,2090-01-01,operating,USD,8888.00,,,Employer,misfit,Pay,income,Aster,,n3,extra-cell\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", tx_path, table="transactions_rows", why="invented corrupt transactions",
        )
        self.transfers([
            ["T1", "sale-bad", "", "", "camera", "whole", "Birch", "2090-02-30", "sale", "100.00", "USD", "bad date"],
        ])
        self.classifications([
            ["C1", "class-ok", "camera", "whole", "operating", "reviewed", "Aster", "2090-01-01", "", "R", "checked"],
            ["C2", "class-no-item", "", "whole", "operating", "reviewed", "Aster", "2090-01-01", "", "R", "checked"],
        ])
        result = self.series(start="2090-01-01", end="2090-01-02", classes=["class-ok"])
        point = result["points"][0]
        for name in ("assets", "debts", "net", "income", "spending"):
            measure = point["totals"][name]
            self.assertFalse(measure["complete"], name)
            self.assertFalse(measure["coverage_complete"], name)
            self.assertIsNone(measure["amount"], name)
            self.assertEqual(measure["state"], "unknown_coverage", name)
        classified = self.classification(point, "operating")
        self.assertFalse(classified["assets"]["coverage_complete"])
        self.assertIsNone(classified["assets"]["amount"])
        self.assertEqual(result["coverage"]["datasets"]["accounting.balances"]["issues"], 3)
        self.assertEqual(result["coverage"]["datasets"]["accounting.transactions"]["issues"], 2)
        self.assertEqual(result["coverage"]["datasets"]["financial-chronology.transfers"]["issues"], 1)
        self.assertEqual(result["coverage"]["datasets"]["financial-chronology.classifications"]["issues"], 1)
        issue_ids = {
            issue["origin"]["id"] for issue in result["issues"]
            if isinstance(issue.get("origin"), dict) and issue["origin"].get("id")
        }
        for row_id in ("balances_rows/B2", "balances_rows/B3", "balances_rows/B4",
                       "transactions_rows/N2", "transactions_rows/N3",
                       "transfers_rows/T1", "classifications_rows/C2"):
            self.assertIn(row_id, issue_ids)

    def test_invalid_items_rows_fail_stock_totals_closed(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "gadget", "widget", "Bad kind", "Aster", ""],
            ["I3", "untitled", "asset", "", "Aster", ""],
        ])
        self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        result = self.series(start="2090-01-01", end="2090-01-01")
        point = result["points"][0]
        for name in ("assets", "debts", "net"):
            measure = point["totals"][name]
            self.assertFalse(measure["complete"], name)
            self.assertFalse(measure["coverage_complete"], name)
            self.assertIsNone(measure["amount"], name)
            self.assertEqual(measure["state"], "unknown_coverage", name)
        self.assertIn("invalid_item_kind", {issue["code"] for issue in result["issues"]})

    def test_missing_currency_balances_and_flows_block_completeness(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "lens", "asset", "Lens", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-02-01", "camera", "USD", "100.00", "asset", "Aster", "", "earlier USD"],
            ["B2", "2090-02-15", "camera", "", "500.00", "asset", "Aster", "", "blank currency newer"],
            ["B3", "2090-02-01", "lens", "", "250.00", "asset", "Aster", "", "blank currency only"],
        ])
        self.transactions([
            ["N1", "2090-02-01", "operating", "USD", "500.00", "", "", "Employer", "valid USD", "Pay", "income", "Aster", "", "n1"],
            ["N4", "2090-02-01", "operating", "", "7777.00", "", "", "Employer", "blank currency", "Pay", "income", "Aster", "", "n4"],
        ])
        result = self.series(start="2090-02-01", end="2090-02-15", interval="day")
        first = self.point(result, "2090-02-01")
        income = first["totals"]["income"]
        self.assertIsNone(income["amount"])
        self.assertEqual(income["known_amount"], "500.00")
        self.assertEqual((income["count"], income["known_count"], income["unknown_count"]), (2, 1, 1))
        self.assertFalse(income["complete"])
        self.assertEqual(income["state"], "partial")
        self.assertFalse([
            issue for issue in result["issues"]
            if issue["code"] == "currency_separated" and not issue.get("other_currencies")
        ])
        self.assertIn("missing_flow_currency", {issue["code"] for issue in result["issues"]})

        first_items = {row["item"]: row["value"] for row in first["items"]}
        self.assertEqual(first_items["camera"]["amount"], "100.00")
        self.assertEqual(first_items["camera"]["state"], "known")
        self.assertEqual(first_items["lens"]["state"], "unresolved")
        self.assertIsNone(first_items["lens"]["amount"])

        later = self.point(result, "2090-02-15")
        later_items = {row["item"]: row["value"] for row in later["items"]}
        self.assertEqual(later_items["camera"]["state"], "unresolved")
        self.assertIsNone(later_items["camera"]["amount"])
        self.assertIsNone(later_items["camera"]["date"])
        self.assertEqual(later["totals"]["assets"]["complete"], False)
        self.assertIsNone(later["totals"]["assets"]["amount"])
        self.assertIn("missing_value_currency", {issue["code"] for issue in result["issues"]})

    def test_transfer_reversals_exposed_on_events_and_excluded_from_prewindow_whole_sales(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "reverses", "review", "note"],
            [
                ["T0", "pre-rev", "", "", "camera", "whole", "Birch", "2089-12-20", "sale", "100.00", "USD", "missing-sale", "verified", ""],
                ["T1", "t-gift", "", "", "camera", "whole", "Aster", "2090-01-01", "gift", "50.00", "USD", "", "verified", ""],
                ["T2", "t-rev-gift", "", "", "camera", "whole", "Aster", "2090-01-02", "gift", "50.00", "USD", "t-gift", "verified", ""],
                ["T3", "t-rev-kind", "", "", "camera", "whole", "Aster", "2090-01-03", "reversal", "25.00", "USD", "", "verified", ""],
            ],
        )
        result = self.series(start="2090-01-01", end="2090-01-03")
        by_transfer = {event["transfer"]: event for event in result["events"]}
        self.assertEqual((by_transfer["t-gift"]["reverses"], by_transfer["t-gift"]["is_reversal"]), (None, False))
        self.assertEqual((by_transfer["t-rev-gift"]["reverses"], by_transfer["t-rev-gift"]["is_reversal"]), ("t-gift", True))
        self.assertEqual((by_transfer["t-rev-kind"]["reverses"], by_transfer["t-rev-kind"]["is_reversal"]), (None, True))
        self.assertNotIn("transfers_rows/T0", {origin["id"] for origin in result["provenance"]["inputs"]})

        # When the reversed transfer target is withheld, keep is_reversal=True without disclosing its ID.
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("financial-chronology", "transfers", "T1"), ["restricted"], why="withhold target")
        exported = self.series(start="2090-01-01", end="2090-01-03", boundary="ai")
        rev_event = next(event for event in exported["events"] if event["transfer"] == "t-rev-gift")
        self.assertIsNone(rev_event["reverses"])
        self.assertTrue(rev_event["is_reversal"])
        self.assertNotIn("t-gift", _canonical(exported))

    def test_provenance_input_sha256_detects_withheld_non_evidence_constants_and_dropped_issues(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        cls_binding = self.classifications([
            ["C1", "class-cam", "camera", "whole", "operating", "reviewed", "Aster", "2090-01-01", "", "R", "checked"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        request = self.request(start="2090-01-01", end="2090-01-01", classes=["class-cam"], boundary="ai")
        base = financial_series.series(self.ws, request)
        self.assertEqual(base["points"][0]["totals"]["assets"]["amount"], "100.00")

        # 1) Adding a restricted balance row changes withheld coverage and input_sha256.
        hidden_path = self.root / "hidden_balances.csv"
        hidden_path.write_text(
            "id,date,account,currency,balance,kind,owner,institution,description\n"
            "B3,2090-01-01,camera,USD,250.00,asset,Aster,,hidden\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "balances", hidden_path, table="balances_hidden", why="invented hidden balance",
        )
        records.set_fences(self.ws, "balances_hidden/B3", ["restricted"], why="withhold invented balance")
        with_withheld = financial_series.series(self.ws, request)
        self.assertEqual(with_withheld["points"][0]["totals"]["assets"]["state"], "unknown_coverage")
        self.assertNotEqual(with_withheld["provenance"]["input_sha256"], base["provenance"]["input_sha256"])

        # 2) Toggling notes fence on classifications flips non_evidence and changes input_sha256.
        before_notes = financial_series.series(self.ws, self.request(start="2090-01-01", end="2090-01-01", classes=["class-cam"]))
        sources.set_fences(self.ws, cls_binding["source"], add=["notes"], why="mark invented notes")
        after_notes = financial_series.series(self.ws, self.request(start="2090-01-01", end="2090-01-01", classes=["class-cam"]))
        self.assertIsNotNone(before_notes["points"][0]["items"][0]["classification"])
        self.assertIsNone(after_notes["points"][0]["items"][0]["classification"])
        self.assertNotEqual(after_notes["provenance"]["input_sha256"], before_notes["provenance"]["input_sha256"])

        # 3) Adding a bad-date balance row (dropped into issues) changes input_sha256.
        bad_path = self.root / "bad_date_balances.csv"
        bad_path.write_text(
            "id,date,account,currency,balance,kind,owner,institution,description\n"
            "B9,2090-02-30,camera,USD,50.00,asset,Aster,,bad date\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "balances", bad_path, table="balances_bad", why="invented bad date",
        )
        after_bad = financial_series.series(self.ws, self.request(start="2090-01-01", end="2090-01-01", classes=["class-cam"]))
        self.assertNotEqual(after_bad["provenance"]["input_sha256"], after_notes["provenance"]["input_sha256"])

    def test_withheld_balance_with_visible_other_currency_stays_unresolved_withheld(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", "hidden USD"],
            ["B2", "2090-01-01", "camera", "EUR", "200.00", "asset", "Aster", "", "visible EUR"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("accounting", "balances", "B1"), ["restricted"], why="withhold USD")
        result = self.series(start="2090-01-01", end="2090-01-01", boundary="ai")
        value = result["points"][0]["items"][0]["value"]
        self.assertEqual(value["state"], "unresolved_withheld")
        self.assertIsNone(value["amount"])
        self.assertIn("value_coverage_withheld", {issue["code"] for issue in result["issues"]})
        self.assertIn("currency_separated", {issue["code"] for issue in result["issues"]})

    def test_withheld_transfers_or_accounts_mark_stock_coverage_incomplete(self):
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        self.transfers([
            ["T1", "sale-cam", "", "", "camera", "whole", "Birch", "2090-01-01", "sale", "100.00", "USD", ""],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("financial-chronology", "transfers", "T1"), ["restricted"], why="withhold transfer")
        result = self.series(start="2090-01-01", end="2090-01-01", boundary="ai")
        point = result["points"][0]
        self.assertEqual(point["items"][0]["value"]["state"], "unresolved_withheld")
        for name in ("assets", "debts", "net"):
            self.assertFalse(point["totals"][name]["coverage_complete"], name)
            self.assertEqual(point["totals"][name]["state"], "unknown_coverage", name)
            self.assertIsNone(point["totals"][name]["amount"], name)

        # Unfence transfer, fence account register row instead.
        records.set_fences(self.ws, self.rowid("financial-chronology", "transfers", "T1"), [], why="reveal transfer")
        self.take(
            "statement-ledger", "accounts",
            ["id", "account", "currency", "type", "statement_sign", "opened", "closed"],
            [["A1", "camera", "USD", "savings", "1", "2089-01-01", "2090-12-31"]],
        )
        records.set_fences(self.ws, self.rowid("statement-ledger", "accounts", "A1"), ["restricted"], why="withhold account")
        acct_result = self.series(start="2090-01-01", end="2090-01-01", boundary="ai")
        for name in ("assets", "debts", "net"):
            self.assertFalse(acct_result["points"][0]["totals"][name]["coverage_complete"], name)
            self.assertEqual(acct_result["points"][0]["totals"][name]["state"], "unknown_coverage", name)

    def test_classified_stock_measures_and_unresolved_lifetimes_keep_origins(self):
        self.take(
            "financial-chronology", "items",
            ["id", "item", "kind", "title", "owner", "acquired", "note"],
            [
                ["I1", "camera", "asset", "Camera", "Aster", "", ""],
                ["I2", "press", "asset", "Press", "Aster", "not-a-date", "bad acquired"],
            ],
        )
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""],
            ["B2", "2090-01-01", "press", "USD", "50.00", "asset", "Aster", "", ""],
        ])
        self.classifications([
            ["C1", "class-cam", "camera", "whole", "operating", "reviewed", "Aster", "2090-01-01", "", "R", "checked"],
        ])
        result = self.series(start="2090-01-01", end="2090-01-01", classes=["class-cam"])
        point = result["points"][0]
        operating = self.classification(point, "operating")
        self.assertIn("classifications", {origin["dataset"] for origin in operating["assets"]["origins"]})
        self.assertIn("classifications", {origin["dataset"] for origin in point["party_classifications"][0]["assets"]["origins"]
                                          if point["party_classifications"][0]["classification"] == "operating"}
                      or {origin["dataset"] for row in point["party_classifications"]
                          if row["classification"] == "operating" for origin in row["assets"]["origins"]})
        self.assertIn("classifications", {origin["dataset"] for row in point["stable_party_classifications"]
                                          if row["classification"] == "operating" for origin in row["assets"]["origins"]})
        self.assertNotIn("classifications", {origin["dataset"] for origin in point["totals"]["assets"]["origins"]})
        press = next(item for item in point["items"] if item["item"] == "press")
        self.assertTrue(press["lifetime"]["unresolved_origins"])
        self.assertIn(
            self.rowid("financial-chronology", "items", "I2"),
            {origin["id"] for origin in point["totals"]["assets"]["origins"]},
        )

    def test_series_tracing_strips_whitespace_in_whole_item_classification(self):
        packages.install(self.ws, ROOT / "packages/divorce-finance")
        self.items([["I1", "camera", "asset", "Camera", "Robin", ""]])
        self.balances([
            ["B1", "2090-01-15", "camera", "USD", "100.00", "asset", "Robin", "", ""],
            ["B2", "2090-02-01", "camera", "USD", "100.00", "asset", "Robin", "", ""],
        ])
        self.milestones([["M1", "wedding", "2090-01-01", "marriage", "Robin", "agreed", ""]])
        self.classifications([
            ["C1", "class-cam", "camera", "whole", " marital ", " reviewed ", "Robin", "2090-01-15", "", " R ", " verified "],
        ])
        self.take(
            "financial-chronology", "component_attributions",
            ["id", "attribution", "item", "basis", "kind", "date", "amount", "classification", "currency", "review", "reviewer"],
            [["A1", "attr-later", "camera", "balances_rows/B2", "balance", "2090-02-01", "100.00", "marital", "USD", "reviewed", "R"]],
        )
        result = self.series(
            start="2090-01-01", end="2090-02-28", interval="month",
            classes=["class-cam"], milestones=["wedding"],
        )
        asset = next(row for row in result["marriage"]["history"]["assets"] if row["item"] == "camera")
        balance_event = next(event for event in asset["events"] if event["kind"] == "balance" and event["date"] == "2090-01-15")
        self.assertEqual(balance_event["components"][0]["classification"], "marital")
        self.assertEqual(balance_event["components"][0]["title"], "Marital interest")
        self.assertEqual(balance_event["components"][0]["amount"], "100.00")

    def test_max_iso_date_boundary_and_non_string_currency_validation(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        for interval in ("day", "month", "year", "range"):
            with self.subTest(interval=interval):
                result = self.series(start="9999-12-31", end="9999-12-31", interval=interval)
                self.assertEqual([point["date"] for point in result["points"]], ["9999-12-31"])
        for bad_currency in (True, 123, ["USD"], {}):
            with self.subTest(currency=bad_currency), self.assertRaises(financial_series.SeriesError) as caught:
                financial_series.series(self.ws, self.request(currency=bad_currency))
            self.assertEqual(caught.exception.code, "currency_required")

    def test_older_visible_balance_never_masks_newer_withheld_or_unplaceable_balance(self):
        # (1) Newer withheld balance prevents stale older USD balance from showing state="known".
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", "stale"],
            ["B2", "2090-06-01", "camera", "USD", "5000", "asset", "Aster", "", "newer hidden"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("accounting", "balances", "B2"), ["restricted"], why="withhold newer balance")
        res = self.series(start="2090-06-01", end="2090-06-30", interval="range", boundary="ai")
        point = res["points"][0]
        val = point["items"][0]["value"]
        self.assertEqual((val["state"], val["amount"], val["observation"]), ("unresolved_withheld", None, None))
        self.assertEqual((point["totals"]["assets"]["amount"], point["totals"]["assets"]["known_amount"],
                          point["totals"]["assets"]["state"]), (None, None, "unknown_coverage"))
        self.assertIn("value_coverage_withheld", {issue["code"] for issue in res["issues"]})
        self.assertNotIn("5000", _canonical(res))

        # (2) Corrupt-date balance prevents falling back to older visible USD balance.
        ws2 = workspace.init(self.root / "corrupt-date-ws", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")
        for pkg, ds, cols, rows in (
            ("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "camera", "asset", "Camera", "Aster", ""]]),
            ("accounting", "balances",
             ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
             [
                 ["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", "stale"],
                 ["B2", "not-a-date", "camera", "USD", "5000", "asset", "Aster", "", "corrupt date"],
             ]),
        ):
            p = self.root / ("series_corrupt_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            package_tables.import_table(ws2, pkg, ds, p, table=ds + "_c", why="invented corrupt balance")
        res2 = financial_series.series(ws2, self.request(start="2090-06-01", end="2090-06-30", interval="range"))
        val2 = res2["points"][0]["items"][0]["value"]
        self.assertEqual((val2["state"], val2["amount"], val2["observation"]), ("unresolved", None, None))
        self.assertIsNone(res2["points"][0]["totals"]["assets"]["known_amount"])
        self.assertIsNone(res2["points"][0]["totals"]["assets"]["amount"])

        # (3) Missing-account newer balance also blocks falling back to older visible USD balance.
        ws3 = workspace.init(self.root / "missing-acct-ws", "research-archive")
        packages.install(ws3, ROOT / "packages/accounting")
        packages.install(ws3, ROOT / "packages/financial-chronology")
        for pkg, ds, cols, rows in (
            ("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "camera", "asset", "Camera", "Aster", ""]]),
            ("accounting", "balances",
             ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
             [
                 ["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", "stale"],
                 ["B2", "2090-06-01", "", "USD", "5000", "asset", "Aster", "", "missing account"],
             ]),
        ):
            p = self.root / ("series_ma_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            package_tables.import_table(ws3, pkg, ds, p, table=ds + "_ma", why="invented missing account balance")
        res3 = financial_series.series(ws3, self.request(start="2090-06-01", end="2090-06-30", interval="range"))
        val3 = res3["points"][0]["items"][0]["value"]
        self.assertEqual((val3["state"], val3["amount"], val3["observation"]), ("unresolved", None, None))
        self.assertIsNone(res3["points"][0]["totals"]["assets"]["known_amount"])

    def test_withheld_sale_reversal_keeps_item_in_series_as_unresolved_withheld(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", ""]])
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "reverses", "review", "note"],
            [
                ["T1", "sale-1", "", "", "camera", "whole", "Birch", "2090-06-01", "sale", "1000", "USD", "", "verified", ""],
                ["T2", "rev-1", "", "", "camera", "whole", "Birch", "2090-07-01", "reversal", "1000", "USD", "sale-1", "verified", ""],
            ],
        )
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("financial-chronology", "transfers", "T2"), ["restricted"], why="withhold reversal")
        res = self.series(start="2090-08-01", end="2090-08-31", interval="range", boundary="ai")
        point = res["points"][0]
        self.assertEqual(len(point["items"]), 1)
        cam = point["items"][0]
        self.assertEqual((cam["item"], cam["lifetime"]["state"], cam["value"]["state"], cam["value"]["amount"]),
                         ("camera", "unresolved_withheld", "unresolved_withheld", None))
        self.assertEqual((point["totals"]["assets"]["amount"], point["totals"]["assets"]["complete"],
                          point["totals"]["assets"]["state"]), (None, False, "unknown_coverage"))
        self.assertNotIn("rev-1", _canonical(res))

    def test_missing_kind_transactions_fail_closed_and_prewindow_disputed_reversals_enter_provenance(self):
        # (1) Dated in-window transaction with missing kind="" preserves issue and fails income/spending closed.
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", ""]])
        self.transactions([
            ["T1", "2090-06-05", "operating", "USD", "1000", "", "", "Employer", "pay", "Pay", "income", "Aster", "", "tx1"],
            ["T2", "2090-06-10", "operating", "USD", "5000", "", "", "Unknown", "blank kind", "", "", "Aster", "", "tx2"],
        ])
        res = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        point = res["points"][0]
        for metric, known in (("income", "1000"), ("spending", None)):
            measure = point["totals"][metric]
            self.assertEqual((measure["amount"], measure["known_amount"], measure["complete"],
                              measure["coverage_complete"], measure["state"]),
                             (None, known, False, False, "unknown_coverage"), metric)
        self.assertEqual(res["coverage"]["datasets"]["accounting.transactions"]["issues"], 1)
        tx_issues = [issue for issue in res["issues"] if issue["code"] == "invalid_transaction"]
        self.assertEqual([issue["origin"]["id"] for issue in tx_issues], [self.rowid("accounting", "transactions", "T2")])
        self.assertIn("Missing kind.", tx_issues[0]["reasons"])

        # (2) Pre-window disputed sale reversal used by lifetimes() stays in provenance.inputs and input_sha256.
        ws2 = workspace.init(self.root / "disputed-rev-ws", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")

        def take_ws2(pkg, ds, cols, rows):
            p = self.root / ("disp_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            return package_tables.import_table(ws2, pkg, ds, p, table=ds + "_d", why="invented disputed reversal")

        take_ws2("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
                 [["I1", "camera", "asset", "Camera", "Aster", ""]])
        take_ws2("accounting", "balances",
                 ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                 [["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "", ""]])
        tr_bind = take_ws2(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "reverses", "review", "note"],
            [
                ["T1", "sale-1", "", "", "camera", "whole", "Birch", "2090-04-05", "sale", "1000", "USD", "", "verified", ""],
                ["T2", "rev-disp", "", "", "camera", "whole", "Birch", "2090-04-07", "reversal", "1000", "USD", "sale-1", "disputed", ""],
            ],
        )
        req = self.request(start="2090-05-01", end="2090-05-31", interval="range")
        with_rev = financial_series.series(ws2, req)
        cam = with_rev["points"][0]["items"][0]
        self.assertEqual(cam["lifetime"]["state"], "unresolved_lifetime")
        self.assertIn("transfers_d/T2", {o["id"] for o in cam["lifetime"]["unresolved_origins"]})
        self.assertIn("transfers_d/T2", {o["id"] for o in with_rev["points"][0]["totals"]["assets"]["origins"]})
        self.assertIn("transfers_d/T2", {o["id"] for o in with_rev["provenance"]["inputs"]})
        self.assertEqual(with_rev["events"], [])
        owned.own(ws2, tr_bind["table"], why="retire disputed reversal to verify input_sha256 sensitivity")
        owned.write(ws2, tr_bind["table"], "retire", "T2", why="remove disputed reversal")
        without_rev = financial_series.series(ws2, req)
        self.assertNotEqual(with_rev["provenance"]["input_sha256"], without_rev["provenance"]["input_sha256"])


    def test_notes_and_constant_balances_block_stock_without_stale_fallback(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        binding = self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", "older usable balance"],
            ["B2", "2090-06-01", "camera", "USD", "500.00", "asset", "Aster", "", "latest notes balance"],
        ])
        latest = self.rowid("accounting", "balances", "B2")
        records.set_fences(self.ws, latest, ["notes"], why="mark latest invented balance as notes")
        result = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        point = result["points"][0]
        value = point["items"][0]["value"]
        self.assertEqual((value["state"], value["amount"], value["observation"]), ("unknown", None, latest))
        for measure in ("assets", "net"):
            total = point["totals"][measure]
            self.assertEqual((total["amount"], total["known_amount"], total["complete"], total["coverage_complete"]),
                             (None, None, False, False))
        finding = next(issue for issue in result["issues"] if issue["code"] == "value_evidence_required")
        self.assertEqual(finding["origin"]["id"], latest)

        records.set_fences(self.ws, latest, [], why="restore invented balance before constant test")
        package_tables.bind(
            self.ws, "accounting", "balances", binding["table"],
            constants={"balance": "500.00"}, why="supply invented balance through a binding constant",
        )
        constant = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        constant_point = constant["points"][0]
        self.assertEqual((constant_point["items"][0]["value"]["state"],
                          constant_point["items"][0]["value"]["amount"],
                          constant_point["items"][0]["value"]["observation"]), ("unknown", None, latest))
        for measure in ("assets", "net"):
            total = constant_point["totals"][measure]
            self.assertIsNone(total["amount"])
            self.assertFalse(total["coverage_complete"])
        self.assertIn("value_evidence_required", {issue["code"] for issue in constant["issues"]})

    def test_notes_and_constant_income_expense_rows_block_signed_flows(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        binding = self.transactions([
            ["N1", "2090-06-05", "operating", "USD", "100.00", "", "", "Employer", "usable income", "Pay",
             "income", "Aster", "", "income-usable"],
            ["N2", "2090-06-06", "operating", "USD", "-40.00", "", "", "Supplier", "usable expense", "Parts",
             "expense", "Aster", "", "expense-usable"],
            ["N3", "2090-06-07", "operating", "USD", "50.00", "", "", "Employer", "notes income", "Pay",
             "income", "Aster", "", "income-notes"],
        ])
        noted_id = self.rowid("accounting", "transactions", "N3")
        records.set_fences(self.ws, noted_id, ["notes"], why="mark invented income as notes")
        result = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        point = result["points"][0]
        self.assertEqual(len(point["flows"]), 3)
        by_id = {row["id"]: row for row in point["flows"]}
        self.assertIsNone(by_id[noted_id]["signed_amount"])
        self.assertEqual(by_id[self.rowid("accounting", "transactions", "N1")]["signed_amount"], "100.00")
        income = point["totals"]["income"]
        spending = point["totals"]["spending"]
        self.assertEqual((income["known_amount"], income["amount"], income["coverage_complete"]),
                         ("100.00", None, False))
        self.assertEqual((spending["known_amount"], spending["amount"], spending["coverage_complete"]),
                         ("40.00", "40.00", True), "a note about income says nothing of spending")
        finding = next(issue for issue in result["issues"] if issue["code"] == "invalid_flow_amount"
                       and issue["origin"]["id"] == noted_id)
        self.assertIn("notes", " ".join(finding["reasons"]))

        records.set_fences(self.ws, noted_id, [], why="restore invented income before constant test")
        package_tables.bind(
            self.ws, "accounting", "transactions", binding["table"],
            constants={"amount": "50.00"}, why="supply invented flows through a binding constant",
        )
        constant = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        constant_point = constant["points"][0]
        self.assertTrue(all(row["signed_amount"] is None for row in constant_point["flows"]))
        for measure in ("income", "spending"):
            total = constant_point["totals"][measure]
            self.assertEqual((total["known_amount"], total["amount"], total["complete"], total["coverage_complete"]),
                             (None, None, False, False))
        self.assertIn("invalid_flow_amount", {issue["code"] for issue in constant["issues"]})


    def test_constants_that_label_a_table_leave_its_amounts_usable(self):
        """The Accounting README's own examples: an account and a currency set once for a whole export."""
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        for dataset, columns, rows, constants in (
            ("balances", ["id", "date", "account", "balance", "owner"], [["B1", "2090-06-01", "camera", "500.00", "Aster"]],
             {"currency": "USD", "kind": "asset"}),
            ("transactions", ["id", "date", "amount", "kind", "owner"],
             [["N1", "2090-06-05", "100.00", "income", "Aster"], ["N2", "2090-06-06", "-40.00", "expense", "Aster"]],
             {"account": "Checking", "currency": "USD"}),
        ):
            path = self.root / f"{dataset}-export.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows([columns, *rows])
            package_tables.import_table(self.ws, "accounting", dataset, path, table=dataset + "_export",
                                        constants=constants, why="an export with no account or currency column")
        result = self.series(start="2090-06-01", end="2090-06-30", interval="range")
        totals_at = result["points"][0]["totals"]
        self.assertEqual({measure: (totals_at[measure]["amount"], totals_at[measure]["complete"])
                          for measure in ("assets", "net", "income", "spending")},
                         {"assets": ("500.00", True), "net": ("500.00", True), "income": ("100.00", True), "spending": ("40.00", True)})
        self.assertFalse({"value_evidence_required", "invalid_flow_amount"} & {issue["code"] for issue in result["issues"]})

    def test_a_note_or_an_old_unreadable_balance_leaves_other_totals_alone(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""], ["I2", "boat", "asset", "Boat", "Birch", ""]])
        self.balances([
            ["B1", "2088-01-01", "camera", "USD", "not a number", "asset", "Aster", "", "unreadable, long replaced"],
            ["B2", "2089-01-01", "camera", "USD", "90.00", "asset", "Aster", "", "a note, replaced"],
            ["B3", "2090-06-01", "camera", "USD", "100.00", "asset", "Aster", "", "the balance in use"],
            ["B4", "2090-06-02", "boat", "USD", "900.00", "asset", "Birch", "", "the boat's latest is a note"],
        ])
        for key in ("B2", "B4"):
            records.set_fences(self.ws, self.rowid("accounting", "balances", key), ["notes"], why="mark an invented balance as a note")
        point = self.series(start="2090-06-01", end="2090-06-30", interval="range")["points"][0]
        aster, birch = self.party(point, "Aster"), self.party(point, "Birch")
        self.assertEqual((aster["assets"]["amount"], aster["assets"]["coverage_complete"]), ("100.00", True))
        self.assertEqual((birch["assets"]["amount"], birch["assets"]["coverage_complete"]), (None, False))
        self.assertEqual((point["totals"]["assets"]["known_amount"], point["totals"]["assets"]["amount"]), ("100.00", None))


class DivorceSeriesAcceptanceTests(unittest.TestCase):
    def test_invented_baseline_to_current_lifecycle(self):
        fixture = json.loads((ROOT / "examples/divorce-case/finance_lifecycle.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            build = runpy.run_path(str(ROOT / "examples/divorce-case/finance_check.py"))["build"]
            ws = build(root, fixture)
            result = financial_series.series(ws, {
                "start": "2026-05-31", "end": "2026-08-31", "currency": "USD", "interval": "month",
                "scenario": "invented acceptance",
                "selected": {
                    "values": [],
                    "classifications": [
                        row["decision"] for row in fixture["datasets"]["financial-chronology"]["classifications"]
                    ],
                    "milestones": [fixture["expected"]["baseline"]["milestone"]],
                },
            })
        self.assertEqual([point["date"] for point in result["points"]], ["2026-05-31", "2026-06-30", "2026-07-31", "2026-08-31"])
        baseline, june, july, current = result["points"]
        marital = next(row for row in baseline["classifications"] if row["classification"] == "marital")
        self.assertEqual(
            (marital["assets"]["amount"], marital["debts"]["amount"], marital["net"]["amount"]),
            ("540000", "210000", "330000"),
        )
        nonmarital = next(row for row in baseline["classifications"] if row["classification"] == "nonmarital")
        self.assertEqual(nonmarital["assets"]["amount"], "100000")
        self.assertEqual(nonmarital["net"]["amount"], "100000")
        self.assertEqual(
            (baseline["totals"]["assets"]["amount"], baseline["totals"]["debts"]["amount"], baseline["totals"]["net"]["amount"]),
            ("640000", "210000", "430000"),
        )
        self.assertIsNone(baseline["totals"]["income"]["amount"])
        self.assertIsNone(baseline["totals"]["spending"]["amount"])

        petitioner_june = next(row for row in june["parties"] if row["party"] == "petitioner")
        self.assertEqual(petitioner_june["income"]["amount"], "6000")
        self.assertEqual(petitioner_june["spending"]["amount"], "1200")
        self.assertEqual(petitioner_june["spending"]["signed_amount"], "-1200")
        self.assertEqual(petitioner_june["income"]["transaction_ids"], ["income-2026-06"])
        self.assertEqual(petitioner_june["spending"]["transaction_ids"], ["expense-2026-06"])
        for point in (july, current):
            self.assertIsNone(point["totals"]["income"]["amount"])
            self.assertIsNone(point["totals"]["spending"]["amount"])
        self.assertNotIn("support-2026-07", _canonical(result["provenance"]))

        marker, = result["markers"]
        self.assertEqual(marker["date"], "2026-06-01")
        self.assertEqual(marker["milestone_kind"], "marital_breakdown")
        self.assertEqual(marker["point"], "2026-06-30")
        self.assertEqual(june["marker_ids"], [marker["id"]])
        self.assertEqual(
            [(event["event"], event.get("position_kind"), event["date"]) for event in result["events"]],
            [
                ("position", "proposal", "2026-06-15"),
                ("position", "agreement", "2026-07-01"),
                ("position", "order", "2026-07-15"),
                ("actual_transfer", None, "2026-08-15"),
            ],
        )
        transfer = result["events"][-1]
        self.assertEqual(transfer["transfer"], "transfer-checking-2026-08-15")
        self.assertEqual(transfer["amount"], "40000")
        self.assertEqual(transfer["point"], "2026-08-31")
        self.assertIsNotNone(transfer["origin"]["origin"])
        self.assertEqual(len(transfer["origin"]["source_sha256"]), 64)

        narrative = result["marriage"]
        self.assertEqual(narrative["phases"], [])
        movements = [(row["kind"], row["date"]) for row in narrative["transitions"]
                     if row["kind"] not in ("classification_change", "other")]
        self.assertEqual(movements, [("proposal", "2026-06-15"), ("instrument_entry", "2026-07-01"),
                                     ("instrument_entry", "2026-07-15"), ("actual_transfer", "2026-08-15")])
        performance = next(row for row in narrative["transitions"] if row["kind"] == "actual_transfer")
        self.assertEqual((performance["amount"], performance["currency"], performance["party"]), ("40000", "USD", "respondent"))
        self.assertEqual(performance["provenance"], [transfer["origin"]])
        self.assertEqual(performance["references"], transfer["references"])
        checking_lane = next(lane["id"] for lane in narrative["lanes"] if lane["member"] == "checking" and lane["party"] == "respondent")
        observed = narrative["points"][-1]["values"][checking_lane]
        self.assertEqual((observed["amount"], observed["observation_dates"]), ("40000", ["2026-08-15"]))

        observed = {row["party"]: row for row in current["parties"]}
        self.assertEqual(
            (observed["petitioner"]["assets"]["amount"], observed["petitioner"]["net"]["amount"]),
            ("100000", "100000"),
        )
        self.assertEqual(
            (observed["respondent"]["assets"]["amount"], observed["respondent"]["debts"]["amount"], observed["respondent"]["net"]["amount"]),
            ("40000", "10000", "30000"),
        )
        self.assertEqual(
            (observed["joint"]["assets"]["amount"], observed["joint"]["debts"]["amount"], observed["joint"]["net"]["amount"]),
            ("500000", "200000", "300000"),
        )
        stable_petitioner = next(row for row in current["stable_parties"] if row["party"] == "petitioner")
        self.assertEqual(stable_petitioner["assets"]["amount"], "140000")
        checking = next(item for item in current["items"] if item["item"] == "checking")
        self.assertEqual(checking["stable_owner"], "petitioner")
        self.assertEqual(checking["observed_owner"], "respondent")
        self.assertEqual(checking["party"], "respondent")
        self.assertEqual(checking["value"]["date"], "2026-08-15")
        self.assertNotIn("operating", {item["item"] for item in current["items"]})
        self.assertNotIn("support-account", {item["item"] for item in current["items"]})


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
