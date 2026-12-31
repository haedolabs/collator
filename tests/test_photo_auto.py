"""The run that prepares what the photo tabs show by itself once photos come in, on invented photos of painted panels."""
import contextlib
import io
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from collator import CollatorError, addons, cli, clip_stills, local_batch, media, needs, packages, page_browse, page_labels, page_lapse, page_regions, page_sites, photo_auto, photo_fits, photo_lapse, photo_looks, photo_pairs, photo_reading, photo_regions, photo_sites, program, workspace
from extractors import visual
from _helpers import GROWTH_RINGS, TempCache
from test_media import Model as Labels, clip
from test_photo_regions import manifest, view
from test_photo_sites import MAP, Shot, panel, under

PATIENCE = 180  # seconds a process of its own is given on a busy computer
ONCE = ["looks", "sites", "pictures", "frames", "lapse", "readings"]  # the steps of a run


def person():
    """The environment of a shell no assistant opened, so that a process started in it is the person's."""
    from collator.rules import AI_SHELL_MARKS

    return {key: value for key, value in os.environ.items() if key not in (*AI_SHELL_MARKS, "COLLATOR_ASSISTANT")}


class Hub:
    """Stands in for the Local Models Hub: takes batches, and answers each question by its own schema unless `silent`, which it
    falls for good with the batch that comes once `until()` is true."""

    def __init__(self):
        self.batches, self.silent, self.until, self.sure, self.came = [], False, lambda: False, 95, threading.Event()
        self.hangs, self.status, self.name, self.kind, self.let_go = None, 200, "local-models", "vlm", threading.Event()
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle(self):
                with contextlib.suppress(ConnectionError):  # whoever asked has given up
                    super().handle()

            def reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path == hub.hangs:
                    hub.let_go.wait(PATIENCE)
                if hub.status != 200:
                    return self.reply(hub.status, {"error": "busy"})
                if self.path == "/hub/health":
                    return self.reply(200, {"ok": True, "hub": hub.name})
                if self.path == "/api/v0/models" and hub.hangs != "/v1/models":
                    return self.reply(200, {"data": [{"id": "reader", "type": hub.kind, "state": "loaded"}]})
                if self.path == "/v1/models":
                    return self.reply(200, {"data": [{"id": "reader", "type": hub.kind, "state": "loaded"}]})
                if not self.path.startswith("/hub/batches/"):
                    return self.reply(404, {"error": "no such page"})
                jobs = hub.batches[int(self.path.split("/")[3].partition("?")[0])]["jobs"]
                if "/results" not in self.path:
                    return self.reply(200, {"state": "running", "done": 0 if hub.silent else len(jobs), "of": len(jobs)})
                if hub.silent:
                    return self.reply(404, {"error": "not yet"})
                body = jobs[int(self.path.rpartition("-")[2])]["body"]
                self.reply(200, {"results": [{"custom_id": self.path.rpartition("=")[2], "ok": True, "response": {"choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(hub.answer(body["response_format"]["json_schema"]["schema"]))}}]}}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == hub.hangs:
                    hub.let_go.wait(PATIENCE)
                    return self.reply(503, {"error": "busy"})
                if self.path != "/hub/batches":
                    return self.reply(200, {"ok": True})
                hub.silent = hub.silent or hub.until()
                hub.batches.append(body)
                hub.came.set()
                self.reply(202, {"ok": True, "job": str(len(hub.batches) - 1), "run_id": "r"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, schema):
        return {key: value["enum"][0] if value.get("enum") else {"integer": self.sure, "number": self.sure / 100, "array": [], "boolean": False}.get(value.get("type"), "x")
                for key, value in schema["properties"].items()}

    def close(self):
        if self.server.socket.fileno() < 0:
            return
        self.let_go.set()
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(sys.platform == "darwin", "pictures are read on macOS")
class AutoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.world = panel(Path(cls.shop.name) / "panel.png", 40)

    @classmethod
    def tearDownClass(cls):
        cls.shop.cleanup()

    def setUp(self):
        environment = mock.patch.dict(os.environ, {**person(), "COLLATOR_AUTO": "0", "COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.addCleanup(self.ended)
        self.ws = workspace.init(self.folder / "ws", "research-archive")
        workspace.set_fence_policy(self.ws.root, "sealed", ["ai"])
        (self.folder / "package.json").write_text(json.dumps(manifest(MAP)))
        packages.install(self.ws, self.folder / "package.json")
        self.ws, self.taken = workspace.open_workspace(self.ws.root), itertools.count(1)

    def as_the_program(self):
        held = program.running()
        held.__enter__()
        self.addCleanup(held.__exit__, None, None, None)
        os.environ["COLLATOR_AUTO"] = "1"

    def ended(self):
        """No process a test started is left behind it."""
        for child in photo_auto._STARTED:
            if child.poll() is None:
                # macOS refuses this for a group whose members are dead and not collected yet.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        photo_auto._STARTED.clear()

    def shot(self, day, turn=0.0, span=300):
        n = next(self.taken)
        return Shot(450 + 0.31 * n, 450, span + 9 * n, turn).take(self.world, self.folder / f"shot-{n}.jpg"), f"2026-03-{day:02d}T10:00:00"

    def photo(self, day, turn=0.0, subject="car", **more):
        path, when = self.shot(day, turn)
        return media.add(self.ws, [path], subject, package="garage", modality="photo", captured_at=when, text="skip", **more)["captures"][0]["source_id"]

    def command(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main([*argv, "-w", str(self.ws.root)])
        return code, out.getvalue()

    def said(self, *argv):
        code, text = self.command(*argv, "--json")
        self.assertEqual(code, 0, text)
        return json.loads(text)

    def footage(self, **more):
        """A clip registered as an add-on registers its own: straight into the record, and no run is asked for."""
        path, when = self.shot(5)
        film = clip(self.folder / f"{path.stem}.mp4", path)
        more = more or {"subject_type": "collection"}
        return media.add(self.ws, [film], "films", captured_at=when, text="skip", **more)["captures"][0]["source_id"]

    def scanned(self, sid):
        return sid in clip_stills.on_file(self.ws, photo_regions.visible(self.ws)[0])

    def test_opening_a_page_or_a_tab_looks_through_no_clip_for_the_first_time(self):
        sid = self.footage()
        self.as_the_program()
        says = "1 clip(s) not looked through yet"
        self.assertFalse(photo_auto.resume(self.ws))
        self.assertEqual((photo_auto._STARTED, photo_auto.asked(self.ws)), ([], False))
        with mock.patch.object(clip_stills, "_read", side_effect=AssertionError("looked through")):
            listed = page_sites.listing(self.ws)
            self.assertEqual((listed["run"]["running"], listed["readings"]), (False, {"done": 0, "of": 0}))
            self.assertIn(says, listed["unscanned"])
            page_regions.listing(self.ws)
            self.until(lambda: not photo_regions.progress(self.ws)["running"], "the looks did not end")
        for command in (("status",), ("needs",), ("media", "auto", "--status"), ("media", "sites")):
            text = self.command(*command)[1]
            self.assertIn(says, text)
            self.assertNotIn("Read for this so far", text)
            self.assertIn("collator media auto", text)
            self.assertNotIn("Everything is prepared", text)
        self.assertEqual(self.said("status")["visual"]["preparing"], {"running": False, "waiting": 0, "clips": 1})
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.assertTrue(self.scanned(sid))
        self.assertEqual(photo_auto.new_clips(self.ws), 0)
        self.assertNotIn("unscanned", page_sites.listing(self.ws))
        for command in (("status",), ("media", "sites")):
            self.assertNotIn("looked through", self.command(*command)[1])

    def test_a_page_prepares_the_rest_and_a_request_made_meanwhile_is_done_whole(self):
        sid, _ = self.footage(), self.photo(1)
        self.as_the_program()
        with mock.patch.object(photo_auto.subprocess, "Popen"):
            self.assertTrue(photo_auto.resume(self.ws), "the photo waits")
        photo_auto._STARTED.clear()
        photo_auto.run(self.ws)
        self.assertEqual((photo_auto.waiting(self.ws), photo_auto.new_clips(self.ws), self.scanned(sid)), ({"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, 1, False))
        with mock.patch.object(photo_auto.subprocess, "Popen") as begun:
            self.assertFalse(photo_auto.resume(self.ws), "the clip alone starts nothing")
            begun.assert_not_called()
        real, rounds = photo_auto._cut, []

        def cut(ws, tell):
            rounds.append(self.scanned(sid))
            if len(rounds) == 1:
                photo_auto.ask(self.ws)
            return real(ws, tell)

        photo_auto.ask(self.ws, clips=False)
        with mock.patch.object(photo_auto, "_cut", cut):
            photo_auto.run(self.ws)
        self.assertEqual((rounds[:2], photo_auto.asked(self.ws)), ([False, True], False))

    def test_a_time_lapse_is_made_with_no_first_look_through_a_clip(self):
        sid = self.footage(package="garage", subject_type="participant")
        self.photo(1), self.photo(9)
        with mock.patch.object(clip_stills, "_read", side_effect=AssertionError("looked through")) as read:
            photo_auto.ask(self.ws, clips=False)
            steps = {row["step"]: row for row in photo_auto.run(self.ws)["steps"]}
            self.assertEqual((steps["lapse"]["made"], [row for row in steps.values() if "stopped" in row]), (1, []))
            for file in photo_lapse.Kept(self.ws).path.parent.glob("lapses.sqlite*"):
                file.unlink()
            listed = page_sites.listing(self.ws)
            self.assertIn("1 clip(s) not looked through yet", listed["unscanned"])
            page_lapse.one(self.ws, listed["sites"][0]["id"])
            self.until(lambda: not page_sites.progress(self.ws)["running"], "the time-lapse was not made")
            self.assertTrue(page_lapse.one(self.ws, listed["sites"][0]["id"])["ready"])
            read.assert_not_called()
        self.as_the_program()
        with mock.patch.object(photo_auto.subprocess, "Popen") as begun:
            self.assertFalse(photo_auto.resume(self.ws), "the clip alone starts nothing")
            begun.assert_not_called()
        self.assertFalse(self.scanned(sid))

    def test_an_intake_and_a_lost_run_of_one_look_through_a_clip(self):
        self.as_the_program()
        path, when = self.shot(5)
        film = clip(self.folder / "intake.mp4", path)
        self.assertEqual(self.command("media", "add", str(film), "--subject", "car", "--package", "garage", "--captured-at", when, "--text", "skip")[0], 0)
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        sid, = media._state(self.ws)
        self.assertTrue(self.scanned(sid))
        new, doing = photo_auto._asked(self.ws, "person")[0], photo_auto._doing(self.ws, "person")[0]
        for name, lose in (("before it began", lambda: None), ("in the middle", lambda: os.replace(new, doing))):
            with self.subTest(name):
                shutil.rmtree(self.ws.cache_dir / "sites", ignore_errors=True)
                photo_auto.ask(self.ws)
                lose()
                self.assertFalse(self.scanned(sid))
                self.assertTrue(photo_auto.resume(self.ws))
                self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
                self.assertTrue(self.scanned(sid))

    def held(self):
        """The requests on file, by name."""
        return sorted(file.name for file in (self.ws.cache_dir / "auto").glob("*") if file.name.startswith(("asked-", "doing-")))

    def forget(self):
        for name in self.held():
            (self.ws.cache_dir / "auto" / name).unlink()

    def test_a_request_for_everything_is_never_made_less(self):
        everything, page = (lambda: photo_auto.ask(self.ws)), (lambda: photo_auto.ask(self.ws, clips=False))
        for asks, whole in (((page,), False), ((everything,), True), ((everything, page), True), ((page, everything), True)):
            for ask in asks:
                ask()
            self.assertEqual(photo_auto._take(self.ws, "person"), whole)
            page()
            self.assertEqual(photo_auto._take(self.ws, "person"), whole, "the one a run was killed at still holds")
            self.assertTrue(all(name.startswith("doing-") for name in self.held()))
            self.forget()
        photo_auto._folder(self.ws)

    def test_a_request_made_while_another_is_taken_is_never_lost(self):
        """Another process asks for everything at each point where it could, whatever is on file by then."""
        names = ("asked-person", "asked-person-all", "doing-person", "doing-person-all")
        steps = {(os, "replace"): os.replace, (os, "link"): os.link, (Path, "exists"): Path.exists, (Path, "unlink"): Path.unlink,
                 (Path, "read_bytes"): Path.read_bytes}

        def take(at, clips):
            """Take what is on file, with a request slipped in at the `at`th point: what came of it, and whether there was such a point."""
            count, busy = itertools.count(), []

            def slip():
                if next(count) == at:
                    busy.append(True)
                    photo_auto.ask(self.ws, clips=clips)
                    busy.clear()
                    slipped.append(at)

            def around(real):
                def step(*args, **more):
                    if busy:
                        return real(*args, **more)
                    slip()
                    try:
                        return real(*args, **more)
                    finally:
                        slip()
                return step

            slipped = []
            with contextlib.ExitStack() as stack:
                for (place, name), real in steps.items():
                    stack.enter_context(mock.patch.object(place, name, around(real)))
                whole = photo_auto._take(self.ws, "person")
            return whole, bool(slipped)

        photo_auto._folder(self.ws)
        slips = 0
        for size in range(len(names) + 1):
            for there in itertools.combinations(names, size):
                for clips in (True, False):
                    for at in itertools.count():
                        self.forget()
                        for name in there:
                            (self.ws.cache_dir / "auto" / name).write_bytes(b"")
                        whole, slipped = take(at, clips)
                        if not slipped:
                            break
                        slips += 1
                        with self.subTest(there=there, clips=clips, at=at):
                            self.assertTrue(photo_auto.asked(self.ws))
                            if clips or {"asked-person-all", "doing-person-all"} & set(there):
                                self.assertTrue(whole or "asked-person-all" in self.held(), self.held())
        self.assertGreater(slips, 100)

    def test_a_run_an_earlier_version_left_is_taken_up_with_no_first_look_through_a_clip(self):
        """That version gave a page's request and an intake's the same name."""
        sid = self.footage()
        self.as_the_program()
        for day, name in enumerate(("asked-person", "doing-person"), 1):
            with self.subTest(name):
                self.photo(day)
                (photo_auto._folder(self.ws) / name).touch()
                self.assertTrue(photo_auto.resume(self.ws))
                self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
                self.assertFalse(self.scanned(sid))
                self.assertEqual((photo_auto.waiting(self.ws), photo_auto.new_clips(self.ws)), ({"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, 1))
                self.assertIn("1 clip(s) not looked through yet", self.command("media", "auto", "--status")[1])

    def test_an_intake_looks_through_clips_only_where_it_holds_one(self):
        sid = self.footage()
        self.as_the_program()
        self.assertEqual(self.take_in(1)[0], 0)
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        self.assertFalse(self.scanned(sid))
        self.assertEqual((photo_auto.waiting(self.ws), photo_auto.new_clips(self.ws)), ({"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, 1))
        self.assertIn("1 clip(s) not looked through yet", self.command("media", "auto", "--status")[1])
        path, when = self.shot(5)
        batch = self.folder / "batch"
        batch.mkdir()
        shutil.copy(self.shot(5)[0], batch / "photo.jpg")
        clip(batch / "film.mp4", path)
        for fence in ((), ("--fence", "sealed")):  # what an assistant may not see is still a clip
            with self.subTest(fence=fence), mock.patch.object(photo_auto, "start", return_value=True) as begun, \
                    mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"} if fence else {}):
                for holds, given in ((True, batch), (False, batch / "photo.jpg")):
                    code, text = self.command("media", "add", str(given), "--subject", "car", "--package", "garage", "--captured-at", when, "--text", "skip", *fence)
                    self.assertEqual(code, 0, text)
                    self.assertEqual(begun.call_args.kwargs, {"clips": holds})
        self.assertEqual(self.command("media", "add", str(batch), "--subject", "car", "--package", "garage", "--captured-at", when, "--text", "skip")[0], 0)
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        self.assertTrue(self.scanned(sid), "a clip registered before is looked through too")
        self.assertEqual(photo_auto.new_clips(self.ws), 0)

    def test_a_page_asks_where_the_cache_folder_has_no_hard_links(self):
        self.photo(1)
        self.as_the_program()
        with mock.patch.object(os, "link", side_effect=OSError(45, "Operation not supported")):
            self.assertTrue(photo_auto.resume(self.ws))
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0})
        self.assertEqual(self.held(), [])

    def test_a_status_with_only_clips_left_says_so_plainly(self):
        self.footage()
        said = self.command("media", "auto", "--status")[1]
        self.assertIn("Everything else is prepared for the photo tabs. 1 clip(s) not looked through yet, which is done only when asked for. "
                      "To look through them: collator media auto", said)
        self.assertNotIn("0 photo(s)", said)

    def test_a_clip_that_failed_to_open_waits_for_another_explicit_run(self):
        sid = self.footage()
        with mock.patch.object(visual, "scan", side_effect=CollatorError("The clip could not be read.")):
            self.assertEqual([row["source_id"] for row in photo_sites.catch_up(self.ws)["errors"]], [sid])
        self.assertFalse(self.scanned(sid))
        photo_fits.Kept(self.ws).settle(["clip:" + photo_regions.visible(self.ws)[0][sid]["sha256"]])
        with mock.patch.object(visual, "scan", wraps=visual.scan) as scan:
            photo_sites.catch_up(self.ws, clips=False)
            scan.assert_not_called()
            left = photo_auto.new_clips(self.ws)
            photo_sites.catch_up(self.ws)
            photo_sites.catch_up(self.ws)
            self.assertEqual((left, scan.call_count, self.scanned(sid), photo_auto.new_clips(self.ws)), (1, 1, True, 0))

    def test_a_clip_that_never_opens_starts_no_run_on_a_visit(self):
        sid = self.footage()
        with mock.patch.object(visual, "scan", side_effect=CollatorError("The clip could not be read.")) as scan:
            for n in (1, 2):
                photo_auto.finish(self.ws)
                self.assertFalse(photo_auto.asked(self.ws))
                self.assertEqual(self.visits(), 0)
                self.assertFalse(page_sites.listing(self.ws)["run"]["running"])
                self.assertEqual(scan.call_count, n)
            self.assertEqual(photo_auto.new_clips(self.ws), 1)
            self.assertFalse(self.scanned(sid))

    def test_a_damaged_scan_of_a_clip_counts_as_none(self):
        sid = self.footage()
        meta = photo_regions.visible(self.ws)[0][sid]
        folder = clip_stills._made(clip_stills._folder(self.ws))
        file = folder / (clip_stills._name(meta) + ".json")
        self.addCleanup(folder.chmod, 0o700)
        for name, damage in (("garbage", lambda: file.write_bytes(os.urandom(400))), ("no object", lambda: file.write_text("[1, 2]")),
                             ("empty track", lambda: file.write_text('{"duration_ms": 200, "frames": 6, "tracks": [null]}')),
                             ("missing stills", lambda: file.write_text('{"duration_ms": 200, "frames": 6, "tracks": [{"track": 0}]}')),
                             ("missing time", lambda: file.write_text('{"duration_ms": 200, "frames": 6, "tracks": [{"track": 0, "from_ms": 0, "to_ms": 200, "stills": [{}]}]}')),
                             ("no tracks", lambda: file.write_text('{"duration_ms": 200, "frames": 6, "tracks": 3}')), ("closed", lambda: file.chmod(0)),
                             ("a folder", lambda: (file.chmod(0o600), file.unlink(), file.mkdir())), ("its folder closed", lambda: folder.chmod(0))):
            damage()
            with self.subTest(name):
                self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {})
                self.assertEqual(photo_auto.new_clips(self.ws), 1)
                for command in (("status",), ("media", "auto", "--status")):
                    code, text = self.command(*command)
                    self.assertEqual(code, 0, text)
                    self.assertIn("1 clip(s) not looked through yet", text)

    def take_in(self, day, turn=0.0, *more):
        path, when = self.shot(day, turn)
        return self.command("media", "add", str(path), "--subject", "car", "--package", "garage", "--modality", "photo", "--captured-at", when, "--text", "skip", *more)

    def until(self, seen, what):
        end = time.monotonic() + PATIENCE
        while not seen():
            self.assertLess(time.monotonic(), end, what)
            time.sleep(0.05)

    def nothing_left(self, photos):
        self.assertEqual(self.said("media", "sites")["readings"], {"done": photos, "of": photos})
        self.assertEqual(self.said("media", "regions", "--no-compare")["looks"], {"compared": photos, "of": photos, "closed": 0})

    def steps(self):
        return [row["step"] for row in photo_auto.status(self.ws)["steps"]]

    def test_photos_taken_in_are_prepared_by_a_process_of_its_own(self):
        self.as_the_program()
        code, text = self.take_in(1)
        self.assertEqual(code, 0, text)
        self.assertIn("being prepared in the background", text)
        self.assertEqual(len(photo_auto._STARTED), 1)
        self.assertEqual(json.loads(self.take_in(9, 25, "--json")[1])["auto"], "started")
        before = under(self.ws.root)
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        self.nothing_left(2)
        self.assertEqual(before, under(self.ws.root), "nothing in the workspace's folder changes")
        got = self.said("media", "auto", "--status")
        self.assertEqual((got["running"], got["waiting"], got["asked"]), (False, {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, False))
        self.assertEqual([row["step"] for row in got["steps"]], ONCE)
        self.assertFalse([row for row in got["steps"] if "stopped" in row], got["steps"])
        for child in photo_auto._STARTED:
            self.assertEqual(child.wait(PATIENCE), 0)

    def test_nothing_starts_where_it_is_turned_off_or_nothing_came_in(self):
        with mock.patch.object(photo_auto, "subprocess") as spawned:
            begun = spawned.Popen
            os.environ.pop("COLLATOR_AUTO")
            self.assertNotIn("background", self.take_in(1)[1], "a command called from other code starts nothing")
            code, text = self.command("media", "auto")
            self.assertEqual((code, "media auto --wait" in text), (2, True))
            self.assertFalse(photo_auto.resume(self.ws))
            self.as_the_program()
            os.environ["COLLATOR_AUTO"] = "0"
            self.assertNotIn("background", self.take_in(3)[1])
            os.environ["COLLATOR_AUTO"] = "1"
            self.assertNotIn("background", self.take_in(2, 0.0, "--no-auto")[1])
            (self.folder / "batch").mkdir()
            (self.folder / "batch" / "note.txt").write_text("No photo here.")
            self.assertIn("Registered: 0.", (text := self.command("media", "add", str(self.folder / "batch"), "--subject", "car")[1]))
            self.assertNotIn("background", text)
            begun.assert_not_called()
            self.assertFalse(photo_auto.asked(self.ws))
            self.assertEqual(self.command("media", "auto")[0], 0)
            begun.assert_called_once()
            self.assertTrue(photo_auto.asked(self.ws))
        os.environ["COLLATOR_AUTO"] = "0"
        code, text = self.command("media", "auto")
        self.assertNotEqual(code, 0)
        self.assertIn("media auto --wait", text)

    def test_a_run_makes_everything_and_the_next_finds_it_made(self):
        same = [self.photo(1), self.photo(9, 25), self.photo(20, -80)]
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 3, "sites": 3, "readings": 3, "frames": 0, "lapses": 0})
        before = under(self.ws.root)
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.assertEqual(before, under(self.ws.root))
        self.nothing_left(3)
        site, = photo_sites.index(self.ws)["sites"]
        self.assertEqual([row["source"] for row in site["views"]], same)
        steps = {row["step"]: row for row in self.said("media", "auto", "--status")["steps"]}
        self.assertEqual((steps["looks"]["made"], steps["sites"]["made"], steps["pictures"]["pictures"], steps["pictures"]["failed"]), (3, 3, 6, 0))
        with mock.patch.object(visual, "_job", side_effect=AssertionError("read again")), mock.patch.object(visual, "_run", side_effect=AssertionError("cut again")), \
                mock.patch.object(visual, "warp", side_effect=AssertionError("cut again")):
            from collator import page_sites

            for side in page_sites.SIDES:
                for row in site["views"]:
                    self.assertTrue(page_sites.picture(self.ws, site["id"], "close", row["source"], None, side).startswith(b"\xff\xd8"))
            self.assertEqual(self.command("media", "auto", "--wait")[0], 0)

    def test_pictures_of_windows_no_site_has_are_removed_once_they_are_old(self):
        self.photo(1), self.photo(9, 25)
        photo_auto.finish(self.ws)
        shown = sorted((self.ws.cache_dir / "sites" / "pictures").glob("*/*.jpg"))
        old, new = shown[0].with_name("0" * 38 + ".jpg"), shown[0].with_name("1" * 38 + ".jpg")
        folder = shown[0].parents[1]
        others = [shown[0].with_name("made-by-another.jpg"), folder / "others" / ("2" * 38 + ".jpg"), folder / "00" / ("3" * 40 + ".jpg")]
        for file in (old, new, *others):
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(b"cut for another window")
        for file in (old, *shown, *others):
            os.utime(file, (1, 1))
        photo_auto.finish(self.ws)
        self.assertEqual(sorted(folder.glob("*/*.jpg")), sorted([new, *shown, *others]), "only what was cut here is removed")
        row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "pictures"]
        self.assertEqual((row["pictures"], row["on_file"], row["removed"]), (0, 4, 1))

    def test_the_sites_use_the_looks_made_first(self):
        sid = self.photo(1)
        self.assertEqual(photo_regions.catch_up(self.ws)["made"], 1)
        meta = photo_regions.visible(self.ws)[0][sid]
        kept = photo_looks.path(self.ws, sid, meta["sha256"])
        self.assertTrue(kept.is_file() and self.ws.cache_dir in kept.parents)
        with mock.patch.object(visual, "describe", side_effect=AssertionError("described again")):
            photo_sites.catch_up(self.ws)
        beside = self.ws.sources_dir / sid / "views" / ("look-" + kept.stem[:20] + ".f32")
        beside.parent.mkdir(exist_ok=True)
        os.replace(kept, beside)
        self.assertEqual(photo_looks.path(self.ws, sid, meta["sha256"]), beside, "one kept beside its source by an earlier version is read there")
        self.assertEqual(photo_regions.catch_up(self.ws)["made"], 0)

    def test_an_intake_during_a_run_is_picked_up_by_it(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        inside, go, rounds, real = threading.Event(), threading.Event(), [], photo_auto._cut

        def cut(ws, tell):
            rounds.append(photo_auto.asked(ws))
            if len(rounds) == 1:
                inside.set()
                go.wait(PATIENCE)
            return real(ws, tell)

        with mock.patch.object(photo_auto, "_cut", cut):
            work = threading.Thread(target=photo_auto.run, args=(self.ws,))
            work.start()
            self.assertTrue(inside.wait(PATIENCE))
            now = self.said("media", "auto", "--status")
            self.assertEqual((now["running"], now["step"]), (True, "pictures"))
            self.assertEqual([bool(photo_auto.ahead(self.ws, step)) for step in ("looks", "sites", "pictures", "lapse")], [False, False, True, True])
            self.assertNotIn("waiting", now)
            self.assertIn("Preparing photos in the background, cutting the pictures of each site", self.command("status")[1])
            self.assertEqual(self.said("status")["visual"]["preparing"], {"running": True, "waiting": 0})
            self.assertIn("Preparing photos", self.said("needs")["working"])
            self.photo(9, 25)
            photo_auto.ask(self.ws)
            with mock.patch.object(photo_auto, "_hold", self.impatient(photo_auto._hold)):
                self.assertIsNone(photo_auto.run(self.ws), "one run at a time")
            go.set()
            work.join(PATIENCE)
        self.assertEqual(len(rounds), 2)
        self.nothing_left(2)
        self.assertFalse(photo_auto.asked(self.ws))
        self.assertEqual(photo_auto.line(self.ws)["waiting"], 0)

    @staticmethod
    def impatient(hold):
        return lambda ws, job, wait=None: hold(ws, job, wait and 0)

    def test_a_run_killed_in_the_middle_is_taken_up_by_the_next(self):
        self.photo(1), self.photo(9, 25), self.photo(20, -80)
        before = under(self.ws.root)
        # The process stops for good once the views are marked and before anything is lined up.
        halt = ("import sys, time; sys.path.insert(0, sys.argv[1])\n"
                "from collator import photo_auto, photo_fits, workspace\n"
                "photo_fits.work_out = lambda *a, **k: (print('there', flush=True), time.sleep(600))\n"
                "ws = workspace.open_workspace(sys.argv[2]); photo_auto.ask(ws); photo_auto.run(ws)")
        child = subprocess.Popen([sys.executable, "-B", "-c", halt, str(Path(photo_auto.__file__).parents[1]), str(self.ws.root)], stdout=subprocess.PIPE, start_new_session=True)
        photo_auto._STARTED.append(child)
        with child.stdout:
            self.assertEqual(child.stdout.readline(), b"there\n")
            self.assertTrue(photo_auto.running(self.ws))
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()
        self.assertEqual((photo_auto.running(self.ws), photo_auto.asked(self.ws)), (False, True))
        self.assertEqual(self.said("status")["visual"]["preparing"], {"running": False, "waiting": 3})
        group, = [g for g in self.said("needs")["groups"] if g["key"] == "prepare"]
        self.assertEqual((group["count"], group["entries"][0]["what"][:28]), (1, "3 photo(s) and clip(s) not p"))
        with mock.patch.object(visual, "marks", side_effect=AssertionError("marked again")), mock.patch.object(visual, "describe", side_effect=AssertionError("described again")):
            self.assertIsNotNone(photo_auto.run(self.ws))
        self.nothing_left(3)
        self.assertEqual(before, under(self.ws.root))
        self.assertFalse(photo_auto.asked(self.ws))

    def test_a_run_waits_for_the_one_the_page_started_and_finds_its_work_done(self):
        self.photo(1), self.photo(9, 25)
        inside, go, real = threading.Event(), threading.Event(), photo_fits.mark

        def mark(*args, **more):
            inside.set()
            go.wait(PATIENCE)
            return real(*args, **more)

        photo_sites._RUNS.clear()
        with mock.patch.object(photo_fits, "mark", mark), mock.patch.object(photo_auto, "LOOK_IN", 0.05):
            photo_sites.in_background(self.ws, 2)
            self.assertTrue(inside.wait(PATIENCE))
            photo_auto.ask(self.ws)
            work = threading.Thread(target=photo_auto.run, args=(self.ws,))
            work.start()
            self.until(lambda: photo_auto.progress(self.ws).get("waits"), "it did not wait")
            self.assertEqual(photo_auto.progress(self.ws)["step"], "sites")
            go.set()
            work.join(PATIENCE)
            photo_sites._RUNS[str(self.ws.root)]["thread"].join(PATIENCE)
        steps = {row["step"]: row for row in photo_auto.status(self.ws)["steps"]}
        self.assertEqual((steps["sites"]["made"], "stopped" in steps["sites"]), (0, False), "nothing is read twice")
        self.nothing_left(2)

    def test_what_stops_one_step_is_said_and_the_rest_is_made(self):
        self.photo(1), self.photo(9, 25)
        with mock.patch.object(photo_regions, "catch_up", side_effect=CollatorError("The helper is not here.")):
            code, text = self.command("media", "auto", "--wait")
        self.assertEqual(code, 1)
        self.assertIn("The helper is not here.", text)
        self.assertEqual(self.said("media", "sites")["readings"], {"done": 2, "of": 2})

    def test_a_photo_that_cannot_be_read_does_not_wait_for_ever(self):
        self.photo(1)
        with mock.patch.object(visual, "describe", return_value=[CollatorError("damaged")] * 4):
            photo_auto.finish(self.ws)
            self.assertEqual({key: len(names) for key, names in photo_auto._left(self.ws, "person").items()}, {"looks": 1, "sites": 0, "readings": 1, "frames": 0, "lapses": 0})
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0})
        self.assertEqual(photo_auto.line(self.ws)["waiting"], 0)
        self.assertIsNone(photo_auto.ahead(self.ws, "sites"))
        with mock.patch.object(photo_auto, "_left", side_effect=AssertionError("counted again")):
            self.assertEqual(photo_auto.line(self.ws)["waiting"], 0, "nothing changed, so nothing is counted again")
        self.photo(9, 25)
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 1, "sites": 1, "readings": 0, "frames": 0, "lapses": 0})

    def test_a_photo_that_failed_hides_no_other(self):
        sid = self.photo(1)
        with mock.patch.object(visual, "describe", return_value=[CollatorError("damaged")] * 4):
            photo_auto.finish(self.ws)
        self.assertEqual(photo_auto.waiting(self.ws)["looks"], 0)
        self.photo(9, 25)
        media.unregister(self.ws, [sid], "car", "Taken in by mistake.")
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 1, "sites": 1, "readings": 0, "frames": 0, "lapses": 0})
        self.as_the_program()
        with mock.patch.object(photo_auto, "start", return_value=True):
            self.assertTrue(photo_auto.resume(self.ws))

    def test_a_photo_taken_in_while_a_run_ends_is_not_taken_for_one_that_failed(self):
        self.photo(1)
        real = photo_auto._read

        def read(ws, who, tell, *more):
            self.photo(9, 25)  # and no run is asked for
            return real(ws, who, tell, *more)

        with mock.patch.object(photo_auto, "_read", read):
            photo_auto.finish(self.ws)
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 1, "sites": 1, "readings": 0, "frames": 0, "lapses": 0})

    def test_the_local_model_is_asked_only_by_a_way_that_stays_here(self):
        sid = self.photo(1)
        with mock.patch.object(photo_reading, "read", side_effect=AssertionError("the ordinary way")):
            here = mock.Mock(return_value={"read": 1, "placed": 1, "errors": [], "why": None})
            with mock.patch.object(photo_reading, "read_here", here):
                photo_auto.finish(self.ws)
            self.assertEqual(here.call_args[0][1], [sid])
            self.assertEqual(self.steps(), [*ONCE, "sites", "pictures", "frames", "lapse"])
            with mock.patch.object(photo_reading, "read_here", side_effect=CollatorError("No model is loaded.")):
                self.assertEqual(self.command("media", "auto", "--wait")[0], 0, "a step left out is no failure")
            self.assertIn("No model is loaded.", self.command("media", "auto", "--status")[1])
            here.reset_mock()
            workspace.set_fence_policy(self.ws.root, "sealed", ["local"])
            self.ws = workspace.open_workspace(self.ws.root)
            closed = self.photo(9, fences=["sealed"])
            with mock.patch.object(photo_reading, "read_here", here):
                photo_auto.finish(self.ws)
            self.assertNotIn(closed, here.call_args[0][1])
            row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "readings"]
            self.assertEqual(row["closed"], 1)

    def test_footage_set_apart_is_never_looked_through_or_counted(self):
        sid = self.footage(set_apart=True)
        shown = self.photo(1)
        with mock.patch.object(clip_stills, "_read", side_effect=AssertionError("looked through")):
            photo_auto.ask(self.ws)
            steps = photo_auto.run(self.ws)["steps"]
            photo_sites.catch_up(self.ws)
        self.assertEqual([row for row in steps if "stopped" in row], [])
        self.assertEqual((photo_auto.new_clips(self.ws), max(photo_auto.waiting(self.ws).values()), self.visits()), (0, 0, 0))
        self.assertNotIn("looked through", self.command("media", "auto", "--status")[1])
        self.assertNotIn("unscanned", page_sites.listing(self.ws))
        found = photo_regions.index(self.ws)["photos"]
        self.assertEqual((found[sid]["apart"], found[shown]["apart"]), (photo_regions.REGISTERED, None))
        # It is still opened, shown, and played like any other.
        self.assertIn(sid, [row["id"] for row in page_browse.listing(self.ws)["items"]])
        self.assertTrue(media._read_frame(self.ws, sid, media._state(self.ws, sid)[sid], 200, None)[0]["locator"].startswith(sid))
        media.set_apart(self.ws, [], "films", "They show the car after all", undo=True)
        self.assertEqual((photo_auto.new_clips(self.ws), self.visits()), (1, 0))

    def test_registered_footage_is_set_apart_all_at_once(self):
        sid = self.footage()
        photo_auto.finish(self.ws)
        self.assertTrue(self.scanned(sid))
        self.assertTrue(any(view["source"] == sid for view in self.views()))
        code, text = self.command("media", "set-apart", "--subject", "films", "--why", "Footage of an event")
        self.assertEqual(code, 0, text)
        self.assertIn("Set apart, as no view of a surface of the subject: 1.", text)
        self.assertFalse(any(view["source"] == sid for view in self.views()), "a scan on file brings none back")
        self.assertEqual((max(photo_auto.waiting(self.ws).values()), photo_auto.new_clips(self.ws)), (0, 0))

    def test_a_film_library_is_set_apart_once_with_the_films_that_come_later(self):
        def film(n):
            path, _ = self.shot(n)
            out = media.add(self.ws, [clip(self.folder / f"title-{n}.mp4", path)], "home-videos", subject_type="collection", text="skip")
            return out["captures"][0]["source_id"]

        first = [film(5), film(6)]
        self.assertEqual(photo_auto.new_clips(self.ws), 2)
        self.assertEqual(self.command("media", "set-apart", "--subject", "home-videos", "--why", "Films of events")[0], 0)
        everyone = [*first, film(7)]
        with mock.patch.object(clip_stills, "_read", side_effect=AssertionError("looked through")) as read:
            for command in (("media", "auto", "--wait"), ("media", "sites", "--prepare"), ("media", "regions", "--read")):
                self.command(*command)
            self.assertEqual(self.visits(), 0)
            read.assert_not_called()
        for command in (("status",), ("needs",), ("media", "auto", "--status"), ("media", "sites")):
            self.assertNotIn("clip(s) not", self.command(*command)[1])
        self.assertEqual((photo_auto.new_clips(self.ws), max(photo_auto.waiting(self.ws).values())), (0, 0))
        self.assertEqual(self.views(), [])
        self.assertLessEqual(set(everyone), {row["id"] for row in page_browse.listing(self.ws)["items"]})
        self.assertLessEqual(set(everyone), {row["id"] for row in page_labels.listing(self.ws)["items"]})
        self.assertEqual({key: n for key, n in photo_pairs.suggest(self.ws)["counts"].items() if n}, {"clips": 3})
        self.as_the_program()
        with mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.assertFalse(photo_auto.resume(self.ws), "a page that opens has nothing to start")
            path, _ = self.shot(8)
            code, text = self.command("media", "add", str(clip(self.folder / "title-8.mp4", path)), "--subject", "home-videos", "--text", "skip")
            self.assertEqual((code, begun.call_args.kwargs), (0, {"clips": False}), text)
        for sid in everyone:
            self.assertTrue(media._read_frame(self.ws, sid, media._state(self.ws, sid)[sid], 200, None)[0]["locator"].startswith(sid))

    def test_what_is_put_back_waits_again(self):
        sid, seen = self.footage(), self.photo(1, subject="films")
        self.assertEqual(self.command("media", "set-apart", "--subject", "films", "--why", "Footage of an event")[0], 0)
        self.assertEqual((max(photo_auto.waiting(self.ws).values()), photo_auto.new_clips(self.ws)), (0, 0))
        self.as_the_program()
        with mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.assertEqual(self.command("media", "set-apart", "--subject", "films", "--undo", "--why", "They show it")[0], 0)
            self.assertEqual(begun.call_args.kwargs, {"clips": False}, "its photos are prepared, and its clips only when asked for")
            self.assertTrue(photo_auto.resume(self.ws))
        self.assertEqual((photo_auto.waiting(self.ws)["looks"], photo_auto.new_clips(self.ws)), (1, 1))
        self.assertFalse(any(media.is_apart(media._state(self.ws, one)[one]["capture"]) for one in (sid, seen, self.photo(9, subject="films"))))

    def views(self):
        metas, state = photo_regions.visible(self.ws)[0], media._state(self.ws)
        return list(photo_sites._views(self.ws, state, metas, photo_sites._regions(self.ws, metas, state)[0]).values())

    def lost(self):
        """Take away every time-lapse made."""
        for file in photo_lapse.Kept(self.ws).path.parent.glob("lapses.sqlite*"):
            file.unlink()

    def visits(self, n=20):
        """How many runs so many visits of the page start."""
        with mock.patch.object(program, "RUNS", True), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto, "start", return_value=True) as start:
            for _ in range(n):
                photo_auto.resume(self.ws)
        return start.call_count

    def test_a_time_lapse_still_to_be_made_is_counted(self):
        self.hub()
        self.photo(1), self.photo(9)
        photo_auto.finish(self.ws)
        self.assertEqual((photo_auto.waiting(self.ws)["lapses"], photo_auto.line(self.ws), self.visits()), (0, None, 0))
        self.lost()
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 1})
        line = photo_auto.line(self.ws)
        self.assertEqual((line["waiting"], line["lapses"], line["say"]), (0, 1, "1 time-lapse(s) not made"))
        text = self.command("media", "auto", "--status")[1]
        self.assertIn("1 time-lapse(s) not made", text)
        self.assertNotIn("is prepared", text)
        self.assertIn("1 time-lapse(s) not made", self.command("needs")[1])
        self.assertEqual(self.said("status")["visual"]["preparing"]["lapses"], 1)
        self.assertEqual(self.visits(1), 1)
        photo_auto.ask(self.ws, clips=False)
        photo_auto.run(self.ws)
        self.assertEqual((photo_auto.waiting(self.ws)["lapses"], self.visits()), (0, 0))
        self.assertIn("Everything is prepared", self.command("media", "auto", "--status")[1])

    def test_a_time_lapse_that_cannot_be_made_waits_for_a_change_of_its_site(self):
        self.photo(1), self.photo(9)
        for trouble in (CollatorError("It does not open."), RuntimeError("broken")):
            with self.subTest(trouble=trouble), mock.patch.object(photo_lapse, "work_out" if isinstance(trouble, CollatorError) else "catch_up", side_effect=trouble):
                photo_auto.finish(self.ws)
                self.assertEqual((photo_auto.waiting(self.ws)["lapses"], self.visits()), (0, 0))
                self.assertEqual(len(photo_auto._left(self.ws, "person")["lapses"]), 1)
        self.photo(20)
        photo_sites.catch_up(self.ws)
        photo_regions.catch_up(self.ws)
        self.assertEqual((photo_auto.waiting(self.ws)["lapses"], self.visits(1)), (1, 1), "with another view it is another one")

    def test_a_time_lapse_kept_without_a_picture_that_does_not_open_starts_no_run(self):
        self.photo(1), self.photo(5), self.photo(9)
        study = photo_lapse.drawing.study
        with mock.patch.object(photo_lapse.drawing, "study", side_effect=lambda *a, **k: {**study(*a, **k), "missed": [0]}):
            photo_auto.finish(self.ws)
        site, = photo_sites.index(self.ws)["sites"]
        with mock.patch.object(photo_lapse, "_TRIED", {}):  # as in another process, which has tried nothing yet
            self.assertEqual(photo_lapse.waiting(self.ws, [site]), [site])
            self.assertEqual((photo_auto.waiting(self.ws)["lapses"], self.visits()), (0, 0))
            photo_auto.ask(self.ws, clips=False)
            row, = [row for row in photo_auto.run(self.ws)["steps"] if row["step"] == "lapse"]
            self.assertEqual(row["made"], 1, "a run tries it again all the same")

    def test_time_lapses_that_another_is_at_still_wait(self):
        self.photo(1), self.photo(9)
        with mock.patch.object(photo_lapse, "catch_up", return_value={"made": 0, "of": 1, "errors": [], "waiting": "Another is at it."}), \
                mock.patch.object(photo_auto._Note, "in_turn", lambda note, jobs, work, patient=None: work()), \
                mock.patch.object(photo_auto, "_busy", lambda ws, job: job == photo_lapse.ALONE):
            photo_auto.finish(self.ws)
        self.assertEqual(photo_auto.waiting(self.ws)["lapses"], 1)

    def test_time_lapses_come_after_the_pictures(self):
        self.photo(1)
        with mock.patch.object(photo_lapse, "catch_up", return_value={"made": 4, "of": 5, "errors": [{"site": "site-0", "reason": "It does not open."}]}):
            photo_auto.finish(self.ws)
        steps = photo_auto.status(self.ws)["steps"]
        self.assertEqual([row["step"] for row in steps], ONCE)
        self.assertEqual([steps[4][key] for key in ("made", "of", "errors")], [4, 5, 1])

    def hub(self, **seconds):
        """A hub to ask. `quiet` and `first` are the seconds after which the program that sends a batch gives up."""
        hub = Hub()
        self.addCleanup(hub.close)
        os.environ["COLLATOR_LLM_URL"] = hub.url
        if seconds:
            sender, text = self.folder / "sender.py", (Path(photo_auto.__file__).parent / "local_batch.py").read_text(encoding="utf-8")
            for name, value in seconds.items():
                text, n = re.subn(rf"(?m)^{name.upper()} = \d+ ", f"{name.upper()} = {value} ", text)
                self.assertEqual(n, 1)
            sender.write_text(text, encoding="utf-8")
            patched = mock.patch.object(local_batch, "__file__", str(sender))
            patched.start()
            self.addCleanup(patched.stop)
        return hub

    def test_the_readings_are_made_last_by_a_hub_on_this_computer(self):
        hub = self.hub()
        self.photo(1), self.photo(9, 25)
        photo_auto.finish(self.ws)
        self.assertEqual(self.steps(), [*ONCE, "sites", "pictures", "frames", "lapse"])
        row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "readings"]
        self.assertEqual((row["read"], row["waits"], row["errors"]), (2, 0, 0), row)
        self.assertTrue(hub.batches and all(batch["peers"] == [] for batch in hub.batches))
        self.assertIsNone(photo_auto.line(self.ws))

    def label(self, sid, region):
        """A model's labels for a photo, as `media analyze` records them."""
        model = Labels()
        model.rows = [view(region)]
        self.assertEqual(media.analyze(self.ws, [sid], transport=model)["errors"], [])

    def test_a_labeled_photo_that_waits_for_its_look_is_counted(self):
        self.hub()
        sid = self.photo(1)
        photo_auto.finish(self.ws)
        self.assertEqual((photo_auto.waiting(self.ws), photo_auto.line(self.ws)), ({"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, None))
        self.label(sid, "roof")
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 1, "frames": 0, "lapses": 0})
        text = self.command("media", "auto", "--status")[1]
        self.assertNotIn("Everything is prepared", text)
        self.assertIn("1 not looked at by a local model", text)
        self.assertEqual(self.said("status")["visual"]["preparing"], {"running": False, "waiting": 1})
        group, = [g for g in self.said("needs")["groups"] if g["key"] == "prepare"]
        self.assertIn("1 photo(s) and clip(s) not prepared yet", group["entries"][0]["what"])
        with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto, "start", return_value=True):
            self.assertTrue(photo_auto.resume(self.ws))
        photo_auto.finish(self.ws)
        self.assertIsNone(photo_auto.line(self.ws))

    def test_a_reading_that_failed_waits_for_the_next_run_and_not_for_every_visit(self):
        self.hub()
        sid = self.photo(1)
        for name, out in (("it could not be read", {"read": 0, "asked": 1, "errors": [{"source_id": sid, "reason": "damaged"}], "why": None}),
                          ("nothing was asked", {"read": 0, "asked": 0, "errors": [], "why": None})):
            with self.subTest(name), mock.patch.object(photo_reading, "read_here", return_value=out):
                photo_auto.finish(self.ws)
                self.assertEqual(photo_auto.waiting(self.ws)["readings"], 0)
        with mock.patch.object(photo_reading, "read_here", return_value={"read": 1, "asked": 1, "errors": [], "why": None}):
            photo_auto.finish(self.ws)
        self.assertEqual(photo_auto.waiting(self.ws)["readings"], 1, "one that was read and is to be looked at again does wait")

    def test_a_model_that_never_answers_costs_only_the_readings(self):
        hub = self.hub(quiet=1)
        hub.silent = True
        self.photo(1), self.photo(9, 25)
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.assertEqual((self.steps(), len(hub.batches)), (ONCE, 1))
        self.nothing_left(2)
        self.assertEqual((photo_auto.asked(self.ws), photo_auto.running(self.ws)), (False, False))
        got = self.said("media", "auto", "--status")
        self.assertEqual((got["waiting"], got["unanswered"]["photos"]), ({"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0}, 2))
        self.assertIn("gave no answer", got["unanswered"]["why"])
        waits = "2 photo(s) and clip(s) wait for a reading, since no local model has answered: The hub gave no answer"
        self.assertIn(waits, self.command("media", "auto", "--status")[1])
        self.assertIn(waits, self.command("status")[1])
        self.assertEqual(self.said("status")["visual"]["preparing"], {"running": False, "waiting": 0, "unread": 2})
        group, = [g for g in self.said("needs")["groups"] if g["key"] == "prepare"]
        self.assertIn(waits, group["entries"][0]["what"])

        hub.silent = False
        photo_auto.ask(self.ws)
        photo_auto.run(self.ws)
        self.assertEqual(len(hub.batches), 1, "a run that starts by itself does not ask again at once")
        self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 2)
        self.as_the_program()
        with mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.assertFalse(photo_auto.resume(self.ws))
            with mock.patch.object(photo_auto, "AGAIN", 0):
                self.assertTrue(photo_auto.resume(self.ws), "and does after a while")
            begun.assert_called_once()
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.assertGreater(len(hub.batches), 1, "the person's own ask is made at once")
        self.assertIsNone(photo_auto.unanswered(self.ws))
        self.assertIsNone(photo_auto.line(self.ws))

    def waits_for_a_model(self, why):
        """What a person is told while a photo waits since no model could be asked, and that it is asked about again."""
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.assertEqual(self.steps(), ONCE)
        self.assertEqual(self.said("status")["visual"]["preparing"], {"running": False, "waiting": 0, "unread": 1})
        for command in (("status",), ("needs",), ("media", "auto", "--status")):
            text = self.command(*command)[1]
            self.assertIn("1 photo(s) and clip(s) wait for a reading", text)
            self.assertIn(why, text)
        self.assertNotIn("Everything is prepared", text)
        with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.assertFalse(photo_auto.resume(self.ws), "not at once")
            later = time.time() + photo_auto.AGAIN + 1
            with mock.patch.object(photo_auto.time, "time", return_value=later):
                self.assertTrue(photo_auto.resume(self.ws))
            begun.assert_called_once()

    def test_photos_no_model_could_be_asked_about_are_said_and_asked_about_again(self):
        self.photo(1)
        for name, why, changed in (("health hangs", "timed out", {"hangs": "/hub/health"}), ("the list of models hangs", "timed out", {"hangs": "/v1/models"}),
                                   ("the batch is not taken", "did not take the batch", {"hangs": "/hub/batches"}), ("503", "503", {"status": 503}),
                                   ("not a hub", "is not one", {"name": "another"}), ("no vision model", "No vision model is loaded", {"kind": "llm"}),
                                   ("nothing listens", "none answers at this address", None)):
            with self.subTest(name), mock.patch.object(local_batch, "FIRST", 1):
                hub = self.hub(first=1)
                if changed is None:
                    hub.close()
                else:
                    vars(hub).update(changed)
                self.waits_for_a_model(why)
                self.assertEqual(hub.batches, [])
        self.hub()
        self.as_the_program()
        asked = self.ws.cache_dir / "auto" / "unanswered.json"
        asked.write_text(json.dumps({**json.loads(asked.read_text()), "at": time.time() - photo_auto.AGAIN - 1}))
        self.assertTrue(photo_auto.resume(self.ws))
        self.until(lambda: not photo_auto.asked(self.ws) and not photo_auto.running(self.ws), "the run did not end")
        self.assertIsNone(photo_auto.line(self.ws))
        self.assertTrue(self.readings())

    def test_photos_taken_in_once_a_hub_is_there_are_read_without_waiting_an_hour(self):
        self.photo(1)
        photo_auto.finish(self.ws)
        self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 1)
        self.hub()
        photo_auto.ask(self.ws)
        photo_auto.run(self.ws)
        self.assertIsNone(photo_auto.unanswered(self.ws))

    def test_a_run_that_may_not_see_every_photo_leaves_word_of_those_that_wait(self):
        for silent in (False, True):
            with self.subTest(silent=silent):
                hub = self.hub(quiet=1)
                hub.silent, hub.status = silent, 200 if silent else 503
                self.photo(9), self.photo(1, fences=["sealed"])
                photo_auto.finish(self.ws)
                self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 2)
                hub = self.hub()
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    if silent:  # its hour is over
                        file = self.ws.cache_dir / "auto" / "unanswered.json"
                        file.write_text(json.dumps({**json.loads(file.read_text()), "at": time.time() - photo_auto.AGAIN - 1}))
                    photo_auto.ask(self.ws)
                    photo_auto.run(self.ws)
                    self.assertTrue(hub.batches)
                    self.assertIsNone(photo_auto.unanswered(self.ws), "an assistant is not told that more wait")
                    self.assertNotIn("unanswered", photo_auto.status(self.ws))
                self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 1)
                (self.ws.cache_dir / "auto" / "asked-person-all").unlink()
                later = time.time() + photo_auto.AGAIN + 1
                with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto.time, "time", return_value=later), \
                        mock.patch.object(photo_auto, "start", return_value=True) as begun:
                    self.assertTrue(photo_auto.resume(self.ws))
                    begun.assert_called_once()
                photo_auto.finish(self.ws)
                self.assertIsNone(photo_auto.unanswered(self.ws))

    def test_a_site_that_could_not_be_settled_hides_none_once_something_changed(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        left = {"looks": [], "sites": ["laying-0"], "readings": [], "frames": [], "lapses": []}
        file = photo_auto._left_file(self.ws, "person")
        with mock.patch.object(photo_auto, "_left", return_value=left), mock.patch.object(photo_auto, "_mark", return_value=[1]):
            file.write_text(json.dumps({"never": left, "mark": [1], "left": left}))
            self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0})
            file.write_text(json.dumps({"never": left, "mark": [], "left": left}))
            self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 1, "readings": 0, "frames": 0, "lapses": 0})

    def test_a_change_to_the_reader_invalidates_what_was_counted_as_ready(self):
        from collator import photo_frames, photo_joins, photo_lay, photo_seen

        self.photo(1)
        self.hub()
        photo_auto.finish(self.ws)
        self.assertFalse(any(photo_auto.waiting(self.ws).values()))
        for module, name, step in ((photo_looks, "METHOD", "looks"), (photo_seen, "PROMPT", "readings"), (photo_fits, "METHOD", "sites")):
            with self.subTest(reader=module.__name__), mock.patch.object(module, name, "another"):
                self.assertEqual(photo_auto.waiting(self.ws)[step], 1)
        mark = photo_auto._mark(self.ws, "person")
        for module in (clip_stills, photo_frames, photo_lay, photo_joins):
            with self.subTest(reader=module.__name__), mock.patch.object(module, "METHOD", "another"):
                self.assertNotEqual(photo_auto._mark(self.ws, "person"), mark)
        with mock.patch.object(photo_frames, "ENOUGH_MS", 2500):
            self.assertNotEqual(photo_auto._mark(self.ws, "person"), mark)

    def test_what_was_kept_without_all_that_is_counted_is_worked_out_again(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        file, mark = photo_auto._left_file(self.ws, "person"), photo_auto._mark(self.ws, "person")
        now = photo_auto.waiting(self.ws)
        self.assertGreater(now["looks"], 0)
        whole = {"looks": [], "sites": [], "readings": [], "frames": [], "lapses": []}
        file.write_text(json.dumps({"never": {}, "mark": mark, "left": whole}))
        self.assertEqual(photo_auto.waiting(self.ws)["looks"], 0, "what is whole is not worked out again")
        lacking = [{key: names for key, names in whole.items() if key != left} for left in whole]
        for kept in (*({"never": {}, "mark": mark, "left": left} for left in (*lacking, {**whole, "sites": None}, None, [])), {"mark": mark}, [mark], "text", None):
            with self.subTest(kept=kept):
                file.write_text(json.dumps(kept))
                self.assertEqual(photo_auto.waiting(self.ws), now)
                self.assertIn("photo(s) and clip(s) not prepared yet", photo_auto.line(self.ws)["say"])
                self.assertEqual(set(json.loads(file.read_text())["left"]), set(whole))

    def test_what_was_kept_in_another_shape_is_worked_out_again(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        file, mark = photo_auto._left_file(self.ws, "person"), photo_auto._mark(self.ws, "person")
        now, step = photo_auto.waiting(self.ws), photo_auto.ADDON + "gone"
        self.assertGreater(now["looks"], 0)
        whole = {"looks": [], "sites": [], "readings": [], "frames": [], "lapses": []}
        file.write_text(json.dumps({"never": {}, "mark": mark, "left": {**whole, step: ["a"], "clips": ["b"], "trouble": {step: "It is closed."}}}))
        self.assertEqual((photo_auto.waiting(self.ws)["looks"], photo_auto.new_clips(self.ws)), (0, 1), "what is whole is not worked out again")
        names = (None, 5, "text", {"a": 1}, [5], [None], [["a"]], [{"a": 1}])
        nevers = (None, [], "text", 5, *({"looks": said} for said in names), {"other": 5})
        lefts = (*({key: said} for key in ("looks", "clips", step) for said in names), *({"trouble": said} for said in (None, [], "text", 5, {step: 5}, {step: None})))
        for kept in ({"mark": mark, "left": whole}, *({"never": said, "mark": mark, "left": whole} for said in nevers),
                     *({"never": {}, "mark": mark, "left": {**whole, **said}} for said in lefts)):
            with self.subTest(kept={key: kept.get(key) for key in ("never", "left")}):
                file.write_text(json.dumps(kept))
                self.assertEqual(photo_auto.waiting(self.ws), now)
                self.assertEqual(set(json.loads(file.read_text())["left"]), set(whole))
                for read in (photo_auto.line, photo_auto.status):
                    file.write_text(json.dumps(kept))
                    self.assertTrue(read(self.ws))

    def test_what_could_not_be_read_is_still_left_out_beside_what_is_no_name(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        file, looks = photo_auto._left_file(self.ws, "person"), photo_auto._kept(self.ws)["left"]["looks"]
        self.assertTrue(looks)
        file.write_text(json.dumps({"never": {"looks": [*looks, 5, ["a"]], "sites": 5}, "mark": [], "left": {}}))
        self.assertEqual(photo_auto.waiting(self.ws)["looks"], 0)

    def test_a_run_goes_on_from_what_was_kept_in_another_shape(self):
        self.photo(1)
        file = photo_auto._left_file(self.ws, "person")
        for never in ([1], "text", 5, {"readings": 5}, {"readings": [["a"], 5]}):
            with self.subTest(never=never):
                photo_auto._folder(self.ws)
                file.write_text(json.dumps({"never": never}))
                photo_auto.ask(self.ws)
                with mock.patch.object(photo_auto, "_read", return_value={"read": 0}):
                    self.assertIsNotNone(photo_auto.run(self.ws))
                self.assertEqual(json.loads(file.read_text())["never"]["readings"], [])

    def test_a_note_that_does_not_say_why_and_when_no_model_answered_counts_as_none(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        with mock.patch.object(photo_auto, "_read", return_value={"read": 0}):
            photo_auto.run(self.ws)
        file = self.ws.cache_dir / "auto" / "unanswered.json"
        none = photo_auto.waiting(self.ws), photo_auto.line(self.ws)
        self.assertEqual(none[0]["readings"], 1)
        now = time.time()

        def read():
            with mock.patch.object(photo_reading, "read_here", return_value={"read": 1, "errors": [], "why": ""}) as asked:
                return photo_auto._read(self.ws, "person", lambda *far: None), asked.call_count

        file.write_text(json.dumps({"at": now, "why": "The hub gave no answer."}))
        self.assertEqual(read(), ({"read": 0, "waits": 1, "closed": 0, "skipped": "The hub gave no answer."}, 0), "a whole one is kept to")
        self.assertEqual((photo_auto.waiting(self.ws)["readings"], photo_auto.unanswered(self.ws)["photos"]), (0, 1))
        notes = ({"a": 1}, {"why": "x"}, {"at": now}, *({"why": "x", "at": at} for at in ("y", None, True, [now], float("nan"), float("inf"))),
                 *({"why": why, "at": now} for why in (5, None, ["x"], {"x": 1})))
        for note in notes:
            with self.subTest(note=note):
                file.write_text(json.dumps(note))
                self.assertIsNone(photo_auto.unanswered(self.ws))
                self.assertEqual((photo_auto.waiting(self.ws), photo_auto.line(self.ws)), none)
                self.assertNotIn("unanswered", photo_auto.status(self.ws))
                code, text = self.command("media", "auto", "--status")
                self.assertEqual(code, 0, text)
                self.assertIn("1 not looked at by a local model", text)
                out, asked = read()
                self.assertEqual((asked, out["read"], "skipped" in out), (1, 1, False))

    def test_a_run_asks_the_model_beside_a_note_that_says_nothing(self):
        hub = self.hub()
        self.photo(1)
        photo_auto._folder(self.ws)
        (self.ws.cache_dir / "auto" / "unanswered.json").write_text(json.dumps({"why": 5, "at": "y"}))
        photo_auto.ask(self.ws)
        done, = [row for row in photo_auto.run(self.ws)["steps"] if row["step"] == "readings"]
        self.assertEqual((done.get("read"), "stopped" in done), (1, False), done)
        self.assertTrue(hub.batches)
        self.nothing_left(1)

    def test_how_far_a_run_is_counts_nothing_where_its_file_holds_no_number(self):
        self.photo(1)
        photo_auto._folder(self.ws)
        file = self.ws.cache_dir / "auto" / "state.json"

        def said(state):
            file.write_text(json.dumps(state))
            self.assertEqual(self.command("media", "auto", "--status")[0], 0)
            return photo_auto.progress(self.ws), photo_auto.line(self.ws)["say"]

        with mock.patch.object(photo_auto, "running", return_value=True):
            now, say = said({"as": "person", "step": "looks", "done": 3, "of": 1200, "steps": []})
            self.assertEqual((now["done"], now["of"], say[-13:]), (3, 1200, ": 3 of 1,200."))
            for bad in ("x", None, True, [3], {"a": 3}, float("nan"), float("inf")):
                with self.subTest(count=bad):
                    now, say = said({"as": "person", "step": "looks", "done": bad, "of": 12, "steps": []})
                    self.assertEqual((now["done"], now["of"]), (0, 12))
                    self.assertTrue(say.endswith(": 0 of 12."), say)
                    now, say = said({"as": "person", "step": "looks", "done": 3, "of": bad, "steps": []})
                    self.assertEqual((now["done"], now["of"]), (3, 0))
                    self.assertTrue(say.endswith(": 3 so far."), say)
            now, say = said({"step": "looks"})
            self.assertEqual((now["done"], now["of"], ":" in say), (0, 0, False))

    def test_a_run_whose_file_names_no_step_or_lists_none_is_still_told_of(self):
        self.photo(1)
        photo_auto._folder(self.ws)
        file = self.ws.cache_dir / "auto" / "state.json"

        def said(state):
            file.write_text(json.dumps({"as": "person", "done": 1, "of": 2, **state}))
            for who in ("", "1"):
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": who}):
                    code, text = self.command("media", "auto", "--status")
                    self.assertEqual(code, 0, text)
                    self.assertEqual(photo_auto.ahead(self.ws, "readings") is not None, isinstance(state["step"], str))
            return photo_auto.status(self.ws)

        with mock.patch.object(photo_auto, "running", return_value=True):
            for steps in (5, "looks", {"step": "looks"}, [5], [None], [{}], [{"step": 5}], [{"step": ["looks"]}]):
                with self.subTest(steps=steps):
                    self.assertEqual(said({"step": "looks", "steps": steps})["steps"], [])
            for seconds in ("x", None):
                with self.subTest(seconds=seconds):
                    self.assertEqual(said({"step": "sites", "steps": [{"step": "looks", "seconds": seconds}]})["steps"], [{"step": "looks", "seconds": 0}])
            for step in (5, ["looks"], {"a": 1}):
                with self.subTest(step=step):
                    self.assertFalse(said({"step": step, "steps": []})["running"], "it is at no step that has a name")

    def test_a_lock_that_cannot_be_opened_is_said_where_only_readings_wait(self):
        self.photo(1)
        photo_auto.finish(self.ws)
        self.assertNotIn("No run can start", photo_auto.line(self.ws)["say"])
        lock = self.ws.cache_dir / "auto.lock"
        lock.unlink()
        lock.symlink_to(self.folder / "no" / "where")
        said = photo_auto.line(self.ws)["say"]
        self.assertIn("1 photo(s) and clip(s) wait for a reading", said)
        self.assertIn("No run can start here: Cannot open workspace lock", said)

    def test_a_computer_with_no_local_model_set_up_is_told_so_and_starts_nothing_for_it(self):
        self.photo(1)
        os.environ.pop("COLLATOR_LLM_URL")
        os.environ["COLLATOR_HUB_STATE"] = str(self.folder / "no-hub")
        with mock.patch("collator.suggest.DEFAULT_URL", "http://127.0.0.1:9/v1"):
            code, text = self.command("media", "auto", "--wait")
            self.assertEqual(code, 0, text)
            for said in ("Everything is prepared for the photo tabs.", "1 photo(s) and clip(s) that nothing places", "None is set up on this computer"):
                self.assertIn(said, text)
            self.assertNotIn("answer", text)
            self.assertIsNone(photo_auto.line(self.ws), "nothing a person needs to do")
            self.assertNotIn("preparing", self.said("status")["visual"])
            later = time.time() + 10 * photo_auto.AGAIN
            with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto.time, "time", return_value=later), \
                    mock.patch.object(photo_auto, "start", return_value=True) as begun:
                self.assertFalse(photo_auto.resume(self.ws))
                begun.assert_not_called()
                (self.folder / "no-hub").mkdir()
                self.assertTrue(photo_auto.resume(self.ws), "one that is set up later is asked")

    def test_what_needs_a_person_counts_nothing_fenced_where_that_is_left_out(self):
        self.photo(1, fences=["sealed"])
        self.photo(9)

        def said(**more):
            group, = [g for g in needs.build(self.ws, **more)["groups"] if g["key"] == "prepare"]
            return group["entries"][0]["what"][:2]

        self.assertEqual((said(), said(exclude_ai=True)), ("2 ", "1 "))
        photo_auto.finish(self.ws)
        self.assertEqual((said(), said(exclude_ai=True)), ("2 ", "1 "), "nor among those that wait for a reading")

    def cannot_be_held(self):
        """What a person meets where the run's lock cannot be opened: an error at once, nothing started, and the reason said."""
        began = time.monotonic()
        code, text = self.command("media", "auto", "--wait")
        self.assertEqual(code, 2, text)
        self.assertIn("Cannot", text)
        self.assertLess(time.monotonic() - began, 30)
        self.assertEqual((photo_auto.running(self.ws), photo_auto.progress(self.ws)["running"]), (False, False))
        with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}), mock.patch.object(photo_auto, "subprocess") as spawned:
            self.assertFalse(photo_auto.resume(self.ws))
            self.assertFalse(photo_auto.start(self.ws))
            self.assertEqual(self.command("media", "auto")[0], 2)
            spawned.Popen.assert_not_called()

    def test_a_lock_that_cannot_be_opened_is_an_error_and_not_another_run(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        for job in ("auto", "auto-person"):
            with self.subTest(job=job):
                lock = self.ws.cache_dir / f"{job}.lock"
                lock.unlink(missing_ok=True)
                lock.symlink_to(self.folder / "no" / "where")
                self.cannot_be_held()
                self.assertEqual(self.command("media", "auto", "--run")[0], 2)
                self.assertIn("Cannot open workspace lock", self.said("media", "auto", "--status")["blocked"])
                self.assertIn("Cannot open workspace lock", self.command("status")[1])
                self.assertTrue(photo_auto.asked(self.ws), "the request waits")
                with program.running(), mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}):
                    code, text = self.take_in(9)
                self.assertEqual((code, "being prepared in the background" in text), (0, False), text)
                self.assertEqual(photo_auto._STARTED, [])
                lock.unlink()
        photo_auto.finish(self.ws)
        self.assertNotIn("blocked", self.said("media", "auto", "--status"))

    def test_a_cache_folder_that_cannot_be_written_is_an_error(self):
        self.photo(1)
        photo_auto.ask(self.ws)
        for folder in (self.ws.cache_dir, self.ws.cache_dir / "auto"):
            with self.subTest(folder=folder.name):
                folder.chmod(0o500)
                try:
                    self.cannot_be_held()
                    self.assertIn("Cannot write in the cache folder", photo_auto.blocked(self.ws))
                finally:
                    folder.chmod(0o700)
        (self.ws.cache_dir / "auto").chmod(0o500)
        try:
            self.assertIn("Cannot write in the cache folder", self.command("status")[1])
        finally:
            (self.ws.cache_dir / "auto").chmod(0o700)

    def low(self, priority, *argv):
        """A command in a process of its own that starts at this priority, as a shell's background job does."""
        code = (f"import os, sys; os.setpriority(os.PRIO_PROCESS, 0, {priority}); sys.path.insert(0, sys.argv[1])\n"
                "from collator.cli import main\ncode = main(sys.argv[2:]); print('at', os.getpriority(os.PRIO_PROCESS, 0)); raise SystemExit(code)")
        return subprocess.run([sys.executable, "-B", "-c", code, str(Path(photo_auto.__file__).parents[1]), *argv, "-w", str(self.ws.root)], capture_output=True, text=True, timeout=PATIENCE)

    def test_a_run_started_at_any_priority_goes_through(self):
        self.photo(1)
        for priority, after in ((20, 20), (15, 15), (0, photo_auto.NICE)):
            if priority < os.getpriority(os.PRIO_PROCESS, 0):
                continue  # only an administrator raises a priority
            with self.subTest(priority=priority):
                done = self.low(priority, "media", "auto", "--wait")
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn(f"at {after}\n", done.stdout, "no more is given way than the run asks for")
                self.nothing_left(1)

    def test_a_run_goes_on_where_the_system_refuses_to_lower_it(self):
        with mock.patch.object(photo_auto.os, "getpriority", return_value=0), mock.patch.object(photo_auto.os, "setpriority", side_effect=PermissionError) as asked:
            photo_auto.give_way()
            asked.assert_called_once()

    def test_a_run_that_ends_before_its_time_is_said_until_one_ends_well(self):
        from collator import page_regions

        sid = self.photo(1)
        said = r"The last run that prepares photos stopped before its end: KeyError at collator/photo_auto.py:\d+"
        for start, early in (("--run", KeyError(f"{sid} secret")), ("--wait", KeyError("secret"))):
            with self.subTest(start):
                photo_auto.ask(self.ws)
                with mock.patch.object(photo_auto, "_round", side_effect=early), self.assertRaises(KeyError):
                    self.command("media", "auto", start)
                self.assertNotIn("secret", (self.ws.cache_dir / "auto" / "stopped-person.json").read_text())
                for command in (("status",), ("needs",), ("media", "auto", "--status")):
                    self.assertRegex(self.command(*command)[1], said)
                self.assertRegex(page_regions._said(self.ws, {"running": False})["stopped"], said)
                self.assertEqual(page_regions._said(self.ws, {"running": True}), {"running": True})
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertIsNone(photo_auto.stopped_early(self.ws))
                    for command in (("status",), ("needs",), ("media", "auto", "--status"), ("media", "auto", "--status", "--json")):
                        self.assertNotIn("before its end", (text := self.command(*command)[1]))
                        self.assertNotIn("KeyError", text)
                self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
                self.assertIsNone(photo_auto.stopped_early(self.ws))
                self.assertNotIn("stopped", self.said("media", "auto", "--status"))

    def test_a_person_is_told_of_an_assistants_run_that_ended_before_its_time(self):
        self.photo(1)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), mock.patch.object(photo_auto, "_round", side_effect=KeyError), self.assertRaises(KeyError):
            self.command("media", "auto", "--wait")
        self.assertIn("KeyError", photo_auto.line(self.ws)["say"])
        self.assertIn("KeyError", photo_auto.line(self.ws, "assistant")["say"])
        photo_auto.finish(self.ws)
        self.assertIsNone(photo_auto.stopped_early(self.ws, "assistant"))

    def test_a_person_is_told_of_the_later_of_two_runs_that_ended_early(self):
        for first, last in (("person", "assistant"), ("assistant", "person")):
            with self.subTest(last=last):
                for at, who in ((100, first), (200, last)):
                    photo_auto._folder(self.ws).joinpath(f"stopped-{who}.json").write_text(json.dumps({"at": at, "what": who}))
                self.assertEqual((photo_auto.stopped_early(self.ws)["what"], photo_auto.stopped_early(self.ws, "assistant")["what"]), (last, "assistant"))

    def test_a_damaged_note_of_a_run_that_ended_early_stops_no_status(self):
        def noted(person, assistant):
            for who, text in (("person", person), ("assistant", assistant)):
                photo_auto._folder(self.ws).joinpath(f"stopped-{who}.json").write_text(text)
            self.assertIn("waiting", photo_auto.status(self.ws))
            photo_auto.line(self.ws)
            return (photo_auto.stopped_early(self.ws) or {}).get("what")

        sound = json.dumps({"at": 200, "what": "sound"})
        for at in ('"300"', "null", "true", "[300]", '{"at": 300}', "NaN"):
            with self.subTest(at=at):
                damaged = f'{{"at": {at}, "what": "damaged"}}'
                self.assertEqual((noted(damaged, sound), noted(sound, damaged)), ("sound", "sound"), "no time is the earliest")
                self.assertEqual(noted(damaged, "{}"), "damaged", "what it says still stands")
        for text in ("[1]", '"text"', "300", "null", '{"at": 300}', '{"at": 300, "what": 5}', '{"at": 300, "what"'):
            with self.subTest(text=text):
                self.assertEqual((noted(text, sound), noted(sound, text), noted(text, text)), ("sound", "sound", None))

    def test_a_step_whose_lock_cannot_be_opened_is_stopped_and_not_waited_for(self):
        self.photo(1)
        (self.ws.cache_dir / "sites.lock").symlink_to(self.folder / "no" / "where")
        code, text = self.command("media", "auto", "--wait")
        self.assertEqual(code, 1, text)
        self.assertIn("Cannot open workspace lock", text)

    def readings(self):
        """Each reading on file and when it was written."""
        return {file.name: file.stat().st_mtime_ns for file in (self.ws.cache_dir / "sites" / "seen").glob("*.json")}

    def read_on_from(self, kept):
        self.assertTrue(kept)
        now = self.readings()
        self.assertEqual({name: now.get(name) for name in kept}, kept, "what was answered is not asked again")
        self.assertGreater(len(now), len(kept))
        self.assertEqual((photo_auto.asked(self.ws), photo_auto.unanswered(self.ws)), (False, None))

    def test_a_hub_that_goes_away_halfway_keeps_what_was_answered(self):
        hub = self.hub(quiet=2)
        hub.until, hub.sure = self.readings, 10  # a photo the first look does not place is looked at again
        self.photo(1), self.photo(9, 25), self.photo(20, -80)

        def leave():
            self.until(lambda: hub.silent, "nothing was answered")
            hub.close()

        leaving = threading.Thread(target=leave)
        leaving.start()
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        leaving.join(PATIENCE)
        self.assertTrue(photo_auto.unanswered(self.ws)["photos"])
        self.nothing_left(3)
        kept = self.readings()
        self.hub().sure = 10
        self.assertEqual(self.command("media", "auto", "--wait")[0], 0)
        self.read_on_from(kept)

    def test_a_run_killed_while_a_batch_is_out_leaves_no_process_and_asks_nothing_twice(self):
        hub = self.hub()
        hub.until, hub.sure = self.readings, 10  # a photo the first look does not place is looked at again
        self.photo(1), self.photo(9, 25), self.photo(20, -80)
        self.as_the_program()
        self.assertTrue(photo_auto.start(self.ws))
        child, = photo_auto._STARTED
        self.until(lambda: hub.silent, "nothing was answered")
        time.sleep(1)  # the batch's sender has its receipt
        os.kill(child.pid, signal.SIGKILL)
        child.wait()

        def gone():
            try:
                os.killpg(child.pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:  # macOS says this of a group whose members are dead and not collected yet
                return False

        killed = time.monotonic()
        self.until(gone, "a process of the run is left")
        self.assertLess(time.monotonic() - killed, 30)
        self.assertTrue(photo_auto.asked(self.ws))
        kept, hub.until, hub.silent = self.readings(), lambda: False, False
        self.assertIsNotNone(photo_auto.run(self.ws))
        self.read_on_from(kept)

    def test_the_readings_give_way_to_photos_taken_in_meanwhile(self):
        hub = self.hub()
        hub.silent = True
        self.photo(1)
        photo_auto.ask(self.ws)
        seen, done = [], threading.Event()

        def work():
            photo_auto.run(self.ws, lambda state: seen.append(state["step"]))
            done.set()

        threading.Thread(target=work).start()
        self.assertTrue(hub.came.wait(PATIENCE))
        self.photo(9, 25)
        began, hub.silent = time.monotonic(), True
        photo_auto.ask(self.ws)
        self.until(lambda: "looks" in seen[seen.index("readings"):], "it did not give way")
        self.assertLess(time.monotonic() - began, 30)
        hub.silent = False
        self.assertTrue(done.wait(PATIENCE))
        self.nothing_left(2)
        self.assertEqual([step for step, _ in itertools.groupby(seen) if step],
                         [*ONCE, *ONCE, "sites", "pictures", "frames", "lapse"])
        self.assertEqual((photo_auto.asked(self.ws), photo_auto.unanswered(self.ws)), (False, None))

    def test_a_run_whose_folder_is_removed_ends_and_the_next_is_whole(self):
        self.photo(1)
        real = photo_auto._cut
        for removed in ("auto", "."):
            with self.subTest(removed=removed):
                def cut(ws, tell):
                    shutil.rmtree(ws.cache_dir / removed)
                    return real(ws, tell)

                with mock.patch.object(photo_auto, "_cut", cut):
                    photo_auto.ask(self.ws)
                    photo_auto.run(self.ws)
                self.assertEqual((photo_auto.running(self.ws), photo_auto.asked(self.ws)), (False, False))

        def gone(ws, who, told):
            shutil.rmtree(ws.cache_dir / "auto")
            raise FileNotFoundError("the note of how far it is")

        photo_auto.ask(self.ws)
        with mock.patch.object(photo_auto, "_round", gone):
            self.assertIsNone(photo_auto.run(self.ws))
        self.photo(9, 25)
        photo_auto.finish(self.ws)
        self.assertEqual(self.steps(), ONCE)
        self.nothing_left(2)

    def test_an_intake_does_not_report_a_run_of_its_own_as_a_problem(self):
        self.as_the_program()
        with mock.patch.object(photo_auto, "subprocess"), self.ws.alone("looks"):
            got = json.loads(self.take_in(1, 0.0, "--json")[1])
            self.assertEqual((got["auto"], got["looks"].get("waiting")), ("started", None))
            got = json.loads(self.take_in(9, 0.0, "--json", "--no-auto")[1])
            self.assertIn("Another looks run", got["looks"]["waiting"], "where nothing will make them, it is said")

    def test_what_an_assistant_may_not_see_is_asked_for_in_the_persons_name(self):
        self.photo(1, fences=["sealed"])
        seen = self.photo(9)
        read = []
        real = photo_regions.photo_looks.make
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), \
                mock.patch.object(photo_looks, "make", side_effect=lambda ws, metas, *a, **k: (read.extend(metas), real(ws, metas, *a, **k))[1]):
            photo_auto.finish(self.ws)
            self.assertEqual(read, [seen])
            self.assertEqual(photo_auto.waiting(self.ws), {"looks": 0, "sites": 0, "readings": 0, "frames": 0, "lapses": 0})
            self.assertFalse(photo_auto.asked(self.ws))
        self.assertTrue(photo_auto.asked(self.ws))
        self.assertEqual(photo_auto.waiting(self.ws), {"looks": 1, "sites": 1, "readings": 0, "frames": 0, "lapses": 0})
        silent = self.ws.cache_dir / "auto" / "unanswered.json"
        silent.write_text(json.dumps({"at": time.time(), "why": "The hub gave no answer."}))
        self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 2)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(photo_auto.unanswered(self.ws)["photos"], 1, "an assistant is told of what it may see")
        silent.unlink()
        self.as_the_program()
        with mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.assertTrue(photo_auto.resume(self.ws))
            begun.assert_called_once()
        photo_auto.finish(self.ws)
        self.nothing_left(2)
        with mock.patch.object(photo_auto, "start") as begun:
            self.assertFalse(photo_auto.resume(self.ws))
            begun.assert_not_called()


