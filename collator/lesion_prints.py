"""A print for telling one person's skin lesions apart over time.

Vision feature print revision 2 of the whole upright image at four turns, each scaled to unit length and averaged,
then a linear map learned from dated dermoscopy of other patients, printed both on a Mac and on an iPhone,
so that prints from the two agree. The map is read from a model folder and checked
against its SHA-256 before use. Prints of different methods are never compared.
"""
from __future__ import annotations

import hashlib
import json
import math
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from extractors import visual
from . import CollatorError, setting

MODEL = "lesion-metric-v2-c114185a5272"
WEIGHTS_SHA256 = "c114185a5272bbab9f45c908f3822678a4138c1e9b0f984d2033ab92ed1770d5"
METHOD = MODEL
TURNS = (0, 90, 180, 270)
PROFILE = visual.profile({"like": "object", "margin": 0, "tone": "as-shot", "side": 224, "revision": 2,
                          "turns": list(TURNS)})
INPUT_METHOD = visual.method(PROFILE) + "-upright-square-l2-v1-four-turn-mean"
WHOLE = (0.0, 0.0, 1.0, 1.0)
IMAGES_PER_RUN = 100  # four crops each: one helper run stays within visual.BATCH


def model_path(value=None) -> Path:
    return Path(value or setting("LESION_MODEL") or Path.home() / "Datasets" / "Collator" / "models" / MODEL).expanduser()


class Metric:
    """The learned map: subtract a mean, project, and scale to unit length."""

    def __init__(self, folder=None):
        folder = model_path(folder)
        try:
            manifest = json.loads((folder / "metric.json").read_text())
            weights = (folder / "weights.f32").read_bytes()
        except (OSError, ValueError) as e:
            raise CollatorError(f"The lesion model is not readable at {folder}.") from e
        if (manifest.get("method") != METHOD or manifest.get("inputMethod") != INPUT_METHOD
                or hashlib.sha256(weights).hexdigest() != WEIGHTS_SHA256 or manifest.get("unitInput") is not True):
            raise CollatorError(f"The lesion model at {folder} is not {METHOD}.")
        floats = array("f")
        floats.frombytes(weights)
        self.inputs, self.outputs = manifest["inputDimensions"], manifest["outputDimensions"]
        if len(floats) != self.inputs * (1 + self.outputs):
            raise CollatorError(f"The lesion model at {folder} is incomplete.")
        self._weights = weights
        self.mean = floats[:self.inputs]
        # Column j of the projection, so that each output is one dot product.
        self.columns = [floats[self.inputs + j::self.outputs] for j in range(self.outputs)]

    def project(self, pooled):
        if len(pooled) != self.inputs:
            raise CollatorError("This print was made by a different method.")
        centered = [p - m for p, m in zip(pooled, self.mean)]
        out = [math.fsum(c * w for c, w in zip(centered, column)) for column in self.columns]
        length = math.sqrt(math.fsum(v * v for v in out)) or 1.0
        return array("f", (v / length for v in out))


    def project_many(self, pooled):
        """`project` for many prints at once: with NumPy where it is installed, otherwise one at a time."""
        try:
            import numpy as np
        except ImportError:
            return [self.project(p) for p in pooled]
        if not pooled:
            return []
        raw = np.frombuffer(self._weights, dtype="<f4")
        mean, projection = raw[:self.inputs].astype(np.float64), raw[self.inputs:].reshape(self.inputs, self.outputs)
        X = np.asarray([list(p) for p in pooled], dtype=np.float64)
        if X.shape[1] != self.inputs:
            raise CollatorError("This print was made by a different method.")
        Y = (X - mean) @ projection.astype(np.float64)
        Y /= np.linalg.norm(Y, axis=1, keepdims=True).clip(1e-12)
        return [array("f", row.astype(np.float32).tobytes()) for row in Y]


def _pool(prints):
    total = None
    for vector in prints:
        length = math.sqrt(math.fsum(v * v for v in vector))
        if not length:
            raise CollatorError("Vision returned an empty print.")
        total = [v / length for v in vector] if total is None else [t + v / length for t, v in zip(total, vector)]
    length = math.sqrt(math.fsum(t * t for t in total))
    return [t / length for t in total]


def pooled(paths, jobs=4):
    """The four-turn mean print of each whole image, in order, or the error that kept one from being made."""
    return _each(paths, lambda four: _pool(four), jobs)


def describe(paths, metric=None, jobs=4):
    """A lesion print for each whole image, in order, or the error that kept one from being made."""
    metric = metric or Metric()
    return _each(paths, lambda four: metric.project(_pool(four)), jobs)


def _each(paths, finish, jobs):
    paths = [Path(p) for p in paths]
    visual.ready()

    def run(group):
        crops = [(path, f"lesion:{path}", WHOLE, turn, path.parent) for path in group for turn in TURNS]
        vectors = visual.describe(crops, PROFILE, keep=False)
        out = []
        for n in range(len(group)):
            four = vectors[n * len(TURNS):(n + 1) * len(TURNS)]
            failed = next((v for v in four if isinstance(v, Exception)), None)
            out.append(failed if failed else finish(four))
        return out

    groups = [paths[i:i + IMAGES_PER_RUN] for i in range(0, len(paths), IMAGES_PER_RUN)]
    with ThreadPoolExecutor(max(1, jobs)) as pool:
        return [p for part in pool.map(run, groups) for p in part]
