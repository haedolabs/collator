import tempfile
import unittest
from pathlib import Path

from collator import index as I
from collator import store
from collator import tables as TB
from collator import workspace as W

from _helpers import PROFILES, TempCache


class CurrentValueTests(unittest.TestCase):
    """What the record says was replaced ranks after what it does not, in search and lookup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_replaced_items_are_marked_and_ranked_as_before(self):
        import contextlib
        import io

        from collator import mcp
        from collator.cli import main

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                d = self.base / f"in-{profile}"
                d.mkdir()
                (d / "deadlines.csv").write_text(
                    "id,what,due,status,superseded_by\n"
                    "D1,Return the made-up laptop to the office,2026-10-22,superseded,D2\n"
                    "D2,Return the made-up laptop by the new date,2026-11-19,open,\n"
                    "D3,Return the made-up laptop charger to the office,2026-10-01,met,\n"
                    "D4,Return the made-up laptop bag to the office,2026-10-01,moot,\n", encoding="utf-8")
                TB.add_table(ws, d / "deadlines.csv", why="made up")
                hits = {h.record_id: h for h in I.search_records(ws, "return the laptop to the office", any_words=True, meaning=False)}
                self.assertEqual(hits["deadlines/D1"].replaced, "replaced by D2")
                self.assertEqual(hits["deadlines/D4"].replaced, "moot")
                self.assertEqual(hits["deadlines/D3"].replaced, "")  # a met deadline is still a fact about it
                order = [h.record_id for h in I.search_records(ws, "return the laptop to the office", any_words=True, meaning=False)]
                self.assertEqual(order[0], "deadlines/D1")  # ranking is unchanged: by its words it is the best match
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    main(["find", "return the laptop to the office", "--any", "--records", "5", "-w", str(ws.root)])
                self.assertIn("[replaced by D2]", out.getvalue())
                self.assertIn("[replaced by D2]", mcp.call(ws, "lookup", {"query": "return the laptop to the office"}))


if __name__ == "__main__":
    unittest.main()
