"""The page's Regions tab: a figure and a list of the regions photos were taken of, and the photos of the one chosen, day
by day. The tab goes by the title of the map, where one installed package gives a map.

What places a photo is worked out by photo_regions.py each time the tab asks. The tab adds a person's answers: yes, these
were taken here; no, they were not; and where a group nobody placed was taken. Photos that look alike are compared in the
background, a few at a time, and the tab says how far that is. What a fence holds back is left out, as in Browse."""
from __future__ import annotations

from . import CollatorError, media, page_browse, photo_auto, photo_reading, photo_regions, photo_sites, records, region_maps
from .locators import SOURCE_ID_RE
from .workspace import open_workspace

WHY = {"apart": "set apart with no region on the map", "restore": "took back setting apart on the map",
       "yes": "placed in this region, looking at it on the page", "no": "said not to show this region, looking at it on the page",
       None: "a word on this region taken back on the page"}


def title(ws) -> str:
    """What the tab is called, known before the tab is opened: the title of the map where one installed package gives a
    map, and the plain name with none or several. The page asks each time it opens, so the packages are read from the
    change log itself and the store is left as it is. A map that cannot be read leaves the plain name. Each listing says
    it again, for a page that was open when a package came or went."""
    try:
        charts = list(region_maps.installed(ws, from_log=True).values())
    except Exception:  # noqa: BLE001 - the page opens whatever a package holds
        return region_maps.TITLE
    return charts[0].title if len(charts) == 1 else region_maps.TITLE


def _index(ws, fenced) -> tuple:
    state = media._state(ws)
    seen = page_browse.listing(ws, fenced, state)
    rows = {row["id"]: row for row in seen["items"]}
    for row in rows.values():
        del row["words"]
    shown, _ = photo_regions.visible(ws, state)
    metas = {sid: meta for sid, meta in shown.items() if sid in rows}
    sites = photo_sites.index(ws, metas, state)["sites"]
    out, placed_by = photo_regions.index(ws, metas, state, sites=sites), {site["id"]: site["place"]["basis"] for site in sites}
    for offer in (offer for card in out["photos"].values() for offer in card.get("offers", ()) if "site" in offer):
        offer["placed_by"] = placed_by[offer["site"]]
    # Even a map with no remaining pictures needs a way back to its hidden ones.
    out["mistakes"] = {}
    if len(metas) < len(rows):
        charts, free = region_maps.installed(ws), photo_regions._Free()
        used = {m["id"] for m in out["maps"]}
        for sid in rows:
            if not state[sid].get("mistake"):
                continue
            name, chart = photo_regions._chart(state[sid], charts, free)
            out["mistakes"][sid] = {"map": name, "subject": state[sid]["capture"]["subject"]}
            if name not in used:
                out["maps"].append({"id": name, **chart.shown(), "counts": {}, "by_subject": {}})
                used.add(name)
        out["maps"].sort(key=lambda m: (m["id"] == photo_regions.FREE, m["id"]))
    return out, rows, seen["withheld"], photo_reading.waiting(ws, metas, state, out)


def _ahead(ws):
    """The run after intake while it has yet to compare the photos, unless this page is comparing them itself."""
    return None if photo_regions.progress(ws)["running"] else photo_auto.ahead(ws, "looks")


def listing(ws, fenced=False) -> dict:
    out, rows, withheld, unread = _index(ws, fenced)
    missing = out["looks"]["of"] - out["looks"]["compared"]
    return {**out, "items": rows, "withheld": withheld, "title": title(ws),
            "unread": [{key: value for key, value in row.items() if key != "ids"} for row in unread], "reading": reading(ws),
            "run": _said(ws, _ahead(ws) or (photo_regions.in_background(ws, missing) if missing else {"running": False}))}


def _said(ws, run) -> dict:
    """The run with what ended the last one after an intake before its time, where nothing else is to be said."""
    early = None if run["running"] or run.get("stopped") else photo_auto.stopped_early(ws)
    return {**run, "stopped": photo_auto.early_line(early) + "."} if early else run


def looks(ws) -> dict:
    return _ahead(ws) or photo_regions.progress(ws)


def read(ws, body) -> dict:
    """Start asking the local model where the photos and clips of one subject that nothing places were taken, and which part
    of their region the others show."""
    row = next((row for row in _index(ws, body.get("fenced") is True)[3] if (row["map"], row["subject"]) == (body.get("map"), body.get("subject"))), None)
    if row is None:
        raise CollatorError("There is nothing left here to read.")
    return photo_reading.in_background(ws, row)


def reading(ws) -> dict:
    """The reading started on this page, or else the one the run after intake is at."""
    own, now = photo_reading.progress(ws), photo_auto.progress(ws)
    if not own["running"] and now.get("step") == "readings" and now["of"]:
        return {"running": True, "what": "views", "done": now["done"], "of": now["of"]}
    return own


