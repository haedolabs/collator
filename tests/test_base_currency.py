"""Exact declared-date base-currency conversion over invented rates."""
from decimal import Decimal, Inexact, Rounded, localcontext
import tempfile
import unittest
from pathlib import Path

from collator import ROOT, base_currency, package_tables, packages, records, sources, statement_ledger, workspace
from _helpers import PROFILES, TempCache


class BaseCurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def test_exact_conversion_no_rate_and_export_boundaries(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / profile
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "U1,2090-05-01,Checking,USD,1.005,OWN,Aster\n"
                    "U2,2090-05-01,Checking,EUR,10.00,CONVERT,Aster\n"
                    "U3,2090-05-02,Checking,EUR,10.00,NO RATE,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented rates")
                rates = base / "rates.csv"
                rates.write_text(
                    "date,from,to,rate,kind,source_place\n"
                    "05/01/2090,EUR,USD,2.3456,official,src-aaaaaaaaaaaa#l1\n"
                    "05/01/2090,EUR,USD,2.0000,statement,src-bbbbbbbbbbbb#l2\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "fx_rates", rates, table="invented_rates", why="invented rates")
                request = {
                    "since": "2090-05-01", "until": "2090-05-31",
                    "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
                }
                result = statement_ledger.ledger(ws, request)
                rows = {row["id"]: row for row in result["rows"]}
                self.assertEqual(rows["invented_ledger/U1"]["base"], {
                    "currency": "USD", "official_rate": "1", "calculated_amount": "1.005",
                    "statement_rate": "1", "statement_amount": "1.005", "rate_delta": "0", "state": "same_currency",
                })
                self.assertEqual(rows["invented_ledger/U2"]["base"], {
                    "currency": "USD", "official_rate": "2.3456", "calculated_amount": "23.46",
                    "statement_rate": None, "statement_amount": None, "rate_delta": None, "state": "converted",
                })
                self.assertEqual(rows["invented_ledger/U3"]["base"], {
                    "currency": "USD", "official_rate": None, "calculated_amount": None,
                    "statement_rate": None, "statement_amount": None, "rate_delta": None, "state": "no_rate",
                })
                closed = statement_ledger.ledger(ws, {**request, "for_export": True})
                self.assertEqual(closed["rows"], [])
                self.assertGreater(closed["coverage"]["withheld"], 0)
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                opened = statement_ledger.ledger(ws, {**request, "for_export": True})
                self.assertEqual(next(row for row in opened["rows"] if row["id"] == "invented_ledger/U2")["base"],
                                 rows["invented_ledger/U2"]["base"])
                for invalid in ({"currency": "USD", "decimal_places": -1, "rounding": "half-up"},
                                {"currency": "USD", "decimal_places": 2, "rounding": "nearest"},
                                {"currency": "USD", "decimal_places": 2}):
                    with self.subTest(invalid=invalid), self.assertRaises(Exception):
                        statement_ledger.ledger(ws, {**request, "base": invalid})

    def test_withheld_rates_and_fenced_source_place_fail_closed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"withheld-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                strict = "privileged" if profile == "court-matter" else "restricted"
                ledger = base / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "U1,2090-05-01,Checking,USD,10.00,OWN,Aster\n"
                    "U2,2090-05-01,Checking,EUR,10.00,CONFLICT RATE,Aster\n"
                    "U3,2090-05-02,Checking,EUR,10.00,FENCED SOURCE RATE,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented")
                fenced_doc = base / "fenced-rate.txt"
                fenced_doc.write_text("Official invented EUR/USD rate 2.5000\n", encoding="utf-8")
                fenced_sid = sources.add_paths(ws, [fenced_doc], fences=[strict]).added[0]["id"]
                rates = base / "rates.csv"
                rates.write_text(
                    "id,date,from,to,rate,kind,source_place\n"
                    "R1,05/01/2090,EUR,USD,1.10,official,src-aaaaaaaaaaaa#l1\n"
                    "R2,05/01/2090,EUR,USD,1.25,official,src-bbbbbbbbbbbb#l1\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "fx_rates", rates, table="conflict_rates", why="invented")
                records.set_fences(ws, "conflict_rates/R2", [strict], why="fence conflicting rate")
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])

                req = {
                    "since": "2090-05-01", "until": "2090-05-31",
                    "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
                }
                person = statement_ledger.ledger(ws, req)
                p_rows = {row["id"]: row for row in person["rows"]}
                self.assertEqual(p_rows["invented_ledger/U2"]["base"]["state"], "no_rate")
                exported = statement_ledger.ledger(ws, {**req, "for_export": True})
                e_rows = {row["id"]: row for row in exported["rows"]}
                self.assertEqual(e_rows["invented_ledger/U1"]["base"]["state"], "same_currency")
                self.assertEqual(e_rows["invented_ledger/U2"]["base"]["state"], "no_rate")
                self.assertGreaterEqual(exported["coverage"]["withheld"], 1)

                # Separate workspace: single official rate whose source_place points into a fenced text file.
                base2 = self.base / f"srcplace-{profile}"
                base2.mkdir()
                ws2 = workspace.init(base2 / "workspace", profile)
                packages.install(ws2, ROOT / "packages/accounting")
                packages.install(ws2, ROOT / "packages/statement-ledger")
                package_tables.import_table(ws2, "accounting", "transactions", ledger, table="invented_ledger", why="invented")
                fenced_sid2 = sources.add_paths(ws2, [fenced_doc], fences=[strict]).added[0]["id"]
                rates2 = base2 / "rates2.csv"
                rates2.write_text(
                    "date,from,to,rate,kind,source_place\n"
                    f"05/02/2090,EUR,USD,2.5000,official,{fenced_sid2}#l1\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws2, "statement-ledger", "fx_rates", rates2, table="src_rates", why="invented")
                workspace.set_fence_policy(ws2.root, "financial", ["local", "ai"])
                p2 = statement_ledger.ledger(ws2, req)
                p2_u3 = next(row for row in p2["rows"] if row["id"] == "invented_ledger/U3")
                self.assertEqual(p2_u3["base"]["state"], "converted")
                self.assertEqual(p2_u3["base"]["calculated_amount"], "25.00")
                e2 = statement_ledger.ledger(ws2, {**req, "for_export": True})
                e2_u3 = next(row for row in e2["rows"] if row["id"] == "invented_ledger/U3")
                self.assertEqual(e2_u3["base"]["state"], "no_rate")
                self.assertGreaterEqual(e2["coverage"]["withheld"], 1)

    def test_ambient_decimal_traps_and_negative_zero_canonicalization(self):
        rates_by_date = {("2090-05-01", "EUR", "USD"): [(Decimal("1.0"), "src-aaaaaaaaaaaa#l1")]}
        for amount, places, rounding, expected in (
            ("-0.001", 2, "half-up", "0.00"),
            ("-0.009", 2, "down", "0.00"),
            ("-0.1", 0, "half-up", "0"),
            ("10.00", 2, "half-up", "10.00"),
        ):
            with self.subTest(amount=amount, places=places, rounding=rounding), localcontext() as ctx:
                ctx.prec = 2
                ctx.traps[Inexact] = True
                ctx.traps[Rounded] = True
                out = base_currency.convert(
                    {"date": "2090-05-01", "currency": "EUR", "amount": amount},
                    {"currency": "USD", "decimal_places": places, "rounding": rounding},
                    rates_by_date,
                )
                self.assertEqual(out["state"], "converted")
                self.assertEqual(out["calculated_amount"], expected)
        with localcontext() as ctx:
            ctx.traps[Inexact] = True
            ctx.traps[Rounded] = True
            same = base_currency.convert(
                {"date": "2090-05-01", "currency": "USD", "amount": "-0.00"},
                {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
                {},
            )
            self.assertEqual(same["state"], "same_currency")
            self.assertEqual(same["calculated_amount"], "0.00")
            self.assertEqual(same["statement_amount"], "0.00")


if __name__ == "__main__":
    unittest.main()
