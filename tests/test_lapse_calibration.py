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

    def test_locate_and_study_align_wide_twisted_and_foreshortened_views(self):
        import cmath
        import math
        from collator import photo_lapse
        from extractors import visual

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            ref_shot = Shot(MIDDLE, MIDDLE, 440, 0, 900)
            ref_path = ref_shot.take(self.plain, p / "ref.jpg")
            ref_asked = asked(ref_shot, ref_path, WIDE)

            wide_shot = Shot(MIDDLE - 110, MIDDLE + 85, 880, 22, 1600)
            wide_path = wide_shot.take(self.bright, p / "wide.jpg")
            twist_shot = Shot(MIDDLE + 40, MIDDLE - 30, 520, -34, 1000)
            twist_path = twist_shot.take(self.dim, p / "twist.jpg")

            skew_path = p / "skew.jpg"
            rot = cmath.exp(1j * math.radians(15))
            span_x, span_y = 540 / 0.78, 540

            def skew_lies(z):
                u = z - complex(0.5, 0.5)
                return complex(MIDDLE, MIDDLE) + rot * complex(u.real * span_x, u.imag * span_y)

            c0, rx, dy = ((w.real / WORLD, w.imag / WORLD) for w in (skew_lies(0j), skew_lies(1 + 0j), skew_lies(1j)))
            lesion = Painted(77).save(p / "lesion.png", rust=28, stops=0.3)
            skew_path.write_bytes(visual.warp(lesion, c0, (rx[0] - c0[0], rx[1] - c0[1]), (dy[0] - c0[0], dy[1] - c0[1]), 1100))
            neg_path = Shot(MIDDLE, MIDDLE, 500, 0, 900).take(self.other, p / "neg.jpg")

            cands = [{"path": str(x), "least_pixels": 160} for x in (wide_path, twist_path, skew_path, neg_path)]
            located = lapse.locate([ref_asked], cands, WIDE)
            self.assertIsNone(located[3])
            for idx in range(3):
                self.assertIsNotNone(located[idx])
                self.assertGreaterEqual(located[idx]["hits"], 30)

            study_pics = [(ref_asked, 0, False, True)] + [
                ({"path": cands[i]["path"], **{k: located[i][k] for k in ("corner", "across", "down")}}, i + 1, False)
                for i in range(3)
            ]
            found = lapse.study(study_pics, WIDE, BOX)
            self.assertEqual([r["at"] for r in found["pictures"]], [0, 1, 2, 3])
            self.assertEqual(found["left_out"], [])

            lies_fns = [ref_shot.lies, wide_shot.lies, twist_shot.lies, skew_lies]
            lands = []
            for entry in found["pictures"]:
                idx = entry["at"]
                place = photo_lapse._laid(study_pics[idx][0], found["box"])
                pts = []
                for n in range(25):
                    u, v = (n % 5) / 4 + entry["bend"]["x"][n], (n // 5) / 4 + entry["bend"]["y"][n]
                    pts.append(lies_fns[idx](complex(*(place["corner"][k] + u * place["across"][k] + v * place["down"][k] for k in (0, 1)))))
                lands.append(pts)
            size = found["box"][2] * WINDOW * WIDE
            middle = [sum(col) / len(lands) for col in zip(*lands)]
            max_err = max(abs(pt - middle[n]) for pts in lands for n, pt in enumerate(pts)) / size
            self.assertLess(max_err, 0.008)

    def test_relative_foreshortening_gate_is_symmetric_across_reference_choice(self):
        from extractors import visual

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)

            def stretched(path, factor, src):
                sx, sy = 460 * factor, 460
                c0 = ((MIDDLE - sx / 2) / WORLD, (MIDDLE - sy / 2) / WORLD)
                path.write_bytes(visual.warp(src, c0, (sx / WORLD, 0.0), (0.0, sy / WORLD), 1000))
                return {"path": str(path), "corner": [0.5 - WINDOW * WIDE / 920, 0.5 - WINDOW * WIDE / 920],
                        "across": [WINDOW * WIDE / 460, 0.0], "down": [0.0, WINDOW * WIDE / 460]}

            a = stretched(p / "a.jpg", 1.19, self.plain)
            b = stretched(p / "b.jpg", 1 / 1.19, self.bright)
            for first, second in ((a, b), (b, a)):
                found = lapse.study([(first, 0, False, True), (second, 1, False, False)], WIDE, BOX)
                self.assertEqual(([r["at"] for r in found["pictures"]], found["left_out"]), ([0, 1], []))


