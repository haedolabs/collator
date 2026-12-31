"""The page's Matches tab: a photo beside the microscope images taken near it, and one question, whether they go together.

Which photo is offered first is a lead from the times alone (photo_pairs.py). Only the person's answer is recorded, and it
can be taken back. What a fence holds back is left out, as in Browse."""
from __future__ import annotations

from . import CollatorError, media, page_browse, photo_pairs


def listing(ws, within=photo_pairs.WITHIN, fenced=False) -> dict:
    state = media._state(ws)
    seen = page_browse.listing(ws, fenced, state)
    rows = {row["id"]: row for row in seen["items"]}
    out = photo_pairs.suggest(ws, within, state, rows)
    placed = [{**row, "images": [sid for sid in row["images"] if sid in rows]} for row in photo_pairs.matched(state) if row["photo"] in rows]
    out["matched"] = [row for row in placed if row["images"]]
    used = {sid for g in out["groups"] for sid in [*g["images"], *(p["id"] for p in g["photos"])]}
    used |= {sid for row in out["matched"] for sid in [row["photo"], *row["images"]]}
    for sid in used:
        rows[sid].pop("words", None)
    photos = {p["id"] for g in out["groups"] for p in g["photos"]}
    names = {}
    for sid in rows:
        names.setdefault(rows[sid]["subject"], set()).update(photo_pairs.details(state, sid))
    return {**out, "withheld": seen["withheld"], "items": {sid: rows[sid] for sid in used},
            "spots": {sid: spots for sid in photos if (spots := photo_pairs.details(state, sid))},
            "names": {subject: sorted(there) for subject, there in names.items() if there}}


def answer(ws, body) -> dict:
    lists = {}
    for key in ("images", "photos", "left_out"):
        value = body.get(key) or []
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            raise CollatorError("Say which images and which photo.")
        for sid in value:
            page_browse._known(ws, sid, body.get("fenced") is True)
        lists[key] = value
    said, name = body.get("answer"), body.get("name")
    if name is not None and not isinstance(name, str):
        raise CollatorError("Give the spot's name as text.")
    why = {"yes": "said to go together, looking at both on the page", "no": "said not to go together, looking at both on the page"}
    return photo_pairs.answer(ws, lists["images"], lists["photos"], said, why.get(said, "answer taken back on the page"),
                              left_out=lists["left_out"], name=name or None, box=body.get("box"))


CSS = """
main:has(#view :is(.ma, .ma-list)) { max-width: none; }
.body:has(> .ma) { overflow: hidden; padding: 0; }
.ma { display: grid; height: 100%; grid-template-columns: 1fr 1fr; grid-template-rows: auto minmax(0, 1fr) auto; }
.ma > * { min-width: 0; min-height: 0; } .ma > :nth-child(odd) { border-right: 1px solid var(--ring); }
.ma-what { padding: 8px 16px; overflow-wrap: anywhere; }
.ma .br-stage { height: 100%; }
.ma-strip { display: flex; gap: 8px; overflow-x: auto; padding: 8px 16px; }
.ma-strip button { flex: none; width: 92px; padding: 3px; font-size: 12px; } .ma-strip img { width: 100%; height: 62px; object-fit: cover; display: block; border-radius: 3px; margin-bottom: 3px; }
.ma-strip button.out img { opacity: .25; } .ma-strip button.out { text-decoration: line-through; }
.ma-ask { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 8px; } .ma-ask strong { font-size: 16px; }
.ma-ask input { width: 220px; }
.br-box i { position: absolute; left: 0; top: 100%; padding: 0 calc(3 * var(--px, 1.5px)); font-size: calc(8 * var(--px, 1.5px)); font-style: normal; color: #fff; background: rgba(0,0,0,.65); white-space: nowrap; transform-origin: 0 0; }
.ma-list { overflow: auto; height: 100%; padding: 12px 20px 18px; }
.ma-pair { display: grid; grid-template-columns: 110px minmax(150px, 240px) 1fr; gap: 12px; align-items: center; padding: 10px 0; border-top: 1px solid var(--grid); } .ma-pair:first-child { border-top: 0; }
.ma-pair .br-cell { width: 110px; } .ma-told { overflow-wrap: anywhere; } .ma-told button { margin-top: 4px; } .ma-shots { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
@media (max-width: 760px) { .ma-pair { grid-template-columns: 110px 1fr; } .ma-shots { grid-column: 1 / -1; } .ma-shots .br-cell { width: 80px; } .body:has(> .ma) { overflow: auto; } .ma { height: auto; grid-template-columns: minmax(0, 1fr); grid-template-rows: auto 260px auto auto 260px auto; } .ma > :nth-child(odd) { border-right: 0; }
  .ma > :nth-child(1) { order: 1; } .ma > :nth-child(3) { order: 2; } .ma > :nth-child(5) { order: 3; } .ma > :nth-child(2) { order: 4; } .ma > :nth-child(4) { order: 5; } .ma > :nth-child(6) { order: 6; } }
"""

