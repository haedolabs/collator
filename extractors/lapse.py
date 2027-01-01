"""The pictures of a time-lapse, chosen, lined up, drawn, and made into a video by a small Mac helper
(mac/collator_lapse.swift).

A picture is asked for by a dict: its file, `path`; the window over it, by its `corner` and its two sides, `across` and
`down`, in fractions of the upright view (photo_fits.corners); and, where they were worked out, how it is evened:

    "bend":   {"n": 5, "x": [25 numbers], "y": [25 numbers]}      where in the window each place is taken from, less where
                                                                  it is, in sides of the window
    "light":  {"n": 4, "r": [...], "g": [...], "b": [...]}        stops added to each channel, in linear light

The numbers stand at the nodes of a grid over the window, `n` a side, by rows from the top left, joined by smooth curves.
So neither the bend nor the light can say anything finer than the grid: a part of the picture is never reshaped or
recolored by itself."""
from __future__ import annotations

import json
import os
import tempfile

from collator import CollatorError
from . import mac

SOURCE = mac.SOURCE.with_name("collator_lapse.swift")
METHOD = 7   # how the helper chooses, lines up, and draws; another number makes every time-lapse again
LOCATE = 1   # how candidate sub-region crops are found in wider or skewed views
EMPTY = 128  # the tone of what a view does not show


def _job(mode, job, timeout):
    fd, name = tempfile.mkstemp(prefix=f"collator-lapse-{mode}-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(job, f)
        try:
            result = mac.run(mode, name, source=SOURCE, timeout=timeout)
        except (OSError, RuntimeError) as e:
            raise CollatorError(f"Could not work out the time-lapse: {e}") from e
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass
    if result.get("error"):
        raise CollatorError(result["error"])
    return result


def study(pictures, wide: float, box=None) -> dict:
    """Choose a picture for each day, and work out how each is bent and lit so that what they share stays put.

    `pictures` are (what is asked for, day, whether a person chose it), in the order they were taken; the days are
    numbered from 0. A reference picture has True after these. Preferences and references must pass the
    same tests of alignment and lighting as every other picture. The window asked for is `wide` times as
    large as the place's own, which lies in its middle. The one to show is looked for inside it, unless it is given:
    `box` is its left, top, and side, as shares of the window asked for. The reply:

        {"box": [left, top, side],
         "pictures": [{"at": which of `pictures`, "alike": how much it is like the others where they lie together, 0 to 1,
                       "bend": {...}, "light": {...}}],     # one a day, in order
         "alternates": [other pictures of those dates, with the same fields and the same window],
         "left_out": [{"at": which, "why": "blurred" | "part" | "turned" | "hidden" | "dark" | "small" | "unlike" | "unread"}],
         "missed": [which, …]}     # those that did not open"""
    return _job("study", {"wide": wide, "box": box, "pictures": [{"of": asked, "day": day, "said": bool(said), **({"held": True} if any(held) else {})}
                                                                 for asked, day, said, *held in pictures]}, timeout=300 + 10 * len(pictures))


def draw(pictures, side: int, empty: int = EMPTY) -> list:
    """Write each picture as a JPEG `side` pixels square. `pictures` are (what is asked for, file to write); the reply
    holds, in the same order, {"shown": how much of the window the view covers} or {"error"}."""
    return _job("draw", {"side": int(side), "empty": int(empty), "pictures": [{"of": asked, "to": str(to)} for asked, to in pictures]},
                timeout=60 + 10 * len(pictures))["pictures"]


def film(pictures, to, side: int, rest: float, fade: float, last: float, rate: int, note: str = "", skipped=()) -> dict:
    """Write the pictures as a video, each fading into the next: {"seconds", "width", "height", "frames"}. `pictures` are
    dicts: what is asked for (`of`), its `date` as 2026-05-03, the `day` in words, and its place on the line beneath,
    `at`, from 0 to 1, where `skipped` are the places of the days left out. Each stands `rest` seconds, and the last one
    `last`; a fade takes `fade`. A picture marked `change` starts a different window, so the transition passes through
    gray to keep the two windows from lying over each other. `note` says how the pictures are drawn."""
    return _job("film", {"pictures": pictures, "to": str(to), "side": int(side), "rest": rest, "fade": fade, "last": last, "rate": int(rate),
                         "note": note, "skipped": list(skipped)}, timeout=120 + 20 * len(pictures))


def locate(references, candidates, wide: float = 1.3) -> list:
    """Find where a site's reference window lies in each candidate view across scale, turn, and foreshortening.

    `references` are already-aligned `Asked` dicts of the site's wide window; `candidates` are dicts with `path` and
    optional `guess` (`Asked`) and `least_pixels`. Returns a list matching `candidates`, each `None` (readable, no match),
    `{"unread": True}` (candidate could not be decoded), or `{"corner", "across", "down", "alike", "hits"}`."""
    if not references or not candidates:
        return [None] * len(candidates)
    return _job("locate", {"wide": float(wide), "references": list(references), "candidates": list(candidates)},
                timeout=120 + 3 * len(candidates))["found"]
