"""A run that asks a local model where the photos nobody placed were taken, and which part of a region those show whose
labels name only a region with parts: what it would read, and how far it is.

The clips are scanned first, since a clip is read by its best stills (clip_stills.py); then each view is read
(photo_seen.py). A run that stops goes on from there. A source closed to local models is counted and never sent."""
from __future__ import annotations

import json
import threading
import time
from collections import Counter

from . import CollatorError, addons, clip_stills, local_batch, media, photo_looks, photo_regions, photo_seen, region_maps, visual_labels
from .fsutil import write_bytes_atomic

EACH = 8.5  # seconds a look at a view takes while as many are read as the hub serves at once
EACH_PART = 46  # the same where a part is asked for, which takes two questions or more; timed on a busy hub, so rather long than short
MEASURED = 20  # a run that read at least this many says how long the next one takes on this computer
TELLS = 10     # and one under way says how much longer it takes once it has read this many
_RUNS, _RUNS_LOCK = {}, threading.Lock()


@addons.settled()
def waiting(ws, metas, state, found, model=None) -> list:
    """What a run would read of these sources, for each map and subject: {"map", "subject", "ids", "photos", "clips",
    "parts", "checks", "closed", "unscanned", "minutes"}. "parts" are those among them that are placed already, and read for the part
    they show. "checks" are photos labels place, read only to tell whether they are of the subject itself.
    "unscanned" are the clips a run looks through first, which its minutes do not count.
    `found` is photo_regions.index of the same sources. With a `model`, what another one read is read again."""
    maps, rows = region_maps.installed(ws), {}
    loose, within = {}, {}
    for sid, card in found["photos"].items():
        if sid not in metas or card["map"] not in maps or card["kind"] == "close" or card["apart"] and "of" not in card:
            continue
        if part_of := _part_of(card, maps[card["map"]]):
            within[sid] = part_of
        if part_of or all(place["basis"] in ("near", "seen", "site", "alike") for place in card["places"]):  # one still may place a clip whose others are not read yet
            loose[sid] = card
    first = photo_seen.on_file(ws, {sid: metas[sid] for sid in loose}, state, within)
    kept = {view for view, read in first.items() if model in (None, read["model"])}
    # A photo the first look does not place is looked at again.
    told = photo_seen.seconds(ws, {sid: metas[sid] for sid in loose if sid not in within}, state)
    again = {sid: 1 if sid in told else 2 for sid in loose if sid not in within and ((read := first.get(sid + "#image") if sid + "#image" in kept else None) is None
             and photo_seen.looked_twice(state[sid]) or photo_seen.look_left(maps[loose[sid]["map"]], state[sid], read,
             told[sid] if sid in told and model in (None, told[sid]["model"]) else None, told.get(sid, {}).get("asked")))}
    clips = {sid: metas[sid] for sid in loose if state[sid]["capture"]["media_type"] == "video" and photo_looks.open_to(ws, metas[sid])}
    views = photo_seen._views(ws, clips, state)

    def of(card):
        return rows.setdefault((card["map"], card["subject"]), {"map": card["map"], "subject": card["subject"], "ids": [], "photos": 0, "clips": 0, "parts": 0, "checks": 0, "closed": 0, "unscanned": 0, "views": Counter()})

    for sid, card in loose.items():
        row = of(card)
        left = photo_seen.TRACKS if sid in clips and sid not in views else sum(view not in kept for view, _ in views.get(sid, [(sid + "#image", None)])) + again.get(sid, 0)
        if not photo_looks.open_to(ws, metas[sid]):
            row["closed"] += 1
        elif left:
            row["ids"].append(sid)
            row["clips" if sid in clips else "photos"] += 1
            row["parts"] += sid in within
            row["unscanned"] += sid in clips and sid not in views
            row["views"][sid in within] += left
    for sid in found["unchecked"]:
        row = of(found["photos"][sid])
        row["checks"] += 1
        row["views"][False] += 1
        if sid not in row["ids"]:
            row["ids"].append(sid)
            row["photos"] += 1
    pace = _pace(ws)
    return [{**{key: value for key, value in row.items() if key != "views"}, "minutes": minutes(row["views"][False], row["views"][True], pace)} for row in rows.values() if row["ids"] or row["closed"]]


def _part_of(card, chart):
    """The region whose parts are asked about: the one its labels name, also where a reading has narrowed it since."""
    narrowed = card["places"][0].get("narrowed") if len(card["places"]) == 1 else None
    return narrowed["from"] if narrowed else photo_regions.has_parts(card, chart)


def _seconds(looks, parts) -> float:
    return (looks * EACH + parts * EACH_PART) / min(media.label_workers(), looks + parts or 1)


def minutes(looks, parts=0, pace=1.0) -> int:
    """How long that many looks take, and the views asked for a part, in whole minutes and never less than one. `pace` is
    how many times longer than that the last run took."""
    return max(1, round(_seconds(looks, parts) * pace / 60))


def _kept(ws):
    return ws.cache_dir / "sites" / "pace.json"


def _pace(ws) -> float:
    try:
        pace = json.loads(_kept(ws).read_text())["pace"]
        return min(20.0, max(0.05, float(pace)))
    except (OSError, ValueError, TypeError, KeyError):
        return 1.0


