"""The moments of a clip worth keeping as pictures.

A clip is read once from end to end. Every frame is scored for focus, and for how far the picture moved since the frame
before. A run of frames in which the camera stays on one place is a track; a track's stills are its sharpest, steadiest
moments, spread over it. A still is a view like a photo's (`SOURCE#frame:MS`): photo_sites.py lines it up with the
sites it shows and keeps the best one of each track for each site.

What the scan said of every frame is kept beside it, a few numbers each, for the frames between the stills
(photo_frames.py). A scan is kept in the workspace's cache and records nothing: a still becomes a frame of the record only when a person
or an analysis opens it.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import threading
import zlib
from pathlib import Path

from extractors import visual
from . import CollatorError, media, parallel, photo_looks
from .fsutil import write_bytes_atomic

METHOD = "clip-scan-2"
FRAMES = "clip-frames-1"  # the way a clip's frames are kept beside its scan, which stands when only this changes
CUT = 0.55         # two frames that agree less than this once their movement is undone are a cut
JUMP = 0.12        # and so is a movement of more than this much of the longer side between two frames
SHARED = 0.5       # a track's every frame shows at least this much of what its best frame shows
APART_MS = 340     # two stills of a track are at least this far apart
MOST = 5           # stills in one track
SHORTEST_MS = 700  # a shorter stay on one place is no track
SLOW = 0.15        # the camera's speed, in longer sides a second, at which a frame is half as steady as at rest
AROUND_MS = 60     # a frame's steadiness is that of the moment around it
FAINT = 0.3        # a moment this much less sharp than the clip's sharpest is no still
BLANK = 7.0        # a frame whose three sharpest ninths have less focus than this holds nothing but blur and the camera's noise
SHAKY = 0.35       # and one this unsteady is none either
NEAR_BEST = 0.7    # a still scores at least this much of its track's best
WEIGHTS = (1, 2, 1, 2, 8, 2, 1, 2, 1)  # of the ninths of a frame, in its focus
COVERS = 0.35      # a still that shows less than this much of a site is not chosen for it
WORKERS = 4


def _open(ws, meta):
    if not photo_looks.open_to(ws, meta):
        raise CollatorError("This clip is closed to a reading of its pixels.")


def _folder(ws) -> Path:
    return ws.cache_dir / "sites" / "clips"


def _name(meta, *more) -> str:
    return hashlib.sha256(json.dumps([METHOD, meta["sha256"], *more]).encode()).hexdigest()[:40]


def _score(value) -> bool:
    return type(value) in (float, int) and 0 <= value < math.inf


def _track(row, n) -> bool:
    if not (isinstance(row, dict) and row.get("track") == n and type(row.get("from_ms")) is int and type(row.get("to_ms")) is int
            and isinstance(row.get("stills"), list) and row["stills"]):
        return False
    return all(isinstance(v, dict) and type(v.get("at_ms")) is int and row["from_ms"] <= v["at_ms"] <= row["to_ms"]
               and _score(v.get("sharp")) and _score(v.get("steady")) for v in row["stills"])


def _kept(ws, meta):
    try:
        found = json.loads((_folder(ws) / (_name(meta) + ".json")).read_text(encoding="utf-8"))
        if (isinstance(found, dict) and type(found.get("duration_ms")) is int and found["duration_ms"] >= 0
                and type(found.get("frames")) is int and found["frames"] > 0 and isinstance(found.get("tracks"), list)
                and all(_track(row, n) for n, row in enumerate(found["tracks"]))):
            return found
    except (OSError, ValueError):
        return None


def _ordered(rows) -> bool:
    # Bisecting a pass requires ordered times. Rounding can give two frames the same millisecond.
    return all(rows[i - 1][0] <= rows[i][0] for i in range(1, len(rows)))


def _scanned(original) -> dict:
    raw = visual.scan(original, visual.info(original, "video").get("duration_ms"))
    if not raw["frames"]:
        raise CollatorError("The clip has no frames.")
    if not _ordered(raw["frames"]):
        raise CollatorError("The clip's frame times are out of order.")
    return raw


def _read(ws, sid, meta, originals):
    raw = _scanned((originals or media._Originals(ws)).get(sid, meta))
    frames = raw["frames"]
    found = {"duration_ms": int(raw["duration_ms"]), "frames": len(frames), "tracks": tracks(frames, raw["width"], raw["height"])}
    write_bytes_atomic(_made(_folder(ws)) / (_name(meta) + ".json"), json.dumps(found, separators=(",", ":")).encode())
    _keep_frames(ws, meta, raw)
    return found


def _frames_file(ws, meta) -> Path:
    return _folder(ws) / (_name(meta, FRAMES) + ".frames")


def _keep_frames(ws, meta, raw) -> dict:
    """What is kept of each frame: its time, whether it could be a still, how steady it is, whether the picture is cut
    before it, and how well each ninth of it as it stands upright is focused."""
    seen, turn = _scored(raw["frames"]), round(raw.get("upright", 0) / 90) % 4
    order = {0: range(9), 1: (6, 3, 0, 7, 4, 1, 8, 5, 2), 2: range(8, -1, -1), 3: (2, 5, 8, 1, 4, 7, 0, 3, 6)}[turn]
    rows = [[int(row[0]), int(fit), round(steady, 2), int(cut), *(round(math.sqrt(max(0.0, row[2 + n])), 1) for n in order)]
            for row, fit, steady, cut in zip(raw["frames"], seen["fit"], seen["steady"], seen["cut"])]
    size = (raw["width"], raw["height"]) if turn % 2 == 0 else (raw["height"], raw["width"])
    out = {"width": size[0], "height": size[1], "best": round(seen["best"] ** 2, 2), "rows": rows}
    write_bytes_atomic(_made(_folder(ws)) / _frames_file(ws, meta).name, zlib.compress(json.dumps(out, separators=(",", ":")).encode(), 6))
    return out


def frames(ws, sid: str, meta, originals=None) -> dict:
    """Every frame of a clip that was looked through, read again from the clip where only its stills are on file:

        {"width": 1280, "height": 720,       # of the upright picture
         "best": 8.1,                        # the focus of the clip's sharpest frames, in the measure of a ninth's
         "rows": [[at_ms, usable, steady, cut, nine focuses], ...]}

    `cut` is 1 where the picture is another than the frame before. The ninths are by rows from the top left. A clip
    nobody has looked through yet is refused."""
    _open(ws, meta)
    with contextlib.suppress(OSError, ValueError, zlib.error):
        found = json.loads(zlib.decompress(_frames_file(ws, meta).read_bytes()))
        if (isinstance(found, dict) and all(type(found.get(k)) is int and found[k] > 0 for k in ("width", "height"))
                and _score(found.get("best")) and isinstance(found.get("rows"), list) and found["rows"]
                and all(isinstance(row, list) and len(row) == 13 and type(row[0]) is int and all(map(_score, row[1:])) for row in found["rows"])
                and _ordered(found["rows"])):
            return found
    if not _kept(ws, meta):
        raise CollatorError("This clip was not looked through yet.")
    return _keep_frames(ws, meta, _scanned((originals or media._Originals(ws)).get(sid, meta)))


def _made(folder) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def scan(ws, sid: str, meta, originals=None) -> dict:
    """One clip's tracks and stills, read from the clip unless a scan of these pixels is on file.

        {"duration_ms": 31200, "frames": 936,
         "tracks": [{"track": 0, "from_ms": 400, "to_ms": 9800,
                     "stills": [{"at_ms": 2333, "sharp": 0.0-1.0, "steady": 0.0-1.0}]}]}

    `sharp` and `steady` are relative to the clip's own frames. A track's stills come best first."""
    _open(ws, meta)
    return _kept(ws, meta) or _read(ws, sid, meta, originals)


def on_file(ws, metas) -> dict:
    """The scans on file among these clips, by source. One closed to this reader is left out."""
    return {sid: found for sid, meta in sorted(metas.items()) if photo_looks.open_to(ws, meta) and (found := _kept(ws, meta))}


def catch_up(ws, metas, progress=None, workers=None) -> dict:
    """Scan the clips that have no scan on file: {"made": n, "errors": [...], "on_file": n, "closed": n}. Each is kept as
    it is made, so a run that stops goes on from there. `progress(done, of)` is told of each clip as it is finished."""
    ready = {sid: meta for sid, meta in metas.items() if photo_looks.open_to(ws, meta)}
    have = on_file(ws, ready)
    out = {"made": 0, "errors": [], "on_file": len(have), "closed": len(metas) - len(ready)}
    if len(have) == len(ready):
        return out
    with ws.alone("clips"):
        todo = [sid for sid in sorted(ready) if sid not in have and not _kept(ws, ready[sid])]  # another run may have made some
        if not todo:
            return out
        visual.ready()
        originals, lock = media._Originals(ws), threading.Lock()

        def one(sid):
            reason = None
            try:
                _read(ws, sid, ready[sid], originals)
            except Exception as e:  # noqa: BLE001 - one clip's failure is reported, and the rest are scanned
                reason = str(e) if isinstance(e, (CollatorError, OSError)) else f"{type(e).__name__}: {e}"
            with lock:
                out["made"] += reason is None
                if reason is not None:
                    out["errors"].append({"source_id": sid, "reason": reason})
                if progress:
                    progress(out["made"] + len(out["errors"]), len(todo))

        for _ in parallel.in_order(todo, one, max(1, min(workers or WORKERS, len(todo)))):
            pass
    out["errors"].sort(key=lambda row: row["source_id"])
    return out


def images(ws, sid: str, meta, moments, originals=None) -> dict:
    """The clip's upright picture at each of these moments, by moment, as `image` gives it. Many cost little more than
    one. A moment that cannot be read is left out."""
    _open(ws, meta)
    folder = _folder(ws) / "stills"
    files = {int(at): folder / f"{_name(meta, int(at))}.jpg" for at in moments}
    missing = [at for at in sorted(files) if not files[at].is_file()]
    if missing:
        original = (originals or media._Originals(ws)).get(sid, meta)
        _made(folder)
        mark = f".{os.getpid()}-{threading.get_ident()}.part"
        parts = {at: files[at].with_name("." + files[at].name + mark) for at in missing}
        try:
            failed = visual.frames(original, parts, visual.info(original, "video").get("duration_ms"))
            for at in missing:
                if at not in failed and parts[at].is_file():
                    os.replace(parts[at], files[at])
        finally:
            for part in parts.values():
                with contextlib.suppress(OSError):
                    part.unlink()
    return {at: file for at, file in files.items() if file.is_file()}


def image(ws, sid: str, meta, at_ms: int, originals=None) -> Path:
    """The clip's upright picture at one moment, at the clip's own size, as a file in the workspace's cache."""
    found = images(ws, sid, meta, [at_ms], originals).get(int(at_ms))
    if found is None:
        raise CollatorError("The clip has no picture at that moment.")
    return found


