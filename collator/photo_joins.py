"""Sites that are one place, and single views that show a site's place, where many pairs of views say so together.

A site gathers what its anchor's fits reach (photo_sites.py). A place seen on another day, from another distance, or by
another part of it can so become two sites, with no fit sure enough, or too many of them, on the way from one to the
other. What one pair of views leaves open, many settle: every fit between a view of one site and a view of the other,
sure or not, says how the one site's anchor lies over the other's, and so does every view that both sites hold. Fits of
two places scatter; fits of one place agree.

Where enough of them agree, the best views of the two sites are fitted once more near the part both show, with marks
looked for where that way puts them (visual.fits_near). A bridge is kept only when several of these fits, of different
photos on each side, are each more than chance would give and lead to one and the same way. It carries one view onto
another as a fit does. With it are kept fits of each view that a join would bring with those already there, which say
whether it lies where the bridge puts it.

All of these are readings in the workspace's cache, made again for the sites that changed. What they amount to is
worked out each time from the fits between views the reader is shown (`summed`). A single view is then brought to its
site; two sites are offered to a person as one place, and laid by the bridge when the person says so (photo_sites.py).
"""
from __future__ import annotations

import hashlib
import json
import math

from extractors import visual
from . import parallel, photo_fits
from .photo_fits import back, carry, chain

METHOD = "join-5"
CLAIMED, HINTED = 1.0, 0.4   # what a fit that stands by itself says of the way between two sites, and one that does not
HINT = -4.0                  # the power of ten of agreements as large that chance may give in one that does not
KNOWN = 0.5                  # a view speaks for its site when its own fit there is this sure
SPOKEN = 80                  # the strongest ways between two sites that are compared
TOGETHER = 0.25              # ways are one when they put the part both show this near, in its sides
NEARER = 0.12                # and the fits near it, when they put it this near
GUESSES = 2                  # ways that are tried between two sites
ROUNDS = 2                   # and once more by way of a third that both lie on
ASKED = 6                    # views of each site that are fitted near the part
SHOWS = 0.6                  # each shows this much of it
CHANCE = -5.0                # the power of ten of agreements as large that chance may give in a fit near the part
SCALED = 1.45                # and it differs from the way tried by less than this factor
PAIRS, SOURCES = 3, 2        # a bridge rests on this many pairs of photos or clips, with this many on each side
CHECKED = 6                  # pairs of a bridge's views that are fitted near each quarter of the part
BEARING, BY = 10, 5          # views already there that each view a join would bring is fitted to, and views that come with it
BESIDE, WITHIN = 0.1, -0.1   # a view may be brought where the window's middle is this far beside the quarters where they
                             # agree, in sides of the part; two sites are joined only where it is this far within
MOST = 0.6                   # and on this share of the fits found near the part
AMID = 0.1                   # the marks that bear a view out reach this far past the window's middle, in its sides
STRENGTH, ALIKE = 20.0, 0.15  # it joins what it leads to when its fits together are this far past chance, in powers of ten
                             # counted from FREE, and the pictures agree this much in their middle detail there
FREE = -4.0
OWN_MARKS = 24               # fewer marks than this at the same places in both pictures are the instrument's own
COPY_MARKS, COPY = 100, 0.95  # as many marks as this in pictures as alike, with no two dates: copies of one, which say nothing new
PART = 0.35                  # the windows of two sites share this much of what they show together
INSIDE, SIZE = 0.6, 0.4      # or this much of the smaller, which is no smaller than this beside the other
ONE = {"a": [1.0, 0.0], "b": [0.0, 0.0], "mirror": False, "turn": 0.0, "scale": 1.0}


def mark_of(sites, views):
    """What the bridges rest on, as one name, or None where there is nothing to ask: no site, or one with every view."""
    if not sites or (len(sites) == 1 and views.keys() <= sites[0]["reached"].keys()):
        return None
    names = sorted(_name({**site, "alone": False}, views) for site in sites)
    return METHOD + ":" + hashlib.sha256(json.dumps([photo_fits.METHOD, names, of_views(views)]).encode()).hexdigest()[:32]


def of_views(views) -> list:
    return sorted({row["pixels"] for row in views.values()})


