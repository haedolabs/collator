"""The page's Browse tab: every registered photo and clip, to look through at any size.

It only reads. A thumbnail is made once from the checked original and kept in the workspace's cache; a large view is
decoded when asked for; a clip plays from its own file. What a fence holds back from a reader is left out unless the
person asks for it, the rule `show` follows.
"""
from __future__ import annotations

import base64
import re
import threading

from . import CollatorError, media, sources
from .fsutil import write_bytes_atomic
from .locators import SOURCE_ID_RE

THUMB = 360
LARGEST = 4096
VIEW = re.compile(r"/views/(thumb|large|clip)-(src-[0-9a-f]{12})")
_decoding = threading.BoundedSemaphore(6)
TYPES = {".mov": "video/mp4", ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm"}


def _held(ws, meta) -> list:
    return ws.profile.held_from_reading(meta["fences"])


def _said(value) -> str:
    """The words of a description, which is plain text or a model's fields about the view."""
    if isinstance(value, dict):
        return ". ".join(str(v) for v in value.values() if v and not isinstance(v, (dict, list)))
    return str(value or "")


def _noted(row) -> str:
    """One observation's words, with the attributes a model gave it."""
    traits = ", ".join(str(v) for v in (row.get("attributes") or {}).values() if v and isinstance(v, str))
    return " · ".join(str(x) for x in (row.get("label"), row.get("region"), traits, row.get("detail_id")) if x)


def listing(ws, fenced=False) -> dict:
    """One row for each registered photo and clip, oldest first; an undated one comes last."""
    metas = {m["id"]: m for m in sources.list_sources(ws)}
    items, withheld = [], 0
    for sid, item in media._state(ws).items():
        meta, capture = metas.get(sid), item["capture"]
        if meta is None or meta.get("superseded_by"):
            continue
        if _held(ws, meta) and not fenced:
            withheld += 1
            continue
        words = []
        for frame in item["frames"].values():
            words.append(_said(frame.get("description")))
            words += [_noted(row) for row in frame["observations"]]
        for heard in item.get("speech", {}).values():
            words += [s["text"] for s in heard["segments"]]
        items.append({"id": sid, "kind": capture["media_type"], "taken": capture["captured_at"], "subject": capture["subject"],
                      "name": meta["original_name"], "width": capture["width"], "height": capture["height"],
                      "ms": capture.get("duration_ms"), "marks": meta["fences"],
                      "words": " ".join(dict.fromkeys(w for w in words if w)).casefold()})
    items.sort(key=lambda r: (r["taken"] is None, r["taken"] or "", r["name"], r["id"]))
    return {"items": items, "withheld": withheld}


def _known(ws, sid, fenced):
    """The capture and meta of one photo or clip the person may be shown."""
    if not SOURCE_ID_RE.fullmatch(sid or ""):
        raise CollatorError("not found")
    item = media._state(ws, sid).get(sid)
    if item is None:
        raise CollatorError("not found")
    meta = sources.load_meta(ws, sid)
    if _held(ws, meta) and not fenced:
        raise CollatorError("not found")
    return item, meta


def detail(ws, sid, fenced=False) -> dict:
    item, meta = _known(ws, sid, fenced)
    capture = item["capture"]
    frames = []
    for frame in item["frames"].values():
        rows = [{"label": row.get("label"), "text": _noted(row), "box": row.get("box"), "status": row.get("status")}
                for row in frame["observations"]]
        frames.append({"time_ms": frame.get("time_ms"), "description": _said(frame.get("description")), "observations": rows})
    frames.sort(key=lambda f: f["time_ms"] or 0)
    return {"id": sid, "name": meta["original_name"], "kind": capture["media_type"], "taken": capture["captured_at"],
            "date_source": capture.get("date_source"), "subject": capture["subject"], "width": capture["width"],
            "height": capture["height"], "ms": capture.get("duration_ms"), "marks": meta["fences"], "sha256": meta["sha256"],
            "size": sources.verified_original(ws, meta).stat().st_size, "frames": frames,
            "speech": [s for heard in item.get("speech", {}).values() for s in heard["segments"]]}


def _decode(ws, sid, meta, capture, side) -> bytes:
    original = sources.verified_original(ws, meta)
    with _decoding:
        view = media.visual.view(original, 0 if capture["media_type"] == "video" else None, side)
    return base64.b64decode(view["jpeg"], validate=True)


def picture(ws, kind, sid, fenced=False) -> bytes:
    """A thumbnail, kept once made, or a large view; of a clip, its first frame."""
    item, meta = _known(ws, sid, fenced)
    if kind == "large":
        return _decode(ws, sid, meta, item["capture"], LARGEST)
    kept = ws.cache_dir / "thumbs" / f"{sid}-{meta['sha256'][:12]}.jpg"
    if kept.is_file():
        return kept.read_bytes()
    data = _decode(ws, sid, meta, item["capture"], THUMB)
    kept.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(kept, data)
    return data


def clip(ws, sid, fenced=False):
    """(the clip's own file, its content type), to be sent in the ranges a player asks for."""
    item, meta = _known(ws, sid, fenced)
    if item["capture"]["media_type"] != "video":
        raise CollatorError("not found")
    path = sources.verified_original(ws, meta)
    return path, TYPES.get(path.suffix.lower(), "application/octet-stream")


CSS = """
main:has(#view .br) { max-width: none; }
.br-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.br-bar input[type=search] { flex: 1; min-width: 180px; }
.br-month { font-size: 13px; font-weight: 600; margin: 18px 0 8px; } .br-month:first-child { margin-top: 0; }
.br-grid { display: grid; gap: 4px; grid-template-columns: repeat(auto-fill, minmax(var(--br-size, 160px), 1fr)); }
.br-cell { position: relative; aspect-ratio: 1; padding: 0; border: 0; border-radius: 4px; overflow: hidden; background: var(--track); }
.br-cell img { width: 100%; height: 100%; object-fit: cover; display: block; }
.br-cell.picked { outline: 3px solid var(--brand); outline-offset: -3px; }
.br-cell small { position: absolute; right: 4px; bottom: 4px; padding: 0 5px; font-size: 11px; color: #fff; background: rgba(0,0,0,.65); border-radius: 3px; }
.br-view { position: fixed; inset: 0; z-index: 20; display: grid; grid-template-rows: auto 1fr; background: var(--plane); }
.br-view header { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 8px 12px; border-bottom: 1px solid var(--ring); }
.br-view header .grow { flex: 1; }
.br-body { display: flex; min-height: 0; }
.br-stages { flex: 1; display: flex; gap: 2px; min-width: 0; min-height: 0; }
.br-stage { flex: 1; position: relative; overflow: hidden; touch-action: none; cursor: grab; background: #000; }
.br-pan { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
.br-pan img, .br-pan video { display: block; width: 100%; height: 100%; }
.br-pan img { pointer-events: none; }
.br-box { position: absolute; border: 1px solid #fff; outline: 1px solid var(--brand); }
.br-info { width: 320px; flex: none; overflow: auto; padding: 10px 14px; border-left: 1px solid var(--ring); font-size: 13px; overflow-wrap: anywhere; }
@media (max-width: 760px) { .br-body { flex-direction: column; } .br-info { width: auto; max-height: 35vh; border-left: 0; } }
"""

JS = r"""
// Browse: every photo and clip in a grid by month, and a viewer with zoom, pan, turning, areas, details, a slideshow, and two side by side.
const BR = {items: [], shown: [], picked: new Set(), filters: {q: "", kind: "", subject: "", from: "", to: "", order: "old"}, size: 160, fenced: false, at: 0, boxes: false, info: true};
const brUrl = (kind, id) => { const u = scopedUrl("/views/" + kind + "-" + id); u.searchParams.set("t", TOKEN); if (BR.fenced) u.searchParams.set("fenced", "1"); return u.href; };
const brDay = t => t ? t.slice(0, 10) : "";
const brMonth = t => t ? new Date(+t.slice(0, 4), +t.slice(5, 7) - 1, 1).toLocaleDateString(undefined, {month: "long", year: "numeric"}) : "No date";
const brTime = ms => ms == null ? "" : Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000) % 60).padStart(2, "0");
function brChoose() {
  const f = BR.filters, words = f.q.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  BR.shown = BR.items.filter(r => (!f.kind || r.kind === f.kind) && (!f.subject || r.subject === f.subject)
    && (!f.from || (r.taken && brDay(r.taken) >= f.from)) && (!f.to || (r.taken && brDay(r.taken) <= f.to))
    && words.every(w => (r.words + " " + r.name.toLocaleLowerCase()).includes(w)));
  if (f.order === "new") BR.shown.reverse();
}
async function browseView() {
  const {top, v} = tab("browse"), root = el("div", "br"); v.append(root); root.append(el("p", "muted", "Reading the photos…"));
  let d; try { d = await api("/api/browse" + (BR.fenced ? "?fenced=1" : "")); } catch (e) { say(e.message); return; }
  if (!root.isConnected) return;
  BR.items = d.items; BR.picked.clear(); root.innerHTML = "";
  const bar = el("div", "br-bar"), count = el("span", "muted"), grid = el("div");
  const control = (tag, key, label, props) => { const c = el(tag); Object.assign(c, props); c.setAttribute("aria-label", label); c.value = BR.filters[key];
    c.oninput = () => { BR.filters[key] = c.value; draw(); }; bar.append(c); return c; };
  const options = (select, pairs) => pairs.forEach(([value, text]) => { const o = el("option", "", text); o.value = value; select.append(o); });
  control("input", "q", "Search names, descriptions and speech", {type: "search", placeholder: "Search names, descriptions, speech"});
  const kind = control("select", "kind", "Kind", {}); options(kind, [["", "Photos and clips"], ["image", "Photos"], ["video", "Clips"]]); kind.value = BR.filters.kind;
  const subjects = [...new Set(d.items.map(r => r.subject))].sort();
  if (subjects.length > 1) { const s = control("select", "subject", "Subject", {}); options(s, [["", "All subjects"], ...subjects.map(x => [x, x])]); s.value = BR.filters.subject; }
  control("input", "from", "From date", {type: "date"}); control("input", "to", "To date", {type: "date"});
  const order = control("select", "order", "Order", {}); options(order, [["old", "Oldest first"], ["new", "Newest first"]]); order.value = BR.filters.order;
  const size = el("input"); size.type = "range"; size.min = 90; size.max = 360; size.value = BR.size; size.setAttribute("aria-label", "Thumbnail size");
  size.oninput = () => { BR.size = +size.value; grid.style.setProperty("--br-size", BR.size + "px"); }; bar.append(size);
  const compare = el("button", "", "Compare two"); compare.title = "Command-click two pictures to compare them"; compare.disabled = true;
  compare.onclick = () => brOpen(0, BR.shown.filter(r => BR.picked.has(r.id))); bar.append(compare, count);
  if (d.withheld || BR.fenced) { const b = el("button", "", BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced"); b.onclick = () => { BR.fenced = !BR.fenced; browseView(); }; bar.append(b); }
  top.append(bar); root.append(grid); grid.style.setProperty("--br-size", BR.size + "px");
  const more = el("div"); root.append(more);
  let next = 0, month = null, cells = null;
  const fill = () => {
    for (const end = Math.min(next + 200, BR.shown.length); next < end; next++) {
      const r = BR.shown[next], at = next, m = brMonth(r.taken);
      if (m !== month) { month = m; cells = el("div", "br-grid"); grid.append(el("div", "br-month", m), cells); }
      const cell = el("button", "br-cell"); cell.title = r.name + (r.taken ? " · " + r.taken.replace("T", " ").slice(0, 16) : "");
      const img = el("img"); img.loading = "lazy"; img.alt = r.name; img.src = brUrl("thumb", r.id); cell.append(img);
      if (r.kind === "video") cell.append(el("small", "", "▶ " + brTime(r.ms)));
      if (BR.picked.has(r.id)) cell.classList.add("picked");
      cell.onclick = e => {
        if (!(e.metaKey || e.ctrlKey || e.shiftKey)) return brOpen(at);
        if (BR.picked.has(r.id)) BR.picked.delete(r.id); else if (BR.picked.size < 2) BR.picked.add(r.id);
        cell.classList.toggle("picked", BR.picked.has(r.id)); compare.disabled = BR.picked.size !== 2;
      };
      cells.append(cell);
    }
  };
  const draw = () => { brChoose(); grid.innerHTML = ""; v.scrollTop = 0; next = 0; month = null; count.textContent = BR.shown.length + " of " + BR.items.length; fill(); };
  new IntersectionObserver((seen, watch) => { if (!more.isConnected) return watch.disconnect(); if (seen[0].isIntersecting && next < BR.shown.length) { fill(); watch.unobserve(more); watch.observe(more); } }, {root: v, rootMargin: "800px"}).observe(more);
  draw();
}
// The viewer. A picture is laid out at its own pixel size and moved by one transform: scale k, a turn, and an offset.
function brStage(row) {
  const stage = el("div", "br-stage"), pan = el("div", "br-pan"); stage.append(pan);
  const s = {stage, pan, row, k: 1, x: 0, y: 0, turn: 0, fitted: true, w: row.width || 1, h: row.height || 1};
  pan.style.width = s.w + "px"; pan.style.height = s.h + "px";
  if (row.kind === "video") { const video = el("video"); video.controls = true; video.preload = "metadata"; video.src = brUrl("clip", row.id); video.poster = brUrl("thumb", row.id); pan.append(video); }
  else { const img = el("img"); img.alt = row.name; pan.append(img);
    img.onload = () => {  // the picture's own shape, at the size just loaded, held where it was
      const grown = s.w / img.naturalWidth; s.w = img.naturalWidth; s.h = img.naturalHeight; pan.style.width = s.w + "px"; pan.style.height = s.h + "px";
      if (s.fitted) s.fit(); else { s.k *= grown; s.draw(); } };
    img.src = brUrl("thumb", row.id);
    const full = new Image(); full.onload = () => { img.src = full.src; }; full.onerror = () => say("This picture could not be opened."); full.src = brUrl("large", row.id); }
  s.draw = () => { pan.style.transform = `translate(${s.x}px, ${s.y}px) scale(${s.k}) translate(${s.w / 2}px, ${s.h / 2}px) rotate(${s.turn}deg) translate(${-s.w / 2}px, ${-s.h / 2}px)`; };
  s.fit = () => { const side = s.turn % 180 !== 0, w = side ? s.h : s.w, h = side ? s.w : s.h; s.k = Math.min(stage.clientWidth / w, stage.clientHeight / h) || 1;
    s.x = (stage.clientWidth - s.w * s.k) / 2; s.y = (stage.clientHeight - s.h * s.k) / 2; s.fitted = true; s.draw(); };
  s.zoom = (factor, cx = stage.clientWidth / 2, cy = stage.clientHeight / 2) => { const k = Math.min(16, Math.max(.02, s.k * factor));
    s.x = cx - (cx - s.x) * k / s.k; s.y = cy - (cy - s.y) * k / s.k; s.k = k; s.fitted = false; s.draw(); };
  stage.addEventListener("wheel", e => { if (row.kind === "video") return; e.preventDefault(); const box = stage.getBoundingClientRect(); s.zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .002)), e.clientX - box.left, e.clientY - box.top); }, {passive: false});
  if (row.kind !== "video") {
    stage.onpointerdown = e => { stage.setPointerCapture(e.pointerId); let px = e.clientX, py = e.clientY;
      stage.onpointermove = m => { s.x += m.clientX - px; s.y += m.clientY - py; px = m.clientX; py = m.clientY; s.fitted = false; s.draw(); };
      stage.onpointerup = stage.onpointercancel = () => { stage.onpointermove = null; }; };
    stage.ondblclick = e => { if (!s.fitted) return s.fit(); const box = stage.getBoundingClientRect(); s.zoom(1 / s.k, e.clientX - box.left, e.clientY - box.top); };
  }
  return s;
}
function brOpen(at, pair) {
  BR.at = at;
  const view = el("div", "br-view"), head = el("header"), body = el("div", "br-body"), stages = el("div", "br-stages"), info = el("aside", "br-info"), title = el("strong");
  view.setAttribute("role", "dialog"); view.setAttribute("aria-modal", "true"); body.append(stages, info); view.append(head, body);
  let shown = [], show = 0, timer = null;
  const list = () => pair || BR.shown;
  const stop = () => { clearInterval(timer); timer = null; play.textContent = "Slideshow"; };
  const close = () => { stop(); document.removeEventListener("keydown", keys); window.removeEventListener("resize", refit); window.removeEventListener("hashchange", close); view.remove(); };
  const refit = () => shown.forEach(s => s.fitted && s.fit());
  const step = n => { if (pair) return; BR.at = (BR.at + n + list().length) % list().length; draw(); };
  const boxes = (s, d) => { s.pan.querySelectorAll(".br-box").forEach(b => b.remove()); if (!BR.boxes || s.row.kind === "video" || !d) return;
    for (const f of d.frames) for (const o of f.observations) { if (!o.box) continue; const [l, t, w, h] = o.box, b = el("div", "br-box");
      Object.assign(b.style, {left: l * 100 + "%", top: t * 100 + "%", width: w * 100 + "%", height: h * 100 + "%"}); b.title = o.label || ""; s.pan.append(b); } };
  const details = d => {
    const line = (k, x) => { if (x) { const p = el("p"); p.append(el("span", "muted", k + " "), el("span", "", x)); info.append(p); } };
    info.append(el("h3", "", d.name)); line("Taken", d.taken ? d.taken.replace("T", " ") + " (" + d.date_source + ")" : "unknown"); line("Subject", d.subject);
    line("Size", d.width + " × " + d.height + ", " + (d.size / 1048576).toFixed(1) + " MB" + (d.ms ? ", " + brTime(d.ms) : "")); line("Marked", (d.marks || []).join(", ")); line("Source", d.id);
    const trace = traceLink(d.id, "Open its trace"); trace.addEventListener("click", close); info.append(trace);
    for (const f of d.frames) { if (f.description) info.append(el("p", "", f.description));
      for (const o of f.observations) info.append(el("div", "item", [o.text, o.status].filter(Boolean).join(" · "))); }
    if (d.speech.length) { info.append(el("h3", "", "Spoken")); d.speech.forEach(x => info.append(el("div", "item", brTime(x.start_ms) + "  " + x.text))); }
  };
  const draw = async () => {
    const turn = ++show, rows = pair || [list()[BR.at]];
    say(""); stages.innerHTML = ""; info.innerHTML = ""; shown = rows.map(brStage); shown.forEach(s => stages.append(s.stage)); shown.forEach(s => s.fit());
    title.textContent = pair ? rows.map(r => r.name).join("  ·  ") : (BR.at + 1) + " / " + list().length + "  ·  " + rows[0].name + "  ·  " + (rows[0].taken ? rows[0].taken.slice(0, 10) : "no date");
    info.classList.toggle("hidden", !BR.info);
    if (!pair) for (const n of [1, -1]) { const r = list()[(BR.at + n + list().length) % list().length]; if (r.kind !== "video") new Image().src = brUrl("large", r.id); }
    for (const s of shown) { try { const d = await api("/api/browse/item?id=" + s.row.id + (BR.fenced ? "&fenced=1" : "")); if (turn !== show) return; s.detail = d; details(d); boxes(s, d); } catch (e) { say(e.message); } }
  };
  const button = (text, label, act) => { const b = el("button", "", text); b.title = label; b.setAttribute("aria-label", label); b.onclick = act; head.append(b); return b; };
  head.append(title, el("span", "grow"));
  if (!pair) { button("‹", "Previous (←)", () => step(-1)); button("›", "Next (→)", () => step(1)); }
  button("−", "Zoom out (−)", () => shown.forEach(s => s.zoom(.8))); button("+", "Zoom in (+)", () => shown.forEach(s => s.zoom(1.25)));
  button("Fit", "Fit to the window (0)", () => shown.forEach(s => s.fit())); button("100%", "Actual pixels (1)", () => shown.forEach(s => s.zoom(1 / s.k)));
  button("Turn", "Turn a quarter (R)", () => shown.forEach(s => { s.turn = (s.turn + 90) % 360; s.fit(); }));
  button("Areas", "Outline what was noted (A)", () => { BR.boxes = !BR.boxes; shown.forEach(s => boxes(s, s.detail)); });
  button("Details", "Show details (I)", () => { BR.info = !BR.info; info.classList.toggle("hidden", !BR.info); refit(); });
  const play = button("Slideshow", "Slideshow (space)", () => { if (timer) return stop(); timer = setInterval(() => step(1), 3000); play.textContent = "Pause"; });
  if (pair) play.classList.add("hidden");
  button("Full screen", "Full screen (F)", () => { if (document.fullscreenElement) document.exitFullscreen(); else view.requestFullscreen(); });
  button("Close", "Close (Esc)", close);
  const keys = e => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.target.tagName === "VIDEO") return;
    const press = {ArrowLeft: "‹", ArrowRight: "›", "+": "+", "=": "+", "-": "−", "0": "Fit", "1": "100%", r: "Turn", a: "Areas", i: "Details", f: "Full screen", " ": "Slideshow", Escape: "Close"}[e.key];
    if (!press) return;
    e.preventDefault();
    const b = [...head.querySelectorAll("button")].find(x => x.textContent === press || (press === "Slideshow" && x === play)); if (b) b.click();
  };
  document.addEventListener("keydown", keys); window.addEventListener("resize", refit); window.addEventListener("hashchange", close);
  document.body.append(view); draw();
}
"""
