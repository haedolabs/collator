"""A place on a subject shown changing: one picture a day, cut to one window, each fading into the next.

photo_sites.py gathers the views of a place and lines them up. Here the ones that show it best are chosen by how they were
taken, never by what they show: a picture is passed over because it is blurred, or shows only part of the window, or was
taken from another direction, and every day left out is given with its reason. The window is the square that holds what
changes from day to day and that nearly every day fills. A day that none of its own pictures can show may be shown by one of
the best frames of its clips (photo_frames.best). What is shown without it, and the window, stay as they are.

Each picture is drawn two ways. `ORIGINAL` is the photo as it was taken, only cut, turned, and scaled. `NORMALIZED` is the
same photo, bent a little so that what the pictures share stays put, and its light evened. Both are smooth over the whole
window, so a part of the picture is never reshaped or recolored by itself; what that costs is said in docs/MEDIA.md.

All of it is worked out by the helper from the pictures themselves (extractors/lapse.py) and kept in the workspace's
cache, never in its log. A person can prefer one qualifying picture or leave a day out. Such a word is a
record in the change log, with the site's other answers (photo_sites._said).
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import closing, suppress

from extractors import lapse as drawing
from . import VERSION as COLLATOR, CollatorError, media, photo_fits, photo_frames, photo_looks, photo_regions, photo_sites, product_name, records, region_maps, sources, store
from .fsutil import write_bytes_atomic
from .photo_fits import parse_view
from .photo_sites import LAPSE
from .rules import assistant_mode
from .workspace import open_workspace

ORIGINAL, NORMALIZED = "original", "normalized"
LEAST = 2    # days from which there is one at all
MOST = 160   # days studied at most: of more, one of each stretch
WIDE = 1.3   # the window to show is looked for in one this many times as large as the site's own
SIDE = 800   # pixels across the pictures drawn ahead of being asked for
WHY = {"blurred": "blurred", "part": "shows only part of the place", "turned": "taken from another direction", "hidden": "something covers the place",
       "dark": "too dark or burnt out", "small": "taken from too far away", "unlike": "too unlike the other days", "unread": "its pictures could not be read",
       "lost": "the chosen picture could not be used", "unaligned": "no picture could be aligned and normalized", "near": "a day close to it was looked at instead", "new": "not looked at yet", "coming": "chosen by a person, to be shown once it is lined up", "said": "left out by a person"}
OUT = "out"  # the word for a day left out
SAID = {"shown": "the picture to show for that day of the time-lapse, chosen by a person", "out": "that day left out of the time-lapse by a person",
        "frame_out": "frames left out of the time-lapse by a person", "frame_back": "removed frames put back in the time-lapse by a person",
        "back": "a person's word on that day of the time-lapse taken back", "undo": "an answer on the time-lapse undone"}
FILM = {"side": 1080, "rest": 0.9, "fade": 1.1, "last": 1.8, "rate": 30}  # pixels across, seconds, and pictures a second
NOTE = {ORIGINAL: "Original: cut, turned, and scaled", NORMALIZED: "Normalized: bent slightly, light evened"}
MAKING, MADE = ".time-lapse-", "video.mp4"  # the folder a video is made in, beside those that are done, and its name there
PART = re.compile(re.escape(MADE) + r"(\.sb-[0-9a-f]+-\w+)?")  # it, or what the system's writer keeps beside it
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NAMED = 5     # pictures of its site that a word on a day names, to be known by should some of them go elsewhere
_OWN = [(1 - 1 / WIDE) / 2] * 2 + [1 / WIDE]  # the site's own window in the one that is studied
TRIES = 6     # trials of the usual best frames: all the missing days, then in smaller groups
MOST_LOCATE = 240         # candidate views searched per site at most
LOCATE_BATCH = 64         # candidates checked in one helper call
LOCATE_LEAST_PIXELS = 175.0
AGAIN = 3600  # seconds until a program tries pictures again that it could not open
_TEXTS, _TEXTS_LOCK = {}, threading.Lock()
_LOCATED, _LOCATED_LOCK = {}, threading.Lock()
_TRIED = {}   # when this program last found that it could not open some, by the workspace's cache and `_filed`


def _digest(said) -> str:
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def wide_window(window, aspect: float) -> tuple:
    """(the expanded square in heights of the anchor, its box in fractions of the anchor) studied around `window`."""
    left, top, side = photo_fits.squared(window, aspect)
    more = side * (WIDE - 1) / 2
    wide = left - more, top - more, side * WIDE
    return wide, photo_sites._box(wide, aspect)


def located_state(ws):
    """What changes when new candidate crops are located for a site."""
    try:
        seen = (ws.cache_dir / "sites" / "located.stamp").stat()
        return seen.st_mtime_ns, seen.st_size
    except OSError:
        return None


class Kept:
    """The time-lapses worked out, by the anchor of their site and what each was worked out from (`_filed`), and the
    pictures drawn for them. A time-lapse says for itself where each picture lies and how it is evened, so that one may
    stand after the site has changed, until the next is worked out."""

    def __init__(self, ws):
        self.path = ws.cache_dir / "sites" / "lapses.sqlite"
        self.pictures = self.path.parent / "lapses"

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(self.path), timeout=60)
        try:
            con.execute("pragma journal_mode=wal")
            if con.execute("pragma user_version").fetchone()[0] != drawing.METHOD:
                with con:
                    con.execute("drop table if exists lapses")
                    con.execute("drop table if exists located")
                    con.execute(f"pragma user_version = {int(drawing.METHOD)}")
                shutil.rmtree(self.pictures, ignore_errors=True)
                self._touch_located()
            con.execute("create table if not exists lapses (anchor text, asked text, found text, primary key (anchor, asked))")
            con.execute("create table if not exists located (method integer, anchor text, window text, refs text, pixels text, found text, primary key (method, anchor, window, refs, pixels)) without rowid")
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

    def _state(self) -> tuple:
        """What changes when they do, and when another method is to make them all again."""
        out = [("method", drawing.METHOD)]
        for path in (self.path, self.path.with_name(self.path.name + "-wal")):
            with suppress(OSError):
                seen = path.stat()
                out.append((path.name, seen.st_mtime_ns, seen.st_size))
        return tuple(out)

    def of(self, anchor) -> list:
        """[(what it was worked out from, the time-lapse as JSON)], the latest first. All are read at once and kept while
        their file is unchanged, since a list of sites asks for each of them."""
        state, key = self._state(), str(self.path)
        with _TEXTS_LOCK:
            kept = _TEXTS.get(key)
            if kept is None or kept[0] != state:
                texts = {}
                if self.path.is_file():
                    for one, asked, found in self._with(lambda con: con.execute("select anchor, asked, found from lapses order by rowid desc").fetchall()):
                        texts.setdefault(one, []).append((asked, found))
                kept = _TEXTS[key] = (state, texts)
        return kept[1].get(anchor, [])

    def add(self, anchor, asked, found, most=4):
        """Keep one, and of those kept for its site the latest few. The fullest made with no picture chosen by a person
        always stays, for when every choice is taken back."""
        def work(con):
            before = [(None, json.loads(text)) for (text,) in con.execute("select found from lapses where anchor = ? and asked = ?", (anchor, asked))]
            con.execute("insert or replace into lapses values (?, ?, ?)", (anchor, asked, json.dumps(found)))
            rows = [(row, json.loads(text)) for row, text in con.execute("select rowid, found from lapses where anchor = ? order by rowid desc", (anchor,))]
            plain = max((one for one in rows if not one[1]["chosen"]), key=lambda one: len(one[1]["from"]), default=None)
            return self._let_go(con, before + [one for one in rows[most:] if one is not plain])

        self._with(work)

    def drop(self, views):
        """Let go of those made from a picture that is not among these any more: none of them can stand again."""
        self._with(lambda con: self._let_go(con, [(row, found) for row, text in con.execute("select rowid, found from lapses").fetchall()
                                                  if not views.issuperset((found := json.loads(text))["from"])]))

    def _let_go(self, con, rows):
        con.executemany("delete from lapses where rowid = ?", [(row,) for row, _ in rows])
        held = {json.loads(text)["mark"] for (text,) in con.execute("select found from lapses")} if rows else ()
        for mark in {found["mark"] for _, found in rows}.difference(held):
            shutil.rmtree(self.pictures / mark, ignore_errors=True)

    def picture(self, mark, view, how, side):
        return self.pictures / mark / f"{hashlib.sha256(view.encode()).hexdigest()[:24]}-{how}-{side}.jpg"

    def _touch_located(self):
        stamp = self.path.parent / "located.stamp"
        with suppress(OSError):
            stamp.parent.mkdir(parents=True, exist_ok=True)
            write_bytes_atomic(stamp, str(time.time_ns()).encode())

    def located_of(self, anchor: str, window: str, refs: str) -> dict:
        """Cached locator outcomes for this site's reference window: {candidate_pixels: dict | None}."""
        state, key = self._state(), str(self.path)
        with _LOCATED_LOCK:
            kept = _LOCATED.get(key)
            if kept is None or kept[0] != state:
                rows = {}
                if self.path.is_file():
                    for a, w, r, px, found in self._with(
                            lambda con: con.execute("select anchor, window, refs, pixels, found from located where method = ?",
                                                    (int(drawing.LOCATE),)).fetchall()):
                        rows.setdefault((a, w, r), {})[px] = json.loads(found) if found else None
                kept = _LOCATED[key] = (state, rows)
        return kept[1].get((anchor, window, refs), {})

    def add_located(self, anchor: str, window: str, refs: str, rows) -> None:
        """Persist locator hits and misses (`None`) and bump `located.stamp` so site trial caches refresh."""
        if not rows:
            return
        method = int(drawing.LOCATE)
        payload = [(method, anchor, window, refs, px, None if found is None else json.dumps(found, sort_keys=True))
                   for px, found in rows]
        self._with(lambda con: con.executemany("insert or replace into located values (?, ?, ?, ?, ?, ?)", payload))
        self._touch_located()


