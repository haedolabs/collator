"""Fit requests against invented views and marks."""
import itertools
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from collator import CollatorError, photo_fits


class PairQueries(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ws = SimpleNamespace(cache_dir=Path(folder.name))
        self.kept = photo_fits.Kept(self.ws)
        ready = mock.patch.object(photo_fits.visual, "ready")
        ready.start()
        self.addCleanup(ready.stop)

    def test_sorted_batches_reuse_results_and_skip_unmarked_views(self):
        keys = [f"p{n:03}" for n in range(100)]
        self.kept.add_views([(key, int(key != "blank"), 10, 10, 1, 1, None) for key in keys + ["blank"]])
        self.kept.add_fits([(keys[0], keys[1], None)])
        self.kept.add_by_place([(keys[0], keys[2], '{"agree":25}'), (keys[0], keys[3], None)])
        expected = iter(itertools.combinations(keys, 2))
        for _ in range(3):
            next(expected)

        def fit(batch):
            self.assertLessEqual(len(batch), photo_fits.FITTED)
            self.assertEqual(batch, list(itertools.islice(expected, len(batch))))
            return [(*pair, None) for pair in batch]

        pairs = itertools.chain(itertools.combinations(reversed(keys), 2),
                                [(keys[0], other) for other in ("blank", "missing", keys[0])],
                                itertools.combinations(keys, 2))
        with mock.patch.object(photo_fits, "_fitter", return_value=fit):
            self.assertEqual(photo_fits.work_out(self.ws, pairs, workers=1), 4947)
            self.assertEqual(photo_fits.work_out(self.ws, itertools.combinations(keys, 2)), 0)
        self.assertIsNone(next(expected, None))
        self.assertEqual(self.kept.one(keys[0], keys[2]), (True, {"agree": 25}))
        self.assertEqual(self.kept.one(keys[0], keys[3]), (True, None))
        self.assertFalse(self.kept.tried_by_place())

    def test_interrupted_view_is_resumed_after_its_last_committed_batch(self):
        pairs = [("a", f"b{n:04}") for n in range(1000)]
        asked = [(("v", "a", "mark"), pairs + pairs[::-1])]
        with mock.patch.object(photo_fits, "FITTED", 600), \
                mock.patch.object(photo_fits.visual, "fits", side_effect=[[None] * 600, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                photo_fits.work_out_by_place(self.ws, asked, workers=1)
        self.assertEqual(self.kept.tried_by_place(), set(pairs[:600]))
        self.assertEqual(self.kept.compared(), {})
        with mock.patch.object(photo_fits.visual, "fits", return_value=[None] * 400):
            self.assertEqual(photo_fits.work_out_by_place(self.ws, asked, workers=2), 400)
        self.assertEqual(self.kept.compared(), {"v": "mark"})
        self.assertEqual(self.kept.tried_by_place(), set(pairs))

    def test_incomplete_reply_cannot_finish_a_view(self):
        asked = [(("v", "a", "mark"), [("a", "b"), ("a", "c")])]
        with mock.patch.object(photo_fits.visual, "fits", return_value=[None]):
            with self.assertRaises(CollatorError):
                photo_fits.work_out_by_place(self.ws, asked)
        self.assertEqual(self.kept.tried_by_place(), set())
        self.assertEqual(self.kept.compared(), {})
