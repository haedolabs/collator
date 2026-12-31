"""The same owned files and offline checks on a live workspace and on a backup."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import backup, backup_files as files, checkrun, drafts, notes_left, profile, receipts, sources, store, viewers, workspace
from collator.fsutil import read_json, write_json_atomic
from _helpers import PROFILES, TempCache
from test_receipts import quiet


class BackupFiles(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.sample = self.base / "sample.txt"
        self.sample.write_text("Quartz sample.\n", encoding="utf-8")

    def cases(self):
        for name in PROFILES:
            ws = workspace.init(self.base / name, name)
            meta = sources.add_paths(ws, [self.sample]).added[0]
            yield ws, meta

    def test_private_files_and_generated_outputs_without_machine_files(self):
        for ws, meta in self.cases():
            report, md = checkrun.run(ws, self.sample)
            notes_left.leave(ws, "Review the sample.")
            viewers.invite(ws, "reader@example.test", "Review the sample.")
            _, folder = receipts.make(ws.root / "receipts", "seal", "Reading", [], "One sample.", "reader", ws)
            did = report["draft"]["id"]
            sid = meta["id"]
            included = {"private-terms.txt", "public-terms.txt", "outputs/map.html", "exports/summary.csv",
                        "exports/side-by-side-123.mp4", "outputs/total-2026/quantities.xlsx", "asks/ask-2026.json"}
            omitted = {"loose.txt", "exports/helper.sh", "outputs/.tmp-copy.csv", "exports/.hidden.txt",
                       "outputs/hooks/run.json", f"sources/{sid}/views/frame.jpg", ".claude/helper.py"}
            for name in included | omitted:
                path = ws.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", encoding="utf-8")
            names = set(files.select(ws))
            self.assertFalse(names & (omitted | {"AGENTS.md", "CLAUDE.md", ".claude/settings.json", ".lock",
                                                 f"drafts/{did}/.check.lock", ".source-write.lock"}))
            self.assertTrue(included <= names)
            self.assertTrue({"workspace.json", "questions.csv", "viewers.jsonl", "notes-left.jsonl", "sources/journal.jsonl",
                             f"sources/{sid}/original.txt", f"sources/{sid}/meta.json", f"text/{sid}.txt",
                             f"drafts/{did}/text.txt", f"drafts/{did}/original.txt", md.relative_to(ws.root).as_posix(),
                             f"receipts/{folder.name}/receipt.json", f"receipts/{folder.name}/receipt.md"} <= names)
            for map_name in report["map_files"].values():
                self.assertIn(f"drafts/{did}/{map_name}", names)
            with patch.object(store, "sync", side_effect=AssertionError), patch.object(store, "connect", side_effect=AssertionError):
                files.check(ws)

    def test_only_owned_names_can_be_restored(self):
        for name in ("", None, 4, "/workspace.json", "data/workspace.json", "sources/../workspace.json",
                     "outputs/a:b.csv", "outputs/x\\y.csv", "outputs/.git/config.json", "exports/file\x00.csv",
                     "outputs/hidden\npage.html", "records/log.jsonl/.", "sources//journal.jsonl", ".claude/settings.json",
                     "outputs/AGENTS.md", "outputs/CLAUDE.md", "text/.pending-meta", "asks/payload.json",
                     "sources/src-111111111111/extra.txt", "receipts/rct-111111111111/hook.py", "records/other.jsonl"):
            with self.subTest(name=name):
                self.assertFalse(files.permitted(name))

    def test_check_rejects_stale_or_unfinished_data_without_repair(self):
        for ws, meta in self.cases():
            info, _ = drafts.take_in(ws, self.sample)
            _, folder = receipts.make(ws.root / "receipts", "seal", "Reading", [], "One sample.", "reader", ws)
            paths = [ws.root / "drafts" / info["id"] / "text.txt", sources.twin_file(ws, meta),
                     store.journal_path(ws), ws.records_log, folder / "receipt.json"]
            for path in paths:
                with self.subTest(name=path.name):
                    good = path.read_bytes()
                    path.write_bytes(good + b"!")
                    with self.assertRaises(workspace.WorkspaceError):
                        files.check(ws)
                    self.assertEqual(path.read_bytes(), good + b"!")
                    path.write_bytes(good)
            for name in files.PENDING:
                marker = ws.root / name
                marker.write_bytes(b"unfinished")
                files.preflight(ws)
                with self.assertRaises(workspace.WorkspaceError):
                    files.check(ws)
                self.assertEqual(marker.read_bytes(), b"unfinished")
                marker.unlink()
            files.check(ws)

    def test_archived_custom_profile_never_opens_its_configured_path(self):
        for name in PROFILES:
            with self.subTest(profile=name):
                external = self.base / f"{name}.json"
                data = read_json(profile.PROFILES_DIR / f"{name}.json")
                data["name"] = "Quartz"
                write_json_atomic(external, data)
                ws = workspace.init(self.base / name, str(external))
                saved = files.custom_profile(ws)
                self.assertEqual(saved, external.read_bytes())
                with self.assertRaises(workspace.WorkspaceError):
                    files.open_copy(ws.root)
                embedded = ws.root / files.PROFILE
                embedded.write_bytes(saved)
                external.write_bytes(b"not a profile")
                restored = files.open_copy(ws.root)
                self.assertEqual(restored.profile.name, "Quartz")
                self.assertNotIn(files.PROFILE, files.select(restored))
                self.assertTrue(files.permitted(files.PROFILE))
                files.check(restored)
                destination = self.base / f"{name}-new"
                files.localize(restored, destination)
                ws.root.rename(destination)
                self.assertEqual(workspace.open_workspace(destination).profile.name, "Quartz")
                write_json_atomic(destination / files.PROFILE, dict(data, script="run"))
                with self.assertRaises(workspace.WorkspaceError):
                    files.open_copy(destination)

    def test_calendar_and_extensionless_sealed_map_survive_restore(self):
        for ws, _ in self.cases():
            with self.subTest(profile=ws.profile.name):
                calendar = ws.root / "exports" / "Calendar.ics"
                drawing = self.base / "April map"
                for args in (["deadlines", "--ics", str(calendar)], ["map", "--seal", "--html", str(drawing)]):
                    code, out = quiet([*args, "-w", str(ws.root)])
                    self.assertEqual(code, 0, out)
                drawing.unlink()
                archive = self.base / (ws.profile.name + "-backup")
                restored = self.base / (ws.profile.name + "-restored")
                result = backup.create(ws, archive)
                backup.restore(archive, restored, expect=result["sha256"])
                self.assertEqual((restored / "exports" / calendar.name).read_bytes(), calendar.read_bytes())
                back = workspace.open_workspace(restored)
                (receipt, folder), = receipts.list_receipts(back)
                (_, status, saved), = receipts.verify(receipt, folder, ws=back)["files"]
                self.assertEqual(status, "unchanged")
                self.assertEqual(saved.name, drawing.name)
                self.assertFalse(saved.stat().st_mode & 0o111)

    def test_an_unsupported_sealed_output_stops_the_backup(self):
        for profile in PROFILES:
            for leaf in ("diagram.command", "diagram.py"):
                with self.subTest(profile=profile, leaf=leaf):
                    ws = workspace.init(self.base / profile / leaf, profile)
                    code, out = quiet(["map", "--seal", "--html", str(self.base / leaf), "-w", str(ws.root)])
                    self.assertEqual(code, 0, out)
                    archive = self.base / "backup"
                    with self.assertRaisesRegex(backup.BackupError, "sealed output"):
                        backup.create(ws, archive)
                    self.assertFalse(archive.exists())

    def test_extensionless_files_require_a_matching_output_receipt(self):
        for ws, _ in self.cases():
            path = ws.root / "outputs" / "map-2026-04-01-102030" / "diagram"
            path.parent.mkdir(parents=True)
            path.write_text("unsealed", encoding="utf-8")
            with self.assertRaises(workspace.WorkspaceError):
                files.check(ws)
            for other in ("outputs/diagram", "exports/diagram", "outputs/misc/diagram",
                          "outputs/map-2026-04-01-102030/diagram.py", "outputs/map-2026-04-01-102030/diagram.command"):
                self.assertFalse(files.permitted(other))
            entry = receipts.entry(path, "output", bases=[ws.root])
            receipts.make(ws.root / "receipts", "map", "Diagram", [entry], "Map.", "reader", ws)
            files.check(ws)
            path.chmod(0o700)
            with self.assertRaises(workspace.WorkspaceError):
                files.check(ws)
            path.chmod(0o600)
            path.write_text("changed", encoding="utf-8")
            with self.assertRaises(workspace.WorkspaceError):
                files.check(ws)

    def test_volume_may_decompose_the_name_of_a_sealed_report(self):
        for ws, _ in self.cases():
            with self.subTest(profile=ws.profile.name):
                path = ws.root / "outputs" / "map-2026-04-01-102030" / "Café"
                path.parent.mkdir(parents=True)
                path.write_text("Map", encoding="utf-8")
                entry = receipts.entry(path, "output", bases=[ws.root])
                receipts.make(ws.root / "receipts", "map", "Diagram", [entry], "Map.", "reader", ws)
                renamed = path.rename(path.with_name("Cafe\u0301"))
                if path.exists():
                    self.assertTrue(path.samefile(renamed))
                    files.check(ws)
                else:
                    with self.assertRaises(workspace.WorkspaceError):
                        files.check(ws)
