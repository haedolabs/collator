"""Measurements in upright image pixels, with clockwise angles from image right."""

import cmath
import heapq
import itertools
import math
import random
from collections import Counter
from statistics import median


FRAME = "Upright original pixels; x right, y down; angles clockwise from right."
MIN_BAND_DIRECTIONS = 8
TEXTURE_FAMILY = "root-gradient/1"


def _points(items):
    return [complex(item["x"], item["y"]) for item in items]


def _pitch(scan):
    return max(scan["width"] / scan["analysis_width"],
               scan["height"] / scan["analysis_height"])


def _angle(vector):
    degrees = math.degrees(cmath.phase(vector)) % 360
    return 0.0 if degrees == 360 else degrees


def _delta(after, before, period=360):
    return (after - before + period / 2) % period - period / 2


class _Neighbors:
    """Exact k-nearest search; the original index breaks equal-distance ties."""

    def __init__(self, points):
        self.points = points

        def tree(indices, depth):
            if not indices:
                return None
            if depth % 2:
                indices.sort(key=lambda i: points[i].imag)
            else:
                indices.sort(key=lambda i: points[i].real)
            mid = len(indices) // 2
            return (indices[mid], tree(indices[:mid], depth + 1),
                    tree(indices[mid + 1:], depth + 1))

        self.root = tree(list(range(len(points))), 0)

    def nearest(self, point, count, exclude=None):
        heap = []

        def visit(node, depth):
            if node is None:
                return
            i, near, far = node
            offset = point - self.points[i]
            cross = offset.imag if depth % 2 else offset.real
            if cross > 0:
                near, far = far, near
            if i != exclude:
                item = (-abs(offset), -i)
                if len(heap) < count:
                    heapq.heappush(heap, item)
                elif item > heap[0]:
                    heapq.heapreplace(heap, item)
            visit(near, depth + 1)
            if len(heap) < count or abs(cross) <= -heap[0][0]:
                visit(far, depth + 1)

        visit(self.root, 0)
        return sorted((-d, -i) for d, i in heap)


def _directions(openings):
    directions = {}
    multiples = []
    count = 0
    for i, opening in enumerate(openings):
        angles = [s["direction_deg"] for s in opening["shafts"]
                  if s["direction_deg"] is not None]
        count += len(angles)
        if len(angles) >= 2:
            multiples.append({"opening_index": i, "visible_shafts": len(angles)})
        if angles:
            mean = sum(cmath.rect(1, math.radians(a)) for a in angles) / len(angles)
            if abs(mean) >= 0.9:
                directions[i] = _angle(mean)
    return directions, count, multiples


def _band(members, points, nearby, directions, spacing, heading):
    center = sum(points[i] for i in members) / len(members)
    offsets = [points[i] - center for i in members]
    # The principal line has half the phase of the second complex moment.
    line = cmath.rect(1, cmath.phase(sum(z * z for z in offsets)) / 2)
    local = [z * line.conjugate() for z in offsets]
    low, high = min(z.real for z in local), max(z.real for z in local)
    bottom, top = min(z.imag for z in local), max(z.imag for z in local)
    if high - low < max(2.5 * spacing, 2.5 * (top - bottom)):
        return None

    adjacent = {j for i in members for d, j in nearby[i]
                if d <= 2.5 * spacing and j in directions} - members
    sides = [[], []]
    interior = 0
    for j in sorted(adjacent):
        position = (points[j] - center) * line.conjugate()
        if low - spacing / 2 <= position.real <= high + spacing / 2:
            if position.imag < bottom - spacing / 4:
                sides[0].append(j)
            elif position.imag > top + spacing / 4:
                sides[1].append(j)
            else:
                interior += 1
    if interior > len(members) / 3:
        return None
    flank_contrast = []
    for side in sides:
        if len(side) < 2:
            return None
        contrast = [abs(_delta(directions[i], heading)) for i in side]
        if sum(a >= 45 for a in contrast) < 2 * len(side) / 3:
            return None
        flank_contrast.append(median(contrast))
    return {
        "member_indexes": sorted(members), "flank_indexes": sides,
        "flank_median_contrast_deg": flank_contrast, "direction_deg": heading,
        "band_axis_deg": _angle(line) % 180, "length_px": high - low,
        "width_px": top - bottom, "directed_opening_fraction": len(members) / len(directions),
        "reference_frame": FRAME,
    }


