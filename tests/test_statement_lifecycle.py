"""One invented workspace through the full statement-ledger lifecycle."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from collator import (
    ROOT, activity_report, category_rules, daily_balances, item_matching, leads, owned, package_tables, packages, relations, transfer_matching,
    sources, statement_ledger, statement_register, workbook_sync, workspace,
)
from outputs import xlsx
from _helpers import PROFILES, TempCache


PERSON = {key: value for key, value in os.environ.items()
          if key not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def import_rows(self, ws, package, dataset, name, table, lines):
        path = self.base / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        package_tables.import_table(ws, package, dataset, path, table=table, why="invented lifecycle fixture")

    def add_source(self, ws, name, text):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(ws, [path]).added[0]["id"]

    def inventory(self, ws, account, since, until, source, amount_sign=1):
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
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z0-9 #]+)",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount, "closing": "Closing: " + amount,
                    },
                },
            }],
        }
        return self.add_source(ws, account.lower() + "-inventory.json", json.dumps(plan))

    def fixture(self, profile):
        base = self.base / self._testMethodName / profile
        base.mkdir(parents=True)
        ws = workspace.init(base / "workspace", profile)
        for package in ("accounting", "statement-ledger", "check-images"):
            packages.install(ws, ROOT / "packages" / package)
        self.import_rows(ws, "statement-ledger", "entities", "entities.csv", "invented_entities", [
            "entity,name,kind", "aster,Aster Vale,person",
        ])
        self.import_rows(ws, "statement-ledger", "accounts", "accounts.csv", "invented_accounts", [
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note",
            "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,,,",
            "Card,USD,Everyday card,credit_card,-1,aster,Invented Card,x9012,,,",
        ])
        self.import_rows(ws, "accounting", "transactions", "ledger.csv", "invented_ledger", [
            "id,date,account,currency,amount,description,owner",
            "A1,2090-04-15,Checking,USD,-50.00,CHECK 1001,Aster",
            "B1,2090-04-15,Savings,USD,50.00,TRANSFER IN,Aster",
            "C1,2090-06-15,Card,USD,20.00,CARD 1,Aster",
        ])
        checking = self.add_source(ws, "checking.txt",
            "Account: Checking\n2090-04-15 -50.00 CHECK 1001\n"
            "Increases: 0.00\nDecreases: 50.00\nCount: 1\nOpening: 100.00\nClosing: 50.00\n")
        savings = self.add_source(ws, "savings.txt",
            "Account: Savings\n2090-04-15 50.00 TRANSFER IN\n"
            "Increases: 50.00\nDecreases: 0.00\nCount: 1\nOpening: 0.00\nClosing: 50.00\n")
        card = self.add_source(ws, "card.txt",
            "Account: Card\n2090-06-15 -20.00 CARD 1\n"
            "Increases: 0.00\nDecreases: 20.00\nCount: 1\nOpening: 0.00\nClosing: -20.00\n")
        checking_inventory = self.add_source(ws, "combined-inventory.json", json.dumps({
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {
                "checking": {"account": "Checking", "currency": "USD"},
                "savings": {"account": "Savings", "currency": "USD"},
            },
            "identify_by": ["description"],
            "sources": [
                {"source": checking, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                 "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                 "set": {"account": "Checking", "currency": "USD"}, "amount_sign": 1,
                 "layout": {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z0-9 #]+)",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + r"(?P<value>[-.\d]+)",
                        "decreases": "Decreases: " + r"(?P<value>[-.\d]+)",
                        "count": "Count: " + r"(?P<value>[-.\d]+)",
                        "opening": "Opening: " + r"(?P<value>[-.\d]+)",
                        "closing": "Closing: " + r"(?P<value>[-.\d]+)",
                    },
                 }},
                {"source": savings, "series": "savings", "since": "2090-04-01", "until": "2090-04-30",
                 "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                 "set": {"account": "Savings", "currency": "USD"}, "amount_sign": 1,
                 "layout": {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z0-9 #]+)",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + r"(?P<value>[-.\d]+)",
                        "decreases": "Decreases: " + r"(?P<value>[-.\d]+)",
                        "count": "Count: " + r"(?P<value>[-.\d]+)",
                        "opening": "Opening: " + r"(?P<value>[-.\d]+)",
                        "closing": "Closing: " + r"(?P<value>[-.\d]+)",
                    },
                 }},
            ],
        }))
        card_inventory = self.inventory(ws, "Card", "2090-06-01", "2090-06-30", card, -1)
        self.import_rows(ws, "statement-ledger", "items", "items.csv", "invented_items", [
            "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status",
            "I1,item-1,check,1001,04/14/2090,Invented Market,Aster,,50.00,USD,x1234,src-aaaaaaaaaaaa#image/obs:1,reviewed",
        ])
        self.import_rows(ws, "statement-ledger", "category_taxonomy", "taxonomy.csv", "invented_taxonomy", [
            "main,sub", "Food,Groceries", "Housing,",
        ])
        self.import_rows(ws, "statement-ledger", "category_assignments", "assignments.csv", "invented_assignments", [
            "id,row,slot,main,sub,basis,run,reviewer",
            "A1,invented_ledger/A1,category_1,Food,Groceries,person,,Aster",
        ])
        self.import_rows(ws, "statement-ledger", "custom_field_definitions", "definitions.csv", "invented_definitions", [
            "slot,label", "1,First review slot",
        ])
        self.import_rows(ws, "statement-ledger", "custom_field_values", "allowed.csv", "invented_allowed", [
            "slot,value", "1,alpha", "1,beta",
        ])
        self.import_rows(ws, "statement-ledger", "custom_values", "custom.csv", "invented_custom", [
            "id,row,slot,value,basis,run,reviewer",
            "C1,invented_ledger/A1,1,alpha,person,,Aster",
        ])
        self.import_rows(ws, "statement-ledger", "stories", "stories.csv", "invented_stories", [
            "story,title,description,label",
            "case-review,Case review,Invented story,case review",
            "other,Other story,Invented other story,other",
        ])
        relations.relate(ws, "labeled", "invented_ledger/A1", "case review", why="invented story membership")
        self.import_rows(ws, "statement-ledger", "fx_rates", "rates.csv", "invented_rates", [
            "date,from,to,rate,kind,source_place",
            "04/15/2090,USD,USD,1,official,src-bbbbbbbbbbbb#l1",
            "04/15/2090,USD,EUR,0.5,official,src-cccccccccccc#l2",
        ])
        owned.own(ws, "invented_assignments", why="review invented assignments")
        owned.own(ws, "invented_custom", why="review invented custom values")
        category_rules.protect(ws, "invented_assignments", "protect invented assignments")
        category_rules.protect(ws, "invented_custom", "protect invented custom values")
        leads.propose(ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW, item_matching.KIND])
        transfer = next(lid for lid, _, a, b, _ in leads._links(ws, transfer_matching.SAME_DAY)
                        if a == "invented_ledger/A1" and b == "invented_ledger/B1")
        item = next(lid for lid, _, a, b, _ in leads._links(ws, item_matching.KIND)
                    if a == "invented_items/I1" and b == "invented_ledger/A1")
        with mock.patch.dict(os.environ, PERSON, clear=True):
            leads.judge(ws, [(transfer, "yes"), (item, "yes")], why="review invented lifecycle links")
        category_rules.set_rules(ws, [{
            "rule": "food-rule", "slot": "category_3", "main": "Food", "sub": "Groceries",
            "conditions": {"account": "Checking"},
        }], "run invented lifecycle category rule")
        category_rules.run(ws, "apply invented lifecycle category rule")
        return ws, {"checking": checking_inventory, "card": card_inventory}

    def manifest(self, ledger):
        return {
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": ledger["provenance"]["record_head"],
            "request": {"since": "2090-04-01", "until": "2090-07-31",
                        "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"}},
            "sheets": [{
                "name": "Transactions", "row_id": "Row ID",
                "columns": [
                    {"header": "amount", "key": "amount"},
                    {"header": "category_1", "key": "category_1"},
                    {"header": "custom_1", "key": "custom_1"},
                    {"header": "stories", "key": "stories"},
                    {"header": "verdict", "key": "verdict"},
                    {"header": "description", "key": "description"},
                ],
            }],
        }

    def test_full_lifecycle(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, inventories = self.fixture(profile)
                before = ws.records_log.read_bytes()
                register = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-07-31", "check": True})
                checking_period = next(period for period in register["periods"] if period["account"] == "Checking")
                self.assertEqual(checking_period["checks"]["sum"]["state"], "passed")
                self.assertEqual(checking_period["opening"]["printed"], "100.00")
                self.assertEqual(checking_period["closing"]["printed"], "50.00")
                ledger = statement_ledger.ledger(ws, {
                    "since": "2090-04-01", "until": "2090-07-31",
                    "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
                })
                a1 = next(row for row in ledger["rows"] if row["id"] == "invented_ledger/A1")
                self.assertEqual(a1["amount"], "-50.00")
                self.assertEqual(a1["statement_amount"], "-50.00")
                self.assertEqual(a1["transfer_state"], "confirmed")
                self.assertEqual(a1["items"][0]["match"], "confirmed")
                self.assertEqual(a1["categories"]["category_3"], {"main": "Food", "sub": "Groceries", "basis": "rule"})
                self.assertEqual(a1["stories"], [{"story": "case-review", "title": "Case review"}])
                c1 = next(row for row in ledger["rows"] if row["id"] == "invented_ledger/C1")
                self.assertEqual((c1["amount"], c1["statement_amount"]), ("20.00", "-20.00"))
                self.assertEqual(ledger["coverage"]["matched"], 3)
                daily = daily_balances.balances(ws, {"since": "2090-04-01", "until": "2090-04-30",
                                                    "accounts": [{"account": "Checking", "currency": "USD"}]})
                daily_period = next(period for period in daily["periods"] if period["account"] == "Checking")
                self.assertEqual(daily_period["printed_closing"], "50.00")
                self.assertEqual(daily_period["computed_last_day"], "50.00")
                self.assertEqual(daily_period["difference"], "0.00")
                self.assertEqual(daily["cashflow"]["groups"][0]["net"], "-50.00")
                report = activity_report.report(ws, {"since": "2090-04-01", "until": "2090-07-31"})
                sections = {section["id"]: section["rows"] for section in report["sections"]}
                self.assertEqual(len(sections["accounts"]), 3)
                self.assertEqual(len(sections["statements_detail"]), 3)
                self.assertEqual(len(sections["transfers"]), 2)
                self.assertTrue(report["evidence"])
                self.assertEqual(ws.records_log.read_bytes(), before)

                book = self.base / self._testMethodName / profile / "book.xlsx"
                sheet = {
                    "name": "Transactions",
                    "columns": [{"header": "Row ID", "kind": "text"},
                                {"header": "amount", "kind": "number"},
                                {"header": "category_1", "kind": "text"},
                                {"header": "custom_1", "kind": "text"},
                                {"header": "stories", "kind": "text"},
                                {"header": "verdict", "kind": "text"},
                                {"header": "description", "kind": "text"}],
                    "rows": [["invented_ledger/A1", "-50.00", "Housing", "beta", "other", "yes", "CHECK 1001"]],
                    "freeze_header": True,
                }
                manifest_path = self.base / self._testMethodName / profile / "manifest.json"
                manifest_path.write_text(json.dumps(self.manifest(ledger)), encoding="utf-8")
                inputs = {"workbook": str(book), "manifest": str(manifest_path)}
                xlsx.write(book, [sheet])
                with self.assertRaisesRegex(workbook_sync.SyncError, "col:verdict: no pending relationship"):
                    workbook_sync.sync(ws, inputs)
                sheet["rows"][0][5] = ""
                xlsx.write(book, [sheet])
                sync = workbook_sync.sync(ws, inputs)
                self.assertEqual(sync["category_assignments"][0]["main"], "Housing")
                self.assertEqual(sync["custom_values"][0]["value"], "beta")
                self.assertEqual(sync["story_labels"]["add"], [{"row": "invented_ledger/A1", "label": "label:other"}])
                self.assertEqual(sync["story_labels"]["remove"], [{"row": "invented_ledger/A1", "label": "label:case review"}])
                self.assertEqual(sync["verdicts"], [])
                sheet["rows"][0][1] = "-49.99"
                xlsx.write(book, [sheet])
                with self.assertRaisesRegex(workbook_sync.SyncError, "col:amount: a protected value changed"):
                    workbook_sync.sync(ws, inputs)
                self.assertEqual(ws.records_log.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
