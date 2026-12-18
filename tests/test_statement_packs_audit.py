"""Bundled statement format packs: their controls, linear-time patterns, and ranking."""
import contextlib
import csv
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from collator import ROOT, CollatorError, document_formats, package_reports, package_tables, packages, reconciliation, sources, textfmt, workspace
from _helpers import PROFILES, TempCache


TWELVE_PACKS = (
    "american-express-statements",
    "apple-card-statements",
    "bank-of-america-statements",
    "cash-app-statements",
    "chase-amazon-rewards-statements",
    "chase-checking-statements",
    "chase-prime-visa-statements",
    "citi-simplicity-statements",
    "paypal-statements",
    "schwab-statements",
    "usbank-statements",
    "venmo-statements",
)

SIX_TAIL_PACKS = (
    "coinbase-statements",
    "forbright-statements",
    "rocket-mortgage-statements",
    "td-ameritrade-statements",
    "voya-retirement-statements",
    "wells-fargo-statements",
)

ALL_STATEMENT_PACKS = TWELVE_PACKS + SIX_TAIL_PACKS


class _PackAuditBase(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self._counter = 0

    def _next_name(self, prefix, suffix):
        self._counter += 1
        return f"{prefix}_{self._counter}{suffix}"

    def _reconcile(self, profile, pack_dir, fmt_ref, statement_text, ledger_rows, *,
                   since="2026-01-01", until="2026-01-31", account="Sample Card"):
        ws_dir = self.root / self._next_name(profile, "")
        ws = workspace.init(ws_dir, profile)
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages" / pack_dir)

        stmt_name = self._next_name("statement", ".txt")
        stmt_path = self.root / stmt_name
        stmt_path.write_text(statement_text, encoding="utf-8")
        stmt_sid = sources.add_paths(ws, [stmt_path]).added[0]["id"]

        csv_path = self.root / self._next_name("ledger", ".csv")
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "amount", "description", "source", "locator"])
            for idx, (day, amount, desc, locator) in enumerate(ledger_rows, 1):
                writer.writerow([f"R{idx}", day, account, "USD", amount, desc, stmt_name, locator])
        package_tables.import_table(ws, "accounting", "transactions", csv_path, table="book", why="invented ledger")

        plan = {
            "schema_version": 1,
            "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions",
            "report": "monthly",
            "since": since,
            "until": until,
            "coverage": {"card": {"account": account, "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [{
                "source": stmt_sid,
                "series": "card",
                "since": since,
                "until": until,
                "format": fmt_ref,
                "set": {"account": account, "currency": "USD"},
            }],
        }
        inv_path = self.root / self._next_name("inventory", ".json")
        inv_path.write_text(json.dumps(plan), encoding="utf-8")
        inv_sid = sources.add_paths(ws, [inv_path]).added[0]["id"]
        return package_reports.query(ws, "accounting", "transactions", "monthly", since=since, until=until, originals=inv_sid)


