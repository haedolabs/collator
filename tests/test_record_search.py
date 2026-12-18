"""Records with their own fences, records in search, and questions answered at the row level, under both
profiles, on made-up files."""
import tempfile
import unittest
from pathlib import Path

from collator import index as I
from collator import questions as Q
from collator import records as R
from collator import sources as S
from collator import workspace as W
from collator.workspace import WorkspaceError
from outputs import timeline as T

from _helpers import PROFILES, TempCache, fence_for_index

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI and exports, not out of search


def kinds(profile):
    """(type, fields) for a dated record with a main text, and a second record type, in each profile."""
    if profile == "court-matter":
        return ("event", lambda what, when: {"date": when, "what": what}), "deadline"
    return ("statement", lambda what, when: {"said": what, "recorded_on": when}), "case"


class RecordFenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "clinic.txt").write_text("The clinic visit was on March 9, 2026.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_own_fences_and_fences_from_sources(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"f-{profile}", profile)
                health = fence_for_index(ws.profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=[health]).added[0]["id"]
                (rtype, make), _ = kinds(profile)
                plain = R.create(ws, rtype, make("Hearing moved", "2026-03-03"), [("The hearing was moved", order)], why="test")
                quoted = R.create(ws, rtype, make("Clinic visit", "2026-03-09"), [("The clinic visit was on March 9", clinic)], why="test")
                recalled = R.create(ws, rtype, make("Pickup by the grandparent", "2026-03-10"), recalled=True,
                                    fences=[AI_FENCE[profile]], why="from memory")
                self.assertEqual(R.fences_of(ws, plain), [])
                self.assertEqual(R.fences_of(ws, quoted), [health], "a record takes its source's fence")
                self.assertEqual(recalled["fences"], [AI_FENCE[profile]])
                self.assertTrue(R.kept_out(ws, quoted, "index"))
                self.assertFalse(R.kept_out(ws, recalled, "index"))
                self.assertTrue(R.kept_out(ws, recalled, "ai"))
                changed = R.set_fences(ws, recalled["id"], [], why="no longer about the child")
                self.assertEqual(changed["fences"], [])
                self.assertEqual([e["op"] for e in R.history(ws, recalled["id"])], ["create", "fence"])
                with self.assertRaises(R.RecordError):
                    R.set_fences(ws, recalled["id"], [], why="again")
                with self.assertRaises(WorkspaceError):
                    R.create(ws, rtype, make("x", "2026-01-01"), recalled=True, fences=["nonsense"], why="test")
                self.assertEqual(R.verify_log(ws), [])

    def test_the_timeline_leaves_out_records_fenced_from_exports(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"t-{profile}", profile)
                (rtype, make), _ = kinds(profile)
                R.create(ws, rtype, make("Hearing moved", "2026-03-03"), recalled=True, why="test")
                R.create(ws, rtype, make("Pickup by the grandparent", "2026-03-10"), recalled=True,
                         fences=[AI_FENCE[profile]], why="from memory")
                entries, left_out = T.build(ws, R.replay(ws))
                self.assertEqual([e["summary"] for e in entries], ["Hearing moved"])
                self.assertEqual(left_out["fenced"], 1)
                entries, _ = T.build(ws, R.replay(ws), include_fenced=True)
                self.assertEqual(len(entries), 2)


class RecordSearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\nRent is 1850 a month.\n", encoding="utf-8")
        (self.base / "clinic.txt").write_text("The clinic visit was on March 9, 2026.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_records_are_found_by_their_values_and_quotes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"s-{profile}", profile)
                health = fence_for_index(ws.profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=[health]).added[0]["id"]
                (rtype, make), _ = kinds(profile)
                moved = R.create(ws, rtype, make("Hearing moved", "2026-03-03"), [("The hearing was moved", order)], why="test")
                self.assertEqual([h.record_id for h in I.search_records(ws, "hearing")], [moved["id"]])
                self.assertEqual([h.record_id for h in I.search_records(ws, "march 3", any_words=True)][:1], [moved["id"]],
                                 "a date is found as it is written out")
                _, rebuilt = I.ensure(ws)
                self.assertFalse(rebuilt)
                rent = R.create(ws, rtype, make("Rent set at 1850", "2026-03-04"), [("Rent is 1850 a month", order)], why="test")
                self.assertEqual([h.record_id for h in I.search_records(ws, "rent")], [rent["id"]],
                                 "a new record is searchable at once")
                self.assertTrue(I.search(ws, "rent")[0], "and the sources were not lost")
                R.create(ws, rtype, make("Clinic visit", "2026-03-09"), [("The clinic visit was on March 9", clinic)], why="test")
                R.create(ws, rtype, make("Clinic follow-up", "2026-03-20"), recalled=True, fences=[health], why="test")
                self.assertEqual(I.search_records(ws, "clinic"), [], "records fenced from the index are not in it")
                R.create(ws, rtype, make("School pickup", "2026-03-05"), recalled=True, fences=[AI_FENCE[profile]], why="test")
                self.assertEqual(len(I.search_records(ws, "pickup")), 1, "the person finds it")
                self.assertEqual(I.search_records(ws, "pickup", exclude_ai=True), [], "an assistant does not")
                R.retire(ws, rent["id"], why="withdrawn")
                self.assertEqual(I.search_records(ws, "rent"), [], "retired records are not searched")

    def test_search_by_type(self):
        ws = W.init(self.base / "type", "court-matter")
        R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing on support"}, recalled=True, why="test")
        R.create(ws, "deadline", {"due": "2026-03-24", "what": "File the support affidavit", "who": "the petitioner"},
                 recalled=True, why="test")
        R.create(ws, "deadline", {"what": "Answer within 21 days of service"}, recalled=True, why="a date not known yet")
        R.create(ws, "fact", {"statement": "Monthly support ordered", "value": "1,200.00", "unit": "USD", "as_of": "2026-03-03",
                              "topics": "support income"}, recalled=True, why="test")
        R.create(ws, "fact", {"statement": "School named in the order", "value": "the middle school", "as_of": "2026-03-03"},
                 recalled=True, why="a value that is not a number")
        self.assertEqual({h.type for h in I.search_records(ws, "support")}, {"event", "deadline", "fact"})
        self.assertEqual([h.type for h in I.search_records(ws, "support", rtype="deadline")], ["deadline"])
        self.assertEqual([h.type for h in I.search_records(ws, "income", rtype="fact")], ["fact"], "topics are searched")
        self.assertEqual(len(I.search_records(ws, "service", rtype="deadline")), 1)

    def test_questions_answered_by_records_are_scored_by_row(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"q-{profile}", profile)
                health = fence_for_index(ws.profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                (rtype, make), _ = kinds(profile)
                moved = R.create(ws, rtype, make("Hearing moved to a new date", "2026-03-03"), [("The hearing was moved", order)], why="t")
                R.create(ws, rtype, make("Hearing on the motion", "2026-04-01"), recalled=True, why="t")
                hidden = R.create(ws, rtype, make("Clinic visit", "2026-03-09"), recalled=True, fences=[health], why="t")
                gone = R.create(ws, rtype, make("Rent set", "2026-03-04"), recalled=True, why="t")
                R.retire(ws, gone["id"], why="withdrawn")
                (ws.root / "questions.csv").write_text(
                    "question,answer_record,note,type\n"
                    f"when was the hearing moved to a new date,{moved['id']},,\n"
                    f"when was the hearing moved,{moved['id']},,{rtype}\n"
                    f"when was the clinic visit,{hidden['id']},,\n"
                    f"what was the rent,{gone['id']},,\n"
                    f"how much is the rent each month,{order},,\n",
                    encoding="utf-8",
                )
                results = Q.run(ws, top=5)
                self.assertEqual([(o, r) for _, o, r in results], [("found", 1), ("found", 1), ("fenced", None), ("no-answer", None), ("found", 1)])
                recs = R.replay(ws)
                self.assertEqual([Q.level(row, recs) for row, _, _ in results], ["record"] * 4 + ["source"])


if __name__ == "__main__":
    unittest.main()
