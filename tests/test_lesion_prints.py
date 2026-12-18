"""Lesion prints: the learned map on invented weights, and turn pooling on invented pictures."""
import hashlib
import json
import math
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest
import zlib
from array import array

from collator import CollatorError, lesion_prints


def _rgb_png(path, size=96, seed=7, quarter_turns=0):
    rng = random.Random(seed)
    blobs = [(rng.randrange(size), rng.randrange(size), rng.randrange(4, 18), [rng.randrange(256) for _ in range(3)])
             for _ in range(14)]
    grid = [[(200, 160, 140)] * size for _ in range(size)]
    for y in range(size):
        for x in range(size):
            for bx, by, r, color in blobs:
                if (x - bx) ** 2 + (y - by) ** 2 <= r * r:
                    grid[y][x] = tuple(color)
    for _ in range(quarter_turns):
        grid = [list(row) for row in zip(*grid[::-1])]

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + bytes(c for px in row for c in px) for row in grid)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return path


class MetricTest(unittest.TestCase):
    def _metric(self, mean, columns):
        metric = object.__new__(lesion_prints.Metric)
        metric.inputs, metric.outputs = len(mean), len(columns)
        metric.mean, metric.columns = array("f", mean), [array("f", c) for c in columns]
        return metric

    def test_projection_centres_projects_and_scales(self):
        metric = self._metric([1, 0, 0], [[1, 0, 0], [0, 2, 0]])
        out = metric.project([4, 2, 9])
        self.assertAlmostEqual(out[0], 3 / 5, places=6)
        self.assertAlmostEqual(out[1], 4 / 5, places=6)
        with self.assertRaises(CollatorError):
            metric.project([1, 2])

    def test_refuses_weights_that_are_not_the_named_model(self):
        with tempfile.TemporaryDirectory() as folder:
            weights = array("f", [0.0] * (768 * 129)).tobytes()
            Path(folder, "weights.f32").write_bytes(weights)
            Path(folder, "metric.json").write_text(json.dumps({
                "method": lesion_prints.METHOD, "inputMethod": lesion_prints.INPUT_METHOD, "inputDimensions": 768,
                "outputDimensions": 128, "unitInput": True, "weightsSHA256": hashlib.sha256(weights).hexdigest()}))
            with self.assertRaises(CollatorError):
                lesion_prints.Metric(folder)
            with self.assertRaises(CollatorError):
                lesion_prints.Metric(Path(folder, "missing"))

    def test_pool_is_the_unit_mean_of_unit_prints(self):
        pooled = lesion_prints._pool([[3, 0], [0, 10]])
        self.assertAlmostEqual(pooled[0], math.sqrt(0.5), places=9)
        self.assertAlmostEqual(pooled[1], math.sqrt(0.5), places=9)


@unittest.skipUnless(sys.platform == "darwin", "Vision runs on macOS")
class PoolingTest(unittest.TestCase):
    def test_a_quarter_turn_leaves_the_pooled_print_nearly_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            upright = _rgb_png(Path(folder, "a.png"))
            turned = _rgb_png(Path(folder, "b.png"), quarter_turns=1)
            other = _rgb_png(Path(folder, "c.png"), seed=11)
            a, b, c = lesion_prints.pooled([upright, turned, other])
            same = sum(x * y for x, y in zip(a, b))
            different = sum(x * y for x, y in zip(a, c))
            self.assertGreater(same, 0.98)
            self.assertGreater(same, different)


if __name__ == "__main__":
    unittest.main()
