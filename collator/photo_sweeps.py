"""Two days' passes of the camera over one place, playing side by side as one video.

photo_frames.py says where the place lies in every frame of a pass, and which passes of two days travel over it alike.
Here a video is laid out from that and made: real frames at their real pace, of which none is made up or blended. Where the
second pass travels as the first does it is timed to it, so that both show the same spot at the same moment, and plays
backward where it ran the other way. Where they do not travel alike, or a person asks for it, each plays whole, and the
shorter one begins again until the longer one ends.

It is shown two ways. `STEADIED` cuts every frame where the place lies in it, so the place stands still while the light and
the relief move over it. `FILMED` leaves the camera its way: each pass is only turned and sized, once for all of it, so that
the place stands the same way and at the same size on both sides.

A video is kept in the workspace's cache under a name made from all that it shows, so what changes makes another. It is made
when it is asked for, by one run of a helper (extractors/sweep.py). Only a person saves one, into the workspace's exports.
"""
from __future__ import annotations

import cmath
import datetime
import hashlib
import json
import math
import os
import shutil
import statistics
import tempfile
import threading
import time
from contextlib import suppress

from extractors import sweep as drawing
from . import VERSION as COLLATOR, CollatorError, media, photo_fits, photo_frames, photo_lapse, photo_looks, photo_sites, product_name, sources
from .fsutil import write_bytes_atomic
from .photo_fits import parse_view
from .workspace import open_workspace

STEADIED, FILMED = "steadied", "filmed"
LONGEST = 60_000   # milliseconds of a pass that are played: of a longer one, its first
BEAT = 1000 / 30   # milliseconds that the last frame stands
SIDES = (320, 1080)  # pixels across one side, at least and at most. Between them, as many as the clips have there
ROOM = 1_500_000_000  # bytes of videos kept in the cache
WAITING = 4        # videos waiting to be made at most: of more, the ones asked for last
HELD = .25         # the part of the place a clip shows, at least, where it begins and where it ends when it plays by itself
ENOUGH = photo_frames.ENOUGH_MS     # milliseconds two passes travel together, at least, for their days to be shown first when none is named
APART = 1.6        # as filmed, a side shows at most this many times what the nearer camera saw
NOTE = {STEADIED: "Steadied: every frame is cut, turned, and scaled so that the place stands still",
        FILMED: "As filmed: each side is turned and scaled once, and the camera moves as it did"}


def days(ws, site) -> dict:
    """The days whose clips pass over the site's place, and how many passes wait to be lined up: {"days": [{"day",
    "passes"}], "waits": n}."""
    found = photo_frames.of(ws, site) or {"days": [], "waits": 0}
    return {"days": [{"day": row["day"], "passes": len(row["passes"])} for row in found["days"] if row["day"] and row["passes"]], "waits": found["waits"]}


def _name(pair) -> str:
    return f"{pair['first']} {pair['second']}"


def _alone(one) -> dict:
    """What is played of a pass by itself: from where the place comes into the picture to where it leaves it."""
    held = [row[0] for row in one["frames"] if row[8] >= HELD]
    low, high = (held[0], held[-1]) if len(held) > 1 else (one["from_ms"], one["to_ms"])
    return {"pass": one, "from_ms": low, "to_ms": min(high, low + LONGEST), "way": 1}


def _alike(pair) -> bool:
    return bool(pair["way"] and len(pair["moments"]) > 1)


def _together(pair) -> int:
    """How long the two passes of a pair travel together, in milliseconds of the first and whole tenths of a second, as the page says it."""
    return photo_frames.duration(pair)


def _first(pairs):
    """Of the pairs of two days, best first, the one shown when none is named: the first that travels together for long
    enough, else the one that does so longest."""
    return next((pair for pair in pairs if _together(pair) >= ENOUGH), max(pairs, key=_together, default=None))


