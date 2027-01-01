"""A place shown changing, on invented photos of an invented painted panel with one rust spot: which picture shows each
day and why a day has none, how the pictures are lined up, what a person says of a day, and the video."""
import json
import math
import os
import platform
import random
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path
from unittest import mock

from collator import CollatorError, media, photo_auto, photo_fits, photo_frames, photo_lapse, photo_regions, photo_sites, records, sources, workspace
from extractors import lapse as drawing, visual
from _helpers import jpeg_size
from test_photo_sites import WORLD, Shot, SiteTests

MIDDLE = 450
WINDOW = 300  # the site's own window, in the panel's pixels


class Painted:
    """A panel of specks, blots, and scratches kept as numbers, so that rust or a hand can be painted on a copy."""

    def __init__(self, seed):
        draw = random.Random(seed)
        tone = [150.0 + draw.uniform(-22, 22) for _ in range(WORLD * WORLD)]
        for _ in range(1500):
            x, y, r, d = draw.uniform(0, WORLD), draw.uniform(0, WORLD), draw.choice((2.2, 3, 4, 6, 9, 14)), draw.uniform(-60, 60)
            for at, far in self.near(x, y, 2 * r):
                tone[at] += d * math.exp(-far / (r * r))
        self.base = bytes(max(0, min(255, int(v))) for v in tone for _ in range(3))

    @staticmethod
    def near(x, y, reach):
        for row in range(max(0, int(y - reach)), min(WORLD, int(y + reach) + 1)):
            for col in range(max(0, int(x - reach)), min(WORLD, int(x + reach) + 1)):
                far = (col - x) ** 2 + (row - y) ** 2
                if far <= reach * reach:
                    yield row * WORLD + col, far

    def save(self, path, rust=0.0, at=(MIDDLE, MIDDLE), bare=0.0, hand=0.0, stops=0.0, left=(0.9, 0.5, 0.4), pits=0):
        """The panel with a rust spot of this radius, one where the paint came off, a hand held over it from the left, and its
        light this many stops brighter. The rust has this much of the panel's red, green, and blue. `pits` are so many small
        dark spots all over it."""
        pixels, draw = bytearray(self.base), random.Random(pits)
        for _ in range(pits):
            for i, _ in self.near(draw.uniform(0, WORLD), draw.uniform(0, WORLD), draw.uniform(8, 13)):
                pixels[i * 3:i * 3 + 3] = bytes(self.base[i * 3 + c] * keep // 100 for c, keep in enumerate((55, 25, 22)))
        for i, far in self.near(*at, rust) if rust else ():
            for c, keep in enumerate(left):
                pixels[i * 3 + c] = int(pixels[i * 3 + c] * keep)
        for i, _ in self.near(MIDDLE, MIDDLE, bare) if bare else ():
            pixels[i * 3:i * 3 + 3] = b"\xe0\xe0\xda"
        for row in range(int(MIDDLE - hand), int(MIDDLE + hand)):
            pixels[row * WORLD * 3:int(row * WORLD + MIDDLE + hand) * 3] = b"\xd8\xb0\x90" * int(MIDDLE + hand)
        if stops:
            linear = [(v / 255 / 12.92 if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4) * 2 ** stops for v in range(256)]
            pixels = pixels.translate(bytes(max(0, min(255, round(255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055)))) for v in linear))
        rows = b"".join(b"\0" + pixels[n * WORLD * 3:(n + 1) * WORLD * 3] for n in range(WORLD))

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", WORLD, WORLD, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))
        return path


def asked(shot, path, wide=1.3):
    """The square studied, over a shot of the panel, as the helper is asked for it."""
    def on(x, y):
        z = (complex(MIDDLE + x * WINDOW * wide / 2, MIDDLE + y * WINDOW * wide / 2) - shot.middle) / shot.step + complex(.5, .5)
        return z.real, z.imag

    corner, right, down = on(-1, -1), on(1, -1), on(-1, 1)
    return {"path": str(path), "corner": list(corner), "across": [right[0] - corner[0], right[1] - corner[1]], "down": [down[0] - corner[0], down[1] - corner[1]]}