def _sweeps(points, nearby, directions, spacing):
    candidates = {}
    for heading in range(0, 360, 15):
        remaining = {i for i, a in directions.items() if abs(_delta(a, heading)) <= 20}
        for seed in sorted(remaining):
            if seed not in remaining:
                continue
            remaining.remove(seed)
            stack = [seed]
            component = {seed}
            while stack:
                for distance, j in nearby[stack.pop()]:
                    if distance <= 1.85 * spacing and j in remaining:
                        remaining.remove(j)
                        component.add(j)
                        stack.append(j)
            members = frozenset(component)
            if len(members) < 4 or members in candidates:
                continue
            direction = _angle(sum(cmath.rect(1, math.radians(directions[i])) for i in members))
            candidates[members] = _band(members, points, nearby, directions, spacing, direction)
    selected = []
    claimed = set()
    for members, band in sorted(candidates.items(), key=lambda pair: (-len(pair[0]), min(pair[0]))):
        if band and not members & claimed:
            selected.append(band)
            claimed.update(members)
    return selected


def summarize(scan):
    """Describe visible opening spacing and locally contrasted directed bands."""
    openings = scan["openings"]
    points = _points(openings)
    tree = _Neighbors(points)
    nearby = [tree.nearest(p, 12, i) for i, p in enumerate(points)]
    distances = [n[0][0] for n in nearby if n]
    typical = median(distances) if distances else None
    pitch = _pitch(scan)
    rows = []
    for i, neighbors in enumerate(nearby):
        row = {"index": i, "neighbor_index": None, "distance_px": None,
               "edge_limited": True, "local_median_px": None, "irregularity": None}
        if neighbors:
            distance, j = neighbors[0]
            p = points[i]
            edge = min(p.real, p.imag, scan["width"] - 1 - p.real, scan["height"] - 1 - p.imag)
            row.update(neighbor_index=j, distance_px=distance, edge_limited=edge <= distance)
            baseline = [nearby[k][0][0] for _, k in neighbors]
            if len(baseline) >= 4:
                local = median(baseline)
                mad = median(abs(d - local) for d in baseline)
                row["local_median_px"] = local
                if edge > distance and abs(distance - local) > max(3 * 1.4826 * mad, 2 * pitch):
                    row["irregularity"] = "wider" if distance > local else "closer"
        rows.append(row)
    directions, directed_count, multiples = _directions(openings)
    mean = sum(cmath.rect(1, math.radians(a)) for a in directions.values()) / max(1, len(directions))
    heading = _angle(mean) if abs(mean) > 1e-9 else None
    field = "insufficient"
    if len(directions) >= 4:
        uniform = heading is not None and all(abs(_delta(a, heading)) <= 20 for a in directions.values())
        field = "uniform" if uniform else "mixed"
    bands_assessable = bool(typical) and len(directions) >= MIN_BAND_DIRECTIONS
    return {"opening_count": len(points), "shaft_count": sum(len(o["shafts"]) for o in openings), "directed_shaft_count": directed_count,
            "directed_consensus_opening_count": len(directions), "multiple_shaft_candidates": multiples, "reference_frame": FRAME,
            "direction_field": {"status": field, "mean_direction_deg": heading, "resultant": abs(mean)},
            "analysis_pixel_px": pitch, "spacing": {"median_px": typical, "per_opening": rows},
            "band_search_possible": bands_assessable, "sweeps": _sweeps(points, nearby, directions, typical) if bands_assessable else []}


def _descriptor_pairs(before, after, *, ratio=0.75, limit=math.inf):
    """Mutual two-neighbor ratio test in native descriptor units."""
    try:
        import numpy  # optional: the same pairs, found faster
    except ImportError:
        best_b, best_a = _nearest_two(before, after)
    else:
        best_b, best_a = _nearest_two_matrix(numpy, before, after)
    pairs = []
    for i, (d, second, j) in enumerate(best_b):
        if not math.isfinite(second) or not d < min(limit, ratio * second):
            continue
        d, second, reverse = best_a[j]
        if reverse == i and math.isfinite(second) and d < min(limit, ratio * second):
            pairs.append((i, j))
    return pairs


