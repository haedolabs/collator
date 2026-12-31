"""What the region that views are placed in adds to the sites: which of them it compares, what comes of the fits, and that
nothing the sites have without it is changed. On invented photos of invented painted panels, and on numbers alone."""
import cmath
import contextlib
import io
import itertools
import json
import os
import random
import unittest
from unittest import mock

from collator import cli, photo_auto, photo_fits, photo_frames, photo_lapse, photo_lay, photo_places, photo_regions, photo_sites, program, workspace
from test_media import picture
from test_photo_sites import PARTS, Shot, SiteTests


def base(site):
    """What a site is of itself."""
    return site["id"], site["anchor"], site["window"], site["place"]


def stands(before, after):
    """Say what sites lost or had changed, where `after` may only add to `before`."""
    now, wrong = {site["id"]: site for site in after["sites"]}, []
    for site in before["sites"]:
        same = now.get(site["id"])
        if same is None or base(site) != base(same):
            wrong.append(("site", site["id"]))
            continue
        rows = {row["view"]: row for row in same["views"]}
        for row in site["views"]:
            other = rows.get(row["view"])
            if other is None or row["fit"] and other["fit"] != row["fit"] or row["core"] and not other["core"]:
                wrong.append(("view", site["id"], row["view"]))
        if [offer for offer in same["offers"] if offer in site["offers"]] != site["offers"]:
            wrong.append(("offers", site["id"]))
        if site["days"] > same["days"] or any(day not in {r["day"] for r in same["views"]} for day in {r["day"] for r in site["views"]}):
            wrong.append(("days", site["id"]))
    return wrong


class PlaceTests(SiteTests):
    MAP = PARTS

    def setUp(self):
        super().setUp()
        photo_sites._ADDED.clear()
        photo_places._LEFT.clear()

    def said(self, *argv) -> str:
        text = io.StringIO()
        with contextlib.redirect_stdout(text):
            self.assertEqual(cli.main(["media", *argv, "-w", str(self.ws.root)]), 0)
        return text.getvalue()

    def alone(self):
        """Compare by nothing but place and what one day has in common: no look, and no anchor of another day."""
        real = photo_fits.work_out
        day = {}

        def one_day(ws, pairs, *a, **k):
            day.update({row["pixels"]: (row["when"] or "")[:10] for row in self.views().values()})
            return real(ws, {(a_, b) for a_, b in pairs if day[a_] == day[b]}, *a, **k)

        held = mock.patch.object(photo_fits, "work_out", one_day)
        held.start()
        self.addCleanup(held.stop)

    def views(self):
        ws = workspace.open_workspace(self.ws.root)
        state = photo_sites.media._state(ws)
        metas, _ = photo_regions.visible(ws, state)
        return photo_sites._views(ws, state, metas, photo_sites._regions(ws, metas, state)[0])

    def run_all(self, **more):
        return photo_sites.catch_up(workspace.open_workspace(self.ws.root), **more)

    def days(self, place="hood", world=0, days=(1, 9, 20), **more):
        """Two views of one panel on each of some days."""
        return [[self.photo(world, Shot(450 + 12 * k, 450 - 9 * n, 300 + 20 * n, 6 * n), f"2026-03-{day:02d}T10:0{k}:00", place=place, **more) for k in range(2)]
                for n, day in enumerate(days)]