def on_file(kept, name, views, closed) -> list:
    """The bridges worked out for these sites, or until they are, the last ones worked out for others. A reader some
    views are `closed` to is given none that such a view had a part in. `kept` is photo_fits.Kept.ways()."""
    if name not in kept:
        shown = set(of_views(views))
        name = next((mark for mark, (of, _) in kept.items() if mark.startswith(METHOD + ":") and (not closed or shown.issuperset(json.loads(of)))), None)
    if name is None:
        return []
    at = {row["pixels"]: view for view, row in reversed(list(views.items()))}
    return [bridge for row in json.loads(kept[name][1]) if (bridge := renamed(row, at))["first"] and bridge["second"]]


def joins(bridge) -> bool:
    """Whether a bridge is enough to say that what it leads to is one place."""
    return bridge["strength"] >= STRENGTH and bridge["alike"] >= ALIKE


def gap(one, other, part) -> float:
    """How far apart two ways onto one view put a part of it, [left, top, side], in sides of the part."""
    x, y, side = part
    most, away = 0.0, back(other)
    for point in ((x, y), (x + side, y), (x, y + side), (x + side, y + side)):
        u, v = carry(one, carry(away, point))
        most = max(most, math.hypot(u - point[0], v - point[1]))
    return most / side


def laid(fit, square) -> list:
    """Where a square lands, as the upright square of its size around its middle."""
    left, top, side = square
    x, y = carry(fit, (left + side / 2, top + side / 2))
    side *= fit["scale"]
    return [x - side / 2, y - side / 2, side]


def shared(one, other) -> list:
    """The upright square around what two squares have in common."""
    low, high = [max(one[k], other[k]) for k in (0, 1)], [min(one[k] + one[2], other[k] + other[2]) for k in (0, 1)]
    side = max(high[0] - low[0], high[1] - low[1])
    return [(low[0] + high[0] - side) / 2, (low[1] + high[1] - side) / 2, side]


def common(one, other) -> float:
    across = min(one[0] + one[2], other[0] + other[2]) - max(one[0], other[0])
    down = min(one[1] + one[2], other[1] + other[2]) - max(one[1], other[1])
    return max(0.0, across) * max(0.0, down)


def one_part(one, other) -> bool:
    """Whether two windows on one view show one part of it."""
    both, small, large = common(one, other), min(one[2], other[2]), max(one[2], other[2])
    return both >= PART * (small ** 2 + large ** 2 - both) or (both >= INSIDE * small ** 2 and small >= SIZE * large)


def _ways(sites, rows, views) -> dict:
    """What every fit, and every view held twice, says of the way between two sites: {(n, m): [(weight, the way from site
    n's anchor onto site m's, (source, source), the views that say it)]}. A view in no site stands as a site of its own at the end of `sites`."""
    member, at, out = {}, {}, {}
    for view, row in views.items():
        at.setdefault(row["pixels"], []).append(view)
    for n, site in enumerate(sites):
        for view, fit in site["reached"].items():
            if fit["sure"] >= KNOWN and not fit["mirror"]:
                member.setdefault(view, []).append((n, fit))

    def say(n, m, weight, way, sources, said):
        if sites[n]["alone"] and sites[m]["alone"]:
            return
        if n > m:
            n, m, way, sources = m, n, back(way), sources[::-1]
        out.setdefault((n, m), []).append((weight, way, sources, said))

    for view, homes in member.items():
        for k, (n, fit) in enumerate(homes):
            for m, other in homes[:k]:
                say(n, m, CLAIMED * fit["sure"] * other["sure"], chain(back(fit), other), (views[view]["source"],) * 2, (view,))
    for (a, b), row in rows.items():
        if row["log_chance"] > HINT or row["mirror"]:
            continue
        fit = photo_fits._shaped(complex(*row["a"]), complex(*row["b"]), False)
        for first in at.get(a, ()):
            for second in at.get(b, ()):
                if first not in member or second not in member or _apart(views[first], views[second]):
                    continue
                weight = None
                for n, one in member[first]:
                    for m, two in member[second]:
                        if n == m or _group(sites[n], views) != _group(sites[m], views):
                            continue
                        if weight is None:
                            weight = CLAIMED if photo_fits.claim(row) else HINTED
                        say(n, m, weight, chain(chain(back(one), fit), two), (views[first]["source"], views[second]["source"]), (first, second))
    return out


def _apart(one, two) -> bool:
    return one["source"] == two["source"] or bool(one.get("nobody") or two.get("nobody"))


def _undated(one, two) -> bool:
    """Whether nothing says that two pictures were taken at two times."""
    return not one["when"] or not two["when"] or one["when"] == two["when"]


