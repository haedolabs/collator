"""The page's Labels tab: every label on the photos and clips as a list or a cloud, the photos grouped by those chosen, and
names changed. The viewer adds labels, confirms them, and sets them aside. What a fence holds back is left out, as in Browse."""
from __future__ import annotations

from . import CollatorError, media, page_browse, photo_labels


def listing(ws, field="label", fenced=False) -> dict:
    state = media._state(ws)
    shown = page_browse.listing(ws, fenced, state)
    for row in shown["items"]:
        del row["words"]
    return {**shown, **photo_labels.vocabulary(ws, field, [row["id"] for row in shown["items"]], state)}


def _text(body, key):
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise CollatorError(f"Give the {key} as text.")
    return value


def rename(ws, body) -> dict:
    labels = body.get("labels")
    if not isinstance(labels, list) or not labels or not all(isinstance(x, str) for x in labels):
        raise CollatorError("Choose at least one label to rename.")
    name = _text(body, "name")
    why = "given back the recorded words, on the page" if name is None else "renamed on the page"
    return photo_labels.rename(ws, _text(body, "field") or "label", labels, name, why, combine=body.get("combine") is True)


def add(ws, body) -> dict:
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        raise CollatorError("Choose at least one photo to label.")
    for sid in ids:
        page_browse._known(ws, sid, body.get("fenced") is True)
    at = body.get("time_ms")
    if at is not None and type(at) not in (int, float):
        raise CollatorError("Give the moment of a clip in milliseconds.")
    return photo_labels.add(ws, ids, _text(body, "label") or "", "labeled while looking at it on the page",
                            region=(_text(body, "region") or "").strip() or None, box=body.get("box"), time_ms=at)


def settle(ws, body) -> dict:
    observation, decision = _text(body, "id") or "", _text(body, "decision")
    page_browse._known(ws, observation.partition("#")[0], body.get("fenced") is True)
    why = "set aside while looking at it on the page" if decision == "rejected" else "confirmed while looking at it on the page"
    return photo_labels.settle(ws, observation, decision, why, label=_text(body, "label"))


CSS = """
main:has(#view .lb) { max-width: none; }
.body:has(> .lb) { overflow: hidden; padding: 0; }
.lb { display: grid; height: 100%; }
.lb.split { grid-template-columns: minmax(240px, 30%) 1fr; }
.lb-words, .lb-photos { overflow: auto; min-height: 0; min-width: 0; padding: 12px 20px 18px; }
.lb.split .lb-words { border-right: 1px solid var(--ring); }
.lb:not(.split) .lb-photos { display: none; }
.lb-row { display: flex; align-items: center; gap: 8px; padding: 3px 0; border-top: 1px solid var(--grid); } .lb-row:first-child { border-top: 0; }
.lb:not(.split) .lb-row { max-width: 760px; margin: 0 auto; }
.lb-row > .lb-name { flex: 1; min-width: 0; text-align: left; border-color: transparent; overflow-wrap: anywhere; }
.lb-row > button:not(.lb-name) { border-color: transparent; color: var(--muted); } .lb-row > button:not(.lb-name):is(:hover, :focus-visible) { border-color: var(--edge); color: var(--ink); }
.lb-row small { white-space: nowrap; font-variant-numeric: tabular-nums; }
.lb-cloud { display: flex; flex-wrap: wrap; gap: 2px 10px; align-items: baseline; justify-content: center; max-width: 1100px; margin: 0 auto; }
.lb-cloud button { border-color: transparent; padding: 0 6px; line-height: 1.25; overflow-wrap: anywhere; }
.lb-found { margin: 0 0 10px; }
.lb-none { font-style: italic; }
.lb-chosen, .lb-form { display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: center; margin-top: 8px; } .lb-chosen:empty, .lb-form:empty { display: none; }
.lb-chip { display: inline-flex; align-items: center; border: 1px solid var(--brand); border-radius: 6px; overflow: hidden; }
.lb-chip > span { padding: 2px 2px 2px 8px; font-size: 13px; overflow-wrap: anywhere; } .lb-chip > button { border: 0; padding: 2px 7px; }
.lb-seg { display: inline-flex; } .lb-seg button + button { margin-left: -1px; }
.lb-in { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; } .lb-in input { min-width: 0; flex: 1 1 130px; width: auto; }
.br-label { border-top: 1px solid var(--grid); padding: 6px 0; } .br-label .row { margin: 4px 0 0; gap: 6px; } .br-label button { padding: 1px 8px; font-size: 12px; }
.br-label a { color: var(--brand-text); }
.br-stage.marking { cursor: crosshair; } .br-box.new { border-style: dashed; }
@media (max-width: 760px) { .lb.split { grid-template-columns: 1fr; grid-template-rows: 35% 1fr; } .lb.split .lb-words { border-right: 0; border-bottom: 1px solid var(--ring); } }
"""

