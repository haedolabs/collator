"""Local publisher rasters and their provenance, separate from evidence workspaces."""
from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from array import array
from contextlib import closing, contextmanager
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit

from extractors import visual
from . import ROOT, CollatorError, setting
from .workspace import CONFIG

MODALITIES = ("clinical", "dermoscopy", "histology")
PROFILE = visual.profile({"like": "object", "margin": 0, "side": 224, "turns": [0]})
METHOD = visual.method(PROFILE) + "-upright-square-l2-v1"
DIMS = 2048
BATCH = 24
MAX_LIMIT = 100
MAX_BYTES = 128 * 1024 * 1024
MAX_PIXELS = 64_000_000
FULL = (0, 0, 1, 1)
DB_NAME = "image-references.sqlite"


def public_path(path):
    path = Path(path).expanduser().resolve()
    if any((p / CONFIG).is_file() or (p / ".git").exists() for p in (path, *path.parents)):
        raise CollatorError("Keep public image libraries and their inputs outside case workspaces and git repositories.")
    return path


def library_path(value=None):
    root = public_path(value or setting("IMAGE_LIBRARY") or Path.home() / "Datasets" / "Collator" / "library")
    if root.is_relative_to(ROOT) or ROOT.is_relative_to(root):
        raise CollatorError("Choose a separate reference library outside Collator and its workspaces.")
    return root


@contextmanager
def _database(root, *, create=False):
    path = root / DB_NAME
    if path.is_symlink():
        raise CollatorError("The reference database cannot be a symbolic link.")
    try:
        if create:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
        uri = path.as_uri() + ("?mode=rwc" if create else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=60, isolation_level=None)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN IMMEDIATE" if create else "BEGIN")
            if create and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                db.execute("CREATE TABLE format(version INTEGER, method TEXT)")
                db.execute("INSERT INTO format VALUES(1, ?)", (METHOD,))
                db.execute("CREATE TABLE assets(sha TEXT PRIMARY KEY, vector BLOB NOT NULL, seal TEXT NOT NULL)")
                db.execute("""CREATE TABLE items(collection TEXT, item_id TEXT, modality TEXT NOT NULL,
                             sha TEXT NOT NULL REFERENCES assets, provenance TEXT NOT NULL, seal TEXT NOT NULL,
                             PRIMARY KEY(collection, item_id)) WITHOUT ROWID""")
                db.execute("CREATE INDEX modality_assets ON items(modality, sha)")
            if db.execute("SELECT version, method FROM format").fetchall() != [(1, METHOD)]:
                raise CollatorError("Incompatible reference library format or feature method.")
            if create:
                db.commit()
            yield db
    except (sqlite3.Error, OSError) as e:
        raise CollatorError(f"Could not use the local reference library: {e}") from e


def _text(value):
    return isinstance(value, str) and value.strip() and "\0" not in value


def _fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Repeated field: {key}")
        obj[key] = value
    return obj


