"""Slice 4: Ask (a local model's answer, checked like a draft), Collator as a Local Models Hub extension,
the page's menu and new tabs, and JSON for other tools. Made-up files; nothing is installed on this Mac
(the hub's folders and the LaunchAgents folder are temporary, and launchctl is a stand-in)."""
import contextlib
import io
import json
import os
import plistlib
import stat
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from collator import ask as A
from collator import hub as H
from collator import issues as IS
from collator import page as P
from collator import sources as S
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache
from test_assistants import FakeModel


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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.saved = {k: os.environ.get(k) for k in ("COLLATOR_CONFIG_DIR", "COLLATOR_HUB_STATE", "COLLATOR_LAUNCH_AGENTS")}
        os.environ["COLLATOR_CONFIG_DIR"] = str(self.base / "config")
        os.environ["COLLATOR_HUB_STATE"] = str(self.base / "hub")
        os.environ["COLLATOR_LAUNCH_AGENTS"] = str(self.base / "agents")
        (self.base / "order.txt").write_text("ORDER\nThe hearing was moved to March 3, 2026.\nThe motion was filed by the respondent.\n",
                                             encoding="utf-8")
        (self.base / "clinic.txt").write_text("The clinic notes the hearing stress on March 3, 2026.\n", encoding="utf-8")

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.cache.__exit__()
        self.tmp.cleanup()

    def workspace(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile, "A made-up matter")
        S.add_paths(ws, [self.base / "order.txt"])
        S.add_paths(ws, [self.base / "clinic.txt"], fences=["health"])
        return ws


