"""Several windows onto a painted panel, shown in one timeline."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_page_days
import test_page_lapse
import test_page_sites
from collator import CollatorError, page_lapse, page_sites, photo_lapse, photo_series, photo_sites, workspace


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


def adjustment():
    return {"bend": {"n": 5, "x": [0] * 25, "y": [0] * 25}, "light": {"n": 4, **{c: [0] * 16 for c in "rgb"}}}


class SeriesTests(unittest.TestCase):
    def test_a_rough_match_only_becomes_a_picture_after_both_checks(self):
        s = site(1, ["2026-01-01", "2026-03-01"], refused=set())
        row = site(2, ["2026-04-01"])["views"][0]
        pool = {r["view"]: {**r, "pixels": r["source"], "sharp": .4, "aspect": 1,
                            "map": s["map"], "subject": s["subject"]} for r in [*s["views"], row]}
        card = {"apart": False, "places": [s["place"]]}
        cards = {v["source"]: {"apart": False, "places": []} for v in s["views"]}
        pair = (pool[s["anchor"]]["pixels"], row["source"])
        rough = {"alike": .7, "log_chance": -7, "a": [2, 0], "b": [0, 0]}

        def trials(fit, place=card):
            s.pop("lapse_trials", None)
            photo_sites._lapse_trials([s], pool, {**cards, row["source"]: place}, {}, {}, {pair: fit})
            return s.get("lapse_trials", [])

        for change in ({"holds": False}, {"mirror": True}, {"alike": .1}):
            self.assertFalse(trials({**rough, **change}))
        self.assertFalse(trials(rough, {**card, "places": [{**s["place"], "side": "other"}]}))
        s["refused"].add(row["view"])
        self.assertFalse(trials(rough))
        s["refused"].clear()
        chart = mock.Mock()
        chart.above.return_value = ["wall"]
        wide = {**s, "place": {"region": "wall"}, "views": [row]}
        photo_sites._lapse_trials([s, wide], pool, {**cards, row["source"]: card}, {}, {"shop": chart}, {pair: rough})
        self.assertEqual(len(s.pop("lapse_trials")), 1)
        wide["place"]["region"] = "elsewhere"
        photo_sites._lapse_trials([s, wide], pool, {**cards, row["source"]: card}, {}, {"shop": chart}, {pair: rough})
        self.assertNotIn("lapse_trials", s)
        trial, = trials(rough)
        self.assertEqual(trial["fit"]["a"], [.5, 0])
        self.assertEqual(len(s["views"]), 2)
        saved = made(s)

        def series(extra):
            return photo_series.plan([s], extra, {s["id"]: saved}, all_photos=True)
        self.assertEqual((series([row])["considered"], series([row])["total"]), (3, 2))
        saved["pictures"].append({**row, "said": False})
        self.assertEqual(series([row])["total"], 3)
        self.assertEqual(series([])["total"], 2, "a placement excluded from this view cannot supply a trial")

    def test_an_omitted_date_supplied_only_by_a_trial_is_respected_during_preparation(self):
        shared = "2026-02-01"
        a, b = site(1, ["2026-01-01"]), site(2, [shared, "2026-03-01"])
        trial = site(3, [shared])["views"][0]
        a.update(lapse_trials=[trial], said_days={shared: photo_lapse.OUT})
        lapses = {a["id"]: {"ready": False, "days": 2}, b["id"]: made(b)}
        for every in (False, True):
            seq = photo_series.plan([a, b], [], lapses, all_photos=every)
            self.assertEqual([r["day"] for r in seq["pictures"]], ["2026-03-01"])
            self.assertEqual([r["why"] for r in seq["left_out"]], ["new", "said"])

    def test_only_confirmed_never_lists_a_filtered_trial_even_if_its_date_was_withheld(self):
        a = site(1, ["2026-01-01", "2026-02-01"])
        b = site(2, ["2026-03-01", "2026-04-01"])
        for day in ("2026-03-01", "2026-05-01"):
            trial = site(3, [day])["views"][0]
            a.update(lapse_trials=[trial], said_days={day: photo_lapse.OUT})
            pool = {"series": ({("shop", "sample", "panel", None, None): [(trial, "seen")]}, {})}
            (members, offered, _), = photo_series.groups([a, b], pool, confirmed=True)
            for first in (made(a), {"ready": False, "days": 3}):
                seq = photo_series.plan(members, offered, {a["id"]: first, b["id"]: made(b)})
                self.assertNotIn(trial["source"], json.dumps(seq))
                self.assertEqual(seq["days"], 4)
                self.assertNotIn(day, [r["day"] for r in seq["pictures"]])

    def test_pending_work_is_not_a_failed_alignment(self):
        s = site(1, ["2026-01-01", "2026-02-01"])
        seq = photo_series.plan([s], [], {s["id"]: {"ready": False, "days": 2}})
        self.assertEqual((seq["ready"], seq["behind"]), (False, True))
        self.assertEqual([r["why"] for r in seq["left_out"]], ["new", "new"])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_comparison_counts_and_actions_for_excluded_days(self):
        got = test_page_lapse.scripted(page_lapse.JS, ("lpEnds", "lpNote"), """
            const LP = {how:"normalized"}, lbMany = (n, what) => n + " " + what + "s";
            const d = {id: "a", lead: "b", total: 3, considered: 7, pictures: [{}, {}]};
            JSON.stringify(lpNote(lpEnds(d)))
        """)
        self.assertIn("3 of 7 pictures", got)
        self.assertNotIn('"Show this day"', page_lapse.JS)
        self.assertIn('"Let Collator choose"', page_lapse.JS)

    def test_each_instrument_keeps_its_own_choice_and_its_own_reasons(self):
        days = ["2026-01-01", "2026-03-01", "2026-04-01"]
        s = site(1, days * 2 + days[:1], kind="close", modalities={"lens": 3, "microscope": 4})
        s["window"]["set_by"] = "person"
        views = s["views"]
        for i, v in enumerate(views):
            v.update(modality="lens" if i < 3 else "microscope", covers=1., sharp=.8, fit={"a": [1, 0], "b": [0, 0], "aspects": [1., 1.]})
        s["said_days"] = {days[0]: views[0]["view"]}

        def study(rows, wide, box):
            self.assertEqual(len({r[0]["path"] for r in rows}), 1)
            lens = rows[0][0]["path"] == "lens"
            chosen = [1, 2] if lens else [1, 2, 3]
            return {"pictures": [{"at": i, **adjustment()} for i in chosen],
                    "alternates": [] if lens else [{"at": 0, **adjustment()}],
                    "box": box, "left_out": [{"at": 0, "why": "blurred"}] if lens else [], "missed": []}

        ws = mock.Mock()
        words = {v["view"]: v["modality"] for v in views}
        with mock.patch.object(photo_lapse, "Kept") as store, mock.patch.object(photo_lapse, "_draw_ahead"), \
                mock.patch.object(photo_lapse.sources, "load_meta", return_value={}), mock.patch.object(photo_lapse, "_filed", return_value="test"), \
                mock.patch.object(photo_lapse.photo_fits, "path_of", side_effect=lambda ws, key, *_: words[key]), \
                mock.patch.object(photo_lapse.drawing, "study", side_effect=study) as solve:
            result = photo_lapse.work_out(ws, s)
            self.assertEqual(solve.call_count, 2)
            store.return_value.of.return_value = [("test", json.dumps(result))]
            saved = photo_lapse.of(ws, s)
        grouped = photo_series.groups([s], {"series": ({}, {})})
        lens, scope = [photo_series.plan(group, [], {s["id"]: saved}) for group, _, _ in grouped]
        with self.subTest("different choices"):
            self.assertEqual([r["view"] for r in scope["pictures"]], [views[i]["view"] for i in [6, 4, 5]])
            self.assertEqual(scope["total"], 4)
        with self.subTest("separate reasons"):
            self.assertEqual([r["why"] for r in lens["left_out"]], ["blurred"])
            self.assertEqual(len(lens["pictures"]), 2)
        with self.subTest("both representatives"):
            self.assertEqual(len(saved["pictures"]), 5)

    def test_an_omission_cannot_hide_another_instruments_picture_at_another_site(self):
        jan, mar, apr = "2026-01-01", "2026-03-01", "2026-04-01"
        a = site(1, [jan, mar, mar, apr], kind="close", modalities={"microscope": 2, "lens": 2}, said_days={jan: photo_lapse.OUT})
        b = site(2, [jan, mar], kind="close", modalities={"lens": 2})
        for v, word in zip(a["views"] + b["views"], ["microscope"] * 2 + ["lens"] * 4):
            v["modality"] = word
        groups = photo_series.groups([a, b], {"series": ({}, {})})
        group = next(g for g, _, _ in groups if g[0]["modality"] == "lens")
        seq = photo_series.plan(group, [], {s["id"]: made(s) for s in (a, b)})
        self.assertEqual([row["day"] for row in seq["pictures"]], [jan, mar, apr])

    def test_an_instrument_cache_cannot_stand_in_for_reclassified_photos(self):
        s = site(1, ["2026-01-01", "2026-03-01"], kind="close")
        s["window"]["set_by"] = "person"
        for v in s["views"]:
            v.update(modality="microscope", fit={"a": [1, 0], "b": [0, 0]})
        solved = {"pictures": [{"view": v["view"], "how": adjustment()} for v in s["views"]],
                  "window": s["window"]["close"], "stills": {}, "left_out": [], "alternates": [], "missed": []}
        ws = mock.Mock()
        with mock.patch.object(photo_lapse, "Kept") as store, mock.patch.object(photo_lapse, "_draw_ahead"), \
                mock.patch.object(photo_lapse, "_solve", return_value=solved), mock.patch.object(photo_lapse.photo_frames, "mark", return_value=None):
            key = photo_lapse._filed(ws, s)
            result = photo_lapse.work_out(ws, s)
            store.return_value.of.return_value = [(key, json.dumps(result))]
            self.assertTrue(photo_lapse.of(ws, s)["ready"])
            s["kind"] = "photo"
            for v in s["views"]:
                v["kind"] = "photo"
                del v["modality"]
            self.assertEqual(photo_lapse.of(ws, s), {"ready": False, "days": 2})

    def test_cached_adjustments_require_every_value_of_both_grids(self):
        def saved(how):
            return photo_lapse._saved(json.dumps({"stills": {}, "pictures": [{"how": adjustment()}],
                                                  "alternates": [{"how": how}]}))
        self.assertIsNotNone(saved(adjustment()))
        for name, axis in (("bend", "y"), ("light", "b")):
            how = adjustment()
            how[name][axis][0] = 64
            self.assertIsNone(saved(how))
            how[name][axis][0] = float("nan")
            self.assertIsNone(saved(how))
            how[name][axis].pop(0)
            self.assertIsNone(saved(how))
            del how[name]
            self.assertIsNone(saved(how))

    def test_one_still_per_clip_keeps_the_refined_frame_and_other_photos(self):
        s = site(1, ["2026-02-01", "2026-02-01", "2026-05-02"])
        clip = s["views"][0]
        clip.update(kind="still", at_ms=1000, view=clip["source"] + "#frame:1000")
        s["anchor"] = clip["view"]
        lapse = made(s)
        lapse["alternates"] = [lapse["pictures"].pop(1)]
        refined = lapse["pictures"][0]
        refined.update(view=clip["source"] + "#frame:1040", at_ms=1040, frame=True)
        sharpest = {**clip, "view": clip["source"] + "#frame:2000", "at_ms": 2000, "sharp": 1}
        for every in (False, True):
            seq = photo_series.plan([s], [sharpest], {s["id"]: lapse}, all_photos=every)
            self.assertEqual(seq["total"], 3)
            self.assertEqual([p["at_ms"] for p in seq["pictures"] if p["kind"] == "still"], [1040])
            self.assertEqual(seq["pictures"][0]["of"], 2)
            self.assertEqual(len(seq["pictures"]), 3 if every else 2)

    def test_an_unaligned_clip_never_plays_even_without_a_map_place(self):
        s = site(1, ["2026-02-01", "2026-05-02"], place=None)
        for row in s["views"]:
            row.update(kind="still", at_ms=1000, view=row["source"] + "#frame:1000", fit=None)
        s["anchor"] = s["views"][0]["view"]
        for every in (False, True):
            seq = photo_series.plan([s], [], {}, all_photos=every)
            self.assertIsNotNone(seq)
            self.assertEqual(seq["pictures"], [])
            self.assertEqual([p["why"] for p in seq["left_out"]], ["unaligned"] * 2)

    @unittest.skipUnless(sys.platform == "darwin", "JavaScript")
    def test_filtering_placements_keeps_the_mark_for_an_unmapped_site(self):
        got = test_page_lapse.scripted(page_sites.JS + page_lapse.JS, ("siPlaced", "lpHas", "lpAvailable"), """
            const RG = {checked: true}, series = [{lead: "s", ready: true, pictures: 2}];
            const s = {id: "s", series, modalities: {lens: 2, microscope: 2}};
            JSON.stringify([lpAvailable(s), lpAvailable({...s, place: {region: "panel"}}),
                            lpAvailable({...s, place: {region: "panel"}, confirmed: series})])""")
        self.assertEqual(got, [True, False, True])

    def test_a_failed_alignment_never_plays_even_with_a_site_fit(self):
        s = site(1, ["2026-01-12", "2026-03-10", "2026-05-11"])
        s["views"][1]["fit"] = {"aspects": [1, 1]}
        saved = made(s)
        saved["left_out"] = [{**saved["pictures"].pop(1), "why": "turned"}]
        seq = photo_series.plan([s], [], {s["id"]: saved})
        self.assertEqual([r["day"] for r in seq["pictures"]], ["2026-01-12", "2026-05-11"])
        self.assertEqual([r["why"] for r in seq["left_out"]], ["turned"])

    def test_a_shared_picture_keeps_the_count_in_either_window(self):
        days = ["2025-01-01", "2025-01-02", "2025-01-03"]
        a, b = site(1, [days[1], "2025-01-04", "2025-01-05"]), site(2, days)
        for s in (a, b):
            for v in s["views"]:
                v["fit"] = {"aspects": [1, 1]}
        a["views"][0] = b["views"][1]
        a["anchor"] = a["views"][0]["view"]
        rows = photo_series.plan([a, b], [], {s["id"]: made(s) for s in (a, b)})["pictures"]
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
                seq = [photo_series.plan(members, photos, {s["id"]: made(s)}, separate) for members, photos, separate in found]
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

    def test_all_photos_requires_a_measured_adjustment_for_each_same_day_alternate(self):
        first = site(1, ["2026-02-01"] * 3 + ["2026-05-02"])
        for row in first["views"][1:3]:
            row["best_of_day"] = False
        first["views"][1]["fit"] = {"aspects": [1, 1]}
        first["views"][-1]["fit"] = {"aspects": [1, 1]}
        saved = made(first)
        saved["alternates"] = [saved["pictures"][1]]
        saved["pictures"] = saved["pictures"][::3]
        def plan(all_photos):
            return photo_series.plan([first], [], {first["id"]: saved}, all_photos=all_photos)
        self.assertEqual([p["from"] for p in plan(True)["pictures"]], ["lapse"] * 3)
        self.assertEqual([p["from"] for p in plan(False)["pictures"]], ["lapse", "lapse"])
        self.assertEqual(plan(False)["total"], 3)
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

    def test_an_explicit_instrument_uses_the_same_player_with_or_without_the_series_flag(self):
        sid = self.site(None, *self.ids[:3])
        with mock.patch.object(page_sites, "_site", return_value=({"id": sid, "name": "Panel", "place": None,
                                                                   "modalities": {"lens": 2, "microscope": 2}}, None)), \
                mock.patch.object(page_lapse, "series_of", return_value={"ready": True, "behind": False, "modality": "lens"}) as plan:
            for series in (False, True):
                self.assertEqual(page_lapse.one(self.ws, sid, series=series, modality="lens")["modality"], "lens")
                self.assertEqual(plan.call_args.args[-1], "lens")
            with self.assertRaisesRegex(CollatorError, "instrument"):
                page_lapse.one(self.ws, sid)
            with self.assertRaisesRegex(CollatorError, "instrument"):
                page_lapse.one(self.ws, sid, series=True)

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

    def test_grouped_player_omits_unverified_dates_and_filters_fenced_photos(self):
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
        self.assertEqual((seq["first"], seq["last"], seq["days"], seq["total"]), ("2026-01-02", "2026-03-05", 6, 4))
        self.assertEqual(seq["mark"], read(second)["mark"])
        self.assertEqual([p["source"] for p in seq["pictures"]], [a, c, d, e])
        self.assertNotIn(private, json.dumps(seq))
        self.assertEqual([r["why"] for r in seq["left_out"]], ["unaligned"] * 2)
        self.assertEqual(read(second, "&fenced=1")["left_out"][-1]["source"], private)
        self.assertEqual([p["source"] for p in read(first, "&all=1")["pictures"]], [a, c, d, e])
        self.assertEqual(json.loads(ask("/api/sites/site?series=1&id=" + second)[1])["lapse"]["mark"], seq["mark"])
        self.assertEqual([p["from"] for p in seq["pictures"]], ["lapse"] * 4)
        self.assertEqual([p["day"] for p in seq["pictures"] if p.get("change")], ["2026-03-04"])
        code, data, _ = ask("/api/sites/lapse", {"site": first, "owner": second, "day": "2026-03-04", "view": None})
        self.assertEqual((code, json.loads(data)["site"]), (200, first))
        self.assertNotIn("2026-03-04", [p["day"] for p in read(first)["pictures"]])
        self.assertEqual(ask("/api/sites/film", {"site": first, "mark": seq["mark"], "series": True, "how": "original"})[0], 400)

    def test_no_unadjusted_or_stale_picture_can_be_saved_even_in_original_mode(self):
        s = site(1, ["2026-01-01", "2026-02-01"])
        seq = photo_series.plan([s], [], {s["id"]: made(s)})
        entries = [{"view": v["view"], "how": adjustment()} for v in s["views"]]
        held = {"behind": False, "pictures": entries[:1], "alternates": entries[1:]}
        with mock.patch.object(photo_lapse, "_held", return_value=held), mock.patch.object(photo_lapse, "_video") as render:
            def film():
                photo_lapse.series_film(self.ws, [s], seq, seq["mark"], "original")
            film()
            self.assertEqual(render.call_count, 1)
            for changes in ({"from": "whole"}, {"from": "site"}, {"mark": "stale"}):
                with mock.patch.dict(seq["pictures"][1], changes), self.assertRaises(CollatorError):
                    film()
            del entries[1]["how"]["light"]
            with self.assertRaises(CollatorError):
                film()
            self.assertEqual(render.call_count, 1)

    def test_film_checks_every_source_and_keeps_the_transition_and_picture_order(self):
        a, _, c, d, e, _ = self.ids
        first = self.site("hood", a, c)
        extra = self.add(16, "2026-07-02T12:00:00", fences=["private"])
        self.site("hood", d, e, extra)
        self.put("label", extra)
        seq = page_lapse.one(self.ws, first, fenced=True, series=True)
        body = {"site": first, "fenced": True, "mark": seq["mark"], "series": True, "how": "original"}
        def held(ws, site, mark):
            how = adjustment()
            return {"behind": False, "pictures": [{"view": v["view"], "place": {}, "how": how, "said": False} for v in site["views"]]}
        def film(pictures, made, **kw):
            Path(made).write_bytes(b"sample")
            return {"seconds": 10}
        with mock.patch.object(photo_lapse, "_held", side_effect=held), mock.patch.object(photo_lapse.drawing, "film", side_effect=film) as render:
            output = page_lapse.film(self.ws, body)
            rows = render.call_args.args[0]
            self.assertEqual([i for i, r in enumerate(rows) if r.get("change")], [2])
            self.assertEqual(rows[-1]["day"], "Month 7")
            manifest = json.loads(Path(output["path"]).with_suffix(".json").read_text())
            self.assertEqual([r["view"] for r in manifest["pictures"]], [r["view"] for r in seq["pictures"]])
            self.assertNotIn("window", manifest)
            workspace.set_fence_policy(self.ws.root, "private", ["ai", "export"])
            with self.assertRaisesRegex(CollatorError, "fenced"):
                page_lapse.film(workspace.open_workspace(self.ws.root), body)
            self.assertEqual(render.call_count, 1)
