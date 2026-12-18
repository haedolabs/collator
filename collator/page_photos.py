"""The page's Photos tab: a person chooses, against each photo, which parts of it a local model describes.

Photos taken within moments of each other are shown side by side. Boxes a quick look suggested are there to keep, leave
out, or pull to another size, and a drag anywhere on a photo draws one more. Nothing is left out without an act: a photo
where nothing was suggested waits until the person draws an area, takes the whole photo, or says that nothing is there.
"""
from __future__ import annotations

import base64
import re

from . import CollatorError, media, photo_areas, sources
from .locators import SOURCE_ID_RE

PICTURE = re.compile(r"/views/(src-[0-9a-f]{12})\.jpg")
LARGEST = 4096  # the longer side of an enlarged view


def queue(ws, only=None) -> dict:
    return photo_areas.queue(ws, [only] if only else ())


def choose(ws, body) -> dict:
    """Record the choices of one screen, or of every photo taken without a look at each, in one change."""
    photos = body.get("photos")
    if not isinstance(photos, list) or not photos or not all(isinstance(p, dict) and isinstance(p.get("id"), str) for p in photos):
        raise CollatorError("Choose the areas of at least one photo.")
    choices = {photo["id"]: photo.get("areas") for photo in photos}
    repeats = {photo["id"]: photo["repeat_of"] for photo in photos if photo.get("repeat_of")}
    why = photo_areas.UNSEEN.get(str(body.get("unseen")))
    return {"photos": [{"id": row["source_id"], "areas": row["areas"]}
                       for row in photo_areas.choose(ws, choices, why, repeats=repeats)]}


def picture(ws, sid, side=None) -> bytes:
    """The upright view of a photo the queue may show: the kept preview, or a larger one decoded now."""
    if not SOURCE_ID_RE.fullmatch(sid):
        raise CollatorError("not found")
    item = media._state(ws, sid).get(sid)
    if item is None or photo_areas._standing(ws, sid, item, None, None) in ("other", "clips", "fenced"):
        raise CollatorError("not found")
    frame = item["frames"].get(sid + "#image")
    if side is None and frame:
        return media._preview(ws, frame).read_bytes()
    size = None if side is None else max(64, min(LARGEST, int(side)))
    original = sources.verified_original(ws, sources.load_meta(ws, sid))
    return base64.b64decode(media.visual.view(original, None, size)["jpeg"], validate=True)


