"""Anatomical context from reviewed views and local Vision landmarks."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import subprocess
from pathlib import Path

from extractors import mac
from . import ROOT, CollatorError, sources
from .fsutil import write_bytes_atomic
from .rules import assistant_mode

METHOD = "apple-vision-anatomy/1"
DETECTOR = ROOT / "mac" / "collator_body_sites.swift"
MIN_CONFIDENCE = 0.65
LIMBS = (
    ("upper arm", "shoulder", "elbow"),
    ("forearm", "elbow", "wrist"),
    ("thigh", "hip", "knee"),
    ("lower leg", "knee", "ankle"),
)


def _result(status="unknown", basis=None, region=None, side=None, candidates=(), **extra):
    return {"region": region, "side": side, "status": status, "basis": basis,
            "candidates": list(candidates), **extra}


def _number(value):
    return type(value) in (int, float) and 0 <= value <= 1


def _review_candidates(rows, status):
    candidates = []
    for row in rows:
        if row.get("status") != status or row.get("level") != "region":
            continue
        region = (row.get("region") or "").strip()
        box = row.get("box")
        if not region or (box is not None and (
                len(box) != 4 or not all(map(_number, box)) or min(box[2:]) <= 0
                or box[0] + box[2] > 1 + 1e-9 or box[1] + box[3] > 1 + 1e-9)):
            continue
        if box == [0, 0, 1, 1]:
            box = None
        side = (row.get("attributes") or {}).get("side")
        item = {"region": region, "side": side if status == "reviewed" and side in ("left", "right") else None,
                "box": box, "basis": status, "observation": row.get("id")}
        candidates.append(item)
    return candidates


def _material(rows, status):
    return any(row.get("status") == status and (
        (row.get("attributes") or {}).get("view") == "material"
        or (row.get("region") or "").casefold() == "material") for row in rows)


def _review_result(whole, candidates):
    regions = {row["region"].casefold(): row["region"] for row in whole}
    sides = {row["side"] for row in whole}
    if len(regions) > 1:
        return _result("ambiguous", "reviewed", candidates=candidates)
    if "unknown" in regions:
        return _result(basis="reviewed", candidates=candidates)
    return _result("reviewed", "reviewed", next(iter(regions.values())),
                   next(iter(sides)) if len(sides) == 1 else None, candidates,
                   side_conflict=len(sides - {None}) > 1)


def _joints(raw):
    return {key: (value[0], value[1]) for key, value in raw.items()
            if isinstance(value, list) and len(value) == 3 and all(map(_number, value))
            and value[2] >= MIN_CONFIDENCE}


def _hull(points):
    def half(ordered):
        result = []
        for x, y in ordered:
            while len(result) >= 2:
                (ax, ay), (bx, by) = result[-2:]
                if (bx - ax) * (y - ay) > (by - ay) * (x - ax):
                    break
                result.pop()
            result.append((x, y))
        return result[:-1]

    ordered = sorted(set(points))
    return half(ordered) + half(reversed(ordered))


def _area(outline):
    return abs(sum(x * v - u * y for (x, y), (u, v) in zip(outline, outline[1:] + outline[:1]))) / 2


def _area_candidate(region, points, scale, *, require_all=False):
    # Work in square-pixel units; only the saved outline and box use image fractions.
    outline = _hull([(max(0., min(1., x / scale[0])), max(0., min(1., y / scale[1]))) for x, y in points])
    if len(outline) < 3 or (require_all and len(outline) != len(points)) or _area(outline) * math.prod(scale) < .0003:
        return None
    xs, ys = zip(*outline)
    return {"region": region, "side": None, "basis": "vision", "outline": [list(point) for point in outline],
            "box": [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]}


def _segment(region, a, b, scale):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < .06:
        return None
    # Leave joint boundaries unresolved; a diagonal limb does not cover its entire rectangular box.
    span = min(.045, .14 * length)
    px, py = -dy * span / length, dx * span / length
    return _area_candidate(region, [(a[0] + t * dx + s * px, a[1] + t * dy + s * py)
                                    for t in (.12, .88) for s in (-1, 1)], scale)


def _body(points, scale):
    areas = []
    torso_names = ("leftShoulder", "rightShoulder", "leftHip", "rightHip")
    if all(name in points for name in torso_names):
        torso = [points[name] for name in torso_names]
        center = (sum(x for x, _ in torso) / 4, sum(y for _, y in torso) / 4)
        inset = [(x * .85 + center[0] * .15, y * .85 + center[1] * .15) for x, y in torso]
        areas.append(_area_candidate("torso", inset, scale, require_all=True))
    for prefix in ("left", "right"):
        for label, start, end in LIMBS:
            a, b = points.get(prefix + start.title()), points.get(prefix + end.title())
            if a is not None and b is not None:
                areas.append(_segment(label, a, b, scale))
    return [area for area in areas if area is not None]


def _pose_areas(scan, dimensions):
    if not isinstance(scan, dict):
        raise ValueError("The Mac helper returned no anatomical measurements.")
    if scan.get("error"):
        raise ValueError(str(scan["error"]))
    if (scan.get("width"), scan.get("height")) != dimensions:
        raise ValueError("The anatomical measurements disagree with the upright image dimensions.")
    scale = tuple(size / min(dimensions) for size in dimensions)

    def scaled(raw):
        return {key: (x * scale[0], y * scale[1]) for key, (x, y) in _joints(raw).items()}

    bodies = [_body(scaled(body), scale) for body in scan["bodies"]]
    areas = [area for body in bodies for area in body]
    for raw in scan["hands"]:
        hand = scaled(raw)
        knuckles = [hand[key] for key in ("indexMCP", "middleMCP", "ringMCP", "littleMCP") if key in hand]
        if "wrist" in hand and len(knuckles) >= 3:
            area = _area_candidate("hand", [hand["wrist"], *knuckles], scale)
            if area:
                areas.append(area)
    faces = []
    for raw in scan["faces"]:
        face = scaled(raw)
        face_points = [point for key, point in face.items() if key.startswith("contour")]
        if all(key in face for key in ("leftEye", "rightEye", "nose")) and len(face_points) >= 5:
            area = _area_candidate("face", [*face_points, face["leftEye"], face["rightEye"], face["nose"]], scale)
            if area:
                faces.append(area)
    return {"areas": areas + faces, "multiple_people": sum(bool(body) for body in bodies) > 1 or len(faces) > 1,
            "reason": " ".join(scan.get("warnings", [])) or None}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _pose_cache(original, folder, source_sha, dimensions):
    provenance = {"method": METHOD, "source_sha256": source_sha, "dimensions": list(dimensions),
                  "detector_sha256": sources.sha256_file(DETECTOR),
                  "geometry_sha256": sources.sha256_file(Path(__file__)), "system": os.uname().version}
    path = folder / ("body-sites-" + _sha(_json(provenance)) + ".json")

    def measure():
        try:
            scan = mac.run("body-sites", original, source=DETECTOR, timeout=45)
            return _pose_areas(scan, dimensions)
        except (OSError, RuntimeError, ValueError, AttributeError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            return {"areas": [], "multiple_people": False, "reason": str(exc), "failed": True}

    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock = open(folder / "body-sites.lock", "a")
    except OSError:
        return measure(), provenance, "unavailable"
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            return measure(), provenance, "unavailable"
        try:
            cached = json.loads(path.read_bytes())
            payload = cached["payload"]
            if cached["sha256"] == _sha(_json(payload)) and payload["provenance"] == provenance:
                return payload["result"], provenance, "reused"
        except (OSError, ValueError, TypeError, KeyError):
            pass
        result = measure()
        payload = {"provenance": provenance, "result": result}
        try:
            write_bytes_atomic(path, _json({"payload": payload, "sha256": _sha(_json(payload))}))
        except OSError:
            return result, provenance, "unavailable"
        return result, provenance, "saved"


def evidence(ws, item, meta, *, allow_pose=False):
    """Read anatomical context for a registered still. Image fractions start at upright top left.

    Callers apply any additional intake and export fences before calling. Both native inference and
    its saved results require allow_pose and a person acting on a source allowed for local models.
    """
    capture = item.get("capture") or {}
    assistant = assistant_mode()
    fences = meta.get("fences", ())
    if assistant and ws.profile.keeps_out(fences, "ai"):
        return _result("withheld")
    if meta.get("type") != "image" or capture.get("media_type") != "image":
        return _result("not_applicable", reason="Anatomical context needs a registered still photograph.")
    if capture.get("modality") == "histology":
        return _result("not_applicable", reason="A tissue section does not show exterior anatomical context.")
    allow_pose = (allow_pose and not assistant and not ws.profile.keeps_out(fences, "local")
                  and capture.get("modality") != "dermoscopy")
    sid = meta["id"]
    if capture.get("source_id", sid) != sid:
        return _result("failed", reason="The capture does not belong to this source.")
    rows = item.get("frames", {}).get(sid + "#image", {}).get("observations", [])
    reviewed = _review_candidates(rows, "reviewed")
    if _material(rows, "reviewed"):
        return _result("not_applicable", "reviewed", reason="The view is labeled as detached material.")
    try:
        original = sources.verified_original(ws, meta)
        with original.open("rb") as handle:
            head = handle.read(132)
        if not (sources.looks_like_image(head) or head.startswith(b"BM")):
            return _result("not_applicable", reason="The original is not a supported photographic raster.")
    except (CollatorError, OSError) as exc:
        return _result("failed", reason=str(exc))
    whole = [row for row in reviewed if row["box"] is None]
    if whole:
        return _review_result(whole, reviewed)
    if not allow_pose:
        return _result(basis="reviewed" if reviewed else None, candidates=reviewed)
    draft = _review_candidates(rows, "draft")
    if not reviewed and _material(rows, "draft"):
        return _result(basis="draft", candidates=draft, reason="An unreviewed label suggests detached material.")
    dimensions = capture.get("width"), capture.get("height")
    if any(type(value) is not int or value <= 0 for value in dimensions):
        return _result("failed", candidates=reviewed + draft, reason="Upright dimensions are unavailable.")
    try:
        pose, provenance, cache = _pose_cache(original, ws.sources_dir / sid / "views", meta["sha256"], dimensions)
    except OSError as exc:
        return _result("failed", candidates=reviewed + draft, reason=str(exc))
    areas = pose["areas"]
    candidates = reviewed + areas + draft
    details = {"provenance": provenance, "cache_status": cache, "reason": pose["reason"]}
    if pose["multiple_people"]:
        return _result("ambiguous", "vision", candidates=candidates, **details,
                       multiple_people=True)
    if not areas:
        details["reason"] = details["reason"] or "No sufficiently supported anatomical landmarks."
        return _result("failed" if pose.get("failed") else "unknown", "vision", candidates=candidates, **details)
    region = areas[0]["region"] if len(areas) == 1 else "body"
    return _result("candidate", "vision", region, candidates=candidates, **details)


def _contains(row, x, y):
    box = row["box"]
    if not box:
        return False
    left, top, width, height = box
    if not (left < x < left + width and top < y < top + height):
        return False
    outline = row.get("outline")
    if outline is None:
        return True
    return all((bx - ax) * (y - ay) > (by - ay) * (x - ax)
               for (ax, ay), (bx, by) in zip(outline, outline[1:] + outline[:1]))


def region_at(evidence, norm_x, norm_y):
    """Return a located region/side and its basis, or None when no area can be assigned."""
    if not _number(norm_x) or not _number(norm_y):
        return None
    located = [row for row in evidence["candidates"] if _contains(row, norm_x, norm_y)]
    reviewed = [row for row in located if row["basis"] == "reviewed"]
    if reviewed:
        labels = {(row["region"].casefold(), row["side"]) for row in reviewed}
        if len(labels) != 1 or reviewed[0]["region"].casefold() in ("unknown", "body"):
            return None
        if evidence["status"] == "reviewed" and (
                evidence["region"].casefold() != reviewed[0]["region"].casefold()
                or evidence["side"] not in (None, reviewed[0]["side"])):
            return None
        found = reviewed[0]
    else:
        proposed = [row for row in located if row["basis"] == "vision"]
        if evidence.get("multiple_people") or len(proposed) != 1:
            return None
        found = proposed[0]
    return {key: found[key] for key in ("region", "side", "basis")}
