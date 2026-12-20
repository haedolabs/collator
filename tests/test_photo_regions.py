"""Regions over time, on invented photos of an invented vehicle: a package's map, what places a photo, a person's answers,
look-alikes as leads, and the groups of photos nobody placed."""
import contextlib
import copy
import io
import json
import os
import random
import shutil
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest import mock

from collator import CollatorError, cli, media, packages, photo_looks, photo_pairs, photo_regions, records, region_maps, sources, workspace
from _helpers import TempCache
from test_media import Model, clip, picture

SIDES = {"description": "The vehicle's left or right.", "values": ["left", "right"]}
VIEWS = {"description": "What the photo shows.", "values": ["vehicle", "part"]}
MAP = {"title": "Vehicle", "sides": {"values": ["left", "right"], "attribute": "side"},
       "regions": [{"id": "front", "name": "Front"}, {"id": "hood", "name": "Hood", "within": "front", "words": ["bonnet"]},
                   {"id": "door", "name": "Door", "sided": True, "words": ["door panel"]},
                   {"id": "handle", "name": "Handle", "within": "door", "sided": True},
                   {"id": "roof", "name": "Roof"}, {"id": "wheel", "name": "Wheel", "sided": True, "words": ["tire", "rim"]},
                   {"id": "back", "name": "Back", "words": ["rear"]}],
       "apart": [{"id": "part", "name": "Removed parts", "attribute": "view", "values": ["part"], "words": ["removed part"]}],
       "figure": [{"name": "From above", "width": 200, "height": 400, "shapes": [
           {"region": "hood", "d": "M 60 20 H 140 V 100 H 60 Z"}, {"region": "roof", "d": "M 60 140 H 140 V 280 H 60 Z"},
           {"region": "door", "side": "left", "d": "M 140 150 H 160 V 260 H 140 Z"},
           {"region": "door", "side": "right", "d": "M 40 150 H 60 V 260 H 40 Z"}]}]}


def manifest(chart=MAP, version="1.0.0", name="garage", **more):
    visual = {"instructions": "Describe.", "attributes": {"view": VIEWS, "side": SIDES}, **more}
    if chart is not None:
        visual["map"] = chart
    return {"schema_version": 2, "id": name, "version": version, "capabilities": {"visual": visual}}


def view(region, label=None, **attributes):
    row = {"level": "region", "region": region, "label": label, "box": None}
    return {**row, "attributes": attributes} if attributes else row


def spot(region, label="scratch", **attributes):
    row = {"level": "detail", "region": region, "label": label, "box": [.25, .25, .5, .5]}
    return {**row, "attributes": attributes} if attributes else row


