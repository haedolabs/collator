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
        yield {**photo_lapse.for_instrument(site, word), "modality": word, "views": [v for v in site["views"] if v.get("modality", "microscope") == word]}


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
            other_cores = set().union(*(other_seen for other_group, other_seen in sets if other_group is not group))
            extra = [row for row, basis in photos.get(key, ()) if (not confirmed or basis == "said")
                     and row["view"] not in excluded and (len(sets) == 1 or row["view"] in seen)]
            have = {row["view"] for row in extra}
            for site in group:
                for trial in site.get("lapse_trials", ()):
                    if (trial.get("located") and trial["view"] not in have and trial["view"] not in excluded
                            and trial["view"] not in other_cores and (not confirmed or trial.get("basis") == "said")):
                        have.add(trial["view"])
                        extra.append({k: trial[k] for k in (*FIELDS, "sharp", "modality", "trial_only") if k in trial})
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
    candidates = {}
    for row in extra:
        prev = candidates.get(row["view"])
        if prev is None or (prev.get("trial_only") and not row.get("trial_only")):
            candidates[row["view"]] = row
    offered, pending, omissions, omitted_frames, removed_rows = set(candidates), set(), {}, {}, {}
    visible_by_site, lined_by_site, unoffered_by_site, site_day_row = {}, {}, {}, {}
    for site in members:
        sid = site["id"]
        lapse = lapses.get(sid)
        # A clip may supply a better frame from the same source. Use one source list for pending, omitted and shown dates.
        visible = [*site["views"], *(v for v in site.get("lapse_trials", ()) if v["view"] in offered)]
        unoffered_by_site[sid] = {v["view"] for v in site.get("lapse_trials", ()) if v["view"] not in offered}
        allowed = {v["source"] for v in visible}
        visible_by_site[sid] = visible, allowed
        lined_by_site[sid] = {v["view"] for v in photo_lapse._dated(site)}
        if lapse and (not lapse["ready"] or lapse.get("behind")):
            waiting.append(sid)
            pending.update(v["day"] for v in visible if not v.get("trial_only"))
        instrument_days = {v["day"] for v in visible} if site.get("modality") else None
        for day, word in site.get("said_days", {}).items():
            if word == photo_lapse.OUT and (instrument_days is None or day in instrument_days):
                omissions.setdefault(day, sid)
        site_out = set(site.get("out_frames", ()))
        for view, day in site.get("out_frames", {}).items():
            if view not in unoffered_by_site[sid] and photo_lapse.parse_view(view)[0] in allowed and (instrument_days is None or day in instrument_days):
                omitted_frames.setdefault(view, sid)
        for view in visible:
            if view["day"] and not view.get("repeats"):
                prev = candidates.get(view["view"])
                if prev is None or (prev.get("trial_only") and not view.get("trial_only")):
                    candidates[view["view"]] = view
                cur = site_day_row.get((sid, view["day"]))
                if cur is None or (cur["view"] in site_out and view["view"] not in site_out):
                    site_day_row[sid, view["day"]] = view
    trial_only_views = {v for v, r in candidates.items() if r.get("trial_only")}
    for site in members:
        sid = site["id"]
        lapse = lapses.get(sid)
        _, allowed = visible_by_site[sid]
        unoffered = unoffered_by_site[sid]
        if not lapse or not lapse["ready"]:
            continue
        for row in lapse.get("removed", ()):
            if row["source"] in allowed and row["view"] not in unoffered:
                removed_rows.setdefault(row["view"], {**row, "site": omitted_frames.get(row["view"], sid), "said": True})
        for row in lapse["left_out"]:
            if row["source"] not in allowed or row["view"] in unoffered or (row["view"] in trial_only_views and not row["said"]):
                continue
            one = {**row, "site": sid}
            if row["said"] and not row.get("frame_out"):
                held.setdefault(row["day"], one)
            left.setdefault(row["day"], one)
        for key in ("pictures", "alternates"):
            for row in lapse.get(key, ()):
                if row["source"] not in allowed or row["view"] in unoffered:
                    continue
                if row["view"] in omitted_frames:
                    removed_rows.setdefault(row["view"], {**row, "site": omitted_frames[row["view"]], "said": True})
                    continue
                choices[row["day"]].append({**row, "site": sid, "mark": lapse["mark"], "from": "lapse", "preferred": key == "pictures"})

    for view, owner in omitted_frames.items():
        if view not in removed_rows and view in candidates and view in lined_by_site.get(owner, ()):
            r = candidates[view]
            removed_rows[view] = {**{k: r[k] for k in FIELDS}, "site": owner, "said": True, "of": 1, "frame": False}
    for r in removed_rows.values():
        if r["day"] not in choices and r["day"] not in omissions and r["day"] not in held:
            left[r["day"]] = {**{k: r[k] for k in FIELDS}, "site": r["site"], "why": "said", "said": True, "of": 1}

    # Placement can account for a missing date, but cannot establish a crop or light correction.
    for row in candidates.values():
        day = row["day"]
        if day in omissions:
            held.setdefault(day, {**{k: row[k] for k in FIELDS}, "site": omissions[day], "why": "said", "said": True, "of": 1})
        elif day and not row.get("trial_only") and day not in choices and day not in left:
            left[day] = {**{k: row[k] for k in FIELDS}, "site": None, "why": "new" if day in pending else "unaligned", "said": False, "of": 1}

    def quality(row):
        return not row["said"], not row["preferred"]

    left.update(held)
    options, photos = [], []
    for day, rows in sorted(choices.items()):
        if day in held:
            continue
        rows.sort(key=quality)
        # Several windows can select a still from the same clip.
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
    for row in shown:
        del row["preferred"]
    for before, after in zip(shown, shown[1:]):
        if _window(before) != _window(after):
            after["change"] = True
    ids = [s["id"] for s in members]
    missed = [left[d] for d in sorted(left)]
    removed = list(removed_rows.values())
    for day, sid in omissions.items():
        if day in left:
            own = site_day_row.get((sid, day))
            sample = (
                {**{k: own[k] for k in FIELDS}, "of": 1, "frame": False}
                if own is not None
                else {**{k: left[day][k] for k in FIELDS}, "of": left[day].get("of", 1), "frame": bool(left[day].get("frame"))}
            )
            removed.append({**sample, "site": sid, "said": True, "day_out": True})
    removed.sort(key=lambda r: (r["day"], bool(r.get("day_out")), r.get("when") or "", r.get("at_ms") or 0, r["view"]))
    parts = [ids, shown, missed, all_photos]
    if removed:
        parts.append([[r["view"], bool(r.get("day_out"))] for r in removed])
    mark = photo_lapse._digest(parts)[:12]
    considered = len({r["source"] for r in candidates.values() if r["day"] and not r.get("trial_only")}
                     | {r["source"] for r in photos} | {r["source"] for r in removed_rows.values()})
    return {"considered": considered, "lead": lead["id"], "modality": lead.get("modality"), "members": ids, "separate": separate, "ready": not waiting or len(options) >= photo_lapse.LEAST, "behind": bool(waiting), "waiting": waiting,
            "mark": mark, "first": shown[0]["day"] if shown else None, "last": shown[-1]["day"] if shown else None, "days": len(options) + len(left), "shown": len(options),
            "pictures": shown, "left_out": missed, "total": len(photos), "all_photos": all_photos,
            **({"removed": removed} if removed else {})}


def summaries(sites, pool, lapses, confirmed=False):
    out = defaultdict(list)
    if confirmed:
        sites = [s for s in sites if (s["place"] or {}).get("basis") == "said"]
    for members, photos, separate in groups(sites, pool, confirmed):
        made = plan(members, photos, lapses, separate)
        if made:
            brief = {k: made[k] for k in ("lead", "modality", "separate", "mark", "ready", "behind", "days", "shown", "total", "considered", "first", "last")}
            brief["pictures"] = len(made["pictures"])
            if brief["pictures"] >= photo_lapse.LEAST:
                brief["preview"] = {key: made["pictures"][0][key] for key in ("site", "view", "mark", "from")}
            for sid in made["members"]:
                out[sid].append(brief)
    return out
