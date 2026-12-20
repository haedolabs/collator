"""The person's notes are read whole or at a place, by the person and by an assistant, marked never evidence,
and a quote found only in one still verifies nothing. Every other fence keeps its gate. Under both profiles,
on made-up files."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import mcp
from collator import records as R
from collator import sources as S
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI, not out of search
NOTE = "Working note for the invented hearing.\nAsk about the blue folder.\nCheck the March list.\n"
ASSISTANT = {"COLLATOR_ASSISTANT": "1"}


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


class NoteReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "note.md").write_text(NOTE, encoding="utf-8")
        (self.base / "kept.txt").write_text("An invented line kept from AI.\n", encoding="utf-8")
        (self.base / "sealed.txt").write_text("An invented sealed line.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        note = S.add_paths(ws, [self.base / "note.md"], fences=["notes"]).added[0]["id"]
        kept = S.add_paths(ws, [self.base / "kept.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
        sealed = S.add_paths(ws, [self.base / "sealed.txt"], fences=[fence_for_index(ws.profile)]).added[0]["id"]
        return ws, note, kept, sealed

    def test_a_note_is_read_whole_or_at_a_place_and_marked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, note, _, _ = self.fill(profile)
                w = ["-w", str(ws.root)]
                for who, env in (("person", {}), ("assistant", ASSISTANT)):
                    code, out = run(["show", note, *w], env)
                    self.assertEqual(code, 0, out)
                    for line in NOTE.splitlines():
                        self.assertIn(line, out, f"{who}: the whole note, without --include-fenced")
                    self.assertIn("notes: never evidence", out.splitlines()[0], f"{who}: marked where it starts")
                    self.assertIn("does not verify a record", out.splitlines()[-1])
                    code, out = run(["show", f"{note}#l2", *w], env)
                    self.assertIn("Ask about the blue folder.", out)
                    self.assertNotIn("Check the March list.", out, "one line")
                    code, out = run(["show", f"{note}#l2-3", "--json", *w], env)
                    shown = json.loads(out)
                    self.assertEqual([line["place"] for line in shown["lines"]], [f"{note}#l2", f"{note}#l3"])
                    self.assertEqual((shown["fences"], shown["never_evidence"]), (["notes"], True))

    def test_every_other_fence_keeps_its_gate(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _, kept, sealed = self.fill(profile)
                w = ["-w", str(ws.root)]
                for source, words in ((kept, "kept from AI"), (sealed, "sealed line")):
                    code, out = run(["show", source, *w])
                    self.assertNotIn(words, out)
                    self.assertIn("--include-fenced", out)
                    code, out = run(["show", source, "--include-fenced", *w])
                    self.assertIn(words, out, "the person reads it on purpose")
                    self.assertNotIn("never evidence", out)
                    code, out = run(["show", source, "--include-fenced", "--json", *w])
                    self.assertFalse(json.loads(out)["never_evidence"])
                    code, out = run(["show", source, "--include-fenced", *w], ASSISTANT)
                    self.assertNotIn(words, out)
                    self.assertIn("fenced from AI", out, "assistant mode refuses what is fenced from AI, flag or not")

    def test_a_note_kept_from_ai_is_refused_to_an_assistant(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, note, _, _ = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = run(["fences", "notes", "--block", "ai", "--why", "Keep the invented notes from assistants", *w])
                self.assertEqual(code, 0, out)
                code, out = run(["show", note, "--include-fenced", *w], ASSISTANT)
                self.assertNotIn("blue folder", out)
                self.assertIn("fenced from AI", out)
                code, out = run(["show", note, *w])
                self.assertNotIn("blue folder", out, "a note kept from more than evidence keeps the gate")
                code, out = run(["show", note, "--include-fenced", *w])
                self.assertIn("blue folder", out)

    def test_a_fence_the_person_opened_to_everything_holds_nothing_back(self):
        """A fence holds text back from a reader by what it keeps out. One the person has opened to search, local
        models, assistants, and exports is a mark and no gate, as in search; it is not evidence-only, so it is
        not marked never evidence. An unknown label is held, since nothing says what it keeps out."""
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _, kept, _ = self.fill(profile)
                w = ["-w", str(ws.root)]
                label = AI_FENCE[profile]
                self.assertEqual(ws.profile.held_from_reading([label, "notes"]), [label])
                self.assertEqual(ws.profile.held_from_reading(["notes", "no-such-fence"]), ["no-such-fence"])
                W.set_fence_policy(ws.root, label, [])
                ws = W.open_workspace(ws.root)
                self.assertEqual(ws.profile.held_from_reading([label, "notes"]), [])
                for env in ({}, ASSISTANT):
                    code, out = run(["show", kept, *w], env)
                    self.assertIn("kept from AI", out)
                    self.assertNotIn("never evidence", out)
                shown = mcp.call(ws, "show", {"locator": kept})
                self.assertIn("kept from AI", shown)
                # Closed again, the gate is back for the person and for the tool server.
                W.set_fence_policy(ws.root, label, ["ai"])
                ws = W.open_workspace(ws.root)
                code, out = run(["show", kept, *w])
                self.assertNotIn("kept from AI", out)
                with self.assertRaises(Exception):
                    mcp.call(ws, "show", {"locator": kept})

    def test_the_rules_written_for_assistants_say_how_a_note_is_read(self):
        from collator import rules

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _, _, _ = self.fill(profile)
                text = rules.agents_md(ws)
                self.assertIn("The person's notes are the exception", text)
                self.assertIn("never cite a note as proof", text)

    def test_a_quote_found_only_in_a_note_verifies_nothing(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, note, _, _ = self.fill(profile)
                rtype, fields = ("event", {"date": "2026-03-03", "what": "Blue folder"}) if profile == "court-matter" \
                    else ("statement", {"said": "Blue folder", "recorded_on": "2026-03-03"})
                rec = R.create(ws, rtype, fields, [("Ask about the blue folder.", f"{note}#l2")], why="Invented citation of a note")
                self.assertNotEqual(R.replay(ws)[rec["id"]]["status"], "verified")

    def test_each_fence_is_stated_for_other_tools(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _, _, _ = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = run(["fences", "--json", *w])
                stated = json.loads(out)
                self.assertEqual({k: v["keeps_out"] for k, v in stated.items()},
                                 {k: sorted(v["keeps_out"]) for k, v in ws.profile.fences.items()})
                self.assertEqual(stated["notes"]["keeps_out"], ["evidence"])
                run(["fences", "notes", "--block", "ai", "--why", "Keep the invented notes from assistants", *w])
                code, out = run(["fences", "notes", "--json", *w])
                self.assertEqual(json.loads(out)["notes"]["keeps_out"], ["ai", "evidence"], "the policy as it now stands")

    def test_the_tool_server_shows_a_note_marked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, note, kept, sealed = self.fill(profile)

                def call(i, args):
                    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "show", "arguments": args}}

                out = io.StringIO()
                messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                            call(2, {"locator": note}), call(3, {"locator": f"{note}#l2"}),
                            call(4, {"locator": kept}), call(5, {"locator": sealed})]
                mcp.serve(ws, io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
                by_id = {r["id"]: r["result"] for r in map(json.loads, out.getvalue().splitlines())}
                whole, line = by_id[2]["content"][0]["text"], by_id[3]["content"][0]["text"]
                self.assertTrue(all(text in whole for text in NOTE.splitlines()))
                self.assertIn("notes: never evidence", whole.splitlines()[0])
                self.assertIn("blue folder", line)
                self.assertNotIn("March", line)
                for i, words in ((4, "kept from AI"), (5, "sealed line")):
                    self.assertTrue(by_id[i]["isError"])
                    self.assertNotIn(words, by_id[i]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
