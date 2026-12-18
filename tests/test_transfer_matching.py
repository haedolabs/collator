"""Checked transfer pairs and measured transfer leads over invented Accounting rows."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from collator import (
    ROOT, activity_report, cli, daily_balances, leads, linkrules, owned, package_tables, packages, records,
    relations, statement_ledger, tables, transfer_matching, workspace,
)
from _helpers import PROFILES, TempCache


PERSON = {key: value for key, value in os.environ.items()
          if key not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
ASSISTANT = {**PERSON, "COLLATOR_ASSISTANT": "1"}
PRIV_FENCE = {"court-matter": "privileged", "research-archive": "restricted"}


class Fixture:
    def __init__(self, base, profile):
        self.ws = workspace.init(base / "workspace", profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        path = base / "transfers.csv"
        path.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "S1,2090-01-01,Checking,USD,-100.00,TRANSFER OUT,Aster\n"
            "S2,2090-01-01,Savings,USD,100.00,TRANSFER IN,Aster\n"
            "D1,2090-01-01,Checking,USD,-200.00,DELAY OUT,Aster\n"
            "D2,2090-01-04,Savings,USD,200.00,DELAY IN,Aster\n"
            "E1,2090-01-01,Checking,USD,-300.00,EIGHT OUT,Aster\n"
            "E2,2090-01-09,Savings,USD,300.00,EIGHT IN,Aster\n"
            "T1,2090-01-02,Checking,USD,-50.00,ALPHA,Aster\n"
            "T2,2090-01-02,Savings,USD,50.00,BETA,Aster\n"
            "T3,2090-01-02,Brokerage,USD,50.00,GAMMA,Aster\n"
            "X1,2090-01-03,Checking,USD,-25.00,XFER to somewhere,Aster\n"
            "C1,2090-01-01,Checking,USD,-75.00,CURRENCY OUT,Aster\n"
            "C2,2090-01-01,Savings,EUR,75.00,CURRENCY IN,Aster\n"
            "A1,2090-01-01,Checking,USD,-125.00,SAME ACCOUNT OUT,Aster\n"
            "A2,2090-01-01,Checking,USD,125.00,SAME ACCOUNT IN,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", path, table="invented_ledger", why="invented transfer rows",
        )

    @staticmethod
    def rid(identifier):
        return "invented_ledger/" + identifier

    @staticmethod
    def request():
        return {"since": "2090-01-01", "until": "2090-01-10"}


class TransferMatchingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def fixture(self, profile):
        base = self.base / self._testMethodName / profile
        base.mkdir(parents=True)
        return Fixture(base, profile)

    @staticmethod
    def lead_id(ws, kind, source, target):
        return next(lid for lid, _, a, b, _ in leads._links(ws, kind) if a == source and b == target)

    @staticmethod
    def row(result, identifier):
        return next(row for row in result["rows"] if row["id"] == "invented_ledger/" + identifier)

    def test_finders_and_ledger_states_cover_every_pair_rule(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                counts = leads.propose(fx.ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])
                self.assertEqual(counts, {"transfer_same_day": 3, "transfer_1_to_7_days": 1})
                before = fx.ws.records_log.read_bytes()
                result = statement_ledger.ledger(fx.ws, fx.request())
                same = self.row(result, "S1")
                self.assertEqual(same["transfer_state"], "to_approve")
                self.assertIsNotNone(same["transfer_pair"])
                self.assertEqual((same["transfer_account"], same["transfer_entity"]), ("Savings", "Aster"))
                self.assertEqual(self.row(result, "S2")["transfer_account"], "Checking")
                self.assertEqual(self.row(result, "D1")["transfer_state"], "to_approve")
                self.assertTrue(self.row(result, "T1")["transfer_rivals"])
                self.assertEqual(self.row(result, "T2")["transfer_state"], "to_approve")
                self.assertEqual(self.row(result, "T3")["transfer_state"], "to_approve")
                self.assertEqual(self.row(result, "X1")["transfer_state"], "possible_transfer")
                self.assertIsNone(self.row(result, "X1")["transfer_pair"])
                for identifier in ("E1", "E2", "C1", "C2", "A1", "A2"):
                    self.assertIsNone(self.row(result, identifier)["transfer_state"], identifier)
                self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_date_bins_match_brute_force_across_civil_months_and_years(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                rows = transfer_matching._rows(fx.ws)
                for i, day in enumerate(("2089-12-24", "2089-12-25", "2089-12-31", "2090-01-08", "2090-01-09")):
                    rows.append({
                        "id": f"invented/{i}", "date": day, "amount": Decimal("100"),
                        "currency": "USD", "account": "Savings",
                    })
                for kind, days in ((transfer_matching.SAME_DAY, range(1)), (transfer_matching.WINDOW, range(1, 8))):
                    expected = sorted({
                        (transfer_matching.TYPE, a["id"], b["id"])
                        for a in rows for b in rows
                        if a["amount"] < 0 < b["amount"] and a["amount"].copy_abs() == b["amount"]
                        and a["currency"] == b["currency"] and a["account"] != b["account"]
                        and abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days) in days
                    })
                    with mock.patch.object(transfer_matching, "_rows", return_value=rows):
                        self.assertEqual(transfer_matching.find(fx.ws, kind), expected)

    def test_confirmation_is_one_to_one_withdraws_rivals_and_uses_the_measure(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                leads.propose(fx.ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])
                same = self.lead_id(fx.ws, transfer_matching.SAME_DAY, fx.rid("S1"), fx.rid("S2"))
                chosen = self.lead_id(fx.ws, transfer_matching.SAME_DAY, fx.rid("T1"), fx.rid("T2"))
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.judge(fx.ws, [(same, "yes")], why="checked invented same-day pair")
                    leads.judge(fx.ws, [(chosen, "yes")], why="checked invented rival pair")
                rival = ("transfer_pair", fx.rid("T1"), fx.rid("T3"))
                self.assertNotIn(rival, {(t, a, b) for _, t, a, b, _ in leads._links(fx.ws, transfer_matching.SAME_DAY)})
                self.assertEqual(leads.measure(fx.ws, transfer_matching.SAME_DAY)["right"], 2)
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(result, "S1")["transfer_state"], "confirmed")
                self.assertEqual(self.row(result, "T1")["transfer_state"], "confirmed")
                self.assertIsNone(self.row(result, "T3")["transfer_state"])
                with mock.patch.dict(os.environ, PERSON, clear=True), \
                        mock.patch.object(leads, "MIN_JUDGED", 2), mock.patch.object(leads, "PRECISION", 1.0):
                    measured = leads.confirm_kind(fx.ws, transfer_matching.SAME_DAY, why="measured invented sample")
                self.assertEqual((measured["judged"], measured["right"]), (2, 2))
                self.assertIsNotNone(leads.confirmation(fx.ws, transfer_matching.SAME_DAY))

    def test_manual_relationship_is_checked_when_made_and_read(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with self.assertRaisesRegex(relations.RelationError, "negative outflow"):
                    relations.relate(fx.ws, "transfer_pair", fx.rid("S2"), fx.rid("S1"), why="reversed invented pair")
                with self.assertRaisesRegex(relations.RelationError, "at most 7 days"):
                    relations.relate(fx.ws, "transfer_pair", fx.rid("E1"), fx.rid("E2"), why="eight-day invented pair")
                with self.assertRaisesRegex(relations.RelationError, "one currency"):
                    relations.relate(fx.ws, "transfer_pair", fx.rid("C1"), fx.rid("C2"), why="cross-currency invented pair")
                rel = relations.relate(
                    fx.ws, "transfer_pair", fx.rid("S1"), fx.rid("S2"), why="reviewed invented same-day pair",
                )
                self.assertEqual(relations.get(fx.ws, rel["id"])["id"], rel["id"])
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(result, "S1")["transfer_state"], "confirmed")
                self.assertEqual(self.row(result, "S1")["transfer_pair"], rel["id"])

    def test_assistant_propose_reads_every_row_and_never_wipes_confirmed_transfers(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.propose(fx.ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])
                    same = self.lead_id(fx.ws, transfer_matching.SAME_DAY, fx.rid("S1"), fx.rid("S2"))
                    leads.judge(fx.ws, [(same, "yes")], why="person confirmed invented transfer")
                    leads.propose(fx.ws)
                before = fx.ws.records_log.read_bytes()
                out = io.StringIO()
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                        code = cli.main(["leads", "propose", "-w", str(fx.ws.root)])
                    self.assertEqual(code, 0, out.getvalue())
                    shown, withheld = leads.propose(fx.ws, [transfer_matching.SAME_DAY], with_withheld=True)
                    with self.assertRaises(linkrules.RuleError):
                        linkrules.run(fx.ws, leads.rule_name(transfer_matching.SAME_DAY))
                    with self.assertRaises(transfer_matching.TransferError) as texc:
                        transfer_matching.find(fx.ws, transfer_matching.SAME_DAY)
                    self.assertEqual(texc.exception.code, "person_only")
                self.assertEqual(fx.ws.records_log.read_bytes(), before)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    self.assertEqual(leads.propose(fx.ws, [transfer_matching.SAME_DAY]),
                                     {transfer_matching.SAME_DAY: shown[transfer_matching.SAME_DAY]
                                      + withheld[transfer_matching.SAME_DAY]})
                    live = {(a, b, state) for _, _, a, b, state in leads._links(fx.ws, transfer_matching.SAME_DAY)}
                    self.assertIn((fx.rid("S1"), fx.rid("S2"), "live"), live)

    def test_cross_kind_rivals_one_to_one_guards_and_preserved_human_confirmations(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"cross-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                csv_path = base / "txns.csv"
                csv_path.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "O1,2090-01-01,Checking,USD,-100.00,TRANSFER OUT,Aster\n"
                    "I1,2090-01-01,Savings,USD,100.00,TRANSFER IN SAME,Aster\n"
                    "I2,2090-01-03,Brokerage,USD,100.00,TRANSFER IN DELAY,Aster\n"
                    "O2,2090-01-05,Checking,USD,-250.00,SECOND OUT,Aster\n"
                    "I3,2090-01-05,Savings,USD,250.00,SECOND IN,Aster\n"
                    "O3,2090-01-06,Checking,USD,-350.00,THIRD OUT,Aster\n"
                    "I4,2090-01-08,Savings,USD,350.00,THIRD IN,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", csv_path, table="txns", why="invented")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.propose(ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])
                    same_o1 = self.lead_id(ws, transfer_matching.SAME_DAY, "txns/O1", "txns/I1")
                    win_o1 = self.lead_id(ws, transfer_matching.WINDOW, "txns/O1", "txns/I2")
                    same_o2 = self.lead_id(ws, transfer_matching.SAME_DAY, "txns/O2", "txns/I3")
                    win_o3 = self.lead_id(ws, transfer_matching.WINDOW, "txns/O3", "txns/I4")

                    # Batch confirming competing pairs across SAME_DAY and WINDOW must be refused
                    with self.assertRaises(leads.LeadError):
                        leads.judge(ws, [(same_o1, "yes"), (win_o1, "yes")], why="conflicting cross-kind batch")

                    # Confirming SAME_DAY by measure while O1 has a cross-kind rival in WINDOW must be refused
                    leads.judge(ws, [(same_o2, "yes")], why="confirmed second same-day pair")
                    with mock.patch.object(leads, "MIN_JUDGED", 1), mock.patch.object(leads, "PRECISION", 1.0):
                        with self.assertRaises(leads.LeadError):
                            leads.confirm_kind(ws, transfer_matching.SAME_DAY, why="still ambiguous cross-kind")

                    # Judging same_o1 yes withdraws its cross-kind rival win_o1 without harming WINDOW measure
                    leads.judge(ws, [(same_o1, "yes")], why="confirmed same-day over delayed rival")
                    win_links = {(a, b) for _, _, a, b, _ in leads._links(ws, transfer_matching.WINDOW)}
                    self.assertNotIn(("txns/O1", "txns/I2"), win_links)
                    self.assertEqual(leads.measure(ws, transfer_matching.WINDOW)["judged"], 0)

                    # Manual relate cannot create a second live pair on O1 or duplicate O1->I1
                    with self.assertRaisesRegex(relations.RelationError, "one to one"):
                        relations.relate(ws, "transfer_pair", "txns/O1", "txns/I2", why="competing manual")
                    with self.assertRaisesRegex(relations.RelationError, "one to one"):
                        relations.relate(ws, "transfer_pair", "txns/O1", "txns/I1", why="duplicate manual")
                    # Manual lead can be created, but confirming it must fail 1-to-1 guard
                    manual_lead = relations.relate(
                        ws, "transfer_pair", "txns/O1", "txns/I2", lead=True, why="unconfirmed rival",
                    )
                    with self.assertRaisesRegex(relations.RelationError, "one to one"):
                        relations.confirm(ws, manual_lead["id"], why="cannot confirm rival")
                    relations.unrelate(ws, manual_lead["id"], why="clean up test lead")

                    # Now both kinds can be confirmed by measure safely without creating duplicate live pairs
                    leads.judge(ws, [(win_o3, "yes")], why="confirmed delayed pair")
                    with mock.patch.object(leads, "MIN_JUDGED", 1), mock.patch.object(leads, "PRECISION", 1.0):
                        leads.confirm_kind(ws, transfer_matching.SAME_DAY, why="measured same-day")
                        leads.confirm_kind(ws, transfer_matching.WINDOW, why="measured window")

                    # Adding a new same-day rival I5 and re-running propose must NOT wipe human-confirmed (O1, I1)
                    owned.own(ws, "txns", why="own txns for rival arrival")
                    owned.write(ws, "txns", "add", "I5", {
                        "id": "I5", "date": "2090-01-01", "account": "Reserve", "currency": "USD",
                        "amount": "100.00", "description": "RIVAL IN", "owner": "Aster",
                    }, why="arriving same-day rival")
                    owned.write(ws, "txns", "add", "I6", {
                        "id": "I6", "date": "2090-01-02", "account": "Vault", "currency": "USD",
                        "amount": "100.00", "description": "RIVAL DELAY", "owner": "Aster",
                    }, why="arriving delayed rival")
                    leads.propose(ws, [transfer_matching.SAME_DAY, transfer_matching.WINDOW])
                    same_after = {(a, b, s) for _, _, a, b, s in leads._links(ws, transfer_matching.SAME_DAY)}
                    win_after = {(a, b, s) for _, _, a, b, s in leads._links(ws, transfer_matching.WINDOW)}
                    self.assertIn(("txns/O1", "txns/I1", "live"), same_after)
                    self.assertNotIn(("txns/O1", "txns/I5", "live"), same_after)
                    self.assertNotIn(("txns/O1", "txns/I5", "lead"), same_after)
                    self.assertNotIn(("txns/O1", "txns/I6", "live"), win_after)
                    self.assertNotIn(("txns/O1", "txns/I6", "lead"), win_after)
                    # Ledger reads cleanly with zero TransferError
                    result = statement_ledger.ledger(ws, {"since": "2090-01-01", "until": "2090-01-10"})
                    row_o1 = next(r for r in result["rows"] if r["id"] == "txns/O1")
                    self.assertEqual(row_o1["transfer_state"], "confirmed")

    def test_stale_edited_transfer_reports_problem_and_can_be_unrelated(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    owned.own(fx.ws, "invented_ledger", why="allow editing invented ledger")
                    rel = relations.relate(
                        fx.ws, "transfer_pair", fx.rid("S1"), fx.rid("S2"), why="confirmed pair",
                    )
                    owned.write(fx.ws, "invented_ledger", "set", "S1", {"amount": "-105.00"}, why="fix typo")
                    # Ledger, daily balances, and activity report must NOT crash; problem is reported on row
                    ledger = statement_ledger.ledger(fx.ws, fx.request())
                    s1 = self.row(ledger, "S1")
                    self.assertNotEqual(s1["transfer_state"], "confirmed")
                    self.assertTrue(any("Invalid transfer pair" in p for p in s1["problems"]), s1["problems"])
                    daily_balances.balances(fx.ws, fx.request())
                    activity_report.report(fx.ws, fx.request())
                    # Unrelating the stale link must succeed cleanly
                    withdrawn = relations.unrelate(fx.ws, rel["id"], why="withdraw stale pair after edit")
                    self.assertTrue(withdrawn["retired"])
                    ledger_after = statement_ledger.ledger(fx.ws, fx.request())
                    self.assertFalse(any("Invalid transfer pair" in p for p in self.row(ledger_after, "S1")["problems"]))

    def test_check_pair_eliminates_ai_fence_oracle_and_rejects_retired_and_misfit_rows(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"oracle-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                secret = base / "secret_txns.csv"
                secret.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "S1,2090-01-01,Checking,USD,-100.00,OUTFLOW,Aster\n"
                    "S2,2090-01-01,Savings,USD,100.00,VALID INFLOW,Aster\n"
                    "S3,2090-01-01,Savings,USD,200.00,DIFF AMOUNT,Aster\n"
                    "S4,2090-01-01,Checking,USD,100.00,SAME ACCOUNT,Aster\n"
                    "S5,2090-01-01,Savings,EUR,100.00,DIFF CURRENCY,Aster\n"
                    "S6,2090-01-12,Savings,USD,100.00,TEN DAYS LATER,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(
                    ws, "accounting", "transactions", secret, table="secret_txns",
                    fences=[PRIV_FENCE[profile]], why="invented fenced txns",
                )
                # Also bind an open CSV with a package-only AI fence (via bind)
                open_csv = base / "bound_open.csv"
                open_csv.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "B1,2090-01-01,Checking,USD,-50.00,OUT,Aster\n"
                    "B2,2090-01-01,Savings,USD,50.00,IN,Aster\n",
                    encoding="utf-8",
                )
                tables.add_table(ws, open_csv, name="bound_open", why="native open table")
                package_tables.bind(ws, "accounting", "transactions", "bound_open", why="package financial fence")

                # Probe all 5 oracle attributes + valid pair + nonexistent row under assistant mode
                probes = [
                    ("secret_txns/S2", "secret_txns/S1"),    # reversed sign
                    ("secret_txns/S1", "secret_txns/S3"),    # unequal amount
                    ("secret_txns/S1", "secret_txns/S4"),    # same account
                    ("secret_txns/S1", "secret_txns/S5"),    # different currency
                    ("secret_txns/S1", "secret_txns/S6"),    # >7 days apart
                    ("secret_txns/S1", "secret_txns/S2"),    # actually valid pair
                    ("secret_txns/NOPE", "secret_txns/S2"),  # nonexistent row
                    ("bound_open/B1", "bound_open/B2"),      # package-only AI fenced
                    ("bound_open/B2", "bound_open/B1"),      # reversed sign on package-only fenced
                ]
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    cli_outputs = set()
                    direct_errors = set()
                    for src, dst in probes:
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                            code = cli.main(["relate", src, "transfer_pair", dst, "--why", "probe", "-w", str(ws.root)])
                        self.assertEqual(code, 2)
                        cli_outputs.add(buf.getvalue().strip())
                        with self.assertRaises(relations.RelationError) as exc:
                            transfer_matching.check_pair(ws, src, dst)
                        direct_errors.add(str(exc.exception))
                    self.assertEqual(len(cli_outputs), 1, f"CLI leaked attributes across probes: {cli_outputs}")
                    self.assertEqual(len(direct_errors), 1, f"check_pair leaked attributes: {direct_errors}")

                # Retired owned row and misfit row must be rejected even in person mode
                misfit_csv = base / "misfit_txns.csv"
                misfit_csv.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "M1,2090-01-01,Checking,USD,-40.00,EXTRA CELL,Aster,OVERFLOW\n"
                    "M2,2090-01-01,Savings,USD,40.00,CLEAN INFLOW,Aster\n"
                    "R1,2090-01-01,Checking,USD,-40.00,TO RETIRE,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", misfit_csv, table="misfit_txns", why="misfit")
                owned.own(ws, "misfit_txns", why="allow retiring R1")
                owned.write(ws, "misfit_txns", "retire", "R1", why="retire R1")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    row_ids = {r["id"] for r in transfer_matching._rows(ws)}
                    self.assertNotIn("misfit_txns/M1", row_ids)
                    self.assertNotIn("misfit_txns/R1", row_ids)
                    for bad in ("misfit_txns/M1", "misfit_txns/R1"):
                        with self.assertRaises(relations.RelationError):
                            transfer_matching.check_pair(ws, bad, "misfit_txns/M2")
                        with self.assertRaises(relations.RelationError):
                            relations.relate(ws, "transfer_pair", bad, "misfit_txns/M2", why="should refuse")


if __name__ == "__main__":
    unittest.main()
