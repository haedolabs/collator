"""Taxonomy-backed assignments, rule runs, custom fields, and category candidates."""
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from collator import (
    ROOT, CollatorError, candidate_categories, candidate_labels, category_rules, cli, linkrules, owned,
    package_tables, packages, records, sources, statement_ledger, workspace,
)
from _helpers import PROFILES, TempCache


PERSON = {key: value for key, value in os.environ.items()
          if key not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}


class Fixture:
    def __init__(self, base, profile):
        self.ws = workspace.init(base / "workspace", profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.base = base
        self.import_rows(
            "accounting", "transactions", "transactions.csv", "invented_ledger", [
                "id,date,account,currency,amount,description,kind,owner",
                "T1,2090-03-01,Checking,USD,-12.50,GROCERIES,expense,Aster",
                "T2,2090-03-02,Checking,USD,-100.00,RENT,expense,Aster",
            ],
        )
        self.import_rows(
            "statement-ledger", "category_taxonomy", "taxonomy.csv", "invented_taxonomy", [
                "main,sub", "Food,", "Food,Groceries", "Food,Meals", "Housing,",
            ],
        )
        self.import_rows(
            "statement-ledger", "category_assignments", "assignments.csv", "invented_assignments", [
                "id,row,slot,main,sub,basis,run,reviewer",
                "P1,T1,default,Housing,,person,,Aster",
                "C1,T1,default,Food,Groceries,candidate,,Aster",
                "R1,T1,default,Housing,,rule,invented-rule,",
                "P2,T1,prompt,Food,Meals,person,,Aster",
                "I1,T1,category_1,Housing,,rule,,",
                "C2,T2,default,Food,Groceries,candidate,,Aster",
                "X1,T2,category_2,Food,Groceries,rule,rule-one,",
                "X2,T2,category_2,Housing,,rule,rule-two,",
                "M1,T1,category_3,Food,Housing,rule,rule-three,",
            ],
        )
        self.import_rows(
            "statement-ledger", "custom_field_definitions", "definitions.csv", "invented_definitions", [
                "slot,label", "1,First review slot", "2,Second review slot", "9,Ninth review slot",
            ],
        )
        self.import_rows(
            "statement-ledger", "custom_field_values", "allowed.csv", "invented_allowed", [
                "slot,value", "1,alpha", "1,beta",
            ],
        )
        self.import_rows(
            "statement-ledger", "custom_values", "custom.csv", "invented_custom", [
                "id,row,slot,value,basis,run,reviewer",
                "V1,T1,1,alpha,person,,Aster",
                "V2,T1,1,beta,candidate,,Aster",
                "V3,T1,2,freeform,person,,Aster",
                "V4,T1,3,alpha,rule,rule-one,",
                "V5,T1,4,gamma,candidate,,",
                "V6,T2,1,alpha,person,,Aster",
                "V7,T2,1,beta,person,,Aster",
                "V8,T1,1,notallowed,person,,Aster",
                "V9,T1,1,beta,person,,Aster",
            ],
        )
        owned.own(self.ws, "invented_assignments", why="review invented assignments")
        owned.own(self.ws, "invented_custom", why="review invented custom values")
        category_rules.protect(self.ws, "invented_assignments", "protect invented assignments")
        category_rules.protect(self.ws, "invented_custom", "protect invented custom values")

    def import_rows(self, package, dataset, name, table, lines):
        if dataset in ("category_assignments", "custom_values"):
            lines = [line.replace(",T1,", ",invented_ledger/T1,").replace(",T2,", ",invented_ledger/T2,")
                     for line in lines]
        path = self.base / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        package_tables.import_table(self.ws, package, dataset, path, table=table, why="invented category fixture")

    @staticmethod
    def row(result, identifier):
        return next(row for row in result["rows"] if row["id"] == "invented_ledger/" + identifier)

    @staticmethod
    def request(**changes):
        request = {"since": "2090-03-01", "until": "2090-03-31"}
        request.update(changes)
        return request

    def candidate_request(self):
        return {"items": [{
            "item": "invented_ledger/T1", "description": "GROCERIES",
            "provenance": [{"source": self.open_source, "origin": self.open_source + "#l1"}],
        }]}


class CategoryRuleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def fixture(self, profile):
        base = self.base / self._testMethodName / profile
        base.mkdir(parents=True)
        fx = Fixture(base, profile)
        source = base / "open.txt"
        source.write_text("Invented open description\n", encoding="utf-8")
        fx.open_source = sources.add_paths(fx.ws, [source]).added[0]["id"]
        return fx

    def test_precedence_conflicts_custom_fields_and_export_boundaries(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                before = fx.ws.records_log.read_bytes()
                result = statement_ledger.ledger(fx.ws, fx.request())
                first = Fixture.row(result, "T1")
                self.assertEqual(first["categories"]["default"], {"main": "Housing", "sub": None, "basis": "person"})
                self.assertEqual(first["categories"]["prompt"], {"main": "Food", "sub": "Meals", "basis": "person"})
                self.assertIsNone(first["categories"]["category_1"])
                second = Fixture.row(result, "T2")
                self.assertEqual(second["categories"]["default"], {"main": "Food", "sub": "Groceries", "basis": "candidate"})
                self.assertIsNone(second["categories"]["category_2"])
                self.assertIsNone(first["categories"]["category_3"])
                self.assertEqual(first["custom"]["1"], None)
                self.assertEqual(first["custom"]["2"], {"value": "freeform", "basis": "person"})
                self.assertEqual(first["custom"]["3"], {"value": "alpha", "basis": "rule"})
                self.assertIsNone(first["custom"]["4"])
                self.assertIsNone(second["custom"]["1"])
                self.assertEqual(result["custom_fields"], {
                    "1": "First review slot", "2": "Second review slot", "9": "Ninth review slot",
                })
                self.assertEqual({problem["code"] for problem in result["category_problems"]}, {
                    "invalid_category_assignment", "invalid_custom_value", "missing_rule_run",
                    "missing_reviewer", "assignment_conflict",
                })
                closed = statement_ledger.ledger(fx.ws, fx.request(for_export=True))
                self.assertTrue(all(value is None for row in closed["rows"] for value in row["categories"].values()))
                self.assertTrue(all(value is None for row in closed["rows"] for value in row["custom"].values()))
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                opened = statement_ledger.ledger(fx.ws, fx.request(for_export=True))
                self.assertEqual(Fixture.row(opened, "T1")["categories"], first["categories"])
                self.assertEqual(Fixture.row(opened, "T1")["custom"], first["custom"])
                self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_rule_runs_add_withdraw_and_never_outrank_reviewed_values(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                rules = [
                    {"rule": "food-rule", "slot": "category_3", "main": "Food", "sub": "Groceries",
                     "conditions": {"text": {"column": "description", "pattern": "GROCERIES"}}},
                    {"rule": "housing-rule", "slot": "category_3", "main": "Housing", "sub": None,
                     "conditions": {"account": "Checking", "amount_min": "-100.00", "amount_max": "-1.00",
                                      "kind": "expense", "text": {"column": "description", "pattern": "RENT"}}},
                ]
                category_rules.set_rules(fx.ws, rules, "invented category rules")
                first = category_rules.run(fx.ws, "run invented category rules")
                self.assertEqual((first["added"], first["withdrawn"]), (2, 5))
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(Fixture.row(result, "T1")["categories"]["category_3"],
                                 {"main": "Food", "sub": "Groceries", "basis": "rule"})
                self.assertEqual(Fixture.row(result, "T2")["categories"]["category_3"],
                                 {"main": "Housing", "sub": None, "basis": "rule"})
                self.assertEqual(Fixture.row(result, "T1")["categories"]["default"]["basis"], "person")
                self.assertEqual(Fixture.row(result, "T2")["categories"]["default"]["basis"], "candidate")
                second = category_rules.run(fx.ws, "repeat invented category rules")
                self.assertEqual((second["added"], second["withdrawn"]), (0, 0))
                category_rules.set_rules(fx.ws, [rules[0]], "keep only invented food rule")
                third = category_rules.run(fx.ws, "withdraw invented housing rule")
                self.assertEqual((third["added"], third["withdrawn"]), (0, 1))
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertIsNone(Fixture.row(result, "T2")["categories"]["category_3"])

    def test_table_rules_and_pair_checks_reject_bad_values(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with self.assertRaises(owned.Refused):
                    owned.write(fx.ws, "invented_assignments", "add", "BAD1", {
                        "id": "BAD1", "row": "T1", "slot": "default", "main": "Unknown",
                        "sub": "", "basis": "person", "run": "", "reviewer": "Aster",
                    }, why="invalid invented category")
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertTrue(any(problem["code"] == "invalid_category_assignment" for problem in result["category_problems"]))

    def test_category_candidates_stay_unreviewed_and_never_cross_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                calls = []

                def transport(url, payload):
                    calls.append(payload)
                    return {"choices": [{"message": {"content": json.dumps({
                        "categories": [{"item": "invented_ledger/T1", "main": "Food", "sub": "Groceries"}],
                    })}}]}

                workspace.set_fence_policy(fx.ws.root, "financial", ["ai"])
                before = (fx.ws.root / "records/log.jsonl").read_bytes()
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    response = candidate_categories.propose(fx.ws, fx.candidate_request(), model="invented-model", transport=transport)
                self.assertEqual(response["candidate_kind"], "transaction_category")
                self.assertEqual(response["candidates"][0]["status"], "not_reviewed")
                self.assertFalse(response["applied"])
                self.assertFalse(response["persisted"])
                shown = json.loads(calls[0]["messages"][-1]["content"])["taxonomy"]
                self.assertEqual([row["sub"] for row in shown if row["main"] == "Food"], [None, "Groceries", "Meals"])
                self.assertEqual((fx.ws.root / "records/log.jsonl").read_bytes(), before)

                def outside(url, payload):
                    return {"choices": [{"message": {"content": json.dumps({
                        "categories": [{"item": "invented_ledger/T1", "main": "Unknown", "sub": None}],
                    })}}]}

                with self.assertRaisesRegex(Exception, "outside the declared taxonomy"):
                    candidate_categories.propose(fx.ws, fx.candidate_request(), model="invented-model", transport=outside)
                label = "privileged" if profile == "court-matter" else "restricted"
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    code = cli.main(["fence", fx.open_source, "--add", label, "--why", "close invented candidate source",
                                     "-w", str(fx.ws.root)])
                    self.assertEqual(code, 0)
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_categories.propose(fx.ws, fx.candidate_request(), model="invented-model", transport=transport)

    def test_category_cli_json_and_summary(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                workspace.set_fence_policy(fx.ws.root, "financial", ["ai"])
                for as_json in (False, True):
                    output = __import__("io").StringIO()
                    with mock.patch.dict(os.environ, PERSON, clear=True), \
                            mock.patch("collator.suggest._http", side_effect=lambda url, payload, **kwargs: {
                                "choices": [{"message": {"content": json.dumps({
                                    "categories": [{"item": "invented_ledger/T1", "main": "Food", "sub": "Groceries"}],
                                })}}]
                            }), contextlib.redirect_stdout(output):
                        code = cli.main(["candidate", "categories", json.dumps(fx.candidate_request()), *(
                            ["--json"] if as_json else []
                        ), "--model", "invented-model", "-w", str(fx.ws.root)])
                    self.assertEqual(code, 0)
                    if as_json:
                        self.assertEqual(json.loads(output.getvalue())["candidate_kind"], "transaction_category")
                    else:
                        self.assertIn("Not reviewed", output.getvalue())

    def test_rule_reenable_linkrules_isolation_and_foreign_table_safety(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                rule = {
                    "rule": "food-rule", "slot": "category_3", "main": "Food", "sub": "Groceries",
                    "conditions": {"text": {"column": "description", "pattern": "GROCERIES"}},
                }
                # Bind a second non-owned imported assignments table containing a basis=rule row EXT1.
                foreign = fx.base / "foreign_assignments.csv"
                foreign.write_text(
                    "id,row,slot,main,sub,basis,run,reviewer\n"
                    "EXT1,invented_ledger/T2,category_1,Housing,,rule,foreign-run,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "statement-ledger", "category_assignments", foreign,
                    table="foreign_assignments", why="invented foreign assignments",
                )
                # Also add a colliding person row EXT1 in the owned table to prove foreign retirements never touch it.
                owned.write(fx.ws, "invented_assignments", "add", "EXT1", {
                    "id": "EXT1", "row": "invented_ledger/T2", "slot": "prompt", "main": "Housing",
                    "sub": "", "basis": "person", "run": "", "reviewer": "Aster",
                }, why="invented person row with colliding key")

                # Enable -> retire -> re-enable -> repeat -> retire -> re-enable must never crash.
                category_rules.set_rules(fx.ws, [rule], "enable food rule")
                first = category_rules.run(fx.ws, "first run")
                self.assertEqual(first["added"], 1)
                self.assertEqual(first["assignments"], 1)

                # linkrules.run() must work workspace-wide alongside active category rules.
                counts = linkrules.run(fx.ws, why="run all link rules")
                self.assertIn("contacts", counts)

                category_rules.set_rules(fx.ws, [], "retire food rule")
                retired = category_rules.run(fx.ws, "retire run")
                self.assertEqual((retired["added"], retired["withdrawn"]), (0, 1))

                category_rules.set_rules(fx.ws, [rule], "re-enable food rule")
                reenabled = category_rules.run(fx.ws, "re-enable run")
                self.assertEqual((reenabled["added"], reenabled["withdrawn"], reenabled["assignments"]), (1, 0, 1))

                repeat = category_rules.run(fx.ws, "repeat after re-enable")
                self.assertEqual((repeat["added"], repeat["withdrawn"], repeat["assignments"]), (0, 0, 1))

                # Owned colliding person row EXT1 and foreign table row EXT1 both survived intact.
                ledger = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(Fixture.row(ledger, "T1")["categories"]["category_3"],
                                 {"main": "Food", "sub": "Groceries", "basis": "rule"})
                self.assertEqual(Fixture.row(ledger, "T2")["categories"]["prompt"],
                                 {"main": "Housing", "sub": None, "basis": "person"})
                self.assertEqual(Fixture.row(ledger, "T2")["categories"]["category_1"],
                                 {"main": "Housing", "sub": None, "basis": "rule"})

    def test_withheld_assignments_and_custom_vocabularies_fail_closed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"withheld-cat-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                strict = "privileged" if profile == "court-matter" else "restricted"
                txns = base / "txns.csv"
                txns.write_text(
                    "id,date,account,currency,amount,description,kind,owner\n"
                    "T1,2090-03-01,Checking,USD,-12.50,GROCERIES,expense,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", txns, table="txns", why="invented")
                tax = base / "tax.csv"
                tax.write_text("main,sub\nFood,Groceries\nHousing,\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "category_taxonomy", tax, table="tax", why="invented")
                asgn = base / "asgn.csv"
                asgn.write_text(
                    "id,row,slot,main,sub,basis,run,reviewer\n"
                    "P1,txns/T1,default,Housing,,person,,Aster\n"
                    "R1,txns/T1,default,Food,Groceries,rule,food-rule,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "category_assignments", asgn, table="asgn", why="invented")
                records.set_fences(ws, "asgn/P1", [strict], why="fence reviewed person assignment")
                allowed = base / "allowed.csv"
                allowed.write_text("id,slot,value\nA1,1,alpha\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "custom_field_values", allowed, table="allowed", why="invented")
                records.set_fences(ws, "allowed/A1", [strict], why="fence controlled vocabulary")
                custom = base / "custom.csv"
                custom.write_text(
                    "id,row,slot,value,basis,run,reviewer\n"
                    "V1,txns/T1,1,FORBIDDEN,person,,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "custom_values", custom, table="custom", why="invented")
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])

                person = statement_ledger.ledger(ws, {"since": "2090-03-01", "until": "2090-03-31"})
                self.assertEqual(person["rows"][0]["categories"]["default"],
                                 {"main": "Housing", "sub": None, "basis": "person"})
                self.assertIsNone(person["rows"][0]["custom"]["1"])

                exported = statement_ledger.ledger(ws, {"since": "2090-03-01", "until": "2090-03-31", "for_export": True})
                self.assertIsNone(exported["rows"][0]["categories"]["default"])
                self.assertIsNone(exported["rows"][0]["custom"]["1"])
                self.assertGreaterEqual(exported["coverage"]["withheld"], 1)

    def test_protect_respects_mapped_headers_constants_and_main_only_taxonomy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"mapped-protect-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                tax = base / "tax.csv"
                tax.write_text("main,sub\nFood,\nHousing,\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "category_taxonomy", tax, table="tax", why="invented")
                asgn = base / "asgn.csv"
                asgn.write_text(
                    "id,row,CatSlot,CatMain,CatSub,SourceBasis,run,reviewer\n"
                    "P1,txns/T1,default,Food,,person,,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    ws, "statement-ledger", "category_assignments", asgn, table="asgn",
                    mapping={"slot": "CatSlot", "main": "CatMain", "sub": "CatSub", "basis": "SourceBasis"},
                    why="invented aliased assignments",
                )
                owned.own(ws, "asgn", why="own aliased assignments")
                category_rules.protect(ws, "asgn", "protect aliased main-only table")

                # Invalid main rejected on physical CatMain column.
                with self.assertRaises(owned.Refused):
                    owned.write(ws, "asgn", "add", "BAD_MAIN", {
                        "id": "BAD_MAIN", "row": "txns/T1", "CatSlot": "default", "CatMain": "Unknown",
                        "CatSub": "", "SourceBasis": "person", "run": "", "reviewer": "Aster",
                    }, why="bad main")
                # Non-empty sub forbidden on main-only taxonomy.
                with self.assertRaises(owned.Refused):
                    owned.write(ws, "asgn", "add", "BAD_SUB", {
                        "id": "BAD_SUB", "row": "txns/T1", "CatSlot": "default", "CatMain": "Food",
                        "CatSub": "UnexpectedSub", "SourceBasis": "person", "run": "", "reviewer": "Aster",
                    }, why="unexpected sub")
                # Empty sub with valid main succeeds.
                owned.write(ws, "asgn", "add", "OK1", {
                    "id": "OK1", "row": "txns/T1", "CatSlot": "prompt", "CatMain": "Housing",
                    "CatSub": "", "SourceBasis": "person", "run": "", "reviewer": "Aster",
                }, why="valid main-only row")

                # Constant-supplied basis column is skipped cleanly by protect().
                const_asgn = base / "const_asgn.csv"
                const_asgn.write_text(
                    "id,row,CatSlot,CatMain,CatSub,reviewer\n"
                    "P1,txns/T1,default,Food,,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    ws, "statement-ledger", "category_assignments", const_asgn, table="const_asgn",
                    mapping={"slot": "CatSlot", "main": "CatMain", "sub": "CatSub"},
                    constants={"basis": "person"}, why="invented constant basis",
                )
                owned.own(ws, "const_asgn", why="own constant table")
                category_rules.protect(ws, "const_asgn", "protect constant-basis table")

    def test_candidate_categories_unifies_missing_and_fenced_refusals(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                strict = "privileged" if profile == "court-matter" else "restricted"
                workspace.set_fence_policy(fx.ws.root, "financial", ["ai"])
                fenced_file = fx.base / "fenced-note.txt"
                fenced_file.write_text("SECRET-CANARY-NOTE\n", encoding="utf-8")
                fenced_src = sources.add_paths(fx.ws, [fenced_file], fences=[strict]).added[0]["id"]
                records.set_fences(fx.ws, "invented_ledger/T2", [strict], why="fence T2 row")
                rtype, fields = (("event", {"date": "2090-03-03", "what": "SECRET-RECORD"})
                                 if profile == "court-matter"
                                 else ("statement", {"said": "SECRET-RECORD", "recorded_on": "2090-03-03"}))
                fenced_rec = records.create(fx.ws, rtype, fields, [], fences=[strict], why="fenced record")

                def refuse_transport(*args):
                    raise AssertionError("refused candidate request reached model")

                pairs = [
                    # Missing source vs fenced source.
                    (
                        {"items": [{"item": "opaque-1", "description": "DESC",
                                    "provenance": [{"source": "src-000000000000"}]}]},
                        {"items": [{"item": "opaque-1", "description": "DESC",
                                    "provenance": [{"source": fenced_src}]}]},
                    ),
                    # Missing table vs fenced/unproved table.
                    (
                        {"items": [{"item": "opaque-2", "description": "DESC",
                                    "provenance": [{"table": "no_such_table", "source": fx.open_source}]}]},
                        {"items": [{"item": "opaque-2", "description": "DESC",
                                    "provenance": [{"table": "invented_ledger", "source": fx.open_source}]}]},
                    ),
                    # Missing table/row vs fenced table/row.
                    (
                        {"items": [{"item": "invented_ledger/MISSING", "description": "DESC",
                                    "provenance": [{"source": fx.open_source}]}]},
                        {"items": [{"item": "invented_ledger/T2", "description": "DESC",
                                    "provenance": [{"source": fx.open_source}]}]},
                    ),
                    # Missing record vs fenced record.
                    (
                        {"items": [{"item": "rec-9999", "description": "DESC",
                                    "provenance": [{"source": fx.open_source}]}]},
                        {"items": [{"item": fenced_rec["id"], "description": "DESC",
                                    "provenance": [{"source": fx.open_source}]}]},
                    ),
                    # Missing package vs fenced package (after tightening financial to local+ai).
                ]
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    for missing_req, fenced_req in pairs:
                        with self.assertRaises(CollatorError) as m_ctx:
                            candidate_categories.propose(fx.ws, missing_req, model="invented", transport=refuse_transport)
                        with self.assertRaises(CollatorError) as f_ctx:
                            candidate_categories.propose(fx.ws, fenced_req, model="invented", transport=refuse_transport)
                        self.assertEqual(str(m_ctx.exception), str(f_ctx.exception))
                        self.assertEqual(str(m_ctx.exception), candidate_labels.FENCED_ERROR)

                    # Stale workspace handle must still enforce tightened fence policy and unify missing package.
                    stale_ws = workspace.open_workspace(fx.ws.root)
                    workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                    pkg_missing = {"items": [{"item": "opaque-3", "description": "DESC",
                                              "provenance": [{"package": "no-such-pkg", "source": fx.open_source}]}]}
                    pkg_fenced = {"items": [{"item": "opaque-3", "description": "DESC",
                                             "provenance": [{"package": "accounting", "source": fx.open_source}]}]}
                    with self.assertRaises(CollatorError) as pm_ctx:
                        candidate_categories.propose(stale_ws, pkg_missing, model="invented", transport=refuse_transport)
                    with self.assertRaises(CollatorError) as pf_ctx:
                        candidate_categories.propose(stale_ws, pkg_fenced, model="invented", transport=refuse_transport)
                    self.assertEqual(str(pm_ctx.exception), str(pf_ctx.exception))
                    self.assertEqual(str(pm_ctx.exception), candidate_labels.FENCED_ERROR)

    def test_category_rules_run_refuses_assistant_mode_and_withheld_rows(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                rule = {
                    "rule": "food-rule", "slot": "category_3", "main": "Food", "sub": "Groceries",
                    "conditions": {"text": {"column": "description", "pattern": "GROCERIES"}},
                }
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    category_rules.set_rules(fx.ws, [rule], "enable invented food rule")
                    first = category_rules.run(fx.ws, "person run")
                    self.assertEqual(first["assignments"], 1)
                    log_before = fx.ws.records_log.read_bytes()

                # Assistant mode must refuse category_rules.run() and never wipe rule assignments.
                with mock.patch.dict(os.environ, {**PERSON, "COLLATOR_ASSISTANT": "1"}, clear=True):
                    with self.assertRaisesRegex(category_rules.CategoryError, "Only the person"):
                        category_rules.run(fx.ws, "assistant attempt")
                self.assertEqual(fx.ws.records_log.read_bytes(), log_before)

                # Even with financial opened to AI, assistant mode is still refused.
                workspace.set_fence_policy(fx.ws.root, "financial", ["export"])
                ws_open = workspace.open_workspace(fx.ws.root)
                with mock.patch.dict(os.environ, {**PERSON, "COLLATOR_ASSISTANT": "1"}, clear=True):
                    with self.assertRaisesRegex(category_rules.CategoryError, "Only the person"):
                        category_rules.run(ws_open, "assistant attempt with open fence")
                self.assertEqual(ws_open.records_log.read_bytes(), log_before)

                # In person mode, withheld transactions must fail closed before computing retirements.
                with mock.patch.dict(os.environ, PERSON, clear=True), \
                        mock.patch.object(
                            category_rules.package_reports, "query",
                            return_value={"rows": [], "coverage": {"withheld": 1}},
                        ):
                    with self.assertRaisesRegex(category_rules.CategoryError, "withheld"):
                        category_rules.run(ws_open, "withheld transactions attempt")
                self.assertEqual(ws_open.records_log.read_bytes(), log_before)

                # Existing rule assignment survived intact.
                ledger = statement_ledger.ledger(ws_open, fx.request())
                self.assertEqual(Fixture.row(ledger, "T1")["categories"]["category_3"],
                                 {"main": "Food", "sub": "Groceries", "basis": "rule"})


if __name__ == "__main__":
    unittest.main()
