"""The research kernel: structured, bounded, fenced answers, and the tool server as a thin binding of them, under both
profiles. Invented files only; nothing reaches a model or the network."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import kernel, mcp
from collator import verify as V
from collator import records as R
from collator import sources as S
from collator import workspace as W

from _helpers import PROFILES, TempCache, fence_for_index

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}
CANARY = "zebracanary"
OPS = ("find", "show", "record", "trace", "coverage", "check_quote", "status", "verify_claims")

ORDER = "The hearing was moved to March 3, 2026.\nBring the blue backpack.\nThe judge was Smith.\nLine four.\nLine five.\nLine six.\n"
KID = f"Notes about the child at school, {CANARY} secret.\n"
THREAD = "From: Ann Example <ann@example.test>\nDate: Mon, 2 Mar 2026 10:00:00 +0000\nSubject: Hearing\n\nHello.\n"
THREAD2 = "From: Bob Example <bob@example.test>\nDate: Tue, 3 Mar 2026 10:00:00 +0000\nSubject: Reply\n\nHi.\n"
SECRET_THREAD = (f"From: {CANARY} <{CANARY}@example.test>\nDate: Wed, 4 Mar 2026 10:00:00 +0000\n"
                 f"Subject: {CANARY} subject\n\nPrivate.\n")
NOTE = "My own note says hearing matters.\n"


def rpc(i, name, args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


class Fixture:
    """One workspace for a profile: public files, a fenced file, a fenced thread, a notes file, and two records."""

    def __init__(self, base: Path, profile: str):
        files = {"order.txt": ORDER, f"{CANARY}-kid.txt": KID, "thread.txt": THREAD, "thread2.txt": THREAD2, f"{CANARY}-thread.txt": SECRET_THREAD,
                 "mynote.txt": NOTE, "restricted.txt": f"Index-fenced {CANARY} words about the hearing.\n"}
        for name, text in files.items():
            (base / name).write_text(text, encoding="utf-8")
        self.profile = profile
        self.ws = ws = W.init(base / f"ws-{profile}", profile)
        add = lambda n, **kw: S.add_paths(ws, [base / n], **kw).added[0]["id"]  # noqa: E731
        self.order, self.thread, self.note = add("order.txt"), add("thread.txt"), add("mynote.txt", fences=["notes"])
        add("thread2.txt")
        self.kid = add(f"{CANARY}-kid.txt", fences=[AI_FENCE[profile]])
        self.secret_thread = add(f"{CANARY}-thread.txt", fences=[AI_FENCE[profile]])
        self.restricted = add("restricted.txt", fences=[fence_for_index(ws.profile)])
        rtype, a, b = ("event", {"date": "2026-03-03", "what": f"{CANARY} at school"}, {"date": "2026-03-03", "what": "Hearing moved"}) \
            if profile == "court-matter" else ("statement", {"said": f"{CANARY} at school", "recorded_on": "2026-03-03"},
                                               {"said": "Hearing moved", "recorded_on": "2026-03-03"})
        self.hidden_record = R.create(ws, rtype, a, [(f"Notes about the child at school, {CANARY}", f"{self.kid}#l1")], why="test")["id"]
        self.record = R.create(ws, rtype, b, [("The hearing was moved to March 3, 2026.", f"{self.order}#l1")], why="test")["id"]
        self.fenced_ids = {self.kid, self.secret_thread, self.restricted, self.hidden_record}


class KernelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = TempCache().__enter__()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.fx = {p: Fixture(Path(cls.tmp.name), p) for p in PROFILES}

    @classmethod
    def tearDownClass(cls):
        cls.cache.__exit__()
        cls.tmp.cleanup()

    def each(self):
        for profile in PROFILES:
            for boundary in ("ai", "local"):
                with self.subTest(profile=profile, boundary=boundary):
                    yield self.fx[profile], boundary

    def assertClean(self, fx, env, what=""):
        raw = json.dumps(env, ensure_ascii=False)
        self.assertNotIn(CANARY, raw, what)
        for sid in fx.fenced_ids:
            self.assertNotIn(sid, raw, what)

    def assertRefusal(self, env, code="unavailable"):
        self.assertFalse(env["ok"])
        self.assertEqual(env["schema"], kernel.SCHEMA)
        self.assertEqual((env["data"], env["provenance"], env["coverage"], env["withheld"], env["limits"], env["problems"]),
                         (None, [], None, {}, {}, []))
        self.assertEqual(env["error"]["code"], code)

    # ---------------------------------------------------------------- the envelope, operation by operation

    def test_find(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "find", {"query": "hearing"}, b)
            self.assertTrue(env["ok"])
            self.assertEqual((env["schema"], env["operation"], env["boundary"], env["error"]), (kernel.SCHEMA, "find", b, None))
            loc = {h["locator"] for h in env["data"]["hits"]}
            self.assertIn(f"{fx.order}#l1", loc)
            self.assertEqual({p["address"] for p in env["provenance"]}, loc, "provenance is the hits' own places")
            self.assertTrue(all(p["kind"] == "place" for p in env["provenance"]))
            notes = [h for h in env["data"]["hits"] if h["source"] == fx.note]
            self.assertTrue(notes and all(h["never_evidence"] for h in notes))
            self.assertEqual(env["coverage"]["searched"] + env["coverage"]["fenced"] + env["coverage"]["skipped"]
                             + len(env["coverage"]["unreadable"]), env["coverage"]["total"])
            self.assertGreaterEqual(env["withheld"]["sources"], 3, "fenced sources are counted")
            self.assertEqual(env["withheld"]["sources"], env["coverage"]["fenced"])
            self.assertClean(fx, env)
            canary = kernel.execute(fx.ws, "find", {"query": CANARY}, b)
            self.assertEqual(canary["data"]["hits"], [])
            self.assertEqual(canary["provenance"], [])
            self.assertIn("no_match", [p["code"] for p in canary["problems"]])
            self.assertGreaterEqual(canary["coverage"]["total"], 7, "an empty search still says what it covered")
            self.assertEqual(canary["coverage"]["unreadable"], [])
            for sid in fx.fenced_ids:
                self.assertNotIn(sid, json.dumps(canary))

    def test_show(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "show", {"locator": f"{fx.order}#l1-2"}, b)
            self.assertTrue(env["ok"])
            self.assertEqual([x["text"] for x in env["data"]["lines"]], ["The hearing was moved to March 3, 2026.", "Bring the blue backpack."])
            self.assertEqual(env["provenance"], [{"kind": "place", "address": f"{fx.order}#l1-2"}])
            self.assertEqual(env["data"]["reading"], "read")
            whole = kernel.execute(fx.ws, "show", {"locator": fx.order}, b)
            self.assertEqual(whole["provenance"], [{"kind": "source", "address": fx.order}])
            note = kernel.execute(fx.ws, "show", {"locator": f"{fx.note}#l1"}, b)
            self.assertTrue(note["data"]["never_evidence"])
            for sid in (fx.kid, fx.restricted, fx.secret_thread):
                for loc in (sid, f"{sid}#l1", f"{sid}#l99"):
                    refused = kernel.execute(fx.ws, "show", {"locator": loc}, b)
                    self.assertRefusal(refused)
                    self.assertClean(fx, refused)
                    self.assertEqual(refused["error"], kernel.execute(fx.ws, "show", {"locator": "src-000000000000"}, b)["error"],
                                     "a fenced source and one that is not here get one answer")
            self.assertRefusal(kernel.execute(fx.ws, "show", {"locator": "nonsense"}, b), "invalid_argument")
            self.assertRefusal(kernel.execute(fx.ws, "show", {}, b), "invalid_argument")
            self.assertRefusal(kernel.execute(fx.ws, "show", {"locator": f"{fx.order}#l99"}, b), "unreadable")

    def test_record(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "record", {"id": fx.record}, b)
            self.assertTrue(env["ok"])
            self.assertEqual(env["data"]["id"], fx.record)
            self.assertEqual(env["data"]["evidence"][0]["quote"], "The hearing was moved to March 3, 2026.")
            self.assertEqual(env["data"]["evidence"][0]["result"], "found")
            self.assertEqual(env["data"]["history"][0]["op"], "create")
            self.assertEqual([p["address"] for p in env["provenance"]], [fx.record, f"{fx.order}#l1"])
            self.assertEqual(env["provenance"][0]["kind"], "record")
            self.assertEqual(env["withheld"], {"quotes": 0})
            for rid in (fx.hidden_record, "rec-9999"):
                refused = kernel.execute(fx.ws, "record", {"id": rid}, b)
                self.assertRefusal(refused)
                self.assertClean(fx, refused)
            self.assertEqual(kernel.execute(fx.ws, "record", {"id": fx.hidden_record}, b)["error"],
                             kernel.execute(fx.ws, "record", {"id": "rec-9999"}, b)["error"])

    def test_trace(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "trace", {"item": fx.record}, b)
            self.assertTrue(env["ok"])
            self.assertEqual(env["data"]["item"], fx.record)
            self.assertTrue(any("order.txt" in line for line in env["data"]["came_from"]))
            self.assertEqual(env["provenance"][0], {"kind": "record", "address": fx.record})
            self.assertIn(f"{fx.order}#l1", [p["address"] for p in env["provenance"]])
            self.assertEqual(env["withheld"], {"receipts": 0})
            self.assertClean(fx, env)
            source = kernel.execute(fx.ws, "trace", {"item": fx.order}, b)
            self.assertTrue(source["ok"])
            self.assertEqual(source["provenance"], [{"kind": "source", "address": fx.order}])
            self.assertClean(fx, source)
            for item in (fx.kid, f"{fx.kid}#l1", fx.hidden_record, fx.restricted, "rec-9999", "src-000000000000"):
                refused = kernel.execute(fx.ws, "trace", {"item": item}, b)
                self.assertRefusal(refused)
                self.assertClean(fx, refused)
            self.assertRefusal(kernel.execute(fx.ws, "trace", {"item": "???"}, b), "invalid_argument")
            self.assertRefusal(kernel.execute(fx.ws, "trace", {}, b), "invalid_argument")

    def test_coverage(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "coverage", {}, b)
            self.assertTrue(env["ok"])
            email = next(c for c in env["data"]["channels"] if c["name"] == "email")
            self.assertEqual((email["count"], email["first"], email["last"]), (2, "2026-03-02", "2026-03-03"))
            self.assertEqual(env["withheld"], {"items": 2}, "the fenced thread and the fenced record are counted, never named")
            self.assertEqual(env["coverage"]["channels"], len(env["data"]["channels"]))
            self.assertIn("coverage_scope", [p["code"] for p in env["problems"]])
            self.assertClean(fx, env)
            one = kernel.execute(fx.ws, "coverage", {"channel": "no-such-channel"}, b)
            self.assertEqual(one["data"]["channels"], [])
            self.assertClean(fx, one)

    def test_check_quote(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "check_quote", {"quote": "The hearing was moved", "locator": fx.order}, b)
            self.assertTrue(env["ok"])
            self.assertEqual((env["data"]["result"], env["data"]["match"], env["data"]["evidence_eligible"]), ("found", "exact", True))
            self.assertEqual(env["provenance"], [{"kind": "place", "address": f"{fx.order}#l1"}])
            self.assertEqual(env["coverage"], {"source": fx.order, "reading": "read", "method": env["coverage"]["method"], "partial": False})
            miss = kernel.execute(fx.ws, "check_quote", {"quote": "A sentence nobody wrote anywhere", "locator": fx.order}, b)
            self.assertEqual((miss["data"]["result"], miss["provenance"], miss["data"]["evidence_eligible"]), ("not-found", [], False))
            self.assertEqual(miss["coverage"]["source"], fx.order, "a miss says what it was looked for in")
            elsewhere = kernel.execute(fx.ws, "check_quote", {"quote": "The judge was Smith", "locator": f"{fx.order}#l1"}, b)
            self.assertEqual(elsewhere["data"]["result"], "found-elsewhere")
            note = kernel.execute(fx.ws, "check_quote", {"quote": "My own note says", "locator": fx.note}, b)
            self.assertEqual((note["data"]["result"], note["data"]["evidence_eligible"]), ("in-notes", False))

    def test_fenced_quote_guesses_cannot_be_told_apart(self):
        for fx, b in self.each():
            right, wrong, absent = (kernel.execute(fx.ws, "check_quote", {"quote": q, "locator": loc}, b) for q, loc in (
                (f"Notes about the child at school, {CANARY}", f"{fx.kid}#l1"),
                ("Nothing like it at all", f"{fx.kid}#l1"),
                ("Nothing like it at all", "src-000000000000#l1")))
            self.assertRefusal(right)
            self.assertEqual(right, wrong)
            self.assertEqual(right["error"], absent["error"])
            for loc in (fx.kid, f"{fx.kid}#l1", f"{fx.kid}#p9", fx.restricted, f"{fx.restricted}#l1", fx.secret_thread):
                for q in (CANARY, "Index-fenced", "xyz"):
                    env = kernel.execute(fx.ws, "check_quote", {"quote": q, "locator": loc}, b)
                    self.assertEqual(env, right)
                    self.assertClean(fx, env)

    def test_verify_claims_is_no_write_scoped_and_not_a_fenced_quote_oracle(self):
        fx = self.fx["court-matter"]
        before = {str(p.relative_to(fx.ws.root)): p.read_bytes() for p in fx.ws.root.rglob("*") if p.is_file()}
        answer = f'The order says “The hearing was moved to March 3, 2026.” [{fx.order}#l1].'
        env = kernel.execute(fx.ws, "verify_claims", {"answer": answer, "given": [f"{fx.order}#l1"]}, "ai")
        self.assertTrue(env["ok"])
        self.assertEqual(env["data"]["marks"]["held"], 1)
        self.assertEqual(env["provenance"], [{"kind": "place", "address": f"{fx.order}#l1"}])
        whole = kernel.execute(fx.ws, "verify_claims", {"answer": answer, "given": [fx.order]}, "ai")
        self.assertEqual(whole["data"]["marks"]["held"], 1)
        unsupplied = kernel.execute(fx.ws, "verify_claims", {"answer": answer, "given": [f"{fx.order}#l2"]}, "ai")
        self.assertEqual(unsupplied["data"]["marks"]["look"], 1)
        self.assertIn("not among the excerpts given", unsupplied["data"]["sentences"][0]["notes"][-1])
        uncited = kernel.execute(fx.ws, "verify_claims", {"answer": "A claim with no citation."}, "ai")
        self.assertEqual(uncited["data"]["marks"]["none"], 1)
        seen = []
        for quote in (f"Notes about the child at school, {CANARY}", "Nothing like it at all"):
            answer = f'Robin said "{quote}" [{fx.kid}#l1].'
            guessed = kernel.execute(fx.ws, "verify_claims", {"answer": answer, "given": [f"{fx.kid}#l1"]}, "ai")
            self.assertEqual(guessed["provenance"], [])
            self.assertEqual(guessed["withheld"], {"addresses": 1})
            sentence = guessed["data"]["sentences"][0]
            seen.append((sentence["mark"], sentence["notes"]))
            self.assertNotIn("zebracanary-kid.txt", json.dumps(guessed))
        self.assertEqual(seen[0], seen[1])
        indistinguishable = []
        for locator in (f"{fx.kid}#l1", "src-000000000000#l1"):
            claim = f'Robin said "Nothing like it at all" [{locator}].'
            result = kernel.execute(fx.ws, "verify_claims", {"answer": claim, "given": [locator]}, "ai")
            sentence = result["data"]["sentences"][0]
            indistinguishable.append((sentence["mark"], sentence["notes"], result["provenance"], result["withheld"]))
        self.assertEqual(indistinguishable[0], indistinguishable[1])
        self.assertRefusal(kernel.execute(fx.ws, "verify_claims", {"answer": answer}, "local"), "unsupported")
        after = {str(p.relative_to(fx.ws.root)): p.read_bytes() for p in fx.ws.root.rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        reply = json.loads(mcp.handle(fx.ws, rpc(1, "verify_claims", {"answer": answer, "given": [f"{fx.kid}#l1"]})))
        self.assertIn("structuredContent", reply["result"])

    def test_verification_place_containment_is_exact(self):
        sid = "src-000000000000"
        cases = (
            ("#l1", "#l1-2", True), ("#l1-2", "#l1", False), ("#l1-2", "#l1-3", True),
            ("#l1-4", "#l1-3", False), ("#p2:l4", "#p2:l4-5", True),
            ("#p2:l4-6", "#p2:l4-5", False), ("#p2:l4", "#p2", True),
            ("#p2", "#p2:l1", False), ("#m3:l2", "#m3:l1-3", True),
            ("#m4:l2", "#m3:l1-3", False), ("#row:2/col:amount", "#row:2", True),
            ("#row:2", "#row:2/col:amount", False), ("#json:/main/r", "#json:/main", True),
            ("#json:/mainly/r", "#json:/main", False), ("#frame:1250/obs:2", "#frame:1250", True),
            ("#frame:1251/obs:2", "#frame:1250", False),
        )
        for actual, given, expected in cases:
            with self.subTest(actual=actual, given=given):
                self.assertEqual(V._contained(sid + actual, sid + given), expected)

    def test_status(self):
        for fx, b in self.each():
            env = kernel.execute(fx.ws, "status", {}, b)
            self.assertTrue(env["ok"])
            self.assertEqual(env["coverage"]["total"], 7)
            self.assertEqual(env["withheld"]["sources"], env["coverage"]["fenced"])
            self.assertGreaterEqual(env["coverage"]["fenced"], 3)
            self.assertClean(fx, env)

    def test_every_refusal_has_nothing_to_leak(self):
        fx = self.fx["court-matter"]
        env = kernel.execute(fx.ws, "no-such", {}, "ai")
        self.assertRefusal(env, "unknown_operation")
        self.assertRefusal(kernel.execute(fx.ws, "find", {"query": 5}, "ai"), "invalid_argument")
        self.assertRefusal(kernel.execute(fx.ws, "find", {"query": "  "}, "ai"), "invalid_argument")
        self.assertRefusal(kernel.execute(fx.ws, "find", {"query": "x", "limit": "many"}, "ai"), "invalid_argument")
        self.assertRefusal(kernel.execute(fx.ws, "find", {"query": "x"}, "export"), "invalid_argument")
        self.assertRefusal(kernel.execute(fx.ws, "check_quote", {"quote": "x"}, "ai"), "invalid_argument")
        self.assertRefusal(kernel.execute(fx.ws, "find", {"query": "x", "limit": float("inf")}, "ai"), "invalid_argument")
        with patch.object(kernel, "MAX_BYTES", 10):
            reply = json.loads(mcp.handle(fx.ws, rpc(1, "find", {"query": "hearing"})))["result"]
            self.assertTrue(reply["isError"])
            self.assertFalse(reply["structuredContent"]["ok"])
            self.assertIn("larger", reply["content"][0]["text"])
        for arguments in ({"query": "hearing", "limit": float("inf")}, {}):
            reply = json.loads(mcp.handle(fx.ws, rpc(1, "find", arguments)))["result"]
            self.assertEqual(reply["content"][0]["text"], reply["structuredContent"]["error"]["message"])
        fenced = json.loads(mcp.handle(fx.ws, rpc(1, "show", {"locator": f"{fx.kid}#l1"})))["result"]
        self.assertEqual(fenced["content"][0]["text"], fenced["structuredContent"]["error"]["message"])
        self.assertNotIn(fx.kid, fenced["content"][0]["text"])

    def test_a_tampered_text_copy_is_refused_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "a.txt").write_text("The hearing was moved.\n", encoding="utf-8")
            ws = W.init(base / "ws", "court-matter")
            sid = S.add_paths(ws, [base / "a.txt"]).added[0]["id"]
            twin = S.twin_file(ws, S.load_meta(ws, sid))
            os.chmod(twin, 0o644)
            twin.write_text(twin.read_text(encoding="utf-8").replace("hearing", "heating"), encoding="utf-8")
            for op, args in (("show", {"locator": f"{sid}#l1"}), ("check_quote", {"quote": "The heating", "locator": sid})):
                env = kernel.execute(ws, op, args, "ai")
                self.assertRefusal(env, "unreadable")
                self.assertNotIn("heating", json.dumps(env))

    # ---------------------------------------------------------------- bounds

    def test_hard_caps_leave_coverage_and_counts(self):
        fx = self.fx["court-matter"]
        with patch.object(kernel, "MAX_FIND", 2):
            env = kernel.execute(fx.ws, "find", {"query": "hearing", "limit": 500}, "ai")
        self.assertEqual(len(env["data"]["hits"]), 2)
        self.assertEqual((env["limits"]["limit"], env["limits"]["max"], env["limits"]["may_have_more"]), (2, 2, True))
        self.assertIn("limit_adjusted", [p["code"] for p in env["problems"]])
        self.assertEqual(env["coverage"]["total"], 7)
        self.assertGreaterEqual(env["withheld"]["sources"], 3)
        self.assertEqual(len(env["provenance"]), 2)
        with patch.object(kernel, "MAX_SHOW_LINES", 2):
            env = kernel.execute(fx.ws, "show", {"locator": fx.order}, "ai")
        self.assertEqual([x["locator"] for x in env["data"]["lines"]], [f"{fx.order}#l1", f"{fx.order}#l2"])
        self.assertEqual((env["limits"]["lines_total"], env["limits"]["truncated"], env["limits"]["first_omitted"]), (6, True, f"{fx.order}#l3"))
        self.assertEqual([p["address"] for p in env["provenance"]], [f"{fx.order}#l1", f"{fx.order}#l2"], "provenance covers only what is returned")
        self.assertIn("truncated", [p["code"] for p in env["problems"]])
        with patch.object(kernel, "MAX_WHO", 1):
            env = kernel.execute(fx.ws, "coverage", {}, "ai")
        email = next(c for c in env["data"]["channels"] if c["name"] == "email")
        self.assertEqual((len(email["who"]), email["who_total"]), (1, 2))
        self.assertEqual(env["withheld"], {"items": 2})
        with patch.object(kernel, "MAX_EVIDENCE", 0):
            env = kernel.execute(fx.ws, "record", {"id": fx.record}, "ai")
        self.assertEqual((env["data"]["evidence"], env["limits"]["evidence_total"]), ([], 1))
        with patch.object(kernel, "MAX_LIST", 0):
            env = kernel.execute(fx.ws, "trace", {"item": fx.record}, "ai")
        self.assertEqual(env["data"]["came_from"], [])
        self.assertIn("came_from", env["limits"]["truncated"])

    def test_plain_text_uses_the_same_line_truncation_as_structured_content(self):
        fx = self.fx["court-matter"]
        with patch.object(kernel, "MAX_SHOW_LINES", 2):
            out = kernel.run(fx.ws, "show", {"locator": fx.order}, "ai")
            reply = json.loads(mcp.handle(fx.ws, rpc(1, "show", {"locator": fx.order})))["result"]
        text = reply["content"][0]["text"]
        self.assertEqual(text, out.text)
        self.assertEqual(reply["structuredContent"]["limits"], out.limits)
        self.assertIn("The hearing was moved", text)
        self.assertIn("Bring the blue backpack", text)
        self.assertNotIn("The judge was Smith", text)
        self.assertNotIn("Line four", text)
        self.assertIn(f"first_omitted={fx.order}#l3", text)
        self.assertIn("lines_total=6", text)

    def test_non_kernel_plain_text_has_the_common_utf8_byte_bound(self):
        fx = self.fx["court-matter"]
        with patch.object(mcp, "MAX_TEXT_BYTES", 100):
            direct = mcp.call(fx.ws, "records", {}, "ai")
            with_provenance, provenance = mcp.call_with_provenance(fx.ws, "records", {}, "ai")
            reply = json.loads(mcp.handle(fx.ws, rpc(1, "records", {})))["result"]
        text = reply["content"][0]["text"]
        self.assertEqual(text, direct)
        self.assertEqual(with_provenance, direct)
        self.assertEqual([p["address"] for p in provenance], [text.split()[0]], "only an address still in the text is given")
        self.assertLessEqual(len(text.encode("utf-8")), 100)
        self.assertIn("omitted_bytes=", text)
        self.assertIn("max_bytes=100", text)
        self.assertNotIn("structuredContent", reply)
        cut = mcp._fit_text("é" * 200, 101)
        self.assertLessEqual(len(cut.encode("utf-8")), 101)
        cut.encode("utf-8").decode("utf-8")

    def test_long_text_is_cut_and_an_oversize_envelope_is_refused(self):
        fx = self.fx["court-matter"]
        with patch.object(kernel, "MAX_STRING", 10):
            env = kernel.execute(fx.ws, "show", {"locator": f"{fx.order}#l1"}, "ai")
        self.assertEqual(env["data"]["lines"][0]["text"], "The hearin…")
        self.assertIn("text_truncated", [p["code"] for p in env["problems"]])
        with patch.object(kernel, "MAX_BYTES", 300):
            env = kernel.execute(fx.ws, "find", {"query": "hearing"}, "ai")
        self.assertRefusal(env, "too_large")
        out = kernel.Outcome("find", "ai", {"text": "é" * 200}, "")
        characters = len(json.dumps(kernel.envelope(out), ensure_ascii=False))
        with patch.object(kernel, "MAX_BYTES", characters):
            self.assertRefusal(kernel.envelope(out), "too_large")  # UTF-8 bytes, not character count, set the bound

    # ---------------------------------------------------------------- the tool server's text, unchanged

    def test_text_is_the_text_the_server_always_sent(self):
        for fx, b in self.each():
            ws = fx.ws
            find = mcp.call(ws, "find", {"query": "hearing", "limit": 1}, b)
            first = kernel.run(ws, "find", {"query": "hearing", "limit": 1}, b).data["hits"][0]
            lines = find.split("\n")
            self.assertEqual(lines[0], f"{first['locator']}  ({first['source_name']})  {first['line']}")
            self.assertRegex(lines[1], r"^Searched \d+ of 7 sources; 0 not readable; \d+ fenced and left out\. An empty search covers only what could be read\.$")
            self.assertEqual(mcp.call(ws, "find", {"query": CANARY}, b).split("\n")[0], "No match.")
            self.assertEqual(mcp.call(ws, "show", {"locator": f"{fx.order}#l1-2"}, b),
                             f"order.txt (read)\n{fx.order}#l1  The hearing was moved to March 3, 2026.\n{fx.order}#l2  Bring the blue backpack.")
            self.assertEqual(mcp.call(ws, "show", {"locator": f"{fx.note}#l1"}, b),
                             f"mynote.txt (read; notes: never evidence)\n{fx.note}#l1  My own note says hearing matters.")
            self.assertEqual(mcp.call(ws, "check_quote", {"quote": "The hearing was moved", "locator": fx.order}, b), "found word for word at l1")
            self.assertTrue(mcp.call(ws, "check_quote", {"quote": "The judge was Smith", "locator": f"{fx.order}#l1"}, b)
                            .startswith(f"found, but at {fx.order}#l3, not at the place given"))
            self.assertTrue(mcp.call(ws, "check_quote", {"quote": "x", "locator": fx.order}, b).startswith("not found"))
            rec = mcp.call(ws, "record", {"id": fx.record}, b).split("\n")
            self.assertTrue(rec[0].startswith(f"{fx.record}  "))
            self.assertEqual(rec[2], f"quote 1: “The hearing was moved to March 3, 2026.” at {fx.order}#l1: found word for word")
            self.assertTrue(rec[3].startswith("change "))
            status = mcp.call(ws, "status", {}, b).split("\n")
            self.assertRegex(status[0], r"^7 sources; \d searchable; \d fenced and left out\.$")
            self.assertTrue(mcp.call(ws, "trace", {"item": fx.record}, b).startswith(f"{fx.record}  "))
            self.assertIn("email 2026-03-02 to 2026-03-03 (2 messages)", mcp.call(ws, "coverage", {}, b))
            self.assertIn("2 item(s) fenced from AI are left out.", mcp.call(ws, "coverage", {}, b))
            for name, args, text in (("show", {"locator": fx.kid}, f"{fx.kid} is fenced"),
                                     ("check_quote", {"quote": "x", "locator": fx.kid}, f"{fx.kid} is fenced from"),
                                     ("record", {"id": fx.hidden_record}, f"{fx.hidden_record} is fenced from"),
                                     ("trace", {"item": fx.hidden_record}, f"{fx.hidden_record} is fenced from")):
                with self.assertRaises(kernel.CollatorError) as raised:
                    mcp.call(ws, name, args, b)
                self.assertIn(text, str(raised.exception))

    # ---------------------------------------------------------------- the binding

    def talk(self, ws, messages, boundary="ai"):
        out = io.StringIO()
        mcp.serve(ws, io.StringIO("\n".join(json.dumps(m) for m in messages) + "\n"), out, boundary)
        return {r["id"]: r for r in (json.loads(line) for line in out.getvalue().splitlines())}

    def test_server_sends_the_envelope_beside_the_text(self):
        for fx, b in self.each():
            ws = fx.ws
            init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
            calls = [("find", {"query": "hearing"}), ("show", {"locator": f"{fx.order}#l1"}), ("record", {"id": fx.record}),
                     ("trace", {"item": fx.record}), ("coverage", {}), ("check_quote", {"quote": "The hearing", "locator": fx.order}),
                     ("status", {})]
            replies = self.talk(ws, [init] + [rpc(i, n, a) for i, (n, a) in enumerate(calls, 1)], b)
            for i, (name, args) in enumerate(calls, 1):
                res = replies[i]["result"]
                self.assertFalse(res["isError"])
                self.assertEqual(res["content"], [{"type": "text", "text": mcp.call(ws, name, args, b)}])
                self.assertEqual(res["structuredContent"]["operation"], name)
                self.assertTrue(res["structuredContent"]["ok"])
                self.assertEqual(res["structuredContent"]["boundary"], b)
            refused = [("show", {"locator": fx.kid}), ("record", {"id": fx.hidden_record}), ("trace", {"item": fx.kid}),
                       ("check_quote", {"quote": CANARY, "locator": fx.kid}), ("find", {}), ("show", {"locator": "bad"})]
            replies = self.talk(ws, [init] + [rpc(i, n, a) for i, (n, a) in enumerate(refused, 1)], b)
            for i, (name, args) in enumerate(refused, 1):
                res = replies[i]["result"]
                self.assertTrue(res["isError"])
                env = res["structuredContent"]
                self.assertEqual(res["content"][0]["text"], env["error"]["message"])
                self.assertEqual(env["operation"], name)
                self.assertRefusal(env, "invalid_argument" if name == "find" or args.get("locator") == "bad" else "unavailable")
                self.assertNotIn(CANARY, json.dumps(env["error"]))
                self.assertClean(fx, env)

    def test_structured_content_only_for_clients_that_know_it(self):
        fx = self.fx["court-matter"]
        for version, expected in (("2024-11-05", False), ("2025-03-26", False), ("2025-06-18", True)):
            replies = self.talk(fx.ws, [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": version}},
                                        rpc(1, "status", {})])
            self.assertEqual("structuredContent" in replies[1]["result"], expected, version)
            self.assertEqual(replies[1]["result"]["content"][0]["text"], mcp.call(fx.ws, "status", {}))
        self.assertIn("structuredContent", json.loads(mcp.handle(fx.ws, rpc(1, "status", {})))["result"], "no negotiation: structured")

    def test_other_tools_are_unchanged(self):
        fx = self.fx["court-matter"]
        replies = self.talk(fx.ws, [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                                    rpc(1, "records", {}), rpc(2, "map", {}), rpc(3, "no_such_tool", {}),
                                    rpc(4, "leave_note", {"text": "A lead for the person."})])
        for i in (1, 2):
            self.assertNotIn("structuredContent", replies[i]["result"])
        self.assertEqual(replies[3]["result"]["content"][0]["text"], "Refused: No tool named no_such_tool.")
        self.assertNotIn("structuredContent", replies[3]["result"])
        self.assertIn("Left ", replies[4]["result"]["content"][0]["text"])

    def test_tool_list_is_the_same_tools_marked_read_only(self):
        fx = self.fx["court-matter"]
        tools = {t["name"]: t for t in json.loads(mcp.handle(fx.ws, {"id": 1, "method": "tools/list"}))["result"]["tools"]}
        self.assertEqual(set(tools), {"find", "show", "records", "record", "related", "trace", "map", "check_quote", "verify_claims", "status", "lookup",
                                      "documents", "item", "brief", "coverage", "deadlines", "leave_note", "needs"})
        for name, tool in tools.items():
            self.assertEqual(tool["annotations"]["readOnlyHint"], name != "leave_note", name)
        self.assertFalse(tools["leave_note"]["annotations"]["destructiveHint"])
        self.assertTrue(set(kernel.OPERATIONS) <= set(tools))

    def test_record_and_trace_filter_log_fenced_history_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "open.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
            (base / "minor.txt").write_text("Private note from minor session.\n", encoding="utf-8")
            ws = W.init(base / "ws", "court-matter")
            open_src = S.add_paths(ws, [base / "open.txt"]).added[0]["id"]
            minor_src = S.add_paths(ws, [base / "minor.txt"], fences=["minor"]).added[0]["id"]
            rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"},
                           [("The hearing was moved to March 3, 2026.", f"{open_src}#l1")], why="open create")
            R.add_evidence(ws, rec["id"], "Private note from minor session.", f"{minor_src}#l1",
                           why="ADDED-FROM-SECRET-MINOR-COUNSELOR")
            R.remove_evidence(ws, rec["id"], 2, why="removed extra quote")
            for boundary in ("ai", "local"):
                rec_env = kernel.execute(ws, "record", {"id": rec["id"]}, boundary)
                trace_env = kernel.execute(ws, "trace", {"item": rec["id"]}, boundary)
                self.assertTrue(rec_env["ok"])
                self.assertTrue(trace_env["ok"])
                for blob in (json.dumps(rec_env), mcp.call(ws, "record", {"id": rec["id"]}, boundary),
                             json.dumps(trace_env), mcp.call(ws, "trace", {"item": rec["id"]}, boundary)):
                    self.assertNotIn("ADDED-FROM-SECRET-MINOR-COUNSELOR", blob)
                self.assertGreaterEqual(rec_env["withheld"].get("history", 0), 1)
                self.assertGreaterEqual(trace_env["withheld"].get("history", 0), 1)

    def test_held_blocks_unknown_fence_for_local_and_trace_allows_local_allowed_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "clinic.txt").write_text("Clinic summary line one.\n", encoding="utf-8")
            (base / "open.txt").write_text("Open line one.\n", encoding="utf-8")
            ws = W.init(base / "ws", "court-matter")
            health_id = S.add_paths(ws, [base / "clinic.txt"], fences=["health"]).added[0]["id"]
            open_id = S.add_paths(ws, [base / "open.txt"]).added[0]["id"]
            meta_open = S.load_meta(ws, open_id)
            self.assertTrue(kernel._held(ws, {**meta_open, "fences": ["legacy-secret"]}, "ai"))
            self.assertTrue(kernel._held(ws, {**meta_open, "fences": ["legacy-secret"]}, "local"))
            W.set_fence_policy(ws.root, "health", ["ai", "export"])
            ws = W.open_workspace(ws.root)
            self.assertTrue(kernel.execute(ws, "show", {"locator": f"{health_id}#l1"}, "local")["ok"])
            tr = kernel.execute(ws, "trace", {"item": health_id}, "local")
            self.assertTrue(tr["ok"], tr)
            self.assertRefusal(kernel.execute(ws, "trace", {"item": health_id}, "ai"), "unavailable")

    def test_mcp_deadlines_brief_and_needs_enforce_local_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = W.init(base / "ws", "court-matter")
            W.set_fence_policy(ws.root, "health", ["local", "export"])
            ws = W.open_workspace(ws.root)
            rec = R.create(ws, "deadline", {"due": "2026-12-20", "what": "LOCAL-FENCED-HEALTH-DEADLINE"},
                           fences=["health"], why="invented local-fenced deadline")
            R.flag(ws, rec["id"], "contested", True, why="invented contest")
            for tool, args in (("deadlines", {"days": 30}), ("brief", {"days": 30}), ("needs", {})):
                with self.subTest(tool=tool):
                    with self.assertRaises(kernel.Refused):
                        mcp.call(ws, tool, args, boundary="local")
                    reply = json.loads(mcp.handle(ws, rpc(1, tool, args), boundary="local"))["result"]
                    self.assertTrue(reply["isError"])
                    self.assertNotIn("LOCAL-FENCED-HEALTH-DEADLINE", reply["content"][0]["text"])

    def test_mcp_related_hides_fenced_vs_missing_existence_oracle(self):
        fx = self.fx["court-matter"]
        for fenced_item, missing_item in ((fx.hidden_record, "rec-9999"), (fx.kid, "src-000000000000")):
            r_fenced = json.loads(mcp.handle(fx.ws, rpc(1, "related", {"item": fenced_item})))["result"]
            r_missing = json.loads(mcp.handle(fx.ws, rpc(2, "related", {"item": missing_item})))["result"]
            self.assertTrue(r_fenced["isError"])
            self.assertEqual(r_fenced["content"][0]["text"], r_missing["content"][0]["text"])
            self.assertNotIn(fenced_item, r_fenced["content"][0]["text"])

    def test_mcp_serve_survives_malformed_jsonrpc_and_bad_argument_types(self):
        fx = self.fx["court-matter"]
        raw_lines = [
            "null",
            "[]",
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": [1]}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "records", "arguments": [1]}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": [1], "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "initialize", "params": [1]}),
            json.dumps(rpc(5, "deadlines", {"days": None})),
            json.dumps(rpc(6, "documents", {"name": 123})),
            json.dumps(rpc(7, "leave_note", {"text": 123})),
            json.dumps(rpc(8, "map", {"steps": "bad"})),
            json.dumps(rpc(9, "needs", {"limit": "bad"})),
            json.dumps(rpc(10, "brief", {"days": True})),
            json.dumps(rpc(11, "lookup", {"query": 123})),
            json.dumps(rpc(12, "item", {"query": None})),
            json.dumps(rpc(13, "related", {"item": 123})),
            json.dumps({"jsonrpc": "2.0", "id": 14, "method": "ping"}),
        ]
        out = io.StringIO()
        mcp.serve(fx.ws, io.StringIO("\n".join(raw_lines) + "\n"), out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(replies), len(raw_lines))
        self.assertEqual(replies[0]["error"]["code"], -32600)
        self.assertEqual(replies[1]["error"]["code"], -32600)
        self.assertEqual(replies[2]["error"]["code"], -32600)
        self.assertEqual(replies[3]["error"]["code"], -32602)
        self.assertEqual(replies[4]["error"]["code"], -32602)
        self.assertEqual(replies[5]["error"]["code"], -32600)
        for rep in replies[6:15]:
            self.assertTrue(rep["result"]["isError"], rep)
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 14, "result": {}})

    def test_retroactively_fenced_derived_and_unknown_fence_status_fail_closed(self):
        from collator import derived as D
        from collator import store

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = W.init(base / f"ws-{profile}", profile)
                strict = fence_for_index(ws.profile)

                # 1. Retroactively fenced derived item refused by kernel record & trace (never returning state.fields).
                rec = R.create(ws, "figure", {"label": "Private salary", "value": "50000", "unit": "USD"}, why="invented base")
                D.add(ws, "double_income", f"[{rec['id']}] * 2", "Double income", unit="USD", why="invented derived")
                R.set_fences(ws, rec["id"], [strict], why="retroactively restrict")
                for b in ("ai", "local"):
                    rec_env = kernel.execute(ws, "record", {"id": "derived/double_income"}, b)
                    tr_env = kernel.execute(ws, "trace", {"item": "derived/double_income"}, b)
                    self.assertRefusal(rec_env, "unavailable")
                    self.assertRefusal(tr_env, "unavailable")
                    for env in (rec_env, tr_env):
                        blob = json.dumps(env)
                        self.assertNotIn("50000", blob)
                        self.assertNotIn("100000", blob)

                # 2. Unknown fence label on readable and unreadable sources fails closed in status, find, and show.
                (base / "open_ok.txt").write_text("Open visible line for baseline.\n", encoding="utf-8")
                (base / "secret_unknown.txt").write_text("SECRET_BODY_FROM_UNKNOWN_FENCE_999\n", encoding="utf-8")
                (base / "unreadable_unknown.bin").write_bytes(b"\x00\x01\x02\xff\xfe" * 40)
                S.add_paths(ws, [base / "open_ok.txt"])
                unk_txt = S.add_paths(ws, [base / "secret_unknown.txt"]).added[0]["id"]
                unk_bin = S.add_paths(ws, [base / "unreadable_unknown.bin"]).added[0]["id"]
                for sid in (unk_txt, unk_bin):
                    meta = S.load_meta(ws, sid)
                    meta["fences"] = ["removed_plugin_fence"]
                    S.write_meta(ws, meta, "simulated removed plugin fence")
                store.rebuild(ws)

                for b in ("ai", "local"):
                    st_env = kernel.execute(ws, "status", {}, b)
                    self.assertTrue(st_env["ok"], st_env)
                    self.assertEqual(st_env["data"]["not_readable"], [])
                    self.assertEqual(st_env["coverage"]["fenced"], 2)
                    self.assertEqual(st_env["withheld"]["sources"], 2)
                    self.assertNotIn("unreadable_unknown.bin", json.dumps(st_env))
                    self.assertNotIn(unk_bin, json.dumps(st_env))

                    find_env = kernel.execute(ws, "find", {"query": "SECRET_BODY_FROM_UNKNOWN_FENCE_999"}, b)
                    self.assertTrue(find_env["ok"], find_env)
                    self.assertEqual(find_env["data"]["hits"], [])
                    self.assertEqual(find_env["coverage"]["fenced"], 2)
                    self.assertEqual(find_env["coverage"]["searched"], 1)
                    self.assertEqual(find_env["coverage"]["total"], 3)
                    self.assertNotIn("secret_unknown.txt", json.dumps(find_env))

                    show_env = kernel.execute(ws, "show", {"locator": f"{unk_txt}#l1"}, b)
                    miss_env = kernel.execute(ws, "show", {"locator": "src-000000000000#l1"}, b)
                    self.assertRefusal(show_env, "unavailable")
                    self.assertEqual(show_env["error"], miss_env["error"])


if __name__ == "__main__":
    unittest.main()
