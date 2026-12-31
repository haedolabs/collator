"""Several windows onto a painted panel, shown in one timeline."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_page_days
import test_page_lapse
import test_page_sites
from collator import CollatorError, page_lapse, page_sites, photo_lapse, photo_series, workspace


def site(n, dates, region="panel", kind="photo", **more):
    def view(i, day):
        sid = f"src-{n:06x}{i:06x}"
        return {"view": sid + "#image", "source": sid, "at_ms": None, "day": day, "when": day + "T09:00:00", "kind": kind,
                "fit": {}, "core": True, "repeats": None, "best_of_day": True}
    rows = [view(i, d) for i, d in enumerate(dates)]
    return {"id": f"site-{n:012x}", "number": n, "anchor": rows[0]["view"], "views": rows, "days": len(set(dates)),
            "place": {"region": region, "side": None, "basis": "said"}, "map": "shop", "subject": "sample", "kind": kind,
            "window": {"close": [0, 0, 1, 1]}, **more}


def made(s):
    rows = [{**v, "said": False, "of": 1, "frame": False} for v in s["views"]]
    return {"ready": True, "mark": str(s["number"]), "first": rows[0]["day"], "last": rows[-1]["day"], "pictures": rows, "left_out": []}


class SeriesTests(unittest.TestCase):
    def test_one_still_per_clip_keeps_the_refined_frame_and_other_photos(self):
        s = site(1, ["2026-02-01", "2026-02-01", "2026-05-02"])
        clip = s["views"][0]
        clip.update(kind="still", at_ms=1000, view=clip["source"] + "#frame:1000")
        s["anchor"] = clip["view"]
        lapse = made(s)
        lapse["pictures"].pop(1)
        refined = lapse["pictures"][0]
        refined.update(view=clip["source"] + "#frame:1040", at_ms=1040, frame=True)
        sharpest = {**clip, "view": clip["source"] + "#frame:2000", "at_ms": 2000, "sharp": 1}
        for every in (False, True):
            seq = photo_series.plan([s], [sharpest], {s["id"]: lapse}, all_photos=every)
            self.assertEqual(seq["total"], 3)
            self.assertEqual([p["at_ms"] for p in seq["pictures"] if p["kind"] == "still"], [1040])
            self.assertEqual(seq["pictures"][0]["of"], 2)
            self.assertEqual(len(seq["pictures"]), 3 if every else 2)

    def test_an_unaligned_clip_still_preserves_a_date_without_a_map_place(self):
        s = site(1, ["2026-02-01", "2026-05-02"], place=None)
        for row in s["views"]:
            row.update(kind="still", at_ms=1000, view=row["source"] + "#frame:1000", fit=None)
        s["anchor"] = s["views"][0]["view"]
        for every in (False, True):
            seq = photo_series.plan([s], [], {}, all_photos=every)
            self.assertIsNotNone(seq)
            self.assertEqual([p["from"] for p in seq["pictures"]], ["site", "whole"])
            self.assertTrue(seq["pictures"][1]["change"])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_filtering_placements_keeps_the_mark_for_an_unmapped_site(self):
        got = test_page_lapse.scripted(page_sites.JS + page_lapse.JS, ("siPlaced", "lpHas", "lpAvailable"), """
            const RG = {checked: true}, series = [{lead: "s", ready: true, pictures: 2}];
            const s = {id: "s", series, modalities: {lens: 2, microscope: 2}};
            JSON.stringify([lpAvailable(s), lpAvailable({...s, place: {region: "panel"}}),
                            lpAvailable({...s, place: {region: "panel"}, confirmed: series})])""")
        self.assertEqual(got, [True, False, True])

    def test_a_failed_alignment_is_marked_as_a_change_of_view(self):
        s = site(1, ["2026-01-12", "2026-03-10", "2026-05-11"])
        s["views"][1]["fit"] = {"aspects": [1, 1]}
        saved = made(s)
        saved["left_out"] = [{**saved["pictures"].pop(1), "why": "turned"}]
        seq = photo_series.plan([s], [], {s["id"]: saved})
        self.assertEqual([(r["from"], bool(r.get("change"))) for r in seq["pictures"]],
                         [("lapse", False), ("site", True), ("lapse", True)])

    def test_a_shared_picture_keeps_the_count_in_either_window(self):
        days = ["2025-01-01", "2025-01-02", "2025-01-03"]
        a, b = site(1, [days[1], "2025-01-04", "2025-01-05"]), site(2, days)
        for s in (a, b):
            for v in s["views"]:
                v["fit"] = {"aspects": [1, 1]}
        a["views"][0] = b["views"][1]
        a["anchor"] = a["views"][0]["view"]
        rows = photo_series.plan([a, b], [], {})["pictures"]
        self.assertEqual([r["site"] for r in rows], [b["id"]] * 3 + [a["id"]] * 2)
        self.assertEqual([r["of"] for r in rows], [1] * 5)

    def test_a_change_of_crop_costs_one_fade_even_at_the_same_site(self):
        a, b = {"site": "a", "from": "site"}, {"site": "b", "from": "site"}
        first = {"site": "a", "from": "lapse"}
        self.assertEqual(photo_series._choose([[first], [a, b], [b]]), [first, b, b])

    def test_mixed_instruments_without_a_place_keep_their_own_timelines(self):
        days = ["2025-01-01", "2025-03-01"]
        s = site(1, days * 2, kind="close", modalities={"microscope": 2, "lens": 2}, place=None)
        for i, row in enumerate(s["views"]):
            row.update(modality="microscope" if i < 2 else "lens", fit={"aspects": [1, 1]})
        for place in (None, {"region": None, "conflict": ["panel", "frame"]}):
            s["place"] = place
            for confirmed in (False, True):
                found = list(photo_series.groups([s], {"series": ({}, {})}, confirmed))
                seq = [photo_series.plan(members, photos, {}, separate) for members, photos, separate in found]
                self.assertEqual([(d["modality"], d["shown"]) for d in seq], [("microscope", 2), ("lens", 2)])

    def test_a_persons_choice_is_not_silently_replaced_if_it_cannot_be_drawn(self):
        days = ["2025-02-01", "2025-06-01"]
        a, b = site(1, days), site(2, days)
        chosen = made(a)
        missing = chosen["pictures"].pop()
        for reason in ("lost", "coming"):
            chosen["left_out"] = [{**missing, "said": True, "why": reason}]
            seq = photo_series.plan([a, b], [], {a["id"]: chosen, b["id"]: made(b)})
            self.assertEqual([r["day"] for r in seq["pictures"]], days[:1])
            self.assertEqual([r["why"] for r in seq["left_out"]], [reason])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_navigation_and_saved_films_keep_instruments_separate(self):
        got = test_page_lapse.scripted(page_sites.JS + page_lapse.JS, ("siModality", "lpKey"), """
            const site = {id: "m", lapse: {modality: "microscope"}}, LP = {open: null};
            const moved = siModality("ordinary", site), stayed = siModality("m", site);
            LP.open = {id: "m", modality: "lens"};
            JSON.stringify([moved, stayed, siModality("m", site), siModality("other", site),
                            lpKey({id: "m", modality: "lens"}) !== lpKey({id: "m", modality: "microscope"})])""")
        self.assertEqual(got, ["", "microscope", "lens", "", True])

    def test_every_dated_member_including_the_ones_without_a_fit_or_a_second_label(self):
        first = site(1, ["2026-02-01"] * 3 + ["2026-05-02"])
        for row in first["views"][1:3]:
            row["best_of_day"] = False
        first["views"][1]["fit"] = {"aspects": [1, 1]}
        first["views"][-1]["fit"] = {"aspects": [1, 1]}
        saved = made(first)
        saved["pictures"] = saved["pictures"][::3]
        def plan(all_photos):
            return photo_series.plan([first], [], {first["id"]: saved}, all_photos=all_photos)
        self.assertEqual([p["from"] for p in plan(True)["pictures"]], ["lapse", "site", "whole", "lapse"])
        self.assertEqual([p["from"] for p in plan(False)["pictures"]], ["lapse", "lapse"])
        self.assertEqual(plan(False)["total"], 4)
        first["said_days"] = {"2026-02-01": photo_lapse.OUT}
        self.assertEqual([p["day"] for p in plan(True)["pictures"]], ["2026-05-02"])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_a_timeline_with_every_date_withheld_can_still_be_opened(self):
        got = test_page_lapse.scripted(page_sites.JS, ("siShort", "siSpan"), """
            JSON.stringify(siSpan({first: null, last: null}))""")
        self.assertEqual(got, "No date")

    def test_earlier_and_later_windows_keep_every_date(self):
        late = site(4, ["2026-05-24", "2026-06-01", "2026-06-03", "2026-06-09"])
        early = site(6, ["2025-12-01", "2025-12-06"])
        both = [late, early]
        lapses = {s["id"]: made(s) for s in both}
        seq = photo_series.plan(both, [], lapses)
        self.assertEqual([p["site"] for p in seq["pictures"]], [early["id"]] * 2 + [late["id"]] * 4)
        self.assertEqual([i for i, row in enumerate(seq["pictures"]) if row.get("change")], [2])
        self.assertEqual(seq, photo_series.plan(both[::-1], [], lapses))
        self.assertEqual((seq["first"], seq["last"], seq["days"]), ("2025-12-01", "2026-06-09", 6))
        self.assertEqual(len({x["lead"] for options in photo_series.summaries(both, {"series": ({}, {})}, lapses).values() for x in options}), 1)
        lapses[early["id"]]["mark"] = "different"
        self.assertNotEqual(seq["mark"], photo_series.plan(both, [], lapses)["mark"])

    def test_overlap_prefers_continuity_then_a_persons_choice(self):
        a = site(1, ["2025-04-01", "2025-04-02", "2025-04-04"])
        b = site(2, ["2025-04-02", "2025-04-03", "2025-04-04", "2025-04-05"])
        lapses = {s["id"]: made(s) for s in (a, b)}
        def plan():
            return photo_series.plan([a,b], [], lapses)
        self.assertEqual(sum(bool(x.get("change")) for x in plan()["pictures"]), 1)
        chosen = lapses[a["id"]]["pictures"][-1]
        chosen["said"] = True
        self.assertEqual(plan()["pictures"][3]["view"], chosen["view"])
        lapses[a["id"]]["left_out"] = [{**lapses[a["id"]]["pictures"].pop(), "why": "said"}]
        now = plan()
        self.assertNotIn(chosen["day"], [r["day"] for r in now["pictures"]])
        self.assertEqual([r["why"] for r in now["left_out"]], ["said"])

    def test_an_explicit_separation_survives_an_intermediate_site(self):
        a, b, c = [site(i, ["2025-01-01"]) for i in range(3)]
        state = {"x": {"kept": {photo_series.photo_sites.SITE: {"views": {a["anchor"]: {"said": {c["anchor"]: "apart"}}}}}}}
        groups = list(photo_series.groups([a, b, c], {"series": photo_series.gather([], state)}))
        self.assertEqual(len(groups), 2)
        self.assertTrue(all(separate and not (a in group and c in group) for group, _, separate in groups))

    def test_distinct_maps_subjects_regions_sides_and_instruments_stay_apart(self):
        days = ["2025-02-01", "2025-08-02"]
        sites = [site(1, days), site(2, days, map="shed"), site(3, days, subject="other"), site(4, days, region="frame"),
                 site(5, days, place={"region": "panel", "side": "left", "basis": "label"}),
                 site(6, days, place={"region": "panel", "side": "right", "basis": "said"})]
        close = site(7, days * 2, kind="close", modalities={"microscope": 2, "lens": 2})
        for i, v in enumerate(close["views"]):
            v["modality"] = "microscope" if i < 2 else "lens"
        groups = list(photo_series.groups(sites + [close], {"series": ({}, {})}))
        self.assertEqual(len(groups), 8)
        confirmed = list(photo_series.groups(sites, {"series": ({}, {})}, True))
        self.assertEqual([group for group, _, separate in confirmed if separate], [[sites[4]]])
        self.assertEqual(sum(not separate for _, _, separate in confirmed), 5)
        for (members, extra, _), start in zip(groups[-2:], (0, 2)):
            seq = photo_series.plan(members, extra, {close["id"]: made(close)}, all_photos=True)
            self.assertEqual([v["view"] for v in seq["pictures"]], [v["view"] for v in close["views"][start:start+2]])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_months_across_a_year_and_fade_at_a_window_change(self):
        got = test_page_lapse.scripted(page_lapse.JS, ("LP_REST", "lpEase", "lpLong", "lpAt", "lpDay", "lpMonth", "lpHas", "lpIn", "lpAvailable"), """
            const d = {first: "2025-12-31", last: "2026-08-15"}, series = [{...d, lead: "first", pictures: 3, ready: true}];
            const RG = {}, siIn = () => ["first", "second"].map(id => ({id, kind: "photo", series, number: 3}));
            const at = u => lpAt((LP_REST + u * LP_FADE) / (LP_REST + LP_FADE), 3, [{}, {change: true}, {}]);
            JSON.stringify([lpDay(d, d.last), at(.25).under, at(.5).light, at(.75).under, at(.25).over, lpIn({}).map(s => [s.id, s.number]), siIn().filter(lpAvailable).map(s => s.id)])
        """)
        self.assertEqual(got, ["month 9", 0, 0, 1, None, [["first", None]], ["first"]])


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class PageSeriesTests(unittest.TestCase):
    setUp = test_page_days.DaysTests.setUp
    add = test_page_days.DaysTests.add
    put = test_page_days.DaysTests.put
    site = test_page_days.DaysTests.site
    serve = test_page_days.DaysTests.serve

    def test_an_instrument_that_is_no_longer_there_does_not_open_the_ordinary_timeline(self):
        first = self.site("hood", *self.ids[:3])
        self.assertIsNone(page_sites.one(self.ws, first, series=True, modality="microscope")["lapse"])
        with self.assertRaises(CollatorError):
            page_lapse.one(self.ws, first, series=True, modality="microscope")

    def test_all_photos_and_instrument_selection_at_individual_sites(self):
        ordinary = self.site(None, *self.ids[:3])
        other = self.site(None, *self.ids[3:5])
        close = self.site(None, *self.ids[:3])
        self.close.add(2)
        for place in (None, "hood"):
            self.engine.places = {i: place for i in range(3)}
            for conflict in ((), (0, 1, 2)):
                self.engine.conflicts = conflict
                page_sites.listing(self.ws)
                for sid, word in ((ordinary, None), (close, "microscope")):
                    kwargs = dict(series=True, confirmed=True, modality=word)
                    brief = page_sites.one(self.ws, sid, **kwargs)["lapse"]
                    self.assertEqual(brief["total"], 3)
                    seq = page_lapse.one(self.ws, sid, all_photos=True, **kwargs)
                    self.assertEqual(seq["members"], [sid])
                    self.assertEqual([r["source"] for r in seq["pictures"]], list(self.ids[:3]))
                    self.assertEqual(seq["modality"], word)
                    if not place or conflict:
                        args = ["--modality", word] if word else []
                        code, text = test_page_sites.run("media", "timelapse", sid, "--all-photos", "--json", *args, "-w", str(self.ws.root))
                        self.assertEqual(code, 0, text)
                        self.assertEqual(json.loads(text)["mark"], seq["mark"])
                        self.assertNotIn(other, text)

    def test_grouped_player_reaches_the_whole_period_and_filters_fenced_photos(self):
        a, b, c, d, e, _ = self.ids
        first, second = self.site("hood", a, c), self.site("hood", d, e)
        winter = self.add(12, "2025-11-03T12:00:00")
        summer = self.add(13, "2026-08-04T11:00:00")
        private = self.add(14, "2026-09-06T11:00:00", fences=["private"])
        self.put("said", a, b, c, d, e, winter, summer, private)
        ask = self.serve()
        def read(sid, extra=""):
            code, data, _ = ask("/api/sites/lapse?series=1&site=" + sid + extra)
            self.assertEqual(code, 200)
            return json.loads(data)
        listing = json.loads(ask("/api/sites")[1])
        self.assertEqual(listing["sites"][0]["series"], listing["sites"][1]["series"])
        seq = read(first)
        self.assertEqual((seq["first"], seq["last"], seq["days"], seq["total"]), ("2025-11-03", "2026-08-04", 6, 7))
        self.assertEqual(seq["mark"], read(second)["mark"])
        self.assertEqual([p["source"] for p in seq["pictures"]], [winter, a, c, d, e, summer])
        self.assertNotIn(private, json.dumps(seq))
        self.assertEqual(read(second, "&fenced=1")["last"], "2026-09-06")
        self.assertEqual([p["source"] for p in read(first, "&all=1")["pictures"]], [winter, a, b, c, d, e, summer])
        self.assertEqual(json.loads(ask("/api/sites/site?series=1&id=" + second)[1])["lapse"]["mark"], seq["mark"])
        self.assertEqual([p["from"] for p in seq["pictures"]], ["whole", "lapse", "lapse", "lapse", "lapse", "whole"])
        self.assertEqual([p["day"] for p in seq["pictures"] if p.get("change")], ["2026-01-02", "2026-03-04", "2026-08-04"])
        code, data, _ = ask("/api/sites/lapse", {"site": first, "owner": second, "day": "2026-03-04", "view": None})
        self.assertEqual((code, json.loads(data)["site"]), (200, first))
        self.assertNotIn("2026-03-04", [p["day"] for p in read(first)["pictures"]])
        self.assertEqual(ask("/api/sites/film", {"site": first, "mark": seq["mark"], "series": True, "how": "original"})[0], 400)

    def test_film_checks_every_source_and_keeps_the_transition_and_picture_order(self):
        a, _, c, d, e, _ = self.ids
        first = self.site("hood", a, c)
        self.site("hood", d, e)
        extra = self.add(16, "2026-07-02T12:00:00", fences=["private"])
        self.put("label", extra)
        seq = page_lapse.one(self.ws, first, fenced=True, series=True)
        body = {"site": first, "fenced": True, "mark": seq["mark"], "series": True, "how": "original"}
        def held(ws, site, mark):
            return {"behind": False, "pictures": [{"view": v["view"], "place": {}, "said": False} for v in site["views"]]}
        def film(pictures, made, **kw):
            Path(made).write_bytes(b"sample")
            return {"seconds": 10}
        with mock.patch.object(photo_lapse, "_held", side_effect=held), mock.patch.object(photo_lapse.drawing, "film", side_effect=film) as render:
            output = page_lapse.film(self.ws, body)
            rows = render.call_args.args[0]
            self.assertEqual([i for i, r in enumerate(rows) if r.get("change")], [2, 4])
            self.assertEqual(rows[-1]["day"], "Month 7")
            manifest = json.loads(Path(output["path"]).with_suffix(".json").read_text())
            self.assertEqual([r["view"] for r in manifest["pictures"]], [r["view"] for r in seq["pictures"]])
            self.assertNotIn("window", manifest)
            workspace.set_fence_policy(self.ws.root, "private", ["ai", "export"])
            with self.assertRaisesRegex(CollatorError, "fenced"):
                page_lapse.film(workspace.open_workspace(self.ws.root), body)
            self.assertEqual(render.call_count, 1)