# ---------------------------------------------------------------- a person's words

def answer(ws, site, day: str, view=None, take_back: bool = False, why=None, by=None, modality=None) -> dict:
    """A person's word on a day of the time-lapse of a site, one of photo_sites.index's: show this `view` for it; or, with
    none, leave the day out; or `take_back` what was said of it. It takes the place of what was said there before, and
    changes no other site. Returns {"changed": n, "undo": steps}, the steps being what `put_back` takes."""
    photo_sites._person("chooses the pictures of a time-lapse: run it in your own terminal")
    if not isinstance(day, str) or not DAY.fullmatch(day):
        raise CollatorError("Name a day as 2026-05-03.")
    if take_back and view is not None:
        raise CollatorError("Choose a picture or take the word back, not both.")
    instruments = {row.get("modality") for row in site["views"]}
    if view and not modality:
        modality = next((row.get("modality") for row in site["views"] if row["view"] == view), None)
    if modality is not None and not isinstance(modality, str):
        raise CollatorError("Choose the instrument for this time-lapse.")
    if (modality and modality not in instruments) or (not modality and len(instruments) > 1):
        raise CollatorError("Choose the instrument for this time-lapse.")
    if modality and view and not any(row["view"] == view and row.get("modality") == modality for row in site["views"]):
        raise CollatorError("Choose a picture from this instrument.")
    if not take_back and not any(row["day"] == day and view in (None, row["view"]) and (not modality or row.get("modality") == modality)
                                 for row in _dated(site)):
        raise CollatorError("That is not a picture of that day lined up with this site." if view else "This site has no picture of that day.")
    return _say(ws, site, day, view, take_back, records._why(why or SAID["back" if take_back else "shown" if view else "out"]), by, modality)


def follow(ws, site, was: str, view: str, why=None, by=None) -> dict:
    """The word on the day that `was` was to show, if there is one, goes over to `view`: another moment of the same clip,
    put in its place. It may still have to be lined up."""
    photo_sites._person("chooses the pictures of a time-lapse: run it in your own terminal")
    source, before = parse_view(was)
    target, after = parse_view(view)
    if source != target or before is None or after is None:
        return {"changed": 0, "undo": []}
    day = next((day for day, word in site["said_days"].items() if word == was), None)
    if day is None or not any((row["view"], row["day"]) == (view, day) for row in site["views"]):
        return {"changed": 0, "undo": []}
    return _say(ws, site, day, view, False, records._why(why or SAID["shown"]), by)


def _say(ws, site, day, view, take_back, why, by, modality=None) -> dict:
    members = [row for row in _members(site) if not modality or row.get("modality") == modality]
    there = [row for row in members if row["day"] == day]
    core = {row["view"] for row in site["views"] if row["core"]}
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        if view is not None and (state[parse_view(photo_sites._asked(ws, state, [view])[0])[0]]["capture"]["captured_at"] or "")[:10] != day:
            raise CollatorError("That picture was not taken on that day.")
        on_days = photo_sites._day_words(state)
        held, show = photo_sites._said_days(on_days, members, core).get(day, []), None if take_back else view is not None
        frames = photo_sites._said_frames(on_days, members, core, modality)
        cleared_frames = [v for v, words in sorted(frames.items()) if words[0]["show"] is False
                          and (words[0]["day"] == day if take_back else v == view)]
        same_day = (held[0]["show"], held[0]["show"] and held[0]["view"]) == (show, show and view) if held else show is None
        if same_day and not cleared_frames:
            return {"changed": 0, "undo": []}
        # A word said of this site alone goes. Two sites that were one, or that a picture went between, may both follow
        # one word: it stays for the other, and a later one outranks it here.
        local = {row["view"] for row in members if row["core"]}
        changes = []
        if not same_day:
            own = [word for word in held if photo_sites._said_at(word, core) and local.issuperset(word["of"])]
            changes.extend((word["view"], LAPSE, str(word["change"]), None) for word in own)
            if show is not None or len(own) < len(held):
                stands = view or max(there, key=lambda row: (row["core"], bool(row["fit"]) or row["view"] == site["anchor"], _clear(row)))["view"]
                changes.append((stands, LAPSE, str(records.next_change(ws)), {
                    "at": [row["view"] for row in site["views"] if row["core"]][:NAMED], "day": day, "show": show, "of": [row["view"] for row in there if row["core"]], "among": [row["view"] for row in there if not row["core"]]}))
        for v in cleared_frames:
            words = frames[v]
            own_f = [word for word in words if photo_sites._said_at(word, core) and local.issuperset(word["of"])]
            changes.extend((word["view"], LAPSE, str(word["change"]), None) for word in own_f)
            if len(own_f) < len(words):
                changes.append((v, LAPSE, str(records.next_change(ws)), {
                    "at": [row["view"] for row in site["views"] if row["core"]][:NAMED], "day": day, "only": True, "show": None,
                    "of": [v] if v in core else [], "among": [] if v in core else [v], **({"modality": modality} if modality else {})}))
        return _recorded(ws, state, changes, site["anchor"], why, by)


def exclude(ws, items, show: bool = False, why=None, by=None, modality=None) -> dict:
    """Remove individual frames (`show=False`) from a time-lapse or put removed frames back (`show=True`). `items` are
    (site, day, view) tuples so several frames across a combined timeline can be updated and undone in one step."""
    photo_sites._person("chooses the pictures of a time-lapse: run it in your own terminal")
    if not isinstance(items, list) or not items or type(show) is not bool:
        raise CollatorError("Choose at least one frame of the time-lapse.")
    if modality is not None and not isinstance(modality, str):
        raise CollatorError("Choose the instrument for this time-lapse.")
    checked, seen_stills = [], {}
    for site, day, view in items:
        if not isinstance(day, str) or not DAY.fullmatch(day):
            raise CollatorError("Name a day as 2026-05-03.")
        instruments = {row.get("modality") for row in site["views"]}
        site_key = site.get("id") or site["anchor"]
        if view is None:
            if not show:
                raise CollatorError("Choose a frame of the time-lapse.")
            mod = modality
            if (mod and mod not in instruments) or (not mod and len(instruments) > 1):
                raise CollatorError("Choose the instrument for this time-lapse.")
            sub = for_instrument(site, mod) if mod else site
            if sub.get("said_days", {}).get(day) != OUT and not any(
                    r["day"] == day and (not mod or r.get("modality") == mod) for r in _members(site)):
                raise CollatorError("This site has no picture of that day.")
            checked.append((site, site_key, day, None, mod))
            continue
        if not isinstance(view, str):
            raise CollatorError("Choose a frame of the time-lapse.")
        sid = parse_view(view)[0]
        mod = modality or next((row.get("modality") for row in site["views"] if row["view"] == view or parse_view(row["view"])[0] == sid), None)
        if (mod and mod not in instruments) or (not mod and len(instruments) > 1):
            raise CollatorError("Choose the instrument for this time-lapse.")
        known = {row["view"]: row for row in _dated(site) if not mod or row.get("modality") == mod}
        if view not in known:
            if site_key not in seen_stills:
                standing = _standing(ws, site)
                seen_stills[site_key] = standing["stills"] if standing else {}
            known.update((k, r) for k, r in seen_stills[site_key].items() if not mod or r.get("modality") == mod)
        if show and view not in known:
            sub = for_instrument(site, mod) if mod else site
            if sub.get("out_frames", {}).get(view) == day:
                known[view] = {"view": view, "day": day}
        if view not in known or known[view]["day"] != day:
            raise CollatorError("That is not a picture of that day lined up with this site.")
        checked.append((site, site_key, day, view, mod))
    why = records._why(why or SAID["frame_back" if show else "frame_out"])
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        on_days = photo_sites._day_words(state)
        changes, anchors, seen_frames, lifted_days = [], {}, set(), set()
        for site, site_key, day, view, mod in checked:
            members = [row for row in _members(site) if not mod or row.get("modality") == mod]
            core = {row["view"] for row in site["views"] if row["core"]}
            local = {row["view"] for row in members if row["core"]}
            at_head = [row["view"] for row in site["views"] if row["core"]][:NAMED]
            held_day = photo_sites._said_days(on_days, members, core).get(day, [])
            if view is None:
                if (site_key, mod, day) in lifted_days:
                    continue
                lifted_days.add((site_key, mod, day))
                if held_day and held_day[0]["show"] is False:
                    there = [row for row in members if row["day"] == day]
                    own_d = [w for w in held_day if photo_sites._said_at(w, core) and local.issuperset(w["of"])]
                    for w in own_d:
                        changes.append((w["view"], LAPSE, str(w["change"]), None))
                        anchors[w["view"], str(w["change"])] = site["anchor"]
                    if len(own_d) < len(held_day) and there:
                        stands = max(there, key=lambda row: (row["core"], bool(row["fit"]) or row["view"] == site["anchor"], _clear(row)))["view"]
                        num = str(records.next_change(ws))
                        changes.append((stands, LAPSE, num, {
                            "at": at_head, "day": day, "show": None,
                            "of": [row["view"] for row in there if row["core"]], "among": [row["view"] for row in there if not row["core"]]}))
                        anchors[stands, num] = site["anchor"]
                continue
            if (site_key, mod, view) in seen_frames:
                continue
            seen_frames.add((site_key, mod, view))
            if (state[parse_view(photo_sites._asked(ws, state, [view])[0])[0]]["capture"]["captured_at"] or "")[:10] != day:
                raise CollatorError("That picture was not taken on that day.")
            held_frame = photo_sites._said_frames(on_days, members, core, mod).get(view, [])
            if not show:
                if not (held_frame and held_frame[0]["show"] is False):
                    own_f = [w for w in held_frame if photo_sites._said_at(w, core) and local.issuperset(w["of"])]
                    for w in own_f:
                        changes.append((w["view"], LAPSE, str(w["change"]), None))
                        anchors[w["view"], str(w["change"])] = site["anchor"]
                    num = str(records.next_change(ws))
                    changes.append((view, LAPSE, num, {
                        "at": at_head, "day": day, "only": True, "show": False,
                        "of": [view] if view in core else [], "among": [] if view in core else [view], **({"modality": mod} if mod else {})}))
                    anchors[view, num] = site["anchor"]
                if held_day and held_day[0]["show"] and held_day[0]["view"] == view and (site_key, mod, day) not in lifted_days:
                    lifted_days.add((site_key, mod, day))
                    there = [row for row in members if row["day"] == day]
                    own_d = [w for w in held_day if photo_sites._said_at(w, core) and local.issuperset(w["of"])]
                    for w in own_d:
                        changes.append((w["view"], LAPSE, str(w["change"]), None))
                        anchors[w["view"], str(w["change"])] = site["anchor"]
                    if len(own_d) < len(held_day) and there:
                        stands = max(there, key=lambda row: (row["core"], bool(row["fit"]) or row["view"] == site["anchor"], _clear(row)))["view"]
                        num = str(records.next_change(ws))
                        changes.append((stands, LAPSE, num, {
                            "at": at_head, "day": day, "show": None,
                            "of": [row["view"] for row in there if row["core"]], "among": [row["view"] for row in there if not row["core"]]}))
                        anchors[stands, num] = site["anchor"]
            else:
                if held_frame and held_frame[0]["show"] is False:
                    own_f = [w for w in held_frame if photo_sites._said_at(w, core) and local.issuperset(w["of"])]
                    for w in own_f:
                        changes.append((w["view"], LAPSE, str(w["change"]), None))
                        anchors[w["view"], str(w["change"])] = site["anchor"]
                    if len(own_f) < len(held_frame):
                        num = str(records.next_change(ws))
                        changes.append((view, LAPSE, num, {
                            "at": at_head, "day": day, "only": True, "show": None,
                            "of": [view] if view in core else [], "among": [] if view in core else [view], **({"modality": mod} if mod else {})}))
                        anchors[view, num] = site["anchor"]
        if not changes:
            return {"changed": 0, "undo": []}
        return _recorded(ws, state, changes, anchors, why, by)


