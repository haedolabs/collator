"""A complete metadata replacement survives a stop before the journal append."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from collator import index, kernel, records, rules, snapshots, sources, store, workspace
from _helpers import PROFILES, TempCache, fence_for_index


class IntakeRecovery(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.file = self.base / "sample.txt"
        self.file.write_text("Cobalt sample\n", encoding="utf-8")

    def test_reopen_after_pending_was_cached(self):
        read = sources._read_all

        def pause(ws, *args):
            self.assertEqual(sources.list_sources(ws)[0]["coverage"]["status"], "pending")
            with patch.object(store, "note_source", side_effect=KeyboardInterrupt):
                read(ws, *args)

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                with patch.object(sources, "_read_all", side_effect=pause), self.assertRaises(KeyboardInterrupt):
                    sources.add_paths(ws, [self.file])
                reopened = workspace.open_workspace(ws.root)
                with ThreadPoolExecutor(max_workers=4) as pool:
                    for metas in pool.map(sources.list_sources, [reopened] * 4):
                        self.assertEqual(metas[0]["coverage"]["status"], "read")
                retry = sources.add_paths(reopened, [self.file])
                self.assertEqual((len(retry.already), retry.resumed), (1, []))
                self.assertEqual(len(index.search(reopened, "Cobalt")[0]), 1)
                journal = [json.loads(line) for line in store.journal_path(ws).read_bytes().splitlines()]
                self.assertEqual([entry["why"] for entry in journal], ["added", "read"])
                self.assertTrue(journal[-1]["recovered"])
                self.assertFalse(store.sync(reopened))

    def test_interrupted_add_still_resumes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                store.sync(ws)
                with patch.object(store, "note_source", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    sources.add_paths(ws, [self.file])
                self.assertEqual(sources.list_sources(ws)[0]["coverage"]["status"], "pending")
                self.assertEqual(len(sources.add_paths(ws, [self.file]).resumed), 1)
                self.assertEqual(sources.list_sources(ws)[0]["coverage"]["status"], "read")

    def test_interrupted_fence_purges_dependent_record(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                sid = sources.add_paths(ws, [self.file]).added[0]["id"]
                kind, fields = (("event", {"what": "Cobalt sample", "date": "2026-03-03"}) if profile == "court-matter"
                                else ("statement", {"said": "Cobalt sample", "recorded_on": "2026-03-03"}))
                rid = records.create(ws, kind, fields, [("Cobalt sample", sid + "#l1")], why="observation")["id"]
                self.assertTrue(kernel.execute(ws, "record", {"id": rid})["ok"])
                with patch.object(store, "note_source", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    sources.set_fences(ws, sid, add=[fence_for_index(ws.profile)], why="withdrawn")
                self.assertFalse(kernel.execute(ws, "record", {"id": rid})["ok"])
                self.assertFalse(index.search(ws, "Cobalt")[0])
                con = store.connect(ws)
                try:
                    self.assertEqual(con.execute("select fenced, data from rows where id = ?", (rid,)).fetchone(), (1, None))
                finally:
                    con.close()

    def test_bulk_fences_rebuild_once(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                ids = self._samples(ws)
                with patch.object(store, "rebuild", wraps=store.rebuild) as rebuild:
                    sources.set_fences(ws, ids, add=[fence_for_index(ws.profile)], why="withdrawn")
                    self.assertFalse(index.search(ws, "Cobalt")[0])
                    self.assertEqual(rebuild.call_count, 1)
                self.assertEqual(records.verify_log(ws), [])

    def _samples(self, ws, count=5):
        files = [self.base / f"sample-{i}.txt" for i in range(count)]
        for i, sample in enumerate(files):
            sample.write_text(f"Cobalt sample {i}\n", encoding="utf-8")
        ids = [m["id"] for m in sources.add_paths(ws, files).added]
        store.sync(ws)
        return ids

    def test_interrupted_bulk_fences_finish_once_even_after_another_stop(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                ids = self._samples(ws)
                labels = [fence_for_index(ws.profile)]
                with patch.object(store, "note_source", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        sources.set_fences(ws, ids, add=labels, why="withdrawn")
                    with self.assertRaises(KeyboardInterrupt):
                        store.sync(ws)
                reopened = workspace.open_workspace(ws.root)
                self.assertEqual(sources.set_fences(reopened, ids, add=labels, why="retry"), [])
                self.assertFalse(index.search(reopened, "Cobalt")[0])
                self.assertTrue(rules.settings_name(reopened, sources.list_sources(reopened)))
                for sid in ids:
                    meta = sources.load_meta(reopened, sid)
                    self.assertEqual(meta["fences"], labels)
                    self.assertEqual(len(meta["fence_history"]), 1)
                    self.assertEqual(sources.twin_file(ws, meta).parent, ws.fenced_text_dir)
                self.assertEqual([e["why"] for e in records.read_log(ws)], ["withdrawn"] * len(ids))
                self.assertEqual(records.verify_log(ws), [])

    def test_failed_log_write_does_not_apply_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                ids = self._samples(ws)
                with patch.object(os, "write", side_effect=OSError("full")), self.assertRaises(OSError):
                    sources.set_fences(ws, ids, add=[fence_for_index(ws.profile)], why="withdrawn")
                self.assertTrue(all(not m["fences"] for m in sources.list_sources(ws)))
                self.assertEqual(records.read_log(ws), [])
                self.assertFalse(sources._fence_stage(ws).exists())
                self.assertFalse(store._pending_meta(ws).exists())

    def test_recovered_reread_keeps_journal_reason(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                meta = sources.add_paths(ws, [self.file]).added[0]
                with patch.object(store, "note_source", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    sources.reread(ws, [meta])
                store.sync(ws)
                entry = json.loads(store.journal_path(ws).read_bytes().splitlines()[-1])
                self.assertEqual(entry, {"id": meta["id"], "why": "read again", "recovered": True})

    def test_torn_append_keeps_the_recovered_reason(self):
        def stop(ws, sid, why):
            with store.journal_path(ws).open("ab") as journal:
                journal.write(b'{"id":"src-')
            raise KeyboardInterrupt

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                meta = sources.add_paths(ws, [self.file]).added[0]
                with patch.object(store, "note_source", side_effect=stop), self.assertRaises(KeyboardInterrupt):
                    sources.reread(ws, [meta])
                self.assertTrue(store.journal_torn(ws))
                store.recover_source(ws)
                self.assertFalse(store.journal_torn(ws))
                journal = [json.loads(line) for line in store.journal_path(ws).read_bytes().splitlines()]
                self.assertEqual([e["why"] for e in journal], ["added", "read", "read again"])
                self.assertTrue(store.sync(ws))
                self.assertFalse(store.sync(ws))

    def test_assistant_access_changes_before_index_drop(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                sid = sources.add_paths(ws, [self.file]).added[0]["id"]
                with patch.object(index, "drop", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    sources.set_fences(ws, sid, add=[fence_for_index(ws.profile)], why="withdrawn")
                self.assertTrue(rules.settings_name(ws, [sources.load_meta(ws, sid)]))
                self.assertFalse(index.search(ws, "Cobalt")[0])

    def _pending_batch(self, profile, folder):
        ws = workspace.init(self.base / folder / profile, profile)
        ids = self._samples(ws)
        kind, fields = (("event", {"what": "Cobalt sample", "date": "2026-03-03"}) if profile == "court-matter"
                        else ("statement", {"said": "Cobalt sample", "recorded_on": "2026-03-03"}))
        records.create(ws, kind, fields, [("Cobalt sample", ids[0] + "#l1")], why="observation")
        with patch.object(sources, "_apply_fence", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            sources.set_fences(ws, ids[:2], add=[fence_for_index(ws.profile)], why="withdrawn")
        return ws, ids

    def test_unrelated_later_change_survives_fence_recovery(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self._pending_batch(profile, "later")
                with patch.object(store, "recover_source"):  # an older writer does not see the pending marker
                    records._append(ws, {"op": "source_version", "record": ids[3], "supersedes": ids[2],
                                         "name": "sample.txt", "why": "revision", "by": "tester", "at": workspace.now_utc()})
                self.assertEqual(records.verify_log(ws), [])
                logged = ws.records_log.read_bytes()
                for sid in ids[:2]:
                    self.assertEqual(sources.load_meta(ws, sid)["fences"], [fence_for_index(ws.profile)])
                self.assertTrue(all(not sources.load_meta(ws, sid)["fences"] for sid in ids[2:]))
                self.assertEqual(ws.records_log.read_bytes(), logged)
                self.assertFalse(store._pending_meta(ws).exists())
                self.assertTrue(store.sync(ws))

    def test_ambiguous_or_damaged_pending_fence_never_applies_part_of_the_batch(self):
        for profile in PROFILES:
            for fault in ("conflict", "batch lost", "missing stage", "bad stage", "bad prefix", "bad history",
                          "altered", "invalid marker", "bad bytes", "bad chain"):
                with self.subTest(profile=profile, fault=fault):
                    ws, ids = self._pending_batch(profile, fault)
                    marker = store._pending_meta(ws)
                    raw = ws.records_log.read_bytes()
                    if fault == "conflict":
                        with patch.object(store, "recover_source"):
                            records._append(ws, {"op": "source_fence", "record": ids[0], "fences": [],
                                                 "was": [fence_for_index(ws.profile)], "why": "released",
                                                 "by": "tester", "at": workspace.now_utc()})
                        self.assertEqual(records.verify_log(ws), [])
                    elif fault == "batch lost":
                        ws.records_log.write_bytes(raw[:raw.index(b"\n") + 1])
                    elif fault in ("missing stage", "bad stage"):
                        ws.records_log.write_bytes(raw[:-1])
                        stage = sources._fence_stage(ws)
                        if fault == "missing stage":
                            stage.unlink()
                        else:
                            stage.write_bytes(stage.read_bytes()[:-1] + b"x")
                    elif fault == "bad prefix":
                        ws.records_log.write_bytes(raw[:-5] + b"X")
                    elif fault == "bad history":
                        ws.records_log.write_bytes(raw[:-1].replace(b"observation", b"fabrication", 1))
                    elif fault == "altered":
                        before, last = raw.rstrip(b"\n").rsplit(b"\n", 1)
                        ws.records_log.write_bytes(before + b"\n" + last.replace(b"withdrawn", b"uncertain") + b"\n")
                        self.assertEqual(records.verify_log(ws), [])
                    elif fault == "bad bytes":
                        ws.records_log.write_bytes(raw[:-2] + b"\xff\n")
                    elif fault == "invalid marker":
                        marker.write_text("fences 0 0 " + "a" * 64, encoding="utf-8")
                    else:
                        ws.records_log.write_bytes(raw + b'{"seq":99,"op":"source_version"}\n')
                    damaged = ws.records_log.read_bytes()
                    with self.assertRaises(workspace.WorkspaceError):
                        sources.load_meta(ws, ids[0])
                    self.assertEqual(ws.records_log.read_bytes(), damaged)
                    self.assertTrue(marker.exists())
                    self.assertTrue(all(not sources._read_meta(ws, sid)["fences"] for sid in ids))

    def test_marker_without_length_requires_the_whole_suffix_to_match(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self._pending_batch(profile, "earlier")
                marker = store._pending_meta(ws)
                kind, offset, length, digest = marker.read_text(encoding="utf-8").split()
                marker.write_text(f"{kind} {offset} {digest}", encoding="utf-8")
                self.assertEqual(sources.load_meta(ws, ids[0])["fences"], [fence_for_index(ws.profile)])

    def test_verified_partial_decision_is_completed_after_an_earlier_record(self):
        for profile in PROFILES:
            for cut in ("last byte", "line boundary"):
                with self.subTest(profile=profile, cut=cut):
                    ws, ids = self._pending_batch(profile, cut)
                    complete = ws.records_log.read_bytes()
                    end = len(complete) - 1 if cut == "last byte" else complete.rindex(b"\n", 0, -1) + 1
                    ws.records_log.write_bytes(complete[:end])
                    store.recover_source(ws)
                    self.assertEqual(ws.records_log.read_bytes(), complete)
                    self.assertEqual(records.verify_log(ws), [])
                    self.assertFalse(sources._fence_stage(ws).exists())
                    self.assertTrue(all(sources.load_meta(ws, sid)["fences"] for sid in ids[:2]))

    @unittest.skipUnless(hasattr(signal, "SIGKILL"), "requires process signals")
    def test_killed_during_batch_and_again_during_recovery(self):
        child = r'''
import os
import signal
import sys
from collator import sources, store, workspace

ws = workspace.open_workspace(sys.argv[1])
write = os.write

def stop(fd, data):
    if ws.records_log.exists() and os.path.samestat(os.fstat(fd), ws.records_log.stat()):
        end = data.index(b"\n") + 21 if sys.argv[2] == "start" else 9
        write(fd, data[:end])
        os.kill(os.getpid(), signal.SIGKILL)
    return write(fd, data)

os.write = stop
if sys.argv[2] == "start":
    sources.set_fences(ws, sys.argv[4:], add=[sys.argv[3]], why="withdrawn")
else:
    store.recover_source(ws)
'''
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                ids = self._samples(ws)
                label = fence_for_index(ws.profile)
                stage = sources._fence_stage(ws)
                marker = store._pending_meta(ws)
                for step, extra in (("start", 20), ("retry", 29)):
                    run = subprocess.run([sys.executable, "-c", child, str(ws.root), step, label, *ids],
                                         cwd=Path(__file__).resolve().parents[1], timeout=15)
                    self.assertEqual(run.returncode, -signal.SIGKILL)
                    staged = stage.read_bytes()
                    self.assertEqual(ws.records_log.read_bytes(), staged[:staged.index(b"\n") + 1 + extra])
                    self.assertNotIn(b"withdrawn", marker.read_bytes())
                    self.assertNotIn(stage.relative_to(ws.root), snapshots.files_of(ws))
                    self.assertTrue(all(not sources._read_meta(ws, sid)["fences"] for sid in ids))
                store.recover_source(ws)
                self.assertEqual(ws.records_log.read_bytes(), staged)
                self.assertEqual(records.verify_log(ws), [])
                self.assertFalse(stage.exists())
                self.assertFalse(marker.exists())
                self.assertEqual(sources.set_fences(ws, ids, add=[label], why="retry"), [])
                for sid in ids:
                    meta = sources.load_meta(ws, sid)
                    self.assertEqual(meta["fences"], [label])
                    self.assertEqual(len(meta["fence_history"]), 1)

    def _older_writer_after_stop(self, profile, staged, case):
        ws = workspace.init(self.base / profile / f"{case}-{staged}", profile)
        ids = self._samples(ws, count=7)
        label = fence_for_index(ws.profile)
        version = {"op": "source_version", "record": ids[3], "supersedes": ids[2],
                   "name": "sample.txt", "why": "revision", "by": "tester", "at": workspace.now_utc()}
        records._append(ws, version)
        before = ws.records_log.read_bytes()
        write = sources.write_bytes_atomic

        def stop(path, data):
            self.assertEqual(path, sources._fence_stage(ws))
            if staged:
                write(path, data)
            raise KeyboardInterrupt

        with patch.object(sources, "write_bytes_atomic", side_effect=stop), self.assertRaises(KeyboardInterrupt):
            sources.set_fences(ws, ids[:2], add=[label], why="withdrawn")
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.assertTrue(store._pending_meta(ws).read_text(encoding="utf-8").endswith(" writing"))
        self.assertEqual(sources._fence_stage(ws).exists(), staged)
        with patch.object(store, "recover_source"):  # the older writer does not know about the marker
            records._append(ws, dict(version, record=ids[4], supersedes=ids[3]))
            if case == "conflict":
                records._append(ws, {"op": "source_fence", "record": ids[0], "was": [], "fences": [label],
                                     "why": "later restriction", "by": "tester", "at": workspace.now_utc()})
            if case != "one":
                records._append_batch(ws, [dict(version, record=ids[i], supersedes=ids[i - 1]) for i in (5, 6)])
        self.assertEqual(records.verify_log(ws), [])
        if case == "inside batch":
            marker = store._pending_meta(ws)
            parts = marker.read_text(encoding="utf-8").split()
            parts[1] = str(ws.records_log.read_bytes().rindex(b"\n", 0, -1) + 1)
            marker.write_text(" ".join(parts), encoding="utf-8")
        if case == "torn":
            with ws.records_log.open("ab") as log:
                log.write(b'{"op":"source_version"')
        return ws, ids

    def test_older_writer_can_append_after_a_fence_stops_before_its_first_byte(self):
        for profile in PROFILES:
            for staged in (False, True):
                for case in ("one", "several"):
                    with self.subTest(profile=profile, staged=staged, case=case):
                        ws, ids = self._older_writer_after_stop(profile, staged, case)
                        log = ws.records_log.read_bytes()
                        metas = [sources._read_meta(ws, sid) for sid in ids]
                        self.assertEqual([sources.load_meta(ws, sid) for sid in ids], metas)
                        self.assertEqual(ws.records_log.read_bytes(), log)
                        self.assertFalse(store._pending_meta(ws).exists())
                        self.assertFalse(sources._fence_stage(ws).exists())
                        changed = sources.set_fences(ws, ids[:2], add=[fence_for_index(ws.profile)], why="retry")
                        self.assertEqual({m["id"] for m in changed}, set(ids[:2]))
                        self.assertTrue(ws.records_log.read_bytes().startswith(log))
                        self.assertEqual(records.verify_log(ws), [])
                        self.assertEqual([e["why"] for e in records.read_log(ws) if e["op"] == "source_fence"],
                                         ["retry", "retry"])

    def test_conflicting_or_torn_older_append_keeps_the_unstarted_fence_pending(self):
        for profile in PROFILES:
            for staged in (False, True):
                for case in ("conflict", "torn", "inside batch"):
                    with self.subTest(profile=profile, staged=staged, case=case):
                        ws, ids = self._older_writer_after_stop(profile, staged, case)
                        paths = [ws.records_log, store._pending_meta(ws), *(ws.sources_dir / sid / "meta.json" for sid in ids)]
                        if staged:
                            paths.append(sources._fence_stage(ws))
                        before = [path.read_bytes() for path in paths]
                        with self.assertRaises(workspace.WorkspaceError):
                            sources.load_meta(ws, ids[0])
                        self.assertEqual([path.read_bytes() for path in paths], before)
