"""Local media intake, visual review, matching, and a read-only JSON dataset for comparison apps."""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections import Counter

from . import CollatorError, addons, media, sources
from .out import emit


def _changes(values):
    out = {}
    for arg in values or []:
        key, sep, value = arg.partition("=")
        if not sep or not key:
            raise CollatorError("--set takes one visual label FIELD=VALUE, such as region=panel.")
        if key == "box":
            value = _box(value or "null")
        out[key] = value
    return out


CHOOSE_HOW = "Choose them on the page (collator page, then Photos), or with: collator media choose"


def _box(text):
    try:
        return json.loads(text)
    except ValueError:
        raise CollatorError("Give the box as a JSON array [left,top,width,height].") from None


def show_rows(rows):
    for r in rows:
        name = " ".join(v for v in (r["region"], r["label"]) if v)
        detail = f" · detail {r['detail_id']}" if r["detail_id"] else ""
        detail += f" · in {r['area']['name']}" if r.get("area") and r["area"]["name"] else ""
        print(f"{r['id']}  [{r['status']} {r['level']}]  {r['subject']}  {r['observed_at'] or 'undated'}  {name}{detail}")
        attributes = [f"{key}: {value}" for key, value in r["attributes"].items() if value]
        if attributes:
            print("  " + "; ".join(attributes))
        print(f"  {r['preview_path']}" + (f"  box {r['box']}" if r["box"] else ""))


def show_matches(result, asked):
    kinds = f"{result['marked']} marked" + (f", {result['found_places']} places nobody marked" if result["found_places"] else "")
    print(f"{result['kind']} · {result['compared']} compared ({kinds}); smaller distance is a closer look.")
    if result.get("lead") and result["matches"]:
        print(f"The next candidate is {result['lead']:.2f} times as far as the first.")
    for m in result["matches"]:
        what = " ".join(x for x in (m["region"], m["label"]) if x)
        when = (m["captured_at"] or "undated")[:10]
        if m["found"]:
            kind = ("where its neighbors put it (nothing was found there)" if m.get("predicted") else
                    f"a model's mark, not reviewed ({m['draft_id']})" if m.get("draft_id") else "a place nobody marked")
            print(f"{m['rank']:3d}. {kind}, in {m['place']}  {when}  distance {m['distance']:.4f}")
        else:
            linked = f"  detail {m['detail_id']}" if m["detail_id"] else ""
            print(f"{m['rank']:3d}. {m['id']}  [{m['status']}]  {when}  {what}{linked}  distance {m['distance']:.4f}")
        if m.get("pattern"):
            print(f"       {m['pattern']['agree']} of {m['pattern']['of']} neighboring details agree on this place.")
        if m.get("same_detail") is False:
            print("       Linked as another detail.")
        print(f"       {m['preview_path'] or 'no view'}  box {json.dumps(m['box'])}")
        if m.get("same_detail") is None:
            from .visual_match import link_command

            how = "To review and link the model's mark" if m.get("draft_id") else "To mark and link it" if m["found"] else "To link it"
            print(f"       {how}: {link_command(asked, m)}")
    for item in result["skipped"]:
        print(f"  Not compared: {item.get('id') or item.get('place')}: {item['reason']}")
    if result.get("page"):
        print(f"The page: {result['page']}")
    if not result["matches"]:
        print("Nothing to compare with yet. Candidates are reviewed observations; add --include-drafts for a model's labels.")


def _measure_with(out, subject):
    commands = [f"collator {command} --subject {shlex.quote(subject)}" for command in out.get("measure_with", ())]
    return ": " + "; ".join(commands) if commands else "."


def counter(verb):
    """Say how far a long run has come, on a terminal only, every 50 items and at the end."""
    if not sys.stderr.isatty():
        return None
    done = [0]

    def step(total):
        done[0] += 1
        if done[0] % 50 == 0 or done[0] == total:
            print(f"\r{verb} {done[0]:,} of {total:,}", end="\n" if done[0] == total else "", file=sys.stderr, flush=True)
    return step


def _grouped(step):
    """Turn a counter of single items into one told how many are done after each group."""
    if step is None:
        return None
    seen = [0]

    def told(done, total):
        while seen[0] < done:
            seen[0] += 1
            step(total)
    return told


def _compared(ws, only=None) -> dict:
    """Compare by their look the photos not compared yet, saying how far it is on a terminal."""
    from . import photo_regions

    step = None
    if sys.stderr.isatty():
        def step(done):
            print(f"\rCompared {done:,}", end="", file=sys.stderr, flush=True)
    out = photo_regions.catch_up(ws, only, step)
    if step and (out["made"] or out["errors"]):
        print(file=sys.stderr)
    return out


def _show_compared(looks):
    if looks["made"]:
        print(f"Compared by their look: {looks['made']} photo(s). Where each was taken, as far as the record says: collator media regions")
    if looks["errors"]:
        print(f"Could not be compared by their look: {len(looks['errors'])}.")


PLACED = {"said": "a person said so", "with": "from the photo it goes with", "label": "from a model's label", "seen": "read from the picture by a local model",
          "alike": "from the placed photos it looks most like, where a local model's second look names the region too",
          "near": "from the time it was taken", "heard": "named aloud in the clip"}
JOINED = {"fit": "its marks match", "sitting": "taken seconds apart", "pair": "goes with a picture taken here", "person": "a person said so"}


def _placed(place, name):
    """What places it, in words. `name` gives the name of a region."""
    narrowed = place.get("narrowed")
    return PLACED.get(place["basis"], "as read") + (f", which says {name(narrowed['from'])}, narrowed to this part by a local model's reading of the picture" if narrowed else "")


def _sites(ws, subject=None, series=False):
    """The sites this reader is shown, the state they rest on, and how many sources a fence keeps from an assistant."""
    from . import page_sites, photo_regions, photo_sites

    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    if subject:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == subject}
    found = photo_sites.index(ws, metas, state)
    sites = page_sites.narrowed(ws, page_sites.worded(found["sites"], state), metas, state)
    if series:
        from . import page_days

        found = {**found, "days": page_days.gathered(ws, sites, metas, {sid: state[sid] for sid in metas})}
    return {**found, "sites": sites}, hidden


def _count_line(site):
    counts = [("photo", site["counts"].get("photo")), ("clip still", site["counts"].get("still")),
              *((f"{word} image", n) for word, n in site.get("modalities", {}).items())]
    return ", ".join(f"{n:,} {name}(s)" for name, n in counts if n)


def _image_line(state, images):
    """How many microscope images there are, by the word each was registered as."""
    from . import photo_pairs

    return ", ".join(f"{n} {word} image(s)" for word, n in Counter(photo_pairs.word(state[sid]) for sid in images).most_common())


def _span(first, last):
    return "no date" if not first else first if first == last else f"{first} to {last}"


def _show_counts(values, indent="  "):
    for key, value in values.items():
        if isinstance(value, dict):
            print(f"{indent}{str(key).replace('_', ' ')}:")
            _show_counts(value, indent + "  ")
        elif isinstance(value, (str, int, float)) or value is None:
            print(f"{indent}{str(key).replace('_', ' ')}: {format(value, ',') if type(value) is int else value}")


def show_sites(ws, a):
    from . import photo_sites

    made = None
    if a.prepare:
        step = None
        if sys.stderr.isatty():
            def step(done, of):
                print(f"\rLined up {done:,} of {of:,}", end="", file=sys.stderr, flush=True)
        made = photo_sites.catch_up(ws, progress=step)
        if step:
            print(file=sys.stderr)
    if a.evaluate:
        out = photo_sites.evaluate(ws, a.subject or None)
        if not emit(a, out):
            print("How the sites hold against what is known: photos of one sitting, and a person's answers.")
            _show_counts(out)
        return
    found, hidden = _sites(ws, a.subject)
    if emit(a, {**found, "fenced": hidden, **({"prepared": made} if made is not None else {})}):
        return
    n, own = found["counts"], sum(site["counts"].get("by_window", 0) for site in found["sites"])
    print(f"{n['sites']:,} site(s), {n['placed_sites']:,} of them placed; {n['in_sites']:,} of {n['views']:,} view(s) are in one, {n['lined_up'] - own:,} lined up" + (f", {own:,} placed by their own site's window" if own else "") + ".")
    if n.get("by_place") or n.get("sites_by_place"):
        print(f"Found through their region: {n['by_place']:,} view(s) added to sites, and {n['sites_by_place']:,} site(s) made of such views.")
    for site in sorted(found["sites"], key=lambda s: (s["subject"], not s["place"]["region"], s["name"], s["kind"] != "photo", -s["days"], s["id"])):
        print(f"  {site['id']}  {site['name']}  {site['subject']}  {site['days']} day(s), {_span(site['first'], site['last'])}: {_count_line(site)}"
              + ("; it may be the same place as " + ", ".join(o["site"] for o in site["offers"]) if site["offers"] else ""))
    clips = found["readings"].get("clips", 0)
    beside = found["readings"].get("by_place", 0)
    done, of = found["readings"]["done"], found["readings"]["of"] - clips - beside
    if beside:
        print(f"{beside:,} {photo_sites.BY_PLACE}. To compare them: collator media sites --prepare")
    if done < of:
        print(f"Read for this so far: {done:,} of {of:,}. The rest: collator media sites --prepare")
    if clips:
        from . import photo_auto

        print(f"{photo_auto.clips_line(clips)}: collator media auto")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def _site(found, site):
    for one in found["sites"]:
        if site == one["id"] or site in one.get("also", ()):
            return one
    raise CollatorError(f"No site {site} is here. List them with: collator media sites")


