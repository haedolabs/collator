#!/usr/bin/env python3
"""Rank dated ISIC dermoscopy against earlier lesions from the same publisher-identified patient."""
import argparse
from array import array
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collator import image_references as refs, lesion_prints, public_images as public

# The lesion model learned from patients 0-59 of this split and chose its settings on 60-79; only 80-99 are unseen.
SPLITS = (("train", 60), ("check", 80), ("test", 100))


def split_of(patient):
    bucket = int(hashlib.sha256(f"lesion-split-v1:{patient}".encode()).hexdigest(), 16) % 100
    return next(name for name, edge in SPLITS if bucket < edge)


def lesion_vectors(root, shas, cache=None):
    """Lesion prints of library originals. The pooled prints, before the learned map, can be kept in a file, so a
    later run or another model reads them back instead of describing every image again."""
    import sqlite3

    db = sqlite3.connect(cache) if cache else None
    pooled = {}
    if db:
        db.execute("CREATE TABLE IF NOT EXISTS prints (method TEXT, sha TEXT, vector BLOB, PRIMARY KEY (method, sha))")
        for sha, blob in db.execute("SELECT sha, vector FROM prints WHERE method=?", (lesion_prints.INPUT_METHOD,)):
            if sha in shas:
                pooled[sha] = array("f", blob)
    missing = sorted(set(shas) - set(pooled))
    for sha, vector in zip(missing, lesion_prints.pooled([refs._original(root, sha) for sha in missing])):
        if isinstance(vector, Exception):
            raise ValueError(f"{sha[:12]}: {vector}")
        pooled[sha] = array("f", vector)
        if db:
            db.execute("INSERT OR REPLACE INTO prints VALUES (?,?,?)", (lesion_prints.INPUT_METHOD, sha, pooled[sha].tobytes()))
    if db:
        db.commit()
        db.close()
    metric = lesion_prints.Metric()
    return {sha: tuple(metric.project(vector)) for sha, vector in pooled.items()}


def rank(patients, vectors):
    excluded = Counter()
    gallery_sizes = []
    ranks = []
    for series in patients.values():
        uses = Counter(sha for _, before, _, after in series for sha in (before, after))
        distinct = [pair for pair in series if uses[pair[1]] == uses[pair[3]] == 1]
        excluded["shared_endpoint_bytes"] += len(series) - len(distinct)
        for _, own, day, later in distinct:
            candidates = [sha for earlier_day, sha, _, _ in distinct if earlier_day < day]
            if len(candidates) < 2:
                excluded["no_earlier_competing_lesion"] += 1
                continue
            ordered = sorted(candidates, key=lambda sha: (refs.visual.distance(vectors[later], vectors[sha]), sha))
            ranks.append(ordered.index(own) + 1)
            gallery_sizes.append(len(ordered))
    return {"queries": len(ranks), "nearest_correct": ranks.count(1), "top_three_correct": sum(r <= 3 for r in ranks),
            "exclusions": dict(excluded), "median_candidate_count": median(gallery_sizes) if ranks else None,
            "candidate_count_range": [min(gallery_sizes), max(gallery_sizes)] if ranks else [],
            "chance_nearest_fraction": sum(1 / n for n in gallery_sizes) / len(ranks) if ranks else None}


def benchmark(library, metadata, series_limit, prints="library", cache=None):
    rows = csv.DictReader(io.StringIO(metadata.decode("utf-8-sig"), newline=""))
    selected, selection = public._complete_series(rows, series_limit, False)
    wanted = {r["isic_id"]: r for series in selected.values() for r in series}
    patients = defaultdict(list)
    vectors, present = {}, {}
    collection = public._SOURCES["sequential-dermoscopy"]
    with refs._database(refs.library_path(library)) as db:
        for item, sha, data, seal in db.execute("SELECT item_id,sha,provenance,seal FROM items WHERE collection=?",
                                               (collection["title"],)):
            if item not in wanted:
                continue
            source = wanted[item]
            row = refs._publisher_row(sha, data, seal)
            if (row["collection"] != collection["title"] or row["item_id"] != item or row["modality"] != "dermoscopy"
                    or row.get("case_id") != source["patient_id"] or row.get("acquisition_day") != int(source["acquisition_day"])
                    or row.get("lesion_id") != source["lesion_id"] or row["license"] != public._LICENSES[source["copyright_license"]]):
                raise ValueError("Indexed provenance differs from the sequential release.")
            present[item] = sha
        for series in selected.values():
            if not all(r["isic_id"] in present for r in series):
                continue
            first, last = series[0], series[-1]
            before, after = (present[r["isic_id"]] for r in (first, last))
            patients[first["patient_id"]].append((int(first["acquisition_day"]), before, int(last["acquisition_day"]), after))
            for sha in (before, after):
                if prints == "library" and sha not in vectors:
                    vector = db.execute("SELECT vector,seal FROM assets WHERE sha=?", (sha,)).fetchone()
                    vectors[sha] = tuple(refs._vector(sha, *vector))
    if prints == "lesion":
        shas = {sha for series in patients.values() for _, before, _, after in series for sha in (before, after)}
        vectors = lesion_vectors(refs.library_path(library), shas, cache)
    by_split = {name: rank({p: s for p, s in patients.items() if split_of(p) == name}, vectors) for name, _ in SPLITS}
    return {"source": collection["source_url"], "metadata_sha256": hashlib.sha256(metadata).hexdigest(),
            "method": refs.METHOD if prints == "library" else lesion_prints.METHOD,
            "by_patient_split": by_split,
            "split": "sha256('lesion-split-v1:' + patient) mod 100: 0-59 train, 60-79 check, 80-99 test. "
                     "The lesion model learned from train and was chosen on check.", "selection": selection, "indexed_selected_images": len(present),
            "complete_indexed_series": sum(map(len, patients.values())), "publisher_patients": len(patients),
            "within_patient": rank(patients, vectors),
            "comparison": "Latest visit against the earliest visit of each lesion strictly before that day in the same patient. "
                          "Only complete series enter the gallery. Tied visit days use publisher image ID."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path, help="official sequential-dermoscopy.csv")
    parser.add_argument("--library", type=Path, help="indexed public library")
    parser.add_argument("--series-limit", type=int, default=public.MAX_ASSETS, help="match the intake selection")
    parser.add_argument("--prints", choices=("library", "lesion"), default="library",
                        help="the library's stored prints, or lesion prints made from its originals")
    parser.add_argument("--cache", type=Path, help="file that keeps lesion prints between runs")
    args = parser.parse_args()
    if args.series_limit < 1:
        parser.error("series limit must be positive")
    data = refs.public_path(args.metadata).read_bytes()
    print(json.dumps(benchmark(args.library, data, args.series_limit, args.prints, args.cache), indent=2))
