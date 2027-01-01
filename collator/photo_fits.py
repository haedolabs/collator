"""How one view of a subject lies over another: the turn, scale, and shift that carry one picture onto the other.

A view is a registered photo's upright picture (`SOURCE#image`) or a clip's picture at one moment (`SOURCE#frame:MS`).
A fit is worked out from the pictures alone and kept in the workspace's cache: it is a reading, never a record. It is
claimed only when chance would seldom produce the agreement it rests on, and it says what it rests on.

Points are in units of each view's height, with x running to the view's aspect, as visual_match.placement has them. A
fit carries a point z of the first view to a*m(z) + b in the second, where m mirrors x when `mirror` is set:

    {"a": [re, im], "b": [re, im], "mirror": False,
     "turn": degrees, "scale": |a|,
     "points": places that agree, "by_chance": agreements this large that chance alone would give,
     "sure": 0..1, "basis": "marks", "aspects": [the first view's width over its height, the second's],
     "rests": [the box its marks fill on the first view, and on the second: left, top, right, bottom, in heights]}

A mark is a place that looks the same however the picture is turned or sized (extractors/visual.py, `marks`): a spot, a
pore, the corner of a crease, a crossing of two hairs. A pair of marks that look alike proposes one fit by itself, and
the fit most other pairs agree with stands. Three things are asked of it before it is claimed: that chance would seldom
give as many agreements; that enough of them lie off any one line, since a printed scale, a hair, or a fold lies over any
other; and that the two pictures agree in their middle detail where one lies over the other.

Two views through one instrument also share what lies on its glass: a scale, dust, a label. Those marks stay in place, or
move a little together, while the rest of the picture changes, and they are left out before anything is fitted
(`Kept.tell_glass`; mac/collator_media.swift, `Glass`).

A handful of marks can pass all three by accident. So a fit on few of them is looked at once more: marks are looked for
over all that the two views would share, each only near where the fit puts it (`look_again`). A right fit finds many, and
a wrong one hardly any. But two pictures with soft or sparse detail give few marks to find, so one that finds few is doubted
only where the pictures were compared part by part and do not agree either. A doubted fit stands only where other fits
lead the same way.

Pairs that nothing but the region both views are placed in names are kept apart (`by_place`), and so is what was found of
them: they add views to the sites and change nothing in them (photo_sites.py). One that is asked for in another way later
is a pair like any other from then on.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import sqlite3
import threading
from contextlib import closing

from extractors import visual
from . import CollatorError, media, parallel, photo_regions
from .fsutil import write_bytes_atomic

IMAGE = "image"
METHOD = f"{visual.MARKS}-side-{visual.MARK_SIDE}-most-{visual.MARK_LIMIT}-ratio-{visual.FIT_RATIO}-reach-{visual.FIT_REACH}-4"
CHANCE = 1e-6     # a fit counts when fewer than this many agreements as large are expected by chance
OFF_LINE = 3      # and this many of its marks lie off whichever line holds the most of them
STILL = 24            # marks that agree before two pictures can be said to line up without any move
ALIKE = 0.2       # and the middle detail of the two pictures correlates at least this much where they overlap
SCALE = (0.08, 12.0)  # a view more than this much closer than another shares too little detail with it
FEW = 6           # a fit on no more marks than this is looked at again
AGAIN_CHANCE, AGAIN_OFF_LINE = -5.0, 6  # and borne out by marks near it that chance would give less often than this power of
                  # ten, with this many off any one line
AGAIN_SEEN, AGAIN_ALIKE = 100, 0.5  # of fewer marks a right one may find too few, and one stands where half the parts are this alike
DOUBTED = 0.6     # how sure one is at most that was not: too little to stand by itself (photo_sites.SURE)
WORKERS = 4
MARKED = 12       # pictures in one run that finds marks
FITTED = 600      # pairs in one run that fits views
GLASS = 4         # the way what lies on an instrument's glass is told from the subject; another number fits its views again
EMPTY = 128       # the tone of what a view does not show
PICTURES = 1      # the way pictures are drawn; another number draws them all again


def view_key(sid: str, at_ms=None) -> str:
    """The name of a photo's upright picture, or of a clip's picture at `at_ms`."""
    return f"{sid}#{IMAGE}" if at_ms is None else f"{sid}#frame:{int(at_ms)}"


def parse_view(key: str) -> tuple:
    """(source, None) for a photo's picture and (source, milliseconds) for a clip's."""
    sid, _, place = key.partition("#")
    if place == IMAGE:
        return sid, None
    if place.startswith("frame:") and place[6:].isdigit():
        return sid, int(place[6:])
    raise CollatorError(f"{key!r} names no view. A view is SOURCE#image or SOURCE#frame:MILLISECONDS.")


def _numbers(fit) -> tuple:
    return complex(*fit["a"]), complex(*fit["b"]), bool(fit.get("mirror"))


def _mirrored(z: complex) -> complex:
    return complex(-z.real, z.imag)


def _shaped(a: complex, b: complex, mirror: bool, **said) -> dict:
    return {"a": [a.real, a.imag], "b": [b.real, b.imag], "mirror": mirror,
            "turn": math.degrees(math.atan2(a.imag, a.real)), "scale": abs(a), **said}


def carry(fit, point) -> tuple:
    """Where a point of the first view lies in the second."""
    a, b, mirror = _numbers(fit)
    z = complex(*point)
    moved = a * (_mirrored(z) if mirror else z) + b
    return moved.real, moved.imag


def back(fit) -> dict:
    """The fit that carries the second view onto the first."""
    a, b, mirror = _numbers(fit)
    if not abs(a):
        raise CollatorError("A fit with no scale cannot be turned around.")
    inverse = (1 / a).conjugate() if mirror else 1 / a
    return _shaped(inverse, -inverse * (_mirrored(b) if mirror else b), mirror)


def chain(first, second) -> dict:
    """The fit that carries the first fit's first view onto the second fit's second view."""
    a, b, mirror = _numbers(first)
    c, d, again = _numbers(second)
    if again:
        return _shaped(c * a.conjugate(), c * _mirrored(b) + d, not mirror)
    return _shaped(c * a, c * b + d, mirror)


def pixels(view: str, metas) -> str:
    """What a view's readings are filed under: its source's bytes, and the moment of a clip."""
    sid, at = parse_view(view)
    return metas[sid]["sha256"] + ("" if at is None else f"@{at}")


def path_of(ws, view: str, meta, originals=None):
    """The file that holds a view's pixels, its original's bytes verified first."""
    sid, at = parse_view(view)
    if at is None:
        return media._verified(ws, sid, originals, meta)
    from . import clip_stills

    return clip_stills.image(ws, sid, meta, at, originals)


class Kept:
    """The readings on file: which views have marks, and how each pair tried lies one over the other. They are kept in
    the workspace's cache, by what the pixels are, and are made again when the method changes."""

    def __init__(self, ws):
        self.folder = ws.cache_dir / "sites"
        self.path = self.folder / "fits.sqlite"

    def _open(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=60)
        con.execute("pragma journal_mode=wal")
        con.execute("create table if not exists method (name text)")
        row = con.execute("select name from method").fetchone()
        if row is None or row[0] != METHOD:
            with con:
                con.execute("drop table if exists views")
                con.execute("drop table if exists fits")
                con.execute("drop table if exists settled")
                con.execute("drop table if exists laid")
                con.execute("drop table if exists parted")
                con.execute("drop table if exists looked")
                con.execute("drop table if exists ways")
                con.execute("drop table if exists between_sites")
                for table in ("named", "tried_by_place", "fits_by_place", "compared"):
                    con.execute(f"drop table if exists {table}")
                con.execute("delete from method")
                con.execute("insert into method values (?)", (METHOD,))
                con.execute("create table views (pixels text primary key, marks integer, width integer, height integer, sharp real, subject real, problem text)")
                con.execute("create table settled (pixels text primary key)")
                con.execute("create table fits (first text, second text, found text, primary key (first, second)) without rowid")
        con.execute("drop table if exists again")  # what an earlier version made of the second looks
        con.execute("create table if not exists looked (first text, second text, holds integer, primary key (first, second)) without rowid")
        con.execute("create table if not exists laid (anchor text, mark text, found text, primary key (anchor, mark))")
        con.execute("create table if not exists parted (anchor text, mark text, found text, primary key (anchor, mark))")
        con.execute("create table if not exists ways (mark text primary key, of text, found text)")
        con.execute("create table if not exists between_sites (mark text primary key, found text)")
        con.execute("create table if not exists through_glass (pixels text primary key, way integer)")
        con.execute("create table if not exists named (id integer primary key, pixels text unique)")
        con.execute("create table if not exists tried_by_place (first integer, second integer, primary key (first, second)) without rowid")
        con.execute("create table if not exists fits_by_place (first text, second text, found text, looked integer, holds integer, primary key (first, second)) without rowid")
        con.execute("create table if not exists compared (reader text, view text, pixels text, mark text, primary key (reader, view)) without rowid")
        if con.execute("pragma user_version").fetchone()[0] < 1:
            # Earlier runs could settle a view without trying its nearest neighbors. Keep all measurements and fits.
            with con:
                con.execute("begin immediate")
                if con.execute("pragma user_version").fetchone()[0] < 1:
                    con.execute("delete from settled")
                    con.execute("delete from compared where reader = 'assistant-fits'")
                    con.execute("pragma user_version=1")
        return con

    def marks_path(self, key):
        name = hashlib.sha256(f"{METHOD}:{key}".encode()).hexdigest()
        return self.folder / "marks" / name[:2] / (name[2:32] + ".marks")

    def state(self) -> tuple:
        """What changes when the readings do: enough to tell whether something worked out from them still holds."""
        out = []
        for path in (self.path, self.path.with_name(self.path.name + "-wal")):
            try:
                seen = path.stat()
                out.append((seen.st_mtime_ns, seen.st_size))
            except OSError:
                out.append(None)
        return tuple(out)

    def finished(self):
        """(what the last finished run was asked, the state it left the readings in), or None."""
        try:
            asked, state = json.loads(self.path.with_name("finished.json").read_text())
            return asked, tuple(part and tuple(part) for part in state)
        except (OSError, ValueError, TypeError):
            return None

    def finish(self, asked) -> None:
        """Say that nothing is left to work out for this, as the readings stand now."""
        path = self.path.with_name("finished.json")
        self.folder.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        part.write_text(json.dumps([asked, self.state()]))
        part.replace(path)

    def views(self) -> dict:
        """Every view read for its marks: {pixels: {"marks", "width", "height", "sharp", "subject", "problem"}}. `subject` is how much of
        a view a person was found to fill, or -1 when none was."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            return {key: {"marks": n, "width": w, "height": h, "sharp": sharp, "subject": subject, "problem": problem}
                    for key, n, w, h, sharp, subject, problem in con.execute("select * from views")}

    def tried(self) -> set:
        """The pairs worked out already, whether or not they gave a fit."""
        if not self.path.is_file():
            return set()
        with closing(self._open()) as con:
            return set(con.execute("select first, second from fits"))

    @staticmethod
    def untried(con, pairs, by_place=False):
        """Read only the keys requested. Each batch fits within SQLite's original 999 parameter limit."""
        remaining = iter(pairs)
        while batch := list(itertools.islice(remaining, 400)):
            values = ",".join(["(?,?)"] * len(batch))
            query = f"""with asked(a,b) as (values {values})
                        select a,b from asked where not exists
                        (select 1 from fits where first=a and second=b)"""
            if by_place:
                query += """ and not exists
                            (select 1 from named x, named y, tried_by_place t
                             where x.pixels=a and y.pixels=b and t.first=x.id and t.second=y.id)"""
            unseen = set(con.execute(query, [key for pair in batch for key in pair]))
            yield from (pair for pair in dict.fromkeys(batch) if pair in unseen)

    def found(self) -> dict:
        """What was found of every pair that gave anything: {(first pixels, second pixels): numbers}, with "holds" where a
        pair was looked at again: whether that bore it out, or None where that look could not be made."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            out = {(a, b): json.loads(data) for a, b, data in con.execute("select first, second, found from fits where found is not null")}
            for a, b, holds in con.execute("select first, second, holds from looked"):
                if (a, b) in out:
                    out[a, b]["holds"] = None if holds is None else bool(holds)
        return out

    def one(self, first, second):
        """(whether this pair was tried, what was found)"""
        if not self.path.is_file():
            return False, None
        with closing(self._open()) as con:
            row = con.execute("select found from fits where first = ? and second = ?", (first, second)).fetchone()
            again = con.execute("select holds from looked where first = ? and second = ?", (first, second)).fetchone()
        found = json.loads(row[0]) if row and row[0] else None
        return row is not None, {**found, "holds": None if again[0] is None else bool(again[0])} if found and again else found

    def tried_by_place(self) -> set:
        """The pairs worked out only because both views are placed in one region, whether or not they gave a fit."""
        if not self.path.is_file():
            return set()
        with closing(self._open()) as con:
            names = dict(con.execute("select id, pixels from named"))
            return {(names[a], names[b]) for a, b in con.execute("select first, second from tried_by_place")}

    def found_by_place(self) -> dict:
        """What was found of those pairs, as `found` has the others."""
        if not self.path.is_file():
            return {}
        out = {}
        with closing(self._open()) as con:
            for a, b, data, looked, holds in con.execute("select * from fits_by_place"):
                out[a, b] = json.loads(data)
                if looked:
                    out[a, b]["holds"] = None if holds is None else bool(holds)
        return out

    def add_by_place(self, rows, reader="", compared=()):
        """Keep what was found of pairs tried by their place, and with it, in one step, the views whose every pair is now
        tried: [(view, pixels, mark)]."""
        with closing(self._open()) as con, con:
            con.executemany("insert or ignore into named (pixels) values (?)", sorted({(key,) for row in rows for key in row[:2]}))
            con.executemany("insert or ignore into tried_by_place select one.id, two.id from named one, named two where one.pixels = ? and two.pixels = ?", [row[:2] for row in rows])
            con.executemany("insert or replace into fits_by_place values (?, ?, ?, 0, null)", [row for row in rows if row[2] is not None])
            con.executemany("insert or replace into compared values (?, ?, ?, ?)", [(reader, *row) for row in compared])

    def take_over(self, pairs) -> set:
        """Make these pairs like any other, where they were tried by their place alone: what was found of them is kept.
        Which of them were."""
        if not pairs or not self.path.is_file():
            return set()
        out = set()
        with closing(self._open()) as con, con:
            if con.execute("select 1 from tried_by_place limit 1").fetchone() is None:
                return out
            for a, b in pairs:
                if not con.execute("""delete from tried_by_place
                                      where first = (select id from named where pixels = ?)
                                        and second = (select id from named where pixels = ?)""", (a, b)).rowcount:
                    continue
                out.add((a, b))
                found, looked, holds = con.execute("select found, looked, holds from fits_by_place where first = ? and second = ?", (a, b)).fetchone() or (None, 0, None)
                con.execute("insert or replace into fits values (?, ?, ?)", (a, b, found))
                if looked:
                    con.execute("insert or replace into looked values (?, ?, ?)", (a, b, holds))
                con.execute("delete from fits_by_place where first = ? and second = ?", (a, b))
        return out

    def compared(self, reader="") -> dict:
        """The views tried against all that their place names, by the mark of the place each had then: {view: mark}."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            return dict(con.execute("select view, mark from compared where reader = ?", (reader,)))

    def forget_compared(self, views, reader=None):
        """Say of these views that they are to be tried again against what their place names, for one reader or for all."""
        if views:
            with closing(self._open()) as con, con:
                con.executemany("delete from compared where view = ? and reader = ifnull(?, reader)", [(view, reader) for view in views])

    def settled(self) -> set:
        """The views tried against all they may show the same place as."""
        if not self.path.is_file():
            return set()
        with closing(self._open()) as con:
            return {key for key, in con.execute("select pixels from settled")}

    def settle(self, keys):
        with closing(self._open()) as con, con:
            con.executemany("insert or ignore into settled values (?)", [(key,) for key in keys])

    def told_of_glass(self) -> dict:
        """Which way each view said to be taken through an instrument was told, the ways of earlier versions among them."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            return dict(con.execute("select pixels, way from through_glass"))

    def through_glass(self) -> set:
        """The views taken through an instrument that what lies on its glass is left out of, two at a time."""
        return {key for key, way in self.told_of_glass().items() if way == GLASS}

    def tell_glass(self, through, others=()) -> int:
        """Say which views were taken through an instrument, and which were not; a picture that is in both was. What was
        found of a view before this was known of it is dropped, and all that was worked out from it, so that it is tried
        again. How many views that is."""
        through = set(through)
        others = set(others) - through
        if not self.path.is_file() and not through:
            return 0
        with closing(self._open()) as con, con:
            told = dict(con.execute("select pixels, way from through_glass"))
            changed = [(key,) for key in {*(key for key in through if told.get(key) != GLASS), *(told.keys() & others)}]
            if not changed:
                return 0
            con.execute("create temp table changed (pixels text primary key)")
            con.executemany("insert into changed values (?)", changed)
            con.execute("delete from through_glass where pixels in (select pixels from changed)")
            con.executemany("insert into through_glass values (?, ?)", [(key, GLASS) for key, in changed if key not in others])
            for table in ("fits", "looked"):
                dropped = con.execute(f"delete from {table} where first in (select pixels from changed) or second in (select pixels from changed)").rowcount
                if table == "fits" and dropped:
                    for rest in ("laid", "parted", "ways", "between_sites"):
                        con.execute(f"delete from {rest}")
            con.execute("delete from fits_by_place where first in (select pixels from changed) or second in (select pixels from changed)")
            of = "(select id from named where pixels in (select pixels from changed))"
            con.execute(f"delete from tried_by_place where first in {of} or second in {of}")
            con.execute("delete from compared where pixels in (select pixels from changed)")
            return con.execute("delete from settled where pixels in (select pixels from changed)").rowcount

    def laid(self) -> dict:
        """Where the views of each site were settled (photo_lay.py), latest first: {anchor: [(mark, {"square", "of", "fits", "shown", "out"})]}."""
        return self._by_anchor("laid")

    def parted(self) -> dict:
        """The views of each site that nothing but a way through others ties to its anchor (photo_lay.untied), latest
        first: {anchor: [(mark, {"of", "groups", "tied"})]}."""
        return self._by_anchor("parted")

    def _by_anchor(self, table) -> dict:
        if not self.path.is_file():
            return {}
        out = {}
        with closing(self._open()) as con:
            for anchor, mark, data in con.execute(f"select anchor, mark, found from {table} order by rowid desc"):
                out.setdefault(anchor, []).append((mark, json.loads(data)))
        return out

    def add_laid(self, anchor, mark, found, most=6, table="laid"):
        """Keep where a site's views were settled, and only the last few times that was done."""
        with closing(self._open()) as con, con:
            con.execute(f"insert or replace into {table} values (?, ?, ?)", (anchor, mark, json.dumps(found)))
            con.execute(f"delete from {table} where anchor = ? and rowid not in (select rowid from {table} where anchor = ? order by rowid desc limit ?)",
                        (anchor, anchor, most))

    def add_parted(self, anchor, mark, found):
        self.add_laid(anchor, mark, found, table="parted")

    def ways(self) -> dict:
        """The bridges between sites (photo_joins.py), by the mark of the sites they were worked out from, latest first:
        {mark: (the pixels of every view they were worked out from, the bridges)}, each as JSON."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            return {mark: (of, found) for mark, of, found in con.execute("select mark, of, found from ways order by rowid desc")}

    def add_ways(self, mark, of, found, most=16):
        """Keep the bridges between sites, and those of the last few times, so that a word taken back finds its own."""
        with closing(self._open()) as con, con:
            con.execute("insert or replace into ways values (?, ?, ?)", (mark, of, found))
            con.execute("delete from ways where rowid not in (select rowid from ways order by rowid desc limit ?)", (most,))

    def between(self) -> dict:
        """What was found between two sites, by the mark of both and of what was said of them: a bridge, or None."""
        if not self.path.is_file():
            return {}
        with closing(self._open()) as con:
            return {mark: json.loads(data) for mark, data in con.execute("select mark, found from between_sites")}

    def add_between(self, found, used, most=20000):
        """Keep what was found between sites: all that was used now, and of the rest the latest."""
        if not found:
            return
        with closing(self._open()) as con, con:
            con.executemany("insert or replace into between_sites values (?, ?)", [(mark, json.dumps(row)) for mark, row in found.items()])
            old = [mark for mark, in con.execute("select mark from between_sites order by rowid desc") if mark not in used][most:]
            con.executemany("delete from between_sites where mark = ?", [(mark,) for mark in old])

    def add_views(self, rows):
        with closing(self._open()) as con, con:
            con.executemany("insert or replace into views values (?, ?, ?, ?, ?, ?, ?)", rows)

    def add_fits(self, rows):
        with closing(self._open()) as con, con:
            con.executemany("insert or replace into fits values (?, ?, ?)", rows)

    def add_again(self, rows, by_place=False):
        with closing(self._open()) as con, con:
            if by_place:
                con.executemany("update fits_by_place set looked = 1, holds = ? where first = ? and second = ?", [(holds, a, b) for a, b, holds in rows])
            else:
                con.executemany("insert or replace into looked values (?, ?, ?)", rows)


def _paths(ws, group, metas, originals) -> dict:
    """The file of each of these views, or what kept it from one. A clip's moments are opened together."""
    out, moments = {}, {}
    for view in group:
        sid, at = parse_view(view)
        if at is not None:
            moments.setdefault(sid, []).append(at)
    for sid, some in moments.items():
        from . import clip_stills

        if len(some) > 1 and hasattr(clip_stills, "images"):
            try:
                clip_stills.images(ws, sid, metas[sid], some, originals)
            except (CollatorError, OSError):
                pass  # each is asked for alone below, and says what stopped it
    for view in group:
        try:
            out[view] = path_of(ws, view, metas[parse_view(view)[0]], originals)
        except (CollatorError, OSError) as e:
            out[view] = e
    return out


