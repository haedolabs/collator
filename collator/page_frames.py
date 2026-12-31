"""Two days' clips over one place, side by side, in a site open on the page's Regions tab.

photo_sweeps.py lays each video out and makes it. The page says what it wants to see, two days, which of their passes, and
how they are drawn, and is told the video that shows this: its name, whether it is there yet, and which moment of which clip
stands when. A site plays them where the picture stepped through stands. Beside a day's pictures it shows the best frames of
that day's clips (photo_frames.best). What a fence holds back is left out, as in Browse.
"""
from __future__ import annotations

import re
import threading

from . import CollatorError, page_browse, page_lapse, page_results, page_sites, photo_fits, photo_frames, photo_lapse, photo_sites, photo_sweeps

VIDEO = re.compile(r"/views/(site-[0-9a-f]{12})-sweep-([0-9a-f]{16})\.mp4")
FILM = re.compile(r"side-by-side-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}(?:-[0-9]+)?-[0-9a-f]{8}\.mp4")
MARK = re.compile(r"[0-9a-f]{16}")
_BEST, _BEST_LOCK = {}, threading.Lock()  # the best frames of the days looked at last


def brief(ws, site) -> dict | None:
    """What an open site says of its clips, or None where none passes over its place."""
    try:
        found = photo_sweeps.days(ws, site)
        return {"days": len(found["days"]), "waits": found["waits"]} if found["days"] or found["waits"] else None
    except Exception:  # noqa: BLE001 - clips that cannot be read never take the site with them
        return None


def _best(ws, site, day) -> list:
    """The best frames of a day's clips. Each picture of them is asked for by itself, so they are kept for a while."""
    key = str(ws.cache_dir), site["id"], day, photo_frames.mark(ws, site)
    with _BEST_LOCK:
        if key in _BEST:
            return _BEST[key]
    found = photo_frames.best(ws, site, day)
    with _BEST_LOCK:
        while len(_BEST) >= 32:
            _BEST.pop(next(iter(_BEST)))
        _BEST[key] = found
    return found


def _shown_still(ws, site, view) -> dict | None:
    """The frame the time-lapse shows may lie between the ones shortlisted for the page."""
    sid, ms = photo_fits.parse_view(view)
    days = {row["day"] for row in site["views"] if row["source"] == sid and row["kind"] == "still"}
    if ms is None or not days:
        return None
    kept = photo_lapse._standing(ws, site)
    if kept and any(row["view"] == view for row in kept["pictures"]):
        frame = kept["stills"].get(view)
        if frame and frame["day"] in days and frame["view"] == view and frame["source"] == sid and frame["at_ms"] == ms:
            return {**frame, "pixels": None, "own": False, "plainer": False}
    return None


def stills(ws, asked) -> dict:
    """The best frames of one day's clips over a site's place, and the `order` in which the day's pictures are shown beside
    each other, each once: the one its time-lapse shows (`shown`, or None), the photo that the site has lined up for the day
    (`photo`, or None), then the frames as photo_frames.best has them."""
    day = asked.get("day")
    if not isinstance(day, str) or not page_lapse.DAY.fullmatch(day):
        raise CollatorError("Choose a day of the site.")
    site, _ = page_sites._site(ws, asked.get("site", ""), _flag(asked.get("fenced")))
    here = {view["source"] for view in site["views"]}
    found = [one for one in _best(ws, site, day) if one["source"] in here]
    photo = next((one["after"] for one in found if one["after"] and photo_fits.parse_view(one["after"])[0] in here), None)
    known = {row["view"] for row in (*site["views"], *found)}
    picture = next((row for row in (photo_lapse.of(ws, site) or {}).get("pictures", ()) if row["day"] == day), None)
    shown = picture["view"] if picture and picture["view"] in known else None
    if not shown and picture and picture.get("frame"):
        frame = _shown_still(ws, site, picture["view"])
        if frame and frame["day"] == day:
            shown = frame["view"]
            found.insert(0, frame)
    return {"id": site["id"], "day": day, "photo": photo, "shown": shown, "order": list(dict.fromkeys(view for view in (shown, photo, *(one["view"] for one in found)) if view)),
            "stills": [{key: one[key] for key in ("view", "source", "at_ms", "kind", "day", "when", "fit", "pixels", "own", "plainer")} for one in found]}


def still(ws, site, view) -> dict | None:
    """One of those frames by its name, or None."""
    sid = photo_fits.parse_view(view)[0]
    days = sorted({row["day"] for row in site["views"] if row["source"] == sid and row["day"]})
    return next((one for day in days for one in _best(ws, site, day) if one["view"] == view), None) or _shown_still(ws, site, view)


def _flag(value) -> bool:
    return value is True or value == "1"


def _plan(ws, site, asked) -> dict:
    day, other, pair = (asked.get(key) or None for key in ("day", "other", "pair"))
    if any(value is not None and (not isinstance(value, str) or not page_lapse.DAY.fullmatch(value)) for value in (day, other)):
        raise CollatorError("Choose two days of the site.")
    return photo_sweeps.plan(ws, site, day, other, pair if isinstance(pair, str) else None, asked.get("how") or photo_sweeps.STEADIED, _flag(asked.get("apart")))


