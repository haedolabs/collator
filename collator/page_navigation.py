"""Workspace navigation shared by the main row and its keyboard-accessible menus."""

CSS = """
#tabs { align-items: center; gap: 6px 18px; }
#tabs button { min-height: 32px; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
#tabs button[aria-haspopup]::after { content: "⌄"; margin-left: 5px; letter-spacing: normal; }
@media screen and (min-width: 941px) {
  #tabs button[aria-haspopup][title]:not([title=""]) { max-width: 240px; }
  #tabs button[aria-haspopup][title]:not([title=""])::after { content: " / " attr(title) "  ⌄"; }
}
#tabs .nav-more { margin-left: auto; }
#workspace-menu { background: var(--plane); color: var(--ink); border: 1px solid var(--ring);
  width: min(660px, 90vw); max-height: 82vh; max-height: 82dvh; overflow: auto;
  border-radius: 14px; padding: 0; box-sizing: border-box; }
#workspace-menu::backdrop { background: rgba(0,0,0,.4); }
.nav-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px;
  background: var(--plane); padding: 12px 20px; border-bottom: 1px solid var(--ring); position: sticky; top: 0; }
.nav-heading h2 { margin: 0; color: var(--ink); font-size: 17px; font-weight: 600; }
#workspace-links { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr));
  gap: 16px 24px; padding: 12px 20px 20px; }
#workspace-links h3 { font-size: 11px; color: var(--muted); letter-spacing: .15em;
  font-weight: 600; text-transform: uppercase; margin: 8px 0; }
#workspace-links a { display: block; color: var(--ink); padding: 10px 8px; border-radius: 6px;
  overflow-wrap: anywhere; text-decoration: none; scroll-margin-block: 72px 8px; }
#workspace-links a:hover, #workspace-links a:focus-visible { background: var(--grid); }
#workspace-links a[aria-current] { color: var(--brand-text); box-shadow: inset 3px 0 var(--brand); }
@media screen and (max-width: 940px) {
  #tabs { gap: 3px 12px; }
  #tabs .nav-extra { display: none; }
  #tabs button { font-size: 10px; letter-spacing: .12em; }
}
@media screen and (max-width: 700px) {
  #tabs .nav-wide { display: none; }
  #tabs button { min-height: 38px; }
  #app > #tabs { padding-bottom: 6px; }
  #workspace-links a { padding: 13px 8px; }
}
@media screen and (max-height: 550px) {
  body { display: block; height: auto; overflow: auto; }
  #app, #resources, #view, main { display: block; overflow: visible; }
  #view .head, #resources .head { max-height: none; overflow: visible; }
  #view > .body, #resources > .body { flex: none; height: max(265px, 78vh); overflow: auto; }
  #app > #tabs { margin: 0 12px; }
}
"""

SCRIPT = r"""
function mediaLinks() {
  const ws = STATE.workspace;
  if (!ws || !ws.photos) return [];
  const flags = ws.media_menu || {};
  if (flags.browse === false) return [];
  const links = [["browse", "Browse"]];
  if (ws.regions) links.push(["regions", STATE.workspace.regions_title || "Regions"]);
  if (ws.timelapses) links.push(["timelapses", "Time-lapses"]);
  if (ws.labels) links.push(["labels", "Labels"]);
  if (ws.matches && flags.matches !== false) links.push(["matches", "Matches"]);
  if (flags.photos !== false) links.push(["photos", "Choose photo areas"]);
  return links;
}

function menuSections() {
  const ws = STATE.workspace, results = (ws.results || []).length ? [["results", "Results"]] : [];
  return [
    ["work", "Workspace", [["find","Search"],["records","Records"],["needs","Needs you"],["add","Add files"],...results]],
    ["review", "Explore", [["trace","Trace"],["issues","Issues"],["timeline","Timeline"],["ask","Ask"]]],
    ["media", "Photos and videos", mediaLinks()],
    ["tools", "Tools", [["status","Reading status"],["check","Check a draft"],["data-sources","Data sources"],["plugins","Plugins"]]],
    ["modules", "Modules", (ws.modules || []).map(m => ["plugins/" + encodeURIComponent(m.id), m.title])]
  ].filter(section => section[2].length);
}

let currentTab = "";
function markTab(key) {
  currentTab = key;
  const row = $("tabs"), all = [...row.querySelectorAll("button")];
  const section = menuSections().find(s => s[2].some(link => link[0] === key));
  const own = all.find(b => b.dataset.k === key && b.offsetWidth);
  const group = section && all.find(b => b.dataset.k === section[0] && b.offsetWidth);
  const active = own || group || row.querySelector(".nav-more");
  for (const b of all) {
    b.classList.toggle("on", b === active);
    b.removeAttribute("title");
    if (b === active) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  const match = section && section[2].find(link => link[0] === key);
  $("view").setAttribute("aria-label", match ? match[1] : "Workspace");
  if (active) active.title = !own && match ? match[1] : "";
}

function openMenu(which) {
  const dialog = $("workspace-menu"), sections = menuSections().filter(s => !which || s[0] === which);
  if (!sections.length) return;
  $("workspace-menu-title").textContent = which ? sections[0][1] : "Workspace menu";
  const box = $("workspace-links"); box.replaceChildren();
  for (const [, title, links] of sections) {
    const section = el("section");
    if (!which) section.append(el("h3", "", title));
    for (const [key, label] of links) {
      const link = tabLink(key, label);
      if (key === currentTab) link.setAttribute("aria-current", "page");
      link.onclick = () => dialog.close();
      section.append(link);
    }
    box.append(section);
  }
  dialog.showModal();
  dialog.scrollTop = 0;
}

function renderNavigation() {
  const nav = $("tabs");
  nav.replaceChildren();
  const add = (key, label, cls, menu) => {
    const button = el("button", cls, label);
    button.type = "button"; button.dataset.k = key;
    if (menu) {
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-controls", "workspace-menu");
    }
    button.onclick = () => menu ? openMenu(key === "more" ? "" : key) : go(key);
    nav.append(button);
  };
  const sections = menuSections();
  for (const [key, label] of sections[0][2]) {
    add(key, label, ["find","add"].includes(key) ? "" : key === "needs" ? "nav-extra" : "nav-wide");
  }
  if (sections.some(s => s[0] === "media")) add("media", "Media", "nav-wide", true);
  if (sections.some(s => s[0] === "modules")) add("modules", "Modules", "nav-wide", true);
  add("more", "More", "nav-more", true);
  if (currentTab) markTab(currentTab);
}

$("workspace-close").onclick = () => $("workspace-menu").close();
window.addEventListener("resize", () => { if (currentTab && STATE && STATE.workspace) markTab(currentTab); });
"""
