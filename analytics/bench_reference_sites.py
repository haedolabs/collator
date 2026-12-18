#!/usr/bin/env python3
"""Check nearest-reference body regions on the publisher's iToBoS train and test split."""
import argparse
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collator import image_references as refs


REGIONS = {"Torso": "torso", **{f"{side} {limb} - {part}": f"{part.lower()} {limb.lower()}"
                                for side in ("Left", "Right") for limb in ("Arm", "Leg")
                                for part in ("Upper", "Lower")}}


def site(row):
    if row.get("inpainted") is False:
        sites = {REGIONS[s] for s in row["body_sites"] if s in REGIONS}
        if len(sites) == 1:
            return sites.pop()
    return None


def summary(counts, training, selection):
    regions = sorted(set(REGIONS.values()))
    return {"collection": "iToBoS 2024", "source": "https://doi.org/10.34970/561126", "method": refs.METHOD,
            "selection": selection, "reference_images": training, "test_images": sum(counts.values()),
            "correct_nearest_region": sum(counts[region, region] for region in regions),
            "by_source_and_retrieved_region": {r: {s: counts[r, s] for s in regions} for r in regions}}


def benchmark(manifest, train_per_region, test_per_region):
    manifest = refs.public_path(manifest)
    grouped = defaultdict(list)
    for _, path, row in refs._manifest_rows(manifest):
        if row["collection"] != "iToBoS 2024":
            continue
        region = site(row)
        if region:
            order = hashlib.sha256(("body-region-v1:" + row["item_id"]).encode()).hexdigest()
            grouped[row.get("source_split"), region].append((order, path))
    seen = set()
    samples = []
    for split, limit in (("train", train_per_region), ("test", test_per_region)):
        for region in sorted(set(REGIONS.values())):
            count = 0
            for _, path in sorted(grouped[split, region]):
                sha = refs._hash(path)
                if sha in seen:
                    continue
                seen.add(sha)
                samples.append((split, region, sha, path))
                count += 1
                if count == limit:
                    break
            if count != limit:
                raise ValueError(f"Too few distinct {split} images for {region}.")

    train, test = [], []
    for start in range(0, len(samples), refs.BATCH):
        batch = samples[start:start + refs.BATCH]
        vectors = refs._describe([(sha, path, refs.FULL) for _, _, sha, path in batch], "Public reference")
        for (split, region, _, _), vector in zip(batch, vectors):
            (train if split == "train" else test).append((region, tuple(vector)))
    counts = Counter()
    for actual, query in test:
        nearest = min(train, key=lambda candidate: math.dist(candidate[1], query))
        counts[actual, nearest[0]] += 1
    return summary(counts, len(train), "Distinct, non-inpainted rasters; balanced coarse regions, sides pooled. Publisher train/test split.")


def all_indexed(library):
    """Use all eligible features in the complete release. The matrix operations require NumPy."""
    import numpy as np

    with refs._database(refs.library_path(library)) as db:
        labels = defaultdict(set)
        rows = 0
        for sha, data, seal in db.execute("SELECT sha,provenance,seal FROM items WHERE collection='iToBoS 2024'"):
            row = refs._publisher_row(sha, data, seal)
            labels[sha].add((row.get("source_split"), site(row)))
            rows += 1
        if rows != 16_954:
            raise ValueError("The complete 16,954-row iToBoS 2024 release is required.")
        partitions = defaultdict(list)
        for sha, values in sorted(labels.items()):
            if len(values) == 1:
                split, region = next(iter(values))
                if region and split in ("train", "test"):
                    partitions[split].append((sha, region))

        def matrix(samples):
            vectors = np.empty((len(samples), refs.DIMS), dtype=np.float64)
            for i, (sha, _) in enumerate(samples):
                feature = db.execute("SELECT vector,seal FROM assets WHERE sha=?", (sha,)).fetchone()
                vectors[i] = refs._vector(sha, *feature)
            return vectors

        train, test = partitions["train"], partitions["test"]
        reference = matrix(train)
        norms = np.einsum("ij,ij->i", reference, reference)
        counts = Counter()
        for start in range(0, len(test), 64):
            samples = test[start:start + 64]
            queries = matrix(samples)
            # The query's squared norm is constant across its reference candidates.
            scores = norms - 2 * (queries @ reference.T)
            for (_, actual), nearest in zip(samples, np.argmin(scores, axis=1)):
                counts[actual, train[nearest][1]] += 1
    most_common = Counter(region for _, region in train).most_common(1)[0][0]
    out = summary(counts, len(train), "All distinct non-inpainted rasters with one coarse region and one split; sides pooled.")
    out["most_frequent_training_region"] = most_common
    out["correct_if_always_most_frequent"] = sum(region == most_common for _, region in test)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("manifest", type=Path, nargs="?", help="balanced sample from this release manifest")
    inputs.add_argument("--all-indexed", metavar="LIBRARY", type=Path, help="use the complete indexed release (needs NumPy)")
    parser.add_argument("--train-per-region", type=int, default=32)
    parser.add_argument("--test-per-region", type=int, default=24)
    args = parser.parse_args()
    if min(args.train_per_region, args.test_per_region) < 1:
        parser.error("sample sizes must be positive")
    result = all_indexed(args.all_indexed) if args.all_indexed else benchmark(args.manifest, args.train_per_region, args.test_per_region)
    print(json.dumps(result, indent=2))
