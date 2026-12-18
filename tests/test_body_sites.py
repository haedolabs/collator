"""Anatomical context on invented geometry and an empty raster."""
import hashlib
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from collator import body_sites
from collator.profile import load as load_profile
from _helpers import PROFILES, TempCache


def blank_png(size):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    rows = (b"\x00" + b"\xff" * size) * size
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def pose(*bodies, hands=(), faces=()):
    return {"width": 256, "height": 256, "bodies": list(bodies), "hands": list(hands), "faces": list(faces)}


def row(region, *, box=None, side=None, status="reviewed", level="region", view=None):
    return {"region": region, "status": status, "box": box, "level": level,
            "attributes": {"side": side, "view": view}}


class BodySitesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.sources_dir = Path(temporary.name)
        data = blank_png(256)
        digest = hashlib.sha256(data).hexdigest()
        self.sid = "src-" + digest[:12]
        self.meta = {"id": self.sid, "type": "image", "sha256": digest, "fences": []}
        self.root = self.sources_dir / self.sid
        self.root.mkdir()
        self.original = self.root / "original.png"
        self.original.write_bytes(data)
        self.item = {"capture": {"media_type": "image", "source_id": self.sid, "width": 256, "height": 256},
                     "frames": {self.sid + "#image": {"observations": []}}}
        self.observations = self.item["frames"][self.sid + "#image"]["observations"]
        self.profile = load_profile(PROFILES[0])

    def evidence(self, **options):
        return body_sites.evidence(self, self.item, self.meta, **options)

    def test_reviewed_whole_view_precedes_draft_and_pose(self):
        self.observations += [row("leg", side="right", status="draft"), row("Back"),
                              row("eyebrow", box=[.1, .2, .2, .1], side="left", level="detail")]
        with patch.object(body_sites.mac, "run") as run:
            result = self.evidence(allow_pose=True)
        run.assert_not_called()
        self.assertEqual((result["status"], result["region"], result["side"]), ("reviewed", "Back", None))
        self.assertEqual(len(result["candidates"]), 1)
        self.assertIsNone(body_sites.region_at(result, .2, .2))
        self.observations.append(row("Back", side="right"))
        self.assertIsNone(self.evidence()["side"])
        self.observations.append(row("Back", side="left"))
        self.assertTrue(self.evidence()["side_conflict"])
        self.observations.append(row("Chest"))
        self.assertEqual(self.evidence()["status"], "ambiguous")
        self.assertIsNone(self.evidence()["region"])

    def test_a_dicom_photo_keeps_its_reviewed_region_and_other_bytes_have_none(self):
        self.observations.append(row("Back"))
        for head, status in ((bytes(128) + b"DICM", "reviewed"), (bytes(200), "not_applicable")):
            data = head + b"invented"
            digest = hashlib.sha256(data).hexdigest()
            sid = "src-" + digest[:12]
            (self.sources_dir / sid).mkdir()
            (self.sources_dir / sid / "original.dcm").write_bytes(data)
            item = {"capture": {**self.item["capture"], "source_id": sid}, "frames": {sid + "#image": {"observations": self.observations}}}
            result = body_sites.evidence(self, item, {"id": sid, "type": "image", "sha256": digest, "fences": []})
            self.assertEqual(result["status"], status)

    def test_located_review_never_assigns_an_unmarked_part(self):
        self.observations += [row("forearm", box=[.1, .1, .3, .3], side="left"),
                              row("torso", box=[.3, .3, .3, .3])]
        result = self.evidence()
        self.assertIsNone(result["region"])
        self.assertEqual(body_sites.region_at(result, .2, .2),
                         {"region": "forearm", "side": "left", "basis": "reviewed"})
        self.assertIsNone(body_sites.region_at(result, .35, .35))
        self.assertIsNone(body_sites.region_at(result, .9, .9))

    def test_wide_pose_has_located_regions_and_no_anatomical_side(self):
        scan = pose({"leftShoulder": [.32, .27, .9], "rightShoulder": [.63, .27, .9],
                     "leftHip": [.36, .58, .9], "rightHip": [.60, .58, .9],
                     "leftElbow": [.18, .49, .9], "leftWrist": [.12, .60, .35]})
        self.observations.append(row("other side", side="right", status="draft"))
        with patch.object(body_sites.mac, "run", return_value=scan) as run:
            result = self.evidence(allow_pose=True)
            again = self.evidence(allow_pose=True)
            disabled = self.evidence()
        run.assert_called_once()
        self.assertEqual((result["status"], result["region"], result["side"]), ("candidate", "body", None))
        self.assertEqual([row["region"] for row in result["candidates"]], ["torso", "upper arm", "other side"])
        self.assertIsNone(result["candidates"][-1]["side"])
        self.assertEqual(result["candidates"], again["candidates"])
        self.assertEqual(again["cache_status"], "reused")
        self.assertEqual(disabled["candidates"], [])
        self.assertEqual(body_sites.region_at(result, .25, .38),
                         {"region": "upper arm", "side": None, "basis": "vision"})
        self.assertEqual(body_sites.region_at(result, .5, .4)["region"], "torso")
        self.assertIsNone(body_sites.region_at(result, .31, .46))  # inside the limb's box, off its outline
        self.assertIsNone(body_sites.region_at(result, .1, .7))

    def test_hand_and_face_need_multiple_visible_landmarks(self):
        hand = {"wrist": [.15, .7, .9], "indexMCP": [.07, .53, .9], "middleMCP": [.12, .50, .9],
                "ringMCP": [.17, .50, .9], "littleMCP": [.22, .54, .9]}
        face = {"leftEye": [.7, .26, .9], "rightEye": [.86, .26, .9], "nose": [.78, .33, .9],
                "contour0": [.67, .27, .9], "contour1": [.68, .39, .9], "contour2": [.78, .46, .9],
                "contour3": [.86, .39, .9], "contour4": [.90, .27, .9]}
        with patch.object(body_sites.mac, "run", return_value=pose(hands=(hand,), faces=(face,))):
            result = self.evidence(allow_pose=True)
        self.assertEqual(result["region"], "body")
        self.assertEqual(body_sites.region_at(result, .15, .56)["region"], "hand")
        self.assertEqual(body_sites.region_at(result, .78, .33)["region"], "face")
        self.assertIsNone(body_sites.region_at(result, .78, .19))
        sparse = pose({"leftShoulder": [.3, .3, .8]}, hands=({"wrist": hand["wrist"]},),
                      faces=({key: face[key] for key in ("leftEye", "nose", "contour0")},))
        self.assertEqual(body_sites._pose_areas(sparse, (256, 256))["areas"], [])

    def test_two_people_do_not_assign_spots_from_pose(self):
        left = {"leftShoulder": [.15, .24, .9], "leftElbow": [.29, .55, .9]}
        right = {"rightShoulder": [.75, .24, .9], "rightElbow": [.88, .55, .9]}
        with patch.object(body_sites.mac, "run", return_value=pose(left, right)):
            result = self.evidence(allow_pose=True)
        self.assertEqual(result["status"], "ambiguous")
        self.assertTrue(result["multiple_people"])
        self.assertIsNone(body_sites.region_at(result, .22, .40))

    def test_different_views_can_locate_the_same_kind_of_region(self):
        first = {"leftElbow": [.15, .24, .9], "leftWrist": [.29, .55, .9]}
        second = {"rightElbow": [.75, .24, .9], "rightWrist": [.40, .44, .9]}
        for joints in (first, second):
            with self.subTest(joints=joints):
                result = body_sites._pose_areas(pose(joints), (256, 256))
                area, = result["areas"]
                self.assertEqual(area["region"], "forearm")
                self.assertIsNone(area["side"])

    def test_native_is_gated_on_both_profiles_and_assistant_mode(self):
        self.observations.append(row("back", side="left"))
        for name in PROFILES:
            self.profile = load_profile(name)
            self.meta["fences"] = ["health"]
            with self.subTest(profile=name), patch.object(body_sites.mac, "run") as run:
                self.assertEqual(self.evidence(allow_pose=True)["region"], "back")
                self.observations.clear()
                self.assertEqual(self.evidence(allow_pose=True)["status"], "unknown")
                with patch.object(body_sites, "assistant_mode", return_value=True):
                    self.assertEqual(self.evidence(allow_pose=True)["status"], "withheld")
                    self.meta["fences"] = []
                    self.assertEqual(self.evidence(allow_pose=True)["status"], "unknown")
                run.assert_not_called()
            self.observations.append(row("back", side="left"))

    def test_native_is_not_asked_about_material_video_or_a_changed_original(self):
        with patch.object(body_sites.mac, "run") as run:
            self.observations.append(row("material", view="material"))
            self.assertEqual(self.evidence(allow_pose=True)["status"], "not_applicable")
            self.observations.clear()
            self.meta["type"] = "video"
            self.assertEqual(self.evidence(allow_pose=True)["status"], "not_applicable")
            self.meta["type"] = "image"
            self.item["capture"]["modality"] = "histology"
            self.assertEqual(self.evidence(allow_pose=True)["status"], "not_applicable")
            self.item["capture"]["modality"] = "dermoscopy"
            self.assertEqual(self.evidence(allow_pose=True)["status"], "unknown")
            del self.item["capture"]["modality"]
            self.original.write_bytes(b"not a photograph")
            self.assertEqual(self.evidence(allow_pose=True)["status"], "failed")
        run.assert_not_called()

    def test_cache_write_failure_returns_evidence_and_bad_cache_is_rebuilt(self):
        with patch.object(body_sites.mac, "run", return_value=pose()) as run:
            with patch.object(body_sites, "write_bytes_atomic", side_effect=OSError):
                self.assertEqual(self.evidence(allow_pose=True)["cache_status"], "unavailable")
            self.assertEqual(self.evidence(allow_pose=True)["cache_status"], "saved")
            cache, = (self.root / "views").glob("body-sites-*.json")
            cache.write_text("{}")
            self.assertEqual(self.evidence(allow_pose=True)["cache_status"], "saved")
            self.assertEqual(self.evidence(allow_pose=True)["cache_status"], "reused")
        self.assertEqual(run.call_count, 3)

    def test_detector_failure_is_reported_and_cached(self):
        with patch.object(body_sites.mac, "run", side_effect=RuntimeError("Vision unavailable")) as run:
            result = self.evidence(allow_pose=True)
            self.assertEqual(self.evidence(allow_pose=True)["cache_status"], "reused")
        run.assert_called_once()
        self.assertEqual(result["status"], "failed")
        self.assertIn("Vision unavailable", result["reason"])

    @unittest.skipUnless(sys.platform == "darwin", "Vision requires macOS")
    def test_native_blank_photo_remains_unknown(self):
        with TempCache():
            result = self.evidence(allow_pose=True)
        self.assertEqual(result["status"], "unknown", result)
        self.assertEqual(result["candidates"], [])
        self.assertIsNone(result["region"])
