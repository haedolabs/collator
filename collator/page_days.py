"""Every day of a region on the page's Regions tab: one picture for each day that has an ordinary one placed there.

A day is shown by the time-lapse of a site there, by another lined-up picture of a site, or by a whole photo or clip, the
first of these there is. They stand as small pictures under the region's stage. The timeline also takes other pictures of a date. A day whose picture is not lined up, and a day that shows none, comes with the
reason. Where no site of a region has a time-lapse, the first and the latest of its days stand on the stage as they were
taken. Nothing of it is recorded: it is worked out from the sites and their time-lapses each time the sites are listed. What
a fence holds back is left out, as in Browse.
"""
from __future__ import annotations

import base64
import re
from datetime import date

from . import CollatorError, clip_stills, media, page_browse, page_lapse, page_sites, photo_fits, photo_lapse, photo_pairs, photo_regions, photo_series, photo_sites, region_maps

PICTURE = re.compile(r"/views/whole-(src-[0-9a-f]{12})(?:-([0-9]{1,9}))?")
STRENGTH = ("said", "with", "label", "seen", "heard", "site", "alike", "near")  # what places a photo, strongest first
ROW = ("view", "source", "at_ms", "kind", "when", "day")
HELD = ("said", "unread", "lost")  # left out of a time-lapse by a person or for a picture that could not be read, so not cut to its site either
# Why a day's picture lies on no other, or why a day shows none, beside the reasons of photo_lapse.WHY. The page has the words.
WHY = ("alone", "once", "unlined", "elsewhere", "single", "comparing", "making", "failed", "apart", "several", "unlooked", "close")


def _placed(ws, metas, state) -> list:
    """Each dated photo, microscope image, and clip that is placed. A clip is shown by its best still. One that cannot
    stand for a day of its region says `why`: it is set apart, or a clip placed in several regions, since nothing says which
    of them a still shows, or one with no still."""
    cards, _ = photo_sites._regions(ws, metas, state)
    views = photo_sites._views(ws, state, metas, cards)
    photo_sites._sharpness(views, photo_sites._readings_kept(ws, photo_fits.Kept(ws))[0])
    stills, out = {}, []
    for view in views.values():
        if view["at_ms"] is not None and (view["source"] not in stills or (view["sharp"] or 0) > (stills[view["source"]]["sharp"] or 0)):
            stills[view["source"]] = view
    for sid, card in cards.items():
        when, clip, why, still = state[sid]["capture"]["captured_at"], card["kind"] == "clip", None, None
        if not when or not card["places"]:
            continue
        if card["kind"] != "close" and (not photo_sites._eligible(card) or card["apart"] == photo_regions.REGISTERED):
            why = "apart"
        elif clip:
            still = stills.get(sid)
            why = "several" if len({(place["region"], place["side"]) for place in card["places"]}) > 1 else None if still else "unlooked"
        view = still["view"] if still else photo_fits.view_key(sid)
        out.append({"view": view, "source": sid, "at_ms": still["at_ms"] if still else None, "kind": "still" if still else card["kind"], "when": when, "day": when[:10],
                    "map": card["map"], "subject": card["subject"], "places": card["places"], "sharp": (views.get(view) or {}).get("sharp") or 0, "why": why,
                    **({"modality": photo_pairs.word(state[sid])} if card["kind"] == "close" else {})})
    return out