@unittest.skipUnless(sys.platform == "darwin", "pictures are read on macOS")
class AddOnStepTests(unittest.TestCase):
    """The step of an add-on that has work of its own: here, one that draws a chart of the rings in invented photos."""
    STEP = "addon:growth-rings"
    WITH = [*ONCE[:-1], STEP, "readings"]
    setUpClass, tearDownClass = (classmethod(getattr(AutoTests, name).__func__) for name in ("setUpClass", "tearDownClass"))
    as_the_program, ended, shot, command, said, steps = (getattr(AutoTests, name) for name in ("as_the_program", "ended", "shot", "command", "said", "steps"))

    def setUp(self):
        AutoTests.setUp(self)
        self.forget()
        self.addCleanup(self.forget)
        packages.install(self.ws, GROWTH_RINGS / "packages" / "cores")
        self.ws = workspace.open_workspace(self.ws.root)

    @staticmethod
    def forget():
        for name in [n for n in sys.modules if n.split(".")[0] in ("growth_rings", "tree_rings")]:
            del sys.modules[name]

    def core(self, day=1):
        path, when = self.shot(day)
        return media.add(self.ws, [path], "tree", package="cores", modality="photo", captured_at=when, text="skip")["captures"][0]["source_id"]

    def changed(self, **fields):
        """Another add-on of the kind, by another name, with these fields of its manifest."""
        folder = self.folder / "tree-rings"
        shutil.copytree(GROWTH_RINGS, folder, ignore=shutil.ignore_patterns("__pycache__", "packages"))
        (folder / "growth_rings").rename(folder / "tree_rings")
        hooks = folder / "tree_rings" / "hooks.py"
        hooks.write_text(hooks.read_text().replace("growth-rings", "tree-rings").replace("ring-charts", "tree-rings"))
        data = {"schema_version": 1, "id": "tree-rings", "name": "Tree Rings", "version": "1.0.0", "collator": "0.42.0", "module": "tree_rings", **fields}
        (folder / "addon.json").write_text(json.dumps(data))
        return folder

    def hooks(self):
        addon, = [a for a in addons.usable() if a.id == "growth-rings"]
        return addons.load(addon)

    def row(self, step=STEP):
        return next(row for row in photo_auto.status(self.ws)["steps"] if row["step"] == step)

    def test_a_run_does_its_work_once_and_counts_it(self):
        addons.add(GROWTH_RINGS)
        sids = [self.core(1), self.core(9)]
        waits = "2 piece(s) of work wait for the growth-rings add-on (charting the rings of photos)"
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 2)
        for command in (("status",), ("needs",), ("media", "auto", "--status")):
            self.assertIn(waits, self.command(*command)[1])
        self.assertEqual(self.said("status")["visual"]["preparing"]["addons"], {"growth-rings": 2})
        told = []
        photo_auto.finish(self.ws, told.append)
        self.assertEqual(self.steps(), self.WITH)
        self.assertEqual({key: self.row()[key] for key in ("charted", "errors")}, {"charted": 2, "errors": 0})
        self.assertEqual([sorted(names) for names in self.hooks().CHARTED], [sorted(sids)])
        self.assertIn(self.STEP, [state["step"] for state in told])
        text = self.command("media", "auto", "--status")[1]
        self.assertRegex(text, r"charting the rings of photos: [\d.,]+ s; charted 2")
        self.assertIsNone(photo_auto.line(self.ws) and photo_auto.line(self.ws).get("addons"))
        photo_auto.finish(self.ws)
        self.assertEqual(self.steps(), ONCE, "nothing waits, so nothing is asked of it")
        self.assertEqual(len(self.hooks().CHARTED), 1)
        shutil.rmtree(addons.cache_folder(self.ws, "growth-rings"))
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 2, "what is gone from its folder waits again")

    def test_it_leaves_out_what_a_registration_sets_apart(self):
        addons.add(GROWTH_RINGS)
        kept, apart = self.core(1), self.core(9)
        media.set_apart(self.ws, [apart], "tree", "A picture of the saw")
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 1)
        photo_auto.finish(self.ws)
        self.assertEqual(self.hooks().CHARTED, [[kept]])

    def test_an_assistant_is_not_told_how_far_a_persons_run_is_in_it(self):
        addons.add(GROWTH_RINGS)
        self.core()
        told = []

        def prepare(ws, progress):
            note.write(done=30, of=100)
            for reader in ({}, {"COLLATOR_ASSISTANT": "1"}):
                with mock.patch.dict(os.environ, reader):
                    told.append((photo_auto.progress(self.ws), photo_auto.status(self.ws), photo_auto.line(self.ws)["say"], self.command("media", "auto", "--status")[1],
                                 self.command("status")[1]))
            told.append(photo_auto.line(self.ws, "assistant")["say"])
            return {"errors": []}

        with photo_auto._hold(self.ws, "auto"), mock.patch.object(self.hooks(), "prepare", side_effect=prepare):
            for by in ("person", "assistant"):
                with self.subTest(by=by):
                    told.clear()
                    note = photo_auto._Note(self.ws, by, None)
                    photo_auto._by_addon(self.ws, note, addons.preparing()[0])
                    (now, all_of_it, *said), (theirs, theirs_all, *theirs_said), as_one = told
                    self.assertEqual((now["done"], now["of"], all_of_it["of"]), (30, 100, 100))
                    self.assertTrue(all("30 of 100" in text for text in said), said)
                    self.assertEqual((theirs["step"], theirs["running"]), (self.STEP, True))
                    if by == "assistant":
                        self.assertEqual(theirs_all["of"], 100, "its own run it may follow")
                        continue
                    self.assertFalse({"done", "of"} & (set(theirs) | set(theirs_all)))
                    for text in (*theirs_said, as_one):
                        self.assertIn("charting the rings of photos.", text)
                        self.assertNotIn("100", text)
                    note.write(step="looks")
                    with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                        self.assertEqual(photo_auto.progress(self.ws)["of"], 100, "Collator's own steps count what it may see of the work")

    def test_what_it_keeps_in_a_folder_below_its_own_is_followed(self):
        addons.add(GROWTH_RINGS)
        sid = self.core()
        kept = lambda ws, sid: addons.cache_folder(ws, "growth-rings") / "charts" / "by-photo" / f"{sid}.txt"  # noqa: E731
        with mock.patch.object(self.hooks(), "_chart", side_effect=kept):
            photo_auto.finish(self.ws)
            self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 0)
            mark = photo_auto._mark(self.ws, "person")
            self.assertEqual(photo_auto._mark(self.ws, "person"), mark, "nothing moves it but a change")
            kept(self.ws, sid).unlink()
            self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 1)
            self.as_the_program()
            with mock.patch.object(photo_auto, "start", return_value=True) as begun:
                self.assertTrue(photo_auto.resume(self.ws))
                begun.assert_called_once()

    def test_the_folders_followed_are_bounded(self):
        folder = self.folder / "kept"
        deep = folder / "/".join("abcdef")
        deep.mkdir(parents=True)
        (folder / "away").symlink_to(self.folder)
        self.assertEqual([name for name, *_ in photo_auto._files_of(folder)], ["a", "a/b", "a/b/c"][:photo_auto.FOLLOW_DEPTH])
        with mock.patch.object(photo_auto, "FOLLOW", 2):
            self.assertEqual(len(photo_auto._files_of(folder)), 2)

    def test_what_a_reading_settles_brings_it_more_work_in_the_same_run(self):
        addons.add(GROWTH_RINGS)
        self.core()
        note, work = photo_auto._Note(self.ws, "person", None), [["a"], ["a"], ["a", "b"]]
        with mock.patch.object(self.hooks(), "unprepared", side_effect=lambda ws: work[0]), mock.patch.object(self.hooks(), "prepare", return_value={}) as asked:
            for calls in (1, 1, 2):
                photo_auto._shown(self.ws, note, True)
                self.assertEqual(asked.call_count, calls)
                work.pop(0)

    def test_whatever_goes_wrong_in_it_stops_nothing_else(self):
        addons.add(GROWTH_RINGS)
        self.core()
        hooks, begun = self.hooks(), mock.Mock(return_value=True)
        self.as_the_program()
        for name, does, said in (("raises", RuntimeError("no ink"), "RuntimeError: no ink"), ("ends", SystemExit(3), "SystemExit"),
                                 ("gives nothing", [None], "did not say what it prepared"), ("gives odd errors", [{"errors": 3}], "did not say what it prepared")):
            with self.subTest(name), mock.patch.object(hooks, "prepare", side_effect=does), mock.patch.object(photo_auto, "start", begun):
                self.assertEqual(self.command("media", "auto", "--wait")[0], 1)
                self.assertEqual(self.steps(), self.WITH)
                self.assertIn(said, self.row()["stopped"])
                self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 0, "the next run tries it again, and not every visit")
                self.assertFalse(photo_auto.resume(self.ws))
        odd = {"charted": 3, "gave_way": 1, "waiting": 2, "seconds": -5, "A Name": 4, "sure": True, "said": "zinnia", "errors": []}
        with mock.patch.object(hooks, "prepare", return_value=odd):
            photo_auto.finish(self.ws)
        self.assertEqual({key: n for key, n in self.row().items() if key != "seconds"}, {"step": self.STEP, "charted": 3, "errors": 0})
        self.assertGreaterEqual(self.row()["seconds"], 0)
        self.assertFalse(photo_auto.asked(self.ws))
        photo_auto.finish(self.ws)
        self.assertEqual((self.steps(), self.row()["charted"]), (self.WITH, 1))

    def test_one_that_cannot_say_what_waits_is_said_and_the_others_go_on(self):
        addons.add(GROWTH_RINGS)
        addons.add(self.changed(prepares={}))
        self.core()
        other = "addon:tree-rings"
        for does, said in ((KeyError("x"), "KeyError"), (["abc"], "as a list of names")):
            with self.subTest(said), mock.patch.object(self.hooks(), "unprepared", side_effect=does if isinstance(does, Exception) else lambda ws: "abc"):
                shutil.rmtree(self.ws.cache_dir / "addons", ignore_errors=True)
                photo_auto.finish(self.ws)
                self.assertIn(said, self.row()["stopped"])
                self.assertIn(other, self.steps())
                self.assertEqual(self.steps()[-1], "readings")
                self.assertIn(said, photo_auto.line(self.ws)["say"])
                self.assertIn("preparing what the Tree Rings add-on shows", self.command("media", "auto", "--status")[1])
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 1, "once mended it says so with nothing else changed")

    def test_code_that_does_not_load_is_said(self):
        folder = self.changed(prepares={})
        addons.add(folder)
        (folder / "tree_rings" / "hooks.py").write_text("raise SystemExit(4)\n")
        self.core()
        photo_auto.finish(self.ws)
        self.assertEqual(self.steps(), [*ONCE[:-1], "addon:tree-rings", "readings"])
        self.assertIn("SystemExit", self.row("addon:tree-rings")["stopped"])
        self.assertIn("The tree-rings add-on failed", photo_auto.line(self.ws)["say"])

    def test_a_lock_it_cannot_get_holds_the_run_for_a_while_only(self):
        addons.add(GROWTH_RINGS)
        self.core()
        with self.ws.alone("ring-charts"), mock.patch.object(photo_auto, "PATIENT", 0.2), mock.patch.object(photo_auto, "LOOK_IN", 0.05):
            photo_auto.finish(self.ws)
            self.assertEqual(self.steps(), self.WITH)
            self.assertIn("stopped", self.row())
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 1, "it was not tried, so it waits")
        held, let_go = threading.Event(), threading.Event()

        def hold():
            with self.ws.alone("ring-charts"):
                held.set()
                let_go.wait(PATIENCE)

        other = threading.Thread(target=hold)
        other.start()
        held.wait(PATIENCE)
        with mock.patch.object(photo_auto, "LOOK_IN", 0.05):
            threading.Timer(0.5, let_go.set).start()
            photo_auto.finish(self.ws)
        other.join()
        self.assertEqual(self.row()["charted"], 1)

    def test_it_holds_none_of_the_locks_the_page_works_under(self):
        addons.add(GROWTH_RINGS)
        self.core()
        free, real = [], self.hooks().prepare

        def prepare(ws, progress):
            for job in ("looks", "sites", "seen", "clips", photo_lapse.ALONE):
                with ws.alone(job):
                    free.append(job)
            free.append(photo_auto.ahead(self.ws, "sites"))
            return real(ws, progress)

        with mock.patch.object(self.hooks(), "prepare", prepare):
            photo_auto.finish(self.ws)
        self.assertEqual(free, ["looks", "sites", "seen", "clips", photo_lapse.ALONE, None])
        self.assertEqual(self.row()["charted"], 1)

    def test_it_gives_way_to_photos_taken_in_meanwhile(self):
        addons.add(GROWTH_RINGS)
        self.core()
        real, asked = self.hooks().prepare, []

        def prepare(ws, progress):
            if not asked:
                asked.append(progress(0, 1))
                photo_auto.ask(self.ws)
            return real(ws, progress)

        with mock.patch.object(self.hooks(), "prepare", prepare):
            photo_auto.finish(self.ws)
        self.assertEqual(asked, [False])
        self.assertEqual([len(names) for names in self.hooks().CHARTED], [1, 1])
        self.assertEqual((self.row()["charted"], photo_auto.waiting(self.ws)[self.STEP], photo_auto.asked(self.ws)), (1, 0, False))

    def test_a_lost_run_is_taken_up_where_it_says_that_something_waits(self):
        self.core()
        photo_auto.finish(self.ws)
        (self.ws.cache_dir / "auto" / "unanswered.json").unlink(missing_ok=True)
        photo_auto._left_file(self.ws, "person").unlink()
        with mock.patch.object(photo_auto, "_left", side_effect=lambda ws, who: {"looks": [], "sites": [], "readings": [], "frames": [], "lapses": [], **photo_auto._left_to_addons(ws, who, True)}), \
                mock.patch.object(photo_auto, "start", return_value=True) as begun:
            self.as_the_program()
            self.assertFalse(photo_auto.resume(self.ws))
            addons.add(GROWTH_RINGS)
            self.assertTrue(photo_auto.resume(self.ws), "an add-on added since has work too")
            begun.assert_called_once()

    def test_a_failure_of_one_photo_is_counted_and_waits_for_the_next_run(self):
        addons.add(GROWTH_RINGS)
        sid = self.core()
        with mock.patch.object(self.hooks(), "prepare", return_value={"charted": 0, "errors": [{"source_id": sid, "reason": "torn"}]}):
            photo_auto.finish(self.ws)
        self.assertEqual((self.row()["errors"], photo_auto.waiting(self.ws)[self.STEP]), (1, 0))
        later = self.core(9)
        self.assertEqual(photo_auto.waiting(self.ws)[self.STEP], 1)
        photo_auto.finish(self.ws)
        self.assertEqual([sorted(names) for names in self.hooks().CHARTED], [sorted([sid, later])])

    def test_nothing_starts_it_where_a_run_is_left_out(self):
        addons.add(GROWTH_RINGS)
        hooks = self.hooks()

        def take_in(day, *more):
            path, when = self.shot(day)
            self.assertEqual(self.command("media", "add", str(path), "--subject", "tree", "--package", "cores", "--modality", "photo", "--captured-at", when, *more)[0], 0)

        os.environ["COLLATOR_AUTO"] = "1"
        take_in(1)  # the commands alone are not the program
        self.as_the_program()
        take_in(2, "--no-auto")
        os.environ["COLLATOR_AUTO"] = "0"
        take_in(3)
        self.assertFalse(photo_auto.resume(self.ws))
        self.assertEqual((photo_auto._STARTED, hooks.CHARTED), ([], []))

    def test_one_that_declares_nothing_or_is_not_in_use_is_not_loaded(self):
        self.core()
        addons.add(self.changed())
        for _ in range(2):
            photo_auto.finish(self.ws)
            self.command("status"), self.command("needs")
            self.assertEqual(self.steps(), ONCE)
            self.assertFalse({"growth_rings", "tree_rings"} & set(sys.modules))
            addons.remove("tree-rings")
            addons.add(GROWTH_RINGS)
            with mock.patch.object(addons, "VERSION", "0.1.0"):
                self.assertEqual(addons.preparing(), [], "one that cannot be used")
            addons.remove("growth-rings")
            addons.add(self.folder / "tree-rings")


if __name__ == "__main__":
    unittest.main()