def show_site(ws, a):
    from . import region_maps

    found, hidden = _sites(ws)
    site = _site(found, a.site)
    if emit(a, {**site, "fenced": hidden}):
        return
    place = site["place"]
    print(f"{site['id']}  {site['name']}  {site['subject']}: {site['days']} day(s), {_span(site['first'], site['last'])}; {_count_line(site)}")
    if place["region"]:
        chart = region_maps.installed(ws).get(site["map"])
        print(f"  Placed: {_placed(place, lambda region: chart.name(region, None) if chart else region)}.")
    elif place.get("conflict"):
        print(f"  Its pictures are placed in different regions: {', '.join(place['conflict'])}.")
    if site.get("by_place"):
        print("  It is made of views that were compared because they are placed in one region.")
    for view in site["views"]:
        fit = view["fit"]
        how = ("the reference" if view["view"] == site["anchor"] else "not lined up" if not fit else "lined up by a person" if fit.get("basis") == "person"
               else "placed by its own site's window, not lined up by the pictures" if fit.get("basis") == "window"
               else f"lined up on {fit['points']} mark(s)" + (f", sure {fit['sure']:.2f}" if fit.get("sure") is not None else ""))
        print(f"  {(view['when'] or 'undated').replace('T', ' ')}  {view['kind']:<6}{view['view']}  {JOINED.get(view['joined'], view['joined'])}; {how}" + ("; found through its region" if view.get("by_place") else "") + (f"; the same picture as {view['repeats']}" if view.get("repeats") else "") + ("  *" if view["best_of_day"] else ""))
    print("  * stands for its day.")
    if site["counts"].get("by_place"):
        print(f"  Found through their region: {site['counts']['by_place']:,}. Each was compared since it is placed in one region with the others.")
    if site["counts"].get("by_window"):
        print(f"  Not lined up by the pictures: {site['counts']['by_window']:,}. On the page, Line up… or a turn fixes one.")
    for key, text in (("goes_with", "It goes with"), ("offers", "It may be the same place as")):
        ids = [o if key == "goes_with" else o["site"] for o in site[key]]
        if ids:
            print(f"  {text}: {', '.join(ids)}")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def _seconds(ms) -> str:
    return f"{ms / 1000:.1f}"


def show_frames(ws, a):
    """The passes of clips over the sites, or those of one site by day with the best frames of each, or how two days go."""
    from . import photo_frames

    if a.other and not a.site:
        raise CollatorError("Name the site: collator media frames SITE --with DAY DAY.")
    found, hidden = _sites(ws, a.subject)
    sites, made = [_site(found, a.site)] if a.site else found["sites"], None
    if a.prepare:
        step = None
        if sys.stderr.isatty():
            def step(done, of):
                print(f"\rLined up {done:,} of {of:,} pass(es)", end="\n" if done == of else "", file=sys.stderr, flush=True)
        made = photo_frames.catch_up(ws, step, sites if a.site or a.subject else None)
    rows = [(site, frames) for site in sites for frames in [photo_frames.of(ws, site)] if frames]
    more = {"fenced": hidden, **({"prepared": made} if made is not None else {})}
    waits = sum(frames["waits"] for _, frames in rows)
    if a.site:
        if not rows:
            raise CollatorError("No still of a clip is lined up in that site.")
        (site, frames), = rows
        out = {"site": site["id"], "name": site["name"], "subject": site["subject"]}
        if a.other:
            days = [day["day"] for day in frames["days"]]
            if missing := [day for day in a.other if day not in days]:
                raise CollatorError(f"No clip passes over that site on {missing[0]}. The days: {', '.join(day or 'undated' for day in days) or 'none'}.")
            pairs = photo_frames.together(ws, site, *a.other)
            if emit(a, {**out, "days": a.other, "pairs": pairs, **more}):
                return
            for pair in pairs:
                said = "do not go together" if not pair["way"] else f"go together for {_seconds(pair['to_ms'] - pair['from_ms'])} s" + (", the second played backward" if pair["way"] < 0 else "")
                print(f"  {pair['first']} and {pair['second']}: {said}")
        else:
            best = {day["day"]: photo_frames.best(ws, site, day["day"]) for day in frames["days"]}
            if emit(a, {**out, **frames, "days": [{**day, "best": best[day["day"]]} for day in frames["days"]], **more}):
                return
            for day in frames["days"]:
                print(f"{day['day'] or 'undated'}: {len(day['passes'])} pass(es)")
                for one in day["passes"]:
                    print(f"  {one['id']}  {_seconds(one['from_ms'])} to {_seconds(one['to_ms'])} s, {len(one['frames']):,} frames lined up")
                print("  best frames: " + ", ".join(row["view"] for row in best[day["day"]]))
    else:
        if emit(a, {"sites": [{"site": site["id"], "name": site["name"], "subject": site["subject"], "ready": frames["ready"], "waits": frames["waits"],
                               "days": [{"day": day["day"], "passes": len(day["passes"]), "ms": sum(one["to_ms"] - one["from_ms"] for one in day["passes"])} for day in frames["days"]]}
                              for site, frames in rows], **more}):
            return
        for site, frames in rows:
            passes = sum(len(day["passes"]) for day in frames["days"])
            print(f"  {site['id']}  {site['name']}  {site['subject']}: {passes} pass(es) on {len(frames['days'])} day(s)" + (f", {frames['waits']} still to be lined up" if frames["waits"] else ""))
        if not rows:
            print("No site has a still of a clip lined up yet. Line them up with: collator media sites --prepare")
    for row in (made or {}).get("errors", ()):
        print(f"  a pass of {row['source_id']} could not be lined up: {row['reason']}")
    if (made or {}).get("waiting"):
        print(made["waiting"])
    elif waits and not a.prepare:
        print(f"Still to be lined up: {waits:,} pass(es). Line them up with: collator media frames {a.site + ' ' if a.site else ''}--prepare")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def _made(ws, sites=None):
    """Work out the time-lapses these sites still miss, or all there are, saying how far it is on a terminal."""
    from . import photo_lapse

    step = None
    if sys.stderr.isatty():
        def step(done, of):
            print(f"\rMade {done:,} of {of:,} time-lapse(s)", end="\n" if done == of else "", file=sys.stderr, flush=True)
    return photo_lapse.catch_up(ws, step, sites)


def _lapse_line(site, lapse):
    head = f"{site['id']}  {site['name']}  {site['subject']}: "
    if lapse.get("modality"):
        head += lapse["modality"] + " · "
    shown, n = lapse["shown"], len(lapse["pictures"])
    count = f"{n} picture{'s' if n != 1 else ''} on {shown} of {lapse['days']} dates"
    return head + (count + (f", {_span(lapse['first'], lapse['last'])}" if shown else "")
                   + (", alignment pending" if lapse["behind"] else ""))


def _timelines(ws, a, found):
    """List each place once, or resolve an individual window to its place."""
    from . import photo_lapse, photo_series

    sites = found["sites"]
    target = _site(found, a.site) if a.site else None
    groups = [g for g in photo_series.groups(sites, found["days"])
              if target is None or any(s["id"] == target["id"] for s in g[0])]
    needed = {s["id"] for members, _, _ in groups for s in members}
    selected = [s for s in sites if target is None or s["id"] in needed or s is target]
    made = _made(ws, selected if a.site or a.subject else None) if a.prepare or a.video else None
    lapses = {s["id"]: photo_lapse.of(ws, s) for s in selected}
    by = {s["id"]: s for s in selected}
    rows = []
    for group, extra, separate in groups:
        seq = photo_series.plan(group, extra, lapses, separate, a.all_photos)
        if seq and (target or seq["shown"] >= photo_lapse.LEAST or seq["behind"]) and (not a.modality or seq["modality"] == a.modality):
            rows.append((target or by[seq["lead"]], seq))
    if target and len(rows) > 1:
        raise CollatorError("Choose the instrument with --modality.")
    return rows, made


