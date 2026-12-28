"""The same place seen again, on invented photos of invented painted panels: what lines two views up, what makes a site,
its window and its place, and what a person says of them."""
import base64
import cmath
import contextlib
import itertools
import json
import math
import os
import random
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest import mock

from collator import CollatorError, clip_stills, media, packages, page_lapse, page_sites, photo_fits, photo_lapse, photo_lay, photo_pairs, photo_regions, photo_sites, records, region_maps, sources, workspace
from extractors import visual
from _helpers import TempCache
from test_media import clip as film, picture
from test_photo_regions import MAP, SIDES, VIEWS, manifest, view as label

WORLD = 900
PARTS = {**MAP, "regions": [{"id": "car", "name": "Car"}, *({"within": "car", **row} for row in MAP["regions"]),
                            {"id": "grille", "name": "Grille", "within": "front"}, {"id": "badge", "name": "Badge", "within": "grille"},
                            {"id": "hinge", "name": "Hinge", "within": "door", "sided": True}]}


def panel(path, seed):
    """A painted panel with specks, blots, and scratches all over it, no two seeds alike."""
    return grey(path, WORLD, tones(seed))


def tones(seed, specks=1500, rough=22):
    draw = random.Random(seed)
    tone = [150.0 + draw.uniform(-rough, rough) for _ in range(WORLD * WORLD)]
    for _ in range(specks):
        x, y, r, d = draw.uniform(0, WORLD), draw.uniform(0, WORLD), draw.choice((2.2, 3, 4, 6, 9, 14)), draw.uniform(-60, 60)
        stretch = draw.uniform(0.6, 1.6)
        for row in range(max(0, int(y - 2 * r)), min(WORLD, int(y + 2 * r) + 1)):
            for col in range(max(0, int(x - 2 * r)), min(WORLD, int(x + 2 * r) + 1)):
                far = ((col - x) / stretch) ** 2 + ((row - y) * stretch) ** 2
                if far < 4 * r * r:
                    tone[row * WORLD + col] += d * math.exp(-far / (r * r))
    return tone


def grey(path, side, tone):
    rows = b"".join(b"\0" + bytes(max(0, min(255, int(v))) for v in tone[n * side:(n + 1) * side]) for n in range(side))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))
    return path


class Shot:
    """A square view of a panel: its middle, how much of the panel its height spans, and its turn."""

    def __init__(self, x=450, y=450, span=400, turn=0.0, side=640):
        self.middle, self.step, self.side = complex(x, y), span * cmath.exp(1j * math.radians(turn)), side

    def lies(self, z):
        return self.middle + self.step * (z - complex(0.5, 0.5))

    def onto(self, other):
        """The fit that carries this view onto another, as it truly is: (a, b)."""
        return self.step / other.step, (self.middle - self.step * complex(.5, .5) - other.middle) / other.step + complex(.5, .5)

    def take(self, world, path):
        at = lambda z: ((w := self.lies(z)).real / WORLD, w.imag / WORLD)  # noqa: E731
        corner, right, down = at(0j), at(1 + 0j), at(1j)
        path.write_bytes(visual.warp(world, corner, (right[0] - corner[0], right[1] - corner[1]), (down[0] - corner[0], down[1] - corner[1]), self.side))
        return path


SCALE = [(0.05, 0.75, 0.95, 0.75)] + [(x, 0.75, x, 0.75 - long) for n in range(30)
                                      for x, long in [(0.05 + 0.9 * n / 29, 0.12 if n % 10 == 0 else 0.08 if n % 5 == 0 else 0.045)]]


def ruler(signs):
    """A ruler of eleven ticks down one side with an emblem at its foot, and small signs along the other, no two alike."""
    bars = [(0.15, 0.25, 0.15, 0.7)] + [(0.15, 0.25 + 0.045 * n, 0.2 if n % 5 == 0 else 0.18, 0.25 + 0.045 * n) for n in range(11)]
    bars += [(0.2, 0.76, 0.26, 0.76), (0.26, 0.76, 0.23, 0.81), (0.23, 0.81, 0.2, 0.76), (0.21, 0.79, 0.25, 0.83)]
    for n, (x, y) in enumerate(((0.8, 0.3), (0.78, 0.72), (0.85, 0.5), (0.5, 0.9), (0.45, 0.1), (0.7, 0.18))[:signs]):
        draw = random.Random(500 + n)
        at = [(x + draw.uniform(-0.025, 0.025), y + draw.uniform(-0.025, 0.025)) for _ in range(5)]
        bars += [(*one, *two) for one, two in zip(at, at[1:])]
    return bars


def woven(seed, pitches=((3, 5), (5, 4), (12, 3))):
    """A panel that is fine texture all over, with no speck on it."""
    draw, tone = random.Random(seed), [150.0] * (WORLD * WORLD)
    for pitch, much in pitches:
        n = WORLD // pitch + 2
        grid = [[draw.gauss(0, much) for _ in range(n)] for _ in range(n)]
        for y in range(WORLD):
            r, v = y // pitch, y % pitch / pitch
            row = [(1 - v) * p + v * q for p, q in zip(grid[r], grid[r + 1])]
            for x in range(WORLD):
                c, u = x // pitch, x % pitch / pitch
                tone[y * WORLD + x] += (1 - u) * row[c] + u * row[c + 1]
    return tone


