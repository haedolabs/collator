"""The frames of a clip as they lie in a site, and two days' passes over one place set side by side.

A site holds a few stills of a clip. Between them the clip shows the same place from a hundred moments more, under a light
and at an angle that change as the camera moves. Here every pass over a place is lined up through its still: some ten
frames a second, each fitted to the still itself wherever the two pictures bear it out, and otherwise to the frames beside
it that are lined up already, walking outward from the still. Where the walk meets a frame that fits the still again, what
it had drifted is taken back out of the frames between. A moment between two of them lies between their places.

A way through other frames is a guess: small faults add up, and a fit to the wrong thing carries on. So each frame placed
that way is held against the views the site has lined up near there, photos and stills of any day, and lies where they say.
One that no such view bears out is shown only for a moment beside one that is, and there the pass ends.

What is kept is how each frame lies on its still, and how sharp each part of it is: numbers, no pictures and no marks. Where
a frame lies in a site follows from where the site lays the still, so it holds when the site is settled anew. All of it is
a reading in the workspace's cache. Nothing enters the log.

With each pass stands a mark of what it was held against (`_rests_on`): the views of its sites, where they lay, and how far
it was followed. The run after an intake lines up anew each pass whose mark is another now, so that what is kept is what
the sites as they stand would give, however they grew. The page waits for that only where little of it still holds
(`_on_file`). Until a pass is lined up anew it is shown as it was.
"""
from __future__ import annotations

import bisect
import contextvars
import hashlib
import itertools
import json
import math
import sqlite3
import tempfile
import threading
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from datetime import date
from pathlib import Path

from extractors import visual
from . import CollatorError, clip_stills, media, parallel, photo_fits, photo_looks, photo_regions, photo_sites, sources
from .photo_fits import view_key
from .rules import assistant_mode
from .workspace import open_workspace

METHOD = f"frames-4-{photo_fits.METHOD}"
MEETINGS = "meet-3"   # how the passes to check between days are selected
MARKS = "rests-1"     # what the mark of a pass is made of (`_rests_on`)
ALONE = "frames"      # the lock of the work
STEP_MS = 100         # one frame is lined up for each stretch of a clip this long, the sharpest of those fit for it
LONGEST = 400         # frames of one pass lined up at most; a longer one is taken more coarsely
BACK = (1, 2, 5)      # and each is fitted to the ones this many before it, beside the stills of its pass
ON_MS = 1500          # a pass is followed this far past the stretch its still stands for, while the camera is still over the place
OVER_MS = 300         # but only this far into another stretch that the site has a still of
FADE_MS = 300         # near its end, what one still says of a frame gives way to what the next one says
GUESSED = 0.25        # and so does what one says that nothing but frames beside bears out, to this share of what it would count
GAP_MS = 500          # a moment farther than this from the frames on both sides of it has no place
SURE = 0.62           # a fit that stands by itself, as photo_sites.SURE
PARTED = 0.15         # two stills that put a frame farther apart than this, in its heights, say different places
JUMPS = 0.08          # where the place moves by more than this, in windows, beside what a fit there from one frame to the next says, a pass ends
STEPS = 0.03          # a step that is off by more than this, in heights, is looked at once more at the place itself
CUT_MOVES = 0.3       # a fit across what a scan took for a cut says there is none when the picture moves by less than this, in heights
VIEWS, OF_ONE = 4, 2  # other views of the site that a frame with no fit to its still is held against, and of them from one photo or clip
LOOKS = 3             # times that is done, as what was found brings the frames after it nearer
OVERLAPS = 0.15       # a view is asked when it and the frame share this much of the smaller
BROUGHT = 0.25        # what such a view says is heard when it is no farther than this from where the frame was thought to lie
MOVED = 0.05          # and asked again once the frame is thought to lie farther than this from where it was
HOLDS_MS = 1000       # frames that no picture but their neighbors bears out are followed this far from one that is
APART = 0.1           # a frame's fit to its still and its way there through others say the same when they differ by less, in heights
DIRECT, BESIDE = 0.02, 0.006  # how far off a fit to the still commonly is, and one to the frame before, in heights
AROUND, LEAST_SAID = 5, 0.05  # frames around one whose fits say how far it leans, and how much they have to say to move it
LEANS = 3             # times what neighbors' fits lean by is taken out of them
ROUNDS = 4            # times all fits of a pass are heard together, each time by how far off they were
STEP_COSTS = 0.01     # what each frame on the way takes from how sure a place is
SHOWS = 0.35          # a pass goes as far as its frames show this much of the site's window
BEST_APART_MS = 340   # two of a day's best frames from one pass are at least this far apart
PLAINER = 1.25        # and one is plainly better than another when it is this much sharper, and no worse otherwise
GRID_MS = 100         # two passes are set beside each other at this pace
MOST_GRID = 90        # in at most this many steps each, so a long one is compared more coarsely
NEAR = 0.25           # two moments show the same spot when their middles are nearer than this, in heights of the closer view
GOES_ON = 0.3         # two passes travel together when they go at least this far, in windows, over the same spots
ENOUGH_MS = 4000     # of shared travel before the fit alone decides which pass to put beside another
LEAST_MS = 800        # and for at least this long
BORNE = 0.5           # and with something other than their neighbors to bear both out in at least this share of the moments
MEET_DAYS = 10        # frames of passes this many days apart at most are fitted to each other where the two are said to meet
MEETS = 5             # at this many moments of the stretch
MET = 0.2             # and speak for it when they put the place no farther than this, in windows, from where the passes do
MEET_GAP_MS = 3000    # moments of a clip no farther apart than this are read in one run
AT, SURELY, BY, SHARP, COVERS = 0, 5, 6, 7, 8  # places in a row
STILL, VIEW, FRAMES = "still", "view", "frames"
CODES = {STILL: 1, VIEW: 2, FRAMES: 0}  # as they are kept


# ---------------------------------------------------------------- what is kept

class Kept:
    """How the frames of each pass lie on its stills, by the clip's bytes and where the pass runs."""

    def __init__(self, ws):
        self.path = ws.cache_dir / "sites" / "frames.sqlite"

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=60)
        try:
            con.execute("pragma journal_mode=wal")
            con.execute("create table if not exists method (name text)")
            row = con.execute("select name from method").fetchone()
            if row is None or row[0] != METHOD:
                with con:
                    for name in ("passes", "rests", "days", "met", "compared"):
                        con.execute(f"drop table if exists {name}")
                    con.execute("delete from method")
                    con.execute("insert into method values (?)", (METHOD,))
            con.execute("create table if not exists passes (clip text, first integer, last integer, found text, primary key (clip, first, last))")
            con.execute("create table if not exists rests (clip text, first integer, last integer, mark text, primary key (clip, first, last))")
            con.execute("create table if not exists days (site text, mark text, found text, primary key (site, mark))")
        except BaseException:
            con.close()
            raise
        return con

    def _with(self, work):
        """What `work` makes of the file. It is only a cache: one that is damaged begins anew."""
        for again in (True, False):
            try:
                with closing(self._open()) as con, con:
                    return work(con)
            except sqlite3.DatabaseError as e:
                if isinstance(e, sqlite3.OperationalError) or not again:
                    raise
                for name in ("", "-wal", "-shm"):
                    self.path.with_name(self.path.name + name).unlink(missing_ok=True)

    def state(self) -> tuple:
        """What changes when they do."""
        out = [METHOD]
        for path in (self.path, self.path.with_name(self.path.name + "-wal")):
            with suppress(OSError):
                seen = path.stat()
                out.append((path.name, seen.st_mtime_ns, seen.st_size))
        return tuple(out)

    def _read(self) -> tuple:
        """What is on file, read once while it is unchanged."""
        def work(con):
            con.execute("begin")  # all of it as it is at one moment, whoever else writes
            before = con.execute("select 1 from sqlite_master where name = 'met'").fetchone()
            return ({(clip, first, last): found for clip, first, last, found in con.execute("select clip, first, last, found from passes")},
                    {(clip, first, last): mark for clip, first, last, mark in con.execute("select clip, first, last, mark from rests")},
                    con.execute("select site, mark, found from days order by rowid desc").fetchall(),
                    con.execute("select one, at, other, there, fit from met where fit is not null").fetchall() if before else None)

        state, key = self.state(), str(self.path)
        with _LOCK:
            kept = _READ.get(key)
            if kept is None or kept[0] != state:
                passes, rests, rows, before = self._with(work) if self.path.is_file() else ({}, {}, (), None)
                days = defaultdict(dict)
                if before is not None:
                    days[""][""] = [[*moments, json.loads(fit), ""] for *moments, fit in before]
                for site, mark, found in rows:
                    days[site][mark] = json.loads(found)
                kept = _READ[key] = (state, passes, rests, dict(days))
        return kept[1:]

    def all(self) -> dict:
        """{(clip, first, last): what was found, as JSON}"""
        return self._read()[0]

    def rests(self) -> dict:
        """What each pass was held against when it was lined up, by `_rests_on`: {(clip, first, last): mark}"""
        return self._read()[1]

    def days(self) -> dict:
        """The fits between frames of two clips that pass over a site on near days, by the site and the state its passes were
        in (`_state_of`), latest first: {site: {mark: [[clip, ms, clip, ms, a move as four numbers or None, what was asked], ...]}}.
        Under no site's name stand those that an earlier version kept by their clips alone."""
        return self._read()[2]

    def add_days(self, site, mark, rows, most=3):
        """Keep how frames of the passes of a site's near days lie on each other, and only the last few times that was done."""
        def work(con):
            con.execute("insert or replace into days values (?, ?, ?)", (site, mark, json.dumps(rows, separators=(",", ":"))))
            con.execute("delete from days where site = ? and rowid not in (select rowid from days where site = ? order by rowid desc limit ?)", (site, site, most))
        self._with(work)

    def add(self, clip, first, last, found, rests=None):
        def work(con):
            con.execute("insert or replace into passes values (?, ?, ?, ?)", (clip, first, last, json.dumps(found, separators=(",", ":"))))
            con.execute("insert or replace into rests values (?, ?, ?, ?)", (clip, first, last, rests))
        self._with(work)

    def let_go(self, sites):
        """Forget what the passes of near days say of each other in every site that is not among these, and what an earlier
        version kept of it, once all of these have it for their passes as they stand."""
        def work(con):
            con.executemany("delete from days where site = ?", [(site,) for site in gone if site])
            for name in ("met", "compared"):
                con.execute(f"drop table if exists {name}")
        gone = self.gone(sites)
        if gone:
            self._with(work)

    def gone(self, sites) -> set:
        """Where fits between near days are on file besides these sites."""
        return set(self.days()) - set(sites)

    def drop(self, clips):
        """Let go of the passes of every clip that is not among these, and of its fits to others."""
        def work(con):
            con.execute("begin immediate")  # nothing is written between what is read here and what is left of it
            for name in ("passes", "rests"):
                con.executemany(f"delete from {name} where clip = ?", [row for row in con.execute(f"select distinct clip from {name}").fetchall() if row[0] not in clips])
            for row, found in con.execute("select rowid, found from days").fetchall():
                fits = json.loads(found)
                left = [fit for fit in fits if fit[0] in clips and fit[2] in clips]
                if fits and not left:
                    con.execute("delete from days where rowid = ?", (row,))
                elif left != fits:
                    con.execute("update days set found = ? where rowid = ?", (json.dumps(left, separators=(",", ":")), row))
            if con.execute("select 1 from sqlite_master where name = 'met'").fetchone():
                pairs = con.execute("select distinct one, other from met").fetchall()
                con.executemany("delete from met where one = ? and other = ?", [pair for pair in pairs if not (pair[0] in clips and pair[1] in clips)])
        if self.path.is_file():
            self._with(work)