def choose(rows):
    """The still to show for a site, among one track's stills that fit it. Each row is a still with what its fit
    added: {"at_ms", "sharp", "steady", "sure", "covers"}. None when no row will do.

    How sharp it is counts most, then how much of the site it shows and how sure its place is, then how steady."""
    def worth(row):
        return row["sharp"] * (0.25 + 0.75 * min(1.0, row["covers"])) * (0.5 + 0.5 * row["sure"]) * (0.75 + 0.25 * row["steady"])

    rows = [row for row in rows if row["covers"] >= COVERS and row["sure"] > 0]
    return max(rows, key=lambda row: (worth(row), -row["at_ms"])) if rows else None


def heard(ws, sid: str, item) -> list:
    """What was said in a clip, where its speech is on file: [{"from_ms", "to_ms", "text"}], in order."""
    spoken = item.get("speech") or {}
    for locale in sorted(spoken, key=lambda name: (-len(spoken[name].get("segments") or []), name)):
        return [{"from_ms": int(part["start_ms"]), "to_ms": int(part["end_ms"]), "text": part["text"]}
                for part in sorted(spoken[locale].get("segments") or [], key=lambda part: (part["start_ms"], part["end_ms"]))]
    return []


def _around(values, times, reach) -> list:
    """The mean of the values within `reach` of each time."""
    out, low, high, total = [], 0, 0, 0.0
    for at in times:
        while high < len(times) and times[high] <= at + reach:
            total += values[high]
            high += 1
        while times[low] < at - reach:
            total -= values[low]
            low += 1
        out.append(max(0.0, total) / (high - low))
    return out


