"""Scoped review questions from invented statements."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _helpers import PROFILES, TempCache
from test_household_cashflow import HouseholdFixture
from collator import ROOT, expert_findings, expert_reconciliation, household_cashflow, owned, package_tables, packages, sources, workspace


class ExpertFindingTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def fixture(self, profile, **options):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = HouseholdFixture(Path(tmp.name), profile, **options)
        if not options.get("fenced"):
            workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
        return fx

    def findings(self, fx, **scope):
        request = fx.request(for_export=True, **scope)
        return expert_findings.collect(fx.ws, request, household_cashflow.report(fx.ws, request))

    def test_gaps_include_both_edges_and_only_selected_account(self):
        for profile in PROFILES:
            fx = self.fixture(profile)
            rows = self.findings(fx, since="2090-03-14", until="2090-05-31",
                                 accounts=[{"account": "Checking", "currency": "USD"}])
            gaps = [(r["account"], r["since"], r["until"], r["impact"]) for r in rows if "since" in r]
            self.assertEqual(gaps, [("Checking", "2090-03-14", "2090-03-31", None),
                                    ("Checking", "2090-05-01", "2090-05-31", None)])
            self.assertNotIn("Savings", json.dumps(rows))

    def test_unreviewed_postings_and_unmatched_original(self):
        for profile in PROFILES:
            fx = self.fixture(profile, confirm=False, reverse_missing=True)
            rows = self.findings(fx)
            self.assertEqual(rows, self.findings(fx))
            self.assertEqual({r["row"] for r in rows if r["kind"] == "judgment"}, {"cash_rows/T1", "cash_rows/T2"})
            self.assertTrue(any(r["kind"] == "evidence" and r["places"] == [fx.sources["Checking"] + "#l3"]
                                and r["impact"] is None for r in rows), rows)

    def test_wholly_missing_window_and_unknown_account(self):
        for profile in PROFILES:
            fx = self.fixture(profile)
            rows = self.findings(fx, since="2090-05-01", until="2090-06-03",
                                 accounts=[{"account": "Checking", "currency": "USD"}])
            self.assertEqual([(r["account"], r["since"], r["until"], r["impact"]) for r in rows],
                             [("Checking", "2090-05-01", "2090-06-03", None)])
            unknown = self.findings(fx, accounts=[{"account": "Unregistered selection", "currency": "USD"}])
            self.assertNotIn("Unregistered selection", json.dumps(unknown))
            self.assertTrue(any(r["kind"] == "record" and r["impact"] is None for r in unknown))

    def test_continuity_difference_has_both_printed_controls(self):
        for profile in PROFILES:
            fx = self.fixture(profile)
            plan = json.loads(json.dumps(fx.plan))
            plan.update(since="2090-05-01", until="2090-05-31")
            for declaration, opening in zip(plan["sources"], (7996, 1750)):
                account = declaration["series"]
                path = fx.base / (account + "-next.txt")
                path.write_text(f"Account: {account}\nOpening: {opening}\nClosing: {opening}\n"
                                "Increases: 0\nDecreases: 0\nCount: 0\n", encoding="utf-8")
                sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
                declaration.update(source=sid, since=plan["since"], until=plan["until"])
            rows = self.findings(fx, until=plan["until"], inventories=[fx.inventory, fx.add_inventory(plan)])
            self.assertEqual(len(rows), 1, rows)
            self.assertEqual((rows[0]["account"], rows[0]["since"], rows[0]["until"], rows[0]["impact"]),
                             ("Checking", "2090-04-30", "2090-05-01", "1"))
            self.assertEqual(len(rows[0]["places"]), 2)

    def test_fence_added_after_report(self):
        for profile in PROFILES:
            fx = self.fixture(profile, confirm=False)
            req = fx.request(for_export=True)
            old = household_cashflow.report(fx.ws, req)
            self.assertTrue(old["postings"])
            sources.set_fences(fx.ws, fx.sources["Savings"], add=["notes"], why="Withhold this statement.")
            rows = expert_findings.collect(fx.ws, req, old)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["places"], [])
            self.assertFalse({"account", "since", "row"} & rows[0].keys())

    def test_complete_redacted_and_assistant(self):
        for profile in PROFILES:
            fx = self.fixture(profile, fenced=True)
            req = fx.request()
            internal = household_cashflow.report(fx.ws, req)
            self.assertEqual(internal["status"], "complete")
            external = household_cashflow.report(fx.ws, {**req, "for_export": True})
            findings = expert_findings.collect(fx.ws, req, external)
            self.assertEqual(findings, expert_findings.collect(fx.ws, req, internal))
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0]["places"], [])
            self.assertFalse({"account", "currency", "since", "row"} & findings[0].keys())
            with patch.dict(os.environ, COLLATOR_ASSISTANT="1"):
                with self.assertRaises(household_cashflow.CashflowError):
                    expert_findings.collect(fx.ws, req, external)
            clean = self.fixture(profile)
            self.assertEqual(self.findings(clean), [])

    def test_opened_and_closed_account_dates_align_with_household_cashflow_gaps(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                base = Path(tmp.name)
                ws = workspace.init(base / "opened-ws", profile)
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                accounts = base / "accounts.csv"
                accounts.write_text(
                    "id,account,currency,name,type,statement_sign,entity,opened,closed\n"
                    "C,Checking,USD,Household checking,checking,1,,2090-04-15,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "accounts", accounts,
                                            table="cash_accounts", why="Invented account with opened date.")
                stmt = base / "Checking.txt"
                stmt.write_text(
                    "Account: Checking\n2090-04-20 -100 spending SHOP\n"
                    "Opening: 10000\nClosing: 9900\nIncreases: 0\nDecreases: 100\nCount: 1\n",
                    encoding="utf-8",
                )
                stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
                working = base / "working.csv"
                working.write_text(
                    "id,date,account,currency,amount,kind,description\n"
                    "R1,2090-04-20,Checking,USD,-100,spending,SHOP\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", working,
                                            table="cash_rows", why="Invented transaction rows.")
                layout = {
                    "entry": r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>.+)",
                    "context": {"account": r"Account: (?P<value>.+)"}, "ignore": [],
                    "controls": {name: name.title() + r": (?P<value>[-.\d]+)"
                                 for name in ("opening", "closing", "increases", "decreases", "count")},
                }
                identity = {"account": "Checking", "currency": "USD"}
                plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-04-15", "until": "2090-04-30",
                    "coverage": {"Checking": identity}, "identify_by": ["description"],
                    "sources": [{"source": stmt_sid, "series": "Checking", "since": "2090-04-15", "until": "2090-04-30",
                                 "map": {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"},
                                 "set": identity, "layout": layout}],
                }
                inv_path = base / "inv.json"
                inv_path.write_text(json.dumps(plan), encoding="utf-8")
                inv = sources.add_paths(ws, [inv_path]).added[0]["id"]
                req = {
                    "since": "2090-04-01", "until": "2090-04-30",
                    "accounts": [identity], "inventories": [inv], "for_export": True,
                }
                cash = household_cashflow.report(ws, req)
                self.assertEqual(cash["status"], "blocked", cash)
                rows = expert_findings.collect(ws, req, cash)
                gaps = [(r["account"], r["since"], r["until"], r["impact"]) for r in rows if r["kind"] == "record"]
                self.assertEqual(gaps, [("Checking", "2090-04-01", "2090-04-14", None)], rows)

                # expert_reconciliation preserves the verified schedule because dated record gaps are emitted.
                sched = base / "opened-schedule.txt"
                sched.write_text("Gross outflows: $100\n", encoding="utf-8")
                sid = sources.add_paths(ws, [sched]).added[0]["id"]
                reconciled = expert_reconciliation.report(ws, {
                    "scope": req, "issue": "opened-gap", "figure": "external_outflows",
                    "reported": {"since": req["since"], "until": req["until"], "accounts": req["accounts"],
                                 "currency": "USD", "definition": "gross_outflows", "amount": "100",
                                 "quote": "Gross outflows: $100", "place": sid + "#l1"},
                    "adjustments": [], "reviewer": "Aster", "reason": "Preserve reported schedule during gap.",
                })
                self.assertEqual(reconciled["status"], "blocked", reconciled)
                self.assertIsNotNone(reconciled["reported"])
                self.assertEqual(reconciled["reported"]["amount"], "100")

                # Also verify closed date inside the window emits both leading and trailing gaps.
                owned.own(ws, "cash_accounts", why="Record invented account closed date.")
                owned.write(ws, "cash_accounts", "set", "C", {"closed": "2090-04-20"},
                            why="Set invented closed date inside requested window.")
                plan_short = json.loads(json.dumps(plan))
                plan_short.update(since="2090-04-15", until="2090-04-20")
                plan_short["sources"][0]["until"] = "2090-04-20"
                inv_short_path = base / "inv-short.json"
                inv_short_path.write_text(json.dumps(plan_short), encoding="utf-8")
                inv_short = sources.add_paths(ws, [inv_short_path]).added[0]["id"]
                req_short = {**req, "inventories": [inv_short]}
                cash_short = household_cashflow.report(ws, req_short)
                self.assertEqual(cash_short["status"], "blocked", cash_short)
                rows_short = expert_findings.collect(ws, req_short, cash_short)
                gaps_short = [(r["account"], r["since"], r["until"]) for r in rows_short if r["kind"] == "record"]
                self.assertEqual(gaps_short, [("Checking", "2090-04-01", "2090-04-14"),
                                              ("Checking", "2090-04-21", "2090-04-30")], rows_short)
