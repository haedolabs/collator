"""Time-lapses on the Regions tab. Each place has a timeline, with separate sequences for each instrument.

The cached pictures belong to individual windows. A person can choose a picture or exclude a date in the window that
supplied it. The same timeline plays in the region and in an open site, and supplies the pictures for a saved video.
"""
from __future__ import annotations

import re

from . import CollatorError, page_browse, page_results, page_sites, photo_auto, photo_fits, photo_lapse, photo_series, photo_sites

PICTURE = re.compile(r"/views/(site-[0-9a-f]{12})-(original|normalized)-([0-9a-f]{12})-(src-[0-9a-f]{12})(?:-([0-9]{1,9}))?")
FILM = re.compile(r"time-lapse-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}(?:-[0-9]+)?-[0-9a-f]{8}\.mp4")
MARK = re.compile(r"[0-9a-f]{12}")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
SIDES = (800, 1200)  # a stage in a region's pane, and one that fills the page
WHY = {"show": "the picture for this day of the time-lapse, chosen on the page", "leave": "this day left out of the time-lapse on the page",
       "frame_out": "frames left out of the time-lapse on the page", "frame_back": "removed frames put back in the time-lapse on the page",
       "back": "a word on this day of the time-lapse taken back on the page", "undo": "an answer on the time-lapse undone on the page"}


def read(ws, site) -> dict | None:
    """The time-lapse of one site of a list, or None where there is none or it cannot be read: one that cannot never takes
    the list with it."""
    try:
        return photo_lapse.of(ws, site)
    except Exception:  # noqa: BLE001
        return None


def brief(ws, site, found=None) -> dict | None:
    """What the list of sites says of a site's time-lapse, or None where there is none to show; `found` is that time-lapse
    where it was read already."""
    try:
        found = found or photo_lapse.of(ws, site)
        return found and {"mark": found.get("mark"), "ready": found["ready"], "behind": found.get("behind", False), "pictures": len(found.get("pictures", ())), "days": found["days"],
                          "first": found.get("first"), "last": found.get("last"),
                          **({"failed": True} if not found["ready"] and photo_lapse.failed(ws, site) else {})}
    except Exception:  # noqa: BLE001 - as in read
        return None


def _ahead(ws):
    """The run after intake while it has yet to make the time-lapses, unless this page is making them itself."""
    return None if photo_lapse.progress(ws)["running"] else photo_auto.ahead(ws, "lapse")


def run(ws, sites=None) -> dict:
    """The work the list waits for, after the pictures of `sites` are lined up: their time-lapses, one after another."""
    try:
        now = _ahead(ws) or (photo_lapse.progress(ws) if sites is None else photo_lapse.in_background(ws, sites))
    except Exception as e:  # noqa: BLE001 - nor does one that cannot be begun
        now = {"running": False, "done": 0, "of": 0, "stopped": f"The time-lapses could not be made: {e}"}
    return {**now, "what": "lapses"}


def series_of(ws, site, fenced=False, confirmed=False, all_photos=False, index=None, modality=None):
    found = index or page_sites._index(ws, fenced)
    for members, photos, separate in photo_series.groups(found["sites"], found["days"], confirmed):
        if modality and members[0].get("modality") != modality:
            continue
        if any(s["id"] == site["id"] for s in members):
            by_id = {s["id"]: s for s in found["sites"]}
            lapses = {s["id"]: read(ws, by_id[s["id"]]) for s in members}
            made = photo_series.plan(members, photos, lapses, separate, all_photos)
            if made:
                return made
    return None


def one(ws, site_id, fenced=False, series=False, confirmed=False, all_photos=False, modality=None) -> dict:
    """Read a place through time. The individual crops are still made and checked by their own sites."""
    site, number = page_sites._site(ws, site_id, fenced)
    series = series or bool(modality)
    if not modality and len(site.get("modalities", {})) > 1:
        raise CollatorError("Choose the instrument for this time-lapse.")
    index = page_sites._index(ws, fenced) if series else None

    def current():
        return series_of(ws, site, fenced, confirmed, all_photos, index, modality) if series else photo_lapse.of(ws, site)

    found = current()
    if not found:
        raise CollatorError("This site has too few days for a time-lapse.")
    lining, coming, out = photo_sites.progress(ws)["running"], False, {}
    if not lining and (not found["ready"] or found["behind"]):
        waiting = [s for s in index["sites"] if s["id"] in found["waiting"]] if "waiting" in found else [site]
        now = photo_lapse.in_background(ws, waiting, first=True)
        found = current()
        if not found:
            raise CollatorError("This site has too few days for a time-lapse.")
        if not found["ready"] or found["behind"]:
            coming = bool(now["running"] or _ahead(ws)) and any(not photo_lapse.failed(ws, s) for s in waiting)
            out = {"stopped": now["stopped"]} if now.get("stopped") and not coming else {}
    return {**found, "id": site["id"], "number": number, "name": site["name"], "place": site["place"], "coming": coming, "lining": lining, **out}


def asked(ws, named, side, fenced=False) -> bytes:
    """The picture an address names, by its match with PICTURE."""
    site_id, how, mark, sid, at_ms = named.groups()
    if side not in map(str, SIDES):
        raise CollatorError("not found")
    page_browse._known(ws, sid, fenced)
    site, _ = page_sites._site(ws, site_id, fenced)
    view = photo_fits.view_key(sid, None if at_ms is None else int(at_ms))
    if not any(row["view"] == view for row in (*photo_lapse._members(site), *(photo_lapse.of(ws, site) or {}).get("pictures", ()))):
        raise CollatorError("not found")
    with page_sites._drawing:
        return photo_lapse.picture(ws, site, mark, view, how, int(side))


def answer(ws, body) -> dict:
    """What to show of one day: this picture, nothing, or again what Collator chooses. What undoes an answer comes as the
    steps to `put_back`."""
    fenced, day, view, back = body.get("fenced") is True, body.get("day"), body.get("view"), body.get("take_back", False)
    if "put_back" in body:
        steps = body["put_back"]
        undo = photo_lapse.put_back(ws, steps, WHY["undo"])["undo"]
        return page_sites._after(ws, body, [step[key] for step in steps for key in ("anchor", "view")], _undone(undo))
    if "frames" in body:
        frames, show = body["frames"], body.get("show")
        if not isinstance(frames, list) or not frames or type(show) is not bool:
            raise CollatorError("Choose the frames to remove or put back.")
        opened, _ = page_sites._site(ws, body.get("site"), fenced)
        modality = body.get("modality")
        group_members = None
        if show and body.get("series") is True:
            index = page_sites._index(ws, fenced)
            for members, _, _ in photo_series.groups(index["sites"], index["days"], body.get("confirmed") is True):
                if modality and members[0].get("modality") != modality:
                    continue
                if any(s["id"] == opened["id"] for s in members):
                    by_id = {s["id"]: s for s in index["sites"]}
                    group_members = [by_id[s["id"]] for s in members]
                    break
        items = []
        for row in frames:
            if not isinstance(row, dict) or not isinstance(row.get("day"), str) or not DAY.fullmatch(row["day"]):
                raise CollatorError("Choose a frame of the time-lapse.")
            owner = page_sites._site(ws, row["site"], fenced)[0] if row.get("site") else opened
            if row.get("day_out") is True:
                if not show:
                    raise CollatorError("Choose a frame of the time-lapse.")
                if row.get("view") is not None:
                    page_sites._view(ws, row["view"], fenced)
                items.append((owner, row["day"], None))
                for member in group_members or ():
                    if member["id"] == owner["id"]:
                        continue
                    sub = photo_lapse.for_instrument(member, modality) if modality else member
                    if sub.get("said_days", {}).get(row["day"]) == photo_lapse.OUT:
                        items.append((member, row["day"], None))
                continue
            view = page_sites._view(ws, row.get("view"), fenced)
            items.append((owner, row["day"], view))
            for member in group_members or ():
                if member["id"] == owner["id"]:
                    continue
                sub = photo_lapse.for_instrument(member, modality) if modality else member
                if sub.get("out_frames", {}).get(view) == row["day"]:
                    items.append((member, row["day"], view))
        undo = photo_lapse.exclude(ws, items, show, WHY["frame_back" if show else "frame_out"], modality=modality)["undo"]
        return page_sites._after(ws, body, [*(site["anchor"] for site, _, _ in items), opened["anchor"]], _undone(undo))
    if not isinstance(day, str) or not DAY.fullmatch(day):
        raise CollatorError("Choose a day of the time-lapse.")
    if type(back) is not bool or (back and view is not None) or (not back and "view" not in body):
        raise CollatorError("Choose a picture for the day, leave the day out, or take the answer back.")
    opened, _ = page_sites._site(ws, body.get("site"), fenced)
    site = page_sites._site(ws, body["owner"], fenced)[0] if body.get("owner") else opened
    if view is not None:
        view = page_sites._view(ws, view, fenced)
    undo = photo_lapse.answer(ws, site, day, view, back, WHY["back" if back else "leave" if view is None else "show"], modality=body.get("modality"))["undo"]
    return page_sites._after(ws, body, [site["anchor"], opened["anchor"]], _undone(undo))