def mark(ws, views, metas, progress=None, originals=None, workers=WORKERS, whole=()) -> dict:
    """Find the marks of the views that have none on file: {"made": n, "errors": [{"view", "reason"}]}. A view that
    cannot be read is on file with what stopped it, so it is not tried on every run. A person in a view is looked for
    first, and marks are taken from there, except in the `whole` ones."""
    kept, out, lock = Kept(ws), {"made": 0, "errors": []}, threading.Lock()
    have, todo, seen = kept.views(), [], set()
    for view in views:
        key = pixels(view, metas)
        if key not in seen and (key not in have or (have[key]["problem"] is None and not kept.marks_path(key).is_file())):
            seen.add(key)
            todo.append((view, key))
    if not todo:
        return out
    visual.ready()
    originals = originals or media._Originals(ws)

    def run(group):
        rows, items, files = [], [], _paths(ws, [view for view, _ in group], metas, originals)
        for view, key in group:
            path = files[view]
            if isinstance(path, Exception):
                rows.append((view, key, None, str(path)))
                continue
            kept.marks_path(key).parent.mkdir(parents=True, exist_ok=True)
            items.append((view, key, path))
        try:
            found = visual.marks([(path, kept.marks_path(key), view not in whole) for view, key, path in items]) if items else []
        except CollatorError as e:
            if len(items) > 1:  # each picture in a run of its own, so that the one behind it fails alone
                return rows + [row for view, key, _ in items for row in run([(view, key)])]
            found = [{"error": str(e)}] * len(items)
        return rows + [(view, key, seen if "error" not in seen else None, seen.get("error")) for (view, key, _), seen in zip(items, found)]

    for rows in parallel.in_order([todo[n:n + MARKED] for n in range(0, len(todo), MARKED)], run, workers):
        kept.add_views([(key, seen["marks"], seen["width"], seen["height"], seen["sharp"], seen["subject"], None) if seen else (key, 0, 0, 0, 0.0, -1.0, problem)
                        for _, key, seen, problem in rows])
        with lock:
            out["made"] += sum(seen is not None for _, _, seen, _ in rows)
            out["errors"] += [{"view": view, "reason": problem} for view, _, seen, problem in rows if seen is None]
            if progress:
                progress(out["made"] + len(out["errors"]))
    return out


