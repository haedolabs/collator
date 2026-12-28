"""Reading where a picture was taken from the picture: invented pictures, a made-up map, and a stand-in for the model."""
import contextlib
import json
import random
import sys
import unittest
from unittest.mock import patch

from collator import CollatorError, clip_stills, local_batch, media, photo_regions, photo_seen, photo_sites, region_maps, sources, visual_labels, workspace
from extractors import visual
import test_photo_regions
import test_photo_sites
from test_clip_stills import FILMED, film, scene
from test_media import Model
from test_photo_regions import MAP, PARTS, view

Garage = test_photo_regions.RegionTests.__dict__
CHART = region_maps.Map(PARTS, {"side": "which side"})


class Reader:
    """Answers each picture with the next of `answers`, or the last one again, and keeps what it was asked. A second look
    is answered with `second`, and kept in `twice`; the question of a loose item with `item`, and kept in `items`."""
    refused = None

    def __init__(self, *answers, second=None):
        self.answers, self.asked, self.twice, self.items = list(answers), [], [], []
        self.second = second or looks("unknown", 0)
        self.item = {"shows": "a panel", "lies_on": "the car", "is": "place", "sure": 95}

    def __call__(self, url, payload=None, **more):
        if payload is None:
            return {"data": [{"id": "reader", "type": "vlm", "state": "loaded"}]}
        asked = payload["response_format"]["json_schema"]["schema"]["properties"]
        if "is" in asked:
            self.items.append(payload)
            return {"choices": [{"message": {"content": json.dumps(self.item)}}]}
        if "surface" in asked.get("of", {}).get("enum", ()):
            self.twice.append(payload)
            if isinstance(self.second, Exception):
                raise self.second
            return {"choices": [{"message": {"content": json.dumps(self.second)}}]}
        self.asked.append(payload)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return {"choices": [{"message": {"content": answer if isinstance(answer, str) else json.dumps(answer)}}]}


def says(region, sure=97, side=None):
    return {"shows": "a panel", "of": "subject", "region": region, "side": side, "sure": sure}


def looks(region, sure=97, of="surface"):
    return {"shows": "a panel", "of": of, "region": region, "sure": sure}


def whole(*kept):
    """The map with these regions kept whole: a picture does not tell their parts apart."""
    return {**PARTS, "regions": [{**region, **({"narrow": False} if region["id"] in kept else {})} for region in PARTS["regions"]]}


