"""Every day of a region on the page, over made-up sites and time-lapses: which picture shows a day, why a day is not lined
up or not shown, that no placed picture goes unsaid, and which two stand for a region that has no time-lapse."""
import json
import random
import re
import sys
import unittest
from unittest import mock

import test_page_lapse
import test_page_sites
from collator import media, page, page_days, page_frames, page_regions, page_sites, photo_lapse, photo_regions, photo_sites, region_maps
from test_photo_regions import PARTS

SITE = "site-{:012x}".format


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class DaysTests(unittest.TestCase):
    add, serve = test_page_sites.SitesTests.add, test_page_lapse.LapseTests.serve

    def setUp(self):
        test_page_lapse.LapseTests.setUp(self)
        self.engine.groups, self.engine.places = [], {}
        self.places, self.sharp, self.kinds, self.offered, self.apart, self.stills, self.close = {}, {}, {}, {}, {}, {}, set()
        chart, real = region_maps.Map(PARTS, {"side": {"values": ["left", "right"]}}), self.engine.index

        given = self.lapse.of
        self.lapse.of = lambda ws, site: given(ws, {**site, "views": [view for view in site["views"] if view["fit"] or view["view"] == site["anchor"]]})

        def regions(ws, metas, state):
            return {sid: {"map": "garage", "subject": "S01", "kind": self.kinds.get(sid, "photo"), "apart": self.apart.get(sid), "places": self.places.get(sid, []), "offers": self.offered.get(sid, [])} for sid in metas}, {}

        def views(ws, state, metas, cards):
            return {view: {"view": view, "source": sid, "at_ms": None, "sharp": None} for sid in metas for view in [sid + "#image"]} | {
                f"{sid}#frame:{ms}": {"view": f"{sid}#frame:{ms}", "source": sid, "at_ms": ms, "sharp": sharp} for sid, all_of in self.stills.items() for ms, sharp in all_of}

        def sharpness(views, readings):
            for view in views.values():
                if view["sharp"] is None:
                    view["sharp"] = self.sharp.get(view["source"], .5)

        def index(ws, metas=None, state=None):
            found = real(ws, metas, state)
            for site in found["sites"]:
                if site["number"] - 1 in self.close:
                    site["kind"] = "close"
                    for view in site["views"]:
                        view["kind"] = "close"
            return found

        for module, name, made in ((photo_lapse, "of", self.lapse.of), (photo_sites, "_regions", regions), (photo_sites, "_views", views), (photo_sites, "_sharpness", sharpness), (photo_sites, "index", index),
                                   (region_maps, "installed", lambda ws, from_log=False: {"garage": chart})):
            patched = mock.patch.object(module, name, made)
            patched.start()
            self.addCleanup(patched.stop)

    def put(self, basis, *ids, region="hood", side=None, **more):
        for sid in ids:
            self.places.setdefault(sid, []).append({"region": region, "side": side, "basis": basis, **more})

    def site(self, region, *ids, side=None):
        """A made-up site of these photos, placed there."""
        self.engine.groups.append([sid if "#" in sid else sid + "#image" for sid in ids])
        self.engine.places[len(self.engine.groups) - 1] = region
        return SITE(len(self.engine.groups) - 1)

    def days_of(self, region="hood", side=None, said=False, fenced=False):
        found = [x for x in page_sites.listing(self.ws, fenced)["every"] if (x["region"], x["side"], x["said"]) == (region, side, said)]
        self.assertLess(len(found), 2)
        return found[0] if found else {"days": [], "left": []}

    def shown(self, *args, **more):
        return [(v["day"], v["source"], v["from"], v["site"]) for v in self.days_of(*args, **more)["days"]]

    def test_the_main_time_lapse_then_another_then_a_site_then_a_whole_photo_shows_a_day(self):
        a, b, c, d, e, _ = self.ids
        f, g, h, i = (self.add(n, when) for n, when in ((10, "2026-02-03T12:00:00"), (11, "2026-04-04T09:00:00"), (12, "2026-05-05T09:00:00"), (13, "2026-06-06T09:00:00")))
        self.put("said", *self.ids, f, g, h, i)
        main, other = self.site("hood", b, c, d), self.site("hood", f, g)  # 2 Jan, 3 Feb, 4 Mar; 3 Feb, 4 Apr
        lone = self.site("hood", h, e)
        self.lapse.waits.add(lone)
        self.assertEqual(self.shown(), [("2026-01-02", b, "lapse", main), ("2026-02-03", c, "lapse", main), ("2026-03-04", d, "lapse", main), ("2026-03-05", e, "site", lone),
                                        ("2026-04-04", g, "lapse", other), ("2026-05-05", h, "site", lone), ("2026-06-06", i, "whole", None)])
        found = self.days_of()
        self.assertEqual([v.get("why") for v in found["days"]], [None] * 3 + ["making", "single", "making", "alone"])
        self.assertTrue(found["days"][3]["fit"])
        self.assertEqual(found["left"], [])

    def test_the_main_time_lapse_has_the_most_pictures_then_the_longest_span_then_the_lowest_number(self):
        a, b, c, d, e, _ = self.ids
        self.site("hood", a, c), self.site("hood", b, d)
        self.assertEqual(self.shown()[0][1], b, "as many pictures over a longer time")
        self.engine.groups = [[x + "#image" for x in ids] for ids in ((a, d), (b, d))]
        self.assertEqual(self.shown()[0][1], a, "alike in both, so by its number")
        self.engine.groups = [[x + "#image" for x in ids] for ids in ((a, e), (b, c, d))]
        self.assertEqual(self.shown()[0][1], b, "more pictures over a shorter time")

    def test_a_site_placed_elsewhere_gives_a_region_no_picture(self):
        a, b, c, d, *_ = self.ids
        self.put("said", a, d)
        self.site("roof", b, c)
        self.assertEqual(self.shown(), [("2026-01-02", a, "whole", None), ("2026-03-04", d, "whole", None)])

    def test_the_strongest_basis_then_the_sharpest_photo_shows_a_day_whole(self):
        a, b, _, d, _, _ = self.ids
        self.put("near", a, d)
        self.put("a basis of a later version", b)
        self.sharp = {b: .99}
        self.assertEqual(self.shown()[0][1], a, "a basis not known here comes last")
        for stronger in ("alike", "site", "heard", "seen", "label", "with", "said"):
            self.places[b] = []
            self.put(stronger, b)
            self.sharp = {a: .9, b: .1}
            self.assertEqual(self.shown()[0][1], b, stronger)
            self.places[a] = []
            self.put(stronger, a)
            self.assertEqual(self.shown()[0][1], a, "the sharper of two on one basis")

    def test_an_offer_gives_no_day(self):
        a, _, c, d, _, _ = self.ids
        self.put("label", a, d)
        self.offered[c] = [{"region": "hood", "side": None, "sure": .99}]
        found = self.days_of()
        self.assertEqual(([v["day"] for v in found["days"]], found["left"]), (["2026-01-02", "2026-03-04"], []))

    def test_a_region_with_parts_has_the_days_placed_at_itself(self):
        a, _, c, d, e, _ = self.ids
        self.put("label", a, c, region="front")
        self.put("label", d, e, region="hood")
        self.assertEqual([x[0] for x in self.shown("front")], ["2026-01-02", "2026-02-03"])
        self.assertEqual([x[0] for x in self.shown("hood")], ["2026-03-04", "2026-03-05"])

    def test_a_side_and_what_a_person_confirmed_are_lists_of_their_own(self):
        a, _, c, d, e, _ = self.ids
        self.put("said", a, c, region="lamp", side="left")
        self.put("label", d, region="lamp", side="right")
        self.put("label", e, region="lamp", **{"not": ["left"]})
        self.assertEqual([v["side"] for v in self.days_of("lamp")["days"]], ["left", "left", "right", None])
        self.assertEqual([x[1] for x in self.shown("lamp", "left")], [a, c])
        self.assertEqual([x[1] for x in self.shown("lamp", "right")], [d, e], "a photo with no side may be of either it was not refused")
        self.assertEqual([x[1] for x in self.shown("lamp", said=True)], [a, c])
        self.assertEqual(self.shown("lamp", "right", said=True), [])
        self.site("lamp", d, e)
        self.assertEqual([x[2] for x in self.shown("lamp", said=True)], ["whole", "whole"], "a site no person placed is left out of what is confirmed")
        self.assertEqual([x[2] for x in self.shown("lamp", "left")], ["whole", "whole", "lapse", "lapse"])

    def test_a_microscope_image_shows_no_day_and_is_listed_with_the_others_of_it(self):
        a, b, c, d, e, _ = self.ids
        self.put("said", a, b, c, d)
        self.kinds = {b: "close", c: "close"}
        extra = self.add(9, "2026-02-03T08:00:00")
        self.put("with", extra)
        self.kinds[extra] = "close"
        self.site("hood", c, e)
        self.close = {0}
        found = self.days_of()
        self.assertEqual([v["day"] for v in found["days"]], ["2026-01-02", "2026-03-04"])
        self.assertEqual([(v["day"], v["why"], [x["source"] for x in v["views"]]) for v in found["left"]], [("2026-02-03", "close", [extra, c]), ("2026-03-05", "close", [e])])
        self.assertEqual({x["modality"] for v in found["left"] for x in v["views"]}, {"microscope"}, "each says what it was registered as")

    def test_a_clip_is_shown_by_its_best_still_or_listed_with_what_keeps_it(self):
        a, _, c, d, e, _ = self.ids
        self.put("label", a, c, d, e)
        self.put("label", d, region="roof")
        self.kinds = {c: "clip", d: "clip", e: "clip"}
        self.stills = {c: ((100, .2), (900, .8)), d: ((50, .9),)}
        found = self.days_of()
        self.assertEqual([(v["at_ms"], v["kind"]) for v in found["days"]], [(None, "photo"), (900, "still")])
        self.assertEqual([(v["day"], v["why"]) for v in found["left"]], [("2026-03-04", "several"), ("2026-03-05", "unlooked")])

    def test_what_is_set_apart_shows_no_day_and_is_listed(self):
        a, _, c, d, _, _ = self.ids
        self.put("label", a, c, d)
        self.apart = {c: "part", d: photo_regions.REGISTERED}
        found = self.days_of()
        self.assertEqual(([v["day"] for v in found["days"]], [(v["day"], v["why"]) for v in found["left"]]), (["2026-01-02"], [("2026-02-03", "apart"), ("2026-03-04", "apart")]))

    def leaves(self, site_of, day, why):
        self.lapse.said[(site_of + "#image", day)] = None
        self.lapse.why[(site_of + "#image", day)] = why

    def test_a_day_its_time_lapse_leaves_out_is_cut_to_its_site_with_that_reason(self):
        a, _, c, d, e, _ = self.ids
        site = self.site("hood", a, c, d, e)
        self.put("said", d)
        for why in sorted({*photo_lapse.WHY} - {*page_days.HELD}):
            with self.subTest(why=why):
                self.leaves(a, "2026-02-03", why), self.leaves(a, "2026-03-04", why)
                found = self.days_of()
                self.assertEqual([(v["day"], v["source"], v["from"], v.get("why"), v["site"]) for v in found["days"]],
                                 [("2026-01-02", a, "lapse", None, site), ("2026-02-03", c, "site", why, site), ("2026-03-04", d, "site", why, site), ("2026-03-05", e, "lapse", None, site)])
                self.assertTrue(all(v["fit"] for v in found["days"][1:3]))
                self.assertEqual(found["left"], [])

    def test_the_picture_a_time_lapse_names_for_a_day_it_leaves_out_is_the_one_cut(self):
        a, _, c, d, e, _ = self.ids
        other = self.add(9, "2026-02-03T08:00:00")
        site = self.site("hood", a, c, other, d, e)
        self.leaves(a, "2026-02-03", "blurred")
        given = self.lapse.of
        for named, cut in ((c, c), (other, other), (d, None)):  # the last is no lined-up picture of that day, as a frame of a clip is not
            def of(ws, site):
                found = given(ws, site)
                return {**found, "left_out": [{**row, "view": named + ("#image" if cut else "#frame:5"), "source": named} for row in found["left_out"]]}

            with mock.patch.object(photo_lapse, "of", of):
                shown = self.days_of()["days"][1]
            self.assertEqual((shown["day"], shown["from"], shown["why"], shown["site"]), ("2026-02-03", "site", "blurred", site))
            self.assertIn(shown["source"], [cut] if cut else [c, other])

    def test_a_day_a_person_left_out_is_not_cut_to_its_site(self):
        self.not_cut("said")

    def test_a_day_whose_picture_could_not_be_read_is_not_cut_to_its_site(self):
        self.not_cut("unread"), self.not_cut("lost")

    def not_cut(self, why):
        a, _, c, d, e, _ = self.ids
        self.engine.groups, self.places = [], {}
        site = self.site("hood", a, c, d, e)
        self.put("label", d)
        self.leaves(a, "2026-02-03", why), self.leaves(a, "2026-03-04", why)
        found = self.days_of()
        self.assertEqual([(v["day"], v["from"], v.get("why"), v["site"]) for v in found["days"]], [("2026-01-02", "lapse", None, site), ("2026-03-04", "whole", why, site), ("2026-03-05", "lapse", None, site)])
        self.assertEqual([(v["day"], v["why"], v["site"]) for v in found["left"]], [("2026-02-03", why, site)])

    def test_what_a_site_says_of_a_picture_that_is_not_lined_up(self):
        a, b, c, d, e, _ = self.ids
        self.put("label", c, e)
        site = self.site("hood", a, c, d)
        self.engine.fits = {c + "#image": None, d + "#image": None}
        found = self.days_of()  # one lined-up day is too few for a time-lapse
        self.assertEqual([(v["day"], v["from"], v["why"], v["site"]) for v in found["days"]], [("2026-01-02", "site", "once", site), ("2026-02-03", "whole", "unlined", site), ("2026-03-05", "whole", "alone", None)])
        self.assertEqual([(v["day"], v["why"], v["site"]) for v in found["left"]], [("2026-03-04", "unlined", site)])
        with mock.patch.object(photo_sites, "in_background", return_value={"running": True, "done": 0, "of": 2}):
            found = self.days_of()
        self.assertEqual({v["why"] for v in found["days"] + found["left"]}, {"comparing"}, "while pictures are compared, any of these may change")

    def test_a_photo_lined_up_in_a_site_of_another_place_says_so(self):
        a, _, c, d, _, _ = self.ids
        self.put("said", a, d)
        site = self.site("roof", a, c)
        self.assertEqual([(v["why"], v["site"]) for v in self.days_of()["days"]], [("elsewhere", site), ("alone", None)])

    def test_a_site_whose_time_lapse_cannot_be_made_is_cut_and_says_so(self):
        a, _, c, d, *_ = self.ids
        site = self.site("hood", a, c, d)
        self.lapse.waits.add(site)
        self.assertEqual({v["why"] for v in self.days_of()["days"]}, {"making"})
        self.lapse.broken.add(site)
        self.assertEqual({v["why"] for v in self.days_of()["days"]}, {"failed"})
        self.lapse.fails[site] = OSError("gone")
        self.assertEqual({(v["from"], v["why"]) for v in self.days_of()["days"]}, {("site", "failed")})

    def test_a_time_lapse_made_since_shows_its_days_without_the_sites_worked_out_again(self):
        a, _, c, d, *_ = self.ids
        self.put("label", a, c, d)
        site = self.site("hood", a, c)
        self.lapse.waits.add(site)
        self.assertEqual([x[2] for x in self.shown()], ["site", "site", "whole"])
        self.lapse.waits.clear()
        with mock.patch.object(page_sites, "_gathered", side_effect=AssertionError("worked out again")):
            found = page_sites.listing(self.ws, kept=True)["every"][0]
        self.assertEqual([v["from"] for v in found["days"]], ["lapse", "lapse", "whole"])
        self.lapse.behind.add(site)
        self.engine.groups[0].append(d + "#image")
        self.assertEqual([x[2] for x in self.shown()], ["lapse"] * 3)

    def test_a_day_new_to_a_time_lapse_that_is_behind_is_cut_to_its_site(self):
        a, _, c, d, *_ = self.ids
        site, of = self.site("hood", a, c, d), self.lapse.of

        def behind(ws, site):
            found = of(ws, site)
            return {**found, "behind": True, "pictures": found["pictures"][:2]}

        with mock.patch.object(photo_lapse, "of", behind):
            found = self.days_of()
        self.assertEqual([(v["day"], v["from"], v["why"], v["site"]) for v in found["days"][2:]], [("2026-03-04", "site", "new", site)])
        self.assertEqual(found["left"], [])

    def test_a_fenced_photo_gives_no_day_no_count_and_no_name_until_it_is_asked_for(self):
        held, close = (self.add(n, when, fences=["private"]) for n, when in ((30, "2026-06-06T09:00:00"), (31, "2026-07-07T09:00:00")))
        self.kinds[close] = "close"
        self.put("label", self.ids[0], self.ids[2], held, close)
        self.site("hood", self.ids[0], self.ids[2], held)
        found = page_sites.listing(self.ws)
        self.assertEqual(([v["day"] for v in found["every"][0]["days"]], found["every"][0]["left"]), (["2026-01-02", "2026-02-03"], []))
        self.assertFalse(any(name in json.dumps(found) for name in (held, close, "2026-06-06", "2026-07-07")))
        with mock.patch.object(photo_lapse, "of", side_effect=lambda ws, site: self.lapse.of(ws, {**site, "views": [*site["views"], {**site["views"][0], "view": held + "#image", "source": held, "when": "2026-06-06T09:00:00", "day": "2026-06-06"}]})):
            self.assertNotIn(held, json.dumps(page_sites.listing(self.ws)["every"]), "nor by way of a time-lapse")
        found = self.days_of(fenced=True)
        self.assertEqual((found["days"][-1]["source"], [v["source"] for v in found["left"]]), (held, [close]))

    def test_no_placed_picture_goes_unsaid(self):
        """Every day with a placed picture is shown, once, or listed with a reason, whatever sites and time-lapses there are."""
        rng, ids = random.Random(5), [*self.ids, *(self.add(14 + n, f"2026-0{1 + n % 6}-{1 + n:02d}T10:00:00") for n in range(14))]
        day = {sid: when and when[:10] for sid, when in ((sid, media._state(self.ws)[sid]["capture"]["captured_at"]) for sid in ids)}
        seen, reasons = set(), {*page_days.WHY, *photo_lapse.WHY}
        for turn in range(60):
            self.places, self.kinds, self.apart, self.stills, self.close, self.engine.groups, self.engine.places, self.engine.fits = {}, {}, {}, {}, set(), [], {}, {}
            self.lapse.waits, self.lapse.broken, self.lapse.said, self.lapse.why = set(), set(), {}, {}
            for sid in ids:
                if rng.random() < .7:
                    self.kinds[sid] = kind = rng.choice(("photo",) * 5 + ("close", "clip"))
                    self.put(rng.choice(page_days.STRENGTH), sid, region="hood")
                    if kind == "clip" and rng.random() < .6:
                        self.stills[sid] = ((100, .5),)
                    if rng.random() < .1:
                        self.put("label", sid, region="roof")
                    if rng.random() < .1:
                        self.apart[sid] = "part"
            free = [sid for sid in ids if self.kinds.get(sid, "photo") == "photo"]
            rng.shuffle(free)
            for n in range(rng.randrange(4)):
                group = [free.pop() for _ in range(min(len(free), rng.randrange(2, 5)))]
                if len(group) < 2:
                    break
                name = self.site(rng.choice(("hood", "hood", "roof", None)), *group)
                self.engine.fits.update({sid + "#image": None for sid in group[1:] if rng.random() < .3})
                for sid in group:
                    if rng.random() < .3:
                        self.lapse.said[(group[0] + "#image", day[sid])] = None
                        self.lapse.why[(group[0] + "#image", day[sid])] = rng.choice(sorted(photo_lapse.WHY))
                if rng.random() < .3:
                    self.lapse.waits.add(name)
                if rng.random() < .1:
                    self.lapse.broken.add(name)
            found = self.days_of()
            due = {day[sid] for sid, places in self.places.items() if any(p["region"] == "hood" for p in places)}
            due |= {day[view.split("#")[0]] for n, group in enumerate(self.engine.groups) if self.engine.places[n] == "hood" for view in group}
            shown, left = [v["day"] for v in found["days"]], [v["day"] for v in found["left"]]
            self.assertEqual(sorted(shown + left), sorted(due - {None}), turn)
            self.assertEqual((shown, left), (sorted(shown), sorted(left)))
            for v in found["days"]:
                self.assertNotEqual(v["kind"], "close")
                together = v["from"] == "lapse" and sum(o["from"] == "lapse" and o["site"] == v["site"] for o in found["days"]) > 1
                self.assertEqual(v.get("why") is None, together, v)
            self.assertLessEqual({v["why"] for v in found["days"] + found["left"] if v.get("why")}, reasons)
            seen |= {v["why"] for v in found["days"] + found["left"] if v.get("why")}
        self.assertLessEqual({*page_days.WHY} - {"comparing"}, seen, "each reason was met")

    def test_the_page_has_words_for_every_reason(self):
        words = re.search(r"const DY_WHY = \{(.*?)\};", page_days.JS, re.S)[1]
        self.assertEqual(sorted(re.findall(r"(\w+): \"", words)), sorted(page_days.WHY))
        self.assertIn(page_days.JS, page.page_html())
        self.assertIn(page_days.CSS, page.page_html())

    def test_the_page_serves_a_whole_picture_at_the_size_of_a_stage(self):
        held, sid = self.add(30, "2026-06-06T09:00:00", fences=["private"]), self.ids[0]
        ask = self.serve()
        status, data, headers = ask(f"/views/whole-{sid}?t=TOKEN&side=800")
        self.assertEqual((status, headers["Content-Type"], data[:2]), (200, "image/jpeg", b"\xff\xd8"))
        self.assertEqual(ask(f"/views/whole-{sid}?t=nope&side=800")[0], 403)
        for path in (f"/views/whole-{sid}?t=TOKEN&side=999", f"/views/whole-{sid}?t=TOKEN", f"/views/whole-{sid}-100?t=TOKEN&side=800", f"/views/whole-{held}?t=TOKEN&side=800", "/views/whole-src-0123456789ab?t=TOKEN&side=800"):
            self.assertEqual(ask(path)[0], 404, path)
        self.assertEqual(ask(f"/views/whole-{held}?t=TOKEN&side=800&fenced=1")[0], 200)