def show_lapses(ws, a):
    """The time-lapses there are, or the days of one: the picture that shows each, or why it has none."""
    from . import photo_lapse

    if a.video or a.original or any(one is not None for one in (a.show, a.leave_out, a.undo)):
        return say_lapse(ws, a)
    found, hidden = _sites(ws, a.subject, series=True)
    rows, made = _timelines(ws, a, found)
    more = {"fenced": hidden, **({"prepared": made} if made is not None else {})}
    if a.site:
        if not rows:
            raise CollatorError(f"That place has pictures of one day alone, or none with a date. A time-lapse takes {photo_lapse.LEAST} days.")
        (site, lapse), = rows
        if emit(a, {"site": site["id"], "name": site["name"], "subject": site["subject"], **lapse, **more}):
            return
        print(_lapse_line(site, lapse) + ".")
        for row in sorted([*lapse.get("pictures", ()), *lapse.get("left_out", ())], key=lambda row: row["day"]):
            best = "the only one" if row["of"] == 1 else f"the best of {row['of']}"
            if lapse.get("all_photos") and row["of"] > 1 and "why" not in row:
                best = f"one of {row['of']}"
            if "why" in row:
                print(f"  {row['day']}  not shown: {photo_lapse.WHY[row['why']]}" + ("" if row["why"] == "said" else f"; {'it' if row['why'] == 'coming' else best} is {row['view']}"))
            else:
                print(f"  {row['day']}  {row['view']}  " + ("chosen by a person" if row["said"] else best))
    else:
        rows.sort(key=lambda row: (row[0]["subject"], -row[1]["days"], row[0]["name"], row[0]["id"]))
        if emit(a, {"time_lapses": [{"site": site["id"], "name": site["name"], "subject": site["subject"], **lapse} for site, lapse in rows], **more}):
            return
        for site, lapse in rows:
            print("  " + _lapse_line(site, lapse))
        if not rows:
            print("No site has dated pictures of several days lined up yet. Line them up with: collator media sites --prepare")
    waits = sum(not lapse["ready"] or lapse["behind"] for _, lapse in rows)
    for row in (made or {}).get("errors", ()):
        print(f"  {row['site']} could not be made: {row['reason']}")
    if (made or {}).get("waiting"):
        print(made["waiting"])
    elif waits and not a.prepare:
        print(f"Still to be made: {waits:,}. Make them with: collator media timelapse {a.site + ' ' if a.site else ''}--prepare")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def say_lapse(ws, a):
    """A person's word on one day of a time-lapse, or the time-lapse saved as a video."""
    from . import photo_fits, photo_lapse, photo_sites, records
    from .locators import SOURCE_ID_RE

    photo_sites._person("chooses the pictures of a time-lapse and saves it as a video: run it in your own terminal")
    if not a.site:
        raise CollatorError("Name the site: collator media timelapse SITE. List them with: collator media timelapse")
    if a.original and not a.video:
        raise CollatorError("--original goes with --video.")
    found = _sites(ws, a.subject, series=a.video)[0]
    site = _site(found, a.site)
    if a.video:
        rows, made = _timelines(ws, a, found)
        lapse = rows[0][1] if rows else None
        if not lapse or not lapse["ready"] or lapse["behind"]:
            raise CollatorError(made.get("waiting") or next((row["reason"] for row in made["errors"]), None) or "There is no time-lapse of that site yet.")
        how = photo_lapse.ORIGINAL if a.original else photo_lapse.NORMALIZED
        out = photo_lapse.series_film(ws, found["sites"], lapse, lapse["mark"], how)
        if not emit(a, out):
            print(f"Saved: {out['path']} ({out['seconds']:.0f} s, {out['bytes'] / 1e6:.1f} MB). Beside it, a list of the pictures it was made from.")
        return
    why, day, view, back = records._why(a.why), a.leave_out if a.undo is None else a.undo, None, a.undo is not None
    if a.show is not None:
        view = photo_fits.view_key(a.show) if "#" not in a.show and SOURCE_ID_RE.fullmatch(a.show) else a.show
        day = next((row["day"] for row in photo_lapse._members(site) if row["view"] == view), None)
        if day is None:
            raise CollatorError("That is not a dated picture of this site. List them with: collator media site " + site["id"])
    out = photo_lapse.answer(ws, site, day, view, back, why, a.by, a.modality)
    now = _site(_sites(ws)[0], site["id"])
    made = _made(ws, [now]) if a.prepare else None
    if not emit(a, {**out, "site": site["id"], "day": day, **({"prepared": made} if made is not None else {})}):
        print((f"{day}: " + ("what was said of it is taken back" if back else "left out" if view is None else "that picture is shown")
               if out["changed"] else f"{day}: nothing was said of it" if back else f"{day}: it stood so already") + ".")
        lapse = photo_lapse.of(ws, now)
        if made and (made["errors"] or made.get("waiting")):
            print(made.get("waiting") or f"It could not be made again: {made['errors'][0]['reason']}")
        elif lapse and lapse["ready"] and lapse["behind"]:
            print(f"Make it again with: collator media timelapse {site['id']} --prepare")


def say_sites(ws, a):
    """A person's word that views show the place a site or another view shows, or that they do not."""
    from . import photo_fits, photo_sites
    from .locators import SOURCE_ID_RE
    from .rules import assistant_mode

    if assistant_mode():
        raise CollatorError("A person says which photos show the same place, against the photos.")

    def view(text):
        if "#" not in text and SOURCE_ID_RE.fullmatch(text):
            return photo_fits.view_key(text)
        photo_fits.parse_view(text)
        return text

    anchor = _site(_sites(ws)[0], a.site)["anchor"] if a.site.startswith("site-") else view(a.site)
    said = None if a.undo else a.action
    out = photo_sites.answer(ws, [view(item) for item in a.items], said, anchor, a.why, a.by)
    if not emit(a, out):
        print(f"{len(a.items)} photo(s) " + {"same": "said to show that place", "apart": "said not to show that place", None: "with what was said of that place taken back"}[said] + ".")


def _show_looks(looks):
    print(f"Photos compared by their look: {looks['compared']:,} of {looks['of']:,}.")
    if looks["closed"]:
        print(f"Closed to reading on this computer by a fence, so not compared by look: {looks['closed']:,}.")


def _read_regions(ws, a):
    """Ask the local model about the photos and clips nothing places, and those placed only in a region with parts,
    and say what came of it."""
    from . import photo_reading, photo_regions, photo_sites

    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    if a.subject:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == a.subject}
    # A model named here reads again what another one read, so what it reads is settled as it goes.
    rows = photo_reading.waiting(ws, metas, state, photo_regions.index(ws, metas, state, a.within, sites=photo_sites.index(ws, metas, state)["sites"]), a.model)
    ids, seen, left = [sid for row in rows for sid in row["ids"]], [None], photo_reading.reckoner()
    if ids:
        print(f"To read: {sum(row['photos'] for row in rows):,} photo(s) and {sum(row['clips'] for row in rows):,} clip(s), "
              + (f"{parts:,} of them for the part they show, " if (parts := sum(row["parts"] for row in rows)) else "") + "about "
              f"{sum(row['minutes'] for row in rows):,} min"
              + (f", and as long as it takes to look through {unscanned:,} new clip(s) first" if (unscanned := sum(row["unscanned"] for row in rows)) else "") + ". It can be stopped and run again.", file=sys.stderr, flush=True)

    def told(what, done, of):
        more = left(what, done, of)
        if sys.stderr.isatty():
            print(("\n" if seen[0] not in (None, what) else "\r") + ("Clips looked through: " if what == "clips" else "Pictures read: ") + f"{done:,} of {of:,}" + (f", about {more:,} min left " if more else " " * 24), end="", file=sys.stderr, flush=True)
            seen[0] = what
    out = photo_reading.read(ws, ids, model=a.model, progress=told)
    if seen[0]:
        print(file=sys.stderr)
    out["closed"] = sum(row["closed"] for row in rows)
    if emit(a, {**out, "fenced": hidden}):
        if out["why"] and not out["read"]:
            raise CollatorError(out["why"])
        return
    print(f"Read by a local model: {out['read']:,} picture(s), {out['placed']:,} of them placed" + (f" and {out['narrowed']:,} narrowed to a part of their region" if out["narrowed"] else "") + ". Where each was taken: collator media regions" if ids
          else "No photo or clip is left to read: each is placed, or was read already.")
    if out["closed"]:
        print(f"Closed to local models by a fence, so not read: {out['closed']:,}.")
    if out["unscanned"]:
        print(f"Clip(s) not looked through yet, so not read: {out['unscanned']:,}.")
    if out["errors"]:
        print(f"Could not be read: {len(out['errors']):,}. The first: {out['errors'][0]['source_id']}: {out['errors'][0]['reason']}")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")
    if out["why"]:
        print(f"Left for a next run: {out['waits']:,} photo(s) or clip(s). {out['why']}")
        if not out["read"]:
            raise CollatorError(out["why"])