KEEP = ("agree", "pairs", "a", "b", "from", "on", "mirror", "log_chance", "off_line", "alike", "parts", "shared", "rest")


def work_out(ws, pairs, mirror=False, progress=None, workers=WORKERS) -> int:
    """Fit each pair of views, given as their pixels, that was not tried before. How many were tried now."""
    kept = Kept(ws)
    if not kept.path.is_file():
        return 0
    with closing(kept._open()) as con:
        marked = {key for key, in con.execute("select pixels from views where marks")}
        asked = ((a, b) if a < b else (b, a) for a, b in pairs if a != b and a in marked and b in marked)
        # Keep the global sort order even when a large request has to spill to disk.
        con.execute("pragma temp_store=file")
        con.execute("create temp table todo (a text, b text, primary key (a, b)) without rowid")
        with con:
            con.executemany("insert or ignore into todo values (?, ?)", kept.untried(con, asked))

        def groups():
            todo = con.execute("select a, b from todo order by a, b")
            while batch := todo.fetchmany(FITTED):
                moved = kept.take_over(batch)
                if len(moved) < len(batch):
                    yield [pair for pair in batch if pair not in moved]

        batches = groups()
        first = next(batches, None)
        if not first:
            return 0
        visual.ready()
        run, done = _fitter(kept, mirror), 0
        for rows in parallel.in_order(itertools.chain((first,), batches), run, workers):
            kept.add_fits(rows)
            done += len(rows)
            if progress:
                progress(done)
        return done


