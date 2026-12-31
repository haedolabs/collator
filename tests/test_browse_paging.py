"""Browse a made-up collection in the page's own grid and viewer."""
import sys
import unittest

import test_page_lapse
from collator import page_browse, page_labels


@unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
class BrowsePagingTests(unittest.TestCase):
    def browse(self, body):
        return test_page_lapse.scripted("", (), page_browse.JS + """
            const el = (tag, cls, textContent) => ({tag, cls, textContent, isConnected: true, children: [], dataset: {},
              classList: {add() {}, toggle() {}}, style: {setProperty() {}}, setAttribute(k, v) { this[k] = v; },
              append(...nodes) { this.children.push(...nodes); }, replaceChildren(...nodes) { this.children = nodes; },
              querySelectorAll() { return []; }, addEventListener() {}, removeEventListener() {}, remove() { this.isConnected = false; }});
            const document = {...el(), body: el()}, window = el(), top = el(), v = el(), tab = () => ({top, v});
            const Image = class {}, traceLink = () => el("a"), messages = [];
            const ResizeObserver = class { observe() {} disconnect() {} };
            const STATE = {workspace: {labels: false}}, say = text => messages.push(text), clearTimeout = () => {}, clearInterval = () => {};
            const TOKEN = "", scopedUrl = () => ({searchParams: {set() {}}});
            const URLSearchParams = class { constructor(params) { this.params = params; } toString() { return JSON.stringify(this.params); } };
            let scroll, slide, revision = "one", requests = [];
            const setInterval = fn => { slide = fn; return 1; };
            const IntersectionObserver = class {
              constructor(fn) { scroll = () => fn([{isIntersecting: true}]); }
              disconnect() {} observe() {} unobserve() {}
            };
            const items = Array.from({length: 2 * BR_LIMIT + 1}, (_, i) => ({id: String(i), name: "Clip " + i, kind: "video",
              taken: i === 2 * BR_LIMIT ? null : "2024-02-02", subject: "Birds", words: "yellow"}));
            let api = async path => {
              if (path.includes("/item?")) return new Promise(() => {});
              const p = JSON.parse(path.split("?")[1]); requests.push(p);
              const offset = p.revision && p.revision !== revision ? 0 : p.offset;
              return {offset, revision, matched: items.length, total: 800, subjects: ["Birds", "Fish"], withheld: 1,
                items: items.slice(offset, offset + p.limit)};
            };
            const grid = () => v.children[0].children[0].children;
            const bar = name => top.children[0].children.find(c => c["aria-label"] === name || c.textContent === name);
            const control = text => document.body.children.at(-1).children[0].children.find(b => b.textContent === text && !b.hidden);
            const badge = cell => cell.children.find(c => c.cls === "br-mistake");
            const choice = text => top.children[1].children.find(c => c.cls === "row").children.find(b => b.textContent === text);
            const writes = [];
            let post = async (path, body) => { writes.push([path, body]); return {changed: body.ids}; };
            async function withMistakes() {
              STATE.workspace.regions = true;
              items[0].kind = "image"; items.forEach((r, i) => r.mistake = i === 1);
              await browseView();
              const cells = () => grid().filter(g => g.cls === "br-grid").flatMap(g => g.children);
              v.children[0].children[0].querySelectorAll = () => cells();
              v.children[0].querySelector = selector => {
                const cell = cells().find(c => selector.includes('"' + c.dataset.id + '"'));
                return cell && badge(cell);
              };
            }
        """ + body, waits=True)

    def test_hidden_suggestions_do_not_return_with_a_late_reply(self):
        got = self.browse(page_labels.JS + """
            const $ = id => document.body.children.find(n => n.id === id);
            const read = api, requestsByField = [];
            api = path => path.startsWith("/api/labels?") ?
                new Promise(done => requestsByField.push(name => done({labels: [{name}]}))) : read(path);
            const names = () => $("lb-known-label").children.map(o => o.value);
            BR.fenced = true; await browseView(); lbAdder(() => {});
            requestsByField[0]("Restricted"); await Promise.resolve();
            const visible = names();
            lbKnown("label", true);
            bar("Hide fenced").onclick(); await Promise.resolve();
            lbAdder(() => {}); const waiting = names();
            if (requestsByField[2]) requestsByField[2]("Open");
            await Promise.resolve(); requestsByField[1]("Restricted"); await Promise.resolve();
            return [visible, waiting, names()];
        """)
        self.assertEqual(got, [["Restricted"], [], ["Open"]])

    def test_scroll_and_compare_across_pages(self):
        got = self.browse("""
            BR.fenced = true; BR.filters.subject = "Birds"; await browseView();
            const first = grid()[1].children[0], initial = [requests.length, grid()[1].children.length, bar("Subject").children.length];
            first.onclick({metaKey: true}); await scroll(); await scroll();
            const last = grid()[3].children[0]; last.onclick({shiftKey: true});
            return [initial, requests.map(p => [p.offset, p.subject, p.fenced]), grid()[1].children.length, grid()[2].textContent,
              first === grid()[1].children[0], last.dataset.id, bar("Compare two").disabled];
        """)
        self.assertEqual(got, [[1, 200, 3], [[i, "Birds", 1] for i in (0, 200, 400)], 400, "No date", True, "400", False])

    def test_viewer_wraps_and_slideshow_crosses_a_page(self):
        got = self.browse("""
            await browseView(); grid()[1].children[0].onclick({});
            const head = document.body.children[0].children[0].children;
            const click = text => head.find(b => b.textContent === text).onclick();
            await click("‹"); const last = head[0].textContent;
            await click("›"); const first = head[0].textContent;
            click("Slideshow"); for (let i = 0; i < BR_LIMIT; i++) await slide();
            const next = head[0].textContent; await scroll();
            return [last, first, next, requests.map(p => p.offset)];
        """)
        self.assertEqual(got, ["401 / 401  ·  Clip 400  ·  no date", "1 / 401  ·  Clip 0  ·  2024-02-02",
                               "201 / 401  ·  Clip 200  ·  2024-02-02", [0, 400, 200]])

    def test_viewer_marks_the_photo_on_screen_and_restores_it_without_closing(self):
        got = self.browse("""
            BR.fenced = true; await withMistakes();
            const first = grid()[1].children[0]; first.onclick({});
            control("Slideshow").onclick(); await control("Hide as mistake").onclick();
            const hidden = [badge(first).hidden, !!control("Slideshow"), !!control("Restore to map")];
            await control("Restore to map").onclick();
            await control("‹").onclick(); await control("Hide as mistake").onclick();
            await scroll(); await scroll();
            return [hidden, badge(first).hidden, badge(grid()[3].children[0]).hidden, writes];
        """)
        self.assertEqual(got, [[False, True, True], True, False, [
            ["/api/regions/mistakes", {"ids": [sid], "hidden": hidden, "fenced": True}]
            for sid, hidden in (("0", True), ("0", False), ("400", True))]])

    def test_a_save_follows_its_photo_and_a_failed_save_can_be_retried(self):
        got = self.browse("""
            await withMistakes();
            const first = grid()[1].children[0]; first.onclick({});
            const send = post; let finish;
            post = (path, body) => new Promise(done => { finish = () => done(send(path, body)); });
            const pending = control("Hide as mistake").onclick();
            await control("›").onclick(); await control("›").onclick();
            finish(); await pending;
            post = async () => { throw Error("Could not save"); };
            await control("Hide as mistake").onclick();
            const failed = [messages.at(-1), control("Hide as mistake").disabled, badge(grid()[1].children[2]).hidden];
            post = send; await control("Hide as mistake").onclick();
            return [badge(first).hidden, failed, !!control("Restore to map"), writes.map(w => w[1].ids)];
        """)
        self.assertEqual(got, [False, ["Could not save", False, True], True, [["0"], ["2"]]])

    def test_late_details_cannot_undo_a_save_or_leave_a_stale_selection(self):
        got = self.browse(page_labels.JS + """
            await withMistakes();
            let finish;
            api = () => new Promise(done => { finish = () => done({...items[0], frames: [], speech: []}); });
            const first = grid()[1].children[0]; first.onclick({shiftKey: true}); first.onclick({});
            await control("Hide as mistake").onclick();
            finish(); await Promise.resolve();
            return [!badge(first).hidden, !!control("Restore to map"), !!choice("Restore to map")];
        """)
        self.assertEqual(got, [True, True, True])

    def test_bulk_actions_change_only_the_matching_selection(self):
        got = self.browse(page_labels.JS + """
            await withMistakes();
            const cells = grid()[1].children, pick = i => cells[i].onclick({metaKey: true});
            pick(0); pick(1); pick(2); await choice("Hide as mistake (2)").onclick();
            const marked = cells.slice(0, 3).map(c => !badge(c).hidden);
            pick(0); pick(2); await choice("Restore to map").onclick();
            return [marked, cells.slice(0, 3).map(c => !badge(c).hidden), BR.picked.size, writes.map(w => w[1])];
        """)
        self.assertEqual(got, [[True, True, True], [False, True, False], 0, [
            {"ids": ["0", "2"], "hidden": hidden, "fenced": False} for hidden in (True, False)]])

    def test_new_revision_replaces_the_grid(self):
        got = self.browse("""
            await browseView(); revision = "two"; items.reverse(); await scroll();
            return [requests.map(p => [p.offset, p.revision]), grid()[1].children[0].dataset.id, grid()[3].children.length];
        """)
        self.assertEqual(got, [[[0, None], [200, "one"], [0, None]], "400", 199])

    def test_simultaneous_scroll_callbacks_append_each_page_once(self):
        got = self.browse("""
            await browseView(); await Promise.all([scroll(), scroll()]);
            const cells = grid()[1].children;
            await scroll();
            return [requests.map(p => p.offset), cells.length, new Set(cells.map(c => c.dataset.id)).size,
                    grid()[3]?.children[0].dataset.id];
        """)
        self.assertEqual(got, [[0, 200, 400], 400, 400, "400"])

    def test_late_page_cannot_append_to_another_filter(self):
        got = self.browse("""
            await browseView();
            const read = api; let release;
            api = path => new Promise(ok => { release = () => ok(read(path)); });
            const late = scroll(); api = read;
            const order = bar("Order"); order.value = "new"; await order.oninput();
            release(); await late;
            return [requests.map(p => [p.order, p.offset]), grid()[1].children.length];
        """)
        self.assertEqual(got, [[["old", 0], ["new", 0], ["old", 200]], 200])

    def test_old_engine_searches_words_and_name_on_the_page(self):
        got = self.browse("""
            api = async () => ({items, withheld: 0}); BR.filters.q = "Yellow 40"; await browseView();
            const order = bar("Order"); order.value = "new"; await order.oninput();
            return grid().filter(x => x.cls === "br-grid").flatMap(x => x.children.map(c => c.dataset.id));
        """)
        self.assertEqual(got, ["400", "340", "240", "140", "40"])
