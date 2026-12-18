"""The rules for AI assistants, the fences in code, the tool server, and local-model suggestions, under
both profiles. Nothing here reaches a real model or the internet: the model is a made-up server on
this computer."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collator import ROOT
from collator import mcp
from collator import records as R
from collator import sources as S
from collator import suggest as SG
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI, not out of search


def quiet(argv, env=None):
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


class AssistantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\nBring the blue backpack.\n", encoding="utf-8")
        (self.base / "kid.txt").write_text("Notes about the child at school.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
        kid = S.add_paths(ws, [self.base / "kid.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
        return ws, order, kid

    def test_rules_are_written_and_kept_current(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, order, kid = self.fill(profile)
                agents = (ws.root / "AGENTS.md").read_text()
                self.assertIn("Verify before you assert", agents)
                self.assertIn(profile, agents)
                self.assertEqual((ws.root / "CLAUDE.md").read_text().strip(), "@AGENTS.md")
                settings = json.loads((ws.root / ".claude" / "settings.json").read_text())
                self.assertEqual(settings["env"], {"COLLATOR_ASSISTANT": "1", "COLLATOR_BY": "assistant"})
                self.assertIn(f"Read(./sources/{kid}/**)", settings["permissions"]["deny"])
                self.assertNotIn(f"Read(./sources/{order}/**)", settings["permissions"]["deny"])
                S.set_fences(ws, kid, remove=[AI_FENCE[profile]])
                settings = json.loads((ws.root / ".claude" / "settings.json").read_text())
                self.assertNotIn(f"Read(./sources/{kid}/**)", settings["permissions"]["deny"], "fence changes rewrite the settings")

    def test_fences_hold_in_code_for_an_assistant(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, order, kid = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = quiet(["find", "child", *w])
                self.assertIn("kid.txt", out, "the person can search it")
                code, out = quiet(["find", "child", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("kid.txt", out, "an assistant cannot")
                self.assertIn("1 fenced source kept out of search", out)
                for mark in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID"):
                    code, out = quiet(["find", "child", *w], {mark: "1"})
                    self.assertNotIn("kid.txt", out, f"{mark}: an assistant's shell is assistant mode")
                    code, out = quiet(["show", kid, "--include-fenced", *w], {mark: "1"})
                    self.assertNotIn("Notes about the child", out)
                code, out = quiet(["show", kid, "--include-fenced", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("Notes about the child", out)
                self.assertIn("fenced from AI", out)
                code, out = quiet(["private", "add", "Robin", *w])
                code, out = quiet(["private", "list", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("Robin", out)
                code, out = quiet(["timeline", "--include-fenced", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 2)
                rtype, values = ("event", ["--set", "date=2026-03-03", "--set", "what=Child at school"]) if profile == "court-matter" \
                    else ("statement", ["--set", "said=Child at school", "--set", "recorded_on=2026-03-03"])
                quiet(["record", "add", rtype, *values, "--quote", "Notes about the child at school.", "--at", f"{kid}#l1", "--why", "notes", *w])
                code, out = quiet(["record", "show", "rec-0001", *w], {"COLLATOR_ASSISTANT": "1", "COLLATOR_BY": "assistant"})
                self.assertNotIn("Notes about the child", out)
                self.assertNotIn("Child at school", out, "a record quoting a source fenced from AI is not shown at all")
                self.assertIn("fenced from AI", out)
                code, out = quiet(["records", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("Child at school", out)
                self.assertIn("1 record(s) fenced from AI are left out", out)
                code, out = quiet(["records", *w])
                self.assertIn("Child at school", out, "the person sees it, marked")
                self.assertIn(f"[fenced: {AI_FENCE[profile]}]", out)
                # A record fenced by itself, from memory, with no quote to carry a source's fence
                rtype, values = ("event", ["--set", "date=2026-03-04", "--set", "what=Pickup changed for the child"]) \
                    if profile == "court-matter" else ("statement", ["--set", "said=Pickup changed for the child", "--set", "recorded_on=2026-03-04"])
                quiet(["record", "add", rtype, *values, "--recalled", "--fence", AI_FENCE[profile], "--why", "from memory", *w])
                code, out = quiet(["records", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertIn("2 record(s) fenced from AI are left out", out)
                code, out = quiet(["find", "child", *w])
                self.assertIn("Records:", out, "the person finds records too")
                code, out = quiet(["find", "child", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("rec-000", out, "an assistant finds neither record")

    def test_changes_made_by_an_assistant_say_so(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, order, kid = self.fill(profile)
                rtype, values = ("event", ["--set", "date=2026-03-03", "--set", "what=Hearing moved"]) if profile == "court-matter" \
                    else ("statement", ["--set", "said=Hearing moved", "--set", "recorded_on=2026-03-03"])
                quiet(["record", "add", rtype, *values, "--why", "test", "--recalled", "-w", str(ws.root)], {"COLLATOR_BY": "assistant"})
                code, out = quiet(["log", "-w", str(ws.root)])
                self.assertIn(" assistant ", out)


class ToolServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "kid.txt").write_text("Notes about the child at school.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def talk(self, ws, messages):
        out = io.StringIO()
        mcp.serve(ws, io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_tools_with_fences_in_code(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                kid = S.add_paths(ws, [self.base / "kid.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                rtype, a, b = ("event", {"date": "2026-03-03", "what": "Child at school"}, {"date": "2026-03-03", "what": "Hearing moved"}) \
                    if profile == "court-matter" else ("statement", {"said": "Child at school", "recorded_on": "2026-03-03"},
                                                       {"said": "Hearing moved", "recorded_on": "2026-03-03"})
                R.create(ws, rtype, a, [("Notes about the child at school.", f"{kid}#l1")], why="test")
                R.create(ws, rtype, b, [("The hearing was moved to March 3, 2026.", f"{order}#l1")], why="test")

                def call(i, name, args):
                    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}

                replies = self.talk(ws, [
                    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    call(3, "find", {"query": "hearing"}),
                    call(4, "find", {"query": "child"}),
                    call(5, "show", {"locator": f"{order}#l1"}),
                    call(6, "show", {"locator": kid}),
                    call(7, "check_quote", {"quote": "Notes about the child", "locator": kid}),
                    call(8, "check_quote", {"quote": "The hearing was moved", "locator": order}),
                    call(9, "status", {}),
                    call(10, "find", {}),
                    {"jsonrpc": "2.0", "id": 11, "method": "no/such"},
                    call(12, "records", {}),
                    call(13, "record", {"id": "rec-0001"}),
                    call(14, "record", {"id": "rec-0002"}),
                    call(15, "map", {"item": "rec-0002"}),
                    call(16, "map", {}),
                    call(17, "map", {"item": kid}),
                ])
                by_id = {r["id"]: r for r in replies}
                self.assertEqual(len(replies), 17, "a notification gets no reply")
                self.assertEqual(by_id[1]["result"]["protocolVersion"], "2025-06-18")
                self.assertEqual({t["name"] for t in by_id[2]["result"]["tools"]}, {"find", "show", "records", "record", "related", "trace", "map", "check_quote", "verify_claims", "status", "lookup", "documents", "item", "brief", "coverage", "deadlines", "leave_note", "needs"})
                text = lambda i: by_id[i]["result"]["content"][0]["text"]  # noqa: E731
                self.assertIn("The hearing was moved", text(3))
                self.assertNotIn("child", text(4).split("\n")[0])
                self.assertIn("The hearing was moved", text(5))
                self.assertTrue(by_id[6]["result"]["isError"])
                self.assertNotIn("Notes about", text(6))
                self.assertTrue(by_id[7]["result"]["isError"], "no checking quotes against a fenced source")
                self.assertIn("found word for word", text(8))
                self.assertIn("fenced and left out", text(9))
                self.assertTrue(by_id[10]["result"]["isError"])
                self.assertEqual(by_id[11]["error"]["code"], -32601)
                self.assertIn("order.txt", text(15), "an item's chain, back to its file")
                self.assertIn("Fenced here, counted and not shown", text(16))
                self.assertNotIn("kid.txt", text(16))
                self.assertNotIn("child", text(16).lower())
                self.assertTrue(by_id[17]["result"]["isError"], "no map of a fenced item")
                self.assertNotIn("Child at school", text(12))
                self.assertIn("Hearing moved", text(12))
                self.assertIn("1 record(s) fenced from AI are left out", text(12))
                self.assertTrue(by_id[13]["result"]["isError"])
                self.assertNotIn("Child at school", text(13))
                self.assertIn("Hearing moved", text(14))

    def test_standard_output_holds_only_protocol(self):
        ws = W.init(self.base / "proc", "court-matter")
        S.add_paths(ws, [self.base / "order.txt"])
        launcher = "import sys; sys.path.insert(0, sys.argv[1]); from collator.cli import main; raise SystemExit(main(sys.argv[2:]))"
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "find", "arguments": {"query": "hearing"}}},
        ]
        proc = subprocess.run([sys.executable, "-c", launcher, str(ROOT), "mcp", "-w", str(ws.root)],
                              input="\n".join(json.dumps(m) for m in messages) + "\n", capture_output=True, text=True,
                              env=dict(os.environ), timeout=60)
        lines = proc.stdout.splitlines()
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertEqual(json.loads(line)["jsonrpc"], "2.0")


class FakeModel:
    """An OpenAI-compatible server on this computer that answers with made-up suggestions."""

    def __init__(self, content: str):
        content_holder = {"content": content, "asked": []}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._json({"data": [{"id": "made-up-model"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                content_holder["asked"].append(body)
                self._json({"choices": [{"message": {"content": content_holder["content"]}}]})

        self.state = content_holder
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()


class SuggestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("ORDER\nThe hearing was moved to March 3, 2026.\nThe school form is due March 9, 2026.\n", encoding="utf-8")
        (self.base / "kid.txt").write_text("Notes about the child at school.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_suggestions_are_checked(self):
        replies = {
            "court-matter": ("event", {"records": [
                {"fields": {"date": "2026-03-03", "what": "Hearing moved"}, "quote": "The hearing was moved to March 3, 2026."},
                {"fields": {"date": "2026-03-10", "what": "Hearing held"}, "quote": "The hearing was held on March 10, 2026."},
                {"fields": {"what": "No date"}, "quote": "The school form is due March 9, 2026."},
            ]}),
            "research-archive": ("statement", {"records": [
                {"fields": {"said": "Hearing moved", "recorded_on": "2026-03-03"}, "quote": "The hearing was moved to March 3, 2026."},
                {"fields": {"said": "Something invented"}, "quote": "Words the passage never had."},
                {"fields": {"recorded_on": "2026"}, "quote": "The school form is due March 9, 2026."},
            ]}),
        }
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                sid = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype, reply = replies[profile]
                model = FakeModel("```json\n" + json.dumps(reply) + "\n```")
                try:
                    found = SG.suggest(ws, sid, rtype, url=model.url)
                finally:
                    model.close()
                self.assertEqual([s["holds"] for s in found], [True, False, False])
                self.assertEqual(found[0]["check"]["result"], "found")
                self.assertEqual(found[1]["check"]["result"], "not-found", "an invented quote does not hold up")
                self.assertTrue(found[2]["problems"], "a missing required field does not hold up")
                self.assertEqual(found[0]["model"], "made-up-model")
                self.assertIn("ORDER", model.state["asked"][0]["messages"][1]["content"])
                self.assertIn("collator record add", SG.command_for(rtype, found[0], "made-up-model"))

    def test_local_model_calls_ignore_environment_proxies(self):
        denied = []

        class Denied(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _deny(self):
                denied.append(self.path)
                self.send_response(500)
                self.end_headers()

            do_GET = do_POST = _deny

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._json({"data": [{"id": "made-up-chat", "type": "llm", "state": "loaded"},
                                     {"id": "made-up-embed", "type": "embeddings", "state": "loaded"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if "input" in body:
                    self._json({"data": [{"index": i, "embedding": [1.0, 0.0]} for i, _ in enumerate(body["input"])]})
                else:
                    self._json({"choices": [{"message": {"content": '{"records": []}'}}]})

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Denied)
        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        for server in (proxy, model):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"
        model_url = f"http://127.0.0.1:{model.server_address[1]}/v1"
        try:
            ws = W.init(self.base / "proxy", "court-matter")
            sid = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
            from collator import ask as A
            from collator import meaning as M

            with patch.dict(os.environ, {"http_proxy": proxy_url, "https_proxy": proxy_url}):
                os.environ.pop("no_proxy", None)
                os.environ.pop("NO_PROXY", None)
                self.assertEqual(SG.suggest(ws, sid, "event", url=model_url), [])
                self.assertEqual(M.refresh(ws, url=model_url)["passages_sent"], 1)
                self.assertEqual(A.ask(ws, "When was the hearing moved?", url=model_url)["answer"], '{"records": []}')
            self.assertEqual(denied, [], "no local model request may reach an environment proxy")
        finally:
            proxy.shutdown()
            model.shutdown()
            proxy.server_close()
            model.server_close()

    def test_fenced_and_remote_are_refused(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"refuse-{profile}", profile)
                kid = S.add_paths(ws, [self.base / "kid.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                sid = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype = "event" if profile == "court-matter" else "statement"
                model = FakeModel('{"records": []}')
                try:
                    with self.assertRaises(SG.SuggestError):
                        SG.suggest(ws, kid, rtype, url=model.url)
                    self.assertEqual(model.state["asked"], [], "nothing from a fenced source is sent")
                finally:
                    model.close()
                with self.assertRaises(SG.SuggestError):
                    SG.suggest(ws, sid, rtype, url="https://api.example.test/v1")


if __name__ == "__main__":
    unittest.main()
