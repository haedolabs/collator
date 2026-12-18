"""Lesion prints of a reference library's skin images, kept in their own file beside its index.

Each distinct dermoscopy and clinical image keeps its pooled print, before any learned map, sealed like the
library's own descriptors, and its print under the current lesion model. A new model needs only a projection, not a
new pass over the images. The library's own index is read and never changed.
"""
from __future__ import annotations

import hashlib
import heapq
import math
import sqlite3
import sys
from array import array
from contextlib import closing, contextmanager

from . import CollatorError, image_references as refs, lesion_prints

DB_NAME = "lesion-prints.sqlite"
MODALITIES = ("dermoscopy", "clinical")
CHUNK = 400  # images described and committed together; an interrupted run resumes after the last chunk
POOLED_DIMS = 768


@contextmanager
def _database(root, *, create=False):
    path = root / DB_NAME
    if path.is_symlink():
        raise CollatorError("The lesion print database cannot be a symbolic link.")
    if not create and not path.is_file():
        raise CollatorError("This library has no lesion prints yet. Run: collator references lesion-index")
    try:
        uri = path.as_uri() + ("?mode=rwc" if create else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=60, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if create:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    db.execute("CREATE TABLE format(version INTEGER, method TEXT)")
                    db.execute("INSERT INTO format VALUES(1, ?)", (lesion_prints.INPUT_METHOD,))
                    db.execute("CREATE TABLE pooled(sha TEXT PRIMARY KEY, vector BLOB NOT NULL, seal TEXT NOT NULL)")
                    db.execute("""CREATE TABLE projected(method TEXT, sha TEXT REFERENCES pooled, vector BLOB NOT NULL,
                                 seal TEXT NOT NULL, PRIMARY KEY(method, sha)) WITHOUT ROWID""")
                db.commit()
            db.execute("BEGIN")
            if db.execute("SELECT version, method FROM format").fetchall() != [(1, lesion_prints.INPUT_METHOD)]:
                raise CollatorError("Incompatible lesion print file.")
            yield db
    except (sqlite3.Error, OSError) as e:
        raise CollatorError(f"Could not use the lesion prints: {e}") from e


def _seal(method, sha, data):
    return hashlib.sha256(method.encode() + b"\0" + sha.encode("ascii") + b"\0" + data).hexdigest()


def _read(method, sha, data, seal, dims):
    if not isinstance(data, bytes) or len(data) != 4 * dims or _seal(method, sha, data) != seal:
        raise CollatorError(f"Corrupt lesion print: {sha}")
    vector = array("f", data)
    if sys.byteorder != "little":
        vector.byteswap()
    return vector


def _bytes(vector):
    vector = array("f", vector)
    if sys.byteorder != "little":
        vector.byteswap()
    return vector.tobytes()


def _skin_assets(root):
    with refs._database(root) as db:
        return [sha for (sha,) in db.execute(
            f"SELECT DISTINCT sha FROM items WHERE modality IN ({','.join('?' * len(MODALITIES))}) ORDER BY sha", MODALITIES)]


def index(library=None, *, jobs=4, limit=None, progress=None):
    """Describe every skin image not yet printed, then project every print the current model lacks."""
    root = refs.library_path(library)
    metric = lesion_prints.Metric()
    shas = _skin_assets(root)
    with _database(root, create=True) as db:
        have = {sha for (sha,) in db.execute("SELECT sha FROM pooled")}
    todo = [sha for sha in shas if sha not in have][:limit]
    failed = {}
    for start in range(0, len(todo), CHUNK):
        chunk = todo[start:start + CHUNK]
        rows = []
        for sha, vector in zip(chunk, lesion_prints.pooled([refs._original(root, sha) for sha in chunk], jobs)):
            if isinstance(vector, Exception):
                failed[sha] = str(vector)
                continue
            data = _bytes(vector)
            rows.append((sha, data, _seal(lesion_prints.INPUT_METHOD, sha, data)))
        with _database(root, create=True) as db:
            db.executemany("INSERT OR REPLACE INTO pooled VALUES(?,?,?)", rows)
            db.commit()
        if progress:
            progress(min(start + CHUNK, len(todo)), len(todo))
    with _database(root, create=True) as db:
        missing = [(sha, _read(lesion_prints.INPUT_METHOD, sha, data, seal, POOLED_DIMS)) for sha, data, seal in db.execute(
            "SELECT p.sha, p.vector, p.seal FROM pooled p WHERE NOT EXISTS "
            "(SELECT 1 FROM projected q WHERE q.method=? AND q.sha=p.sha)", (lesion_prints.METHOD,))]
    projected = metric.project_many([vector for _, vector in missing])
    with _database(root, create=True) as db:
        db.executemany("INSERT OR REPLACE INTO projected VALUES(?,?,?,?)", [
            (lesion_prints.METHOD, sha, data, _seal(lesion_prints.METHOD, sha, data))
            for (sha, _), data in ((item, _bytes(vector)) for item, vector in zip(missing, projected))])
        db.commit()
    return {**status(root), "described_now": len(todo) - len(failed), "projected_now": len(missing),
            "failed": failed}


def status(library=None):
    root = refs.library_path(library)
    shas = set(_skin_assets(root))
    with _database(root) as db:
        pooled = {sha for (sha,) in db.execute("SELECT sha FROM pooled")}
        projected = {sha for (sha,) in db.execute("SELECT sha FROM projected WHERE method=?", (lesion_prints.METHOD,))}
    return {"skin_images": len(shas), "pooled": len(pooled & shas), "projected": len(projected & shas),
            "pooled_method": lesion_prints.INPUT_METHOD, "method": lesion_prints.METHOD,
            "modalities": list(MODALITIES)}


def vectors(library=None, modality=None):
    """Every current-model print in the library, by image SHA-256, for one modality or all skin images."""
    root = refs.library_path(library)
    with refs._database(root) as ref:
        wanted = {sha for (sha,) in ref.execute(
            "SELECT DISTINCT sha FROM items WHERE modality=?" if modality else
            f"SELECT DISTINCT sha FROM items WHERE modality IN ({','.join('?' * len(MODALITIES))})",
            (modality,) if modality else MODALITIES)}
    out = {}
    with _database(root) as db:
        for sha, data, seal in db.execute("SELECT sha, vector, seal FROM projected WHERE method=?", (lesion_prints.METHOD,)):
            if sha in wanted:
                vector = _read(lesion_prints.METHOD, sha, data, seal, len(data) // 4)
                out[sha] = vector
    return out


def search(library, query_path, modality, limit=10):
    """Nearest library images to one whole photograph under the lesion print, with their publisher records."""
    if modality not in MODALITIES or type(limit) is not int or not 1 <= limit <= refs.MAX_LIMIT:
        raise CollatorError(f"Give dermoscopy or clinical and a limit from 1 to {refs.MAX_LIMIT}.")
    root = refs.library_path(library)
    path = refs.public_path(query_path)
    refs._raster(path)
    own = refs._hash(path)
    query, = lesion_prints.describe([path])
    if isinstance(query, Exception):
        raise CollatorError(f"Query {path.name}: {query}")
    heap, compared = [], 0
    for sha, vector in vectors(root, modality).items():
        if sha == own:
            continue
        compared += 1
        entry = (-math.dist(query, vector), -int(sha, 16), sha)
        if len(heap) < limit:
            heapq.heappush(heap, entry)
        elif entry > heap[0]:
            heapq.heapreplace(heap, entry)
    matches = []
    with refs._database(root) as db:
        for rank, (neg, _, sha) in enumerate(sorted(heap, reverse=True), 1):
            sources = refs._sources(db, root, modality, sha, None, None)
            matches.append({**sources[0], "sources": sources, "sha256": sha, "distance": -neg, "rank": rank})
    return {"modality": modality, "method": lesion_prints.METHOD, "metric": "euclidean", "compared_assets": compared,
            "matches": matches}
