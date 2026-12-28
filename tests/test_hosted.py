"""A workspace hosted read-only: what each invited viewer may read, the list of viewers, and the server. Under both
profiles, on invented files; the server answers on this computer only and nothing reaches a network."""
import hashlib
import http.client
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import hosted, rules, store
from collator import viewers as VW
from collator import workspace as W

from _helpers import PROFILES, TempCache, fence_for_index
from test_kernel import AI_FENCE, CANARY, Fixture

ANN, BOB, EVE = "ann@example.test", "bob@example.test", "eve@example.test"
HEADER = "X-Test-Email"


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


def shown(env) -> str:
    """An answer as text, without the words the viewer typed."""
    env = json.loads(env) if isinstance(env, (bytes, str)) else env
    if isinstance(env.get("data"), dict):
        env = {**env, "data": {k: v for k, v in env["data"].items() if k != "query"}}
    return json.dumps(env)


def every_request(fx):
    """Each operation, aimed at what is fenced as well as what is not."""
    out = [("find", {"query": w}) for w in (CANARY, "hearing", "school", "child")]
    out += [("status", {}), ("coverage", {})]
    for sid in (fx.order, fx.thread, fx.note, fx.kid, fx.secret_thread, fx.restricted):
        out += [("show", {"locator": sid}), ("show", {"locator": f"{sid}#l1"}), ("trace", {"item": sid}),
                ("check_quote", {"quote": f"Notes about the child at school, {CANARY}", "locator": f"{sid}#l1"})]
    for rid in (fx.record, fx.hidden_record):
        out += [("record", {"id": rid}), ("trace", {"item": rid})]
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def fixture(self, profile):
        d = self.base / profile
        d.mkdir()
        fx = Fixture(d, profile)
        VW.invite(fx.ws, ANN, "counsel")
        VW.invite(fx.ws, BOB, "co-author")
        return fx