def put_back(ws, steps, why=None, by=None) -> dict:
    """What an answer changed, as it was before: `steps` is its "undo", [{"view", "anchor", "word", "stands"}], each a word by
    its number, the picture it is kept with, the anchor of the site it was changed at, and whether it is to stand again.
    The word itself is read from the log, so it comes back whole, whatever has become of its pictures."""
    photo_sites._person("chooses the pictures of a time-lapse: run it in your own terminal")
    if not isinstance(steps, list) or not steps or not all(
            isinstance(step, dict) and [type(step.get(key)) for key in ("view", "anchor", "word", "stands")] == [str, str, int, bool] for step in steps):
        raise CollatorError("Name what to put back by the steps an answer came with.")
    why = records._why(why or SAID["undo"])
    with ws.writing():
        ws = open_workspace(ws.root)
        state, changes, anchors = {}, [], {}
        for step in steps:
            view, sid = step["view"], parse_view(step["view"])[0]
            if sid not in state:
                state.update(media._replay(ws, sid))
            if sid not in state:
                raise CollatorError(f"Nothing was ever said of {sid}.")
            changes.append((view, LAPSE, str(step["word"]), _word(ws, view, str(step["word"])) if step["stands"] else None))
            anchors[view, str(step["word"])] = step["anchor"]
        return _recorded(ws, state, changes, anchors, why, by)


def _word(ws, view, number) -> dict:
    for entry in store.history_entries(ws, "media:" + parse_view(view)[0]):
        if entry["op"] == "media" and entry["action"] == photo_sites.SITE:
            word = entry["data"]["views"].get(view, {}).get(LAPSE, {}).get(number)
            if word:
                return word
    raise CollatorError(f"Change {number} said nothing of a day of that picture.")


def _recorded(ws, state, changes, anchor, why, by) -> dict:
    stood = {(view, number): number in photo_sites._said(state[parse_view(view)[0]]).get(view, {}).get(LAPSE, {}) for view, _, number, _ in changes}
    photo_sites._record(ws, state, changes, why, by)
    at = anchor if isinstance(anchor, dict) else {}
    return {"changed": len(stood), "undo": [{"view": view, "anchor": at.get((view, number), anchor), "word": int(number), "stands": was}
                                            for (view, number), was in stood.items()]}


# ---------------------------------------------------------------- the time-lapse of a site

def _members(site):
    """Candidate crops are for the time-lapse alone. They never become matches on the site."""
    return [*site["views"], *site.get("lapse_trials", ())]


def _dated(site) -> list:
    """The views a day can be shown by, oldest first: dated, lined up with the anchor, and no copy of another."""
    return sorted((view for view in _members(site) if view["day"] and not view["repeats"] and (view["fit"] or view["view"] == site["anchor"])),
                  key=lambda view: (view["when"], view["view"]))


def _by_day(views) -> dict:
    out = {}
    for view in views:
        out.setdefault(view["day"], []).append(view)
    return out


def _clear(view) -> tuple:
    return view["best_of_day"], (view["covers"] or 0) * (0.25 + (view["sharp"] or 0)), view["view"]


def _words(site, by_day) -> dict:
    """What a person said of the days there are pictures of: {day: view | OUT}. A word for a picture that is no longer
    lined up here says nothing."""
    return {day: word for day, word in sorted(site.get("said_days", {}).items())
            if day in by_day and (word == OUT or any(view["view"] == word for view in by_day[day]))}


def _chosen(words) -> dict:
    return {day: word for day, word in words.items() if word != OUT}


def _asked_of(site) -> str:
    """What a time-lapse is worked out from, in one short name: the views there are, how each lies on the anchor, the
    site's own window, and the pictures a person chose. A day a person left out is only taken away from what was found,
    unless there are more days than are studied, where another is looked at in its place."""
    views = _dated(site)
    rows = [[view["view"], view["when"], view.get("modality"), [[round(v, 6) for v in view["fit"][key]] for key in ("a", "b")] + [bool(view["fit"].get("mirror"))] if view["fit"] else None,
             *(["by its place"] if view.get("by_place") else [])] for view in views]
    window, by_day = [site["window"][photo_sites.CLOSE], site["window"]["set_by"] == "person"], _by_day(views)
    words = _words(site, by_day)
    chosen = _chosen(words)
    frames = any(view.get("kind") == "still" and view["day"] not in chosen and view["fit"] and not view["fit"].get("mirror") for view in views)
    decisions = sorted((words if len(by_day) > MOST else chosen).items())
    if site.get("instrument_days"):
        decisions = {}
        for name, group in _by_instrument(views).items():
            days = _by_day(group)
            said = _words(for_instrument(site, name), days)
            decisions[name] = said if len(days) > MOST else _chosen(said)
    return _digest([drawing.METHOD, WIDE, MOST, site["anchor"], window, rows, decisions,
                    *([["frames", photo_frames.BEST_APART_MS, TRIES]] if frames else []),
                    *([["locate_uncached", site["locate_uncached"]]] if site.get("locate_uncached", 0) > 0 else [])])[:24]


def _filed(ws, site) -> str:
    """What a time-lapse is kept under: what it is worked out from, and what is known of the frames of the clips."""
    return _digest([_asked_of(site), photo_frames.mark(ws, site)])[:24]


def _adjusted(how):
    """Both measured grids are required, including when the comparison view is requested."""
    for name, n, axes in (("bend", 5, "xy"), ("light", 4, "rgb")):
        grid = how.get(name) if isinstance(how, dict) else None
        if not isinstance(grid, dict) or type(grid.get("n")) is not int or grid["n"] != n:
            return False
        for axis in axes:
            values = grid.get(axis)
            if not isinstance(values, list) or len(values) != n * n or not all(type(x) in (int, float) and abs(x) < 64 for x in values):
                return False
    return True


