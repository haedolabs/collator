"""A reported schedule and an independently reconciled, invented household."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, ROOT, cli, expert_reconciliation as expert, package_tables, packages, relations, sources, workspace
from _helpers import PROFILES, TempCache, make_pdf
from test_household_cashflow import HouseholdFixture
from test_workbooks_and_joins import make_xlsx
import test_workbooks_and_joins as workbook_fixture


class ExpertReconciliationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def fixture(self, profile, **options):
        fx = HouseholdFixture(Path(tempfile.mkdtemp(dir=self.base)), profile, **options)
        workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
        path = fx.base / "schedule.txt"
        path.write_text("Gross outflows: $2,755\nChecking transfer T1: $2,000\n"
                        "Other address: 2755 Sample Street\nDate: 2090-04-01\n"
                        "Total: $2,755.76\nAmounts: $2,755 and $1\nTotal: ($2,755)\n", encoding="utf-8")
        meta = sources.add_paths(fx.ws, [path]).added[0]
        sid, scope = meta["id"], fx.request()
        req = {
            "scope": scope, "issue": "outflow-comparison", "figure": "external_outflows",
            "reported": {**{k: scope[k] for k in ("since", "until", "accounts")}, "currency": "USD",
                         "definition": "gross_outflows", "amount": "2755", "quote": "Gross outflows: $2,755",
                         "place": sid + "#l1"},
            "adjustments": [{"posting": "cash_rows/T1", "direction": "subtract", "place": sid + "#l2",
                             "quote": "Checking transfer T1: $2,000", "reason": "Remove the posted transfer."}],
            "reviewer": "Aster", "reason": "Compare the April schedules.",
        }
        return fx, req, meta

    def test_bridge_and_residual_and_cli(self):
        for profile in PROFILES:
            fx, req, meta = self.fixture(profile)
            before = fx.ws.records_log.read_bytes()
            out = expert.report(fx.ws, req)
            self.assertEqual((out["status"], out["calculated"], out["difference"], out["remainder"]),
                             ("reconciled", "755", "-2000", "0"), out)
            self.assertTrue(out["scope"]["for_export"])
            self.assertEqual(out["adjustments"][0]["amount"], "-2000")
            self.assertEqual(len(out["evidence"]), 2)
            self.assertEqual({e["sha256"] for e in out["evidence"]}, {meta["sha256"]})
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(cli.main(["expert-reconciliation", json.dumps(req), "--json", "-w", str(fx.ws.root)]), 0)
            self.assertEqual(json.loads(buf.getvalue()), out)
            unknown = expert.report(fx.ws, {**req, "adjustments": []})
            self.assertEqual((unknown["status"], unknown["remainder"]), ("unexplained", "-2000"))
            self.assertNotEqual(out["proof_sha256"], unknown["proof_sha256"])
            self.assertEqual(before, fx.ws.records_log.read_bytes())
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaises(CollatorError):
                expert.report(fx.ws, req)

    def test_scope_and_duplicate(self):
        fx, req, _ = self.fixture(PROFILES[0])
        for delta in ({"since": "2090-04-02"}, {"currency": "CAD"}, {"accounts": req["scope"]["accounts"][:1]},
                      {"definition": "gross_inflows"}):
            out = expert.report(fx.ws, {**req, "reported": {**req["reported"], **delta}})
            self.assertEqual((out["status"], out["difference"], out["remainder"]), ("not_comparable", None, None))
        for duplicate in ("cash_rows/T1", "cash_rows/T2", "invented/unknown"):
            out = expert.report(fx.ws, {**req, "adjustments": req["adjustments"] + [
                {**req["adjustments"][0], "posting": duplicate}]})
            self.assertEqual(out["status"], "blocked")
            self.assertIsNone(out["remainder"])

    def test_invalid_printed_amount_and_wrong_place(self):
        fx, req, meta = self.fixture(PROFILES[0])
        for line, quote, value in [(3, "2755", "2755"), (4, "2090", "2090"), (5, "$2,755", "2755"),
                                   (6, "Amounts: $2,755 and $1", "2755"), (7, "$2,755", "2755"),
                                   (2, req["reported"]["quote"], "2755")]:
            reported = {**req["reported"], "quote": quote, "amount": value, "place": meta["id"] + f"#l{line}"}
            out = expert.report(fx.ws, {**req, "reported": reported})
            self.assertEqual(out["status"], "blocked", quote)
            self.assertIsNone(out["reported"])
        rejected = expert.report(fx.ws, {**req, "adjustments": [{**req["adjustments"][0], "quote": "$2,000"}]})
        self.assertEqual(rejected["status"], "blocked")

    def test_separate_supplement_identifies_the_exact_schedule(self):
        for profile in PROFILES:
            fx, req, schedule = self.fixture(profile)
            name, sid = schedule["original_name"], schedule["id"]
            references = [name, sid, "old-" + name, name + ".bak", sid + "123", "old-" + sid, f'"Earlier {name}"']
            path = fx.base / "supplement.txt"
            lines = [ref + " includes Checking transfer T1: $2,000" for ref in references]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            supplement = sources.add_paths(fx.ws, [path]).added[0]["id"]

            def compare(index, quote=None):
                adjustment = {**req["adjustments"][0], "place": supplement + f"#l{index + 1}",
                              "quote": quote or lines[index]}
                return expert.report(fx.ws, {**req, "adjustments": [adjustment]})

            self.assertEqual(compare(0)["status"], "reconciled")
            for i in range(2, len(references)):
                self.assertEqual(compare(i)["status"], "blocked")
            self.assertEqual(compare(2, lines[2].removeprefix("old-"))["status"], "blocked")
            other = fx.base / "another-edition" / name
            other.parent.mkdir()
            other.write_text("Another invented edition, with different entries.", encoding="utf-8")
            second = sources.add_paths(fx.ws, [other], fences=["health"]).added[0]
            masked = compare(0)
            self.assertEqual(masked["status"], "blocked")
            self.assertEqual(masked, compare(2))
            self.assertNotIn(second["id"], json.dumps(masked))
            self.assertEqual(compare(1)["status"], "reconciled")
            self.assertEqual(expert.report(fx.ws, req)["status"], "reconciled")

    def test_multiline_schedule_partial_explanation(self):
        fx, req, _ = self.fixture(PROFILES[0])
        path = fx.base / "revised.txt"
        path.write_text("Reported gross outflows:\n$2,760\nChecking transfer T1: $2,000\n", encoding="utf-8")
        sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
        req["reported"].update(place=sid + "#l1", quote="Reported gross outflows: $2,760", amount="2760")
        req["adjustments"][0]["place"] = sid + "#l3"
        out = expert.report(fx.ws, req)
        self.assertEqual((out["status"], out["difference"], out["remainder"]), ("unexplained", "-2005", "-5"))
        self.assertEqual({e["place"] for e in out["evidence"]}, {sid + "#l1-2", sid + "#l3"})
        self.assertEqual(out["reported"]["places"], [sid + "#l1-2"])

    @unittest.skipUnless(sys.platform == "darwin", "PDF reading requires macOS")
    def test_reported_quote_links_both_pages(self):
        fx, req, _ = self.fixture(PROFILES[0])
        path = make_pdf(fx.base / "schedule.pdf", [["Gross outflows:"], ["USD $2,755"]])
        sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
        req["reported"].update(place=sid + "#p1:l1", quote="Gross outflows: USD $2,755")
        report = expert.report(fx.ws, {**req, "adjustments": []})
        places = [sid + "#p1:l1", sid + "#p2:l1"]
        self.assertEqual(report["reported"]["places"], places)
        self.assertEqual([e["place"] for e in report["evidence"]], places)

    def test_currency_in_print_controls_the_transcription(self):
        fx, req, _ = self.fixture(PROFILES[0])
        path = fx.base / "currency.txt"
        lines = ["USD $2,755", "$2,755 CAD", "$2,755", "EUR 2,755", "€2,755 USD"]
        path.write_text("\n".join(lines), encoding="utf-8")
        sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
        for line, currency, expected in [(1, "EUR", "blocked"), (1, "CAD", "blocked"), (1, "USD", "unexplained"),
                                         (2, "USD", "blocked"), (2, "CAD", "not_comparable"), (3, "EUR", "blocked"),
                                         (3, "CAD", "not_comparable"), (4, "EUR", "not_comparable"),
                                         (5, "USD", "blocked"), (5, "EUR", "blocked")]:
            with self.subTest(line=line, currency=currency):
                req["reported"].update(place=sid + f"#l{line}", quote=lines[line - 1], currency=currency)
                out = expert.report(fx.ws, {**req, "adjustments": []})
                self.assertEqual(out["status"], expected)
                if expected == "blocked":
                    self.assertIsNone(out["reported"])

    def test_missing_statement_keeps_verified_schedule_for_revision(self):
        for profile in PROFILES:
            fx, req, meta = self.fixture(profile)
            req["scope"]["until"] = req["reported"]["until"] = "2090-05-31"
            req["adjustments"] = []
            old = expert.report(fx.ws, req)
            self.assertEqual((old["status"], old["issue"], old["reported"]["amount"]),
                             ("blocked", req["issue"], "2755"))
            self.assertEqual((old["calculated"], old["difference"], old["remainder"]), (None, None, None))
            self.assertEqual((old["reviewer"], old["reason"]), (None, None))
            for value in (req["reviewer"], req["reason"]):
                self.assertNotIn(value, json.dumps(old))
            self.assertTrue(any(f.get("since") == "2090-05-01" for f in old["findings"]))
            sources.set_fences(fx.ws, meta["id"], add=["health"], why="Withhold the invented schedule.")
            withheld = expert.report(fx.ws, req)
            self.assertNotIn(meta["id"], json.dumps(withheld))
            self.assertIsNone(withheld["issue"])
            self.assertTrue(all(f["kind"] == "record" for f in withheld["findings"]))
            sources.set_fences(fx.ws, meta["id"], remove=["health"], why="Permit the invented schedule again.")
            plan = json.loads(json.dumps(fx.plan))
            plan.update(since="2090-05-01", until="2090-05-31")
            for source, balance in zip(plan["sources"], (7995, 1750)):
                account = source["series"]
                path = fx.base / (account + "-may.txt")
                path.write_text(f"Account: {account}\nOpening: {balance}\nClosing: {balance}\n"
                                "Increases: 0\nDecreases: 0\nCount: 0\n", encoding="utf-8")
                source.update(source=sources.add_paths(fx.ws, [path]).added[0]["id"],
                              since=plan["since"], until=plan["until"])
            fx.add_inventory(plan)
            new = expert.report(fx.ws, req)
            self.assertEqual((new["issue"], new["reported"]), (old["issue"], old["reported"]))
            self.assertEqual((new["status"], new["difference"]), ("unexplained", "-2000"))
            self.assertNotEqual(old["proof_sha256"], new["proof_sha256"])

    def test_visibility_and_hash_failures(self):
        for profile in PROFILES:
            fx, req, meta = self.fixture(profile)
            req["reviewer"] = "private " + meta["id"]
            for sid in (meta["id"], fx.sources["Savings"]):
                sources.set_fences(fx.ws, sid, add=["health"], why="Withhold an invented schedule.")
                out = expert.report(fx.ws, req)
                self.assertEqual(out["status"], "blocked")
                for value in (sid, req["issue"], req["reviewer"], req["reason"], req["adjustments"][0]["quote"]):
                    self.assertNotIn(value, json.dumps(out))
                sources.set_fences(fx.ws, sid, remove=["health"], why="Release the invented schedule.")
            original = sources.verified_original(fx.ws, meta)
            original.chmod(0o600)
            original.write_bytes(b"Different schedule")
            out = expert.report(fx.ws, req)
            self.assertEqual(out["status"], "blocked")
            self.assertNotIn(meta["id"], json.dumps(out))

    def test_row_cell_and_cached_workbook_amount(self):
        fx, req, _ = self.fixture(PROFILES[0])
        csv_path = fx.base / "expert.csv"
        csv_path.write_text("Caption,Amount\nGross outflows,2755\nChecking transfer T1,2000\n", encoding="utf-8")
        sid = sources.add_paths(fx.ws, [csv_path]).added[0]["id"]
        req["adjustments"][0].update(place=sid + "#row:2", quote="Checking transfer T1,2000")
        for fragment, quote in (("#row:1/col:Amount", "2755"), ("#row:1", "Gross outflows,2755")):
            req["reported"].update(place=sid + fragment, quote=quote)
            self.assertEqual(expert.report(fx.ws, req)["status"], "reconciled")
        path = fx.base / "expert.xlsx"
        for cell, quote, basis in [('<c r="C2"><v>161.4</v></c>', "161.4", "stored_numeric_token"),
                                   ('<c r="C2"><f>80.7*2</f><v>161.4</v></c>', "161.4", None),
                                   ('<c r="C2" t="inlineStr"><is><t>$161.40</t></is></c>', "$161.40", "literal_text")]:
            contents = workbook_fixture.SHEET1.replace('<c r="C2"><v>161.4</v></c>', cell)
            with patch.object(workbook_fixture, "SHEET1", contents):
                make_xlsx(path)
            sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
            req["reported"].update(place=sid + "#row:1/col:amount", amount=quote, quote=quote)
            report = expert.report(fx.ws, {**req, "adjustments": []})
            self.assertEqual(report["status"], "unexplained" if basis else "blocked")
            if basis:
                self.assertEqual(report["reported"]["workbook_cell"], {"sheet": "Payments", "cell": "C2", "basis": basis})

    def test_mixed_workbook_sparse_physical_cells_and_review(self):
        fx, req, _ = self.fixture(PROFILES[0])
        sheet = """<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
          <row r="3"><c r="C3" t="inlineStr"><is><t>Amount</t></is></c>
          <c r="D3" t="inlineStr"><is><t>Currency</t></is></c>
          <c r="E3" t="inlineStr"><is><t>Posting</t></is></c>
          <c r="H3" t="inlineStr"><is><t>Check</t></is></c></row>
          <row r="7"><c r="C7"/></row>
          <row r="9"><c r="C9" s="1"><v>2755</v></c><c r="D9" t="inlineStr"><is><t>USD</t></is></c>
          <c r="H9"><f>1+1</f><v>2</v></c></row>
          <row r="40"><c r="C40"><v>2000</v></c><c r="E40" t="inlineStr"><is><t>T1</t></is></c></row>
          </sheetData></worksheet>"""
        styles = """<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <cellXfs><xf numFmtId="0"/><xf numFmtId="4"/></cellXfs></styleSheet>"""

        def check(xml, formats=styles, quote="2755", currency="USD", adjustment=False):
            path = fx.base / "sparse.xlsx"
            with zipfile.ZipFile(path, "w") as book:
                for name, content in [
                    ("xl/workbook.xml", workbook_fixture.WORKBOOK), ("xl/_rels/workbook.xml.rels", workbook_fixture.RELS),
                    ("xl/sharedStrings.xml", workbook_fixture.SHARED), ("xl/styles.xml", formats),
                    ("xl/worksheets/sheet1.xml", workbook_fixture.SHEET1), ("xl/worksheets/sheet2.xml", xml),
                ]:
                    book.writestr(name, content)
            sources.add_paths(fx.ws, [path])
            sid = "src-" + sources.sha256_file(path)[:12]
            req["reported"].update(place=sid + "#row:2/col:Amount", quote=quote, amount=quote, currency=currency)
            req["adjustments"][0].update(place=sid + "#row:3/col:Amount", quote="2000")
            return expert.report(fx.ws, {**req, "adjustments": req["adjustments"] if adjustment else []})

        out = check(sheet, adjustment=True)
        self.assertEqual(out["status"], "reconciled", out)
        self.assertEqual(out["reported"]["workbook_cell"], {"sheet": "Notes", "cell": "C9", "basis": "stored_numeric_token"})
        adjustment, = out["adjustments"]
        self.assertEqual(adjustment["workbook_cell"]["cell"], "C40")
        self.assertIn("stored workbook decimal", out["reported"]["assessment"])
        self.assertTrue(any(p.endswith("/col:Posting") for p in adjustment["places"]))
        self.assertTrue(any(p.endswith("/col:Currency") for p in out["reported"]["places"]))
        literal = check(sheet.replace('s="1"><v>2755</v>', 't="inlineStr"><is><t>$2755</t></is>'), quote="$2755")
        self.assertEqual(literal["reported"]["workbook_cell"]["basis"], "literal_text")
        self.assertEqual(check(sheet, currency="CAD")["status"], "blocked")
        self.assertEqual(check(sheet, quote="2,755")["status"], "blocked")
        for old, new in [
            ('<v>2755</v>', '<f>2755</f><v>2755</v>'), ('<v>2755</v>', '<f t="shared"/><v>2755</v>'),
            ('<v>2755</v>', '<v>2755</v><v>1</v>'), ('<v>2755</v>', '<v>2.755E3</v>'),
            ('<is><t>USD</t></is>', '<f>"USD"</f><is><t>USD</t></is>'),
            ('<is><t>Amount</t></is>', '<f>"Amount"</f><is><t>Amount</t></is>'),
            ('<is><t>T1</t></is>', '<f>"T1"</f><is><t>T1</t></is>'),
            ('<is><t>T1</t></is>', '<is><f>"T1"</f><t>T1</t></is>'),
            ('<t>Check</t>', '<t>Amount</t>'), ('</sheetData>', '</sheetData><mergeCells><mergeCell ref="B9:D9"/></mergeCells>'),
            ('<f>1+1</f>', '<f t="array" ref="C9:H9">1+1</f>'),
            ('<v>2755</v></c>', '<v>2755</v></c><c r="C9"><v>2755</v></c>'),
        ]:
            with self.subTest(change=new):
                self.assertEqual(check(sheet.replace(old, new), adjustment=True)["status"], "blocked")
        for fmt in ("14", "10", "49", "164"):
            self.assertEqual(check(sheet, styles.replace('numFmtId="4"', f'numFmtId="{fmt}"'))["status"], "blocked")
        for fmt, expected in [("#,##0.00", "unexplained"), ("#,##0,", "blocked"), ("0%", "blocked")]:
            custom = styles.replace('numFmtId="4"', 'numFmtId="164"').replace(
                "<cellXfs>", f'<numFmts><numFmt numFmtId="164" formatCode="{fmt}"/></numFmts><cellXfs>')
            self.assertEqual(check(sheet, custom)["status"], expected)
        for token in ("1234567890123456", "0.1234567890123456"):
            self.assertEqual(check(sheet.replace("<v>2755</v>", f"<v>{token}</v>"), quote=token)["status"], "blocked")

    def test_negative_currency_affixed_and_space_thousands_blocked(self):
        fx, req, _ = self.fixture(PROFILES[0])
        rejected_cases = [
            ("-USD 2,755", "USD"),
            ("-USD $2,755", "USD"),
            ("-usd $2,755", "USD"),
            ("2,755 USD-", "USD"),
            ("2,755€-", "EUR"),
            ("(USD $2,755 USD)", "USD"),
            ("(USD 2,755)", "USD"),
            ("-EUR €2,755", "EUR"),
            ("2,755 EUR €-", "EUR"),
            ("$1 250.00 USD", "USD"),
            ("€1 250.00 EUR", "EUR"),
            ("-1 250.00 USD", "USD"),
            ("$1 250.00.", "USD"),
            ("€1 250.00€", "EUR"),
            ("Total: $1,234 567.89 USD", "USD"),
            ("$1,234 567.89 USD", "USD"),
            ("Total: 1,234 567.89 USD", "USD"),
            ("Total: $1 234,567.89 USD", "USD"),
            ("Total: $1,234 567 890.12 USD", "USD"),
        ]
        for text, currency in rejected_cases:
            with self.subTest(text=text, currency=currency):
                self.assertEqual(expert._money(text, text, currency), [])
        for text, currency, expected in [
            ("USD -2,755", "USD", Decimal("-2755")),
            ("USD ($2,755)", "USD", Decimal("-2755")),
            ("($2,755) USD", "USD", Decimal("-2755")),
            ("€-2,755", "EUR", Decimal("-2755")),
            ("2,755-€", "EUR", Decimal("-2755")),
            ("Gross outflows: USD 2,755", "USD", Decimal("2755")),
            ("Total: $2,755 (50%)", "USD", Decimal("2755")),
        ]:
            with self.subTest(valid=text, currency=currency):
                self.assertEqual(expert._money(text, text, currency), [expected])
        path = fx.base / "neg-currency.txt"
        path.write_text(
            "Gross outflows: -USD 2,755\n"
            "Gross outflows: 2,755 USD-\n"
            "Gross outflows: (USD $2,755 USD)\n"
            "Gross outflows: $1 250.00 USD\n"
            "Gross outflows: $1,234 567.89 USD\n",
            encoding="utf-8",
        )
        sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
        for line, quote, amount in [
            (1, "Gross outflows: -USD 2,755", "2755"),
            (2, "Gross outflows: 2,755 USD-", "2755"),
            (3, "Gross outflows: (USD $2,755 USD)", "2755"),
            (4, "Gross outflows: $1 250.00 USD", "250.00"),
            (5, "Gross outflows: $1,234 567.89 USD", "567.89"),
        ]:
            with self.subTest(line=line, quote=quote):
                reported = {**req["reported"], "place": sid + f"#l{line}", "quote": quote, "amount": amount}
                out = expert.report(fx.ws, {**req, "reported": reported})
                self.assertEqual(out["status"], "blocked", out)
                self.assertIsNone(out["reported"])

    def test_adjustment_identification_rejects_bare_auto_ids_and_conflicting_fields(self):
        fx, req, _ = self.fixture(PROFILES[0])
        schedule = fx.base / "conflicting.txt"
        lines = [
            "Gross outflows: $2,755",
            "2090-04-28 Brokerage transfer T999: $2,000",
            "2090-04-28 Checking transfer T1: $2,000",
            "04/28/2090 Checking transfer T1: $2,000",
            "2090-04-10 Brokerage transfer T1: $2,000",
            "2090-04-10 Reserve account transfer T1: $2,000",
            "2090-04-10 Checking transfer T999: $2,000",
            "2090-04-10 Checking transfer cash_rows/T2: $2,000",
            "Transfer: $2,000",
            "2090-04-10 Checking transfer T1: $2,000",
            "2090-04-10 transfer: $2,000",
            "Checking to Savings transfer T1: $2,000",
        ]
        schedule.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sid = sources.add_paths(fx.ws, [schedule]).added[0]["id"]
        req["reported"].update(place=sid + "#l1", quote=lines[0])
        for idx in range(1, 9):
            with self.subTest(rejected=lines[idx]):
                adj = {**req["adjustments"][0], "place": sid + f"#l{idx + 1}", "quote": lines[idx]}
                out = expert.report(fx.ws, {**req, "adjustments": [adj]})
                self.assertEqual(out["status"], "blocked", out)
        for idx in range(9, len(lines)):
            with self.subTest(accepted=lines[idx]):
                adj = {**req["adjustments"][0], "place": sid + f"#l{idx + 1}", "quote": lines[idx]}
                out = expert.report(fx.ws, {**req, "adjustments": [adj]})
                self.assertEqual(out["status"], "reconciled", out)

        # Auto-numbered rows without an id column (cash_rows/1..4) must not self-identify from digits in $2,000.
        auto_base = Path(tempfile.mkdtemp(dir=self.base))
        auto_ws = workspace.init(auto_base / "auto-household", PROFILES[0])
        workspace.set_fence_policy(auto_ws.root, "financial", ["local", "ai"])
        packages.install(auto_ws, ROOT / "packages/accounting")
        packages.install(auto_ws, ROOT / "packages/statement-ledger")
        accts_csv = auto_base / "accounts.csv"
        accts_csv.write_text(
            "id,account,currency,name,type,statement_sign,entity\n"
            "C,Checking,USD,Household checking,checking,1,\n"
            "S,Savings,USD,Household savings,savings,1,\n",
            encoding="utf-8",
        )
        package_tables.import_table(auto_ws, "statement-ledger", "accounts", accts_csv,
                                    table="cash_accounts", why="Invented accounts.")
        chk = auto_base / "Checking.txt"
        chk.write_text(
            "Account: Checking\n2090-04-10 -5 fee SERVICE FEE\n2090-04-10 -2000 transfer TRANSFER DEBIT\n"
            "Opening: 10000\nClosing: 7995\nIncreases: 0\nDecreases: 2005\nCount: 2\n",
            encoding="utf-8",
        )
        sav = auto_base / "Savings.txt"
        sav.write_text(
            "Account: Savings\n2090-04-10 2000 transfer TRANSFER CREDIT\n2090-04-12 -750 rent RENT PAYMENT\n"
            "Opening: 500\nClosing: 1750\nIncreases: 2000\nDecreases: 750\nCount: 2\n",
            encoding="utf-8",
        )
        chk_sid = sources.add_paths(auto_ws, [chk]).added[0]["id"]
        sav_sid = sources.add_paths(auto_ws, [sav]).added[0]["id"]
        layout = {
            "entry": r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>.+)",
            "context": {"account": r"Account: (?P<value>.+)"}, "ignore": [],
            "controls": {name: name.title() + r": (?P<value>[-.\d]+)"
                         for name in ("opening", "closing", "increases", "decreases", "count")},
        }
        captures = {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"}
        inv_path = auto_base / "inventory.json"
        inv_path.write_text(json.dumps({
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {"Checking": {"account": "Checking", "currency": "USD"},
                         "Savings": {"account": "Savings", "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [
                {"source": chk_sid, "series": "Checking", "since": "2090-04-01", "until": "2090-04-30",
                 "map": captures, "set": {"account": "Checking", "currency": "USD"}, "layout": layout},
                {"source": sav_sid, "series": "Savings", "since": "2090-04-01", "until": "2090-04-30",
                 "map": captures, "set": {"account": "Savings", "currency": "USD"}, "layout": layout},
            ],
        }), encoding="utf-8")
        sources.add_paths(auto_ws, [inv_path])
        auto_csv = auto_base / "auto.csv"
        auto_csv.write_text(
            "date,account,currency,amount,kind,description\n"
            "2090-04-10,Checking,USD,-5,fee,SERVICE FEE\n"
            "2090-04-10,Checking,USD,-2000,transfer,TRANSFER DEBIT\n"
            "2090-04-10,Savings,USD,2000,transfer,TRANSFER CREDIT\n"
            "2090-04-12,Savings,USD,-750,rent,RENT PAYMENT\n",
            encoding="utf-8",
        )
        package_tables.import_table(auto_ws, "accounting", "transactions", auto_csv,
                                    table="auto_rows", why="Auto-numbered invented rows.")
        relations.relate(auto_ws, "transfer_pair", "auto_rows/2", "auto_rows/3",
                         why="Confirmed invented auto-numbered transfer.")
        auto_sched = auto_base / "auto-schedule.txt"
        auto_lines = [
            "Gross outflows: $2,755",
            "Item: $2,000",
            "2 items: $2,000",
            "Transfer: $2,000",
            "Posting #2: $2,000",
            "auto_rows/2: $2,000",
        ]
        auto_sched.write_text("\n".join(auto_lines) + "\n", encoding="utf-8")
        asid = sources.add_paths(auto_ws, [auto_sched]).added[0]["id"]
        scope = HouseholdFixture.request()
        base_req = {
            "scope": scope, "issue": "auto-id-check", "figure": "external_outflows",
            "reported": {**{k: scope[k] for k in ("since", "until", "accounts")}, "currency": "USD",
                         "definition": "gross_outflows", "amount": "2755", "quote": auto_lines[0],
                         "place": asid + "#l1"},
            "reviewer": "Aster", "reason": "Verify auto-numbered identification.",
        }
        for line, quote in [(2, "$2,000"), (2, "Item: $2,000"), (3, "2 items: $2,000"), (4, "Transfer: $2,000")]:
            with self.subTest(auto_rejected=quote):
                adj = {"posting": "auto_rows/2", "direction": "subtract", "place": asid + f"#l{line}",
                       "quote": quote, "reason": "Attempt uncorroborated adjustment."}
                out = expert.report(auto_ws, {**base_req, "adjustments": [adj]})
                self.assertEqual(out["status"], "blocked", out)
        for line, quote in [(5, "Posting #2: $2,000"), (6, "auto_rows/2: $2,000")]:
            with self.subTest(auto_accepted=quote):
                adj = {"posting": "auto_rows/2", "direction": "subtract", "place": asid + f"#l{line}",
                       "quote": quote, "reason": "Explicitly delimited posting ID."}
                out = expert.report(auto_ws, {**base_req, "adjustments": [adj]})
                self.assertEqual(out["status"], "reconciled", out)

    def test_vertical_merged_currency_identity_and_base_style_blocked(self):
        fx, req, _ = self.fixture(PROFILES[0])
        base_sheet = """<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
          <row r="3"><c r="C3" t="inlineStr"><is><t>Amount</t></is></c>
          <c r="D3" t="inlineStr"><is><t>Currency</t></is></c>
          <c r="E3" t="inlineStr"><is><t>Posting</t></is></c></row>
          <row r="8"><c r="C8"><v>100</v></c><c r="D8" t="inlineStr"><is><t>CAD</t></is></c></row>
          <row r="9"><c r="C9"><v>2755</v></c><c r="D9"/></row>
          <row r="39"><c r="C39"><v>50</v></c><c r="E39" t="inlineStr"><is><t>T999</t></is></c></row>
          <row r="40"><c r="C40"><v>2000</v></c><c r="E40" t="inlineStr"><is><t>T1</t></is></c></row>
          </sheetData>{extra}</worksheet>"""
        plain_styles = """<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
          <cellStyleXfs><xf numFmtId="0"/></cellStyleXfs>
          <cellXfs><xf numFmtId="0"/><xf numFmtId="4"/></cellXfs></styleSheet>"""

        def run(xml, styles_xml=plain_styles, *, reported_row=3, adj_row=5, adjustment=False):
            path = fx.base / "vertical-merge.xlsx"
            with zipfile.ZipFile(path, "w") as book:
                for name, content in [
                    ("xl/workbook.xml", workbook_fixture.WORKBOOK), ("xl/_rels/workbook.xml.rels", workbook_fixture.RELS),
                    ("xl/sharedStrings.xml", workbook_fixture.SHARED), ("xl/styles.xml", styles_xml),
                    ("xl/worksheets/sheet1.xml", workbook_fixture.SHEET1), ("xl/worksheets/sheet2.xml", xml),
                ]:
                    book.writestr(name, content)
            sources.add_paths(fx.ws, [path])
            sid = "src-" + sources.sha256_file(path)[:12]
            reported = {**req["reported"], "place": sid + f"#row:{reported_row}/col:Amount", "quote": "2755",
                        "amount": "2755", "currency": "USD"}
            adjs = [{**req["adjustments"][0], "place": sid + f"#row:{adj_row}/col:Amount", "quote": "2000"}] if adjustment else []
            return expert.report(fx.ws, {**req, "reported": reported, "adjustments": adjs})

        # Baseline with Normal base style (cellStyleXfs[0] numFmtId=0, omitted xfId) works.
        self.assertEqual(run(base_sheet.format(extra=""), adjustment=True)["status"], "reconciled")

        # vertically merged Currency cell (empty continuation <c r="D9"/> or omitted D9) must block.
        merged_cur = base_sheet.format(extra='<mergeCells><mergeCell ref="D8:D9"/></mergeCells>')
        self.assertEqual(run(merged_cur, adjustment=True)["status"], "blocked")
        omitted_cur = merged_cur.replace('<c r="D9"/>', "")
        self.assertEqual(run(omitted_cur, adjustment=True)["status"], "blocked")

        # vertically merged Posting/identity cell (empty continuation or omitted E40) must block.
        merged_id = base_sheet.replace('<c r="E40" t="inlineStr"><is><t>T1</t></is></c>', '<c r="E40"/>').format(
            extra='<mergeCells><mergeCell ref="E39:E40"/></mergeCells>',
        )
        self.assertEqual(run(merged_id, adjustment=True)["status"], "blocked")

        # display-altering base style in cellStyleXfs[0] with omitted xfId must block.
        for styles_xml in [
            """<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
               <numFmts><numFmt numFmtId="164" formatCode="0%"/></numFmts>
               <cellStyleXfs><xf numFmtId="164"/></cellStyleXfs>
               <cellXfs><xf numFmtId="0"/></cellXfs></styleSheet>""",
            """<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
               <numFmts><numFmt numFmtId="164" formatCode="#,##0,"/></numFmts>
               <cellStyleXfs><xf numFmtId="164"/></cellStyleXfs>
               <cellXfs><xf numFmtId="0"/></cellXfs></styleSheet>""",
            """<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
               <cellStyleXfs><xf numFmtId="10"/></cellStyleXfs>
               <cellXfs><xf numFmtId="0"/></cellXfs></styleSheet>""",
        ]:
            with self.subTest(styles=styles_xml):
                self.assertEqual(run(base_sheet.format(extra=""), styles_xml)["status"], "blocked")

    def test_duplicate_csv_currency_header_blocks_mismatched_currency(self):
        fx, req, _ = self.fixture(PROFILES[0])
        for header, second_currency, expected in [
            ("Caption,Amount,Currency,Currency", "CAD", "blocked"),
            ("Caption,Amount,Currency Code,Currency Code", "EUR", "blocked"),
            ("Caption,Amount,Currency,Currency", "USD", "unexplained"),
        ]:
            with self.subTest(header=header, second_currency=second_currency):
                path = fx.base / f"dup-{second_currency}.csv"
                path.write_text(f"{header}\nGross outflows,2755,,{second_currency}\n", encoding="utf-8")
                sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
                reported = {**req["reported"], "place": sid + "#row:1/col:Amount", "quote": "2755", "currency": "USD"}
                out = expert.report(fx.ws, {**req, "reported": reported, "adjustments": []})
                self.assertEqual(out["status"], expected, out)
                if expected == "blocked":
                    self.assertIsNone(out["reported"])

    def test_not_comparable_omits_orphan_adjustment_evidence(self):
        fx, req, meta = self.fixture(PROFILES[0])
        req["reported"]["since"] = "2090-04-02"
        out = expert.report(fx.ws, req)
        self.assertEqual(out["status"], "not_comparable", out)
        self.assertEqual(out["adjustments"], [])
        self.assertEqual([e["place"] for e in out["evidence"]], [meta["id"] + "#l1"])
        # Invalid adjustments still fail validation even when not comparable.
        bad = expert.report(fx.ws, {**req, "adjustments": [{**req["adjustments"][0], "quote": "$2,000"}]})
        self.assertEqual(bad["status"], "blocked", bad)