class ViewTests(Case):
    def test_a_new_viewer_is_given_nothing_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                for op, args in every_request(fx):
                    env = hosted.execute(fx.ws, ANN, op, args)
                    text = shown(env)
                    self.assertNotIn(CANARY, text, (op, args))
                    self.assertEqual(env["boundary"], "viewer")
                    for sid in fx.fenced_ids | {fx.note}:
                        if args.get("locator", "").startswith(sid) or args.get("item") == sid or args.get("id") == sid:
                            self.assertFalse(env["ok"], (op, args))
                            self.assertEqual(env["error"]["code"], "unavailable")
                            self.assertEqual(env["provenance"], [])
                self.assertTrue(hosted.execute(fx.ws, ANN, "show", {"locator": fx.order})["ok"])
                self.assertTrue(hosted.execute(fx.ws, ANN, "record", {"id": fx.record})["ok"])
                found = hosted.execute(fx.ws, ANN, "find", {"query": "hearing"})
                self.assertEqual({h["source"] for h in found["data"]["hits"]}, {fx.order, fx.thread})
                self.assertGreaterEqual(found["withheld"]["sources"], 4)

    def test_a_fenced_source_and_one_that_does_not_exist_get_the_same_answer(self):
        fx = self.fixture("court-matter")
        a = hosted.execute(fx.ws, ANN, "show", {"locator": fx.kid})
        b = hosted.execute(fx.ws, ANN, "show", {"locator": "src-000000000000"})
        self.assertEqual(a["error"], b["error"])

    def test_a_label_opened_to_one_viewer_is_open_to_that_viewer_alone(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                VW.set_open(fx.ws, ANN, [AI_FENCE[profile]], True, "needs the school notes")
                opened = hosted.execute(fx.ws, ANN, "show", {"locator": fx.kid})
                self.assertTrue(opened["ok"])
                self.assertIn(CANARY, json.dumps(opened))
                self.assertTrue(hosted.execute(fx.ws, ANN, "record", {"id": fx.hidden_record})["ok"])
                self.assertIn(fx.kid, {h["source"] for h in hosted.execute(fx.ws, ANN, "find", {"query": "school"})["data"]["hits"]})
                for op, args in every_request(fx):  # the other viewer, and what is under another label
                    self.assertNotIn(CANARY, shown(hosted.execute(fx.ws, BOB, op, args)), (op, args))
                self.assertFalse(hosted.execute(fx.ws, ANN, "show", {"locator": fx.restricted})["ok"])
                self.assertFalse(hosted.execute(fx.ws, ANN, "show", {"locator": fx.note})["ok"])
                VW.set_open(fx.ws, ANN, [AI_FENCE[profile]], False, "done")
                for op, args in every_request(fx):
                    self.assertNotIn(CANARY, shown(hosted.execute(fx.ws, ANN, op, args)), (op, args))

    def test_what_one_viewer_was_answered_is_never_kept_for_another_reader(self):
        from collator import kernel

        for profile in PROFILES:
            for first in (ANN, BOB):
                with self.subTest(profile=profile, first=first):
                    d = self.base / f"{profile}-{first}"
                    d.mkdir()
                    fx = Fixture(d, profile)
                    VW.invite(fx.ws, ANN, "counsel")
                    VW.invite(fx.ws, BOB, "co-author")
                    VW.set_open(fx.ws, ANN, [AI_FENCE[profile]], True, "why")
                    order = (ANN, BOB) if first == ANN else (BOB, ANN)
                    for _ in range(2):  # the store and every summary are made on the first reader's request
                        for who in order:
                            for op, args in (("coverage", {}), ("find", {"query": "school"}), ("status", {})):
                                text = shown(hosted.execute(fx.ws, who, op, args))
                                if who == BOB:
                                    self.assertNotIn(CANARY, text, (op, who))
                            self.assertEqual(CANARY in json.dumps(hosted.execute(fx.ws, who, "coverage", {})), who == ANN)
                        for op, args in (("coverage", {}), ("find", {"query": "school"}), ("find", {"query": CANARY}), ("status", {})):
                            self.assertNotIn(CANARY, shown(kernel.execute(fx.ws, op, args, "ai")), op)

    def test_an_unreadable_file_under_a_closed_label_is_not_named(self):
        fx = self.fixture("court-matter")
        odd = self.base / f"{CANARY}-odd.bin"
        odd.write_bytes(bytes(range(256)) * 4)
        from collator import sources as S

        sid = S.add_paths(fx.ws, [odd], fences=["notes"]).added[0]["id"]
        for op, args in (("find", {"query": "hearing"}), ("status", {}), ("coverage", {}), ("show", {"locator": sid})):
            self.assertNotIn(CANARY, shown(hosted.execute(fx.ws, ANN, op, args)), op)

    def test_what_is_kept_out_of_search_is_read_by_address_once_opened_and_never_found(self):
        fx = self.fixture("court-matter")
        label = fence_for_index(fx.ws.profile)
        VW.set_open(fx.ws, ANN, [label], True, "counsel reads it")
        self.assertTrue(hosted.execute(fx.ws, ANN, "show", {"locator": fx.restricted})["ok"])
        self.assertNotIn(fx.restricted, {h["source"] for h in hosted.execute(fx.ws, ANN, "find", {"query": "hearing"})["data"]["hits"]})

    def test_notes_opened_are_marked_never_evidence(self):
        fx = self.fixture("court-matter")
        VW.set_open(fx.ws, ANN, ["notes"], True, "context")
        shown = hosted.execute(fx.ws, ANN, "show", {"locator": fx.note})
        self.assertTrue(shown["ok"])
        self.assertTrue(shown["data"]["never_evidence"])

    def test_an_unfenced_workspace_opens_nothing_to_a_viewer(self):
        fx = self.fixture("court-matter")
        W.set_unfenced(fx.ws.root, True)
        ws = W.open_workspace(fx.ws.root)
        self.assertTrue(ws.profile.unfenced)
        for op, args in every_request(fx):
            if op != "find":  # search follows the index, which an unfenced workspace rebuilds; the answer still names nothing closed
                self.assertNotIn(CANARY, shown(hosted.execute(ws, ANN, op, args)), (op, args))
        self.assertNotIn(CANARY, shown(hosted.execute(ws, ANN, "find", {"query": CANARY})))

    def test_a_label_the_profile_does_not_define_stays_closed(self):
        fx = self.fixture("court-matter")
        meta_path = fx.ws.sources_dir / fx.order / "meta.json"
        if not meta_path.exists():
            self.skipTest("the source's description is kept elsewhere")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["fences"] = ["no-such-label"]
        os.chmod(meta_path, 0o600)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        self.assertFalse(hosted.execute(fx.ws, ANN, "show", {"locator": fx.order})["ok"])
        with self.assertRaises(VW.ViewersError):
            VW.set_open(fx.ws, ANN, ["no-such-label"], True, "try")

    def test_only_the_operations_listed_are_answered(self):
        fx = self.fixture("court-matter")
        for op in ("verify_claims", "ask", "export", "", "record_add", None):
            env = hosted.execute(fx.ws, ANN, op, {"answer": "x"})
            self.assertEqual(env["error"]["code"], "unknown_operation")

    def test_anyone_not_on_the_list_is_refused(self):
        fx = self.fixture("court-matter")
        VW.remove(fx.ws, BOB, "left the project")
        for who in (EVE, BOB, "", None, "not an address", f"{ANN},{EVE}", f"{ANN} {EVE}", 7):
            with self.assertRaises(VW.ViewersError):
                hosted.execute(fx.ws, who, "status", {})
        self.assertTrue(hosted.execute(fx.ws, " ANN@Example.Test ", "status", {})["ok"])

    def test_the_view_changes_nothing_the_workspace_keeps(self):
        fx = self.fixture("court-matter")
        VW.set_open(fx.ws, ANN, [AI_FENCE["court-matter"]], True, "why")
        view = VW.view(fx.ws, ANN)
        self.assertEqual(store._profile_fingerprint(view), store._profile_fingerprint(fx.ws))
        for labels in ([], ["notes"], [AI_FENCE["court-matter"]], [fence_for_index(fx.ws.profile)]):
            self.assertEqual(view.twin_path("src-000000000000", labels), fx.ws.twin_path("src-000000000000", labels))
        before = tree(fx.ws.root)
        for who in (ANN, BOB):
            for op, args in every_request(fx):
                hosted.execute(fx.ws, who, op, args)
        self.assertEqual(tree(fx.ws.root), before)

    def test_a_store_made_on_a_viewers_request_is_the_workspaces_own(self):
        import shutil

        from collator import index as I

        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                VW.set_open(fx.ws, ANN, [AI_FENCE[profile]], True, "why")
                shutil.rmtree(fx.ws.cache_dir)
                self.assertIn(fx.kid, {h["source"] for h in hosted.execute(fx.ws, ANN, "find", {"query": "school"})["data"]["hits"]})
                hits, cov = I.search(fx.ws, "school", exclude_ai=True)
                self.assertEqual([h.locator.source_id for h in hits], [])
                self.assertEqual(I.search(fx.ws, CANARY, exclude_ai=True)[0], [])

    def test_every_answer_is_made_in_viewer_mode(self):
        from unittest.mock import patch

        from collator import kernel

        fx = self.fixture("court-matter")
        seen = []

        def spy(ws, name, args=None, boundary="ai"):
            seen.append((rules.assistant_mode(), ws.profile.view_key, boundary))
            return kernel.error_envelope(name, boundary, "refused", "x")

        with patch.object(kernel, "execute", spy):
            hosted.execute(fx.ws, ANN, "status", {})
        self.assertEqual(seen, [(True, "viewer:", "ai")])

    def test_viewer_mode_is_assistant_mode_whatever_else_is_set(self):
        self.assertFalse(rules.assistant_mode())
        with rules.viewer_mode():
            self.assertTrue(rules.assistant_mode())
            with rules.person_view():
                self.assertTrue(rules.assistant_mode())
        self.assertFalse(rules.assistant_mode())


class ListTests(Case):
    def test_the_list_keeps_who_when_and_why(self):
        fx = self.fixture("court-matter")
        VW.set_open(fx.ws, ANN, ["health", "minor"], True, "treating clinician", by="owner")
        VW.set_open(fx.ws, ANN, ["minor"], False, "not needed")
        self.assertEqual(VW.listed(fx.ws)[ANN]["open"], ["health"])
        log = VW.entries(fx.ws)
        self.assertEqual([e["op"] for e in log], ["invite", "invite", "open", "open", "close"])
        self.assertTrue(all(e["at"] and e["by"] and e["why"] for e in log))
        self.assertEqual(log[2]["by"], "owner")
        VW.remove(fx.ws, ANN, "over")
        VW.invite(fx.ws, ANN, "back")
        self.assertEqual(VW.listed(fx.ws)[ANN]["open"], [])

    def test_changes_need_a_reason_and_make_sense(self):
        fx = self.fixture("court-matter")
        for call in (lambda: VW.invite(fx.ws, EVE, " "), lambda: VW.invite(fx.ws, ANN, "again"), lambda: VW.remove(fx.ws, EVE, "x"),
                     lambda: VW.set_open(fx.ws, EVE, ["health"], True, "x"), lambda: VW.set_open(fx.ws, ANN, [], True, "x"),
                     lambda: VW.set_open(fx.ws, ANN, ["health"], False, "x"), lambda: VW.invite(fx.ws, "nobody", "x")):
            before = (fx.ws.root / VW.FILE).read_bytes()
            with self.assertRaises(VW.ViewersError):
                call()
            self.assertEqual((fx.ws.root / VW.FILE).read_bytes(), before)

    def test_only_the_person_changes_the_list(self):
        fx = self.fixture("court-matter")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        self.addCleanup(os.environ.pop, "COLLATOR_ASSISTANT", None)
        before = (fx.ws.root / VW.FILE).read_bytes()
        for call in (lambda: VW.invite(fx.ws, EVE, "x"), lambda: VW.remove(fx.ws, ANN, "x"),
                     lambda: VW.set_open(fx.ws, ANN, ["health"], True, "x")):
            with self.assertRaises(VW.ViewersError):
                call()
        self.assertEqual((fx.ws.root / VW.FILE).read_bytes(), before)
        self.assertIn("Edit(./viewers.jsonl)", rules.claude_settings(fx.ws)["permissions"]["deny"])

    def test_a_list_that_cannot_be_read_admits_no_one(self):
        fx = self.fixture("court-matter")
        path = fx.ws.root / VW.FILE
        good = path.read_text(encoding="utf-8")
        for bad in (good + "not json\n", good + '{"op": "open", "viewer": "ann@example.test", "at": "x", "by": "x", "why": "x"}\n',
                    good + '{"op": "grant", "viewer": "ann@example.test", "at": "x", "by": "x", "why": "x"}\n',
                    good + '{"op": "invite", "viewer": "ANN@example.test", "at": "x", "by": "x", "why": "x"}\n', good + "[]\n"):
            path.write_text(bad, encoding="utf-8")
            with self.assertRaises(VW.ViewersError):
                hosted.execute(fx.ws, ANN, "status", {})
        path.write_text(good, encoding="utf-8")
        self.assertTrue(hosted.execute(fx.ws, ANN, "status", {})["ok"])

    def test_two_changes_at_once_both_stay(self):
        import threading
        from unittest.mock import patch

        fx = self.fixture("court-matter")
        real, gate, first = VW.entries, threading.Barrier(2, timeout=1), threading.local()

        def slow(ws):
            out = real(ws)
            if not getattr(first, "done", False):  # each writer's first read of the list waits for the other writer's
                first.done = True
                try:
                    gate.wait()
                except threading.BrokenBarrierError:
                    pass
            return out

        errors = []

        def do(call):
            try:
                call()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        with patch.object(VW, "entries", slow):
            threads = [threading.Thread(target=do, args=(c,)) for c in (lambda: VW.remove(fx.ws, ANN, "access ended"),
                                                                        lambda: VW.set_open(fx.ws, BOB, ["health"], True, "why"))]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])
        now = VW.listed(fx.ws)
        self.assertNotIn(ANN, now)
        self.assertEqual(now[BOB]["open"], ["health"])

    def test_a_reason_keeps_any_character(self):
        fx = self.fixture("court-matter")
        for n, why in enumerate(("Review\u2028approved", "two\nlines", "tab\there", "next\x85line", "sep\u2029", "form\x0cfeed")):
            who = f"v{n}@example.test"
            VW.invite(fx.ws, who, why)
            self.assertEqual([e["why"] for e in VW.entries(fx.ws) if e["viewer"] == who], [why.strip()])
        self.assertTrue(hosted.execute(fx.ws, ANN, "status", {})["ok"])

    def test_the_commands(self):
        import contextlib
        import io

        from collator.cli import main

        fx = self.fixture("court-matter")
        w = ["-w", str(fx.ws.root)]

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = main([*args, *w])
                except SystemExit as e:
                    code = e.code
            return code, out.getvalue()

        self.assertEqual(run("viewers", "add", EVE, "--why", "reviewer")[0], 0)
        self.assertEqual(run("viewers", "open", EVE, "health", "--why", "reviews the clinic letters")[0], 0)
        code, out = run("viewers")
        self.assertEqual(code, 0)
        self.assertIn(f"{EVE}  invited", out)
        self.assertIn("open: health", out)
        code, out = run("viewers", "--json")
        self.assertEqual([r["viewer"] for r in json.loads(out)], [ANN, BOB, EVE])
        self.assertNotEqual(run("viewers", "open", EVE, "health")[0], 0)
        self.assertNotEqual(run("viewers", "open", EVE, "nope", "--why", "x")[0], 0)
        self.assertIn("reviews the clinic letters", run("viewers", "log")[1])
        self.assertEqual(run("viewers", "remove", EVE, "--why", "done")[0], 0)
        self.assertNotIn(EVE, run("viewers")[1])


