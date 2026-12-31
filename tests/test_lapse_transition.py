"""The frames of a time-lapse as it passes from one window to another."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from extractors import lapse
from test_assistant_boundary import png
from test_sweep import pictures


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg") and shutil.which("swiftc"), "needs macOS, Swift, and ffmpeg")
class TransitionTests(unittest.TestCase):
    def test_only_a_change_of_window_fades_through_gray(self):
        with tempfile.TemporaryDirectory() as folder:
            red = png(Path(folder) / "red.png", (224, 40, 40))
            blue = png(Path(folder) / "blue.png", (40, 40, 224))
            shots = [{"of": {"path": str(path), "corner": [0, 0], "across": [1, 0], "down": [0, 1]},
                      "day": f"Day {i + 1}", "date": f"2026-06-0{i + 1}", "at": i / 2} for i, path in enumerate((red, blue, red))]
            shots[1]["change"] = True
            path = Path(folder) / "cuts.mp4"
            made = lapse.film(shots, path, side=160, rest=.2, fade=.7, last=.2, rate=10)
            frames = pictures(path, made["width"], made["height"])

        self.assertEqual((len(frames), made["frames"], made["seconds"]), (20, 20, 2))
        center = 3 * (80 * 160 + 80)
        tones = [frame[center:center + 3] for frame in frames]
        self.assertGreater(tones[0][0], 180)
        self.assertGreater(tones[9][2], 180)

        def fade(start, end, count, first):
            for k in range(1, count):
                t = k / count
                share = t * t * (3 - 2 * t)
                for a, b, seen in zip(start, end, tones[first + k]):
                    self.assertAlmostEqual(seen, a + (b - a) * share, delta=10, msg=f"frame {first + k}")

        gray = (32, 32, 32)
        fade(tones[0], gray, 4, 1)
        for seen in tones[5]:
            self.assertAlmostEqual(seen, 32, delta=8)
        fade(gray, tones[9], 4, 5)
        fade(tones[9], tones[18], 8, 10)