def one(ws, asked) -> dict:
    """The video that shows two days of a site as asked. One that is not there is begun before the others that wait, and is
    `coming` until it is; where it cannot be made, `stopped` says why. Passes that wait to be lined up are begun as well,
    unless pictures are still being lined up, since where they lie may change."""
    site, number = page_sites._site(ws, asked.get("site", ""), _flag(asked.get("fenced")))
    lining = photo_sites.progress(ws)["running"]
    found = photo_sweeps.days(ws, site)
    if found["waits"] and not lining:
        lining = photo_frames.in_background(ws, [site], first=True)["running"]
        found = photo_sweeps.days(ws, site)
    base = {"id": site["id"], "number": number, "lining": bool(found["waits"] and lining)}
    if not found["days"]:
        if not found["waits"]:
            raise CollatorError("No clip passes over this place.")
        return {**base, "mark": None, "ready": False, "coming": False, "days": [], "waits": found["waits"]}
    planned = _plan(ws, site, asked)
    now = photo_sweeps.ask(ws, site, planned, again=_flag(asked.get("again")))
    if now["ready"]:  # the other way of drawing it is likely to be looked at next
        photo_sweeps.ask(ws, site, _plan(ws, site, {**asked, "day": planned["first"], "other": planned["second"], "pair": planned["pair"],
                                                    "how": photo_sweeps.FILMED if planned["how"] == photo_sweeps.STEADIED else photo_sweeps.STEADIED}), first=False)
    from . import sweep_coverage
    overlap = sweep_coverage.most(site, planned, now)
    return {**photo_sweeps.shown(planned), **base, **now, **({"overlap": overlap} if overlap else {})}


def video(ws, named, fenced=False):
    """The file of the video an address names, by its match with VIDEO."""
    site_id, mark = named.groups()
    found = photo_sweeps.kept(ws, mark)
    if not found:
        raise CollatorError("not found")
    path, said = found
    here = {view["source"] for view in page_sites._site(ws, site_id, fenced)[0]["views"]}
    for sid in said["sources"]:
        page_browse._known(ws, sid, fenced)
        if sid not in here:
            raise CollatorError("not found")
    return path


def film(ws, body) -> dict:
    """The video saved as it is shown, and the address that opens it."""
    mark = body.get("mark")
    if not isinstance(mark, str) or not MARK.fullmatch(mark):
        raise CollatorError("Choose the video to save.")
    site = page_sites._site(ws, body.get("site"), body.get("fenced") is True)[0]
    planned = _plan(ws, site, body)
    if planned["mark"] != mark:
        raise CollatorError("What this video shows has changed. Look at it again, and then save it.")
    made = photo_sweeps.film(ws, site, planned)
    return {**made, "open": "/exports/" + made["name"]}


def film_file(ws, name):
    """A video saved here, open for reading, by its name in this workspace's exports folder."""
    folder = ws.root / "exports"
    if not FILM.fullmatch(name) or (folder / name).is_symlink():
        raise CollatorError("not found")
    try:
        return page_results._open(folder, name)
    except (OSError, ValueError, RuntimeError):
        raise CollatorError("not found") from None


CSS = """
.sw { position: relative; display: block; margin: 0; overflow: hidden; background: var(--track); aspect-ratio: var(--shape, 2.01); width: min(100cqw, 100cqh * var(--shape, 2.01)); }
.si.sweeps .si-panes { position: relative; } .sw video { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; } .sw video.next { opacity: 0; }
.sw-day { position: absolute; z-index: 2; top: 8px; max-width: calc(50% - 20px); padding: 3px 9px; font-size: 14px; line-height: 1.35; color: #fff; background: rgba(0,0,0,.65); border-radius: 4px; pointer-events: none; }
.sw-day small { display: block; font-size: 12px; opacity: .85; font-variant-numeric: tabular-nums; } .sw-day:empty { display: none; } .sw-day.two { left: calc(50% + 10px); } .sw-day.one { left: 8px; }
.sw-wait { pointer-events: none; position: absolute; z-index: 2; left: 8px; bottom: 8px; padding: 2px 9px; font-size: 13px; color: #fff; background: rgba(0,0,0,.65); border-radius: 4px; } .sw-wait:empty { display: none; }
.sw-bar { flex: none; box-sizing: border-box; min-height: 147px; display: flex; flex-direction: column; gap: 8px; padding: 6px 16px 10px; }
.sw-row { display: flex; flex-wrap: wrap; gap: 8px 10px; align-items: center; } .sw-row label { display: inline-flex; gap: 6px; align-items: center; font-size: 13px; color: var(--muted); }
.sw-rail { width: 100%; margin: 4px 0; accent-color: var(--brand-text); } .sw-go { min-width: 70px; } .sw-save { min-width: 136px; } .sw-clock { min-width: 108px; font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }
.sw-film { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; margin-left: auto; font-size: 13px; } .sw-film:empty { display: none; } .sw-film small { color: var(--muted); overflow-wrap: anywhere; }
.sw-stills .lb-seg { margin-bottom: 6px; } .sw-stills .br-cell i.sw-detail-tag { background: var(--brand-text); color: var(--plane); } .sw-stills .sw-tag + i.sw-detail-tag { top: 15px; } .sw-stills .sw-crop:empty { display: none; }
.sw-coverage { padding-bottom: 8px; } .sw-coverage .sw-overlap { margin-bottom: 5px; }
.sw-stills { min-height: 118px; } .br-cell i.sw-tag { position: absolute; left: 0; right: 0; top: 0; bottom: auto; max-width: none; padding: 0; border-radius: 0; font-size: 10px; line-height: 15px; font-style: normal; text-align: center; white-space: nowrap; color: #fff; background: rgba(0,0,0,.65); } .sw-stills button:disabled, .sw-bar button:disabled, .sw-open:disabled { opacity: .45; } .sw-note { margin: 0; font-size: 13px; }
@media (max-width: 760px) { .si.sweeps .si-main { display: contents; } .si.sweeps .si-info { order: 2; } .sw-bar { min-height: 0; order: 1; }
  .si.sweeps .si-panes { position: sticky; top: 0; z-index: 3; height: auto; padding-top: 38px; container-type: inline-size; background: var(--plane); } .sw { width: min(100%, 46vh * var(--shape, 2.01)); margin: 0 auto; overflow: visible; }
  .sw-day { top: auto; bottom: calc(100% + 3px); max-width: calc(50% - 8px); padding: 0; font-size: 12px; line-height: 16px; white-space: nowrap; color: inherit; background: none; } .sw-day.two { left: calc(50% + 6px); } }
"""

