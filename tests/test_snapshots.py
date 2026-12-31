"""Snapshots of a workspace for hosting: what is sent, what is checked on the way back, and what the restored copy
answers. Invented files only; the store is a folder, and nothing reaches a network."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import hosted, snapshots as SN, sources, store
from collator import viewers as VW
from collator import workspace as W

from _helpers import PROFILES, TempCache
from test_kernel import AI_FENCE, CANARY, Fixture

ANN = "ann@example.test"


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


class Case(unittest.TestCase):
    def setUp(self):
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.tmp = tempfile.mkdtemp(prefix="ee-snap-")
        self.addCleanup(self.clear)
        self.base = Path(self.tmp)
        self.store = SN.FolderStore(self.base / "store")

    def clear(self):
        for folder, dirs, _ in os.walk(self.tmp):
            for d in dirs:
                os.chmod(Path(folder) / d, 0o700)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def fixture(self, profile="court-matter", name="a"):
        d = self.base / f"{name}-{profile}"
        d.mkdir()
        fx = Fixture(d, profile)
        VW.invite(fx.ws, ANN, "counsel")
        for extra in ("drafts", "receipts", "asks", "exports"):
            (fx.ws.root / extra).mkdir(exist_ok=True)
            (fx.ws.root / extra / f"{CANARY}.txt").write_text(f"{CANARY} stays home\n", encoding="utf-8")
        (fx.ws.root / "private-terms.txt").write_text(f"{CANARY}\n", encoding="utf-8")
        return fx

    def restored(self, fx, name="back"):
        into = self.base / name
        SN.restore(self.store, fx.ws.id, into)
        return W.open_workspace(into)


class PushRestoreTests(Case):
    def test_push_repairs_a_torn_journal_without_a_marker(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                journal = store.journal_path(fx.ws)
                good = journal.read_bytes()
                with journal.open("ab") as stream:
                    stream.write(b'{"id":')
                SN.push(fx.ws, self.store)
                back = self.restored(fx, f"back-{profile}")
                self.assertEqual(store.journal_path(back).read_bytes(), good)
                self.assertTrue(hosted.execute(back, ANN, "record", {"id": fx.record})["ok"])

    def test_push_finishes_interrupted_changes_before_the_copy_becomes_read_only(self):
        for profile in PROFILES:
            for fence in (False, True):
                with self.subTest(profile=profile, fence=fence):
                    fx = self.fixture(profile, f"case-{fence}")
                    if fence:
                        with patch.object(sources, "_apply_fence", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                            sources.set_fences(fx.ws, fx.order, add=[AI_FENCE[profile]], why="private")
                    else:
                        meta = sources.load_meta(fx.ws, fx.order)
                        with patch.object(store, "note_source", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                            sources.write_meta(fx.ws, meta, "read again")
                        with store.journal_path(fx.ws).open("ab") as stream:
                            stream.write(b'{"id":')
                    self.assertTrue((fx.ws.root / SN.PENDING).exists())
                    SN.push(fx.ws, self.store)
                    back = self.restored(fx, f"back-{profile}-{fence}")
                    self.assertFalse((fx.ws.root / SN.PENDING).exists())
                    self.assertFalse((back.root / SN.PENDING).exists())
                    if not fence:
                        last = json.loads(store.journal_path(back).read_bytes().splitlines()[-1])
                        self.assertEqual(last["why"], "read again")
                    before = tree(back.root)
                    result = hosted.execute(back, ANN, "record", {"id": fx.record})
                    self.assertEqual(result["ok"], not fence)
                    self.assertEqual(tree(back.root), before)

    def test_a_restored_workspace_is_the_same_files_and_answers_the_same(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                VW.set_open(fx.ws, ANN, [AI_FENCE[profile]], True, "why")
                done = SN.push(fx.ws, self.store)
                back = self.restored(fx, f"back-{profile}")
                mine, theirs = tree(fx.ws.root), tree(back.root)
                self.assertEqual(set(theirs), {p.as_posix() for p in SN.files_of(fx.ws)})
                self.assertEqual(theirs, {k: mine[k] for k in theirs})
                self.assertEqual(done["files"], len(theirs))
                self.assertFalse([k for k in theirs if k.split("/")[0] in ("drafts", "receipts", "asks", "exports", ".claude")
                                  or k in ("private-terms.txt", "AGENTS.md", "CLAUDE.md", ".lock")])
                self.assertTrue(all((back.root / k).stat().st_mode & 0o777 == 0o400 for k in theirs))
                shutil.rmtree(back.cache_dir, ignore_errors=True)  # the host builds its own store from the files
                for op, args in (("find", {"query": "hearing"}), ("show", {"locator": fx.order}), ("show", {"locator": fx.kid}),
                                 ("record", {"id": fx.record}), ("record", {"id": fx.hidden_record}), ("status", {}),
                                 ("show", {"locator": fx.restricted}), ("trace", {"item": fx.record})):
                    self.assertEqual(hosted.execute(back, ANN, op, args), hosted.execute(fx.ws, ANN, op, args), op)
                self.assertEqual(tree(back.root), theirs)

    def test_only_what_is_new_is_sent(self):
        fx = self.fixture()
        first = SN.push(fx.ws, self.store)
        held = {p.as_posix() for p in SN.files_of(fx.ws)}
        self.assertEqual(first["sent"], len({v for k, v in tree(fx.ws.root).items() if k in held}))
        again = SN.push(fx.ws, self.store)
        self.assertEqual((again["sent"], again["sent_bytes"], again["files"]), (0, 0, first["files"]))
        VW.invite(fx.ws, "bob@example.test", "co-author")
        third = SN.push(fx.ws, self.store)
        self.assertEqual(third["sent"], 1)
        self.assertIn("bob@example.test", VW.listed(self.restored(fx)))
        self.assertEqual(len(SN.snapshots(self.store, fx.ws.id)), len({first["snapshot"], again["snapshot"], third["snapshot"]}))

    def test_an_earlier_snapshot_can_be_made_again(self):
        fx = self.fixture()
        first = SN.push(fx.ws, self.store)
        VW.invite(fx.ws, "bob@example.test", "co-author")
        SN.push(fx.ws, self.store)
        SN.restore(self.store, fx.ws.id, self.base / "old", first["snapshot"])
        self.assertNotIn("bob@example.test", VW.listed(W.open_workspace(self.base / "old")))

    def test_a_push_that_stops_partway_leaves_the_last_snapshot_current(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        before = (self.store.root / "workspaces" / fx.ws.id / "current.json").read_bytes()
        VW.invite(fx.ws, "bob@example.test", "co-author")
        real = self.store.put_file

        def failing(name, path, sha):
            raise OSError("the line dropped")

        self.store.put_file = failing
        with self.assertRaises(OSError):
            SN.push(fx.ws, self.store)
        self.store.put_file = real
        self.assertEqual((self.store.root / "workspaces" / fx.ws.id / "current.json").read_bytes(), before)
        self.assertNotIn("bob@example.test", VW.listed(self.restored(fx)))

    def test_a_file_that_changes_while_it_is_sent_stops_the_push(self):
        fx = self.fixture()
        real = self.store.has

        def has(name, *more):
            if name.startswith("objects/") and not getattr(self, "changed", False):
                self.changed = True
                with open(fx.ws.root / "viewers.jsonl", "a", encoding="utf-8") as f:
                    f.write("\n")
            return real(name, *more)

        self.store.has = has
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)
        self.assertFalse(self.store.has(f"workspaces/{fx.ws.id}/current.json"))

    def test_only_the_person_pushes_or_removes(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        os.environ["COLLATOR_ASSISTANT"] = "1"
        self.addCleanup(os.environ.pop, "COLLATOR_ASSISTANT", None)
        before = tree(self.store.root)
        for call in (lambda: SN.push(fx.ws, self.store), lambda: SN.remove(self.store, fx.ws.id)):
            with self.assertRaises(SN.SnapshotError):
                call()
        self.assertEqual(tree(self.store.root), before)

    def test_a_link_in_the_workspace_stops_the_push(self):
        fx = self.fixture()
        secret = self.base / "outside.txt"
        secret.write_text("not the workspace's\n", encoding="utf-8")
        for place in ("text/link.txt", f"sources/{fx.order}/link.txt", "sources/linked-folder"):
            link = fx.ws.root / place
            os.symlink(secret if "folder" not in place else self.base, link)
            with self.assertRaises(SN.SnapshotError):
                SN.push(fx.ws, self.store)
            link.unlink()
        self.assertEqual(self.store.names(""), [])

    def test_a_profile_kept_in_a_file_of_its_own_is_refused(self):
        fx = self.fixture()
        fx.ws.config["profile"] = str(self.base / "mine.json")
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)


class TamperTests(Case):
    def pushed(self):
        fx = self.fixture()
        done = SN.push(fx.ws, self.store)
        return fx, done

    def refused(self, fx, name="t"):
        into = self.base / name
        with self.assertRaises(SN.SnapshotError):
            SN.restore(self.store, fx.ws.id, into)
        self.assertFalse(into.exists())
        self.assertEqual([p.name for p in self.base.iterdir() if ".partial-" in p.name], [])

    def test_a_changed_file_in_the_store_is_refused(self):
        fx, done = self.pushed()
        sha = hashlib.sha256((fx.ws.root / "records" / "log.jsonl").read_bytes()).hexdigest()
        obj = self.store.root / "objects" / sha[:2] / sha
        obj.write_bytes(obj.read_bytes() + b" ")
        self.refused(fx)
        obj.unlink()
        self.refused(fx, "u")

    def test_a_changed_manifest_or_pointer_is_refused(self):
        fx, done = self.pushed()
        manifest = self.store.root / done["snapshot"]
        good = manifest.read_bytes()
        m = json.loads(good)
        m["files"].append({"path": "text/extra.txt", "sha256": m["files"][0]["sha256"], "size": m["files"][0]["size"]})
        manifest.write_bytes(json.dumps(m).encode())
        self.refused(fx)
        manifest.write_bytes(good)
        pointer = self.store.root / "workspaces" / fx.ws.id / "current.json"
        for bad in (b"{}", b"not json", json.dumps({"format": SN.FORMAT, "manifest": done["snapshot"], "sha256": "0" * 64}).encode(),
                    json.dumps({"format": SN.FORMAT, "manifest": "../../etc/passwd", "sha256": done["sha256"]}).encode(),
                    json.dumps({"format": SN.FORMAT, "manifest": done["snapshot"].replace(fx.ws.id, "other"), "sha256": done["sha256"]}).encode()):
            pointer.write_bytes(bad)
            self.refused(fx)

    def test_a_manifest_cannot_place_a_file_outside_the_workspace(self):
        fx, done = self.pushed()
        good = json.loads((self.store.root / done["snapshot"]).read_bytes())
        one = good["files"][0]
        for path in ("../escape.txt", "/etc/escape", "text/../../escape.txt", "sources/./x", "AGENTS.md", ".claude/settings.json",
                     "drafts/x", "text", "text//x", "text/a\\b", "sources/\x00", "viewers.jsonl/x", "TEXT/x",
                     "sources/.pending-meta", "sources/.PENDING-META", "sources/.pending-meta/x"):
            m = dict(good, files=good["files"] + [{"path": path, "sha256": one["sha256"], "size": one["size"]}])
            body = json.dumps(m, sort_keys=True, separators=(",", ":")).encode()
            digest = hashlib.sha256(body).hexdigest()
            name = f"workspaces/{fx.ws.id}/snapshots/{m['made']}-{digest[:12]}.json"
            self.store.put_bytes(name, body)
            self.store.put_bytes(f"workspaces/{fx.ws.id}/current.json", json.dumps({"format": SN.FORMAT, "manifest": name, "sha256": digest}).encode())
            self.refused(fx)
            self.assertFalse((self.base / "escape.txt").exists(), path)

    def test_a_folder_that_is_there_is_never_written_over(self):
        fx, done = self.pushed()
        (self.base / "there").mkdir()
        (self.base / "there" / "mine.txt").write_text("keep\n", encoding="utf-8")
        with self.assertRaises(SN.SnapshotError):
            SN.restore(self.store, fx.ws.id, self.base / "there")
        self.assertEqual((self.base / "there" / "mine.txt").read_text(encoding="utf-8"), "keep\n")

    def test_the_store_keeps_only_plain_names(self):
        for name in ("../x", "/abs", "a//b", "a/./b", "a/../b", "", "a\\b"):
            with self.assertRaises(SN.SnapshotError):
                self.store.put_bytes(name, b"x")


class RemoveTests(Case):
    def test_removing_takes_out_what_no_other_snapshot_names(self):
        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        SN.push(b.ws, self.store)
        shared = {v for v in tree(a.ws.root).values()} & {v for v in tree(b.ws.root).values()}
        done = SN.remove(self.store, a.ws.id)
        self.assertGreater(done["files"], 0)
        self.assertEqual([n for n in self.store.names("workspaces") if a.ws.id in n], [])
        with self.assertRaises(SN.SnapshotError):
            SN.restore(self.store, a.ws.id, self.base / "gone")
        back = self.restored(b, "b-back")  # every file the other workspace names is still there
        self.assertTrue(shared is not None and back.id == b.ws.id)
        SN.remove(self.store, b.ws.id)
        self.assertEqual(self.store.names(""), [])

    def test_earlier_snapshots_go_and_the_current_one_stays(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        VW.invite(fx.ws, "bob@example.test", "co-author")
        SN.push(fx.ws, self.store)
        done = SN.remove(self.store, fx.ws.id, keep_current=True)
        self.assertEqual((done["snapshots"], done["files"]), (1, 1))
        self.assertEqual(len(SN.snapshots(self.store, fx.ws.id)), 1)
        self.assertIn("bob@example.test", VW.listed(self.restored(fx)))

    def test_a_manifest_that_cannot_be_read_stops_a_removal_before_anything_goes(self):
        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        done = SN.push(b.ws, self.store)
        (self.store.root / done["snapshot"]).write_bytes(b"spoiled")
        before = tree(self.store.root)
        with self.assertRaises(SN.SnapshotError):
            SN.remove(self.store, a.ws.id)
        self.assertEqual(tree(self.store.root), before)


class ReviewTests(Case):
    """Each case failed before its fix."""

    def test_a_linked_folder_above_a_file_stops_the_push(self):
        fx = self.fixture()
        elsewhere = self.base / "elsewhere"
        shutil.move(str(fx.ws.root / "records"), str(elsewhere))
        os.symlink(elsewhere, fx.ws.root / "records")
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)

    def test_a_folder_that_cannot_be_read_stops_the_push(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        fx = self.fixture()
        closed = fx.ws.sources_dir / fx.order
        os.chmod(closed, 0)
        self.addCleanup(os.chmod, closed, 0o700)
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)
        self.assertFalse(self.store.has(f"workspaces/{fx.ws.id}/current.json"))

    def test_a_file_changed_just_before_it_is_copied_is_not_kept_under_the_old_fingerprint(self):
        fx = self.fixture()
        real, target, state = self.store.put_file, fx.ws.root / "viewers.jsonl", {"done": False}

        def put(name, path, sha):
            if not state["done"] and Path(path) == target:  # after it was fingerprinted, before it is copied
                state["done"] = True
                with open(target, "a", encoding="utf-8") as f:
                    f.write("\n")
            return real(name, path, sha)

        self.store.put_file = put
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)
        self.assertTrue(state["done"])
        for name in self.store.names("objects"):
            self.assertEqual(hashlib.sha256((self.store.root / name).read_bytes()).hexdigest(), name.rsplit("/", 1)[1])
        self.assertFalse(self.store.has(f"workspaces/{fx.ws.id}/current.json"))
        self.store.put_file = real
        SN.push(fx.ws, self.store)
        self.restored(fx)

    def test_one_change_to_a_store_at_a_time(self):
        import threading

        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        real, entered, release, errors = self.store.put_bytes, threading.Event(), threading.Event(), []

        def slow(name, data):
            if name.endswith(".json") and "snapshots" in name and b.ws.id in name:
                entered.set()
                release.wait(5)
            return real(name, data)

        self.store.put_bytes = slow

        def push_b():
            try:
                SN.push(b.ws, self.store)
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        t = threading.Thread(target=push_b)
        t.start()
        self.assertTrue(entered.wait(5))
        other = SN.FolderStore(self.store.root)
        removed = []
        r = threading.Thread(target=lambda: removed.append(SN.remove(other, a.ws.id)))
        r.start()
        r.join(0.5)
        waiting = r.is_alive()
        release.set()
        t.join()
        r.join()
        self.assertTrue(waiting)
        self.assertEqual(errors, [])
        self.store.put_bytes = real
        self.restored(b, "b-back")

    def test_remove_takes_no_id(self):
        import contextlib
        import io

        from collator.cli import main

        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        SN.push(b.ws, self.store)
        before = tree(self.store.root)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(["host", "remove", "--from", str(self.store.root), "--id", b.ws.id, "-w", str(a.ws.root)])
            except SystemExit as e:
                code = e.code
        self.assertNotEqual(code, 0)
        self.assertEqual(tree(self.store.root), before)

    def test_a_link_inside_the_store_is_refused(self):
        fx = self.fixture()
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "current.json").write_text("mine\n", encoding="utf-8")
        (self.store.root / "workspaces").mkdir(parents=True)
        os.symlink(outside, self.store.root / "workspaces" / fx.ws.id)
        for call in (lambda: SN.remove(self.store, fx.ws.id), lambda: SN.push(fx.ws, self.store),
                     lambda: SN.restore(self.store, fx.ws.id, self.base / "x")):
            with self.assertRaises(SN.SnapshotError):
                call()
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["current.json"])
        self.assertEqual((outside / "current.json").read_text(encoding="utf-8"), "mine\n")

    def test_a_store_folder_that_cannot_be_read_stops_a_removal(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        SN.push(b.ws, self.store)
        closed = self.store.root / "workspaces" / b.ws.id / "snapshots"
        os.chmod(closed, 0)
        try:
            with self.assertRaises(SN.SnapshotError):
                SN.remove(self.store, a.ws.id)
        finally:
            os.chmod(closed, 0o700)
        self.restored(b, "b-back")

    def test_a_stored_file_cut_short_is_sent_again(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        sha = hashlib.sha256((fx.ws.root / "records" / "log.jsonl").read_bytes()).hexdigest()
        obj = self.store.root / "objects" / sha[:2] / sha
        obj.write_bytes(obj.read_bytes()[:10])
        self.assertEqual(SN.push(fx.ws, self.store)["sent"], 1)
        self.restored(fx)

    def test_a_removal_that_stops_partway_can_be_finished(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        real, calls = self.store.delete, []

        def failing(name):
            calls.append(name)
            if name.startswith("objects/") and sum(c.startswith("objects/") for c in calls) == 2:
                raise OSError("the line dropped")
            return real(name)

        self.store.delete = failing
        with self.assertRaises(OSError):
            SN.remove(self.store, fx.ws.id)
        self.store.delete = real
        SN.remove(self.store, fx.ws.id)
        self.assertEqual(self.store.names(""), [])

    def test_a_name_a_snapshot_cannot_restore_stops_the_push(self):
        fx = self.fixture()
        (fx.ws.root / "text" / "a\\b.txt").write_text("x\n", encoding="utf-8")
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)
        self.assertFalse(self.store.has(f"workspaces/{fx.ws.id}/current.json"))

    def test_a_link_where_the_workspace_would_be_made_is_refused(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        os.symlink(self.base / "not-there", self.base / "back")
        with self.assertRaises(SN.SnapshotError):
            SN.restore(self.store, fx.ws.id, self.base / "back")
        self.assertFalse((self.base / "not-there").exists())


class SecondRoundTests(Case):
    """Each case failed before its fix."""

    def test_a_stored_file_damaged_at_the_same_size_is_found_and_sent_again_on_a_checked_push(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        sha = hashlib.sha256((fx.ws.root / "records" / "log.jsonl").read_bytes()).hexdigest()
        obj = self.store.root / "objects" / sha[:2] / sha
        data = bytearray(obj.read_bytes())
        data[0] ^= 1
        obj.write_bytes(bytes(data))
        done = SN.push(fx.ws, self.store, verify=True)
        self.assertEqual(done["sent"], 1)
        self.restored(fx)

    def test_a_path_through_a_link_and_back_names_the_folder_the_system_would(self):
        fx = self.fixture()
        (self.base / "target" / "child").mkdir(parents=True)
        os.symlink(self.base / "target" / "child", self.base / "link")
        via = self.base / "link" / ".." / "store"  # the system reads this as target/store
        self.assertEqual(SN.FolderStore(via).root, (self.base / "target" / "store").resolve())
        SN.push(fx.ws, self.store)
        SN.restore(self.store, fx.ws.id, self.base / "link" / ".." / "back")
        self.assertTrue((self.base / "target" / "back" / "workspace.json").is_file())
        self.assertFalse((self.base / "back").exists())

    def test_an_empty_id_is_still_an_id(self):
        import contextlib
        import io

        from collator.cli import main

        fx = self.fixture()
        SN.push(fx.ws, self.store)
        before = tree(self.store.root)
        for extra in (["--id", ""], ["--into", ""], ["--snapshot", ""]):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = main(["host", "remove", "--from", str(self.store.root), *extra, "-w", str(fx.ws.root)])
                except SystemExit as e:
                    code = e.code
            self.assertNotEqual(code, 0, extra)
        self.assertEqual(tree(self.store.root), before)

    def test_a_records_folder_that_cannot_be_read_stops_the_push(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        fx = self.fixture()
        closed = fx.ws.root / "records"
        os.chmod(closed, 0)
        self.addCleanup(os.chmod, closed, 0o700)
        with self.assertRaises(SN.SnapshotError):
            SN.push(fx.ws, self.store)
        self.assertFalse(self.store.has(f"workspaces/{fx.ws.id}/current.json"))

    def test_a_pipe_in_the_store_stops_a_removal_at_once(self):
        import threading

        a, b = self.fixture(name="a"), self.fixture("research-archive", name="b")
        SN.push(a.ws, self.store)
        done = SN.push(b.ws, self.store)
        pipe = self.store.root / done["snapshot"]
        pipe.unlink()
        os.mkfifo(pipe)
        result = []

        def go():
            try:
                SN.remove(self.store, a.ws.id)
                result.append("removed")
            except SN.SnapshotError:
                result.append("refused")

        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(5)
        hung = t.is_alive()
        if hung:  # let the blocked open return, so the test can end
            fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
            os.close(fd)
            t.join(5)
        self.assertFalse(hung)
        self.assertEqual(result, ["refused"])


class ReuseTests(Case):
    def counted(self):
        asked, real = [], self.store.get

        def get(name, into):
            asked.append(name)
            return real(name, into)

        self.store.get = get
        return asked

    def changed(self, fx):
        VW.invite(fx.ws, "bob@example.test", "co-author")
        SN.push(fx.ws, self.store)

    def test_only_what_changed_is_read_from_the_store_and_the_copy_is_the_same(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        first = self.base / "one"
        SN.restore(self.store, fx.ws.id, first)
        self.changed(fx)
        asked = self.counted()
        done = SN.restore(self.store, fx.ws.id, self.base / "two", reuse=first)
        objects = [n for n in asked if n.startswith("objects/")]
        self.assertEqual(len(objects), 1)  # the viewer list alone
        self.assertEqual(done["reused"], done["files"] - 1)
        plain = self.base / "plain"
        SN.restore(self.store, fx.ws.id, plain)
        self.assertEqual(tree(self.base / "two"), tree(plain))
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o400 for p in (self.base / "two").rglob("*") if p.is_file()))
        SN._discard(first)  # the copy before goes; the new one keeps every file
        self.assertEqual(tree(self.base / "two"), tree(plain))
        self.assertIn("bob@example.test", VW.listed(W.open_workspace(self.base / "two")))

    def test_a_held_file_that_is_not_the_one_named_is_read_from_the_store_instead(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        first = self.base / "one"
        SN.restore(self.store, fx.ws.id, first)
        log = first / "records" / "log.jsonl"
        data = bytearray(log.read_bytes())
        data[0] ^= 1
        os.chmod(log, 0o600)
        log.write_bytes(bytes(data))  # same size, other bytes
        os.chmod(log, 0o400)
        text = next(p for p in (first / "text").rglob("*") if p.is_file())
        os.chmod(text, 0o644)  # a file left writable is not taken, whatever it holds
        outside = self.base / "outside.txt"
        outside.write_bytes((first / "viewers.jsonl").read_bytes())
        os.chmod(first, 0o700)
        (first / "viewers.jsonl").unlink()
        os.symlink(outside, first / "viewers.jsonl")
        asked = self.counted()
        done = SN.restore(self.store, fx.ws.id, self.base / "two", reuse=first)
        self.assertEqual(len([n for n in asked if n.startswith("objects/")]), 3)
        self.assertEqual(done["reused"], done["files"] - 3)
        plain = self.base / "plain"
        SN.restore(self.store, fx.ws.id, plain)
        self.assertEqual(tree(self.base / "two"), tree(plain))
        self.assertFalse((self.base / "two" / "viewers.jsonl").is_symlink())

    def test_a_held_file_with_any_other_permissions_is_read_from_the_store(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        first = self.base / "one"
        SN.restore(self.store, fx.ws.id, first)
        os.chmod(first / "workspace.json", 0o444)
        os.chmod(first / "viewers.jsonl", 0o555)
        done = SN.restore(self.store, fx.ws.id, self.base / "two", reuse=first)
        self.assertEqual(done["reused"], done["files"] - 2)
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o400 for p in (self.base / "two").rglob("*") if p.is_file()))

    def test_a_reuse_folder_that_cannot_be_looked_at_changes_nothing(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        closed = self.base / "closed"
        closed.mkdir()
        SN.restore(self.store, fx.ws.id, closed / "one")
        os.chmod(closed, 0)
        self.addCleanup(os.chmod, closed, 0o700)
        done = SN.restore(self.store, fx.ws.id, self.base / "two", reuse=closed / "one")
        self.assertEqual(done["reused"], 0)

    def test_a_reuse_folder_that_is_not_there_or_is_a_link_changes_nothing(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        first = self.base / "one"
        SN.restore(self.store, fx.ws.id, first)
        os.symlink(first, self.base / "link")
        for n, reuse in enumerate((self.base / "none", self.base / "link", first / "workspace.json")):
            done = SN.restore(self.store, fx.ws.id, self.base / f"r{n}", reuse=reuse)
            self.assertEqual(done["reused"], 0)

    def test_a_linked_folder_inside_the_copy_gives_nothing(self):
        fx = self.fixture()
        SN.push(fx.ws, self.store)
        first, elsewhere = self.base / "one", self.base / "elsewhere"
        SN.restore(self.store, fx.ws.id, first)
        os.chmod(first, 0o700)
        shutil.move(str(first / "records"), str(elsewhere))
        os.symlink(elsewhere, first / "records")
        asked = self.counted()
        SN.restore(self.store, fx.ws.id, self.base / "two", reuse=first)
        self.assertEqual(len([n for n in asked if n.startswith("objects/")]), 1)

    def test_the_command(self):
        import contextlib
        import io

        from collator.cli import main

        fx = self.fixture()
        SN.push(fx.ws, self.store)
        SN.restore(self.store, fx.ws.id, self.base / "one")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "restore", "--from", str(self.store.root), "--id", fx.ws.id, "--into", str(self.base / "two"),
                         "--reuse", str(self.base / "one"), "--json"])
        self.assertEqual(code, 0, out.getvalue())
        got = json.loads(out.getvalue())
        self.assertEqual(got["reused"], got["files"])


class CommandTests(Case):
    def test_the_commands(self):
        import contextlib
        import io

        from collator.cli import main

        fx = self.fixture()

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = main(list(args))
                except SystemExit as e:
                    code = e.code
            return code, out.getvalue()

        w = ["-w", str(fx.ws.root)]
        code, out = run("host", "push", "--to", str(self.store.root), *w)
        self.assertEqual(code, 0, out)
        self.assertIn(fx.ws.id, out)
        self.assertNotEqual(run("host", "push", *w)[0], 0)
        code, out = run("host", "restore", "--from", str(self.store.root), "--id", fx.ws.id, "--into", str(self.base / "cli-back"))
        self.assertEqual(code, 0, out)
        self.assertTrue((self.base / "cli-back" / "workspace.json").is_file())
        self.assertNotEqual(run("host", "restore", "--from", str(self.store.root), "--id", fx.ws.id, "--into", str(self.base / "cli-back"))[0], 0)
        code, out = run("host", "remove", "--from", str(self.store.root), "--json", *w)
        self.assertEqual((code, json.loads(out)["snapshots"]), (0, 1))


if __name__ == "__main__":
    unittest.main()
