"""Group overlapping upright photographs and follow matched openings through them."""

from collections import Counter, defaultdict, deque
from collections.abc import Mapping
from datetime import timedelta
from itertools import combinations
import math
from random import Random

from .follicle_geometry import TEXTURE_FAMILY, align_views, match_spots, spot_box_px


EXHAUSTIVE_LIMIT = 24
CANDIDATES_PER_VIEW = 5
POSTINGS_PER_KEY = 8
PARENT_REGION = {"forearm": "arm", "upper arm": "arm", "thigh": "leg", "lower leg": "leg",
                 "face": "head", "scalp": "head", "chest": "torso", "abdomen": "torso", "back": "torso"}


def _texture_blocks():
    rng = Random(1)
    return [list(zip(rng.sample(range(128), 12), rng.sample(range(128), 12))) for _ in range(6)]


TEXTURE_BLOCKS = _texture_blocks()


class _Components:
    def __init__(self):
        self.parent = {}

    def root(self, item):
        parents = self.parent
        parents.setdefault(item, item)
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    def join(self, first, second):
        a, b = self.root(first), self.root(second)
        self.parent[max(a, b)] = min(a, b)


def _labels(row):
    body = row.get("body_site") or {}
    region, side = (body.get("region"), body.get("side")) if isinstance(body, dict) else (body, None)

    def known(value):
        label = " ".join((value or "").casefold().split())
        return "" if label in ("unknown", "unspecified", "unplaced", "body", "whole body",
                               "region", "skin", "close-up", "closeup") else label

    conflicted = isinstance(body, dict) and (body.get("status") == "ambiguous" or body.get("side_conflict") or body.get("multiple_people"))
    return known(region), known(side), row.get("of_detail") or "", row.get("modality") or "", bool(conflicted)


def _regions_agree(a, b):
    return not a or not b or a == b or PARENT_REGION.get(a) == b or PARENT_REGION.get(b) == a


def _compatible(first, second):
    if first[-1] or second[-1] or not _regions_agree(first[0], second[0]):
        return False
    return all(not a or not b or a == b for a, b in zip(first[1:-1], second[1:-1]))


def compatible(a, b):
    """True only for one known subject and detector, without contradicting placement."""
    detector = (a.get("measurement") or {}).get("detector_sha256")
    return bool(detector and detector == (b.get("measurement") or {}).get("detector_sha256")
                and a.get("subject") and a["subject"] == b.get("subject") and _compatible(_labels(a), _labels(b)))