def _group(site, views) -> tuple:
    row = views[site["anchor"]]
    return row["map"], row["subject"], row["group"]


def _part(one, two, way):
    """The part of the second site's anchor that both sites show, by a way from the first onto it, or None."""
    if two["alone"]:
        return laid(way, one["square"])
    if one["alone"]:
        return two["square"]
    ours = laid(way, one["square"])
    return min((ours, two["square"]), key=lambda s: s[2]) if one_part(ours, two["square"]) else None


def _guesses(one, two, said) -> list:
    """The ways most of what is said agrees on: [(weight, way, the part both show)], the best borne out first."""
    said = sorted(said, key=lambda s: -s[0])[:SPOKEN]
    some = [(way, sources, weight, part) for weight, way, sources, *_ in said if (part := _part(one, two, way))]
    out, left = [], list(range(len(some)))
    while left and len(out) < GUESSES:
        best = None
        for n in left:
            way, _, _, part = some[n]
            agree, much = [m for m in left if gap(some[m][0], way, part) <= TOGETHER], {}
            for m in agree:
                much[some[m][1]] = max(much.get(some[m][1], 0.0), some[m][2])
            if best is None or sum(much.values()) > best[0]:
                best = sum(much.values()), way, part, agree
        out.append(best[:3])
        left = [n for n in left if n not in best[3]]
    return out


def _speakers(site, part, views, covers, most=ASKED) -> list:
    """The views of a site that are asked: the sharpest and surest that show the part, each of another source, those of
    different days first."""
    rows = []
    for view, fit in site["reached"].items():
        if fit["mirror"] or fit["sure"] < KNOWN or covers(fit, views[view]["aspect"], part) < SHOWS:
            continue
        rows.append((fit["sure"] * (0.3 + (views[view].get("fine") or 0.0)), view))
    rows.sort(key=lambda r: (-r[0], r[1]))
    out, sources, seen = [], set(), set()
    for again in (False, True):
        for _, view in rows:
            row = views[view]
            day = (row["when"] or "")[:10]
            if len(out) < most and row["source"] not in sources and (again or day not in seen):
                out.append(view)
                sources.add(row["source"])
                seen.add(day)
    return out


def find(store, sites, rows, views, covers, workers=photo_fits.WORKERS) -> list:
    """The bridges between these sites, and from the views in none of them:
    [{"first": view, "second": view, "part": the square on the second that both show, "alone": whether either is in no
      site, "links": [[view, view, a, b, marks, chance, alike, around], ...], "quarters": [[square, [places in links]], ...],
      "bears", "beside": links as before}].
    Each link is one fit near the part, of a view of the first site with one of the second, as the way it gives from the
    first view onto the second in heights of each, with the corners `around` the marks it rests on, there; `quarters` are the links seen again there, `bears` are links of
    every view that joining would bring, and `beside` are links among those, from the anchor they share onto itself. `rows` is every pair tried, as photo_fits keeps them; `covers` is
    photo_sites._covers. Two sites that did not change, nor what is said of them, are not asked about again."""
    held = {view for site in sites for view in site["reached"]}
    every = [{**site, "alone": False} for site in sites]
    every += [{"anchor": view, "reached": {view: {**ONE, "sure": 1.0}}, "core": {view}, "alone": True} for view in views if view not in held]
    names, known, used, new = [_name(site, views) for site in every], store.between(), set(), {}
    said, best, summary = _ways(every, rows, views), {}, {}
    guesses = {key: lambda key=key, some=some: _guesses(every[key[0]], every[key[1]], some) for key, some in said.items()}
    told = {key: sorted((round(weight, 3), _rounded(way), sorted(views[v]["pixels"] for v in views_)) for weight, way, _, views_ in some) for key, some in said.items()}
    for again in range(ROUNDS):
        marks, fresh, asked = {}, {}, []
        for key, guess in sorted(guesses.items()):
            mark = hashlib.sha256(json.dumps([METHOD, photo_fits.METHOD, names[key[0]], names[key[1]], told[key]]).encode()).hexdigest()[:32]
            used.add(mark)
            if mark in known:
                if known[mark]:
                    fresh[key] = renamed(known[mark], {views[v]["pixels"]: v for n in key for v in every[n]["reached"]})
                continue
            marks[key] = mark
            for weight, way, part in guess():
                ours, theirs = _speakers(every[key[0]], laid(back(way), part), views, covers), _speakers(every[key[1]], part, views, covers)
                pairs = [(v, w) for v in ours for w in theirs if not _apart(views[v], views[w])]
                if pairs:
                    asked.append((*key, way, part, pairs))
        made = {}
        for (n, m, way, part, _), links in zip(asked, _near(store, every, asked, views, workers)):
            bridge = {"first": every[n]["anchor"], "second": every[m]["anchor"], "part": part, "alone": every[n]["alone"] or every[m]["alone"],
                      "links": links, "quarters": [], "bears": [], "beside": []}
            much = summed(bridge, views)
            if much and ((n, m) not in made or much["sure"] > made[n, m][1]["sure"]):
                made[n, m] = bridge, much
        strong = {key: pair for key, pair in made.items() if joins(pair[1])}
        _held(store, every, strong, views, workers)
        _bear(store, every, strong, views, covers, workers)
        for key, mark in marks.items():
            bridge = made[key][0] if key in made else None
            new[mark] = renamed(bridge, {v: views[v]["pixels"] for n in key for v in every[n]["reached"]}) if bridge else None
        fresh.update({key: bridge for key, (bridge, _) in made.items()})
        best.update(fresh)
        summary.update({key: much for key, bridge in fresh.items() if (much := summed(bridge, views))})
        around = _around(every, summary, fresh)
        guesses = {key: lambda some=some: some for key, some in around.items()}
        told = {key: [(weight, _rounded(way)) for weight, way, _ in some] for key, some in around.items()}
    store.add_between(new, used)
    return [best[pair] for pair in sorted(best)]


