"""The person's media tools follow active registrations without rebuilding the store."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import TempCache, fence_for_index
from test_media_catalog import capture
from collator import addons, media, media_catalog, photo_pairs, sources, store, workspace


class NavigationTests(unittest.TestCase):
    profile = "research-archive"

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ws = workspace.init(Path(folder.name) / "archive", self.profile)

    def check_tools(self, browse, photos, matches, *, sync=True):
        if sync:
            store.sync(self.ws)
        with mock.patch.object(store, "sync", side_effect=AssertionError), \
                mock.patch.object(media, "_fold", side_effect=AssertionError), \
                mock.patch.object(sources, "load_meta", side_effect=AssertionError):
            self.assertEqual(media_catalog.navigation(self.ws), dict(browse=browse, photos=photos, matches=matches))

    def test_only_active_captures_including_held_ones(self):
        self.check_tools(False, False, False, sync=False)
        film = capture(self.ws, "lake.mp4", "Water")
        self.check_tools(True, False, False)
        image = capture(self.ws, "lake.png", "Water")
        sources.set_fences(self.ws, image, add=[fence_for_index(self.ws.profile)], why="Hold for review")
        self.check_tools(True, True, False)
        media.unregister(self.ws, [image, film], "Water", "Wrong place")
        self.check_tools(False, False, False)

    def test_microscope_and_pair_history(self):
        photo = capture(self.ws, "tree.png", "Wood")
        close = capture(self.ws, "grain.png", "Wood", modality="microscope")
        self.check_tools(True, True, True)
        photo_pairs.answer(self.ws, [close], [photo], "yes", "Same grain")
        self.check_tools(True, True, True)
        media.unregister(self.ws, [close], "Wood", "Wrong grain")
        self.check_tools(True, True, False)
        media.unregister(self.ws, [close], "Wood", "Original grain", undo=True)
        self.check_tools(True, True, True)

    def test_addon_name_and_capture_correction(self):
        sid = capture(self.ws, "section.png", "Wood", modality="magnified")
        with mock.patch.object(addons, "modalities", return_value={"magnified": "microscope"}):
            self.check_tools(True, True, True)
            media.set_apart(self.ws, [sid], "Wood", "Detached material")
            self.check_tools(True, True, False)

    def test_superseded_source_no_longer_offers_browse(self):
        capture(self.ws, "lake.png", "Water")
        self.check_tools(True, True, False)
        path = self.ws.root.parent / "lake.png"
        path.write_bytes(b"replacement")
        sources.add_paths(self.ws, [path], text="skip", supersede=True)
        self.check_tools(False, False, False)

    def test_bounded_probe_leaves_matches_available(self):
        capture(self.ws, "oak.png", "Wood")
        capture(self.ws, "elm.png", "Wood")
        with mock.patch.object(media_catalog, "NAV_IMAGES", 1), mock.patch.object(addons, "modalities", side_effect=AssertionError):
            self.check_tools(True, True, True)
        self.check_tools(True, True, False)

    def test_missing_stale_or_broken_store_keeps_tools_reachable(self):
        capture(self.ws, "lake.mp4", "Water")
        self.check_tools(True, True, True, sync=False)
        self.check_tools(True, False, False)
        self.ws.index_path.unlink()
        self.check_tools(True, True, True, sync=False)
        self.assertFalse(self.ws.index_path.exists())
        self.ws.index_path.write_bytes(b"unreadable")
        self.check_tools(True, True, True, sync=False)


class CourtNavigationTests(NavigationTests):
    profile = "court-matter"
