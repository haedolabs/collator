"""Ask's security gates: what an assistant's ask may reveal of fenced material, what it searches, what it counts as
given, and what reaches the model. Invented workspaces and made-up model transports only; nothing leaves this computer."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ask as A
from collator import index as I
from collator import rules
from collator import sources as S
from collator import workspace as W
from collator.cli import main

from _helpers import TempCache

URL = "http://127.0.0.1:1235/v1"
GUESS = "the red kite was hidden under the porch"
WRONG = "the blue boat was sunk under the bridge"


def cli(*argv):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return main(list(argv))


def tool_call(name, arguments, call_id="c1"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


class Script:
    """A made-up model: each reply is a message, or a function of the payload; every payload is kept."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.payloads = []

    def __call__(self, url, payload=None):
        if payload is None:
            return {"data": [{"id": "made-up-chat", "type": "llm", "state": "loaded"}]}
        self.payloads.append(json.loads(json.dumps(payload)))
        reply = self.replies.pop(0) if self.replies else {"content": "Nothing more."}
        return {"choices": [{"message": reply(payload) if callable(reply) else reply}]}


class AskSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")
        (self.base / "open.txt").write_text("The hearing was moved to March 3, 2026. A kite was mentioned once.\n", encoding="utf-8")
        (self.base / "secret.txt").write_text(f'Robin told the counselor "{GUESS}" on Friday.\n', encoding="utf-8")
        S.add_paths(self.ws, [self.base / "open.txt"])
        self.secret = S.add_paths(self.ws, [self.base / "secret.txt"], fences=["minor"]).added[0]["id"]
        self.open = next(m["id"] for m in S.list_sources(self.ws) if m["original_name"] == "open.txt")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def assistant(self):
        return patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"})

    # 1. the fenced-quote oracle

    def test_an_assistants_answer_check_cannot_tell_a_true_guess_from_a_false_one(self):
        def shape(guess, cited):
            tail = f" [{self.secret}#l1]" if cited else ""
            out = A.check_answer(self.ws, f'Robin said "{guess}"{tail}.', [])
            return json.loads(json.dumps(out).replace(guess, "GUESS"))

        with self.assistant():
            for cited in (True, False):
                true_guess, false_guess = shape(GUESS, cited), shape(WRONG, cited)
                self.assertEqual(true_guess, false_guess, f"cited={cited}")
                blob = json.dumps(true_guess)
                self.assertNotIn("secret.txt", blob)
                self.assertNotIn("Robin told", blob)
                self.assertNotIn("counselor", blob)

    def test_the_person_still_sees_their_own_check_of_an_answer(self):
        out = A.check_answer(self.ws, f'Robin said "{GUESS}" [{self.secret}#l1].', [])
        self.assertIn("secret.txt", json.dumps(out), "the person's own check names the fenced source")
        wrong = A.check_answer(self.ws, f'Robin said "{WRONG}" [{self.secret}#l1].', [])
        self.assertNotEqual(out[0]["notes"][0], wrong[0]["notes"][0])

    # 2. asks/ is not for an assistant to read

    def test_asks_are_denied_to_an_assistant_when_anything_is_fenced(self):
        deny = rules.claude_settings(self.ws)["permissions"]["deny"]
        self.assertIn("Read(./asks/**)", deny)
        for kept in ("Read(./text/fenced/**)", "Read(./private-terms.txt)", "Read(./notes-left.jsonl)", "Edit(./records/**)",
                     "Edit(./sources/**)", "Edit(./drafts/**)", "Edit(./receipts/**)", "Edit(./workspace.json)",
                     "Edit(./private-terms.txt)", "Edit(./public-terms.txt)", "Read(./records/log.jsonl)",
                     "Read(./drafts/*/check-*)", "Read(./drafts/*/map-*)", "Read(./receipts/**)", "Read(./exports/time-lapse-*)", "Read(./exports/side-by-side-*)", "Read(./exports/.time-lapse-*/**)",
                     f"Read(./sources/{self.secret}/**)"):
            self.assertIn(kept, deny)
        self.assertIn("`asks/`", rules.agents_md(self.ws))
        plain = W.init(self.base / "plain", "court-matter")
        for shut in ("Read(./asks/**)", "Read(./exports/time-lapse-*)", "Read(./exports/side-by-side-*)", "Read(./exports/.time-lapse-*/**)"):
            self.assertNotIn(shut, rules.claude_settings(plain)["permissions"]["deny"])

    # 3. fenced hits do not use up the search's limits

    def test_fenced_hits_do_not_crowd_the_excerpts_out(self):
        for n in range(16):
            (self.base / f"crowd{n}.txt").write_text(f"kite kite kite kite {n}\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / f"crowd{n}.txt" for n in range(16)], fences=["minor"])
        ids = {m["original_name"]: m["id"] for m in S.list_sources(self.ws)}
        for n in range(10):
            cli("record", "add", "event", "--set", f"date=2026-03-{n + 1:02d}", "--set", "what=kite kite kite",
                "--quote", f"kite kite kite kite {n}", "--at", f"{ids[f'crowd{n}.txt']}#l1",
                "--why", "made-up", "-w", str(self.ws.root))
        calls = []
        real_search, real_records = I.search, I.search_records

        def spy_search(ws, query, **kw):
            calls.append(("passages", kw.get("exclude_ai"), kw.get("boundary")))
            return real_search(ws, query, **kw)

        def spy_records(ws, query, **kw):
            calls.append(("records", kw.get("exclude_ai"), kw.get("boundary")))
            return real_records(ws, query, **kw)

        for env, side in (({}, "local"), ({"COLLATOR_ASSISTANT": "1"}, "ai")):
            calls.clear()
            with patch.dict(os.environ, env), patch.object(I, "search", spy_search), patch.object(I, "search_records", spy_records):
                found = A.gather(self.ws, "kite")
            self.assertEqual(sorted(calls), [("passages", True, side), ("records", True, side)])
            passages = [e["address"] for e in found if e["kind"] == "passage"]
            self.assertTrue(any(a.startswith(self.open) for a in passages), f"{side}: the open passage is found past 16 fenced ones")
            for e in found:
                self.assertNotIn("crowd", e["name"])
                self.assertNotIn(self.secret, e["address"])

    # 4. a refused address is never an allowed citation

    def test_a_refused_source_is_not_an_allowed_citation(self):
        ask = Script({"content": "", "tool_calls": [tool_call("show", json.dumps({"locator": f"{self.secret}#l1"}))]},
                     {"content": f"Robin said it [{self.secret}#l1]."})
        r = A.ask_with_tools(self.ws, "What did Robin say?", url=URL, model="made-up-chat", transport=ask)
        refused = ask.payloads[1]["messages"][-1]["content"]
        self.assertTrue(refused.startswith("Refused:"), refused)
        self.assertIn(self.secret, refused)
        self.assertNotIn(self.secret, [e["address"].split("#")[0] for e in r["excerpts"]])
        self.assertTrue(any("not among the excerpts given" in n for n in r["sentences"][0]["notes"]), r["sentences"][0]["notes"])

    def test_a_missing_argument_and_an_unknown_tool_give_no_address(self):
        ask = Script({"content": "", "tool_calls": [tool_call("show", "{}", "a"), tool_call(f"{self.open}#l1", "{}", "b")]},
                     {"content": f"It was moved [{self.open}#l1]."})
        r = A.ask_with_tools(self.ws, "When was it moved?", url=URL, model="made-up-chat", transport=ask)
        self.assertEqual(r["excerpts"], [])
        self.assertTrue(any("not among the excerpts given" in n for n in r["sentences"][0]["notes"]))

    # 5. a long find result keeps its coverage line

    def test_a_long_find_result_keeps_what_the_search_covered(self):
        for n in range(15):
            (self.base / f"long{n}.txt").write_text(("kite " * 240) + f"{n}\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / f"long{n}.txt" for n in range(15)])
        ask = Script({"content": "", "tool_calls": [tool_call("find", json.dumps({"query": "kite"}))]}, {"content": "Done."})
        A.ask_with_tools(self.ws, "Where is the kite?", url=URL, model="made-up-chat", transport=ask)
        from collator import mcp

        full = mcp.call(self.ws, "find", {"query": "kite"}, boundary="local")
        self.assertGreater(len(full), A.TOOL_RESULT_CHARS, "the invented result must be long enough to be cut")
        cut = ask.payloads[1]["messages"][-1]["content"]
        self.assertLessEqual(len(cut), A.TOOL_RESULT_CHARS)
        self.assertEqual(cut.splitlines()[-1], full.splitlines()[-1])
        self.assertTrue(cut.splitlines()[-1].startswith("Searched "))
        self.assertIn("An empty search covers only what could be read.", cut)

    def test_results_that_fit_or_are_not_finds_are_cut_as_before(self):
        self.assertEqual(A._fit_result("find", "a\nSearched 1 of 1 sources."), "a\nSearched 1 of 1 sources.")
        self.assertEqual(A._fit_result("show", "x" * (A.TOOL_RESULT_CHARS + 5)), "x" * A.TOOL_RESULT_CHARS)
        odd = "y" * (A.TOOL_RESULT_CHARS + 5)
        self.assertEqual(A._fit_result("find", odd), odd[:A.TOOL_RESULT_CHARS])

    # 6. malformed tool-call arguments are refused, not run as {}

    def test_malformed_arguments_are_refused_to_the_model(self):
        ran = []
        from collator import mcp

        real = mcp.call_with_provenance

        def spy(ws, name, args, boundary="ai"):
            ran.append((name, args))
            return real(ws, name, args, boundary=boundary)

        ask = Script({"content": "", "tool_calls": [tool_call("lookup", '{"query": "hearing"', "bad"),
                                                    tool_call("lookup", '["hearing"]', "list"),
                                                    tool_call("find", json.dumps({"query": "hearing"}), "good")]},
                     {"content": "Done."})
        with patch.object(mcp, "call_with_provenance", spy):
            r = A.ask_with_tools(self.ws, "When was the hearing?", url=URL, model="made-up-chat", transport=ask)
        sent = {m["tool_call_id"]: m["content"] for m in ask.payloads[1]["messages"] if m["role"] == "tool"}
        self.assertTrue(sent["bad"].startswith("Refused:") and "JSON" in sent["bad"], sent["bad"])
        self.assertTrue(sent["list"].startswith("Refused:"), sent["list"])
        self.assertIn("open.txt", sent["good"])
        self.assertEqual([name for name, _ in ran], ["find"], "a malformed call is never run as an empty one")
        self.assertEqual([c.get("refused") for c in r["tools"]], ["malformed arguments", "malformed arguments", None])

    def test_valid_and_empty_arguments_still_run(self):
        ask = Script({"content": "", "tool_calls": [tool_call("deadlines", "", "empty"), tool_call("deadlines", "{}", "braces"),
                                                    tool_call("deadlines", {}, "parsed")]}, {"content": "Done."})
        r = A.ask_with_tools(self.ws, "What is due?", url=URL, model="made-up-chat", transport=ask)
        sent = [m["content"] for m in ask.payloads[1]["messages"] if m["role"] == "tool"]
        self.assertEqual(len(sent), 3)
        self.assertFalse(any(s.startswith("Refused:") for s in sent), sent)
        self.assertTrue(all("refused" not in c for c in r["tools"]))

    # 7. suggest() and suggest_weighing() fences, tables, target records, and generic assistant errors

    def test_suggest_enforces_ai_remote_unknown_table_and_target_fences(self):
        from collator import issues as IS
        from collator import records as R
        from collator import suggest as SG
        from collator import tables as TB

        (self.base / "clinic.txt").write_text("The diagnosis mentions secret-health-canary clearly.\n", encoding="utf-8")
        health_id = S.add_paths(self.ws, [self.base / "clinic.txt"], fences=["health"]).added[0]["id"]
        W.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        ws = W.open_workspace(self.ws.root)
        # (a) assistant mode + local model: AI-fenced health source is blocked
        called = []

        def spy(url, payload=None):
            called.append((url, payload))
            return {"choices": [{"message": {"content": '{"records": []}'}}]}

        with self.assistant():
            with self.assertRaises(SG.SuggestError) as e_fenced:
                SG.suggest(ws, health_id, "event", url=URL, model="made-up-chat", transport=spy)
            with self.assertRaises(SG.SuggestError) as e_missing:
                SG.suggest(ws, "src-000000000000", "event", url=URL, model="made-up-chat", transport=spy)
        self.assertEqual(str(e_fenced.exception), str(e_missing.exception))
        self.assertNotIn("clinic.txt", str(e_fenced.exception))
        self.assertNotIn("health", str(e_fenced.exception))
        self.assertEqual(called, [])
        # (b) remote --allow-remote: AI-fenced health source is blocked
        with self.assertRaises(SG.SuggestError):
            SG.suggest(ws, health_id, "event", url="https://remote.example/v1", allow_remote=True, model="made-up-chat", transport=spy)
        self.assertEqual(called, [])
        # Local person run IS allowed when health allows local
        self.assertEqual(SG.suggest(ws, health_id, "event", url=URL, model="made-up-chat", transport=spy), [])
        self.assertEqual(len(called), 1)
        called.clear()
        # Unknown fence label is blocked even for local person run
        (self.base / "legacy.txt").write_text("Legacy secret text.\n", encoding="utf-8")
        legacy_id = S.add_paths(ws, [self.base / "legacy.txt"]).added[0]["id"]
        meta_path = ws.root / "sources" / legacy_id / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["fences"] = ["legacy-unknown"]
        os.chmod(meta_path, 0o644)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaises(SG.SuggestError):
            SG.suggest(ws, legacy_id, "event", url=URL, model="made-up-chat", transport=spy)
        self.assertEqual(called, [])
        # (c) table source is rejected directly so row-level fences cannot leak
        csv_path = self.base / "deadlines.csv"
        csv_path.write_text("id,what\nD1,Secret table row canary\n", encoding="utf-8")
        TB.add_table(ws, csv_path, why="invented table")
        table_src = next(m["id"] for m in S.list_sources(ws) if m.get("table") == "deadlines")
        with self.assertRaises(SG.SuggestError):
            SG.suggest(ws, table_src, "event", url=URL, model="made-up-chat", transport=spy)
        self.assertEqual(called, [])
        # (d) suggest_weighing checks target issue, theory, and part fences
        issue = IS.add_issue(ws, "SECRET-ISSUE-CANARY question?", why="invented")
        R.set_fences(ws, issue["id"], ["minor"], why="fence issue")
        theory = IS.add_theory(ws, issue["id"], "SECRET-THEORY-CANARY answer", why="invented")
        R.set_fences(ws, theory["id"], ["minor"], why="fence theory")
        part = IS.add_part(ws, theory["id"], "Open part under fenced theory", why="invented")
        for target in (theory["id"], part["id"]):
            with self.assertRaises(SG.SuggestError):
                SG.suggest_weighing(ws, target, [self.open], url=URL, model="made-up-chat", transport=spy)
        with self.assistant():
            with self.assertRaises(SG.SuggestError) as w_fenced:
                SG.suggest_weighing(ws, theory["id"], [self.open], url=URL, model="made-up-chat", transport=spy)
            with self.assertRaises(SG.SuggestError) as w_missing:
                SG.suggest_weighing(ws, "rec-9999", [self.open], url=URL, model="made-up-chat", transport=spy)
        self.assertEqual(str(w_fenced.exception), str(w_missing.exception))
        self.assertNotIn("minor", str(w_fenced.exception))
        self.assertEqual(called, [])
        # (e) assistant refusal on minor source leaks neither filename nor fence label
        with self.assistant():
            with self.assertRaises(SG.SuggestError) as e_minor:
                SG.suggest(ws, self.secret, "event", url=URL, model="made-up-chat", transport=spy)
        self.assertNotIn("secret.txt", str(e_minor.exception))
        self.assertNotIn("minor", str(e_minor.exception))

    # 8. suggest.endpoint and _http reject file://, credentials, and HTTP redirects even with allow_remote

    def test_suggest_endpoint_and_http_reject_non_http_credentials_and_redirects(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from collator import suggest as SG

        secret_json = self.base / "local-secret.json"
        secret_json.write_text('{"secret_file_read": true}', encoding="utf-8")
        for bad in (secret_json.as_uri(), "ftp://remote.example/v1", "https://user:pass@remote.example/v1",
                    "http://user@127.0.0.1:1235/v1"):
            with self.subTest(url=bad):
                with self.assertRaises(SG.SuggestError):
                    SG.endpoint(bad, allow_remote=True)
                with self.assertRaises(SG.SuggestError):
                    SG._http(bad, local_only=False)

        hit_target = []

        class Target(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                hit_target.append(self.path)
                body = b'{"leaked": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        target_srv = ThreadingHTTPServer(("127.0.0.1", 0), Target)
        target_url = f"http://127.0.0.1:{target_srv.server_address[1]}/secret"

        class Redirector(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", target_url)
                self.end_headers()

        redir_srv = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        for srv in (target_srv, redir_srv):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            redir_url = f"http://127.0.0.1:{redir_srv.server_address[1]}/v1/models"
            with self.assertRaises(SG.SuggestError):
                SG._http(redir_url, local_only=False)
            self.assertEqual(hit_target, [], "redirects must never be followed even when local_only=False")
        finally:
            for srv in (redir_srv, target_srv):
                srv.shutdown()
                srv.server_close()

    # 9. one-shot remote ask enforces AI fences; local assistant ask / ask_with_tools enforce union {ai, local}

    def test_remote_ask_enforces_ai_fences_and_assistant_local_ask_enforces_union(self):
        from collator import records as R

        (self.base / "clinic.txt").write_text("Diagnosis note: SECRET-HEALTH-CANARY observed.\n", encoding="utf-8")
        clinic_id = S.add_paths(self.ws, [self.base / "clinic.txt"], fences=["health"]).added[0]["id"]
        # Case (a): health keeps out AI & export (allows local). Remote one-shot ask must NOT send it.
        W.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        ws = W.open_workspace(self.ws.root)
        remote_model = Script({"content": "Should never be called."})
        A.ask(ws, "diagnosis SECRET-HEALTH-CANARY", url="https://remote.example/v1", allow_remote=True,
              model="made-up-remote", transport=remote_model)
        self.assertEqual(remote_model.payloads, [], "remote ask must not send AI-fenced text")
        # Case (b): health keeps out local & export (allows AI). Assistant + local model must enforce BOTH ai and local.
        W.set_fence_policy(self.ws.root, "health", ["local", "export"])
        ws = W.open_workspace(self.ws.root)
        rec = R.create(ws, "event", {"date": "2026-03-04", "what": "SECRET-LOCAL-FENCED-RECORD"},
                       fences=["health"], why="invented local-fenced record")
        with self.assistant():
            local_oneshot = Script({"content": "Should not see health."})
            A.ask(ws, "SECRET-HEALTH-CANARY SECRET-LOCAL-FENCED-RECORD", url=URL, model="made-up-chat", transport=local_oneshot)
            self.assertNotIn("SECRET-HEALTH-CANARY", json.dumps(local_oneshot.payloads))
            self.assertNotIn("SECRET-LOCAL-FENCED-RECORD", json.dumps(local_oneshot.payloads))
            local_tools = Script(
                {"content": "", "tool_calls": [
                    tool_call("find", json.dumps({"query": "Diagnosis"}), "t1"),
                    tool_call("record", json.dumps({"id": rec["id"]}), "t2"),
                    tool_call("lookup", json.dumps({"query": "LOCAL FENCED RECORD"}), "t3"),
                    tool_call("show", json.dumps({"locator": f"{clinic_id}#l1"}), "t4"),
                ]},
                {"content": "Nothing available."},
            )
            A.ask_with_tools(ws, "Check health details.", url=URL, model="made-up-chat", transport=local_tools)
            tool_msgs = {m["tool_call_id"]: m["content"] for m in local_tools.payloads[1]["messages"] if m["role"] == "tool"}
            sent_tools = json.dumps(tool_msgs)
            self.assertNotIn("SECRET-HEALTH-CANARY", sent_tools)
            self.assertNotIn("SECRET-LOCAL-FENCED-RECORD", sent_tools)
            self.assertNotIn(clinic_id, sent_tools)
            self.assertTrue(tool_msgs["t1"].startswith("No match."), tool_msgs["t1"])
            self.assertEqual(tool_msgs["t2"], "Refused: That is not available to this reader.")
            self.assertEqual(tool_msgs["t3"], "No record or row matches.")
            self.assertEqual(tool_msgs["t4"], "Refused: That is not available to this reader.")

    # 10. remote/assistant ask_with_tools hides refusal oracles and handles mistyped args

    def test_remote_and_assistant_ask_with_tools_hide_oracles_and_catch_type_errors(self):
        for env, url, allow_remote in (({}, "https://remote.example/v1", True), ({"COLLATOR_ASSISTANT": "1"}, URL, False)):
            with self.subTest(remote=allow_remote):
                model = Script(
                    {"content": "", "tool_calls": [
                        tool_call("show", json.dumps({"locator": f"{self.secret}#l1"}), "fenced"),
                        tool_call("show", json.dumps({"locator": "src-000000000000#l1"}), "missing"),
                        tool_call("deadlines", json.dumps({"days": None}), "bad_days"),
                        tool_call("documents", json.dumps({"name": 123}), "bad_name"),
                    ]},
                    {"content": "Done."},
                )
                with patch.dict(os.environ, env):
                    A.ask_with_tools(self.ws, "Check sources.", url=url, allow_remote=allow_remote,
                                     model="made-up-chat", transport=model)
                by_id = {m["tool_call_id"]: m["content"] for m in model.payloads[1]["messages"] if m["role"] == "tool"}
                self.assertEqual(by_id["fenced"], by_id["missing"])
                self.assertNotIn(self.secret, by_id["fenced"])
                self.assertNotIn("minor", by_id["fenced"])
                self.assertTrue(by_id["bad_days"].startswith("Refused:"), by_id["bad_days"])
                self.assertTrue(by_id["bad_name"].startswith("Refused:"), by_id["bad_name"])

    # 11. _budget_package_report preserves issue and coverage counts when issues drop or fallback runs

    def test_budget_package_report_preserves_issue_and_coverage_counts(self):
        issues = [{"id": f"tx/{i}", "reasons": ["x" * 200]} for i in range(7)]
        report = {
            "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "transactions", "report": "categories",
            "coverage": {"visible": 20, "withheld": 3, "selected": 17, "excluded_by_report": 0, "included": 10, "issues": 7},
            "issues": issues,
            "groups": [{"unit": "USD", "month": "2090-04", "by": {"category": "General"}, "count": 10,
                        "increases": "10.00", "decreases": "0", "net": "10.00", "rows": []}],
            "reconciliation": {"status": "blocked", "problems": ["p1", "p2"]},
        }
        dropped = json.loads(A._budget_package_report(json.dumps(report), budget=700))
        self.assertEqual(dropped["issues"], [])
        self.assertEqual(dropped["issues_total"], 7)
        self.assertEqual(dropped["issues_omitted"], 7)
        self.assertEqual(dropped["coverage"]["withheld"], 3)
        self.assertEqual(dropped["coverage"]["issues"], 7)
        self.assertNotIn("up to five issues shown", dropped["detail_note"])

        giant = {**report, "extra": "z" * 5000}
        fallback = json.loads(A._budget_package_report(json.dumps(giant), budget=600))
        self.assertEqual(fallback["reconciliation"]["status"], "blocked")
        self.assertEqual(fallback["reconciliation"]["problems_omitted"], 2)
        self.assertEqual(fallback["issues"], [])
        self.assertEqual(fallback["issues_total"], 7)
        self.assertEqual(fallback["issues_omitted"], 7)
        self.assertEqual(fallback["coverage"]["visible"], 20)
        self.assertEqual(fallback["coverage"]["withheld"], 3)
        self.assertEqual(fallback["coverage"]["issues"], 7)

    # 12. claude_settings denies internal artifacts when only records or proposals are fenced

    def test_claude_settings_denies_logs_asks_receipts_and_checks_when_only_records_are_fenced(self):
        from collator import records as R

        rec_only = W.init(self.base / "rec-only", "court-matter")
        R.create(rec_only, "event", {"date": "2026-03-03", "what": "Private event"}, fences=["minor"], why="invented")
        deny = rules.claude_settings(rec_only)["permissions"]["deny"]
        for rule in ("Read(./records/log.jsonl)", "Read(./asks/**)", "Read(./receipts/**)",
                     "Read(./drafts/*/check-*)", "Read(./drafts/*/map-*)"):
            self.assertIn(rule, deny)

    # 13. Remote ask enforces BOTH local and ai boundaries so local-fenced material never reaches remote endpoints

    def test_remote_ask_enforces_local_boundary_matching_suggest(self):
        from collator import records as R

        (self.base / "local_only.txt").write_text("LOCAL_ONLY_ZEBRA_SECRET_111 recorded here.\n", encoding="utf-8")
        local_sid = S.add_paths(self.ws, [self.base / "local_only.txt"], fences=["health"]).added[0]["id"]
        W.set_fence_policy(self.ws.root, "health", ["local"])
        ws = W.open_workspace(self.ws.root)
        local_rec = R.create(ws, "event", {"date": "2026-03-04", "what": "LOCAL_ONLY_RECORD_SECRET_222"},
                             fences=["health"], why="invented local-only record")

        self.assertEqual(set(A._required_boundaries(local=False)), {"local", "ai"})
        with self.assistant():
            self.assertEqual(set(A._required_boundaries(local=False)), {"local", "ai"})

        # Remote one-shot ask must NEVER transmit local-fenced source or record to a remote endpoint.
        remote_oneshot = Script({"content": "Should never be called."})
        A.ask(ws, "LOCAL_ONLY_ZEBRA_SECRET_111 LOCAL_ONLY_RECORD_SECRET_222",
              url="https://remote.example/v1", allow_remote=True, model="made-up-remote", transport=remote_oneshot)
        self.assertEqual(remote_oneshot.payloads, [], "local-fenced material must never be sent to remote endpoints")

        # Remote ask_with_tools must also enforce local boundary across tools.
        remote_tools = Script(
            {"content": "", "tool_calls": [
                tool_call("find", json.dumps({"query": "LOCAL_ONLY_ZEBRA_SECRET_111"}), "t1"),
                tool_call("show", json.dumps({"locator": f"{local_sid}#l1"}), "t2"),
                tool_call("record", json.dumps({"id": local_rec["id"]}), "t3"),
                tool_call("lookup", json.dumps({"query": "LOCAL_ONLY_RECORD_SECRET_222"}), "t4"),
            ]},
            {"content": "Nothing available."},
        )
        A.ask_with_tools(ws, "Check zebra secrets.", url="https://remote.example/v1", allow_remote=True,
                         model="made-up-remote", transport=remote_tools)
        tool_msgs = {m["tool_call_id"]: m["content"] for m in remote_tools.payloads[1]["messages"] if m["role"] == "tool"}
        blob = json.dumps(tool_msgs)
        self.assertNotIn("LOCAL_ONLY_ZEBRA_SECRET_111", blob)
        self.assertNotIn("LOCAL_ONLY_RECORD_SECRET_222", blob)
        self.assertNotIn(local_sid, blob)
        self.assertTrue(tool_msgs["t1"].startswith("No match."), tool_msgs["t1"])
        self.assertEqual(tool_msgs["t2"], "Refused: That is not available to this reader.")
        self.assertEqual(tool_msgs["t3"], "Refused: That is not available to this reader.")
        self.assertEqual(tool_msgs["t4"], "No record or row matches.")

    # 14. Ask never writes a note autonomously, and malformed or excessive calls stay bounded

    def test_ask_does_not_offer_or_run_leave_note(self):
        from collator import notes_left as N

        ask = Script({"content": "", "tool_calls": [tool_call("leave_note", json.dumps({"text": "UNREVIEWED-NOTE"}))]},
                     {"content": "Done."})
        result = A.ask_with_tools(self.ws, "Leave an autonomous note.", url=URL, model="made-up-chat", transport=ask)
        advertised = {t["function"]["name"] for t in ask.payloads[0]["tools"]}
        self.assertNotIn("leave_note", advertised)
        sent = ask.payloads[1]["messages"][-1]["content"]
        self.assertTrue(sent.startswith("Refused:"), sent)
        self.assertEqual(N.listed(self.ws), [])
        self.assertFalse((self.ws.root / "notes-left.jsonl").exists() and "UNREVIEWED-NOTE" in
                         (self.ws.root / "notes-left.jsonl").read_text(encoding="utf-8"))

    def test_non_list_tool_calls_are_refused_without_running_tools(self):
        from collator import mcp

        ask = Script({"content": "", "tool_calls": {"function": {"name": "find", "arguments": "{}"}}},
                     {"content": "Recovered."})
        with patch.object(mcp, "call_with_provenance") as called:
            result = A.ask_with_tools(self.ws, "Check malformed calls.", url=URL, model="made-up-chat", transport=ask)
        called.assert_not_called()
        self.assertEqual(result["tools"], [{"tool": "", "args": {}, "refused": "malformed tool_calls"}])
        self.assertEqual(result["answer"], "Recovered.")
        self.assertIn("not a list", ask.payloads[1]["messages"][-1]["content"])

    def test_tool_calls_are_bounded_per_round_and_in_total(self):
        many = lambda start: [tool_call("deadlines", "{}", f"c{start + i}") for i in range(5)]
        ask = Script({"content": "", "tool_calls": many(0)}, {"content": "", "tool_calls": many(5)}, {"content": "Done."})
        with patch.object(A, "MAX_TOOL_CALLS_PER_ROUND", 2), patch.object(A, "MAX_TOOL_CALLS_TOTAL", 3):
            result = A.ask_with_tools(self.ws, "Check call limits.", url=URL, model="made-up-chat", transport=ask)
        self.assertEqual((len(result["tools"]), result["rounds"], result["answer"]), (3, 2, "Done."))
        self.assertNotIn("tools", ask.payloads[-1])
        for payload in ask.payloads[:-1]:
            self.assertTrue(all(len(m.get("tool_calls", [])) <= 2 for m in payload["messages"] if m["role"] == "assistant"))

    # 15. A locator mentioned by document text is not provenance for that locator

    def test_only_structured_tool_provenance_becomes_given_citations(self):
        other = self.base / "other.txt"
        other.write_text("The other document has its own statement.\n", encoding="utf-8")
        other_id = S.add_paths(self.ws, [other]).added[0]["id"]
        first = self.base / "first.txt"
        first.write_text(f"This source merely mentions [{other_id}#l1] in its prose.\n", encoding="utf-8")
        first_id = S.add_paths(self.ws, [first]).added[0]["id"]
        ask = Script({"content": "", "tool_calls": [tool_call("show", json.dumps({"locator": f"{first_id}#l1"}))]},
                     {"content": f"The claim cites the other source [{other_id}#l1]."})
        result = A.ask_with_tools(self.ws, "What does the first source say?", url=URL, model="made-up-chat", transport=ask)
        self.assertIn(other_id, ask.payloads[1]["messages"][-1]["content"], "the canary locator really was document text")
        self.assertEqual([e["address"] for e in result["excerpts"]], [f"{first_id}#l1"])
        self.assertTrue(any("not among the excerpts given" in note for note in result["sentences"][0]["notes"]),
                        result["sentences"][0]["notes"])

    # 16. Truncated text and oversized package JSON cannot donate provenance

    def test_omitted_lookup_ids_are_not_provenance_or_excerpts(self):
        from collator import mcp
        from collator import records as R

        first = R.create(self.ws, "event", {"date": "2026-03-03", "what": "shared " + "a" * 200}, why="first invented row")["id"]
        omitted = R.create(self.ws, "event", {"date": "2026-03-04", "what": "shared " + "b" * 200}, why="omitted invented row")["id"]
        full, _ = mcp.call_with_provenance(self.ws, "lookup", {"query": "shared"}, boundary="local")
        self.assertIn(omitted, full)
        ask = Script({"content": "", "tool_calls": [tool_call("lookup", json.dumps({"query": "shared"}))]},
                     {"content": f"This cites the omitted row [{omitted}]."})
        with patch.object(mcp, "MAX_TEXT_BYTES", 160):
            result = A.ask_with_tools(self.ws, "Find shared rows.", url=URL, model="made-up-chat", transport=ask)
        sent = ask.payloads[1]["messages"][-1]["content"]
        self.assertNotIn(omitted, sent)
        self.assertEqual([e["address"] for e in result["excerpts"]], [first], "what was sent is still given")
        self.assertTrue(any("not among the excerpts given" in note for note in result["sentences"][0]["notes"]))

    def test_ask_level_truncation_drops_what_it_cut_even_when_mcp_text_is_intact(self):
        from collator import mcp
        from collator import records as R

        first = R.create(self.ws, "event", {"date": "2026-03-03", "what": "shared " + "a" * 200}, why="first invented row")["id"]
        omitted = R.create(self.ws, "event", {"date": "2026-03-04", "what": "shared " + "b" * 200}, why="omitted invented row")["id"]
        full, provenance = mcp.call_with_provenance(self.ws, "lookup", {"query": "shared"}, boundary="local")
        self.assertIn(omitted, full)
        self.assertIn(omitted, [p["address"] for p in provenance], "MCP itself returned the suffix and its provenance")
        ask = Script({"content": "", "tool_calls": [tool_call("lookup", json.dumps({"query": "shared"}))]},
                     {"content": f"This cites the Ask-omitted row [{omitted}]."})
        with patch.object(A, "TOOL_RESULT_CHARS", 160):
            result = A.ask_with_tools(self.ws, "Find shared rows.", url=URL, model="made-up-chat", transport=ask)
        sent = ask.payloads[1]["messages"][-1]["content"]
        self.assertLessEqual(len(sent), 160)
        self.assertNotIn(omitted, sent)
        self.assertEqual([e["address"] for e in result["excerpts"]], [first], "what was sent is still given")
        self.assertTrue(any("not among the excerpts given" in note for note in result["sentences"][0]["notes"]))

    def test_oversized_package_json_is_refused_by_the_tool_server_and_fitted_by_ask(self):
        from collator import mcp
        from collator import package_reports

        data = {"rows": [{"id": "rec-0001", "origin": f"{self.open}#l1", "fields": {"body": "x" * 2000}}],
                "groups": [{"rows": [{"id": "rec-0001", "origin": f"{self.open}#l1"}], "padding": "y" * 2000}]}
        for name, args in (("package_rows", {"package": "invented", "dataset": "rows"}),
                           ("package_report", {"package": "invented", "dataset": "rows", "report": "all"})):
            with self.subTest(name=name), patch.object(package_reports, "query", return_value=data), patch.object(mcp, "MAX_TEXT_BYTES", 300):
                text, provenance = mcp.call_with_provenance(self.ws, name, args, boundary="local")
            self.assertTrue(text.startswith("Refused:"), text)
            self.assertIn("Narrow", text)
            self.assertFalse(text.startswith("{"))
            self.assertLessEqual(len(text.encode("utf-8")), 300)
            self.assertEqual(provenance, [])

        tools = [{"name": "package_report", "description": "invented report", "inputSchema": {"type": "object"}}]
        args = {"package": "invented", "dataset": "rows", "report": "all"}
        ask = Script({"content": "", "tool_calls": [tool_call("package_report", json.dumps(args))]},
                     {"content": "The report cites [rec-0001]."})
        with patch.object(mcp, "available_tools", return_value=tools), patch.object(package_reports, "query", return_value=data), \
                patch.object(mcp, "MAX_TEXT_BYTES", 300):
            result = A.ask_with_tools(self.ws, "Run the oversized report.", url=URL, model="made-up-chat", transport=ask)
        sent = json.loads(ask.payloads[1]["messages"][-1]["content"])
        self.assertEqual([r["id"] for g in sent["groups"] for r in g["rows"]], ["rec-0001"])
        self.assertEqual([e["address"] for e in result["excerpts"]], ["rec-0001", f"{self.open}#l1"])

    def test_a_long_result_keeps_the_addresses_it_still_shows(self):
        from collator import mcp, package_reports

        log = self.base / "depot.txt"
        log.write_text("".join(f"Line {i}: delivery {i} reached the depot on 3 May 2090, signed by the clerk on duty.\n" for i in range(1, 301)),
                       encoding="utf-8")
        sid = S.add_paths(self.ws, [log]).added[0]["id"]

        def ask(name, args, answer):
            script = Script({"content": "", "tool_calls": [tool_call(name, json.dumps(args))]}, {"content": answer})
            result = A.ask_with_tools(self.ws, "What reached the depot?", url=URL, model="made-up-chat", transport=script)
            return script.payloads[1]["messages"][-1]["content"], result

        sent, shown = ask("show", {"locator": f"{sid}#l1-300"}, f"Delivery 3 reached the depot on 3 May 2090 [{sid}#l3].")
        self.assertLessEqual(len(sent), A.TOOL_RESULT_CHARS)
        self.assertEqual(shown["sentences"][0]["mark"], "held", shown["sentences"])
        given = [e["address"] for e in shown["excerpts"]]
        self.assertEqual(given, [f"{sid}#l{i}" for i in range(1, len(given) + 1)])
        self.assertIn(f"{sid}#l{len(given)}  ", sent)
        self.assertNotIn(f"{sid}#l{len(given) + 1}", sent)
        _, beyond = ask("show", {"locator": f"{sid}#l1-300"}, f"Delivery 299 reached the depot on 3 May 2090 [{sid}#l299].")
        self.assertTrue(any("not among the excerpts given" in note for note in beyond["sentences"][0]["notes"]), "that line was cut")
        _, entire = ask("show", {"locator": sid}, f"Delivery 299 reached the depot on 3 May 2090 [{sid}#l299].")
        self.assertEqual([e["address"] for e in entire["excerpts"]], given, "a source shown in part is not given whole")

        rows = [{"id": f"ledger/T{i:04}", "origin": f"{sid}#l{i}", "fields": {"payee": f"Invented payee {i}", "memo": "invented " * 40}}
                for i in range(1, 61)]
        tools = [{"name": "package_rows", "description": "invented rows", "inputSchema": {"type": "object"}}]
        for label, read, fields in (("rows", rows, 2), ("one long row", [{**rows[0], "fields": {"memo": "invented " * 4000}}], 1)):
            data = {"package": {"id": "invented"}, "dataset": "rows", "rows": read, "issues": [], "coverage": {"visible": 600}}
            with self.subTest(label), patch.object(mcp, "available_tools", return_value=tools), \
                    patch.object(package_reports, "query", side_effect=lambda *a, **k: json.loads(json.dumps(data))):
                sent, result = ask("package_rows", {"package": "invented", "dataset": "rows"}, f"One payee was paid [{sid}#l1].")
                self.assertLessEqual(len(sent), A.TOOL_RESULT_CHARS)
                kept = json.loads(sent)
                self.assertGreater(len(kept["rows"]), 0)
                self.assertTrue(all(len(row["fields"]) == fields for row in kept["rows"]), "only whole rows")
                self.assertEqual(len(kept["rows"]) + kept["rows_omitted"], min(50, len(read)))
                self.assertEqual([e["address"] for e in result["excerpts"]], [a for row in kept["rows"] for a in (row["id"], row["origin"])])
                self.assertNotEqual(result["sentences"][0]["mark"], "look", result["sentences"])

    def test_a_shortened_answer_names_only_the_addresses_it_still_holds_whole(self):
        from collator import mcp

        sid = "src-0123456789ab"
        for returned, shown in ((sid, ("#l1", "#l2")), ("#l1-9", ("#l1", "#l2")), ("#p1", ("#p1:l1", "#p1:l2")), ("#m3", ("#m3:l1",)),
                                ("#row:5", ("#row:5/col:Amount",)), ("#json:/a", ("#json:/a/b",)), ("#json:", ("#json:/a",))):
            whole = returned if returned == sid else sid + returned
            text = "notes\n" + "\n".join(f"{sid}{place}  invented words" for place in shown)
            with self.subTest(returned):
                self.assertEqual([p["address"] for p in mcp.still_given(text, [{"address": whole}])], [sid + place for place in shown])
        named = [{"address": a} for a in ("rec-0001", "rec-0002", f"{sid}#l1", f"{sid}#l12")]
        self.assertEqual([p["address"] for p in mcp.still_given(f"rec-0001  event\nrec-00025  event\nit cites ({sid}#l12).", named)],
                         ["rec-0001", f"{sid}#l12"])
        self.assertEqual([mcp.whole_words(f"{sid}#l1 and more", room) for room in (10, 19, 26)], ["", f"{sid}#l1", f"{sid}#l1 and"])
        self.assertEqual(len(mcp.whole_words("x" * 300 + " end", 250)), 250, "a long run without a space is no address")

    def test_a_call_written_as_text_runs_when_the_server_sends_an_empty_list(self):
        for extra in ({}, {"tool_calls": None}, {"tool_calls": []}):
            with self.subTest(extra=extra):
                text = f"<tool_call><function=show><parameter=locator>{self.open}#l1</parameter></function></tool_call>"
                ask = Script({"content": text, **extra}, {"content": f"The hearing was moved [{self.open}#l1]."})
                result = A.ask_with_tools(self.ws, "Was the hearing moved?", url=URL, model="made-up-chat", transport=ask)
                self.assertTrue(result["answered"], result)
                self.assertEqual([c["tool"] for c in result["tools"]], ["show"])
                self.assertEqual([e["address"] for e in result["excerpts"]], [f"{self.open}#l1"])

    # 17. Declared and streamed model responses have one byte ceiling

    def test_model_response_byte_ceiling_for_declared_and_chunked_bodies(self):
        from collator import suggest as SG

        class Response:
            def __init__(self, body, declared=None):
                self.body, self.headers, self.read_calls = body, ({} if declared is None else {"Content-Length": str(declared)}), []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                self.read_calls.append(size)
                return self.body if size < 0 else self.body[:size]

        def call(response):
            opener = type("Opener", (), {"open": lambda self, req, timeout: response})()
            with patch.object(SG.urllib.request, "build_opener", return_value=opener), patch.object(SG, "MAX_RESPONSE_BYTES", 16):
                return SG._http(URL + "/models", local_only=True)

        declared = Response(b"{}", declared=17)
        with self.assertRaisesRegex(SG.SuggestError, "declared"):
            call(declared)
        self.assertEqual(declared.read_calls, [], "an over-ceiling declaration is refused before the body is read")
        chunked = Response(b'{"value":"' + b"x" * 30 + b'"}')
        with self.assertRaisesRegex(SG.SuggestError, "more than"):
            call(chunked)
        self.assertEqual(chunked.read_calls, [17], "a chunked body is read only through the ceiling plus one byte")
        self.assertEqual(call(Response(b"{}")), {})


if __name__ == "__main__":
    unittest.main()