class ServerTests(Case):
    def serve(self, fx, **kw):
        self.audit_path = self.base / f"audit-{len(list(self.base.glob('audit-*')))}.jsonl"
        server, audit = hosted.start(fx.ws, hosted.header_identity(HEADER), self.audit_path, **kw)
        self.addCleanup(audit.close)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        return audit

    def request(self, method, path, who=ANN, body=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {} if who is None else {HEADER: who}
        if method == "POST":
            h.update({"Content-Type": "application/json", "X-Collator-Viewer": "1"})
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        conn.request(method, path, body=raw if raw is not None else (None if body is None else json.dumps(body)), headers=h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data

    def audit_lines(self):
        return [json.loads(line) for line in self.audit_path.read_text(encoding="utf-8").splitlines()]

    def test_a_viewer_reads_through_the_server_and_nothing_fenced_leaves(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                self.serve(fx)
                before = tree(fx.ws.root)
                for op, args in every_request(fx):
                    r, data = self.request("POST", f"/api/op/{op}", body=args)
                    self.assertEqual(r.status, 200, (op, args))
                    self.assertNotIn(CANARY, shown(data), (op, args))
                r, data = self.request("POST", "/api/op/find", body={"query": "hearing"})
                self.assertEqual({h["source"] for h in json.loads(data)["data"]["hits"]}, {fx.order, fx.thread})
                self.assertEqual(tree(fx.ws.root), before)
                written = self.audit_path.read_text(encoding="utf-8")
                self.assertNotIn(CANARY, written.replace(f"{CANARY}-", ""))
                self.assertNotIn("hearing", written)
                reads = [e for e in self.audit_lines() if e["event"] == "read"]
                self.assertEqual(len(reads), len(every_request(fx)) + 1)
                self.assertTrue(all(e["viewer"] == ANN and e["at"] for e in reads))
                self.assertIn(f"{fx.order}#l1", reads[-1]["addresses"])
                asked = [e for e in reads if e["operation"] == "show" and e["asked"] == fx.kid]
                self.assertTrue(asked and not asked[0]["ok"] and asked[0]["code"] == "unavailable")

    def test_the_page_and_who_it_is_for(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        r, data = self.request("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn(b'<script src="/hosted.js"></script>', data)
        self.assertNotIn(b"<script>", data)
        self.assertNotIn(b"style=", data)
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", csp)
        self.assertNotIn("unsafe", csp)
        for name in ("Strict-Transport-Security", "X-Frame-Options", "Referrer-Policy", "X-Content-Type-Options"):
            self.assertTrue(r.getheader(name), name)
        self.assertEqual(r.getheader("Cache-Control"), "no-store")
        self.assertNotIn("Python", r.getheader("Server") or "")
        for path in ("/hosted.js", "/hosted.css", "/favicon.svg"):
            self.assertEqual(self.request("GET", path, who=None)[0].status, 200)
        r, data = self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1"})
        me = json.loads(data)
        self.assertEqual((me["viewer"], me["open"], me["operations"]), (ANN, [], list(hosted.OPERATIONS)))
        self.assertEqual(self.request("GET", "/healthz", who=None)[1], b"ok\n")

    def test_no_one_else_is_answered(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        for who in (None, EVE, "", "nobody"):
            for method, path in (("GET", "/"), ("GET", "/api/me"), ("POST", "/api/op/status")):
                r, data = self.request(method, path, who=who, body={} if method == "POST" else None,
                                       headers={"X-Collator-Viewer": "1"})
                self.assertEqual(r.status, 403, (who, path))
                self.assertNotIn(fx.ws.name.encode(), data)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.putrequest("POST", "/api/op/status")
        for name, value in ((HEADER, ANN), (HEADER, EVE), ("Content-Type", "application/json"), ("X-Collator-Viewer", "1"), ("Content-Length", "2")):
            conn.putheader(name, value)
        conn.endheaders(b"{}")
        self.assertEqual(conn.getresponse().status, 403)  # two identities are none
        conn.close()
        self.assertTrue(any(e["event"] == "refused" for e in self.audit_lines()))
        VW.remove(fx.ws, ANN, "access ended")
        self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 403)

    def test_nothing_but_the_read_only_routes_exists(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        before = tree(fx.ws.root)
        for path in ("/api/op/verify_claims", "/api/op/ask", "/api/add", "/api/record", "/api/open", "/api/op/", "/api/op/find/x", "/"):
            self.assertEqual(self.request("POST", path, body={"query": "x"})[0].status, 404, path)
        for path in ("/api/state", "/api/op/find", "/exports/x.html", "/views/x", "/viewers.jsonl", "/../viewers.jsonl", "/records/log.jsonl"):
            self.assertEqual(self.request("GET", path)[0].status, 404, path)
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            self.assertEqual(self.request(method, "/api/op/find")[0].status, 501, method)
        self.assertEqual(tree(fx.ws.root), before)

    def test_another_web_page_cannot_ask(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        for headers in ({"X-Collator-Viewer": None}, {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"},
                        {"Content-Type": "text/plain"}, {"Content-Type": "application/x-www-form-urlencoded"}):
            self.assertEqual(self.request("POST", "/api/op/status", body={}, headers=headers)[0].status, 403, headers)
        self.assertEqual(self.request("GET", "/api/me")[0].status, 403)
        self.assertEqual(self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1", "Sec-Fetch-Site": "cross-site"})[0].status, 403)
        self.assertIsNone(self.request("POST", "/api/op/status", body={})[0].getheader("Access-Control-Allow-Origin"))

    def test_bad_requests_are_refused(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        self.assertEqual(self.request("POST", "/api/op/find", raw="not json")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/op/find", raw="[1]")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/op/find", raw="x" * (hosted.MAX_BODY + 1))[0].status, 413)
        r, data = self.request("POST", "/api/op/find", body={})
        self.assertEqual((r.status, json.loads(data)["error"]["code"]), (200, "invalid_argument"))
        r, data = self.request("POST", "/api/op/find", body={"query": "hearing", "limit": 10 ** 9})
        self.assertLessEqual(len(json.loads(data)["data"]["hits"]), 100)

    def test_a_request_that_cannot_be_written_down_is_refused(self):
        fx = self.fixture("court-matter")
        audit = self.serve(fx)
        self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 200)
        real, audit.fd = audit.fd, os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(setattr, audit, "fd", real)
        r, data = self.request("POST", "/api/op/find", body={"query": "hearing"})
        self.assertEqual(r.status, 503)
        self.assertNotIn(b"hearing was moved", data)
        self.assertEqual(self.request("GET", "/")[0].status, 503)

    def test_a_workspace_changed_before_the_first_request_is_read_again(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        cfg = fx.ws.root / "workspace.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data["name"] = "Beta"
        st = cfg.stat()
        cfg.write_text(json.dumps(data), encoding="utf-8")
        os.utime(cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        for _ in range(2):
            r, body = self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1"})
            self.assertEqual(json.loads(body)["workspace"], "Beta")

    def test_an_audit_line_is_whole_or_the_request_is_refused(self):
        from unittest.mock import patch

        fx = self.fixture("court-matter")
        audit = self.serve(fx)
        real = os.write

        def short(fd, data):
            return real(fd, data[:10]) if fd == audit.fd else real(fd, data)

        with patch.object(hosted.os, "write", short):
            r, body = self.request("POST", "/api/op/find", body={"query": "hearing"})
        if r.status == 200:
            self.assertEqual(self.audit_lines()[-1]["operation"], "find")
        else:
            self.assertEqual(r.status, 503)

    def test_an_audit_file_that_is_there_already_is_closed_to_others(self):
        fx = self.fixture("court-matter")
        path = self.base / "old-audit.jsonl"
        path.write_text("", encoding="utf-8")
        os.chmod(path, 0o644)
        audit = hosted.Audit(path)
        self.addCleanup(audit.close)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        (self.base / "a-folder").mkdir()
        with self.assertRaises(OSError):
            hosted.Audit(self.base / "a-folder")
        link = self.base / "a-link.jsonl"
        os.symlink(path, link)
        with self.assertRaises(OSError):
            hosted.Audit(link)

    def test_an_assistant_cannot_start_the_server(self):
        fx = self.fixture("court-matter")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        self.addCleanup(os.environ.pop, "COLLATOR_ASSISTANT", None)
        with self.assertRaises(hosted.HostedError):
            hosted.start(fx.ws, hosted.header_identity(HEADER), self.base / "a.jsonl")
        with self.assertRaises(hosted.HostedError):
            hosted.serve(fx.ws, HEADER, self.base / "a.jsonl")
        self.assertFalse((self.base / "a.jsonl").exists())

    def test_only_its_own_address_is_answered_when_no_host_name_is_given(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 200)
        self.assertEqual(self.request("POST", "/api/op/status", body={}, headers={"Host": f"localhost:{self.port}"})[0].status, 200)
        for host in ("evil.test", f"evil.test:{self.port}", "127.0.0.1", f"127.0.0.1:{self.port + 1}"):
            self.assertEqual(self.request("POST", "/api/op/status", body={}, headers={"Host": host})[0].status, 421, host)
            self.assertEqual(self.request("GET", "/", headers={"Host": host})[0].status, 421, host)
        with self.assertRaises(hosted.HostedError):
            hosted.start(fx.ws, hosted.header_identity(HEADER), self.base / "b.jsonl", bind="0.0.0.0")

    def test_a_viewer_removed_mid_request_gets_an_answer(self):
        fx = self.fixture("court-matter")
        audit = self.serve(fx)
        real = audit.write

        def write_then_remove(event):
            real(event)
            if event.get("event") == "me" and ANN in VW.listed(fx.ws):
                VW.remove(fx.ws, ANN, "access ended")

        audit.write = write_then_remove
        r, body = self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1"})
        self.assertIn(r.status, (200, 403))
        self.assertEqual(self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1"})[0].status, 403)

    def test_refused_and_malformed_requests_are_written_down_too(self):
        fx = self.fixture("court-matter")
        self.serve(fx, per_minute=2)
        self.assertEqual(self.request("POST", "/api/op/find", raw="not json")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/op/find", raw="[1]")[0].status, 400)
        self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 429)
        events = [(e["event"], e.get("viewer"), e.get("operation")) for e in self.audit_lines()]
        self.assertEqual(events, [("malformed", ANN, "find"), ("malformed", ANN, "find"), ("limited", ANN, "status")])

    def test_a_workspace_changed_before_the_server_starts_is_read_as_it_is(self):
        fx = self.fixture("court-matter")
        cfg = fx.ws.root / "workspace.json"
        data = json.loads(cfg.read_text(encoding="utf-8"))
        data["name"] = "Beta"
        st = cfg.stat()
        cfg.write_text(json.dumps(data), encoding="utf-8")
        os.utime(cfg, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        self.serve(fx)  # with the workspace as it was opened before the change
        self.assertEqual(json.loads(self.request("GET", "/api/me", headers={"X-Collator-Viewer": "1"})[1])["workspace"], "Beta")

    def test_a_line_cut_short_by_a_failure_does_not_spoil_the_next(self):
        import errno
        from unittest.mock import patch

        fx = self.fixture("court-matter")
        audit = self.serve(fx)
        real, calls = os.write, []

        def failing(fd, data):
            if fd != audit.fd:
                return real(fd, data)
            calls.append(1)
            if len(calls) == 1:
                return real(fd, bytes(data[:10]))
            raise OSError(errno.ENOSPC, "No space left on device")

        with patch.object(hosted.os, "write", failing):
            self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 503)
        self.assertEqual(self.request("POST", "/api/op/find", body={"query": "hearing"})[0].status, 200)
        lines = self.audit_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[-1])["operation"], "find")

    def test_an_audit_file_with_another_name_elsewhere_is_refused(self):
        other = self.base / "something-else.txt"
        other.write_text("mine\n", encoding="utf-8")
        os.chmod(other, 0o644)
        os.link(other, self.base / "audit-link.jsonl")
        with self.assertRaises(OSError):
            hosted.Audit(self.base / "audit-link.jsonl")
        self.assertEqual((other.stat().st_mode & 0o777, other.read_text(encoding="utf-8")), (0o644, "mine\n"))

    def test_viewer_mode_is_set_for_the_program_before_the_first_request_can_arrive(self):
        from unittest.mock import patch

        fx = self.fixture("court-matter")
        seen = []
        real = hosted.ThreadingHTTPServer

        def listening(*args, **kw):
            seen.append(os.environ.get("COLLATOR_ASSISTANT"))
            return real(*args, **kw)

        self.addCleanup(os.environ.pop, "COLLATOR_ASSISTANT", None)
        with patch.object(hosted, "ThreadingHTTPServer", listening), patch.object(hosted, "_wait", side_effect=KeyboardInterrupt), \
                patch("builtins.print"):
            hosted.serve(fx.ws, HEADER, self.base / "serve-audit.jsonl")
        self.assertEqual(seen, ["1"])

    def test_the_names_answered_on_the_usual_ports(self):
        self.assertEqual(hosted.own_names(8790), ["127.0.0.1:8790", "localhost:8790"])
        self.assertEqual(hosted.own_names(80), ["127.0.0.1:80", "localhost:80", "127.0.0.1", "localhost"])

    def test_the_host_name_and_the_pace(self):
        fx = self.fixture("court-matter")
        self.serve(fx, host_names=("records.example.test",), per_minute=3, bind="127.0.0.1")
        self.assertEqual(self.request("POST", "/api/op/status", body={})[0].status, 421)
        ok = {"Host": "records.example.test"}
        codes = [self.request("POST", "/api/op/status", body={}, headers=ok)[0].status for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        self.assertEqual(self.request("POST", "/api/op/status", who=BOB, body={}, headers=ok)[0].status, 200)

    def test_the_audit_file_is_the_owners_alone(self):
        fx = self.fixture("court-matter")
        self.serve(fx)
        self.assertEqual(self.audit_path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