def gathered(ws, sites, metas, state) -> dict:
    """What can show each region, but for the time-lapses, which come and go while the sites stay as they are. By map,
    subject, region, side, and whether only what a person confirmed counts: the sites placed there, and by day the best
    photo, those that cannot stand for it, and the microscope's images. A picture with no side may be of either side it was
    not refused; a region that is only offered to a photo has nothing of it."""
    charts, strips, homes = region_maps.installed(ws), {}, {}

    def of(row, region, side, basis, refused=()):
        chart = charts.get(row["map"])
        for asked in (None, *(chart.sides if chart is not None and chart.sided(region) else ())):
            if not asked or side == asked or (side is None and asked not in refused):
                for said in (False, True) if basis == "said" else (False,):
                    yield strips.setdefault((row["map"], row["subject"], region, asked, said), {"sites": [], "best": {}, "unfit": {}, "close": {}})

    for site in sites:
        lined = {view["day"]: view for view in page_sites.days(site) if view["day"]}
        loose = {}
        for view in site["views"]:
            if view["day"] and not page_sites._lined_up(site, view):
                loose.setdefault(view["day"], view)
            homes.setdefault(view["view"], []).append((site, page_sites._lined_up(site, view)))
        place = site["place"] or {}
        for strip in of(site, place["region"], place.get("side"), place.get("basis")) if place.get("region") else ():
            strip["sites"].append((site, lined, loose))
            if site["kind"] == "close":
                for view in site["views"]:
                    if view["day"]:
                        strip["close"].setdefault(view["day"], {})[view["view"]] = {key: view[key] for key in (*ROW, "modality")}
    placed = _placed(ws, metas, state)
    for row in placed:
        for place in row["places"]:
            rank = (STRENGTH.index(place["basis"]) if place["basis"] in STRENGTH else len(STRENGTH), -row["sharp"], row["when"], row["view"])
            shown = {**{key: row[key] for key in ROW}, "side": place["side"], "basis": place["basis"], "narrowed": place.get("narrowed")}
            for strip in of(row, place["region"], place["side"], place["basis"], place.get("not", ())):
                if row["kind"] == "close":
                    strip["close"].setdefault(row["day"], {})[row["view"]] = {key: row[key] for key in (*ROW, "modality")}
                elif row["why"]:
                    strip["unfit"].setdefault(row["day"], {**shown, "why": row["why"]})
                elif row["day"] not in strip["best"] or rank < strip["best"][row["day"]][0]:
                    strip["best"][row["day"]] = (rank, shown)
    return {"strips": strips, "homes": homes, "sources": frozenset(metas), "series": photo_series.gather(placed, state)}


def _span(lapse) -> int:
    return (date.fromisoformat(lapse["last"]) - date.fromisoformat(lapse["first"])).days if lapse["pictures"] else 0