def _common(turned, shift, wide, high) -> float:
    """How much of one frame a second shows, when `turned` and `shift` carry the first onto it: the first's part inside
    the second or the second's inside the first, whichever is less."""
    grown = abs(turned)
    if not 0.2 < grown < 5:
        return 0.0
    w, h = wide * grown, high * grown  # a turn is left out: what is lost in the corners is small beside a shift
    across = max(0.0, min(w / 2 + shift.real, wide / 2) - max(shift.real - w / 2, -wide / 2))
    down = max(0.0, min(h / 2 + shift.imag, high / 2) - max(shift.imag - h / 2, -high / 2))
    return across * down / max(wide * high, w * h)


def _focus(tiles) -> float:
    """One figure for how well focused a frame is, the middle of the view counting most: what lies sharp behind a
    subject out of focus is no picture of it."""
    return (sum(w * math.sqrt(max(0.0, v)) for w, v in zip(WEIGHTS, tiles)) / sum(WEIGHTS)) ** 0.5


def _scored(rows) -> dict:
    """What each frame of a clip is worth beside its others: how sharp and how steady it is, whether it could be a still
    (`fit`), whether the picture is cut before it, and how it moved since the last frame that was measured."""
    n, times = len(rows), [row[0] for row in rows]
    focus = [_focus(row[2:11]) for row in rows]
    best = sorted(focus)[min(n - 1, int(0.98 * n))] or 1.0
    moves, turns, cut, speed = [0j], [1 + 0j], [True], [0.0]
    since = times[0]
    for row in rows[1:]:
        if len(row) < 16:  # too soon after the last measured frame: the next one that is measured holds its movement too
            moves.append(0j)
            turns.append(1 + 0j)
            cut.append(False)
            speed.append(speed[-1])
            continue
        x, y, grow, turn, agree = row[11:16]
        moves.append(complex(x, y))
        turns.append(complex(1 + grow, turn))
        step = math.hypot(x, y) + (abs(grow) + abs(turn)) / 4
        cut.append(agree < CUT or step > JUMP)
        speed.append(1.0 if cut[-1] else 1000 * step / max(1.0, row[0] - since))
        since = row[0]
    sharp = [min(1.0, f / best) for f in focus]
    steady = [1 / (1 + v / SLOW) for v in _around(speed, times, AROUND_MS)]
    fit = [s >= FAINT and k >= SHAKY and sum(sorted(row[2:11])[-3:]) >= 3 * BLANK for s, k, row in zip(sharp, steady, rows)]
    return {"times": times, "best": best, "sharp": sharp, "steady": steady, "fit": fit, "cut": cut, "moves": moves, "turns": turns}


