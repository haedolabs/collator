"""Where on its subject each photo was taken, and the photos of one region over time.

A photo is placed by words already in the record, read with the map its package gives (region_maps.py), or with none by
the region names themselves, and where the record says nothing, by a model's reading of the picture on file
(photo_seen.py). What places a photo, strongest first:

    said    a person's reviewed observation names the region
    with    a person said it goes with a photo that is placed (photo_pairs.py)
    label   a model's draft names the region
    seen    a model shown the picture and the map's regions was sure of this one
    site    it is lined up with other views of one spot (photo_sites.py), a label or a person places that spot, and
            a second look says the photo is of the subject itself
    alike   the placed photos it looks most like agree on the region (photo_looks.py), and a second look at the picture
            names that region too
    near    it was taken within seconds of placed photos that agree, or in a sitting whose likeliest photo is placed, and
            no second look at the picture says otherwise. What is set apart takes no place from the time, and gives none: a
            thing is photographed next to one place and came from another

A photo none of these places is set apart where a second look says it shows no surface of the subject, but a loose thing or
something else altogether. So is one that a model's label places, where two looks agree that it shows a loose thing: the
label names what the thing was held against. A person's word brings either back, and what a person confirmed of a photo,
with a region or without, keeps it from being set apart by a look.

A label that names only a region with parts is narrowed to the part a model shown the picture was sure of. The place keeps
the label's rank and says what narrowed it. The part is that picture's alone: what takes its place from the photo, for the
time or for a person's word, takes the region the label names.

All of it is worked out again each time it is asked for, so it follows every new label and answer. A place by a site says
how sure it is, and is not lent to another photo by its time or its look. Nor is a place by a look, which names no side
and says which photos it rests on ("like"). One look-alike places nothing: a photo nobody placed is offered the region of
the one placed photo it looks most like, then that of a site a reading alone places, and the one a model shown it was less
sure of. Photos nobody placed are listed in the groups they were taken in, so one answer places a group.
A person's yes is a reviewed observation of the whole view, as any reviewed label is. A no is one entry in the log,
`elsewhere`, and outlasts every lead.
"""
from __future__ import annotations

import threading
from bisect import bisect_left, bisect_right
from collections import Counter

from . import CollatorError, addons, media, photo_looks, photo_pairs, photo_seen, records, region_maps, sources
from .locators import SOURCE_ID_RE
from .photo_areas import TOGETHER
from .rules import assistant_mode
from .workspace import open_workspace

