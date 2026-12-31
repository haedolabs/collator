"""The page lists an engine's usable add-ons independently of the workspace's packages."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _helpers import GROWTH_RINGS, PROFILES, TempCache
from collator import addons, packages, page_modules, workspace


class ModuleTests(unittest.TestCase):
    def test_addons_and_workspace_packages_are_independent(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            addons.add(GROWTH_RINGS)
            (root / "canopy").mkdir()
            (root / "canopy" / "__init__.py").write_text("raise AssertionError()")
            (root / "addon.json").write_text(json.dumps({
                "schema_version": 1, "id": "canopy", "name": "Canopy", "version": "1.0.0",
                "module": "canopy", "collator": "0.42.0", "addons": {"growth-rings": "1.2.0"},
            }))
            addons.add(root)
            with patch.object(addons, "load", side_effect=AssertionError):
                rows = page_modules.modules()
            self.assertNotIn(str(root), json.dumps(rows))
            self.assertNotIn(str(GROWTH_RINGS), json.dumps(rows))
            rings, canopy = rows
            self.assertEqual(rings["title"], "Growth Rings")
            self.assertEqual([c["name"] for c in rings["commands"]], ["rings", "media rings"])
            self.assertEqual(canopy["commands"], [])
            self.assertEqual(canopy["requires"], ["growth-rings"])
            for profile in PROFILES:
                with self.subTest(profile=profile):
                    ws = workspace.init(root / profile, profile)
                    packages.install(ws, GROWTH_RINGS / "packages" / "plots", "Chart a plot")
                    self.assertEqual(page_modules.modules(), rows)
                    packages.remove(ws, "plots", "Finish the chart")
                    self.assertEqual(page_modules.modules(), rows)
            addons.remove("growth-rings")
            self.assertEqual(page_modules.modules(), [])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_cards_select_one_or_all_and_show_only_safe_help_commands(self):
        from test_page_lapse import scripted

        got = scripted("", (), page_modules.SCRIPT + """
            const el = (tag, cls, text) => ({tag, text, append(...nodes) { seen.push(...nodes); }});
            let seen;
            const cards = [{id: "tree", title: "<Tree>", requires: [], commands: [
              {name: "rings", help: "Count"}, {name: "media rings", help: "See"}, {name: "rings; exit", help: "Bad"}]},
              {id: "leaf", title: "Leaf", requires: ["tree"], commands: []}];
            function show(id) {
              seen = []; appendModules(el(), cards, id);
              return seen.filter(n => n.tag === "h3" || n.tag === "code").map(n => n.text);
            }
            const all = show(), one = show("leaf"), missing = show("gone");
            JSON.stringify([all, one, missing, seen[0].text.includes("unavailable")]);
        """)
        self.assertEqual(got, [["<Tree>", "collator rings --help", "collator media rings --help", "Leaf"],
                               ["Leaf"], [], True])
