"""Financial Chronology projections over invented equipment-cooperative records."""
import csv
from decimal import Decimal, localcontext
import json
from pathlib import Path
import tempfile
import unittest

from collator import ROOT, financial_chronology as finance, owned, package_tables, packages, records, workspace
from _helpers import TempCache


class FinancialChronologyTests(unittest.TestCase):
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

    def take(self, package, dataset, headings, rows, name=None):
        path = self.root / ((name or dataset) + ".csv")
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headings)
            writer.writerows(rows)
        result = package_tables.import_table(
            self.ws, package, dataset, path, table=dataset + "_rows", why="invented projection fixture",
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

    def classifications(self, rows):
        return self.take(
            "financial-chronology", "classifications",
            ["id", "decision", "item", "component", "classification", "posture", "asserted_by", "date",
             "reason", "reviewer", "review"], rows,
        )

    def positions(self, rows):
        return self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note"], rows,
        )

    def allocations(self, rows):
        return self.take(
            "financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency", "note"],
            rows,
        )

    def transfers(self, rows):
        return self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "note"], rows,
        )

    def milestones(self, rows):
        return self.take(
            "financial-chronology", "milestones",
            ["id", "milestone", "date", "kind", "asserted_by", "posture", "note"], rows,
        )

    def rowid(self, package, dataset, key):
        return self.tables[(package, dataset)] + "/" + key

    def request(self, *, values=(), classes=(), milestones=(), position=None, currency="USD", as_of="2090-06-30", **extra):
        return {
            "as_of": as_of,
            "currency": currency,
            "position": position,
            "selected": {"values": list(values), "classifications": list(classes), "milestones": list(milestones)},
            **extra,
        }

    def project(self, **kwargs):
        return finance.project(self.ws, self.request(**kwargs))

    def item(self, result, item):
        return next(row for row in result["items"] if row["item"] == item)

    def total(self, result, measure, **wanted):
        return next(
            row for row in result["totals"][measure]
            if all(row.get(key) == value for key, value in wanted.items())
        )

    def test_snapshot_exact_totals_positions_allocations_and_actual_transfers(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", "studio equipment"],
            ["I2", "sensor", "asset", "Sensor", "Aster", ""],
            ["I3", "loan", "debt", "Equipment loan", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "90.00", "asset", "Aster", "First Bank", "opening"],
            ["B2", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "First Bank", "selected"],
            ["B3", "2090-07-01", "camera", "USD", "999.00", "asset", "Aster", "First Bank", "later"],
            ["B4", "2090-05-01", "sensor", "USD", "0.20", "asset", "Aster", "First Bank", ""],
            ["B5", "2090-05-01", "loan", "USD", "40.00", "liability", "Aster", "Example Lender", ""],
        ])
        self.classifications([
            ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "", "R1", "checked"],
            ["C2", "class-sensor", "sensor", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "", "R1", "checked"],
            ["C3", "class-loan", "loan", "whole", "financing", "asserted", "Aster", "2090-05-02", "", "", ""],
        ])
        self.positions([
            ["P1", "position-proposal", "2090-05-03", "proposed", "Aster", "1", "", "first proposal"],
            ["P2", "position-instrument", "2090-05-04", "ordered", "", "1", "", "reviewed instrument"],
        ])
        self.allocations([
            ["A1", "allocation-proposal", "position-proposal", "camera", "whole", "Aster", "", "30.00", "USD", ""],
            ["A2", "allocation-camera-a", "position-instrument", "camera", "whole", "Aster", "0.25", "", "", ""],
            ["A3", "allocation-camera-b", "position-instrument", "camera", "whole", "Birch", "0.25", "", "", ""],
            ["A4", "allocation-sensor-b", "position-instrument", "sensor", "whole", "Birch", "1.00", "", "", ""],
        ])
        self.transfers([
            ["T1", "transfer-proposal", "position-proposal", "allocation-proposal", "camera", "whole", "Aster",
             "2090-05-10", "payment", "5.00", "USD", ""],
            ["T2", "transfer-instrument", "position-instrument", "allocation-camera-b", "camera", "whole", "Birch",
             "2090-05-11", "payment", "2.50", "USD", ""],
        ])
        self.milestones([
            ["M1", "milestone-review", "2090-05-02", "review", "Reviewer", "agreed", "invented milestone"],
        ])
        request = self.request(
            classes=["class-camera", "class-sensor", "class-loan"],
            milestones=["milestone-review"], position="position-instrument", scenario="reviewed example",
        )
        before = self.ws.records_log.read_bytes()
        result = finance.project(self.ws, request)
        self.assertEqual(finance.project(self.ws, request), result)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        json.dumps(result, allow_nan=False)

        self.assertEqual(result["schema"], "factualfilings.finance-chronology/0.1")
        self.assertEqual(result["calculator"], {"id": "financial-chronology", "version": "0.2.0"})
        self.assertEqual(result["request"]["selected"]["values"], [])
        self.assertEqual(result["selection"]["position"], "position-instrument")
        self.assertEqual(result["selection"]["milestones"], ["milestone-review"])
        self.assertEqual(self.item(result, "camera")["value"], {
            "amount": "100.00", "currency": "USD", "date": "2090-05-01",
            "observation": self.rowid("accounting", "balances", "B2"),
            "basis": "accounting_as_of", "state": "known",
        })
        self.assertEqual(len(self.item(result, "camera")["value_observations"]), 2)
        self.assertNotIn(
            self.rowid("accounting", "balances", "B3"),
            [entry["id"] for entry in result["provenance"]["inputs"]],
        )

        assets = self.total(
            result, "values", party="Aster", kind="asset", classification="operating",
            classification_posture="reviewed", currency="USD",
        )
        self.assertEqual((assets["amount"], assets["known_amount"], assets["complete"]), ("100.20", "100.20", True))
        self.assertEqual(assets["known_count"], 2)
        debt = self.total(result, "values", kind="debt", classification="financing")
        self.assertEqual(debt["amount"], "40.00")
        self.assertNotIn("net", assets)

        proposed = self.total(
            result, "allocations", position="position-proposal", position_kind="proposed",
            party="Aster", component="whole",
        )
        ordered_a = self.total(
            result, "allocations", position="position-instrument", position_kind="ordered",
            party="Aster", component="whole",
        )
        ordered_b = self.total(
            result, "allocations", position="position-instrument", position_kind="ordered",
            party="Birch", component="whole",
        )
        self.assertEqual(proposed["amount"], "30.00")
        self.assertEqual(ordered_a["amount"], "25.0000")
        self.assertEqual(ordered_b["amount"], "25.2000")
        remainder = next(
            row for row in result["remainders"]
            if row["position"] == "position-instrument" and row["item"] == "camera"
        )
        self.assertEqual(remainder["share"], "0.50")
        self.assertEqual(remainder["unallocated_share"], "0.50")
        self.assertEqual(remainder["allocated_amount"], "50.0000")
        self.assertEqual(remainder["unallocated_amount"], "50.0000")

        actual_proposed = self.total(
            result, "actual_transfers", position="position-proposal", transfer_kind="payment", party="Aster",
        )
        actual_ordered = self.total(
            result, "actual_transfers", position="position-instrument", transfer_kind="payment", party="Birch",
        )
        self.assertEqual(actual_proposed["amount"], "5.00")
        self.assertEqual(actual_ordered["amount"], "2.50")
        self.assertEqual(remainder["unallocated_amount"], "50.0000", "actual transfers do not apply themselves to allocations")
        self.assertEqual(result["coverage"]["accounting_as_of"]["reconciliation"]["status"], "ledger-only")
        self.assertEqual(result["coverage"]["not_projected_datasets"], [])
        self.assertIn("accounting.transactions", result["coverage"]["projected_datasets"])
        self.assertIn("financial-chronology.obligation_terms", result["coverage"]["projected_datasets"])
        self.assertIn("financial-chronology.claim_amounts", result["coverage"]["projected_datasets"])
        self.assertEqual(result["obligations"]["schema"], "factualfilings.finance-obligations/0.1")
        milestone = next(e for e in result["events"] if e["event"] == "milestone")
        self.assertTrue(milestone["selected"])
        self.assertTrue(all(e["date"] <= "2090-06-30" for e in result["events"]))
        self.assertTrue(result["provenance"]["record_head"]["changes"] > 0)
        self.assertEqual(len(result["provenance"]["input_sha256"]), 64)
        self.assertTrue(all(len(s["sha256"]) == 64 for s in result["provenance"]["sources"]))
        selected_origin = next(
            o for o in result["provenance"]["inputs"]
            if o["dataset"] == "balances" and o["id"] == self.rowid("accounting", "balances", "B2")
        )
        self.assertTrue(selected_origin["origin"].endswith("#row:2"))
        self.assertIsNotNone(selected_origin["source_sha256"])

    def test_exact_decimal_totals_and_share_products_ignore_ambient_context(self):
        huge = "1000000000000000000000000000000000000000.01"
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "sensor", "asset", "Sensor", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", huge, "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "sensor", "USD", "0.02", "asset", "Aster", "", ""],
        ])
        self.positions([["P1", "position-1", "2090-05-02", "proposed", "Aster", "1", "", ""]])
        self.allocations([
            ["A1", "allocation-1", "position-1", "sensor", "whole", "Birch", "0.10", "", "", ""],
        ])
        with localcontext() as ctx:
            ctx.prec = 5
            result = self.project()
        total = self.total(result, "values", party="Aster", kind="asset", classification=None)
        self.assertEqual(total["amount"], "1000000000000000000000000000000000000000.03")
        allocation = result["allocations"][0]
        self.assertEqual(allocation["projected_amount"], "0.0020")
        self.assertEqual(result["remainders"][0]["unallocated_amount"], "0.0180")

    def test_competing_and_tied_values_require_explicit_choices(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "sensor", "asset", "Sensor", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "10.00", "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "camera", "USD", "20.00", "asset", "Aster", "", "equal tie"],
            ["B3", "2090-05-01", "camera", "USD", "20.00", "asset", "Aster", "", "equal tie"],
            ["B4", "2090-05-01", "sensor", "USD", "20.00", "asset", "Aster", "", "competing"],
            ["B5", "2090-05-01", "sensor", "USD", "25.00", "asset", "Aster", "", "competing"],
        ])
        unresolved = self.project()
        self.assertEqual(self.item(unresolved, "camera")["value"]["state"], "unresolved")
        self.assertIsNone(self.item(unresolved, "camera")["value"]["amount"])
        self.assertEqual(self.item(unresolved, "sensor")["value"]["state"], "unresolved")
        total = self.total(unresolved, "values", party="Aster", kind="asset")
        self.assertEqual((total["amount"], total["known_amount"], total["unknown_count"]), (None, None, 2))
        tied = [issue for issue in unresolved["issues"] if issue["code"] == "tied_values"]
        self.assertEqual(len(tied), 4)
        self.assertTrue(all(not issue["resolved"] for issue in tied))

        b2 = self.rowid("accounting", "balances", "B2")
        b3 = self.rowid("accounting", "balances", "B3")
        b5 = self.rowid("accounting", "balances", "B5")
        selected = self.project(values=[b2, b5])
        self.assertEqual(self.item(selected, "camera")["value"]["amount"], "20.00")
        self.assertEqual(self.item(selected, "sensor")["value"]["amount"], "25.00")
        self.assertEqual(self.total(selected, "values", party="Aster")["amount"], "45.00")
        self.assertTrue(all(v["basis"] == "request" for v in selected["selection"]["values"]))
        self.assertTrue(all(issue["resolved"] for issue in selected["issues"] if issue["code"] == "tied_values"))
        camera_observations = self.item(selected, "camera")["value_observations"]
        self.assertEqual([o["selected"] for o in camera_observations], [False, True, False])
        with self.assertRaises(finance.ProjectionError) as caught:
            self.project(values=[b2, b3])
        self.assertEqual(caught.exception.code, "conflicting_value_selection")
        with self.assertRaises(finance.ProjectionError) as caught:
            self.project(values=["balances_rows/not-visible"])
        self.assertEqual(caught.exception.code, "invalid_value_selection")

    def test_missing_zero_and_unknown_values_are_never_interchangeable(self):
        self.items([
            ["I1", "zero", "asset", "Zero balance", "Aster", ""],
            ["I2", "missing", "asset", "No observation", "Aster", ""],
            ["I3", "unknown", "asset", "Unreadable latest value", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-05-01", "zero", "USD", "0.00", "asset", "Aster", "", ""],
            ["B2", "2090-01-01", "unknown", "USD", "7.00", "asset", "Aster", "", "earlier"],
            ["B3", "2090-05-01", "unknown", "USD", "not a number", "asset", "Aster", "", "unreadable"],
        ])
        result = self.project()
        self.assertEqual(self.item(result, "zero")["value"]["state"], "known")
        self.assertEqual(self.item(result, "zero")["value"]["amount"], "0")
        self.assertEqual(self.item(result, "missing")["value"]["state"], "missing")
        self.assertIsNone(self.item(result, "missing")["value"]["amount"])
        self.assertEqual(self.item(result, "unknown")["value"]["state"], "unresolved")
        self.assertIsNone(self.item(result, "unknown")["value"]["amount"])
        total = self.total(result, "values", party="Aster", kind="asset")
        self.assertEqual((total["known_amount"], total["amount"]), ("0", None))
        self.assertEqual((total["known_count"], total["unknown_count"], total["complete"]), (1, 2, False))

        unreadable = self.rowid("accounting", "balances", "B3")
        explicit = self.project(values=[unreadable])
        self.assertEqual(self.item(explicit, "unknown")["value"]["state"], "unknown")
        self.assertEqual(self.item(explicit, "unknown")["value"]["observation"], unreadable)
        self.assertIsNone(self.item(explicit, "unknown")["value"]["amount"])
        self.assertEqual(self.item(explicit, "unknown")["value_observations"][0]["amount"], "7.00")

    def test_classification_selection_and_posture_stay_explicit_and_separate(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "sensor", "asset", "Sensor", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "sensor", "USD", "20.00", "asset", "Aster", "", ""],
        ])
        self.classifications([
            ["C1", "class-asserted", "camera", "whole", "operating", "asserted", "Aster", "2090-05-01", "", "", ""],
            ["C2", "class-reviewed", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "", "R1", "checked"],
            ["C3", "class-sensor", "sensor", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "", "R1", "checked"],
            ["C4", "class-component", "camera", "lens", "optics", "asserted", "Aster", "2090-05-01", "", "", ""],
        ])
        unselected = self.project()
        self.assertEqual(self.item(unselected, "camera")["classification_state"], "unselected")
        self.assertIsNone(self.item(unselected, "camera")["classification"])
        self.assertEqual(len(self.item(unselected, "camera")["classification_observations"]), 3)
        self.assertEqual(self.total(unselected, "values", classification=None)["amount"], "30.00")
        competing = next(issue for issue in unselected["issues"] if issue["code"] == "competing_classifications")
        self.assertFalse(competing["resolved"])
        self.assertEqual(competing["decisions"], ["class-asserted", "class-reviewed"])

        selected = self.project(classes=["class-asserted", "class-sensor", "class-component"])
        asserted = self.total(selected, "values", classification="operating", classification_posture="asserted")
        reviewed = self.total(selected, "values", classification="operating", classification_posture="reviewed")
        self.assertEqual(asserted["amount"], "10.00")
        self.assertEqual(reviewed["amount"], "20.00")
        component = next(
            o for o in self.item(selected, "camera")["classification_observations"] if o["decision"] == "class-component"
        )
        self.assertTrue(component["selected"])
        self.assertEqual(self.item(selected, "camera")["classification"]["decision"], "class-asserted")
        with self.assertRaises(finance.ProjectionError) as caught:
            self.project(classes=["class-asserted", "class-reviewed"])
        self.assertEqual(caught.exception.code, "conflicting_classification_selection")

    def test_disallowed_review_keeps_the_assertion_but_cannot_classify_any_total(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", ""]])
        statuses = ["rejected", "pending", "disputed", "unreviewed", "assumed", "unknown-review"]
        self.classifications([
            ["C" + str(index), review, "camera", "whole", "operating", "reviewed", "Aster",
             "2090-05-01", "", "R1", review] for index, review in enumerate(statuses)
        ] + [["C9", "valid", "camera", "whole", "inventory", "agreed", "Aster", "2090-05-01", "", "", ""]])
        self.positions([["P1", "instrument", "2090-05-03", "order", "", "1", "", "Invented order"]])
        self.allocations([["A1", "award", "instrument", "camera", "whole", "Birch", "1", "", "", ""]])
        self.transfers([["T1", "move", "instrument", "award", "camera", "whole", "Birch",
                         "2090-05-15", "payment", "1.00", "USD", ""]])
        for review in statuses:
            with self.subTest(review=review):
                result = self.project(classes=[review], position="instrument")
                item = self.item(result, "camera")
                self.assertIsNone(item["classification"])
                selected, = [row for row in item["classification_observations"] if row["selected"]]
                self.assertEqual((selected["decision"], selected["review"]), (review, review))
                for key in ("values", "net", "allocations", "actual_transfers"):
                    self.assertTrue(result["totals"][key])
                    self.assertTrue(all(row["classification"] is None for row in result["totals"][key]))
                self.assertEqual(self.total(result, "values", classification=None)["amount"], "10.00")
                self.assertIsNone(result["allocations"][0]["classification_decision"])
                self.assertIsNone(result["transfers"][0]["classification_decision"])
                self.assertIn("classification_review_required", {row["code"] for row in result["issues"]})
                self.assertFalse(next(row for row in result["issues"] if row["code"] == "competing_classifications")["resolved"])
        accepted = self.project(classes=["valid"])
        self.assertEqual(self.total(accepted, "values", classification="inventory")["amount"], "10.00")

    def test_disputed_terms_and_payments_remain_visible_but_never_count_as_accepted(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-05-01", "camera", "USD", "100", "asset", "Aster", "", ""]])
        self.positions([["P1", "order", "2090-05-03", "order", "", "1", "", "Invented order"]])
        self.take("financial-chronology", "allocations",
                  ["id", "allocation", "position", "item", "component", "party", "share", "review"], [
                      ["A1", "ok", "order", "camera", "whole", "Birch", "0.25", "reviewed"],
                      ["A2", "question", "order", "camera", "whole", "Birch", "0.75", "disputed"],
                  ])
        self.take("financial-chronology", "transfers",
                  ["id", "transfer", "position", "item", "component", "party", "date", "kind", "amount", "currency", "review"], [
                      ["T1", "paid", "order", "camera", "whole", "Birch", "2090-05-04", "payment", "25", "USD", "verified"],
                      ["T2", "claimed", "order", "camera", "whole", "Birch", "2090-05-05", "payment", "75", "USD", "pending"],
                  ])
        result = self.project(position="order")
        blocked, = [a for a in result["allocations"] if not a["review_eligible"]]
        self.assertEqual((blocked["review"], blocked["share"], blocked["projected_amount"]), ("disputed", "0.75", None))
        remainder, = result["remainders"]
        self.assertIsNone(remainder["unallocated_share"])
        self.assertIsNone(remainder["unallocated_amount"])
        self.assertEqual(remainder["state"], "partial")
        payment, = [t for t in result["transfers"] if not t["review_eligible"]]
        self.assertEqual((payment["transfer"], payment["amount"], payment["review"]), ("claimed", "75", "pending"))
        disputed, = [e for e in result["events"] if e.get("transfer") == "claimed"]
        self.assertFalse(disputed["review_eligible"])
        awarded, = result["totals"]["allocations"]
        paid, = result["totals"]["actual_transfers"]
        self.assertEqual((awarded["amount"], paid["amount"]), ("25.00", "25"))
        self.assertEqual(paid["transfers"], ["paid"])
        self.assertTrue({"transfer_review_required", "allocation_review_required"} <= {i["code"] for i in result["issues"]})

    def test_currencies_are_separate_and_cross_currency_selection_is_refused(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "camera", "EUR", "20.00", "asset", "Aster", "", ""],
        ])
        usd = self.project(currency="USD")
        self.assertEqual(self.item(usd, "camera")["value"]["amount"], "10.00")
        self.assertEqual(self.total(usd, "values")["amount"], "10.00")
        eur_observation = next(o for o in self.item(usd, "camera")["value_observations"] if o["currency"] == "EUR")
        self.assertFalse(eur_observation["selected"])
        self.assertFalse(eur_observation["in_request_currency"])
        self.assertIn("currency_separated", {issue["code"] for issue in usd["issues"]})

        eur = self.project(currency="EUR")
        self.assertEqual(self.item(eur, "camera")["value"]["amount"], "20.00")
        self.assertEqual(self.total(eur, "values")["currency"], "EUR")
        with self.assertRaises(finance.ProjectionError) as caught:
            self.project(currency="USD", values=[self.rowid("accounting", "balances", "B2")])
        self.assertEqual(caught.exception.code, "currency_mismatch")
        request = self.request()
        del request["currency"]
        with self.assertRaises(finance.ProjectionError) as caught:
            finance.project(self.ws, request)
        self.assertEqual(caught.exception.code, "currency_required")

    def test_unallocated_unknown_and_overallocated_remainders_are_not_assigned(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "missing", "asset", "Missing value", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""],
        ])
        self.positions([
            ["P1", "position-partial", "2090-05-02", "proposed", "Aster", "1", "", ""],
            ["P2", "position-excess", "2090-05-03", "proposed", "Aster", "1", "", ""],
        ])
        self.allocations([
            ["A1", "allocation-half", "position-partial", "camera", "whole", "Aster", "0.50", "", "", ""],
            ["A2", "allocation-unknown", "position-partial", "camera", "whole", "Birch", "", "", "", ""],
            ["A3", "allocation-missing", "position-partial", "missing", "whole", "Aster", "", "10.00", "USD", ""],
            ["A4", "allocation-excess-a", "position-excess", "camera", "whole", "Aster", "0.75", "", "", ""],
            ["A5", "allocation-excess-b", "position-excess", "camera", "whole", "Birch", "0.50", "", "", ""],
        ])
        result = self.project()
        partial = next(r for r in result["remainders"] if r["position"] == "position-partial" and r["item"] == "camera")
        self.assertEqual(partial["known_allocated_amount"], "50.0000")
        self.assertIsNone(partial["allocated_amount"])
        self.assertIsNone(partial["unallocated_amount"])
        self.assertIsNone(partial["share"])
        self.assertEqual(partial["unknown_allocations"], 1)
        unknown_allocation = next(a for a in result["allocations"] if a["allocation"] == "allocation-unknown")
        self.assertIsNone(unknown_allocation["projected_amount"])
        missing = next(r for r in result["remainders"] if r["item"] == "missing")
        self.assertEqual(missing["known_allocated_amount"], "10.00")
        self.assertIsNone(missing["unallocated_amount"])

        excess = next(r for r in result["remainders"] if r["position"] == "position-excess")
        self.assertEqual(excess["share"], "1.25")
        self.assertEqual(excess["unallocated_share"], "-0.25")
        self.assertEqual(excess["unallocated_amount"], "-25.0000")
        self.assertIn("overallocated", {issue["code"] for issue in result["issues"]})

    def test_value_totals_use_the_selected_balance_owner(self):
        self.take("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "disposed"],
                  [["I1", "camera", "asset", "Camera", "Original owner", "2090-07-10"]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "10.00", "asset", "", "", "owner not stated"],
            ["B2", "2090-05-01", "camera", "USD", "12.00", "asset", "Current owner", "", "selected"],
        ])
        result = self.project()
        item = self.item(result, "camera")
        self.assertEqual(item["owner"], item["stable_owner"])
        self.assertEqual((item["stable_owner"], item["observed_owner"], item["party"], item["party_basis"]),
                         ("Original owner", "Current owner", "Current owner", "balance_owner"))
        self.assertEqual(item["value"]["observation"], self.rowid("accounting", "balances", "B2"))
        self.assertEqual(item["value"]["date"], "2090-05-01")
        total = self.total(result, "values", party="Current owner", kind="asset")
        self.assertEqual(total["amount"], "12.00")
        self.assertEqual(total["party_basis"], "balance_owner")
        self.assertFalse([row for row in result["totals"]["values"] if row["party"] == "Original owner"])
        earlier = self.item(self.project(values=[self.rowid("accounting", "balances", "B1")]), "camera")
        self.assertEqual((earlier["observed_owner"], earlier["party"], earlier["party_basis"]), (None, None, "balance_owner"))
        missing = self.item(self.project(as_of="2089-12-31"), "camera")
        self.assertEqual((missing["observed_owner"], missing["party"], missing["party_basis"]), (None, "Original owner", "item_owner"))
        disposed = self.item(self.project(as_of="2090-07-10"), "camera")
        self.assertIsNone(disposed["value"]["observation"])
        self.assertEqual((disposed["observed_owner"], disposed["party"], disposed["party_basis"]), (None, "Original owner", "item_owner"))

    def test_position_event_keeps_stated_dates(self):
        self.take("financial-chronology", "positions", ["id", "position", "date", "kind", "effective", "termination"],
                  [["P1", "lease", "2090-03-04", "agreement", "2090-03-10", "2090-07-12"]])
        result = self.project()
        position, = result["positions"]
        event, = result["events"]
        for row in (position, event):
            self.assertEqual((row["date"], row["effective"], row["termination"]), ("2090-03-04", "2090-03-10", "2090-07-12"))

    def test_future_position_allocations_do_not_change_earlier_snapshots(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", ""],
        ])
        position_binding = self.positions([
            ["P1", "position-current", "2090-05-01", "proposed", "Aster", "1", "", ""],
        ])
        allocation_binding = self.allocations([
            ["A1", "allocation-current", "position-current", "camera", "whole", "Aster", "1.00", "", "", ""],
            ["A2", "allocation-orphan", "position-orphan", "camera", "whole", "Birch", "", "2.00", "USD", ""],
        ])
        owned.own(self.ws, position_binding["table"], why="maintain invented positions")
        owned.own(self.ws, allocation_binding["table"], why="maintain invented allocations")
        first = self.project(as_of="2090-05-31")
        orphan = next(issue for issue in first["issues"] if issue.get("position") == "position-orphan")
        self.assertEqual(orphan["code"], "orphan_position")
        owned.write(
            self.ws, position_binding["table"], "add", "P2",
            {"position": "position-future", "date": "2090-06-01", "kind": "ordered", "version": "1"},
            why="add future invented position",
        )
        owned.write(
            self.ws, allocation_binding["table"], "add", "A3",
            {"allocation": "allocation-future", "position": "position-future", "item": "camera",
             "component": "whole", "party": "Birch", "share": "0.50"},
            why="add future invented allocation",
        )
        second = self.project(as_of="2090-05-31")
        self.assertEqual(second["provenance"]["input_sha256"], first["provenance"]["input_sha256"])
        self.assertEqual(second["positions"], first["positions"])
        self.assertEqual(second["allocations"], first["allocations"])
        self.assertEqual(second["remainders"], first["remainders"])
        self.assertEqual(second["issues"], first["issues"])
        self.assertNotIn("position-future", json.dumps(second["events"]))
        self.assertNotIn("allocation-future", json.dumps(second["provenance"]["inputs"]))

    def test_explicit_future_milestone_does_not_admit_other_future_events(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "current"],
            ["B2", "2090-06-01", "camera", "USD", "99.00", "asset", "Aster", "", "future"],
        ])
        self.milestones([
            ["M1", "milestone-current", "2090-05-15", "review", "Reviewer", "agreed", ""],
            ["M2", "milestone-breakdown", "2090-06-01", "breakdown", "Reviewer", "reviewed", "explicit baseline input"],
            ["M3", "milestone-unrelated", "2090-06-02", "review", "Reviewer", "asserted", "unrelated future"],
        ])
        self.classifications([
            ["C1", "class-current", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-01", "", "", ""],
            ["C2", "class-future", "camera", "whole", "stored", "asserted", "Aster", "2090-06-01", "", "", ""],
        ])
        self.transfers([
            ["T1", "transfer-current", "", "", "camera", "whole", "Aster", "2090-05-10", "payment", "1.00", "USD", ""],
            ["T2", "transfer-future", "", "", "camera", "whole", "Aster", "2090-06-01", "payment", "9.00", "USD", ""],
        ])
        result = self.project(as_of="2090-05-31", milestones=["milestone-breakdown"], classes=["class-current"])
        selected = next(e for e in result["events"] if e.get("milestone") == "milestone-breakdown")
        self.assertEqual(selected["date"], "2090-06-01")
        self.assertTrue(selected["selected"])
        self.assertTrue(selected["after_as_of"])
        self.assertEqual(result["selection"]["milestone_date_rule"], "only explicitly selected milestones may follow as_of")
        future_events = [e for e in result["events"] if e["date"] > "2090-05-31"]
        self.assertEqual([e["id"] for e in future_events], [selected["id"]])
        self.assertEqual(self.item(result, "camera")["value"]["amount"], "10.00")
        self.assertEqual(len(result["transfers"]), 1)
        provenance_ids = [entry["id"] for entry in result["provenance"]["inputs"]]
        self.assertIn(self.rowid("financial-chronology", "milestones", "M2"), provenance_ids)
        for key in ("M3", "B2", "C2", "T2"):
            self.assertNotIn(self.rowid("financial-chronology" if key[0] in "MCT" else "accounting", {
                "M": "milestones", "C": "classifications", "T": "transfers", "B": "balances",
            }[key[0]], key), provenance_ids)

    def test_withheld_candidate_makes_visible_item_value_unresolved(self):
        self.items([["I1", "camera", "asset", "Visible Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "withheld value"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        balance_id = self.rowid("accounting", "balances", "B1")
        records.set_fences(self.ws, balance_id, ["restricted"], why="withhold invented value from assistant")
        result = self.project(boundary="ai")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["coverage"]["datasets"]["accounting.balances"]["withheld"], 1)
        value = self.item(result, "camera")["value"]
        self.assertEqual(value["state"], "unresolved_withheld")
        self.assertIsNone(value["amount"])
        self.assertTrue(value["withheld_coverage"])
        issue = next(issue for issue in result["issues"] if issue["code"] == "value_coverage_withheld")
        self.assertEqual(issue["item"], "camera")

    def test_later_withheld_balance_posting_and_transfer_do_not_change_earlier_snapshot(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        balance = self.balances([["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", "current"]])
        posting = self.take(
            "accounting", "transactions",
            ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
             "category", "kind", "owner", "affidavit_line", "transaction_id"],
            [["N1", "2090-05-02", "operating", "USD", "5.00", "", "", "Inventor", "current", "", "income",
              "Aster", "", "current-income"]],
        )
        transfer = self.transfers([
            ["T1", "transfer-current", "", "", "camera", "whole", "Aster", "2090-05-03", "payment", "1.00", "USD", ""],
        ])
        for binding in (balance, posting, transfer):
            owned.own(self.ws, binding["table"], why="maintain invented dated rows")
        workspace.set_fence_policy(self.ws.root, "financial", [])
        before = self.project(as_of="2090-06-30", boundary="ai")
        self.assertEqual(self.item(before, "camera")["value"]["amount"], "100.00")

        owned.write(self.ws, balance["table"], "add", "B2", {
            "date": "2090-07-01", "account": "camera", "currency": "USD", "balance": "900.00", "kind": "asset",
            "owner": "Aster", "description": "future restricted balance canary",
        }, why="add future invented balance")
        owned.write(self.ws, posting["table"], "add", "N2", {
            "date": "2090-07-02", "account": "operating", "currency": "USD", "amount": "500.00",
            "payee": "Future Inventor", "description": "future restricted posting canary", "kind": "income",
            "owner": "Aster", "transaction_id": "future-income",
        }, why="add future invented posting")
        owned.write(self.ws, transfer["table"], "add", "T2", {
            "transfer": "transfer-future", "item": "camera", "component": "whole", "party": "Aster",
            "date": "2090-07-03", "kind": "payment", "amount": "200.00", "currency": "USD",
            "note": "future restricted transfer canary",
        }, why="add future invented transfer")
        future_ids = [self.rowid("accounting", "balances", "B2"), self.rowid("accounting", "transactions", "N2"),
                      self.rowid("financial-chronology", "transfers", "T2")]
        for rid in future_ids:
            records.set_fences(self.ws, rid, ["restricted"], why="withhold future invented row")

        after = self.project(as_of="2090-06-30", boundary="ai")
        for key in ("items", "transfers", "totals", "events", "issues", "coverage"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["provenance"]["input_sha256"], before["provenance"]["input_sha256"])
        self.assertNotEqual(after["provenance"]["record_head"], before["provenance"]["record_head"])
        serialized = json.dumps(after)
        for private in (*future_ids, "future restricted balance canary", "future restricted posting canary",
                        "future restricted transfer canary"):
            self.assertNotIn(private, serialized)

        later = self.project(as_of="2090-07-31", boundary="ai")
        for dataset in ("accounting.balances", "accounting.transactions", "financial-chronology.transfers"):
            self.assertEqual(later["coverage"]["datasets"][dataset]["withheld"], 1, dataset)
        self.assertEqual(later["coverage"]["accounting_as_of"]["coverage"]["withheld"], 1)
        self.assertEqual(self.item(later, "camera")["value"]["state"], "unresolved_withheld")
        self.assertGreaterEqual(later["coverage"]["unknowns"]["item_values"], 1)

    def test_negative_whole_overallocation_uses_the_value_sign(self):
        self.items([["I1", "loan", "debt", "Negative loan balance", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "loan", "USD", "-100.00", "liability", "Aster", "", ""],
        ])
        self.positions([
            ["P1", "position-partial", "2090-05-02", "proposed", "Aster", "1", "", ""],
            ["P2", "position-excess", "2090-05-03", "proposed", "Aster", "1", "", ""],
        ])
        self.allocations([
            ["A1", "allocation-partial", "position-partial", "loan", "whole", "Aster", "", "-60.00", "USD", ""],
            ["A2", "allocation-excess", "position-excess", "loan", "whole", "Aster", "", "-125.00", "USD", ""],
        ])
        result = self.project()
        partial = next(row for row in result["remainders"] if row["position"] == "position-partial")
        excess = next(row for row in result["remainders"] if row["position"] == "position-excess")
        self.assertEqual(partial["allocated_amount"], "-60.00")
        self.assertEqual(partial["unallocated_amount"], "-40.00")
        self.assertEqual(excess["allocated_amount"], "-125.00")
        self.assertEqual(excess["unallocated_amount"], "25.00")
        overallocated = [issue for issue in result["issues"] if issue["code"] == "overallocated"]
        self.assertFalse([issue for issue in overallocated if issue.get("position") == "position-partial"])
        self.assertTrue([issue for issue in overallocated if issue.get("position") == "position-excess"])

    def test_net_totals_positive_negative_zero_and_unknown(self):
        self.items([
            ["I1", "positive-asset", "asset", "Positive asset", "Aster", ""],
            ["I2", "positive-debt", "debt", "Positive debt", "Aster", ""],
            ["I3", "negative-asset", "asset", "Negative asset", "Birch", ""],
            ["I4", "negative-debt", "debt", "Negative debt", "Birch", ""],
            ["I5", "zero-asset", "asset", "Zero asset", "Cedar", ""],
            ["I6", "zero-debt", "debt", "Zero debt", "Cedar", ""],
            ["I7", "unknown-asset", "asset", "Known asset beside unknown", "Dune", ""],
            ["I8", "unknown-debt", "debt", "Unknown selected debt", "Dune", ""],
        ])
        self.balances([
            ["B1", "2090-05-01", "positive-asset", "USD", "10.00", "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "positive-debt", "USD", "4.00", "liability", "Aster", "", ""],
            ["B3", "2090-05-01", "negative-asset", "USD", "4.00", "asset", "Birch", "", ""],
            ["B4", "2090-05-01", "negative-debt", "USD", "10.00", "liability", "Birch", "", ""],
            ["B5", "2090-05-01", "zero-asset", "USD", "5.00", "asset", "Cedar", "", ""],
            ["B6", "2090-05-01", "zero-debt", "USD", "5.00", "liability", "Cedar", "", ""],
            ["B7", "2090-05-01", "unknown-asset", "USD", "5.00", "asset", "Dune", "", ""],
            ["B8", "2090-05-01", "unknown-debt", "USD", "not a number", "liability", "Dune", "", ""],
        ])
        unknown_id = self.rowid("accounting", "balances", "B8")
        result = self.project(values=[unknown_id])
        self.assertEqual(self.total(result, "net", party="Aster")["amount"], "6.00")
        self.assertEqual(self.total(result, "net", party="Birch")["amount"], "-6.00")
        zero = self.total(result, "net", party="Cedar")
        self.assertEqual((zero["amount"], zero["complete"], zero["unknown_count"]), ("0", True, 0))
        unknown = self.total(result, "net", party="Dune")
        self.assertEqual(unknown["amount"], None)
        self.assertEqual(unknown["known_amount"], "5.00")
        self.assertEqual((unknown["known_count"], unknown["unknown_count"], unknown["complete"]), (1, 1, False))
        dependencies = {entry["item"]: entry["value_observation"] for entry in unknown["items"]}
        self.assertEqual(dependencies["unknown-asset"], self.rowid("accounting", "balances", "B7"))
        self.assertEqual(dependencies["unknown-debt"], unknown_id)
        self.assertEqual(self.total(result, "values", party="Aster", kind="debt")["amount"], "4.00")

    def test_acceptance_baseline_and_current_observation_owner_nets(self):
        fixture = json.loads((ROOT / "examples/divorce-case/finance_lifecycle.json").read_text(encoding="utf-8"))
        balance_rows = [
            [f"B{number:03d}", row["date"], row["account"], row["currency"], row["balance"], row["kind"],
             row["owner"], row["institution"], row["description"]]
            for number, row in enumerate(fixture["datasets"]["accounting"]["balances"], 1)
        ]
        self.balances(balance_rows)
        self.items([
            [f"I{number:03d}", row["item"], row["kind"], row["title"], row["owner"], row["note"]]
            for number, row in enumerate(fixture["datasets"]["financial-chronology"]["items"], 1)
        ])
        class_rows = fixture["datasets"]["financial-chronology"]["classifications"]
        self.classifications([
            [f"C{number:03d}", row["decision"], row["item"], row["component"], row["classification"], row["posture"],
             row["asserted_by"], row["date"], row["reason"], row["reviewer"], row["review"]]
            for number, row in enumerate(class_rows, 1)
        ])
        milestone_rows = fixture["datasets"]["financial-chronology"]["milestones"]
        self.milestones([
            [f"M{number:03d}", row["milestone"], row["date"], row["kind"], row["asserted_by"], row["posture"], row["note"]]
            for number, row in enumerate(milestone_rows, 1)
        ])

        def import_fixture(package, dataset, prefix, fields):
            rows = fixture["datasets"][package].get(dataset, [])
            if not rows:
                return None
            return self.take(
                package, dataset, ["id", *fields],
                [[f"{prefix}{number:03d}", *[row.get(field, "") for field in fields]]
                 for number, row in enumerate(rows, 1)],
            )

        import_fixture("financial-chronology", "positions", "P",
                       ["position", "date", "kind", "party", "version", "supersedes", "note"])
        import_fixture("financial-chronology", "allocations", "A",
                       ["allocation", "position", "item", "component", "party", "share", "amount", "currency", "note"])
        import_fixture("financial-chronology", "transfers", "T",
                       ["transfer", "position", "allocation", "item", "component", "party", "date", "kind",
                        "amount", "currency", "note"])
        import_fixture("financial-chronology", "obligation_terms", "O",
                       ["term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
                        "currency", "frequency", "posture", "note"])
        charge_binding = import_fixture("financial-chronology", "charges", "H",
                                        ["charge", "term", "period", "due", "amount", "currency", "basis", "note"])
        application_binding = import_fixture("financial-chronology", "payment_allocations", "Y",
                                             ["allocation", "payment", "charge", "amount", "currency", "reviewer", "review", "note"])
        import_fixture("financial-chronology", "claims", "L",
                       ["claim", "kind", "claimant", "against", "posture", "date", "note"])
        import_fixture("financial-chronology", "claim_amounts", "Q",
                       ["entry", "claim", "amount_kind", "amount", "currency", "date", "basis", "note"])
        import_fixture("accounting", "transactions", "N",
                       ["date", "account", "currency", "amount", "credit", "debit", "payee", "description",
                        "category", "kind", "owner", "affidavit_line", "transaction_id"])
        owned.own(self.ws, charge_binding["table"], why="maintain invented future charges")
        owned.own(self.ws, application_binding["table"], why="maintain invented future applications")
        classes = [row["decision"] for row in class_rows]
        milestone = fixture["expected"]["baseline"]["milestone"]
        baseline = self.project(as_of="2026-05-31", classes=classes, milestones=[milestone])
        marital = [row for row in baseline["totals"]["net"] if row["classification"] == "marital"]
        self.assertEqual(sum((Decimal(row["amount"]) for row in marital), Decimal(0)), Decimal("330000"))
        self.assertEqual(self.total(baseline, "net", party="joint", classification="marital")["amount"], "300000")
        self.assertEqual(self.total(baseline, "net", party="petitioner", classification="marital")["amount"], "40000")
        self.assertEqual(self.total(baseline, "net", party="respondent", classification="marital")["amount"], "-10000")
        self.assertEqual(self.total(baseline, "net", party="petitioner", classification="nonmarital")["amount"], "100000")
        self.assertEqual(self.total(baseline, "values", party="respondent", kind="debt")["amount"], "10000")
        self.assertEqual(baseline["obligations"]["terms"], [])
        self.assertEqual(baseline["obligations"]["charges"], [])
        self.assertEqual(baseline["obligations"]["applications"], [])
        self.assertEqual(baseline["obligations"]["claims"], [])
        self.assertEqual(baseline["obligations"]["totals"]["obligations"], [])
        self.assertFalse([
            row for row in baseline["provenance"]["inputs"]
            if row["dataset"] in ("charges", "payment_allocations", "transactions")
        ])

        owned.write(
            self.ws, charge_binding["table"], "add", "H003",
            {"charge": "charge-future", "term": "term-child-support", "period": "2026-09", "due": "2026-09-01",
             "amount": "999", "currency": "USD", "basis": "ordered"},
            why="add future invented charge",
        )
        owned.write(
            self.ws, application_binding["table"], "add", "Y004",
            {"allocation": "application-future", "payment": "support-2026-07", "charge": "charge-future",
             "amount": "999", "currency": "USD", "reviewer": "reviewer-a", "review": "reviewed"},
            why="add future invented payment application",
        )
        baseline_after = self.project(as_of="2026-05-31", classes=classes, milestones=[milestone])
        self.assertEqual(baseline_after["provenance"]["input_sha256"], baseline["provenance"]["input_sha256"])
        self.assertEqual(baseline_after["obligations"], baseline["obligations"])
        self.assertNotIn("charge-future", json.dumps(baseline_after["obligations"]))

        current = self.project(as_of="2026-08-31", classes=classes, milestones=[milestone])
        self.assertEqual(self.total(current, "net", party="petitioner", classification="nonmarital")["amount"], "100000")
        self.assertEqual(self.total(current, "net", party="respondent", classification="marital")["amount"], "30000")
        self.assertEqual(self.total(current, "net", party="joint", classification="marital")["amount"], "300000")
        checking = self.item(current, "checking")
        self.assertEqual(checking["owner"], "petitioner")
        self.assertEqual(checking["value"]["observation"], self.rowid("accounting", "balances", "B008"))
        obligation, = current["obligations"]["totals"]["obligations"]
        self.assertEqual(obligation["charged"], "3000")
        self.assertEqual(obligation["reviewed_paid"], "3200")
        self.assertEqual(obligation["difference"], "200")
        self.assertEqual(obligation["difference_direction"], "positive")
        self.assertEqual((obligation["coverage_complete"], obligation["complete"]), (True, True))
        self.assertEqual((obligation["overpayment"], obligation["underpayment"]), ("200", "0"))
        claim, = current["obligations"]["totals"]["claims"]
        self.assertEqual((claim["amount_kind"], claim["amount"], claim["complete"]), ("asserted", "2500", True))
        self.assertFalse(current["obligations"]["rules"]["claims_in_actual_net"])
        self.assertEqual(current["coverage"]["not_projected_datasets"], [])
        main_origins = {
            (row["package"], row["dataset"], row["id"]) for row in current["provenance"]["inputs"]
        }
        self.assertTrue(current["obligations"]["provenance"]["inputs"])
        for origin in current["obligations"]["provenance"]["inputs"]:
            self.assertIn((origin["package"], origin["dataset"], origin["id"]), main_origins)
        self.assertIn(
            ("accounting", "transactions", self.rowid("accounting", "transactions", "N003")), main_origins,
        )

        workspace.set_fence_policy(self.ws.root, "financial", [])
        hidden_charge = self.rowid("financial-chronology", "charges", "H002")
        records.set_fences(self.ws, hidden_charge, ["restricted"], why="withhold one invented charge")
        for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            with self.subTest(boundary=options):
                fenced = self.project(as_of="2026-08-31", classes=classes, milestones=[milestone], **options)
                self.assertEqual(fenced["obligations"]["coverage"]["charges"]["withheld"], 1)
                self.assertFalse(fenced["obligations"]["coverage"]["charges"]["complete"])
                self.assertEqual(len(fenced["obligations"]["charges"]), 1)
                partial, = fenced["obligations"]["totals"]["obligations"]
                self.assertEqual((partial["charged"], partial["reviewed_paid"]), ("1500", "1500"))
                self.assertFalse(partial["complete"])
                self.assertFalse(partial["coverage_complete"])
                self.assertNotIn(hidden_charge, [row["id"] for row in fenced["provenance"]["inputs"]])
                self.assertNotIn(hidden_charge, [row["id"] for row in fenced["obligations"]["provenance"]["inputs"]])

    def test_generic_credit_and_accounting_payment_integration(self):
        self.take("financial-chronology", "obligation_terms",
                  ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
                   "currency", "frequency", "posture", "note"],
                  [["O1", "term-equipment", "instrument-1", "1", "equipment lease", "Workshop", "Tool Library",
                    "2090-01-01", "2090-12-31", "100.00", "USD", "monthly", "ordered", "invented"]])
        self.take("financial-chronology", "charges",
                  ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
                  [["H1", "charge-equipment", "term-equipment", "2090-01", "2090-01-31", "100.00", "USD",
                    "ordered", "invented"]])
        self.take("financial-chronology", "payment_allocations",
                  ["id", "allocation", "payment", "charge", "amount", "currency", "reviewer", "review", "note"],
                  [["Y1", "application-equipment", "payment-equipment", "charge-equipment", "30.00", "USD",
                    "Reviewer", "reviewed", "invented"]])
        self.take("financial-chronology", "credit_adjustments",
                  ["id", "credit", "term", "charge", "effective", "amount", "currency", "posture", "note"],
                  [["R1", "credit-equipment", "term-equipment", "charge-equipment", "2090-02-01", "5.00", "USD",
                    "ordered", "invented signed credit"]])
        self.take("accounting", "transactions",
                  ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
                   "category", "kind", "owner", "affidavit_line", "transaction_id"],
                  [["N1", "2090-02-01", "Operating", "USD", "-30.00", "", "", "Tool Library", "invented payment",
                    "Equipment", "expense", "Workshop", "", "payment-equipment"]])
        result = self.project()
        total, = result["obligations"]["totals"]["obligations"]
        self.assertEqual((total["charged"], total["reviewed_paid"], total["difference"]), ("100.00", "30.00", "-70.00"))
        self.assertEqual(total["credits"][0]["amount"], "5.00")
        self.assertEqual(total["difference"], "-70.00", "the credit remains explicit and unapplied")
        payment, = result["obligations"]["payments"]
        self.assertEqual(payment["unallocated_amount"], "0")
        datasets = {row["dataset"] for row in result["provenance"]["inputs"]}
        self.assertIn("credit_adjustments", datasets)
        self.assertIn("transactions", datasets)
        credit_origin = result["obligations"]["credits"][0]["origin"]
        self.assertEqual(credit_origin["dataset"], "credit_adjustments")
        self.assertEqual(credit_origin["id"], self.rowid("financial-chronology", "credit_adjustments", "R1"))
        self.assertEqual(len(credit_origin["source_sha256"]), 64)

    def test_revision_head_and_input_fingerprint_expose_changed_inputs(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        binding = self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", ""],
        ])
        table = binding["table"]
        owned.own(self.ws, table, why="maintain invented corrections")
        first = self.project()
        before = self.ws.records_log.read_bytes()
        second_read = self.project()
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        self.assertEqual(first, second_read)
        owned.write(self.ws, table, "set", "B1", {"balance": "12.50"}, why="correct invented balance")
        second = self.project()
        self.assertEqual(self.item(first, "camera")["value"]["amount"], "10.00")
        self.assertEqual(self.item(second, "camera")["value"]["amount"], "12.50")
        self.assertNotEqual(first["provenance"]["input_sha256"], second["provenance"]["input_sha256"])
        self.assertNotEqual(first["provenance"]["record_head"], second["provenance"]["record_head"])
        first_origin = next(o for o in first["provenance"]["inputs"] if o["dataset"] == "balances")
        second_origin = next(o for o in second["provenance"]["inputs"] if o["dataset"] == "balances")
        self.assertIsNone(first_origin["revision"])
        self.assertIsInstance(second_origin["revision"], int)
        self.assertEqual(first_origin["source_sha256"], second_origin["source_sha256"])

        owned.write(
            self.ws, table, "add", "B2",
            {"date": "2090-07-01", "account": "camera", "currency": "USD", "balance": "99.00", "kind": "asset"},
            why="add later invented observation",
        )
        third = self.project()
        self.assertEqual(self.item(third, "camera")["value"]["amount"], "12.50")
        self.assertEqual(third["provenance"]["input_sha256"], second["provenance"]["input_sha256"])
        self.assertNotEqual(third["provenance"]["record_head"], second["provenance"]["record_head"])

    def test_read_boundaries_and_request_errors_are_explicit(self):
        self.items([["I1", "camera", "asset", "Invented Camera Title", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "Invented Bank"],
        ])
        hidden = self.project(for_export=True)
        self.assertEqual(hidden["items"], [])
        self.assertGreater(hidden["coverage"]["datasets"]["financial-chronology.items"]["withheld"], 0)
        serialized = json.dumps(hidden)
        self.assertNotIn("Invented Camera Title", serialized)
        self.assertNotIn("Aster", serialized)

        for request, code in [
            ({"currency": "USD"}, "invalid_as_of"),
            (self.request(as_of="2090-02-30"), "invalid_as_of"),
            ({**self.request(), "unexpected": True}, "invalid_request"),
            (self.request(boundary="person"), "invalid_boundary"),
            (self.request(position="not-visible"), "invalid_position_selection"),
            (self.request(classes=["not-visible"]), "invalid_classification_selection"),
            (self.request(milestones=["not-visible"]), "invalid_milestone_selection"),
        ]:
            with self.subTest(code=code), self.assertRaises(finance.ProjectionError) as caught:
                finance.project(self.ws, request)
            self.assertEqual(caught.exception.code, code)

    def test_est02_transfer_reversals_and_link_mismatches(self):
        self.items([
            ["I1", "reserve", "asset", "Reserve account", "Joint", ""],
            ["I2", "studio", "asset", "Studio parcel", "Joint", ""],
        ])
        self.balances([["B1", "2090-06-30", "reserve", "USD", "40000", "asset", "Joint", "First Bank", ""]])
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "effective", "kind", "party", "version", "supersedes", "note"],
            [["P1", "order-1", "2090-07-01", "2090-07-05", "order", "", "1", "", ""]],
        )
        self.take(
            "financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency",
             "performance_kind", "coverage_through"],
            [
                ["A1", "award-1", "order-1", "reserve", "whole", "Cedar", "", "40000", "USD", "cash", "2090-07-31"],
                ["A2", "award-2", "order-1", "studio", "whole", "Cedar", "1.00", "", "", "title", "2090-07-31"],
            ],
        )
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "share", "reverses", "review"],
            [
                ["T1", "pay-1", "order-1", "award-1", "reserve", "whole", "Cedar", "2090-07-06", "payment",
                 "15000", "USD", "", "", "verified"],
                ["T2", "rev-same-kind", "order-1", "award-1", "reserve", "whole", "Cedar", "2090-07-07", "payment",
                 "5000", "USD", "", "pay-1", "verified"],
                ["T3", "rev-neg", "order-1", "award-1", "reserve", "whole", "Cedar", "2090-07-07", "reversal",
                 "-3000", "USD", "", "pay-1", "verified"],
                ["T4", "rev-pos", "order-1", "award-1", "reserve", "whole", "Cedar", "2090-07-07", "reversal",
                 "3000", "USD", "", "pay-1", "verified"],
                ["T5", "deed-half", "order-1", "award-2", "studio", "whole", "Cedar", "2090-07-08", "retitling",
                 "", "", "0.50", "", "verified"],
            ],
        )
        result = self.project(as_of="2090-07-31")
        award = next(row for row in result["award_performance"] if row["allocation"] == "award-1")
        self.assertEqual((award["evidenced"], award["remaining"]), ("4000", "36000"))
        actual, = result["totals"]["actual_transfers"]
        self.assertEqual(actual["transfer_kind"], "payment")
        self.assertEqual((actual["amount"], actual["known_amount"], actual["complete"]), ("4000", "4000", True))
        self.assertEqual(actual["transfers"], ["pay-1", "rev-neg", "rev-pos", "rev-same-kind"])
        by_transfer = {row["transfer"]: row for row in result["transfers"]}
        self.assertEqual(by_transfer["rev-same-kind"]["reverses"], "pay-1")
        self.assertTrue(by_transfer["rev-same-kind"]["is_reversal"])
        self.assertEqual(by_transfer["deed-half"]["share"], "0.50")
        ev_by_transfer = {e["transfer"]: e for e in result["events"] if e["event"] == "actual_transfer"}
        self.assertEqual(ev_by_transfer["deed-half"]["share"], "0.50")
        self.assertTrue(ev_by_transfer["rev-pos"]["is_reversal"])
        self.assertNotIn("reverses", ev_by_transfer["rev-pos"])

        # Link mismatches, unknown position/allocation, and invalid reversals never produce complete: True totals.
        ws2 = workspace.init(self.root / "ws_bad_transfers", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")

        def put(pkg, ds, cols, rows, fname):
            p = self.root / (fname + ".csv")
            with p.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            return package_tables.import_table(ws2, pkg, ds, p, table=ds + "_t", why="invented transfer test")

        put("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
            [["I1", "camera", "asset", "Camera", "Aster", ""]], "b_items")
        put("financial-chronology", "positions", ["id", "position", "date", "kind", "party", "version", "supersedes", "note"],
            [["P1", "pos-1", "2090-05-01", "order", "", "1", "", ""]], "b_pos")
        put("financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency", "note"],
            [["A1", "al-1", "pos-1", "camera", "whole", "Cedar", "", "100.00", "USD", ""]], "b_alloc")
        put("financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "reverses", "review"],
            [
                ["T1", "bad-recipient", "pos-1", "al-1", "camera", "whole", "Elm", "2090-05-10", "payment",
                 "50.00", "USD", "", "verified"],
                ["T2", "bad-pos", "unknown-pos", "", "camera", "whole", "Cedar", "2090-05-10", "payment",
                 "25.00", "USD", "", "verified"],
                ["T3", "bad-alloc", "pos-1", "unknown-al", "camera", "whole", "Cedar", "2090-05-10", "payment",
                 "15.00", "USD", "", "verified"],
                ["T4", "ok-pay", "pos-1", "al-1", "camera", "whole", "Cedar", "2090-05-11", "payment",
                 "100.00", "USD", "", "verified"],
                ["T5", "excess-rev", "pos-1", "al-1", "camera", "whole", "Cedar", "2090-05-12", "reversal",
                 "-150.00", "USD", "ok-pay", "verified"],
                ["T6", "ghost-rev", "pos-1", "al-1", "camera", "whole", "Cedar", "2090-05-12", "reversal",
                 "10.00", "USD", "missing-pay", "verified"],
                ["T7", "neg-pay", "pos-1", "al-1", "camera", "whole", "Cedar", "2090-05-12", "payment",
                 "-5.00", "USD", "", "verified"],
            ], "b_tr")
        bad = finance.project(ws2, self.request())
        issue_codes = {i["code"] for i in bad["issues"]}
        self.assertTrue({
            "transfer_link_mismatch", "unknown_position", "unknown_allocation",
            "excess_reversal", "unmatched_reversal",
        } <= issue_codes)
        self.assertFalse(any(t["complete"] for t in bad["totals"]["actual_transfers"]))
        self.assertFalse(any(t["party"] == "Elm" for t in bad["totals"]["actual_transfers"]))
        cedar_pay = next(t for t in bad["totals"]["actual_transfers"] if t["transfer_kind"] == "payment")
        self.assertIsNone(cedar_pay["amount"])
        self.assertEqual(cedar_pay["known_amount"], "100.00")
        self.assertFalse(cedar_pay["complete"])

        # Competing same-day reversals and withheld reversal target never leak or mark complete.
        ws3 = workspace.init(self.root / "ws_compete_tr", "research-archive")
        packages.install(ws3, ROOT / "packages/accounting")
        packages.install(ws3, ROOT / "packages/financial-chronology")

        def put3(pkg, ds, cols, rows, fname):
            p = self.root / (fname + ".csv")
            with p.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            return package_tables.import_table(ws3, pkg, ds, p, table=ds + "_t", why="invented compete test")

        put3("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "camera", "asset", "Camera", "Aster", ""]], "c_items")
        tr_bind = put3("financial-chronology", "transfers",
                       ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
                        "amount", "currency", "reverses", "review"],
                       [
                           ["T1", "pay-a", "", "", "camera", "whole", "Aster", "2090-05-05", "payment", "100", "USD", "", "verified"],
                           ["T2", "rev-a", "", "", "camera", "whole", "Aster", "2090-05-06", "reversal", "60", "USD", "pay-a", "verified"],
                           ["T3", "rev-b", "", "", "camera", "whole", "Aster", "2090-05-06", "reversal", "70", "USD", "pay-a", "verified"],
                       ], "c_tr")
        comp = finance.project(ws3, self.request())
        self.assertIn("conflicting_reversals", {i["code"] for i in comp["issues"]})
        self.assertFalse(comp["totals"]["actual_transfers"][0]["complete"])
        self.assertIsNone(comp["totals"]["actual_transfers"][0]["amount"])
        workspace.set_fence_policy(ws3.root, "financial", [])
        records.set_fences(ws3, tr_bind["table"] + "/T1", ["restricted"], why="hide invented original transfer")
        fenced = finance.project(ws3, self.request(boundary="ai"))
        self.assertNotIn("pay-a", json.dumps(fenced))
        self.assertFalse(any(t["complete"] for t in fenced["totals"]["actual_transfers"]))

    def test_est03_withheld_or_unplaceable_balances_never_fall_back_to_stale_balance(self):
        self.take(
            "financial-chronology", "items",
            ["id", "item", "kind", "title", "owner", "acquired", "note"],
            [["I1", "camera", "asset", "Camera", "Aster", "2090-04-01", ""]],
        )
        self.balances([
            ["B1", "2090-03-01", "camera", "USD", "10.00", "asset", "Aster", "First Bank", "pre-acquisition"],
            ["B2", "2090-04-15", "camera", "USD", "50.00", "asset", "Aster", "First Bank", "earlier in-scope"],
            ["B3", "2090-05-01", "camera", "USD", "999.00", "asset", "Aster", "First Bank", "later fenced"],
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        b3 = self.rowid("accounting", "balances", "B3")
        records.set_fences(self.ws, b3, ["restricted"], why="withhold newer invented balance")
        for opts in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            with self.subTest(opts=opts):
                res = self.project(**opts)
                val = self.item(res, "camera")["value"]
                self.assertEqual(val["state"], "unresolved_withheld")
                self.assertIsNone(val["amount"])
                self.assertIsNone(val["observation"])
                self.assertTrue(val["withheld_coverage"])
                self.assertFalse(res["totals"]["values"][0]["complete"])
                self.assertIsNone(res["totals"]["values"][0]["amount"])
                self.assertIn("value_coverage_withheld", {i["code"] for i in res["issues"]})
                self.assertNotIn("999.00", json.dumps(res))

        # Pre-acquisition visible balance + withheld in-scope balance must not flip to "missing".
        b1 = self.rowid("accounting", "balances", "B1")
        b2 = self.rowid("accounting", "balances", "B2")
        records.set_fences(self.ws, b2, ["restricted"], why="withhold second invented balance")
        pre_auto = self.project(boundary="ai")
        self.assertEqual(self.item(pre_auto, "camera")["value"]["state"], "unresolved_withheld")
        self.assertIn("value_coverage_withheld", {i["code"] for i in pre_auto["issues"]})
        pre_explicit = self.project(boundary="ai", values=[b1])
        self.assertEqual(self.item(pre_explicit, "camera")["value"]["state"], "unresolved_withheld")
        self.assertIsNone(self.item(pre_explicit, "camera")["value"]["observation"])
        self.assertIn("value_coverage_withheld", {i["code"] for i in pre_explicit["issues"]})

        # Un-fenced corrupt-date balance prevents falling back to stale visible balance as known/complete.
        ws2 = workspace.init(self.root / "ws_corrupt_bal", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")
        for pkg, ds, cols, rows in (
            ("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "camera", "asset", "Camera", "Aster", ""]]),
            ("accounting", "balances",
             ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
             [
                 ["B1", "2090-01-01", "camera", "USD", "10.00", "asset", "Aster", "First Bank", "stale"],
                 ["B2", "2090-05-32", "camera", "USD", "999.00", "asset", "Aster", "First Bank", "corrupt date"],
             ]),
        ):
            p = self.root / ("corrupt_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(cols)
                w.writerows(rows)
            package_tables.import_table(ws2, pkg, ds, p, table=ds + "_c", why="invented corrupt balance")
        corrupt = finance.project(ws2, self.request())
        self.assertEqual(self.item(corrupt, "camera")["value"]["state"], "unresolved")
        self.assertIsNone(self.item(corrupt, "camera")["value"]["amount"])
        self.assertFalse(corrupt["totals"]["values"][0]["complete"])
        self.assertIn("invalid_value_observation", {i["code"] for i in corrupt["issues"]})

    def test_est07_future_payments_and_malformed_future_parents_do_not_leak_into_as_of(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        pos_bind = self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "effective", "kind", "party", "version", "supersedes", "note"],
            [["P1", "pos-may", "2090-05-01", "2090-05-01", "order", "", "1", "", ""]],
        )
        alloc_bind = self.allocations([
            ["A1", "al-may", "pos-may", "camera", "whole", "Aster", "1.00", "", "", ""],
        ])
        self.take(
            "financial-chronology", "obligation_terms",
            ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
             "currency", "frequency", "posture", "note"],
            [["O1", "term-may", "pos-may", "1", "lease", "Aster", "Tool Library", "2090-05-01", "2090-12-31",
              "100.00", "USD", "monthly", "ordered", ""]],
        )
        chg_bind = self.take(
            "financial-chronology", "charges",
            ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
            [["H1", "chg-may", "term-may", "2090-05", "2090-05-31", "100.00", "USD", "ordered", ""]],
        )
        tx_bind = self.take(
            "accounting", "transactions",
            ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
             "category", "kind", "owner", "affidavit_line", "transaction_id"],
            [["N1", "2090-05-15", "camera", "USD", "-60.00", "", "", "Tool Library", "may payment",
              "Lease", "expense", "Aster", "", "pay-may"]],
        )
        app_bind = self.take(
            "financial-chronology", "payment_allocations",
            ["id", "allocation", "payment", "charge", "amount", "currency", "reviewer", "review", "note"],
            [["Y1", "app-may", "pay-may", "chg-may", "60.00", "USD", "Reviewer", "reviewed", ""]],
        )
        cred_bind = self.take(
            "financial-chronology", "credit_adjustments",
            ["id", "credit", "term", "charge", "effective", "amount", "currency", "posture", "note"],
            [["R1", "cred-may", "term-may", "chg-may", "2090-05-20", "5.00", "USD", "ordered", ""]],
        )
        for bind in (pos_bind, alloc_bind, chg_bind, tx_bind, app_bind, cred_bind):
            owned.own(self.ws, bind["table"], why="maintain invented records")

        before = self.project(as_of="2090-05-31")
        may_total, = before["obligations"]["totals"]["obligations"]
        self.assertEqual(
            (may_total["charged"], may_total["reviewed_paid"], may_total["difference"],
             may_total["underpayment"], may_total["payment_state"], may_total["complete"]),
            ("100.00", "60.00", "-40.00", "40.00", "underpayment", True),
        )
        self.assertEqual(before["obligations"]["issues"], [])

        # Add June arrears payment applied to May charge + malformed future position/charge and their undated children.
        owned.write(
            self.ws, tx_bind["table"], "add", "N2",
            {"date": "2090-06-10", "account": "camera", "currency": "USD", "amount": "-40.00",
             "payee": "Tool Library", "description": "june arrears", "category": "Lease", "kind": "expense",
             "owner": "Aster", "transaction_id": "pay-june"},
            why="add future arrears payment",
        )
        owned.write(
            self.ws, app_bind["table"], "add", "Y2",
            {"allocation": "app-june", "payment": "pay-june", "charge": "chg-may", "amount": "40.00",
             "currency": "USD", "reviewer": "Reviewer", "review": "reviewed"},
            why="apply future payment to past charge",
        )
        # Import malformed future position and malformed future charge as additional source tables.
        def import_extra(dataset, table_name, cols, rows):
            path = self.root / (table_name + ".csv")
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            package_tables.import_table(
                self.ws, "financial-chronology", dataset, path, table=table_name, why="invented future malformed row",
            )

        import_extra(
            "positions", "future_bad_positions",
            ["id", "position", "date", "effective", "kind", "party", "version", "supersedes", "note"],
            [["P2", "pos-june", "2090-06-15", "bad-date", "order", "", "2", "", ""]],
        )
        owned.write(
            self.ws, alloc_bind["table"], "add", "A2",
            {"allocation": "al-june", "position": "pos-june", "item": "camera", "component": "whole",
             "party": "Birch", "share": "0.50"},
            why="add child allocation for malformed future position",
        )
        import_extra(
            "charges", "future_bad_charges",
            ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
            [["H2", "chg-june", "term-may", "2090-06", "2090-06-15", "bad-num", "USD", "ordered", ""]],
        )
        owned.write(
            self.ws, app_bind["table"], "add", "Y3",
            {"allocation": "app-chg-june", "payment": "pay-may", "charge": "chg-june", "amount": "10.00",
             "currency": "USD", "reviewer": "Reviewer", "review": "reviewed"},
            why="add child payment application for malformed future charge",
        )
        owned.write(
            self.ws, cred_bind["table"], "add", "R2",
            {"credit": "cred-chg-june", "term": "term-may", "charge": "chg-june", "effective": "2090-05-25",
             "amount": "2.00", "currency": "USD", "posture": "ordered"},
            why="add credit for malformed future charge",
        )

        after = self.project(as_of="2090-05-31")
        self.assertEqual(after["provenance"]["input_sha256"], before["provenance"]["input_sha256"])
        self.assertEqual(after["obligations"], before["obligations"])
        self.assertEqual(after["allocations"], before["allocations"])
        self.assertEqual(after["issues"], before["issues"])
        for leaked in ("app-june", "al-june", "app-chg-june", "cred-chg-june"):
            self.assertNotIn(leaked, json.dumps(after))

        june = self.project(as_of="2090-06-30")
        self.assertIn("app-june", [row["allocation"] for row in june["obligations"]["applications"]])

    def test_est08_cross_currency_allocations_do_not_contaminate_derived_amounts_or_remainders(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""],
            ["B2", "2090-05-01", "camera", "EUR", "200.00", "asset", "Aster", "", ""],
        ])
        self.positions([["P1", "pos-1", "2090-05-02", "proposed", "Aster", "1", "", ""]])
        self.take(
            "financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency", "award_basis"],
            [
                ["A1", "al-usd", "pos-1", "camera", "whole", "Aster", "0.60", "", "USD", ""],
                ["A2", "al-eur", "pos-1", "camera", "whole", "Birch", "0.50", "", "EUR", ""],
                ["A3", "al-eur-float", "pos-1", "camera", "whole", "Cedar", "0.25", "", "EUR", "floating_share"],
            ],
        )
        result = self.project(currency="USD")
        by_id = {row["allocation"]: row for row in result["allocations"]}
        self.assertEqual(by_id["al-usd"]["derived_share_amount"], "60.0000")
        self.assertEqual(by_id["al-usd"]["projected_amount"], "60.0000")
        for key in ("al-eur", "al-eur-float"):
            self.assertIsNone(by_id[key]["derived_share_amount"])
            self.assertIsNone(by_id[key]["projected_amount"])
        remainder, = result["remainders"]
        self.assertEqual(remainder["currency"], "USD")
        self.assertEqual((remainder["share"], remainder["unallocated_share"]), ("0.60", "0.40"))
        self.assertEqual((remainder["allocated_amount"], remainder["unallocated_amount"]), ("60.0000", "40.0000"))
        self.assertEqual(remainder["unknown_allocations"], 0)
        self.assertEqual(remainder["allocations"], ["al-usd"])
        mismatches = {i["allocation"] for i in result["issues"] if i["code"] == "allocation_currency_mismatch"}
        self.assertEqual(mismatches, {"al-eur", "al-eur-float"})
        self.assertNotIn("overallocated", {i["code"] for i in result["issues"]})

    def test_est20_input_sha256_binds_withheld_counts_dropped_issues_and_evidence_flags(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        cls_bind = self.classifications([
            ["C1", "class-1", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "", "R1", "checked"],
        ])
        ms_bind = self.milestones([["M1", "ms-1", "2090-05-02", "review", "Reviewer", "agreed", ""]])
        owned.own(self.ws, ms_bind["table"], why="maintain invented milestones")
        workspace.set_fence_policy(self.ws.root, "financial", [])

        base_ai = self.project(boundary="ai", classes=["class-1"])
        # 1. Withheld count change (fencing an unselected milestone) changes input_sha256.
        records.set_fences(self.ws, ms_bind["table"] + "/M1", ["restricted"], why="withhold milestone")
        withheld_ai = self.project(boundary="ai", classes=["class-1"])
        self.assertNotEqual(withheld_ai["provenance"]["input_sha256"], base_ai["provenance"]["input_sha256"])
        records.set_fences(self.ws, ms_bind["table"] + "/M1", [], why="restore milestone")

        # 2. Dropped-row issue (corrupt-date milestone) changes input_sha256.
        base = self.project(classes=["class-1"])
        corrupt_path = self.root / "corrupt_ms.csv"
        with corrupt_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "milestone", "date", "kind", "asserted_by", "posture", "note"])
            writer.writerow(["M2", "ms-bad", "2090-02-30", "review", "Reviewer", "agreed", ""])
        package_tables.import_table(
            self.ws, "financial-chronology", "milestones", corrupt_path,
            table="milestones_corrupt", why="add corrupt-date milestone",
        )
        with_dropped = self.project(classes=["class-1"])
        self.assertNotEqual(with_dropped["provenance"]["input_sha256"], base["provenance"]["input_sha256"])

        # 3. _non_evidence flag change (marking classification as notes) changes input_sha256.
        records.set_fences(self.ws, cls_bind["table"] + "/C1", ["notes"], why="mark non-evidence")
        with_non_ev = self.project(classes=["class-1"])
        self.assertNotEqual(with_non_ev["provenance"]["input_sha256"], with_dropped["provenance"]["input_sha256"])
        records.set_fences(self.ws, cls_bind["table"] + "/C1", [], why="restore evidence")

        # 4. _constants flag change (binding a constant column) changes input_sha256.
        before_const = self.project(classes=["class-1"])
        package_tables.bind(
            self.ws, "financial-chronology", "classifications", cls_bind["table"],
            constants={"reason": "default reason"}, why="add binding constant",
        )
        after_const = self.project(classes=["class-1"])
        self.assertNotEqual(after_const["provenance"]["input_sha256"], before_const["provenance"]["input_sha256"])

    def test_est25_overlapping_components_and_negative_shares_trigger_issues(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        self.positions([
            ["P1", "pos-overlap", "2090-05-02", "proposed", "Aster", "1", "", ""],
            ["P2", "pos-neg", "2090-05-03", "proposed", "Aster", "1", "", ""],
            ["P3", "pos-sub", "2090-05-04", "proposed", "Aster", "1", "", ""],
        ])
        self.allocations([
            ["A1", "al-whole", "pos-overlap", "camera", "whole", "Aster", "1.00", "", "", ""],
            ["A2", "al-lens", "pos-overlap", "camera", "lens", "Birch", "", "60.00", "USD", ""],
            ["A3", "al-over", "pos-neg", "camera", "whole", "Aster", "1.25", "", "", ""],
            ["A4", "al-neg", "pos-neg", "camera", "whole", "Birch", "-0.25", "", "", ""],
            ["A5", "al-sub1", "pos-sub", "camera", "lens", "Aster", "", "60.00", "USD", ""],
            ["A6", "al-sub2", "pos-sub", "camera", "body", "Birch", "", "55.00", "USD", ""],
        ])
        result = self.project()
        issues = result["issues"]
        overlap_issues = [i for i in issues if i["code"] == "overlapping_component_allocations"]
        self.assertEqual([(i["position"], i["item"]) for i in overlap_issues], [("pos-overlap", "camera")])
        neg_issues = [i for i in issues if i["code"] == "invalid_allocation_share"]
        self.assertEqual([i["allocation"] for i in neg_issues], ["al-neg"])
        al_neg = next(a for a in result["allocations"] if a["allocation"] == "al-neg")
        self.assertIsNone(al_neg["projected_amount"])
        self.assertIsNone(al_neg["derived_share_amount"])
        neg_rem = next(r for r in result["remainders"] if r["position"] == "pos-neg")
        self.assertIsNone(neg_rem["share"])
        self.assertIsNone(neg_rem["unallocated_amount"])
        over_positions = {i["position"] for i in issues if i["code"] == "overallocated"}
        self.assertEqual(over_positions, {"pos-overlap", "pos-neg", "pos-sub"})

    def test_est27_milestones_with_corrupt_or_missing_dates_preserve_validation_issues(self):
        self.milestones([
            ["M1", "ms-good", "2090-05-01", "review", "Reviewer", "agreed", ""],
            ["M2", "ms-corrupt", "2090-02-30", "review", "Reviewer", "agreed", ""],
            ["M3", "ms-missing", "", "review", "Reviewer", "agreed", ""],
            ["M4", "ms-future", "2090-08-01", "review", "Reviewer", "agreed", ""],
        ])
        result = self.project(as_of="2090-06-30")
        self.assertEqual([e["milestone"] for e in result["events"] if e["event"] == "milestone"], ["ms-good"])
        self.assertEqual(result["coverage"]["datasets"]["financial-chronology.milestones"]["issues"], 2)
        ms_issues = [i for i in result["issues"] if i["code"] == "invalid_milestone"]
        self.assertEqual(len(ms_issues), 2)
        self.assertNotIn("ms-future", json.dumps(result))

    def test_est46_validation_gaps_currency_type_cycles_dates_tied_scope_and_missing_currency_totals(self):
        # 1. Non-string currency is rejected with invalid_request (not coerced to text).
        for bad_currency in (123, True, ["USD"]):
            with self.subTest(currency=bad_currency), self.assertRaises(finance.ProjectionError) as caught:
                finance.project(self.ws, {**self.request(), "currency": bad_currency})
            self.assertEqual(caught.exception.code, "invalid_request")

        # 2. Supersession self-cycle, 2-cycle, and inverted effective/termination dates emit issues.
        self.take(
            "financial-chronology", "items",
            ["id", "item", "kind", "title", "owner", "acquired", "note"],
            [["I1", "camera", "asset", "Camera", "Aster", "2090-04-01", ""]],
        )
        self.balances([
            ["B1", "2090-03-01", "camera", "USD", "10.00", "asset", "Aster", "", "tied pre-acq 1"],
            ["B2", "2090-03-01", "camera", "USD", "20.00", "asset", "Aster", "", "tied pre-acq 2"],
        ])
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "effective", "termination", "kind", "party", "version", "supersedes", "note"],
            [
                ["P1", "pos-self", "2090-05-01", "2090-05-10", "2090-05-01", "proposed", "Aster", "1", "pos-self", ""],
                ["P2", "pos-a", "2090-05-02", "2090-05-02", "2090-06-01", "proposed", "Aster", "1", "pos-b", ""],
                ["P3", "pos-b", "2090-05-03", "2090-05-03", "2090-06-01", "proposed", "Aster", "2", "pos-a", ""],
            ],
        )
        self.allocations([
            ["A1", "al-usd", "pos-a", "camera", "whole", "Aster", "", "30.00", "USD", ""],
            ["A2", "al-nocur", "pos-a", "camera", "whole", "Aster", "", "50.00", "", ""],
        ])
        self.transfers([
            ["T1", "tr-usd", "pos-a", "", "camera", "whole", "Aster", "2090-05-10", "payment", "10.00", "USD", ""],
            ["T2", "tr-nocur", "pos-a", "", "camera", "whole", "Aster", "2090-05-11", "payment", "20.00", "", ""],
        ])
        b1 = self.rowid("accounting", "balances", "B1")
        result = self.project(values=[b1])

        # Check supersession cycles and inverted dates.
        cycle_pos = {i["position"] for i in result["issues"] if i["code"] == "position_supersession_cycle"}
        self.assertEqual(cycle_pos, {"pos-self", "pos-a", "pos-b"})
        date_order = [i for i in result["issues"] if i["code"] == "position_date_order_conflict"]
        self.assertEqual([i["position"] for i in date_order], ["pos-self"])

        # 3. Discarded pre-acquisition explicit selection leaves tied_values unresolved (warning).
        self.assertEqual(self.item(result, "camera")["value"]["state"], "missing")
        self.assertEqual(result["selection"]["values"], [])
        tied_issues = [i for i in result["issues"] if i["code"] == "tied_values"]
        self.assertTrue(tied_issues)
        self.assertTrue(all(not i["resolved"] and i["severity"] == "warning" for i in tied_issues))

        # 4. Missing-currency rows prevent sibling USD allocation/transfer totals from claiming complete: True.
        alloc_total, = result["totals"]["allocations"]
        self.assertEqual((alloc_total["known_amount"], alloc_total["amount"], alloc_total["complete"],
                          alloc_total["unknown_count"]), ("30.00", None, False, 1))
        tr_total, = result["totals"]["actual_transfers"]
        self.assertEqual((tr_total["known_amount"], tr_total["amount"], tr_total["complete"],
                          tr_total["unknown_count"]), ("10.00", None, False, 1))

    def test_missing_currency_or_missing_account_newer_balance_blocks_stale_fallback(self):
        # (1) Newer balance with missing currency blocks falling back to stale USD balance.
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "First Bank", "stale"],
            ["B2", "2090-06-01", "camera", "", "500", "asset", "Aster", "First Bank", "missing currency"],
        ])
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "effective", "kind", "party", "version", "supersedes", "note"],
            [["P1", "pos-1", "2090-05-01", "2090-05-01", "order", "", "1", "", ""]],
        )
        self.take(
            "financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "valuation_basis", "performance_kind"],
            [["A1", "al-1", "pos-1", "camera", "whole", "Aster", "0.5", "as_of", "cash"]],
        )
        res = self.project(as_of="2090-06-30")
        val = self.item(res, "camera")["value"]
        self.assertEqual((val["state"], val["amount"], val["observation"]), ("unresolved", None, None))
        self.assertEqual((res["totals"]["values"][0]["amount"], res["totals"]["values"][0]["complete"]), (None, False))
        self.assertEqual((res["allocations"][0]["valuation"]["state"], res["allocations"][0]["projected_amount"]),
                         ("incomplete_coverage", None))
        self.assertEqual((res["award_performance"][0]["valuation_state"], res["award_performance"][0]["required"]),
                         ("incomplete_coverage", None))

        # (2) Newer balance with missing account also blocks falling back to stale USD balance.
        ws2 = workspace.init(self.root / "ws_missing_acct_bal", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")
        for pkg, ds, cols, rows in (
            ("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "camera", "asset", "Camera", "Aster", ""]]),
            ("accounting", "balances",
             ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
             [
                 ["B1", "2090-01-01", "camera", "USD", "1000", "asset", "Aster", "First Bank", "stale"],
                 ["B2", "2090-06-01", "", "USD", "500", "asset", "Aster", "First Bank", "missing account"],
             ]),
        ):
            p = self.root / ("missing_acct_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            package_tables.import_table(ws2, pkg, ds, p, table=ds + "_ma", why="invented missing account balance")
        res2 = finance.project(ws2, self.request(as_of="2090-06-30"))
        val2 = self.item(res2, "camera")["value"]
        self.assertEqual((val2["state"], val2["amount"], val2["observation"]), ("unresolved", None, None))
        self.assertEqual((res2["totals"]["values"][0]["amount"], res2["totals"]["values"][0]["complete"]), (None, False))

    def test_withheld_sale_reversal_and_withheld_items_fail_totals_closed(self):
        # (1) Withheld sale reversal prevents reporting sold item as no_longer_held.
        self.items([["I1", "home", "asset", "Home", "Aster", ""]])
        self.balances([["B1", "2090-01-01", "home", "USD", "500000", "asset", "Aster", "", ""]])
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "reverses", "review", "note"],
            [
                ["T1", "sale-1", "", "", "home", "whole", "Birch", "2090-06-01", "sale", "500000", "USD", "", "verified", ""],
                ["T2", "rev-1", "", "", "home", "whole", "Birch", "2090-07-01", "reversal", "500000", "USD", "sale-1", "verified", ""],
            ],
        )
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, self.rowid("financial-chronology", "transfers", "T2"), ["restricted"], why="withhold reversal")
        res = self.project(as_of="2090-08-01", boundary="ai")
        home = self.item(res, "home")
        self.assertTrue(home["lifetime"]["withheld"])
        self.assertEqual(home["lifetime"]["state"], "unresolved_withheld")
        self.assertEqual(home["value"]["state"], "unresolved_withheld")
        self.assertIsNone(home["value"]["amount"])
        self.assertTrue(home["value"]["withheld_coverage"])
        self.assertEqual((res["totals"]["values"][0]["amount"], res["totals"]["values"][0]["complete"]), (None, False))
        self.assertEqual((res["totals"]["net"][0]["amount"], res["totals"]["net"][0]["complete"]), (None, False))
        self.assertNotIn("rev-1", json.dumps(res))

        # (2) Withheld item marks value and net totals incomplete even when no balances are withheld.
        ws2 = workspace.init(self.root / "ws_withheld_item", "research-archive")
        packages.install(ws2, ROOT / "packages/accounting")
        packages.install(ws2, ROOT / "packages/financial-chronology")
        for pkg, ds, cols, rows in (
            ("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
             [["I1", "home", "asset", "Home", "Aster", ""], ["I2", "vault", "asset", "Vault", "Aster", ""]]),
            ("accounting", "balances",
             ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
             [["B1", "2090-01-01", "home", "USD", "500000", "asset", "Aster", "", ""]]),
        ):
            p = self.root / ("withheld_item_" + ds + ".csv")
            with p.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(cols)
                writer.writerows(rows)
            package_tables.import_table(ws2, pkg, ds, p, table=ds + "_wi", why="invented withheld item")
        workspace.set_fence_policy(ws2.root, "financial", [])
        records.set_fences(ws2, "items_wi/I2", ["restricted"], why="withhold item")
        res2 = finance.project(ws2, self.request(as_of="2090-06-30", boundary="ai"))
        self.assertEqual(res2["coverage"]["datasets"]["financial-chronology.items"]["withheld"], 1)
        self.assertEqual((res2["totals"]["values"][0]["known_amount"], res2["totals"]["values"][0]["amount"],
                          res2["totals"]["values"][0]["complete"]), ("500000", None, False))
        self.assertEqual((res2["totals"]["net"][0]["known_amount"], res2["totals"]["net"][0]["amount"],
                          res2["totals"]["net"][0]["complete"]), ("500000", None, False))
        self.assertNotIn("vault", json.dumps(res2))


    def test_notes_and_constant_balances_never_create_known_stock_or_complete_totals(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        binding = self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", "older usable balance"],
            ["B2", "2090-06-01", "camera", "USD", "500.00", "asset", "Aster", "", "latest notes balance"],
        ])
        latest = self.rowid("accounting", "balances", "B2")
        records.set_fences(self.ws, latest, ["notes"], why="mark latest invented balance as notes")
        noted = self.project()
        value = self.item(noted, "camera")["value"]
        self.assertEqual((value["state"], value["amount"], value["observation"]), ("unknown", None, latest))
        observations = self.item(noted, "camera")["value_observations"]
        self.assertEqual([row["amount"] for row in observations], ["100.00", None])
        self.assertEqual(observations[-1]["recorded_amount"], "500.00")
        for measure in ("values", "net"):
            total = self.total(noted, measure, party="Aster")
            self.assertEqual((total["amount"], total["known_amount"], total["complete"]), (None, None, False))
        finding = next(issue for issue in noted["issues"] if issue["code"] == "value_evidence_required")
        self.assertEqual(finding["origin"]["id"], latest)

        records.set_fences(self.ws, latest, [], why="restore invented balance before constant test")
        package_tables.bind(
            self.ws, "accounting", "balances", binding["table"],
            constants={"balance": "500.00"}, why="supply invented balance through a binding constant",
        )
        constant = self.project()
        constant_value = self.item(constant, "camera")["value"]
        self.assertEqual((constant_value["state"], constant_value["amount"], constant_value["observation"]),
                         ("unknown", None, latest))
        self.assertTrue(all(row["amount"] is None for row in self.item(constant, "camera")["value_observations"]))
        for measure in ("values", "net"):
            self.assertIsNone(self.total(constant, measure, party="Aster")["amount"])
            self.assertFalse(self.total(constant, measure, party="Aster")["complete"])
        self.assertIn("value_evidence_required", {issue["code"] for issue in constant["issues"]})

    def test_only_a_balance_that_could_change_a_value_holds_back_its_total(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""], ["I2", "boat", "asset", "Boat", "Birch", ""]])
        path = self.root / "labeled_balances.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows([
                ["id", "date", "account", "balance", "owner"],
                ["B1", "2088-01-01", "camera", "not a number", "Aster"],  # unreadable, and long replaced
                ["B2", "2089-01-01", "camera", "90.00", "Aster"],         # a note, and replaced
                ["B3", "2090-06-01", "camera", "100.00", "Aster"],
                ["B4", "2090-06-02", "boat", "900.00", "Birch"],          # the boat's latest balance is a note
            ])
        package_tables.import_table(self.ws, "accounting", "balances", path, table="labeled",
                                    constants={"currency": "USD", "kind": "asset"}, why="an export of assets in one currency")
        for key in ("labeled/B2", "labeled/B4"):
            records.set_fences(self.ws, key, ["notes"], why="mark an invented balance as a note")
        result = self.project()
        self.assertEqual(self.item(result, "camera")["value"]["amount"], "100.00")
        for measure in ("values", "net"):
            aster, birch = self.total(result, measure, party="Aster"), self.total(result, measure, party="Birch")
            self.assertEqual((aster["amount"], aster["complete"]), ("100.00", True), measure)
            self.assertEqual((birch["amount"], birch["complete"]), (None, False), measure)

        records.set_fences(self.ws, "labeled/B2", [], why="a balance after all")
        older = self.project(values=["labeled/B2"])
        self.assertEqual(self.total(older, "values", party="Aster")["amount"], "90.00", "a newer readable balance is the person's to pass over")
        records.set_fences(self.ws, "labeled/B3", ["notes"], why="the newest is a note")
        held = self.total(self.project(values=["labeled/B2"]), "values", party="Aster")
        self.assertEqual((held["known_amount"], held["amount"], held["complete"]), ("90.00", None, False))

    def test_explicit_value_remains_observation_but_coverage_blocks_totals(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "sensor", "asset", "Sensor", "Aster", ""],
        ])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", "explicit older value"],
            ["B2", "2090-06-01", "camera", "USD", "200.00", "asset", "Aster", "", "newer blocked value"],
            ["B3", "2090-05-01", "sensor", "USD", "50.00", "asset", "Aster", "", "known sensor value"],
        ])
        selected = self.rowid("accounting", "balances", "B1")
        blocked = self.rowid("accounting", "balances", "B2")
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, blocked, ["restricted"], why="withhold newer invented balance")
        result = self.project(values=[selected], boundary="ai")
        value = self.item(result, "camera")["value"]
        self.assertEqual((value["state"], value["amount"], value["basis"], value["observation"]),
                         ("known", "100.00", "request", selected))
        for measure in ("values", "net"):
            total = self.total(result, measure, party="Aster")
            self.assertEqual((total["known_amount"], total["amount"], total["complete"]), ("100.00", None, False))
        self.assertTrue(any(issue["code"] == "value_coverage_withheld" and issue.get("item") == "camera"
                            for issue in result["issues"]))

        records.set_fences(self.ws, blocked, [], why="reveal newer invented balance")
        invalid_path = self.root / "invalid_decimal_balances.csv"
        with invalid_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"])
            writer.writerow(["B5", "2090-06-15", "camera", "USD", "not-a-number", "asset", "Aster", "", "invalid later amount"])
        package_tables.import_table(
            self.ws, "accounting", "balances", invalid_path, table="balances_invalid_decimal",
            why="invented valid-date invalid-decimal balance",
        )
        invalid = self.project(values=[selected])
        invalid_value = self.item(invalid, "camera")["value"]
        self.assertEqual((invalid_value["amount"], invalid_value["observation"], invalid_value["basis"]),
                         ("100.00", selected, "request"))
        for measure in ("values", "net"):
            total = self.total(invalid, measure, party="Aster")
            self.assertEqual((total["known_amount"], total["amount"], total["complete"]), ("150.00", None, False))
        self.assertTrue(any(issue["code"] == "invalid_value_observation"
                            and issue["origin"]["id"] == "balances_invalid_decimal/B5" for issue in invalid["issues"]))

        path = self.root / "unplaceable_balances.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"])
            writer.writerow(["B4", "2090-02-30", "camera", "USD", "999.00", "asset", "Aster", "", "unplaceable"])
        package_tables.import_table(
            self.ws, "accounting", "balances", path, table="balances_unplaceable", why="invented unplaceable balance",
        )
        corrupt = self.project(values=[selected])
        self.assertEqual(self.item(corrupt, "camera")["value"]["amount"], "100.00")
        for measure in ("values", "net"):
            total = self.total(corrupt, measure, party="Aster")
            self.assertEqual((total["known_amount"], total["amount"], total["complete"]), ("100.00", None, False))
        self.assertTrue(any(issue["code"] == "invalid_value_observation"
                            and issue["origin"]["id"] == "balances_unplaceable/B4" for issue in corrupt["issues"]))

    def test_invalid_and_unplaceable_items_keep_subtotal_but_null_final_totals(self):
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", ""],
            ["I2", "gadget", "widget", "Invalid kind", "Aster", ""],
            ["I3", "untitled", "asset", "", "Aster", ""],
            ["I4", "misfit", "asset", "Misfit", "Aster", "", "extra cell"],
        ])
        self.balances([["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]])
        result = self.project()
        self.assertEqual(self.item(result, "camera")["value"]["amount"], "100.00")
        for measure in ("values", "net"):
            total = self.total(result, measure, party="Aster")
            self.assertEqual((total["known_amount"], total["amount"], total["complete"]), ("100.00", None, False))
            self.assertEqual((total["known_count"], total["unknown_count"]), (1, 0))
        codes = {issue["code"] for issue in result["issues"]}
        self.assertTrue({"invalid_item_kind", "invalid_item"} <= codes)
        invalid_ids = {issue["origin"]["id"] for issue in result["issues"] if issue["code"] == "invalid_item"}
        self.assertTrue({self.rowid("financial-chronology", "items", "I3"),
                         self.rowid("financial-chronology", "items", "I4")} <= invalid_ids)


if __name__ == "__main__":
    unittest.main()
