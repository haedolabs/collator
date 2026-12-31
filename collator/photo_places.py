"""What the region of the map that views are placed in adds to the sites (photo_sites.py).

Two pictures of one region, taken months apart, may look nothing alike as a whole and still show the same marks. So every
two photos and stills placed in one region, or in one and a region within it, on different days, are fitted to each
other once, whatever they look like. The region of the whole subject names nobody, and neither do two sides.

What is found so only adds. The sites are worked out first without it, and stay as they are: the anchor of each, its
window, and every view with its fit. Then

- a view joins a site where a fit leads from it to a view that is lined up there, or two do by way of one more view. It is
  as sure, shows as much of the window, and rests on marks as near it as any view of a site; and no more of the ways that
  lead there may speak against where it lies than for it. It lies where the fits near the window settle it, the others
  staying put;
- views that are in no site then make sites of their own, by the rules the others are made by;
- two sites that such fits run between are offered to a person as one place, after what is offered without them.

Where a site is on the map is left to its own views, so that no place is borne out by itself."""
from __future__ import annotations

import hashlib
import json

from . import media, photo_fits, photo_joins, photo_lay, photo_regions, photo_sites, region_maps, sources
from .photo_fits import carry, chain
from .rules import assistant_mode

STEPS = 2        # fits between a view and one that a site has without it, at most: with each more, what is a little off adds up
KNOWN = 0.5      # and that one is itself lined up at least this surely
BESIDE = "+"     # after a site's anchor: what is kept of the views added to it


# ---------------------------------------------------------------- which views are compared

def _sides(chart, place):
    """The sides a place may be on: the one it names, or those a person did not say it is not on. None where it may be any."""
    return (place["side"],) if place["side"] else tuple(sorted({*chart.sides} - {*place["not"]})) if place.get("not") else None


class Named:
    """The views whose place names others to compare them with: `marks`, a name of what each is compared by. A view is read,
    dated, ordinary, and placed in a part of its subject."""

    def __init__(self, views, cards, charts, read):
        self.views, self.charts, self.places, self.marks, self._in = views, charts, {}, {}, {}
        for view, row in views.items():
            card = cards[row["source"]]
            if row["group"] != "photo" or not row["when"] or row.get("nobody") or not photo_sites._eligible(card) or not (read.get(row["pixels"]) or {}).get("marks"):
                continue
            chart = charts[row["map"]]
            places = sorted({(place["region"], _sides(chart, place)) for place in card["places"] if not chart.whole(place["region"])}, key=str)
            if places:
                self.places[view] = places
                up = [[r for r in photo_sites._up(chart, region) if not chart.whole(r)] for region, _ in places]
                self.marks[view] = hashlib.sha256(json.dumps([row["pixels"], row["map"], row["subject"], row["when"][:10], places, up]).encode()).hexdigest()[:16]
                for region, sides in places:
                    self._in.setdefault((row["map"], row["subject"], region), {}).setdefault(sides, []).append(view)

    def beside(self, view):
        """The views that this one's place names, each once or more."""
        row = self.views[view]
        chart = self.charts[row["map"]]
        for region, sides in self.places[view]:
            for near in (*chart.under(region), *(r for r in chart.above(region) if not chart.whole(r))):
                for others, some in self._in.get((row["map"], row["subject"], near), {}).items():
                    if sides is None or others is None or not set(sides).isdisjoint(others):
                        for other in some:
                            two = self.views[other]
                            if two["source"] != row["source"] and two["when"][:10] != row["when"][:10]:
                                yield other

    def waiting(self, compared) -> list:
        """The views not compared yet with all that their place names now, by what is on file of each."""
        return [view for view, mark in self.marks.items() if not any(some.get(view) == mark for some in compared) and next(self.beside(view), None) is not None]


def _closed(ws, metas, state=None) -> str:
    """An assistant's comparison covers only the captures then visible. Opening one fence can add pairs even with others closed."""
    absent = (media._state(ws) if state is None else state).keys() - metas.keys()
    closed = sorted(meta["id"] for meta in sources.list_sources(ws) if meta["id"] in absent and not meta.get("superseded_by")) if absent else []
    return hashlib.sha256(json.dumps(closed).encode()).hexdigest()[:16] + ":" if closed else ""


