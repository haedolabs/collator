"""Local reference intake and ranking on invented raster fields only."""
import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, image_references as refs
from test_media import picture


class ImageReferencesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.library = self.folder / "library"
        self.manifest = self.folder / "sources.jsonl"
        self.values = {}
        for i, value in enumerate([2, 5, 5, 11, 0]):
            path = picture(self.folder / f"{i}.png", color=(30 * i, 75, 105))
            self.values[hashlib.sha256(path.read_bytes()).hexdigest()] = value

    def row(self, i, **extra):
        return {"collection": "Fields", "item_id": str(i), "path": f"{i}.png", "modality": "histology",
                "labels": [f"Published field {i}"], "source_url": f"https://publisher.invalid/fields/{i}",
                "license": "Example license", "credit": "Field collection", **extra}

    def write(self, *rows):
        self.manifest.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return self.manifest

    def mocked(self):
        def describe(crops, profile, *, keep):
            self.assertFalse(keep)
            return [array("f", [self.values[sha]]) + array("f", [0]) * (refs.DIMS - 1)
                    for path, sha, box, turn, cache in crops]

        info = patch.object(refs.visual, "info", return_value={"width": 96, "height": 64})
        desc = patch.object(refs.visual, "describe", side_effect=describe)
        info.start()
        self.addCleanup(info.stop)
        self.addCleanup(desc.stop)
        return desc.start()

    def test_dedup_all_credits_modality_and_exact_ties(self):
        describe = self.mocked()
        first = self.row(0, case_id="field-set", body_sites=["site A"], stain="invented stain",
                         magnification=20, label_basis="Publisher differential", label_weights={"Published field 0": 0.8})
        mirror = self.row(0, collection="Archive", item_id="mirror", credit="Archive credit", labels=["Archive tag"])
        self.write(first, mirror, self.row(0, modality="clinical", collection="Clinical"), self.row(1), self.row(2))
        result = refs.import_manifest(self.library, self.manifest)
        self.assertEqual(result, {"added": 5, "rows": 5, "new_assets": 3, "unchanged": 0})
        self.assertEqual(len(describe.call_args.args[0]), 3)
        self.assertEqual(refs.import_manifest(self.library, self.manifest)["unchanged"], 5)
        self.assertEqual(describe.call_count, 1)
        s = refs.status(self.library)
        self.assertEqual((s["items"], s["distinct_assets"]), (5, 3))
        self.assertEqual(s["by_modality"]["histology"], {"items": 4, "distinct_assets": 3})
        self.assertEqual(s["by_collection"]["Archive"]["items"], 1)
        queries = [{"path": self.folder / "4.png"}, {"path": self.folder / "0.png", "box": [0, 0, 0.5, 0.5]}]
        a, b = refs.search_many(self.library, iter(queries), "histology", limit=3)
        self.assertEqual(describe.call_count, 2)
        self.assertEqual(len(describe.call_args.args[0]), 2)
        self.assertEqual(a["compared_assets"], 3)
        hits = a["matches"]
        self.assertEqual([(m["rank"], m["distance"]) for m in hits], [(1, 2), (2, 5), (3, 5)])
        self.assertLess(hits[1]["sha256"], hits[2]["sha256"])
        self.assertEqual(hits[0]["sources"], [{k: v for k, v in r.items() if k != "path"} for r in [mirror, first]])
        self.assertEqual(b["compared_assets"], 2)
        for hit in b["matches"]:
            self.assertNotEqual(hit["sha256"], hits[0]["sha256"])
        self.assertEqual(refs.search(self.library, queries[0]["path"], "histology", 2)["matches"], hits[:2])
        clinical = refs.search(self.library, queries[0]["path"], "clinical")
        self.assertEqual([r["collection"] for r in clinical["matches"][0]["sources"]], ["Clinical"])
        self.assertEqual(refs.search(self.library, queries[0]["path"], "dermoscopy")["matches"], [])
        self.assertFalse(any(self.folder.glob("*.f32")))

    def test_the_matrix_ranks_exactly_as_the_scan_of_every_vector(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("NumPy is optional")
        import random

        rng = random.Random(5)
        vectors = {}
        for i in range(40):
            path = picture(self.folder / f"many-{i}.png", color=(6 * i, 40 + i, 200 - 3 * i))
            # few distinct values, so many distances tie exactly and the fingerprint decides their order
            vectors[hashlib.sha256(path.read_bytes()).hexdigest()] = array(
                "f", [rng.choice([0.0, 0.5, 1.0, 1.5]) for _ in range(6)]) + array("f", [0]) * (refs.DIMS - 6)

        def describe(crops, profile, *, keep):
            return [vectors[sha] for path, sha, box, turn, cache in crops]

        with patch.object(refs.visual, "info", return_value={"width": 96, "height": 64}), \
                patch.object(refs.visual, "describe", side_effect=describe):
            refs.import_manifest(self.library, self.write(*(dict(self.row(i), path=f"many-{i}.png") for i in range(40))))
        with refs._database(self.library) as db:
            queries = [(sha, tuple(vector)) for sha, vector in list(vectors.items())[:12]]  # each is in the library
            queries += [(None, tuple(rng.choice([0.0, 0.5, 1.0]) for _ in range(refs.DIMS))) for _ in range(12)]
            library = refs._Library(numpy, db, "histology", (None, None))
            for extra in (refs.EXTRA, 0):  # with no spare candidates, ties at the edge send queries to the full scan
                with patch.object(refs, "EXTRA", extra):
                    for limit in (1, 3, 10, 50):
                        self.assertEqual([refs._matrix_neighbors(library, own, query, limit) for own, query in queries],
                                         refs._scan_neighbors(db, queries, "histology", limit, (None, None)))

    def test_conflict_rolls_back_and_retry_reuses_only_complete_batches(self):
        describe = self.mocked()
        self.write(self.row(0), self.row(1))
        with patch.object(refs, "BATCH", 1):
            original = describe.side_effect

            def interrupt(crops, profile, *, keep):
                if describe.call_count == 2:
                    raise KeyboardInterrupt()
                return original(crops, profile, keep=keep)

            describe.side_effect = interrupt
            with self.assertRaises(KeyboardInterrupt):
                refs.import_manifest(self.library, self.manifest)
            self.assertEqual(refs.status(self.library)["items"], 1)
            describe.side_effect = original
            self.assertEqual(refs.import_manifest(self.library, self.manifest)["unchanged"], 1)
        for bad in [self.row(1, credit="Changed credit"), self.row(2, item_id="1")]:
            with self.subTest(bad=bad):
                self.write(self.row(3), bad)
                with self.assertRaisesRegex(CollatorError, "different bytes or provenance"):
                    refs.import_manifest(self.library, self.manifest)
                self.assertEqual(refs.status(self.library)["items"], 2)
                self.assertEqual(len(list(self.library.glob("originals/*/*"))), 2)

    def test_filtered_histology_ranks_digests_and_reports_only_matching_sources(self):
        self.mocked()
        self.write(self.row(0), self.row(1, stain="IHC"), self.row(2, stain=" H&E ", slide_id="Slide-A", tile_xy=[0, 9]),
                   self.row(2, collection="Mirror", stain="h&e"), self.row(2, collection="Other", stain="IHC"),
                   self.row(2, collection="Undeclared"), self.row(3, stain="Unknown"))
        refs.import_manifest(self.library, self.manifest)
        query = self.folder / "4.png"
        whole = refs.search(self.library, query, "histology")
        self.assertIsNone(whole["stain"])
        self.assertEqual(whole["compared_assets"], 4)
        self.assertEqual(whole["matches"][0]["item_id"], "0")

        selected, same = refs.search_many(self.library, [{"path": query}, {"path": self.folder / "2.png"}],
                                          "histology", 1, stain="  h&E ")
        self.assertEqual(selected, refs.search(self.library, query, "histology", 1, stain="h&E"))
        self.assertEqual((selected["stain"], selected["compared_assets"]), ("h&E", 1))
        hit, = selected["matches"]
        self.assertEqual((hit["item_id"], hit["rank"], hit["distance"]), ("2", 1, 5))
        self.assertEqual([(s["collection"], s["stain"]) for s in hit["sources"]], [("Fields", " H&E "), ("Mirror", "h&e")])
        self.assertEqual((hit["slide_id"], hit["tile_xy"]), ("Slide-A", [0, 9]))
        self.assertEqual((same["compared_assets"], same["matches"]), (0, []))

        ihc = refs.search(self.library, query, "histology", stain="ihc")
        self.assertEqual(ihc["compared_assets"], 2)
        self.assertEqual(sorted((m["collection"], m["item_id"]) for m in ihc["matches"]), [("Fields", "1"), ("Other", "2")])
        self.assertTrue(all(len(m["sources"]) == 1 for m in ihc["matches"]))
        unknown = refs.search(self.library, query, "histology", stain="unknown")
        self.assertEqual([m["item_id"] for m in unknown["matches"]], ["3"])
        self.assertEqual(refs.search(self.library, query, "histology", stain="H&")["matches"], [])
        for modality, stain in [("clinical", "H&E"), ("dermoscopy", "IHC"), ("histology", "  "), ("histology", 2)]:
            with self.subTest(modality=modality, stain=stain), self.assertRaises(CollatorError):
                refs.search(self.library, query, modality, stain=stain)

    def test_lesion_and_source_relative_day_round_trip_and_validation(self):
        self.mocked()
        self.write(self.row(0, modality="dermoscopy", lesion_id="Example-L", acquisition_day=0),
                   self.row(1, modality="dermoscopy", lesion_id="Example-L", acquisition_day=30))
        refs.import_manifest(self.library, self.manifest)
        matches = refs.search(self.library, self.folder / "4.png", "dermoscopy")["matches"]
        self.assertEqual([(m["lesion_id"], m["acquisition_day"]) for m in matches], [("Example-L", 0), ("Example-L", 30)])
        for fields in [{"lesion_id": "a" * 121}, {"slide_id": ""}, {"acquisition_day": True}, {"acquisition_day": -1},
                       {"acquisition_day": "2026-01-01"}, {"acquisition_day": 0.5}, {"tile_xy": [2]},
                        {"tile_xy": [0, False]}, {"tile_xy": [0, -1]}, {"slide_sha256": "short"},
                        {"microns_per_pixel": [-1, 2]}, {"level_downsample": 0.5}, {"pyramid_level": True},
                        {"inpainted": "FALSE"}]:
            self.write(self.row(2, **fields))
            with self.subTest(fields=fields), self.assertRaisesRegex(CollatorError, "line 1"):
                refs.import_manifest(self.library, self.manifest)

    def test_label_filter_applies_to_each_credit_before_ranking(self):
        self.mocked()
        self.write(self.row(1, labels=["Stripes"]), self.row(1, collection="Mirror", labels=["Dots"]),
                   self.row(0, labels=[]), self.row(2, labels=[" stripes "], stain="H&E"),
                   self.row(3, labels=["Stripes"], modality="clinical"))
        refs.import_manifest(self.library, self.manifest)
        query = self.folder / "4.png"
        result = refs.search(self.library, query, "histology", label=" stripes ")
        self.assertEqual((result["label"], result["compared_assets"]), ("stripes", 2))
        self.assertTrue(all(len(hit["sources"]) == 1 and hit["collection"] == "Fields" for hit in result["matches"]))
        self.assertEqual(refs.search(self.library, query, "histology", label="stripes", stain="H&E")["compared_assets"], 1)

    def test_restart_after_concurrent_imports(self):
        describe = self.mocked()
        self.write(self.row(0), self.row(1))
        with ThreadPoolExecutor(max_workers=2) as threads:
            results = list(threads.map(lambda _: refs.import_manifest(self.library, self.manifest), range(2)))
        self.assertEqual(sorted(run["added"] for run in results), [0, 2])
        self.assertEqual(describe.call_count, 1)
        self.assertEqual(refs.status(self.library)["distinct_assets"], 2)

    def test_failed_publication_restarts_without_partial_originals(self):
        self.mocked()
        self.write(self.row(0), self.row(1))
        link = refs.os.link
        with patch.object(refs.os, "link") as publish:
            def stop_second(src, dst):
                if publish.call_count == 2:
                    raise KeyboardInterrupt()
                link(src, dst)

            publish.side_effect = stop_second
            with self.assertRaises(KeyboardInterrupt):
                refs.import_manifest(self.library, self.manifest)
        self.assertEqual(refs.status(self.library)["distinct_assets"], 0)
        self.assertEqual(list(self.library.glob("originals/*/*")), [])
        self.assertEqual(refs.import_manifest(self.library, self.manifest)["new_assets"], 2)

    def test_verify_distinguishes_missing_and_changed_bytes_from_invalid_descriptors(self):
        self.mocked()
        self.write(self.row(0), self.row(1), self.row(2))
        refs.import_manifest(self.library, self.manifest)
        missing, changed, vector = sorted(self.library.glob("originals/*/*"))
        missing.unlink()
        changed.chmod(0o600)
        changed.write_bytes(b"different pixels")
        with closing(sqlite3.connect(self.library / refs.DB_NAME)) as db, db:
            db.execute("UPDATE assets SET seal='' WHERE sha=?", (vector.name,))
        self.assertEqual(refs.status(self.library)["items"], 3)
        self.assertEqual(refs.status(self.library, verify=True)["verification"],
                         {"checked_assets": 3, "missing_originals": 1, "unreadable_or_changed_originals": 1, "invalid_vectors": 1})

    def test_invalid_rows_paths_and_query_digest(self):
        self.mocked()
        self.write(self.row(0))
        refs.import_manifest(self.library, self.manifest)
        with tempfile.TemporaryDirectory() as other:
            escaped = picture(Path(other) / "escaped.png")
            link = self.folder / "linked.png"
            link.symlink_to(escaped)
            nested = self.folder / "private"
            nested.mkdir()
            (nested / "workspace.json").write_text("{}")
            picture(nested / "photo.png")
            bad_rows = [self.row(1, path=str(escaped)), self.row(1, path="linked.png"),
                        self.row(1, path=str(nested / "photo.png")), self.row(1, path="https://publisher.invalid/file.png"),
                        self.row(1, label_weights={"a": float("nan")}), self.row(1, label_weights={"a": -1}),
                        self.row(1, labels="tag"), self.row(1, source_url="file:///private"), self.row(1, modality="other")]
            for row in bad_rows:
                with self.subTest(row=row):
                    self.write(row)
                    with self.assertRaisesRegex(CollatorError, "line 1"):
                        refs.import_manifest(self.library, self.manifest)
        for data in [b"\xff", b'{"item_id":"x","item_id":"y"}', b'[', b' ' * 262145]:
            self.manifest.write_bytes(data)
            with self.assertRaisesRegex(CollatorError, "line 1"):
                refs.import_manifest(self.library, self.manifest)
        for args in [{"query_sha256": "0" * 64}, {"box": [0, 0, 2, 1]}, {"limit": 101}, {"limit": True}]:
            with self.assertRaises(CollatorError):
                refs.search(self.library, self.folder / "0.png", "histology", **args)
        self.assertEqual(refs.status(self.library)["items"], 1)

    def test_corrupt_original_vector_provenance_and_incompatible_method(self):
        self.mocked()
        self.write(self.row(0))
        refs.import_manifest(self.library, self.manifest)
        target, = self.library.glob("originals/*/*")
        data = target.read_bytes()
        self.assertEqual(target.name, hashlib.sha256(data).hexdigest())
        target.chmod(0o600)
        target.write_bytes(b"changed")
        query = self.folder / "4.png"
        with self.assertRaisesRegex(CollatorError, "corrupt reference original"):
            refs.search(self.library, query, "histology")
        with self.assertRaises(CollatorError):
            refs.import_manifest(self.library, self.manifest)
        target.write_bytes(data)
        with closing(sqlite3.connect(self.library / refs.DB_NAME)) as db, db:
            db.execute("UPDATE items SET provenance='{}'")
            db.commit()
            with self.assertRaisesRegex(CollatorError, "provenance"):
                refs.search(self.library, query, "histology")
            db.execute("UPDATE assets SET vector=zeroblob(?)", (refs.DIMS * 4,))
            db.commit()
            with self.assertRaisesRegex(CollatorError, "Corrupt reference feature"):
                refs.search(self.library, query, "histology")
            db.execute("UPDATE format SET method='other'")
        with self.assertRaisesRegex(CollatorError, "Incompatible"):
            refs.status(self.library)

    @unittest.skipUnless(sys.platform == "darwin", "Vision needs macOS")
    def test_native_vectors_and_private_crop(self):
        self.write(self.row(0), self.row(2))
        refs.import_manifest(self.library, self.manifest)
        query = self.folder / "3.png"
        before = {p.relative_to(self.library): p.stat().st_mtime_ns for p in self.library.rglob("*") if p.is_file()}
        result = refs.search(self.library, query, "histology", box=[0, 0, 0.75, 0.75])
        matches = result["matches"]
        self.assertEqual([m["rank"] for m in matches], [1, 2])
        self.assertLessEqual(0, matches[0]["distance"])
        self.assertLessEqual(matches[0]["distance"], matches[1]["distance"])
        self.assertEqual(before, {p.relative_to(self.library): p.stat().st_mtime_ns
                                  for p in self.library.rglob("*") if p.is_file()})
        self.assertEqual(result, refs.search(self.library, query, "histology", box=[0, 0, 0.75, 0.75]))