def _rounded(way) -> list:
    return [round(v, 4) for v in (*way["a"], *way["b"])]


def _name(site, views) -> str:
    """What a site is to the ways between it and another: its views, and how each lies."""
    rows = sorted([views[v]["pixels"], v in site["core"], round(fit["sure"], 2), *_rounded(fit)] for v, fit in site["reached"].items())
    return hashlib.sha256(json.dumps([views[site["anchor"]]["pixels"], site["alone"], rows]).encode()).hexdigest()[:32]


def renamed(bridge, names) -> dict:
    """A bridge with its views called by other names. A link of a view with no other name goes."""
    def links(some):
        return [[names.get(v), names.get(w), *rest] for v, w, *rest in some]

    return {**bridge, "first": names.get(bridge["first"]), "second": names.get(bridge["second"]), "links": links(bridge["links"]), "bears": links(bridge["bears"]), "beside": links(bridge["beside"])}


def summed(bridge, views, without=()):
    """What a bridge amounts to by its links between these views, less some of them, or None where they bear nothing out:
    {"first", "second", "a", "b": the way, "pairs", "of", "sources": [n, n], "days", "points", "log_chance", "strength",
     "alike", "sure", "rests", "holds"}."""
    known = [n for n, (v, w, *_) in enumerate(bridge["links"]) if v in views and w in views and v not in without and w not in without]
    if not known or bridge["first"] not in views or bridge["second"] not in views:
        return None
    links, part = {n: bridge["links"][n] for n in known}, bridge["part"]
    ways = {n: way_of(link) for n, link in links.items()}
    best = max(([m for m in known if gap(ways[m], ways[n], part) <= NEARER] for n in known), key=lambda some: sum(links[m][4] for m in some))
    way = ways[max((n for n in known if [m for m in known if gap(ways[m], ways[n], part) <= NEARER] == best), key=lambda n: (-links[n][5], links[n][4]))]
    agree = [links[n] for n in best]
    first, second = ({views[link[k]]["source"] for link in agree} for k in (0, 1))
    if len(agree) < MOST * len(links) or len(agree) < (SOURCES if bridge["alone"] else PAIRS):
        return None
    if not bridge["alone"] and min(len(first), len(second)) < SOURCES or max(len(first), len(second)) < SOURCES:
        return None
    x, y, side = part
    ours = laid(back(way), part)
    spots = [spot for spot, some in bridge["quarters"] if any(n in best for n in some)]
    holds = [min(s[0] for s in spots), min(s[1] for s in spots), max(s[0] + s[2] for s in spots), max(s[1] + s[2] for s in spots)] if spots else None
    return {"first": bridge["first"], "second": bridge["second"], "a": way["a"], "b": way["b"], "pairs": len(agree), "of": len(links),
            "sources": [len(first), len(second)], "days": len({views[v]["when"][:10] for link in agree for v in link[:2] if views[v]["when"]}),
            "points": sum(link[4] for link in agree), "log_chance": round(max(link[5] for link in agree), 2), "strength": round(sum(FREE - link[5] for link in agree), 1),
            "alike": round(sum(link[6] or 0.0 for link in agree) / len(agree), 3), "sure": round(1 - 0.5 ** (len(agree) * len(agree) / len(links)), 3),
            "holds": holds, "rests": [[ours[0], ours[1], ours[0] + ours[2], ours[1] + ours[2]], [x, y, x + side, y + side]]}


