"""The sites of the page's Regions tab: the same place on a subject seen again, its pictures cut, turned, and scaled
alike, and stepped through in place from the oldest to the newest.

What a site is, and what lines its views up, is worked out by photo_sites.py each time it is asked for. The tab lists a
region's sites before its other photos, opens one, and adds a person's answers: this picture shows another place, these
two sites are one, the picture lies this way over the others, this is the part to show, and this still of the clip shows
it better. Each answer comes back with the steps that undo it. What a fence holds back is left out, as in Browse.

A region is also shown over time as it is, one picture for each day (page_days.py).
"""
from __future__ import annotations

import base64
import re
import threading
from collections import Counter

from . import CollatorError, clip_stills, media, page_browse, photo_auto, photo_fits, photo_pairs, photo_regions, photo_series, photo_sites, sources
from .fsutil import write_bytes_atomic
from .locators import SOURCE_ID_RE

PICTURE = re.compile(r"/views/(site-[0-9a-f]{12})-(close|wide)-(src-[0-9a-f]{12})(?:-([0-9]{1,9}))?")
FRAME = re.compile(r"/views/(thumb|large)-(src-[0-9a-f]{12})-([0-9]{1,9})")
SIDES = (240, 1200)  # a cell of the strip, and the picture stepped through
WHY = {"same": "said to show the same place, looking at them on the page", "apart": "said to show another place, looking at them on the page",
       None: "a word on whether these show one place taken back on the page"}
WHY_FIT = "lined up by hand on the page"
WHY_WINDOW = "the part of the site to show, chosen on the page"
_drawing = threading.BoundedSemaphore(4)
_KEPT, _KEPT_LOCK = {}, threading.Lock()
_gathering = threading.Lock()


def _stamp(ws) -> tuple:
    """What the sites were worked out from: the change log, the fences' settings, the fits on file and how far the readings are."""
    from . import photo_lapse

    try:
        log, settings = ws.records_log.stat(), (ws.root / "workspace.json").stat()
    except OSError:
        return ()
    return log.st_mtime_ns, log.st_size, settings.st_mtime_ns, photo_fits.Kept(ws).state(), photo_sites.progress(ws).get("done"), photo_lapse.located_state(ws)


def _index(ws, fenced, again=False) -> dict:
    """The sites a reader is shown. The last ones worked out serve while nothing they rest on has changed, so that
    opening one does not work out all of them; a listing works them out `again`."""
    key = str(ws.root), bool(fenced)

    def kept():
        with _KEPT_LOCK:
            stamp, found = _KEPT.get(key, ((), None))
        return found if stamp and stamp == _stamp(ws) else None

    if not again and (found := kept()):
        return found
    with _gathering:  # a page asks for many pictures at once: the first works the sites out, and the others wait for it
        if not again and (found := kept()):
            return found
        return _gathered(ws, fenced, key)


def _gathered(ws, fenced, key) -> dict:
    from . import page_days

    stamp, state = _stamp(ws), media._state(ws)
    metas, _ = photo_regions.visible(ws, state)
    if not fenced:
        metas = {sid: meta for sid, meta in metas.items() if not page_browse._held(ws, meta)}
    found = photo_sites.index(ws, metas, state)
    state = {sid: state[sid] for sid in metas}
    sites = worded(found["sites"], state)
    found = {**found, "sites": narrowed(ws, sites, metas, state), "days": page_days.gathered(ws, sites, metas, state)}
    with _KEPT_LOCK:
        _KEPT[key] = (stamp, found)
    return found


def worded(sites, state) -> list:
    """The sites, with the word each microscope image was registered as (`modality`), and how many of each word a site has
    (`modalities`), most first."""
    out = []
    for site in sites:
        words = {view["source"]: photo_pairs.word(state[view["source"]]) for view in site["views"] if view["kind"] == "close"}
        if words:
            views = [{**view, "modality": words[view["source"]]} if view["kind"] == "close" else view for view in site["views"]]
            site = {**site, "views": views, "modalities": dict(Counter(view["modality"] for view in views if view["kind"] == "close").most_common())}
        out.append(site)
    return out


def narrowed(ws, sites, metas, state) -> list:
    """The sites, each placed by its label saying so where the label named a wider region and only a reading of a picture
    names the part."""
    if not any((site["place"] or {}).get("basis") == "label" for site in sites):
        return sites
    cards, out = photo_sites._regions(ws, metas, state)[0], []
    for site in sites:
        place = site["place"]
        if place and place["basis"] == "label":
            here = [p for sid in dict.fromkeys(view["source"] for view in site["views"]) for p in cards[sid]["places"] if (p["region"], p["basis"]) == (place["region"], "label")]
            if here and all("narrowed" in p for p in here):
                site = {**site, "place": {**place, "narrowed": here[0]["narrowed"]}}
        out.append(site)
    return out


def _lined_up(site, view) -> bool:
    """Whether a view can be laid over the anchor, by the pictures, by a person, or by its own site's window."""
    return bool(view["fit"]) or view["view"] == site["anchor"]


def days(site) -> list:
    """The best lined-up view of each day, oldest first: what the strip shows. Undated views stand for no day, and one of
    them is given only where none is dated."""
    best = {}
    for view in site["views"]:
        if _lined_up(site, view):
            rank = (bool(view.get("best_of_day")), view.get("covers") or 0, view.get("sharp") or 0)
            if view["day"] not in best or rank > best[view["day"]][0]:
                best[view["day"]] = (rank, view)
    return [best[day][1] for day in sorted(day for day in best if day)] or [view for _, view in best.values()]


def _numbered(found) -> dict:
    """A number for each site that shares its name's place with others, in the order the sites were found, so that a new
    one takes the next and none is renumbered. A site with no place is named by its own number."""
    alike = {}
    for site in found["sites"]:
        place = site["place"]
        if place and place.get("region"):
            alike.setdefault((site["map"], site["subject"], site["kind"], place["region"], place.get("side")), []).append(site)
    return {site["id"]: n for rows in alike.values() if len(rows) > 1
            for n, site in enumerate(sorted(rows, key=lambda s: s["number"]), 1)}


def _ahead(ws):
    """The run after intake while it has yet to line the pictures up, unless this page is lining them up itself."""
    return None if photo_sites.progress(ws)["running"] else photo_auto.ahead(ws, "sites")


def listing(ws, fenced=False, kept=False) -> dict:
    """One row for each site: its place, its span, its first and latest pictures, the photos and clips it holds, and its
    time-lapse in short; and every day of each region. Asked again only for what became of the time-lapses, the sites are
    the `kept` ones."""
    from . import page_days, page_lapse

    found, rows = _index(ws, fenced, again=not kept), []
    numbers, lapses = _numbered(found), {site["id"]: page_lapse.read(ws, site) for site in found["sites"]}
    series = photo_series.summaries(found["sites"], found["days"], lapses)
    confirmed = photo_series.summaries(found["sites"], found["days"], lapses, True)
    for site in found["sites"]:
        strip = days(site)
        rows.append({**{key: site[key] for key in ("id", "map", "subject", "kind", "place", "name", "days", "first", "last", "counts", "goes_with", "offers", "anchor", "also")},
                     **({"by_place": True} if site.get("by_place") else {}), **({"modalities": site["modalities"]} if "modalities" in site else {}),
                     "number": numbers.get(site["id"]), "window": site["window"],
                     **({"series": series[site["id"]]} if site["id"] in series else {}),
                     **({"confirmed": confirmed[site["id"]]} if site["id"] in confirmed else {}),
                     "clip_days": len({v["day"] for v in site["views"] if v["day"] and v["kind"] == "still" and v["fit"] and not v["fit"].get("mirror")}),
                     "covers": [{key: view[key] for key in ("view", "day", "fit")} for view in (strip[:1] + strip[-1:] if len(strip) > 1 else strip)],
                     "sources": list(dict.fromkeys(view["source"] for view in site["views"])), "lapse": lapses[site["id"]] and page_lapse.brief(ws, site, lapses[site["id"]])})
    # A clip nobody has looked through is left to a run that is asked for: on a tab's visit it is only said.
    clips = found["readings"].get("clips", 0)
    readings = {"done": found["readings"]["done"], "of": found["readings"]["of"] - clips, **({"by_place": beside} if (beside := found["readings"].get("by_place")) else {})}
    missing = readings["of"] - readings["done"]
    run = _ahead(ws) or (photo_sites.in_background(ws, missing) if missing > 0 else {"running": False})
    comparing = bool(run["running"])
    run = run if comparing else _both(run, page_lapse.run(ws, found["sites"]))
    return {"sites": rows, "every": page_days.every(ws, found["days"], lapses, numbers, comparing), "counts": found["counts"], "readings": readings,
            **({"unscanned": f"{photo_auto.clips_line(clips)}: collator media auto"} if clips else {}),
            "run": run}


def _both(run, lapses) -> dict:
    """What the page waits for once the pictures are lined up, and what stopped either."""
    stopped = " ".join(one["stopped"] for one in (run, lapses) if one.get("stopped"))
    return {**{key: value for key, value in lapses.items() if key != "stopped"}, **({"stopped": stopped} if stopped else {})}


def _stills(ws, site) -> dict:
    """The other stills of the track each still of the site comes from, by view."""
    shown = {view["view"]: view for view in site["views"] if view["kind"] == "still"}
    if not shown:
        return {}
    scans, out = clip_stills.on_file(ws, {sid: sources.load_meta(ws, sid) for sid in {view["source"] for view in shown.values()}}), {}
    for key, view in shown.items():
        for track in (scans.get(view["source"]) or {}).get("tracks", ()):
            moments = [still["at_ms"] for still in track["stills"]]
            if view["at_ms"] in moments or track["from_ms"] <= view["at_ms"] <= track["to_ms"]:
                out[key] = sorted(ms for ms in moments if ms != view["at_ms"])
                break
    return out


