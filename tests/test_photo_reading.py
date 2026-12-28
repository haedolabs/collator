"""The run that asks a model where photos were taken, from the page and the command: invented pictures and a stand-in model."""
import contextlib
import io
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

from collator import CollatorError, cli, clip_stills, local_batch, media, page, page_regions, photo_reading, photo_regions, photo_seen, photo_sites, workspace
import test_photo_regions
from test_clip_stills import FILMED, film, scene
from test_photo_regions import PARTS, view
from test_photo_seen import Reader, looks, says

Garage = test_photo_regions.RegionTests.__dict__


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class ReadingTests(unittest.TestCase):
    profile = "research-archive"
    setUp, install, take, close, found, places, say, look = (Garage[name] for name in ("setUp", "install", "take", "close", "found", "places", "say", "look"))

    def ready(self, *answers):
        self.install(PARTS, "2.0.0")
        self.reader = Reader(*(answers or [says("hood")]))
        sent = patch.object(local_batch, "sender", lambda ws, step: self.reader)
        sent.start()
        self.addCleanup(sent.stop)

    def waiting(self, model=None):
        state = media._state(self.ws)
        metas, _ = photo_regions.visible(self.ws, state)
        return photo_reading.waiting(self.ws, metas, state, photo_regions.index(self.ws, metas, state), model)

    def run_it(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["media", "regions", "--read", "-w", str(self.ws.root), *argv])
        return code, out.getvalue(), err.getvalue()

    def ended(self):
        until = time.monotonic() + 60
        while photo_reading.progress(self.ws)["running"]:
            self.assertLess(time.monotonic(), until)
            time.sleep(.02)
        return photo_reading.progress(self.ws)

    def test_what_waits_is_what_a_run_reads(self):
        self.ready()
        roof = self.take("08:00:00", view("roof"))
        beside, alone = self.take("08:00:10"), self.take("12:00:00")
        self.close("16:00:00")
        row, = self.waiting()
        self.assertEqual((sorted(row["ids"]), row["photos"], row["clips"], row["checks"], row["closed"], row["minutes"]), (sorted([roof, beside, alone]), 3, 0, 1, 0, 1))
        got = photo_reading.read(self.ws, row["ids"])
        self.assertEqual((got["read"], got["placed"], got["errors"]), (3, 2, []))
        self.assertEqual(self.waiting(), [])
        self.assertEqual(self.waiting("reader"), [])
        self.assertEqual(sorted(self.waiting("another")[0]["ids"]), sorted([beside, alone]), "a model named reads again what another read")

    def test_a_photo_waits_until_it_is_looked_at_twice_where_the_first_look_does_not_place_it(self):
        self.ready(says("hood", 70))
        sid = self.take("12:00:00")
        photo_reading.read(self.ws, [sid])
        self.assertEqual((len(self.reader.asked), len(self.reader.twice), self.waiting()), (1, 1, []))
        for path in (self.ws.cache_dir / "sites" / "seen").iterdir():
            if json.loads(path.read_text()).get("of") == "surface":
                path.unlink()
        row, = self.waiting()
        self.assertEqual(row["ids"], [sid])
        self.assertEqual(photo_reading.read_here(self.ws, row["ids"])["read"], 1)
        self.assertEqual((len(self.reader.asked), len(self.reader.twice), self.waiting()), (1, 2, []), "the first look is not asked for again")

    def test_the_photos_a_look_leans_on_are_looked_at_once_to_see_what_they_are_of(self):
        self.ready(says("unknown", 0))
        self.reader.second = looks("hood")
        labeled, loose = [self.take(f"{hour:02d}:00:00", view("hood")) for hour in (8, 9, 10)], self.take("12:00:00")
        for n, sid in enumerate((*labeled, loose)):
            self.look(sid, 1.0, n / 50)
        row, = self.waiting()
        self.assertEqual((sorted(row["ids"]), row["photos"], row["checks"]), (sorted([*labeled, loose]), 4, 3))
        got = photo_reading.read(self.ws, row["ids"])
        self.assertEqual((got["read"], got["placed"], got["errors"], len(self.reader.asked), len(self.reader.twice)), (4, 0, [], 1, 4))
        self.assertEqual((self.places(loose), sorted(self.found()["photos"][loose]["places"][0]["like"])), ([("hood", None, "alike")], sorted(labeled)))
        self.assertEqual({tuple(self.places(sid)) for sid in labeled}, {(("hood", None, "label"),)})
        self.assertEqual(self.waiting(), [])

    def test_where_only_another_computer_might_answer_nothing_is_read(self):
        self.ready()
        sid = self.take("12:00:00")
        sender = local_batch.LocalOnly(self.ws.root, "read", Mock(return_value={"data": [{"id": "reader"}]}), CollatorError)
        with patch.object(local_batch, "sender", return_value=sender), patch.object(media, "_Originals", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(CollatorError, "Nothing was sent"):
                photo_reading.read_here(self.ws, [sid])
            code, _, err = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("Nothing was sent", err)
        self.assertEqual(photo_seen.on_file(self.ws, photo_regions.visible(self.ws)[0]), {})

    @contextlib.contextmanager
    def cut_short(self, run, answers=0):
        """Five photos read by a sender whose batches answer so many questions in all and then `run` out."""
        self.ready()
        ids = [self.take(f"{hour:02d}:00:00") for hour in range(8, 13)]
        sender, batches = local_batch.LocalOnly(self.ws.root, "read", Mock(return_value={"hub": "local-models", "data": [{"id": "reader", "type": "vlm", "state": "loaded"}]}), CollatorError), []

        def _run(batch):
            batches.append(len(batch))
            for ask in batch:
                if sum(batches) <= answers:
                    ask["answer"] = self.reader("http://localhost:1/v1/chat/completions", ask["body"])
                    ask["done"].set()
            return run(sender)
        with patch.object(local_batch, "sender", return_value=sender), patch.object(sender, "_run", _run), patch.object(local_batch, "GATHER", .01), patch.object(photo_seen, "AT_ONCE", 1):
            yield ids, batches

    def test_a_model_that_falls_silent_ends_the_run_and_the_result_says_how_far_it_came(self):
        with self.cut_short(lambda sender: "Silence.", answers=2) as (ids, batches):
            got = photo_reading.read_here(self.ws, ids)
            self.assertEqual(batches, [1, 1, 1], "nothing is sent after the one that was not answered")
            self.assertEqual({key: got[key] for key in ("asked", "answered", "read", "unasked", "waits", "why", "errors")},
                             dict(asked=3, answered=2, read=2, unasked=2, waits=3, why="Silence.", errors=[]))
        self.assertEqual(len(self.waiting()[0]["ids"]), 3, "and a next run takes up those left")

    def test_a_run_told_to_stop_leaves_the_rest_for_the_next(self):
        with self.cut_short(lambda sender: None, answers=9) as (ids, batches):
            got = photo_reading.read_here(self.ws, ids, stop=lambda: len(batches) == 2)
            self.assertEqual((batches, got["asked"], got["answered"], got["unasked"], got["waits"], got["errors"]), ([1, 1], 2, 2, 3, 3, []))
            self.assertEqual(got["why"], local_batch.STOPPED)

    def test_the_command_says_that_photos_wait(self):
        with self.cut_short(lambda sender: "Silence."):
            code, out, err = self.run_it()
            self.assertIn("Left for a next run: 5 photo(s) or clip(s). Silence.", out)
            self.assertEqual((code, "Silence." in err), (2, True))

    def test_the_page_says_that_photos_wait(self):
        with self.cut_short(lambda sender: "Silence."):
            page_regions.read(self.ws, {key: self.waiting()[0][key] for key in ("map", "subject")})
            self.assertEqual(self.ended()["stopped"], "Silence. 5 photo(s) or clip(s) wait.")

    def test_a_run_of_nothing_asks_nothing(self):
        self.ready()
        self.take("08:00:00")
        self.assertEqual(photo_reading.read(self.ws, [])["read"], 0)
        self.assertEqual(self.reader.asked, [])

    def test_with_no_model_no_picture_is_opened(self):
        self.ready()
        sid = self.take("08:00:00")
        sender = local_batch.LocalOnly(self.ws.root, "read", Mock(side_effect=CollatorError("No model answers.")), CollatorError)
        with patch.object(local_batch, "sender", return_value=sender), patch.object(media, "_Originals", side_effect=AssertionError("opened")):
            with self.assertRaisesRegex(CollatorError, "No model answers"):
                photo_reading.read(self.ws, [sid])

    def test_the_time_said_grows_with_the_count(self):
        with patch.object(media, "label_workers", return_value=8):
            self.assertEqual([photo_reading.minutes(n) for n in (0, 1, 80, 600)], [1, 1, 1, 11])
            self.assertEqual([photo_reading.minutes(0, 249), photo_reading.minutes(600, 249)], [24, 34], "a part takes longer to ask for")

    def test_a_photo_labeled_as_set_apart_and_with_a_region_does_not_wait(self):
        self.ready()
        self.install({**PARTS, "apart": test_photo_regions.MAP["apart"]}, "3.0.0")
        part = self.take("08:00:00", view("roof", view="part"))
        self.assertEqual((self.found()["photos"][part]["apart"], self.places(part), self.waiting()), ("part", [("roof", None, "label")], []), "no run would read it")

    def test_the_time_said_follows_what_the_last_run_took(self):
        self.ready(says("unknown", 0))
        for hour in range(8, 13):
            self.take(f"{hour:02d}:00:00")
        ids = self.waiting()[0]["ids"]
        with patch.object(photo_reading, "EACH", 480), patch.object(photo_reading, "MEASURED", 15), patch.object(media, "label_workers", return_value=1):
            self.assertEqual(self.waiting()[0]["minutes"], 120, "a photo never looked at may take three looks")
            with patch.object(photo_seen, "time", Mock(monotonic=Mock(side_effect=[0.0, 3600.0]))):
                got = photo_reading.read(self.ws, ids[:1])
            self.assertEqual(got["took"], {"looks": 3, "parts": 0, "seconds": 3600.0})
            self.assertEqual(self.waiting()[0]["minutes"], 96, "too few to measure by")
            photo_reading._measured(self.ws, {"looks": 15, "parts": 0, "seconds": 14400.0})
            self.assertEqual(self.waiting()[0]["minutes"], 192)
            photo_reading._kept(self.ws).write_text("[]")
            self.assertEqual(self.waiting()[0]["minutes"], 96)

    def test_a_run_says_how_much_longer_it_takes_at_its_own_pace(self):
        now = [0.0]
        with patch.object(photo_reading.time, "monotonic", lambda: now[0]):
            left, said = photo_reading.reckoner(), []
            for now[0], what, done, of in ((60, "clips", 2, 2), (300, "views", 5, 100), (660, "views", 10, 100), (6060, "views", 100, 100)):
                said.append(left(what, done, of))
        self.assertEqual(said, [0, None, 90, 0])

    def test_a_photo_labeled_with_a_region_that_has_parts_waits_until_its_part_is_read(self):
        self.ready(says("hood"), says("hood"), says("roof"))
        front, roof, alone = self.take("08:00:00", view("front")), self.take("12:00:00", view("roof")), self.take("16:00:00")
        row, = self.waiting()
        self.assertEqual((sorted(row["ids"]), row["photos"], row["parts"], row["checks"]), (sorted([front, roof, alone]), 3, 1, 1))
        with patch.object(media, "label_workers", return_value=1), patch.object(photo_seen, "AT_ONCE", 1):
            self.assertIn("To read: 3 photo(s) and 0 clip(s), 1 of them for the part they show, about 1 min.", self.run_it("--subject", "S")[2])
        self.assertEqual(self.places(front), [("hood", None, "label")])
        self.assertEqual(self.waiting(), [], "a label narrowed is not read again")
        self.assertEqual(self.waiting("another")[0]["parts"], 1, "unless another model is named")

    def test_labeled_photos_alone_wait_to_be_looked_at_once(self):
        self.ready()
        roof = self.take("08:00:00", view("roof"))
        row, = self.waiting()
        self.assertEqual((row["ids"], row["photos"], row["checks"], row["parts"]), ([roof], 1, 1, 0))
        photo_reading.read(self.ws, row["ids"])
        self.assertEqual((len(self.reader.asked), len(self.reader.twice), self.waiting()), (0, 1, []))

    def test_a_part_that_has_parts_of_its_own_is_not_asked_for_again(self):
        self.ready()
        sid = self.take("08:00:00", view("front"))
        state = media._state(self.ws)
        metas, _ = photo_regions.visible(self.ws, state)
        found = photo_regions.index(self.ws, metas, state)
        found["photos"][sid]["places"] = [{"region": "door", "side": None, "basis": "label", "narrowed": {"basis": "seen", "from": "front", "sure": .97}}]
        with patch.object(photo_seen, "on_file", return_value={sid + "#image": {"model": "reader"}}) as asked:
            self.assertEqual(photo_reading.waiting(self.ws, metas, state, found), [])
        self.assertEqual(asked.call_args[0][3], {sid: "front"})

    def test_a_run_says_how_many_it_narrowed(self):
        self.ready()
        self.take("08:00:00", view("front"))
        page_regions.read(self.ws, {key: self.waiting()[0][key] for key in ("map", "subject")})
        self.assertEqual(self.ended()["result"], {"read": 1, "placed": 0, "narrowed": 1, "closed": 0, "unscanned": 0, "errors": 0})
        self.assertIn("(0 by a person, 1 narrowed to a part by a local model)", self.regions())
        self.take("12:00:00", view("front"))
        self.assertIn("Read by a local model: 1 picture(s), 0 of them placed and 1 narrowed to a part of their region.", self.run_it()[1])

    def regions(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["media", "regions", "--no-compare", "-w", str(self.ws.root)])
        return out.getvalue()

    @unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
    def test_clips_are_scanned_before_they_are_read(self):
        self.ready()
        path = film(self.root / "clip.mp4", scene(self.root / "one.ppm", 1), 2, "boxblur=10:2:enable='lt(t,1)'")
        sid = media.add(self.ws, [path], "S", package="garage")["captures"][0]["source_id"]
        row, = self.waiting()
        self.assertEqual((row["ids"], row["clips"], row["photos"], row["unscanned"]), ([sid], 1, 0, 1))
        told = []
        got = photo_reading.read(self.ws, row["ids"], progress=lambda *a: told.append(a))
        self.assertEqual((got["read"], got["unscanned"], [what for what, _, _ in told]), (1, 0, ["clips", "views"]))
        self.assertEqual((self.places(sid), self.waiting()), ([("hood", None, "seen")], []))
        with patch.object(clip_stills, "on_file", return_value={}), patch.object(clip_stills, "catch_up", return_value={"errors": [{"source_id": sid, "reason": "damaged"}]}):
            got = photo_reading.read(self.ws, [sid])
        self.assertEqual((got["unscanned"], got["errors"][0]["reason"]), (0, "damaged"))

    def stopped_between_stills(self, basis, *before):
        """A clip of two stills whose run stops once the first is read, then the run after it."""
        self.ready(*before, CollatorError("The model stopped."), says("hood"))
        path = film(self.root / "clip.mp4", scene(self.root / "one.ppm", 1), 2, "null")
        sid = media.add(self.ws, [path], "S", package="garage")["captures"][0]["source_id"]
        scan = {sid: {"tracks": [{"stills": [{"at_ms": at, "sharp": .9, "steady": .9}]} for at in (200, 1200)]}}
        with patch.object(clip_stills, "on_file", lambda ws, metas: {one: scan[one] for one in metas}), patch.object(clip_stills, "catch_up", return_value={"errors": []}), \
                patch.object(media, "label_workers", return_value=1):
            got = photo_reading.read(self.ws, [sid])
            self.assertEqual((got["read"], len(got["errors"]), self.places(sid)), (1, 1, [("hood", None, basis)]))
            self.assertEqual([row["ids"] for row in self.waiting()], [[sid]])
            got = photo_reading.read(self.ws, [sid])
            self.assertEqual((got["read"], got["errors"]), (1, []), "only the other still is asked about")
            self.assertEqual(self.waiting(), [])

    @unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
    def test_a_clip_read_in_part_waits_for_its_other_stills(self):
        self.stopped_between_stills("seen", says("hood"))

    @unittest.skipUnless(FILMED, "clips are read on macOS, and drawn with ffmpeg")
    def test_a_labeled_clip_read_in_part_for_its_part_waits_too(self):
        with patch.object(photo_regions, "_read", return_value=(None, [("front", None, "label")])):
            self.stopped_between_stills("label", says("hood"), says("hood"))

    def test_the_command_says_what_came_of_it(self):
        self.ready(says("hood"), says("unknown", 0))
        self.take("08:00:00")
        self.take("12:00:00")
        self.assertEqual(self.run_it("--subject", "nobody")[1], "No photo or clip is left to read: each is placed, or was read already.\n")
        code, out, err = self.run_it()
        self.assertEqual((code, out), (0, "Read by a local model: 2 picture(s), 1 of them placed. Where each was taken: collator media regions\n"))
        self.assertIn("To read: 2 photo(s) and 0 clip(s), about 1 min.", err)
        got = json.loads(self.run_it("--json")[1])
        self.assertEqual({key: got[key] for key in ("read", "placed", "errors", "closed", "unscanned", "fenced")}, dict(read=0, placed=0, errors=[], closed=0, unscanned=0, fenced=0))
        self.assertEqual(json.loads(self.run_it("--json", "--model", "another")[1])["read"], 2)

    def test_the_page_starts_one_run_and_follows_it(self):
        self.ready()
        workspace.set_fence_policy(self.ws.root, "health", ["local"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.take("08:00:00", fences=["health"])
        sid = self.take("12:00:00")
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
                    return e.code, e.read()

        self.assertEqual(ask("/api/regions")[1]["unread"][0]["closed"], 0, "what the page holds back is not counted either")
        seen = ask("/api/regions?fenced=1")[1]
        row, = seen["unread"]
        self.assertEqual((row["photos"], row["closed"], seen["reading"]["running"]), (1, 1, False))
        self.assertNotIn("ids", row)
        this = {"map": row["map"], "subject": row["subject"]}
        self.assertEqual(ask("/api/regions/read", this, "nope")[0], 403)
        self.assertEqual(ask("/api/regions/read", key="nope")[0], 403)
        self.assertNotEqual(ask("/api/regions/read", {**this, "subject": "nobody"})[0], 200)
        gate, answer = threading.Event(), self.reader
        self.reader = Mock(side_effect=lambda url, payload=None: (payload is None or gate.wait(30)) and answer(url, payload), refused=None)
        self.assertTrue(ask("/api/regions/read", this)[1]["running"])
        self.assertTrue(ask("/api/regions/read", this)[1]["running"], "a second start follows the first")
        self.assertTrue(ask("/api/regions/read")[1]["running"])
        gate.set()
        self.assertEqual(self.ended()["result"], {"read": 1, "placed": 1, "narrowed": 0, "closed": 0, "unscanned": 0, "errors": 0})
        self.assertEqual(len(answer.asked), 1)
        self.assertEqual(self.places(sid), [("hood", None, "seen")])
        self.assertEqual(ask("/api/regions")[1]["unread"], [])

    def test_a_run_that_fails_says_why(self):
        self.ready(CollatorError("The model stopped."))
        self.take("08:00:00")
        page_regions.read(self.ws, {key: self.waiting()[0][key] for key in ("map", "subject")})
        self.assertEqual(self.ended()["stopped"], "1 photo(s) or clip(s) could not be read: The model stopped.")

    def test_the_sites_take_a_place_as_soon_as_it_is_read(self):
        self.ready()
        one = self.take("08:00:00")
        state = media._state(self.ws)
        metas, _ = photo_regions.visible(self.ws, state)
        self.assertEqual(photo_sites._regions(self.ws, metas, state)[0][one]["places"], [])
        photo_seen.read(self.ws)
        self.assertEqual([p["region"] for p in photo_sites._regions(self.ws, metas, state)[0][one]["places"]], ["hood"])


if __name__ == "__main__":
    unittest.main()