def show_regions(ws, a):
    from . import photo_regions, photo_sites

    if a.read:
        return _read_regions(ws, a)
    looks = None if a.no_compare else _compared(ws)
    if a.evaluate:
        out = photo_regions.evaluate(ws, a.within, a.subject or None)
        if emit(a, out):
            return
        both = lambda row: f"{row['same']} the same region, {row['within']} one within the other, {row['other']} another"  # noqa: E731
        print(f"Asked of {out['asked']} photo(s) their own labels place: is the placed photo each looks most like of the same region?")
        print(f"  Taken the same day: {both(out['same_day'])}.")
        print(f"  Taken another day:  {both(out['another_day'])}.")
        if any(out["undated"].values()):
            print(f"  With no date for one of the two: {both(out['undated'])}.")
        print(f"  With no placed photo among those it looks most like: {out['none_near']}.")
        if out["side_same"] or out["side_other"]:
            print(f"  Of those in the same region with a side said for both: {out['side_same']} the same side, {out['side_other']} the other.")
        for row in out["by_distance"]:
            if row["same"] or row["within"] or row["other"]:
                print(f"  {'Up to ' + format(row['up_to'], '.1f') if row['up_to'] else 'Farther'} apart: {both(row)}.")
        if any(out["agreed"].values()):
            print(f"  Where the {photo_regions.ALIKE} nearest agree, those taken within seconds left out: {both(out['agreed'])}.")
        _show_looks(out["looks"])
        if out["fenced"]:
            print(f"{out['fenced']} source(s) are fenced from assistants.")
        return
    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    if a.subject:
        metas = {sid: meta for sid, meta in metas.items() if state[sid]["capture"]["subject"] == a.subject}
    found = photo_regions.index(ws, metas, state, a.within, sites=photo_sites.index(ws, metas, state)["sites"])
    rows = photo_regions.outline(found, state)
    if emit(a, {**found, "outline": rows, "fenced": hidden, **({"compared": looks} if looks else {})}):
        return
    for part in rows:
        print(f"{part['title']} · {part['subject']}: {part['captures']:,} photo(s) and clip(s)")
        print(f"  {part['placed']:,} placed in a region ({part['said']:,} by a person" + (f", {part['narrowed']:,} narrowed to a part by a local model" if part["narrowed"] else "") + f"); {part['not_placed']['photos']:,} not placed, in "
              f"{part['not_placed']['groups']:,} group(s)" + (f", {part['offered']:,} offered a region" if part["offered"] else "")
              + (f"; {part['set_apart']:,} set apart, {part['apart_not_placed']['photos']:,} of them with no region" if part["set_apart"] else "") + ".")
        if part["site"]:
            print(f"  Of those placed: {part['site']:,} by the site they are lined up in.")
        if part["alike"]:
            print(f"  Of those placed: {part['alike']:,} by the placed photos they look most like, where a local model's second look names the region too.")
        if part["not_of_it"]:
            print(f"  Of those set apart: {part['not_of_it']:,} because a local model reads them as no picture of the subject itself.")
        if part["registered_apart"]:
            print(f"  Of those set apart: {part['registered_apart']:,} as they were registered.")
        for row in part["regions"]:
            span = "" if not row["first"] else f"  {row['first']}" if row["days"] == 1 else f"  {row['first']} to {row['last']}, {row['days']} days"
            print(f"  {'  ' * row['depth']}{row['name']:<{28 - 2 * row['depth']}}{row['photos']:>6,}{span}")
    if not rows:
        print("No photo or clip is registered here." if not hidden else "No photo or clip is shown here.")
    _show_looks(found["looks"])
    if looks:
        _show_compared(looks)
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def show_pairs(ws, a):
    from . import photo_pairs
    from .rules import assistant_mode

    metas, hidden = {m["id"]: m for m in sources.list_sources(ws)}, 0
    shown = {sid for sid, m in metas.items() if not m.get("superseded_by")}
    if assistant_mode():
        closed = {sid for sid in shown if ws.profile.keeps_out(metas[sid]["fences"], "ai")}
        shown, hidden = shown - closed, len(closed)
    state = media._state(ws)
    placed = [{**row, "images": [sid for sid in row["images"] if sid in shown]} for row in photo_pairs.matched(state) if row["photo"] in shown]
    out = {**photo_pairs.suggest(ws, a.within, state, shown), "matched": [row for row in placed if row["images"]],
           **({"fenced_from_assistant": hidden} if hidden else {})}
    if emit(a, out):
        return
    for row in out["matched"] if a.matched else ():
        print(f"{row['photo']}  {metas[row['photo']]['original_name']}" + (f", at {', '.join(row['detail_ids'])}" if row["detail_ids"] else ""))
        print(f"    {_image_line(state, row['images'])}: {' '.join(row['images'])}")
    for group in () if a.matched else out["groups"]:
        print(f"{group['start'].replace('T', ' ')}  {_image_line(state, group['images'])}: {' '.join(group['images'])}")
        for row in group["photos"][:3]:
            print(f"    {row['id']}  {_apart(row['before_s'])}  {metas[row['id']]['original_name']}")
        if len(group["photos"]) > 3:
            print(f"    and {len(group['photos']) - 3} more photo(s)")
    n = out["counts"]
    print(f"{n.get('waiting', 0)} close-up image(s) may go with a photo; {n.get('matched', 0)} placed; "
          f"{n.get('alone', 0)} with no photo within {a.within} minutes; {n.get('untimed', 0)} photo(s) with no time of day.")
    if hidden:
        print(f"{hidden} source(s) are fenced from assistants.")


def _apart(seconds):
    n = abs(seconds)
    return (f"{n} s" if n < 90 else f"{round(n / 60)} min" if n < 5400 else f"{n / 3600:.1f} h") + (" before" if seconds >= 0 else " after")


NO_AUTO = "do not start preparing what the photo tabs show (COLLATOR_AUTO=0 turns it off everywhere)"
PREPARING = "What the photo tabs show of them is being prepared in the background. How far it is: collator media auto --status"


def _follow(ws, a, out, changed) -> dict:
    """Start the run that compares photos with others of their region, where a change of what places them left some waiting."""
    if changed and not a.no_auto:
        from . import photo_auto

        if photo_auto.follow(ws):
            out["auto"] = "started"
    return out


def _say_placed(out) -> None:
    if "auto" in out:
        print(PREPARING)


