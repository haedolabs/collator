"""Invented one-frame passes exercise the alignment queue and its on-disk checkpoints."""
import contextvars
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from collator import CollatorError, clip_stills, photo_frames, photo_looks, sources, workspace
from extractors import visual
from _helpers import TempCache


def passes(*clips):
    return [((sid, at, at), sid, ({at}, {}, (at, at))) for at, sid in enumerate(clips)]


class FrameWorkers(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        self.ws = workspace.init(Path(folder) / "study", "research-archive")
        self.kept = photo_frames.Kept(self.ws)
        self.owner = threading.get_ident()
        self.read, self.saved, self.progress = [], [], []
        self.todo = passes("a", "a", "b", "c", "d", "e")
        self.context = contextvars.ContextVar("reader")
        stack.enter_context(mock.patch.object(photo_frames, "_todo", lambda *a, **kw: self.todo))
        stack.enter_context(mock.patch.object(visual, "ready"))
        stack.enter_context(mock.patch.object(sources, "load_meta", lambda ws, sid: sid))
        stack.enter_context(mock.patch.object(sources, "verified_original", lambda ws, meta: meta))
        stack.enter_context(mock.patch.object(photo_looks, "open_to", lambda ws, meta: meta != "hidden"))
        stack.enter_context(mock.patch.object(clip_stills, "frames", self.scan))

        add = photo_frames.Kept.add

        def save(store, clip, first, last, found, rests):
            self.assertEqual(threading.get_ident(), self.owner)
            add(store, clip, first, last, found, rests)
            self.saved.append((clip, first, last))

        stack.enter_context(mock.patch.object(photo_frames.Kept, "add", save))

    def scan(self, ws, sid, meta, originals):
        self.assertEqual(threading.get_ident(), self.owner)
        self.read.append(sid)
        if sid == "missing":
            raise OSError("Missing clip")
        return {"rows": [[n, True, 1, False, 1] for n in range(10)], "best": 1, "height": 100}

    def align(self, workers, stop=None, before=None):
        def line(path, times, *args, **kwargs):
            self.assertEqual(self.context.get(), "local")
            if before:
                before(path, times[0])
            return {"aspect": 1, "pairs": [], "sharp": [times[0] + 1]}

        def tell(n, total):
            self.assertEqual(threading.get_ident(), self.owner)
            self.assertEqual(set(self.saved), set(self.kept.all()))
            self.progress.append((n, total))

        with mock.patch.dict(os.environ, COLLATOR_FRAME_WORKERS=str(workers)), mock.patch.object(visual, "line_pass", line):
            token = self.context.set("local")
            try:
                return photo_frames.catch_up(self.ws, progress=tell, sites=[], stop=stop)
            finally:
                self.context.reset(token)

    def test_out_of_order_alignment_matches_one_worker(self):
        def serial(path, at):
            self.assertEqual(threading.get_ident(), self.owner)

        expected = self.align(1, before=serial)
        self.assertEqual(expected, {"made": 6, "of": 6, "errors": []})
        saved = self.kept.all()
        self.kept.path.unlink()
        self.saved.clear()
        self.read.clear()
        self.progress.clear()
        second = threading.Event()

        def overlap(path, at):
            if at == 0:
                self.assertTrue(second.wait(5))
                self.assertEqual(self.read, ["a"])
            elif at == 1:
                second.set()

        self.assertEqual(self.align(2, before=overlap), expected)
        self.assertEqual(self.kept.all(), saved)
        self.assertEqual(self.saved, [row[0] for row in self.todo])
        self.assertEqual(self.read, list("abcde"))
        self.assertEqual(self.progress, [(n, 6) for n in range(1, 7)])

    def test_stopping_after_one_save_leaves_the_rest_for_next_time(self):
        self.todo = passes(*"abcdef")
        got = self.align(50, stop=lambda: bool(self.progress))
        self.assertEqual(got, {"made": 1, "of": 6, "errors": [], "gave_way": True})
        self.assertEqual(self.read, list("abcd"))
        self.assertEqual(self.saved, [self.todo[0][0]])
        self.todo = self.todo[1:]
        self.assertEqual(self.align(2)["made"], 5)
        self.assertEqual(len(self.kept.all()), 6)

    def test_stop_during_first_scan_prevents_another_read(self):
        self.todo = passes(*"abc")
        self.assertTrue(self.align(3, stop=lambda: bool(self.read))["gave_way"])
        self.assertEqual(self.read, ["a"])
        self.assertEqual(self.progress, [])
        self.assertFalse(self.kept.all())

    def test_errors_keep_their_source_and_hidden_clips_are_skipped(self):
        self.todo = passes("bad", "missing", "missing", "hidden", "ok")

        def fail(path, at):
            if path == "bad":
                raise CollatorError("Cannot align")

        got = self.align(3, before=fail)
        self.assertEqual(got["errors"], [{"source_id": "bad", "reason": "Cannot align"},
                                         {"source_id": "missing", "reason": "Missing clip"},
                                         {"source_id": "missing", "reason": "Missing clip"}])
        self.assertEqual(self.read, ["bad", "missing", "ok"])
        self.assertEqual(self.saved, [("ok", 4, 4)])
        self.assertEqual(self.progress[-1], (5, 5))