def _manifest_rows(manifest):
    public_path(manifest)
    if not manifest.is_file():
        raise CollatorError("Give a local public-reference manifest outside any case workspace.")
    required = {"collection", "item_id", "path", "modality", "labels", "source_url", "license", "credit"}
    text_fields = {"case_id", "specimen", "stain", "acquisition", "article_doi", "article_url", "label_basis",
                   "image_manipulation", "tbp_tile_type", "source_split", "collection_url"}
    identifiers = {"lesion_id", "slide_id"}
    optional = text_fields | identifiers | {"magnification", "body_sites", "label_weights", "acquisition_day", "tile_xy",
                                            "pyramid_level", "microns_per_pixel", "level_downsample", "slide_sha256", "inpainted"}
    with manifest.open("rb") as f:
        line = 0
        while True:
            raw = f.readline(262145)
            if not raw:
                return
            line += 1
            try:
                if len(raw) > 262144:
                    raise ValueError("Row exceeds 256 KiB.")
                if not raw.strip():
                    continue
                row = json.loads(raw.decode("utf-8"), object_pairs_hook=_fields)
                if not isinstance(row, dict) or not required <= row.keys() <= required | optional:
                    raise ValueError("Missing or unknown publisher fields.")
                for key in required - {"labels"} | (text_fields & row.keys()):
                    if not _text(row[key]):
                        raise ValueError(f"{key} must be a nonempty string.")
                for key in identifiers & row.keys():
                    value = row[key]
                    if not _text(value) or len(value) > 120 or not value.isprintable():
                        raise ValueError(f"{key} must be a printable publisher identifier of at most 120 characters.")
                if "acquisition_day" in row and (type(row["acquisition_day"]) is not int or row["acquisition_day"] < 0):
                    raise ValueError("acquisition_day must be a nonnegative source-relative integer.")
                if "inpainted" in row and type(row["inpainted"]) is not bool:
                    raise ValueError("inpainted must be a publisher-supplied boolean.")
                if "tile_xy" in row:
                    xy = row["tile_xy"]
                    if not isinstance(xy, list) or len(xy) != 2 or any(type(v) is not int or v < 0 for v in xy):
                        raise ValueError("tile_xy must be a pair of nonnegative integer coordinates.")
                if "slide_sha256" in row and not (isinstance(row["slide_sha256"], str)
                                                  and re.fullmatch("[a-f0-9]{64}", row["slide_sha256"])):
                    raise ValueError("slide_sha256 must be the hexadecimal SHA-256 of the slide.")
                if "pyramid_level" in row and (type(row["pyramid_level"]) is not int or row["pyramid_level"] < 0):
                    raise ValueError("pyramid_level must be a nonnegative integer.")
                if "microns_per_pixel" in row:
                    scale = row["microns_per_pixel"]
                    if (not isinstance(scale, list) or len(scale) != 2
                            or not all(type(v) in (int, float) and 0 < v <= sys.float_info.max for v in scale)):
                        raise ValueError("microns_per_pixel must contain positive finite horizontal and vertical sampling scales.")
                if "level_downsample" in row and not (type(row["level_downsample"]) in (int, float)
                                                      and 1 <= row["level_downsample"] <= sys.float_info.max):
                    raise ValueError("level_downsample must be a finite factor of one or greater.")
                for key in ["labels", "body_sites"]:
                    values = row.get(key, [])
                    if not isinstance(values, list) or not all(_text(s) for s in values):
                        raise ValueError(f"{key} must be a list of publisher strings.")
                if row["modality"] not in MODALITIES:
                    raise ValueError("Unknown image modality.")
                for key in ("source_url", "article_url", "collection_url"):
                    if key in row:
                        url = urlsplit(row[key])
                        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
                            raise ValueError(f"{key} must identify an HTTP(S) publisher page without credentials.")
                weights = row.get("label_weights", {})
                if not isinstance(weights, dict) or not all(
                        _text(k) and type(v) in (int, float) and 0 <= v <= sys.float_info.max for k, v in weights.items()):
                    raise ValueError("label_weights must map publisher strings to finite nonnegative numbers.")
                mag = row.get("magnification", "")
                if "magnification" in row and not (_text(mag) or type(mag) in (int, float) and 0 < mag <= sys.float_info.max):
                    raise ValueError("magnification must be a publisher string or positive finite number.")
                path = public_path((manifest.parent / row.pop("path")).resolve(strict=True))
                if not path.is_relative_to(manifest.parent) or not path.is_file():
                    raise ValueError("Raster path must be a local file under the manifest directory, outside a workspace.")
                # Reject unpaired surrogate escapes before a row reaches SQLite or a filename reaches ImageIO.
                json.dumps(row, ensure_ascii=False).encode("utf-8")
            except (CollatorError, ValueError, OSError, RuntimeError) as e:
                raise CollatorError(f"Manifest line {line}: {e}") from e
            yield line, path, row


def _hash(path, destination=None):
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise CollatorError("Expected a local raster file of at most 128 MiB.")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as src:
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_BYTES:
                raise CollatorError("Raster exceeds 128 MiB.")
            digest.update(chunk)
            if destination is not None:
                destination.write(chunk)
    return digest.hexdigest()


def _snapshot(path, target):
    with target.open("xb") as dst:
        return _hash(path, dst)


def _original(root, sha):
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise CollatorError("Invalid reference asset digest.")
    path = root / "originals" / sha[:2] / sha
    if path.resolve() != path:
        raise CollatorError("A reference original path contains a symbolic link.")
    return path