def _site(ws, site_id, fenced) -> tuple:
    """The site an id opens, as it was worked out, and its number among those that share its name."""
    found = _index(ws, fenced)
    site = next((site for site in found["sites"] if site_id == site["id"] or site_id in site["also"]), None)
    if site is None:
        raise CollatorError("This site is no longer there. Its pictures may have joined another.")
    return site, _numbered(found).get(site["id"])


def one(ws, site_id, fenced=False, series=False, confirmed=False, modality=None) -> dict:
    """A site with all its views, and its time-lapse and its clips in short; a still comes with the other moments of its track."""
    from . import page_frames, page_lapse

    site, number = _site(ws, site_id, fenced)
    stills = _stills(ws, site)
    combined = page_lapse.series_of(ws, site, fenced, confirmed, modality=modality) if series else None
    brief = None if series and not combined else page_lapse.brief(ws, site, combined)
    if combined:
        brief.update({k: combined[k] for k in ("lead", "modality", "separate", "shown", "total")})
    return {**site, "number": number, "lapse": brief, "sweeps": page_frames.brief(ws, site),
            "views": [{**view, "stills": stills[view["view"]]} if stills.get(view["view"]) else view for view in site["views"]]}


def progress(ws) -> dict:
    """How far the run is that the page waits for: of the readings that line the pictures up, then of the time-lapses."""
    from . import page_lapse

    run = _ahead(ws) or photo_sites.progress(ws)
    return run if run["running"] else _both(run, page_lapse.run(ws))


def picture(ws, site, level, sid, at_ms=None, side=None, fenced=False) -> bytes:
    """One view of a site, cut and turned as its others are."""
    if side not in SIDES:
        raise CollatorError("not found")
    _, meta = page_browse._known(ws, sid, fenced)
    key = photo_fits.view_key(sid, at_ms)
    window, row = next(((one["window"], row) for one in _index(ws, fenced)["sites"] if site == one["id"] or site in one["also"] for row in one["views"] if row["view"] == key), (None, None))
    if row is None and at_ms is not None:  # one of the best frames of its clips, perhaps
        from . import page_frames

        found, _ = _site(ws, site, fenced)
        window, row = found["window"], page_frames.still(ws, found, key)
    if row is None:
        raise CollatorError("not found")
    with _drawing:
        return photo_fits.picture(ws, key, meta, row["fit"], window[level] if row["fit"] else [0.0, 0.0, 1.0, 1.0], side)


def frame(ws, kind, sid, at_ms, fenced=False) -> bytes:
    """A clip's whole picture at one moment. A small one is kept once made."""
    item, meta = page_browse._known(ws, sid, fenced)
    if item["capture"]["media_type"] != "video":
        raise CollatorError("not found")
    kept = ws.cache_dir / "thumbs" / f"{sid}-{meta['sha256'][:12]}-{at_ms}.jpg"
    if kind == "thumb" and kept.is_file():
        return kept.read_bytes()
    with _drawing:
        still = clip_stills.image(ws, sid, meta, at_ms)
        data = base64.b64decode(media.visual.view(still, None, page_browse.THUMB if kind == "thumb" else page_browse.LARGEST)["jpeg"], validate=True)
    if kind == "thumb":
        kept.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomic(kept, data)
    return data


def asked(ws, cut, moment, side, fenced=False) -> bytes:
    """The picture an address names, by its match with PICTURE or FRAME."""
    if cut:
        return picture(ws, cut[1], cut[2], cut[3], None if cut[4] is None else int(cut[4]), int(side) if (side or "").isdecimal() else None, fenced)
    return frame(ws, moment[1], moment[2], int(moment[3]), fenced)


def _view(ws, key, fenced) -> str:
    sid, at_ms = photo_fits.parse_view(key) if isinstance(key, str) else (None, None)
    if not sid or not SOURCE_ID_RE.fullmatch(sid):
        raise CollatorError("Choose a picture of the site.")
    item, _ = page_browse._known(ws, sid, fenced)
    if (at_ms is None) == (item["capture"]["media_type"] == "video"):
        raise CollatorError("Choose a picture of the site.")
    return photo_fits.view_key(sid, at_ms)


def _numbers(row, count) -> bool:
    return isinstance(row, list) and len(row) == count and all(type(v) in (int, float) and abs(v) < 1e6 for v in row)


def _after(ws, body, views, undo) -> dict:
    """The answers that take this one back, and the site the pictures are in now: the one that was open if it still
    holds any of them, else the one that holds most. With `more` steps to come, the site is left for the last."""
    if body.get("more") is True:
        return {"undo": undo, "site": None}
    found, was, asked = _index(ws, body.get("fenced") is True, again=True), body.get("site"), set(views)
    held = sorted(((was != site["id"] and was not in site["also"], -len(asked & {view["view"] for view in site["views"]}), site["id"]) for site in found["sites"]
                   if asked & {view["view"] for view in site["views"]}))
    return {"undo": undo, "site": held[0][2] if held else None}


def _steps(kind, steps) -> list:
    return [{"to": "/api/sites/" + kind, "body": step} for step in steps]


def answer(ws, body) -> dict:
    """Whether pictures show the place `anchor` shows. One still of a clip can take the place of another: `was` names that
    one, and `instead` does too where a person had said it of it, which is let go first."""
    said, asked, fenced = body.get("said"), body.get("views"), body.get("fenced") is True
    if said not in WHY:
        raise CollatorError("Say whether they show the same place, or take the answer back.")
    if not isinstance(asked, list) or not asked:
        raise CollatorError("Choose at least one picture.")
    views, anchor, undo = [_view(ws, key, fenced) for key in asked], _view(ws, body.get("anchor"), fenced), []
    if anchor in views:
        raise CollatorError("A picture is not compared with itself.")
    if body.get("instead") is not None:
        undo = photo_sites.answer(ws, [_view(ws, body["instead"], fenced)], None, anchor, WHY[None])["undo"]
    was = None if body.get("was") is None else _view(ws, body["was"], fenced)
    steps = _steps("answer", photo_sites.answer(ws, views, said, anchor, WHY[said])["undo"] + undo)
    if was:
        from . import page_lapse

        steps = page_lapse.followed(ws, body.get("site"), was, views[0], fenced) + steps
    return _after(ws, body, [anchor], steps)


def fit(ws, body) -> dict:
    """How a picture lies over the site's anchor: by matching points, by quarter turns, or as it was read."""
    fenced, pairs, quarter = body.get("fenced") is True, body.get("pairs"), body.get("quarter")
    view, anchor = _view(ws, body.get("view"), fenced), _view(ws, body.get("anchor"), fenced)
    if pairs is not None and (not isinstance(pairs, list) or len(pairs) < 2
                              or not all(isinstance(pair, list) and len(pair) == 2 and all(_numbers(point, 2) for point in pair) for pair in pairs)):
        raise CollatorError("Mark at least two points, each in both pictures.")
    if quarter is not None and (type(quarter) is not int or abs(quarter) > 3):
        raise CollatorError("Give the quarter turns as a whole number.")
    undo = photo_sites.fitted(ws, view, anchor, pairs, quarter, WHY_FIT)["undo"]
    return _after(ws, body, [view, anchor], _steps("fit", undo))


def window(ws, body) -> dict:
    """The part of the anchor's picture the site shows, or the one worked out."""
    box, level = body.get("box"), body.get("level", photo_sites.CLOSE)
    anchor = _view(ws, body.get("anchor"), body.get("fenced") is True)
    if level not in (photo_sites.CLOSE, photo_sites.WIDE):
        raise CollatorError("The part to show is the close one or the wide one.")
    if box is not None and not (_numbers(box, 4) and min(box) >= 0 and min(box[2:]) > 0 and box[0] + box[2] <= 1.000001 and box[1] + box[3] <= 1.000001):
        raise CollatorError("Drag across the part of the picture to show.")
    undo = photo_sites.window(ws, anchor, box, level, WHY_WINDOW)["undo"]
    return _after(ws, body, [anchor], _steps("window", undo))


