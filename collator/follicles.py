"""Local measurements of visible openings and shafts in registered photographs."""
from __future__ import annotations

import hashlib
import contextlib
import json
import math
import re
import subprocess
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timedelta
from statistics import median

from extractors import mac
from . import ROOT, CollatorError, media, packages, sources, theme
from .fsutil import write_bytes_atomic
from .workspace import open_workspace

EXTENSION = "com.haedolabs.follicles"
DETECTOR = ROOT / "mac" / "collator_follicles.swift"
METHOD = "opening-and-shaft/1"
FAILURE_EXAMPLES = 12


class _Scans:
    """Keep a few full descriptor sets in memory; each remaining set has a verified file."""

    def __init__(self):
        self.files = {}
        self.recent = OrderedDict()

    def add(self, sid, folder, digest, scan, spots):
        self.files[sid] = (folder / ("follicles-" + digest + ".json"), digest, spots)
        self._keep(sid, dict(scan, spots=spots))

    def _keep(self, sid, scan):
        self.recent[sid] = scan
        if len(self.recent) > 12:
            self.recent.popitem(last=False)
        return scan

    def __contains__(self, sid):
        return sid in self.files

    def __getitem__(self, sid):
        if sid in self.recent:
            self.recent.move_to_end(sid)
            return self.recent[sid]
        path, digest, spots = self.files[sid]
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise CollatorError("A saved photograph measurement changed during comparison.")
        return self._keep(sid, dict(json.loads(data), spots=spots))


def enabled(manifest):
    version = (manifest or {}).get("extensions", {}).get(EXTENSION)
    return type(version) is int and version == 1


def detect(original):
    try:
        scan = mac.run("follicles", original, source=DETECTOR)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise CollatorError(f"Could not measure the photograph: {exc}") from exc
    if scan.get("error"):
        raise CollatorError(scan["error"])
    return scan


def _saved(ws, item, meta):
    """The geometry kept for this original by the current method, or None."""
    saved = item.get("follicles") or {}
    if not (re.fullmatch(r"[0-9a-f]{64}", saved.get("result_sha256", ""))
            and saved.get("method") == METHOD and saved.get("source_sha256") == meta["sha256"]):
        return None
    path = ws.sources_dir / meta["id"] / "views" / ("follicles-" + saved["result_sha256"] + ".json")
    if path.is_file():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == saved["result_sha256"]:
            return json.loads(data), saved
    return None


def _current(found, active):
    return found is not None and (not active or found[1].get("detector_sha256") == sources.sha256_file(DETECTOR))


def _ready(prepared, key, compute):
    """What `_prepare` worked out ahead, raised again if it failed there, or worked out now."""
    if key not in prepared:
        return compute()
    value = prepared[key]
    if isinstance(value, Exception):
        raise value
    return value


