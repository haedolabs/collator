"""The gallery and the player, with invented sites, subjects and instruments."""
import re
import sys
import tempfile
import unittest
from pathlib import Path

from _helpers import PROFILES, TempCache
from collator import page, page_timelapses, workspace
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
