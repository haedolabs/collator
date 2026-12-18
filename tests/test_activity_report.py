"""Activity sections arranged from the invented statement-ledger fixture."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import (
    ROOT, activity_report, cli, item_matching, leads, package_tables, packages, sources, statement_ledger,
    transfer_matching, workspace,
)
from test_daily_balances import Fixture as BalanceFixture
from test_transfer_matching import Fixture
from _helpers import PROFILES, TempCache


class ActivityReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cache = TempCache().__enter__()
        cls.fixtures = {profile: Fixture(Path(cls.tmp.name) / profile, profile) for profile in PROFILES}
        for fx in cls.fixtures.values():
            leads.propose(fx.ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])

    @classmethod
    def tearDownClass(cls):
        cls.cache.__exit__()
        cls.tmp.cleanup()

    def test_sections_evidence_and_cli(self):
        for profile, fx in self.fixtures.items():
            with self.subTest(profile=profile):
                before = fx.ws.records_log.read_bytes()
                result = activity_report.report(fx.ws, fx.request())
                self.assertEqual(result["schema"], "factualfilings.activity-report/0.1")
                sections = {section["id"]: section["rows"] for section in result["sections"]}
                self.assertEqual(list(sections), [
                    "accounts", "activity_summary", "statements_summary", "statements_detail",
                    "transfers", "date_gaps", "files", "stories",
                ])
                self.assertEqual(sections["accounts"], [])
                self.assertEqual(sections["activity_summary"], [])
                self.assertEqual(sections["statements_summary"], [])
                self.assertEqual(len(sections["statements_detail"]), 14)
                self.assertTrue(sections["transfers"])
                self.assertEqual(sections["date_gaps"], [])
                self.assertEqual(len(sections["files"]), 1)
                self.assertEqual(sections["stories"], [])
                evidence_ids = {entry["id"] for entry in result["evidence"]}
                self.assertTrue(evidence_ids)
                for rows in sections.values():
                    for row in rows:
                        self.assertTrue(set(row["evidence"]) <= evidence_ids)
                        self.assertTrue(row["id"])
                self.assertEqual(result, activity_report.report(fx.ws, fx.request()))
                self.assertEqual(fx.ws.records_log.read_bytes(), before)

                for as_json in (False, True):
                    output, errors = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                        code = cli.main(["activity-report", json.dumps(fx.request()), *(
                            ["--json"] if as_json else []
                        ), "-w", str(fx.ws.root)])
                    self.assertEqual((code, errors.getvalue()), (0, ""))
                    if as_json:
                        self.assertEqual(json.loads(output.getvalue())["schema"], activity_report.SCHEMA)
                    else:
                        self.assertIn("Activity report: 8 sections;", output.getvalue())
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = cli.main(["activity-report", "{bad", "-w", str(fx.ws.root)])
                self.assertEqual(code, 2)

    def test_activity_export_boundary_closed_and_open(self):
        for profile, fx in self.fixtures.items():
            with self.subTest(profile=profile):
                closed = activity_report.report(fx.ws, {**fx.request(), "for_export": True})
                detail = next(section for section in closed["sections"] if section["id"] == "statements_detail")
                self.assertEqual(detail["rows"], [])
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                opened = activity_report.report(fx.ws, {**fx.request(), "for_export": True})
                detail = next(section for section in opened["sections"] if section["id"] == "statements_detail")
                self.assertEqual(len(detail["rows"]), 14)

    def test_reverse_lists_coverage_and_monthly_member_evidence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                fx = BalanceFixture(base, profile, unmatched_may=True)
                invalid = base / "invalid.csv"
                invalid.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "B1,2090-04-13,Checking,USD,broken,INVALID A,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "accounting", "transactions", invalid, table="invalid_ledger", why="invented invalid transaction",
                )
                items = base / "unlinked.csv"
                items.write_text(
                    "id,item,type,number,date,amount,currency,account_number,source_place,status\n"
                    "I1,unlinked-check,check,19,2090-05-13,8.00,USD,x1234,,reviewed\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "statement-ledger", "items", items, table="invented_items", why="invented unlinked item",
                )
                request = fx.request()
                ledger = statement_ledger.ledger(fx.ws, request)
                with patch.object(statement_ledger, "ledger", wraps=statement_ledger.ledger) as read_ledger:
                    result = activity_report.report(fx.ws, request)
                read_ledger.assert_called_once()
                self.assertEqual(result["coverage"], ledger["coverage"])
                self.assertEqual(len(result["unaccounted_originals"]), 1)
                missing = result["unaccounted_originals"][0]
                self.assertEqual((missing["date"], missing["value"]), ("2090-05-15", "-5.00"))
                evidence = {row["id"]: row["place"] for row in result["evidence"]}
                self.assertEqual([evidence[key] for key in missing["evidence"]], [missing["place"]])
                self.assertEqual([row["item"] for row in result["unlinked_items"]], ["unlinked-check"])
                self.assertEqual(result["unlinked_items"][0]["evidence"], [])
                sections = {section["id"]: section["rows"] for section in result["sections"]}
                april = next(row for row in sections["activity_summary"] if row["cells"]["month"] == "2090-04")
                self.assertEqual(april["cells"]["state"], "ledger_only")
                self.assertEqual({row["id"] for row in april["cells"]["rows"]}, {"invented_ledger/A1", "invented_ledger/A2"})
                self.assertEqual({evidence[key] for key in april["evidence"]},
                                 {row["origin"] for row in april["cells"]["rows"]})
                detail = {row["cells"]["id"]: row["cells"] for row in sections["statements_detail"]}
                self.assertIn("invalid_ledger/B1", detail)
                self.assertEqual(detail["invented_ledger/A1"]["match"], "matched")
                self.assertNotIn(detail["invented_ledger/A1"]["place"], {evidence[key] for key in april["evidence"]})
                self.assertTrue(all(key in evidence for rows in sections.values() for row in rows for key in row["evidence"]))

                closed = activity_report.report(fx.ws, {**request, "for_export": True})
                self.assertGreater(closed["coverage"]["withheld"], 0)
                self.assertEqual(closed["unlinked_items"], [])
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                scoped = activity_report.report(fx.ws, fx.request(until="2090-07-31", for_export=True))
                sections = {section["id"]: section["rows"] for section in scoped["sections"]}
                self.assertTrue(sections["date_gaps"])
                self.assertEqual({row["cells"]["account"] for row in sections["date_gaps"]}, {"Checking"})
                self.assertNotIn(fx.sources["july"], repr(scoped))
                self.assertEqual(scoped["unlinked_items"], [])

    def test_ledger_problems_reach_activity_report(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                fx = BalanceFixture(Path(tmp), profile)
                request = fx.request()
                ledger = statement_ledger.ledger(fx.ws, request)
                ledger["problems"] = [{"code": "invented-sign-conflict"}]
                ledger["story_problems"] = [{"code": "invented-story-problem"}]
                with patch.object(statement_ledger, "ledger", return_value=ledger):
                    result = activity_report.report(fx.ws, request)
                self.assertEqual(result["problems"], [{"code": "invented-sign-conflict"}])
                self.assertEqual(result["story_problems"], [{"code": "invented-story-problem"}])

    def test_cashflow_issues_csv_file_names_and_item_proof_provenance(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                fx = BalanceFixture(base, profile)
                # Add invalid-date and misfit rows to verify that activity_report surfaces them.
                bad = base / "bad-issues.csv"
                bad.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "BADDATE,not-a-date,Checking,USD,99.00,BAD DATE,Aster\n"
                    "MISFIT1,2090-04-14,Checking,USD,50.00,MISFIT,Aster,EXTRA_COL\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "accounting", "transactions", bad, table="bad_ledger", why="invented issues",
                )
                # Add a visible check proof source and a reviewed check item.
                proof_path = base / "check-proof.txt"
                proof_path.write_text("Invented check 101 for 20.00\n", encoding="utf-8")
                proof_sid = sources.add_paths(fx.ws, [proof_path]).added[0]["id"]
                items_csv = base / "items.csv"
                items_csv.write_text(
                    "id,item,type,number,date,amount,currency,account_number,source_place,status\n"
                    f"I1,chk-101,check,101,2090-04-11,20.00,USD,x1234,{proof_sid}#l1,reviewed\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "statement-ledger", "items", items_csv, table="invented_items", why="invented check item",
                )
                result = activity_report.report(fx.ws, fx.request("2090-04-01", "2090-06-30", "Checking"))

                # issues and cashflow_coverage surfaced.
                issue_ids = {issue["id"] for issue in result["issues"]}
                self.assertIn("bad_ledger/BADDATE", issue_ids)
                self.assertIn("bad_ledger/MISFIT1", issue_ids)
                self.assertEqual(result["cashflow_coverage"]["issues"], len(result["issues"]))

                # activity_summary CSV origins carry file_name (never None), and item proof hash is in files/provenance.
                evidence_by_id = {entry["id"]: entry for entry in result["evidence"]}
                sections = {section["id"]: section["rows"] for section in result["sections"]}
                for row in sections["activity_summary"]:
                    self.assertTrue(row["evidence"])
                    for eid in row["evidence"]:
                        self.assertIsNotNone(evidence_by_id[eid]["file_name"])
                for issue in result["issues"]:
                    for eid in issue["evidence"]:
                        self.assertEqual(evidence_by_id[eid]["file_name"], "bad-issues.csv")
                provenance_sources = {entry["id"]: entry["sha256"] for entry in result["provenance"]["sources"]}
                files_section_ids = {row["cells"]["id"] for row in sections["files"]}
                self.assertIn(proof_sid, provenance_sources)
                self.assertIn(proof_sid, files_section_ids)
                for entry in result["evidence"]:
                    self.assertIn(entry["source"], provenance_sources)

                # _add_evidence backfills previously-None file_name and page.
                reg = {}
                place = f"{proof_sid}#l1"
                first_id = activity_report._add_evidence(reg, place)
                self.assertIsNone(next(iter(reg.values()))["file_name"])
                second_id = activity_report._add_evidence(reg, place, "check-proof.txt", 3)
                self.assertEqual(first_id, second_id)
                self.assertEqual(next(iter(reg.values()))["file_name"], "check-proof.txt")
                self.assertEqual(next(iter(reg.values()))["page"], 3)


if __name__ == "__main__":
    unittest.main()
