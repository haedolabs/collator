"""The same words, and a person's confirmation: a quote that differs only in punctuation, spacing, or
capitals is a lead, never found; a person who checks the original confirms it, with who, when, and why,
and the confirmation holds when the table is taken in again."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from collator import records as R
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache


def run(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(argv)
    return code, out.getvalue()


class ConfirmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "letter.txt").write_text("Dear Pat,\nThe payment of $1,200, made on May 1, was late; it\nwas received on May 9.\n",
                                              encoding="utf-8")
    def facts(self, f1_anchor):
        (self.base / "facts.csv").write_text(
            "id,statement,source_path,anchor\n"
            f'F1,Payment late,letter.txt,"{f1_anchor}"\n'
            'F2,Payment amount,letter.txt,"The payment of $1,200"\n', encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_same_words_then_confirmed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                w = ["-w", str(ws.root)]
                S.add_paths(ws, [self.base / "letter.txt"])
                self.facts("The payment of $1,300 made on May 1 was late it was received on May 9")
                r = TB.add_table(ws, self.base / "facts.csv", base=self.base, why="my facts")
                self.assertEqual((r["found"], r["same_words"]), (1, 0), "a different figure is not the same words")
                f1 = store.get_record(ws, "facts/F1")
                self.assertEqual(f1["evidence"][0]["check"]["result"], "not-found")
                # typed as OCR might read it: only punctuation, spacing, and line breaks differ ("$1200", "May 1 was")
                self.facts("The payment of $1200 made on May 1 was late it was received on May 9")
                r = TB.add_table(ws, self.base / "facts.csv", base=self.base, why="anchor corrected")
                self.assertEqual((r["found"], r["same_words"]), (1, 1))
                f1 = store.get_record(ws, "facts/F1")
                self.assertEqual((f1["evidence"][0]["check"]["result"], f1["status"]), ("same-words", "unverified"))

                self.assertNotEqual(run(["confirm", "facts/F2", "--why", "t", *w])[0], 0, "nothing to confirm in F2")
                self.assertNotEqual(run(["confirm", "facts/F1", "--quote", "3", "--why", "t", *w])[0], 0)
                code, out = run(["confirm", "facts/F1", "--why", "checked the letter itself", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("now verified", out)
                f1 = store.get_record(ws, "facts/F1")
                self.assertEqual(f1["evidence"][0]["check"]["confirmed"]["why"], "checked the letter itself")

                TB.add_table(ws, self.base / "facts.csv", base=self.base, why="taken in again")
                self.assertEqual(store.get_record(ws, "facts/F1")["status"], "verified", "the confirmation holds")
                code, out = run(["trace", "facts/F1", *w])
                self.assertIn("against the original", out)
                store.rebuild(ws)
                self.assertEqual(store.get_record(ws, "facts/F1")["status"], "verified", "and survives a rebuild from the log")
                self.assertEqual(R.verify_log(ws), [])


if __name__ == "__main__":
    unittest.main()
