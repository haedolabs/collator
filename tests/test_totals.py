"""Slice 3: totals with receipts, and weighings a local model suggests, kept as leads, on made-up records
under both profiles."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import issues as IS
from collator import relations as RL
from collator import sources as S
from collator import suggest as SG
from collator import tables as TB
from collator import totals as T
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache
from test_assistants import FakeModel

LEDGER = ('id,date,description,category,amount\n'
          'L1,2025-01-05,Groceries,food,"$120.50"\n'
          'L2,2025-01-20,Rent,housing,"1,850.00"\n'
          'L3,2025-02-03,Groceries returned,food,(20.00)\n'
          'L4,02/14/2025,Flowers,gifts,45\n'
          'L5,2025-02-20,Refund,food,n/a\n')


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


class TotalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "ledger.csv").write_text(LEDGER, encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_amounts_and_months(self):
        self.assertEqual(str(T.amount("(1,234.56)")), "-1234.56")
        self.assertEqual(str(T.amount("$ 12.50-")), "-12.50")
        self.assertIsNone(T.amount("n/a"))
        self.assertEqual(T.month_of("02/14/2025"), "2025-02")
        self.assertEqual(T.month_of("2025-1-5"), "2025-01")
        self.assertIsNone(T.month_of("someday"))

    def test_generated_csv_neutralizes_formula_cells_and_control_prefixes(self):
        import csv

        dangerous = ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1+1", "\r=1+1", "  =1+1", "\n+cmd")
        for payload in dangerous:
            self.assertEqual(T._csv_cell(payload), "'" + payload)
        for safe in ("", None, "Open text", "2026-03-03", "rec-0001"):
            self.assertEqual(T._csv_cell(safe), "" if safe is None else safe)

        ws = W.init(self.base / "formula-totals", "research-archive")
        path = self.base / "formula-totals.csv"
        with path.open("w", encoding="utf-8", newline="") as f:
            out = csv.writer(f)
            out.writerow(["id", "category", "amount"])
            for n, payload in enumerate(dangerous, 1):
                out.writerow([f"F{n}", payload, "1"])
            out.writerow(["SAFE", "ordinary", "2"])
        TB.add_table(ws, path, name="formula_totals", why="invented formula labels")
        report = T.total(ws, "formula_totals", "amount", ["category"])
        rows = list(csv.reader(io.StringIO(T.as_csv(report))))
        by_key = {row[0]: row for row in rows[1:]}
        self.assertEqual(by_key["'=1+1"][1], "4", "the existing grouping folds control-prefixed variants together")
        for payload in ("+1", "-1", "@SUM(A1)", "\n+cmd"):
            normalized = " ".join(payload.split())
            self.assertEqual(by_key["'" + normalized][1], "1")
        self.assertEqual(by_key["ordinary"][1], "1")

    def test_negative_totals_stay_numeric_while_formula_labels_stay_neutralized(self):
        import csv
        from decimal import Decimal

        ws = W.init(self.base / "negative-formula-totals", "research-archive")
        path = self.base / "negative-formula-totals.csv"
        path.write_text("id,category,amount\nN1,-1,-2.50\nN2,ordinary,(20.00)\n", encoding="utf-8")
        TB.add_table(ws, path, name="negative_formula_totals", why="invented negative totals")
        report = T.total(ws, "negative_formula_totals", "amount", ["category"])
        rows = {row["category"]: row for row in csv.DictReader(io.StringIO(T.as_csv(report)))}
        self.assertEqual(Decimal(rows["'-1"]["sum"]), Decimal("-2.50"))
        self.assertEqual(Decimal(rows["ordinary"]["sum"]), Decimal("-20.00"))
        self.assertEqual(rows["ordinary"]["rows"], "1")
        self.assertEqual(rows["ordinary"]["not numbers"], "0")
        self.assertEqual(rows["'-1"]["category"], "'-1")

    def test_totals_choose_group_and_seal(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                w = ["-w", str(ws.root)]
                TB.add_table(ws, self.base / "ledger.csv", why="the ledger")
                t = T.total(ws, "ledger", "amount", ["category"], "date")
                got = {tuple(g["key"]): (g["count"], g["sum"], g["not_numbers"]) for g in t["groups"]}
                self.assertEqual(got[("food", "2025-02")], (2, "-20.00", ["ledger/L5"]), "a value that is not a number is listed")
                self.assertEqual(got[("gifts", "2025-02")], (1, "45", []))
                self.assertEqual((t["all"]["count"], t["all"]["sum"]), (5, "1995.50"))
                t = T.total(ws, "ledger", "amount", where=["category=FOOD"], between=("2025-01", "2025-01"), date="date")
                self.assertEqual((t["all"]["count"], t["all"]["sum"]), (1, "120.50"))
                RL.relate(ws, "labeled", "ledger/L2", "household", why="t")
                t = T.total(ws, "ledger", "amount", labels=["household"])
                self.assertEqual(t["groups"][0]["rows"], ["ledger/L2"])
                with self.assertRaises(T.TotalError):
                    T.total(ws, "ledger", "amount", between=("2025-01", "2025-02"))

                page, sheet = self.base / f"t-{profile}.html", self.base / f"t-{profile}.csv"
                code, out = run(["total", "ledger", "--sum", "amount", "--group", "category", "--month", "date",
                                 "--html", str(page), "--csv", str(sheet), "--seal", *w])
                self.assertEqual(code, 0, out)
                self.assertNotIn("<script", page.read_text())
                self.assertIn("<details>", page.read_text(), "each total opens to its rows")
                self.assertIn("ledger/L3 ledger/L5", sheet.read_text())
                rid = next(line.split()[1].rstrip(":") for line in out.splitlines() if line.startswith("Receipt"))
                page.unlink()  # the receipt keeps its own copies, in the workspace
                code, out = run(["verify", rid, *w])
                self.assertEqual(code, 0, out)
                self.assertIn("Files: 3 unchanged.", out)

    def test_fences_hold_in_totals(self):
        ws = W.init(self.base / "fenced", "court-matter")
        TB.add_table(ws, self.base / "ledger.csv", fences=["health"], why="a health ledger")
        from collator import records as R

        open_csv = self.base / "open_bank.csv"
        open_csv.write_text("id,date,memo,category,amount\nO1,2025-01-05,Apples,food,100.00\n"
                            "O2,2025-01-10,Clinic_Secret,medical,800.00\n", encoding="utf-8")
        TB.add_table(ws, open_csv, name="open_bank", why="invented mixed bank")
        R.set_fences(ws, "open_bank/O2", ["health"], why="invented medical row fence")
        t = T.total(ws, "ledger", "amount", ["category"])
        self.assertEqual(t["all"]["count"], 5, "the person counts every row")
        self.assertIn("ledger/L1", t["groups"][0]["export_fenced"] + t["groups"][1]["export_fenced"] + t["groups"][2]["export_fenced"])
        # export-fenced groups redact both --by keys and sums in CSV and HTML
        csv_out = T.as_csv(t)
        html_out = T.as_html(t, "test")
        for secret in ("ledger/L1", "food", "housing", "gifts", "1995.50"):
            self.assertNotIn(secret, csv_out, "a CSV written out leaks no export-fenced group keys, ids, or sums")
            self.assertNotIn(secret, html_out, "an HTML page leaks no export-fenced group keys, ids, or sums")
        self.assertIn("(fenced)", csv_out)
        self.assertIn("(fenced)", html_out)
        # whole-table fenced tables are refused and omitted from unknown-table lists
        with self.assertRaisesRegex(T.TotalError, "fenced from AI"):
            T.total(ws, "ledger", "amount", exclude_ai=True)
        with self.assertRaises(T.TotalError) as ctx:
            T.total(ws, "no_such_table", "amount", exclude_ai=True)
        self.assertNotIn("ledger", str(ctx.exception))
        self.assertIn("open_bank", str(ctx.exception))
        # filter-invariant left_out_for_ai and rows_by_id excluding AI-fenced rows
        probe_hit = T.total(ws, "open_bank", "amount", where=["amount=800.00"], exclude_ai=True)
        probe_miss = T.total(ws, "open_bank", "amount", where=["amount=999.00"], exclude_ai=True)
        self.assertEqual(probe_hit["left_out_for_ai"], 1)
        self.assertEqual(probe_miss["left_out_for_ai"], 1)
        self.assertEqual(probe_hit["all"]["count"], 0)
        self.assertNotIn("open_bank/O2", probe_hit["rows_by_id"])
        mixed_open = T.total(ws, "open_bank", "amount", exclude_ai=True)
        self.assertEqual(sorted(mixed_open["rows_by_id"]), ["open_bank/O1"])
        # mixed table hides export-fenced group key/sum while keeping open group
        mixed_person = T.total(ws, "open_bank", "amount", ["category"])
        self.assertIn("food", T.as_csv(mixed_person))
        self.assertNotIn("medical", T.as_csv(mixed_person))
        self.assertNotIn("800.00", T.as_csv(mixed_person))
        self.assertNotIn("medical", T.as_html(mixed_person, "test"))
        self.assertNotIn("800.00", T.as_html(mixed_person, "test"))

        # Partially export-fenced group (open + fenced rows in the same group) must never leak secret amount by subtraction.
        part_csv = self.base / "partial_mix.csv"
        part_csv.write_text(
            "id,date,memo,category,amount\n"
            "M1,2025-01-05,Train ticket,travel,100.00\n"
            "M2,2025-01-06,Clinic flight,travel,9500.00\n"
            "M3,2025-01-07,Lunch,food,50.00\n",
            encoding="utf-8",
        )
        TB.add_table(ws, part_csv, name="partial_mix", why="invented partial fence")
        R.set_fences(ws, "partial_mix/M2", ["health"], why="fenced travel row")
        for by_cols in (["category"], []):
            with self.subTest(by=by_cols):
                pt = T.total(ws, "partial_mix", "amount", by_cols)
                self.assertEqual(pt["all"]["sum"], "9650.00", "person total still sums all rows")
                p_csv = T.as_csv(pt)
                p_html = T.as_html(pt, "test")
                for leaked in ("9500.00", "9600.00", "9650.00", "partial_mix/M2", "Clinic flight"):
                    self.assertNotIn(leaked, p_csv)
                    self.assertNotIn(leaked, p_html)
                expected_open = "100.00" if by_cols else "150.00"
                self.assertIn(expected_open, p_csv)
                self.assertIn(expected_open, p_html)
                self.assertIn("1 row(s) fenced from exports", p_csv)
                self.assertIn("1 fenced from exports counted and not summed", p_html)

    def test_seal_unique_archive_and_column_validation_and_label_and(self):
        from collator import derived as D
        from collator import receipts as RC

        ws = W.init(self.base / "chk37_45", "research-archive")
        TB.add_table(ws, self.base / "ledger.csv", why="the ledger")
        # unknown columns fail fast instead of returning 0
        for kw in ({"sum_of": "amout"}, {"by": ["catgory"]}, {"month": "dte"}, {"date": "dte"}, {"where": ["catgory=food"]}):
            with self.subTest(kw=kw), self.assertRaisesRegex(T.TotalError, "has no column"):
                T.total(ws, "ledger", **kw)
        # multi-label filters use AND semantics matching derived._choose
        RL.relate(ws, "labeled", "ledger/L1", "tagA", why="t")
        RL.relate(ws, "labeled", "ledger/L2", "tagB", why="t")
        RL.relate(ws, "labeled", "ledger/L4", "tagA", why="t")
        RL.relate(ws, "labeled", "ledger/L4", "tagB", why="t")
        t_both = T.total(ws, "ledger", "amount", labels=["tagA", "tagB"])
        d_both = D.add(ws, "both_tags", "sum(ledger.amount, label:tagA, label:tagB)", "Both tags", why="t")
        self.assertEqual(t_both["all"]["sum"], "45")
        self.assertEqual(d_both.value, T.amount("45"))
        # rapid same-second seals and duplicate output basenames never overwrite earlier archived copies
        d1, d2 = self.base / "d1", self.base / "d2"
        d1.mkdir()
        d2.mkdir()
        p1, p2 = d1 / "report.csv", d2 / "report.csv"
        t_food = T.total(ws, "ledger", "amount", where=["category=food"])
        t_rent = T.total(ws, "ledger", "amount", where=["category=housing"])
        p1.write_text(T.as_csv(t_food), encoding="utf-8")
        p2.write_text(T.as_csv(t_rent), encoding="utf-8")
        rec_a, rct_a = T.seal(ws, t_food, [str(p1), str(p2)])
        p1.write_text(T.as_csv(t_rent), encoding="utf-8")
        rec_b, rct_b = T.seal(ws, t_rent, [str(p1)])
        va = RC.verify(rec_a, rct_a, ws=ws)
        vb = RC.verify(rec_b, rct_b, ws=ws)
        self.assertTrue(va["intact"])
        self.assertTrue(vb["intact"])
        self.assertEqual({status for _, status, _ in va["files"]}, {"unchanged"})
        self.assertEqual({status for _, status, _ in vb["files"]}, {"unchanged"})


class LeadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "memo.txt").write_text("The withdrawal paid the mortgage.\n", encoding="utf-8")
        (self.base / "other.txt").write_text("The weather was fine that week.\n", encoding="utf-8")
        (self.base / "clinic.txt").write_text("The withdrawal paid the mortgage, the clinic noted.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_suggested_weighings_are_leads(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"leads-{profile}", profile)
                S.add_paths(ws, [self.base / "memo.txt", self.base / "other.txt"])
                S.add_paths(ws, [self.base / "clinic.txt"], fences=["health"])
                ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
                for name in ids:
                    RL.relate(ws, "labeled", ids[name], "march", why="t")
                issue = IS.add_issue(ws, "What paid the mortgage?", why="t")
                theory = IS.add_theory(ws, issue["id"], "The March withdrawal paid it", why="t")
                part = IS.add_part(ws, theory["id"], "The withdrawal went to the mortgage", why="t")
                reply = {"weighs": "for", "quote": "The withdrawal paid the mortgage.", "why": "the memo says so"}
                model = FakeModel("```json\n" + json.dumps(reply) + "\n```")
                try:
                    items = SG.candidates(ws, ["label:march"], 10)
                    c = SG.suggest_weighing(ws, part["id"], items, url=model.url)
                finally:
                    model.close()
                self.assertEqual((len(c["leads"]), c["not held"], c["fenced"]), (1, 1, 1), c)
                sent = json.dumps(model.state["asked"])
                self.assertNotIn("clinic noted", sent, "nothing fenced from AI is sent to a model")
                rel = RL.get(ws, c["leads"][0])
                self.assertEqual((rel["from"], rel["value"], rel["made"], rel["lead"]), (ids["memo.txt"], "for", "model", True))
                v = IS.view(ws, issue["id"])
                self.assertIn("weak part", {g["kind"] for g in v["gaps"]}, "a part resting only on leads is weak")
                RL.confirm(ws, rel["id"], why="I read the memo")
                self.assertNotIn("weak part", {g["kind"] for g in IS.view(ws, issue["id"])["gaps"]})


if __name__ == "__main__":
    unittest.main()
