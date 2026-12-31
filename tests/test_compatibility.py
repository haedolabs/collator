"""Public command spellings and the format 1 workspace on disk."""
import argparse
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import addons, cli, receipts, records, textfmt, workspace
from _helpers import TempCache


def commands(parser, path="collator"):
    """Only built-in options and positional choices. Some commands use a choice for a verb."""
    options = set()
    for action in parser._actions:
        if action.help == argparse.SUPPRESS:
            continue
        if isinstance(action, argparse._SubParsersAction):
            for name, child in action.choices.items():
                yield from commands(child, f"{path} {name}")
        elif action.option_strings:
            options.update(action.option_strings)
        elif action.choices:
            options.update(action.choices)
    yield path, options


class CompatibilityTests(unittest.TestCase):
    def test_public_commands_and_options_remain_available(self):
        expected = json.loads(Path(__file__).with_name("commands-1.json").read_text(encoding="utf-8"))
        with patch.object(addons, "listed", return_value=[]):
            current = dict(commands(cli.build_parser()))
        for path, options in expected.items():
            with self.subTest(command=path):
                self.assertIn(path, current, f"Missing command: {path}")
                missing = set(options) - current[path]
                self.assertFalse(missing, f"{path} lost {', '.join(sorted(missing))}")

    def test_a_format_one_workspace_keeps_its_log_when_a_record_changes(self):
        cases = (("court-matter", "event", "what", {"date": "2025-04-10"}),
                 ("research-archive", "case", "summary", {"case_id": "C-24"}))
        with tempfile.TemporaryDirectory() as folder, TempCache(), patch.object(addons, "listed", return_value=[]):
            for profile, kind, field, fields in cases:
                with self.subTest(profile=profile):
                    root = Path(folder) / profile
                    (root / "records").mkdir(parents=True)
                    at = "2025-04-10T12:00:00Z"
                    config = {"format": 1, "id": "sample-" + profile, "name": "Sample", "profile": profile,
                              "profile_overrides": {}, "created": at, "engine_version": "0.60.0"}
                    (root / "workspace.json").write_text(json.dumps(config), encoding="utf-8")
                    rid = "rec-000001"
                    first = {"seq": 1, "prev": "", "at": at, "by": "reviewer", "why": "Initial entry", "op": "create",
                             "record": rid, "type": kind, "fields": {**fields, field: "Meeting"}, "evidence": [], "flags": {}, "fences": []}
                    raw = json.dumps(first).encode()
                    log = root / "records" / "log.jsonl"
                    log.write_bytes(raw + b"\n")

                    ws = workspace.open_workspace(root)
                    self.assertEqual(ws.id, config["id"])
                    self.assertEqual(records.replay(ws)[rid]["fields"][field], "Meeting")
                    records.update(ws, rid, {field: "April meeting"}, why="Specify month", by="reviewer")
                    self.assertTrue(log.read_bytes().startswith(raw + b"\n"))
                    self.assertEqual(records.verify_log(ws), [])
                    entries = records.read_log(ws)
                    self.assertEqual(entries[1]["prev"], hashlib.sha256(raw).hexdigest())
                    record = records.replay(workspace.open_workspace(root), entries)[rid]
                    self.assertEqual(record["fields"][field], "April meeting")
                    self.assertEqual(record["history"], [1, 2])

    def test_text_and_receipts_stay_readable_under_both_names(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("evidence-engine", "collator"):
                with self.subTest(name=name):
                    source, blocks = textfmt.loads(f"#! {name} text 1 src-123456789abc\n=== doc\nApril meeting\n")
                    self.assertEqual((source, blocks[0].lines), ("src-123456789abc", ["April meeting"]))
                    body = {"format": f"{name} receipt 1", "kind": "seal", "title": "Café notes", "files": [],
                            "made": "2025-04-10T12:00:00Z", "by": "reviewer", "statement": "Sample", "engine": name}
                    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
                    seal = {"algorithm": "sha256", "digest": hashlib.sha256(raw).hexdigest()}
                    path = Path(folder) / "receipt.json"
                    path.write_text(json.dumps(dict(body, seal=seal)), encoding="utf-8")
                    receipt, root = receipts.load(path)
                    self.assertTrue(receipts.verify(receipt, root)["intact"])