JS = r"""
// Matches: a photo on the left, the microscope images of one sitting on the right, and whether they go together.
const MA = {within: 60, list: false, at: 0, skipped: new Set(), last: null};
const maKey = g => g.images.join();
const maApart = s => { const n = Math.abs(s); return n < 90 ? n + " s" : n < 5400 ? Math.round(n / 60) + " min" : (n / 3600).toFixed(1) + " h"; };
const maWhen = t => t ? t.replace("T", " ").slice(0, 16) : "no date";
async function matchesView() {
  const {top, v} = tab("matches"), bar = el("div", "br-bar"), ask = el("div", "ma-ask"); top.append(bar, ask); v.append(el("p", "muted", "Comparing the times…"));
  let d = null, keys = {};
  const read = async () => { try { d = await api("/api/matches?within=" + MA.within + (BR.fenced ? "&fenced=1" : "")); return top.isConnected; } catch (e) { say(e.message); v.replaceChildren(); return false; } };
  const button = (text, label, act, cls = "") => { const b = el("button", cls, text); b.type = "button"; b.title = label; b.onclick = act; return b; };
  const send = async body => { say(""); ask.querySelectorAll("button").forEach(b => { b.disabled = true; });
    try { await post("/api/matches/answer", {...body, fenced: BR.fenced}); return true; } catch (e) { say(e.message); ask.querySelectorAll("button").forEach(b => { b.disabled = false; }); return false; } };
  const back = async body => { if (await send({images: body.images, photos: body.photos, answer: null})) { MA.last = null; if (await read()) { MA.skipped.clear(); MA.at = Math.max(0, d.groups.findIndex(g => g.images.includes(body.images[0]))); draw(); } } };
  const thumb = (id, text, act) => { const b = button("", d.items[id].name, act), img = el("img"); img.alt = d.items[id].name; img.loading = "lazy"; img.src = brUrl("thumb", id); b.append(img, el("span", "", text)); return b; };
  const draw = () => {
    const c = d.counts, waits = d.groups.filter(g => !MA.skipped.has(maKey(g)));
    bar.replaceChildren(); ask.replaceChildren(); v.replaceChildren(); keys = {};
    const tabs = el("div", "lb-view"); for (const [on, text] of [[false, "To answer (" + d.groups.length.toLocaleString() + ")"], [true, "Matched (" + d.matched.length.toLocaleString() + ")"]]) {
      const b = button(text, "", () => { MA.list = on; draw(); }); b.setAttribute("aria-pressed", String(MA.list === on)); tabs.append(b); }
    const within = el("select"); within.setAttribute("aria-label", "Longest time between the two"); for (const [n, text] of [[15, "Within 15 minutes"], [60, "Within 1 hour"], [180, "Within 3 hours"], [1440, "Within a day"]]) { const o = el("option", "", text); o.value = n; within.append(o); }
    within.value = MA.within; within.onchange = async () => { MA.within = +within.value; if (await read()) draw(); };
    bar.append(tabs, within);
    if (MA.last) bar.append(button("Take back the last answer", "Ask about it again", () => back(MA.last)));
    if (d.withheld || BR.fenced) bar.append(button(BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced", "", async () => { BR.fenced = !BR.fenced; if (await read()) draw(); }));
    if (MA.list) return matched();
    if (!waits.length) {
      const p = el("div", "ma-list"); v.append(p);
      p.append(el("p", "", d.groups.length ? "You have skipped the rest for now." : !c.images || !c.photos ? "Nothing to compare yet." : "No close-up image is waiting for an answer."));
      if (d.groups.length) p.append(button("Show the skipped ones", "", () => { MA.skipped.clear(); MA.at = 0; draw(); }));
      if (!c.images || !c.photos) p.append(el("p", "muted", "Collator compares photos registered with --modality photo with close-up images registered with --modality microscope, or with an add-on's own names for them. There are " + (c.photos || 0) + " of the first and " + (c.images || 0) + " of the second here."));
      const left = [[c.alone, "with no photo taken " + within.selectedOptions[0].textContent.toLowerCase()], [c.refused, "that you said go with none of the photos near them"]].filter(x => x[0]);
      left.forEach(([n, text]) => p.append(el("p", "muted", lbMany(n, "close-up image") + " " + text + ".")));
      if (c.untimed) p.append(el("p", "muted", lbMany(c.untimed, "picture") + " with no time of day, so not compared."));
      return;
    }
    MA.at = Math.min(MA.at, waits.length - 1); one(waits[MA.at]);
  };
  const one = g => {  // one sitting, and the photo it may go with
    const out = new Set(), root = el("div", "ma"), what = [el("div", "ma-what"), el("div", "ma-what")], strips = [el("div", "ma-strip"), el("div", "ma-strip")], holds = [el("div"), el("div")];
    root.append(what[0], what[1], holds[0], holds[1], strips[0], strips[1]); v.append(root);
    let photo = 0, image = 0, left = null, spot = null;
    const name = el("input"), known = el("datalist"); known.id = "ma-names"; name.type = "text"; name.setAttribute("list", known.id); name.placeholder = "Name the spot"; name.setAttribute("aria-label", "Name of the spot"); name.maxLength = 120;
    (d.names[g.subject] || []).forEach(x => { const o = el("option"); o.value = x; known.append(o); });
    const kept = () => g.images.filter(x => !out.has(x));
    const stage = (hold, id) => { const s = brStage(d.items[id]); hold.replaceChildren(s.stage); s.fit(); new ResizeObserver((_, watch) => { if (!s.stage.isConnected) watch.disconnect(); else if (s.fitted) s.fit(); }).observe(hold); return s; };
    const question = () => {
      const n = kept().length, p = g.photos[photo], word = (...ids) => brWords(ids.map(x => d.items[x])), these = word(...(n ? kept() : g.images)), yes = button(n === g.images.length ? "Yes" : "Yes, " + (n === 1 ? "this one" : "these " + n), "They go with this photo (Y)", async () => {
        if (left.box && !name.value.trim()) { say("Name the spot you marked, or clear it."); return name.focus(); }
        const body = {images: kept(), photos: [p.id], left_out: [...out], answer: "yes"}; if (spot) body.name = spot; else if (left.box) Object.assign(body, {name: name.value, box: left.box});
        if (await send(body)) { MA.last = {images: g.images, photos: [p.id]}; if (await read()) draw(); } }, "btn");
      yes.disabled = !n;
      const no = async photos => { if (await send({images: g.images, photos, answer: "no"})) { MA.last = {images: g.images, photos}; if (await read()) { const i = d.groups.filter(x => !MA.skipped.has(maKey(x))).findIndex(x => maKey(x) === maKey(g)); if (i >= 0) MA.at = i; draw(); } } };
      const refuse = button("No", "They do not go with this photo: the next one is offered (N)", () => no([p.id]));
      const skip = button("Skip", "Ask later (S)", () => { MA.skipped.add(maKey(g)); draw(); });
      const mark = button(left.box || spot ? "Clear the spot" : "Mark the spot", "Say where on the photo they were taken from (M)", () => {
        if (left.marking || left.box || spot) { spot = null; left.unmark(); name.value = ""; return question(); }
        left.mark(() => { question(); name.focus(); }); mark.textContent = "Drag on the photo…"; mark.setAttribute("aria-pressed", "true"); });
      ask.replaceChildren(el("strong", "", "Do" + (n === 1 ? "es this " + these + " image" : " these " + n + " " + these + " images") + " match this photo?"), yes, refuse);
      if (g.photos.length > 1) ask.append(button("None of these " + g.photos.length + " photos", "They go with none of the photos near them", () => no(g.photos.map(x => x.id))));
      ask.append(skip, mark);
      if (spot) ask.append(el("span", "", "at “" + spot + "”")); else if (left.box) ask.append(name, known);
      keys = {y: yes, n: refuse, s: skip, m: mark};
      what[0].replaceChildren(el("strong", "", "Photo"), el("span", "muted", " · " + maWhen(d.items[p.id].taken) + " · " + (p.before_s >= 0 ? maApart(p.before_s) + " before the first " + word(g.images[0]) + " image" : maApart(p.before_s) + " after the last " + word(g.images.at(-1)) + " image")));
      const id = g.images[image], drop = button(out.has(id) ? "Put it back" : "Leave this one out", "Say it does not go with this photo (X)", () => { if (!out.delete(id)) out.add(id); images(); question(); });
      what[1].replaceChildren(el("strong", "", brCap(word(id))), el("span", "muted", " · " + maWhen(d.items[id].taken) + " · " + (image + 1) + " of " + g.images.length + " "));
      if (g.images.length > 1) { what[1].append(drop); keys.x = drop; }
    };
    const photos = () => strips[0].replaceChildren(...g.photos.map((p, i) => { const b = thumb(p.id, maApart(p.before_s) + (p.before_s >= 0 ? " before" : " after"), () => toPhoto(i)); b.setAttribute("aria-pressed", String(i === photo)); return b; }));
    const images = () => strips[1].replaceChildren(...g.images.map((id, i) => { const b = thumb(id, (d.items[id].taken || "").slice(11, 16), () => toImage(i)); b.setAttribute("aria-pressed", String(i === image)); b.classList.toggle("out", out.has(id)); return b; }));
    const shown = strip => { const b = strip.querySelector('[aria-pressed="true"]'); if (b) strip.scrollLeft += b.getBoundingClientRect().left - strip.getBoundingClientRect().left - (strip.clientWidth - b.offsetWidth) / 2; };
    const toPhoto = i => { photo = (i + g.photos.length) % g.photos.length; spot = null; name.value = ""; left = stage(holds[0], g.photos[photo].id);
      for (const [id, box] of Object.entries(d.spots[g.photos[photo].id] || {})) { const b = el("div", "br-box"); brBox(b, box); b.append(el("i", "", id)); left.pan.append(b); }
      photos(); shown(strips[0]); question();
      for (const id of Object.keys(d.spots[g.photos[photo].id] || {})) what[0].append(button("At “" + id + "”", "They go with the spot named " + id, () => { left.unmark(); spot = id; question(); })); };
    const toImage = i => { image = (i + g.images.length) % g.images.length; stage(holds[1], g.images[image]); images(); shown(strips[1]); question(); };
    left = stage(holds[0], g.photos[0].id); toImage(0); toPhoto(0);
    one.move = (side, n) => side ? toImage(image + n) : toPhoto(photo + n); one.clear = () => { if (!left.marking && !left.box && !spot) return false; keys.m.click(); return true; };
  };
  const matched = () => {
    const root = el("div", "ma-list"); v.append(root);
    if (!d.matched.length) root.append(el("p", "muted", "Nothing has been matched yet."));
    for (const m of d.matched) {
      const row = el("div", "ma-pair"), shots = el("div", "ma-shots"), told = el("div", "ma-told"), p = d.items[m.photo], cell = (id, rows, at) => { const c = button("", d.items[id].name, () => brOpen(rows, at), "br-cell"), img = el("img"); img.alt = d.items[id].name; img.loading = "lazy"; img.src = brUrl("thumb", id); c.append(img); return c; };
      told.append(el("div", "", p.name), el("div", "muted", maWhen(p.taken) + " · " + lbMany(m.images.length, brWords(m.images.map(id => d.items[id])) + " image") + (m.detail_ids.length ? " · at “" + m.detail_ids.join("”, “") + "”" : "")), button("Take back", "Ask about these again", () => back({images: m.images, photos: [m.photo]})));
      const all = [m.photo, ...m.images].map(id => d.items[id]); shots.append(...m.images.slice(0, 12).map((id, i) => cell(id, all, i + 1))); row.append(cell(m.photo, all, 0), told, shots); if (m.images.length > 12) shots.append(el("span", "muted", "and " + (m.images.length - 12) + " more"));
      root.append(row);
    }
  };
  document.addEventListener("keydown", function press(e) {
    if (!top.isConnected) return document.removeEventListener("keydown", press);
    if (MA.list || e.metaKey || e.ctrlKey || e.altKey || document.querySelector(".br-view") || !v.querySelector(".ma")) return;
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") { if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); keys.y.click(); } if (e.key === "Escape") e.target.blur(); return; }
    const go = {ArrowLeft: [1, -1], ArrowRight: [1, 1], ArrowUp: [0, -1], ArrowDown: [0, 1]}[e.key];
    if (go) { e.preventDefault(); one.move(...go); } else if (e.key === "Escape") one.clear(); else if (keys[e.key.toLowerCase()]) { e.preventDefault(); keys[e.key.toLowerCase()].click(); }
  });
  if (await read()) draw();
}
"""