def _saved(text):
    try:
        found = json.loads(text)
        if not isinstance(found.get("stills"), dict):
            return None
        if any(not _adjusted(row.get("how")) for row in (*found["pictures"], *found.get("alternates", ()))):
            return None
        return found
    except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
        return None


def _standing(ws, site):
    """The time-lapse of a site as it stands, or None before any is worked out. Until one is worked out for the views and
    the words there are now, the one that comes nearest stands, and is `behind`: of those made from views that are all
    still here, the one made with most of the same choices, then from the most views, then last."""
    views = _dated(site)
    rows, by_day, asked = {view["view"]: view for view in views}, _by_day(views), _filed(ws, site)
    kept, words = Kept(ws).of(site["anchor"]), _words(site, by_day)
    now = next((_saved(text) for one, text in kept if one == asked), None)
    if now is not None:
        found = now
    elif any(view.get("modality") for view in views):
        # After an instrument correction even a prior match of the same views can use the wrong reference.
        return None
    else:
        chosen = _chosen(words).items()
        found = max((one for _, text in kept if (one := _saved(text)) is not None
                     and one.get("ordinary") and rows.keys() >= set(one["from"])),
                    key=lambda one: (-len(one["chosen"].items() ^ chosen), len(one["from"])), default=None)
    if found is None:
        return None
    rows = {**found["stills"], **rows}

    def slot(row):
        return row["day"], row.get("modality") or ""

    slots = {}
    for view in views:
        slots.setdefault(slot(view), []).append(view)
    shown = {slot(rows[entry["view"]]): entry for entry in found["pictures"]}
    alts = {}
    for entry in found.get("alternates", ()):
        alts.setdefault(slot(rows[entry["view"]]), []).append(entry)
    left = {slot(rows[entry["view"]]): entry for entry in found["left_out"]}
    out = {"behind": now is None, "of": found["mark"], "window": found["window"], "stills": found["stills"],
           "pictures": [], "alternates": [], "removed": [], "left_out": []}
    for key in sorted(slots):
        refused = set(site.get("instrument_frames", {}).get(key[1], site.get("out_frames", {})))
        candidates = ([shown[key]] if key in shown else []) + alts.get(key, [])
        dropped = [entry for entry in candidates if entry["view"] in refused]
        out["removed"].extend({**entry, "said": True} for entry in dropped)
        kept = [entry for entry in candidates if entry["view"] not in refused]
        word = site.get("instrument_days", {}).get(key[1], words).get(key[0])
        if word and word != OUT and (word in refused or word not in rows or slot(rows[word]) != key):
            word = None
        if word and word != OUT:
            chosen_idx = next((i for i, e in enumerate(kept) if e["view"] == word), None)
            if chosen_idx:
                kept = [kept[chosen_idx], *kept[:chosen_idx], *kept[chosen_idx + 1:]]
        if kept and word != OUT:
            out["pictures"].append({**kept[0], "said": word == kept[0]["view"]})
            out["alternates"].extend({**entry, "said": False} for entry in kept[1:])
            continue
        frame_out = word != OUT and (bool(dropped) or (bool(refused) and all(v["view"] in refused for v in slots[key])))
        if frame_out and not dropped:
            out["removed"].append({"view": max(slots[key], key=_clear)["view"], "said": True})
        entry = (dropped[0] if dropped else None) or shown.get(key) or left.get(key) or {"view": max(slots[key], key=_clear)["view"], "why": "new"}
        if word == OUT or frame_out:
            entry = {"view": entry["view"], "why": "said", **({"frame_out": True} if frame_out else {})}
        elif word and now is None:
            entry = {"view": word, "why": "coming"}
        out["left_out"].append({**entry, "said": word is not None or frame_out})
    parts = [found["mark"], [entry["view"] for entry in out["pictures"]]]
    if out["removed"]:
        parts.append([entry["view"] for entry in out["alternates"]])
    out["mark"] = _digest(parts)[:12]
    return out


def of(ws, site) -> dict:
    """The time-lapse of a site, as the reader it was worked out for sees it (`site` is one of photo_sites.index's), or
    None where fewer than LEAST days have a picture:

        {"ready": True,                  # False before one is worked out; then only "days" is given
         "behind": False,                # True where the site or a person's words changed since, and another is to come
         "mark": "5f0c2a9b17de",         # names these pictures and how each is drawn: another choice has another mark
         "window": [l, t, w, h],         # the square shown, in fractions of the anchor's picture
         "days": 26,                     # days with a dated picture lined up here
         "first": "2026-03-22", "last": "2026-10-01",    # of the pictures shown
         "pictures": [{                  # oldest first, one a day
             "view": "src-…#image" | "src-…#frame:12340", "source": "src-…", "at_ms": None | 12340,
             "kind": "photo" | "close" | "still", "when": "2026-03-22T08:12:40", "day": "2026-03-22",
             "of": 14,                   # pictures there are of that day
             "frame": False,             # whether it is a frame of a clip that is not among the site's own views
             "said": False}],            # whether a person chose it
         "left_out": [{                  # the days not shown, oldest first, each with the best picture there is of it
             "day": "2026-04-02", "view": "src-…#image", "source": "src-…", "at_ms": None, "kind": "photo",
             "of": 3, "why": "part",     # one of WHY
             "said": False}]}            # whether a person said anything of that day"""
    by_day = _by_day(_dated(site))
    if len(by_day) < LEAST:
        return None
    standing = _standing(ws, site)
    if standing is None:
        return {"ready": False, "days": len(by_day)}
    own = {view["view"]: view for views in by_day.values() for view in views}
    rows = {**standing["stills"], **own}

    def row(entry, *more):
        view, frame = rows[entry["view"]], entry["view"] not in own
        return {**{key: view[key] for key in ("view", "source", "at_ms", "kind", "when", "day")}, "of": len(by_day[view["day"]]) + frame, "frame": frame, **{key: entry[key] for key in ("said", *more)}}

    shown = [row(entry) for entry in standing["pictures"]]
    left = [{**row(entry, "why"), **({"frame_out": True} if entry.get("frame_out") else {})} for entry in standing["left_out"]]
    alternates = [row(entry) for entry in standing["alternates"]]
    removed = [row(entry) for entry in standing.get("removed", ())]
    return {"ready": True, "behind": standing["behind"], "mark": standing["mark"], "window": standing["window"], "days": len(by_day),
            "first": shown[0]["day"] if shown else None, "last": shown[-1]["day"] if shown else None, "pictures": shown, "alternates": alternates, "left_out": left,
            **({"removed": removed} if removed else {})}


def _held(ws, site, mark) -> dict:
    """The time-lapse with this mark, or a refusal where another stands now."""
    standing = _standing(ws, site)
    if standing is None or standing["mark"] != mark:
        raise CollatorError("This time-lapse has changed since. Open it again.")
    return standing


# ---------------------------------------------------------------- working one out

def _spread(by_day, words, shown=()) -> set:
    """The days to study: all of them, or where there are more than MOST, those `shown` already, one of each stretch of
    the others that a person did not leave out, and each a person chose a picture for."""
    if len(by_day) <= MOST:
        return set(by_day)
    days, chosen = [day for day in sorted(by_day) if words.get(day) != OUT], set(_chosen(words))
    if len(days) <= MOST:
        return set(days)
    stay = set(shown).intersection(days)
    days, most = [day for day in days if day not in stay], max(0, MOST - len(stay))
    cuts = [round(n * len(days) / most) for n in range(most + 1)] if most else []
    return {max(days[a:b], key=lambda day: _clear(max(by_day[day], key=_clear))) for a, b in zip(cuts, cuts[1:])} | stay | chosen


def _laid(asked, box) -> dict:
    """Where a box in a window lies on a view, from where the window does. The box is a left, a top, and a side."""
    corner, across, down = asked["corner"], asked["across"], asked["down"]
    return {"corner": [corner[i] + box[0] * across[i] + box[1] * down[i] for i in (0, 1)], "across": [box[2] * v for v in across], "down": [box[2] * v for v in down]}


def _stills(ws, site, day, views, tried=None) -> list:
    """The best frames of a day's clips that are not among the site's own views, as far as they are known. Each is of a clip
    that the site has a view of that day from, so that whoever is shown the site may see it."""
    instruments = {v["source"]: v.get("modality") for v in views if v["kind"] == "still"}
    own, clips = {view["view"] for view in views}, set(instruments)
    if not clips:
        return []
    if tried is not None:
        own.update(tried)
    try:
        best = photo_frames.best(ws, site, day) if tried is None else photo_frames.best(ws, site, day, clips=clips, tried=own)
    except (CollatorError, OSError):  # the day is shown by its own views
        return []
    return [{**{key: one[key] for key in ("view", "source", "at_ms", "kind", "when", "day", "fit")},
             **({"modality": word} if (word := instruments[one["source"]]) else {})}
            for one in best if one["view"] not in own and one["source"] in clips]


