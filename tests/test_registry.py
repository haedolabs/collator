"""The durable picker is shared with independent command-line processes."""
import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from collator import ROOT, registry, workspace as W
from _helpers import PROFILES, TempCache


class RegistryTests(unittest.TestCase):
    def test_old_recents_concurrent_agents_and_cli_creation_share_one_picker(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old = W.init(base / "old", PROFILES[0], "Old case")
            config = registry.config_dir()
            config.mkdir(parents=True, exist_ok=True)
            (config / "recent.json").write_text(json.dumps([str(old.root)]))
            self.assertEqual(registry.entries()[0]["name"], "Old case")

            def cli(*args, check=True):
                return subprocess.run([ROOT / "bin/collator", *args], capture_output=True, text=True, check=check)

            created = base / "new folder"
            cli("init", created, "--profile", PROFILES[1], "--name", "New study")
            alias = base / "other name"
            alias.symlink_to(created, target_is_directory=True)
            self.assertEqual(json.loads(cli("workspaces", "add", alias, "--json").stdout)["root"], str(created.resolve()))
            self.assertNotEqual(cli("workspaces", "add", base, check=False).returncode, 0)
            copies = [W.init(base / str(i), PROFILES[i % 2]).root for i in range(11)]
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda path: cli("workspaces", "add", path), copies))
            (config / "recent.json").write_text(json.dumps([str(old.root)]))  # an older Collator ran
            rows = json.loads(cli("workspaces", "list", "--json").stdout)
            expected = {str(path) for path in [old.root, created.resolve(), *copies]}
            self.assertEqual({row["root"] for row in rows}, expected)
            self.assertEqual(len(rows), len(expected))
            moved = created.rename(base / "offline")
            self.assertNotIn("New study", [r["name"] for r in registry.entries()])
            registry.register(old)
            moved.rename(created)
            self.assertIn("New study", [r["name"] for r in registry.entries()])
            cli("workspaces", "remove", alias)
            self.assertNotIn(str(created.resolve()), registry._paths())
            self.assertTrue((created / "workspace.json").is_file())