def _keys(scan):
    """Coarse, staggered descriptor bins shortlist views; only geometry accepts a pair."""
    keys = set()
    for mark in scan["landmarks"]:
        desc = mark["descriptor"]
        if not desc:
            continue
        if mark.get("family") == TEXTURE_FAMILY and len(desc) == 128:
            for group, pairs in enumerate(TEXTURE_BLOCKS):
                signature = tuple(desc[i] > desc[j] for i, j in pairs)
                keys.add((1, group, signature))
            continue
        coordinates = [desc[i * (len(desc) - 1) // 3] for i in range(4)]
        for shift in (0, 0.5):
            bins = tuple(math.floor(value * 8 + shift) for value in coordinates)
            keys.add((0, len(desc), shift, bins))
    return keys


def _candidates(ids, scans, labels):
    if len(ids) <= EXHAUSTIVE_LIMIT:
        yield from combinations(ids, 2)
        return
    postings = defaultdict(lambda: deque(maxlen=POSTINGS_PER_KEY))
    frequency = Counter()
    for sid in ids:
        keys = sorted(_keys(scans[sid]))
        votes = Counter()
        for key in keys:
            for other in postings[key]:
                if _compatible(labels[sid], labels[other]):
                    votes[other] += 1 / frequency[key]
        for other in sorted(votes, key=lambda other: (-votes[other], other))[:CANDIDATES_PER_VIEW]:
            yield other, sid
        for key in keys:
            postings[key].append(sid)
            frequency[key] += 1


def _partitions(rows, scans):
    if isinstance(rows, Mapping):
        rows = rows.values()
    visible = {r["source_id"]: r for r in rows if r["source_id"] in scans and r.get("subject")
               and (r.get("measurement") or {}).get("detector_sha256")}
    partitions = defaultdict(list)
    labels = {}
    for sid in sorted(visible):
        row = visible[sid]
        partitions[row["subject"], row["measurement"]["detector_sha256"]].append(sid)
        labels[sid] = _labels(row)
    return visible, partitions, labels


def proposals(rows, scans):
    """Candidate pairs before the final site and side check, independent of capture dates."""
    _, partitions, labels = _partitions(rows, scans)
    return sorted(pair for ids in partitions.values() for pair in _candidates(ids, scans, labels))


def shortlist(rows, scans):
    """Unordered compatible source-ID pairs, independent of capture dates."""
    visible = rows if isinstance(rows, Mapping) else {r["source_id"]: r for r in rows}
    return [(a, b) for a, b in proposals(visible, scans) if compatible(visible[a], visible[b])]


def _timeline(ids, rows):
    from .follicles import _capture_interval

    periods = []
    undated = []
    for sid in ids:
        date = rows[sid].get("captured_at") if rows[sid].get("date_source") != "unknown" else None
        interval = _capture_interval(date)
        if interval is None:
            undated.append(sid)
        else:
            periods.append((sid, *interval))
    has_offset = any(zoned for _, _, _, zoned in periods)
    times = []
    for sid, start, end, zoned in periods:
        # A local camera time cannot be placed exactly against a UTC timestamp.
        slack = timedelta(hours=14) if has_offset and not zoned else timedelta()
        times.append((start - slack, end + slack, start == end, sid))
    groups = []
    latest = None
    inclusive = False
    for start, end, point, sid in sorted(times):
        if latest is None or start > latest or (start == latest and not inclusive):
            groups.append([])
            latest, inclusive = end, point
        elif end >= latest:
            inclusive = point or (end == latest and inclusive)
            latest = end
        groups[-1].append(sid)
    return {"dated_groups": [sorted(group) for group in groups], "undated": undated}


def _site_edges(edges, labels):
    # A blank side or detail must not bridge two incompatible explicit identifications.
    connected = _Components()
    for edge in edges:
        connected.join(edge["first"], edge["second"])
    known = defaultdict(lambda: [set() for _ in range(4)])
    for sid in connected.parent:
        for values, value in zip(known[connected.root(sid)], labels[sid]):
            if value:
                values.add(value)
    conflicts = {}
    for root, (regions, sides, details, modalities) in known.items():
        specific = max(sorted(regions), key=lambda r: r in PARENT_REGION, default="")
        conflicts[root] = (any(not _regions_agree(specific, r) for r in regions),
                           len(sides) > 1, len(details) > 1, len(modalities) > 1)
    accepted, ambiguous = [], []
    for edge in edges:
        a, b = edge["first"], edge["second"]
        if any(conflict and left != right
               for conflict, left, right in zip(conflicts[connected.root(a)], labels[a], labels[b])):
            ambiguous.append([a, b])
        else:
            accepted.append(edge)
    return accepted, ambiguous


def _visits(ids, rows, scans):
    from .body_sites import region_at

    for sid in ids:
        summary = rows[sid]["summary"]
        spacings = {s["index"]: s for s in summary["spacing"]["per_opening"]}
        multiples = {m["opening_index"] for m in summary["multiple_shaft_candidates"]}
        bands = defaultdict(list)
        for number, band in enumerate(summary["sweeps"]):
            for i in band["member_indexes"]:
                bands[i].append(number)
        for i, opening in enumerate(scans[sid]["openings"]):
            signals = []
            if i in multiples:
                signals.append("multiple_shafts")
            if spacings[i]["irregularity"]:
                signals.append("spacing_" + spacings[i]["irregularity"])
            if bands[i]:
                signals.append("sweep_member")
            body = rows[sid].get("body_site") or {}
            located = None
            if isinstance(body, dict) and body.get("candidates"):
                located = region_at(body, opening["x"] / scans[sid]["width"], opening["y"] / scans[sid]["height"])
            visit = {"source_id": sid, "opening_index": i, "x": opening["x"], "y": opening["y"], "body_site": located,
                     "shaft_count": len(opening["shafts"]), "spacing": spacings[i],
                     "sweep_indexes": bands[i], "signals": signals, "status": "detected"}
            yield ("opening", sid, i), visit
        for i, spot in enumerate(scans[sid].get("spots", [])):
            x, y, w, h = spot_box_px(scans[sid], spot)
            visit = {"source_id": sid, "spot_index": i, "x": x + w / 2, "y": y + h / 2,
                      "box": list(spot["box"]), "strength": spot["strength"],
                     "body_site": spot.get("body_site"), "signals": ["local_contrast"], "status": "detected"}
            yield ("appearance_spot", sid, i), visit


def _tracks(ids, edges, rows, scans):
    links = _Components()
    for edge in edges:
        for kind, pairs in (("opening", edge["opening_pairs"]), ("appearance_spot", edge["spot_pairs"])):
            for i, j in pairs:
                links.join((kind, edge["first"], i), (kind, edge["second"], j))
    components = defaultdict(list)
    for key, visit in _visits(ids, rows, scans):
        if key in links.parent or visit["signals"]:
            row = rows[visit["source_id"]]
            visit.update(locator=row["locator"], captured_at=row.get("captured_at"), date_source=row.get("date_source"))
            components[links.root(key)].append(visit)
    tracks, conflicts = [], []
    for (kind, sid, i), visits in components.items():
        sources = {v["source_id"] for v in visits}
        if len(sources) != len(visits):
            index = "opening_index" if kind == "opening" else "spot_index"
            conflicts.append({"kind": kind, "candidates": [[v["source_id"], v[index]] for v in visits]})
            continue
        tracks.append({"kind": kind, "track_id": f"{kind}:{sid}:{i}", "detections": visits,
                       "unmatched_view_count": len(ids) - len(visits),
                       "notable": any(v["signals"] for v in visits)})
    return tracks, conflicts


def _by_body_site(sites):
    groups = defaultdict(set)
    for site in sites:
        for view in site["views"]:
            body = view["body_site"]
            if isinstance(body, dict) and body.get("region") and body["status"] in ("reviewed", "candidate"):
                groups[site["subject"], body["region"], body["side"] or ""].add(view["source_id"])
        for track in site["tracks"]:
            locations = {(v["body_site"]["region"], v["body_site"].get("side") or "")
                         for v in track["detections"] if v.get("body_site")}
            if len(locations) == 1:
                region, side = locations.pop()
                groups[site["subject"], region, side].update(v["source_id"] for v in track["detections"])
    return [{"subject": subject, "region": region, "side": side or None, "source_ids": sorted(ids)}
            for (subject, region, side), ids in sorted(groups.items())]


def group(rows, scans, comparisons, *, candidates=None):
    """Propose sites from direct overlap; an absent track visit has no matched detection."""
    visible, partitions, labels = _partitions(rows, scans)
    by_locator = {r["locator"]: sid for sid, r in visible.items()}

    cached = {}
    for comparison in comparisons:
        if comparison["status"] != "compared":
            continue
        first, second = (by_locator.get(comparison[k]) for k in ("before", "after"))
        if first and second and first != second:
            a, b = visible[first], visible[second]
            if (a["subject"] == b["subject"]
                    and a["measurement"]["detector_sha256"] == b["measurement"]["detector_sha256"]):
                cached[tuple(sorted((first, second)))] = (first, second, comparison)
    possible = sum(len(ids) * (len(ids) - 1) // 2 for ids in partitions.values())
    proposed = set(cached)
    if candidates is None:
        candidates = (pair for ids in partitions.values() for pair in _candidates(ids, scans, labels))
    for a, b in candidates:
        if (a in visible and b in visible and a != b and visible[a]["subject"] == visible[b]["subject"]
                and visible[a]["measurement"]["detector_sha256"] == visible[b]["measurement"]["detector_sha256"]):
            proposed.add(tuple(sorted((a, b))))

    edges, failed, examined = [], Counter(), Counter()
    incompatible = reused = registered = 0
    for first, second in sorted(proposed):
        if not _compatible(labels[first], labels[second]):
            incompatible += 1
            continue
        examined.update((first, second))
        if (first, second) in cached:
            first, second, result = cached[first, second]
            matches = [[r["before_index"], r["after_index"]] for r in result["openings"]]
            origin = "dated_comparison"
            reused += 1
        else:
            registered += 1
            result = align_views(scans[first], scans[second])
            if result["status"] != "aligned":
                failed[result["reason"]] += 1
                continue
            matches = result["opening_pairs"]
            origin = "landmark_registration"
        edges.append({"first": first, "second": second,
                      "first_locator": visible[first]["locator"], "second_locator": visible[second]["locator"],
                      "origin": origin, "alignment": result["alignment"], "opening_pairs": matches,
                      "spot_pairs": match_spots(scans[first], scans[second], result["alignment"])})

    edges, ambiguous = _site_edges(edges, labels)
    sites = _Components()
    for edge in edges:
        sites.join(edge["first"], edge["second"])
    members, evidence, degree = defaultdict(list), defaultdict(list), Counter()
    for sid in sorted(visible):
        members[sites.root(sid)].append(sid)
    for edge in edges:
        evidence[sites.root(edge["first"])].append(edge)
        degree.update((edge["first"], edge["second"]))
    output = []
    for root, ids in members.items():
        tracks, conflicts = _tracks(ids, evidence[root], visible, scans)
        views = []
        for sid in ids:
            view = {k: visible[sid].get(k) for k in ("source_id", "locator", "captured_at", "date_source", "of_detail")}
            body = visible[sid].get("body_site")
            if isinstance(body, dict):
                body = {k: body.get(k) for k in ("region", "side", "basis", "status")}
            scan = scans[sid]
            spot_count = len(scan["spots"]) if "spots" in scan and not visible[sid].get("spots_error") else None
            views.append(dict(view, body_site=body, examined_pair_count=examined[sid], direct_pair_count=degree[sid],
                              opening_count=len(scan["openings"]), appearance_spot_count=spot_count))
        output.append({"source_ids": ids, "subject": visible[root]["subject"],
                       "detector_sha256": visible[root]["measurement"]["detector_sha256"],
                       "status": "overlap_supported" if len(ids) > 1 else "unlinked",
                       "views": views, "timeline": _timeline(ids, visible), "tracks": tracks,
                       "unmatched_visit_status": "no_matched_detection", "track_conflicts": conflicts})
    return {"sites": output, "direct_pairs": edges, "by_body_site": _by_body_site(output),
            "coverage": {"input_view_count": len(rows), "eligible_view_count": len(visible),
                         "same_subject_detector_pairs": possible, "proposed_pairs": len(proposed),
                         "not_proposed_pairs": possible - len(proposed), "incompatible_proposals": incompatible,
                         "reused_comparisons": reused, "registration_attempts": registered,
                         "registration_failures": dict(failed), "ambiguous_bridge_pairs": ambiguous,
                         "exhaustive_partition_limit": EXHAUSTIVE_LIMIT,
                         "indexed_candidates_per_view": CANDIDATES_PER_VIEW,
                         "postings_per_key": POSTINGS_PER_KEY}}