def _two(ws, site, named, first, second) -> tuple:
    """The two days that are shown, and the pairs of their passes. Of what is not named, the days farthest apart of those
    that have a pair which travels together for long enough; else those that travel together longest; else the first and
    the last."""
    first, second = (day if day in named else None for day in (first, second))
    if len(named) < 2:
        return named[0], None, []
    if first == second:
        second = None
    asked = [(a, b) for a in named for b in named if a != b and first in (None, a) and second in (None, b) and (a < b or first or second)]
    number = {day: datetime.date.fromisoformat(day).toordinal() for day in named}
    asked.sort(key=lambda two: (-abs(number[two[0]] - number[two[1]]), two))
    kept, longest = None, -1
    for a, b in asked:
        pairs = photo_frames.together(ws, site, a, b)
        long = max(map(_together, pairs), default=0)
        if long >= ENOUGH:
            return a, b, pairs
        if long > longest:
            kept, longest = (a, b, pairs), long
    return kept


def _played(start, end, at, whole) -> list:
    """A pass from one of its moments to a later one, begun at `at` of the video: at its own pace up to its last frame, which
    then stands. The clock never goes past that frame, since what the clip holds after it may be another scene."""
    until, stands = min(whole, at + end - start), min(whole, at + end - start + BEAT)
    return [*([{"from": at, "to": until, "at": start, "till": start + until - at}] if until > at else []),
            *([{"from": until, "to": stands, "at": end, "till": end}] if stands > until else [])]


def _looped(sides) -> float:
    """Each side whole, from its beginning again until the longest ends. Where too little time is left for another turn to be
    seen, the last frame stands until the end. Gives how long that takes, in milliseconds."""
    whole = max(side["to_ms"] - side["from_ms"] for side in sides) + BEAT
    for side in sides:
        side["clock"], at = [], 0.0
        while not side["clock"] or whole - at > BEAT:
            side["clock"] += _played(side["from_ms"], side["to_ms"], at, whole)
            at = side["clock"][-1]["to"]
        side["clock"][-1]["to"] = whole
    return whole


def _timed(pair, passes) -> tuple:
    """The first pass at its own pace, and the second where it shows the same spot."""
    rows = [row for row in pair["moments"] if row[0] <= pair["moments"][0][0] + LONGEST]
    start, whole = rows[0][0], rows[-1][0] - rows[0][0] + BEAT
    first = {"pass": passes[0], "from_ms": start, "to_ms": rows[-1][0], "way": 1, "clock": _played(start, rows[-1][0], 0.0, whole)}
    steps = [{"from": a[0] - start, "to": b[0] - start, "at": a[1], "till": b[1]} for a, b in zip(rows, rows[1:]) if b[0] > a[0]]
    last = {"from": rows[-1][0] - start, "to": whole, "at": rows[-1][1], "till": rows[-1][1]}
    second = {"pass": passes[1], "from_ms": rows[0][1], "to_ms": rows[-1][1], "way": pair["way"], "clock": [*steps, last],
              "pace": round(abs(rows[-1][1] - rows[0][1]) / max(1, rows[-1][0] - start), 2)}
    return [first, second], whole


def _rows(side) -> list:
    """The lined-up frames of a pass that bear on what is played of it, with the one before and the one after."""
    low, high = sorted((side["from_ms"], side["to_ms"]))
    frames = side["pass"]["frames"]
    inside = [i for i, row in enumerate(frames) if low <= row[0] <= high] or [min(range(len(frames)), key=lambda i: abs(frames[i][0] - low))]
    return frames[max(0, inside[0] - 1):inside[-1] + 2]


