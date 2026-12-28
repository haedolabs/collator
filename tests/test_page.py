"""The page's server: it answers only with its key and only on this computer, under both profiles."""
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

from collator import CollatorError, addons, page, page_photos, page_regions, page_sites, photo_auto, registry, sources as S
from collator import workspace as W
from collator.page import App, start

from _helpers import GROWTH_RINGS, PROFILES, TempCache


class PageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.settings = patch.dict(os.environ, COLLATOR_CONFIG_DIR=str(self.base / "config"),
                                   COLLATOR_HUB_STATE=str(self.base / "hub"), COLLATOR_LAUNCH_AGENTS=str(self.base / "agents"))
        self.settings.start()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")

    def tearDown(self):
        self.settings.stop()
        self.cache.__exit__()
        self.tmp.cleanup()

    def request(self, path, data=None, headers=None, key=True):
        h = dict(headers or {})
        if key:
            h["X-Collator-Token"] = self.app.token
        req = urllib.request.Request(self.base_url + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def upload(self, path, name, data, extra=None):
        b = uuid.uuid4().hex
        body = f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: text/plain\r\n\r\n'.encode() + data + b"\r\n"
        for k, v in (extra or {}).items():
            body += f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
        body += f"--{b}--\r\n".encode()
        return self.request(path, body, {"Content-Type": f"multipart/form-data; boundary={b}"})

    def test_a_photo_tab_takes_up_the_run_that_waits_and_asks_once_a_minute(self):
        ws = W.open_workspace(W.init(self.base / "ws", "research-archive").root)
        registry.register(ws)
        self.app, view = App(ws), "?w=" + registry.view_id(ws.root)
        server, url = start(self.app)
        self.base_url = url.split("/?")[0]
        clock, asked = [1000.0], []
        waits, held = {"looks": 0, "sites": 0}, {"photos": 3, "why": "it did not answer", "again": time.time() + 1800, "set_up": True}

        def listing(tab, after=0):
            """Ask for a tab's list `after` seconds, and wait for what that sets off to end."""
            clock[0] += after
            code, body = self.request("/api/" + tab + view)
            self.assertEqual(code, 200, body)
            for one in [t for t in threading.enumerate() if t.name == "collator-prepare"]:
                one.join(30)
            return begun.call_count

        try:
            with patch.object(photo_auto.program, "RUNS", True), patch.dict(os.environ, COLLATOR_AUTO="1"), patch.dict(page._PREPARED, clear=True), \
                    patch.object(page, "time", Mock(monotonic=lambda: clock[0])), patch.object(photo_auto, "start", return_value=True) as begun, \
                    patch.object(photo_auto, "waiting", side_effect=lambda ws: asked.append(ws) or dict(waits)), patch.object(photo_auto, "unanswered", side_effect=lambda ws: held), \
                    patch.object(page_regions, "listing", return_value={}), patch.object(page_sites, "listing", return_value={}), patch.object(page_photos, "queue", return_value={}):
                self.assertEqual([listing(tab) for tab in ("regions", "sites", "photos")], [0, 0, 0], "nothing waits but what is held back for an hour")
                self.assertEqual(len(asked), 1, "each request has a page of its own, and the workspace is asked about once")
                self.assertEqual([listing(tab, 61) for tab in ("regions", "sites", "photos")], [0, 0, 0])
                self.assertEqual(len(asked), 4)
                held["again"] = time.time() - 1
                self.assertEqual((listing("sites", 10), listing("sites", 51)), (0, 1), "the hour is over, and the readings are asked for again")
                held = None
                self.assertEqual(listing("regions", 61), 1)
                waits["sites"] = 2
                self.assertEqual(listing("photos", 61), 2)
                with patch.object(photo_auto, "resume", side_effect=CollatorError("the log cannot be read")) as tried:
                    self.assertEqual((listing("regions", 61), tried.call_count), (2, 1), "the tab opens all the same")
        finally:
            server.shutdown()
            server.server_close()

    def test_the_tab_icon(self):
        """The logo is the page's tab icon: the same for everyone, so it is served without the key, on this computer only."""
        self.app = App()
        server, url = start(self.app)
        self.base_url = url.split("/?")[0]
        try:
            page = self.request("/?t=" + self.app.token, key=False)[1]
            self.assertIn(b'<link rel="icon" type="image/svg+xml" href="/favicon.svg">', page)
            code, icon = self.request("/favicon.svg", key=False)
            self.assertEqual((code, icon[:4]), (200, b"<svg"))
            for path in ("/favicon.png", "/favicon.ico"):
                code, icon = self.request(path, key=False)
                self.assertEqual((code, icon[:8]), (200, b"\x89PNG\r\n\x1a\n"), path)
            self.assertEqual(self.request("/favicon.svg", headers={"Host": "attacker.example"}, key=False)[0], 403)
            self.assertIn(b'aria-label="Collator"', page, "the name, drawn in the header")
            self.assertIn(b'id="accent"', page, "the color setting")
            for path, head in (("/libre-franklin-400.woff2", b"wOF2"), ("/libre-franklin-500.woff2", b"wOF2"), ("/lines.svg", b"<svg")):
                code, body = self.request(path, key=False)
                self.assertEqual((code, body[:len(head)]), (200, head), path)
            code, body = self.request("/api/accent", key=False)
            self.assertEqual(code, 200)
            self.assertRegex(json.loads(body)["color"], r"^#[0-9a-f]{6}$")
        finally:
            server.shutdown()

    def test_every_view_keeps_its_controls_apart_from_what_scrolls(self):
        html = page.page_html()
        calls = [line.strip() for line in html.splitlines() if re.search(r"= tab\(", line)]
        self.assertGreaterEqual(len(calls), 6)
        for line in calls:
            self.assertRegex(line, r"const \{top, v\} = tab\(", "a view takes both parts")
        self.assertIn('{root: v, rootMargin: "800px"}', html, "more pictures load ahead of the part that scrolls")
        self.assertNotIn("innerHeight", html, "a map is drawn to the height that scrolls, not the window's")

    def test_switching_tabs_keeps_the_hub_uploads_and_exports_in_their_workspace(self):
        first = W.init(self.base / "case", PROFILES[0], "First")
        registry.register(first)
        self.app = App(hub_app=True)
        server, url = start(self.app)
        self.base_url = url.split("/?")[0]
        headers = {"Content-Type": "application/json"}
        try:
            other = self.base / "archive"
            body = json.dumps({"path": str(other), "profile": PROFILES[1], "tab": True}).encode()
            code, result = self.request("/api/init", body, headers)
            self.assertEqual(code, 200, result)
            scoped = "?w=" + json.loads(result)["view"]
            first_view = "?w=" + registry.view_id(first.root)
            self.assertEqual(json.loads(self.request("/api/state" + scoped)[1])["workspace"]["name"], "archive")
            self.assertIsNone(json.loads(self.request("/api/state")[1])["workspace"])
            self.assertEqual(json.loads(self.request("/api/state" + first_view)[1])["workspace"]["name"], "First")
            self.assertEqual(self.request("/api/open", json.dumps({"path": str(other)}).encode(), headers)[0], 400)
            registry.register(W.init(self.base / "late", "basic", "From another agent"))
            listing = json.loads(self.request("/api/state" + scoped)[1])
            self.assertIn("From another agent", [ws["name"] for ws in listing["workspaces"]])
            self.assertEqual(self.request("/api/state" + scoped, key=False)[0], 403)
            self.assertEqual(self.request("/api/status?w=missing")[0], 400)
            self.assertEqual(self.upload("/api/add" + scoped, "archive.txt", b"Only the archive.")[0], 200)
            self.assertEqual(json.loads(self.request("/api/status" + first_view)[1])["sources"], 0)
            self.assertEqual(json.loads(self.request("/api/status" + scoped)[1])["sources"], 1)
            name = "timeline-2026-01-01.html"
            (first.root / "exports" / name).write_text("first")
            (other / "exports" / name).write_text("second")
            export = "/exports/" + name + "?t=" + self.app.token
            self.assertEqual(self.request(export + "&" + scoped[1:])[1], b"second")
            self.assertEqual(self.request(export + "&" + first_view[1:])[1], b"first")
            self.assertEqual(json.loads(self.request("/api/menu" + scoped)[1])["summary"], "Choose a workspace in Collator.")
        finally:
            server.shutdown()
            server.server_close()

    def test_the_page_and_its_guards(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                self.app = App()
                server, url = start(self.app)
                self.base_url = url.split("/?")[0]
                try:
                    self.assertEqual(self.request("/", key=False)[0], 403)
                    code, page = self.request("/?t=" + self.app.token, key=False)
                    self.assertEqual(code, 200)
                    self.assertIn(b'<select id="wsselect"', page)
                    self.assertNotIn(b"__TOKEN__", page)
                    self.assertEqual(self.request("/api/state", key=False)[0], 403)
                    code, body = self.request("/api/state", headers={"Host": "attacker.example"})
                    self.assertEqual(code, 403, "a request naming another host is refused")
                    self.assertIsNone(json.loads(self.request("/api/state")[1])["workspace"])
                    self.assertEqual(self.request("/api/status")[0], 400, "no workspace yet")

                    root = self.base / f"ws-{profile}"
                    code, body = self.request("/api/init", json.dumps({"path": str(root), "profile": profile}).encode(), {"Content-Type": "application/json"})
                    self.assertEqual(code, 200, body)
                    self.assertEqual(json.loads(body)["workspace"]["profile"], profile)

                    code, body = self.upload("/api/add", "order.txt", (self.base / "order.txt").read_bytes())
                    self.assertEqual(json.loads(body)["added"][0]["status"], "read")
                    hits = json.loads(self.request("/api/find?q=hearing")[1])["hits"]
                    self.assertEqual(hits[0]["source"], "order.txt")
                    code, body = self.request("/api/show?loc=" + urllib.request.quote(hits[0]["locator"]))
                    self.assertEqual(json.loads(body)["lines"][0]["text"], "The hearing was moved to March 3, 2026.")

                    draft = "It says “The hearing was moved to March 3, 2026.” and “The parties shall sell the house.”".encode()
                    code, body = self.upload("/api/check", "draft.txt", draft)
                    report = json.loads(body)
                    self.assertEqual(report["counts"], {"stop": 1, "ok": 1})
                    self.assertTrue(Path(report["report"]).exists())

                    ws = W.open_workspace(root)
                    fence = next(l for l, s in ws.profile.fences.items() if "index" in s["keeps_out"])
                    code, body = self.upload("/api/add", "private.txt", b"A privileged note.\n", {"fence": fence})
                    pid = json.loads(body)["added"][0]["id"]
                    shown = json.loads(self.request("/api/show?loc=" + pid)[1])
                    self.assertEqual(shown["lines"], [], "fenced text is shown only when asked for")
                    shown = json.loads(self.request("/api/show?loc=" + pid + "&fenced=1")[1])
                    self.assertEqual(shown["lines"][0]["text"], "A privileged note.")

                    trace = json.loads(self.request("/api/trace?item=" + urllib.request.quote(hits[0]["locator"].split("#")[0]))[1])
                    self.assertEqual(trace["name"], "order.txt")
                    self.assertTrue(any("Fingerprint" in c for c in trace["came_from"]))
                    self.assertIn("rests_on_it", trace)
                    self.assertEqual(self.request("/api/trace?item=nonsense")[0], 400, "an unknown item is a plain refusal")
                    self.assertIn("records", json.loads(self.request("/api/find?q=hearing")[1]))
                    code, page = self.request("/?t=" + self.app.token, key=False)
                    self.assertIn(b"traceView", page)

                    self.assertEqual(json.loads(self.request("/api/status")[1])["sources"], 2)
                    self.assertEqual(json.loads(self.request("/api/records")[1])["records"], [])
                    code, body = self.request("/api/timeline/export", b"{}", {"Content-Type": "application/json"})
                    self.assertTrue(all(Path(p).exists() for p in json.loads(body)["files"]))
                    self.assertIn(str(root.resolve()), json.loads(self.request("/api/state")[1])["recent"])
                finally:
                    server.shutdown()

    def test_show_asks_first_only_for_what_a_fence_holds_back(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"show-{profile}", profile)
                fence = next(l for l, s in ws.profile.fences.items() if "index" in s["keeps_out"])
                self.app = App(ws)
                server, url = start(self.app)
                self.base_url = url.split("/?")[0]
                try:
                    pid = json.loads(self.upload("/api/add", "private.txt", b"An invented note.\n", {"fence": fence})[1])["added"][0]["id"]

                    def shown(asked=False):
                        return json.loads(self.request("/api/show?loc=" + pid + ("&fenced=1" if asked else ""))[1])

                    def assert_held():
                        self.assertEqual((shown()["held"], shown()["lines"]), ([fence], []))
                        self.assertEqual(shown(asked=True)["lines"][0]["text"], "An invented note.")

                    def changed(change, *args):  # the page reads the workspace again when workspace.json's time changes
                        path = ws.root / "workspace.json"
                        before = path.stat().st_mtime_ns
                        change(ws.root, *args)
                        os.utime(path, ns=(before + 10**9, before + 10**9))

                    assert_held()
                    changed(W.set_unfenced, True)
                    opened = shown()
                    self.assertEqual((opened["held"], opened["fenced"]), ([], [fence]), "marked, and not held")
                    self.assertEqual(opened["lines"][0]["text"], "An invented note.")
                    for boundary in ("index", "local", "ai", "export"):
                        changed(W.set_closed_fence, fence, [boundary])
                        assert_held()
                    changed(W.set_closed_fence, fence, [])
                    self.assertEqual(shown()["held"], [])
                    changed(W.set_unfenced, False)
                    assert_held()
                finally:
                    server.shutdown()
                    server.server_close()

    def test_one_dropdown_serves_two_engines_in_the_same_ui(self):
        from collator import hub

        class OlderPage(App):
            def state(self, unused):
                state = super().state(unused)
                state.pop("workspaces")
                state.pop("plugin_controls")
                state["workspace"].pop("view")
                state["version"] = "older-test-version"
                return state

        base = self.base / "hub"
        base.mkdir()
        with patch.dict(os.environ, COLLATOR_HUB_STATE=str(base), COLLATOR_LAUNCH_AGENTS=str(self.base / "agents")):
            self.app = App(hub_app=True)
            shell, url = start(self.app)
            self.addCleanup(shell.server_close)
            self.addCleanup(shell.shutdown)
            self.base_url = url.split("/?")[0]
            addons.add(GROWTH_RINGS)
            workspaces = []
            for profile, page_class in zip(PROFILES, (OlderPage, App)):
                ws = W.init(self.base / profile, profile)
                key = hub.token(ws, create=True)
                backend, _ = start(page_class(ws, token=key, service=True))
                self.addCleanup(backend.server_close)
                self.addCleanup(backend.shutdown)
                hub.join(ws, backend.server_address[1])
                req = json.dumps({"path": str(ws.root), "tab": True}).encode()
                code, payload = self.request("/api/open", req, {"Content-Type": "application/json"})
                self.assertEqual(code, 200, payload)
                self.assertNotIn(key.encode(), payload)
                view = "?w=" + json.loads(payload)["view"]
                state = json.loads(self.request("/api/state" + view)[1])
                self.assertEqual(state["workspace"]["profile"], profile)
                self.assertNotIn(key, json.dumps(state))
                if page_class is OlderPage:
                    self.assertEqual(state["engine_version"], "older-test-version")
                workspaces.append((ws, view))
            first, second = workspaces
            # This installed engine predates plugin endpoints. Manage its plugins with that
            # installation's existing CLI, without changing the other workspace or the picker.
            with patch.object(OlderPage, "plugin_select", side_effect=AssertionError("not an older route")):
                data = json.dumps({"id": "plots", "install": True}).encode()
                code, result = self.request("/api/plugins/select" + first[1], data, {"Content-Type": "application/json"})
                self.assertEqual(code, 200, result)
                self.assertEqual([p["id"] for p in json.loads(result)["plugins"] if p["installed"]], ["plots"])
                self.assertFalse(any(p["installed"] for p in json.loads(self.request("/api/plugins" + second[1])[1])["plugins"]))
                self.assertEqual(json.loads(self.request("/api/data-sources" + first[1])[1]), {"editions": []})
            self.assertEqual(self.upload("/api/add" + first[1], "only-first.txt", b"First sample.")[0], 200)
            self.assertEqual(json.loads(self.request("/api/status" + first[1])[1])["sources"], 1)
            self.assertEqual(json.loads(self.request("/api/status" + second[1])[1])["sources"], 0)
            self.assertEqual(self.request("/api/status" + first[1], key=False)[0], 403)
            name = "timeline-2026-11-20.html"
            (first[0].root / "exports" / name).write_text("first engine export")
            self.assertEqual(self.request("/exports/" + name + first[1] + "&t=" + self.app.token)[1], b"first engine export")
            menu_unauth_code, menu_unauth_body = self.request("/api/menu", key=False)
            self.assertEqual(menu_unauth_code, 403)
            self.assertNotIn(self.app.token.encode(), menu_unauth_body)
            menu_auth_code, menu_auth_body = self.request("/api/menu", key=True)
            self.assertEqual(menu_auth_code, 200)
            self.assertNotIn(self.app.token.encode(), menu_auth_body)
            self.assertEqual([m.name for m in (base / "extensions").glob("*.json")], ["collator.app.json"])
            # Reload a bookmarked workspace with its engine stopped, then check the private service
            # still serves just that folder, even when another tab is using a different engine.
            backend.shutdown()
            backend.server_close()
            def start_second(workspace, verb):
                self.assertEqual((workspace.root, verb), (second[0].root, "start"))
                service, _ = start(App(workspace, token=key, service=True), hub.registered_page(workspace)["port"])
                self.addCleanup(service.server_close)
                self.addCleanup(service.shutdown)
            with patch.object(hub, "service", side_effect=start_second) as launch:
                reopened = json.loads(self.request("/api/state" + second[1])[1])
                self.assertEqual(reopened["workspace"]["root"], str(second[0].root))
                launch.assert_called_once()
            self.base_url = "http://127.0.0.1:" + str(backend.server_address[1])
            headers = {"X-Collator-Token": key, "Content-Type": "application/json"}
            self.assertEqual(self.request("/api/status" + first[1], headers=headers, key=False)[0], 400)
            self.assertEqual(self.request("/api/open", req, headers, key=False)[0], 400)

    def test_menu_requires_token_and_never_leaks_secret_for_workspace_app(self):
        ws = W.init(self.base / "guard02-ws", "court-matter")
        secret = self.base / "minor-note.txt"
        secret.write_text("secret-minor-canary\n", encoding="utf-8")
        S.add_paths(ws, [secret], fences=["minor"])
        self.app = App(ws)
        server, url = start(self.app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base_url = url.split("/?")[0]

        code, body = self.request("/api/menu", key=False)
        self.assertEqual(code, 403)
        self.assertNotIn(self.app.token.encode(), body)

        code, body = self.request("/api/menu", key=True)
        self.assertEqual(code, 200)
        self.assertNotIn(self.app.token.encode(), body)
        self.assertNotIn(b"?t=", body)
        menu = json.loads(body)
        self.assertEqual(menu["menu"], 1)
        self.assertEqual(menu["lines"][0]["action"]["open"], "/#ask")

    def test_serve_refuses_assistant_mode(self):
        from collator import CollatorError
        from collator import page as P

        ws = W.init(self.base / "assistant-serve", "court-matter")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(CollatorError, "AI assistant"):
                P.serve(ws, open_browser=False)

    def test_a_page_started_by_a_program_stops_when_that_program_lets_go(self):
        import contextlib
        import io
        import threading

        from collator import page as P

        theirs, ours = os.pipe()
        ended = []

        def run():
            with os.fdopen(theirs, "rb") as until, contextlib.redirect_stdout(io.StringIO()):
                ended.append(P.serve(open_browser=False, until=until))

        opened = []
        with patch.object(P.webbrowser, "open", opened.append):
            page = threading.Thread(target=run, daemon=True)
            page.start()
            page.join(0.5)
            self.assertTrue(page.is_alive(), "it serves while the other end is held")
            self.assertEqual(opened, [], "it was started with no browser")
            os.write(ours, b"something else\nopen\n")
            for _ in range(100):
                if opened:
                    break
                page.join(0.05)
            self.assertEqual(len(opened), 1, "asked to open, it opens once")
            self.assertRegex(opened[0], r"^http://127\.0\.0\.1:\d+/\?t=\S+$")
            self.assertTrue(page.is_alive())
            os.close(ours)
            page.join(10)
        self.assertEqual(ended, [0])

    def test_a_browser_that_is_slow_or_fails_neither_holds_nor_stops_the_page(self):
        import threading

        from collator import page as P

        entered, release = threading.Event(), threading.Event()

        def slow(url):
            entered.set()
            release.wait(10)

        for browser, what in ((slow, "slow"), (lambda url: (_ for _ in ()).throw(OSError("no browser")), "failing")):
            with self.subTest(browser=what), patch.object(P.webbrowser, "open", browser):
                theirs, ours = os.pipe()
                stop = threading.Event()
                with os.fdopen(theirs, "rb") as until:
                    asked = threading.Thread(target=P._asked, args=(until, stop, "http://127.0.0.1:1/?t=made-up"), daemon=True)
                    asked.start()
                    os.write(ours, b"open\n")
                    if what == "slow":
                        self.assertTrue(entered.wait(5))
                    asked.join(0.3)
                    self.assertFalse(stop.is_set(), "the page goes on while its starter holds on")
                    os.close(ours)
                    asked.join(5)
                    self.assertTrue(stop.is_set(), "and stops when its starter lets go, whatever the browser does")
        release.set()

    def test_timeline_and_export_enforce_describes_fences(self):
        from collator import tables as TB

        ws = W.init(self.base / "describes-ws", "court-matter")
        secret = self.base / "secret.txt"
        secret.write_text("Private note about the minor.\n", encoding="utf-8")
        open_doc = self.base / "public.txt"
        open_doc.write_text("Public order text.\n", encoding="utf-8")
        S.add_paths(ws, [secret], fences=["minor"])
        S.add_paths(ws, [open_doc])
        docs = self.base / "docs.csv"
        docs.write_text(
            "id,date,title,file\n"
            "d1,2026-04-01,SECRET-DESCRIBES-CANARY,secret.txt\n"
            "d2,2026-04-02,OPEN-PUBLIC-ROW,public.txt\n",
            encoding="utf-8",
        )
        TB.add_table(ws, docs, name="docs", schema={"id": "id", "describes": "file"}, why="test describes fence")
        app = App(ws)
        tl = app.timeline({})
        self.assertEqual([e["summary"] for e in tl["entries"]], ["OPEN-PUBLIC-ROW"])
        self.assertEqual(tl["left_out"]["fenced"], 1)
        self.assertNotIn("SECRET-DESCRIBES-CANARY", json.dumps(tl))

        exported = app.timeline_export({})
        for file_path in exported["files"]:
            content = Path(file_path).read_text(encoding="utf-8")
            self.assertNotIn("SECRET-DESCRIBES-CANARY", content)
            self.assertIn("OPEN-PUBLIC-ROW", content)

    def test_post_rejects_bad_content_length_and_non_dict_json(self):
        import socket

        ws = W.init(self.base / "post-guards", "court-matter")
        self.app = App(ws)
        server, url = start(self.app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base_url = url.split("/?")[0]
        port = server.server_address[1]

        def raw_post(path, headers_text, body=b""):
            req = (
                f"POST {path} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"X-Collator-Token: {self.app.token}\r\n"
                f"{headers_text}"
                "Connection: close\r\n\r\n"
            ).encode("ascii") + body
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(req)
                chunks = []
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
            raw = b"".join(chunks)
            head, _, payload = raw.partition(b"\r\n\r\n")
            status = int(head.split(b"\r\n", 1)[0].split()[1])
            return status, payload

        for bad_cl in ("Content-Length: -1\r\n", "Content-Length: abc\r\n", "Content-Length: 1_000\r\n",
                       "Content-Length: 2\r\nContent-Length: 2\r\n"):
            with self.subTest(header=bad_cl.strip()):
                status, payload = raw_post("/api/ask", bad_cl, b"{}")
                self.assertEqual(status, 400, payload)

        for non_dict in (b"[]", b'"str"', b"123", b"null", b"true"):
            with self.subTest(body=non_dict):
                code, payload = self.request("/api/open", non_dict, {"Content-Type": "application/json"})
                self.assertEqual(code, 400, payload)
                self.assertIn("object", json.loads(payload)["error"])

    def test_multipart_upload_with_duplicate_basenames_keeps_both_files(self):
        ws = W.init(self.base / "dup-upload", "court-matter")
        self.app = App(ws)
        server, url = start(self.app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base_url = url.split("/?")[0]

        b = uuid.uuid4().hex
        body = (
            f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="a/report.txt"\r\n'
            f'Content-Type: text/plain\r\n\r\nFIRST FILE CONTENT\n\r\n'
            f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="b/report.txt"\r\n'
            f'Content-Type: text/plain\r\n\r\nSECOND FILE CONTENT\n\r\n'
            f'--{b}--\r\n'
        ).encode("utf-8")
        code, payload = self.request("/api/add", body, {"Content-Type": f"multipart/form-data; boundary={b}"})
        self.assertEqual(code, 200, payload)
        result = json.loads(payload)
        self.assertEqual(len(result["added"]), 2)
        self.assertEqual(result["already"], [])
        self.assertEqual([item["name"] for item in result["added"]], ["report.txt", "report.txt"])
        texts = {
            json.loads(self.request("/api/show?loc=" + item["id"])[1])["lines"][0]["text"]
            for item in result["added"]
        }
        self.assertEqual(texts, {"FIRST FILE CONTENT", "SECOND FILE CONTENT"})

if __name__ == "__main__":
    unittest.main()
