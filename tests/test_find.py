import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import index as I
from collator import locators as L
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index, make_docx, make_eml, make_mbox


class FindTests(unittest.TestCase):
    """Every test runs under both profiles: the two-profile rule."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        inbox = self.base / "inbox"
        inbox.mkdir()
        (inbox / "notes.txt").write_text("Line one.\nThe hearing was moved to March 3.\nLast line.\n", encoding="utf-8")
        make_docx(inbox / "letter.docx", ["Dear Sam,", "The résumé is attached."])
        make_eml(inbox / "pickup.eml", attachment=("packing.txt", b"Bring the blue backpack."))
        make_mbox(inbox / "mail.mbox")
        (inbox / "figures.csv").write_text("label,amount\nRent,1850\nDeposit,4250\n", encoding="utf-8")
        (inbox / "results.json").write_text('{"main": {"r_quarterly": -0.04}}', encoding="utf-8")
        (inbox / "archive.zip").write_bytes(b"PK\x03\x04not really a zip")
        self.inbox = inbox

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fresh(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.inbox])
        return ws

    def test_hits_carry_their_place(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                hits, cov = I.search(ws, "hearing moved")
                self.assertEqual(hits[0].line, "The hearing was moved to March 3.")
                self.assertEqual(hits[0].locator.place, "l2")
                hits, _ = I.search(ws, '"blue backpack"')
                self.assertEqual(hits[0].source_name, "packing.txt")
                hits, _ = I.search(ws, "returned")
                self.assertEqual(hits[0].locator.kind, "message")
                self.assertEqual(hits[0].locator.unit, "2")
                hits, _ = I.search(ws, "4250")
                self.assertEqual(hits[0].locator.place, "row:2/col:amount")
                hits, _ = I.search(ws, "r_quarterly")
                self.assertEqual(str(hits[0].locator).split("#")[1], "json:/main/r_quarterly")
                self.assertIn("-0.04", hits[0].line)

    def test_accents_prefixes_and_odd_input(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                self.assertTrue(I.search(ws, "resume")[0], "accents do not matter")
                self.assertTrue(I.search(ws, "back*")[0], "a word ending in * matches its start")
                for odd in ('"', 'hearing" OR (x', "NEAR(a b)", "-moved", "a*b*"):
                    I.search(ws, odd) if any(ch.isalnum() for ch in odd) else None
                with self.assertRaises(I.SearchError):
                    I.search(ws, '" ( ) *')

    def test_coverage_is_reported(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                _, cov = I.search(ws, "nothing-like-this-anywhere")
                self.assertEqual(cov["total"], 8)
                self.assertEqual(cov["searched"], 7)
                self.assertEqual(len(cov["unreadable"]), 1)
                self.assertEqual(cov["fenced"], 0)

    def test_visibility_precedes_the_limit_and_find_reads_only_hit_metadata(self):
        closed = self.base / "short.csv"
        closed.write_text("topic\n" + "gauge\n" * 15, encoding="utf-8")
        rows = self.base / "entries.csv"
        rows.write_text("id,statement,source_path\n" + "".join(f"H{i},gauge,private\n" for i in range(15))
                        + "A,Longer description of the observed gauge,open\n", encoding="utf-8")
        visible = self.base / "reading.txt"
        visible.write_text("A longer description of the gauge from the open reading.\n", encoding="utf-8")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                S.add_paths(ws, [closed], fences=["health"])
                sid = S.add_paths(ws, [visible]).added[0]["id"]
                TB.add_table(ws, rows, schema={"fences_by_path": [{"match": "private", "fence": "health"}]}, why="entries")
                for boundary in ("ai", "local"):
                    hits, cov = I.search(ws, "gauge", limit=1, boundary=boundary, exclude_ai=True)
                    self.assertEqual(([h.locator.source_id for h in hits], cov["fenced"]), ([sid], 1))
                    hits = I.search_records(ws, "gauge", limit=1, boundary=boundary, exclude_ai=True, meaning=False)
                    self.assertEqual([h.record_id for h in hits], ["entries/A"])
                out = io.StringIO()
                with contextlib.redirect_stdout(out), patch.object(S, "list_sources", side_effect=AssertionError("whole catalog read")):
                    self.assertEqual(main(["find", "observed", "--json", "-w", str(ws.root)]), 0)
                self.assertEqual(json.loads(out.getvalue())["records"][0]["id"], "entries/A")

    def test_fenced_text_never_stays_in_the_index(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                label = fence_for_index(ws.profile)
                eml = next(m for m in S.list_sources(ws) if m["original_name"] == "pickup.eml")
                self.assertTrue(I.search(ws, "backpack")[0])
                changed = S.set_fences(ws, eml["id"], add=[label])
                self.assertEqual({m["original_name"] for m in changed}, {"pickup.eml", "packing.txt"})
                hits, cov = I.search(ws, "backpack")
                self.assertEqual(hits, [])
                self.assertEqual(cov["fenced"], 2)
                raw = ws.index_path.read_bytes()
                self.assertNotIn(b"backpack", raw)
                self.assertNotIn(b"packing.txt", raw, "a fenced source's name is not stored either")
                S.set_fences(ws, eml["id"], remove=[label])
                self.assertTrue(I.search(ws, "backpack")[0])

    def test_show_reads_a_place(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                notes = next(m for m in S.list_sources(ws) if m["original_name"] == "notes.txt")
                _, lines = S.read_place(ws, L.parse(f"{notes['id']}#l2-3"))
                self.assertEqual([t for _, t in lines], ["The hearing was moved to March 3.", "Last line."])
                table = next(m for m in S.list_sources(ws) if m["original_name"] == "figures.csv")
                _, lines = S.read_place(ws, L.parse(f"{table['id']}#row:1/col:amount"))
                self.assertEqual([t for _, t in lines], ["amount: 1850"])
                with self.assertRaises(W.WorkspaceError):
                    S.read_place(ws, L.parse(f"{notes['id']}#p9"))

    def test_warm_index_never_returns_an_unfingerprinted_reading(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                from collator import store
                from collator.fsutil import write_json_atomic

                ws = W.init(self.base / f"legacy-{profile}", profile)
                paths = []
                for name in ("good.txt", "old-one.txt", "old-two.txt"):
                    path = self.base / f"{profile}-{name}"
                    text = f"Shared probe words. {name}\n"
                    if name == "good.txt":
                        text += "".join(f"Shared probe continuation {i}.\n" for i in range(44))
                    path.write_text(text, encoding="utf-8")
                    paths.append(path)
                ids = {m["original_name"].removeprefix(profile + "-"): m["id"] for m in S.add_paths(ws, paths).added}
                self.assertEqual(len(I.search(ws, "shared probe")[0]), 4)
                for name in ("old-one.txt", "old-two.txt"):
                    meta = S.load_meta(ws, ids[name])
                    meta.pop("text_sha256")
                    if name == "old-one.txt":
                        meta["coverage"]["status"] = "partial"
                    write_json_atomic(ws.sources_dir / meta["id"] / "meta.json", meta)  # an existing index, before fingerprints
                hits, cov = I.search(ws, "shared probe")
                self.assertEqual([h.source_name for h in hits], [profile + "-good.txt", profile + "-good.txt"])
                self.assertEqual(cov["needs_fingerprint"], 2)
                self.assertEqual(cov["searched"], 1)
                self.assertEqual(len(cov["unreadable"]), 2)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["show", ids["old-one.txt"] + "#l1", "-w", str(ws.root)]), 2)
                from collator import ROOT

                before = subprocess.run([str(ROOT / "bin" / "collator"), "status", "--json", "-w", str(ws.root)],
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(before.returncode, 0, before.stdout + before.stderr)
                self.assertEqual({k: json.loads(before.stdout)[k] for k in ("read", "partial", "unread", "needs_fingerprint")},
                                 {"read": 1, "partial": 0, "unread": 2, "needs_fingerprint": 2})
                store.rebuild(ws)
                hits, cov = I.search(ws, "shared probe")
                self.assertEqual([h.source_name for h in hits], [profile + "-good.txt", profile + "-good.txt"])
                self.assertEqual(cov["needs_fingerprint"], 2)
                after = subprocess.run([str(ROOT / "bin" / "collator"), "status", "--json", "-w", str(ws.root)],
                                       capture_output=True, text=True, timeout=60)
                self.assertEqual(after.returncode, 0, after.stdout + after.stderr)
                report = json.loads(after.stdout)
                self.assertEqual({k: report[k] for k in ("read", "partial", "unread", "needs_fingerprint")},
                                 {"read": 1, "partial": 0, "unread": 2, "needs_fingerprint": 2})
                self.assertEqual(sum(row["id"] == ids["old-one.txt"] for row in report["not_fully_read"]), 1,
                                 "a partial legacy source is listed once, not once per condition")
                with contextlib.redirect_stdout(out := io.StringIO()), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["status", "-w", str(ws.root)]), 0)
                    self.assertEqual(main(["check", "--all", "--quick", "-w", str(ws.root)]), 1)
                self.assertIn("Needs a fingerprint: 2. Run collator reread --outdated.", out.getvalue())
                with contextlib.redirect_stdout(out := io.StringIO()), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["check", "--all", "--quick", "--json", "-w", str(ws.root)]), 1)
                self.assertEqual(json.loads(out.getvalue())["needs_fingerprint"], 2)
                S.reread(ws, [S.load_meta(ws, ids["old-one.txt"])])
                hits, cov = I.search(ws, "shared probe")
                self.assertEqual({h.source_name for h in hits}, {profile + "-good.txt", profile + "-old-one.txt"})
                self.assertEqual(cov["needs_fingerprint"], 1)
                with contextlib.redirect_stdout(out := io.StringIO()), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["status", "-w", str(ws.root)]), 0)
                self.assertIn("Needs a fingerprint: 1. Run collator reread --outdated.", out.getvalue())
                repaired = subprocess.run([str(ROOT / "bin" / "collator"), "reread", "--outdated", "-w", str(ws.root)],
                                          capture_output=True, text=True, timeout=60)
                self.assertEqual(repaired.returncode, 0, repaired.stdout + repaired.stderr)
                self.assertIn("Read again: 1", repaired.stdout)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(main(["show", ids["old-two.txt"] + "#l1", "-w", str(ws.root)]), 0)
                self.assertEqual(I.search(ws, "shared probe")[1]["needs_fingerprint"], 0)
                # A valid new reading behind an old index: the cached snippet must not pass as the new text.
                from collator import textfmt
                from collator.fsutil import write_text_atomic

                good = S.load_meta(ws, ids["good.txt"])
                original_lines = S.twin_file(ws, good).read_text(encoding="utf-8").splitlines()[2:42]
                changed = textfmt.dumps(good["id"], [textfmt.Block("doc", "", original_lines + ["Changed verified text."] * 5)])
                write_text_atomic(S.twin_file(ws, good), changed)
                good["text_sha256"] = hashlib.sha256(changed.encode()).hexdigest()
                write_json_atomic(ws.sources_dir / good["id"] / "meta.json", good)  # no journal: the old index stays warm
                hits, cov = I.search(ws, "shared probe")
                self.assertEqual({h.source_name for h in hits}, {profile + "-good.txt", profile + "-old-one.txt", profile + "-old-two.txt"},
                                 "the intact first passage stays; the changed later passage is refused")
                self.assertTrue(any(row[0] == ids["good.txt"] for row in cov["unreadable"]))
                for hit in hits:
                    _, lines = S.read_place(ws, L.parse(str(hit.locator)))
                    self.assertIn(hit.line, [text for _, text in lines])

    def test_commands_run(self):
        out = io.StringIO()
        for profile in PROFILES:
            with self.subTest(profile=profile), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                root = self.base / f"cli-{profile}"
                self.assertEqual(main(["init", str(root), "--profile", profile]), 0)
                self.assertEqual(main(["add", str(self.inbox), "-w", str(root)]), 0)
                self.assertEqual(main(["find", "hearing", "-w", str(root)]), 0)
                self.assertEqual(main(["status", "-w", str(root)]), 0)
                self.assertEqual(main(["sources", "--unread", "-w", str(root)]), 0)
                self.assertEqual(main(["reindex", "-w", str(root)]), 0)
                self.assertEqual(main(["show", "src-000000000000", "-w", str(root)]), 2, "an unknown source is an error, not a crash")
        self.assertIn("The hearing was moved to March 3.", out.getvalue())


if __name__ == "__main__":
    unittest.main()


class ContextTests(unittest.TestCase):
    """A passage is searched with the headings above it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_passages_begin_at_headings_and_carry_the_headings_above(self):
        from collator import store
        from collator.textfmt import Block

        lines = ["# Car", "Intro.", "## Sale", "- Paid in full.", "- Keys handed over.", "# House", "Listed."]
        self.assertEqual(store._passages(Block("doc", "", lines)),
                         [(0, 2, ""), (2, 5, "Car"), (5, 7, "")])
        long = ["# Log"] + [f"entry {i}" for i in range(store.CHUNK["doc"] + 5)]
        parts = store._passages(Block("doc", "", long))
        self.assertEqual(parts[1], (store.CHUNK["doc"], len(long), "Log"))

    def test_a_list_item_is_found_by_its_headings_at_its_own_line(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                note = self.base / f"state-{profile}.md"
                filler = "".join(f"- Made-up entry {i}.\n" for i in range(50))  # the heading is far above the item
                note.write_text("# Car\n\n" + filler + "\n## Sale\n\n- Paid in full on the day.\n", encoding="utf-8")
                S.add_paths(ws, [note])
                hits, _ = I.search(ws, "car paid")
                self.assertEqual(len(hits), 1)
                self.assertEqual(str(hits[0].locator).split("#")[1], "l56")
                self.assertIn("Paid in full", hits[0].line)
