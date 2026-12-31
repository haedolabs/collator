"""Find the half second in which both fitted frames retain the largest part of a steadied sweep's square."""
from __future__ import annotations

import math
from functools import lru_cache

from . import CollatorError, photo_fits, photo_frames, photo_sweeps

_SQUARE = [0j, 1+0j, 1+1j, 1j]


def _cross(p, q):
    return p.real * q.imag - p.imag * q.real


def _area(shape):
    return sum(_cross(p, q) for p, q in zip(shape, shape[1:] + shape[:1])) / 2


def _clip(shape, mask):
    """Intersect two convex polygons, each ordered right, down, left, up in image coordinates."""
    # Two frames that meet only at a corner can leave four identical vertices and no edges.
    if _area(mask) <= 1e-14:
        return []
    for start, end in zip(mask, mask[1:] + mask[:1]):
        if len(shape) < 3:
            return []
        edge, p, out = end - start, shape[-1], []
        a = _cross(edge, p - start)
        for q in shape:
            b = _cross(edge, q - start)
            if (a < 0) != (b < 0):
                out.append(p + (q - p) * (a / (a - b)))
            if b >= 0:
                out.append(q)
            p, a = q, b
        shape = out
    return shape


def _frames(square, side):
    x, y, width = square
    low, high, aspects, rows, moments = side
    one = {"frames": rows, "aspects": aspects}
    for ms in moments:
        # The renderer holds an end pose when the nearest decoded picture falls just outside the pass.
        fit = photo_frames.place(one, min(high, max(low, ms)))
        if fit is None:
            raise ValueError("Missing sweep position.")
        start = (complex(*fit["b"]) - complex(x, y)) / width
        scale = complex(*fit["a"]) / width
        if not math.isfinite(abs(start) + abs(scale)) or not abs(scale):
            raise ValueError("Invalid sweep position.")
        across, down = scale * aspects[0], scale * 1j
        yield [start, start + across, start + across + down, start + down]


def _intervals(shapes, n):
    """Every n-frame interval is the tail of one block and the head of the next. Reuse both intersections."""
    for start in range(0, len(shapes) - n + 1, n):
        tails = [_SQUARE]
        for shape in reversed(shapes[start:start + n]):
            tails.append(_clip(tails[-1], shape))
        yield _area(tails[-1])
        head = _SQUARE
        for i, shape in enumerate(shapes[start + n:start + 2 * n - 1], 1):
            head = _clip(head, shape)
            yield _area(_clip(tails[n - i], head))


@lru_cache(maxsize=16)
def _best(mark, square, rate, left, right):
    n = (rate + 1) // 2
    shapes = [_clip(_clip(_SQUARE, a), b) for a, b in zip(_frames(square, left), _frames(square, right))]
    start, fraction = max(enumerate(_intervals(shapes, n)), key=lambda row: round(row[1], 10))
    return start + n // 2, round(100 * min(fraction, 1), 1)


def _side(side, times, count):
    way = side["way"]
    if way not in (1, -1) or len(times) != count or any((b - a) * way < 0 for a, b in zip(times, times[1:])):
        raise ValueError("Discontinuous sweep clock.")
    low, high = sorted((side["from_ms"], side["to_ms"]))
    rows = tuple(tuple(row[:6]) for row in photo_sweeps._rows(side))
    return low, high, tuple(side["pass"]["aspects"]), rows, tuple(times)


def most(site, planned, video) -> dict | None:
    """A frame to pause on and the estimated percentage of the crop held throughout at least half a second."""
    if not video.get("ready") or not video.get("moments") or not planned.get("timed") or planned.get("how") != photo_sweeps.STEADIED:
        return None
    try:
        rate, count = video["rate"], video["count"]
        if type(rate) is not int or type(count) is not int or not 5 <= rate <= 61 or not (rate + 1) // 2 <= count <= rate * 61:
            return None
        a, b = planned["sides"]
        left, right = video["moments"]
        square = photo_fits.squared(site["window"]["close"], a["pass"]["aspects"][1])
        frame, percent = _best(planned["mark"], tuple(square), rate, _side(a, left, count), _side(b, right, count))
        return {"frame": frame, "percent": percent} if percent > 0 else None
    except (CollatorError, ArithmeticError, IndexError, KeyError, TypeError, ValueError):
        return None