_READ, _LOCK = {}, threading.Lock()


# ---------------------------------------------------------------- moves: z becomes a * z + b, in heights

def _then(first, second) -> tuple:
    """One move after another."""
    return second[0] * first[0], second[0] * first[1] + second[1]


def _undone(move) -> tuple:
    return 1 / move[0], -move[1] / move[0]


def _between(one, two, part) -> tuple:
    """The move this far on the way from one to another."""
    return one[0] + part * (two[0] - one[0]), one[1] + part * (two[1] - one[1])


def _off(one, two, aspect) -> float:
    """How far apart two moves put the middle half of a view, in its own heights as they lay it."""
    corners = [complex(x * aspect, y) for x in (0.25, 0.75) for y in (0.25, 0.75)]
    return max(abs((one[0] - two[0]) * z + one[1] - two[1]) for z in corners) / max(1e-6, min(abs(one[0]), abs(two[0])))


# ---------------------------------------------------------------- lining a pass up

def reach(rows, first, last, low, high) -> tuple:
    """How far a pass is followed: outward from `first` and `last`, within `low` and `high`. What the scan took for a cut
    on the way is looked at once the frames are fitted (`_goes_on`)."""
    times = [row[0] for row in rows]
    start, end = bisect.bisect_left(times, low), bisect.bisect_right(times, high) - 1
    return min(first, times[min(start, len(times) - 1)]), max(last, times[max(end, 0)])


