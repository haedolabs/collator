"""Questions to a local model that only this computer answers.

The Local Models Hub may pass an ordinary request on to another computer linked to it. A batch that names no peers is
answered here or not at all, so a picture asked about this way stays on this computer. The questions waiting at one
moment go in one batch, and each caller waits for its own answer.

Where the endpoint is no hub, or a hub without such batches, nothing is sent and the reason is given: a server that does
not say where it answers promises nothing.

One batch is under way at a time, so no more than `MOST_AT_ONCE` pictures are read at once, and what is asked meanwhile
goes in the next. Once a batch ends with a question unanswered, because the hub took nothing, could not be reached, or
gave no answer for long, that sender sends nothing more: whatever waits or is asked later is refused with the same reason.
A hub that takes the connection and says nothing is waited for `FIRST` seconds at each step before a batch is out: whether
it is one, which models it has, and whether it takes the batch.

The hub takes a batch from a program in a folder of the person's own and keeps it under that folder. A page started by
the system runs in none, so this file is also the small program that sends one batch, started in the workspace's folder.
It imports nothing of the package. Its input stays open for as long as the answers are wanted: when that ends, also
because the caller was killed, the program ends the run at the hub, which starts none of its questions after that, and
then itself."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

GATHER = 0.2      # seconds a batch waits for the questions asked at the same moment
EVERY = 1.0       # seconds between two looks at a batch
QUIET = 1800      # seconds without one answer after which the rest are given up
MOST_AT_ONCE = 8
MOST_BYTES = 8 * 1024 * 1024
HOSTS = ("localhost", "127.0.0.1", "::1")
FIRST = 30        # seconds the hub may take to answer before a batch is out
SOON = 10         # seconds a look at a batch may take, and so what a hub that hangs can add to leaving
STOPPED = "The run was told to stop before every question was answered."
ROUTE = "/v1/chat/completions"
REFUSED = ("Nothing was sent. Pictures are read only by a model that is sure to answer on this computer, which takes the "
           "Local Models Hub and its batches: ")


class LocalOnly:
    """Sends chat requests as batches that no other computer may answer. Called as a transport is: (url, payload)."""

    def __init__(self, folder, step, send, failure):
        """`send` answers the requests that hold no question, such as the list of models; `failure` is the error raised.
        One raised because this sender sends nothing more has `unasked`: whether its question was never sent."""
        self.folder, self.step, self.send, self.failure = str(folder), step, send, failure
        self.refused = None  # why nothing more is sent, once that is known
        self.stop = None  # a callable that says whether to stop, asked before each batch and every second while one is out
        self._lock, self._waiting, self._running, self._checked, self.sent = threading.Lock(), [], False, False, 0

    def __call__(self, url, payload=None):
        if self.refused:
            raise self.over()
        if payload is None:
            if not self._checked:
                self._check(url)
                self._checked = True
            return self.send(url, None)
        base = url[:-len("/chat/completions")] if url.endswith("/v1/chat/completions") else None
        if base is None or urllib.parse.urlsplit(url).hostname not in HOSTS:
            raise self.failure(REFUSED + "this endpoint is not one.")
        ask = {"base": base[:-len("/v1")], "body": payload, "done": threading.Event(), "answer": None, "unasked": None}
        with self._lock:
            if self.refused:
                raise self.over()
            self._waiting.append(ask)
            first, self._running = not self._running, True
        if first:
            threading.Thread(target=self._batches, name="collator-batches", daemon=True).start()
        ask["done"].wait()
        if isinstance(ask["answer"], dict):
            return ask["answer"]
        raise self.failure(ask["answer"]) if ask["unasked"] is None else self.over(ask["unasked"])

    def over(self, unasked=True):
        """The error for a question this sender gives no answer to."""
        error = self.failure(self.refused)
        error.unasked = unasked
        return error

    def _told_to_stop(self):
        try:
            return self.stop is not None and bool(self.stop())
        except Exception:  # noqa: BLE001 - callers wait on this thread, and one that cannot say goes on with nothing
            return True

    def _check(self, url):
        parts, why = urllib.parse.urlsplit(url), "the server at this address is not one"
        try:
            if parts.hostname in HOSTS and self.send(f"{parts.scheme}://{parts.netloc}/hub/health", None).get("hub") == "local-models":
                return
        except (self.failure, OSError, ValueError, AttributeError) as e:
            why = f"none answers at this address ({str(e).rstrip('.')})"
        self.refused = f"{REFUSED}{why}."
        raise self.over()

    def _batches(self):
        while True:
            time.sleep(GATHER)
            stop = self._told_to_stop()
            with self._lock:
                if stop:
                    self.refused = self.refused or STOPPED
                batch, self._waiting = self._waiting, []
                self._running = bool(batch) and not self.refused
            if not self._running:
                return self._leave(batch, True)
            why = None
            try:
                why = self._run(batch)
            except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
                why = f"The hub's batch could not be read: {type(e).__name__}: {e}"
            finally:
                if left := [ask for ask in batch if not ask["done"].is_set()]:
                    with self._lock:
                        self.refused = why or "The hub's batch ended without an answer."
                    self._leave(left, False)

    def _leave(self, asks, unasked):
        for ask in asks:
            ask["unasked"] = unasked
            ask["done"].set()

    def _run(self, batch):
        """One batch, in a program of its own, which prints a line for each answer as it comes. What stopped it, if anything."""
        self.sent += len(batch)
        why, ended, stopped = None, threading.Event(), threading.Event()
        with subprocess.Popen([sys.executable, "-I", "-B", os.path.abspath(__file__)], cwd=self.folder, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            def watch():
                while not ended.wait(EVERY):
                    if self._told_to_stop():
                        stopped.set()
                        child.stdin.close()
                        return

            child.stdin.write(json.dumps({"base": batch[0]["base"], "step": self.step, "bodies": [ask["body"] for ask in batch]}).encode() + b"\n")
            child.stdin.flush()
            watching = threading.Thread(target=watch, name="collator-batch-stop", daemon=True)
            watching.start()
            try:
                for line in child.stdout:
                    row = json.loads(line)
                    if "stopped" in row:
                        why = row["stopped"]
                    else:
                        batch[row["n"]]["answer"] = row.get("response") or row.get("error")
                        batch[row["n"]]["done"].set()
            finally:
                ended.set()
                watching.join()
        return STOPPED if stopped.is_set() else why


def sender(ws, step):
    """What sends a workspace's questions so that only this computer can answer them."""
    from functools import partial

    from . import CollatorError, suggest

    return LocalOnly(ws.root, step, partial(suggest._http, step=step, local_only=True, timeout=FIRST), CollatorError)


