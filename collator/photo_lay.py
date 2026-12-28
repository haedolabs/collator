"""Where each view of a site lies in the site's window, settled from many views at once.

A fit between two whole views (photo_fits.py) is one turn, scale, and shift, and rests on marks anywhere in them. A
subject curves and poses differ, so far from its marks such a fit is off, and a way through several of them is off by
more. That is enough to say that two views show one place, and too little to keep the place still from day to day.

So once a site's views are known, each is fitted again to the anchor and to several others near the window alone, from
marks looked for where the way that led to it puts them. The views are then moved, the anchor staying put, until these
fits agree as well as they can. One that disagrees with the rest counts for little, and a view that none of them bears
out stays where it was, unless more of its fits speak against its place than for it: that one is not lined up. The same
fits say how much of the window each view bears out: where a view shows what lies behind the subject, or the subject from
another side, no marks agree with those of other days.

Views that only a way through others leads to are looked at as well (`untied`), and so are those that one or two fits hold
to the rest. Where nothing near the window ties them to the anchor, they are a site of their own. Nothing else here changes which views a site holds.
"""
from __future__ import annotations

import cmath
import hashlib
import json
import math

from extractors import visual
from . import parallel, photo_fits

METHOD = "lay-5"
FIRST, SECOND = 10, 6     # views that each one is fitted to at first, and again from where that puts it
NEAREST = 4               # of the first, those it fits most surely; the others are of other days
CHANCE = -5.0             # the power of ten of agreements as large that chance may give
SCALED = 1.45             # a fit near the window differs from the guess by less than this factor
TURNED = 0.5              # and turned from it by no more than this, in radians
MARKED = 30               # more marks than this add no more weight
LOOSE = (0.15, 0.08, 0.04)  # how far fits may disagree and still count, in sides of the window, step by step
SWEEPS = 60
STILL = 1e-3              # and when the views have stopped moving, in the same
BORNE_OUT = 0.06          # a view is moved when a fit of its own agrees this well with where it ends
MOVED = 0.35              # and it ends no farther than this from where it was
CELLS = 5                 # the window is this many parts across, for how much of it a view bears out
HELD = 3                  # with fewer fits than this between them, two parts of a site are held together thinly
PLENTY = 20               # but one on as many marks as this holds them well enough
SEVERAL = 3               # as long as each part has this many views
LOOKED = 6                # and they are parted only after this many pairs of their views were looked at and bore nothing out
AGAINST = 0.95            # of the looks that part a group from its site, this share must speak against where it lies
TIED = 0.15               # a fit agrees with where two views lie when it is off by no more than this, in the same
SAME_WINDOW = 0.15        # what was settled for one window serves another this near it


def mark_of(anchor, square, fits) -> str:
    """What the settling of a site rests on, as one name."""
    rows = [[view, *(round(v, 4) for v in (*fit["a"], *fit["b"])), fit["basis"] == "person"] for view, fit in sorted(fits.items())]
    return hashlib.sha256(json.dumps([METHOD, photo_fits.METHOD, anchor, [round(v, 4) for v in square], rows]).encode()).hexdigest()[:32]


def near(one, other) -> bool:
    """Whether two windows, [left, top, side], are so alike that what was settled for one holds for the other."""
    side = max(one[2], other[2])
    return (math.hypot(one[0] + one[2] / 2 - other[0] - other[2] / 2, one[1] + one[2] / 2 - other[1] - other[2] / 2) <= SAME_WINDOW * side
            and min(one[2], other[2]) >= side / 1.3)


def by_person(fit) -> bool:
    """Whether a person laid this view on the anchor. One that lies there by way of such a view can still be settled."""
    return fit["basis"] == "person" and fit.get("hops", 1) <= 1


