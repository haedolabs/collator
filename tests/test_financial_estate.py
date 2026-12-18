"""Estate comparisons over invented, independently dated Accounting and Financial Chronology records."""
import csv
import json
import os
from copy import deepcopy
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, estate_statement_coverage, financial_estate, owned, package_tables, packages, records, sources, tables, workspace
from _helpers import TempCache
from test_statement_register import Fixture as StatementFixture


class EstateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.ws = workspace.init(self.root / "estate", "research-archive")
        for name in ("accounting", "financial-chronology"):
            packages.install(self.ws, ROOT / "packages" / name)
        self.request = dict(start="2090-06-07", end="2090-07-11", before_since="2090-06-01",
                            after_since="2090-07-10", currency="USD")

    def take(self, dataset, rows):
        package = "accounting" if dataset in ("balances", "transactions") else "financial-chronology"
        path = self.root / (dataset + ".json")
        path.write_text(json.dumps(rows))
        return package_tables.import_table(self.ws, package, dataset, path, table=dataset, why="Invented estate records")

    def read(self, **changes):
        return financial_estate.compare(self.ws, {**self.request, **changes})

    def test_display_groups_all_ledger_postings_without_reclassifying_or_changing_proof(self):
        packages.install(self.ws, ROOT / "packages/divorce-finance")
        self.take("milestones", [
            dict(id=key, milestone=key, kind=kind, date=day, posture="agreed")
            for key, kind, day in (("M", "marriage", "2090-06-08"), ("S", "financial_separation", "2090-07-01"),
                                   ("J", "decree", "2090-07-11"))
        ])
        self.take("transactions", [
            dict(id=k, transaction_id=k, account=account, date=day, kind=kind, currency=currency, amount=amount,
                 category="Housing" if k == "c" else "", payee="Aster" if k == "c" else "")
            for k, account, day, kind, currency, amount in (
                ("a", "Café", "2090-06-07", "income", "USD", "800000000000000000000000000000.01"),
                ("b", "Café", "2090-06-08", "transfer", "USD", "-8.91"),
                ("c", "Cafe\u0301", "2090-07-01", "expense", "USD", "-2.01"),
                ("d", "Cafe\u0301", "2090-07-11", "transfer", "USD", "8.91"),
                ("e", "Café", "2090-07-11", "income", "EUR", "1.23"),
                ("f", "Café", "2090-06-06", "income", "USD", "2.34"),
            )
        ])
        request = dict(self.request, selected={"milestones": ["M", "S", "J"]})
        display = financial_estate.compare_for_display(self.ws, request)
        movement = display.pop("movement")
        self.assertEqual(display, self.read(**request))
        self.assertEqual(movement["input_sha256"], display["provenance"]["input_sha256"])
        self.assertEqual(movement["total"]["credits"], "800000000000000000000000000008.92")
        self.assertEqual(movement["total"]["debits"], "10.92")
        self.assertEqual(movement["total"]["net"], "799999999999999999999999999998.00")
        self.assertEqual([r["name"] for r in movement["account"]], ["Café", "Cafe\u0301"])
        self.assertEqual([(r["name"], r["net"]) for r in movement["phase"]], [
            ("before_marriage", "800000000000000000000000000000.01"), ("marriage", "-8.91"),
            ("financial_separation", "-2.01"), ("post_decree", "8.91")])
        self.assertEqual(movement["phase"][1]["end"], "2090-06-30")
        self.assertIsNone(movement["phase"][0]["debits"])
        for field in ("phase", "account", "category", "payee"):
            self.assertEqual(sorted(i for group in movement[field] for i in group["indices"]), list(range(4)))
        payee = next(group for group in movement["payee"] if group["name"] == "Aster")
        self.assertEqual([display["flows"][i]["transaction"] for i in payee["indices"]], ["c"])
        self.assertEqual(display["after_flow"]["totals"]["income"]["state"], "no_contributors")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaisesRegex(financial_estate.EstateError, "person"):
            financial_estate.compare_for_display(self.ws, request)

    def test_movement_distinguishes_unknown_zero_empty_and_withheld(self):
        from collator.ledger_movement import movement
        self.take("transactions", [
            dict(id=k, transaction_id=k, account=k, date="2090-06-07", kind="transfer", currency="USD", amount=value)
            for k, value in (("a", "0.00"), ("b", "unclear"))
        ])
        data = self.read()
        view = movement(data)
        self.assertIsNone(view["total"]["net"])
        self.assertEqual(view["total"]["state"], "partial")
        self.assertEqual({r["name"]: r["net"] for r in view["account"]}, {"a": "0", "b": None})
        data["after"]["coverage"]["datasets"]["accounting.transactions"]["withheld"] = 1
        hidden = movement(data)
        self.assertTrue(all(r["state"] == "unknown_coverage" and r["net"] is None for r in hidden["account"]))
        self.assertEqual(movement(self.read(start="2090-06-08"))["total"]["state"], "no_contributors")

    def test_frozen_stocks_inclusive_flow_intervals_and_full_window(self):
        self.take("items", [
            dict(id="I", item="fund", kind="asset", title="Fund", owner="Catalog party"),
            dict(id="D", item="loan", kind="debt", title="Loan"),
            dict(id="F", item="future", kind="asset", title="Later acquisition", acquired="2090-07-12"),
        ])
        self.take("balances", [
            dict(id="B1", account="fund", kind="asset", currency="USD", date="2090-06-05", balance="80", owner="Aster"),
            dict(id="B2", account="fund", kind="asset", currency="USD", date="2090-06-20", balance="95.100000000000000000001", owner="Birch"),
            dict(id="B3", account="fund", kind="asset", currency="USD", date="2090-07-01", balance="110", owner="Aster"),
            dict(id="D1", account="loan", kind="debt", currency="USD", date="2090-06-18", balance="10"),
        ])
        self.take("transactions", [
            dict(id=key, transaction_id=key, account="fund", currency=currency, date=day, kind=kind, amount=amount)
            for key, currency, day, kind, amount in (
                ("P0", "USD", "2090-06-01", "income", "0"), ("P1", "USD", "2090-06-07", "income", "1.50"),
                ("P2", "USD", "2090-06-15", "transfer", "80"), ("P3", "USD", "2090-07-10", "expense", "-3.50"),
                ("P4", "USD", "2090-07-11", "expense", "-2"), ("P5", "EUR", "2090-07-11", "income", "999"),
            )
        ])
        request = dict(selected={"values": ["balances/B2"]})
        result = self.read(**request)
        before, after = result["before_flow"], result["after_flow"]
        self.assertEqual(before["totals"]["assets"]["amount"], "80")
        self.assertEqual(before["totals"]["assets"]["items"], ["fund"])
        self.assertEqual(before["totals"]["net"]["state"], "partial")
        self.assertIsNone(before["totals"]["debts"]["amount"])
        self.assertEqual(after["totals"]["assets"]["observations"], ["balances/B2"])
        self.assertEqual(after["totals"]["net"]["amount"], "85.100000000000000000001")
        fund = next(row for row in after["items"] if row["item"] == "fund")
        self.assertEqual((fund["stable_owner"], fund["observed_owner"], fund["value"]["date"]),
                         ("Catalog party", "Birch", "2090-06-20"))
        self.assertEqual(fund["value"]["origin"]["id"], "balances/B2")
        self.assertEqual(before["totals"]["income"]["amount"], "1.50")
        self.assertEqual(after["totals"]["spending"]["amount"], "5.50")
        self.assertEqual([r["id"] for r in before["flows"]], ["transactions/P0", "transactions/P1"])
        self.assertEqual(after["totals"]["spending"]["transactions"], ["transactions/P3", "transactions/P4"])
        self.assertEqual(after["totals"]["income"]["state"], "no_contributors")
        self.assertEqual([r["transaction"] for r in result["flows"]], ["P1", "P2", "P3", "P4"])
        self.assertFalse(result["flows"][1]["included_in_flow_totals"])
        self.assertEqual(result["phases"], [])
        self.assertEqual(result["before"]["request"]["selected"]["values"], [])
        self.assertEqual(result["after"]["request"]["selected"]["values"], ["balances/B2"])
        same_day = self.read(start="2090-07-11", before_since="2090-07-11", after_since="2090-07-11", **request)
        self.assertEqual(same_day["before_flow"], same_day["after_flow"])
        self.assertEqual(same_day["before_flow"]["totals"]["spending"]["amount"], "2")

    def test_sourced_phase_bounds_and_separate_entry_and_effective_places(self):
        packages.install(self.ws, ROOT / "packages/divorce-finance")
        self.take("milestones", [
            dict(id=key, milestone=key, kind=kind, date=day, posture=posture)
            for key, kind, day, posture in (
                ("D", "dating", "2090-05-15", "agreed"), ("M", "marriage", "2090-06-07", "reviewed"),
                ("S", "financial_separation", "2090-06-30", "agreed"), ("J", "decree", "2090-07-10", "ordered"),
            )
        ])
        text = self.root / "order.txt"
        text.write_text("The order was entered on June 5.\nThe order takes effect on July 1.\nIt ends July 9.\n")
        sid = sources.add_paths(self.ws, [text]).added[0]["id"]
        path = self.root / "positions.csv"
        row = dict(id="O", position="July order", kind="order", entry="2090-06-05", effective="2090-07-01", termination="2090-07-09",
                   entry_source=sid + "#l1", effective_source=sid + "#l2", termination_source=sid + "#l3")
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(row))
            writer.writeheader()
            writer.writerow(row)
        schema = tables.infer([row])
        schema["rests_on"] = [{"source": name} for name in ("entry_source", "effective_source", "termination_source")]
        tables.add_table(self.ws, path, name="orders", schema=schema, why="Invented order dates")
        package_tables.bind(self.ws, "financial-chronology", "positions", "orders", mapping={"date": "entry"},
                            why="Identify the entered and effective dates separately")
        result = self.read(selected={"milestones": ["J", "M", "S", "D"]}, position="July order")
        self.assertEqual([(p["id"], p["since"], p["until"]) for p in result["phases"]], [
            ("dating", "2090-05-15", "2090-06-07"), ("marriage", "2090-06-07", "2090-06-30"),
            ("financial_separation", "2090-06-30", "2090-07-10"), ("post_decree", "2090-07-10", None),
        ])
        hashes = {source["id"]: source["sha256"] for source in result["provenance"]["sources"]}
        for phase in result["phases"]:
            for origin in phase["provenance"]:
                self.assertTrue(origin["at"].endswith("/col:date"))
                self.assertEqual(origin["source_sha256"], hashes[origin["source"]])
        effective, termination = [e for e in result["events"] if e.get("position") == "July order"]
        self.assertEqual((effective["id"], effective["row_id"], effective["date_field"], effective["date"]),
                         ("orders/O#effective", "orders/O", "effective", "2090-07-01"))
        self.assertEqual([r["at"] for r in effective["references"]], [sid + "#l2"])
        self.assertTrue(effective["origin"]["at"].endswith("/col:effective"))
        self.assertEqual(effective["reference_scope"], "field")
        self.assertEqual((termination["id"], termination["date_field"], termination["references"][0]["at"]),
                         ("orders/O#termination", "termination", sid + "#l3"))
        earlier = self.read(start="2090-06-01", selected={"milestones": ["D", "S"]})
        entry, = [e for e in earlier["events"] if e["id"] == "orders/O"]
        self.assertEqual([r["at"] for r in entry["references"]], [sid + "#l1"])
        dating = next(p for p in earlier["phases"] if p["id"] == "dating")
        self.assertIsNone(dating["until"])
        self.assertIn("phase_unsupported", [issue["code"] for issue in earlier["phase_limitations"]])
        self.assertEqual(self.read()["phases"], [])

        owned.own(self.ws, "orders", why="Maintain the invented order register")
        owned.write(self.ws, "orders", "set", "O", {"effective": "2090-07-02"}, why="Correct the recorded effective day")
        corrected = next(e for e in self.read()["events"] if e["id"] == effective["id"])
        self.assertEqual((corrected["date"], corrected["origin"]["scope"], corrected["origin"]["at"]),
                         ("2090-07-02", "row", effective["origin"]["origin"]))
        text.write_text(text.read_text().replace("July 1", "July 2"))
        sources.add_paths(self.ws, [text], supersede=True)
        with self.assertRaisesRegex(financial_estate.EstateError, "superseded"):
            self.read()

    def test_transfer_review_action_and_reversal_marker_do_not_disclose_a_withheld_target(self):
        self.take("items", [dict(id="I", item="fund", title="Fund", kind="asset")])
        self.take("classifications", [dict(id="C", decision="C", item="fund", component="whole", date="2090-06-01",
                                           classification="shared", posture="ordered")])
        common = dict(item="fund", component="whole", party="Aster")
        self.take("transfers", [
            dict(common, id="T0", transfer="withheld-installment", kind="payment", date="2090-06-09", amount="10", currency="USD"),
            dict(common, id="T1", transfer="change-title", kind="retitling", date="2090-06-10", review="disputed"),
            dict(common, id="T2", transfer="return-credit", kind="payment", date="2090-06-11", review="pending",
                 amount="10", currency="USD", reverses="withheld-installment"),
            dict(common, id="T3", transfer="reverse-title", kind="Reversal", date="2090-06-12"),
            dict(common, id="T4", transfer="signed-payment", kind="payment", date="2090-06-13", amount="-2", currency="USD"),
        ])
        workspace.set_fence_policy(self.ws.root, "financial", ["ai", "local"])
        workspace.set_fence_policy(self.ws.root, "restricted", ["export"])
        records.set_fences(self.ws, "transfers/T0", ["restricted"], why="Withhold one invented transfer on export")
        result = self.read(for_export=True, selected={"classifications": ["C"]})
        events = {row["transfer"]: row for row in result["events"] if row["event"] == "actual_transfer"}
        self.assertEqual({key: (row["review"], row["transfer_kind"], row["is_reversal"]) for key, row in events.items()}, {
            "change-title": ("disputed", "retitling", False), "return-credit": ("pending", "payment", True),
            "reverse-title": (None, "Reversal", True), "signed-payment": (None, "payment", False),
        })
        self.assertIsNone(events["change-title"]["amount"])
        self.assertTrue(all(isinstance(row["is_reversal"], bool) and "reverses" not in row for row in events.values()))
        self.assertNotIn("withheld-installment", json.dumps(result))

    def test_statement_evidence_and_coverage_states_enter_the_same_fingerprint(self):
        fixture = StatementFixture(self.root, "court-matter")
        self.ws = fixture.ws
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.take("items", [dict(id="I", item="Checking", title="Invented checking", kind="asset")])
        self.request = dict(start="2090-01-01", end="2090-05-31", before_since="2090-01-01", after_since="2090-05-01", currency="USD")
        workspace.set_fence_policy(self.ws.root, "financial", ["local", "ai"])
        display = self.read()
        rows = display["statement_coverage"]
        self.assertEqual({row["state"] for row in rows}, {"declared", "missing", "unknown_coverage"})
        sources_by_id = {s["id"]: s["sha256"] for s in display["provenance"]["sources"]}
        for ref in (ref for row in rows for ref in row["origins"]):
            self.assertEqual(sources_by_id[ref["source"]], ref["source_sha256"])
        self.assertIn(fixture.inventories["checking"], sources_by_id)
        self.assertIn(fixture.sources["checking_jan"], sources_by_id)
        exported = self.read(for_export=True)
        self.assertEqual(display["provenance"]["input_sha256"], exported["provenance"]["input_sha256"])

        read_periods = estate_statement_coverage.read
        def without_gap(*args):
            return [row for row in read_periods(*args) if row["state"] != "missing"]
        with patch.object(estate_statement_coverage, "read", without_gap):
            other = self.read()
        self.assertEqual(display["provenance"]["sources"], other["provenance"]["sources"])
        self.assertNotEqual(display["provenance"]["input_sha256"], other["provenance"]["input_sha256"])

    def test_export_fingerprints_on_the_stock_matter_bind_details_and_record(self):
        example = runpy.run_path(str(ROOT / "examples/divorce-case/finance_check.py"))
        fixture = json.loads(example["FIXTURE"].read_text())
        self.ws = example["build"](self.root, fixture)
        self.request = dict(start="2026-05-31", end="2026-08-31", before_since="2026-05-01",
                            after_since="2026-06-01", currency="USD")
        restricted = self.read()
        digest = restricted["provenance"]["input_sha256"]
        with self.assertRaisesRegex(financial_estate.EstateError, "inputs changed"):
            financial_estate.compare(self.ws, {**self.request, "for_export": True}, expected_input_sha256=digest)
        workspace.set_fence_policy(self.ws.root, "financial", ["ai", "local"])
        log = self.ws.records_log.read_bytes()
        display = self.read(position=fixture["expected"]["positions"]["order"])
        digest = display["provenance"]["input_sha256"]
        exported = financial_estate.compare(self.ws, {**display["request"], "for_export": True}, expected_input_sha256=digest)
        self.assertEqual(digest, exported["provenance"]["input_sha256"])
        self.assertEqual(display["provenance"]["source_revision_sha256"], exported["provenance"]["source_revision_sha256"])
        self.assertNotEqual(display["provenance"]["read_sha256"], exported["provenance"]["read_sha256"])
        self.assertEqual(display["provenance"]["inputs"], exported["provenance"]["inputs"])
        self.assertEqual(self.ws.records_log.read_bytes(), log)
        for checkpoint in ("before_flow", "after_flow"):
            self.assertEqual([display[checkpoint]["totals"][kind]["amount"] for kind in ("assets", "debts", "net")],
                             ["640000", "210000", "430000"])
        transfer, = [row for row in display["events"] if row["event"] == "actual_transfer"]
        self.assertEqual((transfer["amount"], transfer["party"], transfer["item"]), ("40000", "respondent", "checking"))
        for section in ("award_performance", "property_traces"):
            snapshot = deepcopy(display["after"])
            self.assertTrue(snapshot[section])
            snapshot[section] = []
            self.assertNotEqual(financial_estate._checkpoint_digest(snapshot), financial_estate._checkpoint_digest(display["after"]))
        with self.assertRaisesRegex(financial_estate.EstateError, "inputs changed"):
            financial_estate.compare(self.ws, {**display["request"], "after_since": "2026-07-01"}, expected_input_sha256=digest)
        owned.own(self.ws, "accounting_balances", why="Maintain the invented ledger")
        with self.assertRaisesRegex(financial_estate.EstateError, "inputs changed"):
            financial_estate.compare(self.ws, exported["request"], expected_input_sha256=digest)

    def test_selection_and_source_boundaries_fail_closed(self):
        self.take("items", [dict(id="I", item="fund", title="Fund", kind="asset")])
        self.take("balances", [dict(id="B", date="2090-06-07", account="fund", kind="asset", currency="CAD", balance="40")])
        self.take("milestones", [dict(id="M", milestone="later", date="2090-08-20", kind="review", posture="agreed")])
        for selected in ({"values": ["balances/B"]}, {"values": ["absent"]}, {"milestones": ["later"]}):
            with self.subTest(selected=selected), self.assertRaises(financial_estate.EstateError):
                self.read(selected=selected)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaisesRegex(financial_estate.EstateError, "person"):
            self.read()
        workspace.set_fence_policy(self.ws.root, "restricted", ["evidence"])
        records.set_fences(self.ws, "items/I", ["restricted"], why="Invented evidence-only exclusion")
        with self.assertRaises(financial_estate.EstateError) as caught:
            self.read()
        self.assertEqual(caught.exception.code, "ineligible_input")
        self.assertNotIn("items/I", str(caught.exception))

    def test_expired_in_window_component_attributions_enforce_fences_supersession_and_provenance(self):
        self.ws = workspace.init(self.root / "court-expired-ca", "court-matter")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)
        workspace.set_fence_policy(self.ws.root, "financial", ["ai", "local"])
        workspace.set_fence_policy(self.ws.root, "mediation", [])
        workspace.set_fence_audiences(self.ws.root, "mediation", [], ["court"])

        self.take("items", [dict(id="I1", item="fund", kind="asset", title="Fund", owner="Aster")])
        self.take("balances", [
            dict(id="B1", account="fund", kind="asset", currency="USD", date="2090-06-01", balance="1000", owner="Aster"),
            dict(id="B2", account="fund", kind="asset", currency="USD", date="2090-06-20", balance="1000", owner="Aster"),
            dict(id="B3", account="fund", kind="asset", currency="USD", date="2090-07-15", balance="1000", owner="Aster"),
        ])
        self.take("milestones", [dict(id="M1", milestone="M1", kind="marriage", date="2090-05-01", posture="agreed")])
        self.take("classifications", [
            dict(id="C1", decision="C1", item="fund", component="whole", classification="marital",
                 posture="ordered", date="2090-05-15"),
        ])
        ca_path = self.root / "ca.csv"
        ca_path.write_text(
            "id,attribution,item,basis,kind,date,until,classification,amount,currency,review,reviewer\n"
            "CA1,a1,fund,balances/B1,balance,2090-06-15,2090-07-01,nonmarital,400,USD,reviewed,Elm\n",
            encoding="utf-8",
        )
        ca_binding = package_tables.import_table(self.ws, "financial-chronology", "component_attributions", ca_path,
                                                 table="ca", why="Invented expired in-window attribution")
        records.set_fences(self.ws, "ca/CA1", ["mediation"], why="Mediation-fenced attribution")

        req = dict(start="2090-06-01", end="2090-07-15", before_since="2090-06-01", after_since="2090-07-01",
                   currency="USD", selected={"milestones": ["M1"], "classifications": ["C1"]})
        # Display read succeeds and includes ca/CA1 and its source in provenance.
        display = financial_estate.compare(self.ws, req)
        self.assertIn("ca/CA1", {row["id"] for row in display["provenance"]["inputs"]})
        self.assertIn(ca_binding["source"], {row["id"] for row in display["provenance"]["sources"]})
        self.assertIn("mediation", display["provenance"]["handling"])

        # Export read must fail closed when mediation is kept from court.
        with self.assertRaises(financial_estate.EstateError) as caught:
            financial_estate.compare(self.ws, {**req, "for_export": True})
        self.assertEqual(caught.exception.code, "ineligible_input")

        # Allowing court/opposing-counsel permits export and archive replay; later restricting opposing-counsel blocks replay.
        workspace.set_fence_audiences(self.ws.root, "mediation", [], [])
        exported = financial_estate.compare(self.ws, {**req, "for_export": True})
        frozen = exported["provenance"]["input_sha256"]
        self.assertIn("ca/CA1", {row["id"] for row in exported["provenance"]["inputs"]})
        replayed = financial_estate.compare_before_transaction_dates(self.ws, {**req, "for_export": True},
                                                                     expected_input_sha256=frozen)
        self.assertEqual(replayed["provenance"]["input_sha256"], frozen)

        workspace.set_fence_audiences(self.ws.root, "mediation", [], ["court", "opposing-counsel"])
        with self.assertRaises(financial_estate.EstateError) as caught:
            financial_estate.compare_before_transaction_dates(self.ws, {**req, "for_export": True},
                                                              expected_input_sha256=frozen)
        self.assertEqual(caught.exception.code, "ineligible_input")

        # Superseding ca.csv must fail closed with ineligible_source on fresh export.
        workspace.set_fence_audiences(self.ws.root, "mediation", [], [])
        ca_path.write_text(ca_path.read_text(encoding="utf-8").replace("400", "450"), encoding="utf-8")
        sources.add_paths(self.ws, [ca_path], supersede=True)
        with self.assertRaises(financial_estate.EstateError) as caught:
            financial_estate.compare(self.ws, {**req, "for_export": True})
        self.assertEqual(caught.exception.code, "ineligible_source")


if __name__ == "__main__":
    unittest.main()