def _fitter(kept, mirror=False):
    glass = kept.through_glass()

    def run(group):
        names = sorted({key for pair in group for key in pair})
        at = {key: n for n, key in enumerate(names)}
        found = visual.fits([kept.marks_path(key) for key in names], [(at[a], at[b]) for a, b in group], mirror=mirror, glass=[key in glass for key in names]) if group else []
        if len(found) != len(group):
            raise CollatorError("The image reader returned the wrong number of pair results.")
        return [(a, b, _short(row)) for (a, b), row in zip(group, found)]

    return run


def work_out_by_place(ws, asked, reader="", progress=None, workers=WORKERS) -> int:
    """Fit each pair that only a place names and that was not tried before, whatever named it then. `asked` gives a view
    at a time: ((view, pixels, mark), the pairs still to be tried for it, as their pixels, the lesser first). A view is noted as compared
    in the step that keeps the last of its pairs, so that a run that is stopped goes on where it was. How many were
    tried now."""
    kept = Kept(ws)
    fit, pending = _fitter(kept), set()

    def groups():
        pairs, ended = [], []
        for view, some in asked:
            # A pending fit may commit while a batch of query results is being consumed.
            candidates = (pair for pair in some if pair not in pending)
            for pair in kept.untried(con, candidates, by_place=True):
                pending.add(pair)
                pairs.append(pair)
                if len(pairs) == FITTED:
                    yield pairs, ended
                    pairs, ended = [], []
            ended.append(view)
            if len(ended) >= FITTED:
                yield pairs, ended
                pairs, ended = [], []
        if ended:
            yield pairs, ended

    visual.ready()
    done = 0
    with closing(kept._open()) as con:
        for rows, ended in parallel.in_order(groups(), lambda group: (fit(group[0]), group[1]), workers):
            kept.add_by_place(rows, reader, ended)
            pending.difference_update((a, b) for a, b, _ in rows)
            done += len(rows)
            if progress:
                progress(len(ended))
    return done