def _verify(path, sha):
    if not path.is_file() or _hash(path) != sha:
        raise CollatorError(f"Missing or corrupt reference original: {sha}")


def _raster(path):
    with path.open("rb") as f:
        head = f.read(32)
    if not (head.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"II*\0", b"MM\0*", b"GIF87a", b"GIF89a"))
            or head[:4] == b"RIFF" and head[8:12] == b"WEBP"
            or head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"avif")):
        raise CollatorError("Expected a JPEG, PNG, TIFF, GIF, WebP, or HEIF-family raster field or exported tile.")
    info = visual.info(path, "image")
    if min(info["width"], info["height"]) < 1 or info["width"] * info["height"] > MAX_PIXELS:
        raise CollatorError("Use an exported raster field of at most 64 megapixels.")


def _seal(sha, data):
    return hashlib.sha256(METHOD.encode() + b"\0" + sha.encode("ascii") + b"\0" + data).hexdigest()


def _checked(sha, data, seal):
    if not isinstance(data, bytes) or len(data) != 4 * DIMS or _seal(sha, data) != seal:
        raise CollatorError(f"Corrupt reference feature vector: {sha}")
    return data


def _vector(sha, data, seal):
    vector = array("f", _checked(sha, data, seal))
    if sys.byteorder != "little":
        vector.byteswap()
    return vector


def _describe(inputs, context):
    crops = []
    checked = set()
    for sha, path, box in inputs:
        if path not in checked:
            try:
                _raster(path)
            except CollatorError as e:
                raise CollatorError(f"{context} {path.name}: {e}") from e
            checked.add(path)
        crops.append((path, sha, box, 0, path.parent))
    vectors = visual.describe(crops, PROFILE, keep=False)
    if len(vectors) != len(crops):
        raise CollatorError("Incomplete reference feature batch.")
    for crop, vector in zip(crops, vectors):
        if isinstance(vector, Exception):
            raise CollatorError(f"{context} {crop[0].name}: {vector}")
        if len(vector) != DIMS or not all(map(math.isfinite, vector)):
            raise CollatorError("Incompatible reference feature vector.")
    return vectors


@contextmanager
def _publishing(db, root):
    """Publish new links before committing their index, under the same writer lock."""
    links = []
    db.execute("BEGIN IMMEDIATE")
    try:
        yield links
        if links:
            for folder in {p.parent for p in links} | {root / "originals", root}:
                fd = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        db.commit()
    except BaseException:
        if db.in_transaction:
            for link in links:
                link.unlink(missing_ok=True)
            db.rollback()
        raise


def _batch(db, root, rows):
    added = new_assets = 0
    with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as stage:
        pending, items = {}, []
        for line, path, row in rows:
            copy = Path(stage) / str(line)
            sha = _snapshot(path, copy)
            if sha not in pending:
                pending[sha] = copy
            else:
                copy.unlink()
            items.append((line, sha, row))
        with _publishing(db, root) as links:
            missing = []
            for sha, copy in pending.items():
                existing = db.execute("SELECT vector, seal FROM assets WHERE sha=?", (sha,)).fetchone()
                if existing is None:
                    missing.append((sha, copy))
                else:
                    _vector(sha, *existing)
                    _verify(_original(root, sha), sha)
            new_rows = {}
            for line, sha, row in items:
                provenance = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                values = (row["collection"], row["item_id"], row["modality"], sha, provenance,
                          _seal(sha, provenance.encode()))
                key = values[:2]
                old = new_rows.get(key) or db.execute("SELECT * FROM items WHERE collection=? AND item_id=?", key).fetchone()
                if old is None:
                    new_rows[key] = values
                elif old != values:
                    raise CollatorError(f"Manifest line {line}: publisher ID already has different bytes or provenance.")
            inputs = [(sha, copy, FULL) for sha, copy in missing]
            for (sha, copy), vector in zip(missing, _describe(inputs, "Manifest line") if inputs else []):
                target = _original(root, sha)
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    _verify(target, sha)
                else:
                    copy.chmod(0o444)
                    with copy.open("rb") as f:
                        os.fsync(f.fileno())
                    os.link(copy, target)
                    links.append(target)
                little = array("f", vector)
                if sys.byteorder != "little":
                    little.byteswap()
                data = little.tobytes()
                db.execute("INSERT INTO assets VALUES(?,?,?)", (sha, data, _seal(sha, data)))
                new_assets += 1
            db.executemany("INSERT INTO items VALUES(?,?,?,?,?,?)", new_rows.values())
            added = len(new_rows)
    return added, new_assets


