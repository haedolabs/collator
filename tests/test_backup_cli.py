"""Local backup commands on invented workspaces."""
import contextlib
import io
import json
import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import cli, registry, sources, workspace
from _helpers import PROFILES, TempCache, fence_for_index


class BackupCommands(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def command(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                result = cli.main(["backup", *map(str, args)])
            except SystemExit as e:
                result = e.code
        self.assertEqual(result, code, err.getvalue())
        if code:
            self.assertEqual(out.getvalue(), "")
            self.assertIn("error:", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_private_backup_help_for_each_action(self):
        for args in ([], ["create"], ["verify"], ["restore"]):
            help_text = self.command(*args, "--help")
            self.assertIn("Authorized person only", help_text)
            self.assertIn("unencrypted", help_text)

    def test_unavailable_copies_are_reported_on_every_action(self):
        result = {"files": 8, "bytes": 512, "sha256": "a" * 64, "unavailable_receipts": ["rct-first", "rct-second"]}
        for args in (["create", "copy"], ["verify", "copy"], ["restore", "copy", "case"]):
            with self.subTest(args=args), patch.object(cli, "_workspace"), patch("collator.backup." + args[0], return_value=result):
                text = self.command(*args)
                self.assertIn("WARNING", text)
                self.assertIn("receipts are kept", text)
                self.assertIn("unavailable", text)
                for receipt in result["unavailable_receipts"]:
                    self.assertIn(receipt, text)
                self.assertEqual(json.loads(self.command(*args, "--json")), result)

    def test_round_trip_and_digest_mismatch(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                source = self.base / "sample.txt"
                source.write_text("Private sample.\n", encoding="utf-8")
                sid = sources.add_paths(ws, [source], fences=[fence_for_index(ws.profile)]).added[0]["id"]
                folder = self.base / ("backup " + profile)
                into = self.base / ("restore " + profile)
                result = json.loads(self.command("create", folder, "-w", ws.root, "--json"))
                self.assertEqual(result["workspace"], ws.id)
                self.assertGreater(result["bytes"], 0)
                self.assertGreater(result["files"], 0)
                digest = result["sha256"]
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                with patch.object(cli, "_workspace", side_effect=AssertionError):
                    for args in (["verify", folder], ["restore", folder, into]):
                        self.command(*args, "--expect", "0" * 64, "--json", code=2)
                        self.assertFalse(into.exists())
                        checked = json.loads(self.command(*args, "--expect", digest, "--json"))
                        self.assertEqual(checked, result)
                self.assertEqual(registry.entries(), [])
                restored = workspace.open_workspace(into)
                self.assertEqual(sources.load_meta(restored, sid)["fences"], [fence_for_index(ws.profile)])

    def test_printed_steps_handle_spaces_and_apostrophes(self):
        ws = workspace.init(self.base / "case", PROFILES[0])
        folder = self.base / "today's copy"
        into = self.base / "restored case"
        made = self.command("create", folder, "-w", ws.root)
        self.assertIn("unencrypted", made)
        verify = shlex.split(made.splitlines()[-1])
        self.assertEqual(verify[:5], ["collator", "backup", "verify", str(folder), "--expect"])
        self.assertIn(verify[-1], self.command(*verify[2:]))
        restored = self.command("restore", folder, into)
        self.assertIn("No expected SHA-256", restored)
        self.assertEqual(shlex.split(restored.splitlines()[-1]), ["collator", "workspaces", "add", str(into)])
        self.assertEqual(registry.entries(), [])
