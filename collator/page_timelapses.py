"""One searchable gallery of playable timelines for all subjects and places."""
CSS = """
.tl-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.tl-tools h2 { margin: 0; font-size: 18px; overflow-wrap: anywhere; }
.tl-tools input[type=search] { flex: 1 1 200px; min-width: 0; max-width: 440px; margin-left: auto; }
.tl-tools select { max-width: 100%; }
.tl-tools + p, .tl-stage p { margin: 6px 0 0; }
.tl-tools + p:empty { display: none; }
.tl-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 202px), 1fr)); gap: 20px 16px; }
.tl-card { display: flex; flex-direction: column; gap: 3px; min-width: 0; overflow-wrap: anywhere; border-radius: 9px; text-decoration: none; color: var(--ink); }
.tl-card:hover, .tl-card:focus-visible { color: var(--brand-text); text-decoration: none; }
.tl-card small { font-size: 13px; color: var(--muted); }
.tl-cover { position: relative; display: grid; place-items: center; aspect-ratio: 1; border-radius: 9px; overflow: hidden; margin-bottom: 6px; background: var(--track); }
.tl-cover img { position: absolute; width: 100%; height: 100%; object-fit: cover; }
.tl-cover i, .tl-cover b { position: absolute; bottom: 9px; color: white; background: rgba(0,0,0,.68); }
.tl-cover i { display: grid; place-items: center; width: 32px; height: 32px; right: 9px; border-radius: 50%; }
.tl-cover i::after { content: ""; margin-left: 3px; border: solid transparent; border-width: 6px 0 6px 10px; border-left-color: currentColor; }
.tl-cover b { left: 9px; max-width: calc(100% - 68px); font-size: 13px; font-weight: 500; padding: 3px 7px; border-radius: 5px; }
.tl-card:is(:hover,:focus-visible) i { background: var(--brand); }
.tl-stage { display: grid; gap: 16px 24px; grid-template-columns: minmax(0, 1fr) minmax(298px, 35%); align-items: start; max-width: 1280px; margin: 0 auto; }
.tl-stage .lp-pic { max-width: max(300px, 98cqh); justify-self: center; }
.tl-stage .lp-side { padding: 4px 0; }
.tl-stage .lp-film { margin: 0; }
.tl-frame-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-top: 8px; }
.tl-frame-bar [hidden] { display: none; }
.tl-frames { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 190px), 1fr)); gap: 16px 14px; }
.tl-frame { display: flex; flex-direction: column; gap: 6px; min-width: 0; padding: 8px; border: 1px solid var(--ring); border-radius: 10px; background: var(--plane); }
.tl-frame.picked { border-color: var(--brand); box-shadow: 0 0 0 1px var(--brand); }
.tl-frame.is-removed { opacity: .82; border-style: dashed; }
.tl-frame-pic { position: relative; aspect-ratio: 1; border-radius: 6px; overflow: hidden; background: var(--track); }
.tl-frame-open { position: absolute; inset: 0; width: 100%; height: 100%; padding: 0; border: 0; border-radius: 0; background: none; }
.tl-frame-open img { display: block; width: 100%; height: 100%; object-fit: cover; }
.tl-frame-num { pointer-events: none; position: absolute; left: 6px; top: 6px; padding: 1px 7px; font-size: 12px; font-variant-numeric: tabular-nums; color: #fff; background: rgba(0,0,0,.68); border-radius: 4px; }
.tl-frame-check { position: absolute; right: 6px; top: 6px; display: grid; place-items: center; width: 28px; height: 28px; background: rgba(0,0,0,.65); border-radius: 6px; cursor: pointer; }
.tl-frame-check input { width: 16px; height: 16px; margin: 0; accent-color: var(--brand); cursor: pointer; }
.tl-frame-meta { display: flex; flex-direction: column; gap: 2px; min-width: 0; }
.tl-frame-meta strong { font-size: 13px; overflow-wrap: anywhere; }
.tl-frame-meta small { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.tl-frame-acts { display: flex; gap: 6px; margin-top: auto; padding-top: 2px; }
.tl-frame-acts button { flex: 1; }
.tl-removed { margin-top: 24px; padding-top: 16px; border-top: 1px solid var(--ring); }
.tl-removed-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-bottom: 12px; }
#view .tl-removed-head h3 { margin: 0; }
@container (max-width: 740px) {
  .tl-stage { grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .tl-stage .lp-pic { max-width: max(260px, calc(100cqh - 240px)); }
}
@container (min-width: 325px) and (max-width: 438px) {
  .tl-grid, .tl-frames { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 10px; }
}
@media (pointer: coarse) {
  .tl-tools :is(input[type=search], select) { font-size: 16px; }
  .tl-tools :is(input, select, button), .tl-stage .lp-side button, .tl-frame-bar button, .tl-frame-acts button, .tl-removed-head button { min-height: 44px; }
  .tl-tools a { display: inline-flex; align-items: center; min-height: 44px; }
  .tl-frame-check { width: 38px; height: 38px; }
  .tl-frame-check input { width: 20px; height: 20px; }
}
"""