def run(ws, a):
    if a.action == "add":
        out = media.add(ws, a.paths, a.subject, a.subject_type, a.captured_at, a.package, a.fence, a.why, a.detail_id, a.text,
                        modality=a.modality, measure=not a.no_measure, options=addons.intake_options(a), set_apart=a.set_apart)
        if not a.no_measure and out["captures"]:  # an intake made of several calls compares once, at its end
            out["looks"] = _compared(ws, {c["source_id"] for c in out["captures"]})
        if (out["registered"] or out["changed"]) and not a.no_auto:
            from . import photo_auto

            if photo_auto.start(ws, clips=out["clips"] > 0):
                out["auto"] = "started"
                out.get("looks", {}).pop("waiting", None)  # what another run kept from being compared, this one compares
        if not emit(a, out):
            for c in out["captures"]:
                print(f"{c['source_id']}  {c['media_type']}  {c['subject']}  {c['captured_at'] or 'undated'}"
                      + (f"  of detail {c['of_detail']}" if c.get("of_detail") else "")
                      + (f"  [{', '.join(c['fences'])}]" if c["fences"] else ""))
            kinds = "; ".join(f"{kind}: {n}" for kind, n in out.get("skipped_kinds", {}).items())
            print(f"Registered: {out['registered']}. Skipped: {out['skipped']}" + (f" ({kinds})." if kinds else ".")
                  + (f" Could not be read: {out['unreadable']}." if out["unreadable"] else ""))
            if out["changed"]:
                print(f"Registered before, and changed now: {out['changed']}.")
            if out["set_apart"]:
                print(f"Set apart, as no view of a surface of the subject: {out['set_apart']}. Nothing places them or lines them up. To put them back: "
                      f"collator media set-apart FILE... --subject {shlex.quote(a.subject)} --undo --why \"...\"")
            if out["taken_back"]:
                print(f"Taken back from {a.subject} before, so left out: {out['taken_back']}. To register them again as they were: "
                      f"collator media unregister FILE... --subject {shlex.quote(a.subject)} --undo --why \"...\"")
            if out["multiple_pictures"]:
                print(f"Holding more than one picture: {out['multiple_pictures']}. Only the first in each file is shown, measured, "
                      "and compared.")
            if out["fenced_from_assistant"]:
                print(f"Fenced from AI, so not listed here: {out['fenced_from_assistant']}.")
            if "not_measured" in out:
                print(f"Not measured: {out['not_measured']}. Only the person can measure photos fenced from AI, in their own terminal"
                      + _measure_with(out, a.subject))
            if "measure_later" in out:
                print(f"Registered only, to measure later: {out['measure_later']}. Measure them all at once"
                      + _measure_with(out, a.subject))
            if "not_provided" in out:
                print(f"The package asks for {', '.join(out['not_provided'])}, which no add-on here provides, so that was not done. "
                      "The add-ons here: collator addon list")
            if out["text_skipped"]:
                print(f"OCR skipped: {out['text_skipped']} picture(s) are kept to look at, not read for text. "
                      "To read their text after all: collator reread SOURCE... --read-text")
            addons.show_intake(out)
            if "looks" in out:
                _show_compared(out["looks"])
            if "auto" in out:
                print(PREPARING)
    elif a.action == "unregister":
        out = media.unregister(ws, a.items, a.subject, a.why, undo=a.undo)
        if not emit(a, _follow(ws, a, out, out["restored"])):
            for c in out["captures"]:
                print(f"{c['source_id']}  {c['media_type']}  {c['subject']}  {c['captured_at'] or 'undated'}")
            if a.undo:
                print(f"Registered to {a.subject} again, as they were: {out['restored']}.")
            else:
                print(f"No longer registered to {a.subject}: {out['taken_back']}."
                      + (" Each file stays in the workspace, with its fences and labels." if out["taken_back"] else ""))
            if out["fenced_from_assistant"]:
                print(f"Fenced from AI, so not listed here: {out['fenced_from_assistant']}.")
            if out["not_registered"]:
                print((f"With no registration to {a.subject} taken back" if a.undo else f"Not registered to {a.subject}")
                      + f": {out['not_registered']}.")
            _say_placed(out)
    elif a.action == "set-apart":
        out = media.set_apart(ws, a.items, a.subject, a.why, undo=a.undo)
        if out["changed"] and a.undo and not a.no_auto:
            from . import photo_auto

            if photo_auto.start(ws, clips=False):
                out["auto"] = "started"
        if not emit(a, out):
            for c in out["captures"]:
                print(f"{c['source_id']}  {c['media_type']}  {c['subject']}  {c['captured_at'] or 'undated'}")
            print(("No longer set apart" if a.undo else "Set apart, as no view of a surface of the subject") + f": {out['changed']}."
                  + (f" So before: {out['already']}." if out["already"] else ""))
            if not a.items:
                print(f"What is registered to {a.subject} from now on is {'' if out['later'] else 'not '}set apart, unless its intake says otherwise.")
            if out["fenced_from_assistant"]:
                print(f"Fenced from AI, so not listed here: {out['fenced_from_assistant']}.")
            if out["not_registered"]:
                print(f"Not registered to {a.subject}: {out['not_registered']}.")
    elif a.action == "rename":
        from . import photo_labels

        if not a.labels:
            out = {"names": photo_labels.given(ws)}
            if not emit(a, out):
                for row in out["names"]:
                    print(f"{row['field']}: {row['name']}  (recorded as {', '.join(row['words'])})")
                if not out["names"]:
                    print("Every label goes by the words recorded for it.")
            return 0
        if not a.undo and a.to is None:
            raise CollatorError("Give the new name with --to NAME, or --undo to go back to the words recorded.")
        out = photo_labels.rename(ws, a.field, a.labels, None if a.undo else a.to, a.why, a.by, combine=a.combine)
        if not emit(a, _follow(ws, a, out, out["words"])):
            print(f"{len(out['words'])} recorded word(s) " + ("go by themselves again." if a.undo else f"now go by {out['name']!r}."))
            _say_placed(out)
        return 0
    elif a.action == "pairs":
        show_pairs(ws, a)
        return 0
    elif a.action == "regions":
        show_regions(ws, a)
        return 0
    elif a.action == "place":
        from . import photo_regions

        said = None if a.undo else "no" if a.no else "yes"
        out = photo_regions.answer(ws, a.items, a.region, a.side, said, a.why, a.by)
        if not emit(a, _follow(ws, a, out, out["changed"])):
            where = (out["side"] + " " if out["side"] else "") + out["region"].replace("_", " ")
            print(f"{out['changed']} photo(s) " + {"yes": f"placed in the {where}", "no": f"said not to show the {where}",
                                                  None: f"with what was said of the {where} taken back"}[said]
                  + (f"; {out['already']} stood so already." if out["already"] else "."))
            _say_placed(out)
        return 0
    elif a.action == "sites":
        show_sites(ws, a)
        return 0
    elif a.action == "site":
        show_site(ws, a)
        return 0
    elif a.action == "frames":
        show_frames(ws, a)
        return 0
    elif a.action == "timelapse":
        show_lapses(ws, a)
        return 0
    elif a.action in ("same", "apart"):
        say_sites(ws, a)
        return 0
    elif a.action == "auto":
        return prepare(ws, a)
    elif a.action == "pair":
        from . import photo_pairs

        said = None if a.undo else "no" if a.no else "yes"
        out = photo_pairs.answer(ws, a.images, a.photos, said, a.why, a.by, left_out=a.left_out, name=a.spot,
                                 box=_box(a.box) if a.box else None)
        if not emit(a, _follow(ws, a, out, out["images"])):
            print(f"{out['images']} close-up image(s) " + {"yes": "go with that photo", "no": "do not go with that", None: "wait for an answer again"}[said]
                  + (f", at {out['detail_id']!r}" if out["detail_id"] else "") + (f"; {out['left_out']} do not" if out["left_out"] else "") + ".")
            _say_placed(out)
        return 0
    elif a.action == "analyze":
        out = media.analyze(ws, a.sources, a.subject, a.samples, a.at_ms, a.url, a.model, sampling=a.sampling,
                            progress=_grouped(counter("Labeled")))
        out["looks"] = _compared(ws)  # the labels say which photos show a region, and those are compared by their look
        if not emit(a, _follow(ws, a, out, out["analyzed_frames"] or out["analyzed_areas"])):
            for f in out["frames"]:
                print(f"  {f['locator']}: {f['observations']} observation(s)")
            print(f"Frames analyzed: {out['analyzed_frames']}; already analyzed: {out['already_analyzed']}. "
                  f"Sources fenced from this review: {out['fenced']}.")
            if out["analyzed_areas"]:
                print(f"Chosen areas analyzed: {out['analyzed_areas']}.")
            if out["nothing_chosen"]:
                print(f"Photos with nothing to describe, as a person chose: {out['nothing_chosen']}.")
            if out["waiting"]:
                print(f"Photos waiting for a person to choose their areas, so not described: {out['waiting']}. {CHOOSE_HOW}")
            if out.get("dropped"):
                print(f"Readings dropped, since what they were of changed while it was read: {out['dropped']}. Run this again.")
            if out.get("sharpest_unavailable"):
                print(f"Clips labeled at evenly spaced times, since their sharpest moments could not be found: "
                      f"{out['sharpest_unavailable']}.")
            if out["sections"]:
                print(f"Thin sections not labeled: {out['sections']}. Their package's labels do not describe sections.")
            if out["unexplained"]:
                print(f"Not labeled, since no add-on here says how they were taken: {out['unexplained']}. The add-ons here: collator addon list")
            _show_compared(out["looks"])
            _say_placed(out)
    elif a.action == "areas":
        from . import photo_areas

        out = photo_areas.suggest(ws, a.sources, a.subject, a.modality, a.url, a.model, progress=counter("Looked over"))
        if not emit(a, out):
            print(f"Photos looked over: {out['looked']}; areas suggested: {out['areas']}; photos where nothing stood out: "
                  f"{out['nothing_found']}.")
            passed = [f"{out[key]} {words}" for key, words in (
                ("described", "described whole already"), ("chosen", "chosen from already"), ("clips", "videos"),
                ("sections", "thin sections"), ("unexplained", "taken in a way no add-on here explains"), ("fenced", "fenced from this review")) if out[key]]
            if passed:
                print("Passed over: " + ", ".join(passed) + ".")
            if out["waiting"]:
                print(f"Photos waiting for a person to choose their areas: {out['waiting']}. {CHOOSE_HOW}")
    elif a.action == "choose":
        from . import photo_areas

        if a.area is not None and len(a.sources) != 1:
            raise CollatorError("Give one photo with --area. The page's Photos tab chooses areas by eye, many photos in a row.")
        why = a.why
        if a.suggested or (a.whole and not a.sources):
            choices = photo_areas.unseen(ws, a.sources, a.subject, a.whole)
            why = why or photo_areas.UNSEEN["whole" if a.whole else "suggested"]
        elif not a.sources:
            raise CollatorError("Name the photos, as source IDs (src-…). Only --suggested and --whole take a whole --subject.")
        else:
            choices = dict.fromkeys(a.sources, [{"box": _box(text)} for text in a.area or ()] or ([{"box": media.WHOLE}] if a.whole else []))
        result = photo_areas.choose(ws, choices, why, a.by)
        if not emit(a, {"photos": result}):
            for row in result:
                n = len(row["areas"])
                what = ("nothing to describe" if not n else "the whole photo" if [area["box"] for area in row["areas"]] == [media.WHOLE]
                        else f"{n} area{'s' if n != 1 else ''} to describe")
                print(f"{row['source_id']}: {what}." + (f" Drafts set aside with the areas they were read in: {row['set_aside']}."
                                                        if row["set_aside"] else ""))
            print(f"Photos: {len(result)}." + (" Describe what was chosen with: collator media analyze" if any(choices.values()) else ""))
        return 0
    elif a.action == "speech":
        out = media.speech(ws, a.sources, a.subject, a.locale, progress=counter("Listened to"))
        if not emit(a, out):
            print(f"Clips: {out['clips']}; read now: {out['read']} ({out['segments']} spoken passages, "
                  f"{out['no_sound']} with no sound); read before: {out['already_read']}.")
            if out["fenced"]:
                print(f"  Not read, since a fence keeps them from local processing: {out['fenced']}.")
    elif a.action == "review":
        result = media.review(ws, a.observation, _changes(a.set), "rejected" if a.reject else "reviewed",
                              a.why, a.by, a.detail_id)
        if not emit(a, _follow(ws, a, result, True)):
            print(f"{result['id']}: {result['status']}.")
            _say_placed(result)
        return 0
    elif a.action == "match":
        import sys

        watching = sys.stderr.isatty() and not getattr(a, "json", False)

        def progress(done, of):
            # The first look into a view finds and describes its places; later searches read them from file.
            sys.stderr.write(f"\rLooking for places nobody marked: {done} of {of} views" + ("\n" if done == of else ""))
            sys.stderr.flush()

        made_by = None
        if a.page:
            from . import VERSION, product_name

            made_by = f"{product_name()} {VERSION}"
        result = media.matches(ws, a.observation, a.scope, a.limit, a.include_drafts, a.for_export, region=a.region,
                               where=a.where, since=a.since, until=a.until, within=a.within, marked_only=a.marked_only,
                               progress=progress if watching else None, make_page=a.page, made_by=made_by)
        if not emit(a, result):
            show_matches(result, a.observation)
        return 0
    elif a.action == "link":
        from . import visual_match

        box = _box(a.box) if a.box else None
        result = visual_match.link(ws, a.first, a.second, box=box, detail_id=a.detail_id, region=a.region, why=a.why, by=a.by)
        if not emit(a, result):
            print(f"Linked as detail {result['detail_id']}: {', '.join(result['linked'])}.")
        return 0
    elif a.action == "evaluate":
        from . import visual_match

        result = visual_match.evaluate(ws, a.subject)
        if not emit(a, result):
            n = result["searches"]
            print(f"{result['linked_details']} details linked across views by a person; {n} searches, one from each linked observation.")
            if n:
                print(f"  An observation of the same detail came first in {result['first']} ({100 * result['first'] / n:.0f}%), "
                      f"in the first three in {result['first_three']}, in the first ten in {result['first_ten']}, "
                      f"and not in the first hundred in {result['not_in_first_hundred']}.")
            if result["could_not_be_read"]:
                print(f"  {result['could_not_be_read']} could not be read.")
            print("Counts only. A link a person made is the measure; the matcher never makes one.")
        return 0
    elif a.action == "count":
        result = media.count(ws, [name for part in a.by for name in part.split(",") if name], include_drafts=a.include_drafts,
                             subject=a.subject, region=a.region, detail_id=a.detail_id, where=a.where)
        if not emit(a, result):
            for group in result["groups"]:
                print(f"{group['count']:6d}  " + " · ".join(f"{k}: {v if v is not None else '(none)'}" for k, v in group["values"].items()))
            print(f"{result['total']} observation(s)" + ("." if a.include_drafts else ", reviewed. Add --include-drafts to count a model's labels too."))
        return 0
    else:
        result = media.dataset(ws, subject=a.subject, region=a.region, detail_id=a.detail_id, where=a.where,
                               include_drafts=a.include_drafts, export=a.action == "export")
        if a.action == "export":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif not emit(a, result):
            show_rows(result["observations"])
            print(f"{len(result['observations'])} observation(s).")
        return 0
    return finish(a, out)


