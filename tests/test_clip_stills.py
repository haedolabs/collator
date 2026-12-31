"""The best moments of invented clips: a scene of colored patches filmed in and out of focus, cut, panned, and turned."""
import json
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, clip_stills, media, photo_frames, sources, workspace
from extractors import visual
from _helpers import TempCache

FILMED = sys.platform == "darwin" and shutil.which("ffmpeg")


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)], check=True)


def scene(path, seed, size=(160, 90)):
    chance = random.Random(seed)
    pixels = bytes(chance.randrange(40, 220) for _ in range(size[0] * size[1] * 3))
    path.write_bytes(b"P6 %d %d 255\n" % size + pixels)
    return path


def film(path, still, seconds, filters, rate=30, size="1280:720"):
    ffmpeg("-loop", "1", "-framerate", rate, "-i", still, "-t", seconds, "-vf", f"scale={size}:flags=bicubic,{filters}",
           "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", path)
    return path


def row(at, focus=100.0, x=0.0, y=0.0, grow=0.0, turn=0.0, agree=0.99, middle=None):
    tiles = [focus] * 9
    tiles[4] = focus if middle is None else middle
    return [at, focus, *tiles, x, y, grow, turn, agree]


def rows(count, change=lambda n: {}, step=33):
    return [row(n * step, **change(n)) for n in range(count)]


class TrackTests(unittest.TestCase):
    def tracks(self, frames):
        return clip_stills.tracks(frames, 1920, 1080)

    def test_a_still_camera_is_one_track_of_at_most_five_stills(self):
        found = self.tracks(rows(300))
        self.assertEqual([(t["track"], t["from_ms"], t["to_ms"]) for t in found], [(0, 0, 299 * 33)])
        moments = sorted(s["at_ms"] for s in found[0]["stills"])
        self.assertEqual(len(moments), clip_stills.MOST)
        self.assertGreaterEqual(min(b - a for a, b in zip(moments, moments[1:])), 333)

    def test_the_sharpest_steadiest_moments_come_first(self):
        found = self.tracks(rows(120, lambda n: {"focus": 400.0 if 50 <= n < 60 else 60.0}))
        best = found[0]["stills"][0]
        self.assertTrue(50 * 33 <= best["at_ms"] < 60 * 33, best)
        shaken = self.tracks(rows(120, lambda n: {"x": 0.02 * (-1) ** n if n < 60 else 0.0}))
        self.assertTrue(all(s["at_ms"] > 58 * 33 for s in shaken[0]["stills"]), shaken)

    def test_what_is_sharp_behind_a_blurred_subject_does_not_win(self):
        found = self.tracks(rows(60, lambda n: {"focus": 400.0, "middle": 5.0} if n < 30 else {"focus": 150.0, "middle": 400.0}))
        self.assertGreaterEqual(found[0]["stills"][0]["at_ms"], 30 * 33)

    def test_a_cut_ends_a_track(self):
        for change in ({"agree": 0.1}, {"x": 0.4}):
            found = self.tracks(rows(120, lambda n: change if n == 60 else {}))
            self.assertEqual([(t["from_ms"], t["to_ms"]) for t in found], [(0, 59 * 33), (60 * 33, 119 * 33)], change)

    def test_a_drift_that_leaves_the_view_starts_another(self):
        for change in ({"x": 0.01}, {"y": -0.01}, {"grow": 0.01}, {"grow": -0.01}):
            found = self.tracks(rows(200, lambda n: change if 60 <= n < 140 else {}))
            self.assertGreaterEqual(len(found), 2, change)
            self.assertFalse(any(t["from_ms"] < 58 * 33 and t["to_ms"] > 142 * 33 for t in found), change)
        there_and_back = self.tracks(rows(200, lambda n: {"x": 0.004 if n % 100 < 50 else -0.004}))
        self.assertEqual(len(there_and_back), 1)

    def test_no_frame_belongs_to_two_tracks(self):
        chance = random.Random(5)
        for _ in range(30):
            frames = rows(200, lambda n: {"focus": chance.uniform(1, 300), "x": chance.gauss(0, .02), "y": chance.gauss(0, .02),
                                          "grow": chance.gauss(0, .01), "agree": chance.choice([.99] * 40 + [.2])})
            found = self.tracks(frames)
            self.assertEqual(found, self.tracks(frames))
            for a, b in zip(found, found[1:]):
                self.assertLess(a["to_ms"], b["from_ms"])
            for t in found:
                for s in t["stills"]:
                    self.assertTrue(t["from_ms"] <= s["at_ms"] <= t["to_ms"])
                    self.assertTrue(0 <= s["sharp"] <= 1 and 0 <= s["steady"] <= 1)

    def test_frames_too_close_to_measure_carry_no_movement(self):
        frames = [row(n * 8) if n % 4 == 0 else row(n * 8)[:11] for n in range(200)]
        found = self.tracks(frames)
        self.assertEqual([(t["from_ms"], t["to_ms"]) for t in found], [(0, 199 * 8)])

    def test_a_stretch_of_plain_blur_has_no_still(self):
        found = self.tracks(rows(120, lambda n: {"focus": 20.0 if n < 60 else 3.0, **({"x": 0.5} if n == 60 else {})}))
        self.assertEqual([(t["from_ms"], t["to_ms"]) for t in found], [(0, 59 * 33)])

    def test_nothing_to_go_on(self):
        self.assertEqual(self.tracks([]), [])
        self.assertEqual(len(self.tracks([row(0)])), 1, "a clip of one frame is one still")
        black = self.tracks(rows(60, lambda n: {"focus": 0.0, "agree": 0.0}))
        self.assertEqual(black, [])