@unittest.skipUnless(sys.platform == "darwin", "osascript")
class RegionScriptTests(unittest.TestCase):
    def script(self, body):
        source = page_regions.JS
        reads = source[source.index("  let d = null, chart"):source.index("  if (!await read())")]
        watches = source[source.index("  function follow()"):source.index("  // Drawn again by itself")]
        sites = source[source.index("  function followSites("):source.index("  let sitesBox")]
        reading = source[source.index("  function followReading("):source.index("  function drawGroups")]
        return test_page_lapse.scripted(source, (), reads + watches + sites + reading + """
            const root = {isConnected: true}, RG = {}, BR = {picked: new Set()}, STATE = {workspace: {sites: true}}, SI = {d: null};
            const told = {}, lining = {}, readingLine = {}, errors = [], say = text => errors.push(text), timers = [];
            const setTimeout = (action, ms) => { timers.push(action); return timers.length; }, clearTimeout = () => {};
            const URLSearchParams = class {}, drawPhotos = () => {}, marks = () => {}, drawnSites = () => "", sitesBox = null;
            const run = {running: true, of: 5, done: 2}, done = {running: false};
            d = {run, reading: run, looks: {of: 5}}; SI.d = {run, readings: {of: 5}};
        """ + body, waits=True)

    def test_opening_a_day_keeps_its_picture_and_only_the_last_site_read(self):
        source = page_sites.JS
        picks = source[source.index("  const viewOf ="):source.index("  const urls =")] + source[source.index("  const pickDay ="):source.index("  // What can take the place")]
        take = source[source.index("  async function again("):source.index("  // A picture over the page")]
        opening = page_days.JS[page_days.JS.index("function dyOpen("):page_days.JS.index("const dySays =")]
        found = test_page_lapse.scripted(source, ("siLined", "siDays"), picks + take + opening + """
            const SI = {}, LP = {}, root = {isConnected: true}, strip = {}, rg = {opened() {}}, sweeps = {take() {}}, lapse = {take() { LP.open = null; }};
            const header = () => {}, cells = () => {}, show = () => {}, plays = () => false, go = () => {};
            const waiting = [], read = () => new Promise((ok, fail) => waiting.push({ok, fail}));
            let reading = null, site = null, comparison = null, days = [], apart = [], active = 0, picks = [{day: 0, at: 0}];
            const views = ["01", "01", "03"].map((day, i) => ({day: "2026-01-" + day, site: "A", from: "site", view: "picture" + i, fit: {}}));
            dyOpen(rg, views[1], views);
            const a = again("A"); waiting[0].ok({id: "A", views}); await a;
            const opened = viewOf(picks[active]).view, b = again("B"), c = again("C");
            waiting[2].ok({id: "C", views}); await c; waiting[1].ok({id: "B", views}); await b;
            const failed = again("D"), next = again("E"); waiting[3].fail(new Error("late")); let error = null; try { await failed; } catch (e) { error = e.message; }
            root.isConnected = false; waiting[4].ok({id: "E", views}); await next;
            return [opened, SI.at, error];
        """, waits=True)
        self.assertEqual(found, ["picture1", "C", None])

    def test_a_refresh_during_undo_keeps_the_return_picture_for_that_site_only(self):
        source = page_sites.JS
        again = source[source.index("  async function again("):source.index("  function take(now,")]
        found = test_page_lapse.scripted(source, (), again + """
            const root = {isConnected: true}, LP = {}, SI = {}, waiting = [], taken = [];
            const read = () => new Promise((ok, fail) => waiting.push({ok, fail}));
            const take = (d, picture) => taken.push([d, picture || null]);
            let reading = null;
            const undo = again("A", "first"), refresh = again("A");
            waiting[1].ok(2); await refresh; waiting[0].ok(1); await undo;
            const ordinary = again("A"); waiting[2].ok(3); await ordinary;
            const old = again("A", "first"), latest = again("A", "fourth");
            waiting[3].ok(4); await old; waiting[4].ok(5); await latest;
            const leaving = again("A", "first"), other = again("B");
            waiting[5].ok(6); waiting[6].ok(7); await Promise.all([leaving, other]);
            const failed = again("B", "fifth"); waiting[7].fail(new Error("lost")); try { await failed; } catch (e) {}
            const back = again("B"); waiting[8].ok(9); await back;
            return taken;
        """, waits=True)
        self.assertEqual(found, [[2, "first"], [3, None], [5, "fourth"], [7, None], [9, None]])

    def test_a_video_shortcut_follows_only_the_first_read_of_its_site_even_on_refresh(self):
        source = page_sites.JS
        again = source[source.index("  async function again("):source.index("  function take(now,")]
        found = test_page_lapse.scripted(source, (), again + """
            const root = {isConnected: true}, LP = {}, SI = {video: {id: "A", part: "sweeps"}};
            const waiting = [], read = () => new Promise(ok => waiting.push(ok)), opened = [];
            const take = (site, picture, part) => opened.push([site, part || null]);
            let reading = null;
            const click = again("A"), refresh = again("A");
            waiting[1]("A"); await refresh; waiting[0]("A"); await click;
            const next = again("A"); waiting[2]("A"); await next;
            SI.video = {id: "A", part: "stills"};
            const old = again("A"), other = again("B");
            waiting[4]("B"); waiting[3]("A"); await Promise.all([old, other]);
            return opened;
        """, waits=True)
        self.assertEqual(found, [["A", "sweeps"], ["A", None], ["B", None]])

    def test_revisiting_a_day_finds_frames_that_were_not_ready(self):
        stills = page_frames.JS[page_frames.JS.index("const SW_BEST ="):page_frames.JS.index("// The player in a site")]
        found = test_page_lapse.scripted(page_frames.JS, (), stills + """
            const site = {id: "A", views: []}, BR = {fenced: false}, SI = {}, SI_CELL = 100;
            const siUrl = () => "", siEdge = () => "", swClock = String, rg = {button: () => ({})};
            const v = {site: () => site, few: list => ({count: list.length})}, seen = [];
            const el = () => ({isConnected: true, append() {}, replaceChildren(_, cells) { seen.push(cells.count || 0); }});
            const open = () => swStills(rg, v, "2026-01-01");
            let ready = false;
            const api = async () => ready ? {order: ["frame"], stills: [{view: "frame", at_ms: 500}]} : {order: [], stills: []};
            const first = open(); await Promise.resolve(); first.isConnected = false; ready = true;
            const second = open(); await Promise.resolve(); second.isConnected = false;
            open(); await Promise.resolve();
            return seen;
        """, waits=True)
        self.assertEqual(found, [0, 0, 1, 1])

    def test_an_old_list_of_stills_cannot_replace_the_one_on_screen(self):
        stills = page_frames.JS[page_frames.JS.index("const SW_BEST ="):page_frames.JS.index("// The player in a site")]
        found = test_page_lapse.scripted(page_frames.JS, (), stills + """
            const waiting = [], api = () => new Promise(ok => waiting.push(ok)), BR = {fenced: false};
            const el = () => ({isConnected: true, append() {}, replaceChildren() { this.drawn = true; }});
            let site = {id: "A", views: []};
            const v = {site: () => site, few: () => ({children: []})}, rg = {button: () => ({})};
            const open = () => swStills(rg, v, "2026-01-01"), old = open(), answer = revision => ({revision, order: [], stills: []});
            old.isConnected = false; site = {...site}; const fresh = open();
            waiting[1](answer(2)); await Promise.resolve(); waiting[0](answer(1)); await Promise.resolve();
            const same = open(), cached = SW_BEST.get("A 2026-01-01 false").said.revision;
            site = {...site}; const changed = open();
            return [cached, !!old.drawn, !!fresh.drawn, !!same.drawn, !!changed.drawn, waiting.length];
        """, waits=True)
        self.assertEqual(found, [2, False, True, True, False, 4])

    def test_an_offer_of_one_side_is_not_shown_on_the_other(self):
        source = page_regions.JS
        places = source[source.index("  const fits = (p, side)"):source.index("  const waiting = apart")]
        result = test_page_lapse.scripted(source, (), places + """
            const RG = {}, within = id => new Set([id]);
            const card = (side, no = []) => ({places: [], offers: [{region: "door", side, not: no}]});
            const mine = {a: card("left"), b: card("right"), c: card(null), d: card(null, ["right"])};
            const shown = side => offered("door", side).map(x => x.sid).join("");
            const all = [shown(null), shown("left"), shown("right")]; RG.checked = true;
            JSON.stringify([...all, shown(null)])""")
        self.assertEqual(result, ["abcd", "acd", "bc", ""])

    def test_a_dropped_progress_request_does_not_end_a_run_on_the_page(self):
        result = self.script("""
            let ended = 0; const again = () => { ended++; }, calls = {};
            const api = async path => {
              if (path.startsWith("/api/sites?")) return {sites: [], run: done};
              calls[path] = (calls[path] || 0) + 1; if (calls[path] === 1) throw new TypeError("Load failed");
              return done;
            };
            follow(); followSites(Date.now()); followReading();
            for (let i = 0; i < 20; i++) { while (timers.length) timers.shift()(); await Promise.resolve(); }
            return [Object.values(calls), ended, SI.d.run.running, errors];""")
        self.assertEqual(result, [[2, 2, 2], 2, False, []])

    def test_the_last_list_can_be_retried_but_a_stopped_run_stays_stopped(self):
        result = self.script("""
            let calls = 0, ended = 0; const again = () => { ended++; }, api = async path => {
              calls++; if (calls === 1) return done; if (calls === 2) throw new TypeError("Load failed");
              return {run: done, id: "final"};
            };
            followSites(Date.now());
            for (let i = 0; i < 20; i++) { while (timers.length) timers.shift()(); await Promise.resolve(); }
            d.run = run; follow(); const pending = timers.shift()(); d.run = done; follow(); await pending;
            return [calls, ended, SI.d.id, errors];""")
        self.assertEqual(result, [4, 0, "final", []])

    def test_only_background_reads_retry_and_only_after_a_dropped_connection(self):
        result = self.script("""
            const paths = [], api = async path => {
              paths.push(path); if (path.includes("looks")) throw new Error("Stopped");
              throw new TypeError("Load failed");
            };
            await readSites(); follow(); followReading();
            for (let i = 0; i < 30; i++) { while (timers.length) timers.shift()(); await Promise.resolve(); }
            return [paths.filter(p => p.includes("read")).length, paths.length, errors];""")
        self.assertEqual(result, [5, 7, ["Load failed", "Stopped", "Load failed"]])

    def test_a_slow_list_cannot_replace_a_newer_one_or_follow_a_page_that_closed(self):
        result = self.script("""
            const pending = [], api = () => new Promise(ok => pending.push(ok));
            const first = readSites(), second = readSites();
            pending[1]({run: done, id: "new"}); await second;
            pending[0]({run: done, id: "old"}); await first; const after = SI.d.id;
            const last = readSites(); root.isConnected = false; pending[2]({run: done, id: "gone"}); await last;
            return [after, SI.d.id];""")
        self.assertEqual(result, ["new", "new"])


