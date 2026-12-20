"""Derived figures: values that know how they were computed, the figure check, and staleness, on made-up budgets
and statistics under both profiles. Every name, amount, and case here is invented."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from collator import checkrun
from collator import derived as D
from collator import owned as O
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import totals as T
from collator import trace as TR
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index

INCOME = "id,year,gross,tax\n2025,2025,52000,7800\n2024,2024,50000,7500\n"
BANK = ('id,date,category,amount\n'
        'L1,2025-01-05,food,"$120.50"\n'
        'L2,2025-01-20,rent,"1,850.00"\n'
        'L3,2025-02-03,food,(20.00)\n'
        'L4,02/14/2025,food,45\n'
        'L5,2025-03-20,food,30\n')
STUB = "Pay stub (made up)\nSocial Security and Medicare: 7.65% of gross\n"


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


def by(report, level):
    return {f["text"]: f for f in report["findings"] if f["check"] == "figure" and f["level"] == level}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "income.csv").write_text(INCOME, encoding="utf-8")
        (self.base / "bank.csv").write_text(BANK, encoding="utf-8")
        (self.base / "stub.txt").write_text(STUB, encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def budget(self, profile, fences=()):
        """A made-up household's budget: income by year, a bank ledger, and a pay stub, with five derived figures."""
        ws = W.init(self.base / f"ws-{profile}-{len(fences)}", profile)
        TB.add_table(ws, self.base / "income.csv", why="income by year")
        TB.add_table(ws, self.base / "bank.csv", why="the bank ledger", fences=fences)
        S.add_paths(ws, [self.base / "stub.txt"])
        stub = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "stub.txt")
        D.add(ws, "monthly_gross", "[income/2025].gross / 12", "Monthly gross income", unit="USD", round_rule="2", why="line 1")
        D.add(ws, "fica", f"monthly_gross * 0.0765 [{stub}#l2]", "Monthly FICA", unit="USD", round_rule="2", why="line 2")
        D.add(ws, "net_monthly", "monthly_gross - fica", "Monthly net income", unit="USD", round_rule="2", why="line 3")
        D.add(ws, "food_monthly", "sum(bank.amount, category=food, date=2025-01..2025-03) / 3", "Food in a month",
              unit="USD", round_rule="2", why="the budget")
        D.add(ws, "rent_share", "round([bank/L2].amount / net_monthly * 100, 1)", "Rent as a share of net income",
              unit="%", why="the budget")
        return ws, stub

    def draft(self, name, text):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return path


class ExpressionTests(Base):
    """The language: arithmetic and five functions, read by Collator itself and never run as code."""

    def value(self, ws, expression, rule=None):
        with D.Evaluator(ws) as ev:
            r = ev.derived("derived/x", rec={"id": "derived/x", "type": "derived", "retired": False, "fences": [],
                                             "fields": {"expression": expression, **({"round": rule} if rule else {})}})
        if r.error:
            raise D.DerivedError(r.error)
        return r.stated

    def test_arithmetic_and_functions(self):
        ws = W.init(self.base / "ws", "basic")
        cases = {"1 + 2 * 3": "7", "-(2 - 5) / 4": "0.75", "max(1, 2, -3) + min(4, 5)": "6", "round(2.345, 2)": "2.35",
                 "round(2.345, 2, half-even)": "2.34", "round(2.349, 2, down)": "2.34", "round(1250, -2)": "1300",
                 "round(2.5)": "3", "10 / 4": "2.5", "6 × 2 − 1": "11", ".5 + 1": "1.5",
                 "1 / 3 * 3": "0.9999999999999999999999999999", "round(1 / 3 * 3, 6)": "1.000000"}
        for expression, want in cases.items():
            with self.subTest(expression=expression):
                self.assertEqual(Decimal(want), self.value(ws, expression))
        self.assertEqual(Decimal("0.33"), self.value(ws, "1 / 3", "2"))
        self.assertEqual(Decimal("0.334"), self.value(ws, "1 / 3", "3 up"))
        with self.assertRaises(D.DerivedError) as e:
            self.value(ws, "1 / (2 - 2)")
        self.assertIn("nothing divides by 0", str(e.exception))

    def test_nothing_but_arithmetic_is_read(self):
        for bad, said in (("foo(2)", "no function 'foo'"), ("__import__('os')", "no function '__import__'"),
                          ("os.system('ls')", "unexpected '.'"), ("2 ** 3", "expected a number"), ("2 +", "ends too soon"),
                          ("[x", "never closed"), ("1,850", "without commas"), ("lambda: 1", "unexpected ':'"),
                          ("sum(bank)", "the column to add up"), ("count(bank.amount)", "count takes a table"),
                          ("Gross", "not a derived item's name"), ("round(1, 2, sideways)", "round rounds"),
                          ("(" * 50 + "1" + ")" * 50, "nested more than"), ("1+" * 1200 + "1", "at most 2000")):
            with self.subTest(expression=bad):
                with self.assertRaises(D.DerivedError) as e:
                    D.parse(bad)
                self.assertIn(said, str(e.exception))
        tree = D.parse('sum(bank."amount (USD)", category="dining, out", date=2025, label:household)')
        (kind, table, column, choices), = D.references(tree)
        self.assertEqual((kind, table, column), ("table", "bank", "amount (USD)"))
        self.assertEqual([c[0] for c in choices], ["is", "months", "label"])
        self.assertEqual(choices[1][2][:2], ("2025-01", "2025-12"), "a year is its twelve months")
        self.assertEqual(D.canonical(tree), 'sum(bank."amount (USD)", category="dining, out", date=2025, label:household)')

    def test_names_cycles_and_definitions(self):
        ws = W.init(self.base / "ws", "court-matter")
        D.add(ws, "a", "1", "A", why="t")
        D.add(ws, "b", "a + 1", "B", why="t")
        with self.assertRaises(D.DerivedError) as e:
            D.change(ws, "a", expression="b + 1", why="t")
        self.assertIn("rests on itself", str(e.exception))
        for name in ("Bad", "sum", "has-hyphen", "9x"):
            with self.assertRaises(D.DerivedError):
                D.add(ws, name, "1", "X", why="t")
        with self.assertRaises(D.DerivedError):
            D.add(ws, "a", "2", "Again", why="t")
        with self.assertRaises(D.DerivedError):
            D.add(ws, "c", "1", "C", round_rule="two", why="t")
        with self.assertRaises(R.RecordError) as e:
            R.create(ws, "derived", {"label": "X", "expression": "1"}, why="t")
        self.assertIn("collator derive", str(e.exception))
        with self.assertRaises(R.RecordError):
            R.update(ws, "derived/a", {"value": "5"}, why="by hand")


