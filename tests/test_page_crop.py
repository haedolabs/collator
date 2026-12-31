"""Detail inside a day's aligned video thumbnails, on made-up pictures only."""
import sys
import unittest

import test_page_lapse
from collator import page_frames


@unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
class CropTests(unittest.TestCase):
    def test_detail_in_the_window_and_coverage(self):
        got = test_page_lapse.scripted(page_frames.JS, ("swCropScore",), """
            const side = 240, fit = {a: [1, 0], b: [0, 0], aspects: [1, 1], sure: .9};
            const score = (pixels, change = {}, view = [0, 0, 1, 1]) => swCropScore(pixels, side, {...fit, ...change}, view);
            function picture(value) {
                const data = new Uint8ClampedArray(side * side * 4);
                for (let i = 0; i < side * side; i++) {
                    const n = value(i % side, Math.floor(i / side)); data.set([n, n, n, 255], i * 4);
                }
                return data;
            }
            const pattern = (x, y, period) => 120 + 24 * Math.sin(x / period) + 18 * Math.cos(y / period);
            const sharp = picture((x, y) => pattern(x, y, 1.5)), soft = picture((x, y) => pattern(x, y, 6));
            const rim = picture((x, y) => pattern(x, y, Math.hypot(x-120, y-120) > 109 ? 1.5 : 6));
            const moved = {b: [.22, 0]}, fine = score(sharp);
            JSON.stringify([fine > 2 * score(soft), fine > 2 * score(rim), score(sharp, moved) < fine,
              score(sharp, moved, [.25, .25, .5, .5]) === fine, score(sharp, {a: [0, 1], b: [1, 0]}) === fine,
              score(sharp, {mirror: true, b: [1, 0]}) === fine, score(sharp, {b: [.65, 0]}),
              score(sharp, {sure: 0}), score(picture(() => 126)), score(picture(() => 255)),
              score(picture((x, y) => (x+y)%2 ? 36 : 205))])
        """)
        self.assertEqual(got, [True] * 6 + [None] * 5)

    def run_strip(self, body):
        source = page_frames.JS
        strip = source[source.index("const SW_BEST ="):source.index("// The player in a site")]
        return test_page_lapse.scripted(source, (), strip + """
            const day = "2026-01-01", BR = {fenced: false}, SI = {level: "wide"}, SI_CELL = 240, swClock = String;
            const siUrl = () => "", siEdge = () => "", site = {id: "A", views: [{view: "photo"}], window: {wide: [0,0,1,1]}};
            const stills = ["shown", "soft", "failed", "sharp"].map((view, i) => ({view, day, at_ms: i, fit: {}}));
            const api = async () => ({order: ["shown", "photo", "soft", "failed", "sharp"], stills, shown: "shown", photo: "photo"});
            const el = () => ({isConnected: true, children: [], classList: {add() {}}, append(...nodes) { this.children.push(...nodes); },
                replaceChildren(...nodes) { this.children = nodes; }, setAttribute(k, v) { this[k] = v; }, getAttribute(k) { return this[k] || ""; }, remove() {}});
            let sort, picked = "", opened = "", pending = [];
            const rg = {button(cls, text, title, click) { return {click}; }};
            const lpSeg = (rg, label, choices, now, click) => { sort = click; return {...el(), mark() {}}; };
            const v = {site: () => site, start: list => list[0], peek: x => { picked = x.view; }, open: x => { opened = x.view; },
                few(list, initial, click) { const cells = el();
                    for (const [name] of list) cells.append({...el(), name, click: () => click(name), querySelector: () => name});
                    return cells; }};
            swCropRead = (name, fit, window, live) => new Promise(ok => pending.push(() => ok(live() && window === site.window.wide ?
                ({shown: 5, sharp: 4, soft: 1})[name] || null : null)));
            const finish = () => pending.splice(0).reverse().forEach(done => done());
            const box = swStills(rg, v, day); await Promise.resolve();
            const cells = box.children[3], order = () => cells.children.map(x => x.name).join(" ");
        """ + body, waits=True)

    def test_order_preserves_pictures_failed_reads_and_selection(self):
        got = self.run_strip("""
            const run = sort(true); cells.children[2].click(); finish(); await run;
            const sorted = order(), first = cells.children[0], tagged = first.getAttribute("aria-label").includes("first by crop detail");
            box.children[4].children[0].click(); const selected = cells.children[4]["aria-pressed"];
            await sort(false);
            return [sorted, tagged, selected, picked, opened, order(), first.getAttribute("aria-label").includes("first by crop detail")];
        """)
        self.assertEqual(got, ["shown photo sharp failed soft", True, True, "soft", "soft", "shown photo soft failed sharp", False])

    def test_a_late_read_does_not_reorder_a_restored_or_fenced_strip(self):
        got = self.run_strip("""
            const stale = sort(true); await sort(false); finish(); await stale;
            const restored = order(), late = sort(true); BR.fenced = true; finish(); await late;
            cells.children[2].click();
            return [restored, order(), picked];
        """)
        self.assertEqual(got, ["shown photo soft failed sharp", "shown photo soft failed sharp", ""])
