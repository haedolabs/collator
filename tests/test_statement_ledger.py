"""Statement-ordered ledger contracts over entirely invented account records."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import (
    ROOT, activity_report, cli, daily_balances, household_cashflow, package_tables, packages, records, sources,
    statement_ledger, statement_register, totals, workspace,
)
from _helpers import PROFILES, TempCache


class Fixture:
    def __init__(self, base, profile, *, fenced_may=False):
        self.ws = workspace.init(base / profile, profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.base = base
        self.sources = {}
        self.inventories = {}

        entities = base / f"entities-{profile}.csv"
        entities.write_text("entity,name,kind\naster,Aster Vale,person\n", encoding="utf-8")
        package_tables.import_table(
            self.ws, "statement-ledger", "entities", entities, table="ledger_entities", why="invented ledger entities",
        )
        accounts = base / f"accounts-{profile}.csv"
        accounts.write_text(
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
            "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,,,\n"
            "Card,USD,Everyday card,credit_card,-1,aster,Invented Card,x9012,,,\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "accounts", accounts, table="ledger_accounts", why="invented ledger accounts",
        )

        rows = [
            ["A3", "2090-04-11", "Checking", "USD", "50.00", "DEPOSIT 103", "Aster"],
            ["A1", "2090-04-12", "Checking", "USD", "-12.50", "MARKET 104", "Aster"],
            ["A4", "2090-04-13", "Checking", "USD", "-1.00", "FEE 103", "Aster"],
            ["A2", "2090-04-12", "Checking", "USD", "-2.00", "FEE 104", "Aster"],
            ["M1", "2090-05-05", "Checking", "USD", "-5.00", "REPEAT 1", "Aster"],
            ["M2", "2090-05-05", "Checking", "USD", "-5.00", "REPEAT 1", "Aster"],
            ["M3", "2090-05-08", "Checking", "USD", "-3.00", "UNMATCHED 1", "Aster"],
            ["O1", "2090-05-20", "Outside", "USD", "-1.00", "OUTSIDE 1", "Aster"],
            ["C1", "2090-06-15", "Card", "USD", "20.00", "CARD 1", "Aster"],
            ["C2", "2090-06-16", "Card", "USD", "-5.00", "REFUND 1", "Aster"],
        ]
        ledger = base / f"working-{profile}.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            + "".join(",".join(row) + "\n" for row in rows),
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented statement rows",
        )
        self.working_name = ledger.name

        april = (
            "Account: Checking\n"
            "2090-04-12 -12.50 MARKET 104 / 2090-04-12 -2.00 FEE 104\n"
            "2090-04-11 50.00 DEPOSIT 103 / 2090-04-13 -1.00 FEE 103\n"
            "Increases: 50.00\nDecreases: 15.50\nCount: 4\nOpening: 100.00\nClosing: 134.50\n"
        )
        may = (
            "Account: Checking\n"
            "2090-05-05 -5.00 REPEAT 1\n"
            "2090-05-05 -5.00 REPEAT 1\n"
            "2090-05-07 -8.00 MISSING 1\n"
            "Increases: 0.00\nDecreases: 18.00\nCount: 3\nOpening: 200.00\nClosing: 182.00\n"
        )
        june = (
            "Account: Card\n"
            "2090-06-15 -20.00 CARD 1\n"
            "2090-06-16 5.00 REFUND 1\n"
            "Increases: 5.00\nDecreases: 20.00\nCount: 2\nOpening: -100.00\nClosing: -115.00\n"
        )
        self.sources["april"] = self.register("checking-2090-04.txt", april)
        self.sources["may"] = self.register(
            "checking-2090-05.txt", may, fences=["financial"] if fenced_may else [],
        )
        self.sources["june"] = self.register("card-2090-06.txt", june)
        self.inventories["april"] = self.register_inventory(
            "april-inventory.json", "2090-04-01", "2090-04-30", "checking", "Checking", self.sources["april"],
            self.april_layout(),
        )
        self.inventories["may"] = self.register_inventory(
            "may-inventory.json", "2090-05-01", "2090-05-31", "checking", "Checking", self.sources["may"],
            self.layout(),
        )
        self.inventories["june"] = self.register_inventory(
            "june-inventory.json", "2090-06-01", "2090-06-30", "card", "Card", self.sources["june"],
            self.layout(), amount_sign=-1,
        )

    def register(self, name, text, fences=()):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(self.ws, [path], fences=list(fences)).added[0]["id"]

    @staticmethod
    def layout():
        amount = r"(?P<value>[-.\d]+)"
        return {
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+)",
            "ignore": [],
            "context": {"account": r"Account: (?P<value>.+)"},
            "controls": {
                "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                "count": "Count: " + amount, "opening": "Opening: " + amount, "closing": "Closing: " + amount,
            },
        }

    def april_layout(self):
        layout = self.layout()
        layout["entry"] = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+) / .*"
        layout["line_groups"] = {
            "additional_postings": [{
                "name": "additional",
                "entry": r".* / (?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+)",
            }],
        }
        return layout

    def register_inventory(self, name, since, until, series, account, source, layout, amount_sign=1):
        plan = {
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": since, "until": until,
            "coverage": {series: {"account": account, "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [{
                "source": source, "series": series, "since": since, "until": until,
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": account, "currency": "USD"}, "layout": layout, "amount_sign": amount_sign,
            }],
        }
        path = self.base / name
        path.write_text(json.dumps(plan), encoding="utf-8")
        return sources.add_paths(self.ws, [path]).added[0]["id"]

    @staticmethod
    def request(**changes):
        request = {"since": "2090-04-01", "until": "2090-06-30"}
        request.update(changes)
        return request


class StatementLedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cache = TempCache().__enter__()
        cls.base = Path(cls.tmp.name)
        cls.fixtures = {profile: Fixture(cls.base, profile) for profile in PROFILES}

    @classmethod
    def tearDownClass(cls):
        cls.cache.__exit__()
        cls.tmp.cleanup()

    def both(self, check):
        for profile, fixture in self.fixtures.items():
            with self.subTest(profile=profile):
                check(fixture)

    @staticmethod
    def row(result, identifier):
        return next(row for row in result["rows"] if row["id"] == "invented_ledger/" + identifier)

    @staticmethod
    def period(result, row):
        return next(period for period in result["periods"] if period["account_period"] == row["account_period"])

    def assert_running_closing(self, result, identifiers):
        members = sorted((self.row(result, identifier) for identifier in identifiers), key=lambda row: row["sequence"])
        period = self.period(result, members[0])
        value = totals.amount(period["opening"]["printed"])
        total = totals.exact_sum([value, *(totals.amount(row["statement_amount"]) for row in members)])
        self.assertEqual(format(total, "f"), period["closing"]["printed"])

    def test_printed_order_shared_places_exact_amounts_and_running_closing(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            result = statement_ledger.ledger(fx.ws, fx.request())
            self.assertEqual(result["schema"], "factualfilings.statement-ledger/0.1")
            self.assertEqual(result["order"], ["account_period", "page", "sequence"])
            self.assertEqual(result["coverage"], {
                "visible": 10, "withheld": 0, "matched": 8, "unmatched": 1, "no_inventory": 1,
            })
            april = sorted((self.row(result, key) for key in ("A1", "A2", "A3", "A4")),
                           key=lambda row: row["sequence"])
            self.assertEqual([row["id"] for row in april],
                             ["invented_ledger/A1", "invented_ledger/A2", "invented_ledger/A3", "invented_ledger/A4"])
            self.assertEqual([row["sequence"] for row in april], [1, 2, 3, 4])
            self.assertEqual([row["date"] for row in april],
                             ["2090-04-12", "2090-04-12", "2090-04-11", "2090-04-13"])
            self.assertEqual(len({april[0]["place"], april[1]["place"]}), 1)
            self.assertEqual(len({april[2]["place"], april[3]["place"]}), 1)
            self.assertTrue(all(row["sequence_basis"] == "statement" for row in april))
            self.assertTrue(all(row["source"] == fx.sources["april"] for row in april))
            self.assertTrue(all(row["file_name"] == "checking-2090-04.txt" for row in april))
            self.assertEqual(self.row(result, "A1")["statement_amount"], "-12.50")
            self.assert_running_closing(result, ("A1", "A2", "A3", "A4"))
            card = [self.row(result, "C1"), self.row(result, "C2")]
            self.assertEqual([(row["amount"], row["statement_amount"], row["statement_sign"]) for row in card],
                             [("20.00", "-20.00", "-1"), ("-5.00", "5.00", "-1")])
            self.assertEqual([row["sequence"] for row in card], [1, 2])
            self.assert_running_closing(result, ("C1", "C2"))
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_unmatched_unaccounted_outside_and_identical_entries(self):
        def check(fx):
            result = statement_ledger.ledger(fx.ws, fx.request())
            first, second = self.row(result, "M1"), self.row(result, "M2")
            self.assertEqual((first["match"], second["match"]), ("matched", "matched"))
            self.assertEqual((first["citation"], second["citation"]),
                             ("one_of_identical_entries", "one_of_identical_entries"))
            self.assertEqual((first["sequence"], second["sequence"]), (1, 2))
            self.assertNotEqual(first["place"], second["place"])
            unmatched = self.row(result, "M3")
            self.assertEqual(unmatched["match"], "unmatched")
            self.assertEqual((unmatched["sequence"], unmatched["sequence_basis"]), (7, "table"))
            self.assertEqual(unmatched["statement_amount"], "-3.00")
            self.assertTrue(unmatched["problems"])
            self.assertEqual(len(result["unaccounted_originals"]), 1)
            missing = result["unaccounted_originals"][0]
            self.assertEqual(missing["place"], fx.sources["may"] + "#l4")
            self.assertEqual((missing["sequence"], missing["date"], missing["value"], missing["unit"]),
                             (3, "2090-05-07", "-8.00", "USD"))
            outside = self.row(result, "O1")
            self.assertEqual(outside["match"], "no_inventory")
            self.assertIsNone(outside["account_period"])
            self.assertIsNone(outside["statement_amount"])
            self.assertIsNone(outside["statement_sign"])
            self.assertEqual((outside["sequence"], outside["sequence_basis"]), (8, "table"))
            self.assertEqual(outside["file_name"], fx.working_name)
        self.both(check)

    def test_account_filter_repeatability_and_log_preservation(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            request = fx.request(accounts=[{"account": "Card", "currency": "USD"}])
            result = statement_ledger.ledger(fx.ws, request)
            self.assertEqual([row["account"] for row in result["accounts"]], ["Card"])
            self.assertTrue(all(row["account"] == "Card" for row in result["periods"]))
            self.assertEqual([row["id"] for row in result["rows"]], ["invented_ledger/C1", "invented_ledger/C2"])
            self.assertEqual(result["unaccounted_originals"], [])
            self.assertEqual(result["coverage"]["visible"], 2)
            self.assertEqual(result["request"]["accounts"], [{"account": "Card", "currency": "USD"}])
            self.assertEqual(result, statement_ledger.ledger(fx.ws, request))
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_report_exclusion_keeps_the_comparison_agreement(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Fixture(Path(tmp), "research-archive")
            extra = Path(tmp) / "excluded.csv"
            extra.write_text(
                "id,date,account,currency,amount,description,kind,owner\n"
                "X1,2090-05-10,Checking,USD,-2.00,TRANSFER 1,transfer,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(
                fx.ws, "accounting", "transactions", extra, table="excluded_ledger", why="invented excluded row",
            )
            statement = Path(tmp) / "excluded-statement.txt"
            statement.write_text(
                "Account: Checking\n2090-05-10 -2.00 transfer TRANSFER 1\n"
                "Increases: 0.00\nDecreases: 2.00\nCount: 1\nOpening: 0.00\nClosing: -2.00\n",
                encoding="utf-8",
            )
            source = sources.add_paths(fx.ws, [statement]).added[0]["id"]
            layout = fx.layout()
            layout["entry"] = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>[A-Z]+ \d+)"
            plan = {
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "categories", "since": "2090-05-10", "until": "2090-05-10",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [{
                    "source": source, "series": "checking", "since": "2090-05-10", "until": "2090-05-10",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo", "kind": "Kind"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": layout,
                }],
            }
            inventory_path = Path(tmp) / "excluded-inventory.json"
            inventory_path.write_text(json.dumps(plan), encoding="utf-8")
            inventory = sources.add_paths(fx.ws, [inventory_path]).added[0]["id"]
            before = fx.ws.records_log.read_bytes()
            result = statement_ledger.ledger(fx.ws, fx.request(inventories=[inventory]))
            row = next(row for row in result["rows"] if row["id"] == "excluded_ledger/X1")
            self.assertEqual(row["match"], "matched")
            self.assertEqual(row["place"], source + "#l2")
            self.assertEqual((row["sequence"], row["sequence_basis"]), (1, "statement"))
            self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_request_validation_and_assistant_refusal(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            for request in (None, {}, fx.request(unknown=True), fx.request(accounts=[{"account": "Card"}]),
                            fx.request(accounts=[{"account": "Card", "currency": "USD"}, {"account": "Card", "currency": "USD"}]),
                            fx.request(inventories=["not-a-source"])):
                with self.subTest(request=request), self.assertRaises(statement_ledger.LedgerError):
                    statement_ledger.ledger(fx.ws, request)
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                with self.assertRaisesRegex(statement_ledger.LedgerError, "Only the person"):
                    statement_ledger.ledger(fx.ws, fx.request())
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_cli_json_and_summary(self):
        def check(fx):
            for as_json in (False, True):
                output, errors = io.StringIO(), io.StringIO()
                argv = ["statement-ledger", json.dumps(fx.request()), "-w", str(fx.ws.root)]
                if as_json:
                    argv.append("--json")
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    code = cli.main(argv)
                self.assertEqual((code, errors.getvalue()), (0, ""))
                if as_json:
                    self.assertEqual(json.loads(output.getvalue())["schema"], statement_ledger.SCHEMA)
                else:
                    self.assertIn("Statement ledger: 10 rows; 8 matched; 1 unmatched; 1 without inventory; 1 unaccounted originals.",
                                  output.getvalue())
        self.both(check)

    def test_withheld_statement_is_counted_and_never_named(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                fx = Fixture(Path(tmp), profile, fenced_may=True)
                before = fx.ws.records_log.read_bytes()
                for options in ({"boundary": "local"}, {"for_export": True}):
                    with self.subTest(options=options):
                        result = statement_ledger.ledger(fx.ws, fx.request(**options))
                        rendered = json.dumps(result)
                        self.assertGreater(result["coverage"]["withheld"], 0)
                        self.assertNotIn(fx.sources["may"], rendered)
                        self.assertNotIn("checking-2090-05.txt", rendered)
                        for key, value in options.items():
                            self.assertEqual(result["request"][key], value)
                        daily = daily_balances.balances(fx.ws, fx.request(**options))
                        activity = activity_report.report(fx.ws, fx.request(**options))
                        self.assertEqual(daily["request"], result["request"])
                        self.assertEqual(activity["request"], result["request"])
                        self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_allow_preceding_entries_inline_format_package_daily_balances_and_household_cashflow(self):
        """Matched preceding entries keep account_period, daily balances, and household cash flow."""
        for via_format in (False, True):
            with self.subTest(via_format=via_format), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", "research-archive")
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                accounts = base / "accounts.csv"
                accounts.write_text(
                    "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                    "Checking,USD,Checking,checking,1,,Invented Bank,x1234,,,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="prec_accts", why="accounts")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,kind,owner\n"
                    "P0,2090-03-31,Checking,USD,-10.00,DINNER 1,spending,Aster\n"
                    "A1,2090-04-10,Checking,USD,25.00,PAYROLL 1,income,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="prec_txs", why="ledger")

                mar_text = (
                    "Account: Checking\n"
                    "Increases: 0.00\nDecreases: 0.00\nCount: 0\nOpening: 100.00\nClosing: 100.00\n"
                )
                apr_text = (
                    "Account: Checking\n"
                    "2090-03-31 -10.00 spending DINNER 1\n"
                    "2090-04-10 25.00 income PAYROLL 1\n"
                    "Increases: 25.00\nDecreases: 10.00\nCount: 2\nOpening: 100.00\nClosing: 115.00\n"
                )
                mar_path, apr_path = base / "mar.txt", base / "apr.txt"
                mar_path.write_text(mar_text, encoding="utf-8")
                apr_path.write_text(apr_text, encoding="utf-8")
                mar_sid = sources.add_paths(ws, [mar_path]).added[0]["id"]
                apr_sid = sources.add_paths(ws, [apr_path]).added[0]["id"]

                amount = r"(?P<value>[-.\d]+)"
                layout = {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>[A-Z]+ \d+)",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                }
                apr_decl = {
                    "source": apr_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"},
                }
                if via_format:
                    pkg_dir = base / "prec-formats"
                    pkg_dir.mkdir()
                    (pkg_dir / "package.json").write_text(json.dumps({
                        "schema_version": 2, "id": "prec-formats", "version": "1.0.0",
                        "description": "Invented preceding format package.",
                        "capabilities": {"document_formats": {
                            "checking_prec": {
                                "status": "stable", "amount_sign": 1,
                                "allow_preceding_entries": True, "layout": layout,
                            },
                        }},
                    }), encoding="utf-8")
                    packages.install(ws, pkg_dir)
                    apr_decl["format"] = "prec-formats@1.0.0:checking_prec"
                else:
                    apr_decl["layout"] = layout
                    apr_decl["allow_preceding_entries"] = True

                plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-03-01", "until": "2090-04-30",
                    "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [
                        {
                            "source": mar_sid, "series": "checking", "since": "2090-03-01", "until": "2090-03-31",
                            "map": {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"},
                            "set": {"account": "Checking", "currency": "USD"}, "layout": layout,
                        },
                        apr_decl,
                    ],
                }
                inv_path = base / "bundle.json"
                inv_path.write_text(json.dumps(plan), encoding="utf-8")
                sources.add_paths(ws, [inv_path])
                apr_pid = statement_register._period_id("Checking", "USD", apr_sid, "2090-04-01", "2090-04-30")

                # Both full 03-01..04-30 AND April-only 04-01..04-30 must assign P0 to April and balance to 115.00
                for req_since in ("2090-03-01", "2090-04-01"):
                    led = statement_ledger.ledger(ws, {"since": req_since, "until": "2090-04-30"})
                    by_id = {row["id"]: row for row in led["rows"]}
                    self.assertIn("prec_txs/P0", by_id)
                    p0, a1 = by_id["prec_txs/P0"], by_id["prec_txs/A1"]
                    self.assertEqual((p0["match"], p0["account_period"], p0["sequence"], p0["sequence_basis"]),
                                     ("matched", apr_pid, 1, "statement"))
                    self.assertEqual((a1["match"], a1["account_period"], a1["sequence"], a1["sequence_basis"]),
                                     ("matched", apr_pid, 2, "statement"))

                    db = daily_balances.balances(ws, {
                        "since": req_since, "until": "2090-04-30",
                        "accounts": [{"account": "Checking", "currency": "USD"}],
                    })
                    days = {d["date"]: d for d in db["days"]}
                    self.assertEqual(days["2090-04-01"]["statement_balance"], "90.00")
                    self.assertEqual(days["2090-04-10"]["statement_balance"], "115.00")
                    self.assertEqual(days["2090-04-30"]["statement_balance"], "115.00")
                    apr_summary = next(p for p in db["periods"] if p["account_period"] == apr_pid)
                    self.assertEqual((apr_summary["computed_last_day"], apr_summary["difference"], apr_summary["state"]),
                                     ("115.00", "0.00", "computed"))

                # Household cashflow over Mar+Apr must complete cleanly without false blocking
                cf = household_cashflow.report(ws, {
                    "since": "2090-03-01", "until": "2090-04-30",
                    "accounts": [{"account": "Checking", "currency": "USD"}],
                })
                self.assertEqual(cf["status"], "complete", cf.get("reasons"))
                self.assertEqual(cf["figures"]["external_inflows"], "25.00")
                self.assertEqual(cf["figures"]["external_outflows"], "10.00")

    def test_report_only_window_filtering_sign_convention_and_same_line_line_groups(self):
        """Filter report-only rows to [since, until], keep normalized signs, avoid line_groups ID collision."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            accounts = base / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Card,USD,Card,credit_card,-1,,Invented Card,x9012,,,\n"
                "Checking,USD,Checking,checking,1,,Invented Bank,x1234,,,\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="ro_accts", why="accounts")
            # Bound empty-window working table required for reconciliation
            working = base / "working.csv"
            working.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "Z1,2089-01-01,Outside,USD,1.00,SEED 1,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", working, table="ro_txs", why="working")

            # (a) Apr-May report-only credit card (amount_sign=-1, statement_sign=-1)
            card_apr = base / "card-apr.txt"
            card_apr.write_text(
                "Account: Card\n2090-04-15 -20.00 APRIL 1\n"
                "Increases: 0.00\nDecreases: 20.00\nCount: 1\nOpening: -100.00\nClosing: -120.00\n",
                encoding="utf-8",
            )
            card_may = base / "card-may.txt"
            card_may.write_text(
                "Account: Card\n2090-05-15 -30.00 MAY 1\n"
                "Increases: 0.00\nDecreases: 30.00\nCount: 1\nOpening: -120.00\nClosing: -150.00\n",
                encoding="utf-8",
            )
            apr_sid = sources.add_paths(ws, [card_apr]).added[0]["id"]
            may_sid = sources.add_paths(ws, [card_may]).added[0]["id"]
            card_inv = base / "card-ro.json"
            card_inv.write_text(json.dumps({
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-05-31",
                "coverage": {"card": {"account": "Card", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [
                    {
                        "source": apr_sid, "series": "card", "since": "2090-04-01", "until": "2090-04-30",
                        "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                        "set": {"account": "Card", "currency": "USD"}, "layout": Fixture.layout(),
                        "amount_sign": -1, "use": "report-only",
                    },
                    {
                        "source": may_sid, "series": "card", "since": "2090-05-01", "until": "2090-05-31",
                        "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                        "set": {"account": "Card", "currency": "USD"}, "layout": Fixture.layout(),
                        "amount_sign": -1, "use": "report-only",
                    },
                ],
            }), encoding="utf-8")
            card_inv_sid = sources.add_paths(ws, [card_inv]).added[0]["id"]

            may_led = statement_ledger.ledger(ws, {
                "since": "2090-05-01", "until": "2090-05-31", "inventories": [card_inv_sid],
            })
            self.assertEqual(len(may_led["rows"]), 1)
            may_row = may_led["rows"][0]
            self.assertEqual((may_row["date"], may_row["amount"], may_row["statement_amount"], may_row["statement_sign"]),
                             ("2090-05-15", "30.00", "-30.00", "-1"))
            may_db = daily_balances.balances(ws, {
                "since": "2090-05-01", "until": "2090-05-31", "inventories": [card_inv_sid],
                "accounts": [{"account": "Card", "currency": "USD"}],
            })
            self.assertEqual(may_db["periods"][0]["computed_last_day"], "-150.00")
            self.assertEqual(may_db["periods"][0]["difference"], "0.00")

            # (b) Same-line line_groups report-only postings must NOT collide on row ID
            lg_stmt = base / "lg-ro.txt"
            lg_stmt.write_text(
                "Account: Checking\n"
                "2090-04-12 -12.50 MARKET 1 / 2090-04-12 -2.00 FEE 1\n"
                "Increases: 0.00\nDecreases: 14.50\nCount: 2\nOpening: 100.00\nClosing: 85.50\n",
                encoding="utf-8",
            )
            lg_sid = sources.add_paths(ws, [lg_stmt]).added[0]["id"]
            lg_layout = Fixture.layout()
            lg_layout["entry"] = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+) / .*"
            lg_layout["line_groups"] = {
                "additional_postings": [{
                    "name": "additional",
                    "entry": r".* / (?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+)",
                }],
            }
            lg_inv = base / "lg-ro.json"
            lg_inv.write_text(json.dumps({
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [{
                    "source": lg_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": lg_layout,
                    "use": "report-only",
                }],
            }), encoding="utf-8")
            lg_inv_sid = sources.add_paths(ws, [lg_inv]).added[0]["id"]

            lg_led = statement_ledger.ledger(ws, {
                "since": "2090-04-01", "until": "2090-04-30", "inventories": [lg_inv_sid],
            })
            self.assertEqual(len(lg_led["rows"]), 2)
            self.assertEqual(len({row["id"] for row in lg_led["rows"]}), 2)
            self.assertEqual([(row["amount"], row["description"], row["sequence"], row["sequence_basis"])
                              for row in lg_led["rows"]], [
                ("-12.50", "MARKET 1", 1, "statement"),
                ("-2.00", "FEE 1", 2, "statement"),
            ])

    def test_category_problems_filter_fenced_rows_and_withheld_items_enter_coverage(self):
        """Fenced row IDs never leak in category_problems, and withheld items count in coverage.withheld."""
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                fence_label = "privileged" if profile == "court-matter" else "restricted"

                txs = base / "txs.csv"
                txs.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "OPEN1,2090-04-10,Checking,USD,-10.00,OPEN ITEM,Aster\n"
                    "SECRET_ROW,2090-04-11,Checking,USD,-99.00,SECRET ITEM,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", txs, table="txs", why="txs")
                records.set_fences(ws, "txs/SECRET_ROW", [fence_label], why="fence secret row")

                tax = base / "tax.csv"
                tax.write_text("main,sub\nFood,Groceries\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "category_taxonomy", tax, table="tax", why="tax")

                asgn = base / "asgn.csv"
                asgn.write_text(
                    "id,row,slot,main,sub,basis,run,reviewer\n"
                    "C1,txs/SECRET_ROW,default,Unknown,,person,,Aster\n"
                    "C2,txs/OPEN1,default,Unknown,,person,,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "category_assignments", asgn, table="asgn", why="asgn")

                items = base / "items.csv"
                items.write_text(
                    "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                    "I1,chk-1,check,1001,04/09/2090,Invented Payee,Aster,,10.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "items", items, table="chk_items", why="items")
                records.set_fences(ws, "chk_items/I1", [fence_label], why="fence check item")

                exported = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30", "for_export": True})
                rendered = json.dumps(exported)
                self.assertEqual([row["id"] for row in exported["rows"]], ["txs/OPEN1"])
                self.assertNotIn("SECRET_ROW", rendered)
                self.assertEqual([p["row"] for p in exported["category_problems"]], ["txs/OPEN1"])
                self.assertEqual(exported["unlinked_items"], [])
                self.assertGreaterEqual(exported["coverage"]["withheld"], 1)

                # Unfence SECRET_ROW while keeping chk_items fenced: withheld must still be >= 1 from items
                records.set_fences(ws, "txs/SECRET_ROW", [], why="unfence tx")
                exported2 = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30", "for_export": True})
                self.assertEqual(exported2["unlinked_items"], [])
                self.assertEqual(exported2["coverage"]["withheld"], 1)

    def test_overlapping_inventories_flag_period_ambiguity_not_filename_order(self):
        """Overlapping inventories matching the same row leave account_period None with an ambiguity problem."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            txs = base / "txs.csv"
            txs.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "A1,2090-04-10,Checking,USD,10.00,EARLY 1,Aster\n"
                "A2,2090-04-20,Checking,USD,20.00,LATE 2,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", txs, table="ov_txs", why="txs")
            stmt = base / "april.txt"
            stmt.write_text(
                "Account: Checking\n"
                "2090-04-10 10.00 EARLY 1\n"
                "2090-04-20 20.00 LATE 2\n"
                "Increases: 30.00\nDecreases: 0.00\nCount: 2\nOpening: 0.00\nClosing: 30.00\n",
                encoding="utf-8",
            )
            stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
            for name, since, until, allow_preceding in (
                ("a-overlap.json", "2090-04-15", "2090-04-30", True),
                ("z-full.json", "2090-04-01", "2090-04-30", False),
            ):
                p = base / name
                p.write_text(json.dumps({
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": since, "until": until,
                    "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [{
                        "source": stmt_sid, "series": "checking", "since": since, "until": until,
                        "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                        "set": {"account": "Checking", "currency": "USD"}, "layout": Fixture.layout(),
                        "allow_preceding_entries": allow_preceding,
                    }],
                }), encoding="utf-8")
                sources.add_paths(ws, [p])

            led = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
            by_id = {row["id"]: row for row in led["rows"]}
            a2 = by_id["ov_txs/A2"]
            self.assertIsNone(a2["account_period"])
            self.assertIn("More than one account period covers this row.", a2["problems"])

    def test_missing_preserves_duplicate_same_line_line_groups_and_dedups_inventories(self):
        """Identical same-line line_groups missing entries are all preserved while duplicate inventories dedup."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            txs = base / "txs.csv"
            txs.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "Z1,2089-01-01,Outside,USD,1.00,SEED 1,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", txs, table="miss_txs", why="txs")
            stmt = base / "dup-missing.txt"
            stmt.write_text(
                "Account: Checking\n"
                "2090-04-12 -5.00 FEE 1 / 2090-04-12 -5.00 FEE 2\n"
                "Increases: 0.00\nDecreases: 10.00\nCount: 2\nOpening: 100.00\nClosing: 90.00\n",
                encoding="utf-8",
            )
            stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
            lg_layout = Fixture.layout()
            lg_layout["entry"] = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+) / .*"
            lg_layout["line_groups"] = {
                "additional_postings": [{
                    "name": "additional",
                    "entry": r".* / (?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ \d+)",
                }],
            }
            plan = {
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [{
                    "source": stmt_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": lg_layout,
                }],
            }
            # Register two duplicate inventories to ensure 1-to-1 dedup across inventories while keeping both line_groups entries
            inv1, inv2 = base / "inv1.json", base / "inv2.json"
            inv1.write_text(json.dumps(plan), encoding="utf-8")
            inv2.write_text(json.dumps(plan, indent=2), encoding="utf-8")
            sources.add_paths(ws, [inv1, inv2])

            led = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
            missing = led["unaccounted_originals"]
            self.assertEqual(len(missing), 2)
            self.assertEqual([(m["place"], m["value"], m["sequence"]) for m in missing], [
                (stmt_sid + "#l2", "-5.00", 1),
                (stmt_sid + "#l2", "-5.00", 2),
            ])

    def test_publication_mismatch_preserves_verified_row_matches(self):
        """Summary publication mismatch must not erase row-level matches in statement_ledger."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            txs = base / "txs.csv"
            txs.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "A1,2090-04-15,Checking,USD,20.00,DEPOSIT 1,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", txs, table="pub_txs", why="txs")
            stmt = base / "apr.txt"
            stmt.write_text(
                "Account: Checking\n2090-04-15 20.00 DEPOSIT 1\n"
                "Increases: 20.00\nDecreases: 0.00\nCount: 1\nOpening: 100.00\nClosing: 120.00\n",
                encoding="utf-8",
            )
            stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
            pub = base / "pub.csv"
            pub.write_text("Month,Account,Currency,Net\n2090-04,Checking,USD,999.00\n", encoding="utf-8")
            pub_sid = sources.add_paths(ws, [pub]).added[0]["id"]
            inv = base / "pub-inv.json"
            inv.write_text(json.dumps({
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"],
                "publication": {
                    "source": pub_sid, "month": "Month", "unit": "Currency",
                    "by": {"account": "Account"}, "net": "Net",
                },
                "sources": [{
                    "source": stmt_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": Fixture.layout(),
                }],
            }), encoding="utf-8")
            sources.add_paths(ws, [inv])

            led = statement_ledger.ledger(ws, {"since": "2090-04-01", "until": "2090-04-30"})
            row = led["rows"][0]
            self.assertEqual((row["id"], row["match"], row["place"]), ("pub_txs/A1", "matched", stmt_sid + "#l2"))
            self.assertEqual(led["coverage"], {
                "visible": 1, "withheld": 0, "matched": 1, "unmatched": 0, "no_inventory": 0,
            })

    def test_sort_rows_ranks_statement_ahead_of_table_and_clears_negative_zero(self):
        """Unmatched table rows never interleave statement order, and zero amounts never format as '-0.00'."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            accounts = base / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Card,USD,Card,credit_card,-1,,Invented Card,x9012,,,\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="sort_accts", why="accounts")
            # CSV row 1 is unmatched U1 with amount 0.00; rows 2-3 are matched M1, M2
            txs = base / "txs.csv"
            txs.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "U1,2090-06-10,Card,USD,0.00,UNMATCHED 1,Aster\n"
                "M1,2090-06-15,Card,USD,10.00,CHARGE 1,Aster\n"
                "M2,2090-06-16,Card,USD,20.00,CHARGE 2,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", txs, table="sort_txs", why="txs")
            stmt = base / "card.txt"
            stmt.write_text(
                "Account: Card\n"
                "2090-06-15 -10.00 CHARGE 1\n"
                "2090-06-16 -20.00 CHARGE 2\n"
                "Increases: 0.00\nDecreases: 30.00\nCount: 2\nOpening: 0.00\nClosing: -30.00\n",
                encoding="utf-8",
            )
            stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
            inv = base / "card-inv.json"
            inv.write_text(json.dumps({
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-06-01", "until": "2090-06-30",
                "coverage": {"card": {"account": "Card", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [{
                    "source": stmt_sid, "series": "card", "since": "2090-06-01", "until": "2090-06-30",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Card", "currency": "USD"}, "layout": Fixture.layout(), "amount_sign": -1,
                }],
            }), encoding="utf-8")
            sources.add_paths(ws, [inv])

            led = statement_ledger.ledger(ws, {"since": "2090-06-01", "until": "2090-06-30"})
            self.assertEqual(
                [(r["id"], r["match"], r["sequence"], r["sequence_basis"], r["amount"], r["statement_amount"])
                 for r in led["rows"]],
                [
                    ("sort_txs/M1", "matched", 1, "statement", "10.00", "-10.00"),
                    ("sort_txs/M2", "matched", 2, "statement", "20.00", "-20.00"),
                    ("sort_txs/U1", "unmatched", 1, "table", "0.00", "0.00"),
                ],
            )

    def test_request_wraps_base_errors_and_validates_string_types(self):
        """Malformed base/accounts inputs raise LedgerError/DailyBalanceError, never raw CollatorError or TypeError."""
        def check(fx):
            invalid_requests = [
                fx.request(base=None),
                fx.request(base={"currency": "USD", "decimal_places": 2, "rounding": ["half-up"]}),
                fx.request(base={"currency": 123, "decimal_places": 2, "rounding": "half-up"}),
                fx.request(base={"currency": "USD", "decimal_places": -1, "rounding": "half-up"}),
                fx.request(accounts=[{"account": 123, "currency": "USD"}]),
                fx.request(accounts=[{"account": "Card", "currency": 840}]),
                fx.request(accounts=[{"account": "Card\x1fUSD", "currency": "USD"}]),
            ]
            for req in invalid_requests:
                with self.subTest(req=req):
                    with self.assertRaises(statement_ledger.LedgerError):
                        statement_ledger.ledger(fx.ws, req)
                    with self.assertRaises(daily_balances.DailyBalanceError):
                        daily_balances.balances(fx.ws, req)
        self.both(check)

    def test_bundled_multiperiod_allow_preceding_entries_assign_exact_period(self):
        """Bundled multi-period statements with allow_preceding_entries bind preceding rows to their exact declaration period."""
        import sys
        from _helpers import make_pdf

        if sys.platform != "darwin":
            self.skipTest("native PDF reader needs macOS")

        layout = {
            "period": r"Period: (?P<since>\d{4}-\d{2}-\d{2}) to (?P<until>\d{4}-\d{2}-\d{2})",
            "context": {"account": r"Account: (?P<value>.+)"},
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>.+)",
            "ignore": [],
            "controls": {
                "increases": r"Increases: (?P<value>[-.\d]+)",
                "decreases": r"Decreases: (?P<value>[-.\d]+)",
                "count": r"Count: (?P<value>\d+)",
                "opening": r"Opening: (?P<value>[-.\d]+)",
                "closing": r"Closing: (?P<value>[-.\d]+)",
            },
        }
        jan_lines = [
            "Period: 2090-01-01 to 2090-01-31",
            "Account: Card",
            "2090-01-15 -10.00 spending JAN CAFE",
            "Increases: 0.00", "Decreases: 10.00", "Count: 1",
            "Opening: 100.00", "Closing: 90.00",
        ]
        feb_lines = [
            "Period: 2090-02-01 to 2090-02-28",
            "Account: Card",
            "2090-01-31 -20.00 spending LATE JAN SHOP",
            "2090-02-10 -30.00 spending FEB MARKET",
            "Increases: 0.00", "Decreases: 50.00", "Count: 2",
            "Opening: 90.00", "Closing: 40.00",
        ]
        mar_lines = [
            "Period: 2090-03-01 to 2090-03-31",
            "Account: Card",
            "2090-03-05 -15.00 spending MAR SUPPLY",
            "Increases: 0.00", "Decreases: 15.00", "Count: 1",
            "Opening: 40.00", "Closing: 25.00",
        ]
        use_pdf = sys.platform == "darwin"

        def add_doc(ws, path, pages):
            if use_pdf:
                make_pdf(path, pages)
            else:
                path.write_text("\n".join(line for page in pages for line in page) + "\n", encoding="utf-8")
            return sources.add_paths(ws, [path]).added[0]["id"]

        for profile in PROFILES:
            for scenario in ("jan_feb_bundled", "feb_mar_bundled"):
                with self.subTest(profile=profile, scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                    base = Path(tmp)
                    ws = workspace.init(base / "ws", profile)
                    packages.install(ws, ROOT / "packages/accounting")
                    packages.install(ws, ROOT / "packages/statement-ledger")
                    accts = base / "accounts.csv"
                    accts.write_text(
                        "account,currency,name,type,statement_sign\n"
                        "Card,USD,Everyday Card,checking,1\n",
                        encoding="utf-8",
                    )
                    package_tables.import_table(ws, "statement-ledger", "accounts", accts, table="accts", why="invented")
                    txs = base / "txs.csv"
                    rows_csv = [
                        "id,date,account,currency,amount,kind,description,owner",
                        "J1,2090-01-15,Card,USD,-10.00,spending,JAN CAFE,Aster",
                        "F0,2090-01-31,Card,USD,-20.00,spending,LATE JAN SHOP,Aster",
                        "F1,2090-02-10,Card,USD,-30.00,spending,FEB MARKET,Aster",
                    ]
                    if scenario == "feb_mar_bundled":
                        rows_csv.append("M1,2090-03-05,Card,USD,-15.00,spending,MAR SUPPLY,Aster")
                    txs.write_text("\n".join(rows_csv) + "\n", encoding="utf-8")
                    package_tables.import_table(ws, "accounting", "transactions", txs, table="txs", why="invented")
                    ext = ".pdf" if use_pdf else ".txt"
                    common = {
                        "series": "card",
                        "map": {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"},
                        "set": {"account": "Card", "currency": "USD"},
                        "amount_sign": 1,
                        "allow_preceding_entries": True,
                        "layout": layout,
                    }
                    if scenario == "jan_feb_bundled":
                        bundle_sid = add_doc(ws, base / f"jan-feb{ext}", [jan_lines, feb_lines])
                        jan_sid = feb_sid = bundle_sid
                        until = "2090-02-28"
                        plan_sources = [
                            {**common, "source": bundle_sid, "since": "2090-01-01", "until": "2090-01-31"},
                            {**common, "source": bundle_sid, "since": "2090-02-01", "until": "2090-02-28"},
                        ]
                    else:
                        jan_sid = add_doc(ws, base / f"jan{ext}", [jan_lines])
                        bundle_sid = add_doc(ws, base / f"feb-mar{ext}", [feb_lines, mar_lines])
                        feb_sid = bundle_sid
                        until = "2090-03-31"
                        plan_sources = [
                            {**common, "source": jan_sid, "since": "2090-01-01", "until": "2090-01-31"},
                            {**common, "source": bundle_sid, "since": "2090-02-01", "until": "2090-02-28"},
                            {**common, "source": bundle_sid, "since": "2090-03-01", "until": "2090-03-31"},
                        ]
                    inv_path = base / "bundle-inv.json"
                    inv_path.write_text(json.dumps({
                        "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                        "dataset": "transactions", "report": "monthly",
                        "since": "2090-01-01", "until": until,
                        "coverage": {"card": {"account": "Card", "currency": "USD"}},
                        "identify_by": ["description"],
                        "sources": plan_sources,
                    }), encoding="utf-8")
                    sources.add_paths(ws, [inv_path])

                    jan_pid = statement_register._period_id("Card", "USD", jan_sid, "2090-01-01", "2090-01-31")
                    feb_pid = statement_register._period_id("Card", "USD", feb_sid, "2090-02-01", "2090-02-28")

                    # Full range: 2090-01-31 entry MUST bind to February's account_period (never Jan or None).
                    led_full = statement_ledger.ledger(ws, {"since": "2090-01-01", "until": until})
                    by_id = {r["id"]: r for r in led_full["rows"]}
                    self.assertEqual(by_id["txs/J1"]["account_period"], jan_pid)
                    self.assertEqual(by_id["txs/F0"]["account_period"], feb_pid)
                    self.assertEqual(by_id["txs/F1"]["account_period"], feb_pid)
                    self.assertEqual(by_id["txs/F0"]["problems"], [])

                    # Feb-only / Feb+Mar window: includes F0 under Feb, never leaks Jan's J1.
                    led_feb = statement_ledger.ledger(ws, {"since": "2090-02-01", "until": until})
                    feb_ids = {r["id"]: r["account_period"] for r in led_feb["rows"]}
                    self.assertNotIn("txs/J1", feb_ids)
                    self.assertEqual(feb_ids["txs/F0"], feb_pid)
                    self.assertEqual(feb_ids["txs/F1"], feb_pid)

                    # Daily balances compute every period cleanly with zero difference.
                    for win_since in ("2090-01-01", "2090-02-01"):
                        bal = daily_balances.balances(ws, {
                            "since": win_since, "until": until,
                            "accounts": [{"account": "Card", "currency": "USD"}],
                        })
                        self.assertTrue(bal["periods"])
                        for period in bal["periods"]:
                            self.assertEqual(period["state"], "computed", period)
                            self.assertEqual(period["difference"], "0.00", period)

                    # Household cashflow succeeds completely with exact external outflows.
                    expected_out = "60.00" if scenario == "jan_feb_bundled" else "75.00"
                    cf = household_cashflow.report(ws, {
                        "since": "2090-01-01", "until": until,
                        "accounts": [{"account": "Card", "currency": "USD"}],
                    })
                    self.assertEqual(cf["status"], "complete", cf["reasons"])
                    self.assertEqual(cf["figures"]["external_outflows"], expected_out)

                    if scenario == "feb_mar_bundled":
                        # March-only window must not pull Feb's preceding F0 into March.
                        mar_cf = household_cashflow.report(ws, {
                            "since": "2090-03-01", "until": "2090-03-31",
                            "accounts": [{"account": "Card", "currency": "USD"}],
                        })
                        self.assertEqual(mar_cf["status"], "complete", mar_cf["reasons"])
                        self.assertEqual(mar_cf["figures"]["external_outflows"], "15.00")


if __name__ == "__main__":
    unittest.main()