def _studied(views, asked, box=None, stay=()) -> tuple:
    """What the helper finds for these views, `asked` of it by name, with the window that is given in `box`, and those that
    are to `stay` shown: (the square to show, {day: (view, how it is evened)}, {day: (view, why it is not
    shown)}, those that did not open, other qualified pictures in that window)."""
    order = {day: n for n, day in enumerate(sorted({view["day"] for view in views}))}
    found = drawing.study([(asked[view["view"]][0], order[view["day"]], asked[view["view"]][1], *([True] if view["view"] in stay else [])) for view in views], WIDE, box)

    def adjusted(rows):
        for one in rows:
            if _adjusted(one):
                yield views[one["at"]], {"bend": one["bend"], "light": one["light"]}

    best = {view["day"]: (view, how) for view, how in adjusted(found["pictures"])}
    others = [(view, how) for view, how in adjusted(found.get("alternates", ())) if view["day"] in best and view["kind"] != "still"]
    return (found["box"], best, {views[one["at"]]["day"]: (views[one["at"]], one["why"]) for one in found["left_out"]},
            [views[at]["view"] for at in found["missed"]], others)


def _when(view) -> tuple:
    return view["when"], view["at_ms"] or 0, view["view"]


def locate_plan(ws, site, views, cards, charts, excluded_views=(), sites=()) -> dict | None:
    """Cached sub-region locator hits and remaining uncached candidates for a placed ordinary site."""
    place = site.get("place") or {}
    region, side = place.get("region"), place.get("side")
    chart = charts.get(site.get("map"))
    if site.get("kind") != "photo" or not region or place.get("conflict") or chart is None or chart.whole(region):
        return None
    if site["anchor"] not in views:
        return None
    lined_own = [row for row in site["views"]
                 if not row.get("repeats") and (row["fit"] or row["view"] == site["anchor"]) and row["view"] in views]
    if not lined_own:
        return None
    anchor_aspect = views[site["anchor"]]["aspect"]
    close = site["window"][photo_sites.CLOSE]
    _, wide_box = wide_window(close, anchor_aspect)
    refs = sorted(lined_own, key=lambda r: (
        r["view"] != site["anchor"], not r.get("core"), -(r.get("covers") or 0.0), -(r.get("sharp") or 0.0), r["view"]
    ))[:4]
    ref_views, ref_specs = [], []
    for r in refs:
        c, ac, dn = photo_fits.corners(r["fit"], wide_box, r["fit"]["aspects"] if r["fit"] else [anchor_aspect] * 2)
        ref_views.append((r["view"], c, ac, dn))
        ref_specs.append([views[r["view"]]["pixels"], [[round(x, 5) for x in p] for p in (c, ac, dn)]])
    anchor_px = views[site["anchor"]]["pixels"]
    window_key = _digest([round(v, 5) for v in close])[:16]
    refs_key = _digest(ref_specs)[:16]

    under_r = chart.under(region)
    above_r = chart.above(region)
    parent = above_r[0] if above_r and not chart.whole(above_r[0]) else None
    related = chart.under(parent) if parent else under_r

    lined_keys = {row["view"] for row in lined_own}
    lined_stays = {photo_sites._stay(views[row["view"]]) for row in lined_own}
    unlined_here = {row["view"] for row in site["views"] if row["view"] not in lined_keys and not row.get("repeats")}
    own_days = {row["day"] for row in lined_own if row.get("day")}
    refused = set(site.get("refused", ())) | set(excluded_views)
    if sites:
        confirmed_cores = {}
        for other in sites:
            p = other.get("place") or {}
            if other.get("kind") == "photo" and p.get("region") and not p.get("conflict") and p.get("basis") == "said":
                for row in other["views"]:
                    if row.get("core") and (row["fit"] or row["view"] == other["anchor"]):
                        confirmed_cores.setdefault(row["view"], set()).add((other["map"], p["region"]))
        refused |= {
            view for view, regs in confirmed_cores.items()
            if all(m != site["map"] or (r not in under_r and region not in chart.under(r)) for m, r in regs)
        }
        refused |= {
            row["view"] for other in sites
            if other["anchor"] != site["anchor"]
            and refused.intersection(r["view"] for r in other["views"] if r.get("core") or r["view"] == other["anchor"])
            for row in other["views"]
        }

    by_clip = {}
    for v in views.values():
        if v["kind"] == "still" and v["when"] and (v["map"], v["subject"]) == (site["map"], site["subject"]):
            track_key = (v["source"], v.get("track"))
            prev = by_clip.get(track_key)
            if prev is None or ((v.get("sharp") or 0.0), v["view"]) > ((prev.get("sharp") or 0.0), prev["view"]):
                by_clip[track_key] = v
    chosen_stills = set()
    per_source = {}
    for (_, _), v in by_clip.items():
        per_source.setdefault(v["source"], []).append(v)
    for group in per_source.values():
        group.sort(key=lambda v: (-(v.get("sharp") or 0.0), v["at_ms"] or 0, v["view"]))
        chosen_stills.update(v["view"] for v in group[:6])

    def side_ok(p):
        return p.get("side") in (None, side) and (side is None or side not in p.get("not", ()))

    ranked = []
    bases = photo_sites.BASES
    for key, v in views.items():
        if key in lined_keys or key in refused or not v["when"]:
            continue
        if (v["map"], v["subject"]) != (site["map"], site["subject"]) or v.get("group", v["kind"]) != "photo":
            continue
        if photo_sites._stay(v) in lined_stays:
            continue
        if v["kind"] == "still" and key not in chosen_stills and key not in unlined_here:
            continue
        card = cards.get(v["source"])
        if card is None or (key not in unlined_here and not photo_sites._eligible(card)):
            continue
        places = card.get("places", ())
        direct = [p["basis"] for p in places if p.get("region") in under_r and side_ok(p)]
        direct_basis = min(direct, key=lambda b: bases.index(b) if b in bases else len(bases)) if direct else None
        if key in unlined_here:
            tier = 0
        elif direct_basis is not None:
            tier = 1
        elif parent is not None and any(p.get("region") == parent and side_ok(p) for p in places):
            tier = 2
        elif parent is not None and any(p.get("region") in related and side_ok(p) for p in places):
            tier = 3
        elif v["kind"] == "still" and not places:
            tier = 4
        else:
            continue
        ranked.append((tier, v["when"][:10] in own_days, -(v.get("sharp") or 0.0), key, v, direct_basis))

    ranked.sort(key=lambda item: item[:4])
    cached = Kept(ws).located_of(anchor_px, window_key, refs_key)
    hits, uncached = [], []
    for _, _, _, key, v, direct_basis in ranked[:MOST_LOCATE]:
        px = v["pixels"]
        if px in cached:
            found = cached[px]
            if found is not None:
                fit = photo_fits.fit_from_corners(
                    found["corner"], found["across"], wide_box, [v["aspect"], anchor_aspect],
                    sure=round(float(found.get("alike", 0.5)), 3), points=int(found.get("hits", 0)),
                    by_chance=0.0, basis="located",
                )
                hits.append((v, direct_basis, fit))
        else:
            guess = None
            if key in unlined_here:
                c, ac, dn = photo_fits.corners(None, wide_box, [v["aspect"], anchor_aspect])
                guess = {"corner": list(c), "across": list(ac), "down": list(dn)}
            uncached.append((v, guess))
    return {"anchor": anchor_px, "window": window_key, "refs": refs_key, "wide_box": wide_box,
            "ref_views": ref_views, "hits": hits, "uncached": uncached}


def _locate_site(ws, site) -> list:
    """Locate uncached sub-region and video-still candidates for `site`, persist verified outcomes, and refresh `site`.
    Returns candidate or reference views that could not be opened or decoded right now so they remain retryable."""
    all_sites = photo_sites.index(ws)["sites"]
    current = next((s for s in all_sites if s["id"] == site.get("id") or s["anchor"] == site["anchor"]), site)
    every = media._state(ws)
    metas, _ = photo_regions.visible(ws, every)
    metas = {sid: meta for sid, meta in metas.items() if sid in every}
    state = {sid: every[sid] for sid in metas}
    cards, _ = photo_sites._regions(ws, metas, state)
    views = photo_sites._views(ws, state, metas, cards)
    photo_sites._sharpness(views, photo_sites._readings_kept(ws, photo_fits.Kept(ws))[0])
    words, _, _ = photo_sites._spoken(state, views)
    core = {row["view"] for row in current["views"] if row.get("core")} | {current["anchor"]}
    refused = {other for (one, two), word in words.items() if word == "apart"
               for here, other in ((one, two), (two, one)) if here in core}
    charts = {**region_maps.installed(ws), photo_regions.FREE: photo_regions._Free()}
    plan = locate_plan(ws, current, views, cards, charts, refused, sites=all_sites)
    missed = []
    if plan and plan["uncached"]:
        originals, store_kept = media._Originals(ws), Kept(ws)
        references = []
        for view, c, ac, dn in plan["ref_views"]:
            sid = parse_view(view)[0]
            try:
                path = photo_fits.path_of(ws, view, metas[sid], originals)
                references.append({"path": str(path), "corner": list(c), "across": list(ac), "down": list(dn)})
            except (CollatorError, OSError):
                missed.append(view)
        # Never persist negative matches under `plan["refs"]` unless the full planned reference set was readable.
        if len(references) == len(plan["ref_views"]) and references:
            pending = []
            for v, guess in plan["uncached"]:
                try:
                    path = photo_fits.path_of(ws, v["view"], metas[v["source"]], originals)
                except (CollatorError, OSError):
                    missed.append(v["view"])
                    continue
                job = {"path": str(path), "least_pixels": LOCATE_LEAST_PIXELS}
                if guess is not None:
                    job["guess"] = {"path": str(path), **guess}
                pending.append((v["view"], v["pixels"], job))
            for start in range(0, len(pending), LOCATE_BATCH):
                batch = pending[start:start + LOCATE_BATCH]
                try:
                    found = drawing.locate(references, [job for _, _, job in batch], WIDE)
                except CollatorError:
                    missed.extend(view for view, _, _ in batch if view not in missed)
                    break
                rows = []
                for (view, px, _), res in zip(batch, found):
                    if isinstance(res, dict) and res.get("unread"):
                        if view not in missed:
                            missed.append(view)
                    elif res is None:
                        rows.append((px, None))
                    else:
                        rows.append((px, {
                            "corner": [round(float(x), 6) for x in res["corner"]],
                            "across": [round(float(x), 6) for x in res["across"]],
                            "down": [round(float(x), 6) for x in res["down"]],
                            "alike": round(float(res.get("alike", 0.5)), 4),
                            "hits": int(res.get("hits", 0)),
                        }))
                store_kept.add_located(plan["anchor"], plan["window"], plan["refs"], rows)
        else:
            for v, _ in plan["uncached"]:
                if v["view"] not in missed:
                    missed.append(v["view"])
    refreshed = next((s for s in photo_sites.index(ws)["sites"]
                      if s["id"] == site.get("id") or s["anchor"] == site["anchor"]), None)
    if refreshed is not None:
        site.clear()
        site.update(refreshed)
    elif not missed:
        site.pop("locate_uncached", None)
    return missed