def every(ws, pool, lapses, numbers, comparing=False) -> list:
    """Each region's days, oldest first, from what was `gathered` and the time-lapses there are now: `days` with the picture
    that shows each, and `left` with the days that show none. `why` says of a shown one what keeps it from lying on another."""
    out, failing = [], {}

    def failed(site):
        if site["id"] not in failing:
            try:
                failing[site["id"]] = photo_lapse.failed(ws, site)
            except Exception:  # noqa: BLE001 - as in page_lapse.brief, one site never takes the list with it
                failing[site["id"]] = True
        return failing[site["id"]]

    def unmade(site, lined):
        """Why a site with no time-lapse to show has none."""
        return ("comparing" if comparing else "once") if len(lined) < photo_lapse.LEAST else "failed" if lapses.get(site["id"]) is None or failed(site) else "making"

    def left_out(site, day):
        """Why the time-lapse of a site does not show a day it could, and the row that says so."""
        row = next((row for row in lapses[site["id"]]["left_out"] if row["day"] == day), None)
        return (row["why"], row) if row and row["source"] in pool["sources"] else ("new", None)

    def cuts(site, lined):
        """The lined-up pictures of a site that no time-lapse shows, by day, each with the reason."""
        lapse = lapses.get(site["id"])
        if not (lapse or {}).get("ready"):
            return {day: (view, unmade(site, lined)) for day, view in lined.items()}
        held, best = {row["day"] for row in lapse["left_out"] if row["why"] in HELD}, {row["day"]: row["view"] for row in lapse["left_out"]}
        named = {view["view"]: view for view in site["views"] if page_sites._lined_up(site, view)}
        return {day: (named.get(best.get(day), view), left_out(site, day)[0]) for day, view in lined.items()
                if day not in held and all(row["day"] != day for row in lapse["pictures"])}

    def alone(shown, here):
        """Why a photo shown whole lies on no other, and the site that has it."""
        at = sorted(pool["homes"].get(shown["view"], ()), key=lambda home: (home[0]["id"] not in here, not home[1], home[0]["number"]))
        if not at:
            return "comparing" if comparing else "alone", None
        site, lined = at[0]
        if not lined:
            return "comparing" if comparing else "unlined", site["id"]
        if site["id"] in here and (lapses.get(site["id"]) or {}).get("ready"):
            return left_out(site, shown["day"])[0], site["id"]
        dated = {view["day"] for view in site["views"] if view["day"] and page_sites._lined_up(site, view)}
        return unmade(site, dated) if len(dated) < photo_lapse.LEAST else "elsewhere", site["id"]

    for (name, subject, region, side, said), strip in pool["strips"].items():
        shown, left, here = {}, {}, {site["id"] for site, *_ in strip["sites"]}
        ordinary = [one for one in strip["sites"] if one[0]["kind"] != "close"]
        made = sorted((one for one in ordinary if (lapses.get(one[0]["id"]) or {}).get("ready")),
                      key=lambda one: (-len((lapse := lapses[one[0]["id"]])["pictures"]), -_span(lapse), numbers.get(one[0]["id"]) or 0, one[0]["id"]))
        for site, lined, _ in made:
            fits = {view["view"]: view["fit"] for view in site["views"]}
            for row in lapses[site["id"]]["pictures"]:
                if row["day"] not in shown and row["source"] in pool["sources"]:
                    shown[row["day"]] = {**{key: row[key] for key in ROW}, "from": "lapse", "site": site["id"], "side": site["place"].get("side"),
                                         "fit": fits.get(row["view"]), **({"frame": True} if row["frame"] else {})}
        for site, lined, _ in sorted(ordinary, key=lambda one: (-len(one[0]["views"]), one[0]["number"])):
            for day, (view, why) in cuts(site, lined).items():
                if day not in shown:
                    shown[day] = {**{key: view[key] for key in (*ROW, "fit")}, "from": "site", "site": site["id"], "side": site["place"].get("side"), "why": why}
        for day, (_, picture) in strip["best"].items():
            if day not in shown:
                why, site = alone(picture, here)
                shown[day] = {**picture, "from": "whole", "site": site, "why": why}
        together = {}
        for picture in shown.values():
            if picture["from"] == "lapse":
                together.setdefault(picture["site"], []).append(picture)
        for pictures in together.values():
            if len(pictures) == 1:
                pictures[0]["why"] = "single"

        def lacks(day, row, why, site=None):
            if day not in shown and day not in left:
                left[day] = {**{key: row[key] for key in ROW}, "why": why, "site": site}

        for site, lined, _ in made:
            for row in lapses[site["id"]]["left_out"]:
                if row["source"] in pool["sources"]:
                    lacks(row["day"], row, row["why"], site["id"])
            for day, view in lined.items():
                lacks(day, view, "new", site["id"])
        for site, _, loose in ordinary:
            for day, view in loose.items():
                lacks(day, view, "comparing" if comparing else "unlined", site["id"])
        for day, row in strip["unfit"].items():
            lacks(day, row, row["why"])
        for day, views in strip["close"].items():
            if day not in shown and day not in left:
                images = sorted(views.values(), key=lambda view: (view["when"], view["view"]))
                left[day] = {**images[0], "why": "close", "site": None, "views": images}
        instruments = {}
        for images in strip["close"].values():
            for image in images.values():
                instruments.setdefault(image["modality"], []).append(image)
        for images in instruments.values():
            images.sort(key=lambda r: (r["when"], r["view"]))
        out.append({"map": name, "subject": subject, "region": region, "side": side, "said": said,
                    **({"instruments": instruments} if instruments else {}),
                    "days": [shown[day] for day in sorted(shown)], "left": [left[day] for day in sorted(left)]})
    return out


