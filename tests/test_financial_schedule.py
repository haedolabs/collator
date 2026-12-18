"""Local financial schedules over entirely invented workshop records."""
import contextlib
import copy
import csv
from decimal import localcontext
import io
import json
from pathlib import Path
import tempfile
import unittest

from collator import ROOT, cli, financial_chronology, financial_schedule, package_tables, packages, records, workspace
from _helpers import TempCache


class FinancialScheduleTests(unittest.TestCase):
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
            self.ws, package, dataset, path, table=dataset + "_rows", why="invented schedule fixture",
        )
        self.tables[(package, dataset)] = result["table"]
        return result

    def populate(self):
        self.take(
            "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
            [
                ["I1", "camera", "asset", "Invented camera", "Aster", "stable owner only"],
                ["I2", "zero", "asset", "Zero balance", "Aster", ""],
                ["I3", "loan", "debt", "Equipment loan", "Aster", ""],
                ["I4", "missing", "asset", "No supplied value", "Birch", "do not infer a balance owner"],
                ["I5", "unknown", "asset", "Unreadable selected value", "Birch", ""],
                ["I6", "conflict", "asset", "Tied latest values", "Birch", ""],
            ],
        )
        self.take(
            "accounting", "balances",
            ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
            [
                ["B1", "2090-01-01", "camera", "USD", "90.00", "asset", "Aster", "First Bank", "earlier value"],
                ["B2", "2090-05-01", "camera", "USD", "100.10", "asset", "Aster", "First Bank", "camera-private-marker"],
                ["B3", "2090-05-01", "zero", "USD", "0.00", "asset", "Aster", "First Bank", "actual zero"],
                ["B4", "2090-05-01", "loan", "USD", "20.00", "liability", "Aster", "Invented lender", "debt"],
                ["B5", "2090-01-01", "unknown", "USD", "7.00", "asset", "Birch", "First Bank", "earlier valid"],
                ["B6", "2090-05-01", "unknown", "USD", "not a number", "asset", "Birch", "First Bank", "selected unreadable"],
                ["B7", "2090-05-01", "conflict", "USD", "10.00", "asset", "Birch", "First Bank", "tied value"],
                ["B8", "2090-05-01", "conflict", "USD", "12.00", "asset", "Birch", "First Bank", "tied value"],
                ["B9", "2090-05-01", "camera", "EUR", "999.00", "asset", "Aster", "Other Bank", "separate currency"],
            ],
        )
        self.take(
            "financial-chronology", "classifications",
            ["id", "decision", "item", "component", "classification", "posture", "asserted_by", "date",
             "reason", "reviewer", "review"],
            [
                ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Reviewer", "2090-05-02", "selected", "R", "checked"],
                ["C2", "class-camera-alt", "camera", "whole", "stored", "asserted", "Aster", "2090-05-01", "competing", "", ""],
            ],
        )
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note"],
            [
                ["P1", "position-proposal", "2090-05-03", "proposal", "Aster", "1", "", "proposal only"],
                ["P2", "position-order", "2090-05-04", "order", "", "1", "", "invented order"],
            ],
        )
        self.take(
            "financial-chronology", "allocations",
            ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency", "note"],
            [
                ["A1", "allocation-camera-a", "position-order", "camera", "whole", "Aster", "0.25", "", "", ""],
                ["A2", "allocation-camera-b", "position-order", "camera", "whole", "Birch", "0.75", "", "", ""],
                ["A3", "allocation-proposal", "position-proposal", "camera", "whole", "Aster", "1", "", "", "not an order"],
            ],
        )
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "note"],
            [["T1", "transfer-camera", "position-order", "allocation-camera-b", "camera", "whole", "Birch",
              "2090-05-11", "payment", "2.50", "USD", "actual transfer only"]],
        )
        self.take(
            "accounting", "transactions",
            ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
             "category", "kind", "owner", "affidavit_line", "transaction_id"],
            [
                ["N1", "2090-05-15", "operating", "USD", "-100.00", "", "", "Tool Library", "first payment", "Lease", "expense", "Aster", "", "payment-a"],
                ["N2", "2090-06-15", "operating", "USD", "-40.00", "", "", "Tool Library", "second payment", "Lease", "expense", "Aster", "", "payment-b"],
            ],
        )
        self.take(
            "financial-chronology", "obligation_terms",
            ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
             "currency", "frequency", "posture", "note"],
            [["O1", "term-a", "position-order", "1", "equipment lease", "Aster", "Tool Library", "2090-01-01",
              "2090-12-31", "999.00", "USD", "monthly", "ordered", "term generates no charge"]],
        )
        self.take(
            "financial-chronology", "charges",
            ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
            [
                ["H1", "charge-a", "term-a", "2090-05", "2090-05-31", "100.00", "USD", "ordered", ""],
                ["H2", "charge-b", "term-a", "2090-06", "2090-06-30", "50.00", "USD", "ordered", ""],
            ],
        )
        self.take(
            "financial-chronology", "payment_allocations",
            ["id", "allocation", "payment", "charge", "amount", "currency", "reviewer", "review", "note"],
            [
                ["Y1", "app-a", "payment-a", "charge-a", "60.00", "USD", "Reviewer", "reviewed", ""],
                ["Y2", "app-b", "payment-a", "charge-b", "40.00", "USD", "Reviewer", "reviewed", "second charge"],
                ["Y3", "app-c", "payment-b", "charge-a", "40.00", "USD", "Reviewer", "reviewed", ""],
                ["Y4", "app-pending", "payment-b", "charge-b", "5.00", "USD", "", "pending", "outside reviewed paid"],
            ],
        )
        self.take(
            "financial-chronology", "credit_adjustments",
            ["id", "credit", "term", "charge", "effective", "amount", "currency", "posture", "note"],
            [["R1", "credit-a", "term-a", "charge-a", "2090-05-20", "5.00", "USD", "ordered", "not applied automatically"]],
        )
        self.take(
            "financial-chronology", "claims", ["id", "claim", "kind", "claimant", "against", "posture", "date", "note"],
            [["L1", "claim-a", "reimbursement", "Aster", "Tool Library", "asserted", "2090-06-01", "assertion only"]],
        )
        self.take(
            "financial-chronology", "claim_amounts",
            ["id", "entry", "claim", "amount_kind", "amount", "currency", "date", "basis", "note"],
            [["Q1", "claim-entry-a", "claim-a", "asserted", "7.00", "USD", "2090-06-01", "recorded assertion", ""]],
        )

    def request(self, **extra):
        selected = {
            "values": [self.tables[("accounting", "balances")] + "/B6"],
            "classifications": ["class-camera"], "milestones": [],
        }
        return {
            "as_of": "2090-06-30", "currency": "USD", "scenario": "invented schedule",
            "position": "position-order", "selected": selected, **extra,
        }

    def projection(self, **extra):
        return financial_chronology.project(self.ws, self.request(**extra))

    def schedule(self, **extra):
        return financial_schedule.schedule(self.ws, self.request(**extra))

    def table(self, result, identifier):
        return next(table for table in [*result["tables"], *result["coverage_tables"]] if table["id"] == identifier)

    def row(self, result, identifier, **wanted):
        table = self.table(result, identifier)
        return next(row for row in table["rows"] if all(row["cells"].get(key) == value for key, value in wanted.items()))

    def test_exact_schedule_contributors_periods_citations_exclusions_and_replay(self):
        self.populate()
        before = self.ws.records_log.read_bytes()
        with localcontext() as context:
            context.prec = 5
            result = self.schedule()
        self.assertEqual(result, self.schedule())
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        json.dumps(result, allow_nan=False)
        self.assertEqual(result["schema"], "factualfilings.financial-schedule/0.1")
        self.assertEqual(result["status"], "provisional")
        self.assertIn("originals_not_reconciled", result["status_reasons"])

        camera = self.row(result, "account-values", item="camera")
        self.assertEqual(camera["cells"]["amount"], "100.10")
        self.assertEqual(camera["cells"]["observed_owner"], "Aster")
        self.assertTrue(camera["evidence"])
        self.assertEqual(self.row(result, "account-values", item="zero")["cells"]["amount"], "0")
        self.assertEqual(self.row(result, "account-values", item="missing")["cells"]["value_state"], "missing")
        self.assertIsNone(self.row(result, "account-values", item="missing")["cells"]["amount"])
        self.assertIsNone(self.row(result, "account-values", item="missing")["cells"]["observed_owner"])
        self.assertEqual(self.row(result, "account-values", item="unknown")["cells"]["value_state"], "unknown")
        self.assertEqual(self.row(result, "account-values", item="conflict")["cells"]["value_state"], "unresolved")

        total = self.row(result, "value-totals", kind="asset", classification="operating")
        self.assertEqual((total["cells"]["amount"], total["cells"]["known_amount"]), ("100.10", "100.10"))
        self.assertEqual(total["contributors"], [{"table": "account-values", "row": camera["id"]}])
        self.assertEqual(self.row(result, "allocations", allocation="allocation-camera-a")["cells"]["projected_amount"], "25.0250")
        self.assertEqual(self.row(result, "allocations", allocation="allocation-camera-b")["cells"]["projected_amount"], "75.0750")
        remainder = self.row(result, "allocation-remainders", position="position-order", item="camera")
        self.assertEqual((remainder["cells"]["allocated_amount"], remainder["cells"]["unallocated_amount"]), ("100.1000", "0"))
        self.assertEqual(self.row(result, "actual-transfers", transfer="transfer-camera")["cells"]["amount"], "2.50")

        may = self.row(result, "obligation-periods", period="2090-05")
        june = self.row(result, "obligation-periods", period="2090-06")
        self.assertEqual((may["cells"]["charged"], may["cells"]["reviewed_paid"], may["cells"]["difference"]),
                         ("100.00", "100.00", "0"))
        self.assertEqual((june["cells"]["charged"], june["cells"]["reviewed_paid"], june["cells"]["difference"]),
                         ("50.00", "40.00", "-10.00"))
        self.assertEqual(june["cells"]["underpayment"], "10.00")
        self.assertEqual(self.row(result, "claim-totals", claim="claim-a")["cells"]["amount"], "7.00")
        self.assertEqual(result["coverage"]["periods"]["rows"], 2)
        self.assertEqual(result["coverage"]["accounts"]["zero"], 1)
        self.assertEqual(result["coverage"]["accounts"]["missing"], 1)
        self.assertEqual(result["coverage"]["accounts"]["unknown"], 1)
        self.assertEqual(result["coverage"]["accounts"]["unresolved"], 1)

        codes = {row["cells"]["code"] for row in result["exclusions"]["rows"]}
        self.assertIn("unselected_value_observation", codes)
        self.assertIn("other_currency", codes)
        self.assertIn("unselected_classification", codes)
        self.assertIn("credit_not_applied_to_difference", codes)
        self.assertIn("credit-a", {row["cells"]["id"] for row in result["exclusions"]["rows"]})
        self.assertIn("tied_values", {row["cells"]["code"] for row in result["gaps"]["rows"]})
        self.assertIn("competing_classifications", {row["cells"]["code"] for row in result["gaps"]["rows"]})
        self.assertEqual(self.row(result, "reconciliation", scope="accounting.balances.as_of")["cells"]["status"], "ledger-only")
        self.assertEqual(self.row(result, "reconciliation", scope="accounting.transactions")["cells"]["status"], "not_run")

        appendix = result["evidence_appendix"]
        self.assertEqual(appendix["schema"], "factualfilings.financial-evidence-appendix/0.1")
        self.assertTrue(appendix["entries"])
        for entry in appendix["entries"]:
            self.assertTrue(entry["citation"])
            self.assertTrue(entry["used_by"])
            if entry["native_locator"]:
                self.assertTrue(entry["native_locator"].startswith(entry["source"] + "#"))
                self.assertEqual(len(entry["source_sha256"]), 64)
        used = {use for entry in appendix["entries"] for use in entry["used_by"]}
        for table_id in ("value-totals", "obligation-periods", "actual-transfers"):
            self.assertTrue(any(row["id"] in used for row in self.table(result, table_id)["rows"]))

    def test_withheld_material_is_counted_without_identity_or_amount(self):
        self.populate()
        workspace.set_fence_policy(self.ws.root, "financial", [])
        hidden = [self.tables[("accounting", "balances")] + "/" + key for key in ("B1", "B2")]
        for row_id in hidden:
            records.set_fences(self.ws, row_id, ["restricted"], why="withhold invented camera value")
        result = self.schedule(for_export=True)
        serialized = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("camera-private-marker", serialized)
        for row_id in hidden:
            self.assertNotIn(row_id, serialized)
        self.assertEqual(self.row(result, "account-values", item="camera")["cells"]["value_state"], "unresolved_withheld")
        self.assertIsNone(self.row(result, "account-values", item="camera")["cells"]["amount"])
        self.assertGreater(result["coverage"]["withheld"], 0)
        self.assertGreater(result["evidence_appendix"]["withheld"], 0)
        self.assertIn("withheld_rows", result["status_reasons"])
        self.assertNotEqual(result["status"], "complete")
        self.assertNotIn("100.10", serialized)

    def test_blocked_reconciliation_keeps_gaps_and_period_holes_visible(self):
        self.populate()
        projection = self.projection()
        reconciliation = projection["coverage"]["accounting_as_of"]["reconciliation"]
        reconciliation.update(
            status="blocked", problems=["Invented inventory does not cover the selected accounts."],
            period_gaps=[{"series": "camera", "reason": "missing invented statement", "since": "2090-05-01", "until": "2090-05-31"}],
        )
        result = financial_schedule.build(projection)
        self.assertEqual(result["status"], "blocked")
        self.assertIn("reconciliation_blocked", result["status_reasons"])
        self.assertEqual(self.row(result, "reconciliation", scope="accounting.balances.as_of")["cells"]["status"], "blocked")
        gaps = result["gaps"]["rows"]
        self.assertIn("reconciliation_problem", {row["cells"]["code"] for row in gaps})
        gap = next(row for row in gaps if row["cells"]["code"] == "period_gap")
        self.assertEqual((gap["cells"]["since"], gap["cells"]["until"]), ("2090-05-01", "2090-05-31"))

    def test_absent_obligations_are_not_a_supplied_empty_schedule(self):
        self.populate()
        projection = self.projection()
        del projection["obligations"]
        result = financial_schedule.build(projection)
        self.assertEqual(self.table(result, "obligation-periods")["state"], "not_supplied")
        self.assertEqual(self.table(result, "payment-account-coverage")["state"], "not_supplied")
        self.assertIn("obligations_not_supplied", {row["cells"]["code"] for row in result["gaps"]["rows"]})
        self.assertNotEqual(result["status"], "complete")

    def test_cli_binding_is_read_only_and_invalid_exact_amounts_are_refused(self):
        self.populate()
        before = self.ws.records_log.read_bytes()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = cli.main(["financial-schedule", json.dumps(self.request()), "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["schema"], financial_schedule.SCHEMA)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        projection = self.projection()
        projection["totals"]["values"][0]["amount"] = "1,2"
        with self.assertRaises(financial_schedule.ScheduleError) as caught:
            financial_schedule.build(projection)
        self.assertEqual(caught.exception.code, "invalid_projection")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["financial-schedule", "not-json", "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 2)

    def test_est21_optional_blank_links_and_dangling_references_do_not_crash(self):
        self.take("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
                  [["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.take("accounting", "balances",
                  ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                  [["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "First Bank", ""]])
        self.take("financial-chronology", "allocations",
                  ["id", "allocation", "position", "item", "component", "party", "share", "amount", "currency", "note"],
                  [["A1", "al-orphan", "undeclared-position", "camera", "whole", "Aster", "", "25.00", "USD", ""]])
        self.take("financial-chronology", "transfers",
                  ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
                   "amount", "currency", "note"],
                  [["T1", "tr-standalone", "", "", "camera", "whole", "Aster", "2090-05-10", "payment",
                    "10.00", "USD", "standalone transfer"]])
        self.take("financial-chronology", "obligation_terms",
                  ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
                   "currency", "frequency", "posture", "note"],
                  [["O1", "term-a", "inst-1", "1", "lease", "Aster", "Tool Library", "2090-01-01", "2090-12-31",
                    "50.00", "USD", "monthly", "ordered", ""]])
        self.take("financial-chronology", "charges",
                  ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
                  [["H1", "chg-orphan", "unknown-term", "2090-05", "2090-05-31", "50.00", "USD", "ordered", ""]])
        self.take("financial-chronology", "credit_adjustments",
                  ["id", "credit", "term", "charge", "effective", "amount", "currency", "posture", "note"],
                  [["R1", "cred-term", "term-a", "", "2090-05-20", "5.00", "USD", "ordered", "term-level credit"]])

        req = {"as_of": "2090-06-30", "currency": "USD"}
        result = financial_schedule.schedule(self.ws, req)
        json.dumps(result, allow_nan=False)
        tr_row = self.row(result, "actual-transfers", transfer="tr-standalone")
        self.assertEqual(tr_row["contributors"], [{"table": "account-values", "row": "account-values/camera"}])
        al_row = self.row(result, "allocations", allocation="al-orphan")
        self.assertEqual(al_row["contributors"], [{"table": "account-values", "row": "account-values/camera"}])
        chg_row = self.row(result, "obligation-charges", charge="chg-orphan")
        self.assertEqual(chg_row["contributors"], [])
        cred_row = self.row(result, "credit-adjustments", credit="cred-term")
        self.assertEqual(cred_row["contributors"], [{"table": "obligation-terms", "row": "obligation-terms/term-a"}])

    def test_est26_status_gating_for_info_inactive_blocked_empty_and_payment_coverage(self):
        # 8a: Reconciled projection with only severity="info" issue (currency_separated) is complete.
        self.take("financial-chronology", "items",
                  ["id", "item", "kind", "title", "owner", "disposed", "acquired", "note"],
                  [
                      ["I1", "camera", "asset", "Camera", "Aster", "", "", ""],
                      ["I2", "retired", "asset", "Retired lens", "Aster", "2090-04-01", "", ""],
                      ["I3", "future-gear", "asset", "Future gear", "Aster", "", "2090-08-01", ""],
                  ])
        self.take("accounting", "balances",
                  ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                  [
                      ["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "First Bank", ""],
                      ["B2", "2090-05-01", "camera", "EUR", "80.00", "asset", "Aster", "Other Bank", ""],
                  ])
        proj = financial_chronology.project(self.ws, {"as_of": "2090-06-30", "currency": "USD"})
        proj["coverage"]["accounting_as_of"]["reconciliation"] = {"status": "matched"}
        sched = financial_schedule.build(proj)
        self.assertEqual(sched["status"], "complete")
        self.assertEqual(sched["status_reasons"], [])
        self.assertIn("currency_separated", {r["cells"]["code"] for r in sched["gaps"]["rows"]})
        gap_codes = {r["cells"]["code"] for r in sched["gaps"]["rows"]}
        self.assertNotIn("account_value_no_longer_held", gap_codes)
        self.assertNotIn("account_value_not_yet_held", gap_codes)
        excl_codes = {r["cells"]["code"] for r in sched["exclusions"]["rows"]}
        self.assertTrue({"item_no_longer_held", "item_not_yet_held"} <= excl_codes)

        # 8c: Empty accounts/balances with blocked reconciliation must not fail open to complete.
        empty_proj = copy.deepcopy(proj)
        empty_proj["items"] = []
        empty_proj["totals"]["values"] = []
        empty_proj["totals"]["net"] = []
        empty_proj["issues"] = []
        empty_proj["coverage"]["datasets"]["accounting.balances"]["visible"] = 0
        empty_proj["coverage"]["accounting_as_of"]["reconciliation"] = {
            "status": "blocked", "problems": ["Invented reconciliation blocked"],
        }
        blocked = financial_schedule.build(empty_proj)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("reconciliation_blocked", blocked["status_reasons"])
        self.assertEqual(
            self.row(blocked, "reconciliation", scope="accounting.balances.as_of")["cells"]["status"],
            "blocked",
        )

        # 8d: Unresolved, ambiguous, or incomplete payment-coverage rows must gate status to provisional.
        clean_payment = {
            "payment": "pay-1", "date": "2090-05-15", "account": "camera", "owner": "Aster",
            "kind": "expense", "amount": "-50.00", "payment_amount": "50.00", "currency": "USD",
            "row_count": 1, "ambiguous": False, "recorded_rows": [], "applications": [],
            "application_states": [], "reviewed_application": "50.00", "known_reviewed_application": "50.00",
            "allocation_difference": "0", "unallocated_amount": "0",
            "coverage_complete": True, "state": "fully_allocated", "origins": [],
        }
        proj_with_pay = copy.deepcopy(proj)
        proj_with_pay["coverage"]["datasets"]["accounting.transactions"]["reconciliation"] = {"status": "matched"}
        proj_with_pay["obligations"]["payments"] = [clean_payment]
        self.assertEqual(financial_schedule.build(proj_with_pay)["status"], "complete")
        for label, mutation in (
            ("unresolved", {"state": "unresolved"}),
            ("overallocated", {"state": "overallocated"}),
            ("ambiguous", {"ambiguous": True}),
            ("coverage_false", {"coverage_complete": False}),
            ("coverage_none", {"coverage_complete": None}),
        ):
            with self.subTest(payment_case=label):
                mutated = copy.deepcopy(proj_with_pay)
                mutated["obligations"]["payments"] = [{**clean_payment, **mutation}]
                res = financial_schedule.build(mutated)
                self.assertEqual(res["status"], "provisional")
                self.assertIn("incomplete_or_conflicted_rows", res["status_reasons"])

    def test_est28_evidence_and_contributor_links_for_valuations_duplicates_periods_and_obligation_issues(self):
        # 10a: Share-based allocation includes balance/valuation origins in evidence_appendix.
        self.take("financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
                  [["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.take("accounting", "balances",
                  ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
                  [["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "First Bank", ""]])
        self.take("financial-chronology", "positions",
                  ["id", "position", "date", "kind", "party", "version", "supersedes", "note"],
                  [["P1", "pos-1", "2090-05-02", "order", "", "1", "", ""]])
        self.take("financial-chronology", "allocations",
                  ["id", "allocation", "position", "item", "component", "party", "share", "valuation_observation"],
                  [
                      ["A1", "al-share", "pos-1", "camera", "whole", "Aster", "0.50", ""],
                      ["A2", "al-valued", "pos-1", "camera", "whole", "Birch", "0.50", "balances_rows/B1"],
                  ])
        # 10b & 10d: Duplicate charges and multi-origin obligation issue.
        self.take("financial-chronology", "obligation_terms",
                  ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end", "amount",
                   "currency", "frequency", "posture", "note"],
                  [["O1", "term-1", "pos-1", "1", "lease", "Aster", "Tool Library", "2090-01-01", "2090-12-31",
                    "100.00", "USD", "monthly", "ordered", ""]])
        self.take("financial-chronology", "charges",
                  ["id", "charge", "term", "period", "due", "amount", "currency", "basis", "note"],
                  [
                      ["H1", "chg-dup", "term-1", "2090-05", "2090-05-31", "100.00", "USD", "ordered", "first"],
                      ["H2", "chg-dup", "term-1", "2090-05", "2090-05-31", "100.00", "USD", "ordered", "duplicate"],
                      ["H3", "chg-assumed", "term-1", "2090-05", "2090-05-31", "80.00", "USD", "assumed", "scenario"],
                  ])
        self.take("financial-chronology", "claims",
                  ["id", "claim", "kind", "claimant", "against", "posture", "date", "note"],
                  [["L1", "claim-1", "reimbursement", "Aster", "Birch", "asserted", "2090-05-15", ""]])
        self.take("financial-chronology", "claim_amounts",
                  ["id", "entry", "claim", "amount_kind", "amount", "currency", "date", "basis", "note"],
                  [
                      ["Q1", "entry-dup", "claim-1", "asserted", "10.00", "USD", "2090-05-15", "source-a", ""],
                      ["Q2", "entry-dup", "claim-1", "asserted", "10.00", "USD", "2090-05-15", "source-b", ""],
                  ])

        proj = financial_chronology.project(self.ws, {"as_of": "2090-06-30", "currency": "USD"})
        # 10c: Also ensure two periods differing ONLY in scenario_assumed map distinctly in period-coverage.
        periods = proj["obligations"]["totals"]["periods"]
        real_period = next(p for p in periods if not p["scenario_assumed"])
        assumed_clone = copy.deepcopy(real_period)
        assumed_clone["scenario_assumed"] = True
        proj["obligations"]["totals"]["periods"] = [real_period, assumed_clone]

        result = financial_schedule.build(proj)
        appendix_by_id = {entry["id"]: entry for entry in result["evidence_appendix"]["entries"]}

        # 10a: Share-based and valuation-backed allocations link to balances origin.
        for alloc_id in ("al-share", "al-valued"):
            al_row = self.row(result, "allocations", allocation=alloc_id)
            datasets = {appendix_by_id[eid]["dataset"] for eid in al_row["evidence"]}
            self.assertIn("balances", datasets)

        # 10b: Duplicate charges and duplicate claim amounts both appear as contributors.
        period_row = self.row(result, "obligation-periods", scenario_assumed="false")
        charge_contribs = [c["row"] for c in period_row["contributors"] if c["table"] == "obligation-charges"]
        self.assertEqual(charge_contribs, ["obligation-charges/chg-dup", "obligation-charges/chg-dup#2"])
        claim_total = self.row(result, "claim-totals", claim="claim-1")
        claim_contribs = [c["row"] for c in claim_total["contributors"] if c["table"] == "claim-amounts"]
        self.assertEqual(claim_contribs, ["claim-amounts/entry-dup", "claim-amounts/entry-dup#2"])

        # 10c: Distinct scenario_assumed periods link to their distinct obligation-periods rows.
        cov_rows = self.table(result, "period-coverage")["rows"]
        self.assertEqual(len(cov_rows), 2)
        self.assertEqual(cov_rows[0]["contributors"], [{"table": "obligation-periods", "row": "obligation-periods/2090-05"}])
        self.assertEqual(cov_rows[1]["contributors"], [{"table": "obligation-periods", "row": "obligation-periods/2090-05#2"}])

        # 10d: Multi-origin obligation duplicate_identity issue retains BOTH origins in evidence_appendix.
        dup_gap = next(
            row for row in result["gaps"]["rows"]
            if row["cells"]["code"] == "duplicate_identity"
            and any(appendix_by_id[eid]["dataset"] == "charges" for eid in row["evidence"])
        )
        dup_row_ids = {appendix_by_id[eid]["row_id"] for eid in dup_gap["evidence"]}
        self.assertEqual(dup_row_ids, {"charges_rows/H1", "charges_rows/H2"})


    def test_transfer_schedule_preserves_share_reversal_review_and_null_zero_semantics(self):
        self.take(
            "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"],
            [["I1", "camera", "asset", "Camera", "Aster", ""]],
        )
        self.take(
            "accounting", "balances",
            ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
            [["B1", "2090-05-01", "camera", "USD", "100.00", "asset", "Aster", "", ""]],
        )
        self.take(
            "financial-chronology", "transfers",
            ["id", "transfer", "position", "allocation", "item", "component", "party", "date", "kind",
             "amount", "currency", "share", "reverses", "review", "note"],
            [
                ["T1", "deed-original", "", "", "camera", "whole", "Birch", "2090-05-10", "deed",
                 "", "", "0.50", "", "verified", "share-only deed"],
                ["T2", "deed-reversal", "", "", "camera", "whole", "Birch", "2090-05-11", "reversal",
                 "", "", "0.50", "deed-original", "pending", "reversal awaiting review"],
                ["T3", "zero-cash", "", "", "camera", "whole", "Birch", "2090-05-12", "payment",
                 "0", "USD", "", "", "verified", "actual zero remains zero"],
            ],
        )
        result = financial_schedule.schedule(self.ws, {"as_of": "2090-06-30", "currency": "USD"})
        original = self.row(result, "actual-transfers", transfer="deed-original")
        self.assertEqual(
            {key: original["cells"][key] for key in (
                "amount", "share", "reverses", "is_reversal", "review", "review_eligible", "value_state",
            )},
            {"amount": None, "share": "0.50", "reverses": None, "is_reversal": "false",
             "review": "verified", "review_eligible": "true", "value_state": "share_known"},
        )
        reversal = self.row(result, "actual-transfers", transfer="deed-reversal")
        self.assertEqual(
            {key: reversal["cells"][key] for key in (
                "amount", "share", "reverses", "is_reversal", "review", "review_eligible", "value_state",
            )},
            {"amount": None, "share": "0.50", "reverses": "deed-original", "is_reversal": "true",
             "review": "pending", "review_eligible": "false", "value_state": "share_known"},
        )
        self.assertIn({"table": "actual-transfers", "row": original["id"]}, reversal["contributors"])
        zero = self.row(result, "actual-transfers", transfer="zero-cash")
        self.assertEqual((zero["cells"]["amount"], zero["cells"]["share"], zero["cells"]["value_state"]),
                         ("0", None, "known"))


if __name__ == "__main__":
    unittest.main()