def ridged(seed):
    """A panel of fine ridges that all run one way."""
    tone = woven(seed, ((3, 3), (6, 6), (14, 6)))
    return [tone[y * WORLD + x // 9] for y in range(WORLD) for x in range(WORLD)]


def with_marks_of(path, picture, other, some, moved=0, by=0.13):
    """A file of marks with the picture of `picture`, the marks of `other`, and `some` of the first's own among them. As
    many more as `moved` lie to one side of their places, and each of those once more half a picture away."""
    def parts(data):
        n, _, _, across, high = struct.unpack_from("<5i", data, 4)
        look = (len(data) - 24 - across * high) // n - 16
        return n, data[24:24 + 16 * n], data[24 + 16 * n:24 + (16 + look) * n], data[24 + (16 + look) * n:], look

    (n, at, looks, shown, look), (m, others_at, others, _, _) = (parts(f.read_bytes()) for f in (picture, other))
    chosen = [n * k // some for k in range(some)]
    places, copies = [at[16 * k:16 * k + 16] for k in chosen], [looks[look * k:look * k + look] for k in chosen]
    for k in [k for k in range(n) if k not in chosen][:moved]:
        x, y, *rest = struct.unpack("<4f", at[16 * k:16 * k + 16])
        places += [struct.pack("<4f", x + by, y, *rest), struct.pack("<4f", x + by, y + (0.5 if y < 0.5 else -0.5), *rest)]
        copies += [bytes(max(0, v - 9 * (j % 3)) for j, v in enumerate(looks[look * k:look * k + look]))] * 2
    path.write_bytes(b"CMK2" + struct.pack("<i", m + len(copies)) + picture.read_bytes()[8:24]
                     + others_at + b"".join(places) + others + b"".join(copies) + shown)
    return path


def through_glass(path, tone, shot, moved=0j, turned=0.0, bars=SCALE, strays=None, light=0):
    """A view of a panel through a round glass with something printed on it, the glass moved and turned a little. `strays`
    is another panel, a few bits of which lie in the view as the print does, and `light` how bright the eight glints of its lamp are."""
    side, out = shot.side, []
    for row in range(side):
        z, step = shot.lies(complex(0, row / side)), shot.step / side
        for col in range(side):
            at = z + step * col
            x, y = min(WORLD - 2, max(0, at.real)), min(WORLD - 2, max(0, at.imag))
            n, u, v = int(y) * WORLD + int(x), x % 1, y % 1
            out.append((tone[n] * (1 - u) + tone[n + 1] * u) * (1 - v) + (tone[n + WORLD] * (1 - u) + tone[n + WORLD + 1] * u) * v)
    for x, y in ((0.35, 0.3), (0.62, 0.42), (0.4, 0.66), (0.6, 0.75)) if strays else ():
        to = moved * side
        for row in range(int(y * side), int(y * side) + 18):
            for col in range(int(x * side), int(x * side) + 18):
                at = shot.lies(complex(col, row) / side)
                out[(row + round(to.imag)) * side + col + round(to.real)] = strays[int(at.imag) * WORLD + int(at.real)]
    for n in range(8) if light else ():
        z, r = (0.5 + 0.5j + moved + 0.4 * cmath.exp(1j * math.pi * n / 4)) * side, 0.04 * side
        for row in range(max(0, int(z.imag - 3 * r)), min(side, int(z.imag + 3 * r))):
            for col in range(max(0, int(z.real - 3 * r)), min(side, int(z.real + 3 * r))):
                out[row * side + col] += light * math.exp(-abs(complex(col, row) - z) ** 2 / r ** 2)
    turn = cmath.exp(1j * math.radians(turned))
    for x0, y0, x1, y1 in bars:
        a, b = ((complex(x, y) - 0.5 - 0.5j) * turn + 0.5 + 0.5j + moved for x, y in ((x0, y0), (x1, y1)))
        for n in range(int(abs(b - a) * side * 2) + 1):
            z = (a + (b - a) * n / (abs(b - a) * side * 2)) * side
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    col, row = round(z.real) + dx, round(z.imag) + dy
                    if 0 <= col < side and 0 <= row < side:
                        out[row * side + col] = 15.0
    centre = (0.5 + 0.5j + moved) * side
    out = [v if abs(complex(n % side, n // side) - centre) < 0.49 * side else 5.0 for n, v in enumerate(out)]
    return grey(path, side, out)


def under(root):
    return {str(p.relative_to(root)): (p.stat().st_mtime_ns, p.stat().st_size) for p in sorted(root.rglob("*"))}


class PlaceTests(unittest.TestCase):
    """Where a site is, from where its views are placed: numbers and a map alone, no pictures."""

    def settle(self, votes):
        chart = region_maps.Map(PARTS, {"view": VIEWS, "side": SIDES})
        return photo_sites._settle({(r, s): w for r, s, w in votes}, chart)

    def test_one_place_stands_and_keeps_its_side(self):
        self.assertEqual(self.settle([("door", "left", 3)]), ("door", "left", []))
        self.assertEqual(self.settle([("roof", None, 1)]), ("roof", None, []))
        self.assertEqual(self.settle([]), (None, None, []))

    def test_a_place_by_a_look_stands_before_one_by_the_time_and_after_a_label(self):
        chart = region_maps.Map(PARTS, {"view": VIEWS, "side": SIDES})
        site = {"views": [{"source": sid, "view": sid + "#image", "kind": "photo", "core": True} for sid in "abc"]}
        placed = lambda *bases: {sid: {"places": [{"region": region, "side": None, "basis": basis}] if basis else []}  # noqa: E731
                                 for sid, region, basis in zip("abc", ("hood", "roof", "door"), bases)}
        where = lambda *bases: (lambda p: (p["region"], p["basis"]))(photo_sites._place(site, placed(*bases), chart, {}))  # noqa: E731
        self.assertEqual((where("near", "alike", None), where("near", "alike", "label")), (("roof", "alike"), ("door", "label")))

    def test_a_part_stands_before_the_region_it_is_in(self):
        self.assertEqual(self.settle([("door", "left", 2), ("handle", "left", 2)]), ("handle", "left", []))
        self.assertEqual(self.settle([("front", None, 2), ("grille", None, 1), ("badge", None, 2)]), ("badge", None, []))
        self.assertEqual(self.settle([("car", None, 5), ("hood", None, 2)]), ("hood", None, []))

    def test_a_part_that_few_views_name_does_not_stand_for_the_rest(self):
        self.assertEqual(self.settle([("door", "left", 20), ("handle", "left", 1)]), ("door", "left", []))

    def test_different_parts_of_one_region_are_that_region(self):
        self.assertEqual(self.settle([("hood", None, 2), ("grille", None, 2)]), ("front", None, []))
        self.assertEqual(self.settle([("hood", None, 1), ("badge", None, 2)]), ("front", None, []))

    def test_the_side_stands_only_when_they_share_it(self):
        self.assertEqual(self.settle([("handle", "left", 2), ("hinge", "left", 2)]), ("door", "left", []))
        self.assertEqual(self.settle([("handle", "left", 2), ("hinge", "right", 2)]), ("door", None, []))

    def test_unrelated_regions_each_well_supported_place_nothing_and_are_named(self):
        self.assertEqual(self.settle([("roof", None, 3), ("wheel", "left", 3)]), (None, None, ["roof", "wheel"]))
        self.assertEqual(self.settle([("roof", None, 3), ("handle", "left", 2)]), (None, None, ["handle", "roof"]))

    def test_a_stray_label_does_not_unsettle_the_rest(self):
        self.assertEqual(self.settle([("roof", None, 9), ("wheel", "left", 1)]), ("roof", None, []))
        self.assertEqual(self.settle([("hood", None, 4), ("grille", None, 4), ("roof", None, 1)]), ("front", None, []))

    def test_the_whole_subject_is_a_place_only_when_nothing_narrower_is_named(self):
        self.assertEqual(self.settle([("car", None, 2)]), ("car", None, []))

    def test_a_region_that_holds_only_its_own_parts_is_a_place_on_a_map_of_several(self):
        chart = region_maps.Map({**MAP, "regions": [*MAP["regions"], {"id": "grille", "name": "Grille", "within": "front"}]}, {"view": VIEWS, "side": SIDES})
        settle = lambda votes: photo_sites._settle({(r, None): w for r, w in votes}, chart)  # noqa: E731
        self.assertEqual(settle([("hood", 1), ("grille", 1)]), ("front", None, []))
        self.assertEqual(settle([("hood", 4), ("grille", 4), ("roof", 1)]), ("front", None, []))
        self.assertEqual(settle([("hood", 1), ("grille", 1), ("roof", 1)]), (None, None, ["grille", "hood", "roof"]))
        self.assertEqual(settle([("front", 1), ("roof", 1)]), (None, None, ["front", "roof"]))


def lies(x, y=0.0, scale=1.0, turn=0.0, off_line=20, alike=0.6):
    """What the reading of a pair says when the first lies so on the second."""
    a = scale * cmath.exp(1j * math.radians(turn))
    return {"pairs": 60, "agree": off_line + 8, "a": [a.real, a.imag], "b": [x, y], "from": [0.1, 0.1, 0.9, 0.9], "on": [0.1, 0.1, 0.9, 0.9], "mirror": False,
            "log_chance": -40.0, "off_line": off_line, "alike": alike, "parts": 0.8, "shared": 0.8}


class GraphTests(unittest.TestCase):
    """Which fits stand when they are put together: numbers alone, no pictures."""

    def graph(self, found, fits=None):
        views = {v: {"pixels": v, "source": v, "group": "photo", "map": "m", "subject": "s", "aspect": 1.0} for v in "abcd"}
        graph = photo_sites._graph(views, {tuple(pair): row for pair, row in found.items()}, fits or {})
        return {one + two for one in graph for two in graph[one] if one < two}

    def test_a_fit_that_the_ways_around_it_deny_is_dropped(self):
        found = {"ab": lies(0.1), "bc": lies(0.1), "ac": lies(0.2), "ad": lies(0.1), "bd": lies(0.0), "cd": lies(0.6, off_line=4, alike=0.3)}
        self.assertEqual(self.graph(found), {"ab", "bc", "ac", "ad", "bd"})

    def test_an_unsure_fit_stands_only_with_another_way_to_it(self):
        weak = lies(0.2, off_line=3, alike=0.22)
        weak["parts"] = 0.1
        self.assertLess(photo_fits.claim(weak)["sure"], photo_sites.SURE)
        self.assertEqual(self.graph({"ac": weak}), set())
        self.assertEqual(self.graph({"ac": weak, "ab": lies(0.1), "bc": lies(0.1)}), {"ac", "ab", "bc"})

    def test_a_persons_fit_is_never_dropped(self):
        fits = {("c", "d"): {"a": [1.0, 0.0], "b": [0.6, 0.0], "mirror": False, "turn": 0.0, "scale": 1.0}}
        found = {"ab": lies(0.1), "bc": lies(0.1), "ac": lies(0.2), "ad": lies(0.1), "bd": lies(0.0), "cd": lies(-0.1)}
        self.assertIn("cd", self.graph(found, fits))

    def chained(self, count, words=()):
        """The sites of a row of views, each fitted to the next three."""
        names = [f"v{n:02}" for n in range(count)]
        views = {v: {"pixels": v, "source": v, "track": None, "group": "photo", "map": "m", "subject": "s", "aspect": 1.0,
                     "order": n, "kind": "photo", "height": 1000} for n, v in enumerate(names)}
        found = {(names[n], names[m]): lies(0.01 * (m - n)) for n in range(count) for m in range(n + 1, min(count, n + 4))}
        graph = photo_sites._graph(views, found, {})
        return names, photo_sites._found(views, graph, dict(words), {}, {})

    def test_a_long_row_of_views_of_one_patch_is_one_site(self):
        names, sites = self.chained(26)
        self.assertGreater(25, 3 * photo_sites.HOPS)
        self.assertEqual([(site["anchor"], sorted(site["core"])) for site in sites], [(names[0], names)])
        for n, name in enumerate(names):
            x, _ = photo_fits.carry(sites[0]["reached"][name], (0.5, 0.5))
            self.assertAlmostEqual(x, 0.5 - 0.01 * n, places=6)

    def by_way_of_one(self, tie=False, aside=0.0):
        """Three views of one patch, and three more that lie on them only by way of one that shows a part of it."""
        names = ["a0", "a1", "a2", "w", "b0", "b1", "b2"]
        views = {v: {"view": v, "pixels": v, "source": v, "track": None, "group": "photo", "map": "m", "subject": "s", "aspect": 1.0,
                     "order": n, "kind": "photo", "height": 1000} for n, v in enumerate(names)}
        found = {(one, two): lies(0.02) for some in (names[:3], names[4:]) for one, two in itertools.combinations(some, 2)}
        found.update({(one, "w"): lies(0.6) for one in names[:3]})
        found.update({("w", two): lies(-0.55, aside) for two in names[4:]})
        if tie:
            found["a1", "b1"] = lies(0.03)
        return views, photo_sites._graph(views, found, {})

    def test_views_tied_to_an_anchor_by_a_way_through_others_alone_are_looked_at(self):
        views, graph = self.by_way_of_one()
        whole = photo_sites._whole(views, graph, {}, {}, {}, {})
        self.assertEqual([sorted(site["core"]) for site in whole["first"][0]][0], ["a0", "a1", "a2", "b0", "b1", "b2"], "until then they stay")
        (anchor, mark, _, mine), = whole["unsettled"]
        self.assertEqual((anchor, sorted(mine)), ("a0", ["a0", "a1", "a2", "b0", "b1", "b2"]))
        kept = {anchor: [(mark, {"of": sorted(mine), "groups": [], "tied": sorted(mine)})]}
        whole = photo_sites._whole(views, graph, {}, {}, {}, kept)
        self.assertEqual((whole["parted"], whole["unsettled"]), ({}, []), "found to be tied near the window")
        views, graph = self.by_way_of_one(tie=True)
        self.assertEqual(photo_sites._whole(views, graph, {}, {}, {}, {})["unsettled"], [], "one fit on many marks is enough")

    def two_sittings(self, ties, first=4, second=4, basis="marks"):
        """Views of two sittings, fitted to each other within each and by `ties` alone between the two, all where these put
        them: (the views, what they are fitted by, their fits onto the first)."""
        names = [f"{sitting}{n}" for sitting, count in (("a", first), ("b", second)) for n in range(count)]
        fit = lambda points: {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "sure": 0.9, "points": points, "basis": "marks"}  # noqa: E731
        graph = {name: {} for name in names}
        for one, two in itertools.permutations(names, 2):
            if one[0] == two[0]:
                graph[one][two] = fit(30)
            elif (one, two) in ties or (two, one) in ties:
                graph[one][two] = fit(ties.get((one, two), ties.get((two, one))))
        return names, graph, {name: {**fit(30), "basis": basis if name[0] == "b" else "marks"} for name in names}

    def test_a_group_that_one_or_two_fits_on_few_marks_hold_to_a_site_is_looked_at(self):
        def looked(ties, **more):
            names, graph, fits = self.two_sittings(ties, **more)
            tied, groups = photo_lay.loose(graph, "a0", (0.0, 0.0, 1.0), fits)
            self.assertEqual(sorted(tied.union(*groups)), sorted(names))
            return [sorted(group) for group in groups]
        others = ["b0", "b1", "b2", "b3"]
        self.assertEqual(looked({("a1", "b1"): 11}), [others])
        self.assertEqual(looked({("a1", "b1"): 11, ("a2", "b2"): 7}), [others])
        self.assertEqual(looked({("a1", "b1"): 11, ("a2", "b2"): 7, ("a3", "b0"): 6}), [], "three hold it")
        self.assertEqual(looked({("a1", "b1"): photo_lay.PLENTY}), [], "or one on many marks")
        self.assertEqual(looked({("a1", "b1"): 11}, first=3, second=3), [others[:3]], "the smallest there are")
        self.assertEqual(looked({("a1", "b1"): 11}, second=2), [], "a view or two are left as they are")
        self.assertEqual(looked({("a1", "b1"): 11}, first=2), [])
        self.assertEqual(looked({("a1", "b1"): 11}, basis="person"), [], "and so is what a person laid there")

    def looks(self, links, silent=0):
        """What looks near the window give: these fits, and two pictures that differ there but for the first `silent` between the sittings."""
        def looked(store, pixels, at, pairs, middle, side, workers, told):
            across = [pair for pair in pairs if pair[0][0] != pair[1][0]]
            told.update({pair: pair in across[:silent] for pair in pairs})
            return links
        return mock.patch.object(photo_lay, "_links", side_effect=looked)

    def test_a_group_is_parted_only_where_the_looks_speak_against_it(self):
        names, graph, fits = self.two_sittings({})
        days = {name: name for name in names}

        def after(silent, graph=graph, some=names):
            with self.looks([], silent) as asked:
                tied, groups = photo_lay.untied(None, {}, days, graph, "a0", (0.0, 0.0, 1.0), {name: fits[name] for name in some})
            self.assertEqual(sorted(tied.union(*groups)), sorted(some), "a group that stays is tied")
            return [sorted(group) for group in groups], sum(one[0] != two[0] for one, two in asked.call_args[0][3])
        groups, across = after(0)
        self.assertEqual(groups, [["b0", "b1", "b2", "b3"]])
        self.assertEqual(after(across)[0], [], "nothing found and nothing against it")
        self.assertEqual(after(across // 8 + 1)[0], [], "one look in eight finds the two alike or too little to tell")
        self.assertEqual(after(0, some=["a0", "a1", "b0", "b1"])[0], [["b0", "b1"]], "the smallest there are")
        self.assertEqual(after(1, some=["a0", "a1", "b0", "b1"])[0], [])
        thin = self.two_sittings({("a1", "b1"): 11})[1]
        self.assertEqual(after(0, thin)[0], [["b0", "b1", "b2", "b3"]])
        self.assertEqual(after(across // 8 + 1, thin)[0], [], "nor does one fit on few marks")

    def test_a_look_says_what_it_let_stand(self):
        rows = [{"seen": 1200, "half": 0.3, "log_chance": 0.0, "spots": []}, {"seen": 60, "half": 0.3, "log_chance": 0.0, "spots": []},
                {"seen": 1200, "half": 0.7, "log_chance": 0.0, "spots": []}, {"seen": 1200, "log_chance": 0.0, "spots": []}]
        pairs, at, told = [("a", name) for name in "bcde"], dict.fromkeys("abcde", (1 + 0j, 0j)), {}
        store = mock.Mock(through_glass=lambda: set())
        with mock.patch.object(photo_lay.visual, "fits_near", return_value=rows) as asked:
            self.assertEqual(photo_lay._links(store, dict.fromkeys("abcde", "x"), at, pairs, 0.5 + 0.5j, 1.0, 1, told), [])
        self.assertEqual([told[pair] for pair in pairs], [False, True, True, True])
        self.assertTrue(asked.call_args[1]["pictures"])

    def test_a_thinly_held_group_is_parted_only_where_nothing_near_the_window_bears_it_out(self):
        names, graph, fits = self.two_sittings({("a1", "b1"): 11})
        days = {name: name for name in names}

        def after(found, pairs=None):
            links = [(one, two, 1 + 0j, complex(off), 0.5 + 0.5j, 0.1, 9, []) for one, two, off in found]
            with self.looks(links) as asked, mock.patch.object(photo_lay, "LOOKED", pairs or photo_lay.LOOKED):
                groups = photo_lay.untied(None, {}, days, graph, "a0", (0.0, 0.0, 1.0), fits)[1]
            self.assertGreaterEqual(sum(one[0] != two[0] for one, two in asked.call_args[0][3]), photo_lay.LOOKED)
            return [sorted(group) for group in groups]
        self.assertEqual(after([]), [["b0", "b1", "b2", "b3"]])
        self.assertEqual(after([("a2", "b3", 0.4)]), [["b0", "b1", "b2", "b3"]], "one that lies elsewhere speaks for nothing")
        self.assertEqual(after([("a1", "b1", 0.0)]), [["b0", "b1", "b2", "b3"]], "the same two again are the same marks again")
        self.assertEqual(after([("a2", "b3", 0.0)]), [])
        self.assertEqual(after([], pairs=99), [], "too few were looked at to say so")

    def test_the_views_that_no_two_fits_part_from_an_anchor(self):
        ways = {"a": {"b": 2, "c": 1}, "b": {"a": 2, "c": 1}, "c": {"a": 1, "b": 1, "d": 2}, "d": {"c": 2}}
        self.assertEqual(photo_lay._held(ways, "a"), {"a", "b"}, "two lead to b by themselves and a third by way of c")
        ways["d"]["a"] = ways["a"]["d"] = 1
        self.assertEqual(photo_lay._held(ways, "a"), {"a", "b", "c", "d"})

    def test_views_that_nothing_ties_to_an_anchor_have_a_site_of_their_own(self):
        views, graph = self.by_way_of_one()
        (anchor, mark, _, mine), = photo_sites._whole(views, graph, {}, {}, {}, {})["unsettled"]
        verdict = {"of": sorted(mine), "groups": [["b0", "b1", "b2"]], "tied": ["a0", "a1", "a2"]}
        for name in (mark, "of the site as it was before"):
            whole = photo_sites._whole(views, graph, {}, {}, {}, {anchor: [(name, verdict)]})
            sites = [site for site in whole["first"][0] if photo_sites._listed(site, views, {})]
            self.assertEqual([(site["anchor"], sorted(site["core"])) for site in sites if site["anchor"] != "w"], [("a0", ["a0", "a1", "a2"]), ("b0", ["b0", "b1", "b2"])])
            self.assertEqual([row[:2] for row in whole["unsettled"]], [] if name == mark else [(anchor, mark)], "an earlier word parts them until the site is looked at as it is now")
        for site in sites:
            reached = site["reached"].keys() & {"a0", "a1", "a2", "b0", "b1", "b2"}
            self.assertTrue(site["anchor"] == "w" or reached == site["core"], "no way leads from the one to the other")

    def test_a_group_that_is_parted_takes_nothing_from_the_other_sites(self):
        views, graph = self.by_way_of_one(aside=0.3)
        shared = {name: {**views["w"], "view": name, "pixels": name, "source": name, "order": 10 + n} for n, name in enumerate(("c0", "c1", "c2"))}
        views |= shared
        found = {("c0", "c1"): lies(0.02), ("c1", "c2"): lies(0.02), ("c0", "c2"): lies(0.02), ("b0", "c0"): lies(0.0, 0.3), ("b1", "c1"): lies(0.0, 0.3)}
        graph = {view: {**photo_sites._graph(views, found, {})[view], **graph.get(view, {})} for view in views}
        mine = ["a0", "a1", "a2", "b0", "b1", "b2"]
        before = {site["anchor"]: (sorted(site["core"]), sorted(site["reached"])) for site in photo_sites._whole(views, graph, {}, {}, {}, {})["first"][0]}
        self.assertEqual(before["c0"][0], ["c0", "c1", "c2"])
        verdict = {"a0": [("then", {"of": mine, "groups": [mine[3:]], "tied": mine[:3]})]}
        whole = photo_sites._whole(views, graph, {}, {}, {}, verdict)
        after = {site["anchor"]: (sorted(site["core"]), sorted(site["reached"])) for site in whole["first"][0]}
        self.assertEqual({anchor: after.get(anchor) for anchor in before if anchor != "a0"}, {anchor: held for anchor, held in before.items() if anchor != "a0"})
        self.assertEqual(after["b0"][0], ["b0", "b1", "b2"])
        self.assertEqual(set(before["a0"][1]) - set(after["a0"][1]) - set(after["b0"][1]), set(), "no view is dropped")

    def test_what_only_a_parted_group_leads_to_goes_with_it(self):
        views, _ = self.by_way_of_one()
        views["d0"] = {**views["w"], "view": "d0", "pixels": "d0", "source": "d0", "order": 20}
        inside = [("a0", "a1"), ("a1", "a2"), ("a0", "a2"), ("b0", "b1"), ("b1", "b2"), ("b0", "b2"), ("a0", "b0"), ("b1", "d0")]
        graph = photo_sites._graph(views, {pair: lies(0.02, off_line=9 if pair == ("a0", "b0") else 20) for pair in inside}, {})
        mine = ["a0", "a1", "a2", "b0", "b1", "b2"]
        whole = photo_sites._whole(views, graph, {}, {}, {}, {"a0": [("then", {"of": mine, "groups": [mine[3:]], "tied": mine[:3]})]})
        cores = {site["anchor"]: site["core"] for site in whole["first"][0]}
        self.assertEqual(cores["a0"], {"a0", "a1", "a2"})
        self.assertEqual(cores["b0"], {"b0", "b1", "b2", "d0"})

    def test_after_any_parting_every_view_that_was_in_a_site_is_in_one(self):
        def held(sites, views):
            listed = [site for site in sites if photo_sites._listed(site, views, {})]
            return set().union(*(photo_sites._showing(site, views, photo_sites._framed(site, views, {})[0]) for site in listed))

        parted = 0
        for seed in range(150):
            chance = random.Random(seed)
            views, _ = self.by_way_of_one()
            views = {f"v{n}": {**views["w"], "view": f"v{n}", "pixels": f"v{n}", "source": f"s{chance.randrange(9)}", "order": n} for n in range(12)}
            at = {view: chance.uniform(0, 1.2) for view in views}
            pairs = [pair for pair in itertools.combinations(views, 2) if views[pair[0]]["source"] != views[pair[1]]["source"] and abs(at[pair[0]] - at[pair[1]]) < 0.6]
            graph = photo_sites._graph(views, {(one, two): lies(at[one] - at[two], off_line=chance.choice((9, 20, 30))) for one, two in chance.sample(pairs, min(16, len(pairs)))}, {})
            before = photo_sites._whole(views, graph, {}, {}, {}, {})
            verdicts = {}
            for anchor, _, square, mine in before["unsettled"]:
                tied, groups = photo_lay.loose(graph, anchor, square, mine)
                verdicts[anchor] = [("then", {"of": sorted(mine), "groups": [sorted(group) for group in groups], "tied": sorted(tied)})]
            after = photo_sites._whole(views, graph, {}, {}, {}, verdicts)
            parted += bool(after["parted"])
            self.assertEqual(held(before["base"], views) - held(after["first"][0], views), set(), seed)
        self.assertGreater(parted, 20)

    def test_a_parting_brings_nothing_else_to_the_sites_beside_it(self):
        site = lambda anchor, *others: {"anchor": anchor, "reached": dict.fromkeys((anchor, *others))}  # noqa: E731
        way = lambda first, second, told: {"first": first, "second": second, "told": told}  # noqa: E731
        before, sites = [site("a", "a1", "b", "b1"), site("c", "c1")], [site("a", "a1"), site("b", "b1"), site("c", "c1")]
        earlier = [way("v", "c", "then"), way("c", "a", "then"), way("v", "a", "then"), way("w", "c", "then")]
        ways = [way("c", "v", "now"), way("left", "c", "now"), way("c", "a", "now"), way("c", "b", "now"), way("left", "b", "now"), way("v", "a", "now")]
        led = photo_sites._as_led(before, sites, earlier, ways)
        self.assertEqual({(row["first"], row["second"], row["told"]) for row in led},
                         {("v", "c", "then"), ("w", "c", "then"), ("c", "a", "now"), ("c", "b", "now"), ("left", "b", "now"), ("v", "a", "now")})
        self.assertEqual({row["told"] for row in photo_sites._as_led(sites, [site("a"), site("b"), site("c")], earlier, ways)}, {"now"}, "every one was changed")

    def test_a_view_brought_to_a_site_goes_where_the_pictures_it_was_paired_with_went(self):
        views, _ = self.by_way_of_one()
        views["d0"] = {**views["w"], "view": "d0", "pixels": "d0", "source": "d0", "order": 20}
        inside = [("a0", "a1"), ("a1", "a2"), ("a0", "a2"), ("b0", "b1"), ("b1", "b2"), ("b0", "b2"), ("a0", "b0")]
        graph = {**photo_sites._graph(views, {pair: lies(0.02, off_line=9 if pair == ("a0", "b0") else 20) for pair in inside}, {}), "d0": {}}
        mine = ["a0", "a1", "a2", "b0", "b1", "b2"]
        whole = photo_sites._whole(views, graph, {}, {}, {}, {"a0": [("then", {"of": mine, "groups": [mine[3:]], "tied": mine[:3]})]})
        by = {"site": None, "sure": 0.9, "pairs": 5, "days": 2}
        old = next(site for site in whole["base"] if site["anchor"] == "a0")
        old = {**old, "reached": {**old["reached"], "d0": {**old["reached"]["b0"], "b": [0.1, 0.0]}}, "brought": {"d0": by}}
        for others, home in ((("b0", "b1", "a1"), "b0"), (("b0", "a1", "a2"), "a0"), ((), "a0")):
            sites = [dict(site) for site in whole["first"][0]]
            photo_sites._as_brought(sites, [old], [{"first": "a0", "second": "d0", "links": [[other, "d0"] for other in others]}], views, {})
            (site,) = [site for site in sites if "d0" in site["core"]]
            self.assertEqual((site["anchor"], site["unlined"], site["brought"]), (home, {"d0"}, {"d0": by}))
            with mock.patch.object(photo_sites, "_row", lambda view, fit, *_: {"view": view["view"], "fit": fit}):
                rows, *_ = photo_sites._members(site, views, {}, {}, {})
            row, = [row for row in rows if row["view"] == "d0"]
            self.assertEqual((row["fit"], row["brought"]), (None, by))
        sites = [dict(site) for site in whole["first"][0]]
        now = [{"first": "a0", "second": "d0", "links": [["a1", "d0"], ["b1", "d0"]]}, {"first": "b0", "second": "d0", "links": [["b0", "d0"], ["b2", "d0"]]}]
        photo_sites._as_brought(sites, [old], now, views, {})
        self.assertEqual([site["anchor"] for site in sites if "d0" in site["core"]], ["b0"], "what is known by now counts as well")
        sites = [dict(site) for site in whole["first"][0]]
        photo_sites._as_brought(sites, [{**old, "brought": {"b1": by}}], [], views, {})
        self.assertFalse(any(site.get("brought") for site in sites), "it shows in a site already")

    def test_a_stay_with_no_still_lined_up_is_listed_once_where_it_is_to_stay(self):
        def row(at, track, fit=None, **more):
            return {"view": f"c#{at}", "source": "c", "kind": "still", "track": track, "at_ms": at, "said": False, "fit": fit, "sharp": at / 1000, "steady": 0.5, "sure": 0.8, "found": 0.9, **more}

        rows = [row(100, 1), row(200, 2, stays=True), row(300, 2, stays=True), row(400, 2), row(500, 3, stays=True), row(600, 3, {"a": 1}, stays=False)]
        self.assertEqual([one["view"] for one in photo_sites._one_a_track(rows)], ["c#300", "c#600"])
        self.assertFalse(any("stays" in one for one in rows))

    def test_a_view_many_steps_from_the_new_anchor_goes_with_its_group(self):
        views, _ = self.by_way_of_one()
        row = [f"b{n}" for n in range(8)]
        views = {**{v: views[v] for v in ("a0", "a1", "a2")}, **{v: {**views["w"], "view": v, "pixels": v, "source": v, "order": 10 + n} for n, v in enumerate(row)}}
        found = {pair: lies(0.02) for pair in (("a0", "a1"), ("a1", "a2"), ("a0", "a2"), *zip(row, row[1:]))}
        graph = photo_sites._graph(views, {**found, ("a0", "b3"): lies(0.02, off_line=9)}, {})
        graph["a0"]["b3"]["sure"] = graph["b3"]["a0"]["sure"] = 0.7
        (site, *_), _ = photo_sites._gathered(views, graph, {}, {}, {})
        old = {**site, "reached": photo_sites._reach(graph, "a0", (), 20)}
        old["core"] = set(old["reached"])
        sites = [old]
        photo_sites._part_off(sites, old, set(row), views, graph, {}, {})
        self.assertEqual([(one["anchor"], sorted(one["core"])) for one in sites], [("a0", ["a0", "a1", "a2"]), ("b0", row)])

    def test_a_group_never_takes_the_anchor_of_another_site_for_its_own(self):
        views, _ = self.by_way_of_one()
        inside = [("a0", "a1"), ("a1", "a2"), ("a0", "a2"), ("b0", "b1"), ("b1", "b2"), ("b0", "b2"), ("a0", "b0")]
        graph = photo_sites._graph(views, {pair: lies(0.02) for pair in inside}, {})
        (site, *_), _ = photo_sites._gathered(views, graph, {}, {}, {})
        other = {**site, "anchor": "b0", "core": {"b0"}, "reached": photo_sites._reach(graph, "b0"), "number": 2}
        sites = [site, other]
        photo_sites._part_off(sites, site, {"b0", "b1", "b2"}, views, graph, {}, {})
        self.assertEqual([one["anchor"] for one in sites], ["a0", "b0", "b1"])

    def test_moments_of_one_clip_that_are_parted_stay_and_are_not_lined_up(self):
        views, graph = self.by_way_of_one()
        for name in ("b0", "b1", "b2"):
            views[name] = {**views[name], "source": "clip", "track": 1}
        mine = ["a0", "a1", "a2", "b0", "b1", "b2"]
        whole = photo_sites._whole(views, graph, {}, {}, {}, {"a0": [("then", {"of": mine, "groups": [mine[3:]], "tied": mine[:3]})]})
        site = next(site for site in whole["first"][0] if site["anchor"] == "a0")
        self.assertEqual(site["unlined"], {"b0", "b1", "b2"})
        self.assertLessEqual({"b0", "b1", "b2"}, site["reached"].keys())

    def test_what_a_person_said_shows_another_place_is_not_led_back(self):
        names, sites = self.chained(26, {("v25", "v00"): "apart"})
        held = next(site for site in sites if site["anchor"] == "v00")
        self.assertNotIn("v25", held["core"])
        self.assertNotIn("v25", held["reached"])

    def test_moments_of_a_clip_with_nobody_in_them_line_nothing_up(self):
        views = {v: {"pixels": v, "source": v[0], "kind": "still", "group": "photo", "map": "m", "subject": "s", "aspect": 1.0}
                 for v in ("a1", "a2", "a3", "b1", "b2", "b3")}
        read = {v: {"marks": 100, "subject": share} for v, share in zip(views, (0.6, 0.5, -1, -1, -1, 0.7))}
        photo_sites._nobody(views, read)
        self.assertEqual([v for v in views if views[v].get("nobody")], ["a3"])
        graph = photo_sites._graph(views, {("a3", "b1"): lies(0.1), ("a1", "b1"): lies(0.1)}, {})
        self.assertEqual((set(graph["a3"]), set(graph["b1"])), (set(), {"a1"}))

    def test_an_instruments_own_marks_line_nothing_up(self):
        self.assertIsNone(photo_fits.claim(lies(0.0, off_line=4)))
        self.assertIsNotNone(photo_fits.claim(lies(0.1, off_line=4)))
        self.assertIsNotNone(photo_fits.claim(lies(0.0, off_line=40)))


@unittest.skipUnless(sys.platform == "darwin", "Vision and ImageIO")
class SettleTests(unittest.TestCase):
    """Where fits near a window put the views of a site: numbers alone, no pictures."""
    MIDDLE, SIDE = 0.5 + 0.5j, 0.8

    def setUp(self):
        draw = random.Random(5)
        self.true = {"anchor#image": (1 + 0j, 0j)}
        for n in range(7):
            self.true[f"v{n}#image"] = (draw.uniform(0.7, 1.5) * cmath.exp(1j * draw.uniform(-3, 3)), complex(draw.uniform(-0.3, 0.3), draw.uniform(-0.3, 0.3)))
        self.first = {view: (a * 1.08, b - 0.08 * a * (self.MIDDLE - b) / a + draw.uniform(-0.07, 0.07)) if view != "anchor#image" else (a, b)
                      for view, (a, b) in self.true.items()}

    def link(self, one, two, shift=0j, marks=15):
        (a, b), (c, d) = self.true[one], self.true[two]
        return one, two, a / c, (b - d) / c + shift / c, (self.MIDDLE - d) / c, 0.2 / abs(c), marks

    def off(self, at):
        return {view: abs(a * (self.MIDDLE - self.true[view][1]) / self.true[view][0] + b - self.MIDDLE) for view, (a, b) in at.items()}

    def test_views_are_put_where_most_of_their_fits_agree(self):
        views = sorted(self.true)
        links = [self.link(one, two) for n, one in enumerate(views) for two in views[n + 1:n + 4]]
        links.append(self.link("v2#image", "v6#image", shift=0.15))
        self.assertGreater(max(self.off(self.first).values()), 0.03)
        at = photo_lay.settle(self.first, links, {"anchor#image"}, self.MIDDLE, self.SIDE)
        self.assertLess(max(self.off(at).values()), 0.01)
        turned = photo_lay.settle(dict(reversed(list(self.first.items()))), links, {"anchor#image"}, self.MIDDLE, self.SIDE)
        self.assertEqual(turned, at, "in whatever order the views come")
        for view, (a, _) in at.items():
            self.assertAlmostEqual(abs(a / self.true[view][0]), 1.0, delta=0.02)
        self.assertEqual(at["anchor#image"], self.first["anchor#image"])

    def test_what_stays(self):
        links = [self.link("v0#image", "anchor#image"), self.link("v1#image", "anchor#image"), self.link("v2#image", "anchor#image", shift=0.6)]
        at = photo_lay.settle(self.first, links, {"anchor#image", "v1#image"}, self.MIDDLE, self.SIDE)
        self.assertNotEqual(at["v0#image"], self.first["v0#image"])
        self.assertEqual(at["v1#image"], self.first["v1#image"], "a fit a person gave")
        self.assertEqual(at["v2#image"], self.first["v2#image"], "one whose fits put it nowhere near")
        self.assertEqual(at["v3#image"], self.first["v3#image"], "one with no fit near the window")

    def fit(self, one, two, shift=0j):
        _, _, a, b, *_ = self.link(one, two, shift)
        return {"a": [a.real, a.imag], "b": [b.real, b.imag], "mirror": False}

    def test_a_view_that_more_of_its_fits_speak_against_than_for_is_told(self):
        views = sorted(self.true)
        def told(graph, links=(), fixed=("anchor#image",)):
            said = photo_lay._said(self.true, graph, links, self.MIDDLE, self.SIDE)
            return photo_lay._contradicted(self.true, said, set(fixed))

        right = {one: {two: self.fit(one, two) for two in views if two != one} for one in views}
        self.assertEqual(told(right), [])
        wrong = {**right, "v0#image": {two: self.fit("v0#image", two, 0.3 if two > "v2#image" else 0.0) for two in views if two != "v0#image"}}
        self.assertEqual(told(wrong), ["v0#image"], "four against, and three for")
        self.assertEqual(told(wrong, fixed=("anchor#image", "v0#image")), [], "a person's word stands")
        self.assertEqual(told(wrong, [self.link("v0#image", "v5#image")]), [], "a fit near the window says it before one between the whole views")
        self.assertEqual(told({"v0#image": {"v1#image": self.fit("v0#image", "v1#image", 0.3)}, "v1#image": {}}, [self.link("v0#image", "anchor#image"), self.link("v1#image", "anchor#image")]), [],
                         "as many for as against takes nothing away")
        self.assertEqual(told({}), [], "nor does no fit at all")

    def test_what_was_settled_goes_by_the_views_and_the_window(self):
        fits = {view: {"a": [a.real, a.imag], "b": [b.real, b.imag], "basis": "marks"} for view, (a, b) in self.first.items()}
        self.assertEqual(photo_lay.mark_of("anchor#image", [0, 0, 1], fits), photo_lay.mark_of("anchor#image", [0, 0, 1], dict(reversed(list(fits.items())))))
        self.assertNotEqual(photo_lay.mark_of("anchor#image", [0, 0, 1], fits), photo_lay.mark_of("anchor#image", [0, 0, 0.8], fits))
        self.assertTrue(photo_lay.near([0, 0, 1], [0.05, 0, 0.95]))
        self.assertFalse(photo_lay.near([0, 0, 1], [0, 0, 0.6]))
        self.assertFalse(photo_lay.near([0, 0, 1], [0.3, 0, 1]))


class DayTests(unittest.TestCase):
    """Which picture shows a day: numbers alone."""

    def row(self, view="a", sure=0.95, covers=1.0, sharp=0.5, scale=1.0, height=1200, core=True, fit=True, shown=None):
        return {"view": view, "fit": {"sure": sure, "scale": scale, "basis": "marks"} if fit else None, "shown": shown, "sure": sure, "covers": covers, "sharp": sharp, "height": height, "core": core}

    def before(self, one, two):
        self.assertGreater(photo_sites._worth({**self.row("a"), **one}, 0.8), photo_sites._worth({**self.row("z"), **two}, 0.8))

    def test_a_surer_fit_comes_first_then_how_much_and_how_finely(self):
        self.before(self.row(sure=0.9, covers=0.7, sharp=0.2), self.row(sure=0.7, covers=1.0, sharp=1.0))
        self.before(self.row(sure=0.7, covers=0.7, sharp=0.2), self.row(sure=0.5, covers=1.0, sharp=1.0))
        self.before(self.row(sure=0.5, covers=0.1), self.row(fit=False, sharp=1.0))
        self.before(self.row(sure=0.9, sharp=0.9), self.row(sure=0.99, sharp=0.4))
        self.before(self.row(covers=1.0), self.row(covers=0.6))
        self.before(self.row(), self.row(scale=4.0))

    def test_a_view_that_fills_the_window_comes_before_one_that_only_reaches_it(self):
        self.before(self.row(sure=0.7, shown=0.9), self.row(sure=0.95, shown=0.1))
        self.before(self.row(sure=0.9, covers=0.9, sharp=0.3), self.row(sure=0.9, covers=0.4, sharp=1.0))
        self.before(self.row(sure=0.7, covers=1.0, shown=0.45), self.row(sure=0.7, covers=0.5, shown=0.65))
        self.assertEqual(photo_sites._worth(self.row(shown=0.6), 0.8, 0.6), photo_sites._worth(self.row(shown=1.0), 0.8), "as much as any of its site does")

    def test_how_much_of_the_window_a_view_bears_out(self):
        at = {view: (1 + 0j, 0j) for view in ("anchor#image", "a#image", "b#image", "c#image", "d#image")}
        days = {"anchor#image": "1", "a#image": "1", "b#image": "2", "c#image": "2", "d#image": "3"}
        half = [complex(x, y) / 10 + 0.05 + 0.05j for x in range(5) for y in range(10)]
        def link(one, two, spots):
            return one, two, 1 + 0j, 0j, 0j, 0.2, len(spots), spots
        got = photo_lay.shown(at, [link("a#image", "b#image", half), link("b#image", "c#image", [0.9 + 0.5j]), link("anchor#image", "a#image", [0.9 + 0.1j]),
                                   link("d#image", "a#image", [1.4 + 0.5j])], days, "anchor#image", [0.0, 0.0, 1.0])
        self.assertEqual(got, {"anchor#image": 0.04, "a#image": 0.64, "b#image": 0.6, "c#image": 0.0, "d#image": 0.0})

    def test_sites_are_offered_where_it_is_a_question(self):
        def site(name, *views):
            return {"id": name, "kind": "photo", "subject": "car", "map": "car", "refused": set(), "place": {"region": None}, "related": None,
                    "views": [{"view": view, "core": n == 0} for n, view in enumerate(views)]}

        def offered(near, *sites):
            photo_sites._offers(sites, {}, {}, near)
            return [[row["site"] for row in one["offers"]] for one in sites]

        self.assertEqual(offered({"a": {"b": 0.1}}, site("one", "a"), site("two", "b")), [["two"], ["one"]])
        self.assertEqual(offered({"a": {"b": 0.4}}, site("one", "a"), site("two", "b")), [[], []], "too little alike")
        self.assertEqual(offered({"a": {"b": 0.1}}, site("one", "a", "c"), site("two", "b", "c")), [[], []], "a view in both says how they lie")
        many = offered({"a": {f"v{n}": 0.1 + n / 100 for n in range(5)}}, site("one", "a"), *(site(f"s{n}", f"v{n}") for n in range(5)))
        self.assertEqual(many[0], ["s0", "s1", "s2"])

    def test_stills_and_photos_are_judged_on_one_scale(self):
        views = {name: {"pixels": name, "group": "photo", "sharp": given} for name, given in (("photo", None), ("soft", None), ("still", 1.0))}
        photo_sites._sharpness(views, {name: {"marks": 9, "sharp": much} for name, much in (("photo", 0.9), ("soft", 0.5), ("still", 0.6))})
        self.assertEqual(views["still"]["sharp"], 1.0, "a clip's own measure says which of its frames is the sharpest")
        self.assertAlmostEqual(views["still"]["fine"], 0.25, places=3)
        self.assertEqual((views["photo"]["fine"], views["soft"]["fine"]), (1.0, 0.0))


class SiteTests(unittest.TestCase):
    MAP = MAP

    @classmethod
    def setUpClass(cls):
        cls.shop = tempfile.TemporaryDirectory()
        cls.worlds = [panel(Path(cls.shop.name) / f"panel-{n}.png", 40 + n) for n in range(3)]

    @classmethod
    def tearDownClass(cls):
        cls.shop.cleanup()

    def setUp(self):
        for cached in (TempCache(),):
            cached.__enter__()
            self.addCleanup(cached.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.ws = workspace.init(self.folder / "ws", "research-archive")
        (self.folder / "package.json").write_text(json.dumps(manifest(self.MAP)))
        packages.install(self.ws, self.folder / "package.json")
        self.taken = itertools.count(1)
        for kept in (photo_sites._RECENT, photo_sites._REGIONS, photo_sites._FOUND, photo_sites._GRAPHS):
            kept.clear()
        photo_sites._RUNS.clear()

    def photo(self, world, shot, when, modality=None, fences=(), subject="car", place=None, package="garage", **labels):
        n = next(self.taken)
        shot.middle += 0.31 * n  # no two shots are the same bytes
        path = shot.take(self.worlds[world], self.folder / f"shot-{n}.jpg")
        got = media.add(self.ws, [path], subject, package=package, modality=modality or photo_pairs.PHOTO, captured_at=when, fences=list(fences), text="skip")
        sid = got["captures"][0]["source_id"]
        if place:
            photo_regions.answer(self.ws, [sid], place, labels.get("side"), "yes")
        return sid

    def three(self, **more):
        """One place on three days, turned and at other distances, and another panel on two."""
        same = [self.photo(0, Shot(450, 450, 300), "2026-03-01T10:00:00", **more), self.photo(0, Shot(470, 440, 380, 25), "2026-03-09T10:00:00", **more),
                self.photo(0, Shot(440, 465, 250, -80), "2026-04-02T10:00:00", **more)]
        other = [self.photo(1, Shot(450, 450, 300), "2026-03-01T11:00:00", **more), self.photo(1, Shot(430, 450, 340, 12), "2026-03-20T11:00:00", **more)]
        return same, other

    def index(self):
        return photo_sites.index(workspace.open_workspace(self.ws.root))

    def held(self, found=None):
        return [sorted(row["source"] for row in site["views"]) for site in (found or self.index())["sites"]]


class GlassTests(SiteTests):
    """What lies on an instrument's glass is in every picture taken through it, whatever is in front of it."""
    MOVES = ((0j, 0.0), (0.03 + 0j, 0.0), (0j, 2.0))

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tones = [tones(60 + n, specks=90, rough=4) for n in range(4)]

    def seen(self, world, shot, when, moved=0j, turned=0.0, **more):
        n = next(self.taken)
        shot.middle += 0.31 * n
        path = through_glass(self.folder / f"seen-{n}.png", self.tones[world], shot, moved, turned, **more)
        return media.add(self.ws, [path], "car", package="garage", modality=photo_pairs.CLOSE, captured_at=when, text="skip")["captures"][0]["source_id"] + "#image"

    def lined(self, one, two):
        return photo_fits.fit(self.ws, one, two, {m["id"]: m for m in sources.list_sources(self.ws)})

    def test_a_scale_on_the_glass_lines_up_no_two_surfaces(self):
        first = self.seen(0, Shot(450, 450, 300), "2026-01-01T09:00:00")
        for n, (moved, turned) in enumerate(self.MOVES, 1):
            other = self.seen(n, Shot(450, 450, 300), f"2026-02-0{n}T09:00:00", moved, turned)
            with self.subTest(moved=moved, turned=turned):
                self.assertIsNone(self.lined(first, other))

    def test_a_surface_that_moved_under_the_scale_is_lined_up_by_its_own_move(self):
        shot = Shot(450, 450, 300)
        first = self.seen(0, shot, "2026-01-01T09:00:00")
        for n, ((moved, turned), later) in enumerate(zip(self.MOVES, (Shot(520, 420, 300, 8), Shot(400, 500, 320, 30), Shot(430, 400, 280, -100))), 1):
            other = self.seen(0, later, f"2026-02-0{n}T09:00:00", moved, turned)
            with self.subTest(moved=moved, turned=turned):
                fit, (a, b) = self.lined(first, other), shot.onto(later)
                self.assertIsNotNone(fit)
                self.assertLess(abs(complex(*fit["a"]) - a), 0.02)
                self.assertLess(abs(complex(*fit["b"]) - b), 0.02)

    def off(self, fit, shot, later):
        """How far the fit is off at the worst corner of the view."""
        a, b = shot.onto(later)
        return max(abs(complex(*photo_fits.carry(fit, (x, y))) - (a * complex(x, y) + b)) for x in (0.1, 0.9) for y in (0.1, 0.9))

    def test_unlike_signs_on_the_glass_line_up_no_two_surfaces(self):
        shot, moved = Shot(450, 450, 300), 0.022 + 0.01j
        for signs in (2, 6):
            first = self.seen(0, shot, "2026-01-01T09:00:00", bars=ruler(signs))
            for n in (1, 2, 3):
                with self.subTest(signs=signs, other=n):
                    self.assertIsNone(self.lined(first, self.seen(n, shot, f"2026-02-0{n}T09:00:00", moved, bars=ruler(signs))))
        with self.subTest("bits of the first lie in the other as the print does"):
            self.assertIsNone(self.lined(first, self.seen(1, shot, "2026-03-01T09:00:00", moved, bars=ruler(6), strays=self.tones[0])))

    def test_a_surface_and_a_print_that_both_moved_a_little(self):
        shot, print_moved = Shot(450, 450, 300), 0.02 + 0j
        sparse = tones(90, specks=14, rough=0.5)
        for name, later in (("held alike", Shot(438, 452, 300, 3)), ("not moved", Shot(450, 450, 300))):
            with self.subTest("busy", surface=name):
                plain = self.lined(self.seen(0, shot, "2026-01-01T09:00:00", bars=[]), self.seen(0, later, "2026-01-02T09:00:00", bars=[]))
                fit = self.lined(self.seen(0, shot, "2026-01-01T09:00:00", bars=ruler(6)), self.seen(0, later, "2026-01-02T09:00:00", print_moved, bars=ruler(6)))
                self.assertIsNotNone(plain)
                self.assertIsNotNone(fit)
                self.assertLess(self.off(fit, shot, later), self.off(plain, shot, later) + 0.003)
        later = Shot(438, 452, 300, 3)
        with mock.patch.object(type(self), "tones", [sparse]), self.subTest("a few spots alone"):
            fit = self.lined(self.seen(0, shot, "2026-01-01T09:00:00", bars=ruler(6)), self.seen(0, later, "2026-01-02T09:00:00", print_moved, bars=ruler(6)))
            self.assertTrue(fit is None or self.off(fit, shot, later) < 0.01, fit)

    def test_surfaces_of_fine_texture_under_a_lit_print(self):
        shots = (((450, 450, 400), 0j), ((456, 446, 400, 1.5), 0.02 - 0.01j), ((480, 430, 410, 35), 0.01 + 0.02j))
        views = {}
        with mock.patch.object(type(self), "tones", [woven(200 + n) for n in range(3)]):
            for world, (k, (shot, moved)) in itertools.product(range(3), enumerate(shots)):
                view = self.seen(world, Shot(*shot), f"2026-01-{1 + world * 3 + k:02d}T09:00:00", moved + 0.004 * world, 0.3 * world, bars=ruler(6), light=22)
                views[view] = world
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        store, of = photo_fits.Kept(self.ws), {photo_fits.pixels(view, metas): view for view in views}
        store.tell_glass(of)
        photo_fits.mark(self.ws, list(views), metas, whole=set(views))
        photo_fits.work_out(self.ws, itertools.combinations(of, 2))
        lined = {pair for pair, row in store.found().items() if photo_fits.claim(row)}
        self.assertEqual(lined, {tuple(sorted(pair)) for pair in itertools.combinations(of, 2) if len({views[of[key]] for key in pair}) == 1})

    def test_a_surface_that_agrees_with_two_moves_that_hardly_differ_is_lined_up(self):
        base, shot, later = ridged(7), Shot(450, 450, 560), Shot(453, 448, 556, 0.4)
        days = [[150 + 0.8 * (x - 150) + 0.6 * (y - 150) for x, y in zip(base, ridged(107 + k))] for k in (0, 1)]
        files = [(through_glass(self.folder / f"day-{k}.png", day, seen, moved, turned, bars=ruler(2)), self.folder / f"day-{k}.marks", False)
                 for k, (day, seen, moved, turned) in enumerate(zip(days, (shot, later), (0j, 0.004 - 0.003j), (0.0, 0.2)))]
        visual.marks(files)
        for one, two in ((0, 1), (1, 0)):
            row = visual.fits([marks for _, marks, _ in files], [(one, two)], mirror=False, glass=[True, True])[0]
            with self.subTest(first=one):
                self.assertIn("a", row)
                fit = photo_fits.claim(row)
                self.assertIsNotNone(fit)
                self.assertLess(self.off(fit, *((shot, later) if two else (later, shot))), 0.03)

    def marked(self, *views):
        """The file of marks of each of these (panel, print)."""
        files = [(through_glass(self.folder / f"marked-{n}.png", self.tones[world], Shot(450, 450, 300), bars=bars), self.folder / f"marked-{n}.marks", False)
                 for n, (world, bars) in enumerate(views)]
        visual.marks(files)
        return [marks for _, marks, _ in files]

    def test_a_few_marks_in_place_need_more_near_them_than_chance_gives(self):
        one, two = self.marked((0, []), (1, []))
        for some, stands in ((7, False), (20, True)):
            row = visual.fits([one, with_marks_of(self.folder / "mixed.marks", one, two, some)], [(0, 1)], mirror=False, glass=[True, True])[0]
            with self.subTest(marks=some):
                self.assertGreaterEqual(row["agree"], 5)
                self.assertLess(row["agree"], photo_fits.STILL)
                self.assertEqual(photo_fits.claim(row) is not None, stands, row)

    def test_marks_near_a_few_in_place_that_agree_on_another_move_do_not_bear_them_out(self):
        one, two = self.marked((0, []), (1, []))
        for moved in (0, 60):
            with self.subTest(moved=moved):
                row = visual.fits([one, with_marks_of(self.folder / "mixed.marks", one, two, 9, moved)], [(0, 1)], mirror=False, glass=[True, True])[0]
                self.assertLess(abs(complex(*row["a"]) - 1) + abs(complex(*row["b"])), 0.02, "they are fitted in place")
                self.assertLess(row["agree"], photo_fits.STILL)
                self.assertIsNone(photo_fits.claim(row), row)

    def test_what_lies_on_the_glass_is_not_counted_as_seen(self):
        plain = tones(90, specks=14, rough=0.5)
        with mock.patch.object(type(self), "tones", [plain, tones(91, specks=14, rough=0.5)]):
            files = self.marked((0, ruler(6)), (1, ruler(6)), (0, []), (1, []))
        near = {"a": [1.0, 0.0], "b": [0.0, 0.0], "centre": [0.5, 0.5], "side": 1.0}
        with_print, bare = (row["seen"] for row in visual.fits_near(files, [{"of": [0, 1], **near}, {"of": [2, 3], **near}], glass=[True] * 4))
        self.assertLess(with_print, 1.5 * bare + 10)

    def test_a_list_of_the_glass_that_is_too_short_is_refused(self):
        files = self.marked((0, []), (1, []))
        near = {"of": [0, 1], "a": [1.0, 0.0], "b": [0.0, 0.0], "centre": [0.5, 0.5], "side": 1.0}
        for name, ask in (("fits", lambda: visual.fits(files, [(0, 1)], glass=[True])), ("near", lambda: visual.fits_near(files, [near], glass=[True]))):
            with self.subTest(name), self.assertRaisesRegex(CollatorError, "arguments"):
                ask()

    def test_one_place_followed_for_ten_days_stays_one_site(self):
        draw = random.Random(8)
        for name, bars in (("with a print", ruler(6)), ("without one", [])):
            self.ws = workspace.init(self.folder / f"ten-{len(bars)}", "research-archive")
            packages.install(self.ws, self.folder / "package.json")
            views = [self.seen(0, Shot(450 + draw.uniform(-9, 9), 450 + draw.uniform(-9, 9), 300, draw.uniform(-3, 3)), f"2026-01-{n + 1:02d}T09:00:00",
                               complex(draw.uniform(-0.03, 0.03), draw.uniform(-0.03, 0.03)), draw.uniform(-1.5, 1.5), bars=bars) for n in range(10)]
            photo_sites.catch_up(self.ws)
            sites = self.index()["sites"]
            with self.subTest(name):
                self.assertEqual([{one["view"] for one in site["views"] if one.get("fit")} for site in sites], [set(views)])

    def test_a_place_seen_every_day_among_others_is_a_site_of_its_own(self):
        where = {}
        for day in range(1, 5):
            for world in (0, 1 + day % 3):
                shot = Shot(450 + 3 * day, 450 - 2 * day, 300, day)
                where[self.seen(world, shot, f"2026-01-0{day}T1{world}:00:00", complex(0.01 * day, 0.005), 0.4 * day, bars=ruler(6))] = world
        photo_sites.catch_up(self.ws)
        sites = [{where[one["view"]] for one in site["views"]} for site in self.index()["sites"]]
        self.assertTrue(all(len(one) == 1 for one in sites), sites)
        self.assertEqual([len([1 for one in site["views"] if one.get("fit")]) for site, one in zip(self.index()["sites"], sites) if one == {0}], [4])

    def test_views_taken_without_a_move_are_still_lined_up(self):
        views = [self.seen(0, Shot(450, 450, 300), f"2026-01-01T09:00:{n:02d}") for n in range(3)]
        for one, two in itertools.combinations(views, 2):
            fit = self.lined(one, two)
            self.assertIsNotNone(fit)
            self.assertLess(abs(complex(*fit["b"])), 0.02)

    def test_only_what_was_found_of_the_views_named_anew_is_dropped(self):
        store = photo_fits.Kept(self.ws)
        pairs = [("a", "b"), ("c", "d"), ("e", "f")]

        def fill():
            store.add_fits([(*pair, json.dumps(lies(0.1))) for pair in pairs])
            store.settle("abcdef")
            store.add_laid("site", "mark", {"of": []})

        fill()
        self.assertEqual(store.tell_glass({"a", "b"}, {"c", "d", "e", "f"}), 2)
        self.assertEqual((store.tried(), store.settled(), store.through_glass(), store.laid()), ({("c", "d"), ("e", "f")}, set("cdef"), {"a", "b"}, {}))
        fill()
        before = store.state()
        self.assertEqual(store.tell_glass({"a", "b"}, {"c", "d", "e", "f"}), 0)
        self.assertEqual((store.tried(), store.state()), (set(pairs), before))
        self.assertEqual(store.tell_glass({"c", "d"}, {"a", "b"}), 4, "what was taken for one kind and is the other")
        self.assertEqual((store.tried(), store.through_glass()), ({("e", "f")}, {"c", "d"}))
        with mock.patch.object(photo_fits, "GLASS", photo_fits.GLASS + 1):
            store.settle("cd")
            self.assertEqual(store.tell_glass({"c", "d"}), 2, "another way of telling the glass apart")

    def test_what_an_earlier_way_took_for_a_close_view_is_told_that_it_is_none(self):
        store = photo_fits.Kept(self.ws)
        store.tell_glass({"a", "b"})
        store.add_fits([("a", "b", None)])
        store.settle("ab")
        with mock.patch.object(photo_fits, "GLASS", photo_fits.GLASS + 1):
            self.assertEqual(store.tell_glass((), {"a", "b"}), 2)
            self.assertEqual((store.tried(), store.settled()), (set(), set()))
            self.assertEqual(store.tell_glass((), {"a", "b"}), 0)

    def test_a_picture_that_is_a_close_view_and_another_comes_to_rest(self):
        store = photo_fits.Kept(self.ws)
        store.tell_glass({"p"}, {"p"})
        store.settle("p")
        store.add_fits([("p", "q", None)])
        before = store.state()
        self.assertEqual(store.tell_glass({"p"}, {"p"}), 0)
        self.assertEqual((store.through_glass(), store.settled(), store.tried(), store.state()), ({"p"}, {"p"}, {("p", "q")}, before))
        views = {name: {"pixels": "p", "group": group} for name, group in (("one", "close"), ("two", "photo"))}
        with mock.patch.object(photo_sites, "_clips", return_value={}):
            self.assertEqual(photo_sites._unread(self.ws, views, {}, {}, store)[0], [])

    def test_an_ordinary_view_that_an_earlier_way_took_for_a_close_one_waits_to_be_read(self):
        store = photo_fits.Kept(self.ws)
        with mock.patch.object(photo_fits, "GLASS", photo_fits.GLASS - 1):
            store.tell_glass({"p"})
        store.settle("p")
        views = {"one": {"pixels": "p", "group": "photo"}}
        with mock.patch.object(photo_sites, "_clips", return_value={}):
            self.assertEqual(photo_sites._unread(self.ws, views, {}, {}, store)[0], ["one"])
            store.tell_glass((), {"p"})
            store.settle("p")
            self.assertEqual(photo_sites._unread(self.ws, views, {}, {}, store)[0], [])

    def test_a_fit_by_hand_says_that_a_view_is_no_close_one(self):
        shot = Shot(450, 450, 300)
        views = [self.photo(0, shot, f"2026-05-0{n}T10:00:00") + "#image" for n in (1, 2)]
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        keys = {photo_fits.pixels(view, metas) for view in views}
        store = photo_fits.Kept(self.ws)
        store.tell_glass(keys)
        store.add_fits([(*sorted(keys), None)])
        self.assertIsNotNone(self.lined(*views))
        self.assertEqual(store.through_glass(), set())

    def test_a_fit_by_hand_keeps_what_was_told_of_a_picture_that_is_a_close_view_too(self):
        shot = Shot(450, 450, 300)
        view, other = (self.photo(0, shot, f"2026-05-0{n}T10:00:00") for n in (1, 2))
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        metas["close"] = metas[view]
        states = media._state(self.ws)
        states["close"] = {**states[view], "capture": {**states[view]["capture"], "modality": photo_pairs.CLOSE}}
        store = photo_fits.Kept(self.ws)
        store.tell_glass({metas[view]["sha256"]})
        with mock.patch.object(media, "_state", side_effect=lambda ws, sid=None: {sid: states[sid]} if sid else states):
            photo_fits.fit(self.ws, view + "#image", other + "#image", metas)
        self.assertEqual(store.through_glass(), {metas[view]["sha256"]})

    def test_what_was_found_before_the_glass_was_looked_for_is_found_again_by_itself(self):
        views = [self.seen(n % 2, Shot(450, 450, 300), f"2026-0{1 + n}-01T09:00:00") for n in range(4)]
        plain = [self.photo(0, Shot(450, 450, 300), "2026-05-01T10:00:00"), self.photo(0, Shot(470, 440, 340, 25), "2026-05-09T10:00:00")]
        photo_sites.catch_up(self.ws)
        now, store = self.index(), photo_fits.Kept(self.ws)
        found = store.found()
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        of = {photo_fits.pixels(view, metas) for view in views}
        wrong = tuple(sorted(photo_fits.pixels(view, metas) for view in views[:2]))
        with photo_fits.closing(store._open()) as con, con:  # as an earlier version left it
            con.execute("drop table through_glass")
            con.execute("insert or replace into fits values (?, ?, ?)", (*wrong, json.dumps(lies(0.03))))
        self.assertEqual(self.index()["readings"], {"done": 2, "of": 7})
        real, asked = visual.fits, []

        def spy(files, pairs, **more):
            asked.extend(files)
            return real(files, pairs, **more)

        with mock.patch.object(visual, "marks", side_effect=AssertionError("read again")), mock.patch.object(visual, "fits", side_effect=spy):
            photo_sites.catch_up(self.ws)
            self.assertTrue(asked)
            self.assertLessEqual(set(asked), {store.marks_path(key) for key in of}, "the plain photos' are kept")
            again, found_again = self.index(), store.found()
            self.assertEqual(found_again, found)
            self.assertEqual((again["sites"], again["readings"]), (now["sites"], {"done": 6, "of": 6}))
            asked.clear()
            photo_sites.catch_up(self.ws)
            self.assertFalse(asked)
        self.assertEqual(len(plain), 2)


class FitTests(SiteTests):
    def fit(self, one, two, worlds=(0, 0), **more):
        a, b = self.photo(worlds[0], one, "2026-01-01T09:00:00", **more), self.photo(worlds[1], two, "2026-02-01T09:00:00", **more)
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        return photo_fits.fit(self.ws, a + "#image", b + "#image", metas), metas, (a + "#image", b + "#image")

    def test_a_turn_a_shift_and_a_change_of_distance_are_recovered(self):
        for turn, span, x, y in ((0, 300, 450, 450), (37, 300, 470, 430), (180, 260, 450, 450), (-95, 420, 480, 470), (8, 700, 450, 450)):
            one, two = Shot(450, 450, 300), Shot(x, y, span, turn)
            fit, metas, views = self.fit(one, two)
            with self.subTest(turn=turn, span=span):
                self.assertIsNotNone(fit)
                a, b = one.onto(two)
                for z in (0.2 + 0.2j, 0.8 + 0.3j, 0.5 + 0.9j):
                    self.assertLess(abs(complex(*photo_fits.carry(fit, (z.real, z.imag))) - (a * z + b)), 0.006)
                self.assertFalse(fit["mirror"])
                self.assertAlmostEqual(fit["scale"], 300 / span, delta=0.01)
                self.assertLess(fit["by_chance"], 1e-6)
                self.assertGreaterEqual(fit["points"], 6)
                self.assertGreater(fit["sure"], 0.6)
                other_way = photo_fits.fit(self.ws, views[1], views[0], metas)
                for key in ("a", "b"):
                    for p, q in zip(other_way[key], photo_fits.back(fit)[key]):
                        self.assertAlmostEqual(p, q, places=6)

    def test_different_panels_give_no_fit(self):
        self.assertIsNone(self.fit(Shot(450, 450, 300), Shot(450, 450, 300), (0, 1))[0])
        self.assertIsNone(self.fit(Shot(200, 200, 260), Shot(650, 650, 260))[0], "nor do two places on one")

    def test_a_scale_lying_in_both_pictures_is_not_the_place(self):
        """Marks along one line, as a printed scale leaves, lie over each other whatever is behind them."""
        row = {"agree": 40, "pairs": 60, "a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "log_chance": -60.0, "off_line": 1, "alike": 0.5, "parts": 0.5, "shared": 1.0}
        self.assertIsNone(photo_fits.claim(row))
        self.assertIsNotNone(photo_fits.claim({**row, "off_line": 12}))
        self.assertIsNone(photo_fits.claim({**row, "off_line": 12, "log_chance": -3.0}))
        self.assertIsNone(photo_fits.claim({**row, "off_line": 12, "alike": 0.0}))

    def test_a_picture_is_cut_and_turned_to_the_window(self):
        fit, metas, (one, two) = self.fit(Shot(450, 450, 300), Shot(460, 440, 420, 50))
        window = [0.35, 0.4, 0.25, 0.25]
        files = []
        for n, (view, how) in enumerate(((one, fit), (two, None))):
            data = photo_fits.picture(self.ws, view, metas[view.split("#")[0]], how, window, 200)
            files.append(self.folder / f"cut-{n}.jpg")
            files[-1].write_bytes(data)
            self.assertEqual((visual.info(files[-1], "image")["width"], visual.info(files[-1], "image")["height"]), (200, 200))
        marks = [self.folder / f"cut-{n}.marks" for n in (0, 1)]
        visual.marks([(f, m, False) for f, m in zip(files, marks)])
        found = visual.fits(marks, [(0, 1)])[0]
        self.assertAlmostEqual(found["a"][0], 1.0, delta=0.02)
        self.assertAlmostEqual(found["a"][1], 0.0, delta=0.02)
        self.assertLess(math.hypot(*found["b"]), 0.02)


class GroupTests(SiteTests):
    def test_views_of_one_place_make_one_site_and_others_do_not_join(self):
        same, other = self.three()
        alone = self.photo(2, Shot(300, 300, 280), "2026-05-01T10:00:00")
        before = under(self.ws.root)
        told = []
        made = photo_sites.catch_up(self.ws, progress=lambda done, of: told.append((done, of)))
        self.assertEqual((made["made"], made["of"], made["errors"]), (6, 6, []))
        self.assertEqual(told, sorted(told))
        self.assertEqual(before, under(self.ws.root), "nothing in the workspace's folder changes")
        found = self.index()
        self.assertEqual(self.held(found), [sorted(same), sorted(other)])
        self.assertEqual(found["loose"], [alone + "#image"])
        self.assertEqual(found["readings"], {"done": 6, "of": 6})
        self.assertEqual(found["counts"], {"views": 6, "in_sites": 5, "lined_up": 5, "sites": 2, "placed_sites": 0, "by_place": 0, "sites_by_place": 0})
        site = found["sites"][0]
        self.assertEqual(site["id"], photo_sites.site_id(same[0] + "#image"))
        self.assertEqual((site["anchor"], site["kind"], site["days"], site["first"], site["last"]), (same[0] + "#image", "photo", 3, "2026-03-01", "2026-04-02"))
        self.assertEqual(site["counts"], {"photo": 3, "close": 0, "still": 0, "lined_up": 3, "by_window": 0, "brought": 0, "by_place": 0})
        self.assertEqual([row["source"] for row in site["views"]], same)
        self.assertTrue(all(row["best_of_day"] and row["joined"] == "fit" for row in site["views"]))
        self.assertEqual((site["name"], site["place"]["region"]), ("Site 1", None))
        self.assertEqual(json.loads(json.dumps(found)), found, "it is sent as it is")
        self.assertEqual(found, self.index(), "the same readings give the same sites")
        with mock.patch.object(visual, "_job", side_effect=AssertionError("read again")):
            self.assertEqual(photo_sites.catch_up(self.ws)["made"], 0)

    def test_the_window_holds_what_the_close_views_share(self):
        self.three()
        photo_sites.catch_up(self.ws)
        site = self.index()["sites"][0]
        left, top, width, height = site["window"]["close"]
        self.assertTrue(0 <= left and 0 <= top and left + width <= 1.0001 and top + height <= 1.0001)
        self.assertTrue(0.4 < width < 0.95, width)
        self.assertGreaterEqual(site["window"]["wide"][2], width)
        self.assertTrue(all(row["covers"] > 0.85 for row in site["views"]), [row["covers"] for row in site["views"]])
        self.assertEqual(site["window"]["set_by"], "reading")

    def test_a_wide_view_belongs_to_the_places_it_shows(self):
        one = [self.photo(0, Shot(300, 300, 200), "2026-03-01T10:00:00"), self.photo(0, Shot(305, 295, 220, 10), "2026-03-02T10:00:00")]
        two = [self.photo(0, Shot(600, 600, 200), "2026-03-01T10:20:00"), self.photo(0, Shot(605, 590, 220, -10), "2026-03-02T10:20:00")]
        wide = self.photo(0, Shot(450, 450, 800, 5, 1400), "2026-03-03T10:00:00")
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.held(), [sorted([*one, wide]), sorted([*two, wide])])
        rows = [row for site in self.index()["sites"] for row in site["views"] if row["source"] == wide]
        self.assertEqual([row["core"] for row in rows], [False, False])

    def test_a_new_photo_joins_and_changes_no_other_site(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        before = self.index()
        new = self.photo(0, Shot(455, 455, 320, 140), "2026-01-15T10:00:00")  # taken before the rest, taken in after them
        self.assertEqual(self.index()["readings"], {"done": 5, "of": 6})
        self.assertEqual(photo_sites.catch_up(self.ws)["made"], 1)
        after = self.index()
        self.assertEqual([s["id"] for s in after["sites"]], [s["id"] for s in before["sites"]])
        self.assertEqual(self.held(after), [sorted([*same, new]), sorted(other)])
        self.assertEqual(after["sites"][1], before["sites"][1])

    def test_a_run_that_stopped_goes_on(self):
        self.three()
        with mock.patch.object(photo_fits, "work_out", side_effect=CollatorError("stopped")):
            self.assertEqual(photo_sites.catch_up(self.ws)["waiting"], "stopped")
        self.assertEqual(self.index()["readings"]["done"], 0)
        with mock.patch.object(visual, "marks", side_effect=AssertionError("marks are on file")):
            self.assertEqual(photo_sites.catch_up(self.ws)["made"], 5)
        self.assertEqual(len(self.index()["sites"]), 2)

    def test_microscope_images_are_lined_up_with_each_other_alone(self):
        photos = [self.photo(0, Shot(450, 450, 300), "2026-03-01T10:00:00"), self.photo(0, Shot(450, 450, 320, 9), "2026-03-08T10:00:00")]
        close = [self.photo(0, Shot(450, 450, 290, 3), f"2026-03-0{day}T10:01:00", modality=photo_pairs.CLOSE) for day in (1, 8)]
        photo_sites.catch_up(self.ws)
        found = self.index()
        self.assertEqual(self.held(found), [sorted(photos), sorted(close)])
        self.assertEqual([s["kind"] for s in found["sites"]], ["photo", "close"])
        self.assertEqual([s["goes_with"] for s in found["sites"]], [[found["sites"][1]["id"]], [found["sites"][0]["id"]]])

    def test_without_numpy_the_sites_are_the_same(self):
        self.three()
        photo_sites.catch_up(self.ws)
        found = self.index()
        shutil.rmtree(self.ws.cache_dir / "sites")
        with mock.patch.dict(sys.modules, {"numpy": None}):
            photo_sites.catch_up(self.ws)
            self.assertEqual(self.index(), found)

    def test_pictures_are_drawn_and_what_is_not_there_is_refused(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        site = self.index()["sites"][0]
        for level in ("close", "wide"):
            for sid in same:
                self.assertEqual(photo_sites.picture(self.ws, site["id"], sid + "#image", level, 240)[:2], b"\xff\xd8")
        for bad in ((site["id"], other[0] + "#image", "close"), ("site-000000000000", same[0] + "#image", "close"), (site["id"], same[0] + "#image", "near")):
            with self.assertRaises(CollatorError):
                photo_sites.picture(self.ws, *bad)

    def test_the_background_run_ends_and_says_so(self):
        self.three()
        photo_sites.in_background(self.ws, 5)
        photo_sites._RUNS[str(self.ws.root)]["thread"].join(120)
        self.assertEqual(photo_sites.progress(self.ws), {"running": False, "done": 5, "of": 5})
        self.assertEqual(len(self.index()["sites"]), 2)


class LayTests(SiteTests):
    def off(self, shots, site):
        """How far from the truth each view's fit puts the middle of the window, in sides of it."""
        left, top, _, side = site["window"]["close"]
        middle, anchor = complex(left + side / 2, top + side / 2), shots[site["anchor"]]
        return {row["view"]: abs(shots[row["view"]].lies(complex(*photo_fits.carry(photo_fits.back(row["fit"]), (middle.real, middle.imag)))) - anchor.lies(middle))
                / abs(anchor.step) / side for row in site["views"] if row["view"] != site["anchor"]}

    def shots(self):
        shots = {}
        for n, (x, y, span, turn) in enumerate(((450, 450, 320, 0), (470, 440, 380, 25), (440, 465, 270, -80), (455, 470, 340, 140), (430, 445, 300, 60))):
            shot = Shot(x, y, span, turn)
            shots[self.photo(0, shot, f"2026-03-{n + 1:02d}T10:00:00") + "#image"] = shot
        return shots

    def test_a_guess_that_is_off_is_put_right_near_the_window(self):
        one, two, other = Shot(450, 450, 300), Shot(470, 440, 380, 25), Shot(450, 450, 300)
        files = []
        for n, (world, shot) in enumerate(((0, one), (0, two), (1, other))):
            files.append(self.folder / f"near-{n}.marks")
            visual.marks([(shot.take(self.worlds[world], self.folder / f"near-{n}.jpg"), files[-1], False)])
        a, b = one.onto(two)
        wrong_a, wrong_b = a * 1.12 * cmath.exp(0.1j), b + 0.03 - 0.05j
        ask = {"a": [wrong_a.real, wrong_a.imag], "b": [wrong_b.real, wrong_b.imag], "centre": [0.45, 0.5], "side": 0.6}
        right, wrong = visual.fits_near(files, [{**ask, "of": [0, 1]}, {**ask, "of": [2, 1]}])
        self.assertLess(right["log_chance"], photo_lay.CHANCE)
        self.assertGreaterEqual(right["agree"], 8)
        for z in (0.3 + 0.3j, 0.5 + 0.5j, 0.6 + 0.4j):
            self.assertLess(abs(complex(*right["a"]) * z + complex(*right["b"]) - a * z - b), 0.006)
        self.assertTrue(not wrong or wrong["log_chance"] > photo_lay.CHANCE, wrong)

    def by_way_of_one(self, off):
        """Two sittings of one patch tied by nothing but a view beside it, which puts the second `off` where it lies."""
        first = [self.photo(0, Shot(400 + 8 * n, 450, 300, 9 * n), f"2026-03-0{n + 1}T10:00:00") for n in range(3)]
        beside = self.photo(0, Shot(565, 450, 300), "2026-03-04T10:00:00")
        second = [self.photo(0, Shot(404 + 7 * n, 455, 300, -8 * n), f"2026-03-0{n + 5}T10:00:00") for n in range(3)]
        photo_sites.catch_up(self.ws)
        (metas, _), store = photo_regions.visible(self.ws, media._state(self.ws)), photo_fits.Kept(self.ws)
        key = {metas[sid]["sha256"]: sid for sid in (*first, beside, *second)}
        with contextlib.closing(store._open()) as con, con:
            for one, two, data in con.execute("select first, second, found from fits").fetchall():
                a, b, row = key[one], key[two], json.loads(data)
                if len({a in first, b in first}) == 2 and beside not in (a, b):
                    con.execute("delete from fits where first = ? and second = ?", (one, two))
                elif row and beside in (a, b) and {a, b} & set(second):
                    row["b"][0] += off * (1 if b == beside else -1)
                    con.execute("update fits set found = ? where first = ? and second = ?", (json.dumps(row), one, two))
        return first, beside, second

    def test_a_view_its_own_fits_speak_against_stays_in_the_site_and_is_not_lined_up(self):
        shots = self.shots()
        photo_sites.catch_up(self.ws)
        view = [*shots][3]
        with photo_sites._WORKING:
            store = photo_fits.Kept(self.ws)
            anchor, (mark, held) = next((anchor, rows[0]) for anchor, rows in store.laid().items())
            self.assertEqual(held["out"], [])
            store.add_laid(anchor, mark, {**held, "out": [view]})
        site = self.index()["sites"][0]
        rows = {row["view"]: row for row in site["views"]}
        self.assertEqual({v for v, row in rows.items() if row["fit"] is None}, {view})
        photo_sites.fitted(self.ws, view, site["anchor"], pairs=[[[0.2, 0.2], [0.3, 0.2]], [[0.8, 0.8], [0.9, 0.8]]])
        self.assertIsNotNone(next(row for row in self.index()["sites"][0]["views"] if row["view"] == view)["fit"], "a person's word stands")

    def test_views_that_only_a_way_through_others_leads_to_are_tied_near_the_window(self):
        first, beside, second = self.by_way_of_one(0.0)
        with mock.patch.object(photo_sites, "_part", side_effect=CollatorError("The helper stopped.")):
            photo_sites.catch_up(self.ws)
        self.assertEqual(self.index()["readings"], {"done": 7, "of": 8}, "they are still to be looked at")
        photo_sites.catch_up(self.ws)
        after = self.index()
        self.assertEqual(after["readings"], {"done": 7, "of": 7})
        self.assertLessEqual({*first, *second}, {row["source"] for row in after["sites"][0]["views"] if row["fit"]})

    def test_views_that_nothing_bears_out_have_a_site_of_their_own_and_are_offered(self):
        first, beside, second = self.by_way_of_one(0.33)
        with mock.patch.object(photo_fits.Kept, "finish"), mock.patch.object(photo_sites, "_whole", side_effect=lambda views, graph, words, fits, sharp, _: {
                "first": (sites := photo_sites._gathered(views, graph, words, fits, sharp)), "base": sites[0], "parted": {}, "unsettled": []}):
            photo_sites.catch_up(self.ws)
            self.assertLessEqual({*first, *second}, {row["source"] for row in self.index()["sites"][0]["views"]}, "the way alone makes one of them")
        photo_sites._GRAPHS.clear()
        photo_sites.catch_up(self.ws)
        found = self.index()
        homes = {row["source"]: site for site in found["sites"] for row in site["views"] if row["core"] and row["fit"]}
        one, two = homes[first[0]], homes[second[0]]
        self.assertNotEqual(one["id"], two["id"])
        self.assertEqual([homes[sid]["id"] for sid in (*first, *second)], [one["id"]] * 3 + [two["id"]] * 3, "each is lined up in the site that is its own")
        self.assertIn(two["id"], [offer["site"] for offer in one["offers"]])
        self.assertIn(one["id"], [offer["site"] for offer in two["offers"]])
        self.assertEqual(found["readings"], {"done": 7, "of": 7})
        with mock.patch.object(visual, "_job", side_effect=AssertionError("read again")):
            photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [two["anchor"]], "same", one["anchor"])
        joined = self.index()["sites"][0]
        self.assertLessEqual({*first, *second}, {row["source"] for row in joined["views"]}, "a person's word makes them one")

    def test_views_that_a_way_puts_off_are_settled_and_none_joins_or_leaves(self):
        shots = self.shots()
        reach = photo_sites._reach

        def drifting(*args, **more):
            """Every view a little further off, as a way through curved views is."""
            out = reach(*args, **more)
            return {view: {**fit, "b": [fit["b"][0] + 0.05 * bool(fit["hops"]), fit["b"][1]]} for view, fit in out.items()}

        with mock.patch.object(photo_sites, "_reach", drifting):
            with mock.patch.object(photo_sites, "_lay", side_effect=CollatorError("The helper stopped.")):
                self.assertEqual(photo_sites.catch_up(self.ws)["errors"], [{"source_id": None, "reason": "The helper stopped."}])
            before = self.index()
            self.assertEqual(before["readings"], {"done": 5, "of": 6}, "the site waits to be settled")
            photo_sites.catch_up(self.ws)
            after = self.index()
        self.assertEqual(after["readings"], {"done": 5, "of": 5})
        self.assertEqual(self.held(before), self.held(after))
        self.assertEqual(before["sites"][0]["window"], after["sites"][0]["window"])
        self.assertGreater(min(self.off(shots, before["sites"][0]).values()), 0.04)
        self.assertLess(max(self.off(shots, after["sites"][0]).values()), 0.015)

    def test_what_was_settled_is_kept_until_the_site_changes(self):
        self.shots()
        photo_sites.catch_up(self.ws)
        with mock.patch.object(photo_lay, "lay", side_effect=AssertionError("settled again")):
            photo_sites.catch_up(self.ws)
        anchor = self.index()["sites"][0]["anchor"]
        said = photo_sites.window(self.ws, anchor, [0.1, 0.1, 0.35, 0.35])
        self.assertEqual(self.index()["readings"], {"done": 5, "of": 6})
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.index()["readings"], {"done": 5, "of": 5})
        again = said["undo"][0]
        photo_sites.window(self.ws, again["anchor"], again["box"], again["level"])
        with mock.patch.object(photo_lay, "lay", side_effect=AssertionError("settled again")):
            self.assertEqual(self.index()["readings"], {"done": 5, "of": 5})
            photo_sites.catch_up(self.ws)

    def test_a_persons_fit_is_not_settled_away(self):
        shots = self.shots()
        photo_sites.catch_up(self.ws)
        site = self.index()["sites"][0]
        view = next(v for v in shots if v != site["anchor"])
        photo_sites.fitted(self.ws, view, site["anchor"], pairs=[[[0.2, 0.2], [0.3, 0.2]], [[0.8, 0.8], [0.9, 0.8]]])
        photo_sites.catch_up(self.ws)
        row = next(row for row in self.index()["sites"][0]["views"] if row["view"] == view)
        self.assertEqual(row["fit"]["basis"], "person")
        self.assertAlmostEqual(row["fit"]["b"][0], 0.1, places=5)
        self.assertAlmostEqual(row["fit"]["scale"], 1.0, places=5)

    def test_readings_made_before_sites_were_settled_are_kept(self):
        self.shots()
        photo_sites.catch_up(self.ws)
        with photo_fits.closing(photo_fits.Kept(self.ws)._open()) as con, con:
            con.execute("drop table laid")
        self.assertEqual(self.index()["readings"], {"done": 5, "of": 6})
        with mock.patch.object(visual, "marks", side_effect=AssertionError("read again")), mock.patch.object(visual, "fits", side_effect=AssertionError("read again")):
            self.assertEqual(photo_sites.catch_up(self.ws)["errors"], [])
        self.assertEqual(self.index()["readings"], {"done": 5, "of": 5})


    def test_sites_worked_out_from_several_threads_are_the_same(self):
        self.shots()
        self.three()
        found, wrong, busy, most = [], [], [], []
        inner = photo_sites._index

        def alone(*args):
            busy.append(1)
            most.append(len(busy))
            try:
                return inner(*args)
            finally:
                busy.pop()

        def ask():
            try:
                for _ in range(4):
                    self.index()
                    for kept in (photo_sites._REGIONS, photo_sites._FOUND):
                        with photo_sites._WORKING:
                            kept.clear()
                found.append(True)
            except Exception as error:  # noqa: BLE001 - whatever a thread meets fails the test below
                wrong.append(error)

        with mock.patch.object(photo_sites, "_index", alone):
            threads = [threading.Thread(target=ask) for _ in range(5)]
            for thread in threads:
                thread.start()
            self.assertEqual(photo_sites.catch_up(self.ws)["errors"], [])
            for thread in threads:
                thread.join()
        self.assertEqual((wrong, len(found), max(most)), ([], 5, 1))
        left = self.index()
        for kept in (photo_sites._RECENT, photo_sites._REGIONS, photo_sites._FOUND, photo_sites._GRAPHS):
            kept.clear()
        self.assertEqual(self.index(), left)

    def test_a_copy_with_no_date_is_named_as_one(self):
        shots = self.shots()
        first = next(iter(shots))
        data, copy = (self.folder / "shot-1.jpg").read_bytes(), self.folder / "copy.jpg"
        copy.write_bytes(data[:2] + b"\xff\xfe\x00\x06copy" + data[2:])
        sid = media.add(self.ws, [copy], "car", package="garage", modality=photo_pairs.PHOTO, text="skip")["captures"][0]["source_id"]
        photo_sites.catch_up(self.ws)
        rows = {row["view"]: row for row in self.index()["sites"][0]["views"]}
        self.assertEqual({view: row["repeats"] for view, row in rows.items() if row["repeats"]}, {sid + "#image": first})
        self.assertFalse(rows[sid + "#image"]["best_of_day"])


class PartTests(SiteTests):
    MAP = PARTS

    def test_a_site_is_placed_in_the_nearest_region_its_views_share(self):
        shots = [Shot(450, 450, 300), Shot(460, 445, 330, 20), Shot(445, 455, 280, -15)]
        ids = [self.photo(0, shot, f"2026-03-0{n}T10:00:00", place=place, side="left") for n, (shot, place) in enumerate(zip(shots, ("handle", "hinge", "door")), 1)]
        photo_sites.catch_up(self.ws)
        place = self.index()["sites"][0]["place"]
        self.assertEqual(place, {"region": "door", "side": "left", "basis": "said", "name": "Left door"})
        self.assertEqual(self.index()["sites"][0]["name"], "Left door")
        photo_regions.answer(self.ws, [ids[1]], "hinge", "left", None)
        photo_regions.answer(self.ws, [ids[1]], "roof", None, "yes")
        photo_regions.answer(self.ws, [ids[2]], "door", "left", None)
        place = self.index()["sites"][0]["place"]
        self.assertEqual((place["region"], place["conflict"]), (None, ["Handle", "Roof"]))


class AnswerTests(SiteTests):
    def undo(self, call, steps):
        for step in steps:
            call(self.ws, **step)

    def test_a_person_takes_a_view_out_and_puts_it_back(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        before = self.index()
        said = photo_sites.answer(self.ws, [same[1] + "#image"], "apart", same[0] + "#image")
        photo_sites.catch_up(self.ws)
        found = self.index()
        self.assertEqual(self.held(found)[0], sorted([same[0], same[2]]))
        self.assertNotIn(same[1], sum(self.held(found), []))
        self.assertEqual(found["sites"][0]["id"], before["sites"][0]["id"])
        shutil.rmtree(self.ws.cache_dir / "sites")
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.index(), found, "the word outlasts the readings")
        self.undo(photo_sites.answer, said["undo"])
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.index(), before)

    def test_a_person_joins_two_sites_and_the_earlier_one_keeps_its_name(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        before = self.index()
        said = photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        found = self.index()
        self.assertEqual(self.held(found), [sorted(same + other)])
        self.assertEqual(found["sites"][0]["id"], before["sites"][0]["id"])
        rows = {row["source"]: row for row in found["sites"][0]["views"]}
        self.assertEqual((rows[other[0]]["joined"], rows[other[0]]["fit"]["basis"], rows[same[1]]["joined"]), ("person", "window", "fit"))
        again = photo_sites.answer(self.ws, [same[0] + "#image"], "same", other[0] + "#image")
        self.assertEqual((again["changed"], again["undo"]), (0, []), "said from the other end, it is the same word")
        parted = photo_sites.answer(self.ws, [same[0] + "#image"], "apart", other[0] + "#image")
        self.assertEqual(len(self.held()), 2)
        self.undo(photo_sites.answer, parted["undo"])
        self.assertEqual(self.index(), found)
        self.undo(photo_sites.answer, said["undo"])
        self.assertEqual(self.index(), before)

    def lands(self, row, x, y):
        """Where a point of a view's picture, in its sides, lies on the anchor of the site that holds it."""
        return complex(*photo_fits.carry(row["fit"], (x, y)))

    def rows(self):
        (site,) = self.index()["sites"]
        return site, {row["view"].split("#")[0]: row for row in site["views"]}

    def test_a_site_joined_by_a_person_is_laid_by_its_own_window(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        first, second = self.index()["sites"]
        photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        site, rows = self.rows()
        self.assertEqual((site["window"], site["days"]), (first["window"], 4))
        self.assertEqual({sid: rows[sid]["fit"] for sid in same}, {row["source"]: row["fit"] for row in first["views"]}, "its own stay as they were")
        for sid in other:
            self.assertEqual((rows[sid]["fit"]["basis"], rows[sid]["fit"]["sure"], rows[sid]["fit"]["points"], rows[sid]["joined"]), ("window", 0.0, 0, "person"))
            self.assertEqual(rows[sid]["covers"], next(row["covers"] for row in second["views"] if row["source"] == sid))
        self.assertEqual({key: site["counts"][key] for key in ("lined_up", "by_window")}, {"lined_up": 5, "by_window": 2})
        # The second's anchor carries the second's window: its middle and its side come to lie on the first's.
        (x, y, _, side), (left, top, _, wide) = second["window"]["close"], first["window"]["close"]
        self.assertLess(abs(self.lands(rows[other[0]], x + side / 2, y + side / 2) - complex(left + wide / 2, top + wide / 2)), 1e-4)
        self.assertAlmostEqual(rows[other[0]]["fit"]["scale"] * side, wide, places=4)
        self.assertAlmostEqual(rows[other[0]]["fit"]["turn"], 0.0, places=5)
        # And the second's views still lie over one another as they did.
        fit = next(row["fit"] for row in second["views"] if row["source"] == other[1])
        self.assertLess(abs(self.lands(rows[other[1]], 0.3, 0.6) - self.lands(rows[other[0]], *photo_fits.carry(fit, (0.3, 0.6)))), 1e-4)
        found = self.index()
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.index(), found)
        self.assertEqual(found["readings"]["done"], found["readings"]["of"], "nothing waits: each was settled before")
        self.assertTrue(photo_sites.picture(self.ws, site["id"], other[1] + "#image", "close", 200).startswith(b"\xff\xd8"))

    def test_a_persons_fit_of_one_view_moves_the_site_it_came_with(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        fit = next(row["fit"] for row in self.index()["sites"][1]["views"] if row["source"] == other[1])
        photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        _, before = self.rows()
        said = photo_sites.fitted(self.ws, other[1] + "#image", same[0] + "#image", pairs=[[[0.2, 0.2], [0.3, 0.2]], [[0.8, 0.8], [0.9, 0.8]]])
        site, rows = self.rows()
        self.assertEqual((rows[other[1]]["fit"]["basis"], site["counts"]["by_window"]), ("person", 0))
        self.assertLess(abs(self.lands(rows[other[1]], 0.5, 0.5) - (0.6 + 0.5j)), 1e-5)
        self.assertGreater(rows[other[0]]["fit"]["sure"], 0.5)
        self.assertLess(abs(self.lands(rows[other[0]], *photo_fits.carry(fit, (0.5, 0.5))) - (0.6 + 0.5j)), 0.02)
        self.undo(photo_sites.fitted, said["undo"])
        self.assertEqual(self.rows()[1], before)
        photo_sites.fitted(self.ws, other[0] + "#image", same[0] + "#image", quarter=1)
        _, rows = self.rows()
        for sid in other:
            self.assertAlmostEqual((rows[sid]["fit"]["turn"] - before[sid]["fit"]["turn"]) % 360, 90, delta=1.0)

    def test_a_fit_found_later_takes_over_from_the_window(self):
        spots = [Shot(260, 260, 300), Shot(270, 250, 330, 20), Shot(640, 640, 300), Shot(630, 650, 340, -15)]
        ids = [self.photo(0, shot, f"2026-03-0{n + 1}T10:00:00") for n, shot in enumerate(spots)]
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.held(), [sorted(ids[:2]), sorted(ids[2:])])
        photo_sites.answer(self.ws, [ids[2] + "#image"], "same", ids[0] + "#image")
        self.assertEqual(self.rows()[0]["counts"]["by_window"], 2)
        self.photo(0, Shot(450, 450, 760), "2026-03-09T10:00:00")
        photo_sites.catch_up(self.ws)
        site = next(site for site in self.index()["sites"] if site["anchor"] == ids[0] + "#image")
        rows = {row["source"]: row for row in site["views"]}
        self.assertEqual(site["counts"]["by_window"], 0)
        for n in (2, 3):
            a, b = spots[n].onto(spots[0])
            self.assertEqual((rows[ids[n]]["fit"]["basis"], rows[ids[n]]["joined"]), ("marks", "person"))
            self.assertLess(abs(self.lands(rows[ids[n]], 0.5, 0.5) - (a * (0.5 + 0.5j) + b)), 0.03)

    def test_taking_the_word_back_parts_the_sites_as_they_were(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        before = self.index()
        said = photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        joined = self.index()
        back = photo_sites.answer(self.ws, [other[0] + "#image"], "apart", same[0] + "#image")
        parted = self.index()
        for found in (before, parted):
            for site in found["sites"]:
                site.pop("offers")
        self.assertEqual(parted, before)
        self.undo(photo_sites.answer, back["undo"])
        self.assertEqual(self.index(), joined)
        self.undo(photo_sites.answer, said["undo"])
        self.assertEqual([{**site, "offers": None} for site in self.index()["sites"]], [{**site, "offers": None} for site in before["sites"]])

    def test_a_person_makes_a_site_of_views_nothing_lined_up(self):
        one, two = self.photo(0, Shot(200, 200, 260), "2026-03-01T10:00:00"), self.photo(1, Shot(200, 200, 260), "2026-03-05T10:00:00")
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.index()["sites"], [])
        photo_sites.answer(self.ws, [two + "#image"], "same", one + "#image")
        self.assertEqual(self.held(), [sorted([one, two])])
        self.assertEqual(self.index()["counts"]["lined_up"], 1)

    def test_the_anchor_itself_can_be_taken_out(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        before = self.index()
        said = photo_sites.answer(self.ws, [same[0] + "#image"], "apart", same[1] + "#image")
        found = self.index()
        self.assertCountEqual(self.held(found), [sorted(same[1:]), sorted(other)])
        self.assertIn(same[1] + "#image", [site["anchor"] for site in found["sites"]])
        self.undo(photo_sites.answer, said["undo"])
        self.assertEqual(self.index(), before)

    def test_a_joined_sites_old_id_still_draws_and_numbers_stay(self):
        same, other = self.three()
        third = [self.photo(2, Shot(450, 450, 300), "2026-03-01T12:00:00"), self.photo(2, Shot(450, 440, 320, 30), "2026-03-21T12:00:00")]
        photo_sites.catch_up(self.ws)
        ids = [site["id"] for site in self.index()["sites"]]
        photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        found = self.index()
        self.assertEqual([(s["id"], s["also"], s["name"]) for s in found["sites"]], [(ids[0], [ids[1]], "Site 1"), (ids[2], [], "Site 3")])
        self.assertEqual(sorted(row["source"] for row in found["sites"][1]["views"]), sorted(third))
        self.assertEqual(photo_sites.picture(self.ws, ids[1], same[0] + "#image", "close", 240), photo_sites.picture(self.ws, ids[0], same[0] + "#image", "close", 240))
        photo_regions.answer(self.ws, [same[0]], "roof", None, "yes")
        self.assertEqual([s["name"] for s in self.index()["sites"]], ["Roof", "Site 3"])

    def test_pictures_do_not_work_out_the_sites_again(self):
        same, _ = self.three()
        photo_sites.catch_up(self.ws)
        site = self.index()["sites"][0]["id"]
        with mock.patch.object(photo_sites, "index", side_effect=AssertionError("worked out again")):
            for sid in same:
                photo_sites.picture(self.ws, site, sid + "#image", "close", 240)
        photo_sites.answer(self.ws, [same[1] + "#image"], "apart", same[0] + "#image")
        with self.assertRaises(CollatorError):
            photo_sites.picture(self.ws, site, same[1] + "#image", "close", 240)

    def test_a_persons_fit_stands_and_is_taken_back(self):
        same, _ = self.three()
        photo_sites.catch_up(self.ws)
        before, view, anchor = self.index(), same[1] + "#image", same[0] + "#image"
        turn = lambda: next(row["fit"] for row in self.index()["sites"][0]["views"] if row["view"] == view)["turn"]  # noqa: E731
        was = turn()
        first = photo_sites.fitted(self.ws, view, anchor, quarter=1)
        self.assertAlmostEqual((turn() - was) % 360, 90, delta=0.1)
        pairs = [[[0.2, 0.2], [0.3, 0.2]], [[0.8, 0.2], [0.9, 0.2]]]
        second = photo_sites.fitted(self.ws, view, anchor, pairs=pairs)
        fit = next(row["fit"] for row in self.index()["sites"][0]["views"] if row["view"] == view)
        self.assertEqual((fit["basis"], fit["sure"]), ("person", 1.0))
        x, y = photo_fits.carry(fit, (0.5, 0.5))
        self.assertAlmostEqual(x, 0.6, places=5)
        self.assertAlmostEqual(y, 0.5, places=5)
        self.undo(photo_sites.fitted, second["undo"])
        self.assertAlmostEqual((turn() - was) % 360, 90, delta=0.1)
        self.undo(photo_sites.fitted, first["undo"])
        self.assertEqual(self.index(), before)

    def test_mirrored_points_give_a_mirrored_fit(self):
        true = photo_fits._shaped(complex(0.7, 0.2), complex(0.1, 0.3), True)
        fit = photo_sites._by_points([[p, photo_fits.carry(true, p)] for p in ((0.1, 0.1), (0.9, 0.2), (0.4, 0.8))])
        self.assertTrue(fit["mirror"])
        for key in ("a", "b"):
            for p, q in zip(fit[key], true[key]):
                self.assertAlmostEqual(p, q, places=6)

    def test_a_persons_window_stands(self):
        same, _ = self.three()
        photo_sites.catch_up(self.ws)
        before, anchor = self.index(), same[0] + "#image"
        said = photo_sites.window(self.ws, anchor, [0.4, 0.4, 0.2, 0.2])
        window = self.index()["sites"][0]["window"]
        self.assertEqual(window["set_by"], "person")
        for got, asked in zip(window["close"], [0.4, 0.4, 0.2, 0.2]):
            self.assertAlmostEqual(got, asked, places=4)
        wide = photo_sites.window(self.ws, anchor, [0.1, 0.1, 0.8, 0.8], "wide")
        self.assertEqual(self.index()["sites"][0]["window"]["wide"], [0.1, 0.1, 0.8, 0.8])
        self.undo(photo_sites.window, wide["undo"] + said["undo"])
        self.assertEqual(self.index(), before)

    def test_what_is_no_answer_is_refused_and_records_nothing(self):
        same, other = self.three()
        close = self.photo(2, Shot(), "2026-03-01T12:00:00", modality=photo_pairs.CLOSE)
        stranger = self.photo(2, Shot(300, 300), "2026-03-01T12:00:00", subject="van")
        a, b = same[0] + "#image", same[1] + "#image"
        log = self.ws.records_log.read_bytes()
        for call in (lambda: photo_sites.answer(self.ws, [b], "maybe", a), lambda: photo_sites.answer(self.ws, [a], "same", a), lambda: photo_sites.answer(self.ws, [], "same", a),
                     lambda: photo_sites.answer(self.ws, ["src-000000000000#image"], "same", a), lambda: photo_sites.answer(self.ws, [close + "#image"], "same", a),
                     lambda: photo_sites.answer(self.ws, [stranger + "#image"], "same", a), lambda: photo_sites.answer(self.ws, [same[1] + "#frame:100"], "same", a),
                     lambda: photo_sites.fitted(self.ws, b, a, pairs=[[[0, 0], [0, 0]]]), lambda: photo_sites.fitted(self.ws, b, a, pairs=[[[0, 0], [0, 0]], [[0, 0], [1, 1]]]),
                     lambda: photo_sites.fitted(self.ws, b, a, pairs=[[[0, 0], [0, 0]], [[1, 1], [float("nan"), 1]]]), lambda: photo_sites.fitted(self.ws, a, a, quarter=1),
                     lambda: photo_sites.window(self.ws, a, [0.5, 0.5, 0.6, 0.2]), lambda: photo_sites.window(self.ws, a, [0, 0, 0, 1]), lambda: photo_sites.window(self.ws, a, "all")):
            with self.subTest(line=call.__code__.co_firstlineno), self.assertRaises(CollatorError):
                call()
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            for call, does in ((lambda: photo_sites.answer(self.ws, [b], "same", a), "says which views show one place"),
                               (lambda: photo_sites.fitted(self.ws, b, a, quarter=1), "lines one view up with another"),
                               (lambda: photo_sites.window(self.ws, a, None), "sets the part of a site to show")):
                with self.assertRaisesRegex(CollatorError, does):
                    call()
        self.assertEqual(self.ws.records_log.read_bytes(), log)

    def test_views_read_with_different_maps_are_not_joined_and_a_word_that_does_is_passed_over(self):
        (self.folder / "yard.json").write_text(json.dumps(manifest({"title": "Yard", "regions": [{"id": "gate", "name": "Gate"}, {"id": "shed", "name": "Shed"}]}, name="yard")))
        packages.install(self.ws, self.folder / "yard.json")
        same, _ = self.three()
        there = self.photo(2, Shot(450, 450, 300), "2026-03-02T10:00:00", package="yard", place="gate")
        photo_sites.catch_up(self.ws)
        before, view, anchor = self.index(), there + "#image", same[0] + "#image"
        log = self.ws.records_log.read_bytes()
        for call in (lambda: photo_sites.answer(self.ws, [view], "same", anchor), lambda: photo_sites.answer(self.ws, [anchor], "same", view),
                     lambda: photo_sites.fitted(self.ws, view, anchor, quarter=1)):
            with self.assertRaisesRegex(CollatorError, "different maps"):
                call()
        self.assertEqual(self.ws.records_log.read_bytes(), log)
        fit = {**photo_sites._by_points([[[0, 0], [0, 0]], [[1, 1], [1, 1]]]), "pairs": [[[0, 0], [0, 0]], [[1, 1], [1, 1]]]}
        for one, other in ((view, anchor), (anchor, view)):
            for part, value in (("said", "same"), ("fit", fit)):
                with self.subTest(one=one, part=part):
                    photo_sites._record(self.ws, media._state(self.ws), [(one, part, other, value)], "said before", "A person")
                    self.assertEqual(self.index(), before)
                    photo_sites.catch_up(self.ws)
                    photo_sites.evaluate(self.ws)
                    if part == "said":
                        self.assertEqual(photo_sites.answer(self.ws, [view], None, anchor)["changed"], 1)
                    else:
                        photo_sites.fitted(self.ws, one, other)
                    self.assertFalse(any(photo_sites._said(item) for item in media._state(self.ws).values()))


class HistoryTests(unittest.TestCase):
    """Random histories of a person's words: the undo of each gives back exactly what was said before it, saying it again
    gives what it gave at first, and a refusal changes nothing."""
    PAGE = {"/api/sites/answer": page_sites.answer, "/api/sites/fit": page_sites.fit, "/api/sites/window": page_sites.window}

    def through_engine(self, ws, kind, args):
        return {"answer": photo_sites.answer, "fit": photo_sites.fitted, "window": photo_sites.window}[kind](ws, **{"said": None, **args} if kind == "answer" else args)

    def through_page(self, ws, kind, args):
        if "to" in args:  # an undo step names its own address
            return self.PAGE[args["to"]](ws, dict(args["body"]))
        return self.PAGE["/api/sites/" + kind](ws, dict(args))

    def said(self, ws):
        state = media._state(workspace.open_workspace(ws.root))
        known = {view: {"map": "", "subject": "", "group": ""} for item in state.values() for one, there in photo_sites._said(item).items()
                 for view in (one, *there.get("said", {}), *there.get("fit", {}))}
        words, fits, windows = photo_sites._spoken(state, known)
        return json.loads(json.dumps([sorted([list(k), v] for k, v in words.items()), sorted(([list(k), v] for k, v in fits.items()), key=str), sorted(windows.items())]))

    def draw_one(self, draw, views, odd, fits):
        pool = views + (odd if draw.random() < 0.08 else [])
        kind = draw.choice(["answer"] * 5 + ["fit"] * 3 + ["window"] * 2)
        if kind == "answer":
            return kind, {"views": draw.sample(pool, draw.randint(1, 3)), "said": draw.choice(["same", "same", "apart", None]), "anchor": draw.choice(pool)}
        if kind == "window":
            box = [round(draw.uniform(0, 0.5), 3) for _ in range(2)] + [round(draw.uniform(0.05, 0.5), 3) for _ in range(2)]
            return kind, {"anchor": draw.choice(pool), "box": None if draw.random() < 0.3 else box, "level": draw.choice(["close", "wide"])}
        if fits and draw.random() < 0.5:
            view, anchor = draw.choice(fits)
            return kind, {"view": view, "anchor": anchor, "quarter": draw.choice([1, 2, 3, -1])}
        view, anchor = draw.sample(pool, 2)
        point = lambda: [round(draw.uniform(0, 1.5), 3), round(draw.uniform(0, 1), 3)]  # noqa: E731
        return kind, {"view": view, "anchor": anchor, **({} if draw.random() < 0.2 else {"pairs": [[point(), point()] for _ in range(draw.randint(2, 4))]})}

    def histories(self, call, seeds, steps):
        turned = 0
        with TempCache(), tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for seed in range(seeds):
                draw, ws = random.Random(seed), workspace.init(root / f"ws{seed}", "basic")
                add = lambda path, subject, when=None: media.add(ws, [path], subject, captured_at=when, text="skip")["captures"][0]["source_id"]  # noqa: E731
                ids = [add(picture(root / f"p{seed}-{n}.png", (20 + n * 9 + seed, 40 + n, 60)), "S01", f"2026-01-0{n + 1}T09:00:00") for n in range(5)]
                other = add(picture(root / f"o{seed}.png", (200, 10, seed)), "S02", "2026-01-09T09:00:00")
                moving = add(film(root / f"c{seed}.mp4", picture(root / f"s{seed}.png", (90, 90, 10 + seed))), "S01")
                views = [sid + "#image" for sid in ids] + [f"{moving}#frame:0", f"{moving}#frame:400"]
                odd = [other + "#image", ids[0] + "#frame:100", moving + "#image", "nothing#image"]
                for step in range(steps):
                    before = self.said(ws)
                    kind, args = self.draw_one(draw, views, odd, [pair for pair, _ in before[1]])
                    with self.subTest(seed=seed, step=step, kind=kind, args=args):
                        try:
                            out = call(ws, kind, args)
                        except CollatorError:
                            self.assertEqual(self.said(ws), before, "a refusal changed what was said")
                            continue
                        turned += "quarter" in args
                        after = self.said(ws)
                        for entry in out["undo"]:
                            call(ws, kind, entry)
                        self.assertEqual(self.said(ws), before)
                        call(ws, kind, args)
                        self.assertEqual(self.said(ws), after)
        self.assertGreater(turned, seeds)

    def test_what_the_engine_keeps_is_put_back_exactly(self):
        self.histories(self.through_engine, 3, 40)

    def test_what_the_page_sends_is_put_back_exactly(self):
        self.histories(self.through_page, 3, 40)

    def test_a_turned_fit_follows_from_its_pairs_and_stays_mirrored(self):
        draw = random.Random(3)
        for mirror in (False, True) * 20:
            held = photo_fits._shaped(cmath.rect(draw.uniform(0.2, 4), draw.uniform(-3, 3)), complex(draw.uniform(-1, 1), draw.uniform(-1, 1)), mirror)
            pairs = photo_sites._pairs_of(held, draw.uniform(0.5, 1.8))
            fit = photo_sites._by_points(pairs)
            self.assertEqual(fit["mirror"], mirror)
            for key in ("a", "b"):
                self.assertLess(math.dist(fit[key], held[key]), 2e-5)
            self.assertEqual(photo_sites._by_points(json.loads(json.dumps(pairs))), fit)


class ClipTests(SiteTests):
    """The stills of a clip among photos, with the clip's own scan stood in for."""

    def setUp(self):
        super().setUp()
        self.same, _ = self.three()
        self.stills = {0: Shot(455, 445, 330, 10), 900: Shot(460, 450, 320, 12), 5000: Shot(450, 455, 420, -20)}
        self.files = {at: shot.take(self.worlds[0], self.folder / f"still-{at}.jpg") for at, shot in self.stills.items()}
        path = self.folder / "clip.mov"
        path.write_bytes(b"an invented clip")
        seen = {"kind": "video", "duration_ms": 6000, "width": 640, "height": 640, "native_metadata": {}}
        with mock.patch.object(visual, "info", return_value=seen):
            self.clip = media.add(self.ws, [path], "car", package="garage", modality=photo_pairs.PHOTO, captured_at="2026-05-01T10:00:00", text="skip")["captures"][0]["source_id"]
        rows = [{"track": 0, "from_ms": 0, "to_ms": 2000, "stills": [{"at_ms": 900, "sharp": 0.9, "steady": 0.9}, {"at_ms": 0, "sharp": 0.5, "steady": 0.9}]},
                {"track": 1, "from_ms": 4000, "to_ms": 6000, "stills": [{"at_ms": 5000, "sharp": 0.8, "steady": 0.8}]}]
        scan = {"duration_ms": 6000, "frames": 180, "tracks": rows}
        best = lambda rows: max(rows, key=lambda row: row["sharp"])  # noqa: E731
        for name, stand in (("on_file", lambda ws, metas: {sid: scan for sid in metas}), ("catch_up", lambda ws, metas, progress=None, workers=None: {"made": 0, "errors": [], "on_file": 1}),
                            ("choose", best), ("image", lambda ws, sid, meta, at, originals=None: self.files[at])):
            patch = mock.patch.object(clip_stills, name, stand)
            patch.start()
            self.addCleanup(patch.stop)
        many = mock.patch.object(clip_stills, "images", lambda ws, sid, meta, moments, originals=None: {at: self.files[at] for at in moments}, create=True)
        many.start()
        self.addCleanup(many.stop)
        photo_sites.catch_up(self.ws)

    def shown(self):
        site = next(s for s in self.index()["sites"] if any(row["source"] == self.same[0] for row in s["views"]))
        return site, sorted(row["at_ms"] for row in site["views"] if row["kind"] == "still")

    def test_the_best_still_of_each_track_joins_the_photos_of_its_place(self):
        site, stills = self.shown()
        self.assertEqual((stills, site["counts"]["still"]), ([900, 5000], 2))
        self.assertEqual(self.index(), self.index())
        self.assertTrue(all(row["fit"] for row in site["views"] if row["kind"] == "still"))
        self.assertTrue(all(s["anchor"] in {row["view"] for row in s["views"]} for s in self.index()["sites"]))
        self.assertTrue(photo_sites.picture(self.ws, site["id"], f"{self.clip}#frame:900", "close", 240).startswith(b"\xff\xd8"))

    def test_one_clip_alone_makes_no_site(self):
        for sid in self.same:
            media.unregister(self.ws, [sid], "car", why="not needed")
        self.assertFalse([s for s in self.index()["sites"] if any(row["kind"] == "still" for row in s["views"])])

    def test_the_still_a_person_chooses_is_the_one_shown(self):
        said = photo_sites.answer(self.ws, [f"{self.clip}#frame:0"], "same", self.same[0] + "#image")
        self.assertEqual(self.shown()[1], [0, 5000])
        for body in said["undo"]:
            photo_sites.answer(self.ws, **body)
        self.assertEqual(self.shown()[1], [900, 5000])

    def test_a_still_a_person_chose_for_its_day_stays_the_one_its_track_shows(self):
        said = photo_lapse.answer(self.ws, self.shown()[0], "2026-05-01", f"{self.clip}#frame:900")
        with mock.patch.object(clip_stills, "choose", lambda rows: min(rows, key=lambda row: row["sharp"])):
            self.assertEqual(self.shown()[1], [900, 5000])
            photo_lapse.put_back(self.ws, said["undo"])
            self.assertEqual(self.shown()[1], [0, 5000])

    def test_a_still_a_person_chose_for_its_day_outlives_another_scan_of_the_clip(self):
        photo_lapse.answer(self.ws, self.shown()[0], "2026-05-01", f"{self.clip}#frame:900")
        rows = [{"track": 0, "from_ms": 0, "to_ms": 2000, "stills": [{"at_ms": 0, "sharp": 0.5, "steady": 0.9}]},
                {"track": 1, "from_ms": 4000, "to_ms": 6000, "stills": [{"at_ms": 5000, "sharp": 0.8, "steady": 0.8}]}]
        with mock.patch.object(clip_stills, "on_file", lambda ws, metas: {sid: {"duration_ms": 6000, "frames": 180, "tracks": rows} for sid in metas}):
            for kept in (photo_sites._RECENT, photo_sites._FOUND, photo_sites._GRAPHS):
                kept.clear()
            photo_sites.catch_up(self.ws)
            site, stills = self.shown()
            self.assertIn(900, stills)
            self.assertEqual(site["said_days"], {"2026-05-01": f"{self.clip}#frame:900"})

    def test_a_day_goes_along_when_another_moment_takes_the_place_of_its_still(self):
        site, body = self.shown()[0], {"said": "same", "anchor": self.same[0] + "#image"}
        photo_lapse.answer(self.ws, site, "2026-05-01", f"{self.clip}#frame:900")
        said = page_sites.answer(self.ws, {**body, "site": site["id"], "views": [f"{self.clip}#frame:0"], "was": f"{self.clip}#frame:900"})
        now, stills = self.shown()
        self.assertEqual((stills, now["said_days"], said["site"]), ([0, 5000], {"2026-05-01": f"{self.clip}#frame:0"}, site["id"]))
        self.assertEqual([step["to"] for step in said["undo"]], ["/api/sites/lapse", "/api/sites/answer"])
        for step in said["undo"]:
            {"/api/sites/lapse": page_lapse.answer, "/api/sites/answer": page_sites.answer}[step["to"]](self.ws, {**step["body"], "site": site["id"]})
        now, stills = self.shown()
        self.assertEqual((stills, now["said_days"]), ([900, 5000], {"2026-05-01": f"{self.clip}#frame:900"}))
        # The other still of the clip shows the day no more than it did, so nothing is said of the day for it.
        said = page_sites.answer(self.ws, {**body, "site": site["id"], "views": [f"{self.clip}#frame:5000"], "was": f"{self.clip}#frame:5000"})
        self.assertEqual(([step["to"] for step in said["undo"]], self.shown()[0]["said_days"]), (["/api/sites/answer"], {"2026-05-01": f"{self.clip}#frame:900"}))

    def test_a_moment_has_one_name_however_it_is_written(self):
        view, anchor = f"{self.clip}#frame:0000", self.same[0] + "#image"
        said = photo_sites.answer(self.ws, [view], "same", anchor)
        self.assertEqual(self.shown()[1], [0, 5000])
        self.assertEqual(photo_sites.answer(self.ws, [view, f"{self.clip}#frame:0"], "same", anchor)["changed"], 0)
        fit = photo_sites.fitted(self.ws, view, anchor, pairs=[[[0, 0], [0, 0]], [[1, 1], [1, 1]]])
        self.assertEqual(next(row["fit"]["basis"] for row in self.shown()[0]["views"] if row["at_ms"] == 0), "person")
        box = photo_sites.window(self.ws, view, [0.2, 0.2, 0.5, 0.5])
        self.assertEqual({key for item in media._state(self.ws).values() for key in photo_sites._said(item)}, {f"{self.clip}#frame:0"})
        for call, step in ((photo_sites.window, box), (photo_sites.fitted, fit), (photo_sites.answer, said)):
            for body in step["undo"]:
                call(self.ws, **body)
        self.assertEqual(self.shown()[1], [900, 5000])

    def speak(self, text, start=0, end=6000):
        entry = media._entry(self.ws, self.clip, "speech", {"locale": "en-US", "segments": [{"start_ms": start, "end_ms": end, "text": text}]}, "invented words", "A person")
        records._append_batch(self.ws, [entry])

    def test_where_a_person_says_a_clip_was_taken_stands_before_what_is_heard_in_it(self):
        self.speak("Now the roof.")
        self.assertEqual([self.shown()[0]["place"][key] for key in ("region", "basis")], ["roof", "heard"])
        opened = {"jpeg": base64.b64encode(b"an invented picture").decode(), "time_ms": 0, "width": 640, "height": 640}
        with mock.patch.object(visual, "view", return_value=opened):
            photo_regions.answer(self.ws, [self.clip], "hood", None, "yes")
        self.assertEqual([self.shown()[0]["place"][key] for key in ("region", "basis")], ["hood", "said"])

    def test_of_several_places_a_person_says_a_clip_shows_what_is_heard_picks_one(self):
        charted = {"hood": None, "door": "left"}
        cards = {"c": {"places": [{"region": region, "side": side, "basis": "said"} for region, side in charted.items()]}}
        chart = region_maps.Map(PARTS, {"view": VIEWS, "side": SIDES})
        site = {"views": [{"view": "c#frame:1", "source": "c", "kind": "still", "core": True}]}
        for heard, region in (("hood", "hood"), ("handle", "handle"), ("front", "front"), ("roof", None)):
            with self.subTest(heard=heard):
                place = photo_sites._place(site, cards, chart, {"c#frame:1": [{"region": heard, "side": None, "basis": "heard"}]})
                self.assertEqual(place["region"], region)
        place = photo_sites._place(site, cards, chart, {"c#frame:1": [{"region": "door", "side": "right", "basis": "heard"}]})
        self.assertIsNone(place["region"])

    def test_what_is_heard_takes_the_side_a_person_said(self):
        chart = region_maps.Map(PARTS, {"view": VIEWS, "side": SIDES})

        def place(said, *heard):
            """Where a site is whose stills are each of another clip, the first of them placed by a person."""
            cards = {f"c{n}": {"places": [{"region": r, "side": side, "basis": "said"} for r, side in said] if not n else []} for n in range(len(heard))}
            views = [{"view": f"c{n}#frame:1", "source": f"c{n}", "kind": "still", "core": True} for n in range(len(heard))]
            named = {view["view"]: [{"region": r, "side": side, "basis": "heard"} for r, side in some] for view, some in zip(views, heard)}
            got = photo_sites._place({"views": views}, cards, chart, named)
            return got["region"], got["side"]

        two = [("hood", None), ("door", "left")]
        self.assertEqual(place(two, [("handle", None)]), ("handle", "left"))
        self.assertEqual(place(two, [("handle", None)], [("handle", "right")]), ("handle", None))
        self.assertEqual(place(two, [("handle", None)], [("handle", "left")]), ("handle", "left"))
        self.assertEqual(place(two, [("car", None)], [("handle", "right")]), ("handle", "right"), "what has no sides takes none")
        self.assertEqual(place([("door", "right"), ("handle", "left")], [("door", None)]), ("door", None))
        self.assertEqual(place([("hood", None), ("door", None)], [("handle", "right")]), ("handle", "right"))

    def test_the_side_a_person_said_reaches_the_site(self):
        self.speak("The handle.")
        opened = {"jpeg": base64.b64encode(b"an invented picture").decode(), "time_ms": 0, "width": 640, "height": 640}
        with mock.patch.object(visual, "view", return_value=opened):
            photo_regions.answer(self.ws, [self.clip], "hood", None, "yes")
            photo_regions.answer(self.ws, [self.clip], "door", "left", "yes")
        self.assertEqual([self.shown()[0]["place"][key] for key in ("region", "side", "basis")], ["handle", "left", "heard"])

    def test_the_one_place_a_person_said_stands_whatever_else_is_known(self):
        cards = {"c": {"places": [{"region": "hood", "side": None, "basis": "said"}, {"region": "roof", "side": None, "basis": "label"}]}}
        site = {"views": [{"view": "c#frame:1", "source": "c", "kind": "still", "core": True}]}
        chart = region_maps.Map(PARTS, {"view": VIEWS, "side": SIDES})
        for heard in ([], ["roof"], ["hood"]):
            with self.subTest(heard=heard):
                place = photo_sites._place(site, cards, chart, {"c#frame:1": [{"region": r, "side": None, "basis": "heard"} for r in heard]})
                self.assertEqual((place["region"], place["basis"]), ("hood", "said"))

    def test_what_is_heard_places_nothing_where_a_person_said_the_clip_is_not(self):
        self.speak("The left handle, and the left handle again.")
        self.assertEqual([self.shown()[0]["place"][key] for key in ("region", "side")], ["handle", "left"])
        photo_regions.answer(self.ws, [self.clip], "door", "right", "no")
        self.assertEqual(self.shown()[0]["place"]["region"], "handle")
        photo_regions.answer(self.ws, [self.clip], "door", "left", "no")
        self.assertIsNone(self.shown()[0]["place"]["region"])


class NearTests(SiteTests):
    def test_a_look_alike_of_the_same_minute_joins_and_says_it_is_not_lined_up(self):
        one, two = self.photo(0, Shot(450, 450, 300), "2026-03-01T10:00:00"), self.photo(0, Shot(470, 440, 330, 25), "2026-03-01T10:00:09")
        three = self.photo(1, Shot(450, 450, 300), "2026-03-01T10:00:20")
        photo_sites.catch_up(self.ws)
        views = {sid: sid + "#image" for sid in (one, two, three)}
        with mock.patch.object(photo_sites, "_near", return_value={views[three]: {views[two]: 0.3}, views[two]: {views[three]: 0.3}}):
            row = next(r for r in self.index()["sites"][0]["views"] if r["source"] == three)
        self.assertEqual((row["joined"], row["fit"]), ("sitting", None))
        with mock.patch.object(photo_sites, "_near", return_value={views[three]: {views[two]: 0.9}, views[two]: {views[three]: 0.9}}):
            self.assertEqual(self.held(), [sorted((one, two))])

    def test_the_measure_counts_what_labels_and_a_person_say(self):
        same, other = self.three()
        photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [same[1] + "#image"], "same", same[0] + "#image")
        photo_sites.answer(self.ws, [other[0] + "#image"], "same", same[0] + "#image")
        got = photo_sites.evaluate(self.ws)
        self.assertEqual((got["said"]["same"], got["said"]["same_held"], got["said"]["apart"]), (2, 1, 0))
        self.assertEqual(got["counts"]["sites"], 2)

    def test_what_a_person_said_is_one_media_entry_and_nothing_else_is_recorded(self):
        same, _ = self.three()
        photo_sites.catch_up(self.ws)
        photo_sites.answer(self.ws, [same[1] + "#image"], "apart", same[0] + "#image")
        entries = [json.loads(line) for line in self.ws.records_log.read_text().splitlines()]
        self.assertEqual({(e["op"], e["action"]) for e in entries if e["op"] == "media" and e["action"] not in ("capture", "frame", "observation")}, {("media", "site")})


class FenceTests(SiteTests):
    def test_what_is_closed_to_reading_here_is_not_read(self):
        shut = next(name for name, spec in self.ws.profile.fences.items() if "local" in spec["keeps_out"])
        same, _ = self.three()
        closed = self.photo(0, Shot(455, 450, 310, 5), "2026-03-15T10:00:00", fences=[shut])
        opened = []
        real = media._Originals.get
        with mock.patch.object(media._Originals, "get", lambda self_, sid, meta=None: opened.append(sid) or real(self_, sid, meta)):
            photo_sites.catch_up(self.ws)
        self.assertNotIn(closed, opened)
        found = self.index()
        self.assertEqual(self.held(found)[0], sorted(same))
        self.assertNotIn(closed, json.dumps(found))
        self.assertFalse(photo_fits.Kept(self.ws).marks_path(sources.load_meta(self.ws, closed)["sha256"]).exists())

    def test_an_assistant_is_shown_nothing_a_fence_keeps_from_it(self):
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        same, _ = self.three()
        closed = self.photo(0, Shot(455, 450, 310, 5), "2026-03-15T10:00:00", fences=["health"])
        photo_sites.catch_up(self.ws)
        self.assertEqual(self.held()[0], sorted([*same, closed]))
        photo_sites.answer(self.ws, [closed + "#image"], "same", same[0] + "#image")
        site = self.index()["sites"][0]["id"]
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            found = self.index()
            self.assertNotIn(closed, json.dumps(found))
            self.assertEqual(self.held(found)[0], sorted(same))
            with self.assertRaises(CollatorError):
                photo_sites.picture(self.ws, site, closed + "#image", "close", 200)
            self.assertNotIn(closed, json.dumps(photo_sites.evaluate(self.ws)))


if __name__ == "__main__":
    unittest.main()