def mistakes(ws, body) -> dict:
    """Hide whole captures on the map without withdrawing registrations or changing placements."""
    photo_regions._person()
    ids, hidden = body.get("ids"), body.get("hidden")
    if not isinstance(ids, list) or not ids or not all(isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Choose at least one photo or clip.")
    if not isinstance(hidden, bool):
        raise CollatorError("Choose whether to hide or restore the pictures.")
    why = "marked as a mistake on the map" if hidden else "restored from Mistakes on the map"
    with ws.writing():
        ws = open_workspace(ws.root)
        changed, entries = [], []
        for sid in dict.fromkeys(ids):
            item, meta = page_browse._known(ws, sid, body.get("fenced") is True)
            if meta.get("superseded_by"):
                raise CollatorError("This picture has been replaced.")
            if bool(item.get("mistake")) != hidden:
                changed.append(sid)
                entries.append(media._entry(ws, sid, "mistake", {"hidden": hidden}, why))
        records._append_batch(ws, entries)
    return {"changed": changed}


def place(ws, body) -> dict:
    ids, said = body.get("ids"), body.get("answer", "yes")
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
        raise CollatorError("Choose at least one photo.")
    for key in ("region", "side"):
        if body.get(key) is not None and not isinstance(body[key], str):
            raise CollatorError(f"Give the {key} as text.")
    if said not in tuple(WHY):
        raise CollatorError("Answer yes or no, or take the answer back.")
    for sid in ids:
        page_browse._known(ws, sid, body.get("fenced") is True)
    return photo_regions.answer(ws, ids, body.get("region"), body.get("side") or None, said, WHY[said])


CSS = """
main:has(#view .rg) { max-width: none; }
.body:has(> .rg) { overflow: hidden; padding: 0; }
.rg { display: grid; height: 100%; grid-template-columns: minmax(250px, 340px) 1fr; }
.rg-map, .rg-photos { overflow: auto; min-height: 0; min-width: 0; padding: 12px 16px 18px; }
.rg-map { border-right: 1px solid var(--ring); }
.rg-mistakes { position: sticky; top: -12px; z-index: 2; padding: 8px 0; margin: -8px 0 4px; background: var(--plane); }
.rg-mistakes button { width: 100%; display: flex; gap: 8px; align-items: center; min-height: 40px; padding: 6px 10px; border-style: dashed; }
.rg-mistakes svg { flex: none; }
.rg-mistakes small { margin-left: auto; font-variant-numeric: tabular-nums; }
.rg-mistakes button[aria-pressed=true], .rg-mistakes button.drop { border-style: solid; border-color: var(--brand); }
.rg-mistakes button.drop { background: color-mix(in srgb, var(--brand) 18%, var(--plane)); outline: 2px solid var(--brand); }
.rg-mistakes button.drop small { color: inherit; }
.rg-mistakes button:hover { border-color: var(--brand); }
.rg.mistakes .br-month { display: none; }
@media (max-width: 760px) {
  .rg.mistakes:not(.site) { grid-template-rows: minmax(110px, 24%) 1fr; }
  .rg.mistakes .rg-pick-hint { display: none; }
}
.rg-line { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; min-height: 36px; margin-top: 8px; }
.rg-kinds { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 12px; } .rg-kinds button { flex: 1; display: flex; gap: 8px; justify-content: space-between; white-space: nowrap; }
.rg-kinds button[aria-pressed=true], .rg-row > button[aria-pressed=true] { border-color: var(--brand); }
.rg-fig { display: flex; gap: 6px; justify-content: center; margin: 0 0 12px; }
.rg-fig figure { margin: 0; flex: 1; max-width: 160px; text-align: center; font-size: 12px; } .rg-fig svg { display: block; width: 100%; height: auto; overflow: visible; }
.rg-fig path { fill: var(--track); stroke: var(--edge); stroke-width: 1; stroke-linejoin: round; vector-effect: non-scaling-stroke; cursor: pointer; outline: none; }
.rg-fig path.has { fill: color-mix(in srgb, var(--brand) var(--much, 40%), var(--track)); }
.rg-fig path:is(:hover, :focus-visible) { stroke: var(--brand); stroke-width: 2; }
.rg-fig path.on { stroke: var(--ink); stroke-width: 2.5; }
.rg.placing :is(.rg-fig path, .rg-row button, .rg-apart) { cursor: crosshair; }
.rg-photos :is(.br-cell, button[data-site], img) { -webkit-touch-callout: none; -webkit-user-select: none; user-select: none; }
.rg.dragging, .rg.dragging * { cursor: grabbing !important; -webkit-user-select: none; user-select: none; }
.rg-fig path.drop { fill: color-mix(in srgb, var(--brand) 70%, var(--track)); stroke: var(--brand); stroke-width: 3; }
.rg-row > button.drop, .rg-kinds .rg-apart.drop { border-color: var(--brand); background: color-mix(in srgb, var(--brand) 18%, transparent); }
.rg-ghost { position: fixed; z-index: 30; left: 0; top: 0; display: flex; gap: 6px; align-items: flex-start; pointer-events: none; }
.rg-ghost img { width: 64px; height: 64px; object-fit: cover; border-radius: 6px; outline: 2px solid var(--brand); box-shadow: 0 4px 14px rgba(0,0,0,.4); background: var(--track); }
.rg-ghost small, .rg-ghost b { padding: 1px 7px; font-size: 12px; border-radius: 9px; white-space: nowrap; box-shadow: 0 2px 8px rgba(0,0,0,.3); }
.rg-ghost small { margin-left: -20px; margin-top: -6px; color: #fff; background: var(--brand); font-variant-numeric: tabular-nums; }
.rg-ghost b { align-self: center; color: var(--plane); background: var(--ink); } .rg-ghost b:empty { display: none; }
.rg-row { display: flex; gap: 4px; align-items: baseline; }
.rg-row > button { border-color: transparent; border-radius: 6px; padding: 3px 8px; }
.rg-row > button:first-child { flex: 1; text-align: left; } .rg-row.none > button:first-child { color: var(--muted); }
.rg-row > button + button { font-size: 12px; border-color: var(--edge); padding: 1px 7px; }
.rg-row > small { min-width: 4ch; padding-right: 8px; text-align: right; font-variant-numeric: tabular-nums; }
.head.in-site { display: none; }
.rg-title { display: flex; flex-wrap: wrap; gap: 4px 12px; align-items: baseline; margin: 0 0 8px; } .rg-title h2 { margin: 0; font-size: 18px; }
.rg-acts { display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: center; margin: 0 0 10px; } .rg-acts:empty { display: none; }
.rg-group { padding: 10px 0; border-top: 1px solid var(--grid); } .rg-group:first-of-type { border-top: 0; }
.rg-group.armed { box-shadow: inset 3px 0 0 var(--brand); padding-left: 12px; }
.rg-group .rg-acts { margin: 6px 0 0; }
.rg-strip { display: flex; gap: 4px; flex-wrap: wrap; align-items: center; } .rg-strip .br-cell { width: 84px; flex: none; }
.br-cell i { position: absolute; left: 4px; top: 4px; max-width: calc(100% - 8px); padding: 0 5px; font-size: 11px; font-style: normal; color: #fff; background: rgba(0,0,0,.65);
  border-radius: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 760px) { .rg { grid-template-columns: 1fr; grid-template-rows: 46% 1fr; } .rg-map { border-right: 0; border-bottom: 1px solid var(--ring); } }
"""

JS = r"""
// Regions: where on its subject each photo was taken. A figure and a list to choose a region on, and its photos day by day.
const RG = {goto: null, hash: null, all: false, map: null, subject: null, at: null, side: null, checked: false, order: "old", placing: null, done: null, cursor: 0, shown: 60, again: null, timer: null};
const RG_NS = "http://www.w3.org/2000/svg", RG_LOOSE = "~loose", RG_APART = "~apart", RG_MISTAKES = "~mistakes", RG_STEP = 60, RG_STRIP = 8;
const rgSure = o => Math.round(o.sure * 100) + "% sure";
const RG_NARROWED = "suggested, part read by a model", RG_BASIS = {label: "suggested", seen: "read by a model", site: "by its site", alike: "by its look", near: "by time", with: "with a photo"};
// What offers a region: the site a photo is lined up in, placed look-alikes that agree, one look-alike, two readings that agree, one reading, or the time.
const rgOffers = o => o.site ? "site" : o.like ? "like" : o.twice ? "twice" : o.sure != null ? "seen" : "near";
const RG_MAYBE = [["by their look", ["like"]], ["as a local model reads them", ["twice", "seen"]], ["by their site", ["site"]], ["by the time alone", ["near"]]];
const RG_SET_APART = {thing: "Set apart: a loose thing, as a local model reads it", other: "Set apart: not a picture of the subject, such as a screen or a scene"}, RG_REGISTERED = "as registered";
const rgAhead = run => "Preparing photos in the background, " + run.doing + (run.of ? ": " + run.done.toLocaleString() + " of " + run.of.toLocaleString() : run.done ? ": " + run.done.toLocaleString() + " so far" : "") + "…";
const rgDay = t => t ? new Date(+t.slice(0, 4), +t.slice(5, 7) - 1, +t.slice(8, 10)).toLocaleDateString(undefined, {weekday: "short", day: "numeric", month: "short", year: "numeric"}) : "No date";
async function regionsView(named) {
  // Within the tab, an address opens a site or a region in what is already read. The tab's own button reads it anew.
  if (RG.goto && document.querySelector("#view .rg") && location.hash !== RG.hash) { RG.hash = location.hash; return RG.goto(named || ""); }
  RG.hash = location.hash; RG.goto = null;
  const {top, v} = tab("regions"), root = el("div", "rg"), left = el("div", "rg-map"), right = el("div", "rg-photos"); root.append(left, right); v.append(root);
  left.append(el("p", "muted", "Reading where the photos were taken…"));
  const bar = el("div", "br-bar"), line = el("div", "rg-line"), told = el("span", "muted si-lining"), lining = el("span", "muted si-lining"), readingLine = el("span", "muted si-lining"); top.append(bar, line);
  let d = null, chart = null, mine = {}, under = {}, grid = null, carry = null;
  let regionRead = 0, siteRead = 0;
  // Background reads get another chance while the same page still wants their answer. A person's press never repeats a write.
  async function get(path, here, retry) {
    for (let lost = 0; here(); lost++) {
      try { return await api(path); }
      catch (e) { if (!here()) return; if (!retry || !(e instanceof TypeError) || lost >= 4) throw e; }
      await new Promise(ok => setTimeout(ok, 2000));
    }
  }
  function watch(state, key, ms, path, take) {
    const here = () => root.isConnected && state[key] === timer;
    const timer = state[key] = setTimeout(async () => {
      try { const now = await get(path, here, true); if (here()) await take(now); }
      catch (e) { if (here()) say(e.message); }
    }, ms);
  }
  const read = async retry => {
    const id = ++regionRead, here = () => root.isConnected && id === regionRead;
    try { const now = await get("/api/regions" + (BR.fenced ? "?fenced=1" : ""), here, retry); if (!here()) return false; d = now; return true; }
    catch (e) { if (here()) { say(e.message); if (!d) left.replaceChildren(); } return false; }
  };
  if (!await read()) return;
  const isSite = text => /^site-[0-9a-f]{12}$/.test(text || "");
  if (named && !isSite(named)) { RG.at = named.split(":")[0]; RG.side = named.split(":")[1] || null; }
  const button = (cls, text, label, act) => { const b = el("button", cls, text); b.type = "button"; if (label) { b.title = label; if (text === "") b.setAttribute("aria-label", label); } b.onclick = act; return b; }; // null: its text is still to come
  const region = id => chart.regions.find(r => r.id === id);
  const nameOf = (id, side) => { if (id === RG_MISTAKES) return "Mistakes"; if (id === RG_APART) return "Set apart, no region"; const r = region(id), name = r ? r.name : id; return side ? side[0].toUpperCase() + side.slice(1) + " " + name[0].toLowerCase() + name.slice(1) : name; };
  const lower = text => text[0].toLowerCase() + text.slice(1);
  const within = id => under[id] || new Set([id]);
  const fits = (p, side) => !side || p.side === side || (p.side == null && !(p.not || []).includes(side));
  const placed = (id, side) => { const set = within(id), out = [];
    for (const [sid, c] of Object.entries(mine)) { const p = c.places.find(p => set.has(p.region) && fits(p, side) && (!RG.checked || p.basis === "said")); if (p) out.push({sid, place: p}); } return out; };
  const offered = (id, side) => { const set = within(id), out = []; if (RG.checked) return out;
    for (const [sid, c] of Object.entries(mine)) { if (c.places.some(p => set.has(p.region) && fits(p, side))) continue; const o = (c.offers || []).find(o => set.has(o.region) && fits(o, side)); if (o) out.push({sid, offer: o}); } return out; };
  const waiting = apart => d.groups.filter(g => g.map === RG.map && g.subject === RG.subject && g.apart === apart);
  const inSites = list => new Set(RG.all ? [] : list.flatMap(s => s.sources));
  // A site nobody placed is answered as one, so its photos are left out of the groups below it.
  const groups = apart => { const held = inSites(siLoose(rg, apart)), list = waiting(apart).map(g => ({...g, ids: g.ids.filter(x => !held.has(x))})).filter(g => g.ids.length); return RG.order === "new" ? list.reverse() : list; };
  const rg = {button, nameOf, within, chart: () => chart, item: sid => d.items[sid], apart: sid => Boolean(d.photos[sid] && d.photos[sid].apart),
    title: () => !chart || !RG.at ? (chart ? chart.title : "Back") : RG.at === RG_LOOSE ? "Not placed" : RG.at === RG_APART ? "Set apart" : nameOf(RG.at, RG.side),
    leave: text => { if (text && RG.done) RG.done.text += " " + text; go("regions"); }, done: (text, steps, view) => { RG.done = steps.length ? {text, steps, view} : null; status(); }, sites: kept => readSites(kept), choose: (id, side) => choose(id, side),
    opened: site => { if (location.hash !== "#regions/" + site.id) { RG.hash = "#regions/" + site.id; history.replaceState(null, "", scopedUrl(RG.hash)); }
      if (RG.map !== site.map || RG.subject !== site.subject) { RG.map = site.map; RG.subject = site.subject; RG.at = null; }
      // The region of a site opened from outside one follows the site's place, and goes with it.
      const led = RG.led && RG.led[0] === site.id && RG.led[1] === RG.at;
      if (!RG.at || led) { const at = siPlaced(site) ? site.place.region : null, side = at && site.place.side || null; RG.led = at ? [site.id, at] : null;
        if (at !== RG.at || side !== RG.side) { RG.at = at; RG.side = side; draw(); } } },
    hide: sid => changeVisibility([sid], true),
    // Said of the pictures only this site holds, since a wide one may show other places too; of its reference where there is none.
    placeSite: site => { RG.placing = ofSite(site, "Choose where this site is."); drawMap(); status(); }};
  function ofSite(site, text) { const others = new Set((SI.d ? SI.d.sites : []).filter(s => s.id !== site.id).flatMap(s => s.sources)), all = site.sources || [...new Set(site.views.map(v => v.source))];
    const own = all.filter(x => !others.has(x) && d.items[x] && d.items[x].kind !== "video");
    return {wholeSite: all, ids: own.length ? own : [siAt(site.anchor).source], from: siPlaced(site) && (sid => { const p = mine[sid] && mine[sid].places.find(p => within(site.place.region).has(p.region)); return p ? [p.region, p.side] : null; }), advance: false, text}; }
  // Named by the map's own kinds, unless a reading set some of these apart for another reason.
  const apartName = () => Object.values(mine).some(c => c.of || c.apart === RG_REGISTERED) ? "Set apart" : chart.apart.map(a => a.name).join(", ") || "Set apart";
  const total = list => list.reduce((n, g) => n + g.ids.length, 0);
  const byTime = (a, b) => (a.taken == null) - (b.taken == null) || (a.taken || "").localeCompare(b.taken || "") || a.name.localeCompare(b.name);
  const mistakes = () => Object.entries(d.mistakes || {}).filter(([, c]) => c.map === RG.map && c.subject === RG.subject).map(([id]) => d.items[id]);
  function prepare() {
    if (!d.maps.some(m => m.id === RG.map)) RG.map = d.maps.length ? d.maps[0].id : null;
    chart = d.maps.find(m => m.id === RG.map) || null;
    const subjects = [...new Set([...Object.values(d.photos), ...Object.values(d.mistakes || {})].filter(c => c.map === RG.map).map(c => c.subject))].sort();
    if (!subjects.includes(RG.subject)) RG.subject = subjects.length ? subjects[0] : null;
    mine = {}; for (const [sid, c] of Object.entries(d.photos)) if (c.map === RG.map && c.subject === RG.subject && d.items[sid]) mine[sid] = c;
    under = {};
    if (chart) { const up = {}; chart.regions.forEach(r => { up[r.id] = r.within; });
      for (const r of chart.regions) for (let k = r.id; k != null; k = up[k]) (under[k] = under[k] || new Set()).add(r.id); }
    if (RG.at && RG.at[0] !== "~" && !(chart && region(RG.at))) { RG.at = null; RG.side = null; }
    if (RG.side && !(chart && chart.sides.includes(RG.side))) RG.side = null;
    // A package installed or removed since the page opened changes what the tab is called.
    if (d.title && d.title !== STATE.workspace.regions_title) {
      STATE.workspace.regions_title = d.title;
      if (v.isConnected) markTab("regions");
    }
    return subjects;
  }
  function controls(subjects) {
    bar.replaceChildren();
    const pick = (label, pairs, value, act) => { const s = el("select"); s.setAttribute("aria-label", label); for (const [x, text] of pairs) { const o = el("option", "", text); o.value = x; s.append(o); } s.value = value; s.onchange = () => act(s.value); bar.append(s); };
    const reset = () => { RG.at = null; RG.side = null; RG.done = null; RG.placing = null; BR.picked.clear(); draw(); };
    if (d.maps.length > 1) pick("Map", d.maps.map(m => [m.id, m.id ? m.title + " (" + m.id + ")" : "No map"]), RG.map, x => { RG.map = x; reset(); });
    if (subjects.length > 1) pick("Subject", subjects.map(x => [x, x]), RG.subject, x => { RG.subject = x; reset(); });
    pick("Order", [["old", "Oldest first"], ["new", "Newest first"]], RG.order, x => { RG.order = x; RG.cursor = 0; if (RG.placing && RG.placing.advance) RG.placing = null; status(); drawPhotos(); });
    const tick = el("label"), box = el("input"); box.type = "checkbox"; box.checked = RG.checked; box.onchange = () => { RG.checked = box.checked; BR.picked.clear(); drawMap(); drawPhotos(); };
    tick.append(box, document.createTextNode(" Only confirmed")); tick.title = "Leave out what only a model, a site, the time, or a look suggests"; bar.append(tick);
    const size = el("input"); size.type = "range"; size.min = 90; size.max = 360; size.value = BR.size; size.setAttribute("aria-label", "Thumbnail size"); size.oninput = () => { BR.size = +size.value; if (grid) grid.size(); }; bar.append(size);
    if (d.withheld || BR.fenced) bar.append(button("", BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced", "", () => { BR.fenced = !BR.fenced; regionsView(); }));
  }
  // One line under the controls, always there, so that nothing below it moves when it speaks.
  function status() {
    line.replaceChildren(); root.classList.toggle("placing", Boolean(RG.placing));
    if (saving) line.append(el("span", "muted", "Saving…"));
    else if (RG.done) line.append(el("span", "", RG.done.text), button("", "Undo", "Take that back", undo));
    if (RG.placing) {
      const n = RG.placing.ids.length; line.append(el("strong", "", RG.placing.text || "Choose where " + (n === 1 ? "this photo was" : "these " + n + " photos were") + " taken."));
      if (RG.placing.advance) line.append(button("", "Skip", "Leave this group and go to the next (S)", skip));
      line.append(button("", "Cancel", "Stop placing (Esc)", disarm));
    }
    line.append(told, lining, readingLine);
    right.querySelectorAll(".rg-group").forEach(row => { const on = Boolean(RG.placing && RG.placing.advance) && +row.dataset.at === RG.cursor; row.classList.toggle("armed", on); if (on) row.scrollIntoView({block: "nearest"}); });
  }
  function follow() {
    clearTimeout(RG.timer); RG.timer = null; const run = d.run || {}; told.textContent = run.stopped || "";
    if (!run.running) return;
    told.textContent = run.doing ? (run.step === "looks" ? rgAhead(run) : "") : "Comparing photos by their look: " + Math.max(0, d.looks.of - (run.of - run.done)).toLocaleString() + " of " + d.looks.of.toLocaleString() + "…";
    watch(RG, "timer", 2000, "/api/regions/looks", now => { if (!now.running) return again(true); d.run = now; follow(); });
  }
  async function readSites(kept, retry) {
    if (!STATE.workspace.sites) return; const before = SI.d && drawnSites(), row = () => JSON.stringify(((SI.d || {}).sites || []).find(s => s.id === SI.at || s.also.includes(SI.at)) || null), was = row();
    const id = ++siteRead, here = () => root.isConnected && id === siteRead;
    try { const now = await get("/api/sites?" + new URLSearchParams({...(BR.fenced ? {fenced: 1} : {}), ...(kept ? {kept: 1} : {})}), here, retry); if (!here()) return; SI.d = now; }
    catch (e) { if (here()) { SI.d = SI.d || {sites: []}; say(e.message); drawPhotos(); } return; }
    SI.stale = false; followSites(Date.now());
    if (SI.view) { if (was !== "null" && row() !== "null" && row() !== was) { try { await SI.view.again(SI.at); } catch (e) { say(e.message); } } return SI.view && SI.view.details(); }
    if (BR.picked.size || RG.placing) return;
    marks(); if (before === drawnSites()) return sitesBox && sitesBox.draw();
    const shown = right.querySelectorAll(".br-cell").length; still(() => { drawMap(); drawPhotos(shown); }); status();
  }
  // Drawn again by itself, the pane stays where it was, and the keyboard with what had it, or with the card of the same site.
  function still(work) {
    const at = [left.scrollTop, right.scrollTop], was = right.contains(document.activeElement) ? document.activeElement : null, site = was && was.dataset.site; work(); [left.scrollTop, right.scrollTop] = at; if (!was || was === document.activeElement) return;
    const to = was.isConnected ? was : site && [...right.querySelectorAll("[data-site]")].find(x => x.dataset.site === site); if (to) to.focus({preventScroll: true});
  }
  // The regions of the list that have a time-lapse to show when they are chosen.
  function marks() { const has = chart ? lpRegions(rg, chart.regions) : new Set(); lpMarked(left.querySelectorAll('.rg-row > button[data-side=""]'), b => has.has(b.dataset.region)); }
  // What of the sites decides which photos are listed beside them.
  const drawnSites = () => JSON.stringify(!RG.at ? [] : RG.at[0] === "~" ? [...inSites(siLoose(rg, RG.at === RG_APART))] : [...inSites(siIn(rg, RG.at, RG.side))]) + Boolean(SI.d);
  function followSites(since, more) {
    clearTimeout(SI.timer); SI.timer = null; const run = (SI.d && SI.d.run) || {}, r = (SI.d && SI.d.readings) || {of: 0}, lapses = run.what === "lapses", at = (done, of) => Math.max(0, done).toLocaleString() + " of " + of.toLocaleString() + "…";
    // What waits only for the others of its region comes last in a run, and is counted apart.
    const beside = r.by_place || 0, own = run.running && !run.doing && !lapses, left = own ? run.of - run.done : 0, waits = own ? Math.min(beside, left) : beside, last = own && waits > 0 && left <= beside;
    lining.textContent = [...(!run.running ? [run.stopped, (SI.d || {}).unscanned] : [run.doing ? (run.step === "looks" ? "" : rgAhead(run)) : lapses ? "Making time-lapses: " + at(run.done, run.of) : last ? "Comparing pictures with others of their region: " + at(beside - left, beside) : "Lining up pictures: " + at(r.of - beside - (left - waits), r.of - beside)]),
      waits && !last ? (waits === 1 ? "1 photo or clip still to compare with others of its region." : waits.toLocaleString() + " photos and clip stills to compare with others of their region.") : ""].filter(Boolean).join(" ");
    if (!run.running) return;
    // What a run of readings changes is worked out anew, which takes a moment; a time-lapse that is done changes only its own site.
    watch(SI, "timer", 3000, "/api/sites/progress", now => {
      more = more || now.done !== SI.d.run.done; const other = now.what !== SI.d.run.what; SI.d.run = now;
      if (!now.running || other || (more && Date.now() - since > (lapses ? 8000 : 60000))) return readSites(lapses, true);
      followSites(since, more);
    });
  }
  let sitesBox = null, kept = 0; const stage = lpStage(rg);
  const sitesOf = (list, acts) => { const box = el("div", "si-list"); right.append(box); sitesBox = {draw: () => { stage.draw(); siCards(rg, box, list(), acts); }};
    if (!STATE.workspace.sites) return; if (SI.d) sitesBox.draw(); else box.append(el("p", "muted", "Gathering the pictures that show one place…")); };
  async function openSite(id) {
    if (!SI.view) { kept = right.scrollTop; SI.view = siView(rg); root.append(SI.view.root); SI.view.main.append(line); root.classList.add("site"); top.classList.add("in-site"); }
    if (RG.placing) disarm(); SI.at = id;
    try { await SI.view.again(id); } catch (e) { LP.open = null; say(e.message); if (SI.at === id) { closeSite(); RG.hash = "#regions"; history.replaceState(null, "", scopedUrl(RG.hash)); } }
  }
  function closeSite() {
    if (!SI.view) return; SI.view.unlisten(); top.append(line); SI.view.root.remove(); SI.view = SI.at = null; root.classList.remove("site"); top.classList.remove("in-site"); if (RG.placing) disarm();
    drawMap(); drawPhotos(); right.scrollTop = kept; status(); if (SI.stale) readSites();
  }
  RG.goto = to => { if (isSite(to)) return openSite(to); closeSite(); if (to) { const [id, side] = to.split(":"); RG.at = id; RG.side = side || null; prepare(); drawMap(); drawPhotos(); } };
  function choose(id, side) {
    if (RG.placing) return placeArmed(id, side);
    if (id === RG_MISTAKES) { left.scrollTop = 0; right.scrollTop = 0; }
    RG.at = id; RG.side = side || null; RG.all = false; SI.shown = SI_CARDS; RG.shown = RG_STEP; RG.cursor = 0; BR.picked.clear(); drawMap(); drawPhotos();
  }
  function drawMap() {
    const at = left.scrollTop, was = document.activeElement, had = left.contains(was) ? [was.dataset.region, was.dataset.side, was.tagName] : null;
    left.replaceChildren();
    if (!chart) { left.append(el("p", "muted", "No photo or clip is shown here.")); return; }
    const tally = new Map(), n = (id, side) => { const k = id + "|" + (side || ""); if (!tally.has(k)) tally.set(k, placed(id, side).length); return tally.get(k); };
    // A region with no shape of its own lights the narrowest drawn one it lies in.
    let lit = RG.at; if (lit && lit[0] !== "~") while (region(lit) && region(lit).within != null && !chart.figure.some(f => f.shapes.some(s => within(lit).has(s.region)))) lit = region(lit).within;
    const on = (id, side) => lit && lit[0] !== "~" && within(lit).has(id) && (!RG.side || !side || side === RG.side);
    const kinds = el("div", "rg-kinds"), bucket = (key, text, count) => {
      const b = button(key === RG_APART ? "rg-apart" : "", "", text + ": " + lbMany(count, "photo"), () => {
        if (key === RG_LOOSE) RG.placing = null;
        choose(key, null); status();
      });
      b.append(el("span", "", text), el("small", "muted", count.toLocaleString())); b.setAttribute("aria-pressed", RG.at === key); b.dataset.region = key; b.dataset.side = ""; kinds.append(b); };
    bucket(RG_LOOSE, "Not placed", total(waiting(false)));
    bucket(RG_APART, nameOf(RG_APART), total(waiting(true)));
    const bin = el("div", "rg-mistakes"), count = mistakes().length;
    const target = button("", null, "Drop photos here to hide them from the map. Open Mistakes to restore them.", () => choose(RG_MISTAKES, null));
    target.dataset.region = RG_MISTAKES; target.dataset.side = ""; target.setAttribute("aria-pressed", RG.at === RG_MISTAKES);
    const icon = document.createElementNS(RG_NS, "svg"), path = document.createElementNS(RG_NS, "path");
    icon.setAttribute("width", "18"); icon.setAttribute("height", "18"); icon.setAttribute("viewBox", "0 0 24 24"); icon.setAttribute("aria-hidden", "true");
    path.setAttribute("fill", "none"); path.setAttribute("stroke", "currentColor"); path.setAttribute("stroke-width", "1.8"); path.setAttribute("stroke-linecap", "round");
    path.setAttribute("d", "M3 3l18 18M10 5.2L12 5c6 0 10 7 10 7s-.8 1.5-2.5 3.1M6.1 6.8C3.5 8.8 2 12 2 12s4 7 10 7c2 0 3.8-.6 5.3-1.5M9.9 9.9a3 3 0 0 0 4.2 4.2");
    icon.append(path);
    const prompt = RG.placing ? (RG.placing.wholeSite ? "Hide site…" : "Hide " + RG.placing.ids.length) : count ? count.toLocaleString() : "Drop to hide";
    target.append(icon, el("span", "", "Mistakes"), el("small", "muted", prompt)); bin.append(target);
    left.append(bin, kinds);
    if (chart.figure.length) {
      const most = Math.max(1, ...chart.figure.flatMap(f => f.shapes.map(s => n(s.region, s.side)))), fig = el("div", "rg-fig");
      for (const f of chart.figure) {
        const wrap = el("figure"), svg = document.createElementNS(RG_NS, "svg"); svg.setAttribute("viewBox", "0 0 " + f.width + " " + f.height); svg.setAttribute("role", "group"); svg.setAttribute("aria-label", f.name);
        for (const s of f.shapes) {
          const p = document.createElementNS(RG_NS, "path"), t = document.createElementNS(RG_NS, "title"), k = n(s.region, s.side), text = nameOf(s.region, s.side) + ": " + lbMany(k, "photo");
          p.setAttribute("d", s.d); p.setAttribute("tabindex", "-1"); p.setAttribute("role", "button"); p.setAttribute("aria-label", text); p.setAttribute("aria-pressed", on(s.region, s.side) ? "true" : "false"); t.textContent = text; p.append(t);
          if (k) { p.classList.add("has"); p.style.setProperty("--much", Math.round(22 + 60 * Math.sqrt(k / most)) + "%"); }
          if (on(s.region, s.side)) p.classList.add("on");
          p.dataset.region = s.region; p.dataset.side = s.side || "";
          p.onclick = () => choose(s.region, s.side);
          p.onkeydown = e => { const step = {ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1}[e.key];
            if (e.key === "Enter" || e.key === " ") { e.preventDefault(); choose(s.region, s.side); }
            else if (step) { e.preventDefault(); const all = [...fig.querySelectorAll("path")], to = all[(all.indexOf(p) + step + all.length) % all.length]; all.forEach(x => x.setAttribute("tabindex", x === to ? "0" : "-1")); to.focus(); } };
          svg.append(p);
        }
        wrap.append(svg, el("figcaption", "muted", f.name)); fig.append(wrap);
      }
      const stop = (had && had[2] === "path" && [...fig.querySelectorAll("path")].find(x => x.dataset.region === had[0] && x.dataset.side === had[1])) || fig.querySelector("path.on") || fig.querySelector("path");
      if (stop) stop.setAttribute("tabindex", "0");
      left.append(fig);
    }
    const list = el("div"), depth = r => { let k = 0; for (let x = r; x && x.within != null; x = region(x.within)) k++; return k; };
    for (const r of chart.regions) {
      const k = n(r.id, null), row = el("div", "rg-row" + (k ? "" : " none")), b = button("", r.name, "", () => choose(r.id, null));
      b.style.paddingLeft = 8 + 14 * depth(r) + "px"; b.setAttribute("aria-pressed", RG.at === r.id); b.dataset.region = r.id; b.dataset.side = ""; row.append(b);
      if (RG.placing && r.sided) for (const side of chart.sides) { const c = button("", side, nameOf(r.id, side), () => choose(r.id, side)); c.dataset.region = r.id; c.dataset.side = side; row.append(c); }
      row.append(el("small", "muted", k ? k.toLocaleString() : "")); list.append(row);
    }
    if (!chart.regions.length) list.append(el("p", "muted", "No photo here says where it was taken yet."));
    left.append(list); marks(); left.scrollTop = at;
    if (had) { const to = [...left.querySelectorAll("[data-region]")].find(x => x.dataset.region === had[0] && x.dataset.side === had[1] && x.tagName === had[2]); if (to) to.focus({preventScroll: true}); }
  }
  async function together(ids) {
    say(""); try { const back = await post("/api/sites/answer", {views: ids.slice(1).map(x => x + "#image"), said: "same", anchor: ids[0] + "#image", fenced: BR.fenced}); RG.done = back.undo.length ? {text: lbMany(ids.length, "photo") + " said to show one place.", steps: back.undo} : null; BR.picked.clear(); status(); await readSites(); } catch (e) { say(e.message); }
  }
  const send = (ids, id, side, answer) => post("/api/regions/place", {ids, region: id, side: side || null, answer, fenced: BR.fenced});
  const byPlace = (ids, where) => { const by = new Map(); for (const sid of ids) { const at = where(sid); if (!at) continue; const k = at[0] + "|" + (at[1] || ""); by.set(k, [...(by.get(k) || []), sid]); }
    return [...by].map(([k, some]) => [some, k.split("|")[0], k.split("|")[1] || null]); };
  // Sends the steps in turn, [photos, region, side, answer] each. Each answer comes back with the answers that undo it, and Undo sends those, the last step's first.
  async function act(text, steps) {
    say(""); const back = {text, steps: []}; let failed = false;
    try { for (const [ids, id, side, answer] of steps) back.steps.unshift(...(await send(ids, id, side, answer)).undo); } catch (e) { say(e.message); failed = true; }
    RG.done = back.steps.length ? back : null; if (!failed) BR.picked.clear(); await again();
  }
  let saving = false;
  const hiddenAction = hidden => ({text: hidden ? "Hide as mistake" : "Restore to map", run: id => changeVisibility([id], hidden)});
  async function changeVisibility(ids, hidden) {
    if (saving || !ids.length) return;
    saving = true; RG.placing = null; say(""); status();
    const site = SI.view, place = SI.at;
    let result;
    try { result = await post("/api/regions/mistakes", {ids, hidden, fenced: BR.fenced}); }
    catch (e) { if (root.isConnected) say(e.message); }
    finally { saving = false; }
    if (!root.isConnected) return;
    if (!result) { drawMap(); status(); return; }
    const changed = result.changed, text = lbMany(changed.length, "item") + (hidden ? " hidden in Mistakes." : " restored to the map.");
    RG.done = changed.length ? {text, visibility: {ids: changed, hidden: !hidden}} : null;
    BR.picked.clear(); clearTimeout(SI.timer); ++siteRead; SI.d = SI.timer = null; SI.stale = false;
    if (site && site === SI.view && place === SI.at) { closeSite(); RG.hash = "#regions"; history.replaceState(null, "", scopedUrl(RG.hash)); }
    status(); await again(true);
  }
  function drawMistakes(atLeast) {
    const rows = mistakes().sort(byTime), head = el("div", "rg-title"), acts = el("div", "rg-acts");
    if (RG.order === "new") rows.reverse();
    head.append(el("h2", "", "Mistakes"), el("span", "muted", lbMany(rows.length, "item")));
    right.append(head, el("p", "muted", rows.length ? "Open a picture to restore it. Originals stay in Browse." :
      "Drag a photo onto Mistakes to hide it from the map. You can restore it here. Originals stay in Browse."));
    if (!rows.length) return;
    const picks = () => {
      const ids = rows.filter(x => BR.picked.has(x.id)).map(x => x.id);
      acts.replaceChildren();
      if (ids.length) acts.append(button("btn", "Restore " + ids.length, "Restore the picked pictures to the map", () => changeVisibility(ids, false)),
        button("", "Pick none", "", () => { BR.picked.clear(); grid.repick(); }));
      else if (rows.length === 1) acts.append(button("", "Restore", "Restore this picture to the map", () => changeVisibility([rows[0].id], false)));
      else acts.append(button("", "Pick all", "", () => { rows.forEach(x => BR.picked.add(x.id)); grid.repick(); }),
        el("span", "muted rg-pick-hint", "Command-click or Ctrl-click to pick several."));
    };
    right.append(acts);
    grid = brGrid(right, right, picks, hiddenAction(false));
    grid.draw([{title: "Hidden from the map", rows}], atLeast || 0); picks();
  }
  async function undo() {
    const back = RG.done; if (!back) return;
    if (back.visibility) return changeVisibility(back.visibility.ids, back.visibility.hidden);
    RG.done = null; RG.placing = null; say("");
    let at = null; const last = back.steps[back.steps.length - 1];
    try { for (const step of back.steps) { if (step.to) at = (await post(step.to, {...step.body, site: SI.at, more: step !== last, fenced: BR.fenced})).site; else await send(step.ids, step.region, step.side, step.answer); } } catch (e) { say(e.message); }
    if (!last.to) return again();
    status(); SI.stale = true; if (!SI.view) return readSites();
    try { await SI.view.again(at || SI.at, back.view); } catch (e) { say(e.message); } readSites();
  }
  // A photo moved to another region is said not to show the one it leaves, unless the new one lies within it and on its side. The no goes first: a no said after the
  // yes would take the new place with it, where the old region lies within the new one.
  const moved = (ids, id, side, from) => [...byPlace(ids, from).filter(([, old, was]) => !within(old).has(id) || (was && side && was !== side)).map(([some, old, was]) => [some, old, was, "no"]),
    [ids, id, side, "yes"]];
  function drawPhotos(atLeast) {
    root.classList.toggle("mistakes", RG.at === RG_MISTAKES);
    // The stage of a region stays where it stands, so that a press on its buttons outlasts what is drawn around it.
    for (const x of [...right.children]) if (x !== stage.box || !chart || !RG.at || RG.at[0] === "~") x.remove(); grid = sitesBox = carry = null;
    if (!chart) return;
    if (RG.at === RG_MISTAKES) return drawMistakes(atLeast);
    if (RG.at && RG.at[0] === "~") return drawGroups();
    if (!RG.at) {
      const c = chart.by_subject[RG.subject] || {}, open = Object.values(mine).filter(x => !x.places.length && !x.apart && (x.offers || []).length).length, lines = [(c.photos || 0).toLocaleString() + " photos and clips of " + (RG.subject || "this subject") + ".",
        (c.placed || 0).toLocaleString() + " placed in a region" + (c.said ? ", " + c.said.toLocaleString() + " of them by a person" : "") + (c.narrowed ? ", " + c.narrowed.toLocaleString() + " narrowed to a part by a local model" : "") + (c.alike ? ", " + c.alike.toLocaleString() + " by the placed photos they look most like" : "") + ".",
        (c.loose || 0).toLocaleString() + " not placed" + (open ? ", " + open.toLocaleString() + " of them offered a region" : "") + ".",
        ...(c.apart ? [c.apart.toLocaleString() + " set apart" + (c.apart > (c.not_of_it || 0) + (c.registered_apart || 0) && chart.apart.length ? ": " + chart.apart.map(a => a.name.toLowerCase()).join(", ") : "") + (c.not_of_it ? ", " + c.not_of_it.toLocaleString() + " of them by a local model's reading, as a loose thing or not a picture of the subject" : "") + (c.registered_apart ? ", " + c.registered_apart.toLocaleString() + " of them as they were registered" : "") + "."] : []),
        ...(d.looks.closed ? ["Closed to reading on this computer by a fence, so not compared by look: " + lbMany(d.looks.closed, "photo") + "."] : [])];
      right.append(el("p", "", chart.figure.length ? "Choose a region on the figure or in the list to see its photos over time." : "Choose a region in the list to see its photos over time."));
      lines.forEach(x => right.append(el("p", "muted", x))); if (STATE.workspace.sites) sitesOf(() => siHere(rg).filter(siSaid).sort(siLong)); return;
    }
    const every = placed(RG.at, RG.side), held = inSites(siIn(rg, RG.at, RG.side)), out = every.filter(x => !held.has(x.sid)), rows = out, maybe = offered(RG.at, RG.side).filter(x => !held.has(x.sid)), r = region(RG.at), head = el("div", "rg-title"), nav = el("div", "rg-acts"), acts = el("div", "rg-acts");
    const days = new Set(every.map(x => brDay(d.items[x.sid].taken)).filter(Boolean)), dated = every.map(x => d.items[x.sid].taken).filter(Boolean).sort();
    head.append(el("h2", "", nameOf(RG.at, RG.side)), el("span", "muted", lbMany(every.length, "photo") + (days.size ? " on " + lbMany(days.size, "day") : "")
      + (dated.length > 1 && days.size > 1 ? " · " + dated[0].slice(0, 10) + " to " + dated[dated.length - 1].slice(0, 10) : "") + " · " + every.filter(x => x.place.basis === "said").length + " confirmed"));
    if (r.within != null) nav.append(button("", "in " + nameOf(r.within), "Show " + nameOf(r.within), () => choose(r.within, null)));
    if (r.sided) { const seg = el("span", "lb-seg"); for (const [side, text] of [[null, "Both sides"], ...chart.sides.map(s => [s, s[0].toUpperCase() + s.slice(1) + " (" + placed(RG.at, s).length + ")"])]) {
      const b = button("", text, "", () => choose(RG.at, side)); b.setAttribute("aria-pressed", RG.side === side); seg.append(b); } nav.append(seg); }
    // A badge names what a yes would confirm, where the view does not already say it: a region within this one, and a side.
    const note = p => { const side = p.side && p.side !== RG.side ? p.side : null;
      return [p.region !== RG.at ? nameOf(p.region, side) : side ? side[0].toUpperCase() + side.slice(1) : "", p.narrowed ? RG_NARROWED : p.basis === "alike" && (p.like || []).length ? "looks like " + p.like.length + " placed here" : RG_BASIS[p.basis] || ""].filter(Boolean).join(" · "); };
    const why = (o, sid) => ({site: mine[sid].places.length ? "the part its site shows" : "its site", like: "looks alike", twice: "read twice, " + rgSure(o), seen: rgSure(o), near: "taken beside one"})[rgOffers(o)];
    const shown = rows.map(x => ({...d.items[x.sid], note: note(x.place)})).sort(byTime);
    const others = RG_MAYBE.map(([text, kinds]) => ({title: "May also be here, " + text + " · ", rows: maybe.filter(x => kinds.includes(rgOffers(x.offer))).map(x => ({...d.items[x.sid], note: [x.offer.region === RG.at ? "" : nameOf(x.offer.region), why(x.offer, x.sid)].filter(Boolean).join(" · ")})).sort(byTime)})).filter(p => p.rows.length);
    if (RG.order === "new") shown.reverse();
    const parts = []; for (const row of shown) { const day = brDay(row.taken); if (!parts.length || parts[parts.length - 1].day !== day) parts.push({day, rows: []}); parts[parts.length - 1].rows.push(row); }
    parts.forEach(p => { p.title = rgDay(p.rows[0].taken) + " · " + lbMany(p.rows.length, "photo"); });
    others.forEach(p => parts.push({...p, title: p.title + lbMany(p.rows.length, "photo")}));
    const all = [...shown, ...others.flatMap(p => p.rows)], here = nameOf(RG.at, RG.side);
    const stands = sid => { const p = mine[sid].places.find(p => within(RG.at).has(p.region) && fits(p, RG.side)); return p ? [p.region, p.side || RG.side] : null; };
    // A picked photo is dragged with the others that are picked.
    carry = id => ({ids: BR.picked.has(id) ? all.filter(x => BR.picked.has(x.id)).map(x => x.id) : [id], from: sid => stands(sid) || [RG.at, RG.side]});
    const picks = () => {
      acts.replaceChildren(); const ids = all.filter(x => BR.picked.has(x.id)).map(x => x.id), n = ids.length;
      if (!n) { if (all.length) acts.append(button("", "Pick all", "Pick every photo shown here", () => { all.forEach(x => BR.picked.add(x.id)); grid.repick(); }), el("span", "muted", "Command-click a photo to pick it. Drag one onto " + onto() + " to move it.")); return; }
      acts.append(el("span", "", lbMany(n, "photo") + " picked:"),
        button("btn", "Yes, here", "They were taken of this region", () => act("Confirmed " + lbMany(n, "photo") + " in the " + lower(here) + ".", byPlace(ids, sid => stands(sid) || [RG.at, RG.side]).map(step => [...step, "yes"]))),
        button("", "Not here", "They were not taken of this region", () => act(lbMany(n, "photo") + " taken out of the " + lower(here) + ".", [[ids, RG.at, RG.side, "no"]])),
        button("", "Elsewhere…", "Choose the region they were taken of", () => arm(ids, sid => stands(sid) || [RG.at, RG.side], false)),
        ...(STATE.workspace.sites && n > 1 && ids.every(x => d.items[x].kind !== "video" && mine[x].kind === mine[ids[0]].kind) ? [button("", "Same place", "They show one place: make them a site", () => together(ids))] : []),
        ...(n === 2 ? [button("", "Compare two", "See the two side by side", () => brOpen(all.filter(x => BR.picked.has(x.id)), 0, true))] : []),
        button("", "Hide as mistake", "Hide the picked pictures from the map", () => changeVisibility(ids, true)),
        button("", "Pick none", "", () => { BR.picked.clear(); grid.repick(); }));
    };
    const first = stage.hold(days.size); if (first.parentNode === right) first.before(head, nav); else right.append(head, nav, first); sitesOf(() => siIn(rg, RG.at, RG.side));
    if (held.size || RG.all) { const row = el("div", "rg-title"), n = every.length - rows.length; row.append(el("h3", "", RG.all ? "Every photo" : "Other photos"), button("", RG.all ? "Leave out those in a site" : "Show all " + every.length.toLocaleString(), "", () => { RG.all = !RG.all; BR.picked.clear(); const at = right.scrollTop; drawPhotos(); right.scrollTop = at; })); if (n || RG.all) right.append(row); }
    right.append(acts);
    if (!all.length && held.size) { right.append(el("p", "muted", "Every photo here is in a site.")); return; }
    if (!all.length) { right.append(el("p", "muted", RG.checked ? "No photo is confirmed here yet." : "No photo is placed here yet. Photos nobody placed are under Not placed.")); return; }
    grid = brGrid(right, right, picks, hiddenAction(true)); grid.draw(parts, atLeast || 0, all); picks();
  }
  // What offers a group its region, as the words before and after its name: the first offer of a photo that names it says which kind, and of several readings the surest is told.
  const offeredBy = g => { const from = g.ids.map(x => ((mine[x] || {}).offers || [])[0]).filter(o => o && o.region === g.offer.region); if (!from.length) return ["looks like a photo of", ""];
    const kind = rgOffers(from[0]), best = from.filter(o => rgOffers(o) === kind).reduce((a, b) => (b.sure || 0) > (a.sure || 0) ? b : a), it = g.ids.length > 1 ? "one of them" : "it";
    return {site: ["lined up with a site " + (best.placed_by === "seen" ? "that a local model reads as" : "placed at"), ""],
      like: [(g.ids.length > 1 ? "one of them " : "") + "looks like a photo of", ""],
      twice: ["a local model read " + it + " twice as", rgSure(best) + " the first time"], seen: ["a local model, " + rgSure(best) + ", reads " + it + " as", ""], near: ["taken beside a photo of", "which a second look does not bear out"]}[kind]; };
  // The photos nobody placed, and those placed only in a region with parts, that a local model has not read yet, and how a run that reads them stands.
  function readingRow() {
    const box = el("div", "rg-acts"), run = d.reading || {}, left = (d.unread || []).find(u => u.map === RG.map && u.subject === RG.subject), n = left ? left.photos + left.clips : 0;
    const words = left ? [[left.photos, "photo"], [left.clips, "clip"]].filter(([k]) => k).map(([k, one]) => lbMany(k, one)).join(" and ") : "";
    if (n && !run.running) box.append(button("", "Read where " + (n === 1 ? "it was" : "they were") + " taken: " + words, "Ask the local model. What it is sure of places a photo until you say otherwise.", startReading),
      el("span", "muted", "By the local model, about " + (left.minutes < 60 ? left.minutes + " min" : (left.minutes / 60).toFixed(1) + " h") + "." + (left.parts ? " " + (left.parts === n ? n === 1 ? "It is placed already, and is read for the part it shows." : "They are placed already, and are read for the part they show." : left.parts.toLocaleString() + " of them " + (left.parts === 1 ? "is" : "are") + " placed already, and read for the part shown.") : "")
        + (left.checks ? " " + lbMany(left.checks, "labeled photo") + (left.checks === 1 ? " is" : " are") + " looked at once, to see whether " + (left.checks === 1 ? "it shows" : "they show") + " the subject itself." : "")
        + (left.unscanned ? " " + lbMany(left.unscanned, "clip") + (left.unscanned === 1 ? " is" : " are") + " looked through first, which that does not count." : "")));
    if (left && left.closed) box.append(el("span", "muted", lbMany(left.closed, "photo") + " closed to local models by a fence."));
    if (box.childNodes.length) right.append(box);
  }
  async function startReading() {
    say(""); try { d.reading = await post("/api/regions/read", {map: RG.map, subject: RG.subject, fenced: BR.fenced}); drawPhotos(); followReading(); } catch (e) { say(e.message); }
  }
  function followReading() {
    clearTimeout(RG.reader); RG.reader = null; const run = d.reading || {}, r = run.result;
    readingLine.textContent = run.running ? (run.what === "clips" ? "Looking through clips for their best moments: " : "Reading where pictures were taken: ") + run.done.toLocaleString() + " of " + run.of.toLocaleString() + (run.minutes ? ", about " + run.minutes + " min left" : "") + "…"
      : [r ? "The local model read " + lbMany(r.read, "picture") + (r.narrowed ? ", placed " + r.placed.toLocaleString() + ", and narrowed " + r.narrowed.toLocaleString() + " to a part of " + (r.narrowed === 1 ? "its" : "their") + " region." : " and placed " + r.placed.toLocaleString() + ".") : "", run.stopped || ""].filter(Boolean).join(" ");
    if (run.running) watch(RG, "reader", 2000, "/api/regions/read", now => { d.reading = now; if (!now.running) return again(true); followReading(); });
  }
  function drawGroups() {
    const apart = RG.at === RG_APART, list = groups(apart), head = el("div", "rg-title");
    head.append(el("h2", "", apart ? apartName() + ", no region" : "Not placed"),
      el("span", "muted", lbMany(total(waiting(apart)), "photo") + (SI.d && siLoose(rg, apart).length ? " in " + lbMany(siLoose(rg, apart).length, "site") + " and " : " in ") + lbMany(list.length, "group") + ". " + (apart ? "Say where a group came from, if you know." : "Photos taken together are one group: one answer places them all.")
        + (list.length ? " Drag one picture to place it separately. On a touch screen, hold it first." : "")));
    carry = id => ({ids: [id], from: null});
    right.append(head); if (!apart) readingRow();
    const name = s => { const box = el("div", "rg-acts"); box.append(button("btn", "Place…", "Choose where this site is: one answer places it", () => rg.placeSite(s))); return box; };
    const sites = siLoose(rg, apart).length; if (sites || !SI.d) sitesOf(() => siLoose(rg, apart), name); if (sites && list.length) right.append(el("h3", "", "Groups in no site"));
    if (!list.length && sites) return;
    if (!list.length) { right.append(el("p", "muted", apart ? "Nothing set apart waits for a region." : "Every photo that shows a region is placed.")); return; }
    list.slice(0, RG.shown).forEach((g, at) => {
      const row = el("div", "rg-group"), strip = el("div", "rg-strip"), acts = el("div", "rg-acts"), rows = g.ids.map(x => d.items[x]);
      rows.slice(0, RG_STRIP).forEach((x, k) => { const c = el("button", "br-cell"), img = el("img"); c.type = "button"; c.title = x.name; c.dataset.id = x.id; img.loading = "lazy"; img.alt = x.name; img.src = brUrl("thumb", x.id); c.append(img);
        if (x.kind === "video") c.append(el("small", "", "▶ " + brTime(x.ms))); c.onclick = () => brOpen(rows, k, false, hiddenAction(true)); strip.append(c); });
      if (rows.length > RG_STRIP) strip.append(button("", "+" + (rows.length - RG_STRIP), "See all " + rows.length, () => brOpen(rows, RG_STRIP, false, hiddenAction(true))));
      acts.append(el("span", "", (rows[0].taken ? rows[0].taken.replace("T", " ").slice(0, 16) : "No date") + " · " + lbMany(rows.length, "photo")));
      if (g.offer) { const [before, after] = offeredBy(g); acts.append(el("span", "muted", before), button("btn", nameOf(g.offer.region), "Place this group in the " + lower(nameOf(g.offer.region)),
        () => { RG.placing = null; act("Placed " + lbMany(g.ids.length, "photo") + " in the " + lower(nameOf(g.offer.region)) + ".", [[g.ids, g.offer.region, null, "yes"]]); }), ...(after ? [el("span", "muted", after)] : [])); }
      const set = apart && mine[g.ids[0]]; if (set) acts.append(el("span", "muted", (set.no_region && "Set apart by you") || RG_SET_APART[set.of] || (set.apart === RG_REGISTERED && "Set apart as it was registered: no view of the subject's surface") || "Set apart: " + ((chart.apart.find(a => a.id === set.apart) || {}).name || "no region").toLowerCase()));
      if (set && set.no_region) acts.append(button("", "Put back", "Use the previous placements for this group", () => {
        RG.placing = null; act("Put back " + lbMany(g.ids.length, "item") + ".", [[g.ids, null, null, "restore"]]);
      }));
      acts.append(button("", "Place…", "Choose where this group was taken", () => { RG.cursor = at; arm(g.ids, null, true); }));
      row.dataset.at = at; row.append(strip, acts); right.append(row);
    });
    if (list.length > RG.shown) right.append(button("", "Show more (" + (list.length - RG.shown).toLocaleString() + ")", "", () => { const at = right.scrollTop; RG.shown += RG_STEP; drawPhotos(); right.scrollTop = at; status(); }));
  }
  function arm(ids, from, advance, text) { RG.placing = {ids, from, advance, text}; drawMap(); status(); }
  const onto = () => chart.figure.length ? "the figure or the list" : "the list";
  // Use the same placement and Undo for a drag as for Place… and Elsewhere….
  right.addEventListener("dragstart", e => { if (e.target.closest && e.target.closest(".br-cell[data-id], button[data-site]")) e.preventDefault(); });
  right.addEventListener("pointerdown", e => { if (!e.button && e.isPrimary && e.pointerType !== "touch") press(e); });
  right.addEventListener("touchstart", e => { if (e.touches.length === 1) press(e.touches[0], true); }, {passive: true});
  function press(e, touch = false) {
    if (saving || !chart || SI.view || root.classList.contains("dragging")) return;
    const target = e.target.nodeType === Node.TEXT_NODE ? e.target.parentElement : e.target;
    if (!target || !target.closest) return;
    const cell = target.closest(".br-cell[data-id]"), card = cell ? null : target.closest("button[data-site]"), site = card && ((SI.d || {}).sites || []).find(s => s.id === card.dataset.site);
    const what = cell ? carry && d.items[cell.dataset.id] && carry(cell.dataset.id) : site ? ofSite(site, "Drop this site where it is.") : null; if (!what) return;
    const n = what.ids.length, id = e.pointerId, x0 = e.clientX, y0 = e.clientY, until = new AbortController(), on = {signal: until.signal}, last = new AbortController(); let ghost = null, word = null, over = null, creep = 0, timer = null, dragged = false, held = Boolean(e.buttons & 1), was = null, at = [x0, y0];
    if (cell) Object.assign(what, {advance: false, text: n === 1 ? "Drop this photo where it was taken." : "Drop these " + n + " photos where they were taken."});
    // Anywhere on a row of the list is its region, with no side.
    const aim = (x, y) => { const hit = document.elementFromPoint(x, y), row = hit && hit.closest && hit.closest(".rg-row"), to = hit && hit.closest && hit.closest(".rg-fig path, .rg-row > button, .rg-mistakes button, .rg-apart") || row && row.querySelector("button"); return to && left.contains(to) ? to : null; };
    const light = to => { if (to !== over) { if (over) over.classList.remove("drop"); over = to; if (over) over.classList.add("drop"); } word.textContent = over ? nameOf(over.dataset.region, over.dataset.side || null) : ""; };
    const begin = () => {
      ghost = el("div", "rg-ghost"); word = el("b"); const pic = el("img"); pic.alt = ""; pic.src = (cell || card).querySelector("img").src; ghost.append(pic, ...(n > 1 ? [el("small", "", n.toLocaleString())] : []), word); document.body.append(ghost);
      // As the list scrolls under a pointer that is held still, what is named stays what is under it.
      dragged = true; root.classList.add("dragging"); was = RG.placing; RG.placing = what; drawMap(); status(); timer = setInterval(() => { if (creep) { left.scrollTop += creep; light(aim(...at)); } }, 16);
    };
    // Ends the drag: on a shape or a row it is placed there, and anywhere else everything is left as it was, what waited for its place before the drag included.
    const end = to => {
      until.abort(); clearInterval(timer); if (!ghost) return; ghost.remove(); ghost = null; root.classList.remove("dragging"); if (over) over.classList.remove("drop");
      if (RG.placing !== what || !root.isConnected) return;
      if (to) return placeArmed(to.dataset.region, to.dataset.side || null);
      RG.placing = was; drawMap(); status();
    };
    const lost = () => { last.abort(); end(null); };
    const move = e => {
      if (!root.isConnected) return lost();
      at = [e.clientX, e.clientY];
      if (!ghost) {
        if (Math.hypot(e.clientX - x0, e.clientY - y0) < 6) return;
        if (touch || root.classList.contains("dragging")) return lost();
        begin();
      }
      ghost.style.transform = "translate(" + (e.clientX + 14) + "px, " + (e.clientY + 14) + "px)"; light(aim(e.clientX, e.clientY));
      const box = left.getBoundingClientRect(), inside = e.clientX >= box.left && e.clientX <= box.right; creep = !inside ? 0 : e.clientY < box.top + 40 ? -12 : e.clientY > box.bottom - 24 ? 12 : 0;
    };
    window.addEventListener("blur", lost, on);
    document.addEventListener("keydown", e => { if (e.key === "Escape" && ghost) { e.preventDefault(); e.stopPropagation(); end(null); } }, {capture: true, signal: until.signal});
    // A swipe scrolls. Only a stationary hold claims the next movement for a drag.
    if (touch) {
      const hold = setTimeout(() => {
        if (!e.target.isConnected || saving || SI.view || root.classList.contains("dragging")) return lost();
        begin(); move(e);
      }, 400);
      until.signal.addEventListener("abort", () => clearTimeout(hold));
      document.addEventListener("contextmenu", ev => {
        if ((cell || card).contains(ev.target)) ev.preventDefault();
      }, {capture: true, ...on});
      document.addEventListener("touchstart", lost, {capture: true, ...on});
      document.addEventListener("touchcancel", lost, on);
      document.addEventListener("touchmove", ev => {
        if (ev.touches.length !== 1 || !ev.cancelable) return lost();
        if (ghost) ev.preventDefault();
        move(ev.touches[0]);
      }, {passive: false, ...on});
      document.addEventListener("touchend", ev => {
        if (ghost) ev.preventDefault();
        const finger = ev.changedTouches[0];
        end(ghost && finger && finger.identifier === e.identifier && aim(finger.clientX, finger.clientY));
      }, {passive: false, ...on});
      return;
    }
    document.addEventListener("pointermove", e => {
      if (e.pointerId !== id) return;
      if (e.buttons & 1) held = true; else if (held) return lost();
      move(e);
    }, on);
    document.addEventListener("pointercancel", e => { if (e.pointerId === id) lost(); }, on);
    // A new press says the last one is over, however it ended. Where the release was never seen, some browsers hold the pointer to be down still and tell only the mouse's
    // press: the first of those is this press's own.
    let presses = 0; document.addEventListener("pointerdown", e => { if (e.pointerId === id) lost(); }, {capture: true, signal: last.signal});
    document.addEventListener("mousedown", () => { if (presses++) lost(); }, {capture: true, signal: last.signal});
    // The click that follows a drag is the drag's own end, and opens nothing.
    document.addEventListener("pointerup", e => { if (e.pointerId !== id) return; last.abort(); end(ghost && aim(e.clientX, e.clientY)); if (!dragged) return;
      const quiet = e => { e.stopPropagation(); e.preventDefault(); }; window.addEventListener("click", quiet, true); setTimeout(() => window.removeEventListener("click", quiet, true), 0); }, {signal: last.signal});
  }
  function disarm() { RG.placing = null; drawMap(); status(); }
  function armAt() { const list = groups(RG.at === RG_APART); if (!list.length) return disarm(); RG.cursor = Math.min(RG.cursor, list.length - 1);
    if (RG.cursor >= RG.shown) { RG.shown = RG.cursor + RG_STEP; drawPhotos(); } arm(list[RG.cursor].ids, null, true); }
  function skip() { RG.cursor++; if (RG.cursor >= groups(RG.at === RG_APART).length) return disarm(); armAt(); }
  async function placeArmed(id, side) {
    const p = RG.placing, n = p.ids.length; RG.placing = null;
    if (id === RG_APART) {
      if (RG.at === RG_APART) return disarm();
      const ids = p.wholeSite || p.ids;
      if (p.wholeSite && !window.confirm("Set apart all " + ids.length + " photos and clips in this site? They will leave every region and site they belong to.")) return disarm();
      await act("Set apart " + lbMany(ids.length, "item") + ".", [[ids, null, null, "apart"]]);
    } else if (id === RG_MISTAKES) {
      // Placing a site uses only its own pictures. Hiding it affects every source, including those shared with other sites.
      if (p.wholeSite && !window.confirm("Hide all " + p.wholeSite.length + " photos and clips in this site from the map? They will also disappear from any other sites they belong to. You can restore them in Mistakes.")) return disarm();
      return changeVisibility(p.wholeSite || p.ids, true);
    } else await act((p.from ? "Moved " : "Placed ") + lbMany(n, "photo") + (p.from ? " to the " : " in the ") + lower(nameOf(id, side)) + ".", p.from ? moved(p.ids, id, side, p.from) : [[p.ids, id, side, "yes"]]);
    if (root.isConnected && p.advance && RG.done && RG.at && RG.at[0] === "~") armAt();
  }
  function draw(atLeast) { controls(prepare()); drawMap(); drawPhotos(atLeast); status(); follow(); followReading(); }
  const again = async retry => { const shown = right.querySelectorAll(".br-cell").length; if (!await read(retry)) return; still(() => draw(shown)); if (SI.view) { try { await SI.view.again(SI.at); } catch (e) { say(e.message); } } await readSites(false, retry); };
  RG.again = again;
  const keys = e => {
    if (!root.isConnected) return document.removeEventListener("keydown", keys);
    if (!RG.placing || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("[role=dialog]") || ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.key === "Escape") { e.preventDefault(); disarm(); } else if ((e.key === "s" || e.key === "S") && RG.placing.advance) { e.preventDefault(); skip(); }
  };
  document.addEventListener("keydown", keys);
  if (SI.view) SI.view.unlisten(); SI.view = SI.at = SI.d = null; SI.shown = SI_CARDS;
  RG.placing = null; RG.done = null; RG.all = false; BR.picked.clear(); draw(); if (isSite(named)) await openSite(named); await readSites();
}
"""
