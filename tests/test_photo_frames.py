"""The frames of invented clips lined up through their stills, and two days' passes over one place side by side."""
import contextlib
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from collator import CollatorError, clip_stills, media, photo_auto, photo_fits, photo_frames, photo_lapse, photo_regions, photo_sites, photo_sweeps, sources, workspace
from extractors import visual
from _helpers import TempCache
from test_clip_stills import FILMED, ffmpeg
from test_photo_sites import panel, under

ASPECT = 16 / 9


def move(x, y=0.0, a=1 + 0j):
    return a, complex(x, y)


def path(n, drift=0.0):
    """Where frame n of an invented pass lies on its still, frame 0: it travels a twentieth of a height a frame."""
    return move(0.05 * n + drift * n)


def beside(count, drift=0.0, back=(1, 2, 5), sure=0.95):
    return {(n, n - k): (move(0.05 * k + drift * k), sure) for n in range(count) for k in back if n >= k}


class WalkTests(unittest.TestCase):
    def off(self, placed, n):
        return photo_frames._off(placed[n][0], path(n), ASPECT)

    def test_a_frame_the_still_does_not_bear_out_is_led_there_by_the_frames_beside_it(self):
        placed = photo_frames.walk(20, 0, {n: (path(n), 0.9) for n in range(1, 6)}, beside(20), ASPECT)
        self.assertEqual(sorted(placed), list(range(20)))
        self.assertTrue(all(self.off(placed, n) < 1e-9 for n in placed))
        self.assertEqual([placed[n][2] for n in (0, 5, 6, 19)], ["still", "still", "frames", "frames"])
        self.assertLess(placed[19][1], placed[7][1], "the longer the way, the less sure")

    def test_many_frames_that_agree_make_no_place_surer(self):
        few, many = (photo_frames.walk(12, 0, {}, beside(12, back=back), ASPECT) for back in ((1,), (1, 2, 3, 4, 5)))
        self.assertLessEqual(few[1][1], 0.95)
        self.assertLessEqual(max(many[n][1] for n in range(1, 12)), 0.95)

    def test_both_ways_from_the_still(self):
        shifted = {(late, early): fit for (late, early), fit in beside(21).items()}
        placed = photo_frames.walk(21, 10, {}, shifted, ASPECT)
        for n in range(21):
            self.assertLess(photo_frames._off(placed[n][0], path(n - 10), ASPECT), 1e-9)

    def test_what_a_run_drifted_is_taken_back_where_the_still_bears_a_frame_out_again(self):
        fits, near = {30: (path(30), 0.9)}, beside(31, drift=0.002)
        placed = photo_frames.walk(31, 0, fits, near, ASPECT)
        self.assertLess(max(self.off(placed, n) for n in placed), 0.004)
        with mock.patch.object(photo_frames, "_between", lambda one, two, part: one):
            self.assertGreater(max(self.off(photo_frames.walk(31, 0, fits, near, ASPECT), n) for n in range(30)), 0.05)

    def test_a_fit_to_the_still_that_every_way_there_speaks_against_is_passed_over(self):
        fits = {n: (path(n), 0.9) for n in range(1, 12)}
        fits[7] = (move(0.05 * 7 + 0.4), 0.99)
        placed = photo_frames.walk(12, 0, fits, beside(12), ASPECT)
        self.assertEqual((placed[7][2], placed[8][2]), ("frames", "still"))
        self.assertLess(self.off(placed, 7), 1e-9)
        alone = photo_frames.walk(12, 0, fits, beside(12, back=(1,)), ASPECT)
        self.assertEqual(alone[7][2], "still", "one way alone is no evidence against a fit")

    def test_what_nothing_leads_to_has_no_place(self):
        placed = photo_frames.walk(10, 0, {}, {pair: fit for pair, fit in beside(10).items() if not (pair[0] >= 5 > pair[1])}, ASPECT)
        self.assertEqual(sorted(placed), [0, 1, 2, 3, 4])
        self.assertEqual(sorted(photo_frames.walk(1, 0, {}, {}, ASPECT)), [0])


class SettledTests(unittest.TestCase):
    """All the fits of a pass heard together."""

    def told(self, count=40, seed=3, wrong=()):
        chance = random.Random(seed)
        shaky = {n: (move(0.05 * n + chance.gauss(0, 0.01), chance.gauss(0, 0.01)), 0.9) for n in range(1, count)}
        shaky.update({n: (move(0.05 * n + 0.3), 0.9) for n in wrong})
        return shaky, beside(count)

    def shake(self, placed):
        steps = [placed[n][0][1] - placed[n - 1][0][1] - 0.05 for n in range(1, len(placed))]
        return max(abs(step) for step in steps)

    def test_the_trembling_of_the_stills_own_fits_is_gone_and_the_place_kept(self):
        fits, near = self.told()
        walked = photo_frames.walk(40, 0, fits, near, ASPECT)
        placed = photo_frames.settled(walked, 0, fits, near, ASPECT)
        self.assertGreater(self.shake(walked), 0.015)
        self.assertLess(self.shake(placed), 0.004)
        self.assertLess(max(photo_frames._off(placed[n][0], path(n), ASPECT) for n in placed), 0.015)
        self.assertEqual([(sure, by) for _, sure, by in placed.values()], [(sure, by) for _, sure, by in walked.values()], "nothing grows surer by it")

    def test_a_wrong_fit_moves_nothing(self):
        for wrong in ((20,), (39,), (12, 30)):
            fits, near = self.told(wrong=wrong)
            placed = photo_frames.settled(photo_frames.walk(40, 0, fits, near, ASPECT), 0, fits, near, ASPECT)
            self.assertLess(max(photo_frames._off(placed[n][0], path(n), ASPECT) for n in placed), 0.02, wrong)
            self.assertTrue(all(placed[n][2] == "frames" for n in wrong))

    def test_a_frame_whose_fits_speak_against_its_place_has_none(self):
        fits = {n: (path(n), 0.9) for n in range(1, 20)}
        near = {pair: fit for pair, fit in beside(20).items() if 12 not in pair}
        near[12, 11], near[13, 12] = (move(0.9), 0.95), (move(-0.8), 0.95)
        placed = photo_frames.settled(photo_frames.walk(20, 0, fits, near, ASPECT), 0, fits, near, ASPECT)
        self.assertNotIn(12, placed)
        self.assertEqual(len(placed), 19)

    def test_a_step_is_off_where_no_fit_across_it_bears_it_out(self):
        near = beside(20)
        placed = {n: (path(n), 0.9, "still") for n in range(20)}
        self.assertLess(max(photo_frames._step(placed, near, n, ASPECT) for n in range(1, 20)), 0.01)
        one_wrong = {**near, (12, 11): (move(0.9), 0.95)}
        self.assertLess(photo_frames._step(placed, one_wrong, 12, ASPECT), 0.01, "one fit that is wrong is no jump")
        moved = {n: (photo_frames._then(at, move(0.3)) if n >= 12 else at, sure, by) for n, (at, sure, by) in placed.items()}
        self.assertGreater(photo_frames._step(moved, near, 12, ASPECT), 0.25)
        self.assertLess(photo_frames._step(moved, near, 11, ASPECT), 0.01)
        self.assertIsNone(photo_frames._step(placed, {}, 5, ASPECT))

    def test_the_still_stays_where_it_is_and_the_smallest_sets_are_left_alone(self):
        fits, near = self.told()
        for still in (0, 17, 39):
            shifted = {n: (photo_frames._then(path(n), photo_frames._undone(path(still))), 0.9) for n in range(40) if n != still}
            placed = photo_frames.settled(photo_frames.walk(40, still, shifted, near, ASPECT), still, shifted, near, ASPECT)
            self.assertEqual(placed[still][0], (1 + 0j, 0j))
            self.assertLess(max(photo_frames._off(placed[n][0], path(n - still), ASPECT) for n in placed), 1e-3)
        alone = photo_frames.walk(1, 0, {}, {}, ASPECT)
        self.assertEqual(photo_frames.settled(alone, 0, {}, {}, ASPECT), alone)
        two = photo_frames.settled(photo_frames.walk(2, 0, {1: (path(1), 0.9)}, {}, ASPECT), 0, {1: (path(1), 0.9)}, {}, ASPECT)
        self.assertLess(photo_frames._off(two[1][0], path(1), ASPECT), 1e-4)