def same(settled, fit, square) -> bool:
    """Whether a settled fit is still about where a view's own fit puts it."""
    middle, side = complex(square[0] + square[2] / 2, square[1] + square[2] / 2), square[2]
    if by_person(fit):
        return False
    a, b = complex(*fit["a"]), complex(*fit["b"])
    c, d = complex(*settled[0]), complex(*settled[1])
    return abs(c * (middle - b) / a + d - middle) <= MOVED * side and 1 / SCALED < abs(c / a) < SCALED and abs(cmath.phase(c / a)) < TURNED


def lay(store, pixels, days, graph, anchor, square, fits, workers=photo_fits.WORKERS, still=()) -> tuple:
    """({view: [a, b]} for the views that lie better than their fits put them, each a pair of complex numbers' parts;
    {view: how much of the window it bears out, from 0 to 1}; the views that more of their fits speak against than for).
    `fits` are the site's, onto the anchor; `days` are the views' days; `graph` is every fit between two views. The views
    that are `still` stay where their fits put them, and nothing is asked of any two of them."""
    middle, side = complex(square[0] + square[2] / 2, square[1] + square[2] / 2), square[2]
    first = {view: photo_fits._numbers(fit)[:2] for view, fit in sorted(fits.items()) if not fit.get("mirror")}
    fixed = {anchor, *still} | {view for view, fit in fits.items() if by_person(fit)}
    if anchor not in first or len(first) < 2:
        return {}, {}, []
    at, asked, links = dict(first), set(), []
    for again in (False, True):
        pairs = {pair for pair in (_again(first, days, asked) if again else _pairs(first, fits, days, graph, anchor)) if not (pair[0] in still and pair[1] in still)}
        asked |= {frozenset(pair) for pair in pairs}
        links += _links(store, pixels, at, sorted(pairs), middle, side, workers)
        at = settle(first, links, fixed, middle, side)
    return ({view: [[a.real, a.imag], [b.real, b.imag]] for view, (a, b) in at.items() if (a, b) != first[view]},
            shown(at, links, days, anchor, square),
            _contradicted(at, _said(at, graph, links, middle, side), fixed))


def _said(at, graph, links, middle, side) -> dict:
    """Whether the fit between two views agrees with where they lie: {(one, other): bool}. A fit made near the window
    says it before one between the whole views."""
    out = {}

    def say(one, two, a, b, on):
        """`on` is a point of the second view."""
        (p, q), (c, d) = at[one], at[two]
        point = (on - b) / a
        spread = 0.25 * side / abs(c)
        gaps = [abs(p * ((z - b) / a) + q - c * z - d) for z in (on, on + spread, on - spread, on + spread * 1j, on - spread * 1j)] if a else [math.inf]
        out[(one, two) if one < two else (two, one)] = abs(point) < math.inf and max(gaps) <= TIED * side

    for one in at:
        for two, fit in graph.get(one, {}).items():
            if one < two and two in at and not fit["mirror"]:
                c, d = at[two]
                say(one, two, complex(*fit["a"]), complex(*fit["b"]), (middle - d) / c)
    for one, two, a, b, *_ in links:
        c, d = at[two]
        say(one, two, a, b, (middle - d) / c)
    return out


def _contradicted(at, said, fixed) -> list:
    """The views that more of their fits speak against than for."""
    much = {view: 0 for view in at}
    for pair, agrees in said.items():
        for view in pair:
            much[view] += 1 if agrees else -1
    return sorted(view for view, more in much.items() if more < 0 and view not in fixed)


def _groups(at, said, anchor) -> tuple:
    """(the views that fits which agree with where they lie tie to the anchor, the others in the groups such fits make)."""
    beside = {view: [] for view in at}
    for (one, two), agrees in said.items():
        if agrees:
            beside[one].append(two)
            beside[two].append(one)
    left, out = set(at), []
    for start in (anchor, *sorted(at)):
        if start not in left:
            continue
        group, todo = {start}, [start]
        while todo:
            more = set(beside[todo.pop()]) - group
            group |= more
            todo += more
        left -= group
        out.append(group)
    return out[0], out[1:]


