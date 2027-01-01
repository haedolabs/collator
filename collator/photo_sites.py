"""The same place on a subject, seen again: its views gathered, lined up, and cut to one window, oldest first.

A site is a patch of the subject that more than one view shows. Its views are photos, microscope images, and the stills
of clips (clip_stills.py). Each is lined up with the site's anchor view by a fit (photo_fits.py), or stands in the site
unaligned and says so. The site's window is the part of the anchor the series shows; its place is the region its views
are placed in (photo_regions.py), when any is, and a site with no place is still a site.

All of it is worked out from readings kept in the workspace's cache, each time it is asked for. Nothing automatic enters
the change log. A person's word does, and outranks every reading: these views show one place (`same`), these do not
(`apart`), this view lies over the anchor this way (`fit`), and this is the site's window (`window`).

How views become sites. Views are taken in the order they came into the workspace. The first that is sharp enough and in
no site yet anchors one, and gathers the views its fits reach, directly or through others, that show the same patch at a
size near its own. A view much wider than the patch joins as well, and stays free to anchor or join other sites. So a
later photo joins what is there, and never moves an earlier site's anchor. A fit stands only while the fits around it
agree: where two ways from one view to another disagree, the way with less support is dropped. Where each view then lies
in the site's window is settled from many of them at once (photo_lay.py).

Views placed in one region are compared with each other as well. What only that finds adds views and sites to these and
changes nothing in them (photo_places.py).
"""
from __future__ import annotations

import contextlib
import hashlib
import heapq
import itertools
import json
import math
import os
import sys
import threading
import time
from array import array
from collections import Counter
from pathlib import Path

from extractors import visual
from . import CollatorError, clip_stills, media, parallel, photo_fits, photo_joins, photo_lay, photo_looks, photo_pairs, photo_places, photo_regions, records, region_maps
from .fsutil import write_bytes_atomic
from .photo_areas import TOGETHER
from .photo_fits import IMAGE, back, carry, chain, parse_view, pixels, view_key
from .rules import assistant_mode
from .workspace import WorkspaceError, open_workspace

CLOSE, WIDE = "close", "wide"
VERSION = 1
MOST_TRIALS = 48  # extra starting positions per site for the time-lapse solver
SHARP_ENOUGH = 0.40   # an anchor holds at least this much fine detail (extractors/visual.py, `marks`)
LIKE_SIZED = 2.3      # views whose heights span patches within this factor of each other show one patch
SHARED = 0.5          # and share at least this much of the smaller one
SHOWN = 0.6           # a wider view belongs to a site when it shows this much of its window
AROUND = 0.5          # a fit holds this far beyond the marks it rests on, in sizes of the patch they fill
TRUSTED = 0.35        # and must hold over this much of what a view is said to show
ONE_PATCH = 0.35      # two windows that share this much of what they show together are of one patch
CLOSER = 0.5          # a view alone at its size shows a place of its own when its window is this much smaller
LEAST_PIXELS = 160    # and this many pixels of it across
STAY = 0.9            # two sites are one when this share of their views still show as much of the window, but for a tenth
HALF = 0.5            # and all of them this much of what they showed, and the window this much of each window it stands for
BORNE_OUT = 0.7       # and this share of the close views that would come lie where the join puts them, by fits of their own
OUTVOTED = 1 / 3      # and the bridges by way of other sites that lead elsewhere are no more than this beside those that agree
HOPS = 4              # fits carried through at most this many views
KEPT_FOR = 30         # seconds that what was worked out for one request serves the next, while nothing it rests on changes
SURE = 0.62           # a fit nothing else supports is this sure at least
AGREES = 0.12         # two ways from one view to another agree when they land this near each other, in heights of the closer
ALIKE = 0.55          # a view with no fit joins those taken seconds from it when its look is no farther than this
MARGIN = 1.15         # what the close views share is shown with this much room
WIDER = 2.5           # the wide window's side, in close windows
SURELY = (0.6, 0.85)  # a fit is fairly sure from the first, and sure from the second
SAME = 0.002          # one picture and a copy of it lie this near each other
FILLS = (0.3, 0.6)    # it fills the window somewhat from the first, and well from the second
FINE = 600            # pixels across the close window past which more of them show nothing more
TIGHTEST = 200        # pixels of the least sharp close view that the close window holds at least
NEAR_TIME = 600       # seconds within which views are tried against each other, however they look
BESIDE = 12           # and against no more than this many before them
STILLS = 2            # the best moments of each run of a clip that are looked at; those of one clip are not compared
THROUGH = 40          # views that fit one view and are tried against each other
LOOKED = 24           # a view is tried against this many that look most like it
ROUNDS = 3            # times the neighbors of what fits are tried in turn
BASES = ("said", "with", "label", "seen", "heard", "alike", "near")
WELL_NAMED = 0.75     # the share of its views that settles a site's place against unrelated ones
WHY = {"same": "said by a person to show one place", "apart": "said by a person not to show that place",
       None: "a person's word on these views taken back", "fit": "lined up by a person", "window": "the site's window set by a person"}
OFFERS, OFFERED = 3, 0.3  # sites offered beside one, at most, and how sure each has to be
WINDOW = "window"     # the basis of a fit that lays one site's window on another's, where no pictures do
SITE = "site"         # the log's action: everything a person said of the views of one source
LAPSE = "lapse"       # and in it, what was said of the days of a time-lapse


def _person(does: str = "says which views show one place, against the views"):
    if assistant_mode():
        raise CollatorError(f"A person {does}.")


# ---------------------------------------------------------------- what a person said

def _said(item) -> dict:
    """What a person said of a source's views, by view: {"said": {anchor: word}, "fit": {anchor: fit}, "window": {level: box},
    "lapse": {number: word}}. The last are words on single days of a time-lapse (photo_lapse.py), by the number of the change
    that said each. One is kept with the picture that stands for its day: {"at": the first few pictures of the site it was
    said at, "day": "2026-05-03", "show": True, or False for the day left out, "of": the pictures of that day the site had
    then, "among": those it shared with other sites}. With "show" None it only outranks an earlier word at that site, one
    that another site follows too."""
    return ((item or {}).get("kept", {}).get(SITE) or {}).get("views", {})


def _day_words(state) -> dict:
    """Every word on a day of a site, by each source it was said of. `state` is that of every source registered: one that
    no longer is says nothing of the site a word was said at."""
    out = {}
    for item in state.values():
        for view, there in _said(item).items():
            for number, word in there.get(LAPSE, {}).items():
                at = [one for one in word["at"] if parse_view(one)[0] in state]
                for sid in {parse_view(one)[0] for one in (*word["of"], *word["among"])}:
                    out.setdefault(sid, []).append({**word, "at": at, "view": view, "change": int(number)})
    return out


def _said_at(word, core) -> bool:
    """Whether the site with these pictures is the one a word was said at: it has most of the first few that one had, or half
    of them and the first, since any one of them, the anchor too, may have gone to another site."""
    here = [view in core for view in word["at"]]
    return 2 * sum(here) + any(here[:1]) > len(here)


def _said_days(words, rows, at=None) -> dict:
    """The words that hold for the days of a site with these views, {day: [word]}, the latest first. `words` are all there
    are, as _day_words gives them.

    A word holds at the site it was said at, while a source it was said of still shows that day there. Where that site was
    parted, the pictures tell which part was meant: the one chosen brings its word along, and a day stays left out while it
    has no other picture than those. A wide picture that several sites share tells nothing."""
    core, by_day, out = {row["view"] for row in rows if row["core"]}, {}, {}
    for row in rows:
        by_day.setdefault(row["day"], set()).add(row["view"])

    def holds(word, here):
        if word["show"] and word["view"] not in here:
            return False
        own = core & here & set(word["of"])
        return _said_at(word, core if at is None else at) or (word["view"] in own if word["show"] else bool(own) and here <= {*word["of"], *word["among"]})

    for day, here in by_day.items():
        said = {(word["view"], word["change"]): word for sid in {parse_view(view)[0] for view in here}
                for word in words.get(sid, ()) if word["day"] == day and not word.get("only")}
        held = sorted((word for word in said.values() if holds(word, here)), key=lambda word: -word["change"])
        if held:
            out[day] = held
    return out


def _said_frames(words, rows, at=None, modality=None) -> dict:
    """The words that hold for single frames of a time-lapse at a site with these views, {view: [word]}, the latest
    first. A rescued frame of a clip whose source is here keeps its word too."""
    core = {row["view"] for row in rows if row["core"]}
    sources = {parse_view(row["view"])[0] for row in rows}
    days = {row["day"] for row in rows if row["day"]}
    seen = {}
    for sid in sources:
        for word in words.get(sid, ()):
            if not word.get("only") or word["day"] not in days:
                continue
            if word.get("modality") and word["modality"] != modality:
                continue
            if _said_at(word, core if at is None else at) or bool(core & set(word["of"])):
                seen.setdefault(word["view"], {})[word["change"]] = word
    return {view: sorted(held.values(), key=lambda word: -word["change"]) for view, held in seen.items()}


def _frames_out(words, rows, at=None, modality=None) -> dict:
    return {view: held[0]["day"] for view, held in _said_frames(words, rows, at, modality).items() if held[0]["show"] is False}


def _days_named(state, known) -> set:
    """The views, of those this reader is shown, that a person's words on days of a time-lapse are kept with and find their
    site again by."""
    return {one for item in state.values() for view, there in _said(item).items() if view in known
            for word in there.get(LAPSE, {}).values() if word["show"] is not None for one in (view, *word["at"]) if one in known}


def _spoken(state, known) -> tuple:
    """(words: {(view, anchor): "same" | "apart"}, fits: {(view, anchor): fit}, windows: {view: {level: box}}) about the
    views this reader is shown, `known` by name. A word on two views that no site can hold together is passed over: a
    photo's package, and so its map, can change after it."""
    words, fits, windows = {}, {}, {}

    def alike(view, other):
        return other in known and _group(known[view]) == _group(known[other])

    for sid, item in state.items():
        for view, there in _said(item).items():
            if view not in known:
                continue
            words.update({((view, anchor)): word for anchor, word in there.get("said", {}).items() if alike(view, anchor)})
            fits.update({((view, anchor)): fit for anchor, fit in there.get("fit", {}).items() if alike(view, anchor)})
            if there.get("window"):
                windows[view] = there["window"]
    return words, fits, windows


# ---------------------------------------------------------------- the views

def _eligible(card) -> bool:
    """What is set apart shows something taken from the subject, not a patch of it, unless its labels also place it.
    What its registration sets apart is no view of the subject at all."""
    return not card["apart"] or (card["apart"] != photo_regions.REGISTERED and card["kind"] == "clip" and bool(card["places"]))


def _views(ws, state, metas, cards) -> dict:
    """Every view that may show a place, by name, in the order its source came in: its source, kind, time, and shape."""
    clips = {sid: metas[sid] for sid, card in cards.items() if card["kind"] == "clip" and _eligible(card) and photo_looks.open_to(ws, metas[sid])}
    try:
        scans = clip_stills.on_file(ws, clips) if clips else {}
    except CollatorError:
        scans = {}
    spoken = {view for item in state.values() for view, there in _said(item).items() for view in (view, *there.get("said", {}), *there.get("fit", {}))}
    out = {}
    for sid, card in cards.items():
        capture, meta = state[sid]["capture"], metas[sid]
        if card["apart"] == photo_regions.REGISTERED or not photo_looks.open_to(ws, meta):
            continue
        base = {"source": sid, "map": card["map"], "subject": card["subject"], "when": capture["captured_at"],
                "aspect": capture["width"] / capture["height"] if capture.get("height") else 1.0, "height": capture.get("height") or 0,
                "added": meta.get("added_at") or ""}
        if card["kind"] == "clip":
            moments = {still["at_ms"]: {"track": track["track"], "sharp": still.get("sharp"), "steady": still.get("steady")}
                       for track in scans.get(sid, {}).get("tracks", ()) for still in track["stills"][:STILLS]}
            for view in spoken:
                source, at = parse_view(view)
                if source == sid and at is not None:
                    track = next((t["track"] for t in scans.get(sid, {}).get("tracks", ()) if t["from_ms"] <= at <= t["to_ms"]), None)
                    moments.setdefault(at, {"track": track, "sharp": None, "steady": None})
            for at, still in sorted(moments.items()):
                view = view_key(sid, at)
                out[view] = {**base, **still, "view": view, "at_ms": at, "kind": "still", "group": "photo"}
        elif _eligible(card) or view_key(sid) in spoken:
            view = view_key(sid)
            out[view] = {**base, "view": view, "at_ms": None, "kind": card["kind"], "group": card["kind"], "track": None, "sharp": None}
    order = sorted(out, key=lambda v: (out[v]["added"], out[v]["when"] or "~", out[v]["source"], out[v]["at_ms"] or 0))
    for n, view in enumerate(order):
        out[view]["order"] = n
        out[view]["pixels"] = pixels(view, metas)
    return {view: out[view] for view in order}


# ---------------------------------------------------------------- the fits between them

def _corner_gap(one, other, aspect) -> float:
    """How far apart two fits put the middle of a view: the most any corner of its middle half lands from itself, in
    heights of the closer of the two views."""
    scale = min(1.0, one["scale"]) or 1.0
    most = 0.0
    for point in ((0.25 * aspect, 0.25), (0.75 * aspect, 0.25), (0.25 * aspect, 0.75), (0.75 * aspect, 0.75)):
        (x, y), (u, v) = carry(one, point), carry(other, point)
        most = max(most, math.hypot(x - u, y - v) / scale)
    return most


def _graph(views, found, fits, doubted=None) -> dict:
    """The fits that stand, by view: {view: {other: the fit that carries view onto other}}. A person's stand as given.
    `doubted` is filled with those that would stand but for the second look at them (photo_fits.look_again), by their two views."""
    at, whole = {}, {}
    for view, row in views.items():
        at.setdefault(row["pixels"], []).append(view)
    graph = {view: {} for view in views}

    def join(first, second, fit):
        graph[first][second] = fit
        graph[second][first] = photo_fits.turned(fit)

    for (a, b), row in found.items():
        if a not in at or b not in at:
            continue
        for first in at[a]:
            for second in at[b]:
                one, two = views[first], views[second]
                if _group(one) != _group(two) or one["source"] == two["source"] or one.get("nobody") or two.get("nobody"):
                    continue
                fit = photo_fits.claim(row, (one["aspect"], two["aspect"]))
                if fit:
                    join(first, second, fit)
                    if row.get("holds") is False:
                        whole[first, second] = photo_fits.claim({**row, "holds": True}, (one["aspect"], two["aspect"]))
    by_person = {}
    for (view, anchor), fit in sorted(fits.items()):
        by_person[frozenset((view, anchor))] = (view, anchor, {**fit, "sure": 1.0, "basis": "person", "points": 0, "by_chance": 0.0,
                                                               "aspects": [views[view]["aspect"], views[anchor]["aspect"]]})
    # A fit that disagrees with more ways around it than agree with it is dropped, and so is an unsure one nothing supports.
    drop = []
    for first in graph:
        for second, fit in graph[first].items():
            if first > second or frozenset((first, second)) in by_person:
                continue
            for_it = against = 0.0
            small, large = sorted((graph[first], graph[second]), key=len)
            for between in small:
                if between in large:
                    way = chain(graph[first][between], graph[between][second])
                    weight = min(graph[first][between]["sure"], graph[between][second]["sure"])
                    if _corner_gap(fit, way, views[first]["aspect"]) <= AGREES * (1 + max(0.0, fit["scale"] - 1)):
                        for_it += weight
                    else:
                        against += weight

            def falls(sure):
                return against > for_it + 0.5 * sure or (not for_it and sure < SURE)

            if falls(fit["sure"]):
                drop.append((first, second))
                pair = (first, second) if (first, second) in whole else (second, first)
                if doubted is not None and pair in whole and not falls(whole[pair]["sure"]):
                    doubted[pair] = whole[pair]
    for first, second in drop:
        del graph[first][second], graph[second][first]
    for view, anchor, fit in by_person.values():
        join(view, anchor, fit)
    return graph


def _by_word(graph, doubted, words, fits, windows, on_days=()) -> tuple:
    """(the graph with the doubted fits that a person's word needs, the doubted ones left out). Where a person spoke of a
    site, or of a day of its time-lapse, or put a view in one, a second look takes neither from them: a view they named
    keeps its fits when it has no other, and one they said to show a place keeps those that lead there."""
    same = _said_same(words, fits)
    named = {view for pair in same for view in pair} | {other for (_, other), word in words.items() if word == "apart"} | windows.keys() | set(on_days)
    bare = {view for view in named if view in graph and not graph[view]}
    needed = {pair for pair in doubted if bare.intersection(pair)}
    for pair in doubted.keys() - needed:
        if any(one in pair and _led_between(graph, pair[pair[0] == one], other) for view, place in same for one, other in ((view, place), (place, view))):
            needed.add(pair)
    for view, other in sorted(same):
        needed |= _doubted_between(graph, doubted, needed, view, other)
    if needed:
        graph = _with(graph, {pair: doubted[pair] for pair in needed})
    return graph, {pair: fit for pair, fit in doubted.items() if pair not in needed}


def _doubted_between(graph, doubted, needed, view, other) -> set:
    """The doubted fits on the way from one view to another, no longer than a site reaches, that takes the fewest more
    than those `needed` already, or none where there is no such way."""
    beside = {}
    for pair in doubted:
        for one, two in (pair, pair[::-1]):
            beside.setdefault(one, []).append((two, pair))
    queue, seen = [(0, 0, view, ())], {}
    while queue:
        more, hops, here, way = heapq.heappop(queue)
        if here == other:
            return set(way)
        if hops == HOPS or here not in graph or seen.get(here, HOPS) <= hops:
            continue
        seen[here] = hops
        for there in graph[here]:
            heapq.heappush(queue, (more, hops + 1, there, way))
        for there, pair in beside.get(here, ()):
            heapq.heappush(queue, (more, hops + 1, there, way) if pair in needed else (more + 1, hops + 1, there, (*way, pair)))
    return set()


def _with(graph, more) -> dict:
    out = {view: dict(fits) for view, fits in graph.items()}
    for (first, second), fit in more.items():
        out[first][second], out[second][first] = fit, photo_fits.turned(fit)
    return out


def _reach(graph, anchor, without=(), most=HOPS) -> dict:
    """Every view the fits lead to from an anchor by the surest way: {view: the fit that carries it onto the anchor}."""
    one = {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "turn": 0.0, "scale": 1.0}
    out, queue, count = {}, [(0.0, 0, anchor, 0, one, 1.0, {"points": 0, "by_chance": 0.0, "basis": "anchor", "holds": None})], 0
    while queue:
        cost, hops, view, _, fit, sure, rest = heapq.heappop(queue)
        if view in out:
            continue
        out[view] = {**fit, "sure": round(sure, 3), "hops": hops, **rest}
        if hops == most:
            continue
        for other, step in graph[view].items():
            if other in out or other in without:
                continue
            onto = graph[other][view]
            more = cost - math.log(max(1e-3, step["sure"])) + 0.05
            if hops:
                least = min((out[view], onto), key=lambda f: f["sure"])
                said = {"points": min(out[view]["points"], onto["points"]) if "person" not in (out[view]["basis"], onto["basis"]) else 0,
                        "by_chance": max(out[view]["by_chance"], onto["by_chance"]), "basis": least["basis"]}
            else:
                said = {"points": onto["points"], "by_chance": onto["by_chance"], "basis": onto["basis"]}
            said["holds"] = _holds(onto, out[view])
            count += 1
            heapq.heappush(queue, (more, hops + 1, other, count, chain(onto, fit) if hops else {k: onto[k] for k in one}, sure * step["sure"], said))
    return out


