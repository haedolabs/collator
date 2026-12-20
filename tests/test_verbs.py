"""The three verbs: add takes files, tables, relationships, and tags; find searches and explores; check
looks at a draft or the whole workspace. Under both profiles, on made-up files."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, make_eml

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}


def run(argv, env=None):
    out = io.StringIO()
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(argv)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue()


class VerbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "facts.csv").write_text(
            "id,statement,as_of,source_path,anchor\n"
            "F1,Hearing moved,2026-03-03,order.txt,The hearing was moved\n"
            "F2,Rent set,2026-04-01,,\n", encoding="utf-8")
        (self.base / "people.csv").write_text("id,name,email\nP1,Pat Example,pat@example.test\n", encoding="utf-8")
        make_eml(self.base / "pickup.eml")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_add_find_and_check(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                root = self.base / f"ws-{profile}"
                W.init(root, profile)
                w = ["-w", str(root)]
                self.assertEqual(run(["add", str(self.base / "order.txt"), str(self.base / "pickup.eml"), *w])[0], 0)
                code, out = run(["add", "--table", str(self.base / "facts.csv"), str(self.base / "people.csv"),
                                 "--base", str(self.base), "--why", "the facts and people", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("Table facts: 2 rows; quotes checked 1, found 1.", out)
                code, out = run(["add", "--table", str(self.base / "facts.csv"), *w])
                self.assertNotEqual(code, 0, "a reason is required")
                code, out = run(["add", "--tag", "facts/F1", "schedule", "--link", "facts/F2", "about", "facts/F1",
                                 "--why", "they go together", *w])
                self.assertEqual(code, 0, out)
                self.assertEqual(run(["rule", "run", "contacts", *w])[0], 0)

                code, out = run(["find", "--label", "schedule", *w])
                self.assertIn("facts/F1", out)
                code, out = run(["find", "--related", "facts/F1", *w])
                self.assertIn("subject of: facts/F2", out)
                code, out = run(["find", "--field", "statement=rent", *w])
                self.assertIn("facts/F2", out)
                code, out = run(["find", "--between", "2026-03", "2026-03", *w])
                self.assertIn("facts/F1", out)
                self.assertNotIn("facts/F2", out)
                code, out = run(["find", "--person", "people/P1", *w])
                self.assertIn("sent:", out)
                code, out = run(["find", "hearing", "--type", "facts", *w])
                self.assertIn("facts/F1", out, "a table's rows are searched by its name")
                self.assertNotEqual(run(["find", *w])[0], 0, "words or a way to explore are needed")

                code, out = run(["check", "--all", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("The change log: intact.", out)
                self.assertIn("Every relationship's ends are here.", out)
                self.assertIn("Every quote checks out as it did.", out)
                (self.base / f"facts-{profile}.csv").write_text("id,statement\nF1,Hearing moved\n", encoding="utf-8")
                run(["add", "--table", str(self.base / f"facts-{profile}.csv"), "--why", "F2 was dropped", *w])
                # the table named facts-<profile> is new; the relationship's end facts/F2 is still here
                code, out = run(["check", "--all", "--quick", *w])
                self.assertEqual(code, 0, out)

    def test_a_missing_end_is_found(self):
        root = self.base / "dangling"
        W.init(root, "court-matter")
        w = ["-w", str(root)]
        run(["add", "--table", str(self.base / "facts.csv"), "--base", str(self.base), "--why", "t", *w])
        run(["add", "--link", "facts/F2", "about", "facts/F1", "--why", "t", *w])
        smaller = self.base / "smaller" / "facts.csv"
        smaller.parent.mkdir()
        smaller.write_text("id,statement\nF1,Hearing moved\n", encoding="utf-8")
        run(["add", "--table", str(smaller), "--why", "F2 was withdrawn from the table", *w])
        code, out = run(["check", "--all", "--quick", *w])
        self.assertEqual(code, 1)
        self.assertIn("Relationships whose ends are missing: 1", out)

    def test_exploring_for_an_assistant(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                root = self.base / f"ai-{profile}"
                W.init(root, profile)
                w = ["-w", str(root)]
                run(["add", str(self.base / "order.txt"), "--fence", AI_FENCE[profile], *w])
                sid = next(line.split()[0] for line in run(["sources", *w])[1].splitlines() if "order.txt" in line)
                run(["add", "--tag", sid, "schedule", "--why", "t", *w])
                self.assertIn(sid, run(["find", "--label", "schedule", *w])[1])
                self.assertNotIn(sid, run(["find", "--label", "schedule", *w], {"COLLATOR_ASSISTANT": "1"})[1])


if __name__ == "__main__":
    unittest.main()