def _nearest_two(before, after):
    """For each descriptor, the nearest of the other view's (the first one on a tie), its distance, and the next distance."""
    best_b = [[math.inf, math.inf, None] for _ in before]
    best_a = [[math.inf, math.inf, None] for _ in after]

    def update(row, distance, index):
        if distance < row[0]:
            row[:] = distance, row[0], index
        elif distance < row[1]:
            row[1] = distance

    for i, b in enumerate(before):
        desc = b["descriptor"]
        for j, a in enumerate(after):
            other = a["descriptor"]
            if desc and len(desc) == len(other):
                distance = math.dist(desc, other)
                update(best_b[i], distance, j)
                update(best_a[j], distance, i)
    return best_b, best_a


NEAR = 4  # candidates kept from the matrix for each descriptor, then measured exactly


def _nearest_two_matrix(np, before, after):
    """What `_nearest_two` returns, with candidates taken from one matrix of squared distances.

    The matrix's rounding can reorder close distances, so each descriptor's few nearest candidates are measured
    again with `math.dist`, and a descriptor whose next candidate is not clearly farther than its second nearest is
    measured against every descriptor, as `_nearest_two` does."""
    best_b = [[math.inf, math.inf, None] for _ in before]
    best_a = [[math.inf, math.inf, None] for _ in after]

    def groups(marks):
        by = {}
        for i, mark in enumerate(marks):
            if mark["descriptor"]:
                by.setdefault(len(mark["descriptor"]), []).append(i)
        return {n: (index, np.array([marks[i]["descriptor"] for i in index], dtype=np.float64)) for n, index in by.items()}

    ours, theirs = groups(before), groups(after)
    for n in ours.keys() & theirs.keys():
        (b_index, b), (a_index, a) = ours[n], theirs[n]
        b_norm, a_norm = (b * b).sum(1), (a * a).sum(1)
        squared = b_norm[:, None] + a_norm[None, :] - 2.0 * (b @ a.T)
        for rows, cols, matrix, norms, other_norms, mine, pool, best in (
                (b_index, a_index, squared, b_norm, a_norm, before, after, best_b),
                (a_index, b_index, squared.T, a_norm, b_norm, after, before, best_a)):
            width = matrix.shape[1]
            near = min(NEAR, width)
            if near < width:
                candidates = np.argpartition(matrix, near - 1, axis=1)[:, :near]
                beyond = np.partition(matrix, near, axis=1)[:, near]
            else:
                candidates = np.broadcast_to(np.arange(width), (matrix.shape[0], width))
                beyond = None
            slack = 1e-9 * (norms + other_norms.max())
            for r, i in enumerate(rows):
                desc = mine[i]["descriptor"]
                found = sorted((math.dist(desc, pool[cols[c]]["descriptor"]), cols[c]) for c in candidates[r].tolist())
                second = found[1][0] if len(found) > 1 else math.inf
                if beyond is not None and not beyond[r] - slack[r] > second * second:
                    found = sorted((math.dist(desc, pool[j]["descriptor"]), j) for j in cols)
                    second = found[1][0]
                best[i] = [found[0][0], second, found[0][1]]
    return best_b, best_a


def _fit(src, dst):
    x, y = sum(src) / len(src), sum(dst) / len(dst)
    variance = sum(abs(p - x) ** 2 for p in src)
    if not variance:
        return None
    factor = sum((p - x).conjugate() * (q - y) for p, q in zip(src, dst)) / variance
    if abs(factor) < 1e-9:
        return None
    return factor, y - factor * x


