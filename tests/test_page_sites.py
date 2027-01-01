"""Sites on the page and in the commands, over a made-up engine: what is listed, a person's answers and their undo, the
pictures' addresses, and what a fence keeps back."""
import concurrent.futures
import contextlib
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from unittest import mock

from collator import CollatorError, addons, cli, cli_media, clip_stills, media, page, page_sites, photo_auto, photo_fits, photo_regions, photo_sites, region_maps, workspace
from _helpers import TempCache
from test_media import clip, picture
from test_photo_regions import PARTS


class Engine:
    """Sites as the engine gives them, from groups of views kept here: the first of a group is what the others lie over."""

    def __init__(self, groups, places=None, offers=None):
        self.groups, self.places, self.offers = [list(g) for g in groups], places or {}, offers or {}
        self.answers, self.fits, self.windows, self.calls, self.asked = {}, {}, {}, [], 0
        self.also, self.conflicts = {}, ()

    def index(self, ws, metas=None, state=None):
        self.asked += 1
        state = media._state(ws) if state is None else state
        metas, sites = photo_regions.visible(ws, state)[0] if metas is None else metas, []
        for n, group in enumerate(self.groups):
            views = [v for v in group if v.split("#")[0] in metas and self.answers.get((v, group[0])) != "apart"]
            views += [v for (v, anchor), said in self.answers.items() if said == "same" and anchor in views and v not in views]
            if len(views) < 2:
                continue
            region = self.places.get(n)
            rows = []
            for view in views:
                sid, ms = photo_fits.parse_view(view)
                when = state[sid]["capture"]["captured_at"]
                fit = {"a": [1, 0], "b": [0, 0], "mirror": False, "turn": 0.0, "scale": 1.0, "points": 12, "by_chance": .001, "sure": .9, "basis": "marks", "aspects": [1.0, 1.0], **(self.fits.get(view) or {})}
                rows.append({"view": view, "source": sid, "at_ms": ms, "kind": "still" if ms is not None else "photo", "when": when, "day": when and when[:10],
                             "fit": None if view in self.fits and self.fits[view] is None else fit, "joined": "fit", "core": True, "covers": 1.0, "sharp": .5, "repeats": None, "best_of_day": False})
            rows.sort(key=lambda v: (v["when"] is None, v["when"] or "", v["view"]))
            days = sorted({v["day"] for v in rows if v["day"]})
            kinds = Counter(v["kind"] for v in rows)
            on_days = photo_sites._day_words(state)
            out_frames = photo_sites._frames_out(on_days, rows)
            sites.append({"id": f"site-{n:012x}", "number": n + 1, "also": self.also.get(n, []), "map": "garage", "subject": "S01", "kind": "photo", "anchor": views[0], "views": rows,
                          "said_days": photo_sites._days_said(on_days, rows), **({"out_frames": out_frames} if out_frames else {}),
                          "place": {"region": region, "side": None, "basis": "label" if region else None, "name": region and region.title(), **({"conflict": ["Door", "Roof"]} if n in self.conflicts else {})}, "name": region.title() if region else f"Site {n + 1}",
                          "window": {"close": self.windows.get(views[0], [.25, .25, .25, .5]), "wide": [0, 0, .5, 1], "set_by": "person" if views[0] in self.windows else "reading"},
                          "days": len(days), "first": days[0] if days else None, "last": days[-1] if days else None,
                          "counts": {**{k: kinds.get(k, 0) for k in ("photo", "close", "still")}, "lined_up": sum(bool(v["fit"]) for v in rows)}, "goes_with": [], "offers": self.offers.get(n, [])})
        held = sum(len(s["views"]) for s in sites)
        return {"sites": sites, "loose": [], "counts": {"views": held, "in_sites": held, "lined_up": held, "sites": len(sites), "placed_sites": sum(bool(s["place"]["region"]) for s in sites)},
                "readings": {"done": 3, "of": 5}}

    def answer(self, ws, views, said, anchor, why=None, by=None):
        self.calls.append(("answer", views, said, anchor, why))
        undo = [{"views": [view], "said": self.answers.get((view, anchor)), "anchor": anchor} for view in views]
        for view in views:
            self.answers.pop((view, anchor), None) if said is None else self.answers.__setitem__((view, anchor), said)
        return {"undo": undo}

    def fitted(self, ws, view, anchor, pairs=None, quarter=None, why=None, by=None):
        self.calls.append(("fit", view, anchor, pairs, quarter, why))
        was = self.fits.pop(view, None)
        if pairs or quarter:
            self.fits[view] = {"turn": 90.0 * (quarter or 0), "basis": "person", "points": 0, "pairs": pairs}
        return {"undo": [{"view": view, "anchor": anchor, "pairs": was and was.get("pairs"), "quarter": None}]}

    def window(self, ws, anchor, box=None, level="close", why=None, by=None):
        self.calls.append(("window", anchor, box, level, why))
        was = self.windows.pop(anchor, None)
        if box:
            self.windows[anchor] = box
        return {"undo": [{"anchor": anchor, "box": was, "level": level}]}

    def picture(self, ws, view, meta, fit, window, side):
        self.calls.append(("picture", view, meta["id"], bool(fit), window, side))
        return b"\xff\xd8 a made-up picture"

    def patch(self, case):
        for module, name in ((photo_sites, "index"), (photo_sites, "answer"), (photo_sites, "fitted"), (photo_sites, "window"), (photo_fits, "picture")):
            patched = mock.patch.object(module, name, getattr(self, name))
            patched.start()
            case.addCleanup(patched.stop)
        return self


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(list(argv))
    return code, out.getvalue()


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class SitesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__)
        self.root = Path(self.tmp.name)
        workspace.init(self.root / "ws", "basic")
        workspace.set_fence_policy(self.root / "ws", "private", ["ai"])
        self.ws = workspace.open_workspace(self.root / "ws")
        self.ids = [self.add(n, when) for n, when in enumerate(("2026-01-02T09:00:00", "2026-01-02T10:00:00", "2026-02-03T09:00:00", "2026-03-04T09:00:00", "2026-03-05T09:00:00", None))]
        self.views = [sid + "#image" for sid in self.ids]
        self.engine = Engine([self.views[:3], self.views[3:]], {0: "door", 1: "door"}, {0: [{"site": "site-000000000001", "sure": .7}]}).patch(self)

    def add(self, n, when, **more):
        path = picture(self.root / f"p{n}.png", (20 + n * 7, 40, 60))
        return media.add(self.ws, [path], "S01", captured_at=when, text="skip", **more)["captures"][0]["source_id"]

    def test_a_mistake_leaves_an_open_site_and_its_days_until_restored(self):
        from collator import page_regions

        sid = self.ids[2]
        first = page_sites._index(self.ws, False)["sites"][0]
        self.assertIn(sid, [v["source"] for v in first["views"]])
        page_regions.mistakes(self.ws, {"ids": [sid], "hidden": True})
        now = page_sites._index(self.ws, False)
        self.assertEqual([v["source"] for v in now["sites"][0]["views"]], self.ids[:2])
        self.assertNotIn(sid, json.dumps(page_sites.listing(self.ws, kept=True)["every"]))
        page_regions.mistakes(self.ws, {"ids": [sid], "hidden": False})
        self.assertEqual(page_sites._index(self.ws, False)["sites"][0], first)

    def test_a_listing_names_each_site_its_span_and_its_first_and_latest_picture(self):
        with mock.patch.object(photo_sites, "in_background", return_value={"running": True, "done": 0, "of": 2}) as begun:
            got = page_sites.listing(self.ws)
        self.assertEqual([(s["id"], s["name"], s["number"], s["days"], s["first"], s["last"]) for s in got["sites"]],
                         [("site-000000000000", "Door", 1, 2, "2026-01-02", "2026-02-03"), ("site-000000000001", "Door", 2, 2, "2026-03-04", "2026-03-05")])
        self.assertEqual([c["view"] for c in got["sites"][0]["covers"]], [self.views[0], self.views[2]])
        self.assertEqual([c["view"] for c in got["sites"][1]["covers"]], self.views[3:5], "an undated picture stands for no day")
        self.assertEqual(got["sites"][0]["sources"], self.ids[:3])
        self.assertNotIn("views", got["sites"][0])
        self.assertEqual((got["run"]["running"], begun.call_args[0][1]), (True, 2), "the pictures not read yet are read in the background")
        json.dumps(got)

    def test_a_site_of_microscope_images_goes_by_the_words_they_were_registered_with(self):
        words, plain = dict(zip(self.ids, ("lens", "lens", "microscope"))), self.engine.index

        def index(ws, metas=None, state=None):
            found = plain(ws, metas, state)
            site = found["sites"][0]
            site["kind"], site["counts"] = "close", {**site["counts"], "photo": 0, "close": 3}
            for view in site["views"]:
                view["kind"] = "close"
            return found

        with mock.patch.object(addons, "modalities", return_value={**{kind: kind for kind in addons.KINDS}, "lens": "microscope"}):
            for n, (sid, word) in enumerate(words.items()):
                media.add(self.ws, [self.root / f"p{n}.png"], "S01", modality=word, text="skip")
            with mock.patch.object(photo_sites, "index", index):
                close, photos = page_sites.listing(self.ws)["sites"]
                self.assertEqual((close["modalities"], "modalities" in photos), ({"lens": 2, "microscope": 1}, False))
                self.assertEqual({v["source"]: v["modality"] for v in page_sites.one(self.ws, close["id"])["views"]}, words)
                self.assertNotIn("modality", page_sites.one(self.ws, photos["id"])["views"][0])
                self.assertIn("2 lens image(s), 1 microscope image(s)", run("media", "sites", "-w", str(self.ws.root))[1])
                media.add(self.ws, [self.root / "p0.png"], "S01", modality="microscope", text="skip", why="said again")
                self.assertEqual(page_sites.listing(self.ws)["sites"][0]["modalities"], {"microscope": 2, "lens": 1})

    def test_site_cards_count_dated_lined_up_clip_days_without_opening_the_passes(self):
        a, b, c, d, _, undated = [sid + "#frame:0" for sid in self.ids]
        self.engine.groups = [[a, b, c, d, undated], self.views[:3]]
        self.engine.fits[d] = None
        with mock.patch.object(photo_sites, "in_background", return_value={"running": True}), mock.patch("collator.page_frames.brief") as opened:
            rows = page_sites.listing(self.ws)["sites"]
        opened.assert_not_called()
        self.assertEqual([s["clip_days"] for s in rows], [2, 0])

    def test_an_open_site_follows_the_readings_made_after_the_last_listing(self):
        site, store = "site-000000000000", photo_fits.Kept(self.ws)
        self.engine.groups[0] = []
        with self.assertRaises(CollatorError):
            page_sites.one(self.ws, site)
        self.assertFalse(store.path.exists())
        self.engine.groups[0] = self.views[:3]
        store.settle(["first"])
        self.assertEqual(len(page_sites.one(self.ws, site)["views"]), 3)
        with contextlib.closing(store._open()):
            page_sites.one(self.ws, site)
            asked = self.engine.asked
            with mock.patch.object(photo_fits.Kept, "_open", side_effect=AssertionError("opened the database")):
                page_sites.picture(self.ws, site, "close", self.ids[2], side=240)
                self.assertEqual(self.engine.asked, asked)
            self.engine.groups[0].pop()
            store.settle(["another"])
            with self.assertRaises(CollatorError):
                page_sites.picture(self.ws, site, "close", self.ids[2], side=240)
            self.assertEqual(len(page_sites.one(self.ws, site)["views"]), 2)
        self.engine.groups[0] = []
        store.path.unlink()
        with self.assertRaises(CollatorError):
            page_sites.one(self.ws, site)

    def test_the_run_after_intake_is_followed_and_what_is_on_file_is_shown(self):
        now = {"running": True, "done": 4, "of": 6, "step": "sites", "waits": False, "doing": "lining photos and clips up"}
        with mock.patch.object(photo_auto, "ahead", return_value=now) as asked, mock.patch.object(photo_sites, "in_background") as begun:
            got = page_sites.listing(self.ws)
            self.assertEqual((len(got["sites"]), got["run"], page_sites.progress(self.ws)), (2, now, now))
            self.assertEqual(({call.args[1] for call in asked.call_args_list}, begun.called), ({"sites"}, False), "a second run would only be refused")
            own = {"running": True, "done": 1, "of": 2}
            with mock.patch.object(photo_sites, "progress", return_value=own):
                self.assertEqual(page_sites.progress(self.ws), own)

    def test_an_offer_says_how_many_pairs_of_pictures_show_it(self):
        shown = {"site": "site-000000000001", "sure": .95, "shown_by": {"pairs": 6, "days": 4}}
        self.engine.offers[0] = [shown, {"site": "site-000000000002", "sure": .4}]
        self.assertEqual(page_sites.listing(self.ws)["sites"][0]["offers"], self.engine.offers[0])
        self.assertEqual(page_sites.one(self.ws, "site-000000000000")["offers"][0], shown)

    def test_what_was_found_through_its_region_and_what_waits_for_that_is_told_apart(self):
        plain = page_sites.listing(self.ws)
        self.assertNotIn("by_place", json.dumps(plain), "nothing is said of it where nothing was found so")
        engine = self.engine.index

        def index(ws, metas=None, state=None):
            found = engine(ws, metas, state)
            found["sites"][0]["views"][1]["by_place"] = True
            found["sites"][0]["counts"]["by_place"], found["sites"][1]["counts"]["by_place"], found["sites"][1]["by_place"] = 1, 0, True
            found["counts"].update(by_place=1, sites_by_place=1)
            found["readings"] = {"done": 3, "of": 9, "clips": 1, "by_place": 4}
            return found

        with mock.patch.object(photo_sites, "index", index), mock.patch.object(photo_sites, "in_background", return_value={"running": True, "done": 0, "of": 5}) as begun:
            got, one = page_sites.listing(self.ws), page_sites.one(self.ws, "site-000000000000")
        self.assertEqual([(s.get("by_place"), s["counts"]["by_place"]) for s in got["sites"]], [(None, 1), (True, 0)])
        self.assertEqual([view.get("by_place") for view in one["views"]], [None, True, None])
        self.assertEqual((got["counts"]["by_place"], got["counts"]["sites_by_place"]), (1, 1))
        self.assertEqual(got["readings"], {"done": 3, "of": 8, "by_place": 4})
        self.assertEqual(begun.call_args[0][1], 5, "those that wait for their region are missing as the others are")

    def test_a_site_joined_to_another_still_opens_it(self):
        self.engine.also[0] = ["site-0000000000aa"]
        row = page_sites.listing(self.ws)["sites"][0]
        self.assertEqual(row["also"], ["site-0000000000aa"])
        self.assertEqual(page_sites.one(self.ws, "site-0000000000aa"), page_sites.one(self.ws, row["id"]))
        back = page_sites.answer(self.ws, {"views": [self.views[1]], "said": "apart", "anchor": self.views[0], "site": "site-0000000000aa"})
        self.assertEqual(back["site"], row["id"])

    def test_sites_in_one_place_are_numbered_as_they_were_found(self):
        self.engine.groups.reverse()
        got = page_sites.listing(self.ws)["sites"]
        self.assertEqual([(s["first"], s["number"]) for s in got], [("2026-03-04", 1), ("2026-01-02", 2)], "an earlier picture found later renumbers nothing")
        self.engine.places, self.engine.conflicts = {0: "door"}, (1,)
        got = page_sites.listing(self.ws)["sites"]
        self.assertEqual([(s["name"], s["number"], s["place"].get("conflict")) for s in got], [("Door", None, None), ("Site 2", None, ["Door", "Roof"])])

    def test_a_picture_that_is_not_lined_up_stands_for_no_day(self):
        self.engine.fits[self.views[2]] = None
        site = page_sites.listing(self.ws)["sites"][0]
        self.assertEqual([c["view"] for c in site["covers"]], [self.views[0]])
        self.assertIsNone(page_sites.one(self.ws, site["id"])["views"][2]["fit"])

    def test_pictures_asked_for_at_once_work_the_sites_out_once(self):
        index, asked = self.engine.index, []

        def slow(*args):
            asked.append(args[0].root)
            time.sleep(.2)
            return index(*args)

        with mock.patch.object(photo_sites, "index", slow), concurrent.futures.ThreadPoolExecutor(6) as pool:
            got = list(pool.map(lambda n: page_sites.picture(self.ws, "site-000000000000", "close", self.ids[n % 2], None, 240), range(6)))
        self.assertEqual((len(got), asked.count(self.ws.root)), (6, 1))

    def test_a_site_with_no_dated_picture_still_has_one_to_show(self):
        rows = [{"view": str(n), "day": None, "fit": {"points": 9}, "best_of_day": False, "covers": 1.0, "sharp": sharp} for n, sharp in enumerate((.2, .9))]
        self.assertEqual([v["view"] for v in page_sites.days({"anchor": "0", "views": rows})], ["1"])

    def test_the_best_of_a_day_stands_for_it(self):
        rows = [{"view": str(n), "day": "2026-01-02", "fit": {}, "best_of_day": best, "covers": covers, "sharp": sharp}
                for n, (best, covers, sharp) in enumerate(((False, 1.0, .9), (True, .5, .1), (False, 1.0, None)))]
        for row in rows:
            row["fit"] = {"points": 9}
        self.assertEqual([v["view"] for v in page_sites.days({"anchor": "x", "views": rows})], ["1"])
        rows[1]["best_of_day"] = False
        self.assertEqual([v["view"] for v in page_sites.days({"anchor": "x", "views": rows})], ["0"])

    def test_opening_a_site_does_not_work_them_all_out_again_until_something_changes(self):
        page_sites.listing(self.ws)
        for _ in range(3):
            page_sites.one(self.ws, "site-000000000001")
        self.assertEqual(self.engine.asked, 1)
        self.add(9, "2026-04-04T09:00:00")
        page_sites.one(self.ws, "site-000000000001")
        self.assertEqual(self.engine.asked, 2)
        with self.assertRaisesRegex(CollatorError, "no longer there"):
            page_sites.one(self.ws, "site-0000000000ff")

    def test_every_answer_comes_back_with_the_steps_that_undo_it(self):
        def state():
            return json.dumps([self.engine.answers.copy().__repr__(), self.engine.fits.__repr__(), self.engine.windows.__repr__(), page_sites.one(self.ws, "site-000000000000")], sort_keys=True)

        act = {"answer": page_sites.answer, "fit": page_sites.fit, "window": page_sites.window}
        a, b, c = self.views[:3]
        site = {"site": "site-000000000000"}
        for kind, body in (("answer", {"views": [b], "said": "apart", "anchor": a}), ("answer", {"views": [self.views[3]], "said": "same", "anchor": a}),
                           ("fit", {"view": c, "anchor": a, "quarter": -1}), ("fit", {"view": c, "anchor": a, "pairs": [[[.1, .1], [.2, .2]], [[.9, .5], [.8, .6]]]}),
                           ("window", {"anchor": a, "box": [.1, .1, .4, .6], "level": "close"})):
            with self.subTest(kind=kind, body=body):
                before = state()
                back = act[kind](self.ws, {**body, **site})
                self.assertEqual(back["site"], "site-000000000000")
                self.assertNotEqual(state(), before)
                for step in back["undo"]:
                    self.assertEqual(step["to"], "/api/sites/" + kind)
                    act[kind](self.ws, {**step["body"], **site})
                self.assertEqual(state(), before)
        self.assertTrue(all(call[-1] for call in self.engine.calls if call[0] != "picture"), "each with its reason for the log")

    def test_a_site_left_with_too_few_pictures_is_said_to_be_gone(self):
        self.assertEqual(page_sites.answer(self.ws, {"views": [self.views[1]], "said": "apart", "anchor": self.views[0], "site": "site-000000000000"})["site"], "site-000000000000")
        back = page_sites.answer(self.ws, {"views": [self.views[2]], "said": "apart", "anchor": self.views[0], "site": "site-000000000000"})
        self.assertIsNone(back["site"])
        self.assertIsNone(page_sites.answer(self.ws, {**back["undo"][0]["body"], "more": True})["site"], "with more steps to come, no site is looked for")

    def test_what_is_not_an_answer_is_refused_before_the_engine_hears_of_it(self):
        a, b = self.views[:2]
        for act, body in ((page_sites.answer, {"views": [b], "said": "maybe", "anchor": a}), (page_sites.answer, {"views": [], "said": "same", "anchor": a}),
                          (page_sites.answer, {"views": [a], "said": "same", "anchor": a}), (page_sites.answer, {"views": [b], "said": "same", "anchor": None}),
                          (page_sites.answer, {"views": ["../x#image"], "said": "same", "anchor": a}), (page_sites.answer, {"views": [self.ids[1] + "#frame:20"], "said": "same", "anchor": a}),
                          (page_sites.fit, {"view": b, "anchor": a, "quarter": 1.5}), (page_sites.fit, {"view": b, "anchor": a, "quarter": True}), (page_sites.fit, {"view": b, "anchor": a, "pairs": [[[0, 0], [0, 0]]]}),
                          (page_sites.fit, {"view": b, "anchor": a, "pairs": [[[0, 0], [0, 0]], [[0, float("nan")], [1, 1]]]}),
                          (page_sites.window, {"anchor": a, "box": [.5, .5, .6, .2]}), (page_sites.window, {"anchor": a, "box": [.5, .5, 0, .2]}), (page_sites.window, {"anchor": a, "box": [.1, .1, .2, .2], "level": "near"})):
            with self.subTest(body=body), self.assertRaises(CollatorError):
                act(self.ws, body)
        self.assertEqual(self.engine.calls, [])

    def test_the_page_serves_sites_and_holds_back_what_a_fence_does(self):
        held = self.add(20, "2026-05-05T09:00:00", fences=["private"])
        self.engine.groups[0].append(held + "#image")
        server, url = page.start(page.App(self.ws))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base, _, token = url.partition("/?t=")

        def ask(path, body=None, key=token):
            data = None if body is None else json.dumps(body).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, data, {"X-Collator-Token": key, "Content-Type": "application/json"})) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, e.read()

        site, (first, second) = "site-000000000000", self.ids[:2]
        for path in ("/api/sites", f"/api/sites/site?id={site}", "/api/sites/progress"):
            self.assertEqual(ask(path, key="nope")[0], 403)
            self.assertEqual(ask(path)[0], 200)
        self.assertNotIn(held.encode(), ask("/api/sites")[1] + ask(f"/api/sites/site?id={site}")[1])
        self.assertIn(held.encode(), ask(f"/api/sites/site?id={site}&fenced=1")[1])
        shown = f"/views/{site}-close-{first}?t={token}&side=240"
        self.assertEqual(ask(shown), (200, b"\xff\xd8 a made-up picture"))
        self.assertEqual(self.engine.calls[-1], ("picture", first + "#image", first, True, [.25, .25, .25, .5], 240))
        asked = self.engine.asked
        self.assertEqual(ask(shown)[0], 200)
        self.assertEqual(self.engine.asked, asked, "the sites are not worked out for each picture")
        self.assertEqual(ask(shown.replace(token, "nope"))[0], 403)
        for path in (f"/views/{site}-close-{held}?t={token}&side=240", f"/views/{site}-near-{first}?t={token}&side=240", f"/views/{site}-close-{first}?t={token}&side=999", f"/views/{site}-close-{first}?t={token}",
                     f"/views/thumb-{first}-100?t={token}"):
            self.assertEqual(ask(path)[0], 404, path)
        self.assertEqual(ask(f"/views/{site}-close-{held}?t={token}&side=240&fenced=1")[0], 200)
        said = {"views": [second + "#image"], "said": "apart", "anchor": first + "#image", "site": site}
        self.assertEqual(json.loads(ask("/api/sites/answer", said)[1])["site"], site)
        self.assertEqual(ask("/api/sites/fit", {"view": second + "#image", "anchor": first + "#image", "quarter": 1})[0], 200)
        self.assertEqual(ask("/api/sites/window", {"anchor": first + "#image", "box": None})[0], 200)
        calls = len(self.engine.calls)
        self.assertNotEqual(ask("/api/sites/answer", {**said, "views": [held + "#image"]})[0], 200)
        self.assertEqual(len(self.engine.calls), calls)

    def test_the_commands_list_sites_and_take_a_persons_word(self):
        w = ["-w", str(self.ws.root)]
        code, out = run("media", "sites", *w)
        self.assertEqual(code, 0, out)
        self.assertIn("site-000000000000  Door  S01  2 day(s), 2026-01-02 to 2026-02-03: 3 photo(s); it may be the same place as site-000000000001", out)
        self.assertIn("Read for this so far: 3 of 5.", out)
        self.assertEqual(json.loads(run("media", "sites", "--subject", "nobody", "--json", *w)[1])["sites"], [])
        code, out = run("media", "site", "site-000000000000", *w)
        self.assertIn("the reference", out)
        self.assertIn("lined up on 12 mark(s), sure 0.90", out)
        self.assertEqual(json.loads(run("media", "site", "site-000000000000", "--json", *w)[1])["anchor"], self.views[0])
        self.assertIn("  Placed: from a model's label.\n", out)
        self.assertTrue(all(words in page_sites.JS for words in cli_media.PLACED.values()), "the page says it in the same words")
        self.engine.places, self.engine.conflicts = {1: "door"}, (0,)
        self.assertIn("  Its pictures are placed in different regions: Door, Roof.\n", run("media", "site", "site-000000000000", *w)[1])
        self.assertEqual(run("media", "site", "site-0000000000ff", *w)[0], 2)
        self.assertEqual(run("media", "apart", self.ids[1], "--site", "site-000000000000", "--why", "another door", *w), (0, "1 photo(s) said not to show that place.\n"))
        self.assertEqual(self.engine.calls[-1], ("answer", [self.views[1]], "apart", self.views[0], "another door"))
        self.assertEqual(run("media", "same", self.ids[3], "--site", self.ids[0], "--undo", "--why", "a slip", *w)[0], 0)
        self.assertEqual(self.engine.calls[-1], ("answer", [self.views[3]], None, self.views[0], "a slip"))
        self.assertEqual(run("media", "same", "a photo", "--site", self.ids[0], "--why", "a slip", *w)[0], 2)
        with mock.patch.object(photo_sites, "catch_up", return_value={"made": 2}) as made:
            self.assertEqual(json.loads(run("media", "sites", "--prepare", "--json", *w)[1])["prepared"], {"made": 2})
        made.assert_called_once()
        with mock.patch.object(photo_sites, "evaluate", return_value={"sittings": {"same_site": 1200, "of": 1300}}):
            self.assertIn("same site: 1,200", run("media", "sites", "--evaluate", *w)[1])

    def test_a_view_placed_by_its_own_window_is_never_said_to_be_lined_up(self):
        for view in self.views[1:3]:
            self.engine.fits[view] = {"basis": "window", "points": 0, "sure": 0}
        index = self.engine.index

        def counted(*args):
            found = index(*args)
            for site in found["sites"]:
                site["counts"]["by_window"] = sum(v["fit"]["basis"] == "window" for v in site["views"])
            found["sites"][0]["views"][2]["repeats"] = self.views[0]
            return found

        with mock.patch.object(photo_sites, "index", counted):
            out = run("media", "site", "site-000000000000", "-w", str(self.ws.root))[1]
            self.assertIn("in one, 4 lined up, 2 placed by their own site's window.", run("media", "sites", "-w", str(self.ws.root))[1])
            row = page_sites.listing(self.ws)["sites"][0]
        self.assertEqual(out.count("placed by its own site's window, not lined up by the pictures"), 2)
        self.assertNotIn("0 mark", out)
        self.assertIn("Not lined up by the pictures: 2. On the page, Line up… or a turn fixes one.", out)
        self.assertIn(f"; the same picture as {self.views[0]}", out)
        self.assertEqual((row["counts"]["by_window"], len(row["covers"])), (2, 2), "it still stands for its day")

    def test_a_site_whose_label_was_narrowed_says_so_unless_a_label_names_the_part(self):
        chart = region_maps.Map(PARTS, {"side": {"values": ["left", "right"]}})
        wide = {"region": "door", "side": None, "basis": "label", "narrowed": {"basis": "seen", "from": "car", "sure": .97}}
        cards = {sid: {"map": "garage", "subject": "S01", "kind": "photo", "apart": None, "places": [wide]} for sid in self.ids}
        with mock.patch.object(photo_sites, "_regions", lambda ws, metas, state: (cards, {})), mock.patch.object(region_maps, "installed", lambda ws, from_log=False: {"garage": chart}):
            self.assertEqual(page_sites.listing(self.ws)["sites"][0]["place"]["narrowed"]["from"], "car")
            self.assertIn("  Placed: from a model's label, which says Car, narrowed to this part by a local model's reading of the picture.\n", run("media", "site", "site-000000000000", "-w", str(self.ws.root))[1])
            cards[self.ids[1]]["places"] = [{"region": "door", "side": None, "basis": "label"}]
            self.assertNotIn("narrowed", page_sites.listing(self.ws)["sites"][0]["place"])

    def test_the_commands_open_a_site_by_the_id_of_one_joined_to_it(self):
        self.engine.also[0], w = ["site-0000000000aa"], ["-w", str(self.ws.root)]
        self.assertEqual(run("media", "site", "site-0000000000aa", *w), run("media", "site", "site-000000000000", *w))
        for word in ("same", "apart"):
            self.assertEqual(run("media", word, self.ids[3], "--site", "site-0000000000aa", "--why", "the same door", *w)[0], 0)
            self.assertEqual(self.engine.calls[-1], ("answer", [self.views[3]], word, self.views[0], "the same door"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    def test_a_still_comes_with_the_other_moments_of_its_stretch_of_the_clip(self):
        path = clip(self.root / "c.mp4", picture(self.root / "still.png"), seconds=2.0)
        sid = media.add(self.ws, [path], "S01", captured_at="2026-02-10T09:00:00", text="skip")["captures"][0]["source_id"]
        self.engine.groups[0].append(sid + "#frame:400")
        tracks = [{"track": 0, "from_ms": 0, "to_ms": 999, "stills": [{"at_ms": ms} for ms in (800, 400, 200)]}, {"track": 1, "from_ms": 1000, "to_ms": 2000, "stills": [{"at_ms": 1200}]}]
        with mock.patch.object(clip_stills, "on_file", return_value={sid: {"tracks": tracks}}):
            views = page_sites.one(self.ws, "site-000000000000")["views"]
        self.assertEqual([v.get("stills") for v in views], [None, None, None, [200, 800]])
        data = page_sites.frame(self.ws, "thumb", sid, 400)
        self.assertTrue(data.startswith(b"\xff\xd8"))
        with mock.patch.object(media.visual, "view", side_effect=AssertionError("drawn twice")):
            self.assertEqual(page_sites.frame(self.ws, "thumb", sid, 400), data)
        self.engine.answers[(sid + "#frame:800", self.views[0])] = "same"
        back = page_sites.answer(self.ws, {"views": [sid + "#frame:200"], "said": "same", "anchor": self.views[0], "instead": sid + "#frame:800"})
        self.assertNotIn((sid + "#frame:800", self.views[0]), self.engine.answers)
        for step in back["undo"]:
            page_sites.answer(self.ws, step["body"])
        self.assertEqual(self.engine.answers, {(sid + "#frame:800", self.views[0]): "same"})


@unittest.skipUnless(sys.platform == "darwin", "osascript")
class WordTests(unittest.TestCase):
    def test_the_page_counts_and_names_microscope_images_by_the_words_they_were_registered_with(self):
        from collator import page_browse, page_days, page_labels, page_lapse
        from test_page_lapse import scripted

        source = "\n".join(part.JS for part in (page_browse, page_labels, page_sites, page_lapse, page_days))
        got = scripted(source, ("brCap", "brWords", "lbMany", "siWords", "siClose", "siCounts", "LP_WHY", "DY_WHY", "lpWhy"), """
            const site = {counts: {photo: 0, still: 0}, modalities: {lens: 2, microscope: 1}}, photos = {counts: {photo: 1, still: 2}};
            JSON.stringify([siWords(site), siCounts(site), siCounts(photos), siCounts(photos, siClose([photos, site, site])),
                            lpWhy({why: "close", views: [{modality: "lens"}, {modality: "lens"}]}), lpWhy({why: "close"}),
                            brCap(brWords([{modality: "lens"}])), siClose([{modalities: {constructor: 2}}]).constructor])
        """)
        self.assertEqual(got, ["lens and microscope", "2 lens images, 1 microscope image", "1 photo, 2 clip stills",
                               "1 photo, 2 clip stills, 4 lens images, 2 microscope images", "Only lens images", "Only close-up images", "Lens", 2])


@unittest.skipUnless(sys.platform == "darwin", "osascript")
class VideoSiteTests(unittest.TestCase):
    def test_the_chosen_day_survives_a_pair_change_and_the_same_day_never_appears_twice(self):
        from test_page_lapse import scripted

        got = scripted(page_sites.JS, ("siPairDates",), """
            const dates = ["a", "b", "c"], pair = siPairDates(dates, "b");
            const swapped = siPairDates(dates, "b", pair, 1);
            JSON.stringify([pair, swapped, siPairDates(dates, "a", swapped, 0),
                            siPairDates(dates, "c"), siPairDates(["a", "c"], "c", swapped)])
        """)
        self.assertEqual(got, [["b", "c"], ["c", "b"], ["a", "b"], ["a", "c"], ["a", "c"]])

    def test_video_comparison_prefers_the_selected_frame_even_at_the_start_of_a_clip(self):
        from test_page_lapse import scripted

        got = scripted(page_sites.JS, ("siStillChoice",), """
            const photo = {view: "photo"}, a = {view: "a", at_ms: 0}, b = {view: "b", at_ms: 30, plainer: true};
            JSON.stringify([siStillChoice([photo, a, b], "a").view, siStillChoice([photo, a, b]).view,
                            siStillChoice([photo, a], "gone").view, siStillChoice([photo])])
        """)
        self.assertEqual(got, ["a", "b", "a", None])


if __name__ == "__main__":
    unittest.main()
