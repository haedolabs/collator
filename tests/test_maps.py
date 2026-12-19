"""Maps: a workspace's whole chain in five lanes, any item's chain, folded to a size or into its counts, and the matrix
of questions and sentences against the files they rest on; for the person, for an assistant, and in files written for
others. Under both profiles, on made-up files."""
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from collator import basis as B
from collator import graph as GR
from collator import issues as IS
from collator import mapdraw as MD
from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

LEVEL = {"court-matter": "produced-document", "research-archive": "preprint"}


def run(argv, env=None):
    out = io.StringIO()
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(argv)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue()


def record(profile, what, when="2026-02-01"):
    if profile == "court-matter":
        return "event", {"date": when, "what": what}
    return "statement", {"said": what, "recorded_on": when}


class MapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "letter.txt").write_text("Dear Pat,\nYour schedule is reduced to 24 hours a week.\n"
                                              "The change starts on February 1, 2026.\n", encoding="utf-8")
        (self.base / "clinic.txt").write_text("Light duty for six weeks.\n", encoding="utf-8")
        (self.base / "other.txt").write_text("Nothing here is cited.\n", encoding="utf-8")
        rows = ["id,date,description,amount"] + [f"L{i},2026-01-{i:02d},Deposit {i},{100 + i}.00" for i in range(1, 31)]
        (self.base / "ledger.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile, private=None):
        ws = W.init(self.base / f"ws-{profile}", profile)
        letter = S.add_paths(ws, [self.base / "letter.txt"]).added[0]["id"]
        clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=["health"]).added[0]["id"]
        other = S.add_paths(ws, [self.base / "other.txt"]).added[0]["id"]
        TB.add_table(ws, self.base / "ledger.csv", why="the bank's ledger")
        rtype, values = record(profile, "Hours reduced to 24 a week")
        rec = R.create(ws, rtype, values, [("Your schedule is reduced to 24 hours a week.", letter)], why="from the letter")["id"]
        issue = IS.add_issue(ws, "Did the income change?", why="the question")["id"]
        yes = IS.add_theory(ws, issue, "Yes: the hours were cut", offered_by="Pat", why="one answer")["id"]
        no = IS.add_theory(ws, issue, "No: the change is short", offered_by="Sam", why="the other")["id"]
        cut = IS.add_part(ws, yes, "The income fell", why="what must hold")["id"]
        short = IS.add_part(ws, no, "The change ends soon", why="what must hold")["id"]
        IS.weigh(ws, "ledger/L9", cut, "for", why="a smaller deposit")
        IS.weigh(ws, clinic, cut, "for", why="light duty")
        run(["basis", letter, "--set", LEVEL[profile], "--why", "t", "-w", str(ws.root)])
        name = f"{private} " if private else ""
        good = self.base / f"good-{profile}.txt"
        good.write_text(f"The schedule was cut to 24 hours a week [{rec}].\n\nThe ledger shows the smaller deposit [ledger/L9].\n\n"
                        f"{name}The deposit was $9,999.\n", encoding="utf-8")
        code, out = run(["check", str(good), "--seal", "-w", str(ws.root)])
        self.assertIn("Receipt", out)
        bad = self.base / f"bad-{profile}.txt"
        bad.write_text(f"The letter says “the hours were raised” [{letter}#l2].\n", encoding="utf-8")
        run(["check", str(bad), "-w", str(ws.root)])
        if private:
            run(["private", "add", private, "-w", str(ws.root)])
        return ws, {"letter": letter, "clinic": clinic, "other": other, "rec": rec, "issue": issue, "yes": yes, "no": no,
                    "cut": cut, "short": short}

    def test_the_whole_map_in_five_lanes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                m = GR.fold(GR.build(ws))
                try:
                    d = m.as_json()
                finally:
                    m.close()
                lane = {b["id"]: b["lane"] for b in d["boxes"]}
                self.assertEqual(lane[i["letter"]], "Files")
                self.assertEqual(lane[i["letter"] + "#l2"], "Places")
                self.assertEqual(lane[i["rec"]], "Items")
                self.assertEqual({lane[i[k]] for k in ("issue", "yes", "cut")}, {"Questions and drafts"})
                self.assertTrue(any(b["kind"] == "receipt" and b["lane"] == "Receipts" for b in d["boxes"]))
                links = {(x["from"], x["to"]): x for x in d["links"]}
                self.assertEqual(links[(i["letter"] + "#l2", i["rec"])]["style"], "found")
                weighed = links[("ledger/L9", i["cut"])]
                self.assertEqual((weighed["style"], weighed["port"]), ("recorded", "for"), "a person's weighing, on its port")
                stops = [x for x in d["links"] if x["style"] == "stop"]
                self.assertTrue(stops, "the misquote is a link to fix")
                self.assertGreaterEqual(d["summary"]["dangling"], 1, "the figure that rests on nothing")
                folded = [b for b in d["boxes"] if b["kind"] == "bundle" and b["group"] == "table:ledger"]
                self.assertEqual(len(folded), 1)
                self.assertEqual(folded[0]["count"], 29, "the rows nothing rests on fold; the weighed row stays")
                self.assertIn("ledger/L9", lane)
                parts = {b["id"]: b for b in d["boxes"]}
                self.assertIn("for", parts[i["cut"]]["ports"])
                self.assertEqual(d["inside"][i["cut"]], i["yes"])
                self.assertEqual(d["inside"][i["yes"]], i["issue"])
                self.assertEqual(parts[i["letter"]]["level"], B.scale(ws.profile)["levels"][LEVEL[profile]]["rank"])

    def test_an_items_chain_back_to_its_file_and_on_to_its_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                m = GR.build(ws, [i["rec"]])
                try:
                    ids = set(m.boxes)
                    self.assertTrue(m.scope.startswith("the chain of Hours reduced"), m.scope)
                finally:
                    m.close()
                self.assertTrue({i["rec"], i["letter"], i["letter"] + "#l2"} <= ids)
                self.assertTrue(any(x.startswith("drf-") and "#" in x for x in ids), "the passage citing it")
                self.assertTrue(any(x.startswith("rct-") for x in ids), "the receipt that sealed the draft")
                self.assertNotIn(i["other"], ids, "nothing unrelated")
                m = GR.build(ws, [i["cut"]])
                try:
                    self.assertTrue({"ledger/L9", i["yes"], i["issue"], i["clinic"]} <= set(m.boxes))
                    self.assertNotIn(i["no"], m.boxes, "a rival theory is not in this part's chain")
                finally:
                    m.close()
                m = GR.build(ws, [i["rec"]], steps=1)
                try:
                    self.assertNotIn(i["letter"], m.boxes, "one step back reaches the place, not the file")
                finally:
                    m.close()
                with self.assertRaises(GR.MapError):
                    GR.build(ws, ["rec-9999"])

    def test_folding_and_counts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                m = GR.build(ws)
                try:
                    before = sum(1 for b in m.boxes.values() if b["lane"] == GR.ITEMS)
                    GR.fold(m, counts=True)
                    after = sum(b["count"] for b in m.boxes.values() if b["lane"] == GR.ITEMS)
                    self.assertEqual(after, before, "every item is counted once")
                    titles = {b["title"]: b for b in m.boxes.values()}
                    self.assertIn("30 rows of ledger", titles)
                    self.assertEqual(titles["30 rows of ledger"]["sub"], "30 recorded")
                    self.assertIn("1 issue · 2 theories · 2 parts", titles)
                    self.assertTrue(any(b["lane"] == GR.FILES and b["sub"] == "fenced: health" for b in m.boxes.values()))
                    self.assertTrue(all(b["kind"] == "bundle" for b in m.boxes.values()))
                    self.assertTrue(m.counted)
                finally:
                    m.close()
                m = GR.fold(GR.build(ws), per_group=0)
                try:
                    self.assertFalse(any(b["kind"] == "file" for b in m.boxes.values()))
                    self.assertTrue(any(b["kind"] == "issue" for b in m.boxes.values()), "questions stay as they are")
                finally:
                    m.close()

    def test_counts_in_one_pass_are_the_folded_map(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                for keep in ((), ("ai",), ("export",)):
                    full = GR.fold(GR.build(ws, keep_out=keep), counts=True)
                    fast = GR.counts(ws, keep_out=keep)
                    try:
                        def boxes(m):
                            return sorted((b["id"], b["title"], b["sub"], b["count"], b.get("dangling_count", 0)) for b in m.boxes.values())

                        def links(m):
                            return sorted((x["from"], x["to"], x["style"], x["port"] or "", x["count"]) for x in m.links.values())

                        self.assertEqual(boxes(fast), boxes(full))
                        self.assertEqual(links(fast), links(full))
                        self.assertEqual(fast.summary(), full.summary())
                    finally:
                        full.close()
                        fast.close()

    def test_fences_for_an_assistant_and_in_a_file(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile, private="Robin")
                w = ["-w", str(ws.root)]
                code, out = run(["map", "--json", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("clinic.txt", out, "the person sees fenced files, marked")
                code, out = run(["map", "--json", *w], {"COLLATOR_ASSISTANT": "1"})
                d = json.loads(out)
                self.assertNotIn("clinic.txt", out)
                self.assertNotIn(i["clinic"], out)
                self.assertNotIn("Robin", out)
                self.assertEqual(d["summary"]["hidden"].get("Files"), 1)
                self.assertGreaterEqual(d["summary"]["hidden_links"], 1)
                page = self.base / f"map-{profile}.html"
                code, out = run(["map", "--html", str(page), *w])
                text = page.read_text(encoding="utf-8")
                self.assertNotIn("clinic.txt", text, "a saved page is an export")
                self.assertNotIn("Robin", text)
                self.assertIn("[private]", text)
                self.assertIn("counted and not shown", text)
                code, out = run(["map", i["clinic"], *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 2)
                self.assertIn("fenced here", out)
                code, out = run(["matrix", "--json", *w], {"COLLATOR_ASSISTANT": "1"})
                mx = json.loads(out)
                self.assertNotIn("clinic.txt", out)
                self.assertTrue(any(c["id"] == "fenced" for c in mx["cols"]), "a fenced file is a counted column")

    def test_export_passages_and_private_labels_are_withheld_even_when_folded(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"export-privacy-{profile}", profile)
                letter = S.add_paths(ws, [self.base / "letter.txt"]).added[0]["id"]
                clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=["health"]).added[0]["id"]
                rtype, values = record(profile, "Hours reduced")
                rec = R.create(ws, rtype, values, [("Your schedule is reduced to 24 hours a week.", letter)], why="invented")["id"]
                i = {"rec": rec, "clinic": clinic}
                run(["private", "add", "Robin", "-w", str(ws.root)])
                w = ["-w", str(ws.root)]
                run(["tag", i["rec"], "rObIn", "--why", "invented private label", *w])
                draft = self.base / f"Robin hidden memo {profile}.txt"
                draft.write_text(f"The note says “Light duty for six weeks.” [{i['clinic']}#l1].\n", encoding="utf-8")
                run(["check", str(draft), *w])

                m = GR.build(ws, keep_out=("ai",))
                try:
                    data = m.as_json()
                finally:
                    m.close()
                labels = [label for box in data["boxes"] for label in box.get("labels", [])]
                self.assertIn("[private]", labels)
                self.assertNotIn("robin", json.dumps(data).lower())

                m = GR.fold(GR.build(ws, keep_out=("ai",)), per_group=0)
                try:
                    folded = json.dumps(m.as_json())
                finally:
                    m.close()
                self.assertNotIn("robin", folded.lower())

                m = GR.build(ws, keep_out=("export",))
                try:
                    exported = m.as_json()
                finally:
                    m.close()
                self.assertEqual(exported["summary"]["hidden"].get("Files"), 1)
                self.assertNotIn("Light duty for six weeks", json.dumps(exported))
                self.assertIn("passage withheld", json.dumps(exported))

                page = self.base / f"private-map-{profile}.html"
                drawing = self.base / f"private-map-{profile}.svg"
                code, out = run(["map", "--html", str(page), "--svg", str(drawing), *w])
                self.assertEqual(code, 0, out)
                matrix_page = self.base / f"private-matrix-{profile}.html"
                matrix_csv = self.base / f"private-matrix-{profile}.csv"
                code, out = run(["matrix", "--html", str(matrix_page), "--csv", str(matrix_csv), *w])
                self.assertEqual(code, 0, out)
                for path in (page, drawing, matrix_page, matrix_csv):
                    text = path.read_text(encoding="utf-8")
                    self.assertNotIn("Light duty for six weeks", text, path.name)
                    self.assertNotIn("clinic.txt", text, path.name)
                    self.assertNotIn("robin", text.lower(), path.name)

    def test_the_same_record_draws_the_same_picture(self):
        ws, i = self.fill("court-matter")
        drawn = []
        for _ in range(2):
            m = GR.fold(GR.build(ws))
            try:
                drawn.append(MD.page(m, "Collator test"))
            finally:
                m.close()
        self.assertEqual(drawn[0], drawn[1])
        self.assertIn("data-item=", drawn[0])
        self.assertNotIn("<script", drawn[0])
        a, b = self.base / "a.svg", self.base / "b.svg"
        run(["map", i["rec"], "--svg", str(a), "-w", str(ws.root)])
        run(["map", i["rec"], "--svg", str(b), "-w", str(ws.root)])
        self.assertEqual(a.read_bytes(), b.read_bytes())
        self.assertTrue(a.read_text(encoding="utf-8").startswith("<?xml"))

    def test_a_sealed_map_verifies(self):
        ws, i = self.fill("research-archive")
        page = self.base / "issue-map.html"
        code, out = run(["map", i["issue"], "--html", str(page), "--seal", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        rct = next(line.split()[1].rstrip(":") for line in out.splitlines() if line.startswith("Receipt "))
        code, out = run(["verify", rct, "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        receipt = json.loads((ws.root / "receipts" / rct / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["kind"], "map")
        self.assertIn("never whether anything is true", receipt["statement"])

    def test_the_matrix(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                mx = GR.matrix(ws)
                kinds = [r["kind"] for r in mx["rows"]]
                self.assertEqual(kinds[:5], ["issue", "theory", "part", "theory", "part"])
                self.assertIn("passage", kinds)
                rows = {r["id"]: r for r in mx["rows"]}
                self.assertTrue(rows[i["short"]]["empty"], "nothing weighed on the rival's part: a gap")
                cols = {c["id"]: c for c in mx["cols"]}
                ledger = next(c for c in mx["cols"] if c["title"] == "ledger.csv")
                cell = next(c for c in mx["cells"] if c["row"] == i["cut"] and c["col"] == ledger["id"])
                self.assertEqual((cell["word"], cell["style"]), ("for", "recorded"))
                self.assertEqual(mx["cols"][0]["id"], i["letter"], "the strongest source first")
                self.assertIn("nowhere", cols, "the figure that rests on nothing")
                folded = GR.matrix(ws, max_columns=1)
                self.assertTrue(folded["folded_columns"])
                self.assertTrue(all(c["kind"] in ("level", "nowhere", "fenced") for c in folded["cols"]))
                code, out = run(["matrix", "--csv", str(self.base / f"m-{profile}.csv"), "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("nothing weighed", out)
                header = (self.base / f"m-{profile}.csv").read_text(encoding="utf-8").splitlines()[0]
                self.assertTrue(header.startswith("row,kind,what,"))

    def test_filters(self):
        ws, i = self.fill("court-matter")
        w = ["-w", str(ws.root)]
        run(["tag", i["rec"], "core", "--why", "t", *w])
        m = GR.build(ws, label="core")
        try:
            self.assertIn(i["rec"], m.seeds)
            self.assertIn(i["letter"], m.boxes)
        finally:
            m.close()
        m = GR.build(ws, table="ledger", since="2026-01-09", until="2026-01-09")
        try:
            self.assertEqual(m.seeds, ["ledger/L9"])
        finally:
            m.close()
        m = GR.build(ws, fence="health")
        try:
            self.assertEqual(m.seeds, [i["clinic"]])
        finally:
            m.close()
        with self.assertRaises(GR.MapError):
            GR.build(ws, label="no such label")

    def test_every_view_of_the_page_draws_its_map(self):
        from collator import page as P

        ws, i = self.fill("court-matter")
        app = P.App(ws)
        d = app.map({"item": i["rec"], "heading": "Its chain"})
        self.assertIn('class="mapfig"', d["figure"])
        self.assertIn(f'data-item="{i["letter"]}"', d["figure"], "a box goes to its item")
        self.assertRegex(d["figure"], r'class="x here[^"]*"[^>]*data-item="' + i["rec"] + '"', "the item the map is about is marked")
        self.assertIn("clinic.txt", app.map({"item": i["cut"]})["figure"], "the person at the page sees fenced files, marked")
        counts = app.map({"view": "counts"})["figure"]
        self.assertIn('data-scope="table=ledger"', counts, "a folded box opens its group")
        self.assertIn('data-scope="fence=health"', counts)
        opened = app.map({"table": "ledger"})["figure"]
        self.assertIn("ledger/L9", opened, "the group, opened")
        self.assertIn('data-scope="table=ledger"', opened, "its rows nothing rests on stay folded, and open again")
        for view in ("records", "issues", "timeline"):
            self.assertIn('class="mapfig"', app.map({"view": view})["figure"], view)
        self.assertIn("pagematrix", app.map({"view": "matrix", "item": i["issue"]})["figure"])
        self.assertIn("pagematrix", app.map({"view": "matrix", "item": i["rec"]})["figure"], "a record is passed over, not refused")
        html = P.page_html()
        self.assertNotIn('["map","Map"]', html, "the map is in every view, not a tab of its own")
        for part in ("drawMap(", "function route()", "showTrail(top)", 'go("map/"', "goItem("):
            self.assertIn(part, html)

    def test_no_map_is_taller_than_its_window(self):
        import re

        from collator import page as P

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                app = P.App(ws)
                for room in (330, 480, 800):
                    for q in ({"view": "counts"}, {"view": "records"}, {"view": "timeline"}, {"view": "issues"},
                              {"item": i["letter"]}, {"item": i["issue"]}, {"table": "ledger"}, {"view": "matrix"}):
                        f = app.map(dict(q, height=str(room)))["figure"]
                        heights = [int(h) for h in re.findall(r'<svg class="chain(?: mx)?" id="[^"]+" viewBox="0 0 \d+ (\d+)"', f)]
                        self.assertTrue(heights, (q, room))
                        self.assertLessEqual(max(heights), room, (q, room))
                self.assertIn("max-height: calc(100vh", MD.FIG_CSS, "and in any window, the drawing never runs past it")
                code, out = run(["map", "--html", str(self.base / f"tall-{profile}.html"), "--height", "330", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                h = int(re.search(r'<svg class="chain" id="map" viewBox="0 0 \d+ (\d+)"', (self.base / f"tall-{profile}.html").read_text(encoding="utf-8")).group(1))
                self.assertLessEqual(h, 330)

    def test_every_saved_view_carries_its_map(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, i = self.fill(profile)
                w = ["-w", str(ws.root)]
                trace = self.base / f"trace-{profile}.html"
                run(["trace", i["rec"], "--html", str(trace), *w])
                text = trace.read_text(encoding="utf-8")
                self.assertIn('class="mapfig"', text)
                self.assertIn("letter.txt", text)
                issue = self.base / f"issue-{profile}.html"
                run(["issue", "show", i["issue"], "--html", str(issue), *w])
                text = issue.read_text(encoding="utf-8")
                self.assertIn('id="issue-fig"', text)
                self.assertIn('id="issuematrix-fig"', text)
                drafts = sorted((ws.root / "drafts").glob("*/map-*.html"))
                self.assertTrue(drafts)
                self.assertTrue(all('id="draft-fig"' in x.read_text(encoding="utf-8") for x in drafts), "each citation map draws its draft")
                totals = self.base / f"totals-{profile}.html"
                code, out = run(["total", "ledger", "--sum", "amount", "--html", str(totals), *w])
                self.assertEqual(code, 0, out)
                self.assertIn('id="total-fig"', totals.read_text(encoding="utf-8"))
                code, out = run(["timeline", *w])
                self.assertEqual(code, 0, out)
                pages = sorted((ws.root / "outputs").glob("timeline*.html")) + sorted((ws.root / "exports").glob("timeline*.html"))
                self.assertTrue(pages, out)
                self.assertIn('id="timeline-fig"', pages[-1].read_text(encoding="utf-8"))
                self.assertNotIn("clinic.txt", pages[-1].read_text(encoding="utf-8"), "a timeline written for others counts what is fenced")

    def test_of_several_items_the_fenced_are_counted(self):
        ws, i = self.fill("court-matter")
        m = GR.build(ws, [i["letter"], i["clinic"]], keep_out=("ai",))
        try:
            self.assertIn(i["letter"], m.boxes)
            self.assertNotIn(i["clinic"], m.boxes)
            self.assertEqual(m.summary()["hidden"].get("Files"), 1)
        finally:
            m.close()
        with self.assertRaises(GR.MapError):
            GR.build(ws, [i["clinic"]], keep_out=("ai",))
        page = self.base / "trace-assistant.html"
        code, out = run(["trace", i["cut"], "--html", str(page), "-w", str(ws.root)], {"COLLATOR_ASSISTANT": "1"})
        self.assertEqual(code, 0, out)
        self.assertNotIn("clinic.txt", page.read_text(encoding="utf-8"), "an assistant's trace page never draws what is fenced from AI")


class MapSpeedTests(unittest.TestCase):
    """A map's speed targets, on a made-up workspace big enough to show a slow path: an item's chain under 0.05 s, and
    the whole workspace folded into its counts, and the matrix, under 0.3 s. The real size is measured apart."""

    def test_maps_stay_fast(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            base = Path(tmp)
            inbox = base / "inbox"
            inbox.mkdir()
            for k in range(300):
                (inbox / f"note-{k:04d}.txt").write_text(f"Note {k}: the deposit of {1000 + k} was paid on day {k % 28 + 1}.\n",
                                                         encoding="utf-8")
            rows = ["id,date,title,path"] + [f"D{k},2026-02-{k % 28 + 1:02d},Note {k},inbox/note-{k:04d}.txt" for k in range(300)]
            rows += [f"X{k},2026-03-{k % 28 + 1:02d},Extra {k}," for k in range(1500)]
            (base / "documents.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
            ws = W.init(base / "ws", "court-matter")
            S.add_paths(ws, [inbox])
            TB.add_table(ws, base / "documents.csv", base=base, why="t")
            ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
            recs = []
            for k in range(150):
                sid = ids[f"note-{k:04d}.txt"]
                recs.append(R.create(ws, "event", {"date": "2026-03-01", "what": f"Deposit {k}"},
                                     [(f"the deposit of {1000 + k} was paid", sid)], why="t")["id"])
            issue = IS.add_issue(ws, "Were the deposits paid?", why="t")["id"]
            theory = IS.add_theory(ws, issue, "Yes", why="t")["id"]
            part = IS.add_part(ws, theory, "Each was paid", why="t")["id"]
            for rid in recs[:40]:
                IS.weigh(ws, rid, part, "for", why="t")
            GR.matrix(ws)  # the store is current
            t = time.perf_counter()
            for rid in recs[:10]:
                GR.build(ws, [rid]).close()
            per_chain = (time.perf_counter() - t) / 10
            t = time.perf_counter()
            m = GR.fold(GR.build(ws), counts=True)
            MD.svg(m)
            m.close()
            counts = time.perf_counter() - t
            t = time.perf_counter()
            GR.matrix(ws)
            matrix = time.perf_counter() - t
            self.assertLess(per_chain, 0.05, f"an item's chain took {per_chain:.3f} s")
            self.assertLess(counts, 0.3, f"the counts took {counts:.3f} s")
            self.assertLess(matrix, 0.3, f"the matrix took {matrix:.3f} s")


if __name__ == "__main__":
    unittest.main()
