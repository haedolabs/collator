"""The page's Browse tab: every registered photo and clip, to look through at any size.

The Labels and Matches tabs use the same grid and viewer (page_labels.py, page_pairs.py), and the viewer adds and
settles labels. A thumbnail is made once from the checked original and kept in the workspace's cache; a large view is
decoded when asked for; a clip plays from its own file. What a fence holds back from a reader is left out unless the
person asks for it, the rule `show` follows.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
import sys
import threading
from collections import namedtuple
from datetime import date

from . import CollatorError, addons, media, media_catalog, photo_pairs, playback, sources
from .fsutil import write_bytes_atomic
from .locators import SOURCE_ID_RE

THUMB = 360
LARGEST = 4096
VIEW = re.compile(r"/views/(thumb|large|clip)-(src-[0-9a-f]{12})")
_decoding = threading.BoundedSemaphore(6)
# A clip is shown by its first frame that can be decoded: one cut from a longer recording can begin with frames that
# depend on pictures before the cut.
OPENING = (0, 100, 500, 2000, 10000)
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
    return " · ".join(str(x) for x in (row.get("label"), None if row.get("region") == "unknown" else row.get("region"), traits, row.get("detail_id")) if x)


def _describe(sid, item, names):
    capture, words = item["capture"], []
    for frame in item["frames"].values():
        words.append(_said(frame.get("description")))
        for row in frame["observations"]:
            if row["status"] != "rejected":
                row = media.called(row, names)
                words += [_noted(row), *row.get("recorded", {}).values()]
    for heard in item.get("speech", {}).values():
        words += [s["text"] for s in heard["segments"]]
    modality = capture.get("modality")
    words.append(modality)
    return {"id": sid, "kind": capture["media_type"], "modality": modality, "taken": capture["captured_at"], "subject": capture["subject"],
            "width": capture["width"], "height": capture["height"], "ms": capture.get("duration_ms"),
            "words": " ".join(dict.fromkeys(w for w in words if w)).casefold()}


def _order(row):
    return row["taken"] is None, row["taken"] or "", row["name"], row["id"]


def listing(ws, fenced=False, state=None) -> dict:
    """One row for each registered photo and clip, oldest first; an undated one comes last."""
    metas, names = {m["id"]: m for m in sources.list_sources(ws)}, media.names(ws)
    items, withheld = [], 0
    for sid, item in (media._state(ws) if state is None else state).items():
        meta = metas.get(sid)
        if meta is None or meta.get("superseded_by"):
            continue
        if _held(ws, meta) and (not fenced or ws.profile.view_key):
            withheld += 1
            continue
        items.append(dict(_describe(sid, item, names), name=meta["original_name"], marks=meta["fences"]))
    items.sort(key=_order)
    return {"items": items, "withheld": withheld}


_catalog_lock = threading.Lock()
_catalog = {}
_CACHE_BYTES = 96 * 1024 * 1024


_Row = namedtuple("_Row", "id kind modality taken subject width height ms name marks mistake words")


def _summary(sid, item, names):
    return dict(_describe(sid, item, names), mistake=bool(item.get("mistake")))


def _matches(row, words):
    return all(w in row.words or w in row.name.casefold() for w in words)


def _display_order(row):
    return row.taken is None, row.taken or "", row.name, row.id


def _catalog_rows(ws, fenced, words):
    """Keep one owner's last catalog in memory. A rebuild can reuse log sequence numbers."""
    with media_catalog.snapshot(ws) as con, _catalog_lock:
        info = dict(con.execute("select key, value from meta"))
        renamed, = con.execute("select max(seq) from log_index where record >= ? and record < ?",
                               (media.NAMES, media.NAMES + chr(0x10ffff))).fetchone()
        scope = ws.root, info["media_generation"], fenced, ws.profile.view_key, renamed
        key = scope, info.get("log_tail"), info["journal_offset"]
        if key == _catalog.get("key"):
            rows, withheld, revision, subjects = _catalog["result"]
            if not words:
                return rows, len(rows), withheld, revision, subjects
            if len(_catalog["rows"]) == len(rows):
                return [row for row in rows if _matches(row, words)], len(rows), withheld, revision, subjects
        shown, withheld = media_catalog.visible(ws, con, fenced)
        previous = _catalog.get("rows", {}) if scope == _catalog.get("scope") else {}
        rows, saved, subjects, hits = [], {}, set(), []
        # Reserve the sorted display rows separately so a single long transcript cannot evict them.
        text_left = _CACHE_BYTES // 8
        display_left = _CACHE_BYTES - text_left
        digest = hashlib.sha256(repr((scope, withheld)).encode())
        for sid, summary in media_catalog.summaries(ws, con, shown, previous, _summary):
            seq, name, marks = shown[sid]
            if isinstance(summary, _Row):
                row = summary._replace(name=name, marks=tuple(marks))
            else:
                row = _Row(**summary, name=name, marks=tuple(marks))
            subjects.add(row.subject)
            # Hiding a picture changes its badge, but leaves the order and search results intact.
            digest.update(repr(row[:-2]).encode())
            digest.update(hashlib.sha256(row.words.encode()).digest())
            matched = words and _matches(row, words)
            # Include the index entry, sequence number, tuple and list references in the allowance.
            display_left -= 192 + sys.getsizeof(row) + sum(map(sys.getsizeof, row[:-1])) + sum(map(sys.getsizeof, marks))
            size = sys.getsizeof(row.words)
            if display_left >= 0 and size <= text_left:
                text_left -= size
                saved[sid] = seq, row
            else:
                row = row._replace(words=None)
            rows.append(row)
            if matched:
                hits.append(row)
        rows.sort(key=_display_order)
        revision, subjects = digest.hexdigest(), sorted(subjects)
        if not ws.profile.view_key:
            _catalog.clear()
            _catalog.update(scope=scope, rows=saved)
            if display_left >= 0:
                _catalog.update(key=key, result=(rows, withheld, revision, subjects))
        if words:
            hits.sort(key=_display_order)
        return hits if words else rows, len(rows), withheld, revision, subjects