JS = r"""
const TL = {query: "", kind: "", focus: "", scroll: 0, back: null};
const tlPath = d => "timelapses/" + d.id + (d.modality ? "/" + encodeURIComponent(d.modality) : "");
const tlFramesPath = d => "timelapses/frames/" + d.id + (d.modality ? "/" + encodeURIComponent(d.modality) : "");
const tlName = (site, d) => site.name + (d.separate && site.number ? " " + site.number : "");
const tlKind = d => d.modality ? brCap(d.modality) : "Photos";
const tlMonths = d => d.first && d.last ? lpMonthName(d.first) + (lpMonth(d.last) === lpMonth(d.first) ? "" : " – " + lpMonthName(d.last)) : "No dates shown";
function tlButton(cls, text, label, act) {
  const b = el("button", cls, text); b.type = "button"; if (label) b.title = label; b.onclick = act; return b;
}
function tlOpenFrames(site, back = null) {
  const path = tlFramesPath(site);
  TL.back = back ? {...back, path, confirmedOnly: Boolean(site.confirmedOnly)} : null;
  go(path);
}
// A summary is attached to every site it draws from. Only the lead opens that sequence.
function tlRows(sites) {
  const rows = [];
  for (const s of sites) for (const d of s.series || []) {
    if (s.id !== d.lead || !lpHas({lapse: d}) || !d.preview || d.preview.from !== "lapse" || !d.preview.view || !d.preview.mark || !d.preview.site) continue;
    const name = tlName(s, d), kind = tlKind(d), months = tlMonths(d);
    rows.push({id: s.id, modality: d.modality, name, kind, months, subject: s.subject || "", map: s.map, preview: d.preview, total: d.total || d.pictures,
      text: [name, s.subject, s.map, kind, months].join(" ").toLocaleLowerCase()});
  }
  return rows.sort((a, b) => a.name.localeCompare(b.name, undefined, {numeric: true}) || a.subject.localeCompare(b.subject) ||
    Boolean(a.modality) - Boolean(b.modality) || a.kind.localeCompare(b.kind));
}
function tlFilter(rows, query, kind) {
  const words = query.toLocaleLowerCase().trim().split(/\s+/);
  return rows.filter(row => (!kind || (row.modality || "*") === kind) && words.every(word => row.text.includes(word)));
}
function tlCard(row, context) {
  const link = tabLink(tlPath(row), ""), cover = el("span", "tl-cover"), img = siSmall();
  link.className = "tl-card"; link.dataset.path = tlPath(row);
  link.setAttribute("aria-label", "Play " + [row.name, context, row.kind, row.months, lbMany(row.total, "picture")].filter(Boolean).join(" · "));
  img.onerror = () => img.replaceWith(el("small", "", "Preview unavailable"));
  img.src = lpUrl(row, row.preview, "normalized", LP_SIDES[0]);
  cover.append(img, el("b", "", row.kind), el("i"));
  link.append(cover, el("strong", "", row.name));
  if (context) link.append(el("small", "", context));
  link.append(el("small", "", row.months), el("small", "", lbMany(row.total, "picture")));
  return link;
}
function timeLapsesView(item) {
  const {top, v} = tab("timelapses");
  if (item) {
    const match = /^(?:(frames)\/)?(site-[0-9a-f]{12})(?:\/(.+))?$/.exec(item);
    if (!match) {
      top.append(tabLink("timelapses", "‹ All time-lapses"));
      return v.append(el("p", "", "This time-lapse link is incomplete."));
    }
    const site = {id: match[2], modality: match[3] || "", library: true};
    TL.focus = tlPath(site);
    if (match[1]) return tlFrames(top, v, site);
    top.append(tabLink("timelapses", "‹ All time-lapses"));
    return tlPlay(top, v, site);
  }
  const tools = el("div", "tl-tools"), count = el("span", "muted"), search = el("input"), select = el("select"), progress = el("p", "muted"), grid = el("div", "tl-grid"), none = el("div");
  let rows = [], read = 0, timer = null, last = 0, done = 0;
  const reset = () => { search.value = select.value = ""; filter(); search.focus(); };
  const filter = () => { TL.query = search.value; TL.kind = select.value; TL.focus = ""; v.scrollTop = 0; draw(); };
  search.type = "search"; search.placeholder = "Search time-lapses"; search.setAttribute("aria-label", search.placeholder); search.value = TL.query; search.oninput = filter;
  select.setAttribute("aria-label", "Kind of picture"); select.onchange = filter;
  count.setAttribute("role", "status"); progress.setAttribute("role", "status");
  const refresh = tlButton("", "Refresh", "Read the list again", () => load());
  tools.append(el("h2", "", "Time-lapses"), count, search, select, refresh); top.append(tools, progress); v.append(grid, none);
  function draw() {
    const shown = tlFilter(rows, TL.query, TL.kind), many = new Set(rows.map(x => x.subject)).size > 1, maps = new Set(rows.map(x => x.map)).size > 1;
    const focused = grid.contains(document.activeElement) ? document.activeElement.dataset.path : TL.focus;
    lpPut(count, {textContent: (shown.length === rows.length ? "" : shown.length.toLocaleString() + " of ") + lbMany(rows.length, "time-lapse")});
    lpRedraw(grid, [shown, many, maps], () => shown.map(x => tlCard(x, [many && x.subject, maps && x.map].filter(Boolean).join(" · "))));
    if (focused && rows.length) {
      const to = [...grid.children].find(link => link.dataset.path === focused);
      if (TL.focus) { v.scrollTop = TL.scroll; TL.focus = ""; }
      if (to && to !== document.activeElement) { to.focus({preventScroll: true}); to.scrollIntoView({block: "nearest"}); }
    }
    none.replaceChildren();
    if (!rows.length) none.append(el("p", "muted", "No time-lapses are ready. Each needs aligned and normalized pictures from at least two dates."));
    else if (!shown.length) none.append(el("p", "", "No time-lapses match these filters."), tlButton("", "Clear filters", "", reset));
  }
  function update(sites) {
    rows = tlRows(sites);
    const kinds = [...new Set(rows.map(x => x.modality || "*"))].sort();
    if (!kinds.includes(TL.kind)) TL.kind = "";
    lpRedraw(select, kinds, () => ["", ...kinds].map(k => { const o = el("option", "", !k ? "All kinds" : k === "*" ? "Photos" : brCap(k)); o.value = k; return o; }));
    select.value = TL.kind; select.disabled = kinds.length < 2; draw();
  }
  function stopped(e) { progress.textContent = "Could not update time-lapses. " + e.message; }
  function follow(run, mine) {
    progress.textContent = !run.running ? run.stopped || "" : run.what === "lapses" ? "Preparing time-lapses… " + run.done.toLocaleString() + " of " + run.of.toLocaleString() : "Preparing photos…";
    if (!run.running) return;
    timer = setTimeout(async () => {
      try {
        const now = await api("/api/sites/progress"); if (mine !== read) return;
        if (!now.running || now.what !== run.what || (run.what === "lapses" && now.done !== done && Date.now() - last >= 8000)) return load(run.what === "lapses");
        follow(now, mine);
      } catch (e) { if (mine === read) stopped(e); }
    }, 3000);
  }
  async function load(kept = false) {
    clearTimeout(timer); const mine = ++read; refresh.disabled = true;
    if (!kept) progress.textContent = "Reading time-lapses…";
    try {
      const d = await api("/api/sites?fenced=" + (BR.fenced ? 1 : 0) + (kept ? "&kept=1" : "")); if (mine !== read) return;
      last = Date.now(); done = d.run.done; update(d.sites); follow(d.run, mine);
    } catch (e) { if (mine === read) stopped(e); }
    finally { if (mine === read) refresh.disabled = false; }
  }
  route.leave = () => { read++; clearTimeout(timer); TL.scroll = v.scrollTop; };
  return load();
}
function tlPlay(top, v, site) {
  const title = el("h2"), meta = el("span", "muted"), progress = el("p", "muted"), stage = el("section", "tl-stage"), pic = el("button", "lp-pic"), side = el("div", "lp-side");
  const heading = el("div", "tl-tools"), rg = {button: tlButton};
  heading.append(top.firstChild, title, meta); progress.setAttribute("role", "status"); top.append(heading, progress);
  let read = 0, first = true;
  LP.how = "normalized";
  const player = lpPlayer(rg, pic, {amount: load, taken, lost: () => failed("This time-lapse has changed."), play: on => pic.setAttribute("aria-label", on ? "Pause" : "Play")});
  const edit = tlButton("lp-edit", "Edit frames", "View each frame and remove frames from this series", () => tlOpenFrames(site));
  lpPut(edit, {disabled: true});
  const {film, save, films} = lpFilm(rg, player, () => false, () => title.textContent);
  const controls = el("div", "lp-row"); controls.append(edit, save, film); side.append(player.line, player.acts, player.note, controls);
  pic.type = "button"; pic.onclick = () => player.play(); pic.setAttribute("aria-label", "Play"); stage.append(pic, side);
  function taken() {
    const d = player.data(); d.library = true;
    title.textContent = tlName(d, d) + " · " + tlKind(d);
    meta.textContent = tlMonths(d) + " · " + lbMany(d.pictures.length, "picture");
    lpPut(edit, {disabled: false});
    films();
  }
  function failed(message) {
    read++; player.clear({}); title.textContent = meta.textContent = "";
    progress.textContent = message; first = true;
    v.replaceChildren(tlButton("", "Try again", "", load));
  }
  async function load() {
    const mine = ++read, here = () => mine === read;
    lpPut(save, {disabled: true}); progress.textContent = "Reading time-lapse…";
    try {
      const last = await lpFollow(site, here, d => {
        if (!d || !d.ready) return;
        if (d.lead && d.lead !== site.id && (d.members || []).includes(site.id) && d.removed && d.removed.length) {
          site.id = d.lead; TL.focus = tlPath(site);
          if (typeof history !== "undefined" && history.replaceState) history.replaceState(null, "", scopedUrl("#" + tlPath(site)));
        }
        if (!lpFull(d)) return;
        if (d.lead !== site.id || (d.modality || "") !== site.modality || !d.pictures.every(x => x.from === "lapse")) return failed("This time-lapse has changed.");
        if (first) v.replaceChildren(stage);
        player.take(d); progress.textContent = d.coming ? "Updating time-lapse…" : "";
        if (first) { first = false; player.rail.focus({preventScroll: true}); if (!lpCalm()) player.play(true); }
      });
      if (!here()) return;
      if (last && last.ready && !lpFull(last) && last.removed && last.removed.length) {
        title.textContent = tlName(last, last) + " · " + tlKind(last);
        meta.textContent = lbMany(last.pictures.length, "frame") + " · " + lbMany(last.removed.length, "removed");
        progress.textContent = "At least 2 dates are needed to play this time-lapse.";
        lpPut(edit, {disabled: false});
        v.replaceChildren(tlButton("btn", "Edit frames", "Restore frames to play this time-lapse", () => tlOpenFrames(site)));
        return;
      }
      if (!lpFull(last)) failed((last && last.stopped) || "This time-lapse is no longer available.");
      else if (last.stopped) progress.textContent = last.stopped;
    } catch (e) { if (here()) failed(e.message); }
  }
  function key(e) {
    if (e.defaultPrevented || $("workspace-menu").open || document.querySelector("[role=dialog]")) return;
    if (e.key === "Escape") { e.preventDefault(); go("timelapses"); }
    else if (!first && (stage.contains(e.target) || e.target === document.body)) player.key(e);
  }
  document.addEventListener("keydown", key, true); LP.filmed = films;
  route.leave = () => {
    read++; player.clear({}); document.removeEventListener("keydown", key, true);
    if (LP.filmed === films) LP.filmed = null;
  };
  return load();
}
function tlFrames(top, v, site) {
  const path = tlFramesPath(site), origin = TL.back && TL.back.path === path ? TL.back : null;
  if (origin) site.confirmedOnly = origin.confirmedOnly;
  const leaveTo = () => {
    if (origin) {
      if (origin.reopen) LP.open = {id: origin.reopen.id, modality: origin.reopen.modality, play: false, goes: true, days: false, lent: null};
      TL.back = null;
      return go(origin.route);
    }
    go(tlPath(site));
  };
  const back = tabLink(origin ? origin.route : tlPath(site), origin ? origin.label : "‹ Back to time-lapse");
  back.onclick = e => { if (!e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) { e.preventDefault(); leaveTo(); } };
  const title = el("h2"), meta = el("span", "muted"), progress = el("p", "muted"), bar = el("div", "tl-frame-bar");
  const heading = el("div", "tl-tools"), pickActs = el("span", "lp-acts"), statusActs = el("span", "lp-acts"), rg = {button: tlButton};
  meta.setAttribute("role", "status"); progress.setAttribute("role", "status"); statusActs.setAttribute("role", "status");
  heading.append(back, title, meta);
  const ways = lpWays(rg, how => { LP.how = how; ways.mark(); draw(); });
  const amount = lpSeg(rg, "Pictures to play", [[false, "One per date", "Show a representative picture for each date"], [true, "All photos", "Show every aligned and normalized picture in order"]], () => LP.all, all => {
    if (LP.all === all) return; LP.all = all; picked.clear(); anchorPick = null; amount.mark(); load();
  });
  amount.hidden = true;
  bar.append(ways, amount, pickActs, statusActs);
  top.append(heading, bar, progress);
  const activeBox = el("div"), removedBox = el("section", "tl-removed");
  removedBox.hidden = true;
  v.append(activeBox, removedBox);
  let d = null, read = 0, busy = false, done = null, anchorPick = null, active = true;
  const picked = new Set(), fKey = x => (x.site || (d && d.id) || site.id) + "|" + x.view;
  const openViewer = (list, x) => { if (typeof siOpen === "function") siOpen({item: () => null}, list, x); };
  function syncBack() {
    if (!origin) back.href = "#" + tlPath(site);
    else origin.path = tlFramesPath(site);
  }
  function syncBar() {
    ways.mark(); amount.mark();
    lpPut(amount, {hidden: !d || !(d.total > d.shown || LP.all)});
    const rows = d ? d.pictures.filter(x => picked.has(fKey(x))) : [];
    pickActs.replaceChildren();
    if (rows.length) {
      const removeMany = tlButton("btn", rows.length === 1 ? "Remove selected frame" : "Remove " + lbMany(rows.length, "frame"),
        "Remove the selected frames from this series", () => changeFrames(rows, false));
      removeMany.disabled = busy;
      const clearPick = tlButton("", "Pick none", "Clear selection (Esc)", () => { picked.clear(); syncPicks(); syncBar(); });
      clearPick.disabled = busy;
      pickActs.append(removeMany, clearPick);
    } else if (d && d.pictures.length) {
      pickActs.append(el("span", "muted", "Remove any frame below, or tick several to remove together."));
    }
    statusActs.replaceChildren();
    if (busy) statusActs.append(el("span", "muted", "Updating series…"));
    else if (done) statusActs.append(el("span", "", done.text), tlButton("", "Undo", "Take that back", runUndo));
  }
  function syncPicks() {
    for (const card of activeBox.querySelectorAll(".tl-frame")) {
      const on = picked.has(card.dataset.key);
      card.classList.toggle("picked", on);
      const box = card.querySelector("input[type=checkbox]");
      if (box) box.checked = on;
    }
  }
  function draw() {
    if (!d) return;
    const scroll = v.scrollTop;
    const removed = d.removed || [];
    title.textContent = tlName(d, d) + " · " + tlKind(d) + " — Frames";
    meta.textContent = [lbMany(d.pictures.length, "frame") + " in series", d.pictures.length ? tlMonths(d) : "", removed.length ? lbMany(removed.length, "removed") : ""].filter(Boolean).join(" · ");
    progress.textContent = d.coming ? "Updating time-lapse…" : !lpFull(d) ? "At least 2 dates are needed for this time-lapse to play." : d.stopped || "";
    const keepKeys = new Set(d.pictures.map(fKey));
    for (const k of [...picked]) if (!keepKeys.has(k)) picked.delete(k);
    if (anchorPick && !keepKeys.has(anchorPick)) anchorPick = null;
    const perDay = new Map();
    for (const x of d.pictures) perDay.set(x.day, (perDay.get(x.day) || 0) + 1);
    activeBox.replaceChildren();
    if (!d.pictures.length) {
      activeBox.append(el("p", "muted", "All frames have been removed from this series."));
    } else {
      const grid = el("div", "tl-frames");
      d.pictures.forEach((x, i) => {
        const k = fKey(x), card = el("article", "tl-frame" + (picked.has(k) ? " picked" : "")), picWrap = el("div", "tl-frame-pic"),
          open = tlButton("tl-frame-open", "", "Inspect frame " + (i + 1) + ", " + lpDate(x.day), () => openViewer(d.pictures, x)),
          img = siSmall(), num = el("span", "tl-frame-num", String(i + 1)), checkWrap = el("label", "tl-frame-check"),
          check = el("input"), info = el("div", "tl-frame-meta"), acts = el("div", "tl-frame-acts");
        card.dataset.key = k;
        img.src = lpUrl(d, x, LP.how, LP_SIDES[0]);
        open.setAttribute("aria-label", "Inspect frame " + (i + 1) + ", " + lpDate(x.day));
        open.append(img);
        check.type = "checkbox"; check.checked = picked.has(k);
        check.setAttribute("aria-label", "Select frame " + (i + 1) + ", " + lpDate(x.day));
        checkWrap.title = "Select frame (Shift-click for a range)";
        check.onclick = e => {
          const anchorIdx = e.shiftKey && anchorPick ? d.pictures.findIndex(x => fKey(x) === anchorPick) : -1;
          if (anchorIdx >= 0) {
            const [a, b] = [Math.min(anchorIdx, i), Math.max(anchorIdx, i)];
            for (let j = a; j <= b; j++) {
              const rk = fKey(d.pictures[j]);
              if (check.checked) picked.add(rk); else picked.delete(rk);
            }
          } else if (check.checked) picked.add(k); else picked.delete(k);
          anchorPick = k; syncPicks(); syncBar();
        };
        checkWrap.append(check);
        picWrap.append(open, num, checkWrap);
        const detail = [d.first && d.last ? lpDay(d, x.day) : "", perDay.get(x.day) > 1 && x.when && x.when.length >= 16 ? x.when.slice(11, 16) : "",
          x.at_ms != null ? "▶ " + brTime(x.at_ms) : ""].filter(Boolean).join(" · ");
        info.append(el("strong", "", lpDate(x.day)), ...(detail ? [el("small", "", detail)] : []));
        const remove = tlButton("tl-remove", "Remove", "Remove frame " + (i + 1) + " (" + lpDate(x.day) + ") from this series", () => changeFrames([x], false));
        remove.setAttribute("aria-label", "Remove frame " + (i + 1) + ", " + lpDate(x.day));
        remove.disabled = busy;
        acts.append(remove);
        card.append(picWrap, info, acts);
        grid.append(card);
      });
      activeBox.append(grid);
    }
    removedBox.hidden = !removed.length;
    removedBox.replaceChildren();
    if (removed.length) {
      const head = el("div", "tl-removed-head"), grid = el("div", "tl-frames");
      head.append(el("h3", "", "Removed from series"), el("span", "muted", lbMany(removed.length, "frame")));
      if (removed.length > 1) {
        const allBack = tlButton("", "Put all back", "Put every removed frame back in this series", () => changeFrames(removed, true));
        allBack.disabled = busy;
        head.append(allBack);
      }
      removed.forEach(x => {
        const card = el("article", "tl-frame is-removed"), picWrap = el("div", "tl-frame-pic"),
          open = tlButton("tl-frame-open", "", "Inspect removed frame from " + lpDate(x.day), () => openViewer(removed, x)),
          img = siSmall(), info = el("div", "tl-frame-meta"), acts = el("div", "tl-frame-acts");
        img.src = brUrl("thumb", siFile(x.view));
        open.setAttribute("aria-label", "Inspect removed frame from " + lpDate(x.day));
        open.append(img); picWrap.append(open);
        const detail = [x.day_out ? "Date left out" : "Removed frame", x.when && x.when.length >= 16 ? x.when.slice(11, 16) : "",
          x.at_ms != null ? "▶ " + brTime(x.at_ms) : ""].filter(Boolean).join(" · ");
        info.append(el("strong", "", lpDate(x.day)), el("small", "", detail));
        const restoreLabel = x.day_out ? "Put date " + lpDate(x.day) + " back in this series" : "Put frame from " + lpDate(x.day) + " back in this series";
        const restore = tlButton("tl-restore", "Put back", restoreLabel, () => changeFrames([x], true));
        restore.setAttribute("aria-label", restoreLabel);
        restore.disabled = busy;
        acts.append(restore);
        card.append(picWrap, info, acts);
        grid.append(card);
      });
      removedBox.append(head, grid);
    }
    syncBar();
    v.scrollTop = scroll;
  }
  async function changeFrames(rows, show) {
    if (busy || !rows.length) return;
    busy = true; say(""); syncBar();
    try {
      const res = await post("/api/sites/lapse", {site: site.id, modality: site.modality, series: true, confirmed: Boolean(site.confirmedOnly),
        frames: rows.map(x => ({site: x.site || site.id, view: x.view, day: x.day, ...(x.day_out ? {day_out: true} : {})})), show, fenced: BR.fenced});
      for (const x of rows) picked.delete(fKey(x));
      const label = rows.length === 1 ? lpDate(rows[0].day) : lbMany(rows.length, "frame");
      done = res.undo && res.undo.length ? {text: (show ? "Put back " : "Removed ") + label + ".", undo: res.undo} : null;
      busy = false;
      if (!active) return;
      await load(true);
    } catch (e) {
      busy = false;
      if (!active) return;
      say(e.message); syncBar();
    }
  }
  async function runUndo() {
    if (busy || !done) return;
    const prev = done, remaining = [...prev.undo];
    busy = true; done = null; say(""); syncBar();
    try {
      const last = remaining[remaining.length - 1];
      while (remaining.length) {
        const step = remaining[0];
        await post(step.to, {...step.body, site: site.id, more: step !== last, fenced: BR.fenced});
        remaining.shift();
      }
      busy = false;
      if (!active) return;
      await load(true);
    } catch (e) {
      if (remaining.length) done = {...prev, undo: remaining};
      busy = false;
      if (!active) return;
      say(e.message); syncBar();
    }
  }
  function failed(message) {
    read++; d = null; title.textContent = meta.textContent = "";
    progress.textContent = message;
    activeBox.replaceChildren(tlButton("", "Try again", "", () => load()));
    removedBox.hidden = true; syncBar();
  }
  async function load(quiet = false) {
    if (!active) return;
    const mine = ++read, here = () => active && mine === read;
    if (!quiet) progress.textContent = "Reading frames…";
    const usable = next => Boolean(next && (next.ready || (next.removed && next.removed.length)));
    try {
      const last = await lpFollow(site, here, next => {
        if (!usable(next)) return;
        if (next.lead && next.lead !== site.id && (next.members || []).includes(site.id)) {
          site.id = next.lead; TL.focus = tlPath(site); syncBack();
          if (typeof history !== "undefined" && history.replaceState) history.replaceState(null, "", scopedUrl("#" + tlFramesPath(site)));
        }
        if ((next.modality || "") !== site.modality || !next.pictures.every(x => x.from === "lapse")) return failed("This time-lapse has changed.");
        d = next; draw();
      });
      if (!here()) return;
      if (!usable(last)) failed((last && last.stopped) || "This time-lapse is no longer available.");
    } catch (e) { if (here()) failed(e.message); }
  }
  function key(e) {
    if (e.defaultPrevented || $("workspace-menu").open || document.querySelector("[role=dialog]")) return;
    if (e.key === "Escape") {
      e.preventDefault();
      if (picked.size) { picked.clear(); syncPicks(); syncBar(); }
      else leaveTo();
    }
  }
  document.addEventListener("keydown", key, true);
  route.leave = () => { active = false; read++; document.removeEventListener("keydown", key, true); };
  return load();
}
"""

