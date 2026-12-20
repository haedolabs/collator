"""Security and edge-case regression tests for collator.verify."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import verify as V
from collator import workspace as W

from _helpers import TempCache


class VerifyAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)

    def test_assistant_mode_has_no_existence_oracle_across_citation_kinds(self):
        # 1. Legal statute in a fenced source (without COLLATOR_ASSISTANT set, matching collator mcp)
        ws_court = W.init(self.base / "ws-court", "court-matter")
        (self.base / "statute.txt").write_text("750 ILCS 5/505\nSupport calculation rules apply.\n", encoding="utf-8")
        fenced_src = S.add_paths(ws_court, [self.base / "statute.txt"], fences=["minor"]).added[0]["id"]
        rec = R.create(ws_court, "event", {"date": "2026-03-03", "what": "Private event"},
                       fences=["minor"], recalled=True, why="invented")

        leg_fenced = V.answer(ws_court, "Under 750 ILCS 5/505, support applies.", for_assistant=True)
        leg_missing = V.answer(ws_court, "Under 999 ILCS 9/999, support applies.", for_assistant=True)
        self.assertEqual(leg_fenced[0]["mark"], leg_missing[0]["mark"])
        self.assertEqual(
            [n.replace("750 ILCS 5/505", "CITE") for n in leg_fenced[0]["notes"]],
            [n.replace("999 ILCS 9/999", "CITE") for n in leg_missing[0]["notes"]],
        )

        # 2. Bates and exhibit citations in court-matter with fenced rows
        (self.base / "open_doc.txt").write_text("Open exhibit content.\n", encoding="utf-8")
        (self.base / "closed_doc.txt").write_text("Restricted exhibit content.\n", encoding="utf-8")
        S.add_paths(ws_court, [self.base / "open_doc.txt"])
        S.add_paths(ws_court, [self.base / "closed_doc.txt"], fences=["minor"])
        (self.base / "documents.csv").write_text(
            "id,bates_start,bates_end,file\nD1,AB00001,AB00005,open_doc.txt\nD2,AB00010,AB00015,closed_doc.txt\n",
            encoding="utf-8",
        )
        TB.add_table(ws_court, self.base / "documents.csv", name="documents", base=self.base, why="invented")
        (self.base / "exhibits.csv").write_text(
            "id,exhibit,file\nE1,A,open_doc.txt\nE2,B,closed_doc.txt\n",
            encoding="utf-8",
        )
        TB.add_table(ws_court, self.base / "exhibits.csv", name="exhibits", base=self.base, why="invented")

        for a_text, b_text, a_tok, b_tok in (
            ("See AB00010 for details.", "See AB00099 for details.", "AB00010", "AB00099"),
            ("See Exhibit B for details.", "See Exhibit Z for details.", "Exhibit B", "Exhibit Z"),
            (f"See [{fenced_src}#l1].", "See [src-000000000000#l1].", f"{fenced_src}#l1", "src-000000000000#l1"),
            (f"See [{rec['id']}].", "See [rec-9999].", rec["id"], "rec-9999"),
            ("See [exhibits/E2].", "See [exhibits/Z9].", "exhibits/E2", "exhibits/Z9"),
        ):
            with self.subTest(a=a_tok, b=b_tok):
                ra = V.answer(ws_court, a_text, for_assistant=True)
                rb = V.answer(ws_court, b_text, for_assistant=True)
                self.assertEqual(ra[0]["mark"], rb[0]["mark"])
                self.assertEqual(
                    [n.replace(a_tok, "TOK") for n in ra[0]["notes"]],
                    [n.replace(b_tok, "TOK") for n in rb[0]["notes"]],
                )

        # 3. @key in research-archive describing an identifying-fenced file
        ws_res = W.init(self.base / "ws-res", "research-archive")
        (self.base / "sec_ref.txt").write_text("Identifying source.\n", encoding="utf-8")
        S.add_paths(ws_res, [self.base / "sec_ref.txt"], fences=["identifying"])
        (self.base / "sources.csv").write_text("id,title,file\nsecretkey,Secret,sec_ref.txt\n", encoding="utf-8")
        TB.add_table(ws_res, self.base / "sources.csv", name="sources", base=self.base, why="invented")

        for env in ({}, {"COLLATOR_ASSISTANT": "1"}):
            with self.subTest(env=env), patch.dict(os.environ, env):
                k_fenced = V.answer(ws_res, "See [@secretkey] for details.", for_assistant=True)
                k_missing = V.answer(ws_res, "See [@nonexistentkey] for details.", for_assistant=True)
                self.assertEqual(k_fenced[0]["mark"], k_missing[0]["mark"])
                self.assertEqual(
                    [n.replace("@secretkey", "@KEY") for n in k_fenced[0]["notes"]],
                    [n.replace("@nonexistentkey", "@KEY") for n in k_missing[0]["notes"]],
                )

        # 4. Defense in depth: COLLATOR_ASSISTANT=1 enforces assistant boundary even if for_assistant=False.
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            out = V.answer(ws_court, f'It says "Support calculation rules apply." [{fenced_src}#l2].')
            self.assertNotIn("statute.txt", str(out))
            self.assertEqual(out[0]["cites"][0]["item"], None)

    def test_json_pointer_containment_does_not_overmatch_root_slash(self):
        sid = "src-0123456789ab"
        self.assertFalse(V._contained(f"{sid}#json:/secret", f"{sid}#json:/"))
        self.assertTrue(V._contained(f"{sid}#json:/", f"{sid}#json:/"))
        self.assertTrue(V._contained(f"{sid}#json://nested", f"{sid}#json:/"))
        self.assertTrue(V._contained(f"{sid}#json:/secret", f"{sid}#json:"))
        self.assertTrue(V._contained(f"{sid}#json:/main/r", f"{sid}#json:/main"))
        self.assertFalse(V._contained(f"{sid}#json:/main2", f"{sid}#json:/main"))

    def test_numeric_only_and_non_latin_sentences_are_verified_not_dropped(self):
        ws = W.init(self.base / "ws-num", "court-matter")
        (self.base / "ledger.csv").write_text("id,date,amount\nR1,2026-03-03,125.00\n", encoding="utf-8")
        TB.add_table(ws, self.base / "ledger.csv", name="ledger", why="invented")

        res = V.answer(ws, "2026-03-03: $999,999.00.", for_assistant=True)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["text"], "2026-03-03: $999,999.00.")
        self.assertTrue(any(n.startswith("figure:") for n in res[0]["notes"]), res[0]["notes"])

        non_latin = V.answer(ws, "2026年3月3日: 金額記録。", for_assistant=True)
        self.assertEqual(len(non_latin), 1)

        # Pure punctuation/dividers are still skipped.
        self.assertEqual(V.answer(ws, "---", for_assistant=True), [])
        self.assertEqual(V.answer(ws, "___", for_assistant=True), [])


if __name__ == "__main__":
    unittest.main()
