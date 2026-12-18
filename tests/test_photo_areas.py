"""Wide photos, on invented pictures: the areas a quick look suggests, the ones a person chooses, and what is described."""
import base64
import contextlib
import io
import json
import os
import random
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from collator import (CollatorError, ROOT, cli, media, needs, packages, page, photo_areas, records, sources, store, visual_labels,
                      workspace)
from collator.locators import parse
from extractors import visual
from _helpers import PROFILES, TempCache
from test_media import clip, jpeg_side

WHOLE = [0, 0, 1, 1]


def photo(path, w, h, ramp=False):
    """A picture of one size, by which the stand-in model knows it: plain, or redder to the right and greener below."""
    rows = (b"".join(b"\0" + b"".join(bytes((x * 255 // w, y * 255 // h, 90)) for x in range(w)) for y in range(h)) if ramp
            else (b"\0" + b"\xed\xed\xe1" * w) * h)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


def jpeg_size(data):
    at = 2
    while at < len(data):
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2:at + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        at += 2 + length
    raise ValueError("no frame header")


class Eyes:
    """A stand-in vision model. A quick look is answered by the size of the photo; a closer look, with one mark."""

    def __init__(self, looks):
        self.looks, self.calls, self.lock, self.during = looks, [], threading.Lock(), None
        self.rows = [{"level": "region", "region": "panel", "label": "panel", "box": None},
                     {"level": "detail", "region": "panel", "label": "spot", "box": [100, 200, 400, 600]}]

    def __call__(self, url, payload):
        if url.endswith("/api/v0/models"):
            return {"data": [{"id": "test-vision", "state": "loaded", "type": "vlm"}]}
        looks = payload["response_format"]["json_schema"]["name"] == "photo_areas"
        text, shown = payload["messages"][-1]["content"]
        size = jpeg_size(base64.b64decode(shown["image_url"]["url"].split(",", 1)[1]))
        with self.lock:
            self.calls.append(("look" if looks else "read", size, text["text"]))
        if self.during:
            self.during(looks, size)
        answer = self.looks.get(size, "nothing a program can read") if looks else {"observations": self.rows}
        return {"choices": [{"message": {"content": json.dumps(answer)}}]}

    def kinds(self):
        return [kind for kind, _, _ in self.calls]


def point(x, y, w, h, name=None):
    """A point as a model gives it: corners on a scale of 0 to 1000."""
    return {"name": name or "", "box": [round(1000 * v) for v in (x, y, x + w, y + h)]}


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class AreaTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def study(self, name, photos, profile="basic", looks=None, **options):
        """A workspace with one photo of each size, the source ID of each by its name, and the model that looks at them."""
        ws = workspace.init(self.root / name, profile)
        folder = self.root / (name + "-photos")
        folder.mkdir()
        for label, (w, h) in photos.items():
            photo(folder / f"{label}.png", w, h)
        added = media.add(ws, [folder], "S", text="skip", **options)
        self.assertEqual((added["registered"], added["errors"]), (len(photos), []))
        ids = {Path(meta["original_name"]).stem: meta["id"] for meta in sources.list_sources(ws)}
        return ws, ids, Eyes({photos[label]: answer for label, answer in (looks or {}).items()})

    def command(self, ws, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([*args, "-w", str(ws.root)]), 0)
        return out.getvalue()

    def log(self, ws, action=None):
        entries = [json.loads(line) for line in ws.records_log.read_text().splitlines()]
        return [e for e in entries if e.get("op") == "media" and (action is None or e["action"] == action)]

    def rows(self, ws, sid):
        return [row for frame in media._state(ws)[sid]["frames"].values() for row in frame["observations"]]

    def assertNear(self, box, expected):
        self.assertEqual(len(box), 4)
        for got, wanted in zip(box, expected):
            self.assertAlmostEqual(got, wanted, 3, f"{box} is not {expected}")

    def test_a_wide_photo_waits_for_a_person_and_only_what_they_choose_is_described(self):
        sizes = {"two": (800, 600), "bare": (600, 800), "limb": (700, 500), "close": (640, 480), "blurred": (500, 400)}
        looks = {"two": {"subject": [[100, 100, 900, 900]], "points": [point(.2, .2, .05, .05, "left spot"), point(.7, .7, .02, .02, "right spot")]},
                 "bare": {"subject": [], "points": []}, "limb": {"subject": [[0, 250, 1000, 750]], "points": []},
                 "close": {"subject": [], "points": [point(.4, .4, .2, .2)]}}
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids, eyes = self.study("waits-" + profile, sizes, profile, looks)
                out = photo_areas.suggest(ws, transport=eyes)
                self.assertEqual((out["looked"], out["areas"], out["nothing_found"], out["waiting"]), (4, 4, 1, 4))
                self.assertEqual([e["source_id"] for e in out["errors"]], [ids["blurred"]])
                self.assertEqual({row["source_id"]: len(row["areas"]) for row in out["photos"]},
                                 {ids["two"]: 2, ids["bare"]: 0, ids["limb"]: 1, ids["close"]: 1})
                self.assertEqual({(e["by"], e["why"]) for e in self.log(ws, "areas")}, {("model test-vision", "areas suggested for a closer look")})
                limb, = media._state(ws)[ids["limb"]]["suggested"]["areas"]
                self.assertEqual(limb, {"box": [0, .25, 1, .5], "name": None}, "with no point of interest, the subject alone")

                # Nothing that waits is described, and a photo whose look failed is looked at again next time.
                waits = media.analyze(ws, [ids[k] for k in ("two", "bare", "limb", "close")], transport=eyes)
                self.assertEqual((waits["waiting"], waits["analyzed_frames"], waits["analyzed_areas"], waits["frames"]), (4, 0, 0, []))
                self.assertNotIn("read", eyes.kinds())
                before = ws.records_log.read_bytes()
                again = photo_areas.suggest(ws, transport=eyes)
                self.assertEqual((again["looked"], again["waiting"], len(again["errors"])), (0, 4, 1))
                self.assertEqual(ws.records_log.read_bytes(), before)

                first = media._state(ws)[ids["two"]]["suggested"]["areas"][0]
                drawn = {"box": [.5, .1, .25, .2], "name": "drawn by hand"}
                done = photo_areas.choose(ws, {ids["two"]: [first, drawn], ids["bare"]: [], ids["limb"]: [{"box": WHOLE}], ids["close"]: []})
                self.assertEqual([(row["changed"], row["set_aside"], len(row["areas"])) for row in done],
                                 [(True, 0, 2), (True, 0, 0), (True, 0, 1), (True, 0, 0)])
                eyes.calls.clear()
                out = media.analyze(ws, transport=eyes)
                self.assertEqual((out["analyzed_areas"], out["analyzed_frames"], out["nothing_chosen"], out["waiting"], out["errors"]), (2, 2, 2, 0, []))
                self.assertEqual(eyes.kinds(), ["read"] * 4)  # two areas, one photo chosen whole, and the one never looked over
                told = {text.split("seen there at first: ")[1].split(".")[0]: max(size) for _, size, text in eyes.calls if "seen there at first" in text}
                self.assertEqual(told, {'"drawn by hand"': media.PART_SIDE, '"left spot"': media.PART_SIDE}, "a small area is enlarged, and its name told")

                # What was found in an area lies where it is in the whole photo.
                rows = self.rows(ws, ids["two"])
                self.assertEqual([row["area"] for row in rows], [first, first, drawn, drawn])
                self.assertNear(rows[2]["box"], drawn["box"])
                self.assertNear(rows[3]["box"], [.5 + .25 * .1, .1 + .2 * .2, .25 * .3, .2 * .4])
                self.assertFalse(any("area" in row for row in self.rows(ws, ids["limb"])))
                self.assertEqual(self.rows(ws, ids["bare"]), [])
                before, eyes.calls = ws.records_log.read_bytes(), []
                out = media.analyze(ws, transport=eyes)
                self.assertEqual((out["already_analyzed"], out["analyzed_areas"], out["analyzed_frames"], eyes.calls), (4, 0, 0, []))
                self.assertEqual(ws.records_log.read_bytes(), before)
                exported = media.dataset(ws, include_drafts=True, export=False)["observations"]
                self.assertEqual(sum("area" in row for row in exported), 4)
                self.assertFalse(any("read" in row for row in exported))

    def test_a_later_choice_sets_drafts_aside_and_brings_them_back_but_keeps_what_a_person_reviewed(self):
        ws, ids, eyes = self.study("later", {"one": (800, 600)})
        sid = ids["one"]
        left, right = {"box": [.1, .1, .3, .3], "name": "left"}, {"box": [.6, .6, .3, .3], "name": "right"}

        def standing():
            return [(row["area"]["name"] if "area" in row else None, row["status"]) for row in self.rows(ws, sid)]

        photo_areas.choose(ws, {sid: [left]})
        media.analyze(ws, transport=eyes)
        self.assertEqual(standing(), [("left", "draft")] * 2)
        media.review(ws, sid + "#image/obs:2", {}, "reviewed", "seen on the photo")
        out, = photo_areas.choose(ws, {sid: [right]}, why="the other side matters")
        self.assertEqual((out["changed"], out["set_aside"]), (True, 1))
        self.assertEqual(standing(), [("left", "rejected"), ("left", "reviewed")])
        self.assertEqual(self.rows(ws, sid)[0]["review"]["why"], "the other side matters")
        media.analyze(ws, transport=eyes)
        self.assertEqual(standing(), [("left", "rejected"), ("left", "reviewed"), ("right", "draft"), ("right", "draft")])

        renamed = {"box": left["box"], "name": "left arm"}  # the box is what was read, whatever it is called
        calls = len(eyes.calls)
        out, = photo_areas.choose(ws, {sid: [renamed, right]})
        self.assertEqual(out["set_aside"], 0)
        self.assertEqual(standing(), [("left arm", "draft"), ("left arm", "reviewed"), ("right", "draft"), ("right", "draft")])
        self.assertEqual(media.analyze(ws, transport=eyes)["already_analyzed"], 2)
        self.assertEqual(len(eyes.calls), calls)
        out, = photo_areas.choose(ws, {sid: []})
        self.assertEqual((out["set_aside"], media.analyze(ws, transport=eyes)["nothing_chosen"]), (3, 1))
        self.assertEqual(standing()[:2], [("left arm", "rejected"), ("left arm", "reviewed")], "a corrected name stays corrected")
        before = ws.records_log.read_bytes()
        self.assertFalse(photo_areas.choose(ws, {sid: []})[0]["changed"])
        self.assertEqual(ws.records_log.read_bytes(), before, "the same choice again is no change")
        # The photo whole after its areas: read once more, and beside them.
        photo_areas.choose(ws, {sid: [{"box": WHOLE}, right]})
        out = media.analyze(ws, transport=eyes)
        self.assertEqual((out["analyzed_frames"], out["already_analyzed"]), (1, 1))
        self.assertEqual([s for _, s in standing()], ["rejected", "reviewed"] + ["draft"] * 4)
        self.assertEqual(records.who(None), self.log(ws, "choose")[0]["by"])
        # Rejecting a mark that was set aside with its area is a review of its own: it stays rejected when the area returns.
        media.review(ws, sid + "#image/obs:1", {}, "rejected", "only a shadow")
        photo_areas.choose(ws, {sid: [left]})
        self.assertEqual((standing()[0], self.rows(ws, sid)[0]["review"]["why"]), (("left", "rejected"), "only a shadow"))
        before = ws.records_log.read_bytes()
        media.review(ws, sid + "#image/obs:1", {}, "rejected", "said twice")
        self.assertEqual(ws.records_log.read_bytes(), before)

    def test_a_photo_described_whole_before_is_left_alone_until_a_person_chooses_areas_in_it(self):
        ws, ids, eyes = self.study("whole", {"one": (800, 600)}, looks={"one": {"subject": [], "points": [point(.5, .5, .1, .1)]}})
        sid = ids["one"]
        media.analyze(ws, transport=eyes)
        out = photo_areas.suggest(ws, transport=eyes)
        self.assertEqual((out["looked"], out["described"], out["waiting"]), (0, 1, 0))
        self.assertEqual(eyes.kinds(), ["read"])
        photo_areas.choose(ws, {sid: [{"box": [.2, .2, .4, .4]}]})
        self.assertEqual([row["status"] for row in self.rows(ws, sid)], ["rejected"] * 2)
        self.assertEqual(media.analyze(ws, transport=eyes)["analyzed_areas"], 1)
        self.assertEqual([row["status"] for row in self.rows(ws, sid)], ["rejected"] * 2 + ["draft"] * 2)
        self.assertEqual([row["id"] for row in self.rows(ws, sid)], [f"{sid}#image/obs:{n}" for n in (1, 2, 3, 4)])

        # An earlier version knows nothing of areas, and describes a photo that waits: then it waits no longer.
        ws, ids, eyes = self.study("earlier", {"one": (800, 600)}, looks={"one": {"subject": [], "points": [point(.5, .5, .1, .1)]}})
        photo_areas.suggest(ws, transport=eyes)
        self.assertEqual(photo_areas.waiting(ws)[0]["S"], 1)
        with ws.writing():
            media._append(ws, ids["one"], "labels", {"locator": ids["one"] + "#image", "model": "m", "observations": []}, "by an earlier version")
        self.assertEqual(photo_areas.waiting(ws)[0]["S"], 0)
        out = media.analyze(ws, transport=eyes)
        self.assertEqual((out["waiting"], out["already_analyzed"]), (0, 1))

    def test_only_a_person_chooses_and_an_assistant_cannot_take_back_what_they_chose(self):
        ws, ids, _ = self.study("person", {"one": (800, 600), "two": (600, 800)})
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(CollatorError, "A person chooses"):
                photo_areas.choose(ws, {ids["one"]: []})
        photo_areas.choose(ws, {ids["one"]: []})
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            out = media.unregister(ws, [ids["one"]], "S", "not wanted")
            self.assertEqual(out["taken_back"], 0)
            self.assertIn("Only the person", out["errors"][0]["reason"])
            self.assertEqual(media.unregister(ws, [ids["two"]], "S", "not wanted")["taken_back"], 1)
        self.assertEqual(len(self.log(ws, "choose")), 1)

    def test_a_changed_original_blocks_a_quick_look_and_a_page_decode(self):
        from collator import page_photos

        ws, ids, eyes = self.study("changed-quick-look", {"one": (800, 600)})
        sid = ids["one"]
        original = next((ws.sources_dir / sid).glob("original*"))
        original.chmod(0o600)
        original.write_bytes(b"changed before the quick look")
        before, calls = ws.records_log.read_bytes(), len(eyes.calls)
        out = photo_areas.suggest(ws, [sid], transport=eyes)
        self.assertEqual((out["looked"], len(out["errors"]), out["photos"]), (0, 1, []))
        self.assertIn("changed after registration", out["errors"][0]["reason"])
        with self.assertRaisesRegex(CollatorError, "changed after registration"):
            page_photos.picture(ws, sid, 400)
        self.assertEqual((ws.records_log.read_bytes(), len(eyes.calls)), (before, calls))
        self.assertFalse(media._state(ws)[sid]["frames"])
        self.assertFalse((ws.sources_dir / sid / "views" / "image.jpg").exists())

    def test_fenced_photos_are_never_opened_for_a_model_nor_chosen_from(self):
        label = "private"
        ws, ids, eyes = self.study("fenced", {"one": (800, 600)}, fences=[label], looks={"one": {"subject": [], "points": [point(.5, .5, .1, .1)]}})
        sid = ids["one"]
        workspace.set_fence_policy(ws.root, label, ["local", "ai"])
        ws = workspace.open_workspace(ws.root)
        with patch.object(visual, "view", side_effect=AssertionError("should not decode")):
            out = photo_areas.suggest(ws, transport=eyes)
        self.assertEqual((out["fenced"], out["looked"], eyes.calls, out["photos"]), (1, 0, [], []))
        with self.assertRaisesRegex(CollatorError, "fenced from local models"):
            photo_areas.choose(ws, {sid: []})
        self.assertEqual(photo_areas.queue(ws, [sid])["groups"], [])

        # Open to local models and closed to assistants: a person has it looked over, and an assistant hears a number.
        workspace.set_fence_policy(ws.root, label, ["ai"])
        ws = workspace.open_workspace(ws.root)
        photo_areas.suggest(ws, transport=eyes)
        self.assertEqual(photo_areas.waiting(ws), ({"S": 1}, 0))
        groups = {g["key"]: g for g in needs.build(ws)["groups"]}
        self.assertEqual((groups["areas"]["count"], groups["areas"]["entries"][0]["item"]), (1, "S"))
        self.assertIn("1 photo(s)", groups["areas"]["entries"][0]["what"])
        self.assertIn("Waiting for a person to choose their areas: 1 photo.", self.command(ws, "status"))
        workspace.set_fence_policy(ws.root, label, ["local"])
        self.assertEqual(photo_areas.waiting(workspace.open_workspace(ws.root)), ({}, 0), "nothing can be described, so nothing waits")
        workspace.set_fence_policy(ws.root, label, ["ai"])
        ws = workspace.open_workspace(ws.root)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            listed = needs.build(ws)
            self.assertEqual(({g["key"]: g["count"] for g in listed["groups"]}["areas"], listed["withheld"]["areas"]), (0, 1))
            self.assertEqual(photo_areas.suggest(ws, transport=eyes)["fenced"], 1)

    def test_a_choice_that_cannot_be_kept_is_refused_and_nothing_of_it_is_recorded(self):
        ws, ids, _ = self.study("refused", {"one": (800, 600), "two": (600, 800)})
        film = clip(self.root / "film.mp4", photo(self.root / "still.png", 64, 48))
        film_id = media.add(ws, [film], "S")["captures"][0]["source_id"]
        good = {"box": [.1, .1, .2, .2]}
        bad = ({"box": [.1, .1, .2]}, {"box": [.9, .1, .2, .2]}, {"box": [.1, .1, 0, .2]}, {"box": [.1, .1, .01, .01]}, {"box": [0, 0, True, True]},
               {"box": [float("nan"), 0, 1, 1]}, {"box": ["0", 0, 1, 1]}, {"box": [-.1, 0, 1, 1]}, {"box": None}, {}, {**good, "name": 3},
               {**good, "name": "x" * 121}, {**good, "name": "two\nlines"}, {**good, "extra": 1}, "box")
        for area in bad:
            with self.subTest(area=str(area)[:60]), self.assertRaises(CollatorError):
                photo_areas.choose(ws, {ids["one"]: [good], ids["two"]: [area]})
        for choices in ({ids["one"]: None}, {ids["one"]: [good] * 25}, {film_id: []}, {"src-000000000000": []}, {"../x": []}, {7: []}):
            with self.subTest(choices=str(choices)[:60]), self.assertRaises(CollatorError):
                photo_areas.choose(ws, {ids["one"]: [good], **choices} if ids["one"] not in choices else choices)
        with self.assertRaises(CollatorError):
            photo_areas.choose(ws, {ids["one"]: [good]}, repeats={ids["one"]: ids["two"]})
        with self.assertRaises(CollatorError):
            photo_areas.choose(ws, {ids["one"]: []}, repeats={ids["one"]: ids["one"]})
        self.assertEqual(self.log(ws, "choose"), [])
        out, = photo_areas.choose(ws, {ids["one"]: [good, dict(good, name="again"), {"box": [.1, .1, .2000001, .2]}]})
        self.assertEqual(out["areas"], [{"box": [.1, .1, .2, .2], "name": None}], "one box is kept once")
        photo_areas.choose(ws, {ids["two"]: []}, repeats={ids["two"]: ids["one"]})
        self.assertEqual(self.log(ws, "choose")[-1]["why"], f"another shot of what {ids['one']}#image shows")

    def test_a_choice_can_be_made_while_a_long_run_reads_and_its_dropped_reading_is_counted(self):
        ws, ids, eyes = self.study("meanwhile", {"one": (800, 600), "two": (600, 800)})
        left, right = {"box": [.1, .1, .3, .3]}, {"box": [.6, .6, .3, .3]}
        photo_areas.choose(ws, {ids["one"]: [left]})
        said = []

        def during(looks, size):
            if not said:
                said.append(photo_areas.choose(ws, {ids["one"]: [right], ids["two"]: []}))
                with self.assertRaisesRegex(CollatorError, "Another analyze run"):
                    media.analyze(ws, transport=eyes)

        eyes.during = during
        out = media.analyze(ws, transport=eyes, workers=1)
        self.assertEqual((out["dropped"], out["analyzed_areas"], out["analyzed_frames"], out["errors"]), (2, 0, 0, []))
        self.assertEqual((self.rows(ws, ids["one"]), self.rows(ws, ids["two"])), ([], []))
        eyes.during = None
        out = media.analyze(ws, transport=eyes)
        self.assertEqual((out["analyzed_areas"], out["nothing_chosen"], "dropped" in out), (1, 1, False))
        self.assertNear(self.rows(ws, ids["one"])[0]["box"], right["box"])
        self.assertFalse(any("at first" in text for _, _, text in eyes.calls), "an area with no name is read like any view")

        # What was read is written only when no other command is writing.
        photo_areas.choose(ws, {ids["one"]: [left]})
        held = []

        def hold():
            with ws.writing(wait=5):
                size = ws.records_log.stat().st_size
                writing.set()
                time.sleep(.6)
                held.append(ws.records_log.stat().st_size - size)

        def once(looks, size):
            if not writing.is_set():
                threading.Thread(target=hold).start()
                writing.wait(5)

        writing, eyes.during = threading.Event(), once
        self.assertEqual(media.analyze(ws, transport=eyes)["analyzed_areas"], 1)
        self.assertEqual(held, [0])

        # A choice made while a photo is looked over stands: the suggestion that comes after it is not kept.
        spot = {"subject": [], "points": [point(.5, .5, .1, .1)]}
        ws, ids, eyes = self.study("looking", {"one": (800, 600), "two": (600, 800), "more": (640, 480)},
                                   looks={"one": spot, "two": spot, "more": spot})
        eyes.during = lambda looks, size: photo_areas.choose(ws, {ids["one"]: [left]})
        out = photo_areas.suggest(ws, [ids["one"], ids["two"]], transport=eyes)
        self.assertEqual((out["looked"], out["waiting"], len(self.log(ws, "areas"))), (1, 1, 1))
        # What waits is counted when the run ends, so a photo chosen from meanwhile is not told as waiting.
        eyes.during = lambda looks, size: photo_areas.choose(ws, {ids["two"]: [left]})
        out = photo_areas.suggest(ws, transport=eyes)
        self.assertEqual((out["looked"], out["waiting"], photo_areas.waiting(ws)[0]["S"]), (1, 1, 1))

    def test_many_at_once_record_what_one_at_a_time_records(self):
        sizes = {f"p{n}": (320 + 8 * n, 240) for n in range(9)}
        looks = {label: {"subject": [], "points": [point(.1 * n, .2, .04, .04, f"spot {n}"), point(.9 - .1 * n, .8, .04, .04)]}
                 for n, label in enumerate(sizes)}
        logs = []
        for at_once in (1, 4):
            ws, ids, eyes = self.study(f"workers-{at_once}", sizes, looks=looks)
            done = []
            self.assertEqual(photo_areas.suggest(ws, transport=eyes, workers=at_once, progress=done.append)["looked"], 9)
            self.assertEqual(done, [9] * 9)
            photo_areas.choose(ws, photo_areas.unseen(ws, subject="S"), why="as suggested")
            out = media.analyze(ws, transport=eyes, workers=at_once)
            self.assertEqual((out["errors"], out["waiting"]), ([], 0))
            logs.append([(e["record"], e["action"], e["data"], e["why"]) for e in self.log(ws) if e["action"] != "capture"])
        self.assertEqual(logs[0], logs[1])

    def test_areas_join_where_one_box_is_no_larger_and_always_lie_inside_the_photo(self):
        def around(*points, size=(1000, 800), subject=()):
            return photo_areas.around(visual_labels.found({"subject": list(subject), "points": list(points)}), *size)

        small, = around(point(.5, .5, .01, .01, "mole"))
        self.assertEqual((small["name"], small["box"]), ("mole", [.445, .43, .12, .15]))  # at least 12% of the longer side across
        corner, = around(point(0, .98, .02, .02))
        self.assertNear(corner["box"], [0, .85, .12, .15])  # moved inside the photo, not cut
        wide, = around(point(.1, .1, .6, .5))
        self.assertNear(wide["box"], [.02, 0, .76, .7])  # its surround stops at 8%
        near = around(point(.4, .4, .05, .05, "a"), point(.42, .43, .05, .05, "b"), point(.9, .1, .02, .02, "far"))
        self.assertEqual([area["name"] for area in near], ["a; b", "far"])
        apart = around(point(.1, .1, .02, .02), point(.3, .3, .02, .02))
        self.assertEqual(len(apart), 2)
        self.assertEqual(around(), [])
        self.assertEqual([a["box"] for a in around(subject=[[0, 0, 500, 1000], [600, 0, 900, 400]])], [[0, 0, .5, 1], [.6, 0, .3, .4]])
        for area in around(*(point(.07 * n, .9 - .06 * n, .03, .05, f"n{n}") for n in range(13)), size=(3024, 4032)):
            x, y, w, h = area["box"]
            self.assertTrue(0 <= x and 0 <= y and x + w <= 1 and y + h <= 1 and len(area["name"] or "") <= 120)
            self.assertEqual(photo_areas.checked([area], 3024, 4032), [area], "a suggested area can always be chosen")

        # Whatever a model answers, its suggestions can be taken as they are: one that could not would stop a whole batch.
        rnd = random.Random(5)
        for _ in range(3000):
            size = rnd.choice(((4032, 3024), (3024, 4032), (100, 80), (200, 150), (40, 900), (20, 15), (9, 9), (rnd.randrange(8, 5000), rnd.randrange(8, 5000))))
            boxes = [[rnd.randrange(1000) for _ in range(4)] if rnd.random() < .7 else [0, 0, rnd.randrange(4), rnd.randrange(4)] for _ in range(rnd.randrange(1, 6))]
            boxes = [[min(a, c), min(b, d), max(a, c) + 1, max(b, d) + 1] for a, b, c, d in boxes]
            looked = visual_labels.found({"subject": boxes, "points": [{"name": "n", "box": box} for box in boxes] if rnd.random() < .6 else []})
            areas = photo_areas.around(looked, *size)
            self.assertEqual(photo_areas.checked(areas, *size), list({str(a["box"]): a for a in areas}.values()), (size, boxes))
        for side in range(8, 200):
            areas = around(point(.5, .5, .01, .01), size=(side, side))
            self.assertEqual(photo_areas.checked(areas, side, side), areas, side)

    def test_what_a_quick_look_answers_is_kept_only_where_it_is_a_box(self):
        found = visual_labels.found({"subject": [[0, 0, 500, 500], [5, 5, 5, 9], [0, 0, 1, 1], "x"], "points": [
            {"name": "  a \n b ", "box": [100, 100, 200, 200]}, {"name": None, "box": [100, 100, 300, 300]}, {"name": "null", "box": [1, 1, 99, 99]},
            {"name": "no box"}, {"name": "line", "box": [10, 10, 10, 90]}, "x", {"name": "y" * 300, "box": [0, 0, 1000, 1000]},
            {"name": "one step", "box": [0, 0, 1, 1]}]})
        self.assertEqual(found["subject"], [[0, 0, .5, .5]])
        self.assertEqual([p["name"] for p in found["points"]], ["a b", None, None, "y" * 120])
        many = visual_labels.found({"points": [{"name": str(n), "box": [n, n, n + 100, n + 100]} for n in range(60)]})
        self.assertEqual((len(many["points"]), many["subject"]), (visual_labels.MAX_POINTS, []))

    def test_a_package_says_what_its_subject_is(self):
        def manifest(areas):
            path = self.root / "views.json"
            path.write_text(json.dumps({"schema_version": 2, "id": "views", "version": "1.0.0", "capabilities": {
                "visual": {"instructions": "Describe.", "areas": areas}}}))
            return path

        for areas in ("", "  ", 3, None, "x" * 1025, ["x"]):
            with self.subTest(areas=str(areas)[:20]), self.assertRaises(CollatorError):
                packages.check(manifest(areas))
        ws = workspace.init(self.root / "hint", "basic")
        packages.install(ws, manifest("The subject is a leaf."))
        photo(self.root / "leaf.png", 800, 600)
        media.add(ws, [self.root / "leaf.png"], "S", package="views")
        eyes = Eyes({(800, 600): {"subject": [], "points": []}})
        photo_areas.suggest(ws, transport=eyes)
        self.assertTrue(eyes.calls[0][2].endswith("\nThe subject is a leaf."))
        self.assertIn("bare skin", packages.visual(packages.check(ROOT / "packages" / "dermatology"))["areas"])

    def test_a_quick_look_is_sent_a_small_view_and_tissue_and_clips_are_passed_over(self):
        ws, ids, eyes = self.study("large", {"large": (1500, 1000)}, looks={})
        eyes.looks[(1024, 683)] = {"subject": [], "points": []}
        film = clip(self.root / "film.mp4", photo(self.root / "still.png", 64, 48))
        media.add(ws, [film], "S")
        workspace.set_fence_policy(ws.root, "private", ["ai"])  # which the skin package asks for, where there is no health fence
        ws = workspace.open_workspace(ws.root)
        packages.install(ws, ROOT / "packages" / "dermatology")
        media.add(ws, [photo(self.root / "tissue.png", 300, 200)], "S", modality="histology", package="dermatology", measure=False)
        media.add(ws, [photo(self.root / "other.png", 310, 200)], "T")
        out = photo_areas.suggest(ws, subject="S", transport=eyes)
        self.assertEqual((out["looked"], out["clips"], out["tissue"], out["errors"]), (1, 1, 1, []))
        self.assertEqual(eyes.calls[0][1], (1024, 683))
        with self.assertRaises(CollatorError):
            photo_areas.suggest(ws, modality="xray", transport=eyes)
        with self.assertRaises(CollatorError):
            photo_areas.suggest(ws, ["nope"], transport=eyes)
        self.assertEqual(photo_areas.suggest(ws, ["src-000000000000"], transport=eyes)["errors"][0]["reason"], "Not registered for visual review.")

    def test_photos_taken_within_moments_of_each_other_are_shown_together(self):
        ws = workspace.init(self.root / "groups", "basic")
        taken = [("2026-03-14T20:41:05-06:00", "S"), ("2026-03-15T02:41:30Z", "S"), ("2026-03-14T20:42:00-06:00", "S"),  # 25 and 30 s apart
                 ("2026-03-14T20:42:31-06:00", "S"), ("2026-03-14T20:41:06-06:00", "T"), ("2026-03-14T20:41:07", "S"),
                 ("2026-03-14", "S"), ("2026-03-14", "S"), (None, "S"),
                 ("2026-03-15T02:41:10", "S")]  # beside the first in UTC, if it said where it was taken
        ids = []
        for n, (when, subject) in enumerate(taken):
            capture, = media.add(ws, [photo(self.root / f"g{n}.png", 200 + n, 150)], subject, captured_at=when)["captures"]
            ids.append(capture["source_id"])
        self.assertEqual(photo_areas.queue(ws)["groups"], [], "nothing was looked over yet")
        eyes = Eyes({(200 + n, 150): {"subject": [], "points": []} for n in range(len(taken))})
        photo_areas.suggest(ws, transport=eyes)
        queue = photo_areas.queue(ws)
        groups = [[ids.index(p["id"]) for p in group] for group in queue["groups"]]
        self.assertEqual(sorted(map(sorted, groups)), [[0, 1, 2], [3], [4], [5], [6], [7], [8], [9]])
        self.assertIn([0, 1, 2], groups, "in the order they were taken")
        self.assertEqual([queue["groups"][n][0]["subject"] for n in (0, -1)], ["S", "T"])
        self.assertEqual(groups[-2], [8], "a photo with no date comes last of its subject")
        self.assertEqual((queue["waiting"], queue["chosen"], queue["left_out"]), (10, 0, 0))
        photo_areas.choose(ws, {ids[3]: []})
        queue = photo_areas.queue(ws)
        self.assertEqual((queue["waiting"], queue["chosen"]), (9, 1))
        self.assertEqual([p["chosen"] for g in queue["groups"] for p in g if p["id"] == ids[3]], [[]])
        with self.assertRaises(CollatorError):
            photo_areas.queue(ws, ["src-000000000000"])

    def test_the_commands_say_what_waits_and_what_was_chosen(self):
        sizes = {"two": (800, 600), "bare": (600, 800), "more": (700, 500)}
        looks = {"two": {"subject": [], "points": [point(.2, .2, .05, .05), point(.7, .7, .02, .02)]}, "bare": {"subject": [], "points": []},
                 "more": {"subject": [], "points": [point(.5, .5, .1, .1)]}}
        ws, ids, eyes = self.study("commands", sizes, looks=looks)
        with patch.object(visual_labels.suggest, "_http", lambda url, payload=None, **_: eyes(url, payload)):
            said = self.command(ws, "media", "areas")
            self.assertIn("Photos looked over: 3; areas suggested: 3; photos where nothing stood out: 1.", said)
            self.assertIn("Photos waiting for a person to choose their areas: 3.", said)
            self.assertIn("Photos waiting for a person to choose their areas, so not described: 3.", self.command(ws, "media", "analyze"))
            self.assertIn(f"{ids['bare']}: nothing to describe.", self.command(ws, "media", "choose", ids["bare"], "--nothing"))
            for wrong in (["--suggested"], ["--whole"], [ids["bare"], "--suggested"], [ids["two"], ids["more"], "--area", "[0,0,0.5,0.5]"],
                          [ids["two"], ids["bare"], "--suggested"], [ids["two"], "--area", "[0,0,.5"], [ids["two"], "--area", "{}"], ["--suggested", "--subject", "nobody"]):
                with self.subTest(wrong=wrong), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    self.assertNotEqual(cli.main(["media", "choose", *wrong, "-w", str(ws.root)]), 0)
            said = self.command(ws, "media", "choose", "--subject", "S", "--suggested", "--why", "they cover it")
            self.assertIn(f"{ids['two']}: 2 areas to describe.", said)
            self.assertIn(f"{ids['more']}: 1 area to describe.", said)
            self.assertEqual({e["why"] for e in self.log(ws, "choose")[1:]}, {"they cover it"})
            said = self.command(ws, "media", "analyze")
            self.assertIn("Chosen areas analyzed: 3.", said)
            self.assertIn("Photos with nothing to describe, as a person chose: 1.", said)
            said = self.command(ws, "media", "choose", ids["two"], "--area", "[0.1,0.1,0.3,0.3]", "--area", "[0.6,0.6,0.2,0.2]")
            self.assertIn("2 areas to describe. Drafts set aside with the areas they were read in: 4.", said)
            self.assertIn("the whole photo", self.command(ws, "media", "choose", ids["two"], "--whole"))
            self.assertIn("Passed over: 3 chosen from already.", self.command(ws, "media", "areas"))
        self.assertIn("areas chosen against the photo", self.command(ws, "log"))

        # The rest without a look at each: their suggested areas, or each photo whole. The log says which.
        ws, ids, eyes = self.study("rest", sizes, looks=looks)
        photo_areas.suggest(ws, [ids["two"], ids["bare"]], transport=eyes)
        self.assertNotIn(ids["bare"], self.command(ws, "media", "choose", "--subject", "S", "--suggested"))
        self.assertIn(f"{ids['bare']}: the whole photo.\nPhotos: 1. Describe", self.command(ws, "media", "choose", "--subject", "S", "--whole"))
        self.assertEqual([(e["record"], e["why"]) for e in self.log(ws, "choose")],
                         [("media:" + ids["two"], "the suggested areas, taken as they are"),
                          ("media:" + ids["bare"], "the whole photo, taken without choosing in it")])
        with self.assertRaisesRegex(CollatorError, "No photo of S waits"):
            photo_areas.unseen(ws, subject="S", whole=True)

    def test_a_registration_taken_back_and_put_back_keeps_its_choice(self):
        ws, ids, eyes = self.study("back", {"one": (800, 600)})
        sid, area = ids["one"], {"box": [.1, .1, .4, .4], "name": "kept"}
        photo_areas.choose(ws, {sid: [area]})
        media.unregister(ws, [sid], "S", "by mistake")
        with self.assertRaises(CollatorError):
            photo_areas.choose(ws, {sid: []})
        self.assertEqual(photo_areas.queue(ws)["groups"], [])
        media.unregister(ws, [sid], "S", "put back", undo=True)
        self.assertEqual(media.analyze(ws, transport=eyes)["analyzed_areas"], 1)
        self.assertEqual(self.rows(ws, sid)[0]["area"], area)

    def test_a_part_is_cut_from_the_upright_photo_however_the_camera_stored_it(self):
        def pixels(jpeg):
            """The size of a JPEG, and what color it has at a fraction of its width and height."""
            shot, bmp = self.root / "shot.jpg", self.root / "shot.bmp"
            shot.write_bytes(base64.b64decode(jpeg))
            subprocess.run(["sips", "-s", "format", "bmp", str(shot), "--out", str(bmp)], check=True, capture_output=True)
            data = bmp.read_bytes()
            start, (w, h), bits = struct.unpack("<I", data[10:14])[0], struct.unpack("<ii", data[18:26]), struct.unpack("<H", data[28:30])[0] // 8
            stride = (w * bits + 3) // 4 * 4

            def color(fx, fy):
                row = int(fy * abs(h))
                at = start + (row if h < 0 else h - 1 - row) * stride + int(fx * w) * bits
                return data[at:at + 3]

            return w, abs(h), color

        stored = base64.b64decode(visual.view(photo(self.root / "ramp.png", 240, 160, ramp=True), None)["jpeg"])
        for orientation in range(1, 9):
            tiff = b"II" + struct.pack("<HIH", 42, 8, 1) + struct.pack("<HHII", 0x112, 3, 1, orientation) + bytes(4)
            exif = b"Exif\0\0" + tiff
            turned = self.root / f"turned-{orientation}.jpg"
            turned.write_bytes(stored[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + stored[2:])
            width, height, whole = pixels(visual.view(turned, None)["jpeg"])
            self.assertEqual((width, height), (240, 160) if orientation < 5 else (160, 240))
            for box in ([.5, .25, .25, .5], [.75, .75, .25, .25]):
                for side, least in ((2048, 0), (2048, 1024), (64, 0)):
                    cut = visual.part(turned, box, side, least)
                    for got, wanted in zip(cut["box"], box):
                        self.assertAlmostEqual(got, wanted, 3 if side > 64 else 1)
                    w, h, part = pixels(cut["jpeg"])
                    self.assertEqual((w, h), (cut["width"], cut["height"]))
                    self.assertAlmostEqual(max(w, h), least or min(side, max(box[2] * width, box[3] * height)), delta=0 if side > 64 else 2)
                    self.assertLessEqual(max(w, h), side)
                    for fx, fy in ((.1, .1), (.9, .1), (.1, .9), (.9, .9), (.5, .5)):
                        got, there = part(fx, fy), whole(box[0] + fx * box[2], box[1] + fy * box[3])
                        self.assertLess(max(abs(a - b) for a, b in zip(got, there)), 6 if side > 64 else 12, (orientation, box, side, least, fx, fy))
        for box in ([0, 0, 0, .5], [.2, .2, -1, 1], [0, 0, 2, 1]):
            with self.assertRaises(CollatorError):
                visual.part(turned, box, 512)

    SEEDS = (1,)

    def test_in_any_order_what_is_read_and_what_is_set_aside_follow_the_last_choice(self):
        """Random histories against the rules said apart from the code: what stands is the last choice, each box is read
        once, a person's review outlives every choice, and a photo waits only between a suggestion and a choice."""
        pool = [WHOLE, [.1, .1, .3, .3], [.5, .1, .3, .3], [.1, .5, .4, .4], [.6, .6, .3, .3]]
        for seed in self.SEEDS:
            rnd = random.Random(seed)
            sizes = {f"p{n}": (400 + 8 * n, 300) for n in range(5)}
            ws, ids, eyes = self.study(f"random-{seed}", sizes, looks={p: {"subject": [], "points": [point(.4, .4, .1, .1)]} for p in sizes})
            now = {p: {"suggested": False, "choice": None, "names": {}, "rows": [], "read": [], "here": True} for p in sizes}

            def waits(s):
                return s["suggested"] and s["choice"] is None and WHOLE not in s["read"]

            def aside(s):
                return {n for n, (box, by) in enumerate(s["rows"]) if not by and s["choice"] is not None and box not in s["choice"]}

            for step in range(70):
                p = rnd.choice(list(now))
                s, sid, what = now[p], ids[p], rnd.choice(("look", "choose", "choose", "choose", "describe", "describe", "review", "review", "back"))
                if what == "look":
                    to_look = [s for s in now.values() if s["here"] and s["choice"] is None and WHOLE not in s["read"] and not s["suggested"]]
                    out = photo_areas.suggest(ws, transport=eyes)
                    self.assertEqual(out["looked"], len(to_look))
                    for s in to_look:
                        s["suggested"] = True
                    self.assertEqual(out["waiting"], sum(s["here"] and waits(s) for s in now.values()))
                elif what == "choose" and s["here"]:
                    before, s["choice"] = aside(s), rnd.sample(pool, rnd.randrange(4))
                    areas = [{"box": box, "name": rnd.choice((None, "a", "b"))} for box in s["choice"]]
                    s["names"].update({str(area["box"]): area["name"] for area in areas})
                    self.assertEqual(photo_areas.choose(ws, {sid: areas})[0]["set_aside"], len(aside(s) - before))
                elif what == "describe":
                    expected = Counter()
                    for s in now.values():
                        if not s["here"]:
                            continue
                        if waits(s):
                            expected["waiting"] += 1
                        elif s["choice"] == []:
                            expected["nothing_chosen"] += 1
                        for box in [] if waits(s) else [WHOLE] if s["choice"] is None else s["choice"]:
                            expected["already_analyzed" if box in s["read"] else "analyzed_frames" if box == WHOLE else "analyzed_areas"] += 1
                            if box not in s["read"]:
                                s["read"].append(box)
                                s["rows"] += [[box, None], [box, None]]
                    out = media.analyze(ws, transport=eyes, workers=rnd.choice((1, 3)))
                    self.assertEqual({k: out[k] for k in ("waiting", "nothing_chosen", "already_analyzed", "analyzed_frames", "analyzed_areas")},
                                     {k: expected[k] for k in ("waiting", "nothing_chosen", "already_analyzed", "analyzed_frames", "analyzed_areas")})
                    self.assertEqual((out["errors"], "dropped" in out), ([], False))
                elif what == "review" and s["here"] and s["rows"]:
                    n = rnd.randrange(len(s["rows"]))
                    s["rows"][n][1] = rnd.choice(("reviewed", "rejected"))
                    media.review(ws, f"{sid}#image/obs:{n + 1}", {}, s["rows"][n][1], "looked at")
                elif what == "back":
                    media.unregister(ws, [sid], "S", "in or out", undo=not s["here"])
                    s["here"] = not s["here"]
                state = media._state(ws)
                self.assertEqual({p for p in now if ids[p] in state}, {p for p, s in now.items() if s["here"]})
                for p, s in now.items():
                    if s["here"]:
                        wanted = [by or ("draft" if s["choice"] is None or box in s["choice"] else "rejected") for box, by in s["rows"]]
                        self.assertEqual([row["status"] for row in self.rows(ws, ids[p])], wanted, (seed, step, what, p))
                        self.assertEqual([row["area"] if "area" in row else None for row in self.rows(ws, ids[p])],
                                         [None if box == WHOLE else {"box": box, "name": s["names"][str(box)]} for box, _ in s["rows"]])
                queue = photo_areas.queue(ws)
                self.assertEqual({photo["id"] for group in queue["groups"] for photo in group},
                                 {ids[p] for p, s in now.items() if s["here"] and (s["suggested"] or s["choice"] is not None)})
                self.assertEqual(photo_areas.waiting(ws)[0]["S"], sum(s["here"] and waits(s) for s in now.values()))

    # The page ------------------------------------------------------------------------------------------------------

    def serve(self, ws, **options):
        app = page.App(ws, **options)
        server, url = page.start(app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = url.split("/?")[0]

        def ask(path, body=None, key=True):
            headers = {"Content-Type": "application/json", **({"X-Collator-Token": app.token} if key else {})}
            request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=headers)
            try:
                with urllib.request.urlopen(request, timeout=30) as reply:
                    return reply.status, reply.headers.get("Content-Type"), reply.read()
            except urllib.error.HTTPError as e:
                return e.code, e.headers.get("Content-Type"), e.read()
        return app, ask

    def test_the_page_shows_the_photos_that_wait_and_keeps_what_is_chosen(self):
        sizes = {"two": (800, 600), "bare": (600, 800), "other": (1900, 400)}
        looks = {"two": {"subject": [], "points": [point(.2, .2, .05, .05, "spot")]}, "bare": {"subject": [], "points": []}}
        with patch.dict(os.environ, COLLATOR_CONFIG_DIR=str(self.root / "config")):
            ws, ids, eyes = self.study("page", sizes, looks=looks)
            app, ask = self.serve(ws)
            self.assertTrue(json.loads(ask("/api/state")[2])["workspace"]["photos"])
            self.assertEqual(json.loads(ask("/api/photos")[2])["groups"], [])
            photo_areas.suggest(ws, [ids["two"], ids["bare"]], transport=eyes)
            shown = json.loads(ask("/api/photos")[2])
            self.assertEqual(sorted(p["id"] for g in shown["groups"] for p in g), sorted([ids["two"], ids["bare"]]))
            one = next(p for g in shown["groups"] for p in g if p["id"] == ids["two"])
            self.assertEqual((one["chosen"], one["read"], one["suggested"][0]["name"], one["width"]), (None, [], "spot", 800))

            key = "?t=" + app.token
            code, kind, data = ask(f"/views/{ids['two']}.jpg{key}", key=False)
            self.assertEqual((code, kind, jpeg_size(data)), (200, "image/jpeg", (800, 600)))
            self.assertEqual(jpeg_side(ask(f"/views/{ids['other']}.jpg{key}", key=False)[2]), 1600)
            self.assertEqual(jpeg_side(ask(f"/views/{ids['other']}.jpg{key}&side=4096", key=False)[2]), 1900, "larger, from the original")
            self.assertEqual(jpeg_size(ask(f"/views/{ids['two']}.jpg{key}&side=400", key=False)[2]), (400, 300))
            for path, expected in ((f"/views/{ids['two']}.jpg", 403), (f"/views/{ids['two']}.jpg?t=wrong", 403), ("/views/src-000000000000.jpg" + key, 404),
                                   ("/views/../records/log.jsonl" + key, 404), (f"/views/{ids['two']}.jpg{key}&side=x", 404), (f"/views/{ids['two']}.png{key}", 404)):
                with self.subTest(path=path.split("?")[0]):
                    code, kind, data = ask(path, key=False)
                    self.assertEqual(code, expected)
                    self.assertNotIn(b"\xff\xd8", data[:2])

            drawn = {"box": [.5, .5, .2, .2], "name": "drawn"}
            body = {"photos": [{"id": ids["two"], "areas": [one["suggested"][0], drawn]}, {"id": ids["bare"], "areas": [], "repeat_of": ids["two"]}]}
            self.assertEqual(ask("/api/photos/choose", body, key=False)[0], 403)
            self.assertEqual(self.log(ws, "choose"), [])
            code, _, data = ask("/api/photos/choose", body)
            self.assertEqual((code, json.loads(data)["photos"][0]["areas"]), (200, [one["suggested"][0], drawn]))
            self.assertEqual([e["why"] for e in self.log(ws, "choose")], ["areas chosen against the photo", f"another shot of what {ids['two']}#image shows"])
            for wrong in ({}, {"photos": []}, {"photos": "x"}, {"photos": [{"id": 3, "areas": []}]}, {"photos": [{"id": ids["two"]}]},
                          {"photos": [{"id": ids["two"], "areas": [{"box": [0, 0, 9, 9]}]}]}):
                self.assertEqual(ask("/api/photos/choose", wrong)[0], 400)
            for kind, areas in (("suggested", [drawn]), ("whole", [{"box": WHOLE}])):
                ask("/api/photos/choose", {"photos": [{"id": ids["other"], "areas": areas}], "unseen": kind})
            self.assertEqual([e["why"] for e in self.log(ws, "choose")][2:],
                             ["the suggested areas, taken as they are", "the whole photo, taken without choosing in it"])
            alone = json.loads(ask("/api/photos?id=" + ids["bare"])[2])["groups"]
            self.assertEqual([[p["chosen"] for p in g] for g in alone], [[[]]])

            # A choice waits its turn behind a command that writes, and the page goes on answering.
            later = threading.Thread(target=ask, args=("/api/photos/choose", {"photos": [{"id": ids["bare"], "areas": [drawn]}]}))
            with ws.writing():
                later.start()
                time.sleep(.5)  # it has reached the server, and waits
                started = time.monotonic()
                self.assertEqual(ask("/api/photos")[0], 200)
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual(len(self.log(ws, "choose")), 4)
            later.join(20)
            self.assertEqual(self.log(ws, "choose")[-1]["data"]["areas"], [drawn])

            # Four photos of a screen are asked for at once, while the last screen's choices are written.
            seen = []

            def look(sid):
                seen.append(ask(f"/views/{sid}.jpg{key}", key=False)[0])

            asks = [threading.Thread(target=look, args=(sid,)) for sid in list(ids.values()) * 4]
            for n, thread in enumerate(asks):
                thread.start()
                if n % 3 == 0:
                    area = {"box": [.1, .1, .2 + .01 * n, .2]}
                    self.assertEqual(ask("/api/photos/choose", {"photos": [{"id": ids["bare"], "areas": [area]}]})[0], 200)
            for thread in asks:
                thread.join(30)
            self.assertEqual(seen, [200] * 12)

            workspace.set_fence_policy(ws.root, "private", ["local"])
            sources.set_fences(workspace.open_workspace(ws.root), ids["two"], ["private"], "closed now")
            self.assertEqual(ask(f"/views/{ids['two']}.jpg{key}", key=False)[0], 404)
            self.assertNotIn(ids["two"], ask("/api/photos")[2].decode())

    def test_the_page_has_no_photos_tab_where_no_photo_is_registered(self):
        with patch.dict(os.environ, COLLATOR_CONFIG_DIR=str(self.root / "config")):
            ws = workspace.init(self.root / "empty", "basic")
            self.assertFalse(media.any_registered(ws), "a log with nothing in it yet")
            (self.root / "note.txt").write_text("No photo.\n")
            note = sources.add_paths(ws, [self.root / "note.txt"]).added[0]["id"]
            sources.set_fences(ws, note, ["private"], why="so the log says something")
            self.assertTrue(ws.records_log.stat().st_size)
            app, ask = self.serve(ws)
            self.assertFalse(json.loads(ask("/api/state")[2])["workspace"]["photos"])
            self.assertEqual(json.loads(ask("/api/photos")[2]), {"groups": [], "waiting": 0, "chosen": 0, "left_out": 0})

    def test_a_photo_chosen_from_is_still_found_by_matching_and_in_the_store(self):
        ws, ids, eyes = self.study("store", {"one": (800, 600), "two": (600, 800)})
        photo_areas.choose(ws, {sid: [{"box": [.1, .1, .5, .5]}] for sid in ids.values()})
        media.analyze(ws, transport=eyes)
        found = media.matches(ws, ids["one"] + "#image/obs:2", include_drafts=True)
        self.assertEqual({row["id"].split("#")[0] for row in found["matches"]}, {ids["two"]})
        store.sync(ws)
        view = media.place(ws, parse(ids["one"] + "#image"))
        self.assertEqual(len(view["observations"]), 2)


if __name__ == "__main__":
    unittest.main()