JS = r"""
// Labels: what the photos are said to show, as a list or a cloud, and the photos of those chosen, label by label.
const LB = {by: "label", q: "", view: "list", order: "most", checked: false, all: false, chosen: new Set(), again: null};
const LB_CLOUD = 200, LB_FEW = 12, LB_LIST = 300, LB_NONE = "\u0000";  // a label has no control characters, so this stands for having none
const lbWord = x => x.trim().split(/\s+/).join(" ").toLowerCase();
const lbField = name => name === "label" ? "Labels" : name === "region" ? "Regions" : name[0].toUpperCase() + name.slice(1).replaceAll("_", " ");
const lbMany = (n, one) => n.toLocaleString() + " " + one + (n === 1 ? "" : "s");
// The names offered while typing, read again after each change.
const LB_KNOWN = {};
function lbKnown(field, again) {
  const id = "lb-known-" + field; let list = $(id); if (!list) { list = el("datalist"); list.id = id; document.body.append(list); }
  const fenced = BR.fenced, previous = LB_KNOWN[field];
  if (!previous || previous.fenced !== fenced) list.replaceChildren();
  else if (!again) return id;
  const request = LB_KNOWN[field] = {fenced};
  const forget = () => { if (LB_KNOWN[field] === request) delete LB_KNOWN[field]; };
  api("/api/labels?by=" + field + (fenced ? "&fenced=1" : "")).then(d => {
    if (LB_KNOWN[field] !== request || BR.fenced !== fenced) return forget();
    list.replaceChildren(...d.labels.slice(0, 1000).map(r => { const o = el("option"); o.value = r.name; return o; }));
  }).catch(forget);
  return id;
}
function lbAdder(act, where) {  // a small form: the label, where it is if that is asked, and Add
  const form = el("form", "lb-in"), name = el("input"), add = el("button", "btn", "Add"); let region = null;
  name.type = "text"; name.required = true; name.maxLength = 120; name.placeholder = "Add a label"; name.setAttribute("aria-label", "New label"); name.setAttribute("list", lbKnown("label"));
  form.append(name);
  if (where) { region = el("input"); region.type = "text"; region.maxLength = 120; region.placeholder = "Where, if you like"; region.setAttribute("aria-label", "Region of the new label"); region.setAttribute("list", lbKnown("region")); form.append(region); }
  form.append(add);
  form.onsubmit = async e => { e.preventDefault(); if (add.disabled || !name.value.trim()) return; add.disabled = true; say("");
    try { await act(name.value, region ? region.value : ""); name.value = ""; lbKnown("label", true); lbKnown("region", true); } catch (err) { say(err.message); } finally { add.disabled = false; } };
  return form;
}
async function labelsView(named) {
  if (named) Object.assign(LB, {by: "label", chosen: new Set([lbWord(named)]), q: ""});
  const {top, v} = tab("labels"), root = el("div", "lb"), words = el("div", "lb-words"), photos = el("div", "lb-photos"); root.append(words, photos); v.append(root);
  words.append(el("p", "muted", "Reading the labels…"));
  let d = null;
  const read = async () => { try { d = await api("/api/labels?by=" + encodeURIComponent(LB.by) + (BR.fenced ? "&fenced=1" : "")); return root.isConnected; } catch (e) { say(e.message); words.replaceChildren(); return false; } };
  if (!await read()) return;
  const bar = el("div", "br-bar"), chosen = el("div", "lb-chosen"), form = el("div", "lb-form"); top.append(bar, chosen, form);
  const grid = brGrid(photos);
  const on = r => LB.checked ? r.checked : r.photos;
  const rows = () => [...d.labels, ...(d.without.length ? [{none: true, name: "No " + (LB.by === "label" ? "label" : lbField(LB.by).toLowerCase()) + " yet", photos: d.without, checked: d.without, renamed: []}] : [])].filter(r => on(r).length);
  const id = r => r.none ? LB_NONE : lbWord(r.name);
  const picked = () => { const have = new Map(rows().map(r => [id(r), r])); return [...LB.chosen].map(x => have.get(x)).filter(Boolean); };
  const fixed = () => (d.fields.find(f => f.name === LB.by) || {}).fixed;
  const toggle = r => { if (!LB.chosen.delete(id(r))) LB.chosen.add(id(r)); form.replaceChildren(); draw(); };
  const button = (cls, text, label, act) => { const b = el("button", cls, text); b.type = "button"; if (label) { b.title = label; b.setAttribute("aria-label", label); } b.onclick = act; return b; };
  const changed = async () => { lbKnown("label", true); lbKnown("region", true); if (await read()) draw(); };
  const again = async () => { const at = [words.scrollTop, photos.scrollTop], shown = photos.querySelectorAll(".br-cell").length;
    if (!await read()) return; draw(shown); [words.scrollTop, photos.scrollTop] = at; };
  LB.again = again;
  function renaming(list) {  // one label under another name, or several under one
    const names = list.map(r => r.name), field = el("input"), ok = el("button", "btn", list.length > 1 ? "Put together" : "Rename"), f = el("form", "lb-in"), note = el("span", "muted");
    field.type = "text"; field.required = true; field.maxLength = 120; field.value = names[0]; field.setAttribute("aria-label", "New name"); if (["label", "region"].includes(LB.by)) field.setAttribute("list", lbKnown(LB.by));
    const other = () => d.labels.find(r => lbWord(r.name) === lbWord(field.value) && !list.includes(r));
    const tell = () => { const r = other(); note.textContent = r ? "“" + r.name + "” is on " + lbMany(r.photos.length, "photo") + " already. This makes them one label." : ""; ok.textContent = r || list.length > 1 ? "Put together" : "Rename"; };
    field.oninput = tell;
    f.append(el("span", "", list.length > 1 ? "One name for " + names.slice(0, 3).map(x => "“" + x + "”").join(", ") + (names.length > 3 ? " and " + (names.length - 3) + " more" : "") + ":" : "Rename “" + names[0] + "” to"), field, ok, button("", "Cancel", "", () => form.replaceChildren()), note);
    f.onsubmit = async e => { e.preventDefault(); if (ok.disabled) return; ok.disabled = true; say("");
      try { await post("/api/labels/rename", {field: LB.by, labels: names, name: field.value, combine: Boolean(other()) || list.length > 1});
        names.forEach(x => LB.chosen.delete(lbWord(x))); LB.chosen.add(lbWord(field.value)); form.replaceChildren(); await changed(); } catch (err) { say(err.message); ok.disabled = false; } };
    f.onkeydown = e => { if (e.key === "Escape") form.replaceChildren(); };
    form.replaceChildren(f);
    const was = list.length === 1 ? list[0].renamed : [];
    if (was.length) { const line = el("div", "lb-in"); line.append(el("span", "muted", "Recorded as:"));
      for (const w of was) { const b = button("", w + " ↩", "Call “" + w + "” by the recorded word again", async () => { b.disabled = true; try { await post("/api/labels/rename", {field: LB.by, labels: [w], name: null}); form.replaceChildren(); await changed(); } catch (err) { say(err.message); b.disabled = false; } }); line.append(b); }
      form.append(line); }
    field.focus(); field.select();
  }
  function controls() {
    bar.replaceChildren();
    const pick = (label, pairs, value, act) => { const s = el("select"); s.setAttribute("aria-label", label); for (const [x, text] of pairs) { const o = el("option", "", text); o.value = x; s.append(o); } s.value = value; s.onchange = () => act(s.value); bar.append(s); };
    pick("What to list", d.fields.map(f => [f.name, lbField(f.name)]), LB.by, async x => { LB.by = x; LB.chosen.clear(); form.replaceChildren(); if (await read()) { controls(); draw(); } });
    const q = el("input"); q.type = "search"; q.placeholder = "Find a label"; q.value = LB.q; q.setAttribute("aria-label", "Find a label"); q.oninput = () => { LB.q = q.value; list(); words.scrollTop = 0; }; bar.append(q);
    const seg = el("span", "lb-seg"); for (const [x, text] of [["list", "List"], ["cloud", "Cloud"]]) { const b = button("", text, "", () => { LB.view = x; for (const o of seg.children) o.setAttribute("aria-pressed", o === b); list(); words.scrollTop = 0; }); b.setAttribute("aria-pressed", LB.view === x); seg.append(b); } bar.append(seg);
    pick("Order", [["most", "Most photos first"], ["name", "A to Z"]], LB.order, x => { LB.order = x; list(); });
    const tick = el("label"), box = el("input"); box.type = "checkbox"; box.checked = LB.checked; box.onchange = () => { LB.checked = box.checked; draw(); }; tick.append(box, document.createTextNode(" Only confirmed")); tick.title = "Leave out labels a model suggested and nobody has confirmed"; bar.append(tick);
    if (d.withheld || BR.fenced) bar.append(button("", BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced", "", () => { BR.fenced = !BR.fenced; lbKnown("label", true); lbKnown("region", true); labelsView(); }));
    if (fixed()) bar.append(el("span", "muted", "The " + fixed() + " package fixes these names."));
  }
  let limit = LB_LIST;
  function list(more) {
    if (!more) limit = LB_LIST;
    const asked = lbWord(LB.q), all = rows().filter(r => !asked || lbWord(r.name).includes(asked) || r.renamed.some(w => w.includes(asked)));
    const byName = (a, b) => Boolean(b.none) - Boolean(a.none) || a.name.localeCompare(b.name), most = (a, b) => Boolean(b.none) - Boolean(a.none) || on(b).length - on(a).length || a.name.localeCompare(b.name);
    const button_ = (r, cls) => { const b = button(cls + (r.none ? " lb-none" : ""), r.name, "", () => toggle(r)); b.setAttribute("aria-pressed", LB.chosen.has(id(r))); b.title = r.name + ": " + lbMany(on(r).length, "photo"); b.dataset.label = id(r); return b; };
    const had = words.contains(document.activeElement) ? document.activeElement.dataset.label : undefined;
    words.replaceChildren(); build();
    if (had !== undefined) { const b = [...words.querySelectorAll("[data-label]")].find(x => x.dataset.label === had); if (b) b.focus({preventScroll: true}); }
    function build() {
    if (!all.length) return words.append(el("p", "muted", d.labels.length ? "No label matches." : "Nothing is labeled yet. Open a photo in Browse and add a label, or have a local model suggest some: collator media analyze --subject ID."));
    const found = all.filter(r => !r.none && !LB.chosen.has(id(r)));
    if (asked && found.length > 1) words.append(button("lb-found", "Choose all " + found.length.toLocaleString() + " found", "", () => { found.forEach(r => LB.chosen.add(id(r))); form.replaceChildren(); draw(); }));
    if (LB.view === "cloud") {  // labels on a single photo are left to the list, unless there is little else
      const often = all.filter(r => r.none || on(r).length > 1), some = often.length > 5 ? often : [...all];
      const drawn = some.sort(most).slice(0, LB_CLOUD), sized = drawn.filter(r => !r.none).map(r => Math.sqrt(on(r).length)), low = Math.min(...sized), high = Math.max(...sized), cloud = el("div", "lb-cloud");
      for (const r of drawn.sort(byName)) { const b = button_(r, ""); b.style.fontSize = (r.none || high === low ? 18 : 13 + 31 * (Math.sqrt(on(r).length) - low) / (high - low)).toFixed(1) + "px"; cloud.append(b); }
      words.append(cloud); if (all.length > drawn.length) words.append(el("p", "muted", lbMany(all.length - drawn.length, "more label") + (some.length < all.length ? ", most on a single photo," : "") + " in the list."));
      return;
    }
    all.sort(LB.order === "name" ? byName : most);
    for (const r of all.slice(0, limit)) { const line = el("div", "lb-row"); line.append(button_(r, "lb-name"), el("small", "muted", lbMany(on(r).length, "photo") + (r.none || LB.checked || !r.checked.length ? "" : ", " + r.checked.length.toLocaleString() + " confirmed")));
      if (!r.none && !fixed()) line.append(button("", "Rename", "Rename “" + r.name + "”", () => renaming([r]))); words.append(line); }
    if (all.length > limit) words.append(button("", "Show more (" + (all.length - limit).toLocaleString() + ")", "", () => { limit += LB_LIST; list(true); }));
    }
  }
  function draw(atLeast) {
    const at = words.scrollTop; list(true); words.scrollTop = at;
    const have = picked(), named = have.filter(r => !r.none); chosen.replaceChildren(); root.classList.toggle("split", have.length > 0);
    for (const r of have.slice(0, LB_FEW)) { const c = el("span", "lb-chip"); c.append(el("span", "", r.name), button("", "×", "Leave out “" + r.name + "”", () => toggle(r))); chosen.append(c); }
    if (have.length > LB_FEW) chosen.append(el("span", "muted", "and " + (have.length - LB_FEW) + " more"));
    if (have.length > 1) { const tick = el("label"), box = el("input"); box.type = "checkbox"; box.checked = LB.all; box.onchange = () => { LB.all = box.checked; draw(); }; tick.append(box, document.createTextNode(" Only photos with all of them")); chosen.append(tick); }
    if (named.length && !fixed()) chosen.append(button("", named.length > 1 ? "Give them one name" : "Rename", "", () => renaming(named)));
    if (have.length) chosen.append(button("", "Clear", "Choose none", () => { LB.chosen.clear(); form.replaceChildren(); draw(); }));
    let parts = have.map(r => ({title: r.name, rows: on(r)}));
    if (LB.all && have.length > 1) { const sets = have.slice(1).map(r => new Set(on(r))); parts = [{title: have.map(r => r.name).join(" + "), rows: on(have[0]).filter(x => sets.every(s => s.has(x)))}]; }
    grid.draw(parts.map(p => ({title: p.title + " · " + lbMany(p.rows.length, "photo"), rows: p.rows.map(x => d.items[x])})), atLeast);
  }
  controls(); draw();
}
"""