# ---------------------------------------------------------------- the program

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _call(url, data=None, timeout=SOON):
    """(status, object) of one exchange with the hub on this computer."""
    request = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode(), headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as reply:
            status, raw = reply.status, reply.read(MOST_BYTES + 1)
    except urllib.error.HTTPError as e:
        with e:
            status, raw = e.code, e.read(MOST_BYTES + 1)
    try:
        found = json.loads(raw) if len(raw) <= MOST_BYTES else None
    except ValueError:
        found = None
    return status, found if isinstance(found, dict) else {}


def batch(base, step, bodies, tell, call=_call, wait=None, clock=time.monotonic) -> None:
    """Submit these questions as one batch for this computer alone, and tell each answer as it comes. `wait(seconds)`
    returns early, and true, once nobody wants the answers. Left with questions open, for whatever reason, it ends the
    batch's run at the hub: those being answered are finished there, and no other is started."""
    wait = wait or threading.Event().wait
    try:
        status, hub = call(base + "/hub/health", timeout=FIRST)
    except OSError as e:
        return tell({"stopped": f"{REFUSED}none answers at {base} ({getattr(e, 'reason', e)})."})
    if status != 200 or hub.get("hub") != "local-models":
        return tell({"stopped": f"{REFUSED}the server at {base} is not one."})
    if wait(0):
        return None
    jobs = [{"custom_id": f"q-{n}", "method": "POST", "url": ROUTE, "body": body} for n, body in enumerate(bodies)]
    try:
        status, made = call(base + "/hub/batches", {"jobs": jobs, "peers": [], "phase": step, "parallel": min(MOST_AT_ONCE, len(jobs)), "read_files": False}, timeout=FIRST)
    except OSError as e:
        return tell({"stopped": f"The hub did not take the batch: {e}"})
    if status != 202 or not isinstance(made.get("job"), str):
        return tell({"stopped": f"{REFUSED}the hub did not take the batch ({made.get('error') or f'HTTP {status}'})."})
    left = dict(enumerate(jobs))
    try:
        _follow(f"{base}/hub/batches/{made['job']}", left, tell, call, wait, clock)
    finally:
        if left and isinstance(made.get("run_id"), str):
            try:
                call(base + "/hub/runs", {"run_id": made["run_id"], "end": True})
            except OSError:
                pass


def _follow(where, left, tell, call, wait, clock):
    """Tell each answer of a batch as it comes and take it out of `left`, until none is left or something stops it."""
    of, last = len(left), clock()
    while left:
        if wait(EVERY):
            return None
        try:
            _, state = call(where)
            for n in list(left)[:3 * MOST_AT_ONCE] if state.get("done") != of - len(left) else ():  # answered about in order
                if wait(0):
                    return None
                _, found = call(f"{where}/results?custom_id=q-{n}")
                for row in found.get("results") or ():
                    del left[n]
                    last = clock()
                    tell({"n": n, "response": row["response"]} if row.get("ok") and isinstance(row.get("response"), dict)
                         else {"n": n, "error": f"The local model did not answer: {row.get('error') or 'no reason given'}"})
        except BrokenPipeError:
            raise  # nobody reads the answers any more
        except OSError:
            state = {}  # the hub hands over to a new worker now and then; the batch goes on
        if left and state.get("state") == "ended":
            return tell({"stopped": "The hub ended the batch before every question was answered."})
        if left and clock() - last > QUIET:
            return tell({"stopped": f"The hub gave no answer in {QUIET // 60} minutes" + (f": {state['reason']}." if state.get("reason") else ".")})


def main():
    asked, unwanted = json.loads(sys.stdin.buffer.readline()), threading.Event()

    def tell(row):
        print(json.dumps(row), flush=True)

    def watch():
        os.read(sys.stdin.fileno(), 1)  # returns when the caller closes it or is gone
        unwanted.set()

    for name in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(name, lambda *_: sys.exit(1))
    threading.Thread(target=watch, daemon=True).start()
    batch(asked["base"], asked["step"], asked["bodies"], tell, wait=unwanted.wait)


if __name__ == "__main__":
    main()
