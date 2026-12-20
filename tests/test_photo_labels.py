"""Labels on invented photos: the vocabulary, names that never touch what was recorded, labels a person adds, and the page."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from collator import CollatorError, cli, media, packages, page, page_browse, page_labels, photo_labels, records, workspace
from _helpers import SPECIMENS, TempCache
from test_media import Model, clip, picture

ROOT = Path(__file__).resolve().parent.parent


def detail(label, region="panel", box=(.25, .25, .5, .5), **attributes):
    row = {"level": "detail", "region": region, "label": label, "box": list(box)}
    return {**row, "attributes": attributes} if attributes else row


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class LabelTests(unittest.TestCase):
    profile = "research-archive"

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ws = workspace.init(self.root / "ws", self.profile)
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])  # this workspace's local models may read it
        self.ws = workspace.open_workspace(self.ws.root)
        self.model = Model()

    def photo(self, n, *rows, package=None, **more):
        path = picture(self.root / f"{n}.png", (40 + n, 80, 21)) or self.root / f"{n}.png"
        sid = media.add(self.ws, [path], "S", captured_at=f"2025-01-{n:02d}", package=package, **more)["captures"][0]["source_id"]
        if rows:
            self.model.rows = list(rows)
            self.assertEqual(media.analyze(self.ws, [sid], transport=self.model)["errors"], [])
        return sid

    def words(self, field="label", **more):
        return {row["name"]: row["photos"] for row in photo_labels.vocabulary(self.ws, field, **more)["labels"]}

    def rename(self, labels, name, **more):
        return photo_labels.rename(self.ws, more.pop("field", "label"), labels, name, "a clearer name", "Robin", **more)

    def entries(self):
        return records.read_log(self.ws)

    def test_a_vocabulary_counts_photos_once_and_tells_confirmed_from_suggested(self):
        one = self.photo(1, detail("Dark spot"), detail("dark  spot", box=(0, 0, .1, .1)), detail("ring"))
        self.photo(2, detail("dark spot"))
        three = self.photo(3)
        media.review(self.ws, f"{one}#image/obs:3", {}, "rejected", "not there")
        got = photo_labels.vocabulary(self.ws, shown=[one, *[s for s in media._state(self.ws) if s not in (one, three)], three])
        self.assertEqual([(r["name"], r["photos"], r["checked"]) for r in got["labels"]], [("Dark spot", [0, 1], [])])
        self.assertEqual(got["without"], [2])
        media.review(self.ws, f"{one}#image/obs:1", {}, "reviewed", "seen")
        self.assertEqual(photo_labels.vocabulary(self.ws)["labels"][0]["checked"], [0])
        with self.assertRaisesRegex(CollatorError, "The fields are: label, region"):
            photo_labels.vocabulary(self.ws, "colour")

    def test_a_rename_reaches_every_reader_confirms_nothing_and_leaves_the_record(self):
        sid = self.photo(1, detail("blot"))
        before = media._state(self.ws)[sid]["frames"]
        self.rename(["Blot"], "stain")
        self.assertEqual(media._state(self.ws)[sid]["frames"], before)
        self.assertEqual(self.words(), {"stain": [0]})
        row, = media.dataset(self.ws, include_drafts=True)["observations"]
        self.assertEqual((row["label"], row["recorded"], row["status"]), ("stain", {"label": "blot"}, "draft"))
        for asked in ("label=stain", "label=Blot"):
            self.assertEqual(len(media.dataset(self.ws, include_drafts=True, where=[asked])["observations"]), 1, asked)
        self.assertEqual(media.count(self.ws, ["label"], include_drafts=True)["groups"][0]["values"], {"label": "stain"})
        self.assertEqual(media.place(self.ws, media.parse(sid + "#image"))["observations"][0]["label"], "stain")
        self.assertEqual(page_browse.detail(self.ws, sid)["frames"][0]["observations"][0]["recorded"], "blot")
        for said in ("stain", "blot"):
            self.assertIn(said, page_browse.listing(self.ws)["items"][0]["words"])
        self.photo(2, detail("BLOT"))  # what a model says later goes by the name too
        self.assertEqual(self.words(), {"stain": [0, 1]})
        self.assertEqual(records.verify_log(self.ws), [])

    def test_a_region_filter_and_count_follow_a_renamed_region(self):
        self.photo(1, detail("mark", region="Panel A"))
        self.rename(["panel a"], "north wall", field="region")
        for region in ("North wall", "panel A"):
            self.assertEqual(len(media.dataset(self.ws, include_drafts=True, region=region)["observations"]), 1)
        self.assertEqual(media.dataset(self.ws, include_drafts=True, region="panel")["observations"], [])

    def test_names_combine_only_when_said_and_each_word_can_be_taken_back(self):
        for n, label in enumerate(("blot", "dark blot", "stain"), 1):
            self.photo(n, detail(label))
        size = len(self.entries())
        with self.assertRaisesRegex(CollatorError, "already"):
            self.rename(["blot"], "Stain")
        self.assertEqual(len(self.entries()), size)
        self.rename(["blot", "dark blot"], "Stain", combine=True)
        self.assertEqual(self.words(), {"Stain": [0, 1, 2]})
        self.rename(["stain"], "smudge")  # everything that goes by the name moves together
        self.assertEqual(self.words(), {"smudge": [0, 1, 2]})
        self.rename(["blot"], None)
        self.assertEqual(self.words(), {"smudge": [1, 2], "blot": [0]})
        self.rename(["smudge"], None)
        self.assertEqual(self.words(), {"dark blot": [1], "blot": [0], "stain": [2]})
        for labels, name in ((["blot"], None), (["speck"], "x"), (["blot"], " "), (["blot"], "a\nb")):
            with self.assertRaises(CollatorError):
                self.rename(labels, name)

    def test_names_follow_the_log_back_in_time(self):
        sid = self.photo(1, detail("blot"))
        with mock.patch("collator.photo_labels.now_utc", lambda: "2031-01-01T00:00:00Z"):
            self.rename(["blot"], "stain")
        self.assertEqual(media.names(self.ws, "2030-01-01T00:00:00Z"), {})
        self.assertEqual(media.names(self.ws)["label"], {"blot": "stain"})
        self.assertEqual(media.called(media._rows(media._state(self.ws)[sid])[0], {})["label"], "blot")

    def test_a_packages_fixed_values_keep_their_names_and_its_free_words_do_not(self):
        packages.install(self.ws, SPECIMENS)
        self.photo(1, detail("spot", region="arm", color="red", shape="oval"), package="specimens")
        fields = {f["name"]: f["fixed"] for f in photo_labels.vocabulary(self.ws, "color")["fields"]}
        self.assertEqual(fields, {"label": None, "region": None, "color": "specimens", "shape": None})
        with self.assertRaisesRegex(CollatorError, "fixed by the specimens package"):
            self.rename(["red"], "crimson", field="color")
        self.rename(["oval"], "egg-shaped", field="shape")
        self.assertEqual(self.words("shape"), {"egg-shaped": [0]})

    def test_a_person_labels_photos_never_opened_by_a_model(self):
        one, two = self.photo(1), self.photo(2, detail("ring", region="lid"))
        got = photo_labels.add(self.ws, [one, two, one], "  keep  sake ", "seen")
        self.assertEqual((got["label"], len(got["added"]), got["already"]), ("keep sake", 2, 0))
        rows = {sid: media._rows(item)[-1] for sid, item in media._state(self.ws).items()}
        self.assertEqual([(r["status"], r["origin"], r["level"], r["box"]) for r in rows.values()], [("reviewed", "person", "region", None)] * 2)
        # Only a model has said where the second one is, so the label a person gives does not repeat it as confirmed.
        self.assertEqual((rows[one]["region"], rows[two]["region"]), ("unknown", "unknown"))
        media.review(self.ws, f"{two}#image/obs:1", {}, "reviewed", "seen")
        place = photo_labels.add(self.ws, [two], "worn", "seen")["added"][0]
        self.assertEqual({r["id"]: r["region"] for r in media.dataset(self.ws)["observations"]}[place], "lid")
        size = len(self.entries())
        self.assertEqual(photo_labels.add(self.ws, [one, two], "Keep sake", "seen")["already"], 2)
        self.assertEqual(len(self.entries()), size)
        self.rename(["keep sake"], "memento")
        self.assertEqual(photo_labels.add(self.ws, [one], "Memento", "seen")["already"], 1)
        spot = photo_labels.add(self.ws, [one], "chip", "seen", box=[.1, .1, .2, .2], region="rim")["added"][0]
        self.assertEqual(media._observation(media._state(self.ws)[one], media.parse(spot))["level"], "detail")

    def test_a_refused_label_leaves_nothing_behind(self):
        one, two = self.photo(1), self.photo(2)
        size = len(self.entries())
        for ids, label, more in (([one], "", {}), ([one], "x" * 121, {}), ([one], "x", {"box": [.5, .5, .9, .9]}), ([], "x", {}),
                                 (["src-000000000000"], "x", {}), ([one, two], "x", {"box": [0, 0, .1, .1]}), ([one, "src-000000000000"], "x", {})):
            with self.assertRaises(CollatorError):
                photo_labels.add(self.ws, ids, label, "seen", **more)
        self.assertEqual(len(self.entries()), size)
        self.assertFalse((self.ws.sources_dir / one / "views").exists())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg")
    def test_a_clip_is_labeled_at_the_moment_shown(self):
        path = clip(self.root / "a.mp4", picture(self.root / "still.png") or self.root / "still.png", seconds=2.0)
        sid = media.add(self.ws, [path], "S", text="skip")["captures"][0]["source_id"]
        for at in (1000, 999999):  # past the end is its last frame
            place = photo_labels.add(self.ws, [sid], "turning", "seen", time_ms=at)["added"][0]
            self.assertGreaterEqual(media.parse(place).block().unit and int(media.parse(place).unit), 900)
        self.assertEqual(self.words(), {"turning": [0]})

    def test_one_photos_label_is_confirmed_changed_and_removed(self):
        sid = self.photo(1, detail("ring"), detail("chip", box=(0, 0, .2, .2)))
        photo_labels.settle(self.ws, f"{sid}#image/obs:1", "reviewed", "seen")
        photo_labels.settle(self.ws, f"{sid}#image/obs:1", "reviewed", "seen", label="halo")
        photo_labels.settle(self.ws, f"{sid}#image/obs:2", "rejected", "glare")
        self.assertEqual(self.words(), {"halo": [0]})
        for observation, decision in ((f"{sid}#image", "reviewed"), (f"{sid}#image/obs:1", "draft")):
            with self.assertRaises(CollatorError):
                photo_labels.settle(self.ws, observation, decision, "seen")

    def test_an_assistant_neither_names_nor_labels_and_sees_no_name_given_over_a_fenced_photo(self):
        sid = self.photo(1, detail("blot"), fences=["health"])
        self.rename(["blot"], "zebra-word")
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            for act in (lambda: self.rename(["blot"], "x"), lambda: photo_labels.add(self.ws, [sid], "x", "y"), lambda: photo_labels.given(self.ws),
                        lambda: photo_labels.settle(self.ws, f"{sid}#image/obs:1", "reviewed", "y")):
                with self.assertRaises(CollatorError):
                    act()
            entry = next(e for e in self.entries() if str(e.get("record")).startswith("media:names:"))
            with records.LogFences(self.ws, self.entries()) as fences:
                self.assertTrue(fences.kept_out(entry))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["log", "-w", str(self.ws.root)])
            self.assertNotIn("media:names", out.getvalue())

    def test_the_command_renames_lists_and_takes_back(self):
        self.photo(1, detail("blot"))

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["media", "rename", *args, "-w", str(self.ws.root)]), 0)
            return out.getvalue()

        self.assertIn("'stain'", run("blot", "--to", "stain", "--why", "the usual word"))
        self.assertIn("label: stain  (recorded as blot)", run())
        self.assertEqual(json.loads(run("--json"))["names"], [{"field": "label", "name": "stain", "words": ["blot"]}])
        run("blot", "--undo", "--why", "no")
        self.assertIn("Every label goes by the words recorded", run())

    def test_the_page_lists_renames_and_labels_within_its_fences(self):
        sid = self.photo(1, detail("blot"), fences=["health"])
        server, url = page.start(page.App(self.ws))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base, _, token = url.partition("/?t=")

        def ask(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, data, {"X-Collator-Token": token, "Content-Type": "application/json"})) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        closed = ask("/api/labels")[1]
        self.assertEqual((closed["labels"], closed["items"], closed["withheld"]), ([], [], 1))
        self.assertNotEqual(ask("/api/labels/add", {"ids": [sid], "label": "x"})[0], 200)
        self.assertNotEqual(ask("/api/labels/settle", {"id": sid + "#image/obs:1", "decision": "reviewed"})[0], 200)
        self.assertEqual(ask("/api/labels/rename", {"labels": ["blot"], "name": "stain"})[0], 200)
        self.assertEqual(ask("/api/labels/add", {"ids": [sid], "label": "ring", "fenced": True})[0], 200)
        self.assertEqual(ask("/api/labels/settle", {"id": sid + "#image/obs:1", "decision": "reviewed", "fenced": True})[0], 200)
        opened = ask("/api/labels?fenced=1")[1]
        self.assertEqual({r["name"]: r["checked"] for r in opened["labels"]}, {"stain": [0], "ring": [0]})
        self.assertNotIn("words", opened["items"][0])
        for body in ({"labels": "blot"}, {"labels": [1]}, {"labels": ["stain"], "name": 3}):
            self.assertNotEqual(ask("/api/labels/rename", body)[0], 200)
        self.assertTrue(ask("/api/state")[1]["workspace"]["labels"])


class CourtLabelTests(LabelTests):
    profile = "court-matter"


if __name__ == "__main__":
    unittest.main()