class RowTests(unittest.TestCase):
    """The frames of a clip as rows of a site, from the stills it is lined up through."""

    def found(self, still, first, last, aside=0.0):
        rows = [[at, 1.0, 0.0, round((at - still) / 2000 + aside, 6), 0.0, 0.9, 1, 0.01, None] for at in range(first, last + 1, 100)]
        return {"stills": [still], "aspect": ASPECT, "best": 9.0, "height": 720, "frames": {str(still): rows}, "views": {}, "among": {}, "tiles": {str(at): [5.0] * 9 for at, *_ in rows}}

    def rows(self, passes, laid):
        return photo_frames._rows_of(passes, {still: (move(x), 1.0) for still, x in laid.items()}, (0.0, 0.0, 1.0))

    def test_one_still_hands_over_to_the_next_without_a_jump(self):
        one, two = self.found(1000, 0, 3000), self.found(4000, 2400, 5000)
        rows = self.rows([one, two], {1000: 0.0, 4000: 1.5 + 0.06})
        self.assertNotIn(None, rows)
        steps = [b[3] - a[3] for a, b in zip(rows, rows[1:])]
        self.assertLess(max(steps) - 0.05, 0.02, "0.06 between the two is spread over where they overlap")
        self.assertEqual((rows[0][3], round(rows[-1][3], 3)), (-0.5, 2.06))

    def test_what_a_still_only_guesses_counts_for_little_beside_what_another_bears_out(self):
        def middle(guessed):
            one, two = self.found(1000, 0, 3000), self.found(4000, 2000, 5000)
            if guessed:
                for row in one["frames"]["1000"]:
                    row[6] = photo_frames.CODES["frames"]
            return next(row[3] for row in self.rows([one, two], {1000: 0.0, 4000: 1.5 + 0.06}) if row and row[0] == 2500)
        self.assertAlmostEqual(middle(False), 0.78, delta=0.006)
        self.assertGreater(middle(True), middle(False) + 0.01)

    def test_a_frame_between_two_stills_is_borne_out_by_the_stronger_of_what_they_say(self):
        said = lambda one, two: photo_frames._rows_of([{  # noqa: E731
            "aspect": 1, "best": 1, "views": {still: [["photo", 1, 0, 0, 0]] for still in ("0", "1000")}, "tiles": {"400": [1] * 9},
            "frames": {still: [[400, 1, 0, 0, 0, 0.9, photo_frames.CODES[by], None, [0] if by == "view" else None]] for still, by in (("0", one), ("1000", two))}}],
            {0: (move(0), 1), 1000: (move(0), 1)}, (0, 0, 1), {"photo": move(0)})[0][6]
        for one, two, by in (("frames", "still", "still"), ("still", "frames", "still"), ("frames", "view", "view"), ("view", "still", "still"), ("frames", "frames", "frames")):
            self.assertEqual(said(one, two), by, (one, two))

    def test_an_interpolated_place_is_not_a_fit_to_the_frame_of_another_pass(self):
        one, two = self.found(1000, 0, 1400), self.found(1850, 1050, 1950)
        for row in two["frames"]["1850"]:
            if row[0] < 1650:
                row[6] = photo_frames.CODES["frames"]
        rows = self.rows([one, two], {1000: 0.0, 1850: 0.425})
        self.assertEqual([(r[0], r[6]) for r in rows if r and 1000 <= r[0] <= 1150],
                         [(1000, "still"), (1050, "frames"), (1100, "still"), (1150, "frames")])

    def test_two_stills_that_say_different_places_part_the_pass(self):
        rows = self.rows([self.found(1000, 0, 3000), self.found(4000, 2400, 5000)], {1000: 0.0, 4000: 1.9})
        self.assertEqual(rows.count(None), 1)
        steps = [b[3] - a[3] for a, b in zip(rows, rows[1:]) if a and b]
        self.assertLess(max(steps), 0.051, "no frame lies between the two places")

    def test_a_step_that_the_fit_between_its_frames_denies_parts_the_pass(self):
        found = self.found(1000, 0, 3000)
        self.assertNotIn(None, self.rows([found], {1000: 0.0}))
        found["frames"]["1000"][20][7] = 0.12
        rows = self.rows([found], {1000: 0.0})
        self.assertEqual((rows.index(None), len(rows)), (20, 32), "the frames on both sides keep their places")
        found["frames"]["1000"][20][7] = None
        self.assertNotIn(None, self.rows([found], {1000: 0.0}), "no fit between the two says nothing")

    def test_frames_only_their_neighbors_place_are_followed_for_a_moment(self):
        row = lambda at, by: [at, 1, 0, 0, 0, 1, by, 1, 1.0]  # noqa: E731
        rows = [row(at, "still" if at in (2000, 2100) else "view" if at == 6000 else "frames") for at in range(0, 9001, 100)]
        kept = [run and [run[0][0], run[-1][0]] for run in photo_frames._runs(photo_frames._followed(rows))]
        self.assertEqual(kept, [[1000, 3100], [5000, 7000]])
        self.assertEqual(photo_frames._runs(photo_frames._followed([row(0, "frames"), row(100, "frames")])), [], "nothing bears any of them out")
        parted = photo_frames._followed([row(0, "still"), None, row(100, "frames"), row(200, "frames")])
        self.assertEqual(sum(one is not None for one in parted), 1, "a frame past the end of a pass bears nothing out on this side of it")

    def test_a_view_bears_a_frame_out_while_both_lie_as_they_did(self):
        found = self.found(1000, 0, 3000)
        for row in found["frames"]["1000"]:
            if row[0] > 1500:
                row[6], row[8] = 2, [0, 1]
        found["views"] = {"1000": [["photo", 1.0, 0.0, 0.4, 0.0], ["of another site", 1.0, 0.0, 0.2, 0.0]]}
        said = lambda others: {row[6] for row in photo_frames._rows_of([found], {1000: (move(0.1), 1.0)}, (0.0, 0.0, 1.0), others) if row[0] > 1500}  # noqa: E731
        self.assertEqual(said({"photo": move(0.5)}), {"view"})
        self.assertEqual(said({"photo": move(0.52)}), {"view"}, "the site was settled a little")
        self.assertEqual(said({"of another site": move(0.3)}), {"view"}, "one of them is enough, each site having its own")
        self.assertEqual(said({"photo": move(0.9)}), {"frames"}, "the site lays it elsewhere now")
        self.assertEqual(said({}), {"frames"}, "it left the site, or this reader is not shown it")

    def test_a_gap_and_too_little_of_the_window_end_a_stretch(self):
        row = lambda at, covers=1.0: [at, 1, 0, 0, 0, 1, "still", 1, covers]  # noqa: E731
        runs = photo_frames._runs([row(0), row(100), row(700), row(800, 0.1), row(900), None, row(1000), row(1100)])
        self.assertEqual([[one[0] for one in run] for run in runs], [[0, 100], [700], [900], [1000, 1100]])

    def test_a_pass_begins_and_ends_with_a_frame_that_a_picture_bears_out(self):
        row = lambda at, by: [at, 1, 0, 0, 0, 1, by, 1, 1.0]  # noqa: E731
        run = [row(100 * n, by) for n, by in enumerate(["frames", "view", "still", "view", "frames", "still", "still", "view", "frames", "frames"])]
        shown = lambda run, *stills: (lambda out: ([one[0] for one in out[0]], *out[1:]))(photo_frames._borne_out(run, dict.fromkeys(stills)))  # noqa: E731
        self.assertEqual(shown(run, 500), ([100, 200, 300, 400, 500, 600, 700], [500], [100, 200]), "a view past the last still row is shown, and a guess only between two that are borne out")
        self.assertEqual(shown(run[1:8], 200, 500, 5000), ([100, 200, 300, 400, 500, 600, 700], [200, 500], []))
        self.assertEqual(shown(run), ([], [], [900]), "no still of its own")
        self.assertEqual(shown(run, 800), ([], [], [900]), "nor one where nothing but neighbors places a frame")
        self.assertEqual(shown([row(0, "still"), row(100, "frames")], 0), ([], [], [100]), "one frame is no pass")
        self.assertEqual(shown([row(0, "still"), row(100, "view")], 0), ([0, 100], [0], []), "the smallest there is")

    def test_a_pass_is_followed_as_far_as_it_is_asked_for(self):
        rows = [[n * 33, 1, 1.0, int(n in (0, 40, 200))] for n in range(300)]
        self.assertEqual(photo_frames.reach(rows, 1980, 3300, 0, 99999), (0, 299 * 33), "what looks like a cut is judged by the fits across it")
        self.assertEqual(photo_frames.reach(rows, 1980, 3300, 1900, 3500), (58 * 33, 106 * 33))
        self.assertEqual(photo_frames.reach(rows, 1980, 3300, 1980, 3300), (1980, 3300))