def _short(row):
    """What is kept of a pair: nothing when no fit could be claimed from it, whatever is asked of one."""
    if not row or row.get("agree", 0) < 4 or "a" not in row or row["log_chance"] > -2 or row["off_line"] < 2:
        return None
    return json.dumps({key: [round(v, 6) for v in row[key]] if key in ("a", "b", "from", "on") else round(row[key], 3) if isinstance(row[key], float) else row[key]
                       for key in KEEP if key in row})


def unlooked(found, among, missed=False) -> list:
    """The pairs of these views with a fit on few marks that was not looked at again, and with `missed` those too where
    that look could not be made."""
    return [pair for pair, row in found.items()
            if row["agree"] <= FEW and ("holds" not in row or (missed and row["holds"] is None)) and not row["mirror"] and pair[0] in among and pair[1] in among and claim(row)]


def look_again(ws, among, workers=WORKERS, missed=False, by_place=False) -> int:
    """Look for more marks where each fit on few of them puts them, between views `among` these, given as their pixels.
    How many were looked at now; one that was is not again. A look that could not be made says nothing of its fit, and is
    tried again only with `missed`. What stops one group of them is raised after the others. With `by_place`, these are the
    fits of pairs that only a place named."""
    kept = Kept(ws)
    found = kept.found_by_place() if by_place else kept.found()
    todo = [(pair, found[pair]) for pair in sorted(unlooked(found, among, missed))]
    if not todo:
        return 0
    visual.ready()
    have, glass = kept.views(), kept.through_glass()

    def run(group):
        names = sorted({key for pair, _ in group for key in pair})
        at, asked = {key: n for n, key in enumerate(names)}, []
        for (a, b), row in group:
            centre, side = _shared(row, *(have[key]["width"] / have[key]["height"] for key in (a, b)))
            asked.append({"of": [at[a], at[b]], "a": row["a"], "b": row["b"], "centre": centre, "side": side})
        try:
            return [(*pair, _holds(row)) for (pair, _), row in zip(group, visual.fits_near([kept.marks_path(key) for key in names], asked, glass=[key in glass for key in names], pictures=True))]
        except CollatorError as e:
            return e

    failed, looked = None, 0
    for rows in parallel.in_order([todo[n:n + FITTED // 2] for n in range(0, len(todo), FITTED // 2)], run, workers):
        if isinstance(rows, CollatorError):
            failed = failed or rows
        else:
            kept.add_again(rows, by_place)
            looked += sum(holds is not None for *_, holds in rows)
    if failed:
        raise failed
    return looked


def _shared(fit, aspect, other) -> tuple:
    """The middle and the size of what a fit makes two views share, in heights of the second."""
    lie = [carry(fit, p) for p in ((0.0, 0.0), (aspect, 0.0), (aspect, 1.0), (0.0, 1.0))]
    left, top = (max(0.0, min(p[k] for p in lie)) for k in (0, 1))
    right, bottom = (min(most, max(p[k] for p in lie)) for k, most in ((0, other), (1, 1.0)))
    return [(left + right) / 2, (top + bottom) / 2], max(0.05, math.sqrt(max(0.0, right - left) * max(0.0, bottom - top)))


def _holds(row):
    """Whether a fit stands a second look: the marks found near it bear it out, or nothing speaks against it. None where
    there was no look."""
    return None if not row else (_borne_out(row) or row["seen"] < AGAIN_SEEN or row.get("half", 1.0) >= AGAIN_ALIKE)


def _borne_out(row) -> bool:
    """Whether the marks found near a fit are more than chance would give, and not all along one line."""
    if row["log_chance"] > AGAIN_CHANCE:
        return False
    spots = [complex(x, y) / 1000 for x, y in row["spots"]]
    wide = 0.03 * max(abs(p - q) for p in spots for q in spots)
    ends, most = spots[::max(1, len(spots) // 24)], 2
    for n, one in enumerate(ends):
        for two in ends[:n]:
            if along := abs(two - one):
                most = max(most, sum(abs(((z - one) * (two - one).conjugate()).imag) <= wide * along for z in spots))
    return len(spots) - most >= AGAIN_OFF_LINE


def claim(row, aspects=None):
    """The fit a pair's numbers support, or None. One that a second look did not bear out is `DOUBTED`."""
    if row is None or row["off_line"] < OFF_LINE or row["log_chance"] > math.log10(CHANCE) or row["alike"] < ALIKE:
        return None
    a, b = complex(*row["a"]), complex(*row["b"])
    if not SCALE[0] <= abs(a) <= SCALE[1]:
        return None
    # A few marks at the very same places in both pictures may be the instrument's own, such as a scale on its glass,
    # unless the rest of the pictures was compared too (`rest`) and stays with them.
    if row.get("rest") is None and row["agree"] < STILL and abs(a - 1) < 0.02 and abs(b) < 0.02:
        return None
    # Agreement off a line counts most; a picture that agrees over all its parts settles what a few marks leave open.
    weight = 0.45 * (row["off_line"] - OFF_LINE) + 5 * (row["alike"] - ALIKE) + 2 * row["parts"] - 0.4
    sure = round(1 / (1 + math.exp(-weight)), 3)
    return _shaped(a, b, bool(row["mirror"]), points=row["agree"], by_chance=10.0 ** max(-300.0, row["log_chance"]),
                   sure=min(sure, DOUBTED) if row.get("holds") is False else sure, basis="marks", **({"rests": [row["from"], row["on"]]} if "on" in row else {}),
                   **({"aspects": list(aspects)} if aspects else {}))


def fit(ws, first: str, second: str, metas, originals=None):
    """The fit that carries view `first` onto view `second`, or None when the pictures give no agreement that chance
    would seldom produce. Kept in the workspace's cache, by what each view's pixels are."""
    mine, other = pixels(first, metas), pixels(second, metas)
    if mine == other:
        return _shaped(1 + 0j, 0j, False, points=0, by_chance=0.0, sure=1.0, basis="same")
    kept, (a, b) = Kept(ws), sorted((mine, other))
    whole, rest = set(), set()
    for view in (first, second):
        item = media._state(ws, parse_view(view)[0]).get(parse_view(view)[0])
        (whole if item and photo_regions._kind(item) == "close" else rest).add(view)
    kept.tell_glass([pixels(view, metas) for view in whole], [pixels(view, metas) for view in rest if not _close_too(ws, view, metas)])
    mark(ws, [first, second], metas, originals=originals, workers=1, whole=whole)
    tried, row = kept.one(a, b)
    if not tried:
        work_out(ws, [(a, b)], workers=1)
        _, row = kept.one(a, b)
    have = kept.views()
    aspects = [have[key]["width"] / have[key]["height"] if have.get(key, {}).get("height") else 1.0 for key in (a, b)]
    found = claim(row, aspects)
    return turned(found) if found and mine != a else found


def _close_too(ws, view, metas) -> bool:
    """Whether the picture of an ordinary view was taken in as a close one as well."""
    same = [sid for sid, meta in metas.items() if meta["sha256"] == metas[parse_view(view)[0]]["sha256"] and sid != parse_view(view)[0]]
    return any((item := media._state(ws, sid).get(sid)) and photo_regions._kind(item) == "close" for sid in same)


def turned(found) -> dict:
    """The same fit from its other end, with what it rests on."""
    return {**{key: found[key] for key in ("points", "by_chance", "sure", "basis") if key in found}, **back(found),
            **{key: found[key][::-1] for key in ("aspects", "rests") if key in found}}


def squared(window, aspect: float) -> list:
    """The smallest square around a window's centre that holds it, in units of its view's height: [left, top, side]."""
    left, top, width, height = (float(v) for v in window)
    side = max(width * aspect, height)
    if not side > 0:
        raise CollatorError("A window has a width and a height.")
    return [(left + width / 2) * aspect - side / 2, top + height / 2 - side / 2, side]


def corners(fit, window, aspects) -> tuple:
    """A window of the second view as it lies on the first: its corner, and its two sides, in fractions of the first."""
    x, y, side = squared(window, aspects[1])
    there = back(fit) if fit else None
    (cx, cy), (rx, ry), (dx, dy) = (carry(there, p) if there else p for p in ((x, y), (x + side, y), (x, y + side)))
    return (cx / aspects[0], cy), ((rx - cx) / aspects[0], ry - cy), ((dx - cx) / aspects[0], dy - cy)


def fit_from_corners(corner, across, window, aspects, **said) -> dict:
    """The non-mirrored fit onto the second view under which `window` lies at `corner` and `across` on the first."""
    x, y, side = squared(window, aspects[1])
    inverse = complex(across[0] * aspects[0], across[1]) / side
    if not abs(inverse):
        raise CollatorError("A fit with no scale cannot be turned around.")
    shift = complex(corner[0] * aspects[0], corner[1]) - inverse * complex(x, y)
    return {**back(_shaped(inverse, shift, False)), "aspects": list(aspects), **said}


def cut(ws, view: str, meta, fit, window, side: int) -> tuple:
    """(where `picture` keeps what it draws of these, the corners it draws between, its side in pixels)"""
    sid, _ = parse_view(view)
    aspects = fit.get("aspects") if fit else None
    if aspects is None:
        if fit:
            raise CollatorError("A fit is drawn with the shapes of its two views (`aspects`).")
        aspects = [_aspect(ws, view)] * 2
    laid = corners(fit, window, aspects)
    side = max(16, min(4096, int(side)))
    name = hashlib.sha256(json.dumps([PICTURES, EMPTY, pixels(view, {sid: meta}), [[round(v, 6) for v in p] for p in laid], side]).encode()).hexdigest()
    return Kept(ws).folder / "pictures" / name[:2] / (name[2:40] + ".jpg"), laid, side


def is_cut(path) -> bool:
    """Whether a file has a name that `cut` gives."""
    return bool(re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{38}\.jpg", f"{path.parent.name}/{path.name}"))


def picture(ws, view: str, meta, fit, window, side: int, originals=None) -> bytes:
    """A JPEG, `side` pixels square, of the part of `view` that lies under `window` of the fit's second view. `window`
    is [left, top, width, height] as fractions of that view's upright picture. With no fit the window is cut from the
    view itself. A window that is not square is drawn with what lies beside it."""
    place, laid, side = cut(ws, view, meta, fit, window, side)
    try:
        return place.read_bytes()
    except OSError:
        pass
    data = visual.warp(path_of(ws, view, meta, originals), *laid, side, EMPTY)
    place.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(place, data)
    return data


def _aspect(ws, view) -> float:
    sid, _ = parse_view(view)
    capture = media._state(ws, sid).get(sid, {}).get("capture")
    if not capture:
        raise CollatorError(f"{sid} is not a registered photo or clip.")
    return capture["width"] / capture["height"]
