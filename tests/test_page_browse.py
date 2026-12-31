"""The page's Browse tab, on invented pictures: the listing, what a fence holds back, the pictures, and a clip's ranges."""
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from collator import CollatorError, addons, media, page, page_browse, sources, workspace
from _helpers import TempCache
from test_media import clip, picture


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "ImageIO and ffmpeg")
class BrowseTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ws = workspace.init(root / "ws", "research-archive")
        folder = root / "in"
        folder.mkdir()
        still = picture(folder / "still.png")
        clip(folder / "moving.mp4", still, created="2025-03-02T10:00:00Z")
        media.add(self.ws, [folder], "S", text="skip", fences=["health"])
        self.ids = {Path(m["original_name"]).suffix: m["id"] for m in sources.list_sources(self.ws)}

    def test_a_fence_holds_back_until_asked_and_a_mark_does_not(self):
        closed = page_browse.listing(self.ws)
        self.assertEqual((closed["items"], closed["withheld"]), ([], 2))
        with self.assertRaises(CollatorError):
            page_browse.picture(self.ws, "thumb", self.ids[".png"])
        self.assertEqual(len(page_browse.listing(self.ws, fenced=True)["items"]), 2)
        self.ws.profile.fences["health"]["keeps_out"] = []
        rows = page_browse.listing(self.ws)["items"]
        self.assertEqual([r["kind"] for r in rows], ["video", "image"])  # the undated one comes last
        self.assertEqual(page_browse.detail(self.ws, self.ids[".png"])["marks"], ["health"])
        for sid in self.ids.values():
            self.assertEqual(page_browse.picture(self.ws, "thumb", sid)[:2], b"\xff\xd8")
        self.assertEqual(page_browse.picture(self.ws, "large", self.ids[".png"])[:2], b"\xff\xd8")

    def test_a_photo_is_called_and_found_by_the_word_it_was_registered_with(self):
        self.ws.profile.fences["health"]["keeps_out"] = []
        folder = self.ws.root.parent / "in"
        with mock.patch.object(addons, "modalities", return_value={**{kind: kind for kind in addons.KINDS}, "lens": "microscope", "field": "photo"}):
            for word, called in (("lens", "lens image"), ("field", "field photo"), ("microscope", "microscope image"), ("section", "thin section"), ("photo", "photo")):
                media.add(self.ws, [folder / "still.png"], "S", modality=word, text="skip", why="said again")
                self.assertEqual(page_browse.detail(self.ws, self.ids[".png"])["called"], called)
                self.assertEqual({r["kind"]: r["modality"] for r in page_browse.listing(self.ws)["items"]}, {"image": word, "video": None})
                found = page_browse.browse(self.ws, {"limit": "50", "q": word})["items"]
                self.assertEqual([r["id"] for r in found], [self.ids[".png"]])
        self.assertIsNone(page_browse.detail(self.ws, self.ids[".mp4"])["called"])

    def test_a_clip_whose_first_frames_cannot_be_decoded_is_shown_by_the_first_that_can(self):
        self.ws.profile.fences["health"]["keeps_out"] = []
        real, asked = media.visual.view, []

        def view(path, requested_ms, side=None):
            asked.append(requested_ms)
            if requested_ms is not None and requested_ms < 500:
                raise CollatorError("AVFoundation could not decode a frame at that time.")
            return real(path, requested_ms, side)

        with mock.patch.object(media.visual, "view", view):
            self.assertEqual(page_browse.picture(self.ws, "thumb", self.ids[".mp4"])[:2], b"\xff\xd8")
            self.assertEqual(asked, [0, 100, 500])
            with mock.patch.object(page_browse, "OPENING", (0, 100)), self.assertRaises(CollatorError):
                page_browse.picture(self.ws, "large", self.ids[".mp4"])
        self.assertEqual(page_browse.picture(self.ws, "thumb", self.ids[".mp4"])[:2], b"\xff\xd8")  # kept
        self.assertEqual(len(asked), 5)

    def test_a_models_description_and_traits_read_as_words(self):
        self.assertEqual(page_browse._said({"text": "None", "grain": "", "quality": "sharp"}), "None. sharp")
        self.assertEqual(page_browse._noted({"label": "mark", "region": "arm", "attributes": {"color": "red", "side": None}}), "mark · arm · red")

    def test_the_map_calls_a_mark_a_mark(self):
        def drawn():
            return page.App(self.ws).map({"view": "counts"})["figure"]

        self.assertIn("fenced: health", drawn())
        self.ws.profile.fences["health"]["keeps_out"] = []
        self.assertNotIn("fenced: health", drawn())

    def test_the_page_serves_pictures_and_a_clips_ranges_only_with_its_key(self):
        server, url = page.start(page.App(self.ws))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base, _, token = url.partition("/?t=")
        sid = self.ids[".mp4"]

        def get(path, headers=None):
            with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers or {})) as reply:
                return reply.status, reply.headers, reply.read()

        for path in (f"/views/thumb-{sid}", f"/views/clip-{sid}?t=wrong"):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                get(path)
            self.assertEqual(refused.exception.code, 403)
        whole = get(f"/views/clip-{sid}?t={token}&fenced=1")[2]
        status, headers, part = get(f"/views/clip-{sid}?t={token}&fenced=1", {"Range": "bytes=4-11"})
        self.assertEqual((status, part, headers["Content-Range"]), (206, whole[4:12], f"bytes 4-11/{len(whole)}"))
        self.assertEqual(get(f"/views/clip-{sid}?t={token}&fenced=1", {"Range": "bytes=-5"})[2], whole[-5:])
        with self.assertRaises(urllib.error.HTTPError) as past:
            get(f"/views/clip-{sid}?t={token}&fenced=1", {"Range": f"bytes={len(whole)}-"})
        self.assertEqual(past.exception.code, 416)


if __name__ == "__main__":
    unittest.main()
