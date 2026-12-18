"""Award terms, dated performance, and evidence coverage in invented matters."""
import json
import tempfile
import unittest
from decimal import localcontext
from pathlib import Path

from collator import ROOT, award_performance, financial_chronology, package_tables, packages, records, workspace
from _helpers import TempCache


def allocation(key="cash-award", **fields):
    return {"allocation": key, "position": "order", "item": "account", "component": "whole", "party": "Cedar",
            **fields}


def payment(key, day, amount, **fields):
    return {**allocation(), "transfer": key, "date": day, "kind": "payment", "amount": amount,
            "currency": "USD", **fields}


class AwardPerformanceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.ws = workspace.init(self.root / "workspace", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")

    def take(self, dataset, rows, table=None, constants=None):
        package = "accounting" if dataset == "balances" else "financial-chronology"
        table = table or dataset + "_rows"
        path = self.root / (table + ".json")
        path.write_text(json.dumps([{"id": f"R{i}", **row} for i, row in enumerate(rows, 1)]), encoding="utf-8")
        package_tables.import_table(
            self.ws, package, dataset, path, table=table, constants=constants, why="invented award",
        )

    def load(self, awards, transfers=(), balances=None, **position):
        self.take("items", [{"item": "account", "kind": "asset", "title": "Reserve account", "owner": "Joint"}])
        self.take("positions", [{"position": "order", "kind": "order", "date": "2090-07-01",
                                 "effective": "2090-07-05", **position}])
        self.take("allocations", awards)
        if transfers:
            self.take("transfers", transfers)
        if balances is None:
            balances = [{"date": "2090-06-30", "balance": "40000", "owner": "Joint"}]
        if balances:
            self.take("balances", [{"account": "account", "currency": "USD", "kind": "asset", **row} for row in balances])

    def snapshot(self, day="2090-07-31", **options):
        return financial_chronology.project(self.ws, {"as_of": day, "currency": "USD", **options})

    def award(self, *args, **kwargs):
        row, = self.snapshot(*args, **kwargs)["award_performance"]
        return row

    def test_installments_and_reversals_through_the_cutoff(self):
        self.load([allocation(amount="40000", currency="USD", due="2090-07-22", performance_kind="cash",
                              coverage_through="2090-07-31")], [
            payment("first", "2090-07-06", "15000", kind="installment", review="verified"),
            payment("settlement", "2090-07-20", "25000"),
            payment("refund", "2090-07-25", "-5000", kind="reversal", reverses="settlement"),
        ])
        early = self.award("2090-07-02")
        self.assertEqual((early["instrument_date"], early["effective"], early["due"]),
                         ("2090-07-01", "2090-07-05", "2090-07-22"))
        self.assertEqual((early["state"], early["evidenced"], early["remaining"]), ("not_effective", None, None))
        before = self.snapshot("2090-07-05")
        self.assertEqual(before["remainders"][0]["unallocated_amount"], "0")
        self.assertEqual(before["award_performance"][0]["transfers"], [])
        self.assertIsNone(before["award_performance"][0]["evidenced"])
        self.assertIsNone(before["award_performance"][0]["remaining"])
        first = self.award("2090-07-06")
        self.assertEqual((first["basis"], first["required"], first["evidenced"], first["remaining"], first["state"]),
                         ("fixed_amount", "40000", "15000", "25000", "partial"))
        self.assertEqual(first["transfers"], ["first"])
        self.assertNotIn("settlement", json.dumps(first))
        self.assertEqual(self.award("2090-07-20")["state"], "fulfilled")
        late = self.award()
        self.assertEqual((late["evidenced"], late["remaining"], late["state"]), ("35000", "5000", "partial"))
        self.assertEqual(late["transfer_details"][-1]["reverses"], "settlement")
        self.assertEqual(late["transfer_details"][-1]["applied_amount"], "-5000")
        self.assertTrue(all(ref["origin"] and len(ref["source_sha256"]) == 64 for ref in late["origins"]))
        stale = self.award("2090-08-01")
        self.assertEqual((stale["evidenced"], stale["remaining"], stale["coverage"]), ("35000", None, "incomplete"))

    def test_coverage_and_review_belong_to_the_individual_award(self):
        terms = {"amount": "40000", "currency": "USD", "performance_kind": "cash"}
        self.load([allocation("complete", coverage_through="2090-07-31", **terms),
                   allocation("unstated", **terms),
                   allocation("undated", performance_coverage="complete", **terms),
                   allocation("gap", performance_coverage="incomplete", coverage_through="2090-07-31", **terms),
                   allocation("disputed", coverage_through="2090-07-31", review="disputed", **terms)],
                  [payment("payment-" + key, "2090-07-07", "15000", allocation=key)
                   for key in ("complete", "unstated", "undated", "gap", "disputed")])
        rows = {row["allocation"]: row for row in self.snapshot()["award_performance"]}
        self.assertTrue(all(row["evidenced"] == "15000" for row in rows.values()))
        self.assertEqual((rows["complete"]["coverage"], rows["complete"]["remaining"]), ("complete", "25000"))
        self.assertEqual((rows["unstated"]["coverage"], rows["unstated"]["remaining"]), ("unknown", None))
        self.assertEqual((rows["undated"]["coverage"], rows["undated"]["remaining"]), ("unknown", None))
        self.assertEqual((rows["gap"]["coverage"], rows["gap"]["remaining"]), ("incomplete", None))
        self.assertEqual((rows["disputed"]["state"], rows["disputed"]["remaining"]), ("disputed", None))

    def test_fixed_and_floating_valuations_are_independent_of_selected_snapshot_price(self):
        dated = dict(currency="USD", valuation_date="2090-06-30", valuation_observation="balances_rows/R1",
                     valuation_basis="instrument appraisal", performance_kind="cash")
        self.load([
            allocation("fixed", amount="40000", share="0.5", award_basis="fixed_amount", **dated),
            allocation("floating", amount="40000", share="0.5", award_basis="floating_share", **dated),
            allocation("marked", share="0.5", valuation_basis="as_of", performance_kind="cash"),
            allocation("component", component="equipment", share="0.25", currency="USD",
                       valuation_basis="agreed component value", valuation_amount="16000", valuation_date="2090-06-30"),
            allocation("unsupported-component", component="equipment", share="1", **dated),
            allocation("no-valuation", share="0.5"),
            allocation("legacy-both", amount="40000", currency="USD", share="0.5"),
            allocation("future-valuation", share="0.5", valuation_date="2090-08-01"),
        ], balances=[{"date": "2090-06-30", "balance": "100000.0000000000000000001", "owner": "Joint"},
                     {"date": "2090-07-18", "balance": "160000", "owner": "Joint"}])
        with localcontext() as context:
            context.prec = 5
            result = self.snapshot()
        rows = {row["allocation"]: row for row in result["award_performance"]}
        self.assertEqual(rows["fixed"]["required"], "40000")
        self.assertEqual(rows["floating"]["required"], "50000.00000000000000000005")
        self.assertEqual((rows["fixed"]["valuation_date"], rows["fixed"]["valuation_observation"],
                          rows["fixed"]["valuation_basis"]), ("2090-06-30", "balances_rows/R1", "instrument appraisal"))
        self.assertEqual((rows["floating"]["observed_date"], rows["floating"]["observed_amount"]), ("2090-07-18", "160000"))
        self.assertEqual(rows["component"]["required"], "4000.00")
        for key in ("unsupported-component", "no-valuation", "future-valuation"):
            self.assertIsNone(rows[key]["required"])
        chosen = self.snapshot(selected={"values": ["balances_rows/R1"]})
        marked = next(row for row in chosen["award_performance"] if row["allocation"] == "marked")
        self.assertEqual((marked["observed_date"], marked["valuation_date"], marked["required"]),
                         ("2090-06-30", "2090-07-18", "80000.0"))
        self.assertEqual(next(row for row in result["allocations"] if row["allocation"] == "floating")["projected_amount"],
                         rows["floating"]["required"])
        legacy = next(row for row in result["allocations"] if row["allocation"] == "legacy-both")
        self.assertEqual((legacy["projected_amount"], legacy["derived_share_amount"]), ("40000", None))
        self.assertNotIn("allocation_measure_conflict", [issue["code"] for issue in result["issues"]
                                                         if issue.get("allocation") == "legacy-both"])

    def test_title_and_lender_release_are_separate_acts_with_no_cash_credit(self):
        self.take("items", [{"item": "home", "title": "House", "kind": "asset", "owner": "joint"},
                            {"item": "loan", "title": "Home loan", "kind": "debt", "owner": "joint"}])
        self.take("balances", [{"account": "home", "date": "2090-07-15", "currency": "USD", "balance": "500000",
                                "kind": "asset", "owner": "joint"}])
        self.take("positions", [{"position": "order", "kind": "order", "date": "2090-07-01"}])
        self.take("allocations", [
            allocation("deed", item="home", performance_kind="title", share="1", coverage_through="2090-07-31"),
            allocation("discharge", item="loan", performance_kind="lender_release", amount="200000", currency="USD",
                       coverage_through="2090-07-31"),
        ])
        self.take("transfers", [
            payment("title-doc", "2090-07-17", "500000", allocation="deed", item="home", kind="retitling", share="1"),
            payment("release-doc", "2090-07-23", "", allocation="discharge", item="loan", kind="lender_release", currency=""),
            payment("release-cancelled", "2090-07-29", "", allocation="discharge", item="loan", kind="reversal",
                    reverses="release-doc", currency=""),
        ])
        rows = {row["allocation"]: row for row in self.snapshot("2090-07-18")["award_performance"]}
        self.assertEqual((rows["deed"]["observed_party"], rows["deed"]["observed_date"], rows["deed"]["party"]),
                         ("joint", "2090-07-15", "Cedar"))
        self.assertIsNone(rows["deed"]["evidenced"])
        self.assertIsNone(rows["deed"]["remaining"])
        self.assertEqual((rows["deed"]["transfers"], rows["deed"]["evidenced_share"]), (["title-doc"], "1"))
        self.assertEqual((rows["discharge"]["transfers"], rows["discharge"]["evidenced"], rows["discharge"]["remaining"]),
                         ([], None, None))
        release = next(row for row in self.snapshot("2090-07-23")["award_performance"] if row["allocation"] == "discharge")
        self.assertEqual((release["state"], release["transfers"], release["evidenced"]), ("evidenced", ["release-doc"], None))
        reversed_release = next(row for row in self.snapshot()["award_performance"] if row["allocation"] == "discharge")
        self.assertEqual(reversed_release["state"], "reversed")

    def test_disputed_and_unmatched_links_cannot_close_an_award(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash", coverage_through="2090-07-31"),
                   allocation("other", item="account", party="Birch", performance_kind="cash", amount="60",
                              currency="USD", coverage_through="2090-07-31")], [
            payment("first", "2090-07-06", "15000"), payment("disputed", "2090-07-07", "20000", review="disputed"),
            payment("wrong-party", "2090-07-07", "25000", party="Elm"),
            payment("wrong-item", "2090-07-07", "25000", item="land"),
            payment("wrong-component", "2090-07-07", "25000", component="machines"),
            payment("wrong-position", "2090-07-07", "25000", position="amendment"),
            payment("no-link", "2090-07-08", "25000", allocation=""),
            payment("unknown-award", "2090-07-08", "25000", allocation="missing"),
            payment("future-reversal", "2090-07-08", "1000", kind="reversal", reverses="august"),
            payment("too-large", "2090-07-08", "-15001", kind="reversal", reverses="first"),
            payment("wrong-currency", "2090-07-09", "25000", currency="EUR"),
            payment("not-cash", "2090-07-09", "25000", kind="deed"),
            payment("pending", "2090-07-09", "25000", review="pending"),
            payment("birch-receipt", "2090-07-09", "60", allocation="other", party="Birch"),
            payment("august", "2090-08-02", "1000"),
        ])
        rows = {row["allocation"]: row for row in self.snapshot()["award_performance"]}
        cash = rows["cash-award"]
        self.assertEqual((cash["transfers"], cash["evidenced"], cash["remaining"], cash["state"]),
                         (["first"], "15000", None, "disputed"))
        self.assertEqual(set(cash["problems"]), {"disputed", "unmatched_link", "unmatched_reversal", "excess_reversal",
                                                "currency_mismatch", "wrong_performance_kind", "unreviewed"})
        self.assertNotIn("august", json.dumps(cash))
        self.assertEqual((rows["other"]["remaining"], rows["other"]["state"]), ("0", "fulfilled"))

    def test_reversals_on_the_posting_day_and_conflicting_award_links(self):
        terms = {"amount": "40000", "currency": "USD", "performance_kind": "cash", "coverage_through": "2090-07-31"}
        self.load([allocation(**terms), allocation("other", party="Elm", **terms)], [
            payment("reverse", "2090-07-07", "15000", kind="reversal", reverses="first"),
            payment("first", "2090-07-07", "15000"), payment("later", "2090-07-10", "40000"),
            payment("wrong-award-refund", "2090-07-20", "100", allocation="other", party="Elm",
                    kind="reversal", reverses="later"),
            payment("elm", "2090-07-10", "40000", allocation="other", party="Elm"),
        ])
        early = next(row for row in self.snapshot("2090-07-07")["award_performance"] if row["party"] == "Cedar")
        self.assertEqual((early["transfers"], early["evidenced"], early["remaining"], early["state"]),
                         (["first", "reverse"], "0", "40000", "reversed"))
        for row in self.snapshot()["award_performance"]:
            self.assertEqual((row["evidenced"], row["remaining"], row["state"]), ("40000", None, "unresolved"))
            self.assertNotIn("wrong-award-refund", row["transfers"])

    def test_withheld_reversals_or_unplaceable_rows_prevent_an_exact_remainder(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash", coverage_through="2090-07-31")],
                  [payment("first", "2090-07-07", "15000"),
                   payment("hidden-refund", "2090-07-10", "5000", kind="reversal", reverses="first")])
        local = self.award()
        self.assertEqual((local["evidenced"], local["remaining"], local["coverage"]), ("10000", "30000", "complete"))
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "transfers_rows/R2", ["restricted"], why="withhold invented refund")
        for boundary in ({"boundary": "local"}, {"boundary": "ai"}, {"for_export": True}):
            with self.subTest(boundary=boundary):
                row = self.award(**boundary)
                self.assertEqual((row["transfers"], row["evidenced"], row["remaining"], row["coverage"]),
                                 (["first"], "15000", None, "incomplete"))
                self.assertNotIn("hidden-refund", json.dumps(row))
                self.assertNotIn("transfers_rows/R2", json.dumps(row))
        self.take("transfers", [payment("undated", "not a date", "50")], table="unplaced")
        unplaced = self.award()
        self.assertEqual((unplaced["evidenced"], unplaced["remaining"], unplaced["coverage"]), ("10000", None, "incomplete"))

    def test_competing_same_day_reversals_do_not_choose_a_row_by_file_order(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash", coverage_through="2090-07-31")],
                  [payment("first", "2090-07-07", "15000"),
                   payment("refund-a", "2090-07-08", "9000", kind="reversal", reverses="first"),
                   payment("refund-b", "2090-07-08", "10000", kind="reversal", reverses="first")])
        row = self.award()
        self.assertEqual((row["transfers"], row["evidenced"], row["remaining"]), (["first"], "15000", None))
        self.assertEqual([entry["state"] for entry in row["transfer_details"]],
                         ["matched", "conflicting_reversals", "conflicting_reversals"])

    def test_one_legacy_link_cannot_combine_shares_of_different_acts(self):
        self.load([allocation(share="1")], [
            payment("title", "2090-07-07", "80000", kind="deed", share="1"),
            payment("release", "2090-07-08", "60000", kind="lender_release", share="1"),
        ])
        row = self.award()
        self.assertEqual(row["transfers"], ["title", "release"])
        self.assertEqual((row["evidenced_share"], row["evidenced"], row["remaining"]), (None, None, None))

    def test_successor_entry_is_not_its_effective_date_or_proof_of_discharge(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash", coverage_through="2090-07-31")],
                  [payment("partial", "2090-07-07", "15000")], termination="2090-07-24")
        self.take("positions", [{"position": "second", "kind": "order", "date": "2090-07-15",
                                 "effective": "2090-07-25", "supersedes": "order"},
                                {"position": "draft", "kind": "draft", "date": "2090-07-14",
                                 "effective": "2090-07-14", "supersedes": "order"}], table="replacements")
        prior = self.award("2090-07-23")
        self.assertEqual((prior["evidenced"], prior["remaining"], prior["state"]), ("15000", "25000", "partial"))
        ended = self.award("2090-07-24")
        self.assertEqual((ended["evidenced"], ended["remaining"], ended["state"]), ("15000", None, "terminated"))
        after = self.award("2090-07-25")
        self.assertEqual((after["evidenced"], after["remaining"], after["state"]), ("15000", None, "superseded"))

    def test_tied_or_inaccessible_valuation_never_uses_the_current_item_price(self):
        self.load([
            allocation("tied", share="0.5", valuation_date="2090-06-30"),
            allocation("choice", share="0.5", valuation_observation="balances_rows/R1"),
            allocation("wrong-day", share="0.5", valuation_date="2090-06-30", valuation_observation="balances_rows/R3"),
            allocation("wrong-currency", share="0.5", valuation_observation="balances_rows/R4"),
        ], balances=[{"date": "2090-06-30", "balance": "100"}, {"date": "2090-06-30", "balance": "200"},
                     {"date": "2090-07-15", "balance": "900"}, {"date": "2090-06-30", "balance": "80", "currency": "EUR"}])
        rows = {row["allocation"]: row for row in self.snapshot()["award_performance"]}
        self.assertEqual(rows["choice"]["required"], "50.0")
        for key in ("tied", "wrong-day", "wrong-currency"):
            self.assertIsNone(rows[key]["required"])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "balances_rows/R1", ["restricted"], why="withhold invented valuation")
        fenced = self.snapshot(boundary="ai")["award_performance"]
        self.assertNotIn("balances_rows/R1", json.dumps(fenced))
        self.assertTrue(all(row["required"] is None for row in fenced))

    def test_legacy_installed_manifest_and_joint_home_observation(self):
        self.ws = workspace.init(self.root / "legacy", "court-matter")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "tests/finance-0.2.0/financial-chronology.json")
        fixture = json.loads((ROOT / "examples/divorce-case/finance_lifecycle.json").read_text(encoding="utf-8"))
        for dataset in ("items", "positions", "allocations", "transfers"):
            self.take(dataset, fixture["datasets"]["financial-chronology"][dataset])
        self.take("balances", fixture["datasets"]["accounting"]["balances"])
        result = self.snapshot("2026-08-31", position="position-order")
        rows = {row["item"]: row for row in result["award_performance"]}
        self.assertEqual(set(rows), {"home", "mortgage", "checking"})
        home = rows["home"]
        self.assertEqual((home["observed_party"], home["party"], home["observed_date"]), ("joint", "petitioner", "2026-08-31"))
        self.assertEqual((home["required"], home["evidenced"], home["remaining"], home["state"]), ("500000", None, None, "unknown"))
        self.assertIsNone(home["effective"])
        self.assertIsNone(home["valuation_date"])
        checking = rows["checking"]
        self.assertEqual((checking["party"], checking["evidenced"], checking["remaining"], checking["coverage"]),
                         ("respondent", "40000", None, "unknown"))
        self.assertEqual(checking["transfers"], ["transfer-checking-2026-08-15"])
        self.assertEqual(self.snapshot("2026-06-30", position="position-proposal")["award_performance"], [])

    def test_non_evidence_and_constant_transfers_cannot_fulfill_an_award(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("plug-pay", "2090-07-08", "40000")])
        records.set_fences(self.ws, "transfers_rows/R1", ["notes"], why="invented non-evidence note")
        snap = self.snapshot()
        self.assertFalse(snap["transfers"][0]["review_eligible"])
        row, = snap["award_performance"]
        self.assertEqual((row["state"], row["evidenced"], row["remaining"], row["coverage"]),
                         ("unresolved", None, None, "incomplete"))
        self.assertEqual(row["transfers"], [])
        self.assertEqual(row["problems"], ["unusable_transfer"])
        self.assertEqual(row["transfer_details"][0]["state"], "unusable_transfer")

        # Separate workspace: constant-injected transfer without row references cannot fulfill an award.
        self.ws = workspace.init(self.root / "const-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                              coverage_through="2090-07-31")])
        const_row = payment("const-pay", "2090-07-08", "40000")
        const_row.pop("kind")
        self.take("transfers", [const_row], table="const_transfers", constants={"kind": "payment"})
        snap = self.snapshot()
        self.assertFalse(snap["transfers"][0]["review_eligible"])
        row, = snap["award_performance"]
        self.assertEqual((row["state"], row["evidenced"], row["remaining"], row["coverage"]),
                         ("unresolved", None, None, "incomplete"))
        self.assertEqual(row["transfers"], [])
        self.assertEqual(row["problems"], ["unusable_transfer"])

    def test_non_evidence_and_constant_balances_cannot_value_an_award(self):
        self.load([allocation(share="0.5", valuation_basis="as_of", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("half-pay", "2090-07-10", "20000")],
                  balances=[{"date": "2090-06-30", "balance": "40000", "owner": "Joint"}])
        records.set_fences(self.ws, "balances_rows/R1", ["notes"], why="invented non-evidence balance")
        row = self.award()
        self.assertEqual((row["state"], row["required"], row["evidenced"], row["remaining"]),
                         ("unresolved", None, "20000", None))
        self.assertEqual((row["valuation_state"], row["valuation_amount"], row["valuation_observation"]),
                         ("unresolved", None, None))
        self.assertIsNone(row["observed_observation"])
        self.assertEqual(row["problems"], ["required_amount_unknown"])
        self.assertNotIn("balances_rows/R1", [ref["id"] for ref in row["origins"]])

        # Direct valuation() check for both _non_evidence and _constants on observations or balances_by_id.
        request = {"as_of": "2090-07-31", "currency": "USD"}
        base_obs = {
            "observation": "balances_rows/R1", "date": "2090-06-30", "amount": "40000",
            "currency": "USD", "problems": [], "origin": {"origin": "balances_rows#row:1"},
        }
        fields = {"component": "whole", "valuation_basis": "as_of"}
        for marker in ({"_non_evidence": True}, {"_constants": ("balance",)}):
            with self.subTest(direct_marker=marker):
                item = {"value_observations": [{**base_obs, **marker}], "lifetime": {"state": "in_scope"}}
                val = award_performance.valuation(fields, item, request, {"origin": "alloc#1"}, False)
                self.assertEqual((val["state"], val["amount"], val["observation"]), ("unresolved", None, None))
            with self.subTest(by_id_marker=marker):
                item = {"value_observations": [dict(base_obs)], "lifetime": {"state": "in_scope"}}
                val = award_performance.valuation(
                    fields, item, request, {"origin": "alloc#1"}, False,
                    balances_by_id={"balances_rows/R1": dict(marker)},
                )
                self.assertEqual((val["state"], val["amount"], val["observation"]), ("unresolved", None, None))

    def test_malformed_or_kindless_superseding_position_blocks_award_completion(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("full-pay", "2090-07-10", "40000")])
        self.take("positions", [{
            "position": "order-2", "kind": "", "date": "2090-07-15",
            "effective": "2090-07-20", "supersedes": "order",
        }], table="kindless_replacement")
        row = self.award()
        self.assertEqual((row["state"], row["evidenced"], row["remaining"]), ("unresolved", "40000", None))
        self.assertEqual(row["problems"], ["replacement_effective_unknown"])
        self.assertEqual(len(row["successors"]), 1)
        self.assertIsNone(row["successors"][0]["effective"])

        # A draft superseding position with row problems also blocks completion (unlike a clean draft).
        self.ws = workspace.init(self.root / "malformed-draft-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("full-pay", "2090-07-10", "40000")])
        self.take("positions", [{
            "position": "draft-bad", "kind": "draft", "date": "2090-07-15",
            "effective": "not-a-date", "supersedes": "order",
        }], table="malformed_draft")
        row = self.award()
        self.assertEqual((row["state"], row["remaining"]), ("unresolved", None))
        self.assertEqual(row["problems"], ["replacement_effective_unknown"])

    def test_same_day_zero_quantity_reversal_is_rejected_regardless_of_row_order(self):
        t1 = payment("t1", "2090-07-06", "15000")
        r_full = payment("r-full", "2090-07-08", "15000", kind="reversal", reverses="t1")
        r_zero = payment("r-zero", "2090-07-08", "0", kind="reversal", reverses="t1")
        outcomes = []
        for idx, rows in enumerate(([t1, r_zero, r_full], [t1, r_full, r_zero])):
            self.ws = workspace.init(self.root / f"order-ws-{idx}", "research-archive")
            packages.install(self.ws, ROOT / "packages/accounting")
            packages.install(self.ws, ROOT / "packages/financial-chronology")
            self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                                  coverage_through="2090-07-31")], rows)
            row = self.award()
            self.assertEqual((row["state"], row["evidenced"], row["remaining"], row["coverage"]),
                             ("unresolved", "0", None, "incomplete"))
            self.assertEqual(row["problems"], ["zero_reversal"])
            self.assertEqual(row["transfers"], ["t1", "r-full"])
            states = {entry["transfer"]: entry["state"] for entry in row["transfer_details"]}
            self.assertEqual(states, {"t1": "matched", "r-full": "matched", "r-zero": "zero_reversal"})
            outcomes.append((row["state"], row["evidenced"], row["remaining"], row["coverage"],
                             row["problems"], row["transfers"], states))
        self.assertEqual(outcomes[0], outcomes[1])

        # Negative zero cash reversal and zero-share non-cash reversal are also rejected.
        self.ws = workspace.init(self.root / "zero-share-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.load([
            allocation("cash-neg-zero", amount="40000", currency="USD", performance_kind="cash",
                       coverage_through="2090-07-31"),
            allocation("title-zero", share="1", performance_kind="title", coverage_through="2090-07-31"),
        ], [
            payment("p1", "2090-07-06", "15000", allocation="cash-neg-zero"),
            payment("r-neg-zero", "2090-07-08", "-0.00", allocation="cash-neg-zero", kind="reversal", reverses="p1"),
            payment("d1", "2090-07-06", "", allocation="title-zero", kind="deed", share="1", currency=""),
            payment("d-zero", "2090-07-08", "", allocation="title-zero", kind="reversal", reverses="d1",
                    share="0", currency=""),
        ])
        by_id = {row["allocation"]: row for row in self.snapshot()["award_performance"]}
        self.assertEqual((by_id["cash-neg-zero"]["state"], by_id["cash-neg-zero"]["problems"]),
                         ("unresolved", ["zero_reversal"]))
        self.assertEqual((by_id["title-zero"]["state"], by_id["title-zero"]["problems"]),
                         ("unresolved", ["zero_reversal"]))

    def test_unlinked_transfer_with_unknown_position_blocks_matching_award(self):
        self.load([allocation(amount="40000", currency="USD", performance_kind="cash",
                              coverage_through="2090-07-31")], [
            payment("pay1", "2090-07-10", "40000"),
            payment("rogue", "2090-07-12", "5000", allocation="", position="order-typo"),
        ])
        row = self.award()
        self.assertEqual((row["state"], row["evidenced"], row["remaining"], row["coverage"]),
                         ("unresolved", "40000", None, "incomplete"))
        self.assertEqual(row["transfers"], ["pay1"])
        self.assertEqual(row["problems"], ["unmatched_link"])

        # An unlinked transfer naming a different *known* position does not taint an unrelated order award.
        self.ws = workspace.init(self.root / "known-pos-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.take("items", [{"item": "account", "kind": "asset", "title": "Reserve account", "owner": "Joint"}])
        self.take("positions", [
            {"position": "order", "kind": "order", "date": "2090-07-01", "effective": "2090-07-05"},
            {"position": "proposal", "kind": "proposal", "date": "2090-07-02"},
        ])
        self.take("allocations", [allocation(amount="40000", currency="USD", performance_kind="cash",
                                             coverage_through="2090-07-31")])
        self.take("transfers", [
            payment("pay1", "2090-07-10", "40000"),
            payment("proposal-row", "2090-07-12", "5000", allocation="", position="proposal"),
        ])
        row = self.award()
        self.assertEqual((row["state"], row["evidenced"], row["remaining"], row["coverage"], row["problems"]),
                         ("fulfilled", "40000", "0", "complete", []))

    def test_notes_and_constant_balances_block_allocations_totals_remainders_and_awards(self):
        # (1) Notes-fenced balance must fail valuation across award_performance, allocations, totals, and remainders.
        self.load([allocation(share="0.5", valuation_basis="as_of", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("half-pay", "2090-07-10", "20000")],
                  balances=[{"date": "2090-06-30", "balance": "40000", "owner": "Joint"}])
        records.set_fences(self.ws, "balances_rows/R1", ["notes"], why="invented non-evidence balance")
        snap = self.snapshot()
        self.assertTrue(snap["items"][0]["value_observations"][0].get("_non_evidence"))
        award, = snap["award_performance"]
        alloc, = snap["allocations"]
        alloc_total, = snap["totals"]["allocations"]
        remainder, = snap["remainders"]
        self.assertEqual((award["valuation_state"], award["required"], award["state"]), ("unresolved", None, "unresolved"))
        self.assertEqual((alloc["valuation"]["state"], alloc["valuation"]["amount"], alloc["projected_amount"]),
                         ("unresolved", None, None))
        self.assertEqual((alloc_total["amount"], alloc_total["complete"]), (None, False))
        self.assertEqual((remainder["value"], remainder["unallocated_amount"]), (None, None))

        # (2) Unstated-valuation share allocation also refuses a notes-fenced balance.
        self.ws = workspace.init(self.root / "unstated-notes-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.load([allocation(share="0.5")],
                  balances=[{"date": "2090-06-30", "balance": "40000", "owner": "Joint"}])
        records.set_fences(self.ws, "balances_rows/R1", ["notes"], why="invented non-evidence balance")
        snap = self.snapshot()
        self.assertIsNone(snap["allocations"][0]["projected_amount"])
        self.assertEqual((snap["totals"]["allocations"][0]["amount"], snap["totals"]["allocations"][0]["complete"]),
                         (None, False))
        self.assertEqual((snap["remainders"][0]["value"], snap["remainders"][0]["unallocated_amount"]), (None, None))

        # (3) Binding constant {"balance": "40000"} on accounting.balances must block awards, allocations, totals, and remainders.
        self.ws = workspace.init(self.root / "const-bal-ws", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/financial-chronology")
        self.load([allocation(share="0.5", valuation_basis="as_of", performance_kind="cash",
                              coverage_through="2090-07-31")],
                  [payment("half-pay", "2090-07-10", "20000")],
                  balances=[])
        self.take("balances", [{"account": "account", "date": "2090-06-30", "currency": "USD", "kind": "asset",
                                "owner": "Joint"}], constants={"balance": "40000"})
        snap = self.snapshot()
        self.assertEqual(snap["items"][0]["value_observations"][0].get("_constants"), ["balance"])
        award, = snap["award_performance"]
        alloc, = snap["allocations"]
        alloc_total, = snap["totals"]["allocations"]
        remainder, = snap["remainders"]
        self.assertEqual((award["valuation_state"], award["valuation_amount"], award["required"], award["state"]),
                         ("unresolved", None, None, "unresolved"))
        self.assertEqual((alloc["valuation"]["state"], alloc["valuation"]["amount"], alloc["projected_amount"]),
                         ("unresolved", None, None))
        self.assertEqual((alloc_total["amount"], alloc_total["complete"]), (None, False))
        self.assertEqual((remainder["value"], remainder["unallocated_amount"]), (None, None))


if __name__ == "__main__":
    unittest.main()
