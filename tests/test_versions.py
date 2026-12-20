"""A note that follows its file, fence decisions in the change log, and --in by exact name, on made-up files."""
import tempfile
import time
import unittest
from pathlib import Path

from collator import index as I
from collator import items as IT
from collator import records as R
from collator import sources as S
from collator import workspace as W
from checks import quote as Q

from _helpers import PROFILES, TempCache, make_eml


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_note_follows_its_file(self):
        note = self.base / "STATE.md"
        note.write_text("- The appraisal is due May 1.\n", encoding="utf-8")
        S.add_paths(self.ws, [note], fences=["notes"])
        first = S.list_sources(self.ws)[0]["id"]
        note.write_text("- The appraisal is due June 1.\n", encoding="utf-8")
        res = S.add_paths(self.ws, [note])
        second = res.added[0]["id"]
        self.assertEqual(res.superseded, [(first, second)])
        self.assertEqual(res.added[0]["fences"], ["notes"], "the new version keeps the note's fences")
        ids = [h.locator.source_id for h in I.search(self.ws, "appraisal")[0]]
        self.assertEqual(ids, [second], "only the newest version is searched")
        self.assertEqual(Q.check(self.ws, "The appraisal is due May 1.", f"{first}#l1")["result"], "in-notes",
                         "the earlier version still holds its text, so what cites it resolves")
        self.assertEqual([e["op"] for e in R.read_log(self.ws)][-1], "source_version")
        self.assertEqual(I.search_coverage(self.ws)[1]["total"], 1)

    def test_adding_the_current_file_again_retires_stale_copies(self):
        note = self.base / "PROTOCOL.md"
        note.write_text("Rule one.\n", encoding="utf-8")
        S.add_paths(self.ws, [note])  # taken in before it was fenced as notes, then again after a change
        note.write_text("Rule one. Rule two.\n", encoding="utf-8")
        S.add_paths(self.ws, [note])
        old, new = [m["id"] for m in S.list_sources(self.ws)]
        S.set_fences(self.ws, old, add=["notes"], why="my own notes")
        res = S.add_paths(self.ws, [note])  # unchanged since: already in
        self.assertEqual(res.superseded, [(old, new)])
        self.assertEqual([h.locator.source_id for h in I.search(self.ws, "rule")[0]], [new])
        self.assertEqual(S.load_meta(self.ws, new)["fences"], ["notes"])
        S.set_fences(self.ws, new, add=["health"], why="it names a diagnosis")
        note.write_text("Rule one. Rule two. Rule three.\n", encoding="utf-8")
        S.add_paths(self.ws, [note])
        newest = S.list_sources(self.ws)[-1]
        self.assertEqual(newest["fences"], ["health", "notes"])
        self.assertIsNotNone(S.twin_file(self.ws, newest), "its text is where its fences put it")

    def test_evidence_is_never_replaced_unless_asked(self):
        letter = self.base / "letter.txt"
        letter.write_text("First version.\n", encoding="utf-8")
        S.add_paths(self.ws, [letter])
        letter.write_text("Second version.\n", encoding="utf-8")
        self.assertEqual(S.add_paths(self.ws, [letter]).superseded, [], "an original is evidence: both versions stay")
        letter.write_text("Third version.\n", encoding="utf-8")
        self.assertEqual(len(S.add_paths(self.ws, [letter], supersede=True).superseded), 2)

    def test_restoring_earlier_bytes_reverses_the_version_link(self):
        letter = self.base / "letter.txt"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                letter.write_text("The gauge reads amber.\n", encoding="utf-8")
                first = S.add_paths(ws, [letter]).added[0]["id"]
                letter.write_text("The gauge reads violet.\n", encoding="utf-8")
                second = S.add_paths(ws, [letter], supersede=True).added[0]["id"]
                letter.write_text("The gauge reads amber.\n", encoding="utf-8")
                for again in (False, True):
                    changed = S.add_paths(ws, [letter], supersede=True)
                    self.assertEqual(changed.superseded, [] if again else [(second, first)])
                    hits, cov = I.search(ws, "gauge")
                    self.assertEqual(([h.locator.source_id for h in hits], cov["total"]), ([first], 1))
                self.assertNotIn("superseded_by", S.load_meta(ws, first))
                self.assertEqual(S.load_meta(ws, second)["superseded_by"], first)
                self.assertNotIn(first, S.load_meta(ws, second).get("supersedes", []))
                self.assertEqual(Q.check(ws, "reads violet", second + "#l1")["result"], "found")

    def test_fence_changes_are_in_the_log(self):
        f = self.base / "memo.txt"
        f.write_text("A memo.\n", encoding="utf-8")
        S.add_paths(self.ws, [f])
        sid = S.list_sources(self.ws)[0]["id"]
        S.set_fences(self.ws, sid, add=["privileged"], why="counsel's memo", by="Pat Example")
        e = R.read_log(self.ws)[-1]
        self.assertEqual((e["op"], e["record"], e["fences"], e["was"], e["why"], e["by"]),
                         ("source_fence", sid, ["privileged"], [], "counsel's memo", "Pat Example"))
        self.assertEqual(R.verify_log(self.ws), [], "the chain still checks")

    def test_a_restored_source_and_its_attachment_inherit_the_current_fences(self):
        mail = self.base / "notice.eml"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                make_eml(mail, body="The gauge is amber.", attachment=("reading.txt", b"Amber gauge\n"))
                original = mail.read_bytes()
                first, child = [m["id"] for m in S.add_paths(ws, [mail]).added]
                make_eml(mail, body="The gauge is violet.")
                second = S.add_paths(ws, [mail], supersede=True).added[0]["id"]
                S.set_fences(ws, second, add=["health"], why="restricted reading")
                mail.write_bytes(original)
                S.add_paths(ws, [mail], supersede=True)
                for sid in (first, child):
                    self.assertEqual(S.load_meta(ws, sid)["fences"], ["health"])
                self.assertEqual(I.search(ws, "gauge", exclude_ai=True)[0], [])

    def test_past_fence_decisions_carried_into_the_log(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.base / name).write_text(f"File {name}.\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / "a.txt"], fences=["health"])
        S.add_paths(self.ws, [self.base / "b.txt"])
        S.add_paths(self.ws, [self.base / "c.txt"])
        ids = {m["original_name"]: m["id"] for m in S.list_sources(self.ws)}
        meta_b = S.load_meta(self.ws, ids["b.txt"])  # a change made before changes were logged: only in meta.json
        meta_b["fences"], meta_b["fence_history"] = ["privileged"], [{"at": "2026-11-20T10:00:00Z", "fences": ["privileged"]}]
        S.write_meta(self.ws, meta_b, "fenced before changes were logged")
        r = S.carry_fences(self.ws, why="every fence decision in one chain", by="Pat Example")
        self.assertEqual((r["sources"], r["lines"]), (2, 2))
        carried = {e["record"]: e for e in R.read_log(self.ws) if e.get("carried")}
        self.assertEqual(carried[ids["a.txt"]]["how"], "when it was taken in")
        self.assertEqual((carried[ids["b.txt"]]["fences"], carried[ids["b.txt"]]["decided_at"]), (["privileged"], "2026-11-20T10:00:00Z"))
        self.assertNotIn(ids["c.txt"], carried, "never fenced: nothing to carry")
        self.assertEqual(S.carry_fences(self.ws, why="again")["lines"], 0, "run again, it writes nothing")
        self.assertEqual(R.verify_log(self.ws), [])

    def test_many_sources_fenced_at_once(self):
        from unittest import mock

        from collator import index

        for name in ("one.md", "two.md", "three.md"):
            (self.base / name).write_text(f"Notes {name}.\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / n for n in ("one.md", "two.md", "three.md")])
        ids = [m["id"] for m in S.list_sources(self.ws)]
        with mock.patch.object(index, "drop", wraps=index.drop) as drop:
            changed = S.set_fences(self.ws, ids, add=["notes"], why="my own notes")
        self.assertEqual((len(changed), drop.call_count), (3, 1), "three sources, one rebuild")
        self.assertEqual(sum(1 for e in R.read_log(self.ws) if e["op"] == "source_fence"), 3)

    def test_in_prefers_an_exact_name(self):
        for name, text in (("STATE.md", "The house is listed.\n"), ("STATE_Archive.md", "The house was listed in 2025.\n")):
            (self.base / name).write_text(text, encoding="utf-8")
        S.add_paths(self.ws, [self.base / "STATE.md", self.base / "STATE_Archive.md"], fences=["notes"])
        exact = IT.sources_named(self.ws, ["STATE"])
        self.assertEqual([S.load_meta(self.ws, s)["original_name"] for s in exact], ["STATE.md"])
        self.assertEqual(len(IT.sources_named(self.ws, ["STATE_Arch"])), 1)


if __name__ == "__main__":
    unittest.main()