def work_out(ws, site) -> dict | None:
    """Choose a site's pictures, line them up, and keep what was found: {"mark", "window", "pictures": [{"view", "place",
    "how"}], "left_out": [{"view", "why"}], "stills": {view: row} of the frames shown that are none of the site's own
    views, "from": every view of the site it was worked out from, "chosen": {day: view} by a person, "missed": those that
    could not be opened}.

    A site that views were added to by their place is worked out without these first. A day it shows by itself is shown
    still, and by the same picture, except where another choice shows more days."""
    locate_missed = _locate_site(ws, site) if site.get("locate_uncached", 0) > 0 else []
    views = _dated(site)
    if len(_by_day(views)) < LEAST:
        if locate_missed:
            _TRIED[str(ws.cache_dir), _filed(ws, site)] = time.monotonic()
        return None
    filed = _filed(ws, site)
    instruments = _by_instrument(views) or {None: []}
    # Only a shared window must stay fixed across independent instrument fits.
    shared = len(instruments) > 1
    parts = [_solve(ws, for_instrument(site, name), group, shared) for name, group in instruments.items()]
    if shared:
        out = {key: [entry for part in parts for entry in part[key]] for key in ("pictures", "left_out", "alternates", "missed")}
        out.update(window=site["window"][photo_sites.CLOSE], stills={k: v for part in parts for k, v in part["stills"].items()})
    else:
        out = parts[0]
    for view in locate_missed:
        if view not in out["missed"]:
            out["missed"].append(view)
    if out["missed"]:
        _TRIED[str(ws.cache_dir), filed] = time.monotonic()
    out.update(mark=_digest([drawing.METHOD, {key: out[key] for key in ("window", "pictures", "left_out", "alternates")}])[:12],
               chosen=_chosen(_words(site, _by_day(views))))
    out["ordinary"] = not any(instruments)
    out["from"] = [view["view"] for view in views]
    Kept(ws).add(site["anchor"], filed, out)
    _draw_ahead(ws, site)
    return out


def _by_instrument(views):
    instruments = {}
    for view in views:
        instruments.setdefault(view.get("modality"), []).append(view)
    return instruments


def for_instrument(site, name):
    """Keep the site's window and anchor, with only this instrument's choices."""
    if "instrument_days" not in site and "instrument_frames" not in site:
        return site
    out = {**site, "said_days": site.get("instrument_days", {}).get(name, {})}
    out.pop("instrument_days", None)
    out.pop("instrument_frames", None)
    if frames := site.get("instrument_frames", {}).get(name):
        out["out_frames"] = frames
    else:
        out.pop("out_frames", None)
    return out


def _solve(ws, site, views, fixed=False):
    by_day, originals = _by_day(views), media._Originals(ws)
    words = _words(site, by_day)
    chosen, metas = _chosen(words), {sid: sources.load_meta(ws, sid) for sid in {view["source"] for view in views}}
    aspect = next((view["fit"]["aspects"][1] for view in views if view["fit"]), None) or photo_fits._aspect(ws, site["anchor"])
    missed = []

    def made(views, window, box, stay=(), shown=()) -> tuple:
        """(the window, {day: (view, how it is evened, where the window lies on it)}, {day: (view, why it is not shown)}, the days
        studied) for these views, in a window around this one, or in this one alone where a `box` is given."""
        by_day = _by_day(views)
        studied, asked = _spread(by_day, words, shown), {}
        wide, window = wide_window(window, aspect)

        def opened(those) -> list:
            """Those that can be opened now, each asked for by where the window lies on it."""
            out = []
            for view in those:
                try:
                    path = photo_fits.path_of(ws, view["view"], metas[view["source"]], originals)
                except (CollatorError, OSError):  # an original that is gone, was changed, or may not be read, or a clip that does not open now
                    note([view["view"]])
                    continue
                corner, across, down = photo_fits.corners(view["fit"], window, view["fit"]["aspects"] if view["fit"] else [aspect] * 2)
                asked[view["view"]] = {"path": str(path), "corner": list(corner), "across": list(across), "down": list(down)}, chosen.get(view["day"]) == view["view"]
                out.append(view)
            return out

        def note(those):
            missed.extend(view for view in those if view not in missed)

        those, more = [view for view in views if view["day"] in studied], [view for view in stay if view["view"] not in {row["view"] for row in views}]
        those, held = opened(sorted([*those, *more], key=_when) if more else those), {"stay": {view["view"] for view in stay}} if stay else {}
        box, pictures, why, unread, others = _studied(those, asked, box, **held) if those else (_OWN, {}, {}, [], [])
        note(unread)
        # What is shown stays as it is, in its window. Only for a day that shows nothing are the best frames of its clips tried,
        # beside the pictures shown, and they are taken where each of those is shown still. A day a person left out is tried too:
        # it is only taken away from what was found, and is there again once the word is taken back.
        # A still already tried can keep a better frame near it off the list. A last pass omits those already tried.
        for retry in (False, True):
            tried = set(asked).union(missed) if retry else None
            frames = {day: there for day in sorted(studied) if day not in pictures and day not in chosen
                      and (some := _stills(ws, site, day, by_day[day], tried)) and (there := opened(some))}
            if not frames:
                continue
            todo = [frames]
            if len(frames) > 1 and not retry:
                days, groups = list(frames), min(len(frames), TRIES - 1)
                todo += [{day: frames[day] for day in days[n::groups]} for n in range(groups)]
            for n, those in enumerate(todo):
                # With no confirmed pair yet, the original view still has to agree with a replacement frame.
                reference = [view for view, reason in why.values() if reason == "unlike" and view["day"] not in those] if not pictures else []
                beside = sorted([*reference, *(view for view, _ in pictures.values()), *(view for view, _ in others),
                                 *(view for some in those.values() for view in some)], key=_when)
                try:
                    keep = held or ({"stay": {v["view"] for v in reference}} if reference else {})
                    # An alternate must not displace a day's representative while adding a frame to another day.
                    pins = {v["view"]: (asked[v["view"]][0], True) for v, _ in pictures.values()} if others else {}
                    _, tried, _, unread, more_pictures = _studied(beside, {**asked, **pins}, box, **keep)
                except CollatorError:  # what was found without them stands
                    continue
                note(unread)
                if len(tried) < LEAST or (reference and not any(view["day"] in tried for view in reference)):
                    continue
                if len(tried) > len(pictures) and all(day in tried and tried[day][0]["view"] == view["view"] for day, (view, _) in pictures.items()):
                    pictures, others = tried, more_pictures
                    if not n:
                        break
        taken = {day: (view, how, _laid(asked[view["view"]][0], box)) for day, (view, how) in pictures.items()}
        alternates = [{"view": v["view"], "how": how, "place": _laid(asked[v["view"]][0], box)} for v, how in others]
        return photo_sites._box((wide[0] + box[0] * wide[2], wide[1] + box[1] * wide[2], box[2] * wide[2]), aspect), taken, why, studied, alternates

    close, box = site["window"][photo_sites.CLOSE], _OWN if fixed or site["window"]["set_by"] == "person" else None
    own, first, shown = [view for view in views if not view.get("by_place")], None, {}
    if len(own) < len(views) and len(_by_day(own)) >= LEAST:
        first = made(own, close, box)
        shown = {day: view for day, (view, _, _) in first[1].items() if chosen.get(day, view["view"]) == view["view"]}
    window, taken, why, studied, alternates = free = made(views, close, box, shown=shown)

    def lost(taken):
        return any(day not in taken and view["view"] not in missed for day, view in shown.items())

    def count(taken):  # a day shown by another picture than the one a person chose is not shown in the end
        return sum(chosen.get(day, view["view"]) == view["view"] for day, (view, _, _) in taken.items())

    if any((day not in taken or taken[day][0]["view"] != view["view"]) and view["view"] not in missed for day, view in shown.items()):
        try:
            window, taken, why, studied, alternates = made(views, first[0], _OWN, [view for view in shown.values() if view["view"] not in missed], shown)
        except CollatorError:
            taken = {}
        if lost(taken):  # its own, and nothing else
            window, taken, alternates = first[0], {day: first[1][day] for day in shown}, first[4]
            why = {day: (view, "unlike") for day in by_day if day not in taken for view in [max(by_day[day], key=_clear)]} | {day: said for day, said in free[2].items() if day not in taken}
            studied = set(by_day)
        if not lost(free[1]) and count(free[1]) > count(taken):
            window, taken, why, studied, alternates = free
    why = {day: said for day, said in why.items() if day not in taken}  # each with a view of the site's own
    stills = {view["view"]: view for view, *_ in taken.values() if view["view"] not in {row["view"] for row in views}}
    pictures = {day: {"view": view["view"], "place": place, "how": how} for day, (view, how, place) in taken.items()}
    why = {day: {"view": view["view"], "why": reason} for day, (view, reason) in why.items()}
    for day in by_day:
        if day in chosen and pictures.get(day, {}).get("view") != chosen[day]:  # never another one in its place, with nothing said
            pictures.pop(day, None)
            if why.get(day, {}).get("view") != chosen[day]:
                why[day] = {"view": chosen[day], "why": "lost"}
        elif day not in pictures and day not in why:
            why[day] = {"view": max(by_day[day], key=_clear)["view"], "why": "unread" if day in studied else "near"}
    accepted = {v["view"] for v in views if v["day"] in pictures}
    return {"window": window, "pictures": [pictures[day] for day in sorted(pictures)], "left_out": [why[day] for day in sorted(why)],
            "alternates": [r for r in alternates if r["view"] in accepted], "stills": stills, "missed": missed}