def import_manifest(library, manifest):
    """Commit complete batches. A retry reuses each verified asset and identical publisher row."""
    root = library_path(library)
    counts = {"rows": 0, "added": 0, "unchanged": 0, "new_assets": 0}
    with _database(root, create=True) as db:
        rows = _manifest_rows(Path(manifest).expanduser().resolve())
        with closing(rows):
            while batch := list(islice(rows, BATCH)):
                added, assets = _batch(db, root, batch)
                counts["added"] += added
                counts["new_assets"] += assets
                counts["rows"] += len(batch)
    counts["unchanged"] = counts["rows"] - counts["added"]
    return counts


def _verify_assets(db, root):
    counts = {"checked_assets": 0, "missing_originals": 0, "unreadable_or_changed_originals": 0, "invalid_vectors": 0}
    for sha, data, seal in db.execute("SELECT sha,vector,seal FROM assets"):
        counts["checked_assets"] += 1
        try:
            path = _original(root, sha)
            if path.exists():
                _verify(path, sha)
            else:
                counts["missing_originals"] += 1
        except (CollatorError, OSError):
            counts["unreadable_or_changed_originals"] += 1
        try:
            _vector(sha, data, seal)
        except CollatorError:
            counts["invalid_vectors"] += 1
    return counts


def status(library, *, verify=False):
    """Count committed publisher items and optionally check every stored raster and descriptor."""
    root = library_path(library)
    with _database(root) as db:
        counts = {}
        for field in ("modality", "collection"):
            counts["by_" + field] = {name: {"items": n, "distinct_assets": assets} for name, n, assets in
                                     db.execute(f"SELECT {field}, count(*), count(DISTINCT sha) FROM items GROUP BY {field}")}
        items = db.execute("SELECT count(*) FROM items").fetchone()[0]
        assets = db.execute("SELECT count(*) FROM assets").fetchone()[0]
        labeled = 0
        for sha, provenance, seal in db.execute("SELECT sha,provenance,seal FROM items"):
            labeled += bool(_publisher_row(sha, provenance, seal)["labels"])
        if verify:
            counts["verification"] = _verify_assets(db, root)
    return {**counts, "items": items, "distinct_assets": assets, "method": METHOD,
            "coverage": {"items_with_labels": labeled, "items_without_labels": items - labeled,
                         "scope": "Committed raster images, fields, and exported tiles."}}


def _box(box):
    if box is None:
        return FULL
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or not all(type(x) in (int, float) and 0 <= x <= 1 for x in box)):
        raise CollatorError("Give an upright [left, top, width, height] box in image fractions.")
    x, y, w, h = box
    if not w or not h or x + w > 1 or y + h > 1:
        raise CollatorError("Query box must fit inside the upright image.")
    return tuple(box)


def _queries(db, root, requests):
    keys, vectors, missing = [], {}, {}
    paths = {}
    with tempfile.TemporaryDirectory(prefix="collator-reference-query-") as folder:
        for i, request in enumerate(requests):
            if not isinstance(request, dict) or "path" not in request or request.keys() - {"path", "query_sha256", "box"}:
                raise CollatorError("Each query takes a local path and optional query_sha256 and box.")
            box = _box(request.get("box"))
            original = Path(request["path"])
            if original not in paths:
                path = Path(folder) / str(i)
                paths[original] = (_snapshot(original, path), path)
            sha, path = paths[original]
            if request.get("query_sha256") is not None and sha != request["query_sha256"]:
                raise CollatorError("Query bytes do not match the supplied SHA-256.")
            key = (sha, box)
            keys.append(key)
            if key in vectors or key in missing:
                continue
            existing = None
            if box == FULL:
                existing = db.execute("SELECT vector, seal FROM assets WHERE sha=?", (sha,)).fetchone()
            if existing:
                _verify(_original(root, sha), sha)
                vectors[key] = tuple(_vector(sha, *existing))
            else:
                missing[key] = (sha, path, box)
        if missing:
            for key, vector in zip(missing, _describe(missing.values(), "Query")):
                vectors[key] = tuple(vector)
    return [(sha, vectors[(sha, box)]) for sha, box in keys]


