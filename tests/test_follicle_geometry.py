"""Upright image coordinates and descriptors from invented patches."""

import cmath
import copy
import json
import math
import random
import unittest
import unittest.mock

from collator.follicle_geometry import TEXTURE_FAMILY, align_views, compare, match_spots, summarize


def _scan():
    scan = {"width": 320, "height": 320, "analysis_width": 320, "analysis_height": 320,
            "openings": [], "landmarks": []}
    rng = random.Random(42)
    for x, y in [(15, 18), (155, 15), (291, 22), (23, 148),
                 (289, 151), (19, 293), (145, 296), (296, 287), (132, 65)]:
        scan["landmarks"].append({"x": x, "y": y, "descriptor": [rng.random() for _ in range(8)]})
    for y in range(50, 271, 36):
        for x in range(50, 271, 36):
            scan["openings"].append({"x": x, "y": y, "shafts": [{"direction_deg": 90, "axis_deg": 90}]})
    return scan


def _transform(scan, roll=27, scale=1.35):
    after = copy.deepcopy(scan)
    after.update(width=640, height=640, analysis_width=480, analysis_height=480)
    factor = cmath.rect(scale, math.radians(roll))
    for item in after["landmarks"] + after["openings"]:
        point = factor * complex(item["x"], item["y"]) + complex(215, 6)
        item.update(x=point.real, y=point.imag)
    for opening in after["openings"]:
        for shaft in opening["shafts"]:
            shaft["axis_deg"] = (shaft["axis_deg"] + roll) % 180
            if shaft["direction_deg"] is not None:
                shaft["direction_deg"] = (shaft["direction_deg"] + roll) % 360
    after["landmarks"].reverse()
    after["openings"].reverse()
    return after


class SummaryTests(unittest.TestCase):
    def test_local_band_and_uniform_field(self):
        scan = _scan()
        uniform = summarize(scan)
        self.assertEqual(uniform["direction_field"]["status"], "uniform")
        self.assertEqual(uniform["sweeps"], [])
        strip = [i for i, p in enumerate(scan["openings"]) if p["y"] == 158]
        for i in strip:
            scan["openings"][i]["shafts"][0].update(direction_deg=270)
        mixed = summarize(_transform(scan))
        self.assertEqual(mixed["direction_field"]["status"], "mixed")
        self.assertEqual(len(mixed["sweeps"]), 1)
        band = mixed["sweeps"][0]
        self.assertEqual(band["member_indexes"], sorted(48 - i for i in strip))
        self.assertAlmostEqual(band["direction_deg"], 297)
        self.assertAlmostEqual(band["band_axis_deg"], 27)
        self.assertAlmostEqual(band["directed_opening_fraction"], 1 / 7)
        self.assertEqual(band["flank_median_contrast_deg"], [180, 180])
        self.assertEqual(mixed["directed_shaft_count"], 49)

    def test_two_bands_and_uncontrasted_edge(self):
        scan = _scan()
        for p in scan["openings"]:
            if p["y"] in (86, 230):
                p["shafts"][0].update(direction_deg=180, axis_deg=0)
        result = summarize(scan)
        self.assertEqual(len(result["sweeps"]), 2)
        for p in scan["openings"]:
            p["shafts"][0].update(direction_deg=180 if p["y"] == 50 else 90)
        self.assertEqual(summarize(scan)["sweeps"], [])

    def test_spacing_irregularity_and_boundary(self):
        scan = _scan()
        scan["openings"][24]["x"] += 14
        scan["openings"][0].update(x=1, y=1)
        result = summarize(scan)
        self.assertEqual(result["opening_count"], 49)
        self.assertEqual(result["spacing"]["median_px"], 36)
        rows = result["spacing"]["per_opening"]
        self.assertEqual(rows[24]["neighbor_index"], 25)
        self.assertEqual(rows[24]["distance_px"], 22)
        self.assertEqual(rows[24]["irregularity"], "closer")
        self.assertTrue(rows[0]["edge_limited"])
        self.assertIsNone(rows[0]["irregularity"])

    def test_empty_and_undirected(self):
        scan = _scan()
        scan["openings"] = []
        self.assertIsNone(summarize(scan)["spacing"]["median_px"])
        scan["openings"] = [{"x": 0, "y": 0, "shafts": [{"axis_deg": 20, "direction_deg": None}]}]
        result = summarize(scan)
        self.assertEqual(result["directed_shaft_count"], 0)
        self.assertEqual(result["sweeps"], [])
        self.assertIsNone(result["spacing"]["per_opening"][0]["neighbor_index"])
        json.dumps(result, allow_nan=False)


