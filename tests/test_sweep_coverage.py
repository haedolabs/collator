"""A moving frame can keep its size while losing the area it covered."""
import math
import unittest
from unittest import mock

from collator import photo_frames, sweep_coverage as coverage


def sweep(offsets, rate=30, reverse=False):
    times = [1000 * i / rate for i in range(len(offsets))]

    def pane(xs, way):
        rows = [[ms, 1, 0, x, 0, 1] for ms, x in zip(times, xs)]
        low, high = (times[0], times[-1]) if way > 0 else (times[-1], times[0])
        return {"way": way, "from_ms": low, "to_ms": high, "pass": {"aspects": [1, 1], "frames": rows}}

    sides = [pane([0] * len(times), 1), pane(offsets, -1 if reverse else 1)]
    return ({"window": {"close": [0, 0, 1, 1]}}, {"mark": "example", "timed": True, "how": "steadied", "sides": sides},
            {"ready": True, "rate": rate, "count": len(times), "moments": [times, times[::-1] if reverse else times[:]]})


class CoverageTests(unittest.TestCase):
    def test_area_is_shared_over_time(self):
        # Every frame shows 75%, but the two ends of the interval share only its middle half.
        self.assertEqual(coverage.most(*sweep([.25] * 7 + [-.25] * 8)), {"frame": 7, "percent": 50})

    def test_rotation_about_the_middle(self):
        site, plan, video = sweep([0] * 15)
        for row in plan["sides"][1]["pass"]["frames"]:
            a = math.sqrt(.5)
            row[1:5] = [a, a, .5, .5 - a]
        self.assertEqual(coverage.most(site, plan, video)["percent"], round(200 * (math.sqrt(2) - 1), 1))

    def test_reverse_uses_decoded_moments(self):
        for reverse, frame in ((False, 17), (True, 7)):
            result = coverage.most(*sweep([.5] * 10 + [0] * 15, reverse=reverse))
            self.assertEqual(result, {"frame": frame, "percent": 100})

    def test_missing_clock_film_or_match_gives_no_jump(self):
        site, plan, video = sweep([0] * 20)
        for change in ({"ready": False}, {"moments": None}, {"moments": [[1]]}, {"rate": 0}, {"count": 5000}):
            self.assertIsNone(coverage.most(site, plan, {**video, **change}))
        for change in ({"how": "filmed"}, {"timed": False}, {"sides": plan["sides"][:1]}):
            self.assertIsNone(coverage.most(site, {**plan, **change}, video))
        video["moments"][1][-1] = 0
        self.assertIsNone(coverage.most(site, plan, video))

    def test_short_or_touching_only(self):
        self.assertIsNone(coverage.most(*sweep([0] * 14)))
        self.assertIsNone(coverage.most(*sweep([1] * 30)))
        site, plan, video = sweep([1] * 30)
        for row in plan["sides"][1]["pass"]["frames"]:
            row[4] = 1
        self.assertIsNone(coverage.most(site, plan, video))

    def test_non_square_clip_and_non_unit_crop(self):
        site, plan, video = sweep([0] * 15)
        site["window"]["close"] = [.25, .25, .5, .5]
        plan["sides"][0]["pass"]["aspects"][0] = .625
        self.assertEqual(coverage.most(site, plan, video)["percent"], 75)

    def test_odd_rate_covers_at_least_half_a_second(self):
        self.assertIsNone(coverage.most(*sweep([0] * 12, rate=25)))
        self.assertEqual(coverage.most(*sweep([0] * 13, rate=25)), {"frame": 6, "percent": 100})

    def test_every_start_across_block_boundaries(self):
        for start in range(33):
            offsets = [.5] * start + [0] * 15 + [.5] * (32 - start)
            self.assertEqual(coverage.most(*sweep(offsets)), {"frame": start + 7, "percent": 100})

    def test_repeated_reads_reuse_geometry_until_the_clock_changes(self):
        site, plan, video = sweep([.5] * 15 + [0] * 15)
        first = coverage.most(site, plan, video)
        with mock.patch.object(photo_frames, "place", side_effect=AssertionError):
            self.assertEqual(coverage.most(site, plan, video), first)
        video["moments"][1] = [0] * video["count"]
        self.assertEqual(coverage.most(site, plan, video)["percent"], 50)
