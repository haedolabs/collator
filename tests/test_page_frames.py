"""Which frames a site offers beside a day's pictures and draws by name."""
import unittest
from unittest import mock

from collator import page_frames, page_sites, photo_lapse


class StillTests(unittest.TestCase):
    def test_a_frame_shown_by_the_time_lapse_but_missing_from_the_shortlist(self):
        sid, day = "src-000000000001", "2026-01-01"
        own = {"view": sid + "#frame:0", "source": sid, "at_ms": 0, "day": day, "when": day + "T12:00:00", "kind": "still", "fit": {}}
        site = {"id": "site-000000000001", "views": [own]}
        first = {**own, "pixels": 171, "own": True, "plainer": False, "after": None}
        key = sid + "#frame:300"
        frame = {**own, "view": key, "at_ms": 300, "fit": {"basis": "frames"}}
        kept = {"stills": {key: frame}, "pictures": [{"view": key}]}
        pictures = [{"day": day, "view": key, "frame": True}]
        with mock.patch.object(page_sites, "_site", return_value=(site, 1)), mock.patch.object(page_frames, "_best", return_value=[first]), \
                mock.patch.object(photo_lapse, "of", return_value={"pictures": pictures}), mock.patch.object(photo_lapse, "_standing", return_value=kept):
            ws = mock.Mock()
            read = lambda: page_frames.stills(ws, {"site": site["id"], "day": day})  # noqa: E731
            got = read()
            self.assertEqual((got["shown"], got["order"]), (key, [key, own["view"]]))
            self.assertEqual(page_frames.still(ws, site, key)["fit"], frame["fit"])
            self.assertIsNone(page_frames.still(ws, site, sid + "#frame:301"))
            self.assertIsNone(page_frames.still(ws, {"views": []}, key))
            kept["pictures"] = []
            self.assertIsNone(read()["shown"])
            self.assertIsNone(page_frames.still(ws, site, key))
