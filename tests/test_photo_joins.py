"""What many pairs of views together show to be one place: the views brought to a site, the sites offered as one, and how
a person's word lays them. On numbers alone, and on invented photos of invented painted panels."""
import cmath
import itertools
import json
import math
import os
import sys
import unittest
from unittest import mock

from collator import CollatorError, clip_stills, media, photo_auto, photo_fits, photo_joins, photo_lapse, photo_lay, photo_regions, photo_sites, workspace
from extractors import lapse as drawing, visual
from test_media import clip
from test_photo_lapse import simple
from test_photo_sites import Shot, SiteTests as Panels, lies, under


def way(x=0.0, y=0.0, scale=1.0, turn=0.0):
    a = scale * cmath.exp(1j * math.radians(turn))
    return photo_fits._shaped(a, complex(x, y), False)


PART = [0.1, 0.1, 0.8]


def link(first, second, x=0.0, chance=-16.0, alike=0.5, around=((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))):
    return [first, second, [1.0, 0.0], [x, 0.0], 30, chance, alike, list(around)]


def bridge(first, second, x=0.0, links=None, bears=None, beside=(), quarters=None, **more):
    """Five fits between two sites, or of one view with four of a site, that all shift the one by `x` on the other."""
    alone = "z" in (first, second)
    if links is None:
        links = [(first, f"{second[0]}{n}") if first == "z" else (f"{first[0]}{n}", second) if second == "z" else (f"{first[0]}{n}", f"{second[0]}{m}")
                 for n, m in ((0, 0), (1, 1), (2, 2), (3, 3), (1, 2))[:4 if alone else 5]]
    links = [link(*pair, x, **more) if len(pair) == 2 else pair for pair in links]
    if bears is None:
        bears = [] if alone else [link(f"{first[0]}{n}", f"{second[0]}{m}", x) for n in range(4) for m in range(4)]
    left, top, side = PART
    quarters = [[[left + dx, top + dy, side / 2], list(range(len(links)))] for dx in (0, side / 2) for dy in (0, side / 2)] if quarters is None else quarters
    return {"first": first, "second": second, "part": PART, "alone": alone, "links": links, "bears": bears, "beside": list(beside), "quarters": quarters}


def same(*pairs):
    return {tuple(pair.split()): "same" for pair in pairs}


SAID = same("b0 a0")


