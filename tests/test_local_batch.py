"""Questions only this computer may answer: a stand-in for the hub on a port of its own, and what it is sent."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, local_batch


class Hub:
    """Takes batches and answers each question with its own words, one more at every look, and none past `silent` in a batch."""

    def __init__(self, name="local-models", refuses=None, fails=(), ends=None, silent=None, hangs=None):
        self.batches, self.paths, self.dones, self.ended, self.looked = [], [], [], [], threading.Event()
        self.over = threading.Event()
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                hub.paths.append(self.path)
                if self.path == hangs:
                    hub.over.wait(20)
                if self.path == "/hub/health":
                    return self.reply(200, {"ok": True, "hub": name} if name else {})
                if self.path == "/v1/models":
                    return self.reply(200, {"data": [{"id": "reader"}]})
                n = int(self.path.split("/")[3].partition("?")[0])
                jobs = hub.batches[n]["jobs"]
                if "/results" not in self.path:
                    hub.dones[n] = min(len(jobs) if silent is None else silent, hub.dones[n] + 1)
                    hub.looked.set()
                    return self.reply(200, {"state": "ended" if ends is not None and hub.dones[n] > ends else "running", "done": hub.dones[n], "of": len(jobs)})
                k = int(self.path.rpartition("-")[2])
                if k >= hub.dones[n] or ends is not None and k >= ends:
                    return self.reply(404, {"error": "not yet"})
                words = jobs[k]["body"]["say"]
                row = {"custom_id": f"q-{k}", "ok": words not in fails}
                row.update({"error": "it was cut short"} if words in fails else {"response": {"choices": [{"message": {"content": words}}]}})
                self.reply(200, {"results": [row]})

            def do_POST(self):
                hub.paths.append(self.path)
                if self.path == hangs:
                    hub.over.wait(20)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/hub/runs":
                    hub.ended.append((body["run_id"], body["end"]))
                    return self.reply(200, {"ok": True})
                if refuses:
                    return self.reply(400, {"ok": False, "error": refuses})
                hub.batches.append(body)
                hub.dones.append(0)
                self.reply(202, {"ok": True, "job": str(len(hub.batches) - 1), "run_id": f"r{len(hub.batches) - 1}"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.over.set()
        self.server.shutdown()
        self.server.server_close()


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        patched = patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"})
        patched.start()
        self.addCleanup(patched.stop)

    def hub(self, **how):
        hub = Hub(**how)
        self.addCleanup(lambda: hub.server.socket.fileno() < 0 or hub.close())

        class Place:
            root = self.folder
        return hub, local_batch.sender(Place, "read pictures")

    def ask(self, hub, send, words):
        return send(hub.base + "/v1/chat/completions", {"say": words})["choices"][0]["message"]["content"]

    def test_every_question_goes_in_a_batch_that_names_no_other_computer(self):
        hub, send = self.hub()
        self.assertEqual(send(hub.base + "/v1/models"), {"data": [{"id": "reader"}]})
        with ThreadPoolExecutor(12) as pool:
            got = list(pool.map(lambda n: self.ask(hub, send, f"word {n}"), range(12)))
        self.assertEqual(got, [f"word {n}" for n in range(12)], "each caller has its own answer")
        self.assertEqual(sum(len(batch["jobs"]) for batch in hub.batches), 12)
        self.assertEqual(send.sent, 12)
        for batch in hub.batches:
            self.assertEqual((batch["peers"], batch["phase"]), ([], "read pictures"))
            self.assertLessEqual(batch["parallel"], local_batch.MOST_AT_ONCE)
            self.assertEqual({job["url"] for job in batch["jobs"]}, {"/v1/chat/completions"})
        self.assertNotIn("/v1/chat/completions", hub.paths, "nothing goes by the route another computer may answer")
        self.assertEqual(self.ask(hub, send, "later"), "later", "and one asked afterwards starts a batch of its own")

    def test_a_server_that_is_no_hub_is_sent_nothing(self):
        hub, send = self.hub(name=None)
        for _ in range(2):
            with self.assertRaisesRegex(CollatorError, "Nothing was sent"):
                send(hub.base + "/v1/models")
        with self.assertRaisesRegex(CollatorError, "Nothing was sent"):
            self.ask(hub, send, "a")
        self.assertEqual((hub.batches, set(hub.paths)), ([], {"/hub/health"}))

    def test_a_named_model_is_no_way_around_that(self):
        hub, send = self.hub(name="another")
        with self.assertRaisesRegex(CollatorError, "Nothing was sent"):
            self.ask(hub, send, "a")
        self.assertEqual((hub.batches, set(hub.paths)), ([], {"/hub/health"}))

    def test_an_address_elsewhere_is_never_reached(self):
        _, send = self.hub()
        for url in ("http://203.0.113.9:1/v1/models", "http://203.0.113.9:1/v1/chat/completions"):
            with self.assertRaisesRegex(CollatorError, "Nothing was sent"):
                send(url, {"say": "a"} if url.endswith("completions") else None)

    def test_a_hub_that_does_not_take_the_batch_says_why_and_is_not_asked_again(self):
        hub, send = self.hub(refuses="not a project folder")
        with self.assertRaisesRegex(CollatorError, "Nothing was sent.*not a project folder"):
            self.ask(hub, send, "a")
        asked = len(hub.paths)
        with self.assertRaisesRegex(CollatorError, "not a project folder"):
            self.ask(hub, send, "b")
        self.assertEqual(len(hub.paths), asked)

    def test_one_question_that_fails_leaves_the_others(self):
        hub, send = self.hub(fails=("bad",))
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(self.ask, hub, send, words) for words in ("one", "bad", "two")]
        self.assertEqual([jobs[0].result(), jobs[2].result()], ["one", "two"])
        with self.assertRaisesRegex(CollatorError, "cut short"):
            jobs[1].result()

    def test_a_batch_the_hub_ends_early_is_no_silence(self):
        hub, send = self.hub(ends=0)
        with self.assertRaisesRegex(CollatorError, "ended the batch"):
            self.ask(hub, send, "a")

    def test_with_no_server_there_it_says_so(self):
        hub, send = self.hub()
        hub.close()
        with self.assertRaisesRegex(CollatorError, "Nothing was sent.*none answers"):
            send(hub.base + "/v1/models")

    def test_a_hub_that_never_answers_at_first_is_soon_given_up(self):
        with patch.object(local_batch, "FIRST", .3, create=True):
            for path in ("/hub/health", "/v1/models"):
                hub, send = self.hub(hangs=path)
                began = time.monotonic()
                with self.assertRaisesRegex(CollatorError, "timed out"):
                    send(hub.base + "/v1/models")
                self.assertLess(time.monotonic() - began, 5, path)
            for path in ("/hub/health", "/hub/batches"):
                hub, send = self.hub(hangs=path)
                self.here(send)
                began = time.monotonic()
                with self.assertRaisesRegex(CollatorError, "timed out"):
                    self.ask(hub, send, "a")
                self.assertLess(time.monotonic() - began, 5, path)
        self.assertLessEqual(local_batch.FIRST, 30)

    def here(self, send):
        """Have the sender's batches run in this process, where the waits can be set."""
        def run(batch):
            stopped = []

            def tell(row):
                if "stopped" in row:
                    return stopped.append(row["stopped"])
                batch[row["n"]]["answer"] = row.get("response") or row.get("error")
                batch[row["n"]]["done"].set()
            local_batch.batch(batch[0]["base"], send.step, [ask["body"] for ask in batch], tell)
            return stopped[0] if stopped else None
        for patched in (patch.object(send, "_run", run), patch.multiple(local_batch, EVERY=.001, QUIET=.05, GATHER=.01)):
            patched.start()
            self.addCleanup(patched.stop)

    def outcomes(self, hub, send, count):
        """What came of so many questions, two at a time: (answered, the errors)."""
        def one(n):
            try:
                return self.ask(hub, send, f"word {n}")
            except CollatorError as e:
                return e
        with ThreadPoolExecutor(2) as pool:
            got = list(pool.map(one, range(count)))
        return [row for row in got if isinstance(row, str)], [row for row in got if not isinstance(row, str)]

    def test_after_one_silence_nothing_more_is_sent(self):
        hub, send = self.hub(silent=0)
        self.here(send)
        answered, errors = self.outcomes(hub, send, 12)
        self.assertEqual((len(hub.batches), answered, len(errors)), (1, [], 12))
        self.assertEqual(len({str(e) for e in errors}), 1)
        self.assertIn("The hub gave no answer", str(errors[0]))
        self.assertEqual(sum(not e.unasked for e in errors), len(hub.batches[0]["jobs"]), "the others were never sent")
        self.assertEqual(hub.ended, [("r0", True)], "and the hub is told that nobody waits for that batch")

    def test_what_was_answered_before_a_silence_stands(self):
        hub, send = self.hub(silent=1)
        self.here(send)
        with patch.object(local_batch, "GATHER", .2):
            answered, errors = self.outcomes(hub, send, 6)
        self.assertEqual((len(hub.batches), len(answered), [e.unasked for e in errors].count(False)), (1, 1, 1))

    def test_a_finished_batch_is_not_ended(self):
        hub, send = self.hub()
        self.assertEqual((self.ask(hub, send, "a"), hub.ended), ("a", []))

    def test_a_stop_said_between_two_batches_sends_no_other(self):
        hub, send = self.hub()
        send.stop = lambda: False
        self.assertEqual(self.ask(hub, send, "a"), "a")
        send.stop = lambda: True
        for _ in range(2):
            with self.assertRaisesRegex(CollatorError, "told to stop") as raised:
                self.ask(hub, send, "b")
            self.assertTrue(raised.exception.unasked)
        self.assertEqual((len(hub.batches), hub.ended), (1, []))

    def test_a_stop_that_fails_is_a_stop(self):
        hub, send = self.hub()
        send.stop = lambda: 1 // 0
        with self.assertRaisesRegex(CollatorError, "told to stop"):
            self.ask(hub, send, "a")
        self.assertEqual(hub.batches, [])

    def test_a_stop_gives_up_the_batch_that_is_out_and_ends_its_run(self):
        hub, send = self.hub(silent=0)
        send.stop = hub.looked.is_set
        with ThreadPoolExecutor(1) as pool:
            error = pool.submit(self.ask, hub, send, "a").exception(20)
        self.assertRegex(str(error), "told to stop")
        self.assertEqual((error.unasked, hub.ended), (False, [("r0", True)]))

    def test_a_caller_that_is_killed_leaves_no_program_behind(self):
        hub, _ = self.hub(silent=0)
        caller = """if True:
            import subprocess, sys
            from collator import local_batch
            class Popen(subprocess.Popen):
                def __init__(self, *args, **how):
                    super().__init__(*args, **how)
                    print(self.pid, flush=True)
            subprocess.Popen = Popen
            local_batch.LocalOnly(sys.argv[1], "read", None, ValueError)(sys.argv[2] + "/v1/chat/completions", {"say": "a"})"""
        with subprocess.Popen([sys.executable, "-c", caller, str(self.folder), hub.base], cwd=Path(local_batch.__file__).parents[1], stdout=subprocess.PIPE) as parent:
            child = int(parent.stdout.readline())
            try:
                self.assertTrue(hub.looked.wait(20))
            finally:
                parent.kill()
        until = time.monotonic() + 5
        try:
            while time.monotonic() < until:
                os.kill(child, 0)
                time.sleep(.05)
            os.kill(child, signal.SIGKILL)
            self.fail("the program goes on after its caller")
        except ProcessLookupError:
            pass
        self.assertEqual(hub.ended, [("r0", True)])


if __name__ == "__main__":
    unittest.main()
