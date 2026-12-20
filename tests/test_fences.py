"""Fences as switches: health is searchable by the person and marked, kept from AI and exports until the
person allows it, and only the person changes that, with a reason kept in the change log."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from collator import records as R
from collator import sources as S
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache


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


class FenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.letter = self.base / "clinic-letter.txt"
        self.letter.write_text("The clinic confirmed the appointment on Tuesday morning.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_health_is_searchable_marked_and_switchable(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                w = ["-w", str(ws.root)]
                S.add_paths(ws, [self.letter], fences=["health"])
                code, out = run(["find", "clinic appointment", *w])
                self.assertIn("clinic-letter.txt", out, "health is searchable by the person")
                self.assertIn("[health]", out, "and marked as health")
                code, out = run(["find", "clinic appointment", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("clinic-letter.txt", out, "an assistant does not see it until it is allowed")
                code, out = run(["fences", "health", "--allow", "ai", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotEqual(code, 0, "an assistant cannot open a fence")
                self.assertNotEqual(run(["fences", "health", "--allow", "ai", *w])[0], 0, "a reason is required")
                code, out = run(["fences", "health", "--allow", "ai", "--why", "my own assistant reads it", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("health: searchable and marked; kept out of local models, exports", out)
                code, out = run(["find", "clinic appointment", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertIn("clinic-letter.txt", out)
                self.assertIn("[health]", out)
                entry = [e for e in R.read_log(ws) if e["op"] == "fence_policy"][-1]
                self.assertEqual((entry["keeps_out"], entry["why"]), (["export", "local"], "my own assistant reads it"))
                code, out = run(["fences", "health", "--block", "index", "--block", "ai", "--why", "back out of search", *w])
                self.assertEqual(code, 0, out)
                code, out = run(["find", "clinic appointment", *w])
                self.assertNotIn("clinic-letter.txt", out, "kept out of search again, at once")
                self.assertEqual(R.verify_log(ws), [])
                code, out = run(["fences", *w])
                self.assertIn("health: kept out of search, local models, AI assistants, exports", out)

    def test_the_names_before_collator_still_work(self):
        ws = W.init(self.base / "old-names", "court-matter")
        S.add_paths(ws, [self.letter], fences=["health"])
        code, out = run(["find", "clinic appointment", "-w", str(ws.root)], {"EE_ASSISTANT": "1"})
        self.assertNotIn("clinic-letter.txt", out, "EE_ASSISTANT still puts the commands in assistant mode")

    def test_asymmetric_fence_policies_hold_across_suggest_ask_mcp_and_rules(self):
        from collator import ask as A
        from collator import kernel, mcp, rules
        from collator import suggest as SG

        ws = W.init(self.base / "asym", "court-matter")
        sid = S.add_paths(ws, [self.letter], fences=["health"]).added[0]["id"]
        # Allow local, keep out AI: local person works, remote & assistant stay blocked.
        W.set_fence_policy(ws.root, "health", ["ai", "export"])
        ws = W.open_workspace(ws.root)
        self.assertTrue(kernel.execute(ws, "trace", {"item": sid}, "local")["ok"])
        self.assertFalse(kernel.execute(ws, "trace", {"item": sid}, "ai")["ok"])
        with self.assertRaises(SG.SuggestError):
            SG.suggest(ws, sid, "event", url="https://remote.example/v1", allow_remote=True, model="made-up")
        # Allow AI, keep out local: local MCP deadlines/brief/needs refuse, and assistant+local ask blocks it.
        W.set_fence_policy(ws.root, "health", ["local", "export"])
        ws = W.open_workspace(ws.root)
        for tool, args in (("deadlines", {"days": 14}), ("brief", {}), ("needs", {})):
            with self.assertRaises(kernel.Refused):
                mcp.call(ws, tool, args, boundary="local")
        saved = os.environ.get("COLLATOR_ASSISTANT")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        try:
            self.assertEqual(A.gather(ws, "clinic appointment"), [])
        finally:
            if saved is None:
                os.environ.pop("COLLATOR_ASSISTANT", None)
            else:
                os.environ["COLLATOR_ASSISTANT"] = saved
        # Record-only AI fence still emits Read deny rules in claude_settings.
        rec_ws = W.init(self.base / "rec-fence", "court-matter")
        R.create(rec_ws, "event", {"date": "2026-03-03", "what": "Invented fenced event"}, fences=["minor"], why="test")
        deny = rules.claude_settings(rec_ws)["permissions"]["deny"]
        self.assertIn("Read(./records/log.jsonl)", deny)
        self.assertIn("Read(./asks/**)", deny)

    def test_unknown_fence_label_fails_closed_across_cli_store_rules_and_index(self):
        import json
        from collator import index as I
        from collator import rules, store

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"unknown-{profile}", profile)
                w = ["-w", str(ws.root)]
                open_doc = self.base / f"open-{profile}.txt"
                open_doc.write_text("Ordinary open line.\n", encoding="utf-8")
                unk_doc = self.base / f"plugin-secret-{profile}.txt"
                unk_doc.write_text("SECRET_BODY_FROM_UNKNOWN_FENCE_999 PAYLOAD_CANARY_777\n", encoding="utf-8")
                unk_bin = self.base / f"plugin-scan-{profile}.bin"
                unk_bin.write_bytes(b"\x00\x01\x02\xff\xfe" * 40)

                S.add_paths(ws, [open_doc])
                unk_sid = S.add_paths(ws, [unk_doc]).added[0]["id"]
                bin_sid = S.add_paths(ws, [unk_bin]).added[0]["id"]
                rtype, fields = (
                    ("event", {"date": "2026-03-03", "what": "UNKNOWN_FENCE_RECORD_CANARY"})
                    if profile == "court-matter"
                    else ("statement", {"recorded_on": "2026-03-03", "said": "UNKNOWN_FENCE_RECORD_CANARY"})
                )
                rec = R.create(ws, rtype, fields, [("SECRET_BODY_FROM_UNKNOWN_FENCE_999", f"{unk_sid}#l1")], why="invented")

                # Assign an unknown fence label (e.g. from an uninstalled package) and rebuild store.
                for sid in (unk_sid, bin_sid):
                    meta = S.load_meta(ws, sid)
                    meta["fences"] = ["removed_plugin_fence"]
                    S.write_meta(ws, meta, "simulated removed plugin fence")
                store.rebuild(ws)

                self.assertTrue(rules.fenced_from_ai(ws, S.load_meta(ws, unk_sid)))
                self.assertTrue(R.kept_out(ws, store.get_record(ws, rec["id"]), "ai"))
                con = store.connect(ws)
                try:
                    self.assertEqual(con.execute("select ai_hidden, local_hidden from sources where id = ?", (unk_sid,)).fetchone(), (1, 1))
                    self.assertEqual(con.execute("select ai_hidden, local_hidden from sources where id = ?", (bin_sid,)).fetchone(), (1, 1))
                    self.assertEqual(con.execute("select ai_hidden, local_hidden from record_units where record_id = ?", (rec["id"],)).fetchone(), (1, 1))
                finally:
                    con.close()

                _, cov = I.search_coverage(ws, exclude_ai=True)
                self.assertEqual((cov["fenced"], cov["unreadable"]), (2, []))

                env = {"COLLATOR_ASSISTANT": "1"}
                # 1. collator show --include-fenced blocks unknown-fenced source identically to missing source.
                c_unk, out_unk = run(["show", unk_sid, "--include-fenced", *w], env)
                c_miss, out_miss = run(["show", "src-000000000000", "--include-fenced", *w], env)
                self.assertEqual((c_unk, c_miss), (2, 2))
                self.assertEqual(out_unk.replace(unk_sid, "SID"), out_miss.replace("src-000000000000", "SID"))
                self.assertNotIn("SECRET_BODY_FROM_UNKNOWN_FENCE_999", out_unk)

                # 2. collator find hides both unknown-fenced passage and unknown-fenced record.
                code, out = run(["find", "SECRET_BODY_FROM_UNKNOWN_FENCE_999", *w], env)
                self.assertEqual(code, 0, out)
                self.assertIn("No match for", out)
                self.assertIn("2 fenced sources kept out of search", out)
                self.assertNotIn("PAYLOAD_CANARY_777", out)
                self.assertNotIn(unk_doc.name, out)
                self.assertNotIn(unk_sid, out)
                self.assertNotIn("removed_plugin_fence", out)
                code, out = run(["find", "UNKNOWN_FENCE_RECORD_CANARY", *w], env)
                self.assertEqual(code, 0, out)
                self.assertIn("No match for", out)
                self.assertNotIn(rec["id"], out)

                # 3. collator sources and collator status withhold unknown-fenced filenames and fence label.
                code, out = run(["sources", *w], env)
                self.assertEqual(code, 0, out)
                self.assertNotIn(unk_doc.name, out)
                self.assertNotIn(unk_bin.name, out)
                self.assertNotIn("removed_plugin_fence", out)
                self.assertIn("2 sources fenced from AI are not listed", out)

                code, out = run(["status", *w], env)
                self.assertEqual(code, 0, out)
                self.assertNotIn(unk_bin.name, out)
                self.assertNotIn("removed_plugin_fence", out)
                self.assertIn("1 file fenced from AI, counted and not named", out)

                code, js = run(["status", "--json", *w], env)
                self.assertEqual(code, 0, js)
                st_data = json.loads(js)
                self.assertEqual(st_data["not_fully_read"], [])
                self.assertEqual(st_data["not_fully_read_fenced"], 1)
                self.assertEqual(st_data["fenced_from_ai"]["sources"], 2)
                self.assertNotIn("removed_plugin_fence", js)

    def test_undefined_labels_and_resolution_failures_close_derived_citation_receipt_and_map_paths(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        from collator import citations as C
        from collator import derived as D
        from collator import graph as G
        from collator import receipts as RC

        ws = W.init(self.base / "unknown-derived-citation-receipt-map", "research-archive")
        source = self.base / "unknown-number.txt"
        source.write_text("21\n", encoding="utf-8")
        sid = S.add_paths(ws, [source]).added[0]["id"]
        meta = S.load_meta(ws, sid)
        meta["fences"] = ["removed_plugin_fence"]
        S.write_meta(ws, meta, "simulate an uninstalled package fence")

        result = D.add(ws, "unknown_double", f"[{sid}#l1] * 2", "Unknown fence double", why="invented")
        self.assertEqual(str(result.value), "42")
        for boundary in ("ai", "local", "export"):
            self.assertTrue(D.kept_from(ws, result, boundary), boundary)
            self.assertTrue(RC.kept_out(ws, {"files": [{"id": sid}]}, boundary), boundary)
        self.assertFalse(D.kept_from(ws, result, "index"))
        self.assertFalse(D.kept_from(ws, result, "evidence"))

        self.assertTrue(C.fenced_item(ws, sid))
        self.assertFalse(C.fenced_item(ws, "src-000000000000"))
        with patch("collator.relations.fences_of", side_effect=ValueError("damaged fence resolution")):
            self.assertTrue(C.fenced_item(ws, sid))

        reader = G.Reader(ws, keep_out=("ai",))
        try:
            self.assertTrue(reader.hidden_from(sid, ("ai",)))
            self.assertFalse(reader.hidden_from("src-000000000000", ("ai",)))
            with patch.object(reader, "fences", side_effect=ValueError("damaged fence resolution")):
                self.assertTrue(reader.hidden_from(sid, ("ai",)))
        finally:
            reader.close()

        unknown = C.Citation("marker", "[probe]", 0, 0, 7, "invented", "probe", item=sid)
        missing = C.Citation("marker", "[probe]", 0, 0, 7, "invented", "probe", level="stop")
        draft = SimpleNamespace(options={"for_assistant": True}, withheld=None)
        C.withhold(ws, draft, [unknown, missing])
        for citation in (unknown, missing):
            self.assertEqual((citation.item, citation.places, citation.level, citation.how),
                             (None, [], "check", C.FENCED_HOW))
            self.assertTrue(citation.fenced)

    def test_a_whole_workspace_is_unfenced_and_fenced_again_only_by_the_person(self):
        import json

        search_fence = {"court-matter": "privileged", "research-archive": "restricted"}
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"open-{profile}", profile)
                w = ["-w", str(ws.root)]
                memo = self.base / f"memo-{profile}.txt"
                memo.write_text("The invented memo names the orchard gate.\n", encoding="utf-8")
                S.add_paths(ws, [self.letter], fences=["health"])
                S.add_paths(ws, [memo], fences=[search_fence[profile]])
                code, out = run(["fences", "health", "--allow", "local", "--why", "my own local model reads it", *w])
                self.assertEqual(code, 0, out)
                self.assertNotIn("memo-", run(["find", "orchard gate", *w])[1], "kept out of search before")
                self.assertNotEqual(run(["fences", "--default", "open", *w])[0], 0, "a reason is required")
                code, out = run(["fences", "--default", "open", "health", "--why", "both at once", *w])
                self.assertNotEqual(code, 0, "the workspace's default is set on its own")
                code, out = run(["fences", "--default", "open", "--why", "my own records, read by my own assistant", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("Unfenced workspace", out)
                ws = W.open_workspace(ws.root)
                self.assertTrue(ws.profile.unfenced)
                self.assertEqual(json.loads((ws.root / "workspace.json").read_text())["unfenced"], True)
                for label in ("health", search_fence[profile]):
                    self.assertFalse(any(ws.profile.keeps_out([label], b) for b in ("index", "local", "ai", "export")), label)
                self.assertTrue(ws.profile.keeps_out(["notes"], "evidence"), "a note still never verifies")
                entry = R.read_log(ws)[-1]
                self.assertEqual((entry["op"], entry["record"], entry["default"], entry["was_default"]),
                                 ("fence_policy", "fences:default", "open", "closed"))
                self.assertIn("memo-", run(["find", "orchard gate", *w])[1], "what search kept out is searchable now")
                code, out = run(["find", "clinic appointment", *w])
                self.assertIn("[health]", out, "a fence still marks what it holds")
                code, out = run(["fences", *w])
                self.assertIn("health: marked only", out)
                self.assertIn("open here, though its profile keeps it out of AI assistants, exports", out)
                stated = json.loads(run(["fences", "--json", *w])[1])
                self.assertEqual((stated["health"]["keeps_out"], stated["health"]["opened_by_workspace"]), ([], ["ai", "export"]))
                code, out = run(["status", *w])
                self.assertIn("Marked: health 1", out)
                self.assertIn("Unfenced workspace: fences mark material and keep nothing out (", out)
                data = json.loads(run(["status", "--json", *w])[1])
                self.assertEqual((data["unfenced"], data["closed_fences"], data["fenced_from_ai"]["sources"]), (True, {}, 0))
                self.assertIn("unfenced by the person's choice", run(["brief", *w])[1])
                self.assertIn("Kept out of: nothing", (ws.root / "AGENTS.md").read_text())
                self.assertEqual(run(["fences", "--default", "open", "--why", "again", *w])[1].split(".")[0], "No change")
                # Closed here: one fence keeps one reader out again, and says so.
                code, out = run(["fences", "health", "--block", "ai", "--why", "not this one", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("health: searchable and marked; kept out of AI assistants (closed here)", out)
                ws = W.open_workspace(ws.root)
                self.assertEqual(ws.profile.closed, {"health": ["ai"]})
                self.assertTrue(ws.profile.keeps_out(["health"], "ai"))
                self.assertFalse(ws.profile.keeps_out(["health"], "export"))
                self.assertEqual(R.read_log(ws)[-1]["closed_here"], ["ai"])
                self.assertIn("except health closed to AI assistants", run(["status", *w])[1])
                self.assertNotIn("clinic-letter.txt", run(["find", "clinic appointment", *w], {"COLLATOR_ASSISTANT": "1"})[1])
                # Fenced again: every fence keeps out what it did, the person's earlier change included.
                code, out = run(["fences", "--default", "closed", "--why", "back to the profile", *w])
                self.assertEqual(code, 0, out)
                ws = W.open_workspace(ws.root)
                self.assertFalse(ws.profile.unfenced)
                self.assertEqual(ws.profile.fences["health"]["keeps_out"], ["ai", "export"])
                self.assertTrue(ws.profile.keeps_out([search_fence[profile]], "index"))
                self.assertNotIn("memo-", run(["find", "orchard gate", *w])[1], "out of search again, at once")
                self.assertNotIn("Unfenced", run(["status", *w])[1])
                self.assertEqual(R.verify_log(ws), [])

    def test_a_fence_a_package_brings_is_open_in_an_unfenced_workspace(self):
        import json
        from collator import packages

        ws = W.init(self.base / "package-fence", "research-archive")
        code, out = run(["fences", "--default", "open", "--why", "my own records", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        ws = W.open_workspace(ws.root)
        manifest = self.base / "swatch-package.json"
        manifest.write_text(json.dumps({"schema_version": 2, "id": "swatches", "version": "1", "fence": "swatch",
                                        "capabilities": {"fences": {"swatch": {"description": "Invented swatches.",
                                                                               "keeps_out": ["local", "ai", "export"]}}}}),
                            encoding="utf-8")
        packages.install(ws, manifest)
        self.assertIn("swatch", ws.profile.fences)
        self.assertFalse(ws.profile.keeps_out(["swatch"], "ai"), "the workspace as installed into, not as defined")
        self.assertEqual(ws.profile.opened_boundaries("swatch"), ["local", "ai", "export"])
        self.assertEqual(packages.intake_fences(ws, packages.get(ws, "swatches"), []), ["swatch"], "and it still marks")
        self.assertFalse(W.open_workspace(ws.root).profile.keeps_out(["swatch"], "ai"))

    def test_a_damaged_unfenced_setting_stops_the_workspace_from_opening(self):
        import json

        ws = W.init(self.base / "damaged", "court-matter")
        config = json.loads((ws.root / "workspace.json").read_text())
        for bad in ({"unfenced": "yes"}, {"unfenced": True, "closed_fences": {"health": ["evidence"]}},
                    {"unfenced": True, "closed_fences": ["health"]}):
            with self.subTest(bad=bad):
                (ws.root / "workspace.json").write_text(json.dumps({**config, **bad}), encoding="utf-8")
                with self.assertRaises(W.WorkspaceError):
                    W.open_workspace(ws.root)


if __name__ == "__main__":
    unittest.main()