def _measured(ws, took):
    """Keep how long a run took against what was reckoned, for the next one's estimate."""
    if took["looks"] + took["parts"] >= MEASURED and took["seconds"] > 0:
        _kept(ws).parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(_kept(ws), json.dumps({"pace": round(took["seconds"] / _seconds(took["looks"], took["parts"]), 3)}).encode())


def reckoner():
    """A function that is given what a run's progress is given, and returns the whole minutes the part under way still takes
    at the pace it has kept, or None where it is too soon to say."""
    began, last = {}, [time.monotonic()]

    def left(what, done, of):
        now, since = time.monotonic(), began.setdefault(what, last[0])  # a part begins where the one before it ended
        last[0] = now
        return None if done < min(TELLS, of) else 0 if done >= of else max(1, round((now - since) / done * (of - done) / 60))
    return left


def read(ws, ids, subject=None, url=None, model=None, transport=None, progress=None, stop=None) -> dict:
    """photo_seen.read of these sources, once the clips among them are scanned. `progress(what, done, of)` is told of
    each clip scanned and each view read. With no model to ask, or none that is sure to answer on this computer
    (local_batch.py), it stops before any picture is opened. One that falls silent later ends the
    run, and the result says so: `asked`, `answered`, `unasked`, `waits`, and `why`, as photo_seen.read gives them. `stop`
    is a callable that says whether to give way. It is asked before each batch of questions and every second while one is
    out, from another thread, so it must be quick; it is not asked while clips are scanned."""
    ids = list(ids)
    if not ids:
        return {"read": 0, "placed": 0, "narrowed": 0, "errors": [], "closed": 0, "unscanned": 0, "asked": 0, "answered": 0, "unasked": 0, "waits": 0, "why": None, "took": {"looks": 0, "parts": 0, "seconds": 0.0}}
    told = progress or (lambda what, done, of: None)
    model_ = visual_labels.Labeler(url, model, transport or local_batch.sender(ws, photo_seen.STEP)).choose()
    state = media._state(ws)
    metas, _ = photo_regions.visible(ws, state)
    clips = {sid: metas[sid] for sid in ids if sid in metas and state[sid]["capture"]["media_type"] == "video"}
    scanned = clip_stills.catch_up(ws, clips, lambda done, of: told("clips", done, of)) if clips else {"errors": []}
    out = photo_seen.read(ws, ids, subject, url, model, transport, progress=lambda done, of: told("views", done, of), stop=stop)
    if out["why"] is None:
        _measured(ws, out["took"])
    failed = {row["source_id"] for row in scanned["errors"]}
    return {**out, "model": model_, "unscanned": max(0, out["unscanned"] - len(failed)), "errors": [*scanned["errors"], *out["errors"]]}


def read_here(ws, ids, progress=None, stop=None) -> dict:
    """`read` with nothing to choose: by a model that only this computer can answer with, or not at all. Where `why` is
    given in the result, `waits` photos and clips are left for a next run. `stop()` returning true ends the run between
    batches, and gives up the one that is out: what was answered is kept."""
    return read(ws, ids, progress=progress, stop=stop)


def progress(ws) -> dict:
    """The run started here: {"running", "what": "clips" | "views", "done", "of"}, with the "minutes" it still takes once
    that can be told, and once it has ended its "result" in counts, or what "stopped" it."""
    with _RUNS_LOCK:
        run = _RUNS.get(str(ws.root))
        return {"running": False, "what": "views", "done": 0, "of": 0} if not run else {
            "running": run["thread"].is_alive(), **{key: run[key] for key in ("map", "subject", "what", "done", "of", "minutes", "result", "stopped") if key in run}}


def in_background(ws, row, transport=None) -> dict:
    """Read a row of `waiting` without keeping the caller waiting, unless a run is under way here."""
    if not row["ids"]:
        raise CollatorError("There is nothing left here to read.")
    key = str(ws.root)
    with _RUNS_LOCK:
        run = _RUNS.get(key)
        if not (run and run["thread"].is_alive()):
            run = _RUNS[key] = {"map": row["map"], "subject": row["subject"], "what": "clips" if row["clips"] else "views", "done": 0, "of": row["clips"] or len(row["ids"])}

            def work():
                left = reckoner()

                def told(what, done, of):
                    run.update(what=what, done=done, of=of)
                    more = left(what, done, of)
                    if more is None:
                        run.pop("minutes", None)
                    else:
                        run["minutes"] = more

                try:
                    out = read(ws, row["ids"], transport=transport, progress=told)
                    run["result"] = {**{key: out[key] for key in ("read", "placed", "narrowed", "closed", "unscanned")}, "errors": len(out["errors"])}
                    if out["why"]:
                        run["stopped"] = f"{out['why']} {out['waits']} photo(s) or clip(s) wait."
                    elif out["errors"]:
                        run["stopped"] = f"{len(out['errors'])} photo(s) or clip(s) could not be read: {out['errors'][0]['reason']}"
                except Exception as e:  # noqa: BLE001 - a background run says what stopped it and ends; the page stays up
                    run["stopped"] = str(e) or type(e).__name__

            run["thread"] = threading.Thread(target=work, name="collator-reading", daemon=True)
            run["thread"].start()
    return progress(ws)
