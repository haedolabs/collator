"""Story labels and visible-row counts over invented ledger rows."""
import tempfile
import unittest
from pathlib import Path

from collator import ROOT, package_tables, packages, records, relations, statement_ledger, store, story_matching, workspace
from _helpers import PROFILES, TempCache


class StoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def test_story_labels_counts_and_export_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / profile
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-04-01,Checking,USD,-5.00,FIRST,Aster\n"
                    "T2,2090-04-02,Checking,USD,-6.00,SECOND,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented stories")
                stories = base / "stories.csv"
                stories.write_text(
                    "story,title,description,label\n"
                    "aster-review,Aster review,Invented review story,case review\n"
                    "other-file,Other file,Invented other story,other\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "stories", stories, table="invented_stories", why="invented stories")
                for rid, label in (("T1", "case review"), ("T2", "case review"), ("T2", "ordinary label")):
                    relations.relate(ws, "labeled", f"invented_ledger/{rid}", label, why="invented story membership")
                before = ws.records_log.read_bytes()
                result = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
                for rid in ("T1", "T2"):
                    row = next(row for row in result["rows"] if row["id"] == f"invented_ledger/{rid}")
                    self.assertEqual(row["stories"], [{"story": "aster-review", "title": "Aster review"}])
                self.assertEqual(result["stories"], [
                    {"story": "aster-review", "title": "Aster review", "description": "Invented review story",
                     "label": "label:case review", "visible_rows": 2},
                    {"story": "other-file", "title": "Other file", "description": "Invented other story",
                     "label": "label:other", "visible_rows": 0},
                ])
                self.assertEqual({rel["type"] for rel in store.relationships_at(ws, "invented_ledger/T2")}, {"labeled"})
                closed = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30", "for_export": True})
                self.assertEqual(closed["rows"], [])
                self.assertEqual(closed["stories"], [])
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                opened = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30", "for_export": True})
                self.assertEqual(opened["stories"], result["stories"])
                self.assertEqual(ws.records_log.read_bytes(), before)

    def test_deduplicated_links_label_prefix_and_duplicate_declaration_rejection(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"dedup-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-04-01,Checking,USD,-5.00,FIRST,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented")
                stories = base / "stories.csv"
                stories.write_text(
                    "story,title,description,label\n"
                    "s1,Story One,First colliding label,case review\n"
                    "s2,Story Two,Second colliding label,Case  Review\n"
                    "s3,Story Three,Prefixed label declaration,label:prefixed\n"
                    "dup,Dup One,First dup ID,alpha\n"
                    "dup,Dup Two,Second dup ID,beta\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "stories", stories, table="invented_stories", why="invented")
                # Two live labeled links on the same row and label must not double-count or duplicate.
                relations.relate(ws, "labeled", "invented_ledger/T1", "case review", why="first link")
                relations.relate(ws, "labeled", "invented_ledger/T1", "case review", why="second link")
                relations.relate(ws, "labeled", "invented_ledger/T1", "label:prefixed", why="first prefixed link")
                relations.relate(ws, "labeled", "invented_ledger/T1", "label:prefixed", why="second prefixed link")

                decl = story_matching.declarations(ws)
                self.assertEqual(set(decl["stories"]), {"label:prefixed"})
                problem_codes = {problem["code"] for problem in decl["problems"]}
                self.assertIn("duplicate_story_label", problem_codes)
                self.assertIn("duplicate_story_id", problem_codes)

                result = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
                self.assertEqual({problem["code"] for problem in result["story_problems"]}, problem_codes)
                row = result["rows"][0]
                self.assertEqual(row["stories"], [{"story": "s3", "title": "Story Three"}])
                self.assertEqual(result["stories"], [{
                    "story": "s3", "title": "Story Three", "description": "Prefixed label declaration",
                    "label": "label:prefixed", "visible_rows": 1,
                }])


    def test_story_validation_problems_do_not_leak_fenced_identifiers(self):
        base = self.base / "story-problem-fences"
        base.mkdir()
        ws = workspace.init(base / "workspace", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
        ledger = base / "ledger.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-04-01,Checking,USD,-5.00,PUBLIC,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented")
        stories = base / "stories.csv"
        stories.write_text(
            "story,title,description,label\n"
            "FENCED-STORY-ID,,PRIVATE-LABEL-CANARY,PRIVATE-LABEL-CANARY\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "statement-ledger", "stories", stories, table="invented_stories", why="invented")
        records.set_fences(ws, "invented_stories/1", ["restricted"], why="fence invalid story declaration")
        person = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
        self.assertEqual([problem["code"] for problem in person["story_problems"]], ["invalid_story"])
        self.assertIn("FENCED-STORY-ID", repr(person["story_problems"]))
        exported = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30", "for_export": True})
        self.assertEqual(exported["story_problems"], [])
        self.assertNotIn("FENCED-STORY-ID", repr(exported))
        self.assertNotIn("PRIVATE-LABEL-CANARY", repr(exported))
        self.assertGreaterEqual(exported["coverage"]["withheld"], 1)


if __name__ == "__main__":
    unittest.main()