class BringTests(unittest.TestCase):
    """Which bridges join, on sites made of numbers: three of four views each, "a0" to "c3", and one view in none, "z"."""

    def setUp(self):
        self.names = [f"{site}{n}" for site in "abc" for n in range(4)] + ["z"]
        self.views = {v: {"view": v, "pixels": "p" + v, "source": v, "track": None, "group": "photo", "map": "m", "subject": "s", "aspect": 1.0,
                          "order": n, "kind": "photo", "height": 1000, "at_ms": None, "sharp": 0.5, "when": f"2026-03-{n + 1:02d}T10:00:00"} for n, v in enumerate(self.names)}
        self.found = {("p" + v, "p" + w): lies(0.01) for v, w in itertools.combinations(self.names, 2) if v[0] == w[0]}
        self.graph = photo_sites._graph(self.views, self.found, {})

    def sites(self, *bridges, words=(), fits=None, windows=None, views=None):
        views = views or self.views
        graph = photo_sites._graph(views, self.found, fits or {})
        found = photo_sites._found(views, graph, dict(words), fits or {}, {}, windows, list(bridges))
        self.assertEqual(len({site["number"] for site in found}), len(found))
        return {site["anchor"]: site for site in found}

    def rows(self, site, windows=None):
        return {row["view"]: row for row in photo_sites._members(site, self.views, windows or {}, {}, {})[0]}

    def at(self, site, view):
        return photo_fits.carry(site["reached"][view], (0.5, 0.5))[0]

    def test_two_sites_stay_two_until_a_person_says_they_are_one(self):
        for given in (bridge("b0", "a0", 0.05), bridge("a0", "b0", -0.05)):
            sites = self.sites(given)
            self.assertEqual(sorted(sites), ["a0", "b0", "c0"])
            self.assertEqual([site.get("likely") for site in sites.values()],
                             [{"b0": {"sure": 0.969, "pairs": 5, "days": 8}}, {"a0": {"sure": 0.969, "pairs": 5, "days": 8}}, None])
            plain = self.sites()
            for name, site in sites.items():
                self.assertEqual((site["reached"], site["core"], site["square"], site["also"]), (plain[name]["reached"], plain[name]["core"], plain[name]["square"], []))
        self.assertIsNone(self.sites(bridge("b0", "a0", 0.05), words={("b2", "a1"): "apart"})["a0"].get("likely"))

    def test_a_persons_word_lays_one_site_on_the_other_by_the_bridge(self):
        for given in (bridge("b0", "a0", 0.05), bridge("a0", "b0", -0.05)):
            sites = self.sites(given, words=same("b2 a1"))
            self.assertEqual(sorted(sites), ["a0", "c0"])
            one = sites["a0"]
            self.assertEqual(sorted(one["core"]), self.names[:8])
            self.assertEqual(one["also"], [photo_sites.site_id("b0")])
            self.assertAlmostEqual(self.at(one, "b0"), 0.55)
            self.assertAlmostEqual(self.at(one, "b2"), 0.54)
            self.assertEqual(one["brought"], {v: {"site": photo_sites.site_id("b0"), "sure": 0.969, "pairs": 5, "days": 8} for v in self.names[4:8]})
            self.assertFalse(one["unlined"])
            self.assertEqual({row["joined"] for v, row in self.rows(one).items() if v[0] == "b"}, {"person"})
        plain = self.sites(words=SAID)["a0"]
        self.assertEqual({row["fit"]["basis"] for v, row in self.rows(plain).items() if v[0] == "b"}, {"window"}, "with no bridge, by its window alone")

    def test_a_row_of_neighbors_is_not_one_site(self):
        links = [bridge("c0", "b0", 0.05), bridge("b0", "a0", 0.05)]
        for given in (links, links[::-1]):
            sites = self.sites(*given, words=SAID)
            self.assertEqual(sorted(sites), ["a0", "c0"], "nothing leads from c to a but b")
            self.assertEqual(sites["a0"]["also"], [photo_sites.site_id("b0")])
            self.assertEqual({"b0", "c0"} - set(sites["a0"]["likely"]), set(), "what was offered to b is offered still")
            by_way = self.rows(self.sites(*given, words=same("b0 a0", "c0 b0"))["a0"])["c1"]
            self.assertEqual((by_way["fit"]["basis"], by_way["brought"]["pairs"]), ("marks", 5), "c is laid by way of b")
            self.assertAlmostEqual(photo_fits.carry(by_way["fit"], (0.5, 0.5))[0], 0.59)
            sites = self.sites(*given, bridge("c0", "a0", 0.1), words=same("b0 a0", "c0 b0"))
            self.assertEqual(list(sites), ["a0"])
            self.assertAlmostEqual(self.at(sites["a0"], "c0"), 0.6)
            self.assertEqual(sorted(sites["a0"]["also"]), sorted(map(photo_sites.site_id, ("b0", "c0"))))

    def test_what_many_pairs_show_is_offered_first(self):
        sites = [{"id": photo_sites.site_id(v), "also": [], "kind": "photo", "subject": "s", "map": "m", "refused": set(), "place": {"region": None}, "related": None,
                  "views": [{"view": f"{v[0]}{n}", "core": True} for n in range(4)] + [{"view": "z", "core": True}] * (v in ("a0", "b0"))} for v in ("a0", "b0", "c0", "d0")]
        near = {"a1": {"c1": 0.1, "d1": 0.2}, "b1": {"c1": 0.1}}
        photo_sites._offers(sites, self.views, {}, near)
        plain = [site["offers"] for site in sites]
        self.assertEqual([len(offers) for offers in plain], [2, 1, 2, 1])
        for one, other in ((0, 1), (1, 0)):
            sites[one]["likely"] = {("a0", "b0")[other]: {"sure": 0.5, "pairs": 5, "days": 8}}
        photo_sites._offers(sites, self.views, {}, near)
        for n, site in enumerate(sites):
            strong = [{"site": sites[1 - n]["id"], "sure": 0.5, "shown_by": {"pairs": 5, "days": 8}}] if n < 2 else []
            self.assertEqual(site["offers"], strong + plain[n], "though both hold a view of the two, and others look surer")
        sites[0]["refused"] = {"b1"}
        photo_sites._offers(sites, self.views, {}, near)
        self.assertEqual([site["offers"] for site in sites], plain)

    def test_a_view_in_no_site_is_brought_to_one(self):
        site = self.sites(bridge("z", "b0", 0.1))["b0"]
        self.assertEqual(site["brought"], {"z": {"site": None, "sure": 0.938, "pairs": 4, "days": 5}})
        self.assertIn("z", site["core"])
        self.assertAlmostEqual(self.at(site, "z"), 0.6)
        self.assertNotIn("z", self.sites(bridge("z", "b0", 0.9))["b0"]["reached"], "it shows too little of the window")
        aside = [link("z", f"b{n}", 0.1, around=((0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0))) for n in range(4)]
        self.assertNotIn("z", self.sites(bridge("z", "b0", links=aside))["b0"]["reached"], "no marks say so at the middle")

    def test_a_bridge_joins_only_where_it_holds(self):
        def seen(*spots):
            return [[spot, list(range(4))] for spot in spots]

        for quarters in ([], seen([0.0, 0.0, 0.2]), seen([0.8, 0.0, 0.2], [0.8, 0.8, 0.2])):
            self.assertIsNone(self.sites(bridge("b0", "a0", 0.05, quarters=quarters))["a0"].get("likely"))
            for given in (bridge("z", "b0", 0.1, quarters=quarters), bridge("b0", "z", -0.1, quarters=quarters)):
                self.assertNotIn("z", self.sites(given)["b0"]["reached"])
        self.assertIn("z", self.sites(bridge("b0", "z", -0.1, quarters=seen([0.0, 0.0, 0.5], [0.0, 0.5, 0.5])))["b0"]["reached"])

    def test_the_stills_of_both_sites_stay(self):
        for v in ("a1", "a2", "b1", "b2"):
            self.views[v].update(kind="still", source="clip", track=3, at_ms=1000 * self.views[v]["order"], steady=0.5, sharp=0.9 if v[1] == "1" else 0.4)
        for v in ("b1", "b2"):
            self.views[v]["source"] = "clip 2"
        site = self.sites(bridge("b0", "a0", 0.05), words=SAID)["a0"]
        rows, *_ = photo_sites._members(site, self.views, {}, {}, {})
        for row in rows:
            row["said"] = False
        self.assertEqual({row["view"] for row in photo_sites._one_a_track(rows, site["stills"]) if row["kind"] == "still"}, {"a1", "b1"})

    def test_a_weak_bridge_shows_nothing(self):
        for weak in ({"chance": -7.0}, {"alike": photo_joins.ALIKE - 0.01}):
            self.assertIsNone(self.sites(bridge("b0", "a0", **weak))["a0"].get("likely"))
            rows = self.rows(self.sites(bridge("b0", "a0", **weak), words=SAID)["a0"])
            self.assertEqual(rows["b1"]["fit"]["basis"], "window")

    def test_bridges_that_lead_two_ways_show_nothing(self):
        ways = bridge("b0", "a0", 0.05), bridge("c0", "a0", 0.05), bridge("c0", "b0", 0.4)
        for site in self.sites(*ways).values():
            self.assertFalse(site.get("likely"), "one of the three is wrong, and none says which")
        for site in self.sites(*ways[:2], bridge("c0", "b0", 0.0)).values():
            self.assertEqual(len(site["likely"]), 2)

    def test_sites_that_overlap_without_sharing_a_window_are_not_offered_as_one(self):
        for x in (0.95, 0.6, 0.45):
            self.assertIsNone(self.sites(bridge("b0", "a0", x))["a0"].get("likely"))

    def test_the_window_stays_inside_the_anchor_and_stands_for_both(self):
        for x in (-0.3, 0.0, 0.2, 0.3):
            for site in self.sites(bridge("b0", "a0", x), words=SAID).values():
                left, top, side = photo_sites._framed(site, self.views, {})[0]
                self.assertGreaterEqual(min(left, top), 0.0)
                self.assertLessEqual(max(left, top) + side, 1.0 + 1e-9)
                for row in self.rows(site).values():
                    self.assertGreaterEqual(row["covers"], 0.5)

    def test_a_view_that_nothing_bears_out_is_not_lined_up(self):
        links = [("b0", "a0"), ("b1", "a1"), ("b2", "a2"), ("b0", "a1"), ("b1", "a2")]

        def bears(*of_b3, some=("b0", "b1", "b2")):
            return [link(v, f"a{m}", 0.05) for v in some for m in range(4)] + list(of_b3)

        site = self.sites(bridge("b0", "a0", 0.05, links, bears()), words=SAID)["a0"]
        rows = self.rows(site)
        self.assertEqual({v for v, row in rows.items() if not row["fit"]}, {"b3"})
        self.assertEqual((rows["b3"]["covers"], rows["b3"]["brought"]["pairs"]), (0.0, 5))
        # Two fits that agree put it where they lead; one that stands alone, or whose pictures do not agree, does not.
        for given, lands in ((bears(link("b3", "a1", 0.2), link("b3", "a2", 0.21)), 0.69), (bears(link("b3", "a1", 0.35)), None), (bears(link("b3", "a1", 0.05, alike=0.01)), None),
                             (bears(link("b3", "a1", 0.05, around=((0.0, 0.0), (0.3, 0.0), (0.3, 1.0), (0.0, 1.0)))), None),
                             (bears(link("b3", "a1", 0.06)), 0.54)):
            row = self.rows(self.sites(bridge("b0", "a0", 0.05, links, given), words=SAID)["a0"])["b3"]
            self.assertEqual(row["fit"] is not None, lands is not None)
            if lands:
                self.assertAlmostEqual(photo_fits.carry(row["fit"], (0.5, 0.5))[0], lands, delta=0.011)
        # So does one with a view of its own site that is lined up.
        row = self.rows(self.sites(bridge("b0", "a0", 0.05, links, bears(), [link("b3", "b1", 0.01)]), words=SAID)["a0"])["b3"]
        self.assertAlmostEqual(photo_fits.carry(row["fit"], (0.5, 0.5))[0], 0.54)
        few = self.sites(bridge("b0", "a0", 0.05, [("b0", "a0"), ("b0", "a1"), ("b1", "a2")], bears(some=("b0", "b1"))))
        self.assertIsNone(few["a0"].get("likely"), "half of them is too few")

    def test_how_a_view_lies_in_its_site_is_part_of_what_the_bridges_rest_on(self):
        def name(turn):
            rows = self.sites(fits={("a1", "a0"): way(0.01, turn=turn)}).values()
            return photo_joins.mark_of(list(rows), self.views), [(site["anchor"], sorted(site["core"]), len(site["reached"])) for site in rows]

        (one, held), (again, _), (other, as_many) = name(2.0), name(2.0), name(-2.0)
        self.assertEqual((one, held), (again, as_many))
        self.assertNotEqual(one, other)

    def test_views_of_a_joined_site_that_nothing_bears_out_are_not_lined_up_by_the_others(self):
        links = [("b0", "a0"), ("b1", "a1"), ("b0", "a1")]
        some = [link(v, f"a{m}", 0.05) for v in ("b0", "b1") for m in range(4)]
        given = bridge("b0", "a0", 0.05, links, some)
        self.assertIsNone(self.sites(given)["a0"].get("likely"), "half of them is too few to offer")
        one = self.sites(given, words=SAID)["a0"]
        self.assertEqual([group["anchor"] for group in one["groups"]], ["b0"])
        rows = self.rows(one)
        self.assertEqual({v: row["fit"] and row["fit"]["basis"] for v, row in rows.items() if v[0] == "b"}, {"b0": "marks", "b1": "marks", "b2": None, "b3": None})
        self.assertEqual((rows["b2"]["covers"], rows["b2"]["sure"], rows["b2"]["brought"]["pairs"], rows["b2"]["joined"]), (0.0, 0.0, 3, "person"))
        self.assertAlmostEqual(photo_fits.carry(rows["b1"]["fit"], (0.5, 0.5))[0], 0.54)
        # A third site is laid by way of a view they share only where that is lined up itself.
        third = self.sites()["c0"]
        for view, basis in (("b1", "marks"), ("b3", "window")):
            both = {**one, "groups": [*one["groups"], {**third, "reached": {**third["reached"], view: third["reached"]["c1"]}}]}
            self.assertEqual({row["fit"]["basis"] for v, row in self.rows(both).items() if v[0] == "c"}, {basis})
        # Nor does one do that the third site itself holds with no fit.
        both = {**one, "groups": [*one["groups"], {**third, "unlined": {"b1"}, "reached": {**third["reached"], "b1": third["reached"]["c1"]}}]}
        self.assertEqual({row["fit"]["basis"] for v, row in self.rows(both).items() if v[0] == "c"}, {"window"})
        # Whichever of the two is laid first.
        alone = self.sites()
        ways = [{**alone["c0"], "unlined": {"c2"}, "reached": {**alone["c0"]["reached"], "a1": alone["c0"]["reached"]["c1"]}},
                {**alone["b0"], "reached": {**alone["b0"]["reached"], "c2": alone["b0"]["reached"]["b1"]}}]
        rows = self.rows({**alone["a0"], "groups": ways})
        self.assertEqual({v: rows[v]["fit"]["basis"] for v in ("c0", "c1", "b0", "b1")}, {"c0": "marks", "c1": "marks", "b0": "window", "b1": "window"})
        # A person's own fit within the site is not asked about.
        said = self.sites(given, words=SAID, fits={("b3", "b0"): way(0.02)})["a0"]
        self.assertAlmostEqual(photo_fits.carry(self.rows(said)["b3"]["fit"], (0.5, 0.5))[0], 0.57)
        # Where no view is borne out, the site's window says where to look, and no more.
        aside = [link(f"b{n}", f"a{n}", 0.05, around=((0.0, 0.0), (0.4, 0.0), (0.4, 1.0), (0.0, 1.0))) for n in range(4)]
        rows = self.rows(self.sites(bridge("b0", "a0", 0.05, aside, []), words=SAID)["a0"])
        self.assertEqual({(row["fit"]["basis"], row["brought"] is None) for v, row in rows.items() if v[0] == "b"}, {("window", True)})

    def test_a_site_laid_by_way_of_a_shared_view_lies_where_that_view_is_shown(self):
        some = [link("b0", f"a{m}", 0.05) for m in range(4)] + [link("b3", "a0", 0.2), link("b3", "a1", 0.21)]
        one = self.sites(bridge("b0", "a0", 0.05, [("b0", "a0"), ("b3", "a1"), ("b0", "a1")], some), words=SAID)["a0"]
        third = self.sites()["c0"]
        both = {**one, "groups": [*one["groups"], {**third, "reached": {**third["reached"], "b3": third["reached"]["c0"]}}]}
        shown = {v: photo_fits.carry(row["fit"], (0.5, 0.5))[0] for v, row in self.rows(both).items() if v in ("b0", "b3", "c0")}
        self.assertAlmostEqual(shown["b0"], 0.55)
        self.assertGreater(shown["b3"], 0.69)
        self.assertAlmostEqual(shown["c0"], shown["b3"])

    def test_a_fit_that_disagrees_says_nothing_of_the_middle(self):
        above, whole = ((0.1, 0.1), (0.9, 0.1), (0.9, 0.3), (0.1, 0.3)), ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.1, 0.9))

        def given(third):
            links = [link("z", "b0", 0.1, -16.0, 0.8, above), link("z", "b1", 0.1, -16.0, 0.8, above), link("z", "b2", third, -16.0, 0.8, whole)]
            return self.sites(bridge("z", "b0", links=links))["b0"]

        self.assertNotIn("z", given(0.4)["reached"])
        self.assertIn("z", given(0.12)["reached"], "one that agrees does")

    def test_a_moment_a_person_chose_stands_for_its_track_alone(self):
        for v in ("a1", "a2"):
            self.views[v].update(kind="still", source="clip", track=3, at_ms=1000 * self.views[v]["order"], steady=0.5, sharp=0.9 if v[1] == "1" else 0.4)
        site = self.sites(bridge("z", "a0", 0.1))["a0"]
        self.assertIn("z", site["reached"])
        self.assertEqual(site["stills"], {"a1"}, "chosen when the photo came")

        def listed(said=(), *anchor, kept=site["stills"]):
            rows = [{**row, "said": row["view"] in said} for row in self.rows(site).values()]
            return {row["view"] for row in photo_sites._one_a_track(rows, kept, *anchor) if row["kind"] == "still"}

        self.assertEqual(listed(), {"a1"})
        self.assertEqual(listed({"a2"}), {"a2"}, "a person's choice comes before what was chosen for the site")
        self.assertEqual(listed({"a1", "a2"}), {"a1", "a2"}, "each a person's, in two sites that are one now")
        self.assertEqual(listed(kept={"a1", "a2"}), {"a1", "a2"}, "each stood for its own site")
        self.assertEqual(listed({"a2"}, "a1"), {"a1", "a2"}, "an anchor is always there")

    def test_a_persons_word_keeps_a_way_of_several_doubted_fits(self):
        few = {**lies(0.02), "agree": 5, "off_line": 5, "holds": False}

        def kept(pairs, said, linked=()):
            rows = {("p" + v, "p" + w): row for some, row in ((pairs, few), (linked, lies(0.01))) for v, w in some}
            doubted = {}
            graph = photo_sites._graph(self.views, rows, {}, doubted)
            self.assertEqual(sorted(doubted), sorted(pairs))
            graph, left = photo_sites._by_word(graph, doubted, dict.fromkeys(said, "same"), {}, {})
            for one, other in said:
                self.assertEqual(photo_sites._led_between(graph, one, other), not left or left.keys() <= {("c0", "z")})
            return set(left)

        self.assertEqual(kept([("a0", "b0"), ("b0", "c0")], [("a0", "c0")], [("a0", "a1")]), set())
        self.assertEqual(kept([("a0", "b0"), ("b0", "b1"), ("b1", "c0"), ("c0", "z")], [("a0", "c0")], [("a0", "a1"), ("b0", "b2"), ("b1", "b3"), ("c0", "c1")]),
                         {("c0", "z")}, "and no fit that leads nowhere it was said of")
        self.assertEqual(len(kept([("a0", "a1"), ("a1", "a2"), ("a2", "a3"), ("a3", "b0"), ("b0", "b1")], [], [])), 5)

    def test_a_word_on_one_view_takes_that_view_out(self):
        joins = bridge("b0", "a0", 0.05)
        for view in ("b1", "b2", "b3"):
            site = self.sites(joins, words={**SAID, (view, "a0"): "apart"})["a0"]
            self.assertEqual(sorted(site["core"]), sorted({*self.names[:8]} - {view}))
            self.assertNotIn(view, self.rows(site))
        self.assertEqual(site["brought"]["b0"]["pairs"], 4, "what b3 said is not counted")
        self.assertNotIn("z", self.sites(bridge("z", "b0", 0.1), words={("z", "b0"): "apart"})["b0"]["reached"])

    def test_two_windows_a_person_set_keep_their_sites_and_are_laid_by_the_bridge(self):
        joins, box = bridge("b0", "a0", 0.05), {"close": [0.2, 0.2, 0.5, 0.5]}
        both = {"a0": box, "b0": box}
        self.assertTrue(self.sites(joins, windows=both)["a0"]["likely"])
        one = self.sites(joins, windows=both, words=SAID)["a0"]
        self.assertEqual([group["anchor"] for group in one["groups"]], ["b0"])
        square, set_by, _ = photo_sites._framed(one, self.views, both)
        self.assertEqual((set_by, [round(v, 6) for v in square]), ("person", [0.2, 0.2, 0.5]))
        for v, row in self.rows(one, both).items():
            if v[0] == "b":
                self.assertEqual((row["fit"]["basis"], row["joined"], row["brought"]["pairs"]), ("marks", "person", 5))
                self.assertAlmostEqual(photo_fits.carry(row["fit"], (0.5, 0.5))[0], 0.55, delta=0.011)
        one = self.sites(joins, windows={"b0": box}, words=SAID)["a0"]
        square, set_by, _ = photo_sites._framed(one, self.views, {"b0": box})
        self.assertEqual((set_by, len(one["groups"])), ("person", 0))
        self.assertAlmostEqual(square[0], 0.25)

    def test_a_fit_on_few_marks_that_is_not_borne_out_stands_only_with_others(self):
        few = {**lies(0.02), "agree": 5, "off_line": 5, "holds": False}
        self.assertEqual(photo_fits.claim(few)["sure"], photo_fits.DOUBTED)
        self.assertLess(photo_fits.DOUBTED, photo_sites.SURE)
        self.assertEqual(photo_fits.claim({**few, "holds": True}), photo_fits.claim({k: v for k, v in few.items() if k != "holds"}))

        def graph(found, doubted=None):
            return photo_sites._graph(self.views, {("p" + v, "p" + w): row for (v, w), row in found.items()}, {}, doubted)

        doubted = {}
        self.assertFalse(graph({("a0", "b0"): few}, doubted)["a0"])
        self.assertEqual(list(doubted), [("a0", "b0")])
        self.assertIn("b0", graph({("a0", "b0"): {**few, "holds": True}})["a0"])
        self.assertIn("b0", graph({("a0", "b0"): few, ("a0", "a1"): lies(0.01), ("a1", "b0"): lies(0.01)})["a0"])

    def test_a_site_a_second_look_takes_apart_is_there_for_who_spoke_of_it(self):
        few = {**lies(0.02), "agree": 5, "off_line": 5, "holds": False}
        rows = {**self.found, ("pb0", "pz"): few}
        rows = {pair: row for pair, row in rows.items() if "pb" not in (pair[0][:2], pair[1][:2]) or pair == ("pb0", "pz")}
        rows["pa1", "pz"] = {**lies(0.01), "holds": True}
        store = mock.Mock(**{"state.return_value": "two"})

        def sites(words=(), fits=(), windows=(), on_days=()):
            photo_sites._GRAPHS.pop("here", None)
            got = photo_sites._joined(mock.Mock(root="here"), self.views, store, rows, dict(words), dict(fits), {}, dict(windows), {}, on_days)
            photo_sites._GRAPHS.pop("here", None)
            return {s["anchor"]: s for s in got}

        numbers = {name: site["number"] for name, site in sites().items()}
        self.assertEqual(numbers, {"a0": 1, "c0": 2})
        for pair in list(rows):
            if pair == ("pa1", "pz"):
                del rows[pair]
        self.assertEqual({name: site["number"] for name, site in sites().items()}, {"a0": 1, "c0": 3}, "the others keep their numbers")
        listed = [{"id": photo_sites.site_id(v), "also": [], "views": [{"view": w} for w in held]} for v, held in (("a0", ["a0", "z"]), ("c0", ["c0"]))]
        photo_sites._answer_for(listed, {"b0": {"b0", "z"}, "b3": {"b3"}})
        self.assertEqual([site["also"] for site in listed], [[photo_sites.site_id("b0")], []], "its name opens the site that shows its view")
        for spoken in ({"words": {("a3", "b0"): "apart"}}, {"words": {("z", "b0"): "same"}}, {"windows": {"b0": {"close": [0.2, 0.2, 0.5, 0.5]}}}, {"on_days": {"b0"}}):
            self.assertIn("z", sites(**spoken)["b0"]["reached"], "a person's word needs what the first look found")

    def test_a_view_a_bridge_brought_keeps_a_site_when_what_it_hung_on_is_parted(self):
        rows = {**self.found, ("pa0", "pb0"): lies(0.01)}
        mine, given = self.names[:8], {"a0": [("then", {"of": self.names[:8], "groups": [self.names[4:8]], "tied": self.names[:4]})]}
        store, ways, sites = mock.Mock(**{"state.return_value": "parted"}), {}, {}
        hung = bridge("z", "a0", 0.05, links=[("z", other) for other in self.names[4:8]])

        def find(kept, some, *_):
            sites[len(sites)] = {site["anchor"] for site in some}
            return [] if len(sites) == 2 else [hung]

        def joined(ways):
            photo_sites._GRAPHS.pop("here", None)
            return {s["anchor"]: s for s in photo_sites._joined(mock.Mock(root="here"), self.views, store, rows, {}, {}, {}, {}, ways, (), given)}

        few = mock.patch.object(photo_lay, "PLENTY", 100)
        few.start()
        self.addCleanup(few.stop)
        self.addCleanup(photo_sites._GRAPHS.pop, "here", None)
        self.assertEqual({name: site["core"] for name, site in joined({}).items()}, {"a0": set(mine[:4]), "b0": set(mine[4:]), "c0": set(self.names[8:12])})
        store.add_ways.side_effect = lambda name, of, found: ways.__setitem__(name, (of, found))
        with (mock.patch.object(photo_sites, "_spoken", return_value=({}, {}, {})), mock.patch.object(photo_sites, "_readings_kept", return_value=(None, rows, {}, {})),
              mock.patch.object(photo_sites, "_sharpness", return_value={}), mock.patch.object(photo_sites, "_nobody"), mock.patch.object(photo_sites, "_days_named", return_value=()),
              mock.patch.object(photo_sites, "_parted_kept", return_value=given), mock.patch.object(photo_joins, "find", find)):
            photo_sites._bridge(mock.Mock(root="here"), store, self.views, {})
        self.assertEqual(sites, {0: {"a0", "c0"}, 1: {"a0", "b0", "c0"}}, "asked of the sites as they were as well")
        now = joined(ways)
        rows = self.rows(now["b0"])
        self.assertEqual((now["b0"]["unlined"], now["b0"]["brought"]["z"]["pairs"], rows["z"]["fit"], rows["z"]["stays"]), ({"z"}, 4, None, True))
        self.assertIsNone(photo_sites._GRAPHS["here"]["before"])

    def test_the_views_a_word_on_a_day_is_kept_with_are_named(self):
        def said(**more):
            word = {"at": ["src-a#image", "src-b#image", "src-gone#image"], "day": "2026-03-01", "show": True, "of": ["src-c#image"], "among": [], **more}
            return {"src-c": {"kept": {photo_sites.SITE: {"views": {"src-c#image": {photo_sites.LAPSE: {"7": word}}}}}}}

        known = {f"src-{n}#image": {} for n in "abcd"}
        self.assertEqual(photo_sites._days_named(said(), known), {"src-a#image", "src-b#image", "src-c#image"})
        self.assertEqual(photo_sites._days_named(said(show=False), known), {"src-a#image", "src-b#image", "src-c#image"})
        self.assertEqual(photo_sites._days_named(said(show=None), known), set(), "it only outranks another word")
        del known["src-c#image"]
        self.assertEqual(photo_sites._days_named(said(), known), set(), "a word kept with a closed photo names nothing")

    def test_a_persons_fit_of_a_brought_view_moves_that_view_alone(self):
        store = mock.Mock(**{"state.return_value": "one"})
        ways = {photo_joins.METHOD + ":": [photo_joins.renamed(b, {v: "p" + v for v in self.names}) for b in (bridge("b0", "a0", 0.05), bridge("z", "c0", 0.1))]}
        ways = {mark: ("[]", json.dumps(rows)) for mark, rows in ways.items()}

        def sites(fits):
            photo_sites._GRAPHS.pop("here", None)
            return {s["anchor"]: s for s in photo_sites._joined(mock.Mock(root="here"), self.views, store, self.found, SAID, fits, {}, {}, ways)}

        plain, turned = sites({}), way(1.0, 0.1, turn=90)
        for view, anchor in (("b0", "a0"), ("b2", "a0"), ("b3", "a0"), ("z", "c0")):
            now = sites({(view, anchor): turned})
            self.assertEqual(sorted(now), sorted(plain))
            row = self.rows(now[anchor])[view]
            self.assertEqual((row["fit"]["basis"], row["fit"]["a"], row["fit"]["b"], row["joined"]), ("person", turned["a"], turned["b"], "person"))
            for name, site in plain.items():
                self.assertEqual({v: fit for v, fit in now[name]["reached"].items() if v != view}, {v: fit for v, fit in site["reached"].items() if v != view})
        photo_sites._GRAPHS.pop("here", None)

    def test_a_reader_is_told_what_the_views_it_sees_bear_out(self):
        whole = bridge("b0", "a0", 0.05)
        shown = {v: row for v, row in self.views.items() if v != "b3"}
        self.assertEqual(self.sites(whole, views=shown, words=SAID)["a0"]["brought"]["b1"], {"site": photo_sites.site_id("b0"), "sure": 0.938, "pairs": 4, "days": 6})
        for hidden in (("b0",), ("b1", "b2")):
            shown = {v: row for v, row in self.views.items() if v not in hidden}
            for site in self.sites(whole, views=shown).values():
                self.assertFalse(site.get("brought") or site.get("likely"))
        for row in self.views.values():
            row["when"] = "2026-03-01T10:00:00"
        self.assertEqual(self.sites(whole)["a0"]["likely"]["b0"]["days"], 1, "days, not pairs")

    def test_an_assistant_is_given_no_bridge_that_a_view_closed_to_it_had_a_part_in(self):
        rows = json.dumps([photo_joins.renamed(bridge("b0", "a0", 0.05), {v: "p" + v for v in self.names})])
        kept = {photo_joins.METHOD + ":new": (json.dumps(["pa0", "pb0", "closed"]), rows), photo_joins.METHOD + ":old": (json.dumps(["pa0", "pb0"]), "[]")}
        self.assertEqual(len(photo_joins.on_file(kept, "none", self.views, False)), 1)
        self.assertEqual(photo_joins.on_file(kept, "none", self.views, True), [])
        self.assertEqual(photo_joins.on_file({}, "none", self.views, True), [])

    def test_what_most_ways_agree_on_comes_first(self):
        site = {"anchor": "a0", "reached": {}, "square": [0.0, 0.0, 1.0], "alone": False}
        said = [(0.4, way(0.3 + 0.01 * n), (f"s{n}", f"t{n}")) for n in range(3)] + [(1.0, way(-0.4), ("s", "t")), (0.4, way(0.3), ("s0", "t0"))]
        first, second = photo_joins._guesses(site, site, said)
        self.assertAlmostEqual(first[0], 1.2, msg="one pair of sources counts once")
        self.assertAlmostEqual(first[1]["b"][0], 0.3, delta=0.021)
        self.assertEqual(second[0], 1.0)

    def test_fits_that_scatter_are_no_bridge(self):
        def much(shifts, of=lambda n: f"a{n}"):
            return photo_joins.summed({**bridge("a0", "b0"), "links": [link(of(n), f"b{n}", x, -12.0) for n, x in enumerate(shifts)]}, self.views)

        got = much((0.0, 0.01, -0.01, 0.02))
        self.assertEqual((got["pairs"], got["of"], got["sources"], got["strength"], got["days"]), (4, 4, [4, 4], 32.0, 8))
        self.assertTrue(photo_joins.joins(got))
        self.assertIsNone(much((0.0, 0.4, -0.4, 0.8)))
        self.assertIsNone(much((0.0, 0.01, -0.01, 0.02), lambda n: "a0"))


