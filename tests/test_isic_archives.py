"""Pinned multipart publisher objects, CSV rows, and JPEG signatures made in memory."""
import base64
from contextlib import closing
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from collator import CollatorError, image_references, isic_archives as bulk, public_images as public
from collator.workspace import CONFIG
from test_public_images import Response, csv_bytes


IDS = ("ISIC_0000001", "ISIC_0000002", "ISIC_0000003")
JPEG = b"\xff\xd8\xff" + b"invented archive JPEG"
CSV = csv_bytes(("isic_id", "copyright_license", "image_type", "attribution", "diagnosis", "patient_id"),
                *((i, "CC-BY", "dermoscopic", "Example Institute", "example", "case-1") for i in IDS))


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.metadata = CSV
        self.zip_url = public._SOURCES["hiba"]["metadata"][0][:-4] + ".zip"
        self.requests = []
        self.fail_after = None
        self.releases = {}
        for p in (patch.object(bulk, "PART_BYTES", 128), patch.object(bulk, "RELEASES", self.releases),
                  patch.object(public, "_open", side_effect=self.request)):
            p.start()
            self.addCleanup(p.stop)
        self.make_archive()

    def make_archive(self, extra=None, embedded_csv=CSV, images=IDS):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w", compression=zipfile.ZIP_STORED) as z:
            z.writestr("metadata.csv", embedded_csv)
            for i in images:
                z.writestr(f"images/{i}.jpg", JPEG)
            z.writestr("licenses/CC-BY.txt", "Example attribution")
            if extra is not None:
                z.writestr(extra, b"extra")
        self.data = f.getvalue()
        parts = [hashlib.md5(self.data[i:i + 128]).digest() for i in range(0, len(self.data), 128)]
        self.etag = hashlib.md5(b"".join(parts)).hexdigest() + f"-{len(parts)}"
        self.releases["hiba"] = (len(self.data), self.etag)

    def request(self, url, method="GET", headers=None):
        self.requests.append((method, url, headers or {}))
        if url != self.zip_url:
            self.assertEqual(url, public._SOURCES["hiba"]["metadata"][0])
            return Response(self.metadata)
        h = {"ETag": '"' + self.etag + '"', "x-amz-server-side-encryption": "AES256"}
        if method == "HEAD":
            h.update({"Content-Length": str(len(self.data)), "x-amz-checksum-type": "FULL_OBJECT",
                      "x-amz-checksum-crc32": base64.b64encode(zlib.crc32(self.data).to_bytes(4, "big")).decode()})
            return Response(b"", h)
        self.assertEqual(headers["If-Match"], h["ETag"])
        if headers.get("Range"):
            start = int(headers["Range"].split("=")[1].split("-")[0])
            h["Content-Range"] = f"bytes {start}-{len(self.data)-1}/{len(self.data)}"
            r = Response(self.data[start:], h)
            r.status = 206
            return r
        if self.fail_after:
            return Response(self.data[:self.fail_after], dict(h, **{"Content-Length": str(len(self.data))}))
        return Response(self.data, h)

    def fetch(self, **kw):
        return bulk.fetch("hiba", self.folder, **kw)

    def test_manifest_identical_to_normal_parser_and_library_deduplicates(self):
        result = self.fetch()
        path = result["manifest"]
        coverage = result["coverage"]
        self.assertFalse(result["partial"])
        self.assertEqual((result["new"], result["existing"], result["failed"]), (3, 0, 0))
        self.assertEqual(coverage["archive_sha256"], hashlib.sha256(self.data).hexdigest())
        self.assertEqual(coverage["archive_etag"], self.etag)
        self.assertEqual(coverage["archive_download_bytes"], len(self.data))
        self.assertEqual(coverage["retained_payload_bytes"], len(self.data) + 3 * len(JPEG))
        expected = [a.row for a, _ in public._release_assets("hiba", dict(pages=0, records_scanned=0), False)]
        self.assertEqual([json.loads(s) for s in path.read_text().splitlines()], expected)
        with closing(sqlite3.connect(path.parent / "audit.sqlite3")) as db:
            sha, url, audit = db.execute("SELECT sha256,url,publisher_metadata FROM members LIMIT 1").fetchone()
        self.assertEqual(sha, hashlib.sha256(JPEG).hexdigest())
        self.assertEqual(url, public.ISIC_OBJECTS + "images/" + IDS[0] + ".jpg")
        self.assertEqual(json.loads(audit)["crc32"], f"{zlib.crc32(JPEG):08x}")
        vector = [1.] + [0.] * (image_references.DIMS - 1)
        with patch.object(image_references, "_describe", return_value=[vector]):
            first = image_references.import_manifest(self.folder / "library", path)
            second = image_references.import_manifest(self.folder / "library", path)
        self.assertEqual((first["added"], first["new_assets"], second["unchanged"]), (3, 1, 3))

    def test_downward_limit_and_retained_budget(self):
        stopped = self.fetch(max_bytes=len(self.data)-1)
        self.assertEqual(self.requests, [])
        self.assertEqual(stopped["coverage"]["stop_reason"], "storage_bound")
        small = self.fetch(max_bytes=len(self.data)+len(JPEG))
        self.assertEqual((small["new"], small["coverage"]["stop_reason"]), (1, "storage_bound"))
        growing = self.fetch(max_assets=2)
        self.assertEqual((growing["existing"], growing["new"], growing["coverage"]["manifest_assets"]), (1, 1, 2))
        all_rows = self.fetch()
        self.assertEqual((all_rows["existing"], all_rows["new"]), (2, 1))
        self.assertEqual(self.fetch(limit=1)["coverage"]["retained"], 2)
        self.requests.clear()
        zero = self.fetch(limit=0)
        self.assertEqual((zero["coverage"]["retained"], self.requests), (3, []))
        receipt = json.loads((zero["manifest"].parent / "source.json").read_bytes())
        self.assertEqual(receipt["archive"]["archive_sha256"], hashlib.sha256(self.data).hexdigest())

    def test_interrupted_range_resume(self):
        self.fail_after = 97
        first = self.fetch()
        self.assertEqual(first["coverage"]["stop_reason"], "publisher_unavailable")
        self.assertEqual(first["coverage"]["retained_archive_bytes"], 97)
        self.assertEqual(first["manifest"].read_bytes(), b"")
        self.fail_after = None
        second = self.fetch()
        self.assertEqual(second["new"], 3)
        self.assertEqual(second["coverage"]["archive_download_bytes"], len(self.data)-97)
        self.assertEqual(self.requests[-1][2]["Range"], f"bytes=97-{len(self.data)-1}")

    def test_checksum_mismatch_does_not_extract_and_cache_changes_are_refused(self):
        good = self.data
        self.data = b"x" + good[1:]
        with self.assertRaisesRegex(CollatorError, "multipart ETag"):
            self.fetch()
        stage = self.folder / "hiba-bulk"
        self.assertFalse((stage / "release.zip").exists())
        self.assertEqual(list((stage / "images").iterdir()), [])
        self.data = good
        result = self.fetch()
        manifest = result["manifest"].read_bytes()
        p = stage / "images" / (IDS[2]+".jpg")
        p.write_bytes(bytes(len(JPEG)))
        with self.assertRaisesRegex(CollatorError, "Retained image"):
            self.fetch(limit=0)
        self.assertEqual(result["manifest"].read_bytes(), manifest)
        self.assertEqual(p.read_bytes(), bytes(len(JPEG)))
        (stage / "release.zip").write_bytes(bytes(len(self.data)))
        with self.assertRaisesRegex(CollatorError, "multipart ETag"):
            self.fetch()

    def test_uniform_license_embedded_metadata_and_names_enforced(self):
        self.metadata = CSV.replace(b"CC-BY", b"CC-BY-NC", 1)
        with self.assertRaisesRegex(CollatorError, "uniform CC BY"):
            self.fetch()
        self.assertFalse(any(u == self.zip_url for _, u, _ in self.requests))
        self.metadata = CSV.replace(b"case-1", b"case-2")
        with self.assertRaisesRegex(CollatorError, "metadata CSVs differ"):
            self.fetch()
        self.metadata = CSV
        symbolic = zipfile.ZipInfo("supplements/malicious")
        symbolic.external_attr = (stat.S_IFLNK | 0o777) << 16
        for extra in ("../unexpected.jpg", "/x", "x\\y", symbolic, "images/ISIC_9999999.jpg"):
            with self.subTest(extra=extra):
                self.make_archive(extra=extra)
                stage = self.folder / "hiba-bulk"
                (stage / "release.zip").unlink(missing_ok=True)
                with self.assertRaises(CollatorError):
                    self.fetch()
                self.assertFalse(list((stage / "images").iterdir()))

    def test_missing_image_crc_and_provenance_conflict(self):
        self.make_archive(images=IDS[:2])
        with self.assertRaisesRegex(CollatorError, "same images"):
            self.fetch()
        self.make_archive()
        stage = self.folder / "hiba-bulk"
        (stage / "release.zip").unlink()
        # The container identity is valid here; its stored member CRC is independently wrong.
        self.data = self.data.replace(JPEG, JPEG[:-1]+b"!", 1)
        parts = [hashlib.md5(self.data[i:i+128]).digest() for i in range(0, len(self.data), 128)]
        self.etag = hashlib.md5(b"".join(parts)).hexdigest()+f"-{len(parts)}"
        self.releases["hiba"] = len(self.data), self.etag
        with self.assertRaisesRegex(CollatorError, "CRC"):
            self.fetch()
        self.make_archive()
        (stage / "release.zip").unlink()
        self.fetch()
        with closing(sqlite3.connect(stage / "audit.sqlite3")) as db:
            with db:
                db.execute("UPDATE members SET url='https://example.org/another.jpg'")
        with self.assertRaisesRegex(CollatorError, "different provenance"):
            self.fetch()

    def test_private_paths_allowlist_and_writer_lock(self):
        with self.assertRaises(CollatorError):
            bulk.fetch("sequential-dermoscopy", self.folder)
        with self.assertRaises(CollatorError):
            self.fetch(include_noncommercial=1)
        stage = self.folder / "hiba-bulk"
        stage.mkdir()
        with public._locked(stage), self.assertRaisesRegex(CollatorError, "Another public image fetch"):
            self.fetch()
        (self.folder / CONFIG).touch()
        with self.assertRaises(CollatorError):
            self.fetch()
        self.assertEqual(self.requests, [])

    def test_existing_manifest_cannot_be_overwritten_by_conflicting_rows(self):
        result = self.fetch(include_noncommercial=True)
        path = result["manifest"]
        changed = path.read_bytes().replace(b"Example Institute", b"Other attribution", 1)
        path.write_bytes(changed)
        with self.assertRaisesRegex(CollatorError, "manifest conflicts"):
            self.fetch()
        self.assertEqual(path.read_bytes(), changed)

    def test_supplement_identity_is_checked_before_publishing(self):
        normal = public._release_assets

        def revised(collection, coverage, include_noncommercial):
            coverage["supplement_sha256"] = {"extra.csv": "0" * 64}
            yield from normal(collection, coverage, include_noncommercial)

        self.make_archive(extra="supplements/extra.csv")
        with patch.object(public, "_release_assets", revised), self.assertRaisesRegex(CollatorError, "CSVs differ"):
            self.fetch()
        self.assertFalse(list((self.folder / "hiba-bulk" / "images").iterdir()))