CSS = """
.rg.site { grid-template-columns: 1fr; grid-template-rows: 1fr; } .rg.site > .rg-photos, .rg.site:not(.placing) > .rg-map { display: none; }
.rg.site.placing { grid-template-columns: minmax(250px, 340px) 1fr; }
.si-list { margin: 4px 0 18px; } .si-list h3 { margin: 14px 0 8px; } .si-list h3:first-child { margin-top: 0; }
.si-cards { display: grid; gap: 12px; grid-template-columns: repeat(auto-fill, minmax(212px, 1fr)); }
.si-card { display: flex; flex-direction: column; } .si-card > button:first-child { display: flex; flex-direction: column; flex: 1; width: 100%; padding: 0 0 8px; text-align: left; overflow: hidden; }
.si-card > .rg-acts { margin: 4px 0 0; }
.si-two { display: flex; gap: 2px; margin-bottom: 6px; background: var(--track); } .si-two > span { position: relative; flex: 1; aspect-ratio: 1; } .si-two > span:only-child { aspect-ratio: 2; }
.si-two > span { overflow: hidden; } .si-two img { display: block; width: 100%; height: 100%; object-fit: cover; } .si-two > span:only-child img { height: 200%; transform: translateY(-25%); }
.si-card strong, .si-card small { display: block; padding: 0 10px; } .si-card small { color: var(--muted); font-size: 12px; }
.si-tag { position: absolute; left: 4px; bottom: 4px; padding: 0 5px; font-size: 11px; font-style: normal; color: #fff; background: rgba(0,0,0,.65); border-radius: 3px; }
.si { display: flex; flex-direction: column; min-width: 0; min-height: 0; height: 100%; }
.si-head { flex: none; display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; padding: 8px 16px; } .si-head h2 { margin: 0; font-size: 18px; } .si-head .grow { flex: 1; min-width: 0; overflow: hidden; text-align: right; text-overflow: ellipsis; white-space: nowrap; }
.si-video { border-left: 1px solid var(--edge); padding-left: 12px; color: var(--muted); font-size: 13px; }
.si-clip-days { display: flex; align-items: center; gap: 6px; margin: 12px 0 6px; }
.si-clip-days select { min-width: 0; flex: 1; } .si-clip-days button { min-width: 36px; }
.si-card-video { display: flex; gap: 4px; margin-top: 4px; } .si-card-video button { flex: 1; padding-inline: 4px; font-size: 13px; }
.si-compare { width: 100%; margin-bottom: 8px; }
.si-comparing .si-strip { display: none; } .si-comparing .si-panes.two .si-pane { cursor: default; }
.si-pair-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.si-pair label { display: flex; align-items: center; gap: 6px; font-weight: 500; }
.si-pair select { flex: 1; min-width: 0; } .si-pair > div + div { margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--edge); }
.si-pair .sw-stills h3 { margin: 6px 0; font-size: 13px; }
.si-main { position: relative; flex: 1; min-height: 0; display: flex; }
.si-main > .rg-line { position: absolute; z-index: 2; left: 16px; bottom: 10px; min-height: 0; margin: 0; padding: 7px 12px; background: var(--plane); border: 1px solid var(--brand); border-radius: 8px; max-width: calc(100% - 332px); }
.si-main > .rg-line:not(:has(> :not(:empty, .si-lining))), .si-main .si-lining { display: none; }
.si-panes { flex: 1; min-width: 0; container-type: size; display: flex; gap: 4px; align-items: center; justify-content: center; }
.si-pane { position: relative; flex: none; margin: 0; width: min(100cqw, 100cqh); aspect-ratio: 1; overflow: hidden; background: var(--track); }
.si-panes.two .si-pane { width: min(50cqw - 2px, 100cqh); cursor: pointer; } .si-panes.two .si-pane.on::after { content: ""; position: absolute; inset: 0; box-shadow: inset 0 0 0 3px var(--brand); pointer-events: none; }
.si-pane img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; visibility: hidden; } .si-pane img.whole { object-fit: contain; } .si-pane img.on { visibility: visible; }
.si-pane figcaption { position: absolute; z-index: 1; left: 8px; top: 8px; padding: 2px 9px; font-size: 14px; color: #fff; background: rgba(0,0,0,.65); border-radius: 4px; } .si-pane figcaption:empty { display: none; }
.si-pane p { position: absolute; z-index: 1; left: 0; right: 0; bottom: 45%; margin: 0; text-align: center; color: var(--muted); }
.si-info { flex: none; width: 300px; overflow: auto; padding: 0 16px 10px; font-size: 13px; } .si-info h3 { margin: 16px 0 6px; font-size: 13px; } .si-info h3:first-child { margin-top: 0; font-size: 16px; }
.si-info p { margin: 0 0 5px; } .si-info .rg-acts { margin: 6px 0; }
.si-few { display: flex; flex-wrap: wrap; gap: 4px; } .si-few .br-cell { width: 62px; flex: none; } .si-few .br-cell[aria-pressed=true] { outline: 3px solid var(--brand); outline-offset: -3px; }
.si-strip { position: relative; flex: none; display: flex; gap: 4px; overflow-x: auto; padding: 8px 16px 10px; }
.si-cell { flex: none; width: 92px; padding: 0 0 4px; border: 2px solid transparent; border-radius: 6px; overflow: hidden; text-align: left; font-size: 12px; line-height: 1.35; }
.si-cell > span { position: relative; display: block; aspect-ratio: 1; background: var(--track); } .si-cell img { display: block; width: 100%; height: 100%; object-fit: cover; }
.si-cell img.whole { object-fit: contain; }
.si-cell[aria-pressed=true] { border-color: var(--brand); } .si-cell.other { border-color: var(--ink-2); }
.si-cell b, .si-cell small { display: block; padding: 0 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; } .si-cell small { color: var(--muted); font-size: 11px; }
.si-cell.apart > span { outline: 1px dashed var(--edge); outline-offset: -3px; }
.si-gap { flex: none; width: 92px; margin-left: 12px; padding: 4px 0 0 12px; border-left: 1px solid var(--edge); color: var(--muted); font-size: 12px; }
.si-dot { position: absolute; width: 0; height: 0; } .si-dot::before { content: attr(data-n); position: absolute; left: calc(var(--px) * -8); top: calc(var(--px) * -8); width: calc(var(--px) * 16); height: calc(var(--px) * 16);
  border: var(--px) solid #fff; outline: var(--px) solid var(--brand); border-radius: 50%; color: #fff; font-size: calc(var(--px) * 8); line-height: calc(var(--px) * 13.5); text-align: center; text-shadow: 0 0 calc(var(--px) * 2) #000; }
.si-over .br-stage { cursor: crosshair; } .si-over .br-stage > .si-tag { left: 10px; bottom: 10px; font-size: 13px; } .si button:disabled, .si-over button:disabled { opacity: .45; } .si-over .br-box.now { border-style: dashed; pointer-events: none; }
@media (max-width: 760px) {
  .si:not(.lapse):not(.sweeps) .si-main:has(.sw-stills) .si-panes { position: sticky; top: 0; z-index: 1; background: var(--plane); height: var(--si-stage-height, min(100vw, 39vh)); }
  .si:has(.sw-stills) { scroll-padding-top: var(--si-stage-height, min(100vw, 39vh)); }
  .si-clip-days :is(select, button), .si-card-video button, .si-compare, .si-pair-title button, .si-pair select { min-height: 44px; }
  .si-head .si-video, .si-pair .sw-stills h3 { display: none; }
  .si-head { column-gap: 6px; }
  .si-comparing { --si-stage-height: min(50vw, 39vh); }
  .si-comparing .si-pane figcaption { top: 3px; left: 3px; padding: 2px 5px; font-size: 11px; }
  .si-pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  .si-pair > div + div { margin: 0; padding: 0; border: 0; }
  .si-pair label { display: grid; grid-template-columns: minmax(0, 1fr); }
  .si-pair select { width: 100%; padding-inline: 4px; font-size: 13px; }
  .si-pair .sw-stills .lb-seg { display: flex; } .si-pair .lb-seg button { flex: 1; min-width: 0; min-height: 44px; padding-inline: 3px; font-size: 12px; }
  .si-pair .si-few .br-cell { width: calc(50% - 2px); } .si-pair .sw-stills button { max-width: 100%; white-space: normal; }
  .si-clip-days select { -webkit-appearance: menulist-button; }
  .rg.site.placing { grid-template-columns: 1fr; grid-template-rows: 46% 1fr; } .si { overflow: auto; } .si-main { flex: none; flex-direction: column; }
  .si-panes { flex: none; height: min(100vw, 62vh); } .si-info { width: auto; overflow: visible; padding-top: 10px; } .si-strip { order: -1; } .si-head { order: -2; } .si-head .grow:not(:empty) { order: 1; flex-basis: 100%; text-align: left; white-space: normal; } .si-main > .rg-line { position: fixed; bottom: 16px; max-width: calc(100% - 32px); }
}
"""