class ChasePrimeVisaAndCitiSimplicityAuditTests(_PackAuditBase):
    """Required opening/closing balance controls, fee/interest blocking, and Citi credits."""

    def test_chase_valid_statement_reconciles_under_both_profiles(self):
        statement = (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Account Number: XXXX XXXX XXXX 9999\n"
            "Previous Balance $10.00\n"
            "Payment, Credits -$5.00\n"
            "Purchases +$10.00\n"
            "Cash Advances $0.00\n"
            "Balance Transfers $0.00\n"
            "Fees Charged $0.00\n"
            "Interest Charged $0.00\n"
            "New Balance $15.00\n"
            "Total fees charged in 2026 $39.00\n"
            "Merchant Name or Transaction Description\n"
            "01/15 NORTHERN ROASTERS 10.00\n"
            "01/20 • ONLINE PAYMENT -5.00\n"
        )
        rows = [
            ("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l13"),
            ("2026-01-20", "5.00", "ONLINE PAYMENT", "l14"),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                out = self._reconcile(profile, "chase-prime-visa-statements",
                                      "chase-prime-visa-statements@1.2.0:native_v1", statement, rows)
                self.assertEqual(out["reconciliation"]["status"], "matched", out)
                self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-5.00")])

    def test_chase_negative_credit_balance_reconciles(self):
        statement = (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Previous Balance -$10.00\n"
            "Payment, Credits -$0.00\n"
            "Purchases +$25.00\n"
            "New Balance $15.00\n"
            "01/15 MAPLE SUPPLY 25.00\n"
        )
        out = self._reconcile("research-archive", "chase-prime-visa-statements",
                              "chase-prime-visa-statements@1.2.0:native_v1", statement,
                              [("2026-01-15", "-25.00", "MAPLE SUPPLY", "l6")])
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-25.00")])

    def test_chase_blocks_when_fees_interest_or_balance_mismatch_present(self):
        # Fees and interest must never be silently dropped into a matched report.
        with_fees_and_interest = (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Previous Balance $0.00\n"
            "Payment, Credits -$0.00\n"
            "Purchases +$10.00\n"
            "Fees Charged +$39.00\n"
            "Interest Charged +$15.25\n"
            "New Balance $64.25\n"
            "01/15 NORTHERN ROASTERS 10.00\n"
            "INTEREST CHARGE ON PURCHASES $15.25\n"
            "LATE FEE $39.00\n"
        )
        out = self._reconcile("research-archive", "chase-prime-visa-statements",
                              "chase-prime-visa-statements@1.2.0:native_v1", with_fees_and_interest,
                              [("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l8")])
        self.assertEqual(out["reconciliation"]["status"], "blocked", out)
        self.assertEqual(out["groups"], [])

        # Even without fee/interest lines in the body, opening + entries != closing must block.
        mismatched_closing = (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Previous Balance $0.00\n"
            "Payment, Credits -$0.00\n"
            "Purchases +$10.00\n"
            "New Balance $64.25\n"
            "01/15 NORTHERN ROASTERS 10.00\n"
        )
        out2 = self._reconcile("research-archive", "chase-prime-visa-statements",
                               "chase-prime-visa-statements@1.2.0:native_v1", mismatched_closing,
                               [("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l6")])
        self.assertEqual(out2["reconciliation"]["status"], "blocked", out2)
        self.assertTrue(any("closing balance" in p for p in out2["reconciliation"]["problems"]), out2)

        # Missing opening/closing balance controls must block.
        missing_balances = (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Payment, Credits -$0.00\n"
            "Purchases +$10.00\n"
            "01/15 NORTHERN ROASTERS 10.00\n"
        )
        out3 = self._reconcile("research-archive", "chase-prime-visa-statements",
                               "chase-prime-visa-statements@1.2.0:native_v1", missing_balances,
                               [("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l4")])
        self.assertEqual(out3["reconciliation"]["status"], "blocked", out3)
        self.assertTrue(any("control is missing" in p for p in out3["reconciliation"]["problems"]), out3)

        # Nonzero summary/body lines are never swallowed by catch-all ignore even if balances were forged.
        for bad_line in (
            "Fees Charged +$39.00",
            "Interest Charged +$15.25",
            "Balance Transfers +$200.00",
            "Cash Advances +$100.00",
            "LATE FEE 39.00",
            "INTEREST CHARGE ON PURCHASES 15.25",
            "TOTAL FEES FOR THIS PERIOD $39.00",
        ):
            with self.subTest(bad_line=bad_line):
                stmt = (
                    "Opening/Closing Date 01/01/26 - 01/31/26\n"
                    "Previous Balance $0.00\n"
                    "Payment, Credits -$0.00\n"
                    "Purchases +$10.00\n"
                    f"{bad_line}\n"
                    "New Balance $10.00\n"
                    "01/15 NORTHERN ROASTERS 10.00\n"
                )
                blocked = self._reconcile("research-archive", "chase-prime-visa-statements",
                                          "chase-prime-visa-statements@1.2.0:native_v1", stmt,
                                          [("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l7")])
                self.assertEqual(blocked["reconciliation"]["status"], "blocked", blocked)

    def test_citi_valid_statement_with_credits_and_payments_reconciles_under_both_profiles(self):
        # A Citi statement with Payments -$0.00, Credits -$25.00, Purchases +$100.00.
        statement = (
            "Billing Period: 01/01/26-01/31/26\n"
            "Account number ending in: 9999\n"
            "Previous Balance $0.00\n"
            "Payments -$0.00\n"
            "Credits -$25.00\n"
            "Purchases +$100.00\n"
            "Fees +$0.00\n"
            "Interest +$0.00\n"
            "Balance Transfers $0.00\n"
            "Cash Advances $0.00\n"
            "New Balance $75.00\n"
            "Sale Date\n"
            "01/15 HARBOR MARKET $100.00\n"
            "01/20 HARBOR MARKET REFUND -$25.00\n"
        )
        rows = [
            ("2026-01-15", "-100.00", "HARBOR MARKET", "l13"),
            ("2026-01-20", "25.00", "HARBOR MARKET REFUND", "l14"),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                out = self._reconcile(profile, "citi-simplicity-statements",
                                      "citi-simplicity-statements@1.2.0:native_v1", statement, rows)
                self.assertEqual(out["reconciliation"]["status"], "matched", out)
                self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-75.00")])

    def test_citi_separates_payments_from_merchant_credits_containing_payment(self):
        statement = (
            "Billing Period: 01/01/26-01/31/26\n"
            "Previous balance $100.00\n"
            "Payments -$40.00\n"
            "Credits -$30.00\n"
            "Purchases +$110.00\n"
            "New balance $140.00\n"
            "01/10 ONLINE PAYMENT, THANK YOU -$40.00\n"
            "01/15 HARBOR MARKET $100.00\n"
            "01/16 01/17 RIVER TAX PAYMENT CENTER $10.00\n"
            "01/20 HARBOR MARKET REFUND -$25.00\n"
            "01/22 RIVER TAX PAYMENT CENTER REFUND -$5.00\n"
        )
        rows = [
            ("2026-01-10", "40.00", "ONLINE PAYMENT, THANK YOU", "l7"),
            ("2026-01-15", "-100.00", "HARBOR MARKET", "l8"),
            ("2026-01-16", "-10.00", "RIVER TAX PAYMENT CENTER", "l9"),
            ("2026-01-20", "25.00", "HARBOR MARKET REFUND", "l10"),
            ("2026-01-22", "5.00", "RIVER TAX PAYMENT CENTER REFUND", "l11"),
        ]
        out = self._reconcile("research-archive", "citi-simplicity-statements",
                              "citi-simplicity-statements@1.2.0:native_v1", statement, rows)
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-40.00")])

    def test_citi_blocks_on_fees_interest_balance_transfers_or_missing_controls(self):
        for bad_line in (
            "Fees +$39.00",
            "Fees Charged +$39.00",
            "Interest +$15.25",
            "Interest Charged +$15.25",
            "Balance Transfers +$500.00",
            "Cash Advances +$100.00",
            "LATE FEE $39.00",
            "INTEREST CHARGE ON PURCHASES $15.25",
        ):
            with self.subTest(bad_line=bad_line):
                stmt = (
                    "Billing Period: 01/01/26-01/31/26\n"
                    "Previous Balance $0.00\n"
                    "Payments -$0.00\n"
                    "Credits -$0.00\n"
                    "Purchases +$100.00\n"
                    f"{bad_line}\n"
                    "New Balance $100.00\n"
                    "01/15 HARBOR MARKET $100.00\n"
                )
                out = self._reconcile("research-archive", "citi-simplicity-statements",
                                      "citi-simplicity-statements@1.2.0:native_v1", stmt,
                                      [("2026-01-15", "-100.00", "HARBOR MARKET", "l8")])
                self.assertEqual(out["reconciliation"]["status"], "blocked", out)

        # Missing opening/closing balances or wrong New Balance must block.
        mismatched = (
            "Billing Period: 01/01/26-01/31/26\n"
            "Previous Balance $0.00\n"
            "Payments -$0.00\n"
            "Credits -$0.00\n"
            "Purchases +$100.00\n"
            "New Balance $139.00\n"
            "01/15 HARBOR MARKET $100.00\n"
        )
        out = self._reconcile("research-archive", "citi-simplicity-statements",
                              "citi-simplicity-statements@1.2.0:native_v1", mismatched,
                              [("2026-01-15", "-100.00", "HARBOR MARKET", "l7")])
        self.assertEqual(out["reconciliation"]["status"], "blocked", out)
        self.assertTrue(any("closing balance" in p for p in out["reconciliation"]["problems"]), out)

        no_balances = (
            "Billing Period: 01/01/26-01/31/26\n"
            "Payments -$0.00\n"
            "Credits -$0.00\n"
            "Purchases +$100.00\n"
            "01/15 HARBOR MARKET $100.00\n"
        )
        out2 = self._reconcile("research-archive", "citi-simplicity-statements",
                               "citi-simplicity-statements@1.2.0:native_v1", no_balances,
                               [("2026-01-15", "-100.00", "HARBOR MARKET", "l5")])
        self.assertEqual(out2["reconciliation"]["status"], "blocked", out2)


    def test_offsetting_unrecognized_money_lines_block_chase_and_citi(self):
        for pack, fmt, statement, rows in (
            (
                "chase-prime-visa-statements", "chase-prime-visa-statements@1.2.0:native_v1",
                "Opening/Closing Date 01/01/26 - 01/31/26\n"
                "Previous Balance $0.00\nPayment, Credits -$0.00\nPurchases +$10.00\n"
                "UNRECOGNIZED ADJUSTMENT $25.00\nUNRECOGNIZED OFFSET -$25.00\n"
                "New Balance $10.00\n01/15 NORTHERN ROASTERS 10.00\n",
                [("2026-01-15", "-10.00", "NORTHERN ROASTERS", "l8")],
            ),
            (
                "citi-simplicity-statements", "citi-simplicity-statements@1.2.0:native_v1",
                "Billing Period: 01/01/26-01/31/26\n"
                "Previous Balance $0.00\nPayments -$0.00\nCredits -$0.00\nPurchases +$100.00\n"
                "UNRECOGNIZED ADJUSTMENT $25.00\nUNRECOGNIZED OFFSET -$25.00\n"
                "New Balance $100.00\n01/15 HARBOR MARKET $100.00\n",
                [("2026-01-15", "-100.00", "HARBOR MARKET", "l9")],
            ),
        ):
            with self.subTest(pack=pack):
                out = self._reconcile("research-archive", pack, fmt, statement, rows)
                self.assertEqual(out["reconciliation"]["status"], "blocked", out)
                self.assertEqual(out["groups"], [])
                self.assertTrue(any("no unique role" in problem for problem in out["reconciliation"]["problems"]), out)

    CARDS = {
        "chase-prime-visa-statements": (
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Previous Balance $0.00\nPayment, Credits -$0.00\nPurchases +$10.00\nNew Balance $10.00\n"
            "{lines}\n01/15 NORTHERN ROASTERS 10.00\n",
            ("2026-01-15", "-10.00", "NORTHERN ROASTERS")),
        "citi-simplicity-statements": (
            "Billing Period: 01/01/26-01/31/26\n"
            "Previous balance $0.00\nPayments -$0.00\nCredits -$0.00\nPurchases +$100.00\nNew balance $100.00\n"
            "{lines}\n01/15 HARBOR MARKET $100.00\n",
            ("2026-01-15", "-100.00", "HARBOR MARKET")),
    }

    def _card(self, pack, lines):
        statement, row = self.CARDS[pack]
        text = statement.format(lines="\n".join(lines))
        return self._reconcile("research-archive", pack, f"{pack}@1.2.0:native_v1", text,
                               [(*row, f"l{len(text.splitlines())}")])

    def test_amounts_printed_beside_the_activity_do_not_stop_chase_and_citi(self):
        ordinary = {
            "chase-prime-visa-statements": [
                "New Balance: -$10.00", "Minimum Payment Due: $40.00", "Minimum Payment Due $40.00", "Past Due Amount $0.00",
                "Balance over the Credit Access Line $0.00", "Cash Advances $0.00", "Fees Charged $0.00",
                "you may have to pay a late fee of up to $40.00 and your APRs may rise to a Penalty APR of 29.99%.",
                "late fee of up to $40.00", "Your next AutoPay payment for $10.00 will be deducted on your due date.",
                "TRANSACTIONS THIS CYCLE (CARD 9999) -$10.00", "12.50 X 1.086752136 (EXCHG RATE)",
                "TOTAL FEES FOR THIS PERIOD $0.00", "TOTAL INTEREST FOR THIS PERIOD $0.00",
                "Total fees charged in 2026 $39.00", "Total interest charged in 2026 -$1.25",
                "Purchases 20.49%(v)(d) - 0 - - 0 -", "Balance Transfers 20.49%(v)(d) $0.00 $0.00",
            ],
            "citi-simplicity-statements": [
                "Minimum payment due: $40.00", "New balance as of 01/31/26: $100.00", "Past due amount $0.00",
                "Cash advances +$0.00", "Fees +$0.00", "Interest +$0.00",
                "you may have to pay a late fee of up to $41.00", "fees of $15.00-$25.00 may apply",
                "Total fees charged in this billing period $0.00", "TOTAL INTEREST FOR THIS PERIOD $0.00",
                "Total fees charged in 2026 $39.00", "Total interest charged in 2026 $0.00",
                "Standard Purch 20.49% (V) $100.00 (D) $0.00",
            ],
        }
        for pack, lines in ordinary.items():
            with self.subTest(pack=pack):
                out = self._card(pack, lines)
                self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])

    def test_a_credit_or_dated_line_that_cannot_be_read_stops_chase_and_citi(self):
        hidden = {
            "chase-prime-visa-statements": ["01/16 MAPLE SUPPLY $25.00", "01/16 MAPLE SUPPLY 25.00 USD"],
            "citi-simplicity-statements": ["01/16 HARBOR MARKET 25.00", "01/16 HARBOR MARKET $25.00 USD"],
        }
        credits = ("ADJUSTMENT -$25.00", "ADJUSTMENT $-25.00", "ADJUSTMENT - $25.00", "ADJUSTMENT \u2212$25.00",
                   "ADJUSTMENT $25.00-", "ADJUSTMENT $25.00 CR", "ADJUSTMENT ($25.00)", "-25.00 ADJUSTMENT")
        for pack, dated in hidden.items():
            for line in (*dated, *credits):
                with self.subTest(pack=pack, line=line):
                    out = self._card(pack, [line])
                    self.assertEqual(out["reconciliation"]["status"], "blocked", out["reconciliation"])
                    self.assertTrue(any("no unique role" in problem for problem in out["reconciliation"]["problems"]), out)