def _draw_ahead(ws, site):
    """The pictures as they are shown first, drawn before anyone asks. One that cannot be drawn is refused when it is."""
    store, standing = Kept(ws), _standing(ws, site)
    if standing is None or len(standing["pictures"]) < LEAST:
        return
    todo = [entry for entry in standing["pictures"] if not store.picture(standing["of"], entry["view"], NORMALIZED, SIDE).is_file()]
    if todo:
        with suppress(CollatorError, OSError):
            _draw(ws, standing, todo, NORMALIZED, SIDE)


# ---------------------------------------------------------------- pictures

def _asked(ws, entry, how, metas, originals=None) -> dict:
    """A picture of a time-lapse as the helper is asked for it (extractors/lapse.py)."""
    view = entry["view"]
    return {"path": str(photo_fits.path_of(ws, view, metas[parse_view(view)[0]], originals)), **entry["place"], **(entry["how"] if how == NORMALIZED else {})}


def _draw(ws, standing, entries, how, side) -> list:
    """Draw these pictures into the cache. What could not be drawn is given: [(view, reason)]."""
    metas = {sid: sources.load_meta(ws, sid) for sid in {parse_view(entry["view"])[0] for entry in entries}}
    store, jobs, trouble = Kept(ws), [], []
    for entry in entries:
        place = store.picture(standing["of"], entry["view"], how, side)
        try:
            place.parent.mkdir(parents=True, exist_ok=True)
            jobs.append((entry["view"], _asked(ws, entry, how, metas), place, place.with_name(f".{place.name}.{os.getpid()}-{threading.get_ident()}")))
        except (CollatorError, OSError) as e:
            trouble.append((entry["view"], str(e)))
    try:
        for (view, _, place, made), drawn in zip(jobs, drawing.draw([(asked, made) for _, asked, _, made in jobs], side) if jobs else ()):
            try:
                if "error" in drawn:
                    raise CollatorError(drawn["error"])
                os.replace(made, place)
            except (CollatorError, OSError) as e:
                trouble.append((view, str(e)))
    finally:
        for _, _, _, made in jobs:
            with suppress(OSError):
                made.unlink()
    return trouble


def picture(ws, site, mark: str, view: str, how: str = NORMALIZED, side: int = SIDE) -> bytes:
    """A JPEG, `side` pixels square, of one of the pictures of a site's time-lapse, as `how` draws it. `mark` is the
    time-lapse it is asked for; where that has changed, the picture is refused, so that two choices are never mixed."""
    if how not in NOTE:
        raise CollatorError("A time-lapse is shown as original or normalized.")
    standing = _held(ws, site, mark)
    entry = next((entry for entry in (*standing["pictures"], *standing.get("alternates", ())) if entry["view"] == view), None)
    if entry is None:
        raise CollatorError("not found")
    side = max(16, min(2160, int(side)))
    place = Kept(ws).picture(standing["of"], view, how, side)
    with suppress(OSError):
        return place.read_bytes()
    for _, reason in _draw(ws, standing, [entry], how, side):
        raise CollatorError(reason)
    try:
        return place.read_bytes()
    except OSError as e:
        raise CollatorError(f"The picture was drawn and is gone again: {e.strerror}.") from None


# ---------------------------------------------------------------- a video

def film(ws, site, mark: str, how: str = NORMALIZED) -> dict:
    """The time-lapse as a video in the workspace's exports, with the date beneath every picture, and beside it a list of
    the pictures it was made from: {"name": "time-lapse-….mp4", "path": "…", "seconds": 24.5, "bytes": 3141592}. Of what
    is fenced from exports the list says only how many days it leaves out."""
    photo_sites._person("saves a time-lapse as a video: run it in your own terminal")
    if how not in NOTE:
        raise CollatorError("A time-lapse is shown as original or normalized.")
    if len({v.get("modality") for v in site["views"]}) > 1:
        raise CollatorError("Choose the instrument for this time-lapse.")
    standing = _held(ws, site, mark)
    if standing["behind"]:
        raise CollatorError("This time-lapse is still to be made again, since its pictures or a choice changed. Save it after that.")
    if len(standing["pictures"]) < LEAST:
        raise CollatorError(f"A video takes at least {LEAST} pictures.")
    rows = {**standing["stills"], **{view["view"]: view for view in _dated(site)}}
    shown = [(entry, rows[entry["view"]]) for entry in standing["pictures"]]
    left = [(entry, rows[entry["view"]]) for entry in standing["left_out"]]
    ids = {parse_view(site["anchor"])[0], *(view["source"] for view in _members(site))}
    return _video(ws, site, mark, how, shown, left, ids, standing["window"])


def series_film(ws, sites, series, mark, how=NORMALIZED):
    """Render only a freshly assembled sequence. A stored adjustment belongs to one exact crop and one revision."""
    photo_sites._person("saves a time-lapse as a video: run it in your own terminal")
    if not series or series["mark"] != mark or series["behind"]:
        raise CollatorError("This time-lapse has changed since. Open it again.")
    if how not in NOTE or len({row["day"] for row in series["pictures"]}) < LEAST:
        raise CollatorError("Choose a time-lapse with at least two pictures.")
    by = {s["id"]: s for s in sites if s["id"] in series["members"]}
    shown, kept = [], {}
    for row in series["pictures"]:
        sid, view = row["site"], row["view"]
        if row["from"] != "lapse" or sid not in by or row["source"] != parse_view(view)[0]:
            raise CollatorError("Only aligned, normalized pictures can be saved.")
        if sid not in kept:
            standing = _held(ws, by[sid], row["mark"])
            if standing["behind"]:
                raise CollatorError("The time-lapse is being made again.")
            kept[sid] = row["mark"], {e["view"]: e for e in (*standing["pictures"], *standing.get("alternates", ()))}
        revision, entries = kept[sid]
        entry = entries.get(view)
        if revision != row["mark"] or not entry or not _adjusted(entry.get("how")):
            raise CollatorError("The time-lapse has changed since. Open it again.")
        shown.append((entry, row))
    left = [(row, row) for row in series["left_out"]]
    ids = {r["source"] for site in by.values() for r in site["views"]} | {row["source"] for _, row in shown + left}
    return _video(ws, by[series["lead"]], mark, how, shown, left, ids, None)


