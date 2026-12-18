#!/usr/bin/env python3
"""Check untouched matching methods on the two most widely separated visits of each ISIC #383 lesion."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collator import follicles, image_references as refs, lesion_prints
from collator.follicle_geometry import align_views


def endpoints(manifest):
    groups = defaultdict(list)
    for _, path, row in refs._manifest_rows(refs.public_path(manifest)):
        if row["collection"] != "ISIC collection 383":
            raise ValueError("Use the publisher-linked ISIC collection 383 manifest.")
        if row.get("lesion_id") and "acquisition_day" in row:
            groups[row["modality"], row["lesion_id"]].append((row["acquisition_day"], row["item_id"], path))
    result = defaultdict(list)
    for (modality, _), visits in sorted(groups.items()):
        first, last = min(visits), max(visits)
        if first[0] < last[0]:
            result[modality].append((first[2], last[2]))
    return result


def benchmark(manifest, prints="library"):
    output = {}
    for modality, pairs in endpoints(manifest).items():
        paths = list(dict.fromkeys(path for pair in pairs for path in pair))
        vectors = {}
        scans = {}
        hashes = {}
        for start in range(0, len(paths), refs.BATCH):
            batch = paths[start:start + refs.BATCH]
            inputs = [(refs._hash(path), path, refs.FULL) for path in batch]
            described = (refs._describe(inputs, "Published reference") if prints == "library"
                         else lesion_prints.describe(batch))
            for (sha, path, _), vector in zip(inputs, described):
                if isinstance(vector, Exception):
                    raise ValueError(f"{path.name}: {vector}")
                hashes[path] = sha
                scans[path] = follicles.detect(path)
                vectors[path] = tuple(vector)
        positives, controls = Counter(), Counter()
        first_ranks = Counter()
        identical = 0
        for earlier, later in pairs:
            candidates = []
            for other, _ in pairs:
                if hashes[other] == hashes[later]:
                    identical += 1
                    continue
                fit = align_views(scans[other], scans[later])
                counts = positives if other == earlier else controls
                counts[fit["status"]] += 1
                distance = refs.visual.distance(vectors[other], vectors[later])
                candidates.append((distance, hashes[other], other))
            rank = next((i for i, (_, _, path) in enumerate(sorted(candidates), 1) if path == earlier), None)
            if rank is not None:
                first_ranks[rank] += 1
        output[modality] = {"lesions": len(pairs), "images": len(paths), "same_lesion": dict(positives),
                            "different_lesion": dict(controls), "identical_byte_pairs_excluded": identical,
                            "ranked_queries": sum(first_ranks.values()), "nearest_same_lesion": first_ranks[1],
                            "top_three_same_lesion": sum(n for rank, n in first_ranks.items() if rank <= 3)}
    if not output:
        raise ValueError("The manifest contains no linked lesions captured on distinct days within one modality.")
    return {"collection": "https://api.isic-archive.com/collections/383/", "by_modality": output,
            "manifest_sha256": hashlib.sha256(Path(manifest).read_bytes()).hexdigest(), "feature_method": refs.METHOD if prints == "library" else lesion_prints.METHOD,
            "detector_sha256": hashlib.sha256(follicles.DETECTOR.read_bytes()).hexdigest(),
            "geometry_sha256": hashlib.sha256((ROOT / "collator/follicle_geometry.py").read_bytes()).hexdigest(),
            "selection": "Earliest and latest publisher day per lesion and modality; ties use the publisher image ID.",
            "controls": "Earlier images of other publisher-identified lesions. An overview can show more than one lesion."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--prints", choices=("library", "lesion"), default="library",
                        help="the library's print method, or lesion prints")
    args = parser.parse_args()
    print(json.dumps(benchmark(args.manifest.expanduser().resolve(), args.prints), indent=2))