def _undone(steps) -> list:
    return page_sites._steps("lapse", [{"put_back": steps}] if steps else [])


def followed(ws, site_id, was, view, fenced=False) -> list:
    """Where a day was to be shown by one still of a clip, and another moment now stands in its place, that day's word goes
    over to it. The steps that undo it."""
    try:
        return _undone(photo_lapse.follow(ws, page_sites._site(ws, site_id, fenced)[0], was, view, WHY["show"])["undo"])
    except CollatorError:  # the site is gone, and with it the day
        return []


def film(ws, body) -> dict:
    """The time-lapse as a video, drawn as asked, and the address that opens it."""
    how, mark = body.get("how"), body.get("mark")
    if how not in (photo_lapse.ORIGINAL, photo_lapse.NORMALIZED):
        raise CollatorError("Choose Original or Normalized.")
    if not isinstance(mark, str) or not MARK.fullmatch(mark):
        raise CollatorError("Choose the time-lapse to save.")
    fenced = body.get("fenced") is True
    site, _ = page_sites._site(ws, body.get("site"), fenced)
    if not body.get("modality") and len(site.get("modalities", {})) > 1:
        raise CollatorError("Choose the instrument for this time-lapse.")
    if body.get("series") is True or body.get("modality"):
        found = page_sites._index(ws, fenced)
        series = series_of(ws, site, fenced, body.get("confirmed") is True, body.get("all") is True, found, body.get("modality"))
        made = photo_lapse.series_film(ws, found["sites"], series, mark, how)
    else:
        made = photo_lapse.film(ws, site, mark, how)
    return {**made, "open": "/exports/" + made["name"]}


def film_file(ws, name):
    """A video made here, open for reading, by its name in this workspace's exports folder."""
    folder = ws.root / "exports"
    if not FILM.fullmatch(name) or (folder / name).is_symlink():
        raise CollatorError("not found")
    try:
        return page_results._open(folder, name)
    except (OSError, ValueError, RuntimeError):
        raise CollatorError("not found") from None


CSS = """
.lp { container-type: inline-size; margin: 4px 0 18px; } .lp:empty { display: none; } .lp > p { margin: 0; }
.lp-pic.playing { background: #202020; } .lp-one.whole > * { object-fit: contain; } .lp-one.whole { background: #808080; }
.lp-months { display: flex; gap: 5px; overflow-x: auto; padding: 3px 0; scrollbar-width: thin; } .lp-months:empty { display: none; }
.lp-months button { flex: none; padding: 3px 7px; font-size: 12px; }
.lp-acts [hidden] { display: none; }
.lp-top { display: flex; align-items: center; min-height: 32px; margin-bottom: 10px; }
.lp-stage { display: grid; grid-template-columns: minmax(0, 400px) minmax(0, 1fr); gap: 12px 20px; } .lp-stage.two { grid-template-columns: minmax(0, 1fr); }
.lp-pic { position: relative; display: block; flex: none; width: 100%; aspect-ratio: 1; margin: 0; padding: 0; border: 0; border-radius: 0; overflow: hidden; isolation: isolate; background: var(--track); }
.lp-one, .lp-one > * { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; } .lp-one { display: flex; align-items: center; justify-content: center; opacity: 0; background: var(--track); color: var(--muted); }
.lp-two { display: grid; grid-template-columns: repeat(2, minmax(0, clamp(240px, 42vh, 480px))); gap: 4px 8px; align-items: end; outline: none; } .lp-two figure { min-width: 0; margin: 0; } .lp-two figcaption { margin-bottom: 4px; } .lp-two strong { margin-right: 8px; }
.lp-stage .lp-two .lp-pic { width: 100%; margin: 0; color: var(--muted); } .lp-two img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; pointer-events: none; } .lp-two img.whole { object-fit: contain; }
.lp-date, .lp-wait { pointer-events: none; position: absolute; z-index: 2; left: 8px; top: 8px; padding: 2px 9px; font-size: 14px; color: #fff; background: rgba(0,0,0,.65); border-radius: 4px; } .lp-wait { top: 42px; font-size: 13px; }
:is(.lp-date, .lp-wait):empty { display: none; } .lp-date:empty + .lp-wait { top: 8px; }
.lp-side { display: flex; flex-direction: column; gap: 12px; min-width: 0; } #view .lp-side h3 { margin: 0; } .si.lapse .si-info > p { margin: 0 0 4px; } .si.lapse .si-info > .rg-acts { margin: 10px 0; }
.lp-sites { display: flex; flex-wrap: wrap; gap: 6px; } .lp-sites[hidden] { display: none; } .lp-sites button { padding: 3px 9px; }
.lp-rail { position: relative; height: 34px; margin: 0 8px; cursor: pointer; touch-action: pan-y; border-radius: 4px; }
.lp-rail::before { content: ""; position: absolute; left: 0; right: 0; top: 16px; height: 2px; background: var(--edge); }
.lp-rail i { position: absolute; top: 17px; transform: translate(-50%, -50%); }
.lp-dot { width: var(--dot, 8px); height: var(--dot, 8px); border-radius: 50%; background: var(--ink-2); box-shadow: 0 0 0 1px var(--plane); }
.lp-tick { width: 1px; height: 12px; background: var(--muted); opacity: .55; }
.lp-now { width: 4px; height: 26px; border-radius: 2px; background: var(--brand-text); box-shadow: 0 0 0 1.5px var(--plane); }
.lp-tip { position: absolute; z-index: 1; bottom: 32px; padding: 2px 8px; font-size: 12px; white-space: nowrap; background: var(--plane); border: 1px solid var(--edge); border-radius: 6px; pointer-events: none; }
.lp-ends { display: flex; justify-content: space-between; gap: 12px; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.lp-acts { display: flex; flex-wrap: wrap; gap: 8px 10px; align-items: center; } .lp-nav { display: inline-flex; gap: 4px; align-items: center; } .lp-nav button { padding: 5px 9px; } .lp-go { min-width: 68px; } .lp-note { margin: 0; font-size: 13px; }
.lp-count { align-self: flex-start; } .lp button:disabled { opacity: .45; }
.lp-bar { flex: none; box-sizing: border-box; min-height: 145px; display: flex; flex-direction: column; gap: 8px; padding: 6px 16px 10px; } .lp-bar .lp-acts { flex: 1 1 auto; } .lp-save { min-width: 136px; } .lp-open { margin-left: auto; }
.lp-row { display: flex; flex-wrap: wrap; gap: 8px 14px; align-items: center; }
.si.lapse .si-panes { position: relative; } .si.lapse .lp-pic { width: min(100cqw, 100cqh); } .lp-pic.over { position: absolute; inset: 0; margin: auto; background: none; }
.lp-film { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; margin-left: auto; font-size: 13px; } .lp-film:empty { display: none; } .lp-film small { color: var(--muted); overflow-wrap: anywhere; }
.lp-left { display: flex; gap: 10px; align-items: center; padding: 8px 0; border-top: 1px solid var(--grid); }
.lp-left > div { flex: 1; min-width: 0; } .lp-left strong, .lp-left small { display: block; } .lp-left small { color: var(--muted); } .lp-left .br-cell { width: 62px; flex: none; } .lp-left .rg-acts { margin: 5px 0 0; }
.lp-mark { position: relative; display: inline-block; width: 11px; height: 11px; margin-left: 8px; border: 1px solid var(--muted); border-radius: 50%; vertical-align: -2px; }
.lp-mark::before { content: ""; position: absolute; left: 4px; top: 2.5px; border: solid transparent; border-width: 3px 0 3px 4.5px; border-left-color: var(--muted); } .lp-mark span { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
@container (max-width: 600px) { .lp-stage { grid-template-columns: 1fr; } .lp-pic { width: min(100%, 44vh); margin: 0 auto; } }
@media (max-width: 760px) { .lp-stage .lp-pic { width: min(100%, 28vh); } .si.lapse .si-main { display: contents; } .si.lapse .si-info { order: 2; } .lp-bar { min-height: 0; order: 1; } }
"""