class AppleCardNativeLayoutsAuditTests(_PackAuditBase):
    """Linear-time regexes, reward/amount separation, financed controls, Payment/prose tightening."""

    APPLE_VARIANTS = (
        "monthly_without_installments_v1",
        "bundled_without_installments_v1",
        "monthly_installments_v1",
    )

    def _layout(self, variant):
        manifest = packages.check(ROOT / "packages/apple-card-statements")
        self.assertEqual(manifest["version"], "1.3.0")
        return manifest["capabilities"]["document_formats"][variant]["layout"]

    def _parse(self, variant, text, period=("2026-01-01", "2026-01-31")):
        layout = self._layout(variant)
        blocks = [textfmt.Block("page", "1", text.splitlines())]
        return reconciliation._document_entries({"id": "src-000000000000"}, layout, blocks, period, "mdy", {"amount"})

    def test_redos_adversarial_lines_complete_under_50ms(self):
        adversarial = [
            "01/15/2026 A" + " 2%" * 165 + " X $1.00",  # > 500 chars
            "01/15/2026 A" + " 2%" * 300 + " X $1.00",  # 920 chars (v1.1.0 took ~1.8s)
            "01/15/2026 A" + " 2%" * 300 + " $1.00",
            "01/15/2026 A" + " $1.00" * 100 + " X",
            "01/15/2026 " + "Daily Cash Adjustment " * 30 + "X",
            "Total charges, credits and returns " + "a" * 500,
            "01/15/2026 " + " (RETURN) " * 60 + " X",
        ]
        for variant in self.APPLE_VARIANTS:
            layout = self._layout(variant)
            patterns = [
                re.compile(layout["entry"]),
                re.compile(layout["ignore"][0]),
                *(re.compile(g["entries"]) for g in layout["net_controls"]),
                *(re.compile(g["control"]) for g in layout["net_controls"]),
                *(re.compile(a["entry"]) for a in layout["line_groups"]["additional_postings"]),
            ]
            for sample in adversarial:
                for pat in patterns:
                    t0 = time.perf_counter()
                    pat.fullmatch(sample)
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertLess(elapsed_ms, 50.0, f"{variant} took {elapsed_ms:.2f}ms on {sample[:40]!r}")

    def test_wrapped_reward_is_never_swapped_with_transaction_amount(self):
        for variant in self.APPLE_VARIANTS:
            with self.subTest(variant=variant):
                financed = "Total financed $0.00\n" if variant == "monthly_installments_v1" else ""
                stmt = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $0.00\n"
                    "01/15/2026 ORCHARD ONLINE STORE 3% $3.87\n"
                    "$129.00\n"
                    "01/18/2026 LONG MERCHANT NAME\n"
                    "2% $0.40\n"
                    "$20.00\n"
                    "01/19/2026 PARTNER STORE 5% Daily Cash at Partner Spring 2026 Partner 5% Offer $0.50 $10.00\n"
                    "Total payments for this period $0.00\n"
                    "Total charges, credits and returns\n"
                    "$159.00\n"
                    f"{financed}"
                    "Total Balance $159.00\n"
                )
                entries, _, _, _ = self._parse(variant, stmt)
                self.assertEqual(
                    [(r["description"], r["amount"], r.get("reward")) for _, r in entries],
                    [
                        ("ORCHARD ONLINE STORE", "$129.00", "$3.87"),
                        ("LONG MERCHANT NAME", "$20.00", "$0.40"),
                        ("PARTNER STORE", "$10.00", "$0.50"),
                    ],
                )

        # End-to-end reconciliation verifies wrapped $129.00 reconciles against -$129.00 (not -$3.87).
        stmt_e2e = (
            "Jan 1, 2026 — Jan 31, 2026\n"
            "Previous Total Balance $0.00\n"
            "01/15/2026 ORCHARD ONLINE STORE 3% $3.87\n"
            "$129.00\n"
            "Total payments for this period $0.00\n"
            "Total charges, credits and returns $129.00\n"
            "Total Balance $129.00\n"
        )
        for profile in PROFILES:
            with self.subTest(profile=profile):
                out = self._reconcile(profile, "apple-card-statements",
                                      "apple-card-statements@1.3.0:monthly_without_installments_v1", stmt_e2e,
                                      [("2026-01-15", "-129.00", "ORCHARD ONLINE STORE", "l3-4")])
                self.assertEqual(out["reconciliation"]["status"], "matched", out)
                self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-129.00")])

    def test_wrapped_return_and_daily_cash_adjustment_never_swaps_and_valid_dual_posting_works(self):
        for variant in self.APPLE_VARIANTS:
            with self.subTest(variant=variant):
                financed = "Total financed $0.00\n" if variant == "monthly_installments_v1" else ""
                # Repro 2b: ambiguous single amount after -2% followed by -$10.00 MUST block, never swap.
                ambiguous = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $20.00\n"
                    "01/15/2026 PINE STORE (RETURN) Daily Cash Adjustment -2% -$0.20\n"
                    "-$10.00\n"
                    "Total payments for this period $0.00\n"
                    "Total charges, credits and returns -$10.20\n"
                    f"{financed}"
                    "Total Balance $9.80\n"
                )
                with self.assertRaisesRegex(CollatorError, "ambiguous between postings"):
                    self._parse(variant, ambiguous)

                # Valid same-line dual posting with distinct reward (-$0.20) and return amount (-$10.00) + line 2 ($0.20).
                valid_same_line = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $20.00\n"
                    "01/15/2026 PINE STORE (RETURN) Daily Cash Adjustment -2% -$0.20 -$10.00\n"
                    "$0.20\n"
                    "Total payments for this period $0.00\n"
                    "Total charges, credits and returns -$9.80\n"
                    f"{financed}"
                    "Total Balance $10.20\n"
                )
                entries, _, _, _ = self._parse(variant, valid_same_line)
                self.assertEqual(
                    [(r["description"], r["amount"]) for _, r in entries],
                    [("PINE STORE (RETURN)", "-$10.00"), ("Daily Cash Adjustment", "$0.20")],
                )

                # Valid 3-line wrapped dual posting with distinct reward and return amount on line 2.
                valid_wrapped = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $20.00\n"
                    "01/15/2026 PINE STORE\n"
                    "(RETURN)\n"
                    "Daily Cash Adjustment -2% -$0.20 -$10.00\n"
                    "$0.20\n"
                    "Total payments for this period $0.00\n"
                    "Total charges, credits and returns -$9.80\n"
                    f"{financed}"
                    "Total Balance $10.20\n"
                )
                entries2, _, _, _ = self._parse(variant, valid_wrapped)
                self.assertEqual(
                    [(r["description"], r["amount"]) for _, r in entries2],
                    [("PINE STORE (RETURN)", "-$10.00"), ("Daily Cash Adjustment", "$0.20")],
                )

    def test_same_line_and_wrapped_financed_entries_reconcile(self):
        stmt = (
            "Jan 1, 2026 — Jan 31, 2026\n"
            "Previous Total Balance $0.00\n"
            "01/15/2026 ORCHARD STORE 3% $3.00 TRANSACTION #003b611ec680 $100.00\n"
            "01/16/2026 ORCHARD STORE 3% $3.87 TRANSACTION #003b611ec681\n"
            "$129.00\n"
            "Total payments for this period $0.00\n"
            "Total charges, credits and returns $0.00\n"
            "Total financed $229.00\n"
            "Total Balance $229.00\n"
        )
        rows = [
            ("2026-01-15", "-100.00", "ORCHARD STORE TRANSACTION #003b611ec680", "l3"),
            ("2026-01-16", "-129.00", "ORCHARD STORE TRANSACTION #003b611ec681", "l4-5"),
        ]
        out = self._reconcile("research-archive", "apple-card-statements",
                              "apple-card-statements@1.3.0:monthly_installments_v1", stmt, rows)
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        self.assertEqual([(g["month"], g["net"]) for g in out["groups"]], [("2026-01", "-229.00")])

        # A financed entry on a without-installments layout still blocks safely.
        out_no_inst = self._reconcile("research-archive", "apple-card-statements",
                                      "apple-card-statements@1.3.0:monthly_without_installments_v1", stmt, rows)
        self.assertEqual(out_no_inst["reconciliation"]["status"], "blocked", out_no_inst)

    def test_tightened_payment_prose_ignore_and_dated_summary_lines(self):
        # Covers Repros 4, 5, 6, 7 simultaneously across all 3 variants.
        for variant in self.APPLE_VARIANTS:
            with self.subTest(variant=variant):
                financed = "Total financed $0.00\n" if variant == "monthly_installments_v1" else ""
                stmt = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $50.00\n"
                    "01/10/2026 ACH DEPOSIT INTERNET TRANSFER FROM ACCOUNT ENDING IN 9999 -$25.00\n"
                    "01/12/2026 Apple Cash Payment -$15.00\n"
                    "01/13/2026 Payment Thank You -$10.00\n"
                    "Total payments for this period -$50.00\n"
                    "01/15/2026 RIVER TAX PAYMENT CENTER 1% $1.00 $100.00\n"
                    "01/31/2026 Minimum Payment Due $25.00\n"
                    "Total charges, credits and returns may include merchant adjustments.\n"
                    "Total Balance $100.00 as of Jan 31, 2026\n"
                    "Total charges, credits and returns for this period\n"
                    "$100.00\n"
                    f"{financed}"
                    "Total Balance $100.00\n"
                )
                entries, _, _, _ = self._parse(variant, stmt)
                self.assertEqual(
                    [(r["description"], r["amount"]) for _, r in entries],
                    [
                        ("ACH DEPOSIT INTERNET TRANSFER FROM ACCOUNT ENDING IN 9999", "-$25.00"),
                        ("Apple Cash Payment", "-$15.00"),
                        ("Payment Thank You", "-$10.00"),
                        ("RIVER TAX PAYMENT CENTER", "$100.00"),
                    ],
                )

    def test_merchant_specific_hkghkg_continuation_removed(self):
        stmt = (
            "Jan 1, 2026 — Jan 31, 2026\n"
            "Previous Total Balance $0.00\n"
            "01/15/2026 PINE STORE 2% $0.20 $10.00\n"
            "0000000000HKGHKG\n"
            "Total payments for this period $0.00\n"
            "Total charges, credits and returns $10.00\n"
            "Total Balance $10.00\n"
        )
        entries, _, _, _ = self._parse("monthly_without_installments_v1", stmt)
        self.assertEqual(entries[0][1]["description"], "PINE STORE")


    def test_unattached_standalone_amounts_block_every_stable_apple_variant(self):
        for variant in self.APPLE_VARIANTS:
            with self.subTest(variant=variant):
                financed = "Total financed $0.00\n" if variant == "monthly_installments_v1" else ""
                stmt = (
                    "Jan 1, 2026 — Jan 31, 2026\n"
                    "Previous Total Balance $0.00\n"
                    "$0.20\n"
                    "01/15/2026 ORCHARD STORE 2% $0.20 $10.00\n"
                    "Total payments for this period $0.00\n"
                    "Total charges, credits and returns $10.00\n"
                    f"{financed}"
                    "Total Balance $10.00\n"
                )
                with self.assertRaises(CollatorError):
                    self._parse(variant, stmt)


