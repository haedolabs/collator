"""Alignment and lighting checks on invented panels."""
import tempfile
import unittest
from pathlib import Path

from extractors import lapse
from test_photo_lapse import MIDDLE, WINDOW, Painted, asked
from test_photo_sites import WORLD, Shot

WIDE = 1.3
BOX = [(1 - 1 / WIDE) / 2] * 2 + [1 / WIDE]


class CalibrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        path = Path(folder.name)
        panel = Painted(77)
        cls.plain = panel.save(path / "plain.png")
        cls.bright = panel.save(path / "bright.png", stops=0.5)
        cls.dim = panel.save(path / "dim.png", stops=-0.5)
        cls.spot = panel.save(path / "spot.png", rust=105, left=(0.7, 0.7, 0.7), stops=0.4)
        cls.dark = panel.save(path / "dark.png", stops=-5)
        cls.bare = panel.save(path / "blank.png", bare=WORLD)
        cls.other = Painted(79).save(path / "other.png")
        # Preserve the geometric details, but remove all information in two channels.
        cls.blue = panel.save(path / "blue.png", rust=WORLD, left=(0, 0, 1))

    @staticmethod
    def square(path, shift=0):
        return asked(Shot(x=MIDDLE + shift, span=WORLD), path, WIDE)

    def test_all_good_views_of_the_day_are_in_one_light_and_window(self):
        photos = [(self.square(self.dim, -3), 0, False), (self.square(self.plain), 0, True),
                  (self.square(self.bright, 4), 0, False), (self.square(self.plain, 2), 1, False)]
        found = lapse.study(photos, WIDE, BOX)
        self.assertEqual([p["at"] for p in found["pictures"]], [1, 3])
        self.assertEqual([p["at"] for p in found["alternates"]], [0, 2])
        self.assertEqual(found["left_out"], [])
        for one in found["pictures"] + found["alternates"]:
            i = one["at"]
            self.assertGreater(one["alike"], 0)
            # Knowing the displacements and exposure changes, recover the common center and light.
            self.assertAlmostEqual(one["bend"]["x"][12] * WINDOW - [-3, 0, 4, 2][i], -0.75, delta=0.4)
            for channel in "rgb":
                for stop in one["light"][channel]:
                    self.assertAlmostEqual(stop, [0.5, 0, -0.5, 0][i], delta=0.05)

    def test_a_large_dark_spot_does_not_get_corrected_as_lighting(self):
        found = lapse.study([(self.square(self.plain), 0, False), (self.square(self.spot), 1, False)], WIDE, BOX)
        first, second = found["pictures"]
        # Even under the spot, correct the known exposure change alone.
        for channel in "rgb":
            for a, b in zip(first["light"][channel], second["light"][channel]):
                self.assertAlmostEqual(a - b, 0.4, delta=0.08)

    def test_every_picture_of_a_burst_meets_the_other_date(self):
        photos = [(self.square(self.plain, i), 0, False) for i in range(10)] + [(self.square(self.bright), 1, False)]
        found = lapse.study(photos, WIDE, BOX)
        self.assertEqual(len(found["pictures"]), 2)
        self.assertEqual(sorted(p["at"] for p in found["pictures"] + found["alternates"]), list(range(11)))

    def test_wider_search_can_recover_a_wrong_initial_shift(self):
        found = lapse.study([(self.square(self.plain), 0, False), (self.square(self.dim, 35), 1, False)], WIDE, BOX)
        self.assertEqual([p["at"] for p in found["pictures"]], [0, 1])
        first, second = found["pictures"]
        for a, b in zip(first["bend"]["x"], second["bend"]["x"]):
            self.assertAlmostEqual((b - a) * WINDOW, 35, delta=0.8)

    def test_flat_pictures_keep_the_reason_for_the_chosen_one(self):
        result = lapse.study([(self.square(self.bare), 0, False), (self.square(self.bare), 0, True)], WIDE, BOX)
        self.assertEqual(result["left_out"], [{"at": 1, "why": "blurred"}])

    def test_a_day_cannot_confirm_itself(self):
        pictures = [(self.square(path), 0, False) for path in (self.plain, self.dim, self.bright)]
        for case in (pictures, pictures[:1], pictures + [(self.square(self.other), 1, True, True)]):
            found = lapse.study(case, WIDE, BOX)
            self.assertEqual(found["pictures"] + found["alternates"], [])
            self.assertEqual(len(found["left_out"]), len({day for _, day, *_ in case}))

    def test_picks_and_references_must_match_both_detail_and_light(self):
        for path in (self.bare, self.dark, self.blue):
            with self.subTest(path=path.name):
                found = lapse.study([(self.square(path), day, True, True) for day in range(2)], WIDE, BOX)
                self.assertEqual(found["pictures"] + found["alternates"], [])
                self.assertEqual([p["at"] for p in found["left_out"]], [0, 1])

    def test_another_place_does_not_outvote_a_confirmed_reference(self):
        paths = [self.plain] + [self.other] * 5 + [self.dim]
        pictures = [(self.square(path), day, False, day == 0) for day, path in enumerate(paths)]
        found = lapse.study(pictures, WIDE, BOX)
        self.assertEqual([p["at"] for p in found["pictures"]], [0, 6])

    def test_unrelated_views_cannot_piggyback_on_a_good_pair(self):
        pictures = [(self.square(path), day, True) for day, path in enumerate((self.plain, self.other, self.dim, self.bare))]
        found = lapse.study(pictures, WIDE, BOX)
        self.assertEqual([p["at"] for p in found["pictures"]], [0, 2])
        self.assertEqual(found["alternates"], [])
        self.assertEqual([p["at"] for p in found["left_out"]], [1, 3])