def _holds(onto, fit):
    """The part of the anchor over which a way of fits can be trusted: near the marks each of them rests on. A subject
    turns and bends, so two views that agree in one part of it need not in another. None is all of it."""
    held = fit["holds"]
    if "rests" not in onto:
        return held
    left, top, right, bottom = onto["rests"][1]
    corners = [carry(fit, p) for p in ((left, top), (right, top), (right, bottom), (left, bottom))]
    xs, ys = [p[0] for p in corners], [p[1] for p in corners]
    room = AROUND * max(max(xs) - min(xs), max(ys) - min(ys))
    box = (min(xs) - room, min(ys) - room, max(xs) + room, max(ys) + room)
    return box if held is None else (max(box[0], held[0]), max(box[1], held[1]), min(box[2], held[2]), min(box[3], held[3]))


def _trusted(fit, shape) -> float:
    """How much of a shape on the anchor lies where a fit can be trusted."""
    if fit["holds"] is None:
        return 1.0
    whole = _area(shape)
    box = fit["holds"]
    kept = _within(shape, box) if box[2] > box[0] and box[3] > box[1] else []
    return _area(kept) / whole if kept and whole else 0.0


# ---------------------------------------------------------------- patches and windows

def _footprint(fit, aspect) -> list:
    """The corners of a view as they lie on the anchor, in order around it."""
    return [carry(fit, p) for p in ((0.0, 0.0), (aspect, 0.0), (aspect, 1.0), (0.0, 1.0))]


def _area(shape) -> float:
    return abs(sum(x * v - u * y for (x, y), (u, v) in zip(shape, shape[1:] + shape[:1]))) / 2


def _corners(square) -> list:
    left, top, side = square
    return [(left, top), (left + side, top), (left + side, top + side), (left, top + side)]


def _within(shape, box) -> list:
    """The part of a shape inside an upright box of left, top, right, bottom."""
    for axis, limit, sign in ((0, box[0], 1), (0, box[2], -1), (1, box[1], 1), (1, box[3], -1)):
        kept = []
        for here, there in zip(shape, shape[1:] + shape[:1]):
            inside, next_inside = sign * (here[axis] - limit) >= 0, sign * (there[axis] - limit) >= 0
            if inside:
                kept.append(here)
            if inside != next_inside:
                part = (limit - here[axis]) / (there[axis] - here[axis])
                kept.append((here[0] + part * (there[0] - here[0]), here[1] + part * (there[1] - here[1])))
        shape = kept
        if len(shape) < 3:
            return []
    return shape


def _covers(fit, aspect, square) -> float:
    """How much of a square, [left, top, side], a view shows."""
    left, top, side = square
    shape = _within(_footprint(fit, aspect), (left, top, left + side, top + side))
    return min(1.0, _area(shape) / (side * side)) if shape else 0.0


def _core(reached, anchor, views) -> list:
    """The views that show the anchor's patch at a size near its own."""
    aspect = views[anchor]["aspect"]
    out = []
    for view, fit in reached.items():
        if not 1 / LIKE_SIZED <= fit["scale"] <= LIKE_SIZED:
            continue
        shape = _footprint(fit, views[view]["aspect"])
        shared = _within(shape, (0.0, 0.0, aspect, 1.0))
        if shared and _area(shared) >= SHARED * min(_area(shape), aspect) and _trusted(fit, shared) >= TRUSTED:
            out.append(view)
    return out


GRID = 24
CLOSEST = 40  # the surest views that a window is worked out from


def _window(reached, core, anchor, views) -> list:
    """The square, [left, top, side] on the anchor, that holds what most of the close views share, no tighter than the
    least sharp of them can fill."""
    aspect = views[anchor]["aspect"]
    core = sorted(core, key=lambda view: (-reached[view]["sure"], views[view]["order"]))
    across = max(4, round(GRID * aspect))
    grid = [complex((col + 0.5) / across * aspect, (row + 0.5) / GRID) for row in range(GRID) for col in range(across)]
    held = [0] * len(grid)
    for view in core[:CLOSEST]:
        turn, shift, mirror = photo_fits._numbers(back(reached[view]))
        wide = views[view]["aspect"]
        for n, z in enumerate(grid):
            z = turn * (photo_fits._mirrored(z) if mirror else z) + shift
            held[n] += 0 <= z.real <= wide and 0 <= z.imag <= 1
    need = max(2 if len(core) > 1 else 1, math.ceil(0.75 * min(len(core), CLOSEST)))
    need = min(need, max(held))
    cells = [(z.real, z.imag) for z, much in zip(grid, held) if much >= need]
    x, y = sum(c[0] for c in cells) / len(cells), sum(c[1] for c in cells) / len(cells)
    side = math.sqrt(len(cells) * (aspect / across) * (1 / GRID))
    # Pixels of a view across one height of the anchor: a view that lies small on the anchor holds more of them.
    least = min((views[view]["height"] / reached[view]["scale"] for view in core if views[view]["height"]), default=1000.0)
    side = min(max(side * MARGIN * 0.9, TIGHTEST / max(1.0, least)), min(aspect, 1.0))
    return [_kept(x - side / 2, side, aspect), _kept(y - side / 2, side, 1.0), side]


def _kept(low, side, most) -> float:
    """Where a span of this length starts so that it stays inside, or is centred when it cannot."""
    return (most - side) / 2 if side >= most else max(0.0, min(most - side, low))


def _wide(square, aspect) -> list:
    left, top, side = square
    more = min(WIDER * side, max(aspect, 1.0))
    return [_kept(left + side / 2 - more / 2, more, aspect), _kept(top + side / 2 - more / 2, more, 1.0), more]


def _box(square, aspect) -> list:
    left, top, side = square
    return [round(left / aspect, 5), round(top, 5), round(side / aspect, 5), round(side, 5)]


# ---------------------------------------------------------------- the place

def _up(chart, region) -> list:
    return [region, *chart.above(region)]


def _settle(votes, chart):
    """(region, side, conflict) from {(region, side): weight}. A part stands before a region it is in when enough of the
    votes name it. Views placed in several parts of one region are of that region, unless it is the whole subject. A
    few views placed elsewhere do not outweigh the rest; two places each well supported settle nothing."""
    total = sum(votes.values())
    if not total:
        return None, None, []
    regions = Counter()
    for (region, _), weight in votes.items():
        regions[region] += weight
    # Each vote for a wider region also bears out the parts of it that were named.
    named = {r for r, w in regions.items() if w >= 0.2 * total} or {max(regions, key=lambda r: (regions[r], r))}
    leaves = {r for r in named if not any(r != other and r in chart.above(other) for other in named)}

    def common(some):
        first, *rest = sorted(some)
        return next((r for r in _up(chart, first) if all(r in _up(chart, other) for other in rest)), None)

    region = common(leaves)
    whole = region is not None and len(leaves) > 1 and chart.whole(region)
    if region is None or whole:
        # Unrelated regions: one stands only when nearly every vote is for it, a region it is in, or a part of it.
        support = {r: sum(w for other, w in regions.items() if r in _up(chart, other) or (other in _up(chart, r) and not chart.whole(other)))
                   for leaf in leaves for r in _up(chart, leaf) if not chart.whole(r) or not any(r in chart.above(o) for o in leaves)}
        best = max(support, key=lambda r: (support[r], len(chart.above(r)), r)) if support else None
        if best is None or support[best] < WELL_NAMED * total:
            return None, None, sorted(leaves)
        inside = {leaf for leaf in leaves if best in _up(chart, leaf)} or {best}
        region = common(inside) or best
    near = Counter()
    for (other, side), weight in votes.items():
        if side and (region in _up(chart, other) or other in _up(chart, region)):
            near[side] += weight
    side = None
    if near and getattr(chart, "regions", {}).get(region, {}).get("sided"):
        best, weight = min(near.items(), key=lambda pair: (-pair[1], pair[0]))
        if weight >= WELL_NAMED * sum(near.values()):
            side = best
    return region, side, []


def _meet(chart, one, other) -> bool:
    """Whether two places are one within the other, on no two sides."""
    return ((one["region"] in _up(chart, other["region"]) or other["region"] in _up(chart, one["region"]))
            and (one["side"] == other["side"] or None in (one["side"], other["side"])))


def _sided(chart, place, others) -> dict:
    """A place with the one side that others name, where it names none itself and is of a region that has sides."""
    sides = {other["side"] for other in others if other["side"]}
    return {**place, "side": sides.pop()} if not place["side"] and len(sides) == 1 and chart.sided(place["region"]) else place


def _place(site, cards, chart, heard) -> dict:
    """Where a site is: the place its views are placed in, by the strongest basis any of them has. A view that shows the
    patch among much else says less of it than one that shows little more."""
    tiers = {}
    for row in site["views"]:
        weight = 1.0 if row["core"] else 0.4
        places = cards[row["source"]]["places"]
        if row["kind"] == "still":
            # What a clip shows somewhere in its length says little of one moment, unless it is one place throughout.
            # Where a person says the clip was taken, what is heard only picks among the places they named.
            named, said = heard.get(row["view"], []), [place for place in places if place["basis"] == "said"]
            if len(said) == 1:
                places = said
            elif said:
                places = [_sided(chart, place, met) for place in named if (met := [other for other in said if _meet(chart, place, other)])]
            elif named or len(places) > 1:
                places = named
        for place in places:
            tiers.setdefault(place["basis"], Counter())[(place["region"], place["side"])] += weight / len(places)
    conflict = []
    for basis in sorted(tiers, key=lambda b: BASES.index(b) if b in BASES else len(BASES)):
        region, side, against = _settle(tiers[basis], chart)
        if region is not None:
            return {"region": region, "side": side, "basis": basis, "name": chart.name(region, side)}
        conflict = conflict or against
        if basis == "said":
            break
    return {"region": None, "side": None, "basis": None, "name": None, **({"conflict": [chart.name(r) for r in conflict]} if conflict else {})}


def _heard(ws, views, state, charts) -> dict:
    """The places named aloud around the moment of each still, by view, less those a person said its clip does not show."""
    out, said = {}, {}
    for view, row in views.items():
        if row["kind"] != "still":
            continue
        sid = row["source"]
        if sid not in said:
            try:
                said[sid] = clip_stills.heard(ws, sid, state[sid])
            except CollatorError:
                said[sid] = []
        chart = charts[row["map"]]
        if not isinstance(chart, region_maps.Map):
            continue
        near = [words for words in said[sid] if words["from_ms"] - 4000 <= row["at_ms"] <= words["to_ms"] + 4000]
        places = {place for words in near for place in chart.locate(words["text"])["regions"]}
        kept = [place for region, side in sorted(places, key=str) if (place := photo_regions._place(state[sid], chart, region, side, "heard"))]
        if kept:
            out[view] = kept
    return out


# ---------------------------------------------------------------- sites

def _led_between(graph, view, other) -> bool:
    """Whether fits lead from one view to another, however many it takes."""
    seen, todo = {view}, [view]
    while todo:
        more = graph[todo.pop()].keys() - seen
        seen |= more
        todo += more
    return other in seen


def _gathered(views, graph, words, fits, sharp, parted=None) -> tuple:
    """(the sites that the fits alone give, as `_found` describes them; how a view is given a site of its own). `parted`
    are the views that no way may lead to from a view so given a site, by that view; it may be filled in later."""
    parted = {} if parted is None else parted
    apart = {}
    for (view, other), word in words.items():
        if word == "apart":
            apart.setdefault(view, set()).add(other)
            apart.setdefault(other, set()).add(view)
    # A view that no fit leads to a place has nothing to leave there.
    leaving = {view for (view, other), word in words.items() if word == "apart" and _led_between(graph, view, other)}
    tied = {view for pair in _said_same(words, fits) for view in pair}
    sites, taken = [], set()

    def gather(anchor):
        refused = apart.get(anchor, set())
        out = refused.union(parted.get(anchor, ()), *(site["core"] for site in sites if site["core"] & refused)) - {anchor}
        reached = _reach(graph, anchor, out)
        # Of two others said to show different places, the one the word was said of leaves.
        more = {view for (view, other), word in words.items() if word == "apart" and view in reached and other in reached and view != anchor}
        return _reach(graph, anchor, out | more) if more else reached

    def begin(anchor, reached, core, square=None):
        site = {"anchor": anchor, "reached": reached, "core": core, "person": {}, "number": max((s["number"] for s in sites), default=0) + 1, "also": [], "groups": []}
        site["square"] = square or _window(reached, [view for view in core if view in reached], anchor, views)
        sites.append(site)
        return site

    # A view a person took out of a place never anchors it for the others: it is looked at after them.
    for view in sorted(views, key=lambda v: v in leaving):
        if view in taken or not graph[view] or (sharp.get(view, 1.0) < SHARP_ENOUGH and view not in tied):
            continue
        reached = gather(view)
        core = {other for other in _core(reached, view, views) if other not in taken} | {view}
        several = len({(views[other]["source"], views[other]["track"]) for other in core}) > 1
        square = _window(reached, core, view, views)
        patch = next((site for site in sites if _one_patch(site["reached"].get(view), site, square, several)), None)
        if patch is None:
            told_apart = [site for site in sites if any(apart.get(other, set()) & core for other in site["core"] | {site["anchor"]})]
            patch, onto = _bridged([site for site in sites if site not in told_apart], reached, square, several, views)
            if patch is not None:
                for other in core - patch["reached"].keys():
                    if (far := _onward(reached[other], onto)) and far["sure"] >= SURE:
                        patch["reached"][other] = far
        if patch is not None:
            joining = {other for other in core if other in patch["reached"]}
            if several:
                patch["core"] |= joining
            taken |= joining
        elif len({views[other]["source"] for other in reached}) > 1:  # one clip alone shows a place at one time only
            begin(view, reached, core, square)
            taken |= core
    return sites, lambda view: begin(view, gather(view), {view})


def _whole(views, graph, words, fits, sharp, verdicts) -> dict:
    """The sites with each group of views parted from an anchor that nothing ties it to but a way through other views, or
    one or two fits on few marks (photo_lay.untied), as far as the `verdicts` on file say: {"first": what `_gathered`
    gives, "parted": the views that no way may lead to, by anchor, "base": the sites with none parted, "unsettled":
    [(anchor, mark, square, fits)] of those still to be looked at}. Where a site has changed since, the last word on it
    serves until then. The other sites stay as they are."""
    parted = {}
    sites, begin = _gathered(views, graph, words, fits, sharp, parted)
    base, unsettled = [dict(site) for site in sites], {}
    while True:
        more = False
        for site in list(sites):
            if len(site["reached"]) < 3 or not _listed(site, views, words):
                continue
            anchor, square = site["anchor"], _framed(site, views, {})[0]
            mine = {view: site["reached"][view] for view in _showing(site, views, square) - _refused(site, words) - site.get("unlined", set())}
            tied, groups = photo_lay.loose(graph, anchor, square, mine)
            if not groups:
                continue
            of = hashlib.sha256(repr(sorted((one, two, fit["a"], fit["b"]) for one in mine for two, fit in graph[one].items() if one < two and two in mine)).encode()).hexdigest()
            mark, kept = photo_lay.mark_of(anchor, square, mine) + of[:32], verdicts.get(anchor, ())
            found = next((row for name, row in kept if name == mark), None)
            if found is None:
                unsettled.setdefault((anchor, mark), (anchor, mark, square, mine))
                found = kept[0][1] if kept else {"groups": [], "tied": []}
            for group in found["groups"]:
                group = {view for view in group if view in mine}
                if len(group) < 2 or not any(group & some for some in groups) or parted.get(anchor, set()) >= group:
                    continue
                parted[anchor] = parted.get(anchor, set()) | group
                for view in group:
                    parted[view] = parted.get(view, set()) | {other for other in found["tied"] if other in views} | {anchor}
                _part_off(sites, site, group, views, graph, words, sharp)
                more = True
        if not more:
            if parted:
                _none_left_out(sites, base, views, words)
            return {"first": (sites, begin), "parted": parted, "base": base, "unsettled": list(unsettled.values())}


def _part_off(sites, site, group, views, graph, words, sharp) -> None:
    """Take a group of views out of a site and give it one of its own, with the views that only a way through the group
    leads to. Where that would be no site, as with moments of one clip alone, they stay and are not lined up."""
    old, anchors = site["reached"], {one["anchor"] for one in sites}
    outside = graph.keys() - old.keys()
    stays = _reach(graph, site["anchor"], group | outside)
    goes = {view for view in old if view in group or view not in stays and graph[view].keys() & group}
    first = min((view for view in goes - anchors), key=lambda view: (view not in site["core"], sharp.get(view, 1.0) < SHARP_ENOUGH, views[view]["order"], view), default=None)
    if first is not None:
        # All of these were in the site before, so none is lost for being many steps away, as long as the way is sure.
        reached = {view: fit for view, fit in _reach(graph, first, (old.keys() - goes) | outside, len(goes)).items() if fit["hops"] <= HOPS or fit["sure"] >= SURE}
        onto = {**back(old[first]), **{key: old[first][key] for key in ("sure", "hops", "points", "by_chance", "basis")}, "holds": None}
        for view in goes - reached.keys():
            if (far := _onward(old[view], onto)) and far["sure"] >= SURE:
                reached[view] = far
        core = ((site["core"] & goes) | {first}) & reached.keys()
        new = {"anchor": first, "reached": reached, "core": core, "person": {}, "number": max(one["number"] for one in sites) + 1, "also": [], "groups": [],
               "square": _window(reached, list(core), first, views)}
        if _listed(new, views, words):
            goes &= reached.keys()
            site["reached"] = {view: stays.get(view, fit) for view, fit in old.items() if view not in goes}
            site["core"] = site["core"] - goes
            sites.append(new)
    if left := group & site["reached"].keys():
        site["unlined"] = site.get("unlined", set()) | left


def _stay(view) -> tuple:
    """What a site shows once: a photo, or one stay of a clip."""
    return (view["source"], view["track"]) if view["kind"] == "still" and view["track"] is not None else (view["view"], None)


def _shown_in(sites, views, words) -> set:
    """The views that some site shows."""
    return set().union(*(_showing(site, views, _framed(site, views, {})[0]) | site["person"].keys() for site in sites if _listed(site, views, words)))


def _none_left_out(sites, before, views, words) -> None:
    """Keep each view that a site showed `before` a group was parted from it and that shows no site's window now: in the
    site where it covers most of that, and not lined up."""
    shown = {_stay(views[view]) for view in _shown_in(sites, views, words)}
    for view in sorted(_shown_in(before, views, words)):
        if _stay(views[view]) in shown:
            continue
        there = [site for site in sites if view in site["reached"] and _listed(site, views, words) and view not in _refused(site, words)]
        if there:
            home = max(there, key=lambda site: _covers(site["reached"][view], views[view]["aspect"], _framed(site, views, {})[0]))
            _listed_only(home, view, home["reached"][view], views)
            shown.add(_stay(views[view]))