class ChooseTests(unittest.TestCase):
    @staticmethod
    def still(at, sharp=.8, steady=.8, sure=.8, covers=1.0):
        return {"at_ms": at, "sharp": sharp, "steady": steady, "sure": sure, "covers": covers}

    def test_the_sharpest_that_shows_the_site_is_chosen(self):
        rows = [self.still(1), self.still(2, sharp=.95), self.still(3, sharp=1.0, covers=.1), self.still(4, sharp=1.0, sure=0)]
        self.assertEqual(clip_stills.choose(rows)["at_ms"], 2)
        self.assertEqual(clip_stills.choose(rows[::-1])["at_ms"], 2)
        self.assertEqual(clip_stills.choose([self.still(9), self.still(4)])["at_ms"], 4, "the first of two that are equal")
        self.assertEqual(clip_stills.choose([self.still(1, covers=.5), self.still(2, sharp=.75)])["at_ms"], 2)

    def test_none_when_none_will_do(self):
        self.assertIsNone(clip_stills.choose([]))
        self.assertIsNone(clip_stills.choose([self.still(1, covers=.2), self.still(2, sure=0)]))


class HeardTests(unittest.TestCase):
    def test_the_words_on_file_come_in_order(self):
        item = {"speech": {"en-US": {"segments": [{"start_ms": 900, "end_ms": 1500, "text": "second"}, {"start_ms": 0, "end_ms": 800, "text": "first"}]},
                           "de-DE": {"segments": []}}}
        self.assertEqual(clip_stills.heard(None, "s", item), [{"from_ms": 0, "to_ms": 800, "text": "first"},
                                                             {"from_ms": 900, "to_ms": 1500, "text": "second"}])
        self.assertEqual(clip_stills.heard(None, "s", {}), [])


@unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
class ClipTests(unittest.TestCase):
    profile = "research-archive"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.drawn = tempfile.TemporaryDirectory()
        at = Path(cls.drawn.name)
        one, two = scene(at / "one.ppm", 1), scene(at / "two.ppm", 2)
        cls.focus = film(at / "focus.mp4", one, 3, "boxblur=10:2:enable='lt(t,1)+gt(t,2)'")
        parts = [film(at / f"part{n}.mp4", still, 1.5, "null") for n, still in enumerate((one, two))]
        (at / "list.txt").write_text("".join(f"file '{p}'\n" for p in parts))
        cls.cut = at / "cut.mp4"
        ffmpeg("-f", "concat", "-safe", "0", "-i", at / "list.txt", "-c", "copy", cls.cut)
        cls.pan = film(at / "pan.mp4", scene(at / "wide.ppm", 3, (400, 90)), 3.5, "crop=1280:720:1920*clip(t-1\\,0\\,1.5)/1.5:0", size="3200:720")
        cls.turned = at / "turned.mov"
        ffmpeg("-display_rotation", "90", "-i", cls.focus, "-c", "copy", cls.turned)

    @classmethod
    def tearDownClass(cls):
        cls.drawn.cleanup()
        super().tearDownClass()

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = workspace.init(Path(tmp.name) / "ws", self.profile)

    def take(self, *files):
        ids = [media.add(self.ws, [file], "S")["captures"][0]["source_id"] for file in files]
        return {sid: sources.load_meta(self.ws, sid) for sid in ids}

    def held(self):
        return {str(p.relative_to(self.ws.root)): (p.stat().st_mtime_ns, p.stat().st_size) for p in self.ws.root.rglob("*") if p.is_file()}

    def test_stills_are_taken_where_the_clip_is_in_focus(self):
        (sid, meta), = self.take(self.focus).items()
        found = clip_stills.scan(self.ws, sid, meta)
        self.assertEqual(found["frames"], 90)
        self.assertAlmostEqual(found["duration_ms"], 3000, delta=40)
        self.assertEqual(len(found["tracks"]), 1)
        moments = [s["at_ms"] for s in found["tracks"][0]["stills"]]
        self.assertTrue(moments and all(1000 <= at <= 2034 for at in moments), moments)

    def test_a_cut_and_a_pan_part_the_tracks(self):
        metas = self.take(self.cut, self.pan)
        cut, pan = (clip_stills.scan(self.ws, sid, meta)["tracks"] for sid, meta in metas.items())
        self.assertEqual([(t["from_ms"], t["to_ms"]) for t in cut], [(0, 1467), (1500, 2967)])
        self.assertGreaterEqual(len(pan), 2)
        self.assertLess(pan[0]["stills"][0]["at_ms"], 1000)
        self.assertGreater(pan[-1]["stills"][0]["at_ms"], 2400)

    def test_a_scan_says_how_the_picture_moved(self):
        found = visual.scan(self.pan)
        moved = sum(row[11] for row in found["frames"] if len(row) > 11)
        self.assertAlmostEqual(moved, -1920 / 1280, delta=0.03)
        self.assertEqual((found["width"], found["height"], found["upright"]), (1280, 720, 0))

    def test_a_still_is_the_clips_own_upright_frame(self):
        plain, turned = self.take(self.focus, self.turned).items()
        for (sid, meta), size in ((plain, (1280, 720)), (turned, (720, 1280))):
            found = clip_stills.scan(self.ws, sid, meta)
            at = found["tracks"][0]["stills"][0]["at_ms"]
            picture = clip_stills.image(self.ws, sid, meta, at)
            info = visual.info(picture, "image")
            self.assertEqual((info["width"], info["height"]), size)
            frame = visual.view(media._original(self.ws, sid), at)
            self.assertLessEqual(abs(frame["time_ms"] - at), 1)

    def test_every_frames_numbers_are_kept_beside_the_scan_and_read_again_where_they_are_missing(self):
        metas = self.take(self.focus, self.turned)
        for (sid, meta), size in zip(metas.items(), ((1280, 720), (720, 1280))):
            with self.assertRaises(CollatorError):
                clip_stills.frames(self.ws, sid, meta)  # nobody has looked through it yet
            scan = clip_stills.scan(self.ws, sid, meta)
            with patch.object(visual, "scan", side_effect=AssertionError("read again")):
                found = clip_stills.frames(self.ws, sid, meta)
            self.assertEqual((len(found["rows"]), found["width"], found["height"]), (90, *size))
            sharp = [row[0] for row in found["rows"] if sum(row[4:]) / 9 > 0.5 * found["best"]]
            self.assertTrue(sharp and all(1000 <= at <= 2034 for at in sharp), sharp)
            for damage in (lambda f: f.unlink(), lambda f: f.write_bytes(b"no numbers"),
                           lambda f: f.write_bytes(zlib.compress(b'{"width":720,"height":720,"best":1,"rows":[null]}'))):
                damage(clip_stills._frames_file(self.ws, meta))
                self.assertEqual(clip_stills.frames(self.ws, sid, meta), found)
            self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {sid: scan})

    def test_a_scan_needs_its_duration_and_frame_count_even_when_the_tracks_can_be_read(self):
        (sid, meta), = self.take(self.focus).items()
        scan = clip_stills.scan(self.ws, sid, meta)
        path = clip_stills._folder(self.ws) / (clip_stills._name(meta) + ".json")
        for key in ("duration_ms", "frames"):
            with self.subTest(key=key):
                path.write_text(json.dumps({k: v for k, v in scan.items() if k != key}))
                self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {})
                self.assertEqual(clip_stills.scan(self.ws, sid, meta), scan)
        empty = {"duration_ms": 0, "frames": 1, "tracks": []}
        path.write_text(json.dumps(empty))
        self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {sid: empty})

    def test_a_pass_reads_the_clip_again_if_the_saved_times_run_backwards(self):
        (sid, meta), = self.take(self.focus).items()
        clip_stills.scan(self.ws, sid, meta)
        one = {"source": sid, "from_ms": 500, "to_ms": 1500}
        expected = photo_frames.moments(self.ws, one)
        self.assertTrue(expected and all(500 <= ms <= 1500 for ms in expected))
        found = clip_stills.frames(self.ws, sid, meta)
        found["rows"] = [found["rows"][60], found["rows"][30]]
        path = clip_stills._frames_file(self.ws, meta)
        path.write_bytes(zlib.compress(json.dumps(found).encode()))
        self.assertEqual(photo_frames.moments(self.ws, one), expected)
        with patch.object(visual, "scan", side_effect=AssertionError("read again")):
            self.assertEqual(photo_frames.moments(self.ws, one), expected)

    def test_a_fresh_read_with_reversed_times_is_refused_before_it_is_kept(self):
        (sid, meta), = self.take(self.focus).items()
        raw = {"frames": [row(2000), row(1000)], "width": 640, "height": 480, "duration_ms": 3000}
        with patch.object(visual, "scan", return_value=raw), self.assertRaisesRegex(CollatorError, "order"):
            clip_stills.scan(self.ws, sid, meta)
        self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {})
        self.assertFalse(clip_stills._frames_file(self.ws, meta).exists())

    def test_a_clip_that_gives_no_frames_when_it_is_read_again_is_refused(self):
        (sid, meta), = self.take(self.focus).items()
        clip_stills.scan(self.ws, sid, meta)
        clip_stills._frames_file(self.ws, meta).unlink()
        with patch.object(visual, "scan", return_value={"frames": [], "width": 640, "height": 480, "duration_ms": 0}):
            with self.assertRaisesRegex(CollatorError, "no frames"):
                clip_stills.frames(self.ws, sid, meta)
        self.assertFalse(clip_stills._frames_file(self.ws, meta).exists())

    def test_the_ninths_of_a_turned_clip_are_those_of_its_upright_picture(self):
        (sid, meta), = self.take(self.focus).items()
        for upright, first in ((0, 0), (90, 6), (180, 8), (270, 2)):
            tiles = [100.0 * (n + 1) for n in range(9)]
            raw = {"width": 1280, "height": 720, "upright": upright, "frames": [[0, 100.0, *tiles]]}
            self.assertEqual(clip_stills._keep_frames(self.ws, meta, raw)["rows"][0][4], round(tiles[first] ** .5, 1), upright)

    def test_many_stills_are_read_together_and_kept(self):
        (sid, meta), = self.take(self.focus).items()
        with patch.object(visual, "frames", wraps=visual.frames) as run:
            first = clip_stills.images(self.ws, sid, meta, [0, 500, 1500])
            self.assertEqual(sorted(first), [0, 500, 1500])
            self.assertEqual(clip_stills.images(self.ws, sid, meta, [500, 1500]), {at: first[at] for at in (500, 1500)})
            self.assertEqual(run.call_count, 1)
        self.assertEqual(len({p.read_bytes() for p in first.values()}), 3)
        with self.assertRaises(CollatorError):
            clip_stills.image(self.ws, sid, meta, 99000)
        self.assertEqual([p for p in first[0].parent.iterdir() if p.name.endswith(".part")], [])

    def test_catching_up_writes_nothing_in_the_workspace_and_goes_on_where_it_stopped(self):
        metas = self.take(self.focus, self.cut, self.pan)
        before, told = self.held(), []
        calls, whole = [], visual.scan

        def failing(path, duration_ms=None):
            calls.append(path)
            if len(calls) == 2:
                raise CollatorError("The clip broke off.")
            return whole(path, duration_ms)

        with patch.object(visual, "scan", failing):
            got = clip_stills.catch_up(self.ws, metas, progress=lambda done, of: told.append((done, of)), workers=1)
        self.assertEqual((got["made"], got["on_file"], got["closed"], [e["reason"] for e in got["errors"]]), (2, 0, 0, ["The clip broke off."]))
        self.assertEqual(told, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(len(clip_stills.on_file(self.ws, metas)), 2)
        with patch.object(visual, "scan", wraps=whole) as run:
            got = clip_stills.catch_up(self.ws, metas)
            self.assertEqual((got["made"], got["errors"], got["on_file"], run.call_count), (1, [], 2, 1))
            self.assertEqual(clip_stills.catch_up(self.ws, metas)["made"], 0)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(self.held(), before)

    def test_a_closed_clip_is_not_read(self):
        with patch.object(self.ws.profile, "keeps_out", lambda fences, boundary: "shut" in fences and boundary == "local"):
            (sid, meta), = self.take(self.focus).items()
            meta = {**meta, "fences": ["shut"]}
            with patch.object(visual, "scan", side_effect=AssertionError("read")), patch.object(visual, "frames", side_effect=AssertionError("read")):
                got = clip_stills.catch_up(self.ws, {sid: meta})
                self.assertEqual((got["made"], got["closed"]), (0, 1))
                for ask in (lambda: clip_stills.scan(self.ws, sid, meta), lambda: clip_stills.image(self.ws, sid, meta, 0)):
                    with self.assertRaises(CollatorError):
                        ask()
            open_meta = {**meta, "fences": []}
            clip_stills.scan(self.ws, sid, open_meta)
            self.assertEqual(clip_stills.on_file(self.ws, {sid: meta}), {}, "a scan made before the fence is not shown either")


if __name__ == "__main__":
    unittest.main()