def _held(ways, start) -> set:
    """The parts that no two fits cut from the first: at least HELD ways that share no fit lead there. `ways` is how many
    fits there are between each two parts: {part: {other: count}}."""
    core = {start}

    def reaches(part) -> bool:
        used = {}
        for _ in range(HELD):
            back, todo, end = {part: None}, [part], None
            while todo and end is None:
                here = todo.pop(0)
                for other, count in ways[here].items():
                    if other in back or used.get((here, other), 0) >= count:
                        continue
                    back[other] = here
                    if other in core:
                        end = other
                        break
                    todo.append(other)
            if end is None:
                return False
            while (before := back[end]) is not None:
                used[before, end], used[end, before] = used.get((before, end), 0) + 1, used.get((end, before), 0) - 1
                end = before
        return True

    while True:
        more = {part for part in ways if part not in core and sum(count for other, count in ways[part].items() if other in core) >= HELD}
        if not more:
            more = next(({part} for part in ways if part not in core and sum(ways[part].values()) >= HELD and reaches(part)), set())
        if not more:
            return core
        core |= more


def _joined_by(pairs, views) -> dict:
    """{view: the first by name of those that these pairs join it to}"""
    head = {view: view for view in sorted(views)}

    def top(view):
        while head[view] != view:
            view = head[view]
        return view

    for one, two in sorted(pairs):
        one, two = sorted((top(one), top(two)))
        head[two] = one
    return {view: top(view) for view in head}


def _thin(said, anchor, graph, among, by_word) -> list:
    """The groups among these views that one or two fits hold to the rest of the site, none of them on many marks.
    Both sides are of several views, for a single one shows nothing about the others."""
    agree = [pair for pair, agrees in said.items() if agrees and among.issuperset(pair)]
    many = [(one, two) for one, two in agree if graph.get(one, {}).get(two, {"points": 0})["points"] >= PLENTY]
    part = _joined_by(many, among)
    ways = {name: {} for name in sorted(set(part.values()))}
    for one, two in sorted(agree):
        one, two = part[one], part[two]
        if one != two:
            ways[one][two] = ways[two][one] = ways[one].get(two, 0) + 1
    left = ways.keys() - _held(ways, part[anchor])
    beside = _joined_by([(one, two) for one in left for two in ways[one] if two in left], left)
    out = []
    for name in sorted(set(beside.values())):
        some = {one for one, head in beside.items() if head == name}
        group = {view for view in among if part[view] in some}
        ties = sum(count for one in some for two, count in ways[one].items() if two not in some)
        if ties < HELD and min(len(group), len(among) - len(group)) >= SEVERAL and not group & by_word:
            out.append(group)
    return out


def _placed(fits) -> dict:
    return {view: photo_fits._numbers(fit)[:2] for view, fit in fits.items() if not fit.get("mirror")}


def loose(graph, anchor, square, fits) -> tuple:
    """(the views of a site tied to its anchor; the groups of two and more that agree among themselves and either no fit of
    theirs ties to it, so that they lie where they do on the strength of a way through other views alone, or only one or two
    do that rest on few marks: one wrong fit would lay all of the group wrong, and agree with where it laid them)."""
    at = _placed(fits)
    if anchor not in at or len(at) < 3:
        return set(at), []
    side, middle = square[2], complex(square[0] + square[2] / 2, square[1] + square[2] / 2)
    said = _said(at, graph, (), middle, side)
    tied, others = _groups(at, said, anchor)
    thin = _thin(said, anchor, graph, tied, {view for view in at if fits[view]["basis"] == "person"})
    return tied.difference(*thin), [*(group for group in others if len(group) > 1), *thin]


