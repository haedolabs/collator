"""Estate lanes reuse the declared account and currency without running an originals check."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ROOT, estate_statement_coverage, financial_estate, package_tables, packages, sources, tables, workspace
from _helpers import PROFILES, TempCache
from test_statement_register import Fixture


class EstateStatementCoverageTests(unittest.TestCase):
    @staticmethod
    def _inputs(ws):
        class Inputs:
            def source_sha(self, sid):
                return sources.load_meta(ws, sid)["sha256"]

        return Inputs()

    @staticmethod
    def _compare(ws, root, **overrides):
        packages.install(ws, ROOT / "packages/financial-chronology")
        items_path = root / "estate_items.json"
        items_path.write_text(json.dumps([dict(id="I", item="Checking", title="Invented checking", kind="asset")]))
        package_tables.import_table(ws, "financial-chronology", "items", items_path, table="items", why="Invented item")
        workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
        request = dict(start="2090-01-01", end="2090-05-31", before_since="2090-01-01",
                       after_since="2090-05-01", currency="USD", **overrides)
        return financial_estate.compare(ws, request)

    def test_visible_account_periods_gap_and_undeclared_dates(self):
        with tempfile.TemporaryDirectory() as temporary, TempCache():
            for profile in PROFILES:
                with self.subTest(profile=profile):
                    fx = Fixture(Path(temporary), profile, fenced_csv=True)
                    inputs = self._inputs(fx.ws)
                    request = {"start": "2090-01-01", "end": "2090-05-31", "currency": "USD", "for_export": False}
                    with patch("collator.reconciliation.compare", side_effect=AssertionError("unexpected check")):
                        rows = estate_statement_coverage.read(fx.ws, request, [{"item": "Checking"}], inputs)
                    self.assertEqual({"Checking"}, {row["item"] for row in rows})
                    uncovered = [(row["start"], row["end"], row["state"]) for row in rows if row["state"] != "declared"]
                    self.assertEqual([("2090-03-01", "2090-03-31", "missing"),
                                      ("2090-05-01", "2090-05-31", "unknown_coverage")], uncovered)
                    january = next(row for row in rows if row["start"] == "2090-01-01")
                    self.assertIn(fx.sources["checking_jan"], {ref["origin"] for ref in january["origins"]})
                    self.assertIn(fx.inventories["checking"] + "#json:/sources/0", {ref["origin"] for ref in january["origins"]})
                    march = next(row for row in rows if row["state"] == "missing")
                    adjacent = {ref["origin"] for ref in march["origins"]}
                    self.assertIn(fx.sources["checking_feb"], adjacent)
                    self.assertIn(fx.sources["checking_apr"], adjacent)
                    self.assertIn(fx.inventories["checking"] + "#json:/until", adjacent)
                    self.assertTrue(all(ref["source_sha256"] for row in rows for ref in row["origins"]))
                    self.assertEqual([], estate_statement_coverage.read(fx.ws, {**request, "currency": "EUR"}, [{"item": "Checking"}], inputs))
                    day = estate_statement_coverage.read(fx.ws, {**request, "start": "2090-01-17", "end": "2090-01-17"},
                                                        [{"item": "Checking"}], inputs)
                    self.assertEqual([("2090-01-17", "2090-01-17", "2090-01-01", "2090-01-31")],
                                     [(r["start"], r["end"], r["declared_start"], r["declared_end"]) for r in day])
                    september = {**request, "start": "2090-09-01", "end": "2090-09-30"}
                    member = [{"item": "Unregistered"}]
                    self.assertTrue(estate_statement_coverage.read(fx.ws, september, member, inputs))
                    exported = estate_statement_coverage.read(fx.ws, {**september, "for_export": True}, member, inputs)
                    self.assertEqual([(r["item"], r["start"], r["end"], r["state"], r["origins"]) for r in exported],
                                     [("Unregistered", "2090-09-01", "2090-09-30", "withheld", [])])
                    self.assertGreater(exported[0]["withheld"], 0)
                    self.assertNotIn(fx.sources["csv"], json.dumps(exported))
                    self.assertNotIn(fx.inventories["csv"], json.dumps(exported))

    def test_handling_supersession_derived_and_kept_from_match_estate_inputs(self):
        # non-evidence notes fence, superseded original, derived_from ancestor, and export kept_from.
        with tempfile.TemporaryDirectory() as temporary, TempCache():
            base = Path(temporary)
            fx = Fixture(base / "notes", "court-matter")
            sources.set_fences(fx.ws, fx.sources["checking_jan"], add=["notes"], why="Non-evidence note")
            result = self._compare(fx.ws, base / "notes")
            jan = next(r for r in result["statement_coverage"] if r["start"] == "2090-01-01")
            self.assertEqual(jan["state"], "withheld")
            self.assertNotIn(fx.sources["checking_jan"], {ref["source"] for ref in jan["origins"]})

            fx_sup = Fixture(base / "superseded", "court-matter")
            amended = base / "superseded" / "checking-2090-01.txt"
            amended.write_text(amended.read_text(encoding="utf-8") + "\nAmended note\n", encoding="utf-8")
            sources.add_paths(fx_sup.ws, [amended], supersede=True)
            result_sup = self._compare(fx_sup.ws, base / "superseded")
            jan_sup = next(r for r in result_sup["statement_coverage"] if r["start"] == "2090-01-01")
            self.assertEqual(jan_sup["state"], "withheld")
            self.assertNotIn(fx_sup.sources["checking_jan"], {ref["source"] for ref in jan_sup["origins"]})

            fx_aud = Fixture(base / "audience", "court-matter")
            workspace.set_fence_policy(fx_aud.ws.root, "minor", [])
            workspace.set_fence_audiences(fx_aud.ws.root, "minor", [], ["court"])
            fx_aud.ws = workspace.open_workspace(fx_aud.ws.root)
            sources.set_fences(fx_aud.ws, fx_aud.sources["checking_jan"], add=["minor"], why="Keep from court")
            display = self._compare(fx_aud.ws, base / "audience", for_export=False)
            self.assertEqual(next(r for r in display["statement_coverage"] if r["start"] == "2090-01-01")["state"], "declared")
            exported = financial_estate.compare(
                fx_aud.ws, dict(start="2090-01-01", end="2090-05-31", before_since="2090-01-01",
                                after_since="2090-05-01", currency="USD", for_export=True),
            )
            self.assertNotIn(fx_aud.sources["checking_jan"], json.dumps(exported["statement_coverage"]))
            self.assertNotIn(fx_aud.inventories["checking"], json.dumps(exported["statement_coverage"]))
            self.assertTrue(any(r["state"] == "withheld" for r in exported["statement_coverage"]))
            self.assertFalse(any(r["state"] == "missing" for r in exported["statement_coverage"]))

            fx_der = Fixture(base / "derived", "court-matter")
            parent_path = base / "derived" / "note-parent.txt"
            parent_path.write_text("Parent note\n", encoding="utf-8")
            parent_sid = sources.add_paths(fx_der.ws, [parent_path], fences=["notes"]).added[0]["id"]
            child_path = base / "derived" / "checking-2090-03.txt"
            child_path.write_text(fx_der.statement("Checking", "2090-03-15", "10.00", "CHECK-MAR", "190.00", "200.00"), encoding="utf-8")
            with fx_der.ws.writing():
                child_sid = sources._add(fx_der.ws, sources.AddResult(), [], None, path=child_path,
                                         derived_from=parent_sid + "#l1")["id"]
            mar_decl = fx_der.declaration(child_sid, "checking_mar", "Checking", "2090-03-01", "2090-03-31", "10.00")
            mar_inv = fx_der.register("mar-inventory.json", json.dumps(
                fx_der.plan("2090-03-01", "2090-03-31", {"checking_mar": ("Checking", "USD")}, [mar_decl]),
            ))
            result_der = self._compare(fx_der.ws, base / "derived")
            mar = next(r for r in result_der["statement_coverage"] if r["start"] == "2090-03-01")
            self.assertEqual(mar["state"], "withheld")
            self.assertNotIn(child_sid, {ref["source"] for ref in mar["origins"]})
            self.assertIn(mar_inv, {ref["source"] for ref in mar["origins"]})

    def test_withheld_account_registration_inventory_and_invalid_window_prevent_false_missing_gaps(self):
        # withheld account registration, withheld inventory, and invalid_account_window.
        with tempfile.TemporaryDirectory() as temporary, TempCache():
            base = Path(temporary)
            fx = Fixture(base / "closed", "court-matter")
            closed_csv = base / "closed" / "closed-accounts.csv"
            closed_csv.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,01/01/2090,02/28/2090,\n",
                encoding="utf-8",
            )
            tables.add_table(fx.ws, closed_csv, "invented_accounts", fences=["financial"], why="Closed checking")
            package_tables.bind(
                fx.ws, "statement-ledger", "accounts", "invented_accounts",
                fences=["minor"], why="Closed checking fenced for export",
            )
            req = {"start": "2090-01-01", "end": "2090-05-31", "currency": "USD", "for_export": False}
            visible = estate_statement_coverage.read(fx.ws, req, [{"item": "Checking"}], self._inputs(fx.ws))
            self.assertEqual([], [r for r in visible if r["state"] != "declared"])
            exported = estate_statement_coverage.read(fx.ws, {**req, "for_export": True}, [{"item": "Checking"}], self._inputs(fx.ws))
            non_declared = [(r["start"], r["end"], r["state"]) for r in exported if r["state"] != "declared"]
            self.assertEqual([("2090-03-01", "2090-03-31", "withheld"),
                              ("2090-05-01", "2090-05-31", "withheld")], non_declared)
            self.assertTrue(all(r["withheld"] > 0 for r in exported if r["state"] == "withheld"))

            fx_inv = Fixture(base / "inv", "court-matter")
            sources.set_fences(fx_inv.ws, fx_inv.sources["checking_jan"], add=["minor"], why="Export restricted")
            exp_inv = estate_statement_coverage.read(fx_inv.ws, {**req, "for_export": True}, [{"item": "Checking"}], self._inputs(fx_inv.ws))
            self.assertFalse(any(r["state"] == "missing" for r in exp_inv))
            withheld_rows = [r for r in exp_inv if r["state"] == "withheld"]
            self.assertTrue(withheld_rows)
            self.assertTrue(all(r["withheld"] >= 2 for r in withheld_rows))

            fx_bad = Fixture(base / "badwin", "court-matter")
            bad_csv = base / "badwin" / "bad-window.csv"
            bad_csv.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,05/01/2090,02/28/2090,\n",
                encoding="utf-8",
            )
            tables.add_table(fx_bad.ws, bad_csv, "invented_accounts", fences=["financial"], why="Invalid reversed window")
            package_tables.bind(
                fx_bad.ws, "statement-ledger", "accounts", "invented_accounts",
                why="Bind invalid reversed window",
            )
            bad_rows = estate_statement_coverage.read(fx_bad.ws, req, [{"item": "Checking"}], self._inputs(fx_bad.ws))
            self.assertFalse(any(r["state"] == "missing" for r in bad_rows))
            march = next(r for r in bad_rows if r["start"] == "2090-03-01")
            self.assertEqual(march["state"], "unknown_coverage")

    def test_period_series_conflict_keeps_both_inventories_and_split_gaps_cite_adjacent_only(self):
        # second inventory origin under period_series_conflict, and split gap adjacent period provenance.
        with tempfile.TemporaryDirectory() as temporary, TempCache():
            base = Path(temporary)
            fx = Fixture(base, "court-matter")
            alt_decl = fx.declaration(fx.sources["checking_jan"], "checking_alt", "Checking", "2090-01-01", "2090-01-31", "50.00")
            alt_inv = fx.register("zzz-alt-inventory.json", json.dumps(
                fx.plan("2090-01-01", "2090-01-31", {"checking_alt": ("Checking", "USD")}, [alt_decl]),
            ))
            req = {"start": "2090-01-01", "end": "2090-05-31", "currency": "USD", "for_export": False}
            rows = estate_statement_coverage.read(fx.ws, req, [{"item": "Checking"}], self._inputs(fx.ws))
            jan = next(r for r in rows if r["start"] == "2090-01-01")
            jan_origins = {ref["origin"] for ref in jan["origins"]}
            self.assertIn(fx.inventories["checking"] + "#json:/sources/0", jan_origins)
            self.assertIn(alt_inv + "#json:/sources/0", jan_origins)

            # Savings has savings_early (Jan-Feb, ends Feb 28) and savings_late (Apr, starts Apr 1);
            # add an inventory covering Jan 1 - Mar 15 (declaring Jan & Feb) so March splits into
            # Mar 1-15 (missing, touching Feb only) and Mar 16-31 (unknown_coverage, touching Apr only).
            split_decls = [
                fx.declaration(fx.sources["savings_jan"], "sav_split", "Savings", "2090-01-01", "2090-01-31", "50.00"),
                fx.declaration(fx.sources["savings_feb"], "sav_split", "Savings", "2090-02-01", "2090-02-28", "25.00"),
            ]
            fx.register("savings-split.json", json.dumps(
                fx.plan("2090-01-01", "2090-03-15", {"sav_split": ("Savings", "USD")}, split_decls),
            ))
            sav_rows = estate_statement_coverage.read(fx.ws, req, [{"item": "Savings"}], self._inputs(fx.ws))
            first_seg = next(r for r in sav_rows if r["start"] == "2090-03-01" and r["end"] == "2090-03-15")
            second_seg = next(r for r in sav_rows if r["start"] == "2090-03-16" and r["end"] == "2090-03-31")
            self.assertEqual((first_seg["state"], second_seg["state"]), ("missing", "unknown_coverage"))
            first_sources = {ref["source"] for ref in first_seg["origins"]}
            second_sources = {ref["source"] for ref in second_seg["origins"]}
            self.assertIn(fx.sources["savings_feb"], first_sources)
            self.assertNotIn(fx.sources["savings_apr"], first_sources)
            self.assertIn(fx.sources["savings_apr"], second_sources)
            self.assertNotIn(fx.sources["savings_feb"], second_sources)