def _listed_only(site, view, fit, views) -> None:
    """Show a view in a site, not lined up, the site's window as it is."""
    site["framed"] = _framed(site, views, {})[0]
    site["reached"], site["core"] = {**site["reached"], view: fit}, site["core"] | {view}
    site["unlined"] = site.get("unlined", set()) | {view}


def _as_led(before, sites, earlier, ways) -> list:
    """The bridges with those from views in no site to the sites that no parting changed as they were `earlier`: a view
    that a group left behind is no reason to bring something else to a site beside it."""
    was, now = ({site["anchor"]: site["reached"].keys() for site in some} for some in (before, sites))
    same = {anchor for anchor, held in was.items() if now.get(anchor) == held}

    def alone(way) -> bool:
        ends = [end in was or end in now for end in (way["first"], way["second"])]
        return sum(ends) == 1 and way["first" if ends[0] else "second"] in same
    return [way for way in ways if not alone(way)] + [way for way in earlier if alone(way)]


def _as_brought(sites, before, ways, views, words) -> None:
    """Keep the views that several pairs of pictures had brought to a site `before` a group was parted from it and
    that show nowhere now. Each goes where most of the views are that `ways`, the bridges then and now, pair it with, and is not lined up there: what is
    left of its pairs may not bear out its place."""
    there, shown = [site for site in sites if _listed(site, views, words)], {_stay(views[view]) for view in _shown_in(sites, views, words)}
    held = {site["anchor"]: _showing(site, views, _framed(site, views, {})[0]) for site in there}
    for old in before:
        for view, by in old.get("brought", {}).items():
            if by["site"] or _stay(views[view]) in shown:
                continue
            beside = {other for way in ways if view in (way["first"], way["second"]) for link in way["links"] for other in link[:2]} - {view}
            home = max((site for site in there if site["anchor"] in old["reached"] and view not in _refused(site, words)), key=lambda site: (len(beside & held[site["anchor"]]), site["anchor"] == old["anchor"]), default=None)
            if home is None:
                continue
            way = old["reached"][view]
            _listed_only(home, view, way if home["anchor"] == old["anchor"] else {**way, **chain(way, back(old["reached"][home["anchor"]])), "holds": None}, views)
            home["brought"] = {**home.get("brought", {}), view: by}
            shown.add(_stay(views[view]))


def _as_numbered(sites, before, views, words) -> dict:
    """Keep each site the number it had `before` a second look at some fits, or before some of its
    views were parted from it. Returns the sites that are no more:
    {anchor: the views that made each}."""
    numbers, now = {site["anchor"]: site["number"] for site in before}, {site["anchor"] for site in sites}
    more = itertools.count(max(numbers.values(), default=0) + 1)
    for site in sites:
        site["number"] = numbers.get(site["anchor"]) or next(more)
    return {old["anchor"]: old["core"] for old in before if old["anchor"] not in now and _listed(old, views, words)}


def _answer_for(sites, gone) -> None:
    """Let the site that holds what one that is no more showed answer to that one's name."""
    for anchor, core in gone.items():
        held = [(anchor in views, len(core & views), -n) for n, site in enumerate(sites) for views in [{row["view"] for row in site["views"]}]]
        if held and max(held)[1]:
            sites[-max(held)[2]]["also"] = [*sites[-max(held)[2]]["also"], site_id(anchor)]


def _listed(site, views, words) -> bool:
    """Whether a site that the fits give is one to show: more than one photo or clip shows its window."""
    refused = _refused(site, words)
    if len({views[view]["source"] for view in site["core"] & site["reached"].keys() - refused}) > 1:
        return True  # these always show it, so the rest need not be looked at
    return len({views[view]["source"] for view in _showing(site, views, _framed(site, views, {})[0]) - refused}) > 1


def _said_same(words, fits) -> list:
    """The pairs of views a person said show one place, by a word or by lining one up with the other."""
    return [pair for pair, word in words.items() if word == "same"] + [pair for pair in fits if words.get(pair) is None]


def _found(views, graph, words, fits, sharp, windows=None, bridges=(), first=None, corrected=None) -> list:
    """The sites the fits and a person's words give: [{"anchor", "reached": {view: its fit onto the anchor}, "core": the
    views that show little else, "person": those a person put there, "square": its window, "groups": the sites, as they
    were, that a person's word joined to this one, "brought": {view: what lays it here}, where many pairs of views do
    (photo_joins.py), "likely": {the anchor of another site: what shows the two to be one place}}]. `first` is what
    `_gathered` gives, when it is known. `corrected` are a person's fits of views so brought, onto the anchor of the site
    they came to: each moves its own view and no other."""
    sites, begin = first or _gathered(views, graph, words, fits, sharp)
    _bring(sites, bridges, views, graph, words, windows or {}, begin)
    for (view, anchor), fit in (corrected or {}).items():
        site = next((s for s in sites if s["anchor"] == anchor), None)
        if site is None:
            continue
        site["reached"] = {**site["reached"], view: {**{k: fit[k] for k in ("a", "b", "mirror", "turn", "scale")}, "sure": 1.0, "hops": 1, "points": 0,
                                                     "by_chance": 0.0, "basis": "person", "holds": None}}
        site["core"] = site["core"] | {view}
        site["unlined"] = site.get("unlined", set()) - {view}
    same = _said_same(words, fits)

    # A person's word that two views show one place joins their sites, or makes one.
    def home(view):
        return next((s for s in sites if view == s["anchor"]), None) or next((s for s in sites if view in s["core"]), None)

    alone = {}

    def as_it_was(site):
        return alone.setdefault(site["anchor"], {**site, "core": set(site["core"]), "person": {}, "also": [], "groups": []})

    for view, other in sorted(same, key=lambda pair: (views[pair[1]]["order"], views[pair[0]]["order"])):
        here, there = home(other), home(view)
        if here is None and there is None:
            here = begin(other)
        elif here is None:
            here, there, view = there, None, other
        if there is not None and there is not here:
            first, second = sorted((here, there), key=lambda s: views[s["anchor"]]["order"])
            for member in second["core"] - first["core"]:
                first["person"][member] = first["reached"].get(member)
            first["person"].update({k: first["reached"].get(k) for k in second["person"]})
            as_it_was(first)
            first["groups"] += [as_it_was(second), *second["groups"]]
            first["core"] |= second["core"]
            first["also"] += [site_id(second["anchor"]), *second["also"]]
            first["likely"] = {**second.get("likely", {}), **first.get("likely", {})}
            sites.remove(second)
            here = first
        if view not in here["core"] or views[view]["kind"] == "still":
            if view in here["reached"]:
                as_it_was(here)["core"].add(view)
            here["person"][view] = here["reached"].get(view)
            here["core"].add(view)
    sites.sort(key=lambda s: views[s["anchor"]]["order"])
    return sites


def _bring(sites, bridges, views, graph, words, windows, begin) -> None:
    """Bring to each site the views in none that a bridge leads to it (photo_joins.py), and lay a site that a person said
    to be another on that one by the bridge between the two. Where nobody said so, both keep what the bridge shows, for a
    person to answer (`likely`)."""
    if not bridges:
        return
    base, ends, apart = {site["anchor"]: site for site in sites if _listed(site, views, words)}, {}, {frozenset(pair) for pair, word in words.items() if word == "apart"}
    for bridge in bridges:
        first, second = bridge["first"], bridge["second"]
        if first in base and second in base and views[first]["order"] < views[second]["order"] or first in base and second not in base:
            first, second = second, first
        if first in views and second in base and _group(views[first]) == _group(views[second]):
            ends[first, second] = bridge

    def seen(bridge, first, without=()):
        """(the way from `first`, one end of a bridge, onto the other; what it amounts to), or None where that is too little."""
        much = photo_joins.summed(bridge, views, without)
        if not much or not photo_joins.joins(much):
            return None
        way = photo_fits._shaped(complex(*much["a"]), complex(*much["b"]), False)
        said = {"sure": much["sure"], "hops": 2, "points": much["points"], "by_chance": 10.0 ** much["log_chance"], "basis": "marks", "holds": None}
        return {**(way if first == much["first"] else photo_fits.back(way)), **said}, much

    def told(one, two):
        return any(frozenset((v, w)) in apart for v in one for w in two) if apart else False

    between = {}
    for (first, second), bridge in ends.items():
        if first in base:
            for one, other in ((first, second), (second, first)):
                if got := seen(bridge, one):
                    between.setdefault(one, {})[other] = got
    # Where the bridges by way of a third site lead elsewhere, at least one of them is wrong.
    leads = {anchor: {} for anchor in base}
    for one, others in between.items():
        for other, (way, much) in others.items():
            agree, against = much["sure"], 0.0
            for third, (onto, by) in others.items():
                if third != other and other in between[third]:
                    if photo_joins.gap(chain(onto, between[third][other][0]), way, base[other]["square"]) <= photo_joins.TOGETHER:
                        agree += by["sure"]
                    else:
                        against += by["sure"]
            if against <= OUTVOTED * agree:
                leads[one][other] = way, much
    for anchor, site in base.items():
        site["leads"] = {other: (*lead, ends[(anchor, other) if (anchor, other) in ends else (other, anchor)]) for other, lead in leads[anchor].items()}
    for (first, head), bridge in ends.items():
        if first in base and head in leads[first] and not told(base[first]["core"] | {first}, base[head]["core"] | {head}):
            way, much = leads[first][head]
            if _one_of_two(base[head], base[first], way, bridge, much, views, {}, sites):
                for one, other in ((first, head), (head, first)):
                    base[one].setdefault("likely", {})[other] = {"sure": much["sure"], "pairs": much["pairs"], "days": much["days"]}

    left, homes = [], _homes(sites, words)
    for one in list(sites):
        head = one["anchor"]
        if head not in base or not any(one is site for site in sites):
            continue
        some = [(first, leads[first][head][1]) for first in base if (first, head) in ends and head in leads[first] and homes[first] == homes[head]]
        for first, _ in sorted(some, key=lambda row: (-row[1]["sure"], -row[1]["pairs"], row[0])):
            two, bridge = base[first], ends[first, head]
            if not any(two is site for site in sites):
                continue
            # A view told apart from the anchor leaves by itself; any other word between the two parts them.
            out = {view for view in two["reached"] if frozenset((view, head)) in apart}
            whole = two["core"] | {first}
            if first in out or len(out & whole) > len(whole) / 2 or told(whole, one["core"] - {head}):
                continue
            if any(photo_lay.by_person(fit) for fit in two["reached"].values()) or (got := seen(bridge, first, out)) is None:
                continue
            if out:
                reached = _reach(graph, first, out)
                two = {**two, "reached": {view: fit for view, fit in reached.items() if view in two["reached"]}, "core": two["core"] & reached.keys()}
            way, much = got
            if (joined := _one_of_two(one, two, way, bridge, much, views, windows, sites)) is None:
                continue
            one.update(joined)
            one["person"].update({view: one["reached"].get(view) for view, by in one["brought"].items() if by["site"] == site_id(first)})
            one["likely"] = {**two.get("likely", {}), **one.get("likely", {})}
            sites[:] = [site for site in sites if site["anchor"] != first]
            left += sorted(base[first]["core"] - two["core"], key=lambda view: views[view]["order"])

    here = {site["anchor"]: site for site in sites if site["anchor"] in base}
    alone = [(first, second, bridge, got) for (first, second), bridge in ends.items() if first not in base and second in here and (got := seen(bridge, first))]
    for view, anchor, bridge, (way, much) in sorted(alone, key=lambda row: (-row[3][1]["sure"], -row[3][1]["pairs"], row[0], row[1])):
        one = here[anchor]
        square = _framed(one, views, {})[0]
        if (view in one["reached"] or told({view}, one["core"] | {anchor}) or not _middle(way, views[view]["aspect"], square)
                or _covers(way, views[view]["aspect"], square) < SHOWN or not _held_in(way, view, much, square)
                or not any(_shows(link, way if view == much["second"] else None, square) for link in photo_joins.agreeing(bridge, much) if link[0] in views and link[1] in views)):
            continue
        one["stills"] = _stills(one, views, square)
        one["reached"] = {**one["reached"], view: way}
        one["brought"] = {**one.get("brought", {}), view: _by(much, None)}
        one["framed"] = square
        # A site of its own that shows nothing else is this one's now.
        sites[:] = [site for site in sites if site["anchor"] != view]
        if view in _core({view: way}, anchor, views) and not any(view in other["core"] for other in sites if other["anchor"] in here):
            one["core"] = one["core"] | {view}

    # What a person took out of a place shows another one, alone or with what else left it.
    for view in left:
        if not any(view in site["core"] for site in sites):
            site = begin(view)
            site["core"] |= {other for other in _core(site["reached"], view, views) if other in left and not any(other in s["core"] for s in sites if s is not site)}
            if len({views[other]["source"] for other in site["core"]}) < 2:
                sites.remove(site)


def _homes(sites, words) -> dict:
    """The sites a person's word makes one, each by the first of them: {anchor: anchor}."""
    out = {site["anchor"]: site["anchor"] for site in sites}

    def home(view):
        return view if view in out else next((site["anchor"] for site in sites if view in site["core"]), None)

    for pair, word in words.items():
        one, other = map(home, pair)
        if word == "same" and one and other and out[one] != out[other]:
            now, was = sorted((out[one], out[other]))
            out = {anchor: now if at == was else at for anchor, at in out.items()}
    return out


def _held_in(way, first, much, square, beside=photo_joins.BESIDE) -> bool:
    """Whether a bridge holds at the middle of a window, by the way of its end `first` onto the window's anchor."""
    middle = square[0] + square[2] / 2, square[1] + square[2] / 2
    return photo_joins.holds_at(much, carry(back(way), middle) if first == much["second"] else middle, beside)


def _middle(fit, aspect, square) -> bool:
    """Whether a view shows the middle of a window."""
    x, y = carry(back(fit), (square[0] + square[2] / 2, square[1] + square[2] / 2))
    return 0 <= x <= aspect and 0 <= y <= 1


def _by(much, site) -> dict:
    """What a join rests on, as the listing says it."""
    return {"site": site, "sure": much["sure"], "pairs": much["pairs"], "days": much["days"]}


def _one_of_two(one, two, way, bridge, much, views, windows, sites):
    """What changes in a site when it takes in another that lies on it this way, or None where a view would lose by it.
    What a person set to be shown is not asked about here, so that setting it parts nothing."""
    if all(any(windows.get(view, {}).get(CLOSE) for view in site["core"]) for site in (one, two)):
        return None  # a person set a part to be shown for each
    squares = [_framed(site, views, {})[0] for site in (one, two)]
    # Of the stills of one track, only the one that stands for it is listed.
    stills = [_stills(site, views, square) for site, square in zip((one, two), squares)]
    before = [{view: _covers(site["reached"][view], views[view]["aspect"], square) for view in _showing(site, views, square) if views[view]["kind"] != "still" or view in some}
              for site, square, some in zip((one, two), squares, stills)]
    reached, core, name = dict(one["reached"]), one["core"] | two["core"], site_id(two["anchor"])
    ours, carried = _showing(one, views, squares[0]), set()
    for view, fit in two["reached"].items():
        far = _onward({**fit, "holds": None} if view in two["core"] else fit, way) if fit["basis"] != "anchor" else way
        if far is not None and (view not in reached or (view in two["core"] and view not in one["core"]) or (view in before[1] and view not in ours)):
            reached[view] = far
            carried.add(view)
    come = [view for view in before[1] if view not in before[0]]
    held = {view for site, square, some in zip((one, two), squares, before) for view in some if _middle(site["reached"][view], views[view]["aspect"], square)}
    # A wide view that nothing bears out here stays with the other sites it is lined up in.
    elsewhere = {view for view in come if view not in core and any(
        view in site["reached"] and view in _showing(site, views, site["square"]) for site in sites if site["anchor"] not in (one["anchor"], two["anchor"]))}
    close = [view for view in come if view in core and view in carried]
    out = {"core": core, "also": [*one["also"], name, *two["also"]], "stills": stills[0] | stills[1],
           "brought": {**{view: _by(much, name) for view in come}, **one.get("brought", {})}}
    # Each window that this one stands for, as it lies on the anchor.
    spans = [*one.get("spans", [squares[0]]), photo_joins.laid(way, squares[1])]
    aspect, best = views[one["anchor"]]["aspect"], None
    tried = [squares[0], _window(reached, [view for view in core if view in reached], one["anchor"], views), spans[-1], photo_joins.shared(squares[0], spans[-1])]
    if much["holds"]:
        left, top, right, bottom = much["holds"]
        x, y = carry(way if two["anchor"] == much["second"] else photo_joins.ONE, ((left + right) / 2, (top + bottom) / 2))
        tried += [[x - side / 2, y - side / 2, side] for side in (squares[0][2], spans[-1][2], tried[3][2])]
    for left, top, side in tried:
        side = min(side, aspect, 1.0)
        square = [_kept(left, side, aspect), _kept(top, side, 1.0), side]
        if not _held_in(way, two["anchor"], much, square, photo_joins.WITHIN) or not all(_stands_for(square, span) for span in spans):
            continue
        ways, unlined = _borne(one, two, [view for view in come if view in carried], way, bridge, two["anchor"] == much["second"], square, views)
        if len(unlined.intersection(close)) > (1 - BORNE_OUT) * len(close):
            continue
        gone = unlined & elsewhere
        lies = {view: fit for view, fit in {**reached, **ways}.items() if view not in gone}
        joined = {**one, **out, "reached": lies}
        shown = _showing(joined, views, square)
        kept = less = 0
        for view in (before[0].keys() | before[1].keys()) - unlined:
            was = max(b.get(view, 0.0) for b in before)
            now = _covers(lies[view], views[view]["aspect"], square)
            if view not in shown or now < HALF * was or (view in held and not _middle(lies[view], views[view]["aspect"], square)):
                break
            kept, less = kept + 1, less + (now < was - 0.1)
        else:
            if less <= max(1, (1 - STAY) * kept) and (best is None or (len(unlined), less) < best[0]):
                best = (len(unlined), less), {**out, "reached": lies, "framed": square, "square": square, "spans": spans, "unlined": one.get("unlined", set()) | (unlined - gone),
                                              "brought": {view: by for view, by in out["brought"].items() if view not in gone}}
    return best and best[1]


def _stands_for(square, span) -> bool:
    """Whether a window can stand for another: it holds the other's middle, and most of the smaller of the two is in both."""
    x, y = span[0] + span[2] / 2, span[1] + span[2] / 2
    return (square[0] <= x <= square[0] + square[2] and square[1] <= y <= square[1] + square[2]
            and photo_joins.common(square, span) >= HALF * min(square[2], span[2]) ** 2)