def _publisher_row(sha, provenance, seal):
    if _seal(sha, provenance.encode()) != seal:
        raise CollatorError("Corrupt publisher provenance.")
    return json.loads(provenance)


def _matches_filters(row, stain, label):
    return ((stain is None or row.get("stain", "").strip().casefold() == stain)
            and (label is None or any(s.strip().casefold() == label for s in row["labels"])))


def _sources(db, root, modality, sha, stain, label):
    _verify(_original(root, sha), sha)
    sources = []
    for collection, item_id, provenance, seal in db.execute(
            "SELECT collection,item_id,provenance,seal FROM items WHERE sha=? AND modality=? ORDER BY collection,item_id",
            (sha, modality)):
        row = _publisher_row(sha, provenance, seal)
        if (row["collection"], row["item_id"], row["modality"]) != (collection, item_id, modality):
            raise CollatorError("Publisher index does not match its provenance.")
        if _matches_filters(row, stain, label):
            sources.append(row)
    return sources


def _candidates(db, modality, stain, label):
    if stain is None and label is None:
        yield from db.execute("""SELECT m.sha, a.vector, a.seal FROM
                (SELECT DISTINCT sha FROM items WHERE modality=?) m LEFT JOIN assets a ON a.sha=m.sha""", (modality,))
        return
    # The modality/sha index groups mirrors, so only eligible vectors are read, once per query batch.
    last = None
    for sha, provenance, seal in db.execute(
            "SELECT sha,provenance,seal FROM items WHERE modality=? ORDER BY sha", (modality,)):
        row = _publisher_row(sha, provenance, seal)
        if row["modality"] != modality:
            raise CollatorError("Publisher index does not match its provenance.")
        if sha != last and _matches_filters(row, stain, label):
            asset = db.execute("SELECT vector,seal FROM assets WHERE sha=?", (sha,)).fetchone()
            if asset is None:
                raise CollatorError(f"Missing reference feature vector: {sha}")
            yield sha, *asset
            last = sha


def _neighbors(db, root, queries, modality, limit, stain, label, library=None):
    filters = (stain.casefold() if stain else None, label.casefold() if label else None)
    if library is None:
        found = _scan_neighbors(db, queries, modality, limit, filters)
    else:
        found = [_matrix_neighbors(library, own, query, limit) for own, query in queries]
    records = {}
    results = []
    for nearest, count in found:
        matches = []
        for rank, (distance, sha) in enumerate(nearest, 1):
            if sha not in records:
                records[sha] = _sources(db, root, modality, sha, *filters)
                if not records[sha]:
                    raise CollatorError("The public image library changed during this search; run it again.")
            sources = records[sha]
            matches.append({**sources[0], "sources": sources, "sha256": sha, "distance": distance, "rank": rank})
        results.append({"modality": modality, "method": METHOD, "metric": "euclidean", "compared_assets": count,
                        "stain": stain, "label": label, "matches": matches})
    return results


def _scan_neighbors(db, queries, modality, limit, filters):
    """Each query's nearest assets, nearest first (the lower fingerprint first on a tie), and how many it was compared with."""
    heaps = [[] for _ in queries]
    compared = [0] * len(queries)
    for sha, data, seal in _candidates(db, modality, *filters):
        vector = tuple(_vector(sha, data, seal))
        tie = -int(sha, 16)
        for i, (own, query) in enumerate(queries):
            if own == sha:
                continue
            compared[i] += 1
            heap = heaps[i]
            entry = (-visual.distance(query, vector), tie, sha)
            if len(heap) < limit:
                heapq.heappush(heap, entry)
            elif entry > heap[0]:
                heapq.heapreplace(heap, entry)
    return [([(-neg, sha) for neg, _, sha in sorted(heap, reverse=True)], count) for heap, count in zip(heaps, compared)]