class MapTests(unittest.TestCase):
    def chart(self, **changes):
        return region_maps.Map({**MAP, **changes}, {"view": VIEWS, "side": SIDES})

    def where(self, text, **attributes):
        found = self.chart().locate(text, attributes)
        return found["regions"], found["apart"]

    def test_words_name_a_region_and_its_side(self):
        self.assertEqual(self.where("Left door"), ([("door", "left")], None))
        self.assertEqual(self.where("door", side="Right"), ([("door", "right")], None))
        self.assertEqual(self.where("the DOOR-panel, right"), ([("door", "right")], None))
        self.assertEqual(self.where("doors, left and right"), ([("door", None)], None))
        self.assertEqual(self.where("left roof"), ([("roof", None)], None))
        self.assertEqual(self.where("bonnet"), ([("hood", None)], None))
        self.assertEqual(self.where("tires"), ([("wheel", None)], None))
        for nowhere in ("unknown", "", "paint", "indoors", "roofing"):
            self.assertEqual(self.where(nowhere), ([], None), nowhere)

    def test_the_closest_name_stands_and_a_name_before_of_describes_what_follows(self):
        self.assertEqual(self.where("left door, handle"), ([("handle", "left")], None))
        self.assertEqual(self.where("front and roof"), ([("front", None), ("roof", None)], None))
        self.assertEqual(self.where("back of the left door"), ([("door", "left")], None))
        self.assertEqual(self.where("rear of roof"), ([("roof", None)], None))
        self.assertEqual(self.where("handle of the left door"), ([("handle", "left")], None), "a part of what follows is still the part")
        self.assertEqual(self.where("back"), ([("back", None)], None))
        self.assertEqual(self.where("back, seen from the roof"), ([("back", None), ("roof", None)], None))

    def test_a_kind_set_apart_is_told_by_its_attribute_or_its_words(self):
        self.assertEqual(self.where("removed part"), ([], "part"))
        self.assertEqual(self.where("bench", view="part"), ([], "part"))
        self.assertEqual(self.where("left door", view="Part"), ([("door", "left")], "part"))
        self.assertEqual(self.where("left door", view="vehicle"), ([("door", "left")], None))
        chart = self.chart()
        self.assertTrue(chart.locate("door", {"view": "vehicle"})["sorted"])
        self.assertFalse(chart.locate("door", {})["sorted"])

    def test_a_map_says_what_is_within_what_and_shows_no_words(self):
        chart = self.chart()
        self.assertEqual((chart.under("door"), chart.above("handle"), chart.above("roof")), ({"door", "handle"}, ["door"], []))
        self.assertEqual((chart.name("door", "left"), chart.name("roof")), ("Left door", "Roof"))
        shown = chart.shown()
        self.assertEqual((shown["title"], shown["sides"], shown["apart"]), ("Vehicle", ["left", "right"], [{"id": "part", "name": "Removed parts"}]))
        self.assertEqual(shown["regions"][1], {"id": "hood", "name": "Hood", "within": "front", "sided": False})
        self.assertNotIn("bonnet", json.dumps(shown))

    def test_a_malformed_map_is_refused(self):
        region = {"id": "roof", "name": "Roof"}
        for bad in (
                {"regions": []}, {"regions": "roof"}, {"regions": [region, region]}, {"regions": [{"id": "Roof", "name": "Roof"}]},
                {"regions": [{"id": "roof"}]}, {"regions": [{**region, "within": "car"}]}, {"regions": [{**region, "within": "roof"}]},
                {"regions": [{"id": "a", "name": "A", "within": "b"}, {"id": "b", "name": "B", "within": "a"}]},
                {"regions": [region, {"id": "top", "name": "roof"}]}, {"regions": [region, {"id": "top", "name": "Top", "words": ["Roof"]}]},
                {"regions": [{**region, "words": "roof"}]}, {"regions": [{**region, "words": ["  "]}]}, {"regions": [{**region, "color": "red"}]},
                {"regions": [{**region, "sided": True}], "sides": None}, {"regions": [{**region, "sided": "yes"}]},
                {"regions": [{"id": "left", "name": "Left"}]}, {"sides": {"values": ["left"]}}, {"sides": {"values": ["left", "Left"]}},
                {"sides": {"values": ["port side", "starboard"]}}, {"sides": {"values": ["left", "right"], "attribute": "hand"}},
                {"sides": {"values": ["port", "starboard"], "attribute": "side"}}, {"title": ""}, {"title": "x" * 41}, {"extra": 1},
                {"apart": [{"id": "part", "name": "Parts"}]}, {"apart": [{"id": "part", "name": "Parts", "attribute": "view"}]},
                {"apart": [{"id": "part", "name": "Parts", "attribute": "kind", "values": ["part"]}]},
                {"apart": [{"id": "part", "name": "Parts", "attribute": "view", "values": ["scrap"]}]},
                {"apart": [{"id": "roof", "name": "Parts", "words": ["spare"]}]}, {"apart": [{"id": "part", "name": "Parts", "words": ["roof"]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": []}]},
                {"figure": [{"name": "Above", "width": 5, "height": 400, "shapes": [{"region": "roof", "d": "M 0 0 Z"}]}]},
                {"figure": [{"name": "Above", "width": 200.5, "height": 400, "shapes": [{"region": "roof", "d": "M 0 0 Z"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "trunk", "d": "M 0 0 Z"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "roof", "side": "left", "d": "M 0 0 Z"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "door", "side": "top", "d": "M 0 0 Z"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "roof", "d": "M 0 0 \"/><script>"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "roof", "d": "url(#x)"}]}]},
                {"figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "roof", "d": "M" * 4001}]}]}):
            with self.subTest(bad=str(bad)[:70]), self.assertRaises(CollatorError):
                self.chart(**bad)

    def test_a_value_of_the_wrong_kind_anywhere_in_a_map_is_refused_or_read(self):
        odd = (None, True, 0, 1.5, "", "x", [], [[]], {}, {"a": 1}, ["left"], "x" * 5000)

        def swapped(node, at=()):
            """Every copy of the map with one of its values replaced, and where that value is."""
            for key, value in node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ():
                for other in odd:
                    yield (*at, key), {**node, key: other} if isinstance(node, dict) else [*node[:key], other, *node[key + 1:]]
                for where, changed in swapped(value, (*at, key)):
                    yield where, {**node, key: changed} if isinstance(node, dict) else [*node[:key], changed, *node[key + 1:]]

        tried = 0
        for where, chart in swapped(MAP):
            tried += 1
            with self.subTest(where=where):
                try:
                    region_maps.Map(chart, {"view": VIEWS, "side": SIDES})
                except CollatorError:
                    pass
        self.assertGreater(tried, 800)

    def test_a_package_may_give_a_map_and_a_bad_one_stops_its_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.json"
            path.write_text(json.dumps(manifest()))
            self.assertEqual(region_maps.of(packages.check(path)).title, "Vehicle")
            path.write_text(json.dumps(manifest(None)))
            self.assertIsNone(region_maps.of(packages.check(path)))
            for bad in ({**MAP, "regions": []}, {**MAP, "figure": [{"name": "Above", "width": 200, "height": 400, "shapes": [{"region": "roof", "d": "<"}]}]},
                        {**MAP, "regions": [{"id": "a", "name": "A", "within": "b"}]}, {**MAP, "apart": [{"id": "x", "name": "X", "attribute": "kind", "values": ["x"]}]},
                        "map", {}):
                path.write_text(json.dumps(manifest(bad)))
                with self.subTest(bad=str(bad)[:50]), self.assertRaises(CollatorError):
                    packages.check(path)
        for bundled in packages.bundled():
            if "visual" in packages.capabilities(bundled):
                region_maps.of(bundled)


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class RegionTests(unittest.TestCase):
    profile = "research-archive"

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.made, self.model = Path(tmp.name), 0, Model()
        self.ws = workspace.init(self.root / "ws", self.profile)
        self.install()

    def install(self, chart=MAP, version="1.0.0", name="garage"):
        path = self.root / "package.json"
        path.write_text(json.dumps(manifest(chart, version, name)))
        packages.install(self.ws, path)

    def take(self, at, *rows, kind=photo_pairs.PHOTO, day="2026-04-09", subject="S", package="garage", **more):
        self.made += 1
        path = picture(self.root / f"{self.made}.png", (self.made * 7 % 250, 80, self.made % 250))
        when = f"{day}T{at}" if at else None
        sid = media.add(self.ws, [path], subject, captured_at=when, package=package, modality=kind, **more)["captures"][0]["source_id"]
        if rows:
            self.model.rows = list(rows)
            self.assertEqual(media.analyze(self.ws, [sid], transport=self.model)["errors"], [])
        return sid

    def close(self, at, *rows, **more):
        return self.take(at, *rows, kind=photo_pairs.CLOSE, **more)

    def marked(self):
        """A fence that keeps a photo from assistants and leaves it open to this computer's own reading of its pixels."""
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)
        return "health"

    def found(self, **more):
        return photo_regions.index(self.ws, **more)

    def places(self, sid, **more):
        return [(p["region"], p["side"], p["basis"]) for p in self.found(**more)["photos"][sid]["places"]]

    def say(self, ids, region, said="yes", **more):
        return photo_regions.answer(self.ws, ids if isinstance(ids, list) else [ids], region, said=said, by="Robin", **more)

    def entries(self, action=None):
        return [e for e in records.read_log(self.ws) if e["op"] == "media" and (action is None or e["action"] == action)]

    def look(self, sid, *values):
        """Keep a print for a photo as if Vision had made it: a direction in a small space."""
        meta = sources.load_meta(self.ws, sid)
        length = sum(v * v for v in values) ** .5
        place = photo_looks.path(self.ws, sid, meta["sha256"])
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(array("f", [v / length for v in values] + [0.0] * (16 - len(values))).tobytes())

    def test_a_models_label_places_a_photo_and_a_persons_goes_before_it(self):
        one = self.take("10:00:00", view("left door"), spot("left door, handle"))
        two = self.take("11:00:00", spot("roof"), spot("roof", "dent"), spot("hood"))
        three = self.take("12:00:00", view("unknown"), spot("paint"))
        self.assertEqual(self.places(one), [("door", "left", "label")])
        self.assertEqual(self.places(two), [("roof", None, "label"), ("hood", None, "label")])
        self.assertEqual(self.places(three), [])
        media.review(self.ws, f"{one}#image/obs:2", {}, "reviewed", "seen", "Robin")
        self.assertEqual(self.places(one), [("handle", "left", "said")])
        media.review(self.ws, f"{two}#image/obs:1", {}, "rejected", "not there", "Robin")
        media.review(self.ws, f"{two}#image/obs:2", {}, "rejected", "not there", "Robin")
        self.assertEqual(self.places(two), [("hood", None, "label")])
        counts = self.found()["maps"][0]["counts"]
        self.assertEqual((counts["photos"], counts["placed"], counts["said"], counts["loose"]), (3, 2, 1, 1))

    def test_a_name_a_person_gave_a_region_is_the_one_read(self):
        from collator import photo_labels

        sid = self.take("10:00:00", view("lid"))
        self.assertEqual(self.places(sid), [])
        photo_labels.rename(self.ws, "region", ["lid"], "hood", "what it is called", "Robin")
        self.assertEqual(self.places(sid), [("hood", None, "label")])

    def test_photos_taken_seconds_apart_share_a_place_where_their_neighbors_agree(self):
        a = self.take("10:00:00", view("left door"))
        b = self.take("10:00:20")
        c = self.take("10:00:45", view("door", side="left"))
        d = self.take("10:01:10")
        e = self.take("10:01:45")
        self.assertEqual([self.places(x) for x in (b, d, e)], [[("door", "left", "near")], [("door", "left", "near")], []])
        self.assertEqual(self.found()["photos"][b]["places"][0]["from"], a)
        f = self.take("11:00:00", view("roof"))
        g = self.take("11:00:10")
        h = self.take("11:00:20", view("hood"))
        self.assertEqual(self.places(g), [])
        self.assertEqual(self.places(f) + self.places(h), [("roof", None, "label"), ("hood", None, "label")])
        other = self.take("10:00:30", subject="T")
        undated = self.take(None)
        self.assertEqual(self.places(other) + self.places(undated), [])
        self.assertEqual(self.places(c), [("door", "left", "label")])

    def test_a_place_by_time_comes_from_a_placed_photo_within_seconds_and_is_not_passed_on(self):
        self.take("10:00:00", view("roof"))
        b, c = self.take("10:00:25"), self.take("10:00:50")
        self.assertEqual((self.places(b), self.places(c)), ([("roof", None, "near")], []), "50 seconds from the only placed photo")
        door = self.take("10:01:15", view("left door"))
        self.assertEqual(self.places(c), [("door", "left", "near")], "the roof is too far away to disagree")
        self.assertEqual(self.found()["photos"][c]["places"][0]["from"], door)
        self.assertEqual(self.places(b), [("roof", None, "near")])
        run = [self.take("11:00:00", view("hood"))] + [self.take(f"11:0{n // 60}:{n % 60:02d}") for n in range(20, 200, 20)]
        self.assertEqual([bool(self.places(sid)) for sid in run], [True, True] + [False] * 8)

    def test_a_microscope_image_takes_the_place_of_its_photo(self):
        photo = self.take("10:00:00", view("left door"))
        a, b = self.close("10:05:00"), self.close("10:06:00")
        late = self.close("13:00:00")
        self.assertEqual([self.places(x) for x in (a, b, late)], [[("door", "left", "near")], [("door", "left", "near")], []])
        self.assertEqual(self.places(late, within=240), [("door", "left", "near")])
        roof = self.take("09:30:00", view("roof"))
        photo_pairs.answer(self.ws, [a], [roof], "yes", "looked at both", "Robin")
        self.assertEqual(self.places(a), [("roof", None, "with")])
        self.assertEqual(self.found()["photos"][a]["places"][0]["from"], roof)
        self.assertEqual(self.places(b), [("door", "left", "near")])
        photo_pairs.answer(self.ws, [b], [photo], "no", "looked at both", "Robin")
        self.assertEqual(self.places(b), [("roof", None, "near")])
        labeled = self.close("10:07:00", view("hood"))
        self.assertEqual(self.places(labeled), [("hood", None, "label")])
        photo_pairs.answer(self.ws, [labeled], [roof], "yes", "looked at both", "Robin")
        self.assertEqual(self.places(labeled), [("roof", None, "with")])

    def test_what_is_set_apart_has_a_region_only_through_a_photo_or_a_person(self):
        door = self.take("10:00:00", view("left door", view="vehicle"))
        part = self.take("10:00:15", view("removed part", view="part"), spot("removed part", "bolt", view="part"))
        alone = self.take("15:00:00", view("bench", view="part"))
        found = self.found()["photos"]
        self.assertEqual((found[door]["apart"], found[part]["apart"], found[alone]["apart"]), (None, "part", "part"))
        self.assertEqual((self.places(part), self.places(alone)), ([("door", "left", "near")], []))
        self.assertEqual(self.found()["maps"][0]["counts"]["apart"], 2)
        self.say(alone, "roof")
        card = self.found()["photos"][alone]
        self.assertEqual((card["apart"], [(p["region"], p["basis"]) for p in card["places"]]), ("part", [("roof", "said")]))
        row = media._rows(media._state(self.ws)[alone])[-1]
        self.assertEqual((row["region"], row["attributes"]["view"], row["status"], row["label"]), ("roof", "part", "reviewed", None))
        media.review(self.ws, f"{part}#image/obs:1", {"view": "vehicle", "region": "left door"}, "reviewed", "it is the door itself", "Robin")
        card = self.found()["photos"][part]
        self.assertEqual((card["apart"], [(p["region"], p["basis"]) for p in card["places"]]), (None, [("door", "said")]))

    def test_a_yes_is_one_reviewed_observation_of_the_whole_view(self):
        one, two = self.take("10:00:00", view("unknown")), self.take("12:00:00")
        got = self.say([one, two], "Left door")
        self.assertEqual((got["region"], got["side"], got["changed"], got["already"]), ("door", "left", 2, 0))
        self.assertEqual([self.places(x) for x in (one, two)], [[("door", "left", "said")]] * 2)
        for sid in (one, two):
            row = media._rows(media._state(self.ws)[sid])[-1]
            self.assertEqual((row["level"], row["region"], row["label"], row["box"], row["attributes"]["side"], row["status"], row["origin"]),
                             ("region", "door", None, None, "left", "reviewed", "person"))
            self.assertEqual(row["review"]["by"], "Robin")
        before = len(self.entries())
        self.assertEqual(self.say([one, two], "door", side="left")["already"], 2)
        self.assertEqual(self.say(one, "door")["already"], 1, "the region is said, with its side")
        self.assertEqual(len(self.entries()), before)
        self.say(one, "roof")
        self.assertEqual(self.places(one), [("door", "left", "said"), ("roof", None, "said")])
        observations = media.dataset(self.ws, export=False)["observations"]
        self.assertEqual(sorted((o["region"], o["attributes"]["side"]) for o in observations), [("door", "left"), ("door", "left"), ("roof", None)])

    def test_a_yes_a_narrower_word_already_says_records_nothing(self):
        sid = self.take("10:00:00")
        self.say(sid, "left door, handle")
        before = len(self.entries())
        for region, side in (("handle", None), ("door", None), ("door", "left"), ("handle", "left")):
            got = self.say(sid, region, side=side)
            self.assertEqual((got["changed"], got["already"]), (0, 1), (region, side))
        self.assertEqual(len(self.entries()), before)
        self.assertEqual(self.say(sid, "handle", side="right")["changed"], 1, "another side is another word")
        self.assertEqual(self.places(sid), [("handle", "left", "said"), ("handle", "right", "said")])

    @unittest.skipUnless(shutil.which("ffmpeg"), "a video fixture encoder")
    def test_a_clip_is_placed_by_the_time_or_by_a_person_and_never_by_its_look(self):
        self.take("10:00:00", view("left door"))
        movie = clip(self.root / "clip.mov", picture(self.root / "still.png"))
        film = media.add(self.ws, [movie], "S", captured_at="2026-04-09T10:00:10", package="garage", modality=photo_pairs.PHOTO)["captures"][0]["source_id"]
        self.take("10:00:20", view("left door"))
        self.assertEqual(self.found()["photos"][film]["kind"], "clip")
        self.assertEqual(self.places(film), [("door", "left", "near")])
        self.assertEqual(photo_regions.catch_up(self.ws)["of"], 2, "a clip has no look to compare")
        self.say(film, "door", "no")
        found = self.found()
        self.assertEqual((found["photos"][film]["places"], [g["ids"] for g in found["groups"]]), ([], [[film]]))
        before = len(self.entries())
        with self.assertRaisesRegex(CollatorError, "not a registered photo"):
            self.say([film, "src-000000000000"], "roof")
        with self.assertRaisesRegex(CollatorError, "not one region"):
            self.say([film], "the trunk")
        self.assertEqual(len(self.entries()), before, "a refused answer opens no frame")
        self.assertEqual(self.say(film, "roof")["changed"], 1)
        self.assertEqual(self.places(film), [("roof", None, "said")])
        frame, = media._state(self.ws)[film]["frames"].values()
        self.assertEqual((frame["requested_ms"], [(r["level"], r["region"], r["status"], r["origin"]) for r in frame["observations"]]),
                         (0, [("region", "roof", "reviewed", "person")]))
        self.assertEqual(self.say(film, "roof")["already"], 1)
        self.say(film, "roof", None)
        self.assertEqual(self.places(film), [])

    def test_a_region_is_asked_for_by_any_of_its_names_and_only_one(self):
        sid = self.take("10:00:00")
        for region, side, expected in (("bonnet", None, ("hood", None)), ("wheel", "Right", ("wheel", "right")), ("right rim", None, ("wheel", "right")),
                                       ("handle", None, ("handle", None))):
            got = self.say(sid, region, side=side)
            self.assertEqual((got["region"], got["side"]), expected)
        for region, side in (("trunk", None), ("door and roof", None), ("roof", "left"), ("door", "upper"), ("", None), (3, None)):
            with self.subTest(region=region, side=side), self.assertRaises(CollatorError):
                self.say(sid, region, side=side)
        for ids in ([], ["src-nope"], ["src-000000000000"], [3]):
            with self.subTest(ids=ids), self.assertRaises(CollatorError):
                photo_regions.answer(self.ws, ids, "roof")
        with self.assertRaises(CollatorError):
            self.say(sid, "roof", said="maybe")

    def test_a_no_outlasts_every_lead_and_a_yes_takes_it_back(self):
        labeled = self.take("10:00:00", view("left door"))
        beside = self.take("10:00:10")
        self.assertEqual(self.places(beside), [("door", "left", "near")])
        self.assertEqual(self.say(beside, "door", "no")["changed"], 1)
        self.assertEqual(self.places(beside), [])
        self.assertEqual(self.say(beside, "door", "no")["already"], 1)
        self.say(labeled, "left door", "no")
        self.assertEqual(self.places(labeled), [])
        self.assertEqual(media._state(self.ws)[labeled]["elsewhere"], {"door": {"left": mock.ANY}})
        self.say(labeled, "door", None, side="left")
        self.assertEqual(self.places(labeled), [("door", "left", "label")])
        self.say(beside, "left handle")
        self.assertEqual(self.places(beside), [("handle", "left", "said")])
        self.assertEqual(media._state(self.ws)[beside]["elsewhere"], {"door": {}})
        self.assertEqual([e["data"] for e in self.entries("elsewhere")], [
            {"region": "door", "side": None, "answer": "no"}, {"region": "door", "side": "left", "answer": "no"},
            {"region": "door", "side": "left", "answer": None}, {"region": "door", "side": None, "answer": None}])

    def test_a_no_for_one_side_leaves_the_other_and_a_no_for_a_wider_region_covers_what_is_within(self):
        sid = self.take("10:00:00", view("door"))
        self.say(sid, "left door", "no")
        place, = self.found()["photos"][sid]["places"]
        self.assertEqual((place["region"], place["side"], place["not"]), ("door", None, ["left"]))
        self.say(sid, "right door", "no")
        self.assertEqual(self.places(sid), [])
        inside = self.take("11:00:00", view("left door, handle"))
        self.say(inside, "door", "no")
        self.assertEqual(self.places(inside), [])
        self.say(inside, "door", None)
        self.say(inside, "handle", "no", side="right")
        self.assertEqual(self.places(inside), [("handle", "left", "label")])

    def test_a_yes_that_names_no_side_takes_back_the_nos_that_would_leave_it_none(self):
        one, two = self.take("10:00:00", view("door")), self.take("12:00:00")
        self.say(one, "door", "no", side="left")
        self.assertEqual(self.found()["photos"][one]["places"], [{"region": "door", "side": None, "basis": "label", "not": ["left"]}])
        self.assertEqual(self.say(one, "door")["changed"], 1)
        self.assertEqual(self.found()["photos"][one]["places"], [{"region": "door", "side": None, "basis": "said", "not": ["left"]}], "one side may still be refused")
        self.say(one, "door", "no", side="right")
        self.assertEqual(self.places(one), [], "with both sides refused it is on neither")
        self.assertEqual(self.say(one, "door")["changed"], 1)
        self.assertEqual(self.found()["photos"][one]["places"], [{"region": "door", "side": None, "basis": "said"}])
        for side in ("left", "right"):
            self.say(two, "door", "no", side=side)
        self.say(two, "handle")
        self.assertEqual(self.found()["photos"][two]["places"], [{"region": "handle", "side": None, "basis": "said"}], "a no for the wider region as well")

    def test_an_answer_says_how_to_take_it_back(self):
        door, both, plain = ids = [self.take("10:00:00", view("door")), self.take("11:00:00"), self.take("12:00:00")]

        def standing():
            items = media._state(self.ws)
            return {sid: (self.places(sid), {key: sorted(nos) for key, nos in items[sid].get("elsewhere", {}).items() if nos}) for sid in ids}

        def take_back(got):
            for step in got["undo"]:
                self.say(step["ids"], step["region"], step["answer"], side=step["side"])

        self.say(door, "door", "no")
        self.say(both, "door", side="left")
        self.say(both, "handle", side="right")
        before = standing()
        self.assertEqual(before[door], ([], {"door": [""]}))
        self.assertEqual(before[both][0], [("door", "left", "said"), ("handle", "right", "said")])
        got = self.say(ids, "handle", side="left")  # one answer for a group, which takes back the no one of them had
        self.assertEqual(self.places(door), [("handle", "left", "said")])
        self.assertEqual([(sorted(step["ids"]), step["region"], step["side"], step["answer"]) for step in got["undo"]],
                         [(sorted(ids), "handle", "left", None), ([door], "door", None, "no")])
        take_back(got)
        self.assertEqual(standing(), before, "the no stands again")
        got = self.say(both, "door", "no")
        self.assertEqual(self.places(both), [])
        self.assertEqual([(step["region"], step["side"], step["answer"]) for step in got["undo"]],
                         [("door", None, None), ("door", "left", "yes"), ("handle", "right", "yes")])
        take_back(got)
        self.assertEqual(standing(), before, "both of a person's places stand again")
        self.assertEqual(self.say(plain, "roof", None)["undo"], [], "nothing was said, so there is nothing to put back")

    def test_a_move_says_no_to_the_place_left_and_then_yes_to_the_new_one(self):
        """The answers the page sends for a photo moved elsewhere. Said after the yes, the no would take a wider new place with it."""
        sid = self.take("10:00:00")
        self.say(sid, "handle", side="left")
        for old, new, there in (((("handle", "left"), ("door", "left"), [("door", "left", "said")])),
                                (("handle", "left"), ("handle", "right"), [("handle", "right", "said")]),
                                (("handle", "left"), ("roof", None), [("roof", None, "said")])):
            with self.subTest(new=new):
                steps = [self.say(sid, old[0], "no", side=old[1]), self.say(sid, new[0], side=new[1])]
                self.assertEqual(self.places(sid), there)
                for step in [step for got in reversed(steps) for step in got["undo"]]:
                    self.say(step["ids"], step["region"], step["answer"], side=step["side"])
                self.assertEqual(self.places(sid), [("handle", "left", "said")])
                self.assertFalse(any(media._state(self.ws)[sid]["elsewhere"].values()))
        wide = self.take("11:00:00")
        self.say(wide, "door", side="left")
        self.say(wide, "door", "no", side="left")  # to the part on the other side: the door on this side is left
        self.say(wide, "handle", side="right")
        self.assertEqual(self.places(wide), [("handle", "right", "said")])

    def test_a_photo_taken_back_is_in_no_region(self):
        gone, kept = self.take("10:00:00", view("roof")), self.take("12:00:00", view("roof"))
        self.look(gone, 1, 0, 0)
        self.look(kept, 1, .1, 0)
        self.assertEqual(self.found()["maps"][0]["counts"]["photos"], 2)
        media.unregister(self.ws, [gone], "S", "registered by mistake")
        found = self.found()
        self.assertEqual((set(found["photos"]), found["looks"]), ({kept}, {"compared": 1, "of": 1, "closed": 0}))
        self.assertEqual((photo_regions.catch_up(self.ws)["of"], photo_regions.evaluate(self.ws)["asked"]), (1, 0))
        code, text = self.command("regions", "--no-compare")
        self.assertEqual(code, 0)
        self.assertIn("Vehicle · S: 1 photo(s) and clip(s)", text)
        with self.assertRaisesRegex(CollatorError, "not a registered photo"):
            self.say(gone, "roof")

    def test_taking_back_a_yes_sets_aside_only_the_placement(self):
        sid = self.take("10:00:00", spot("roof", "dent"))
        self.assertEqual(self.say(sid, "roof")["changed"], 1)
        self.assertEqual(self.places(sid), [("roof", None, "said")])
        self.assertEqual(self.say(sid, "roof", None)["changed"], 1)
        rows = media._rows(media._state(self.ws)[sid])
        self.assertEqual([(r["label"], r["status"]) for r in rows], [("dent", "draft"), (None, "rejected")])
        self.assertEqual(self.places(sid), [("roof", None, "label")])
        self.assertEqual(self.say(sid, "roof", None)["already"], 1)
        media.review(self.ws, f"{sid}#image/obs:1", {}, "reviewed", "seen", "Robin")
        before = len(self.entries())
        self.assertEqual(self.say(sid, "roof")["already"], 1)  # a person's own label says so already
        self.assertEqual(len(self.entries()), before)
        self.say(sid, "roof", "no")
        self.assertEqual(self.places(sid), [])
        self.assertEqual(media._rows(media._state(self.ws)[sid])[0]["status"], "reviewed")
        self.assertEqual(self.say(sid, "roof", None)["changed"], 1)
        self.assertEqual(self.places(sid), [("roof", None, "said")])

    def test_without_a_map_a_region_is_the_name_recorded(self):
        one = self.take("10:00:00", view("Left  Panel"), package=None)
        two = self.take("12:00:00", view("left panel"), package=None)
        three = self.take("13:00:00", view("unknown"), package=None)
        found = self.found()
        chart = found["maps"][-1]
        self.assertEqual((chart["id"], chart["title"], chart["figure"], chart["sides"]), ("", "Regions", [], []))
        self.assertEqual([(r["id"], r["sided"]) for r in chart["regions"]], [("left panel", False)])
        self.assertIn(chart["regions"][0]["name"], ("Left Panel", "left panel"))
        self.assertEqual([self.places(x) for x in (one, two, three)], [[("left panel", None, "label")]] * 2 + [[]])
        got = self.say(three, "Lower Trim")
        self.assertEqual((got["region"], got["side"]), ("lower trim", None))
        self.assertEqual(media._rows(media._state(self.ws)[three])[-1]["region"], "Lower Trim")
        self.assertEqual(self.places(three), [("lower trim", None, "said")])
        self.say(one, "left panel", "no")
        self.assertEqual(self.places(one), [])
        got = self.say(three, "lower trim", "no")
        self.assertEqual([(step["region"], step["answer"]) for step in got["undo"]], [("lower trim", None), ("Lower Trim", "yes")])
        for step in got["undo"]:
            self.say(step["ids"], step["region"], step["answer"], side=step["side"])
        self.assertEqual(self.places(three), [("lower trim", None, "said")])
        self.assertEqual(media._rows(media._state(self.ws)[three])[-1]["region"], "Lower Trim", "said again as it was spelled")
        for region, side in (("unknown", None), ("trim", "left")):
            with self.assertRaises(CollatorError):
                self.say(three, region, side=side)

    def test_a_map_installed_later_reads_what_was_recorded_before(self):
        self.install(None, "1.0.0", "depot")
        self.assertEqual(set(region_maps.installed(self.ws)), {"garage"})
        sid = self.take("10:00:00", view("bonnet"), package="depot")
        self.assertEqual(self.places(sid), [("bonnet", None, "label")])
        self.assertEqual([m["id"] for m in self.found()["maps"]], [""])
        self.install(MAP, "1.1.0", "depot")
        self.assertEqual(self.places(sid), [("hood", None, "label")])
        self.assertEqual([(m["id"], m["title"]) for m in self.found()["maps"]], [("depot", "Vehicle")])
        with self.assertRaisesRegex(CollatorError, "new version"):
            self.install({**MAP, "title": "Car"}, "1.1.0", "depot")

    def test_photos_nobody_placed_are_listed_in_the_groups_they_were_taken_in(self):
        a, b = self.take("10:00:00"), self.take("10:00:20")
        c = self.take("10:05:00")
        m1, m2, m3 = self.close("12:00:00"), self.close("12:08:00"), self.close("12:30:00")
        part = self.take("14:00:00", view("bench", view="part"))
        undated = self.take(None)
        placed = self.take("16:00:00", view("roof"))
        groups = self.found()["groups"]
        self.assertEqual([g["ids"] for g in groups], [[a, b], [c], [m1, m2], [m3], [part], [undated]])
        self.assertEqual([g["apart"] for g in groups], [False, False, False, False, True, False])
        self.assertNotIn(placed, [sid for g in groups for sid in g["ids"]])
        self.assertEqual({(g["map"], g["subject"]) for g in groups}, {("garage", "S")})

    def test_a_photo_taken_between_two_microscope_images_ends_their_sitting(self):
        m1, photo, m2, m3 = self.close("10:00:00"), self.take("10:04:00"), self.close("10:08:00"), self.close("10:09:00")
        other = self.take("10:08:30", subject="T")
        self.assertEqual([g["ids"] for g in self.found()["groups"]], [[m1], [photo], [m2, m3], [other]])
        self.assertEqual([g["images"] for g in photo_pairs.suggest(self.ws)["groups"]], [[m1], [m2, m3]], "the sittings the matcher asks about")
        m4, same, m5 = self.close("11:00:00"), self.take("11:05:00"), self.close("11:05:00")
        self.assertLessEqual({(m4,), (same,), (m5,)}, {tuple(g["ids"]) for g in self.found()["groups"]}, "a photo of the same second comes first")

    def test_what_is_set_apart_waits_in_groups_of_its_own(self):
        photo = self.take("10:00:00")
        part = self.take("10:00:10", view("removed part", view="part"))
        again = self.take("10:00:20")
        found = self.found()
        self.assertEqual([(g["ids"], g["apart"]) for g in found["groups"]], [([photo, again], False), ([part], True)])
        row = photo_regions.outline(found, media._state(self.ws))[0]
        self.assertEqual((row["not_placed"], row["apart_not_placed"]), ({"photos": 2, "groups": 1}, {"photos": 1, "groups": 1}))
        self.assertEqual(found["maps"][0]["counts"]["loose"], 2)

    def test_each_subject_has_its_own_counts(self):
        self.take("10:00:00", view("roof"), subject="S")
        self.take("11:00:00", subject="T")
        self.take("12:00:00", view("bench", view="part"), subject="T")
        chart = self.found()["maps"][0]
        self.assertEqual(chart["counts"], {"photos": 3, "placed": 1, "said": 0, "apart": 1, "loose": 1, "offered": 0})
        self.assertEqual(chart["by_subject"], {"S": {"photos": 1, "placed": 1, "said": 0, "apart": 0, "loose": 0, "offered": 0},
                                               "T": {"photos": 2, "placed": 0, "said": 0, "apart": 1, "loose": 1, "offered": 0}})

    def test_a_look_alike_offers_its_region_and_never_places(self):
        roof = self.take("10:00:00", view("roof"))
        door = self.take("11:00:00", view("left door"))
        loose = [self.take(f"1{n}:30:00", day="2026-05-01") for n in range(3)]
        far = self.take("09:00:00", day="2026-06-01")
        for sid, values in ((roof, (1, 0, 0)), (door, (0, 1, 0)), (loose[0], (1, .1, 0)), (loose[1], (.1, 1, 0)), (loose[2], (.12, 1, .05)), (far, (0, 0, 1))):
            self.look(sid, *values)
        found = self.found()
        cards = found["photos"]
        self.assertEqual([self.places(sid) for sid in (*loose, far)], [[]] * 4)
        offers = {sid: [(o["region"], o["side"], o["like"]) for o in cards[sid].get("offers", [])] for sid in (*loose, far)}
        self.assertEqual(offers[loose[0]], [("roof", None, roof)])
        self.assertEqual(offers[loose[1]], [("door", None, door)])  # a look does not tell left from right
        self.assertEqual(offers[loose[2]], [("door", None, door)])
        self.assertEqual(offers[far], [])
        self.assertLess(cards[loose[0]]["offers"][0]["distance"], .2)
        self.assertEqual(found["looks"], {"compared": 6, "of": 6, "closed": 0})
        groups = {tuple(g["ids"]): g.get("offer") for g in found["groups"]}
        self.assertEqual(groups[(loose[1], loose[2])], {"region": "door", "side": None, "photos": 2})
        self.assertEqual(groups[(loose[0],)], {"region": "roof", "side": None, "photos": 1})
        self.assertIsNone(groups[(far,)])
        self.say(loose[1], "left door", "no")
        self.assertEqual(self.found()["photos"][loose[1]]["offers"][0]["not"], ["left"])
        self.say(loose[1], "door", "no")
        self.assertNotIn("offers", self.found()["photos"][loose[1]])
        self.say(loose[0], "roof")
        self.assertEqual(self.places(loose[0]), [("roof", None, "said")])
        self.assertEqual(self.found()["maps"][0]["counts"]["offered"], 1)

    def test_a_side_said_later_stands_for_the_region_said_without_one(self):
        sid = self.take("10:00:00", view("door"))
        self.say(sid, "door")
        self.assertEqual(self.places(sid), [("door", None, "said")])
        self.say(sid, "door", side="right")
        self.assertEqual(self.places(sid), [("door", "right", "said")])
        both = self.take("11:00:00", view("left door"), view("right door"))
        self.assertEqual(self.places(both), [("door", "left", "label"), ("door", "right", "label")])

    def test_how_far_a_look_says_where_is_counted_on_the_photos_labels_place(self):
        day = lambda n: f"2026-05-{n:02d}"  # noqa: E731
        roofs = [self.take("10:00:00", view("roof"), day=day(n)) for n in (1, 1, 2)]
        doors = [self.take("11:00:00", view("door", side=side), day=day(n)) for n, side in ((3, "left"), (4, "right"))]
        handle = self.take("12:00:00", view("left door, handle"), day=day(5))
        hood = self.take("13:00:00", view("hood"), day=day(6))
        alone = self.take("14:00:00", view("back"), day=day(7))
        loose = self.take("15:00:00", day=day(8))
        wheels = [self.take("16:00:00", view("right wheel"), day=day(n)) for n in (9, 10)]
        # Each roof looks most like another roof, each door like the other door, the handle like a door, and the hood like a roof.
        for sid, values in ((roofs[0], (1, 0, 0, 0)), (roofs[1], (1, .05, 0, 0)), (roofs[2], (1, .2, 0, 0)), (doors[0], (0, 1, 0, 0)), (doors[1], (0, 1, .05, 0)),
                            (handle, (0, 1, .2, 0)), (hood, (.85, 0, .527, 0)), (loose, (0, .9, .1, 0)), (wheels[0], (0, 0, 0, 1)), (wheels[1], (0, 0, .05, 1))):
            self.look(sid, *values)
        got = photo_regions.evaluate(self.ws)
        self.assertEqual((got["asked"], got["none_near"], got["fenced"]), (9, 0, 0))
        self.assertEqual(got["same_day"], {"same": 2, "within": 0, "other": 0})
        self.assertEqual(got["another_day"], {"same": 5, "within": 1, "other": 1})
        self.assertEqual((got["side_same"], got["side_other"]), (2, 2))
        self.assertEqual([(row["up_to"], row["same"], row["within"], row["other"]) for row in got["by_distance"]],
                         [(.2, 7, 1, 0), (.3, 0, 0, 0), (.4, 0, 0, 0), (.5, 0, 0, 0), (.6, 0, 0, 1), (None, 0, 0, 0)])
        self.assertEqual(got["looks"], {"compared": 10, "of": 11, "closed": 0})
        self.assertEqual(self.places(alone), [("back", None, "label")])
        self.assertEqual(got["undated"], {"same": 0, "within": 0, "other": 0})

    def test_the_measure_asks_one_subject_and_only_photos_their_own_labels_place(self):
        roofs = [self.take("10:00:00", view("roof"), subject="S", day=f"2026-05-0{n}") for n in (1, 2)]
        doors = [self.take("10:00:00", view("left door"), subject="T", day=f"2026-05-0{n}") for n in (1, 2)]
        for n, sid in enumerate(roofs + doors):
            self.look(sid, 1, n / 10)
        self.assertEqual(photo_regions.evaluate(self.ws)["asked"], 4)
        got = photo_regions.evaluate(self.ws, subject="S")
        self.assertEqual((got["asked"], got["another_day"]["same"], got["looks"]), (2, 2, {"compared": 2, "of": 2, "closed": 0}))
        code, text = self.command("regions", "--subject", "T", "--evaluate", "--no-compare", "--json")
        self.assertEqual((code, json.loads(text)["asked"]), (0, 2))
        a, b = (self.close(at, subject="S", day="2026-05-01") for at in ("10:05:00", "10:06:00"))
        photo_pairs.answer(self.ws, [a, b], [roofs[0]], "yes", "looked at both", "Robin")
        for sid in (a, b):
            self.look(sid, 0, 1)
        self.assertEqual(self.places(a), [("roof", None, "with")])
        self.assertEqual(photo_regions.evaluate(self.ws, subject="S")["asked"], 2, "an image placed with a photo has no label of its own")
        for sid in [self.take(None, view("hood"), subject="U") for _ in range(2)]:
            self.look(sid, 1, 0)
        got = photo_regions.evaluate(self.ws, subject="U")
        self.assertEqual((got["asked"], got["undated"]["same"], got["another_day"]["same"]), (2, 2, 0), "no date is no known day")
        self.assertIn("With no date for one of the two: 2 the same region", self.command("regions", "--subject", "U", "--evaluate", "--no-compare")[1])

    def test_an_outline_counts_each_region_with_those_within_it(self):
        self.take("10:00:00", view("left door"), day="2026-05-01")
        handle = self.take("10:00:00", view("right door, handle"), day="2026-05-03")
        self.take("11:00:00", view("roof"), day="2026-05-03")
        self.take("12:00:00", day="2026-05-04")
        self.take("12:00:00", view("bench", view="part"), day="2026-05-05")
        self.take("10:00:00", view("hood"), subject="T")
        self.say(handle, "handle", side="right")
        found = self.found()
        s, t = photo_regions.outline(found, media._state(self.ws))
        self.assertEqual((s["title"], s["subject"], s["captures"], s["placed"], s["said"], s["set_apart"]), ("Vehicle", "S", 5, 3, 1, 1))
        self.assertEqual([(r["region"], r["depth"], r["photos"], r["said"], r["days"], r["first"], r["last"]) for r in s["regions"]], [
            ("door", 0, 2, 1, 2, "2026-05-01", "2026-05-03"), ("handle", 1, 1, 1, 1, "2026-05-03", "2026-05-03"), ("roof", 0, 1, 0, 1, "2026-05-03", "2026-05-03")])
        self.assertEqual((s["not_placed"], s["apart_not_placed"]), ({"photos": 1, "groups": 1}, {"photos": 1, "groups": 1}))
        self.assertEqual([(r["region"], r["depth"]) for r in t["regions"]], [("front", 0), ("hood", 1)])

    def test_only_photos_of_one_kind_and_subject_are_compared_and_what_is_apart_is_not(self):
        roof = self.take("10:00:00", view("roof"))
        other = self.take("10:00:00", subject="T")
        near = self.close("18:00:00", day="2026-05-02")
        part = self.take("12:00:00", view("bench", view="part"), day="2026-05-03")
        for sid in (roof, other, near, part):
            self.look(sid, 1, 0, 0)
        found = self.found()
        self.assertEqual(found["looks"], {"compared": 3, "of": 3, "closed": 0})
        self.assertFalse(any("offers" in card for card in found["photos"].values()))

    def test_the_nearest_are_the_same_with_and_without_numpy(self):
        prints, keys = {}, {}
        for n in range(40):
            values = [((n * 37 + k * 11) % 17) - 8.0 for k in range(12)]
            length = sum(v * v for v in values) ** .5
            prints[f"src-{n:012x}"] = array("f", [v / length for v in values])
            keys[f"src-{n:012x}"] = ("garage", "S", "photo" if n % 3 else "close")
        plain = None
        with mock.patch.dict(sys.modules, {"numpy": None}):
            plain = photo_looks.nearest(prints, keys, 4)
        self.assertEqual(len(plain), 40)
        for sid, rows in plain.items():
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(keys[other] == keys[sid] and other != sid for other, _ in rows))
            self.assertEqual([d for _, d in rows], sorted(d for _, d in rows))
        try:
            import numpy  # noqa: F401
        except ImportError:
            return
        fast = photo_looks.nearest(prints, keys, 4)
        for sid in plain:
            self.assertEqual([round(d, 3) for _, d in fast[sid]], [round(d, 3) for _, d in plain[sid]])

    def test_prints_are_made_once_kept_beside_their_sources_and_closed_by_a_fence(self):
        a, b = self.take("10:00:00"), self.take("11:00:00")
        fenced = self.take("12:00:00", fences=[next(label for label, spec in self.ws.profile.fences.items() if "local" in spec["keeps_out"])])
        self.ws = workspace.open_workspace(self.ws.root)
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        steps = []
        got = photo_looks.make(self.ws, metas, steps.append)
        self.assertEqual((got["made"], got["errors"], got["on_file"]), (2, [], 0))
        self.assertEqual(steps[-1], 2)
        kept = photo_looks.on_file(self.ws, metas)
        self.assertEqual(set(kept), {a, b})
        self.assertEqual({p.parent for p in kept.values()}, {self.ws.sources_dir / sid / "views" for sid in (a, b)})
        prints = photo_looks.read(kept)
        self.assertAlmostEqual(sum(v * v for v in prints[a]), 1.0, places=4)
        self.assertNotIn(fenced, kept)
        with mock.patch.object(photo_looks.visual, "describe", side_effect=AssertionError("made twice")):
            self.assertEqual(photo_looks.make(self.ws, metas)["made"], 0)
        self.assertEqual(photo_regions.catch_up(self.ws)["made"], 0)
        self.assertEqual(self.found()["looks"], {"compared": 2, "of": 2, "closed": 1})
        text = self.command("regions", "--no-compare")[1]
        self.assertIn("Photos compared by their look: 2 of 2.\nClosed to reading on this computer by a fence, so not compared by look: 1.\n", text)

    def test_a_run_of_the_helper_that_fails_costs_only_the_photo_behind_it(self):
        ids = [self.take(f"1{n}:00:00") for n in range(4)]
        metas = {m["id"]: m for m in sources.list_sources(self.ws)}
        bad, runs = metas[ids[2]]["sha256"], []

        def describe(crops, profile, keep=True, check=None):
            runs.append(len(crops))
            if any(key == bad for _, key, *_ in crops):
                raise RuntimeError("the helper stopped")
            return [array("f", [1.0] + [0.0] * 15)] * len(crops)

        with mock.patch.object(photo_looks.visual, "describe", side_effect=describe), mock.patch.object(photo_looks.visual, "ready"):
            got = photo_regions.catch_up(self.ws)
        self.assertEqual(runs, [16, 4, 4, 4, 4], "one run for all four, then each alone")
        self.assertEqual((got["made"], got["of"], got["errors"]), (3, 4, [{"source_id": ids[2], "reason": "RuntimeError: the helper stopped"}]))
        self.assertEqual(set(photo_looks.on_file(self.ws, metas)), set(ids) - {ids[2]})
        self.assertEqual(self.found()["looks"], {"compared": 3, "of": 4, "closed": 0})


    def command(self, *args, env=None):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env or {}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["media", *args, "-w", str(self.ws.root)])
        return code, out.getvalue()

    def test_the_commands_list_place_and_take_back(self):
        door = self.take("10:00:00", view("left door"), day="2026-05-01")
        loose = self.take("12:00:00", day="2026-05-04")
        code, text = self.command("regions")
        self.assertEqual(code, 0)
        self.assertIn("Vehicle · S: 2 photo(s) and clip(s)", text)
        self.assertRegex(text, r"1 placed in a region \(0 by a person\); 1 not placed, in 1 group\(s\)(, 1 offered a region by their look)?\.")
        self.assertRegex(text, r"Door +1  2026-05-01")
        self.assertIn("Photos compared by their look: 2 of 2.", text)
        self.assertIn("Compared by their look: 2 photo(s).", text)
        code, text = self.command("place", loose, "--region", "left door", "--why", "seen", "--by", "Robin")
        self.assertEqual((code, text.strip()), (0, "1 photo(s) placed in the left door."))
        self.assertEqual(self.places(loose), [("door", "left", "said")])
        code, text = self.command("place", loose, door, "--region", "door", "--side", "left", "--no", "--why", "it is the roof", "--json")
        self.assertEqual((code, json.loads(text)["changed"]), (0, 2))
        self.assertEqual(self.places(loose) + self.places(door), [])
        code, text = self.command("place", door, "--region", "door", "--side", "left", "--undo", "--why", "it is the door")
        self.assertEqual((code, text.strip()), (0, "1 photo(s) with what was said of the left door taken back."))
        self.assertEqual(self.places(door), [("door", "left", "label")])
        code, text = self.command("regions", "--json", "--no-compare", "--subject", "S")
        got = json.loads(text)
        self.assertEqual((code, got["outline"][0]["placed"], got["fenced"], set(got["photos"])), (0, 1, 0, {door, loose}))
        self.assertNotIn("compared", got)
        code, text = self.command("regions", "--evaluate")
        self.assertEqual(code, 0)
        self.assertIn("Asked of 1 photo(s) their own labels place", text)
        self.assertIn("With no placed photo among those it looks most like: 1.", text)
        for bad in (["place", loose, "--region", "trunk", "--why", "x"], ["place", "src-000000000000", "--region", "roof", "--why", "x"]):
            self.assertNotEqual(self.command(*bad)[0], 0)

    def test_intake_and_labeling_compare_the_new_photos_by_their_look(self):
        path = picture(self.root / "new.png", (10, 200, 30))
        code, text = self.command("add", str(path), "--subject", "S", "--package", "garage", "--json")
        got = json.loads(text)
        sid = got["captures"][0]["source_id"]
        self.assertEqual((code, got["looks"]["made"], got["looks"]["of"]), (0, 1, 1))
        self.assertTrue(photo_looks.path(self.ws, sid, sources.load_meta(self.ws, sid)["sha256"]).is_file())
        later = picture(self.root / "later.png", (10, 20, 230))
        code, text = self.command("add", str(later), "--subject", "S", "--package", "garage", "--no-measure", "--json")
        self.assertNotIn("looks", json.loads(text))
        code, text = self.command("add", str(path), "--subject", "S", "--package", "garage")
        self.assertEqual(code, 0)
        self.assertNotIn("Compared by their look", text)
        self.assertEqual(photo_regions.catch_up(self.ws)["made"], 1)

    def test_an_assistant_is_shown_no_fenced_photo_and_places_none(self):
        closed = self.take("10:00:00", view("left door"), fences=[self.marked()])
        beside = self.take("10:00:10")
        seen = self.take("12:00:00", view("roof"))
        image = self.close("16:00:00")
        photo_pairs.answer(self.ws, [image], [closed], "yes", "looked at both", "Robin")
        self.ws = workspace.open_workspace(self.ws.root)
        for sid in (closed, beside, seen):
            self.look(sid, 1, 0, 0)
        self.assertEqual(self.places(beside), [("door", "left", "near")])
        self.assertEqual(self.places(image), [("door", "left", "with")])
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            found = photo_regions.index(self.ws)
            self.assertEqual(set(found["photos"]), {beside, seen, image})
            self.assertEqual(found["photos"][beside]["places"], [])
            self.assertEqual([o["region"] for o in found["photos"][beside]["offers"]], ["roof"])
            self.assertEqual(found["looks"], {"compared": 2, "of": 3, "closed": 0})
            self.assertEqual(found["photos"][image]["places"], [], "a match with a photo it may not see says nothing here")
            self.assertNotIn(closed, json.dumps(found))
            self.assertNotIn("door", json.dumps({**found, "maps": []}))
            self.assertEqual(photo_regions.evaluate(self.ws)["fenced"], 1)
            for said in ("yes", "no", None):
                with self.assertRaisesRegex(CollatorError, "A person says"):
                    photo_regions.answer(self.ws, [seen], "roof", said=said)
        code, text = self.command("regions", "--no-compare", env={"COLLATOR_ASSISTANT": "1"})
        self.assertEqual(code, 0)
        self.assertIn("1 source(s) are fenced from assistants.", text)
        self.assertNotIn("Door", text)
        self.assertNotIn(closed, text)
        code, text = self.command("regions", "--no-compare", "--json", env={"COLLATOR_ASSISTANT": "1"})
        self.assertEqual((json.loads(text)["fenced"], closed in text), (1, False))
        self.assertNotEqual(self.command("place", seen, "--region", "roof", "--why", "x", env={"COLLATOR_ASSISTANT": "1"})[0], 0)

    def test_the_page_compares_what_is_missing_in_the_background_and_tries_a_photo_once(self):
        from collator import page_regions

        self.take("10:00:00", view("roof"))
        self.take("12:00:00")
        got = page_regions.listing(self.ws)
        self.assertEqual((got["looks"], got["run"]["of"]), ({"compared": 0, "of": 2, "closed": 0}, 2))
        photo_regions._RUNS[str(self.ws.root)]["thread"].join(120)
        self.assertEqual(page_regions.looks(self.ws), {"running": False, "done": 2, "of": 2})
        got = page_regions.listing(self.ws)
        self.assertEqual((got["looks"], got["run"]), ({"compared": 2, "of": 2, "closed": 0}, {"running": False}))
        self.take("14:00:00")
        with mock.patch.object(photo_looks.visual, "describe", side_effect=RuntimeError("the helper stopped")) as tried:
            self.assertEqual(page_regions.listing(self.ws)["run"]["of"], 1)
            photo_regions._RUNS[str(self.ws.root)]["thread"].join(120)
            stopped = {"running": False, "done": 1, "of": 1, "stopped": "1 photo(s) could not be compared by their look."}
            self.assertEqual(page_regions.looks(self.ws), stopped)
            calls = tried.call_count
            self.assertEqual(page_regions.listing(self.ws)["run"], stopped, "the same photo is not tried again on every visit")
            self.assertEqual(tried.call_count, calls)
        self.take("16:00:00")
        self.assertEqual(page_regions.listing(self.ws)["run"]["of"], 2, "a new photo starts a run, which tries the old one again")
        photo_regions._RUNS[str(self.ws.root)]["thread"].join(120)
        self.assertEqual(page_regions.listing(self.ws)["looks"], {"compared": 4, "of": 4, "closed": 0})

    def test_the_tab_is_named_for_the_one_map_installed_without_the_store(self):
        from collator import page, page_regions, store

        self.assertIsNone(page.App(self.ws).state(None)["workspace"]["regions_title"], "no photo, and so no tab to name")
        with mock.patch.object(store, "sync", side_effect=AssertionError("the page waited for the store")):
            self.assertEqual(page_regions.title(self.ws), "Vehicle")
        self.install({**MAP, "title": "Car"}, "1.1.0")
        self.assertEqual(page_regions.title(self.ws), "Car", "the map of the version installed now")
        self.install({**MAP, "title": "Boat"}, name="boats")
        self.assertEqual(page_regions.title(self.ws), "Regions", "two maps, and the tab is neither's")
        packages.remove(self.ws, "boats", why="tried and not kept")
        self.assertEqual(page_regions.title(self.ws), "Car")
        with mock.patch.object(region_maps, "of", side_effect=CollatorError("a map this engine cannot read")):
            self.assertEqual(page_regions.title(self.ws), "Regions", "the page still opens")
        self.install(None, "1.2.0")
        self.assertEqual(page_regions.title(self.ws), "Regions", "its package gives no map now")
        self.install({**MAP, "title": "Car"}, "1.3.0")
        self.take("09:00:00")
        with mock.patch.object(store, "sync", side_effect=AssertionError("the page waited for the store")):
            self.assertEqual(page.App(self.ws).state(None)["workspace"]["regions_title"], "Car")
        self.install({**MAP, "title": "Van"}, "1.4.0")
        with mock.patch.object(photo_regions, "in_background", return_value={"running": False}):
            self.assertEqual(page_regions.listing(self.ws)["title"], "Van", "a page already open hears of it when the tab is read")
        self.assertIn("STATE.workspace.regions_title = d.title", page.page_html())

    def test_packages_read_from_the_log_are_the_ones_the_store_gives(self):
        def both():
            quick = packages.installed(self.ws, from_log=True)
            self.assertEqual(quick, packages.installed(self.ws))
            return [(m["id"], m["version"]) for m in quick]

        self.assertEqual(packages.installed(workspace.init(self.root / "bare", self.profile), from_log=True), [], "a log with nothing in it yet")
        self.assertEqual(both(), [("garage", "1.0.0")])
        self.install(version="1.1.0")
        self.install(None, name="boats")
        self.assertEqual(both(), [("boats", "1.0.0"), ("garage", "1.1.0")])
        packages.remove(self.ws, "boats", why="tried and not kept")
        self.take("09:00:00", view('door, as "package:boats" called it'))
        self.assertEqual(both(), [("garage", "1.1.0")], "a line that only mentions a package is not a line about one")
        with self.ws.records_log.open("ab") as log:
            log.write(b'{"manifest":{"id":"late","version":"1.0.0"},"record":"package:late"')
        self.assertEqual([m["id"] for m in packages.installed(self.ws, from_log=True)], ["garage"], "a line still being written is not read")

    def test_the_page_lists_regions_and_takes_a_persons_answers_within_its_fences(self):
        import urllib.error
        import urllib.request

        from collator import page

        held = self.take("09:00:00", view("roof"), fences=[self.marked()])
        door = self.take("10:00:00", view("left door"))
        loose = self.take("12:00:00")
        self.ws = workspace.open_workspace(self.ws.root)
        self.look(door, 0, 1, 0)
        self.look(loose, 0, 1, .05)
        server, url = page.start(page.App(self.ws))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base, _, token = url.partition("/?t=")

        def ask(path, body=None, key=token):
            data = None if body is None else json.dumps(body).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, data, {"X-Collator-Token": key, "Content-Type": "application/json"})) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.loads(e.read())

        shown = ask("/api/state")[1]["workspace"]
        self.assertEqual((shown["regions"], shown["regions_title"]), (True, "Vehicle"), "the tab has its name before it is opened")
        self.assertEqual(ask("/api/regions", key="nope")[0], 403)
        code, got = ask("/api/regions")
        self.assertEqual((code, set(got["photos"]), set(got["items"]), got["withheld"]), (200, {door, loose}, {door, loose}, 1))
        self.assertEqual((got["maps"][0]["title"], got["maps"][0]["figure"][0]["name"], got["run"]), ("Vehicle", "From above", {"running": False}))
        self.assertNotIn("words", got["items"][door])
        self.assertEqual([o["region"] for o in got["photos"][loose]["offers"]], ["door"])
        self.assertEqual(ask("/api/regions/looks")[1], {"running": False})
        got = ask("/api/regions?fenced=1")[1]
        self.assertEqual((set(got["photos"]), got["run"]["of"]), ({held, door, loose}, 1), "the photo now shown is compared in the background")
        photo_regions._RUNS[str(self.ws.root)]["thread"].join(120)
        self.assertEqual(ask("/api/regions/looks")[1], {"running": False, "done": 1, "of": 1})
        self.assertEqual(ask("/api/regions?fenced=1")[1]["looks"], {"compared": 3, "of": 3, "closed": 0})
        self.assertEqual(ask("/api/regions/place", {"ids": [loose], "region": "door", "side": "left"})[0], 200)
        self.assertEqual(self.places(loose), [("door", "left", "said")])
        self.assertEqual(ask("/api/regions/place", {"ids": [loose], "region": "door", "side": "left", "answer": "no"})[0], 200)
        self.assertEqual(self.places(loose), [])
        self.assertEqual(ask("/api/regions/place", {"ids": [loose], "region": "door", "side": "left", "answer": None})[0], 200)
        self.assertNotEqual(ask("/api/regions/place", {"ids": [held], "region": "roof"})[0], 200)
        self.assertEqual(ask("/api/regions/place", {"ids": [held], "region": "roof", "fenced": True})[0], 200)
        for body in ({"ids": loose, "region": "roof"}, {"ids": [], "region": "roof"}, {"ids": [loose], "region": 3}, {"ids": [loose], "region": "roof", "answer": "maybe"},
                     {"ids": [loose], "region": "trunk"}, {"ids": [loose]}, {"ids": [loose], "region": "roof", "side": 1}):
            self.assertNotEqual(ask("/api/regions/place", body)[0], 200, body)
        html = page.page_html()
        for part in ("regionsView", ".rg-fig", "/api/regions/place", '["regions", STATE.workspace.regions_title || "Regions"]'):
            self.assertIn(part, html)


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class AnswerRuleTests(unittest.TestCase):
    """A long made-up history of answers, checked after each against the rules written out here, apart from the code."""

    profile = RegionTests.profile
    setUp, install, take, found, say, entries = (getattr(RegionTests, name) for name in ("setUp", "install", "take", "found", "say", "entries"))
    ABOVE = {"hood": ["front"], "handle": ["door"]}
    UNDER = {"front": {"front", "hood"}, "door": {"door", "handle"}}
    SIDED = {"door", "handle", "wheel"}

    def expected(self, photo):
        """Where the rules place a photo: a person's standing words, else the model's, less what a no excludes."""
        alive = list(dict.fromkeys(photo["rows"]))
        alive = [(r, s) for r, s in alive if s or not any(r == other and side for other, side in alive)]
        out = []
        for region, side in alive or photo["drafts"]:
            refused = [s for name in (region, *self.ABOVE.get(region, [])) for s in photo["nos"].get(name, ())]
            if "" in refused or side in refused or (side is None and {"left", "right"} <= set(refused)):
                continue
            nots = sorted(set(refused)) if side is None else []
            out.append({"region": region, "side": side, "basis": "said" if alive else "label", **({"not": nots} if nots else {})})
        return out

    def apply(self, photo, region, side, said):
        """Change the photo as the rules say, and say whether anything was to be recorded."""
        nos, rows = photo["nos"], photo["rows"]
        inside = lambda row: row[0] in self.UNDER.get(region, {region}) and (side is None or row[1] == side)  # noqa: E731
        if said == "yes":
            held = [(name, s) for name in (region, *self.ABOVE.get(region, [])) for s in nos.get(name, ())]
            back = [(name, s) for name, s in held if not s or s == side]
            if side is None and {"left", "right"} <= {s for _, s in held}:
                back = held
            for name, s in back:
                nos[name].discard(s)
            covered = any(inside(row) for row in rows)
            if not covered:
                rows.append((region, side))
            return bool(back) or not covered
        gone = [row for row in rows if inside(row)]
        rows[:] = [row for row in rows if not inside(row)]
        held = (side or "") in nos.get(region, ())
        if said == "no":
            nos.setdefault(region, set()).add(side or "")
            return bool(gone) or not held
        nos.get(region, set()).discard(side or "")
        return bool(gone) or held

    def test_a_long_history_of_answers_follows_the_rules(self):
        labels = {None: [], "left door": [("door", "left")], "left door, handle": [("handle", "left")], "door": [("door", None)],
                  "front and roof": [("front", None), ("roof", None)]}
        photos = {}
        for n, (label, drafts) in enumerate(labels.items()):
            sid = self.take("10:00:00", *([view(label)] if label else []), day=f"2026-05-{n + 1:02d}")
            photos[sid] = {"label": label, "drafts": drafts, "rows": [], "nos": {}}
        chance = random.Random(20261220)
        for step in range(320):
            sid = chance.choice(list(photos))
            region = chance.choice(["door", "door", "door", "handle", "handle", "front", "hood", "roof", "wheel"])  # mostly the pair with a part
            side = chance.choice([None, "left", "right"]) if region in self.SIDED else None
            said = chance.choice(["yes", "yes", "no", "no", None])
            before, was = len(self.entries()), copy.deepcopy(photos[sid])
            got = self.say(sid, region, said, side=side)
            wrote = self.apply(photos[sid], region, side, said)
            what = f"step {step}: {said} {side} {region} for the photo labeled {photos[sid]['label']!r}"
            self.assertEqual((got["changed"], got["already"]), (int(wrote), int(not wrote)), what)
            self.assertEqual(len(self.entries()) > before, wrote, what)
            self.assertEqual(bool(got["undo"]), wrote, what)
            found = self.found()["photos"]
            for other, photo in photos.items():
                self.assertEqual(found[other]["places"], self.expected(photo), what)
            if chance.random() < .35:  # taken back as the answer says, every photo is as it was
                for back in got["undo"]:
                    self.say(back["ids"], back["region"], back["answer"], side=back["side"])
                stayed = [row for row in was["rows"] if row in photos[sid]["rows"]]
                again = [row for row in was["rows"] if row not in photos[sid]["rows"]]  # said again after what stayed, the wider first
                again.sort(key=lambda row: (len(self.ABOVE.get(row[0], [])), bool(row[1]), row[0], row[1] or ""))
                photos[sid] = {**was, "rows": stayed + again}
                found, held = self.found()["photos"], media._state(self.ws)[sid].get("elsewhere", {})
                for other, photo in photos.items():
                    self.assertEqual(found[other]["places"], self.expected(photo), what + ", taken back")
                self.assertEqual({name: set(nos) for name, nos in held.items() if nos}, {name: nos for name, nos in was["nos"].items() if nos}, what + ", taken back")


class CourtRegionTests(RegionTests):
    profile = "court-matter"


if __name__ == "__main__":
    unittest.main()