@unittest.skipUnless(sys.platform == "darwin", "osascript")
class EndsTests(unittest.TestCase):
    """The two pictures that stand for a region where no site of it has a time-lapse."""

    def ends(self, days, side=None, at="lamp"):
        """The days of each side of the lamp, or of the hood under None, each a day and the side of its photo."""
        every = [{"map": "garage", "subject": "S01", "region": at, "side": asked, "said": False, "days": [{"day": day, "source": source, "side": of} for day, of, source in rows], "left": []} for asked, rows in days.items()]
        found = test_page_lapse.scripted(page_days.JS, ("dyAt", "dyEnds"), f"""
            const RG = {{map: "garage", subject: "S01", at: {json.dumps(at)}, side: {json.dumps(side)}, checked: false}}, SI = {{d: {{every: {json.dumps(every)}}}}};
            const rg = {{chart: () => ({{regions: [{{id: "lamp", sided: true}}, {{id: "hood", sided: false}}], sides: ["left", "right"]}}), item: id => id !== "held"}};
            JSON.stringify(dyEnds(rg))""")
        return found and (found["side"], [(v["day"], v.get("says")) for v in found["pair"]])

    def test_the_first_and_the_latest_day_stand_for_a_region(self):
        days = [("2026-01-02", None, "held"), ("2026-02-03", None, "b"), ("2026-03-04", None, "c"), ("2026-04-05", None, "d")]
        self.assertEqual(self.ends({None: days}, at="hood"), (None, [("2026-02-03", None), ("2026-04-05", None)]), "a photo that is not listed stands for nothing")
        self.assertIsNone(self.ends({None: days[:2]}, at="hood"), "one day shows no change")
        self.assertIsNone(self.ends({}, at="hood"))

    def test_both_pictures_are_of_one_side_where_that_was_seen_on_two_days(self):
        left, right, unknown = [("2026-01-02", "left", "a"), ("2026-02-03", "left", "b")], [("2026-01-05", "right", "c"), ("2026-06-06", "right", "d")], [("2025-01-01", None, "e")]
        both = {None: sorted(unknown + left + right), "left": unknown + left, "right": unknown + right}
        self.assertEqual(self.ends(both), ("right", [("2026-01-05", None), ("2026-06-06", None)]), "of two sides, the one seen over the longer time")
        self.assertEqual(self.ends(both, "left"), ("left", [("2026-01-02", None), ("2026-02-03", None)]), "a photo of no known side is not set beside one of the left")

    def test_where_no_side_was_seen_on_two_days_each_picture_says_its_own(self):
        left, right, unknown = [("2026-01-02", "left", "a")], [("2026-06-06", "right", "d")], [("2025-01-01", None, "e")]
        both = {None: unknown + left + right, "left": unknown + left, "right": unknown + right}
        self.assertEqual(self.ends(both), (None, [("2025-01-01", "side not known"), ("2026-06-06", "right")]))
        self.assertEqual(self.ends(both, "left"), (None, [("2025-01-01", "side not known"), ("2026-01-02", "left")]))


if __name__ == "__main__":
    unittest.main()
