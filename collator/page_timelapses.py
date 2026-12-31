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
@container (max-width: 740px) {
  .tl-stage { grid-template-columns: minmax(0, 1fr); gap: 8px; }
  .tl-stage .lp-pic { max-width: max(260px, calc(100cqh - 240px)); }
}
@container (min-width: 325px) and (max-width: 438px) {
  .tl-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px 10px; }
}
@media (pointer: coarse) {
  .tl-tools :is(input[type=search], select) { font-size: 16px; }
  .tl-tools :is(input, select, button), .tl-stage .lp-side button { min-height: 44px; }
  .tl-tools a { display: inline-flex; align-items: center; min-height: 44px; }
}
"""

JS = r"""
const TL = {query: "", kind: "", focus: "", scroll: 0};
const tlPath = d => "timelapses/" + d.id + (d.modality ? "/" + encodeURIComponent(d.modality) : "");
const tlName = (site, d) => site.name + (d.separate && site.number ? " " + site.number : "");
const tlKind = d => d.modality ? brCap(d.modality) : "Photos";
const tlMonths = d => lpMonthName(d.first) + (lpMonth(d.last) === lpMonth(d.first) ? "" : " – " + lpMonthName(d.last));
function tlButton(cls, text, label, act) {
  const b = el("button", cls, text); b.type = "button"; if (label) b.title = label; b.onclick = act; return b;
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
    const match = /^(site-[0-9a-f]{12})(?:\/(.+))?$/.exec(item);
    top.append(tabLink("timelapses", "‹ All time-lapses"));
    if (!match) return v.append(el("p", "", "This time-lapse link is incomplete."));
    const site = {id: match[1], modality: match[2] || "", library: true};
    TL.focus = tlPath(site);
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
  const {film, save, films} = lpFilm(rg, player, () => false, () => title.textContent);
  const controls = el("div", "lp-row"); controls.append(save, film); side.append(player.line, player.acts, player.note, controls);
  pic.type = "button"; pic.onclick = () => player.play(); pic.setAttribute("aria-label", "Play"); stage.append(pic, side);
  function taken() {
    const d = player.data(); d.library = true;
    title.textContent = tlName(d, d) + " · " + tlKind(d);
    meta.textContent = tlMonths(d) + " · " + lbMany(d.pictures.length, "picture");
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
        if (!lpFull(d)) return;
        if (d.lead !== site.id || (d.modality || "") !== site.modality || !d.pictures.every(x => x.from === "lapse")) return failed("This time-lapse has changed.");
        if (first) v.replaceChildren(stage);
        player.take(d); progress.textContent = d.coming ? "Updating time-lapse…" : "";
        if (first) { first = false; player.rail.focus({preventScroll: true}); if (!lpCalm()) player.play(true); }
      });
      if (!here()) return;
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
"""
