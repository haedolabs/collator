"""Exact nearest neighbors of unit feature prints. Keep only a tile of scores and the best of each row."""
from __future__ import annotations

import heapq
import math
import sys
from array import array
from functools import lru_cache
from operator import mul

ROWS = 256
COLUMNS = 2048


@lru_cache(maxsize=1)
def _accelerate():
    if sys.platform != "darwin":
        return None
    try:
        from ctypes import CDLL, c_double, c_int, c_void_p

        multiply = CDLL("/System/Library/Frameworks/Accelerate.framework/Accelerate").cblas_dgemm
    except (ImportError, AttributeError, OSError):
        return None
    multiply.argtypes = [c_int] * 6 + [c_double, c_void_p, c_int, c_void_p, c_int, c_double, c_void_p, c_int]
    multiply.restype = None
    return multiply


def _matrix(prints, names, width):
    block = array("d")
    for name in names:
        block.extend(iter(prints[name]))
    if len(block) != width * len(names):
        raise ValueError("Feature prints differ in length.")
    return block


def _scores(prints, rows, columns):
    height, count, width = len(rows), len(columns), len(prints[rows[0]])
    if multiply := _accelerate():
        left, right = _matrix(prints, rows, width), _matrix(prints, columns, width)
        result = array("d", [0.0]) * (height * count)
        # CBLAS row-major, left unchanged, right transposed.
        multiply(101, 111, 112, height, count, width, 1.0, left.buffer_info()[0], width,
                 right.buffer_info()[0], width, 0.0, result.buffer_info()[0], count)
        for start in range(0, len(result), count):
            yield result[start:start + count]
        return
    try:
        import numpy as np
    except ImportError:
        for name in rows:
            yield [math.fsum(map(mul, prints[name], prints[other])) for other in columns]
    else:
        left = np.asarray([prints[name] for name in rows], dtype=np.float64)
        right = np.asarray([prints[name] for name in columns], dtype=np.float64)
        for row in left @ right.T:
            yield row.tolist()


def _best(prints, name, columns, scores, sources, most):
    """Break ties by ID. Recheck close scores where the matrix sum's rounding could affect their order."""
    eligible = (n for n, other in enumerate(columns) if sources[name] != sources[other])
    picks = heapq.nlargest(most + 1, eligible, key=scores.__getitem__)
    error = 4 * len(prints[name]) * sys.float_info.epsilon
    if any(scores[a] - scores[b] <= error for a, b in zip(picks, picks[1:])):
        cutoff = scores[picks[-1]] - error
        candidates = ((-math.fsum(map(mul, prints[name], prints[other])), other)
                      for other, score in zip(columns, scores) if score >= cutoff and sources[name] != sources[other])
        return heapq.nsmallest(most, candidates)
    return [(-scores[n], columns[n]) for n in picks[:most]]


def ranked(prints, members, most, sources, previous):
    """Extend a group's saved rankings when members were added. Scores stay unrounded until display."""
    if most <= 0 or len({sources[name] for name in members}) < 2:
        for name in members:
            yield name, []
        return
    if len({len(prints[name]) for name in members}) != 1:
        raise ValueError("Feature prints differ in length.")
    added = [name for name in members if name not in previous]
    for rows, candidates in ((list(previous), added), (added, members)):
        for start in range(0, len(rows), ROWS):
            block = rows[start:start + ROWS]
            best = {name: [tuple(pair) for pair in previous.get(name, [])] for name in block}
            for at in range(0, len(candidates), COLUMNS):
                columns = candidates[at:at + COLUMNS]
                for name, scores in zip(block, _scores(prints, block, columns)):
                    picks = _best(prints, name, columns, scores, sources, most)
                    merged = sorted(best[name] + picks)
                    if picks and best[name]:
                        # Equal scores can also meet across tiles or after a later intake.
                        error = 4 * len(prints[name]) * sys.float_info.epsilon
                        close = {other for a, b in zip(merged, merged[1:]) if b[0] - a[0] <= error for _, other in (a, b)}
                        if close:
                            merged = sorted((-math.fsum(map(mul, prints[name], prints[other])) if other in close else score, other)
                                            for score, other in merged)
                    best[name] = merged[:most]
            yield from best.items()
