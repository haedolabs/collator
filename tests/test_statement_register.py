"""Statement register contracts over invented bank, card, and table records."""
import contextlib
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch

from collator import ROOT, cli, package_tables, packages, receipts, sources, statement_ledger, statement_register, workspace
from _helpers import PROFILES, TempCache


class Fixture:
    def __init__(self, base, profile, *, fenced_csv=False, invalid_registration=False):
        self.ws = workspace.init(base / profile, profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.base = base
        self.sources = {}
        self.inventories = {}

        entities = base / f"entities-{profile}.csv"
        entities.write_text("entity,name,kind,note\naster,Aster Vale,person,Invented holder\n", encoding="utf-8")
        package_tables.import_table(
            self.ws, "statement-ledger", "entities", entities, table="invented_entities", why="invented entities",
        )
        accounts = base / f"accounts-{profile}.csv"
        checking_type = "unknown-type" if invalid_registration else "checking"
        checking_sign = "0" if invalid_registration else "1"
        checking_opened = "not-a-date" if invalid_registration else "01/01/2090"
        accounts.write_text(
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
            f"Checking,USD,Household checking,{checking_type},{checking_sign},aster,Invented Bank,x1234,{checking_opened},,\n"
            "Savings,USD,Reserve savings,savings,-1,aster,Invented Bank,x5678,,,\n"
            "Card,USD,Everyday card,credit_card,-1,aster,Invented Card,x9012,,08/31/2090,\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "accounts", accounts, table="invented_accounts", why="invented accounts",
        )

        specifications = [
            ("checking_jan", "Checking", "2090-01-15", "50.00", "CHECK-JAN", "100.00", "150.00"),
            ("checking_feb", "Checking", "2090-02-15", "50.00", "CHECK-FEB", "140.00", "190.00"),
            ("checking_apr", "Checking", "2090-04-15", "50.00", "CHECK-APR", "190.00", "240.00"),
            ("savings_jan", "Savings", "2090-01-20", "50.00", "SAVE-JAN", "0.00", "50.00"),
            ("savings_feb", "Savings", "2090-02-20", "25.00", "SAVE-FEB", "50.00", "75.00"),
            ("savings_apr", "Savings", "2090-04-10", "25.00", "SAVE-APR", "75.00", "100.01"),
            ("card_jun", "Card", "2090-06-15", "-20.00", "CARD-JUN", "0.00", "-20.00"),
            ("card_jul", "Card", "2090-07-15", "-30.00", "CARD-JUL", "-20.00", "-50.00"),
            ("card_aug", "Card", "2090-08-15", "-40.00", "CARD-AUG", "-50.00", "-90.00"),
        ]
        declarations = {}
        working_rows = []
        for key, account, day, amount, memo, opening, closing in specifications:
            month = day[5:7]
            text = self.statement(account, day, amount, memo, opening, closing, malformed=key == "card_jul")
            self.sources[key] = self.register(f"{account.lower()}-{day[:7]}.txt", text)
            declarations[key] = self.declaration(
                self.sources[key], account.lower(), account, day[:7] + "-01", self.month_end(day), amount,
                amount_sign=-1 if account == "Card" else 1,
            )
            working_amount = amount[1:] if account == "Card" else amount
            working_rows.append([key, day, account, "USD", working_amount, memo, "Aster"])

        csv_text = "Posted,Net,Memo\n2090-09-15,12.50,CSV-SEP\n"
        self.sources["csv"] = self.register(
            "unregistered.csv", csv_text, fences=["financial"] if fenced_csv else [],
        )
        declarations["csv"] = {
            "source": self.sources["csv"], "series": "unregistered", "since": "2090-09-01", "until": "2090-09-30",
            "map": {"date": "Posted", "amount": "Net", "description": "Memo"},
            "set": {"account": "Unregistered", "currency": "USD"},
        }
        working_rows.append(["csv", "2090-09-15", "Unregistered", "USD", "12.50", "CSV-SEP", "Aster"])

        ledger = base / f"ledger-{profile}.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            + "".join(",".join(row) + "\n" for row in working_rows),
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented statement ledger",
        )

        checking_plan = self.plan(
            "2090-01-01", "2090-04-30", {"checking": ("Checking", "USD")},
            [self.with_period(declarations["checking_jan"], "2090-01-01", "2090-01-31"),
             self.with_period(declarations["checking_feb"], "2090-02-01", "2090-02-28"),
             self.with_period(declarations["checking_apr"], "2090-04-01", "2090-04-30")],
        )
        self.inventories["checking"] = self.register("checking-inventory.json", json.dumps(checking_plan))
        self.inventories["duplicate"] = self.register("checking-duplicate.json", json.dumps(checking_plan, indent=2))
        self.inventories["overlap"] = self.register(
            "checking-overlap.json",
            json.dumps(self.plan(
                "2090-04-15", "2090-04-30", {"checking": ("Checking", "USD")},
                [self.with_period(declarations["checking_apr"], "2090-04-15", "2090-04-30")],
            )),
        )
        self.inventories["savings_early"] = self.register(
            "savings-early.json",
            json.dumps(self.plan(
                "2090-01-01", "2090-02-28", {"savings": ("Savings", "USD")},
                [self.with_period(declarations["savings_jan"], "2090-01-01", "2090-01-31"),
                 self.with_period(declarations["savings_feb"], "2090-02-01", "2090-02-28")],
            )),
        )
        self.inventories["savings_late"] = self.register(
            "savings-late.json",
            json.dumps(self.plan(
                "2090-04-01", "2090-04-30", {"savings": ("Savings", "USD")},
                [self.with_period(declarations["savings_apr"], "2090-04-01", "2090-04-30")],
            )),
        )
        self.inventories["card"] = self.register(
            "card-inventory.json",
            json.dumps(self.plan(
                "2090-06-01", "2090-08-31", {"card": ("Card", "USD")},
                [self.with_period(declarations["card_jun"], "2090-06-01", "2090-06-30"),
                 self.with_period(declarations["card_jul"], "2090-07-01", "2090-07-31"),
                 self.with_period(declarations["card_aug"], "2090-08-01", "2090-08-31")],
            )),
        )
        self.inventories["csv"] = self.register(
            "csv-inventory.json",
            json.dumps(self.plan(
                "2090-09-01", "2090-09-30", {"unregistered": ("Unregistered", "USD")}, [declarations["csv"]],
            )),
        )

    @staticmethod
    def month_end(day):
        return {"01": "2090-01-31", "02": "2090-02-28", "04": "2090-04-30", "06": "2090-06-30",
                "07": "2090-07-31", "08": "2090-08-31"}[day[5:7]]

    def register(self, name, text, fences=()):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(self.ws, [path], fences=list(fences)).added[0]["id"]

    @staticmethod
    def statement(account, day, amount, memo, opening, closing, malformed=False):
        value = Decimal(amount)
        increases = amount if value > 0 else "0.00"
        decreases = format(abs(value), ".2f") if value < 0 else "0.00"
        return (
            f"Account: {account}\n{day} {amount} {memo}\n"
            f"Increases: {increases}\nDecreases: {decreases}\nCount: 1\n"
            f"Opening: {opening}\nClosing: {closing}\n" + ("UNDECLARED LINE\n" if malformed else "")
        )

    @staticmethod
    def layout():
        amount = r"(?P<value>[-.\d]+)"
        return {
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>.+)",
            "ignore": [],
            "context": {"account": r"Account: (?P<value>.+)"},
            "controls": {
                "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                "count": "Count: " + amount, "opening": "Opening: " + amount, "closing": "Closing: " + amount,
            },
        }

    def declaration(self, source, series, account, since, until, amount, amount_sign=1):
        return {
            "source": source, "series": series, "since": since, "until": until,
            "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
            "set": {"account": account, "currency": "USD"}, "layout": self.layout(), "amount_sign": amount_sign,
        }

    @staticmethod
    def with_period(declaration, since, until):
        return {**declaration, "since": since, "until": until}

    @staticmethod
    def plan(since, until, accounts, declarations):
        return {
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": since, "until": until,
            "coverage": {series: {"account": account, "currency": currency}
                         for series, (account, currency) in accounts.items()},
            "identify_by": ["description"], "sources": declarations,
        }

    def request(self, **changes):
        request = {"since": "2090-01-01", "until": "2090-12-31", "check": False}
        request.update(changes)
        return request


