"""Where on its subject each photo was taken, and the photos of one region over time.

Nothing here finds a region in a picture. A photo is placed by words already in the record, read with the map its
package gives (region_maps.py), or with none by the region names themselves. What places a photo, strongest first:

    said    a person's reviewed observation names the region
    with    a person said it goes with a photo that is placed (photo_pairs.py)
    label   a model's draft names the region
    near    it was taken within seconds of placed photos that agree, or in a sitting whose likeliest photo is placed

All of it is worked out again each time it is asked for, so it follows every new label and answer. Photos that look
alike (photo_looks.py) place nothing: a photo nobody placed is offered the region of the placed photo it looks most
like, and photos nobody placed are listed in the groups they were taken in, so one answer places a group. A person's
yes is a reviewed observation of the whole view, as any reviewed label is. A no is one entry in the log, `elsewhere`,
and outlasts every lead.
"""
from __future__ import annotations

import threading
from bisect import bisect_left, bisect_right
from collections import Counter

from . import CollatorError, media, photo_looks, photo_pairs, records, region_maps, sources
from .locators import SOURCE_ID_RE
from .photo_areas import TOGETHER
from .rules import assistant_mode
from .workspace import open_workspace

FREE = ""          # the map of photos whose package gives none: a region is the name recorded for it
OFFER_AMONG = photo_looks.NEAREST  # a placed photo offers its region to one that has it among this many nearest
OFFER_WITHIN = 0.6  # and no farther from it than this
OWN = ("said", "with", "label")  # what places a photo without leaning on when it was taken
LABELED = ("said", "label")  # what a photo's own observations say of it
WHY = {"yes": "placed in this region by a person", "no": "said by a person not to show this region",
       None: "a person's word on this region taken back"}


class _Free:
    """With no map, a region is the name recorded for it, and the list of regions is the names in use."""
    title, sides, side_attribute = region_maps.TITLE, [], None

    def __init__(self):
        self.spelled = {}

    def locate(self, text, attributes=None) -> dict:
        key = media.word(text)
        if not key or key == "unknown":
            return {"regions": [], "apart": None, "sorted": False}
        self.spelled.setdefault(key, Counter())[" ".join(str(text).split())] += 1
        return {"regions": [(key, None)], "apart": None, "sorted": False}

    def under(self, region) -> set:
        return {region}

    def above(self, region) -> list:
        return []

    def name(self, region, side=None) -> str:
        seen = self.spelled.get(region)
        return min(seen, key=lambda name: (-seen[name], name)) if seen else region

    def shown(self) -> dict:
        regions = [{"id": key, "name": self.name(key), "within": None, "sided": False} for key in self.spelled]
        return {"title": self.title, "sides": [], "regions": sorted(regions, key=lambda r: media.word(r["name"])), "apart": [], "figure": []}


def _person():
    if assistant_mode():
        raise CollatorError("A person says where a photo was taken, against the photo.")


def _kind(item) -> str:
    if item["capture"]["media_type"] == "video":
        return "clip"
    return "close" if photo_pairs._kind(item) == photo_pairs.CLOSE else "photo"


def _chart(item, charts, free):
    name = media._package_id(item["capture"]["package"])
    return (name, charts[name]) if name in charts else (FREE, free)


def _read(item, given, chart):
    """(the kind a capture is set apart as, the places its own labels give it): a person's labels before a model's, and
    labels of the whole view before those of its details."""
    found = {"reviewed": [], "draft": []}
    for row in media._rows(item):
        if row["status"] in found:
            row = media.called(row, given)
            found[row["status"]].append((row["level"] == "region", chart.locate(row["region"], row["attributes"])))

    def named(rows):
        whole = [f for of_whole, f in rows if of_whole and f["regions"]]
        places = list(dict.fromkeys(place for f in whole or [f for _, f in rows] for place in f["regions"]))
        sided = {region for region, side in places if side}  # a region said with its side is not also said without one
        return [(region, side) for region, side in places if side or region not in sided]

    def sorted_as(rows):
        told = [f["apart"] for _, f in rows if f["sorted"]]
        return (Counter(told).most_common(1)[0][0] if told else None), bool(told)

    apart, told = sorted_as(found["reviewed"])
    if not told:
        apart, _ = sorted_as(found["draft"])
    said = named(found["reviewed"])
    return apart, [(*place, "said") for place in said] or [(*place, "label") for place in named(found["draft"])]