JS = r"""
// Two days' clips over one place, side by side in one video, in a site's own view. Both sides are drawn into each picture of it, so they cannot drift apart.
const SW = {how: "steadied", speed: 1, apart: false, films: {}, picked: {}};
// What is shown is kept for the tab's session, so that a reload with the same site open comes back to it.
try { const was = JSON.parse(sessionStorage.getItem("sweeps") || "null"); if (was) { Object.assign(SW, {how: was.how === "filmed" ? "filmed" : "steadied", speed: [.25, .5, 2].includes(was.speed) ? was.speed : 1, apart: was.apart === true}); if (was.site && location.hash.endsWith("/" + was.site)) { SW.back = was.site; SW.picked[was.site] = was.shows || null; } } } catch (e) {}
function swKeep(site, d) { try { sessionStorage.setItem("sweeps", JSON.stringify({how: SW.how, speed: SW.speed, apart: SW.apart, site, shows: site && d && d.first ? {day: d.first, other: d.second, pair: d.pair} : site ? SW.picked[site] : null})); } catch (e) {} }
const SW_NOTE = {steadied: "Each frame is cut, turned and scaled to hold the place still. The edges can drift as the camera turns.", filmed: "The camera moves as it did. Each side is turned and scaled once, so that the place stands the same way on both."};
const SW_TIMED = "Match the movement of the two passes over the site", SW_APART = "Each clip plays whole, and the shorter one begins again until the longer one ends";
const swClock = ms => Math.floor(ms / 60000) + ":" + (Math.floor(ms / 100) % 600 / 10).toFixed(1).padStart(4, "0");
// Match the renderer at loop boundaries that fall a fraction of a millisecond past the frame time.
function swAt(side, ms) { ms += .01; const c = side.clock.find(c => ms >= c.from && ms < c.to) || side.clock[side.clock.length - 1]; return c.at + (c.till - c.at) * Math.max(0, Math.min(1, (ms - c.from) / (c.to - c.from))); }
const swMoment = (film, i, k) => film.moments ? film.moments[i][k] : swAt(film.sides[i], k * 1000 / film.rate);
// The best frames of a day's clips, beside that day's pictures. One that is pressed stands on the stage until another picture is stepped to.
const SW_BEST = new Map();
// Measure detail inside the same square as the thumbnail. The edge of the source against the fill is never a detail.
function swCropScore(data, side, fit, window) {
  if (!fit || !fit.aspects || !window || !(fit.sure > 0) || side % 16 || side < 96 || data.length !== side * side * 4) return null;
  const [l, t, w, h] = window, [own, wide] = fit.aspects, [a, b] = fit.a, [dx, dy] = fit.b, norm = a*a + b*b;
  const span = Math.max(w * wide, h), left = (l + w/2) * wide - span/2 - dx, top = t + h/2 - span/2 - dy;
  if (!(norm > 0 && span > 0 && own > 0)) return null;
  const n = side / 16, lum = new Float32Array(n*n), edges = new Float32Array((n-2)**2), ratios = [], spreads = [], noise = [], strength = [];
  let covered = 0, tiles = 0;
  for (let row = 0; row < 16; row++) for (let col = 0; col < 16; col++) {
    const inside = (row-7.5)**2 + (col-7.5)**2 <= 49;
    let clipped = 0, full = true, sum = 0, square = 0;
    for (let i = 0; i < n*n; i++) {
      const x = col*n + i%n, y = row*n + Math.floor(i/n), u = left + (x+.5)*span/side, v = top + (y+.5)*span/side;
      const px = (fit.mirror ? -1 : 1)*(a*u+b*v), py = a*v-b*u;
      if (!(px >= 0 && px <= norm*own && py >= 0 && py <= norm)) { full = false; continue; }
      covered++;
      if (!inside) continue;
      const k = (y*side+x)*4, z = .2126*data[k] + .7152*data[k+1] + .0722*data[k+2];
      if (z < 10 || z > 245 || data[k+3] !== 255) clipped++;
      lum[i] = z; sum += z; square += z*z;
    }
    if (!inside) continue;
    tiles++;
    if (!full || clipped >= .1*n*n) continue;
    const spread = Math.sqrt(Math.max(0, square/(n*n) - (sum/(n*n))**2));
    let count = 0, power = 0, lap = 0;
    for (let y = 1; y < n-1; y++) for (let x = 1; x < n-1; x++) {
      const i = y*n+x, g = (lum[i+1]-lum[i-1])**2 + (lum[i+n]-lum[i-n])**2;
      edges[count++] = g; power += g;
      lap += Math.abs(lum[i+1]+lum[i-1]+lum[i+n]+lum[i-n]-4*lum[i]);
    }
    spreads.push(spread); noise.push(lap/count); strength.push(Math.sqrt(power/count));
    ratios.push(Math.sqrt(edges.sort()[Math.floor(.9*count)]) / Math.max(1, spread));
  }
  const coverage = covered / (side*side), quantile = (a, p) => a.sort((x, y) => x-y)[Math.floor(a.length*p)];
  if (coverage < .5 || ratios.length < .5*tiles || quantile(spreads, .5) < 2 || quantile(noise, .5) > 1.25*quantile(strength, .5)) return null;
  // A single strong edge should not outweigh a whole crop with clear detail.
  const score = quantile(ratios, .25) * coverage**3;
  return score > 0 && Number.isFinite(score) ? score : null;
}
async function swCropRead(img, fit, window, live) {
  try {
    img.loading = "eager"; await img.decode();
    if (!live() || img.naturalWidth !== SI_CELL || img.naturalHeight !== SI_CELL) return null;
    const canvas = el("canvas"); canvas.width = canvas.height = SI_CELL;
    const ctx = canvas.getContext("2d"); ctx.drawImage(img, 0, 0);
    return swCropScore(ctx.getImageData(0, 0, SI_CELL, SI_CELL).data, SI_CELL, fit, window);
  } catch (e) { return null; }
}
function swStills(rg, v, day) {
  const box = el("div", "sw-stills"), s = v.site(), fenced = BR.fenced, key = s.id + " " + day + " " + fenced;
  let at = null, turn = 0;
  const here = () => box.isConnected && (v.site() || {}).id === s.id && BR.fenced === fenced;
  const draw = said => {
    turn++;
    const list = said.order.map(name => said.stills.find(x => x.view === name) || s.views.find(x => x.view === name)).filter(Boolean), title = el("h3", "", said.photo ? "This day's photo, and the best stills of its clips" : "Best stills of this day's clips");
    if (at) at = list.find(x => x.view === at.view);
    if (!at && v.start && list.length) at = v.start(list);
    const open = rg.button("", "Open the clip here", "Open the whole clip at the moment of the frame shown", () => { if (here() && at && at.at_ms != null) v.open(at); }), act = el("div", "rg-acts"); act.append(open); open.disabled = !at || at.at_ms == null;
    const cells = v.few(list.map(x => [x.view, siUrl(s, x, SI.level, SI_CELL), x.at_ms == null ? "Photo" : "▶ " + swClock(x.at_ms), x.at_ms == null ? "Show the photo" : x.own ? "Show the still the site has of this day" : "Show this frame", siEdge(s, x, SI.level)]), at && at.view, name => {
      if (!here() || !cells.isConnected) return;
      at = list.find(x => x.view === name); v.peek(at); open.disabled = at.at_ms == null;
      list.forEach((x, i) => buttons[i].setAttribute("aria-pressed", x === at));
    });
    const buttons = Array.from(cells.children || []), frames = [], controls = [];
    list.forEach((x, i) => {
      if (x.view !== said.photo && x.at_ms != null && x.day === day) frames.push(i);
      const say = x.view === said.shown ? ["day's picture", "The time-lapse shows this one for the day"] : x.plainer ? ["sharper", "Higher focus score than the site’s still. Detail outside the crop can raise the score."] : null;
      if (say) { const c = buttons[i], tag = el("i", "sw-tag", say[0]); c.append(tag); c.title += ". " + say[1]; c.setAttribute("aria-label", c.getAttribute("aria-label") + ", " + say[0]); }
    });
    if (frames.length >= 2) {
      const level = SI.level, status = el("p", "muted sw-crop");
      status.setAttribute("role", "status");
      let detail = false, clear = () => {};
      const sort = lpSeg(rg, "Order of video stills", [[false, "Original order", "Restore this day’s order"], [true, "Crop detail", "Compare edges and coverage in the current crop"]], () => detail, async on => {
        if (!here() || !cells.isConnected || SI.level !== level || on === detail) return;
        const mine = ++turn, live = () => mine === turn && here() && cells.isConnected && SI.level === level;
        detail = on; sort.mark();
        if (!on) { clear(); cells.replaceChildren(...buttons); status.textContent = ""; return; }
        status.textContent = "Comparing this day’s crops…";
        const scores = await Promise.all(frames.map(i => swCropRead(buttons[i].querySelector("img"), list[i].fit, s.window[level], live)));
        if (!live()) return;
        const ranked = frames.map((slot, i) => ({slot, score: scores[i]})).filter(x => x.score != null);
        if (ranked.length < 2) { detail = false; sort.mark(); status.textContent = "Too few clear crops to compare. Original order kept."; return; }
        const movable = x => list[x.slot].view !== said.shown, slots = ranked.filter(movable).map(x => x.slot);
        ranked.sort((a, b) => b.score - a.score);
        const order = buttons.slice(), first = buttons[ranked[0].slot], label = first.getAttribute("aria-label"), tag = el("i", "sw-tag sw-detail-tag", "Detail 1");
        first.append(tag); first.setAttribute("aria-label", label + ", first by crop detail");
        clear = () => { tag.remove(); first.setAttribute("aria-label", label); };
        ranked.filter(movable).forEach((x, i) => { order[slots[i]] = buttons[x.slot]; }); cells.replaceChildren(...order);
        status.textContent = ranked.length + " frames compared by edge detail and coverage." + (slots.length < list.length ? " The day’s picture, photos and unscored frames stay in place." : "");
      });
      sort.classList.add("sw-detail"); controls.push(sort, status);
    }
    box.replaceChildren(title, ...(said.stills.length ? [...controls, cells, act] : [el("p", "muted", "None is lined up yet.")]));
  };
  const has = SW_BEST.get(key), cached = has && has.of === s ? has.said : null;
  if (cached) draw(cached); else box.append(el("h3", "", "Best stills of this day's clips"));
  api("/api/sites/stills?site=" + encodeURIComponent(s.id) + "&day=" + day + (fenced ? "&fenced=1" : "")).then(d => {
    if (!here()) return;
    SW_BEST.set(key, {of: s, said: d});
    if (!cached || JSON.stringify(cached) !== JSON.stringify(d)) draw(d);
  }).catch(e => { if (here()) box.append(el("p", "muted", e.message)); });
  return box;
}
// The player in a site's own view, in place of the picture stepped through and its strip. `v` is that view: its parts, its site, and what it can do.
function swSite(rg, v) {
  const pic = el("figure", "sw"), days = [el("span", "sw-day one"), el("span", "sw-day two")], wait = el("span", "sw-wait"), bar = el("div", "sw-bar"), rail = el("input", "sw-rail"), clock = el("span", "sw-clock"), film = el("span", "sw-film"), note = el("p", "muted sw-note"), info = [el("div"), el("div")], extra = el("div");
  let on = false, d = null, shown = null, video = null, playing = false, reads = 0, want = null, sought = null, frame = 0, ask = null, dragging = false, failed = 0;
  pic.append(...days, wait); wait.setAttribute("role", "status"); film.setAttribute("role", "status"); rail.type = "range"; rail.min = 0; rail.step = 1; rail.max = 0; rail.value = 0; rail.setAttribute("aria-label", "Moment of the video");
  const brief = () => (v.site() || {}).sweeps, there = () => Boolean(brief());
  const run = rg.button("sw-go", "Play", "Play or pause (space)", () => play()), prev = rg.button("", "‹", "One frame back (←)", () => step(-1)), next = rg.button("", "›", "One frame on (→)", () => step(1));
  const coverage = el("div", "sw-coverage"), caption = el("p", "muted");
  const overlap = () => shown && d && d.ready && d.mark === shown.mark && d.how === "steadied" && d.timed && !SW.apart && SW.how === d.how && d.overlap;
  const jump = rg.button("sw-overlap", "Most overlap", "Pause near the middle of the half second with the largest shared area", () => {
    const hit = overlap(); if (!hit) return; play(false); seek(hit.frame);
  });
  coverage.append(jump, caption);
  const speeds = lpSeg(rg, "Speed", [[.25, "¼×", "A quarter of the real pace"], [.5, "½×", "Half the real pace"], [1, "1×", "The real pace"], [2, "2×", "Twice the real pace"]], () => SW.speed, x => { SW.speed = x; speeds.mark(); keep(); if (video) video.playbackRate = x; });
  const ways = lpSeg(rg, "How the clips are drawn", [["steadied", "Steadied", SW_NOTE.steadied + " (N)"], ["filmed", "As filmed", SW_NOTE.filmed + " (N)"]], () => SW.how, x => way(x));
  const times = lpSeg(rg, "How the clips are timed", [[false, "Together", SW_TIMED], [true, "Each whole", SW_APART]], () => SW.apart || Boolean(d && !d.alike), x => { SW.apart = x; times.mark(); load(); });
  const picks = [0, 1].map(i => { const s = el("select"); s.setAttribute("aria-label", i ? "Day on the right" : "Day on the left"); s.onchange = () => choose(i, s.value); return s; });
  const pairs = rg.button("", "", "Show other passes of these two days", () => { const at = d.pairs.findIndex(p => p.id === d.pair); wants({day: d.first, other: d.second, pair: d.pairs[(at + 1) % d.pairs.length].id}); }), again = rg.button("", "Try again", "Try to make this video again", () => load(true));
  const save = rg.button("sw-save", "Save as video", "Save what is shown as a video", record), rows = [el("div", "sw-row"), el("div", "sw-row"), el("div", "sw-row")];
  rows[0].append(run, prev, next, clock, speeds, ways, times); rows[1].append(...picks.map((s, i) => { const l = el("label", "", i ? "Right" : "Left"); l.append(s); return l; }), pairs, again, save); rows[2].append(note, film); bar.append(rail, ...rows);
  const at = () => shown ? Math.min(shown.count - 1, Math.floor(video.currentTime * shown.rate + .01)) : 0, middle = k => (k + .5) / shown.rate;
  const keep = () => swKeep(on ? v.site().id : null, d);
  // A moment asked for while another is being gone to waits for that, and only the last one is gone to.
  function seek(k) { if (!shown) return; sought = Math.max(0, Math.min(shown.count - 1, k)); if (!video.seeking) video.currentTime = middle(sought); tells(sought); }
  function step(by) { if (!shown) return; const from = sought ?? at(); if (playing) play(false); seek((from + by + shown.count) % shown.count); }
  function play(go = !playing) {
    playing = go; lpPut(run, {textContent: go ? "Pause" : "Play"}); if (!shown) return;
    if (!go) { video.pause(); return tells(); }
    sought = null; video.playbackRate = SW.speed; const it = video; it.play().catch(e => { if (it === video && e.name !== "AbortError") { playing = false; lpPut(run, {textContent: "Play"}); } }); if (!frame) frame = requestAnimationFrame(tick);
  }
  function tick() { frame = 0; if (!on || !playing || !shown || !pic.isConnected) return; if (!video.seeking && !dragging) tells(); frame = requestAnimationFrame(tick); }
  // The day and the clip's own moment over each side, and where the video is.
  function tells(k = sought ?? at()) {
    if (!shown) return; const says = (k / shown.rate).toFixed(1) + " of " + (shown.count / shown.rate).toFixed(1) + " s"; if (!dragging) lpPut(rail, {value: String(k)}); lpPut(clock, {textContent: says}); if (!playing) lpPut(rail, {"aria-valuetext": says});
    shown.sides.forEach((side, i) => { lpPut(days[i].lastChild, {textContent: "clip at " + swClock(swMoment(shown, i, k)) + (side.way < 0 ? " · backward" : "")}); });
  }
  // A browser may hold on to an address that failed, so after a failure each video has one not tried before.
  const url = x => { const u = scopedUrl("/views/" + x.id + "-sweep-" + x.mark + ".mp4"); u.searchParams.set("t", TOKEN); if (failed) u.searchParams.set("try", failed); if (BR.fenced) u.searchParams.set("fenced", "1"); return u.href; };
  const moments = x => JSON.stringify(x.sides.map(s => [s.source, s.clock]));
  function gone(it) { it.onerror = it.onloadeddata = it.onseeked = null; it.pause(); it.removeAttribute("src"); it.load(); it.remove(); }
  // Another video takes the place of the one on the stage only once its picture for the same moment is there. One that shows the same moments goes on where the other was.
  function stands(x) {
    if (shown && shown.mark === x.mark) { if (want) { gone(want.video); want = null; } Object.assign(shown, x); return drawn(); }
    if (want && want.mark === x.mark) return; if (want) gone(want.video);
    const it = el("video", "next"), mine = want = {mark: x.mark, video: it}, same = Boolean(shown) && moments(shown) === moments(x), late = () => want !== mine;
    it.muted = true; it.playsInline = true; it.loop = true; it.preload = "auto"; it.disablePictureInPicture = true; it.setAttribute("aria-label", "Clips side by side"); pic.prepend(it);
    it.onerror = () => { if (late()) return; failed++; want = null; gone(it); lpPut(wait, {textContent: "This video could not be shown."}); again.hidden = false; };
    const ready = () => {
      if (late()) return;
      if (same && sought != null && Math.abs(it.currentTime - middle(sought)) > .4 / shown.rate) { it.currentTime = middle(sought); return; }
      want = null; const old = video; video = it; shown = {...x}; if (!same) sought = null; it.classList.remove("next"); if (old) gone(old);
      it.onseeked = () => { if (it !== video) return; if (sought != null && Math.abs(it.currentTime - middle(sought)) > .4 / shown.rate) it.currentTime = middle(sought); else if (!playing) tells(); };
      rail.max = shown.count - 1; drawn(); if (playing && !dragging) play(true);
    };
    it.onloadeddata = () => { if (late()) return; it.onloadeddata = null; const now = !same ? 0 : sought != null ? middle(sought) : video.currentTime; if (now > 0) { it.onseeked = ready; it.currentTime = now; } else ready(); };
    it.src = url(x);
  }
  function drawn() {
    pic.style.setProperty("--shape", shown.sides.length > 1 ? (2 * shown.across + 8) / shown.across : 1); lpPut(wait, {textContent: ""});
    days.forEach((box, i) => { const side = shown.sides[i]; box.replaceChildren(...(side ? [document.createTextNode(lpDate(side.day)), el("small")] : [])); }); about(); tells();
  }
  // What was asked for, as it was read last, and what stands on the stage.
  function about() {
    speeds.mark(); ways.mark(); times.mark(); if (!on) return; const busy = Boolean((SW.films[v.site().id] || {}).making);
    const hit = overlap(); coverage.hidden = !hit;
    if (hit) lpPut(caption, {textContent: "Near " + middle(hit.frame).toFixed(2) + " s, both fitted frames cover about " + hit.percent + "% of the same crop for at least ½ s."});
    [run, prev, next, rail].forEach(x => lpPut(x, {disabled: !shown})); lpPut(save, {disabled: !shown || !d || shown.mark !== d.mark || busy}); if (!d) return;
    const says = d.days.map(x => x.day).join(); picks.forEach((s, i) => { if (s.dataset.says !== says) { s.dataset.says = says; s.replaceChildren(...d.days.map(x => { const o = el("option", "", lpDate(x.day)); o.value = x.day; return o; })); } lpPut(s, {value: (i ? d.second : d.first) || "", disabled: d.days.length < 2}); });
    times.querySelectorAll("button").forEach(b => { lpPut(b, {disabled: !d.alike}); }); lpPut(pairs, {hidden: d.pairs.length < 2, textContent: "Passes " + (d.pairs.findIndex(p => p.id === d.pair) + 1) + " of " + d.pairs.length});
    const visible = shown || d, first = visible.sides[0], long = (first.to_ms - first.from_ms) / 1000;
    lpPut(note, {textContent: (visible.timed && long ? "The two travel over the place together for " + long.toFixed(1) + " s. " : "") + SW_NOTE[visible.how] + (visible.second && !visible.alike ? " These two passes do not travel over the place alike, so each plays by itself." : "")});
    info.forEach((box, i) => { const side = visible.sides[i]; lpRedraw(box, side ? [side.day, side.from_ms, side.to_ms, side.way, side.pace, side.pixels] : null, () => { if (!side) return []; const act = el("div", "rg-acts");
      act.append(rg.button("", "Open the clip here", "Open the whole clip at this moment", () => { const side = (shown || d).sides[i], ms = shown ? swMoment(shown, i, sought ?? at()) : side.from_ms; play(false); v.open({view: side.view, source: side.source, at_ms: Math.round(ms), day: side.day, when: side.when}); }));
      act.append(rg.button("sw-day-stills", "Best stills", "See the video frames for " + lpDate(side.day), () => v.stills(side.day)));
      return [el("h3", "", lpDate(side.day)), el("p", "", "Clip from " + swClock(side.from_ms) + " to " + swClock(side.to_ms) + (side.way < 0 ? ", played backward" : "") + (side.pace && Math.abs(side.pace - 1) >= .05 ? ", at " + side.pace + " times its own pace" : "") + "."), el("p", "muted", "The clip has " + side.pixels.toLocaleString() + " pixels across what is shown."), act]; }); });
    lpRedraw(extra, [d.waits, d.lining], () => d.waits ? [el("p", "muted", (d.waits === 1 ? "One more pass" : d.waits.toLocaleString() + " more passes") + (d.lining ? " being lined up…" : " not lined up yet."))] : []);
  }
  function films() {
    const s = v.site(), made = SW.films[s.id], busy = Boolean(made && made.making); lpPut(save, {textContent: busy ? "Making the video…" : "Save as video"}); about();
    lpRedraw(film, made && !busy ? made : null, () => { if (!made || busy) return []; const a = el("a", "", "Open the video"), u = scopedUrl(made.open); u.searchParams.set("t", TOKEN); a.href = u.href; a.target = "_blank"; a.rel = "noopener"; return [a, el("small", "", Math.round(made.seconds) + " s. It is in " + made.path.slice(0, made.path.lastIndexOf("/")))]; });
  }
  // The site may be left while its video is saved: the view that is open then says that it is done. One that fails leaves the link to the one before.
  async function record() {
    const x = shown, before = SW.films[x.id]; SW.films[x.id] = {making: true}; films(); say("");
    try { SW.films[x.id] = await post("/api/sites/sweep", {site: x.id, mark: x.mark, day: x.first, other: x.second, pair: x.pair, how: x.how, apart: x.apart, fenced: BR.fenced}); }
    catch (e) { if (before) SW.films[x.id] = before; else delete SW.films[x.id]; if (on && shown === x) load(); say((on && v.root.isConnected ? "" : "The video of " + siName(rg, v.site()) + ": ") + e.message); }
    if (SW.filmed) SW.filmed();
  }
  function wants(what) { ask = SW.picked[v.site().id] = what; load(); }
  // A day chosen for one side that stands on the other changes places with it.
  function choose(i, day) { const [a, b] = [d.first, d.second], now = i ? [day === a ? b : a, day] : [day, day === b ? a : b]; wants({day: now[0], other: now[1]}); }
  function way(how) { SW.how = how; if (d) about(); else { ways.mark(); lpPut(note, {textContent: SW_NOTE[how]}); } load(); }
  // Asked again until the video is there. An answer to what was asked before is let go, and what stands on the stage stays until the next can take its place.
  // The days and passes are settled by the first answer. Passes that are lined up later add days to choose from, and change nothing on the stage.
  async function load(retry) {
    coverage.hidden = true;
    if (want) { gone(want.video); want = null; }
    const mine = ++reads, s = v.site(), apart = SW.apart, how = SW.how, going = () => mine === reads && on && v.root.isConnected; let lost = 0, stood = false; again.hidden = true;
    for (;;) {
      let x = null; const q = new URLSearchParams({site: s.id, how, ...(apart ? {apart: 1} : {}), ...(BR.fenced ? {fenced: 1} : {}), ...(retry ? {again: 1} : {}), ...Object.fromEntries(Object.entries(ask || {}).filter(([, value]) => value))});
      try { x = await api("/api/sites/sweep?" + q); lost = 0; } catch (e) { if (!going()) return; if (!(e instanceof TypeError) || ++lost > 4) { lpPut(wait, {textContent: ""}); again.hidden = false; say(e.message); return; } }
      if (!going()) return; if (x) retry = false;
      if (x && stood) { if (!x.mark) return; const held = x.pairs.some(p => p.id === d.pair) && x.first === d.first && x.second === d.second; Object.assign(d, {days: x.days, waits: x.waits, lining: x.lining}, held ? {pairs: x.pairs} : {}); about(); if (!x.lining) return; }
      else if (x && !x.mark) { if (!x.lining) { lpPut(wait, {textContent: "Its clips are not lined up yet."}); return; } lpPut(wait, {textContent: "Lining up the clips…"}); }
      else if (x) { d = {...x, apart}; ask = {day: x.first, other: x.second, pair: x.pair}; about(); keep(); if (x.ready) { stood = true; stands(d); if (!x.lining) return; }
        else if (x.stopped) { lpPut(wait, {textContent: "This video could not be made."}); again.hidden = false; say(x.stopped); return; }
        else lpPut(wait, {textContent: "Making the video…" + (x.of ? " " + Math.round(100 * x.done / x.of) + "%" : "")}); }
      await new Promise(ok => setTimeout(ok, x && x.coming && !stood ? 350 : 3000)); if (!going()) return;
    }
  }
  function clear() { reads++; playing = dragging = false; cancelAnimationFrame(frame); frame = 0; if (want) gone(want.video); if (video) gone(video); want = video = shown = d = sought = null; wait.textContent = clock.textContent = ""; days.forEach(x => x.replaceChildren()); rail.value = 0; lpPut(run, {textContent: "Play"}); }
  function enter() {
    if (on) return; v.alone(); v.stop(); on = true; ask = SW.picked[v.site().id] || null; SW.filmed = () => { if (on) films(); }; clear(); playing = !lpCalm(); lpPut(run, {textContent: playing ? "Pause" : "Play"}); again.hidden = pairs.hidden = true;
    v.root.classList.add("sweeps"); v.strip.replaceWith(bar); v.stage.classList.remove("two"); v.stage.replaceChildren(pic); [...info, extra].forEach(x => lpRedraw(x, null, () => [])); v.info.replaceChildren(coverage, ...info, extra); v.info.scrollTop = 0; films(); keep(); load();
  }
  function leave() { if (!on) return false; const view = last(); on = false; clear(); keep(); SW.filmed = null; v.root.classList.remove("sweeps"); bar.replaceWith(v.strip); v.back(view ? {view} : null); return true; }
  const last = () => { const both = (shown || d || {}).sides; return both ? both[both.length - 1].view : null; };
  rail.oninput = () => { dragging = true; if (playing) video.pause(); seek(+rail.value); }; rail.onchange = () => { dragging = false; if (playing) play(true); }; rail.addEventListener("pointerup", () => rail.blur());
  rail.onkeydown = e => { if (e.key === " " || e.key === "Escape") { e.preventDefault(); e.stopPropagation(); rail.blur(); if (e.key === " ") play(); } };
  pic.onclick = () => play();
  const keys = {ArrowLeft: () => step(-1), ArrowRight: () => step(1), Home: () => seek(0), End: () => seek(Infinity), n: () => way(SW.how === "steadied" ? "filmed" : "steadied"), " ": () => play()};
  const opener = rg.button("sw-open", "Side by side", "Two days' clips over this place, side by side", () => { if (!leave()) { enter(); v.header(); } });
  return {on: () => on, leave, stop: () => { if (on) play(false); }, at: last,
    key: e => { const act = !(e.key === " " && e.target.closest("button, a")) && keys[e.key.length === 1 ? e.key.toLowerCase() : e.key]; if (act) { e.preventDefault(); act(); } return Boolean(act); },
    button: () => { lpPut(opener, {"aria-pressed": on}); return there() ? [opener] : []; },
    take() { if (on && !there()) leave(); if (on) return void load(); const back = SW.back; SW.back = null; if (back === v.site().id && there()) enter(); }};
}
"""
