"""Complete finance selection catalogs over an invented equipment cooperative."""
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, financial_catalog as catalog, owned, package_tables, packages, records, workspace
from _helpers import PROFILES, TempCache


class FinancialCatalogTests(unittest.TestCase):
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
        self.sources = {}
        self.number = 0

    def take(self, package, dataset, headings, rows, table=None):
        self.number += 1
        path = self.root / (str(self.number) + "-" + dataset + ".csv")
        with path.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headings)
            writer.writerows(rows)
        result = package_tables.import_table(
            self.ws, package, dataset, path,
            table=table or (dataset + "_rows"), why="invented catalog fixture",
        )
        self.tables[(package, dataset, result["table"])] = result["table"]
        self.sources[(package, dataset, result["table"])] = result["source"]
        return result

    def items(self, rows):
        return self.take(
            "financial-chronology", "items", ["id", "item", "kind", "title", "owner", "note"], rows,
        )

    def balances(self, rows, table=None):
        return self.take(
            "accounting", "balances",
            ["id", "date", "account", "currency", "balance", "kind", "owner", "institution", "description"],
            rows, table=table,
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

    def milestones(self, rows):
        return self.take(
            "financial-chronology", "milestones",
            ["id", "milestone", "date", "kind", "asserted_by", "posture", "note"], rows,
        )

    def transactions(self, rows):
        return self.take(
            "accounting", "transactions",
            ["id", "date", "account", "currency", "amount", "credit", "debit", "payee", "description",
             "category", "kind", "owner", "affidavit_line", "transaction_id"], rows,
        )

    def install_extension(self):
        manifest = {
            "schema_version": 2,
            "id": "cooperative-finance",
            "version": "0.1.0",
            "requires": {"financial-chronology": packages.get(self.ws, "financial-chronology")["version"]},
            "fence": "financial",
            "extensions": {
                "org.example.cooperative": {
                    "contract": "example.cooperative-finance/0.1",
                    "display_labels": {
                        "currencies": {"USD": "US dollars"},
                        "scenarios": {"planning-case": "Planning case"},
                        "position_kinds": {"proposal": "Member proposal"},
                        "classification_values": {"operating": "Operating equipment"},
                        "milestone_kinds": {"valuation": "Valuation review"},
                    },
                },
            },
            "capabilities": {
                "fences": {
                    "financial": {
                        "description": "Invented financial fixture records.",
                        "keeps_out": ["local", "ai", "export"],
                    },
                },
                "datasets": {
                    "assumptions": {
                        "fields": {
                            "assumption": {"required": True},
                            "scenario": {},
                            "currency": {},
                            "note": {},
                        },
                        "unique_by": ["assumption"],
                    },
                },
            },
        }
        path = self.root / "cooperative-package.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        packages.install(self.ws, path)
        return self.take(
            "cooperative-finance", "assumptions", ["id", "assumption", "scenario", "currency", "note"],
            [["A1", "assumption-a", "planning-case", "CAD", "Invented planning assumption"]],
        )

    def rowid(self, package, dataset, key, table=None):
        table = table or dataset + "_rows"
        return self.tables[(package, dataset, table)] + "/" + key

    def candidate(self, result, collection, identifier):
        return next(row for row in result[collection] if row["id"] == identifier)

    def complete_fixture(self):
        self.install_extension()
        self.items([
            ["I1", "camera", "asset", "Camera", "Aster", "studio equipment"],
            ["I2", "sensor", "asset", "Sensor", "Birch", "measuring equipment"],
        ])
        self.balances([
            ["B1", "2090-01-01", "camera", "USD", "100.00", "asset", "Aster", "First Bank", "Opening"],
            ["B2", "2092-02-03", "camera", "EUR", "200.50", "asset", "Aster", "Other Bank", "Later observation"],
            ["B3", "2090-04-01", "sensor", "USD", "unreadable", "asset", "Birch", "Gauge Library", "Unknown amount"],
        ])
        self.classifications([
            ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Aster", "2090-02-01",
             "Recorded review", "Reviewer A", "checked"],
            ["C2", "class-sensor", "sensor", "optics", "optical", "asserted", "Birch", "2090-02-02",
             "Recorded assertion", "Reviewer B", "pending"],
            ["C3", "class-future", "camera", "lens", "optical", "reviewed", "Aster", "2092-02-04",
             "Later review", "Reviewer A", "checked"],
        ])
        self.positions([
            ["P1", "position-review", "2090-03-01", "review", "Aster", "1", "", "First position"],
            ["P2", "position-future", "2092-03-01", "proposal", "Birch", "2", "position-review", "Later position"],
        ])
        self.milestones([
            ["M1", "milestone-review", "2090-01-15", "valuation", "Reviewer A", "reviewed", "First valuation"],
            ["M2", "milestone-future", "2092-01-15", "audit", "Reviewer B", "asserted", "Later audit"],
        ])
        self.transactions([
            ["N1", "2090-03-01", "Operating", "GBP", "-3.00", "", "", "Tool Library", "Invented expense",
             "Equipment", "expense", "Aster", "", "transaction-a"],
        ])

    def test_complete_candidates_labels_provenance_and_no_defaults(self):
        self.complete_fixture()
        before = self.ws.records_log.read_bytes()
        result = catalog.catalog(self.ws, {})
        self.assertEqual(catalog.catalog(self.ws, {}), result)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        json.dumps(result, allow_nan=False)

        self.assertEqual(result["schema"], "factualfilings.finance-catalog/0.1")
        self.assertEqual(result["catalog"], {"id": "financial-catalog", "version": "0.2.0"})
        self.assertEqual([row["id"] for row in result["currencies"]], ["CAD", "EUR", "GBP", "USD"])
        self.assertEqual([row["id"] for row in result["scenarios"]], ["planning-case"])
        self.assertEqual({row["id"] for row in result["positions"]}, {"position-review", "position-future"})
        self.assertEqual({row["id"] for row in result["value_observations"]}, {
            self.rowid("accounting", "balances", "B1"),
            self.rowid("accounting", "balances", "B2"),
            self.rowid("accounting", "balances", "B3"),
        })
        self.assertEqual({row["id"] for row in result["classifications"]}, {
            "class-camera", "class-sensor", "class-future",
        })
        self.assertEqual({row["id"] for row in result["milestones"]}, {"milestone-review", "milestone-future"})

        self.assertEqual(result["selection"], {
            "classification_history": True,
            "currency": None, "scenario": None, "position": None,
            "values": [], "classifications": [], "milestones": [], "automatic": False,
        })
        self.assertFalse(result["rules"]["automatic_selection"])
        for collection in catalog.COLLECTIONS:
            self.assertTrue(all(row["selected"] is False for row in result[collection]), collection)
        self.assertIn("cooperative-finance.assumptions", result["coverage"]["datasets"])
        self.assertIn("financial-chronology.claim_amounts", result["coverage"]["datasets"])
        self.assertIn("financial-chronology.transfers", result["coverage"]["datasets"])
        self.assertIn("cooperative-finance", {row["id"] for row in result["provenance"]["packages"]})

        usd = self.candidate(result, "currencies", "USD")
        self.assertEqual((usd["currency"], usd["label"]), ("USD", "US dollars"))
        self.assertEqual(usd["input_count"], 2)
        self.assertIsNone(usd["origin"])
        self.assertEqual(len(usd["provenance"]), 2)
        scenario = result["scenarios"][0]
        self.assertEqual((scenario["scenario"], scenario["label"]), ("planning-case", "Planning case"))
        self.assertEqual(scenario["lifecycle"], "scenario")

        future_id = self.rowid("accounting", "balances", "B2")
        future = self.candidate(result, "value_observations", future_id)
        self.assertEqual(future["observation"], future_id)
        self.assertEqual(future["item"], "camera")
        self.assertEqual(future["item_label"], "Camera")
        self.assertEqual(future["date"], "2092-02-03")
        self.assertEqual(future["amount"], "200.50")
        self.assertEqual(future["recorded_amount"], "200.50")
        self.assertEqual(future["currency"], "EUR")
        self.assertEqual(future["owner"], "Aster")
        self.assertEqual(future["lifecycle"], "observed")
        self.assertTrue(future["item_known"])
        self.assertIn("Camera", future["label"])
        self.assertIn("2092-02-03", future["label"])
        self.assertIn("200.50 EUR", future["label"])
        self.assertIn("Later observation", future["label"])

        unknown = self.candidate(result, "value_observations", self.rowid("accounting", "balances", "B3"))
        self.assertIsNone(unknown["amount"])
        self.assertEqual(unknown["recorded_amount"], "unreadable")
        self.assertTrue(unknown["problems"])
        self.assertIn("Amount unreadable", unknown["label"])

        classification = self.candidate(result, "classifications", "class-camera")
        self.assertEqual(classification["decision"], "class-camera")
        self.assertEqual(classification["item_label"], "Camera")
        self.assertEqual(classification["classification"], "operating")
        self.assertEqual(classification["classification_label"], "Operating equipment")
        self.assertEqual(classification["posture"], "reviewed")
        self.assertEqual(classification["review"], "checked")
        self.assertEqual(classification["reviewer"], "Reviewer A")
        self.assertEqual(classification["lifecycle"], "reviewed")
        self.assertIn("Operating equipment", classification["label"])

        position = self.candidate(result, "positions", "position-future")
        self.assertEqual(position["kind_label"], "Member proposal")
        self.assertEqual(position["lifecycle"], "proposal")
        self.assertEqual(position["owner"], "Birch")
        self.assertEqual(position["supersedes"], "position-review")
        self.assertEqual(self.candidate(result, "positions", "position-review")["superseded_by"], ["position-future"])
        milestone = self.candidate(result, "milestones", "milestone-review")
        self.assertEqual(milestone["kind_label"], "Valuation review")
        self.assertEqual(milestone["posture"], "reviewed")
        self.assertEqual(milestone["owner"], "Reviewer A")

        for collection in ("value_observations", "classifications", "positions", "milestones"):
            for row in result[collection]:
                with self.subTest(collection=collection, id=row["id"]):
                    origin = row["origin"]
                    self.assertEqual(row["provenance"], [origin])
                    self.assertEqual(row["source"], origin["source"])
                    self.assertEqual(origin["id"], row.get("row_id", row["id"]))
                    self.assertEqual(len(origin["source_sha256"]), 64)
                    self.assertIn("#row:", origin["origin"])
                    self.assertIsInstance(origin["revisions"], list)
        for collection in ("currencies", "scenarios"):
            for row in result[collection]:
                self.assertTrue(row["provenance"])
                self.assertTrue(row["source"])

        provenance = result["provenance"]
        self.assertGreater(provenance["record_head"]["changes"], 0)
        self.assertEqual(len(provenance["input_sha256"]), 64)
        input_ids = {row["id"] for row in provenance["inputs"]}
        self.assertIn(future_id, input_ids)
        self.assertIn(self.rowid("cooperative-finance", "assumptions", "A1"), input_ids)
        self.assertIn(self.rowid("financial-chronology", "milestones", "M2"), input_ids)
        self.assertEqual(len(provenance["sources"]), 7)
        self.assertTrue(all(len(row["sha256"]) == 64 for row in provenance["sources"]))
        self.assertEqual(result["coverage"]["candidates"]["value_observations"]["state"], "visible")
        self.assertEqual(result["coverage"]["candidates"]["scenarios"]["state"], "visible")
        self.assertFalse(result["coverage"]["empty"])

    def test_revision_head_and_input_fingerprint_expose_candidate_changes(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        binding = self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "Original observation"],
        ])
        table = binding["table"]
        owned.own(self.ws, table, why="maintain invented catalog corrections")
        first = catalog.catalog(self.ws, {})
        before = self.ws.records_log.read_bytes()
        self.assertEqual(catalog.catalog(self.ws, {}), first)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        row_id = self.rowid("accounting", "balances", "B1")
        first_value = self.candidate(first, "value_observations", row_id)
        self.assertEqual(first_value["amount"], "10.00")

        owned.write(self.ws, table, "set", "B1", {"balance": "12.50"}, why="correct invented balance")
        second = catalog.catalog(self.ws, {})
        second_value = self.candidate(second, "value_observations", row_id)
        self.assertEqual(second_value["id"], first_value["id"])
        self.assertEqual(second_value["amount"], "12.50")
        self.assertNotEqual(first["provenance"]["input_sha256"], second["provenance"]["input_sha256"])
        self.assertNotEqual(first["provenance"]["record_head"], second["provenance"]["record_head"])
        self.assertIsInstance(second_value["origin"]["revision"], int)
        self.assertTrue(second_value["origin"]["revisions"])
        self.assertEqual(second_value["origin"]["revision"], second_value["origin"]["revisions"][-1])
        self.assertEqual(first_value["origin"]["source_sha256"], second_value["origin"]["source_sha256"])

        owned.write(
            self.ws, table, "add", "B2",
            {"date": "2092-07-01", "account": "camera", "currency": "USD", "balance": "99.00", "kind": "asset"},
            why="add later invented observation",
        )
        third = catalog.catalog(self.ws, {})
        self.assertIn(self.rowid("accounting", "balances", "B2"), {
            row["id"] for row in third["value_observations"]
        })
        self.assertNotEqual(second["provenance"]["input_sha256"], third["provenance"]["input_sha256"])
        self.assertNotEqual(second["provenance"]["record_head"], third["provenance"]["record_head"])

    def test_empty_withheld_and_mixed_boundaries_do_not_name_hidden_inputs(self):
        empty = catalog.catalog(self.ws, {})
        self.assertEqual(empty["date_extent"], {"start": None, "end": None})
        for collection in catalog.COLLECTIONS:
            self.assertEqual(empty[collection], [])
            self.assertEqual(empty["coverage"]["candidates"][collection]["state"], "empty")
            self.assertEqual(empty["coverage"]["candidates"][collection]["withheld"], 0)
        self.assertTrue(empty["coverage"]["empty"])
        self.assertEqual(empty["coverage"]["state"], "empty")
        self.assertEqual(empty["provenance"]["inputs"], [])

        self.install_extension()
        self.items([["I1", "camera", "asset", "Invented Camera Title", "Aster", ""]])
        self.classifications([
            ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Aster", "2090-05-01",
             "", "Reviewer", "checked"],
        ])
        self.positions([["P1", "position-a", "2090-05-02", "proposal", "Aster", "1", "", ""]])
        self.milestones([["M1", "milestone-a", "2090-05-03", "valuation", "Reviewer", "reviewed", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "Visible observation"],
        ])
        hidden = self.balances([
            ["B2", "2090-05-02", "camera", "EUR", "999.00", "asset", "Hidden Owner", "", "Hidden observation"],
        ], table="other_balances")
        hidden_id = self.rowid("accounting", "balances", "B2", table="other_balances")
        hidden_source = hidden["source"]

        for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            with self.subTest(options=options):
                result = catalog.catalog(self.ws, options)
                self.assertEqual(result["date_extent"], {"start": None, "end": None})
                for collection in catalog.COLLECTIONS:
                    self.assertEqual(result[collection], [])
                    self.assertEqual(result["coverage"]["candidates"][collection]["state"], "withheld")
                    self.assertFalse(result["coverage"]["candidates"][collection]["empty"])
                self.assertGreater(result["coverage"]["withheld"], 0)
                self.assertEqual(result["coverage"]["state"], "withheld")
                self.assertFalse(result["coverage"]["empty"])
                self.assertEqual(result["provenance"]["inputs"], [])
                self.assertEqual(result["provenance"]["sources"], [])
                serialized = json.dumps(result)
                for secret in ("Invented Camera Title", "Aster", "Hidden Owner", "Hidden observation",
                               "999.00", hidden_id, hidden_source):
                    self.assertNotIn(secret, serialized)
                self.assertIsNotNone(result["provenance"]["record_head"]["changes"])

        with patch.dict("os.environ", {"COLLATOR_ASSISTANT": "1"}):
            assisted = catalog.catalog(self.ws, {})
        self.assertEqual(assisted["value_observations"], [])
        self.assertGreater(assisted["coverage"]["withheld"], 0)
        self.assertNotIn("Invented Camera Title", json.dumps(assisted))

        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, hidden_id, ["restricted"], why="withhold invented value from assistant")
        visible = catalog.catalog(self.ws, {})
        self.assertEqual(len(visible["value_observations"]), 2)
        mixed = catalog.catalog(self.ws, {"boundary": "ai"})
        self.assertEqual([row["id"] for row in mixed["value_observations"]], [
            self.rowid("accounting", "balances", "B1"),
        ])
        coverage = mixed["coverage"]["candidates"]["value_observations"]
        self.assertEqual((coverage["visible"], coverage["withheld"], coverage["state"]), (1, 1, "partial"))
        self.assertFalse(coverage["empty"])
        serialized = json.dumps(mixed)
        for secret in ("Hidden Owner", "Hidden observation", "999.00", hidden_id, hidden_source):
            self.assertNotIn(secret, serialized)
        self.assertNotIn(hidden_id, {row["id"] for row in mixed["provenance"]["inputs"]})
        self.assertNotIn(hidden_source, {row["id"] for row in mixed["provenance"]["sources"]})

    def test_catalog_includes_order_effective_dates(self):
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note", "effective"],
            [["P1", "order-entered", "2090-09-15", "order", "", "1", "", "invented order", "2090-11-01"]],
        )
        result = catalog.catalog(self.ws, {})
        self.assertEqual(result["positions"][0]["effective"], "2090-11-01")
        self.assertEqual(result["positions"][0]["recorded_effective"], "2090-11-01")
        self.assertEqual(result["effectiveDates"], ["2090-11-01"])
        self.assertEqual(result["date_extent"], {"start": "2090-09-15", "end": "2090-11-01"})

    def test_positions_validate_effective_and_termination_dates_and_exclude_invalid_effective_dates(self):
        self.take(
            "financial-chronology", "positions",
            ["id", "position", "date", "kind", "party", "version", "supersedes", "note", "effective", "termination"],
            [
                ["P1", "pos-valid", "2090-09-15", "order", "", "1", "", "valid", "2090-11-01", "2091-11-01"],
                ["P2", "pos-bad-eff", "2090-09-16", "order", "", "1", "", "bad eff", "2090-02-30", "not-a-date"],
                ["P3", "pos-tbd", "2090-09-17", "order", "", "1", "", "tbd eff", "TBD", ""],
                ["P4", "pos-problem", "2090-09-18", "order", "", "1", "", "bad term", "2090-12-01", "bad-term"],
            ],
        )
        result = catalog.catalog(self.ws, {})
        by_id = {row["id"]: row for row in result["positions"]}
        self.assertEqual(by_id["pos-valid"]["effective"], "2090-11-01")
        self.assertEqual(by_id["pos-valid"]["termination"], "2091-11-01")
        self.assertIsNone(by_id["pos-bad-eff"]["effective"])
        self.assertEqual(by_id["pos-bad-eff"]["recorded_effective"], "2090-02-30")
        self.assertIsNone(by_id["pos-bad-eff"]["termination"])
        self.assertEqual(by_id["pos-bad-eff"]["recorded_termination"], "not-a-date")
        self.assertIsNone(by_id["pos-tbd"]["effective"])
        self.assertEqual(by_id["pos-tbd"]["recorded_effective"], "TBD")
        self.assertEqual(by_id["pos-problem"]["effective"], "2090-12-01")
        self.assertTrue(by_id["pos-problem"]["problems"])
        self.assertEqual(result["effectiveDates"], ["2090-11-01"])

    def test_misfit_catalog_issues_emit_structured_dict_origins(self):
        path = self.root / "misfit_positions.csv"
        path.write_text(
            "id,position,date,kind,party,version,supersedes,note,effective\n"
            "P1,pos-ok,2090-09-15,order,,1,,valid,2090-11-01\n"
            "P2,pos-bad,2090-09-16,order,,1,,bad,TBD\n"
            "P3,pos-misfit,2090-09-17,order,,1,,misfit,2090-11-02,extra-cell\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "financial-chronology", "positions", path, table="positions_rows", why="invented misfit positions",
        )
        result = catalog.catalog(self.ws, {})
        self.assertTrue(result["issues"])
        for issue in result["issues"]:
            self.assertIsInstance(issue["origin"], dict)
            self.assertEqual(issue["origin"]["package"], "financial-chronology")
            self.assertEqual(issue["origin"]["dataset"], "positions")
            self.assertEqual(issue["origin"]["id"], issue["id"])
        misfit = next(issue for issue in result["issues"] if issue["id"] == "positions_rows/P3")
        self.assertIn("#row:", misfit["origin"]["origin"])

    def test_registered_account_dates_contribute_with_their_own_boundary(self):
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.items([["I1", "reserve", "asset", "Reserve", "Birch", ""]])
        self.balances([["B1", "2090-05-31", "reserve", "USD", "40", "asset", "Birch", "", ""]])
        self.take("statement-ledger", "accounts", ["id", "account", "currency", "type", "statement_sign", "opened", "closed"],
                  [["A1", "reserve", "USD", "savings", "1", "4/3/2089", "11/14/2091"]])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "accounts_rows/A1", ["restricted"], why="private account register")
        self.assertEqual(catalog.catalog(self.ws, {})["date_extent"], {"start": "2089-04-03", "end": "2091-11-14"})
        visible = catalog.catalog(self.ws, {"for_export": True})
        self.assertEqual(visible["date_extent"], {"start": "2090-05-31", "end": "2090-05-31"})
        self.assertEqual(visible["coverage"]["datasets"]["statement-ledger.accounts"]["withheld"], 1)

    def test_extent_spans_postings_transfers_and_visible_obligation_term_dates(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                self.ws = workspace.init(self.root / profile, profile)
                for name in ("accounting", "financial-chronology"):
                    packages.install(self.ws, ROOT / "packages" / name)
                self.balances([["B1", "2090-05-31", "reserve", "USD", "40", "asset", "Aster", "", ""]])
                self.transactions([
                    ["N1", "4/14/2090", "reserve", "USD", "100", "", "", "", "1960-01-01", "", "income", "Aster", "", "pay"],
                    ["N2", "4/31/2080", "reserve", "USD", "1", "", "", "", "", "", "income", "Aster", "", "invalid-date"],
                ])
                self.take("financial-chronology", "transfers",
                          ["id", "transfer", "item", "component", "party", "date", "kind"],
                          [["T1", "transfer-a", "reserve", "whole", "Birch", "2090-10-12", "retitling"]])
                public_span = {"start": "2090-04-14", "end": "2090-10-12"}
                self.assertEqual(catalog.catalog(self.ws, {})["date_extent"], public_span)
                self.take("financial-chronology", "obligation_terms",
                          ["id", "term", "instrument", "version", "kind", "payor", "payee", "start", "end",
                           "amount", "currency", "frequency", "posture"],
                          [["O1", "equipment-lease", "lease", "1", "rent", "Workshop", "Library", "2089-12-10",
                            "2091-11-03", "12", "USD", "monthly", "agreed"]])
                workspace.set_fence_policy(self.ws.root, "financial", [])
                fence = "privileged" if profile == "court-matter" else "restricted"
                records.set_fences(self.ws, "obligation_terms_rows/O1", [fence], why="private lease")
                self.assertEqual(catalog.catalog(self.ws, {})["date_extent"], {"start": "2089-12-10", "end": "2091-11-03"})
                for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
                    result = catalog.catalog(self.ws, options)
                    self.assertEqual(result["date_extent"], public_span)
                    self.assertGreater(result["coverage"]["withheld"], 0)
                    self.assertNotIn("2091-11-03", json.dumps(result))
                with patch.dict("os.environ", {"COLLATOR_ASSISTANT": "1"}):
                    self.assertEqual(catalog.catalog(self.ws, {})["date_extent"], public_span)

    def test_core_finance_needs_no_domain_package_or_scenario(self):
        self.items([["I1", "camera", "asset", "Camera", "Aster", ""]])
        self.balances([
            ["B1", "2090-05-01", "camera", "USD", "10.00", "asset", "Aster", "", "Observation"],
        ])
        self.classifications([
            ["C1", "class-camera", "camera", "whole", "operating", "reviewed", "Aster", "2090-05-01",
             "", "Reviewer", "checked"],
        ])
        self.positions([["P1", "position-a", "2090-05-02", "proposal", "Aster", "1", "", ""]])
        self.milestones([["M1", "milestone-a", "2090-05-03", "valuation", "Reviewer", "reviewed", ""]])
        result = catalog.catalog(self.ws, {})
        self.assertEqual({row["id"] for row in result["provenance"]["packages"]}, {
            "accounting", "financial-chronology",
        })
        self.assertEqual([row["id"] for row in result["currencies"]], ["USD"])
        self.assertEqual(result["scenarios"], [])
        self.assertEqual(result["coverage"]["candidates"]["scenarios"]["state"], "empty")
        self.assertEqual(result["coverage"]["candidates"]["scenarios"]["withheld"], 0)
        self.assertEqual(result["classifications"][0]["classification_label"], "Operating")
        self.assertEqual(result["positions"][0]["kind_label"], "Proposal")
        self.assertEqual(result["milestones"][0]["kind_label"], "Valuation")
        self.assertTrue(result["value_observations"][0]["item_known"])

    def test_request_validation_and_compatibility(self):
        for request, code in [
            (None, "invalid_request"),
            ({}, None),
            ({"contract": catalog.SCHEMA}, None),
            ({"contract": "other/1"}, "unsupported_contract"),
            ({"boundary": "person"}, "invalid_boundary"),
            ({"for_export": "yes"}, "invalid_request"),
            ({"as_of": "2090-01-01"}, "invalid_request"),
            ({"selected": {"values": []}}, "invalid_request"),
        ]:
            with self.subTest(request=request):
                if code is None:
                    self.assertEqual(catalog.catalog(self.ws, request)["schema"], catalog.SCHEMA)
                else:
                    with self.assertRaises(catalog.CatalogError) as caught:
                        catalog.catalog(self.ws, request)
                    self.assertEqual(caught.exception.code, code)


if __name__ == "__main__":
    unittest.main()
