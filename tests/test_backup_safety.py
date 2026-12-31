"""Local backups refuse ambiguous names and incomplete or substituted workspaces."""
import hashlib
import json
import os
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import backup, receipts, sources, store, workspace
from _helpers import PROFILES, TempCache, fence_for_index


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


class BackupSafety(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.target = self.base / "restored"

    def examples(self):
        for profile in PROFILES:
            self.ws = workspace.init(self.base / profile, profile)
            sample = self.base / "sample.txt"
            sample.write_bytes(b"green pear\n")
            self.sid = sources.add_paths(self.ws, [sample]).added[0]["id"]
            (self.ws.root / "exports" / "Café.txt").write_bytes(b"Report\n")
            self.archive = self.base / ("copy-" + profile)
            self.pin = backup.create(self.ws, self.archive)["sha256"]
            self.data = self.archive / "data"
            self.manifest = self.archive / "manifest.json"
            self.good = self.manifest.read_bytes()
            yield profile

    def refused(self, **kwargs):
        before = set(self.base.iterdir())
        with self.assertRaises(backup.BackupError):
            backup.verify(self.archive, **kwargs)
        with self.assertRaises(backup.BackupError):
            backup.restore(self.archive, self.target, **kwargs)
        self.assertFalse(os.path.lexists(self.target))
        self.assertEqual(set(self.base.iterdir()), before)

    def change(self, name, data):
        manifest = json.loads(self.good)
        entry = next(item for item in manifest["files"] if item["path"] == name)
        entry.update(bytes=len(data), sha256=digest(data))
        path = self.data / name
        path.chmod(0o600)
        path.write_bytes(data)
        self.manifest.write_bytes(encoded(manifest))

    def test_paths_and_duplicate_entries_are_refused_even_with_matching_bytes(self):
        for _ in self.examples():
            manifest = json.loads(self.good)
            entry = next(item for item in manifest["files"] if item["path"].startswith("exports/"))
            for name in (entry["path"], entry["path"].upper(), "exports/Café.txt", "exports/Cafe\u0301.txt",
                         "../outside", "exports/../workspace.json", "exports/./test.txt", "exports//test.txt",
                         str(self.base / "outside"), "exports/test\n.txt", "exports/test\x00.txt",
                         "exports\\test.txt", "exports", "workspace.json/child.txt"):
                with self.subTest(name=name):
                    files = manifest["files"] + [dict(entry, path=name)]
                    self.manifest.write_bytes(encoded(dict(manifest, files=sorted(files, key=lambda x: x["path"]))))
                    self.refused()
                    self.assertFalse((self.base / "outside").exists())

    def test_normalized_filenames_require_the_same_file(self):
        for profile in self.examples():
            with self.subTest(profile=profile):
                item = next((self.data / "exports").iterdir())
                form = "NFC" if item.name != "Café.txt" else "NFD"
                moved = item.rename(item.with_name(unicodedata.normalize(form, item.name)))
                if not item.exists():
                    self.refused(expect=self.pin)
                    continue
                self.assertTrue(item.samefile(moved))
                self.assertEqual(backup.verify(self.archive, expect=self.pin)["sha256"], self.pin)
                restored = self.base / ("restored-" + profile)
                backup.restore(self.archive, restored, expect=self.pin)
                self.assertEqual((restored / "exports" / item.name).read_bytes(), b"Report\n")

    def test_a_changed_sealed_report_cannot_be_backed_up_or_restored(self):
        for profile in PROFILES:
            for kind, ext in (("map", "html"), ("matrix", "csv"), ("total", "json")):
                with self.subTest(profile=profile, kind=kind):
                    base = self.base / profile / kind
                    ws = workspace.init(base / "original", profile)
                    name = f"outputs/{kind}.{ext}"
                    path = ws.root / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(b"original")
                    entry = receipts.entry(path, "output", bases=[ws.root])
                    receipts.make(ws.root / "receipts", kind, "Report", [entry], "Report.", "reader", ws)
                    self.archive = base / "copy"
                    backup.create(ws, self.archive)
                    self.data = self.archive / "data"
                    self.manifest = self.archive / "manifest.json"
                    self.good = self.manifest.read_bytes()
                    self.change(name, b"modified")
                    self.refused()
                    path.write_bytes(b"modified")
                    with self.assertRaisesRegex(backup.BackupError, "sealed output"):
                        backup.create(ws, base / "other")
                    self.assertFalse((base / "other").exists())

    def test_manifest_cannot_hide_a_second_key(self):
        for _ in self.examples():
            for key, hidden in ((b'"workspace":', b'"workspace":"another",'),
                                (b'"path":', b'"path":"../outside",')):
                self.assertIn(key, self.good)
                self.manifest.write_bytes(self.good.replace(key, hidden + key, 1))
                self.refused()

    def test_untrusted_controls_are_never_installed(self):
        for _ in self.examples():
            manifest = json.loads(self.good)
            for name in (".claude/settings.json", ".git/config", "AGENTS.md", ".lock",
                         "sources/.pending-meta", "text/fenced/.tmp-source-fences", "exports/start.command"):
                with self.subTest(name=name):
                    path = self.data / name
                    path.parent.mkdir(exist_ok=True, parents=True)
                    self.assertFalse(path.exists())
                    data = b"sample\n"
                    path.write_bytes(data)
                    extra = dict(path=name, bytes=len(data), sha256=digest(data), readonly=False)
                    files = sorted(manifest["files"] + [extra], key=lambda x: x["path"])
                    self.manifest.write_bytes(encoded(dict(manifest, files=files)))
                    self.refused()
                    path.unlink()
                    if path.parent != self.data and not any(path.parent.iterdir()):
                        path.parent.rmdir()

    def test_rehashing_a_changed_original_does_not_replace_its_intake_fingerprint(self):
        for _ in self.examples():
            self.change(f"sources/{self.sid}/original.txt", b"green plum\n")
            self.refused()

    def test_a_fenced_text_copy_must_stay_in_the_protected_folder(self):
        for profile in self.examples():
            sources.set_fences(self.ws, self.sid, add=[fence_for_index(self.ws.profile)], why="restricted")
            self.archive = self.base / ("restricted-" + profile)
            backup.create(self.ws, self.archive)
            self.manifest = self.archive / "manifest.json"
            manifest = json.loads(self.manifest.read_bytes())
            name = self.sid + ".txt"
            entry = next(row for row in manifest["files"] if row["path"] == "text/fenced/" + name)
            for root in (self.archive / "data", self.ws.root):
                (root / entry["path"]).rename(root / "text" / name)
            (self.archive / "data" / "text" / "fenced").rmdir()
            entry["path"] = "text/" + name
            manifest["files"].sort(key=lambda row: row["path"])
            self.manifest.write_bytes(encoded(manifest))
            self.refused()
            with self.assertRaises(backup.BackupError):
                backup.create(self.ws, self.target)
            self.assertFalse(self.target.exists())

    def test_an_expected_digest_pins_the_entire_backup(self):
        for _ in self.examples():
            self.change("questions.csv", b"question,answer_record,note\nAnother,,\n")
            self.assertNotEqual(backup.verify(self.archive)["sha256"], self.pin)
            self.refused(expect=self.pin)

    def test_links_to_identical_files_and_folders_are_refused(self):
        for _ in self.examples():
            for path in (self.manifest, self.data, self.data / "sources", self.data / "workspace.json"):
                with self.subTest(path=path):
                    original = self.base / "held"
                    path.rename(original)
                    path.symlink_to(original, target_is_directory=original.is_dir())
                    try:
                        self.refused()
                    finally:
                        path.unlink()
                        original.rename(path)

    def test_a_hard_link_or_pipe_is_not_a_payload(self):
        for profile in self.examples():
            path = self.data / "questions.csv"
            original = self.base / ("kept-" + profile)
            path.rename(original)
            os.link(original, path)
            self.refused()
            path.unlink()
            os.mkfifo(path)
            self.refused()

    def test_source_links_are_refused_before_recovery_can_write_through_them(self):
        for profile in self.examples():
            journal = store.journal_path(self.ws)
            marker = store._pending_meta(self.ws)
            marker.write_text(self.sid + " read again", encoding="utf-8")
            held = self.base / ("held-" + profile)
            journal.rename(held)
            before = held.read_bytes()
            for kind in ("symbolic", "hard"):
                with self.subTest(kind=kind, profile=profile):
                    if kind == "symbolic":
                        journal.symlink_to(held)
                    else:
                        os.link(held, journal)
                    try:
                        with self.assertRaises(backup.BackupError):
                            backup.create(self.ws, self.target)
                        self.assertFalse(self.target.exists())
                        self.assertEqual(held.read_bytes(), before)
                        self.assertTrue(marker.exists())
                    finally:
                        journal.unlink()

    def test_a_second_original_cannot_shadow_the_registered_file(self):
        for _ in self.examples():
            folder = self.ws.sources_dir / self.sid
            (folder / "original.csv").write_bytes((folder / "original.txt").read_bytes())
            with self.assertRaises(backup.BackupError):
                backup.create(self.ws, self.target)
            self.assertFalse(self.target.exists())

    def test_a_workspace_or_its_alias_cannot_be_a_destination(self):
        for profile in self.examples():
            alias = self.base / ("alias-" + profile)
            alias.symlink_to(self.ws.root, target_is_directory=True)
            for destination in (self.ws.root, alias, alias / "nested"):
                with self.subTest(destination=destination):
                    before = (self.ws.root / "workspace.json").read_bytes()
                    with self.assertRaises(backup.BackupError):
                        backup.restore(self.archive, destination)
                    with self.assertRaises(backup.BackupError):
                        backup.create(self.ws, destination)
                    self.assertEqual((self.ws.root / "workspace.json").read_bytes(), before)
                    self.assertTrue(alias.is_symlink())
                    self.assertFalse((self.ws.root / "nested").exists())

    def test_an_interrupted_restore_cleans_up_before_publication(self):
        for _ in self.examples():
            before = set(self.base.iterdir())
            with patch.object(backup, "_publish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                backup.restore(self.archive, self.target)
            self.assertEqual(set(self.base.iterdir()), before)
            self.assertEqual(backup.verify(self.archive)["sha256"], self.pin)

    def test_destination_created_during_transfer_is_preserved_even_if_empty(self):
        publish = backup._publish

        def late_folder(stage, target):
            target.mkdir()
            return publish(stage, target)

        for _ in self.examples():
            for operation, source in ((backup.create, self.ws), (backup.restore, self.archive)):
                with self.subTest(operation=operation.__name__):
                    before = set(self.base.iterdir())
                    with patch.object(backup, "_publish", side_effect=late_folder), self.assertRaises(backup.BackupError):
                        operation(source, self.target)
                    self.assertEqual(list(self.target.iterdir()), [])
                    self.target.rmdir()
                    self.assertEqual(set(self.base.iterdir()), before)