def _stands(item, chart, region, side):
    """The sides a place may not be, as a person said, or None when a person said the photo is elsewhere."""
    said, out = item.get("elsewhere", {}), []
    for key in (region, *chart.above(region)):
        for refused in said.get(key, {}):
            if not refused or refused == side:
                return None
            if side is None:
                out.append(refused)
    return None if chart.sides and set(out) >= set(chart.sides) else sorted(set(out))


def _place(item, chart, region, side, basis, source=None):
    nots = _stands(item, chart, region, side)
    if nots is None:
        return None
    return {"region": region, "side": side, "basis": basis, **({"from": source} if source else {}), **({"not": nots} if nots else {})}


def _lend(state, charts, card, sid, donor, places, basis):
    """Give a capture the places of another, as far as a person has not said it is elsewhere."""
    chart = charts[card["map"]]
    lent = [p for place in places if (p := _place(state[sid], chart, place["region"], place["side"], basis, donor))]
    if lent:
        card["places"] = lent


def _together(state, charts, cards):
    """Photos and clips taken within seconds of each other were most likely taken of one place: one with no place of its
    own takes that of the placed one taken last before it and of the one taken first after it, as far as each is within
    those seconds of it, and where the two agree. A place taken this way is not passed on to the next."""
    lines = {}
    for sid, item in state.items():
        wall = photo_pairs._wall(item["capture"]["captured_at"])
        if wall is not None and cards[sid]["kind"] != "close":
            lines.setdefault((cards[sid]["map"], item["capture"]["subject"]), []).append((wall, sid))
    for rows in lines.values():
        rows.sort()
        placed = [n for n, (_, sid) in enumerate(rows) if cards[sid]["places"]]
        for n, (wall, sid) in enumerate(rows):
            at = bisect_left(placed, n)
            if at < len(placed) and placed[at] == n:
                continue
            near = [rows[p][1] for p in (*placed[max(0, at - 1):at], *placed[at:at + 1])
                    if abs((rows[p][0] - wall).total_seconds()) <= TOGETHER]
            if not near:
                continue
            places = cards[near[0]]["places"]
            if len(near) == 2:
                also = {(p["region"], p["side"]) for p in cards[near[1]]["places"]}
                places = [p for p in places if (p["region"], p["side"]) in also]
            _lend(state, charts, cards[sid], sid, near[0], places, "near")


def _paired(ws, state, charts, cards, within):
    """A microscope image a person placed with a photo is of that photo's place. One nobody placed takes the place of the
    likeliest photo of its sitting, as a lead."""
    for sid, card in cards.items():
        if card["kind"] != "close" or any(p["basis"] == "said" for p in card["places"]):
            continue
        for photo in photo_pairs._yes(state, sid):
            if cards[photo]["map"] == card["map"] and cards[photo]["places"]:
                _lend(state, charts, card, sid, photo, cards[photo]["places"], "with")
                break
    for group in photo_pairs.suggest(ws, within, state)["groups"]:
        # The likeliest photo of the subject itself: one of what was taken from it says where only if it is placed.
        photo = next((row["id"] for row in group["photos"] if cards[row["id"]]["places"] or not cards[row["id"]]["apart"]), None)
        for sid in group["images"] if photo else ():
            if not cards[sid]["places"] and cards[photo]["map"] == cards[sid]["map"]:
                _lend(state, charts, cards[sid], sid, photo, cards[photo]["places"], "near")


def looked_at(cards, metas, ws) -> dict:
    """The photos whose look is compared: still pictures that show a region, and that this reader may read by pixel."""
    return {sid: metas[sid] for sid, card in cards.items()
            if card["kind"] != "clip" and not card["apart"] and sid in metas and photo_looks.open_to(ws, metas[sid])}


