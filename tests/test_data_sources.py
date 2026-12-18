"""Reference editions are read-only and shared; workspace evidence and plugins have their own lifecycles."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, data_sources as D, packages, registry, workspace as W
from collator.page import App
from _helpers import PROFILES, TempCache


def edition(folder):
    folder.mkdir()
    body = b"Three rings mark the sample.\n"
    (folder / "sample.txt").write_bytes(body)
    file = {"path": "sample.txt", "sha256": hashlib.sha256(body).hexdigest()}
    manifest = {"format": 1, "collection": "field-guide", "edition": "1",
                "items": [{"citation": "Plate 7", "title": "Growth rings", "original": file, "text": file},
                          {"title": "Introduction", "original": file, "text": file}]}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return manifest


class DataSourceTests(unittest.TestCase):
    def test_browse_past_the_first_page_and_use_the_workspace_query_syntax(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "guide"
            manifest = edition(folder)
            manifest["items"] *= 20
            (folder / "manifest.json").write_text(json.dumps(manifest))
            page = App()
            key = page.reference_add({"path": str(folder)})["id"]
            first = page.reference_find({"id": key})
            last = page.reference_find({"id": key, "offset": first["next"]})
            self.assertEqual([r["entry"] for r in first["hits"] + last["hits"]], list(range(1, 41)))
            self.assertIsNone(last["next"])
            self.assertTrue(D.search(key, '"rings mark" sampl*'))
            self.assertFalse(D.search(key, '"mark rings"'))

    def test_unfiltered_browse_excerpt_uses_body_and_match_still_uses_snippets(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "guide"
            manifest = edition(folder)
            words = ("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
                     "seventeen eighteen nineteen twenty twentyone twentytwo twentythree")
            body = (words + "\n").encode()
            (folder / "sample.txt").write_bytes(body)
            digest = hashlib.sha256(body).hexdigest()
            for item in manifest["items"]:
                item["original"]["sha256"] = digest
                item["text"]["sha256"] = digest
            (folder / "manifest.json").write_text(json.dumps(manifest))
            ref = D.register(folder)
            expected = " ".join(words.split()[:22]) + "…"
            self.assertEqual(D.search(ref["id"], "")[0]["excerpt"], expected)
            self.assertIn("twentythree", D.search(ref["id"], "twentythree")[0]["excerpt"])

    def test_a_search_checks_only_the_files_its_hits_come_from(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "guide"
            manifest = edition(folder)
            items = []
            for name in ("walnut", "cedar", "maple"):
                body = f"The {name} marks the sample.\n".encode()
                (folder / f"{name}.txt").write_bytes(body)
                file = {**manifest["items"][0]["text"], "path": f"{name}.txt", "sha256": hashlib.sha256(body).hexdigest()}
                items.append({**manifest["items"][0], "citation": name.title(), "title": name.title(), "original": file, "text": file})
            (folder / "manifest.json").write_text(json.dumps({**manifest, "items": items}))
            key = D.register(folder)["id"]
            with patch.object(D, "sha256_file", wraps=D.sha256_file) as hashed:
                self.assertEqual([h["title"] for h in D.search(key, "cedar")], ["Cedar"])
                self.assertEqual([call.args[0].name for call in hashed.call_args_list], ["cedar.txt"])
            (folder / "maple.txt").write_text("A different sample.")
            self.assertEqual([h["title"] for h in D.search(key, "cedar")], ["Cedar"])
            for query in ("maple", "sample", ""):
                with self.subTest(query=query), self.assertRaisesRegex(CollatorError, "fingerprint: maple.txt"):
                    D.search(key, query)

    def test_catalog_before_selection_and_separate_workspace_search_and_plugins(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "guide"
            edition(folder)
            before = {p.name: p.read_bytes() for p in folder.iterdir()}
            shell = App(hub_app=True)
            key = shell.reference_add({"path": str(folder)})["id"]
            self.assertEqual(shell.references(None)["editions"][0]["count"], 2)
            self.assertEqual(shell.state(None)["workspaces"], [])
            self.assertEqual({p["id"] for p in shell.plugins(None)["plugins"]},
                             {"accounting", "amazon-order-records", "american-express-statements", "apple-card-statements",
                               "bank-of-america-statements", "cash-app-statements", "chase-amazon-rewards-statements",
                               "chase-checking-statements", "chase-prime-visa-statements", "check-images", "citi-simplicity-statements",
                               "coinbase-statements", "dermatology", "divorce-finance", "financial-chronology",
                               "forbright-statements", "paypal-statements", "rocket-mortgage-statements", "schwab-statements",
                               "statement-ledger", "td-ameritrade-statements", "usbank-statements", "venmo-statements", "voya-retirement-statements",
                               "wells-fargo-statements", "xerox-payroll"})
            with self.assertRaises(CollatorError):
                shell.open({"path": str(folder), "tab": True})
            for profile in PROFILES:
                ws = W.init(root / profile, profile)
                registry.register(ws)
                view = shell.for_view(registry.view_id(ws.root))
                self.assertEqual(view.reference_find({"q": "rings"})["editions"], [])
                view.reference_select({"id": key, "attach": True})
                self.assertEqual(view.reference_find({"q": "rings"})["editions"][0]["source"], key)
                hit = view.reference_find({"id": key, "q": "Plate 7"})["hits"][0]
                self.assertEqual(view.reference_read({"id": key, "entry": hit["entry"]})["text"], before["sample.txt"].decode())
                self.assertEqual(view.status(None)["sources"], 0)
                self.assertEqual(packages.installed(ws), [])
                view.plugin_select({"id": "dermatology", "install": True})
                self.assertEqual([p["id"] for p in view.plugins(None)["plugins"] if p["installed"]], ["dermatology"])
                view.reference_select({"id": key, "attach": False})
                self.assertEqual(view.reference_find({"q": "rings"})["editions"], [])
                self.assertEqual(len(packages.installed(ws)), 1)
                view.plugin_select({"id": "dermatology", "install": False})
            self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, before)
            self.assertNotIn(str(folder), [r["root"] for r in registry.entries()])

    def test_exact_edition_survives_relocation_and_index_loss_but_rejects_a_substitution(self):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "guide"
            manifest = edition(folder)
            ref = D.register(folder)
            ws = W.init(root / "study", PROFILES[1])
            D.select(ws, ref["id"], True)
            moved = folder.rename(root / "moved")
            self.assertIn("error", D.search_selected(ws, "rings")[0])
            D.register(moved)
            D._index_path(ref).unlink()
            self.assertEqual(D.search_selected(ws, "Growth rings")[0]["hits"][0]["entry"], 1)
            (moved / "sample.txt").write_text("A different sample.")
            with self.assertRaisesRegex(CollatorError, "fingerprint"):
                D.read(ref["id"], 1)
            with self.assertRaisesRegex(CollatorError, "fingerprint"):
                D.search(ref["id"], "rings")  # the cached index must not serve the old edition's text
            (moved / "sample.txt").write_bytes(b"Three rings mark the sample.\n")
            manifest["name"] = "Changed edition"
            (moved / "manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(CollatorError, "different manifest"):
                D.register(moved)
            with self.assertRaisesRegex(CollatorError, "changed"):
                D.search(ref["id"], "rings")
