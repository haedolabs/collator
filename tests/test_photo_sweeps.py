"""Two days' passes over one place side by side: what a video of them holds, and how the page asks for it, plays it, and
saves it. The clips are invented, and so is where the place lies in each of their frames."""
import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_page_lapse
import test_page_sites
from collator import CollatorError, media, page_frames, page_sites, photo_fits, photo_frames, photo_sites, photo_sweeps, sources, workspace
from extractors import sweep
from test_sweep import H, W, RED, clip, pictures

ASPECT, SITE = W / H, "site-000000000000"
LENGTH = 60  # frames of each clip


def at(k, back):
    """Where the red mark's corner is in frame k of a clip."""
    return 100 - k if back else 20 + k, 40


class Frames:
    """Passes as the engine gives them. The place is the mark, and each clip carries it across the picture: `back` names
    the clips that carry it the other way, `alone` those that travel like no other."""

    def __init__(self, passes, back=(), alone=()):
        self.passes, self.back, self.alone, self.waits, self.asked, self.lefts, self.short = passes, set(back), set(alone), 0, [], {}, {}

    def pass_of(self, ws, sid):
        state = media._state(ws, sid)[sid]["capture"]
        rows = []
        for k in range(0, LENGTH, 3):
            x, y = at(k, sid in self.back)
            # The view's units are heights of its picture, and the anchor's are the same: the mark's middle lies at (.5, .5).
            rows.append([1000 * k // 30, 1.0, 0.0, .5 - (x + 8) / H, .5 - (y + 8) / H, .9, "still" if not k else "frames", .5, self.lefts.get(sid, lambda k: 1.0)(k)])
        return {"id": f"{sid}#frame:0", "source": sid, "day": state["captured_at"][:10], "when": state["captured_at"], "from_ms": 0, "to_ms": rows[-1][0], "stills": [f"{sid}#frame:0"],
                "frames": rows, "aspects": [ASPECT, 1.0], "worth": .5, "travel": 1.0}

    def of(self, ws, site):
        by = {}
        held = {view["source"] for view in site["views"]}
        for sid in self.passes:
            if sid in held:
                one = self.pass_of(ws, sid)
                by.setdefault(one["day"], []).append(one)
        waits = min(self.waits, sum(map(len, by.values())))
        return {"ready": not waits, "waits": waits, "days": [] if waits else [{"day": day, "passes": by[day]} for day in sorted(by)]} if by else None

    def place(self, one, at_ms):
        rows = one["frames"]
        if not rows[0][0] <= at_ms <= rows[-1][0]:
            return None
        k = next(i for i, row in enumerate(rows) if row[0] >= at_ms)
        was, now = rows[max(0, k - 1)], rows[k]
        part = 0 if was is now else (at_ms - was[0]) / (now[0] - was[0])
        return photo_fits._shaped(complex(1), complex(*(was[i] + part * (now[i] - was[i]) for i in (3, 4))), False, sure=.9, points=0, by_chance=0.0, basis="frames", aspects=one["aspects"])

    def moments(self, ws, one):
        return [1000 * k / 30 for k in range(LENGTH) if 1000 * k / 30 <= one["to_ms"]]

    def together(self, ws, site, day, other):
        by = {row["day"]: row["passes"] for row in self.of(ws, site)["days"]}
        found = []
        for a in by.get(day, ()):
            for b in by.get(other, ()):
                alone, turned = {a["source"], b["source"]} & self.alone, (a["source"] in self.back) != (b["source"] in self.back)
                moments = [] if alone else [[ms, 1900 - ms if turned else ms] for ms in range(100, 1801, 100)][:self.short.get(frozenset((a["source"], b["source"])))]
                found.append({"first": a["id"], "second": b["id"], "way": 0 if alone else -1 if turned else 1, "moments": moments, "worth": .1 if alone else .9})
        return sorted(found, key=lambda row: -row["worth"])

    def best(self, ws, site, day, most=5):
        rows = [(one, one["frames"][k]) for held in (self.of(ws, site) or {"days": []})["days"] if held["day"] == day for one in held["passes"] for k in (5, 1)]
        photo = next((view["view"] for view in site["views"] if view["day"] == day and view["kind"] != "still"), None)
        return [{"view": f"{one['source']}#frame:{row[0]}", "source": one["source"], "at_ms": row[0], "kind": "still", "day": day, "when": one["when"], "fit": self.place(one, row[0]),
                 "covers": 1.0, "sharp": .9, "sure": .9, "straight": .8, "pixels": 60, "worth": .5, "fine": .01,
                 "own": k == 0, "plainer": False, "after": photo} for k, (one, row) in enumerate(rows)][:most]

    def mark(self, ws, site):
        return json.dumps([view["view"] for view in site["views"]])

    def in_background(self, ws, sites, first=False):
        self.asked.append(([site["id"] for site in sites], first))
        return {"running": bool(self.waits), "done": 0, "of": self.waits}

    def patch(self, case):
        for name in ("of", "place", "moments", "together", "best", "mark", "in_background"):
            patched = mock.patch.object(photo_frames, name, getattr(self, name))
            patched.start()
            case.addCleanup(patched.stop)
        return self


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg") and shutil.which("swiftc"), "needs macOS with the Swift compiler, and ffmpeg")
class SweepsTests(unittest.TestCase):
    serve = test_page_lapse.LapseTests.serve

    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.films = [clip(Path(cls.shop.name) / f"c{n}.mp4", LENGTH + n, marked=lambda k, back=n == 1: at(min(k, LENGTH - 1), back)) for n in range(4)]

    @classmethod
    def tearDownClass(cls):
        cls.shop.cleanup()

    def setUp(self):
        test_page_sites.SitesTests.setUp(self)
        for patched in (mock.patch.object(photo_sites, "in_background", return_value={"running": False}), mock.patch.object(photo_sites, "progress", return_value={"running": False})):
            patched.start()
            self.addCleanup(patched.stop)
        self.clips = [self.film(n, day) for n, day in enumerate(("2026-05-01", "2026-05-04", "2026-05-09"))]
        self.engine.groups[0] = [self.views[0], *(sid + "#frame:0" for sid in self.clips)]
        self.engine.windows[self.views[0]] = [.25, .25, .5, .5]  # the mark stands in its middle
        self.frames = Frames(self.clips, back=self.clips[1:2]).patch(self)
        self.addCleanup(self.rest)

    add = test_page_sites.SitesTests.add

    def film(self, n, day, **more):
        return media.add(self.ws, [self.films[n]], "S01", captured_at=day + "T10:00:00", text="skip", **more)["captures"][0]["source_id"]

    def rest(self):
        until = time.time() + 30
        while photo_sweeps._run_of(self.ws)["thread"] and time.time() < until:
            time.sleep(.05)

    def site(self):
        return page_sites._index(self.ws, False)["sites"][0]

    def test_the_second_pass_is_timed_to_the_first_and_plays_backward_where_it_ran_the_other_way(self):
        got = photo_sweeps.made(self.ws, self.site(), "2026-05-01", "2026-05-04")
        self.assertEqual((got["timed"], got["alike"], got["rate"], [side["way"] for side in got["sides"]]), (True, True, 30, [1, -1]))
        self.assertAlmostEqual(got["seconds"], 1.733, 2)
        for first, second in zip(*got["moments"]):
            self.assertLessEqual(abs(first + second - 1900), 34, "both show the same spot, within a frame")
        self.assertEqual([round(ms * 30 / 1000) for ms in got["moments"][0]], list(range(3, 3 + len(got["moments"][0]))), "no frame of the first is passed over or shown twice")
        across, shown = got["across"], pictures(got["path"], 2 * got["across"] + sweep.GAP, got["across"])
        for k in (0, 20, len(shown) - 1):  # the mark stands in the middle of both sides, whatever the clips did
            for i in (0, 1):
                p = 3 * (across // 2 * (2 * across + sweep.GAP) + i * (across + sweep.GAP) + across // 2)
                self.assertTrue(all(abs(a - b) < 14 for a, b in zip(shown[k][p:p + 3], RED)), (k, i))

    def test_as_filmed_holds_the_same_moments_and_lets_the_place_move(self):
        steady, filmed = (photo_sweeps.made(self.ws, self.site(), "2026-05-01", "2026-05-04", how=how) for how in (photo_sweeps.STEADIED, photo_sweeps.FILMED))
        self.assertEqual(steady["moments"], filmed["moments"])
        self.assertNotEqual(steady["mark"], filmed["mark"])
        planned = photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-04", how=photo_sweeps.FILMED)
        self.assertEqual(photo_sweeps._corners(self.site(), planned["sides"][0], photo_sweeps.FILMED, 0)[1:], photo_sweeps._corners(self.site(), planned["sides"][0], photo_sweeps.FILMED, 900)[1:])
        with self.assertRaisesRegex(CollatorError, "steadied or as filmed"):
            photo_sweeps.plan(self.ws, self.site(), how="bent")

    def test_passes_that_travel_apart_each_play_whole(self):
        self.frames.alone = {self.clips[2]}
        got = photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-09")
        self.assertEqual((got["timed"], got["alike"], [side["way"] for side in got["sides"]]), (False, False, [1, 1]))
        self.assertEqual(photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-04", apart=True)["alike"], True, "a person may ask for it where they travel alike")
        self.frames.lefts[self.clips[2]] = lambda k: 1.0 if 15 <= k <= 30 else .1
        got = photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-09")
        short = got["sides"][1]
        self.assertEqual((short["from_ms"], short["to_ms"]), (500, 1000), "from where the place comes into the picture to where it leaves it")
        self.assertEqual([row["at"] for row in short["clock"] if row["till"] > row["at"]], [500] * 4, "the shorter one begins again")
        self.assertAlmostEqual(short["clock"][-1]["to"], got["seconds"] * 1000, 3)
        self.frames.lefts[self.clips[2]] = lambda k: .1
        self.assertEqual(photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-09")["sides"][1]["from_ms"], 0, "a clip that shows little of it all the while is still played")

    def test_with_no_day_named_the_two_farthest_apart_that_travel_alike_are_shown(self):
        days = lambda *said: tuple(photo_sweeps.plan(self.ws, self.site(), *said)[key] for key in ("first", "second"))  # noqa: E731
        self.assertEqual(days(), ("2026-05-01", "2026-05-09"))
        self.frames.alone = {self.clips[2]}
        self.assertEqual(days(), ("2026-05-01", "2026-05-04"))
        self.assertEqual(days("2026-05-09"), ("2026-05-09", "2026-05-01"), "a day that is named stands on its side")
        self.assertEqual(days(None, "2026-05-01"), ("2026-05-04", "2026-05-01"))
        self.assertEqual(days("2026-05-04", "2026-05-01"), ("2026-05-04", "2026-05-01"))
        self.assertEqual(days("2026-05-04", "2026-05-04"), ("2026-05-04", "2026-05-01"))
        self.assertEqual(days("2020-01-01", "2020-01-02"), ("2026-05-01", "2026-05-04"), "days that are there no more give way")
        self.frames.alone = set(self.clips)
        self.assertEqual(days(), ("2026-05-01", "2026-05-09"))

    def test_a_short_way_together_gives_way_to_days_closer_to_each_other(self):
        shows = lambda *said: (lambda got: (got["first"], got["second"], got["pair"]))(photo_sweeps.plan(self.ws, self.site(), *said))  # noqa: E731
        a, b, c = self.clips
        with mock.patch.object(photo_sweeps, "ENOUGH", 1500):
            self.assertEqual(shows()[:2], ("2026-05-01", "2026-05-09"))
            self.frames.short = {frozenset((a, c)): 5}
            self.assertEqual(shows()[:2], ("2026-05-04", "2026-05-09"), "five days apart before three")
            self.frames.short = {frozenset((a, c)): 5, frozenset((b, c)): 9, frozenset((a, b)): 7}
            self.assertEqual(shows()[:2], ("2026-05-04", "2026-05-09"), "where none is long enough, the longest")
            self.assertEqual(shows("2026-05-01")[:2], ("2026-05-01", "2026-05-04"))
            self.assertEqual(shows("2026-05-01", "2026-05-09")[:2], ("2026-05-01", "2026-05-09"), "days that are named are shown")
            self.assertEqual(photo_sweeps.plan(self.ws, self.site())["pairs"][0]["seconds"], .8)
        near = [{"way": 1, "moments": [[100, 0], [100 + ms, ms]]} for ms in (3966, 3940)]
        self.assertEqual([(photo_sweeps._together(pair) >= photo_sweeps.ENOUGH, photo_sweeps._together(pair) / 1000) for pair in near], [(True, 4.0), (False, 3.9)], "what is said is what it is chosen by")
        pairs = [{"way": way, "moments": [[0, 0], [ms, ms]]} for way, ms in ((1, 3000), (0, 9000), (-1, 4000), (1, 8000))]
        self.assertEqual([photo_sweeps._first(some) for some in (pairs, pairs[:2], pairs[1:2], [])], [pairs[2], pairs[0], pairs[1], None], "the best that is long enough, else the longest")

    def test_one_day_plays_by_itself(self):
        self.frames.passes = self.clips[:1]
        got = photo_sweeps.made(self.ws, self.site())
        self.assertEqual((got["first"], got["second"], got["pairs"], len(got["sides"]), got["timed"]), ("2026-05-01", None, [], 1, False))
        self.assertTrue(pictures(got["path"], got["across"], got["across"]))
        self.frames.passes = []
        with self.assertRaisesRegex(CollatorError, "No clip passes over this place"):
            photo_sweeps.plan(self.ws, self.site())
        self.assertIsNone(page_sites.one(self.ws, SITE)["sweeps"])

    def test_a_name_says_all_that_is_shown(self):
        mark = lambda *said, **more: photo_sweeps.plan(self.ws, self.site(), *said, **more)["mark"]  # noqa: E731
        marks = [mark("2026-05-01", "2026-05-04"), mark("2026-05-04", "2026-05-01"), mark("2026-05-01", "2026-05-09"), mark("2026-05-01", "2026-05-04", apart=True), mark("2026-05-01", "2026-05-04", how="filmed")]
        self.assertEqual(len(set(marks)), 5)
        self.assertEqual(mark("2026-05-01", "2026-05-04"), marks[0])
        self.engine.windows[self.views[0]] = [.3, .3, .25, .5]
        page_sites.listing(self.ws)
        self.assertNotEqual(mark("2026-05-01", "2026-05-04"), marks[0], "another part of the place")

    def test_a_side_has_the_clips_own_pixels_across_the_place(self):
        got = photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-04")
        self.assertEqual([side["pixels"] for side in got["sides"]], [round(photo_fits.squared(self.site()["window"]["close"], 1.0)[2] * H)] * 2)
        self.assertEqual(got["across"], photo_sweeps.SIDES[0])
        with mock.patch.object(photo_sweeps, "_high", return_value=2000):
            got = photo_sweeps.plan(self.ws, self.site(), "2026-05-01", "2026-05-04")
        self.assertEqual((got["across"], got["across"] >= got["sides"][0]["pixels"]), (min(1080, -(-got["sides"][0]["pixels"] // 16) * 16), True))

    def test_the_cache_keeps_to_its_room_and_the_one_just_made_stays(self):
        folder = photo_sweeps._folder(self.ws)
        folder.mkdir(parents=True)
        for n in range(3):
            (folder / f"{n:016x}.mp4").write_bytes(b"x" * 100)
            (folder / f"{n:016x}.json").write_text("{}")
            os.utime(folder / f"{n:016x}.mp4", (1000 + n, 1000 + n))
        with mock.patch.object(photo_sweeps, "ROOM", 150):
            photo_sweeps._make_room(folder, f"{0:016x}")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [f"{0:016x}.json", f"{0:016x}.mp4"])

    def test_one_that_cannot_be_made_says_why_and_is_tried_again_only_when_asked(self):
        site, planned = self.site(), photo_sweeps.plan(self.ws, self.site())
        with mock.patch.object(sweep, "film", side_effect=CollatorError("The clip could not be read.")) as tried:
            self.assertTrue(photo_sweeps.ask(self.ws, site, planned)["coming"])
            self.rest()
            for _ in range(3):
                self.assertEqual(photo_sweeps.ask(self.ws, site, planned), {"ready": False, "coming": False, "stopped": "The clip could not be read."})
            self.assertEqual(tried.call_count, 1)
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned, again=True)["coming"])
        self.rest()
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned)["ready"])
        self.assertEqual([p.name for p in photo_sweeps._folder(self.ws).iterdir() if p.suffix not in (".mp4", ".json")], [])

    def test_a_kept_video_that_is_not_what_was_written_is_made_anew(self):
        site, planned = self.site(), photo_sweeps.plan(self.ws, self.site())
        path = Path(photo_sweeps.made(self.ws, site)["path"])
        whole = path.stat().st_size
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned)["ready"])
        path.write_bytes(b"damaged")
        self.assertIsNone(photo_sweeps.kept(self.ws, planned["mark"]))
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned)["coming"], "its size says so by itself")
        self.rest()
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned)["ready"])
        path.write_bytes(b"x" * whole)
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned, again=True)["coming"], "and where it is asked for again, all it holds")
        self.rest()
        self.assertTrue(photo_sweeps.ask(self.ws, site, planned, again=True)["ready"])
        self.assertNotIn(b"x" * 1000, path.read_bytes())

    def test_what_a_stopped_making_left_goes_once_it_is_old(self):
        folder = photo_sweeps._folder(self.ws)
        (folder / "making-old").mkdir(parents=True)
        (folder / "making-old" / "video.mp4").write_bytes(b"part")
        (folder / "making-new").mkdir()
        for name in ("1.told", "1.json", "2.told", "3.json", "3.mp4"):
            (folder / name).write_text("{}")
        for name in ("making-old", "1.told", "1.json", "3.json", "3.mp4"):
            os.utime(folder / name, (1000, 1000))
        photo_sweeps._make_room(folder, "3")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["2.told", "3.json", "3.mp4", "making-new"])

    def test_the_one_asked_for_last_is_made_before_those_that_wait(self):
        order, go, site = [], threading.Event(), self.site()
        plans = [photo_sweeps.plan(self.ws, site, how=how, apart=apart) for how in ("steadied", "filmed") for apart in (False, True)]
        with mock.patch.object(photo_sweeps, "make", side_effect=lambda ws, site, planned, told=None: (order.append(planned["mark"]), go.wait(20))):
            for planned, first in zip(plans, (True, False, True, True)):
                photo_sweeps.ask(self.ws, site, planned, first=first)
                until = time.time() + 20
                while not order and time.time() < until:
                    time.sleep(.01)
            go.set()
            self.rest()
        self.assertEqual(order, [plans[n]["mark"] for n in (0, 3, 2, 1)])

    def test_the_page_makes_a_video_when_it_is_asked_for_and_serves_it_in_ranges(self):
        ask = self.serve()
        self.assertEqual(json.loads(ask(f"/api/sites/site?id={SITE}")[1])["sweeps"], {"days": 3, "waits": 0})
        self.assertEqual(ask(f"/api/sites/sweep?site={SITE}", key="nope")[0], 403)
        self.assertFalse(photo_sweeps._folder(self.ws).exists(), "opening a site makes none")
        got = json.loads(ask(f"/api/sites/sweep?site={SITE}&how=steadied")[1])
        self.assertEqual((got["ready"], got["coming"], got["id"], got["number"], got["first"], got["second"]), (False, True, SITE, 1, "2026-05-01", "2026-05-09"))
        self.rest()
        got = json.loads(ask(f"/api/sites/sweep?site={SITE}&how=steadied")[1])
        self.assertEqual((got["ready"], got["rate"], got["count"]), (True, 30, 52))
        self.rest()
        self.assertTrue(json.loads(ask(f"/api/sites/sweep?site={SITE}&how=filmed")[1])["ready"], "the other way of drawing it is made after it")
        path = f"/views/{SITE}-sweep-{got['mark']}.mp4?t=TOKEN"
        status, data, headers = ask(path)
        self.assertEqual((status, headers["Content-Type"], data), (200, "video/mp4", (photo_sweeps._folder(self.ws) / f"{got['mark']}.mp4").read_bytes()))
        status, part, headers = ask(path, Range="bytes=4-7")
        self.assertEqual((status, part), (206, data[4:8]))
        self.assertEqual(ask(path, key="nope")[0], 403)
        for wrong in (path.replace(got["mark"], "0" * 16), path.replace(SITE, "site-000000000001"), path.replace(SITE, "site-0000000000ff"), path.replace(got["mark"], got["mark"][:-1])):
            self.assertEqual(ask(wrong)[0], 404, wrong)
        for wrong in ("how=bent", "day=yesterday"):
            self.assertEqual(ask(f"/api/sites/sweep?site={SITE}&{wrong}")[0], 400)

    def test_passes_that_wait_are_lined_up_when_the_page_asks(self):
        self.frames.waits = 9
        got = page_frames.one(self.ws, {"site": SITE})
        self.assertEqual((got["mark"], got["lining"], got["waits"], got["days"], self.frames.asked), (None, True, 3, [], [([SITE], True)]))
        self.assertEqual(page_sites.one(self.ws, SITE)["sweeps"], {"days": 0, "waits": 3})
        with mock.patch.object(photo_sites, "progress", return_value={"running": True}):
            self.assertTrue(page_frames.one(self.ws, {"site": SITE})["lining"])
            self.assertEqual(len(self.frames.asked), 1, "where its pictures lie may still change")

    def test_a_days_best_frames_are_shown_beside_its_pictures(self):
        ask = self.serve()
        got = json.loads(ask(f"/api/sites/stills?site={SITE}&day=2026-05-04")[1])
        self.assertEqual((got["day"], got["photo"], [(row["view"], row["pixels"], row["own"]) for row in got["stills"]]),
                         ("2026-05-04", None, [(f"{self.clips[1]}#frame:500", 60, True), (f"{self.clips[1]}#frame:100", 60, False)]))
        page_frames._BEST.clear()
        photo = f"{self.ids[0]}#image"
        with mock.patch.object(photo_frames, "best", lambda *said, best=photo_frames.best: [{**row, "after": photo} for row in best(*said)]):
            self.assertEqual(json.loads(ask(f"/api/sites/stills?site={SITE}&day=2026-05-04")[1])["photo"], photo, "the photo of the day stands before its frames")
        page_frames._BEST.clear()
        self.assertEqual(json.loads(ask(f"/api/sites/stills?site={SITE}&day=2026-05-05")[1])["stills"], [])
        self.assertEqual(ask(f"/api/sites/stills?site={SITE}&day=soon")[0], 400)
        first, second = (f"{self.clips[1]}#frame:{ms}" for ms in (500, 100))
        for shows, has, wanted in ((None, None, [first, second]), (second, None, [second, first]), (first, None, [first, second]), (photo, photo, [photo, first, second]), (None, photo, [photo, first, second]),
                                   (second, photo, [second, photo, first]), ("src-00000000000f#frame:0", None, [first, second])):
            page_frames._BEST.clear()
            pictures = [{"day": "2026-05-01", "view": f"{self.clips[0]}#frame:0"}, *([{"day": "2026-05-04", "view": shows}] if shows else [])]
            with mock.patch.object(photo_frames, "best", lambda *said, best=photo_frames.best, has=has: [{**row, "after": has} for row in best(*said)]), \
                    mock.patch.object(page_frames.photo_lapse, "of", return_value={"ready": True, "pictures": pictures}):
                got = json.loads(ask(f"/api/sites/stills?site={SITE}&day=2026-05-04")[1])
            self.assertEqual((got["order"], got["shown"]), (wanted, shows if shows in wanted else None), "what the time-lapse shows of the day, its photo, then the frames, each once")
        page_frames._BEST.clear()
        path = f"/views/{SITE}-close-{self.clips[1]}-500?t=TOKEN&side=240"
        status, data, headers = ask(path)
        self.assertEqual((status, headers["Content-Type"], data[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertEqual(ask(path, key="nope")[0], 403)
        for wrong in (path.replace("-500", "-501"), path.replace(SITE, "site-000000000001"), path.replace(self.clips[1], self.ids[0])):
            self.assertEqual(ask(wrong)[0], 404, wrong)
        with mock.patch.object(photo_frames, "best", side_effect=AssertionError("they are kept for a while")):
            self.assertEqual(ask(path.replace("side=240", "side=1200"))[0], 200)

    def test_clips_that_cannot_be_read_leave_the_site_as_it_was(self):
        with mock.patch.object(photo_frames, "of", side_effect=OSError("gone")):
            self.assertIsNone(page_sites.one(self.ws, SITE)["sweeps"])

    def test_what_a_fence_holds_back_is_left_out_and_named_nowhere(self):
        held = self.film(3, "2026-05-20", fences=["private"])
        self.engine.groups[0].append(held + "#frame:0")
        self.frames.passes = [*self.clips, held]
        ask = self.serve()
        plain, whole = (json.loads(ask(f"/api/sites/sweep?site={SITE}{more}")[1]) for more in ("", "&fenced=1"))
        self.rest()
        self.assertEqual((plain["second"], whole["second"], held in json.dumps(plain)), ("2026-05-09", "2026-05-20", False))
        path = f"/views/{SITE}-sweep-{whole['mark']}.mp4?t=TOKEN"
        self.assertEqual((ask(path)[0], ask(path + "&fenced=1")[0]), (404, 200))
        plain, whole = (json.loads(ask(f"/api/sites/stills?site={SITE}&day=2026-05-20{more}")[1])["stills"] for more in ("", "&fenced=1"))
        self.assertEqual((plain, [row["source"] for row in whole]), ([], [held, held]))
        path = f"/views/{SITE}-close-{held}-500?t=TOKEN&side=240"
        self.assertEqual((ask(path)[0], ask(path + "&fenced=1")[0]), (404, 200))
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaises(CollatorError) as said:
                photo_sweeps.made(self.ws, page_sites._index(self.ws, True)["sites"][0], "2026-05-01", "2026-05-20")
        self.assertNotIn(held, str(said.exception))

    @contextlib.contextmanager
    def person(self):
        kept = {key: value for key, value in os.environ.items() if key != "COLLATOR_ASSISTANT" and not key.startswith("CLAUDE")}
        with mock.patch.dict(os.environ, kept, clear=True):
            yield

    def saves(self, **more):
        got = page_frames.one(self.ws, {"site": SITE, **more})
        return page_frames.film(self.ws, {"site": SITE, "mark": got["mark"], "day": got["first"], "other": got["second"], "pair": got["pair"], "how": got["how"], "apart": False, **more})

    def test_a_person_saves_it_with_a_list_of_what_it_shows(self):
        with mock.patch.object(photo_sites, "_person"):
            made = self.saves(how="steadied", day="2026-05-01", other="2026-05-04")
        path = self.ws.root / "exports" / made["name"]
        listed = json.loads(path.with_suffix(".json").read_text())
        self.assertTrue(page_frames.FILM.fullmatch(made["name"]))
        self.assertEqual((made["open"], listed["sha256"], listed["drawn"]), ("/exports/" + made["name"], hashlib.sha256(path.read_bytes()).hexdigest(), "steadied"))
        self.assertEqual([(side["day"], side["clip"], side["played"], side["sha256"]) for side in listed["sides"]],
                         [("2026-05-01", self.clips[0], "forward", sources.load_meta(self.ws, self.clips[0])["sha256"]), ("2026-05-04", self.clips[1], "backward", sources.load_meta(self.ws, self.clips[1])["sha256"])])
        self.assertEqual({len(side["clip_ms_of_each_picture"]) for side in listed["sides"]}, {round(listed["seconds"] * listed["pictures_a_second"])})
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), sorted([path.name, path.with_suffix(".json").name]), "nothing else is left there")
        ask = self.serve()
        self.assertEqual(ask(made["open"] + "?t=TOKEN")[1], path.read_bytes())
        self.assertEqual(ask(made["open"].replace("side-by-side", "side-by-sid") + "?t=TOKEN")[0], 404)

    def test_what_changed_since_it_was_looked_at_is_not_saved(self):
        got = page_frames.one(self.ws, {"site": SITE})
        self.engine.windows[self.views[0]] = [.3, .3, .25, .5]
        page_sites.listing(self.ws)
        with mock.patch.object(photo_sites, "_person"), self.assertRaisesRegex(CollatorError, "has changed"):
            page_frames.film(self.ws, {"site": SITE, "mark": got["mark"], "how": "steadied"})
        with self.assertRaisesRegex(CollatorError, "Choose the video"):
            page_frames.film(self.ws, {"site": SITE, "mark": "x"})

    def test_an_assistant_saves_none_and_a_clip_closed_to_exports_is_counted(self):
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaisesRegex(CollatorError, "^A person saves a video of clips"):
            self.saves()
        workspace.set_fence_policy(self.ws.root, "closed", ["export"])
        self.ws = workspace.open_workspace(self.ws.root)
        sources.set_fences(self.ws, self.clips[2], add=["closed"], why="kept here")
        with mock.patch.object(photo_sites, "_person"), self.assertRaises(CollatorError) as said:
            self.saves(day="2026-05-01", other="2026-05-09", fenced=True)
        self.assertRegex(str(said.exception), r"fenced from exports: 1\.$")
        self.assertFalse((self.ws.root / "exports").exists() and any((self.ws.root / "exports").iterdir()))


if __name__ == "__main__":
    unittest.main()
