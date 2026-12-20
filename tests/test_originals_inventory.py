"""One-off originals reconciliation over entirely invented account records."""
import contextlib
import copy
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import cli, originals_inventory, package_reports, package_tables, packages, receipts, reconciliation, sources, workspace
from _helpers import CASH_BOOK, TempCache


class OriginalsInventoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.root = Path(self.directory.name)
        self.ws = workspace.init(self.root / "workspace", "research-archive")
        packages.install(self.ws, CASH_BOOK)
        self.sources = {}

    def register(self, name, text):
        path = self.root / name
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(self.ws, [path]).added[0]["id"]

    def import_ledger(self, rows):
        path = self.root / "working.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "balance", "kind", "owner"])
            writer.writerows(rows)
        package_tables.import_table(
            self.ws, "cash-book", "balances", path, table="invented_balances", why="invented one-off reconciliation fixture",
        )

    def statement(self, account, amount="100.00", owner="Aster", empty=False):
        entry = "" if empty else f"2090-04-30 {amount} {owner}\n"
        return (
            f"Account: {account}\n{entry}"
            f"Increases: {amount if not empty else '0.00'}\n"
            "Decreases: 0.00\n"
            f"Count: {0 if empty else 1}\n"
            "Opening: 0.00\n"
            f"Closing: {amount if not empty else '0.00'}\n"
            f"Net balance: {amount if not empty else '0.00'}\n"
        )

    def layout(self):
        entry = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Balance>[-.\d]+) (?P<Owner>\S+)"
        amount = r"(?P<value>[-.\d]+)"
        return {
            "entry": entry,
            "ignore": [],
            "context": {"account": r"Account: (?P<value>.+)"},
            "controls": {
                "increases": "Increases: " + amount,
                "decreases": "Decreases: " + amount,
                "count": "Count: " + amount,
                "opening": "Opening: " + amount,
                "closing": "Closing: " + amount,
            },
            "net_controls": [{
                "name": "balance", "entries": entry, "control": "Net balance: " + amount, "amount_field": "Balance",
            }],
        }

    def declaration(self, source, series, account, *, since="2090-04-01"):
        return {
            "source": source,
            "series": series,
            "since": since,
            "until": "2090-04-30",
            "map": {"date": "Day", "balance": "Balance", "owner": "Owner"},
            "set": {"account": account, "currency": "USD", "kind": "asset"},
            "layout": self.layout(),
        }

    def plan(self, checking, savings, *, gap=False):
        savings_declaration = self.declaration(savings, "savings", "Invented Savings",
                                                since="2090-04-16" if gap else "2090-04-01")
        return {
            "schema_version": 1,
            "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "balances",
            "report": "as_of",
            "since": "2090-04-01",
            "until": "2090-04-30",
            "coverage": {
                "checking": {"account": "Invented Checking", "currency": "USD", "kind": "asset"},
                "savings": {"account": "Invented Savings", "currency": "USD", "kind": "asset"},
            },
            "identify_by": ["owner"],
            "sources": [self.declaration(checking, "checking", "Invented Checking"), savings_declaration],
        }

    def request(self, inventory, *, provisional=False):
        return {
            "package": "cash-book", "dataset": "balances", "report": "as_of", "inventory": inventory,
            "since": "2090-04-01", "until": "2090-04-30", "provisional": provisional,
        }

    def run_cli(self, request):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = cli.main(["originals-inventory", json.dumps(request), "--json", "-w", str(self.ws.root)])
        return code, json.loads(output.getvalue()) if output.getvalue() else None, errors.getvalue()

    def prepare(self, *, mismatch=False, empty=False):
        checking_text = self.statement("Invented Checking", amount="100.01" if mismatch else "100.00", empty=empty)
        savings_text = self.statement("Invented Savings", amount="50.00", owner="Birch", empty=empty)
        checking = self.register("alpha.txt", checking_text)
        savings = self.register("beta.txt", savings_text)
        rows = [["B0", "2090-03-31", "Earlier", "USD", "1.00", "asset", "Aster"]] if empty else [
            ["B1", "2090-04-30", "Invented Checking", "USD", "100.00", "asset", "Aster"],
            ["B2", "2090-04-30", "Invented Savings", "USD", "50.00", "asset", "Birch"],
        ]
        self.import_ledger(rows)
        self.sources = {"checking": checking, "savings": savings}
        return checking, savings

    def test_registered_multiple_series_exact_controls_and_unmatched_evidence(self):
        checking, savings = self.prepare()
        inventory = self.register("inventory.json", json.dumps(self.plan(checking, savings)))
        before = self.ws.records_log.read_bytes()
        code, result, errors = self.run_cli(self.request(inventory))
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(result["schema"], originals_inventory.SCHEMA)
        self.assertTrue(result["one_off"])
        self.assertEqual(result["inventory_read"], {"state": "available", "reason": None})
        self.assertEqual(result["report"]["reconciliation"]["status"], "matched")
        self.assertFalse(result["report"]["reconciliation"]["inventory_designated"])
        self.assertEqual(result["activity_state"], "activity_present")
        self.assertEqual([row["series"] for row in result["series"]], ["checking", "savings"])
        checking_row, savings_row = result["series"]
        self.assertEqual(checking_row["identity"]["account"], "Invented Checking")
        self.assertEqual(savings_row["identity"]["account"], "Invented Savings")
        self.assertNotEqual(checking_row["identity"], savings_row["identity"])
        self.assertEqual([row["coverage_state"] for row in result["series"]], ["covered", "covered"])
        statement = checking_row["periods"][0]["statement_place"]
        self.assertEqual(statement["context"]["account"], [checking + "#l1"])
        self.assertEqual(statement["control_checks"]["count"], {
            "printed": "1", "computed": "1", "difference": "0", "places": [checking + "#l5"],
        })
        self.assertEqual(statement["control_checks"]["opening"], {
            "printed": "0.00", "places": [checking + "#l6"],
        })
        self.assertEqual(statement["net_control_checks"]["balance"], {
            "printed": "100.00", "computed": "100.00", "difference": "0.00", "places": [checking + "#l8"],
        })
        self.assertEqual(checking_row["periods"][0]["source_state"], "read")
        self.assertEqual(savings_row["periods"][0]["statement_place"]["net_control_checks"]["balance"]["printed"], "50.00")
        self.assertEqual(result["unmatched_statement_places"], [])
        self.assertIsNone(reconciliation.saved_inventory(
            self.ws, {"id": "cash-book", "version": "1.1.0"}, "balances", "as_of", "2090-04-01", "2090-04-30",
        ))
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        self.assertEqual(package_reports.query(
            self.ws, "cash-book", "balances", "as_of", until="2090-04-30", ledger_only=True,
        )["reconciliation"], {"status": "ledger-only"})

        extra = copy.deepcopy(result["report"]["reconciliation"])
        unknown = copy.deepcopy(statement)
        unknown["source"] = "src-999999999999"
        extra["statement_places"].append(unknown)
        distinct, unmatched = originals_inventory._series_view(self.plan(checking, savings), extra)
        self.assertEqual(len(distinct), 2)
        self.assertEqual(unmatched, [unknown])

    def test_gap_mismatch_provisional_and_unavailable_inventory_remain_reviewable(self):
        checking, savings = self.prepare()
        gap_inventory = self.register("gap.json", json.dumps(self.plan(checking, savings, gap=True)))
        before = self.ws.records_log.read_bytes()
        code, gap, _ = self.run_cli(self.request(gap_inventory))
        self.assertEqual(code, 1)
        self.assertEqual(gap["report"]["groups"], [])
        self.assertEqual(gap["report"]["reconciliation"]["status"], "blocked")
        by_series = {row["series"]: row for row in gap["series"]}
        self.assertEqual(by_series["checking"]["coverage_state"], "covered")
        self.assertEqual(by_series["savings"]["coverage_state"], "missing")
        self.assertEqual(by_series["savings"]["period_gaps"], [{
            "series": "savings", "reason": "gap", "since": "2090-04-01", "until": "2090-04-15",
        }])
        self.assertEqual(by_series["savings"]["periods"][0]["statement_place"]["control_checks"]["count"]["printed"], "1")
        self.assertEqual(self.ws.records_log.read_bytes(), before)

        mismatch_checking = self.register("changed.txt", self.statement("Invented Checking", amount="100.01"))
        mismatch_inventory = self.register("mismatch.json", json.dumps(self.plan(mismatch_checking, savings)))
        before = self.ws.records_log.read_bytes()
        code, mismatch, _ = self.run_cli(self.request(mismatch_inventory))
        self.assertEqual(code, 1)
        check = mismatch["report"]["reconciliation"]
        self.assertEqual(check["status"], "blocked")
        self.assertEqual(len(check["missing"]), 1)
        self.assertEqual(len(check["discrepancies"]), 1)
        self.assertEqual(check["missing"][0]["value"], "100.01")
        self.assertEqual([row["reconciliation_state"] for row in mismatch["series"]], ["blocked", "blocked"])
        self.assertEqual(mismatch["series"][0]["periods"][0]["statement_place"]["control_checks"]["closing"]["printed"], "100.01")
        self.assertEqual(self.ws.records_log.read_bytes(), before)

        code, provisional, _ = self.run_cli(self.request(mismatch_inventory, provisional=True))
        self.assertEqual(code, 1)
        self.assertEqual(provisional["report"]["reconciliation"]["status"], "provisional")
        self.assertTrue(provisional["report"]["groups"])
        self.assertEqual([row["reconciliation_state"] for row in provisional["series"]], ["provisional", "provisional"])
        self.assertEqual(self.ws.records_log.read_bytes(), before)

        absent = "src-999999999999"
        code, unavailable, _ = self.run_cli(self.request(absent))
        self.assertEqual(code, 1)
        self.assertEqual(unavailable["request"]["inventory"], absent)
        self.assertEqual(unavailable["inventory_read"]["state"], "unavailable")
        self.assertIn(absent, unavailable["inventory_read"]["reason"])
        self.assertEqual(unavailable["report"]["reconciliation"]["status"], "blocked")
        self.assertEqual((unavailable["series"], unavailable["report"]["groups"]), ([], []))
        self.assertEqual(self.ws.records_log.read_bytes(), before)

    def test_catalog_describes_valid_inventories_without_running_or_selecting_one(self):
        checking, savings = self.prepare()
        inventory = self.register("inventory.json", json.dumps(self.plan(checking, savings)))
        self.register("unrelated.json", json.dumps({"sources": [], "note": "Not an inventory"}))
        invalid = self.plan(checking, savings)
        invalid["runner_only"] = True
        invalid_id = self.register("invalid-inventory.json", json.dumps(invalid))
        before = self.ws.records_log.read_bytes()

        result = originals_inventory.catalog(self.ws)
        self.assertEqual(result["schema"], originals_inventory.CATALOG_SCHEMA)
        self.assertEqual([row["inventory"] for row in result["inventories"]], [invalid_id, inventory])
        unavailable, available = result["inventories"]
        self.assertEqual(unavailable["state"], "unavailable")
        self.assertIn("missing or unknown fields", unavailable["reason"])
        self.assertEqual(available["state"], "available")
        self.assertIsNone(available["reason"])
        self.assertEqual(available["request"], self.request(inventory))
        self.assertEqual(available["source_count"], 2)
        self.assertEqual([row["identity"]["account"] for row in available["accounts"]],
                         ["Invented Checking", "Invented Savings"])
        self.assertEqual([row["source"] for row in available["periods"]], [checking, savings])
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        self.assertIsNone(reconciliation.saved_inventory(
            self.ws, {"id": "cash-book", "version": "1.1.0"}, "balances", "as_of", "2090-04-01", "2090-04-30",
        ))
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(Exception, "Only the person"):
                originals_inventory.catalog(self.ws)
        self.assertEqual(self.ws.records_log.read_bytes(), before)

    def test_no_activity_requires_matching_printed_zero_controls(self):
        checking, savings = self.prepare(empty=True)
        inventory = self.register("empty.json", json.dumps(self.plan(checking, savings)))
        before = self.ws.records_log.read_bytes()
        code, result, _ = self.run_cli(self.request(inventory))
        self.assertEqual(code, 0)
        self.assertEqual(result["activity_state"], "no_activity")
        self.assertEqual(result["report"]["reconciliation"]["matched"], 0)
        self.assertEqual(result["report"]["reconciliation"]["report_only"], 0)
        self.assertTrue(all(row["periods"][0]["statement_place"]["control_checks"]["count"]["printed"] == "0"
                            for row in result["series"]))
        check = result["report"]["reconciliation"]
        for name in ("count locator only", "missing computation", "missing net control", "fractional net", "outside period"):
            with self.subTest(name=name):
                changed = copy.deepcopy(check)
                statement = changed["statement_places"][0]
                if name == "count locator only":
                    del statement["control_checks"]["count"]
                elif name == "missing computation":
                    del statement["control_checks"]["closing"]["computed"]
                elif name == "missing net control":
                    del statement["net_control_checks"]
                elif name == "fractional net":
                    statement["net_control_checks"]["balance"].update(printed="0." + "0" * 40 + "1")
                else:
                    statement.update(since="2090-03-01", until="2090-03-31")
                self.assertEqual(originals_inventory._activity_state(changed), "unknown")
        self.assertEqual(self.ws.records_log.read_bytes(), before)

    def test_unreadable_registered_inventory_is_not_a_successfully_empty_review_catalog(self):
        empty = originals_inventory.review_catalog(self.ws)
        self.assertEqual((empty["state"], empty["inventories"]), ("available", []))
        checking, savings = self.prepare()
        inventory = self.register("inventory.json", json.dumps(self.plan(checking, savings)))
        original = next((self.ws.sources_dir / inventory).glob("original*"))
        original.chmod(0o600)
        original.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(Exception, "SHA-256"):
            originals_inventory.review_catalog(self.ws)

    def test_carry_in_and_nonzero_balance_do_not_prove_zero_printed_controls(self):
        _, savings = self.prepare(empty=True)
        cases = {
            "preceding": self.statement("Invented Checking").replace("2090-04-30", "2090-03-31"),
            "unchanged": self.statement("Invented Checking", empty=True)
                .replace("Opening: 0.00", "Opening: 7.13").replace("Closing: 0.00", "Closing: 7.13"),
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                checking = self.register(f"{name}.txt", text)
                plan = self.plan(checking, savings)
                plan["sources"][0]["allow_preceding_entries"] = True
                inventory = self.register(f"{name}.json", json.dumps(plan))
                result = originals_inventory.reconcile(self.ws, self.request(inventory))
                check = result["report"]["reconciliation"]
                self.assertEqual((check["status"], check["matched"], check["report_only"]), ("matched", 0, 0))
                self.assertEqual(result["activity_state"], "unknown")
                count = check["statement_places"][0]["control_checks"]["count"]
                self.assertEqual(count["printed"], "1" if name == "preceding" else "0")

    def test_shared_statement_attaches_each_reading_and_failure_to_its_declared_series(self):
        self.import_ledger([["B1", "2090-04-30", "Invented Checking", "USD", "100.00", "asset", "Aster"],
                            ["B2", "2090-04-30", "Invented Savings", "USD", "50.00", "asset", "Birch"]])
        shared = self.register("shared.txt", "C 2090-04-30 100.00 Aster\nC Increases: 100.00\nC Decreases: 0.00\n"
                               "S 2090-04-30 50.00 Birch\nS Increases: 50.00\nS Decreases: 0.00\n")
        plan = self.plan(shared, shared)
        for item, prefix, other, owner in zip(plan["sources"], "CS", "SC", ("Aster", "Birch")):
            old = self.layout()
            item.update(select={"Owner": owner}, layout={
                "entry": prefix + " " + old["entry"], "ignore": [other + " .+"],
                "controls": {name: prefix + " " + old["controls"][name] for name in ("increases", "decreases")},
            })
        good = self.register("shared.json", json.dumps(plan))
        result = originals_inventory.reconcile(self.ws, self.request(good))
        check = result["report"]["reconciliation"]
        self.assertEqual(check["status"], "matched", check["problems"])
        check["statement_places"].reverse()
        rows, unmatched = originals_inventory._series_view(plan, check)
        self.assertEqual(unmatched, [])
        self.assertEqual([r["periods"][0]["statement_place"]["controls"]["increases"] for r in rows],
                         [shared + "#l2", shared + "#l5"])

        plan["sources"][0]["map"]["balance"] = "Absent"
        bad = self.register("one-failed.json", json.dumps(plan))
        result = originals_inventory.reconcile(self.ws, self.request(bad))
        checking, savings = [r["periods"][0] for r in result["series"]]
        self.assertEqual(result["report"]["reconciliation"]["status"], "blocked")
        self.assertEqual(checking["source_state"], "failed")
        self.assertIsNone(checking["statement_place"])
        failure, = checking["failed_sources"]
        self.assertEqual([failure[k] for k in ("series", "source", "since", "until")],
                         ["checking", shared, plan["since"], plan["until"]])
        self.assertEqual(savings["source_state"], "read")
        self.assertEqual(savings["failed_sources"], [])
        self.assertEqual(savings["statement_place"]["control_checks"]["increases"]["printed"], "50.00")

    def test_revision_covers_registered_inputs_and_restricted_catalog_omits_dependents(self):
        checking, savings = self.prepare()
        inventory = self.register("inventory.json", json.dumps(self.plan(checking, savings)))
        result = originals_inventory.reconcile(self.ws, self.request(inventory))
        old = result["provenance"]
        self.assertEqual(old, originals_inventory.review_catalog(self.ws)["provenance"])
        self.assertEqual(old["workspace_id"], self.ws.id)
        self.assertEqual(old["record_head"], receipts.log_head(self.ws))
        self.assertRegex(old["input_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(result["checked_at"].endswith("Z"))
        self.register("another.txt", "An invented additional registered original.")
        with patch.object(package_reports, "query", side_effect=AssertionError("catalog ran a report")):
            new = originals_inventory.review_catalog(self.ws)["provenance"]
        self.assertEqual(old["record_head"], new["record_head"])
        self.assertNotEqual(old["input_sha256"], new["input_sha256"])
        sources.set_fences(self.ws, checking, add=["restricted"], why="Restrict one invented statement")
        for boundary in ({"for_export": True}, {"boundary": "local"}, {"boundary": "ai"}):
            limited = originals_inventory.catalog(self.ws, **boundary)
            self.assertGreater(limited["withheld"], 0)
            self.assertNotIn("provenance", limited)
            for private in (inventory, checking, "Invented Checking"):
                self.assertNotIn(private, json.dumps(limited))
        self.assertIn(inventory, json.dumps(originals_inventory.review_catalog(self.ws)["inventories"]))

    def test_request_and_person_boundaries_do_not_retry_or_write(self):
        checking, savings = self.prepare()
        inventory = self.register("inventory.json", json.dumps(self.plan(checking, savings)))
        before = self.ws.records_log.read_bytes()
        code, result, errors = self.run_cli({"inventory": inventory})
        self.assertEqual((code, result), (2, None))
        self.assertIn("Name package, dataset, report, inventory, since, and until", errors)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            code, result, errors = self.run_cli(self.request(inventory))
        self.assertEqual((code, result), (2, None))
        self.assertIn("Only the person", errors)
        self.assertEqual(self.ws.records_log.read_bytes(), before)

    def test_catalog_handles_undated_datasets_and_missing_or_unmeasured_reports(self):
        undated = self.root / "undated.json"
        undated.write_text(json.dumps({
            "schema_version": 2, "id": "undated", "version": "1.0.0",
            "capabilities": {"datasets": {"accounts": {"fields": {"account": {"required": True}, "type": {}},
                                                       "reports": {"by_type": {"group_by": ["type"]}}}}},
        }), encoding="utf-8")
        packages.install(self.ws, undated)
        undated_inv = {
            "schema_version": 1,
            "package": {"id": "undated", "version": "1.0.0"},
            "dataset": "accounts",
            "report": "by_type",
            "since": "2090-04-01",
            "until": "2090-04-30",
            "coverage": {"a": {"account": "Invented Checking"}},
            "sources": [{"source": "src-0123456789ab", "series": "a", "since": "2090-04-01", "until": "2090-04-30"}],
        }
        undated_id = self.register("undated-inv.json", json.dumps(undated_inv))
        missing_report_inv = {
            "schema_version": 1,
            "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "transactions",
            "report": "nonexistent_report",
            "since": "2090-04-01",
            "until": "2090-04-30",
            "coverage": {"sample": {"account": "Invented Checking", "currency": "USD"}},
            "sources": [{"source": "src-0123456789ab", "series": "sample", "since": "2090-04-01", "until": "2090-04-30"}],
        }
        missing_id = self.register("missing-report-inv.json", json.dumps(missing_report_inv))
        cat = originals_inventory.catalog(self.ws)
        by_id = {row["inventory"]: row for row in cat["inventories"]}
        self.assertEqual(by_id[undated_id]["state"], "unavailable")
        self.assertIn("date", by_id[undated_id]["reason"].lower())
        self.assertEqual(by_id[missing_id]["state"], "unavailable")
        self.assertIn("measured report", by_id[missing_id]["reason"].lower())
        rev = originals_inventory.review_catalog(self.ws)
        self.assertEqual(rev["state"], "available")

    def test_series_view_binds_shared_periods_unambiguously_and_classifies_skipped_editions(self):
        # 1. Two declarations sharing (series, source, since, until): one fails, one succeeds.
        shared_txt = self.register("dual-period.txt",
                                   "A 2090-04-30 100.00 Aster\nA Increases: 100.00\nA Decreases: 0.00\n"
                                   "B 2090-04-30 50.00 Birch\nB Increases: 50.00\nB Decreases: 0.00\n")
        base_plan = {
            "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "balances", "report": "as_of", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {"checking": {"account": "Invented Checking", "currency": "USD", "kind": "asset"}},
            "sources": [
                {"source": shared_txt, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                 "select": {"Owner": "Aster"}, "map": {"date": "Day", "balance": "Absent"}},
                {"source": shared_txt, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                 "select": {"Owner": "Birch"}, "map": {"date": "Day", "balance": "Balance"}},
            ],
        }
        # With declaration_index (as reconciliation.compare emits): exact 1-to-1 binding.
        indexed_check = {
            "inventory": "src-0123456789ab", "status": "blocked",
            "failed_sources": [{"series": "checking", "source": shared_txt, "since": "2090-04-01",
                                "until": "2090-04-30", "declaration_index": 0, "reason": "missing column"}],
            "statement_places": [{"series": "checking", "source": shared_txt, "since": "2090-04-01",
                                  "until": "2090-04-30", "declaration_index": 1, "controls": {"increases": shared_txt + "#l5"}}],
        }
        rows, unmatched = originals_inventory._series_view(base_plan, indexed_check)
        self.assertEqual(unmatched, [])
        self.assertEqual([(p["source_state"], p["statement_state"], len(p["failed_sources"])) for p in rows[0]["periods"]],
                         [("failed", "not_supplied", 1), ("read", "supplied", 0)])

        # Without declaration_index on shared keys: never misattribute the statement or duplicate failure.
        unindexed_check = {
            "inventory": "src-0123456789ab", "status": "blocked",
            "failed_sources": [{"series": "checking", "source": shared_txt, "since": "2090-04-01",
                                "until": "2090-04-30", "reason": "missing column"}],
            "statement_places": [{"series": "checking", "source": shared_txt, "since": "2090-04-01",
                                  "until": "2090-04-30", "controls": {"increases": shared_txt + "#l5"}}],
        }
        rows_u, unmatched_u = originals_inventory._series_view(base_plan, unindexed_check)
        self.assertEqual(len(unmatched_u), 1)
        self.assertEqual([(p["source_state"], p["statement_state"], len(p["failed_sources"])) for p in rows_u[0]["periods"]],
                         [("unknown", "not_supplied", 0), ("unknown", "not_supplied", 0)])

        # 2. Superseded earlier edition is marked "superseded" (not "read") alongside current edition.
        def edition_text(rev, amount, issue_day):
            return (f"Survey\nIssuer: Paper Works\nSurvey No. S-40\nRevision: {rev}\nIssue date: {issue_day}\n"
                    f"2090-04-30 {amount} Aster\nIncreases: {amount}\nDecreases: 0.00\n")

        older = self.register("old-ed.txt", edition_text(1, "90.00", "2090-05-01"))
        newer = self.register("new-ed.txt", edition_text(2, "100.00", "2090-05-05"))
        self.import_ledger([["B1", "2090-04-30", "Invented Checking", "USD", "100.00", "asset", "Aster"]])
        ed_layout = {
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Balance>[-.\d]+) (?P<Owner>\S+)",
            "ignore": ["Survey", r"Issuer: .+", r"Survey No\. .+", r"Revision: \d+", r"Issue date: .+"],
            "controls": {"increases": r"Increases: (?P<value>[-.\d]+)", "decreases": r"Decreases: (?P<value>[-.\d]+)"},
        }
        ed_plan = {
            "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "balances", "report": "as_of", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {"checking": {"account": "Invented Checking", "currency": "USD", "kind": "asset"}},
            "identify_by": ["owner"],
            "sources": [
                {"source": older, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                 "map": {"date": "Day", "balance": "Balance", "owner": "Owner"},
                 "set": {"account": "Invented Checking", "currency": "USD", "kind": "asset"}, "layout": ed_layout},
                {"source": newer, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                 "map": {"date": "Day", "balance": "Balance", "owner": "Owner"},
                 "set": {"account": "Invented Checking", "currency": "USD", "kind": "asset"}, "layout": ed_layout},
            ],
        }
        ed_inv = self.register("ed-inv.json", json.dumps(ed_plan))
        reconciled = originals_inventory.reconcile(self.ws, self.request(ed_inv))
        self.assertEqual(reconciled["report"]["reconciliation"]["status"], "matched",
                         reconciled["report"]["reconciliation"])
        self.assertEqual([(p["source"], p["source_state"], p["statement_state"])
                          for p in reconciled["series"][0]["periods"]],
                         [(older, "superseded", "not_supplied"), (newer, "read", "supplied")])


if __name__ == "__main__":
    unittest.main()