def _fit_affine(src, dst):
    center, target = sum(src) / len(src), sum(dst) / len(dst)
    offsets = [p - center for p in src]
    xx = sum(p.real ** 2 for p in offsets)
    yy = sum(p.imag ** 2 for p in offsets)
    xy = sum(p.real * p.imag for p in offsets)
    determinant = xx * yy - xy ** 2
    if determinant <= 0.006 * (xx + yy) ** 2:
        return None
    xq = sum(p.real * (q - target) for p, q in zip(offsets, dst))
    yq = sum(p.imag * (q - target) for p, q in zip(offsets, dst))
    x, y = (yy * xq - xy * yq) / determinant, (xx * yq - xy * xq) / determinant
    factor, skew = (x - 1j * y) / 2, (x + 1j * y) / 2
    if not abs(skew) < 0.20 * abs(factor):
        return None
    return factor, target - factor * center - skew * center.conjugate(), skew


def _predict(warp, point):
    factor, offset, skew = warp
    return factor * point + skew * point.conjugate() + offset


def _unwarp(warp, point):
    factor, offset, skew = warp
    delta = point - offset
    return (factor.conjugate() * delta - skew * delta.conjugate()) / (abs(factor) ** 2 - abs(skew) ** 2)


def _consensus(src, dst, bp, ap, ceiling, *, overview=False):
    count = len(src)
    if count < 6:
        return []
    if count <= 28:
        seeds = itertools.combinations(range(count), 2)
    else:
        rng = random.Random(0)
        seeds = (rng.sample(range(count), 2) for _ in range(1024 if overview else 384))
    best = []
    best_error = math.inf
    for i, j in seeds:
        if abs(src[i] - src[j]) <= 4 * bp:
            continue
        factor = (dst[j] - dst[i]) / (src[j] - src[i])
        offset = dst[i] - factor * src[i]
        tolerance = ceiling if overview else min(ceiling, 2 * (ap + abs(factor) * bp))
        if abs(factor) * abs(src[i] - src[j]) <= 4 * ap:
            continue
        if overview and not 0.25 <= abs(factor) / (ap / bp) <= 4:
            continue
        errors = [abs(factor * p + offset - q) for p, q in zip(src, dst)]
        support = [k for k, d in enumerate(errors) if d <= tolerance]
        error = sum(errors[k] for k in support)
        if (len(support), -error) > (len(best), -best_error):
            best, best_error = support, error
    return best


def _cross(u, v):
    return (u.conjugate() * v).imag


def _hull(points):
    ordered = sorted(set(points), key=lambda p: (p.real, p.imag))

    def half(sequence):
        result = []
        for p in sequence:
            while len(result) >= 2 and _cross(result[-1] - result[-2], p - result[-1]) <= 0:
                result.pop()
            result.append(p)
        return result[:-1]

    return half(ordered) + half(reversed(ordered))


def _edges(hull):
    return zip(hull, hull[1:] + hull[:1])


def _inside(hull, point):
    return all(_cross(q - p, point - p) >= -1e-7 for p, q in _edges(hull))


def _fraction(hull, scan):
    return sum(_cross(p, q) for p, q in _edges(hull)) / (2 * scan["width"] * scan["height"])


def _no(reason):
    return {"status": "not_comparable", "reason": reason}