def _alike(ws, state, charts, cards, metas):
    """Offer a photo nobody placed the region of the placed photo it looks most like, and say which pairs of such photos
    look most like each other."""
    kept = photo_looks.on_file(ws, looked_at(cards, metas, ws))
    keys = {sid: (cards[sid]["map"], cards[sid]["subject"], cards[sid]["kind"]) for sid in kept}
    near, pairs = photo_looks.table(ws, kept, keys), []
    for sid, rows in near.items():
        card = cards.get(sid)
        if card is None or card["places"] or not rows:
            continue
        other = rows[0][0]
        if other in near and near[other] and near[other][0][0] == sid and other in cards and not cards[other]["places"] and sid < other:
            pairs.append((sid, other))
        for other, distance in rows[:OFFER_AMONG]:
            if distance > OFFER_WITHIN:
                break
            donor = cards.get(other)
            places = [p for p in donor["places"] if p["basis"] in OWN] if donor else []
            chart = charts[card["map"]]
            # A look does not tell one of a pair from the other, so an offer names no side.
            offers = [{"region": region, "side": None, "like": other, "distance": distance, **({"not": nots} if nots else {})}
                      for region in dict.fromkeys(p["region"] for p in places) if (nots := _stands(state[sid], chart, region, None)) is not None]
            if offers:
                card["offers"] = offers
                break
    return len(kept), pairs


def _loose(state, cards, pairs) -> list:
    """The captures with no place, in the groups they were taken in: a run of photos seconds apart, a sitting at the
    microscope, and photos that look most like each other. What is set apart is grouped on its own. A sitting is the
    one photo_pairs.py matches with a photo: it ends with a long pause, or when a photo of the subject is taken."""
    parent = {sid: sid for sid, card in cards.items() if not card["places"]}

    def top(sid):
        while parent[sid] != sid:
            parent[sid] = parent[parent[sid]]
            sid = parent[sid]
        return sid

    lines, photos = {}, {}
    for sid, item in state.items():
        wall, card = photo_pairs._wall(item["capture"]["captured_at"]), cards[sid]
        if wall is None:
            continue
        if photo_pairs._kind(item) == photo_pairs.PHOTO:
            photos.setdefault(card["subject"], []).append(wall)
        if sid in parent:
            lines.setdefault((card["map"], card["subject"], card["kind"] == "close", card["apart"]), []).append((wall, sid))
    for walls in photos.values():
        walls.sort()
    for (_, subject, close, _), rows in lines.items():
        rows.sort()
        between = photos.get(subject, []) if close else []
        for (before, first), (after, second) in zip(rows, rows[1:]):
            if ((after - before).total_seconds() <= (photo_pairs.RUN_GAP if close else TOGETHER)
                    and bisect_right(between, before) == bisect_right(between, after)):
                parent[top(second)] = top(first)
    for first, second in pairs:
        if first in parent and second in parent:
            parent[top(second)] = top(first)
    groups = {}
    for sid in parent:
        groups.setdefault(top(sid), []).append(sid)
    when = lambda sid: (state[sid]["capture"]["captured_at"] is None, state[sid]["capture"]["captured_at"] or "", sid)  # noqa: E731
    out = []
    for ids in groups.values():
        ids.sort(key=when)
        offered = Counter((o["region"], o["side"]) for sid in ids for o in cards[sid].get("offers", [])[:1])
        card = cards[ids[0]]
        group = {"map": card["map"], "subject": card["subject"], "ids": ids, "apart": all(cards[sid]["apart"] for sid in ids)}
        if offered:
            (region, side), count = min(offered.items(), key=lambda pair: (-pair[1], pair[0][0], pair[0][1] or ""))
            group["offer"] = {"region": region, "side": side, "photos": count}
        out.append(group)
    out.sort(key=lambda g: when(g["ids"][0]))
    return out


def visible(ws, state=None) -> tuple:
    """(the metas of the captures this reader is shown, by source; how many are kept from an assistant)"""
    state = media._state(ws) if state is None else state
    metas, hidden = {}, 0
    for meta in sources.list_sources(ws):
        if meta["id"] not in state or meta.get("superseded_by"):
            continue
        if media._hidden(ws, meta):
            hidden += 1
        else:
            metas[meta["id"]] = meta
    return metas, hidden