def untied(store, pixels, days, graph, anchor, square, fits, workers=photo_fits.WORKERS) -> tuple:
    """`loose`, once the views of such groups were fitted near the window to those that are tied. A group that no such fit
    ties is parted where nearly every look also says that the two pictures differ there: one that found too little to tell,
    or two pictures that are alike, is no evidence against it, and then the group stays."""
    tied, groups = loose(graph, anchor, square, fits)
    if not groups:
        return tied, []
    at = _placed(fits)
    side, middle = square[2], complex(square[0] + square[2] / 2, square[1] + square[2] / 2)
    some = {view for group in groups for view in group}
    pairs = {pair for pair in _pairs(at, fits, days, graph, anchor) | _again(at, days, set()) if some & set(pair)}
    surest = sorted(tied, key=lambda v: (-fits[v]["sure"], v))
    pairs |= {tuple(sorted((view, other))) for view in some for other in surest[:FIRST] if _source(view) != _source(other)}
    told = {}
    links = _links(store, pixels, at, sorted(pairs), middle, side, workers, told)
    before, said = _said(at, graph, (), middle, side), _said(at, graph, links, middle, side)
    tied, others = _groups(at, said, anchor)

    def differs(across) -> bool:
        return sum(said.get(pair) is False or told.get(pair) is False for pair in across) >= max(1, AGAINST * len(across))

    out = []
    for group in _thin(said, anchor, graph, tied, {view for view in at if fits[view]["basis"] == "person"}):
        across = [pair for pair in pairs if (pair[0] in group) != (pair[1] in group) and set(pair) <= tied and not before.get(pair)]
        if len(across) >= LOOKED and not any(said.get(pair) for pair in across) and differs(across):
            out.append(group)
    for group in others:
        if len(group) > 1:
            if differs([pair for pair in pairs if (pair[0] in group) != (pair[1] in group)]):
                out.append(group)
            else:
                tied = tied | group
    return tied.difference(*out), out


