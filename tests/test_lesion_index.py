"""The lesion print index on an invented library: what it prints, resuming, sealing, and ranking."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from array import array
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, image_references as refs, lesion_index, lesion_prints
from test_media import picture


class FakeMetric:
    """Keeps the first two values of a pooled print, so a test can place prints where it wants them."""
    def project(self, pooled):
        return array("f", pooled[:2])

    def project_many(self, pooled):
        return [self.project(p) for p in pooled]


class LesionIndexTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.library = self.folder / "library"
        self.place = {}
        rows = []
        for i, (modality, x) in enumerate([("dermoscopy", 0), ("dermoscopy", 3), ("dermoscopy", 10),
                                          ("clinical", 1), ("histology", 2)]):
            path = picture(self.folder / f"{i}.png", color=(40 * i, 80, 120))
            self.place[hashlib.sha256(path.read_bytes()).hexdigest()] = x
            rows.append({"collection": "Invented", "item_id": str(i), "path": f"{i}.png", "modality": modality,
                         "labels": [], "source_url": f"https://publisher.invalid/{i}", "license": "Example license",
                         "credit": "Invented collection"})
        manifest = self.folder / "sources.jsonl"
        manifest.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        with patch.object(refs.visual, "info", return_value={"width": 96, "height": 64}), \
                patch.object(refs.visual, "describe", side_effect=lambda crops, profile, *, keep: [
                    array("f", [0]) * refs.DIMS for _ in crops]):
            refs.import_manifest(self.library, manifest)
        self.described = []

        def pooled(paths, jobs=4):
            out = []
            for path in paths:
                sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
                self.described.append(sha)
                out.append([float(self.place[sha]), 0.0] + [0.0] * (lesion_index.POOLED_DIMS - 2))
            return out

        for target, value in ((lesion_prints, "pooled"), (lesion_prints, "Metric")):
            stub = patch.object(target, value, side_effect=pooled) if value == "pooled" else \
                patch.object(target, value, return_value=FakeMetric())
            stub.start()
            self.addCleanup(stub.stop)

    def test_prints_skin_images_once_and_resumes(self):
        first = lesion_index.index(self.library)
        self.assertEqual((first["skin_images"], first["pooled"], first["projected"]), (4, 4, 4))
        self.assertEqual(len(self.described), 4)
        second = lesion_index.index(self.library)
        self.assertEqual((second["described_now"], second["projected_now"]), (0, 0))
        self.assertEqual(len(self.described), 4)

    def test_a_changed_print_is_refused(self):
        lesion_index.index(self.library)
        with closing(sqlite3.connect(self.library / lesion_index.DB_NAME)) as db:
            sha, = db.execute("SELECT sha FROM projected LIMIT 1").fetchone()
            db.execute("UPDATE projected SET vector=? WHERE sha=?", (array("f", [9, 9]).tobytes(), sha))
            db.commit()
        with self.assertRaises(CollatorError):
            lesion_index.vectors(self.library)

    def test_search_ranks_by_distance_within_the_modality(self):
        lesion_index.index(self.library)
        query = picture(self.folder / "query.png", color=(1, 2, 3))
        self.place[hashlib.sha256(query.read_bytes()).hexdigest()] = 4
        with patch.object(lesion_prints, "describe", side_effect=lambda paths: [array("f", [4.0, 0.0])]):
            result = lesion_index.search(self.library, query, "dermoscopy", limit=2)
        self.assertEqual([m["item_id"] for m in result["matches"]], ["1", "0"])
        self.assertEqual(result["compared_assets"], 3)

    def test_needs_an_index_before_searching(self):
        with self.assertRaises(CollatorError):
            lesion_index.vectors(self.library)


if __name__ == "__main__":
    unittest.main()
