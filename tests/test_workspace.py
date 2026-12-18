import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ROOT
from collator import fsutil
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