def _registration(before, after):
    first, second = before["landmarks"], after["landmarks"]
    if max(len(first), len(second)) > 512:
        return _no("Landmark count exceeds the descriptor search limit.")
    first_indices = [i for i, mark in enumerate(first) if not mark.get("family")]
    second_indices = [i for i, mark in enumerate(second) if not mark.get("family")]
    first = [first[i] for i in first_indices]
    second = [second[i] for i in second_indices]
    if min(len(first), len(second)) < 6:
        return _no("Fewer than six landmarks in one or both images.")
    b, a = _points(first), _points(second)
    counts_b, counts_a = Counter(b), Counter(a)
    pairs = [(i, j) for i, j in _descriptor_pairs(first, second)
             if counts_b[b[i]] == counts_a[a[j]] == 1]
    src = [b[i] for i, _ in pairs]
    dst = [a[j] for _, j in pairs]
    bp, ap = _pitch(before), _pitch(after)
    ceiling = 0.01 * math.hypot(after["width"], after["height"])
    keep = _consensus(src, dst, bp, ap, ceiling)
    if len(keep) < max(6, 0.6 * len(pairs)):
        return _no("Distinct landmark descriptors do not support one alignment.")
    others = sorted(set(range(len(pairs))) - set(keep))
    if len(others) >= max(6, len(keep) * 0.4):
        alternate = _consensus([src[i] for i in others], [dst[i] for i in others],
                               bp, ap, ceiling)
        if len(alternate) >= max(6, len(keep) * 0.4):
            return _no("A second landmark alignment has substantial support.")
    src, dst = [src[k] for k in keep], [dst[k] for k in keep]
    hulls = [_hull(src), _hull(dst)]
    coverage = [_fraction(h, s) for h, s in zip(hulls, (before, after))]
    if min(coverage) < 0.08:
        return _no("Landmarks cover too little two-dimensional area.")
    for points, hull, scan in zip((src, dst), hulls, (before, after)):
        for vertex in hull:
            if _fraction(_hull([p for p in points if p != vertex]), scan) < 0.04:
                return _no("Area coverage depends on a single landmark.")
    transform = _fit(src, dst)
    if transform is None:
        return _no("The landmark fit is degenerate.")
    factor, offset = transform
    tolerance = min(ceiling, 2 * (ap + abs(factor) * bp))
    errors = []
    for i in range(len(src)):
        held_out = _fit(src[:i] + src[i + 1:], dst[:i] + dst[i + 1:])
        if held_out is None:
            return _no("The landmark fit depends on a single point.")
        f, t = held_out
        errors.append(abs(f * src[i] + t - dst[i]))
    if max(errors) > tolerance:
        return _no("Omitted landmarks cannot be predicted within alignment tolerance.")
    fit = {"scale": abs(factor), "roll_deg": _delta(_angle(factor), 0),
           "translation_after_px": [offset.real, offset.imag],
           "descriptor_pair_count": len(pairs),
           "landmark_pairs": [[first_indices[pairs[k][0]], second_indices[pairs[k][1]]] for k in keep],
           "before_hull_fraction": coverage[0], "after_hull_fraction": coverage[1],
           "max_held_out_error_after_px": max(errors)}
    return factor, offset, hulls, fit


def _block(point, scan):
    return (int(point.real * 4 / scan["width"]), int(point.imag * 4 / scan["height"]))


def _affine_consensus(src, dst, nominal, tolerance):
    if len(src) < 5:
        return []
    if len(src) <= 22:
        seeds = itertools.combinations(range(len(src)), 3)
    else:
        rng = random.Random(0)
        seeds = (rng.sample(range(len(src)), 3) for _ in range(1200))
    best, rank = [], (0, -math.inf)
    for seed in seeds:
        warp = _fit_affine([src[i] for i in seed], [dst[i] for i in seed])
        if warp is None or not 0.33 <= abs(warp[0]) / nominal <= 3:
            continue
        errors = [abs(_predict(warp, p) - q) for p, q in zip(src, dst)]
        support = [i for i, error in enumerate(errors) if error <= tolerance]
        candidate = len(support), -sum(errors[i] for i in support)
        if candidate > rank:
            best, rank = support, candidate
    return best


def _check_texture_support(before, after, src, dst, tolerance, affine):
    hulls = [_hull(src), _hull(dst)]
    coverage = [_fraction(h, s) for h, s in zip(hulls, (before, after))]
    if min(coverage) < 0.08:
        return _no("Texture patches cover too little two-dimensional area.")

    def fit(left, right):
        if affine:
            return _fit_affine(left, right)
        result = _fit(left, right)
        return (*result, 0j) if result else None

    transform = fit(src, dst)
    if transform is None:
        return _no("The texture fit is degenerate.")
    errors = []
    # Test whole spatial blocks, so several nearby keypoints cannot verify one another.
    for points, scan in ((src, before), (dst, after)):
        blocks = [_block(point, scan) for point in points]
        if len(set(blocks)) < 5:
            return _no("Texture support is concentrated in too few independent parts of the view.")
        for block in sorted(set(blocks)):
            training = [i for i, key in enumerate(blocks) if block != key]
            left, right = [src[i] for i in training], [dst[i] for i in training]
            if min(_fraction(_hull(left), before), _fraction(_hull(right), after)) < 0.04:
                return _no("Area coverage depends on a single texture block.")
            held_out = fit(left, right)
            if held_out is None:
                return _no("The texture fit depends on a single block.")
            errors.extend(abs(_predict(held_out, p) - q) for p, q, key in zip(src, dst, blocks) if key == block)
    if max(errors) > tolerance:
        return _no("Omitted texture blocks cannot be predicted within alignment tolerance.")
    return transform, hulls, coverage, max(errors)


