import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ROOT
from collator import fsutil, sources, store
from collator import workspace as W

from _helpers import PROFILES, TempCache


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_init_under_each_profile(self):
        for name in PROFILES:
            with self.subTest(profile=name):
                root = self.base / name
                ws = W.init(root, name, "Made-up matter")
                for d in W.DIRS:
                    self.assertTrue((root / d).is_dir(), d)
                config = json.loads((root / "workspace.json").read_text())
                self.assertEqual(config["profile"], name)
                self.assertEqual(config["format"], W.FORMAT)
                self.assertEqual((root / "questions.csv").read_text().splitlines()[0], "question,answer_record,note")
                self.assertTrue((root / "records" / "log.jsonl").exists())
                again = W.open_workspace(root)
                self.assertEqual(again.id, ws.id)
                self.assertFalse(W._inside(ws.index_path, ws.root), "the index lives outside the workspace")

    def test_refuses_inside_the_repository(self):
        with self.assertRaises(W.WorkspaceError):
            W.init(ROOT / "workspaces" / "x", "basic")
        self.assertFalse((ROOT / "workspaces" / "x").exists())

    def test_refuses_a_folder_that_is_not_empty(self):
        root = self.base / "busy"
        root.mkdir()
        (root / "notes.txt").write_text("already here")
        with self.assertRaises(W.WorkspaceError):
            W.init(root, "basic")

    def test_refuses_twice(self):
        W.init(self.base / "once", "basic")
        with self.assertRaises(W.WorkspaceError):
            W.init(self.base / "once", "basic")

    def test_found_from_inside(self):
        root = self.base / "found"
        W.init(root, "basic")
        self.assertEqual(W.find_workspace(root / "sources"), root.resolve())
        self.assertIsNone(W.find_workspace(self.base))

    def test_one_writer_at_a_time(self):
        ws = W.init(self.base / "locked", "basic")
        with ws.writing():
            with self.assertRaises(W.WorkspaceError):
                with ws.writing():
                    pass

    def test_open_workspace_rejects_invalid_workspace_id(self):
        ws = W.init(self.base / "id-check", "basic")
        cfg_path = ws.root / "workspace.json"
        original = json.loads(cfg_path.read_text(encoding="utf-8"))

        bad_ids = [
            "../escape", "../../tmp/evil", "/tmp/abs", "a/b", "a\\b", ".", "..",
            "", "has space", "dot.name", "null\x00byte", "-leading-dash",
            "x" * 129, None, 123, ["list"], {"dict": 1},
        ]
        for bad in bad_ids:
            with self.subTest(bad_id=bad):
                cfg = dict(original, id=bad)
                cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
                with self.assertRaises(W.WorkspaceError):
                    W.open_workspace(ws.root)

        # Direct config mutation on an already-opened Workspace also fails safely.
        ws.config["id"] = "../escape"
        with self.assertRaises(W.WorkspaceError):
            _ = ws.id
        with self.assertRaises(W.WorkspaceError):
            _ = ws.cache_dir

        # Valid plain identifiers (UUID hex, hyphenated UUID, alphanumeric/underscore) succeed.
        for good in (original["id"], "ws_demo-01", "12345678-1234-5678-90ab-cdef12345678"):
            with self.subTest(good_id=good):
                cfg_path.write_text(json.dumps(dict(original, id=good)), encoding="utf-8")
                reopened = W.open_workspace(ws.root)
                self.assertEqual(reopened.id, good)
                self.assertTrue(W._inside(reopened.cache_dir, W.cache_root() / "workspaces"))

        # Malformed or non-dict workspace.json fails with WorkspaceError.
        for raw in ("null", "[]", "{bad json", json.dumps({"format": W.FORMAT, "id": "ok1"})):
            with self.subTest(raw=raw):
                cfg_path.write_text(raw, encoding="utf-8")
                with self.assertRaises(W.WorkspaceError):
                    W.open_workspace(ws.root)

    def test_a_turn_let_go_is_free_while_another_program_starts(self):
        """A process that is just starting has every file its parent had open, a held lock's among them, until it runs its
        own program. A thread can start one at any moment."""
        ws = W.init(self.base / "ws", "research-archive")
        for turn in (ws.writing, ws.reading, lambda: ws.alone("job")):
            here, there = os.pipe()
            with turn():
                child = os.fork()
                if not child:
                    os.close(there)
                    os.read(here, 1)
                    os._exit(0)
            try:
                with ws.writing(), ws.alone("job"):
                    pass
            finally:
                os.close(there)
                os.close(here)
                os.waitpid(child, 0)

    def test_reading_creates_missing_lock_and_coordinates_with_writing(self):
        ws = W.init(self.base / "read-lock", "basic")
        lock_file = ws.root / ".lock"
        self.assertFalse(lock_file.exists())

        # reading() succeeds on a fresh workspace with no .lock yet and allows shared readers.
        with ws.reading():
            self.assertTrue(lock_file.exists())
            with ws.reading():
                with self.assertRaises(W.WorkspaceError):
                    with ws.writing():
                        pass

        # writing() blocks reading().
        with ws.writing():
            with self.assertRaises(W.WorkspaceError):
                with ws.reading():
                    pass

        # Deleting .lock and re-entering reading() recovers cleanly.
        lock_file.unlink()
        with ws.reading():
            self.assertTrue(lock_file.exists())

        # Symlinked .lock is rejected cleanly.
        lock_file.unlink()
        decoy = self.base / "decoy.txt"
        decoy.write_text("decoy", encoding="utf-8")
        os.symlink(decoy, lock_file)
        with self.assertRaises(W.WorkspaceError):
            with ws.reading():
                pass
        with self.assertRaises(W.WorkspaceError):
            with ws.writing():
                pass

    def turns(self, ws):
        return {"writing": ws.writing, "reading": ws.reading, "alone": lambda: ws.alone("sites")}

    def test_a_lock_is_free_at_once_though_a_program_being_started_still_holds_the_file(self):
        ws, copies, opened = W.init(self.base / "held", "basic"), [], os.open

        def kept(*args, **more):
            fd = opened(*args, **more)
            copies.append(os.dup(fd))  # what a program has between its fork and its exec
            return fd

        try:
            for name, turn in self.turns(ws).items():
                with self.subTest(turn=name):
                    with patch.object(W.os, "open", kept), turn():
                        pass
                    with turn() if name == "alone" else ws.writing():
                        pass
        finally:
            for fd in copies:
                os.close(fd)

    def test_a_lock_taken_again_at_once_is_not_refused_while_threads_start_programs(self):
        ws, stop, refused = W.init(self.base / "raced", "basic"), threading.Event(), []

        def start():
            while not stop.is_set():
                subprocess.run(["/usr/bin/true"])

        starting = [threading.Thread(target=start) for _ in range(4)]
        for thread in starting:
            thread.start()
        try:
            for name, turn in self.turns(ws).items():
                end = time.monotonic() + 5
                for _ in range(300):
                    if time.monotonic() > end:
                        break
                    for each in (turn, turn if name == "alone" else ws.writing):
                        try:
                            with each():
                                time.sleep(0.001)
                        except W.WorkspaceError:
                            refused.append(name)
        finally:
            stop.set()
            for thread in starting:
                thread.join()
        self.assertEqual(refused, [])

    def test_a_cache_folder_that_cannot_be_written_is_said_in_a_sentence(self):
        ws = W.init(self.base / "study", "research-archive")

        def said(*command):
            done = subprocess.run([sys.executable, "-B", "-m", "collator", *command, "-w", str(ws.root)], capture_output=True, text=True, cwd=ROOT)
            return done.returncode, done.stderr

        def refused():
            for command in (("needs", "--json"), ("find", "anything"), ("media", "sites")):
                code, text = said(*command)
                self.assertEqual((code, len(text.splitlines())), (1, 1), text)
                self.assertIn(f"Cannot write in the cache folder {ws.cache_dir}", text)

        def closed(*paths):
            note = self.base / f"note-{paths[0].name}.txt"
            note.write_text(f"Something for {paths[0].name} to read.")
            sources.add_paths(ws, [note])  # so that the store has something to take in
            if paths[0] == ws.cache_dir.parent:
                shutil.rmtree(ws.cache_dir)
            for path in paths:
                path.chmod(0o500 if path.is_dir() else 0o400)
            try:
                refused()
            finally:
                for path in paths:
                    path.chmod(0o700 if path.is_dir() else 0o600)

        with self.subTest("it cannot be made"):
            closed(ws.cache_dir.parent)
        self.assertEqual(said("needs")[0], 0)
        with self.subTest("nothing in it can be changed"):
            closed(ws.index_path, ws.cache_dir)
        with self.subTest("a file is where it should be"):
            note = self.base / "a-file"
            note.write_text("no folder")
            with patch.dict(os.environ, {"COLLATOR_CACHE_DIR": str(note)}):
                ws = W.open_workspace(ws.root)
                refused()
        away = self.base / "away"
        away.symlink_to(self.base / "no" / "where")
        for link, name in ((away, "it is in a link that leads nowhere"), (away / "below", "a folder above it is in one")):
            with self.subTest(name), patch.dict(os.environ, {"COLLATOR_CACHE_DIR": str(link)}):
                ws = W.open_workspace(ws.root)
                refused()
        (self.base / "kept").mkdir()
        away.unlink()
        away.symlink_to(self.base / "kept")
        with patch.dict(os.environ, {"COLLATOR_CACHE_DIR": str(away)}):
            self.assertIsNone(W.cache_unwritable(W.open_workspace(ws.root)), "a link to a folder is one")

    def test_an_error_of_the_store_that_is_not_the_folders_stays_what_it_is(self):
        ws = W.init(self.base / "study", "research-archive")
        with patch.object(store, "_wal", side_effect=sqlite3.OperationalError("disk I/O error")), self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O"):
            store.connect(ws)

    def test_fsutil_atomic_writes_preserve_mode_and_cleanup_on_failure(self):
        target = self.base / "atomic.bin"
        fsutil.write_bytes_atomic(target, b"first")
        os.chmod(target, 0o640)
        fsutil.write_bytes_atomic(target, b"second")
        self.assertEqual(target.read_bytes(), b"second")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)

        with patch("collator.fsutil.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                fsutil.write_text_atomic(self.base / "failed.txt", "never")
        self.assertEqual(list(self.base.glob(".tmp-*")), [])


if __name__ == "__main__":
    unittest.main()
