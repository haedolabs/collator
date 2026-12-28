"""Stretches of clips drawn side by side as one video by a small Mac helper (mac/collator_sweep.swift): each side cut from
its clip where a place lies in every frame, and showing the moment of its clip that it is to show then.

A side is asked for by a dict:

    "path":    the clip
    "clock":   [{"from", "to", "at", "till"}]      from one moment of the video to another, in milliseconds, the clip is
                                                   shown from its moment `at` to `till`, backward where `till` is before
                                                   `at`; at any other time the side is empty
    "places":  [[ms, x, y, across_x, across_y, down_x, down_y]]    where the side lies in the clip's upright frame at that
                                                   moment: its top left corner, and from there its top and its left side,
                                                   in fractions of the frame; straight between two of them
    "title":   a day as 2026-05-03, and "more", a line beneath it: written under the picture where any side has a title
    "none":    what an empty side says

Every picture is one frame of its clip, the one nearest to its moment. None is made up between two."""
from __future__ import annotations

import json
import os
import tempfile

from collator import CollatorError
from . import mac

SOURCE = mac.SOURCE.with_name("collator_sweep.swift")
METHOD = 1   # how the helper draws; another number makes every video again
EMPTY = 128  # the tone of what a clip does not show
GAP = 8      # pixels between two sides
QUALITY = 0.8  # bits for each pixel of a picture


def film(sides, to, side: int, seconds: float, told=None, rate: int = 0) -> dict:
    """Write `sides`, each `side` pixels square, as a video `seconds` long: {"seconds", "rate", "frames", "width",
    "height", "shown"}, where `shown` holds for each side the moment of its clip in every picture, or None. A `rate` of 0
    is the first clip's own, halved where it is more than 61 a second. The file `told` holds, while it works, how many
    pictures are done, and of how many."""
    fd, name = tempfile.mkstemp(prefix="collator-sweep-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"to": str(to), "told": None if told is None else str(told), "panes": sides, "width": int(side), "height": int(side), "gap": GAP,
                       "seconds": seconds, "rate": int(rate), "empty": EMPTY, "quality": QUALITY}, f)
        try:
            result = mac.run("film", name, source=SOURCE, timeout=120 + 20 * seconds)
        except (OSError, RuntimeError) as e:
            raise CollatorError(f"Could not make the video: {e}") from e
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass
    if result.get("error"):
        raise CollatorError(result["error"])
    return result
