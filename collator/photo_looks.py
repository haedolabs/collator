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
from collections import Counter

from extractors import visual
from . import CollatorError, media, parallel, similarity
from .fsutil import write_bytes_atomic
from .rules import assistant_mode

TURNS = (0, 90, 180, 270)
PROFILE = visual.profile({"like": "object", "margin": 0, "tone": "as-shot", "side": 224, "revision": 2, "turns": list(TURNS)})
METHOD = visual.method(PROFILE) + "-whole-four-turn-mean-1"
RANKING = "ranked-2"
WHOLE = (0.0, 0.0, 1.0, 1.0)
PER_RUN = visual.BATCH // len(TURNS)  # photos in one helper run
NEAREST = 8          # how many of a photo's nearest are kept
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
    if len(prints) != len(TURNS) or any(len(v) != len(prints[0]) for v in prints):
        raise CollatorError("Vision returned incomplete prints.")
    total = None
    for vector in prints:
        length = math.sqrt(math.fsum(v * v for v in vector))
        if not length or not math.isfinite(length):
            raise CollatorError("Vision returned an empty print.")
        total = [v / length for v in vector] if total is None else [t + v / length for t, v in zip(total, vector)]
    length = math.sqrt(math.fsum(t * t for t in total))
    if not length or not math.isfinite(length):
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


def _print(stream):
    """Check a large print in blocks before allocating space for the whole vector."""
    block = 65536
    data = stream.read(block)
    if len(data) < 64:
        return None
    if len(data) == block:
        size, squared = 0, 0.0
        while data:
            if len(data) % 4:
                return None
            size += len(data)
            squared += math.fsum(v * v for v in memoryview(data).cast("f"))
            if not squared <= 1.001:
                return None
            data = stream.read(block)
        if not math.isclose(squared, 1.0, abs_tol=0.001):
            return None
        stream.seek(0)
        vector = array("f")
        for start in range(0, size, block):
            vector.fromfile(stream, min(block, size - start) // 4)
    else:
        vector = array("f", data)
    if math.isclose(math.fsum(v * v for v in vector), 1.0, abs_tol=0.001):
        return vector
    return None


def read(kept) -> dict:
    """The prints at these places, by source. One that cannot be read, or is of another size than the rest, is left out."""
    out = {}
    for sid, place in sorted(kept.items()):
        try:
            with place.open("rb") as stream:
                if (vector := _print(stream)) is not None:
                    out[sid] = vector
        except (OSError, ValueError, EOFError):
            continue
    # A truncated first file must not decide the width of all the rest.
    sizes = Counter(map(len, out.values()))
    if len(sizes) > 1:
        width = max(sizes, key=lambda n: (sizes[n], n))
        return {sid: vector for sid, vector in out.items() if len(vector) == width}
    return out


def _distance(similarity) -> float:
    return math.sqrt(max(0.0, 2.0 - 2.0 * similarity))


def _distances(ranked):
    return {name: [[other, round(_distance(-score), 4)] for score, other in rows] for name, rows in ranked.items()}


def nearest(prints, keys, most=NEAREST) -> dict:
    """For each photo, its nearest among the photos that share its key: [[source, distance], ...], nearest first."""
    groups, out = {}, {}
    for sid in sorted(prints):
        groups.setdefault(keys[sid], []).append(sid)
    sources = {sid: sid for sid in prints}
    for members in groups.values():
        if len(members) > 1:
            out.update(similarity.ranked(prints, members, most, sources, {}))
    return _distances(out)


def _fingerprint(stamps, ranked):
    """A changed score or neighbor can still describe a well-formed ranking."""
    check = hashlib.sha256()
    for sid in sorted(stamps):
        check.update(json.dumps([sid, stamps[sid], ranked[sid]], separators=(",", ":")).encode())
    return check.hexdigest()


def _previous(before, stamps, sources, most):
    """Only complete rankings among unchanged, visible prints can be extended."""
    if not isinstance(before, dict):
        return {}
    old, ranked = before.get("stamps"), before.get("ranked")
    if not isinstance(old, dict) or not isinstance(ranked, dict) or old.keys() != ranked.keys():
        return {}
    if any(sid not in stamps or stamps[sid] != stamp for sid, stamp in old.items()):
        return {}
    counts = Counter(sources[sid] for sid in old)
    for sid, rows in ranked.items():
        if not isinstance(rows, list) or len(rows) != min(most, len(old) - counts[sources[sid]]):
            return {}
        seen = set()
        for pair in rows:
            if not isinstance(pair, list) or len(pair) != 2:
                return {}
            score, other = pair
            if type(score) is not float or not -1.001 <= score <= 1.001:
                return {}
            if not isinstance(other, str) or other not in old or other in seen or sources[sid] == sources[other]:
                return {}
            seen.add(other)
        if rows != sorted(rows):
            return {}
    return ranked if before.get("fingerprint") == _fingerprint(old, ranked) else {}


def table(ws, kept, keys, most=NEAREST, *, sources=None) -> dict:
    """Keep full scores per group. A print alone in its group has been processed but has no neighbors."""
    if not kept:
        return {}
    folder = ws.cache_dir / ("sites" if sources is not None else "regions")
    cache = folder / ("nearest-assistant.json" if assistant_mode() else "nearest.json")
    if sources is None:
        sources = {sid: sid for sid in kept}
    method = [METHOD, RANKING, most]
    old = {}
    if not ws.profile.view_key:
        try:
            saved = json.loads(cache.read_bytes())
            if isinstance(saved, dict) and saved.get("method") == method and isinstance(saved.get("groups"), dict):
                old = saved["groups"]
        except (OSError, ValueError, RecursionError):
            pass
    groups = {}
    for sid, place in sorted(kept.items()):
        try:
            stat = place.stat()
        except OSError:
            continue
        group = json.dumps(keys[sid])
        groups.setdefault(group, {})[sid] = [place.name, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, sources[sid]]
    out, current = {}, {}
    for group, stamps in groups.items():
        before = old.get(group)
        previous = _previous(before, stamps, sources, most)
        if previous.keys() == stamps.keys():
            current[group] = before
            out.update(previous)
            continue
        prints = read({sid: kept[sid] for sid in stamps})
        if not previous.keys() <= prints.keys():
            previous = {}
        ranked = dict(similarity.ranked(prints, list(prints), most, sources, previous))
        used = {sid: stamps[sid] for sid in prints}
        current[group] = {"stamps": used, "ranked": ranked, "fingerprint": _fingerprint(used, ranked)}
        out.update(ranked)
    if current != old and not ws.profile.view_key:
        cache.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(cache, json.dumps({"method": method, "groups": current}, separators=(",", ":")).encode())
    return _distances(out)