JS = r"""
// Sites: the same place seen again. Cards in a region, and one site opened: its days in a strip, and a picture that is stepped through in place.
const SI = {at: null, d: null, level: "close", shown: 48, view: null, stale: false, timer: null};
const SI_CELL = 240, SI_BIG = 1200, SI_AHEAD = 48, SI_CARDS = 48;
const SI_JOINED = {fit: "its marks match the others", sitting: "it was taken seconds apart from another one here", pair: "it goes with a picture taken here", person: "a person said so"};
const SI_SHORT = {sitting: "seconds apart", pair: "with its photo", person: "by a person"};
const SI_PLACED = {said: "a person said so", with: "from the photo it goes with", label: "from a model's label", seen: "read from the picture by a local model", near: "from the time it was taken", heard: "named aloud in the clip", site: "from its site, lined up with other views of this spot", alike: "from the placed photos it looks most like, where a local model's second look names the region too"};
// What places a photo or a site, in words.
const siWhy = (rg, p) => (SI_PLACED[p.basis] || "as read") + (p.narrowed ? ", which says " + rg.nameOf(p.narrowed.from) + ", narrowed to this part by a local model's reading of the picture" : "");
// Views of other sites or of none are laid here by several pairs of pictures together, where no one pair was sure enough.
const siPairs = by => lbMany(by.pairs, "pair") + " of pictures from " + lbMany(by.days, "day");
// Laid by its own site's window, since a person joined the two sites and no picture lines them up.
const siOwn = view => Boolean(view.fit) && view.fit.basis === "window";
const siAt = key => { const [source, place] = key.split("#"); return {source, at_ms: place === "image" ? null : +place.slice(6)}; };
const siFile = key => { const at = siAt(key); return at.source + (at.at_ms == null ? "" : "-" + at.at_ms); };
const siSum = text => { let h = 5381; for (let i = 0; i < text.length; i++) h = (h * 33 ^ text.charCodeAt(i)) >>> 0; return h.toString(36); };
// The address says how the picture is cut, so that one cut anew is asked for again.
const siUrl = (site, view, level, side) => { const u = scopedUrl("/views/" + site.id + "-" + level + "-" + siFile(view.view)); u.searchParams.set("t", TOKEN); u.searchParams.set("side", side);
  if (BR.fenced) u.searchParams.set("fenced", "1"); u.searchParams.set("v", siSum(JSON.stringify([site.window[level], view.fit]))); return u.href; };
// The small pictures of a region give way to the large one that plays above them.
const siSmall = () => { const img = el("img"); img.loading = "lazy"; img.fetchPriority = "low"; img.alt = ""; return img; };
const siShort = day => day ? new Date(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10)).toLocaleDateString(undefined, {day: "numeric", month: "short"}) : "No date";
const siSpan = s => !s.first || !s.last ? "No date" : s.first === s.last ? siShort(s.first) + " " + s.first.slice(0, 4) : siShort(s.first) + (s.first.slice(0, 4) === s.last.slice(0, 4) ? "" : " " + s.first.slice(0, 4)) + " to " + siShort(s.last) + " " + s.last.slice(0, 4);
const siWords = s => Object.keys(s.modalities || {}).join(" and ") || "microscope";
const siClose = some => { const n = Object.create(null); for (const s of some) for (const [word, m] of Object.entries(s.modalities || {})) n[word] = (n[word] || 0) + m; return n; };
const siCounts = (s, close = siClose([s])) => [[s.counts.photo, "photo"], [s.counts.still, "clip still"], ...Object.entries(close).map(([word, n]) => [n, word + " image"])].filter(([n]) => n).map(([n, one]) => lbMany(n, one)).join(", ");
const siPlaced = s => Boolean(s.place && s.place.region);
function siName(rg, s) { return (siPlaced(s) && rg.chart() ? rg.nameOf(s.place.region, s.place.side) : s.name) + (s.number ? " " + s.number : ""); }
// Its pictures are placed in regions that have nothing to do with each other, so none of them names the site.
const siClash = s => { const at = (s.place || {}).conflict || []; return at.length ? "Its pictures are placed in different regions: " + at.join(", ") + "." : ""; };
const siBegan = s => s.by_place ? "It is made of pictures that were compared because they are placed in one region." : "";
const siSaid = s => !RG.checked || (s.place || {}).basis === "said";
const siHere = rg => ((SI.d || {}).sites || []).filter(s => s.map === RG.map && s.subject === RG.subject && s.sources.some(rg.item));
const siLong = (a, b) => b.days - a.days || b.sources.length - a.sources.length || a.id.localeCompare(b.id);
// The sites in one region, or those nobody placed.
function siIn(rg, id, side) { const set = rg.within(id); return siHere(rg).filter(s => siPlaced(s) && set.has(s.place.region) && (!side || s.place.side === side || s.place.side == null) && siSaid(s)).sort(siLong); }
const siLoose = (rg, apart) => siHere(rg).filter(s => !siPlaced(s) && s.sources.every(x => !rg.item(x) || rg.apart(x)) === apart).sort(siLong);
const siWhen = s => s.days ? lbMany(s.days, "day") + " · " + siSpan(s) : "No date";
function siCard(rg, s, acts, note) {
  const card = el("div", "si-card"), open = rg.button("", "", "", () => go("regions/" + s.id)), two = el("span", "si-two"), by = Object.fromEntries(siHere(rg).map(x => [x.id, x]));
  s.covers.forEach(view => { const one = el("span"), img = siSmall(); img.src = siUrl(s, view, "close", SI_CELL); img.style.clipPath = siEdge(s, view, "close"); one.append(img); if (s.covers.length > 1) one.append(el("i", "si-tag", siShort(view.day))); two.append(one); });
  const close = siClose([s, ...(s.kind === "photo" ? s.goes_with.map(id => by[id]).filter(Boolean) : [])]);
  open.append(two, el("strong", "", siName(rg, s)), el("small", "", siWhen(s)), el("small", "", siCounts(s, close)), ...(s.counts.by_window ? [el("small", "", s.counts.by_window + " placed by " + (s.counts.by_window === 1 ? "its" : "their") + " own window")] : []), ...(s.counts.brought ? [el("small", "", s.counts.brought + " brought in by several pairs of pictures")] : []), ...(s.counts.by_place ? [el("small", "", s.counts.by_place.toLocaleString() + " found through " + (s.counts.by_place === 1 ? "its" : "their") + " region")] : []), ...(siBegan(s) ? [el("small", "", siBegan(s))] : []), ...(siClash(s) ? [el("small", "", siClash(s))] : []), ...(note ? [el("small", "", note)] : [])); open.dataset.site = s.id;
  card.append(open);
  if (s.clip_days) {
    const row = el("div", "si-card-video"), see = part => { SI.video = {id: s.id, part}; go("regions/" + s.id); };
    row.append(rg.button("si-card-best", "Best stills", "Video stills from " + lbMany(s.clip_days, "day"), () => see("stills")),
      rg.button("si-card-sweeps", "Sweeps", "Watch this site's video passes", () => see("sweeps")));
    card.append(row);
  }
  if (acts) card.append(acts); return card;
}
// Cards for some sites: those seen on several days first, since they show a change; ordinary pictures before the microscope's.
function siCards(rg, box, list, acts) {
  const mark = JSON.stringify([list.map(({lapse, ...s}) => s), SI.shown]), told = () => { const has = new Set(list.filter(lpAvailable).map(s => s.id)); lpMarked(box.querySelectorAll("[data-site] > strong"), name => has.has(name.parentNode.dataset.site)); };
  if (box.mark === mark) return told(); box.mark = mark; box.className = "si-list"; box.replaceChildren();
  let left = SI.shown;
  const once = list.filter(s => s.days < 2).length, word = s => s.kind === "close" ? siWords(s) + " " : "", words = [...new Set(list.map(word))].sort();
  for (const several of [true, false]) for (const which of words) {
    const text = which + "site", some = list.filter(s => word(s) === which && s.days > 1 === several); if (!some.length || left <= 0) continue;
    const cards = el("div", "si-cards"); some.slice(0, left).forEach(s => cards.append(siCard(rg, s, acts && acts(s)))); left -= some.length;
    box.append(el("h3", "", lbMany(some.length, text) + (several ? " seen on more than one day" + (once ? ", " + once + " more below on one day" : "") : some.every(s => s.days) ? " seen on one day" : " seen on one day or undated")), cards);
  }
  if (list.length > SI.shown) { const more = el("p"); more.append(rg.button("", "Show more sites (" + (list.length - SI.shown) + ")", "", () => { SI.shown += SI_CARDS; siCards(rg, box, list, acts); })); box.append(more); }
  told();
}
// Pictures opened in the viewer at one of them; a still opens its clip at that moment.
function siOpen(rg, views, view) {
  brOpen(views.map(v => rg.item(v.source) || {id: v.source, kind: v.at_ms != null ? "video" : "image", name: v.source, taken: v.when}), views.indexOf(view)); if (view.at_ms == null) return;
  // A frame's timestamp rounded down to milliseconds can still be in the preceding frame.
  const video = document.querySelector(".br-view video"); if (video) { const seek = () => { video.currentTime = (view.at_ms + .5) / 1000; }; if (video.readyState) seek(); else video.addEventListener("loadedmetadata", seek, {once: true}); }
}
const siLined = (site, view) => Boolean(view.fit) || view.view === site.anchor;
const siModality = (id, site) => (LP.open && LP.open.id === id ? LP.open.modality : site && site.id === id && site.lapse && site.lapse.modality) || "";
// Draws a row again but for what stays as it was, so that a press on that is not lost when something beside it comes or goes.
function siRow(box, next) {
  const old = [...box.children], row = next.map(n => { const i = old.findIndex(o => o.isEqualNode(n)); return i < 0 ? n : old.splice(i, 1)[0]; });
  old.forEach(o => o.remove()); row.forEach((n, i) => { if (box.children[i] !== n) box.insertBefore(n, box.children[i] || null); });
}
// Where a view's own picture lies in the window: what it does not show is left to the page.
function siEdge(site, view, level) {
  const f = view.fit, [l, t, w, h] = site.window[level]; if (!f || !f.aspects) return "";
  const [own, wide] = f.aspects, side = Math.max(w * wide, h), x = (l + w / 2) * wide - side / 2, y = t + h / 2 - side / 2;
  const at = ([px, py]) => { const mx = f.mirror ? -px : px; return [(f.a[0] * mx - f.a[1] * py + f.b[0] - x) / side * 100, (f.a[0] * py + f.a[1] * mx + f.b[1] - y) / side * 100]; }, mid = at([own / 2, .5]);
  return "polygon(" + [[0, 0], [own, 0], [own, 1], [0, 1]].map(corner => { const p = at(corner), far = Math.hypot(p[0] - mid[0], p[1] - mid[1]) || 1; // half a percent in, so that no line of the fill shows
    return p.map((v, i) => (v + (mid[i] - v) / far * .5).toFixed(2) + "%").join(" "); }).join(", ") + ")";
}
// A site's dated days, oldest first, each with its pictures that can be laid over the others in the order they were taken, and which of them stands for the day.
function siDays(site) {
  const days = new Map(); site.views.filter(v => v.day && siLined(site, v)).forEach(v => days.set(v.day, [...(days.get(v.day) || []), v]));
  const rank = v => [v.best_of_day ? 1 : 0, v.covers || 0, v.sharp || 0], better = (x, y) => { const a = rank(x), b = rank(y), at = a.findIndex((n, i) => n !== b[i]); return at >= 0 && b[at] > a[at] ? y : x; };
  return [...days].sort(([a], [b]) => a.localeCompare(b)).map(([day, views]) => ({day, views, best: views.indexOf(views.reduce(better))}));
}
function siClips(days, day) {
  const clips = days.map((d, i) => d.views.some(v => v.at_ms != null && !(v.fit && v.fit.mirror)) ? i : -1).filter(i => i >= 0);
  const gap = i => Math.abs(Date.parse(days[i].day) - Date.parse(day));
  const at = clips.reduce((best, i, n) => best < 0 || !day || gap(i) < gap(clips[best]) ? n : best, -1);
  return {days: clips, at};
}
// Keep the selected day where possible. Choosing the day on the opposite side swaps the two.
function siPairDates(dates, day, old, side) {
  if (old && old.every(d => dates.includes(d))) {
    if (side == null) return old;
    if (old[1 - side] === day) return [old[1], old[0]];
    return old.map((d, i) => i === side ? day : d);
  }
  const last = dates[dates.length - 1];
  return [day !== last && dates.includes(day) ? day : dates[0], last];
}
function siStillChoice(list, key) {
  return list.find(x => x.view === key) || list.find(x => x.plainer) || list.find(x => x.at_ms != null);
}
// A square the pictures are shown in, one over another: the next is raised once it is decoded, so that nothing blinks or moves.
function siPane() {
  const box = el("figure", "si-pane"), title = el("figcaption"), held = new Map(); let turn = 0, front = null, told = null; box.append(title);
  const load = (url, whole, edge, ahead) => { let p = held.get(url); if (p) return p;
    const img = new Image(); img.decoding = "sync"; img.alt = ""; if (whole) img.className = "whole"; else img.style.clipPath = edge; if (ahead) img.fetchPriority = "low"; p = {img, state: "loading"}; held.set(url, p); box.append(img);
    p.done = new Promise(ok => { img.onload = async () => { try { await img.decode(); } catch (e) { /* shown all the same */ } p.state = "ready"; ok(); }; img.onerror = () => { p.state = "failed"; ok(); }; }); img.src = url;
    if (held.size > 3 * SI_AHEAD) for (const [key, old] of held) if (old !== front && old !== p && old.state !== "loading") { old.img.remove(); held.delete(key); break; }
    return p; };
  const raise = (p, text) => { if (front && front !== p) front.img.classList.remove("on"); p.img.classList.add("on"); p.img.alt = text; front = p; title.textContent = text; if (told) { told.remove(); told = null; } };
  const drop = url => { held.get(url).img.remove(); held.delete(url); };
  return {box, load, ready: url => held.has(url) && held.get(url).state !== "loading",
    show(big, small, whole, edge, text) {
      const now = ++turn, large = load(big, whole, edge); if (large.state === "ready") return raise(large, text);
      const quick = load(small, whole, edge), first = () => { if (now === turn && large.state !== "ready" && quick.state === "ready") raise(quick, text); }; first(); quick.done.then(first);
      Promise.all([large.done, quick.done]).then(() => { if (now !== turn) return; if (large.state === "failed") drop(big); if (quick.state !== "failed" || large.state === "ready") return;
        drop(small); if (front) front.img.classList.remove("on"); front = null; title.textContent = text; if (!told) { told = el("p", "", "This picture could not be drawn."); box.append(told); } });
      large.done.then(() => { if (now === turn && large.state === "ready") raise(large, text); });
    }};
}
const siSure = f => f.sure == null ? "" : f.sure >= .85 ? ", sure" : f.sure >= .6 ? ", fairly sure" : ", not sure";
const siLaid = f => [Math.abs(f.turn) >= 5 ? "turned " + Math.round(Math.abs(f.turn)) + "°" : "", f.scale >= 1.15 || f.scale <= .87 ? "scaled " + f.scale.toFixed(f.scale < .1 ? 2 : 1) + "×" : "", f.mirror ? "mirrored" : ""].filter(Boolean).join(", ");
// Why a picture is in its site. One that its region led here says so, and one that was here already, that its region had it lined up.
const siReason = view => { const led = view.by_place && view.fit; return "In this site because " + (led && view.joined === "fit" ? "it was compared with the others of its region, and its marks match theirs" : view.brought && !view.brought.site && view.joined === "fit" ? "several pairs of pictures together show this place in it" : SI_JOINED[view.joined] || "it was put here") + "."
  + (led && view.joined !== "fit" ? " It could be lined up once it was compared with the others of its region." : ""); };
const siHow = (site, view) => view.view === site.anchor ? "The others are lined up with this one" + (site.counts.by_window ? ", but for " + site.counts.by_window + " placed by " + (site.counts.by_window === 1 ? "its" : "their") + " own window" : "") + "." : siOwn(view) ? "Placed by its own site's window, not lined up by the pictures. If it lies wrong, Line up… or a turn (↺ ↻) fixes it." : !view.fit ? "Not lined up, so shown whole."
  : (view.fit.basis === "person" ? "Lined up by a person" : "Lined up by itself on " + lbMany(view.fit.points || 0, "matching mark") + (view.brought && view.brought.pairs ? " in " + siPairs(view.brought) : "") + siSure(view.fit)) + (siLaid(view.fit) ? " (" + siLaid(view.fit) + ")" : "") + ".";
const siBrief = (site, view) => view.kind === "still" ? "▶ " + brTime(view.at_ms) + (siOwn(view) ? " · own window" : "") : siOwn(view) ? "own window" : [SI_SHORT[view.joined] || "", view.view === site.anchor ? "the reference" : !view.fit ? "" : view.fit.basis === "person" ? "by hand" : lbMany(view.fit.points || 0, "mark")].filter(Boolean).join(" · ");
// A site opened in the tab `rg`. It stays while it is corrected: what is drawn already is kept, and only what changed is asked for again.
function siView(rg) {
  const root = el("section", "si"), head = el("div", "si-head"), main = el("div", "si-main"), stage = el("div", "si-panes"), info = el("aside", "si-info"), strip = el("div", "si-strip"), panes = [siPane(), siPane()];
  root.append(head, main, strip); main.append(stage, info); stage.append(panes[0].box);
  let reading = null, site = null, days = [], apart = [], sight = [], picks = [{day: 0, at: 0}, {day: 0, at: 0}], active = 0, two = false, timer = null, queue = 0, last = null;
  const rowOf = view => rg.item(view.source) || {id: view.source, kind: view.at_ms != null ? "video" : "image", name: view.source, taken: view.when};
  const viewOf = pick => pick.apart != null ? apart[pick.apart] : days[pick.day] && days[pick.day].views[pick.at];
  const pickOf = key => { const at = apart.findIndex(v => v.view === key); if (at >= 0) return {apart: at}; for (let d = 0; d < days.length; d++) { const k = days[d].views.findIndex(v => v.view === key); if (k >= 0) return {day: d, at: k}; } return null; };
  const urls = view => siLined(site, view) ? [siUrl(site, view, SI.level, SI_BIG), siUrl(site, view, SI.level, SI_CELL), false, siEdge(site, view, SI.level)] : [brUrl("large", siFile(view.view)), brUrl("thumb", siFile(view.view)), true, ""];
  const dated = view => rgDay(view.when || view.day) + (view.at_ms == null ? "" : " · ▶ " + brTime(view.at_ms)) + (siOwn(view) ? " · by its own window" : siLined(site, view) ? "" : " · not lined up");
  const loose = () => apart.filter(v => !siLined(site, v)), own = () => site.views.filter(v => siOwn(v) && pickOf(v.view));
  const since = view => { if (!view.day || !site.first) return ""; const n = Math.round((Date.parse(view.day) - Date.parse(site.first)) / 864e5); return n ? lbMany(n, "day") + " after the first" : "the first day"; };
  function show() {
    if (peeked) { peeked = false; detailed = null; } // a frame that is none of the site's own pictures stood here
    (two ? [0, 1] : [0]).forEach(i => { const view = viewOf(picks[i]); if (view) panes[i].show(...urls(view), dated(view)); });
    panes.forEach((p, i) => p.box.classList.toggle("on", two && i === active));
    strip.querySelectorAll(".si-cell").forEach(c => { const on = pick => c.dataset.apart != null ? pick.apart === +c.dataset.apart : pick.apart == null && pick.day === +c.dataset.day; c.setAttribute("aria-pressed", on(picks[active])); c.classList.toggle("other", two && on(picks[1 - active])); });
    const cell = strip.querySelector('[aria-pressed="true"]'); if (cell && (cell.offsetLeft < strip.scrollLeft || cell.offsetLeft + cell.offsetWidth > strip.scrollLeft + strip.clientWidth)) strip.scrollLeft = cell.offsetLeft - (strip.clientWidth - cell.offsetWidth) / 2;
    details(); ahead();
  }
  // The days nearest the one shown are drawn before they are asked for, a few at a time.
  async function ahead() {
    const now = ++queue, pick = picks[active], at = pick.apart == null ? pick.day : days.length - 1, pane = panes[two ? active : 0];
    const list = days.map((d, i) => [Math.abs(i - at), d.views[d.best]]).sort((a, b) => a[0] - b[0]).slice(0, SI_AHEAD).map(([, view]) => urls(view));
    let next = 0; const run = async () => { while (next < list.length && now === queue && root.isConnected && !plays()) { const [big, , whole, edge] = list[next++]; await pane.load(big, whole, edge, true).done; } };
    if (list.length) await pane.load(list[0][0], list[0][2], list[0][3]).done;
    await Promise.race([Promise.all(sight), new Promise(ok => setTimeout(ok, 4000))]); run(); run(); run();
  }
  const pickDay = i => ({day: i, at: days[i].best});
  // What can take the place of the picture and its strip, one of them at a time.
  let comparison = null, resume = null;
  const inside = {root, stage, strip, info, stills, site: () => site, picked: () => viewOf(picks[active]), header: () => header(), stop: () => stop(), alone: () => leaves(), fix: (...x) => fix(...x), few: (...x) => few(...x), open: view => open(view),
    peek: view => { stop(); peeked = view.view; info.querySelectorAll(".si-few [aria-pressed=true]").forEach(c => c.setAttribute("aria-pressed", false)); panes[two ? active : 0].show(...urls(view), dated(view)); holds(view.view); },
    back: view => { stage.replaceChildren(...(two ? panes : panes.slice(0, 1)).map(p => p.box)); stage.classList.toggle("two", two); if (view) { const at = days.findIndex(d => d.day === view.day); picks[active] = pickOf(view.view) || (at >= 0 ? pickDay(at) : picks[active]); } detailed = null; header(); cells(); show(); }};
  const lapse = lpSite(rg, inside), sweeps = swSite(rg, inside), plays = () => lapse.on() || sweeps.on() || Boolean(comparison), leaves = () => { lapse.leave(); sweeps.leave(); closeComparison(); };
  function step(n) { const p = picks[active];
    if (p.apart != null) { const to = p.apart + n; if (to < 0 && days.length) picks[active] = pickDay(days.length - 1); else if (apart[to]) picks[active] = {apart: to}; else return; }
    else { if (!days[p.day + n]) return; picks[active] = pickDay(p.day + n); }
    show(); }
  function within(n) { const p = picks[active]; if (p.apart != null || !days[p.day].views[p.at + n]) return; picks[active] = {day: p.day, at: p.at + n}; show(); }
  const run = rg.button("", "Play", "", play), stop = () => { clearInterval(timer); timer = null; lpPut(run, {textContent: "Play"}); }; run.dataset.play = "";
  // Two days side by side, or a wide view, is stepped through where it stands.
  const lapses = () => lapse.can() && !two && SI.level === "close";
  function play() { if (timer) return stop(); if (lapses()) return lapse.play(); if (days.length < 2) return; run.textContent = "Pause";
    timer = setInterval(() => { if (!root.isConnected) return stop(); if (document.querySelector("[role=dialog]")) return; const p = picks[active], to = p.apart != null ? 0 : (p.day + 1) % days.length;
      const pane = panes[two ? active : 0], [big, , whole, edge] = urls(days[to].views[days[to].best]); if (!pane.ready(big)) { pane.load(big, whole, edge); return; } picks[active] = pickDay(to); show(); }, 900); }
  function pair(on) { leaves(); if (on === two) return; stop(); two = on; stage.classList.toggle("two", two);
    if (two) { let right = picks[0].apart != null || picks[0].day ? picks[0] : pickDay(Math.max(0, days.length - 1)); if (!days.length && !right.apart && apart[1]) right = {apart: 1}; picks = [days.length ? pickDay(0) : {apart: 0}, right]; active = 1; stage.append(panes[1].box); }
    else { picks[0] = picks[active]; active = 0; panes[1].box.remove(); } header(); show(); }
  panes.forEach((p, i) => { p.box.onclick = () => { if (two && active !== i) { active = i; show(); } }; });
  const seg = (choices, value, act) => { const s = el("span", "lb-seg"); for (const [key, text, label] of choices) { const b = rg.button("", text, label, () => act(key)); b.setAttribute("aria-pressed", key === value); s.append(b); } return s; };
  function level(to) { leaves(); if (SI.level === to) return; SI.level = to; header(); cells(); show(); }
  function closeComparison() {
    if (!comparison) return;
    comparison = null; root.classList.remove("si-comparing");
    resume = peeked; inside.back(); resume = null;
    const button = info.querySelector(".si-compare");
    if (button) { button.focus({preventScroll: true}); button.scrollIntoView({block: "nearest"}); }
  }
  // Only the two dates on screen ask for stills. Changing one side leaves the other pane and its selection in place.
  function compare(saved) {
    stop();
    const dates = siClips(days).days.map(i => days[i].day);
    if (dates.length < 2) return closeComparison();
    const day = inside.picked().day;
    const state = comparison = {dates: siPairDates(dates, day, saved && saved.dates), chosen: saved ? saved.chosen : new Map([[day, peeked]])};
    const box = el("div", "si-pair"), title = el("div", "si-pair-title"), done = rg.button("", "Done", "Return to the site's pictures (Esc)", closeComparison);
    title.append(el("strong", "", "Compare video stills"), done);
    stage.replaceChildren(); stage.classList.add("two"); root.classList.add("si-comparing");
    info.replaceChildren(title, box); info.scrollTop = 0;
    const sides = [0, 1].map(i => {
      const name = i ? "Right" : "Left", side = el("div"), label = el("label", "", name), menu = el("select"), stills = el("div"), pane = siPane();
      for (const d of dates) { const option = el("option", "", lpDate(d)); option.value = d; menu.append(option); }
      menu.setAttribute("aria-label", name + " video day");
      menu.onchange = () => { state.dates = siPairDates(dates, menu.value, state.dates, i); sides.forEach(draw => draw()); };
      label.append(menu); stage.append(pane.box); box.append(side); side.append(label, stills);
      const display = x => pane.show(...urls(x), dated(x));
      let date;
      return () => {
        if (date === state.dates[i]) return;
        menu.value = date = state.dates[i];
        const peek = x => { state.chosen.set(date, x.view); display(x); };
        const start = list => { const x = siStillChoice(list, state.chosen.get(date)); if (x) peek(x); return x; };
        display(days.find(d => d.day === date).views.find(v => v.at_ms != null && !(v.fit && v.fit.mirror)));
        stills.replaceChildren(swStills(rg, {...inside, start, peek}, date));
      };
    });
    sides.forEach(draw => draw());
    header();
    if (!saved) { done.focus({preventScroll: true}); title.scrollIntoView({block: "start"}); }
  }
  function stills(day) {
    leaves(); stop();
    const picked = viewOf(picks[active]), clips = siClips(days, day || (picked && picked.day));
    if (clips.at < 0) return;
    const i = clips.days[clips.at];
    if (picks[active].day !== i) picks[active] = pickDay(i);
    show();
    const target = info.querySelector(".si-clip-days select, .sw-stills");
    if (target) { target.focus({preventScroll: true}); (target.closest(".si-clip-days") || target).scrollIntoView({block: "start"}); }
  }
  const best = rg.button("si-best", "Best stills", "Show the best video frames on this day or the nearest day with a clip", () => stills());
  function header() {
    const on = plays(), note = el("span", "grow muted", lapse.note()); note.title = lapse.note(); lpPut(run, {title: lapses() ? "Play the time-lapse (space)" : "Step through the days by itself (space)", disabled: days.length < 2 && !lapses()});
    const title = lapse.on() && site.lapse.lead && !site.lapse.separate ? rg.nameOf(site.place.region, site.place.side) : siName(rg, site);
    siRow(head, [rg.button("", "‹ " + rg.title(), "Back to the photos (Esc)", () => rg.leave()), el("h2", "", title + (lapse.on() && site.lapse.modality ? " · " + site.lapse.modality : "")), el("span", "muted", lapse.on() ? siSpan(site.lapse) : siWhen(site) + " · " + siCounts(site)), note,
      ...(loose().length && !on ? [rg.button("", loose().length + " not lined up", "Show the pictures that are not lined up", () => { stop(); picks[active] = {apart: apart.indexOf(loose()[0])}; show(); })] : []),
      ...(own().length && !on ? [rg.button("", own().length + " by " + (own().length === 1 ? "its" : "their") + " own window", "Show the pictures the others do not line up with: each lies where its own site's window put it", () => { stop(); const list = own(), at = list.findIndex(v => v === viewOf(picks[active])); picks[active] = pickOf(list[(at + 1) % list.length].view); show(); })] : []),
      ...(on ? [] : [run]), seg([["close", "Close", "The place itself (C)"], ["wide", "Wide", "With what is around it (C)"]], on ? null : SI.level, level), seg([[false, "One", "One picture (T)"], [true, "Two", "Two days side by side (T)"]], on ? null : two, pair), ...lapse.button(),
      ...(site.sweeps ? [...(siClips(days).days.length ? [best] : []), el("span", "si-video", "Sweeps"), ...sweeps.button()] : [])]);
  }
  function cells() {
    const at = strip.scrollLeft, near = picks[active].apart == null ? picks[active].day : days.length; let year = null; strip.replaceChildren(); sight = [];
    // Those in sight are asked for at once and before the large pictures, the rest as the strip is scrolled to them.
    const drawn = (img, k) => { img.alt = ""; if (Math.abs(k - near) > Math.ceil(strip.clientWidth / 96)) { img.loading = "lazy"; return; } img.fetchPriority = "high"; sight.push(new Promise(ok => { img.onload = img.onerror = ok; })); };
    days.forEach((d, i) => { const view = d.views[d.best], c = rg.button("si-cell", "", dated(view) + " · " + siHow(site, view), () => { stop(); picks[active] = pickDay(i); show(); }), box = el("span"), img = el("img"), y = (d.day || "").slice(0, 4);
      drawn(img, i); img.src = siUrl(site, view, SI.level, SI_CELL); img.style.clipPath = siEdge(site, view, SI.level); box.append(img); if (d.views.length > 1) box.append(el("i", "si-tag", d.views.length + " pictures")); c.dataset.day = i;
      c.append(box, el("b", "", siShort(d.day) + (y !== year && y ? " " + y : "")), el("small", "", siBrief(site, view))); year = y; strip.append(c); });
    apart.forEach((view, i) => { const lined = siLined(site, view); if (!i || (!lined && siLined(site, apart[i - 1]))) strip.append(el("div", "si-gap", lined ? "No date" : "Not lined up, so shown whole"));
      const c = rg.button("si-cell", "", dated(view), () => { stop(); picks[active] = {apart: i}; show(); }), box = el("span"), img = el("img"); drawn(img, days.length + i); img.src = urls(view)[1]; img.style.clipPath = urls(view)[3]; box.append(img); c.dataset.apart = i; c.classList.toggle("apart", !lined);
      c.append(box, el("b", "", siShort(view.day)), el("small", "", siBrief(site, view))); strip.append(c); });
    strip.scrollLeft = at;
  }
  const few = (views, on, act) => { const box = el("div", "si-few"); views.forEach(([key, src, text, label, edge]) => { const c = rg.button("br-cell", "", label, () => act(key)), img = el("img"); img.loading = "lazy"; img.alt = ""; img.src = src; if (edge) img.style.clipPath = edge; c.append(img); if (text) c.append(el("small", "", text)); c.setAttribute("aria-label", label + (text ? " " + text : "")); c.setAttribute("aria-pressed", key === on); box.append(c); }); return box; };
  function open(view) { stop(); siOpen(rg, [view], view); }
  let detailed = null, peeked = false, bound = null;
  // What corrects the day's picture works only while that is the one on the stage: a best still of its clips may stand there to be looked at.
  function holds(key) {
    if (!bound) return; const off = key !== bound.view; bound.title.textContent = off ? "The day's picture is not shown" : "Is this wrong?";
    for (const [b, says] of bound.acts) { b.disabled = off; b.title = off ? "Press the day in the strip to bring its picture back first" : says; }
  }
  function details() {
    if (plays()) return; const pick = picks[active], view = viewOf(pick), mark = JSON.stringify([view, pick, site, SI.level, siHere(rg).filter(s => site.goes_with.includes(s.id) || site.offers.some(o => o.site === s.id))]); if (mark === detailed) return; detailed = mark;
    const acts = (...b) => { const box = el("div", "rg-acts"); box.append(...b); return box; }, at = info.scrollTop; info.replaceChildren(); bound = null; if (!view) return;
    const d = pick.apart == null ? days[pick.day] : null, still = view.at_ms != null, one = still ? "still" : "picture";
    info.append(el("h3", "", rgDay(view.when || view.day)), el("p", "muted", [since(view), view.when && view.when.length > 10 ? view.when.slice(11, 16) : "", d ? "day " + (pick.day + 1) + " of " + days.length + (loose().length && !own().length ? " lined up" : "") : ""].filter(Boolean).join(" · ")),
      el("p", "", (still ? "Still from a clip, at " + brTime(view.at_ms) : view.kind === "close" ? brCap(brWords([view])) + " image" : "Photo") + ". " + (view.view === site.anchor ? "" : siReason(view))), el("p", "", siHow(site, view)),
      acts(rg.button("", still ? "Open the clip at " + brTime(view.at_ms) : "Open the photo", "Open the whole original", () => open(view))));
    if (d && site.sweeps && d.views.some(v => v.at_ms != null && !(v.fit && v.fit.mirror))) {
      const key = resume, start = list => { const x = list.find(x => x.view === key); if (x) inside.peek(x); return x; };
      const clips = siClips(days, d.day), strip = swStills(rg, key ? {...inside, start} : inside, d.day); strip.tabIndex = -1;
      if (clips.days.length > 1) {
        const nav = el("div", "si-clip-days"), menu = el("select");
        menu.setAttribute("aria-label", "Day with video stills");
        clips.days.forEach(i => { const o = el("option", "", lpDate(days[i].day)); o.value = days[i].day; menu.append(o); });
        menu.value = d.day; menu.onchange = () => stills(menu.value);
        const move = (n, text, title) => { const i = clips.days[clips.at + n], b = rg.button("", text, title, () => stills(days[i].day)); b.disabled = i == null; return b; };
        nav.append(move(-1, "‹", "Previous day with video stills"), menu, move(1, "›", "Next day with video stills"));
        info.append(nav, rg.button("si-compare", "Compare dates", "Choose one video still from each of two days", () => compare()));
      }
      info.append(strip);
    }
    const other = site.views.find(v => v.view !== view.view && siLined(site, v)) || site.views.find(v => v.view !== view.view), wrong = [];
    if (other) wrong.push(rg.button("", "Not this site", "This " + one + " shows another place", () => fix("Taken out of " + siName(rg, site) + ".", "answer", {views: [view.view], said: "apart", anchor: view.view === site.anchor ? other.view : site.anchor})));
    if (view.view !== site.anchor) {
      if (view.fit) wrong.push(rg.button("", "↺", "Turn it a quarter to the left", () => turn(view, -1)), rg.button("", "↻", "Turn it a quarter to the right", () => turn(view, 1)));
      wrong.push(rg.button("", "Line up…", "Mark the same points in both pictures", () => lineUp(view)));
      if (view.fit && view.fit.basis === "person") wrong.push(rg.button("", "As it was read", "Go back to how Collator placed it", () => fix("Back to how Collator placed it.", "fit", {view: view.view, anchor: site.anchor, pairs: null, quarter: null})));
    }
    wrong.push(rg.button("", still ? "Hide whole clip" : "Hide as mistake", "Hide this source from all sites on the map", () => { stop(); rg.hide(view.source); }));
    const title = el("h3", "", "Is this wrong?"), moments = (view.stills || []).length ? few(view.stills.map(ms => [ms, brUrl("thumb", view.source + "-" + ms), brTime(ms), "Show this moment here instead"]), null, ms => another(view, ms)) : null;
    bound = {view: view.view, title, acts: [...wrong, ...(moments ? moments.children : [])].map(b => [b, b.title])}; info.append(title, acts(...wrong));
    if (d && d.views.length > 1) info.append(el("h3", "", lbMany(d.views.length, "picture") + " this day"), few(d.views.map((v, i) => [i, siUrl(site, v, SI.level, SI_CELL), v.at_ms == null ? "" : "▶ " + brTime(v.at_ms), "Show this one (↑ ↓)", siEdge(site, v, SI.level)]), pick.at, i => { stop(); picks[active] = {day: pick.day, at: i}; show(); }));
    if (moments) info.append(el("h3", "", "Other moments of the clip"), moments);
    const place = site.place || {}, set = [rg.button(siPlaced(site) ? "" : "btn", siPlaced(site) ? "Elsewhere…" : "Name this place…", "Choose where on the figure or in the list", () => { stop(); rg.placeSite(site); }), rg.button("", "New window…", "Choose the part of the picture to show", reframe)];
    if (site.window.set_by === "person") set.push(rg.button("", "Window as it was read", "Go back to the part Collator chose", () => fix("Back to the window Collator chose.", "window", {anchor: site.anchor, box: null, level: SI.level})));
    info.append(el("h3", "", "This site"), el("p", "", siPlaced(site) ? rg.nameOf(place.region, place.side) + ": " + siWhy(rg, place) + "." : siClash(site) || "Nothing says where this is yet."), ...(siBegan(site) ? [el("p", "", siBegan(site))] : []), acts(...set));
    for (const id of site.goes_with) { const s = siHere(rg).find(x => x.id === id || x.also.includes(id)); if (s) info.append(acts(rg.button("", s.kind === "close" ? "Closer up: " + siCounts(s) : "The photos of this place: " + lbMany(s.counts.photo, "photo"), "Open the site it goes with", () => go("regions/" + id)))); }
    const maybe = site.offers.map(o => [siHere(rg).find(x => x.id === o.site || x.also.includes(o.site)), o.shown_by]).filter(([s]) => s); if (maybe.length) info.append(el("h3", "", "The same place?"));
    for (const [s, by] of maybe) info.append(siCard(rg, s, acts(rg.button("btn", "Same place", "Make them one site", () => join(s, "same")), rg.button("", "No", "They are two places", () => join(s, "apart"))), by ? siPairs(by) + " show" + (by.pairs === 1 ? "s" : "") + " one place" : ""));
    if (peeked) holds(peeked); info.scrollTop = at;
  }
  const read = id => api("/api/sites/site?series=1&id=" + encodeURIComponent(id) + "&modality=" + encodeURIComponent(siModality(id, site)) + (RG.checked ? "&confirmed=1" : "") + (BR.fenced ? "&fenced=1" : ""));
  async function join(s, said) { let anchor; try { anchor = (await read(s.id)).anchor; } catch (e) { return say(e.message); }
    return fix(said === "same" ? "Joined with " + siName(rg, s) + "." : "Kept apart from " + siName(rg, s) + ".", "answer", {views: [anchor], said, anchor: site.anchor}); }
  const turn = (view, quarter) => fix("Turned a quarter to the " + (quarter > 0 ? "right" : "left") + ".", "fit", {view: view.view, anchor: site.anchor, quarter});
  function another(view, ms) { const to = view.source + "#frame:" + ms, beside = view.view === site.anchor ? site.views.find(v => v.source !== view.source) || view : {view: site.anchor};
    return fix("The moment at " + brTime(ms) + " stands here now.", "answer", {views: [to], was: view.view, said: "same", anchor: beside.view, ...(view.joined === "person" && beside !== view ? {instead: view.view} : {})}, to); }
  // Answers on the days of a time-lapse may follow each other closely, so each waits for the one before, and the site is read again after the last. Of the rest, none is taken while another is on its way.
  function fix(text, to, body, then) {
    const mine = {to, said: JSON.stringify([to, body])}, before = last; if (before && (to !== "lapse" || before.to !== "lapse" || before.said === mine.said)) return before.done;
    const was = lapse.on() ? lapse.at() : sweeps.on() ? sweeps.at() : viewOf(picks[active]).view; last = mine; stop(); if (!before) say(""); return mine.done = said();
    async function said() {
      if (before) await before.done; let now;
      try { const d = await post("/api/sites/" + to, {...body, site: site.id, fenced: BR.fenced}); rg.done(text, d.undo, to === "window" ? null : was); SI.stale = true; now = d.site; } catch (e) { say(e.message); now = before ? site.id : undefined; }
      try { if (last === mine && now !== undefined) await (root.isConnected ? again(now, then) : rg.sites()); } catch (e) { say(e.message); } finally { if (last === mine) last = null; }
    }
  }
  // Reads the site again and stays at the picture shown, or at its place in time where it is gone.
  async function again(id, then) {
    // A background refresh can overtake Undo before the return picture reaches the player.
    if (!then && reading && reading.id === id) then = reading.view;
    const part = SI.video && SI.video.id === id ? SI.video.part : reading && reading.id === id && reading.part; SI.video = null;
    const mine = reading = {id, view: then, part}, late = () => mine !== reading || !root.isConnected;
    try {
      if (!id) return rg.leave("Too few pictures are left there to make a site.");
      let now; try { now = await read(id); } catch (e) { if (!late()) throw e; return; }
      if (late()) return;
      if (LP.open && LP.open.still) { if (LP.open.id === id && !then) then = LP.open.still; LP.open = null; }
      take(now, then, part);
    } finally { if (reading === mine) reading = null; }
  }
  function take(now, then, part) {
    const keys = picks.map(p => site && viewOf(p) && viewOf(p).view), was = picks.map(p => p.day || 0), first = !site; site = now; SI.at = now.id;
    days = siDays(site); apart = [...site.views.filter(v => siLined(site, v) && !v.day), ...site.views.filter(v => !siLined(site, v))].filter(v => !v.repeats);
    picks = picks.map((p, i) => (then && i === active && pickOf(then)) || (keys[i] && pickOf(keys[i])) || (days.length ? pickDay(first ? days.length - 1 : Math.min(was[i], days.length - 1)) : {apart: 0}));
    rg.opened(site); lapse.take(first, then);
    if (part) SW.back = part === "sweeps" ? site.id : null;
    sweeps.take(); header();
    if (comparison) { if (site.sweeps) return compare(comparison); closeComparison(); }
    if (plays()) return;
    cells(); if (first) strip.scrollLeft = strip.scrollWidth;
    if (part && !site.sweeps) say("No video passes are lined up for this site yet.");
    if (part === "stills" && site.sweeps && siClips(days).days.length) stills(); else show();
  }
  // A picture over the page to work on, with the viewer's zoom and pan.
  function over(title, press) {
    say("");
    const view = el("div", "br-view si-over"), bar = el("header"), told = el("strong", "", title), body = el("div", "br-body"), stages = el("div", "br-stages"); view.setAttribute("role", "dialog"); view.setAttribute("aria-modal", "true"); view.setAttribute("aria-label", "Line up pictures");
    const close = () => { document.removeEventListener("keydown", keys); window.removeEventListener("hashchange", close); view.remove(); };
    const keys = e => { if (e.metaKey || e.ctrlKey || e.altKey) return; if (e.key === "Escape") { e.preventDefault(); close(); } else if (press && press(e.key)) e.preventDefault(); };
    told.setAttribute("role", "status"); bar.append(told, el("span", "grow")); body.append(stages); view.append(bar, body); document.addEventListener("keydown", keys); window.addEventListener("hashchange", close); document.body.append(view);
    return {bar, told, stages, close};
  }
  function stageOf(o, view) { const s = brStage({...rowOf(view), id: siFile(view.view), kind: "image"}); s.stage.append(el("i", "si-tag", siShort(view.day || (view.when || "").slice(0, 10)) + (view.view === site.anchor ? " · the reference" : ""))); o.stages.append(s.stage); return s; }
  // Brings a part of a stage's picture to the middle once the picture's own size is known.
  function near(s, [l, t, w, h]) { s.pan.querySelector("img").addEventListener("load", () => { const [across, down] = [s.stage.clientWidth, s.stage.clientHeight]; s.k = Math.min(across / (w * s.w), down / (h * s.h)) * .8; s.x = across / 2 - (l + w / 2) * s.w * s.k; s.y = down / 2 - (t + h / 2) * s.h * s.k; s.fitted = false; s.draw(); }, {once: true}); }
  const reference = () => site.views.find(v => v.view === site.anchor) || {view: site.anchor, ...siAt(site.anchor)};
  function lineUp(view) {
    stop(); const points = [[], []], o = over("", key => key === "Enter" ? (save.click(), true) : key === "Backspace" ? (back.click(), true) : false);
    const back = rg.button("", "Take back the last point", "Backspace", () => { const p = points[points[1].length >= points[0].length ? 1 : 0].pop(); if (p) p.dot.remove(); tell(); });
    const save = rg.button("btn", "Line up", "Enter", () => { const at = (s, p) => [p.at[0] * s.w / s.h, p.at[1]], pairs = points[1].map((p, i) => [at(stages[1], p), at(stages[0], points[0][i])]); o.close(); fix("Lined up by hand.", "fit", {view: view.view, anchor: site.anchor, pairs}); });
    o.bar.append(back, save, rg.button("", "Cancel", "Esc", o.close));
    const stages = [stageOf(o, reference()), stageOf(o, view)]; stages.forEach(s => s.fit()); near(stages[0], site.window.wide);
    const tell = () => { const [a, b] = points.map(p => p.length); save.disabled = a !== b || a < 2; back.disabled = !(a + b);
      o.told.textContent = a > b ? "Click the same point in the right picture." : b > a ? "Click the same point in the left picture." : a === 0 ? "Click a point you can find in both pictures." : a === 1 ? "Now a second point, far from the first." : "Line up now, or add more points to be exact."; };
    stages.forEach((s, i) => { let from = null; s.stage.ondblclick = null; s.stage.addEventListener("pointerdown", e => { from = [e.clientX, e.clientY]; });
      s.stage.addEventListener("pointerup", e => { if (!from || Math.hypot(e.clientX - from[0], e.clientY - from[1]) > 4 || points[i].length > points[1 - i].length) return;
        const at = s.place(e), dot = el("div", "si-dot"); dot.dataset.n = points[i].length + 1; dot.style.left = at[0] * 100 + "%"; dot.style.top = at[1] * 100 + "%"; s.pan.append(dot); points[i].push({at, dot}); tell(); }); });
    tell();
  }
  function reframe() {
    stop(); const o = over("Drag across the part to show, in the picture the others are lined up with."), s = stageOf(o, reference()), now = el("div", "br-box now"); s.fit();
    o.bar.append(rg.button("", "Cancel", "Esc", o.close)); brBox(now, site.window[SI.level]); s.pan.append(now);
    s.mark(box => { // the window is square, and holds all that was dragged across
      const side = Math.min(Math.max(box[2] * s.w, box[3] * s.h), s.w, s.h), w = side / s.w, h = side / s.h, keep = (mid, size) => Math.max(0, Math.min(1 - size, mid - size / 2));
      o.close(); fix("A new window.", "window", {anchor: site.anchor, box: [keep(box[0] + box[2] / 2, w), keep(box[1] + box[3] / 2, h), w, h], level: SI.level}); });
  }
  const keys = e => {
    if (!root.isConnected) return document.removeEventListener("keydown", keys);
    if (!site || RG.placing || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("[role=dialog]") || ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName) || (e.key === " " && e.target.closest("button, a")) || (lapse.on() && lapse.key(e)) || (sweeps.on() && sweeps.key(e))) return;
    if (comparison && e.key === "Escape") { e.preventDefault(); return closeComparison(); }
    const act = {ArrowLeft: () => step(-1), ArrowRight: () => step(1), ArrowUp: () => within(-1), ArrowDown: () => within(1), Home: () => { if (days.length) { picks[active] = pickDay(0); show(); } }, End: () => { if (days.length) { picks[active] = pickDay(days.length - 1); show(); } },
      c: () => level(plays() || SI.level === "close" ? "wide" : "close"), t: () => pair(plays() || !two), " ": play, Escape: () => rg.leave()}[e.key.length === 1 ? e.key.toLowerCase() : e.key];
    if (!act || (plays() && /^Arrow/.test(e.key)) || (comparison && ["Home", "End", " "].includes(e.key))) return; e.preventDefault(); if (/^(Arrow|Home|End)/.test(e.key)) stop(); act();
  };
  document.addEventListener("keydown", keys);
  // A button used with the pointer gives the keyboard back, so that the space bar plays and never gives an answer a second time.
  root.addEventListener("click", e => { const b = e.detail && e.target.closest("button, a"); if (b) b.blur(); });
  return {root, main, again, unlisten: () => { stop(); lapse.stop(); sweeps.stop(); document.removeEventListener("keydown", keys); }, details: () => { if (site) details(); }};
}
"""