def _guided_texture(first, second, src, dst, seeds, warp, tolerance):
    """Seek more independent patches near predictions from the already distinct matches."""
    occupied_b, occupied_a = map(set, zip(*seeds))
    search = _Neighbors(dst)
    forward, reverse = {}, {}
    for i, point in enumerate(src):
        if i in occupied_b:
            continue
        projected = _predict(warp, point)
        for error, j in search.nearest(projected, 6):
            if j in occupied_a or error > tolerance:
                continue
            distance = math.dist(first[i]["descriptor"], second[j]["descriptor"])
            forward.setdefault(i, []).append((distance, j))
            reverse.setdefault(j, []).append((distance, i))

    def distinct(options):
        ranked = sorted(options)
        distance, index = ranked[0]
        if distance < .43 and (len(ranked) == 1 or distance < .82 * ranked[1][0]):
            return index
        return None

    return [(i, j) for i, options in forward.items()
            if (j := distinct(options)) is not None and distinct(reverse[j]) == i]


def _texture_registration(before, after, indices):
    first, second = ([scan["landmarks"][i] for i in group]
                     for scan, group in zip((before, after), indices))
    b, a = _points(first), _points(second)
    matches = _descriptor_pairs(first, second, ratio=0.82, limit=0.53)
    counts_b, counts_a = Counter(b), Counter(a)
    pairs = [(i, j) for i, j in matches if counts_b[b[i]] == counts_a[a[j]] == 1]
    src, dst = [b[i] for i, _ in pairs], [a[j] for _, j in pairs]
    bp, ap = _pitch(before), _pitch(after)
    tolerance = math.hypot(after["width"], after["height"]) * 0.007
    result = _no("Distinct texture patches do not support one alignment.")
    for affine in (False, True):
        def consensus(left, right):
            if affine:
                return _affine_consensus(left, right, ap / bp, tolerance)
            return _consensus(left, right, bp, ap, tolerance, overview=True)

        keep = consensus(src, dst)
        if len(keep) < max(5 + affine, 0.25 * len(pairs)):
            continue
        others = sorted(set(range(len(pairs))) - set(keep))
        alternate = consensus([src[i] for i in others], [dst[i] for i in others])
        if len(alternate) >= max(6, 0.55 * len(keep)):
            return _no("A second texture alignment has substantial support.")
        seeds = [pairs[i] for i in keep]
        trial_b, trial_a = [b[i] for i, _ in seeds], [a[j] for _, j in seeds]
        if affine:
            guess = _fit_affine(trial_b, trial_a)
        else:
            initial = _fit(trial_b, trial_a)
            guess = (*initial, 0j) if initial else None
        if guess is None:
            continue
        extended = seeds + _guided_texture(first, second, b, a, seeds, guess, tolerance)
        for controls in (extended, seeds):
            if len(controls) < 8:
                continue
            support = _check_texture_support(before, after, [b[i] for i, _ in controls], [a[j] for _, j in controls],
                                             tolerance, affine)
            if not isinstance(support, dict):
                break
            result = support
        else:
            continue
        (factor, offset, skew), hulls, coverage, error = support
        fit = {"method": TEXTURE_FAMILY, "scale": abs(factor), "roll_deg": _delta(_angle(factor), 0),
               "translation_after_px": [offset.real, offset.imag], "descriptor_pair_count": len(pairs),
               "landmark_pairs": [[indices[0][i], indices[1][j]] for i, j in controls],
               "unguided_control_count": len(seeds),
               "before_hull_fraction": coverage[0], "after_hull_fraction": coverage[1],
               "max_held_out_error_after_px": error}
        if affine:
            fit["affine_skew"] = [skew.real, skew.imag]
        return factor, offset, hulls, fit
    return result


