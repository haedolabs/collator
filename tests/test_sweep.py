"""Clips drawn side by side as one video: which frame stands when, forward and backward, and what part of it."""
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from collator import CollatorError, photo_sweeps
from extractors import sweep

W, H, FULL = 160, 96, [0, 0, 0, 1, 0, 0, 1]
RED = (200, 30, 30)


def tone(k):
    return 40 + 2 * k


def clip(path, count, rate=30, turned=0, marked=lambda k: None):
    """A clip whose frame k is one gray, `tone(k)`, with a red square of 16 pixels where `marked` puts its corner."""
    data = bytearray()
    for k in range(count):
        frame, at = bytearray(bytes([tone(k)] * 3) * (W * H)), marked(k)
        if at:
            for y in range(at[1], at[1] + 16):
                frame[3 * (y * W + at[0]):3 * (y * W + at[0] + 16)] = bytes(RED * 16)
        data += frame
    plain = path.with_name("plain-" + path.name) if turned else path
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(rate), "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv",
                    "-c:v", "libx264", "-crf", "8", "-g", "20", "-bf", "2", "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(plain)],
                   input=bytes(data), check=True)
    if turned:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-display_rotation", str(turned), "-i", str(plain), "-c", "copy", str(path)], check=True)
    return str(path)


def pictures(path, width, height):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    size = 3 * width * height
    return [raw[i:i + size] for i in range(0, len(raw), size)]


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg") and shutil.which("swiftc"), "needs macOS with the Swift compiler, and ffmpeg")
class SweepTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="collator-sweep-"))
        cls.one, cls.two = clip(cls.folder / "one.mp4", 90), clip(cls.folder / "two.mp4", 90)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def film(self, sides, seconds, side=96, **said):
        to = self.folder / f"{self.id().rsplit('.')[-1]}.mp4"
        to.unlink(missing_ok=True)
        made = sweep.film(sides, to, side, seconds, **said)
        shown = pictures(to, made["width"], made["height"])
        self.assertEqual(len(shown), made["frames"])

        def at(k, x, y):  # the color at a point of a side, in fractions of it: x past 1 is on the next one
            i, x = int(x), x - int(x)
            p = 3 * (int(y * side) * made["width"] + i * (side + sweep.GAP) + int(x * side))
            return tuple(shown[k][p:p + 3])
        return made, at

    def near(self, found, want, by=4):
        self.assertTrue(all(abs(a - b) <= by for a, b in zip(found, want)), f"{found} is not {want}")

    def test_both_sides_show_the_frame_of_their_moment(self):
        made, at = self.film([{"path": self.one, "clock": [{"from": 0, "to": 1000, "at": 500, "till": 1500}], "places": [FULL]},
                              {"path": self.two, "clock": [{"from": 0, "to": 1000, "at": 2500, "till": 500}], "places": [FULL]}], 1.0)
        self.assertEqual((made["frames"], made["rate"], made["width"], made["height"]), (30, 30, 200, 96))
        for k in range(30):
            self.assertEqual([round(made["shown"][i][k] * 30 / 1000) for i in (0, 1)], [15 + k, 75 - 2 * k])
            self.near(at(k, .5, .5), [tone(15 + k)] * 3)
            self.near(at(k, 1.5, .5), [tone(75 - 2 * k)] * 3)

    def test_a_side_is_empty_between_its_stretches_and_may_jump(self):
        made, at = self.film([{"path": self.one, "clock": [{"from": 0, "to": 300, "at": 2000, "till": 2300}, {"from": 600, "to": 1000, "at": 100, "till": 500}], "places": [FULL]}], 1.0)
        moments = made["shown"][0]
        self.assertEqual([k for k, ms in enumerate(moments) if ms is None], list(range(9, 18)))
        self.near(at(12, .5, .5), [sweep.EMPTY] * 3)
        for k, frame in ((0, 60), (8, 68), (18, 3), (29, 14)):
            self.near(at(k, .5, .5), [tone(frame)] * 3)

    def test_a_reversed_pass_keeps_the_pixels_and_time_of_the_same_frame_after_a_seek(self):
        keep = [k for k in range(90) if k < 30 or k <= 60 and not k % 3 or k > 60 and not k % 2]
        marked = set(keep[::2])
        source = clip(self.folder / "striped.mp4", 90, marked=lambda k: (72, 40) if k in marked else None)
        path = self.folder / "uneven.mov"
        subprocess.run(["ffmpeg", "-v", "error", "-i", source, "-vf",
                        "select='lt(n,30)+between(n,30,60)*not(mod(n,3))+gt(n,60)*not(mod(n,2))'",
                        "-fps_mode", "vfr", "-crf", "8", str(path)], check=True)
        for start in (2900, 2877):
            with self.subTest(start=start):
                panes = [{"path": str(path), "clock": [{"from": 0, "to": start, "at": at, "till": start - at}], "places": [FULL]}
                         for at in (0, start)]
                made, color = self.film(panes, start / 1000, rate=30)
                for side, moments in enumerate(made["shown"]):
                    for k, ms in enumerate(moments):
                        want = abs(side * start - k * 1000 / 30)
                        n = round(ms * .03)
                        self.assertIn(n, keep)
                        self.assertAlmostEqual(ms, n * 1000 / 30, delta=.051)
                        self.assertLessEqual(abs(ms - want), min(abs(i * 1000 / 30 - want) for i in keep) + .1)
                        r, g, b = color(k, side + .5, .5)
                        self.assertEqual(r > g + 80, n in marked, (side, k, ms))

    def test_even_a_slow_clip_shows_the_last_frame_of_the_pass(self):
        for rate in (10, 12, 24, 30, 60):
            path = clip(self.folder / f"end-{rate}.mp4", rate + 5, rate=rate, marked=lambda k: (72, 40) if k == rate else None)
            alone = [{"from_ms": 0, "to_ms": 1000}]
            timed = photo_sweeps._timed({"way": -1, "moments": [[0, 1000], [1000, 0]]}, ({}, {}))
            for sides, whole in ((alone, photo_sweeps._looped(alone)), timed):
                with self.subTest(rate=rate, sides=len(sides)):
                    made, at = self.film([{"path": path, "clock": side["clock"], "places": [FULL]} for side in sides], whole / 1000)
                    self.assertEqual((made["rate"], made["frames"]), (rate, rate + (2 if rate == 60 else 1)))
                    self.assertEqual([row[-1] for row in made["shown"]], [side["to_ms"] for side in sides])
                    self.assertTrue(all(None not in row for row in made["shown"]))
                    self.near(at(made["frames"] - 1, .5, .5), RED, 12)

    def test_no_picture_comes_from_past_the_end_of_a_pass_and_no_side_runs_out(self):
        quick = [clip(self.folder / f"quick-{n}.mp4", 80, rate=60) for n in (0, 1)]  # what follows a pass's last frame may be another scene
        end = 1000 / 60
        alone = [{"from_ms": 0, "to_ms": 1000}, {"from_ms": 0, "to_ms": 1010}], [{"from_ms": 0, "to_ms": 1000}, {"from_ms": 200, "to_ms": 600}], [{"from_ms": 100, "to_ms": 1000}]
        looped = [(sides, photo_sweeps._looped(sides)) for sides in alone]
        timed = photo_sweeps._timed({"way": -1, "moments": [[0, 1100], [500, 600], [1000, 100]]}, ({}, {}))
        for sides, whole in [*looped, timed]:
            made, at = self.film([{"path": path, "clock": side["clock"], "places": [FULL]} for path, side in zip(quick, sides)], whole / 1000)
            self.assertEqual(made["rate"], 60)
            for i, side in enumerate(sides):
                low, high = sorted((side["from_ms"], side["to_ms"]))
                self.assertNotIn(None, made["shown"][i], "a side is never empty")
                self.assertTrue(all(low - end / 2 <= ms <= high + end / 2 for ms in made["shown"][i]), (low, high, made["shown"][i]))
                self.near(at(made["frames"] - 1, i + .5, .5), [tone(round(made["shown"][i][-1] / end))] * 3)
        self.assertEqual([made["shown"][0][-1], made["shown"][1][-1]], [1000, 100], "the last frame of both stands at the end")

    def test_every_moment_of_a_video_has_a_frame_of_each_pass(self):
        draw = random.Random(4)
        for _ in range(400):
            sides = [{"from_ms": (low := draw.randrange(5000)), "to_ms": low + draw.randrange(1, 4000)} for _ in range(draw.choice((1, 2, 2)))]
            if len(sides) > 1 and draw.random() < .5:
                sides[1]["to_ms"] = sides[1]["from_ms"] + sides[0]["to_ms"] - sides[0]["from_ms"] + draw.randrange(70)
            whole, rate = photo_sweeps._looped(sides), draw.choice((10, 12, 24, 25, 30, 48, 50, 60))
            for k in range(math.ceil((whole - .01) * rate / 1000)):
                ms = 1000 * k / rate + .01
                for side in sides:
                    row = next((row for row in side["clock"] if row["from"] <= ms < row["to"]), None)
                    self.assertIsNotNone(row, (sides, k))
                    shown = row["at"] + (row["till"] - row["at"]) * (ms - row["from"]) / (row["to"] - row["from"])
                    self.assertTrue(side["from_ms"] <= shown <= side["to_ms"] + 1e-6, (side, k, shown))
            self.assertTrue(all(row["to"] - row["from"] > 0 for side in sides for row in side["clock"]))

    def test_a_place_that_moves_through_the_frame_holds_still(self):
        moving = clip(self.folder / "moving.mp4", 60, marked=lambda k: (10 + 2 * k, 20 + k // 2))
        places = [[1000 * k / 30, (10 + 2 * k - 8) / W, (20 + k // 2 - 8) / H, 32 / W, 0, 0, 32 / H] for k in range(60)]
        clock = [{"from": 0, "to": 1900, "at": 0, "till": 1900}]
        steady, at = self.film([{"path": moving, "clock": clock, "places": places}], 1.9)
        for k in range(steady["frames"]):
            self.near(at(k, .5, .5), RED, 12)
            for x, y in ((.15, .5), (.85, .5), (.5, .15), (.5, .85)):
                self.assertLess(at(k, x, y)[0] - at(k, x, y)[1], 40, (k, x, y))
        _, at = self.film([{"path": moving, "clock": clock, "places": [places[0]]}], 1.9)
        self.near(at(0, .5, .5), RED, 12)
        self.assertLess(at(30, .5, .5)[0] - at(30, .5, .5)[1], 40, "with one place for the whole clip, what moved is gone")

    def test_each_side_is_drawn_from_its_own_clip_where_both_are_enlarged(self):
        ones = [clip(self.folder / f"mark-{i}.mp4", 12, marked=lambda k, at=at: at) for i, at in enumerate(((40, 30), (90, 50)))]
        parts = [[[0, (x - 24) / W, (y - 24) / H, 64 / W, 0, 0, 64 / H]] for x, y in ((40, 30), (90, 50))]
        _, at = self.film([{"path": one, "clock": [{"from": 0, "to": 400, "at": 0, "till": 400}], "places": part} for one, part in zip(ones, parts)], .4, 192)
        for i in (0, 1):
            self.near(at(5, i + .5, .5), RED, 12)
            for x, y in ((.1, .5), (.9, .5), (.5, .1), (.5, .9)):
                self.near(at(5, i + x, y), [tone(5)] * 3)

    def test_the_finest_lines_stay_when_drawn_between_the_pixels(self):
        lines = self.folder / "lines.mp4"  # a wave over three pixels, drawn half a pixel aside
        wave = bytes(v for x in range(W) for v in [round(128 + 60 * math.cos(2 * math.pi * x / 3))] * 3)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", "30", "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-c:v", "libx264", "-crf", "4",
                        "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", str(lines)], input=wave * H * 9, check=True)
        _, at = self.film([{"path": str(lines), "clock": [{"from": 0, "to": 200, "at": 0, "till": 200}], "places": [[0, 32.5 / W, 0, 96 / W, 0, 0, 1]]}], .2)
        row = [at(2, (x + .5) / 96, .5)[0] for x in range(24, 72)]
        kept = 2 / 48 * abs(sum(v * complex(math.cos(2 * math.pi * x / 3), math.sin(2 * math.pi * x / 3)) for x, v in enumerate(row)))
        self.assertGreater(kept, 50, "drawn by the mean of the two pixels beside it, 30 is left of 60")

    def test_a_side_is_turned_as_asked(self):
        corner = clip(self.folder / "corner.mp4", 12, marked=lambda k: (0, 0))
        quarter = [0, 1, 0, 0, 1, -1, 0]  # its top runs down the frame's right edge
        _, at = self.film([{"path": corner, "clock": [{"from": 0, "to": 300, "at": 0, "till": 300}], "places": [quarter]}], .3)
        self.near(at(2, .05, .95), RED, 12)
        self.assertLess(at(2, .05, .05)[0], 100)

    def test_a_clip_that_was_held_upright_is_drawn_upright(self):
        for turned, corner in ((90, (.05, .95)), (180, (.95, .95)), (270, (.95, .05))):
            held = clip(self.folder / f"held-{turned}.mp4", 12, turned=turned, marked=lambda k: (0, 0))
            _, at = self.film([{"path": held, "clock": [{"from": 0, "to": 300, "at": 0, "till": 300}], "places": [FULL]}], .3)
            self.near(at(2, *corner), RED, 12)

    def test_the_captions_stand_under_the_pictures(self):
        side = {"path": self.one, "clock": [{"from": 0, "to": 300, "at": 0, "till": 300}], "places": [FULL]}
        self.assertGreater(self.film([{**side, "title": "2026-05-03", "more": "Played backward"}, side], .3, side=320)[0]["height"], 320)
        self.assertEqual(self.film([side, side], .3, side=320)[0]["height"], 320)

    def test_it_says_how_far_it_is(self):
        told = self.folder / "told"
        self.film([{"path": self.one, "clock": [{"from": 0, "to": 2000, "at": 0, "till": 2000}], "places": [FULL]}], 2.0, told=told)
        self.assertEqual(told.read_text(), "60 60")

    def test_what_cannot_be_drawn_is_said_and_leaves_no_video(self):
        side = {"path": self.one, "clock": [{"from": 0, "to": 300, "at": 0, "till": 300}], "places": [FULL]}
        (self.folder / "no.mp4").write_bytes(b"no clip")
        for wrong in ({"path": str(self.folder / "no.mp4")}, {"path": str(self.folder / "gone.mp4")}, {"places": []}, {"places": [[0, 0, 0, 1, 0, 0]]}, {"clock": [{"from": 3, "to": 3, "at": 0, "till": 9}]}):
            to = self.folder / "wrong.mp4"
            with self.assertRaises(CollatorError):
                sweep.film([{**side, **wrong}], to, 96, .3)
            self.assertFalse(to.exists())


if __name__ == "__main__":
    unittest.main()