def index(ws, metas=None, state=None, within=photo_pairs.WITHIN) -> dict:
    """Every capture this reader is shown with the regions it is placed in, the maps they are read with, and the groups
    of captures nobody placed. `metas` gives the sources to show; left out, it is all an assistant may see, or all."""
    every = media._state(ws) if state is None else state
    if metas is None:
        metas, _ = visible(ws, every)
    state = {sid: every[sid] for sid in metas if sid in every}
    given, free = media.names(ws), _Free()
    charts = {**region_maps.installed(ws), FREE: free}
    cards = {}
    for sid, item in state.items():
        name, chart = _chart(item, charts, free)
        apart, places = _read(item, given, chart)
        cards[sid] = {"map": name, "subject": item["capture"]["subject"], "kind": _kind(item), "apart": apart,
                      "places": [p for region, side, basis in places if (p := _place(item, chart, region, side, basis))]}
    _together(state, charts, cards)
    _paired(ws, state, charts, cards, within)
    compared, pairs = _alike(ws, state, charts, cards, metas)
    used = {card["map"] for card in cards.values()}
    counts, by_subject = {name: Counter() for name in used}, {name: {} for name in used}
    for card in cards.values():
        for tally in (counts[card["map"]], by_subject[card["map"]].setdefault(card["subject"], Counter())):
            tally["photos"] += 1
            tally["placed"] += bool(card["places"])
            tally["said"] += any(p["basis"] == "said" for p in card["places"])
            tally["apart"] += bool(card["apart"])
            tally["loose"] += not card["places"] and not card["apart"]
            tally["offered"] += bool(card.get("offers"))
    wanted = len(looked_at(cards, metas, ws))
    closed = sum(card["kind"] != "clip" and not card["apart"] for card in cards.values()) - wanted
    return {"maps": [{"id": name, **charts[name].shown(), "counts": dict(counts[name]),
                      "by_subject": {subject: dict(tally) for subject, tally in sorted(by_subject[name].items())}}
                     for name in sorted(used, key=lambda n: (n == FREE, n))],
            "photos": cards, "groups": _loose(state, cards, pairs), "looks": {"compared": compared, "of": wanted, "closed": closed}}


def _asked(chart, region, side):
    """The region and side a person named, by the map's id for it or by any of its words."""
    if isinstance(chart, _Free):
        key = media.word(media._identifier(region, "region"))
        if side or key == "unknown":
            raise CollatorError("Give the region by a name. These photos have no map, so a region has no side.")
        return key, None, " ".join(region.split())
    if not isinstance(region, str):
        raise CollatorError("Give the region by its name.")
    named = [(region, None)] if region in chart.regions else chart.locate(region)["regions"]
    if len(named) != 1:
        raise CollatorError(f"{region!r} is not one region of the {chart.title} map. Its regions: " + ", ".join(sorted(chart.regions)) + ".")
    key, found = named[0]
    side = region_maps.plain(side).strip() if side else found
    if side and (side not in chart.sides or not chart.regions[key]["sided"]):
        raise CollatorError(f"{chart.regions[key]['name']} has no side {side!r}." if chart.regions[key]["sided"] or not chart.sides
                            else f"{chart.regions[key]['name']} is not one of a pair, so it has no side.")
    return key, side or None, chart.regions[key]["name"].casefold()


def _plain_places(item, given, chart, region, side) -> list:
    """The observations a person made only to place the capture in this region, each with the places it names: of the
    whole view, with no label."""
    out = []
    for row in media._rows(item):
        if row["status"] != "reviewed" or row["level"] != "region" or row["label"] or row["box"] is not None or row["origin"] != "person":
            continue
        found = chart.locate(media.called(row, given)["region"], row["attributes"])["regions"]
        if any(r in chart.under(region) and (side is None or s == side) for r, s in found):
            out.append((row["id"], found))
    return out


