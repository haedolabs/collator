"""Sort invented private photos by their public references without adding labels to the record."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ROOT, CollatorError, cli, image_references, media, packages, reference_queries, workspace
from _helpers import TempCache
from test_follicle_detector import _png


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class ReferenceQueryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.ws = workspace.init(self.root / "private", "basic")
        self.library = self.root / "library"
        self.source = _png(self.root / "pattern.png", dots=[(60, 50, 6, 20), (95, 50, 4, 35)])

    def command(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([*map(str, args), "--json"]), 0, out.getvalue())
        return json.loads(out.getvalue())

    def test_import_then_sort_without_creating_a_private_observation(self):
        example = _png(self.root / "example.png", dots=[(63, 51, 6, 20), (94, 50, 4, 35)])
        row = {"collection": "Illustrated examples", "item_id": "pattern-1", "path": example.name, "modality": "clinical",
               "credit": "Example collection", "license": "CC0-1.0", "source_url": "https://example.org/pattern-1",
               "labels": ["paired dots"], "label_basis": "publisher illustration"}
        manifest = self.root / "examples.jsonl"
        manifest.write_text(json.dumps(row) + "\n")
        self.command("references", "import", manifest, "--library", self.library)
        args = ["media", "add", self.source, "--subject", "panel", "--text", "skip", "--modality", "clinical",
                "--references", self.library, "--spots", "1", "-w", self.ws.root]
        result = self.command(*args)
        sid = result["captures"][0]["source_id"]
        reports = result["references"]
        self.assertGreaterEqual(len(reports["queries"]), 2)
        for i, q in enumerate(reports["queries"]):
            self.assertEqual(q["locator"], sid + "#image")
            self.assertEqual(q["spot_index"], None if i == 0 else 0)
            item, = q["matches"][0]["sources"]
            self.assertEqual((item["item_id"], item["labels"], item["source_url"]),
                             (row["item_id"], row["labels"], row["source_url"]))
        self.assertEqual(reports["by_reference_label"], [{"modality": "clinical", "collection": row["collection"],
                                                         "publisher_label": "paired dots", "query_indexes": [0, 1]}])
        previous = self.ws.records_log.read_bytes()
        again = self.command("media", "references", sid, "--spots", "1", "--library", self.library, "-w", self.ws.root)
        self.assertEqual(again["by_reference_label"], reports["by_reference_label"])
        self.assertEqual(self.ws.records_log.read_bytes(), previous)
        self.assertEqual(media.dataset(self.ws, include_drafts=True, export=False)["observations"], [])

    def test_modality_and_material_exclusions_precede_pixel_search(self):
        from collator import image_references

        r = media.add(self.ws, [self.source], "panel", text="skip")
        sid = r["captures"][0]["source_id"]
        with patch.object(image_references, "search_many", side_effect=AssertionError("ineligible view")):
            unknown = reference_queries.rank(self.ws, self.library, [sid])
            self.assertEqual(unknown["skipped"][0]["reason"], "Acquisition modality unknown.")
            media.add(self.ws, [self.source], "panel", text="skip", modality="histology")
            self.assertFalse(reference_queries.rank(self.ws, self.library, [sid], modality="clinical")["queries"])
            media.review(self.ws, sid + "#image", {"region": "material", "level": "region"}, "reviewed", "detached specimen")
            self.assertFalse(reference_queries.rank(self.ws, self.library, [sid])["queries"])

    def test_public_library_cannot_be_inside_a_private_workspace_or_repository(self):
        with self.assertRaises(CollatorError):
            reference_queries.public_path(self.ws.root / "library")
        repo = self.root / "repo"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: elsewhere")
        link = self.root / "link"
        link.symlink_to(repo)
        with self.assertRaises(CollatorError):
            reference_queries.public_path(link / "images")

    def test_dermatology_uses_an_installed_library_at_intake_and_keeps_reference_labels_separate(self):
        example = _png(self.root / "control.png", dots=[(67, 42, 8, 34)])
        row = {"collection": "Examples", "item_id": "control", "path": example.name, "modality": "clinical",
               "credit": "Example publisher", "license": "CC0", "source_url": "https://example.org/control",
               "labels": ["Illustrated pattern"], "body_sites": ["Illustrated region"]}
        manifest = self.root / "control.jsonl"
        manifest.write_text(json.dumps(row))
        self.command("references", "import", manifest)
        packages.install(self.ws, ROOT / "packages" / "dermatology")
        args = ["media", "add", self.source, "--subject", "study", "--package", "dermatology",
                "--modality", "clinical", "-w", self.ws.root]
        with patch.object(image_references, "search_many", side_effect=AssertionError("local fence was closed")):
            result = self.command(*args)
            self.assertEqual(result["references"]["withheld_or_unavailable"], 1)
        workspace.set_fence_policy(self.ws.root, "private", ["ai", "export", "index"])
        sorted_photos = self.command(*args)["references"]
        self.assertTrue(any(q["spot_index"] is not None for q in sorted_photos["queries"]))
        whole, = self.command(*args, "--spots", "0")["references"]["queries"]
        self.assertIsNone(whole["spot_index"])
        self.assertEqual(sorted_photos["by_reference_site"][0]["publisher_site"], "Illustrated region")
        filtered = self.command("media", "references", "--label", "illustrated PATTERN", "-w", self.ws.root)
        self.assertEqual(filtered["queries"][0]["matches"][0]["item_id"], "control")
        self.assertFalse(media.dataset(self.ws, include_drafts=True, export=False)["observations"])
