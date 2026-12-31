"""Browse registered media from the log without decoding any pictures."""
import tempfile
import unittest
from functools import wraps
from pathlib import Path
from unittest import mock

from collator import CollatorError, media, page_browse, page_regions, photo_labels, photo_pairs, sources, store, workspace
from _helpers import PROFILES, TempCache, fence_for_index


def capture(ws, name, subject, taken=None, modality="photo"):
    path = ws.root.parent / name
    path.write_bytes(name.encode())
    sid = sources.add_paths(ws, [path], text="skip").added[0]["id"]
    video = path.suffix == ".mp4"
    with ws.writing():
        media._append(ws, sid, "capture", {
            "source_id": sid, "subject": subject, "captured_at": taken, "package": None,
            "width": 160, "height": 120, "media_type": "video" if video else "image",
            "duration_ms": 1000 if video else None, "modality": None if video else modality,
        }, "registered")
    return sid


def both(test):
    @wraps(test)
    def run(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as root:
                ws = workspace.init(Path(root) / "archive", profile)
                clip = capture(ws, "stream.mp4", "Water", "2025-03-02T15:14:00Z")
                close = capture(ws, "grain.png", "Wood", modality="microscope")
                photo = capture(ws, "trunk.png", "Wood", "2025-03-01")
                test(self, ws, photo, close, clip)
    return run


def page(ws, **query):
    return page_browse.browse(ws, {"limit": "10", **query})


def ids(result):
    return [row["id"] for row in result["items"]]


def only_fold(*allowed):
    fold = media._fold

    def checked(entries, *args, **kwargs):
        def check():
            for entry in entries:
                if entry["record"].startswith("media:src-") and entry["record"][6:] not in allowed:
                    raise AssertionError(f"Unnecessary replay of {entry['record']}")
                yield entry
        return fold(check(), *args, **kwargs)
    return mock.patch.object(media, "_fold", checked)


class CatalogTests(unittest.TestCase):
    def test_empty_archive(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as root:
                ws = workspace.init(Path(root) / "archive", profile)
                self.assertEqual(media.registrations(ws), (0, 0))
                result = page(ws, limit="500")
                self.assertEqual((result["items"], result["subjects"]), ([], []))
                self.assertEqual((result["total"], result["matched"], result["withheld"]), (0, 0, 0))

    @both
    def test_registrations_and_pairs_survive_rebuild(self, ws, photo, close, clip):
        def beside(sid):
            with only_fold(photo, close):
                return [row["id"] for row in page_browse.detail(ws, sid)["beside"]]

        photo_pairs.answer(ws, [close], [photo], "yes", "same grain")
        self.assertEqual(beside(photo), [close])
        self.assertEqual(beside(close), [photo])
        media.unregister(ws, [close], "Wood", "check the sample")
        store.rebuild(ws)
        with only_fold():
            self.assertEqual(media.registrations(ws), (2, 1))
            self.assertEqual(media.taken_back(ws), {close})
        self.assertEqual(beside(photo), [])
        self.assertEqual(ids(page(ws)), [photo, clip])
        with self.assertRaises(CollatorError):
            page_browse.detail(ws, close)
        media.unregister(ws, [close], "Wood", "sample verified", undo=True)
        self.assertEqual(media.registrations(ws), (3, 0))
        self.assertEqual(media.taken_back(ws), set())
        self.assertEqual(beside(photo), [close])
        self.assertEqual(ids(page(ws)), [photo, clip, close])
        photo_pairs.answer(ws, [close], [photo], None, "no longer certain")
        self.assertEqual(beside(photo), [])
        self.assertEqual(beside(close), [])

    @both
    def test_filters_before_paging(self, ws, photo, close, clip):
        self.assertEqual(page_browse.browse(ws, {}), page_browse.listing(ws))
        first = page(ws, limit="1", subject="Wood", order="old")
        self.assertEqual(ids(first), [photo])
        self.assertNotIn("words", first["items"][0])
        self.assertEqual((first["total"], first["matched"], first["offset"]), (3, 2, 0))
        self.assertCountEqual(first["subjects"], ["Wood", "Water"])
        with only_fold():
            second = page(ws, limit="1", offset="1", subject="Wood", order="old", revision=first["revision"])
            self.assertEqual((ids(second), second["offset"]), ([close], 1))
            self.assertEqual(ids(page(ws, order="new", kind="image")), [close, photo])
            self.assertEqual(ids(page(ws, **{"from": "2025-03-02", "to": "2025-03-02"})), [clip])
            self.assertEqual(ids(page(ws, kind="video", subject="Wood")), [])
        for query in ({"limit": "0"}, {"limit": "501"}, {"offset": "-1"}, {"offset": "1.5"},
                      {"kind": "sound"}, {"order": "other"}, {"to": "2025-02-29"}):
            with self.subTest(query=query), self.assertRaises(CollatorError):
                page(ws, **query)

    @both
    def test_mistakes_stay_in_browse_without_moving_the_next_page(self, ws, photo, close, clip):
        first = page(ws, limit="1")
        self.assertEqual(ids(first), [photo])
        self.assertFalse(first["items"][0]["mistake"])
        for hidden in (True, False):
            page_regions.mistakes(ws, {"ids": [photo, clip], "hidden": hidden})
            with only_fold(photo, clip):
                second = page(ws, limit="1", offset="1", revision=first["revision"])
            self.assertEqual((second["offset"], ids(second)), (1, [clip]))
            self.assertEqual(second["items"][0]["mistake"], hidden)
            self.assertEqual(page(ws, q="trunk")["items"][0]["mistake"], hidden)
            self.assertEqual(page_browse.detail(ws, photo)["mistake"], hidden)
            self.assertFalse(page_browse.detail(ws, close)["mistake"])

    @both
    def test_long_speech_does_not_evict_display_pages(self, ws, photo, close, clip):
        with ws.writing():
            media._append(ws, clip, "speech", {"locale": "en-US", "segments": [
                {"text": "water " * 4000 + "waterfall"}]}, "transcribed")
        with mock.patch.object(page_browse, "_CACHE_BYTES", 8192):
            first = page(ws, limit="1", q="stream waterfall")
            self.assertEqual(ids(first), [clip])
            self.assertNotIn("words", first["items"][0])
            self.assertEqual((first["matched"], first["total"]), (1, 3))
            with only_fold(), mock.patch.object(page_browse.media_catalog, "visible", side_effect=AssertionError):
                second = page(ws, offset="1", limit="1", revision=first["revision"])
                self.assertEqual(ids(second), [clip])
                self.assertEqual(second["revision"], first["revision"])
                self.assertEqual(ids(page(ws, kind="image", order="new")), [close, photo])
            with only_fold(clip):
                self.assertEqual(ids(page(ws, q="waterfall")), [clip])
                self.assertEqual(ids(page(ws, q="grain")), [close])
                self.assertEqual(ids(page(ws, q="missing")), [])
            with ws.writing():
                media._append(ws, clip, "speech", {"locale": "en-US", "segments": [{"text": "lake"}]}, "revised")
            with only_fold(clip):
                changed = page(ws, offset="1", revision=first["revision"], q="lake")
                self.assertNotEqual(changed["revision"], first["revision"])
                self.assertEqual((ids(changed), changed["offset"]), ([clip], 0))
            with only_fold():
                self.assertEqual(ids(page(ws, q="waterfall")), [])

    @both
    def test_search_changes_with_the_record_and_label_names(self, ws, photo, close, clip):
        self.assertEqual(ids(page(ws, q="stripe")), [])
        with ws.writing():
            media._append(ws, photo, "frame", {"locator": photo + "#image", "model": "sample",
                          "description": "Pale bark", "observations": [{"label": "stripe"}]}, "inspected")
        with only_fold(photo):
            before = page(ws, q="TRUNK stripe pale")
            self.assertEqual(ids(before), [photo])
        photo_labels.rename(ws, "label", ["stripe"], "Band", "standard vocabulary")
        after = page(ws, q="band stripe")
        self.assertEqual(ids(after), [photo])
        self.assertNotEqual(before["revision"], after["revision"])
        self.assertEqual(media.registrations(ws), (3, 0))
        for old, new in (("brook", "spring"), ("spring", "brook")):
            with ws.writing():
                media._append(ws, clip, "speech", {"locale": "en-US", "segments": [{"text": new}]}, "transcribed")
            with only_fold(clip):
                self.assertEqual(ids(page(ws, q=new)), [clip])
                self.assertEqual(ids(page(ws, q=old)), [])
        store.rebuild(ws)
        self.assertEqual(ids(page(ws, q="band stripe")), [photo])

    @both
    def test_fences_change_the_page_and_hide_related_images(self, ws, photo, close, clip):
        photo_pairs.answer(ws, [close], [photo], "yes", "same sample")
        first = page(ws, limit="1")
        sources.set_fences(ws, [clip, close], add=[fence_for_index(ws.profile)], why="restricted")
        fresh = page(ws, limit="1", offset="1", revision=first["revision"])
        self.assertNotEqual(fresh["revision"], first["revision"])
        self.assertEqual((fresh["offset"], ids(fresh)), (0, [photo]))
        self.assertEqual((fresh["withheld"], fresh["total"], fresh["matched"]), (2, 1, 1))
        self.assertEqual(fresh["subjects"], ["Wood"])
        self.assertEqual(page(ws, q="stream")["matched"], 0)
        self.assertEqual(page_browse.detail(ws, photo)["beside"], [])
        with self.assertRaises(CollatorError):
            page_browse.detail(ws, close)
        self.assertEqual(ids(page(ws, fenced="1")), [photo, clip, close])
        self.assertEqual(page_browse.detail(ws, photo, fenced=True)["beside"][0]["id"], close)
        viewer = workspace.Workspace(ws.root, ws.config, ws.profile.for_viewer())
        self.assertEqual(ids(page(viewer, fenced="1")), [photo])
        self.assertEqual(ids(page_browse.browse(viewer, {"fenced": "1"})), [photo])
        self.assertEqual(page_browse.detail(viewer, photo, fenced=True)["beside"], [])
        with self.assertRaises(CollatorError):
            page_browse.detail(viewer, close, fenced=True)
        self.assertEqual(ids(page(ws)), [photo])