def chosen(rows, first, last, stills, sharp=0.0) -> list:
    """The frames of a pass to line up, by their places in `rows`: each still, and the best of each short stretch among
    those that could be stills themselves or are at least this `sharp`, however fast the camera moves."""
    times = [row[0] for row in rows]
    low, high = bisect.bisect_left(times, first), bisect.bisect_right(times, last)
    step = max(STEP_MS, math.ceil((last - first) / LONGEST))
    out, by = {n for n in range(low, high) if times[n] in stills}, {}
    held = {(times[n] - first) // step for n in out}
    for n in range(low, high):
        part = (times[n] - first) // step
        if part not in held and (rows[n][1] or sharp and _focus(rows[n]) >= sharp):
            worth = (sum(rows[n][4:]) * (0.5 + 0.5 * rows[n][2]), -n)
            if part not in by or worth > by[part][0]:
                by[part] = (worth, n)
    return sorted(out | {n for _, n in by.values()})


def _focus(row) -> float:
    """How well focused a frame is, in the measure of its ninths, the middle counting most."""
    return sum(weight * value for weight, value in zip(clip_stills.WEIGHTS, row[4:])) / sum(clip_stills.WEIGHTS)


def walk(count, still, direct, beside, aspect) -> dict:
    """How each of `count` frames lies on one still, {frame: (move, sure, by)}, from the fits that stand: `direct` those of
    frames onto the still, {frame: (move, sure)}, and `beside` those between frames, {(frame, earlier): (move, sure)}.

    Outward from the still, a frame lies where its own fit puts it, unless the ways there through the frames already
    placed agree with each other on another place. Without a fit of its own it lies where the surest of those ways leads.
    Where a run of such frames ends at one with a fit of its own, the difference is spread over the run."""
    placed = {still: ((1 + 0j, 0j), 1.0, STILL)}
    near = defaultdict(list)
    for (late, early), (move, sure) in beside.items():
        near[late].append((early, move, sure))
        near[early].append((late, _undone(move), sure))

    def ways(n):
        return sorted(((_then(move, placed[other][0]), sure * placed[other][1] * (1 - STEP_COSTS), placed[other][2]) for other, move, sure in near[n] if other in placed),
                      key=lambda way: -way[1])

    for order in (range(still + 1, count), range(still - 1, -1, -1)):
        run, last = [], (1 + 0j, 0j)
        for n in order:
            led, own = ways(n), direct.get(n)
            if own and len(led) >= 2:
                against = [way for way in led if _off(way[0], own[0], aspect) > APART]
                if len(against) == len(led) and _off(led[0][0], led[1][0], aspect) <= APART:
                    own = None
            if own:
                if run and led:
                    # What the walk had drifted by the time it met a frame the still bears out.
                    wrong = _then(_undone(led[0][0]), own[0])
                    for k, one in enumerate(run, 1):
                        move, sure, by = placed[one]
                        placed[one] = (_then(move, _between((1 + 0j, 0j), wrong, k / (len(run) + 1))), sure, by)
                placed[n], run = (own[0], own[1], STILL), []
            elif led and led[0][1] > 0.05:
                placed[n] = (led[0][0], round(led[0][1], 3), FRAMES)
                run.append(n)
    return placed


def settled(placed, still, direct, beside, aspect) -> dict:
    """The same frames once all the fits that stand are heard together: each lies where its own fit to the still and those to
    its neighbors are missed least, and a fit that is far off the rest counts for little. A frame whose fits speak against
    its place at least as often as for it has none. A fit to the still says where a frame lies, though it trembles from one
    frame to the next; those between neighbors say how the camera moved, and hardly do."""
    order = sorted(placed)
    at, middle, reach = {n: k for k, n in enumerate(order)}, complex(aspect / 2, 0.5), math.hypot(aspect, 1) / 4
    wide = 2 * (max(BACK) + 1)
    pose = [(placed[n][0][0] * reach, placed[n][0][0] * middle + placed[n][0][1]) for n in order]
    # Each fit is two equations, each a few unknowns with their factors and what they come to, in heights of the still.
    fits = [(DIRECT, [([(2 * at[n], 1)], move[0] * reach), ([(2 * at[n] + 1, 1)], move[0] * middle + move[1])]) for n, (move, _) in direct.items() if n in at and n != still]
    for (late, early), (move, _) in beside.items():
        if late in at and early in at:
            here, there = 2 * at[late], 2 * at[early]
            fits.append((BESIDE * math.sqrt(late - early), [([(here, 1), (there, -move[0])], 0j),
                                                           ([(here + 1, 1), (there + 1, -1), (there, -(move[0] * middle + move[1] - middle) / reach)], 0j)]))
    if not fits:
        return placed
    size, held, own = 2 * len(order), 2 * at[still], {n: (move[0] * reach, move[0] * middle + move[1]) for n, (move, _) in direct.items() if n in at and n != still}
    for turn in range(ROUNDS * (LEANS + 1)):
        if turn and turn % ROUNDS == 0:
            lean = _lean(order, pose, own, still)
            fits = [(width, [(terms, value + sum(factor * lean[k] for k, factor in terms) if len(terms) > 1 else value) for terms, value in both]) for width, both in fits]
        flat = [value for one in pose for value in one]
        rows, to = [[0j] * wide for _ in range(size)], [0j] * size  # the lower band of the equations, the diagonal first
        for k in (held, held + 1):
            rows[k][0], to[k] = 1e9, 1e9 * (reach if k == held else middle)
        for k in range(size):
            rows[k][0] += 1e-6
            to[k] += 1e-6 * flat[k]
        for width, both in fits:
            miss = sum(abs(sum(factor * flat[k] for k, factor in terms) - value) for terms, value in both)
            weight = 1 / (width * (1 + (miss / (3 * width)) ** 2)) ** 2
            for terms, value in both:
                for k, one in terms:
                    to[k] += weight * complex(one).conjugate() * value
                    for m, other in terms:
                        if m <= k:
                            rows[k][k - m] += weight * complex(one).conjugate() * other
        flat = _solved(rows, to, wide)
        pose = list(zip(flat[::2], flat[1::2]))
    moves = {n: (a / reach, p - a / reach * middle) for n, (a, p) in zip(order, pose)}
    says = {n: [0, 0] for n in order}  # how many of its fits speak for a frame's place, and how many against
    for n, (move, _) in direct.items():
        if n in moves:
            says[n][_off(moves[n], move, aspect) > APART] += 1
    for (late, early), (move, _) in beside.items():
        if late in moves and early in moves:
            wrong = _off(moves[late], _then(move, moves[early]), aspect) > APART
            says[late][wrong] += 1
            says[early][wrong] += 1
    out = {still: placed[still]}
    for n in order:
        yes, no = says[n]
        if n != still and not no >= max(1, yes):
            _, sure, by = placed[n]
            out[n] = (moves[n], sure, FRAMES if by == STILL and _off(moves[n], direct[n][0], aspect) > APART else by)
    return out


def _lean(order, pose, own, still) -> list:
    """What the fits between neighbors are all off by in one direction, as it adds up from frame to frame: over a subject
    that is not flat they lean the same way time after time. For each frame, two numbers as `pose` holds them: by how much
    the frames' own fits to the still, those around it before all, miss their places on average. One far off counts for little."""
    miss = [(n, own[n][0] - a, own[n][1] - p) if n in own else (n, 0j, 0j) for n, (a, p) in zip(order, pose) if n in own or n == still]
    out = []
    for n in order:
        total, turn, shift = LEAST_SAID, 0j, 0j
        for m, da, dp in miss:
            weight = math.exp(-abs(m - n) / AROUND) / (1 + ((abs(da) + abs(dp)) / (3 * DIRECT)) ** 2) ** 2
            total, turn, shift = total + weight, turn + weight * da, shift + weight * dp
        out += [turn / total, shift / total]
    return out


def _solved(rows, to, wide) -> list:
    """The unknowns of a banded system of equations, equal to its own conjugate transpose, given by its lower band."""
    size, low = len(to), rows
    for k in range(size):
        for m in range(max(0, k - wide + 1), k + 1):
            total = low[k][k - m] - sum(low[k][k - n] * low[m][m - n].conjugate() for n in range(max(0, k - wide + 1, m - wide + 1), m))
            low[k][k - m] = complex(math.sqrt(max(total.real, 1e-12))) if m == k else total / low[m][0]
    out = list(to)
    for k in range(size):
        out[k] = (out[k] - sum(low[k][k - n] * out[n] for n in range(max(0, k - wide + 1), k))) / low[k][0]
    for k in range(size - 1, -1, -1):
        out[k] = (out[k] - sum(low[n][n - k].conjugate() * out[n] for n in range(k + 1, min(size, k + wide)))) / low[k][0]
    return out


def _claimed(row):
    fit = photo_fits.claim(row)
    return ((complex(*fit["a"]), complex(*fit["b"])), fit["sure"]) if fit and fit["sure"] >= SURE else None


def line_up(path, rows, first, last, stills, best=0.0, sites=None) -> dict:
    """Line one pass up: {"stills": [ms, ...], "aspect", "tried": n, "frames": {still: [[ms, a_re, a_im, b_re, b_im, sure,
    by (`CODES`), how far off the way from the frame before is (`_step`), the places among "views" of those that bear it
    out], ...]}, "views": {still: [[view, a_re, a_im, b_re, b_im], ...]} with how each lay on the still, "among": {still:
    the marks of the views it was held against}, "tiles": {ms: nine focuses}, "fine": {ms: how sharp}}.

    `sites` is what is known of the sites each still is lined up in, as `_around` gives it, by the still's moment."""
    at = chosen(rows, first, last, set(stills), clip_stills.FAINT ** 2 * best)
    times = [rows[n][0] for n in at]
    known = [n for n, ms in enumerate(times) if ms in stills]
    if not known:
        raise CollatorError("The clip has no frame at the moment of its still.")
    cut = [n for n in range(1, len(at)) if any(rows[k][3] for k in range(at[n - 1] + 1, at[n] + 1))]
    out = {"stills": [times[n] for n in known], "tried": len(times), "frames": {}, "views": {}, "among": {}}
    used = set()
    with tempfile.TemporaryDirectory(prefix="collator-pass-") as folder:
        found = visual.line_pass(path, times, known, [n for n in BACK if n < len(times)] or [1], last - first, keep=folder if sites else None)
        aspect, direct, beside = found["aspect"], defaultdict(dict), {}
        for pair in found["pairs"]:
            fit = _claimed(pair["fit"]) if "a" in pair["fit"] else None
            if fit:
                one, other = pair["of"]
                if pair["still"]:
                    direct[other][one] = fit
                else:
                    beside[one, other] = fit
        marks = [Path(folder) / f"{n}.marks" for n in range(len(times))]
        for still in known:
            ms, site = times[still], (sites or {}).get(times[still])
            placed, views = _placed(len(times), still, direct[still], beside, aspect, marks, site)
            for n in cut:
                if not _goes_on(placed, beside, n, aspect):
                    placed = {k: one for k, one in placed.items() if (k < n) == (still < n)}
            steps = {n: _step(placed, beside, n, aspect) for n in placed}
            if site:
                steps.update(_at_the_place(placed, steps, beside, aspect, marks, site))
            named = sorted({held for some in views.values() for held in some})
            out["frames"][str(ms)] = [[times[n], *_flat(move), round(sure, 3), CODES[by], steps[n], [named.index(held) for held in sorted(views[n])] if by == VIEW else None]
                                      for n, (move, sure, by) in sorted(placed.items())]
            out["views"][str(ms)] = [[site["views"][held]["view"], *_flat(site["views"][held]["move"])] for held in named]
            if site:
                out["among"][str(ms)] = site["among"]
            used.update(placed)
    out["aspect"] = round(aspect, 6)
    out["tiles"] = {str(times[n]): rows[at[n]][4:] for n in sorted(used)}
    out["fine"] = {str(times[n]): round(found["sharp"][n], 5) for n in sorted(used)}
    return out


def _flat(move) -> list:
    return [round(v, 6) for v in (move[0].real, move[0].imag, move[1].real, move[1].imag)]


def _placed(count, still, direct, beside, aspect, marks, site) -> tuple:
    """(the frames as `settled` leaves them, {frame: the places in `site` of the views that bear it out} for those placed by one)"""
    said, heard = {}, {}
    for look in range(LOOKS + 1):
        fits = {**{n: (move, sure) for n, (move, sure, _) in said.items()}, **direct}
        placed = settled(walk(count, still, fits, beside, aspect), still, fits, beside, aspect)
        if not site or look == LOOKS or not _hold_against(placed, set(direct) | {still}, aspect, marks, site, heard):
            break
        said = _agreed(heard, aspect)
    placed = {n: (move, sure, VIEW if how == STILL and n in said and n not in direct else how) for n, (move, sure, how) in placed.items()}
    return placed, {n: said[n][2] for n, (_, _, how) in placed.items() if how == VIEW}


def _hold_against(placed, direct, aspect, marks, site, heard) -> bool:
    """Hold the frames without a fit of their own to the still against the site's views near them. What each view says goes
    into `heard`, {(frame, its place among them): (where the frame was thought to lie, None or how sure and its move onto the still)}.
    False where there was nothing new to ask."""
    asked, files, at = [], [], {}
    for n, (move, _, _) in sorted(placed.items()):
        if n in direct or not marks[n].is_file():
            continue
        for view in _nearest(move, aspect, site["views"]):
            if (n, view) in heard and (heard[n, view][1] or _off(heard[n, view][0], move, aspect) <= MOVED):
                continue
            held = site["views"][view]
            guess = _then(move, _undone(held["move"]))
            centre, side = photo_fits._shared(_as_fit(guess), aspect, held["aspect"])
            for path in (marks[n], held["marks"]):
                if path not in at:
                    at[path] = len(files)
                    files.append(path)
            asked.append((n, view, {"of": [at[marks[n]], at[held["marks"]]], "a": [guess[0].real, guess[0].imag], "b": [guess[1].real, guess[1].imag], "centre": centre, "side": side}))
    if not asked:
        return False
    for (n, view, ask), row in zip(asked, visual.fits_near(files, [ask for _, _, ask in asked])):
        says, held = None, site["views"][view]
        if row and "a" in row and photo_fits._borne_out(row):
            move = _then((complex(*row["a"]), complex(*row["b"])), held["move"])
            if _off(move, placed[n][0], aspect) <= BROUGHT:
                says = round(min(0.95, 1 / (1 + math.exp(2.2 - 0.45 * (row["agree"] - 1)))) * held["sure"], 3), move
        heard[n, view] = placed[n][0], says
    return True


def _agreed(heard, aspect) -> dict:
    """{frame: (its move onto the still, how sure, the views that say so)} from what views said. Where two put a frame in
    different places, it is what more of them say than not."""
    by, out = defaultdict(list), {}
    for (n, view), (_, says) in heard.items():
        if says:
            by[n].append((*says, view))
    for n, rows in by.items():
        with_it = {view: sum(_off(move, other, aspect) <= APART for _, other, _ in rows) for _, move, view in rows}
        sure, move, view = max(rows, key=lambda row: (with_it[row[2]], row[0], row[2]))
        if 2 * with_it[view] > len(rows):
            out[n] = (move, sure, [held for _, other, held in rows if _off(move, other, aspect) <= APART])
    return out


def _as_fit(move) -> dict:
    return photo_fits._shaped(*move, False)


def _nearest(move, aspect, views) -> list:
    """The places of the views of each site that share most with a frame lying on the still like this, no more than OF_ONE
    from one photo or clip."""
    rows, out = [], []
    size = math.sqrt(aspect) * abs(move[0])
    for n, held in enumerate(views):
        guess = _then(move, _undone(held["move"]))
        _, side = photo_fits._shared(_as_fit(guess), aspect, held["aspect"])
        shares = (side / min(math.sqrt(held["aspect"]), size / abs(held["move"][0]))) ** 2
        if shares >= OVERLAPS and photo_fits.SCALE[0] <= abs(guess[0]) <= photo_fits.SCALE[1]:
            rows.append((-min(1.0, shares) * math.sqrt(min(abs(guess[0]), 1 / abs(guess[0]))) * held["sure"], held["view"], n))
    for _, view, n in sorted(rows):
        mine = [views[other]["view"] for other in out if views[other]["site"] == views[n]["site"]]
        if len(mine) < VIEWS and sum(view.partition("#")[0] == other.partition("#")[0] for other in mine) < OF_ONE:
            out.append(n)
    return out


def _goes_on(placed, beside, n, aspect) -> bool:
    """Whether a pass goes on past what the scan took for a cut before its nth frame. A hand that crosses the picture, or a
    blur, looks like one; but frames on both sides of it fit each other, and the camera has hardly moved."""
    for late in range(n, n + max(BACK)):
        for more in BACK:
            if late - more < n and (fit := beside.get((late, late - more))) and late in placed and late - more in placed:
                if _off(fit[0], (1 + 0j, 0j), aspect) <= CUT_MOVES and _off(placed[late][0], _then(fit[0], placed[late - more][0]), aspect) <= APART:
                    return True
    return False


def _at_the_place(placed, steps, beside, aspect, marks, site) -> dict:
    """Steps that no fit between whole frames bears out, looked at again near the place alone, the window of each site: {frame: how far off}. Marks
    on a hand that crosses the picture agree as well as those of the subject, and say how the hand moved. Where the place
    itself goes from one frame to the next as the frames were laid, nothing is wrong. Where no marks there say anything, a
    frame with a fit of its own on both sides stands."""
    order, asked = sorted(placed), []
    for (early, late), (n, (middle, side)) in itertools.product(zip(order, order[1:]), enumerate(site["windows"])):
        if (steps[late] or 0) <= STEPS or not (marks[early].is_file() and marks[late].is_file()):
            continue
        here = placed[early][0]
        centre, wide = (middle - here[1]) / here[0], min(1.0, side / abs(here[0]))
        for guess in [_then(placed[late][0], _undone(here)), *([beside[late, early][0]] if (late, early) in beside else [])]:
            asked.append((early, late, n, {"of": [late, early], "a": [guess[0].real, guess[0].imag], "b": [guess[1].real, guess[1].imag], "centre": [centre.real, centre.imag], "side": wide}))
    if not asked:
        return {}
    off = defaultdict(list)
    names = sorted({n for early, late, *_ in asked for n in (early, late)})
    for *_, ask in asked:
        ask["of"] = [names.index(n) for n in ask["of"]]
    for (early, late, n, _), row in zip(asked, visual.fits_near([marks[n] for n in names], [ask for *_, ask in asked])):
        if row and "a" in row and photo_fits._borne_out(row):
            off[early, late, n].append(_off(placed[late][0], _then((complex(*row["a"]), complex(*row["b"])), placed[early][0]), aspect))
    out = {}
    for early, late in {(early, late) for early, late, *_ in asked}:
        if said := [min(off[early, late, n]) for n in range(len(site["windows"])) if (early, late, n) in off]:
            out[late] = round(max(said), 4)
        elif placed[early][2] != FRAMES and placed[late][2] != FRAMES:
            out[late] = None
    return out


def _step(placed, beside, n, aspect):
    """How far off the way from the frame before is, in heights, by the fit that bears it out best among those that lead
    from the frames before this one to it and those after it. None where there is no such fit."""
    off = [_off(placed[late][0], _then(fit[0], placed[late - more][0]), aspect) for more in BACK for late in range(n, n + more)
           if (fit := beside.get((late, late - more))) and late in placed and late - more in placed]
    return round(min(off), 4) if off else None


# ---------------------------------------------------------------- the passes of a site

def _tracks(ws, metas) -> dict:
    return {sid: found["tracks"] for sid, found in clip_stills.on_file(ws, metas).items()}


def _asked(ws, sites, metas=None) -> dict:
    """The passes that these sites are shown from: {(clip's bytes, first, last): (source, the stills to line it
    up through, those of them the sites have with the sites of each, the bounds to follow it to)}. A clip whose
    frames nobody has looked through has none."""
    held = defaultdict(lambda: defaultdict(list))
    for site in sites:
        for row in site["views"]:
            if row["kind"] == "still" and _lies(row):
                held[row["source"]][row["at_ms"]].append(site)
    metas = {sid: (metas or {}).get(sid) or sources.load_meta(ws, sid) for sid in held}
    metas = {sid: meta for sid, meta in metas.items() if photo_looks.open_to(ws, meta)}
    out = {}
    for sid, tracks in _tracks(ws, metas).items():
        some = [(track, here) for track in tracks if (here := {at: some for at, some in held[sid].items() if track["from_ms"] <= at <= track["to_ms"]})]
        for n, (track, here) in enumerate(some):
            stills = set(here) | {still["at_ms"] for still in track["stills"][:photo_sites.STILLS]}
            low, high = track["from_ms"] - ON_MS, track["to_ms"] + ON_MS
            if n:
                low = max(low, some[n - 1][0]["to_ms"] - OVER_MS)
            if n + 1 < len(some):
                high = min(high, some[n + 1][0]["from_ms"] + OVER_MS)
            out[metas[sid]["sha256"], track["from_ms"], track["to_ms"]] = (sid, stills, here, (low, high))
    return out


def _on_file(found, here) -> bool:
    """Whether what is kept of a pass serves these stills. Once a site has twice the views its frames were held against,
    or others altogether, they are held against them anew."""
    if found is None or not set(here) <= set(found["stills"]):
        return False
    for at, some in here.items():
        then = set(found["among"].get(str(at), ()))
        if any(2 * len(now & then) < len(now) for now in map(_among, some)):
            return False
    return True


def _among(site) -> set:
    return {hashlib.sha256(row["view"].encode()).hexdigest()[:8] for row in site["views"] if _lies(row)}


def _lies(row) -> bool:
    """Whether a view is lined up in a way that frames can be: a person may have laid it mirrored."""
    return bool(row["fit"]) and not row["fit"]["mirror"]


def _asks(ws, store, site, metas, asked=None) -> list:
    """The views of a site that a frame can be held against, by name: [(the view, the file of its marks)]. Those who
    share `asked`, {id of a site: this}, are told the same, whatever is read in between."""
    if asked is not None:
        if id(site) not in asked:
            asked[id(site)] = _asks(ws, store, site, metas)
        return asked[id(site)]
    out = []
    for row in site["views"]:
        if _lies(row) and row["fit"]["sure"] >= SURE:
            sid = row["source"]
            if sid not in metas:
                metas[sid] = sources.load_meta(ws, sid)
            marks = store.marks_path(photo_fits.pixels(row["view"], metas))
            if marks.is_file():
                out.append((row, marks))
    return out


def _rests_on(ws, store, sid, how, metas, sites, asked=None) -> str:
    """What lining up a pass rests on besides its clip, as one name: how far it is followed, its stills, and for each that a
    site has, where that and the views it is held against lie, how sure each is, and the window, in the order they are
    taken. `sites` keeps what was worked out of each site for the next pass."""
    stills, here, bounds = how

    def of(site):
        if id(site) not in sites:
            held = [[row["view"], *_laid(row), row["fit"]["sure"], row["fit"]["aspects"][0]] for row, _ in _asks(ws, store, site, metas, asked)]
            lies = {row["view"]: _laid(row) for row in site["views"] if _lies(row)}
            sites[id(site)] = hashlib.sha256(repr([_square(site)[0], held]).encode()).hexdigest(), lies, site
        return sites[id(site)]

    rows = [[at, [[name, *lies[view_key(sid, at)]] for name, lies, _ in map(of, some)]] for at, some in sorted(here.items())]
    return hashlib.sha256(repr([METHOD, MARKS, sorted(stills), list(bounds), rows]).encode()).hexdigest()[:32]


def _around(ws, store, sites, view, metas, asked=None) -> dict:
    """What a pass is held against: the views of each site of the still it is lined up through, as they lie on that,
    {"views": [{"move", "sure", "aspect", "marks": file, "view", "site": the site's place among these}], "windows":
    [(its middle, its side)] in heights of the still, "among"}."""
    views, windows = [], []
    for n, site in enumerate(sites):
        square, _ = _square(site)
        onto = _undone(next(_laid(row) for row in site["views"] if row["view"] == view and _lies(row)))
        for row, marks in _asks(ws, store, site, metas, asked):
            views.append({"view": row["view"], "site": n, "move": _then(_laid(row), onto), "sure": row["fit"]["sure"], "aspect": row["fit"]["aspects"][0], "marks": marks})
        middle = complex(square[0] + square[2] / 2, square[1] + square[2] / 2)
        windows.append((onto[0] * middle + onto[1], abs(onto[0]) * square[2]))
    return {"views": views, "windows": windows, "among": sorted(set().union(*map(_among, sites)))}


def _laid(row) -> tuple:
    return complex(*row["fit"]["a"]), complex(*row["fit"]["b"])


def _passes(ws, site, store) -> tuple:
    """(what is on file of the passes of a site, [(source, first, last, found)], how many wait). One that waits is shown as
    it was lined up before, where it was lined up through the same stills."""
    kept, out, waits = store.all(), [], 0
    for (clip, first, last), (sid, _, here, _) in _asked(ws, [site]).items():
        text = kept.get((clip, first, last))
        found = json.loads(text) if text else None
        if found and set(here) <= set(found["stills"]):
            out.append((sid, first, last, found))
        waits += not _on_file(found, here)
    return out, waits


def _rows_of(passes, laid, square, others=None) -> list:
    """The lined-up frames of one clip as rows of a site, from all its passes there. `laid` is where the site lays their
    stills, {ms: (move, sure)}. Between two stills a frame passes evenly from the one's place for it to the other's; where
    they say different places, each speaks for the frames nearer to it, and a None stands between. So it does where the
    way from one frame to the next is not what the fit between the two says. `others` is where the site lays all its views:
    one that bore a frame out does so while it still lies on the still as it did. A frame that could not be read when the
    pass was lined up has no row."""
    left, top, side = square
    centre, tracks, tiles = complex(left + side / 2, top + side / 2), {}, {}
    for found in passes:
        fine = found.get("fine", {})
        tiles.update({int(at): (focus, found["best"] or 1.0) for at, focus in found["tiles"].items() if fine.get(at, 0) >= 0})
        for still, rows in found["frames"].items():
            if int(still) in laid:
                tracks[int(still)] = ([row[0] for row in rows], rows, _bearing(found["views"].get(still, ()), laid[int(still)][0], others or {}))
    aspect, out, last = passes[0]["aspect"], [], None
    for at in sorted(tiles):
        said = {still: here for still, (times, rows, bearing) in tracks.items() if (here := _says(times, rows, at, laid[still], bearing))}
        if not said:
            continue
        before, after = max((still for still in said if still <= at), default=None), min((still for still in said if still > at), default=None)
        one = before if after is None or before is not None and at - before <= after - at else after
        two = after if one == before else before
        move, sure, by, _, step = said[one]
        if two is not None:
            if _off(move, said[two][0], aspect) > PARTED:
                two = None
            else:
                near, far = ((abs(at - other) + 1) * said[still][3] * (GUESSED if said[still][2] == FRAMES else 1) for still, other in ((one, two), (two, one)))
                move, sure, by = _between(move, said[two][0], far / (near + far)), max(sure, said[two][1]), min((by, said[two][2]), key=(STILL, VIEW, FRAMES).index)
        if last is not None and one != last and _off(said[one][0], said[last][0] if last in said else said[one][0], aspect) > PARTED:
            out.append(None)
        elif step is not None and step > JUMPS * side and out:
            out.append(None)
        last = one
        covers = photo_sites._covers({"a": [move[0].real, move[0].imag], "b": [move[1].real, move[1].imag]}, aspect, square)
        inside, (focus, best) = _undone(move), tiles[at]
        out.append([at, *(round(v, 6) for v in (move[0].real, move[0].imag, move[1].real, move[1].imag)), round(sure, 3), by,
                    round(min(1.0, _focus_at(focus, inside[0] * centre + inside[1], abs(inside[0]) * side / 2, aspect) / best), 3), round(covers, 3)])
    return out


def _bearing(views, laid, others) -> set:
    """The places among `views` of those that still lie on a still laid like this as they did when the pass was lined up."""
    return {n for n, (view, *move) in enumerate(views) if view in others and _off(_then(_move([0, *move]), laid), others[view], 1.0) <= APART}


def _followed(rows) -> list:
    """The same without the frames farther than HOLDS_MS from any that a picture other than its neighbors bears out. A None
    stands where some were."""
    out = []
    for part in _parts(rows):
        sure = [row[AT] for row in part if row[BY] != FRAMES]
        for row in part:
            n = bisect.bisect_left(sure, row[AT])
            if any(abs(row[AT] - at) <= HOLDS_MS for at in sure[max(0, n - 1):n + 1]):
                out.append(row)
            elif out and out[-1] is not None:
                out.append(None)
        out.append(None)
    return out


def _parts(rows) -> list:
    out = [[]]
    for row in rows:
        if row is None:
            out.append([])
        else:
            out[-1].append(row)
    return [part for part in out if part]


def _says(times, rows, at, laid, bearing=()):
    """Where one still puts a frame in the site, how surely, what bears it out, how much that counts beside
    what the next still says, which is less toward the end of what this one reaches, and how far off the step to it is."""
    if not times[0] <= at <= times[-1]:
        return None
    n = bisect.bisect_left(times, at)
    row, part = rows[n], 0.0
    if times[n] != at:
        if times[n] - times[n - 1] > GAP_MS:
            return None
        part = (times[n] - at) / (times[n] - times[n - 1])
    move = _between(_move(row), _move(rows[n - 1]), part) if part else _move(row)
    fade = min(1.0, (min(at - times[0], times[-1] - at) + 1) / FADE_MS)
    by = FRAMES
    if not part:
        by = STILL if row[6] == CODES[STILL] else VIEW if row[6] == CODES[VIEW] and not bearing.isdisjoint(row[8]) else FRAMES
    return _then(move, laid[0]), row[5] * laid[1], by, fade, None if part or row[7] is None else row[7] * abs(laid[0][0])


def _focus_at(tiles, z, much, aspect) -> float:
    """The focus of the part of a frame within `much` of a point, both in heights, from its ninths."""
    total = weight = 0.0
    for n, value in enumerate(tiles):
        left, top = aspect * (n % 3) / 3, (n // 3) / 3
        across = min(z.real + much, left + aspect / 3) - max(z.real - much, left)
        down = min(z.imag + much, top + 1 / 3) - max(z.imag - much, top)
        if across > 0 and down > 0:
            total, weight = total + across * down * value, weight + across * down
    return total / weight if weight else 0.0


def _move(row) -> tuple:
    return complex(row[1], row[2]), complex(row[3], row[4])


def _middle(row, aspect) -> complex:
    """The point of the anchor in the middle of a frame."""
    a, b = _move(row)
    return a * complex(aspect / 2, 0.5) + b


def _runs(rows) -> list:
    """The stretches of these frames that show enough of the window with no gap in them."""
    out, last = [], None
    for row in rows:
        if row is None or row[COVERS] < SHOWS:
            last = None
            continue
        if last is not None and row[AT] - last <= GAP_MS:
            out[-1].append(row)
        else:
            out.append([row])
        last = row[AT]
    return out


def _square(site) -> tuple:
    """(the close window as a left, a top, and a side in heights of the anchor, the anchor's width over its height)"""
    aspect = next((row["fit"]["aspects"][1] for row in site["views"] if row["fit"]), 1.0)
    return photo_fits.squared(site["window"][photo_sites.CLOSE], aspect), aspect


def _reach(points, side) -> float:
    """How far a set of points spreads, in windows."""
    xs, ys = [z.real for z in points], [z.imag for z in points]
    return math.hypot(max(xs) - min(xs), max(ys) - min(ys)) / side if points else 0.0


def of(ws, site):
    """The passes over a site's place by day, as the reader it was worked out for may see them (`site` is one of
    photo_sites.index's), or None where no still of a clip is lined up in it:

        {"ready": True, "waits": 0,       # passes still to be lined up
         "held": {"stretches": 0, "ms": 0},                 # what was lined up and is not shown, with no still to bear it out
         "days": [{"day": "2026-05-03", "passes": [{
             "id": "src-…#frame:12340",   # the first still of its own
             "source": "src-…", "day", "when",          # when the clip began
             "from_ms": 11200, "to_ms": 16467,          # every moment between has a place
             "stills": ["src-…#frame:12340"],
             "frames": [[at_ms, a_re, a_im, b_re, b_im, sure, by, sharp, covers], ...],
             "aspects": [1.7778, 0.75],                 # the frame's width over its height, and the anchor's
             "height": 720,                             # of the clip's picture, in pixels
             "fine": [0.081, ...],                      # how sharp each of "frames" is, in one measure for all clips
             "worth": 0.71, "travel": 0.83}]}]}         # the best pass first; how far it moves over the place, in windows

    A pass holds a still of its own that the site has lined up, and begins and ends with a frame that a picture bears out.

    `by` says what bears a frame out: its fit to a still of its own pass ("still"), one to another view that the site has
    lined up there ("view"), or only the frames beside it ("frames"), which no more than HOLDS_MS from one of the others."""
    lined = {row["view"]: row for row in site["views"] if row["kind"] == "still" and _lies(row)}
    if not lined:
        return None
    passes, waits = _passes(ws, site, Kept(ws))
    square, wide = _square(site)
    others = {row["view"]: _laid(row) for row in site["views"] if _lies(row)}
    side, days, clips, back = square[2], defaultdict(list), defaultdict(list), []
    for sid, first, last, found in passes:
        clips[sid].append((first, last, found))
    for sid, held in sorted(clips.items()):
        laid = {row["at_ms"]: ((complex(*row["fit"]["a"]), complex(*row["fit"]["b"])), row["fit"]["sure"]) for row in lined.values()
                if row["source"] == sid and any(str(row["at_ms"]) in found["frames"] for _, _, found in held)}
        if not laid:
            continue
        fine = {int(at): value for _, _, found in held for at, value in found["fine"].items() if value >= 0}
        row, aspect = next(row for row in lined.values() if row["source"] == sid), held[0][2]["aspect"]
        for run in _runs(_followed(_rows_of([found for _, _, found in sorted(held, key=lambda one: one[0])], laid, square, others))):
            if len(run) < 2:
                continue
            run, inside, left = _borne_out(run, laid)
            back += left
            if not run:
                continue
            lasts, worth = min(1.0, (run[-1][AT] - run[0][AT]) / 2000), sum(_worth_of(one) for one in run) / len(run)
            days[row["day"]].append({"id": view_key(sid, inside[0]), "source": sid, "day": row["day"], "when": row["when"],
                                     "from_ms": run[0][AT], "to_ms": run[-1][AT], "stills": [view_key(sid, at) for at in inside], "frames": run, "aspects": [aspect, wide],
                                     "height": held[0][2]["height"], "worth": round(worth * (0.3 + 0.7 * lasts), 3),
                                     "fine": [fine[one[AT]] for one in run],
                                     "travel": round(_reach([_middle(one, aspect) for one in run], side), 3)})
    return {"ready": not waits, "waits": waits, "held": {"stretches": len(back), "ms": sum(back)},
            "days": [{"day": day, "passes": sorted(days[day], key=lambda one: (-one["worth"], one["id"]))} for day in sorted(days, key=lambda day: (day is None, day or ""))]}


def _borne_out(run, laid) -> tuple:
    """(the run from its first frame that a still or another view bears out to its last, the stills among those, how long
    each stretch is that this leaves out). There is nothing of a run that holds no still, or a single such frame."""
    borne = [n for n, row in enumerate(run) if row[BY] != FRAMES]
    first, last = (borne[0], borne[-1]) if borne else (0, 0)
    inside = [at for at in sorted(laid) if run[first][AT] <= at <= run[last][AT]]
    if first == last or not inside:
        return [], [], [run[-1][AT] - run[0][AT]]
    return run[first:last + 1], inside, [ms for ms in (run[first][AT] - run[0][AT], run[-1][AT] - run[last][AT]) if ms]


def _worth_of(row) -> float:
    return row[SURELY] * min(1.0, row[COVERS]) * (0.25 + 0.75 * row[SHARP])


def place(one, at_ms):
    """How the picture of a pass at a moment lies on the site's anchor, in the shape of a site view's fit, or None outside
    the pass. Between two lined-up frames it lies between their places."""
    rows = one["frames"]
    if not rows or not rows[0][AT] <= at_ms <= rows[-1][AT]:
        return None
    n = bisect.bisect_left([row[AT] for row in rows], at_ms)
    if rows[n][AT] == at_ms:
        (a, b), sure = _move(rows[n]), rows[n][SURELY]
    else:
        low, high = rows[n - 1], rows[n]
        a, b = _between(_move(low), _move(high), (at_ms - low[AT]) / (high[AT] - low[AT]))
        sure = min(low[SURELY], high[SURELY])
    return photo_fits._shaped(a, b, False, sure=sure, points=0, by_chance=0.0, basis="frames", aspects=list(one["aspects"]))


def moments(ws, one) -> list:
    """The time of every frame the clip holds from the start of a pass to its end."""
    meta = sources.load_meta(ws, one["source"])
    times = [row[0] for row in clip_stills.frames(ws, one["source"], meta)["rows"]]
    return times[bisect.bisect_left(times, one["from_ms"]):bisect.bisect_right(times, one["to_ms"])]


# ---------------------------------------------------------------- a day's best frames

def best(ws, site, day, most=5, *, clips=None, tried=()) -> list:
    """The best frames of a day's passes over a place, none within BEST_APART_MS of another of its pass. The still that the
    site itself shows for the day comes first, then the others, best first. For a missing day, only the named `clips`
    and frames not yet `tried` may compete for those places. Each is a view as the site's own are, with

        "straight"   how near the middle of the picture the place lies, where a lens and a curved subject turn it away least
        "pixels"     how many of the frame's own lie across the close window
        "worth"      what ranks frames of one day
        "own"        whether it is the site's own still for the day
        "plainer"    whether it shows the place more sharply than that one, and no less well in any other way
        "after"      the photo that the site has lined up for the day, which stands before every frame, or None"""
    found = of(ws, site)
    square, _ = _square(site)
    centre, side = complex(square[0] + square[2] / 2, square[1] + square[2] / 2), square[2]
    rows, passes = [], next((held["passes"] for held in found["days"] if held["day"] == day), ()) if found else ()

    def eligible(one, row):
        return (row[BY] != FRAMES and (clips is None or one["source"] in clips)
                and (not tried or view_key(one["source"], row[AT]) not in tried))

    clearest = max((fine for one in passes for row, fine in zip(one["frames"], one["fine"]) if eligible(one, row)), default=0.0) or 1.0
    shown = next((row for row in site["views"] if row["day"] == day and row["best_of_day"]), None)
    photo = next((row["view"] for row in sorted(site["views"], key=lambda row: (not row["best_of_day"], row["view"])) if row["day"] == day and row["fit"] and row["kind"] != "still"), None)
    for one in passes:
        aspect = one["aspects"][0]
        for row, fine in zip(one["frames"], one["fine"]):
            if not eligible(one, row):
                continue
            a, b = _undone(_move(row))
            off = abs(a * centre + b - complex(aspect / 2, 0.5)) / (math.hypot(aspect, 1) / 2)
            straight, pixels, sharp = max(0.0, 1 - off), abs(a) * side * one["height"], math.sqrt(row[SHARP] * fine / clearest)
            worth = row[SURELY] * row[COVERS] * (0.15 + 0.85 * sharp) * (0.6 + 0.4 * straight) * min(1.0, 0.4 + 0.6 * pixels / photo_sites.FINE)
            rows.append({"view": view_key(one["source"], row[AT]), "source": one["source"], "at_ms": row[AT], "kind": "still", "day": day, "when": one["when"],
                         "fit": place(one, row[AT]), "covers": row[COVERS], "sharp": row[SHARP], "sure": row[SURELY], "straight": round(straight, 3),
                         "pixels": round(pixels), "worth": round(worth, 3), "fine": round(fine, 5)})
    rows.sort(key=lambda row: (-row["worth"], row["view"]))
    own = next((row for row in rows if shown and row["view"] == shown["view"]), None)
    out = []
    for row in [own, *rows] if own else rows:
        if len(out) == most:
            break
        if all(row["source"] != other["source"] or abs(row["at_ms"] - other["at_ms"]) >= BEST_APART_MS for other in out):
            out.append({**row, "own": row is own, "plainer": bool(own) and not photo and _plainer(row, own), "after": photo})
    return out


def _plainer(row, own) -> bool:
    return (row["fine"] > own["fine"] and row["fine"] >= PLAINER * own["fine"] and row["sure"] >= own["sure"]
            and all(row[key] >= much * own[key] for key, much in (("sharp", 1), ("covers", 0.98), ("pixels", 0.95), ("straight", 0.9))))


# ---------------------------------------------------------------- two days side by side

def _paced(one) -> list:
    """A pass at an even pace: [(ms, the point of the anchor in the middle of the picture, how many heights of the anchor
    the picture is high, whether anything but its neighbors bears out a frame beside the moment)]."""
    first, last = one["from_ms"], one["to_ms"]
    count = max(2, min(MOST_GRID, 1 + round((last - first) / GRID_MS)))
    out, aspect, n, rows = [], one["aspects"][0], 0, one["frames"]
    for k in range(count):
        at = first + (last - first) * k / (count - 1)
        while n < len(rows) - 2 and rows[n + 1][AT] <= at:
            n += 1
        part = min(1.0, max(0.0, (at - rows[n][AT]) / (rows[n + 1][AT] - rows[n][AT])))
        a, b = _between(_move(rows[n]), _move(rows[n + 1]), part)
        borne = (part < 1 and rows[n][BY] != FRAMES) or (part > 0 and rows[n + 1][BY] != FRAMES)
        out.append((at, a * complex(aspect / 2, 0.5) + b, abs(a), borne))
    return out


def _spot_gap(one, two) -> float:
    """How far from showing the same spot two moments are: 0 for the same, 1 where they are NEAR apart."""
    closer = min(one[2], two[2])
    return math.hypot(abs(one[1] - two[1]) / closer, 0.5 * math.log(one[2] / two[2])) / NEAR


def _travel_together(one, two):
    """The longest stretch over which two paced passes go over the same spots in step, both onward: (score, [(place in
    one, place in two)]), the second taking from a third of the first's pace to three times it."""
    steps = ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1))
    wide, score, way = len(two), [], []
    top = (0.0, None)
    for i, here in enumerate(one):
        score.append([0.0] * wide)
        way.append([None] * wide)
        for j, there in enumerate(two):
            alike = 1 - _spot_gap(here, there)
            if alike < -1:
                continue
            most, come = 0.0, None
            for di, dj in steps:
                if i >= di and j >= dj and score[i - di][j - dj] - 0.1 * (di + dj - 2) > most:
                    most, come = score[i - di][j - dj] - 0.1 * (di + dj - 2), (i - di, j - dj)
            score[i][j] = max(0.0, most + alike)
            way[i][j] = come if most > 0 else None
            if score[i][j] > top[0]:
                top = (score[i][j], (i, j))
    path, at = [], top[1]
    while at is not None and score[at[0]][at[1]] > 0:
        path.append(at)
        at = way[at[0]][at[1]]
    return top[0], _trimmed(path[::-1], one, two)