def prepare(ws, a) -> int:
    """Prepare what the photo tabs show, here or in the background, or say how far that is."""
    import os

    from . import photo_auto

    if a.status:
        out = photo_auto.status(ws)
        if not emit(a, out):
            show_prepared(out)
        return 0
    if not (a.wait or a.run):
        if not photo_auto.on():
            raise CollatorError("COLLATOR_AUTO is off here, so nothing starts in the background. To prepare them now: collator media auto --wait")
        photo_auto.by_hand(ws)
        if not photo_auto.start(ws):
            raise CollatorError("No run could be started in the background here. To prepare them now: collator media auto --wait")
        if not emit(a, {"started": True}):
            print("Preparing photos in the background. How far it is: collator media auto --status")
        return 0
    os.environ.setdefault("COLLATOR_LABEL_WORKERS", "6")
    if a.run:
        with photo_auto.noted(ws):
            photo_auto.give_way()
            photo_auto.run(ws)
        return 0
    told, shown = None, [None]
    if sys.stderr.isatty():
        def told(state):
            if state["step"]:
                print(("\n" if shown[0] not in (None, state["step"]) else "\r") + f"{photo_auto.doing(state['step']).capitalize()}"
                      + photo_auto.far(state), end="", file=sys.stderr, flush=True)
                shown[0] = state["step"]
    with photo_auto.noted(ws):
        photo_auto.give_way()
        photo_auto.finish(ws, told)
    if shown[0]:
        print(file=sys.stderr)
    out = photo_auto.status(ws)
    if not emit(a, out):
        show_prepared(out)
    return 1 if any("stopped" in row for row in out["steps"]) else 0


def show_prepared(out):
    from . import photo_auto, photo_sites

    if out["running"]:
        print(f"Now {out['doing']}{photo_auto.far(out)}." + (" It waits for a run started on the page or by another command." if out["waits"] else ""))
    else:
        left = out["waiting"]
        unread = out.get("unanswered")
        clips, but = f"{photo_auto.clips_line(out['clips'])}." if "clips" in out else "", unread and unread["set_up"]
        print((f"{'All' if but else 'Everything'}{' else' if clips else ''}{' but the readings' if but else ''} is prepared for the photo tabs."
               + (f" {clips} To look through them: collator media auto" if clips else "")) if not any(left.values()) and not out.get("addons") and not out["asked"] else
              f"Not prepared yet: {left['looks']:,} photo(s) not compared by their look, {left['sites'] - out.get('by_place', 0):,} photo(s) and clip(s) not lined up, "
              + (f"{out['by_place']:,} {photo_sites.BY_PLACE}, " if out.get("by_place") else "") +
              f"{left['readings']:,} not looked at by a local model, {left['frames']:,} pass(es) of clips not lined up, {left['lapses']:,} time-lapse(s) not made."
              + (clips and f" {clips}")
              + (" A run was asked for and has not finished." if out["asked"] else "") + " To prepare them: collator media auto")
        for said in out.get("addons", ()):
            print(said + ".")
        if "blocked" in out:
            print(f"No run can start here: {out['blocked']}")
        if "stopped" in out:
            print(photo_auto.early_line(out["stopped"]) + ".")
        if unread:
            print(photo_auto.unread_line(unread) + (". It is asked again by itself once an hour has passed, and collator media auto asks now." if unread["set_up"] else ""))
    if out["steps"]:
        print("This run so far:" if out["running"] else "The last run:")
    for row in out["steps"]:
        counts = ", ".join(f"{'pairs of one region' if key == 'by_place' else key.replace('_', ' ')} {n:,}" for key, n in row.items() if type(n) is int and n and key != "of")
        print(f"  {photo_auto.doing(row['step'])}: {row['seconds']:,} s" + (f"; {counts}" if counts else ""))
        for key in ("stopped", "skipped"):
            if key in row:
                print(f"    {row[key]}")
    if out.get("fenced"):
        print(f"{out['fenced']} source(s) are fenced from assistants. A run the person starts prepares them.")