def _shows(link, way, square) -> bool:
    """Whether a link of a bridge rests on marks around the middle of a window, in pictures that agree. `way` leads onto
    the window from the anchor that its marks lie on, where that is another."""
    x, y, side = square[0] + square[2] / 2, square[1] + square[2] / 2, square[2]
    if way is not None:
        (x, y), side = carry(back(way), (x, y)), side / way["scale"]
    return (link[6] or 0.0) >= photo_joins.ALIKE and photo_joins.rests_at(link, (x, y), photo_joins.AMID * side)


def _borne(one, two, come, way, bridge, turned, square, views) -> tuple:
    """(the fits of the views that come with a site onto the anchor of the other, the views that nothing bears out).
    Each was fitted near the window to views already there. It is lined up where such a fit, of pictures that agree, on
    marks around the middle of the window, leads where the join does, or where two of them agree on another way; and
    where a fit with one that is lined up so puts it with that one. `turned` is whether the bridge leads from `one` to
    `two`."""
    own, found, beside = one["reached"].keys() - one.get("brought", {}).keys(), {}, {}

    def onto(link):
        return back(photo_joins.way_of(link)) if turned else photo_joins.way_of(link)

    def near(one_way, other):
        return photo_joins.gap(one_way, other, square) <= photo_joins.NEARER

    for link in (*bridge["links"], *bridge["bears"]):
        view, other = (link[1], link[0]) if turned else link[:2]
        if view in two["reached"] and other in own and other in views and _shows(link, way if turned else None, square):
            found.setdefault(view, {})[other] = onto(link)
    for link in bridge["beside"]:
        if link[0] in two["reached"] and link[1] in two["reached"] and link[1] in views and _shows(link, way, square):
            beside.setdefault(link[0], []).append((link[1], photo_joins.way_of(link)))
    ways = {}
    for view in come:
        some = found.get(view, {})
        agree = {n: {views[other]["source"] for other, that in some.items() if near(that, this)} for n, this in {None: way, **some}.items()}
        best = max(agree, key=lambda n: (len(agree[n]), n is None, n or ""))
        if agree[None] and 2 * len(agree[None]) >= len(agree[best]):
            ways[view] = way
        elif len(agree[best]) > 1:
            ways[view] = some[best]
    more = True
    while more:
        more = {view: way for view in come if view not in ways and any(other in ways and near(chain(step, ways[other]), way) for other, step in beside.get(view, ()))}
        ways.update(more)
    out = {}
    for view, this in ways.items():
        fit = two["reached"][view]
        lies = {**way, **this}
        lies = _onward({**fit, "holds": None}, lies) if fit["basis"] != "anchor" else lies
        if _middle(lies, views[view]["aspect"], square):
            out[view] = lies
    return out, set(come) - out.keys()


def _onward(fit, onto):
    """A view's fit onto one anchor, carried on to another: None where neither can be trusted."""
    held = onto["holds"]
    if fit["holds"] is not None:
        left, top, right, bottom = fit["holds"]
        corners = [carry(onto, p) for p in ((left, top), (right, top), (right, bottom), (left, bottom))]
        xs, ys = [p[0] for p in corners], [p[1] for p in corners]
        box = (min(xs), min(ys), max(xs), max(ys))
        held = box if held is None else (max(box[0], held[0]), max(box[1], held[1]), min(box[2], held[2]), min(box[3], held[3]))
        if held[0] >= held[2] or held[1] >= held[3]:
            return None
    least = min((f for f in (fit, onto) if f["basis"] != "anchor"), key=lambda f: f["sure"], default=onto)
    points = [f["points"] for f in (fit, onto) if f["basis"] != "anchor"]
    return {**chain(fit, onto), "sure": round(fit["sure"] * onto["sure"], 3), "hops": fit["hops"] + onto["hops"], "holds": held,
            "points": min(points, default=0), "by_chance": max(fit["by_chance"], onto["by_chance"]), "basis": least["basis"]}


def _way(reached, others, view):
    """How one anchor lies over another by way of a view that both of them reach, or None."""
    there = {**photo_fits.back(reached[view]), **{k: reached[view][k] for k in ("sure", "hops", "points", "by_chance", "basis")}, "holds": None}
    return _onward(there, others[view])


def _groups_laid(site, square, views, windows, words, laid) -> tuple:
    """(the rows of the sites a person joined to this one, as they lie on its anchor; whether any of them waits to be
    settled). Each is laid as one, by the surest view that fits lead to from both, or by what many pairs of views say of
    the way from one to the other (photo_joins.py), and then only those of its views are lined up that fits of their own
    bear out. Where neither does, its window is laid on this site's window, middle on middle and as large, with no turn:
    that says where to look, not that the pictures agree."""
    def lined(one):
        return {view: fit for view, fit in one["reached"].items() if view not in one.get("unlined", ())}

    rows, waiting, todo = [], False, [{**group, "reached": lined(group)} for group in site["groups"]]
    # The views lined up in each site that is laid already, and how its anchor lies on this one's.
    placed, by = [(lined(site), None)], {}
    held = {group["anchor"]: _members(group, views, windows, words, laid) for group in site["groups"]}

    def borne(group, reached, onto, other):
        """The views of a site that lie on the anchor of another where what leads from the one to the other puts them."""
        way, much, bridge = group["leads"][other]
        there = photo_joins.laid(back(reached[other]), square if onto is None else photo_joins.laid(back(onto), square))
        fits = {row["view"]: {**row["fit"], "holds": None} for row in held[group["anchor"]][0] if row["fit"]}
        lines, _ = _borne({"reached": reached}, {"reached": fits}, list(fits), way, bridge, group["anchor"] == much["second"], there, views)
        if lines:  # a person's own fit within the site is as sure as the site's place
            lines.update({view: _onward(fit, way) for view, fit in fits.items() if photo_lay.by_person(fit)})
        return {view: _onward({**fit, "holds": None}, {**reached[other], "holds": None}) for view, fit in lines.items()}

    def led(group):
        for reached, onto in sorted(placed, key=lambda p: p[1] is not None and p[1]["basis"] == WINDOW):
            shared = sorted((v for v in group["reached"] if v in reached), key=lambda v: (-group["reached"][v]["sure"] * reached[v]["sure"], v))
            way, lines = next((way for view in shared if (way := _way(group["reached"], reached, view))), None), None
            for other, (step, much, _) in group.get("leads", {}).items() if way is None else ():
                if other in reached and (onto is not None and onto["basis"] == WINDOW or (lines := borne(group, reached, onto, other))):
                    way = _onward(step, {**reached[other], "holds": None})
                    by[group["anchor"]] = _by(much, site_id(group["anchor"]))
                    break
            if way:
                if onto is None:
                    return way, lines
                return (_as_window(chain(way, onto), way), None) if onto["basis"] == WINDOW else (
                    _onward(way, {**onto, "holds": None}), lines and {view: _onward(fit, {**onto, "holds": None}) for view, fit in lines.items()})
        return None, None

    while todo:
        ways = [(group, *led(group)) for group in todo]
        group, onto, lines = next((row for row in ways if row[1] and row[1]["basis"] != WINDOW), None) or next((row for row in ways if row[1]), ways[0])
        todo.remove(group)
        own, theirs, _, _, waits = held[group["anchor"]]
        waiting = waiting or waits
        if onto is None:
            scale = square[2] / theirs[2]
            middle, other = (complex(s[0] + s[2] / 2, s[1] + s[2] / 2) for s in (square, theirs))
            onto = _as_window(photo_fits._shaped(complex(scale), middle - scale * other, False))
        placed.append((group["reached"], onto) if lines is None else (lines, None))
        for row in own:
            fit = row["fit"]
            row["joined"] = "person"
            if fit is None:
                rows.append(row)
                continue
            if lines is not None and row["view"] not in lines:
                row.update(fit=None, covers=0.0, sure=0.0, brought=by[group["anchor"]])
                rows.append(row)
                continue
            if onto["basis"] == WINDOW:
                laid_so = _as_window(chain(fit, onto), fit)
            else:
                laid_so = lines[row["view"]] if lines is not None else _onward({**fit, "holds": None}, {**onto, "holds": None})
            row["fit"] = {key: value for key, value in laid_so.items() if key != "holds"}
            row["fit"]["aspects"] = [views[row["view"]]["aspect"], views[site["anchor"]]["aspect"]]
            if lines is not None:
                row.update(covers=round(_covers(laid_so, views[row["view"]]["aspect"], square), 3), brought=by[group["anchor"]])
            rows.append(row)
    return rows, waiting


def _as_window(shape, fit=None) -> dict:
    """A fit that claims nothing: its view lies where its own site's window was laid on another's."""
    return {**shape, "sure": 0.0, "hops": (fit or {}).get("hops", 0) + 1, "points": 0, "by_chance": 1.0, "basis": WINDOW, "holds": None}


def _bridged(sites, reached, square, several, views) -> tuple:
    """(a site of the same patch that is too many fits away to be reached from this anchor, how the anchor lies on it).
    The views that both of them reach lead from one to the other, and most of them have to agree on the way."""
    for site in sites:
        shared = sorted((v for v in reached if v in site["reached"]), key=lambda v: -reached[v]["sure"] * site["reached"][v]["sure"])[:9]
        if len(shared) < 3:
            continue
        ways = [way for view in shared if (way := _way(reached, site["reached"], view))]
        if not ways or not _one_patch(ways[0], site, square, several):
            continue
        if sum(_corner_gap(ways[0], way, 1.0) <= AGREES * (1 + max(0.0, way["scale"] - 1)) for way in ways) >= max(3, 0.6 * len(shared)):
            return site, ways[0]
    return None, None


def _one_patch(fit, site, square, several) -> bool:
    """Whether a view's window, by how the view lies on a site's anchor, is the window of that site. A view with no
    other at its size has a place of its own only when it looks much closer."""
    if fit is None:
        return False
    left, top, side = square
    x, y = carry(fit, (left + side / 2, top + side / 2))
    side *= fit["scale"]
    ours, theirs = (x - side / 2, y - side / 2, x + side / 2, y + side / 2), site["square"]
    shared = _within(_corners(theirs), ours)
    common = _area(shared) if shared else 0.0
    if common >= ONE_PATCH * (side * side + theirs[2] ** 2 - common):
        return True
    return not several and common > 0.5 * min(side * side, theirs[2] ** 2) and side > CLOSER * theirs[2]


def _refused(site, words) -> set:
    """The views said not to show the place that a site's views show."""
    out = set()
    for (view, other), word in words.items():
        if word == "apart":
            out |= {view} if other in site["core"] else {other} if view in site["core"] else set()
    return out - {site["anchor"]}


def _framed(site, views, windows) -> tuple:
    """(a site's close square, what set it, the wide window a person gave)."""
    anchor, reached = site["anchor"], site["reached"]
    square, set_by, wide = site.get("framed") or _window(reached, [view for view in site["core"] if view in reached], anchor, views), "reading", None
    for view in sorted(site["core"], key=lambda v: (v != anchor, views[v]["order"])):
        given = windows.get(view, {})
        if set_by == "reading" and given.get(CLOSE) and view in reached:
            left, top, side = photo_fits.squared(given[CLOSE], views[view]["aspect"])
            x, y = carry(reached[view], (left + side / 2, top + side / 2))
            side *= reached[view]["scale"]
            square, set_by = [x - side / 2, y - side / 2, side], "person"
        if wide is None and given.get(WIDE) and view == anchor:
            wide = given[WIDE]
    return square, set_by, wide


def _showing(site, views, square) -> set:
    """The views the fits reach that show a site's window."""
    out = set()
    for view, fit in site["reached"].items():
        if view in site["core"] or (fit["scale"] > 1 / LIKE_SIZED and square[2] / fit["scale"] * views[view]["height"] >= LEAST_PIXELS
                                    and _covers(fit, views[view]["aspect"], square) >= SHOWN and _trusted(fit, _corners(square)) >= TRUSTED):
            out.add(view)
    return out


def _stills(site, views, square) -> set:
    """The stills that stand for the tracks of clips in a site as it is."""
    if "stills" in site:
        return site["stills"]
    rows = []
    for view in _showing(site, views, square):
        if views[view]["kind"] == "still":
            fit = site["reached"][view]
            rows.append(_row(views[view], fit, "fit", _covers(fit, views[view]["aspect"], square), view in site["core"]))
            rows[-1].update(found=round(rows[-1]["covers"], 3), said=False)
    return {row["view"] for row in _one_a_track(rows, anchor=site["anchor"])}


def _members(site, views, windows, words, laid) -> tuple:
    """(the site's rows, its close square, the wide window a person gave, what set the close one, whether its views wait to
    be settled): every view that shows the window, with its fit."""
    anchor, reached = site["anchor"], site["reached"]
    square, set_by, wide = _framed(site, views, windows)
    aspect = views[anchor]["aspect"]
    refused = _refused(site, words)
    showing = _showing(site, views, square)
    rows, shows = [], {view: (view in site["core"], _covers(fit, views[view]["aspect"], square)) for view, fit in reached.items() if view in showing and view not in refused}
    unlined, brought = site.get("unlined", set()), site.get("brought", {})
    settled, filled, out, waiting = _settled(anchor, square, {view: reached[view] for view in shows if view not in unlined}, laid)
    for view, (core, covers) in shows.items():
        fit = settled.get(view)
        if fit is None or (view in out and not photo_lay.by_person(fit)) or (view in brought and fit["basis"] != "person" and not _middle(fit, views[view]["aspect"], square)):
            rows.append(_row(views[view], None, "fit", 0.0, core))
            rows[-1].update(found=0.0, brought=brought.get(view), stays=view in unlined or view in out)
            continue
        shown = {**{key: fit[key] for key in fit if key != "holds"}, "aspects": [views[view]["aspect"], aspect]}
        rows.append(_row(views[view], shown, "person" if view in site["person"] or fit["basis"] == "person" else "fit",
                         _covers(fit, views[view]["aspect"], square), core))
        rows[-1].update(found=round(covers, 3), shown=filled.get(view), brought=brought.get(view))
    held = set(reached) | refused
    joined, waits = _groups_laid(site, square, views, windows, words, laid) if site["groups"] else ([], False)
    for row in joined:
        if row["view"] not in held:
            held.add(row["view"])
            rows.append(row)
    for view in site["person"]:
        if view not in held:
            rows.append(_row(views[view], None, "person", 0.0, True))
    return rows, square, wide, set_by, waiting or waits


def _settled(anchor, square, fits, laid) -> tuple:
    """(the fits as they were settled near this window, or as they are where they were not; how much of it each view bears
    out, where that is known; the views that their own fits speak against; whether any is waiting for it).
    What was settled for the same views a moment ago serves until it is done again for these."""
    if len(fits) < 2:
        return fits, {}, (), False
    kept = laid.get(anchor, ())
    mark = photo_lay.mark_of(anchor, square, fits)
    held = next((row for name, row in kept if name == mark), None)
    exact = held is not None
    if not exact:
        held = next((row for _, row in kept if photo_lay.near(row["square"], square)), {"of": [], "fits": {}})
    out = {}
    for view, fit in fits.items():
        a_b = held["fits"].get(view)
        if a_b and not fit["mirror"] and (exact or photo_lay.same(a_b, fit, square)):
            fit = {**fit, **photo_fits._shaped(complex(*a_b[0]), complex(*a_b[1]), False)}
        out[view] = fit
    return out, held.get("shown", {}), held.get("out", ()), not exact and not fits.keys() <= set(held["of"])


def _row(view, fit, joined, covers, core) -> dict:
    return {"view": view["view"], "source": view["source"], "at_ms": view["at_ms"], "kind": view["kind"], "when": view["when"],
            "day": (view["when"] or "")[:10] or None, "fit": fit, "joined": joined, "covers": round(covers, 3), "sharp": view["sharp"],
            "best_of_day": False, "repeats": None, "core": core, "track": view["track"], "steady": view.get("steady"), "fine": view.get("fine"), "shown": None, "brought": None, "sure": fit["sure"] if fit else 0.0, "height": view["height"]}


def _one_a_track(rows, kept=(), anchor=None) -> list:
    """One still for each track of a clip: the one a person chose, or the one that shows the site best. The site's
    `anchor` is always there. Those in `kept` were taken to show a site best before another, or a photo, was joined to
    it: they stay, unless a person chose for their track. A track with no still lined up is there by one of those that
    are said to stay all the same."""
    tracks, out, stays = {}, [], {row["view"] for row in rows if row.pop("stays", False)}
    for row in rows:
        if row["kind"] == "still" and row["track"] is not None:
            tracks.setdefault((row["source"], row["track"]), []).append(row)
        else:
            out.append(row)
    for some in tracks.values():
        said = any(r["said"] for r in some)
        chosen = [r for r in some if r["said"] or r["view"] == anchor or (not said and r["view"] in kept)]
        if chosen:
            out += chosen
            continue
        asked = [{"at_ms": r["at_ms"], "sharp": r["sharp"] or 0.0, "steady": r["steady"] or 0.0, "sure": r["sure"],
                  "covers": r["found"]} for r in some if r["fit"]]
        if not asked:
            out += sorted((r for r in some if r["view"] in stays), key=lambda r: (-(r["sharp"] or 0.0), r["at_ms"]))[:1]
            continue
        try:
            best = clip_stills.choose(asked)
        except CollatorError:
            best = max(asked, key=lambda r: (r["sure"] * r["covers"] * (0.5 + r["sharp"]), -r["at_ms"]))
        if best is not None:
            out.append(next(r for r in some if r["at_ms"] == best["at_ms"]))
    return out


def _unlined(sites, views, near) -> None:
    """A view with no fit that was taken seconds from a member, and looks like it, shows the same place."""
    held = {row["view"] for site in sites for row in site["views"]}
    lines = {}
    for view, row in views.items():
        wall = photo_pairs._wall(row["when"])
        if wall is not None and row["kind"] == "photo":
            lines.setdefault((row["map"], row["subject"]), []).append((wall, view))
    joined = {}
    for rows in lines.values():
        rows.sort()
        for n, (wall, view) in enumerate(rows):
            if view in held:
                continue
            for step in (-1, 1):
                if 0 <= n + step < len(rows) and abs((rows[n + step][0] - wall).total_seconds()) <= TOGETHER and rows[n + step][1] in held:
                    other = rows[n + step][1]
                    distance = near.get(view, {}).get(other)
                    if distance is not None and distance <= ALIKE:
                        joined.setdefault(view, []).append((distance, other))
    for view, some in joined.items():
        _, other = min(some)
        # Where the neighbor is in several sites, the one it shows closest is the one the two were taken of.
        home = [s for s in sites if any(row["view"] == other and row["core"] for row in s["views"])]
        if home and view not in home[0]["refused"]:
            home[0]["views"].append(_row(views[view], None, "sitting", 0.0, True))


def _paired(sites, views, state) -> None:
    """A microscope image with no fit that a person placed with a photo stands beside those of its photo's sitting."""
    held = {row["view"] for site in sites for row in site["views"]}
    for view, row in views.items():
        if row["kind"] != "close" or view in held:
            continue
        photos = set(photo_pairs._yes(state, row["source"]))
        site = next((s for s in sites if s["kind"] == "close" and photos & {p for r in s["views"] for p in photo_pairs._yes(state, r["source"])}), None)
        if site and view not in site["refused"]:
            site["views"].append(_row(row, None, "pair", 0.0, True))


