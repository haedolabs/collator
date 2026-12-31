"""Older map and matrix runs could seal two reports under one second's filename."""
import tempfile
import unittest
from pathlib import Path

from collator import backup, receipts, workspace
from _helpers import PROFILES, TempCache


def seal_twice(ws, kind, suffix=""):
    path = ws.root / "outputs" / f"{kind}-2026-04-01-102030{suffix}" / "report.html"
    path.parent.mkdir(parents=True)
    ids = []
    for data in (b"First report", b"Final report"):
        path.write_bytes(data)
        entry = receipts.entry(path, "output", bases=[ws.root])
        _, folder = receipts.make(ws.root / "receipts", kind, "Report", [entry], "Report.", "reader", ws)
        ids.append(folder.name)
    return path, ids[0]


class BackupHistory(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_old_reports_keep_both_receipts_and_identify_the_unavailable_ones(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                outputs = [seal_twice(ws, kind) for kind in ("map", "matrix")]
                missing = sorted(rid for _, rid in outputs)
                before = {p.name: r for r, p in receipts.list_receipts(ws)}
                self.assertEqual(len(before), 4)
                archive, into = self.base / ("copy-" + profile), self.base / ("back-" + profile)
                made = backup.create(ws, archive)
                self.assertEqual(made["unavailable_receipts"], missing)
                self.assertEqual(backup.verify(archive, expect=made["sha256"]), made)
                self.assertEqual(backup.restore(archive, into, expect=made["sha256"]), made)
                self.assertEqual({p.name: r for r, p in receipts.list_receipts(workspace.open_workspace(into))}, before)
                for path, _ in outputs:
                    self.assertEqual((into / path.relative_to(ws.root)).read_bytes(), b"Final report")

    def test_unrecognized_bytes_and_conflicts_in_unique_folders_are_refused(self):
        for profile in PROFILES:
            for suffix in ("", "-123456-a1b2c3d4"):
                with self.subTest(profile=profile, suffix=suffix):
                    ws = workspace.init(self.base / (profile + suffix), profile)
                    path, _ = seal_twice(ws, "map", suffix)
                    if not suffix:
                        path.write_bytes(b"Other report")
                    archive = self.base / "copy"
                    with self.assertRaises(backup.BackupError):
                        backup.create(ws, archive)
                    self.assertFalse(archive.exists())
