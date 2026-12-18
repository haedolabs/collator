"""Invented Mendeley listings, rasters, and archives for scalp reference staging."""

import hashlib
import io
import json
from dataclasses import replace
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from zipfile import ZipFile

from collator import CollatorError, image_references, scalp_references as scalp


NORMAL = "mendeley-scalp-normal"
MASKS = "mendeley-hair-masks"
FSD = "mendeley-fsd"
JPEG = b"\xff\xd8\xff" + b"made-up JPG bytes"


def png(width, height, name):
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + struct.pack(">II", width, height) + name


def uid(number):
    return f"00000000-0000-4000-8000-{number:012d}"


class Response(io.BytesIO):
    status = 200

    def __init__(self, data):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}


class ScalpReferencesTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.metadata = {}
        self.transport = {}
        self.calls = []
        patcher = patch.object(scalp.public, "_metadata", side_effect=self.read_metadata)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(scalp.public, "_open", side_effect=self.open_raster)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read_metadata(self, url):
        value = self.metadata[url]
        if isinstance(value, Exception):
            raise value
        return json.dumps(value).encode()

    def open_raster(self, url):
        if url in self.metadata:
            response = Response(self.read_metadata(url))
            rows = self.metadata[url]
            response.headers["Content-Range"] = f"items 0-{len(rows) - 1}/{len(rows)}"
            return response
        self.calls.append(url)
        value = self.transport[url]
        if isinstance(value, Exception):
            raise value
        return Response(value)

    def source(self, collection, count=None):
        source = scalp.COLLECTIONS[collection]
        if count is not None:
            source = replace(source, count=count)
            patcher = patch.dict(scalp.COLLECTIONS, {collection: source})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.metadata[scalp.DATACITE + source.doi] = {"data": {"attributes": {
            "doi": source.doi, "titles": [{"title": "An invented deposit"}], "creators": [{"name": "Example Creator"}],
            "descriptions": [{"description": "CC0 licensed dermoscopic images in this invented example."}],
            "rightsList": [{"rightsUri": scalp.CC_BY + "legalcode"}],
        }}}
        return source

    def listing(self, source, files, folder="root"):
        entries = []
        for number, name, content in files:
            url = f"{scalp.MENDELEY}/public-files/datasets/{source.dataset}/files/{uid(number)}/file_downloaded"
            entries.append({
                "id": uid(number), "filename": name, "status": "COMPLETED",
                "content_details": {"content_type": "image/png" if name.endswith(".png") else "image/jpeg",
                                    "size": len(content), "sha256_hash": hashlib.sha256(content).hexdigest(),
                                    "download_url": url},
            })
            self.transport[url] = content
        location = (f"{scalp.MENDELEY}/public-api/datasets/{source.dataset}/files?"
                    f"folder_id={folder}&version={source.version}&$start=0&$limit=1000")
        self.metadata[location] = entries
        return location

    def pair(self, photo, mask):
        source = self.source(MASKS, 1)
        self.metadata[f"{scalp.MENDELEY}/public-api/datasets/{source.dataset}/folders/{source.version}"] = [
            {"name": "hair_mask", "id": uid(8)}, {"name": "dermoscopic_image", "id": uid(9)},
        ]
        self.listing(source, [(1, "ISIC_0000011.png", photo)], uid(9))
        self.listing(source, [(2, "ISIC_0000011.png", mask)], uid(8))
        return source

    def make_zip(self, collection, entries):
        stage = self.root / collection
        stage.mkdir(exist_ok=True)
        with ZipFile(stage / scalp.ARCHIVE_NAME, "w") as archive:
            for path, data in entries:
                archive.writestr(path, data)

    def test_direct_redirect_is_restricted_and_smaller_retry_keeps_rows(self):
        source = self.source(NORMAL, 2)
        location = self.listing(source, [(1, "First pattern.JPG", JPEG), (2, "Second.jpg", JPEG)])
        endpoint = self.metadata[location][0]["content_details"]["download_url"]
        next_url = f"https://{scalp.FILE_HOST}/{uid(10)}"
        self.transport[endpoint] = HTTPError(endpoint, 302, "", {"Location": next_url}, io.BytesIO())
        self.transport[next_url] = JPEG
        staged = scalp.fetch(NORMAL, self.root, limit=1)
        self.assertEqual((staged["new"], staged["coverage"]["stop_reason"]), (1, "limit"))
        self.assertEqual(self.calls, [endpoint, next_url])
        self.calls.clear()
        expanded = scalp.fetch(NORMAL, self.root)
        self.assertEqual((expanded["new"], expanded["existing"]), (1, 1))
        self.assertEqual(len(self.calls), 1)
        before = expanded["manifest"].read_bytes()
        small = scalp.fetch(NORMAL, self.root, limit=1)
        self.assertEqual(small["coverage"]["retained"], 1)
        self.assertEqual(small["manifest"].read_bytes(), before)
        row = json.loads(before.splitlines()[0])
        self.assertEqual((row["modality"], row["acquisition"], row["license"]), ("dermoscopy", "trichoscopy", scalp.CC_BY))
        self.assertEqual(row["labels"], [])

    def test_pin_filters_invalid_rights_and_rejects_untrusted_redirect(self):
        source = self.source(NORMAL, 1)
        deposit = self.metadata[scalp.DATACITE + source.doi]["data"]["attributes"]
        deposit["rightsList"] = []
        blocked = scalp.fetch(NORMAL, self.root)
        self.assertEqual(blocked["coverage"]["reasons"], {"deposit_rights_or_identity_unverified": 1})
        self.assertFalse(self.calls)
        deposit["rightsList"] = [{"rightsUri": scalp.CC_BY + "legalcode"}]
        location = self.listing(source, [(1, "One.jpg", JPEG)])
        endpoint = self.metadata[location][0]["content_details"]["download_url"]
        self.transport[endpoint] = HTTPError(endpoint, 302, "", {"Location": "https://example.test/asset"}, io.BytesIO())
        blocked = scalp.fetch(NORMAL, self.root)
        self.assertEqual(blocked["coverage"]["reasons"], {"untrusted_publisher_redirect": 1})
        self.assertEqual(self.calls, [endpoint])
        self.assertFalse(blocked["manifest"].read_bytes())

    def test_partial_publisher_metadata_page_cannot_claim_complete_coverage(self):
        source = self.source(NORMAL, 1)
        location = self.listing(source, [(1, "One.jpg", JPEG)])
        response = self.open_raster(location)
        response.headers["Content-Range"] = "items 0-0/2"
        with patch.object(scalp.public, "_open", return_value=response):
            result = scalp.fetch(NORMAL, self.root)
        self.assertTrue(result["partial"])
        self.assertEqual(result["coverage"]["reasons"], {"incomplete_publisher_listing": 1})
        self.assertFalse(result["manifest"].read_bytes())

    def test_archive_pairs_keep_masks_and_overlays_out_of_import(self):
        photo, mask = png(16, 16, b"raster"), png(16, 16, b"binary")
        self.pair(photo, mask)
        name = "ISIC_0000011.png"
        self.make_zip(MASKS, [
            (f"prefix/dermoscopic_image/{name}", photo), (f"prefix/hair_mask/{name}", mask),
            (f"prefix/overlay/{name}", b"overlay ignored"), (f"../hair_mask/{name}", b"traversal ignored"),
        ])
        too_small = scalp.fetch(MASKS, self.root, max_assets=1)
        self.assertEqual(too_small["coverage"]["stop_reason"], "storage_bound")
        self.assertFalse(too_small["manifest"].read_bytes())
        result = scalp.fetch(MASKS, self.root, max_assets=2)
        self.assertEqual((result["new"], result["failed"], result["partial"]), (1, 0, False))
        self.assertEqual(self.calls, [])
        record = json.loads(result["manifest"].read_text())
        audit = json.loads(result["audit"].read_text())
        self.assertEqual(record["source_url"], "https://api.isic-archive.com/images/ISIC_0000011/")
        self.assertEqual(record["labels"], [])
        self.assertEqual(record["license"], scalp.CC0)
        self.assertEqual(audit["hair_mask"]["license"], scalp.CC_BY)
        self.assertEqual(audit["hair_mask"]["local_path"], f"masks/{name}")
        self.assertTrue((result["manifest"].parent / audit["hair_mask"]["local_path"]).is_file())
        library = self.root / "library"
        vector = [1.0] + [0.0] * (image_references.DIMS - 1)
        with patch.object(image_references, "_describe", return_value=[vector]):
            self.assertEqual(image_references.import_manifest(library, result["manifest"])["rows"], 1)
        self.assertEqual(image_references.status(library)["items"], 1)

    def test_checksum_failure_keeps_photo_checkpoint_until_matching_mask_is_available(self):
        photo, mask = png(16, 16, b"raster"), png(16, 16, b"binary")
        self.pair(photo, mask)
        photo_file = "dermoscopic_image/ISIC_0000011.png"
        mask_file = "hair_mask/ISIC_0000011.png"
        self.make_zip(MASKS, [(photo_file, photo), (mask_file, mask[:-1] + b"?")])
        failed = scalp.fetch(MASKS, self.root)
        self.assertEqual(failed["coverage"]["reasons"], {"publisher_file_checksum_mismatch": 1})
        self.assertFalse(failed["manifest"].read_bytes())
        self.assertTrue((failed["manifest"].parent / "images/ISIC_0000011.png").is_file())
        self.make_zip(MASKS, [(photo_file, photo), (mask_file, mask)])
        staged = scalp.fetch(MASKS, self.root, max_bytes=len(photo) + len(mask), max_assets=2)
        self.assertEqual((staged["new"], staged["failed"]), (1, 0))
        self.assertEqual(scalp.fetch(MASKS, self.root)["existing"], 1)

    def test_publisher_figure_has_caption_label_but_pdf_is_not_promoted(self):
        source = self.source(FSD)
        name = source.figures[0][0]
        location = self.listing(source, [(1, name, JPEG)])
        self.metadata[location][0]["content_details"]["content_type"] = "application/pdf"
        bad = scalp.fetch(FSD, self.root)
        self.assertTrue(bad["partial"])
        self.assertEqual(self.calls, [])
        self.metadata[location][0]["content_details"]["content_type"] = "image/jpeg"
        result = scalp.fetch(FSD, self.root)
        row = json.loads(result["manifest"].read_text())
        self.assertEqual(row["labels"], ["folliculitis spinulosa decalvans"])
        self.assertEqual(row["label_basis"], "Publisher case-figure caption")

    def test_publisher_challenge_is_reported_and_git_path_is_rejected(self):
        stage = self.root / "inside"
        stage.mkdir()
        (stage / ".git").mkdir()
        with self.assertRaisesRegex(CollatorError, "outside case workspaces and git repositories"):
            scalp.fetch(NORMAL, stage / "staging")
        source = self.source(NORMAL, 1)
        location = self.listing(source, [(1, "One.jpg", JPEG)])
        endpoint = self.metadata[location][0]["content_details"]["download_url"]
        self.transport[endpoint] = HTTPError(endpoint, 403, "", {"cf-mitigated": "challenge"}, io.BytesIO())
        blocked = scalp.fetch(NORMAL, self.root)
        self.assertEqual(blocked["coverage"]["stop_reason"], "publisher_challenge")
        self.assertEqual((blocked["failed"], blocked["new"]), (1, 0))