@unittest.skipUnless(sys.platform == "darwin", "Vision and ImageIO")
class JoinedTests(unittest.TestCase):
    """The same, on pictures: one panel in two sittings whose pairs, one at a time, are too unsure to line up."""
    setUpClass, tearDownClass, setUp = Panels.__dict__["setUpClass"], Panels.__dict__["tearDownClass"], Panels.setUp
    MAP, photo, index = Panels.MAP, Panels.photo, Panels.index

    def sittings(self, shut=(), spread=False, alone=False):
        """Three photos of each sitting, on days of their own where `spread`; the second sitting has one where `alone`."""
        self.shots, self.sat = {}, {}
        for k, (day, world, more) in enumerate((("01", 0, 0), ("20", 0, 140), ("05", 1, 0))):
            for n, (x, y, span, turn) in enumerate(((450, 450, 320, 0), (470, 440, 350, 10), (440, 465, 300, -8))[:1 if alone and k == 1 else 3]):
                shot = Shot(x, y, span, turn + more)
                view = self.photo(world, shot, f"2026-03-{int(day) + spread * n:02d}T10:{10 * n:02d}:00", fences=["health"] if (k, n) in shut else []) + "#image"
                self.shots[view], self.sat[view] = shot, k
        with mock.patch.object(photo_sites, "_bridge", side_effect=lambda *a: None):
            photo_sites.catch_up(self.ws)
        store = photo_fits.Kept(self.ws)
        metas, _ = photo_regions.visible(self.ws, media._state(self.ws))
        views = {photo_fits.pixels(view, metas): view for view in self.shots}
        rows = []
        for (one, two), row in store.found().items():
            if self.sat[views[one]] != self.sat[views[two]]:
                rows.append((one, two, json.dumps({**row, "agree": 7, "off_line": 3, "alike": 0.05, "log_chance": -4.5, "parts": 0.1})))
        with photo_fits.closing(store._open()) as con, con:
            con.executemany("insert or replace into fits values (?, ?, ?)", rows)
        self.assertGreater(len(rows), 2 if alone else 5)

    def test_a_fit_on_few_marks_is_looked_at_again_near_where_it_leads(self):
        shots = [(0, Shot(450, 450, 320, 0)), (0, Shot(470, 440, 340, 12)), (1, Shot(450, 450, 320, 5))]
        views = [self.photo(world, shot, f"2026-03-0{n + 1}T10:00:00") + "#image" for n, (world, shot) in enumerate(shots)]
        with mock.patch.object(photo_fits, "look_again", return_value=0):
            photo_sites.catch_up(self.ws)
        store = photo_fits.Kept(self.ws)
        metas, _ = photo_regions.visible(self.ws, media._state(self.ws))
        one, same, other = (photo_fits.pixels(view, metas) for view in views)
        right, wrong = tuple(sorted((one, same))), tuple(sorted((one, other)))
        row = store.found()[right]
        few = {**row, "agree": 5, "off_line": 5, "log_chance": -9.0}
        with photo_fits.closing(store._open()) as con, con:
            con.executemany("insert or replace into fits values (?, ?, ?)", [(*pair, json.dumps(few)) for pair in (right, wrong)])
        self.assertEqual(photo_fits.look_again(self.ws, {one, same}), 1, "only of views the reader is shown")
        self.assertEqual(photo_fits.look_again(self.ws, {one, same, other}), 1)
        self.assertEqual(photo_fits.look_again(self.ws, {one, same, other}), 0, "once")
        found = store.found()
        self.assertEqual([found[pair]["holds"] for pair in (right, wrong)], [True, False])
        self.assertEqual(store.one(*wrong)[1]["holds"], False)
        self.assertGreater(photo_fits.claim(found[right])["sure"], photo_sites.SURE)
        self.assertEqual(photo_fits.claim(found[wrong])["sure"], photo_fits.DOUBTED)
        self.assertEqual([{row["view"] for row in site["views"]} for site in self.index()["sites"]], [set(views[:2])])

    def test_a_fit_on_few_marks_is_doubted_only_where_the_pictures_speak_against_it(self):
        shots = [(0, Shot(450, 450, 320, 0)), (0, Shot(470, 440, 340, 12)), (1, Shot(450, 450, 320, 5)), (0, Shot(450, 450, 120, 40))]
        views = [self.photo(world, shot, f"2026-03-0{n + 1}T10:00:00") + "#image" for n, (world, shot) in enumerate(shots)]
        photo_sites.catch_up(self.ws)
        store, (metas, _) = photo_fits.Kept(self.ws), photo_regions.visible(self.ws, media._state(self.ws))
        files, asked = [store.marks_path(photo_fits.pixels(view, metas)) for view in views], []
        for first, second in ((0, 1), (0, 2), (1, 0), (3, 0), (0, 3), (2, 0)):
            a, b = shots[first][1].onto(shots[second][1])
            centre, side = photo_fits._shared({"a": [a.real, a.imag], "b": [b.real, b.imag], "mirror": False}, 1.0, 1.0)
            asked.append({"of": [first, second], "a": [a.real, a.imag], "b": [b.real, b.imag], "centre": centre, "side": side})
        rows = visual.fits_near(files, asked, pictures=True)
        self.assertEqual([photo_fits._holds(row) for row in rows], [True, False, True, True, True, False])
        for row, right in zip(rows, (True, False, True, True, True, False)):
            few = {**row, "log_chance": -3.0}
            self.assertGreater(row["seen"], photo_fits.AGAIN_SEEN)
            self.assertEqual(photo_fits._holds(few), right, "too few marks were found, so the pictures say")
            self.assertTrue(photo_fits._holds({**few, "seen": 40}), "there was too little to find")
            self.assertTrue(photo_fits._holds({key: value for key, value in few.items() if key != "half"}), "too little shows to compare")
        self.assertNotIn("half", visual.fits_near(files, asked[:1])[0])

    def test_a_look_that_could_not_be_made_says_nothing_and_is_tried_by_the_next_run(self):
        self.sittings()
        photo_sites.catch_up(self.ws)
        sites, pair = self.index()["sites"], self.few()
        real, asked = visual.fits_near, []

        def none(files, jobs, pictures=False, **more):
            if pictures:
                asked.append(len(jobs))
                return [None] * len(jobs)
            return real(files, jobs, pictures=pictures, **more)

        with mock.patch.object(visual, "fits_near", side_effect=none):
            out = photo_sites.catch_up(self.ws)
        self.assertEqual((out["errors"], out["looked_again"], asked), ([], 0, [1]), "once in a run")
        row = photo_fits.Kept(self.ws).one(*pair)[1]
        self.assertIsNone(row["holds"])
        self.assertEqual(photo_fits.claim(row)["sure"], photo_fits.claim({**row, "holds": True})["sure"])
        found = self.index()
        self.assertEqual(found["readings"]["done"], found["readings"]["of"], "nothing waits for it")
        self.assertEqual([{one["view"] for one in site["views"]} for site in found["sites"]], [{one["view"] for one in site["views"]} for site in sites])
        with mock.patch.object(visual, "fits_near", side_effect=AssertionError("looked again")):
            photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [sites[1]["anchor"]], "same", sites[0]["anchor"])  # so that there is something for a run to do
        self.assertEqual(photo_sites.catch_up(self.ws)["looked_again"], 1)
        self.assertIs(photo_fits.Kept(self.ws).one(*pair)[1]["holds"], True)

    def test_a_run_with_nothing_new_works_nothing_out_again(self):
        self.sittings()

        def worked():
            with mock.patch.object(photo_sites, "_lay", side_effect=photo_sites._lay) as lay:
                self.assertEqual(photo_sites.catch_up(self.ws)["errors"], [])
            return lay.call_count

        self.assertEqual([worked(), worked()], [1, 0])
        shown = json.dumps(self.index())
        self.assertEqual([worked(), json.dumps(self.index())], [0, shown])
        one, two = (site["anchor"] for site in self.index()["sites"][:2])
        photo_sites.answer(self.ws, [two], "same", one)
        self.assertEqual([worked(), worked()], [1, 0], "a word is new")
        store = photo_fits.Kept(self.ws)
        with photo_fits.closing(store._open()) as con, con:
            con.execute("delete from ways")
        self.assertEqual([worked(), worked()], [1, 0], "so is a reading that is gone")
        with mock.patch.object(photo_sites, "assistant_mode", return_value=True):
            self.assertEqual(worked(), 1, "and another reader")
        store.path.with_name("finished.json").write_text("{")
        self.assertEqual([worked(), worked()], [1, 0])

    def prepare(self):
        """A run as it goes by itself after an intake: what its step for the sites counted, and how far it said it was."""
        heard = []
        with mock.patch.dict(os.environ, {"COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}):
            photo_auto.finish(self.ws, lambda state: heard.append((state["done"], state["of"])) if state["step"] == "sites" else None)
        self.assertFalse(photo_auto.asked(self.ws))
        row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "sites"]
        self.assertNotIn("stopped", row)
        return row, heard

    def few(self):
        """Leave a fit of one sitting on few marks, to be looked at again."""
        store = photo_fits.Kept(self.ws)
        metas, _ = photo_regions.visible(self.ws, media._state(self.ws))
        sat = {photo_fits.pixels(view, metas): k for view, k in self.sat.items()}
        pair, row = next((pair, row) for pair, row in store.found().items() if sat[pair[0]] == sat[pair[1]] == 0)
        row.pop("holds", None)
        with photo_fits.closing(store._open()) as con, con:
            con.execute("insert or replace into fits values (?, ?, ?)", (*pair, json.dumps({**row, "agree": 5, "off_line": 5, "log_chance": -9.0})))
            con.execute("delete from looked")
        return pair

    def test_the_run_after_an_intake_works_out_what_is_one_place(self):
        self.sittings()
        self.few()
        self.assertEqual(photo_auto.waiting(self.ws)["sites"], 1)
        with mock.patch.object(photo_auto, "EVERY", 0):
            row, heard = self.prepare()
            self.assertEqual([row[key] for key in ("made", "looked_again", "offered", "brought", "errors")], [0, 1, 1, 0, 0])
            self.assertEqual([far for n, far in enumerate(heard) if far[1] and far not in heard[:n]], [(0, 1), (1, 1)])
            self.assertEqual(photo_auto.waiting(self.ws)["sites"], 0)
            with mock.patch.object(photo_sites, "_lay", side_effect=AssertionError("settled again")), mock.patch.object(visual, "_job", side_effect=AssertionError("read again")):
                row, heard = self.prepare()
            self.assertEqual([row[key] for key in ("looked_again", "settled", "offered", "errors")], [0] * 4)
            self.assertEqual({of for _, of in heard}, {0})

    def test_a_run_a_page_started_joins_from_what_is_on_file_and_looks_through_no_clip(self):
        self.sittings()
        film = clip(self.folder / "film.mp4", Shot(450, 450, 330).take(self.worlds[0], self.folder / "film.jpg"))
        media.add(self.ws, [film], "car", package="garage", modality="photo", captured_at="2026-03-07T10:00:00", text="skip")
        with mock.patch.object(clip_stills, "_read", side_effect=AssertionError("looked through")), mock.patch.dict(os.environ, {"COLLATOR_LLM_URL": "http://127.0.0.1:9/v1"}):
            photo_auto.ask(self.ws, clips=False)
            row = {row["step"]: row for row in photo_auto.run(self.ws)["steps"]}["sites"]
            self.assertEqual([row.get(key) for key in ("offered", "errors", "stopped")], [1, 0, None])
            self.assertEqual((photo_auto.waiting(self.ws)["sites"], photo_auto.new_clips(self.ws)), (0, 1))
            with mock.patch.object(photo_sites, "_lay", side_effect=AssertionError("settled again")):
                self.assertEqual(photo_sites.catch_up(self.ws, clips=False)["errors"], [])

    def test_what_stops_a_part_of_it_is_counted_and_done_by_the_next_run(self):
        self.sittings()
        self.few()
        with mock.patch.object(visual, "fits_near", side_effect=CollatorError("The helper stopped.")):
            row, _ = self.prepare()
        self.assertEqual((row["looked_again"], row["offered"], row["errors"]), (0, 0, 2 + (row["settled"] == 0)))
        self.assertEqual(photo_auto._left(self.ws, "person")["sites"], ["laying-0"])
        self.assertEqual(photo_auto.waiting(self.ws)["sites"], 0, "a page that opens does not try it again and again")
        row, _ = self.prepare()
        self.assertEqual((row["looked_again"], row["offered"], row["errors"]), (1, 1, 0))
        self.assertEqual(photo_auto._left(self.ws, "person")["sites"], [])
        self.few()
        with mock.patch.object(visual, "fits_near", side_effect=CollatorError("The helper stopped.")), mock.patch.object(visual, "ready", side_effect=[None, CollatorError("No helper here.")]):
            self.assertEqual(photo_sites.catch_up(self.ws)["waiting"], "No helper here.")

    def lapses(self):
        """{anchor: its time-lapse} of the sites there are now. What the helper does for them is stood in for."""
        for name, stand in (("study", simple), ("draw", lambda pictures, side, empty=128: [open(to, "w").close() or {"shown": 1.0} for _, to in pictures])):
            patch = mock.patch.object(drawing, name, stand)
            patch.start()
            self.addCleanup(patch.stop)
        return {site["anchor"]: photo_lapse.of(self.ws, site) for site in self.index()["sites"]}

    def run_made(self):
        """How many time-lapses a run as it goes by itself after an intake made."""
        self.prepare()
        row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "lapse"]
        self.assertEqual(row["errors"], 0)
        return row["made"]

    def views_of(self, lapse):
        return {row["view"] for row in (*lapse["pictures"], *lapse["left_out"])}

    def test_the_time_lapse_of_two_sites_a_person_joined_is_made_again_and_undo_gives_back_both(self):
        self.sittings(spread=True)
        self.lapses()
        self.assertEqual(self.run_made(), 3)
        sites = {self.sat[site["anchor"]]: site for site in self.index()["sites"]}
        first, old = sites[0], sites[1]
        chosen = max(old["views"], key=lambda row: row["when"])
        photo_lapse.answer(self.ws, old, chosen["day"], chosen["view"])
        photo_lapse.answer(self.ws, first, first["views"][1]["day"])
        self.assertEqual(self.run_made(), 1)
        apart = self.lapses()
        self.assertEqual({lapse["behind"] for lapse in apart.values()}, {False})
        joining = photo_sites.answer(self.ws, [old["anchor"]], "same", first["anchor"])
        site = next(site for site in self.index()["sites"] if len(site["views"]) == 6)
        self.assertEqual(site["said_days"], {chosen["day"]: chosen["view"], first["views"][1]["day"]: "out"}, "what was said of either is said of the one")
        between = photo_lapse.of(self.ws, site)
        self.assertEqual((between["behind"], between["days"]), (True, 6))
        self.assertEqual({row["why"] for row in between["left_out"] if row["view"] in {v for v, k in self.sat.items() if k == 1}}, {"new", "coming"})
        with self.assertRaises(CollatorError):
            with mock.patch.object(photo_sites, "_person"):
                photo_lapse.film(self.ws, site, between["mark"])
        self.assertEqual(self.run_made(), 1)
        site = next(site for site in self.index()["sites"] if len(site["views"]) == 6)
        whole = photo_lapse.of(self.ws, site)
        self.assertEqual((whole["behind"], len(whole["pictures"]), self.views_of(whole)), (False, 5, {v for v, k in self.sat.items() if k < 2}))
        self.assertEqual(self.run_made(), 0)
        for step in joining["undo"]:
            photo_sites.answer(self.ws, **step)
        now = self.lapses()
        self.assertEqual(now[old["anchor"]], apart[old["anchor"]])
        self.assertEqual(now[first["anchor"]], apart[first["anchor"]], "what each had is there at once, and not the one made of both")
        self.assertEqual((self.run_made(), self.lapses()), (0, apart))

    def test_the_time_lapse_of_a_site_that_a_view_is_brought_to_is_made_again(self):
        self.sittings(spread=True, alone=True)
        view, = [view for view, k in self.sat.items() if k == 1]
        self.assertIn(view, self.index()["loose"])
        self.lapses()
        with mock.patch.object(photo_sites, "_bridge", side_effect=lambda *a: None):
            self.assertEqual(photo_lapse.catch_up(self.ws)["made"], 2)
        plain = self.lapses()
        self.assertEqual(self.run_made(), 1)
        site = next(site for site in self.index()["sites"] if any(row["view"] == view for row in site["views"]))
        self.assertEqual((site["counts"]["brought"], [row["view"] for row in site["views"] if row["brought"]]), (1, [view]))
        whole = self.lapses()[site["anchor"]]
        self.assertEqual((whole["behind"], self.views_of(whole)), (False, {v for v, k in self.sat.items() if k < 2}))
        out = photo_sites.answer(self.ws, [view], "apart", site["anchor"])
        now = self.lapses()[site["anchor"]]
        self.assertNotIn(view, self.views_of(now))
        self.assertEqual((now["pictures"], now["days"]), (plain[site["anchor"]]["pictures"], 3))
        self.run_made()
        now = self.lapses()[site["anchor"]]
        self.assertEqual((now["behind"], now["days"]), (False, 3))
        for step in out["undo"]:
            photo_sites.answer(self.ws, **step)
        self.run_made()
        self.assertEqual(self.lapses()[site["anchor"]], whole)

    def test_an_assistants_run_reads_nothing_closed_to_it(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.sittings(shut={(0, 1), (1, 1)})
        self.few()
        store, asked, real = photo_fits.Kept(self.ws), set(), visual.fits_near
        metas, _ = photo_regions.visible(self.ws, media._state(self.ws))
        closed = {store.marks_path(photo_fits.pixels(view, metas)) for view in self.sat if metas[view.partition("#")[0]]["fences"]}
        self.assertEqual(len(closed), 2)

        def spy(files, jobs, *more, **others):
            asked.update(files)
            return real(files, jobs, *more, **others)

        with mock.patch.object(visual, "fits_near", side_effect=spy), mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            photo_auto.ask(self.ws)
            photo_auto.run(self.ws)
            row, = [row for row in photo_auto.status(self.ws)["steps"] if row["step"] == "sites"]
            self.assertEqual((row["errors"], "stopped" in row, photo_auto.waiting(self.ws)["sites"]), (0, False, 0))
        self.assertTrue(asked)
        self.assertFalse(asked & closed)
        self.assertTrue(photo_auto.asked(self.ws, "person"))
        self.assertGreater(photo_auto.waiting(self.ws)["sites"], 0)
        with mock.patch.object(visual, "fits_near", side_effect=spy):
            self.assertEqual(self.prepare()[0]["offered"], 1)
        self.assertTrue(asked & closed)

    def test_an_assistant_is_offered_only_what_the_photos_open_to_it_show(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.sittings(shut={(1, 1)})
        photo_sites.catch_up(self.ws)

        def shown():
            return [offer["shown_by"]["pairs"] for site in self.index()["sites"] for offer in site["offers"] if "shown_by" in offer]

        whole = shown()
        self.assertEqual(len(whole), 2)
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(shown(), [], "until its own readings are made")
            photo_sites.catch_up(self.ws)
            self.assertEqual(len(shown()), 2)
            self.assertLess(max(shown()), max(whole))
        self.assertEqual(shown(), whole)

    def test_sittings_are_offered_as_one_place_and_lined_up_when_a_person_says_so(self):
        self.sittings()
        before = self.index()
        self.assertEqual(len(before["sites"]), 3)
        self.assertEqual(before["readings"]["done"] + 1, before["readings"]["of"], "whether they are one waits to be worked out")
        folder = under(self.ws.root)
        self.assertEqual(photo_sites.catch_up(self.ws)["errors"], [])
        self.assertEqual(under(self.ws.root), folder, "nothing is written in the workspace")
        found = self.index()
        self.assertEqual(found["readings"]["done"], found["readings"]["of"])
        self.assertEqual(*([(site["id"], site["name"], site["also"], [row["view"] for row in site["views"]]) for site in given["sites"]] for given in (found, before)), "only a person makes two sites one")
        first, old, other = (next(s for s in found["sites"] if self.sat[s["anchor"]] == k) for k in range(3))
        for one, two in ((first, old), (old, first)):
            offer = one["offers"][0]
            self.assertEqual((offer["site"], offer["shown_by"]["days"]), (two["id"], 2))
            self.assertGreater(offer["shown_by"]["pairs"], 2)
        self.assertFalse([offer for offer in other["offers"] if "shown_by" in offer])
        with mock.patch.object(visual, "fits_near", side_effect=AssertionError("worked out again")):
            photo_sites.catch_up(self.ws)

        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaises(CollatorError):
            photo_sites.answer(self.ws, [old["anchor"]], "same", first["anchor"])
        joining = photo_sites.answer(self.ws, [old["anchor"]], "same", first["anchor"])
        joined = self.index()
        self.assertEqual(sorted(sorted({self.sat[r["view"]] for r in site["views"]}) for site in joined["sites"]), [[0, 1], [2]])
        site = next(s for s in joined["sites"] if len(s["views"]) == 6)
        self.assertIn(old["id"], site["also"])
        self.assertFalse([offer for offer in site["offers"] if "shown_by" in offer])
        self.assertEqual({row["view"] for row in site["views"] if row["brought"] and row["joined"] == "person"}, {v for v, k in self.sat.items() if k == 1})
        left, top, _, side = site["window"]["close"]
        middle, anchor = complex(left + side / 2, top + side / 2), self.shots[site["anchor"]]
        for row in site["views"]:
            self.assertIn(row["fit"]["basis"], ("anchor", "marks"), "by the marks, not by its window")
            seen = self.shots[row["view"]].lies(complex(*photo_fits.carry(photo_fits.back(row["fit"]), (middle.real, middle.imag))))
            self.assertLess(abs(seen - anchor.lies(middle)) / abs(anchor.step) / side, 0.02)
        self.assertEqual(photo_sites.catch_up(self.ws)["offered"], 0, "one site is offered to no other")
        joined = self.index()
        site = next(s for s in joined["sites"] if s["id"] == site["id"])

        # A person's word on one of them is about that one.
        brought = next(row for row in site["views"] if row["brought"] and row["view"] != old["anchor"])
        said = photo_sites.fitted(self.ws, brought["view"], site["anchor"], quarter=1)
        photo_sites.catch_up(self.ws)
        now = next(s for s in self.index()["sites"] if s["id"] == site["id"])
        turns = {row["view"]: row["fit"]["turn"] for row in site["views"]}
        self.assertEqual(len(now["views"]), 6)
        for row in now["views"]:
            by = (row["fit"]["turn"] - turns[row["view"]] + 180) % 360 - 180
            self.assertAlmostEqual(by, 90 if row["view"] == brought["view"] else 0, delta=3)
        for step in said["undo"]:
            photo_sites.fitted(self.ws, **step)
        self.assertEqual(self.index()["sites"], joined["sites"])

        # Undo gives back both sites, with the window and the words each had.
        for step in joining["undo"]:
            photo_sites.answer(self.ws, **step)
        self.assertEqual(self.index()["sites"], found["sites"])
        own = next(row["view"] for row in old["views"] if row["view"] != old["anchor"])
        photo_sites.window(self.ws, old["anchor"], box=[0.3, 0.3, 0.3, 0.3])
        photo_sites.answer(self.ws, [own], "same", old["anchor"])
        photo_sites.catch_up(self.ws)
        spoken = self.index()["sites"]
        joining = photo_sites.answer(self.ws, [old["anchor"]], "same", first["anchor"])
        photo_sites.catch_up(self.ws)
        self.assertEqual(len(self.index()["sites"]), 2)
        for step in joining["undo"]:
            photo_sites.answer(self.ws, **step)
        self.assertEqual(self.index()["sites"], spoken)

        # One more photo of another panel asks nothing again of these two.
        self.photo(1, Shot(455, 445, 330, 5), "2026-03-06T10:00:00")
        store, asked, real = photo_fits.Kept(self.ws), set(), visual.fits_near
        metas, _ = photo_regions.visible(self.ws, media._state(self.ws))
        kept = {store.marks_path(photo_fits.pixels(view, metas)): sat for view, sat in self.sat.items()}

        def spy(files, jobs, *more, **others):
            asked.update(frozenset(kept.get(files[n]) for n in job["of"]) for job in jobs)
            return real(files, jobs, *more, **others)

        with mock.patch.object(visual, "fits_near", side_effect=spy):
            photo_sites.catch_up(self.ws)
        self.assertTrue(asked)
        self.assertNotIn({0, 1}, asked)
        photo_sites.answer(self.ws, [old["anchor"]], "apart", first["anchor"])
        now = self.index()["sites"]
        self.assertEqual(len(now), 3)
        self.assertFalse([offer for site in now for offer in site["offers"] if "shown_by" in offer])


if __name__ == "__main__":
    unittest.main()
