"""The trace: where an item came from, what happened to it, what it was made from, and what rests on it,
as of now or a date, for the person and for an assistant. Under both profiles, on made-up files."""
import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import trace as TR
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, make_eml

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}


def make(profile, what, when="2026-03-03"):
    if profile == "court-matter":
        return "event", {"date": when, "what": what}
    return "statement", {"said": what, "recorded_on": when}


def quiet(argv, env=None):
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


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "docs.csv").write_text("id,title,path\nD1,The order,order.txt\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_record_traced_four_ways(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"rec-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype, values = make(profile, "Hearing moved")
                rec = R.create(ws, rtype, values, [("The hearing was moved", order)], why="from the order")
                RL.relate(ws, "labeled", rec["id"], "schedule", why="t")
                code, out = quiet(["seal", order, "--title", "the order", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                t = TR.trace(ws, rec["id"])
                self.assertTrue(any("Rests on “The hearing was moved”" in c and "found word for word" in c for c in t["came_from"]))
                self.assertEqual([h["op"] for h in t["history"]], ["create"])
                self.assertEqual({(n["name"], n["other"]) for n in t["related"]}, {("labeled", "label:schedule"), ("rests_on", order)})
                source_trace = TR.trace(ws, order)
                self.assertIn(("proves", rec["id"]), {(n["name"], n["other"]) for n in source_trace["rests_on_it"]})
                self.assertEqual(len(source_trace["receipts"]), 1, "the receipt that sealed the file")
                self.assertTrue(any(order in c or "Fingerprint" in c for c in source_trace["came_from"]))

    def test_as_of_a_date(self):
        ws = W.init(self.base / "asof", "court-matter")
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, recalled=True, why="first")
        before = R.history(ws, rec["id"])[0]["at"]
        time.sleep(1.1)
        R.update(ws, rec["id"], {"what": "Hearing cancelled"}, why="the court cancelled it")
        then = TR.trace(ws, rec["id"], as_of=before)
        now = TR.trace(ws, rec["id"])
        self.assertEqual(then["state"]["fields"]["what"], "Hearing moved")
        self.assertEqual(now["state"]["fields"]["what"], "Hearing cancelled")
        self.assertEqual(len(then["history"]), 1)
        self.assertEqual(TR.trace(ws, rec["id"], as_of="2020-01-01")["state"], None)

    def test_as_of_replays_file_backed_reimports_and_removed_rows(self):
        ws = W.init(self.base / "asof-reimports", "research-archive")
        first = self.base / "asof-first.csv"
        first.write_text("id,title\nA,First title\nGONE,Removed title\n", encoding="utf-8")
        TB.add_table(ws, first, name="asof_rows", why="first import")
        first_at = R.read_log(ws)[-1]["at"]
        time.sleep(1.05)
        second = self.base / "asof-second.csv"
        second.write_text("id,title\nA,Second title\n", encoding="utf-8")
        TB.add_table(ws, second, name="asof_rows", why="second import")
        second_at = R.read_log(ws)[-1]["at"]
        time.sleep(1.05)
        third = self.base / "asof-third.csv"
        third.write_text("id,title\nA,Third title\n", encoding="utf-8")
        TB.add_table(ws, third, name="asof_rows", why="third import")
        third_at = R.read_log(ws)[-1]["at"]

        self.assertIsNone(TR.trace(ws, "asof_rows/A", as_of="2020-01-01")["state"])
        for stamp, expected in ((first_at, "First title"), (second_at, "Second title"), (third_at, "Third title")):
            with self.subTest(stamp=stamp):
                self.assertEqual(TR.trace(ws, "asof_rows/A", as_of=stamp)["state"]["fields"]["title"], expected)
        self.assertEqual(TR.trace(ws, "asof_rows/GONE", as_of=first_at)["state"]["fields"]["title"], "Removed title")
        self.assertIsNone(TR.trace(ws, "asof_rows/GONE", as_of=second_at)["state"])

    def test_as_of_replays_owned_row_edits(self):
        from collator import owned as O

        ws = W.init(self.base / "asof-owned", "research-archive")
        table = self.base / "asof-owned.csv"
        table.write_text("id,title\nA,First title\n", encoding="utf-8")
        TB.add_table(ws, table, name="owned_asof", why="initial row")
        first_at = R.read_log(ws)[-1]["at"]
        O.own(ws, "owned_asof", why="own historical rows")
        time.sleep(1.05)
        O.write(ws, "owned_asof", "set", "A", {"title": "Second title"}, why="first edit")
        second_at = R.read_log(ws)[-1]["at"]
        time.sleep(1.05)
        O.write(ws, "owned_asof", "set", "A", {"title": "Third title"}, why="second edit")
        third_at = R.read_log(ws)[-1]["at"]

        self.assertIsNone(TR.trace(ws, "owned_asof/A", as_of="2020-01-01")["state"])
        for stamp, expected in ((first_at, "First title"), (second_at, "Second title"), (third_at, "Third title")):
            with self.subTest(stamp=stamp):
                self.assertEqual(TR.trace(ws, "owned_asof/A", as_of=stamp)["state"]["fields"]["title"], expected)

    def test_rows_and_attachments_trace_to_their_files(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"made-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                TB.add_table(ws, self.base / "docs.csv", base=self.base, why="the registry")
                row = TR.trace(ws, "docs/D1")
                self.assertTrue(any("Row 1 of the table docs" in c for c in row["came_from"]))
                self.assertTrue(row["made_from"] and row["made_from"][0].endswith("#row:1"))
                self.assertIn(("describes", order), {(n["name"], n["other"]) for n in row["related"]})
                mail = make_eml(self.base / f"m-{profile}.eml", attachment=("plan.txt", b"The parenting plan."))
                res = S.add_paths(ws, [mail])
                plan = next(m for m in res.added if m["original_name"] == "plan.txt")
                parent = next(m for m in res.added if m["original_name"].endswith(".eml"))
                self.assertEqual(TR.trace(ws, plan["id"])["made_from"], [parent["id"] + "#m1"])

    def test_for_an_assistant(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ai-{profile}", profile)
                kid = S.add_paths(ws, [self.base / "order.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                rtype, values = make(profile, "School pickup")
                rec = R.create(ws, rtype, values, recalled=True, why="t")
                RL.relate(ws, "about", kid, rec["id"], why="t")
                with self.assertRaises(RL.RelationError):
                    TR.trace(ws, kid, for_assistant=True)
                self.assertEqual(TR.trace(ws, rec["id"], for_assistant=True)["rests_on_it"], [])
                self.assertEqual(len(TR.trace(ws, rec["id"])["rests_on_it"]), 1, "the person sees it")
                code, out = quiet(["trace", kid, "-w", str(ws.root)], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotEqual(code, 0)

    def test_the_page_holds_no_scripts(self):
        ws = W.init(self.base / "page", "court-matter")
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "<b>Hearing</b> moved"}, recalled=True, why="t")
        page = self.base / "trace.html"
        code, out = quiet(["trace", rec["id"], "--html", str(page), "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        text = page.read_text(encoding="utf-8")
        self.assertNotIn("<script", text.lower())
        self.assertIn("&lt;b&gt;Hearing&lt;/b&gt;", text, "values are escaped")

    def test_trace_filters_withheld_history_and_applies_local_boundary_uniformly(self):
        ws = W.init(self.base / "hist-local", "court-matter")
        open_src = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
        (self.base / "clinic.txt").write_text("Clinic note: appointment confirmed.\n", encoding="utf-8")
        clinic_src = S.add_paths(ws, [self.base / "clinic.txt"], fences=["health"]).added[0]["id"]
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"},
                       [("The hearing was moved", f"{open_src}#l1")], why="open create")
        R.add_evidence(ws, rec["id"], "Clinic note: appointment confirmed.", f"{clinic_src}#l1",
                       why="SECRET-HEALTH-HISTORY-REASON")
        R.remove_evidence(ws, rec["id"], 2, why="removed clinic quote")
        # For AI and local boundaries (while health blocks both), withheld history is hidden and counted.
        for kw in ({"for_assistant": True}, {"boundary": "local"}):
            tr = TR.trace(ws, rec["id"], **kw)
            self.assertNotIn("SECRET-HEALTH-HISTORY-REASON", TR.as_text(ws, tr))
            self.assertTrue(all("SECRET-HEALTH-HISTORY-REASON" not in h["why"] for h in tr["history"]))
            self.assertGreaterEqual(tr.get("history_withheld", 0), 1)
        # Person still sees full history.
        person = TR.trace(ws, rec["id"])
        self.assertIn("SECRET-HEALTH-HISTORY-REASON", TR.as_text(ws, person))
        # When health allows local (blocks AI), local trace succeeds while AI trace refuses.
        W.set_fence_policy(ws.root, "health", ["ai", "export"])
        ws = W.open_workspace(ws.root)
        local_src = TR.trace(ws, clinic_src, for_assistant=False, boundary="local")
        self.assertEqual(local_src["item"], clinic_src)
        with self.assertRaises(RL.RelationError):
            TR.trace(ws, clinic_src, for_assistant=True, boundary="ai")

    def test_trace_refuses_retroactively_fenced_derived_item_uniformly(self):
        from unittest.mock import patch
        from collator import derived as D

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"derived-trace-{profile}", profile)
                fence = AI_FENCE[profile]
                rec = R.create(ws, "figure", {"label": "Base figure", "value": "50000", "unit": "USD"}, why="invented base")
                D.add(ws, "double_income", f"[{rec['id']}] * 2", "Double income", unit="USD", why="invented derived")
                R.set_fences(ws, rec["id"], [fence], why="retroactively fence base")

                # Person can still trace it.
                person_t = TR.trace(ws, "derived/double_income")
                self.assertEqual(person_t["state"]["fields"]["value"], "100000")

                # Assistant and local boundaries must refuse uniformly (never returning state["fields"]).
                for kw in ({"for_assistant": True}, {"boundary": "local"}, {"for_assistant": True, "boundary": ("ai", "local")}):
                    with self.assertRaises(RL.RelationError):
                        TR.trace(ws, "derived/double_income", **kw)

                # Defense-in-depth: even if direct fences_of on derived/* returned [], _derived_hidden() still refuses trace.
                real_r_fences = R.fences_of
                real_rl_fences = RL.fences_of

                def bypass_derived_r(ws_, rec_, metas=None):
                    return [] if rec_.get("id") == "derived/double_income" else real_r_fences(ws_, rec_, metas)

                def bypass_derived_rl(ws_, item_, metas=None):
                    return [] if item_ == "derived/double_income" else real_rl_fences(ws_, item_, metas)

                with patch.object(RL, "fences_of", side_effect=bypass_derived_rl), patch.object(R, "fences_of", side_effect=bypass_derived_r):
                    for kw in ({"for_assistant": True}, {"boundary": "local"}):
                        with self.assertRaises(RL.RelationError):
                            TR.trace(ws, "derived/double_income", **kw)


if __name__ == "__main__":
    unittest.main()