def asked(ws, named, side, fenced=False) -> bytes:
    """A whole photo, or a clip's whole picture at a moment, at the size of a stage: by its match with PICTURE."""
    sid, at_ms = named[1], None if named[2] is None else int(named[2])
    if side not in map(str, page_lapse.SIDES):
        raise CollatorError("not found")
    item, meta = page_browse._known(ws, sid, fenced)
    if at_ms is None:
        return page_browse._decode(ws, sid, meta, item["capture"], int(side))
    if item["capture"]["media_type"] != "video":
        raise CollatorError("not found")
    with page_sites._drawing:
        return base64.b64decode(media.visual.view(clip_stills.image(ws, sid, meta, at_ms), None, int(side))["jpeg"], validate=True)


CSS = """
.dy { display: flex; flex-direction: column; align-items: flex-start; gap: 8px; margin-top: 14px; } .dy:empty { display: none; } #view .dy > h3 { margin: 4px 0 0; } .dy > .si-strip { box-sizing: border-box; width: 100%; padding: 0 0 10px; }
.dy-list { width: 100%; max-width: 640px; } .dy-list:empty, .dy-parts:empty { display: none; } #view .dy-list h3 { margin: 6px 0 4px; }
.dy-parts { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; } .dy-parts button { padding: 3px 9px; }
"""

