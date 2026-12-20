import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from collator import leads as L
from collator import mcp
from collator import needs as NE
from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache
from test_brief import NOTE


class NeedsTests(unittest.TestCase):
    """One list of what needs a person, made from the checks Collator already runs. Under both profiles."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        os.environ.pop("CLAUDECODE", None)
        self.cache.__exit__()
        self.tmp.cleanup()

    def fresh(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        d = self.base / f"in-{profile}"
        d.mkdir()
        (d / "letter.txt").write_text("Made-up letter.\nOn February 14, 2026 the blue car was sold for $4,100.\n", encoding="utf-8")
        (d / "archive.zip").write_bytes(b"PK\x03\x04not really a zip")
        S.add_paths(ws, [d / "letter.txt", d / "archive.zip"])
        (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
        (d / "ledger.csv").write_text(
            "id,what,date,amount,source\n"
            "L1,The blue car was sold by Robin Vale,2026-02-14,4100,letter.txt\n"
            "L2,Made-up rent paid,2026-03-01,1850,statements/march.pdf\n"
            "L3,Made-up rent paid again,2026-04-01,1850,statements/march.pdf\n", encoding="utf-8")
        TB.add_table(ws, d / "people.csv", why="made up")
        TB.add_table(ws, d / "ledger.csv", base=d, why="made up")
        letter = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "letter.txt")
        rtype, main_field, date_field = NOTE[profile]
        R.create(ws, rtype, {main_field: "A quote not there", date_field: "2026-03-03"},
                 [("words that are nowhere in it", f"{letter}#l2")], why="made up")
        L.propose(ws)
        return ws

    def test_the_groups_and_what_each_holds(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                n = NE.build(ws, exclude_ai=False)
                g = {x["key"]: x for x in n["groups"]}
                self.assertEqual([x["key"] for x in n["groups"]], list(NE.ORDER))
                self.assertEqual([e["item"] for e in g["missing"]["entries"]], ["statements/march.pdf"])
                self.assertIn("named by 2 row(s) of ledger", g["missing"]["entries"][0]["what"])
                self.assertEqual(g["wrong"]["count"], 1)
                self.assertTrue(any(e["item"] == "leads:about" for e in g["leads"]["entries"]))
                self.assertEqual(g["unread"]["count"], 1)
                self.assertEqual(n["total"], sum(x["count"] for x in n["groups"]))
                text = NE.render(n)
                self.assertTrue(text.startswith("What needs a person:"))
                self.assertIn("statements/march.pdf", text)

    def test_the_command_and_the_tool(self):
        ws = self.fresh("court-matter")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["needs", "--kind", "missing", "-w", str(ws.root)]), 0)
        self.assertIn("Files named by rows that are not here (1", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(main(["needs", "--kind", "nonsense", "-w", str(ws.root)]), 0)
        self.assertIn("What needs a person", mcp.call(ws, "needs", {}))


if __name__ == "__main__":
    unittest.main()


class SubjectConfirmTests(unittest.TestCase):
    """A quote in the person's notes is never evidence, unless the item is about the note itself."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_subject_confirm(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                note = self.base / f"draft-{profile}.md"
                note.write_text("# Made-up draft motion\n\n2. The made-up request should be withdrawn as moot.\n", encoding="utf-8")
                S.add_paths(ws, [note], fences=["notes"])
                sid = S.list_sources(ws)[0]["id"]
                rtype, main_field, date_field = NOTE[profile]
                rec = R.create(ws, rtype, {main_field: "The draft asks that the request be withdrawn", date_field: "2026-09-03"},
                               [("The made-up request should be withdrawn as moot.", f"{sid}#l3")], why="made up")
                self.assertEqual([e["item"] for e in NE.quote_groups(ws, False)["wrong"]], [rec["id"]])
                with self.assertRaises(R.RecordError):
                    R.confirm_quotes(ws, rec["id"], why="not proof")
                R.confirm_quotes(ws, rec["id"], why="the item is about the draft", subject=True)
                self.assertEqual(NE.quote_groups(ws, False)["wrong"], [])
                from collator import store

                ev = store.get_record(ws, rec["id"])["evidence"][0]
                self.assertTrue(ev["check"]["confirmed"]["subject"])


class NeedsAndExploreHardeningTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        os.environ.pop("COLLATOR_ASSISTANT", None)
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_sec18_sealed_draft_does_not_cause_false_dangling_links(self):
        from collator import explore as E

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard18-{profile}", profile)
                src_file = self.base / f"src-{profile}.txt"
                src_file.write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
                sid = S.add_paths(ws, [src_file]).added[0]["id"]
                rtype, main_field, date_field = NOTE[profile]
                rec = R.create(ws, rtype, {main_field: "Hearing moved", date_field: "2026-03-03"},
                               [("The hearing was moved to March 3, 2026.", f"{sid}#l1")], why="made up")
                draft = self.base / f"draft-{profile}.txt"
                draft.write_text(f"As recorded in {rec['id']}, \"The hearing was moved to March 3, 2026.\" ({sid}#l1).\n",
                                 encoding="utf-8")
                seal_out = io.StringIO()
                with contextlib.redirect_stdout(seal_out), contextlib.redirect_stderr(seal_out):
                    seal_code = main(["check", str(draft), "--checks", "quote,citation", "--seal", "-w", str(ws.root)])
                self.assertEqual(seal_code, 0, seal_out.getvalue())
                self.assertEqual(E.workspace_check(ws)["dangling"], [])
                needs = NE.build(ws, exclude_ai=False)
                dangling_group = next(g for g in needs["groups"] if g["key"] == "dangling")
                self.assertEqual(dangling_group["count"], 0)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = main(["check", "--all", "-w", str(ws.root)])
                self.assertEqual(code, 0, out.getvalue())

                # A genuinely missing drf- ID (no meta.json) must still be reported as dangling.
                with ws.writing():
                    R._append(ws, {"op": "relate", "record": "rel-9001", "type": "cites",
                                   "from": "drf-deadbeefcafe#l1", "to": rec["id"], "value": None, "evidence": [],
                                   "made": "person", "rule": None, "lead": False, "why": "missing draft",
                                   "by": "tester", "at": W.now_utc()})
                self.assertEqual([x[0] for x in E.workspace_check(ws)["dangling"]], ["rel-9001"])
                dangling_after = next(g for g in NE.build(ws, exclude_ai=False)["groups"] if g["key"] == "dangling")
                self.assertEqual([e["item"] for e in dangling_after["entries"]], ["rel-9001"])

    def test_sec31_quote_groups_and_needs_withhold_ai_fenced_model_leads(self):
        from collator import relations as RL

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard31-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                school = self.base / f"school_log-{profile}.csv"
                school.write_text("id,what\nS1,Child visited nurse\n", encoding="utf-8")
                TB.add_table(ws, school, name="school_log", schema={"id": "id"}, fences=[ai_fence], why="fenced table")
                rtype, main_field, date_field = NOTE[profile]
                open_rec = R.create(ws, rtype, {main_field: "Open summary", date_field: "2026-03-01"},
                                    recalled=True, why="open")
                lead = RL.relate(ws, "same_as", "school_log/S1", open_rec["id"], made="model", why="model lead")

                # Person sees the lead.
                person_n = NE.build(ws, exclude_ai=False)
                person_leads = next(g for g in person_n["groups"] if g["key"] == "leads")
                self.assertEqual([e["item"] for e in person_leads["entries"]], [lead["id"]])

                # Assistant must NOT see school_log/S1 or the lead ID, and withheld["leads"] must count it.
                ai_n = NE.build(ws, exclude_ai=True)
                ai_leads = next(g for g in ai_n["groups"] if g["key"] == "leads")
                self.assertEqual(ai_leads["entries"], [])
                self.assertEqual(ai_n.get("withheld", {}).get("leads"), 1)
                rendered = NE.render(ai_n)
                self.assertNotIn("school_log", rendered)
                self.assertNotIn(lead["id"], rendered)
                mcp_out = mcp.call(ws, "needs", {})
                self.assertNotIn("school_log", mcp_out)
                self.assertNotIn(lead["id"], mcp_out)

    def test_sec50_needs_includes_integrity_failed_and_counts_withheld_unread_files(self):
        from collator import explore as E
        from collator import store

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard50-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                open_doc = self.base / f"open-{profile}.txt"
                open_doc.write_text("Original verified text.\n", encoding="utf-8")
                fenced_bin = self.base / f"secret-{profile}.zip"
                fenced_bin.write_bytes(b"PK\x03\x04not a real zip")
                open_meta = S.add_paths(ws, [open_doc]).added[0]
                S.add_paths(ws, [fenced_bin], fences=[ai_fence])

                # Tamper with the open source's text twin so store.sync marks it integrity-failed.
                twin = S.twin_file(ws, open_meta)
                twin.write_text(twin.read_text(encoding="utf-8") + "TAMPERED\n", encoding="utf-8")
                store.drop(ws)
                store.sync(ws)

                person_n = NE.build(ws, exclude_ai=False)
                person_unread = next(g for g in person_n["groups"] if g["key"] == "unread")
                self.assertEqual(person_unread["count"], 2, "person sees both integrity-failed open file and unreadable fenced file")
                self.assertTrue(any("text copy changed" in e["what"] for e in person_unread["entries"]))
                self.assertTrue(any(u[0] == open_meta["id"] for u in E.workspace_check(ws)["unread"]))

                ai_n = NE.build(ws, exclude_ai=True)
                ai_unread = next(g for g in ai_n["groups"] if g["key"] == "unread")
                self.assertEqual(ai_unread["count"], 1, "assistant sees open integrity-failed file only")
                self.assertTrue(any("text copy changed" in e["what"] for e in ai_unread["entries"]))
                self.assertEqual(ai_n.get("withheld", {}).get("unread"), 1, "fenced unread file is counted in withheld")
