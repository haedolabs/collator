"""A number or a place is exact, or it is reported: one amount grammar, a row's place in its file, rows that
do not fit their table's columns, and totals that leave no chosen row out without saying so. Every file,
name, and amount here is invented."""
import contextlib
import io
import json
import random
import tempfile
import unittest
from decimal import Decimal, ROUND_UP, localcontext
from pathlib import Path

from collator import ROOT, needs, owned, package_reports, package_tables, packages, sources, store, tables, textfmt, totals, trace, workspace
from collator import derived as D
from collator.cli import main
from collator.locators import parse
from _helpers import PROFILES, TempCache


def run(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(argv)
    return code, out.getvalue()


class AmountTests(unittest.TestCase):
    def test_one_grammar_reads_every_plain_notation_and_never_guesses(self):
        rng = random.Random(7411)
        for _ in range(400):
            cents = rng.choice((0, 1, 5, 99, 100, 101)) if rng.random() < 0.2 else rng.randrange(0, 10 ** rng.randrange(1, 13))
            value = Decimal(cents).scaleb(-2)
            plain, grouped = f"{value:f}", f"{value:,f}"
            for digits in (plain, grouped):
                self.assertEqual(totals.amount(digits), value)
                for shown in ("$" + digits, "$ " + digits, "+" + digits, " " + digits + " "):
                    self.assertEqual(totals.amount(shown), value, shown)
                for shown in ("-" + digits, "- " + digits, "-$" + digits, "$-" + digits, "(" + digits + ")", "($" + digits + ")",
                              "$(" + digits + ")", "( " + digits + " )", digits + "-", "$" + digits + "-", "−" + digits, "–" + digits):
                    self.assertEqual(totals.amount(shown), -value, shown)
                    self.assertEqual(package_reports._amount(shown), -value, shown)
        self.assertEqual(str(totals.amount(".5")), "0.5")
        self.assertEqual(str(totals.amount("1,234,567.891")), "1234567.891")
        # Each of these has two readings, or none. The old reader made 1.23456, 15, 123, 1234, 5, 5, 5, 5, and 1234.56 of the first nine.
        for unclear in ("1.234,56", "1,5", "1,23", "12 34", "(-5)", "-5-", "(5", "5)", "12,34.56", "1234,567", "1,2,3", "$$5", "5$",
                        "((5))", "$($5)", "(5)-", "+-5", "--5", "5.", "1e5", "5 CR", "5%", "USD 5", "1'234.56", "0x10", "NaN",
                        "Infinity", "", " ", "-", "$", "()", None, "n/a", "—5", "5 000"):
            self.assertIsNone(totals.amount(unclear), unclear)
            self.assertIsNone(package_reports._amount(unclear), unclear)

    def test_a_sum_keeps_every_digit(self):
        rng = random.Random(90210)
        for _ in range(60):
            scale = rng.randrange(0, 30)
            numbers = [rng.randrange(-10 ** 40, 10 ** 40) for _ in range(rng.randrange(1, 40))]
            values = [Decimal(f"{n}e-{scale}") for n in numbers]  # exact at any length, unlike arithmetic in the default context
            self.assertEqual(totals.exact_sum(values), Decimal(f"{sum(numbers)}e-{scale}"))
            self.assertEqual(format(totals.exact_sum(values), "f"), format(Decimal(f"{sum(numbers)}e-{scale}"), "f"))
        self.assertEqual(totals.exact_sum([]), 0)
        self.assertEqual(format(totals.exact_sum([Decimal("1e30"), Decimal("0.01"), Decimal("-1e30")]), "f"), "0.01")

    def test_exact_sum_is_independent_of_the_ambient_decimal_context(self):
        tiny, huge = Decimal("1e-1000027"), Decimal("1e1000000")
        with localcontext() as ctx:
            ctx.prec = 1
            ctx.rounding = ROUND_UP
            self.assertEqual(totals.exact_sum([tiny]), tiny)
            self.assertEqual(totals.exact_sum([huge]), huge)
            self.assertEqual(totals.exact_sum([tiny, tiny]), Decimal((0, (2,), -1000027)))
            self.assertEqual(totals.exact_sum([huge, huge]), Decimal((0, (2,), 1000000)))
        thousand = Decimal("9" * 5000)
        self.assertEqual(totals.exact_sum([thousand, Decimal(1), thousand.copy_negate()]), Decimal(1))
        large = totals.exact_sum([Decimal("1e5000"), Decimal(1)])
        self.assertEqual(len(large.as_tuple().digits), 5001)
        self.assertEqual((large.as_tuple().digits[0], large.as_tuple().digits[-1]), (1, 1))
        extreme = D._quantize(Decimal("1e1000000"), 2, "half-up")
        self.assertEqual(extreme.as_tuple().exponent, -2)
        self.assertEqual(len(extreme.as_tuple().digits), 1000003)
        for value in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "finite"):
                totals.exact_sum([value])

    def test_derived_integer_arithmetic_and_rounding_keep_every_digit(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            ws = workspace.init(Path(tmp) / "ws", "research-archive")
            n = 10 ** 28
            with D.Evaluator(ws) as ev:
                exact = ev.derived("derived/exact", rec={"id": "derived/exact", "type": "derived", "retired": False,
                    "fences": [], "fields": {"expression": f"{n} + 1 - {n}", "round": "2"}})
                large = ev.derived("derived/large", rec={"id": "derived/large", "type": "derived", "retired": False,
                    "fences": [], "fields": {"expression": str(n), "round": "2"}})
            self.assertEqual(exact.stated, Decimal("1.00"))
            self.assertEqual(large.stated, Decimal(f"{n}.00"))

    def test_same_item_subtraction_positive_exponents_and_hyphenated_ranges(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            ws = workspace.init(Path(tmp) / "ws", "research-archive")
            D.add(ws, "base", "5", "Base", why="invented")
            same = D.add(ws, "same", "base - base", "Same", why="invented")
            self.assertEqual(same.value, Decimal(0))
            large = D.add(ws, "large_positive", "1 / 0.0000000000000000000000000001", "Large", round_rule="2", why="invented")
            self.assertEqual(large.stated, Decimal("10000000000000000000000000000.00"))
        self.assertEqual(D.numbers_in("5-6 percent"), [Decimal(5), Decimal(6)])

    def test_ledger_signs_in_prose_and_malformed_iso_dates(self):
        self.assertEqual(D.numbers_in("Refund: ($20.00)"), [Decimal("-20.00")])
        self.assertEqual(D.numbers_in("20.00-"), [Decimal("-20.00")])
        for raw in ("2025-01-020", "2025-01-02-03"):
            self.assertIsNone(totals.month_of(raw), raw)
        self.assertEqual(totals.month_of(" 2025-01-02 "), "2025-01")

    def test_derived_totals_keep_every_digit(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            ws = workspace.init(Path(tmp) / "ws", "research-archive")
            path = Path(tmp) / "ledger.csv"
            large = "1000000000000000000000000000000"
            path.write_text(f"id,amount\nA,{large}\nB,0.01\nC,-{large}\n", encoding="utf-8")
            tables.add_table(ws, path, why="invented precision probe")
            with D.Evaluator(ws) as ev:
                result = ev.derived("derived/probe", rec={"id": "derived/probe", "type": "derived", "retired": False,
                                                         "fences": [], "fields": {"expression": "sum(ledger.amount)"}})
            self.assertEqual(result.value, Decimal("0.01"))
            self.assertEqual(result.inputs["sum(ledger.amount)"], "0.01")
            whole = Path(tmp) / "whole.csv"
            whole.write_text(f"id,amount\nA,{large}\nB,1\n", encoding="utf-8")
            tables.add_table(ws, whole, why="invented large sum")
            with D.Evaluator(ws) as ev:
                result = ev.derived("derived/whole", rec={"id": "derived/whole", "type": "derived", "retired": False,
                                                         "fences": [], "fields": {"expression": "sum(whole.amount)"}})
            self.assertEqual(result.value, Decimal("1000000000000000000000000000001"))
            self.assertEqual(result.inputs["sum(whole.amount)"], "1000000000000000000000000000001")

    def test_table_rules_compare_numbers_to_the_last_digit(self):
        from collator import fields, tablerules

        self.assertEqual(tablerules._comparable("1,234.50", "1234.5"), ("number", Decimal("1234.50"), Decimal("1234.5")))
        _, larger, smaller = tablerules._comparable("12345678901234567.89", "12345678901234567.88")
        self.assertGreater(larger, smaller)  # as binary floats the two were equal
        self.assertEqual(float("12345678901234567.89"), float("12345678901234567.88"))
        for raw in ("", "abc", "1,23", "$5", ".", "5."):
            with self.assertRaises(fields.FieldError):
                fields.parse_number(raw)

    def test_a_day_that_is_not_in_its_month_is_no_date(self):
        self.assertEqual(totals.month_of("02/14/2025"), "2025-02")
        self.assertEqual(totals.month_of("2025-02"), "2025-02")
        for raw in ("2/30/2025", "2025-02-30", "2025-13-01", "13/01/2025", "0000-01-01", "someday", ""):
            self.assertIsNone(totals.month_of(raw), raw)


class TableShapeTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(TempCache())

    def table(self, ws, name, text, **options):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return tables.add_table(ws, path, why="an invented table", **options)

    def cell(self, ws, place):
        _, lines = sources.read_place(ws, parse(place))
        return [text for _, text in lines]

    def test_a_rows_place_is_its_line_in_the_file_as_its_text_copy_counts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                # Blank lines in the middle and at the end: the text copy counts them, so the row's place must too.
                self.table(ws, "ledger.csv", "id,amount,memo\nA,1,first\n\nB,2,second\n\n\nC,3,third\n\n")
                rows = {r["id"]: r for r in store.table_rows(ws, "ledger")}
                self.assertEqual(sorted(rows), ["ledger/A", "ledger/B", "ledger/C"])
                sid = rows["ledger/A"]["origin"].partition("#")[0]
                self.assertEqual({rid: r["origin"] for rid, r in rows.items()},
                                 {"ledger/A": sid + "#row:1", "ledger/B": sid + "#row:3", "ledger/C": sid + "#row:6"})
                for rid, r in rows.items():
                    self.assertEqual(self.cell(ws, r["origin"] + "/col:amount"), ["amount: " + r["fields"]["amount"]], rid)
                    self.assertIn(r["origin"], trace.trace(ws, rid)["made_from"])
                # What the import noted about a row is still found by the row's count, not by its place.
                self.assertEqual([r["row"] for r in rows.values()], [1, 2, 3])
                store.drop(ws)
                self.assertEqual(store.get_record(ws, "ledger/C")["origin"], sid + "#row:6")

    def test_a_row_with_more_cells_than_columns_enters_no_total(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                # Row 2's amount was written 1,234.56 without quotes: its cells cannot be told apart.
                made = self.table(ws, "ledger.csv", "id,date,amount,memo\nA,2090-04-02,10.00,rent\nB,2090-04-03,1,234.56,deposit\n"
                                                    "C,2090-04-04,5.00,\nD,2090-04-05,2.50,fare,\n")
                self.assertEqual(len(made["notes"]), 1)
                self.assertIn("row 2", made["notes"][0])
                rows = {r["id"]: r for r in store.table_rows(ws, "ledger")}
                self.assertEqual({rid: r.get("misfit") for rid, r in rows.items()},
                                 {"ledger/A": None, "ledger/B": "5 cells for 4 columns", "ledger/C": None, "ledger/D": None})
                t = totals.total(ws, "ledger", "amount", month="date")
                self.assertEqual((t["all"], t["left_out"]["misfit"]), ({"count": 3, "sum": "17.50", "not_numbers": 0}, ["ledger/B"]))
                self.assertIn("1 row is in no total, with more cells", totals.as_text(t))
                self.assertIn("ledger/B", totals.as_csv(t))
                # Its cells may be any column's, so no choice of fields or dates can be put to it: it is named regardless.
                narrow = totals.total(ws, "ledger", "amount", where=["memo=rent"], between=("2090-04", "2090-04"), date="date")
                self.assertEqual((narrow["all"]["sum"], narrow["left_out"]["misfit"]), ("10.00", ["ledger/B"]))
                with D.Evaluator(ws) as ev:
                    r = ev.derived("derived/x", rec={"id": "derived/x", "type": "derived", "retired": False, "fences": [],
                                                     "fields": {"expression": "sum(ledger.amount)"}})
                    one = ev.derived("derived/y", rec={"id": "derived/y", "type": "derived", "retired": False, "fences": [],
                                                       "fields": {"expression": "[ledger/B].amount"}})
                    chosen = ev.derived("derived/z", rec={"id": "derived/z", "type": "derived", "retired": False, "fences": [],
                                                          "fields": {"expression": "sum(ledger.amount, memo=rent)"}})
                self.assertEqual((str(r.stated), len(r.problems)), ("17.50", 1))
                self.assertIn("more cells", r.problems[0])
                self.assertIn("more cells", one.error)
                self.assertEqual((str(chosen.stated), "ledger/B" in chosen.problems[0]), ("10.00", True))
                listed = [e for g in needs.build(ws)["groups"] if g["key"] == "tables" for e in g["entries"]]
                self.assertEqual([(e["item"], "ledger/B" in e["what"]) for e in listed], [("ledger", True)])
                self.assertTrue(any("more cells" in line for line in trace.trace(ws, "ledger/B")["came_from"]))
                code, out = run(["total", "ledger", "--sum", "amount", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("total 17.50", out)
                self.assertIn("ledger/B", out)

    def test_a_declared_key_must_be_filled_and_unique(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / f"duplicate-{profile}", profile)
                path = self.base / f"duplicate-{profile}.csv"
                path.write_text("id,amount\nA,10\nA,20\nB,30\n", encoding="utf-8")
                with self.assertRaisesRegex(tables.TableError, "must name each row once"):
                    tables.add_table(ws, path, schema={"id": "id"}, why="duplicate key probe")
                self.assertEqual(store.history_entries(ws, "table:", prefix=True), [])
                with self.assertRaisesRegex(tables.TableError, "must name each row once"):
                    tables.add_table(ws, path, schema={"id": "missing"}, why="missing key column")

    def test_a_misfit_row_is_an_issue_in_a_package_report_and_never_added(self):
        ws = workspace.init(self.base / "ws", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        path = self.base / "book.csv"
        path.write_text("id,date,account,currency,amount,source,locator\nA,2090-04-02,Sample,USD,10.00,bank.csv,row:1\n"
                        "B,2090-04-03,Sample,USD,1,234.56,bank.csv,row:2\n", encoding="utf-8")
        package_tables.import_table(ws, "accounting", "transactions", path, table="book", why="invented ledger")
        out = package_reports.query(ws, "accounting", "transactions", "monthly", ledger_only=True)
        self.assertEqual([(g["net"], g["count"]) for g in out["groups"]], [("10.00", 1)])
        self.assertEqual([(i["id"], i["reasons"]) for i in out["issues"]], [("book/B", [package_reports.MISFIT])])
        # No filter or date can be put to a row whose cells cannot be told apart: it is named whatever they are.
        narrow = package_reports.query(ws, "accounting", "transactions", "monthly", ledger_only=True, where=["account=Elsewhere"],
                                       since="2091-01-01", until="2091-01-31")
        self.assertEqual((narrow["groups"], [i["id"] for i in narrow["issues"]]), ([], ["book/B"]))
        bank = self.base / "bank.csv"
        bank.write_text("Date,Account,Currency,Amount\n2090-04-02,Sample,USD,10.00\n2090-04-03,Sample,USD,1234.56\n", encoding="utf-8")
        sid = sources.add_paths(ws, [bank]).added[0]["id"]
        plan = self.base / "plan.json"
        plan.write_text(json.dumps({"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"}, "dataset": "transactions",
                                    "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                                    "coverage": {"sample": {"account": "Sample", "currency": "USD"}},
                                    "sources": [{"source": sid, "series": "sample", "since": "2090-04-01", "until": "2090-04-30"}]}))
        inventory = sources.add_paths(ws, [plan]).added[0]["id"]
        checked = package_reports.query(ws, "accounting", "transactions", "monthly", originals=inventory)["reconciliation"]
        self.assertEqual((checked["status"], checked["matched"], checked["discrepancies"]),
                         ("blocked", 1, [{"row": "book/B", "reason": package_reports.MISFIT}]))
        self.assertEqual([(m["date"], m["value"]) for m in checked["missing"]], [("2090-04-03", "1234.56")])
        shown = package_reports.query(ws, "accounting", "transactions", "monthly", originals=inventory, provisional=True)
        self.assertEqual((shown["groups"][0]["supported"], shown["groups"][0]["unsupported"], [i["id"] for i in shown["issues"]]),
                         ({"count": 1, "net": "10.00"}, {"count": 0, "net": "0"}, ["book/B"]))
        code, text = run(["package", "report", "accounting", "transactions", "monthly", "--ledger-only", "-w", str(ws.root)])
        self.assertEqual(code, 0)
        self.assertIn("Nothing here was checked against originals", text)
        self.assertIn("The 1 row(s) with issues are in no total above.", text)

    def test_repeated_column_names_stay_apart_as_in_the_text_copy(self):
        ws = workspace.init(self.base / "ws", "research-archive")
        made = self.table(ws, "ledger.csv", "id,amount,amount\nA,1,9\nB,2,8\n")
        self.assertIn("'amount (2)'", made["notes"][0])
        rows = {r["id"]: r for r in store.table_rows(ws, "ledger")}
        self.assertEqual(rows["ledger/A"]["fields"], {"id": "A", "amount": "1", "amount (2)": "9"})
        for rid, r in rows.items():  # each field reads its own cell: before, the second column's value hid the first
            for column in ("amount", "amount (2)"):
                self.assertEqual(self.cell(ws, f"{r['origin']}/col:{column}"), [f"{column}: {r['fields'][column]}"])
        with self.assertRaisesRegex(owned.OwnedError, "more than one column named amount"):
            owned.own(ws, "ledger", why="a table written out by its columns' names cannot hold two alike")
        twin = sources.twin_file(ws, sources.load_meta(ws, rows["ledger/A"]["origin"].partition("#")[0]))
        _, blocks = textfmt.loads(twin.read_text(encoding="utf-8"))
        self.assertEqual([line.partition("\t")[0] for line in blocks[0].lines], list(rows["ledger/A"]["fields"]))

    def test_a_table_file_reads_as_before_where_its_shape_is_sound(self):
        cases = {"plain.csv": "id,amount\nA,1\nB,2\n", "short.csv": "id,amount,memo\nA,1\nB\n", "tabs.tsv": "id\tamount\nA\t1\n",
                 "quoted.csv": 'id,memo\nA,"two\nlines, one cell"\n', "trailing.csv": "id,amount\nA,1,\nB,2,,\n",
                 "lines.jsonl": '{"id": "A", "amount": 1.10}\n\n{"id": "B", "nested": {"x": [1, 2]}}\n', "empty.csv": "", "head.csv": "id,amount\n"}
        want = {"plain.csv": [(1, {"id": "A", "amount": "1"}, None), (2, {"id": "B", "amount": "2"}, None)],
                "short.csv": [(1, {"id": "A", "amount": "1", "memo": ""}, None), (2, {"id": "B", "amount": "", "memo": ""}, None)],
                "tabs.tsv": [(1, {"id": "A", "amount": "1"}, None)],
                "quoted.csv": [(1, {"id": "A", "memo": "two\nlines, one cell"}, None)],
                "trailing.csv": [(1, {"id": "A", "amount": "1"}, None), (2, {"id": "B", "amount": "2"}, None)],
                "lines.jsonl": [(1, {"id": "A", "amount": "1.10"}, None), (3, {"id": "B", "nested.x": "[1, 2]"}, None)],
                "empty.csv": [], "head.csv": []}
        for name, text in cases.items():
            path = self.base / name
            path.write_text(text, encoding="utf-8")
            self.assertEqual(tables.placed_rows(path), want[name], name)
            self.assertEqual(tables.read_rows(path), [row for _, row, _ in want[name]], name)
            self.assertEqual(tables.shape_notes(path), [], name)
        path = self.base / "semicolons.csv"
        path.write_text("id;amount\nA;1,50\n", encoding="utf-8")
        self.assertTrue(any("delimited" in note for note in tables.shape_notes(path)))

    def test_json_table_origins_resolve_after_blank_lines_and_rereads(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / f"json-origins-{profile}", profile)
                lines = self.base / f"origins-{profile}.jsonl"
                lines.write_text('{"id":"A","amount":1.10}\n\n{"id":"B","amount":2.20}\n', encoding="utf-8")
                tables.add_table(ws, lines, why="invented JSON Lines")
                rows = {r["id"]: r for r in store.table_rows(ws, "origins-" + profile)}
                self.assertEqual(rows["origins-" + profile + "/B"]["origin"].split("#")[-1], "row:3")
                for rid, row in rows.items():
                    _, lines_at = sources.read_place(ws, parse(row["origin"]))
                    self.assertIn("amount: " + row["fields"]["amount"], [text for _, text in lines_at])
                sources.reread(ws, [sources.load_meta(ws, rows["origins-" + profile + "/A"]["origin"].split("#")[0])])
                _, lines_at = sources.read_place(ws, parse(rows["origins-" + profile + "/B"]["origin"]))
                self.assertIn("amount: 2.20", [text for _, text in lines_at])
                array = self.base / f"array-{profile}.json"
                array.write_text('[{"id":"A","amount":1.10}]', encoding="utf-8")
                tables.add_table(ws, array, why="invented JSON table")
                row = store.get_record(ws, "array-" + profile + "/A")
                _, lines_at = sources.read_place(ws, parse(row["origin"]))
                self.assertIn("amount: 1.10", [text for _, text in lines_at])


class TotalTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(TempCache())

    def test_a_date_range_lists_the_rows_it_cannot_place(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.base / profile, profile)
                path = self.base / "ledger.csv"
                path.write_text("id,date,amount\nA,2090-04-02,10\nB,April 3 2090,20\nC,2090-04-31,30\nD,2090-05-01,40\nE,,50\n", encoding="utf-8")
                tables.add_table(ws, path, why="an invented ledger")
                t = totals.total(ws, "ledger", "amount", between=("2090-04", "2090-04"), date="date")
                # Before, B, C, and E vanished from the total without a word: their dates cannot be read.
                self.assertEqual((t["all"]["count"], t["all"]["sum"]), (1, "10"))
                self.assertEqual(t["left_out"]["no_date"], ["ledger/B", "ledger/C", "ledger/E"])
                self.assertEqual(json.loads(json.dumps({k: v for k, v in t.items() if k != "rows_by_id"}))["left_out"]["no_date"],
                                 ["ledger/B", "ledger/C", "ledger/E"])
                text = totals.as_text(t)
                self.assertIn("3 rows are in no total, each with no date", text)
                self.assertIn("ledger/C", text)
                with D.Evaluator(ws) as ev:  # a computed figure says so too
                    figure = ev.derived("derived/x", rec={"id": "derived/x", "type": "derived", "retired": False, "fences": [], "fields": {
                        "expression": "sum(ledger.amount, date=2090-04..2090-04)"}})
                self.assertEqual((str(figure.stated), len(figure.problems)), ("10", 1))
                self.assertIn("3 of the rows otherwise chosen have no date that can be read", figure.problems[0])
                by_month = totals.total(ws, "ledger", "amount", month="date")
                self.assertEqual({tuple(g["key"]): g["sum"] for g in by_month["groups"]},
                                 {("2090-04",): "10", ("2090-05",): "40", ("(no date)",): "100"})
                # A whole month is chosen, so a bound may be a day only where it changes nothing.
                same = totals.total(ws, "ledger", "amount", between=("2090-04-01", "2090-04-30"), date="date")
                self.assertEqual(same["all"], t["all"])
                for bounds in (("2090-04-02", "2090-04"), ("2090-04", "2090-04-29"), ("April", "2090-04"), ("2090-05", "2090-04")):
                    with self.assertRaises(totals.TotalError):
                        totals.total(ws, "ledger", "amount", between=bounds, date="date")
                code, out = run(["total", "ledger", "--sum", "amount", "--date", "date", "--between", "2090-04", "2090-04",
                                 "--csv", str(self.base / f"{profile}.csv"), "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("in no total", out)
                sheet = (self.base / f"{profile}.csv").read_text()
                self.assertIn("ledger/B ledger/C ledger/E", sheet)
                self.assertEqual({len(line.split(",")) for line in sheet.strip().splitlines()[:2]}, {5})

    def test_rows_fenced_from_an_assistant_are_not_named_among_those_left_out(self):
        ws = workspace.init(self.base / "ws", "court-matter")
        path = self.base / "ledger.csv"
        path.write_text("id,date,amount\nA,2090-04-02,10\nB,sometime,20\n", encoding="utf-8")
        tables.add_table(ws, path, fences=["health"], why="an invented health ledger")
        person = totals.total(ws, "ledger", "amount", between=("2090-04", "2090-04"), date="date")
        self.assertEqual((person["left_out"]["no_date"], person["left_out"]["export_fenced"]), (["ledger/B"], ["ledger/B"]))
        self.assertNotIn("ledger/B", totals.as_csv(person))
        with self.assertRaisesRegex(totals.TotalError, "fenced from AI"):
            totals.total(ws, "ledger", "amount", between=("2090-04", "2090-04"), date="date", exclude_ai=True)
        # On a mixed table, row-fenced rows are left out before date/filter checks and never named or exposed in rows_by_id.
        from collator import records as R
        mixed = self.base / "mixed.csv"
        mixed.write_text("id,date,amount\nA,2090-04-02,15\nB,sometime,25\n", encoding="utf-8")
        tables.add_table(ws, mixed, why="invented mixed ledger")
        R.set_fences(ws, "mixed/B", ["health"], why="invented row fence")
        assistant = totals.total(ws, "mixed", "amount", between=("2090-04", "2090-04"), date="date", exclude_ai=True)
        self.assertEqual((assistant["left_out"]["no_date"], assistant["left_out_for_ai"]), ([], 1))
        self.assertNotIn("mixed/B", assistant["rows_by_id"])

    def test_negative_zero_normalization_fixed_point_and_ascii_dates(self):
        from decimal import Inexact, Rounded

        # negative zero normalizes consistently across totals and derived
        for raw in ("-0.00", "(0.00)", "0.00-", "$(0.00)"):
            v = totals.amount(raw)
            self.assertEqual(v, Decimal("0.00"))
            self.assertFalse(v.is_signed(), raw)
        self.assertFalse(totals.exact_sum([Decimal("-0.00")]).is_signed())
        self.assertEqual(str(totals.exact_sum([Decimal("-0.00")])), "0.00")
        self.assertEqual(str(totals.exact_sum([Decimal("-0.00"), Decimal("0.00")])), "0.00")
        self.assertFalse(D._exact_multiply(Decimal("-5"), Decimal("0")).is_signed())
        self.assertEqual(D.show(Decimal("-0.00")), "0.00")
        self.assertEqual(D.show(Decimal("-0.001"), 2), "0.00")
        ws = workspace.init(self.base / "nz", "research-archive")
        p = self.base / "nz.csv"
        p.write_text("id,amount\nA,(0.00)\nB,0.0000001\n", encoding="utf-8")
        tables.add_table(ws, p, why="invented tiny and zero")
        t_zero = totals.total(ws, "nz", "amount", where=["id=A"])
        self.assertEqual(t_zero["all"]["sum"], "0.00")
        # fixed-point serialization (no scientific notation), 4-digit year preservation, ASCII _month_bound
        t_tiny = totals.total(ws, "nz", "amount", where=["id=B"])
        self.assertEqual(t_tiny["all"]["sum"], "0.0000001")
        self.assertEqual(totals.amount(t_tiny["all"]["sum"]), Decimal("0.0000001"))
        self.assertEqual(totals.month_of("01/15/0050"), "0050-01")
        self.assertIsNone(totals.month_of("05/12/98"))
        with self.assertRaises(totals.TotalError):
            totals._month_bound("٢٠٢٥-٠١", False)
        # trap-free isolated context in show, _quantize, rounded_values, rounds_to
        self.assertEqual(D.show(Decimal("100000000000000000000000.0000001")), "100,000,000,000,000,000,000,000.000000…")
        with localcontext() as ctx:
            ctx.prec = 5
            ctx.traps[Inexact] = True
            ctx.traps[Rounded] = True
            self.assertEqual(D.show(Decimal("12345.6789012")), "12,345.678901…")
            self.assertEqual(D.show(Decimal("123456.789"), 2), "123,456.79")
            self.assertEqual(D._quantize(Decimal("-0.001"), 2, "half-up"), Decimal("0.00"))
            self.assertFalse(D._quantize(Decimal("-0.001"), 2, "half-up").is_signed())
            self.assertTrue(D.rounds_to(Decimal("1.234"), Decimal("1.23"), 2))
        nz1 = D.add(ws, "nz1", "-0.001", "Near zero", unit="USD", round_rule="2", why="invented")
        self.assertEqual(nz1.shown(), "0.00 USD")
        nz2 = D.add(ws, "nz2", "nz1 + 1", "Plus one", unit="USD", round_rule="2", why="invented")
        self.assertEqual(nz2.inputs["nz1"], "0.00")
        nz3 = D.add(ws, "nz3", "-5 * 0", "Neg times zero", unit="USD", round_rule="2", why="invented")
        self.assertEqual(nz3.shown(), "0.00 USD")

    def test_prose_signs_currency_prefixes_places_and_regex_speed(self):
        import time
        from collator import checkrun

        # trailing debit punctuation, range/dash non-negation, parenthesized integers and years in prose
        self.assertEqual(D.numbers_in("Closing balance $20.00-."), [Decimal("-20.00")])
        self.assertEqual(D.numbers_in("The cost was $100-$200."), [Decimal("100"), Decimal("200")])
        self.assertEqual(D.numbers_in("The cost was $100 - $200."), [Decimal("100"), Decimal("200")])
        self.assertEqual(D.numbers_in("Rent - $1,850."), [Decimal("1850")])
        self.assertEqual(D.numbers_in("Rent – $1,850."), [Decimal("1850")])
        self.assertEqual(D.numbers_in("(50) The balance is positive; Smith (2026) agreed."), [Decimal("50")])
        self.assertEqual(D.numbers_in("Balance: (20.00), ($50), $(30)"), [Decimal("-20.00"), Decimal("-50"), Decimal("-30")])
        self.assertEqual(D.numbers_in("Adjustment $(1800), $(2000), $ (2099)"), [Decimal("-1800"), Decimal("-2000"), Decimal("-2099")])
        self.assertEqual(D.numbers_in("(50)", cell=True), [Decimal("-50")])
        # The figure check end to end, on the same cases.
        ws = workspace.init(self.base / "signs", "court-matter")
        src = self.base / "note.txt"
        src.write_text("Closing balance $20.00-.\nThe cost was $100-$200.\nRent - $1,850.\n"
                       "(50) The balance is positive; Smith (2026) agreed.\n", encoding="utf-8")
        sid = sources.add_paths(ws, [src]).added[0]["id"]
        draft = self.base / "claims.txt"
        draft.write_text(f"Closing balance was $20.00 [{sid}#l1].\n"
                         f"The loss was -$200 [{sid}#l2].\n"
                         f"The rent was -$1,850 [{sid}#l3].\n"
                         f"The loss was -$50 and refund was -$2,026 [{sid}#l4].\n", encoding="utf-8")
        report, _ = checkrun.run(ws, draft, ["citation", "figure"])
        ok_figs = [f for f in report["findings"] if f["check"] == "figure" and f["level"] == "ok"]
        self.assertEqual(ok_figs, [], report["findings"])
        # multi-currency prefix anchoring
        self.assertEqual(list(D.measured_numbers("USD 100 and EUR 200")),
                         [(Decimal("100"), "usd"), (Decimal("200"), "eur")])
        self.assertEqual(list(D.measured_numbers("GBP 50, USD 100 and EUR 200")),
                         [(Decimal("50"), "gbp"), (Decimal("100"), "usd"), (Decimal("200"), "eur")])
        # places_of with padded parens and coarse-rounded derived figures not validating .00 claims
        self.assertEqual(D.places_of("( 12.50 )"), 2)
        self.assertEqual(D.places_of("12.50 -"), 2)
        D.add(ws, "mg", "52000 / 12", "Monthly gross", unit="USD", round_rule="0", why="invented")
        coarse_draft = self.base / "coarse.txt"
        coarse_draft.write_text("Monthly gross is $4,333.00.\n", encoding="utf-8")
        rep_coarse, _ = checkrun.run(ws, coarse_draft, ["figure"])
        self.assertEqual([f for f in rep_coarse["findings"] if f["check"] == "figure" and f["level"] == "ok"], [])
        exact_coarse = self.base / "coarse_ok.txt"
        exact_coarse.write_text("Monthly gross is $4,333.\n", encoding="utf-8")
        rep_ok, _ = checkrun.run(ws, exact_coarse, ["figure"])
        self.assertEqual([f["text"] for f in rep_ok["findings"] if f["check"] == "figure" and f["level"] == "ok"], ["$4,333"])
        # >28-digit division keeps every integer and rounded digit; chained squaring capped cleanly
        with D.Evaluator(ws) as ev:
            d1 = ev.derived("derived/div1", rec={"id": "derived/div1", "type": "derived", "retired": False,
                            "fences": [], "fields": {"expression": "100000000000000000000000000001 / 1"}})
            d2 = ev.derived("derived/div2", rec={"id": "derived/div2", "type": "derived", "retired": False,
                            "fences": [], "fields": {"expression": "100000000000000000000000000000 / 3", "round": "2"}})
        self.assertEqual(d1.value, Decimal("100000000000000000000000000001"))
        self.assertEqual(d2.stated, Decimal("33333333333333333333333333333.33"))
        D.add(ws, "p0", "10000000000", "Seed", why="invented")
        with self.assertRaisesRegex(D.DerivedError, "exceeds"):
            for k in range(1, 12):
                D.add(ws, f"p{k}", f"p{k - 1} * p{k - 1}", f"Step {k}", why="invented")
        # linear-time parsing on heavily space-padded malformed lines
        padded = "(" + " " * 20000 + "!"
        t0 = time.monotonic()
        self.assertIsNone(totals.amount(padded))
        self.assertEqual(D.numbers_in(padded), [])
        self.assertLess(time.monotonic() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()