class _Library:
    """One modality's checked vectors as a matrix, read once for every query of a search."""

    def __init__(self, np, db, modality, filters):
        rows = []
        for sha, data, seal in _candidates(db, modality, *filters):
            rows.append((sha, _checked(sha, data, seal)))
        self.np = np
        self.shas = [sha for sha, _ in rows]
        self.matrix = np.empty((len(rows), DIMS), dtype=np.float32)
        for i, (_, data) in enumerate(rows):
            self.matrix[i] = np.frombuffer(data, dtype="<f4")
        del rows
        self.norms = np.empty(len(self.shas), dtype=np.float64)
        for start in range(0, len(self.shas), 4096):
            part = self.matrix[start:start + 4096].astype(np.float64)
            self.norms[start:start + 4096] = (part * part).sum(1)
        self.biggest = float(self.norms.max()) if len(self.shas) else 0.0

    def vector(self, j):
        return tuple(map(float, self.matrix[j]))


EXTRA = 8  # candidates kept beyond the limit, so a near tie at the edge is measured exactly


def _matrix_neighbors(library, own, query, limit):
    """What `_scan_neighbors` finds for one query. The matrix proposes the nearest assets; `visual.distance` decides.

    A query whose next candidate is not clearly farther than its last neighbor is measured against every asset."""
    np = library.np
    count = len(library.shas)
    compared = count - library.shas.count(own)
    if not count:
        return [], 0
    q = np.array(query, dtype=np.float64)
    q_norm = float(q @ q)
    # Squared distance less the query's own norm, in single precision; its rounding is bounded by `slack`.
    approx = library.norms - 2.0 * (library.matrix @ q.astype(np.float32)).astype(np.float64)
    keep = min(count, limit + 1 + EXTRA)
    if keep < count:
        near = np.argpartition(approx, keep - 1)[:keep].tolist()
        beyond = float(np.partition(approx, keep)[keep]) + q_norm
    else:
        near, beyond = range(count), None
    exact = sorted((visual.distance(query, library.vector(j)), int(library.shas[j], 16), library.shas[j])
                   for j in near if library.shas[j] != own)[:limit]
    slack = 4 * DIMS * 2.0 ** -24 * (q_norm + library.biggest)
    if beyond is not None and len(exact) == limit and not beyond - slack > exact[-1][0] ** 2:
        exact = sorted((visual.distance(query, library.vector(j)), int(library.shas[j], 16), library.shas[j])
                       for j in range(count) if library.shas[j] != own)[:limit]
    return [(distance, sha) for distance, _, sha in exact], compared


def search_many(library, queries, modality, limit=10, *, stain=None, label=None):
    """Yield in input order. Each bounded query batch sees one database snapshot. With NumPy, every batch is compared
    with the vectors of the first one's snapshot, read once."""
    if modality not in MODALITIES or type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise CollatorError(f"Give a supported modality and a limit from 1 to {MAX_LIMIT}.")
    if stain is not None:
        if modality != "histology" or not _text(stain):
            raise CollatorError("A stain filter needs histology and a nonempty publisher stain string.")
        stain = stain.strip()
    if label is not None:
        if not _text(label):
            raise CollatorError("A reference label filter needs a nonempty publisher label.")
        label = label.strip()
    root = library_path(library)
    try:
        import numpy  # optional: the same neighbors, found faster
    except ImportError:
        numpy = None
    loaded = None
    requests = iter(queries)
    while batch := list(islice(requests, BATCH)):
        with _database(root) as db:
            if numpy is not None and loaded is None:
                filters = (stain.casefold() if stain else None, label.casefold() if label else None)
                loaded = _Library(numpy, db, modality, filters)
            results = _neighbors(db, root, _queries(db, root, batch), modality, limit, stain, label, loaded)
        yield from results


def search(library, query_path, modality, limit=10, *, query_sha256=None, box=None, stain=None, label=None):
    """Exact Euclidean neighbors among distinct assets; labels belong to publisher records."""
    request = {"path": query_path, "query_sha256": query_sha256, "box": box}
    return next(search_many(library, [request], modality, limit, stain=stain, label=label))