def _lay(site, sides, how):
    """How much of the place each side shows, and in what turn, and how many of its clip's own pixels lie across that."""
    lefts = photo_fits.squared(site["window"]["close"], sides[0]["pass"]["aspects"][1])
    for side in sides:
        turns = [complex(row[1], row[2]) for row in _rows(side)]
        mean = sum(a / abs(a) for a in turns)
        side["laid"] = cmath.rect(statistics.median(abs(a) for a in turns), cmath.phase(mean) if abs(mean) > 1e-6 else cmath.phase(turns[len(turns) // 2]))
    if how == FILMED:
        seen = [abs(side["laid"]) * min(1, side["pass"]["aspects"][0]) for side in sides]
        wide = min(max(seen), APART * min(seen))
    else:
        wide = lefts[2]
    for side in sides:
        side["wide"] = wide
        side["pixels"] = round(wide / abs(side["laid"]) * side["high"])


def _corners(site, side, how, at_ms) -> list:
    """Where a side of the video lies in the clip's frame at a moment: [ms, x, y, across x and y, down x and y]."""
    one = side["pass"]
    if how == STEADIED:
        corner, across, down = photo_fits.corners(photo_frames.place(one, at_ms), site["window"]["close"], one["aspects"])
        return [at_ms, *corner, *across, *down]
    aspect, across = one["aspects"][0], side["wide"] / side["laid"]
    down = across * 1j
    corner = complex(aspect / 2, .5) - (across + down) / 2
    return [at_ms, corner.real / aspect, corner.imag, across.real / aspect, across.imag, down.real / aspect, down.imag]


def _high(ws, sid, aspect) -> int:
    """The height in pixels of a clip's upright frame."""
    capture = media._state(ws, sid)[sid]["capture"]
    return (min if aspect >= 1 else max)(capture["width"], capture["height"])


def plan(ws, site, first=None, second=None, pair=None, how=STEADIED, apart=False) -> dict:
    """What a video of these two days would show, and the name it is filed under. A day that has no pass, or a pair that is
    there no more, gives way to the ones shown when none is named: see `_two` and `_first`."""
    if how not in NOTE:
        raise CollatorError("Clips are shown steadied or as filmed.")
    found = photo_frames.of(ws, site)
    by_day = {row["day"]: row["passes"] for row in (found or {"days": ()})["days"] if row["day"] and row["passes"]}
    if not by_day:
        raise CollatorError("No clip passes over this place.")
    first, second, pairs = _two(ws, site, sorted(by_day), first, second)
    known = {one["id"]: one for day in (first, second) for one in by_day.get(day, ())}
    chosen = next((row for row in pairs if _name(row) == pair), None) or _first(pairs)
    alike = bool(chosen and _alike(chosen))
    if alike and not apart:
        sides, whole = _timed(chosen, (known[chosen["first"]], known[chosen["second"]]))
    else:
        ones = [known[chosen["first"]], known[chosen["second"]]] if chosen else [by_day[day][0] for day in (first, second) if day]
        sides = [_alone(one) for one in ones]
        whole = _looped(sides)
    metas = {side["pass"]["source"]: sources.load_meta(ws, side["pass"]["source"]) for side in sides}
    for side in sides:
        side["high"] = _high(ws, side["pass"]["source"], side["pass"]["aspects"][0])
    _lay(site, sides, how)
    across = max(SIDES[0], min(SIDES[1], math.ceil(max(side["pixels"] for side in sides) / 16) * 16))
    of = [drawing.METHOD, drawing.QUALITY, across, how, whole, [[metas[side["pass"]["source"]]["sha256"], side["clock"], _rows(side) if how == STEADIED else _corners(site, side, how, 0)] for side in sides],
          [site["window"]["close"], sides[0]["pass"]["aspects"][1]] if how == STEADIED else None]
    mark = hashlib.sha256(json.dumps(of, sort_keys=True).encode()).hexdigest()[:16]
    return {"mark": mark, "how": how, "timed": alike and not apart, "alike": alike, "seconds": whole / 1000, "across": across, "first": first, "second": second,
            "days": [{"day": day, "passes": len(passes)} for day, passes in by_day.items()], "waits": found["waits"],
            "pair": _name(chosen) if chosen else None,
            "pairs": [{"id": _name(row), "way": row["way"], "seconds": _together(row) / 1000 or None} for row in pairs],
            "sides": sides}


def shown(planned) -> dict:
    """A plan without what only the drawing needs."""
    kept = ("from_ms", "to_ms", "way", "clock", "pixels", "pace")
    return {**planned, "sides": [{"day": side["pass"]["day"], "source": side["pass"]["source"], "view": side["pass"]["id"], "when": side["pass"]["when"],
                                  **{key: side[key] for key in kept if key in side}} for side in planned["sides"]]}


def _asked(ws, site, planned, captions=False) -> list:
    """The sides of a video as the helper is asked for them."""
    out, originals = [], media._Originals(ws)
    for side in planned["sides"]:
        one = side["pass"]
        low, high = sorted((side["from_ms"], side["to_ms"]))
        if planned["how"] == STEADIED:
            times = sorted({low, high, *(ms for ms in photo_frames.moments(ws, one) if low <= ms <= high)})
            places = [_corners(site, side, STEADIED, ms) for ms in times]
        else:
            places = [_corners(site, side, FILMED, low)]
        out.append({"path": str(media._verified(ws, one["source"], originals, sources.load_meta(ws, one["source"]))), "clock": side["clock"], "places": places,
                    **({"title": one["day"], "more": _words(side)} if captions else {})})
    return out


def _at(ms) -> str:
    return f"{int(ms // 60000)}:{ms % 60000 / 1000:04.1f}"


def _words(side) -> str:
    """What stands under a side of a saved video."""
    when, pace = side["pass"]["when"] or "", side.get("pace", 1.0)
    return ", ".join([*([when[11:16]] if len(when) > 10 else []), f"clip {_at(side['from_ms'])} to {_at(side['to_ms'])}",
                      *(["played backward"] if side["way"] < 0 else []), *([f"at {pace:g} times its pace"] if abs(pace - 1) >= .05 else [])])


# ---------------------------------------------------------------- the videos kept

def _folder(ws):
    return ws.cache_dir / "sites" / "sweeps"


def _digest(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while part := f.read(1 << 20):
            digest.update(part)
    return digest.hexdigest()


def kept(ws, mark: str, whole=False):
    """A video of this name in the cache, and what is said of it: {"sources", "rate", "count", "shown"}, the clips it shows,
    its pictures a second, how many they are and the clip moment drawn on each side. Or None, also where the file is not of the size that was written, or, asked
    for `whole`, holds anything else than was written."""
    path = _folder(ws) / f"{mark}.mp4"
    try:
        said = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        if path.stat().st_size != said["bytes"] or whole and _digest(path) != said["sha256"]:
            return None
        os.utime(path)
        return path, {"shown": said.get("shown"), **{key: said[key] for key in ("sources", "rate", "count")}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _make_room(folder, mark):
    """Let the videos go that were not looked at for longest, down to the room there is for them."""
    rows, held = [], 0
    for path in folder.glob("*.mp4"):
        with suppress(OSError):
            stat = path.stat()
            rows.append((path.stem == mark, stat.st_mtime, stat.st_size, path))
            held += stat.st_size
    for new, _, size, path in sorted(rows):
        if held <= ROOM or new:
            break
        for one in (path, path.with_suffix(".json")):
            with suppress(OSError):
                one.unlink()
        held -= size
    for part in folder.iterdir():  # what a program that was stopped left
        with suppress(OSError):
            if part.suffix == ".mp4" or part.with_suffix(".mp4").exists() or time.time() - part.lstat().st_mtime < 24 * 3600:
                continue
            if part.name.startswith("making-"):
                shutil.rmtree(part)
            elif part.suffix in (".json", ".told"):
                part.unlink()


def make(ws, site, planned, told=None):
    """Make a video and keep it."""
    folder = _folder(ws)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{planned['mark']}.mp4"
    making = tempfile.mkdtemp(prefix="making-", dir=folder)
    try:
        made = os.path.join(making, "video.mp4")
        said = drawing.film(_asked(ws, site, planned), made, planned["across"], planned["seconds"], told=told)
        write_bytes_atomic(path.with_suffix(".json"), json.dumps({"sources": sorted({side["pass"]["source"] for side in planned["sides"]}), "rate": said["rate"], "count": said["frames"],
                                                                 "bytes": os.path.getsize(made), "sha256": _digest(made), "shown": said["shown"]}).encode())
        os.replace(made, path)
    except OSError as e:
        raise CollatorError(f"The video could not be written: {e.strerror or e}.") from None
    finally:
        shutil.rmtree(making, ignore_errors=True)
    _make_room(folder, planned["mark"])


def made(ws, site, first=None, second=None, pair=None, how=STEADIED, apart=False) -> dict:
    """The video of two days as the page shows it, made now if it is not in the cache: what `shown` says of it, with its
    file, `path`, its pictures a second, `rate`, and for each side the moment of its clip in every picture, `moments`."""
    planned = plan(ws, site, first, second, pair, how, apart)
    if not _readable(ws, planned):
        raise CollatorError("A clip of this video may not be read.")
    if not kept(ws, planned["mark"]):
        make(ws, site, planned)
    path = _folder(ws) / f"{planned['mark']}.mp4"
    said = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    return {**shown(planned), "path": str(path), "rate": said["rate"], "moments": said["shown"]}


# ---------------------------------------------------------------- made while the page waits

_RUNS, _RUNS_LOCK = {}, threading.Lock()


def _run_of(ws) -> dict:
    return _RUNS.setdefault(str(ws.root), {"thread": None, "queue": [], "doing": None, "failed": {}})


def ask(ws, site, planned, first=True, again=False) -> dict:
    """Have a video made without keeping the caller waiting, before those that wait unless `first` is false: {"ready": bool,
    "coming": bool, "done": n, "of": n, "stopped": reason}. One that could not be made is tried again only where asked, and
    one that is there but is not what was written, by its size or, where asked again, by all it holds, is made anew."""
    mark = planned["mark"]
    found = kept(ws, mark, whole=again)
    if again and not found:
        with suppress(OSError):
            (_folder(ws) / f"{mark}.mp4").unlink()
    if found:
        info = found[1]
        ready = {"ready": True, "coming": False, "rate": info["rate"], "count": info["count"]}
        times = info.get("shown")
        if (isinstance(times, list) and len(times) == len(planned["sides"])
                and info["sources"] == sorted({side["pass"]["source"] for side in planned["sides"]})
                and all(isinstance(row, list) and len(row) == info["count"]
                        and all(type(ms) in (int, float) and 0 <= ms < 2 ** 53 for ms in row) for row in times)):
            ready["moments"] = times
        return ready
    with _RUNS_LOCK:
        run = _run_of(ws)
        if again:
            run["failed"].pop(mark, None)
        if mark in run["failed"]:
            return {"ready": False, "coming": False, "stopped": run["failed"][mark]}
        if run["doing"] != mark:
            rest = [job for job in run["queue"] if job[0] != mark]
            run["queue"] = [(mark, site, planned), *rest][:WAITING] if first else [*rest, (mark, site, planned)][:WAITING]
            if run["thread"] is None:
                run["thread"] = threading.Thread(target=_run, args=(ws, run), name="collator-sweeps", daemon=True)
                run["thread"].start()
        told = _told(ws, mark)
    try:
        done, of = map(int, told.read_text().split())
    except (OSError, ValueError):
        done, of = 0, 0
    return {"ready": False, "coming": True, "done": done, "of": of}


def _told(ws, mark):
    return _folder(ws) / f"{mark}.told"


def _readable(ws, planned) -> bool:
    return all(photo_looks.open_to(ws, sources.load_meta(ws, side["pass"]["source"])) for side in planned["sides"])


def _run(ws, run):
    while True:
        with _RUNS_LOCK:
            if not run["queue"]:
                run["thread"] = run["doing"] = None
                return
            mark, site, planned = run["queue"].pop(0)
            run["doing"] = mark
        told = _told(ws, mark)
        try:
            now = open_workspace(ws.root)  # a fence can have come since
            if not _readable(now, planned):
                raise CollatorError("A clip of this video may not be read any more.")
            if not kept(now, mark):
                make(now, site, planned, told)
        except Exception as e:  # noqa: BLE001 - one that cannot be made is said, and the others go on
            with _RUNS_LOCK:
                run["failed"][mark] = str(e) or type(e).__name__
        finally:
            with suppress(OSError):
                told.unlink()
            with _RUNS_LOCK:
                run["doing"] = None


# ---------------------------------------------------------------- saved by a person

def film(ws, site, planned) -> dict:
    """The video in the workspace's exports with the day under each side, and beside it a list of what it shows: which clip,
    which of its moments stands when, and where the place lies in it: {"name", "path", "seconds", "bytes"}."""
    photo_sites._person("saves a video of clips: run it in your own terminal")
    metas = {sid: sources.load_meta(ws, sid) for sid in {parse_view(site["anchor"])[0], *(view["source"] for view in site["views"]), *(side["pass"]["source"] for side in planned["sides"])}}
    closed = {sid for sid, meta in metas.items() if ws.profile.keeps_out(meta["fences"], "export")}
    held = len(closed & {side["pass"]["source"] for side in planned["sides"]})
    if held:
        raise CollatorError(f"No video is made of these clips, since some are fenced from exports: {held}.")
    anchored, asked, folder, making = parse_view(site["anchor"])[0] not in closed, _asked(ws, site, planned, captions=True), ws.root / "exports", None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        photo_lapse._sweep(folder)
        making = tempfile.mkdtemp(prefix=photo_lapse.MAKING, dir=folder)
        made = os.path.join(making, photo_lapse.MADE)
        said = drawing.film(asked, made, planned["across"], planned["seconds"])
        size = os.path.getsize(made)
        path = photo_lapse._reserved(folder, planned["mark"], "side-by-side")
        try:
            listed = {"video": path.name, "sha256": _digest(made), "seconds": said["seconds"], "pictures_a_second": said["rate"], "made_by": f"{product_name()} {COLLATOR}", "drawn": planned["how"], "note": NOTE[planned["how"]],
                      "timing": "the second is timed to the first, so that both show the same spot at the same moment" if planned["timed"] else "each plays by itself, from its beginning again until the longest ends",
                      **({} if closed else {"name": site["name"]}), **({"site": site["id"], "anchor": site["anchor"], "window": site["window"]["close"]} if anchored else {}),
                      "sides": [{"day": side["pass"]["day"], "clip_began": side["pass"]["when"], "clip": side["pass"]["source"], "sha256": metas[side["pass"]["source"]]["sha256"],
                                 "from_ms": side["from_ms"], "to_ms": side["to_ms"], "played": "backward" if side["way"] < 0 else "forward", "pace": side.get("pace", 1.0),
                                 "own_pixels_across": side["pixels"], **({"lined_up_by": side["pass"]["stills"]} if anchored else {}),
                                 "places": {"are": ["clip ms", "corner x", "corner y", "top side x", "top side y", "left side x", "left side y"], "in": "fractions of the clip's upright frame",
                                            "rows": [[round(v, 5) for v in row] for row in there["places"]]},
                                 "clip_ms_of_each_picture": shown} for side, there, shown in zip(planned["sides"], asked, said["shown"])]}
            write_bytes_atomic(path.with_suffix(".json"), (_lines(listed) + "\n").encode("utf-8"))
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


def _lines(value, depth=0) -> str:
    """JSON to be read by a person: a list of numbers, or of a few words, stays on one line."""
    pad = "\n" + " " * (depth + 1)
    if isinstance(value, dict) and value:
        return "{" + pad + ("," + pad).join(f"{json.dumps(key)}: {_lines(one, depth + 1)}" for key, one in value.items()) + "\n" + " " * depth + "}"
    if isinstance(value, list) and any(isinstance(one, (dict, list)) for one in value):
        return "[" + pad + ("," + pad).join(_lines(one, depth + 1) for one in value) + "\n" + " " * depth + "]"
    return json.dumps(value, ensure_ascii=False)
