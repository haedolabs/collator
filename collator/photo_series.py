"""One timeline per place. A change of window is a transition, never evidence that two crops line up."""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from . import photo_lapse, photo_sites

FIELDS = ("view", "source", "at_ms", "kind", "when", "day")


def _key(row, place):
    return row["map"], row["subject"], place["region"], place.get("side"), row.get("modality", "microscope") if row["kind"] == "close" else None


def gather(placed, state):
    """The dated pictures of each exact place, before a best one is chosen. Only the visible state is passed in."""
    photos, apart = defaultdict(list), defaultdict(set)
    for row in placed:
        if row["why"]:
            continue
        for place in row["places"]:
            if not place.get("region"):
                continue
            photos[_key(row, place)].append(({k: row[k] for k in (*FIELDS, "sharp", "modality") if k in row}, place["basis"]))
    for item in state.values():
        for view, words in photo_sites._said(item).items():
            for other, answer in words.get("said", {}).items():
                if answer == "apart":
                    apart[view].add(other)
                    apart[other].add(view)
    return photos, apart


def _instruments(site):
    if site["kind"] != "close":
        yield site
        return
    for word in site.get("modalities") or ("microscope",):
        yield {**site, "modality": word, "views": [v for v in site["views"] if v.get("modality", "microscope") == word]}


def groups(sites, pool, confirmed=False):
    """A person can distinguish two spots on one part of a map. In that case only their own views identify them."""
    photos, apart = pool["series"]
    by = defaultdict(list)
    for site in sites:
        place = site["place"] or {}
        placed = place.get("region") and not place.get("conflict") and (not confirmed or place["basis"] == "said")
        for subset in _instruments(site):
            if placed:
                by[_key(subset, place)].append(subset)
            else:
                # Without a shared placement the site can still show its own history.
                yield [subset], [], True
    for key, members in by.items():
        sets = []
        for site in sorted(members, key=lambda s: (s["number"], s["id"])):
            core = {v["view"] for v in site["views"] if v["core"]}
            refused = {other for v in core for other in apart.get(v, ())}
            for group, seen in sets:
                if not refused.intersection(seen):
                    group.append(site)
                    seen.update(core)
                    break
            else:
                sets.append(([site], core))
        for group, seen in sets:
            excluded = {other for v in seen for other in apart.get(v, ())}
            extra = [row for row, basis in photos.get(key, ()) if (not confirmed or basis == "said")
                     and row["view"] not in excluded and (len(sets) == 1 or row["view"] in seen)]
            yield group, extra, len(sets) > 1


def _span(lapse):
    return (date.fromisoformat(lapse["last"]) - date.fromisoformat(lapse["first"])).days if lapse.get("pictures") else 0


def _window(row):
    return (row["site"], row["from"]) if row["site"] else None


def _choose(options):
    """One picture a day. Among equally suitable views, minimize window changes across the entire run."""
    costs, paths = {}, []
    for rows in options:
        best = min(costs, key=costs.get) if costs else None
        now, parents = {}, {}
        for rank, row in enumerate(rows):
            key = _window(row)
            if key in now:
                continue
            prev = best
            if key is not None and key in costs and costs[key] <= (costs[best][0] + 1, costs[best][1]):
                prev = key
            changes, weight = costs[prev] if costs else (0, 0)
            now[key] = (changes + (prev != key), weight + rank)
            parents[key] = (row, prev)
        paths.append(parents)
        costs = now
    chosen = []
    if costs:
        key = min(costs, key=costs.get)
        for parents in reversed(paths):
            row, key = parents[key]
            chosen.append(row)
    return chosen[::-1]