def _measurement(ws, item, meta, active, prepared=None):
    """Cache the geometry under the original's fences. Its fingerprint and provenance live in the log."""
    prepared = prepared or {}
    sid = meta["id"]
    original = _ready(prepared, "original", lambda: sources.verified_original(ws, meta))
    place = sid + "#image"
    folder = ws.sources_dir / sid / "views"
    saved = item.get("follicles") or {}
    found = _saved(ws, item, meta)
    if _current(found, active):
        return found
    if not active:
        raise CollatorError("The saved measurement is unavailable. Install the measurement package to rebuild it.")
    detector_sha256 = sources.sha256_file(DETECTOR)

    scan = _ready(prepared, "scan", lambda: detect(original))
    if (scan.get("width"), scan.get("height")) != (item["capture"]["width"], item["capture"]["height"]):
        raise CollatorError("The measurement dimensions disagree with the upright original.")
    if place not in item["frames"]:
        media._read_frame(ws, sid, item, None, None, preview_reason="upright preview for automatic opening and shaft measurements",
                          view=None if isinstance(prepared.get("view"), Exception) else prepared.get("view"))
    data = json.dumps(scan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    digest = hashlib.sha256(data).hexdigest()
    entry = {"locator": place, "source_sha256": meta["sha256"], "method": METHOD, "detector_sha256": detector_sha256,
             "result_sha256": digest, "package": packages.reference(active)}
    write_bytes_atomic(folder / ("follicles-" + digest + ".json"), data)
    if entry != saved:
        media._append(ws, sid, "follicles", entry, "visible opening and shaft geometry measured from the upright original",
                      by=METHOD)
    return scan, entry


def _prepare(ws, job, for_export):
    """Run one photograph's helper programs, which change nothing in the log, ahead of the pass that records them.
    Whatever it raises is kept, and raised again in that photograph's turn, so it fails that photograph alone."""
    try:
        return _prepared(ws, job, for_export)
    except Exception as exc:
        return {"failed": exc}


def _prepared(ws, job, for_export):
    from . import body_sites
    from .reference_queries import appearance_spots

    sid, item, meta, plugin = job
    out = {}

    def step(key, compute):
        try:
            out[key] = compute()
        except Exception as exc:  # raised again where the pass in order would have met it
            out[key] = exc
        return out[key]

    original = step("original", lambda: sources.verified_original(ws, meta))
    if isinstance(original, Exception):
        return out
    found = _saved(ws, item, meta)
    if _current(found, plugin):
        scan = found[0]
    elif plugin:
        scan = step("scan", lambda: detect(original))
        if sid + "#image" not in item["frames"]:
            step("view", lambda: media.visual.view(original, None))
    else:
        return out
    if isinstance(scan, Exception) or (scan.get("width"), scan.get("height")) != (item["capture"]["width"], item["capture"]["height"]):
        return out
    step("body_site", lambda: body_sites.evidence(ws, item, meta, allow_pose=not for_export))
    step("spots", lambda: appearance_spots(original, meta["sha256"], ws.sources_dir / sid / "views", scan["width"], scan["height"]))
    return out


def measuring_workers():
    """Photographs measured at once: COLLATOR_MEASURE_WORKERS, or one for each core, up to 24.

    Each measurement is separate programs, so the photographs are spread over the cores; their results and the
    order in which they are recorded are the same as one at a time."""
    from .parallel import at_once, cores

    return at_once("MEASURE_WORKERS", cores(), 24)


def _material(item, place):
    views = defaultdict(set)
    for row in item["frames"].get(place, {}).get("observations", []):
        view = row["attributes"].get("view")
        if view:
            views[row["status"]].add(view)
        elif (row.get("region") or "").casefold() == "material":
            views[row["status"]].add("material")
    return "material" in (views["reviewed"] or views["draft"])


def _overlay(ws, row, scan):
    """The drawing references only the upright preview inside this source's own directory."""
    from .locators import parse

    width, height = scan["width"], scan["height"]
    size = max(2.0, min(width, height) / 160)
    summary = row["summary"]
    band_members = {i for band in summary["sweeps"] for i in band["member_indexes"]}
    multiples = {r["opening_index"]: r["visible_shafts"] for r in summary["multiple_shaft_candidates"]}
    irregular = {entry["index"] for entry in summary["spacing"]["per_opening"] if entry["irregularity"]}
    marks = []
    for i, opening in enumerate(scan["openings"]):
        x, y = opening["x"], opening["y"]
        marks.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{size:.2f}"><title>Opening index {i}</title></circle>')
        if i in band_members:
            marks.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{2 * size:.2f}"/>')
        if i in irregular:
            marks.append(f'<rect x="{x-2*size:.2f}" y="{y-2*size:.2f}" width="{4*size:.2f}" height="{4*size:.2f}"/>')
        if i in multiples:
            marks.append(f'<text x="{x+2*size:.2f}" y="{y-size:.2f}" font-size="{4*size:.2f}" '
                         f'fill="currentColor" stroke="none">{multiples[i]}</text>')
        for shaft in opening["shafts"]:
            directed = shaft.get("direction_deg") is not None
            angle = shaft["direction_deg"] if directed else shaft["axis_deg"]
            theta = math.radians(angle)
            dx, dy = size * 4 * math.cos(theta), size * 4 * math.sin(theta)
            x1, y1 = (x, y) if directed else (x - dx, y - dy)
            arrow = ' marker-end="url(#arrow)"' if directed else ""
            marks.append(f'<line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x+dx:.2f}" y2="{y+dy:.2f}"{arrow}/>')
    css = (".field { position:relative; max-width:1100px; } .field img { width:100%; height:auto; display:block; }"
           ".field svg { position:absolute; inset:0; width:100%; height:100%; color:var(--brand); filter:drop-shadow(0 0 1px white); }")
    page = theme.open_doc("Visible openings and shafts", css) + (
        '<h1>Visible openings and shafts</h1><p>Circles mark opening candidates. Arrows point along visible '
        'shafts from the opening. A line without an arrow shows an axis of unknown direction. A second circle marks a '
        'directional band; a square marks a local spacing difference. A number counts distinct outward shafts traced at '
        'one apparent opening. Arrow lengths are for display.</p>'
        f'<div class="field"><img src="image.jpg" alt="Upright source photograph">'
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Automatic opening and shaft measurements">'
        '<defs><marker id="arrow" viewBox="0 0 8 8" refX="6" refY="4" markerWidth="5" markerHeight="5" orient="auto">'
        '<path fill="currentColor" d="M0 0 L8 4 L0 8 Z"/></marker></defs>'
        f'<g fill="none" stroke="currentColor" stroke-width="{max(1, size / 2):.2f}">{"".join(marks)}</g></svg></div>'
    ) + theme.close_doc()
    path = media._preview_path(ws, parse(row["locator"])).with_name("follicles.html")
    content = page.encode("utf-8")
    if not path.is_file() or path.read_bytes() != content:
        write_bytes_atomic(path, content)
    return str(path.relative_to(ws.root))


def _capture_interval(value):
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    offset = dt.utcoffset()
    start = dt.replace(tzinfo=None) - datetime.min - (offset or timedelta())
    return start, start + timedelta(days=int(len(value) == 10)), offset is not None


def _earlier(first, second):
    if first is None or second is None:
        return False
    # A local camera time has no UTC offset. Order it against a zoned time only if every offset agrees.
    uncertainty = timedelta(hours=14) if first[2] != second[2] else timedelta()
    end = first[1] + uncertainty
    return end <= second[0] if first[1] > first[0] else end < second[0]


def _band_changes(sweeps, matched, index):
    turns = {r[index]: abs(r["shaft"]["direction_delta_deg"]) for r in matched
             if r["shaft"] and r["shaft"]["direction_delta_deg"] is not None}
    bands = []
    for band in sweeps:
        angles = [turns[i] for i in band["member_indexes"] if i in turns]
        bands.append({"member_indexes": band["member_indexes"], "compared_directions": len(angles),
                      "median_absolute_turn_deg": median(angles) if angles else None})
    return bands


def _changes(result, before, after):
    allowance = 2 * result["precision"]["sampling_and_fit_allowance_before_px"]
    distances = [edge["delta_before_px"] for edge in result["neighbors"]]
    spacing = {"pair_count": len(distances), "allowance_before_px": allowance,
               "wider": sum(d > allowance for d in distances), "closer": sum(d < -allowance for d in distances),
               "median_delta_before_px": median(distances) if distances else None}
    matched = result["openings"]
    return {"spacing_change": spacing, "earlier_bands": _band_changes(before["sweeps"], matched, "before_index"),
            "later_bands": _band_changes(after["sweeps"], matched, "after_index")}


def _find_prior(row, eligible, scans):
    from .follicle_geometry import compare

    reasons = Counter()
    examples = []
    for ref in eligible:
        result = compare(scans[ref["source_id"]], scans[row["source_id"]])
        if result["status"] == "compared":
            changes = _changes(result, ref["summary"], row["summary"])
            return {"before": ref["locator"], "after": row["locator"], **result, **changes,
                    "prior_photographs_tested": 1 + sum(reasons.values())}
        reason = result["reason"]
        reasons[reason] += 1
        if len(examples) < FAILURE_EXAMPLES:
            examples.append({"before": ref["locator"], "reason": reason})
    if reasons:
        return {"after": row["locator"], "status": "not_comparable", "prior_photographs_tested": sum(reasons.values()),
                "reason_counts": dict(reasons), "attempts": examples}
    return None


def _series(rows, scans, candidates, excluded=()):
    from .photo_sites import compatible

    visits = {r["source_id"]: (_capture_interval(r["captured_at"]), r) for r in rows if r["status"] == "measured"}
    adjacent = defaultdict(list)
    for a, b in candidates:
        if a in visits and b in visits and (a, b) not in excluded and compatible(visits[a][1], visits[b][1]):
            adjacent[a].append(visits[b])
            adjacent[b].append(visits[a])
    pairs = []

    def order(entry):
        return (entry[1]["subject"], entry[0] is None, entry[0] or (), entry[1]["source_id"])

    for interval, row in sorted(visits.values(), key=order):
        if interval is None:
            row["comparison"] = "Capture time unknown."
            continue
        eligible = (ref for earlier, ref in sorted(adjacent[row["source_id"]], key=order, reverse=True)
                    if _earlier(earlier, interval))
        result = _find_prior(row, eligible, scans)
        if result is None:
            row["comparison"] = "No earlier dated candidate view for comparison."
        else:
            row["comparison"] = result["status"]
            pairs.append(result)
    return pairs


def report(ws, subject=None, *, for_export=False, workers=None, progress=None):
    """Measure current package photos, then compare eligible dates within the caller's visible sources.

    `workers` photographs are measured at once (`measuring_workers()` when not given). `progress(total)` is called
    after each photograph."""
    from . import body_sites, photo_sites
    from .follicle_geometry import summarize
    from .parallel import in_order
    from .reference_queries import appearance_spots

    rows, scans, errors, jobs = [], _Scans(), [], []
    withheld = videos = 0
    with ws.writing():
        ws = open_workspace(ws.root)
        active = {m["id"]: m for m in packages.installed(ws) if enabled(m)}
        for sid, item in media._state(ws).items():
            capture = item.get("capture") or {}
            binding = capture.get("package") or {}
            plugin = active.get(binding.get("id"))
            if not binding.get("version") or not (plugin or item.get("follicles")):
                continue
            meta = sources.load_meta(ws, sid)
            fences = packages.intake_fences(ws, plugin, meta["fences"])
            boundaries = ("export",) if for_export else ()
            if media._hidden(ws, {"fences": fences}, *boundaries):
                withheld += 1
                continue
            if meta.get("superseded_by") or (subject and subject != capture["subject"]):
                continue
            if capture["media_type"] != "image":
                videos += 1
                continue
            place = sid + "#image"
            row = {**{key: capture.get(key) for key in ("subject", "of_detail", "source_id", "captured_at", "date_source", "package", "modality")},
                   "source_sha256": meta["sha256"], "locator": place}
            rows.append(row)
            if set(fences) != set(meta["fences"]):
                row.update(status="not_assessable", reason="Register this photograph with its measurement package to apply the intake fence.")
                continue
            if _material(item, place):
                row.update(status="not_assessable", reason="The view is labeled as detached material.")
                continue
            if capture.get("modality") == "histology":
                row.update(status="not_assessable", reason="Histology is a tissue section; surface geometry does not apply.")
                continue
            jobs.append((row, (sid, item, meta, plugin)))
        ahead = contextlib.closing(in_order(jobs, lambda job: _prepare(ws, job[1], for_export), workers or measuring_workers()))
        with ahead as each:
            for (row, (sid, item, meta, plugin)), prepared in zip(jobs, each):
                place = sid + "#image"
                try:
                    if "failed" in prepared:
                        raise prepared["failed"]
                    scan, provenance = _measurement(ws, item, meta, plugin, prepared)
                    summary = summarize(scan)
                    row.update(measurement=provenance, summary=summary, **{k: v for k, v in scan.items() if k != "landmarks"})
                    row["landmarks"] = [{"x": p["x"], "y": p["y"]} for p in scan["landmarks"]]
                    row["body_site"] = _ready(prepared, "body_site", lambda: body_sites.evidence(ws, item, meta, allow_pose=not for_export))
                    original = media._original(ws, sid)  # _measurement verified these bytes under the workspace lock.
                    try:
                        spots = _ready(prepared, "spots", lambda: appearance_spots(original, meta["sha256"], ws.sources_dir / sid / "views",
                                                                                 scan["width"], scan["height"]))
                        for spot in spots:
                            spot["body_site"] = body_sites.region_at(row["body_site"], spot["x"] / scan["width"], spot["y"] / scan["height"])
                        row["spots"] = spots
                    except (CollatorError, OSError) as exc:
                        spots = []
                        row["spots_error"] = str(exc)
                    scans.add(sid, ws.sources_dir / sid / "views", provenance["result_sha256"], scan, spots)
                    if not scan["openings"]:
                        row.update(status="not_assessable", reason="No measurable opening and shaft pattern in this photograph.")
                        continue
                    row["status"] = "measured"
                    if not for_export:
                        media._preview(ws, item["frames"][place])
                        row["overlay_path"] = _overlay(ws, row, scan)
                except Exception as exc:  # one photograph's failure is reported, and the rest are measured
                    reason = str(exc) if isinstance(exc, (CollatorError, OSError)) else f"{type(exc).__name__}: {exc}"
                    row.update(status="failed", reason=reason)
                    errors.append({"source_id": sid, "reason": reason})
                finally:
                    if progress:
                        progress(len(jobs))
        candidates = photo_sites.proposals(rows, scans)
        comparisons = _series(rows, scans, candidates)
        sites = photo_sites.group(rows, scans, comparisons, candidates=candidates)
        ambiguous = {tuple(sorted(pair)) for pair in sites["coverage"]["ambiguous_bridge_pairs"]}
        if ambiguous:
            comparisons = _series(rows, scans, candidates, ambiguous)
    rows.sort(key=lambda r: (r["subject"], not r["captured_at"], _capture_interval(r["captured_at"]) or (), r["source_id"]))
    return {"schema_version": 1, "method": METHOD, "geometry_sha256": sources.sha256_file(ROOT / "collator" / "follicle_geometry.py"),
             "coordinates": "upright original pixels; angles clockwise from image right",
            "captures": rows, "comparisons": comparisons, "sites": sites,
            "withheld_sources": withheld, "skipped_videos": videos, "errors": errors}