def agreeing(bridge, much) -> list:
    """The links of a bridge that lead the way it was summed up to lead."""
    return [link for link in bridge["links"] if gap(way_of(link), much, bridge["part"]) <= NEARER]


def way_of(link) -> dict:
    return photo_fits._shaped(complex(*link[2]), complex(*link[3]), False)


def _varied(links, most) -> list:
    """The places of the surest links, those of views that no other has taken first."""
    out, seen, left = [], {}, sorted(range(len(links)), key=lambda n: (links[n][5], links[n][:2]))
    while left and len(out) < most:
        n = min(left, key=lambda n: sum(seen.get(view, 0) for view in links[n][:2]))
        left.remove(n)
        out.append(n)
        for view in links[n][:2]:
            seen[view] = seen.get(view, 0) + 1
    return out


def _held(store, sites, bridges, views, workers) -> None:
    """Find where each bridge holds: around those quarters of the part it rests on where fits near the quarter lead the
    same way. Seen from far aside, a curved surface lines up in one place and nowhere else."""
    asked, of = [], []
    for (n, m), (bridge, much) in bridges.items():
        x, y, side = bridge["part"]
        half, way = side / 2, photo_fits._shaped(complex(*much["a"]), complex(*much["b"]), False)
        some = [k for k, link in enumerate(bridge["links"]) if gap(way_of(link), way, bridge["part"]) <= NEARER]
        some = [some[k] for k in _varied([bridge["links"][k] for k in some], CHECKED)]
        for at in ((x, y), (x + half, y), (x, y + half), (x + half, y + half)):
            of.append((bridge, some, way))
            asked.append((n, m, way, [*at, half], [tuple(bridge["links"][k][:2]) for k in some]))
    for (bridge, some, way), row, links in zip(of, asked, _near(store, sites, asked, views, workers)):
        seen = {tuple(link[:2]) for link in links if gap(way_of(link), way, row[3]) <= 2 * NEARER}
        bridge["quarters"].append([row[3], [k for k in some if tuple(bridge["links"][k][:2]) in seen]])


def _bear(store, sites, bridges, views, covers, workers) -> None:
    """Fit each view of the later of two sites near the part with views of the earlier, and with some of its own."""
    asked, of = [], []
    for (n, m), (bridge, much) in bridges.items():
        if bridge["alone"]:
            continue
        way, part = photo_fits._shaped(complex(*much["a"]), complex(*much["b"]), False), bridge["part"]
        first = views[sites[n]["anchor"]]["order"] > views[sites[m]["anchor"]]["order"]
        come, there = (n, m) if first else (m, n)
        on = {n: laid(back(way), part), m: part}
        moving = [v for v, fit in sorted(sites[come]["reached"].items()) if v not in sites[there]["core"] and not fit["mirror"]
                  and (v in sites[come]["core"] or covers(fit, views[v]["aspect"], on[come]) >= SHOWS)]
        some, others = _speakers(sites[there], on[there], views, covers, BEARING), _speakers(sites[come], on[come], views, covers, BY)
        asked.append((n, m, way, part, [(v, w) if first else (w, v) for v in moving for w in some if not _apart(views[v], views[w])]))
        asked.append((come, come, ONE, on[come], [(v, w) for v in moving for w in others if not _apart(views[v], views[w])]))
        of += [(bridge, "bears"), (bridge, "beside")]
    for (bridge, kind), links in zip(of, _near(store, sites, asked, views, workers)):
        bridge[kind] = links


def holds_at(bridge, point, beside=BESIDE) -> bool:
    """Whether a bridge holds at a point of its second view: inside where it was seen to, or this far beside it, in
    sides of the part. Less than nothing asks for that much within."""
    if not bridge["holds"]:
        return False
    left, top, right, bottom = bridge["holds"]
    near = beside * (bridge["rests"][1][2] - bridge["rests"][1][0])
    return left - near <= point[0] <= right + near and top - near <= point[1] <= bottom + near