JS = r"""
// Every day of a region, a small picture for each, from the list the sites come with.
const DY_WHY = {alone: "No other day's picture lies on it", once: "Its site has pictures lined up on one day only", unlined: "Its site holds it, not lined up", elsewhere: "Lined up in a site that is not placed here", single: "No other day here is shown by its site", comparing: "Its pictures are still being compared", making: "The time-lapse of its site is still to be made", failed: "The time-lapse of its site could not be made",
  apart: "Set apart, as no picture of the subject itself", several: "A clip placed in several regions, and nothing says which moment shows this one", unlooked: "A clip with no still chosen yet", close: "Only close-up images"};
const dyWhole = (view, side) => { const u = scopedUrl("/views/whole-" + siFile(view)); u.searchParams.set("t", TOKEN); u.searchParams.set("side", side); if (BR.fenced) u.searchParams.set("fenced", "1"); return u.href; };
const dyAt = (rg, region, side) => ((SI.d || {}).every || []).find(x => x.map === RG.map && x.subject === RG.subject && x.region === region && x.side === (side || null) && x.said === RG.checked);
// The words of a picture cut to its site, with the reason where the site's time-lapse gave one.
const dyCutTo = (rg, s, v) => { const why = !v.why || DY_WHY[v.why] ? "" : lpWhy(v); return "Cut to " + siName(rg, s) + ", not lined up" + (why ? ": " + why[0].toLowerCase() + why.slice(1) : ""); };
const dyCount = (n, one) => (n ? n.toLocaleString() : "No") + " " + one + (n === 1 ? "" : "s");
// The days of the region chosen, each with what its picture is.
function dyDays(rg) {
  const at = dyAt(rg, RG.at, RG.side); if (!at) return null;
  const by = Object.fromEntries(siHere(rg).map(s => [s.id, s])), known = v => rg.item(v.source), many = new Map(); at.days.forEach(v => { if (v.from === "lapse") many.set(v.site, (many.get(v.site) || 0) + 1); });
  const pictures = at.days.filter(v => known(v) && (v.from === "whole" || by[v.site])).map(v => {
    const s = v.from !== "whole" && by[v.site], side = RG.side || !v.side ? "" : v.side[0].toUpperCase() + v.side.slice(1) + " · ", lined = v.from === "lapse" && !v.why, still = v.at_ms == null ? "" : " · ▶ " + brTime(v.at_ms);
    return {...v, lined, whole: !s, says: side + (lined ? "Lined up with " + lbMany(many.get(v.site) - 1, "other day") : s ? dyCutTo(rg, s, v) : "As taken, not lined up") + still}; });
  const left = at.left.filter(known), names = [...pictures, ...left].map(v => v.site && by[v.site] && siName(rg, by[v.site])); return {pictures, left, lined: pictures.filter(v => v.lined).length, days: pictures.length + left.length, mark: siSum(JSON.stringify([pictures, left, names]))};
}
// The first and the latest picture of the region chosen, as they were taken. Of a region with two sides both show one, the one seen over the longer time; where neither was seen on two days, each says which it shows.
function dyEnds(rg) {
  const chart = rg.chart(), r = chart && chart.regions.find(x => x.id === RG.at), sides = !r || !r.sided ? [] : RG.side ? [RG.side] : chart.sides, days = side => (dyAt(rg, RG.at, side) || {days: []}).days.filter(v => rg.item(v.source));
  const ends = (list, side) => list.length > 1 ? [{side, pair: [list[0], list[list.length - 1]]}] : [], long = x => Date.parse(x.pair[1].day) - Date.parse(x.pair[0].day);
  return sides.flatMap(side => ends(days(side).filter(v => v.side === side), side)).sort((a, b) => long(b) - long(a))[0] || ends(days(RG.side).map(v => sides.length ? {...v, says: v.side || "side not known"} : v), null)[0] || null;
}
// Its site, with the time-lapse at that picture where that shows it; a whole picture opens in the viewer.
function dyOpen(rg, v, list) {
  if (v.from === "whole") return siOpen(rg, list, v);
  LP.open = v.from === "lapse" ? {id: v.site, view: v, play: false, goes: true, days: false, lent: null} : {id: v.site, still: v.view};
  go("regions/" + v.site);
}
const dySays = d => dyCount(d.pictures.length, "day") + " shown" + (d.pictures.length ? ": " + [d.lined && d.lined.toLocaleString() + " lined up", d.lined < d.pictures.length && (d.pictures.length - d.lined).toLocaleString() + " as taken"].filter(Boolean).join(", ") : "") + (d.left.length ? ". " + d.left.length.toLocaleString() + " not shown" : "");
// Under the stage: the days of the region's parts, which are listed there and not here, then the region's own days as small pictures, with how many there are of each kind and the reasons.
function dyFoot(rg) {
  const box = el("div", "dy"), title = el("h3", "", "A picture for each day"), list = el("div", "dy-list"), strip = el("div", "si-strip"), parts = el("div", "dy-parts"), instruments = el("div", "dy-parts"); let data = null, open = false, at = null;
  const count = rg.button("dy-count", null, "The days that are not lined up or not shown, and why", () => { open = !open; days(); });
  const site = id => siHere(rg).find(s => s.id === id);
  function row(v) {
    const views = v.views || [v], still = v.at_ms != null, line = el("div", "lp-left"), says = el("div"), act = el("div", "rg-acts"), s = v.site && site(v.site), img = siSmall(), what = views.length > 1 ? "Open the " + views.length + " images" : still || v.kind === "clip" ? "Open the clip" : v.kind === "close" ? "Open the image" : "Open the photo";
    const cell = rg.button("br-cell", "", what + " of " + lpDate(v.day), () => siOpen(rg, views, views[0])); img.src = brUrl("thumb", siFile(v.view)); cell.append(img); act.append(rg.button("dy-open", what, what + " of " + lpDate(v.day), () => siOpen(rg, views, views[0])), ...(s ? [rg.button("dy-site", "Open " + siName(rg, s), "Open the site", () => go("regions/" + s.id))] : []));
    says.append(el("strong", "", lpDate(v.day)), el("small", "", v.from !== "whole" && v.from && s ? dyCutTo(rg, s, v) + (DY_WHY[v.why] ? ". " + lpWhy(v) + "." : ".") : lpWhy(v) + (v.views ? " (" + views.length + ")" : "") + "."), act); line.append(cell, says); return line;
  }
  function days() {
    const taken = data ? data.pictures.filter(v => !v.lined) : [], some = Boolean(data && taken.length + data.left.length); if (!some) open = false;
    lpPut(count, {textContent: data ? dySays(data) : "", disabled: !some, "aria-expanded": open});
    const part = (text, rows) => rows.length ? [el("h3", "", text), ...rows.map(row)] : [];
    lpRedraw(list, open ? data.mark : null, () => open ? [...part("Not shown", data.left), ...part("As taken", taken)] : []);
  }
  function small() {
    const of = data ? data.pictures.slice() : [], wholes = of.filter(v => v.whole), by = Object.fromEntries(siHere(rg).map(s => [s.id, s])), src = v => v.whole ? brUrl("thumb", siFile(v.view)) : siUrl(by[v.site], v, "close", SI_CELL); if (RG.order === "new") of.reverse();
    lpRedraw(strip, [data && data.mark, of.map(src)], () => { let year = null; return of.map(v => { const s = !v.whole && by[v.site], side = !RG.side && v.side, still = v.at_ms == null ? "" : " · ▶ " + brTime(v.at_ms), y = v.day.slice(0, 4), span = el("span"), img = siSmall();
      const cell = rg.button("si-cell", "", rgDay(v.when) + " · " + v.says + "." + (s ? " Opens its site." : " Placed here: " + siWhy(rg, v) + "."), () => dyOpen(rg, v, wholes));
      img.src = src(v); if (v.whole) img.className = "whole"; else img.style.clipPath = siEdge(s, v, "close");
      span.append(img); cell.append(span, el("b", "", siShort(v.day) + (y !== year ? " " + y : "")), el("small", "", (side ? side + " · " : "") + (v.lined ? "lined up" : s ? "site" + (s.number ? " " + s.number : "") : "whole") + still)); year = y; return cell; }); });
  }
  function inside() {
    const chart = rg.chart(), here = chart ? chart.regions.filter(r => r.within === RG.at) : [], asked = r => r.sided ? RG.side : null;
    const all = here.map(r => { const set = rg.within(r.id); return [r, new Set(chart.regions.filter(x => set.has(x.id)).flatMap(x => (dyAt(rg, x.id, asked(x)) || {days: []}).days.map(v => v.day))).size]; }).filter(([, n]) => n);
    lpRedraw(parts, [RG.at, RG.side, all.map(([r, n]) => [r.id, n])], () => all.length ? [el("span", "muted", "Placed in its parts:"), ...all.map(([r, n]) => { const b = rg.button("", rg.nameOf(r.id, asked(r)) + " · " + lbMany(n, "day"), "Show " + rg.nameOf(r.id, asked(r)), () => rg.choose(r.id, asked(r))); b.dataset.part = r.id; return b; })] : []);
  }
  return {box, draw(place) {
    data = dyDays(rg); if (at !== place) { at = place; open = false; } days(); small(); inside(); const several = data && data.pictures.length > 1;
    const groups = Object.entries((dyAt(rg, RG.at, RG.side) || {}).instruments || {}).map(([word, rows]) => [word, rows.filter(v => rg.item(v.source))]).filter(([, rows]) => rows.length);
    lpRedraw(instruments, groups, () => groups.map(([word, rows]) => rg.button("", word + " · " + lbMany(rows.length, "image"), "Browse " + word + " images", () => siOpen(rg, rows, rows[0]))));
    lpLay(box, [...(instruments.children.length ? [instruments] : []), ...(parts.children.length ? [parts] : []), ...(several ? [title] : []), ...(data && data.days ? [count, list] : []), ...(several ? [strip] : [])]);
  }};
}
"""