JS = r"""
// Time-lapses: a site shown changing, one picture a day, each fading into the next. One plays in a region's pane above its other pictures, and one in a site's own view.
const LP = {all: false, how: "normalized", shows: "lapse", speed: 1, picked: {}, open: null, films: {}};
const lpKey = d => d.id + "/" + (d.modality || "");
// One clock drives a time-lapse: a position from 0 to the number of pictures. Each picture rests, then fades into the next. The last rests longer, and the first comes back
// through the background, since a fade from the last to the first would show time running back.
const LP_REST = 900, LP_FADE = 1100, LP_LAST = 2400, LP_DIP = 500, LP_AHEAD = 6, LP_FEW = 8;
const LP_SIDES = [800, 1200];
const LP_WHY = {blurred: "Blurred", part: "Shows only part of the place", turned: "Taken from another direction", hidden: "Something covers the place", dark: "Too dark or burnt out", small: "Taken from too far away", unlike: "Too unlike the other days", unread: "Its pictures could not be read", lost: "The chosen picture could not be used", unaligned: "No picture could be aligned and normalized", near: "A day close to it was looked at instead", new: "Not looked at yet", coming: "Chosen by a person, and shown once it is lined up", said: "Left out by a person"};
const LP_NOTE = {normalized: "A slight bend lines up the pictures. Evening the light can hide broad changes in color or brightness. Check Original before comparing.", original: "The pictures are as they were taken, only cut, turned, and scaled."};
const lpEase = u => u * u * (3 - 2 * u), lpUneased = much => .5 - Math.sin(Math.asin(1 - 2 * much) / 3);
const lpLong = (i, n) => i < n - 1 ? LP_REST + LP_FADE : LP_LAST + 2 * LP_DIP;
// What stands on the stage at a position: the picture under, the one fading in over it and how far it is, and how much of the picture there is over the background.
function lpAt(p, n, pictures) {
  const i = Math.min(n - 1, Math.floor(p)), t = (p - i) * lpLong(i, n);
  if (i < n - 1) {
    const u = Math.min(1, Math.max(0, t - LP_REST) / LP_FADE), much = lpEase(u);
    if (pictures && pictures[i + 1].change) return {under: u < .5 ? i : i + 1, over: null, much: 0, light: lpEase(Math.abs(2 * u - 1)), along: i + much};
    return {under: i, over: i + 1, much, light: 1};
  }
  const dip = n > 1 ? Math.max(0, t - LP_LAST) / LP_DIP : 0; return {under: dip < 1 ? i : 0, over: null, much: 0, light: lpEase(Math.min(1, Math.abs(1 - dip)))};
}
// The position `ms` later. It waits at the end of a rest until the picture that follows is there.
function lpMove(p, ms, n, there) {
  const i = Math.min(n - 1, Math.floor(p)), long = lpLong(i, n), rest = i < n - 1 ? LP_REST : LP_LAST, next = (i + 1) % n; let t = (p - i) * long + ms;
  if (t > rest && t - ms <= rest + 1 && !there(next)) t = rest;
  return t < long ? i + t / long : next + Math.min(LP_REST, t - long) / lpLong(next, n);
}
const lpDate = day => new Date(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10)).toLocaleDateString(undefined, {day: "numeric", month: "long", year: "numeric"});
const lpMonth = day => +day.slice(0, 4) * 12 + +day.slice(5, 7);
const lpMonthName = day => new Date(+day.slice(0, 4), +day.slice(5, 7) - 1, 1).toLocaleDateString(undefined, {month: "short", year: "numeric"});
const lpDay = (d, day) => lpMonth(d.first) === lpMonth(d.last) ? "day " + (lpDays(d.first, day) + 1).toLocaleString() : "month " + (lpMonth(day) - lpMonth(d.first) + 1).toLocaleString();
const lpCoverage = d => d.first && d.last && lpMonth(d.first) !== lpMonth(d.last) ? lpMonthName(d.first) + " – " + lpMonthName(d.last) + " · " + lbMany(LP.all && d.total || d.shown || d.pictures, "picture") : lpShown(d.shown || d.pictures, d.days);
const lpCaption = v => v.from === "lapse" ? LP.how === "normalized" ? "Aligned and normalized" : "Original" : "";
const lpShown = (shown, days) => (shown === days ? "All " : shown + " of ") + lbMany(days, "day") + " shown";
const lpUrl = (d, view, how, side) => {
  const u = scopedUrl("/views/" + (view.site || d.id) + "-" + how + "-" + (view.mark || d.mark) + "-" + siFile(view.view)); u.searchParams.set("t", TOKEN); u.searchParams.set("side", side); if (BR.fenced) u.searchParams.set("fenced", "1"); return u.href; };
const lpRead = site => api("/api/sites/lapse?" + new URLSearchParams({site: site.id, series: 1, modality: (site.lapse || site).modality || "", ...(LP.all ? {all: 1} : {}), ...((typeof site.confirmedOnly === "boolean" ? site.confirmedOnly : RG.checked && !site.library) ? {confirmed: 1} : {}), ...(BR.fenced ? {fenced: 1} : {})}));
// A time-lapse, read again until none is on its way: each one read goes to `take`, while `going` says that it is still wanted. Gives the last. None is begun while pictures are
// being lined up, so the end of that is waited for. A connection that drops is tried again a few times.
async function lpFollow(site, going, take) {
  let text = null, lining = false, lost = 0;
  for (;;) {
    let d = null;
    try { if (lining) { const run = await api("/api/sites/progress"); lining = run.running && run.what !== "lapses"; } else { d = await lpRead(site); lining = d.lining; } lost = 0; }
    catch (e) { if (!(e instanceof TypeError) || ++lost > 4) throw e; }
    if (!going()) return null; if (d) { const now = JSON.stringify(d); if (now !== text) { text = now; take(d); } if (!d.coming && !d.lining) return d; }
    await new Promise(ok => setTimeout(ok, d && d.coming ? 1500 : 3000)); if (!going()) return null;
  }
}
const lpCalm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const lpHas = s => Boolean(s.lapse && s.lapse.ready && s.lapse.pictures > 1), lpDays = (first, last) => Math.round((Date.parse(last) - Date.parse(first)) / 864e5), lpSpan = s => lpDays(s.lapse.first, s.lapse.last);
const lpApart = days => days < 30 ? lbMany(days, "day") : "about " + (days < 730 ? lbMany(Math.round(days * 12 / 365.25), "month") : (days / 365.25).toFixed(1) + " years");
// The sites of the region chosen that have a time-lapse, photos before microscope images: the one with the most pictures first or, for two days `apart`, the one seen over the longest time.
function lpIn(rg, apart) {
  return siIn(rg, RG.at, RG.side).flatMap(s => {
    const series = RG.checked ? s.confirmed : s.series;
    if (!series) return Object.keys(s.modalities || {}).length > 1 ? [] : [s];
    return series.filter(d => d.lead === s.id).map(lapse => ({...s, lapse, number: lapse.separate ? s.number : null, days: lapse.shown, first: lapse.first, last: lapse.last}));
  }).filter(lpHas).sort((a, b) => (a.kind === "close") - (b.kind === "close") || (apart ? lpSpan(b) - lpSpan(a) : 0) || b.lapse.pictures - a.lapse.pictures || lpSpan(b) - lpSpan(a) || (a.number || 0) - (b.number || 0));
}
// Every region that plays one when it is chosen: that of the site, and those it lies in.
function lpAvailable(s) {
  const series = RG.checked && siPlaced(s) ? s.confirmed : s.series;
  return series ? series.some(lapse => lapse.lead === s.id && lpHas({lapse})) : lpHas(s) && Object.keys(s.modalities || {}).length <= 1;
}
const lpRegions = (rg, regions) => { const out = new Set(), up = new Map(regions.map(r => [r.id, r.within])); for (const s of siHere(rg)) if (siPlaced(s) && siSaid(s) && lpAvailable(s)) for (let k = s.place.region; k != null && !out.has(k); k = up.get(k)) out.add(k); return out; };
// The mark of those that have one, put on or taken off in place, so that what stands there is not drawn anew for it.
function lpMarked(places, has) { for (const place of places) { const mark = place.querySelector(":scope > .lp-mark"), on = has(place); if (on && !mark) place.append(lpMark()); else if (!on && mark) mark.remove(); } }
const lpMark = () => { const m = el("i", "lp-mark"); m.title = "Has a time-lapse"; m.append(el("span", "", ", has a time-lapse")); return m; };
// WebKit drops a click where what was pressed is written anew before the button is let go, even with the same words. So what a
// player shows is written only where it changes: lpPut for a control's words and states, lpRedraw for a box that is drawn from `of`.
const lpPut = (node, to) => { for (const [key, value] of Object.entries(to)) if (key.startsWith("aria-")) { if (node.getAttribute(key) !== String(value)) node.setAttribute(key, value); } else if (node[key] !== value) node[key] = value; };
const lpRedraw = (box, of, draw) => { const mark = JSON.stringify(of); if (box.drawnOf !== mark) { box.drawnOf = mark; box.replaceChildren(...draw()); } };
// Puts these children in a box and takes the others out, without touching those that stand already.
const lpLay = (box, want) => { [...box.children].forEach(x => { if (!want.includes(x)) x.remove(); }); want.forEach((x, i) => { if (box.children[i] !== x) box.insertBefore(x, box.children[i] || null); }); };
const lpSeg = (rg, name, choices, now, act) => { const s = el("span", "lb-seg"); s.setAttribute("role", "group"); s.setAttribute("aria-label", name); choices.forEach(([key, text, label]) => s.append(rg.button("", text, label, () => act(key))));
  s.mark = () => [...s.children].forEach((b, i) => lpPut(b, {"aria-pressed": choices[i][0] === now()})); s.mark(); return s; };
const lpWays = (rg, act) => lpSeg(rg, "How the pictures are drawn", [["original", "Original", LP_NOTE.original + " (N)"], ["normalized", "Normalized", LP_NOTE.normalized + " (N)"]], () => LP.how, act), lpOther = () => LP.how === "original" ? "normalized" : "original";
function lpNote(d) {
  if (!d || !d.lead) return LP_NOTE[LP.how];
  const count = d.considered > d.total ? d.total.toLocaleString() + " of " + lbMany(d.considered, "picture") : "All pictures";
  return count + " available after alignment and lighting checks. " + (LP.how === "normalized" ? "Check Original for changes in color or brightness. " : "") + "A fade through dark marks a change of view.";
}
// The size to ask for a picture in, by the room it has.
const lpFits = pic => { const want = pic.clientWidth * devicePixelRatio; return want && (LP_SIDES.find(x => x >= want) || LP_SIDES[LP_SIDES.length - 1]); };
// A refusal during a read may belong to a later change. If the first read still leaves that choice on the stage, one more covers all such refusals.
const lpFull = d => Boolean(d && d.ready && d.pictures.length > 1 && (d.shown == null || d.shown > 1));
function lpAgain(now, take, lost) {
  let asked = null;
  return async () => {
    const was = now(); if (!was) return;
    if (asked && asked.was === was) { asked.more = true; return; }
    const mine = asked = {was};
    try {
      do {
        mine.more = false; let next = null;
        try { next = await lpRead(was); } catch (e) { if (e instanceof TypeError) continue; }
        if (asked !== mine || now() !== was) return;
        if (lost && !lpFull(next)) return lost();
        if (next && next.ready && next.mark !== was.mark) return take(next);
      } while (mine.more && asked === mine && now() === was);
    } finally { if (asked === mine) asked = null; }
  };
}
// A stage and its clock. Whoever makes one places `line`, `acts`, and `note` beside `pic`, and is told when another picture stands on it (`front`), when it starts or stops (`play`),
// when a person moves it (`moved`), when another time-lapse is taken (`taken`), when it is to play and has none (`none`), and when its site has no two pictures left (`lost`).
function lpPlayer(rg, pic, told) {
  const line = el("div"), rail = el("div", "lp-rail"), ends = el("div", "lp-ends"), now = el("i", "lp-now"), tip = el("span", "lp-tip"), acts = el("div", "lp-acts"), note = el("p", "muted lp-note"), date = el("span", "lp-date"), wait = el("span", "lp-wait"), held = new Map();
  let d = null, n = 0, p = 0, at = [], up = [], front = null, whole = false, playing = false, seen = false, frame = 0, then = 0, queue = 0, side = 0, drag = null, late = null, stuck = false, near = null, want = null, lent = null;
  const months = el("div", "lp-months"); months.setAttribute("role", "group"); months.setAttribute("aria-label", "Jump to month");
  pic.classList.add("playing"); pic.append(date, wait); line.append(rail, ends, months); rail.tabIndex = 0; rail.setAttribute("role", "slider"); rail.setAttribute("aria-label", "Date");
  const navBox = el("span", "lp-nav"), firstBtn = rg.button("lp-first", "First", "First frame (Home)", () => jump(0)),
    prev = rg.button("lp-prev", "‹", "Previous frame (←)", () => step(-1)),
    run = rg.button("lp-go", "Play", "Play or pause (space)", () => play()),
    next = rg.button("lp-next", "›", "Next frame (→)", () => step(1)),
    lastBtn = rg.button("lp-last", "Last", "Last frame (End)", () => jump(n - 1)), ways = lpWays(rg, x => way(x)),
    speeds = lpSeg(rg, "Speed", [[.5, "½×", "Half speed"], [1, "1×", "Normal speed"], [2, "2×", "Double speed"]], () => LP.speed, x => { LP.speed = x; speeds.mark(); });
  navBox.setAttribute("role", "group"); navBox.setAttribute("aria-label", "Playback");
  lpPut(firstBtn, {"aria-label": "First frame"}); lpPut(prev, {"aria-label": "Previous frame"});
  lpPut(next, {"aria-label": "Next frame"}); lpPut(lastBtn, {"aria-label": "Last frame"});
  navBox.append(firstBtn, prev, run, next, lastBtn);
  const amount = lpSeg(rg, "Pictures to play", [[false, "One per date", "Show a representative picture for each date"], [true, "All photos", "Show every aligned and normalized picture in order"]], () => LP.all, all => {
    if (LP.all === all) return; LP.all = all; amount.mark(); told.amount();
  });
  amount.hidden = true; acts.append(navBox, speeds, ways, amount);
  const address = (k, how) => lpUrl(d, d.pictures[k], how, side);
  function slot(k, how, soon) {
    const url = address(k, how); let s = held.get(url); if (s) return s;
    const box = el("span", "lp-one"), img = new Image(), view = d.pictures[k].view; s = {box, img, view, how, state: "loading"}; held.set(url, s); img.decoding = "sync"; img.alt = ""; if (soon) img.fetchPriority = "high";
    if (lent && lent.view === view && lent.how === how) { box.append(lent.still); s.state = "ready"; } box.append(img); pic.append(box);
    s.done = new Promise(ok => { img.onload = async () => { try { await img.decode(); } catch (e) { /* shown all the same */ } s.state = "ready"; ok(); };
      img.onerror = () => { s.state = "failed"; box.textContent = "This picture could not be drawn."; ok(); }; }); s.done.then(() => { if (held.get(url) !== s) return; draw(); if (s.state === "failed") again(); });
    img.src = url; return s;
  }
  const drop = (url, s) => { held.delete(url); s.box.remove(); if (s.state === "loading") s.img.src = ""; };
  const again = lpAgain(() => d, next => take(next), told.lost);
  // Nothing is shown before it is decoded: what stands on the stage stays until all of what follows it is there. Nothing is asked for before the stage has a size.
  function draw() {
    if (!n || !side) return;
    const on = lpAt(p, n, d.pictures), need = [on.under, ...(on.much ? [on.over] : [])].map(k => slot(k, LP.how, true));
    const i = Math.floor(p), progress = on.along == null ? on.much : on.along - i;
    now.style.left = (progress ? at[i] + progress * (at[i + 1] - at[i]) : at[on.under]) * 100 + "%";
    if (!playing) nav();
    whole = need.every(s => s.state !== "loading"); if (on.under !== want) { want = on.under; ahead(); }
    if (whole && !stuck) { clearTimeout(late); late = null; lpPut(wait, {textContent: ""}); } else late = late || setTimeout(() => { if (n) lpPut(wait, {textContent: "Drawing the pictures…"}); }, 600);
    if (!whole) return;
    up.forEach(s => { if (!need.includes(s)) s.box.style.opacity = 0; }); need.forEach((s, i) => { s.box.style.zIndex = i; s.box.style.opacity = i ? on.much : on.light; }); up = need;
    const k = on.much >= .5 ? on.over : on.under; if (k !== front) { front = k; stands(); }
  }
  function stands() {
    const v = d.pictures[front], day = v.day;
    lpPut(date, {textContent: [lpDate(day), lpDay(d, day), lpCaption(v)].filter(Boolean).join(" · ")});
    for (const b of months.children) lpPut(b, {"aria-pressed": b.dataset.month === day.slice(0, 7)});
    says(); if (told.front) told.front();
  }
  // A slider with the keyboard is read aloud at each change, so it is left as it was while it plays.
  function says() { if (!n || front == null || (playing && document.activeElement === rail)) return; const day = d.pictures[front].day; lpPut(rail, {"aria-valuenow": front + 1, "aria-valuetext": lpDate(day) + ", " + lpDay(d, day) + ", picture " + (front + 1) + " of " + n}); }
  // The pictures that follow are asked for before they are needed, and those left behind are let go.
  async function ahead() {
    if (!n || !side) return; const mine = ++queue, k = want || 0, other = lpOther(), list = [...Array(Math.min(n, LP_AHEAD + 1)).keys()].map(i => [(k + i) % n, LP.how]); list.push([(k + n - 1) % n, LP.how], [0, LP.how], [n - 1, LP.how], [k, other], [(k + 1) % n, other]);
    const keep = new Set(list.map(x => address(...x))); for (const [url, s] of held) if ((!keep.has(url) || s.state === "failed") && !up.includes(s)) drop(url, s); // one that failed is tried again
    let next = 0; const work = async () => { while (next < list.length && mine === queue && pic.isConnected) { const i = next++; await slot(...list[i], i <= LP_AHEAD).done; } }; work(); work(); work();
  }
  // A hidden page draws no frames, so its clock stands still. So does that of a stage out of sight, or under an open picture.
  const going = () => playing && seen && pic.isConnected;
  function wake() { if (!frame && going()) { then = 0; frame = requestAnimationFrame(tick); } }
  function tick(t) {
    frame = 0; if (!going()) return; const ms = then ? Math.min(100, t - then) * LP.speed : 0; then = t;
    if (whole && drag === null && !document.querySelector("body > [role=dialog]")) { const was = p; p = lpMove(p, ms, n, k => slot(k, LP.how).state !== "loading"); stuck = ms > 0 && p === was; }
    draw(); frame = requestAnimationFrame(tick);
  }
  const settle = () => { const on = lpAt(p, n, d && d.pictures); return on.much >= .5 ? on.over : on.under; };
  function nav() {
    const k = n ? settle() : 0, few = n < 2, controls = [firstBtn, prev, next, lastBtn], active = typeof document !== "undefined" && document.activeElement, had = controls.includes(active);
    lpPut(firstBtn, {disabled: few || (!playing && k <= 0)});
    lpPut(prev, {disabled: few || (!playing && k <= 0)});
    lpPut(run, {disabled: few});
    lpPut(next, {disabled: few || (!playing && k >= n - 1)});
    lpPut(lastBtn, {disabled: few || (!playing && k >= n - 1)});
    if (had && active.disabled && rail.isConnected) rail.focus({preventScroll: true});
  }
  // Played from the last picture it begins again, except where it goes on from another stage.
  function play(on = !playing, goes) { if (on && !n && told.none) told.none(); if (on && n < 2) return; if (on) moved(); if (on && !goes && settle() === n - 1) { p = 0; draw(); } playing = on; stuck = false; lpPut(run, {textContent: on ? "Pause" : "Play"}); nav(); if (on) wake(); else if (n) { p = settle(); draw(); says(); } if (told.play) told.play(on); }
  // The picture on the stage, to stand on another until that has drawn its own.
  function lend() {
    const s = front == null ? null : up.find(x => x.view === d.pictures[front].view && x.img.naturalWidth); if (!s) return null;
    const still = el("canvas"); still.width = s.img.naturalWidth; still.height = s.img.naturalHeight; still.getContext("2d").drawImage(s.img, 0, 0); return {data: d, view: s.view, how: s.how, still};
  }
  const moved = () => { if (told.moved) told.moved(); };
  function jump(to) { if (!n) return; moved(); if (playing) play(false); stuck = false; p = Math.max(0, Math.min(n - 1, to)); nav(); draw(); }
  function step(by) { if (!n) return; jump(settle() + by); }
  function way(how) { LP.how = how; mark(); draw(); ahead(); }
  function mark() {
    ways.mark(); speeds.mark(); amount.mark(); lpPut(amount, {hidden: !d || !(d.total > d.shown)});
    lpPut(note, {textContent: lpNote(d)}); nav();
  }
  // The line is true to the calendar: a dot for each picture shown, and a tick for each day left out.
  function rule(shown, left, first, last) {
    const days = [first, last, ...shown.map(x => x.day), ...left.map(x => x.day)].filter(Boolean).sort(), from = Date.parse(days[0]), long = Date.parse(days[days.length - 1]) - from, x = day => long ? (Date.parse(day) - from) / long : .5;
    const put = (cls, pos) => { const i = el("i", cls); i.style.left = pos * 100 + "%"; return i; };
    at = shown.map(v => x(v.day));
    for (let i = 0; i < shown.length;) {
      let j = i + 1; while (j < shown.length && shown[j].day === shown[i].day) j++;
      if (j > i + 1) {
        const a = Math.max(0, at[i] - Math.min(.02, (at[i] - (at[i-1] || 0)) / 3)), b = Math.min(1, at[i] + Math.min(.02, ((at[j] || 1) - at[i]) / 3));
        for (let k = i; k < j; k++) at[k] = a + (b - a) * (k - i) / (j - i - 1);
      }
      i = j;
    }
    const starts = shown.map((v, k) => k).filter(k => !k || lpMonth(shown[k].day) !== lpMonth(shown[k - 1].day));
    lpRedraw(months, starts.map(k => [k, shown[k].day]), () => starts.length < 2 ? [] : starts.map(k => {
      const day = shown[k].day, b = rg.button("", lpMonthName(day), "Show " + lpDate(day), () => { moved(); if (playing) play(false); p = k; draw(); });
      b.dataset.month = day.slice(0, 7); return b;
    }));
    rail.replaceChildren(...left.map(v => put("lp-tick", x(v.day))), ...at.map(pos => put("lp-dot", pos)), ...(shown.length ? [now] : [])); rail.setAttribute("aria-valuemin", 1); rail.setAttribute("aria-valuemax", Math.max(1, shown.length));
    ends.replaceChildren(...(days.length ? [days[0], days[days.length - 1]] : []).map(day => el("span", "", siShort(day) + " " + day.slice(0, 4)))); dots();
    near = place => { const list = [...shown.map((v, k) => [Math.abs(at[k] - place), v, "", at[k]]), ...left.map(v => [Math.abs(x(v.day) - place), v, ": not shown. " + lpWhy(v)])].sort((a, b) => a[0] - b[0])[0]; return list && [list[3] ?? x(list[1].day), lpDate(list[1].day) + list[2]]; };
  }
  const dots = () => { const gaps = at.slice(1).map((x, i) => (x - at[i]) * rail.clientWidth).sort((a, b) => a - b), mid = gaps[gaps.length >> 1]; rail.style.setProperty("--dot", (mid == null || mid >= 10 ? 8 : mid >= 6 ? 6 : 4) + "px"); };
  const over = e => { const r = rail.getBoundingClientRect(); return Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)); }, nearest = x => at.reduce((best, a, k) => Math.abs(a - x) < Math.abs(at[best] - x) ? k : best, 0);
  // Dragged between two pictures, the marker stays under the pointer and the one fades into the other. Let go, it stays at the nearer.
  function drawn(x) { const k = at.findIndex((a, i) => x >= a && x < at[i + 1]); p = k < 0 ? (x <= at[0] ? 0 : n - 1) : k + (LP_REST + LP_FADE * lpUneased((x - at[k]) / (at[k + 1] - at[k]))) / (LP_REST + LP_FADE); draw(); }
  // The line may be taken out of the page and put back while it is dragged, and then hears nothing of the button let go, so the window is listened to.
  const letGo = () => { if (!drag) return; drag.until.abort(); drag = null; p = settle(); then = 0; draw(); };
  rail.onpointerdown = e => { if (e.button || !n) return; rail.setPointerCapture(e.pointerId); if (drag) drag.until.abort(); drag = {x: e.clientX, moved: false, until: new AbortController()}; const till = {signal: drag.until.signal};
    addEventListener("pointerup", letGo, till); addEventListener("pointercancel", letGo, till); addEventListener("pointermove", x => { if (!x.buttons) letGo(); }, till); stuck = false; tip.remove(); moved(); p = nearest(over(e)); draw(); };
  rail.onpointermove = e => { if (drag) { if (!e.buttons) return; drag.moved = drag.moved || Math.abs(e.clientX - drag.x) > 3; if (drag.moved) drawn(over(e)); return; }
    const spot = e.pointerType === "mouse" && near && near(over(e)); if (!spot) return; tip.textContent = spot[1]; tip.style.left = spot[0] * 100 + "%"; tip.style.transform = "translateX(-" + spot[0] * 100 + "%)"; rail.append(tip); };
  rail.onpointerleave = () => tip.remove();
  new IntersectionObserver(rows => { seen = rows[rows.length - 1].intersectionRatio > .15; wake(); }, {threshold: [0, .15, .2]}).observe(pic);
  const sizes = new ResizeObserver(() => { dots(); const fits = lpFits(pic); if (fits > side) { side = fits; draw(); ahead(); } }); sizes.observe(pic); sizes.observe(rail);
  // Another choice of pictures keeps the moment: the picture on the stage or, where that is gone, the day nearest to it. The same choice may still come with other words on its days,
  // or only now with the day to stand on, since `again` may have read it first.
  function take(next, view, loan) {
    if (n && d && next.id === d.id && next.mark === d.mark) {
      d = next; rule(d.pictures, d.left_out, d.first, d.last); if (front != null && told.front) told.front();
      const k = view && !d.behind ? d.pictures.findIndex(x => x.view === view.view || (!d.all_photos && x.day === view.day)) : -1; if (k >= 0 && k !== settle()) { stuck = false; p = k; draw(); } if (told.taken) told.taken(); return;
    }
    const was = view || (d && front != null ? d.pictures[front] : null); d = next; lent = loan || null; n = d.pictures.length; front = want = null; whole = stuck = false;
    const same = was ? d.pictures.findIndex(x => x.view === was.view) : 0, far = x => Math.abs(Date.parse(x.day) - Date.parse(was.day)); p = same >= 0 ? same : d.pictures.reduce((best, x, k) => far(x) < far(d.pictures[best]) ? k : best, 0);
    rule(d.pictures, d.left_out, d.first, d.last); if (n < 2 && playing) play(false); mark();
    if (n) draw(); else { clear(); wait.textContent = "No day is shown."; if (told.front) told.front(); } if (told.taken) told.taken();
  }
  function clear(brief) { queue++; for (const [url, s] of held) drop(url, s); up = []; front = want = null; n = 0; p = 0; date.textContent = wait.textContent = ""; nav(); if (brief) { d = null; rule([], [], brief.first, brief.last); play(false); mark(); } }
  const keys = {ArrowLeft: () => step(-1), ArrowRight: () => step(1), Home: () => jump(0), End: () => jump(n - 1), n: () => way(lpOther()), " ": () => play()};
  mark();
  return {line, rail, acts, note, take, lend, clear, play, first: () => jump(0), last: () => jump(n - 1), step, mark: () => way(LP.how), playing: () => playing, data: () => d, front: () => d && front != null ? d.pictures[front] : null, count: () => [front, n],
    key: e => { const act = !(e.metaKey || e.ctrlKey || e.altKey) && !(e.key === " " && e.target.closest("button, a")) && keys[e.key.length === 1 ? e.key.toLowerCase() : e.key]; if (act) { e.preventDefault(); act(); } return Boolean(act); }};
}
const lpWhy = x => LP_WHY[x.why] || (x.why === "close" && x.views && "Only " + brWords(x.views) + " images") || DY_WHY[x.why] || "Not as clear as the other days";
// The first and the latest picture side by side: of a site, as its time-lapse draws them, or of a region, as they were taken (`whole`). Both change at once, when both are decoded.
const lpEnds = d => ({id: d.id, mark: d.mark, lead: d.lead, modality: d.modality, considered: d.considered, total: d.total, pair: [d.pictures[0], d.pictures[d.pictures.length - 1]]});
function lpTwo(rg, press, lost) {
  const box = el("div", "lp-two"), acts = el("div", "lp-acts"), note = el("p", "muted lp-note"), ways = lpWays(rg, x => way(x)), held = new Map(); let d = null, stands = null, side = 0, turn = 0;
  // What is pressed is the picture that stands there, also while the one that takes its place is on its way.
  const halves = ["First", "Latest"].map((name, i) => { const half = el("figure"), says = el("figcaption"), when = el("span"), pic = el("button", "lp-pic"); pic.type = "button"; pic.onclick = () => { const of = stands || d; press(of && of.pair[i], of); }; says.append(el("strong", "", name), when); half.append(says, pic); box.append(half); return {when, pic}; });
  acts.append(ways); box.tabIndex = -1;
  function slot(v, how) {
    const url = d.whole ? dyWhole(v.view, side) : lpUrl(d, v, how, side); let s = held.get(url); if (s) return s;
    const img = new Image(); s = {img, lost: false}; held.set(url, s); img.decoding = "sync"; img.alt = ""; if (d.whole) img.className = "whole";
    s.done = new Promise(ok => { img.onload = async () => { try { await img.decode(); } catch (e) { /* shown all the same */ } ok(); }; img.onerror = () => { s.lost = true; held.delete(url); ok(); }; }); img.src = url; return s;
  }
  const put = (pic, node) => { if (pic.firstChild !== node) pic.replaceChildren(node); };
  const says = pair => pair.forEach((v, i) => { const day = v.day && lpDate(v.day), opens = day ? (d && d.whole ? "Open the whole picture of " : "Open the site at ") + day : ""; lpPut(halves[i].when, {textContent: day ? day + (v.says ? " · " + v.says : "") + (i ? " · " + lpApart(lpDays(pair[0].day, v.day)) + " later" : "") : ""}); lpPut(halves[i].pic, {title: opens, "aria-label": opens}); });
  async function draw() {
    if (!d || !side) return; const mine = ++turn, now = d, both = d.pair.map(v => slot(v, LP.how)), late = setTimeout(() => { if (mine === turn) for (const {pic} of halves) if (!pic.firstChild) put(pic, el("span", "", "Drawing the picture…")); }, 600);
    await Promise.all(both.map(s => s.done)); clearTimeout(late); if (mine !== turn) return;
    stands = now; says(now.pair); both.forEach((s, i) => put(halves[i].pic, s.lost ? el("span", "", "This picture could not be drawn.") : s.img));
    if (now.whole) return; if (both.some(s => s.lost)) again(); else now.pair.forEach(v => slot(v, lpOther()));
  }
  const again = lpAgain(() => d, next => take(lpEnds(next)), lost);
  function way(how) { LP.how = how; ways.mark(); lpPut(note, {textContent: lpNote(d)}); draw(); }
  function take(next) { if (d && d.mark !== next.mark) held.clear(); d = next; way(LP.how); }
  function clear(brief) { turn++; d = stands = null; held.clear(); for (const {pic} of halves) pic.replaceChildren(); says([{day: (brief || {}).first}, {day: (brief || {}).last}]); }
  new ResizeObserver(() => { const fits = lpFits(halves[0].pic); if (fits > side) { side = fits; draw(); } }).observe(halves[0].pic);
  return {box, acts, note, take, clear, mark: () => way(LP.how), key: e => { if (e.key.toLowerCase() === "n" && !(e.metaKey || e.ctrlKey || e.altKey)) { e.preventDefault(); way(lpOther()); } }};
}
// Keep the stage while the pane around it is drawn again.
const LP_SHOWS = [["lapse", "Time-lapse", "One place through time"], ["two", "First and latest", "The first and the latest picture of one place, side by side"]];
function lpStage(rg) {
  const box = el("section", "lp"), top = el("div", "lp-top"), body = el("div", "lp-stage"), pic = el("button", "lp-pic"), side = el("div", "lp-side"), title = el("h3"), sites = el("div", "lp-sites"), wait = el("p", "muted lp-note"), foot = dyFoot(rg), on = {}, stale = new Set(); let at = null, all = null, asked = null, drawn = null;
  const player = lpPlayer(rg, pic, {amount: () => draw(), none: () => again(), lost: () => lost("lapse")}), pair = lpTwo(rg, (v, d) => { if (again() || !v) return; if (d.whole) siOpen(rg, d.pair, v); else open(false, v); }, () => lost("two"));
  // What could not be read is read again when the stage or one of its buttons is pressed, and a site that changed under its pictures at once, or when it is shown again.
  const again = () => { const reads = Boolean(at && at.lost); if (reads) { say(""); draw(); } return reads; }, lost = key => { const was = on[key]; was.lost = true; if (at === was && box.isConnected) draw(); };
  const open = (days, view) => { const goes = at.shows === "lapse"; LP.open = {id: at.id, modality: at.modality, view: view || player.front(), play: goes && player.playing(), goes: true, days, lent: goes ? player.lend() : null}; go("regions/" + at.id); },
    count = rg.button("lp-count", null, "See the days that are not shown, and why", () => open(true)),
    edit = rg.button("lp-edit", "Edit frames", "View each frame and remove frames from this series", () => {
      if (again() || !at || !at.id) return;
      player.play(false);
      const d = player.data();
      tlOpenFrames({id: (d && d.lead) || at.id, modality: at.modality || "", confirmedOnly: RG.checked},
        {route: "regions" + (RG.at ? "/" + RG.at + (RG.side ? ":" + RG.side : "") : ""), label: "‹ Back to " + rg.title()});
    }),
    metaActs = el("div", "lp-acts");
  metaActs.append(count, edit);
  const shows = lpSeg(rg, "How this place is shown", LP_SHOWS, () => LP.shows, key => { if (LP.shows !== key) { LP.shows = key; if (!again()) draw(); } });
  pic.type = "button"; pic.onclick = () => { if (!again()) open(false); }; box.setAttribute("aria-label", "Over time"); top.append(shows); sites.setAttribute("role", "group"); sites.setAttribute("aria-label", "Places here");
  box.onkeydown = e => { if (at && !foot.box.contains(e.target)) { if (at.shows === "lapse") player.key(e); else if (at.shows === "two") pair.key(e); } };
  // A button used with the pointer leaves the keyboard to the line, so that the space bar plays and pauses, or to the two pictures.
  box.addEventListener("click", e => { if (e.detail && at && at.shows !== "whole" && e.target.closest(".lp-top button, .lp-side button")) (at.shows === "lapse" ? player.rail : pair.box).focus({preventScroll: true}); });
  const lay = to => { body.classList.toggle("two", to !== "lapse"); lpLay(side, to === "lapse" ? [title, player.line, player.acts, player.note, metaActs, sites] : to === "two" ? [title, pair.acts, pair.note, sites] : [title, wait]); lpLay(body, [to === "lapse" ? pic : pair.box, side]); lpLay(box, [...(to === "whole" ? [] : [top]), body, foot.box]); };
  // Where none is there yet, the one with the most days is asked for before the others that wait.
  async function first(s) {
    if (asked === s.id) return; asked = s.id;
    try { const d = await lpFollow(s, () => asked === s.id && box.isConnected, () => {}); if (d && d.ready) await rg.sites(true); } catch (e) { /* the list says it when it is read again */ } finally { if (asked === s.id) asked = null; }
  }
  const here = () => [RG.map, RG.subject, RG.at, RG.side, RG.checked].join("|"), key = x => lpKey({id: x.id, modality: x.lapse.modality}), name = x => siName(rg, x) + (x.kind === "close" ? " · " + (x.lapse.modality || siWords(x)) : "");
  // One button for each, or the first few with the one that is shown. They stand below the controls, which more of them do not move, and are kept as long as they say the same.
  function choices(list, s, tells) {
    const place = here(), few = all === place || list.length <= LP_FEW ? list : list.slice(0, LP_FEW).includes(s) ? list.slice(0, LP_FEW) : [...list.slice(0, LP_FEW - 1), s], says = JSON.stringify([few.map(x => [x.id, name(x), tells(x)]), list.length]); lpPut(sites, {hidden: list.length < 2});
    if (drawn !== says) {
      const was = sites.contains(document.activeElement) ? document.activeElement.dataset.id || "" : null; drawn = says;
      sites.replaceChildren(...few.map(x => { const b = rg.button("", name(x), tells(x), () => { LP.picked[here()] = key(x); if (!again()) draw(); }); b.dataset.id = key(x); return b; }), ...(few.length < list.length ? [rg.button("", "+" + (list.length - few.length), "See all " + list.length, () => { all = here(); draw(); })] : []));
      if (was !== null) ([...sites.children].find(b => b.dataset.id === was) || sites.children[Math.min(LP_FEW, few.length - 1)]).focus({preventScroll: true});
    }
    for (const b of sites.children) if (b.dataset.id) lpPut(b, {"aria-pressed": b.dataset.id === key(s)});
  }
  // The region's own first and latest picture, or the words alone where it has none to show and a time-lapse is on its way.
  function whole(place, says) {
    const ends = dyEnds(rg), mark = JSON.stringify([ends, BR.fenced]), was = at && at.shows === "whole" && at.place === place ? at : null; lpPut(wait, {textContent: says || LP_NONE}); on.two = null;
    if (!ends) { at = null; pair.clear(); return lpLay(box, [...(says ? [wait] : []), foot.box]); }
    lay("whole"); lpPut(title, {textContent: "First and latest" + (ends.side && !RG.side ? ": " + rg.nameOf(RG.at, ends.side) : "")}); if (was && was.mark === mark) return pair.mark();
    if (!was) pair.clear(); at = {shows: "whole", mark, place}; pair.take({mark, pair: ends.pair, whole: true});
  }
  async function draw() {
    const place = here(), to = LP.shows, apart = to === "two", list = lpIn(rg, apart), run = (SI.d || {}).run || {}; foot.draw(place);
    if (!list.length) {
      const some = siIn(rg, RG.at, RG.side).filter(s => s.lapse && !s.lapse.ready && !s.lapse.failed).sort((a, b) => b.lapse.days - a.lapse.days), coming = some.length > 0 && run.running, making = coming && run.what === "lapses";
      if (making) first(some[0]); else asked = null; return whole(place, making ? LP_COMING : coming ? LP_LINING : "");
    }
    asked = null;
    const was = on[to] && on[to].place === place ? on[to] : null, s = list.find(x => key(x) === LP.picked[place]) || (was && list.find(x => key(x) === was.key)) || list[0], mark = JSON.stringify([key(s), s.lapse.mark, BR.fenced, LP.all]), same = was && was.key === key(s) && !was.lost, stage = apart ? pair : player;
    lay(to); shows.mark(); lpPut(title, {textContent: (apart ? "First and latest" : "Time-lapse") + (name(s) === rg.title() ? "" : ": " + name(s))}); choices(list, s, apart ? x => lpApart(lpSpan(x)) + " apart · " + siSpan(x.lapse) : siWhen);
    if (!apart) { const opens = "Open " + name(s) + " with its time-lapse"; lpPut(count, {textContent: lpCoverage(s.lapse), disabled: s.lapse.pictures === s.lapse.days}); lpPut(edit, {disabled: !s.lapse.ready}); lpPut(pic, {title: opens, "aria-label": opens}); }
    if (same && was.mark === mark) { at = was; return stage.mark(); }
    const mine = at = on[to] = {shows: to, id: s.id, modality: s.lapse.modality, key: key(s), mark, place}, follows = stale.has(mark); if (!same) stage.clear(s.lapse); stage.mark();
    let d = null, error = null; try { d = await lpRead(s); } catch (e) { error = e; } if (on[to] !== mine) return;
    if (lpFull(d)) { if (apart) pair.take(lpEnds(d)); else { player.take(d); if (!same && !lpCalm()) player.play(true); } return; }
    // Where the connection dropped, what stands there stays. Else the site has changed since the list was read, so that is read again, but not once more by the drawing that follows.
    const dropped = error instanceof TypeError; mine.mark = null; mine.lost = !same || !dropped;
    if (dropped || follows) { if (error && at === mine) say(error.message); return; }
    stale.add(mark); try { await rg.sites(true); } catch (e) { say(e.message); } finally { stale.delete(mark); }
  }
  // Before the sites are read its place is kept, where there are days enough for it, so that what stands under it does not move.
  const hold = days => { if (!SI.d && STATE.workspace.sites) { const still = el("div", "lp-stage"); still.append(el("span", "lp-pic")); box.replaceChildren(...(days > 1 ? [el("div", "lp-top"), still] : [])); } return box; };
  return {box, hold, draw};
}
const LP_COMING = "The pictures for a time-lapse of this place are being chosen…", LP_LINING = "Collator is lining up pictures of this place.", LP_NONE = "These are shown as taken. A time-lapse needs pictures of a site on at least two dates.";
function lpFilm(rg, player, confirmed, label) {
  const film = el("span", "lp-film"), save = rg.button("lp-save", "Save as video", "Make a video of this time-lapse, drawn as it is now", record);
  film.setAttribute("role", "status"); lpPut(save, {disabled: true});
  function films() {
    const d = player.data(), made = d && LP.films[lpKey(d)], busy = Boolean(made && made.making); lpPut(save, {textContent: busy ? "Making the video…" : "Save as video", disabled: !lpFull(d) || Boolean(d.behind) || busy});
    lpRedraw(film, made && !busy ? [made, made.mark === d.mark] : null, () => { if (!made || busy) return []; const a = el("a", "", "Open the video"), u = scopedUrl(made.open); u.searchParams.set("t", TOKEN); a.href = u.href; a.target = "_blank"; a.rel = "noopener"; return [a, el("small", "", (made.how === "original" ? "Original, " : "Normalized, ") + Math.round(made.seconds) + " s" + (made.mark === d.mark ? "" : ", from before the last change") + ". It is in " + made.path.slice(0, made.path.lastIndexOf("/")))]; });
  }
  // The site may be left while its video is made, and opened again: the view that is open then says that it is done. One that fails leaves the link to the one before.
  async function record() {
    const d = player.data(), how = LP.how, title = label(), before = LP.films[lpKey(d)]; LP.films[lpKey(d)] = {how, making: true}; films(); say("");
    try { LP.films[lpKey(d)] = {how, mark: d.mark, ...await post("/api/sites/film", {site: d.id, mark: d.mark, how, series: !!d.lead, modality: d.modality, all: !!d.all_photos, confirmed: confirmed(), fenced: BR.fenced})}; }
    catch (e) { if (before) LP.films[lpKey(d)] = before; else delete LP.films[lpKey(d)]; say((save.isConnected ? "" : "The video of " + title + ": ") + e.message); }
    if (LP.filmed) LP.filmed();
  }
  return {film, save, films};
}
// The player in a site's own view, in place of the picture stepped through and its strip. `v` is that view: its parts, its site, and what it can do.
function lpSite(rg, v) {
  const pic = el("figure", "lp-pic"), bar = el("div", "lp-bar"), row = el("div", "lp-row"), foot = el("div", "lp-row"), when = el("h3"), which = el("p", "muted"), whose = el("p", "muted"), acts = el("div", "rg-acts"), others = el("div"), days = el("div"); let on = false, reads = 0, start = null, wanted = null, listed = false, reveal = false, state = "";
  const player = lpPlayer(rg, pic, {amount: () => load(), front: () => { if (on && pic.classList.contains("over")) { v.stage.replaceChildren(pic); v.stage.classList.remove("two"); pic.classList.remove("over"); } about(); if (reveal) list(); }, play: () => about(), moved: () => { wanted = null; }, taken: () => { list(); films(); }});
  const there = () => { const s = v.site(); return Boolean(s && s.lapse && s.lapse.ready); }, can = () => there() && v.site().lapse.pictures > 1;
  const said = (x, view, back, text) => { wanted = view && {view, day: x.day}; v.fix(text, "lapse", {day: x.day, view, owner: x.site, modality: player.data().modality, take_back: back}); }, give = x => said(x, null, true, "Collator chooses for " + lpDate(x.day) + " again.");
  const leaveOut = rg.button("", "Leave this day out", "Show no picture of this day", () => { const x = player.front(); if (x) said(x, null, false, lpDate(x.day) + " is left out now."); });
  const opens = rg.button("", "Open the photo", "Open the whole original", () => { const x = player.front(); if (x) { player.play(false); v.open(x); } }), gives = rg.button("", "Let Collator choose", "Take back the choice of a person", () => { const x = player.front(); if (x) give(x); });
  const count = rg.button("", null, "The days that are not shown, and why", () => { listed = reveal = !listed; list(); });
  const edit = rg.button("lp-edit", "Edit frames", "View each frame and remove frames from this series", () => {
    const d = player.data(), s = v.site(); if (!s) return;
    player.play(false);
    const mod = (d && d.modality) || (s.lapse && s.lapse.modality) || "";
    tlOpenFrames({id: (d && d.lead) || s.id, modality: mod, confirmedOnly: RG.checked},
      {route: "regions/" + s.id, label: "‹ Back to time-lapse", reopen: {id: s.id, modality: mod}});
  });
  const {film, save, films} = lpFilm(rg, player, () => RG.checked, () => siName(rg, v.site())), editBox = el("span");
  editBox.append(edit); row.append(player.acts, editBox, count, save); foot.append(player.note, film); bar.append(player.line, row, foot); acts.append(leaveOut, opens, gives); pic.onclick = () => player.play();
  // While it plays, only words change here, so that nothing moves under the pointer.
  function about() {
    const x = player.front(), [k, n] = player.count(), s = v.site(); if (!on) return;
    lpPut(when, {textContent: x ? rgDay(x.when || x.day) : player.data() && !n ? "No day is shown" : "\u00a0"}); lpPut(which, {textContent: x ? lpDay(player.data(), x.day) + " · picture " + (k + 1) + " of " + n : "\u00a0"}); lpPut(whose, {textContent: x ? lbMany(x.of, "picture") + " this day" + (x.said ? " · chosen by a person" : "") + (x.frame ? " · a frame from its clip" : "") : "\u00a0"});
    lpPut(leaveOut, {disabled: !x}); lpPut(opens, {disabled: !x, textContent: x && x.at_ms != null ? "Open the clip" : "Open the photo"}); lpPut(gives, {hidden: !x || !x.said || player.playing()});
    if (player.playing()) return lpRedraw(others, "playing", () => [el("p", "muted", "Pause to choose another picture of a day.")]);
    const more = x && (!x.from || x.site === s.id) ? s.views.filter(y => (!player.data().modality || player.data().modality === y.modality) && y.day === x.day && y.view !== x.view && !y.repeats && siLined(s, y)) : [];
    const cells = more.map(y => [y.view, siUrl(s, y, "close", SI_CELL), y.at_ms == null ? "" : "▶ " + brTime(y.at_ms), "Show this one for the day", siEdge(s, y, "close")]);
    lpRedraw(others, [x && x.day, cells], () => more.length ? [el("h3", "", "Other pictures of this day"), v.few(cells, null, view => said(x, view, false, "Checking another picture for " + lpDate(x.day) + "."))] : []);
  }
  function list() {
    const d = player.data(), s = v.site(); if (!d) return; const open = listed && d.left_out.length > 0; lpPut(count, {textContent: d.coming ? "Choosing again…" : lpCoverage({...d, pictures: d.pictures.length}), disabled: !d.left_out.length, "aria-expanded": open});
    const rows = !open ? [] : d.left_out.map(x => { const view = (!x.site || x.site === s.id) && s.views.find(y => y.view === x.view), lined = view && siLined(s, view); return [x, view, lined ? siUrl(s, view, "close", SI_CELL) : brUrl("thumb", siFile(x.view)), view ? siEdge(s, view, "close") : ""]; });
    lpRedraw(days, rows, () => rows.length ? [el("h3", "", "Days not shown"), ...rows.map(([x, view, src, edge]) => { const box = el("div", "lp-left"), says = el("div"), cell = rg.button("br-cell", "", "Open the whole original of " + lpDate(x.day), () => { player.play(false); v.open(view || x); }), img = siSmall(), act = el("div", "rg-acts");
      img.src = src; if (edge) img.style.clipPath = edge; cell.append(img);
      if (x.said) act.append(rg.button("", "Let Collator choose", "Take back the choice of a person", () => give(x)));
      says.append(el("strong", "", lpDate(x.day)), el("small", "", lpWhy(x) + "."), act); box.append(cell, says); return box; })] : []);
    if (open && reveal) days.scrollIntoView({block: "nearest"}); reveal = reveal && open && !player.front(); // once more when the first picture stands, since the words above it come with that
  }
  // What the region's stage has read already is shown at once, and read again all the same: a word on a day may have come since.
  // Until a picture a person chose is lined up, the time-lapse stands as it was, at that day. A day that is to be shown is gone to once it is there.
  async function load() {
    const mine = ++reads, s = v.site(), first = start, lent = first && first.lent && first.lent.data.mark === s.lapse.mark ? first.lent : null; let begun = false;
    const taken = d => { player.take(d, begun ? wanted : first ? first.view : wanted, begun ? null : lent); start = null; if (wanted && !d.behind && d.pictures.some(x => x.day === wanted.day)) wanted = null; if (!begun && first && first.play) player.play(true, first.goes); begun = true; };
    if (lent && !!lent.data.all_photos === LP.all) taken(lent.data);
    try { const d = await lpFollow(s, () => on && mine === reads && v.root.isConnected, d => { if (d.ready) taken(d); }); if (d && !d.ready) leave(); if (d && d.stopped) say(d.stopped); } catch (e) { say(e.message); }
  }
  // One still to be made is waited for, and its button can be pressed once it is there.
  async function watch() {
    const mine = ++reads, s = v.site(), says = to => { if (state !== to) { state = to; v.header(); } }; state = ""; if (!s.lapse || s.lapse.ready) return;
    try { const d = await lpFollow(s, () => !on && mine === reads && v.site() === s && v.root.isConnected, d => says(d.lining ? "Time-lapse: once the pictures are lined up" : d.coming ? "Time-lapse: choosing its pictures…" : ""));
      if (d && d.ready) { s.lapse = {...s.lapse, ready: true, mark: d.mark, pictures: d.pictures.length, first: d.first, last: d.last}; state = null; says(""); } else if (d && d.stopped) say(d.stopped); } catch (e) { say(e.message); }
  }
  // The picture that stood there stays until the first of the time-lapse is drawn over it.
  function enter(from) {
    if (on) return; v.alone(); v.stop(); on = true; start = from; wanted = null; listed = reveal = Boolean(from.days); LP.filmed = films; player.clear(v.site().lapse); v.root.classList.add("lapse"); v.strip.replaceWith(bar); pic.classList.add("over"); v.stage.append(pic); v.info.replaceChildren(when, which, whose, acts, others, days); v.info.scrollTop = 0; lpPut(count, {textContent: lpCoverage(v.site().lapse)}); about(); films(); load();
  }
  function leave() { if (!on) return false; const x = player.front(); on = false; player.play(false); player.clear(); v.root.classList.remove("lapse"); bar.replaceWith(v.strip); v.back(x); return true; }
  const begin = play => { const x = v.picked(); enter({view: x && x.day ? x : null, play}); v.header(); };
  const opener = rg.button("lp-open", "Time-lapse", "Play the pictures of this place in date order", () => { if (!leave()) begin(!lpCalm()); });
  return {on: () => on, at: () => (player.front() || {}).view, can, leave, play: () => begin(true), stop: () => player.play(false), key: e => player.key(e),
    button: () => { lpPut(opener, {disabled: !there(), "aria-pressed": on}); return v.site().lapse ? [opener] : []; }, note: () => (!there() && state) || "",
    take(first, then) { const from = LP.open, to = then && v.site().views.find(y => y.view === then && y.day); LP.open = null; if (on && !there()) leave(); if (on) { if (to) wanted = {view: to.view, day: to.day}; return load(); } if (first && from && from.id === v.site().id && there()) return enter(from); watch(); }};
}
"""