class BudgetTests(Base):
    def test_values_units_rounding_and_inputs(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, stub = self.budget(profile)
                got = {r.item: (r.stated, r.shown()) for r in D.everything(ws)}
                self.assertEqual(got["derived/monthly_gross"], (Decimal("4333.33"), "4,333.33 USD"))
                self.assertEqual(got["derived/fica"][0], Decimal("331.50"), "it rests on monthly_gross as it rounds")
                self.assertEqual(got["derived/net_monthly"][0], Decimal("4001.83"))
                self.assertEqual(got["derived/food_monthly"][0], Decimal("58.50"), "$120.50, (20.00), 45, 30: read as ledgers write them")
                self.assertEqual(got["derived/rent_share"], (Decimal("46.2"), "46.2%"))
                rec = store.get_record(ws, "derived/fica")
                self.assertEqual(rec["fields"]["value"], "331.499745", "the log keeps the value exactly")
                self.assertEqual(dict(json.loads(rec["fields"]["inputs"])),
                                 {"monthly_gross": "4333.33", f"0.0765 [{stub}#l2]": "0.0765"})
                self.assertEqual(rec["status"], "recorded")
                info = D.describe(D.result(ws, "food_monthly"))
                self.assertEqual(info["constants_without_place"], ["3"])
                self.assertEqual(info["problems"], [])
                self.assertEqual(D.add(ws, "first_food", "[bank/L1]", "The first food row", why="t").stated, Decimal("120.50"),
                                 "a row's amount column is its number")
                # a constant must be at its place, and a value that is not a number is listed, never guessed
                D.add(ws, "wrong_rate", f"0.0999 [{stub}#l2]", "A rate the stub does not show", why="t")
                self.assertIn("is not at", D.result(ws, "wrong_rate").problems[0])
                (self.base / "odd.csv").write_text("id,amount\nA,5\nB,n/a\n", encoding="utf-8")
                TB.add_table(ws, self.base / "odd.csv", why="t")
                odd = D.add(ws, "odd_total", "sum(odd.amount)", "Odd total", why="t")
                self.assertEqual(odd.stated, Decimal("5"))
                self.assertIn("odd/B", odd.problems[0])
                for bad, said in (("sum(nope.amount)", "no table nope"), ("sum(bank.amout)", "no column amout"),
                                  ("[bank/L9].amount", "no record or row bank/L9"), ("[bank/L1].memo", "has no memo"),
                                  ("[income/2025]", "name the field"), ("missing + 1", "no derived item missing")):
                    with self.assertRaises(D.DerivedError, msg=bad) as e:
                        D.add(ws, "bad", bad, "Bad", why="t")
                    self.assertIn(said, str(e.exception))
                rels = {n["other"]: n["name"] for n in RL.neighbors(ws, "derived/fica") if n["direction"] == "out"}
                self.assertEqual(rels, {"derived/monthly_gross": "derived_from", f"{stub}#l2": "derived_from"})
                self.assertIn("derived/net_monthly", {n["other"] for n in RL.neighbors(ws, "derived/fica") if n["name"] == "made into"})
                self.assertIn("made into", {n["name"] for n in RL.neighbors(ws, "income/2025")})
                store.rebuild(ws)
                self.assertEqual({n["other"] for n in RL.neighbors(ws, "derived/fica") if n["direction"] == "out"}, set(rels),
                                 "made again the same way")

    def test_the_figure_check_knows_computed_figures(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.budget(profile)
                d = self.draft(f"budget-{profile}.txt",
                               "A made-up budget.\n"
                               "We spend $58.50 a month on food.\n"
                               "My monthly net income is $4,100.00.\n"
                               "Rent takes 46.2% of what is left.\n"
                               "Each month I earn $4,333.33 [income/2025].\n"
                               "Something else costs $777.77.\n")
                report, _ = checkrun.run(ws, d, ["figure"])
                ok, check = by(report, "ok"), by(report, "check")
                self.assertEqual(ok["$58.50"]["evidence"], "derived/food_monthly")
                self.assertIn("= sum(bank.amount, category=food, date=2025-01..2025-03) / 3", ok["$58.50"]["message"])
                self.assertEqual(ok["46.2%"]["evidence"], "derived/rent_share")
                self.assertIn("computed from what the passage cites: derived/monthly_gross", ok["$4,333.33"]["message"])
                self.assertIn("derived/net_monthly computes to 4,001.83 USD", check["$4,100.00"]["message"], "near its label, and wrong")
                self.assertIn("derived items rounds to this", check["$777.77"]["message"])
                self.assertEqual(ok["$58.50"]["basis"]["item"], "derived/food_monthly", "each match keeps what it rests on")

    def test_a_corrected_input_shows_everywhere_it_went(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.budget(profile)
                w = ["-w", str(ws.root)]
                fig = R.create(ws, "figure", {"label": "Monthly gross income", "value": "4333.33", "unit": "USD"}, why="the worksheet")
                RL.relate(ws, "derived_from", fig["id"], "derived/monthly_gross", why="line 1 of the worksheet is this figure")
                filing = self.draft(f"expenses-{profile}.txt",
                                    "Statement of expenses (made up)\n"
                                    "My monthly gross income is $4,333.33.\n"
                                    "FICA takes $331.50 a month, leaving $4,001.83.\n"
                                    "Food costs $58.50 a month.\n")
                code, out = run(["check", str(filing), "--checks", "figure", "--seal", *w])
                self.assertEqual(code, 0, out)
                receipt = json.loads(next((ws.root / "receipts").glob("rct-*/receipt.json")).read_text())
                self.assertEqual({f["item"] for f in receipt["figures"]},
                                 {fig["id"], "derived/fica", "derived/net_monthly", "derived/food_monthly"})
                self.assertIn("nothing rests on anything", run(["stale", *w])[1].lower())

                O.own(ws, "income", why="the workspace keeps it")
                code, out = run(["row", "set", "income", "2025", "gross=54000", "--why", "the corrected W-2", "--no-meaning", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("This moves 4 derived items", out, "a change says what it moves")
                rep = D.stale(ws)
                self.assertEqual({d["item"] for d in rep["derived"]},
                                 {"derived/monthly_gross", "derived/fica", "derived/net_monthly", "derived/rent_share"})
                gross = next(d for d in rep["derived"] if d["item"] == "derived/monthly_gross")
                self.assertEqual((gross["recorded_shown"], gross["shown"]), ("4,333.33 USD", "4,500.00 USD"))
                self.assertIn("the corrected W-2", gross["why"][0], "who changed what, and why")
                self.assertEqual([x["item"] for x in rep["records"]], [fig["id"]])
                sealed = rep["drafts"][0]["figures"]
                self.assertEqual({f["item"] for f in sealed}, {fig["id"], "derived/fica", "derived/net_monthly"},
                                 "food did not move, so its figure still holds")
                code, out = run(["check", "--all", "--quick", *w])
                self.assertEqual(code, 1, out)
                self.assertIn("Resting on something changed: 4 derived items, 1 record or row, 1 sealed draft", out)

                t = TR.trace(ws, "income/2025")
                stale = {x["item"] for x in t["stale"]}
                self.assertTrue({"derived/monthly_gross", "derived/rent_share", fig["id"]} <= stale, stale)
                self.assertTrue(any(x["kind"] == "sealed draft" for x in t["stale"]))
                t = TR.trace(ws, "derived/net_monthly")
                self.assertIn("income/2025", t["made_from"], "back through its inputs to the row, and the row's file")
                self.assertTrue(any(m.endswith("#row:1") for m in t["made_from"]))
                self.assertTrue(t["came_from"][0].startswith("Computed from its expression, monthly_gross - fica"))
                self.assertIn("Stale (it, or what rests on it", TR.as_text(ws, t))
                self.assertNotIn("<script", TR.as_html(ws, t))
                then = TR.trace(ws, "derived/monthly_gross", as_of="2099-01-01")
                self.assertEqual(then["state"]["fields"]["value"], "4333.333333333333333333333333", "as it stood")

                code, out = run(["derive", "refresh", "--all", "--why", "the W-2 was corrected", *w])
                self.assertEqual(code, 0, out)
                rep = D.stale(ws)
                self.assertEqual(rep["derived"], [], "refreshed: each records its value as it computes now")
                self.assertEqual(len(rep["records"]), 1, "what rested on the old value stays stale")
                self.assertEqual(len(rep["drafts"]), 1, "a sealed draft stays as it went out")
                again = self.draft(f"again-{profile}.txt", "FICA takes $331.50 a month.\nMy monthly gross income is $4,333.33.\n")
                report, _ = checkrun.run(ws, again, ["figure"])
                check = by(report, "check")
                self.assertIn("stale: it is what derived/fica (Monthly FICA) was until", check["$331.50"]["message"])
                self.assertIn(f"stale: it matches {fig['id']}", check["$4,333.33"]["message"])
                R.update(ws, fig["id"], {"value": "4500.00"}, why="the corrected worksheet")
                self.assertEqual(D.stale(ws)["records"], [])
                code, out = run(["stale", "--json", *w])
                self.assertEqual(json.loads(out)["counts"]["drafts"], 1)
                page = self.base / f"stale-{profile}.html"
                code, out = run(["stale", "--html", str(page), *w])
                self.assertIn("Sealed drafts whose figures no longer hold", out)
                self.assertNotIn("<script", page.read_text())

    def test_sealed_totals_and_retired_inputs(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.budget(profile)
                t = T.total(ws, "bank", "amount", ["category"])
                _, folder = T.seal(ws, t, [])
                D.add(ws, "food_sealed", f"sum({folder.name}, category=food) / count({folder.name}, category=food)",
                      "Food per purchase, as sealed", unit="USD", round_rule="2", why="t")
                self.assertEqual(D.result(ws, "food_sealed").stated, Decimal("43.88"))
                with self.assertRaises(D.DerivedError) as e:
                    D.add(ws, "nope", f"sum({folder.name}, month=2025-01)", "Nope", why="t")
                self.assertIn("groups by category", str(e.exception))
                O.own(ws, "bank", why="the workspace keeps it")
                O.write(ws, "bank", "set", "L5", {"amount": "40"}, why="the receipt said 40")
                rep = D.stale(ws)
                self.assertEqual(rep["totals"][0]["receipt"], folder.name)
                self.assertEqual(rep["totals"][0]["differs"][0]["then"]["sum"], "175.5")
                self.assertEqual(rep["totals"][0]["derived"], ["derived/food_sealed"])
                sealed = next(d for d in rep["derived"] if d["item"] == "derived/food_sealed")
                self.assertEqual(sealed["state"], "rests on a stale total", "its value is the receipt's; the receipt is out of date")
                live = next(d for d in rep["derived"] if d["item"] == "derived/food_monthly")
                self.assertEqual(live["shown"], "61.83 USD")
                O.write(ws, "bank", "retire", "L2", why="a duplicate")
                share = next(d for d in D.stale(ws)["derived"] if d["item"] == "derived/rent_share")
                self.assertEqual(share["state"], "cannot be computed")
                self.assertIn("bank/L2 is retired", share["why"][0])

    def test_fences_hold(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.budget(profile, fences=["health"])
                food = D.result(ws, "food_monthly")
                self.assertIn("health", food.fences, "a figure computed from fenced rows carries their fences")
                self.assertIn("health", store.get_record(ws, "derived/food_monthly")["fences"])
                w = ["-w", str(ws.root)]
                env = {"COLLATOR_ASSISTANT": "1"}
                code, out = run(["derive", "list", "--json", *w], env)
                listed = json.loads(out)
                self.assertNotIn("derived/food_monthly", {x["item"] for x in listed["derived"]})
                self.assertEqual(listed["left_out_for_ai"], 2, "food, and the rent share computed from a fenced row")
                code, out = run(["derive", "show", "food_monthly", *w], env)
                self.assertIn("is not shown", out)

                ws2 = W.init(self.base / f"private-{profile}", profile)
                TB.add_table(ws2, self.base / "bank.csv", why="t", fences=[fence_for_index(ws2.profile)])
                D.add(ws2, "zanzibar", "sum(bank.amount, category=rent) * 3", "Zanzibar quarterly rent", why="t")
                self.assertEqual(D.result(ws2, "zanzibar").stated, Decimal("5550.00"))
                raw = b"".join(p.read_bytes() for p in ws2.index_path.parent.glob(ws2.index_path.name + "*") if p.is_file())
                self.assertNotIn(b"Zanzibar", raw, "a derived item fenced from the index keeps its words out of the store")
                self.assertNotIn(b'"5550"', raw, "nor its value (as JSON: a fingerprint's hex can hold any four digits)")
                self.assertEqual([r.item for r in D.everything(ws2)], ["derived/zanzibar"], "the person still has it, from the log")


class StatisticsTests(Base):
    def setUp(self):
        super().setUp()
        lines = ["id,violent_death,age_months"]
        self.ages = []
        for i in range(1, 41):
            age = 18 + (i * 7) % 29
            self.ages.append(age)
            lines.append(f"C{i:02d},{'yes' if i <= 25 else 'no'},{age}")
        (self.base / "cases.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_shares_means_and_a_recoded_case(self):
        for profile in ("research-archive", "court-matter"):
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"study-{profile}", profile)
                TB.add_table(ws, self.base / "cases.csv", why="the coded cases")
                D.add(ws, "all_cases", "count(cases)", "Cases coded", unit="cases", why="t")
                D.add(ws, "violent_cases", "count(cases, violent_death=yes)", "Violent deaths", unit="cases", why="t")
                D.add(ws, "violent_share", "violent_cases / all_cases * 100", "Share of violent deaths", unit="%", round_rule="1", why="t")
                D.add(ws, "violent_prop", "violent_cases / all_cases", "Proportion violent", why="t")
                D.add(ws, "mean_age", "sum(cases.age_months) / all_cases", "Mean age at the first statement", unit="months",
                      round_rule="1", why="t")
                mean = (Decimal(sum(self.ages)) / 40).quantize(Decimal("0.1"), ROUND_HALF_UP)
                self.assertEqual(D.result(ws, "mean_age").stated, mean)
                self.assertEqual(D.result(ws, "violent_share").shown(), "62.5%")
                ms = self.draft(f"ms-{profile}.md", f"# Results (made up)\n\nOf the 40 cases, 25 cases died violently (62.5%).\n"
                                                    f"The mean age at the first statement was {mean} months.\n")
                report, _ = checkrun.run(ws, ms, ["figure"])
                ok = by(report, "ok")
                self.assertEqual(ok["40 cases"]["evidence"], "derived/all_cases")
                self.assertEqual(ok["25 cases"]["evidence"], "derived/violent_cases")
                self.assertIn(ok["62.5%"]["evidence"], ("derived/violent_share", "derived/violent_prop"))
                self.assertEqual(ok[f"{mean} months"]["evidence"], "derived/mean_age")
                self.assertEqual(by(report, "check"), {})
                fig = next(f for f in D.Figures(ws).items if f.item == "derived/violent_prop")
                self.assertEqual(fig.fits_now(Decimal("62.5"), 1, "percent"), 100, "a proportion matches its percent")
                self.assertIsNone(fig.fits_now(Decimal("62.5"), 1, "amount"))
                code, out = run(["check", str(ms), "--checks", "figure", "--seal", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                O.own(ws, "cases", why="the study keeps the codes")
                code, out = run(["row", "set", "cases", "C07", "violent_death=no", "--why", "recoded after a second reading",
                                 "--no-meaning", "-w", str(ws.root)])
                self.assertIn("violent_share", out)
                rep = D.stale(ws)
                share = next(d for d in rep["derived"] if d["item"] == "derived/violent_share")
                self.assertEqual(share["shown"], "60.0%")
                self.assertIn("count(cases, violent_death=yes) was 25 and is 24 now", share["why"][0])
                self.assertIn("recoded after a second reading", share["why"][0])
                said = {f["said"] for x in rep["drafts"] for f in x["figures"]}
                self.assertEqual(said, {"25 cases", "62.5%"}, "the sealed manuscript's figures that moved")

    def test_a_scripts_outputs_are_inputs(self):
        """A computation too large for the language stays a script run with a receipt; its outputs, taken in, are inputs."""
        ws = W.init(self.base / "run", "research-archive")
        script = self.base / "analysis.py"
        script.write_text("import json, sys\njson.dump({'main': {'mean': 34.25, 'n': 40}}, open(sys.argv[1], 'w'))\n")
        results = self.base / "results.json"
        code, out = run(["run", "--title", "the analysis", "--output", str(results), "-w", str(ws.root), "--",
                         sys.executable, str(script), str(results)])
        self.assertEqual(code, 0, out)
        S.add_paths(ws, [results])
        sid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "results.json")
        r = D.add(ws, "double_mean", f"[{sid}#json:/main/mean] * 2", "Twice the mean", round_rule="1", why="t")
        self.assertEqual(r.stated, Decimal("68.5"))
        with self.assertRaises(D.DerivedError) as e:
            D.add(ws, "whole", f"[{sid}#json:/main]", "Whole", why="t")
        self.assertIn("holds 2 numbers", str(e.exception))


class RemediationRegressionTests(Base):

    def test_assistant_mode_blocks_derive_mutations_and_fenced_expressions(self):
        """Derive add/set/refresh/retire refuse AI-fenced inputs and items before evaluation."""
        ws = W.init(self.base / "check01", "court-matter")
        w = ["-w", str(ws.root)]
        env = {"COLLATOR_ASSISTANT": "1"}
        bills = self.base / "health_bills.csv"
        bills.write_text("id,date,payee,memo,amount\nH1,2025-01-05,Oak Clinic,Inpatient care,650.00\n", encoding="utf-8")
        TB.add_table(ws, bills, name="health_bills", fences=["health"], why="invented health bills")
        secret_doc = self.base / "secret.txt"
        secret_doc.write_text("Balance due: 9,876.54\n", encoding="utf-8")
        sid = S.add_paths(ws, [secret_doc], fences=["health"]).added[0]["id"]
        D.add(ws, "secret_total", "sum(health_bills.amount)", "Secret total", unit="USD", round_rule="2", why="t")
        D.add(ws, "open_total", "10 + 20", "Open total", unit="USD", why="t")
        # Mixed table with one AI-fenced row
        mix = self.base / "mixed_bank.csv"
        mix.write_text("id,category,amount\nM1,food,100\nM2,clinic,800\n", encoding="utf-8")
        TB.add_table(ws, mix, name="mixed_bank", why="invented mixed")
        R.set_fences(ws, "mixed_bank/M2", ["health"], why="fenced row")

        blocked_exprs = [
            "sum(health_bills.amount)",
            "[health_bills/H1].memo",
            "[health_bills/H1].nope",
            f"[{sid}#l1]",
            f"9876.54 [{sid}#l1]",
            "secret_total",
            "sum(mixed_bank.amount, category=clinic)",
            "[mixed_bank/M2].amount",
        ]
        for idx, expr in enumerate(blocked_exprs):
            code, out = run(["derive", "add", f"exfil_{idx}", expr, "--label", "Probe", "--why", "t", *w], env)
            self.assertNotEqual(code, 0, (expr, out))
            for leaked in ("650", "Inpatient", "payee", "9,876.54", "9876.54", "800"):
                self.assertNotIn(leaked, out, (expr, out))
        # Also block via Python API directly under COLLATOR_ASSISTANT=1
        saved = os.environ.get("COLLATOR_ASSISTANT")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        try:
            with self.assertRaisesRegex(D.DerivedError, "fenced from AI"):
                D.add(ws, "py_exfil", "[health_bills/H1].memo", "Probe", why="t")
            with self.assertRaisesRegex(D.DerivedError, "fenced from AI"):
                D.change(ws, "secret_total", note="tampered", why="t")
            with self.assertRaisesRegex(D.DerivedError, "fenced from AI"):
                D.change(ws, "open_total", expression="secret_total + 1", why="t")
            with self.assertRaisesRegex(D.DerivedError, "fenced from AI"):
                D.refresh(ws, ["secret_total"], why="t")
            with self.assertRaisesRegex(D.DerivedError, "fenced from AI"):
                D.retire(ws, "secret_total", why="t")
            refreshed = D.refresh(ws, (), why="t")
            self.assertEqual(refreshed.get("left_out_for_ai"), 1)
            self.assertNotIn("derived/secret_total", refreshed["recorded"] + refreshed["unchanged"])
        finally:
            if saved is None:
                os.environ.pop("COLLATOR_ASSISTANT", None)
            else:
                os.environ["COLLATOR_ASSISTANT"] = saved
        # CLI set / refresh / retire blocked on fenced item
        for argv in (["derive", "set", "secret_total", "--note", "edited", "--why", "t", *w],
                     ["derive", "refresh", "secret_total", "--why", "t", *w],
                     ["derive", "retire", "secret_total", "--why", "t", *w]):
            code, out = run(argv, env)
            self.assertNotEqual(code, 0, (argv, out))
            self.assertNotIn("650", out)
        # Unfenced derived add/set still succeeds in assistant mode
        code, out = run(["derive", "add", "open_ok", "[mixed_bank/M1].amount * 2", "--label", "Open double", "--why", "t", *w], env)
        self.assertEqual(code, 0, out)
        self.assertIn("200", out)

    def test_months_re_quoting_malformed_ranges_and_sealed_prefixes(self):
        """Quoted codes skip MONTHS_RE, bad .. ranges fail, year=YYYY has no undated noise, sealed skips prefix slicing."""
        ws = W.init(self.base / "check11", "research-archive")
        acc = self.base / "acc.csv"
        acc.write_text("id,account,amount\nA1,2025,100\nA2,2025-100,999\n", encoding="utf-8")
        TB.add_table(ws, acc, name="acc", why="invented accounts")
        _, rct = T.seal(ws, T.total(ws, "acc", "amount", ["account"]), [])
        r_sealed = D.add(ws, "acc_sealed", f"sum({rct.name}, account=2025)", "Account 2025 sealed", why="t")
        self.assertEqual(r_sealed.value, Decimal("100"))
        r_live = D.add(ws, "acc_live", "sum(acc.amount, account=2025)", "Account 2025 live", why="t")
        self.assertEqual((r_live.value, r_live.problems), (Decimal("100"), []))

        inc = self.base / "inc.csv"
        inc.write_text("id,year,code,date,amount\nA,2025,1000-15,2025-01-15,500\nB,2024,1000-05,2025-02-15,300\n", encoding="utf-8")
        TB.add_table(ws, inc, name="inc", why="invented income")
        r_year = D.add(ws, "inc_2025", "sum(inc.amount, year=2025)", "Year 2025", why="t")
        self.assertEqual((r_year.value, r_year.problems), (Decimal("500"), []))
        r_code = D.add(ws, "inc_code", 'sum(inc.amount, code="1000-15")', "Code 1000-15", why="t")
        self.assertEqual((r_code.value, r_code.problems), (Decimal("500"), []))
        self.assertEqual(D.canonical(D.parse('sum(inc.amount, code="1000-15")')), 'sum(inc.amount, code="1000-15")')
        with self.assertRaisesRegex(D.DerivedError, "whole months"):
            D.parse("sum(inc.amount, date=2025-01-01..2025-02-28)")

    def test_constant_scaling_and_negative_cited_constants(self):
        """100x scaling requires declared rate/proportion unit; negative cited constants verify negative value."""
        ws = W.init(self.base / "check12", "research-archive")
        doc = self.base / "doc.txt"
        doc.write_text("Fee is $100.00.\nRefund is -5.00.\nRate is 7.65%.\n", encoding="utf-8")
        sid = S.add_paths(ws, [doc]).added[0]["id"]
        prop_csv = self.base / "prop.csv"
        prop_csv.write_text("id,share_proportion\nP1,0.0765\n", encoding="utf-8")
        pid = TB.add_table(ws, prop_csv, name="prop", why="invented proportion")["source"]

        for name, expr in (("bad_hi", f"10000 [{sid}#l1]"), ("bad_lo", f"1 [{sid}#l1]"),
                           ("bad_rate_hi", f"765 [{sid}#l3]"), ("bad_neg", f"-100.00 [{sid}#l1]")):
            r = D.add(ws, name, expr, name, why="t")
            self.assertTrue(r.problems, (name, expr, r.inputs))
        for name, expr, want in (("ok_neg", f"-5.00 [{sid}#l2]", Decimal("-5.00")),
                                 ("ok_pct", f"0.0765 [{sid}#l3]", Decimal("0.0765")),
                                 ("ok_prop", f"7.65 [{pid}#row:1/col:share_proportion]", Decimal("7.65"))):
            r = D.add(ws, name, expr, name, why="t")
            self.assertEqual((r.value, r.problems), (want, []), (name, expr, r.problems))

    def test_total_now_detects_tampering_swapped_rows_not_numbers_and_left_out(self):
        """_total_now catches digest tampering, corrupt receipts, swapped rows, not_numbers, and left_out drift."""
        ws = W.init(self.base / "check13", "research-archive")
        p = self.base / "b.csv"
        p.write_text("id,date,category,amount\nL1,2025-01-05,food,100\nL2,2025-01-10,food,50\n", encoding="utf-8")
        TB.add_table(ws, p, name="b", why="invented")
        O.own(ws, "b", why="own it")
        _, rct = T.seal(ws, T.total(ws, "b", "amount", ["category"], between=("2025-01", "2025-01"), date="date"), [])
        self.assertIsNone(D._total_now(ws, rct.name))
        # Swap L2 (50) for L3 (50): same count and sum, different rows
        O.write(ws, "b", "retire", "L2", why="replace")
        O.write(ws, "b", "add", "L3", {"date": "2025-01-12", "category": "food", "amount": "50"}, why="add")
        self.assertIsNotNone(D._total_now(ws, rct.name))
        # Reseal and test new not_numbers with identical count and sum
        _, rct2 = T.seal(ws, T.total(ws, "b", "amount", ["category"], between=("2025-01", "2025-01"), date="date"), [])
        O.write(ws, "b", "set", "L1", {"amount": "150"}, why="shift")
        O.write(ws, "b", "set", "L3", {"amount": ""}, why="blank")
        self.assertIsNotNone(D._total_now(ws, rct2.name))
        # Reseal and test new undated row in left_out.no_date
        _, rct3 = T.seal(ws, T.total(ws, "b", "amount", ["category"], between=("2025-01", "2025-01"), date="date"), [])
        O.write(ws, "b", "add", "L4", {"date": "", "category": "food", "amount": "999"}, why="undated")
        self.assertIsNotNone(D._total_now(ws, rct3.name))
        # Tamper receipt JSON on disk -> digest check catches it
        _, rct4 = T.seal(ws, T.total(ws, "b", "amount", ["category"], between=("2025-01", "2025-01"), date="date"), [])
        self.assertIsNone(D._total_now(ws, rct4.name))
        rj = rct4 / "receipt.json"
        data = json.loads(rj.read_text(encoding="utf-8"))
        data["title"] = "TAMPERED TITLE"
        rj.write_text(json.dumps(data), encoding="utf-8")
        tampered = D._total_now(ws, rct4.name)
        self.assertIsNotNone(tampered)
        self.assertIn("changed after it was sealed", tampered["why"])

    def test_staleness_and_show_ai_fence_isolation(self):
        """Staleness resting_records/drafts/totals/_changes_after and derive show do not leak fenced data."""
        ws = W.init(self.base / "check23", "court-matter")
        w = ["-w", str(ws.root)]
        env = {"COLLATOR_ASSISTANT": "1"}
        # 1. Open record resting on fenced derived item
        bills = self.base / "hb.csv"
        bills.write_text("id,category,amount\nH1,clinic,650\n", encoding="utf-8")
        TB.add_table(ws, bills, name="hb", fences=["health"], why="invented")
        O.own(ws, "hb", why="own")
        D.add(ws, "secret_total", "sum(hb.amount)", "Secret total", unit="USD", round_rule="2", why="t")
        fig = R.create(ws, "figure", {"label": "Budget figure", "value": "650.00", "unit": "USD"}, why="t")
        RL.relate(ws, "derived_from", fig["id"], "derived/secret_total", why="t")
        draft = self.draft("check23.txt", "The budget figure is $650.00.\n")
        run(["check", str(draft), "--checks", "figure", "--seal", *w])
        O.write(ws, "hb", "set", "H1", {"amount": "1199"}, why="secret update")
        rep = D.stale(ws, exclude_ai=True)
        self.assertEqual(rep["records"], [])
        self.assertNotIn("secret_total", json.dumps(rep))
        self.assertNotIn("1,199", json.dumps(rep))

        # 2. Mixed table edit followed by fenced row edit: _changes_after hides fenced row's why
        bank = self.base / "mixbank.csv"
        bank.write_text("id,category,amount\nL1,food,100\nL2,medical,500\n", encoding="utf-8")
        TB.add_table(ws, bank, name="mixbank", why="invented")
        O.own(ws, "mixbank", why="own")
        R.set_fences(ws, "mixbank/L2", ["health"], why="initial medical fence")
        D.add(ws, "open_food", "sum(mixbank.amount, category=food)", "Open food", unit="USD", why="t")
        D.add(ws, "open_with_secret_child", "open_food + secret_total", "Combined secret", unit="USD", why="t")
        O.write(ws, "mixbank", "set", "L1", {"amount": "120"}, why="open groceries edit")
        R.set_fences(ws, "mixbank/L2", ["health", "minor"], why="keep secret diagnosis fenced")
        rep2 = D.stale(ws, exclude_ai=True)
        food_st = next(d for d in rep2["derived"] if d["item"] == "derived/open_food")
        self.assertNotIn("secret diagnosis", json.dumps(food_st))
        self.assertIn("open groceries edit", json.dumps(food_st))

        # 3. Sealed total whose table later gains an AI-fenced row + fenced derived user
        ot = self.base / "open_t.csv"
        ot.write_text("id,category,amount\nO1,books,100\n", encoding="utf-8")
        TB.add_table(ws, ot, name="open_t", why="invented")
        O.own(ws, "open_t", why="own")
        _, rct = T.seal(ws, T.total(ws, "open_t", "amount", ["category"]), [])
        D.add(ws, "fenced_rct_user", f"sum({rct.name})", "Fenced receipt user", fences=["health"], why="t")
        O.write(ws, "open_t", "add", "O2", {"category": "psychiatric_secret", "amount": "500"}, why="add clinic")
        R.set_fences(ws, "open_t/O2", ["health"], why="fence clinic")
        rep3 = D.stale(ws, exclude_ai=True)
        self.assertNotIn("fenced_rct_user", json.dumps(rep3))
        self.assertNotIn("psychiatric_secret", json.dumps(rep3))

        # 4. derive show hides fenced derived children in "Resting on it"
        code, out = run(["derive", "show", "open_food", *w], env)
        self.assertEqual(code, 0, out)
        self.assertNotIn("open_with_secret_child", out)
        self.assertNotIn("Combined secret", out)

    def test_transitive_fences_on_zero_rows_errors_misfits_and_post_creation_fencing(self):
        """Transitive fences hold on 0-row matches, misfit/undated rows, error paths, post-creation fencing, and record_stale."""
        ws = W.init(self.base / "check24", "court-matter")
        w = ["-w", str(ws.root)]
        env = {"COLLATOR_ASSISTANT": "1"}
        # 1. Whole-table fenced with 0 matching rows (live and sealed)
        clinic = self.base / "secret_clinic.csv"
        clinic.write_text("id,date,category,amount\nC1,2025-01-05,therapy,200\nC2,bad_date,surgery,300\n", encoding="utf-8")
        TB.add_table(ws, clinic, name="secret_clinic", fences=["health"], why="invented")
        r_zero = D.add(ws, "zero_live", "sum(secret_clinic.amount, category=other, date=2025-01..2025-01)", "Zero live", why="t")
        self.assertIn("health", r_zero.fences)
        _, rct = T.seal(ws, T.total(ws, "secret_clinic", "amount", ["category"]), [])
        r_szero = D.add(ws, "zero_sealed", f"sum({rct.name}, category=other)", "Zero sealed", why="t")
        self.assertIn("health", r_szero.fences)
        # 2. Unfenced table with health-fenced misfit row
        mix = self.base / "mixed_m.csv"
        mix.write_text("id,category,amount\nM1,food,100\nM2,clinic,1,234\n", encoding="utf-8")
        TB.add_table(ws, mix, name="mixed_m", why="invented")
        R.set_fences(ws, "mixed_m/M2", ["health"], why="fenced misfit")
        r_misfit = D.add(ws, "mix_food", "sum(mixed_m.amount, category=food)", "Mix food", why="t")
        self.assertIn("health", r_misfit.fences)
        # 3. Record updated to non-numeric text and fenced after creation -> error path still carries fence
        rec = R.create(ws, "figure", {"label": "100", "value": "100"}, why="t")
        D.add(ws, "late_val", f"[{rec['id']}].label", "Late value", why="t")
        R.update(ws, rec["id"], {"label": "SECRET_DIAGNOSIS_TEXT"}, why="t")
        R.set_fences(ws, rec["id"], ["health"], why="t")
        r_err = D.result(ws, "late_val")
        self.assertIn("health", r_err.fences)
        code, out = run(["derive", "show", "late_val", *w], env)
        self.assertNotIn("SECRET_DIAGNOSIS_TEXT", out)
        self.assertIn("is not shown", out)
        # 4. Source fenced after creation -> refresh persists fences even when value unchanged, for_trace gated
        later = self.base / "later_fenced.csv"
        later.write_text("id,amount\nB1,777.77\n", encoding="utf-8")
        sid = TB.add_table(ws, later, name="later_fenced", why="invented")["source"]
        D.add(ws, "later_fig", "[later_fenced/B1].amount * 2", "Later fig", unit="USD", round_rule="2", why="t")
        S.set_fences(ws, sid, add=["health"], why="fenced later")
        tr_ai = D.for_trace(ws, "derived/later_fig", for_assistant=True)
        self.assertEqual(tr_ai["lines"], [])
        self.assertIn("health", next(f for f in D.Figures(ws).items if f.item == "derived/later_fig").fences)
        D.refresh(ws, why="persist fences")
        self.assertIn("health", store.get_record(ws, "derived/later_fig")["fences"])
        # 5. Figures.record_stale does not leak withheld derived item stripped from .items
        D.add(ws, "hidden_calc", "100", "Hidden calc", unit="USD", fences=["health"], why="t")
        proxy = R.create(ws, "figure", {"label": "Open proxy", "value": "100", "unit": "USD"}, why="t")
        RL.relate(ws, "derived_from", proxy["id"], "derived/hidden_calc", why="t")
        figs = D.Figures(ws)
        figs.items = [f for f in figs.items if f.item != "derived/hidden_calc"]
        self.assertEqual(figs.record_stale(proxy["id"], "100"), "")
        figs_ai = D.Figures(ws, exclude_ai=True)
        self.assertNotIn(proxy["id"], figs_ai.made_from)

    def test_incompatible_units_unicode_literals_sealed_trace_drift_and_non_ascii_parser(self):
        """Unit checks, Unicode literals, trace/after_change, constant drift, parser safety."""
        ws = W.init(self.base / "chk_misc", "research-archive")
        # incompatible unit arithmetic fails; compatible units succeed
        D.add(ws, "usd_amt", "1000", "USD amt", unit="USD", why="t")
        D.add(ws, "dollar_amt", "250", "Dollar amt", unit="$", why="t")
        D.add(ws, "eur_amt", "500", "EUR amt", unit="EUR", why="t")
        D.add(ws, "months_n", "12", "Months", unit="months", why="t")
        self.assertEqual(D.add(ws, "ok_usd", "usd_amt + dollar_amt", "Sum USD", unit="USD", why="t").value, Decimal("1250"))
        for bad in ("usd_amt + eur_amt", "usd_amt - eur_amt", "usd_amt + months_n", "min(usd_amt, eur_amt)", "max(usd_amt, months_n)"):
            with self.subTest(bad=bad), self.assertRaisesRegex(D.DerivedError, "different units"):
                D.add(ws, "bad_u", bad, "Bad unit", unit="USD", why="t")
        fx = self.base / "fx.csv"
        fx.write_text("id,currency,amount\nF1,USD,100\nF2,EUR,200\n", encoding="utf-8")
        TB.add_table(ws, fx, name="fx", why="invented fx")
        with self.assertRaisesRegex(D.DerivedError, "different units"):
            D.add(ws, "bad_fx_sum", "sum(fx.amount)", "Bad FX sum", why="t")
        self.assertEqual(D.add(ws, "ok_fx_usd", "sum(fx.amount, currency=USD)", "USD only", why="t").value, Decimal("100"))

        # Unicode operator chars preserved inside quoted literals
        ut = self.base / "ut.csv"
        ut.write_text('id,category,amount\nU1,"2025\u20132026 tuition",1000\nU2,"2\u00d74 lumber",50\n', encoding="utf-8")
        TB.add_table(ws, ut, name="ut", why="invented unicode")
        self.assertEqual(D.add(ws, "tuition", 'sum(ut.amount, category="2025\u20132026 tuition")', "Tuition", why="t").value, Decimal("1000"))
        self.assertEqual(D.add(ws, "lumber", 'sum(ut.amount, category="2\u00d74 lumber")', "Lumber", why="t").value, Decimal("50"))

        # direct_users / for_trace / after_change include sealed-total dependents and skip misfit rows
        bk = self.base / "bk.csv"
        bk.write_text("id,category,amount\nL1,food,100\nL2,food,1,234\n", encoding="utf-8")
        TB.add_table(ws, bk, name="bk", why="invented")
        O.own(ws, "bk", why="own")
        _, rct = T.seal(ws, T.total(ws, "bk", "amount", ["category"]), [])
        D.add(ws, "live_food", "sum(bk.amount, category=food)", "Live food", why="t")
        D.add(ws, "sealed_food", f"sum({rct.name}, category=food)", "Sealed food", why="t")
        self.assertEqual(D.for_trace(ws, "bk/L2")["used_by"], [])
        O.write(ws, "bk", "set", "L1", {"amount": "200"}, why="corrected")
        notice = D.after_change(ws, ["bk/L1"])
        self.assertIn("live_food", notice)
        self.assertIn("sealed_food", notice)
        tr_stale = {x["item"] for x in D.for_trace(ws, "bk/L1")["stale"]}
        self.assertTrue({"derived/live_food", "derived/sealed_food", rct.name} <= tr_stale, tr_stale)

        # decimal rejects NaN/Infinity; corrupt sealed sum/count fails; constant-place drift flagged stale
        for bad_dec in ("NaN", "Infinity", "-Infinity", "sNaN"):
            self.assertIsNone(D.decimal(bad_dec), bad_dec)
        from collator import receipts as RC
        for corrupt_val in (None, "NaN"):
            _, bad_rct = T.seal(ws, T.total(ws, "bk", "amount", ["category"]), [])
            rj = bad_rct / "receipt.json"
            rec_data = json.loads(rj.read_text(encoding="utf-8"))
            rec_data["total"]["groups"][0]["sum"] = corrupt_val
            rec_data["seal"]["digest"] = RC.seal_digest(RC.body_of(rec_data))
            rj.write_text(json.dumps(rec_data), encoding="utf-8")
            with D.Evaluator(ws) as ev:
                res = ev.derived("derived/corrupt_probe", rec={"id": "derived/corrupt_probe", "type": "derived",
                                 "retired": False, "fences": [], "fields": {"expression": f"sum({bad_rct.name})"}})
            self.assertIsNotNone(res.error, corrupt_val)
        rate_src = self.base / "rate_src.txt"
        rate_src.write_text("Rate: 7.65%\n", encoding="utf-8")
        rsid = S.add_paths(ws, [rate_src]).added[0]["id"]
        D.add(ws, "rate_fig", f"0.0765 [{rsid}#l1]", "Rate figure", why="t")
        self.assertFalse([d for d in D.stale(ws)["derived"] if d["item"] == "derived/rate_fig"])
        twin = S.twin_file(ws, S.load_meta(ws, rsid))
        twin.write_text(twin.read_text(encoding="utf-8").replace("7.65%", "8.00%"), encoding="utf-8")
        stale_rate = [d for d in D.stale(ws)["derived"] if d["item"] == "derived/rate_fig"]
        self.assertEqual(len(stale_rate), 1)
        self.assertIn("not found", stale_rate[0]["why"][0])

        # non-ASCII digits and letters raise DerivedError (never AttributeError)
        for bad_expr in ("\u00b2", "\u00e9 + 1", "\u03b1", "\u0662 + 1"):
            with self.subTest(expr=bad_expr), self.assertRaises(D.DerivedError):
                D.parse(bad_expr)

        # label with punctuation round-trips through canonical()
        expr = 'sum(bk.amount, label:"dining, out")'
        self.assertEqual(D.canonical(D.parse(expr)), expr)
        self.assertEqual(D.parse(D.canonical(D.parse(expr))), D.parse(expr))

    def test_retired_ai_fenced_derived_items_flag_staleness_anonymously_without_leaking_names(self):
        from unittest.mock import patch
        from collator import checkrun

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ret-ai-{profile}", profile)
                ai_fence = "health" if profile == "court-matter" else "identifying"
                ledger = self.base / f"open_ledger_{profile}.csv"
                ledger.write_text("id,amount\nO1,250.00\n", encoding="utf-8")
                TB.add_table(ws, ledger, name="open_ledger", why="invented open ledger")

                # 1. Directly AI-fenced derived item retired after rec1 was linked to it.
                D.add(ws, "secret_tax_2025", "500.00", "Secret tax", unit="USD", fences=[ai_fence], why="t")
                rec1 = R.create(ws, "figure", {"label": "Tax worksheet", "value": "500.00", "unit": "USD"}, why="t")
                RL.relate(ws, "derived_from", rec1["id"], "derived/secret_tax_2025", why="t")
                D.retire(ws, "secret_tax_2025", why="retired")

                # 2. Unfenced derived item retired BEFORE its input row is AI-fenced (transitive fence).
                D.add(ws, "later_fenced_calc", "[open_ledger/O1].amount", "Later fenced", unit="USD", why="t")
                rec2 = R.create(ws, "figure", {"label": "Ledger worksheet", "value": "250.00", "unit": "USD"}, why="t")
                RL.relate(ws, "derived_from", rec2["id"], "derived/later_fenced_calc", why="t")
                D.retire(ws, "later_fenced_calc", why="retired before input fenced")
                # 3. Table-sum derived item retired BEFORE a row of its input table is AI-fenced.
                D.add(ws, "later_sum_calc", "sum(open_ledger.amount)", "Later sum", unit="USD", why="t")
                rec3 = R.create(ws, "figure", {"label": "Sum worksheet", "value": "250.00", "unit": "USD"}, why="t")
                RL.relate(ws, "derived_from", rec3["id"], "derived/later_sum_calc", why="t")
                D.retire(ws, "later_sum_calc", why="retired before table row fenced")
                R.set_fences(ws, "open_ledger/O1", [ai_fence], why="fenced after retirement")

                figs_ai = D.Figures(ws, exclude_ai=True)
                for rec, val, secret_name in (
                    (rec1, "500.00", "secret_tax_2025"),
                    (rec2, "250.00", "later_fenced_calc"),
                    (rec3, "250.00", "later_sum_calc"),
                ):
                    self.assertNotIn(rec["id"], figs_ai.made_from)
                    msg = figs_ai.record_stale(rec["id"], val)
                    self.assertTrue(msg, f"stale retired derived item must still flag staleness for {secret_name}")
                    self.assertNotIn(secret_name, msg)

                draft = self.base / f"ret-draft-{profile}.md"
                draft.write_text(
                    f"Tax worksheet shows $500.00 [{rec1['id']}].\n"
                    f"Ledger worksheet shows $250.00 [{rec2['id']}].\n"
                    f"Sum worksheet shows $250.00 [{rec3['id']}].\n",
                    encoding="utf-8",
                )
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    rep, _ = checkrun.run(ws, draft, ["citation", "figure"])
                dump = json.dumps(rep["findings"])
                for secret_name in ("secret_tax_2025", "later_fenced_calc", "later_sum_calc"):
                    self.assertNotIn(secret_name, dump)
                fig_findings = [f for f in rep["findings"] if f["check"] == "figure"]
                self.assertEqual([f["level"] for f in fig_findings], ["check", "check", "check"], fig_findings)
                self.assertTrue(all("stale:" in f["message"] for f in fig_findings), fig_findings)
                self.assertIsNotNone(rep.record)
                person_dump = json.dumps(rep.record[0]["findings"])
                for secret_name in ("secret_tax_2025", "later_fenced_calc", "later_sum_calc"):
                    self.assertIn(secret_name, person_dump)

    def test_paren_year_preserves_dollar_ledger_negatives_in_1800_to_2099_range(self):
        self.assertEqual(D.numbers_in("Adjustment $(2000)"), [Decimal("-2000")])
        self.assertEqual(D.numbers_in("Adjustment $(1800) and $ (2099)"), [Decimal("-1800"), Decimal("-2099")])
        self.assertEqual(list(D.measured_numbers("Adjustment $(2000)", cell=True)), [(Decimal("-2000"), "")])
        self.assertEqual(D.numbers_in("Smith (2026) agreed."), [])
        ws = W.init(self.base / "paren-dollar", "court-matter")
        note = self.base / "adj.txt"
        note.write_text("Adjustment $(2000)\n", encoding="utf-8")
        sid = S.add_paths(ws, [note]).added[0]["id"]
        res = D.add(ws, "adj1", f"[{sid}#l1]", "Adjustment", unit="USD", why="invented")
        self.assertEqual(res.value, Decimal("-2000"))


if __name__ == "__main__":
    unittest.main()
