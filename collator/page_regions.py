"""The page's Regions tab: a figure and a list of the regions photos were taken of, and the photos of the one chosen, day
by day. The tab goes by the title of the map, where one installed package gives a map.

What places a photo is worked out by photo_regions.py each time the tab asks. The tab adds a person's answers: yes, these
were taken here; no, they were not; and where a group nobody placed was taken. Photos that look alike are compared in the
background, a few at a time, and the tab says how far that is. What a fence holds back is left out, as in Browse."""
from __future__ import annotations

from . import CollatorError, media, page_browse, photo_regions, region_maps, sources

WHY = {"yes": "placed in this region, looking at it on the page", "no": "said not to show this region, looking at it on the page",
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


def listing(ws, fenced=False) -> dict:
    state = media._state(ws)
    seen = page_browse.listing(ws, fenced, state)
    rows = {row["id"]: row for row in seen["items"]}
    for row in rows.values():
        del row["words"]
    metas = {meta["id"]: meta for meta in sources.list_sources(ws) if meta["id"] in rows}
    out = photo_regions.index(ws, metas, state)
    missing = out["looks"]["of"] - out["looks"]["compared"]
    return {**out, "items": rows, "withheld": seen["withheld"], "title": title(ws),
            "run": photo_regions.in_background(ws, missing) if missing else {"running": False}}


def looks(ws) -> dict:
    return photo_regions.progress(ws)


def place(ws, body) -> dict:
    ids, said = body.get("ids"), body.get("answer", "yes")
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
        raise CollatorError("Choose at least one photo.")
    for key in ("region", "side"):
        if body.get(key) is not None and not isinstance(body[key], str):
            raise CollatorError(f"Give the {key} as text.")
    if said not in WHY:
        raise CollatorError("Answer yes or no, or take the answer back.")
    for sid in ids:
        page_browse._known(ws, sid, body.get("fenced") is True)
    return photo_regions.answer(ws, ids, body.get("region") or "", body.get("side") or None, said, WHY[said])


CSS = """
main:has(#view .rg) { max-width: none; }
.body:has(> .rg) { overflow: hidden; padding: 0; }
.rg { display: grid; height: 100%; grid-template-columns: minmax(250px, 340px) 1fr; }
.rg-map, .rg-photos { overflow: auto; min-height: 0; min-width: 0; padding: 12px 16px 18px; }
.rg-map { border-right: 1px solid var(--ring); }
.rg-line { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; min-height: 36px; margin-top: 8px; }
.rg-kinds { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 12px; } .rg-kinds button { flex: 1; display: flex; gap: 8px; justify-content: space-between; white-space: nowrap; }
.rg-kinds button[aria-pressed=true], .rg-row > button[aria-pressed=true] { border-color: var(--brand); }
.rg-fig { display: flex; gap: 6px; justify-content: center; margin: 0 0 12px; }
.rg-fig figure { margin: 0; flex: 1; max-width: 160px; text-align: center; font-size: 12px; } .rg-fig svg { display: block; width: 100%; height: auto; overflow: visible; }
.rg-fig path { fill: var(--track); stroke: var(--edge); stroke-width: 1; stroke-linejoin: round; vector-effect: non-scaling-stroke; cursor: pointer; outline: none; }
.rg-fig path.has { fill: color-mix(in srgb, var(--brand) var(--much, 40%), var(--track)); }
.rg-fig path:is(:hover, :focus-visible) { stroke: var(--brand); stroke-width: 2; }
.rg-fig path.on { stroke: var(--ink); stroke-width: 2.5; }
.rg.placing :is(.rg-fig path, .rg-row button) { cursor: crosshair; }
.rg-row { display: flex; gap: 4px; align-items: baseline; }
.rg-row > button { border-color: transparent; border-radius: 6px; padding: 3px 8px; }
.rg-row > button:first-child { flex: 1; text-align: left; } .rg-row.none > button:first-child { color: var(--muted); }
.rg-row > button + button { font-size: 12px; border-color: var(--edge); padding: 1px 7px; }
.rg-row > small { min-width: 4ch; padding-right: 8px; text-align: right; font-variant-numeric: tabular-nums; }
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
const RG = {map: null, subject: null, at: null, side: null, checked: false, order: "old", placing: null, done: null, cursor: 0, shown: 60, again: null, timer: null};
const RG_NS = "http://www.w3.org/2000/svg", RG_LOOSE = "~loose", RG_APART = "~apart", RG_STEP = 60, RG_STRIP = 8;
const RG_BASIS = {label: "suggested", near: "by time", with: "with a photo"};
const rgDay = t => t ? new Date(+t.slice(0, 4), +t.slice(5, 7) - 1, +t.slice(8, 10)).toLocaleDateString(undefined, {weekday: "short", day: "numeric", month: "short", year: "numeric"}) : "No date";
async function regionsView(named) {
  const {top, v} = tab("regions"), root = el("div", "rg"), left = el("div", "rg-map"), right = el("div", "rg-photos"); root.append(left, right); v.append(root);
  left.append(el("p", "muted", "Reading where the photos were taken…"));
  const bar = el("div", "br-bar"), line = el("div", "rg-line"), told = el("span", "muted"); top.append(bar, line);
  let d = null, chart = null, mine = {}, under = {}, grid = null;
  const read = async () => { try { d = await api("/api/regions" + (BR.fenced ? "?fenced=1" : "")); return root.isConnected; } catch (e) { say(e.message); left.replaceChildren(); return false; } };
  if (!await read()) return;
  if (named) { RG.at = named.split(":")[0]; RG.side = named.split(":")[1] || null; }
  const button = (cls, text, label, act) => { const b = el("button", cls, text); b.type = "button"; if (label) { b.title = label; if (!text) b.setAttribute("aria-label", label); } b.onclick = act; return b; };
  const region = id => chart.regions.find(r => r.id === id);
  const nameOf = (id, side) => { const r = region(id), name = r ? r.name : id; return side ? side[0].toUpperCase() + side.slice(1) + " " + name[0].toLowerCase() + name.slice(1) : name; };
  const lower = text => text[0].toLowerCase() + text.slice(1);
  const within = id => under[id] || new Set([id]);
  const fits = (p, side) => !side || p.side === side || (p.side == null && !(p.not || []).includes(side));
  const placed = (id, side) => { const set = within(id), out = [];
    for (const [sid, c] of Object.entries(mine)) { const p = c.places.find(p => set.has(p.region) && fits(p, side) && (!RG.checked || p.basis === "said")); if (p) out.push({sid, place: p}); } return out; };
  const offered = (id, side) => { const set = within(id), out = []; if (RG.checked) return out;
    for (const [sid, c] of Object.entries(mine)) { const o = (c.offers || []).find(o => set.has(o.region) && !(side && (o.not || []).includes(side))); if (o) out.push({sid, offer: o}); } return out; };
  const groups = apart => { const list = d.groups.filter(g => g.map === RG.map && g.subject === RG.subject && g.apart === apart); return RG.order === "new" ? list.reverse() : list; };
  const total = list => list.reduce((n, g) => n + g.ids.length, 0);
  const byTime = (a, b) => (a.taken == null) - (b.taken == null) || (a.taken || "").localeCompare(b.taken || "") || a.name.localeCompare(b.name);
  function prepare() {
    if (!d.maps.some(m => m.id === RG.map)) RG.map = d.maps.length ? d.maps[0].id : null;
    chart = d.maps.find(m => m.id === RG.map) || null;
    const subjects = [...new Set(Object.values(d.photos).filter(c => c.map === RG.map).map(c => c.subject))].sort();
    if (!subjects.includes(RG.subject)) RG.subject = subjects.length ? subjects[0] : null;
    mine = {}; for (const [sid, c] of Object.entries(d.photos)) if (c.map === RG.map && c.subject === RG.subject && d.items[sid]) mine[sid] = c;
    under = {};
    if (chart) { const up = {}; chart.regions.forEach(r => { up[r.id] = r.within; });
      for (const r of chart.regions) for (let k = r.id; k != null; k = up[k]) (under[k] = under[k] || new Set()).add(r.id); }
    if (RG.at && RG.at[0] !== "~" && !(chart && region(RG.at))) { RG.at = null; RG.side = null; }
    if (RG.side && !(chart && chart.sides.includes(RG.side))) RG.side = null;
    // A package installed or removed since the page opened changes what the tab is called.
    if (d.title && d.title !== STATE.workspace.regions_title) { STATE.workspace.regions_title = d.title; const mark = document.querySelector('#tabs button[data-k="regions"]'); if (mark) mark.textContent = d.title; }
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
    tick.append(box, document.createTextNode(" Only confirmed")); tick.title = "Leave out what only a model's label, the time, or a look suggests"; bar.append(tick);
    const size = el("input"); size.type = "range"; size.min = 90; size.max = 360; size.value = BR.size; size.setAttribute("aria-label", "Thumbnail size"); size.oninput = () => { BR.size = +size.value; if (grid) grid.size(); }; bar.append(size);
    if (d.withheld || BR.fenced) bar.append(button("", BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced", "", () => { BR.fenced = !BR.fenced; regionsView(); }));
  }
  // One line under the controls, always there, so that nothing below it moves when it speaks.
  function status() {
    line.replaceChildren(); root.classList.toggle("placing", Boolean(RG.placing));
    if (RG.done) line.append(el("span", "", RG.done.text), button("", "Undo", "Take that back", undo));
    if (RG.placing) {
      const n = RG.placing.ids.length; line.append(el("strong", "", "Choose where " + (n === 1 ? "this photo was" : "these " + n + " photos were") + " taken."));
      if (RG.placing.advance) line.append(button("", "Skip", "Leave this group and go to the next (S)", skip));
      line.append(button("", "Cancel", "Stop placing (Esc)", disarm));
    }
    line.append(told);
    right.querySelectorAll(".rg-group").forEach(row => { const on = Boolean(RG.placing && RG.placing.advance) && +row.dataset.at === RG.cursor; row.classList.toggle("armed", on); if (on) row.scrollIntoView({block: "nearest"}); });
  }
  function follow() {
    clearTimeout(RG.timer); const run = d.run || {}; told.textContent = run.stopped || "";
    if (!run.running) return;
    told.textContent = "Comparing photos by their look: " + Math.max(0, d.looks.of - (run.of - run.done)).toLocaleString() + " of " + d.looks.of.toLocaleString() + "…";
    RG.timer = setTimeout(async () => { if (!root.isConnected) return;
      try { const now = await api("/api/regions/looks"); if (!root.isConnected) return; if (now.running) { d.run = now; follow(); } else await again(); } catch (e) { say(e.message); } }, 2000);
  }
  function choose(id, side) {
    if (RG.placing) return placeArmed(id, side);
    RG.at = id; RG.side = side || null; RG.shown = RG_STEP; RG.cursor = 0; BR.picked.clear(); drawMap(); drawPhotos();
  }
  function drawMap() {
    const at = left.scrollTop, was = document.activeElement, had = left.contains(was) ? [was.dataset.region, was.dataset.side, was.tagName] : null;
    left.replaceChildren();
    if (!chart) { left.append(el("p", "muted", "No photo or clip is shown here.")); return; }
    const tally = new Map(), n = (id, side) => { const k = id + "|" + (side || ""); if (!tally.has(k)) tally.set(k, placed(id, side).length); return tally.get(k); };
    const on = (id, side) => RG.at && RG.at[0] !== "~" && within(RG.at).has(id) && (!RG.side || !side || side === RG.side);
    const kinds = el("div", "rg-kinds"), bucket = (key, text, count) => { const b = button("", "", text + ": " + lbMany(count, "photo"), () => { RG.placing = null; RG.at = key; RG.side = null; RG.shown = RG_STEP; RG.cursor = 0; BR.picked.clear(); drawMap(); drawPhotos(); status(); });
      b.append(el("span", "", text), el("small", "muted", count.toLocaleString())); b.setAttribute("aria-pressed", RG.at === key); b.dataset.region = key; b.dataset.side = ""; kinds.append(b); };
    bucket(RG_LOOSE, "Not placed", total(groups(false)));
    const apart = total(groups(true)); if (chart.apart.length || apart) bucket(RG_APART, (chart.apart.map(a => a.name).join(", ") || "Set apart") + ", no region", apart);
    left.append(kinds);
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
    left.append(list); left.scrollTop = at;
    if (had) { const to = [...left.querySelectorAll("[data-region]")].find(x => x.dataset.region === had[0] && x.dataset.side === had[1] && x.tagName === had[2]); if (to) to.focus({preventScroll: true}); }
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
  async function undo() {
    const back = RG.done; RG.done = null; RG.placing = null; say("");
    try { for (const step of back.steps) await send(step.ids, step.region, step.side, step.answer); } catch (e) { say(e.message); }
    await again();
  }
  // A photo moved to another region is said not to show the one it leaves, unless the new one lies within it and on its side. The no goes first: a no said after the
  // yes would take the new place with it, where the old region lies within the new one.
  const moved = (ids, id, side, from) => [...byPlace(ids, from).filter(([, old, was]) => !within(old).has(id) || (was && side && was !== side)).map(([some, old, was]) => [some, old, was, "no"]),
    [ids, id, side, "yes"]];
  function drawPhotos(atLeast) {
    right.replaceChildren(); grid = null;
    if (!chart) return;
    if (RG.at && RG.at[0] === "~") return drawGroups();
    if (!RG.at) {
      const c = chart.by_subject[RG.subject] || {}, lines = [(c.photos || 0).toLocaleString() + " photos and clips of " + (RG.subject || "this subject") + ".",
        (c.placed || 0).toLocaleString() + " placed in a region" + (c.said ? ", " + c.said.toLocaleString() + " of them by a person" : "") + ".",
        (c.loose || 0).toLocaleString() + " not placed" + (c.offered ? ", " + c.offered.toLocaleString() + " of them offered a region by their look" : "") + ".",
        ...(c.apart ? [c.apart.toLocaleString() + " set apart: " + chart.apart.map(a => a.name.toLowerCase()).join(", ") + "."] : []),
        ...(d.looks.closed ? ["Closed to reading on this computer by a fence, so not compared by look: " + lbMany(d.looks.closed, "photo") + "."] : [])];
      right.append(el("p", "", chart.figure.length ? "Choose a region on the figure or in the list to see its photos over time." : "Choose a region in the list to see its photos over time."));
      lines.forEach(x => right.append(el("p", "muted", x))); return;
    }
    const rows = placed(RG.at, RG.side), maybe = offered(RG.at, RG.side), r = region(RG.at), head = el("div", "rg-title"), nav = el("div", "rg-acts"), acts = el("div", "rg-acts");
    const days = new Set(rows.map(x => brDay(d.items[x.sid].taken)).filter(Boolean)), dated = rows.map(x => d.items[x.sid].taken).filter(Boolean).sort();
    head.append(el("h2", "", nameOf(RG.at, RG.side)), el("span", "muted", lbMany(rows.length, "photo") + (days.size ? " on " + lbMany(days.size, "day") : "")
      + (dated.length > 1 && days.size > 1 ? " · " + dated[0].slice(0, 10) + " to " + dated[dated.length - 1].slice(0, 10) : "") + " · " + rows.filter(x => x.place.basis === "said").length + " confirmed"));
    if (r.within != null) nav.append(button("", "in " + nameOf(r.within), "Show " + nameOf(r.within), () => choose(r.within, null)));
    if (r.sided) { const seg = el("span", "lb-seg"); for (const [side, text] of [[null, "Both sides"], ...chart.sides.map(s => [s, s[0].toUpperCase() + s.slice(1) + " (" + placed(RG.at, s).length + ")"])]) {
      const b = button("", text, "", () => choose(RG.at, side)); b.setAttribute("aria-pressed", RG.side === side); seg.append(b); } nav.append(seg); }
    // A badge names what a yes would confirm, where the view does not already say it: a region within this one, and a side.
    const note = p => { const side = p.side && p.side !== RG.side ? p.side : null;
      return [p.region !== RG.at ? nameOf(p.region, side) : side ? side[0].toUpperCase() + side.slice(1) : "", RG_BASIS[p.basis] || ""].filter(Boolean).join(" · "); };
    const shown = rows.map(x => ({...d.items[x.sid], note: note(x.place)})).sort(byTime), alike = maybe.map(x => ({...d.items[x.sid], note: "looks alike"})).sort(byTime);
    if (RG.order === "new") shown.reverse();
    const parts = []; for (const row of shown) { const day = brDay(row.taken); if (!parts.length || parts[parts.length - 1].day !== day) parts.push({day, rows: []}); parts[parts.length - 1].rows.push(row); }
    parts.forEach(p => { p.title = rgDay(p.rows[0].taken) + " · " + lbMany(p.rows.length, "photo"); });
    if (alike.length) parts.push({title: "May also be here, by their look · " + lbMany(alike.length, "photo"), rows: alike});
    const all = [...shown, ...alike], here = nameOf(RG.at, RG.side);
    const stands = sid => { const p = mine[sid].places.find(p => within(RG.at).has(p.region) && fits(p, RG.side)); return p ? [p.region, p.side || RG.side] : null; };
    const picks = () => {
      acts.replaceChildren(); const ids = all.filter(x => BR.picked.has(x.id)).map(x => x.id), n = ids.length;
      if (!n) { if (all.length) acts.append(button("", "Pick all", "Pick every photo shown here", () => { all.forEach(x => BR.picked.add(x.id)); grid.repick(); }), el("span", "muted", "Command-click a photo to pick it.")); return; }
      acts.append(el("span", "", lbMany(n, "photo") + " picked:"),
        button("btn", "Yes, here", "They were taken of this region", () => act("Confirmed " + lbMany(n, "photo") + " in the " + lower(here) + ".", byPlace(ids, sid => stands(sid) || [RG.at, RG.side]).map(step => [...step, "yes"]))),
        button("", "Not here", "They were not taken of this region", () => act(lbMany(n, "photo") + " taken out of the " + lower(here) + ".", [[ids, RG.at, RG.side, "no"]])),
        button("", "Elsewhere…", "Choose the region they were taken of", () => arm(ids, sid => stands(sid) || [RG.at, RG.side], false)),
        ...(n === 2 ? [button("", "Compare two", "See the two side by side", () => brOpen(all.filter(x => BR.picked.has(x.id)), 0, true))] : []),
        button("", "Pick none", "", () => { BR.picked.clear(); grid.repick(); }));
    };
    right.append(head, nav, acts);
    if (!all.length) { right.append(el("p", "muted", RG.checked ? "No photo is confirmed here yet." : "No photo is placed here yet. Photos nobody placed are under Not placed.")); return; }
    grid = brGrid(right, right, picks); grid.draw(parts, atLeast || 0, all); picks();
  }
  function drawGroups() {
    const apart = RG.at === RG_APART, list = groups(apart), head = el("div", "rg-title");
    head.append(el("h2", "", apart ? (chart.apart.map(a => a.name).join(", ") || "Set apart") + ", no region" : "Not placed"),
      el("span", "muted", lbMany(total(list), "photo") + " in " + lbMany(list.length, "group") + ". " + (apart ? "Say where a group came from, if you know." : "Photos taken together are one group: one answer places them all.")));
    right.append(head);
    if (!list.length) { right.append(el("p", "muted", apart ? "Nothing set apart waits for a region." : "Every photo that shows a region is placed.")); return; }
    list.slice(0, RG.shown).forEach((g, at) => {
      const row = el("div", "rg-group"), strip = el("div", "rg-strip"), acts = el("div", "rg-acts"), rows = g.ids.map(x => d.items[x]);
      rows.slice(0, RG_STRIP).forEach((x, k) => { const c = el("button", "br-cell"), img = el("img"); c.type = "button"; c.title = x.name; img.loading = "lazy"; img.alt = x.name; img.src = brUrl("thumb", x.id); c.append(img);
        if (x.kind === "video") c.append(el("small", "", "▶ " + brTime(x.ms))); c.onclick = () => brOpen(rows, k); strip.append(c); });
      if (rows.length > RG_STRIP) strip.append(button("", "+" + (rows.length - RG_STRIP), "See all " + rows.length, () => brOpen(rows, RG_STRIP)));
      acts.append(el("span", "", (rows[0].taken ? rows[0].taken.replace("T", " ").slice(0, 16) : "No date") + " · " + lbMany(rows.length, "photo")));
      if (g.offer) acts.append(el("span", "muted", "looks like"), button("btn", nameOf(g.offer.region), "Place this group in the " + lower(nameOf(g.offer.region)),
        () => { RG.placing = null; act("Placed " + lbMany(g.ids.length, "photo") + " in the " + lower(nameOf(g.offer.region)) + ".", [[g.ids, g.offer.region, null, "yes"]]); }));
      acts.append(button("", "Place…", "Choose where this group was taken", () => { RG.cursor = at; arm(g.ids, null, true); }));
      row.dataset.at = at; row.append(strip, acts); right.append(row);
    });
    if (list.length > RG.shown) right.append(button("", "Show more (" + (list.length - RG.shown).toLocaleString() + ")", "", () => { const at = right.scrollTop; RG.shown += RG_STEP; drawPhotos(); right.scrollTop = at; status(); }));
  }
  function arm(ids, from, advance) { RG.placing = {ids, from, advance}; drawMap(); status(); }
  function disarm() { RG.placing = null; drawMap(); status(); }
  function armAt() { const list = groups(RG.at === RG_APART); if (!list.length) return disarm(); RG.cursor = Math.min(RG.cursor, list.length - 1);
    if (RG.cursor >= RG.shown) { RG.shown = RG.cursor + RG_STEP; drawPhotos(); } arm(list[RG.cursor].ids, null, true); }
  function skip() { RG.cursor++; if (RG.cursor >= groups(RG.at === RG_APART).length) return disarm(); armAt(); }
  async function placeArmed(id, side) {
    const p = RG.placing, n = p.ids.length; RG.placing = null;
    await act((p.from ? "Moved " : "Placed ") + lbMany(n, "photo") + (p.from ? " to the " : " in the ") + lower(nameOf(id, side)) + ".", p.from ? moved(p.ids, id, side, p.from) : [[p.ids, id, side, "yes"]]);
    if (root.isConnected && p.advance && RG.done && RG.at && RG.at[0] === "~") armAt();
  }
  function draw(atLeast) { controls(prepare()); drawMap(); drawPhotos(atLeast); status(); follow(); }
  const again = async () => { const at = [left.scrollTop, right.scrollTop], shown = right.querySelectorAll(".br-cell").length; if (!await read()) return; draw(shown); [left.scrollTop, right.scrollTop] = at; };
  RG.again = again;
  const keys = e => {
    if (!root.isConnected) return document.removeEventListener("keydown", keys);
    if (!RG.placing || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("[role=dialog]") || ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.key === "Escape") { e.preventDefault(); disarm(); } else if ((e.key === "s" || e.key === "S") && RG.placing.advance) { e.preventDefault(); skip(); }
  };
  document.addEventListener("keydown", keys);
  RG.placing = null; RG.done = null; BR.picked.clear(); draw();
}
"""