def tracks(rows, width, height) -> list:
    """The tracks in a clip's frames (`visual.scan`) and the stills of each. The sharpest, steadiest frame not yet in a
    track starts the next one, which runs both ways until the picture is cut or has left half of that frame's view."""
    if not rows:
        return []
    n, seen = len(rows), _scored(rows)
    times, sharp, steady, fit, cut, moves, turns = (seen[key] for key in ("times", "sharp", "steady", "fit", "cut", "moves", "turns"))
    longer = max(width, height, 1)
    wide, high = width / longer, height / longer
    score = [s * (0.5 + 0.5 * k) for s, k in zip(sharp, steady)]
    taken, out = [False] * n, []

    def reach(seed, way):
        turned, shift, at = 1 + 0j, 0j, seed
        while 0 <= at + way < n and not taken[at + way] and not cut[max(at, at + way)]:
            if way > 0:
                turned, shift = turns[at + 1] * turned, turns[at + 1] * shift + moves[at + 1]
            else:
                turned, shift = turned / turns[at], (shift - moves[at]) / turns[at]
            if _common(turned, shift, wide, high) < SHARED:
                break
            at += way
        return at

    for seed in sorted(range(n), key=lambda i: (-score[i], i)):
        if taken[seed] or not fit[seed]:
            continue
        first, last = reach(seed, -1), reach(seed, 1)
        taken[first:last + 1] = [True] * (last + 1 - first)
        if times[last] - times[first] < SHORTEST_MS and last - first + 1 < n:
            continue
        stills = []
        for at in sorted(range(first, last + 1), key=lambda i: (-score[i], i)):
            if len(stills) == MOST or score[at] < NEAR_BEST * score[seed]:
                break
            if fit[at] and all(abs(times[at] - times[other]) >= APART_MS for other in stills):
                stills.append(at)
        out.append({"from_ms": int(times[first]), "to_ms": int(times[last]),
                    "stills": [{"at_ms": int(times[at]), "sharp": round(sharp[at], 3), "steady": round(steady[at], 3)} for at in stills]})
    out.sort(key=lambda track: track["from_ms"])
    return [{"track": number, **track} for number, track in enumerate(out)]