def shown(at, links, days, anchor, square) -> dict:
    """How much of the window each view bears out: the share of its parts where marks agree with a view of another day.
    Pictures of one day share their background, so between them it would count as the subject; the anchor's counts, since
    the window was taken from it."""
    parts = {view: set() for view in at}
    for one, two, *_, spots in links:
        if days[one] == days[two] and anchor not in (one, two):
            continue
        c, d = at[two]
        for spot in spots:
            z = c * spot + d
            x, y = int((z.real - square[0]) / square[2] * CELLS // 1), int((z.imag - square[1]) / square[2] * CELLS // 1)
            if 0 <= x < CELLS and 0 <= y < CELLS:
                parts[one].add((x, y))
                parts[two].add((x, y))
    return {view: round(len(some) / CELLS ** 2, 3) for view, some in parts.items()}


def _source(view):
    return view.split("#")[0]


def _pairs(first, fits, days, graph, anchor) -> set:
    """Each view with the anchor, with those it fits most surely, and with the surest of each of several other days."""
    out = set()
    worth = sorted(first, key=lambda v: (-fits[v]["sure"], v))
    for view in first:
        others = sorted((v for v in graph.get(view, ()) if v in first), key=lambda v: (-graph[view][v]["sure"], v))[:NEAREST]
        seen = {days[view]}
        for other in worth:
            if len(others) >= FIRST:
                break
            if days[other] not in seen and other not in others:
                seen.add(days[other])
                others.append(other)
        out |= {tuple(sorted((view, other))) for other in {anchor, *others} if _source(other) != _source(view)}
    return out


def _again(first, days, asked) -> set:
    """Each view with a few more of other days, picked by their names alone, so the same views give the same pairs."""
    out = set()
    for view in first:
        others = [v for v in first if days[v] != days[view] and frozenset((v, view)) not in asked]
        others.sort(key=lambda v: hashlib.sha256("|".join(sorted((v, view))).encode()).digest())
        out |= {tuple(sorted((view, other))) for other in others[:SECOND]}
    return out


def _links(store, pixels, at, pairs, middle, side, workers, told=None) -> list:
    """The fits near the window that chance would seldom give: [(first, second, a, b, middle on the second, spread, marks, their places on the second)].
    In `told`, a dict, each pair is left with whether the look lets the two lie where they do (photo_fits._holds)."""
    glass = store.through_glass()

    def run(group):
        names = sorted({view for pair in group for view in pair})
        place, asked = {view: n for n, view in enumerate(names)}, []
        for one, two in group:
            (a, b), (c, d) = at[one], at[two]
            centre, turn, shift = (middle - d) / c, a / c, (b - d) / c
            asked.append({"of": [place[one], place[two]], "a": [turn.real, turn.imag], "b": [shift.real, shift.imag],
                          "centre": [centre.real, centre.imag], "side": side / abs(c)})
        found = visual.fits_near([store.marks_path(pixels[view]) for view in names], asked, glass=[pixels[view] in glass for view in names], pictures=told is not None)
        if told is not None:
            told.update((pair, photo_fits._holds(row)) for pair, row in zip(group, found))
        out = []
        for (one, two), ask, row in zip(group, asked, found):
            if row and row["log_chance"] <= CHANCE and 1 / SCALED < math.hypot(*row["a"]) / math.hypot(*ask["a"]) < SCALED:
                out.append((one, two, complex(*row["a"]), complex(*row["b"]), complex(*row["middle"]), row["spread"], row["agree"], [complex(x, y) / 1000 for x, y in row["spots"]]))
        return out

    size = photo_fits.FITTED // 2
    return [link for links in parallel.in_order([pairs[n:n + size] for n in range(0, len(pairs), size)], run, workers) for link in links]


def settle(first, links, fixed, middle, side) -> dict:
    """{view: (a, b)}: where the links put each view on the anchor, starting from `first`. The `fixed` stay."""
    around = {}
    for one, two, a, b, on, spread, marks, *_ in links:
        weight, spread = min(marks, MARKED), max(spread, 1e-4)
        around.setdefault(one, []).append((two, a, b, (on - b) / a, spread / abs(a), weight))
        around.setdefault(two, []).append((one, 1 / a, -b / a, on, spread, weight))
    moving = [view for view in sorted(first) if view in around and view not in fixed]
    at = dict(first)
    # Where a view was counts as one mark would.
    held = {view: ((middle - first[view][1]) / first[view][0], 0.2 * side / abs(first[view][0])) for view in moving}

    def off(view, link):
        other, a, b, point, spread, _ = link
        (p, q), (c, d) = at[view], at[other]
        turn, shift = c * a, c * b + d
        return math.sqrt(abs((p - turn) * point + q - shift) ** 2 + (abs(p - turn) * spread) ** 2) / side, turn, turn * point + shift

    for loose in LOOSE:
        for _ in range(SWEEPS):
            most = 0.0
            for view in moving:
                spot, spread = held[view]
                rows = [(1.0, spot, spread, first[view][0], middle)]
                for link in around[view]:
                    gap, turn, lands = off(view, link)
                    rows.append((link[5] / (1 + (gap / loose) ** 2) ** 2, link[3], link[4], turn, lands))
                total = sum(row[0] for row in rows)
                here, there = sum(row[0] * row[1] for row in rows) / total, sum(row[0] * row[4] for row in rows) / total
                cross = wide = wider = 0.0
                for weight, point, spread, turn, lands in rows:
                    p, q = point - here, lands - there
                    cross += weight * (q * p.conjugate() + turn * spread * spread)
                    wide += weight * (abs(p) ** 2 + spread * spread)
                    wider += weight * (abs(q) ** 2 + (abs(turn) * spread) ** 2)
                if not abs(cross) or not wide:
                    continue
                # The size is what each side spans, not the least squares', which would shrink a view with every step.
                a = cross / abs(cross) * math.sqrt(wider / wide)
                b = there - a * here
                before = at[view]
                at[view] = (a, b)
                most = max(most, abs(a * held[view][0] + b - before[0] * held[view][0] - before[1]) / side, abs(a - before[0]) * held[view][1] / side)
            if most < STILL:
                break
    for view in moving:
        a, b = at[view]
        moved = abs(a * held[view][0] + b - middle) / side
        if moved > MOVED or not 1 / SCALED < abs(a / first[view][0]) < SCALED or abs(cmath.phase(a / first[view][0])) > TURNED or min(off(view, link)[0] for link in around[view]) > BORNE_OUT:
            at[view] = first[view]
    return at
