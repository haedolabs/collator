#!/usr/bin/env python3
"""Find a lesion's earlier visits among every dermoscopy image in the library, not only within one patient.

Each query is the last visit of a lesion from the unseen patients of the lesion model's split. Every distinct
dermoscopy image in the library is a candidate except the query and any copy of it in another collection. A hit is
an image of the same publisher-identified lesion. Needs NumPy.
"""
import argparse
from collections import defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "analytics"))

from collator import image_references as refs, lesion_index, lesion_prints, public_images as public
from bench_sequential_retrieval import split_of

CUTOFFS = (1, 5, 10, 50)


def gallery(root, prints):
    """(image SHA-256s, their vectors, the publisher item IDs of each image) for all dermoscopy images."""
    items = defaultdict(set)
    with refs._database(root) as db:
        for sha, item in db.execute("SELECT sha, item_id FROM items WHERE modality='dermoscopy'"):
            items[sha].add(item)
        if prints == "library":
            shas, rows = [], []
            for sha in sorted(items):
                data, seal = db.execute("SELECT vector, seal FROM assets WHERE sha=?", (sha,)).fetchone()
                shas.append(sha)
                rows.append(refs._vector(sha, data, seal))
            return shas, np.asarray(rows, dtype=np.float32), items
    found = lesion_index.vectors(root, "dermoscopy")
    missing = set(items) - set(found)
    if missing:
        raise ValueError(f"{len(missing)} dermoscopy images have no lesion print. Run: collator references lesion-index")
    shas = sorted(items)
    return shas, np.asarray([found[sha] for sha in shas], dtype=np.float32), items


def benchmark(library, metadata, series_limit, prints):
    root = refs.library_path(library)
    rows = csv.DictReader(io.StringIO(metadata.decode("utf-8-sig"), newline=""))
    selected, _ = public._complete_series(rows, series_limit, False)
    lesion_of = {r["isic_id"]: r["lesion_id"] for series in selected.values() for r in series}
    shas, vectors, items = gallery(root, prints)
    position = {sha: i for i, sha in enumerate(shas)}
    sha_of = {item: sha for sha, ids in items.items() for item in ids}
    lesions_of = [{lesion_of[i] for i in items[sha] if i in lesion_of} for sha in shas]
    queries = []
    for series in selected.values():
        if split_of(series[0]["patient_id"]) != "test" or series[-1]["isic_id"] not in sha_of:
            continue
        queries.append((series[-1]["isic_id"], series[0]["lesion_id"]))
    norms = (vectors.astype(np.float64) ** 2).sum(1)
    ranks = []
    for start in range(0, len(queries), 256):
        batch = queries[start:start + 256]
        Q = vectors[[position[sha_of[item]] for item, _ in batch]].astype(np.float64)
        D = norms[None, :] - 2 * Q @ vectors.T.astype(np.float64) + (Q ** 2).sum(1)[:, None]
        for (item, lesion), row in zip(batch, D):
            own = position[sha_of[item]]
            order = np.lexsort((np.arange(len(row)), row))
            rank, hit = 0, None
            for index in order:
                if index == own or item in items[shas[index]]:
                    continue
                rank += 1
                if lesion in lesions_of[index]:
                    hit = rank
                    break
            ranks.append(hit)
    found = [r for r in ranks if r is not None]
    return {"method": refs.METHOD if prints == "library" else lesion_prints.METHOD, "queries": len(ranks),
            "gallery_dermoscopy_images": len(shas),
            "same_lesion_within": {str(k): sum(r <= k for r in found) for k in CUTOFFS},
            "median_rank_of_first_hit": float(np.median(found)) if found else None,
            "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
            "queries_from": "last visit of each complete series of a test patient (buckets 80-99)",
            "hit": "any other image of the same publisher-identified lesion; copies of the query are skipped"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path, help="official sequential-dermoscopy.csv")
    parser.add_argument("--library", type=Path)
    parser.add_argument("--series-limit", type=int, default=public.MAX_ASSETS)
    parser.add_argument("--prints", choices=("library", "lesion"), default="library")
    args = parser.parse_args()
    data = refs.public_path(args.metadata).read_bytes()
    print(json.dumps(benchmark(args.library, data, args.series_limit, args.prints), indent=2))