FREE = ""          # the map of photos whose package gives none: a region is the name recorded for it
OFFER_AMONG = photo_looks.NEAREST  # a placed photo offers its region to one that has it among this many nearest
OFFER_WITHIN = 0.6  # and no farther from it than this
ALIKE = 3            # a look places a photo where this many of the placed photos it looks most like,
ALIKE_WITHIN = 0.6   # each no farther from it than this, agree on the region
ALIKE_AMONG = 32     # and are among this many nearest, placed or not
LENDERS = 6          # how many of its nearest placed photos a model is shown, to find those that count
SITE_LENDS = ("said", "with", "label")  # what a site's own place rests on when it places a view
SITE_OFFERS = ("seen", "heard", "matched")  # and when it only offers a view its place
SEEN_SURE = photo_seen.SURE  # how sure a model is of a region it places a photo in
SEEN_OFFER = 0.6             # and of one it only offers
SEEN_TWICE = 0.5             # and of one it offers where its second look agrees, as sure as SEEN_SURE
OWN = ("said", "with", "label")  # what places a photo without leaning on when it was taken
LABELED = ("said", "label")  # what a photo's own observations say of it
REGISTERED = "as registered"  # what is set apart by its registration; no kind of a map can have this name
WHY = {"apart": "set apart with no region", "restore": "took back setting apart on the map",
       "yes": "placed in this region by a person", "no": "said by a person not to show this region",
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

    def whole(self, region) -> bool:
        return False

    def sided(self, region) -> bool:
        return False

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


def _read(item, given, chart, *, include_unsided=False):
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
        if include_unsided:
            return places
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


def _set_apart(item, apart):
    """The kind a capture is set apart as: what its registration says stands before its labels."""
    capture = item["capture"]
    return REGISTERED if capture.get("no_region") or media.is_apart(capture) else apart


def _stands(item, chart, region, side):
    """The sides a place may not be, as a person said, or None when a person said the photo is elsewhere."""
    if item["capture"].get("no_region"):
        return None
    said, out = item.get("elsewhere", {}), []
    for key in (region, *chart.above(region)):
        for refused in said.get(key, {}):
            if not refused or refused == side:
                return None
            if side is None:
                out.append(refused)
    return None if chart.sides and set(out) >= set(chart.sides) else sorted(set(out))


def _narrowest(chart, places) -> list:
    """The places less each one that another is part of, unless its side is said of it alone."""
    return [p for p in places if not any(p["region"] in chart.above(q["region"]) and p["side"] in (None, q["side"]) for q in places)]


def _shared(chart, groups) -> list:
    """Keep exact places common to all the donors, else their narrowest shared regions. An exact place shared by
    only the first two must not rule out a wider one they share with the rest."""
    exact = set.intersection(*({(p["region"], p["side"]) for p in some} for some in groups))
    if exact:
        return [p for p in groups[0] if (p["region"], p["side"]) in exact]
    shared = None
    for some in groups:
        places = {}
        for p in some:
            for region in (p["region"], *chart.above(p["region"])):
                if not chart.whole(region):
                    places[region, None] = None
                    if p["side"] and chart.sided(region):
                        places[region, p["side"]] = None
        shared = list(places) if shared is None else [key for key in shared if key in places]
    sided = {region for region, side in shared if side}
    return _narrowest(chart, [{"region": r, "side": side} for r, side in shared if side or r not in sided])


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


def borne_out(chart, regions, read) -> list:
    """Those of `regions` a second look agrees with: it is of the subject itself, and names the region, one that holds it,
    or one within it."""
    named = read["region"]
    if read["of"] != photo_seen.SURFACE or named is None or chart.whole(named):
        return []
    return [region for region in regions if named in chart.under(region) or named in chart.above(region)]


def _seen(ws, state, charts, cards, metas, again):
    """Place a photo or clip the record does not place where a model shown it was sure it was taken. What it was less sure of
    is returned as offers, by source, with "twice" where its second look agrees (`again`, by source): two looks of one model
    agree on a wrong region too often to place a photo. What a second look says is of a loose thing is offered nothing. A
    model takes the side of the image for the subject's own, so no side is read."""
    asked = {sid: metas[sid] for sid, card in cards.items()
             if sid in metas and card["map"] != FREE and card["kind"] != "close" and not card["apart"] and not card["places"]}
    offers = {}
    for view, read in sorted(photo_seen.on_file(ws, asked, state).items()):
        sid = view.partition("#")[0]
        card, region = cards[sid], read["region"]
        chart = charts[card["map"]]
        if region is None or chart.whole(region):
            continue
        sure, second, both = read["sure"], again.get(sid), []
        if sure < SEEN_SURE and second is not None:
            if second["of"] != photo_seen.SURFACE:
                continue
            both = borne_out(chart, [region], second) if second["sure"] >= SEEN_SURE else []
            region = both[0] if both else region
        if sure < (SEEN_TWICE if both else SEEN_OFFER) or (place := _place(state[sid], chart, region, None, "seen")) is None:
            continue
        if sure >= SEEN_SURE:
            if region not in {p["region"] for p in card["places"]}:
                card["places"] = _narrowest(chart, [*card["places"], place])
        elif region not in {o["region"] for o in offers.get(sid, ())}:
            offers.setdefault(sid, []).append({**{k: v for k, v in place.items() if k != "basis"}, "sure": sure, **({"twice": True} if both else {})})
    return offers


def has_parts(card, chart):
    """The region a capture's labels place it in when they name one alone and it has parts, but is not the whole subject:
    what a picture shows of it can say which."""
    if card["map"] == FREE or card["kind"] == "close" or card["apart"] or [p["basis"] for p in card["places"]] != ["label"]:
        return None
    region = card["places"][0]["region"]
    return region if not chart.whole(region) and chart.narrows(region) else None


def _narrow(ws, state, charts, cards, metas):
    """Narrow a labeled region to the part a model shown the picture was sure of, where that was borne out. Else it is offered. A
    clip's stills must agree: on one part, or on parts each within the last."""
    within = {sid: region for sid, card in cards.items() if sid in metas and (region := has_parts(card, charts[card["map"]]))}
    read, offers = {}, {}
    for view, found in sorted(photo_seen.on_file(ws, {sid: metas[sid] for sid in within}, state, within).items()):
        if found["region"] and found["sure"] >= SEEN_OFFER:
            read.setdefault(view.partition("#")[0], []).append(found)
    for sid, some in read.items():
        chart, label = charts[cards[sid]["map"]], cards[sid]["places"][0]
        sure = [found for found in some if found["sure"] >= SEEN_SURE and found["borne_out"]]
        widest = min(sure or some, key=lambda found: (len(chart.above(found["region"])), found["sure"]))
        if any(widest["region"] not in (found["region"], *chart.above(found["region"])) for found in sure or some):
            continue
        part = _place(state[sid], chart, widest["region"], label["side"] if chart.sided(widest["region"]) else None, "label")
        if part is None:
            continue
        if sure:
            cards[sid]["places"] = [{**part, "narrowed": {"basis": "seen", "from": label["region"], "sure": widest["sure"]}}]
        else:
            offers[sid] = [{**{k: v for k, v in part.items() if k != "basis"}, "sure": widest["sure"]}]
    return offers


def _not_borne_out(ws, state, charts, cards, metas, again) -> list:
    """The photos labels alone place that no second look has checked, less those whose region has parts nobody has been
    asked about yet: a part that is borne out bears the label out too."""
    out = {sid: has_parts(card, charts[card["map"]]) for sid, card in cards.items()
           if sid in metas and sid not in again and card["map"] != FREE and card["kind"] == "photo" and not card["apart"] and [p["basis"] for p in card["places"]] == ["label"]
           and "narrowed" not in card["places"][0] and photo_looks.open_to(ws, metas[sid])}
    parts = {sid: region for sid, region in out.items() if region}
    asked = {view.partition("#")[0] for view in photo_seen.on_file(ws, {sid: metas[sid] for sid in parts}, state, parts)}
    return [sid for sid in out if sid not in parts or sid in asked]


def _things(ws, state, cards, metas, again) -> list:
    """Set apart what two looks agree is of a loose thing, whatever a model's labels say of it: they may name what the thing was
    held against. What a person placed stays. Returns the labeled photos whose first look is not on file yet."""
    doubted = {sid: metas[sid] for sid, read in again.items() if read["of"] == photo_seen.THING and not any(p["basis"] in ("said", "with") for p in cards[sid]["places"])}
    first = {view.partition("#")[0]: read for view, read in photo_seen.on_file(ws, doubted, state).items()} if doubted else {}
    for sid in doubted:
        if photo_seen.twice_a_thing(first.get(sid), again[sid]):
            cards[sid].update(of=photo_seen.THING, apart=photo_seen.THING, places=[])
    return [sid for sid in doubted if cards[sid]["places"] and "of" not in first.get(sid, {})]


def _confirmed(item, given, chart) -> bool:
    """Whether a person confirmed anything a capture shows, other than that it is of a kind set apart."""
    return any(row["status"] == "reviewed" and chart.locate((said := media.called(row, given))["region"], said["attributes"])["apart"] is None
               for row in media._rows(item))


def _of_it(again, sid) -> bool:
    """Whether a photo is of the subject itself, by a second look or by what a person confirmed of it (`index`)."""
    return again.get(sid, {}).get("of") == photo_seen.SURFACE


def _by_site(state, charts, cards, sites, again):
    """Place a photo nothing but the time places where the site it is lined up in is. The site's place then rests on its
    other views alone, and how sure the photo's is, is how sure the fit is.

    What is lent is the region the labels of those views name, as it is by the time; a part they were narrowed to is only
    offered. A side is taken only from a person's word on the site: nothing measured says how often another one is right.
    A photo of a loose thing lines up by what lies under it, so one takes a place, or an offer, only once a second look says
    it is of the subject itself, and one that look calls a thing gives none. A clip, which shows more than one spot, takes
    none from the site of a still.

    A site placed by a reading alone places none of its views: one wrong reading would place them all. Its region is
    returned as an offer, by source."""
    offers = {}
    for site in sites:
        place, chart = site["place"], charts.get(site["map"])
        if place["region"] is None or place["basis"] not in (*SITE_LENDS, *SITE_OFFERS) or chart is None:
            continue
        region, stands = place["region"], []
        for row in site["views"]:
            for own in cards[row["source"]]["places"] if row["source"] in cards else ():
                if own["basis"] != place["basis"] or own["region"] not in (place["region"], *chart.above(place["region"])):
                    continue
                stands.append(own["basis"] in ("said", "with") or row["source"] not in again or _of_it(again, row["source"]))
                if own["region"] in chart.above(region):
                    region = own["region"]
        if chart.whole(region) or stands and not any(stands):
            continue
        side = place["side"] if place["basis"] in ("said", "with") and chart.sided(region) else None
        for row in site["views"]:
            sid, fit = row["source"], row["fit"]
            card = cards.get(sid)
            if card is None or row["kind"] != "photo" or not fit or fit["basis"] == "window" or card["apart"] or card["map"] != site["map"]:
                continue
            if any(p["basis"] not in ("near", "site") for p in card["places"]) or not _of_it(again, sid):
                continue
            here, sure = [p for p in card["places"] if p["basis"] == "site"], round(fit["sure"], 2)
            if place["basis"] in SITE_OFFERS:
                if found := _place(state[sid], chart, region, None, "site"):
                    offers.setdefault(sid, []).append({**{k: v for k, v in found.items() if k != "basis"}, "site": site["id"], "sure": sure})
                continue
            if any(p["region"] == region and p["sure"] >= sure for p in here) or not (found := _place(state[sid], chart, region, side, "site")):
                continue
            card["places"] = _narrowest(chart, [*(p for p in here if p["region"] != region), {**found, "site": site["id"], "sure": sure}])
            if region != place["region"] and (part := _place(state[sid], chart, place["region"], None, "site")):
                card["offers"] = [{**{k: v for k, v in part.items() if k != "basis"}, "site": site["id"], "sure": sure}]
    return offers


def _together(state, charts, cards):
    """Photos and clips taken within seconds of each other were most likely taken of one place: one with no place of its
    own takes that of the placed one taken last before it and of the one taken first after it, as far as each is within
    those seconds of it, and where the two agree (`_shared`). A place taken this way is not passed on to the next. What is
    set apart takes none and gives none: its region says where the thing came from, not what is beside it."""
    lines = {}
    for sid, item in state.items():
        wall = photo_pairs._wall(item["capture"]["captured_at"])
        if wall is not None and cards[sid]["kind"] != "close":
            lines.setdefault((cards[sid]["map"], item["capture"]["subject"]), []).append((wall, sid))
    for rows in lines.values():
        rows.sort()
        by_time = {}
        for wall, sid in rows:
            if cards[sid]["places"] and not cards[sid]["apart"]:
                by_time.setdefault(wall, []).append(sid)
        times = list(by_time)
        for wall, sid in rows:
            if cards[sid]["places"] or cards[sid]["apart"]:
                continue
            at = bisect_left(times, wall)
            # A camera may stamp several different shots with the same second. Their identifiers give no order.
            near = [other for stamp in times[max(0, at - 1):bisect_right(times, wall) + 1]
                    if abs((stamp - wall).total_seconds()) <= TOGETHER for other in by_time[stamp]]
            if not near:
                continue
            places = _shared(charts[cards[sid]["map"]], [cards[other]["places"] for other in near])
            _lend(state, charts, cards[sid], sid, near[0], places, "near")


def _doubted(state, charts, cards, again) -> dict:
    """Take back a place that rests on the time alone where a second look at the picture does not bear it out, and return
    it as an offer, by source. Photos taken seconds apart are now and then of two places, or of a thing taken from one."""
    offers = {}
    for sid, read in again.items():
        card = cards[sid]
        if card["kind"] != "photo" or not card["places"] or any(p["basis"] != "near" for p in card["places"]):
            continue
        stands = borne_out(charts[card["map"]], [p["region"] for p in card["places"]], read)
        gone = [p for p in card["places"] if p["region"] not in stands]
        card["places"] = [p for p in card["places"] if p["region"] in stands]
        if not card["places"] and read["of"] == photo_seen.SURFACE:
            offers[sid] = [{key: value for key, value in p.items() if key not in ("basis", "from")} for p in gone]
    return offers


def _paired(ws, state, charts, cards, within):
    """A microscope image a person placed with a photo is of that photo's place. One nobody placed, and that is not set
    apart, takes the place of the likeliest photo of its sitting, as a lead."""
    for sid, card in cards.items():
        if card["kind"] != "close" or any(p["basis"] == "said" for p in card["places"]):
            continue
        for photo in photo_pairs._yes(state, sid):
            if cards[photo]["map"] == card["map"] and cards[photo]["places"]:
                _lend(state, charts, card, sid, photo, cards[photo]["places"], "with")
                break
    for group in photo_pairs.suggest(ws, within, state)["groups"]:
        photo = next((row["id"] for row in group["photos"] if not cards[row["id"]]["apart"]), None)
        for sid in group["images"] if photo else ():
            if not cards[sid]["places"] and not cards[sid]["apart"] and cards[photo]["map"] == cards[sid]["map"]:
                _lend(state, charts, cards[sid], sid, photo, cards[photo]["places"], "near")


def looked_at(cards, metas, ws) -> dict:
    """The photos whose look is compared: still pictures that show a region, and that this reader may read by pixel."""
    return {sid: metas[sid] for sid, card in cards.items()
            if card["kind"] != "clip" and not card["apart"] and sid in metas and photo_looks.open_to(ws, metas[sid])}


def _agreed(chart, rows, placed):
    """(the places the nearest `ALIKE` placed photos agree on, the farthest of them), or none. `rows` is a photo's
    nearest, `placed` gives the places of a photo that lends one. No side is named: a look does not tell one of a pair from the other."""
    lent = [(distance, some) for other, distance in rows if (some := placed(other))][:ALIKE]
    if len(lent) < ALIKE or lent[-1][0] > ALIKE_WITHIN:
        return [], None
    places = _shared(chart, [[{"region": r, "side": None} for r in dict.fromkeys(p["region"] for p in some)] for _, some in lent])
    return [p for p in places if not chart.whole(p["region"])], lent[-1][0]


def _lenders(cards, near, again) -> list:
    """The placed photos a second look has yet to say of whether they are of the subject itself, among those whose
    agreement would count for another that looks like them."""
    out = {}
    for sid, rows in near.items():
        card = cards.get(sid)
        if card is None or card["kind"] != "photo" or card["map"] == FREE or card["apart"] or "of" in card or card["places"]:
            continue
        owners = [other for other, distance in rows if distance <= ALIKE_WITHIN and other in cards and any(p["basis"] in OWN for p in cards[other]["places"])]
        out.update(dict.fromkeys(other for other in owners[:LENDERS] if other not in again))
    return sorted(out)


def _alike(ws, state, charts, cards, metas, again):
    """Offer a photo nobody placed the region of the placed photo it looks most like, and say which pairs of such photos
    look most like each other. Where the nearest placed ones agree, and the second look at the picture (`again`, by
    source) names that region too, the photo is placed there, with how alike they look ("sure") and the photos that
    agreed ("like"), nearest first. A photo labeled with a region may show a loose thing held there, so only those a second
    look says are of the subject itself count. Returns how many were compared, the pairs, and `_lenders`."""
    kept = photo_looks.on_file(ws, looked_at(cards, metas, ws))
    keys = {sid: (cards[sid]["map"], cards[sid]["subject"], cards[sid]["kind"]) for sid in kept}
    near, pairs = photo_looks.table(ws, kept, keys, ALIKE_AMONG), []
    for sid, rows in near.items():
        card = cards.get(sid)
        if card is None or card["places"] or not rows or "of" in card:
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
    for sid, rows in near.items():
        card, read = cards.get(sid), again.get(sid)
        if card is None or any(p["basis"] != "near" for p in card["places"]) or card["kind"] != "photo" or card["map"] == FREE or read is None:
            continue
        chart = charts[card["map"]]
        lent = {other: places for other, _ in rows if other in cards and _of_it(again, other) and (places := [p for p in cards[other]["places"] if p["basis"] in OWN])}
        agreed, distance = _agreed(chart, rows, lambda other: lent.get(other, []))
        like = [other for other, _ in rows if other in lent][:ALIKE]
        # A look does not tell one of a pair from the other, so the place names no side.
        places = [{**place, "like": like, "sure": round(1 - distance ** 2 / 2, 2)}
                  for region in dict.fromkeys(borne_out(chart, [p["region"] for p in agreed], read))
                  if (place := _place(state[sid], chart, region, None, "alike", like[0]))]
        # A look names no side and may agree only on a wider place. Keep the more precise time reading in either case.
        if places and all(not old["side"] and any(p["region"] in chart.under(old["region"]) for p in places) for old in card["places"]):
            card["places"] = _narrowest(chart, places)
            card.pop("offers", None)
    return len(near), pairs, _lenders(cards, near, again)


def _offered(*some) -> list:
    """These offers in order, each region once."""
    out = {}
    for offer in (offer for offers in some for offer in offers):
        out.setdefault(offer["region"], offer)
    return list(out.values())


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
            lines.setdefault((card["map"], card["subject"], card["kind"] == "close", card["apart"], card.get("no_region")), []).append((wall, sid))
    for walls in photos.values():
        walls.sort()
    for (_, subject, close, _, _), rows in lines.items():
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
    """The captures on the map for this reader and the count kept from an assistant by a fence."""
    state = media._state(ws) if state is None else state
    metas, hidden = {}, 0
    for meta in sources.list_sources(ws):
        if meta["id"] not in state or meta.get("superseded_by"):
            continue
        if media._hidden(ws, meta):
            hidden += 1
        elif not state[meta["id"]].get("mistake"):
            metas[meta["id"]] = meta
    return metas, hidden


@addons.settled()
def index(ws, metas=None, state=None, within=photo_pairs.WITHIN, seen=True, sites=None) -> dict:
    """Every capture this reader is shown with the regions it is placed in, the maps they are read with, and the groups
    of captures nobody placed. `metas` gives the sources to show; left out, it is all an assistant may see, or all.
    `seen` false leaves out what a model read from the pictures. `sites`, the "sites" of photo_sites.index over the same
    sources, places the photos lined up in them; left out, no photo is placed by its site.

    A capture is {"map", "subject", "kind", "apart", "places", "offers"}. One set apart by its registration is `REGISTERED`,
    and nothing reads its pixels here: only what is said or labeled of it says where it came from. A photo nothing places, and a second look says is
    of no surface of the subject, is set apart: its "apart" and its "of" are "thing" or "other". So is a photo that no
    person placed, where two looks agree that it is of a loose thing. One a person confirmed anything of is not. "unchecked" are the labeled photos still to be looked at
    for that, or before their look may count for another (photo_reading.py)."""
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
        places = [p for region, side, basis in places if (p := _place(item, chart, region, side, basis))]
        cards[sid] = {"map": name, "subject": item["capture"]["subject"], "kind": _kind(item), "apart": _set_apart(item, apart),
                      "places": _narrowest(chart, places)}
        if item["capture"].get("no_region"):
            cards[sid]["no_region"] = True
    asked = {sid: metas[sid] for sid, card in cards.items() if card["map"] != FREE and card["kind"] == "photo" and not card["apart"]}
    again = photo_seen.seconds(ws, asked, state) if seen else {}
    for sid, read in list(again.items()):
        if read["of"] != photo_seen.SURFACE and _confirmed(state[sid], given, charts[cards[sid]["map"]]):
            again[sid] = {**read, "of": photo_seen.SURFACE, "region": None, "sure": 0.0}  # a person's word stands before this look, which stays on file as it was given
    things = _things(ws, state, cards, metas, again)
    unsure = _seen(ws, state, charts, cards, metas, again) if seen else {}
    _together(state, charts, cards)
    for sid, offers in _doubted(state, charts, cards, again).items():
        unsure.setdefault(sid, []).extend(offers)
    by_site = _by_site(state, charts, cards, sites or [], again)
    for sid, read in again.items():
        if read["of"] != photo_seen.SURFACE and not cards[sid]["places"]:
            cards[sid].update(of=read["of"], apart=read["of"])
    _paired(ws, state, charts, cards, within)
    compared, pairs, unchecked = _alike(ws, state, charts, cards, metas, again)
    for sid in dict.fromkeys((*by_site, *unsure)):
        if not cards[sid]["places"] and not cards[sid]["apart"]:
            cards[sid]["offers"] = _offered(cards[sid].get("offers", []), by_site.get(sid, []), unsure.get(sid, []))
    for sid, offers in (_narrow(ws, state, charts, cards, metas) if seen else {}).items():
        cards[sid]["offers"] = offers
    if seen:
        unchecked = sorted({*unchecked, *things, *_not_borne_out(ws, state, charts, cards, metas, again)})
    used = {card["map"] for card in cards.values()}
    counts, by_subject = {name: Counter() for name in used}, {name: {} for name in used}
    for card in cards.values():
        for tally in (counts[card["map"]], by_subject[card["map"]].setdefault(card["subject"], Counter())):
            tally["photos"] += 1
            tally["placed"] += bool(card["places"])
            tally["said"] += any(p["basis"] == "said" for p in card["places"])
            tally["seen"] += any(p["basis"] == "seen" for p in card["places"])
            tally["site"] += any(p["basis"] == "site" for p in card["places"])
            tally["not_of_it"] += "of" in card
            tally["registered_apart"] += card["apart"] == REGISTERED
            tally["narrowed"] += any("narrowed" in p for p in card["places"])
            tally["apart"] += bool(card["apart"])
            tally["loose"] += not card["places"] and not card["apart"]
            tally["alike"] += any(p["basis"] == "alike" for p in card["places"])
            tally["offered"] += bool(card.get("offers")) and not card["places"]
    wanted = len(looked_at(cards, metas, ws))
    closed = sum(card["kind"] != "clip" and not card["apart"] for card in cards.values()) - wanted
    return {"maps": [{"id": name, **charts[name].shown(), "counts": dict(counts[name]),
                      "by_subject": {subject: dict(tally) for subject, tally in sorted(by_subject[name].items())}}
                     for name in sorted(used, key=lambda n: (n == FREE, n))],
            "photos": cards, "groups": _loose(state, cards, pairs), "unchecked": unchecked, "looks": {"compared": compared, "of": wanted, "closed": closed}}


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


def _region_choice(ws, sid, capture, apart, why, by=None):
    """Keep the map choice separate from a package or subject's set_apart default."""
    capture = dict(capture)
    if apart:
        capture["no_region"] = True
    else:
        capture.pop("no_region", None)
    return media._entry(ws, sid, "capture", capture, why, by)


def answer(ws, ids, region, side=None, said="yes", why=None, by=None) -> dict:
    """A person's word on where photos and clips were taken. Yes places each in the region, as a reviewed observation of
    its whole view. No says it is elsewhere: no label, time, or look places it there again. None takes back what a person
    said of that region alone. A capture that is set apart, as material is, stays so: a yes says where it came from.

    `undo` in what is returned holds the answers that take this one back, given in that order: the word taken back,
    then each yes a no removed, then each no a yes removed. An explicit choice of no region holds even against
    a confirmed place until it is taken back or a person gives the picture a new place."""
    _person()
    if said in ("apart", "restore") and (region is not None or side is not None):
        raise CollatorError("Setting pictures apart takes no region or side.")
    if said not in tuple(WHY):
        raise CollatorError("Answer yes or no, or take the answer back.")
    why = records._why(why or WHY[said])
    ids = list(dict.fromkeys(ids))
    if not ids or any(not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give the source ID (src-…) of each photo.")
    out = {"region": None, "side": None, "answer": said, "changed": 0, "already": 0}
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        if said in ("apart", "restore"):
            apart = said == "apart"
            changed = []
            for sid in ids:
                if sid not in state or state[sid].get("mistake") or sources.load_meta(ws, sid).get("superseded_by"):
                    raise CollatorError("This picture is no longer on the map.")
                if bool(state[sid]["capture"].get("no_region")) != apart:
                    changed.append(sid)
            records._append_batch(ws, [_region_choice(ws, sid, state[sid]["capture"], apart, why, by) for sid in changed])
            back = {"ids": changed, "region": None, "side": None, "answer": "restore" if apart else "apart"}
            return {**out, "changed": len(changed), "already": len(ids) - len(changed), "undo": [back] if changed else []}
        given, charts, free = media.names(ws), region_maps.installed(ws), _Free()
        entries, pending, asked, back, restore_apart = [], [], [], [], []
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

            rejected = set()

            def leave(key, at, answer):
                for row, places in _plain_places(item, given, chart, key, at):
                    if row in rejected:
                        continue
                    rejected.add(row)
                    media._review(ws, row, {}, "rejected", why, by, None, entries, pending)
                    for where, was in places:  # Restoring a placement also requires restoring any exclusions it would clear.
                        later.extend([(1, where, was), *((2, *no) for no in _contradicted(chart, refused, where, was))])
                held = (at or "") in refused.get(key, {})
                if (answer == "no") != held:
                    entries.append(media._entry(ws, sid, "elsewhere", {"region": key, "side": at, "answer": answer}, why, by))
                    later.append((0 if answer == "no" else 2, key, at))

            if said == "yes":
                moving = item["capture"].get("no_region", False)
                # The map shows only the more specific side, but a move must also retire the earlier whole region.
                apart, own = _read(item, given, chart, include_unsided=moving)
                if moving:
                    leaving = [(old, was) for old, was, basis in own if basis == "said"
                               and (key not in chart.under(old) or was and at and was != at)]
                    for old, was in leaving:
                        if was and (old, None) in leaving:
                            continue
                        # An exclusion covers its descendants on the same side and must lift with its parent.
                        if not any((parent, side) in leaving for parent in chart.above(old) for side in (None, was)):
                            leave(old, was, "no")
                    own = [(r, s, basis) for r, s, basis in own if r == key]
                    entries.append(_region_choice(ws, sid, item["capture"], False, why, by))
                    restore_apart.append(sid)
                for where, no in _contradicted(chart, refused, key, at):
                    entries.append(media._entry(ws, sid, "elsewhere", {"region": where, "side": no or None, "answer": None}, why, by))
                    later.append((2, where, no))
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
                leave(key, at, said)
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
    if restore_apart:
        out["undo"].append({"ids": restore_apart, "region": None, "side": None, "answer": "apart"})
    return out


def catch_up(ws, only=None, progress=None) -> dict:
    """Make the look prints still missing, of every photo that shows a region or of `only` those sources."""
    state = media._state(ws)
    metas, _ = visible(ws, state)
    given, free = media.names(ws), _Free()
    charts = {**region_maps.installed(ws), FREE: free}
    cards = {sid: {"kind": _kind(state[sid]), "apart": _set_apart(state[sid], _read(state[sid], given, _chart(state[sid], charts, free)[1])[0])}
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
    than their place; apart from both where either has no date; and by how far apart the two look. `agreed` asks the same
    of the region the nearest `ALIKE` agree on that a second look says are of the subject itself, those taken within
    seconds of it left out, for the photos a second look bears it out for."""
    state = media._state(ws)
    metas, hidden = visible(ws, state)
    if subject is not None:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == subject}
    found = index(ws, metas, state, within)
    cards, charts = found["photos"], {**region_maps.installed(ws)}
    own = {sid: {(p["region"], p["side"]) for p in card["places"] if p["basis"] in LABELED} for sid, card in cards.items()}
    kept = photo_looks.on_file(ws, looked_at(cards, metas, ws))
    near = photo_looks.table(ws, kept, {sid: (cards[sid]["map"], cards[sid]["subject"], cards[sid]["kind"]) for sid in kept}, ALIKE_AMONG)
    again = photo_seen.seconds(ws, {sid: metas[sid] for sid in kept}, state)
    day = lambda sid: (state[sid]["capture"]["captured_at"] or "")[:10]  # noqa: E731
    tally = lambda: {"same": 0, "within": 0, "other": 0}  # noqa: E731
    out = {"asked": 0, "none_near": 0, "same_day": tally(), "another_day": tally(), "undated": tally(), "side_same": 0, "side_other": 0, "fenced": hidden, "agreed": tally(),
           "by_distance": [{"up_to": step, **tally()} for step in (0.2, 0.3, 0.4, 0.5, 0.6, None)]}
    for sid, rows in near.items():
        if not rows or not own.get(sid):
            continue
        out["asked"] += 1
        if (chart := charts.get(cards[sid]["map"])) is not None:
            wall = photo_pairs._wall(state[sid]["capture"]["captured_at"])

            def lent(other, wall=wall):
                at = photo_pairs._wall(state[other]["capture"]["captured_at"])
                beside = wall is not None and at is not None and abs((at - wall).total_seconds()) <= TOGETHER
                return [] if beside or not own.get(other) or not _of_it(again, other) else cards[other]["places"]

            both = set(borne_out(chart, [p["region"] for p in _agreed(chart, rows, lent)[0]], again[sid])) if sid in again else set()
            if both:
                mine = {r for r, _ in own[sid]}
                out["agreed"]["same" if both & mine else "within" if any(a in chart.above(b) or b in chart.above(a) for a in both for b in mine) else "other"] += 1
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
                        "seen": sum(any(p["basis"] == "seen" for p in card["places"]) for card in cards.values()),
                        "site": sum(any(p["basis"] == "site" for p in card["places"]) for card in cards.values()),
                        "alike": sum(any(p["basis"] == "alike" for p in card["places"]) for card in cards.values()),
                        "not_of_it": sum("of" in card for card in cards.values()),
                        "registered_apart": sum(card["apart"] == REGISTERED for card in cards.values()),
                        "narrowed": sum(any("narrowed" in p for p in card["places"]) for card in cards.values()),
                        "offered": sum(bool(card.get("offers")) and not card["places"] for card in cards.values()),
                        "set_apart": sum(bool(card["apart"]) for card in cards.values()), "regions": rows,
                        "not_placed": {"photos": sum(len(g["ids"]) for g in loose), "groups": len(loose)},
                        "apart_not_placed": {"photos": sum(len(g["ids"]) for g in apart), "groups": len(apart)}})
    return out
