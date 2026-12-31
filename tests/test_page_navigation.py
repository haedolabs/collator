"""The workspace menu follows the engine and retains direct routes outside the main row."""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _helpers import GROWTH_RINGS, PROFILES, TempCache
from collator import addons, page, workspace
from test_page_lapse import scripted


class Navigation(unittest.TestCase):
    def test_state_reports_usable_modules_without_importing_them(self):
        with TempCache(), tempfile.TemporaryDirectory() as root, patch.object(addons, "load", side_effect=AssertionError):
            for name in PROFILES:
                with self.subTest(profile=name):
                    ws = workspace.init(Path(root) / name, name)
                    app = page.App(ws)
                    self.assertEqual(app.state({})["workspace"]["modules"], [])
                    addons.add(GROWTH_RINGS)
                    self.assertEqual([m["title"] for m in app.state({})["workspace"]["modules"]], ["Growth Rings"])
                    addons.remove("growth-rings")
                    self.assertEqual(app.state({})["workspace"]["modules"], [])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_menu_follows_the_workspace_without_losing_routes(self):
        html = page.page_html().replace("$(", "getElement(")
        result = scripted(html, ("TABS", "mediaLinks", "menuSections", "renderNavigation", "route"), """
            const STATE = {workspace: {}}, location = {}, currentTab = "";
            const nav = {rows: [], replaceChildren() {this.rows=[];}, append(b) {this.rows.push(b.dataset.k);}};
            const el = () => ({dataset: {}, setAttribute() {}});
            const getElement = id => id === "tabs" ? nav : ({classList: {toggle(){},add(){},remove(){}}, querySelectorAll() {return [];}});
            const show = k => k, unavailable = () => "unavailable", traceView = id => id;
            const run = hash => {location.hash = hash; return route();};
            const keys = () => menuSections().flatMap(s => s[2].map(link => link[0]));
            renderNavigation();
            const basic = [nav.rows, keys(), run("#check"), run("#trace/src-01%23l1"), run("#trace/%xx"), run("#photos")];
            STATE.workspace = {photos:true, regions:true, labels:true, matches:true, results:[{id:"a"}],
              modules:[{id:"rings",title:"Growth Rings"}], media_menu:{browse:true,photos:false,matches:false}};
            renderNavigation();
            const video = [nav.rows, keys()];
            STATE.workspace = {photos:true,regions:true,regions_title:"Study map"};
            renderNavigation();
            const older = [nav.rows,mediaLinks()];
            JSON.stringify([basic,video,older]);
        """)
        basic, video, older = result
        self.assertNotIn("check", basic[0])
        self.assertIn("check", basic[1])
        self.assertEqual(basic[2:], ["check", "src-01#l1", "unavailable", "unavailable"])
        self.assertFalse({"modules", "results", "media"} & set(basic[0]))
        self.assertTrue({"modules", "results", "media"} <= set(video[0]))
        self.assertTrue({"plugins/rings", "browse", "labels", "regions"} <= set(video[1]))
        self.assertFalse({"matches", "photos"} & set(video[1]))
        self.assertLess(video[1].index("check"), video[1].index("plugins/rings"))
        self.assertNotIn("modules", older[0])
        self.assertIn(["regions", "Study map"], older[1])
        self.assertIn(["photos", "Choose photo areas"], older[1])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_old_refresh_cannot_put_back_a_removed_module(self):
        refresh = re.search(r"^async function refreshPicker\(.*?^}", page.PAGE, re.M | re.S)[0]
        result = scripted("", (), refresh + """
            let pickerRequest = 0;
            const state = modules => ({workspace: {root: "A", modules}, workspaces: modules});
            const STATE = state(["earlier"]), calls = [], changes = [], errors = [];
            const api = () => new Promise((resolve, reject) => calls.push({resolve, reject}));
            const $ = () => ({open:false}), say = text => errors.push(text);
            const menuSections = () => STATE.workspace.modules;
            const renderNavigation = () => changes.push(STATE.workspace.modules);
            const renderPicker = () => {};
            const first = refreshPicker(), second = refreshPicker(), latest = refreshPicker();
            calls[2].resolve(state(["current"])); await latest;
            calls[1].resolve(state(["removed"])); await second;
            calls[0].reject(Error("old request")); await first;
            return [STATE.workspace.modules, STATE.workspaces, changes, errors];
        """, waits=True)
        self.assertEqual(result, [["current"], ["current"], [["current"]], []])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_bad_module_link_leaves_a_route_back(self):
        resource = re.search(r"^async function resourceView\(.*?^}", page.PAGE, re.M | re.S)[0]
        result = scripted("", (), resource + """
            const STATE = {workspace: {modules: []}}, nodes = [], box = {append(...items) { nodes.push(...items); }};
            const frame = () => ({top:box, v:box}), el = (tag, cls, label) => ({label});
            const tabLink = key => ({href: "#" + key}), appendModules = () => {};
            await resourceView("plugins", "%E0");
            return nodes.map(n => n.href || n.label);
        """, waits=True)
        self.assertIn("This link is incomplete.", result)
        self.assertIn("#plugins", result)