class StatementRegisterTests(unittest.TestCase):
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
    def period(result, account, since):
        return next(row for row in result["periods"] if row["account"] == account and row["since"] == since)

    @staticmethod
    def cell(result, account, month):
        row = next(row for row in result["grid"]["rows"] if row["account"] == account)
        return next(cell for cell in row["cells"] if cell["month"] == month)

    def test_declarations_stable_ids_duplicate_periods_gaps_and_grid(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            request = fx.request()
            result = statement_register.register(fx.ws, request)
            self.assertEqual(result["schema"], "factualfilings.statement-register/0.1")
            self.assertEqual(result["entities"], [{"entity": "aster", "name": "Aster Vale", "kind": "person"}])
            self.assertEqual([row["account"] for row in result["accounts"]], ["Card", "Checking", "Savings", "Unregistered"])
            self.assertEqual(result["coverage"]["inventories"], 7)
            self.assertEqual(result["coverage"]["checked"], 0)
            self.assertEqual(len(result["periods"]), 11)
            january = self.period(result, "Checking", "2090-01-01")
            expected = "ap-" + hashlib.sha256(
                "\x1f".join(["Checking", "USD", fx.sources["checking_jan"], "2090-01-01", "2090-01-31"]).encode()
            ).hexdigest()[:12]
            self.assertEqual(january["account_period"], expected)
            self.assertEqual({row["inventory"] for row in january["inventories"]},
                             {fx.inventories["checking"], fx.inventories["duplicate"]})
            self.assertTrue(all(row["status"] == "not_checked" for row in january["inventories"]))
            self.assertEqual((january["opening"], january["closing"], january["source_state"]), (None, None, "unknown"))
            self.assertEqual(january["checks"]["sum"]["state"], "not_checked")
            self.assertEqual(january["checks"]["previous_balance"]["state"], "not_checked")
            self.assertEqual({gap["class"] for gap in result["gaps"]}, {"prior_to", "gap", "after"})
            self.assertTrue(any(gap["account"] == "Checking" and gap["class"] == "gap"
                                and gap["since"] == "2090-03-01" and gap["until"] == "2090-03-31"
                                for gap in result["gaps"]))
            self.assertTrue(any(gap["account"] == "Savings" and gap["class"] == "gap"
                                and gap["since"] == "2090-03-01" for gap in result["gaps"]))
            self.assertEqual(self.cell(result, "Checking", "2090-04")["coverage"], "covered")
            self.assertEqual(self.cell(result, "Card", "2090-01")["coverage"], "missing")
            self.assertEqual(self.cell(result, "Card", "2090-09")["coverage"], "outside")
            self.assertIsNone(self.cell(result, "Card", "2090-01")["checks"])
            self.assertEqual(result, statement_register.register(fx.ws, request))
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_every_reconciliation_and_continuity_check_state(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            result = statement_register.register(fx.ws, fx.request(check=True))
            january = self.period(result, "Checking", "2090-01-01")
            february = self.period(result, "Checking", "2090-02-01")
            april = self.period(result, "Checking", "2090-04-01")
            overlap = self.period(result, "Checking", "2090-04-15")
            self.assertEqual(january["checks"]["date_gap"], {
                "state": "first_period", "previous": None, "missing_days": 0,
            })
            self.assertEqual(january["checks"]["sum"]["state"], "passed")
            self.assertEqual(january["checks"]["previous_balance"]["state"], "first_period")
            self.assertEqual(february["checks"]["date_gap"]["state"], "passed")
            self.assertEqual(february["checks"]["previous_balance"], {
                "state": "failed", "previous_closing": "150.00", "opening": "140.00", "difference": "-10.00",
            })
            self.assertEqual(april["checks"]["date_gap"]["state"], "gap")
            self.assertEqual(april["checks"]["date_gap"]["missing_days"], 31)
            self.assertEqual(april["checks"]["previous_balance"]["state"], "gap")
            self.assertEqual(overlap["checks"]["date_gap"]["state"], "overlap")
            self.assertEqual(overlap["checks"]["date_gap"]["missing_days"], -16)
            self.assertEqual(overlap["checks"]["previous_balance"]["state"], "unknown")
            self.assertEqual(self.period(result, "Savings", "2090-02-01")["checks"]["previous_balance"]["state"], "passed")
            savings_apr = self.period(result, "Savings", "2090-04-01")
            self.assertEqual(savings_apr["checks"]["sum"]["state"], "failed")
            self.assertEqual(savings_apr["checks"]["sum"]["difference"], "-0.01")
            card_jul = self.period(result, "Card", "2090-07-01")
            self.assertEqual(card_jul["source_state"], "failed")
            self.assertTrue(card_jul["failed_reasons"])
            self.assertEqual(card_jul["checks"]["sum"]["state"], "not_computed")
            self.assertEqual(card_jul["checks"]["previous_balance"]["state"], "unknown")
            self.assertEqual(self.period(result, "Card", "2090-08-01")["checks"]["previous_balance"]["state"], "unknown")
            self.assertEqual(self.cell(result, "Savings", "2090-02")["checks"], "passed")
            self.assertEqual(self.cell(result, "Card", "2090-07")["checks"], "unknown")
            self.assertEqual(self.cell(result, "Checking", "2090-04")["checks"], "failed")
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_unregistered_account_csv_and_sign_conflict(self):
        def check(fx):
            result = statement_register.register(fx.ws, fx.request(check=True))
            unregistered = next(row for row in result["accounts"] if row["account"] == "Unregistered")
            self.assertFalse(unregistered["registered"])
            for key in ("name", "type", "statement_sign", "entity", "institution", "number", "opened", "closed"):
                self.assertIsNone(unregistered[key], key)
            csv_period = self.period(result, "Unregistered", "2090-09-01")
            self.assertEqual(csv_period["checks"]["sum"]["state"], "not_declared")
            self.assertEqual(csv_period["inventories"], [{"inventory": fx.inventories["csv"], "status": "matched"}])
            conflicts = [p for p in result["problems"] if p["code"] == "sign_conflict" and p["account"] == "Savings"]
            self.assertEqual({p["places"][0] for p in conflicts},
                             {fx.sources["savings_jan"], fx.sources["savings_feb"], fx.sources["savings_apr"]})
            ledger_request = fx.request()
            ledger = statement_ledger.ledger(fx.ws, {
                key: value for key, value in ledger_request.items() if key in ("since", "until", "inventories")
            })
            self.assertEqual(
                {p["places"][0] for p in ledger["problems"] if p["code"] == "sign_conflict" and p["account"] == "Savings"},
                {fx.sources["savings_jan"], fx.sources["savings_feb"], fx.sources["savings_apr"]},
            )
            self.assertEqual(self.cell(result, "Unregistered", "2090-09")["checks"], "unknown")
        self.both(check)

    def test_explicit_inventory_partial_month_and_no_statements(self):
        def check(fx):
            result = statement_register.register(fx.ws, fx.request(
                since="2090-04-01", until="2090-04-30", inventories=[fx.inventories["overlap"]], check=True,
            ))
            self.assertEqual([row["account"] for row in result["accounts"]], ["Checking"])
            self.assertEqual(self.cell(result, "Checking", "2090-04")["coverage"], "partial")
            self.assertEqual([(gap["class"], gap["since"], gap["until"]) for gap in result["gaps"]],
                             [("prior_to", "2090-04-01", "2090-04-14")])
            later = statement_register.register(fx.ws, fx.request(
                since="2091-01-01", until="2091-12-31", inventories=[fx.inventories["checking"]],
            ))
            self.assertEqual([(gap["class"], gap["since"], gap["until"]) for gap in later["gaps"]],
                             [("no_statements", "2091-01-01", "2091-12-31")])
            self.assertEqual(later["periods"], [])
        self.both(check)

    def test_invalid_registration_fields_are_problems_and_stay_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = Fixture(Path(tmp), "research-archive", invalid_registration=True)
            result = statement_register.register(fx.ws, fx.request(inventories=[fx.inventories["overlap"]]))
            checking = result["accounts"][0]
            self.assertEqual((checking["type"], checking["statement_sign"], checking["opened"]), (None, None, None))
            self.assertEqual({p["code"] for p in result["problems"]},
                             {"invalid_account_type", "invalid_statement_sign", "invalid_opened"})

    def test_request_validation_and_assistant_refusal_do_not_write(self):
        def check(fx):
            before = fx.ws.records_log.read_bytes()
            for request in (None, {}, fx.request(unknown=True), fx.request(since="2090-02-30"),
                            fx.request(since="2091-01-01", until="2090-01-01"), fx.request(check="yes"),
                            fx.request(inventories=["not-a-source"]), fx.request(boundary="export")):
                with self.subTest(request=request), self.assertRaises(statement_register.RegisterError):
                    statement_register.register(fx.ws, request)
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                with self.assertRaisesRegex(statement_register.RegisterError, "Only the person"):
                    statement_register.register(fx.ws, fx.request())
            self.assertEqual(fx.ws.records_log.read_bytes(), before)
        self.both(check)

    def test_cli_json_and_one_line_summary(self):
        def check(fx):
            for as_json in (False, True):
                output, errors = io.StringIO(), io.StringIO()
                argv = ["statement-register", json.dumps(fx.request()), "-w", str(fx.ws.root)]
                if as_json:
                    argv.append("--json")
                with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                    code = cli.main(argv)
                self.assertEqual((code, errors.getvalue()), (0, ""))
                if as_json:
                    self.assertEqual(json.loads(output.getvalue())["schema"], statement_register.SCHEMA)
                else:
                    self.assertIn("Statement register: 4 accounts; 11 periods; 0 checked; 0 withheld.", output.getvalue())
        self.both(check)

    def test_withheld_source_is_counted_and_never_named(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                fx = Fixture(Path(tmp), profile, fenced_csv=True)
                before = fx.ws.records_log.read_bytes()
                for options in ({"boundary": "local"}, {"for_export": True}):
                    with self.subTest(options=options):
                        result = statement_register.register(fx.ws, fx.request(**options))
                        rendered = json.dumps(result)
                        self.assertGreater(result["coverage"]["withheld"], 0)
                        self.assertNotIn(fx.sources["csv"], rendered)
                        self.assertNotIn("unregistered.csv", rendered)
                        self.assertNotIn("Unregistered", rendered)
                        self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_continuity_high_water_mark_contained_overlaps_and_tied_endpoints(self):
        """Contained overlaps cannot reset the high-water mark or fabricate false gaps."""
        def make_ws(base, specs):
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            accounts = base / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Household checking,checking,1,,Invented Bank,x1234,,,\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="reg_accounts", why="accounts")
            rows = ["id,date,account,currency,amount,description,owner"]
            sids = {}
            for idx, (tag, since, until, day, amount, opening, closing) in enumerate(specs, 1):
                rows.append(f"R{idx},{day},Checking,USD,{amount},MEMO {tag},Aster")
                stmt_path = base / f"{tag}.txt"
                stmt_path.write_text(
                    Fixture.statement("Checking", day, amount, f"MEMO {tag}", opening, closing),
                    encoding="utf-8",
                )
                sid = sources.add_paths(ws, [stmt_path]).added[0]["id"]
                sids[tag] = sid
                plan = Fixture.plan(since, until, {"checking": ("Checking", "USD")}, [{
                    "source": sid, "series": "checking", "since": since, "until": until,
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": Fixture.layout(), "amount_sign": 1,
                }])
                inv_path = base / f"{tag}.json"
                inv_path.write_text(json.dumps(plan), encoding="utf-8")
                sources.add_paths(ws, [inv_path])
            ledger_path = base / "ledger.csv"
            ledger_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
            package_tables.import_table(ws, "accounting", "transactions", ledger_path, table="reg_ledger", why="ledger")
            return ws, sids

        # Case A: P1=Apr 1..30 (100->130), P2=Apr 5..15 (100->110), P4=May 1..31 (130->160)
        with tempfile.TemporaryDirectory() as tmp:
            ws, _ = make_ws(Path(tmp), [
                ("p1", "2090-04-01", "2090-04-30", "2090-04-02", "30.00", "100.00", "130.00"),
                ("p2", "2090-04-05", "2090-04-15", "2090-04-10", "10.00", "100.00", "110.00"),
                ("p4", "2090-05-01", "2090-05-31", "2090-05-10", "30.00", "130.00", "160.00"),
            ])
            result = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-05-31", "check": True})
            self.assertEqual(result["gaps"], [])
            p1 = self.period(result, "Checking", "2090-04-01")
            p2 = self.period(result, "Checking", "2090-04-05")
            p4 = self.period(result, "Checking", "2090-05-01")
            self.assertEqual(p2["checks"]["date_gap"]["state"], "overlap")
            self.assertEqual(p2["checks"]["previous_balance"]["state"], "unknown")
            self.assertEqual(p4["checks"]["date_gap"], {
                "state": "passed", "previous": p1["account_period"], "missing_days": 0,
            })
            self.assertEqual(p4["checks"]["previous_balance"], {
                "state": "passed", "previous_closing": "130.00", "opening": "130.00", "difference": "0.00",
            })
            self.assertEqual(self.cell(result, "Checking", "2090-05")["checks"], "passed")

        # Case B: P1=Apr 1..30, P2=Apr 5..15, P3=Apr 16..20 (100% contained in P1 -> overlap, not pass)
        with tempfile.TemporaryDirectory() as tmp:
            ws, _ = make_ws(Path(tmp), [
                ("p1", "2090-04-01", "2090-04-30", "2090-04-02", "30.00", "100.00", "130.00"),
                ("p2", "2090-04-05", "2090-04-15", "2090-04-10", "10.00", "100.00", "110.00"),
                ("p3", "2090-04-16", "2090-04-20", "2090-04-18", "20.00", "110.00", "130.00"),
            ])
            result = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
            p1 = self.period(result, "Checking", "2090-04-01")
            p3 = self.period(result, "Checking", "2090-04-16")
            self.assertEqual(p3["checks"]["date_gap"], {
                "state": "overlap", "previous": p1["account_period"], "missing_days": -15,
            })
            self.assertEqual(p3["checks"]["previous_balance"]["state"], "unknown")

        # Case C: tied endpoints at Apr 30 leave May previous_balance unknown
        with tempfile.TemporaryDirectory() as tmp:
            ws, _ = make_ws(Path(tmp), [
                ("p1", "2090-04-01", "2090-04-30", "2090-04-02", "30.00", "100.00", "130.00"),
                ("p2", "2090-04-15", "2090-04-30", "2090-04-20", "40.00", "100.00", "140.00"),
                ("p4", "2090-05-01", "2090-05-31", "2090-05-10", "30.00", "130.00", "160.00"),
            ])
            result = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-05-31", "check": True})
            p4 = self.period(result, "Checking", "2090-05-01")
            self.assertEqual(p4["checks"]["date_gap"], {
                "state": "passed", "previous": None, "missing_days": 0,
            })
            self.assertEqual(p4["checks"]["previous_balance"], {
                "state": "unknown", "previous_closing": None, "opening": "130.00", "difference": None,
            })

    def test_misfit_blank_keys_and_subwindow_out_of_window_locks_and_plugs(self):
        """Misfit/blank register rows emit problems, and valid out-of-window locks/plugs do not."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")

            entities = base / "entities.csv"
            entities.write_text(
                "entity,name,kind\n"
                "aster,Aster Vale,person\n"
                ",Blank Entity,person\n"
                "misfit,Extra,person,OVERFLOW\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "entities", entities, table="bad_entities", why="entities")

            accounts = base / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Checking,checking,1,aster,Invented Bank,x1234,,,\n"
                ",USD,Blank Account,checking,1,aster,Invented Bank,x0000,,,\n"
                "Savings,USD,Savings,savings,1,aster,Invented Bank,x5678,,,,EXTRA_CELL\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="bad_accounts", why="accounts")

            ledger = base / "ledger.csv"
            ledger.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "A1,2090-04-15,Checking,USD,20.00,APRIL ENTRY,Aster\n"
                "M1,2090-05-15,Checking,USD,30.00,MAY ENTRY,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", ledger, table="bad_ledger", why="ledger")

            apr_src = sources.add_paths(ws, [base / "apr.txt" if False else (
                (base / "apr.txt").write_text(
                    Fixture.statement("Checking", "2090-04-15", "20.00", "APRIL ENTRY", "100.00", "120.00"),
                    encoding="utf-8",
                ) and (base / "apr.txt")
            )]).added[0]["id"]
            may_src = sources.add_paths(ws, [(
                (base / "may.txt").write_text(
                    Fixture.statement("Checking", "2090-05-15", "30.00", "MAY ENTRY", "120.00", "150.00"),
                    encoding="utf-8",
                ) and (base / "may.txt")
            )]).added[0]["id"]
            for name, since, until, sid in (
                ("apr-inv.json", "2090-04-01", "2090-04-30", apr_src),
                ("may-inv.json", "2090-05-01", "2090-05-31", may_src),
            ):
                p = base / name
                p.write_text(json.dumps(Fixture.plan(since, until, {"checking": ("Checking", "USD")}, [{
                    "source": sid, "series": "checking", "since": since, "until": until,
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"}, "layout": Fixture.layout(), "amount_sign": 1,
                }])), encoding="utf-8")
                sources.add_paths(ws, [p])

            apr_period = statement_register._period_id("Checking", "USD", apr_src, "2090-04-01", "2090-04-30")
            may_period = statement_register._period_id("Checking", "USD", may_src, "2090-05-01", "2090-05-31")
            head_json = json.dumps(receipts.log_head(ws), sort_keys=True, separators=(",", ":"))

            plugs = base / "plugs.csv"
            plugs.write_text(
                "id,plug,account_period,amount,currency,reason,reviewer\n"
                f"P1,P1,{apr_period},0.00,USD,April plug,Aster\n"
                "P2,P2,,5.00,USD,Blank period plug,Aster\n"
                f"P3,P3,{may_period},5.00,USD,Misfit,plug,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "plugs", plugs, table="bad_plugs", why="plugs")

            locks = base / "locks.csv"
            with locks.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["account_period", "locked_by", "locked_on", "record_head", "why"])
                writer.writerow([apr_period, "Aster", "04/30/2090", head_json, "April lock"])
                writer.writerow(["", "Aster", "05/31/2090", head_json, "Blank period lock"])
            with locks.open("a", encoding="utf-8") as handle:
                handle.write(f'{may_period},Aster,05/31/2090,"{head_json.replace(chr(34), chr(34)*2)}",extra,comma\n')
            package_tables.import_table(ws, "statement-ledger", "period_locks", locks, table="bad_locks", why="locks")

            # (10a) Corrupt/misfit and blank-key rows must all produce problems
            full = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-05-31", "check": True})
            codes = [p["code"] for p in full["problems"]]
            self.assertGreaterEqual(codes.count("invalid_entity"), 2)
            self.assertGreaterEqual(codes.count("invalid_account"), 2)
            self.assertGreaterEqual(codes.count("invalid_period_lock"), 2)
            self.assertGreaterEqual(codes.count("invalid_plug"), 2)

            # (10b) Querying ONLY May must NOT emit unknown_account_period for the valid April lock/plug
            may_only = statement_register.register(ws, {"since": "2090-05-01", "until": "2090-05-31", "check": True})
            self.assertNotIn("unknown_account_period", [p["code"] for p in may_only["problems"]])

            # A genuinely nonexistent period ID still emits unknown_account_period
            bogus_plug = base / "bogus_plug.csv"
            bogus_plug.write_text(
                "id,plug,account_period,amount,currency,reason,reviewer\n"
                "PB,PB,ap-000000000000,1.00,USD,Typo period,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "plugs", bogus_plug, table="bogus_plugs", why="bogus plug")
            after_bogus = statement_register.register(ws, {"since": "2090-05-01", "until": "2090-05-31", "check": True})
            self.assertIn("unknown_account_period", [p["code"] for p in after_bogus["problems"]])

    def test_balance_controls_compare_exact_decimal_values_not_representation(self):
        def period(opening, closing, computed):
            return {
                "account": "Checking", "currency": "USD", "source": "src-000000000000",
                "_declares_balances": True,
                "_controls": [
                    {"opening": {"printed": opening[0], "places": ["src-000000000000#l1"]},
                     "closing": {"printed": closing[0], "computed": computed[0], "places": ["src-000000000000#l2"]}},
                    {"opening": {"printed": opening[1], "places": ["src-000000000000#l3"]},
                     "closing": {"printed": closing[1], "computed": computed[1], "places": ["src-000000000000#l4"]}},
                ],
            }

        periods = {"ap-test": period(("100.0", "100.00"), ("150.0", "150.00"), ("150.00", "150.0"))}
        problems = []
        statement_register._attach_balance_checks(periods, {"check": True}, problems)
        self.assertEqual(problems, [])
        self.assertEqual(periods["ap-test"]["opening"]["printed"], "100.0")
        self.assertEqual(periods["ap-test"]["closing"]["printed"], "150.0")
        self.assertEqual(periods["ap-test"]["checks"]["sum"]["state"], "passed")
        self.assertEqual(Decimal(periods["ap-test"]["checks"]["sum"]["difference"]), Decimal(0))

        periods = {"ap-test": period(("100.0", "100.01"), ("150.0", "150.00"), ("150.00", "150.0"))}
        problems = []
        statement_register._attach_balance_checks(periods, {"check": True}, problems)
        self.assertEqual([problem["code"] for problem in problems], ["control_conflict"])
        self.assertIsNone(periods["ap-test"]["opening"])

    def test_invalid_account_window_nulls_dates_and_preserves_gaps_and_grid(self):
        """Opened > closed emits invalid_account_window, nulls both dates, and keeps gap/grid coverage."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            accounts = base / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Household checking,checking,1,,Invented Bank,x1234,09/01/2090,01/01/2090,\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="inv_accounts", why="accounts")
            ledger = base / "ledger.csv"
            ledger.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "A1,2090-04-15,Checking,USD,20.00,APRIL ENTRY,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", ledger, table="inv_ledger", why="ledger")
            stmt_path = base / "apr.txt"
            stmt_path.write_text(
                Fixture.statement("Checking", "2090-04-15", "20.00", "APRIL ENTRY", "100.00", "120.00"),
                encoding="utf-8",
            )
            sid = sources.add_paths(ws, [stmt_path]).added[0]["id"]
            inv_path = base / "apr.json"
            inv_path.write_text(json.dumps(Fixture.plan("2090-04-01", "2090-04-30", {"checking": ("Checking", "USD")}, [{
                "source": sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": "Checking", "currency": "USD"}, "layout": Fixture.layout(), "amount_sign": 1,
            }])), encoding="utf-8")
            sources.add_paths(ws, [inv_path])

            result = statement_register.register(ws, {"since": "2090-01-01", "until": "2090-12-31", "check": True})
            checking = result["accounts"][0]
            self.assertIsNone(checking["opened"])
            self.assertIsNone(checking["closed"])
            self.assertIn("invalid_account_window", [p["code"] for p in result["problems"]])
            self.assertEqual([(g["class"], g["since"], g["until"]) for g in result["gaps"]], [
                ("prior_to", "2090-01-01", "2090-03-31"),
                ("after", "2090-05-01", "2090-12-31"),
            ])
            cells = {cell["month"]: cell["coverage"] for cell in result["grid"]["rows"][0]["cells"]}
            self.assertEqual(cells["2090-04"], "covered")
            for month, cov in cells.items():
                if month != "2090-04":
                    self.assertEqual(cov, "missing", month)

    def test_delimiter_rejection_duplicate_entity_use_conflict_and_deduped_inventories(self):
        """Reject U+001F in period IDs, null duplicate entities, flag use conflicts, dedup inventories."""
        with self.assertRaises(statement_register.RegisterError) as ctx:
            statement_register._period_id("A\x1fUSD", "X", "src-000000000000", "2090-01-01", "2090-01-31")
        self.assertEqual(ctx.exception.code, "invalid_series_identity")
        with self.assertRaises(statement_register.RegisterError):
            statement_register._period_id("A", "USD\x1fX", "src-000000000000", "2090-01-01", "2090-01-31")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = workspace.init(base / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")

            entities = base / "entities.csv"
            entities.write_text(
                "id,entity,name,kind\n"
                "E1,aster,Aster Vale,person\n"
                "E2,aster,Aster Holdings,company\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "entities", entities, table="dup_entities", why="entities")
            ledger = base / "ledger.csv"
            ledger.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "R1,2090-04-10,Checking,USD,10.00,ALPHA,Aster\n"
                "R2,2090-04-12,Checking,USD,20.00,BETA,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", ledger, table="dup_ledger", why="ledger")

            csv_orig = base / "orig.csv"
            csv_orig.write_text(
                "Posted,Net,Memo,Kind\n"
                "2090-04-10,10.00,ALPHA,A\n"
                "2090-04-12,20.00,BETA,B\n",
                encoding="utf-8",
            )
            orig_sid = sources.add_paths(ws, [csv_orig]).added[0]["id"]

            # One inventory with two select declarations on the same source/period -> deduped inventory entry
            inv_match = base / "inv-match.json"
            inv_match.write_text(json.dumps(Fixture.plan("2090-04-01", "2090-04-30", {"checking": ("Checking", "USD")}, [
                {
                    "source": orig_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Posted", "amount": "Net", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"},
                    "select": {"Kind": "A"}, "use": "match",
                },
                {
                    "source": orig_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                    "map": {"date": "Posted", "amount": "Net", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"},
                    "select": {"Kind": "B"}, "use": "match",
                },
            ])), encoding="utf-8")
            inv_match_sid = sources.add_paths(ws, [inv_match]).added[0]["id"]

            # Conflicting use inventory (report-only) for the exact same period
            inv_ro = base / "inv-ro.json"
            inv_ro.write_text(json.dumps(Fixture.plan("2090-04-01", "2090-04-30", {"checking": ("Checking", "USD")}, [{
                "source": orig_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                "map": {"date": "Posted", "amount": "Net", "description": "Memo"},
                "set": {"account": "Checking", "currency": "USD"},
                "use": "report-only",
            }])), encoding="utf-8")
            inv_ro_sid = sources.add_paths(ws, [inv_ro]).added[0]["id"]

            result = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": False})
            # Duplicate entity nulled (not order-dependent winner)
            self.assertEqual(result["entities"], [{"entity": "aster", "name": None, "kind": None}])
            dup_problem = next(p for p in result["problems"] if p["code"] == "duplicate_entity")
            self.assertEqual(len(dup_problem["places"]), 2)
            # Conflicting use flagged and nulled; inventories deduplicated (one entry per inventory ID)
            period = result["periods"][0]
            self.assertIsNone(period["use"])
            self.assertIn("period_use_conflict", [p["code"] for p in result["problems"]])
            inv_ids = [row["inventory"] for row in period["inventories"]]
            self.assertEqual(inv_ids, sorted([inv_match_sid, inv_ro_sid]))


if __name__ == "__main__":
    unittest.main()
