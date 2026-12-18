#!/usr/bin/env python3
"""Research baseline for ScalpHairLabels v1. Requires NumPy and Pillow; no downloads.

Train uses only point-labeled release training tiles and selects operating settings
on disjoint training parents. Evaluate requires a frozen run and records a single
final test. Predict takes a 512x512 RGB tile and returns scored tile-pixel (x, y) points.
Model and dataset artifacts belong outside the repository.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import platform
import time
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, __version__ as pillow_version

SIZE = 512
STRIDE = 2
METHOD = "multiscale-pixel-mlp/1"
ANNOTATIONS = "ScalpHairLabels-v1_annotations.zip"
ATTRIBUTION = {
    "title": "ScalpHairLabels v1: hand annotations of hair shafts and follicular openings on public-domain scalp dermoscopy",
    "creators": "Qalab Hassnain Agha (NUST College of Electrical and Mechanical Engineering) and independent annotator A2",
    "source": "https://doi.org/10.5281/zenodo.23433121",
    "images": "ISIC Archive, CC0 1.0: https://creativecommons.org/publicdomain/zero/1.0/",
    "annotations": "CC BY 4.0: https://creativecommons.org/licenses/by/4.0/",
    "changes": "Point annotations sampled and converted to a training objective; no images or annotations redistributed.",
}
LIMITS = [
    "Point labels are single-annotator marks on a subset, with incomplete coverage possible; unmarked tiles are not negatives.",
    "Unmatched predictions are false-positive proxies relative to the published marks, not adjudicated false positives.",
    "Splits are disjoint by ISIC source image. Patient independence is unknown.",
    "Scalp dermoscopy at the released tile scale only. No diameter, diagnosis, clinical generalization, or production threshold.",
]


@dataclass(frozen=True)
class Tile:
    name: str
    parent: str
    split: str
    marks: int


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def tile_fingerprint(root, tiles):
    digest = hashlib.sha256()
    for tile in tiles:
        path = root / "tiles" / (tile.name + ".png")
        digest.update(f"{path.name} {fingerprint(path)}\n".encode("utf-8"))
    return digest.hexdigest()


def read_index(archive):
    with archive.open("index.csv") as file:
        rows = [Tile(row["tile_id"], row["isic_id"], row["split"], int(row["n_follicle_points"]))
                for row in csv.DictReader(io.TextIOWrapper(file, encoding="utf-8"))]
    parents = defaultdict(set)
    for row in rows:
        if Path(row.name).name != row.name or row.split not in ("train", "val") or row.marks < 0:
            raise ValueError("Invalid ScalpHairLabels tile metadata.")
        parents[row.parent].add(row.split)
    if len({row.name for row in rows}) != len(rows) or any(len(splits) != 1 for splits in parents.values()):
        raise ValueError("Duplicate tiles or parent leakage in the release index.")
    if len(rows) != 504 or len(parents) != 108 or sum(row.marks for row in rows) != 1101:
        raise ValueError("The index does not match ScalpHairLabels v1.")
    return sorted(rows, key=lambda row: row.name)


def split_training(rows, seed):
    counts = Counter()
    for row in rows:
        if row.split == "train" and row.marks:
            counts[row.parent] += row.marks
    parents = sorted(counts, key=lambda parent: (counts[parent], parent))
    rng = np.random.default_rng(seed)
    internal = {str(rng.choice(parents[start:start + 5])) for start in range(0, len(parents), 5)}
    return sorted(set(parents) - internal), sorted(internal)


def read_points(archive, tile):
    points = np.asarray(json.loads(archive.read(f"follicle_points/{tile.name}.json"))["points"], dtype=np.float32)
    if points.shape != (tile.marks, 2) or not np.all((0 <= points) & (points < SIZE)):
        raise ValueError(f"Invalid opening labels for {tile.name}.")
    return points


def read_image(path):
    with Image.open(path) as source:
        if source.size != (SIZE, SIZE):
            raise ValueError(f"Expected a {SIZE}x{SIZE} tile.")
        return np.asarray(source.convert("RGB"), dtype=np.float32) / 255.0


def box_mean(image, radius):
    padded = np.pad(image, radius, mode="edge")
    integral = np.pad(padded, ((1, 0), (1, 0))).cumsum(0, dtype=np.float64).cumsum(1)
    side = radius * 2 + 1
    total = integral[side:, side:] - integral[:-side, side:] - integral[side:, :-side] + integral[:-side, :-side]
    return (total / (side * side)).astype(np.float32)


def features(image, xs, ys):
    """Local contrast, texture and directional shaft departures, sampled in raw pixels."""
    gray = image @ np.float32([.299, .587, .114])
    small, medium, broad = (box_mean(gray, size) for size in (1, 3, 13))
    variance = np.maximum(box_mean(gray ** 2, 3) - medium ** 2, 0)
    centers = gray[ys, xs]
    vectors = [centers, small[ys, xs], medium[ys, xs], broad[ys, xs], np.sqrt(variance[ys, xs]),
               centers - medium[ys, xs], small[ys, xs] - broad[ys, xs],
               image[ys, xs, 0] - image[ys, xs, 1], image[ys, xs, 1] - image[ys, xs, 2]]
    rings = []
    for distance, field in ((3, gray), (6, small), (11, small), (19, medium), (28, medium)):
        offsets = [(round(distance * math.cos(index * math.pi / 4)),
                    round(distance * math.sin(index * math.pi / 4))) for index in range(8)]
        ring = np.stack([field[np.clip(ys + dy, 0, SIZE - 1), np.clip(xs + dx, 0, SIZE - 1)]
                         for dx, dy in offsets])
        rings.append(ring - broad[ys, xs])
        ordered = np.partition(ring, (1, 6), axis=0)
        opposite = np.abs(ring[:4] - ring[4:])
        vectors.extend([ring.min(0) - centers, ordered[1] - centers, ring.mean(0) - centers,
                        ordered[6] - centers, ring.max(0) - centers, ring.std(0),
                        opposite.max(0), opposite.mean(0),
                        np.maximum(ring[:4], ring[4:]).min(0) - centers])
    for inside, outside in zip(rings, rings[1:]):
        vectors.extend([np.maximum(inside, outside).min(0), np.minimum(inside, outside).max(0)])
    return np.column_stack(vectors).astype(np.float32, copy=False)


def training_examples(archive, tiles, root, rng):
    observations, labels = [], []
    offsets = np.asarray([(x, y) for y in (-2, 0, 2) for x in (-2, 0, 2)])
    for tile in tiles:
        image = read_image(root / "tiles" / (tile.name + ".png"))
        points = read_points(archive, tile)
        positive = np.unique(np.clip((np.rint(points).astype(int)[:, None, :] + offsets).reshape(-1, 2),
                                     0, SIZE - 1), axis=0)
        pool = rng.integers(0, SIZE, size=(512, 2))
        around = np.rint(points).astype(int).repeat(18, axis=0)
        around += rng.integers(-32, 33, size=around.shape)
        pool = np.unique(np.clip(np.concatenate((pool, around)), 0, SIZE - 1), axis=0)
        distance_sq = ((pool[:, None] - points) ** 2).sum(axis=2).min(axis=1)
        pool = rng.permutation(pool[distance_sq > 10 ** 2])
        background = features(image, pool[:, 0], pool[:, 1])
        texture = np.argsort(-background[96:, 4], kind="stable")[:72] + 96
        negatives = np.concatenate((background[:96], background[texture]))
        observations.extend((features(image, positive[:, 0], positive[:, 1]), negatives))
        labels.extend((np.ones(len(positive), dtype=np.float32), np.zeros(len(negatives), dtype=np.float32)))
    return np.concatenate(observations), np.concatenate(labels)


def sigmoid(z):
    return 1. / (1. + np.exp(-np.clip(z, -25, 25)))


def fit(x, y, rng, epochs):
    mean, std = x.mean(0), np.maximum(x.std(0), .003)
    x = np.clip((x - mean) / std, -8, 8)
    width = 48
    first = rng.normal(0, math.sqrt(2 / x.shape[1]), (x.shape[1], width)).astype(np.float32)
    second = rng.normal(0, math.sqrt(1 / width), width).astype(np.float32)
    params = [first, np.zeros(width, np.float32), second, np.zeros(1, np.float32)]
    m = [np.zeros_like(p) for p in params]
    v = [np.zeros_like(p) for p in params]
    weights = np.where(y > 0, len(y) / (2 * y.sum()), len(y) / (2 * (len(y) - y.sum()))).astype(np.float32)
    step = 0
    history = []
    for epoch in range(epochs):
        loss = 0.
        for batch in np.array_split(rng.permutation(len(y)), math.ceil(len(y) / 256)):
            sample, target, weight = x[batch], y[batch], weights[batch]
            pre = sample @ params[0] + params[1]
            hidden = np.maximum(pre, 0)
            prob = sigmoid(hidden @ params[2] + params[3])
            loss -= float((weight * (target * np.log(np.maximum(prob, 1e-7))
                           + (1 - target) * np.log(np.maximum(1 - prob, 1e-7)))).sum())
            residual = (prob - target) * weight / len(batch)
            back = residual[:, None] * params[2] * (pre > 0)
            gradients = (sample.T @ back + .0003 * params[0], back.sum(0),
                         hidden.T @ residual + .0003 * params[2], np.array([residual.sum()]))
            step += 1
            for param, grad, mom, var in zip(params, gradients, m, v):
                mom *= .9
                mom += .1 * grad
                var *= .999
                var += .001 * grad ** 2
                param -= (.002 / math.sqrt(1 + epoch / 5)) * (mom / (1 - .9 ** step)) / (np.sqrt(var / (1 - .999 ** step)) + 1e-7)
        history.append(loss / len(y))
    return dict(zip(("w1", "b1", "w2", "b2", "mean", "std"), [*params, mean, std])), history


def proposals(image, weights):
    axis = np.arange(0, SIZE, STRIDE)
    xs, ys = np.meshgrid(axis, axis)
    x = features(image, xs.ravel(), ys.ravel())
    normalized = np.clip((x - weights["mean"]) / weights["std"], -8, 8)
    hidden = np.maximum(normalized @ weights["w1"] + weights["b1"], 0)
    scores = sigmoid(hidden @ weights["w2"] + weights["b2"]).reshape(xs.shape)
    padded = np.pad(scores, 1, constant_values=-1)
    peaks = np.ones_like(scores, dtype=bool)
    for dy, dx in ((0, 0), (0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1), (2, 2)):
        neighbor = padded[dy:dy + len(axis), dx:dx + len(axis)]
        peaks &= scores > neighbor if (dy, dx) < (1, 1) else scores >= neighbor
    values = scores[peaks]
    order = np.argsort(-values, kind="stable")
    return np.column_stack((xs[peaks][order], ys[peaks][order], values[order]))


def suppress(candidates, radius, limit):
    kept = []
    for x, y, score in candidates:
        if all((x - other_x) ** 2 + (y - other_y) ** 2 > radius ** 2 for other_x, other_y, _ in kept):
            kept.append((x, y, score))
            if len(kept) == limit:
                break
    return np.asarray(kept).reshape(-1, 3)


def select(candidates, settings):
    return candidates[candidates[:, 2] >= settings["threshold"]][:settings["max_predictions_per_tile"]]


def matches(predictions, points, radius):
    """Maximum-cardinality one-to-one matching; a nearest-first greedy count can undercount."""
    distances = ((predictions[:, None, :2] - points[None, :, :]) ** 2).sum(axis=2)
    neighbors = [np.flatnonzero(row <= radius ** 2) for row in distances]
    assigned = {}

    def add(index, seen):
        for mark in neighbors[index]:
            if mark not in seen:
                seen.add(mark)
                if mark not in assigned or add(assigned[mark], seen):
                    assigned[mark] = index
                    return True
        return False

    return sum(add(index, set()) for index in range(len(predictions)))


def score(records, settings):
    totals = Counter()
    parents = set()
    for tile, points, proposed in records:
        prediction = select(proposed, settings)
        parents.add(tile.parent)
        totals.update(tiles=1, marks=len(points), predictions=len(prediction),
                      matched_5=matches(prediction, points, 5), matched_10=matches(prediction, points, 10))
    return summarize(totals, len(parents))


def summarize(totals, parents):
    marks, predicted, tiles = (totals[key] for key in ("marks", "predictions", "tiles"))
    output = {"tiles": tiles, "source_images": parents, "marks": marks, "predictions": predicted,
              "predictions_per_tile": predicted / tiles}
    for radius in (5, 10):
        found = totals[f"matched_{radius}"]
        output[f"at_{radius}px"] = {"matches": found, "unmatched_predictions": predicted - found,
                                    "unmatched_predictions_per_tile": (predicted - found) / tiles,
                                    "recall_of_marks": found / marks,
                                    "matched_fraction_of_predictions": found / predicted if predicted else None,
                                    "f1_of_marks": 2 * found / (marks + predicted)}
    return output


def predictions_for(archive, rows, root, weights):
    for tile in rows:
        image = read_image(root / "tiles" / (tile.name + ".png"))
        yield tile, read_points(archive, tile), suppress(proposals(image, weights), radius=8, limit=48)


def write_json(path, value, *, exclusive=True):
    with path.open("x" if exclusive else "w", encoding="utf-8") as out:
        json.dump(value, out, sort_keys=True, indent=2, allow_nan=False)
        out.write("\n")


def train(args):
    root, output = args.dataset.expanduser(), args.run_dir.expanduser()
    reject_repo(output)
    output.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    annotations = root / ANNOTATIONS
    with zipfile.ZipFile(annotations) as archive:
        rows = read_index(archive)
        fit_parents, internal_parents = split_training(rows, args.seed)
        fit_tiles = [row for row in rows if row.marks and row.parent in fit_parents]
        internal_tiles = [row for row in rows if row.marks and row.parent in internal_parents]
        print(f"Fit: {len(fit_tiles)} tiles / {len(fit_parents)} parents. "
              f"Select: {len(internal_tiles)} tiles / {len(internal_parents)} parents.", flush=True)
        rng = np.random.default_rng(args.seed)
        x, y = training_examples(archive, fit_tiles, root, rng)
        weights, loss = fit(x, y, rng, args.epochs)
        print(f"Fit complete in {time.monotonic() - start:.1f}s. Evaluating selection parents.", flush=True)
        held = list(predictions_for(archive, internal_tiles, root, weights))
    trials = []
    thresholds = [.10, .20, .30, .40, .50, .60, .70, .80, .85, .90, .93, .96, .98]
    for cap in (3, 6, 12, 24, 48):
        for threshold in thresholds:
            setting = {"threshold": threshold, "max_predictions_per_tile": cap, "nms_radius_px": 8, "stride_px": STRIDE}
            trials.append({"settings": setting, "metrics": score(held, setting)})

    def rank(trial):
        metrics = trial["metrics"]
        return ((metrics["at_5px"]["f1_of_marks"] + metrics["at_10px"]["f1_of_marks"]) / 2,
                metrics["at_5px"]["matches"], -metrics["predictions"])

    selected = max(trials, key=rank)
    weight_path = output / "weights.npz"
    np.savez(weight_path, **weights)
    meta = {"method": METHOD, "attribution": ATTRIBUTION, "limits": LIMITS, "seed": args.seed,
            "epochs": args.epochs, "fit_parents": fit_parents, "selection_parents": internal_parents,
            "fit_labeled_tiles": len(fit_tiles), "selection_labeled_tiles": len(internal_tiles),
            "fit_positive_samples": int(y.sum()), "fit_background_samples": int(len(y) - y.sum()),
            "fit_weighted_loss_by_epoch": loss, "annotations_sha256": fingerprint(annotations),
            "fit_tiles_sha256": tile_fingerprint(root, fit_tiles),
            "selection_tiles_sha256": tile_fingerprint(root, internal_tiles),
            "script_sha256": fingerprint(Path(__file__)), "weights_sha256": fingerprint(weight_path),
            "python_version": platform.python_version(), "numpy_version": np.__version__,
            "pillow_version": pillow_version, "settings": selected["settings"], "selection": selected["metrics"],
            "selection_rule": "highest mean of mark F1 at 5 and 10 px; then more 5px matches; then fewer predictions",
            "selection_trials": trials, "training_seconds": time.monotonic() - start}
    write_json(output / "model.json", meta)
    print(json.dumps({"settings": selected["settings"], "selection": selected["metrics"]}, sort_keys=True), flush=True)


def load_model(run_dir):
    run_dir = run_dir.expanduser()
    metadata = json.loads((run_dir / "model.json").read_text())
    if metadata["method"] != METHOD or metadata["script_sha256"] != fingerprint(Path(__file__)):
        raise ValueError("Use the same source code that froze this model.")
    path = run_dir / "weights.npz"
    if fingerprint(path) != metadata["weights_sha256"]:
        raise ValueError("The model weights do not match the frozen fingerprint.")
    with np.load(path, allow_pickle=False) as saved:
        weights = dict(saved.items())
    return metadata, weights


def combined(a, b):
    counts = Counter()
    for metric in (a, b):
        counts.update({key: metric[key] for key in ("tiles", "marks", "predictions")})
        for radius in (5, 10):
            counts[f"matched_{radius}"] += metric[f"at_{radius}px"]["matches"]
    return summarize(counts, a["source_images"] + b["source_images"])


def evaluate(args):
    root, output = args.dataset.expanduser(), args.run_dir.expanduser()
    reject_repo(output)
    metadata, weights = load_model(output)
    annotations = root / ANNOTATIONS
    if fingerprint(annotations) != metadata["annotations_sha256"]:
        raise ValueError("The annotation release differs from the one used for training.")
    with zipfile.ZipFile(annotations) as archive:
        rows = read_index(archive)
        fit_parents, internal_parents = set(metadata["fit_parents"]), set(metadata["selection_parents"])
        release_train = {row.parent for row in rows if row.split == "train" and row.marks}
        if fit_parents & internal_parents or fit_parents | internal_parents != release_train:
            raise ValueError("The frozen split does not partition the release training parents.")
        settings = metadata["settings"]
        start = time.monotonic()
        fit_tiles = [row for row in rows if row.marks and row.parent in fit_parents]
        internal_tiles = [row for row in rows if row.marks and row.parent in internal_parents]
        if (tile_fingerprint(root, fit_tiles) != metadata["fit_tiles_sha256"]
                or tile_fingerprint(root, internal_tiles) != metadata["selection_tiles_sha256"]):
            raise ValueError("The development tile bytes differ from those used in the frozen run.")
        # Claim the evaluation before any release validation tile or point-label file is opened.
        write_json(output / "evaluation-started.json", {"weights_sha256": metadata["weights_sha256"], "settings": settings})
        print("Frozen operating point. Evaluating release train and untouched release validation.", flush=True)
        val_tiles = [row for row in rows if row.marks and row.split == "val"]
        fit_score = score(predictions_for(archive, fit_tiles, root, weights), settings)
        validation_score = score(predictions_for(archive, val_tiles, root, weights), settings)
    train_score = combined(fit_score, metadata["selection"])
    metrics = {"method": METHOD, "settings": settings, "weights_sha256": metadata["weights_sha256"],
               "fit_in_sample": fit_score, "internal_selection": metadata["selection"],
               "release_train_development": train_score, "release_validation_final": validation_score,
               "all_labeled_mixed": combined(train_score, validation_score),
               "validation_tiles_sha256": tile_fingerprint(root, val_tiles),
               "evaluation_seconds": time.monotonic() - start, "limits": LIMITS}
    write_json(output / "metrics.json", metrics)
    print(json.dumps(metrics, indent=2, sort_keys=True), flush=True)


def predict(args):
    metadata, weights = load_model(args.run_dir)
    settings = metadata["settings"]
    candidates = suppress(proposals(read_image(args.tile.expanduser()), weights),
                          radius=settings["nms_radius_px"], limit=settings["max_predictions_per_tile"])
    print(json.dumps({"coordinate_space": "tile pixels, x right and y down", "method": METHOD,
                      "points": [dict(x=int(x), y=int(y), score=float(score))
                                 for x, y, score in select(candidates, settings)]}))


def reject_repo(directory):
    if directory.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Use an external run directory; model artifacts must stay outside the repository.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, action in (("train", train), ("evaluate", evaluate), ("predict", predict)):
        task = sub.add_parser(name, help=action.__name__)
        task.set_defaults(action=action)
        task.add_argument("--run-dir", type=Path, required=True, help="external model directory")
        if name == "predict":
            task.add_argument("--tile", type=Path, required=True, help="one 512x512 RGB tile; no labels or masks")
        else:
            task.add_argument("--dataset", type=Path, required=True, help="local ScalpHairLabels v1 release directory")
        if name == "train":
            task.add_argument("--seed", default=20261211, type=int)
            task.add_argument("--epochs", default=18, type=int)
    args = parser.parse_args()
    if args.command == "train" and (args.epochs < 1 or args.seed < 0):
        parser.error("epochs must be positive and seed nonnegative")
    try:
        args.action(args)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
