"""The gallery and the player, with invented sites, subjects and instruments."""
import re
import sys
import tempfile
import unittest
from pathlib import Path

from _helpers import PROFILES, TempCache
from collator import page, page_lapse, page_timelapses, workspace
from test_page_lapse import scripted


class Library(unittest.TestCase):
    def test_the_page_and_both_profiles_offer_the_view(self):
        html = page.page_html()
        self.assertIn(page_timelapses.CSS, html)
        self.assertIn(page_timelapses.JS, html)
        with TempCache(), tempfile.TemporaryDirectory() as root:
            for name in PROFILES:
                with self.subTest(profile=name):
                    ws = workspace.init(Path(root) / name, name)
                    self.assertTrue(page.App(ws).state({})["workspace"]["timelapses"])


START = """
    const id = "site-123456789abc", other = "site-123456789def", unmapped = "site-000000000001";
    const preview = {site: other, mark: "112233445566", view: "src-fedcba987654#image", from: "lapse"};
    const photo = {lead:id, ready:true, pictures:2, total:6, first:"2025-12-01", last:"2026-03-11", preview};
    const lens = {...photo, lead:other, modality:"lens"}, scope = {...lens, modality:"fine scope"};
    const site = {id, name:"Branch", number:4, subject:"Oak", map:"trees", series:[photo]};
    const sites = [site, {...site,id:other,series:[photo,lens,scope]},
      {...site, id:unmapped, name:"Site 7", number:null, series:[{...photo,lead:unmapped, separate:true}]}];
"""
NAMES = ("lpMonth", "lpMonthName", "brCap", "lpHas")


@unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
class Gallery(unittest.TestCase):
    def test_only_playable_leads_and_each_instrument_are_listed(self):
        result = scripted(page.page_html(), NAMES, page_timelapses.JS + START + """
            const rows = tlRows(sites);
            const invalid = [{...photo,ready:false},{...photo,pictures:1},{...photo,preview:null},
              {...photo,preview:{...preview,from:"site"}},{...photo,preview:{...preview,from:"whole"}}];
            const list = (text, kind) => tlFilter(rows, text, kind).map(tlPath);
            JSON.stringify([rows.map(x=>[x.name,x.kind]), rows[0].total, rows[0].months, tlName(site,{separate:true}),
              list("OAK  brancH", "*"),list("2025 oak", "fine scope"),list("unknown", ""),
              tlRows([{...site,series:invalid}, {id:other,lapse:lens}]).length]);
        """)
        self.assertEqual(result[0], [["Branch", "Photos"], ["Branch", "Fine scope"], ["Branch", "Lens"], ["Site 7", "Photos"]])
        self.assertEqual(result[1], 6)
        self.assertRegex(result[2], r"2025.* – .*2026")
        self.assertEqual(result[3:], ["Branch 4", ["timelapses/site-123456789abc"], ["timelapses/site-123456789def/fine%20scope"], [], 0])

    def test_open_each_card_and_return_without_changing_regions(self):
        source = page.page_html().replace("$(", "getElement(")
        helpers = "\n".join(re.search(rf"^function {name}\(.*?^}}", source, re.M | re.S)[0] for name in ("mediaLinks", "route", "tabLink"))
        result = scripted(source, (*NAMES, "lpFull", "lpRedraw", "lpPut", "lbMany", "LP_SIDES"),
                          helpers + page_timelapses.JS.replace("$(", "getElement(") + START + """
            const STATE = {workspace:{photos:true,timelapses:true}}, location = {}, unavailable = () => "unavailable";
            const RG = {checked:true, at:"root", side:"left"}, BR = {fenced:true}, LP = {}, lpCalm = () => false;
            let view, data, key, stopped = 0, invalid = false, wait = false, finish;
            const shown = [], requests = [], images = [], played = [], keys = [], exports = [];
            const el = (tag, cls, text) => ({tag, children:[], dataset:{}, textContent:text, scrollTop:0,
              get firstChild(){return this.children[0];}, append(...nodes){this.children.push(...nodes);},
              replaceChildren(...nodes){this.children=nodes;}, contains(node){return this.children.includes(node);},
              focus(){document.activeElement=this;}, scrollIntoView(){}, setAttribute(){}});
            const siSmall = () => el("img");
            const document = {addEventListener:(k,act)=>key=act, removeEventListener:()=>key=null, querySelector(){}};
            const getElement = () => ({classList:{toggle(){},remove(){},add(){}}, querySelectorAll(){return [];}});
            const tab = k => view={top:el(),v:el()}, clearTimeout = () => {};
            const lpUrl = (row,x,how,size) => images.push([x.site,x.view,x.mark,how,size]);
            const api = async path => {requests.push(path); return {sites,run:{running:false}};};
            const lpFollow = async (s,here,take) => {
              const d = {...photo, id:s.id,name:"Branch",lead:s.id,modality:s.modality,pictures:[preview,preview]};
              if(invalid) d.pictures[0]={...preview,from:"whole"};
              if(wait) await new Promise(ok=>finish=ok);
              if(here()) {shown.push([s.id,s.modality,s.library]);take(d);} return d;};
            const lpPlayer = (rg,pic,told) => ({rail:el(), data:()=>data, take(d){data=d;told.taken();},
              play(on){played.push(on);},key:e=>keys.push(e.key),clear(){stopped++;}});
            const lpFilm = (rg,player,confirmed,label) => ({save:el("button"), films:()=>exports.push([label(),confirmed()])});
            const run = hash => {location.hash=hash;return route();};
            await run("#timelapses");
            const cards = view.v.firstChild.children, links = cards.map(x=>x.href);
            for (const link of links) {
              await run(link);
              key({key:"ArrowLeft", target:document.body});
              await run("#timelapses");
            }
            const search=view.top.firstChild.children.find(x=>x.type==="search");
            search.value="scope"; search.oninput();
            const selected=view.v.firstChild.firstChild; selected.focus(); view.v.scrollTop=47;
            await run(selected.href); await run("#timelapses");
            const kept=[view.v.firstChild.children.length,view.v.scrollTop,document.activeElement.href];
            const normal=[...shown], closed=[stopped,key,LP.filmed];
            invalid=true; await run(links[0]); const retry=view.v.firstChild.textContent;
            invalid=false; wait=true; const late=run(links[1]); await run("#timelapses"); finish(); await late;
            STATE.workspace.media_menu={browse:false};
            return [links,normal,requests[0],images[0],played,keys,exports,RG,kept,...closed,retry,run("#timelapses")];
        """, waits=True)
        lead, other, loose = "site-123456789abc", "site-123456789def", "site-000000000001"
        self.assertEqual(result[0], ["#timelapses/" + name for name in (lead, other + "/fine%20scope", other + "/lens", loose)])
        self.assertEqual(result[1], [[lead, "", True], [other, "fine scope", True], [other, "lens", True], [loose, "", True], [other, "fine scope", True]])
        self.assertEqual(result[2], "/api/sites?fenced=1")
        self.assertEqual(result[3], [other, "src-fedcba987654#image", "112233445566", "normalized", 800])
        self.assertEqual(result[4:6], [[True] * 5, ["ArrowLeft"] * 4])
        self.assertEqual(result[6][1], ["Branch · Fine scope", False])
        self.assertEqual(result[7:], [{"checked": True, "at": "root", "side": "left"}, [1, 47, result[0][1]], 5, None, None, "Try again", "unavailable"])

    def test_edit_frames_button_navigates_to_frames_screen_and_removes_and_restores_frames(self):
        source = page.page_html().replace("$(", "getElement(")
        helpers = "\n".join(re.search(rf"^function {name}\(.*?^}}", source, re.M | re.S)[0] for name in ("mediaLinks", "route", "tabLink"))
        helpers += "\n" + re.search(r"^function go\(.*?\}", source, re.M)[0]
        lapse_helpers = page_lapse.JS[:page_lapse.JS.index("function lpPlayer(")]
        result = scripted(source, ("brCap", "lbMany", "siAt", "siFile", "brTime"),
                          helpers + lapse_helpers + page_timelapses.JS.replace("$(", "getElement(") + START + """
            const STATE = {workspace: {photos: true, timelapses: true}};
            const location = {_h: "", get hash() { return this._h; }, set hash(v) { this._h = v.startsWith("#") ? v : "#" + v; }};
            const RG = {checked: false}, BR = {fenced: false}; Object.assign(LP, {how: "normalized", all: false});
            const TOKEN = "tok", scopedUrl = p => ({href: p, searchParams: {set() {}}}), matchMedia = () => ({matches: true});
            const say = () => {}, brUrl = (k, f) => "/views/" + k + "-" + f;
            let view, key, posts = [];
            let active = [
              {site: id, mark: "m1", view: "src-000000000001#image", source: "src-000000000001", day: "2025-12-01", when: "2025-12-01T09:00:00", from: "lapse"},
              {site: id, mark: "m1", view: "src-000000000002#image", source: "src-000000000002", day: "2026-01-10", when: "2026-01-10T09:00:00", from: "lapse"},
              {site: other, mark: "m2", view: "src-000000000003#image", source: "src-000000000003", day: "2026-02-14", when: "2026-02-14T10:15:00", from: "lapse"},
              {site: other, mark: "m2", view: "src-000000000004#image", source: "src-000000000004", day: "2026-02-14", when: "2026-02-14T11:30:00", from: "lapse"},
            ], removed = [];
            const makeEl = (tag = "div", cls = "", text = "") => {
              const list = new Set((cls || "").split(/\\s+/).filter(Boolean)), attrs = {};
              return {
                tag, className: cls, textContent: text, children: [], dataset: {}, scrollTop: 0, disabled: false, hidden: false, checked: false,
                classList: {add: c => list.add(c), remove: c => list.delete(c), contains: c => list.has(c), toggle: (c, on) => on ? list.add(c) : list.delete(c)},
                get firstChild() { return this.children[0]; },
                append(...xs) { this.children.push(...xs); },
                replaceChildren(...xs) { this.children = xs; },
                contains(n) { return this === n || this.children.some(c => c && c.contains && c.contains(n)); },
                querySelectorAll(sel) {
                  const out = [];
                  const match = n => sel === ".tl-frame" ? n.classList && n.classList.contains("tl-frame") : sel === "input[type=checkbox]" ? n.type === "checkbox" : false;
                  const walk = n => { for (const c of n.children || []) { if (match(c)) out.push(c); walk(c); } };
                  walk(this); return out;
                },
                querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
                focus() { document.activeElement = this; },
                scrollIntoView() {},
                getAttribute: k => k in attrs ? attrs[k] : null,
                setAttribute(k, v) { attrs[k] = String(v); },
              };
            };
            const el = makeEl, siSmall = () => el("img"), clearTimeout = () => {};
            const document = {addEventListener: (k, act) => key = act, removeEventListener: () => key = null, querySelector: () => null};
            const getElement = () => ({open: false, classList: {toggle() {}, remove() {}, add() {}}, querySelectorAll: () => []});
            const tab = () => view = {top: el(), v: el()};
            const findButtons = (root, cls) => {
              const out = [], walk = n => { if (!n) return; if (n.tag === "button" && (!cls || n.classList.contains(cls))) out.push(n); for (const c of n.children || []) walk(c); };
              walk(root); return out;
            };
            lpFollow = async (s, here, take) => {
              const d = {
                id: s.id, lead: active.some(x => x.site === id) ? id : other, members: [id, other], name: "Branch", modality: s.modality,
                ready: true, first: active[0]?.day || null, last: active[active.length - 1]?.day || null,
                total: active.length, shown: new Set(active.map(x => x.day)).size, pictures: [...active], removed: [...removed], left_out: [],
              };
              if (here()) take(d);
              return d;
            };
            const post = async (path, body) => {
              posts.push([path, body]);
              if (body.put_back) {
                const put = body.put_back[0];
                const idx = removed.findIndex(x => x.view === put.view);
                if (idx >= 0) active.push(...removed.splice(idx, 1));
                active.sort((a, b) => a.when.localeCompare(b.when));
                return {undo: []};
              }
              for (const f of body.frames) {
                if (!body.show) {
                  const idx = active.findIndex(x => x.view === f.view);
                  if (idx >= 0) removed.push(...active.splice(idx, 1));
                } else {
                  const idx = removed.findIndex(x => x.view === f.view);
                  if (idx >= 0) active.push(...removed.splice(idx, 1));
                }
              }
              active.sort((a, b) => a.when.localeCompare(b.when));
              return {undo: [{to: "/api/sites/lapse", body: {put_back: body.frames.map(f => ({view: f.view}))}}]};
            };
            const lpPlayer = (rg, pic, told) => ({rail: el(), acts: el(), line: el(), note: el(), data: () => ({pictures: active}), take(d) { told.taken(); }, play() {}, key() {}, clear() {}});
            const lpFilm = () => ({film: el(), save: el("button"), films() {}});
            location.hash = "#timelapses/" + id;
            await route();
            const editBtn = findButtons(view.v, "lp-edit")[0];
            editBtn.onclick();
            await route();
            const onFramesHash = location.hash;
            const initialCount = view.v.firstChild.querySelectorAll(".tl-frame").length;
            // Remove frame 1 with a single click on its Remove button.
            await findButtons(view.v.firstChild, "tl-remove")[0].onclick();
            const afterSingle = [active.length, removed.length];
            // Undo brings frame 1 back.
            const undoBtn = findButtons(view.top).find(b => b.textContent === "Undo");
            await undoBtn.onclick();
            const afterUndo = [active.length, removed.length];
            // Shift-select frames 1..3 and remove them together; lead shifts from `id` to `other`.
            const boxes = view.v.firstChild.querySelectorAll("input[type=checkbox]");
            boxes[0].checked = true; boxes[0].onclick({});
            boxes[2].checked = true; boxes[2].onclick({shiftKey: true});
            const batchBtn = findButtons(view.top, "btn")[0];
            await batchBtn.onclick();
            const afterBatch = [active.length, removed.length, view.top.firstChild.firstChild.href];
            // Put all back restores the whole series.
            const putAllBtn = findButtons(view.v).find(b => b.textContent === "Put all back");
            await putAllBtn.onclick();
            const afterPutAll = [active.length, removed.length];
            // Escape navigates back to the time-lapse player (even for an instrument literally named "frames").
            key({key: "Escape", preventDefault() {}});
            const returnedHash = location.hash;
            location.hash = "#timelapses/frames/" + other + "/frames";
            await route();
            const modalityNamedFrames = view.top.firstChild.children[1].textContent;
            return {onFramesHash, initialCount, afterSingle, afterUndo, afterBatch, afterPutAll, returnedHash, modalityNamedFrames, postCount: posts.length};
        """, waits=True)
        lead, other = "site-123456789abc", "site-123456789def"
        self.assertEqual(result["onFramesHash"], f"#timelapses/frames/{lead}")
        self.assertEqual(result["initialCount"], 4)
        self.assertEqual(result["afterSingle"], [3, 1])
        self.assertEqual(result["afterUndo"], [4, 0])
        self.assertEqual(result["afterBatch"], [1, 3, f"#timelapses/{other}"])
        self.assertEqual(result["afterPutAll"], [4, 0])
        self.assertEqual(result["returnedHash"], f"#timelapses/{lead}")
        self.assertEqual(result["modalityNamedFrames"], "Branch · Frames — Frames")
        self.assertEqual(result["postCount"], 4)

    def test_shift_selection_survives_shrinking_and_undo_and_navigation_guards_hold(self):
        if not __import__("shutil").which("osascript"):
            self.skipTest("osascript")
        source = page.page_html().replace("$(", "getElement(")
        helpers = "\n".join(re.search(rf"^function {name}\(.*?^}}", source, re.M | re.S)[0] for name in ("mediaLinks", "route", "tabLink"))
        helpers += "\n" + re.search(r"^function go\(.*?\}", source, re.M)[0]
        lapse_helpers = page_lapse.JS[:page_lapse.JS.index("function lpPlayer(")]
        result = scripted(source, ("brCap", "lbMany", "siAt", "siFile", "brTime"),
                          helpers + lapse_helpers + page_timelapses.JS.replace("$(", "getElement(") + START + """
            const STATE = {workspace: {photos: true, timelapses: true}};
            const location = {_h: "", get hash() { return this._h; }, set hash(v) { this._h = v.startsWith("#") ? v : "#" + v; }};
            const replaced = [], history = {replaceState(_s, _t, u) { replaced.push(u.href || u); }};
            const RG = {checked: false}, BR = {fenced: false}; Object.assign(LP, {how: "normalized", all: false});
            const TOKEN = "tok", scopedUrl = p => ({href: p, searchParams: {set() {}}}), matchMedia = () => ({matches: true});
            const messages = [], say = m => messages.push(m), brUrl = (k, f) => "/views/" + k + "-" + f;
            let view, key, failNext = false, holdPost = null;
            const mk = (siteId, n, day) => ({site: siteId, mark: "m1", view: `src-00000000000${n}#image`, source: `src-00000000000${n}`, day, when: `${day}T09:00:00`, from: "lapse"});
            let active = [mk(id, 1, "2026-01-01"), mk(other, 2, "2026-01-02"), mk(other, 3, "2026-01-03"), mk(other, 4, "2026-01-04"), mk(other, 5, "2026-01-05")], removed = [];
            const makeEl = (tag = "div", cls = "", text = "") => {
              const list = new Set((cls || "").split(/\\s+/).filter(Boolean)), attrs = {};
              return {
                tag, className: cls, textContent: text, children: [], dataset: {}, scrollTop: 0, disabled: false, hidden: false, checked: false,
                classList: {add: c => list.add(c), remove: c => list.delete(c), contains: c => list.has(c), toggle: (c, on) => on ? list.add(c) : list.delete(c)},
                get firstChild() { return this.children[0]; },
                append(...xs) { this.children.push(...xs); },
                replaceChildren(...xs) { this.children = xs; },
                contains(n) { return this === n || this.children.some(c => c && c.contains && c.contains(n)); },
                querySelectorAll(sel) {
                  const out = [];
                  const match = n => sel === ".tl-frame" ? n.classList && n.classList.contains("tl-frame") : sel === "input[type=checkbox]" ? n.type === "checkbox" : false;
                  const walk = n => { for (const c of n.children || []) { if (match(c)) out.push(c); walk(c); } };
                  walk(this); return out;
                },
                querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
                focus() { document.activeElement = this; },
                scrollIntoView() {},
                getAttribute: k => k in attrs ? attrs[k] : null,
                setAttribute(k, v) { attrs[k] = String(v); },
              };
            };
            const el = makeEl, siSmall = () => el("img"), clearTimeout = () => {};
            const document = {addEventListener: (k, act) => key = act, removeEventListener: () => key = null, querySelector: () => null};
            const getElement = () => ({open: false, classList: {toggle() {}, remove() {}, add() {}}, querySelectorAll: () => []});
            const tab = () => view = {top: el(), v: el()};
            const findButtons = (root, cls) => {
              const out = [], walk = n => { if (!n) return; if (n.tag === "button" && (!cls || n.classList.contains(cls))) out.push(n); for (const c of n.children || []) walk(c); };
              walk(root); return out;
            };
            const api = async () => ({sites, run: {running: false}});
            lpFollow = async (s, here, take) => {
              const d = {
                id: s.id, lead: active.some(x => x.site === id) ? id : other, members: [id, other], name: "Branch", modality: s.modality,
                ready: true, first: active[0]?.day || null, last: active[active.length - 1]?.day || null,
                total: active.length, shown: new Set(active.map(x => x.day)).size, pictures: [...active], removed: [...removed], left_out: [],
              };
              if (here()) take(d);
              return d;
            };
            const post = async (path, body) => {
              if (holdPost) await new Promise(ok => holdPost = ok);
              if (failNext) { failNext = false; throw new Error("network down"); }
              if (body.put_back) {
                for (const put of body.put_back) {
                  const idx = removed.findIndex(x => x.view === put.view);
                  if (idx >= 0) active.push(...removed.splice(idx, 1));
                }
                active.sort((a, b) => a.when.localeCompare(b.when));
                return {undo: []};
              }
              for (const f of body.frames) {
                const idx = active.findIndex(x => x.view === f.view);
                if (idx >= 0) removed.push(...active.splice(idx, 1));
              }
              active.sort((a, b) => a.when.localeCompare(b.when));
              return {undo: [{to: "/api/sites/lapse", body: {put_back: body.frames.map(f => ({view: f.view}))}}]};
            };

            location.hash = "#timelapses/frames/" + id;
            await route();
            // 1) Click D (index 3, view 4), remove E (last frame, index 4, view 5) after selecting it, then Shift-click first frame without throwing.
            let boxes = view.v.firstChild.querySelectorAll("input[type=checkbox]");
            boxes[4].checked = true; boxes[4].onclick({});
            await findButtons(view.top, "btn")[0].onclick(); // removes E (index 4); list now has 4 frames (A, B, C, D)
            boxes = view.v.firstChild.querySelectorAll("input[type=checkbox]");
            boxes[0].checked = true; boxes[0].onclick({shiftKey: true}); // old anchor E is gone, no TypeError!
            const pickedAfterRemovedAnchor = boxes.map(b => b.checked);
            boxes[0].checked = false; boxes[0].onclick({});

            // 2) Click D (now index 3, view 4), remove A (index 0) individually, then Shift-click B (now index 0, view 2) -> selects B, C, D (not out-of-range).
            boxes[3].checked = true; boxes[3].onclick({});
            await findButtons(view.v.firstChild, "tl-remove")[0].onclick(); // removes A; list now [B, C, D]
            boxes = view.v.firstChild.querySelectorAll("input[type=checkbox]");
            boxes[0].checked = true; boxes[0].onclick({shiftKey: true}); // B..D
            const shiftedRange = boxes.map(b => b.checked);

            // 3) Failed Undo preserves the Undo button so a retry succeeds.
            failNext = true;
            await findButtons(view.top).find(b => b.textContent === "Undo").onclick();
            const undoKeptAfterFailure = Boolean(findButtons(view.top).find(b => b.textContent === "Undo"));
            await findButtons(view.top).find(b => b.textContent === "Undo").onclick();
            const restoredCountAfterRetry = active.length;

            // 4) Navigating away before a lead-changing removal POST resolves never rewrites the new screen's URL.
            replaced.length = 0;
            holdPost = true;
            const pendingEdit = findButtons(view.v.firstChild, "tl-remove")[0].onclick(); // removes A (`id`), shifting lead to `other`
            location.hash = "#timelapses";
            await route();
            const release = holdPost; holdPost = null; release();
            await pendingEdit;
            return {pickedAfterRemovedAnchor, shiftedRange, undoKeptAfterFailure, restoredCountAfterRetry, galleryHash: location.hash, replacedAfterLeave: replaced};
        """, waits=True)
        self.assertEqual(result["pickedAfterRemovedAnchor"], [True, False, False, False])
        self.assertEqual(result["shiftedRange"], [True, True, True])
        self.assertTrue(result["undoKeptAfterFailure"])
        self.assertEqual(result["restoredCountAfterRetry"], 4)
        self.assertEqual(result["galleryHash"], "#timelapses")
        self.assertEqual(result["replacedAfterLeave"], [])


