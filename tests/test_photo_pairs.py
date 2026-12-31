"""Which photo a microscope image goes with, on invented pictures: leads from the times, a person's answers, and the page."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from collator import CollatorError, addons, cli, media, needs, page_browse, page_pairs, photo_pairs, records, workspace
from _helpers import TempCache
from test_media import picture


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class PairTests(unittest.TestCase):
    profile = "research-archive"

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.made = Path(tmp.name), 0
        self.ws = workspace.init(self.root / "ws", self.profile)

    def take(self, kind, when, subject="S", **more):
        self.made += 1
        path = self.root / f"{self.made}.png"
        picture(path, (self.made * 7 % 250, 80, self.made % 250))
        more = {"captured_at": when, **more}
        return media.add(self.ws, [path], subject, modality=kind, **more)["captures"][0]["source_id"]

    def photo(self, at, day="2026-04-09", **more):
        return self.take("photo", f"{day}T{at}", **more)

    def close(self, at, day="2026-04-09", **more):
        return self.take("microscope", f"{day}T{at}", **more)

    def groups(self, within=60, **more):
        return [(g["images"], [p["id"] for p in g["photos"]]) for g in photo_pairs.suggest(self.ws, within, **more)["groups"]]

    def answer(self, images, photos, said, **more):
        return photo_pairs.answer(self.ws, images, photos, said, "looked at both", "Robin", **more)

    def test_a_sitting_is_offered_the_photo_taken_last_before_it(self):
        one, two = self.photo("10:00:00"), self.photo("10:05:00")
        a, b = self.close("10:08:00"), self.close("10:09:30")
        three = self.photo("10:11:00")
        c = self.close("10:13:00")
        self.assertEqual(self.groups(), [([a, b], [two, three, one]), ([c], [three, two, one])])
        first = photo_pairs.suggest(self.ws)["groups"][0]["photos"]
        self.assertEqual([row["before_s"] for row in first], [180, -90, 480])

    def test_a_long_pause_ends_a_sitting_and_the_limit_is_kept(self):
        one = self.photo("10:00:00")
        a, b, c = self.close("10:10:00"), self.close("10:20:00"), self.close("10:30:01")
        self.assertEqual(self.groups(), [([a, b], [one]), ([c], [one])])
        self.assertEqual(self.groups(10), [([a, b], [one])])
        self.assertEqual(photo_pairs.suggest(self.ws, 10)["counts"]["alone"], 1)
        for within in (0, 1441, "60", True):
            with self.assertRaises(CollatorError):
                photo_pairs.suggest(self.ws, within)

    def test_only_photos_with_a_time_of_day_of_one_subject_are_compared(self):
        self.take("photo", "2026-04-09")
        self.photo("10:00:00", subject="T")
        self.photo("23:50:00", day="2026-04-08")
        self.take("section", "2026-04-09T10:01:00")
        self.close("10:02:00")
        got = photo_pairs.suggest(self.ws)
        self.assertEqual(got["groups"], [])
        self.assertEqual((got["counts"]["alone"], got["counts"]["untimed"], got["counts"]["other"]), (1, 1, 1))
        self.assertEqual(len(self.groups(12 * 60)), 1)  # over midnight

    def test_times_with_a_zone_are_compared_as_moments_and_others_by_the_clock(self):
        self.assertEqual(photo_pairs._apart("2026-04-09T10:00:00-05:00", "2026-04-09T11:02:00-04:00"), 120)
        self.assertEqual(photo_pairs._apart("2026-04-09T10:00:00-05:00", "2026-04-09T10:02:00"), 120)

    def test_an_answer_is_recorded_can_be_taken_back_and_a_lead_never_is(self):
        one, two, a, b = self.photo("10:00:00"), self.photo("10:05:00"), self.close("10:08:00"), self.close("10:09:00")
        before = records.read_log(self.ws)
        self.groups()
        self.assertEqual(records.read_log(self.ws), before)
        self.answer([a], [two], "yes", left_out=[b])
        self.assertEqual(self.groups(), [([b], [one])])
        self.assertEqual(photo_pairs.matched(media._state(self.ws)), [{"photo": two, "images": [a], "detail_ids": []}])
        self.assertEqual([(e["action"], e["data"], e["by"]) for e in records.read_log(self.ws)[len(before):]],
                         [("pair", {"with": two, "answer": "yes", "detail_id": None}, "Robin"),
                          ("pair", {"with": two, "answer": "no", "detail_id": None}, "Robin")])
        self.answer([b], [one], "no")
        self.assertEqual((self.groups(), photo_pairs.suggest(self.ws)["counts"]["refused"]), ([], 1))
        self.answer([a, b], [two], None)
        self.assertEqual(self.groups(), [([a], [two, one]), ([b], [two])])
        with self.assertRaisesRegex(CollatorError, "Nothing would change"):
            self.answer([a], [two], None)

    def test_a_spot_names_what_the_whole_image_is_of_until_the_answer_is_taken_back(self):
        one, two, a, b = self.photo("10:00:00"), self.photo("10:05:00"), self.close("10:08:00"), self.close("10:09:00")
        of = lambda sid: media._state(self.ws)[sid]["capture"].get("of_detail")  # noqa: E731
        with self.assertRaisesRegex(CollatorError, "mark the spot"):
            self.answer([a], [two], "yes", name="left arm")
        with self.assertRaisesRegex(CollatorError, "Name the spot"):
            self.answer([a], [two], "yes", box=[.1, .1, .2, .2])
        self.answer([a], [two], "yes", name="left  arm", box=[.1, .1, .2, .2])
        row, = media.dataset(self.ws, detail_id="left arm", export=False)["observations"]
        self.assertEqual((row["source_id"], row["label"], row["box"], row["status"], row["origin"]),
                         (two, "left arm", [.1, .1, .2, .2], "reviewed", "person"))
        self.assertEqual((of(a), of(b)), ("left arm", None))
        marks = len(media._rows(media._state(self.ws)[two]))
        self.answer([b], [two], "yes", name="LEFT ARM")  # the spot that is there, not another one
        self.assertEqual((of(b), len(media._rows(media._state(self.ws)[two]))), ("left arm", marks))
        with self.assertRaisesRegex(CollatorError, "already said to be of 'left arm'"):
            self.answer([a], [one], "yes", name="right arm", box=[.1, .1, .2, .2])
        self.answer([a], [one], "yes", name="left arm", box=[.3, .3, .2, .2])
        self.answer([a], [two], None)
        self.assertEqual(of(a), "left arm")  # the other photo still says so
        self.answer([a], [one], None)
        self.assertIsNone(of(a))

    def test_a_detail_given_at_intake_outlives_an_answer_taken_back(self):
        one, a = self.photo("10:00:00"), self.close("10:02:00", detail_id="left arm")
        self.answer([a], [one], "yes", name="left arm", box=[.1, .1, .2, .2])
        self.answer([a], [one], None)
        self.assertEqual(media._state(self.ws)[a]["capture"]["of_detail"], "left arm")

    def test_answers_leave_and_return_with_a_registration(self):
        one, a = self.photo("10:00:00"), self.close("10:02:00")
        self.answer([a], [one], "yes")
        for sid in (a, one):
            media.unregister(self.ws, [sid], "S", "not this subject")
            self.assertEqual(photo_pairs.matched(media._state(self.ws)), [])
            media.unregister(self.ws, [sid], "S", "it was right", undo=True)
            self.assertEqual(len(photo_pairs.matched(media._state(self.ws))), 1)

    def test_a_refused_answer_writes_nothing(self):
        one, a, other = self.photo("10:00:00"), self.close("10:02:00"), self.close("10:03:00", subject="T")
        before = records.read_log(self.ws)
        for images, photos, said, more in (([a], [a], "yes", {}), ([one], [one], "yes", {}), ([other], [one], "yes", {}), ([a], [one], "maybe", {}),
                                           ([], [one], "yes", {}), ([a], ["src-000000000000"], "yes", {}), ([a], [one], "no", {"name": "x"}),
                                           ([a], [one], "yes", {"left_out": [a]}), ([a], [one], "yes", {"name": "x", "box": [0, 0, 2, 2]})):
            with self.assertRaises(CollatorError):
                self.answer(images, photos, said, **more)
        self.assertEqual(records.read_log(self.ws), before)

    def test_an_assistant_never_answers_and_a_fenced_photo_is_not_named_to_it(self):
        one, a = self.photo("10:00:00", fences=["health"]), self.close("10:02:00")
        asked = lambda kept: [e["item"] for g in needs.build(self.ws, exclude_ai=kept)["groups"] if g["key"] == "pairs" for e in g["entries"]]  # noqa: E731
        self.assertEqual((asked(True), asked(False)), ([], ["S"]))
        self.answer([a], [one], "yes")
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(CollatorError, "Only the person"):
                self.answer([a], [one], None)
            for args in (["media", "pairs"], ["media", "pairs", "--json"], ["media", "pairs", "--matched"], ["log"], ["needs"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cli.main([*args, "-w", str(self.ws.root)])
                self.assertNotIn(one, out.getvalue(), args)

    def test_the_command_lists_answers_and_takes_back(self):
        one, a, b = self.photo("10:00:00"), self.close("10:02:00"), self.close("10:03:00")

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["media", *args, "-w", str(self.ws.root)]), 0)
            return out.getvalue()

        self.assertIn(f"{one}  2 min before", run("pairs"))
        self.assertIn("at 'arm'; 1 do not", run("pair", a, "--with", one, "--left-out", b, "--spot", "arm", "--box", "[0.1,0.1,0.2,0.2]", "--why", "seen"))
        got = json.loads(run("pairs", "--json"))
        self.assertEqual((got["counts"]["matched"], got["matched"]), (1, [{"photo": one, "images": [a], "detail_ids": ["arm"]}]))
        self.assertIn(f"1 microscope image(s): {a}", run("pairs", "--matched"))
        run("pair", a, b, "--with", one, "--undo", "--why", "looked again")
        self.assertEqual(json.loads(run("pairs", "--json"))["counts"]["waiting"], 2)

    def test_each_image_goes_by_the_word_it_was_registered_with(self):
        with mock.patch.object(addons, "modalities", return_value={**{kind: kind for kind in addons.KINDS}, "lens": "microscope"}):
            one = self.photo("10:00:00")
            a, b, c = self.take("lens", "2026-04-09T10:01:00"), self.take("lens", "2026-04-09T10:02:00"), self.close("10:03:00")
            self.assertEqual({sid: row["modality"] for sid, row in page_pairs.listing(self.ws)["items"].items()}, {one: "photo", a: "lens", b: "lens", c: "microscope"})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["media", "pairs", "-w", str(self.ws.root)]), 0)
            self.assertIn(f"2 lens image(s), 1 microscope image(s): {a} {b} {c}", out.getvalue())
        self.assertIn("--modality microscope, or with an add-on's own names for them", page_pairs.JS)

    def test_the_page_asks_records_and_keeps_its_fences(self):
        one, two = self.photo("10:00:00"), self.photo("10:01:00", fences=["health"])
        a = self.close("10:02:00")
        held = bool(self.ws.profile.held_from_reading(["health"]))
        got = page_pairs.listing(self.ws)
        self.assertEqual([p["id"] for p in got["groups"][0]["photos"]], [one] if held else [two, one])
        self.assertEqual(set(got["items"]), {a, one} if held else {a, one, two})
        self.assertEqual([p["id"] for p in page_pairs.listing(self.ws, fenced=True)["groups"][0]["photos"]], [two, one])
        body = {"images": [a], "photos": [two], "answer": "yes", "name": "arm", "box": [.1, .1, .2, .2]}
        if held:
            with self.assertRaisesRegex(CollatorError, "not found"):
                page_pairs.answer(self.ws, body)
        page_pairs.answer(self.ws, {**body, "fenced": True})
        placed = page_pairs.listing(self.ws, fenced=True)
        self.assertEqual((placed["matched"], placed["names"]), ([{"photo": two, "images": [a], "detail_ids": ["arm"]}], {"S": ["arm"]}))
        self.assertEqual(page_pairs.listing(self.ws)["groups"], [])  # placed, though its photo is held back
        self.assertEqual([x["id"] for x in page_browse.detail(self.ws, a, True)["beside"]], [two])
        self.assertEqual([x["id"] for x in page_browse.detail(self.ws, two, True)["beside"]], [a])
        self.assertEqual([x["id"] for x in page_browse.detail(self.ws, a)["beside"]], [] if held else [two])


class CourtPairTests(PairTests):
    profile = "court-matter"


if __name__ == "__main__":
    unittest.main()
