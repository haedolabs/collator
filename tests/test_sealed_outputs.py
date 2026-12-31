"""A later map or matrix must leave every earlier receipt verifiable."""
import datetime
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import backup, cli_maps, receipts, workspace
from _helpers import PROFILES, TempCache
from test_receipts import quiet


class SameSecond(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 3, 4, 12, 34, 56, tzinfo=tz)


class SealedOutputs(unittest.TestCase):
    def check_files(self, ws, expected):
        found, paths = {}, set()
        for receipt, folder in receipts.list_receipts(ws):
            checked = receipts.verify(receipt, folder, ws=ws)
            self.assertTrue(checked["intact"])
            names = [Path(e["path"]).name for e in receipt["files"]]
            self.assertEqual(len(names), len(set(names)))
            for entry, status, path in checked["files"]:
                self.assertEqual(status, "unchanged")
                self.assertNotIn(entry["path"], paths)
                paths.add(entry["path"])
                found.setdefault(receipt["title"], []).append(path.read_bytes())
        self.assertEqual(found, expected)

    def test_same_second_and_same_basename_survive_restore(self):
        for profile in PROFILES:
            for kind in ("map", "matrix"):
                with self.subTest(profile=profile, kind=kind), TempCache(), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    ws = workspace.init(base / "ws", profile)
                    first, other = base / "chart.html", base / "other" / "chart.html"
                    other.parent.mkdir()
                    other.write_bytes(b"other")
                    with patch.object(datetime, "datetime", SameSecond):
                        first.write_bytes(b"first")
                        cli_maps._seal(ws, kind, "Before", [str(first)], "Earlier output", {})
                        first.write_bytes(b"second")
                        cli_maps._seal(ws, kind, "After", [str(first), str(other)], "Later outputs", {})
                    first.unlink()
                    other.unlink()
                    expected = {"Before": [b"first"], "After": [b"second", b"other"]}
                    self.check_files(ws, expected)
                    result = backup.create(ws, base / "copy")
                    backup.restore(base / "copy", base / "back", expect=result["sha256"])
                    self.check_files(workspace.open_workspace(base / "back"), expected)

    def test_maximum_length_basename_can_be_kept_twice(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                (base / "other").mkdir()
                expected = {}
                for length in (254, 255):
                    name = "x" * length
                    first, second = base / name, base / "other" / name
                    first.write_bytes(b"page")
                    second.write_bytes(b"drawing")
                    cli_maps._seal(ws, "map", str(length), [first, second], "Two formats", {})
                    expected[str(length)] = [b"page", b"drawing"]
                self.check_files(ws, expected)
                made = backup.create(ws, base / "archive")
                backup.restore(base / "archive", base / "back", expect=made["sha256"])
                self.check_files(workspace.open_workspace(base / "back"), expected)

    def test_failure_leaves_no_partial_outputs_or_receipts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                drawing = base / "diagram"
                drawing.write_bytes(b"original")
                cli_maps._seal(ws, "map", "Saved", [drawing], "Drawing", {})
                before = {d: set((ws.root / d).iterdir()) for d in ("outputs", "receipts")}
                for failure, error in (("shutil.copyfileobj", KeyboardInterrupt),
                                       ("collator.receipts.write_text_atomic", OSError)):
                    with patch(failure, side_effect=error), self.assertRaises(
                            KeyboardInterrupt if error is KeyboardInterrupt else cli_maps.GR.MapError):
                        cli_maps._seal(ws, "matrix", "Failed", [drawing], "Drawing", {})
                    for d, files in before.items():
                        self.assertEqual(set((ws.root / d).iterdir()), files)
                    self.check_files(ws, {"Saved": [b"original"]})
                backup.create(ws, base / "archive")

    def test_two_formats_cannot_write_the_same_path(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                ws = workspace.init(Path(tmp) / "ws", profile)
                target = Path(tmp) / "chart.html"
                args = ["-w", str(ws.root)]
                code, out = quiet(["issue", "add", "Which date?", "--why", "review", *args])
                self.assertEqual(code, 0, out)
                for kind, option in (("map", "--svg"), ("matrix", "--csv")):
                    with self.subTest(kind=kind):
                        target.write_bytes(b"keep")
                        code, out = quiet([kind, "--html", str(target), option, str(target), "--seal", *args])
                        self.assertNotEqual(code, 0, out)
                        self.assertEqual(target.read_bytes(), b"keep")
                        self.assertEqual(receipts.list_receipts(ws), [])
