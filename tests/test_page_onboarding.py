"""The local page, from a first file to a quote checked at its place."""
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

import test_page_lapse
from _helpers import PROFILES, TempCache, fence_for_index
from collator import page, workspace


def scripted(replies, body):
    names = ("tabLink", "startSearch", "afterIntake", "quoteGuide", "show", "passage", "resourceButton", "traceView")
    source = "\n".join(re.search(rf"^(?:async )?function {name}\(.*?^}}", page.PAGE, re.M | re.S)[0] for name in names)
    return test_page_lapse.scripted("", (), source + """
        const el = (tag, cls, textContent = "") => ({tag, cls, textContent, children: [], style: {}, isConnected: true,
          focus() {}, setAttribute(k, v) { this[k] = v; }, hasChildNodes() { return this.children.length > 0; },
          append(...nodes) { this.children.push(...nodes); }, prepend(node) { this.children.unshift(node); },
          appendChild(node) { this.append(node); }, replaceChildren(...nodes) { this.children = nodes; },
          set innerHTML(text) { this.children = []; }, querySelector(key) { return this.map || null; }});
        const STATE = {workspace: {fences: []}}, FormData = class {append() {}}, URLSearchParams = class {};
        let top, v, empty = true;
        const tab = () => ({top: top = el(), v: v = el()}), traceLink = fenceTag = () => el(),
          drawMap = async box => { box.map = {querySelector: () => !empty}; },
          remember = () => {}, showTrail = () => {}, say = text => { if (text) throw Error(text); };
        const all = node => typeof node === "string" ? [] : [node, ...node.children.flatMap(all)];
        const by = (test, root = v) => all(root).find(test), links = () => all(v).filter(x => x.href).map(x => x.href);
        const requests = [], replies = """ + json.dumps(replies) + """;
        const api = async url => { requests.push(url); return replies[url.split("?")[0]]; };
    """ + body, waits=True)


class FirstFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__)

    def test_fenced_passage_waits_for_a_separate_request(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                app = page.App(ws)
                fence = fence_for_index(ws.profile)
                source = app.add([("note.txt", b"The door is blue.")], {"fence": [fence]})["added"][0]["id"]
                loc = source + "#l1"
                trace = app.trace({"item": loc})
                self.assertTrue(trace["text_held"])
                self.assertIsNone(trace["state"])
                self.assertNotIn("door is blue", json.dumps(trace))
                self.assertNotIn("door is blue", app.map({"item": loc})["figure"])
                self.assertEqual(app.trace({"item": loc, "fenced": "1"})["state"]["text"], ["The door is blue."])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_legacy_and_current_engines_reveal_only_after_a_click(self):
        loc = "src-0123456789ab#l1"
        for legacy in (False, True):
            trace = dict(item=loc, name="note.txt", fences=["held"], came_from=[], history=[], made_from=[],
                         rests_on_it=[], related=[], receipts=[], state=None, text_held=True)
            if legacy:
                del trace["text_held"]
                trace["state"] = {"text": ["Hidden words here"]}
            got = scripted({"/api/trace": trace, "/api/show": {"name": "note.txt", "fenced": ["held"],
                                                               "lines": [{"text": "Hidden words here"}]}}, """
                const open = () => traceView(replies["/api/trace"].item);
                const revealed = () => JSON.stringify(v).includes("Hidden words here");
                await open();
                const before = [revealed(), requests.length, links()];
                await by(x => x.tag === "button").onclick();
                const after = [revealed(), requests[1], links()];
                await open();
                return [before, after, revealed()];
            """)
            self.assertEqual(got, [[False, 1, []], [True, "/api/show?loc=src-0123456789ab%23l1&fenced=1", []], False])

    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_first_search_trace_and_working_draft(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                app = page.App(workspace.init(self.root / profile, profile))
                self.assertNotRegex(app.map({"view": "counts"})["figure"], r"data-(item|scope)=")
                added = app.add([("note.txt", b"The box is by the door.")], {})
                self.assertRegex(app.map({"view": "counts"})["figure"], r"data-(item|scope)=")
                found = app.find({"q": "box"})
                loc = found["hits"][0]["locator"]
                replies = {"/api/add": added, "/api/find": found, "/api/show": app.show({"loc": loc}),
                           "/api/trace": app.trace({"item": loc}), "/api/data-sources/search": {"editions": []}}
                got = scripted(replies, """
                    await show("find"); const first = links();
                    await show("add"); by(x => x.type === "file", top).files = [{name: "note.txt"}];
                    await by(x => x.tag === "button", top).onclick(); const added = links();
                    empty = false; await show("find"); const later = links();
                    by(x => x.type === "text", top).value = "box";
                    await by(x => x.tag === "button", top).onclick();
                    const read = by(x => x.tag === "button"); await read.onclick();
                    const reading = by(x => x.tag === "pre").textContent;
                    await read.onclick();
                    const trace = links()[0]; await traceView(decodeURIComponent(trace.slice(7)));
                    const example = by(x => x.tag === "pre", by(x => x.tag === "details")).textContent;
                    return [first, added, later, reading, trace, links(), example];
                """)
                self.assertEqual(got[:3], [["#add"], ["#find", "#status"], []])
                self.assertIn("The box is by the door.", got[3])
                self.assertEqual(got[4:6], ["#trace/" + loc.replace("#", "%23"), ["#check"]])
                report = app.check([("draft.txt", got[6].encode())], {})
                self.assertEqual({(f["check"], f["level"]) for f in report["findings"]},
                                 {("citation", "ok"), ("quote", "ok")})