def plan(group, extra, lapses, separate=False, all_photos=False):
    """Derive playback from the same placements and cached crops as the strip. Each picture keeps its own address."""
    def rank(site):
        lapse = lapses.get(site["id"]) or {}
        return (site["kind"] == "close", -len(lapse.get("pictures", ())), -_span(lapse), -site["days"], site["number"], site["id"])

    members = sorted(group, key=rank)
    lead = members[0]
    choices, left, held, waiting = defaultdict(list), {}, {}, []
    excluded = set()
    assigned = {v["view"] for v in extra}
    for site in members:
        sid = site["id"]
        lapse = lapses.get(sid)
        if lapse and (not lapse["ready"] or lapse.get("behind")):
            waiting.append(sid)
        mixed = len(site.get("modalities", {})) > 1
        allowed = {v["view"] for v in site["views"]}
        if lapse and lapse["ready"]:
            for row in lapse["pictures"]:
                if mixed and row["view"] not in allowed:
                    continue
                choices[row["day"]].append({**row, "site": sid, "mark": lapse["mark"], "from": "lapse"})
            for row in lapse["left_out"]:
                if mixed and row["view"] not in allowed:
                    continue
                one = {**row, "site": sid}
                # Never substitute another view for a person's choice that is pending or unreadable.
                if row["said"]:
                    held.setdefault(row["day"], one)
                if row["why"] in ("lost", "unread"):
                    excluded.add(row["view"])
                left.setdefault(row["day"], one)
        for view in site["views"]:
            if not view["day"] or view.get("repeats"):
                continue
            day = view["day"]
            word = site.get("said_days", {}).get(day)
            if word == photo_lapse.OUT:
                held.setdefault(day, {**{k: view[k] for k in FIELDS}, "site": sid, "why": "said", "said": True, "of": 1})
                continue
            # A clip supplies a representative still, not every frame from the scan.
            if view["kind"] == "still" and view["view"] not in assigned and not view.get("best_of_day") and word != view["view"]:
                continue
            if not view["fit"] and view["view"] != site["anchor"]:
                if view["view"] not in assigned:
                    choices[day].append({**{k: view[k] for k in FIELDS}, "site": None, "from": "whole", "said": False,
                                         "sharp": view.get("sharp") or 0, "frame": False})
                continue
            choices[day].append({**{k: view[k] for k in FIELDS}, "site": sid, "from": "site",
                                 "fit": view["fit"], "window": site["window"]["close"], "best": bool(view.get("best_of_day")),
                                 "sharp": view.get("sharp") or 0, "said": word == view["view"], "frame": False})
    for row in extra:
        choices[row["day"]].append({**row, "from": "whole", "site": None, "said": False, "frame": False})

    def quality(row):
        return (not row["said"], {"lapse": 0, "site": 1, "whole": 2}[row["from"]])

    left.update(held)
    options, photos = [], []
    for day, rows in sorted(choices.items()):
        if day in held:
            continue
        rows = [r for r in rows if r["from"] == "lapse" or r["view"] not in excluded]
        if not rows:
            continue
        rows.sort(key=lambda r: (quality(r), not r.get("best"), -r.get("sharp", 0)))
        # A refined frame, a site still and a whole view can represent the same clip.
        distinct = {}
        for r in rows:
            distinct.setdefault(r["source"], r)
        for r in rows:
            r["of"] = len(distinct)
        options.append([r for r in rows if quality(r) == quality(rows[0])])
        photos.extend(sorted(distinct.values(), key=lambda r: (r["when"], r["at_ms"] or 0, r["view"])))
        left.pop(day, None)
    if len(options) + len(left) < 2:
        return None
    shown = photos if all_photos else _choose(options)
    for before, after in zip(shown, shown[1:]):
        if not before["site"] or _window(before) != _window(after):
            after["change"] = True
    ids = [s["id"] for s in members]
    missed = [left[d] for d in sorted(left)]
    mark = photo_lapse._digest([ids, shown, missed, all_photos])[:12]
    return {"lead": lead["id"], "modality": lead.get("modality"), "members": ids, "separate": separate, "ready": True, "behind": bool(waiting), "waiting": waiting,
            "mark": mark, "first": shown[0]["day"] if shown else None, "last": shown[-1]["day"] if shown else None, "days": len(options) + len(left), "shown": len(options),
            "pictures": shown, "left_out": missed, "total": len(photos), "all_photos": all_photos}


def summaries(sites, pool, lapses, confirmed=False):
    out = defaultdict(list)
    if confirmed:
        sites = [s for s in sites if (s["place"] or {}).get("basis") == "said"]
    for members, photos, separate in groups(sites, pool, confirmed):
        made = plan(members, photos, lapses, separate)
        if made:
            brief = {k: made[k] for k in ("lead", "modality", "separate", "mark", "ready", "behind", "days", "shown", "total", "first", "last")}
            brief["pictures"] = len(made["pictures"])
            for sid in made["members"]:
                out[sid].append(brief)
    return out
