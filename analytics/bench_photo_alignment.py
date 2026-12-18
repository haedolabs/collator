#!/usr/bin/env python3
"""Offline, aggregate benchmark for a rights-cleared publisher CSV and local images.

CSV columns: isic_id, patient_id, acquisition_day, anatom_site_general, image_type.
Photographs are named <isic_id>.jpg. Groups are split by a stable seeded ordering.
No images, individual IDs, or landmark descriptors are printed or saved by this script.
"""

import argparse
import csv
import hashlib
import itertools
import json
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collator.follicle_geometry import TEXTURE_FAMILY, _descriptor_pairs, align_views
from extractors import mac

DETECTOR = ROOT / "mac" / "collator_follicles.swift"


def describe(helper, mode, path):
    run = subprocess.run([str(helper), mode, str(path)], check=True, capture_output=True, timeout=90)
    scan = json.loads(run.stdout)
    if scan.get("error"):
        raise ValueError("One of the corpus photographs could not be read.")
    return scan


def benchmark(args):
    root = args.dataset.expanduser()
    with (root / "publisher.csv").open(newline="", encoding="utf-8-sig") as file:
        records = sorted(csv.DictReader(file), key=lambda row: row["isic_id"])
    if any(not row["patient_id"] or not row["isic_id"].replace("_", "").isalnum() for row in records):
        raise ValueError("A valid image ID and patient group are required on every row.")
    groups = sorted({row["patient_id"] for row in records},
                    key=lambda group: hashlib.sha256(f"{args.seed}:{group}".encode()).digest())
    if len(groups) < 4:
        raise ValueError("At least four publisher groups are needed for disjoint partitions.")
    boundary = (len(groups) + 1) // 2
    picked = set(groups[:boundary] if args.split == "development" else groups[boundary:])
    records = [row for row in records if row["patient_id"] in picked]
    helper = mac.ensure(DETECTOR)
    mode = "landmarks" if args.texture_only else "follicles"
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        scans = list(pool.map(lambda row: describe(helper, mode, root / (row["isic_id"] + ".jpg")), records))
    scan_seconds = time.monotonic() - start
    results = {"repeat_subject": Counter(), "unrelated_subject": Counter()}
    reasons = {"repeat_subject": Counter(), "unrelated_subject": Counter()}
    positive_matches = Counter()
    aligned_support = {"repeat_subject": [], "unrelated_subject": []}
    for (left, first), (right, second) in itertools.combinations(zip(records, scans), 2):
        if any(left[key] != right[key] for key in ("anatom_site_general", "image_type")):
            continue
        repeat = left["patient_id"] == right["patient_id"]
        if repeat and (not left["acquisition_day"] or left["acquisition_day"] == right["acquisition_day"]):
            continue
        key = "repeat_subject" if repeat else "unrelated_subject"
        result = align_views(first, second)
        results[key][result["status"]] += 1
        if result["status"] == "aligned":
            fit = result["alignment"]
            aligned_support[key].append({"controls": len(fit["landmark_pairs"]),
                                         "hull_fraction": round(min(fit["before_hull_fraction"],
                                                                    fit["after_hull_fraction"]), 4)})
        else:
            reasons[key][result["reason"]] += 1
        if repeat and args.split == "development":
            marks = [[row for row in view["landmarks"] if row.get("family") == TEXTURE_FAMILY]
                     for view in (first, second)]
            positive_matches[len(_descriptor_pairs(*marks, ratio=.82, limit=.53))] += 1
    return {"split": args.split, "seed": args.seed, "images": len(records), "publisher_groups": len(picked),
            "mode": mode, "results": results, "reasons": reasons,
            "repeat_subject_descriptor_pair_counts": positive_matches,
            "aligned_support_sorted_by_size": {key: sorted(values, key=lambda value: (
                value["controls"], value["hull_fraction"])) for key, values in aligned_support.items()},
            "landmark_counts": {"min": min(len(scan["landmarks"]) for scan in scans),
                                "max": max(len(scan["landmarks"]) for scan in scans)},
            "detector_sha256": hashlib.sha256(DETECTOR.read_bytes()).hexdigest(),
            "geometry_sha256": hashlib.sha256((ROOT / "collator" / "follicle_geometry.py").read_bytes()).hexdigest(),
            "scan_seconds": scan_seconds, "total_seconds": time.monotonic() - start}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--split", required=True, choices=("development", "frozen"))
    parser.add_argument("--seed", type=int, default=20261211)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--texture-only", action="store_true", help="quick development pass without opening detection")
    parser.add_argument("--out", type=Path, help="write aggregate JSON outside the repository; refuse to overwrite")
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.out and args.out.expanduser().resolve().is_relative_to(ROOT):
        parser.error("save corpus results outside the repository")
    result = json.dumps(benchmark(args), indent=2, sort_keys=True)
    if args.out:
        with args.out.expanduser().open("x", encoding="utf-8") as file:
            file.write(result + "\n")
    print(result)


if __name__ == "__main__":
    main()
