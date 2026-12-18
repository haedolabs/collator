"""Household cash flow against invented, independently balanced statements."""
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch

from checks import quote as quote_check
from collator import (
    ROOT, cli, household_cashflow, leads, owned, package_reports, package_tables, packages, records,
    relations, sources, workspace,
)
from _helpers import PROFILES, TempCache, make_pdf


class HouseholdFixture:
    def __init__(self, base, profile, *, native_pdf=False, combined=False, rival=False, confirm=True,
                 fenced=False, printed_kind=True, reverse_missing=False, rent_kind="rent",
                 credit_date="2090-04-10", transfer_captions=True, postings=None, numbered=False, receipt=False):
        self.ws = workspace.init(base / "household", profile)
        self.base = base
        self.sources = {}
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        accounts = base / "accounts.csv"
        accounts.write_text(
            "id,account,currency,name,type,statement_sign,entity\n"
            "C,Checking,USD,Household checking,checking,1,\n"
            "S,Savings,USD,Household savings,savings,1,\n", encoding="utf-8",
        )
        self.registration = package_tables.import_table(
            self.ws, "statement-ledger", "accounts", accounts, table="cash_accounts", why="Invented accounts.",
        )["source"]
        checking = [("T1", "2090-04-10", "-2005" if combined else "-2000", "transfer", "TRANSFER DEBIT")]
        if not combined:
            checking.append(("F1", "2090-04-10", "-5", "fee", "SERVICE FEE"))
        if rival:
            checking.append(("T3", "2090-04-10", "-2000", "spending", "STORE PAYMENT"))
        savings = [
            ("T2", credit_date, "2000", "transfer", "TRANSFER CREDIT"),
            ("R1", "2090-04-12", "-750", rent_kind, "RENT PAYMENT"),
        ]
        if not transfer_captions:
            checking[0] = ("T1", "2090-04-10", "-2000", "debit", "PAYMENT")
            savings[0] = ("T2", credit_date, "2000", "credit", "DEPOSIT")
        members_by_account = {"Checking": checking, "Savings": savings} if postings is None else postings
        plan = {
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {}, "identify_by": ["description"], "sources": [],
        }
        for account, members in members_by_account.items():
            opening = 10000 if account == "Checking" else 500
            originals = [f"Account: {account}"]
            for key, day, amount, kind, memo in members:
                originals.append(f"{day} {amount} {kind} {memo}" + (f" {key}" if numbered else ""))
            with localcontext() as ctx:
                ctx.prec = 120
                amounts = [Decimal(item[2]) for item in members]
                increases = sum((value for value in amounts if value > 0), Decimal(0))
                decreases = sum((-value for value in amounts if value < 0), Decimal(0))
                closing = opening + increases - decreases
            originals.extend((f"Opening: {opening}", f"Closing: {closing:f}", f"Increases: {increases:f}",
                              f"Decreases: {decreases:f}", f"Count: {len(members)}"))
            path = base / (account + (".pdf" if native_pdf else ".txt"))
            if native_pdf:
                make_pdf(path, [originals])
            else:
                path.write_text("\n".join(originals) + "\n", encoding="utf-8")
            labels = ["financial"] if fenced and account == "Savings" else []
            meta = sources.add_paths(self.ws, [path], fences=labels).added[0]
            self.sources[account] = meta["id"]
            captures = {"date": "Day", "amount": "Amount", "description": "Memo"}
            if printed_kind:
                captures["kind"] = "Kind"
            if numbered:
                captures["transaction_id"] = "Number"
            identity = {"account": account, "currency": "USD"}
            plan["coverage"][account] = identity
            plan["sources"].append({
                "source": meta["id"], "series": account, "since": plan["since"], "until": plan["until"],
                "map": captures, "set": identity, "layout": {
                    "entry": (r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>.+)"
                              + (r" (?P<Number>\S+)" if numbered else "")),
                    "context": {"account": r"Account: (?P<value>.+)"},
                    "ignore": [],
                    "controls": {name: name.title() + r": (?P<value>[-.\d]+)"
                                 for name in ("opening", "closing", "increases", "decreases", "count")},
                },
            })
        if receipt:
            path = base / "receipt.csv"
            path.write_text("Date,Account,Currency,Signed amount,Transaction ID,Receipt\n"
                            "2090-04-10,Checking,USD,-5,F1,Q-7\n", encoding="utf-8")
            self.receipt = sources.add_paths(self.ws, [path]).added[0]["id"]
        working = base / "working.csv"
        with working.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            header = ["id", "date", "account", "currency", "amount", "kind", "description"]
            writer.writerow(header + (["transaction_id"] if numbered else []) + (["source"] if receipt else []))
            for account, members in members_by_account.items():
                for key, day, amount, kind, memo in members:
                    if reverse_missing and key == "F1":
                        continue
                    row = [key, day, account, "USD", amount, kind, memo]
                    if numbered:
                        row.append(key)
                    if receipt:
                        row.append("Checking.txt#l3 + receipt.csv#row:1" if key == "F1" else "")
                    writer.writerow(row)
        self.working = package_tables.import_table(
            self.ws, "accounting", "transactions", working, table="cash_rows", why="Invented transaction rows.",
        )["source"]
        self.plan = plan
        self.inventory = self.add_inventory(plan)
        self.pair = None
        if postings is None and not combined:
            self.pair = relations.relate(
                self.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2", lead=not confirm,
                why="Invented exact cross-account transfer.",
            )
        if rival:
            relations.relate(self.ws, "transfer_pair", "cash_rows/T3", "cash_rows/T2", lead=True,
                             why="Invented competing transfer lead.")

    def add_inventory(self, plan):
        path = self.base / "inventory.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        return sources.add_paths(self.ws, [path]).added[0]["id"]

    @staticmethod
    def request(**changes):
        return {
            "since": "2090-04-01", "until": "2090-04-30",
            "accounts": [{"account": account, "currency": "USD"} for account in ("Checking", "Savings")],
            "for_export": False, **changes,
        }


class HouseholdCashflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def fixture(self, profile="research-archive", **options):
        base = Path(tempfile.mkdtemp(dir=self.base))
        return HouseholdFixture(base, profile, **options)

    def assert_blocked(self, report, reason):
        self.assertEqual(report["status"], "blocked", report)
        self.assertTrue(any(reason in item for item in report["reasons"]), report)
        self.assertTrue(all(value is None for value in report["figures"].values()))
        self.assertIsNone(report["statement"])

    def test_both_profiles_and_cli(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                before = fx.ws.records_log.read_bytes()
                report = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(report["status"], "complete", report)
                self.assertEqual(report["figures"], {
                    "gross_inflows": "2000", "gross_outflows": "2755", "internal_transfers": "2000",
                    "external_inflows": "0", "external_outflows": "755",
                })
                self.assertRegex(report["proof_sha256"], r"^[0-9a-f]{64}$")
                self.assertEqual(report["statement"], "From 2090-04-01 through 2090-04-30, external outflows for the "
                                 "selected accounts totaled USD 755 (cash-flow proof " + report["proof_sha256"] + ").")
                self.assertEqual({row["id"]: (row["amount"], row["treatment"]) for row in report["postings"]}, {
                    "cash_rows/T1": ("-2000", "internal_transfer"), "cash_rows/T2": ("2000", "internal_transfer"),
                    "cash_rows/F1": ("-5", "spending"), "cash_rows/R1": ("-750", "spending"),
                })
                evidence = {item["place"]: item for item in report["evidence"]}
                self.assertEqual({item["source"] for item in evidence.values()}, set(fx.sources.values()))
                self.assertEqual(len(evidence), 16)
                for control in report["controls"]:
                    for name in ("opening", "closing"):
                        self.assertTrue(set(control[name]["places"]) <= evidence.keys())
                for item in evidence.values():
                    self.assertEqual(item["source"], item["place"].partition("#")[0])
                    self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", item["sha256"]))
                self.assertEqual(fx.ws.records_log.read_bytes(), before)
                with localcontext() as context:
                    context.prec = 2
                    self.assertEqual(report, household_cashflow.report(fx.ws, fx.request()))
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    code = cli.main(["household-cashflow", json.dumps(fx.request()), "--json", "-w", str(fx.ws.root)])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(buf.getvalue()), report)

    def test_controls_cover_partial_window_but_a_transfer_cannot_straddle_scope(self):
        fx = self.fixture(rent_kind="external_outflow", credit_date="2090-04-11")
        report = household_cashflow.report(fx.ws, fx.request(since="2090-04-12", until="2090-04-12"))
        self.assertEqual(report["status"], "complete", report)
        self.assertEqual(report["figures"]["external_outflows"], "750")
        self.assertEqual(report["postings"][0]["treatment"], "external_outflow")
        self.assertEqual(len(report["evidence"]), 16)
        self.assert_blocked(household_cashflow.report(fx.ws, fx.request(accounts=fx.request()["accounts"][:1])),
                            "outside the visible")
        self.assert_blocked(household_cashflow.report(fx.ws, fx.request(until="2090-04-10")), "outside the visible")
        self.assert_blocked(household_cashflow.report(fx.ws, fx.request(since="2090-03-31")), "full requested window")

    @unittest.skipUnless(sys.platform == "darwin", "native PDF reader needs macOS")
    def test_registered_pdf_page_lines_and_original_hash_on_replay(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, native_pdf=True)
                result = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual({r["id"]: r["place"] for r in result["postings"]}, {
                    "cash_rows/T1": fx.sources["Checking"] + "#p1:l2", "cash_rows/F1": fx.sources["Checking"] + "#p1:l3",
                    "cash_rows/T2": fx.sources["Savings"] + "#p1:l2", "cash_rows/R1": fx.sources["Savings"] + "#p1:l3",
                })
                meta = sources.load_meta(fx.ws, fx.sources["Checking"])
                path = sources.verified_original(fx.ws, meta)
                before = path.read_bytes()
                self.assertIn(b"-2000 ", before)
                path.chmod(0o600)
                path.write_bytes(before.replace(b"-2000 ", b"-2001 ", 1))
                stale = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(stale["status"], "blocked", stale)
                self.assertNotEqual(result["proof_sha256"], stale["proof_sha256"])
                self.assertIsNone(stale["statement"])

    def test_overlapping_inventories_cannot_supply_coverage(self):
        fx = self.fixture()
        plan = json.loads((fx.base / "inventory.json").read_text(encoding="utf-8"))
        plan["since"] = "2090-04-09"
        for source in plan["sources"]:
            source["since"] = plan["since"]
        second = fx.add_inventory(plan)
        self.assert_blocked(household_cashflow.report(fx.ws, fx.request(inventories=[fx.inventory, second])),
                            "periods overlap")

    def test_periods_must_be_contiguous_in_days_and_balances(self):
        for starts, opening, reason in (
            ("2090-05-01", 7995, None),
            ("2090-05-01", 7996, "closing and opening balances do not agree"),
            ("2090-05-02", 7995, "periods have a gap"),
        ):
            with self.subTest(starts=starts, opening=opening):
                fx = self.fixture()
                plan = json.loads((fx.base / "inventory.json").read_text(encoding="utf-8"))
                plan.update(since=starts, until="2090-05-31")
                for declaration, amount in zip(plan["sources"], (opening, 1750)):
                    account = declaration["series"]
                    statement = fx.base / (account + "-May.txt")
                    statement.write_text(
                        f"Account: {account}\nOpening: {amount}\nClosing: {amount}\n"
                        "Increases: 0\nDecreases: 0\nCount: 0\n", encoding="utf-8",
                    )
                    source = sources.add_paths(fx.ws, [statement]).added[0]["id"]
                    declaration.update(source=source, since=starts, until=plan["until"])
                next_inventory = fx.add_inventory(plan)
                result = household_cashflow.report(
                    fx.ws, fx.request(until=plan["until"], inventories=[fx.inventory, next_inventory]),
                )
                if reason:
                    self.assert_blocked(result, reason)
                else:
                    self.assertEqual(result["status"], "complete", result)
                    self.assertEqual(result["figures"]["external_outflows"], "755")

    def test_combined_unsupported_fee_and_unaccounted_original(self):
        for options, reason in (
            ({"combined": True}, "unambiguous reviewed pair"),
            ({"reverse_missing": True}, "original posting has no matching"),
            ({"printed_kind": False}, "supported external classification"),
            ({"rival": True}, "competing links"),
            ({"transfer_captions": False}, "transfer description"),
        ):
            with self.subTest(options=options):
                fx = self.fixture(**options)
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), reason)

    def test_proof_changes_for_review_and_for_originals_not_unrelated_log_entries(self):
        fx = self.fixture(confirm=False)
        lead = household_cashflow.report(fx.ws, fx.request())
        self.assert_blocked(lead, "unreviewed")
        relations.confirm(fx.ws, fx.pair["id"], why="Reviewed both invented original postings.")
        approved = household_cashflow.report(fx.ws, fx.request())
        self.assertEqual(approved["status"], "complete", approved)
        self.assertNotEqual(approved["proof_sha256"], lead["proof_sha256"])
        path = fx.base / "unrelated.txt"
        path.write_text("A fictional note.", encoding="utf-8")
        sources.add_paths(fx.ws, [path])
        self.assertEqual(approved, household_cashflow.report(fx.ws, fx.request()))
        other = self.fixture(rent_kind="expense")
        changed = household_cashflow.report(other.ws, other.request())
        self.assertEqual(changed["figures"], approved["figures"])
        self.assertNotEqual(changed["proof_sha256"], approved["proof_sha256"])

    def test_export_withholds_account_and_inventory_identifiers(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, fenced=True)
                local = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(local["status"], "complete", local)
                outward = household_cashflow.report(fx.ws, fx.request(for_export=True, inventories=[fx.inventory]))
                self.assert_blocked(outward, "withheld")
                self.assertEqual(outward["request"]["accounts"], [])
                for secret in ("Savings", fx.sources["Savings"], fx.inventory, "cash_rows/T2"):
                    self.assertNotIn(secret, json.dumps(outward))

    def test_invalid_scope(self):
        fx = self.fixture()
        for request in (
            fx.request(accounts=[]), fx.request(for_export="false"), fx.request(since="2090-04-31"),
            fx.request(accounts=[{"account": "Checking", "currency": "USD"}, {"account": "Savings", "currency": "CAD"}]),
        ):
            with self.subTest(request=request), self.assertRaises(household_cashflow.CollatorError):
                household_cashflow.report(fx.ws, request)

    def test_a_separate_transfer_confirmation_remains_part_of_the_proof(self):
        fx = self.fixture()
        relations.unrelate(fx.ws, fx.pair["id"], why="Replace the link with its bank confirmation.")
        path = fx.base / "confirmation.txt"
        quote = "Transfer from Checking to Savings: 2000 USD."
        path.write_text(quote + "\n", encoding="utf-8")
        meta = sources.add_paths(fx.ws, [path]).added[0]
        place = meta["id"] + "#l1"
        relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                         quotes=[(quote, meta["id"])], why="Confirmed by both postings and the bank notice.")
        report = household_cashflow.report(fx.ws, fx.request())
        self.assertEqual(report["status"], "complete", report["reasons"])
        self.assertIn({"source": meta["id"], "sha256": meta["sha256"], "place": place}, report["evidence"])
        self.assertNotIn(meta["id"], [item["place"] for item in report["evidence"]])
        rows = {row["id"]: row for row in report["postings"]}
        debit, credit = rows["cash_rows/T1"], rows["cash_rows/T2"]
        self.assertEqual(set(debit["supporting_places"]), {credit["place"], place})
        self.assertEqual(set(credit["supporting_places"]), {debit["place"], place})
        self.assertNotIn(place, rows["cash_rows/F1"].get("supporting_places", ()))
        original = sources.verified_original(fx.ws, meta)
        original.chmod(0o600)
        original.write_bytes(b"Different invented confirmation.")
        self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "verified")

    @unittest.skipUnless(sys.platform == "darwin", "native PDF reader needs macOS")
    def test_transfer_confirmation_needs_every_page_of_its_quote(self):
        words = "Transfer reference 410 records USD 2000 to savings."
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                notice = make_pdf(fx.base / "notice.pdf", [
                    ["Bank notice", "Transfer reference 410 records"], ["USD 2000 to savings.", "End of notice."],
                ])
                meta = sources.add_paths(fx.ws, [notice]).added[0]
                sid = meta["id"]
                first, last = sid + "#p1:l2", sid + "#p2:l1"
                relations.unrelate(fx.ws, fx.pair["id"], why="Attach the bank's two-page notice.")
                pair = relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                                        quotes=[(words, first)], why="Reviewed the reference and its amount.")
                report = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(report["status"], "complete", report["reasons"])
                self.assertEqual({e["place"] for e in report["evidence"] if e["source"] == sid}, {first, last})
                legs = [row for row in report["postings"] if row["pair"] == pair["id"]]
                self.assertEqual(len(legs), 2)
                for row in legs:
                    self.assertTrue({first, last} <= set(row["supporting_places"]))

                meta["coverage"].update(method="mixed", ocr_pages=[2], fast_ocr_pages=[2])
                sources.write_meta(fx.ws, meta, "Mark the second page as a fast OCR reading.")
                checked = quote_check.check(fx.ws, "Bank notice | " + words, sid)
                self.assertEqual(checked["places"], [sid + "#p1:l1", first, last])
                self.assertTrue(checked["fast_ocr"])
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "not verified")

    def test_numbered_equal_amounts_and_separate_account_inventories(self):
        day = "2090-04-10"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True, postings={
                    "Checking": [("D1", day, "-10.50", "transfer", "TRANSFER"),
                                 ("D2", day, "-10.50", "transfer", "TRANSFER"),
                                 ("F1", day, "-0.35", "fee", "TRANSFER FEE")],
                    "Savings": [("C2", day, "10.50", "transfer", "TRANSFER"),
                                ("C1", day, "10.50", "transfer", "TRANSFER"),
                                ("P1", day, "-10.50", "expense", "PURCHASE")],
                })
                ids = []
                for item in fx.plan["sources"]:
                    account = item["series"]
                    ids.append(fx.add_inventory({**fx.plan, "coverage": {account: fx.plan["coverage"][account]},
                                                 "sources": [item]}))
                pairs = []
                for count in ("1", "2"):
                    pair = relations.relate(fx.ws, "transfer_pair", "cash_rows/D" + count, "cash_rows/C" + count,
                                            why="Reviewed the two numbered postings.")
                    pairs.append(pair["id"])
                result = household_cashflow.report(fx.ws, fx.request(inventories=ids))
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result, household_cashflow.report(fx.ws, fx.request(
                    inventories=ids[::-1], accounts=fx.request()["accounts"][::-1],
                )))
                self.assertEqual(result["figures"], {
                    "gross_inflows": "21.00", "gross_outflows": "31.85", "internal_transfers": "21.00",
                    "external_inflows": "0", "external_outflows": "10.85",
                })
                expected = {
                    "D1": ("Checking", 2, "-10.50", pairs[0]), "D2": ("Checking", 3, "-10.50", pairs[1]),
                    "F1": ("Checking", 4, "-0.35", None), "C1": ("Savings", 3, "10.50", pairs[0]),
                    "C2": ("Savings", 2, "10.50", pairs[1]), "P1": ("Savings", 4, "-10.50", None),
                }
                self.assertEqual({r["id"]: (r["place"], r["amount"], r["pair"]) for r in result["postings"]}, {
                    "cash_rows/" + key: (fx.sources[account] + f"#l{line}", amount, pair)
                    for key, (account, line, amount, pair) in expected.items()
                })
                with self.assertRaises(relations.RelationError):
                    relations.relate(fx.ws, "transfer_pair", "cash_rows/D1", "cash_rows/C1", why="Repeated numbered pair.")
                relations.relate(fx.ws, "transfer_pair", "cash_rows/D1", "cash_rows/C1",
                                 why="Competing transfer lead.", lead=True)
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request(inventories=ids)), "competing")

    def test_accounts_in_one_original_keep_their_own_controls_and_classifications(self):
        day = "2090-04-10"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True, postings={
                    "Checking": [("A", day, "10.00", "income", "DEPOSIT")],
                    "Savings": [("B", day, "-2.00", "spending", "PURCHASE")],
                })
                bundle = fx.base / "both-accounts.txt"
                lines = []
                for account in ("Checking", "Savings"):
                    section = (fx.base / (account + ".txt")).read_text(encoding="utf-8").splitlines()
                    lines.extend(f"{account} {line}" for line in section)
                bundle.write_text("\n".join(lines) + "\n", encoding="utf-8")
                sid = sources.add_paths(fx.ws, [bundle]).added[0]["id"]
                for item in fx.plan["sources"]:
                    account = item["series"]
                    other = "Savings" if account == "Checking" else "Checking"
                    item.update(source=sid, select={"Series": account})
                    layout = item["layout"]
                    layout["entry"] = f"(?P<Series>{account}) " + layout["entry"]
                    layout["context"]["account"] = account + " " + layout["context"]["account"]
                    layout["controls"] = {k: account + " " + rx for k, rx in layout["controls"].items()}
                    layout["ignore"] = [other + " .+"]
                    if account == "Savings":
                        item["map"].pop("kind")
                inv = fx.add_inventory(fx.plan)
                for account in ("Checking", "Savings"):
                    result = household_cashflow.report(fx.ws, fx.request(
                        accounts=[{"account": account, "currency": "USD"}], inventories=[inv],
                    ))
                    control, = result["controls"]
                    statement, = control["statements"]
                    if account == "Checking":
                        self.assertEqual(result["status"], "complete", result["reasons"])
                        self.assertEqual(statement["context"]["account"], [sid + "#l1"])
                        self.assertEqual({e["place"] for e in result["evidence"]}, {sid + f"#l{i}" for i in range(1, 8)})
                    else:
                        self.assert_blocked(result, "supported external classification")
                        self.assertEqual(statement["context"]["account"], [sid + "#l8"])

    def test_no_activity_requires_controls_and_zero_postings_need_supported_treatment(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, postings={
                    "Checking": [], "Savings": [("Z", "2090-04-11", "0.00", "income", "ZERO POSTING")],
                })
                request = fx.request(accounts=[{"account": "Checking", "currency": "USD"}])
                result = household_cashflow.report(fx.ws, request)
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result["figures"], dict.fromkeys(household_cashflow.FIGURES, "0"))
                self.assertEqual(result["postings"], [])
                self.assertEqual(result["controls"][0]["statements"][0]["control_checks"]["count"]["printed"], "0")
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "supported external classification")
                self.assert_blocked(household_cashflow.report(fx.ws, {**request, "inventories": []}), "cover")

    def test_a_partial_inventory_cannot_hide_offsetting_originals_behind_an_unchanged_balance(self):
        for profile in PROFILES:
            for printed_count in (False, True):
                with self.subTest(profile=profile, printed_count=printed_count):
                    day = "2090-04-20"
                    fx = self.fixture(profile, postings={"Checking": [
                        ("I", day, "8.25", "income", "INTEREST"), ("O", day, "-8.25", "spending", "PURCHASE"),
                    ]})
                    plan = fx.plan
                    if not printed_count:
                        layout = plan["sources"][0]["layout"]
                        layout["ignore"].append(layout["controls"].pop("count"))
                    request = fx.request(accounts=[{"account": "Checking", "currency": "USD"}])
                    plan["until"] = "2090-04-21"
                    inventory = fx.add_inventory(plan)
                    covered = household_cashflow.report(fx.ws, {**request, "inventories": [inventory]})
                    self.assertEqual(covered["status"], "complete", covered["reasons"])
                    self.assertEqual(covered["figures"]["external_outflows"], "8.25")

                    owned.own(fx.ws, "cash_rows", why="Check the working table against the entire native statement.")
                    for key in ("I", "O"):
                        owned.write(fx.ws, "cash_rows", "retire", key, why="Omit this posting from the working ledger.")
                    plan["until"] = "2090-04-15"
                    inventory = fx.add_inventory(plan)
                    narrowed = household_cashflow.report(fx.ws, {**request, "inventories": [inventory]})
                    self.assert_blocked(narrowed, "original posting")

    def test_precision_beyond_the_default_decimal_context(self):
        day = "2090-04-10"
        transfer = "100000000000000000000000000000.00000000000000000009"
        fee = "0.00000000000000000002"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, postings={
                    "Checking": [("D", day, "-" + transfer, "transfer", "TRANSFER OUT"),
                                 ("F", day, "-" + fee, "fee", "TRANSFER FEE")],
                    "Savings": [("C", day, transfer, "transfer", "TRANSFER IN"),
                                ("I", day, fee, "income", "INTEREST")],
                })
                relations.relate(fx.ws, "transfer_pair", "cash_rows/D", "cash_rows/C", why="Checked the last digit.")
                with localcontext() as context:
                    context.prec = 3
                    result = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result["figures"], {
                    "gross_inflows": "100000000000000000000000000000.00000000000000000011",
                    "gross_outflows": "100000000000000000000000000000.00000000000000000011",
                    "internal_transfers": transfer, "external_inflows": fee, "external_outflows": fee,
                })

    def test_inferred_native_mapping_and_numbered_receipt_both_enter_the_proof(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True, receipt=True)
                plan = fx.plan
                for item in plan["sources"]:
                    item.pop("map")
                    item["layout"]["entry"] = (item["layout"]["entry"].replace("<Day>", "<Date>")
                                               .replace("<Number>", "<FITID>"))
                inventory = fx.add_inventory(plan)
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                req = fx.request(inventories=[inventory], for_export=True)
                result = household_cashflow.report(fx.ws, req)
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result["figures"]["external_outflows"], "755")
                self.assertIn({
                    "source": fx.receipt, "place": fx.receipt + "#row:1/col:Signed amount",
                    "sha256": hashlib.sha256((fx.base / "receipt.csv").read_bytes()).hexdigest(),
                }, result["evidence"])
                fee = next(row for row in result["postings"] if row["id"] == "cash_rows/F1")
                self.assertIn(fx.receipt + "#row:1/col:Signed amount", fee["supporting_places"])
                sources.set_fences(fx.ws, fx.receipt, add=["health"], why="Withhold the separate receipt on export.")
                masked = household_cashflow.report(fx.ws, req)
                self.assert_blocked(masked, "withheld")
                self.assertEqual(masked["request"]["accounts"], [])
                for value in [fx.receipt, *fx.sources.values(), inventory, "Checking", "Savings"]:
                    self.assertNotIn(value, json.dumps(masked))
                sources.set_fences(fx.ws, fx.receipt, remove=["health"], why="Allow the invented receipt again.")
                self.assertEqual(result, household_cashflow.report(fx.ws, req))
                path = fx.base / "receipt.csv"
                path.write_text(path.read_text().replace("Q-7", "Q-8"), encoding="utf-8")
                successor = sources.add_paths(fx.ws, [path], supersede=True).added[0]
                latest = household_cashflow.report(fx.ws, req)
                self.assertEqual(latest["status"], "complete", latest["reasons"])
                self.assertNotEqual(result["proof_sha256"], latest["proof_sha256"])
                self.assertIn(successor["id"] + "#row:1/col:Signed amount", {e["place"] for e in latest["evidence"]})
                owned.own(fx.ws, "cash_rows", why="Check an explicit citation to the superseded receipt.")
                owned.write(fx.ws, "cash_rows", "set", "F1", {
                    "source": "Checking.txt#l3 + " + fx.receipt + "#row:1",
                }, why="Pin the earlier receipt, rather than the current file at that name.")
                self.assertEqual(household_cashflow.report(fx.ws, req)["status"], "blocked")

    def test_evidence_fences_on_each_input_clear_all_details(self):
        for profile in PROFILES:
            fx = self.fixture(profile)
            for sid in (fx.inventory, fx.sources["Checking"], fx.working, fx.registration):
                with self.subTest(profile=profile, source=sid):
                    sources.set_fences(fx.ws, sid, add=["notes"], why="Keep this input out of evidence.")
                    for req in (fx.request(), fx.request(inventories=[fx.inventory])):
                        result = household_cashflow.report(fx.ws, req)
                        self.assert_blocked(result, "withheld")
                        self.assertEqual(result["request"]["accounts"], [])
                        for value in (sid, fx.inventory, "Checking", "Savings"):
                            self.assertNotIn(value, json.dumps(result))
                    sources.set_fences(fx.ws, sid, remove=["notes"], why="Restore this invented input.")

    def test_changed_registration_and_superseded_table_cannot_replay_an_old_proof(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                first = household_cashflow.report(fx.ws, fx.request())
                owned.own(fx.ws, "cash_accounts", why="Maintain the account register.")
                owned.write(fx.ws, "cash_accounts", "set", "C", {"name": "Updated checking"},
                            why="Record the registered display name.")
                updated = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(updated["status"], "complete", updated["reasons"])
                self.assertEqual(first["figures"], updated["figures"])
                self.assertNotEqual(first["proof_sha256"], updated["proof_sha256"])
                path = fx.base / "accounts.csv"
                path.write_text(path.read_text().replace("Household checking", "Replacement checking"), encoding="utf-8")
                sources.add_paths(fx.ws, [path], supersede=True)
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "registration")
                self.assertEqual(first["status"], "complete")

    def test_review_proof_tracks_individual_rule_verdict(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                relations.unrelate(fx.ws, fx.pair["id"], why="Use the logged review instead.")
                leads.propose(fx.ws, ["transfer_same_day"])
                link, = leads._links(fx.ws, "transfer_same_day")
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "unreviewed")
                leads.judge(fx.ws, [(link[0], "yes")], why="Checked both numbered postings.")
                first = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(first["status"], "complete", first["reasons"])
                leads.judge(fx.ws, [(link[0], "yes")], why="Checked the transfer again against the two originals.")
                second = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(first["figures"], second["figures"])
                self.assertNotEqual(first["proof_sha256"], second["proof_sha256"])

    def test_kind_wide_confirmation_does_not_supply_an_unjudged_pair_review(self):
        day = "2090-04-10"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True, postings={
                    "Checking": [(f"D{i}", day, f"-{i}.00", "transfer", "TRANSFER") for i in range(1, 32)],
                    "Savings": [(f"C{i}", day, f"{i}.00", "transfer", "TRANSFER") for i in range(1, 32)],
                })
                kind = "transfer_same_day"
                leads.propose(fx.ws, [kind])
                links = leads._links(fx.ws, kind)
                self.assertEqual(len(links), 31)
                leads.judge(fx.ws, [(link[0], "yes") for link in links[:30]], why="Checked 30 numbered transfers.")
                leads.confirm_kind(fx.ws, kind, why="Confirmed this kind from its measured sample.")
                self.assertTrue(all(link[4] == "live" for link in leads._links(fx.ws, kind)))
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "unreviewed")
                leads.judge(fx.ws, [(links[-1][0], "yes")], why="Checked the remaining pair.")
                result = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result["figures"]["internal_transfers"], "496.00")

    def test_separate_postings_on_one_line_cannot_borrow_a_transfer_caption(self):
        day = "2090-04-10"
        for profile in PROFILES:
            for kind, memo in (("transfer", "TRANSFER OUT"), ("debit", "PAYMENT")):
                with self.subTest(profile=profile, caption=memo):
                    fx = self.fixture(profile, numbered=True, postings={
                        "Checking": [("D", day, "-2000.00", kind, memo), ("F", day, "-5.00", "fee", "TRANSFER FEE")],
                        "Savings": [("C", day, "2000.00", "transfer", "TRANSFER IN")],
                    })
                    original = (fx.base / "Checking.txt").read_text(encoding="utf-8")
                    first, second = original.splitlines()[1:3]
                    path = fx.base / "two-postings.txt"
                    shared_line = first + " | " + second.removeprefix(day + " ")
                    path.write_text(original.replace(first + "\n" + second, shared_line), encoding="utf-8")
                    sid = sources.add_paths(fx.ws, [path]).added[0]["id"]
                    item = fx.plan["sources"][0]
                    item["source"] = sid
                    item["layout"].update(
                        entry=r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\w+) (?P<Memo>.+) (?P<Number>D) \| .+",
                        line_groups={"additional_postings": [{
                            "name": "fee", "inherits": ["Day"],
                            "entry": r".+ \| (?P<Amount>[-.\d]+) (?P<Kind>\w+) (?P<Memo>.+) (?P<Number>F)",
                        }]},
                    )
                    inv = fx.add_inventory(fx.plan)
                    relations.relate(fx.ws, "transfer_pair", "cash_rows/D", "cash_rows/C", why="Reviewed both amounts.")
                    result = household_cashflow.report(fx.ws, fx.request(inventories=[inv]))
                    if kind == "debit":
                        self.assert_blocked(result, "transfer description")
                    else:
                        self.assertEqual(result["status"], "complete", result["reasons"])
                        self.assertEqual(result["figures"]["external_outflows"], "5.00")
                        self.assertEqual([(r["id"], r["place"]) for r in result["postings"] if r["account"] == "Checking"],
                                         [("cash_rows/D", sid + "#l2"), ("cash_rows/F", sid + "#l2")])

    def test_reconciled_components_of_a_single_debit_are_not_separately_posted(self):
        day = "2090-04-10"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, postings={
                    "Checking": [("D", day, "-2000", "transfer", "TRANSFER WITH FEE"),
                                 ("F", day, "-5", "fee", "TRANSFER WITH FEE")],
                    "Savings": [("C", day, "2000", "transfer", "TRANSFER IN")],
                })
                path = fx.base / "one-posting.txt"
                path.write_text("Account: Checking\n2090-04-10 -2005 TRANSFER WITH FEE -2000 -5\n"
                                "Opening: 10000\nClosing: 7995\nIncreases: 0\nDecreases: 2005\nCount: 1\n", encoding="utf-8")
                item = fx.plan["sources"][0]
                item["source"] = sources.add_paths(fx.ws, [path]).added[0]["id"]
                item["map"].pop("kind")
                item["layout"]["entry"] = r"(?P<Day>[\d-]+) (?P<Amount>[-\d]+) (?P<Memo>.+) (?P<Principal>[-\d]+) (?P<Fee>[-\d]+)"
                item["parts"] = [{"column": "Principal", "set": {"kind": "transfer"}}, {"column": "Fee", "set": {"kind": "fee"}}]
                fx.plan["report"] = "affidavit"
                inv = fx.add_inventory(fx.plan)
                check = package_reports.query(fx.ws, "accounting", "transactions", "affidavit", originals=inv)["reconciliation"]
                self.assertEqual(check["status"], "matched", check["problems"])
                relations.relate(fx.ws, "transfer_pair", "cash_rows/D", "cash_rows/C", why="Checked the two working amounts.")
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request(inventories=[inv])), "original posting")

    def test_indistinguishable_entries_and_even_a_zero_plug_block_the_figure(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                day = "2090-04-10"
                copies = self.fixture(profile, postings={
                    "Checking": [("A", day, "-1", "spending", "TOLL"), ("B", day, "-1", "spending", "TOLL")],
                    "Savings": [],
                })
                self.assert_blocked(household_cashflow.report(copies.ws, copies.request()), "unique, exact match")
                fx = self.fixture(profile)
                result = household_cashflow.report(fx.ws, fx.request())
                period = result["controls"][0]["account_period"]
                path = fx.base / "plugs.csv"
                path.write_text(f"id,plug,account_period,amount,currency,reason,reviewer\n"
                                f"P,P,{period},0.00,USD,Reconcile by adjustment,Aster\n", encoding="utf-8")
                package_tables.import_table(fx.ws, "statement-ledger", "plugs", path, table="cash_plugs",
                                            why="Record the reviewed adjustment.")
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "plug")

    def test_confirmation_pinpoints_withdrawal_and_separate_export_authority(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                relations.unrelate(fx.ws, fx.pair["id"], why="Attach the issued transfer notice.")
                notice = fx.base / "notice.txt"
                notice.write_text("Transfer notice\nAmount: 2000 USD\nReference: Q-251\n", encoding="utf-8")
                sid = sources.add_paths(fx.ws, [notice]).added[0]["id"]
                pair = relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                                        quotes=[("Amount: 2000 USD | Reference: Q-251", sid)], why="Reviewed the issued notice.")
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                req = fx.request(for_export=True)
                result = household_cashflow.report(fx.ws, req)
                self.assertEqual(result["status"], "complete", result["reasons"])
                notice_places = {sid + "#l2", sid + "#l3"}
                self.assertEqual({e["place"] for e in result["evidence"] if e["source"] == sid}, notice_places)
                for row in result["postings"]:
                    if row["pair"] == pair["id"]:
                        self.assertTrue(notice_places <= set(row["supporting_places"]))
                for label in ("health", "notes"):
                    sources.set_fences(fx.ws, sid, add=[label], why="Withhold the bank notice.")
                    for selected in (req["accounts"], req["accounts"][:1]):
                        masked = household_cashflow.report(fx.ws, {**req, "accounts": selected})
                        self.assert_blocked(masked, "withheld")
                        self.assertNotIn(sid, json.dumps(masked))
                        self.assertEqual(masked["request"]["accounts"], [])
                    sources.set_fences(fx.ws, sid, remove=[label], why="Allow the notice for this check.")
                notice.write_text(notice.read_text() + "Status: withdrawn\n", encoding="utf-8")
                newer = sources.add_paths(fx.ws, [notice], supersede=True).added[0]["id"]
                self.assert_blocked(household_cashflow.report(fx.ws, req), "verified")
                relations.unrelate(fx.ws, pair["id"], why="Replace the earlier edition.")
                relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                                 quotes=[("Reference: Q-251", newer + "#l3")], why="Read the withdrawn edition.")
                self.assert_blocked(household_cashflow.report(fx.ws, req), "verified")

    def test_intermediate_cells_and_published_totals_keep_their_exact_places(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True)
                fields = ["transaction_id", "date", "account", "currency", "amount", "kind", "description"]
                with (fx.base / "working.csv").open(encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f))
                master = fx.base / "intermediate.csv"
                with master.open("w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerow(fields)
                    writer.writerows([[row[field] for field in fields] for row in rows])
                mid = sources.add_paths(fx.ws, [master]).added[0]["id"]
                report = fx.base / "published.csv"
                report.write_text("Month,Account,Currency,Net\n2090-04,Checking,USD,-2005\n"
                                  "2090-04,Savings,USD,1250\n", encoding="utf-8")
                pub = sources.add_paths(fx.ws, [report]).added[0]["id"]
                mapping = {k: k for k in fields}
                inventory = fx.add_inventory({
                    **fx.plan, "through": {"source": mid, "map": mapping, "join": mapping},
                    "publication": {"source": pub, "month": "Month", "by": {"account": "Account"},
                                    "unit": "Currency", "net": "Net"},
                })
                req = fx.request(inventories=[inventory])
                result = household_cashflow.report(fx.ws, req)
                self.assertEqual(result["status"], "complete", result["reasons"])
                self.assertEqual(result["figures"]["external_outflows"], "755")
                self.assertEqual({e["place"] for e in result["evidence"] if e["source"] in {mid, fx.working, pub}}, {
                    *(mid + f"#row:{i}" for i in range(1, 5)), *(mid + f"#row:{i}/col:amount" for i in range(1, 5)),
                    *(fx.working + f"#row:{i}/col:amount" for i in range(1, 5)),
                    pub + "#row:1/col:Net", pub + "#row:2/col:Net",
                })
                sources.set_fences(fx.ws, mid, add=["notes"], why="An intermediate kept out of evidence cannot support the chain.")
                masked = household_cashflow.report(fx.ws, req)
                self.assert_blocked(masked, "withheld")
                self.assertNotIn(inventory, json.dumps(masked))
                sources.set_fences(fx.ws, mid, remove=["notes"], why="Restore the permitted intermediate.")
                records.set_fences(fx.ws, "cash_rows/F1", ["notes"], why="Withhold only this compiled row.")
                masked = household_cashflow.report(fx.ws, req)
                self.assert_blocked(masked, "withheld")
                self.assertEqual((masked["evidence"], masked["postings"], masked["controls"]), ([], [], []))

    def test_allow_preceding_entries_offsetting_postings_cannot_vanish(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, postings={
                    "Checking": [("G1", "2090-04-10", "-100", "spending", "GROCERIES")],
                    "Savings": [],
                })
                march = fx.base / "Checking-Mar.txt"
                march.write_text(
                    "Account: Checking\nOpening: 10000\nClosing: 10000\n"
                    "Increases: 0\nDecreases: 0\nCount: 0\n",
                    encoding="utf-8",
                )
                march_sid = sources.add_paths(fx.ws, [march]).added[0]["id"]
                april = fx.base / "Checking-Apr.txt"
                april.write_text(
                    "Account: Checking\n"
                    "2090-03-31 50000 income BONUS\n"
                    "2090-03-31 -50000 spending CAR\n"
                    "2090-04-10 -100 spending GROCERIES\n"
                    "Opening: 10000\nClosing: 9900\nIncreases: 50000\nDecreases: 50100\n",
                    encoding="utf-8",
                )
                april_sid = sources.add_paths(fx.ws, [april]).added[0]["id"]
                base_layout = {
                    "entry": r"(?P<Day>[\d-]+) (?P<Amount>[-.\d]+) (?P<Kind>\S+) (?P<Memo>.+)",
                    "context": {"account": r"Account: (?P<value>.+)"},
                    "ignore": [],
                    "controls": {name: name.title() + r": (?P<value>[-.\d]+)"
                                 for name in ("opening", "closing", "increases", "decreases")},
                }
                march_layout = {
                    **base_layout,
                    "controls": {**base_layout["controls"], "count": r"Count: (?P<value>[-.\d]+)"},
                }
                identity = {"account": "Checking", "currency": "USD"}
                captures = {"date": "Day", "amount": "Amount", "kind": "Kind", "description": "Memo"}
                march_plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-03-01", "until": "2090-03-31",
                    "coverage": {"Checking": identity}, "identify_by": ["description"],
                    "sources": [{"source": march_sid, "series": "Checking", "since": "2090-03-01",
                                 "until": "2090-03-31", "map": captures, "set": identity, "layout": march_layout}],
                }
                april_plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                    "coverage": {"Checking": identity}, "identify_by": ["description"],
                    "sources": [{"source": april_sid, "series": "Checking", "since": "2090-04-01",
                                 "until": "2090-04-30", "map": captures, "set": identity,
                                 "allow_preceding_entries": True, "layout": base_layout}],
                }
                inv_mar = fx.add_inventory(march_plan)
                inv_apr = fx.add_inventory(april_plan)
                req = fx.request(since="2090-03-01", until="2090-04-30",
                                 accounts=[identity], inventories=[inv_mar, inv_apr])
                blocked = household_cashflow.report(fx.ws, req)
                self.assert_blocked(blocked, "original posting")
                self.assert_blocked(blocked, "increases and decreases")

                # Even when allow_preceding_entries comes from an installed document format package,
                # a combined inventory still blocks on omitted preceding entries.
                fmt_manifest = {
                    "schema_version": 2, "id": "invented-bank-formats", "version": "1.0.0", "fence": "private",
                    "capabilities": {"document_formats": {"preceding_v1": {
                        "status": "stable", "allow_preceding_entries": True, "layout": base_layout,
                    }}},
                }
                fmt_path = fx.base / "invented-bank-formats.json"
                fmt_path.write_text(json.dumps(fmt_manifest), encoding="utf-8")
                packages.install(fx.ws, fmt_path)
                combined_plan = {
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-03-01", "until": "2090-04-30",
                    "coverage": {"Checking": identity}, "identify_by": ["description"],
                    "sources": [
                        march_plan["sources"][0],
                        {"source": april_sid, "series": "Checking", "since": "2090-04-01", "until": "2090-04-30",
                         "map": captures, "set": identity, "format": "invented-bank-formats@1.0.0:preceding_v1"},
                    ],
                }
                inv_combined = fx.add_inventory(combined_plan)
                fmt_blocked = household_cashflow.report(fx.ws, {**req, "inventories": [inv_combined]})
                self.assert_blocked(fmt_blocked, "original posting")
                self.assert_blocked(fmt_blocked, "increases and decreases")

                # A clean statement without printed Count still completes when every posting is matched.
                clean_apr = fx.base / "Checking-Apr-clean.txt"
                clean_apr.write_text(
                    "Account: Checking\n2090-04-10 -100 spending GROCERIES\n"
                    "Opening: 10000\nClosing: 9900\nIncreases: 0\nDecreases: 100\n",
                    encoding="utf-8",
                )
                clean_sid = sources.add_paths(fx.ws, [clean_apr]).added[0]["id"]
                clean_plan = json.loads(json.dumps(april_plan))
                clean_plan["sources"][0]["source"] = clean_sid
                inv_clean = fx.add_inventory(clean_plan)
                ok = household_cashflow.report(fx.ws, {**req, "inventories": [inv_mar, inv_clean]})
                self.assertEqual(ok["status"], "complete", ok["reasons"])
                self.assertEqual(ok["figures"]["external_outflows"], "100")

    def test_assistant_lead_verdict_and_retracted_person_verdict_cannot_confirm_transfer(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                relations.unrelate(fx.ws, fx.pair["id"], why="Test assistant lead verdict boundary.")
                leads.propose(fx.ws, ["transfer_same_day"])
                link, = leads._links(fx.ws, "transfer_same_day")
                leads.set_policy(fx.ws, True, why="Allow assistant to sample leads in this invented test.")
                # While financial is AI-fenced, assistant cannot judge the lead or forge a transfer_pair.
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(leads.LeadError):
                        leads.judge(fx.ws, [(link[0], "yes")], why="Assistant probe on fenced lead.")
                    with self.assertRaises(relations.RelationError):
                        relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                                         why="Assistant forged transfer while fenced.")

                # Even when financial allows AI, assistant verdicts and assistant-created links
                # still cannot pass household_cashflow's person-reviewed gate.
                workspace.set_fence_policy(fx.ws.root, "financial", ["export"])
                fx.ws = workspace.open_workspace(fx.ws.root)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(relations.RelationError):
                        relations.relate(fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                                         why="Assistant attempted live transfer_pair.")
                    assistant_lead = relations.relate(
                        fx.ws, "transfer_pair", "cash_rows/T1", "cash_rows/T2",
                        lead=True, why="Assistant proposed transfer lead.",
                    )
                    self.assertEqual(assistant_lead["made"], "assistant")
                    self.assertTrue(assistant_lead["lead"])
                    leads.judge(fx.ws, [(link[0], "yes")], why="Assistant guessed transfer.")
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "unreviewed")
                relations.unrelate(fx.ws, assistant_lead["id"], why="Remove assistant lead before person review.")

                leads.judge(fx.ws, [(link[0], "yes")], why="Person verified both original postings.")
                confirmed = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(confirmed["status"], "complete", confirmed["reasons"])

                # A later person "no" followed by an assistant "yes" must not revive human approval.
                leads.judge(fx.ws, [(link[0], "no")], why="Person retracted the prior verdict.")
                with fx.ws.writing():
                    records._append(fx.ws, {
                        "op": "lead_judge", "record": "rule:leads-transfer_same_day",
                        "verdicts": [{"link": ["transfer_pair", "cash_rows/T1", "cash_rows/T2"], "verdict": "yes"}],
                        "why": "Assistant re-approved retracted link.", "checker": "assistant",
                        "by": "assistant", "at": workspace.now_utc(),
                    })
                leads.propose(fx.ws, ["transfer_same_day"])
                self.assert_blocked(household_cashflow.report(fx.ws, fx.request()), "unreviewed")

                leads.judge(fx.ws, [(link[0], "yes")], why="Person re-verified both original postings.")
                reconfirmed = household_cashflow.report(fx.ws, fx.request())
                self.assertEqual(reconfirmed["status"], "complete", reconfirmed["reasons"])

    def test_repeated_series_declaration_in_bundle_never_contaminates_or_blocks_sibling(self):
        day = "2090-04-10"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, numbered=True, postings={
                    "Checking": [("A", day, "-100", "spending", "SHOP")],
                    "Savings": [("B", day, "2000", "income", "DEPOSIT")],
                })
                bundle = fx.base / "bundle-repeat.txt"
                lines = []
                for account in ("Checking", "Savings"):
                    section = (fx.base / (account + ".txt")).read_text(encoding="utf-8").splitlines()
                    lines.extend(f"{account} {line}" for line in section)
                bundle.write_text("\n".join(lines) + "\n", encoding="utf-8")
                sid = sources.add_paths(fx.ws, [bundle]).added[0]["id"]
                for item in fx.plan["sources"]:
                    account = item["series"]
                    other = "Savings" if account == "Checking" else "Checking"
                    item.update(source=sid, select={"Series": account})
                    layout = item["layout"]
                    layout["entry"] = f"(?P<Series>{account}) " + layout["entry"]
                    layout["context"]["account"] = account + " " + layout["context"]["account"]
                    layout["controls"] = {k: account + " " + rx for k, rx in layout["controls"].items()}
                    layout["ignore"] = [other + " .+"]
                c_src, s_src = fx.plan["sources"]
                inv1 = fx.add_inventory({**fx.plan, "sources": [c_src, dict(c_src), s_src]})
                inv2 = fx.add_inventory({**fx.plan, "coverage": {"Checking": fx.plan["coverage"]["Checking"]},
                                         "sources": [dict(c_src)]})

                checking = household_cashflow.report(fx.ws, fx.request(
                    accounts=[{"account": "Checking", "currency": "USD"}], inventories=[inv1, inv2],
                ))
                self.assertEqual(checking["status"], "complete", checking["reasons"])
                control, = checking["controls"]
                self.assertEqual(control["account"], "Checking")
                self.assertEqual({stmt["series"] for stmt in control["statements"]}, {"Checking"})
                self.assertEqual({e["place"] for e in checking["evidence"]}, {sid + f"#l{i}" for i in range(1, 8)})

                savings = household_cashflow.report(fx.ws, fx.request(
                    accounts=[{"account": "Savings", "currency": "USD"}], inventories=[inv1],
                ))
                self.assertEqual(savings["status"], "complete", savings["reasons"])
                self.assertEqual(savings["figures"]["external_inflows"], "2000")
                s_control, = savings["controls"]
                self.assertEqual({stmt["series"] for stmt in s_control["statements"]}, {"Savings"})