class ComparisonTests(unittest.TestCase):
    def test_roll_zoom_and_reordering(self):
        scan = _scan()
        after = _transform(scan)
        result = compare(scan, after)
        self.assertEqual(result["status"], "compared", result)
        self.assertEqual(result, compare(scan, after))
        self.assertAlmostEqual(result["alignment"]["scale"], 1.35)
        self.assertAlmostEqual(result["alignment"]["roll_deg"], 27)
        self.assertEqual(result["matched_opening_count"], 49)
        self.assertEqual(result["direction_comparison_count"], 49)
        self.assertEqual(result["opposed_direction_count"], 0)
        for row in result["openings"]:
            self.assertEqual(row["after_index"], 48 - row["before_index"])
            self.assertAlmostEqual(row["shaft"]["direction_delta_deg"], 0)
            self.assertAlmostEqual(row["distance_before_px"], 0)
        self.assertTrue(result["neighbors"])
        for edge in result["neighbors"]:
            self.assertAlmostEqual(edge["delta_before_px"], 0)
        json.dumps(result, allow_nan=False)

    def test_flip_gap_and_missing_opening(self):
        before = _scan()
        changed = copy.deepcopy(before)
        changed["openings"][24]["x"] += 8
        changed["openings"][24]["shafts"][0]["direction_deg"] += 180
        del changed["openings"][1]
        result = compare(before, _transform(changed))
        self.assertEqual(result["status"], "compared", result)
        self.assertEqual(result["before_unmatched_count"], 1)
        self.assertEqual(result["after_unmatched_count"], 0)
        row = next(r for r in result["openings"] if r["before_index"] == 24)
        self.assertAlmostEqual(row["dx_before_px"], 8)
        self.assertAlmostEqual(row["shaft"]["axis_delta_deg"], 0)
        self.assertAlmostEqual(abs(row["shaft"]["direction_delta_deg"]), 180)
        self.assertEqual(result["opposed_direction_count"], 1)
        edge = next(r for r in result["neighbors"] if r["before_indexes"] == [23, 24])
        self.assertAlmostEqual(edge["before_px"], 36)
        self.assertAlmostEqual(edge["delta_before_px"], 8)

    def test_ambiguous_shafts_and_openings_excluded(self):
        before = _scan()
        after = copy.deepcopy(before)
        after["openings"][0]["shafts"] *= 2
        after["openings"][1]["shafts"][0]["direction_deg"] = None
        after["openings"].append(copy.deepcopy(after["openings"][2]))
        after["openings"].append({"x": 1, "y": 1, "shafts": []})
        result = compare(before, after)
        self.assertEqual(result["status"], "compared", result)
        rows = {r["before_index"]: r for r in result["openings"]}
        self.assertIsNone(rows[0]["shaft"])
        self.assertIsNone(rows[1]["shaft"]["direction_delta_deg"])
        self.assertNotIn(2, rows)
        self.assertEqual(result["direction_comparison_count"], 46)
        self.assertEqual(result["after_unmatched_count"], 3)
        self.assertEqual(result["after_supported_count"], 50)

    def test_landmark_outlier(self):
        before = _scan()
        after = _transform(before)
        after["landmarks"][0]["x"] += 40
        result = compare(before, after)
        self.assertEqual(result["status"], "compared", result)
        self.assertEqual(len(result["alignment"]["landmark_pairs"]), 8)

    def test_competing_landmark_patches(self):
        before = _scan()
        rng = random.Random(11)
        for i in range(6):
            before["landmarks"].append({"x": 50 + 70 * (i % 3), "y": 65 + 120 * (i // 3),
                                        "descriptor": [rng.random() for _ in range(8)]})
        after = copy.deepcopy(before)
        for mark in after["landmarks"][-6:]:
            mark["x"] += 55
        result = compare(before, after)
        self.assertEqual(result["status"], "not_comparable")
        self.assertIn("second landmark alignment", result["reason"])

    def test_distant_isolated_detections(self):
        before = _scan()
        before["openings"] = before["openings"][::16]
        after = copy.deepcopy(before)
        for p in after["openings"]:
            p["x"] += 20
        result = compare(before, after)
        self.assertEqual(result["status"], "not_comparable")

    def test_negative_controls(self):
        before = _scan()
        for kind in ("missing", "repeated", "unrelated", "collocated", "narrow", "reflected",
                     "no_openings", "weak_opening_overlap"):
            with self.subTest(kind=kind):
                after = copy.deepcopy(before)
                marks = after["landmarks"]
                if kind == "missing":
                    del marks[4:]
                elif kind == "repeated":
                    for p in marks:
                        p["descriptor"] = marks[0]["descriptor"]
                elif kind == "unrelated":
                    rng = random.Random(7)
                    for p in marks:
                        p.update(x=rng.randrange(320), y=rng.randrange(320))
                elif kind == "collocated":
                    for p in marks:
                        p.update(x=50, y=50)
                elif kind == "narrow":
                    for p in marks:
                        p.update(x=p["x"] / 8, y=p["y"] / 8)
                elif kind == "reflected":
                    for p in marks:
                        p["x"] = 319 - p["x"]
                elif kind == "no_openings":
                    after["openings"] = []
                elif kind == "weak_opening_overlap":
                    del after["openings"][5:]
                result = compare(before, after)
                self.assertEqual(result["status"], "not_comparable")
                self.assertTrue(result["reason"])

    def test_texture_support_requires_independent_two_dimensional_areas(self):
        before = _scan()
        before["openings"] = []
        for i, mark in enumerate(before["landmarks"]):
            mark.update(family=TEXTURE_FAMILY, descriptor=[int(i == j) for j in range(16)])
        after = _transform(before)
        alignment = align_views(before, after)
        self.assertEqual(alignment["status"], "aligned", alignment)
        self.assertEqual(alignment["alignment"]["method"], TEXTURE_FAMILY)
        self.assertEqual(alignment["opening_pairs"], [])
        cluster = copy.deepcopy(before)
        for mark in cluster["landmarks"]:
            mark.update(x=80 + mark["x"] / 8, y=80 + mark["y"] / 8)
        self.assertEqual(align_views(cluster, _transform(cluster))["status"], "not_comparable")

    def test_affine_view_alignment_does_not_measure_shaft_change(self):
        before = _scan()
        after = copy.deepcopy(before)
        for i, (mark, other) in enumerate(zip(before["landmarks"], after["landmarks"])):
            labels = {"family": TEXTURE_FAMILY, "descriptor": [int(i == j) for j in range(16)]}
            mark.update(labels)
            other.update(labels, x=24 + .90 * mark["x"] + .17 * mark["y"], y=18 + .82 * mark["y"])
        before["spots"] = [{"box": [.45, .45, .1, .1]}]
        after["spots"] = [{"box": [(.90 * 160 + .17 * 160 + 24) / 320 - .05,
                                   (.82 * 160 + 18) / 320 - .05, .1, .1]}]
        result = align_views(before, after)
        self.assertEqual(result["status"], "aligned", result)
        self.assertIn("affine_skew", result["alignment"])
        self.assertEqual(match_spots(before, after, result["alignment"]), [[0, 0]])
        self.assertEqual(compare(before, after)["status"], "not_comparable")


class DescriptorPairTests(unittest.TestCase):
    def test_the_matrix_finds_exactly_the_nearest_the_plain_loop_finds(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("NumPy is optional")
        from collator import follicle_geometry as g

        rng = random.Random(11)

        def marks(n):
            rows = []
            for _ in range(n):
                size = rng.choice([0, 2, 3, 3, 3])
                rows.append({"descriptor": [rng.choice([0.0, 1.0, 2.0, rng.random()]) * rng.choice([1, 1000]) for _ in range(size)]})
            return rows

        for near in (g.NEAR, 1):  # with one candidate, nearly every descriptor is measured against all of them again
            with unittest.mock.patch.object(g, "NEAR", near):
                for _ in range(1500):
                    before, after = marks(rng.randint(0, 9)), marks(rng.randint(0, 9))
                    if before and rng.random() < 0.3:
                        after += copy.deepcopy(rng.sample(before, min(3, len(before))))  # exact ties
                    self.assertEqual(g._nearest_two_matrix(numpy, before, after), g._nearest_two(before, after))