class StatementPacksHygieneAndRankingAuditTests(unittest.TestCase):
    """No hardcoded personal/case identifiers, no placeholder signature ties, accurate format ranking."""

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.ws = workspace.init(self.root / "study", "research-archive")
        packages.install(self.ws, ROOT / "packages/accounting")
        for pack in ALL_STATEMENT_PACKS:
            packages.install(self.ws, ROOT / "packages" / pack)

    def test_no_hardcoded_account_case_or_merchant_identifiers_and_no_duplicate_signatures(self):
        forbidden = re.compile(r"2489|2374|x1147|x2961|x4818|x5228|\bpoh\b|poh_|HKGHKG", re.IGNORECASE)
        placeholder_sigs = (("ACCOUNT ACTIVITY|Account Activity", 2), ("Statement|STATEMENT", 1))
        seen_signatures = {}
        expected_versions = {
            "american-express-statements": "1.2.0",
            "apple-card-statements": "1.3.0",
            "chase-prime-visa-statements": "1.2.0",
            "citi-simplicity-statements": "1.2.0",
            "schwab-statements": "1.2.0",
        }
        for pack in ALL_STATEMENT_PACKS:
            path = ROOT / "packages" / pack / "package.json"
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"Forbidden identifier found in {path}")
            manifest = packages.check(path)
            self.assertEqual(manifest["version"], expected_versions.get(pack, "1.1.0"), pack)
            for fmt_name, spec in manifest["capabilities"]["document_formats"].items():
                sigs = tuple((s["pattern"], s["weight"]) for s in spec.get("signatures", []))
                self.assertTrue(sigs, f"Missing signatures on {pack}:{fmt_name}")
                self.assertNotEqual(sigs, placeholder_sigs,
                                    f"Placeholder signature still present on {pack}:{fmt_name}")
                self.assertNotIn(sigs, seen_signatures,
                                 f"Duplicate signatures between {seen_signatures.get(sigs)} and {pack}:{fmt_name}")
                seen_signatures[sigs] = f"{pack}:{fmt_name}"

            readme = (ROOT / "packages" / pack / "README.md").read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(readme), f"Forbidden identifier found in {pack}/README.md")

    def test_generic_activity_statement_text_has_no_perfect_placeholder_matches(self):
        found = document_formats.candidates(self.ws, "Account Activity\nStatement\n")
        perfect = [row for row in found if row["score"] == row["possible"]]
        self.assertEqual(perfect, [], f"Placeholder signatures matched generic text at 1.0: {perfect}")
        matched_packs = {row["format"].split("@", 1)[0] for row in found}
        self.assertEqual(matched_packs & set(SIX_TAIL_PACKS), set(),
                         f"Tail statement packs matched generic placeholder text: {found}")

    def test_chase_citi_and_venmo_csv_rank_first(self):
        chase_stmt = (
            "Statement\n"
            "Account Activity\n"
            "Opening/Closing Date 01/01/26 - 01/31/26\n"
            "Account Number: XXXX XXXX XXXX 9999\n"
            "Previous Balance $0.00\n"
            "Payment, Credits -$0.00\n"
            "Purchases +$10.00\n"
            "New Balance $10.00\n"
            "Merchant Name or Transaction Description\n"
            "01/15 NORTHERN ROASTERS 10.00\n"
        )
        chase_found = document_formats.candidates(self.ws, chase_stmt)
        self.assertEqual(chase_found[0]["format"], "chase-prime-visa-statements@1.2.0:native_v1")
        self.assertEqual(chase_found[0]["score"], chase_found[0]["possible"])

        citi_stmt = (
            "Statement\n"
            "Account Activity\n"
            "Billing Period: 01/01/26-01/31/26\n"
            "Account number ending in: 9999\n"
            "Previous Balance $0.00\n"
            "Payments -$0.00\n"
            "Credits -$25.00\n"
            "Purchases +$100.00\n"
            "New Balance $75.00\n"
            "Sale Date\n"
            "01/15 HARBOR MARKET $100.00\n"
        )
        citi_found = document_formats.candidates(self.ws, citi_stmt)
        self.assertEqual(citi_found[0]["format"], "citi-simplicity-statements@1.2.0:native_v1")
        self.assertEqual(citi_found[0]["score"], citi_found[0]["possible"])

        for header in (
            "ID,Datetime,Type,Status,Note,From,To,Amount (total),Amount (fee),Funding Source,Destination\n",
            ",ID,Datetime,Type,Status,Note,From,To,Amount (total)\n",
        ):
            with self.subTest(header=header):
                venmo_found = document_formats.candidates(self.ws, header)
                self.assertEqual(venmo_found[0]["format"], "venmo-statements@1.1.0:csv_v1")
                self.assertEqual(venmo_found[0]["score"], venmo_found[0]["possible"])

        venmo_pdf = (
            "VenmoStatement_2026_01\n"
            "Statement Period: 01/01/2026 - 01/31/2026\n"
            "Account Activity\n"
            "Datetime  Type  Status  Amount (total)\n"
        )
        venmo_pdf_found = document_formats.candidates(self.ws, venmo_pdf)
        self.assertEqual(venmo_pdf_found[0]["format"], "venmo-statements@1.1.0:monthly_native_v1")
        self.assertEqual(venmo_pdf_found[0]["score"], venmo_pdf_found[0]["possible"])

        schwab_csv = "Account,As Of,Balance\nCharles Schwab Brokerage,2026-01-31,1000.00\n"
        schwab_found = document_formats.candidates(self.ws, schwab_csv)
        self.assertEqual(schwab_found[0]["format"], "schwab-statements@1.2.0:balance_csv_v1")
        self.assertEqual(schwab_found[0]["score"], schwab_found[0]["possible"])

    def test_six_remaining_statement_packs_disambiguate_and_rank_first(self):
        samples = [
            (
                "coinbase-statements@1.1.0:bundled_native_v1",
                "Coinbase\n"
                "Account Statement\n"
                "Statement Period: Jan 1, 2026 - Jan 31, 2026\n"
                "Portfolio Balance: $1,250.00\n"
                "Asset  Quantity  Spot Price  Transaction Type\n",
            ),
            (
                "forbright-statements@1.1.0:bundled_native_v1",
                "Forbright Bank\n"
                "Account Statement\n"
                "Statement Period: 01/01/2026 - 01/31/2026\n"
                "Growth Savings\n"
                "Beginning Balance $1,000.00\n"
                "Interest Earned $3.50\n"
                "Ending Balance $1,003.50\n",
            ),
            (
                "rocket-mortgage-statements@1.1.0:monthly_native_v1",
                "Rocket Mortgage\n"
                "Mortgage Statement\n"
                "Loan Number: 0000123456\n"
                "Unpaid Principal Balance $210,000.00\n"
                "Escrow Balance $3,400.00\n"
                "Payment Due Date: 02/01/2026\n"
                "Total Amount Due $1,850.00\n"
                "Interest Rate 5.25%\n",
            ),
            (
                "td-ameritrade-statements@1.1.0:monthly_native_v1",
                "TD Ameritrade\n"
                "Reporting Period: 01/01/2026 - 01/31/2026\n"
                "Portfolio Summary\n"
                "Total Account Value $15,000.00\n"
                "Positions  Market Value\n",
            ),
            (
                "voya-retirement-statements@1.1.0:retirement_native_v1",
                "Voya Financial\n"
                "Quarterly Statement\n"
                "Statement Period: 01/01/2026 - 03/31/2026\n"
                "Retirement Plan\n"
                "Vested Balance $42,000.00\n"
                "Employee Contributions $1,500.00\n"
                "Employer Match $750.00\n",
            ),
            (
                "wells-fargo-statements@1.1.0:checking_bundle_native_v1",
                "Wells Fargo Bank, N.A.\n"
                "Everyday Checking\n"
                "Statement period activity summary\n"
                "Beginning balance on 1/1 $1,200.00\n"
                "Deposits/Additions $500.00\n"
                "Withdrawals/Subtractions -$200.00\n"
                "Ending balance on 1/31 $1,500.00\n",
            ),
            # Adjacent peer issuers still rank cleanly first with all 18 packs installed.
            (
                "schwab-statements@1.2.0:monthly_native_v1",
                "Charles Schwab\n"
                "Statement Period: 01/01/2026 - 01/31/2026\n"
                "Starting Account Value $10,000.00\n"
                "Ending Account Value $10,500.00\n"
                "Positions\n",
            ),
            (
                "chase-checking-statements@1.1.0:bundled_native_v1",
                "JPMorgan Chase Bank\n"
                "CHECKING SUMMARY\n"
                "Beginning Balance $1,000.00\n"
                "Deposits and Additions $500.00\n"
                "Ending Balance $1,500.00\n",
            ),
            (
                "bank-of-america-statements@1.1.0:monthly_native_v1",
                "Bank of America\n"
                "Beginning balance on January 1, 2026 $1,000.00\n"
                "Deposits and other additions $500.00\n"
                "Ending balance on January 31, 2026 $1,500.00\n",
            ),
            (
                "usbank-statements@1.1.0:checking_native_v1",
                "U.S. Bank\n"
                "Checking Account\n"
                "Deposits / Credits $500.00\n"
                "Other Withdrawals -$200.00\n",
            ),
        ]
        for expected_fmt, passage in samples:
            with self.subTest(expected_fmt=expected_fmt):
                found = document_formats.candidates(self.ws, passage)
                self.assertTrue(found, f"No candidates matched for {expected_fmt}")
                self.assertEqual(found[0]["format"], expected_fmt, found[:5])
                self.assertEqual(found[0]["score"], found[0]["possible"], found[0])
                perfect = [row["format"] for row in found if row["score"] == row["possible"]]
                self.assertEqual(perfect, [expected_fmt], f"Ambiguous 100% tie for {expected_fmt}: {perfect}")

        # Word boundary prevents unrelated words like "Voyage" from matching Voya's issuer signature.
        voyage_found = document_formats.candidates(self.ws, "Royal Voyage Travel\nStatement\n")
        voya_hits = [row for row in voyage_found if row["format"].startswith("voya-retirement-statements@")]
        self.assertEqual(voya_hits, [], voya_hits)

    def test_schwab_candidate_header_signatures_are_bounded_and_fast(self):
        manifest = packages.check(ROOT / "packages/schwab-statements")
        signatures = manifest["capabilities"]["document_formats"]["balance_csv_v1"]["signatures"]
        header_patterns = [row["pattern"] for row in signatures if row["description"] in {"CSV balance header", "CSV date column"}]
        self.assertEqual(len(header_patterns), 2)
        for pattern in header_patterns:
            self.assertIn("{0,512}", pattern)
            compiled = re.compile(pattern)
            started = time.perf_counter()
            compiled.search("Account" + ",x" * 20000 + "\n")
            self.assertLess((time.perf_counter() - started) * 1000, 50.0)

    def test_usbank_signature_regex_is_linear_and_matches_masked_accounts(self):
        # Adversarial non-matching inputs with 30 repeated mask/dash characters must complete in < 50ms.
        for noise in ("-" * 30, "X" * 30, "X " * 30, "*•-" * 15):
            passage = f"U.S. Bank\nStatement Period: 01/01/2090 - 01/31/2090\nAccount Number: {noise}\n"
            t0 = time.perf_counter()
            document_formats.candidates(self.ws, passage)
            elapsed = time.perf_counter() - t0
            self.assertLess(elapsed, 0.05, f"ReDoS regression on usbank-statements signature ({elapsed:.4f}s)")

        # Valid masked account numbers still match monthly_native_v1 at 100% score.
        for acct in ("XXXX-XXXX-1234", "**** 5678", "•••• •••• 9012", "4321"):
            passage = (
                "U.S. Bank\n"
                "Statement Period: 01/01/2090 - 01/31/2090\n"
                f"Account Number: {acct}\n"
                "Beginning Balance $1,000.00\n"
            )
            found = document_formats.candidates(self.ws, passage)
            top = next(row for row in found if row["format"] == "usbank-statements@1.1.0:monthly_native_v1")
            self.assertEqual(top["score"], top["possible"], (acct, top))


if __name__ == "__main__":
    unittest.main()
