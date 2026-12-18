"""Native pixel measurements on invented disks and strokes."""
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from collator import ROOT
from extractors import mac


def _png(path, width=160, height=100, dots=(), strokes=(), textured=False, background=170):
    pixels = bytearray([background]) * (width * height)
    if textured:
        tones = bytes(161 + i % 19 for i in range(256))
        pixels[:] = random.Random(392).randbytes(len(pixels)).translate(tones)
    for x, y, r, tone in dots:
        for dy in range(-r, r + 1):
            for dx in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    pixels[(y + dy) * width + x + dx] = tone
    for x, y, dx, dy, length, tone in strokes:
        for step in range(length):
            pixels[(y + dy * step) * width + x + dx * step] = tone

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + pixels[i:i + width] for i in range(0, len(pixels), width))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


def _multiscale_field(path):
    dots = [(640, 640, 2, 40), (1280, 640, 8, 40), (2000, 700, 22, 40), (1200, 900, 6, 45)]
    strokes = [(640, 640, 1, 0, 17, 40)]
    strokes += [(1280, 640 + dy, 1, 0, 42, 40) for dy in range(-1, 2)]
    strokes += [(2000, 700 + dy, 1, 0, 120, 40) for dy in range(-3, 4)]
    return _png(path, width=3200, height=1600, dots=dots, strokes=strokes, textured=True)


def _rotate_jpeg(path):
    tiff = b"II" + struct.pack("<HIHHHIHHI", 42, 8, 1, 274, 3, 1, 6, 0, 0)
    exif = b"Exif\0\0" + tiff
    raw = path.read_bytes()
    path.write_bytes(raw[:2] + b"\xff\xe1" + struct.pack(">H", 2 + len(exif)) + exif + raw[2:])