def _together(sites, state, likely) -> None:
    """Which photo sites each microscope site was taken at: by a person's word on its images, else by the time."""
    of_photo = {}
    for site in sites:
        site["goes_with"] = []
        if site["kind"] == "photo":
            for row in site["views"]:
                if row["core"]:
                    of_photo.setdefault(row["source"], []).append(site)
    close = [s for s in sites if s["kind"] == "close"]
    if not close or not of_photo:
        return
    for site in close:
        said = {photo for row in site["views"] for photo in photo_pairs._yes(state, row["source"])}
        photos = said or {likely[row["source"]] for row in site["views"] if row["source"] in likely}
        for other in dict.fromkeys(id_ for photo in sorted(photos) for id_ in (s["id"] for s in of_photo.get(photo, ()))):
            site["goes_with"].append(other)
            next(s for s in sites if s["id"] == other)["goes_with"].append(site["id"])


def _offers(sites, views, found, near, parted=None) -> None:
    """Sites that may be one: some of their views nearly fit, or look much alike and are placed in one region. Two that
    hold a view in common are known to lie side by side or one within the other, so nothing is asked of those, unless
    one of them was `parted` from the other's anchor."""
    home, by_id = {}, {site["id"]: site for site in sites}
    for site in sites:
        for row in site["views"]:
            if row["core"]:
                home.setdefault(row["view"], []).append(site["id"])
    at = {row["pixels"]: view for view, row in views.items()}
    sure = {}

    def offer(one, two, much):
        for a in home.get(one, ()):
            for b in home.get(two, ()):
                if a != b and by_id[a]["kind"] == by_id[b]["kind"] and by_id[a]["subject"] == by_id[b]["subject"] and by_id[a]["map"] == by_id[b]["map"]:
                    key = tuple(sorted((a, b)))
                    sure[key] = max(sure.get(key, 0.0), much)

    for (a, b), row in found.items():
        if a in at and b in at and row["off_line"] >= 3 and row["log_chance"] < -4:
            offer(at[a], at[b], min(0.6, 0.2 + 0.05 * row["off_line"] + 0.4 * max(0.0, row["alike"])))
    for view, others in near.items():
        for other, distance in others.items():
            if distance <= 0.45:
                offer(view, other, 0.65 - distance)
    once = set()  # sites that were one until some of its views were found to be tied to its anchor by nothing
    for a, b in itertools.permutations(by_id, 2) if parted else ():
        if by_id[b]["anchor"] in (parted.get(by_id[a]["anchor"]) or ()):
            key = tuple(sorted((a, b)))
            once.add(key)
            sure[key] = max(sure.get(key, 0.0), OFFERED)
    held = {site["id"]: {row["view"] for row in site["views"]} for site in sites}
    for site in sites:
        site["offers"] = []
    refused = {frozenset((s["id"], t["id"])) for s in sites for t in sites if s["refused"] & {r["view"] for r in t["views"] if r["core"]}}
    for (a, b), much in sure.items():
        one, two = by_id[a], by_id[b]
        places = one["place"], two["place"]
        if much < OFFERED or frozenset((a, b)) in refused or (held[a] & held[b] and (a, b) not in once):
            continue
        if all(p["region"] for p in places) and places[0]["region"] != places[1]["region"]:
            if not one["related"](places[0]["region"], places[1]["region"]):
                continue
        one["offers"].append({"site": b, "sure": round(much, 3)})
        two["offers"].append({"site": a, "sure": round(much, 3)})
    strong = _strong({site["id"]: site for site in sites})
    for site in sites:
        first = {other: {"site": other, "sure": much["sure"], "shown_by": {"pairs": much["pairs"], "days": much["days"]}}
                 for other, much in strong[site["id"]].items() if frozenset((site["id"], other)) not in refused}
        site["offers"] = [*sorted(first.values(), key=lambda o: (-o["sure"], -o["shown_by"]["pairs"], o["site"])),
                          *sorted((o for o in site["offers"] if o["site"] not in first), key=lambda o: (-o["sure"], o["site"]))[:OFFERS]]


def _strong(sites) -> dict:
    """What shows each of these sites to be one place with another, by the names they have now: {id: {id of another: what
    shows it}}. Two that a person joined since are one, and show nothing of each other."""
    named, out = {name: at for at, site in sites.items() for name in (at, *site.get("also", ()))}, {}
    for at, site in sites.items():
        first = out[at] = {}
        for anchor, much in site.get("likely", {}).items():
            other = named.get(site_id(anchor), at)
            if other != at and (other not in first or much["sure"] > first[other]["sure"]):
                first[other] = much
    return out