class AskTests(Base):
    def test_an_answer_is_checked_like_a_draft(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                excerpts = A.gather(ws, "When was the hearing moved?")
                self.assertTrue(excerpts)
                self.assertFalse(any("clinic" in e["name"] for e in excerpts), "health is kept out of local models")
                at = excerpts[0]["address"]
                answer = (f"The hearing was moved to March 3, 2026 [{at}]. The order says “The hearing was moved to March 3, 2026.” [{at}]. "
                          f"It was moved because of a storm [{at}]. The judge was unhappy. The order says “The hearing was cancelled.” [{at}].")
                model = FakeModel(answer)
                try:
                    r = A.ask(ws, "When was the hearing moved?", url=model.url)
                finally:
                    model.close()
                self.assertEqual(r["marks"], {"held": 2, "cited": 1, "look": 0, "wrong": 1, "none": 1}, r["sentences"])
                sent = json.dumps(model.state["asked"])
                self.assertNotIn("clinic notes", sent, "nothing kept out of local models is sent")
                self.assertEqual(len(list((ws.root / "asks").glob("ask-*.json"))), 1, "each ask is kept")
                self.assertIn("a lead", A.as_text(r))

                code, out = run(["fences", "health", "--allow", "local", "--why", "my own local model may read it", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                ws = W.open_workspace(ws.root)
                self.assertTrue(any("clinic" in e["name"] for e in A.gather(ws, "hearing stress clinic")))


    def test_thinking_is_off_unless_asked(self):
        ws = self.workspace("court-matter")
        for setting, sent in ((None, "none"), ("on", None)):
            with self.subTest(thinking=setting):
                saved = os.environ.pop("COLLATOR_LLM_THINKING", None)
                if setting:
                    os.environ["COLLATOR_LLM_THINKING"] = setting
                model = FakeModel("The hearing was moved to March 3, 2026.")
                try:
                    r = A.ask(ws, "When was the hearing moved?", url=model.url)
                finally:
                    model.close()
                    os.environ.pop("COLLATOR_LLM_THINKING", None)
                    if saved is not None:
                        os.environ["COLLATOR_LLM_THINKING"] = saved
                self.assertEqual(model.state["asked"][-1].get("reasoning_effort"), sent)
                self.assertEqual(r["thinking"], bool(setting))

    def test_the_model_is_one_already_loaded(self):
        from collator.suggest import SuggestError, _model

        states = [{"id": "big-70b", "type": "llm", "state": "not-loaded"}, {"id": "small:2", "type": "vlm", "state": "loaded"},
                  {"id": "small", "type": "vlm", "state": "loaded"}, {"id": "embed", "type": "embeddings", "state": "loaded"}]
        lists = {"/api/v0/models": {"data": states}, "/v1/models": {"data": [{"id": "big-70b"}, {"id": "small"}]}}

        def send(url, payload=None):
            return lists[url.split(":1235")[1]]

        self.assertEqual(_model("http://localhost:1235/v1", send), "small", "loaded, and not a second copy")
        lists["/api/v0/models"] = {"data": states[:1]}
        with self.assertRaises(SuggestError):
            _model("http://localhost:1235/v1", send)
        lists["/api/v0/models"] = {"data": [{"id": "made-up-model"}]}   # a server with no states: its first model
        self.assertEqual(_model("http://localhost:1235/v1", send), "big-70b")


class Launchd:
    """Stands in for launchctl, with its own exit codes: 3 for a job it does not have, 36 for one still closing."""

    def __init__(self, loaded=False, closing=0, refuses=False):
        self.loaded, self.closing, self.refuses = loaded, closing, refuses

    def __call__(self, argv):
        verb, code, err = argv[1], 0, ""
        if verb == "print":
            code = 0 if self.loaded else 113
            if self.loaded and self.closing:
                self.closing -= 1
                self.loaded = self.closing > 0
        elif verb == "bootstrap":
            self.loaded = True
        elif verb == "bootout":
            if not self.loaded:
                code, err = 3, "Boot-out failed: 3: No such process"
            elif self.refuses:
                code, err = 1, "invented refusal"
            elif self.closing:
                code, err = 36, "Boot-out failed: 36: Operation now in progress"
            else:
                self.loaded = False
        return subprocess.CompletedProcess(argv, code, "", err)


class HubTests(Base):
    def test_one_entry_keeps_legacy_commands_and_reserves_stopped_ports(self):
        from collator import registry

        (self.base / "hub").mkdir()
        one = self.workspace("court-matter")
        two = self.workspace("research-archive")
        first = H.join(one, H.PORTS.start)
        extensions = self.base / "hub" / "extensions"
        receipt = Path(first["manifest"])
        saved = receipt.read_bytes()
        legacy = receipt.rename(extensions / receipt.name)
        H.install_app()
        self.assertFalse(legacy.exists())
        self.assertEqual(receipt.read_bytes(), saved)
        second = H.join(two)
        self.assertNotEqual(first["port"], second["port"])
        with self.assertRaises(H.HubError):
            H.join(two, first["port"])
        self.assertEqual([p.name for p in extensions.glob("*.json")], ["collator.app.json"])
        self.assertEqual(len(registry.entries()), 2)
        clone = self.base / "copy"
        clone.mkdir()
        (clone / "workspace.json").write_bytes((one.root / "workspace.json").read_bytes())
        copy = W.open_workspace(clone)
        self.assertIsNone(H.registered_page(copy))
        with self.assertRaises(H.HubError):
            H.join(copy)
        with self.assertRaises(H.HubError):
            H.leave(copy)
        self.assertEqual(receipt.read_bytes(), saved)
        self.assertNotEqual(json.loads(H.app_manifest().read_text())["menu"], json.loads(saved)["menu"])
        one.config["name"] = "A new display name"
        self.assertEqual(H.registered_page(one)["port"], H.PORTS.start)
        self.assertEqual(H.ext_id(one), first["id"])

    def test_join_service_and_leave(self):
        ws = self.workspace("court-matter")
        with self.assertRaises(H.HubError):
            H.join(ws)  # no hub on this computer yet
        (self.base / "hub").mkdir()
        r = H.join(ws)
        m = json.loads(Path(r["manifest"]).read_text())
        self.assertEqual((m["extension"], m["token_header"], m["run"]["verbs"]), (1, "X-Collator-Token", ["start", "restart", "stop"]))
        self.assertTrue(m["menu"].startswith(f"http://127.0.0.1:{r['port']}/"))
        self.assertTrue(m["open"].startswith(m["menu"].split("/api")[0]))
        for p in (r["manifest"], r["token"]):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(H.join(ws)["port"], r["port"], "joined again, the same port")
        calls = []

        class Done:
            def __init__(self, code=0):
                self.returncode, self.stdout, self.stderr = code, "", ""

        def fake(argv):
            calls.append(argv[1:])
            if argv[1] == "bootstrap" and [c[0] for c in calls[-2:]] == ["bootout", "bootstrap"]:
                return Done(5)  # the old service is still exiting
            return Done(1 if argv[1] == "print" and not any(c[0] == "bootstrap" for c in calls) else 0)

        self.assertEqual(H.service(ws, "start", runner=fake), "starting")
        self.assertEqual([c[0] for c in calls], ["print", "bootstrap", "kickstart"])
        H.service(ws, "restart", runner=fake)
        self.assertIn("-k", calls[-1])
        H.service(ws, "stop", runner=fake)
        self.assertEqual(calls[-1][0], "bootout")
        self.assertEqual(len(H.leave(ws, runner=fake)), 2)
        self.assertFalse(Path(r["manifest"]).exists())
        self.assertFalse(H.status(ws)["joined"])

    def test_only_the_person_registers_or_removes_a_workspace(self):
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        calls = []
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            for operation in (lambda: H.join(ws), lambda: H.join(ws, 8765), lambda: H.install_app(),
                              lambda: H.leave(ws, runner=calls.append)):
                with self.subTest(operation=operation):
                    with self.assertRaisesRegex(H.HubError, "Only the person"):
                        operation()
            for operation in (lambda: H.service(ws, "start", runner=calls.append), lambda: H.app_service("start", runner=calls.append)):
                with self.subTest(operation=operation):
                    with self.assertRaises(H.HubError):  # nothing is registered, so there is nothing to run
                        operation()
            for args in (["hub", "join", "-w", str(ws.root)], ["hub", "leave", "-w", str(ws.root)], ["hub", "app", "install"]):
                code, out = run(args)
                self.assertNotEqual(code, 0)
                self.assertIn("Only the person", out)
                self.assertNotIn(".token", out)
            self.assertEqual(run(["hub", "status", "-w", str(ws.root)])[0], 0, "status remains available")
        self.assertEqual(calls, [])
        self.assertEqual(list((self.base / "hub").rglob("*")), [])
        self.assertFalse(H.token_file(ws).exists())
        self.assertEqual(list((self.base / "agents").glob("*")) if (self.base / "agents").exists() else [], [])
        self.assertNotIn("hub", json.loads((ws.root / "workspace.json").read_text()))

    def test_an_assistant_moves_a_registered_workspace_to_another_engine(self):
        """A release is moved into use by a script an assistant may run: stop, join from the new copy, start."""
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        joined = H.join(ws)
        manifest, plist, app = Path(joined["manifest"]), Path(joined["service"]), H.app_manifest()
        key, entry = H.token(ws), app.read_bytes()
        launchd = Launchd()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), patch.object(H, "ROOT", self.base / "new-copy"), \
                patch.object(H, "launchctl", lambda *args, runner=None: launchd(["/bin/launchctl", *args])):
            for step, said in ((["service", "stop"], "stopped"), (["join"], "joined"), (["service", "start"], "starting"),
                               (["service", "stop"], "stopped")):
                code, out = run(["hub", *step, "-w", str(ws.root)])
                self.assertEqual((code, said in out, ".token" in out), (0, True, False), out)
            with self.assertRaisesRegex(H.HubError, "Only the person"):
                H.join(ws, joined["port"] + 1)
            with self.assertRaisesRegex(H.HubError, "Only the person"):
                H.leave(ws, runner=launchd)
        moved = json.loads(manifest.read_text())
        self.assertIn(str(self.base / "new-copy"), moved["run"]["command"])
        self.assertIn(str(self.base / "new-copy"), plistlib.loads(plist.read_bytes())["ProgramArguments"])
        self.assertEqual((H.registered_page(ws)["port"], H.token(ws), app.read_bytes()), (joined["port"], key, entry))

    def test_a_service_that_is_not_running_is_already_stopped(self):
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        joined = H.join(ws)
        self.assertEqual(H.service(ws, "stop", runner=Launchd()), "stopped")
        closing = Launchd(loaded=True, closing=2)  # launchd answers "in progress", and has it a little longer
        self.assertEqual(H.service(ws, "stop", runner=closing), "stopped")
        self.assertFalse(closing.loaded)
        self.assertEqual(len(H.leave(ws, runner=Launchd())), 2)
        self.assertFalse(Path(joined["manifest"]).exists())
        self.assertFalse(Path(joined["service"]).exists())

    def test_failed_bootout_preserves_service_and_registration(self):
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        joined = H.join(ws)
        manifest, plist = Path(joined["manifest"]), Path(joined["service"])
        before = (manifest.read_bytes(), plist.read_bytes(), H.token_file(ws).read_bytes())
        stuck = Launchd(loaded=True, refuses=True)
        for verb in ("stop", "restart"):
            with self.assertRaisesRegex(H.HubError, "could not (stop|unload) the service: invented refusal"):
                H.service(ws, verb, runner=stuck)
        with self.assertRaisesRegex(H.HubError, "registration was kept"):
            H.leave(ws, runner=stuck)
        self.assertEqual((manifest.read_bytes(), plist.read_bytes(), H.token_file(ws).read_bytes()), before)
        self.assertIsNotNone(H.registered_page(ws))

    def test_the_page_serves_the_menu_ask_and_issues(self):
        ws = self.workspace("research-archive")
        (self.base / "hub").mkdir()
        i = IS.add_issue(ws, "When was the hearing moved?", why="t")
        IS.add_theory(ws, i["id"], "On March 3", why="t")
        r = H.join(ws)
        key = H.token(ws)
        server, url = P.start(P.App(ws, key), r["port"])
        model = FakeModel("The hearing was moved to March 3, 2026 [rec-0001].")
        saved = os.environ.get("COLLATOR_LLM_URL")
        os.environ["COLLATOR_LLM_URL"] = model.url
        try:
            base = f"http://127.0.0.1:{r['port']}"
            with self.assertRaises(urllib.error.HTTPError) as denied:
                urllib.request.urlopen(base + "/api/menu", timeout=5)
            self.assertEqual(denied.exception.code, 403)
            self.assertNotIn(key.encode(), denied.exception.read())
            denied.exception.close()

            head = {"X-Collator-Token": key, "Content-Type": "application/json"}
            menu_req = urllib.request.Request(base + "/api/menu", headers={"X-Collator-Token": key})
            raw_menu = urllib.request.urlopen(menu_req, timeout=5).read()
            self.assertNotIn(key.encode(), raw_menu, "the menu never echoes the secret token")
            menu = json.loads(raw_menu)
            self.assertEqual(menu["menu"], 1)
            self.assertEqual(menu["id"], H.ext_id(ws))
            self.assertEqual(menu["workspace"], ws.id)
            self.assertIn("2 files", menu["summary"])
            self.assertIn("1 issue with gaps", menu["summary"])
            self.assertNotIn("hearing", json.dumps(menu).lower(), "the menu holds counts, never a record's words")
            opens = [(line.get("action") or {}).get("open", "") for line in menu["lines"] if (line.get("action") or {}).get("open")]
            self.assertTrue(opens)
            for target in opens:
                self.assertTrue(target.startswith("/#"), target)
                self.assertNotIn("?t=", target)
            self.assertTrue(H.status(ws)["answering"])

            other = urllib.request.Request(base + "/api/menu", headers={"X-Collator-Token": key, "Origin": "http://elsewhere.example", "Sec-Fetch-Site": "cross-site"})
            with self.assertRaises(urllib.error.HTTPError) as cross:
                urllib.request.urlopen(other, timeout=5)
            self.assertEqual(cross.exception.code, 403)
            cross.exception.close()

            wrong = urllib.request.Request(base + "/api/menu", headers={"X-Collator-Token": "wrong-token"})
            with self.assertRaises(urllib.error.HTTPError) as bad_tok:
                urllib.request.urlopen(wrong, timeout=5)
            self.assertEqual(bad_tok.exception.code, 403)
            bad_tok.exception.close()

            issues = json.loads(urllib.request.urlopen(urllib.request.Request(base + "/api/issues", headers=head), timeout=5).read())
            self.assertEqual(issues["issues"][0]["theories"], 1)
            asked = urllib.request.Request(base + "/api/ask", data=json.dumps({"question": "When was the hearing moved?"}).encode(),
                                           headers=head, method="POST")
            answer = json.loads(urllib.request.urlopen(asked, timeout=30).read())
            self.assertEqual(answer["question"], "When was the hearing moved?")
            self.assertTrue(answer["sentences"])
        finally:
            server.shutdown()
            server.server_close()
            model.close()
            if saved is None:
                os.environ.pop("COLLATOR_LLM_URL", None)
            else:
                os.environ["COLLATOR_LLM_URL"] = saved

    def test_a_page_started_for_the_hub_also_ends_with_its_starter(self):
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        H.join(ws)
        H.install_app()
        asked = []
        with patch.object(P, "serve", side_effect=lambda *a, **given: asked.append(given) or 0), patch("collator.store.sync"):
            for mode in (["--service", "-w", str(ws.root)], ["--hub-app"], ["--no-open"]):
                code, out = run(["page", *mode, "--until-input-closes"])
                self.assertEqual(code, 0, (mode, out))
                code, out = run(["page", *mode])
                self.assertEqual(code, 0, (mode, out))
        self.assertEqual([given.get("until") is not None for given in asked], [True, False] * 3)

    def test_page_answers_authenticates_and_checks_identity(self):
        ws = self.workspace("court-matter")
        (self.base / "hub").mkdir()
        r = H.join(ws)
        key = H.token(ws)
        menu = H.menu(ws, "canary-secret-token")
        self.assertNotIn("canary-secret-token", json.dumps(menu))
        self.assertNotIn("?t=", json.dumps(menu))
        self.assertEqual(menu["lines"][0]["action"]["open"], "/#ask")

        server, _ = P.start(P.App(ws, key, service=True), r["port"])
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        page = H.registered_page(ws)
        self.assertTrue(H.page_answers(page))
        # Token file fallback without ?t= in open URL
        self.assertTrue(H.page_answers({"port": r["port"], "token": str(H.token_file(ws)),
                                        "id": H.ext_id(ws), "workspace": ws.id}))
        # Wrong token or mismatched service identity must fail
        self.assertFalse(H.page_answers({**page, "open": f"http://127.0.0.1:{r['port']}/?t=wrong"}))
        self.assertFalse(H.page_answers({**page, "id": "collator.other"}))
        self.assertFalse(H.page_answers({**page, "workspace": "other-ws"}))
        self.assertFalse(H.page_answers({"port": r["port"]}))


class SwitchTests(Base):
    def test_a_running_page_reads_a_fence_switched_meanwhile(self):
        ws = self.workspace("court-matter")
        app = P.App(ws)
        self.assertTrue(app._ws().profile.keeps_out(["health"], "local"))
        code, out = run(["fences", "health", "--allow", "local", "--why", "my local model may read it", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        self.assertFalse(app._ws().profile.keeps_out(["health"], "local"), "the page reads the change without a restart")
        self.assertTrue(app._ws().profile.keeps_out(["health"], "ai"), "outside assistants stay shut out")


class StoreTests(Base):
    def test_one_rebuild_at_a_time(self):
        """The page answers several requests at once; a store that must be made again is made once."""
        import threading

        from collator import store

        ws = self.workspace("court-matter")
        store.drop(ws)
        calls, real = [], store.rebuild
        store.rebuild = lambda w: (calls.append(1), real(w))[1]
        try:
            threads = [threading.Thread(target=store.sync, args=(ws,)) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        finally:
            store.rebuild = real
        self.assertEqual(len(calls), 1)


    def test_a_rebuild_keeps_its_files_for_connections_open_elsewhere(self):
        """The store is made again in place: the same file, and a connection already open on it reads the new store."""
        from collator import store

        ws = self.workspace("court-matter")
        store.sync(ws)
        inode = os.stat(ws.index_path).st_ino
        reader = store.connect(ws)
        try:
            count = reader.execute("select count(*) from sources").fetchone()[0]
            store.drop(ws)
            self.assertTrue(ws.index_path.exists(), "dropped, the store is marked, not deleted")
            self.assertTrue(store.sync(ws), "a dropped store is made again")
            self.assertEqual(os.stat(ws.index_path).st_ino, inode, "the same file, made again in place")
            self.assertEqual(reader.execute("select count(*) from sources").fetchone()[0], count)
        finally:
            reader.close()

    def test_readers_and_rebuilds_at_once(self):
        """Threads reading while the store is dropped and made again: no thread fails, and nothing crashes."""
        import threading

        from collator import store

        ws = self.workspace("court-matter")
        store.sync(ws)
        failures, stop = [], threading.Event()

        def read():
            while not stop.is_set():
                try:
                    store.list_metas(ws)
                except Exception as e:  # noqa: BLE001 (any failure is the finding)
                    failures.append(repr(e))
                    return

        threads = [threading.Thread(target=read) for _ in range(4)]
        [t.start() for t in threads]
        try:
            for _ in range(5):
                store.drop(ws)
                store.sync(ws)
        finally:
            stop.set()
            [t.join() for t in threads]
        self.assertEqual(failures, [])


class JsonTests(Base):
    def test_commands_that_answer_speak_json(self):
        ws = self.workspace("court-matter")
        w = ["-w", str(ws.root)]
        i = IS.add_issue(ws, "When was the hearing moved?", why="t")
        sid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "order.txt")
        for argv in (["find", "hearing", "--json"], ["status", "--json"], ["sources", "--json"], ["trace", sid, "--json"],
                     ["related", sid, "--json"], ["issue", "show", i["id"], "--json"], ["issue", "list", "--json"],
                     ["show", f"{sid}#l2", "--json"], ["check", "--all", "--quick", "--json"]):
            code, out = run(argv + w)
            self.assertIsNotNone(json.loads(out), argv)
        code, out = run(["find", "hearing", "--json", *w])
        found = json.loads(out)["passages"]
        self.assertIn(sid, [x["locator"].split("#")[0] for x in found])
        self.assertIn(["health"], [x["fences"] for x in found], "health is found by the person, and marked")


if __name__ == "__main__":
    unittest.main()