@unittest.skipUnless(sys.platform == "darwin", "ImageIO needs macOS")
class FollicleDetectorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.png = self.folder / "field.png"

    def detect(self, path):
        return mac.run("follicles", path, source=ROOT / "mac/collator_follicles.swift")

    def check_angle(self, angle, expected, period):
        self.assertIsNotNone(angle)
        self.assertTrue(0 <= angle < period)
        self.assertLess(abs((angle - expected + period / 2) % period - period / 2), 5)

    def test_only_attached_strokes_measured_and_direction_reverses(self):
        for dx, dy, tone in [(1, 0, 50), (-1, 0, 50), (1, 1, 240), (-1, -1, 240)]:
            with self.subTest(dx=dx, dy=dy, tone=tone):
                _png(self.png, dots=[(60, 30, 4, 50), (30, 72, 3, 80), (125, 76, 3, 110)],
                     strokes=[(60, 30, dx, dy, 24, tone), (115, 12, 0, 1, 25, 50)])
                doc = self.detect(self.png)
                opening, = doc["openings"]
                self.assertLessEqual(math.hypot(opening["x"] - 60, opening["y"] - 30), 1)
                shaft, = opening["shafts"]
                angle = math.degrees(math.atan2(dy, dx))
                self.check_angle(shaft["axis_deg"], angle, 180)
                self.check_angle(shaft["direction_deg"], angle, 360)
                self.assertEqual(shaft["polarity"], "dark" if tone == 50 else "light")
                anchors = sorted((a for a in doc["landmarks"] if not a.get("family")), key=lambda a: a["x"])
                self.assertEqual([(a["x"], a["y"]) for a in anchors], [(30, 72), (125, 76)])
                self.assertNotEqual(anchors[0]["descriptor"], anchors[1]["descriptor"])

    def test_through_stroke_and_two_attached_bases_have_no_direction(self):
        for dots in [[(62, 35, 4, 50)], [(42, 35, 4, 50), (82, 35, 4, 50)]]:
            _png(self.png, dots=dots, strokes=[(42, 35, 1, 0, 41, 50)])
            doc = self.detect(self.png)
            self.assertEqual(len(doc["openings"]), len(dots))
            for opening in doc["openings"]:
                shaft, = opening["shafts"]
                self.assertIsNone(shaft["direction_deg"])
                self.check_angle(shaft["axis_deg"], 0, 180)

    def test_detached_material_and_thick_and_thin_line_ends(self):
        strokes = [(27, 30, 1, 0, 20, 50)]
        strokes.extend((70, 55 + k, 1, 0, 38, 50) for k in range(5))
        self.assertEqual(self.detect(_png(self.png, dots=[(20, 30, 4, 50)], strokes=strokes))["openings"], [])

    def test_two_diverging_branches(self):
        path = _png(self.png, dots=[(60, 40, 4, 50)], strokes=[
            (60, 40, 1, 0, 25, 50), (60, 40, 0, 1, 24, 50)])
        opening, = self.detect(path)["openings"]
        first, second = sorted(opening["shafts"], key=lambda s: s["direction_deg"])
        self.check_angle(first["direction_deg"], 0, 360)
        self.check_angle(second["direction_deg"], 90, 360)

    def test_blank_and_invalid_input(self):
        doc = self.detect(_png(self.png, width=1800, height=300))
        self.assertEqual((doc["width"], doc["height"]), (1800, 300))
        self.assertEqual(doc["analysis_width"], 1280)
        self.assertEqual(doc["landmarks"], [])
        self.assertEqual(doc["openings"], [])
        self.assertIn("insufficient_local_contrast", doc["quality"]["reasons"])
        self.png.write_bytes(b"unreadable")
        self.assertEqual(set(self.detect(self.png)), {"error"})

    def test_original_pixel_coordinates_after_reduction(self):
        _png(self.png, width=1920, height=480, dots=[(1440, 320, 8, 55)],
             strokes=[(1440, 320 + dy, -1, 0, 50, 55) for dy in [-1, 0, 1]])
        doc = self.detect(self.png)
        opening, = doc["openings"]
        self.assertEqual((doc["analysis_width"], doc["analysis_height"]), (1280, 320))
        self.assertLess(math.hypot(opening["x"] - 1440, opening["y"] - 320), 2)
        self.check_angle(opening["shafts"][0]["direction_deg"], 180, 360)

    def test_native_detail_and_overview_at_tile_corners(self):
        doc = self.detect(_multiscale_field(self.png))
        overview, detail = doc["analysis_passes"]
        self.assertEqual([p["opening_count_before_merge"] for p in [overview, detail]], [2, 2])
        self.assertEqual((detail["width"], detail["height"], detail["tiles_scanned"]), (3200, 1600, 15))
        self.assertTrue(detail["native"])
        found = sorted(doc["openings"], key=lambda a: a["x"])
        self.assertEqual([(a["pass"], a["pixel_pitch"]) for a in found],
                         [("detail", 1), ("overview", 2.5), ("overview", 2.5)])
        for opening, (x, y) in zip(found, [(640, 640), (1280, 640), (2000, 700)]):
            self.assertLess(math.hypot(opening["x"] - x, opening["y"] - y), opening["pixel_pitch"])
            self.check_angle(opening["shafts"][0]["direction_deg"], 0, 360)
        anchor, = (a for a in doc["landmarks"] if not a.get("family"))
        self.assertLess(math.hypot(anchor["x"] - 1200, anchor["y"] - 900), overview["pitch_x"])

    def test_detail_resolution_limit_still_scans_whole_frame(self):
        doc = self.detect(_png(self.png, width=6600, height=220))
        detail = doc["analysis_passes"][1]
        self.assertFalse(detail["native"])
        self.assertEqual(detail["width"], 6000)
        self.assertEqual(detail["frame_coverage"], 1)
        self.assertAlmostEqual(detail["pitch_x"], 1.1)
        self.assertIn("detail_resolution_capped", doc["quality"]["reasons"])

    def test_detail_rotation(self):
        _png(self.png, width=3200, height=800, dots=[(640, 159, 2, 40)], strokes=[(640, 159, 1, 0, 17, 40)])
        target = self.folder / "rotated.jpg"
        subprocess.run(["sips", "-s", "format", "jpeg", str(self.png), "--out", str(target)],
                       check=True, capture_output=True)
        _rotate_jpeg(target)
        doc = self.detect(target)
        detail = doc["analysis_passes"][1]
        self.assertEqual((detail["width"], detail["height"]), (800, 3200))
        opening, = doc["openings"]
        self.assertEqual((opening["pass"], opening["x"], opening["y"]), ("detail", 640, 640))
        self.check_angle(opening["shafts"][0]["direction_deg"], 90, 360)

    def test_anchors_under_turn_and_scale(self):
        dots = [(30, 28, 3, 55), (95, 40, 4, 132), (63, 76, 3, 210)]
        a = self.detect(_png(self.png, dots=dots))
        rotated = [(2 * (99 - y), 2 * x, 2 * r, tone) for x, y, r, tone in dots]
        b = self.detect(_png(self.png, width=200, height=320, dots=rotated))
        first, second = [[p for p in scan["landmarks"] if not p.get("family")] for scan in (a, b)]
        self.assertEqual(len(first), 3)
        self.assertEqual(len(second), 3)
        for mark in first:
            match = min(second, key=lambda other: math.dist(other["descriptor"], mark["descriptor"]))
            self.assertEqual((match["x"], match["y"]), (2 * (99 - mark["y"]), 2 * mark["x"]))

    def test_texture_registration_under_turn_and_lighting(self):
        from collator.follicle_geometry import align_views

        width, height = 704, 560
        rng = random.Random(19)
        dots = []
        for row in range(5):
            for column in range(6):
                x, y = 76 + 110 * column, 65 + 105 * row
                for _ in range(7):
                    dots.append((x + rng.randrange(-24, 25), y + rng.randrange(-24, 25),
                                 rng.randrange(3, 12), rng.randrange(30, 130)))
        first = _png(self.png, width=width, height=height, dots=dots)
        rotated = [(height - 1 - y, x, r, round(20 + .8 * tone)) for x, y, r, tone in dots]
        second = _png(self.folder / "turn.png", width=height, height=width, dots=rotated, background=156)
        native = ROOT / "mac/collator_follicles.swift"
        a, b = [mac.run("landmarks", path, source=native) for path in (first, second)]
        self.assertLessEqual(max(len(a["landmarks"]), len(b["landmarks"])), 320)
        result = align_views(a, b)
        self.assertEqual(result["status"], "aligned", result)
        self.assertAlmostEqual(result["alignment"]["roll_deg"], 90, delta=0.5)
        self.assertAlmostEqual(result["alignment"]["scale"], 1, delta=0.01)
        self.assertGreaterEqual(len(result["alignment"]["landmark_pairs"]), 8)

    def test_rotated_jpeg_and_heic(self):
        _png(self.png, dots=[(35, 24, 4, 50)], strokes=[(35, 24, 1, 0, 22, 50)])
        for fmt in ["jpeg", "heic"]:
            with self.subTest(fmt=fmt):
                target = self.folder / ("field." + fmt)
                subprocess.run(["sips", "-s", "format", fmt, str(self.png), "--out", str(target)],
                               check=True, capture_output=True)
                if fmt == "jpeg":
                    _rotate_jpeg(target)
                doc = self.detect(target)
                opening, = doc["openings"]
                expected = (75, 35, 90) if fmt == "jpeg" else (35, 24, 0)
                self.assertLessEqual(math.hypot(opening["x"] - expected[0], opening["y"] - expected[1]), 2)
                self.check_angle(opening["shafts"][0]["direction_deg"], expected[2], 360)
                self.assertEqual((doc["width"], doc["height"]), (100, 160) if fmt == "jpeg" else (160, 100))