def _sharpness(views, kept) -> dict:
    """How sharp each view is, from 0 to 1 among those of its kind, and as its marks were read. A clip's own measure of a
    still is among that clip's frames, so `fine` holds every view, photo or still, on one scale."""
    raw = {view: kept[row["pixels"]]["sharp"] for view, row in views.items() if kept.get(row["pixels"], {}).get("marks")}
    ranks = {}
    for group in {row["group"] for row in views.values()}:
        some = sorted(raw[v] for v in raw if views[v]["group"] == group)
        for v in raw:
            if views[v]["group"] == group:
                low, high = some[len(some) // 20], some[-1 - len(some) // 20]
                ranks[v] = round(max(0.0, min(1.0, (raw[v] - low) / (high - low))) if high > low else 1.0, 3)
    for view, row in views.items():
        row["fine"] = ranks.get(view)
        if row["sharp"] is None:
            row["sharp"] = row["fine"]
    return raw


def _nobody(views, read) -> None:
    """Mark the moments of a clip that show no person, in a clip that shows one most of the time: what they line up on
    is the room."""
    clips = {}
    for view, row in views.items():
        if row["kind"] == "still" and read.get(row["pixels"], {}).get("marks"):
            clips.setdefault(row["source"], []).append(view)
    for some in clips.values():
        without = [view for view in some if read[views[view]["pixels"]]["subject"] < 0]
        if len(without) < len(some) / 2:
            for view in without:
                views[view]["nobody"] = True


def _group(row) -> tuple:
    return row["map"], row["subject"], row["group"]


def _prints(ws, views) -> dict:
    """Where the look print of each view is, for those that have one: beside its source, or in this module's cache."""
    folder, out = ws.cache_dir / "sites" / "looks", {}
    try:
        have = set(os.listdir(folder))
    except OSError:
        have = set()
    for view, row in views.items():
        name = _print_name(row["pixels"])
        if name in have:
            out[view] = folder / name
        elif row["at_ms"] is None:
            beside = photo_looks.path(ws, row["source"], row["pixels"])
            if beside.is_file():
                out[view] = beside
    return out


def _print_name(key) -> str:
    return hashlib.sha256(f"{photo_looks.METHOD}:{key}".encode()).hexdigest()[:40] + ".f32"


def _near(ws, views, prints=None) -> dict:
    """The look-alikes of each view, from the prints on file: {view: {view: distance}}. Worked out once for one set."""
    prints = _prints(ws, views) if prints is None else prints
    alike = photo_looks.table(ws, prints, {view: _group(views[view]) for view in prints}, LOOKED,
                              sources={view: views[view]["source"] for view in prints})
    return {view: dict(rows) for view, rows in alike.items() if rows}


_REGIONS, _FOUND, _GRAPHS = {}, {}, {}
_WORKING = threading.RLock()  # the sites are worked out one at a time, and what is kept of them is changed only then


def _regions(ws, metas, state) -> tuple:
    """(where each capture was taken, as photo_regions reads it; the photo each microscope image goes with by the time).
    Both are kept a while: a person's word on sites changes neither, so only the log's other entries make them again."""
    key = (str(ws.root), assistant_mode(), ws.profile.view_key, frozenset((sid, *meta["fences"]) for sid, meta in metas.items()))
    try:
        size, settings = ws.records_log.stat().st_size, (ws.root / "workspace.json").stat().st_mtime_ns
    except OSError:
        size, settings = None, None
    try:
        seen = (ws.cache_dir / "sites" / "seen").stat().st_mtime_ns  # a reading of where a picture was taken places it
    except OSError:
        seen = None
    kept = _REGIONS.get(key)
    if kept and size is not None and (kept["settings"], kept["seen"]) == (settings, seen) and time.monotonic() - kept["at"] < KEPT_FOR and _only_sites(ws, kept["size"], size):
        kept["size"] = size
        return kept["cards"], kept["likely"]
    cards = photo_regions.index(ws, metas, state)["photos"]
    likely = {sid: group["photos"][0]["id"] for group in photo_pairs.suggest(ws, state=state, shown=set(state))["groups"] for sid in group["images"]}
    _REGIONS.pop(key, None)
    while len(_REGIONS) > 3:
        _REGIONS.pop(next(iter(_REGIONS)))
    _REGIONS[key] = {"size": size, "settings": settings, "seen": seen, "at": time.monotonic(), "cards": cards, "likely": likely}
    return cards, likely


def _only_sites(ws, before, now) -> bool:
    """Whether the log holds nothing new since it had this size but what a person said of sites."""
    if now == before:
        return True
    if now < before or now - before > 200000:
        return False
    with open(ws.records_log, "rb") as f:
        f.seek(before)
        lines = f.read(now - before).splitlines()
    try:
        return all(entry["op"] == "media" and entry["action"] == SITE for entry in map(json.loads, lines))
    except (ValueError, KeyError, TypeError):
        return False


def _readings_kept(ws, store) -> tuple:
    """(the views read, what was found of each pair, where sites' views were settled, the ways between sites), kept while
    their file is unchanged. What was found of pairs that only a place named is kept with them."""
    mark, kept = store.state(), _FOUND.get(str(ws.root))
    if kept is None or kept[0] != mark:
        kept = _FOUND[str(ws.root)] = (mark, store.views(), store.found(), store.laid(), store.ways(), store.parted(), store.found_by_place())
    return kept[1:5]


def _parted_kept(ws, store, views) -> dict:
    """What was found of the views that nothing ties to their site's anchor, as `_readings_kept` has the rest."""
    _readings_kept(ws, store)
    return _laid_of(_FOUND[str(ws.root)][5], views)


def _laid_of(laid, views) -> dict:
    """What was settled of sites, for an assistant only where no view closed to it had a part in it."""
    if not assistant_mode():
        return laid
    return {anchor: [(mark, row) for mark, row in rows if views.keys() >= set(row["of"])] for anchor, rows in laid.items()}


def _joined(ws, views, store, found, words, fits, sharp, windows, bridges, on_days=(), verdicts=None) -> list:
    """`_found`, kept while neither the views, the fits on file, nor what a person said of them have changed. The ways
    between sites worked out for others than these serve until they are worked out again, which is then `due`."""
    key = str(ws.root)
    given = json.dumps(sorted((*pair, fit) for pair, fit in fits.items()))
    mark = hash((store.state(), given, tuple((view, row["pixels"], _group(row)) for view, row in views.items())))
    said = tuple(sorted((*pair, word) for pair, word in words.items())), json.dumps(sorted(windows.items())), tuple(sorted(on_days))
    kept = _GRAPHS.get(key)
    if kept is None or kept["mark"] != mark:
        kept = {"mark": mark, "graphs": {}, "said": None}

    def work_out(aside, corrected=None):
        others = {pair: fit for pair, fit in fits.items() if pair not in aside}
        if frozenset(others) not in kept["graphs"]:
            doubted = {}
            kept["graphs"][frozenset(others)] = _graph(views, found, others, doubted), doubted
        graph, doubted = _by_word(*kept["graphs"][frozenset(others)], words, fits, windows, on_days)
        whole = _whole(views, graph, words, others, sharp, verdicts or {})
        first, gone = whole["first"], {}
        if doubted:
            gone = _as_numbered(first[0], _gathered(views, _with(graph, doubted), words, others, sharp)[0], views, words)
        elif whole["parted"]:
            gone = _as_numbered(first[0], whole["base"], views, words)
        name = photo_joins.mark_of([site for site in first[0] if _listed(site, views, words)], views)
        ways = photo_joins.on_file(bridges, name, views, assistant_mode()) if name else []
        before = earlier = None
        if whole["parted"]:
            before = photo_joins.mark_of([site for site in whole["base"] if _listed(site, views, words)], views)
            if before in bridges:
                earlier = photo_joins.on_file(bridges, before, views, assistant_mode())
                ways = _as_led(whole["base"], first[0], earlier, ways)
        found_now = _found(views, graph, words, others, sharp, windows, ways, first, corrected)
        if earlier is not None:
            then, begin = _gathered(views, graph, words, others, sharp)
            _bring(then, earlier, views, graph, words, windows, begin)
            _as_brought(found_now, then, [*earlier, *ways], views, words)
        return {"graph": graph, "fits": others, "parted": whole["parted"], "unsettled": whole["unsettled"], "gone": gone, "name": name, "due": name if name not in bridges else None,
                "before": before if before not in bridges else None, "base": whole["base"],
                "unlooked": bool(photo_fits.unlooked(found, {row["pixels"] for row in views.values()})),
                "sites": found_now}

    if kept["said"] != said:
        out = None
        if fits and bridges:
            # A person's fit of a view that a join brought corrects that view: the sites it lies between stay as they are.
            came = {(view, site["anchor"]) for site in work_out(fits)["sites"] for view in site.get("brought", ())}
            corrected = {pair: fit for pair, fit in fits.items() if pair in came}
            out = work_out(corrected, corrected) if corrected else None
            if corrected and not corrected.keys() <= {(view, site["anchor"]) for site in out["sites"] for view in site.get("brought", ())}:
                out = None
        kept = {**kept, "said": said, **(out or work_out({}))}
    _GRAPHS[key] = kept
    return kept["sites"]


def index(ws, metas=None, state=None) -> dict:
    """Every site this reader is shown, and the views in none. `metas` can name fewer sources to show. `state` is all of
    media._state even then, since a person's word on a day may be kept with a picture that is not shown.

        {"sites": [{
            "id": "site-0f3a9c21d4e7",       # follows the site's anchor view, so it outlasts new photos
            "number": 7,                      # its place in the order sites were found: naming or joining sites leaves it
            "also": ["site-…"],               # the ids of sites a person joined to this one, and of any that is no more
                                              # and whose views it holds: all of them still open it
            "map": "body", "subject": "…",    # as photo_regions.index has them
            "kind": "photo" | "close",        # ordinary photos and stills, or microscope images
            "place": {"region": "upper_lip" | None, "side": None, "basis": "said" | … | None, "name": "Upper lip"},
                                              # with "conflict": [names] when its views are placed in unrelated regions
            "name": "Upper lip" | "Site 7",   # the place's name, or a number when nothing places it
            "anchor": "src-…#image",
            "said_days": {"2026-11-14": "src-…#image" | "out"},   # a person's words on its time-lapse (photo_lapse.py)
            "window": {"close": [l, t, w, h], "wide": [l, t, w, h], "set_by": "reading" | "person"},
            "views": [{                       # oldest first; undated views last
                "view": "src-…#image" | "src-…#frame:12340", "source": "src-…", "at_ms": None | 12340,
                "kind": "photo" | "close" | "still",
                "when": "2026-11-14T08:12:40" | None, "day": "2026-11-14" | None,
                "fit": {…} | None,            # photo_fits' shape; None when the view is not lined up. Its basis is "marks",
                                              # "person", or "window": a person joined two sites that no fit leads
                                              # between, and the view lies where its own site's window was laid on this
                                              # one's, so its "sure" is 0
                "joined": "fit" | "sitting" | "pair" | "person",   # what puts the view in this site
                "brought": None | {"site": "site-…" | None, "sure": 0.0-1.0, "pairs": 6, "days": 4},
                                              # what lays the view here where no fit gathered it: so many pairs of views,
                                              # of so many days in all (photo_joins.py), that show this site's place in a
                                              # view that was in no site ("site" is then None), or how the site it was in,
                                              # which a person joined to this one, lies on it. Only views this reader is
                                              # shown are counted. One of such a site that nothing bears out has no fit
                "by_place": True,             # only on a view that is lined up here because its place had it compared
                "covers": 0.0-1.0,            # how much of the close window the view shows
                "sharp": 0.0-1.0 | None,
                "core": True,                 # shows the patch at a size near the anchor's, not among much else
                "repeats": None | "src-…#image",   # the same picture, taken in once more with no date of its own
                "best_of_day": True}],
            "days": 9, "first": "2026-11-14", "last": "2026-12-20",
            "counts": {"photo": 23, "close": 40, "still": 3, "lined_up": 58, "by_window": 0, "brought": 2, "by_place": 1},
            "by_place": True,                 # only on a site that began among views which nothing but their place had
                                              # compared
            "goes_with": ["site-…"],          # a microscope site and the photo site it was taken at
            "offers": [{                      # sites that may be this one; a person joins them
                "site": "site-…", "sure": 0.0-1.0,
                "shown_by": {"pairs": 15, "days": 4}}]}],   # where many pairs of views show the two to be one place: how
                                              # many, of how many days. Those come first, and the others have no such key
         "loose": ["src-…#image", …],        # views in no site
         "counts": {"views": 0, "in_sites": 0, "lined_up": 0, "sites": 0, "placed_sites": 0,
                    "by_place": 0, "sites_by_place": 0},   # views added to sites, and sites begun, by their place
         "readings": {"done": 0, "of": 0}}    # how far the readings behind this are (catch_up), sites still
                                              # to be settled among them; with "by_place", how many of those left
                                              # only wait to be compared with others of their place

    `metas` gives the sources to show; left out, it is all an assistant may see, or all."""
    with _WORKING:
        return _index(ws, metas, state)


def all_shown(ws) -> list:
    """The sites worked out from all that this reader is shown. The last ones serve while nothing they rest on has changed."""
    rests = _rests(ws)
    with _WORKING:
        kept = _SHOWN.get(str(ws.cache_dir))
        if kept and kept[0] == rests:
            return kept[1]
        return index(ws)["sites"]


_SHOWN = {}  # by the workspace's cache: what they rested on, and the sites


def _rests(ws) -> tuple:
    """What changes when the sites do: the log, the settings, and what is on file of the photos and clips."""
    out = list(_stamp(ws))
    for name in ("looks", "seen", "clips"):
        try:
            out.append((ws.cache_dir / "sites" / name).stat().st_mtime_ns)
        except OSError:
            out.append(None)
    return (*out, photo_fits.Kept(ws).state())


def _lapse_trials(sites, views, cards, on_days, charts, *pairs, ws=None):
    """Propose starting positions for the time-lapse solver. A trial cannot establish a site match or supply a site crop.
    A wide picture may already belong to a parent region while its own placement names the more specific place."""
    from . import photo_lapse

    held = {}
    for site in sites:
        for row in site["views"]:
            held.setdefault(row["view"], []).append(site["place"] or {})
    loose = {}
    for key, v in views.items():
        if v["kind"] != "photo" or not v["when"]:
            continue
        card = cards[v["source"]]
        if not _eligible(card) or len(card.get("places", ())) != 1:
            continue
        place = card["places"][0]
        if not place.get("region"):
            continue
        if key in held:
            parents = charts[v["map"]].above(place["region"])
            if any(p.get("region") not in parents or p.get("conflict") or p.get("side") not in (None, place.get("side")) for p in held[key]):
                continue
        loose.setdefault(v["pixels"], []).append((v, place))
    if not loose and ws is None:
        return
    near = {}
    for found in pairs if loose else ():
        for (a, b), f in found.items():
            if (a not in loose and b not in loose) or not f or f.get("mirror") or f.get("holds") is False:
                continue
            if f.get("alike", 0) < .4 or f.get("log_chance", 0) > -5 or not any(f.get("a", ())):
                continue
            if a in loose:
                near.setdefault(b, {})[a] = f
            if b in loose:
                near.setdefault(a, {})[b] = {**f, **back(f)}

    def place_of(row, place):
        return row["map"], row["subject"], place["region"], place.get("side")

    apart = {place_of(s, s["place"]) for s in sites if s["kind"] == "photo" and (s["place"] or {}).get("region") and s["refused"].intersection(held)}
    for site in sites:
        place = site["place"] or {}
        if site["kind"] != "photo" or not place.get("region") or place.get("conflict"):
            continue
        options = {}
        if loose and place_of(site, place) not in apart:
            for row in site["views"]:
                if not row["fit"] and row["view"] != site["anchor"]:
                    continue
                for pixels, fit in near.get(views[row["view"]]["pixels"], {}).items():
                    for v, there in loose[pixels]:
                        key = v["view"]
                        if key in site["refused"] or place_of(v, there) != place_of(site, place):
                            continue
                        if key not in options or fit["alike"] > options[key][0]:
                            onto = chain(fit, row["fit"]) if row["fit"] else fit
                            options[key] = (fit["alike"], v, onto)
        trials = []
        seen_trials = set()
        for _, v, fit in sorted(options.values(), key=lambda item: (-item[0], item[1]["view"]))[:MOST_TRIALS]:
            seen_trials.add(v["view"])
            trials.append({**{k: v[k] for k in ("view", "source", "when", "at_ms", "sharp", "kind")}, "day": v["when"][:10],
                           "fit": {**fit, "aspects": [v["aspect"], views[site["anchor"]]["aspect"]]}, "core": False, "by_place": True,
                           "best_of_day": False, "repeats": None, "covers": None})
        if ws is not None:
            plan = photo_lapse.locate_plan(ws, site, views, cards, charts, sites=sites)
            if plan is not None:
                for v, direct_basis, fit in plan["hits"]:
                    if v["view"] in seen_trials:
                        continue
                    seen_trials.add(v["view"])
                    trials.append({
                        **{k: v[k] for k in ("view", "source", "when", "at_ms", "sharp", "kind")},
                        "day": v["when"][:10], "fit": fit, "core": False, "by_place": True,
                        "located": True, "basis": direct_basis,
                        **({"trial_only": True} if direct_basis is None else {}),
                        "best_of_day": False, "repeats": None, "covers": None,
                    })
                if plan["uncached"]:
                    known_days = {row["day"] for row in (*site["views"], *trials)
                                  if row.get("day") and not row.get("repeats") and (row.get("fit") or row["view"] == site["anchor"])}
                    possible_days = known_days | {v["when"][:10] for v, _ in plan["uncached"] if v.get("when")}
                    if len(possible_days) >= photo_lapse.LEAST:
                        site["locate_uncached"] = len(plan["uncached"])
        if trials:
            site["lapse_trials"] = trials
            site["said_days"] = _days_said(on_days, [*site["views"], *trials])
            if out_frames := _frames_out(on_days, [*site["views"], *trials]):
                site["out_frames"] = out_frames


def _index(ws, metas, state) -> dict:
    stamp, rests = _stamp(ws), _rests(ws)
    every = media._state(ws) if state is None else state
    shown = photo_regions.visible(ws, every)[0] if metas is None or not metas.keys() >= every.keys() else metas
    metas = {sid: meta for sid, meta in (shown if metas is None else metas).items() if sid in every}
    state = {sid: every[sid] for sid in metas}
    cards, likely = _regions(ws, metas, state)
    views, on_days = _views(ws, state, metas, cards), _day_words(every)
    store = photo_fits.Kept(ws)
    read, found, laid, bridges = _readings_kept(ws, store)
    laid = _laid_of(laid, views)
    words, fits, windows = _spoken(state, views)
    sharp = _sharpness(views, read)
    _nobody(views, read)
    near = _near(ws, views)
    charts = {**region_maps.installed(ws), photo_regions.FREE: photo_regions._Free()}
    heard = _heard(ws, views, state, charts)
    sites, waiting, raw = [], 0, []

    def listed(site):
        """(a site as it is listed, whether it waits to be settled), or None where fewer than two photos or clips show it."""
        anchor = views[site["anchor"]]
        rows, square, wide, set_by, unsettled = _members(site, views, windows, words, laid)
        chosen = {held[0]["view"] for held in _said_days(on_days, rows).values() if held[0]["show"]}
        for row in rows:
            row["said"] = row["view"] in chosen or any(word == "same" and row["view"] == v and w in site["core"] for (v, w), word in words.items()) if row["kind"] == "still" else False
        rows = _one_a_track(rows, site.get("stills", ()), site["anchor"])
        if len({row["source"] for row in rows}) < 2 and not (site["person"] and len(rows) > 1):
            return None
        chart = charts[anchor["map"]]
        return {"id": site_id(site["anchor"]), "number": site["number"], "also": site["also"], "map": anchor["map"], "subject": anchor["subject"], "kind": anchor["group"],
                "anchor": site["anchor"], "views": rows, "refused": _refused(site, words), "likely": site.get("likely", {}), "square": square,
                "window": {CLOSE: _box(square, anchor["aspect"]), WIDE: wide or _box(_wide(square, anchor["aspect"]), anchor["aspect"]), "set_by": set_by},
                "related": lambda a, b, chart=chart: a in _up(chart, b) or b in _up(chart, a)}, unsettled

    for site in _joined(ws, views, store, found, words, fits, sharp, windows, bridges, _days_named(state, views), _parted_kept(ws, store, views)):
        if one := listed(site):
            sites.append(one[0])
            raw.append(site)
            waiting += one[1]
    _repeats(sites, _GRAPHS[str(ws.root)]["graph"])
    _unlined(sites, views, near)
    _paired(sites, views, state)
    _answer_for(sites, _GRAPHS[str(ws.root)]["gone"])
    for site in sites:
        site["said_days"] = _days_said(on_days, site["views"])
        if out_frames := _frames_out(on_days, site["views"]):
            site["out_frames"] = out_frames
        _finish(site, cards, charts[site["map"]], heard)
    _offers(sites, views, found, near, _GRAPHS[str(ws.root)]["parted"])
    under = [assistant_mode(), views, words, windows, sharp, on_days, near, cards, _as_read(charts), heard, raw, [_GRAPHS[str(ws.root)][name] for name in ("graph", "sites", "parted")]]
    sites, more, todo = _added_kept(ws, sites, under, lambda: _by_place(ws, store, sites, raw, views, words, windows, sharp, on_days, near, laid, listed,
                                                                        lambda site: _finish(site, cards, charts[site["map"]], heard)))
    sites += more
    _together(sites, state, likely)
    _lapse_trials(sites, views, cards, on_days, charts, found, _FOUND[str(ws.root)][6], ws=ws)
    for site in sites:
        if site["kind"] == "close":
            instruments = {}
            for row in site["views"]:
                row["modality"] = photo_pairs.word(state[row["source"]])
                instruments.setdefault(row["modality"], []).append(row)
            if len(instruments) > 1:
                # The anchor identifies the whole site, but choices belong to a single instrument.
                at = {row["view"] for row in site["views"] if row["core"]}
                site["instrument_days"] = {word: _days_said(on_days, rows, at) for word, rows in instruments.items()}
                site["instrument_frames"] = {word: _frames_out(on_days, rows, at, word) for word, rows in instruments.items()}
                out_frames = {v: d for f in site["instrument_frames"].values() for v, d in f.items()}
            else:
                only_mod = next(iter(instruments), None)
                out_frames = _frames_out(on_days, [*site["views"], *site.get("lapse_trials", ())], modality=only_mod)
            if out_frames:
                site["out_frames"] = out_frames
            else:
                site.pop("out_frames", None)
        del site["refused"], site["related"], site["likely"], site["square"]
    held = {row["view"] for site in sites for row in site["views"]}
    lined = {row["view"] for site in sites for row in site["views"] if row["fit"]}
    readings = _readings(ws, views, cards, metas, store)
    if readings["done"] == readings["of"]:  # which fits hold and which sites are one place is worked out after the last view is read
        waiting = max(waiting, any(_GRAPHS[str(ws.root)][key] for key in ("due", "unlooked", "unsettled"))) + todo
    readings["of"] += waiting
    out = {"sites": sites, "loose": [view for view in views if view not in held],
           "counts": {"views": len(views), "in_sites": len(held), "lined_up": len(lined), "sites": len(sites),
                      "placed_sites": sum(site["place"]["region"] is not None for site in sites),
                      "by_place": len({row["view"] for site in sites for row in site["views"] if "by_place" in row}), "sites_by_place": len(more)},
           "readings": readings}
    _RECENT[str(ws.root)] = [*_RECENT.get(str(ws.root), ())[-2:], (stamp, time.monotonic(), out)]
    if metas.keys() >= shown.keys() and _SHOWN.get(str(ws.cache_dir), (None,))[0] != rests:
        _SHOWN[str(ws.cache_dir)] = rests, sites
    return out


_BESIDE = "@"  # between a view that waits for others of its place and what it is compared by
BY_PLACE = "photo(s) and clip still(s) to compare with others of their region"
_ADDED = {}  # by workspace: the sites with what the places of views added, what of it is to be settled, and what all of it rests on


def _as_read(charts) -> dict:
    """What maps say, to compare them by. One with no regions of its own learns the names in use as it is read."""
    return {name: {key: {word: dict(seen) for word, seen in kept.items()} if isinstance(chart, photo_regions._Free) else kept for key, kept in vars(chart).items()} for name, chart in charts.items()}


def _copied(site, *without) -> dict:
    """A site that can be changed with nothing done to this one."""
    out = {key: {k: dict(v) if isinstance(v, dict) else v for k, v in value.items()} if isinstance(value, dict) else value
           for key, value in site.items() if key not in without}
    out["views"] = [{**row, "fit": row["fit"] and dict(row["fit"])} for row in site["views"]]
    return {**out, "also": list(site["also"]), "offers": [dict(offer) for offer in site.get("offers", ())]}


def _added_kept(ws, sites, rests, work_out) -> tuple:
    """(these sites with what the places of views add to them, the sites such views make, how many things are to be looked at or
    settled), as `work_out` has it. The last answer serves while nothing it rests on has changed: the sites without it,
    what is on file of the pairs, and the rest of what it is worked out from."""
    key, read = str(ws.root), _FOUND[str(ws.root)]
    rests = [*rests, [_copied(site, "related") for site in sites]]
    kept = _ADDED.get(key)
    if kept is None or kept["read"] is not read or kept["rests"] != rests:
        more, todo = work_out()
        kept = _ADDED[key] = {**_ADDED[key], "read": read, "rests": rests, "sites": [_copied(site) for site in sites], "more": [_copied(site) for site in more], "todo": todo}
    return [_copied(site) for site in kept["sites"]], [_copied(site) for site in kept["more"]], kept["todo"]


def _by_place(ws, store, sites, raw, views, words, windows, sharp, on_days, near, laid, listed, finish) -> tuple:
    """Add to the sites what only the places of views led to (photo_places.py): views to those there are, whose own views,
    window, and place stay as they are, and (the sites that such views make among themselves; how many things are to be
    looked at or settled for them)."""
    key = str(ws.root)
    found, graph = _FOUND[key][6], _GRAPHS[key]["graph"]
    placed = photo_places.fits_of(views, found, graph)
    unlooked = bool(photo_fits.unlooked(found, {row["pixels"] for row in views.values()}))
    if not placed:
        _ADDED[key] = {"graph": graph, "lay": [], "part": []}
        return [], int(unlooked)
    every = {view: {**some, **placed.get(view, {})} for view, some in graph.items()}
    verdicts, base = _laid_of(_FOUND[key][5], views), max((site["number"] for site in _GRAPHS[key]["sites"]), default=0)
    to_lay, to_part, own = [], {}, [[dict(row) for row in site["views"]] for site in sites]

    def gathered(free) -> list:
        """The sites that some views make among themselves."""
        some = {view: views[view] for view in views if view in free}
        among = {view: {other: fit for other, fit in every[view].items() if other in some} for view in some}
        those = {pair: word for pair, word in words.items() if some.keys() >= set(pair)}
        whole = _whole(some, among, those, {}, sharp, verdicts)
        to_part.update({row[:2]: row for row in whole["unsettled"]})
        return [site for site in whole["first"][0] if _listed(site, some, those) and any(other in placed.get(view, ()) for view in site["core"] for other in site["core"])]

    def settle(site):
        rows, square, *_ = _members(site, views, windows, words, {})
        mine = {row["view"]: site["reached"][row["view"]] for row in rows if row["fit"]}
        mark = photo_lay.mark_of(site["anchor"], square, mine)
        if len(mine) > 1 and not any(name == mark for name, _ in laid.get(site["anchor"], ())):
            to_lay.append({"key": site["anchor"], "anchor": site["anchor"], "mark": mark, "square": square, "fits": mine, "still": set()})

    held = {view for site, one in zip(sites, raw) for view in _showing(one, views, site["square"]) | {row["view"] for row in site["views"]}}
    # What a person said shows a site's place, and nothing lines up there, brings the site it makes with others along.
    bare = {}
    for site, one in zip(sites, raw):
        alone = sum(bool(row["fit"]) for row in site["views"]) < 2
        for row in site["views"]:
            if row["view"] in one["person"] and not row["fit"] or alone and row["view"] == site["anchor"]:
                bare.setdefault(row["view"], (site, one))
    if any(placed.get(view) for view in bare):
        homes = {}
        for group in gathered((views.keys() - held) | bare.keys()):
            if home := next((bare[view] for view in sorted(group["core"] | {group["anchor"]}, key=lambda v: views[v]["order"]) if view in bare), None):
                homes.setdefault(home[0]["id"], (*home, []))[2].append(group)
        for site, one, groups in homes.values():
            for group in groups:
                settle(group)
            rows, _ = _groups_laid({**one, "groups": groups}, site["square"], views, windows, words, laid)
            rows = [row for row in rows if row["view"] not in site["refused"]]
            _add_rows(site, rows, views, on_days)
            site["also"] = [*site["also"], *(name for group in groups if (name := site_id(group["anchor"])) not in (site["id"], *site["also"]))]
            held |= {row["view"] for row in rows}

    def join(site, one):
        lined = {row["view"]: {**row["fit"], "holds": one["reached"].get(row["view"], {}).get("holds")} for row in site["views"] if row["fit"] and row["fit"]["basis"] != WINDOW}
        without = site["refused"] | _GRAPHS[key]["parted"].get(site["anchor"], set()) | {row["view"] for row in site["views"] if not row["fit"] and row["joined"] == "fit"}
        known = {view: fit for view, fit in one["reached"].items() if view not in lined}
        added = photo_places.led(lined, known, graph, placed, views, site["square"], without)
        lies, todo = photo_places.settled(site["anchor"], site["square"], lined, added, views, laid)
        if todo:
            to_lay.append(todo)
        _add_rows(site, [_row(views[view], {**{k: v for k, v in fit.items() if k != "holds"}, "aspects": [views[view]["aspect"], views[site["anchor"]]["aspect"]]}, "fit",
                                   _covers(fit, views[view]["aspect"], site["square"]), False) for view, fit in lies.items()], views, on_days)
        return lies.keys()  # one that does not lie there after all is as free as any other

    for site, one in zip(sites, raw):
        held |= join(site, one)
    more, made = [], []
    for one in gathered(views.keys() - held):
        settle(one)
        if site := listed({**one, "number": one["number"] + base}):
            finish(site[0])
            site[0]["by_place"] = True
            site[0]["said_days"] = _days_said(on_days, site[0]["views"])
            if out_frames := _frames_out(on_days, site[0]["views"]):
                site[0]["out_frames"] = out_frames
            more.append(site[0])
            made.append(one)
    own += [[dict(row) for row in site["views"]] for site in more]
    for site, one in zip(more, made):
        join(site, one)
    _offered_too(sites, more, own, views, found, near)
    _ADDED[key] = {"graph": every, "lay": to_lay, "part": list(to_part.values())}
    return more, len(to_lay) + len(to_part) + unlooked


def _days_said(on_days, rows, at=None) -> dict:
    return {day: held[0]["view"] if held[0]["show"] else "out" for day, held in _said_days(on_days, rows, at).items() if held[0]["show"] is not None}


def _add_rows(site, rows, views, on_days) -> None:
    """Add views to a site that is worked out. One it lists already keeps its row, and is lined up where it was not."""
    here, tracks = {row["view"]: row for row in site["views"]}, {_stay(views[row["view"]]) for row in site["views"]}
    new = list({row["view"]: row for row in reversed(rows) if row["view"] not in here and _stay(views[row["view"]]) not in tracks}.values())
    chosen = {held[0]["view"] for held in _said_days(on_days, [*site["views"], *new]).values() if held[0]["show"]}
    for row in new:
        row.update(said=row["view"] in chosen, found=row["covers"], by_place=True)
    new = _one_a_track(new)
    for row in rows:
        if row["fit"] and row["view"] in here and not here[row["view"]]["fit"]:
            here[row["view"]].update(fit=row["fit"], covers=row["covers"], by_place=True)
    if not new and not any(row["fit"] and row["view"] in here for row in rows):
        return
    worth = {id(row): _worth({**row, "sharp": row["fine"] if row["fine"] is not None else row["sharp"]}, site["window"][CLOSE][3]) for row in new}
    for row in new:
        row["sharp"] = row["fine"] if row["fine"] is not None else row["sharp"]
        _bare(row)
    site["views"] += new
    site["views"].sort(key=lambda r: (r["when"] is None, r["when"] or "", r["view"]))
    # A day that has a view lined up keeps the one it is shown by.
    for day in {row["day"] for row in new if row["day"]}:
        there = [row for row in site["views"] if row["day"] == day]
        now = next((row for row in there if row["best_of_day"]), None)
        if now is None or not now["fit"]:
            best = max((row for row in there if id(row) in worth), key=lambda row: worth[id(row)])
            if now is not None:
                now["best_of_day"] = False
            best["best_of_day"] = True
    site["said_days"] = {**_days_said(on_days, site["views"]), **site["said_days"]}
    if out_frames := {**_frames_out(on_days, site["views"]), **site.get("out_frames", {})}:
        site["out_frames"] = out_frames
    _count(site)


def _offered_too(sites, more, own, views, found, near) -> None:
    """Offer two sites as one place where what only their place led to says so, after what each is offered without it.
    `own` are the views each site has of itself."""
    copies = [{**site, "views": rows} for site, rows in zip((*sites, *more), own)]
    _offers(copies, views, found, near)
    for site, copy in zip((*sites, *more), copies):
        there = {offer["site"] for offer in site.get("offers", ())}
        site["offers"] = [*site.get("offers", ()), *(offer for offer in copy["offers"] if offer["site"] not in there and "shown_by" not in offer)]


def site_id(anchor: str) -> str:
    return "site-" + hashlib.sha256(anchor.encode()).hexdigest()[:12]


def _worth(row, side, most=1.0) -> tuple:
    """What puts one view of a day before another: how sure its fit is and how well it fills the window with what other
    days show there, one as much as the other, then how finely. `most` is what the best of its site bears out. A small part
    of a wide view is as coarse as a blurred one."""
    fit = row["fit"]
    if not fit:
        return -1, row["sharp"] or 0.0, row["view"]
    fine = min(1.0, side / fit["scale"] * row["height"] / FINE) if row["height"] else 1.0
    fills = row["covers"] if row["shown"] is None or fit["basis"] == "person" else row["covers"] * row["shown"] / (most or 1.0)
    level = sum(row["sure"] >= least for least in SURELY) + sum(fills >= least for least in FILLS)
    return level, fills * (0.25 + (row["sharp"] or 0.0)) * fine * (1.0 if row["core"] else 0.7), row["view"]


def _repeats(sites, graph) -> None:
    """Mark an undated picture that is another of its site: copies lie over each other to within a pixel or two, which no
    two shots do."""
    for site in sites:
        for row in site["views"]:
            for other in site["views"] if row["when"] is None else ():
                fit = graph.get(row["view"], {}).get(other["view"])
                if (fit and fit["points"] >= 100 and not fit["mirror"] and math.dist(fit["a"], (1.0, 0.0)) < SAME and math.hypot(*fit["b"]) < SAME
                        and (other["when"] is not None or other["view"] < row["view"]) and not other["repeats"]):
                    row["repeats"] = other["view"]
                    break


def _finish(site, cards, chart, heard):
    rows = site["views"]
    rows.sort(key=lambda r: (r["when"] is None, r["when"] or "", r["view"]))
    best, most = {}, max((row["shown"] or 0.0 for row in rows), default=0.0)
    for row in rows:
        row["sharp"] = row["fine"] if row["fine"] is not None else row["sharp"]
        worth = _worth(row, site["window"][CLOSE][3], most)
        if row["day"] and (row["day"] not in best or worth > best[row["day"]][0]):
            best[row["day"]] = (worth, row)
    for _, row in best.values():
        row["best_of_day"] = True
    site["place"] = _place(site, cards, chart, heard)
    site["name"] = site["place"]["name"] = site["place"]["name"] or f"Site {site['number']}"
    _count(site)
    for row in rows:
        _bare(row)


def _count(site) -> None:
    rows = site["views"]
    days = {row["day"] for row in rows if row["day"]}
    site.update(days=len(days), first=min(days, default=None), last=max(days, default=None))
    site["counts"] = {**{kind: sum(r["kind"] == kind for r in rows) for kind in ("photo", "close", "still")}, "lined_up": sum(bool(r["fit"]) for r in rows),
                      "by_window": sum(bool(r["fit"]) and r["fit"]["basis"] == WINDOW for r in rows),
                      "brought": sum(bool(r["brought"]) and r["brought"]["site"] is None for r in rows),
                      "by_place": sum("by_place" in r for r in rows)}


def _bare(row) -> None:
    """Take out of a view's row what only its listing was worked out from."""
    for key in ("track", "steady", "said", "fine", "height", "found", "shown", "sure"):
        row.pop(key, None)


# ---------------------------------------------------------------- pictures

_RECENT = {}


def _stamp(ws) -> tuple:
    from . import photo_lapse

    out = [assistant_mode(), ws.profile.view_key, photo_lapse.located_state(ws)]
    for path in (ws.records_log, ws.root / "workspace.json"):
        try:
            seen = path.stat()
            out.append((seen.st_mtime_ns, seen.st_size))
        except OSError:
            out.append(None)
    return tuple(out)


def _drawn(ws, site, view, fenced) -> tuple:
    """(a site's window by level, the view's row in it), from the sites last worked out here while no word and no fence
    has changed since, so that a page of pictures works them out once."""
    from . import page_browse

    def look(found):
        for one in found["sites"]:
            if one["id"] == site or site in one["also"]:
                return next(((one["window"], row) for row in one["views"] if row["view"] == view), None)

    key = str(ws.root)
    with _WORKING:
        for stamp, at, found in reversed(_RECENT.get(key, ())):
            if stamp == _stamp(ws) and time.monotonic() - at < KEPT_FOR and (seen := look(found)):
                return seen
        state = media._state(ws)
        metas, _ = photo_regions.visible(ws, state)
        if not fenced:
            metas = {sid: meta for sid, meta in metas.items() if not page_browse._held(ws, meta)}
        seen = look(index(ws, metas, state))
    if seen is None:
        raise CollatorError("not found")
    return seen


def picture(ws, site: str, view: str, level: str = CLOSE, side: int = 512, fenced: bool = False) -> bytes:
    """A JPEG of one view of a site, cut to the site's window at `level` and lined up with its anchor. A view that is not
    lined up is shown whole."""
    from . import page_browse

    if level not in (CLOSE, WIDE):
        raise CollatorError("A site is shown close or wide.")
    sid, _ = parse_view(view)
    _, meta = page_browse._known(ws, sid, fenced)
    window, row = _drawn(ws, site, view, fenced)
    if row["fit"]:
        return photo_fits.picture(ws, view, meta, row["fit"], window[level], side)
    return photo_fits.picture(ws, view, meta, None, [0.0, 0.0, 1.0, 1.0], side)


# ---------------------------------------------------------------- a person's answers

def _asked(ws, state, asked) -> list:
    """The views named, each checked to be a registered photo or a moment of a registered clip, in the one spelling that
    `view_key` gives."""
    out = []
    for view in asked:
        sid, at = parse_view(view)
        capture = state.get(sid, {}).get("capture")
        if not capture:
            raise CollatorError(f"{sid} is not a registered photo or clip.")
        if (capture["media_type"] == "video") != (at is not None):
            raise CollatorError("A clip is named by one of its moments, and a photo by itself.")
        if at is not None and capture.get("duration_ms") and not 0 <= at <= capture["duration_ms"]:
            raise CollatorError(f"{sid} has no moment at {at} ms.")
        out.append(view_key(sid, at))
    if not out:
        raise CollatorError("Name at least one view.")
    return list(dict.fromkeys(out))


def _alike_kind(ws, state, view, anchor):
    one, two = (state[parse_view(v)[0]] for v in (view, anchor))
    if one["capture"]["subject"] != two["capture"]["subject"]:
        raise CollatorError("The two views are of different subjects.")
    if (photo_regions._kind(one) == "close") != (photo_regions._kind(two) == "close"):
        raise CollatorError("A microscope image is lined up with microscope images only. Say which photo it goes with in Matches.")
    charts = region_maps.installed(ws)
    if len({photo_regions._chart(item, charts, None)[0] for item in (one, two)}) > 1:
        raise CollatorError("The two views are read with different maps, each from its photo's package, so they are not put in one site.")


def _changed(state, changes) -> list:
    """The log's entries for changes to what a person said: [(view, "said" | "fit" | "window" | "lapse", key, value or
    None)]. An entry holds everything said of its source's views, so the last one stands by itself. The sources that were
    named before and are not now are named beside it, so that a word taken back is kept from whom the word was."""
    now = {}
    for view, part, key, value in changes:
        sid = parse_view(view)[0]
        if sid not in now:
            now[sid] = json.loads(json.dumps(_said(state[sid])))
        there = now[sid].setdefault(view, {}).setdefault(part, {})
        there.pop(key, None)
        if value is not None:
            there[key] = value
    out = []
    for sid, said in now.items():
        said, was = {view: kept for view, there in said.items() if (kept := {part: words for part, words in there.items() if words})}, _said(state[sid])
        if said != was:
            gone = _named(was) - _named(said) - {sid}
            out.append((sid, {"views": said, **({"no_longer": sorted(gone)} if gone else {})}))
    return out


def _named(said) -> set:
    """The sources that what was said of a source's views names."""
    return {parse_view(one)[0] for view, there in said.items() for one in (view, *there.get("said", {}), *there.get("fit", {}),
            *(one for word in there.get(LAPSE, {}).values() for one in (*word["at"], *word["of"], *word["among"])))}


def _record(ws, state, changes, why, by) -> int:
    entries = [media._entry(ws, sid, SITE, data, why, by) for sid, data in _changed(state, changes)]
    if entries:
        records._append_batch(ws, entries)
    return len(entries)


def answer(ws, views, said, anchor, why=None, by=None) -> dict:
    """A person's word on whether `views` show the place `anchor` shows: "same", "apart", or None to take a word back.
    Returns what changed and `undo`, the answers that take it back, as photo_regions.answer does."""
    _person()
    if said not in ("same", "apart", None):
        raise CollatorError("Say that they show the same place, that they do not, or take the word back.")
    why = records._why(why or WHY[said])
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        views, (anchor,) = _asked(ws, state, views), _asked(ws, state, [anchor])
        changes, before, changed = [], {}, 0
        for view in views:
            if view == anchor:
                raise CollatorError("A view is not compared with itself.")
            if said:
                _alike_kind(ws, state, view, anchor)
            held = {(one, other): word for one, other in ((view, anchor), (anchor, view))
                    if (word := _said(state[parse_view(one)[0]]).get(one, {}).get("said", {}).get(other))}
            if set(held.values()) == ({said} if said else set()):
                continue  # said from either end, it is one word
            for (one, other), was in held.items():
                changes.append((one, "said", other, None))
                before.setdefault((was, other), []).append(one)
            if said:
                changes.append((view, "said", anchor, said))
                if (view, anchor) not in held:
                    before.setdefault((None, anchor), []).append(view)
            changed += 1
        _record(ws, state, changes, why, by)
    # The words taken back come first, so that a word said again from the other end is not taken back after it.
    undo = [{"views": some, "said": was, "anchor": other} for (was, other), some in sorted(before.items(), key=lambda pair: (pair[0][0] is not None, str(pair[0][0]), pair[0][1]))]
    return {"answer": said, "anchor": anchor, "changed": changed, "undo": undo}


def _pairs_of(fit, aspect) -> list:
    """Three pairs of points that give a fit again."""
    points = [(0.2 * aspect, 0.2), (0.8 * aspect, 0.2), (0.5 * aspect, 0.8)]
    return [[[round(v, 6) for v in p], [round(v, 6) for v in carry(fit, p)]] for p in points]


def _by_points(pairs) -> dict:
    """The fit nearest to a person's pairs of points: mirrored only when three or more say so clearly."""
    def lined(mirror):
        ours = [complex(-x if mirror else x, y) for (x, y), _ in pairs]
        theirs = [complex(*q) for _, q in pairs]
        p0, q0 = sum(ours) / len(ours), sum(theirs) / len(theirs)
        spread = sum(abs(p - p0) ** 2 for p in ours)
        if spread < 1e-6:
            raise CollatorError("The points in a view lie on one another. Mark places farther apart.")
        a = sum((q - q0) * (p - p0).conjugate() for p, q in zip(ours, theirs)) / spread
        b = q0 - a * p0
        return a, b, sum(abs(a * p + b - q) ** 2 for p, q in zip(ours, theirs))

    if not isinstance(pairs, list) or len(pairs) < 2:
        raise CollatorError("Give at least two pairs of matching points.")
    try:
        pairs = [((float(p[0]), float(p[1])), (float(q[0]), float(q[1]))) for p, q in pairs]
    except (TypeError, ValueError, IndexError, KeyError):
        raise CollatorError("Each pair is a point of the view and the same point of the anchor.") from None
    if not all(math.isfinite(v) and abs(v) < 100 for pair in pairs for p in pair for v in p):
        raise CollatorError("A point lies far outside its view.")
    a, b, off = lined(False)
    mirror = False
    if len(pairs) > 2:
        other = lined(True)
        if other[2] < 0.25 * off:
            (a, b, _), mirror = other, True
    if not 0.01 <= abs(a) <= 100:
        raise CollatorError("The points in one of the views lie on one another. Mark places farther apart.")
    return photo_fits._shaped(a, b, mirror)


def _held_fit(ws, state, view, anchor):
    """How a view lies over an anchor now, by a person's word or as it was read, or None."""
    metas, _ = photo_regions.visible(ws, state)
    for site in index(ws, metas, state)["sites"]:
        if site["anchor"] == anchor:
            for row in site["views"]:
                if row["view"] == view and row["fit"]:
                    return row["fit"]
    if all(parse_view(v)[0] in metas and photo_looks.open_to(ws, metas[parse_view(v)[0]]) for v in (view, anchor)):
        try:
            return photo_fits.fit(ws, view, anchor, metas)
        except CollatorError:
            pass
    return None


def fitted(ws, view, anchor, pairs=None, quarter=None, why=None, by=None) -> dict:
    """A person's own fit of `view` over `anchor`: from two or more pairs of matching points, each [the view's, the
    anchor's] in heights of its picture, or a number of quarter turns, clockwise, added to the fit on file. None for
    both takes it back."""
    _person("lines one view up with another, against the views")
    if pairs is not None and quarter:
        raise CollatorError("Give points or quarter turns, not both.")
    why = records._why(why or WHY["fit"])
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        (view,), (anchor,) = _asked(ws, state, [view]), _asked(ws, state, [anchor])
        if view == anchor:
            raise CollatorError("A site's anchor is what the others are lined up with.")
        if pairs is not None or quarter:
            _alike_kind(ws, state, view, anchor)
        aspects = [state[parse_view(v)[0]]["capture"]["width"] / state[parse_view(v)[0]]["capture"]["height"] for v in (view, anchor)]
        was = _said(state[parse_view(view)[0]]).get(view, {}).get("fit", {}).get(anchor)
        fit = None
        if pairs is not None:
            fit = {**_by_points(pairs), "pairs": [[list(map(float, p)), list(map(float, q))] for p, q in pairs]}
        elif quarter:
            if type(quarter) is not int:
                raise CollatorError("Give the quarter turns as a whole number.")
            held = was or _held_fit(ws, state, view, anchor)
            middle = (aspects[0] / 2, 0.5)
            if held is None:  # nothing lines them up yet: laid middle on middle, at the same height
                held = photo_fits._shaped(1 + 0j, complex((aspects[1] - aspects[0]) / 2, 0), False)
            x, y = carry(held, middle)
            turn = 1j ** (quarter % 4)
            a, b = complex(*held["a"]) * turn, complex(*held["b"]) * turn + complex(x, y) * (1 - turn)
            # What is kept follows from its pairs, which are all that taking a later change back has to go by.
            pairs = _pairs_of(photo_fits._shaped(a, b, held["mirror"]), aspects[0])
            fit = {**_by_points(pairs), "pairs": pairs}
        _record(ws, state, [(view, "fit", anchor, fit)], why, by)
    return {"view": view, "anchor": anchor, "fit": fit, "undo": [{"view": view, "anchor": anchor, "pairs": was["pairs"] if was else None, "quarter": None}]}


def window(ws, anchor, box=None, level: str = CLOSE, why=None, by=None) -> dict:
    """A person's window for the site `anchor` anchors, [left, top, width, height] in fractions of the anchor's picture,
    or None to go back to the one worked out."""
    _person("sets the part of a site to show, against the views")
    if level not in (CLOSE, WIDE):
        raise CollatorError("The part to show is the close one or the wide one.")
    if box is not None:
        try:
            box = [round(float(v), 6) for v in box]
        except (TypeError, ValueError):
            box = []
        if len(box) != 4 or not all(math.isfinite(v) for v in box) or min(box) < 0 or min(box[2:]) < 0.005 or max(box[0] + box[2], box[1] + box[3]) > 1.00001:
            raise CollatorError("A window lies inside the anchor's picture: its left, top, width, and height, in fractions of it.")
    why = records._why(why or WHY["window"])
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        (anchor,) = _asked(ws, state, [anchor])
        was = _said(state[parse_view(anchor)[0]]).get(anchor, {}).get("window", {}).get(level)
        _record(ws, state, [(anchor, "window", level, box)], why, by)
    return {"anchor": anchor, "level": level, "window": box, "undo": [{"anchor": anchor, "box": was, "level": level}]}


# ---------------------------------------------------------------- the readings

def _clips(ws, metas, cards) -> dict:
    return {sid: metas[sid] for sid, card in cards.items() if card["kind"] == "clip" and _eligible(card) and photo_looks.open_to(ws, metas[sid])}


def unread(ws, metas, state) -> list:
    """The views and clips of these sources that catch_up has yet to read: a view by its name, a clip by its source."""
    cards, _ = _regions(ws, metas, state)
    return _unread(ws, _views(ws, state, metas, cards), cards, metas, photo_fits.Kept(ws))[0]


_RESTRICTED = "assistant-fits"


def _settled_pixels(ws, store, metas, state=None) -> set:
    """A restricted run can settle a view only against the other views it was allowed to see."""
    settled = store.settled()
    if (some := store.compared(_RESTRICTED)) and (closed := photo_places._closed(ws, metas, state)):
        settled.update(key for key, mark in some.items() if mark == closed)
    return settled


def _unread(ws, views, cards, metas, store) -> tuple:
    """(the views not yet tried against all they may show the same place as and the clips not yet looked over, how many
    there are of both). One that only waits for others of its place is named with what it is compared by, so that it waits
    anew once that changes."""
    settled = _settled_pixels(ws, store, metas)
    clips = _clips(ws, metas, cards)
    try:
        scans = clip_stills.on_file(ws, clips) if clips else {}
    except CollatorError:
        scans = {}
    told, through = store.told_of_glass(), _through_glass(views)
    left = [view for view, row in views.items() if row["pixels"] not in settled or told.get(row["pixels"]) != (photo_fits.GLASS if row["pixels"] in through else None)]
    left += [sid for sid in clips if sid not in scans]
    there = set(left)
    left += [f"{view}{_BESIDE}{mark}" for view, mark in photo_places.waiting(ws, views, cards, metas, store) if view not in there]
    return left, len(views) + len(clips)


def _through_glass(views) -> set:
    """The pictures of these views that were taken through an instrument, by what their pixels are."""
    return {row["pixels"] for row in views.values() if row["group"] == "close"}


def is_by_place(name) -> bool:
    """Whether what `unread` names so waits only to be compared with others of its place."""
    return _BESIDE in name


def _readings(ws, views, cards, metas, store) -> dict:
    left, of = _unread(ws, views, cards, metas, store)
    clips = sum(view in metas for view in left)
    beside = sum(map(is_by_place, left))
    return {"done": of - len(left), "of": of, **({"clips": clips} if clips else {}), **({"by_place": beside} if beside else {})}


def _look(ws, views, metas, originals) -> int:
    """Make the look prints the views lack, in this module's cache."""
    have = _prints(ws, views)
    todo = [view for view in views if view not in have]
    folder = ws.cache_dir / "sites" / "looks"
    folder.mkdir(parents=True, exist_ok=True)
    turns, size = photo_looks.TURNS, photo_looks.PER_RUN

    def run(group):
        files = photo_fits._paths(ws, group, metas, originals)
        ready = [view for view in group if not isinstance(files[view], Exception)]
        crops = [(files[view], views[view]["pixels"], photo_looks.WHOLE, turn, folder) for view in ready for turn in turns]
        try:
            vectors = visual.describe(crops, photo_looks.PROFILE, keep=False) if crops else []
        except Exception as e:  # noqa: BLE001 - a view with no print is still tried by its time and its region
            if len(ready) > 1:
                return sum(run([view]) for view in ready)
            vectors = [e] * len(crops)
        made = 0
        for n, view in enumerate(ready):
            four = vectors[n * len(turns):(n + 1) * len(turns)]
            try:
                if not any(isinstance(v, Exception) for v in four):
                    write_bytes_atomic(folder / _print_name(views[view]["pixels"]), array("f", photo_looks._pool(four)).tobytes())
                    made += 1
            except CollatorError:
                pass
        return made

    return sum(parallel.in_order([todo[n:n + size] for n in range(0, len(todo), size)], run, photo_fits.WORKERS))


def _beside(views, new) -> set:
    """Pairs of views taken near each other in time, one of them new: each with the nearest few before it."""
    lines, out = {}, set()
    for view, row in views.items():
        wall = photo_pairs._wall(row["when"])
        if wall is not None:
            lines.setdefault(_group(row), []).append((wall.timestamp() + (row["at_ms"] or 0) / 1000, view))
    for rows in lines.values():
        rows.sort()
        for n, (at, view) in enumerate(rows):
            for before, other in rows[max(0, n - BESIDE):n]:
                if at - before <= NEAR_TIME and (view in new or other in new):
                    out.add((view, other))
    return out


def _through(graph, new) -> set:
    """Pairs that both fit a third view and were not found to fit each other."""
    out = set()
    for middle, others in graph.items():
        some = sorted(others, key=lambda v: -others[v]["sure"])[:THROUGH]
        for n, one in enumerate(some):
            for two in some[:n]:
                if two not in graph[one] and (one in new or two in new or middle in new):
                    out.add((one, two))
    return out


def catch_up(ws, only=None, progress=None, clips=True) -> dict:
    """Make the readings still missing: each view's marks, each clip's scan, and the fits between views that may show
    one place. It can be stopped and run again; `progress(done, of)` is told as it goes. All of it is kept in the
    workspace's cache, and nothing enters the change log. Without `clips`, those not scanned yet stay so.

    Views placed in one region are then fitted to each other, those that were not (photo_places.compare), in pieces that a
    run that is stopped need not do again.

    The fits on few marks are looked at again, what many pairs of views show to be one place is worked out, and the
    sites' views are settled. That is done again only once something it rests on has changed, and what stopped a part of
    it leaves that part to the next run."""
    state = media._state(ws)
    metas, _ = photo_regions.visible(ws, state)
    cards = photo_regions.index(ws, metas, state)["photos"]
    told = progress or (lambda done, of: None)
    out = {"made": 0, "marked": 0, "fitted": 0, "looked_again": 0, "settled": 0, "offered": 0, "brought": 0, "by_place": 0, "errors": [], "of": 0}
    store = photo_fits.Kept(ws)
    clips = {sid: meta for sid, meta in _clips(ws, metas, cards).items() if only is None or sid in only} if clips else {}
    seen = len(clips)
    try:
        with ws.alone("sites"):
            if clips:
                try:
                    scanned = clip_stills.catch_up(ws, clips, lambda done, of: told(seen - of + done, seen + len(state)))
                    out["errors"] += scanned["errors"]
                except CollatorError as e:
                    out["clips"], seen = str(e), 0
            views = _views(ws, state, metas, cards)
            store.tell_glass(_through_glass(views), {row["pixels"] for row in views.values()})
            settled = _settled_pixels(ws, store, metas, state)
            new = {view for view, row in views.items() if row["pixels"] not in settled and (only is None or row["source"] in only)}
            near = [view for view, _ in photo_places.waiting(ws, views, cards, metas, store) if view not in new and (only is None or views[view]["source"] in only)]
            out["of"] = seen + len(new) + len(near)
            asked = _worked_from(views, state)
            last, failed = bool(new) or bool(near) or store.finished() != (asked, store.state()), []
            of = max(out["of"], int(last))
            if last:
                _look_again(ws, views, out, failed, missed=True)
            if new:
                _settle_views(ws, store, views, new, metas, state, out, failed, lambda part: told(seen + int(0.97 * part * len(new)), of))
            if last:
                told(of - max(1, len(near)), of)
                _look_again(ws, views, out, failed)
                with _noted(failed):
                    _part(ws, store, views, state)
                with _noted(failed):
                    _bridge(ws, store, views, state)
                with _noted(failed):
                    out.update(_lay(ws, store, views, state))
                with _noted(failed):
                    before = seen + len(new)
                    made = photo_places.compare(ws, store, views, cards, metas, state, only, lambda done, many: told(before + int(0.97 * len(near) * done / many), of))
                    out["by_place"], out["made"] = made["by_place"], out["made"] + (made["compared"] if not new else len(near))
                with _noted(failed):
                    out["looked_again"] += photo_fits.look_again(ws, {row["pixels"] for row in views.values()}, missed=True, by_place=True)
                with _noted(failed):
                    out["settled"] += _settle_added(ws, store, metas, state)
                out["errors"] += [{"source_id": None, "reason": reason} for reason in failed]
                if not failed:
                    store.finish(asked)
            told(of, of)
    except CollatorError as e:  # no way to read pictures here, or another run is at it
        return {**out, "waiting": str(e)}
    return out


@contextlib.contextmanager
def _noted(failed):
    """Note what stops one of the last steps of `catch_up`, which leaves the others to be done and that one for the next
    run. Where no picture can be read here at all, or the cache not written, the run stops."""
    try:
        yield
    except WorkspaceError:
        raise
    except CollatorError as e:
        visual.ready()
        failed.append(str(e))


def _look_again(ws, views, out, failed, missed=False):
    """Look again at the fits on few marks, unless that failed before in this run, and with `missed` at those too where
    an earlier run could not."""
    if not failed:
        with _noted(failed):
            out["looked_again"] += photo_fits.look_again(ws, {row["pixels"] for row in views.values()}, missed=missed)


def _settle_views(ws, store, views, new, metas, state, out, failed, told):
    originals = media._Originals(ws)
    fresh = [view for view in views if view in new]
    marked = photo_fits.mark(ws, fresh, metas, lambda done: told(0.35 * done / len(fresh)), originals,
                             whole={view for view in fresh if views[view]["group"] == "close"})
    out["marked"] = marked["made"]
    out["errors"] += [{"source_id": parse_view(row["view"])[0], "reason": row["reason"]} for row in marked["errors"]]
    told(0.35)
    read = store.views()
    _nobody(views, read)
    _look(ws, views if len(fresh) == len(views) else {view: views[view] for view in fresh}, metas, originals)
    told(0.45)
    words, fits, _ = _spoken(state, views)

    def work(pairs, low, high):
        pairs = {(views[a]["pixels"], views[b]["pixels"]) for a, b in pairs
                 if views[a]["source"] != views[b]["source"] and not views[a].get("nobody") and not views[b].get("nobody")}
        out["fitted"] += photo_fits.work_out(ws, pairs, progress=lambda done: told(low + (high - low) * min(1.0, done / max(1, len(pairs)))))
        _look_again(ws, views, out, failed)

    near = _near(ws, views)
    work(_beside(views, new) | {(a, b) for a, others in near.items() for b in others if a in new or b in new}, 0.45, 0.6)
    for step in range(ROUNDS):
        work(_through(_graph(views, store.found(), fits), new), 0.6 + 0.05 * step, 0.65 + 0.05 * step)
    # What nothing led to is tried against the anchor of each site, and an anchor that is new against every view.
    graph = _graph(views, store.found(), fits)
    sites = _found(views, graph, words, fits, _sharpness(views, read))
    work({(view, site["anchor"]) for site in (one for held in sites for one in (held, *held["groups"])) for view, row in views.items() if view != site["anchor"] and _group(row) == _group(views[site["anchor"]])
          and view not in site["reached"] and (view in new or site["anchor"] in new)}, 0.75, 0.95)
    work(_through(_graph(views, store.found(), fits), new), 0.95, 1.0)
    keys = (views[view]["pixels"] for view in new)
    if assistant_mode() and store.settled().difference(row["pixels"] for row in views.values()) and (closed := photo_places._closed(ws, metas, state)):
        store.add_by_place([], _RESTRICTED, ((key, key, closed) for key in keys))
    else:
        store.settle(keys)
    told(1.0)
    out["made"] = len(new)


def _worked_from(views, state) -> str:
    """What the last steps of `catch_up` are worked out from besides the readings on file: the views, what a person said,
    who is reading, and the code itself, so that a new release does them again."""
    held = hashlib.sha256(json.dumps([assistant_mode(), list(views.items()), [list(said.items()) for said in _spoken(state, views)], sorted(_days_named(state, views))], default=str).encode())
    for module in (sys.modules[__name__], photo_fits, photo_joins, photo_lay, photo_places, visual):
        held.update(Path(module.__file__).read_bytes())
    return held.hexdigest()


def _part(ws, store, views, state) -> None:
    """Look at the views that nothing but a way through others ties to the anchor of their site, near its window: those
    still untied then have a site of their own. That can leave others untied, so it is done until nothing is left to look at."""
    words, fits, windows = _spoken(state, views)
    days = {view: (row["when"] or "")[:10] for view, row in views.items()}
    names = {view: row["pixels"] for view, row in views.items()}
    seen = set()
    while True:
        with _WORKING:
            read, found, _, bridges = _readings_kept(ws, store)
            raw = _sharpness(views, read)
            _nobody(views, read)
            _joined(ws, views, store, found, words, fits, raw, windows, bridges, _days_named(state, views), _parted_kept(ws, store, views))
            graph, todo = (_GRAPHS[str(ws.root)][key] for key in ("graph", "unsettled"))
        todo = [row for row in todo if row[:2] not in seen]
        if not todo:
            return
        for anchor, mark, square, mine in todo:
            seen.add((anchor, mark))
            tied, groups = photo_lay.untied(store, names, days, graph, anchor, square, mine)
            store.add_parted(anchor, mark, {"of": sorted(mine), "groups": [sorted(group) for group in groups], "tied": sorted(tied)})


def _bridge(ws, store, views, state) -> None:
    """Work out which sites are one place, where that was not done for the sites there are now."""
    words, fits, windows = _spoken(state, views)
    with _WORKING:
        read, found, _, bridges = _readings_kept(ws, store)
        raw = _sharpness(views, read)
        _nobody(views, read)
        _joined(ws, views, store, found, words, fits, raw, windows, bridges, _days_named(state, views), _parted_kept(ws, store, views))
        graph, fits, name, due, before, base = (_GRAPHS[str(ws.root)][key] for key in ("graph", "fits", "name", "due", "before", "base"))
        verdicts = _parted_kept(ws, store, views)
    pixels_of = {view: row["pixels"] for view, row in views.items()}

    def find(name, sites):
        ways = photo_joins.find(store, [site for site in sites if _listed(site, views, words)], found, views, _covers)
        store.add_ways(name, json.dumps(photo_joins.of_views(views)), json.dumps([photo_joins.renamed(row, pixels_of) for row in ways]))

    if before:
        find(before, base)
    if not due:
        if name and (before or name != next(iter(bridges))):
            store.add_ways(name, *bridges[name])  # used last, so dropped last
        return
    find(due, _whole(views, graph, words, fits, raw, verdicts)["first"][0])


def _lay(ws, store, views, state) -> dict:
    """Settle where the views of each site lie in its window, for the sites that changed since that was last done. How many
    were, how many pairs of sites are offered as one place, and how many views that were in none were brought to one."""
    words, fits, windows = _spoken(state, views)
    with _WORKING:
        read, found, laid, bridges = _readings_kept(ws, store)
        raw = _sharpness(views, read)
        _nobody(views, read)
        sites = _joined(ws, views, store, found, words, fits, raw, windows, bridges, _days_named(state, views), _parted_kept(ws, store, views))
        graph = _GRAPHS[str(ws.root)]["graph"]
    days = {view: (row["when"] or "")[:10] for view, row in views.items()}
    names = {view: row["pixels"] for view, row in views.items()}
    settled_now, brought = 0, set()
    for site in (one for held in sites for one in ({**held, "groups": []}, *held["groups"])):
        rows, square, *_ = _members(site, views, windows, words, {})
        mine = {row["view"]: site["reached"][row["view"]] for row in rows if row["fit"]}
        listed = _one_a_track([{**row, "said": False} for row in rows], site.get("stills", ()), site["anchor"])
        brought.update(row["view"] for row in listed if row["fit"] and row["brought"] and row["brought"]["site"] is None)
        mark = photo_lay.mark_of(site["anchor"], square, mine)
        if len(mine) < 2:
            continue
        kept = laid.get(site["anchor"], ())
        if held := next((row for name, row in kept if name == mark), None):
            if kept[0][0] != mark:
                store.add_laid(site["anchor"], mark, held)  # used last, so dropped last
            continue
        settled, shown, out = photo_lay.lay(store, names, days, graph, site["anchor"], square, mine)
        store.add_laid(site["anchor"], mark, {"square": square, "of": sorted(mine), "fits": settled, "shown": shown, "out": out})
        settled_now += 1
    return {"settled": settled_now, "offered": len({frozenset((one, other)) for one, others in _strong({site_id(site["anchor"]): site for site in sites}).items() for other in others}),
            "brought": len(brought)}


def _settle_added(ws, store, metas, state) -> int:
    """Look at and settle what the sites have by the places of their views, until nothing is left. How many sites that was."""
    seen, done = set(), 0
    while True:
        with _WORKING:
            _index(ws, metas, state)
            added = _ADDED[str(ws.root)]
            views = {view: row for view, row in _views(ws, state, metas, _regions(ws, metas, state)[0]).items()}
        part = [row for row in added["part"] if ("part", *row[:2]) not in seen]
        lay = [row for row in added["lay"] if (row["key"], row["mark"]) not in seen]
        if not part and not lay:
            return done
        names, days = {view: row["pixels"] for view, row in views.items()}, {view: (row["when"] or "")[:10] for view, row in views.items()}
        for anchor, mark, square, mine in part:
            seen.add(("part", anchor, mark))
            tied, groups = photo_lay.untied(store, names, days, added["graph"], anchor, square, mine)
            store.add_parted(anchor, mark, {"of": sorted(mine), "groups": [sorted(group) for group in groups], "tied": sorted(tied)})
        for row in () if part else lay:  # what is parted changes what is to be settled
            seen.add((row["key"], row["mark"]))
            photo_places.settle(store, row, views, added["graph"])
            done += 1


_RUNS, _RUNS_LOCK = {}, threading.Lock()


def progress(ws) -> dict:
    """How far the background run is: {"running": bool, "done": n, "of": n, "stopped": reason}."""
    with _RUNS_LOCK:
        run = _RUNS.get(str(ws.root))
        if not run:
            return {"running": False, "done": 0, "of": 0}
        return {"running": run["thread"].is_alive(), "done": run["done"], "of": run["of"], **({"stopped": run["stopped"]} if run.get("stopped") else {})}


def in_background(ws, missing) -> dict:
    """Run `catch_up`, but for clips not scanned yet, without keeping the caller waiting, unless a run is under way here or the last one ended with as
    many readings missing: what cannot be read is not tried again on every visit."""
    key = str(ws.root)
    with _RUNS_LOCK:
        run = _RUNS.get(key)
        if not run or not (run["thread"].is_alive() or run.get("left") == missing):
            run = _RUNS[key] = {"done": 0, "of": missing}

            def work():
                def told(done, of):
                    run["done"], run["of"] = done, of

                try:
                    result = catch_up(ws, progress=told, clips=False)
                    held = index(ws)["readings"]
                    run["left"] = held["of"] - held["done"] - held.get("clips", 0)
                    if result.get("waiting"):
                        run["stopped"] = result["waiting"]
                    elif result["errors"]:
                        run["stopped"] = f"{len(result['errors'])} photo(s) or clip(s) could not be read."
                except Exception as e:  # noqa: BLE001 - a background run says what stopped it and ends; the page stays up
                    run["left"], run["stopped"] = missing, str(e) or type(e).__name__

            run["thread"] = threading.Thread(target=work, name="collator-sites", daemon=True)
            run["thread"].start()
    return progress(ws)


def evaluate(ws, subject=None) -> dict:
    """How the readings hold against what is known. Of photos taken within half a minute of each other, how many are
    lined up in one site. Of the pairs of views a site holds from different days, how often their own labels name the
    same region, one within the other, or two that are unrelated: the last are wrong members, or wrong labels. And how
    often a site agrees with a person's word that views show one place, or do not, with that word left out."""
    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    if subject is not None:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == subject}
    bare = {sid: {**state[sid], "kept": {k: v for k, v in state[sid].get("kept", {}).items() if k != SITE}} for sid in metas}
    cards = photo_regions.index(ws, metas, bare)["photos"]
    found, charts = index(ws, metas, bare), region_maps.installed(ws)
    homes = {}
    for site in found["sites"]:
        for row in site["views"]:
            if row["core"]:
                homes.setdefault(row["view"], set()).add(site["id"])
    out = {"sittings": {"pairs": 0, "together": 0}, "regions": {"same": 0, "within": 0, "unrelated": 0}, "sites_mixed": 0,
           "said": {"same": 0, "same_held": 0, "apart": 0, "apart_held": 0}, "fenced": hidden, "counts": found["counts"], "readings": found["readings"]}
    times = sorted((wall, sid) for sid, card in cards.items() if card["kind"] == "photo" and not card["apart"] and (wall := photo_pairs._wall(state[sid]["capture"]["captured_at"])))
    for (before, one), (after, two) in zip(times, times[1:]):
        if (after - before).total_seconds() <= TOGETHER and cards[one]["subject"] == cards[two]["subject"]:
            out["sittings"]["pairs"] += 1
            out["sittings"]["together"] += bool(homes.get(view_key(one), set()) & homes.get(view_key(two), set()))
    own = {sid: {p["region"] for p in card["places"] if p["basis"] in photo_regions.LABELED} for sid, card in cards.items()}
    for site in found["sites"]:
        chart, mixed = charts.get(site["map"]), False
        rows = [row for row in site["views"] if row["core"] and own.get(row["source"]) and row["day"]]
        for n, one in enumerate(rows):
            for two in rows[:n]:
                if one["day"] == two["day"]:
                    continue
                mine, theirs = own[one["source"]], own[two["source"]]
                nested = chart is not None and any(a in chart.above(b) or b in chart.above(a) for a in mine for b in theirs)
                verdict = "same" if mine & theirs else "within" if nested else "unrelated"
                out["regions"][verdict] += 1
                mixed = mixed or verdict == "unrelated"
        out["sites_mixed"] += mixed
    named = {view for sid in metas for one, there in _said(state[sid]).items() for view in (one, *there.get("said", {}))}
    words, _, _ = _spoken({sid: state[sid] for sid in metas}, {
        view: {**card, "group": "close" if card["kind"] == "close" else "photo"} for view in named if (card := cards.get(parse_view(view)[0]))})
    for (view, anchor), word in words.items():
        held = bool(homes.get(view, set()) & homes.get(anchor, set()))
        out["said"][word] += 1
        out["said"][word + "_held"] += held == (word == "same")
    return out