def _contradicted(chart, refused, region, side) -> list:
    """The noes a yes for this region takes back, [(region, side or "")]: each it contradicts."""
    nos = [(name, no) for name in (region, *chart.above(region)) for no in refused.get(name, {})]
    if side is None and chart.sides and {no for _, no in nos if no} >= set(chart.sides):
        return nos  # with every side refused, a yes that names none would have no side left
    return [(name, no) for name, no in nos if not no or no == side]


def answer(ws, ids, region, side=None, said="yes", why=None, by=None) -> dict:
    """A person's word on where photos and clips were taken. Yes places each in the region, as a reviewed observation of
    its whole view. No says it is elsewhere: no label, time, or look places it there again. None takes back what a person
    said of that region alone. A capture that is set apart, as material is, stays so: a yes says where it came from.

    `undo` in what is returned holds the answers that take this one back, given in that order: the word taken back,
    then each yes a no removed, then each no a yes removed."""
    _person()
    if said not in ("yes", "no", None):
        raise CollatorError("Answer yes or no, or take the answer back.")
    why = records._why(why or WHY[said])
    ids = list(dict.fromkeys(ids))
    if not ids or any(not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give the source ID (src-…) of each photo.")
    out = {"region": None, "side": None, "answer": said, "changed": 0, "already": 0}
    with ws.writing():
        ws = open_workspace(ws.root)
        state, given, charts, free = media._state(ws), media.names(ws), region_maps.installed(ws), _Free()
        entries, pending, asked, back = [], [], [], []
        for sid in ids:  # every photo and the region are known before anything is opened or queued
            if sid not in state:
                raise CollatorError(f"{sid} is not a registered photo or clip.")
            name, chart = _chart(state[sid], {**charts, FREE: free}, free)
            asked.append((sid, name, chart, *_asked(chart, region, side)))
        for sid, name, chart, key, at, words in asked:
            item = state[sid]
            out.update(region=key, side=at)
            refused = item.get("elsewhere", {})
            before, later = len(entries), []  # what takes this back: (0 a word taken back, 1 a yes again, 2 a no again; region; side)
            if said == "yes":
                for where, no in _contradicted(chart, refused, key, at):
                    entries.append(media._entry(ws, sid, "elsewhere", {"region": where, "side": no or None, "answer": None}, why, by))
                    later.append((2, where, no))
                apart, own = _read(item, given, chart)
                # A person's word for the region, or for one within it, already says so; a side asked for must be said.
                if not any(basis == "said" and r in chart.under(key) and (at is None or s == at) for r, s, basis in own):
                    place = sid + "#image"
                    if item["capture"]["media_type"] == "video":
                        moment = min((f["requested_ms"] for f in item["frames"].values()), default=0)
                        place = media._read_frame(ws, sid, item, moment, None)[0]["locator"]
                    frame = item["frames"].get(place)
                    fields = frame["attribute_fields"] if frame else list((media._definition(ws, item["capture"]["package"])[1] or {}).get("attributes", {}))
                    changes = {"level": "region", "region": words, "label": None, "box": None}
                    if at and chart.side_attribute in fields:
                        changes[chart.side_attribute] = at
                    elif at:
                        changes["region"] = f"{at} {words}"
                    kind = next((k for k in getattr(chart, "apart", []) if k["id"] == apart and k["attribute"] in fields), None)
                    if kind:  # what the photo is of stays said, beside where it came from
                        changes[kind["attribute"]] = next(
                            (value for row in media._rows(item) if row["status"] != "rejected"
                             and region_maps.plain(value := row["attributes"].get(kind["attribute"])).strip() in kind["values"]), None)
                    media._review(ws, place, changes, "reviewed", why, by, None, entries, pending)
                    later.append((0, key, at))
            else:
                for row, places in _plain_places(item, given, chart, key, at):
                    media._review(ws, row, {}, "rejected", why, by, None, entries, pending)
                    for where, was in places:  # said again, a yes takes back the noes it contradicts, which then are said again too
                        later += [(1, where, was), *((2, *no) for no in _contradicted(chart, refused, where, was))]
                held = (at or "") in refused.get(key, {})
                if (said == "no") != held:
                    entries.append(media._entry(ws, sid, "elsewhere", {"region": key, "side": at, "answer": said}, why, by))
                    later.append((0 if said == "no" else 2, key, at))
            out["changed" if len(entries) > before else "already"] += 1
            # A wider region before those within it, and a region before one of its sides, so that each yes is said as it was.
            back += [(order, len(chart.above(where)), bool(was), name, where, was or "", sid) for order, where, was in later]
        media._commit_review(ws, entries, pending)
    steps = {}
    for *step, sid in sorted(back):
        steps.setdefault(tuple(step), {})[sid] = None
    # With no map a region is the name recorded for it, so a yes said again gives the name as it was spelled.
    out["undo"] = [{"ids": list(some), "region": free.name(where) if name == FREE and order == 1 else where, "side": was or None,
                    "answer": (None, "yes", "no")[order]} for (order, _, _, name, where, was), some in steps.items()]
    return out


def catch_up(ws, only=None, progress=None) -> dict:
    """Make the look prints still missing, of every photo that shows a region or of `only` those sources."""
    state = media._state(ws)
    metas, _ = visible(ws, state)
    given, free = media.names(ws), _Free()
    charts = {**region_maps.installed(ws), FREE: free}
    cards = {sid: {"kind": _kind(state[sid]), "apart": _read(state[sid], given, _chart(state[sid], charts, free)[1])[0]}
             for sid in metas if only is None or sid in only}
    wanted = looked_at(cards, metas, ws)
    try:
        return {**photo_looks.make(ws, wanted, progress), "of": len(wanted)}
    except CollatorError as e:  # no way to read pictures here, or another run is at it
        return {"made": 0, "errors": [], "of": len(wanted), "waiting": str(e)}


_RUNS, _RUNS_LOCK = {}, threading.Lock()


def progress(ws) -> dict:
    """How far the run that makes look prints in the background is, if one is under way here."""
    with _RUNS_LOCK:
        run = _RUNS.get(str(ws.root))
        if not run:
            return {"running": False}
        return {"running": run["thread"].is_alive(), "done": run["done"], "of": run["of"], **({"stopped": run["stopped"]} if run.get("stopped") else {})}


def in_background(ws, missing) -> dict:
    """Make the `missing` look prints without keeping the caller waiting, unless a run is under way here or the last one
    ended with as many missing: a photo that cannot be read is not tried again on every visit."""
    key = str(ws.root)
    with _RUNS_LOCK:
        run = _RUNS.get(key)
        if run and (run["thread"].is_alive() or run.get("left") == missing):
            pass
        else:
            run = _RUNS[key] = {"done": 0, "of": missing}

            def work():
                def told(done):
                    run["done"] = done

                try:
                    result = catch_up(ws, progress=told)
                    run["left"] = max(0, missing - result["made"])
                    if result.get("waiting"):
                        run["stopped"] = result["waiting"]
                    elif result["errors"]:
                        run["stopped"] = f"{len(result['errors'])} photo(s) could not be compared by their look."
                except Exception as e:  # noqa: BLE001 - a background run says what stopped it and ends; the page stays up
                    run["left"], run["stopped"] = missing, str(e) or type(e).__name__

            run["thread"] = threading.Thread(target=work, name="collator-looks", daemon=True)
            run["thread"].start()
    return progress(ws)


def evaluate(ws, within=photo_pairs.WITHIN, subject=None) -> dict:
    """How far a look says where a photo was taken, asked of every photo its own labels place, or of those of one
    `subject`: is the photo it looks most like, among those their own labels place, of the same region? Counted for a
    look-alike taken the same day and for one taken another day, since photos taken together look alike for more reasons
    than their place; apart from both where either has no date; and by how far apart the two look."""
    state = media._state(ws)
    metas, hidden = visible(ws, state)
    if subject is not None:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == subject}
    found = index(ws, metas, state, within)
    cards, charts = found["photos"], {**region_maps.installed(ws)}
    own = {sid: {(p["region"], p["side"]) for p in card["places"] if p["basis"] in LABELED} for sid, card in cards.items()}
    kept = photo_looks.on_file(ws, looked_at(cards, metas, ws))
    near = photo_looks.table(ws, kept, {sid: (cards[sid]["map"], cards[sid]["subject"], cards[sid]["kind"]) for sid in kept})
    day = lambda sid: (state[sid]["capture"]["captured_at"] or "")[:10]  # noqa: E731
    tally = lambda: {"same": 0, "within": 0, "other": 0}  # noqa: E731
    out = {"asked": 0, "none_near": 0, "same_day": tally(), "another_day": tally(), "undated": tally(), "side_same": 0, "side_other": 0, "fenced": hidden,
           "by_distance": [{"up_to": step, **tally()} for step in (0.2, 0.3, 0.4, 0.5, 0.6, None)]}
    for sid, rows in near.items():
        if not own.get(sid):
            continue
        out["asked"] += 1
        like = next(((other, distance) for other, distance in rows[:OFFER_AMONG] if own.get(other)), None)
        if like is None:
            out["none_near"] += 1
            continue
        chart = charts.get(cards[sid]["map"])
        mine, theirs = {r for r, _ in own[sid]}, {r for r, _ in own[like[0]]}
        nested = chart is not None and any(a in chart.above(b) or b in chart.above(a) for a in mine for b in theirs)
        verdict = "same" if mine & theirs else "within" if nested else "other"
        days = day(sid), day(like[0])
        out["undated" if not all(days) else "same_day" if days[0] == days[1] else "another_day"][verdict] += 1
        next(row for row in out["by_distance"] if row["up_to"] is None or like[1] <= row["up_to"])[verdict] += 1
        if verdict == "same":
            sides = {(r, s) for r, s in own[sid] if s}, {(r, s) for r, s in own[like[0]] if s}
            if all(sides) and {r for r, _ in sides[0]} & {r for r, _ in sides[1]}:
                out["side_same" if sides[0] & sides[1] else "side_other"] += 1
    return {**out, "looks": found["looks"]}