def _around_marks(points) -> list:
    """The corners of the smallest shape without dents that holds these points, in order around it."""
    points = sorted({(round(x, 3), round(y, 3)) for x, y in points})
    out = []
    for some in (points, points[::-1]):
        side = []
        for x, y in some:
            while len(side) > 1 and (side[-1][0] - side[-2][0]) * (y - side[-2][1]) <= (side[-1][1] - side[-2][1]) * (x - side[-2][0]):
                side.pop()
            side.append((x, y))
        out += side[:-1]
    return [list(point) for point in out]


def rests_at(link, point, room=0.0) -> bool:
    """Whether the marks a link rests on lie around a point of its second anchor, and this far beyond it. Past them a
    curved subject may turn away, and a fit says nothing of it."""
    x, y = point
    return len(link[7]) > 2 and all((c - a) * (y - b) - (d - b) * (x - a) >= room * math.hypot(c - a, d - b)
                                    for (a, b), (c, d) in zip(link[7], link[7][1:] + link[7][:1]))


def _around(sites, best, fresh) -> dict:
    """The ways between two sites that both lie on a third, where no bridge leads from one to the other yet."""
    beside, out = {}, {}
    for (n, m), bridge in best.items():
        if joins(bridge) and bridge["holds"]:
            way = photo_fits._shaped(complex(*bridge["a"]), complex(*bridge["b"]), False)
            beside.setdefault(n, []).append((m, way, bridge, (n, m) in fresh))
            beside.setdefault(m, []).append((n, back(way), bridge, (n, m) in fresh))
    for some in beside.values():
        for k, (n, one, first, new) in enumerate(some):
            for m, two, second, newer in some[:k]:
                key = min(n, m), max(n, m)
                if n == m or key in best or not (new or newer) or (sites[n]["alone"] and sites[m]["alone"]):
                    continue
                way = chain(back(one), two) if n < m else chain(back(two), one)
                if part := _part(sites[key[0]], sites[key[1]], way):
                    out.setdefault(key, []).append((round(first["sure"] * second["sure"], 3), way, part))
    return {key: sorted(some, key=lambda g: -g[0])[:GUESSES] for key, some in out.items()}


def _near(store, sites, asked, views, workers) -> list:
    """For each way tried, (site, site, way, part, pairs of views), the links that chance would seldom give (`find`)."""
    todo = [(k, v, w) for k, row in enumerate(asked) for v, w in row[4]]
    glass = store.through_glass()

    def run(group):
        names = sorted({view for _, v, w in group for view in (v, w)})
        at, jobs = {view: n for n, view in enumerate(names)}, []
        for k, v, w in group:
            n, m, way, part, *_ = asked[k]
            theirs = back(sites[m]["reached"][w])
            guess = chain(chain(sites[n]["reached"][v], way), theirs)
            x, y = carry(theirs, (part[0] + part[2] / 2, part[1] + part[2] / 2))
            jobs.append({"of": [at[v], at[w]], "a": guess["a"], "b": guess["b"], "centre": [x, y], "side": part[2] * theirs["scale"]})
        found = visual.fits_near([store.marks_path(views[view]["pixels"]) for view in names], jobs, glass=[views[view]["pixels"] in glass for view in names])
        out = []
        for (k, v, w), job, row in zip(group, jobs, found):
            if not row or row["log_chance"] > CHANCE or not 1 / SCALED < math.hypot(*row["a"]) / math.hypot(*job["a"]) < SCALED:
                continue
            fit = photo_fits._shaped(complex(*row["a"]), complex(*row["b"]), False)
            if row["agree"] < OWN_MARKS and abs(complex(*row["a"]) - 1) < 0.02 and math.hypot(*row["b"]) < 0.02:
                continue
            if row["agree"] >= COPY_MARKS and (row["alike"] or 0.0) >= COPY and _undated(views[v], views[w]):
                continue
            n, m = asked[k][:2]
            way = chain(chain(back(sites[n]["reached"][v]), fit), sites[m]["reached"][w])
            out.append((k, [v, w, way["a"], way["b"], row["agree"], round(row["log_chance"], 2), row["alike"],
                             _around_marks([carry(sites[m]["reached"][w], (x / 1000, y / 1000)) for x, y in row["spots"]])]))
        return out

    links = [[] for _ in asked]
    size = photo_fits.FITTED // 2
    for rows in parallel.in_order([todo[n:n + size] for n in range(0, len(todo), size)], run, workers):
        for k, link in rows:
            links[k].append(link)
    return links