def _number(value, minimum, maximum=None):
    if not re.fullmatch(r"[0-9]{1,18}", str(value)):
        raise CollatorError("Give a whole number for the page size and offset.")
    number = int(value)
    if number < minimum or (maximum is not None and number > maximum):
        raise CollatorError("Give a page size from 1 to 500 and an offset of zero or more.")
    return number


def browse(ws, query):
    fenced = query.get("fenced") == "1" and not ws.profile.view_key
    if "limit" not in query:
        return listing(ws, fenced)
    limit = _number(query["limit"], 1, 500)
    offset = _number(query.get("offset", 0), 0)
    kind, subject, order = query.get("kind"), query.get("subject"), query.get("order") or "old"
    if (kind and kind not in ("image", "video")) or order not in ("old", "new"):
        raise CollatorError("Unknown media kind or order.")
    start, end = query.get("from"), query.get("to")
    for day in (start, end):
        if day:
            try:
                if date.fromisoformat(day).isoformat() != day:
                    raise ValueError
            except (TypeError, ValueError):
                raise CollatorError("Give dates as YYYY-MM-DD.") from None
    words = query.get("q", "").casefold().split()
    rows, total, withheld, revision, subjects = _catalog_rows(ws, fenced, words)
    if query.get("revision", revision) != revision:
        offset = 0
    matched = rows
    if kind or subject or start or end:
        matched = [r for r in rows if (not kind or kind == r.kind) and (not subject or subject == r.subject)
                   and (not start or (r.taken and r.taken[:10] >= start))
                   and (not end or (r.taken and r.taken[:10] <= end))]
    if order == "new":
        stop = max(0, len(matched) - offset)
        page = reversed(matched[max(0, stop - limit):stop])
    else:
        page = matched[offset:offset + limit]
    items = []
    for r in page:
        item = r._asdict()
        del item["words"]
        item["marks"] = list(r.marks)
        items.append(item)
    return {"items": items, "withheld": withheld, "subjects": list(subjects), "total": total,
            "matched": len(matched), "offset": offset, "revision": revision}


def _known(ws, sid, fenced):
    """The capture and meta of one photo or clip the person may be shown."""
    if not SOURCE_ID_RE.fullmatch(sid or ""):
        raise CollatorError("not found")
    item = media._state(ws, sid).get(sid)
    if item is None:
        raise CollatorError("not found")
    meta = sources.load_meta(ws, sid)
    if _held(ws, meta) and (not fenced or ws.profile.view_key):
        raise CollatorError("not found")
    return item, meta


def _beside(ws, sid, fenced) -> list:
    """The photo a person placed this microscope image with, or the microscope images placed with this photo."""
    out = []
    state = media_catalog.related(ws, sid)
    for other in photo_pairs.beside(state, sid):
        meta = sources.load_meta(ws, other)
        if (fenced and not ws.profile.view_key) or not _held(ws, meta):
            capture = state[other]["capture"]
            out.append({"id": other, "name": meta["original_name"], **{key: capture[key] for key in ("width", "height")},
                        "kind": capture["media_type"], "taken": capture["captured_at"]})
    return out


def detail(ws, sid, fenced=False) -> dict:
    item, meta = _known(ws, sid, fenced)
    capture, names = item["capture"], media.names(ws)
    frames = []
    for frame in item["frames"].values():
        rows = [{"id": row["id"], "label": row.get("label"), "box": row.get("box"), "status": row.get("status"),
                 "beside": _noted({**row, "label": None}), "recorded": row.get("recorded", {}).get("label")}
                for row in (media.called(row, names) for row in frame["observations"])]
        frames.append({"time_ms": frame.get("time_ms"), "description": _said(frame.get("description")), "observations": rows})
    frames.sort(key=lambda f: f["time_ms"] or 0)
    try:
        if capture["media_type"] == "video":
            with playback.Clip(ws, sid, meta) as file:
                size = os.fstat(file.fileno()).st_size
        else:
            size = sources.verified_original(ws, meta).stat().st_size
    except OSError:
        raise CollatorError("not found") from None
    return {"id": sid, "name": meta["original_name"], "kind": capture["media_type"], "taken": capture["captured_at"],
            "called": addons.called(capture["modality"]) if capture.get("modality") else None,
            "date_source": capture.get("date_source"), "subject": capture["subject"], "width": capture["width"],
            "height": capture["height"], "ms": capture.get("duration_ms"), "marks": meta["fences"], "sha256": meta["sha256"],
            "size": size, "frames": frames, "beside": _beside(ws, sid, fenced), "mistake": bool(item.get("mistake")),
            "speech": [s for heard in item.get("speech", {}).values() for s in heard["segments"]]}