class StudyTests(unittest.TestCase):
    """What the helper says of pictures whose places are known."""

    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.shop.name)
        cls.panel = Painted(40)
        cls.number = 0

    @classmethod
    def tearDownClass(cls):
        cls.shop.cleanup()

    def file(self, suffix=".jpg"):
        type(self).number += 1
        return self.folder / f"{self.number}{suffix}"

    def shot(self, world, draw, off=0.02, side=900, **more):
        """A shot from about straight ahead and what its reading would say: a little off."""
        shot = Shot(MIDDLE + draw.uniform(-15, 15), MIDDLE + draw.uniform(-15, 15), draw.uniform(430, 560), draw.uniform(-30, 30), side)
        for key, value in more.items():
            setattr(shot, key, value)
        path = shot.take(world, self.file())
        read = Shot(shot.middle.real + draw.uniform(-off, off) * WINDOW, shot.middle.imag + draw.uniform(-off, off) * WINDOW, 1, 0, side)
        read.step = shot.step * complex(1 + draw.uniform(-off, off), draw.uniform(-off, off))
        return shot, asked(read, path)

    def apart(self, shown):
        """How far the same place of the window lies from where the pictures have it on the whole, in sides of the window
        shown: the largest over all pictures and places. `shown` are (the shot, its square, box, what was found)."""
        lands = []
        for shot, square, box, found in shown:
            place = photo_lapse._laid(square, box)
            points = []
            for n in range(25):
                u, v = (n % 5) / 4 + found["bend"]["x"][n], (n // 5) / 4 + found["bend"]["y"][n]
                points.append(shot.lies(complex(*(place["corner"][i] + u * place["across"][i] + v * place["down"][i] for i in (0, 1)))))
            lands.append(points)
        size = shown[0][2][2] * WINDOW * 1.3
        middle = [sum(points) / len(lands) for points in zip(*lands)]
        return max(abs(point - middle[n]) for points in lands for n, point in enumerate(points)) / size

    def test_one_picture_a_day_and_all_lie_together(self):
        draw = random.Random(1)
        worlds = [self.panel.save(self.file(".png"), rust=r) for r in (12, 14, 18, 24, 30)]
        pictures, shots = [], []
        for day, world in enumerate(worlds):
            for _ in range(1 + day % 3):
                shot, square = self.shot(world, draw)
                shots.append(shot)
                pictures.append((square, day, False))
        found = drawing.study(pictures, 1.3)
        self.assertEqual(([pictures[one["at"]][1] for one in found["pictures"]], found["left_out"]), ([0, 1, 2, 3, 4], []))
        self.assertLess(self.apart([(shots[one["at"]], pictures[one["at"]][0], [0, 0, 1], {"bend": {"x": [0] * 25, "y": [0] * 25}}) for one in found["pictures"]]), 0.08)
        self.assertGreater(self.apart([(shots[one["at"]], pictures[one["at"]][0], [0, 0, 1], {"bend": {"x": [0] * 25, "y": [0] * 25}}) for one in found["pictures"]]), 0.015)
        self.assertLess(self.apart([(shots[one["at"]], pictures[one["at"]][0], found["box"], one) for one in found["pictures"]]), 0.006)
        self.assertEqual(drawing.study(pictures, 1.3), found, "the same pictures give the same answer")

    def test_a_day_that_differs_most_is_shown_and_the_window_holds_what_changes(self):
        draw, at = random.Random(2), (MIDDLE + 70, MIDDLE - 60)
        pictures = []
        for day, rust in enumerate((9, 9, 10, 46, 12, 9)):  # one flare, gone again
            pictures.append((self.shot(self.panel.save(self.file(".png"), rust=rust, at=at), draw)[1], day, False))
        found = drawing.study(pictures, 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"]), (list(range(6)), []))
        left, top, side = found["box"]
        for point, start in ((at[0], left), (at[1], top)):
            place = ((point - MIDDLE) / (WINDOW * 1.3) + 0.5 - start) / side
            self.assertTrue(0.15 < place < 0.85, place)

    def test_a_large_change_of_color_keeps_its_strength(self):
        draw = random.Random(7)
        plain, spot = self.panel.save(self.file(".png")), self.panel.save(self.file(".png"), rust=90)  # over half of the window
        pictures = [(self.shot(spot if day == 3 else plain, draw)[1], day, False) for day in range(6)]
        found = drawing.study(pictures, 1.3)
        self.assertEqual([one["at"] for one in found["pictures"]], list(range(6)))
        left, top, side = found["box"]
        middle, reach = [(0.5 - start) / side for start in (left, top)], 90 / (WINDOW * 1.3 * side)

        def stands_out(one, how):
            """The green of the spot against its surround, in stops."""
            square, out = pictures[one["at"]][0], self.file(".bmp")
            jpeg = self.file()
            drawing.draw([({"path": square["path"], **photo_lapse._laid(square, found["box"]), **how}, jpeg)], 200)
            subprocess.run(["sips", "-s", "format", "bmp", str(jpeg), "--out", str(out)], check=True, capture_output=True)
            data = out.read_bytes()
            start, (wide, high), deep = struct.unpack("<I", data[10:14])[0], struct.unpack("<ii", data[18:26]), data[28] // 8
            inside, outside = [], []
            for y in range(2, 200, 4):
                for x in range(2, 200, 4):
                    far = math.hypot(x / 200 - middle[0], y / 200 - middle[1])
                    row = y if high < 0 else high - 1 - y
                    green = data[start + row * ((wide * deep + 3) // 4 * 4) + x * deep + 1] / 255
                    (inside if far < 0.8 * reach else outside if far > 1.25 * reach else []).append(((green + 0.055) / 1.055) ** 2.4)
            return math.log2(sum(inside) / len(inside) / (sum(outside) / len(outside)))

        one = found["pictures"][3]
        taken, evened = stands_out(one, {}), stands_out(one, {"bend": one["bend"], "light": one["light"]})
        self.assertLess(taken, -1.5)
        self.assertLess(evened, 0.9 * taken)
        other = found["pictures"][2]
        self.assertLess(abs(stands_out(other, {"bend": other["bend"], "light": other["light"]})), 0.15, "a day without it gets none of it")

    def test_a_light_of_nothing_leaves_every_tone_as_it_was(self):
        path, tones = self.file(".png"), [(255, 255, 255), (255, 200, 120), (240, 240, 240), (128, 128, 128), (30, 10, 0)]
        rows = b"".join(b"\0" + b"".join(bytes(tone) * 60 for tone in tones) for _ in range(300))
        chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 300, 300, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
        whole = {"path": str(path), "corner": [0.0, 0.0], "across": [1.0, 0.0], "down": [0.0, 1.0]}
        light = lambda stops: {"light": {"n": 4, **{c: [stops] * 16 for c in "rgb"}}}  # noqa: E731
        plain, none, more = self.file(), self.file(), self.file()
        drawing.draw([(whole, plain), ({**whole, **light(0.0)}, none), ({**whole, **light(1.0)}, more)], 300)
        self.assertEqual(plain.read_bytes(), none.read_bytes())
        self.assertNotEqual(plain.read_bytes(), more.read_bytes())

    def test_what_is_transparent_is_not_shown(self):
        path, row = self.file(".png"), b"\0" + b"\x96\x64\x50\xff" * 150 + b"\x96\x64\x50\x00" * 150
        chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 300, 300, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(row * 300)) + chunk(b"IEND", b""))
        drawn = drawing.draw([({"path": str(path), "corner": [0.0, 0.0], "across": [1.0, 0.0], "down": [0.0, 1.0]}, self.file())], 300)
        self.assertAlmostEqual(drawn[0]["shown"], 0.5, places=2)

    def test_why_a_day_is_left_out(self):
        draw = random.Random(3)
        world, hand = self.panel.save(self.file(".png"), rust=14), self.panel.save(self.file(".png"), rust=14, hand=110)
        dark = self.panel.save(self.file(".png"), rust=14, stops=-5)
        coarse = self.file()
        coarse_shot = Shot(MIDDLE, MIDDLE, 480, 8, 72)
        coarse_shot.take(world, coarse)
        blurred = self.file()
        blurred.write_bytes(visual.warp(coarse, (0.0, 0.0), (1.0, 0.0), (0.0, 1.0), 900))
        tilted, tilt = self.file(), 0.5
        tilted.write_bytes(visual.warp(world, ((MIDDLE - 250 / tilt) / WORLD, (MIDDLE - 250) / WORLD), (500 / tilt / WORLD, 0.0), (0.0, 500 / WORLD), 900))
        spoiled = {"hidden": self.shot(hand, draw)[1], "dark": self.shot(dark, draw)[1], "blurred": asked(coarse_shot, blurred),
                   "part": self.shot(world, draw, middle=complex(MIDDLE + 320, MIDDLE))[1], "small": self.shot(world, draw, side=300)[1],
                   "turned": asked(Shot(MIDDLE, MIDDLE, 500 / math.sqrt(tilt), 0, 900), tilted)}
        good = [self.shot(world, draw)[1] for _ in range(9)]
        # Each spoiled picture alone on a day of its own, among the days with a good one.
        pictures = [(square, day, False) for day, square in enumerate([*good, *spoiled.values()])]
        found = drawing.study(pictures, 1.3)
        self.assertEqual({list(spoiled)[row["at"] - 9]: row["why"] for row in found["left_out"]}, {why: why for why in spoiled})
        self.assertEqual([one["at"] for one in found["pictures"]], list(range(9)))
        # Each beside a good one of its day: the good one is shown.
        pictures = [(square, day, False) for day, square in enumerate(good)]
        pictures += [(square, day, False) for day, square in enumerate(spoiled.values())]
        found = drawing.study(sorted(pictures, key=lambda one: one[1]), 1.3)
        ordered = sorted(pictures, key=lambda one: one[1])
        self.assertEqual(([ordered[one["at"]][0]["path"] for one in found["pictures"]], found["left_out"]), ([square["path"] for square in good], []))
        # Of several that will not do, the one that comes nearest stands for the day: a sharp one that ends a little inside a
        # person's window rather than a blurred one that fills it.
        short = self.shot(world, draw, middle=complex(MIDDLE + 150, MIDDLE))[1]
        pictures = [(square, day, False) for day, square in enumerate([*good, spoiled["blurred"]])] + [(short, 9, False), (spoiled["dark"], 9, False)]
        self.assertEqual(drawing.study(pictures, 1.3, [0.12, 0.12, 0.76])["left_out"], [{"at": 10, "why": "part"}])

    def test_a_picture_a_person_chose_must_also_pass_the_checks(self):
        draw = random.Random(4)
        world, dark = self.panel.save(self.file(".png"), rust=14), self.panel.save(self.file(".png"), rust=14, stops=-3)
        pictures = [(self.shot(world, draw)[1], day, False) for day in range(5)]
        pictures.insert(3, (self.shot(dark, draw)[1], 2, True))
        pictures.append((self.shot(world, draw, middle=complex(MIDDLE + 150, MIDDLE))[1], 5, True))
        found = drawing.study(pictures, 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"]), ([0, 1, 2, 4, 5], [{"at": 6, "why": "part"}]))
        self.assertEqual(found["alternates"], [])

    def test_a_day_most_of_it_turned_dark_or_pale_is_shown(self):
        """The light of a picture is judged by the whole of it, so what the place itself turned is not taken for the dark, nor
        for too much light in a picture taken a little lighter."""
        for change in ({"rust": 105, "left": (.1, .1, .1)}, {"rust": 105, "left": (.3, .2, .2)}, {"rust": 150, "left": (.1, .1, .1)}, {"bare": 105, "stops": .6}):
            draw = random.Random(17)
            worlds = [self.panel.save(self.file(".png"), **(change if day == 3 else {})) for day in range(6)]
            found = drawing.study([(self.shot(world, draw)[1], day, False) for day, world in enumerate(worlds)], 1.3)
            with self.subTest(change=change):
                self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"]), (list(range(6)), []))

    def test_a_picture_in_the_dark_or_burnt_out_is_not_shown(self):
        draw = random.Random(17)
        worlds = [self.panel.save(self.file(".png"), stops={2: -3.5, 4: 2.2}.get(day, 0)) for day in range(7)]
        found = drawing.study([(self.shot(world, draw)[1], day, False) for day, world in enumerate(worlds)], 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"]), ([0, 1, 3, 5, 6], [{"at": 2, "why": "dark"}, {"at": 4, "why": "dark"}]))

    def test_a_day_a_part_of_it_lost_all_texture_is_shown(self):
        """What is laid over a place comes in from outside it. What lies within the place is a change of it, whatever it did
        to the look of the place, where no other picture of that day says otherwise."""
        draw = random.Random(19)
        for many in (1, 3):
            pictures = [(self.shot(self.panel.save(self.file(".png"), bare=105 if day == 3 else 0), draw)[1], day, False) for day in range(6) for _ in range(many)]
            found = drawing.study(pictures, 1.3)
            with self.subTest(many=many):
                self.assertEqual(([pictures[one["at"]][1] for one in found["pictures"]], found["left_out"]), (list(range(6)), []))

    def test_a_day_small_spots_came_up_all_over_is_shown_and_another_place_is_not(self):
        """Such a day is little like the others, with much coarse detail, and still its own marks lie where theirs do."""
        for n, pits in enumerate((420, 700, 1100)):
            draw = random.Random(23 + n)
            pictures = [(self.shot(self.panel.save(self.file(".png"), pits=pits if day == 3 else 0), draw)[1], day, False) for day in range(6)]
            found = drawing.study(pictures, 1.3)
            with self.subTest(pits=pits):
                self.assertEqual(([pictures[one["at"]][1] for one in found["pictures"]], found["left_out"]), (list(range(6)), []))
        draw, other = random.Random(29), Painted(41)
        pictures = [(self.shot((other if day == 3 else self.panel).save(self.file(".png")), draw)[1], day, False) for day in range(6)]
        found = drawing.study(pictures, 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], [one["at"] for one in found["left_out"]]), ([0, 1, 2, 4, 5], [3]))

    def test_where_no_two_days_lie_together_nothing_plays(self):
        """A choice expresses preference, never evidence that two photographs line up."""
        draw, worlds = random.Random(11), [panel.save(self.file(".png")) for panel in (self.panel, Painted(41), Painted(42))]
        here, elsewhere = (self.shot(world, draw)[1] for world in worlds[:2])
        partly = self.shot(worlds[2], draw, middle=complex(MIDDLE + 125, MIDDLE), step=460)[1]
        shot, square = self.shot(worlds[0], draw)
        shot.middle += .2 * WINDOW
        beside = asked(shot, square["path"])

        def shown(*squares, said=()):
            found = drawing.study([(square, day, day in said) for day, square in enumerate(squares)], 1.3)
            self.assertEqual(sorted(row["at"] for part in ("pictures", "left_out") for row in found[part]), list(range(len(squares))))
            return [one["at"] for one in found["pictures"]], found

        for name, other in {"another place": elsewhere, "laid beside it": beside}.items():
            with self.subTest(name):
                for said in ((), (0,), (1,), (0, 1)):
                    alone, found = shown(here, other, said=said)
                    self.assertEqual((alone, [row["why"] for row in found["left_out"]]), ([], ["unlike", "unlike"]))
        self.assertEqual((shown(here, partly)[0], shown(partly, here)[0]), ([], []))
        self.assertEqual(shown(here, elsewhere, partly)[0], [])
        self.assertEqual(shown(here, elsewhere, partly, said=(1, 2))[0], [])
        again = self.shot(worlds[0], draw)[1]
        self.assertEqual(shown(here, elsewhere, again)[0], [0, 2], "two that lie together outvote a third")
        between = [asked(Shot(MIDDLE, MIDDLE, 400, 0, 900), self.shot(world, draw, middle=complex(x, y), step=400)[1]["path"]) for world in worlds[1:] for x in (210, 690) for y in (210, 690)]
        # Pictures far apart are not all matched with each other at first, and those that show nothing give nothing to match by.
        blank = self.panel.save(self.file(".png"), bare=2 * MIDDLE)
        nothing = [self.shot(blank, draw)[1] for _ in range(9)]
        for name, days, most in (("of other places", between, 8), ("that show nothing", nothing, 9)):
            for many in range(6, most + 1):
                with self.subTest(name, between=many):
                    kept, _ = shown(here, *days[:many], again, said=range(1, many + 1))
                    self.assertEqual(kept, [0, many + 1], "the two lie together, whatever was chosen between them")
        self.assertEqual(shown(*between)[0], [])

    def test_of_two_days_both_are_shown_whatever_changed(self):
        for n, change in enumerate(({}, {"rust": 46}, {"rust": 150, "left": (.1, .1, .1)}, {"bare": 105}, {"pits": 700}, {"pits": 1100})):
            draw = random.Random(37 + n)
            pictures = [(self.shot(self.panel.save(self.file(".png"), **(change if day else {})), draw)[1], day, False) for day in range(2)]
            found = drawing.study(pictures, 1.3)
            with self.subTest(change=change):
                self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"]), ([0, 1], []))

    def test_a_change_beside_the_middle_takes_the_middle_along(self):
        """The window holds what changed, and the middle of the site's own window with some room around it. Of two days
        alone it cannot be told which of them changed, so there the middle comes first."""
        reach, spot = 25 / WINDOW / 1.3, [.5 + side * 140 / WINDOW / 1.3 for side in (1, -1)]
        for days in (2, 3, 6):
            draw = random.Random(days)
            worlds = [self.panel.save(self.file(".png"), rust=25 if day == days - 1 else 0, at=(MIDDLE + 140, MIDDLE - 140), left=(.3, .2, .2)) for day in range(days)]
            left, top, side = drawing.study([(self.shot(world, draw)[1], day, False) for day, world in enumerate(worlds)], 1.3)["box"]
            with self.subTest(days=days, box=(left, top, side)):
                for start in (left, top):
                    self.assertLessEqual(start, .5 - .09 / 1.3)
                    self.assertGreaterEqual(start + side, .5 + .09 / 1.3)
                for start, middle in zip((left, top), spot) if days > 2 else ():
                    self.assertLessEqual(start, middle - reach)
                    self.assertGreaterEqual(start + side, middle + reach)

    def test_a_window_a_person_set_stands(self):
        draw = random.Random(5)
        world = self.panel.save(self.file(".png"), rust=14)
        own = [(1 - 1 / 1.3) / 2] * 2 + [1 / 1.3]
        found = drawing.study([(self.shot(world, draw)[1], day, False) for day in range(4)], 1.3, own)
        for one, other in zip(found["box"], own):
            self.assertAlmostEqual(one, other, places=5)

    def test_a_picture_that_does_not_open_is_named(self):
        draw = random.Random(6)
        world, broken = self.panel.save(self.file(".png"), rust=14), self.file()
        broken.write_bytes(b"not a picture")
        pictures = [(self.shot(world, draw)[1], day, False) for day in range(3)]
        pictures.insert(1, ({**pictures[0][0], "path": str(broken)}, 1, False))
        pictures[2], pictures[3] = (pictures[2][0], 2, False), (pictures[3][0], 3, False)
        found = drawing.study(pictures, 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"], found["missed"]), ([0, 2, 3], [{"at": 1, "why": "unread"}], [1]))
        found = drawing.study([(shot, 0 if n == 1 else day, said) for n, (shot, day, said) in enumerate(pictures)], 1.3)
        self.assertEqual(([one["at"] for one in found["pictures"]], found["left_out"], found["missed"]), ([0, 2, 3], [], [1]), "also on a day that has another")


def simple(pictures, wide, box=None):
    """Stands in for the helper's choice: the first picture of each day or the one a person chose, each as it lies."""
    best = {}
    for at, (_, day, said) in enumerate(pictures):
        if day not in best or said:
            best[day] = at
    still = {"bend": {"n": 5, "x": [0.0] * 25, "y": [0.0] * 25}, "light": {"n": 4, "r": [0.0] * 16, "g": [0.0] * 16, "b": [0.0] * 16}}
    return {"box": box or [(1 - 1 / wide) / 2] * 2 + [1 / wide], "pictures": [{"at": best[day], "alike": 1.0, **still} for day in sorted(best)], "left_out": [], "missed": []}


class FramesTests(unittest.TestCase):
    """The best frames of a day's clips beside the site's own views, with the helper itself and all around it stood in for."""

    HIGH = 500  # pixels of the panel across the anchor's picture

    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.shop.cleanup)
        cls.folder, panel = Path(cls.shop.name), Painted(40)
        cls.worlds = [panel.save(cls.folder / f"day-{n}.png", rust=r) for n, r in enumerate((14, 22, 30))]
        cls.dark = panel.save(cls.folder / "dark.png", rust=14, stops=-2.2)
        cls.other = Painted(77).save(cls.folder / "other.png")

    def setUp(self):
        self.files, self.best, self.views, self.kept, self.studies = {}, {}, [], None, []
        self.rank = photo_frames.best
        self.first, study = Shot(MIDDLE, MIDDLE, self.HIGH, 0, 700), drawing.study
        self.view("src-00000000000a#image", 0, self.first, kind="photo")
        test = self

        def path_of(ws, view, meta, originals=None):
            if view not in self.files:
                raise CollatorError("gone")
            return self.files[view]

        class Kept:
            def __init__(self, ws): pass
            def add(self, anchor, asked, found): test.kept = found

        for of, name, stand in ((photo_lapse, "Kept", Kept), (photo_lapse, "_draw_ahead", lambda ws, site: None), (sources, "load_meta", lambda ws, sid: {}),
                                (photo_fits, "path_of", path_of), (photo_frames, "mark", lambda ws, site: "one"),
                                (photo_frames, "best", lambda ws, site, day, most=5, **more: self.best.get(day, [])),
                                (drawing, "study", lambda pictures, wide, box=None: self.studies.append(len(pictures)) or study(pictures, wide, box))):
            patch = mock.patch.object(of, name, stand)
            patch.start()
            self.addCleanup(patch.stop)

    def view(self, name, day, shot, world=None, kind="still", best=False):
        """A picture of the panel as it was that day, among the site's own views or its clips' best frames."""
        path = shot.take(world or self.worlds[day], self.folder / f"{self.id().rsplit('.')[-1]}-{len(self.files)}.jpg")
        self.files[name] = path
        date, at_ms = f"2026-03-{day * 3 + 1:02d}", photo_fits.parse_view(name)[1]
        a, b = shot.onto(self.first)
        row = {"view": name, "source": name.split("#")[0], "at_ms": at_ms, "kind": kind, "day": date, "when": date + "T10:00:00",
               "fit": None if shot is self.first else photo_fits._shaped(a, b, False, sure=.9, points=20, by_chance=0.0, basis="marks", aspects=[1.0, 1.0])}
        if best:
            self.best.setdefault(date, []).append({**row, "worth": .5})
        else:
            self.views.append({**row, "repeats": None, "best_of_day": False, "covers": 1.0, "sharp": .5, "core": True})
        return name

    def made(self, **said):
        margin = (1 - WINDOW / self.HIGH) / 2
        site = {"id": "site-000000000000", "anchor": self.views[0]["view"], "window": {"close": [margin, margin, 1 - 2 * margin, 1 - 2 * margin], "set_by": None}, "views": self.views, "said_days": said.get("words", {})}
        photo_lapse.work_out(mock.Mock(cache_dir=self.folder), site)
        return [row["view"] for row in self.kept["pictures"]], [(row["view"], row["why"]) for row in self.kept["left_out"]]

    def photo(self, n, day, shot=None, world=None, **more):
        draw = random.Random(100 + n)
        return self.view(f"src-{n:012x}#image", day, shot or Shot(MIDDLE + draw.uniform(-12, 12), MIDDLE + draw.uniform(-12, 12), draw.uniform(440, 520), draw.uniform(-20, 20)), world=world or self.worlds[day % 3], kind="photo", **more)

    def more(self, kind, n, day):
        """A photo of a further day, right or with something about it."""
        draw = random.Random(500 + n)
        if kind == "partly":
            return self.photo(n, day, Shot(MIDDLE + 95, MIDDLE + draw.uniform(-8, 8), 420))
        if kind == "elsewhere":
            return self.photo(n, day, world=self.other)
        if kind == "dark":
            return self.photo(n, day, world=self.dark)
        if kind == "aside":
            shot = Shot(MIDDLE, MIDDLE, 500 / math.sqrt(0.6), 0, 700)
            name = self.photo(n, day, shot)
            at = [(MIDDLE + sign * 250 / 0.6) / WORLD for sign in (-1, 1)]
            self.files[name].write_bytes(visual.warp(self.worlds[day % 3], (at[0], (MIDDLE - 250) / WORLD), (at[1] - at[0], 0.0), (0.0, 500 / WORLD), 700))
            return name
        if kind == "blurred":
            name, shot, small = self.photo(n, day, Shot(MIDDLE, MIDDLE, 480, 8, 700)), Shot(MIDDLE, MIDDLE, 480, 8, 100), self.folder / "small.jpg"
            self.files[name].write_bytes(visual.warp(shot.take(self.worlds[day % 3], small), (0.0, 0.0), (1.0, 0.0), (0.0, 1.0), 700))
            return name
        return self.photo(n, day)

    KINDS = ("right", "partly", "elsewhere", "dark", "aside", "blurred")

    def test_no_day_a_site_shows_by_itself_is_lost_to_views_added_by_their_place(self):
        lost_alone = 0
        for kind, already, many in [(kind, already, many) for kind in (*self.KINDS, "all") for already, many in ((2, 3), (3, 8), (5, 9))]:
            self.views = self.views[:1]
            self.files = {self.views[0]["view"]: self.files[self.views[0]["view"]]}
            for n in range(1, already):
                self.photo(n, 2 * n)
            self.made()
            was, window = {row["view"] for row in self.kept["pictures"]}, self.kept["window"]
            days = {row["day"] for row in self.views if row["view"] in was}
            self.assertGreater(len(days), 1)
            free = [day for day in range(1, 40) if day % 2 or day >= 2 * already][:many]
            for n, day in enumerate(free):
                self.more(self.KINDS[n % len(self.KINDS)] if kind == "all" else kind, 40 + n, day)
            of = {row["view"]: row["day"] for row in self.views}
            self.made()
            lost_alone += not days <= {of[row["view"]] for row in self.kept["pictures"]}
            for row in self.views[already:]:
                row["by_place"] = True
            self.made()
            with self.subTest(kind=kind, already=already, many=many):
                now = {of[row["view"]] for row in self.kept["pictures"]}
                self.assertLessEqual(days, now)
                if days == now:
                    self.assertEqual(({row["view"] for row in self.kept["pictures"]}, self.kept["window"]), (was, window))
                self.assertEqual(now | {of[row["view"]] for row in self.kept["left_out"]}, set(of.values()))
                self.assertEqual(len(now) + len(self.kept["left_out"]), len(set(of.values())))
                if kind == "right":
                    self.assertGreaterEqual(len(now), len(set(of.values())) - 1, "and those that go with them are shown as well")
        self.assertGreater(lost_alone, 2, "with all views taken alike, some of these would have been lost")

    def test_the_days_a_site_shows_by_itself_are_studied_first_where_there_are_too_many(self):
        by_day = {f"day {n:03d}": [{"view": f"v{n:02d}", "best_of_day": True, "covers": 1.0, "sharp": n / 100}] for n in range(12)}
        with mock.patch.object(photo_lapse, "MOST", 4):
            shown = {"day 000", "day 001", "day 002"}
            self.assertFalse(shown <= photo_lapse._spread(by_day, {}))
            self.assertEqual(photo_lapse._spread(by_day, {}, shown), shown | {"day 011"})
            self.assertEqual(photo_lapse._spread(by_day, {}, {*shown, "day 004"}), {*shown, "day 004"})

    def test_where_nothing_added_goes_with_its_own_pictures_a_site_is_shown_by_these_alone(self):
        for n in (1, 2):
            self.photo(n, 2 * n)
        self.made()
        alone, real = self.kept, drawing.study

        def fails(pictures, wide, box=None):
            if len(pictures) < 4:
                return real(pictures, wide, box)
            if box:
                raise CollatorError("It stopped.")
            return {**real(pictures, wide), "pictures": []}

        late = self.photo(9, 5)
        self.views[-1]["by_place"] = True
        with mock.patch.object(drawing, "study", fails):
            self.made()
        self.assertEqual([self.kept[key] for key in ("window", "pictures")], [alone[key] for key in ("window", "pictures")])
        self.assertEqual(self.kept["left_out"], [{"view": late, "why": "unlike"}])

    def added(self, aside, days=(2, 1, 3, 4, 5)):
        """A site of two days, and what its region adds, all taken this far to one side: another picture of its second day
        first. Given is what it showed by itself."""
        self.photo(1, 2, Shot(MIDDLE, MIDDLE, 480))
        self.made()
        alone = self.kept
        for n, day in enumerate(days):
            self.photo(40 + n, day, Shot(MIDDLE + aside, MIDDLE, 480))
            self.views[-1]["by_place"] = True
        self.studies.clear()
        return alone

    def test_a_picture_a_site_shows_by_itself_changes_where_that_shows_more_days(self):
        alone = self.added(140)
        shown, _ = self.made()
        self.assertEqual((len(alone["pictures"]), len(shown)), (2, 6), "all that its own window leaves out as a part")
        self.assertIn("src-000000000028#image", shown)
        self.assertNotIn("src-000000000001#image", shown)
        self.assertEqual(self.studies, [2, 7, 7])

    def test_a_picture_a_site_shows_by_itself_stays_in_its_window_where_no_more_days_are_shown_without_it(self):
        alone, real, free = self.added(100), drawing.study, []

        def study(pictures, wide, box=None):
            found = real(pictures, wide, box)
            if len(pictures) > 2 and not box:
                free.append({one["at"] for one in found["pictures"]})
            return found

        with mock.patch.object(drawing, "study", study):
            shown, _ = self.made()
        self.assertEqual(len(shown), 6)
        self.assertEqual(len(free[0]), 6, "as many without it")
        self.assertEqual(self.kept["window"], alone["window"])
        self.assertLessEqual({row["view"] for row in alone["pictures"]}, set(shown))

    def test_a_free_choice_that_loses_no_day_stands_where_the_other_fails(self):
        self.added(100)
        real = drawing.study

        def study(pictures, wide, box=None):
            if box:
                raise CollatorError("It stopped.")
            return real(pictures, wide, box)

        with mock.patch.object(drawing, "study", study):
            shown, _ = self.made()
        self.assertEqual(len(shown), 6)

    def test_a_day_shown_by_another_picture_than_the_chosen_one_is_no_day_more(self):
        alone, real = self.added(100, (2, 5, 5)), drawing.study
        gone = self.views[-1]["view"]
        del self.files[gone]

        def study(pictures, wide, box=None):
            found = real(pictures, wide, box)
            return {**found, "pictures": [one for one in found["pictures"] if one["at"] != len(pictures) - 1]} if box else found

        with mock.patch.object(drawing, "study", study):
            shown, left = self.made(words={self.views[-1]["day"]: gone})
        self.assertEqual(shown, [row["view"] for row in alone["pictures"]])
        self.assertEqual(left, [(gone, "lost")])

    def test_a_person_may_show_a_day_by_a_view_its_place_added(self):
        for n in (1, 2):
            self.photo(n, 2 * n)
        for n in range(8):
            self.more("aside", 40 + n, (1, 3, 5, 6, 7, 8, 9, 10)[n])
        added = self.photo(9, 4)
        for row in self.views[3:]:
            row["by_place"] = True
        shown, _ = self.made(words={self.views[-1]["day"]: added})
        self.assertEqual(shown, ["src-00000000000a#image", "src-000000000001#image", added])
        self.assertEqual(self.studies, [3, 12, 12], "its own, all of them, and all of them once more beside its own")

    def test_a_view_that_comes_to_be_a_sites_own_makes_its_time_lapse_again(self):
        for n in (1, 2):
            self.photo(n, 2 * n)
        site = {"anchor": self.views[0]["view"], "window": {"close": [0.1, 0.1, 0.8, 0.8], "set_by": None}, "views": self.views}
        own = photo_lapse._asked_of(site)
        self.views[-1]["by_place"] = True
        self.assertNotEqual(photo_lapse._asked_of(site), own)
        self.views[-1]["by_place"] = False
        self.assertEqual(photo_lapse._asked_of(site), own)

    def clip(self, n, day, shot, **more):
        """A site's own still of a clip."""
        return self.view(f"src-{n:012x}#frame:0", day, shot, **more)

    def frame(self, n, at_ms, day, shot, **more):
        return self.view(f"src-{n:012x}#frame:{at_ms}", day, shot, best=True, **more)

    def test_only_a_site_with_a_day_that_may_need_a_frame_follows_the_choice_of_frames(self):
        self.photo(1, 1)
        site = {"anchor": self.views[0]["view"], "window": {"close": [0.1, 0.1, 0.8, 0.8], "set_by": None}, "views": self.views}

        def changed():
            before = photo_lapse._asked_of(site)
            with mock.patch.object(photo_frames, "BEST_APART_MS", 500):
                return photo_lapse._asked_of(site) != before

        self.assertFalse(changed())
        own = self.clip(2, 2, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        self.assertTrue(changed())
        site["said_days"] = {self.views[-1]["day"]: own}
        self.assertFalse(changed())

    def test_a_better_frame_can_be_close_to_a_still_that_has_already_been_tried(self):
        own = self.clip(1, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        better = self.frame(1, 300, 1, Shot(MIDDLE, MIDDLE, 500, 0, 400))
        still = self.views[-1]
        still["best_of_day"] = True
        one = {"source": still["source"], "when": still["when"], "aspects": [1.0, 1.0], "height": 400, "fine": [0.05, 0.14],
               "frames": [[0, 1.4, 0, -0.2, -0.2, 0.9, "still", 0.44, 1.0], [300, 1.0, 0, 0, 0, 0.9, "still", 0.96, 1.0]]}
        with mock.patch.object(photo_frames, "best", self.rank), mock.patch.object(photo_frames, "of", return_value={"days": [{"day": still["day"], "passes": [one]}]}):
            self.assertEqual(self.made(), ([self.views[0]["view"], better], []))
            self.assertEqual(self.made(words={still["day"]: own}), ([], [(self.views[0]["view"], "unlike"), (own, "small")]),
                             "choosing the undersized still cannot bypass the checks")

    def test_a_frame_that_would_hide_a_good_one_is_not_tried_after_the_day_is_shown(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        self.frame(1, 300, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        better = self.frame(1, 500, 1, Shot(MIDDLE, MIDDLE, 500, 0, 400))
        still = self.views[-1]
        still["best_of_day"] = True
        one = {"source": still["source"], "when": still["when"], "aspects": [1.0, 1.0], "height": 400, "fine": [0.05, 0.18, 0.1],
               "frames": [[0, 1.4, 0, -0.2, -0.2, 0.9, "still", 0.44, 1.0], [300, 1.4, 0, -0.2, -0.2, 0.9, "still", 0.96, 1.0], [500, 1.0, 0, 0, 0, 0.9, "still", 0.65, 1.0]]}
        with mock.patch.object(photo_frames, "best", self.rank), mock.patch.object(photo_frames, "of", return_value={"days": [{"day": still["day"], "passes": [one]}]}):
            self.assertEqual(self.made(), ([self.views[0]["view"], better], []))
            self.assertEqual(self.studies, [2, 2])

    def test_a_frame_that_failed_to_open_leaves_room_for_its_neighbor(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        missing = self.frame(1, 900, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        del self.files[missing]
        better = self.frame(1, 1000, 1, Shot(MIDDLE, MIDDLE, 500, 0, 400))
        still = self.views[-1]
        still["best_of_day"] = True
        one = {"source": still["source"], "when": still["when"], "aspects": [1.0, 1.0], "height": 400, "fine": [0.05, 0.18, 0.1],
               "frames": [[0, 1.4, 0, -0.2, -0.2, 0.9, "still", 0.44, 1.0], [900, 1.4, 0, -0.2, -0.2, 0.9, "still", 0.96, 1.0], [1000, 1.0, 0, 0, 0, 0.9, "still", 0.65, 1.0]]}
        with mock.patch.object(photo_frames, "best", self.rank), mock.patch.object(photo_frames, "of", return_value={"days": [{"day": still["day"], "passes": [one]}]}):
            self.assertEqual(self.made(), ([self.views[0]["view"], better], []))
            self.assertEqual(self.kept["missed"], [missing])

    def test_frames_of_a_clip_that_has_no_place_in_this_study_do_not_hide_the_other_clips(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 700, 0, 400))
        better = self.frame(1, 500, 1, Shot(MIDDLE, MIDDLE, 500, 0, 400))
        still = self.views[-1]
        passes = [{"source": source, "when": still["when"], "aspects": [1.0, 1.0], "height": 400, "fine": [fine] * len(times),
                   "frames": [[at, 1.0, 0, 0, 0, 0.9, "still", 0.9, 1.0] for at in times]}
                  for source, times, fine in (("src-000000000009", range(0, 2100, 500), 0.3), (still["source"], [0, 500], 0.2))]
        with mock.patch.object(photo_frames, "best", self.rank), mock.patch.object(photo_frames, "of", return_value={"days": [{"day": still["day"], "passes": passes}]}):
            self.assertEqual(self.made(), ([self.views[0]["view"], better], []))
            self.assertEqual(self.kept["missed"], [])

    def test_the_last_day_of_many_can_be_the_only_one_that_goes_with_the_first(self):
        for day in range(1, 7):
            self.clip(day, day, Shot(MIDDLE, MIDDLE, 860, 0, 400), world=self.worlds[0])
            last = self.frame(day, 500, day, Shot(MIDDLE + 5, MIDDLE, 430), world=self.worlds[1] if day == 6 else self.other)
        days = [view["day"] for view in self.views]
        with mock.patch.object(photo_lapse, "_spread", return_value=days):
            self.assertEqual(self.made()[0], [self.views[0]["view"], last])
            self.assertLessEqual(len(self.studies), 1 + photo_lapse.TRIES)

    def test_a_day_whose_still_is_from_too_far_away_is_shown_by_a_better_frame(self):
        far = self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        self.assertEqual(self.made(), ([], [(self.views[0]["view"], "unlike"), (far, "small")]))
        whole = self.frame(1, 500, 1, Shot(MIDDLE + 5, MIDDLE - 5, 440))
        shown, left = self.made()
        self.assertEqual((shown, left), ([self.views[0]["view"], whole], []), "two days, one pass, one frame")
        self.assertEqual((list(self.kept["stills"]), self.kept["from"]), ([whole], [row["view"] for row in self.views]))

    def test_a_replacement_frame_keeps_the_reference_of_its_clip(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        for row in self.views:
            row["modality"] = "lens"
        whole = self.frame(1, 500, 1, Shot(MIDDLE + 5, MIDDLE - 5, 440))
        self.assertEqual(self.made(), ([self.views[0]["view"], whole], []))
        self.assertEqual(self.kept["stills"][whole]["modality"], "lens")

    def test_a_day_is_shown_by_a_photo_where_it_has_one(self):
        photo = self.view("src-00000000000b#image", 1, Shot(MIDDLE + 20, MIDDLE, 520, 8, 700), kind="photo")
        still = self.clip(1, 1, Shot(MIDDLE + 160, MIDDLE, 400))
        self.frame(1, 500, 1, Shot(MIDDLE, MIDDLE, 400))
        self.studies.clear()
        self.assertEqual(self.made()[0], [self.views[0]["view"], photo])
        self.assertEqual((self.studies, self.kept["stills"]), ([3], {}), "nothing more is read")
        self.assertNotIn(still, self.made()[0])

    def test_a_day_that_is_shown_keeps_its_picture_and_nothing_more_is_read(self):
        for n, day in ((1, 1), (2, 2)):
            self.clip(n, day, Shot(MIDDLE + 6 * n, MIDDLE, 430, 5 * n))
        self.made()
        before, _ = self.kept, self.studies.clear()
        for n, day in ((1, 1), (2, 2)):
            self.frame(n, 500, day, Shot(MIDDLE, MIDDLE, 420))
        self.made()
        self.assertEqual((self.kept, self.studies), (before, [3]))

    def test_frames_that_give_no_new_day_change_nothing(self):
        for days in (1, 2):  # beside the first: one with nothing to show, then one that is shown as well
            far = self.clip(days, days, Shot(MIDDLE, MIDDLE, 860 if days == 1 else 430, 0, 400))
            kept, self.best = self.best, {}
            self.made()
            before, self.best = self.kept, kept
            self.frame(1, 500 * days, 1, Shot(MIDDLE + 300, MIDDLE, 420))  # a good part of the place is cut away
            self.studies.clear()
            self.made()
            self.assertEqual(self.kept, before, days)
            self.assertGreater(len(self.studies), 1, "they were tried")
        self.assertIn(far, [row["view"] for row in before["pictures"]])
        still, self.best = self.clip(3, 3, Shot(MIDDLE + 65, MIDDLE + 40, 429, -7), world=self.worlds[2]), {}
        self.made()
        before = self.kept
        self.frame(3, 500, 3, Shot(MIDDLE + 3, MIDDLE, 440), world=self.worlds[2])
        self.assertIn(still, self.made()[0], "a better frame of a day that is shown")
        self.assertEqual(self.kept, before)

    def test_a_replacement_frame_keeps_each_other_days_representative_and_alternate(self):
        self.photo(2, 2, Shot(MIDDLE - 42, MIDDLE + 7, 433, 2.5))
        self.photo(3, 2, Shot(MIDDLE + 20, MIDDLE - 65, 401, 8))
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        before = self.made()[0]
        other = [row["view"] for row in self.kept["alternates"]]
        self.assertEqual(len(other), 1)
        new = self.frame(1, 500, 1, Shot(MIDDLE - 39, MIDDLE - 40, 490, -.7))
        self.assertEqual(self.made(), ([before[0], new, before[1]], []))
        self.assertEqual([row["view"] for row in self.kept["alternates"]], other)

    def test_a_day_that_is_gained_changes_no_other_picture_and_not_the_window(self):
        # Two stills of one day show the place about as well, each cut on another side. Which of them is shown, and which
        # window holds what all days share, would both come out otherwise with the frame among the pictures compared.
        self.clip(2, 2, Shot(MIDDLE + 65, MIDDLE + 40, 429, -7))
        self.clip(3, 2, Shot(MIDDLE + 67, MIDDLE + 15, 470, -4))
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        before = self.made()[0]
        window = self.kept["window"]
        new = self.frame(1, 500, 1, Shot(MIDDLE + 66, MIDDLE - 126, 499, -5))
        shown, left = self.made()
        self.assertEqual((shown, left, self.kept["window"]), ([before[0], new, before[1]], [], window))

    def test_no_picture_is_lost_by_the_frames_of_another_day(self):
        for n, day in ((1, 1), (2, 2)):
            self.clip(n, day, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        before = self.made()
        new = [self.frame(n, 500, day, Shot(MIDDLE + 5, MIDDLE, 430)) for n, day in ((1, 1), (2, 2))]
        study = photo_lapse._studied

        def losing(of):
            def studied(views, asked, box=None, **kwargs):
                found = study(views, asked, box, **kwargs)
                if of in [view["view"] for view in views]:
                    found[1].pop(self.views[0]["day"], None)
                return found
            return mock.patch.object(photo_lapse, "_studied", studied)

        with losing(new[0]):
            self.assertEqual(self.made()[0], [self.views[0]["view"], new[1]], "only the frames that cost nothing are taken")
        with losing(new[0]), mock.patch.object(photo_lapse, "TRIES", 1):
            self.assertEqual(self.made(), before)
        self.assertEqual(self.made()[0], [self.views[0]["view"], *new])

    def test_frames_that_cannot_be_studied_or_opened_take_nothing_away(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        before = self.made()
        self.frame(1, 500, 1, Shot(MIDDLE, MIDDLE, 420))
        study = drawing.study

        def fails(pictures, wide, box=None):
            if box:
                raise CollatorError("not solved")
            return study(pictures, wide, box)

        with mock.patch.object(drawing, "study", fails):
            self.assertEqual(self.made(), before)
        with mock.patch.object(photo_frames, "best", side_effect=CollatorError("damaged")):
            self.assertEqual(self.made(), before)
        del self.files["src-000000000001#frame:500"]
        self.assertEqual(self.made(), before)
        self.assertEqual(self.kept["missed"], ["src-000000000001#frame:500"])

    def test_a_day_left_out_is_worked_out_as_the_others_and_comes_back_with_its_frame(self):
        self.clip(1, 1, Shot(MIDDLE, MIDDLE, 860, 0, 400))
        self.clip(2, 2, Shot(MIDDLE + 6, MIDDLE, 430, 5))
        whole = self.frame(1, 500, 1, Shot(MIDDLE + 5, MIDDLE - 5, 440))
        self.made()
        plain, site = self.kept, {"anchor": self.views[0]["view"], "window": {"close": [.2, .2, .6, .6], "set_by": None}, "views": self.views}
        self.assertIn(whole, plain["stills"])
        self.made(words={"2026-03-04": photo_lapse.OUT})
        self.assertEqual(self.kept, plain, "what is kept under one name is the same whether the day was left out or not")
        self.assertEqual(*(photo_lapse._asked_of({**site, "said_days": words}) for words in ({}, {"2026-03-04": photo_lapse.OUT})))

    def test_what_a_person_said_of_a_day_stands_before_its_frames(self):
        cut = self.clip(1, 1, Shot(MIDDLE + 100, MIDDLE, 400))
        self.frame(1, 500, 1, Shot(MIDDLE, MIDDLE, 420))
        self.assertEqual(self.made(words={"2026-03-04": cut})[0], [self.views[0]["view"], cut])
        self.assertEqual(self.kept["stills"], {})
        self.frame(9, 500, 1, Shot(MIDDLE, MIDDLE, 420))
        self.assertNotIn("src-000000000009#frame:500", self.made()[0], "a clip the site has no view from is not shown by it")


class LapseTests(SiteTests):
    """The time-lapse of a site in a workspace, from its photos to the video."""

    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        panel = Painted(40)
        cls.worlds = [panel.save(Path(cls.shop.name) / f"day-{n}.png", rust=r) for n, r in enumerate((12, 16, 22, 30, 24, 14))]

    def setUp(self):
        super().setUp()
        photo_lapse._RUNS.clear()
        photo_lapse._TEXTS.clear()

    def days(self, *many, **more):
        """That many photos on each of several days, the panel as it was that day: their views, day by day."""
        draw = random.Random(9)
        out = []
        for day, count in enumerate(many):
            out.append([self.photo(day % len(self.worlds), Shot(MIDDLE + draw.uniform(-20, 20), MIDDLE + draw.uniform(-20, 20), draw.uniform(300, 360), draw.uniform(-25, 25)),
                                   f"2026-03-{day * 3 + 1:02d}T10:{n:02d}:00", **more) + "#image" for n in range(count)])
        photo_sites.catch_up(self.ws)
        return out

    def quick(self):
        """From here on the helper's part is stood in for: every day has a picture, and drawing one writes a small file."""
        for name, stand in (("study", mock.Mock(side_effect=simple)), ("draw", lambda pictures, side, empty=128: [Path(to).write_bytes(json.dumps(asked).encode()) and {"shown": 1.0} for asked, to in pictures])):
            patch = mock.patch.object(drawing, name, stand)
            patch.start()
            self.addCleanup(patch.stop)

    def site(self):
        self.ws = workspace.open_workspace(self.ws.root)
        (site,) = photo_sites.index(self.ws)["sites"]
        return site

    def of(self):
        return photo_lapse.of(self.ws, self.site())

    def shown(self):
        return {row["day"][5:]: row["view"] for row in self.of()["pictures"]}

    def test_a_place_seen_on_several_days_gets_a_time_lapse(self):
        views = self.days(1, 2, 1, 3, 1)
        self.assertEqual(self.of(), {"ready": False, "days": 5})
        self.assertEqual(photo_lapse.waiting(self.ws, [self.site()]), [self.site()])
        told = []
        self.assertEqual(photo_lapse.catch_up(self.ws, lambda done, of: told.append((done, of))), {"made": 1, "of": 1, "errors": []})
        self.assertEqual(told, [(1, 1)])
        found = self.of()
        self.assertEqual((found["ready"], found["behind"], found["days"], found["first"], found["last"], found["left_out"]), (True, False, 5, "2026-03-01", "2026-03-13", []))
        self.assertEqual([(row["day"], row["of"], row["said"], row["kind"]) for row in found["pictures"]],
                         [(f"2026-03-{n * 3 + 1:02d}", len(day), False, "photo") for n, day in enumerate(views)])
        for row, day in zip(found["pictures"], views):
            self.assertIn(row["view"], day)
        self.assertAlmostEqual(found["window"][2], found["window"][3], places=4)
        self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 0, "of": 0, "errors": []}, "what is made is kept")
        self.assertEqual(photo_lapse.waiting(self.ws, [self.site()]), [])
        site, mark, first = self.site(), found["mark"], found["pictures"][0]["view"]
        with mock.patch.object(drawing, "draw", side_effect=AssertionError("drawn already")):
            even = photo_lapse.picture(self.ws, site, mark, first)
        plain = photo_lapse.picture(self.ws, site, mark, first, photo_lapse.ORIGINAL, 300)
        self.assertEqual((jpeg_size(even), jpeg_size(plain)), ((800, 800, 3), (300, 300, 3)))
        self.assertNotEqual(plain, photo_lapse.picture(self.ws, site, mark, first, photo_lapse.NORMALIZED, 300))
        for wrong in (("0" * 12, first), (mark, "src-000000000000#image")):
            with self.assertRaises(CollatorError):
                photo_lapse.picture(self.ws, site, *wrong)
        with self.assertRaises(CollatorError):
            photo_lapse.picture(self.ws, site, mark, first, "painted")

    def test_one_day_alone_has_none(self):
        self.days(3)
        self.assertIsNone(self.of())
        self.assertEqual(photo_lapse.catch_up(self.ws)["of"], 0)

    def test_a_person_chooses_another_picture_and_takes_it_back(self):
        self.quick()
        views = self.days(1, 2, 1, 1, 1)
        photo_lapse.catch_up(self.ws)
        before = self.of()
        out = photo_lapse.answer(self.ws, self.site(), "2026-03-04", views[1][1])
        self.assertEqual(out["changed"], 1)
        between = self.of()
        self.assertEqual((between["behind"], between["mark"], between["pictures"]), (True, before["mark"], before["pictures"]), "the last one stands until the next is made")
        photo_lapse.catch_up(self.ws)
        after = self.of()
        self.assertEqual((after["behind"], self.shown()["03-04"]), (False, views[1][1]))
        self.assertEqual([row["said"] for row in after["pictures"]], [False, True, False, False, False])
        self.assertNotEqual(after["mark"], before["mark"])
        self.assertEqual(photo_lapse.answer(self.ws, self.site(), "2026-03-04", views[1][1]), {"changed": 0, "undo": []})
        self.assertEqual(photo_lapse.put_back(self.ws, out["undo"])["changed"], 1)
        self.assertEqual(self.of(), before, "what was made before is there at once")
        last = [json.loads(line) for line in self.ws.records_log.read_text().splitlines()][-1]
        self.assertEqual((last["op"], last["action"]), ("media", "site"))

    def test_same_day_choices_and_omissions_are_independent_per_instrument(self):
        self.quick()
        names = {**media.addons.modalities(), "lens": "microscope"}
        day = "2026-03-01"
        with mock.patch.object(media.addons, "modalities", return_value=names):
            views = []
            for i in range(8):
                shot = Shot(MIDDLE + i * 4, MIDDLE + i, 331 + i * 5, (i - 2) * 4)
                word = "microscope" if i % 4 < 2 else "lens"
                views.append(self.photo(i // 4, shot, f"2026-03-{1 + i // 4:02d}T09:0{i}:00", modality=word) + "#image")
            photo_sites.catch_up(self.ws)

            def choices():
                photo_lapse.work_out(self.ws, self.site())
                return {p["view"] for p in self.of()["pictures"] if p["day"] == day and p["said"]}

            choices()
            leave = photo_lapse.answer(self.ws, self.site(), day, modality="microscope")
            immediate = self.of()
            self.assertTrue(immediate["ready"])
            self.assertFalse(immediate["behind"])
            self.assertEqual([p["day"] for p in immediate["left_out"]], [day])
            photo_lapse.put_back(self.ws, leave["undo"])
            self.assertEqual(len(self.of()["pictures"]), 4)

            photo_lapse.answer(self.ws, self.site(), day, views[1])
            photo_lapse.answer(self.ws, self.site(), day, views[3])
            self.assertEqual(choices(), {views[1], views[3]})
            self.assertEqual(photo_lapse.follow(self.ws, self.site(), views[3], views[2])["changed"], 0)
            self.assertEqual(choices(), {views[1], views[3]})
            with self.assertRaisesRegex(CollatorError, "instrument"):
                photo_lapse.answer(self.ws, self.site(), day)
            with self.assertRaisesRegex(CollatorError, "instrument"):
                photo_lapse.answer(self.ws, self.site(), day, views[3], modality="microscope")
            change = photo_lapse.answer(self.ws, self.site(), day, modality="microscope")
            self.assertEqual(choices(), {views[3]})
            self.assertEqual([p["why"] for p in self.of()["left_out"] if p["day"] == day], ["said"])
            photo_lapse.put_back(self.ws, change["undo"])
            self.assertEqual(choices(), {views[1], views[3]})
            photo_lapse.answer(self.ws, self.site(), day, take_back=True, modality="lens")
            self.assertEqual(choices(), {views[1]})

            # A different instrument still has an answer but no longer has a fit.
            mixed = self.site()
            aligned = next(v["modality"] for v in mixed["views"] if v["view"] == mixed["anchor"])
            other, chosen = ("lens", views[1]) if aligned == "microscope" else ("microscope", views[3])
            photo_lapse.answer(self.ws, mixed, day, chosen)
            photo_lapse.answer(self.ws, self.site(), day, modality=other)
            mixed = self.site()
            mixed["views"] = [dict(v, fit=None) if v["modality"] == other else v for v in mixed["views"]]
            photo_lapse.work_out(self.ws, mixed)
            self.assertEqual([p["view"] for p in photo_lapse.of(self.ws, mixed)["pictures"] if p["said"]], [chosen])

    def test_a_person_leaves_a_day_out_and_puts_it_back(self):
        self.quick()
        views = self.days(1, 1, 1, 1, 1, 1)
        photo_lapse.catch_up(self.ws)
        before = self.of()
        out = photo_lapse.answer(self.ws, self.site(), "2026-03-07", why="A shadow lies over it")
        found = self.of()
        self.assertFalse(found["behind"], "a day left out is only taken away")
        self.assertNotEqual(found["mark"], before["mark"])
        self.assertEqual([row["day"] for row in found["pictures"]], [row["day"] for row in before["pictures"] if row["day"] != "2026-03-07"])
        self.assertEqual([(row["day"], row["view"], row["why"], row["said"]) for row in found["left_out"]], [("2026-03-07", views[2][0], "said", True)])
        with self.assertRaises(CollatorError):
            photo_lapse.picture(self.ws, self.site(), before["mark"], views[0][0])
        self.assertTrue(photo_lapse.picture(self.ws, self.site(), found["mark"], views[0][0]))
        photo_lapse.put_back(self.ws, out["undo"])
        self.assertEqual(self.of(), before)
        for day in ("2026-03-01", "2026-03-04", "2026-03-07", "2026-03-10"):
            photo_lapse.answer(self.ws, self.site(), day)
        found = self.of()
        self.assertEqual((len(found["pictures"]), found["first"], found["last"]), (2, "2026-03-13", "2026-03-16"), "a person's word never hides the rest")
        photo_lapse.answer(self.ws, self.site(), "2026-03-13")
        photo_lapse.answer(self.ws, self.site(), "2026-03-16")
        found = self.of()
        self.assertEqual((found["pictures"], found["first"], found["last"], len(found["left_out"])), ([], None, None, 6))

    def test_what_is_no_answer_is_refused_and_records_nothing(self):
        self.quick()
        views = self.days(1, 2, 1)
        site, log = self.site(), self.ws.records_log.read_bytes()
        for wrong in ({"day": "2026-03-02"}, {"day": "March 4"}, {"day": "2026-03-04", "view": views[0][0]}, {"day": "2026-03-04", "view": views[1][0], "take_back": True},
                      {"day": None}, {"day": "2026-03-04", "view": "src-000000000000#image"}, {"day": "2026-03-04", "view": "no view"}):
            with self.subTest(wrong=wrong), self.assertRaises(CollatorError):
                photo_lapse.answer(self.ws, site, **wrong)
        good = {"view": views[0][0], "anchor": views[0][0], "word": 1, "stands": False}
        for wrong in (None, {}, [], ["src-000000000000#image"], [{}], [{key: good[key] for key in ("view", "anchor", "word")}], [{**good, "word": True}], [{**good, "word": "1"}], [{**good, "stands": 1}],
                      [{**good, "view": None}], [{**good, "view": "no view"}], [{**good, "view": "src-000000000000#image"}], [good, {**good, "stands": True}], [{**good, "word": 10 ** 6, "stands": True}]):
            with self.subTest(steps=wrong), self.assertRaises(CollatorError):
                photo_lapse.put_back(self.ws, wrong)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            for call in (lambda: photo_lapse.answer(self.ws, site, "2026-03-04"), lambda: photo_lapse.put_back(self.ws, [good]), lambda: photo_lapse.follow(self.ws, site, views[1][0], views[1][1])):
                with self.assertRaises(CollatorError):
                    call()
        self.assertEqual(self.ws.records_log.read_bytes(), log)

    def test_the_undo_of_every_word_gives_back_what_stood_before(self):
        self.quick()
        views = self.days(2, 3, 1, 2)
        other = [self.photo(0, Shot(MIDDLE + 300, MIDDLE + 300, 180, 10), "2026-03-01T12:00:00") + "#image", self.photo(1, Shot(MIDDLE + 305, MIDDLE + 296, 190, -10), "2026-03-20T12:00:00") + "#image"]
        photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [other[0]], "same", views[0][0])
        site, draw = self.site(), random.Random(4)
        self.assertTrue(set(other) <= {row["view"] for row in site["views"]})
        days = {row["day"]: [] for row in site["views"]}
        for row in site["views"]:
            days[row["day"]].append(row["view"])

        def said():
            state = media._state(workspace.open_workspace(self.ws.root))
            return {(view, number): word for item in state.values() for view, there in photo_sites._said(item).items() for number, word in there.get(photo_sites.LAPSE, {}).items()}

        changes = 0
        for step in range(40):
            site, before = self.site(), said()
            day = draw.choice(sorted(days))
            word = draw.choice([{}, {"take_back": True}, *({"view": view} for view in days[day] if any(row["view"] == view and row["fit"] or view == site["anchor"] for row in site["views"]))])
            with self.subTest(step=step, day=day, word=word):
                out = photo_lapse.answer(self.ws, site, day, **word)
                after = said()
                self.assertEqual(out["changed"], sum(before.get(key) != after.get(key) for key in {*before, *after}))
                self.assertEqual(self.site()["said_days"].get(day), None if "take_back" in word else word.get("view", "out"))
                self.assertLessEqual(len([key for key in after if after[key]["day"] == day]), 1, "one word stands for a day")
                if out["undo"]:
                    back = photo_lapse.put_back(self.ws, out["undo"])
                    self.assertEqual((said(), back["changed"]), (before, out["changed"]))
                    photo_lapse.put_back(self.ws, back["undo"])
                    self.assertEqual(said(), after, "nor does undoing it once more lose anything")
                changes += out["changed"]
        self.assertGreater(changes, 20)

    def sites(self):
        self.ws = workspace.open_workspace(self.ws.root)
        return {site["anchor"]: site for site in photo_sites.index(self.ws)["sites"]}

    def holding(self, view):
        """The site that a close view is of."""
        return next(site for site in self.sites().values() if any(row["view"] == view and row["core"] for row in site["views"]))

    def several(self, at, days, span=210, side=640, hour=10):
        """One photo on each of these days of March, around another part of the panel."""
        return [self.photo(n % len(self.worlds), Shot(at + 5 * n, at - 4 * n, span, 3 * n, side), f"2026-03-{day:02d}T{hour}:00:00") + "#image" for n, day in enumerate(days)]

    def test_a_word_on_a_day_is_about_its_own_site_alone(self):
        """Close photos of one part, and wide ones of all of it that lie in that part's site as well."""
        self.quick()
        close, wide = self.several(300, (1, 2, 3, 4)), self.several(450, (1, 2, 3, 4), 790, 1400, 11)
        photo_sites.catch_up(self.ws)
        photo_lapse.catch_up(self.ws)
        sites = self.sites()
        self.assertTrue(set(wide) <= {row["view"] for row in sites[close[0]]["views"] if not row["core"]})
        before = photo_lapse.of(self.ws, sites[close[0]])
        photo_lapse.answer(self.ws, sites[wide[0]], "2026-03-02")
        photo_lapse.answer(self.ws, sites[wide[0]], "2026-03-03", wide[2])
        sites = self.sites()
        self.assertEqual((sites[wide[0]]["said_days"], sites[close[0]]["said_days"]), ({"2026-03-02": "out", "2026-03-03": wide[2]}, {}))
        self.assertEqual(photo_lapse.of(self.ws, sites[close[0]]), before)
        self.assertEqual(photo_lapse.answer(self.ws, sites[close[0]], "2026-03-02", take_back=True), {"changed": 0, "undo": []})
        photo_lapse.answer(self.ws, sites[close[0]], "2026-03-03", wide[2])
        photo_lapse.answer(self.ws, self.sites()[close[0]], "2026-03-02", close[1])
        sites = self.sites()
        self.assertEqual((sites[wide[0]]["said_days"], sites[close[0]]["said_days"]), ({"2026-03-02": "out", "2026-03-03": wide[2]}, {"2026-03-02": close[1], "2026-03-03": wide[2]}))
        photo_lapse.answer(self.ws, sites[close[0]], "2026-03-03", take_back=True)
        self.assertEqual({anchor: site["said_days"] for anchor, site in self.sites().items()}, {wide[0]: {"2026-03-02": "out", "2026-03-03": wide[2]}, close[0]: {"2026-03-02": close[1]}})

    def test_a_word_goes_with_its_pictures_when_sites_join_and_part(self):
        self.quick()
        one, two = self.several(300, (1, 4, 7, 10)), self.several(640, (2, 7, 9, 12))
        photo_sites.catch_up(self.ws)
        self.assertEqual(set(self.sites()), {one[0], two[0]})
        said = lambda: {anchor: site["said_days"] for anchor, site in self.sites().items()}  # noqa: E731
        photo_lapse.answer(self.ws, self.sites()[one[0]], "2026-03-07")
        photo_lapse.answer(self.ws, self.sites()[one[0]], "2026-03-10", one[3])
        photo_lapse.answer(self.ws, self.sites()[two[0]], "2026-03-07", two[1])
        photo_lapse.answer(self.ws, self.sites()[two[0]], "2026-03-09")
        apart = said()
        self.assertEqual(apart, {one[0]: {"2026-03-07": "out", "2026-03-10": one[3]}, two[0]: {"2026-03-07": two[1], "2026-03-09": "out"}})
        joined = photo_sites.answer(self.ws, [two[0]], "same", one[0])
        self.assertEqual(said(), {one[0]: {"2026-03-07": two[1], "2026-03-09": "out", "2026-03-10": one[3]}}, "of two words on a day, the later")
        cleared = photo_lapse.answer(self.ws, self.sites()[one[0]], "2026-03-07", take_back=True)
        self.assertEqual((cleared["changed"], said()), (2, {one[0]: {"2026-03-09": "out", "2026-03-10": one[3]}}))
        photo_lapse.put_back(self.ws, cleared["undo"])
        photo_lapse.answer(self.ws, self.sites()[one[0]], "2026-03-12")  # a day that only the second one's pictures show
        for step in joined["undo"]:
            photo_sites.answer(self.ws, **step)
        self.assertEqual(said(), {one[0]: apart[one[0]], two[0]: {**apart[two[0]], "2026-03-12": "out"}}, "each word is with its pictures again")
        # The first picture of a site leaves it, and shows the other place.
        photo_sites.answer(self.ws, [one[0]], "apart", one[1])
        self.assertEqual(said()[one[1]], apart[one[0]])
        photo_sites.answer(self.ws, [one[0]], "same", two[0])
        found = said()
        self.assertEqual((found[one[1]], found[two[0]]), (apart[one[0]], {**apart[two[0]], "2026-03-12": "out"}))

    def test_a_word_stays_with_its_site_when_the_first_picture_goes_to_another(self):
        """Wide pictures show both places, so a word on a day of the one could be read as one on that day of the other."""
        self.quick()
        one, two = self.several(300, (1, 2, 3, 4, 5)), self.several(620, (1, 2, 3, 4), 210, 640, 12)
        wide = self.several(450, (1, 2, 3, 4), 790, 1400, 11)
        photo_sites.catch_up(self.ws)
        for anchor in (one[0], two[0]):
            self.assertTrue(set(wide) <= {row["view"] for row in self.sites()[anchor]["views"]})
        for day, view in (("2026-03-01", None), ("2026-03-02", None), ("2026-03-03", wide[2])):
            photo_lapse.answer(self.ws, self.sites()[one[0]], day, view)
        photo_sites.answer(self.ws, [one[0]], "apart", one[1])
        photo_sites.answer(self.ws, [one[0]], "same", two[0])
        said = {anchor: site["said_days"] for anchor, site in self.sites().items() if anchor in one}
        self.assertEqual(said, {one[1]: {"2026-03-01": "out", "2026-03-02": "out", "2026-03-03": wide[2]}, one[0]: {}})

    def test_a_word_on_a_shared_picture_stays_with_the_site_that_kept_the_first(self):
        """Of two pictures one goes to the other place: neither has most of the two, and the one that has the first keeps
        the word. A picture whose registration was taken back says nothing of it."""
        self.quick()
        one, two = self.several(300, (1, 2)), self.several(620, (1, 2, 5, 6), 210, 640, 12)
        wide = self.several(450, (1, 2, 3, 4), 790, 1400, 11)
        photo_sites.catch_up(self.ws)
        self.assertTrue(set(wide) <= {row["view"] for row in self.sites()[one[0]]["views"]})
        photo_lapse.answer(self.ws, self.sites()[one[0]], "2026-03-03", wide[2])
        photo_sites.answer(self.ws, [one[1]], "apart", one[0])
        photo_sites.answer(self.ws, [one[1]], "same", two[0])
        said = lambda: {anchor: site["said_days"] for anchor, site in self.sites().items() if site["said_days"]}  # noqa: E731
        self.assertEqual(said(), {one[0]: {"2026-03-03": wide[2]}})
        photo_lapse.answer(self.ws, self.holding(two[0]), "2026-03-04", wide[3])
        for view in (two[0], two[1], one[1]):
            media.unregister(self.ws, [view.split("#")[0]], "car", "Of another car")
        self.assertEqual(said(), {one[0]: {"2026-03-03": wide[2]}, two[2]: {"2026-03-04": wide[3]}})

    def test_an_answer_is_undone_whatever_became_of_its_pictures(self):
        self.quick()
        views = self.days(1, 3, 1)
        photo_lapse.catch_up(self.ws)
        chosen, day = views[1][1], "2026-03-04"
        photo_lapse.answer(self.ws, self.site(), day, chosen)
        out = photo_lapse.answer(self.ws, self.site(), day)
        media.unregister(self.ws, [chosen.split("#")[0]], "car", "Of another car")
        self.assertEqual(self.site()["said_days"], {day: "out"})
        photo_lapse.put_back(self.ws, out["undo"])
        self.assertEqual(self.site()["said_days"], {}, "the word is back, and says nothing while its picture is gone")
        again = photo_lapse.answer(self.ws, self.site(), day, views[1][2])
        photo_lapse.put_back(self.ws, again["undo"])
        self.assertEqual(self.site()["said_days"], {})
        media.unregister(self.ws, [chosen.split("#")[0]], "car", "The same car after all", undo=True)
        self.assertEqual(self.site()["said_days"], {day: chosen})
        self.assertEqual(records.verify_log(self.ws), [])

    def test_a_site_a_person_joined_shows_its_days_too(self):
        views = self.days(1, 1, 1)
        other = [self.photo(n, Shot(MIDDLE + 300, MIDDLE + 300, 180 + 5 * n, 10 * n), f"2026-04-0{n + 1}T12:00:00") + "#image" for n in range(2)]
        photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [other[0]], "same", views[0][0])
        site = self.site()
        self.assertEqual({row["fit"]["basis"] for row in site["views"] if row["view"] in other}, {"window"})
        photo_lapse.catch_up(self.ws)
        found = self.of()
        self.assertEqual(sorted(row["day"] for row in found["pictures"] + found["left_out"]), ["2026-03-01", "2026-03-04", "2026-03-07", "2026-04-01", "2026-04-02"])
        self.assertTrue({"2026-03-01", "2026-03-04", "2026-03-07"} <= {row["day"] for row in found["pictures"]})
        for row in found["left_out"]:
            self.assertIn(row["why"], photo_lapse.WHY)

    def test_a_photo_added_since_waits_and_the_rest_stands(self):
        self.quick()
        self.days(1, 1, 1)
        photo_lapse.catch_up(self.ws)
        before = self.of()
        new = self.photo(3, Shot(MIDDLE + 4, MIDDLE, 330, 5), "2026-04-01T10:00:00") + "#image"
        photo_sites.catch_up(self.ws)
        between = self.of()
        self.assertEqual((between["behind"], between["pictures"]), (True, before["pictures"]))
        self.assertEqual([(row["day"], row["view"], row["why"], row["said"]) for row in between["left_out"]], [("2026-04-01", new, "new", False)])
        photo_lapse.answer(self.ws, self.site(), "2026-04-01", new)
        self.assertEqual([(row["why"], row["said"]) for row in self.of()["left_out"]], [("coming", True)])
        photo_lapse.catch_up(self.ws)
        found = self.of()
        self.assertEqual((found["behind"], found["left_out"], found["pictures"][-1]["view"]), (False, [], new))

    def test_until_it_is_made_again_the_one_nearest_to_what_was_said_stands(self):
        self.quick()
        views = self.days(1, 3, 3, 1)
        photo_lapse.catch_up(self.ws)
        own = self.shown()
        for day, some in (("03-04", views[1]), ("03-07", views[2])):
            for view in some:
                if view != own[day]:
                    said = photo_lapse.answer(self.ws, self.site(), "2026-" + day, view)
                    photo_lapse.catch_up(self.ws)
                    self.assertEqual(self.shown()[day], view)
                    photo_lapse.put_back(self.ws, said["undo"])
        photo_lapse.answer(self.ws, self.site(), "2026-03-04", views[1][2])
        photo_lapse.catch_up(self.ws)
        chosen = self.shown()
        self.photo(3, Shot(MIDDLE + 4, MIDDLE, 330, 5), "2026-04-01T10:00:00")
        photo_sites.catch_up(self.ws)
        self.assertEqual((self.of()["behind"], self.shown()), (True, chosen))
        photo_lapse.answer(self.ws, self.site(), "2026-03-04", take_back=True)
        self.assertEqual((self.of()["behind"], self.shown()), (True, own), "and not one that was made with a picture taken back")

    def test_of_more_days_than_are_studied_one_of_each_stretch_is(self):
        self.quick()
        views = self.days(1, 1, 1, 1, 1, 1)
        with mock.patch.object(photo_lapse, "MOST", 3):
            photo_lapse.catch_up(self.ws)
            found = self.of()
            self.assertEqual((len(found["pictures"]), [row["why"] for row in found["left_out"]]), (3, ["near"] * 3))
            hidden = found["left_out"][0]
            photo_lapse.answer(self.ws, self.site(), hidden["day"], hidden["view"])
            photo_lapse.catch_up(self.ws)
            self.assertIn(hidden["view"], self.shown().values(), "a day a person chose a picture for is always studied")
            first = self.of()["pictures"][0]["day"]
            photo_lapse.answer(self.ws, self.site(), first)
            self.assertTrue(self.of()["behind"], "with more days than are studied, another day takes the place of one left out")
            photo_lapse.catch_up(self.ws)
            found = self.of()
            self.assertNotIn(first, [row["day"] for row in found["pictures"]])
            self.assertGreaterEqual(len(found["pictures"]), 3)
            self.assertEqual({row["why"] for row in found["left_out"] if row["day"] != first}, {"near"})
        self.assertEqual(len(photo_lapse._spread({f"2026-01-{n:02d}": [] for n in range(1, 8)}, {})), 7)
        self.assertEqual(len(views), 6)

    def test_an_original_that_is_gone_is_named(self):
        self.quick()
        views = self.days(1, 1, 1, 2)
        for view in (views[1][0], views[3][0]):
            sid = view.split("#")[0]
            path = photo_fits.path_of(self.ws, view, sources.load_meta(self.ws, sid))
            path.parent.chmod(0o700)
            path.chmod(0o600)
            path.write_bytes(b"not what was taken in")
        photo_lapse.catch_up(self.ws)
        found = self.of()
        self.assertEqual([(row["day"], row["view"], row["why"]) for row in found["left_out"]], [("2026-03-04", views[1][0], "unread")])
        self.assertEqual(self.shown()["03-10"], views[3][1], "another picture of the day serves")
        photo_lapse.answer(self.ws, self.site(), "2026-03-10", views[3][0])
        photo_lapse.catch_up(self.ws)
        self.assertEqual([(row["day"], row["view"], row["why"], row["said"]) for row in self.of()["left_out"]],
                         [("2026-03-04", views[1][0], "unread", False), ("2026-03-10", views[3][0], "lost", True)], "but none stands in for one a person chose")

    def test_an_original_that_may_not_be_read_stops_nothing(self):
        self.quick()
        views = self.days(1, 1, 1, 1)
        path = photo_fits.path_of(self.ws, views[1][0], sources.load_meta(self.ws, views[1][0].split("#")[0]))
        path.chmod(0)
        self.addCleanup(path.chmod, 0o444)
        self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 1, "of": 1, "errors": []})
        self.assertEqual([(row["view"], row["why"]) for row in self.of()["left_out"]], [(views[1][0], "unread")])

    def test_a_picture_that_opens_again_is_tried_again(self):
        self.quick()
        views = self.days(1, 1, 1, 1)
        path = photo_fits.path_of(self.ws, views[1][0], sources.load_meta(self.ws, views[1][0].split("#")[0]))
        path.chmod(0)
        self.addCleanup(path.chmod, 0o444)
        photo_lapse.catch_up(self.ws)
        self.assertEqual([row["why"] for row in self.of()["left_out"]], ["unread"])
        path.chmod(0o444)
        self.assertEqual(photo_lapse.waiting(self.ws, [self.site()]), [], "the page asks at every visit, and does not try at each")
        for later in (lambda: mock.patch.object(photo_lapse.time, "monotonic", return_value=time.monotonic() + photo_lapse.AGAIN),
                      lambda: mock.patch.object(photo_lapse, "_TRIED", {})):  # an hour on, and in another program
            with later():
                self.assertEqual([site["id"] for site in photo_lapse.waiting(self.ws, [self.site()])], [self.site()["id"]])
        with mock.patch.object(photo_lapse, "_TRIED", {}):
            self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 1, "of": 1, "errors": []})
            self.assertEqual((self.of()["left_out"], photo_lapse.waiting(self.ws, [self.site()])), ([], []))
        self.assertEqual(len(list(photo_lapse.Kept(self.ws).pictures.iterdir())), 1, "the pictures of the one it took the place of are gone")

    def test_so_is_one_the_helper_could_not_open(self):
        """Every view of a site was opened when it was lined up, so one that does not open now may do so later."""
        self.quick()
        views, study = self.days(1, 2, 1), drawing.study

        def fails(asked, wide, box=None):
            found, gone = study(asked, wide, box), next(at for at, (_, day, _) in enumerate(asked) if day == 1)
            return {**found, "missed": [gone]}

        with mock.patch.object(drawing, "study", side_effect=fails):
            photo_lapse.catch_up(self.ws)
        self.assertEqual(photo_lapse.waiting(self.ws, [self.site()]), [])
        with mock.patch.object(photo_lapse, "_TRIED", {}):
            self.assertEqual([site["id"] for site in photo_lapse.waiting(self.ws, [self.site()])], [self.site()["id"]])
            self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 1, "of": 1, "errors": []})
            self.assertEqual(photo_lapse.waiting(self.ws, [self.site()]), [])
        self.assertEqual(len(views), 3)

    def test_one_kept_without_a_picture_that_cannot_be_made_again_is_not_tried_on_every_visit(self):
        self.quick()
        views = self.days(1, 1, 1, 1)
        path = photo_fits.path_of(self.ws, views[1][0], sources.load_meta(self.ws, views[1][0].split("#")[0]))
        path.chmod(0)
        photo_lapse.catch_up(self.ws)
        path.chmod(0o444)
        photo_lapse._TRIED.clear()
        with mock.patch.object(drawing, "study", side_effect=CollatorError("The pictures could not be lined up.")) as study:
            for _ in range(3):
                photo_lapse.in_background(self.ws, [self.site()])
                self.wait()
        self.assertEqual((study.call_count, len(self.of()["pictures"])), (1, 3))

    def test_a_time_lapse_missing_its_frame_list_is_made_again(self):
        self.quick()
        self.days(1, 1, 1)
        photo_lapse.catch_up(self.ws)
        site, before, store = self.site(), self.of(), photo_lapse.Kept(self.ws)
        asked, text = store.of(site["anchor"])[0]
        kept = json.loads(text)
        self.assertEqual(kept.pop("stills"), {})
        store.add(site["anchor"], asked, kept)
        self.assertEqual(self.of(), {"ready": False, "days": 3})
        self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 1)
        self.assertEqual(self.of(), before)
        self.assertEqual(photo_lapse.waiting(self.ws, [site]), [])

    def test_a_damaged_cache_begins_anew(self):
        self.quick()
        self.days(1, 1, 1)
        photo_lapse.catch_up(self.ws)
        before, path = self.of(), photo_lapse.Kept(self.ws).path
        for junk in (b"not a database, and longer than its header would be " * 40, path.read_bytes()[:5000] + b"\0" * 9000):
            for more in ("-wal", "-shm"):
                path.with_name(path.name + more).unlink(missing_ok=True)
            path.write_bytes(junk)
            photo_lapse._TEXTS.clear()
            with self.subTest(junk=junk[:20]):
                self.assertEqual(self.of(), {"ready": False, "days": 3})
                self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 1)
                self.assertEqual(self.of(), before)

    def test_a_cache_that_goes_in_the_middle_is_only_work_to_do_again(self):
        self.quick()
        self.days(1, 1, 1)
        site = self.site()
        with mock.patch.object(photo_lapse.Kept, "add", lambda *_, **__: None):
            photo_lapse.work_out(self.ws, site)
        self.assertEqual(self.of(), {"ready": False, "days": 3})
        photo_lapse.catch_up(self.ws)
        found, store = self.of(), photo_lapse.Kept(self.ws)
        shutil.rmtree(store.pictures)
        store.pictures.write_bytes(b"a file where the pictures' folder goes")
        self.assertEqual(self.of(), found)
        with self.assertRaises(CollatorError):
            photo_lapse.picture(self.ws, site, found["mark"], found["pictures"][0]["view"])
        photo_lapse._draw_ahead(self.ws, site)
        store.pictures.unlink()
        self.assertTrue(photo_lapse.picture(self.ws, site, found["mark"], found["pictures"][0]["view"]))

    def test_what_is_kept_of_a_site_goes_with_it(self):
        self.quick()
        views = self.days(1, 1, 1)
        other = self.several(200, (2, 5, 8), 150)
        photo_sites.catch_up(self.ws)
        photo_lapse.catch_up(self.ws)
        store = photo_lapse.Kept(self.ws)
        self.assertEqual((len(store.of(views[0][0])), len(store.of(other[0])), len(list(store.pictures.iterdir()))), (1, 1, 2))
        for view in other:
            media.unregister(self.ws, [view.split("#")[0]], "car", "Of another car")
        self.ws = workspace.open_workspace(self.ws.root)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            photo_lapse.catch_up(self.ws)
        self.assertEqual(len(store.of(other[0])), 1, "an assistant may be shown less than there is")
        self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 0, "of": 0, "errors": []})
        self.assertEqual((len(store.of(views[0][0])), store.of(other[0]), len(list(store.pictures.iterdir()))), (1, [], 1))

    def test_a_photo_closed_while_its_site_waits_is_not_read(self):
        self.quick()
        views = self.days(1, 1, 1, 1)
        site = self.site()
        sources.set_fences(self.ws, views[2][0].split("#")[0], add=[next(name for name, spec in self.ws.profile.fences.items() if "local" in spec["keeps_out"])], why="Closed since")
        photo_lapse.catch_up(self.ws, sites=[site])
        photo_lapse.in_background(self.ws, [site])
        self.wait()
        self.assertEqual(drawing.study.call_count, 0)
        self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 1)
        self.assertNotIn(views[2][0], json.dumps(self.of()))

    def test_a_fence_keeps_a_picture_from_an_assistant_and_a_video(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.quick()
        self.days(1, 1, 1)
        closed = self.photo(3, Shot(MIDDLE + 4, MIDDLE, 330, 5), "2026-04-01T10:00:00", fences=["health"]) + "#image"
        photo_sites.catch_up(self.ws)
        photo_lapse.answer(self.ws, self.site(), "2026-04-01", closed)
        photo_lapse.catch_up(self.ws)
        mine = self.of()
        self.assertEqual((len(mine["pictures"]), mine["pictures"][-1]["view"]), (4, closed))
        with self.assertRaisesRegex(CollatorError, "since some are fenced from exports: 1."):
            photo_lapse.film(self.ws, self.site(), mine["mark"])
        photo_lapse.answer(self.ws, self.site(), "2026-04-01")
        photo_lapse.catch_up(self.ws)
        with mock.patch.object(drawing, "film", side_effect=lambda pictures, path, **more: Path(path).write_bytes(b"video") and {"seconds": 1.0, "asked": more}) as film:
            path = Path(photo_lapse.film(self.ws, self.site(), self.of()["mark"])["path"])
        listed = path.with_suffix(".json").read_text()
        self.assertEqual((json.loads(listed)["days_left_out"], json.loads(listed)["days_fenced_from_exports"], film.call_args.kwargs["skipped"]), ([], 1, []))
        self.assertNotIn("2026-04-01", listed, "a day left out is not told by a picture fenced from exports")
        photo_lapse.answer(self.ws, self.site(), "2026-04-01", closed)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(self.of(), {"ready": False, "days": 3}, "what was made with a picture it is not shown is not its own")
            photo_lapse.catch_up(self.ws)
            found = self.of()
            self.assertEqual((len(found["pictures"]), found["left_out"]), (3, []))
            self.assertNotIn(closed.split("#")[0], json.dumps([found, self.site()]))
            self.assertNotIn("2026-04-01", json.dumps([found, self.site()]))
            with self.assertRaises(CollatorError):
                photo_lapse.picture(self.ws, self.site(), mine["mark"], closed)
            with self.assertRaises(CollatorError):
                photo_lapse.film(self.ws, self.site(), found["mark"])
        self.assertEqual(self.of(), mine)
        # Closed since: no reader is shown it again.
        sources.set_fences(self.ws, closed.split("#")[0], add=[next(name for name, spec in self.ws.profile.fences.items() if "local" in spec["keeps_out"])], why="Closed since")
        self.assertNotIn(closed, json.dumps(self.of()))

    def test_only_the_latest_are_kept_and_another_method_makes_them_again(self):
        self.quick()
        views = self.days(1, 5, 1)
        photo_lapse.catch_up(self.ws)
        marks = [self.of()["mark"]]
        for view in views[1][1:]:
            photo_lapse.answer(self.ws, self.site(), "2026-03-04", view)
            photo_lapse.catch_up(self.ws)
            marks.append(self.of()["mark"])
        store = photo_lapse.Kept(self.ws)
        self.assertEqual(len(set(marks)), 5)
        photo_lapse.answer(self.ws, self.site(), "2026-03-07", views[2][0])
        photo_lapse.catch_up(self.ws)
        kept = [json.loads(text)["mark"] for _, text in store.of(self.site()["anchor"])]
        self.assertEqual(len(kept), 5, "the latest four, and the one made with no picture chosen by a person")
        self.assertEqual(json.loads(store.of(self.site()["anchor"])[-1][1])["chosen"], {})
        self.assertEqual(sorted(p.name for p in store.pictures.iterdir()), sorted(set(kept)))
        self.assertEqual(photo_auto.waiting(self.ws)["lapses"], 0)
        photo_lapse._TEXTS.clear()
        with mock.patch.object(drawing, "METHOD", drawing.METHOD + 1):
            self.assertEqual(photo_auto.waiting(self.ws)["lapses"], 1, "the next version counts it as still to be made")
            self.assertEqual(self.of(), {"ready": False, "days": 3})
            self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 1)
            self.assertEqual(len(list(store.pictures.iterdir())), 1)

    def wait(self):
        for _ in range(600):
            if not photo_lapse.progress(self.ws)["running"]:
                return photo_lapse.progress(self.ws)
            time.sleep(0.05)
        self.fail("the run did not end")

    def test_the_background_run_ends_and_says_what_it_could_not_make(self):
        self.quick()
        self.days(1, 1, 1)
        self.assertEqual(photo_lapse.progress(self.ws), {"running": False, "done": 0, "of": 0})
        said = photo_lapse.in_background(self.ws, [self.site()])
        self.assertEqual(said["of"], 1)
        self.assertEqual(self.wait(), {"running": False, "done": 1, "of": 1})
        self.assertTrue(self.of()["ready"])
        self.assertFalse(photo_lapse.failed(self.ws, self.site()))
        self.photo(3, Shot(MIDDLE + 4, MIDDLE, 330, 5), "2026-04-01T10:00:00")
        photo_sites.catch_up(self.ws)
        drawing.study.side_effect = CollatorError("the helper stopped")
        photo_lapse.in_background(self.ws, [self.site()])
        self.assertIn("the helper stopped", self.wait()["stopped"])
        self.assertTrue(photo_lapse.failed(self.ws, self.site()))
        asked = drawing.study.call_count
        photo_lapse.in_background(self.ws, [self.site()])
        self.wait()
        self.assertEqual(drawing.study.call_count, asked, "it is not tried again on every visit")
        drawing.study.side_effect = simple
        self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 1, "but a run a person starts does")

    def test_a_run_elsewhere_is_said(self):
        self.quick()
        self.days(1, 1)
        with self.ws.alone(photo_lapse.ALONE):
            self.assertIn("Another time-lapse run", photo_lapse.catch_up(self.ws)["waiting"])
            photo_lapse.in_background(self.ws, [self.site()])
            self.assertIn("Another time-lapse run", self.wait()["stopped"])
        photo_lapse.catch_up(self.ws)
        self.assertNotIn("stopped", photo_lapse.in_background(self.ws, [self.site()]), "what the other run has made waits for nothing")
        self.photo(3, Shot(MIDDLE + 4, MIDDLE, 330, 5), "2026-04-01T10:00:00")
        photo_sites.catch_up(self.ws)
        photo_lapse.in_background(self.ws, [self.site()])
        self.assertEqual(self.wait(), {"running": False, "done": 1, "of": 1})

    def test_what_another_program_made_since_is_no_trouble_any_more(self):
        self.quick()
        self.days(1, 1)
        drawing.study.side_effect = CollatorError("the helper stopped")
        photo_lapse.in_background(self.ws, [self.site()])
        self.assertIn("the helper stopped", self.wait()["stopped"])
        drawing.study.side_effect = simple
        photo_lapse.catch_up(self.ws)
        self.assertEqual(photo_lapse.in_background(self.ws, [self.site()]).get("stopped"), None)
        self.assertFalse(photo_lapse.failed(self.ws, self.site()))

    def test_the_one_looked_at_goes_before_the_others(self):
        self.days(1, 1)
        site, order, go = self.site(), [], threading.Event()
        named = [{**site, "id": f"site-{n}", "number": n, "anchor": f"{n}"} for n in range(5)]

        def made(ws, one):
            order.append(one["id"])
            go.wait(20)

        with mock.patch.object(photo_lapse, "work_out", made), mock.patch.object(photo_lapse, "waiting", lambda ws, sites: list(sites)):
            photo_lapse.in_background(self.ws, named[:4])
            while not order:
                time.sleep(0.01)
            self.assertEqual(photo_lapse.in_background(self.ws, [named[3]], first=True)["of"], 4)
            self.assertEqual(photo_lapse.in_background(self.ws, [named[4]], first=True)["of"], 5)
            go.set()
            self.assertEqual((self.wait()["done"], order), (5, ["site-0", "site-4", "site-3", "site-1", "site-2"]))

    def test_a_video_and_the_list_beside_it(self):
        views = self.days(1, 1, 1, 1)
        photo_lapse.catch_up(self.ws)
        photo_lapse.answer(self.ws, self.site(), "2026-03-07")
        site, found = self.site(), self.of()
        with mock.patch.dict(photo_lapse.FILM, {"side": 240, "rest": 0.2, "fade": 0.2, "last": 0.4, "rate": 10}):
            out = photo_lapse.film(self.ws, site, found["mark"])
            again = photo_lapse.film(self.ws, site, found["mark"], photo_lapse.ORIGINAL)
        path = Path(out["path"])
        self.assertEqual((path.parent, path.name), (self.ws.root / "exports", out["name"]))
        self.assertRegex(path.name, r"^time-lapse-\d{4}-\d\d-\d\d-\d{6}(-\d+)?-" + found["mark"][:8] + r"\.mp4$")
        self.assertNotEqual(out["name"], again["name"])
        self.assertEqual(out["bytes"], path.stat().st_size)
        seen = visual.info(path, "video")
        self.assertEqual(seen["width"], 240)
        self.assertGreater(seen["height"], 240)
        self.assertAlmostEqual(seen["duration_ms"] / 1000, out["seconds"], delta=0.15)
        tones = 13 if int(platform.mac_ver()[0].split(".")[0]) >= 15 else 1  # sRGB, which the system's writer names from macOS 15 on
        self.assertEqual(struct.unpack(">HHH", path.read_bytes().partition(b"colrnclx")[2][:6]), (1, tones, 1))
        listed = json.loads(path.with_suffix(".json").read_text())
        self.assertEqual([(row["day"], row["view"], row["chosen_by"]) for row in listed["pictures"]], [(row["day"], row["view"], "Collator") for row in found["pictures"]])
        self.assertEqual(listed["days_left_out"], [{"day": "2026-03-07", "why": "left out by a person"}])
        self.assertEqual([row["sha256"] for row in listed["pictures"]], [sources.load_meta(self.ws, row["source"])["sha256"] for row in found["pictures"]])
        self.assertTrue(all("evened" in row for row in listed["pictures"]))
        self.assertFalse(any("evened" in row for row in json.loads(Path(again["path"]).with_suffix(".json").read_text())["pictures"]))
        self.assertEqual(sorted(p.suffix for p in (self.ws.root / "exports").iterdir()), [".json", ".json", ".mp4", ".mp4"], "nothing half made is left")
        self.assertEqual(len(views), 4)
        with self.assertRaises(CollatorError):
            photo_lapse.film(self.ws, site, "0" * 12)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaises(CollatorError):
            photo_lapse.film(self.ws, site, found["mark"])

    def filmed(self, fails=None):
        def film(pictures, path, **more):
            if fails:
                raise fails
            Path(path).write_bytes(b"video")
            return {"seconds": 1.0}

        return mock.patch.object(drawing, "film", side_effect=film)

    def test_a_video_is_saved_whole_or_not_at_all(self):
        self.quick()
        self.days(1, 1, 1)
        photo_lapse.catch_up(self.ws)
        site, mark, folder = self.site(), self.of()["mark"], self.ws.root / "exports"
        there = lambda: sorted(p.name for p in folder.iterdir())  # noqa: E731
        before = there()
        full = OSError(28, "No space left on device")
        with self.filmed(full), self.assertRaisesRegex(CollatorError, "could not be written: No space left"):
            photo_lapse.film(self.ws, site, mark)
        with self.filmed(), mock.patch.object(photo_lapse, "write_bytes_atomic", side_effect=full), self.assertRaisesRegex(CollatorError, "could not be written: No space left"):
            photo_lapse.film(self.ws, site, mark)
        with self.filmed(), mock.patch.object(photo_lapse.os, "replace", side_effect=full), self.assertRaisesRegex(CollatorError, "could not be written"):
            photo_lapse.film(self.ws, site, mark)
        self.assertEqual(there(), before)
        folder.chmod(0o500)
        self.addCleanup(folder.chmod, 0o700)
        with self.filmed(), self.assertRaisesRegex(CollatorError, "could not be written"):
            photo_lapse.film(self.ws, site, mark)
        folder.chmod(0o700)
        # Several at once have a name each, and what a save that was stopped left behind goes after a day, and nothing else.
        for name, hours, holds in (("old", 30, "video.mp4.sb-078d51e3-dXzMH7"), ("older", 90, "video.mp4"), ("new", 1, "video.mp4"), ("kept", 30, "notes.txt"), ("named", 30, "video.mp4.notes")):
            (folder / (photo_lapse.MAKING + name)).mkdir()
            (folder / (photo_lapse.MAKING + name) / holds).touch()
            os.utime(folder / (photo_lapse.MAKING + name), (time.time() - hours * 3600,) * 2)
        made = []
        with self.filmed():
            at_once = [threading.Thread(target=lambda: made.append(photo_lapse.film(self.ws, site, mark)["name"])) for _ in range(6)]
            for one in at_once:
                one.start()
            for one in at_once:
                one.join()
        self.assertEqual((len(set(made)), sorted(set(there()) - set(before))), (6, sorted([*(photo_lapse.MAKING + name for name in ("kept", "named", "new")), *made, *(name[:-3] + "json" for name in made)])))
        for name in made:
            self.assertEqual(json.loads((folder / name).with_suffix(".json").read_text())["video"], name)

    def test_a_list_whose_video_was_moved_away_is_kept(self):
        now = "2026-05-03-120000"
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(photo_lapse.datetime, "datetime", mock.Mock(now=lambda: type("Now", (), {"__format__": lambda self, _: now})())):
            Path(folder, f"time-lapse-{now}-abcdef12.json").write_text("the first")
            self.assertEqual(photo_lapse._reserved(Path(folder), "abcdef123456").name, f"time-lapse-{now}-2-abcdef12.mp4")
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), [f"time-lapse-{now}-2-abcdef12.mp4", f"time-lapse-{now}-abcdef12.json"])

    def test_no_video_is_made_of_what_is_about_to_change(self):
        self.quick()
        views = self.days(1, 2, 1)
        photo_lapse.catch_up(self.ws)
        other = next(view for view in views[1] if view != self.shown()["03-04"])
        photo_lapse.answer(self.ws, self.site(), "2026-03-04", other)
        self.assertTrue(self.of()["behind"])
        with self.filmed(), self.assertRaisesRegex(CollatorError, "still to be made again"):
            photo_lapse.film(self.ws, self.site(), self.of()["mark"])
        photo_lapse.catch_up(self.ws)
        with self.filmed():
            made = photo_lapse.film(self.ws, self.site(), self.of()["mark"])
        listed = json.loads(Path(made["path"]).with_suffix(".json").read_text())["pictures"][1]
        self.assertEqual((listed["view"], listed["chosen_by"]), (other, "a person"))

    def test_the_line_of_a_video_reaches_from_the_first_day_to_the_last_left_out_ones_too(self):
        self.quick()
        self.days(1, 1, 1, 1, 1)
        for day in ("2026-03-01", "2026-03-13"):
            photo_lapse.answer(self.ws, self.site(), day)
        photo_lapse.catch_up(self.ws)
        with self.filmed() as film:
            photo_lapse.film(self.ws, self.site(), self.of()["mark"])
        self.assertEqual(film.call_args.kwargs["skipped"], [0, 1])
        self.assertEqual([(one["day"], one["date"], one["at"]) for one in film.call_args.args[0]], [("Day 1", "2026-03-04", 0.25), ("Day 4", "2026-03-07", 0.5), ("Day 7", "2026-03-10", 0.75)])

    def test_a_video_of_open_pictures_tells_nothing_of_closed_ones(self):
        """Of what is fenced from exports the list and the line under the pictures say only how many days are left out."""
        workspace.set_fence_policy(self.ws.root, "health", ["export"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.quick()
        views = self.days(1, 1, 1, 1, 1)
        for view in (views[0][0], views[3][0]):
            sources.set_fences(self.ws, view.split("#")[0], add=["health"], why="Closed to exports")
        photo_regions.answer(self.ws, [views[3][0].split("#")[0]], "hood", None, "yes")
        self.assertEqual(self.site()["name"], "Hood")
        photo_lapse.catch_up(self.ws)
        for day in ("2026-03-01", "2026-03-10", "2026-03-07"):
            photo_lapse.answer(self.ws, self.site(), day)
        with self.filmed() as film:
            path = Path(photo_lapse.film(self.ws, self.site(), self.of()["mark"])["path"]).with_suffix(".json")
        text = path.read_text()
        self.assertEqual((json.loads(text)["days_left_out"], json.loads(text)["days_fenced_from_exports"]), ([{"day": "2026-03-07", "why": "left out by a person"}], 2))
        self.assertEqual(film.call_args.kwargs["skipped"], [(7 - 4) / (13 - 4)])
        for told in ("2026-03-01", "2026-03-10", "Hood", "anchor", "window", self.site()["id"], *(view.split("#")[0] for view in (views[0][0], views[3][0]))):
            self.assertNotIn(told, text)

    def test_subregion_time_lapse_locates_parent_and_skewed_views_without_polluting_missing_dates(self):
        import cmath
        from collator import packages, page_lapse
        from test_photo_regions import manifest
        from test_photo_sites import PARTS

        (self.folder / "parts.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
        packages.install(self.ws, self.folder / "parts.json")

        d1 = self.photo(0, Shot(MIDDLE, MIDDLE, 260, 0, 900), "2026-03-01T10:00:00", place="badge")
        d2 = self.photo(1, Shot(MIDDLE + 4, MIDDLE - 3, 270, 5, 900), "2026-03-04T10:00:00", place="badge")
        photo_sites.catch_up(self.ws)

        # Register parent-region ("grille") shots without SIFT site fits so the sub-region locator must recover them.
        d3 = self.photo(2, Shot(MIDDLE - 80, MIDDLE + 60, 680, 24, 1500), "2026-03-07T10:00:00", place="grille")
        skew_jpg = self.folder / "skew-grille.jpg"
        rot = cmath.exp(1j * math.radians(-16))
        span_x, span_y = 480 / 0.80, 480
        at = lambda z: ((w := complex(MIDDLE + 20, MIDDLE - 15) + rot * complex((z.real - 0.5) * span_x, (z.imag - 0.5) * span_y)).real / WORLD, w.imag / WORLD)  # noqa: E731
        c0, rx, dy = at(0j), at(1 + 0j), at(1j)
        skew_jpg.write_bytes(visual.warp(self.worlds[3], c0, (rx[0] - c0[0], rx[1] - c0[1]), (dy[0] - c0[0], dy[1] - c0[1]), 1200))
        d4 = media.add(self.ws, [skew_jpg], "car", package="garage", captured_at="2026-03-10T10:00:00", text="skip")["captures"][0]["source_id"]
        photo_regions.answer(self.ws, [d4], "grille", None, "yes")
        # Unrelated panel placed in "grille" on day 5: must neither match nor pollute badge's left_out.
        other_png = Painted(93).save(self.folder / "other-panel.png")
        neg_jpg = Shot(MIDDLE, MIDDLE, 480, 0, 900).take(other_png, self.folder / "neg-grille.jpg")
        d5 = media.add(self.ws, [neg_jpg], "car", package="garage", captured_at="2026-03-13T10:00:00", text="skip")["captures"][0]["source_id"]
        photo_regions.answer(self.ws, [d5], "grille", None, "yes")

        sites_before = photo_sites.index(self.ws)["sites"]
        badge_before = next(s for s in sites_before if (s["place"] or {}).get("region") == "badge")
        self.assertEqual(badge_before["days"], 2)
        self.assertGreaterEqual(badge_before.get("locate_uncached", 0), 3)

        self.assertEqual(photo_lapse.catch_up(self.ws)["errors"], [])
        badge_after = next(s for s in photo_sites.index(self.ws)["sites"] if (s["place"] or {}).get("region") == "badge")
        self.assertEqual(badge_after.get("locate_uncached", 0), 0)
        found = photo_lapse.of(self.ws, badge_after)
        self.assertTrue(found["ready"] and not found["behind"])
        self.assertEqual([row["source"] for row in found["pictures"]], [d1, d2, d3, d4])
        self.assertNotIn(d5, [row["source"] for row in (*found["pictures"], *found["left_out"])])

        series = page_lapse.one(self.ws, badge_after["id"], series=True)
        self.assertEqual([row["source"] for row in series["pictures"]], [d1, d2, d3, d4])
        self.assertEqual(series["left_out"], [])

        for how in (photo_lapse.ORIGINAL, photo_lapse.NORMALIZED):
            data = photo_lapse.picture(self.ws, badge_after, found["mark"], d4 + "#image", how, 240)
            self.assertEqual(jpeg_size(data), (240, 240, 3))

        with mock.patch.object(drawing, "locate", side_effect=AssertionError("cached already")):
            self.assertEqual(photo_lapse.catch_up(self.ws), {"made": 0, "of": 0, "errors": []})

    def test_transient_locator_and_reference_read_failures_stay_retryable(self):
        from collator import packages
        from test_photo_regions import manifest
        from test_photo_sites import PARTS

        (self.folder / "parts.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
        packages.install(self.ws, self.folder / "parts.json")

        d1 = self.photo(0, Shot(MIDDLE, MIDDLE, 260, 0, 900), "2026-03-01T10:00:00", place="badge")
        d2 = self.photo(1, Shot(MIDDLE + 4, MIDDLE - 3, 270, 5, 900), "2026-03-04T10:00:00", place="badge")
        photo_sites.catch_up(self.ws)
        d3 = self.photo(2, Shot(MIDDLE - 60, MIDDLE + 45, 640, 20, 1400), "2026-03-07T10:00:00", place="grille")

        real_path_of = photo_fits.path_of

        # 1) Partial reference failure must not persist misses under the two-reference digest.
        with mock.patch.object(photo_fits, "path_of", side_effect=lambda ws, v, m, o=None: (_ for _ in ()).throw(OSError("ref offline")) if v.startswith(d2) else real_path_of(ws, v, m, o)):
            photo_lapse.catch_up(self.ws)
        self.assertEqual(photo_lapse.Kept(self.ws)._with(lambda con: con.execute("select count(*) from located").fetchone()[0]), 0)

        # 2) Candidate path_of OSError records missed, throttles background polling, and retries on foreground catch_up.
        with mock.patch.object(photo_fits, "path_of", side_effect=lambda ws, v, m, o=None: (_ for _ in ()).throw(OSError("cand offline")) if v.startswith(d3) else real_path_of(ws, v, m, o)):
            photo_lapse.catch_up(self.ws)
        badge = next(s for s in photo_sites.index(self.ws)["sites"] if (s["place"] or {}).get("region") == "badge")
        self.assertEqual(photo_lapse.waiting(self.ws, [badge]), [])
        self.assertEqual(len(photo_lapse.of(self.ws, badge)["pictures"]), 2)

        # 3) Undecodable candidate bytes return {"unread": True} from the helper and are not cached as None.
        bad_jpg = self.folder / "corrupt.jpg"
        bad_jpg.write_bytes(b"not a valid image")
        with mock.patch.object(photo_fits, "path_of", side_effect=lambda ws, v, m, o=None: bad_jpg if v.startswith(d3) else real_path_of(ws, v, m, o)):
            photo_lapse.catch_up(self.ws)
        self.assertEqual(photo_lapse.Kept(self.ws)._with(lambda con: con.execute("select count(*) from located").fetchone()[0]), 0)

        # 4) Once readable again, foreground catch_up locates d3 and aligns all three days.
        photo_lapse.catch_up(self.ws)
        badge = next(s for s in photo_sites.index(self.ws)["sites"] if (s["place"] or {}).get("region") == "badge")
        self.assertEqual([r["source"] for r in photo_lapse.of(self.ws, badge)["pictures"]], [d1, d2, d3])
        self.assertEqual(photo_lapse.waiting(self.ws, [badge]), [])


if __name__ == "__main__":
    unittest.main()