CSS = """
main:has(#view .ph) { max-width: none; }
.ph { --used: 232px; scroll-margin-top: 8px; } .ph.known { --used: 204px; } .ph.known .ph-help { display: none; }
.ph-line { display: flex; flex-wrap: wrap; gap: 4px 20px; align-items: baseline; justify-content: space-between; }
.ph-line p { margin: 0; }
.ph-cards { display: grid; gap: 12px; align-items: start; margin: 12px 0;
  grid-template-columns: repeat(auto-fit, minmax(max(260px, calc(100% / var(--cols) - 12px)), 1fr)); }
.ph-card { min-width: 0; padding: 8px; border: 1px solid transparent; border-radius: 12px; }
.ph-card.now { border-color: var(--edge); }
.ph-stage { position: relative; width: min(100%, calc(var(--h) * var(--r))); aspect-ratio: var(--r); margin: 0 auto; background: var(--track);
  cursor: crosshair; touch-action: none; user-select: none; -webkit-user-select: none; }
.ph-stage img { display: block; width: 100%; height: 100%; pointer-events: none; }
.ph-card.none .ph-stage img { opacity: .35; }
.ph-box { position: absolute; pointer-events: none; border: 2px solid #fff; outline: 2px solid var(--brand); }
.ph-box.off { border: 2px dashed #fff; outline: 1px solid rgba(17,17,16,.6); }
.ph-box > span { position: absolute; left: -4px; bottom: calc(100% + 7px); min-width: 18px; padding: 0 5px; font-size: 11px; line-height: 18px; text-align: center;
  color: #fff; background: var(--brand); }
.ph-box.off > span { background: rgba(17,17,16,.6); }
.ph-box > i { position: absolute; pointer-events: auto; }
.ph-box > i[data-grip="n"], .ph-box > i[data-grip="s"] { left: 6px; right: 6px; height: 10px; cursor: ns-resize; }
.ph-box > i[data-grip="e"], .ph-box > i[data-grip="w"] { top: 6px; bottom: 6px; width: 10px; cursor: ew-resize; }
.ph-box > i[data-grip="n"] { top: -6px; } .ph-box > i[data-grip="s"] { bottom: -6px; }
.ph-box > i[data-grip="w"] { left: -6px; } .ph-box > i[data-grip="e"] { right: -6px; }
.ph-box > i.corner { width: 11px; height: 11px; background: #fff; border: 2px solid var(--brand); }
.ph-box > i[data-grip="nw"] { left: -7px; top: -7px; cursor: nwse-resize; } .ph-box > i[data-grip="se"] { right: -7px; bottom: -7px; cursor: nwse-resize; }
.ph-box > i[data-grip="ne"] { right: -7px; top: -7px; cursor: nesw-resize; } .ph-box > i[data-grip="sw"] { left: -7px; bottom: -7px; cursor: nesw-resize; }
.ph-card .row { justify-content: center; gap: 6px; margin: 6px 0 4px; }
.ph-says { text-align: center; margin: 6px 0 0; } .ph-says.ask { color: var(--warning); font-weight: 500; }
.ph-names { list-style: none; margin: 4px auto 0; padding: 0; max-width: 420px; }
.ph-names input[type=checkbox] { accent-color: var(--brand); }
.ph-names li { display: flex; align-items: center; gap: 6px; margin: 2px 0; } .ph-names label { white-space: nowrap; }
.ph-names input[type=text] { flex: 1; min-width: 0; font-size: 13px; padding: 2px 8px; border-color: transparent; background: transparent; }
.ph-names input[type=text]:is(:hover, :focus) { border-color: var(--edge); } .ph-names li.off { color: var(--muted); }
.ph-bar { position: sticky; bottom: 0; z-index: 2; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0 -20px; padding: 10px 20px;
  background: var(--plane); border-top: 1px solid var(--ring); }
.ph-bar .grow { flex: 1; }
@media (max-width: 640px) { .ph-bar { position: static; } }
.ph kbd { font: inherit; font-size: 11px; color: var(--muted); margin-left: 5px; } .btn kbd { color: inherit; opacity: .7; }
button[aria-pressed="true"] { border-color: var(--brand); box-shadow: inset 0 0 0 1px var(--brand); }
"""