def outline(found, state) -> list:
    """For each map and subject, the regions in use, widest first: how many captures each holds with those within it, how
    many of them a person placed, on how many days, and the first and the last day."""
    out = []
    for chart in found["maps"]:
        above, order = {r["id"]: r["within"] for r in chart["regions"]}, [r["id"] for r in chart["regions"]]
        names = {r["id"]: r["name"] for r in chart["regions"]}
        for subject in sorted({card["subject"] for card in found["photos"].values() if card["map"] == chart["id"]}):
            cards = {sid: card for sid, card in found["photos"].items() if card["map"] == chart["id"] and card["subject"] == subject}
            held = {}
            for sid, card in cards.items():
                seen = {}
                for place in card["places"]:
                    key = place["region"]
                    while key is not None:
                        seen[key] = seen.get(key, False) or place["basis"] == "said"
                        key = above.get(key)
                for key, said in seen.items():
                    held.setdefault(key, []).append((sid, said))
            rows = []
            for key in order:
                if key not in held:
                    continue
                days = sorted({day[:10] for sid, _ in held[key] if (day := state[sid]["capture"]["captured_at"])})
                depth, up = 0, above.get(key)
                while up is not None:
                    depth, up = depth + 1, above.get(up)
                rows.append({"region": key, "name": names[key], "depth": depth, "photos": len(held[key]), "said": sum(said for _, said in held[key]),
                             "days": len(days), "first": days[0] if days else None, "last": days[-1] if days else None})
            groups = [g for g in found["groups"] if g["map"] == chart["id"] and g["subject"] == subject]
            loose, apart = [g for g in groups if not g["apart"]], [g for g in groups if g["apart"]]
            out.append({"map": chart["id"], "title": chart["title"], "subject": subject, "captures": len(cards),
                        "placed": sum(bool(card["places"]) for card in cards.values()),
                        "said": sum(any(p["basis"] == "said" for p in card["places"]) for card in cards.values()),
                        "offered": sum(bool(card.get("offers")) for card in cards.values()),
                        "set_apart": sum(bool(card["apart"]) for card in cards.values()), "regions": rows,
                        "not_placed": {"photos": sum(len(g["ids"]) for g in loose), "groups": len(loose)},
                        "apart_not_placed": {"photos": sum(len(g["ids"]) for g in apart), "groups": len(apart)}})
    return out
