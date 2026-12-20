"""A made-up re-analysis for the demo, run as its preregistration says: the number and share of violent
deaths, the median interval between the death and the birth, the correlation of a violent death with the
age at which the child first spoke of it, and Welch's t comparing the share of statements verified when
they were recorded before the identification and after.

    python3 analysis.py data/coded.csv results.json
"""
import csv
import json
import sys
from statistics import mean, median, variance


def pearson(x, y):
    mx, my = mean(x), mean(y)
    cov = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sx = sum((a - mx) ** 2 for a in x) ** 0.5
    sy = sum((b - my) ** 2 for b in y) ** 0.5
    return cov / (sx * sy)


def welch_t(a, b):
    return (mean(a) - mean(b)) / (variance(a) / len(a) + variance(b) / len(b)) ** 0.5


def analyse(rows):
    violent = [int(r["violent_death"]) for r in rows]
    age = [float(r["age_first_spoke_months"]) for r in rows]
    share = {flag: [int(r["verified"]) / int(r["statements"]) for r in rows if str(r["recorded_before_identification"]) == flag]
             for flag in ("1", "0")}
    return {
        "n": len(rows),
        "violent_count": sum(violent),
        "violent_share": round(sum(violent) / len(rows), 4),
        "median_interval": median(float(r["interval_months"]) for r in rows),
        "r_violent_age": round(pearson(violent, age), 4),
        "verified_share_before": round(mean(share["1"]), 4),
        "verified_share_after": round(mean(share["0"]), 4),
        "welch_t": round(welch_t(share["1"], share["0"]), 4),
    }


def main(data_path, out_path):
    with open(data_path, encoding="utf-8") as f:
        results = analyse(list(csv.DictReader(f)))
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
