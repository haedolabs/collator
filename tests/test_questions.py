"""Any-word search and the fixed question set, under both profiles, on made-up files."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from collator import index as I
from collator import questions as Q
from collator import records as R
from collator import sources as S
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index


class QuestionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing on support was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "bank.txt").write_text("The security deposit refund of 1850 arrived on February 20.\n", encoding="utf-8")
        (self.base / "school.txt").write_text("Pickup moves to 4 pm on Fridays.\n", encoding="utf-8")
        (self.base / "private.txt").write_text("The mediator proposed a schedule.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_any_words(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"any-{profile}", profile)
                S.add_paths(ws, [self.base / "order.txt", self.base / "bank.txt"])
                self.assertEqual(I.search(ws, "when was the hearing moved to a new date")[0], [], "all words: no match")
                hits, _ = I.search(ws, "when was the hearing moved to a new date", any_words=True)
                self.assertEqual(hits[0].source_name, "order.txt")
                match, _ = I.build_query("when was the hearing moved", any_words=True)
                self.assertNotIn('"when"', match, "common words are dropped")

    def test_question_set(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"q-{profile}", profile)
                ids = {}
                for name in ("order.txt", "bank.txt", "school.txt"):
                    ids[name] = S.add_paths(ws, [self.base / name]).added[0]["id"]
                ids["private.txt"] = S.add_paths(ws, [self.base / "private.txt"], fences=[fence_for_index(ws.profile)]).added[0]["id"]
                rtype, values = ("event", {"date": "2026-02-20", "what": "Deposit refunded"}) if profile == "court-matter" \
                    else ("statement", {"said": "Deposit refunded", "recorded_on": "2026-02-20"})
                rec = R.create(ws, rtype, values, [("The security deposit refund of 1850", ids["bank.txt"])], why="test")
                (ws.root / "questions.csv").write_text(
                    "question,answer_record,note\n"
                    f"when was the hearing moved,{ids['order.txt']},\n"
                    f"how much was the deposit refund,{rec['id']},\n"
                    f"what time is the Friday pickup,{ids['school.txt']}#l1,\n"
                    f"what did the mediator propose,{ids['private.txt']},\n"
                    f"a question about something absent,{ids['order.txt']}|{ids['bank.txt']},\n"
                    "a question with no answer given,,\n",
                    encoding="utf-8",
                )
                results = Q.run(ws, top=5)
                outcomes = [o for _, o, _ in results]
                self.assertEqual(outcomes, ["found", "found", "found", "fenced", "missed", "no-answer"])
                s = Q.summary(results, 5)
                self.assertEqual((s["scored"], s["top1"], s["missed"], s["fenced"]), (4, 3, 1, 1))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["questions", "-w", str(ws.root), "--top", "5"]), 0)
                self.assertIn("6 questions; 4 scored", out.getvalue())


if __name__ == "__main__":
    unittest.main()