def _video(ws, site, mark, how, shown, omitted, ids, window):
    metas = {sid: sources.load_meta(ws, sid) for sid in ids}
    closed = {sid for sid, meta in metas.items() if ws.profile.keeps_out(meta["fences"], "export")}
    held = len(closed & {row["source"] for _, row in shown})
    if held:
        raise CollatorError(f"No video is made of these photos and clips, since some are fenced from exports: {held}.")
    left = [(row["day"], entry["why"]) for entry, row in omitted if row["source"] not in closed]
    originals = media._Originals(ws)

    def number(day):
        return datetime.date.fromisoformat(day).toordinal()

    first, days = shown[0][1]["day"], [number(day) for day in (*(row["day"] for _, row in shown), *(day for day, _ in left))]
    start, span = min(days), max(days) - min(days)

    def at(day):
        return (number(day) - start) / span if span else 0.5

    def label(row):
        if first[:7] == shown[-1][1]["day"][:7]:
            return f"Day {number(row['day']) - number(first) + 1:,}"
        day = row["day"]
        return f"Month {12 * (int(day[:4]) - int(first[:4])) + int(day[5:7]) - int(first[5:7]) + 1}"

    pictures = [{"of": _asked(ws, entry, how, metas, originals), "date": row["day"], "day": label(row), "at": at(row["day"]),
                 **({"change": True} if row.get("change") else {})} for entry, row in shown]
    note = NOTE[how] if window else ("Matched views normalized" if how == NORMALIZED else "Original views")
    listed = {"made_by": f"{product_name()} {COLLATOR}", "drawn": how, "note": note,
              **({} if closed else {"name": site["name"]}),
              **({"site": site["id"], "anchor": site["anchor"], "window": window} if window and parse_view(site["anchor"])[0] not in closed else {}),
              "pictures": [{"day": row["day"], "taken": row["when"], "view": row["view"], "sha256": metas[row["source"]]["sha256"], "chosen_by": "a person" if entry["said"] else product_name(),
                            "place": entry["place"], **({"evened": entry["how"]} if how == NORMALIZED and entry["how"] else {}),
                            **({"from": row["from"], "change": bool(row.get("change"))} if not window else {})} for entry, row in shown],
              "days_left_out": [{"day": day, "why": WHY[why]} for day, why in left], "days_fenced_from_exports": len(omitted) - len(left)}
    skipped, folder, making = [at(day) for day, _ in left], ws.root / "exports", None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _sweep(folder)
        making = tempfile.mkdtemp(prefix=MAKING, dir=folder)  # the system's writer leaves files of its own beside a video
        made, digest = os.path.join(making, MADE), hashlib.sha256()
        said = drawing.film(pictures, made, note=note, skipped=skipped, **FILM)
        size = os.path.getsize(made)
        with open(made, "rb") as f:
            while part := f.read(1 << 20):
                digest.update(part)
        path = _reserved(folder, mark)
        try:
            listed = {"video": path.name, "sha256": digest.hexdigest(), "seconds": said["seconds"], **listed}
            write_bytes_atomic(path.with_suffix(".json"), (json.dumps(listed, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
            os.replace(made, path)
        except BaseException:
            for one in (path, path.with_suffix(".json")):
                one.unlink(missing_ok=True)
            raise
    except OSError as e:
        raise CollatorError(f"The video could not be written: {e.strerror or e}.") from None
    finally:
        if making:
            shutil.rmtree(making, ignore_errors=True)
    return {"name": path.name, "path": str(path), "seconds": said["seconds"], "bytes": size}


def _reserved(folder, mark, what="time-lapse"):
    """A name that neither a video nor a list has, taken at once, so that two saved in the same second are two."""
    now, n = f"{datetime.datetime.now():%Y-%m-%d-%H%M%S}", 0
    while True:
        n += 1
        path = folder / f"{what}-{now}{f'-{n}' if n > 1 else ''}-{mark[:8]}.mp4"
        if not os.path.lexists(path.with_suffix(".json")):
            with suppress(FileExistsError):
                open(path, "x").close()
                return path


def _sweep(folder):
    """Remove what a save that was stopped left behind, once none can still be at work there: a folder that holds a video
    being made and nothing else."""
    for old in folder.glob(MAKING + "*"):
        with suppress(OSError):
            if time.time() - old.lstat().st_mtime > 24 * 3600 and all(PART.fullmatch(part.name) and not part.is_dir() for part in old.iterdir()):
                shutil.rmtree(old)


# ---------------------------------------------------------------- the ones still to be worked out

_RUNS, _RUNS_LOCK = {}, threading.Lock()
ALONE = "time-lapse"


def waiting(ws, sites, retry: bool = False) -> list:
    """Those of these sites whose time-lapse is still to be worked out for the views and words there are now, the ones
    seen on most days first. One made without a picture that could not be opened is tried again on a foreground run or after a while."""
    store, out = Kept(ws), []

    def due(asked):
        return retry or time.monotonic() - _TRIED.get((str(ws.cache_dir), asked), -AGAIN) >= AGAIN

    for site in sites:
        days = len(_by_day(_dated(site)))
        if days >= LEAST:
            asked = _filed(ws, site)
            found = next((_saved(text) for one, text in store.of(site["anchor"]) if one == asked), None)
            if found is None or (found["missed"] and due(asked)):
                out.append((-days, site["number"], site))
        elif days >= 1 and site.get("locate_uncached", 0) > 0 and due(_filed(ws, site)):
            out.append((-days, site["number"], site))
    return [site for _, _, site in sorted(out, key=lambda row: row[:2])]


def _readable(ws, site) -> bool:
    """Whether every picture of a site may still be read here: a fence can have come while it waited for its turn."""
    return all(photo_looks.open_to(ws, sources.load_meta(ws, sid)) for sid in {view["source"] for view in _dated(site)})


def catch_up(ws, progress=None, sites=None) -> dict:
    """Work out every time-lapse still missing, for the sites this reader is shown or these of them. It can be stopped and
    run again, and `progress(done, of)` is told as it goes: {"made": n, "of": n, "errors": [{"site", "reason"}]}, with
    "waiting" where another run is at it. A person's run over every site also clears the cache of what can stand no more."""
    found = photo_sites.index(ws) if sites is None else None
    todo = waiting(ws, found["sites"] if found else sites, retry=True)
    out, told = {"made": 0, "of": len(todo), "errors": []}, progress or (lambda done, of: None)
    if not todo and not found:
        return out
    try:
        with ws.alone(ALONE):
            for n, site in enumerate(todo, 1):
                try:
                    now = open_workspace(ws.root)
                    if _readable(now, site) and work_out(now, site) is not None:
                        out["made"] += 1
                except (CollatorError, OSError) as e:
                    out["errors"].append({"site": site["id"], "reason": str(e)})
                told(n, len(todo))
            if found and not assistant_mode():
                Kept(ws).drop({*found["loose"], *(view["view"] for site in found["sites"] for view in (*site["views"], *site.get("lapse_trials", ())))})
    except CollatorError as e:
        if todo:
            out["waiting"] = str(e)
    return out


def _trouble(run):
    """What keeps a time-lapse from being made, or None: what ended the last run, or else those that could not be."""
    if run["ended"] or not run["failed"]:
        return run["ended"]
    reasons = [reason for _, reason in run["failed"].values()]
    return (f"{len(reasons)} time-lapses could not be made. The last: " if len(reasons) > 1 else "A time-lapse could not be made: ") + reasons[-1]


def progress(ws) -> dict:
    """How far the background run is: {"running": bool, "done": n, "of": n, "stopped": reason}."""
    with _RUNS_LOCK:
        run = _RUNS.get(str(ws.root))
        if not run:
            return {"running": False, "done": 0, "of": 0}
        stopped = _trouble(run)
        return {"running": run["thread"] is not None, "done": run["done"], "of": run["of"], **({"stopped": stopped} if stopped else {})}


def failed(ws, site) -> bool:
    """Whether the background run could not work this one out, as the site stands now."""
    with _RUNS_LOCK:
        return _filed(ws, site) in (_RUNS.get(str(ws.root)) or {"failed": ()})["failed"]


def in_background(ws, sites, first: bool = False) -> dict:
    """Work out the time-lapses these sites still miss, without keeping the caller waiting. They take the place of those
    that waited, or go before them where `first`. What could not be worked out is not tried again on every visit, unless
    another program has made it since."""
    named, store = [(_filed(ws, site), site) for site in waiting(ws, sites)], Kept(ws)
    with _RUNS_LOCK:
        run = _RUNS.setdefault(str(ws.root), {"thread": None, "queue": [], "doing": None, "failed": {}, "done": 0, "of": 0, "ended": None})
        run["failed"] = {asked: (anchor, reason) for asked, (anchor, reason) in run["failed"].items() if not any(one == asked for one, _ in store.of(anchor))}
        named = [(asked, site) for asked, site in named if asked not in run["failed"] and asked != run["doing"]]
        these = {asked for asked, _ in named}
        run["queue"] = named + ([(asked, site) for asked, site in run["queue"] if asked not in these] if first else [])
        if run["thread"] is None:
            run["ended"] = None  # nothing waits for what ended the last run, or another begins
            if run["queue"]:
                run["done"] = 0
                run["thread"] = threading.Thread(target=_run, args=(ws, run), name="collator-time-lapses", daemon=True)
                run["thread"].start()
        run["of"] = run["done"] + len(run["queue"]) + (run["doing"] is not None)
    return progress(ws)


def _run(ws, run):
    while True:
        try:
            with ws.alone(ALONE):
                while _next(ws, run):
                    pass
        except Exception as e:  # noqa: BLE001 - another program is at it, or the cache cannot be written: said, and the page stays up
            with _RUNS_LOCK:
                run["queue"], run["ended"] = [], str(e) or type(e).__name__
        with _RUNS_LOCK:  # after the turn is given back, so that whoever asks next can take it
            if not run["queue"]:
                run["thread"] = None
                return


def _next(ws, run) -> bool:
    with _RUNS_LOCK:
        if not run["queue"]:
            return False
        asked, site = run["queue"].pop(0)
        run["doing"] = asked
    try:
        now = open_workspace(ws.root)
        if _readable(now, site):
            work_out(now, site)
    except Exception as e:  # noqa: BLE001 - one that cannot be worked out is said, and the others go on
        _TRIED[str(ws.cache_dir), asked] = time.monotonic()  # one kept without a picture is not tried on every visit either
        with _RUNS_LOCK:
            run["failed"][asked] = site["anchor"], str(e) or type(e).__name__
    finally:
        with _RUNS_LOCK:
            run["doing"] = None
            run["done"] += 1
    return True
