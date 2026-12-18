"""Invented patches, partially overlapping views, and isolated contrast detections."""

import cmath
import copy
import json
import math
import random
import unittest
from unittest.mock import patch

from collator import photo_sites
from collator.follicle_geometry import compare, summarize
from test_follicle_geometry import _scan, _transform


def _row(sid, scan, date=None, region=None, side=None, subject="study", detector="detector", detail=None):
    return {"source_id": sid, "subject": subject, "of_detail": detail, "locator": sid + "#image",
            "captured_at": date, "date_source": "exif" if date else "unknown",
            "measurement": {"detector_sha256": detector}, "summary": summarize(scan),
            "body_site": {"region": region, "side": side}}


def _spot(scan, point, size=7):
    w, h = scan["width"], scan["height"]
    return {"x": point.real, "y": point.imag, "strength": 0.7,
            "box": [(point.real - size / 2) / w, (point.imag - size / 2) / h, size / w, size / h]}


class PhotoSiteTests(unittest.TestCase):
    def test_independent_landmarks_no_openings_no_order(self):
        a = _scan()
        a["openings"] = []
        b = _transform(a)
        for i, mark in enumerate(b["landmarks"]):
            mark["descriptor"] = [v + 0.005 for v in mark["descriptor"]]
            mark["x"] += (i % 3 - 1) / 5
        p = 147 + 158j
        transformed = cmath.rect(1.35, math.radians(27)) * p + complex(215, 6)
        a["spots"], b["spots"] = [_spot(a, p)], [_spot(b, transformed)]
        # A changed strength is not used to establish or reject identity.
        b["spots"][0]["strength"] = 0.15
        scans = {"a": a, "b": b, "c": dict(a, spots=[])}
        rows = [_row("a", a, "2026-05-11"), _row("b", b, "2026-05-11"), _row("c", a)]
        result = photo_sites.group(rows, scans, [])
        site, = result["sites"]
        self.assertEqual(site["timeline"], {"dated_groups": [["a", "b"]], "undated": ["c"]})
        self.assertEqual(len(result["direct_pairs"]), 3)
        edge = result["direct_pairs"][0]
        self.assertEqual(edge["first_locator"], "a#image")
        self.assertAlmostEqual(edge["alignment"]["roll_deg"], 27, delta=0.05)
        self.assertEqual(edge["spot_pairs"], [[0, 0]])
        self.assertEqual(edge["opening_pairs"], [])
        track, = site["tracks"]
        self.assertEqual(track["kind"], "appearance_spot")
        self.assertEqual(track["unmatched_view_count"], 1)
        self.assertEqual([v["source_id"] for v in track["detections"]], ["a", "b"])
        self.assertAlmostEqual(track["detections"][1]["x"], transformed.real)
        self.assertEqual(site["unmatched_visit_status"], "no_matched_detection")
        self.assertEqual(result, photo_sites.group(rows[::-1], scans, []))
        self.assertEqual(result, photo_sites.group({r["source_id"]: r for r in rows}, scans, []))
        json.dumps(result, allow_nan=False)

    def test_single_visible_openings_do_not_need_shaft_direction_or_appearance_boxes(self):
        a = _scan()
        a["openings"] = [{"x": 140, "y": 170, "shafts": []}]
        b = _transform(a)
        rows = [_row("a", a), _row("b", b)]
        result = photo_sites.group(rows, {"a": a, "b": b}, [])
        site, = result["sites"]
        track, = site["tracks"]
        self.assertEqual(track["kind"], "opening")
        self.assertEqual([v["shaft_count"] for v in track["detections"]], [0, 0])
        self.assertTrue(all(v["appearance_spot_count"] is None for v in site["views"]))

    def test_same_label_different_geometry_and_fenced_inputs(self):
        a = _scan()
        b = copy.deepcopy(a)
        rng = random.Random(4)
        for m in b["landmarks"]:
            m.update(x=rng.uniform(0, 300), y=rng.uniform(0, 300))
        rows = [_row("a", a, region="hand"), _row("b", b, region="hand")]
        scans = {"a": a, "b": b, "other": a}
        result = photo_sites.group(rows, scans, [{"before": "other#image", "after": "a#image", "status": "compared"}])
        self.assertEqual(result["direct_pairs"], [])
        self.assertEqual([s["status"] for s in result["sites"]], ["unlinked", "unlinked"])
        self.assertNotIn("other#image", json.dumps(result))
        self.assertEqual(sum(result["coverage"]["registration_failures"].values()), 1)

    def test_metadata_guards_and_contradictory_bridge(self):
        scan = _scan()
        a = _row("a", scan, region="forearm", side="left", detail="one")
        b = _row("b", scan, region="body")
        c = _row("c", scan, region="forearm", side="right")
        self.assertTrue(photo_sites.compatible(a, b))
        self.assertTrue(photo_sites.compatible(a, _row("d", scan, region="arm")))
        uncertain = _row("d", scan)
        uncertain["body_site"]["multiple_people"] = True
        self.assertFalse(photo_sites.compatible(a, uncertain))
        for change in ({"subject": "other"}, {"detector": "other"}, {"detail": "two"},
                       {"side": "right"}, {"region": "face"}):
            self.assertFalse(photo_sites.compatible(a, _row("d", scan, **change)))
        rows = [a, b, c]
        scans = {r["source_id"]: scan for r in rows}
        result = photo_sites.group(rows, scans, [])
        self.assertEqual(result["direct_pairs"], [])
        self.assertEqual(result["coverage"]["ambiguous_bridge_pairs"], [["a", "b"], ["b", "c"]])
        self.assertEqual(photo_sites.shortlist(rows, scans), [("a", "b"), ("b", "c")])

    def test_site_sort_uses_a_matched_spot_and_keeps_acquisitions_separate(self):
        scan = _scan()
        scan["openings"] = []
        scan["spots"] = [_spot(scan, 140 + 155j)]
        located = copy.deepcopy(scan)
        located["spots"][0]["body_site"] = {"region": "forearm", "side": None, "basis": "vision"}
        rows = [dict(_row("a", scan), modality="clinical"), dict(_row("b", scan), modality="clinical"),
                dict(_row("c", scan), modality="dermoscopy")]
        sites = photo_sites.group(rows, {"a": located, "b": scan, "c": scan}, [])
        self.assertEqual(sites["by_body_site"], [{"subject": "study", "region": "forearm", "side": None,
                                                  "source_ids": ["a", "b"]}])
        self.assertFalse(photo_sites.compatible(rows[0], rows[2]))

    def test_bridged_views_and_opening_tracks(self):
        a = _scan()
        c = copy.deepcopy(a)
        for i, m in enumerate(c["landmarks"]):
            m.update(x=m["x"] + 2, y=m["y"] + 1, descriptor=[3. + i, 7.])
        b = copy.deepcopy(a)
        b["landmarks"].extend(c["landmarks"])
        b["openings"][24]["shafts"].append({"axis_deg": 15, "direction_deg": 15})
        for opening in b["openings"]:
            if opening["y"] == 86:
                opening["shafts"] = [{"axis_deg": 0, "direction_deg": 180}]
        b["openings"][23]["x"] -= 9
        scans = {"a": a, "b": b, "c": c}
        rows = [_row("a", a, "2026-06-02"), _row("b", b), _row("c", c, "2026-05-01")]
        result = photo_sites.group(rows, scans, [])
        self.assertEqual([(p["first"], p["second"]) for p in result["direct_pairs"]], [("a", "b"), ("b", "c")])
        site, = result["sites"]
        self.assertEqual(site["timeline"]["dated_groups"], [["c"], ["a"]])
        self.assertEqual(site["source_ids"], ["a", "b", "c"])
        signals = {s for t in site["tracks"] for d in t["detections"] for s in d["signals"]}
        self.assertTrue({"multiple_shafts", "spacing_closer", "sweep_member"} <= signals)
        center = next(t for t in site["tracks"] if any("multiple_shafts" in d["signals"] for d in t["detections"]))
        self.assertEqual([d["opening_index"] for d in center["detections"]], [24, 24, 24])
        self.assertEqual(center["kind"], "opening")

    def test_spot_ambiguity_hull_and_held_out_spatial_support(self):
        a = _scan()
        a["openings"] = []
        edge = a["landmarks"][0]
        inner = a["landmarks"][-1]
        centers = [complex(edge["x"], edge["y"]), complex(inner["x"], inner["y"]),
                   3 + 2j, 140 + 155j, 190 + 185j]
        a["spots"] = [_spot(a, p) for p in centers]
        b = copy.deepcopy(a)
        b["spots"].append(copy.deepcopy(b["spots"][3]))
        rows = [_row("a", a), _row("b", b)]
        result = photo_sites.group(rows, {"a": a, "b": b}, [])
        edge, = result["direct_pairs"]
        self.assertEqual(edge["spot_pairs"], [[1, 1], [4, 4]])

    def test_dated_comparison_reused_and_contradictory_track_withheld(self):
        scan = _scan()
        result = compare(scan, scan)
        scans = {s: scan for s in ("a", "b", "c")}
        rows = [_row(s, scan, f"2026-05-0{3-i}") for i, s in enumerate(scans)]
        comparisons = []
        for first, second in (("b", "a"), ("c", "a"), ("c", "b")):
            comparison = dict(result, before=first + "#image", after=second + "#image")
            if (first, second) == ("c", "a"):
                comparison["openings"] = [dict(r, after_index=1-r["after_index"]) if r["after_index"] < 2
                                          else r for r in result["openings"]]
            comparisons.append(comparison)
        with patch.object(photo_sites, "align_views", side_effect=AssertionError("registration was already available")):
            result = photo_sites.group(rows, scans, comparisons)
        site, = result["sites"]
        self.assertEqual(site["track_conflicts"][0]["kind"], "opening")
        self.assertEqual(len(site["track_conflicts"][0]["candidates"]), 6)
        self.assertEqual(len(site["tracks"]), 47)
        self.assertEqual(result["coverage"]["reused_comparisons"], 3)
        edge = result["direct_pairs"][0]
        self.assertEqual((edge["first"], edge["second"], edge["origin"]), ("b", "a", "dated_comparison"))

    def test_sparse_retrieval_and_honest_coverage(self):
        groups = 12
        scans = {}
        size = 120
        for i in range(size):
            scan = _scan()
            scan["openings"] = []
            for m in scan["landmarks"]:
                m["descriptor"] = [v + 2 * (i % groups) for v in m["descriptor"]]
            scans[f"src-{i:03d}"] = scan
        rows = [_row(s, scan) for s, scan in scans.items()]
        shortlist = photo_sites.shortlist(rows[::-1], scans)
        self.assertTrue(("src-000", "src-060") in shortlist)
        self.assertEqual(shortlist, photo_sites.shortlist(rows, scans))
        result = photo_sites.group(rows, scans, [])
        self.assertEqual(len(result["sites"]), groups)
        self.assertTrue(all(len(s["source_ids"]) == size // groups for s in result["sites"]))
        coverage = result["coverage"]
        self.assertEqual(coverage["registration_attempts"], len(shortlist))
        self.assertLess(coverage["registration_attempts"], size * 5)
        self.assertEqual(coverage["not_proposed_pairs"], size * (size - 1) // 2 - len(shortlist))

    def test_unknown_dates_and_overlapping_precision_do_not_order_visits(self):
        scan = _scan()
        rows = [_row("a", scan, "2026-05-05T10:00:00Z"), _row("b", scan, "2026-05-05"),
                _row("c", scan, "2026-05-06T01:00:00+00:00"), _row("d", scan)]
        result = photo_sites.group(rows, {r["source_id"]: scan for r in rows}, [])
        site, = result["sites"]
        self.assertEqual(site["timeline"], {"dated_groups": [["a", "b", "c"]], "undated": ["d"]})

    def test_texture_shortlist_can_distinguish_views_in_the_same_coarse_brightness_bin(self):
        rng = random.Random(6)
        scans = {}
        for i in range(32):
            descriptor = [rng.uniform(.01, .09) for _ in range(128)]
            scans[str(i).zfill(2)] = {"landmarks": [{"family": photo_sites.TEXTURE_FAMILY, "descriptor": descriptor}]}
        scans["32"] = {"landmarks": [{"family": photo_sites.TEXTURE_FAMILY,
                                      "descriptor": [v * 1.03 for v in scans["00"]["landmarks"][0]["descriptor"]]}]}
        rows = [{"source_id": sid, "subject": "survey", "measurement": {"detector_sha256": "same"}} for sid in scans]
        self.assertIn(("00", "32"), photo_sites.shortlist(rows, scans))
