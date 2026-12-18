"""Exact daily balances and monthly cashflow over invented matched statements."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, cli, daily_balances, package_tables, packages, sources, workspace
from _helpers import PROFILES, TempCache


class Fixture:
    def __init__(self, base, profile, *, unmatched_may=False):
        self.ws = workspace.init(base / profile, profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        entities = base / f"entities-{profile}.csv"
        entities.write_text("entity,name,kind\naster,Aster Vale,person\n", encoding="utf-8")
        package_tables.import_table(
            self.ws, "statement-ledger", "entities", entities, table="daily_entities", why="invented daily entities",
        )
        accounts = base / f"accounts-{profile}.csv"
        accounts.write_text(
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
            "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,,,\n"
            "Card,USD,Everyday card,credit_card,-1,aster,Invented Card,x9012,,,\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "accounts", accounts, table="daily_accounts", why="invented daily accounts",
        )
        ledger = base / f"ledger-{profile}.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "A1,2090-04-12,Checking,USD,20.00,IN A,Aster\n"
            "A2,2090-04-15,Checking,USD,-5.00,OUT A,Aster\n"
            "J1,2090-06-10,Checking,USD,10.00,JUNE A,Aster\n"
            "C1,2090-07-15,Card,USD,20.00,CARD A,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented daily ledger",
        )
        self.inventories = {}
        self.sources = {}
        for key, account, since, until, statement, sign in (
            ("april", "Checking", "2090-04-01", "2090-04-30",
             "Account: Checking\n2090-04-12 20.00 IN A\n2090-04-15 -5.00 OUT A\n"
             "Increases: 20.00\nDecreases: 5.00\nCount: 2\nOpening: 100.00\nClosing: 115.00\n", 1),
            ("june", "Checking", "2090-06-01", "2090-06-30",
             "Account: Checking\n2090-06-10 10.00 JUNE A\n"
             "Increases: 10.00\nDecreases: 0.00\nCount: 1\nOpening: 500.00\nClosing: 510.00\n", 1),
            ("july", "Card", "2090-07-01", "2090-07-31",
             "Account: Card\n2090-07-15 -20.00 CARD A\n"
             "Increases: 0.00\nDecreases: 20.00\nCount: 1\nOpening: -100.00\nClosing: -120.00\n", -1),
        ):
            source = self.register(base / f"{key}-{profile}.txt", statement)
            self.sources[key] = source
            self.inventories[key] = self.inventory(base / f"{key}-{profile}.json", account, since, until, source, sign)
        if unmatched_may:
            source = self.register(
                base / f"may-{profile}.txt",
                "Account: Checking\n2090-05-15 -5.00 MAY A\n"
                "Increases: 0.00\nDecreases: 5.00\nCount: 1\nOpening: 200.00\nClosing: 195.00\n",
            )
            self.sources["may"] = source
            self.inventories["may"] = self.inventory(
                base / f"may-{profile}.json", "Checking", "2090-05-01", "2090-05-31", source, 1,
            )

    def register(self, path, text):
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(self.ws, [path]).added[0]["id"]

    def inventory(self, path, account, since, until, source, amount_sign):
        amount = r"(?P<value>[-.\d]+)"
        plan = {
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": since, "until": until,
            "coverage": {account.lower(): {"account": account, "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [{
                "source": source, "series": account.lower(), "since": since, "until": until,
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": account, "currency": "USD"}, "amount_sign": amount_sign,
                "layout": {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                },
            }],
        }
        return self.register(path, json.dumps(plan))

    @staticmethod
    def request(since="2090-04-01", until="2090-06-30", account="Checking", **changes):
        request = {
            "since": since, "until": until,
            "accounts": [{"account": account, "currency": "USD"}],
        }
        request.update(changes)
        return request


class DailyBalanceTests(unittest.TestCase):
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
    def day(result, day):
        return next(row for row in result["days"] if row["date"] == day)

    @staticmethod
    def period(result, account_period):
        return next(row for row in result["periods"] if row["account_period"] == account_period)

    def test_computed_days_unknown_gap_period_reset_and_monthly_report(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            result = daily_balances.balances(fx.ws, fx.request())
            self.assertEqual(result["schema"], "factualfilings.daily-balances/0.1")
            self.assertEqual(result["coverage"], {"days": 91, "computed": 60, "unknown": 31, "withheld": 0})
            self.assertEqual(self.day(result, "2090-04-01"), {
                "account": "Checking", "currency": "USD", "date": "2090-04-01",
                "account_period": self.day(result, "2090-04-01")["account_period"],
                "statement_balance": "100.00", "balance": "100.00", "inflows": "0", "outflows": "0",
                "entries": 0, "statement_sign": "1", "state": "computed",
            })
            self.assertEqual(self.day(result, "2090-04-12")["statement_balance"], "120.00")
            self.assertEqual(self.day(result, "2090-04-12")["inflows"], "20.00")
            self.assertEqual(self.day(result, "2090-04-12")["entries"], 1)
            self.assertEqual(self.day(result, "2090-04-13")["statement_balance"], "120.00")
            self.assertEqual(self.day(result, "2090-04-13")["entries"], 0)
            self.assertEqual(self.day(result, "2090-04-15")["statement_balance"], "115.00")
            self.assertEqual(self.day(result, "2090-04-15")["outflows"], "5.00")
            may = self.day(result, "2090-05-01")
            self.assertEqual(may["state"], "unknown")
            self.assertIsNone(may["account_period"])
            for key in ("statement_balance", "balance", "inflows", "outflows", "entries", "statement_sign"):
                self.assertIsNone(may[key], key)
            self.assertEqual(self.day(result, "2090-05-31")["state"], "unknown")
            self.assertEqual(self.day(result, "2090-06-01")["statement_balance"], "500.00")
            self.assertEqual(self.day(result, "2090-06-10")["statement_balance"], "510.00")
            self.assertEqual(len(result["periods"]), 2)
            for row in result["periods"]:
                self.assertEqual(row["state"], "computed")
                self.assertEqual(row["difference"], "0.00")
                self.assertEqual(row["computed_last_day"], row["printed_closing"])
            cashflow = result["cashflow"]
            self.assertEqual(cashflow["state"], "ledger_only")
            self.assertEqual([group["month"] for group in cashflow["groups"]], ["2090-04", "2090-06"])
            self.assertEqual([(group["inflows"], group["outflows"], group["net"]) for group in cashflow["groups"]],
                             [("20.00", "5.00", "15.00"), ("10.00", "0", "10.00")])
            self.assertEqual(result, daily_balances.balances(fx.ws, fx.request()))
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_unmatched_period_days_and_closing_stay_unknown(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                fx = Fixture(Path(tmp), profile, unmatched_may=True)
                result = daily_balances.balances(fx.ws, fx.request())
                may = self.day(result, "2090-05-15")
                self.assertEqual(may["state"], "unknown")
                self.assertIsNotNone(may["account_period"])
                for key in ("statement_balance", "balance", "inflows", "outflows", "entries", "statement_sign"):
                    self.assertIsNone(may[key], key)
                summary = self.period(result, may["account_period"])
                self.assertEqual(summary["state"], "unknown")
                self.assertEqual(summary["printed_closing"], "195.00")
                self.assertIsNone(summary["computed_last_day"])
                self.assertIsNone(summary["difference"])

    def test_overlap_is_unknown_even_if_one_statement_can_be_computed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                fx = Fixture(base, profile)
                source = fx.register(
                    base / "overlap.txt",
                    "Account: Checking\n2090-05-30 -5.00 EXTRA A\n"
                    "Increases: 0.00\nDecreases: 5.00\nCount: 1\nOpening: 200.00\nClosing: 195.00\n",
                )
                fx.inventory(base / "overlap.json", "Checking", "2090-05-25", "2090-06-05", source, 1)
                result = daily_balances.balances(fx.ws, fx.request())
                self.assertEqual(result["coverage"], {"days": 91, "computed": 55, "unknown": 36, "withheld": 0})
                for day in ("2090-06-01", "2090-06-05"):
                    overlap = self.day(result, day)
                    self.assertEqual(overlap["state"], "unknown")
                    for key in ("account_period", "statement_balance", "balance", "inflows", "outflows", "entries"):
                        self.assertIsNone(overlap[key], key)
                self.assertIsNotNone(self.day(result, "2090-05-31")["account_period"])
                self.assertEqual(self.day(result, "2090-06-06")["statement_balance"], "500.00")

    def test_card_statement_balance_converts_to_ledger_balance(self):
        def check(fx):
            result = daily_balances.balances(fx.ws, fx.request("2090-07-01", "2090-07-31", "Card"))
            self.assertEqual(result["coverage"], {"days": 31, "computed": 31, "unknown": 0, "withheld": 0})
            first = self.day(result, "2090-07-01")
            self.assertEqual((first["statement_balance"], first["balance"], first["statement_sign"]),
                             ("-100.00", "100.00", "-1"))
            posting = self.day(result, "2090-07-15")
            self.assertEqual((posting["statement_balance"], posting["balance"], posting["inflows"]),
                             ("-120.00", "120.00", "20.00"))
            self.assertEqual(result["periods"][0]["difference"], "0.00")
            self.assertEqual(result["cashflow"]["groups"][0]["net"], "20.00")
        self.both(check)

    def test_cli_validation_and_assistant_refusal(self):
        def check(fx):
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = cli.main(["daily-balances", json.dumps(fx.request()), "-w", str(fx.ws.root)])
            self.assertEqual((code, errors.getvalue()), (0, ""))
            self.assertIn("Daily balances: 91 days; 60 computed; 31 unknown; 2 monthly groups. Withheld: 0.",
                          output.getvalue())
            for request in (None, {}, fx.request(unknown=True), {"since": "2090-02-30", "until": "2090-03-01"}):
                with self.subTest(request=request), self.assertRaises(daily_balances.DailyBalanceError):
                    daily_balances.balances(fx.ws, request)
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                with self.assertRaisesRegex(daily_balances.DailyBalanceError, "Only the person"):
                    daily_balances.balances(fx.ws, fx.request())
        self.both(check)

    def test_sign_conflict_plug_and_failed_sum_refuse_computed_days(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                accounts = base / "accounts.csv"
                accounts.write_text(
                    "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                    "BadSign,USD,Invented bad sign,credit_card,1,,Invented Bank,x1111,,,\n"
                    "Plugged,USD,Invented plugged,checking,1,,Invented Bank,x2222,,,\n"
                    "FailedSum,USD,Invented failed sum,checking,1,,Invented Bank,x3333,,,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="accts", why="invented")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "B1,2090-04-10,BadSign,USD,20.00,CHARGE A,Aster\n"
                    "P1,2090-04-10,Plugged,USD,10.00,DEP A,Aster\n"
                    "F1,2090-04-10,FailedSum,USD,10.00,DEP B,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="txns", why="invented")
                amount = r"(?P<value>[-.\d]+)"
                layout = {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                }

                def add_inv(name, account, text, sign):
                    src_path = base / f"{name}.txt"
                    src_path.write_text(text, encoding="utf-8")
                    src = sources.add_paths(ws, [src_path]).added[0]["id"]
                    plan = {
                        "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                        "dataset": "transactions", "report": "monthly",
                        "since": "2090-04-01", "until": "2090-04-30",
                        "coverage": {account.lower(): {"account": account, "currency": "USD"}},
                        "identify_by": ["description"],
                        "sources": [{
                            "source": src, "series": account.lower(),
                            "since": "2090-04-01", "until": "2090-04-30",
                            "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                            "set": {"account": account, "currency": "USD"}, "amount_sign": sign,
                            "layout": layout,
                        }],
                    }
                    inv_path = base / f"{name}.json"
                    inv_path.write_text(json.dumps(plan), encoding="utf-8")
                    sources.add_paths(ws, [inv_path])
                    return src

                add_inv(
                    "badsign", "BadSign",
                    "Account: BadSign\n2090-04-10 -20.00 CHARGE A\n"
                    "Increases: 0.00\nDecreases: 20.00\nCount: 1\nOpening: -100.00\nClosing: -120.00\n",
                    -1,
                )
                plugged_src = add_inv(
                    "plugged", "Plugged",
                    "Account: Plugged\n2090-04-10 10.00 DEP A\n"
                    "Increases: 10.00\nDecreases: 0.00\nCount: 1\nOpening: 100.00\nClosing: 115.00\n",
                    1,
                )
                add_inv(
                    "failedsum", "FailedSum",
                    "Account: FailedSum\n2090-04-10 10.00 DEP B\n"
                    "Increases: 10.00\nDecreases: 0.00\nCount: 1\nOpening: 100.00\nClosing: 115.00\n",
                    1,
                )
                from collator import statement_register

                plugged_period = statement_register._period_id(
                    "Plugged", "USD", plugged_src, "2090-04-01", "2090-04-30",
                )
                plugs_csv = base / "plugs.csv"
                plugs_csv.write_text(
                    "plug,account_period,amount,currency,reason,reviewer\n"
                    f"PL1,{plugged_period},5.00,USD,Invented rounding plug,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "plugs", plugs_csv, table="plugs", why="invented")

                # Sign conflict must stay unknown even on truncated end (until < period until).
                for until in ("2090-04-15", "2090-04-30"):
                    bad = daily_balances.balances(ws, {
                        "since": "2090-04-01", "until": until,
                        "accounts": [{"account": "BadSign", "currency": "USD"}],
                    })
                    self.assertEqual(bad["coverage"]["computed"], 0)
                    self.assertTrue(all(row["state"] == "unknown" for row in bad["days"]))
                    self.assertEqual(bad["periods"][0]["state"], "unknown")

                # Passed-with-plug period must stay unknown.
                plugged = daily_balances.balances(ws, {
                    "since": "2090-04-01", "until": "2090-04-30",
                    "accounts": [{"account": "Plugged", "currency": "USD"}],
                })
                self.assertEqual(plugged["coverage"]["computed"], 0)
                self.assertTrue(all(row["state"] == "unknown" for row in plugged["days"]))
                self.assertEqual(plugged["periods"][0]["state"], "unknown")

                # Failed sum check (without plug) must stay unknown.
                failed = daily_balances.balances(ws, {
                    "since": "2090-04-01", "until": "2090-04-30",
                    "accounts": [{"account": "FailedSum", "currency": "USD"}],
                })
                self.assertEqual(failed["coverage"]["computed"], 0)
                self.assertTrue(all(row["state"] == "unknown" for row in failed["days"]))
                self.assertEqual(failed["periods"][0]["state"], "unknown")

    def test_preceding_entries_included_in_running_balance_and_negative_zero_canonicalized(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                accounts = base / "accounts.csv"
                accounts.write_text(
                    "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                    "Checking,USD,Invented checking,checking,1,,Invented Bank,x1234,,,\n"
                    "Card,USD,Invented card,credit_card,-1,,Invented Card,x9012,,,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="accts", why="invented")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "M1,2090-03-15,Checking,USD,5.00,MARCH A,Aster\n"
                    "P0,2090-03-31,Checking,USD,-10.00,PRE A,Aster\n"
                    "A1,2090-04-12,Checking,USD,20.00,APR A,Aster\n"
                    "C1,2090-05-10,Card,USD,-100.00,PAYOFF A,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="txns", why="invented")
                amount = r"(?P<value>[-.\d]+)"
                layout = {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                }

                def reg(name, text):
                    p = base / name
                    p.write_text(text, encoding="utf-8")
                    return sources.add_paths(ws, [p]).added[0]["id"]

                march_src = reg(
                    "march.txt",
                    "Account: Checking\n2090-03-15 5.00 MARCH A\n"
                    "Increases: 5.00\nDecreases: 0.00\nCount: 1\nOpening: 95.00\nClosing: 100.00\n",
                )
                april_src = reg(
                    "april.txt",
                    "Account: Checking\n2090-03-31 -10.00 PRE A\n2090-04-12 20.00 APR A\n"
                    "Increases: 20.00\nDecreases: 10.00\nCount: 2\nOpening: 100.00\nClosing: 110.00\n",
                )
                card_src = reg(
                    "card.txt",
                    "Account: Card\n2090-05-10 100.00 PAYOFF A\n"
                    "Increases: 100.00\nDecreases: 0.00\nCount: 1\nOpening: -100.00\nClosing: 0.00\n",
                )
                bundle = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly",
                    "since": "2090-03-01", "until": "2090-04-30",
                    "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [
                        {
                            "source": march_src, "series": "checking",
                            "since": "2090-03-01", "until": "2090-03-31",
                            "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                            "set": {"account": "Checking", "currency": "USD"}, "amount_sign": 1,
                            "layout": layout,
                        },
                        {
                            "source": april_src, "series": "checking",
                            "since": "2090-04-01", "until": "2090-04-30",
                            "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                            "set": {"account": "Checking", "currency": "USD"}, "amount_sign": 1,
                            "allow_preceding_entries": True, "layout": layout,
                        },
                    ],
                }
                reg("bundle.json", json.dumps(bundle))
                card_plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly",
                    "since": "2090-05-01", "until": "2090-05-31",
                    "coverage": {"card": {"account": "Card", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [{
                        "source": card_src, "series": "card",
                        "since": "2090-05-01", "until": "2090-05-31",
                        "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                        "set": {"account": "Card", "currency": "USD"}, "amount_sign": -1,
                        "layout": layout,
                    }],
                }
                reg("card.json", json.dumps(card_plan))

                # Both full-bundle and April-only windows must include the matched 2090-03-31 posting.
                for since in ("2090-03-01", "2090-04-01"):
                    res = daily_balances.balances(ws, {
                        "since": since, "until": "2090-04-30",
                        "accounts": [{"account": "Checking", "currency": "USD"}],
                    })
                    self.assertEqual(self.day(res, "2090-04-01")["state"], "computed")
                    self.assertEqual(self.day(res, "2090-04-01")["statement_balance"], "90.00")
                    self.assertEqual(self.day(res, "2090-04-12")["statement_balance"], "110.00")
                    self.assertEqual(self.day(res, "2090-04-30")["statement_balance"], "110.00")
                    apr_period = next(p for p in res["periods"] if p["printed_closing"] == "110.00")
                    self.assertEqual(apr_period["state"], "computed")
                    self.assertEqual(apr_period["difference"], "0.00")

                # Truncated end (until < period until) still verifies full-period closing agreement and computes days.
                trunc = daily_balances.balances(ws, {
                    "since": "2090-04-01", "until": "2090-04-15",
                    "accounts": [{"account": "Checking", "currency": "USD"}],
                })
                self.assertEqual(self.day(trunc, "2090-04-01")["statement_balance"], "90.00")
                self.assertEqual(self.day(trunc, "2090-04-15")["statement_balance"], "110.00")
                self.assertEqual(trunc["periods"][0]["state"], "unknown")
                self.assertIsNone(trunc["periods"][0]["difference"])

                # Card payoff to 0.00 with statement_sign=-1 must never emit "-0.00".
                card_res = daily_balances.balances(ws, {
                    "since": "2090-05-01", "until": "2090-05-31",
                    "accounts": [{"account": "Card", "currency": "USD"}],
                })
                for day in ("2090-05-10", "2090-05-31"):
                    row = self.day(card_res, day)
                    self.assertEqual(row["state"], "computed")
                    self.assertEqual(row["statement_balance"], "0.00")
                    self.assertEqual(row["balance"], "0.00")

    def test_monthly_preserves_misfit_and_invalid_date_issues_and_scopes_coverage(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                fx = Fixture(base, profile)
                bad_csv = base / "bad.csv"
                bad_csv.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "BADDATE,not-a-date,Checking,USD,99.00,BAD DATE,Aster\n"
                    "MISFIT1,2090-04-14,Checking,USD,50.00,MISFIT,Aster,EXTRA_COL\n"
                    "BADCARD,not-a-date,Card,USD,12.00,BAD CARD,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    fx.ws, "accounting", "transactions", bad_csv, table="bad_ledger", why="invented issues",
                )
                # Scoped to Checking/USD: BADDATE and MISFIT1 preserved, BADCARD excluded, coverage scoped.
                scoped = daily_balances.balances(fx.ws, fx.request("2090-04-01", "2090-07-31", "Checking"))
                issue_ids = {issue["id"] for issue in scoped["cashflow"]["issues"]}
                self.assertIn("bad_ledger/BADDATE", issue_ids)
                self.assertIn("bad_ledger/MISFIT1", issue_ids)
                self.assertNotIn("bad_ledger/BADCARD", issue_ids)
                cov = scoped["cashflow"]["coverage"]
                self.assertEqual(cov["issues"], len(scoped["cashflow"]["issues"]))
                self.assertEqual(cov["included"], sum(g["count"] for g in scoped["cashflow"]["groups"]))
                self.assertEqual(cov["selected"], cov["included"])
                self.assertEqual(cov["included"], 3)

                # Unfiltered across both accounts: all three issues present, included reflects all 4 valid rows.
                full = daily_balances.balances(fx.ws, {"since": "2090-04-01", "until": "2090-07-31"})
                full_issue_ids = {issue["id"] for issue in full["cashflow"]["issues"]}
                self.assertEqual(full_issue_ids, {"bad_ledger/BADDATE", "bad_ledger/MISFIT1", "bad_ledger/BADCARD"})
                self.assertEqual(full["cashflow"]["coverage"]["issues"], 3)
                self.assertEqual(full["cashflow"]["coverage"]["included"], 4)
                self.assertEqual(full["cashflow"]["coverage"]["selected"], 4)

    def test_bundled_multiperiod_preceding_entries_compute_all_periods(self):
        import sys
        from _helpers import make_pdf

        if sys.platform != "darwin":
            self.skipTest("native PDF reader needs macOS")
        layout = {
            "period": r"Period: (?P<since>\d{4}-\d{2}-\d{2}) to (?P<until>\d{4}-\d{2}-\d{2})",
            "context": {"account": r"Account: (?P<value>.+)"},
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>.+)",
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
            "Period: 2090-01-01 to 2090-01-31", "Account: Card",
            "2090-01-12 -10.00 JAN ITEM",
            "Increases: 0.00", "Decreases: 10.00", "Count: 1", "Opening: 200.00", "Closing: 190.00",
        ]
        feb_lines = [
            "Period: 2090-02-01 to 2090-02-28", "Account: Card",
            "2090-01-31 -25.00 PRECEDING FEB ITEM",
            "2090-02-05 -15.00 FEB ITEM",
            "Increases: 0.00", "Decreases: 40.00", "Count: 2", "Opening: 190.00", "Closing: 150.00",
        ]
        mar_lines = [
            "Period: 2090-03-01 to 2090-03-31", "Account: Card",
            "2090-03-04 -5.00 MAR ITEM",
            "Increases: 0.00", "Decreases: 5.00", "Count: 1", "Opening: 150.00", "Closing: 145.00",
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                ws = workspace.init(base / "ws", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                accts = base / "accounts.csv"
                accts.write_text("account,currency,name,type,statement_sign\nCard,USD,Card,checking,1\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "accounts", accts, table="accts", why="invented")
                txs = base / "txs.csv"
                txs.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "J1,2090-01-12,Card,USD,-10.00,JAN ITEM,Aster\n"
                    "F0,2090-01-31,Card,USD,-25.00,PRECEDING FEB ITEM,Aster\n"
                    "F1,2090-02-05,Card,USD,-15.00,FEB ITEM,Aster\n"
                    "M1,2090-03-04,Card,USD,-5.00,MAR ITEM,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", txs, table="txs", why="invented")
                jan_path = make_pdf(base / "jan.pdf", [jan_lines])
                bundle_path = make_pdf(base / "feb-mar.pdf", [feb_lines, mar_lines])
                jan_sid = sources.add_paths(ws, [jan_path]).added[0]["id"]
                bundle_sid = sources.add_paths(ws, [bundle_path]).added[0]["id"]
                common = {
                    "series": "card",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Card", "currency": "USD"},
                    "amount_sign": 1, "allow_preceding_entries": True, "layout": layout,
                }
                inv = base / "inv.json"
                inv.write_text(json.dumps({
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly",
                    "since": "2090-01-01", "until": "2090-03-31",
                    "coverage": {"card": {"account": "Card", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [
                        {**common, "source": jan_sid, "since": "2090-01-01", "until": "2090-01-31"},
                        {**common, "source": bundle_sid, "since": "2090-02-01", "until": "2090-02-28"},
                        {**common, "source": bundle_sid, "since": "2090-03-01", "until": "2090-03-31"},
                    ],
                }), encoding="utf-8")
                sources.add_paths(ws, [inv])

                res = daily_balances.balances(ws, {
                    "since": "2090-02-01", "until": "2090-03-31",
                    "accounts": [{"account": "Card", "currency": "USD"}],
                })
                self.assertEqual([p["state"] for p in res["periods"]], ["computed", "computed"])
                self.assertEqual(self.day(res, "2090-02-01")["statement_balance"], "165.00")
                self.assertEqual(self.day(res, "2090-02-28")["statement_balance"], "150.00")
                self.assertEqual(self.day(res, "2090-03-31")["statement_balance"], "145.00")


if __name__ == "__main__":
    unittest.main()