def _charts(ws) -> dict:
    return {**region_maps.installed(ws), photo_regions.FREE: photo_regions._Free()}


def named(ws, views, cards, read) -> Named:
    return Named(views, cards, _charts(ws), read)


_LEFT = {}  # by workspace: what the views still to be compared rest on, what each is named by, and which they are


def waiting(ws, views, cards, metas, store) -> list:
    """The views still to be compared with others of their place, each with what it is compared by."""
    if not any(card["places"] for card in cards.values()):
        return []
    charts, state, key = _charts(ws), store.state(), str(ws.root)
    rests, kept = [state, views, cards, photo_sites._as_read(charts), photo_sites._stamp(ws), set(metas)], _LEFT.get(key)
    if kept is None or kept[0] != rests:
        read = store.views()
        photo_sites._nobody(views, read)
        now = Named(views, cards, charts, read)
        left = now.waiting([store.compared()])
        if left and (some := store.compared("assistant")) and (closed := _closed(ws, metas)):
            left = [view for view in left if some.get(view) != closed + now.marks[view]]
        kept = _LEFT[key] = rests, now, left
    _, now, left = kept
    return [(view, now.marks[view]) for view in left]


def compare(ws, store, views, cards, metas, state, only=None, progress=None) -> dict:
    """Fit every pair that a place names and nothing tried: {"compared": views, "by_place": pairs tried}. A run that is
    stopped goes on with the views that are left."""
    closed = _closed(ws, metas, state) if assistant_mode() else ""
    who = "assistant" if closed else ""
    now, on_file = named(ws, views, cards, store.views()), {one: store.compared(one) for one in ("", "assistant")}
    # What is not to be compared now is forgotten, so that it is compared with what came meanwhile once it is there again.
    gone = {view for some in on_file.values() for view in some if view not in now.marks and ((sid := photo_fits.parse_view(view)[0]) in metas or sid not in state)}
    store.forget_compared(gone)
    # So is what a view was compared by in a place it has left, even where nothing beside it now is to be compared with it.
    for reader, some in on_file.items():
        store.forget_compared({view for view, mark in some.items() if view in now.marks and mark.rpartition(":")[2] != now.marks[view]}, reader)
    todo = [view for view in now.waiting([on_file[""]]) if (only is None or views[view]["source"] in only)
            and (not closed or on_file[who].get(view) != closed + now.marks[view])]
    left = set(todo)

    def asked():
        for view in todo:
            left.discard(view)
            mine = views[view]["pixels"]
            # A view that is still to come brings the pair along itself.
            pairs = {tuple(sorted((mine, views[other]["pixels"]))) for other in now.beside(view) if other not in left}
            yield (view, mine, closed + now.marks[view]), sorted(pairs)

    done = 0

    def told(more):
        nonlocal done
        done += more
        if progress:
            progress(done, len(todo))

    return {"compared": len(todo), "by_place": photo_fits.work_out_by_place(ws, asked(), who, told) if todo else 0}


# ---------------------------------------------------------------- what they add

def fits_of(views, found, graph) -> dict:
    """The fits that only a place led to, by view, as photo_sites._graph has the others."""
    at, out = {}, {}
    for view, row in views.items():
        at.setdefault(row["pixels"], []).append(view)
    for (a, b), row in found.items():
        for one in at.get(a, ()):
            for two in at.get(b, ()):
                first, second = views[one], views[two]
                if photo_sites._group(first) != photo_sites._group(second) or first["source"] == second["source"] or first.get("nobody") or second.get("nobody") or two in graph[one]:
                    continue
                if fit := photo_fits.claim(row, (first["aspect"], second["aspect"])):
                    out.setdefault(one, {})[two] = fit
                    out.setdefault(two, {})[one] = photo_fits.turned(fit)
    return out


def _apart(one, two, square) -> bool:
    """Whether two ways put a view on a window differently."""
    left, top, side = square
    return photo_joins.gap(one, two, [left + side / 4, top + side / 4, side / 2]) > 2 * photo_lay.TIED