def _trimmed(path, one, two) -> list:
    """The path without its ends where the two are still on their way to each other, or part again."""
    gaps = [_spot_gap(one[i], two[j]) for i, j in path]
    most = max(0.4, 1.5 * sorted(gaps)[len(gaps) // 2]) if gaps else 0
    fit = [n for n, gap in enumerate(gaps) if gap <= most]
    return path[fit[0]:fit[-1] + 1] if fit else []


def _borne_part(path, here, ordered) -> tuple:
    """(the path from the first of its moments that both passes bear out to the last, the share of those between that are)"""
    both = [here[i][3] and ordered[j][3] for i, j in path]
    if not any(both):
        return [], 0.0
    first, last = both.index(True), len(both) - both[::-1].index(True)
    return path[first:last], sum(both[first:last]) / (last - first)


def _paired(one, two, side, met=()) -> dict:
    """How the second of two passes goes with the first. `met` are frames of the two fitted to each other: more that say
    another place than this one, and the two do not go together."""
    here, there = _paced(one), _paced(two)
    found = []
    for way in (1, -1):
        ordered = there if way == 1 else there[::-1]
        score, path = _travel_together(here, ordered)
        path, share = _borne_part(path, here, ordered)
        if len(path) < 3 or share < BORNE:
            continue
        matched = [(here[i], ordered[j]) for i, j in path]
        if any(abs(matched[-1][k][0] - matched[0][k][0]) < LEAST_MS for k in (0, 1)):
            continue
        left, right = zip(*((p[1], q[1]) for p, q in matched))
        goes = min(_reach(left, side), _reach(right, side))
        if goes < GOES_ON or sorted(abs(p - q) for p, q in zip(left, right))[len(path) // 2] > side:
            continue
        # Two passes can stay close while crossing. Their movements about their respective middles must agree too.
        a, b = sum(left) / len(path), sum(right) / len(path)
        motion = sum((p - a) * (q - b).conjugate() for p, q in zip(left, right))
        if motion.real > 0.5 * abs(motion) + 1e-12 * side ** 2:
            found.append((score, way, matched, goes, share))
    pair = {"first": one["id"], "second": two["id"], "way": 0, "moments": [], "from_ms": one["from_ms"], "to_ms": one["to_ms"],
            "other_from_ms": two["from_ms"], "other_to_ms": two["to_ms"], "apart": None, "travel": 0.0, "met": 0}
    held = min(one["worth"], two["worth"])
    way, most = 0, max(found, key=lambda row: (row[0], row[1]), default=None)
    if most:
        _, way, path, goes, share = most
        moved = _evened(path, way)
        low, high = sorted((moved[0][1], moved[-1][1]))
        said = [off <= MET for at, other, off in met if moved[0][0] <= at <= moved[-1][0] and low <= other <= high]
        if 2 * sum(said) < len(said):
            way = 0
    if not way:
        return {**pair, "worth": round(0.25 * held, 3)}
    apart = sorted(abs(p[1] - q[1]) / side for p, q in path)[len(path) // 2]
    lasts = min(1.0, (moved[-1][0] - moved[0][0]) / 3000)
    return {**pair, "way": way, "moments": moved, "from_ms": moved[0][0], "to_ms": moved[-1][0], "other_from_ms": moved[0][1], "other_to_ms": moved[-1][1],
            "apart": round(apart, 3), "travel": round(goes, 3), "met": sum(said),
            "worth": round(held * (0.4 + 0.6 * lasts * min(1.0, goes)) * (1.0 if any(said) else share), 3)}


def _evened(path, way) -> list:
    """The moments of two passes that show the same spot, the second's evened over its neighbors so that its pace does not
    jump, and never turning back."""
    first, second = [p[0] for p, _ in path], [q[0] for _, q in path]
    out = []
    for n, at in enumerate(first):
        reach = min(2, n, len(path) - 1 - n)
        some = second[n - reach:n + reach + 1]
        other = round(sum(some) / len(some))
        if not out or (round(at) > out[-1][0] and way * (other - out[-1][1]) > 0):
            out.append([round(at), other])
    return out


def duration(pair) -> int:
    """Shared travel in the first pass, to the nearest tenth of a second as shown on the page, in milliseconds."""
    times = pair["moments"]
    return round(times[-1][0] - times[0][0], -2) if pair["way"] and len(times) > 1 else 0


def _preference(pair) -> tuple:
    """A short but strong fit must not hide the longer pair the player would choose."""
    return min(ENOUGH_MS, duration(pair)), pair["worth"], pair["second"]


def together(ws, site, day, other, met=None) -> list:
    """How the passes of two days over a place go together, best first. Every pass of `day` is there with the one of `other`
    that goes with it best:

        [{"first": pass id, "second": pass id,
          "way": 1 | -1 | 0,                     # the second travels the same way, or has to play backward, or neither
          "moments": [[at_ms, other_ms], ...],   # both show the same spot; none where "way" is 0
          "from_ms", "to_ms", "other_from_ms", "other_to_ms",     # the stretch of each to play, the second's from where it starts
          "apart": 0.06,                         # the median distance between the middles of the two pictures, in windows
          "travel": 0.92,                        # how far they go together, in windows
          "met": 3,                              # frames of the one fitted to frames of the other that say so
          "worth": 0.64}]

    `met` is what the frames of the two say of each other, else what is on file."""
    found = of(ws, site) or {"days": []}
    by = {held["day"]: held["passes"] for held in found["days"]}
    square, _ = _square(site)
    out, reserve = [], []
    met = _met(ws, site) if met is None else met
    for one in by.get(day, ()):
        rows = [_paired(one, two, square[2], _said_of(one, two, met, square)) for two in by.get(other, ()) if two["id"] != one["id"]]
        if rows:
            out.append(max(rows, key=lambda row: (row["way"] != 0, row["worth"], row["second"])))
            reserve.append(max(rows, key=_preference))
    # A second choice can rescue a short pair of days, but must not displace a strong match that already lasts.
    if not any(duration(pair) >= ENOUGH_MS for pair in out):
        out = reserve
    return sorted(out, key=lambda row: (row["way"] == 0, -row["worth"], row["first"]))


def _said_of(one, two, met, square) -> list:
    """[(ms of the first, ms of the second, how far apart a fit between those two frames and their places put the middle of
    the window, in windows)]"""
    middle, out = complex(square[0] + square[2] / 2, square[1] + square[2] / 2), []
    for at, other, fit in met.get((one["source"], two["source"]), ()):
        here, there = place(one, at), place(two, other)
        if here and there:
            onto = _then(_undone((complex(*here["a"]), complex(*here["b"]))), _then(fit, (complex(*there["a"]), complex(*there["b"]))))
            out.append((at, other, abs(onto[0] * middle + onto[1] - middle) / square[2]))
    return out


def _met(ws, site, state=None) -> dict:
    """The fits on file between frames of two clips of a site: {(source, source): [(ms, ms, the move of the first onto the
    second)]}. A fit says how two frames lie on each other, in whichever site it was asked for, so all the sites speak here
    (`_speaking`). Where two of them asked for the same two frames, the site's own fit stands, else that of the first by
    name: each was looked for near its own site's place. A frame that could not be fitted there says nothing."""
    clips = {}
    for row in site["views"]:
        if row["kind"] == "still" and row["fit"] and row["source"] not in clips:
            clips[row["source"]] = sources.load_meta(ws, row["source"])["sha256"]
    of, out, seen = {sha: sid for sid, sha in clips.items()}, defaultdict(list), set()
    for rows in _speaking(ws, site, state or _state_of(ws, site)):
        for first, at, second, other, move, _ in rows:
            both = frozenset(((first, at), (second, other)))
            if move and first in of and second in of and both not in seen:
                seen.add(both)
                fit = _move([0, *move])
                out[of[first], of[second]].append((at, other, fit))
                out[of[second], of[first]].append((other, at, _undone(fit)))
    return {pair: sorted(rows, key=lambda row: row[:2]) for pair, rows in out.items()}


def _speaking(ws, site, state) -> list:
    """The fits that count for a site, a list for each site that asked for them: its own first, then every other site's by
    name, each as that site stands now. Only while some site's passes are still to be fitted to each other as they stand
    does what is kept of an earlier state speak after those, so that nothing said of two days is lost meanwhile."""
    days = Kept(ws).days()
    if not days:
        return []
    states, near = _states(ws)
    own = days.get(site["id"], {}).get(state)
    names = sorted(states, key=lambda name: (name != site["id"], name))
    now = {name: days[name][states[name]] for name in names if states[name] in days.get(name, ())}
    out = [*([own] if own is not None else []), *now.values()]
    if any(name not in now for name in near):
        out += [next(iter(days[name].values())) for name in sorted(days, key=lambda name: (name != site["id"], not name, name)) if name not in now]
    return out


_STATES = {}  # by the workspace's cache: the sites, what was on file of their passes, and what `_states` said


def _states(ws) -> tuple:
    """({site: its state now} of all that a reader is shown, those of them that have passes of near days)"""
    sites, on_file = photo_sites.all_shown(ws), Kept(ws).state()
    kept = _STATES.get(str(ws.cache_dir))
    if not kept or kept[0] is not sites or kept[1] != on_file:
        kept = _STATES[str(ws.cache_dir)] = sites, on_file, ({site["id"]: _state_of(ws, site) for site in sites}, {site["id"] for site in sites if _near(site)})
    return kept[2]


def other_at(pair, at_ms):
    """The second pass's moment for one of the first's, or None outside the stretch they share."""
    rows = pair["moments"]
    if not rows or not rows[0][0] <= at_ms <= rows[-1][0]:
        return None
    n = bisect.bisect_left([row[0] for row in rows], at_ms)
    if rows[n][0] == at_ms:
        return rows[n][1]
    (a, x), (b, y) = rows[n - 1], rows[n]
    return round(x + (y - x) * (at_ms - a) / (b - a))


# ---------------------------------------------------------------- the work

def _name(clip, first, last) -> str:
    return "pass-" + hashlib.sha256(f"{clip}@{first}-{last}".encode()).hexdigest()[:16]


def _due(ws, sites) -> list:
    """The passes of these sites still to be lined up: [(key, source)]"""
    kept, out = Kept(ws).all(), []
    for key, (sid, _, here, _) in _asked(ws, sites).items():
        text = kept.get(key)
        if not _on_file(json.loads(text) if text else None, here):
            out.append((key, sid))
    return sorted(out, key=lambda row: (row[1], row[0][1]))


def _outdated(ws, every, sites, due) -> list:
    """The passes of these sites that would be lined up otherwise now, without those that are `due` as it is: [(key,
    source, how, what it rests on)]. `every` is what `_asked` says of all the sites their stills lie in."""
    store, due, metas, seen, out = Kept(ws), {key for key, _ in due}, {}, {}, []
    marks, rests = photo_fits.Kept(ws), store.rests()
    for key in _asked(ws, sites):
        if key not in due:
            sid, *how = every[key]
            mark = _rests_on(ws, marks, sid, how, metas, seen)
            if rests.get(key) != mark:
                out.append((key, sid, tuple(how), mark))
    return sorted(out, key=lambda row: (row[1], row[0][1]))


def _every(ws, sites) -> dict:
    """What `_asked` says of these sites' passes and of all others', so that each is for all the sites its stills lie in."""
    return _asked(ws, {site["id"]: site for site in (*photo_sites.index(ws)["sites"], *sites)}.values())


def _todo(ws, sites, again=False) -> list:
    """The same with how: [(key, source, (stills, sites, bounds))]. Each is for all the sites its stills lie in, so that
    what is made for one serves the others. With `again`, those that serve and are outdated come after them."""
    due = _due(ws, sites)
    if not due and not again:
        return []
    every = _every(ws, sites)
    return [(key, sid, every[key][1:]) for key, sid in due] + ([row[:3] for row in _outdated(ws, every, sites, due)] if again else [])


def _sees_all(ws) -> bool:
    """Whether nothing is kept from this reader. One that is shown less leaves a pass that serves as it is: what is kept is
    held against all the views there are, and two readers would line it up by turns."""
    return not (assistant_mode() and photo_regions.visible(ws)[1])


def waiting(ws, sites, again=None) -> list:
    """The passes of these sites still to be lined up, those to be lined up anew, and the sites whose passes of near days
    are still to be fitted to each other, each by a name that says nothing. `again` says whether `sites` are all there
    are; without it they are of what this process's own reader is shown, all or some."""
    due = _due(ws, sites)
    todo = [_name(*key) for key, _ in due]
    if _sees_all(ws) if again is None else again:
        every = _asked(ws, sites) if again else _every(ws, sites)
        todo += [f"{_name(*key)}-{mark[:8]}" for key, _, _, mark in _outdated(ws, every, sites, due)]
    return todo + [f"days-{mark[:16]}" for _, mark in _apart_yet(ws, sites)]


def _apart_yet(ws, sites) -> list:
    """[(site, its state)] of the sites that show passes of near days nobody has fitted to each other as they stand now."""
    done, out = Kept(ws).days(), []
    for site in sites:
        if _near(site) and (state := _state_of(ws, site)) not in done.get(site["id"], ()):
            out.append((site, state))
    return out


def _near(site) -> bool:
    """Whether clips pass over a site on days near enough to be fitted to each other."""
    days = sorted({row["day"] for row in site["views"] if row["kind"] == "still" and row["fit"] and row["day"]})
    return any(_days_between(a, b) <= MEET_DAYS for a, b in zip(days, days[1:]))


def _days_between(one, two) -> int:
    return abs((date.fromisoformat(two) - date.fromisoformat(one)).days)


def meeting_key() -> list:
    """The choice of which frames to compare across days, independent of the alignment of each pass."""
    return [MEETINGS, ENOUGH_MS, MEET_DAYS, MEETS]


def _state_of(ws, site) -> str:
    """What the passes of a site and where they lie rest on, as one name."""
    kept = Kept(ws).all()
    held = [[row["view"], row["when"], row["fit"], row["best_of_day"]] for row in site["views"] if row["fit"]]
    passes = [[*key, hashlib.sha256((kept.get(key) or "").encode()).hexdigest()] for key in sorted(_asked(ws, [site]))]
    state = [METHOD, site["anchor"], site["window"][photo_sites.CLOSE], held, passes]
    if _near(site):
        state.append(meeting_key())
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def mark(ws, site) -> str:
    """What changes when anything said here of a site does: what is made from it can be filed under this."""
    state = _state_of(ws, site)
    met = {" ".join(pair): rows for pair, rows in _met(ws, site, state).items()}
    return hashlib.sha256(json.dumps([state, [[pair, [[at, then, *_flat(fit)] for at, then, fit in rows]] for pair, rows in sorted(met.items())]]).encode()).hexdigest()[:16]


class _Lining:
    """Read clips and save passes in order, keeping the last clip's frames for its next pass."""

    def __init__(self, ws):
        self.ws, self.store = open_workspace(ws.root), Kept(ws)
        self.originals, self.read, self.broken = media._Originals(self.ws), (None, None), {}
        self.fits, self.metas, self.whole = photo_fits.Kept(self.ws), {}, _sees_all(self.ws)

    def __call__(self, key, sid, how):
        """Line one pass up and keep it. False where its clip is no longer open to this reader."""
        return self.prepare(key, sid, how)()

    def prepare(self, key, sid, how, pool=None):
        """Only the alignment runs in a worker. The caller reads the clip once and keeps each result in turn."""
        (clip, first, last), (stills, here, bounds) = key, how
        if sid in self.broken:
            raise self.broken[sid]
        meta = sources.load_meta(self.ws, sid)
        if not photo_looks.open_to(self.ws, meta):
            return lambda: False
        if self.read[0] != sid:
            try:
                self.read = (sid, clip_stills.frames(self.ws, sid, meta, self.originals))
            except (CollatorError, OSError) as e:
                self.broken[sid] = e
                raise
        frames, asked = self.read[1], {}
        around = {at: _around(self.ws, self.fits, some, view_key(sid, at), self.metas, asked) for at, some in here.items()}
        rests = _rests_on(self.ws, self.fits, sid, how, self.metas, {}, asked)
        args = (self.originals.get(sid, meta), frames["rows"], *reach(frames["rows"], first, last, *bounds),
                sorted(stills), frames["best"], around)
        future = pool.submit(contextvars.copy_context().run, line_up, *args) if pool else None

        def finish():
            found = future.result() if future else line_up(*args)
            if not self.whole:
                self._with_earlier(found, key, here)
            self.store.add(clip, first, last, {**found, "best": frames["best"], "height": frames["height"]}, rests)
            return True

        return finish

    def meet(self, site, state):
        """Fit frames of a site's passes of near days to each other where the two are said to show one spot, and keep it.
        Which are asked goes by where the passes lie alone, so that no earlier fit has a say in what is asked now."""
        found, square = of(self.ws, site) or {"days": []}, _square(site)[0]
        wanted, passes, clips = [], {one["id"]: one for day in found["days"] for one in day["passes"]}, {}
        days = [day["day"] for day in found["days"] if day["day"]]
        for n, first in enumerate(days):
            for second in days[n + 1:]:
                if _days_between(first, second) <= MEET_DAYS:
                    for pair in together(self.ws, site, first, second, {}):
                        if pair["way"]:
                            wanted += self._moments(pair, passes[pair["first"]], passes[pair["second"]])
        for sid in {sid for one, _, two, _ in wanted for sid in (one["source"], two["source"])}:
            clips[sid] = sources.load_meta(self.ws, sid)
        wanted = [row for row in wanted if all(photo_looks.open_to(self.ws, clips[one["source"]]) for one in (row[0], row[2]))]
        asked = [_ask(row, square) for row in wanted]
        names = [hashlib.sha256(repr([clips[one["source"]]["sha256"], at, clips[two["source"]]["sha256"], then, sorted(ask.items())]).encode()).hexdigest()[:16]
                 for (one, at, two, then), ask in zip(wanted, asked)]
        fits = {row[5]: row[4] for some in self.store.days().values() for rows in some.values() for row in rows}  # the same question has the same answer
        new = [n for n, name in enumerate(names) if name not in fits]
        if new:
            found = _meet([wanted[n] for n in new], [asked[n] for n in new], lambda sid: self.originals.get(sid, clips[sid]))
            fits.update((names[n], _flat(fit) if fit else None) for n, fit in zip(new, found))
        self.store.add_days(site["id"], state, [[clips[one["source"]]["sha256"], at, clips[two["source"]]["sha256"], then, fits[name], name] for (one, at, two, then), name in zip(wanted, names)])

    @staticmethod
    def _moments(pair, one, two) -> list:
        """The moments at which two passes are to be fitted to each other: [(pass, ms, pass, ms)]."""
        out, some = [], pair["moments"]
        for n in range(MEETS):
            at, then = some[round((n + 0.5) * len(some) / MEETS - 0.5)]
            row = tuple(min((held for held in part["frames"]), key=lambda held: abs(held[AT] - ms) - 60 * held[SHARP])[AT] for part, ms in ((one, at), (two, then)))
            if (one, row[0], two, row[1]) not in out:
                out.append((one, row[0], two, row[1]))
        return out

    def _with_earlier(self, found, key, here):
        """What was kept of this pass for stills of other sites than those asked for stays."""
        text = self.store.all().get(key)
        before = json.loads(text) if text else None
        if before is None or before["stills"] != found["stills"]:
            return
        for at in set(before["among"]) - {str(at) for at in here}:
            for part in ("frames", "views", "among"):
                found[part][at] = before[part][at]
        for part in ("tiles", "fine"):
            found[part] = {**before[part], **found[part]}


def _ask(row, square) -> dict:
    """How a frame of one pass is thought to lie on one of another, and where on that the window is. `row` is (pass, ms, pass, ms)."""
    middle = complex(square[0] + square[2] / 2, square[1] + square[2] / 2)
    here, there = (tuple(complex(*place(part, when)[key]) for key in "ab") for part, when in (row[:2], row[2:]))
    guess, centre = _then(here, _undone(there)), (middle - there[1]) / there[0]
    return {"a": [guess[0].real, guess[0].imag], "b": [guess[1].real, guess[1].imag], "centre": [centre.real, centre.imag], "side": square[2] / abs(there[0])}


def _meet(wanted, asks, original) -> list:
    """How the first of each two frames lies on the second, near the window where marks there say so, else as a fit of the
    whole two has it, and None where neither does. `wanted` is [(pass, ms, pass, ms)], and `asks` what `_ask` says of each."""
    moments = defaultdict(set)
    for one, at, two, then in wanted:
        moments[one["source"]].add(at)
        moments[two["source"]].add(then)
    with tempfile.TemporaryDirectory(prefix="collator-meet-") as folder:
        files, at = [], {}
        for number, (sid, times) in enumerate(sorted(moments.items())):
            runs = []
            for ms in sorted(times):
                if runs and ms - runs[-1][-1] <= MEET_GAP_MS:
                    runs[-1].append(ms)
                else:
                    runs.append([ms])
            for part, run in enumerate(runs):
                keep = Path(folder) / f"{number}-{part}"
                keep.mkdir()
                visual.line_pass(original(sid), run, [0], [], run[-1] - run[0], keep=keep)
                for n, ms in enumerate(run):
                    if (kept := keep / f"{n}.marks").is_file():
                        at[sid, ms] = len(files)
                        files.append(kept)
        asked = []
        for n, (one, ms, two, then) in enumerate(wanted):
            if (one["source"], ms) in at and (two["source"], then) in at:
                asked.append((n, {"of": [at[one["source"], ms], at[two["source"], then]], **asks[n]}))
        out = [None] * len(wanted)
        if asked:
            near = visual.fits_near(files, [ask for _, ask in asked])
            whole = visual.fits(files, [ask["of"] for _, ask in asked])
            for (n, _), row, fit in zip(asked, near, whole):
                if row and "a" in row and photo_fits._borne_out(row):
                    out[n] = complex(*row["a"]), complex(*row["b"])
                elif fit and "a" in fit and (said := _claimed(fit)):
                    out[n] = said[0]
    return out


def catch_up(ws, progress=None, sites=None, stop=None) -> dict:
    """Line up every pass still missing, for the sites this reader is shown or these of them, and then again those that
    their sites as they are now would put otherwise. Passes are saved in order, telling `progress(done, of)` after each.
    When `stop()` asks, unsaved passes are left for the next run. {"made": n, "of": n, "errors": [{"source_id",
    "reason"}]}, with "waiting" where another run is at it."""
    every = sites is None
    sites, told = photo_sites.index(ws)["sites"] if every else sites, progress or (lambda done, of: None)
    whole = _sees_all(ws)
    todo = _todo(ws, sites, again=whole)
    out = {"made": 0, "of": len(todo), "errors": []}
    if not todo and not _apart_yet(ws, sites):
        shown = {site["id"] for site in sites}
        if every and whole and Kept(ws).gone(shown):
            with suppress(CollatorError), ws.alone(ALONE):  # where another run is at it, that or the next lets go of them
                Kept(ws).let_go(shown)
        return out
    try:
        with ws.alone(ALONE):
            visual.ready()
            one = _Lining(ws)
            _align(one, todo, out, told, stop)
            if "gave_way" not in out:
                failed = {}
                if _meet_all(ws, one, sites, stop, failed):
                    out["gave_way"] = True
                out["errors"] += [{"source_id": photo_fits.parse_view(site["anchor"])[0], "reason": failed[state]} for site, state in _apart_yet(ws, sites) if state in failed]
                if every and one.whole and not failed and "gave_way" not in out:
                    one.store.let_go(site["id"] for site in sites)
    except CollatorError as e:
        out["waiting"] = str(e)
    return out


def _align(one, todo, out, told, stop):
    """Keep at most one pass per worker in flight, including results waiting for an earlier pass."""
    workers = min(len(todo), parallel.at_once("FRAME_WORKERS", 2 if parallel.cores() >= 4 else 1, 4))
    pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else None
    pending = deque()
    rows = iter(todo)
    try:
        for n, (_, sid, _) in enumerate(todo, 1):
            if stop and stop():
                out["gave_way"] = True
                return
            for index, row in enumerate(itertools.islice(rows, workers - len(pending))):
                if index and stop and stop():
                    out["gave_way"] = True
                    return
                try:
                    pending.append(one.prepare(*row, pool=pool))
                except (CollatorError, OSError) as e:
                    pending.append(e)
            finish = pending.popleft()
            try:
                if isinstance(finish, Exception):
                    raise finish
                out["made"] += finish()
            except (CollatorError, OSError) as e:
                out["errors"].append({"source_id": sid, "reason": str(e)})
            told(n, len(todo))
    finally:
        if pool:
            pool.shutdown(cancel_futures=True)


def _meet_all(ws, one, sites, stop, failed) -> bool:
    """The last of a run: what the passes of near days say of each other. True where it was asked to stop. `failed` takes
    why a site's could not be compared, by its state."""
    for site, state in _apart_yet(ws, sites):
        if stop and stop():
            return True
        if state in failed:
            continue
        try:
            one.meet(site, state)
        except (CollatorError, OSError) as e:
            failed[state] = str(e)
    return False


_RUNS, _RUNS_LOCK = {}, threading.Lock()


def progress(ws) -> dict:
    """How far the background run is: {"running": bool, "done": n, "of": n, "stopped": reason}."""
    with _RUNS_LOCK:
        run = _RUNS.get(str(ws.root))
        if not run:
            return {"running": False, "done": 0, "of": 0}
        stopped = run["ended"] or (f"{len(run['failed']):,} pass(es) of a clip could not be lined up: {next(iter(run['failed'].values()))}" if run["failed"] else None)
        return {"running": run["thread"] is not None, "done": run["done"], "of": run["of"], **({"stopped": stopped} if stopped else {})}


def failed(ws, site) -> bool:
    """Whether the background run could not line up a pass that this site is shown from."""
    with _RUNS_LOCK:
        broken = set((_RUNS.get(str(ws.root)) or {"failed": ()})["failed"])
    return bool(broken) and any(key in broken for key, _ in _due(ws, [site]))


def in_background(ws, sites, first: bool = False) -> dict:
    """Line up the passes these sites still miss, without keeping the caller waiting. They take the place of those that
    waited, or go before them where `first`. A pass that serves is left to the run after an intake. One that could not be
    lined up is not tried again on every visit."""
    todo, apart = _todo(ws, sites), _apart_yet(ws, sites)
    with _RUNS_LOCK:
        run = _RUNS.setdefault(str(ws.root), {"thread": None, "queue": [], "doing": None, "failed": {}, "done": 0, "of": 0, "ended": None, "sites": None})
        todo = [row for row in todo if row[0] not in run["failed"] and row[0] != run["doing"]]
        these = {row[0] for row in todo}
        run["queue"] = todo + ([row for row in run["queue"] if row[0] not in these] if first else [])
        if todo or any(state not in run["failed"] for _, state in apart):
            run["sites"] = sites
        if run["thread"] is None:
            run["ended"] = None
            if run["queue"] or run["sites"]:
                run["done"] = 0
                run["thread"] = threading.Thread(target=_run, args=(ws, run), name="collator-frames", daemon=True)
                run["thread"].start()
        run["of"] = run["done"] + len(run["queue"]) + (run["doing"] is not None)
    return progress(ws)


def _run(ws, run):
    while True:
        try:
            with ws.alone(ALONE):
                visual.ready()
                one = _Lining(ws)
                while _next(run, one):
                    pass
                with _RUNS_LOCK:
                    sites, run["sites"] = run["sites"], None
                _meet_all(ws, one, sites or (), lambda: run["queue"], run["failed"])
        except Exception as e:  # noqa: BLE001 - another program is at it, or the cache cannot be written: said, and the page stays up
            with _RUNS_LOCK:
                run["queue"], run["sites"], run["ended"] = [], None, str(e) or type(e).__name__
        with _RUNS_LOCK:  # after the turn is given back, so that whoever asks next can take it
            if not run["queue"] and not run["sites"]:
                run["thread"] = None
                return


def _next(run, one) -> bool:
    with _RUNS_LOCK:
        if not run["queue"]:
            return False
        key, sid, how = run["queue"].pop(0)
        run["doing"] = key
    why = None
    try:
        one(key, sid, how)
    except (CollatorError, OSError) as e:
        why = str(e)
    finally:
        with _RUNS_LOCK:
            run["doing"], run["done"] = None, run["done"] + 1
            if why:
                run["failed"][key] = why
    return True