class NamingTests(PlaceTests):
    def now(self):
        ws, views = workspace.open_workspace(self.ws.root), self.views()
        state = photo_sites.media._state(ws)
        metas, _ = photo_regions.visible(ws, state)
        return photo_places.named(ws, views, photo_sites._regions(ws, metas, state)[0], {row["pixels"]: {"marks": 50} for row in views.values()})

    def named(self):
        now = self.now()
        return {frozenset((view.split("#")[0], other.split("#")[0])) for view in now.places for other in now.beside(view)}

    def beside(self, sid):
        return {other.split("#")[0] for other in self.now().beside(sid + "#image")}

    def marks(self):
        return {view.split("#")[0]: mark for view, mark in self.now().marks.items()}

    def test_a_listing_checks_an_assistants_mark_once_per_view(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.days(days=(1, 9))
        self.photo(1, Shot(445, 455, 320), "2026-03-20T10:00:00", place="hood", fences=["health"])
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            ws, views, store = workspace.open_workspace(self.ws.root), self.views(), mock.Mock()
            state = photo_sites.media._state(ws)
            metas, _ = photo_regions.visible(ws, state)
            cards = photo_sites._regions(ws, metas, state)[0]
            store.views.return_value = {row["pixels"]: {"marks": 50} for row in views.values()}
            compared = mock.Mock()
            compared.get.return_value = None
            store.compared.side_effect = lambda who="": compared if who else {}
            self.assertEqual(len(photo_places.waiting(ws, views, cards, metas, store)), len(views))
            self.assertEqual(compared.get.call_count, len(views))

    def test_a_region_names_views_of_other_days_in_it_and_in_what_it_holds(self):
        def one(n, place, day, **more):
            return self.photo(0, Shot(450, 450, 200 + n), f"2026-03-{day:02d}T10:00:00", place=place, **more)

        hood, later, same_day = one(1, "hood", 1), one(2, "hood", 9), one(3, "hood", 9)
        front, grille, badge = one(4, "front", 12), one(5, "grille", 13), one(6, "badge", 14)
        car, nowhere, close = one(7, "car", 15), one(8, None, 16), one(9, "hood", 17, modality="microscope")
        left, right, door = one(10, "door", 18, side="left"), one(11, "handle", 19, side="right"), one(12, "door", 20)
        handle = one(13, "handle", 21, side="left")
        pairs = lambda *some: {frozenset(pair) for pair in some}  # noqa: E731
        self.assertEqual(self.named(), pairs((hood, later), (hood, same_day), (hood, front), (later, front), (same_day, front), (front, grille), (front, badge), (grille, badge),
                                             (left, door), (right, door), (left, handle), (door, handle)))
        self.assertFalse({car, nowhere, close} & set().union(*self.named()))

    def test_a_view_whose_side_is_open_names_none_on_a_side_it_was_refused(self):
        def one(n, place, side=None):
            return self.photo(0, Shot(450, 450, 200 + n), f"2026-03-{n:02d}T10:00:00", place=place, side=side)

        left, right, handle, open_, other = one(1, "door", "left"), one(2, "door", "right"), one(3, "handle", "left"), one(4, "door"), one(5, "door")
        self.assertEqual(self.beside(open_), {left, right, handle, other})
        marks = self.marks()
        photo_regions.answer(self.ws, [open_], "door", "left", "no")
        self.assertEqual(self.beside(open_), {right, other})
        photo_regions.answer(self.ws, [other], "door", "right", "no")
        self.assertEqual((self.beside(open_), self.beside(other)), ({right}, {left, handle}), "one can only be on the right, and the other only on the left")
        self.assertEqual({sid for sid, mark in self.marks().items() if mark != marks[sid]}, {open_, other}, "so that a refusal taken back is compared")


class LedTests(unittest.TestCase):
    """By which ways a view joins a site: numbers alone."""

    SQUARE = [0.2, 0.2, 0.6]

    def led(self, placed, base=(), steps=None, known=(), without=()):
        views = {name: {"aspect": 1.0, "height": 1000} for name in "abcdefg"}
        lined = {name: photo_fits._shaped(1 + 0j, complex(x), False, sure=1.0, hops=1, points=30, by_chance=0.0, basis="marks", holds=None) for name, x in (("a", 0), ("b", 0.05))}
        graphs = []
        for some in (base, placed):
            graph = {name: {} for name in views}
            for one, two, x, *sure in some:
                fit = photo_fits._shaped(1 + 0j, complex(x), False, sure=sure[0] if sure else 0.95, points=20, by_chance=0.0, basis="marks")
                graph[one][two], graph[two][one] = fit, photo_fits.turned(fit)
            graphs.append(graph)
        out = photo_places.led(lined, {name: {**lined["a"], **photo_fits._shaped(1 + 0j, complex(x), False)} for name, x in known}, *graphs, views, self.SQUARE, set(without), **({"steps": steps} if steps else {}))
        return {name: round(fit["b"][0], 2) for name, fit in out.items()}

    def test_a_view_joins_by_one_fit_or_two(self):
        self.assertEqual(self.led([("c", "a", 0.1)]), {"c": 0.1})
        self.assertEqual(self.led([("c", "a", 0.1), ("d", "c", 0.02), ("e", "d", 0.02)]), {"c": 0.1, "d": 0.12})
        self.assertEqual(self.led([("c", "a", 0.1)], [("d", "c", 0.02)]), {"c": 0.1, "d": 0.12}, "the second may be any fit")
        self.assertEqual(self.led([], [("c", "a", 0.1)]), {}, "what fits without the place say was said already")

    def test_an_unsure_way_and_one_that_shows_little_of_the_window_lead_nowhere(self):
        self.assertEqual(self.led([("c", "a", 0.1, 0.6)]), {})
        self.assertEqual(self.led([("c", "a", 0.1, 0.75), ("d", "c", 0.0, 0.75)]), {"c": 0.1}, "two unsure steps are less sure together")
        self.assertEqual(self.led([("c", "a", 0.55)]), {})
        self.assertEqual(self.led([("c", "a", 0.1)], without="c"), {})

    def test_more_ways_against_than_for_keep_a_view_out(self):
        self.assertEqual(self.led([("c", "a", 0.1), ("c", "b", 0.05)]), {"c": 0.1})
        self.assertEqual(self.led([("c", "a", 0.1), ("c", "b", -0.25)]), {})
        self.assertEqual(self.led([("c", "a", 0.1), ("d", "a", 0.0), ("d", "c", -0.1), ("c", "b", -0.25)])["d"], 0.0)
        self.assertEqual(self.led([("c", "a", 0.1)], known=[("c", -0.2)]), {}, "nor against where its other fits put it")


class OnlyAddTests(PlaceTests):
    """Fits that only a place led to, right and wrong, over sites that made-up numbers give."""

    def setUp(self):
        super().setUp()
        small = mock.patch.object(photo_sites, "LEAST_PIXELS", 5)  # these pictures are
        small.start()
        self.addCleanup(small.stop)
        self.shots = {}
        for n in range(26):
            when = f"2026-03-{1 + n % 9:02d}T{8 + n // 9:02d}:{n:02d}:00"
            got = photo_sites.media.add(self.ws, [picture(self.folder / f"{n}.png", (90, 80, 20 + n))], "car", package="garage", modality="photo", captured_at=when, text="skip")
            self.shots[got["captures"][0]["source_id"]] = n
            photo_regions.answer(self.ws, [got["captures"][0]["source_id"]], "hood", None, "yes")

    def store(self, draw):
        """A fresh file of readings: where each view truly lies, and the fits today's steps are said to have found."""
        photo_sites._FOUND.clear()
        photo_sites._GRAPHS.clear()
        for path in (self.ws.cache_dir / "sites").glob("fits.sqlite*"):
            path.unlink()
        kept, self.true = photo_fits.Kept(self.ws), {}
        for row in self.views().values():
            patch = draw.randrange(3)
            self.true[row["pixels"]] = Shot(3000 * patch + draw.uniform(0, 260), draw.uniform(0, 200), draw.uniform(260, 420), draw.uniform(-40, 40))
        with photo_fits.closing(kept._open()) as con, con:
            con.executemany("insert into views values (?, ?, 1200, 1200, ?, null, null)", [(key, 200, draw.uniform(1, 9)) for key in self.true])
            con.executemany("insert into settled values (?)", [(key,) for key in self.true])
        pairs = [pair for pair in itertools.combinations(sorted(self.true), 2)]
        draw.shuffle(pairs)
        near = [pair for pair in pairs if abs(self.true[pair[0]].middle - self.true[pair[1]].middle) < 400]
        cut = draw.randrange(4, 16)
        kept.add_fits([(*pair, self.fit(draw, pair, 0.04)) for pair in near[:cut]] + [(*pair, self.fit(draw, pair, 0.3)) for pair in pairs[:3] if pair not in near[:cut]])
        return kept, near[cut:], [pair for pair in pairs if pair not in near and pair not in pairs[:3]]

    def fit(self, draw, pair, off):
        a, b = self.true[pair[0]].onto(self.true[pair[1]])
        if abs(b) > 3 or draw.random() < off / 3:
            a, b = draw.uniform(0.6, 1.6) * cmath.exp(1j * draw.uniform(-3, 3)), complex(draw.uniform(-0.4, 0.4), draw.uniform(-0.4, 0.4))
        b += complex(draw.gauss(0, 0.02), draw.gauss(0, 0.02))
        return json.dumps({"pairs": 60, "agree": 30, "a": [a.real, a.imag], "b": [b.real, b.imag], "from": [0.1, 0.1, 0.9, 0.9], "on": [0.1, 0.1, 0.9, 0.9], "mirror": False,
                           "log_chance": -40.0, "off_line": draw.choice((5, 9, 20)), "alike": draw.choice((0.3, 0.6)), "parts": 0.8, "shared": 0.8})

    def test_whatever_is_found_by_place_nothing_a_site_has_is_changed(self):
        added = begun = shared = laid = 0

        def lay(store, pixels, days, graph, anchor, square, fits, still=(), **_):
            nonlocal laid
            laid += len(fits.keys() - set(still))
            moved = {view: [fit["a"], [v + draw.gauss(0, 0 if view in still else 0.03) for v in fit["b"]]] for view, fit in fits.items()}
            return moved, {}, [view for view in fits if view not in still and view != anchor and draw.random() < 0.1]

        def untied(store, pixels, days, graph, anchor, square, fits):
            some = {view for view in fits if view != anchor and draw.random() < 0.2}
            return fits.keys() - some, [some] if some else []

        for seed in range(60):
            draw = random.Random(seed)
            kept, right, wrong = self.store(draw)
            if seed >= 30:
                sites = self.index()["sites"]
                site, view = draw.choice(sites), draw.choice(sorted(self.shots)) + "#image"
                if view != site["anchor"]:
                    photo_sites.answer(self.ws, [view], draw.choice(("same", "same", "apart")), site["anchor"])
            before = self.index()
            much = draw.choice((0.1, 0.5, 1.0))
            some = [(*pair, self.fit(draw, pair, 0.02)) for pair in right if draw.random() < much] + [(*pair, self.fit(draw, pair, 1)) for pair in wrong if draw.random() < draw.choice((0, 0.05, 0.4))]
            kept.add_by_place(some)
            after = self.index()
            with self.subTest(seed=seed):
                self.assertEqual(stands(before, after), [])
                names = {site["id"] for site in before["sites"]}
                self.assertEqual([site["id"] for site in after["sites"]][:len(before["sites"])], [site["id"] for site in before["sites"]])
                for site in after["sites"]:
                    self.assertEqual(len({row["view"] for row in site["views"]}), len(site["views"]))
                    self.assertEqual(sum(row["best_of_day"] for row in site["views"]), site["days"])
                    self.assertGreater(len(site["views"]), 1)
                was = {site["id"]: len(site["views"]) for site in before["sites"]}
                added += sum(len(site["views"]) - was[site["id"]] for site in after["sites"] if site["id"] in names)
                begun += len(after["sites"]) - len(before["sites"])
                shared += sum(len(site["offers"]) for site in after["sites"]) - sum(len(site["offers"]) for site in before["sites"])
                ws = workspace.open_workspace(self.ws.root)
                state = photo_sites.media._state(ws)
                with mock.patch.object(photo_lay, "lay", lay), mock.patch.object(photo_lay, "untied", untied):
                    photo_sites._settle_added(ws, kept, photo_regions.visible(ws, state)[0], state)
                self.assertEqual(stands(before, self.index()), [])
        self.assertGreater(added, 100)
        self.assertGreater(begun, 5)
        self.assertGreater(shared, 5)
        self.assertGreater(laid, 500)

    def test_a_view_that_does_not_lie_in_a_site_after_all_makes_one_with_others(self):
        kept, *_ = self.store(random.Random(1))
        with photo_fits.closing(kept._open()) as con, con:
            con.execute("delete from fits")
        view = {n: sid + "#image" for sid, n in self.shots.items()}
        key = {n: self.views()[view[n]]["pixels"] for n in view}
        here = {0: Shot(0, 0, 300), 1: Shot(12, 6, 310), 2: Shot(110, 20, 300), 3: Shot(290, 40, 300)}
        self.true = {key[n]: here.get(n) or Shot(3000 * n, 0, 300) for n in key}
        found = lambda *some: [(*pair, self.fit(random.Random(1), pair, 0)) for pair in (tuple(sorted((key[a], key[b]))) for a, b in some)]  # noqa: E731
        kept.add_fits(found((0, 1)))
        kept.add_by_place(found((0, 2), (2, 3)))

        def held():
            photo_sites._FOUND.clear()
            return [{row["view"] for row in site["views"]} for site in self.index()["sites"]]

        def settled(out):
            """Settle what waits, with these views said to lie elsewhere than in the first site."""
            def lay(store, pixels, days, graph, anchor, square, fits, still=(), **_):
                return {name: [fit["a"], fit["b"]] for name, fit in fits.items()}, {}, [name for name in fits if name in out and still]

            ws = workspace.open_workspace(self.ws.root)
            state = photo_sites.media._state(ws)
            with mock.patch.object(photo_lay, "lay", lay), mock.patch.object(photo_lay, "untied", lambda store, pixels, days, graph, anchor, square, fits: (fits.keys(), [])):
                photo_sites._settle_added(ws, kept, photo_regions.visible(ws, state)[0], state)
            return held()

        self.assertEqual(held(), [{view[0], view[1], view[2]}], "the fourth shows too little of the window")
        self.assertEqual(settled(()), [{view[0], view[1], view[2]}])
        with photo_fits.closing(kept._open()) as con, con:
            con.execute("delete from laid")
        self.assertEqual(settled({view[2]}), [{view[0], view[1]}, {view[2], view[3]}])
        one, two = self.index()["sites"]
        self.assertEqual((two.get("by_place"), [offer["site"] for offer in one["offers"]]), (True, [two["id"]]))


class AddTests(PlaceTests):
    def test_days_that_nothing_else_compared_join_the_sites_of_each_other(self):
        self.alone()
        some = self.days()
        out = self.run_all()
        self.assertGreater(out["by_place"], 0)
        with mock.patch.object(photo_fits.Kept, "found_by_place", return_value={}):
            photo_sites._FOUND.clear()
            before = self.index()
        photo_sites._FOUND.clear()
        found = self.index()
        self.assertEqual([site["days"] for site in before["sites"]], [1, 1, 1])
        self.assertEqual([site["days"] for site in found["sites"]], [3, 3, 3])
        self.assertEqual(stands(before, found), [])
        every = {sid for day in some for sid in day}
        self.assertEqual([before["counts"][key] for key in ("by_place", "sites_by_place")], [0, 0])
        self.assertEqual([found["counts"][key] for key in ("by_place", "sites_by_place")], [6, 0])
        self.assertIn("Found through their region: 6 view(s) added to sites, and 0 site(s) made of such views.", self.said("sites"))
        said = self.said("site", found["sites"][0]["id"])
        self.assertEqual((said.count("; found through its region"), said.count("Found through their region: 4.")), (4, 1))
        self.assertNotIn("It is made of views", said)
        self.assertEqual(json.loads(self.said("site", found["sites"][0]["id"], "--json"))["counts"]["by_place"], 4)
        for site in found["sites"]:
            self.assertEqual((site["counts"]["by_place"], "by_place" in site), (4, False))
            self.assertEqual({row["source"] for row in site["views"]}, every)
            anchor = site["anchor"].split("#")[0]
            for row in site["views"]:
                self.assertTrue(row["fit"])
                self.assertEqual(row["core"], row["source"] in next(day for day in some if anchor in day))
            self.assertEqual(sum(row["best_of_day"] for row in site["views"]), 3)
        self.assertEqual((found["readings"]["of"], found["readings"]["done"]), (6, 6))

    def test_a_second_run_does_nothing_and_a_new_place_waits_and_is_compared(self):
        self.alone()
        (one, two), (three, four) = self.days(days=(1, 9))
        later = [self.photo(0, Shot(455, 440, 330, 20), f"2026-04-02T10:0{k}:00") for k in range(2)]
        self.run_all()
        self.assertEqual([site["days"] for site in self.index()["sites"]], [2, 2, 1])
        again = self.run_all()
        self.assertEqual((again["made"], again["by_place"], again["fitted"], again["of"]), (0, 0, 0, 0))
        waits = lambda: photo_auto.waiting(workspace.open_workspace(self.ws.root))["sites"]  # noqa: E731
        self.assertEqual(waits(), 0)
        tried = photo_fits.Kept(self.ws).tried_by_place()
        photo_regions.answer(self.ws, later, "hood", None, "yes")
        self.assertEqual(waits(), 2)
        out = self.run_all()
        self.assertEqual((out["made"], out["by_place"]), (2, 8))
        self.assertEqual(len(photo_fits.Kept(self.ws).tried_by_place() - tried), 8)
        self.assertEqual(waits(), 0)
        self.assertEqual([site["days"] for site in self.index()["sites"]], [3, 3, 3])

    def test_a_photo_taken_back_is_compared_with_what_came_meanwhile(self):
        self.alone()
        (one, two), (three, four) = self.days(days=(1, 9))
        self.run_all()
        photo_sites.media.unregister(self.ws, [one], "car", "Not the car")
        self.photo(0, Shot(455, 440, 330, 20), "2026-04-02T10:00:00", place="hood")
        self.assertEqual(self.run_all()["by_place"], 3)
        photo_sites.media.unregister(self.ws, [one], "car", "It is the car", undo=True)
        out = self.run_all()
        self.assertEqual((out["made"], out["by_place"]), (1, 1))
        self.assertEqual(self.run_all()["made"], 0)

    def test_a_photo_moved_back_to_a_region_is_compared_with_what_came_there_meanwhile(self):
        self.alone()
        (one, two), (three, four) = self.days(days=(1, 9))
        self.run_all()

        def moved(here, there):
            """Move a photo, and say how many views wait to be compared then."""
            photo_regions.answer(self.ws, [one], here, None, "no")
            photo_regions.answer(self.ws, [one], there, None, "yes")
            return photo_auto.waiting(workspace.open_workspace(self.ws.root))["sites"]

        self.assertEqual((moved("hood", "roof"), moved("roof", "hood")), (0, 0), "it is alone there, and nothing came where it was")
        self.assertEqual(moved("hood", "roof"), 0)
        self.photo(0, Shot(455, 440, 330, 20), "2026-04-02T10:00:00", place="hood")
        self.assertEqual(self.run_all()["by_place"], 3)
        self.assertEqual(moved("roof", "hood"), 1)
        out = self.run_all()
        self.assertEqual((out["made"], out["by_place"], self.run_all()["made"]), (1, 1, 0))

    def test_a_run_that_is_stopped_goes_on_and_fits_nothing_twice(self):
        self.alone()
        self.days(days=(1, 5, 9, 13))
        real, asked = photo_fits.visual.fits, []

        def fits(paths, pairs, **more):
            asked.extend(frozenset((paths[a].name, paths[b].name)) for a, b in pairs)
            if len(asked) > 14:
                del asked[-len(pairs):]
                raise KeyboardInterrupt
            return real(paths, pairs, **more)

        with mock.patch.object(photo_fits, "FITTED", 3), mock.patch.object(photo_fits, "WORKERS", 1):
            self.assertRaises(KeyboardInterrupt, self.stopped, fits)
            kept = photo_fits.Kept(self.ws).tried_by_place()
            self.assertTrue(0 < len(kept) < 24)
            self.assertGreater(photo_auto.waiting(workspace.open_workspace(self.ws.root))["sites"], 0)
            out = self.run_all()
        self.assertEqual(out["by_place"], 24 - len(kept))
        self.assertEqual(len(photo_fits.Kept(self.ws).tried_by_place()), 24)

    def stopped(self, fits):
        with mock.patch.object(photo_fits.visual, "fits", fits):
            self.run_all()

    def test_a_pair_asked_for_in_another_way_is_a_pair_like_any_other_from_then_on(self):
        self.alone()
        self.days(days=(1, 9))
        self.run_all()
        kept = photo_fits.Kept(self.ws)
        some, tried = kept.found_by_place(), kept.tried_by_place()
        self.assertEqual((len(some), len(tried), len(kept.found())), (4, 4, 2))
        mock.patch.stopall()
        (pair, row), other = next(iter(some.items())), sorted(tried)[-1]
        with mock.patch.object(photo_fits.visual, "fits", side_effect=AssertionError("fitted again")):
            photo_fits.work_out(self.ws, [pair, other[::-1]])
        self.assertEqual((kept.found()[pair], pair in kept.tried(), other in kept.tried()), (row, True, True))
        self.assertFalse({pair, other} & (kept.tried_by_place() | kept.found_by_place().keys()))
        self.assertEqual(self.run_all()["by_place"], 0)

    def test_a_listing_with_nothing_changed_works_out_nothing_again_and_one_after_a_change_does(self):
        self.alone()
        (one, two), (three, four), (five, six) = self.days()
        self.run_all()
        other = [self.photo(1, Shot(450 + 12 * k, 450, 300 + 9 * k), f"2026-05-01T10:0{k}:00", place="roof") for k in range(2)]
        self.run_all()
        real, asked, named = photo_places.led, [], []

        def led(*a, **k):
            asked.append(1)
            return real(*a, **k)

        class Named(photo_places.Named):
            def __init__(self, *a):
                named.append(1)
                super().__init__(*a)

        def listed():
            """What is listed, how often it was worked out, and that it is what a process that knows nothing yet lists."""
            asked.clear(), named.clear()
            found = self.index()
            times = len(asked), len(named)
            for kept in (photo_sites._ADDED, photo_places._LEFT, photo_sites._FOUND, photo_sites._GRAPHS, photo_sites._REGIONS):
                kept.clear()
            self.assertEqual(json.dumps(self.index()), json.dumps(found))
            asked.clear(), named.clear()
            return found, times

        with mock.patch.object(photo_places, "led", led), mock.patch.object(photo_places, "Named", Named):
            before, _ = listed()
            again = self.index()
            self.assertEqual((asked, named), ([], []))
            for site in again["sites"]:
                site["views"].clear(), site["offers"].append({}), site["place"].clear(), site["window"].clear(), site["counts"].clear(), site["said_days"].update(x="out")
            self.assertEqual(json.dumps(self.index()), json.dumps(before), "what is done to one listing is not in the next")
            self.assertEqual((asked, named), ([], []))
            kept, was = photo_fits.Kept(self.ws), before

            def changed(what):
                nonlocal was
                found, (times, names) = listed()
                self.assertGreater(times, 0, what)
                self.assertNotEqual(json.dumps(found), json.dumps(was), what)
                was = found
                self.index()
                self.assertEqual((asked, named), ([], []), f"and not again after {what}")
                return found, names

            some = kept.found_by_place()
            one_of = next(iter(some))[0]
            with contextlib.closing(kept._open()) as con, con:
                con.execute("delete from fits_by_place where first = ? or second = ?", (one_of, one_of))
            changed("fewer fits by place")
            kept.add_by_place([(*pair, json.dumps(row)) for pair, row in some.items() if one_of in pair])
            changed("new fits by place")
            photo_sites.answer(self.ws, [three + "#image"], "apart", next(site["anchor"] for site in was["sites"] if site["anchor"].startswith((five, six))))
            changed("a view a person parted")
            photo_sites.answer(self.ws, [other[0] + "#image"], "same", next(site["anchor"] for site in was["sites"] if site["anchor"].startswith((one, two))))
            changed("two sites a person joined")
            photo_sites.window(self.ws, was["sites"][0]["anchor"], [0.3, 0.3, 0.3, 0.3])
            changed("a window a person set")
            photo_regions.answer(self.ws, [five, six], "roof", None, "yes")
            _, names = changed("another place")
            self.assertEqual(names, 1, "and what waits for its place is asked anew")
            self.assertGreater(was["readings"]["by_place"], 0)

    def test_what_is_asked_of_many_sites_lists_them_once(self):
        self.alone()
        self.days()
        self.run_all()
        ws, real, listed = workspace.open_workspace(self.ws.root), photo_sites._index, []
        sites = self.index()["sites"]
        self.assertGreater(len(sites), 2)

        def index(*a):
            listed.append(1)
            return real(*a)

        with mock.patch.object(photo_sites, "_index", index), mock.patch.object(photo_frames.Kept, "days", lambda self: {"site-of-clips": {}}):
            self.assertEqual(json.dumps(photo_sites.all_shown(ws)), json.dumps(sites))
            self.assertEqual(listed, [], "the listing before it serves")
            for asked in (lambda: [photo_frames.mark(ws, site) for site in sites], lambda: [photo_lapse._filed(ws, site) for site in sites], lambda: photo_lapse.waiting(ws, sites)):
                photo_sites._SHOWN.clear()
                asked()
                self.assertEqual(len(listed), 1)
                listed.clear()

    def test_what_is_read_anew_is_compared_anew(self):
        self.alone()
        self.days(days=(1, 9))
        self.run_all()
        kept = photo_fits.Kept(self.ws)
        one = next(iter(kept.tried_by_place()))[0]
        kept.tell_glass([one])
        self.assertFalse(any(one in pair for pair in kept.tried_by_place() | kept.found_by_place().keys()))
        self.assertEqual((len(kept.tried_by_place()), len(kept.compared())), (2, 3))
        with mock.patch.object(photo_fits, "METHOD", "another"):
            self.assertEqual((photo_fits.Kept(self.ws).tried_by_place(), photo_fits.Kept(self.ws).compared()), (set(), {}))

    def test_asking_what_waits_reads_no_fits(self):
        self.alone()
        self.days(days=(1, 9))
        self.run_all()
        photo_regions.answer(self.ws, [self.photo(0, Shot(455, 440, 330, 20), "2026-04-02T10:00:00")], "hood", None, "yes")
        ws, views = workspace.open_workspace(self.ws.root), self.views()
        state = photo_sites.media._state(ws)
        metas, _ = photo_regions.visible(ws, state)
        cards = photo_sites._regions(ws, metas, state)[0]
        kept = photo_fits.Kept(ws)
        with contextlib.closing(kept._open()) as con, con:
            key = next(row["pixels"] for row in views.values() if row["pixels"] not in kept.views())
            con.execute("insert into views select ?, marks, width, height, sharp, subject, problem from views limit 1", (key,))
        with mock.patch.multiple(photo_fits.Kept, **{name: mock.Mock(side_effect=AssertionError(name)) for name in ("found", "tried", "found_by_place", "tried_by_place")}):
            self.assertEqual(len(photo_places.waiting(ws, views, cards, metas, kept)), 1)

    def test_a_command_that_changes_a_place_starts_a_run_where_something_waits(self):
        self.alone()
        self.days(days=(1, 9))
        photo_auto.finish(self.ws)
        late = [self.photo(0, Shot(455, 440, 330, 20 + n), f"2026-04-0{n}T10:00:00") for n in (2, 3)]
        photo_auto.finish(self.ws)

        def said(*argv):
            text = io.StringIO()
            with mock.patch.object(program, "RUNS", True), mock.patch.object(photo_auto, "start", return_value=True) as start, contextlib.redirect_stdout(text):
                self.assertEqual(cli.main(["media", *argv, "--why", "Seen", "-w", str(self.ws.root)]), 0)
            return start.call_args_list, "in the background" in text.getvalue()

        with mock.patch.dict(os.environ, {"COLLATOR_AUTO": "1"}):
            self.assertEqual(said("place", late[0], "--region", "hood", "--no-auto"), ([], False))
            self.assertEqual(said("place", late[1], "--region", "hood"), ([mock.call(mock.ANY, clips=False)], True))
            line = photo_auto.line(self.ws)
            self.assertEqual((line["waiting"], line["by_place"], photo_auto.waiting(self.ws)["sites"]), (2, 2, 2))
            self.assertIn("2 photo(s) and clip still(s) to compare with others of their region", line["say"])
            self.assertNotIn("not prepared yet", line["say"])
            self.assertIn("0 photo(s) and clip(s) not lined up, 2 photo(s) and clip still(s) to compare with others of their region", self.said("auto", "--status"))
            self.assertIn("2 photo(s) and clip still(s) to compare with others of their region. To compare them", self.said("sites"))
            self.assertNotIn("Read for this so far", self.said("sites"))
            photo_auto.finish(self.ws)
            self.assertEqual((photo_auto.waiting(self.ws)["sites"], photo_auto.by_place(self.ws)), (0, 0))
            self.assertNotIn("to compare with others", self.said("sites") + self.said("auto", "--status"))
            self.assertEqual(said("place", late[1], "--region", "hood"), ([], False), "it stood so already")
            self.assertEqual(said("unregister", late[1], "--subject", "car"), ([], False))
            photo_auto.finish(self.ws)
            later = self.photo(0, Shot(445, 455, 310, 14), "2026-04-09T10:00:00", place="hood")
            photo_auto.finish(self.ws)
            self.assertEqual(said("unregister", late[1], "--undo", "--subject", "car"), ([mock.call(mock.ANY, clips=False)], True), f"and is compared with {later}")
        with mock.patch.dict(os.environ, {"COLLATOR_AUTO": "0"}):
            self.assertEqual(said("place", late[0], "--region", "roof"), ([], False))

    def test_a_person_takes_out_for_good_what_its_place_added(self):
        self.alone()
        (one, two), (three, four) = self.days(days=(1, 9))
        self.run_all()
        site = next(site for site in self.index()["sites"] if site["anchor"].startswith((one, two)))
        photo_sites.answer(self.ws, [three + "#image"], "apart", site["anchor"])
        self.run_all()
        after = next(now for now in self.index()["sites"] if now["id"] == site["id"])
        self.assertNotIn(three, {row["source"] for row in after["views"]})
        self.assertIn(four, {row["source"] for row in after["views"]})

    def test_views_in_no_site_make_one_of_their_own(self):
        self.alone()
        one, two = self.photo(0, Shot(450, 450, 300), "2026-03-01T10:00:00", place="hood"), self.photo(0, Shot(470, 440, 340, 25), "2026-03-09T10:00:00", place="hood")
        self.run_all()
        found = self.index()
        self.assertEqual(self.held(found), [sorted((one, two))])
        site = found["sites"][0]
        self.assertEqual((site["days"], site["place"]["region"], [bool(row["fit"]) for row in site["views"]]), (2, "hood", [True, True]))
        self.assertEqual([found["counts"][key] for key in ("in_sites", "by_place", "sites_by_place")], [2, 0, 1])
        self.assertTrue(site["by_place"])
        self.assertIn("Found through their region: 0 view(s) added to sites, and 1 site(s) made of such views.", self.said("sites"))
        self.assertIn("It is made of views that were compared because they are placed in one region.", self.said("site", site["id"]))
        photo_lapse.catch_up(workspace.open_workspace(self.ws.root))
        self.assertEqual(sum(len(s["pictures"]) for s in [photo_lapse.of(self.ws, site)] if s), 2)

    def test_what_a_reader_may_not_see_is_named_to_nobody(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.alone()
        self.days(days=(1, 9))
        closed = [self.photo(0, Shot(455, 440, 330, 20), f"2026-04-02T10:0{k}:00", place="hood", fences=["health"]) for k in range(2)]
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(self.run_all()["by_place"], 4)
            self.assertEqual(self.run_all()["made"], 0)
            shown = self.index()
            self.assertFalse(any(sid in json.dumps(shown) for sid in closed))
            told = self.said("sites"), self.said("sites", "--json"), self.said("site", shown["sites"][0]["id"])
            self.assertIn("Found through their region: 4 view(s)", told[0])
        out = self.run_all()
        self.assertEqual(out["by_place"], 8)
        self.assertEqual([site["days"] for site in self.index()["sites"]], [3, 3, 3])
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(self.run_all()["by_place"], 0)
            self.assertFalse(any(sid in json.dumps(self.index()) for sid in closed))
            self.assertEqual((self.said("sites"), self.said("sites", "--json"), self.said("site", shown["sites"][0]["id"])), told, "what the closed ones added is counted nowhere")


if __name__ == "__main__":
    unittest.main()