def _opening_pairs(src, dst, hulls, factor, offset, noise, motion_limit, allow_single=False, skew=0j):
    warp = factor, offset, skew
    predicted = [_predict(warp, p) for p in src]
    indexes = [_Neighbors(predicted), _Neighbors(dst)]
    supported_b = {i for i, p in enumerate(src)
                   if _inside(hulls[0], p) and _inside(hulls[1], predicted[i])}
    supported_a = {j for j, q in enumerate(dst)
                   if _inside(hulls[1], q) and _inside(hulls[0], _unwarp(warp, q))}
    result = {}
    for i in sorted(supported_b):
        forward = indexes[1].nearest(predicted[i], 2)
        if not forward or (not allow_single and len(forward) < 2):
            continue
        distance, j = forward[0]
        if j not in supported_a or distance > motion_limit:
            continue
        reverse = indexes[0].nearest(dst[j], 2)
        if not reverse or reverse[0][1] != i or (not allow_single and len(reverse) < 2):
            continue
        if min(len(reverse), len(forward)) == 1 and distance > 2 * noise:
            continue
        separation = min((d for d, _ in forward[1:] + reverse[1:]), default=math.inf)
        if distance + noise >= separation / 2:
            continue
        result[i] = j
    return result, len(supported_b), len(supported_a)


def _shaft_change(before, after, roll):
    if len(before) != 1 or len(after) != 1:
        return None
    b, a = before[0], after[0]
    axis = _delta(a["axis_deg"] - roll, b["axis_deg"], 180)
    direction = None
    if b["direction_deg"] is not None and a["direction_deg"] is not None:
        direction = _delta(a["direction_deg"] - roll, b["direction_deg"])
    return {"axis_delta_deg": axis, "direction_delta_deg": direction}


def _registered_openings(before, after, registration, allow_single=False):
    factor, offset, hulls, fit = registration
    b, a = before["openings"], after["openings"]
    src, dst = _points(b), _points(a)
    pitch = _pitch(after) + abs(factor) * _pitch(before)
    noise = pitch + fit["max_held_out_error_after_px"]
    # In sparse areas a distant detection can be the only neighbor in both images.
    motion_limit = max(2 * noise, 0.025 * min(after["width"], after["height"]))
    pairs, supported_b, supported_a = _opening_pairs(src, dst, hulls, factor, offset, noise,
                                                      motion_limit, allow_single, complex(*fit.get("affine_skew", (0, 0))))
    return pairs, supported_b, supported_a, noise, motion_limit


def align_views(first, second):
    """A landmark-supported overlap does not require either view to contain openings."""
    registration = _registration(first, second)
    if isinstance(registration, dict):
        textures = [[i for i, mark in enumerate(scan["landmarks"]) if mark.get("family") == TEXTURE_FAMILY]
                    for scan in (first, second)]
        if max(len(first["landmarks"]), len(second["landmarks"])) <= 512 and min(map(len, textures)) >= 8:
            registration = _texture_registration(first, second, textures)
    if isinstance(registration, dict):
        return registration
    pairs, _, _, _, _ = _registered_openings(first, second, registration, allow_single=True)
    return {"status": "aligned", "alignment": registration[3],
            "opening_pairs": [[i, j] for i, j in pairs.items()]}


def spot_box_px(scan, spot):
    x, y, w, h = spot["box"]
    return x * scan["width"], y * scan["height"], w * scan["width"], h * scan["height"]


