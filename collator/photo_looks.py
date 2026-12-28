"""How alike two whole photos look.

A photo's print is Vision's feature print of its whole upright view at four quarter turns, each scaled to unit length
and averaged, so a photo held another way up lands near itself. It is made once and kept in the workspace's cache. Two
prints are compared by their distance, from 0 for one picture to 2. Photos that look alike may show the same place: that
is a lead for a person to accept, and nothing here records it.

Prints of different kinds of photo are never compared: `nearest` takes a key for each photo and looks only among those
that share it.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from array import array
from operator import mul

from extractors import visual
from . import CollatorError, media, parallel
from .fsutil import write_bytes_atomic

TURNS = (0, 90, 180, 270)
PROFILE = visual.profile({"like": "object", "margin": 0, "tone": "as-shot", "side": 224, "revision": 2, "turns": list(TURNS)})
METHOD = visual.method(PROFILE) + "-whole-four-turn-mean-1"
WHOLE = (0.0, 0.0, 1.0, 1.0)
PER_RUN = visual.BATCH // len(TURNS)  # photos in one helper run
NEAREST = 8          # how many of a photo's nearest are kept
ROWS = 512           # photos compared with all the others in one step
PLAIN_MOST = 1500    # photos of one kind compared without NumPy; more than that wait for it
BOUNDARIES = ("index", "local")  # a photo closed at either is not read for its look


def path(ws, sid, sha256):
    """Where a photo's print is, or will be kept: with those of the sites' views in the cache, or beside the source,
    where versions before this one made it."""
    name = hashlib.sha256(f"{METHOD}:{sha256}".encode()).hexdigest()
    beside = ws.sources_dir / sid / "views" / f"look-{name[:20]}.f32"
    return beside if beside.is_file() else ws.cache_dir / "sites" / "looks" / f"{name[:40]}.f32"


def open_to(ws, meta) -> bool:
    """Whether this reader may compare a source by its pixels."""
    return not meta.get("superseded_by") and not media._hidden(ws, meta, *BOUNDARIES)


def on_file(ws, metas) -> dict:
    """The kept prints among these sources, by source: where each is."""
    out = {}
    for sid, meta in metas.items():
        kept = path(ws, sid, meta["sha256"])
        if kept.is_file():
            out[sid] = kept
    return out


def _pool(prints):
    total = None
    for vector in prints:
        length = math.sqrt(math.fsum(v * v for v in vector))
        if not length:
            raise CollatorError("Vision returned an empty print.")
        total = [v / length for v in vector] if total is None else [t + v / length for t, v in zip(total, vector)]
    length = math.sqrt(math.fsum(t * t for t in total))
    if not length:
        raise CollatorError("Vision returned an empty print.")
    return array("f", (t / length for t in total))


def make(ws, metas, progress=None, workers=4) -> dict:
    """Make and keep the prints not on file for these sources. One run at a time in a workspace; a photo that cannot be
    read is among the `errors`, and the rest are made. `progress(done)` is told of each photo as it is finished."""
    have = on_file(ws, metas)
    todo = [sid for sid in sorted(metas) if sid not in have and open_to(ws, metas[sid])]
    out = {"made": 0, "errors": [], "on_file": len(have)}
    if not todo:
        return out
    with ws.alone("looks"):
        todo = [sid for sid in todo if not path(ws, sid, metas[sid]["sha256"]).is_file()]  # another run may have made some
        if not todo:
            return out
        visual.ready()
        originals, lock = media._Originals(ws), threading.Lock()

        def prints(group):
            """[(source, its print or what kept it from one)] from one run of the helper."""
            crops, ready, found = [], [], []
            for sid in group:
                try:
                    original = originals.get(sid, metas[sid])
                except (CollatorError, OSError) as e:
                    found.append((sid, e))
                    continue
                ready.append(sid)
                crops += [(original, metas[sid]["sha256"], WHOLE, turn, original.parent / "views") for turn in TURNS]
            try:
                vectors = visual.describe(crops, PROFILE, keep=False) if crops else []
            except Exception as e:  # noqa: BLE001 - the run failed as a whole
                if len(ready) > 1:  # each photo in a run of its own, so that the one behind it fails alone
                    return found + [row for sid in ready for row in prints([sid])]
                vectors = [e] * len(crops)
            for n, sid in enumerate(ready):
                four = vectors[n * len(TURNS):(n + 1) * len(TURNS)]
                try:
                    found.append((sid, next((v for v in four if isinstance(v, Exception)), None) or _pool(four)))
                except CollatorError as e:
                    found.append((sid, e))
            return found

        def run(group):
            made, failed = 0, []
            for sid, found in prints(group):
                try:
                    if isinstance(found, Exception):
                        raise found
                    kept = path(ws, sid, metas[sid]["sha256"])
                    kept.parent.mkdir(parents=True, exist_ok=True)
                    write_bytes_atomic(kept, found.tobytes())
                    made += 1
                except Exception as e:  # noqa: BLE001 - one photo's failure is reported, and the rest are compared
                    failed.append({"source_id": sid, "reason": str(e) if isinstance(e, (CollatorError, OSError)) else f"{type(e).__name__}: {e}"})
            with lock:
                out["made"] += made
                out["errors"] += failed
                if progress:
                    progress(out["made"] + len(out["errors"]))
            return made

        groups = [todo[i:i + PER_RUN] for i in range(0, len(todo), PER_RUN)]
        for _ in parallel.in_order(groups, run, max(1, min(workers, len(groups)))):
            pass
    out["errors"].sort(key=lambda row: row["source_id"])
    return out


def read(kept) -> dict:
    """The prints at these places, by source. One that cannot be read, or is of another size than the rest, is left out."""
    out, size = {}, None
    for sid, place in sorted(kept.items()):
        try:
            data = place.read_bytes()
        except OSError:
            continue
        if len(data) < 64 or len(data) % 4 or (size is not None and len(data) != size):
            continue
        size = len(data)
        out[sid] = array("f", data)
    return out


def _distance(similarity) -> float:
    return math.sqrt(max(0.0, 2.0 - 2.0 * similarity))


def nearest(prints, keys, most=NEAREST) -> dict:
    """For each photo, its nearest among the photos that share its key: [[source, distance], ...], nearest first."""
    groups, out = {}, {}
    for sid in sorted(prints):
        groups.setdefault(keys[sid], []).append(sid)
    try:
        import numpy as np
    except ImportError:
        np = None
    for members in groups.values():
        count = len(members)
        if count < 2:
            continue
        keep = min(most, count - 1)
        if np is not None:
            matrix = np.asarray([prints[sid] for sid in members], dtype=np.float32)
            for start in range(0, count, ROWS):
                alike = matrix[start:start + ROWS] @ matrix.T
                rows = np.arange(len(alike))
                alike[rows, start + rows] = -2.0  # never its own neighbor
                order = np.argsort(-alike, axis=1, kind="stable")[:, :keep]
                for row, picks in zip(rows, order):
                    out[members[start + row]] = [[members[other], round(_distance(float(alike[row, other])), 4)] for other in picks]
        elif count <= PLAIN_MOST:
            for at, sid in enumerate(members):
                mine = prints[sid]
                scored = sorted((-sum(map(mul, mine, prints[other])), n) for n, other in enumerate(members) if n != at)[:keep]
                out[sid] = [[members[n], round(_distance(-negative), 4)] for negative, n in scored]
    return out


def table(ws, kept, keys, most=NEAREST) -> dict:
    """`nearest` for the prints at these places, worked out once for one set of prints and kept in the workspace's cache."""
    if len(kept) < 2:
        return {}
    mark = hashlib.sha256(json.dumps([METHOD, most, sorted((sid, place.name, list(keys[sid])) for sid, place in kept.items())]).encode()).hexdigest()
    cache = ws.cache_dir / "regions" / "nearest.json"
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("mark") == mark:
            return saved["nearest"]
    except (OSError, ValueError):
        pass
    found = nearest(read(kept), keys, most)
    cache.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(cache, json.dumps({"mark": mark, "nearest": found}).encode("utf-8"))
    return found