def _decode(ws, sid, meta, capture, side) -> bytes:
    original = sources.verified_original(ws, meta)
    moments = OPENING if capture["media_type"] == "video" else (None,)
    with _decoding:
        for at in moments:
            try:
                view = media.visual.view(original, at, side)
                break
            except CollatorError:
                if at == moments[-1]:
                    raise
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
    try:
        file = playback.Clip(ws, sid, meta)
    except OSError:
        raise CollatorError("not found") from None
    return file, TYPES.get(file.path.suffix.lower(), "application/octet-stream")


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
.br-cell .br-mistake { inset: 4px auto auto 4px; }
.br-view { position: fixed; inset: 0; z-index: 20; display: grid; grid-template-rows: auto 1fr; background: var(--plane); }
body:has(.br-view) #msg:not(:empty) { position: fixed; z-index: 21; left: 0; right: 0; bottom: 0; margin: 0; padding: 8px 12px; background: var(--plane); }
.br-view header { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 8px 12px; border-bottom: 1px solid var(--ring); }
.br-view header .grow { flex: 1; }
.br-body { display: flex; min-height: 0; }
.br-stages { flex: 1; display: flex; gap: 2px; min-width: 0; min-height: 0; }
.br-stage { flex: 1; position: relative; overflow: hidden; touch-action: none; cursor: grab; background: #000; }
.br-pan { position: absolute; left: 0; top: 0; transform-origin: 0 0; }
.br-pan img, .br-pan video { display: block; width: 100%; height: 100%; }
.br-pan img { pointer-events: none; }
.br-box { position: absolute; border: var(--px, 1px) solid #fff; outline: var(--px, 1px) solid var(--brand); }
.br-info { width: 320px; flex: none; overflow: auto; padding: 10px 14px; border-left: 1px solid var(--ring); font-size: 13px; overflow-wrap: anywhere; }
@media (max-width: 760px) {
  .br-view header button { padding-inline: 8px; }
  .br-body { flex-direction: column; }
  .br-info { width: auto; max-height: 35vh; border-left: 0; }
}
"""

JS = r"""
// Browse: every photo and clip in a grid by month, and a viewer with zoom, pan, turning, areas, labels, details, a slideshow, and two side by side.
const BR = {picked: new Set(), filters: {q: "", kind: "", subject: "", from: "", to: "", order: "old"}, size: 160, fenced: false, boxes: false, info: true};
// A microscope image goes by the word it was registered with, which can be a field's own name for it.
const brCap = text => text[0].toUpperCase() + text.slice(1);
const brWords = rows => [...new Set(rows.map(r => r.modality || "microscope"))].join(" and ");
const brUrl = (kind, id) => { const u = scopedUrl("/views/" + kind + "-" + id); u.searchParams.set("t", TOKEN); if (BR.fenced) u.searchParams.set("fenced", "1"); return u.href; };
const brDay = t => t ? t.slice(0, 10) : "";
const brMonth = t => t ? new Date(+t.slice(0, 4), +t.slice(5, 7) - 1, 1).toLocaleDateString(undefined, {month: "long", year: "numeric"}) : "No date";
const brTime = ms => ms == null ? "" : Math.floor(ms / 60000) + ":" + String(Math.floor(ms / 1000) % 60).padStart(2, "0");
// Older engines return the complete list, including the words to search.
function brChoose(items, f) {
  const words = f.q.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const rows = items.filter(r => (!f.kind || r.kind === f.kind) && (!f.subject || r.subject === f.subject)
    && (!f.from || (r.taken && brDay(r.taken) >= f.from)) && (!f.to || (r.taken && brDay(r.taken) <= f.to))
    && words.every(w => (r.words + " " + r.name.toLocaleLowerCase()).includes(w)));
  return f.order === "new" ? rows.reverse() : rows;
}
const BR_LIMIT = 200;
const brMistakeText = marked => marked ? "Restore to map" : "Hide as mistake";
function brPages(first, read, changed) {
  // The viewer can wrap to the last page without reading every intervening page into the grid.
  const rows = [...first.items];
  const pending = new Map();
  let last = first;
  const page = async offset => {
    if (last.offset === offset) return last.items;
    if (!pending.has(offset)) pending.set(offset, read(offset, first.revision).finally(() => pending.delete(offset)));
    const d = await pending.get(offset);
    if (d.revision !== first.revision || d.offset !== offset || !d.items.length) { changed(); return null; }
    last = d;
    return d.items;
  };
  return {rows, matched: first.matched,
    async next() {
      const offset = rows.length, items = await page(offset);
      if (rows.length !== offset) return null;
      if (items) rows.push(...items);
      return items;
    },
    async at(index) {
      if (rows[index]) return rows[index];
      const offset = index - index % BR_LIMIT, items = await page(offset);
      return items && items[index - offset];
    }};
}
function brMonths(rows) {
  const parts = [];
  for (const r of rows) {
    const month = r.taken ? r.taken.slice(0, 7) : "", last = parts[parts.length - 1];
    if (!last || last.month !== month) parts.push({month, title: brMonth(r.taken), rows: [r]});
    else last.rows.push(r);
  }
  return parts;
}
async function browseView() {
  const {top, v} = tab("browse"), root = el("div", "br"); v.append(root);
  const bar = el("div", "br-bar"), count = el("span", "muted");
  count.setAttribute("role", "status");
  let turn = 0, timer, legacy, shown = [];
  const control = (tag, key, label, props) => { const c = el(tag); Object.assign(c, props); c.setAttribute("aria-label", label); c.value = BR.filters[key];
    c.oninput = () => { BR.filters[key] = c.value; return draw(key === "q"); }; bar.append(c); return c; };
  const options = (select, pairs) => pairs.forEach(([value, text]) => { const o = el("option", "", text); o.value = value; select.append(o); });
  control("input", "q", "Search names, descriptions and speech", {type: "search", placeholder: "Search names, descriptions, speech"});
  const kind = control("select", "kind", "Kind", {}); options(kind, [["", "Photos and clips"], ["image", "Photos"], ["video", "Clips"]]); kind.value = BR.filters.kind;
  const subject = control("select", "subject", "Subject", {}); subject.hidden = true;
  control("input", "from", "From date", {type: "date"}); control("input", "to", "To date", {type: "date"});
  const order = control("select", "order", "Order", {}); options(order, [["old", "Oldest first"], ["new", "Newest first"]]); order.value = BR.filters.order;
  const size = el("input"); size.type = "range"; size.min = 90; size.max = 360; size.value = BR.size; size.setAttribute("aria-label", "Thumbnail size");
  size.oninput = () => { BR.size = +size.value; grid.size(); }; bar.append(size);
  const compare = el("button", "", "Compare two"); compare.title = "Command-click two pictures to compare them"; compare.disabled = true;
  compare.onclick = () => brOpen(shown.filter(r => BR.picked.has(r.id)), 0, true); bar.append(compare, count);
  const fence = el("button"); fence.hidden = true;
  fence.onclick = () => { BR.fenced = !BR.fenced; browseView(); }; bar.append(fence);
  const label = el("div", "lb-form"); top.append(bar, label);
  // The viewer can reach a picture before the grid has loaded its page.
  const saved = new Map(), choices = el("span", "row");
  const marked = row => saved.get(row.id) ?? row.mistake;
  const reflect = (ids, hidden) => {
    for (const id of ids) {
      saved.set(id, hidden);
      const badge = root.querySelector('.br-cell[data-id="' + id + '"] .br-mistake');
      if (badge) badge.hidden = !hidden;
    }
    if (ids.some(id => BR.picked.has(id))) drawChoices();
  };
  const setMistake = async (ids, hidden, pickedButton) => {
    say("");
    try { await post("/api/regions/mistakes", {ids, hidden, fenced: BR.fenced}); }
    catch (e) { if (root.isConnected) say(e.message); return; }
    if (!root.isConnected) return;
    if (pickedButton?.isConnected) { BR.picked.clear(); grid.repick(); }
    reflect(ids, hidden);
  };
  const mistakes = STATE.workspace.regions ? {marked, reflect, setMistake} : null;
  function drawChoices() {
    choices.replaceChildren();
    const picked = shown.filter(r => BR.picked.has(r.id));
    for (const markedNow of [false, true]) {
      const ids = picked.filter(r => marked(r) === markedNow).map(r => r.id);
      if (!ids.length) continue;
      const b = el("button", "", brMistakeText(markedNow) + (ids.length === picked.length ? "" : " (" + ids.length + ")"));
      b.onclick = async () => { b.disabled = true; await setMistake(ids, !markedNow, b); b.disabled = false; };
      choices.append(b);
    }
  }
  const grid = brGrid(v, root, () => {
    const n = BR.picked.size; compare.disabled = n !== 2; label.replaceChildren(); if (!n || !(STATE.workspace.labels || mistakes)) return;
    const none = el("button", "", "Pick none"); none.onclick = () => { BR.picked.clear(); grid.repick(); };
    label.append(el("span", "", lbMany(n, "picture") + " picked"));
    if (STATE.workspace.labels) label.append(lbAdder(async name => {
      const ids = [...BR.picked], d = await post("/api/labels/add", {ids, label: name, fenced: BR.fenced});
      if (!root.isConnected) return;
      if (legacy) legacy.items.forEach(r => { if (ids.includes(r.id)) r.words += " " + d.label.toLocaleLowerCase(); });
      BR.picked.clear(); grid.repick();
      label.replaceChildren(el("span", "muted", "“" + d.label + "” added to " + lbMany(d.added.length, "picture") + (d.already ? "; " + d.already + " had it" : "") + "."));
    }));
    if (mistakes) { drawChoices(); label.append(choices); }
    label.append(none);
  }, mistakes);
  const draw = (typing = false) => {
    const mine = ++turn, here = () => mine === turn && root.isConnected;
    clearTimeout(timer); say(""); BR.picked.clear(); saved.clear(); compare.disabled = true; label.replaceChildren();
    grid.draw([]); count.textContent = "Reading the photos…";
    const filters = {...BR.filters, ...(BR.fenced ? {fenced: 1} : {})};
    const read = (offset, revision) => api("/api/browse?" + new URLSearchParams({...filters, limit: BR_LIMIT, offset,
      ...(revision == null ? {} : {revision})}));
    const changed = () => { if (here()) { draw(); say("The list changed. Showing it from the beginning."); } };
    const load = async () => {
      if (!here()) return;
      let d;
      try { d = legacy || await read(0); }
      catch (e) {
        if (here()) { const retry = el("button", "", "Try again"); retry.onclick = () => draw(); count.replaceChildren(e.message + " ", retry); }
        return;
      }
      if (!here()) return;
      const subjects = d.subjects || [...new Set(d.items.map(r => r.subject))].sort();
      if (filters.subject && !subjects.includes(filters.subject)) { BR.filters.subject = ""; return draw(); }
      subject.hidden = subjects.length < 2 && !filters.subject;
      subject.replaceChildren(); options(subject, [["", "All subjects"], ...subjects.map(x => [x, x])]); subject.value = filters.subject;
      fence.hidden = !d.withheld && !BR.fenced; fence.textContent = BR.fenced ? "Hide fenced" : "Show " + d.withheld + " fenced";
      const pages = d.matched == null ? null : brPages(d, read, changed);
      if (!pages) legacy = d;
      shown = pages ? pages.rows : brChoose(d.items, filters);
      count.textContent = (pages ? d.matched : shown.length) + " of " + (pages ? d.total : d.items.length);
      grid.draw(brMonths(shown), 0, shown, pages);
    };
    if (typing && !legacy) timer = setTimeout(load, 180); else return load();
  };
  return draw();
}
// Pictures under titles, drawn a few hundred at a time as the scroller `v` comes near the end. Opened, one steps through its own
// section, or through `all`. With `picks`, a command-click picks pictures, and `picks` is told of each change.
function brGrid(v, box = v, picks = null, action = null) {
  const grid = el("div"), more = el("div"); box.append(grid, more); grid.style.setProperty("--br-size", BR.size + "px");
  let parts = [], every = null, pages = null, part = 0, next = 0, before = 0, cells = null;
  const cell = (r, rows, at) => {
    const c = el("button", "br-cell"); c.title = r.name + (r.taken ? " · " + r.taken.replace("T", " ").slice(0, 16) : ""); c.dataset.id = r.id;
    const img = el("img"); img.loading = "lazy"; img.alt = r.name; img.src = brUrl("thumb", r.id); c.append(img);
    if (action?.marked && typeof r.mistake === "boolean") {
      const badge = el("small", "br-mistake", "Mistake"); badge.hidden = !action.marked(r); c.append(badge);
    }
    if (r.kind === "video") c.append(el("small", "", "▶ " + brTime(r.ms)));
    if (r.note) c.append(el("i", "", r.note));
    if (picks && BR.picked.has(r.id)) c.classList.add("picked");
    c.onclick = e => {
      if (!picks || !(e.metaKey || e.ctrlKey || e.shiftKey)) return brOpen(rows, at, false, action, pages);
      if (!BR.picked.delete(r.id)) BR.picked.add(r.id);
      c.classList.toggle("picked", BR.picked.has(r.id)); picks();
    };
    return c;
  };
  const fill = (n = 200) => {
    while (n > 0 && part < parts.length) {
      const p = parts[part];
      if (!next && !(pages && part && parts[part - 1].month === p.month)) { cells = el("div", "br-grid"); grid.append(el("div", "br-month", p.title), cells); }
      if (next < p.rows.length) {
        cells.append(every ? cell(p.rows[next], every, before + next) : cell(p.rows[next], p.rows, next)); next++; n--;
      }
      if (next >= p.rows.length) { part++; before += next; next = 0; }
    }
  };
  const watch = new IntersectionObserver(seen => {
    if (!more.isConnected) return watch.disconnect();
    if (!seen[seen.length - 1].isIntersecting) return;
    watch.unobserve(more);
    if (part < parts.length) { fill(); observe(); }
    else if (pages && every.length < pages.matched) return extend(pages);
  }, {root: v, rootMargin: "800px"});
  const observe = () => { if (part < parts.length || (pages && every.length < pages.matched)) watch.observe(more); };
  const extend = async source => {
    more.textContent = "Reading more photos…";
    try {
      const rows = await source.next();
      if (source !== pages || !more.isConnected || !rows) return;
      more.replaceChildren(); parts.push(...brMonths(rows)); fill(); observe();
    } catch (e) {
      if (source !== pages || !more.isConnected) return;
      const retry = el("button", "", "Try again"); retry.onclick = () => extend(source); more.replaceChildren(e.message + " ", retry);
    }
  };
  return {
    draw(sections, atLeast = 0, all = null, source = null) {
      watch.disconnect(); more.replaceChildren(); parts = sections; every = all; pages = source; part = next = before = 0;
      grid.replaceChildren(); v.scrollTop = 0; fill(Math.max(200, atLeast)); observe();
    },
    size() { grid.style.setProperty("--br-size", BR.size + "px"); },
    repick() { grid.querySelectorAll(".br-cell").forEach(c => c.classList.toggle("picked", BR.picked.has(c.dataset.id))); picks(); },
  };
}
// The viewer. A picture is laid out at its own pixel size and moved by one transform: scale k, a turn, and an offset.
const brBox = (b, [l, t, w, h]) => Object.assign(b.style, {left: l * 100 + "%", top: t * 100 + "%", width: w * 100 + "%", height: h * 100 + "%"});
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
  s.draw = () => { pan.style.setProperty("--px", 1.5 / s.k + "px"); pan.style.transform = `translate(${s.x}px, ${s.y}px) scale(${s.k}) translate(${s.w / 2}px, ${s.h / 2}px) rotate(${s.turn}deg) translate(${-s.w / 2}px, ${-s.h / 2}px)`; };
  s.fit = () => { const side = s.turn % 180 !== 0, w = side ? s.h : s.w, h = side ? s.w : s.h; s.k = Math.min(stage.clientWidth / w, stage.clientHeight / h) || 1;
    s.x = (stage.clientWidth - s.w * s.k) / 2; s.y = (stage.clientHeight - s.h * s.k) / 2; s.fitted = true; s.draw(); };
  s.zoom = (factor, cx = stage.clientWidth / 2, cy = stage.clientHeight / 2) => { const k = Math.min(16, Math.max(.02, s.k * factor));
    s.x = cx - (cx - s.x) * k / s.k; s.y = cy - (cy - s.y) * k / s.k; s.k = k; s.fitted = false; s.draw(); };
  stage.addEventListener("wheel", e => { if (row.kind === "video") return; e.preventDefault(); const box = stage.getBoundingClientRect(); s.zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .002)), e.clientX - box.left, e.clientY - box.top); }, {passive: false});
  s.place = e => {  // where on the picture, in fractions of it, however it is moved and turned
    const r = stage.getBoundingClientRect(), dx = (e.clientX - r.left - s.x) / s.k - s.w / 2, dy = (e.clientY - r.top - s.y) / s.k - s.h / 2, a = -s.turn * Math.PI / 180;
    return [dx * Math.cos(a) - dy * Math.sin(a) + s.w / 2, dx * Math.sin(a) + dy * Math.cos(a) + s.h / 2].map((x, i) => Math.min(1, Math.max(0, x / (i ? s.h : s.w)))); };
  s.unmark = () => { s.marking = s.box = null; stage.classList.remove("marking"); pan.querySelectorAll(".br-box.new").forEach(b => b.remove()); };
  s.mark = done => { s.unmark(); s.marking = done; stage.classList.add("marking"); };
  if (row.kind !== "video") {
    stage.onpointerdown = e => { stage.setPointerCapture(e.pointerId); let px = e.clientX, py = e.clientY;
      if (s.marking) {
        const from = s.place(e), done = s.marking; s.mark(done); const b = el("div", "br-box new"); pan.append(b);
        stage.onpointermove = m => { const to = s.place(m); s.box = [0, 1].map(i => Math.min(from[i], to[i])).concat([0, 1].map(i => Math.abs(from[i] - to[i]))); brBox(b, s.box); };
        stage.onpointerup = stage.onpointercancel = u => { stage.onpointermove = null;
          if (u.type === "pointercancel" || !s.box || Math.hypot(u.clientX - px, u.clientY - py) < 5 || s.box[2] <= 0 || s.box[3] <= 0) return s.mark(done);  // a slip of the hand marks nothing
          const box = s.box; s.marking = null; stage.classList.remove("marking"); done(box); };
        return;
      }
      stage.onpointermove = m => { s.x += m.clientX - px; s.y += m.clientY - py; px = m.clientX; py = m.clientY; s.fitted = false; s.draw(); };
      stage.onpointerup = stage.onpointercancel = () => { stage.onpointermove = null; }; };
    stage.ondblclick = e => { if (!s.fitted) return s.fit(); const box = stage.getBoundingClientRect(); s.zoom(1 / s.k, e.clientX - box.left, e.clientY - box.top); };
  }
  return s;
}
function brOpen(rows, at, pair = false, action = null, pages = null) {
  const view = el("div", "br-view"), head = el("header"), body = el("div", "br-body"), stages = el("div", "br-stages"), info = el("aside", "br-info"), title = el("strong");
  view.setAttribute("role", "dialog"); view.setAttribute("aria-modal", "true"); body.append(stages, info); view.append(head, body);
  let shown = [], show = 0, timer = null;
  let relabeled = false;
  const stop = () => { clearInterval(timer); timer = null; play.textContent = "Slideshow"; };
  const close = () => { stop(); sizes.disconnect(); document.removeEventListener("keydown", keys); window.removeEventListener("hashchange", close); view.remove();
    if (relabeled && LB.again && document.querySelector("#view .lb")) LB.again();
    if (relabeled && RG.again && document.querySelector("#view .rg")) RG.again(); };
  const refit = () => shown.forEach(s => s.fitted && s.fit());
  const sizes = new ResizeObserver(refit);
  const total = pages ? pages.matched : rows.length;
  let target = at, moving = 0;
  const step = async n => {
    if (pair) return;
    const turn = ++moving, index = target = (target + n + total) % total;
    try {
      const row = rows[index] || await pages.at(index);
      if (turn !== moving || !view.isConnected) return;
      if (!row) return close();
      at = index; draw(row);
    } catch (e) {
      if (turn === moving && view.isConnected) { target = at; stop(); say(e.message); }
    }
  };
  const boxes = (s, d) => { s.pan.querySelectorAll(".br-box:not(.new)").forEach(b => b.remove()); if (!BR.boxes || s.row.kind === "video" || !d) return;
    for (const f of d.frames) for (const o of f.observations) { if (!o.box || o.status === "rejected") continue; const b = el("div", "br-box"); brBox(b, o.box); b.title = o.label || ""; s.pan.append(b); } };
  const relabel = async (s, path, body) => {  // what was said is on the page as soon as it is in the record
    const d = await post(path, {...body, fenced: BR.fenced}), name = path.endsWith("add") ? d.label : body.label; relabeled = true;
    if (name && s.row.words != null) s.row.words += " " + name.toLocaleLowerCase();
    if (s.stage.isConnected) {
      const now = await api("/api/browse/item?id=" + s.row.id + (BR.fenced ? "&fenced=1" : "")), typing = !document.activeElement || document.activeElement === document.body || s.part.contains(document.activeElement);
      s.detail = now; details(s); boxes(s, now);
      const next = typing && (path.endsWith("add") ? s.part.querySelector(".lb-in input") : [...s.part.querySelectorAll(".br-label")].find(x => x.dataset.id === body.id)?.querySelector("button")); if (next) next.focus({preventScroll: true});
    }
    return d; };
  const oneLabel = (s, f, o) => {
    const item = el("div", "br-label"); item.dataset.id = o.id; const head = el("div"), act = el("div", "row"), settle = (decision, label) => relabel(s, "/api/labels/settle", {id: o.id, decision, label});
    if (o.label && STATE.workspace.labels) { const a = el("a", "", o.label); a.href = "#labels/" + encodeURIComponent(o.label); a.title = "Every photo with this label"; a.onclick = close; head.append(a); } else head.append(el("span", "", o.label || "(no label)"));
    if (o.recorded) head.append(el("span", "muted", " · recorded as “" + o.recorded + "”"));
    head.append(el("span", "muted", [o.beside && " · " + o.beside, s.row.kind === "video" && f.time_ms != null && " · at " + brTime(f.time_ms), o.status === "reviewed" ? " · confirmed" : o.status === "draft" ? " · suggested" : ""].filter(Boolean).join("")));
    item.append(head); if (!STATE.workspace.labels) return item;
    const button = (text, run) => { const b = el("button", "", text); b.onclick = async () => { b.disabled = true; say(""); try { await run(); } catch (e) { say(e.message); b.disabled = false; } }; act.append(b); };
    if (o.status !== "reviewed") button("Confirm", () => settle("reviewed"));
    button("Change", async () => { const change = lbAdder(name => settle("reviewed", name)), input = change.querySelector("input"); input.value = o.label || ""; input.setAttribute("aria-label", "Label"); change.querySelector(".btn").textContent = "Save"; act.replaceWith(change); input.focus(); input.select(); });
    if (o.status !== "rejected") button("Remove", () => settle("rejected"));
    item.append(act); return item;
  };
  const details = s => {
    const d = s.detail, at = info.scrollTop, part = el("section"); if (s.part) s.part.replaceWith(part); else info.append(part); s.part = part;
    const line = (k, x) => { if (x) { const p = el("p"); p.append(el("span", "muted", k + " "), el("span", "", x)); part.append(p); } };
    part.append(el("h3", "", d.name)); line("Taken", d.taken ? d.taken.replace("T", " ") + " (" + d.date_source + ")" : "unknown"); line("Subject", d.subject); line("Kind", d.called && brCap(d.called));
    line("Size", d.width + " × " + d.height + ", " + (d.size / 1048576).toFixed(1) + " MB" + (d.ms ? ", " + brTime(d.ms) : "")); line("Marked", (d.marks || []).join(", ")); line("Source", d.id);
    const trace = traceLink(d.id, "Open its trace"); trace.addEventListener("click", close); part.append(trace);
    if ((d.beside || []).length) { const many = d.beside.length > 6, all = el(many ? "details" : "div"); if (many) all.append(el("summary", "", lbMany(d.beside.length, "picture"))); part.append(el("h3", "", "Goes with"), all); d.beside.forEach(o => { const a = el("a", "", o.name); a.href = "#matches"; a.onclick = e => { e.preventDefault(); close(); brOpen([o], 0); }; const p = el("p"); p.append(a); all.append(p); }); }
    part.append(el("h3", "", "Labels"));
    if (STATE.workspace.labels) {
      const spot = el("button", "", "On a spot"), told = el("p", "muted"), form = lbAdder(async (label, region) => {
        const body = {ids: [d.id], label, region}; if (s.box) body.box = s.box; if (d.kind === "video") body.time_ms = Math.round(s.pan.querySelector("video").currentTime * 1000);
        await relabel(s, "/api/labels/add", body); s.unmark(); }, true);
      spot.type = "button"; spot.title = "Mark the place the label is about (M)"; spot.className = "br-spot"; s.unmark();
      spot.onclick = () => { if (s.marking || s.box) { s.unmark(); spot.setAttribute("aria-pressed", "false"); told.textContent = ""; return; }
        spot.setAttribute("aria-pressed", "true"); told.textContent = "Drag across the picture to mark the spot."; s.mark(() => { told.textContent = "The spot is marked. Now name it."; form.querySelector("input").focus(); }); };
      if (d.kind === "video") told.textContent = "A label is given to the moment shown."; else form.append(spot);
      part.append(form, told);
    }
    const aside = [];
    for (const f of d.frames) for (const o of f.observations) { const item = oneLabel(s, f, o); if (o.status === "rejected") aside.push(item); else part.append(item); }
    if (aside.length) { const more = el("details"); more.append(el("summary", "muted", "Removed (" + aside.length + ")"), ...aside); part.append(more); }
    const said = d.frames.filter(f => f.description); if (said.length) part.append(el("h3", "", "Described")); said.forEach(f => part.append(el("p", "", f.description)));
    if (d.speech.length) { part.append(el("h3", "", "Spoken")); d.speech.forEach(x => part.append(el("div", "item", brTime(x.start_ms) + "  " + x.text))); }
    info.scrollTop = at;
  };
  const draw = async (row = rows[at]) => {
    const turn = ++show, now = pair ? rows : [row];
    say(""); stages.innerHTML = ""; info.innerHTML = ""; shown = now.map(brStage); shown.forEach(s => stages.append(s.stage)); shown.forEach(s => s.fit());
    title.textContent = pair ? now.map(r => r.name).join("  ·  ") : (at + 1) + " / " + total + "  ·  " + now[0].name + "  ·  " + (now[0].taken ? now[0].taken.slice(0, 10) : "no date");
    updateMistake();
    info.classList.toggle("hidden", !BR.info);
    if (!pair) for (const n of [1, -1]) { const r = rows[(at + n + total) % total]; if (r && r.kind !== "video") new Image().src = brUrl("large", r.id); }
    for (const s of shown) {
      const before = mistake && action.marked(s.row);
      try {
        const d = await api("/api/browse/item?id=" + s.row.id + (BR.fenced ? "&fenced=1" : ""));
        if (turn !== show || !view.isConnected) return;
        if (mistake && typeof d.mistake === "boolean" && d.mistake !== before && action.marked(s.row) === before) {
          action.reflect([s.row.id], d.mistake); updateMistake();
        }
        s.detail = d; details(s); boxes(s, d);
      } catch (e) { say(e.message); }
    }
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
  if (action?.run && !pair) button(action.text, action.text, () => { const row = shown[0].row; close(); action.run(row.id); });
  const mistake = action?.setMistake && !pair ? button("", "", async () => {
    const row = shown[0].row;
    stop(); mistake.disabled = true;
    await action.setMistake([row.id], !action.marked(row));
    mistake.disabled = false; updateMistake();
  }) : null;
  function updateMistake() {
    if (!mistake) return;
    const row = shown[0].row, marked = action.marked(row);
    mistake.hidden = typeof marked !== "boolean";
    mistake.textContent = brMistakeText(marked); mistake.setAttribute("aria-label", mistake.textContent);
    mistake.title = marked ? "Restore to map" : row.kind === "video" ? "Hide the whole clip from the map" : "Hide this photo from the map";
  }
  button("Close", "Close (Esc)", close);
  const keys = e => {
    if (e.metaKey || e.ctrlKey || e.altKey || e.target.tagName === "VIDEO") return;
    if (e.target.tagName === "INPUT") { if (e.key === "Escape") { e.preventDefault(); e.target.blur(); } return; }
    if (e.target.closest("button, a, summary") && e.key === " ") return;  // the space bar presses what has the keyboard
    if (e.key === "l" || e.key === "m") { const to = info.querySelector(e.key === "l" ? ".lb-in input" : ".br-spot"); if (!to) return; e.preventDefault(); if (!BR.info) { BR.info = true; info.classList.remove("hidden"); refit(); } if (e.key === "l") to.focus(); else to.click(); return; }
    if (e.key === "Escape") { const marked = shown.filter(s => s.marking || s.box); if (marked.length) { e.preventDefault(); marked.forEach(s => s.part.querySelector(".br-spot").click()); return; } }
    const press = {ArrowLeft: "‹", ArrowRight: "›", "+": "+", "=": "+", "-": "−", "0": "Fit", "1": "100%", r: "Turn", a: "Areas", i: "Details", f: "Full screen", " ": "Slideshow", Escape: "Close"}[e.key];
    if (!press) return;
    e.preventDefault();
    const b = [...head.querySelectorAll("button")].find(x => x.textContent === press || (press === "Slideshow" && x === play)); if (b) b.click();
  };
  info.addEventListener("focusin", e => { if (e.target.tagName === "INPUT") stop(); });  // a slideshow does not turn the page on someone typing
  document.addEventListener("keydown", keys); window.addEventListener("hashchange", close);
  document.body.append(view); sizes.observe(stages); draw();
}
"""