def match_spots(first, second, fit):
    """Match box centers; both places must lie inside support independent of the boxes."""
    boxes = [[spot_box_px(scan, s) for s in scan.get("spots", [])] for scan in (first, second)]
    if not all(boxes):
        return []
    src, dst = [[complex(x + w / 2, y + h / 2) for x, y, w, h in view] for view in boxes]
    marks = [_points(scan["landmarks"]) for scan in (first, second)]
    b, a = zip(*[(marks[0][i], marks[1][j]) for i, j in fit["landmark_pairs"]])
    factor = cmath.rect(fit["scale"], math.radians(fit["roll_deg"]))
    offset = complex(*fit["translation_after_px"])
    skew = complex(*fit.get("affine_skew", (0, 0)))
    warp = factor, offset, skew
    noise = _pitch(second) + abs(factor) * _pitch(first) + fit["max_held_out_error_after_px"]
    pairs, _, _ = _opening_pairs(src, dst, [_hull(b), _hull(a)], factor, offset, noise,
                                  2 * noise, allow_single=True, skew=skew)

    def outside(point, box, pad):
        x, y, w, h = box
        return not (x - pad <= point.real <= x + w + pad and y - pad <= point.imag <= y + h + pad)

    result = []
    for i, j in pairs.items():
        independent = [(p, q) for p, q in zip(b, a)
                       if outside(p, boxes[0][i], noise / abs(factor)) and outside(q, boxes[1][j], noise)]
        if len(independent) < len(b):
            if len(independent) < 4:
                continue
            left, right = zip(*independent)
            bh, ah = _hull(left), _hull(right)
            if min(_fraction(bh, first), _fraction(ah, second)) < 0.04:
                continue
            if not _inside(bh, src[i]) or not _inside(ah, dst[j]):
                continue
            held_out = _fit_affine(left, right) if "affine_skew" in fit else _fit(left, right)
            if held_out is None:
                continue
            held_out = held_out if len(held_out) == 3 else (*held_out, 0j)
            estimate = _predict(held_out, src[i])
            if abs(estimate - dst[j]) > 2 * noise or abs(estimate - _predict(warp, src[i])) > noise:
                continue
        result.append([i, j])
    return result


def compare(before, after):
    """Register independent landmarks, then measure mutually isolated opening pairs."""
    registration = _registration(before, after)
    if isinstance(registration, dict):
        return registration
    factor, offset, _, fit = registration
    b, a = before["openings"], after["openings"]
    src, dst = _points(b), _points(a)
    pairs, supported_b, supported_a, noise, motion_limit = _registered_openings(before, after, registration)
    if len(pairs) < max(3, 0.5 * max(supported_b, supported_a)):
        return _no("Too few mutually isolated opening matches inside the landmark support.")

    rows, neighbors = [], []
    tree = _Neighbors(src)
    edges = set()
    axis_count = direction_count = opposed_count = 0
    for i, j in pairs.items():
        residual = (dst[j] - offset) / factor - src[i]
        shaft = _shaft_change(b[i]["shafts"], a[j]["shafts"], fit["roll_deg"])
        if shaft is not None:
            axis_count += 1
            direction = shaft["direction_delta_deg"]
            if direction is not None:
                direction_count += 1
                opposed_count += abs(direction) > 90 + 1e-9
        rows.append({"before_index": i, "after_index": j, "dx_before_px": residual.real,
                     "dy_before_px": residual.imag, "distance_before_px": abs(residual),
                     "before_shaft_count": len(b[i]["shafts"]),
                     "after_shaft_count": len(a[j]["shafts"]), "shaft": shaft})
        for _, other in tree.nearest(src[i], 4, i):
            if other in pairs:
                edges.add(tuple(sorted((i, other))))
    for i, k in sorted(edges):
        j, m = pairs[i], pairs[k]
        initial = abs(src[i] - src[k])
        final = abs(dst[j] - dst[m]) / abs(factor)
        neighbors.append({"before_indexes": [i, k], "after_indexes": [j, m],
                          "before_px": initial, "after_in_before_px": final,
                          "delta_before_px": final - initial})
    return {
        "status": "compared", "reference_frame": FRAME, "alignment": fit,
        "matched_opening_count": len(rows), "before_supported_count": supported_b,
        "after_supported_count": supported_a, "before_unmatched_count": len(b) - len(rows),
        "after_unmatched_count": len(a) - len(rows), "axis_comparison_count": axis_count,
        "direction_comparison_count": direction_count, "opposed_direction_count": opposed_count,
        "openings": rows, "neighbors": neighbors,
        "precision": {"before_analysis_pixel_px": _pitch(before),
                      "after_analysis_pixel_px": _pitch(after),
                      "sampling_and_fit_allowance_before_px": noise / abs(factor),
                      "opening_match_limit_before_px": motion_limit / abs(factor),
                      "angle_precision_deg": None},
    }
