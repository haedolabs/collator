"""Public image staging against invented publisher responses."""

import base64
from contextlib import closing
import csv
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import zlib

from collator import CollatorError, image_references, public_images as public
from collator.workspace import CONFIG


PNG = b"\x89PNG\r\n\x1a\n" + b"invented png bytes"
JPEG = b"\xff\xd8\xff" + b"invented jpeg bytes"
ISIC_PAGE = public.ISIC_API + "?limit=100"
ISIC_NEXT = public.ISIC_API + "?cursor=page_2&limit=100"
ISIC_FILES = "https://isic-archive.s3.us-east-1.amazonaws.com/images/"
CASES = public.SCIN_BUCKET + "dataset/scin_cases.csv"
LABELS = public.SCIN_BUCKET + "dataset/scin_labels.csv"


def csv_bytes(*rows):
    output = io.StringIO()
    csv.writer(output).writerows(rows)
    return output.getvalue().encode()


class Response(io.BytesIO):
    status = 200

    def __init__(self, content, headers=None):
        super().__init__(content)
        self.headers = {"Content-Length": str(len(content)), **(headers or {})}


def signed(content):
    digest = hashlib.md5(content, usedforsecurity=False).digest()
    return Response(content, {"x-goog-hash": "md5=" + base64.b64encode(digest).decode()})


def item(number, *, license="CC-0", view="dermoscopic"):
    key = f"ISIC_{number:07d}"
    return {
        "public": True, "isic_id": key, "copyright_license": license,
        "attribution": "Invented Archive Attribution, Example Lab",
        "files": {"full": {"url": ISIC_FILES + key + ".jpg", "size": len(JPEG)}},
        "metadata": {
            "acquisition": {"image_type": view},
            "clinical": {"diagnosis_2": "Example – fine", "diagnosis_1": "Example, broad",
                         "anatom_site_1": "Invented site", "patient_id": "ignored"},
        },
    }


class PublicImageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.responses = {}
        self.heads = {}
        self.requests = []
        self.calls = []
        transport = patch.object(public, "_open", side_effect=self.open_response)
        transport.start()
        self.addCleanup(transport.stop)

    def open_response(self, url, *, method="GET", headers=None):
        self.requests.append(url)
        self.calls.append((url, method, headers or {}))
        response = (self.heads if method == "HEAD" else self.responses)[url]
        if type(response) is int:
            raise HTTPError(url, response, "invented response", {}, io.BytesIO())
        if isinstance(response, BaseException):
            raise response
        return response()

    def listing(self, entries, *, url=ISIC_PAGE, next_page=None):
        self.responses[url] = lambda: Response(json.dumps({
            "results": entries, "next": next_page, "count": 1000,
        }).encode())

    def isic_bytes(self, sample, *, object_bytes=JPEG, delivered=None, extra_headers=None):
        url = sample["files"]["full"]["url"]
        digest = hashlib.md5(object_bytes, usedforsecurity=False).hexdigest()
        etag = f'"{digest}"'
        crc = base64.b64encode(zlib.crc32(object_bytes).to_bytes(4, "big")).decode()
        self.heads[url] = lambda: Response(b"", {
            "Content-Length": str(len(object_bytes)), "ETag": etag,
            "x-amz-checksum-crc32": crc, "x-amz-checksum-type": "FULL_OBJECT",
            "x-amz-server-side-encryption": "AES256",
        })
        self.responses[url] = lambda: Response(object_bytes if delivered is None else delivered,
                                               {"ETag": etag, **(extra_headers or {})})

    def scin(self):
        self.responses[CASES] = lambda: signed(csv_bytes(
            ("case_id", "release", "image_1_path", "image_2_path", "image_3_path",
             "body_parts_arm", "body_parts_head_or_neck", "image_1_shot_type", "image_2_shot_type"),
            ("-33", "1.0.0", "dataset/images/11.png", "dataset/images/12.png", "", "YES", "NO", "CLOSE_UP", ""),
            ("42", "1.0.0", "dataset/images/13.png", "", "", "", "YES", "", ""),
        ))
        self.responses[LABELS] = lambda: signed(csv_bytes(
            ("case_id", "weighted_skin_condition_label"),
            ("42", "{}"), ("-33", "{'Fictional, exact Label': 0.6, \"Other's label\": 0.4}"),
        ))
        for n in (11, 12, 13):
            self.responses[public.SCIN_BUCKET + f"dataset/images/{n}.png"] = lambda: signed(PNG)

    def rows(self, result):
        return [json.loads(line) for line in result["manifest"].read_text().splitlines()]

    def test_scin_missing_asset_does_not_consume_limit_and_resume_reuses_success(self):
        self.scin()
        first_url = public.SCIN_BUCKET + "dataset/images/11.png"
        missing_url = public.SCIN_BUCKET + "dataset/images/12.png"
        self.responses[missing_url] = 404
        first = public.fetch("scin", self.folder, limit=1)
        self.assertEqual((first["downloaded"], first["new"], first["existing"], first["failed"]), (1, 1, 0, 0))
        self.assertEqual(first["coverage"]["stop_reason"], "limit")
        self.assertNotIn(missing_url, self.requests)
        self.requests.clear()
        later = public.fetch("scin", self.folder, limit=2)
        self.assertEqual((later["new"], later["existing"], later["failed"]), (1, 1, 1))
        self.assertNotIn(first_url, self.requests)
        self.assertEqual(later["coverage"]["reasons"], {"asset_http_404": 1})
        first_row, second_row = self.rows(later)
        self.assertEqual(first_row["case_id"], "-33")
        self.assertEqual(first_row["labels"], ["Fictional, exact Label", "Other's label"])
        self.assertEqual(first_row["label_weights"], {"Fictional, exact Label": 0.6, "Other's label": 0.4})
        self.assertIn("differential", first_row["label_basis"])
        self.assertEqual(first_row["body_sites"], ["arm"])
        self.assertEqual(first_row["acquisition"], "CLOSE_UP")
        self.assertEqual(second_row["labels"], [])
        self.assertEqual(second_row["body_sites"], ["head_or_neck"])
        self.assertNotIn("acquisition", second_row)
        stage = later["manifest"].parent
        self.assertEqual((stage / first_row["path"]).read_bytes(), PNG)
        source = json.loads((stage / "source.json").read_text())
        self.assertTrue(source["terms"].endswith("/LICENSE"))
        with closing(sqlite3.connect(stage / "audit.sqlite3")) as db:
            audit = json.loads(db.execute("SELECT publisher_metadata FROM assets WHERE path = ?",
                                          (first_row["path"],)).fetchone()[0])
        self.assertEqual(audit["reported_sites"], {"body_parts_arm": "YES"})

    def test_isic_follows_cursor_uses_documented_type_and_filters_rights(self):
        hostile = item(4)
        hostile["files"]["full"]["url"] = ISIC_FILES.replace("amazonaws.com", "example.test") + "ISIC_0000004.jpg"
        disguised = item(5)
        disguised["files"]["full"]["url"] = ISIC_FILES + "ISIC_0000006.jpg"
        allowed = item(6, license="CC-BY", view="clinical")
        allowed["metadata"]["clinical"].update({"lesion_id": "source-lesion-A", "anatom_site_5": "Explicit fifth site",
                                                "anatom_site_special": "Explicit special site"})
        allowed["metadata"]["acquisition"]["acquisition_day"] = 0
        derm = item(7)
        self.listing([item(1, license="CC-BY-NC"), item(2, view=None),
                      item(3, view="unrecognized"), hostile, disguised], next_page=ISIC_NEXT)
        self.listing([allowed, derm, derm], url=ISIC_NEXT)
        for sample in (allowed, derm):
            self.isic_bytes(sample)
        result = public.fetch("isic", self.folder)
        self.assertEqual((result["new"], result["skipped"], result["failed"]), (2, 6, 0))
        self.assertTrue(result["coverage"]["exhausted"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["coverage"]["pages"], 2)
        self.assertEqual(result["coverage"]["records_scanned"], 8)
        complete = self.rows(result)
        self.assertEqual([row["modality"] for row in complete], ["clinical", "dermoscopy"])
        self.assertEqual(complete[0]["labels"], ["Example, broad", "Example – fine"])
        self.assertEqual(complete[0]["credit"], allowed["attribution"])
        self.assertEqual(complete[0]["license"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(complete[0]["source_url"], "https://api.isic-archive.com/images/ISIC_0000006/")
        self.assertEqual(complete[0]["lesion_id"], "source-lesion-A")
        self.assertEqual(complete[0]["acquisition_day"], 0)
        self.assertEqual(complete[0]["acquisition"], "clinical")
        self.assertEqual(complete[0]["body_sites"], ["Invented site", "Explicit fifth site", "Explicit special site"])
        self.assertNotIn("case_id", complete[0])
        self.assertEqual(len(self.requests), 6)
        vector = [1.0] + [0.0] * (image_references.DIMS - 1)
        with patch.object(image_references, "_describe", return_value=[vector]):
            self.assertEqual(image_references.import_manifest(self.folder / "library", result["manifest"])["added"], 2)

    def test_bad_cursor_is_not_requested_and_report_is_partial(self):
        self.listing([], next_page="https://api.isic-archive.com.example.test/api/v2/images/?cursor=abc&limit=100")
        bad = public.fetch("isic", self.folder)
        self.assertEqual(bad["coverage"]["stop_reason"], "metadata_error")
        self.assertEqual(bad["coverage"]["reasons"], {"invalid_isic_cursor": 1})
        self.assertEqual(self.requests, [ISIC_PAGE])
        self.assertEqual(self.rows(bad), [])

    def test_archive_collection_preserves_membership_and_rejects_a_cursor_for_another_collection(self):
        page = public.ISIC_API + "search/?collections=17&limit=100"
        sample = item(5, view="clinical: close-up")
        self.isic_bytes(sample)
        self.listing([sample], url=page, next_page=public.ISIC_API + "search/?collections=18&limit=100&cursor=next")
        fetch = public.fetch("isic", self.folder, isic_collection=17)
        row, = self.rows(fetch)
        self.assertEqual((row["collection"], row["modality"]), ("ISIC collection 17", "clinical"))
        self.assertEqual(fetch["coverage"]["reasons"], {"invalid_isic_cursor": 1})
        self.assertTrue(str(fetch["manifest"]).endswith("isic-collection-17/manifest.jsonl"))
        self.assertNotIn("collections=18", str(self.requests))

    def test_atlas_fields_keep_source_marker_coordinates_stain_and_slide_scope(self):
        from collator import atlas_references as atlas

        slide = "2158"
        entry = atlas.SLIDES[slide]
        base = "https://images.proteinatlas.org/dictionary_images/" + entry[2]
        info = {"type": "dzi", "url": base + ".dzi", "image_name": entry[0], "dictionary": "normal", "entry": "skin",
                "controls": "stained with hematoxylin and eosin", "annotations": {"annotations": [
                    '<g><g class="annotation" x="0.5" y="0.20"><text>First mark</text></g>'
                    '<g class="annotation" x="0.501" y="0.20"><text>Second mark</text></g></g>']}}
        self.responses[atlas.IMAGE_INFO + slide] = lambda: Response(json.dumps(info).encode())
        self.responses[base + ".dzi"] = lambda: Response(
            b'<Image Format="jpg" Overlap="1" TileSize="254"><Size Width="8192" Height="2048"/></Image>')
        with patch.dict(atlas.SLIDES, {slide: entry}, clear=True):
            for suffix in ("/13/16_6.jpg", "/10/2_0.jpg"):
                self.responses[base + "_files" + suffix] = lambda: signed(JPEG)
            result = public.fetch("hpa-skin", self.folder)
            high, low = self.rows(result)
            self.assertEqual((high["labels"], high["tile_xy"]), (["First mark", "Second mark"], [4063, 1523]))
            self.assertEqual((low["stain"], low["tile_xy"], low["level_downsample"]), ("H&E", [4056, 0], 8))
            self.assertEqual(high["slide_id"], low["slide_id"])
            self.assertNotIn("case_id", high)
            self.assertEqual(public.fetch("hpa-skin", self.folder)["existing"], 2)
            info["controls"] = "unknown"
            refused = public.fetch("hpa-skin", self.folder)
            self.assertEqual(refused["coverage"]["reasons"], {"invalid_atlas_slide_or_annotations": 1})

    def test_source_size_and_checksum_mismatch_leave_no_assets(self):
        sample = item(1)
        self.listing([sample])
        self.isic_bytes(sample, delivered=JPEG + b"extra")
        wrong_size = public.fetch("isic", self.folder)
        self.assertEqual(wrong_size["coverage"]["reasons"], {"source_size_mismatch": 1})
        sample["files"]["full"]["sha256"] = "0" * 64
        self.isic_bytes(sample)
        wrong_digest = public.fetch("isic", self.folder)
        self.assertEqual(wrong_digest["failed"], 1)
        self.assertEqual(wrong_digest["coverage"]["reasons"], {"source_checksum_mismatch": 1})
        self.assertEqual(self.rows(wrong_digest), [])
        self.assertEqual(list((wrong_digest["manifest"].parent / "images").iterdir()), [])
        self.assertFalse((wrong_digest["manifest"].parent / ".image.part").exists())

    def test_region_release_preserves_side_split_and_mask_provenance(self):
        source = public._SOURCES["itobos"]
        sid = "ISIC_0000001"
        self.responses[source["metadata"][0]] = lambda: signed(csv_bytes(
            ("isic_id", "attribution", "copyright_license", "image_type", "anatom_site_general", "patient_id"),
            (sid, "Example credit", "CC-BY", "TBP tile: overview", "upper extremity", "unused")))
        self.responses[source["supplements"]["supplement_metadata.csv"]] = lambda: signed(csv_bytes(
            ("isic_id", "body_part", "pixel_spacing", "inpainted"), (sid, "Right Arm - Upper", "[0.2,0.2]", "TRUE")))
        self.responses[source["supplements"]["split.csv"]] = lambda: signed(csv_bytes(
            ("isic_id", "split"), (sid, "test")))
        self.isic_bytes({"files": {"full": {"url": public.ISIC_OBJECTS + "images/" + sid + ".jpg"}}})
        result = public.fetch("itobos", self.folder)
        row, = self.rows(result)
        self.assertEqual((result["new"], result["failed"], row["modality"], row["source_split"]), (1, 0, "clinical", "test"))
        self.assertTrue(row["inpainted"])
        self.assertEqual(row["body_sites"], ["upper extremity", "Right Arm - Upper"])
        self.assertNotIn("case_id", row)
        self.assertEqual(result["coverage"]["publisher_total"], 1)
        self.assertEqual(public.fetch("itobos", self.folder)["existing"], 1)

    def test_series_limits_select_whole_licensed_lesions_and_count_only_verified_visits(self):
        collection = "sequential-dermoscopy"
        url = public._SOURCES[collection]["metadata"][0]
        visits = [(1, "Partial rights", "0", "CC-0"), (2, "First", "10", "CC-BY"),
                  (3, "Same day", "0", "CC-BY"), (4, "Second", "4", "CC-BY"),
                  (5, "First", "0", "CC-0"), (6, "Partial rights", "9", "CC-BY-NC"),
                  (7, "Same day", "00", "CC-BY"), (8, "Second", "12", "CC-BY")]
        entries = [(f"ISIC_{n:07d}", "Example lab", license, "dermoscopic", lesion, "P", day)
                   for n, lesion, day, license in visits]
        self.responses[url] = lambda: signed(csv_bytes(
            ("isic_id", "attribution", "copyright_license", "image_type", "lesion_id", "patient_id", "acquisition_day"), *entries))

        def original(number):
            return public.ISIC_OBJECTS + f"images/ISIC_{number:07d}.jpg"

        for n in (2, 4, 5, 8):
            self.isic_bytes({"files": {"full": {"url": original(n)}}}, object_bytes=JPEG + bytes([n]))
        first = public.fetch(collection, self.folder, series_limit=1)
        self.assertEqual(first["coverage"]["series"], {"publisher_images": 8, "publisher_lesions": 4, "eligible": 2,
                         "selected": 1, "selected_images": 2, "excluded_series": {"license": 1, "single_day": 1},
                         "complete_this_run": 1})
        self.assertEqual((first["partial"], first["coverage"]["stop_reason"]), (True, "series_limit"))
        self.assertEqual([r["acquisition_day"] for r in self.rows(first)], [0, 10])
        self.assertTrue(all(original(n) not in self.requests for n in (1, 3, 4, 6, 7, 8)))
        self.heads[original(8)] = 404
        partial = public.fetch(collection, self.folder, series_limit=2)
        self.assertEqual((partial["coverage"]["series"]["complete_this_run"], partial["failed"]), (1, 1))
        self.isic_bytes({"files": {"full": {"url": original(8)}}}, object_bytes=JPEG + bytes([8]))
        full = public.fetch(collection, self.folder, series_limit=2)
        self.assertEqual((full["existing"], full["new"], full["partial"]), (3, 1, False))
        self.assertEqual((full["coverage"]["series"]["complete_this_run"], full["coverage"]["publisher_total"]), (2, 8))
        self.assertEqual(len(self.rows(public.fetch(collection, self.folder, series_limit=1))), 4)
        for args in ({"series_limit": 0}, {"series_limit": 1, "limit": 2}):
            with self.assertRaises(CollatorError):
                public.fetch(collection, self.folder, **args)

    def test_repeat_retrieval_requires_an_earlier_alternative_and_distinct_endpoint_bytes(self):
        from analytics.bench_sequential_retrieval import rank

        groups = {"A": [(0, "a", 4, "b"), (4, "c", 7, "d"), (10, "e", 12, "f")],
                  "B": [(0, "g", 1, "g")], "C": [(0, "h", 9, "i")]}
        vectors = {key: (i,) for i, key in enumerate("abcdefghi")}
        result = rank(groups, vectors)
        self.assertEqual((result["queries"], result["nearest_correct"], result["candidate_count_range"]), (2, 2, [2, 3]))
        self.assertEqual(result["exclusions"], {"shared_endpoint_bytes": 1, "no_earlier_competing_lesion": 2})

    def test_interrupt_preserves_previous_manifest_and_corrupt_cache_is_replaced(self):
        self.scin()
        first = public.fetch("scin", self.folder, limit=1)
        before = first["manifest"].read_bytes()
        image = first["manifest"].parent / self.rows(first)[0]["path"]
        image.write_bytes(PNG[:-1] + b"!")
        second_url = public.SCIN_BUCKET + "dataset/images/12.png"

        class Interrupted(Response):
            def read(self, size=-1):
                if self.tell():
                    raise KeyboardInterrupt()
                return super().read(size)

        self.responses[second_url] = lambda: Interrupted(PNG)
        with self.assertRaises(KeyboardInterrupt):
            public.fetch("scin", self.folder, limit=2)
        self.assertEqual(first["manifest"].read_bytes(), before)
        self.assertEqual(image.read_bytes(), PNG)
        self.assertFalse((first["manifest"].parent / ".image.part").exists())
        self.responses[second_url] = lambda: signed(PNG)
        resumed = public.fetch("scin", self.folder, limit=2)
        self.assertEqual((resumed["new"], resumed["existing"]), (1, 1))

    def test_storage_bound_and_no_work_for_zero_limit(self):
        self.scin()
        empty = public.fetch("scin", self.folder, limit=0)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.rows(empty), [])
        result = public.fetch("scin", self.folder, max_bytes=len(PNG))
        self.assertEqual(result["coverage"]["stop_reason"], "storage_bound")
        self.assertEqual(len(self.rows(result)), 1)

    def test_parallel_run_and_symlink_are_rejected(self):
        stage = self.folder / "scin"
        stage.mkdir()
        with public._locked(stage):
            with self.assertRaisesRegex(CollatorError, "Another public image fetch"):
                public.fetch("scin", self.folder)
        (stage / "images").symlink_to(self.folder)
        with self.assertRaisesRegex(CollatorError, "non-directory"):
            public.fetch("scin", self.folder)
        self.assertEqual(self.requests, [])

    def test_fetch_manifest_imports_and_reimports_after_increased_limit(self):
        self.scin()
        library = self.folder / "library"
        vector = [1.0] + [0.0] * (image_references.DIMS - 1)
        with patch.object(image_references, "_describe",
                          side_effect=lambda inputs, context: [vector for _ in inputs]):
            first = public.fetch("scin", self.folder / "staging", limit=1)
            self.assertEqual(image_references.import_manifest(library, first["manifest"])["added"], 1)
            expanded = public.fetch("scin", self.folder / "staging", limit=2)
            self.assertEqual(image_references.import_manifest(library, expanded["manifest"]),
                             {"rows": 2, "added": 1, "unchanged": 1, "new_assets": 0})

    def test_reconciles_stale_listing_size_against_official_object_and_reuses_it(self):
        sample = item(1)
        url = sample["files"]["full"]["url"]
        sample["files"]["full"]["size"] = len(JPEG) - 3
        self.listing([sample])
        self.isic_bytes(sample)
        result = public.fetch("isic", self.folder)
        self.assertEqual((result["new"], result["failed"]), (1, 0))
        self.assertEqual(result["coverage"]["reasons"], {"listing_size_reconciled": 1})
        self.assertEqual([method for target, method, _ in self.calls if target == url], ["HEAD", "GET"])
        self.assertIn("If-Match", self.calls[-1][2])
        self.assertEqual(self.calls[-2][2]["x-amz-checksum-mode"], "ENABLED")
        with closing(sqlite3.connect(result["manifest"].parent / "audit.sqlite3")) as db:
            size, sha, raw = db.execute("SELECT bytes, sha256, publisher_metadata FROM assets").fetchone()
        audit = json.loads(raw)
        self.assertEqual(audit["file"]["size"], len(JPEG) - 3)
        self.assertEqual(audit["object"]["bytes"], len(JPEG))
        self.assertEqual(audit["object"]["crc32"], f"{zlib.crc32(JPEG):08x}")
        self.assertEqual(size, len(JPEG))
        self.assertEqual(sha, hashlib.sha256(JPEG).hexdigest())
        self.requests.clear()
        repeated = public.fetch("isic", self.folder)
        self.assertEqual((repeated["new"], repeated["existing"]), (0, 1))
        self.assertEqual(self.requests, [ISIC_PAGE])

    def test_equal_length_replacement_and_change_between_head_and_get_are_rejected(self):
        sample = item(1)
        self.listing([sample])
        self.isic_bytes(sample, delivered=JPEG[:-1] + b"?")
        result = public.fetch("isic", self.folder)
        self.assertEqual(result["coverage"]["reasons"], {"source_checksum_mismatch": 1})
        self.isic_bytes(sample, extra_headers={"ETag": '"' + "f" * 32 + '"'})
        result = public.fetch("isic", self.folder)
        self.assertEqual(result["coverage"]["reasons"], {"source_etag_mismatch": 1})
        self.assertEqual(self.rows(result), [])
        self.isic_bytes(sample, extra_headers={"Content-Range": "bytes 0-4/22"})
        result = public.fetch("isic", self.folder)
        self.assertEqual(result["coverage"]["reasons"], {"invalid_response": 1})

    def test_smaller_limit_and_metadata_error_keep_existing_rows(self):
        self.scin()
        first = public.fetch("scin", self.folder, limit=3, max_assets=2)
        self.assertEqual(first["coverage"]["stop_reason"], "storage_bound")
        self.assertEqual(len(self.rows(first)), 2)
        expanded = public.fetch("scin", self.folder, limit=3, max_assets=60_000, max_bytes=20 * 1024**3)
        self.assertEqual((expanded["new"], expanded["existing"]), (1, 2))
        self.assertEqual(expanded["coverage"]["max_assets"], 60_000)
        original = expanded["manifest"].read_bytes()
        small = public.fetch("scin", self.folder, limit=1)
        self.assertEqual((small["existing"], small["coverage"]["retained"]), (1, 2))
        self.assertEqual(small["manifest"].read_bytes(), original)
        self.responses[CASES] = 503
        partial = public.fetch("scin", self.folder, limit=4)
        self.assertTrue(partial["partial"])
        self.assertEqual(partial["coverage"]["stop_reason"], "metadata_error")
        self.assertEqual(partial["coverage"]["retained"], 3)
        self.assertEqual(partial["manifest"].read_bytes(), original)

    def test_migrates_prior_manifest_before_retrying_with_no_network(self):
        self.scin()
        first = public.fetch("scin", self.folder, limit=2)
        original = first["manifest"].read_bytes()
        with closing(sqlite3.connect(first["manifest"].parent / "audit.sqlite3")) as db:
            db.execute("DROP TABLE manifest_rows")
        self.requests.clear()
        retry = public.fetch("scin", self.folder, limit=0)
        self.assertEqual(retry["coverage"]["retained"], 2)
        self.assertEqual(retry["manifest"].read_bytes(), original)
        self.assertEqual(self.requests, [])

    def test_noncommercial_is_explicit_and_does_not_replace_either_manifest(self):
        free = item(1)
        nc = item(2, license="CC-BY-NC")
        denied = item(3, license="CC-BY-NC-ND")
        self.listing([free, nc, denied])
        for sample in (free, nc):
            self.isic_bytes(sample)
        common = public.fetch("isic", self.folder)
        self.assertEqual(len(self.rows(common)), 1)
        opted_in = public.fetch("isic", self.folder, include_noncommercial=True)
        self.assertNotEqual(opted_in["manifest"], common["manifest"])
        self.assertEqual((opted_in["new"], opted_in["existing"], opted_in["skipped"]), (1, 1, 1))
        self.assertEqual(self.rows(opted_in)[1]["license"],
                         "CC BY-NC 4.0: https://creativecommons.org/licenses/by-nc/4.0/")
        self.assertEqual(len(self.rows(public.fetch("isic", self.folder))), 1)
        self.assertEqual(len(self.rows(opted_in)), 2)

    def test_preserves_publisher_row_and_original_if_source_changes(self):
        sample = item(1)
        self.listing([sample])
        self.isic_bytes(sample)
        first = public.fetch("isic", self.folder)
        original = first["manifest"].read_bytes()
        asset = first["manifest"].parent / self.rows(first)[0]["path"]
        sample["metadata"]["clinical"]["diagnosis_1"] = "Changed label"
        retry = public.fetch("isic", self.folder)
        self.assertEqual(retry["coverage"]["reasons"], {"staged_provenance_retained": 1})
        self.assertEqual(retry["manifest"].read_bytes(), original)
        asset.unlink()
        self.isic_bytes(sample, object_bytes=JPEG[:-1] + b"?")
        retry = public.fetch("isic", self.folder)
        self.assertEqual(retry["coverage"]["reasons"], {"staged_original_changed": 1})
        self.assertEqual(retry["manifest"].read_bytes(), original)
        self.assertFalse(asset.exists())

    def test_staging_refuses_git_case_and_symlinked_parents(self):
        for marker in (".git", CONFIG):
            root = self.folder / marker.replace(".", "dot")
            root.mkdir()
            (root / marker).touch()
            link = self.folder / (root.name + "-link")
            link.symlink_to(root)
            for folder in (root / "staging", link / "staging"):
                with self.assertRaisesRegex(CollatorError, "outside case workspaces and git repositories"):
                    public.fetch("scin", folder)
                self.assertFalse(folder.exists())
        self.assertEqual(self.requests, [])
