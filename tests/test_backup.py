"""A person's full backup, including private evidence and the receipts that identify it."""
import hashlib
import json
import os
import shlex
import tempfile
import unittest
from functools import wraps
from pathlib import Path
from unittest.mock import patch

from collator import backup, drafts, hub, kernel, receipts, rules, sources, store, workspace
from _helpers import PROFILES, TempCache
from test_kernel import CANARY, Fixture
from test_receipts import quiet


def both(test):
    @wraps(test)
    def run(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.root / profile
                base.mkdir()
                test(self, Fixture(base, profile), base / "copy", base / "restored")
    return run


class BackupTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    @both
    def test_finder_metadata_is_ignored_but_never_follows_links(self, fx, folder, into):
        result = backup.create(fx.ws, folder)
        for parent in (folder, folder / "data", folder / "data/sources"):
            (parent / ".DS_Store").write_bytes(b"Finder metadata")
        self.assertEqual(backup.verify(folder), result)
        backup.restore(folder, into, expect=result["sha256"])
        self.assertFalse(list(into.rglob(".DS_Store")))
        hidden = folder / "data/.DS_Store"
        hidden.unlink()
        hidden.symlink_to(folder / "manifest.json")
        with self.assertRaises(backup.BackupError):
            backup.verify(folder)

    @both
    def test_two_restores_do_not_share_local_services_or_cache(self, fx, folder, into):
        ws = fx.ws
        hub._save_config(ws, {"id": hub.ext_id(ws), "port": 9000})
        hub.token_file(ws).parent.mkdir(parents=True, exist_ok=True)
        hub.token_file(ws).write_text("synthetic", encoding="utf-8")
        digest = backup.create(ws, folder)["sha256"]
        copies = [ws]
        for destination in (into, into.with_name("Reader's copy")):
            backup.restore(folder, destination, expect=digest)
            clone = workspace.open_workspace(destination)
            self.assertNotIn("hub", clone.config)
            self.assertIsNone(hub.token(clone))
            self.assertEqual(clone.id, ws.id)
            self.assertFalse(clone.cache_dir.exists())
            settings = json.loads((clone.root / ".claude/settings.json").read_text(encoding="utf-8"))
            hook = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            self.assertIn(shlex.quote(str(clone.root)), hook)
            copies.append(clone)
        for key in (hub.token_file, hub.ext_id, lambda item: item.cache_dir):
            self.assertEqual(len({key(w) for w in copies}), len(copies))
        for invalid in ("../escape", "name", 5, {}, []):
            copies[-1].config["restore_key"] = invalid
            with self.assertRaises(workspace.WorkspaceError):
                hub.token_file(copies[-1])

    @both
    def test_sealed_evidence_and_private_records_survive_a_round_trip(self, fx, folder, into):
        ws = fx.ws
        code, output = quiet(["seal", fx.order, "--title", "Before review", "-w", str(ws.root)])
        self.assertEqual(code, 0, output)
        (sealed, _), = receipts.list_receipts(ws)
        draft = ws.root.parent / "statement.txt"
        draft.write_text("The hearing was moved.\n", encoding="utf-8")
        meta, _ = drafts.take_in(ws, draft)
        terms = ws.root / "private-terms.txt"
        terms.write_text(CANARY + "\n", encoding="utf-8")
        (ws.root / "AGENTS.md").write_text("obsolete rules")
        (ws.root / ".claude/settings.json").write_text('{"hooks": {"obsolete": []}}')
        (ws.root / ".claude/local.sh").write_text("exit 1")
        (ws.cache_dir / "only-here").write_text("not part of the record")
        result = backup.create(ws, folder)
        raw = (folder / "manifest.json").read_bytes()
        manifest = json.loads(raw)
        self.assertEqual(manifest["version"], "collator.backup/1")
        self.assertEqual(manifest["workspace"], ws.id)
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())
        data = folder / "data"
        self.assertEqual(folder.stat().st_mode & 0o077, 0)
        for path in folder.rglob("*"):
            if path.is_file():
                self.assertEqual(path.stat().st_mode & 0o077, 0, path)
        names = {r["path"] for r in manifest["files"]}
        self.assertEqual(result["files"], len(names))
        self.assertEqual(result["bytes"], sum((data / n).stat().st_size for n in names))
        self.assertFalse(names & {"AGENTS.md", "CLAUDE.md", ".lock"})
        self.assertFalse(any(n.startswith(".claude/") or Path(n).name in ("index.sqlite", "only-here") for n in names))
        for row in manifest["files"]:
            name = row["path"]
            original = (ws.root / name).read_bytes()
            self.assertEqual((data / name).read_bytes(), original, name)
            self.assertEqual((row["bytes"], row["sha256"]), (len(original), hashlib.sha256(original).hexdigest()), name)
        self.assertEqual(backup.verify(folder, expect=result["sha256"]), result)
        self.assertEqual(backup.restore(folder, into, expect=result["sha256"]), result)
        back = workspace.open_workspace(into)
        self.assertEqual((back.id, back.name, back.profile.name), (ws.id, ws.name, ws.profile.name))
        self.assertNotEqual(back.cache_dir, ws.cache_dir)
        self.assertFalse((back.cache_dir / "only-here").exists())
        self.assertEqual(back.records_log.read_bytes(), ws.records_log.read_bytes())
        self.assertEqual((back.root / terms.name).read_bytes(), terms.read_bytes())
        self.assertIsNotNone(drafts.load(back, meta["id"], migrate=False))
        self.assertEqual((back.root / "AGENTS.md").read_text(), rules.agents_md(back))
        settings = json.loads((back.root / ".claude/settings.json").read_bytes())
        expected = rules.claude_settings(back)
        self.assertEqual(settings["hooks"], expected["hooks"])
        self.assertCountEqual(settings["permissions"]["deny"], expected["permissions"]["deny"])
        self.assertFalse((back.root / ".claude/local.sh").exists())
        for sid in (fx.order, fx.kid, fx.restricted):
            source = sources.load_meta(back, sid)
            self.assertEqual(source, sources.load_meta(ws, sid))
            path = sources.verified_original(back, source)
            self.assertEqual(path.stat().st_mode & 0o222, 0)
            self.assertFalse(path.samefile(sources.verified_original(ws, source)))
        self.assertEqual(store.get_record(back, fx.hidden_record), store.get_record(ws, fx.hidden_record))
        self.assertTrue(kernel.execute(back, "record", {"id": fx.record}, "ai")["ok"])
        self.assertFalse(kernel.execute(back, "record", {"id": fx.hidden_record}, "ai")["ok"])
        (receipt, where), = receipts.list_receipts(back)
        self.assertEqual(receipt, sealed)
        check = receipts.verify(receipt, where, ws=back)
        self.assertTrue(check["intact"])
        self.assertEqual([(status, path) for _, status, path in check["files"]],
                         [("unchanged", sources.verified_original(back, sources.load_meta(back, fx.order)))])
        another = into.with_name("another")
        backup.restore(folder, another)
        self.assertNotIn(workspace.open_workspace(another).cache_dir, (back.cache_dir, ws.cache_dir))
        sources.add_paths(back, [draft])
        self.assertNotEqual(len(sources.list_sources(back)), len(sources.list_sources(ws)))
        self.assertEqual(backup.verify(folder), result)

    @both
    def test_a_bad_digest_or_changed_payload_never_restores(self, fx, folder, into):
        result = backup.create(fx.ws, folder)
        payload = folder / "data" / "records" / "log.jsonl"
        before = payload.read_bytes()
        for defect in ("digest", "extra", "changed", "missing"):
            with self.subTest(defect=defect):
                digest = "0" * 64 if defect == "digest" else result["sha256"]
                extra = payload.with_name("extra.txt")
                if defect == "extra":
                    extra.write_text("unlisted")
                if defect == "changed":
                    payload.chmod(0o600)
                    payload.write_bytes(b"!" + before[1:])
                if defect == "missing":
                    payload.unlink()
                with self.assertRaises(backup.BackupError):
                    backup.verify(folder, expect=digest)
                with self.assertRaises(backup.BackupError):
                    backup.restore(folder, into, expect=digest)
                self.assertFalse(into.exists())
                extra.unlink(missing_ok=True)
                if defect == "changed":
                    payload.write_bytes(before)

    @both
    def test_occupied_destinations_are_left_alone(self, fx, folder, into):
        backup.create(fx.ws, folder)
        into.mkdir()
        marker = into / "kept.txt"
        marker.write_text("keep")
        with self.assertRaises(backup.BackupError):
            backup.create(fx.ws, into)
        with self.assertRaises(backup.BackupError):
            backup.restore(folder, into)
        self.assertEqual(list(into.iterdir()), [marker])
        self.assertEqual(marker.read_text(), "keep")

    @both
    def test_a_failed_copy_leaves_no_partial_folder_and_can_be_retried(self, fx, folder, into):
        transfer = backup._transfer
        for target, run in ((folder, lambda: backup.create(fx.ws, folder)), (into, lambda: backup.restore(folder, into))):
            with self.subTest(target=target.name):
                copied = []

                def fail(*args, **kwargs):
                    if copied:
                        raise OSError("disk full")
                    result = transfer(*args, **kwargs)
                    copied.append(result)
                    return result

                before = set(folder.parent.iterdir())
                with patch.object(backup, "_transfer", fail), self.assertRaises(backup.BackupError):
                    run()
                self.assertEqual(len(copied), 1)
                self.assertEqual(set(folder.parent.iterdir()), before)
                run()
                self.assertTrue(target.is_dir())

    @both
    def test_failure_to_write_rules_does_not_publish_a_restored_workspace(self, fx, folder, into):
        result = backup.create(fx.ws, folder)
        before = set(folder.parent.iterdir())
        with patch.object(rules, "write", side_effect=OSError("disk full")), self.assertRaises(backup.BackupError):
            backup.restore(folder, into)
        self.assertEqual(set(folder.parent.iterdir()), before)
        self.assertEqual(backup.restore(folder, into), result)

    @both
    def test_only_the_owner_can_make_read_or_restore_a_backup(self, fx, folder, into):
        ws = fx.ws
        backup.create(ws, folder)
        other = folder.with_name("other")
        viewer = workspace.Workspace(ws.root, ws.config, ws.profile.for_viewer())
        with self.assertRaises(backup.BackupError):
            backup.create(viewer, other)
        for mode in (patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), rules.viewer_mode()):
            with mode:
                for run in (lambda: backup.create(ws, other), lambda: backup.verify(folder),
                            lambda: backup.restore(folder, into)):
                    with self.assertRaises(backup.BackupError) as caught:
                        run()
                    self.assertNotIn(CANARY, str(caught.exception))
        self.assertFalse(other.exists())
        self.assertFalse(into.exists())

    @both
    def test_custom_profile_restores_without_its_external_file(self, fx, folder, into):
        external = folder.parent / "field-study.json"
        profile = dict(fx.ws.profile.data, name="field-study")
        external.write_text(json.dumps(profile), encoding="utf-8")
        ws = workspace.init(folder.parent / "custom", str(external))
        result = backup.create(ws, folder)
        external.unlink()
        self.assertEqual(backup.verify(folder), result)
        backup.restore(folder, into, expect=result["sha256"])
        back = workspace.open_workspace(into)
        self.assertEqual(back.profile.data, profile)
        self.assertEqual(Path(back.config["profile"]).resolve().parent, back.root)
        settings = json.loads((back.root / ".claude/settings.json").read_text(encoding="utf-8"))
        self.assertIn("Edit(./backup-profile.json)", settings["permissions"]["deny"])
        self.assertIn("Edit(./backup-profile.json)", rules.claude_settings(back)["permissions"]["deny"])
        moved = into.rename(into.with_name("moved"))
        back = workspace.open_workspace(moved)
        self.assertEqual(back.profile.data, profile)
        again = folder.with_name("next")
        backup.create(back, again)
        backup.verify(again)
        embedded = moved / "backup-profile.json"
        embedded.rename(external)
        embedded.symlink_to(external)
        with self.assertRaises(workspace.WorkspaceError):
            workspace.open_workspace(moved)
