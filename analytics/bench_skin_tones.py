#!/usr/bin/env python3
"""Check matching and both detectors on SCIN phone photographs, by Monk Skin Tone group.

    python3 analytics/bench_skin_tones.py FOLDER [--per 40] [--draws 3] [--seed 17]

FOLDER lies outside Collator and its workspaces. The SCIN case and label tables are fetched into it once, and
then the photographs the draws need. Reuse is subject to the SCIN Data Use License.

Each case with a close-up and a wider photograph (at a distance, else at an angle) is grouped by the Monk Skin
Tone its US annotators gave it. Every group is measured the same way: `--draws` samples of `--per` cases, in
which each close-up must find its own case's wider photograph among the wider photographs of all the cases in
the sample. Equal samples give every group the same odds by chance. A group hardly larger than a sample gives
nearly the same cases in every draw, so its draws understate how much its result could vary. The close-ups
of every sampled case then go through the spot finder and the follicle detector.

SCIN marks no lesion positions, so this compares whole photographs, not one spot within another.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import random
import statistics
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collator import follicles, image_references as refs  # noqa: E402
from collator.public_images import SCIN_BUCKET, _SCIN_CASE, _SCIN_PATH  # noqa: E402
from extractors import visual  # noqa: E402

TABLES = ("scin_cases.csv", "scin_labels.csv")
GROUPS = {"1-3": (1, 2, 3), "4-5": (4, 5), "6-7": (6, 7), "8-10": (8, 9, 10)}
TONE = "monk_skin_tone_label_us"


def fetch(url, path):
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as response:
        body = response.read()
    part = path.with_name(path.name + ".part")
    part.write_bytes(body)
    part.replace(path)
    return path


def eligible(folder):
    with open(folder / "scin_labels.csv", newline="", encoding="utf-8") as f:
        tones = {row["case_id"]: row.get(TONE, "") for row in csv.DictReader(f)}
    groups = {name: [] for name in GROUPS}
    present = {name: {} for name in GROUPS}
    with open(folder / "scin_cases.csv", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            case, tone = row["case_id"], tones.get(row["case_id"], "")
            if not _SCIN_CASE.fullmatch(case) or not tone.isdigit():
                continue
            shots = {row[f"image_{i}_shot_type"]: row[f"image_{i}_path"] for i in (1, 2, 3)
                     if _SCIN_PATH.fullmatch(row[f"image_{i}_path"] or "")}
            wider = shots.get("AT_DISTANCE") or shots.get("AT_AN_ANGLE")
            if "CLOSE_UP" not in shots or not wider:
                continue
            for name, members in GROUPS.items():
                if int(tone) in members:
                    groups[name].append((case, shots["CLOSE_UP"], wider))
                    present[name][tone] = present[name].get(tone, 0) + 1
    return groups, present


def benchmark(folder, per=40, draws=3, seed=17):
    for name in TABLES:
        fetch(SCIN_BUCKET + "dataset/" + name, folder / name)
    groups, present = eligible(folder)
    rng = random.Random(seed)
    samples = {name: [rng.sample(rows, min(per, len(rows))) for _ in range(draws)] for name, rows in groups.items()}
    remote = sorted({p for drawn in samples.values() for sample in drawn for _, close, wide in sample for p in (close, wide)})
    local = {r: fetch(SCIN_BUCKET + r, folder / "images" / Path(r).name) for r in remote}
    keys = {path: refs._hash(path) for path in local.values()}
    paths = list(local.values())
    vectors = {
        "library": dict(zip(paths, refs._describe([(keys[p], p, refs.FULL) for p in paths], "SCIN photograph"))),
        "context": dict(zip(paths, visual.describe([(p, keys[p], list(refs.FULL), 0, p.parent) for p in paths],
                                                   visual.profile("context"), keep=False))),
    }
    unread = sorted(p.name for v in vectors.values() for p, x in v.items() if isinstance(x, Exception))
    out = {}
    for name in GROUPS:
        result = {"eligible_cases": len(groups[name]), "cases_by_tone": dict(sorted(present[name].items(), key=lambda kv: int(kv[0]))),
                  "cases_per_draw": len(samples[name][0]) if samples[name] else 0}
        for method, vec in vectors.items():
            firsts, threes = [], []
            for sample in samples[name]:
                rows = [(case, local[c], local[w]) for case, c, w in sample
                        if not isinstance(vec[local[c]], Exception) and not isinstance(vec[local[w]], Exception)]
                first = three = 0
                for case, close, _ in rows:
                    order = [row[0] for row in sorted(rows, key=lambda row: visual.distance(vec[close], vec[row[2]]))]
                    rank = order.index(case) + 1
                    first += rank == 1
                    three += rank <= 3
                firsts.append(round(100 * first / len(rows), 1))
                threes.append(round(100 * three / len(rows), 1))
            result[method] = {"first_percent_by_draw": firsts, "top_three_percent_by_draw": threes,
                              "first_percent_mean": round(statistics.mean(firsts), 1),
                              "top_three_percent_mean": round(statistics.mean(threes), 1)}
        closes = sorted({local[c] for sample in samples[name] for _, c, _ in sample})
        places, faint, opened = [], 0, 0
        for path in closes:
            places.append(len(visual.spots(path, keys[path], folder / "found", 300)))
            doc = follicles.detect(path)
            faint += "insufficient_local_contrast" in doc.get("quality", {}).get("reasons", [])
            opened += bool(doc.get("openings"))
        result["close_ups"] = {"photographs": len(closes), "places_proposed_median": statistics.median(places) if places else None,
                               "places_limit": 300, "too_little_contrast_for_follicles": faint, "any_opening": opened}
        out[name] = result
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
    return {"groups": out, "chance_first_percent": round(100 / per, 1), "per": per, "draws": draws, "seed": seed,
            "tone_label": TONE, "unread": unread,
            "tables_sha256": {name: digest(folder / name) for name in TABLES},
            "library_method": refs.METHOD, "context_method": visual.method(visual.profile("context")),
            "spot_finder_sha256": digest(visual.SOURCE), "follicle_detector_sha256": digest(follicles.DETECTOR),
            "source": "https://github.com/google-research-datasets/scin",
            "selection": "Cases with a close-up and a wider photograph; the wider is at a distance when there is one."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, help="where SCIN's tables and photographs are kept, outside Collator")
    parser.add_argument("--per", type=int, default=40, help="cases in each draw")
    parser.add_argument("--draws", type=int, default=3)
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()
    folder = args.folder.expanduser().resolve()
    if folder == ROOT or ROOT in folder.parents:
        sys.exit("Choose a folder outside Collator.")
    print(json.dumps(benchmark(folder, args.per, args.draws, args.seed), indent=2))