class AskTests(unittest.TestCase):
    def ask(self, answer):
        found = photo_seen.ask(visual_labels.Labeler("http://localhost:1", "reader", Reader(answer)), "aGk=", CHART)
        self.assertEqual(found.pop("named"), found["region"], "it was not asked about a part")
        return found

    def test_an_answer_is_a_region_of_the_map_or_none(self):
        self.assertEqual(self.ask(says("hood", 92)), {"region": "hood", "side": None, "sure": .92, "of": "subject"})
        self.assertEqual(self.ask(says("handle", 70, "left")), {"region": "handle", "side": "left", "sure": .7, "of": "subject"})
        self.assertEqual(self.ask(says("hood", 90, "left"))["side"], None, "the hood has no side")
        self.assertEqual(self.ask(says("handle", 90, "upper"))["side"], None)
        self.assertEqual(self.ask(says("unknown", 95)), {"region": None, "side": None, "sure": 0.0, "of": "subject"})
        self.assertEqual(self.ask(says("moon", 95))["region"], None)
        self.assertEqual(self.ask(says("Hood", 95))["region"], "hood", "by its name, where the form was not kept to")
        self.assertEqual(self.ask({**says("hood"), "sure": 400})["sure"], 1.0)
        self.assertEqual(self.ask({**says("hood"), "sure": None})["sure"], 0.0)
        for broken in ("no", {"region": None}, []):
            with self.assertRaises(CollatorError):
                self.ask(broken)

    def test_a_picture_of_a_loose_thing_is_not_placed_where_it_lies(self):
        for of, kept in (("thing", "thing"), ("other", "other"), ("nonsense", "subject")):
            self.assertEqual(self.ask({**says("hood", 97), "of": of}), {"region": None, "side": None, "sure": 0.0, "of": kept})

    def test_the_parts_of_a_region_are_asked_about_in_turn(self):
        def ask(*answers):
            reader = Reader(*answers)
            return photo_seen.ask(visual_labels.Labeler("http://localhost:1", "reader", reader), "aGk=", CHART), len(reader.asked)

        part = {"shows": "a panel", "region": "front", "sure": 97}
        self.assertEqual(ask(says("car"), part, {**part, "region": "hood"}), ({"region": "hood", "side": None, "sure": .97, "of": "subject", "named": "car"}, 3))
        self.assertEqual(ask(says("front"), {**part, "region": "all"}), ({"region": "front", "side": None, "sure": .97, "of": "subject", "named": "front"}, 2))
        self.assertEqual(ask(says("front"), {**part, "region": "hood", "sure": 80}), ({"region": "front", "side": None, "sure": .97, "of": "subject", "named": "front"}, 2),
                         "a part it is not sure of leaves the wider region")
        self.assertEqual(ask(says("front"), {**part, "region": "roof"})[0]["region"], "front", "the roof is no part of the front")
        self.assertEqual(ask(says("front", 80)), ({"region": "front", "side": None, "sure": .8, "of": "subject", "named": "front"}, 1), "nor is one asked for where the region is in doubt")
        text, form = photo_seen._question(CHART, "front")
        self.assertIn("in this region: Front.", text)
        self.assertIn("\nhood: Hood\nlamp: Lamp *\n", text)
        self.assertEqual(form["json_schema"]["schema"]["properties"]["region"]["enum"], ["hood", "lamp", "all"])

    def test_a_part_stands_only_where_it_is_borne_out(self):
        faces = region_maps.Map({"regions": [{"id": "car", "name": "Car"}, {"id": "roof", "name": "Roof", "within": "car"}, {"id": "door", "name": "Door", "within": "car"},
                                             *({"id": f"door_{face}", "name": f"{face.capitalize()} of door", "within": "door"} for face in ("top", "back", "side", "front"))]})

        def ask(*answers, within="door", chart=faces):
            reader = Reader(*answers)
            found = photo_seen.ask_part(visual_labels.Labeler("http://localhost:1", "reader", reader), "aGk=", chart, within)
            return found["region"], found["borne_out"], len(reader.asked)

        def camera(where):
            return {"shows": "a hinge", "from": where}

        self.assertEqual(ask(says("hood"), says("hood"), within="front", chart=CHART), ("hood", True, 2))
        self.assertEqual(ask(says("hood"), says("lamp"), within="front", chart=CHART), ("hood", False, 2))
        self.assertEqual(ask(says("hood"), says("hood", 70), within="front", chart=CHART), ("hood", False, 2))
        self.assertEqual(ask(says("hood", 70), within="front", chart=CHART), ("hood", False, 1), "nothing is borne out that is in doubt")
        self.assertEqual(ask(says("roof"), within="front", chart=CHART), (None, False, 1))
        for part, where, stands in (("back", "behind", True), ("back", "above", False), ("side", "side", True), ("front", "front", True), ("front", "unclear", False)):
            self.assertEqual(ask(says(f"door_{part}"), camera(where)), (f"door_{part}", stands, 2), (part, where))
        self.assertEqual(ask(says("door_top"), camera("above")), ("door_top", False, 1), "a top is only offered")
        self.assertEqual(ask(says("door"), says("door"), says("door_back"), camera("behind"), within="car"), ("door_back", True, 4))
        self.assertEqual(ask(says("door"), says("door"), says("door_top"), within="car"), ("door", True, 3), "the part that stood is kept")
        with self.assertRaises(CollatorError):
            ask(says("door_back"), "no")
        kept = region_maps.Map(whole("door"), {"side": "which side"})
        self.assertEqual(ask(says("door"), says("door"), says("handle"), says("handle"), within="car", chart=kept), ("door", True, 2), "a region the map keeps whole is not narrowed further")

    def test_a_second_look_is_asked_in_other_words_with_the_regions_turned_about(self):
        reader = Reader(says("roof"), second=looks("hood", 95))
        labeler = visual_labels.Labeler("http://localhost:1", "reader", reader)
        self.assertEqual(photo_seen.second(labeler, "aGk=", CHART), {"region": "hood", "side": None, "sure": .95, "of": "surface"})
        text = reader.twice[0]["messages"][0]["content"][0]["text"]
        self.assertIn("\ncar: Car\n  roof: Roof\n  door: Door\n    sill: Sill\n    handle: Handle\n  front: Front\n    lamp: Lamp\n    hood: Hood\n", text)
        reader.second = looks("hood", 95, "thing")
        self.assertEqual(photo_seen.second(labeler, "aGk=", CHART), {"region": None, "side": None, "sure": 0.0, "of": "thing"})
        reader.second = looks("hood", 95, "nonsense")
        with self.assertRaises(CollatorError):
            photo_seen.second(labeler, "aGk=", CHART)

    def test_two_looks_agree_where_one_names_what_holds_the_other(self):
        def agrees(region, named, of="surface"):
            return photo_regions.borne_out(CHART, [region], {"region": named, "of": of})

        self.assertEqual((agrees("hood", "hood"), agrees("hood", "front"), agrees("front", "hood")), (["hood"], ["hood"], ["front"]))
        self.assertEqual((agrees("hood", "lamp"), agrees("hood", "roof"), agrees("hood", "car"), agrees("hood", None)), ([], [], [], []))
        self.assertEqual(agrees("hood", "hood", "thing"), [])

    def test_the_question_gives_every_region_under_the_one_it_is_in(self):
        text, form = photo_seen._question(CHART)
        self.assertIn("car: Car\n  front: Front\n    hood: Hood\n    lamp: Lamp *\n  door: Door *\n    handle: Handle *", text)
        self.assertIn("(left or right)", text)
        schema = form["json_schema"]["schema"]
        self.assertEqual(schema["properties"]["region"]["enum"], [*CHART.regions, "unknown"])
        plain = region_maps.Map({"regions": [{"id": "hood", "name": "Hood"}, {"id": "roof", "name": "Roof"}]})
        text, form = photo_seen._question(plain)
        self.assertNotIn("(left", text)
        self.assertNotIn('"side"', text)
        self.assertNotIn("side", form["json_schema"]["schema"]["properties"])


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class SeenTests(unittest.TestCase):
    profile = "research-archive"
    setUp, install, take, close, found, places, say = (Garage[name] for name in ("setUp", "install", "take", "close", "found", "places", "say"))

    def ready(self):
        self.install(PARTS, "2.0.0")

    def read(self, *answers, **more):
        self.reader = Reader(*answers)
        return photo_seen.read(self.ws, transport=self.reader, workers=1, **more)

    def test_a_reading_places_a_photo_below_its_labels_and_above_the_time(self):
        self.ready()
        labeled = self.take("10:00:00", view("roof"))
        between = self.take("10:00:10")
        alone = self.take("12:00:00")
        self.assertEqual(self.places(between), [("roof", None, "near")])
        got = self.read(says("hood"), says("left handle", 97, "left"))
        self.assertEqual((got["read"], got["placed"], got["errors"], got["closed"], len(self.reader.asked), len(self.reader.twice)), (3, 2, [], 0, 2, 1))
        self.assertEqual(self.places(labeled), [("roof", None, "label")])
        self.assertEqual({tuple(self.places(sid)) for sid in (between, alone)}, {(("hood", None, "seen"),), (("handle", None, "seen"),)},
                         "a side read from a picture is not taken")
        counts = self.found()["maps"][0]["counts"]
        self.assertEqual((counts["placed"], counts["seen"], counts["loose"]), (3, 2, 0))
        outline = photo_regions.outline(self.found(), media._state(self.ws))[0]
        self.assertEqual((outline["seen"], outline["placed"]), (2, 3))
        self.assertEqual(self.found(seen=False)["maps"][0]["counts"]["seen"], 0)

    def test_a_label_of_a_region_with_parts_is_narrowed_to_the_part_the_picture_shows(self):
        self.ready()
        front, door = self.take("10:00:00", view("front")), self.take("12:00:00", view("left door"))
        beside = self.take("10:00:10")
        for at, region in (("14:00:00", "roof"), ("15:00:00", "car"), ("16:00:00", "hood and roof")):
            self.take(at, view(region))
        got = self.read(says("hood"), ids=[front])
        self.assertEqual((got["read"], got["placed"], got["narrowed"], got["errors"], len(self.reader.asked)), (1, 0, 1, [], 2))
        first, again = (asked["messages"][0]["content"][0]["text"] for asked in self.reader.asked)
        self.assertIn("in this region: Front.", first)
        self.assertIn("\nhood: Hood\nlamp: Lamp *\n", first)
        self.assertIn("\nlamp: Lamp *\nhood: Hood\n", again, "asked again with the parts turned about")
        card = self.found()["photos"][front]
        self.assertEqual(card["places"], [{"region": "hood", "side": None, "basis": "label", "narrowed": {"basis": "seen", "from": "front", "sure": .97}}])
        self.assertEqual(self.places(beside), [("front", None, "near")], "the part is that picture's alone")
        self.read(says("handle"), ids=[door])
        self.assertEqual(self.places(door), [("handle", "left", "label")], "with the label's side")
        self.assertEqual(self.places(front, seen=False), [("front", None, "label")])
        counts = self.found()["maps"][0]["counts"]
        self.assertEqual((counts["narrowed"], counts["placed"], counts["seen"], counts["offered"]), (2, 6, 0, 0))
        outline = photo_regions.outline(self.found(), media._state(self.ws))[0]
        self.assertEqual((outline["narrowed"], outline["placed"]), (2, 6))
        self.assertIn("hood", [row["region"] for row in outline["regions"]])
        got = self.read(says("hood"))
        self.assertEqual((got["read"], got["narrowed"], len(self.reader.asked)), (3, 0, 1), "only the unplaced photo is asked where it is: a region with no parts, the whole subject, and two regions are not")

    def test_an_unsure_part_is_offered_and_a_no_for_a_part_leaves_the_region(self):
        self.ready()
        sid = self.take("10:00:00", view("front"))
        self.read(says("hood", 80))
        card = self.found()["photos"][sid]
        self.assertEqual((card["places"], card["offers"]), ([{"region": "front", "side": None, "basis": "label"}], [{"region": "hood", "side": None, "sure": .8}]))
        self.assertEqual(self.found()["maps"][0]["counts"]["offered"], 0, "it has a place")
        self.assertEqual(self.read(says("hood"), says("lamp"), model="other")["narrowed"], 0)
        card = self.found()["photos"][sid]
        self.assertEqual((card["places"][0]["region"], [(o["region"], o["sure"]) for o in card["offers"]]), ("front", [("hood", .97)]), "sure, and not borne out")
        self.read(says("lamp"), model="another")
        self.assertEqual(self.places(sid), [("lamp", None, "label")], "the label gave no side")
        self.say(sid, "lamp", "no")
        self.assertEqual(self.places(sid), [("front", None, "label")])
        self.say(sid, "front")
        self.assertEqual(self.places(sid), [("front", None, "said")])
        self.assertEqual((self.read(says("hood"), model="third")["read"], self.reader.asked), (0, []), "what a person said is not asked about")

    def test_a_reading_within_no_part_or_outside_the_region_leaves_the_label(self):
        self.ready()
        for n, answer in enumerate((says("all"), says("roof"), says("front"))):
            sid = self.take(f"1{n}:00:00", view("front"))
            self.assertEqual((self.read(answer)["read"], self.read(answer)["read"]), (1, 0))
            card = self.found()["photos"][sid]
            self.assertEqual((card["places"], card.get("offers")), ([{"region": "front", "side": None, "basis": "label"}], None))

    def test_the_stills_of_a_clip_agree_on_a_part_or_leave_it_wide(self):
        self.ready()
        sid = self.take("10:00:00", view("front"))
        metas = photo_regions.visible(self.ws)[0]

        def placed(*some):
            read = {f"{sid}#frame:{n}": {"region": region, "side": None, "sure": sure, "borne_out": sure >= .9, "model": "m"} for n, (region, sure) in enumerate(some)}
            with patch.object(photo_seen, "on_file", side_effect=lambda ws, metas, state=None, within=None: read if within else {}):
                card = photo_regions.index(self.ws, metas)["photos"][sid]
            return card["places"][0]["region"], [o["region"] for o in card.get("offers", [])]

        self.assertEqual(placed(("hood", .95), ("hood", .97)), ("hood", []))
        self.assertEqual(placed(("hood", .95), ("lamp", .97)), ("front", []))
        self.assertEqual(placed(("hood", .95), ("lamp", .7)), ("hood", []))
        self.assertEqual(placed(("hood", .8), (None, 0.0)), ("front", ["hood"]))
        self.assertEqual(placed(("hood", .8), ("lamp", .8)), ("front", []))

    def test_a_photo_taken_beside_one_that_was_read_shares_its_place(self):
        self.ready()
        one, two = self.take("10:00:00"), self.take("10:00:10")
        self.reader = Reader(says("hood"), says("unknown", 0), second=looks("front"))
        photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.assertEqual(sorted(self.places(sid)[0] for sid in (one, two)), [("hood", None, "near"), ("hood", None, "seen")])

    def test_an_unsure_reading_only_offers(self):
        self.ready()
        sid = self.take("10:00:00")
        self.read(says("hood", 100 * photo_regions.SEEN_SURE - 1))
        card = self.found()["photos"][sid]
        self.assertEqual((card["places"], [(o["region"], o["side"]) for o in card["offers"]]), ([], [("hood", None)]))
        self.assertEqual(self.found()["groups"][0]["offer"], {"region": "hood", "side": None, "photos": 1})
        self.say(sid, "front", "no")
        self.assertNotIn("offers", self.found()["photos"][sid])
        low = self.take("12:00:00")
        self.read(says("hood", 100 * photo_regions.SEEN_OFFER - 1))
        self.assertNotIn("offers", self.found()["photos"][low])

    def test_a_reading_of_the_whole_subject_says_nothing(self):
        self.ready()
        sid = self.take("10:00:00")
        self.read(says("car", 99))
        self.assertEqual(self.places(sid), [])

    def test_a_photo_the_first_look_places_is_looked_at_once(self):
        self.ready()
        one, clip = self.take("10:00:00"), self.take("12:00:00")
        self.read(says("hood"), ids=[one])
        self.assertEqual((len(self.reader.asked), self.reader.twice), (1, []))
        self.read(says("hood", 70), ids=[clip])
        self.assertEqual((len(self.reader.asked), len(self.reader.twice)), (1, 1))
        self.assertEqual(self.read(says("roof"))["read"], 0, "and never a third time")

    def test_two_looks_that_agree_only_offer_a_region(self):
        self.ready()
        for n, (first, second, offers) in enumerate((
                (says("hood", 50), looks("hood"), [("hood", .5, True)]), (says("hood", 50), looks("front"), [("hood", .5, True)]),
                (says("front", 60), looks("hood"), [("front", .6, True)]), (says("hood", 60), looks("roof"), [("hood", .6, None)]),
                (says("hood", 50), looks("hood", 80), []), (says("hood", 40), looks("hood"), []),
                (says("hood", 60), looks("car"), [("hood", .6, None)]), (says("hood", 60), looks("hood", 97, "thing"), []))):
            sid = self.take(f"{n + 1:02d}:00:00")
            self.reader = Reader(first, second=second)
            got = photo_seen.read(self.ws, [sid], transport=self.reader, workers=1)
            self.assertEqual((self.places(sid), got["placed"], got["errors"]), ([], 0, []), (first, second))
            self.assertEqual([(o["region"], o["sure"], o.get("twice")) for o in self.found()["photos"][sid].get("offers", [])], offers, (first, second))

    def test_a_no_stands_before_what_two_looks_say(self):
        self.ready()
        sid = self.take("10:00:00")
        self.reader = Reader(says("hood", 60), second=looks("hood"))
        photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.say(sid, "front", "no")
        self.assertNotIn("offers", self.found()["photos"][sid])

    def test_a_photo_of_a_loose_thing_is_said_to_be_one_and_offered_nothing(self):
        self.ready()
        look = Garage["look"]
        labeled, loose, other = self.take("10:00:00", view("roof")), self.take("12:00:00"), self.take("14:00:00")
        for n, sid in enumerate((labeled, loose, other)):
            look(self, sid, 1.0, n / 100)
        self.assertEqual([o["region"] for o in self.found()["photos"][loose]["offers"]], ["roof"])
        self.reader = Reader(says("hood", 70), second=looks("roof", 95, "thing"))
        photo_seen.read(self.ws, [loose], transport=self.reader, workers=1)
        found = self.found()
        self.assertEqual((found["photos"][loose]["of"], found["photos"][loose].get("offers")), ("thing", None))
        self.assertNotIn("of", found["photos"][other])
        self.assertEqual(found["maps"][0]["counts"]["not_of_it"], 1)
        self.assertEqual(photo_regions.outline(found, media._state(self.ws))[0]["not_of_it"], 1)
        self.say(loose, "hood")
        self.assertNotIn("of", self.found()["photos"][loose], "a person's word stands before it")

    def test_a_labeled_photo_of_a_loose_thing_is_set_apart_where_both_looks_say_so(self):
        self.ready()
        thing, surface = {**says("roof"), "of": "thing"}, looks("roof")
        for n, (label, first, second, stands, asked) in enumerate((
                ("roof", thing, looks("roof", 95, "thing"), False, (1, 1)), ("roof", says("roof"), looks("roof", 95, "thing"), True, (1, 1)),
                ("roof", thing, surface, True, (0, 1)), ("roof", thing, looks("roof", 95, "other"), True, (0, 1)))):
            sid, beside = self.take(f"{n + 1:02d}:00:00", view(label)), self.take(f"{n + 1:02d}:00:10")
            self.reader = Reader(first, second=second)
            self.assertIn(sid, self.found()["unchecked"])
            got = photo_seen.read(self.ws, [sid], transport=self.reader, workers=1)
            self.assertEqual((got["read"], got["errors"], (len(self.reader.asked), len(self.reader.twice))), (1, [], asked), (first, second))
            self.assertNotIn(sid, self.found()["unchecked"])
            card = self.found()["photos"][sid]
            self.assertEqual((bool(card["places"]), card["apart"], card.get("of")), (stands, None if stands else "thing", None if stands else "thing"), (first, second))
            self.assertEqual(bool(self.places(beside)), stands, "what is set apart lends its label to none")
            self.assertEqual(photo_seen.read(self.ws, [sid], transport=self.reader, workers=1)["read"], 0)
        first = next(sid for sid, card in self.found()["photos"].items() if card.get("of") == "thing")
        self.say(first, "roof")
        self.assertEqual((self.places(first), self.found()["photos"][first]["apart"]), ([("roof", None, "said")], None))

    def test_a_loose_item_the_second_look_takes_for_the_surface_is_asked_about_alone(self):
        self.ready()
        for n, (second, said, sure, of, asked) in enumerate(((looks("hood"), "item", 95, "thing", 1), (looks("hood"), "item", 80, None, 1),
                                                           (looks("hood"), "place", 95, None, 1), (looks("hood"), "none", 95, None, 1),
                                                           (looks("hood", 97, "other"), "item", 95, "other", 0))):
            sid = self.take(f"{n + 1:02d}:00:00")
            self.reader = Reader(says("hood", 60), second=second)
            self.reader.item = {**self.reader.item, "is": said, "sure": sure}
            got = photo_seen.read(self.ws, [sid], transport=self.reader, workers=1)
            card = self.found()["photos"][sid]
            self.assertEqual((card.get("of"), bool(card.get("offers")), len(self.reader.items), got["errors"]), (of, of is None, asked, []), (said, sure))
            self.assertEqual(photo_seen.read(self.ws, [sid], transport=self.reader, workers=1)["read"], 0)
        self.reader = Reader(says("hood"))
        self.take("20:00:00")
        photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.assertEqual(self.reader.items, [], "a photo the first look places is asked nothing more")

    def test_a_label_its_part_bears_out_is_not_looked_at_for_a_thing(self):
        self.ready()
        borne, not_borne = self.take("10:00:00", view("front")), self.take("12:00:00", view("front"))
        self.assertEqual(self.found()["unchecked"], [], "its part is asked about first")
        self.reader = Reader(says("hood"), second=looks("front"))
        photo_seen.read(self.ws, [borne], transport=self.reader, workers=1)
        self.assertEqual((self.places(borne)[0][0], self.reader.twice), ("hood", []))
        self.reader = Reader({**says("all", 0)}, second=looks("front"))
        photo_seen.read(self.ws, [not_borne], transport=self.reader, workers=1)
        self.assertEqual((self.places(not_borne)[0][0], len(self.reader.twice)), ("front", 1))
        self.assertEqual(self.found()["unchecked"], [])

    def test_a_second_look_that_fails_leaves_the_first_and_is_asked_for_again(self):
        self.ready()
        sid = self.take("10:00:00")
        self.reader = Reader(says("hood", 70), second=CollatorError("The model stopped."))
        got = photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.assertEqual((got["read"], [e["reason"] for e in got["errors"]]), (0, ["The model stopped."]))
        self.assertEqual([o["region"] for o in self.found()["photos"][sid]["offers"]], ["hood"])
        self.reader = Reader(says("roof"), second=looks("hood"))
        photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.assertEqual((self.reader.asked, len(self.reader.twice)), ([], 1))
        self.assertTrue(self.found()["photos"][sid]["offers"][0]["twice"])

    def test_a_view_is_counted_as_asked_once_a_question_of_it_went_out(self):
        self.ready()
        self.take("10:00:00")

        def counted(transport, *patched, model=None):
            with contextlib.ExitStack() as stack:
                for one in patched:
                    stack.enter_context(one)
                got = photo_seen.read(self.ws, transport=transport, workers=1, model=model)
            self.assertEqual((got["asked"] + got["unasked"], got["waits"]), (1, 0))
            return len(got["errors"]), got["asked"], got["answered"]

        self.reader = Reader(says("hood"))
        self.assertEqual(counted(self.reader, patch.object(visual_labels.Labeler, "choose", side_effect=CollatorError("No vision model is loaded."))), (1, 0, 0))
        self.assertEqual(counted(self.reader, patch.object(visual, "view", side_effect=CollatorError("It cannot be cut."))), (1, 0, 0))
        self.assertEqual(self.reader.asked, [])
        no_hub = local_batch.LocalOnly(self.ws.root, "read", self.reader, CollatorError)
        self.assertEqual(counted(no_hub, patch.dict("os.environ", {"COLLATOR_LLM_URL": "http://localhost:1/other"}), model="reader"), (1, 0, 0))
        self.assertEqual(no_hub.sent, 0)
        self.assertEqual(counted(Reader(says("hood", 70), second=CollatorError("The model stopped."))), (1, 1, 0), "one of its questions was answered")

    def test_views_of_a_batch_the_hub_did_not_take_are_not_counted_as_asked(self):
        self.ready()
        self.take("10:00:00")
        reader, why = Reader(says("hood")), [f"{local_batch.REFUSED}the hub did not take the batch (HTTP 400).", "The hub gave no answer in 30 minutes."]
        for said, asked in zip(why, (0, 1)):
            sender = local_batch.LocalOnly(self.ws.root, "read", lambda url, payload=None: {"hub": "local-models", **reader(url)}, CollatorError)
            with patch.object(local_batch, "sender", return_value=sender), patch.object(sender, "_run", return_value=said), patch.object(local_batch, "GATHER", .01):
                got = photo_seen.read(self.ws)
            self.assertEqual((got["asked"], got["unasked"], got["waits"], got["why"], got["errors"]), (asked, 1 - asked, 1, said, []))

    def test_a_view_that_cannot_be_opened_is_not_counted_as_asked(self):
        self.ready()
        self.take("10:00:00")
        with patch.object(media._Originals, "get", side_effect=OSError("It cannot be opened.")):
            got = self.read(says("hood"))
        self.assertEqual((len(got["errors"]), got["asked"], got["answered"], got["unasked"], got["waits"], got["why"], self.reader.asked), (1, 0, 0, 1, 0, None, []))
        self.reader = Reader(CollatorError("No answer."))
        got = photo_seen.read(self.ws, transport=self.reader, workers=1)
        self.assertEqual((len(got["errors"]), got["asked"], got["unasked"]), (1, 1, 0))

    def test_a_reading_on_file_goes_no_further_than_the_map_lets_one_now(self):
        self.ready()
        part = {"shows": "a panel", "region": "handle", "sure": 97}
        narrowed, named, old, unsure = self.take("08:00:00"), self.take("10:00:00"), self.take("12:00:00"), self.take("14:00:00")
        labeled = self.take("16:00:00", view("left door"))
        self.read(says("door"), part, ids=[narrowed])
        for sid in (named, old):
            self.read(says("handle"), ids=[sid])
        self.read(says("handle", 70), ids=[unsure])
        self.read(says("handle"), ids=[labeled])
        path = photo_seen._place(self.ws, sources.load_meta(self.ws, old), None, photo_seen._charts(self.ws, media._state(self.ws))[old][1])
        path.write_text(json.dumps({key: value for key, value in json.loads(path.read_text()).items() if key != "named"}))
        self.assertEqual([self.places(sid)[0][0] for sid in (narrowed, named, old, labeled)], ["handle"] * 4)
        self.install(whole("door"), "2.1.0")
        self.assertEqual([self.places(sid) for sid in (narrowed, named, old, labeled)],
                         [[("door", None, "seen")], [("handle", None, "seen")], [("door", None, "seen")], [("door", "left", "label")]],
                         "one named outright stands, and one that does not say is taken for narrowed")
        self.assertEqual(self.found()["photos"][unsure]["offers"][0]["region"], "handle", "a region in doubt was never narrowed")
        self.read(says("roof"), ids=[narrowed, named, old])
        self.assertEqual(self.reader.asked, [], "and none is asked again")

    def test_a_part_read_past_a_region_the_map_keeps_whole_now_stands_at_that_region(self):
        chart = region_maps.Map(whole("door"), {"side": "which side"})
        read = {"region": "handle", "side": "left", "sure": .97, "borne_out": True, "within": "car"}
        self.assertEqual(photo_seen._as_far(chart, read), {**read, "region": "door", "side": None})
        self.assertEqual(photo_seen._as_far(CHART, read), read)

    def test_a_reading_of_the_whole_subject_is_not_counted_as_placed(self):
        self.ready()
        sid = self.take("10:00:00")
        got = self.read(says("car", 100), says("all"))
        self.assertEqual((self.places(sid), got["read"], got["placed"]), ([], 1, 0))

    def test_a_reading_of_a_region_a_person_refused_is_not_counted_as_placed(self):
        self.ready()
        for hour, refused in ((10, "roof"), (12, "front")):
            sid = self.take(f"{hour}:00:00")
            self.say(sid, refused, "no")
            got = self.read(says("roof" if refused == "roof" else "hood", 100))
            self.assertEqual((self.places(sid), got["read"], got["placed"]), ([], 1, 0), refused)

    def test_a_part_that_does_not_stand_is_not_counted_as_narrowed(self):
        self.ready()
        refused, own = self.take("10:00:00", view("front")), self.take("12:00:00", view("front"))
        self.say(refused, "hood", "no")
        for sid, answer in ((refused, "hood"), (own, "front")):
            got = self.read(says(answer, 100), ids=[sid])
            self.assertEqual((self.places(sid), got["read"], got["narrowed"]), ([("front", None, "label")], 1, 0), answer)

    @contextlib.contextmanager
    def two_views(self, sid):
        """One capture read by two views, as a clip is by two stills."""
        two = {sid: [(sid + "#image", None), (sid + "#frame:5", 5)]}
        with patch.object(photo_seen, "_views", side_effect=lambda ws, metas, state: {k: v for k, v in two.items() if k in metas}), \
                patch.object(clip_stills, "image", side_effect=lambda ws, sid, meta, at, originals: originals.get(sid, meta)):
            yield

    def test_views_of_one_capture_that_name_different_parts_are_not_counted_as_narrowed(self):
        self.ready()
        sid = self.take("10:00:00", view("front"))
        with self.two_views(sid):
            got = self.read(says("hood"), says("hood"), says("lamp"), says("lamp"))
            self.assertEqual((self.places(sid), got["read"], got["narrowed"], got["errors"]), ([("front", None, "label")], 2, 0, []))

    def test_two_sides_read_and_one_refused_leave_the_region_both_give(self):
        self.ready()
        sid = self.take("10:00:00")
        with self.two_views(sid):
            got = self.read(says("handle", side="left"), says("handle", side="right"),
                            progress=lambda done, of: done == of and self.say(sid, "right handle", "no"))
            self.assertEqual(self.found()["photos"][sid]["places"], [{"region": "handle", "side": None, "basis": "seen", "not": ["right"]}])
            self.assertEqual((got["read"], got["placed"]), (2, 2), "no side is read from a picture, so each gives the region alone")

    def test_a_resumed_run_that_reads_another_part_a_person_refused_narrows_nothing(self):
        self.ready()
        sid = self.take("10:00:00", view("front"))
        with self.two_views(sid):
            got = self.read(says("lamp"), says("lamp"), CollatorError("stop"))
            self.assertEqual((self.places(sid), got["narrowed"], len(got["errors"])), ([("lamp", None, "label")], 1, 1))
            self.say(sid, "hood", "no")
            got = self.read(says("hood", 100))
            self.assertEqual((got["read"], got["narrowed"]), (1, 0))

    def test_a_reading_counts_only_where_the_part_that_stands_is_the_one_it_gives(self):
        latch = {"id": "latch", "name": "Latch", "within": "handle", "sided": True}
        self.install({**PARTS, "regions": [*PARTS["regions"], latch]}, "2.0.0")
        sid = self.take("10:00:00", view("left door"))
        with self.two_views(sid):
            got = self.read(says("handle"), says("handle"), says("all"), CollatorError("stop"))
            self.assertEqual((self.places(sid), got["narrowed"], len(got["errors"])), ([("handle", "left", "label")], 1, 1))
            self.say(sid, "latch", "no")
            got = self.read(says("latch"))
            self.assertEqual((self.places(sid), got["read"], got["narrowed"]), ([("handle", "left", "label")], 1, 0), "the handle stands by the first run's reading")

    def test_a_narrowed_part_stands_on_the_side_its_label_gives(self):
        self.ready()
        for hour, refused, places, narrowed in ((10, "left handle", [("door", "left", "label")], 0), (12, "right handle", [("handle", "left", "label")], 1)):
            sid = self.take(f"{hour}:00:00", view("left door"))
            self.say(sid, refused, "no")
            got = self.read(says("handle", side="right"), ids=[sid])
            self.assertEqual((self.places(sid), got["read"], got["narrowed"]), (places, 1, narrowed), refused)

    def test_a_resumed_run_counts_as_placed_only_what_its_own_reading_gives(self):
        self.ready()
        for hour, answer, placed in ((10, "hood", 1), (12, "roof", 0)):
            sid = self.take(f"{hour}:00:00")
            with self.two_views(sid):
                got = self.read(says("hood"), CollatorError("stop"), ids=[sid])
                self.assertEqual((self.places(sid), got["placed"], len(got["errors"])), ([("hood", None, "seen")], 1, 1))
                self.say(sid, "roof", "no")
                got = self.read(says(answer), ids=[sid])
                self.assertEqual((self.places(sid), got["read"], got["placed"]), ([("hood", None, "seen")], 1, placed), answer)

    def test_a_no_given_while_the_model_reads_is_heeded_in_the_count(self):
        self.ready()
        sid = self.take("10:00:00")
        got = self.read(says("hood"), progress=lambda done, of: self.say(sid, "hood", "no"))
        self.assertEqual((self.places(sid), got["read"], got["placed"]), ([], 1, 0))

    def test_a_persons_word_settles_it(self):
        self.ready()
        sid = self.take("10:00:00")
        self.read(says("hood"))
        self.say(sid, "hood", "no")
        self.assertEqual(self.places(sid), [])
        self.say(sid, "roof")
        self.assertEqual(self.places(sid), [("roof", None, "said")])

    def test_a_view_is_asked_once_and_again_of_another_model(self):
        self.ready()
        one, two = self.take("10:00:00"), self.take("12:00:00")
        got = self.read(says("unknown", 0), CollatorError("The model stopped."))
        self.assertEqual((got["read"], got["placed"], [e["reason"] for e in got["errors"]]), (1, 0, ["The model stopped."]))
        metas = photo_regions.visible(self.ws)[0]
        self.assertEqual([v["region"] for v in photo_seen.on_file(self.ws, metas).values()], [None])
        self.assertEqual((self.read(says("hood"))["read"], self.read(says("hood"))["read"]), (1, 0))
        self.assertEqual(self.read(says("roof"), model="another")["read"], 2)
        self.assertEqual({tuple(self.places(sid)) for sid in (one, two)}, {(("roof", None, "seen"),)})
        self.install({**PARTS, "regions": PARTS["regions"] + [{"id": "tail", "name": "Tail", "within": "car"}]}, "2.1.0")
        self.assertEqual(photo_seen.on_file(self.ws, metas), {}, "another map is another question")

    def test_microscope_images_and_material_are_not_asked_about(self):
        self.install({**PARTS, "apart": MAP["apart"]}, "2.0.0")
        self.close("10:00:00")
        self.take("12:00:00", view("removed part"))
        self.assertEqual((self.read(says("hood"))["read"], self.reader.asked), (0, []))

    def test_photos_whose_package_has_no_map_are_not_asked_about(self):
        self.take("10:00:00", package=None)
        self.assertEqual((self.read(says("hood"))["read"], self.reader.asked), (0, []))

    def test_a_closed_photo_is_counted_and_never_sent(self):
        self.ready()
        workspace.set_fence_policy(self.ws.root, "health", ["local", "ai"])
        self.ws = workspace.open_workspace(self.ws.root)
        shut = self.take("10:00:00", fences=["health"])
        self.take("12:00:00")
        got = self.read(says("hood"))
        self.assertEqual((got["read"], got["closed"], len(self.reader.asked)), (1, 1, 1))
        self.assertNotIn(shut + "#image", photo_seen.on_file(self.ws, photo_regions.visible(self.ws)[0]))

    def test_a_closed_photo_a_label_places_is_not_looked_at_either(self):
        self.ready()
        workspace.set_fence_policy(self.ws.root, "health", ["local", "ai"])
        self.ws = workspace.open_workspace(self.ws.root)
        shut = self.take("10:00:00", view("roof"), fences=["health"])
        self.assertEqual(self.found()["unchecked"], [])
        with patch.object(photo_regions, "_not_borne_out", return_value=[shut]):
            got = self.read(says("roof"))
        self.assertEqual((got["read"], self.reader.asked, self.reader.twice), (0, [], []))

    def test_readings_leave_the_workspace_as_it_was(self):
        self.ready()
        self.take("10:00:00")
        before = {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.ws.root.rglob("*") if p.is_file()}
        self.read(says("hood"))
        self.found()
        self.assertEqual({p: (p.stat().st_mtime_ns, p.stat().st_size) for p in self.ws.root.rglob("*") if p.is_file()}, before)

    def test_the_model_is_shown_the_view_at_the_size_of_a_quick_look(self):
        self.ready()
        self.take("10:00:00")
        with patch.object(visual, "view", wraps=visual.view) as seen:
            self.read(says("hood"))
        self.assertEqual([call.args[2] for call in seen.call_args_list], [1024])

    @unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
    def test_a_clip_is_read_by_its_best_stills(self):
        self.ready()
        path = film(self.root / "clip.mp4", scene(self.root / "one.ppm", 1), 2, "boxblur=10:2:enable='lt(t,1)'")
        sid = media.add(self.ws, [path], "S", package="garage")["captures"][0]["source_id"]
        self.assertEqual(self.read(says("hood"))["unscanned"], 1)
        self.assertEqual(self.reader.asked, [])
        metas = photo_regions.visible(self.ws)[0]
        clip_stills.catch_up(self.ws, metas)
        self.assertEqual(self.read(says("hood"))["read"], 1)
        view_, = photo_seen.on_file(self.ws, metas)
        self.assertGreaterEqual(int(view_.split(":")[1]), 1000)
        blank = {"duration_ms": 2000, "frames": 60, "tracks": []}
        with patch.object(clip_stills, "on_file", return_value={sid: blank}):
            self.assertEqual(self.read(says("hood"))["unscanned"], 0, "scanned, with nothing in it to read")
        self.assertEqual(self.places(sid), [("hood", None, "seen")])


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class NarrowedSiteTests(test_photo_sites.SiteTests):
    MAP = test_photo_sites.PARTS

    def test_a_site_of_photos_labeled_with_a_wide_region_is_named_for_the_part_they_show(self):
        same, _ = self.three()
        model = Model()
        model.rows = [view("front")]
        self.assertEqual(media.analyze(self.ws, same, transport=model)["errors"], [])
        photo_sites.catch_up(self.ws)

        def place():
            return next(site["place"] for site in self.index()["sites"] if same[0] in {row["source"] for row in site["views"]})

        self.assertEqual((place()["name"], place()["basis"]), ("Front", "label"))
        got = photo_seen.read(self.ws, same, transport=Reader(says("hood")), workers=1)
        self.assertEqual((got["read"], got["narrowed"]), (3, 3))
        self.assertEqual(place(), {"region": "hood", "side": None, "basis": "label", "name": "Hood"})


if __name__ == "__main__":
    unittest.main()