def finish(a, out) -> int:
    """Say what went wrong, each reason once, and give the exit code."""
    if not a.json:
        lines = Counter(f"{e.get('source_id') or e.get('path') or 'withheld'}: {e['reason']}" for e in out["errors"])
        for line, n in lines.items():  # what may not be named reads alike: said once, with how many
            print("  " + line + (f" ({n} of these)" if n > 1 else ""))
    return 1 if out["errors"] else 0


def add_parsers(sub, common, workspace_of, words=()):
    group = sub.add_parser("media", help="register, label, review, and match visual observations from photos and video")
    actions = group.add_subparsers(dest="action", required=True)
    group.set_defaults(func=lambda a: run(workspace_of(a), a))
    taken = tuple(addons.modalities())

    p = actions.add_parser("add", parents=[common], help="register a file or folder of captures of one subject")
    p.add_argument("paths", nargs="+")
    p.add_argument("--subject", required=True, help="a workspace-unique subject ID; never inferred from the image")
    p.add_argument("--subject-type", help="such as specimen, site, object, or participant")
    p.add_argument("--captured-at", help="override the camera date for these captures (ISO date or datetime)")
    p.add_argument("--package", metavar="ID", help="use a package installed in this workspace (default: general labels)")
    p.add_argument("--fence", action="append", default=[], help="a workspace fence; repeat for more")
    p.add_argument("--detail-id", help="these captures are of one detail of the subject, such as material from one spot")
    p.add_argument("--text", choices=("read", "skip"),
                   help="read the pictures' text by OCR, or skip it and keep them to look at (default: the package's choice, or read)")
    p.add_argument("--set-apart", action=argparse.BooleanOptionalAction, default=None,
                   help="these show no surface of the subject, as footage of an event does not: they are kept to look at, and nothing "
                        "places them or lines them up (default: as was said of the whole subject, or else the package's choice)")
    p.add_argument("--why", help="the reason, kept in the change log; changing what is already registered takes one")
    p.add_argument("--modality", choices=taken, help="how this batch of photographs was taken")
    p.add_argument("--no-measure", action="store_true",
                   help="register only, and leave the measurements an add-on makes for later, all at once")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)
    intake = p

    p = actions.add_parser("unregister", parents=[common],
                           help="take back the registration of captures that do not show the subject; their files stay")
    p.add_argument("items", nargs="+", metavar="FILE|FOLDER|SOURCE", help="the files, folders of files, or source IDs")
    p.add_argument("--subject", required=True, help="the subject they were registered to")
    p.add_argument("--undo", action="store_true", help="register them again as they were before they were taken back")
    p.add_argument("--why", required=True, help="the reason, kept in the change log")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)

    p = actions.add_parser("set-apart", parents=[common],
                           help="say that registered captures show no surface of their subject, so that nothing places them or lines them up")
    p.add_argument("items", nargs="*", metavar="FILE|FOLDER|SOURCE", help="the files, folders of files, or source IDs (default: the whole subject, with what is registered to it later)")
    p.add_argument("--subject", required=True, help="the subject they are registered to")
    p.add_argument("--undo", action="store_true", help="say that they do show it")
    p.add_argument("--no-auto", action="store_true", help="with --undo: do not start preparing what the photo tabs show")
    p.add_argument("--why", required=True, help="the reason, kept in the change log")

    p = actions.add_parser("speech", parents=[common], help="keep the words spoken in registered clips, read on this Mac")
    p.add_argument("sources", nargs="*", help="registered source IDs (default: every registered clip)")
    p.add_argument("--subject", help="only clips of this subject")
    p.add_argument("--locale", default="en-US", help="the spoken language, as a locale whose speech model is installed (default: en-US)")

    p = actions.add_parser("areas", parents=[common],
                           help="have a local vision model look once over wide photos and suggest the parts to describe")
    p.add_argument("sources", nargs="*", help="registered photo IDs (default: every photo not yet described, looked over, or chosen from)")
    p.add_argument("--subject", help="only photos of this subject")
    p.add_argument("--modality", choices=taken, help="only photos registered as taken this way")
    p.add_argument("--url", help="a local model endpoint (default: the Local Models Hub)")
    p.add_argument("--model", help="a loaded vision model (default: COLLATOR_VISION_MODEL, or discover one)")

    p = actions.add_parser("choose", parents=[common], help="say which parts of photos are to be described, or that nothing in them is")
    p.add_argument("sources", nargs="*", help="registered photo IDs")
    p.add_argument("--subject", help="with --suggested or --whole: every photo of this subject that still waits")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--area", action="append", metavar="BOX", help="an area of one photo, as [left,top,width,height]; repeat for more")
    what.add_argument("--suggested", action="store_true", help="the areas the local model suggested, as they are")
    what.add_argument("--whole", action="store_true", help="the whole photo")
    what.add_argument("--nothing", action="store_true", help="nothing in the photo")
    p.add_argument("--why", help="the reason, kept in the change log (default: chosen against the photo)")
    p.add_argument("--by")

    p = actions.add_parser("analyze", parents=[common], help="ask a loaded local vision model for draft labels")
    p.add_argument("sources", nargs="*", help="registered source IDs (default: all registered media)")
    p.add_argument("--subject", help="only captures of this subject")
    p.add_argument("--samples", type=int, default=media.DEFAULT_SAMPLES, help="maximum evenly spaced samples per video (default: 6)")
    p.add_argument("--at-ms", type=int, action="append", default=[], help="analyze this exact time instead; one video, repeatable")
    p.add_argument("--sampling", choices=media.SAMPLING, default="even",
                   help="a video's times: evenly spaced, or the sharpest frame of each equal part (every frame is scored)")
    p.add_argument("--url", help="a local model endpoint (default: the Local Models Hub)")
    p.add_argument("--model", help="a loaded vision model (default: COLLATOR_VISION_MODEL, or discover one)")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)

    for action, title in (("list", "inspect visual observations locally"), ("export", "print a comparison dataset as JSON, within export fences"),
                          ("count", "count observations by category: label fields, dates, and package attributes")):
        p = actions.add_parser(action, parents=[common], help=title)
        if action == "count":
            p.add_argument("--by", action="append", required=True, metavar="FIELD",
                           help="a field to count by, such as material, color, region, month, or detail_id; repeat or separate with commas")
        p.add_argument("--subject")
        p.add_argument("--region")
        p.add_argument("--detail-id", help="a detail ID, scoped to its subject: its observations, and captures registered as being of it")
        p.add_argument("--where", action="append", default=[], metavar="FIELD=VALUE", help="only observations with this label or attribute value; repeat to combine")
        p.add_argument("--include-drafts", action="store_true", help="include unreviewed model labels alongside reviewed observations")

    p = actions.add_parser("review", parents=[common], help="confirm, correct, or reject an observation against its pixels")
    p.add_argument("observation", help="observation ID; give the frame itself with --set to mark a missing observation")
    p.add_argument("--set", action="append", metavar="FIELD=VALUE", help="correct a label, box, or package attribute; repeat for more")
    p.add_argument("--detail-id", help="assign the same ID for the same detail across this subject's captures; empty clears it")
    p.add_argument("--reject", action="store_true")
    p.add_argument("--why", required=True)
    p.add_argument("--by")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)

    p = actions.add_parser("rename", parents=[common], help="call a label by another name, or put several together; what was recorded stays")
    p.add_argument("labels", nargs="*", metavar="LABEL", help="the labels to rename, by the name each goes by now (default: list the names given)")
    p.add_argument("--field", default="label", help="label (default), region, or a package attribute in free words")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)
    name = p.add_mutually_exclusive_group()
    name.add_argument("--to", metavar="NAME", help="the name they go by from now on")
    name.add_argument("--undo", action="store_true", help="go back to the words recorded")
    p.add_argument("--combine", action="store_true", help="the name belongs to another label already, and the two are one")
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by")

    p = actions.add_parser("pairs", parents=[common], help="list the photo each microscope image may go with, by when they were taken")
    p.add_argument("--within", type=int, default=60, metavar="MINUTES", help="the longest time between the two (default: 60)")
    p.add_argument("--matched", action="store_true", help="list what a person has matched instead")

    p = actions.add_parser("regions", parents=[common], help="list where on its subject each photo was taken, region by region, and what nobody placed")
    p.add_argument("--subject")
    p.add_argument("--within", type=int, default=60, metavar="MINUTES",
                   help="the longest time between a microscope image and the photo that places it (default: 60)")
    p.add_argument("--evaluate", action="store_true",
                   help="count how often the placed photo a photo looks most like is of the same region, among photos their own labels place")
    p.add_argument("--read", action="store_true", help="ask the local model where the photos and clips nothing places were taken; it can be stopped and run again")
    p.add_argument("--model", help="the vision model to ask with --read (default: the one loaded); one named here reads again what another read")
    p.add_argument("--no-compare", action="store_true", help="list at once, without first comparing by their look the photos not compared yet")

    p = actions.add_parser("place", parents=[common], help="say which region photos were taken of, or that they were not taken of it")
    p.add_argument("items", nargs="+", metavar="SOURCE", help="source IDs of photos and clips")
    p.add_argument("--region", required=True, help="a region of the map of their package, by its name, or any name where there is no map")
    p.add_argument("--side", help="which of a pair, such as left")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)
    said = p.add_mutually_exclusive_group()
    said.add_argument("--no", action="store_true", help="they were not taken of it: no label, time, or look places them there again")
    said.add_argument("--undo", action="store_true", help="take back what a person said of that region for them")
    p.add_argument("--why", required=True, help="the reason, kept in the change log")
    p.add_argument("--by")

    p = actions.add_parser("sites", parents=[common], help="list the places photographed again and again, found by their marks, with the photos lined up")
    p.add_argument("--subject")
    p.add_argument("--prepare", action="store_true", help="first line up the photos and clips not read for this yet; it can be stopped and run again")
    p.add_argument("--evaluate", action="store_true", help="count how the sites hold against photos of one sitting and a person's answers")

    p = actions.add_parser("site", parents=[common], help="list one site's photos, oldest first, with what put each there and how it is lined up")
    p.add_argument("site", help="a site ID from collator media sites")

    p = actions.add_parser("frames", parents=[common], help="list how clips pass over the sites, or one site's passes by day, its best frames, and how two days go side by side")
    p.add_argument("site", nargs="?", help="a site ID from collator media sites (default: every site a clip shows)")
    p.add_argument("--subject")
    p.add_argument("--prepare", action="store_true", help="first line up the passes still missing; it can be stopped and run again")
    p.add_argument("--with", dest="other", nargs=2, metavar="DAY", help="with a site: how the passes of the first of these two days go with those of the second")

    p = actions.add_parser("timelapse", parents=[common], help="list the time-lapses of the sites, or one site's: the picture that shows each day, and why a day has none")
    p.add_argument("site", nargs="?", help="a site ID from collator media sites (default: every site seen on several days)")
    p.add_argument("--subject")
    p.add_argument("--prepare", action="store_true", help="first make those still missing; it can be stopped and run again")
    p.add_argument("--all-photos", action="store_true", help="include every aligned, normalized picture of each date in order")
    p.add_argument("--modality", help="show only images taken with this instrument")
    does = p.add_mutually_exclusive_group()
    does.add_argument("--show", metavar="PHOTO", help="show this picture for its day: a source ID, or src-...#frame:MILLISECONDS for a moment of a clip")
    does.add_argument("--leave-out", metavar="DAY", help="leave this day out, such as 2026-05-03")
    does.add_argument("--undo", metavar="DAY", help="take back what a person said of this day")
    does.add_argument("--video", action="store_true", help="save it as a video in the workspace's exports, with a list of its pictures")
    p.add_argument("--original", action="store_true", help="with --video: the photos only cut, turned, and scaled, neither bent nor evened")
    p.add_argument("--why", help="with --show, --leave-out, or --undo: the reason, kept in the change log")
    p.add_argument("--by")

    for name, does in (("same", "say that photos show the place a site shows"), ("apart", "say that photos do not show the place a site shows")):
        p = actions.add_parser(name, parents=[common], help=does)
        p.add_argument("items", nargs="+", metavar="PHOTO", help="source IDs of photos, or src-...#frame:MILLISECONDS for a moment of a clip")
        p.add_argument("--site", required=True, help="a site ID, or a photo that shows the place")
        p.add_argument("--undo", action="store_true", help="take back what a person said of these photos and that place")
        p.add_argument("--why", required=True, help="the reason, kept in the change log")
        p.add_argument("--by")

    p = actions.add_parser("pair", parents=[common], help="say which photo microscope images go with, or that they go with none of some")
    p.add_argument("images", nargs="+", metavar="IMAGE", help="source IDs of microscope images")
    p.add_argument("--with", dest="photos", nargs="+", required=True, metavar="PHOTO", help="the photo's source ID")
    p.add_argument("--no-auto", action="store_true", help=NO_AUTO)
    said = p.add_mutually_exclusive_group()
    said.add_argument("--no", action="store_true", help="they do not go with it, or with any of those named")
    said.add_argument("--undo", action="store_true", help="take an earlier answer back")
    p.add_argument("--left-out", nargs="+", default=[], metavar="IMAGE", help="images of the same sitting that do not go with it")
    p.add_argument("--spot", metavar="NAME", help="the spot on the photo they go with: one named there already, or a new one with --box")
    p.add_argument("--box", help="where the new spot is, as [left, top, width, height] in fractions of the photo")
    p.add_argument("--why", required=True, help="the reason, kept in the change log")
    p.add_argument("--by")

    p = actions.add_parser("match", parents=[common], help="find where an observed detail appears in other captures, marked or not")
    p.add_argument("observation", help="the observation to look for, such as 'src-0123456789ab#image/obs:2' (media list shows them)")
    p.add_argument("--scope", choices=("same-subject", "cross-subject"), default="same-subject",
                   help="other views of this subject (default), or resemblance among other subjects")
    p.add_argument("--limit", type=int, default=10, help="how many candidates to list, 1 to 100 (default: 10)")
    p.add_argument("--region", help="only marked observations of this region")
    p.add_argument("--where", action="append", default=[], metavar="FIELD=VALUE", help="only marked observations with this label or attribute value")
    p.add_argument("--since", metavar="YYYY-MM-DD", help="only captures dated on or after this day")
    p.add_argument("--until", metavar="YYYY-MM-DD", help="only captures dated on or before this day")
    p.add_argument("--in", dest="within", action="append", default=[], metavar="SOURCE_ID", help="only these captures; repeat for more")
    p.add_argument("--marked-only", action="store_true", help="compare marked observations only, not places nobody marked")
    p.add_argument("--page", action="store_true",
                   help="also save a page showing the detail beside its candidates, kept beside the source's views")
    p.add_argument("--for-export", action="store_true", help="for another app: apply export fences to both ends before ranking")
    p.add_argument("--include-drafts", action="store_true", help="also compare against unreviewed candidates")

    p = actions.add_parser("link", parents=[common], help="say that two observations are one detail: both get the same detail ID")
    p.add_argument("first", help="an observation ID")
    p.add_argument("second", help="another observation ID, or a view (such as src-...#image) with --box for a place nobody marked")
    p.add_argument("--box", help="the place in the second view, as [left,top,width,height]")
    p.add_argument("--detail-id", help="the detail's ID, when neither observation has one yet")
    p.add_argument("--region", help="the region to record for a newly marked place (default: the first observation's)")
    p.add_argument("--why", required=True)
    p.add_argument("--by")

    p = actions.add_parser("evaluate", parents=[common], help="how the matcher ranks details a person already linked, as counts")
    p.add_argument("--subject")

    p = actions.add_parser("auto", parents=[common], help="prepare what the photo tabs show in the background, as media add does by itself")
    how = p.add_mutually_exclusive_group()
    how.add_argument("--wait", action="store_true", help="do it here, and return when it is done; it can be stopped and run again")
    how.add_argument("--status", action="store_true", help="say how far it is, what waits, and what the last run did")
    how.add_argument("--run", action="store_true", help=argparse.SUPPRESS)

    addons.add_media_parsers(actions, common, workspace_of, list(words), intake)