JS = r"""
// Photos: which parts of each photo a local model describes. A drag draws an area or pulls an edge, and a click leaves one out or
// brings it back. What a screen holds is saved when the person goes on, one save after another, and nothing is dropped unsaid.
const PH_SIDE = 4, PH_WHOLE = [0, 0, 1, 1];
const phSame = (a, b) => a.every((x, i) => Math.abs(x - b[i]) < 1e-6);
const phHold = x => Math.min(1, Math.max(0, x));
function phWhen(t) {
  if (!t) return "no date";
  const [y, m, d] = t.slice(0, 10).split("-").map(Number), h = t.slice(11, 13), min = t.slice(14, 16);
  const at = new Date(y, m - 1, d, h || 0, min || 0), day = at.toLocaleDateString(undefined, {day: "numeric", month: "short", year: "numeric"});
  return h ? day + ", " + at.toLocaleTimeString(undefined, {hour: "numeric", minute: "2-digit"}) : day;
}
function phCard(p, opened) {
  const c = {p, acted: false, boxes: [], was: null, repeat: null, turn: 0};
  c.whole = p.chosen ? p.chosen.some(a => phSame(a.box, PH_WHOLE)) : opened && p.read.some(b => phSame(b, PH_WHOLE));
  for (const a of p.chosen || []) if (!phSame(a.box, PH_WHOLE)) c.boxes.push({box: a.box, name: a.name || "", on: true});
  for (const a of p.suggested || []) if (!c.boxes.some(b => phSame(b.box, a.box))) c.boxes.push({box: a.box, name: a.name || "", on: !p.chosen && !c.whole});
  c.sent = c.stored = p.chosen ? phShows(c) : null;  // what was last sent to be saved, and what was last saved
  return c;
}
const phKept = c => [...(c.whole ? [{box: PH_WHOLE}] : []), ...c.boxes.filter(b => b.on).map(b => ({box: b.box, name: b.name.trim() || null}))];
const phShows = c => JSON.stringify(phKept(c));
const phSaved = c => c.sent === phShows(c);
const phSaid = c => c.acted || c.sent !== null;  // the person has said something of it, if only that nothing is there
const phReady = c => phSaid(c) || phKept(c).length > 0;
function phActed(c) { c.acted = true; c.was = null; c.repeat = null; }
function phNothing(c, repeat) {
  if (!c.was) c.was = {whole: c.whole, on: c.boxes.map(b => b.on), acted: c.acted};
  c.whole = false; c.boxes.forEach(b => { b.on = false; }); c.acted = true; c.repeat = repeat || null;
}
function phBack(c) { c.whole = c.was.whole; c.boxes.forEach((b, i) => { b.on = c.was.on[i]; }); c.acted = c.was.acted; c.was = null; c.repeat = null; }
function phPull(box, grip, [x, y]) {
  let [l, t, r, b] = [box[0], box[1], box[0] + box[2], box[1] + box[3]];
  if (grip.includes("w")) l = x; if (grip.includes("e")) r = x; if (grip.includes("n")) t = y; if (grip.includes("s")) b = y;
  return [Math.min(l, r), Math.min(t, b), Math.abs(r - l), Math.abs(b - t)];
}
// Saves go one after another, also when the tab is left and opened again, so that the last choice for a photo is the one that stands.
// What was changed and not saved is still there when the tab is opened again, and a window that holds any of it asks before it closes.
let phSaves = Promise.resolve(), phHeld = {changed: () => [], busy: () => false};
window.addEventListener("beforeunload", e => { if (phHeld.busy() || phHeld.changed().length) e.preventDefault(); });
async function photosView(only) {
  const v = tab("photos"), wait = el("p", "muted", "Reading the photos…"); v.append(wait);
  let d; try { await phSaves; d = await api("/api/photos" + (only ? "?id=" + encodeURIComponent(only) : "")); } catch (e) { wait.remove(); say(e.message); return; }
  if (!wait.isConnected) return;  // another tab was opened meanwhile
  wait.remove();
  if (!d.groups.length) {
    v.append(el("p", "", "No photo waits for you to choose its areas."), el("p", "muted", "Where photos are wide, a local model can look over them first and suggest the parts to describe: collator media areas --subject ID. They then wait here. Any photo can be opened here too, at #photos/ and its source ID."));
    return;
  }
  phChooser(v, d, Boolean(only));
}
function phChooser(v, d, opened) {
  const screens = [], root = el("div", "ph"), line = el("div", "ph-line"), cards = el("div", "ph-cards"), bar = el("div", "ph-bar"), ctl = new AbortController();
  for (const g of d.groups) for (let i = 0; i < g.length; i += PH_SIDE) screens.push({cards: g.slice(i, i + PH_SIDE).map(p => phCard(p, opened)), from: i + 1, of: g.length});
  const all = screens.flatMap(s => s.cards), subjects = new Set(all.map(c => c.p.subject)), pictures = new Map();
  const left = () => all.filter(c => !phSaved(c)).length;
  const changed = () => all.filter(c => c.acted && !phSaved(c));
  const held = phHeld.changed(), here = id => all.some(c => c.p.id === id), elsewhere = held.filter(o => !here(o.p.id));
  for (const o of held) for (const c of all) if (c.p.id === o.p.id) Object.assign(c, {acted: true, whole: o.whole, boxes: o.boxes, was: o.was, repeat: here(o.repeat) ? o.repeat : null});
  let at = Math.max(0, screens.findIndex(s => s.cards.some(c => !phSaved(c)))), now = null, big = null, asking = false, again = false, unsaved = 0, did = false;
  const failed = new Map(), note = el("span", "muted"), togo = el("p", "muted"); note.setAttribute("role", "status");
  phHeld = {changed: () => [...elsewhere, ...changed()], busy: () => unsaved > 0 || failed.size > 0};
  root.append(line, el("p", "muted ph-help", "Each box is described on its own, up close, and what lies outside them is left out. Click a box to leave it out or bring it back, drag on a photo to draw one, and drag an edge or a corner to change one."), cards, bar);
  v.append(root);

  function picture(p, side) {
    const key = p.id + (side ? "/large" : "");
    if (!pictures.has(key)) {
      const i = new Image(); i.draggable = false; i.alt = "Photo, " + phWhen(p.taken);
      const url = scopedUrl("/views/" + p.id + ".jpg"); url.searchParams.set("t", TOKEN); if (side) url.searchParams.set("side", side);
      i.onload = i.onerror = () => { if (i.isConnected) paint(); }; i.src = url; pictures.set(key, i);
    }
    return pictures.get(key);
  }
  const image = c => picture(c.p, big === c ? 4096 : 0);
  const shown = c => image(c).complete && (image(c).naturalWidth > 0 || c.acted);
  function ahead() {  // the next screens' pictures are ready before they are asked for; those far behind are let go
    const near = new Set();
    for (let n = Math.max(0, at - 1); n <= Math.min(screens.length - 1, at + 2); n++) for (const c of screens[n].cards) { near.add(c.p.id); picture(c.p); }
    for (const key of [...pictures.keys()]) if (!near.has(key.split("/")[0]) || (key.includes("/") && !(big && key === big.p.id + "/large"))) pictures.delete(key);
  }

  function boxesOf(c) {
    c.layer.replaceChildren();
    const order = c.boxes.map((b, n) => [b, n]).sort((a, b) => b[0].box[2] * b[0].box[3] - a[0].box[2] * a[0].box[3]);  // the smallest on top
    for (const [b, n] of order) {
      const e = el("div", "ph-box" + (b.on ? "" : " off")); e.append(el("span", "", String(n + 1))); e.title = b.name;
      ["left", "top", "width", "height"].forEach((side, i) => { e.style[side] = 100 * b.box[i] + "%"; });
      if (b.on) for (const grip of ["n", "s", "e", "w", "nw", "ne", "sw", "se"]) { const i = el("i", grip.length > 1 ? "corner" : ""); i.dataset.grip = grip; i.dataset.n = n; e.append(i); }
      c.layer.append(e);
    }
  }
  function says(c) {
    const n = c.boxes.filter(b => b.on).length, areas = n + (n === 1 ? " area" : " areas");
    c.says.className = "ph-says muted";
    if (image(c).complete && !image(c).naturalWidth && !c.acted) return "This photo could not be shown.";
    if (c.repeat) return "Another shot of photo " + (screens[at].cards.findIndex(o => o.p.id === c.repeat) + 1) + ": nothing to describe";
    if (c.whole) return n ? "The whole photo, and " + areas + " up close" : "The whole photo";
    if (n) return areas;
    if (phSaid(c)) return "Nothing to describe";
    c.says.className = "ph-says ask";
    return "Nothing was suggested here. Draw an area, or choose the whole photo or nothing.";
  }
  function names(c) {
    c.names.replaceChildren(...c.boxes.map((b, n) => {
      const li = el("li", b.on ? "" : "off"), label = el("label"), tick = el("input"), name = el("input");
      tick.type = "checkbox"; tick.checked = b.on; tick.onchange = () => { phActed(c); b.on = tick.checked; paint(c); };
      name.type = "text"; name.value = b.name; name.maxLength = 120; name.placeholder = "Where and what, if you like"; name.setAttribute("aria-label", "Name of area " + (n + 1));
      name.oninput = () => { b.name = name.value; c.acted = true; saving(); }; name.onkeydown = e => { if (e.key === "Enter") { e.stopPropagation(); name.blur(); } };
      label.append(tick, document.createTextNode(" " + (n + 1))); li.append(label, name);
      if (c.p.read.some(r => phSame(r, b.box))) li.append(el("span", "muted", "described"));
      return li;
    }));
  }
  function paint(c) {  // what one card, or every card on the screen, now shows
    for (const k of c ? [c] : screens[at].cards) {
      if (!k.layer || !k.layer.isConnected) continue;
      boxesOf(k); names(k); k.says.textContent = says(k);
      k.card.classList.toggle("none", !phKept(k).length && phSaid(k)); k.card.classList.toggle("now", k === now && screens[at].cards.length > 1 && !big);
      k.buttons.whole.setAttribute("aria-pressed", k.whole); k.buttons.nothing.setAttribute("aria-pressed", !phKept(k).length && phSaid(k));
      if (k.buttons.only) k.buttons.only.setAttribute("aria-pressed", onlyThis(k));
    }
    const ready = screens[at].cards.every(k => phReady(k) && shown(k)); next.classList.toggle("btn", ready); next.setAttribute("aria-disabled", !ready);
    saving();
  }
  const onlyThis = c => screens[at].cards.length > 1 && screens[at].cards.every(o => o === c || o.repeat === c.p.id);
  function mark(c) { if (now !== c) { now = c; screens[at].cards.forEach(k => k.card && k.card.classList.toggle("now", k === c && screens[at].cards.length > 1 && !big)); } }

  function draw(c, e) {
    if (e.button || !e.isPrimary) return;
    e.preventDefault(); mark(c); if (document.activeElement) document.activeElement.blur();
    const stage = c.stage, grip = e.target.dataset.grip, had = c.boxes.map(b => ({...b, box: b.box.slice()}));
    const place = ev => { const r = stage.getBoundingClientRect(); return [phHold((ev.clientX - r.left) / r.width), phHold((ev.clientY - r.top) / r.height)]; };
    const start = place(e); let box = grip ? c.boxes[e.target.dataset.n] : null, moved = false;
    const first = grip ? box.box.slice() : null;
    try { stage.setPointerCapture(e.pointerId); } catch (err) { /* the pointer is gone already */ }
    stage.onpointermove = ev => {
      if (!moved && Math.hypot(ev.clientX - e.clientX, ev.clientY - e.clientY) < 5) return;
      moved = true;
      if (grip) box.box = phPull(first, grip, place(ev));
      else { const [x, y] = place(ev); if (!box) { box = {name: "", on: true}; c.boxes.push(box); } box.box = [Math.min(x, start[0]), Math.min(y, start[1]), Math.abs(x - start[0]), Math.abs(y - start[1])]; }
      boxesOf(c);
    };
    stage.onpointerup = stage.onpointercancel = ev => {
      stage.onpointermove = stage.onpointerup = stage.onpointercancel = null;
      const r = stage.getBoundingClientRect();
      const small = box && (box.box[2] * r.width < 8 || box.box[3] * r.height < 8 || box.box[2] * c.p.width < 16 || box.box[3] * c.p.height < 16);
      if (ev.type === "pointercancel" || (moved && small)) c.boxes = had;  // a slip of the hand changes nothing
      else if (moved) { phActed(c); box.on = true; }
      else if (!grip) {
        const hit = c.boxes.filter(b => start[0] >= b.box[0] && start[0] <= b.box[0] + b.box[2] && start[1] >= b.box[1] && start[1] <= b.box[1] + b.box[3])
          .sort((a, b) => a.box[2] * a.box[3] - b.box[2] * b.box[3])[0];
        if (hit) { phActed(c); hit.on = !hit.on; }
      }
      paint();
    };
  }
  function act(c, what) {
    if (!c) return;
    const here = screens[at].cards;
    if (what === "whole") {  // in place of the areas, except those described already
      if (c.was) phBack(c);
      phActed(c); c.whole = !c.whole;
      if (c.whole) c.boxes.forEach(b => { b.on = b.on && c.p.read.some(r => phSame(r, b.box)); });
      else if (!c.boxes.some(b => b.on)) c.boxes.forEach(b => { b.on = (c.p.suggested || []).some(a => phSame(a.box, b.box)); });
    }
    if (what === "nothing") { if (c.was && !c.repeat) phBack(c); else phNothing(c); }
    if (what === "only") { const undo = onlyThis(c); if (c.was) phBack(c); for (const o of here) if (o !== c) { if (undo) phBack(o); else phNothing(o, c.p.id); } }
    if (what === "big") { big = big ? null : c; now = c; return render(); }
    paint();
  }
  function button(text, key, run, cls) {
    const b = el("button", cls || "", text); b.type = "button"; if (key) b.append(el("kbd", "", key));
    b.onclick = e => { if (e.detail) b.blur(); run(); }; return b;  // after a click, Enter goes on and does not press the button again
  }
  const next = button("Save and go on", "Enter", forward, "btn"), prev = button("Back", "←", () => step(-1));
  const none = button("Nothing in any of these", "0", () => {
    const here = screens[at].cards, undo = here.every(c => c.was && !c.repeat);
    here.forEach(c => undo ? phBack(c) : phNothing(c)); paint();
  });

  function render() {
    const s = screens[at], show = big ? [big] : s.cards, tall = show.every(c => c.p.width < c.p.height);
    if (!s.cards.includes(now)) now = s.cards[0];
    const cols = show.length < 4 ? show.length : tall ? 4 : 2, rows = Math.ceil(show.length / cols);
    cards.style.setProperty("--cols", cols);
    cards.style.setProperty("--h", big ? "400vh" : rows > 1 ? "max(280px, calc((100vh - var(--used) - 80px) / 2))" : "max(320px, calc(100vh - var(--used)))");
    cards.replaceChildren(...show.map(c => {
      const n = s.cards.indexOf(c); c.card = el("section", "ph-card"); c.stage = el("div", "ph-stage"); c.layer = el("div"); c.says = el("p"); c.names = el("ul", "ph-names");
      c.stage.style.setProperty("--r", c.p.width / c.p.height);
      if (big === c) c.stage.style.background = `0 0 / 100% 100% url("${picture(c.p).src}")`;  // until the large one is there
      c.stage.append(image(c), c.layer);
      c.stage.onpointerdown = e => draw(c, e); c.card.onpointerenter = () => mark(c);
      c.buttons = {whole: button("Whole photo", "W", () => act(c, "whole")), nothing: button("Nothing here", "N", () => act(c, "nothing")),
        only: s.cards.length > 1 ? button("Only this one", String(n + 1), () => act(c, "only")) : null, big: button(big ? "Smaller" : "Larger", "L", () => act(c, "big"))};
      const row = el("div", "row"); row.append(...Object.values(c.buttons).filter(Boolean)); c.card.append(c.stage, c.says, row, c.names);
      c.card.setAttribute("aria-label", "Photo " + (n + 1) + " of " + s.cards.length); return c.card;
    }));
    const last = s.from + s.cards.length - 1, part = last > s.from ? `Photos ${s.from} to ${last}` : `Photo ${s.from}`;
    const where = s.of === 1 ? "One photo" : s.of > s.cards.length ? `${part} of ${s.of} taken together` : `${s.of} photos taken together`;
    line.replaceChildren(el("p", "", (subjects.size > 1 ? s.cards[0].p.subject + " · " : "") + where + " · " + phWhen(s.cards[0].p.taken)), togo);
    tools(); paint(); ahead(); root.scrollIntoView();  // the photos take the window
  }
  const unseen = kind => all.filter(c => !phSaid(c) && (kind === "whole" || (c.p.suggested || []).length));
  function tools() {
    const rest = unseen("whole"), s = screens[at];
    bar.replaceChildren(prev, next); if (s.cards.length > 1 && !big) bar.append(none);
    prev.disabled = at === 0; bar.append(note, el("span", "grow"));
    if (asking) {
      const some = unseen("suggested").length, bare = rest.length - some;
      bar.append(el("span", "", `The other ${rest.length.toLocaleString()} photos, without looking at them:`), button("Describe them whole", "", () => takeRest("whole")));
      if (some) bar.append(button("Keep the suggested areas", "", () => takeRest("suggested")));
      if (some && bare) bar.append(el("span", "muted", `${bare.toLocaleString()} with none stay${bare === 1 ? "s" : ""} for you`));
      bar.append(button("Cancel", "", () => { asking = false; tools(); }));
    } else if (!opened && rest.length > 1) bar.append(button("The rest without looking…", "", () => { asking = true; tools(); }));
  }
  function saving() {
    const n = failed.size; note.className = n ? "stop" : "muted"; note.replaceChildren();
    togo.textContent = `${left().toLocaleString()} of ${all.length.toLocaleString()} photos to go`;
    if (n) {
      const [first] = failed.values(), text = `${n} photo${n === 1 ? "" : "s"} not saved: ${first.why} `;
      note.append(text, button("Save again", "", () => { for (const kind of [undefined, "whole", "suggested"]) { const some = [...failed].filter(([, f]) => f.kind === kind).map(([c]) => c); if (some.length) save(some, kind); } }));
      if (!root.isConnected) say(text + "Open Photos again.");
    } else note.textContent = unsaved ? "Saving…" : did && !changed().length ? "Saved" : "";
  }
  function save(done, kind) {
    const body = {photos: done.map(c => ({id: c.p.id, areas: phKept(c), repeat_of: c.repeat || undefined})), unseen: kind};
    const sent = done.map(c => ({c, shows: c.sent = phShows(c), turn: ++c.turn}));
    unsaved++; done.forEach(c => failed.delete(c)); saving();
    phSaves = phSaves.then(() => post("/api/photos/choose", body)).then(() => { did = true; for (const {c, shows} of sent) c.stored = shows; },
      e => { for (const {c, turn} of sent) if (c.turn === turn) { c.sent = c.stored; failed.set(c, {why: e.message, kind}); } }).then(() => { unsaved--; saving(); });
    return phSaves;
  }
  function forward() {
    const here = screens[at].cards, ask = here.find(c => !phReady(c));
    if (ask) { mark(ask); ask.says.scrollIntoView({block: "nearest"}); return paint(); }
    if (!here.every(shown)) return;  // a choice is made against the photo, so not before it is there
    const some = here.filter(c => !phSaved(c)); if (some.length) save(some);
    root.classList.add("known"); step(1);
  }
  function step(by) {
    big = null; asking = false;
    const waits = n => screens[n].cards.some(c => !phSaved(c));
    let to = by < 0 || again ? at + by : screens.findIndex((_, n) => n > at && waits(n));
    if (to < 0 && by > 0) to = screens.findIndex((_, n) => waits(n));
    if (by > 0 && (to < 0 || to >= screens.length)) { again = false; return finished(); }
    if (to >= 0) { at = to; render(); }
  }
  async function takeRest(kind) {  // a photo the person has changed is saved as they left it
    const rest = unseen(kind), mine = changed(); asking = false;
    if (kind === "whole") rest.forEach(c => { c.whole = true; c.boxes.forEach(b => { b.on = false; }); });
    if (mine.length) save(mine);
    await save(rest, kind); step(1);
  }
  function finished() {
    const areas = all.reduce((n, c) => n + phKept(c).filter(a => !phSame(a.box, PH_WHOLE)).length, 0), whole = all.filter(c => c.whole).length, no = all.filter(c => !phKept(c).length).length;
    line.replaceChildren(el("p", "", opened ? "This photo’s areas are chosen." : "Every photo here is chosen.")); root.classList.add("known"); now = null;
    cards.style.setProperty("--cols", 1); const sum = el("div");
    sum.append(el("p", "", `${areas.toLocaleString()} area${areas === 1 ? "" : "s"} and ${whole.toLocaleString()} whole photo${whole === 1 ? "" : "s"} to describe. Nothing to describe in ${no.toLocaleString()}.`),
      el("p", "muted", "To describe them: collator media analyze"), button("Look through them again", "", () => { at = 0; again = true; render(); }));
    cards.replaceChildren(sum); bar.replaceChildren(note);
  }
  document.addEventListener("keydown", e => {
    if (!root.isConnected) { ctl.abort(); return; }
    if (e.metaKey || e.ctrlKey || e.altKey || e.repeat || !next.isConnected || e.target.closest("input[type=text], textarea, select")) return;
    const key = e.key.toLowerCase(), here = screens[at].cards;
    if (e.target.closest("button, a") && (key === "enter" || key === " ")) return;
    if (key === "enter") forward(); else if (key === "arrowleft") step(-1);
    else if (key === "escape" && (big || asking)) { asking = false; if (big) act(big, "big"); else tools(); }
    else if (key === "w") act(big || now, "whole"); else if (key === "n") act(big || now, "nothing"); else if (key === "l") act(big || now, "big");
    else if (key === "0" && here.length > 1 && !big) none.click(); else if (/^[1-4]$/.test(key) && here.length > 1 && here[key - 1] && !big) act(here[key - 1], "only");
    else return;
    e.preventDefault();
  }, {signal: ctl.signal});
  if (document.activeElement && document.activeElement.closest("#tabs")) document.activeElement.blur();  // the keys are for the photos now
  if (opened || left()) render(); else finished();
}
"""