class HeldAgainstTests(unittest.TestCase):
    """What is asked of the site's own views, of the place itself, and across what looks like a cut."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.marks = [Path(folder.name) / f"{n}.marks" for n in range(40)]
        for path in self.marks:
            path.touch()
        self.near = beside(40, drift=0.01)

    def site(self, *views):
        return {"views": [{"view": name, "site": 0, "move": path(n), "sure": 0.9, "aspect": ASPECT, "marks": self.marks[n]} for name, n in views],
                "windows": [(complex(ASPECT / 2, 0.5), 1.0)], "among": []}

    def says(self, wrong=()):
        """A helper that finds how two of these files truly lie on each other, where they share enough; and what is `wrong`."""
        def near(files, asked, **_):
            out = []
            for ask in asked:
                one, two = (int(files[n].stem) for n in ask["of"])
                a, b = photo_frames._then(path(one), photo_frames._undone(path(two)))
                found = abs(b) < 0.8
                b += wrong.get(two, 0) if wrong else 0
                spots = [[x, y] for x in (100, 500, 900) for y in (100, 500, 900)]
                out.append({"agree": 9, "log_chance": -9.0, "a": [a.real, a.imag], "b": [b.real, b.imag], "spots": spots} if found else {"agree": 0, "log_chance": 0.0, "spots": []})
            return out
        return mock.patch.object(visual, "fits_near", near)

    def placed(self, site, wrong=()):
        with self.says(wrong):
            return photo_frames._placed(40, 0, {n: (path(n), 0.9) for n in range(1, 5)}, self.near, ASPECT, self.marks, site)

    def test_a_frame_led_there_by_others_is_corrected_by_what_the_site_has_lined_up_near_it(self):
        alone, _ = self.placed(None)
        self.assertGreater(photo_frames._off(alone[39][0], path(39), ASPECT), 0.3, "small faults add up")
        placed, views = self.placed(self.site(("photo-a", 12), ("photo-b", 24), ("photo-c", 36)))
        self.assertLess(max(photo_frames._off(placed[n][0], path(n), ASPECT) for n in placed), 0.04)
        self.assertEqual({placed[n][2] for n in range(5, 40)}, {"view"})
        self.assertEqual((views[8], sorted(views[37])), ([0], [1, 2]))
        self.assertTrue(all(placed[n][1] <= 0.95 * 0.9 for n in range(5, 40)), "no surer than the view it is borne out by")

    def test_where_no_view_says_anything_the_frame_stays_a_guess(self):
        placed, views = self.placed(self.site(("photo-a", 6)))
        self.assertEqual(({placed[n][2] for n in range(5, 20)}, {placed[n][2] for n in range(24, 40)}), ({"view"}, {"frames"}))
        self.assertTrue(all(n < 24 for n in views))

    def test_what_views_say_of_a_frame_is_what_more_of_them_say(self):
        said = lambda *moves: photo_frames._agreed({(7, f"v{n}"): (None, (0.9 - 0.1 * n, move(x))) for n, x in enumerate(moves)}, ASPECT)  # noqa: E731
        self.assertEqual(said(), {})
        self.assertEqual(said(0.3), {7: (move(0.3), 0.9, ["v0"])})
        self.assertEqual(said(0.3, 0.6), {}, "one against one")
        self.assertEqual(said(0.3, 0.6, 0.61)[7][2], ["v1", "v2"])
        self.assertEqual(said(0.3, 0.6, 0.9), {})
        self.assertEqual(photo_frames._agreed({(7, "a"): (None, None)}, ASPECT), {})

    def test_views_that_contradict_each_other_bear_nothing_out(self):
        site = self.site(("photo-a", 20), ("photo-b", 21))
        placed, _ = self.placed(site, {20: 0.12, 21: -0.12})
        self.assertNotIn("view", {placed[n][2] for n in range(18, 24)})
        site = self.site(("photo-a", 20), ("photo-b", 21), ("photo-c", 22))
        placed, _ = self.placed(site, {20: 0.2})
        self.assertLess(max(photo_frames._off(placed[n][0], path(n), ASPECT) for n in range(18, 24)), 0.04, "two of three")

    def test_a_still_of_two_sites_is_held_against_the_views_of_each(self):
        site = self.site(*((f"{name}-{n}", 12 + n) for name in "abcdef" for n in (0,)), ("other", 13))
        self.assertEqual(len(photo_frames._nearest(path(12), ASPECT, site["views"])), photo_frames.VIEWS)
        site["views"][-1]["site"] = 1
        self.assertEqual([held for held in photo_frames._nearest(path(12), ASPECT, site["views"]) if held == 6], [6], "it is among the nearest of its own site")
        site["windows"].append((complex(ASPECT / 2, 0.5) + 9, 1.0))
        placed = {n: (path(n), 0.9, "still") for n in range(10)}
        jumps = lambda files, asked, **_: [{"agree": 9, "log_chance": -9.0, "a": [1.0, 0.0], "b": [0.0 if ask["centre"][0] < 5 else 0.7, 0.0], "spots": [[x, y] for x in (100, 500, 900) for y in (100, 500, 900)]} for ask in asked]  # noqa: E731
        with mock.patch.object(visual, "fits_near", jumps):
            self.assertGreater(photo_frames._at_the_place(placed, {**dict.fromkeys(placed, 0), 5: 0.5}, {}, ASPECT, self.marks, site)[5], 0.5, "a jump at the window of either is one")

    def test_a_hand_that_crosses_the_picture_is_told_from_a_place_that_jumps(self):
        placed = {n: (path(n), 0.9, "still") for n in range(10)}
        hand = {(5, 4): (move(0.6), 0.9)}
        steps = {n: photo_frames._step(placed, hand, n, ASPECT) for n in placed}
        self.assertGreater(steps[5], 0.5)
        with self.says():
            self.assertLess(photo_frames._at_the_place(placed, steps, hand, ASPECT, self.marks, self.site())[5], 0.01, "the place went on as laid")
        moved = {n: (photo_frames._then(at, move(0.3)) if n >= 5 else at, sure, by) for n, (at, sure, by) in placed.items()}
        with self.says():
            self.assertGreater(photo_frames._at_the_place(moved, steps, hand, ASPECT, self.marks, self.site())[5], 0.25)
        silent = mock.patch.object(visual, "fits_near", lambda files, asked, **_: [{"agree": 0, "log_chance": 0.0, "spots": []} for _ in asked])
        with silent:
            self.assertEqual(photo_frames._at_the_place(placed, steps, hand, ASPECT, self.marks, self.site()), {5: None})
            led = {**placed, 5: (path(5), 0.9, "frames")}
            self.assertEqual(photo_frames._at_the_place(led, steps, hand, ASPECT, self.marks, self.site()), {}, "a guess is not let off")

    def lined_up(self, pairs, says=None, site=True):
        """Twenty frames of a clip whose first is the still, the scan having taken the eleventh for the first after a cut."""
        rows = [[n * 100, 1, 1.0, int(n == 10), *[5.0] * 9] for n in range(20)]

        def passed(path, moments, stills, back, *_, keep=None):
            for n in range(len(moments) if keep else 0):
                (Path(keep) / f"{n}.marks").touch()
            fits = [{"of": [n, 0], "still": True, "fit": {"a": 0, "move": path_at(n)}} for n in range(1, 20)]
            return {"pairs": fits + [{"of": list(pair), "still": False, "fit": {"a": 0, "move": move}} for pair, (move, _) in pairs.items()], "missing": [], "sharp": [0.1] * 20, "aspect": ASPECT}

        path_at = path
        with mock.patch.object(visual, "line_pass", passed), mock.patch.object(photo_frames, "_claimed", lambda fit: (fit["move"], 0.9)), (says or self.says()):
            return photo_frames.line_up("clip", rows, 0, 1900, [0], sites={0: {**self.site(), "among": ["x"]}} if site else None)

    def test_a_pass_is_lined_up_past_what_only_looked_like_a_cut(self):
        near = beside(20)
        self.assertEqual(len(self.lined_up(near)["frames"]["0"]), 20)
        parted = {pair: fit for pair, fit in near.items() if not pair[0] >= 10 > pair[1]}
        self.assertEqual([row[0] for row in self.lined_up(parted)["frames"]["0"]], list(range(0, 1000, 100)), "the still fits the frames after it, but nothing says the camera went on")

    def test_the_steps_of_a_pass_are_looked_at_near_the_place(self):
        hand = {pair: (move(0.6), 0.95) if pair[0] >= 5 > pair[1] else fit for pair, fit in beside(20).items()}
        steps = {row[0]: row[7] for row in self.lined_up({**hand, (10, 9): (path(1), 0.95)})["frames"]["0"]}
        self.assertLess(steps[500], 0.01)
        self.assertGreater({row[0]: row[7] for row in self.lined_up({**hand, (10, 9): (path(1), 0.95)}, site=False)["frames"]["0"]}[500], 0.2)

    def test_what_looks_like_a_cut_ends_a_pass_unless_the_frames_across_it_fit(self):
        placed, near = {n: (path(n), 0.9, "still") for n in range(20)}, beside(20)
        self.assertTrue(photo_frames._goes_on(placed, near, 10, ASPECT))
        self.assertFalse(photo_frames._goes_on(placed, {pair: fit for pair, fit in near.items() if not pair[0] >= 10 > pair[1]}, 10, ASPECT))
        far = {pair: (move(0.5), 0.95) if pair[0] >= 10 > pair[1] else fit for pair, fit in near.items()}
        self.assertFalse(photo_frames._goes_on(placed, far, 10, ASPECT))
        shot = {n: (photo_frames._then(at, move(0.45)) if n >= 10 else at, sure, by) for n, (at, sure, by) in placed.items()}
        self.assertFalse(photo_frames._goes_on(shot, far, 10, ASPECT), "another shot of the same thing")


class ChosenTests(unittest.TestCase):
    def rows(self, count, change=lambda n: {}):
        return [[n * 33, change(n).get("fit", 1), 0.9, 0, *[change(n).get("focus", 5.0)] * 9] for n in range(count)]

    def test_the_sharpest_of_each_stretch_and_every_still(self):
        rows = self.rows(300, lambda n: {"focus": 9.0 if n % 4 == 1 else 5.0})
        at = photo_frames.chosen(rows, 990, 6600, {1980})
        times = [rows[n][0] for n in at]
        self.assertIn(1980, times)
        self.assertTrue(all(990 <= ms <= 6600 for ms in times))
        self.assertLess(max(b - a for a, b in zip(times, times[1:])), 3 * photo_frames.STEP_MS)
        self.assertGreater(sum(n % 4 == 1 for n in at), len(at) * 0.6)

    def test_what_is_blurred_is_left_out_and_a_long_pass_taken_more_coarsely(self):
        rows = self.rows(300, lambda n: {"fit": 0 if 100 <= n < 200 else 1})
        self.assertFalse([n for n in photo_frames.chosen(rows, 0, 9900, {0}) if 100 <= n < 200])
        self.assertTrue([n for n in photo_frames.chosen(rows, 0, 9900, {0}, sharp=4.0) if 100 <= n < 200], "one that is sharp though the camera moves is not")
        self.assertLessEqual(len(photo_frames.chosen(self.rows(9000), 0, 297000, {0})), photo_frames.LONGEST + 2)


def swept(name, point, count, pace=100, scale=1.0, sharp=lambda n: 0.8, day="2026-05-01", by=lambda n: "still"):
    """A pass whose middle is at `point(n)` on an anchor one height high."""
    rows = []
    for n in range(count):
        a, z = complex(scale), point(n)
        b = z - a * complex(ASPECT / 2, 0.5)
        rows.append([n * pace, a.real, a.imag, b.real, b.imag, 0.9, by(n), sharp(n), 1.0])
    return {"id": f"{name}#frame:0", "source": name, "day": day, "when": day + "T10:00:00", "from_ms": 0, "to_ms": (count - 1) * pace, "stills": [f"{name}#frame:0"],
            "frames": rows, "aspects": [ASPECT, 1.0], "height": 720, "worth": 0.8, "travel": 1.0}


class BestTests(unittest.TestCase):
    def test_only_a_frame_at_least_as_sure_of_the_place_can_be_called_sharper(self):
        own = {"fine": 0.1, "sharp": 0.8, "sure": 0.9, "covers": 1.0, "pixels": 500, "straight": 0.8}
        self.assertTrue(photo_frames._plainer({**own, "fine": 0.13}, own))
        self.assertFalse(photo_frames._plainer({**own, "fine": 0.2, "sure": 0.6}, own))
        flat = {**own, "fine": 0.0}
        self.assertFalse(photo_frames._plainer(flat, flat))

    def test_a_frame_that_only_its_neighbors_place_does_not_decide_which_of_two_is_best(self):
        one = swept("a", lambda n: complex(0.5, 0.5), 9, sharp=lambda n: 0.8 if n == 4 else 0.45, by=lambda n: "frames" if n % 4 else "still")
        one["fine"] = [0.35 if n == 4 else 0.25 for n in range(9)]
        for n, row in enumerate(one["frames"]):
            row[5] = 0.7 if n == 4 else 0.99
        view = {"view": "a#frame:0", "day": one["day"], "best_of_day": False, "kind": "still", "fit": {"aspects": [ASPECT, 1.0]}}
        site = {"views": [view], "window": {"close": [0.0, 0.0, 1.0, 1.0]}}
        with mock.patch.object(photo_frames, "of", return_value={"days": [{"day": one["day"], "passes": [one]}]}):
            before = photo_frames.best(None, site, one["day"])
            self.assertEqual(before[0]["at_ms"], 400)
            one["fine"][3] = 0.9
            self.assertEqual(photo_frames.best(None, site, one["day"]), before)


class TogetherTests(unittest.TestCase):
    """How two passes go together, each a list of places."""

    def pair(self, one, two, met=()):
        site = {"views": [], "window": {"close": [0.0, 0.0, 1.0, 1.0]}}
        days = [{"day": one["day"], "passes": [one]}, {"day": two["day"], "passes": [two]}]
        with mock.patch.object(photo_frames, "of", return_value={"ready": True, "waits": 0, "days": days}), \
                mock.patch.object(photo_frames, "_met", return_value={("a", "b"): list(met)}):
            pair, = photo_frames.together(None, site, one["day"], two["day"])
        return pair

    def test_a_second_pass_the_same_way_at_another_pace(self):
        one = swept("a", lambda n: complex(0.04 * n, 0.5), 40)
        two = swept("b", lambda n: complex(0.07 * n - 0.2, 0.52), 30, day="2026-05-09")
        pair = self.pair(one, two)
        self.assertEqual(pair["way"], 1)
        for at, other in pair["moments"]:
            self.assertAlmostEqual(0.04 * at / 100, 0.07 * other / 100 - 0.2, delta=0.09)
        self.assertGreater(pair["to_ms"] - pair["from_ms"], 2500)
        self.assertGreater(pair["travel"], 1.0)
        self.assertLess(pair["apart"], 0.08)

    def test_a_second_pass_that_runs_back_is_played_backward(self):
        one = swept("a", lambda n: complex(0.04 * n, 0.5), 40)
        two = swept("b", lambda n: complex(1.6 - 0.05 * n, 0.5), 34, day="2026-05-09")
        pair = self.pair(one, two)
        self.assertEqual(pair["way"], -1)
        others = [other for _, other in pair["moments"]]
        self.assertEqual(others, sorted(others, reverse=True))
        self.assertGreater(pair["other_from_ms"], pair["other_to_ms"])
        for at, other in pair["moments"]:
            self.assertAlmostEqual(0.04 * at / 100, 1.6 - 0.05 * other / 100, delta=0.08)

    def test_passes_that_cross_once_or_stand_still_or_never_meet_go_no_way_together(self):
        along, across = swept("a", lambda n: complex(0.05 * n, 1.0), 40), swept("b", lambda n: complex(1.0, 0.05 * n), 40, day="2026-05-09")
        still, still_too = swept("a", lambda n: complex(0.5, 0.5), 40), swept("b", lambda n: complex(0.52, 0.5), 40, day="2026-05-09")
        far = swept("b", lambda n: complex(0.05 * n, 5.0), 40, day="2026-05-09")
        for one, two in ((along, across), (still, still_too), (along, far), (along, still_too)):
            pair = self.pair(one, two)
            self.assertEqual((pair["way"], pair["moments"], pair["apart"]), (0, [], None))
            self.assertEqual((pair["from_ms"], pair["to_ms"], pair["other_from_ms"], pair["other_to_ms"]), (0, one["to_ms"], 0, two["to_ms"]))

    def test_two_slow_passes_crossing_once_do_not_go_together(self):
        along = swept("a", lambda n: complex(0.35 + 0.3 * n / 80, 0.5), 81)
        across = swept("b", lambda n: complex(0.5, 0.35 + 0.3 * n / 80), 81, day="2026-05-09")
        for one, two in ((along, across), (across, along)):
            self.assertEqual(photo_frames._paired(one, two, 0.2)["way"], 0)

    def test_a_long_diagonal_crossing_cannot_displace_a_short_pass_on_the_same_line(self):
        def sweep(name, count, direction, worth):
            return {**swept(name, lambda n: complex(0.5, 0.5) + 0.3 * (n - (count - 1) / 2) * direction / 80, count), "worth": worth}

        one, short = sweep("a", 81, 1, 1), sweep("b", 37, 1, 0.95)
        for direction in (0.017 + 1j, 0.26 - 0.97j, -0.17 + 0.98j, -0.017 - 1j, 1, -1):
            other = sweep("c", 81, direction, 0.55)
            choices = [photo_frames._paired(one, part, 0.2) for part in (short, other)]
            self.assertEqual(max(choices, key=photo_frames._preference)["second"], (other if direction in (1, -1) else short)["id"])

    def test_a_change_in_which_pass_is_checked_reopens_only_near_days(self):
        first, other = "2026-05-01", "2026-05-05"
        views = [{"kind": "still", "fit": {"sure": 1}, "view": key, "day": day, "when": day, "best_of_day": True}
                 for key, day in (("a", first), ("b", other))]
        site = {"id": "s", "anchor": "a", "window": {"close": [0, 0, 1, 1]}, "views": views}
        alone = {**site, "views": views[:1]}
        with mock.patch.object(photo_frames, "Kept") as kept, mock.patch.object(photo_frames, "_asked", return_value={}):
            before = photo_frames._state_of(None, alone)
            kept.return_value.days.return_value = {"s": {photo_frames._state_of(None, site): []}}
            self.assertEqual(photo_frames._apart_yet(None, [site]), [])
            with mock.patch.object(photo_frames, "ENOUGH_MS", 2500):
                self.assertEqual(photo_frames._state_of(None, alone), before)
                self.assertEqual([s for s, _ in photo_frames._apart_yet(None, [site])], [site])

    def test_parallel_passes_more_than_two_windows_apart_do_not_go_together(self):
        one = swept("a", lambda n: complex(0.3 + 0.01 * n, 0.4), 41)
        two = swept("b", lambda n: complex(0.3 + 0.01 * n, 0.63), 41, day="2026-05-09")
        self.assertEqual(photo_frames._paired(one, two, 0.1)["way"], 0)

    def test_two_passes_round_a_bend_can_go_together_in_either_direction(self):
        def over(fraction):
            return complex(0.2 + 0.6 * fraction, 0.3 + 1.2 * fraction * (1 - fraction))

        one = swept("a", lambda n: over(n / 50), 51)
        for way in (1, -1):
            two = swept("b", lambda n: over((n if way == 1 else 40 - n) / 40) + 0.005j, 41, day="2026-05-09")
            pair = photo_frames._paired(one, two, 0.2)
            self.assertEqual(pair["way"], way)
            self.assertGreaterEqual(pair["to_ms"] - pair["from_ms"], 4500)
            for at, other in pair["moments"]:
                self.assertAlmostEqual(at / 5000, (other if way == 1 else 4000 - other) / 4000, delta=0.04)

    def test_the_shorter_of_two_passes_must_last_long_enough_as_well(self):
        one = swept("a", lambda n: complex(0.7 * n / 12, 0.5), 13)
        two = swept("b", lambda n: complex(0.7 * n / 6, 0.5), 7, day="2026-05-09")
        for first, second in ((one, two), (two, one)):
            self.assertEqual(photo_frames._paired(first, second, 1.0)["way"], 0)

    def test_a_paced_frame_does_not_take_its_neighbors_word_at_its_own_time(self):
        def travel(n):
            return complex(0.02 * n, 0.5)

        one = swept("a", travel, 41, by=lambda n: "still" if n % 4 == 0 else "frames")
        two = swept("b", travel, 41, day="2026-05-09")
        self.assertEqual([at for at, _, _, borne in photo_frames._paced(one) if borne], list(range(0, 4100, 400)))
        self.assertEqual(photo_frames._paired(one, two, 1.0)["way"], 0)
        other = swept("a", travel, 3, pace=200, by=lambda n: "still" if n == 1 else "frames")
        self.assertEqual([borne for _, _, _, borne in photo_frames._paced(other)], [False, True, True, True, False])

    def test_a_strong_short_fit_does_not_hide_another_pass_that_goes_with_the_first_for_long_enough(self):
        def pass_of(name, count, worth):
            return {**swept(name, lambda n: complex(0.04 * n, 0.5), count), "worth": worth}

        one = pass_of("a", 61, 1)
        short, long, longest = pass_of("b", 31, 0.95), pass_of("c", 45, 0.8), pass_of("d", 60, 0.7)
        for choices, best in (([short, long], long), ([longest, short, long], long), ([short], short)):
            days = [{"day": "one", "passes": [one]}, {"day": "two", "passes": choices}]
            site = {"views": [], "window": {"close": [0.0, 0.0, 1.0, 1.0]}}
            with mock.patch.object(photo_frames, "of", return_value={"days": days}):
                pair, = photo_frames.together(None, site, "one", "two", met={})
            self.assertEqual(pair["second"], best["id"])

    def test_a_second_choice_is_used_only_when_no_first_choice_travels_for_long_enough(self):
        def part(name, start, count, worth):
            return {**swept(name, lambda n: complex(start + 0.04 * n, 0.5), count), "worth": worth}

        steady = part("steady", 4, 41, 0.6)
        other = part("other", 0, 61, 1)
        short = part("short", 0, 31, 0.95)
        spare = part("spare", 0, 45, 0.8)
        match = part("match", 4, 41, 0.6)
        site = {"views": [], "window": {"close": [0.0, 0.0, 1.0, 1.0]}}
        for left in ([other, steady], [steady, other], [other]):
            days = [{"day": "one", "passes": left}, {"day": "two", "passes": [short, spare, match]}]
            with mock.patch.object(photo_frames, "of", return_value={"days": days}):
                pairs = photo_frames.together(None, site, "one", "two", met={})
            self.assertEqual({p["second"] for p in pairs}, {short["id"], match["id"]} if steady in left else {spare["id"]})

    def test_the_smallest_passes(self):
        for count in (2, 3):
            one, two = swept("a", lambda n: complex(0.4 * n, 0.5), count), swept("b", lambda n: complex(0.4 * n, 0.5), count, day="2026-05-09")
            self.assertEqual(self.pair(one, two)["way"], 0, "too short to travel together")

    def test_two_unchecked_ways_are_no_pair_and_a_pair_begins_and_ends_where_both_are_borne_out(self):
        along = lambda name, day, by: swept(name, lambda n: complex(0.04 * n, 0.5), 40, day=day, by=by)  # noqa: E731
        led, borne = lambda n: "frames", lambda n: "still"
        for one, two, way in ((led, led, 0), (led, borne, 0), (borne, lambda n: "view", 1), (lambda n: "still" if n in (0, 39) else "frames", borne, 0)):
            self.assertEqual(self.pair(along("a", "2026-05-01", one), along("b", "2026-05-09", two))["way"], way)
        whole = self.pair(along("a", "2026-05-01", borne), along("b", "2026-05-09", borne))
        part = self.pair(along("a", "2026-05-01", borne), along("b", "2026-05-09", lambda n: "still" if 8 <= n <= 30 else "frames"))
        self.assertEqual((whole["from_ms"], whole["to_ms"]), (0, 3900))
        self.assertTrue(600 <= part["from_ms"] <= 900 and 2900 <= part["to_ms"] <= 3200, part)
        self.assertLess(part["worth"], whole["worth"])

    def test_frames_of_the_two_that_fit_each_other_speak_for_a_pair_or_against_it(self):
        one = swept("a", lambda n: complex(0.04 * n, 0.5), 40)
        two = swept("b", lambda n: complex(0.04 * n, 0.5), 40, day="2026-05-09", by=lambda n: "frames" if 12 <= n <= 24 else "still")
        right, wrong = [[(at, at, move(aside)) for at in (500, 1500, 2500)] for aside in (0.02, 0.5)]
        plain = self.pair(one, two)
        self.assertEqual((plain["way"], plain["met"]), (1, 0))
        self.assertEqual((self.pair(one, two, right)["way"], self.pair(one, two, right)["met"]), (1, 3))
        self.assertGreater(self.pair(one, two, right)["worth"], plain["worth"])
        self.assertEqual(self.pair(one, two, right[:2] + wrong[2:])["way"], 1)
        self.assertEqual(self.pair(one, two, right[:1] + wrong[1:])["way"], 0)
        self.assertEqual(self.pair(one, two, [(9000, 9000, move(0.5))])["way"], 1, "a fit outside the stretch says nothing of it")

    def test_a_moment_between_two_that_match(self):
        pair = {"moments": [[100, 900], [200, 700], [400, 600]]}
        self.assertEqual([photo_frames.other_at(pair, at) for at in (99, 100, 150, 300, 400, 401)], [None, 900, 800, 650, 600, None])
        self.assertIsNone(photo_frames.other_at({"moments": []}, 0))

    def test_a_moment_between_two_frames_lies_between_their_places(self):
        one = swept("a", lambda n: complex(0.1 * n, 0.5), 5)
        fit = photo_frames.place(one, 250)
        self.assertAlmostEqual(fit["a"][0] * ASPECT / 2 + fit["b"][0], 0.25)
        self.assertEqual((fit["mirror"], fit["basis"], fit["aspects"]), (False, "frames", [ASPECT, 1.0]))
        self.assertEqual((photo_frames.place(one, -1), photo_frames.place(one, 401)), (None, None))
        self.assertAlmostEqual(photo_frames.place(one, 400)["b"][0], one["frames"][-1][3])


# A camera over a painted panel drawn 1,800 pixels wide, its picture 1,280 by 720: where the corner of the picture is, by t in seconds.
OUT = ("20+480*clip(t/3\\,0\\,1)", "100+800*clip(t/3\\,0\\,1)")
BACK = ("500-480*clip(t/2.2\\,0\\,1)", "880-800*clip(t/2.2\\,0\\,1)")


def corner(ms, back=False):
    part = min(1.0, ms / (2200 if back else 3000))
    return complex(500 - 480 * part, 880 - 800 * part) if back else complex(20 + 480 * part, 100 + 800 * part)


def sweeps(at, seed=61):
    """Two films of one panel, the second running back over it."""
    world, out = panel(at / "panel.png", seed), []
    for name, seconds, (x, y) in (("out.mp4", 3, OUT), ("back.mp4", 2.2, BACK)):
        ffmpeg("-loop", "1", "-framerate", 30, "-i", world, "-t", seconds, "-vf", f"scale=1800:1800:flags=bicubic,crop=1280:720:{x}:{y}",
               "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p", at / name)
        out.append(at / name)
    return out


class KeptTests(unittest.TestCase):
    """When what is kept of a pass serves, and what stays of it."""

    def site(self, count, name="v"):
        return {"views": [{"view": f"{name}{n}", "fit": {"mirror": False}} for n in range(count)]}

    def test_a_pass_is_held_against_its_site_again_once_that_has_twice_the_views(self):
        found = {"stills": [500], "among": {"500": sorted(photo_frames._among(self.site(10)))}}
        self.assertEqual([photo_frames._on_file(found, {500: [self.site(n)]}) for n in (0, 1, 4, 10, 20, 21)], [True] * 5 + [False])
        self.assertFalse(photo_frames._on_file(found, {500: [self.site(10, "other")]}), "its still is in another site now")
        self.assertFalse(photo_frames._on_file(found, {500: [self.site(10)], 700: [self.site(10)]}))
        self.assertFalse(photo_frames._on_file({**found, "among": {}}, {500: [self.site(10)]}), "it was lined up while the still was in no site")
        self.assertFalse(photo_frames._on_file(None, {}))
        both = [self.site(10), self.site(10, "other")]
        self.assertFalse(photo_frames._on_file(found, {500: both}), "it was held against one of its sites alone")
        self.assertTrue(photo_frames._on_file({**found, "among": {"500": sorted(set().union(*map(photo_frames._among, both)))}}, {500: both[1:]}))

    def test_a_pass_is_lined_up_for_every_site_its_stills_lie_in(self):
        def lined(name, *more):
            fit = {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "sure": 0.9, "aspects": [ASPECT, ASPECT]}
            views = [{"view": view, "source": view.split("#")[0], "kind": kind, "at_ms": at, "fit": fit} for view, kind, at in (("clip#frame:500", "still", 500), *more)]
            return {"id": name, "views": views, "window": {"close": [0.2, 0.2, 0.5, 0.5]}}

        first, second = lined("first", ("one", "photo", None)), lined("second", ("two", "photo", None))
        tracks = {"clip": [{"from_ms": 0, "to_ms": 1000, "stills": [{"at_ms": 500}]}]}
        with (mock.patch.object(photo_frames, "_tracks", lambda ws, metas: {sid: tracks[sid] for sid in metas if sid in tracks}), mock.patch.object(photo_frames, "Kept") as kept,
              mock.patch.object(photo_frames.photo_looks, "open_to", return_value=True), mock.patch.object(photo_frames.sources, "load_meta", lambda ws, sid: {"sha256": sid}),
              mock.patch.object(photo_frames.photo_sites, "index", return_value={"sites": [first, second]})):
            kept.return_value.all.return_value = {}
            (_, _, (_, here, _)), = photo_frames._todo("ws", [first])
        self.assertEqual({at: sorted(site["id"] for site in some) for at, some in here.items()}, {500: ["first", "second"]})
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(photo_frames.photo_fits, "pixels", lambda view, metas: view), mock.patch.object(photo_frames, "_square", return_value=((0.2, 0.2, 0.5), None)):
            store = mock.Mock(marks_path=lambda name: Path(folder) / f"{name}.marks")
            for name in ("one", "two"):
                store.marks_path(name).touch()
            around = photo_frames._around("ws", store, here[500], "clip#frame:500", {sid: {} for sid in ("clip", "one", "two")})
        self.assertEqual((sorted((row["view"], row["site"]) for row in around["views"]), len(around["windows"])), ([("one", 0), ("two", 1)], 2))
        self.assertEqual(set(around["among"]), photo_frames._among(first) | photo_frames._among(second))

    def test_what_was_kept_for_a_still_of_another_site_stays(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            ws = workspace.init(Path(folder) / "study", "research-archive")
            row = lambda place: {"stills": [500, 700], "frames": {"500": place, "700": place}, "views": {"500": place, "700": place},  # noqa: E731
                                 "among": {"500": place}, "tiles": {"500": place}, "fine": {"500": place}}
            photo_frames.Kept(ws).add("clip", 0, 1000, row("before"))
            now = {**row("now"), "among": {"700": "now"}, "tiles": {"700": "now"}, "fine": {"700": "now"}}
            photo_frames._Lining(ws)._with_earlier(now, ("clip", 0, 1000), {700: []})
            self.assertEqual((now["frames"], now["among"], now["tiles"]), ({"500": "before", "700": "now"}, {"500": "before", "700": "now"}, {"500": "before", "700": "now"}))

    def test_what_near_days_say_of_each_other_is_kept_and_let_go_with_a_clip(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            self.assertEqual(store.days(), {})
            rows = [["a", 100, "b", 200, [1.0, 0.0, 0.5, 0.0], "asked"], ["a", 300, "b", 400, None, "asked too"]]
            for state in "vwxyz":
                store.add_days("site-1", state, rows)
            self.assertEqual({site: list(some) for site, some in store.days().items()}, {"site-1": ["z", "y", "x"]}, "the last few, latest first")
            self.assertEqual(store.days()["site-1"]["z"], rows)
            store.drop({"a", "b"})
            self.assertEqual(len(store.days()), 1)
            store.drop({"b"})
            self.assertEqual(store.days(), {})

    def test_a_clip_that_is_let_go_takes_no_fit_between_others_with_it(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            one, two = ["a", 100, "b", 200, [1.0, 0.0, 0.5, 0.0], "asked"], ["b", 300, "c", 400, [1.0, 0.0, 0.5, 0.0], "asked too"]
            for state, rows in (("old", [one, two]), ("gone", [two]), ("new", [two, one])):
                store.add_days("site-1", state, rows)
            store.add_days("site-2", "none", [])
            store.drop({"a", "b"})
            self.assertEqual([(site, list(some.items())) for site, some in sorted(store.days().items())],
                             [("site-1", [("new", [one]), ("old", [one])]), ("site-2", [("none", [])])], "what is left stands in the same order")

    def earlier(self, store, rows):
        """The tables of a version that kept the fits by their clips alone."""
        store.add("clip", 0, 1000, {"stills": []}, "as it was")
        with contextlib.closing(sqlite3.connect(store.path)) as con, con:
            con.execute("create table met (one text, at integer, other text, there integer, fit text, primary key (one, at, other, there))")
            con.execute("create table compared (mark text primary key)")
            con.executemany("insert into met values (?, ?, ?, ?, ?)", rows)

    def test_fits_kept_by_their_clips_alone_go_with_a_clip_too(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            fit = "[1.0,0.0,0.5,0.0]"
            self.earlier(store, [("a", 100, "b", 200, fit), ("a", 300, "b", 400, None), ("b", 100, "c", 200, fit), ("c", 100, "b", 300, None), ("b", 100, "d", 200, fit)])
            store.drop({"b", "c", "clip"})
            self.assertEqual(store.days(), {"": {"": [["b", 100, "c", 200, [1.0, 0.0, 0.5, 0.0], ""]]}})
            with contextlib.closing(sqlite3.connect(store.path)) as con:
                self.assertEqual(con.execute("select one, at, other, there from met order by one").fetchall(), [("b", 100, "c", 200), ("c", 100, "b", 300)])

    def test_what_an_earlier_version_kept_is_let_go_where_it_holds_no_fit(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            self.earlier(store, [("a", 100, "b", 200, None)])
            store.let_go([])
            with contextlib.closing(sqlite3.connect(store.path)) as con:
                self.assertEqual(con.execute("select name from sqlite_master where name in ('met', 'compared')").fetchall(), [])

    def test_fits_kept_by_their_clips_alone_speak_until_a_site_has_its_own(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            self.earlier(store, [("one", 100, "two", 200, "[1.0,0.0,0.5,0.0]"), ("one", 300, "two", 400, None)])
            fit = {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "sure": 0.9, "aspects": [ASPECT, ASPECT]}
            site = {"id": "site-1", "views": [{"view": f"{sid}#frame:0", "source": sid, "kind": "still", "fit": fit} for sid in ("one", "two")]}
            with mock.patch.object(photo_frames, "Kept", return_value=store), mock.patch.object(photo_frames.sources, "load_meta", lambda ws, sid: {"sha256": sid}), \
                    mock.patch.object(photo_frames, "_states", return_value=({"site-1": "now"}, {"site-1"}), create=True):
                self.assertEqual(photo_frames._met(None, site, "now"), {("one", "two"): [(100, 200, (1 + 0j, 0.5 + 0j))], ("two", "one"): [(200, 100, (1 + 0j, -0.5 + 0j))]})
                store.add_days("site-2", "then", [["one", 500, "two", 600, [1.0, 0.0, 0.25, 0.0], "asked"], ["one", 500, "three", 600, [1.0, 0.0, 0.0, 0.0], "asked too"]])
                self.assertEqual([row[:2] for row in photo_frames._met(None, site, "now")["one", "two"]], [(100, 200), (500, 600)], "a site they were in before speaks too")
                store.add_days("site-1", "now", [])
                self.assertEqual(photo_frames._met(None, site, "now"), {})
                store.let_go(["site-1"])
                self.assertEqual((store.days(), list(store.all())), ({"site-1": {"now": []}}, [("clip", 0, 1000)]))

    def test_every_site_speaks_as_it_stands_for_the_clips_it_shares_and_the_sites_own_answer_comes_first(self):
        fit = {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "sure": 0.9, "aspects": [ASPECT, ASPECT]}
        site = {"id": "site-2", "views": [{"view": f"{sid}#frame:0", "source": sid, "kind": "still", "fit": fit} for sid in ("one", "two")]}
        asked = lambda at, by: ["one", at, "two", at, by and [1.0, 0.0, by, 0.0], f"{at} {by}"]  # noqa: E731
        kept = {"site-1": {"a": [asked(100, 0.1), asked(300, 0.1), asked(400, None), asked(500, 0.1)], "b": [asked(700, 0.1)]},
                "site-2": {"now": [asked(100, 0.2), asked(200, 0.2), asked(300, None)]},
                "site-3": {"c": [asked(500, 0.3), asked(400, 0.3), ["one", 600, "three", 600, [1.0, 0.0, 0.3, 0.0], "elsewhere"]]}}
        with TempCache(), tempfile.TemporaryDirectory() as folder, mock.patch.object(photo_frames.sources, "load_meta", lambda ws, sid: {"sha256": sid}):
            for n, order in enumerate((("site-1", "site-2", "site-3"), ("site-3", "site-2", "site-1"))):
                store = photo_frames.Kept(workspace.init(Path(folder) / f"study-{n}", "research-archive"))
                for name in order:
                    for state, rows in kept[name].items():
                        store.add_days(name, state, rows)

                def said(first, near=("site-1", "site-2", "site-3")):
                    with mock.patch.object(photo_frames, "Kept", return_value=store), \
                            mock.patch.object(photo_frames, "_states", return_value=({"site-1": first, "site-2": "now", "site-3": "c"}, set(near)), create=True):
                        return [(at, fit[1].real) for at, _, fit in sorted(photo_frames._met(None, site, "now")["one", "two"], key=lambda row: row[0])]
                self.assertEqual(said("a"), [(100, 0.2), (200, 0.2), (300, 0.1), (400, 0.3), (500, 0.1)], "as they stand, whichever was asked last")
                self.assertEqual(said("b"), [(100, 0.2), (200, 0.2), (400, 0.3), (500, 0.3), (700, 0.1)], "a site that changed speaks by its new state alone")
                self.assertEqual(said("a"), [(100, 0.2), (200, 0.2), (300, 0.1), (400, 0.3), (500, 0.1)], "and by the earlier one once it is back in it")
                self.assertIn((700, 0.1), said("unknown yet"), "until it is asked anew, what it said last")
                self.assertNotIn((700, 0.1), said("unknown yet", ("site-2", "site-3")), "never once nothing is left to ask")

    def test_many_programs_open_a_store_of_an_earlier_version_at_once(self):
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            store = photo_frames.Kept(workspace.init(Path(folder) / "study", "research-archive"))
            for n in range(5):
                store.path.parent.mkdir(parents=True, exist_ok=True)
                with contextlib.closing(sqlite3.connect(store.path)) as con, con:
                    con.execute("pragma journal_mode=wal")
                    con.execute("create table method (name text)")
                    con.execute("insert into method values (?)", (photo_frames.METHOD,))
                    con.execute("create table passes (clip text, first integer, last integer, found text, primary key (clip, first, last))")
                    con.execute("create table met (one text, at integer, other text, there integer, fit text, primary key (one, at, other, there))")
                    con.execute("create table compared (mark text primary key)")
                    con.execute("insert into passes values ('clip', 0, 1000, '{}')")
                    con.execute("insert into met values ('one', 100, 'two', 200, '[1.0,0.0,0.5,0.0]')")
                go = Path(folder) / f"go-{n}"
                each = ("import sys, time\nfrom pathlib import Path\nfrom unittest import mock\nfrom collator import photo_frames\n"
                        "store = photo_frames.Kept(mock.Mock(cache_dir=Path(sys.argv[1])))\n"
                        "while not Path(sys.argv[2]).exists():\n    time.sleep(0.0005)\n"
                        "assert list(store.all()) == [('clip', 0, 1000)]\nstore.let_go([])\nstore.days()\nassert list(store.all()) == [('clip', 0, 1000)]\n")
                some = [subprocess.Popen([sys.executable, "-B", "-c", each, str(store.path.parent.parent), str(go)], cwd=Path(__file__).parents[1], stderr=subprocess.PIPE, text=True) for _ in range(6)]
                time.sleep(1)
                go.touch()
                self.assertEqual([(one.communicate()[1], one.returncode) for one in some], [("", 0)] * 6)
                store.path.unlink()

    def test_what_a_pass_rests_on_changes_with_whatever_it_was_held_against(self):
        def site(name="site-1", views=(("one", 0.1, 0.9), ("two", 0.2, 0.8)), still=0.0, close=(0.2, 0.2, 0.5, 0.5)):
            rows = [("clip#frame:500", still, 0.9), *views]
            return {"id": name, "window": {"close": list(close)}, "views": [
                {"view": view, "source": view.split("#")[0], "fit": {"a": [1.0, 0.0], "b": [at, 0.0], "mirror": False, "sure": sure, "aspects": [ASPECT, ASPECT]}} for view, at, sure in rows]}

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(photo_frames.photo_fits, "pixels", lambda view, metas: view.replace("#", "-")), \
                mock.patch.object(photo_frames.sources, "load_meta", lambda ws, sid: {}):
            store = mock.Mock(marks_path=lambda name: Path(folder) / f"{name}.marks")
            for name in ("one", "two"):
                store.marks_path(name).touch()

            def mark(*sites, stills=(500,), bounds=(0, 2000)):
                return photo_frames._rests_on(None, store, "clip", (set(stills), {500: list(sites)}, bounds), {}, {})
            whole = mark(site())
            self.assertEqual(mark(site()), whole)
            self.assertEqual(mark(site(views=(("one", 0.1, 0.9), ("two", 0.2, 0.8), ("unmarked", 0, 0.9)))), whole, "what no frame can be held against says nothing")
            others = [mark(site(views=(("two", 0.2, 0.8), ("one", 0.1, 0.9)))), mark(site(views=(("one", 0.1, 0.9),))), mark(site(views=(("one", 0.1, 0.9), ("two", 0.2001, 0.8)))), mark(site(views=(("one", 0.1, 0.9), ("two", 0.2, 0.81)))),
                      mark(site(still=0.01)), mark(site(close=(0.2, 0.2, 0.5, 0.51))), mark(site(), stills=(500, 700)), mark(site(), bounds=(0, 1800)), mark(site("a"), site("b"))]
            self.assertEqual(len({whole, *others}), len(others) + 1)


@unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
class FilmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.films = sweeps(Path(cls.shop.name))

    @classmethod
    def tearDownClass(cls):
        cls.shop.cleanup()

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ws = workspace.init(Path(folder.name) / "study", "research-archive")
        self.ids = [media.add(self.ws, [film], "S", captured_at=f"2026-05-0{day}T10:00:00", modality="photo", text="skip")["captures"][0]["source_id"]
                    for day, film in zip((1, 4), self.films)]
        photo_sites.catch_up(self.ws)

    def site(self):
        return max(photo_sites.index(self.ws)["sites"], key=lambda site: len(site["views"]))

    def off(self, site, one, ms):
        """How far a moment's place on the site's anchor is from the truth, in heights of the picture."""
        anchor, _, at = site["anchor"].partition("#frame:")
        first = corner(int(at), anchor == self.ids[1])
        true = (corner(ms, one["source"] == self.ids[1]) - first) / 720
        fit = photo_frames.place(one, ms)
        return abs(complex(*fit["b"]) - true)

    def test_every_moment_of_a_pass_has_its_place_and_the_second_day_is_played_backward(self):
        before, sites = under(self.ws.root), photo_sites.index(self.ws)["sites"]
        site = self.site()
        found = photo_frames.of(self.ws, site)
        self.assertEqual((found["ready"], found["days"]), (False, []))
        self.assertGreater(found["waits"], 0)
        told = []
        got = photo_frames.catch_up(self.ws, progress=lambda done, of: told.append((done, of)))
        self.assertEqual((got["errors"], got["made"], told[-1]), ([], got["of"], (got["of"], got["of"])))
        self.assertEqual((under(self.ws.root), photo_sites.index(self.ws)["sites"]), (before, sites), "nothing in the workspace or its sites changed")
        found = photo_frames.of(self.ws, site)
        self.assertEqual((found["ready"], [day["day"] for day in found["days"]]), (True, ["2026-05-01", "2026-05-04"]))
        for day in found["days"]:
            for one in day["passes"]:
                every = photo_frames.moments(self.ws, one)
                self.assertGreater(len(every), 2 * len(one["frames"]))
                self.assertLess(max(self.off(site, one, ms) for ms in every), 0.03)
                self.assertTrue(set(one["stills"]) <= {row["view"] for row in site["views"]})
        pair = photo_frames.together(self.ws, site, "2026-05-01", "2026-05-04")[0]
        self.assertEqual(pair["way"], -1)
        for at in range(pair["from_ms"], pair["to_ms"], 100):
            self.assertLess(abs(corner(at) - corner(photo_frames.other_at(pair, at), True)) / 720, 0.15)

    def test_a_frame_is_plainly_better_only_where_nothing_about_it_is_worse(self):
        own = {"fine": 0.1, "sharp": 0.8, "sure": 0.9, "covers": 1.0, "pixels": 500, "straight": 0.8}
        self.assertTrue(photo_frames._plainer({**own, "fine": 0.13}, own))
        for worse in ({}, {"fine": 0.12}, {"fine": 0.2, "sharp": 0.7}, {"fine": 0.2, "covers": 0.9}, {"fine": 0.2, "pixels": 400}, {"fine": 0.2, "straight": 0.6}):
            self.assertFalse(photo_frames._plainer({**own, **worse}, own), worse)

    def test_the_sites_own_still_stands_before_sharper_frames_and_guesses_are_not_shown(self):
        one = swept("a", lambda n: complex(0.5, 0.5), 21, sharp=lambda n: 0.5 if n == 10 else 0.9, by=lambda n: "frames" if n > 15 else "view" if n > 10 else "still")
        one["fine"] = [0.1 if n == 10 else 0.2 for n in range(21)]
        view = {"view": "a#frame:1000", "day": "2026-05-01", "best_of_day": True, "kind": "still", "fit": {"aspects": [ASPECT, 1.0]}}
        site = {"views": [view], "window": {"close": [0.0, 0.0, 1.0, 1.0]}}
        with mock.patch.object(photo_frames, "of", return_value={"days": [{"day": "2026-05-01", "passes": [one]}]}):
            rows = photo_frames.best(None, site, "2026-05-01", most=9)
        self.assertEqual([(row["at_ms"], row["own"], row["plainer"]) for row in rows[:2]], [(1000, True, False), (0, False, True)])
        self.assertLessEqual(max(row["at_ms"] for row in rows), 1500)

    def test_the_views_of_other_days_keep_a_pass_where_it_is(self):
        """The still bears out only what is near it, and every fit to the frame before is off by a little."""
        whole = visual.line_pass

        def drifting(path, moments, stills, back, *more, **named):
            found = whole(path, moments, stills, back, *more, **named)
            for pair in found["pairs"]:
                if "b" in pair["fit"] and not pair["still"]:
                    pair["fit"]["b"][0] += 0.008 * (pair["of"][0] - pair["of"][1])
            found["pairs"] = [pair for pair in found["pairs"] if not pair["still"] or abs(moments[pair["of"][0]] - moments[pair["of"][1]]) < 400]
            return found

        def worst():
            photo_frames.Kept(self.ws).path.unlink(missing_ok=True)
            photo_frames.catch_up(self.ws)
            site = self.site()
            passes = [one for day in photo_frames.of(self.ws, site)["days"] for one in day["passes"]]
            return max(self.off(site, one, row[0]) for one in passes for row in one["frames"]), {row[6] for one in passes for row in one["frames"]}, sum(one["to_ms"] - one["from_ms"] for one in passes)

        # What only its neighbors place is judged here too, also past the ends that a reader is shown.
        every = mock.patch.object(photo_frames, "_borne_out", lambda run, laid: (run, sorted(laid)[:1], []))
        with mock.patch.object(visual, "line_pass", drifting), every:
            off, by, lasts = worst()
            self.assertLess(off, 0.05)
            self.assertIn("view", by)
            with mock.patch.object(photo_frames, "_hold_against", return_value=False):
                unheld, _, less = worst()
            self.assertLess(less, lasts, "with nothing to bear them out the passes end sooner")
            with mock.patch.object(photo_frames, "_hold_against", return_value=False), mock.patch.object(photo_frames, "HOLDS_MS", 99999):
                self.assertGreater(worst()[0], 0.08)

    def test_a_pass_without_a_still_that_is_lined_up_now_is_held_back_and_counted(self):
        photo_frames.catch_up(self.ws)
        site = self.site()
        whole = photo_frames.of(self.ws, site)
        days = [held["day"] for held in whole["days"]]
        cut = photo_frames._rows_of

        def parted(passes, laid, *more):
            """Nothing but the views bears out the second half of a pass, which is parted from the first."""
            rows = [row for row in cut(passes, laid, *more) if row]
            last = max(n for n, row in enumerate(rows) if row[0] <= max(laid))
            return [*rows[:last + 3], None, *([*row[:6], "view", *row[7:]] for row in rows[last + 3:])]
        with mock.patch.object(photo_frames, "_rows_of", parted):
            found, pairs = photo_frames.of(self.ws, site), photo_frames.together(self.ws, site, *days[:2])
            best = photo_frames.best(self.ws, site, days[0])
        shown = [held for day in found["days"] for held in day["passes"]]
        lined = {row["view"] for row in site["views"] if row["fit"]}
        self.assertEqual([held["day"] for held in found["days"]], days)
        self.assertTrue(shown and all(held["id"] == held["stills"][0] and lined.issuperset(held["stills"]) for held in shown))
        self.assertTrue(all("frames" not in (held["frames"][0][6], held["frames"][-1][6]) for held in shown))
        self.assertGreaterEqual(found["held"]["stretches"], 1)
        seconds = lambda found: sum(held["to_ms"] - held["from_ms"] for day in found["days"] for held in day["passes"])  # noqa: E731
        self.assertLess(found["held"]["ms"] + seconds(found), seconds(whole) + whole["held"]["ms"] + 1)
        self.assertGreater(found["held"]["ms"], whole["held"]["ms"])
        span = {held["id"]: (held["from_ms"], held["to_ms"]) for held in shown}
        self.assertTrue(all(span[pair["first"]][0] <= pair["from_ms"] <= pair["to_ms"] <= span[pair["first"]][1] and pair["second"] in span for pair in pairs))
        self.assertTrue(all(any(held["source"] == row["source"] and held["from_ms"] <= row["at_ms"] <= held["to_ms"] for held in shown) for row in best))
        gone = shown[0]["stills"][0]
        site["views"] = [{**row, "fit": None} if row["view"] == gone else row for row in site["views"]]
        after = photo_frames.of(self.ws, site) or {"days": []}
        self.assertNotIn(gone, [held["id"] for day in after["days"] for held in day["passes"]], "a still that is no longer lined up heads none")

    def test_a_still_that_lies_mirrored_is_passed_over(self):
        site = self.site()
        still = next(row for row in site["views"] if row["view"] != site["anchor"])
        points = [[0.2, 0.2], [1.2, 0.3], [0.7, 0.8], [0.3, 0.6]]
        photo_sites.fitted(self.ws, still["view"], site["anchor"], [[[x, y], [1.5 - x, y]] for x, y in points])
        site = next(one for one in photo_sites.index(self.ws)["sites"] if one["anchor"] == site["anchor"])
        self.assertTrue(next(row for row in site["views"] if row["view"] == still["view"])["fit"]["mirror"])
        got = photo_frames.catch_up(self.ws)
        self.assertEqual(got["errors"], [])
        self.assertGreater(got["made"], 0, "the others are lined up")
        found = photo_frames.of(self.ws, site)
        self.assertEqual((found["ready"], photo_frames.waiting(self.ws, [site])), (True, []), "it is not waited for")
        self.assertFalse(any(still["view"] in one["stills"] for day in found["days"] for one in day["passes"]))
        alone = {**site, "views": [row for row in site["views"] if row["view"] == still["view"]]}
        self.assertIsNone(photo_frames.of(self.ws, alone), "nothing is shown from it")

    def test_a_still_said_not_to_show_the_place_takes_what_only_it_shows_with_it(self):
        """A third clip passes over the place, shows something else, and comes back to it."""
        with tempfile.TemporaryDirectory() as folder:
            at = Path(folder)
            place, other = self.films[0].parent / "panel.png", panel(at / "other.png", 67)
            for name, picture, y in (("one", place, "300+60*t"), ("two", other, "300+60*t"), ("three", place, "420+60*t")):
                ffmpeg("-loop", "1", "-framerate", 30, "-i", picture, "-t", 2, "-vf", f"scale=1800:1800:flags=bicubic,crop=1280:720:200:{y}",
                       "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p", at / f"{name}.mp4")
            (at / "all.txt").write_text("".join(f"file '{name}.mp4'\n" for name in ("one", "two", "three")), encoding="utf-8")
            ffmpeg("-f", "concat", "-i", at / "all.txt", "-c", "copy", at / "again.mp4")
            clip = media.add(self.ws, [at / "again.mp4"], "S", captured_at="2026-05-08T10:00:00", modality="photo", text="skip")["captures"][0]["source_id"]
            photo_sites.catch_up(self.ws)
            photo_frames.catch_up(self.ws)

        def shown():
            photo_sites.catch_up(self.ws)
            photo_frames.catch_up(self.ws)
            site = next(one for one in photo_sites.index(self.ws)["sites"] if any(row["view"] == anchor for row in one["views"]))
            return site, [one for day in photo_frames.of(self.ws, site)["days"] for one in day["passes"] if one["source"] == clip]

        anchor = self.site()["anchor"]
        self.assertNotIn(clip, anchor)
        site, passes = shown()
        stills = sorted((row for row in site["views"] if row["source"] == clip and row["fit"]), key=lambda row: row["at_ms"])
        self.assertEqual(len(stills), 2)
        gone, stays = (row["view"] for row in stills)
        self.assertEqual(sorted(one["stills"] for one in passes), sorted([[gone], [stays]]))
        photo_sites.answer(self.ws, [gone], "apart", anchor)
        site, passes = shown()
        self.assertNotIn(gone, [row["view"] for row in site["views"]])
        (another,), = (one["stills"] for one in passes if one["stills"] != [stays])
        self.assertNotEqual(another, gone, "another still of the same run shows those moments")
        photo_sites.answer(self.ws, [another], "apart", anchor)
        site, passes = shown()
        self.assertTrue({gone, another}.isdisjoint(row["view"] for row in site["views"]))
        self.assertEqual([one["stills"] for one in passes], [[stays]], "they were shown only through that one")
        self.assertGreater(passes[0]["from_ms"], 2000)
        self.as_from_nothing()
        photo_sites.answer(self.ws, [another], "same", anchor)
        _, passes = shown()
        self.assertEqual(len(passes), 2, "the pass beside the one that was lined up has a still again")
        self.as_from_nothing()

    def said(self):
        """All that is kept of the passes, and what those of near days say of each other."""
        return {key: json.loads(text) for key, text in photo_frames.Kept(self.ws).all().items()}, [photo_frames._met(self.ws, site) for site in photo_sites.index(self.ws)["sites"]]

    def as_from_nothing(self):
        """What is kept is what it would be if it were all lined up now."""
        kept, path = self.said(), photo_frames.Kept(self.ws).path
        path.unlink()
        self.assertEqual(photo_frames.catch_up(self.ws)["errors"], [])
        for what, one, two in zip(("the passes", "the fits between near days"), kept, self.said()):
            self.assertEqual(one, two, what)

    def moved(self):
        """Lay a still elsewhere by hand, and give the site as it is then."""
        site = self.site()
        still = next(row for row in site["views"] if row["view"] != site["anchor"] and row["fit"])
        a, b = photo_frames._laid(still)
        points = [complex(*point) for point in ((0.2, 0.2), (1.5, 0.3), (0.8, 0.9))]
        photo_sites.fitted(self.ws, still["view"], site["anchor"], [[[z.real, z.imag], [(a * z + b).real + 0.03, (a * z + b).imag + 0.02]] for z in points])
        return next(one for one in photo_sites.index(self.ws)["sites"] if one["anchor"] == site["anchor"])

    def test_a_site_that_grew_has_the_passes_of_one_prepared_at_once(self):
        photo_frames.catch_up(self.ws)
        before = photo_frames.of(self.ws, self.site())
        with tempfile.TemporaryDirectory() as folder:
            film = Path(folder) / "third.mp4"
            ffmpeg("-loop", "1", "-framerate", 30, "-i", self.films[0].parent / "panel.png", "-t", 2, "-vf", "scale=1800:1800:flags=bicubic,crop=1280:720:480:860-60*t",
                   "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p", film)
            media.add(self.ws, [film], "S", captured_at="2026-05-06T10:00:00", modality="photo", text="skip")
        photo_sites.catch_up(self.ws)
        site, lined, seen = self.site(), visual.line_pass, []
        self.assertEqual(({row["day"] for row in site["views"]}, [day["day"] for day in before["days"]]), ({"2026-05-01", "2026-05-04", "2026-05-06"}, ["2026-05-01", "2026-05-04"]))
        self.assertGreater(photo_auto.waiting(self.ws)["frames"], len(photo_frames._due(self.ws, [site])), "what is to be lined up anew is counted too")

        def looking(*more, **named):
            seen.append(photo_frames.of(self.ws, site)["days"])
            return lined(*more, **named)
        with mock.patch.object(visual, "line_pass", looking):
            got = photo_frames.catch_up(self.ws)
        self.assertEqual((got["errors"], got["made"]), ([], got["of"]))
        self.assertGreater(got["of"], 2)
        self.assertTrue(all({"2026-05-01", "2026-05-04"} <= {day["day"] for day in days} for days in seen), "a pass is shown while it is lined up anew")
        self.assertEqual((photo_frames.catch_up(self.ws), photo_frames.waiting(self.ws, [site]), photo_auto.waiting(self.ws)["frames"]), ({"made": 0, "of": 0, "errors": []}, [], 0))
        self.as_from_nothing()

    def test_passes_are_lined_up_anew_where_a_view_only_moved_and_not_by_the_page(self):
        photo_frames.catch_up(self.ws)
        site = self.moved()
        found = photo_frames.of(self.ws, site)
        self.assertEqual((found["ready"], found["waits"]), (True, 0))
        with mock.patch.object(photo_frames, "_on_file", return_value=False):  # as in a site that has grown to twice its size
            late = photo_frames.of(self.ws, site)
        self.assertEqual((late["ready"], late["days"]), (False, found["days"]), "shown as it was while it waits")
        with mock.patch.object(visual, "line_pass", side_effect=CollatorError("The clip broke off.")):
            got = photo_frames.catch_up(self.ws)
        self.assertGreater(len(got["errors"]), 0)
        self.assertEqual(photo_frames.of(self.ws, site)["days"], found["days"], "one that cannot be lined up anew stays as it was")
        with mock.patch.object(photo_frames._Lining, "__call__", side_effect=AssertionError("lined up by the page")):
            photo_frames.in_background(self.ws, [site], first=True)
            for thread in [t for t in threading.enumerate() if t.name == "collator-frames"]:
                thread.join(120)
        self.assertNotIn("stopped", photo_frames.progress(self.ws))
        self.assertGreater(photo_frames.catch_up(self.ws)["made"], 0)
        self.assertEqual(photo_frames.catch_up(self.ws)["of"], 0)
        self.as_from_nothing()

    def test_a_pass_is_marked_by_the_views_it_was_held_against(self):
        site, whole, late = self.site(), photo_frames.line_up, []
        marks = photo_fits.Kept(self.ws).marks_path(photo_fits.pixels(site["anchor"], {sid: sources.load_meta(self.ws, sid) for sid in self.ids}))
        aside = marks.with_name("aside")
        marks.rename(aside)

        def meanwhile(*more, **named):
            """The marks of a view are read while a pass is lined up without them."""
            if aside.exists():
                aside.rename(marks)
                late.append(more)
            return whole(*more, **named)
        with mock.patch.object(photo_frames, "line_up", meanwhile):
            self.assertGreater(photo_frames.catch_up(self.ws)["made"], 0)
        self.assertEqual(len(late), 1)
        waits = photo_frames.waiting(self.ws, photo_sites.index(self.ws)["sites"])
        self.assertEqual([name.split("-")[0] for name in waits], ["pass"], "that one alone is lined up anew")
        self.assertEqual(photo_frames.catch_up(self.ws)["made"], 1)
        self.assertEqual(photo_frames.catch_up(self.ws)["of"], 0)
        self.as_from_nothing()

    def test_a_pass_through_two_sites_is_not_waited_for_where_one_is_asked_of(self):
        found, site = photo_sites.index(self.ws), self.site()
        beside = {**site, "id": "site-beside", "window": {**site["window"], "close": [value * 0.9 for value in site["window"]["close"]]}}
        both = [*found["sites"], beside]
        with mock.patch.object(photo_sites, "index", return_value={**found, "sites": both}), mock.patch.object(photo_sites, "all_shown", return_value=both):
            photo_frames.catch_up(self.ws)
            for some in ([site], [beside], both):
                self.assertEqual(photo_frames.waiting(self.ws, some), [])
            self.assertEqual(photo_frames.waiting(self.ws, both, True), [])
            self.assertEqual(photo_frames.catch_up(self.ws, sites=[site]), {"made": 0, "of": 0, "errors": []})

    def test_a_run_with_nothing_left_to_do_lets_go_of_a_site_that_is_gone(self):
        photo_frames.catch_up(self.ws)
        store, sites = photo_frames.Kept(self.ws), photo_sites.index(self.ws)["sites"]
        kept, nothing, visible = store.days(), {"made": 0, "of": 0, "errors": []}, photo_regions.visible
        store.add_days("site-gone", "old", [["a", 100, "b", 200, [1.0, 0.0, 0.5, 0.0], "asked"]])
        self.assertEqual(photo_frames.catch_up(self.ws, sites=sites), nothing)
        self.assertIn("site-gone", store.days(), "a run for some sites says nothing of others")
        with mock.patch.object(photo_regions, "visible", lambda *more: (visible(*more)[0], 1)), mock.patch.object(photo_frames, "assistant_mode", return_value=True):
            self.assertEqual(photo_frames.catch_up(self.ws), nothing)
        self.assertIn("site-gone", store.days(), "nor does a reader who is shown less")
        with self.ws.alone(photo_frames.ALONE):
            self.assertEqual(photo_frames.catch_up(self.ws), nothing)
        self.assertIn("site-gone", store.days(), "it is left to the next run while another is at it")
        self.assertEqual(photo_frames.catch_up(self.ws), nothing)
        self.assertEqual(store.days(), kept)

    def test_what_a_person_says_on_the_page_is_followed_by_a_run_that_looks_through_no_new_clip(self):
        photo_frames.catch_up(self.ws)
        self.moved()
        media.add(self.ws, [self.films[0].parent / "panel.png"], "S", captured_at="2026-05-09T10:00:00", modality="photo", text="skip")
        film = Path(self.films[0]).with_name("later.mp4")
        film.write_bytes(Path(self.films[1]).read_bytes() + b"\0" * 8)
        media.add(self.ws, [film], "S", captured_at="2026-05-10T10:00:00", modality="photo", text="skip")
        with mock.patch.dict(os.environ, {"COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}), mock.patch.object(visual, "scan", side_effect=AssertionError("looked through")):
            with mock.patch.object(photo_auto.program, "RUNS", True), mock.patch.object(photo_auto, "on", return_value=True), mock.patch.object(photo_auto, "start", return_value=True) as start:
                self.assertTrue(photo_auto.resume(self.ws))
            start.assert_called_once_with(self.ws, clips=False)
            photo_auto.ask(self.ws, clips=False)
            photo_auto.run(self.ws)
            self.assertEqual((photo_auto.waiting(self.ws)["frames"], photo_auto.new_clips(self.ws)), (0, 1))
        self.as_from_nothing()

    def test_what_was_counted_before_passes_had_marks_is_counted_again(self):
        photo_frames.catch_up(self.ws)
        self.assertEqual(photo_auto.waiting(self.ws)["frames"], 0)
        with mock.patch.object(photo_frames, "MARKS", "another"):
            self.assertGreater(photo_auto.waiting(self.ws)["frames"], 0)

    def test_a_reader_who_is_shown_less_lines_nothing_up_anew(self):
        photo_frames.catch_up(self.ws)
        self.moved()
        self.assertNotEqual(photo_frames.waiting(self.ws, photo_sites.index(self.ws)["sites"]), [])
        visible = photo_regions.visible
        with mock.patch.object(photo_regions, "visible", lambda *more: (visible(*more)[0], 1)), mock.patch.object(photo_frames, "assistant_mode", return_value=True):
            sites = photo_sites.index(self.ws)["sites"]
            self.assertFalse(any(name.startswith("pass-") for name in photo_frames.waiting(self.ws, sites)))
            self.assertEqual(photo_frames.catch_up(self.ws)["of"], 0)
            self.assertEqual(photo_auto.waiting(self.ws)["frames"], 0)

    def test_the_frames_of_a_still_lined_up_by_hand_move_with_it(self):
        photo_frames.catch_up(self.ws)
        site = self.site()
        still = next(row for row in site["views"] if row["view"] != site["anchor"])

        def shown(site):
            return next(one for day in photo_frames.of(self.ws, site)["days"] for one in day["passes"] if one["stills"] == [still["view"]])

        def laid(row):
            return photo_frames._laid(next(one for one in row["views"] if one["view"] == still["view"]))

        before, was = shown(site), laid(site)
        points = [complex(*point) for point in ((0.2, 0.2), (1.5, 0.3), (0.8, 0.9))]
        by_hand = was[0] * (1.02 + 0.01j), was[1] + 0.04 + 0.02j
        pairs = [[[z.real, z.imag], [(by_hand[0] * z + by_hand[1]).real, (by_hand[0] * z + by_hand[1]).imag]] for z in points]
        photo_sites.fitted(self.ws, still["view"], site["anchor"], pairs)
        site = next(one for one in photo_sites.index(self.ws)["sites"] if one["anchor"] == site["anchor"])
        now, found = laid(site), photo_frames.of(self.ws, site)
        self.assertGreater(abs(now[1] - was[1]), 0.03)
        self.assertEqual((found["ready"], found["waits"], photo_frames._todo(self.ws, [site])), (True, 0, []))
        after, moved = shown(site), photo_frames._then(photo_frames._undone(was), now)
        old = {row[0]: photo_frames._move(row) for row in before["frames"]}
        both = [(photo_frames._then(old[row[0]], moved), photo_frames._move(row)) for row in after["frames"] if row[0] in old]
        self.assertGreater(len(old), 10)
        self.assertEqual(len(both), len(old), "every frame shown before still is")
        self.assertLess(max(max(abs(a - c), abs(b - d)) for (a, b), (c, d) in both), 1e-5)

    def test_a_frame_that_could_not_be_read_is_left_out(self):
        whole, laid, gone = visual.line_pass, {(row["source"], row["at_ms"]) for site in photo_sites.index(self.ws)["sites"] for row in site["views"]}, set()

        def torn(path, moments, stills, back, *more, **named):
            """Of the stills a pass is lined up through, one that no site shows cannot be read."""
            found = whole(path, moments, stills, back, *more, **named)
            for n in [n for n in stills if n not in (0, len(moments) - 1) and all(moments[n] != at for _, at in laid)][:1]:
                gone.add(moments[n])
                found["sharp"][n], found["missing"], found["pairs"] = -1, [n], [pair for pair in found["pairs"] if n not in pair["of"]]
            return found
        with mock.patch.object(visual, "line_pass", torn):
            self.assertEqual(photo_frames.catch_up(self.ws)["errors"], [])
        self.assertTrue(gone)
        site = self.site()
        for day in ("2026-05-01", "2026-05-04"):
            self.assertTrue(photo_frames.best(self.ws, site, day))
        passes = [one for day in photo_frames.of(self.ws, site)["days"] for one in day["passes"]]
        self.assertTrue(passes and all(min(one["fine"]) >= 0 for one in passes))
        self.assertFalse(any(row[0] in gone for one in passes for row in one["frames"]))
        self.assertTrue(any(one["from_ms"] < at < one["to_ms"] for one in passes for at in gone), "the pass goes on across it")

    def test_frames_of_two_days_are_fitted_to_each_other_once(self):
        photo_frames.catch_up(self.ws)
        site = self.site()
        pair = photo_frames.together(self.ws, site, "2026-05-01", "2026-05-04")[0]
        self.assertGreaterEqual(pair["met"], 3)
        self.assertEqual(photo_frames.waiting(self.ws, [site]), [])
        kept = photo_frames.Kept(self.ws).days()
        earlier = {name: {"as it was": rows for rows in some.values()} for name, some in kept.items()}
        with mock.patch.object(photo_frames, "_meet", side_effect=AssertionError("fitted again")), mock.patch.object(photo_frames.Kept, "days", return_value=earlier):
            self.assertNotEqual(photo_frames.waiting(self.ws, [site]), [])
            self.assertEqual(photo_frames.catch_up(self.ws)["errors"], [], "the same frames, asked the same, are not fitted again")
        self.assertEqual(photo_frames.Kept(self.ws).days(), kept)

    def test_an_earlier_fit_has_no_say_in_what_near_days_are_asked(self):
        photo_frames.catch_up(self.ws)
        kept = photo_frames.Kept(self.ws).days()
        far = {"site-of-another-time": {"then": [[*row[:4], [1.0, 0.0, 5.0, 5.0], "asked otherwise"] for some in kept.values() for rows in some.values() for row in rows]}}
        with mock.patch.object(photo_frames.Kept, "days", return_value=far):
            self.assertEqual({pair["way"] for pair in photo_frames.together(self.ws, self.site(), "2026-05-01", "2026-05-04")}, {0}, "until then it speaks for what is shown")
            self.assertEqual(photo_frames.catch_up(self.ws)["errors"], [])
        now = photo_frames.Kept(self.ws).days()
        self.assertEqual({name: next(iter(some.values())) for name, some in now.items()}, {name: next(iter(some.values())) for name, some in kept.items()})

    def test_what_is_said_of_two_days_does_not_go_by_the_order_the_sites_were_asked_in(self):
        found, site = photo_sites.index(self.ws), self.site()
        left, top, wide, high = site["window"]["close"]
        beside = {**site, "id": "site-beside", "window": {**site["window"], "close": [left + 0.1 * wide, top, 0.8 * wide, 0.8 * high]}}
        both, whole = [*found["sites"], beside], photo_frames._apart_yet
        with mock.patch.object(photo_sites, "index", return_value={**found, "sites": both}), mock.patch.object(photo_sites, "all_shown", return_value=both, create=True):
            photo_frames.catch_up(self.ws)
            store, first = photo_frames.Kept(self.ws), self.said()
            self.assertEqual(store.days().keys(), {site["id"], "site-beside"})
            self.assertGreater(len(first[1][both.index(site)][tuple(self.ids)]), len(next(iter(store.days()[site["id"]].values()))), "both speak in each")
            with contextlib.closing(sqlite3.connect(store.path)) as con, con:
                con.execute("delete from days")
            with mock.patch.object(photo_frames, "_apart_yet", lambda ws, some: whole(ws, some)[::-1]):
                self.assertEqual(photo_frames.catch_up(self.ws)["errors"], [])
            self.assertEqual(self.said(), first)
            self.assertEqual(photo_frames.waiting(self.ws, both), [])

    def test_a_fit_made_for_another_site_changes_the_film_of_every_site_it_speaks_for(self):
        photo_frames.catch_up(self.ws)
        site, days = self.site(), ("2026-05-01", "2026-05-04")
        store, sites = photo_frames.Kept(self.ws), photo_sites.index(self.ws)["sites"]
        other = {**site, "id": "site-of-the-same-clips", "anchor": "another"}
        clips = [sources.load_meta(self.ws, sid)["sha256"] for sid in self.ids]
        made = lambda: (photo_sweeps.plan(self.ws, site, *days)["mark"], photo_lapse._filed(self.ws, site), photo_frames.mark(self.ws, site))  # noqa: E731
        with mock.patch.object(photo_sites, "all_shown", return_value=[*sites, other], create=True):
            before = made()
            pair = photo_frames.together(self.ws, site, *days)[0]
            far = [[clips[0], at, clips[1], then, [1.0, 0.0, 5.0, 5.0], f"far {at}"] for at, then in pair["moments"][1:]]
            store.add_days(other["id"], photo_frames._state_of(self.ws, other), far)
            after = made()
        for what, one, two in zip(("the two days' film", "the time-lapse", "a day's best stills"), before, after):
            self.assertNotEqual(one, two, what)

    def test_a_days_best_frames(self):
        photo_frames.catch_up(self.ws)
        site = self.site()
        rows = photo_frames.best(self.ws, site, "2026-05-01")
        self.assertTrue(rows)
        shown = next(row["view"] for row in site["views"] if row["day"] == "2026-05-01" and row["best_of_day"])
        self.assertEqual([(row["view"] == shown, row["after"]) for row in rows], [(row["own"], None) for row in rows])
        self.assertEqual([row["own"] for row in rows], [True] + [False] * (len(rows) - 1), "the still the site shows for the day comes first")
        self.assertEqual([row["worth"] for row in rows[1:]], sorted((row["worth"] for row in rows[1:]), reverse=True))
        photo = {**next(row for row in site["views"] if row["view"] == shown), "view": "photo", "source": "photo", "kind": "photo", "at_ms": None}
        beside = {**site, "views": [*({**row, "best_of_day": False} for row in site["views"]), photo]}
        self.assertEqual({(row["after"], row["own"], row["plainer"]) for row in photo_frames.best(self.ws, beside, "2026-05-01")}, {("photo", False, False)})
        times = sorted(row["at_ms"] for row in rows)
        self.assertGreaterEqual(min([b - a for a, b in zip(times, times[1:])] or [999]), photo_frames.BEST_APART_MS)
        meta = sources.load_meta(self.ws, self.ids[0])
        self.assertTrue(clip_stills.image(self.ws, self.ids[0], meta, rows[0]["at_ms"]).is_file(), "it is a frame of the clip")
        self.assertEqual(photo_frames.best(self.ws, site, "2026-06-01"), [])
        self.assertEqual(len(photo_frames.best(self.ws, site, "2026-05-01", most=1)), 1)

    def test_it_can_be_stopped_and_one_clip_that_cannot_be_read_costs_the_others_nothing(self):
        sites = photo_sites.index(self.ws)["sites"]
        many = len(photo_frames._todo(self.ws, sites))
        got = photo_frames.catch_up(self.ws, stop=lambda: True)
        self.assertEqual((got["made"], got["of"], got["gave_way"]), (0, many, True))
        whole = visual.line_pass

        def failing(path, *more, **named):
            if path == media._original(self.ws, self.ids[0]):
                raise CollatorError("The clip broke off.")
            return whole(path, *more, **named)

        with mock.patch.object(visual, "line_pass", failing):
            got = photo_frames.catch_up(self.ws)
        self.assertEqual({(row["source_id"], row["reason"]) for row in got["errors"]}, {(self.ids[0], "The clip broke off.")})
        self.assertEqual(got["made"] + len(got["errors"]), many)
        mark = photo_frames.mark(self.ws, self.site())
        self.assertEqual(photo_frames.catch_up(self.ws)["of"], len(got["errors"]), "only what is missing is done")
        self.assertNotEqual(photo_frames.mark(self.ws, self.site()), mark)
        self.assertEqual(photo_frames.catch_up(self.ws), {"made": 0, "of": 0, "errors": []})
        photo_frames.Kept(self.ws).path.write_bytes(b"no store")
        self.assertEqual(photo_frames.catch_up(self.ws)["made"], many, "a damaged store begins anew")

    def test_in_the_background(self):
        sites = photo_sites.index(self.ws)["sites"]
        now = photo_frames.in_background(self.ws, sites)
        self.assertGreater(now["of"], 0)
        for thread in [t for t in threading.enumerate() if t.name == "collator-frames"]:
            thread.join(120)
        self.assertEqual(photo_frames.waiting(self.ws, sites), [])
        self.assertFalse(photo_frames.progress(self.ws)["running"])
        self.assertFalse(photo_frames.failed(self.ws, self.site()))

    def test_the_run_after_an_intake_lines_them_up_before_the_time_lapses(self):
        self.assertGreater(photo_auto.waiting(self.ws)["frames"], 0)
        self.assertIn("pass(es) of clips over a place not lined up", photo_auto.line(self.ws)["say"])
        with mock.patch.dict(os.environ, {"COLLATOR_AUTO": "0", "COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}), \
                mock.patch.object(visual, "line_pass", side_effect=CollatorError("The clip broke off.")):
            photo_auto.ask(self.ws)
            steps = [row["step"] for row in photo_auto.run(self.ws)["steps"]]
            self.assertLess(steps.index("pictures"), steps.index("frames"))
            self.assertLess(steps.index("frames"), steps.index("lapse"))
            self.assertEqual(photo_auto.waiting(self.ws)["frames"], 0, "what could not be lined up starts no run after run")
            self.assertGreater(len(photo_auto._left(self.ws, "person")["frames"]), 0)
        with mock.patch.dict(os.environ, {"COLLATOR_AUTO": "0", "COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}):
            photo_auto.ask(self.ws)
            photo_auto.run(self.ws)
        self.assertEqual(photo_auto._left(self.ws, "person")["frames"], [])

    def test_a_clip_not_looked_through_is_left_alone(self):
        meta = sources.load_meta(self.ws, self.ids[0])
        with mock.patch.object(clip_stills, "_kept", return_value=None), mock.patch.object(visual, "scan", side_effect=AssertionError("looked through")):
            clip_stills._frames_file(self.ws, meta).unlink()
            with self.assertRaises(CollatorError):
                clip_stills.frames(self.ws, self.ids[0], meta)


if __name__ == "__main__":
    unittest.main()