def led(lined, known, graph, placed, views, square, without, steps=STEPS) -> dict:
    """The views that join a site: {view: its fit onto the anchor}. `lined` are the fits of those lined up in it, and
    `known` those of others that its own fits lead to; `graph` has every fit but the `placed` ones, by view."""
    on, out = {view: (fit, 1.0) for view, fit in lined.items() if fit["sure"] >= KNOWN}, {}
    for _ in range(steps):
        ways = {}
        for view, (fit, much) in on.items():
            for by_place, some in ((False, graph.get(view, {})), (True, placed.get(view, {}))):
                for other in some:
                    if other not in on and other not in lined and other not in without:
                        onto = (placed if by_place else graph)[other][view]
                        if not onto["mirror"]:
                            ways.setdefault(other, []).append((round(much * onto["sure"], 4), by_place or view in out, {
                                **chain(onto, fit), "sure": round(fit["sure"] * onto["sure"], 3), "hops": fit["hops"] + 1, "points": min(fit["points"] or onto["points"], onto["points"]),
                                "by_chance": max(fit["by_chance"], onto["by_chance"]), "basis": "marks", "holds": photo_sites._holds(onto, fit)}))
        more = {}
        for view, some in ways.items():
            if not any(by_place for _, by_place, _ in some):
                continue
            some = [*some, *([(known[view]["sure"], False, known[view])] if view in known else ())]
            best = None
            for n, (much, _, fit) in enumerate(some):
                if much < photo_sites.SURE or n == len(some) - 1 and view in known or not shows(fit, views[view], square):
                    continue
                agree = [one for m, one in enumerate(some) if m != n and not _apart(fit, one[2], square)]
                bears = sum(one[0] for one in agree)
                against = sum(one[0] for m, one in enumerate(some) if m != n) - bears
                if against <= bears and (some[n][1] or any(one[1] for one in agree)) and (best is None or (bears - against, much) > best[0]):
                    best = (bears - against, much), fit
            if best:
                more[view] = best[1], best[0][1]
        if not more:
            break
        on.update(more)
        out.update({view: fit for view, (fit, _) in more.items()})
    return out


def shows(fit, view, square) -> bool:
    """Whether a view shows a window, as photo_sites._showing has it of one that is no nearer to it than others."""
    return (fit["scale"] > 1 / photo_sites.LIKE_SIZED and square[2] / fit["scale"] * view["height"] >= photo_sites.LEAST_PIXELS
            and photo_sites._covers(fit, view["aspect"], square) >= photo_sites.SHOWN and photo_sites._trusted(fit, photo_sites._corners(square)) >= photo_sites.TRUSTED)


def settled(anchor, square, lined, added, views, laid) -> tuple:
    """(the fits of the views added to a site, as they were settled beside those it has; what is to be settled, or None):
    a view that more of its fits speak against than for is not added after all."""
    if not added:
        return {}, None
    key, fits = anchor + BESIDE, {**lined, **added}
    lies, _, out, waits = photo_sites._settled(key, square, fits, laid)
    mark = photo_lay.mark_of(key, square, fits)
    exact = any(name == mark for name, _ in laid.get(key, ()))
    kept = {view: lies[view] for view in added if view not in out and carried(lies[view], views[view], square)}
    return kept, None if exact else {"key": key, "anchor": anchor, "mark": mark, "square": square, "fits": fits, "still": set(lined)}


def carried(fit, view, square) -> bool:
    return photo_sites._middle(fit, view["aspect"], square) and photo_sites._covers(fit, view["aspect"], square) >= photo_sites.HALF


def settle(store, todo, views, graph) -> None:
    """Settle what `settled` found waiting."""
    names, days = {view: row["pixels"] for view, row in views.items()}, {view: (row["when"] or "")[:10] for view, row in views.items()}
    fits, shown, out = photo_lay.lay(store, names, days, graph, todo["anchor"], todo["square"], todo["fits"], still=todo["still"])
    store.add_laid(todo["key"], todo["mark"], {"square": todo["square"], "of": sorted(todo["fits"]), "fits": fits, "shown": shown, "out": out})
