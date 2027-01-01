"""Time-lapses on the page, over a made-up engine: what the list of sites says of them, their pictures' addresses, a
person's answers and the step that undoes each, the video, what a fence keeps back, and how the page's script plays one."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import test_page_sites
from collator import CollatorError, hub, page, page_days, page_frames, page_labels, page_lapse, page_sites, photo_auto, photo_lapse, photo_series, photo_sites, photo_sweeps

FIRST, SECOND = "site-000000000000", "site-000000000001"
NAME = "time-lapse-2026-05-06-070809-0a1b2c3d.mp4"


def scripted(source, names, body, waits=False):
    """What `body` gives when it is run after these values and functions of a page's script. One that `waits` is the inside
    of an async function: what it returns is known only after the script itself has ended, and is told on the error output."""
    parts = [(re.search(rf"^const {name} = .*?;$", source, re.M | re.S) or re.search(rf"^function {name}\(.*?^}}", source, re.M | re.S))[0] for name in names]
    body = f"(async () => {{ {body} }})().then(got => console.log(JSON.stringify(got)), e => console.log('failed: ' + e))" if waits else body
    made = subprocess.run(["osascript", "-l", "JavaScript", "-e", "\n".join([*parts, body])], capture_output=True, text=True, timeout=60)
    if made.returncode or (waits and made.stderr.startswith("failed: ")):
        raise AssertionError(made.stderr)
    return json.loads(made.stderr if waits else made.stdout)


class Lapse:
    """Time-lapses as the engine gives them: a picture of each day of a made-up site, by what was said of its days."""

    def __init__(self, folder):
        self.folder, self.said, self.calls, self.fails, self.waits, self.behind, self.before = folder, {}, [], {}, set(), set(), []
        self.why, self.run, self.broken, self.asked = {}, {"running": False, "done": 0, "of": 0}, set(), []

    def of(self, ws, site):
        self.calls.append(("of", site["id"]))
        if site["id"] in self.fails:
            raise self.fails[site["id"]]
        by = {}
        for view in site["views"]:
            if view["day"]:
                by.setdefault(view["day"], []).append(view)
        if len(by) < photo_lapse.LEAST:
            return None
        if site["id"] in self.waits:
            return {"ready": False, "days": len(by)}
        shown, left, alternates = [], [], []
        for day, views in sorted(by.items()):
            word = self.said.get((site["anchor"], day), "none")
            view = next((v for v in views if v["view"] == word), views[0])
            row = {**{key: view[key] for key in ("view", "source", "at_ms", "kind", "when", "day")}, "of": len(views), "frame": False, "said": word != "none"}
            if word:
                alternates.extend({**row, **v, "said": False} for v in views if v is not view)
            shown.append(row) if word else left.append({**row, "why": self.why.get((site["anchor"], day), "said")})
        return {"ready": True, "behind": site["id"] in self.behind, "mark": self.mark(site), "window": site["window"]["close"], "days": len(by),
                "first": shown[0]["day"] if shown else None, "last": shown[-1]["day"] if shown else None, "pictures": shown, "alternates": alternates, "left_out": left}

    def mark(self, site):
        return hashlib.sha256(json.dumps([site["id"], sorted((day, view) for (anchor, day), view in self.said.items() if anchor == site["anchor"])], default=str).encode()).hexdigest()[:12]

    def picture(self, ws, site, mark, view, how="normalized", side=1080):
        self.calls.append(("picture", site["id"], mark, view, how, side))
        if mark != self.mark(site):
            raise CollatorError("The pictures of this time-lapse have changed.")
        return b"\xff\xd8 " + how.encode()

    def in_background(self, ws, sites, first=False):
        self.asked.append(([site["id"] for site in sites], first))
        return self.progress(ws)

    def progress(self, ws):
        return dict(self.run)

    def failed(self, ws, site):
        return site["id"] in self.broken

    def catch_up(self, ws, progress=None, sites=None):
        sites = photo_sites.index(ws)["sites"] if sites is None else sites
        todo = [site["id"] for site in sites if site["id"] in self.waits | self.behind]
        self.calls.append(("catch_up", [site["id"] for site in sites]))
        errors = [{"site": one, "reason": "The helper stopped."} for one in todo if one in self.broken]
        for one in todo:
            if one not in self.broken:
                self.waits.discard(one)
                self.behind.discard(one)
        return {"made": len(todo) - len(errors), "of": len(todo), "errors": errors}

    def answer(self, ws, site, day, view=None, take_back=False, why=None, by=None, modality=None):
        if not photo_lapse.DAY.fullmatch(day):
            raise CollatorError("Name a day as 2026-05-03.")
        self.calls.append(("answer", site["anchor"], day, view, take_back, why))
        return self.say((site["anchor"], day), "none" if take_back else view)

    def put_back(self, ws, steps, why=None, by=None):
        self.calls.append(("put_back", steps, why))
        (step,) = steps
        return self.say(*self.before[step["word"]])

    def say(self, key, word):
        was = self.said.pop(key, "none")
        if word != "none":
            self.said[key] = word
        if was == word:
            return {"changed": 0, "undo": []}
        self.before.append((key, was))
        return {"changed": 1, "undo": [{"view": key[0], "anchor": key[0], "word": len(self.before) - 1, "stands": was != "none"}]}

    def film(self, ws, site, mark, how="normalized", by=None):
        self.calls.append(("film", site["id"], mark, how))
        self.folder.mkdir(exist_ok=True)
        (self.folder / NAME).write_bytes(b"0123456789")
        return {"name": NAME, "path": str(self.folder / NAME), "seconds": 4.0, "bytes": 10}

    def patch(self, case):
        for name in ("of", "picture", "answer", "put_back", "film", "in_background", "progress", "failed", "catch_up"):
            patched = mock.patch.object(photo_lapse, name, getattr(self, name))
            patched.start()
            case.addCleanup(patched.stop)
        return self


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class LapseTests(unittest.TestCase):
    add = test_page_sites.SitesTests.add

    def setUp(self):
        test_page_sites.SitesTests.setUp(self)
        self.lapse = Lapse(self.ws.root / "exports").patch(self)
        done = mock.patch.object(photo_sites, "in_background", return_value={"running": False})
        done.start()
        self.addCleanup(done.stop)

    def serve(self, app=None):
        server, url = page.start(app or page.App(self.ws))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base, _, token = url.partition("/?t=")

        def ask(path, body=None, key=token, **headers):
            data = None if body is None else json.dumps(body).encode()
            asked = urllib.request.Request(base + path.replace("TOKEN", key), data, {"X-Collator-Token": key, "Content-Type": "application/json", **headers})
            try:
                with urllib.request.urlopen(asked, timeout=20) as r:
                    return r.status, r.read(), r.headers
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, e.read(), e.headers
        return ask

    def rows(self):
        return {row["id"]: row["lapse"] for row in page_sites.listing(self.ws)["sites"]}

    def test_a_listing_says_which_sites_have_a_time_lapse(self):
        mark = self.lapse.of(self.ws, page_sites._index(self.ws, False)["sites"][0])["mark"]
        self.assertEqual(self.rows()[FIRST], {"mark": mark, "ready": True, "behind": False, "pictures": 2, "days": 2, "first": "2026-01-02", "last": "2026-02-03"})
        self.lapse.waits.add(SECOND)
        self.assertEqual(self.rows()[SECOND], {"mark": None, "ready": False, "behind": False, "pictures": 0, "days": 2, "first": None, "last": None})
        self.engine.groups[0] = self.views[:2]
        self.assertIsNone(self.rows()[FIRST], "two pictures of one day show no change")

    def test_a_site_whose_time_lapse_fails_is_listed_without_one(self):
        for failed in (CollatorError("not ready"), KeyError("day"), OSError("gone")):
            self.lapse.fails[FIRST] = failed
            rows = self.rows()
            self.assertIsNone(rows[FIRST])
            self.assertEqual(rows[SECOND]["pictures"], 2)
            self.assertIsNone(page_sites.one(self.ws, FIRST)["lapse"])

    def test_a_time_lapse_comes_with_the_name_of_its_site(self):
        self.engine.also[0] = ["site-0000000000aa"]
        got = page_lapse.one(self.ws, "site-0000000000aa")
        self.assertEqual((got["id"], got["number"], got["name"], got["place"]["region"], got["ready"], got["days"]), (FIRST, 1, "Door", "door", True, 2))
        self.assertEqual([p["view"] for p in got["pictures"]], [self.views[0], self.views[2]])
        self.assertNotIn("views", got)
        self.assertEqual(page_sites.one(self.ws, FIRST)["lapse"]["pictures"], 2, "a site opened by its address knows of its time-lapse")
        self.engine.groups[0] = self.views[:2]
        page_sites.listing(self.ws)
        with self.assertRaisesRegex(CollatorError, "too few days"):
            page_lapse.one(self.ws, FIRST)
        with self.assertRaisesRegex(CollatorError, "no longer there"):
            page_lapse.one(self.ws, "site-0000000000ff")

    def test_commands_consolidate_the_same_place_and_accept_either_id(self):
        def read(*args):
            code, text = test_page_sites.run("media", "timelapse", *args, "-w", str(self.ws.root), "--json")
            self.assertEqual(code, 0, text)
            return json.loads(text)

        both, = read()["time_lapses"]
        self.assertEqual(both["members"], [FIRST, SECOND])
        self.assertEqual((both["days"], both["first"], both["last"]), (4, "2026-01-02", "2026-03-05"))
        self.assertEqual(read(SECOND)["mark"], both["mark"])
        self.assertEqual([r["site"] for r in read(FIRST)["pictures"]], [FIRST, FIRST, SECOND, SECOND])
        code, text = test_page_sites.run("media", "timelapse", SECOND, "--all-photos", "-w", str(self.ws.root))
        self.assertEqual(code, 0, text)
        self.assertIn("5 pictures on 4 of 4 dates", text)
        self.assertEqual(text.count("one of 2"), 2)
        self.assertEqual(read(FIRST, "--prepare")["prepared"]["errors"], [])

    def test_the_commands_list_time_lapses_and_take_a_persons_word(self):
        self.engine.places.clear()
        w = ["-w", str(self.ws.root)]
        run = lambda *args: test_page_sites.run("media", "timelapse", *args, *w)  # noqa: E731
        self.lapse.waits.add(SECOND)
        code, out = run()
        self.assertEqual((code, out), (0, f"  {FIRST}  Site 1  S01: 2 pictures on 2 of 2 dates, 2026-01-02 to 2026-02-03\n"
                                          f"  {SECOND}  Site 2  S01: 0 pictures on 0 of 2 dates, alignment pending\n"
                                          "Still to be made: 1. Make them with: collator media timelapse --prepare\n"))
        self.assertEqual([(row["site"], row["ready"], row["behind"]) for row in json.loads(run("--json")[1])["time_lapses"]], [(FIRST, True, False), (SECOND, False, True)])
        self.assertEqual(json.loads(run("--json", "--subject", "nobody")[1])["time_lapses"], [])
        self.assertIn("No site has dated pictures of several days", run("--subject", "nobody")[1])
        got = json.loads(run("--prepare", "--json")[1])
        self.assertEqual((got["prepared"], all(row["ready"] for row in got["time_lapses"])), ({"made": 1, "of": 1, "errors": []}, True))
        self.lapse.behind.add(FIRST)
        self.lapse.broken.add(FIRST)
        out = run(FIRST, "--prepare")[1]
        self.assertIn("alignment pending.\n", out)
        self.assertIn(f"  {FIRST} could not be made: The helper stopped.\n", out)
        self.assertEqual(self.lapse.calls[-2:], [("catch_up", [FIRST]), ("of", FIRST)])
        self.assertIn(f"Make them with: collator media timelapse {FIRST} --prepare", run(FIRST)[1])
        self.assertEqual(run(FIRST, "--video"), (2, "error: The helper stopped.\n"), "one that is behind is not saved as if it were not")
        self.lapse.broken.clear()
        self.lapse.behind.clear()
        self.assertEqual(run(FIRST, "--leave-out", "2026-01-02", "--why", "a shadow"), (0, "2026-01-02: left out.\n"))
        said = lambda: [call for call in self.lapse.calls if call[0] == "answer"][-1]  # noqa: E731
        self.assertEqual(said(), ("answer", self.views[0], "2026-01-02", None, False, "a shadow"))
        self.assertEqual(run(FIRST, "--leave-out", "2026-01-02", "--why", "a shadow"), (0, "2026-01-02: it stood so already.\n"))
        self.assertIn("  2026-01-02  not shown: left out by a person\n", run(FIRST)[1])
        self.assertEqual(run(FIRST, "--undo", "2026-01-02", "--why", "it is fine"), (0, "2026-01-02: what was said of it is taken back.\n"), "nothing is asked for where it needs no making")
        self.lapse.behind.add(FIRST)
        self.assertIn(f"\nMake it again with: collator media timelapse {FIRST} --prepare\n", run(FIRST, "--show", self.ids[1], "--why", "sharper")[1])
        self.assertEqual(run(FIRST, "--show", self.ids[0], "--why", "sharper", "--prepare"), (0, "2026-01-02: that picture is shown.\n"), "made again at once")
        self.assertEqual((self.lapse.behind, self.lapse.calls[-2]), (set(), ("catch_up", [FIRST])))
        self.lapse.behind.add(FIRST)
        self.lapse.broken.add(FIRST)
        self.assertIn("\nIt could not be made again: The helper stopped.\n", run(FIRST, "--show", self.ids[1], "--why", "sharper", "--prepare")[1])
        self.lapse.behind.clear()
        self.lapse.broken.clear()
        self.assertEqual(json.loads(run(FIRST, "--show", self.ids[0], "--why", "sharper", "--prepare", "--json")[1])["prepared"], {"made": 0, "of": 0, "errors": []})
        self.assertEqual(run(FIRST, "--undo", "2026-01-02", "--why", "it is fine")[0], 0)
        self.assertIn("2026-01-02: nothing was said of it.", run(FIRST, "--undo", "2026-01-02", "--why", "it is fine")[1])
        self.assertIn("2026-01-02: that picture is shown.", run(FIRST, "--show", self.ids[1], "--why", "sharper")[1])
        self.assertEqual(said(), ("answer", self.views[0], "2026-01-02", self.views[1], False, "sharper"))
        self.assertIn(f"  2026-01-02  {self.views[1]}  chosen by a person\n", run(FIRST)[1])
        row = lambda day, view, of, **more: {"day": day, "view": view, "of": of, "said": False, **more}  # noqa: E731
        found = {"ready": True, "behind": True, "days": 5, "first": "2026-01-02", "last": "2026-01-05",
                 "pictures": [row("2026-01-02", "src-a", 3), row("2026-01-05", "src-b", 1)],
                 "left_out": [row("2026-01-07", "src-c", 2, why="coming", said=True), row("2026-01-08", "src-d", 1, why="blurred"), row("2026-01-09", "src-e", 4, why="part")]}
        with mock.patch.object(photo_series, "plan", return_value={**found, "lead": FIRST, "shown": 2}):
            for line in ("2026-01-02  src-a  the best of 3", "2026-01-05  src-b  the only one", "2026-01-08  not shown: blurred; the only one is src-d", "2026-01-09  not shown: shows only part of the place; the best of 4 is src-e",
                         "2026-01-07  not shown: chosen by a person, to be shown once it is lined up; it is src-c"):
                self.assertIn(f"  {line}\n", run(FIRST)[1])
        self.assertEqual(json.loads(run(FIRST, "--show", self.views[1], "--why", "sharper", "--json")[1]), {"changed": 0, "undo": [], "site": FIRST, "day": "2026-01-02"})
        def film(ws, sites, seq, mark, how):
            lead = next(s for s in sites if s["id"] == seq["lead"])
            self.assertEqual(seq["mark"], mark)
            return self.lapse.film(ws, lead, mark, how)
        with mock.patch.object(photo_lapse, "series_film", side_effect=film) as render:
            self.assertEqual(run(FIRST, "--video")[1], f"Saved: {self.ws.root / 'exports' / NAME} (4 s, 0.0 MB). Beside it, a list of the pictures it was made from.\n")
            self.assertEqual((self.lapse.calls[-1][0], self.lapse.calls[-1][3]), ("film", "normalized"))
            self.assertEqual(json.loads(run(FIRST, "--video", "--original", "--all-photos", "--json")[1])["name"], NAME)
            self.assertEqual(self.lapse.calls[-1][3], "original")
            self.assertEqual(len(render.call_args.args[2]["pictures"]), 3)
        calls = [call for call in self.lapse.calls if call[0] in ("answer", "film")]
        for wrong in (("--video",), (FIRST, "--original"), (FIRST, "--show", self.ids[4], "--why", "x"), (FIRST, "--show", "a photo", "--why", "x"), (FIRST, "--show", self.ids[1]),
                      (FIRST, "--leave-out", "2026-01-02"), (FIRST, "--leave-out", "2026-01-02", "--why", " "), (FIRST, "--leave-out", "", "--why", "x"), (FIRST, "--undo", "", "--why", "x"), (FIRST, "--show", "", "--why", "x"), ("site-0000000000ff",), (SECOND, "--show", self.ids[5], "--why", "no date")):
            with self.subTest(wrong=wrong):
                self.assertEqual(run(*wrong)[0], 2)
        self.assertEqual([call for call in self.lapse.calls if call[0] in ("answer", "film")], calls)
        self.engine.groups = [self.views[:2], self.views[3:]]
        self.assertIn("That place has pictures of one day alone", run(FIRST)[1])

    def test_the_list_starts_the_time_lapses_once_the_pictures_are_lined_up(self):
        lining, making = {"running": True, "done": 3, "of": 9}, {"running": True, "done": 1, "of": 2}
        self.lapse.run = {**making, "stopped": "One could not be made."}
        with mock.patch.object(photo_sites, "in_background", return_value=lining), mock.patch.object(photo_sites, "progress", return_value=lining):
            self.assertEqual((page_sites.listing(self.ws)["run"], page_sites.progress(self.ws), self.lapse.asked), (lining, lining, []))
        read = {"running": False, "done": 9, "of": 9, "stopped": "One photo could not be read."}
        with mock.patch.object(photo_sites, "in_background", return_value=read), mock.patch.object(photo_sites, "progress", return_value=read):
            both = {**making, "what": "lapses", "stopped": "One photo could not be read. One could not be made."}
            self.assertEqual(page_sites.listing(self.ws)["run"], both)
            self.assertEqual(self.lapse.asked, [([FIRST, SECOND], False)])
            self.assertEqual((page_sites.progress(self.ws), len(self.lapse.asked)), (both, 1), "asking how far it is starts nothing")
        with mock.patch.object(photo_lapse, "in_background", side_effect=OSError("The disk is full.")):
            got = page_sites.listing(self.ws)
        self.assertEqual((len(got["sites"]), got["run"]["running"], got["run"]["stopped"]), (2, False, "The time-lapses could not be made: The disk is full."))

    def test_the_run_after_intake_is_followed_while_it_has_yet_to_make_them(self):
        now = {"running": True, "done": 4, "of": 6, "step": "pictures", "waits": False, "doing": "cutting the pictures of each site"}
        with mock.patch.object(photo_auto, "ahead", side_effect=lambda ws, step: now if step == "lapse" else None):
            both = {**now, "what": "lapses"}
            self.assertEqual((page_sites.listing(self.ws)["run"], page_sites.progress(self.ws), self.lapse.asked), (both, both, []))
            self.lapse.waits.add(SECOND)
            self.lapse.run = {"running": False, "done": 0, "of": 0, "stopped": "Another time-lapse run is working in this workspace."}
            got = page_lapse.one(self.ws, SECOND)
            self.assertEqual((got["coming"], "stopped" in got, self.lapse.asked), (True, False, [([SECOND], True)]), "the one asked for goes first, and waits where that run is at it")
            self.lapse.run = {"running": True, "done": 1, "of": 2}
            self.assertEqual(page_sites.progress(self.ws), {**self.lapse.run, "what": "lapses"})

    def test_a_list_asked_again_for_the_time_lapses_alone_keeps_its_sites(self):
        ask = self.serve()
        self.assertEqual(ask("/api/sites")[0], 200)
        with mock.patch.object(page_sites, "_gathered", side_effect=AssertionError("worked out again")):
            self.assertEqual([row["id"] for row in json.loads(ask("/api/sites?kept=1")[1])["sites"]], [FIRST, SECOND])
        with mock.patch.object(page_sites, "_gathered", side_effect=CollatorError("worked out again")):
            self.assertEqual(ask("/api/sites")[0], 400)

    def test_a_time_lapse_still_to_be_made_goes_before_the_others(self):
        self.lapse.run = {"running": True, "done": 0, "of": 2}
        self.assertEqual((page_lapse.one(self.ws, SECOND)["coming"], self.lapse.asked), (False, []), "one that is there starts nothing")
        self.lapse.waits.add(SECOND)
        got = page_lapse.one(self.ws, SECOND)
        self.assertEqual((got["ready"], got["coming"], got["lining"], self.lapse.asked), (False, True, False, [([SECOND], True)]))
        self.lapse.waits.clear()
        self.lapse.behind.add(SECOND)
        got = page_lapse.one(self.ws, SECOND)
        self.assertEqual((got["ready"], got["behind"], got["coming"], len(got["pictures"])), (True, True, True, 2), "the last one stands meanwhile")
        self.lapse.broken.add(SECOND)
        self.lapse.run["stopped"] = "One could not be made."
        got = page_lapse.one(self.ws, SECOND)
        self.assertEqual((got["coming"], got["stopped"]), (False, "One could not be made."), "what cannot be made is not waited for")
        asked = len(self.lapse.asked)
        with mock.patch.object(photo_sites, "progress", return_value={"running": True, "done": 1, "of": 9}):
            got = page_lapse.one(self.ws, SECOND)
        self.assertEqual((got["coming"], got["lining"], len(self.lapse.asked)), (False, True, asked), "where the pictures lie may still change")

    def test_the_page_serves_a_time_lapse_and_holds_back_what_a_fence_does(self):
        held = self.add(20, "2026-05-05T09:00:00", fences=["private"])
        self.engine.groups[0].append(held + "#image")
        ask, sid = self.serve(), self.ids[0]
        self.assertEqual(ask(f"/api/sites/lapse?site={FIRST}", key="nope")[0], 403)
        plain, whole = (json.loads(ask(f"/api/sites/lapse?site={FIRST}{more}")[1]) for more in ("", "&fenced=1"))
        self.assertEqual(([p["source"] for p in plain["pictures"]], [p["source"] for p in whole["pictures"]]), ([sid, self.ids[2]], [sid, self.ids[2], held]))
        shown = f"/views/{FIRST}-normalized-{plain['mark']}-{sid}?t=TOKEN&side=800"
        status, data, headers = ask(shown)
        self.assertEqual((status, data, headers["Content-Type"], headers["Cache-Control"]), (200, b"\xff\xd8 normalized", "image/jpeg", "no-store"))
        self.assertEqual(self.lapse.calls[-1], ("picture", FIRST, plain["mark"], self.views[0], "normalized", 800))
        self.assertEqual(ask(shown.replace("normalized", "original"))[1], b"\xff\xd8 original")
        self.assertEqual(ask(shown, key="nope")[0], 403)
        drawn = lambda: [call for call in self.lapse.calls if call[0] == "picture"]  # noqa: E731
        calls = drawn()
        for wrong in (shown.replace("normalized", "bent"), shown.replace("side=800", "side=801"), shown.replace("&side=800", ""), shown.replace(plain["mark"], plain["mark"][:-1]),
                      shown.replace(sid, self.ids[4]), shown.replace(sid, held), shown.replace(sid, "src-000000000000"), shown.replace(sid, sid + "-100"), shown.replace(FIRST, "site-0000000000ff")):
            self.assertEqual(ask(wrong)[0], 404, wrong)
        self.assertEqual(drawn(), calls, "what the site does not hold is never drawn")
        self.assertEqual(ask(shown.replace(plain["mark"], "0" * 12))[0], 404, "a time-lapse that has changed since")
        self.assertEqual(ask(shown.replace(sid, held) + "&fenced=1")[0], 200)

    def test_a_frame_that_only_the_time_lapse_holds_is_served(self):
        ask, found, sid = self.serve(), self.lapse.of, self.ids[0]

        def of(ws, site):
            out = found(ws, site)
            out["pictures"][0] = {**out["pictures"][0], "view": f"{sid}#frame:500", "at_ms": 500, "frame": True}
            return out

        with mock.patch.object(photo_lapse, "of", of):
            mark = json.loads(ask(f"/api/sites/lapse?site={FIRST}")[1])["mark"]
            path = f"/views/{FIRST}-normalized-{mark}-{sid}-500?t=TOKEN&side=800"
            self.assertEqual([ask(one)[0] for one in (path, path.replace("-500?", "-501?"))], [200, 404])

    def test_a_still_of_a_clip_is_named_by_its_moment(self):
        still = page_lapse.PICTURE.fullmatch(f"/views/{FIRST}-original-0123456789ab-{self.ids[0]}-12340")
        self.assertEqual(still.groups(), (FIRST, "original", "0123456789ab", self.ids[0], "12340"))

    def test_an_answer_comes_back_with_the_step_that_undoes_it(self):
        anchor, day = self.views[0], "2026-01-02"
        got = page_lapse.answer(self.ws, {"site": FIRST, "day": day, "view": self.views[1]})
        self.assertEqual(got, {"undo": [{"to": "/api/sites/lapse", "body": {"put_back": [{"view": anchor, "anchor": anchor, "word": 0, "stands": False}]}}], "site": FIRST})
        self.assertEqual(self.lapse.calls[-1][1:5], (anchor, day, self.views[1], False))
        self.assertTrue(self.lapse.calls[-1][5], "the log says where the word was given")
        left = page_lapse.answer(self.ws, {"site": FIRST, "day": day, "view": None})
        self.assertEqual([p["day"] for p in page_lapse.one(self.ws, FIRST)["pictures"]], ["2026-02-03"], "a person may leave too few to play")
        back = page_lapse.answer(self.ws, {**left["undo"][0]["body"], "site": None, "more": False})  # as the tab's Undo sends it, where the site is no longer open
        self.assertEqual((self.lapse.said, back["site"], len(back["undo"])), ({(anchor, day): self.views[1]}, FIRST, 1))
        self.assertTrue(self.lapse.calls[-1][2], "and the log says that it was undone there")
        page_lapse.answer(self.ws, {**got["undo"][0]["body"], "site": None, "more": False})
        self.assertEqual(self.lapse.said, {})
        self.assertEqual(page_lapse.answer(self.ws, {"site": FIRST, "day": day, "view": None, "take_back": True})["undo"], [], "nothing was said of that day")
        self.assertIsNone(page_lapse.answer(self.ws, {"site": FIRST, "day": day, "view": None, "more": True})["site"])

    def test_what_says_nothing_of_a_day_never_reaches_the_engine(self):
        held = self.add(20, "2026-05-05T09:00:00", fences=["private"])
        good = {"site": FIRST, "day": "2026-01-02", "view": self.views[1]}
        for wrong in ({"site": "site-0000000000ff"}, {"site": None}, {"day": "2 January"}, {"day": None}, {"day": 20260102}, {"view": "src-1"}, {"view": 7}, {"view": held + "#image"},
                      {"view": self.ids[1] + "#frame:100"}, {"take_back": True}, {"take_back": "yes", "view": None}):
            with self.assertRaises(CollatorError, msg=str(wrong)):
                page_lapse.answer(self.ws, {**good, **wrong})
        with self.assertRaises(CollatorError):
            page_lapse.answer(self.ws, {"site": FIRST, "day": "2026-01-02"})
        self.assertEqual([call for call in self.lapse.calls if call[0] == "answer"], [])

    def test_a_refusal_by_the_engine_is_passed_on(self):
        ask = self.serve()
        with mock.patch.object(photo_lapse, "answer", side_effect=CollatorError("Only the person says what a time-lapse shows.")):
            status, said, _ = ask("/api/sites/lapse", {"site": FIRST, "day": "2026-01-02", "view": None})
        self.assertEqual((status, json.loads(said)), (400, {"error": "Only the person says what a time-lapse shows."}))
        self.assertEqual(json.loads(ask("/api/sites/lapse", {"site": FIRST, "day": "2026-01-02", "view": None})[1])["site"], FIRST)

    def test_a_video_is_made_while_the_page_answers_and_opened_by_its_name(self):
        ask, mark = self.serve(), page_lapse.one(self.ws, FIRST)["mark"]
        for wrong in ({"how": "bent"}, {"how": None}, {"mark": None}, {"mark": "x"}, {"site": "site-0000000000ff"}):
            self.assertEqual(ask("/api/sites/film", {"site": FIRST, "mark": mark, "how": "original", **wrong})[0], 400, wrong)
        self.assertEqual([call for call in self.lapse.calls if call[0] == "film"], [])
        begun, go, film, got = threading.Event(), threading.Event(), self.lapse.film, []

        def slow(*args, **more):
            begun.set()
            go.wait(20)
            return film(*args, **more)

        with mock.patch.object(photo_lapse, "film", slow):
            asking = threading.Thread(target=lambda: got.append(ask("/api/sites/film", {"site": FIRST, "mark": mark, "how": "original"})))
            asking.start()
            self.assertTrue(begun.wait(20))
            self.assertEqual(ask("/api/sites")[0], 200, "the page answers while a video is made")
            go.set()
            asking.join(20)
        made = json.loads(got[0][1])
        self.assertEqual((made["name"], made["open"], made["path"], made["seconds"]), (NAME, "/exports/" + NAME, str(self.ws.root / "exports" / NAME), 4.0))
        self.assertEqual(self.lapse.calls[-1], ("film", FIRST, mark, "original"))
        status, data, headers = ask(made["open"] + "?t=TOKEN")
        self.assertEqual((status, data, headers["Content-Type"], headers["Accept-Ranges"]), (200, b"0123456789", "video/mp4", "bytes"))
        status, data, headers = ask(made["open"] + "?t=TOKEN", Range="bytes=2-4")
        self.assertEqual((status, data, headers["Content-Range"]), (206, b"234", "bytes 2-4/10"))
        self.assertEqual(ask(made["open"] + "?t=TOKEN", key="nope")[0], 403)

    def test_only_a_video_of_a_time_lapse_is_opened_from_the_exports(self):
        exports = self.ws.root / "exports"
        exports.mkdir(exist_ok=True)
        named = ("time-lapse-2026-05-06-070809-0a1b2c3d.mp4", "time-lapse-2026-05-06-070809-12-0a1b2c3d.mp4")
        other = ("time-lapse-2026-05-06-070809.mp4", "time-lapse-2026-05-06-070809-0A1B2C3D.mp4", "time-lapse-2026-05-06-070809-0a1b2c3d.csv", "holiday.mp4", "time-lapse-26-05-06-070809-0a1b2c3d.mp4")
        for name in named + other:
            (exports / name).write_bytes(b"0123456789")
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"not of this workspace")
        (exports / "time-lapse-2026-05-06-070809-ffffffff.mp4").symlink_to(outside)
        ask = self.serve()
        for name in named:
            self.assertEqual(ask(f"/exports/{name}?t=TOKEN")[0], 200, name)
        for name in other + ("time-lapse-2026-05-06-070809-ffffffff.mp4", "time-lapse-2026-05-06-070810-0a1b2c3d.mp4", "../" + NAME, NAME + "%0a"):
            self.assertEqual(ask(f"/exports/{name}?t=TOKEN")[0], 404, name)

    def test_a_video_of_a_workspace_with_its_own_engine_plays_in_the_shared_page(self):
        ask = self.serve()
        (self.ws.root / "exports").mkdir(exist_ok=True)
        (self.ws.root / "exports" / NAME).write_bytes(b"0123456789")
        engine, url = page.start(page.App(self.ws, service=True))
        self.addCleanup(engine.server_close)
        self.addCleanup(engine.shutdown)
        with mock.patch.object(hub, "registered_page", return_value={"port": engine.server_port, "open": url}), \
                mock.patch.object(page, "engine_request", wraps=page.engine_request) as sent, \
                mock.patch.object(page_lapse, "asked", return_value=b"picture"):
            status, data, headers = ask(f"/exports/{NAME}?t=TOKEN", Range="bytes=2-4")
            self.assertEqual((status, data, headers["Content-Type"], headers["Content-Range"]), (206, b"234", "video/mp4", "bytes 2-4/10"))
            self.assertEqual(ask(f"/views/{FIRST}-original-0123456789ab-{self.ids[0]}?t=TOKEN&side=800")[2]["Content-Type"], "image/jpeg")
        self.assertEqual(sent.call_count, 2)

    def test_what_a_player_shows_already_is_not_written_again(self):
        players = page_lapse.JS + page_days.JS + page_frames.JS
        controls = "run|save|count|pairs|opens|opener|gives|leaveOut|prev|next|firstBtn|lastBtn|edit|note|title|when|which|whose|date"
        plain = re.findall(rf"(?<![\w.])(?:{controls})\.(?:textContent|title|disabled|hidden|setAttribute\() ?=?[^;]*;", players)
        self.assertEqual([one for one in plain if not one.startswith("date.textContent = wait.textContent") and "pairs.hidden = true" not in one], [], "a press on what is written anew is lost")
        if sys.platform != "darwin":
            return
        needed = "\n".join(re.search(rf"^const {name} = .*$", page_lapse.JS, re.M)[0] for name in ("lpPut", "lpRedraw"))
        made = subprocess.run(["osascript", "-l", "JavaScript", "-e", needed + """
            let writes = 0; const held = {textContent: "Save", disabled: false}, at = {"aria-pressed": "true"};
            const button = {getAttribute: key => key in at ? at[key] : null, setAttribute: (key, value) => { writes++; at[key] = String(value); }, replaceChildren: (...all) => { writes++; button.all = all; }};
            for (const key of Object.keys(held)) Object.defineProperty(button, key, {get: () => held[key], set: value => { writes++; held[key] = value; }});
            const count = act => { writes = 0; act(); return writes; };
            JSON.stringify([count(() => lpPut(button, {textContent: "Save", disabled: false, "aria-pressed": true})), count(() => lpPut(button, {textContent: "Saving", disabled: true, "aria-pressed": false})), held, at,
                count(() => lpRedraw(button, ["a", 1], () => [1])), count(() => lpRedraw(button, ["a", 1], () => [2])), button.all, count(() => lpRedraw(button, ["a", 2], () => [])), button.all])"""], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(made.stdout), [0, 3, {"textContent": "Saving", "disabled": True}, {"aria-pressed": "false"}, 1, 0, [1], 1, []], made.stderr)

    def test_the_page_has_words_for_every_reason_a_day_is_not_shown(self):
        words = re.search(r"const LP_WHY = \{(.*?)\};", page_lapse.JS, re.S)[1]
        self.assertEqual(set(re.findall(r"(\w+): \"", words)) - set(photo_lapse.WHY), set())
        self.assertEqual(set(photo_lapse.WHY) - set(re.findall(r"(\w+): \"", words)), set())
        self.assertIn(page_lapse.JS, page.page_html())
        self.assertIn(page_lapse.CSS, page.page_html())
        self.assertEqual(re.findall(r"LP_SIDES = (\[[^\]]*\])", page_lapse.JS), [json.dumps(list(page_lapse.SIDES))], "the page asks for the sizes there are")


@unittest.skipUnless(sys.platform == "darwin", "osascript")
class ScriptTests(unittest.TestCase):
    def test_best_stills_opens_the_chosen_day_or_the_nearest_day_with_a_clip(self):
        result = scripted(page_sites.JS, ("siLined", "siDays", "siClips"), """
            const photo = d => ({view: "p" + d, day: d, at_ms: null, fit: {}, best_of_day: true});
            const still = (d, ms) => ({view: "v" + d + ms, day: d, at_ms: ms, fit: {}});
            const a = "2026-03-01", b = "2026-03-02", c = "2026-03-09";
            const views = [photo(b), still(a, 0), photo(a), still(a, 4), still(c, 8),
                           {...still(b, 1), fit: null}, still(null, 9)];
            const days = siDays({views});
            JSON.stringify([a, b, c, null].map(day => siClips(days, day)).concat([siClips(siDays({views: [photo(a)]}), a)]))
        """)
        self.assertEqual(result, [{"days": [0, 2], "at": at} for at in (0, 0, 1, 1)] + [{"days": [], "at": -1}])

    def test_best_stills_leaves_room_for_the_frames_below_the_selector(self):
        source = page_sites.JS
        open_day = source[source.index("  function stills(day)"):source.index("  const best = rg.button")]
        result = scripted(source, ("siClips",), open_day + """
            const days = [{day: "2026-01-01", views: [{at_ms: 0}]}], picks = [{day: 0}], active = 0;
            const leaves = () => {}, stop = () => {}, viewOf = () => days[0], show = () => {};
            const calls = [], row = {scrollIntoView({block}) { calls.push("row " + block); }};
            const target = {focus({preventScroll}) { calls.push(preventScroll); }, scrollIntoView({block}) { calls.push("stills " + block); }};
            const info = {querySelector: () => target};
            target.closest = name => name === ".si-clip-days" ? row : null; stills();
            target.closest = () => null; stills();
            JSON.stringify(calls)
        """)
        self.assertEqual(result, [True, "row start", True, "stills start"])

    def test_every_step_is_a_fade_but_the_way_back_to_the_first(self):
        """Sampled along the clock: each picture fades into the next with nothing behind them to be seen, and only the last goes through the background."""
        steps, waits = scripted(page_lapse.JS, ("LP_REST", "lpEase", "lpLong", "lpAt", "lpMove"), """
            const n = 5, out = []; let p = 0, was = null, back = false;
            for (let ms = 0; ms < 40000 && !back; ms += 16) { const i = Math.min(n - 1, Math.floor(p)), on = lpAt(p, n), row = out[i] = out[i] || {over: 0, light: 1, under: []};
              row.over = Math.max(row.over, on.much); row.light = Math.min(row.light, on.light); if (!row.under.includes(on.under)) row.under.push(on.under);
              p = lpMove(p, 16, n, () => true); back = was === n - 1 && Math.floor(p) === 0; was = Math.floor(p); }
            JSON.stringify([out, lpMove(1.2, 100000, n, () => false)])""")
        for i, step in enumerate(steps[:-1]):
            self.assertGreater(step["over"], .95, i)
            self.assertEqual((step["light"], step["under"]), (1, [i]))
        self.assertEqual((len(steps), steps[-1]["over"], steps[-1]["under"]), (5, 0, [4, 0]))
        self.assertLess(steps[-1]["light"], .05)
        self.assertAlmostEqual(waits, 1 + 900 / 2000, places=6, msg="it waits for a picture that is not there yet")

    def test_a_region_begins_with_the_most_pictures_or_the_longest_time(self):
        """Which site stands first as a time-lapse, and which as its first and latest picture: photos before microscope images in both."""
        names = ("lpHas", "lpApart", "lpIn")
        most, longest, apart = scripted(page_labels.JS + page_lapse.JS, ("lbMany", *names), """
            const RG = {at: "hood", side: null}, site = (id, pictures, first, last, more) => ({id, number: +id, kind: "photo", lapse: {ready: true, pictures, first, last}, ...more});
            const all = [site("1", 4, "2026-01-01", "2026-03-01"), site("2", 2, "2010-01-01", "2026-01-01"), site("3", 4, "2026-01-01", "2026-05-01"), site("4", 9, "2000-01-01", "2026-01-01", {kind: "close"}),
              site("5", 1, "2026-01-01", "2026-01-01"), {id: "6", kind: "photo", lapse: {ready: false, pictures: 0, days: 9}}, {id: "7", kind: "photo", lapse: null}], siIn = () => all;
            JSON.stringify([lpIn({}).map(s => s.id), lpIn({}, true).map(s => s.id), [1, 55, 248, 8954].map(lpApart)])""")
        self.assertEqual((most, longest), (["3", "1", "2", "4"], ["2", "3", "1", "4"]))
        self.assertEqual(apart, ["1 day", "about 2 months", "about 8 months", "about 24.5 years"])

    def test_a_refused_picture_has_its_choice_read_again(self):
        """Two pictures refused in turn: what the two readings lead to. Another choice is taken, and a site with no two pictures left is told, also where the first
        reading found nothing changed or its connection dropped."""
        got = scripted(page_lapse.JS, ("lpFull", "lpAgain"), """
            let reads = 0, answers = []; globalThis.lpRead = async () => { const answer = answers[Math.min(reads++, answers.length - 1)]; if (answer instanceof Error) throw answer; return answer; };
            const time = (mark, n, ready = true) => ({ready, mark, pictures: Array(n).fill(0)}), gone = new Error("This site is no longer there."), dropped = new TypeError("Load failed"), same = time("a", 3), one = time("b", 1);
            const asked = async (now, {alone = false, moves = false} = {}) => { let shown = time("a", 3); const led = []; reads = 0; answers = now; const again = lpAgain(() => shown, d => { led.push("take " + d.pictures.length); shown = d; }, alone ? undefined : () => led.push("lost"));
              const first = again(); if (moves) shown = time("c", 3); await first; if (!moves) await again(); return [led.join(", "), reads]; };
            return [await asked([time("b", 2)]), await asked([same]), await asked([same, one]), await asked([dropped, one]), await asked([dropped]), await asked([same, time("b", 3, false)]), await asked([same, gone]),
              await asked([one], {alone: true}), await asked([gone], {alone: true}), await asked([one], {moves: true})];""", waits=True)
        self.assertEqual(got, [["take 2", 2], ["", 2], ["lost", 2], ["lost", 2], ["", 2], ["lost", 2], ["lost", 2], ["take 1", 2], ["", 2], ["", 1]])

    def test_a_refusal_while_reading_is_followed_up_once(self):
        got = scripted(page_lapse.JS, ("lpFull", "lpAgain"), """
            const a = {ready: true, mark: "a", pictures: [1, 2]}, b = {...a, mark: "b"};
            const tryIt = async (first, second, move) => {
              let answer, count = 0, shown = a;
              globalThis.lpRead = () => ++count === 1 ? new Promise(ok => { answer = ok; }) : second;
              const again = lpAgain(() => shown, d => { shown = d; }, () => { shown = null; });
              const waiting = again(); await again(); await again(); if (move) shown = b;
              answer(first); await waiting; return [count, shown && shown.mark];
            };
            return [await tryIt(a, b), await tryIt(a, null), await tryIt(a, a), await tryIt(b, a), await tryIt(a, null, true)];""", waits=True)
        self.assertEqual(got, [[2, "b"], [2, None], [2, "a"], [1, "b"], [1, "b"]])

    def test_the_source_clip_opens_on_the_frame_drawn_in_the_sweep(self):
        sides = [{"pass": {"source": sid}} for sid in ("a", "b")]
        times = [[233.3, 266.7], [4866.7, 4833.3]]
        info = {"sources": ["a", "b"], "rate": 30, "count": 2, "shown": times}
        with mock.patch.object(photo_sweeps, "kept", return_value=(None, info)):
            def read():
                return photo_sweeps.ask(None, None, {"mark": "one", "sides": sides})
            self.assertEqual(read()["moments"], times)
            for bad in (None, times[:1], [times[0], [4866.7]], [times[0], [None, 4833.3]], [times[0], [float("nan"), 4833.3]]):
                info["shown"] = bad
                self.assertNotIn("moments", read())
        source = page_frames.JS
        clock = source[source.index("function swAt("):source.index("// The best frames of a day")]
        opening = re.search(r"^function siOpen\(.*?^}", page_sites.JS, re.M | re.S)[0]
        result = scripted(source, (), clock + opening + f"""
            const film = {{moments: {json.dumps(times)}}}, rg = {{item: () => ({{}})}}, video = {{readyState: 2}}, brOpen = () => {{}}, document = {{querySelector: () => video}};
            JSON.stringify([0, 1].map(i => {{ const view = {{at_ms: Math.round(swMoment(film, i, 0))}}; siOpen(rg, [view], view); return video.currentTime * 1000; }}))""")
        for ms, start in zip(result, (700 / 3, 14600 / 3)):
            self.assertTrue(start <= ms < start + 1, ms)

    def test_the_selected_view_explains_the_limits_of_the_adjustment(self):
        result = scripted(page_lapse.JS + page_frames.JS, ("LP_NOTE", "SW_NOTE"), """
            JSON.stringify([LP_NOTE.original, LP_NOTE.normalized, SW_NOTE.steadied, SW_NOTE.filmed])""")
        self.assertNotIn("color", result[0])
        self.assertIn("color", result[1])
        self.assertIn("Original", result[1])
        self.assertIn("drift", result[2])
        self.assertIn("camera moves", result[3])

    def test_the_clock_begins_again_on_the_first_frame_of_a_new_loop(self):
        sides = [{"from_ms": 0, "to_ms": end} for end in (12000, 3500)]
        photo_sweeps._looped(sides)
        clock = re.search(r"^function swAt.*$", page_frames.JS, re.M)[0]
        result = scripted(page_frames.JS, (), clock + f"""
            const side = {json.dumps(sides[1])};
            JSON.stringify([317, 318, 319].map(k => Math.round(swAt(side, k * 1000 / 30))))""")
        self.assertEqual(result, [3500, 0, 33])

    def test_a_pending_video_yields_to_the_latest_pair_and_frame(self):
        source = page_frames.JS
        state = source[source.index("  let on = false, d ="):source.index("  pic.append(...days, wait)")]
        seek = source[source.index("  const at = () => shown"):source.index("  function play(")]
        stands = source[source.index("  const moments = x =>"):source.index("  function drawn()")]
        load = source[source.index("  async function load(retry)"):source.index("  function clear()")]
        result = scripted(source, (), state + seek + stands + load + """
            const SW = {apart: false, how: "steadied"}, BR = {fenced: false}, v = {root: {isConnected: true}, site: () => ({id: "one"})};
            const swKeep = () => {}, url = x => x.mark, again = {}, rail = {}, wait = {}, coverage = {}, pic = {prepend() {}}, lpPut = Object.assign;
            const el = () => ({currentTime: 0, pause() {}, removeAttribute() {}, remove() {}, load() {}, classList: {remove() {}}, setAttribute() {}});
            const tells = () => {}, about = () => {}, drawn = () => { wait.textContent = ""; }, setTimeout = () => {}, URLSearchParams = class {};
            const answer = (mark, source = mark, ready = true) => ({mark, sides: [{source, clock: []}], rate: 30, count: 120, ready, coming: !ready});
            let reply = answer("a"); const api = async () => reply; on = true;
            await load(); want.video.onloadeddata();
            reply = answer("b"); await load(); const late = want.video.onloadeddata;
            reply = answer("c", "c", false); load(); await Promise.resolve(); await Promise.resolve(); late();
            const before = [shown.mark, d.mark, !!wait.textContent];
            reply = answer("c"); await load(); want.video.onloadeddata(); seek(9);
            reply = answer("as filmed", "c"); await load(); const other = want.video;
            other.onloadeddata(); step(1); other.onseeked(); if (want) other.onseeked();
            return [before, shown.mark, at(), sought];
        """, waits=True)
        self.assertEqual(result, [["a", "c", True], "as filmed", 10, 10])

    def test_overlap_seeks_the_visible_matched_sweep_only(self):
        source = page_frames.JS
        controls = source[source.index("  const coverage = el("):source.index("  coverage.append(")]
        result = scripted(source, (), """
            const calls = [], rg = {button(cls, name, title, act) { return act; }}, el = () => ({});
            const play = on => calls.push(on), seek = frame => calls.push(frame), SW = {how: "steadied", apart: false};
            const d = {ready: true, mark: "b", how: "steadied", timed: true, overlap: {frame: 17, percent: 88}};
            let shown = null;
        """ + controls + """
            jump(); shown = {mark: "a"}; jump(); shown = d;
            SW.apart = true; jump(); SW.apart = false; SW.how = "filmed"; jump();
            SW.how = d.how; d.timed = false; jump(); d.timed = true; jump();
            JSON.stringify(calls)
        """)
        self.assertEqual(result, [False, 17])

    def test_the_note_and_return_point_follow_the_passes_on_screen(self):
        source = page_frames.JS
        about = source[source.index("  function about()"):source.index("  function films()")]
        last = source[source.index("  const last = "):source.index("  rail.oninput")]
        overlap = re.search(r"^  const overlap = .*$", source, re.M)[0]
        result = scripted(source + page_lapse.JS, ("SW_NOTE", "lpPut"), overlap + about + last + """
            const coverage = {};
            const on = true, SW = {how: "filmed", films: {}}, v = {site: () => ({id: "one"})};
            const times = {mark() {}, querySelectorAll: () => []}, speeds = times, ways = times;
            const run = {}, prev = {}, next = {}, rail = {}, save = {}, pairs = {}, note = {}, picks = [], info = [], extra = {}, lpRedraw = () => {};
            const d = {days: [], pair: "pair", pairs: [{id: "pair", seconds: 60}], sides: [{view: "next", from_ms: 0, to_ms: 60000}], how: "filmed", second: "two", alike: true, timed: false};
            let shown = {...d, how: "steadied", timed: true, pairs: [{id: "pair", seconds: 69}], sides: [{view: "first", from_ms: 500, to_ms: 60500}]};
            const line = () => { about(); return [last(), note.textContent.includes("together for 60.0 s"), note.textContent.includes(SW_NOTE.steadied), note.textContent.includes("do not travel")]; };
            const before = line(); shown = d; const whole = line(); shown = {...d, alike: false};
            JSON.stringify([before, whole, line()])""")
        self.assertEqual(result, [["first", True, True, False], ["next", False, False, False], ["next", False, False, True]])

    def test_each_reason_for_a_day_has_words_of_its_own(self):
        reasons = [*photo_lapse.WHY, *page_days.WHY]
        words = scripted(page_lapse.JS + page_days.JS, ("LP_WHY", "DY_WHY", "lpWhy"), f"JSON.stringify([...{json.dumps(reasons)}, 'a reason of a later version'].map(why => lpWhy({{why}})))")
        self.assertEqual(len(set(words)), len(reasons) + 1)

    def test_first_and_last_buttons_jump_to_series_ends_and_stop_playback(self):
        player_js = page_lapse.JS[:page_lapse.JS.index("function lpTwo(")]
        got = scripted(page_sites.JS + page_labels.JS, ("siAt", "siFile", "siShort", "lbMany"), player_js + """
            const TOKEN = "tok", BR = {fenced: false}, scopedUrl = p => ({href: p, searchParams: {set() {}}});
            const makeEl = (tag = "div", cls = "", text = "") => {
              const attrs = {}, list = new Set((cls || "").split(/\\s+/).filter(Boolean));
              const node = {
                tag, className: cls, textContent: text, children: [], dataset: {}, style: {setProperty() {}},
                disabled: false, hidden: false, isConnected: true, clientWidth: 400,
                classList: {add: c => list.add(c), remove: c => list.delete(c), contains: c => list.has(c), toggle: (c, on) => on ? list.add(c) : list.delete(c)},
                append(...xs) { this.children.push(...xs); },
                replaceChildren(...xs) { this.children = xs; },
                remove() {},
                focus() { document.activeElement = this; },
                getAttribute: k => k in attrs ? attrs[k] : null,
                setAttribute(k, v) { attrs[k] = String(v); },
              };
              return node;
            };
            const el = makeEl, devicePixelRatio = 1, document = {activeElement: null, querySelector: () => null};
            const addEventListener = () => {}, requestAnimationFrame = () => 1, setTimeout = () => 1, clearTimeout = () => {};
            class IntersectionObserver { observe() {} }
            class ResizeObserver { constructor(fn) { this.fn = fn; } observe() { this.fn(); } }
            class Image { set src(v) { this._src = v; if (this.onload) this.onload(); } decode() { return Promise.resolve(); } }
            const rg = {button(cls, text, title, act) { const b = el("button", cls, text); b.title = title; b.onclick = act; return b; }};
            const pic = el("div"), player = lpPlayer(rg, pic, {});
            const nav = player.acts.children[0].children;
            const [firstBtn, prevBtn, playBtn, nextBtn, lastBtn] = nav;
            const beforeLoad = nav.map(b => [b.textContent, b.disabled, b.getAttribute("aria-label")]);
            const pictures = ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01"].map((day, i) => ({
              view: "src-00000000000" + i + "#image", day, from: "lapse", mark: "112233445566", site: "site-123456789abc",
            }));
            const settle = () => Promise.resolve().then(() => Promise.resolve());
            player.take({id: "site-123456789abc", lead: "site-123456789abc", mark: "112233445566", ready: true,
              first: "2026-01-01", last: "2026-04-01", total: 4, shown: 4, considered: 4, pictures, left_out: []});
            await settle();
            const atStart = [player.count(), nav.map(b => b.disabled)];
            lastBtn.focus(); lastBtn.onclick(); await settle();
            const atEnd = [player.count(), player.front().day, nav.map(b => b.disabled), document.activeElement === player.rail];
            prevBtn.onclick(); await settle();
            const oneBack = [player.count()[0], player.front().day, nav.map(b => b.disabled)];
            player.play(true);
            const whilePlaying = [player.playing(), playBtn.textContent, nav.map(b => b.disabled)];
            firstBtn.focus(); firstBtn.onclick(); await settle();
            const backAtFirst = [player.playing(), playBtn.textContent, player.count()[0], player.front().day, nav.map(b => b.disabled), document.activeElement === player.rail];
            nextBtn.onclick(); await settle();
            const oneForward = [player.count()[0], player.front().day];
            return {beforeLoad, atStart, atEnd, oneBack, whilePlaying, backAtFirst, oneForward};
        """, waits=True)
        self.assertEqual(got["beforeLoad"], [
            ["First", True, "First frame"],
            ["‹", True, "Previous frame"],
            ["Play", True, None],
            ["›", True, "Next frame"],
            ["Last", True, "Last frame"],
        ])
        self.assertEqual(got["atStart"], [[0, 4], [True, True, False, False, False]])
        self.assertEqual(got["atEnd"], [[3, 4], "2026-04-01", [False, False, False, True, True], True])
        self.assertEqual(got["oneBack"], [2, "2026-03-01", [False, False, False, False, False]])
        self.assertEqual(got["whilePlaying"], [True, "Pause", [False, False, False, False, False]])
        self.assertEqual(got["backAtFirst"], [False, "Play", 0, "2026-01-01", [True, True, False, False, False], True])
        self.assertEqual(got["oneForward"], [1, "2026-02-01"])

    def test_region_site_confirmed_summaries_array_does_not_force_confirmed_only_requests(self):
        if not shutil.which("osascript"):
            self.skipTest("osascript")
        got = scripted(page_lapse.JS, ("lpRead", "lpFull"), """
            class URLSearchParams {
              constructor(obj) { this.entries = Object.entries(obj); }
              toString() { return this.entries.map(([k, v]) => k + "=" + encodeURIComponent(v)).join("&"); }
            }
            const urls = [], api = u => { urls.push(u); return {}; };
            const LP = {all: false}, RG = {checked: false}, BR = {fenced: false};
            lpRead({id: "site-123456789abc", confirmed: [], lapse: {modality: ""}});
            lpRead({id: "site-123456789abc", confirmed: [{lead: "site-123456789abc"}], lapse: {modality: ""}});
            RG.checked = true;
            lpRead({id: "site-123456789abc", confirmed: [], lapse: {modality: ""}});
            RG.checked = false;
            lpRead({id: "site-123456789abc", library: true, confirmedOnly: true, modality: ""});
            const oneDateAllPhotos = lpFull({ready: true, shown: 1, pictures: [{}, {}]});
            const twoDates = lpFull({ready: true, shown: 2, pictures: [{}, {}]});
            JSON.stringify({urls, oneDateAllPhotos, twoDates});
        """)
        self.assertNotIn("confirmed=1", got["urls"][0])
        self.assertNotIn("confirmed=1", got["urls"][1])
        self.assertIn("confirmed=1", got["urls"][2])
        self.assertIn("confirmed=1", got["urls"][3])
        self.assertFalse(got["oneDateAllPhotos"])
        self.assertTrue(got["twoDates"])

    def test_the_whole_page_script_parses(self):
        if not shutil.which("osascript"):
            self.skipTest("osascript")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", page.page_html(), re.S)
        self.assertTrue(scripts)
        for block in scripts:
            done = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", f"new Function({json.dumps(block)}); 'ok'"],
                capture_output=True, text=True,
            )
            self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
