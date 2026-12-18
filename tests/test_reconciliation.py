"""The amount used for analysis must agree with independent, immutable inputs in both directions."""
import contextlib
import csv
import decimal
import hashlib
import io
import itertools
import json
import os
import random
import sys
import tempfile
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from collator import ROOT, cli, mcp, owned, package_reports, packages, package_tables, records, relations, sources, store
from collator import original_search, reconciliation, source_documents, statement_rows, tables, textfmt, trace, workspace
from _helpers import PROFILES, TempCache, make_pdf


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(TempCache())

    def text(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
        return path

    def register(self, ws, name, text, **options):
        taken = sources.add_paths(ws, [self.text(name, text)], **options)
        return (taken.added + taken.already)[0]["id"]

    def setup_report(self, profile, rows):
        ws = workspace.init(self.root / profile, profile)
        packages.install(ws, ROOT / "packages/accounting")
        path = self.root / "compiled.csv"
        with path.open("w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["id", "date", "account", "currency", "amount", "kind", "affidavit_line", "source", "locator"])
            writer.writerows(rows)
        package_tables.import_table(ws, "accounting", "transactions", path, table="book", why="example working ledger")
        return ws

    def inventory(self, ws, inputs, **overrides):
        plan = {"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"}, "dataset": "transactions",
                "report": "affidavit", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"sample": {"account": "Sample", "currency": "USD"}}, "sources": inputs}
        return self.register(ws, "comparison.json", json.dumps({**plan, **overrides}))

    def source(self, sid, **changes):
        return {"source": sid, "series": "sample", "since": "2090-04-01", "until": "2090-04-30",
                "map": {"date": "Day", "amount": "Posted", "affidavit_line": "Line"},
                "set": {"account": "Sample", "currency": "USD"}, **changes}

    def report(self, ws, inventory=None, **options):
        return package_reports.query(ws, "accounting", "transactions", "affidavit", originals=inventory, **options)

    def test_preserve_old_new_and_owned_references_without_claiming_a_quote(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                sid = self.register(ws, "bulbs.txt", "A sample.\nSix violet bulbs.")
                path = self.text("readings.csv", "id,source,locator,value\nA,bulbs.txt,l2,7\n")
                tables.add_table(ws, path, why="take in readings")
                # Replay an old-format import without rewriting its original or change log.
                append = records._append

                def legacy(w, e):
                    e.pop("references", None)
                    return append(w, e)

                with patch("collator.records._append", legacy):
                    tables.add_table(ws, path, name="earlier", why="older intake")
                before = ws.records_log.read_bytes()
                store.drop(ws)
                for name in ("earlier", "readings"):
                    row = store.get_record(ws, name + "/A")
                    self.assertEqual((row["evidence"], row["status"]), ([], "recorded"))
                    t = trace.trace(ws, name + "/A")
                    self.assertEqual(t["references"][0]["at"], sid + "#l2")
                    self.assertEqual(t["references"][0]["status"], "located")
                    self.assertIn(sid + "#l2", t["made_from"])
                    self.assertIn(("references", sid + "#l2"), {(x["type"], x["other"]) for x in t["related"]})
                self.assertEqual(ws.records_log.read_bytes(), before)
                owned.own(ws, "readings", why="keep corrections")
                owned.write(ws, "readings", "set", "A", {"locator": "l1-9"}, why="check a truncated range")
                self.assertEqual(trace.trace(ws, "readings/A")["references"][0]["status"], "unreadable-place")
                owned.write(ws, "readings", "set", "A", {"locator": "l1"}, why="corrected citation")
                self.assertEqual(store.get_record(ws, "readings/A")["references"][0]["at"], sid + "#l1")
                other = self.register(ws, "other/bulbs.txt", "Another reading.", fences=["health"])
                self.assertTrue(records.kept_out(ws, store.get_record(ws, "readings/A"), "ai"))
                owned.write(ws, "readings", "set", "A", {"value": "8"}, why="re-read")
                row = store.get_record(ws, "readings/A")
                self.assertEqual(row["references"][0]["status"], "ambiguous")
                self.assertEqual(set(row["references"][0]["sources"]), {other, sid})
                self.assertTrue(records.kept_out(ws, row, "ai"))
                self.assertFalse(relations.neighbors(ws, "readings/A", types=["references"]))

    def test_bidirectional_exact_report_filters_exclusions_and_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                original = self.text("export.csv", "Day,Posted,Line,Kind\n2090-04-03,-10.41,Books,expense\n"
                                     "2090-04-04,7.72,,transfer\n")
                ws = self.setup_report(profile, [
                    ["A", "04/03/2090", "Sample", "USD", "-10.41", "expense", "Books", "export.csv", "row:1"],
                    ["B", "2090-04-04", "Sample", "USD", "7.72", "transfer", "", "export.csv", "row:2"]])
                sid = sources.add_paths(ws, [original]).added[0]["id"]
                # A later intake resolves the earlier declaration without touching the table or its history.
                self.assertEqual(store.get_record(ws, "book/A")["references"][0]["at"], sid + "#row:1")
                spec = self.source(sid)
                spec["map"]["kind"] = "Kind"
                inventory = self.inventory(ws, [spec])
                out = self.report(ws, inventory)
                self.assertEqual(out["reconciliation"]["status"], "matched", out)
                self.assertEqual(out["reconciliation"]["not_in_groups"][0]["reason"], "report exclusion")
                group, = out["groups"]
                self.assertEqual((group["net"], group["rows"][0]["original"]), ("-10.41", {"at": sid + "#row:1", "columns": ["Posted"]}))
                self.assertEqual(self.report(ws)["groups"], [])
                self.assertEqual(self.report(ws, ledger_only=True)["reconciliation"]["status"], "ledger-only")
                for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
                    closed = self.report(ws, inventory, **options)
                    self.assertEqual(closed["groups"], [])
                    self.assertNotIn(sid, json.dumps(closed))
                m = json.loads(mcp.call(ws, "package_report", {"package": "accounting", "dataset": "transactions",
                                                               "report": "affidavit"}))
                self.assertEqual(m["reconciliation"]["status"], "blocked")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["package", "report", "accounting", "transactions", "affidavit",
                                               "-w", str(ws.root), "--json"]), 1)
                owned.own(ws, "book", why="correct working data")
                owned.write(ws, "book", "set", "A", {"amount": "-10.40"}, why="simulate a one-cent error")
                bad = self.report(ws, inventory, where=["kind=transfer"])
                self.assertEqual(bad["groups"], [])
                self.assertEqual((len(bad["reconciliation"]["discrepancies"]), len(bad["reconciliation"]["missing"])), (1, 1))

    def test_original_amount_sign_is_declared(self):
        original = self.text("opposite.csv", "Day,Posted,Line,Kind\n2090-04-03,10.41,Books,expense\n"
                             "2090-04-04,-7.72,,transfer\n")
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "-10.41", "expense", "Books", "opposite.csv", "row:1"],
            ["B", "2090-04-04", "Sample", "USD", "7.72", "transfer", "", "opposite.csv", "row:2"]])
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        spec = self.source(sid)
        spec["map"]["kind"] = "Kind"
        spec["amount_sign"] = -1
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        group, = out["groups"]
        self.assertEqual((group["net"], group["rows"][0]["original"]), ("-10.41", {"at": sid + "#row:1", "columns": ["Posted"]}))
        spec["amount_sign"] = 0
        bad = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(bad["reconciliation"]["status"], "blocked")
        self.assertIn("amount_sign must be 1 or -1", bad["reconciliation"]["problems"][0])

    def test_mixed_original_selects_only_the_declared_card_rows(self):
        original = self.text("mixed.csv", "Day,Posted,Line,Card #\n"
                                        "2090-04-03,10.41,Books,-56008\n"
                                        "2090-04-04,7.72,Books,-52015\n")
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "-10.41", "", "Books", "mixed.csv", "row:1"]])
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        spec = self.source(sid, amount_sign=-1, select={"Card #": "-56008"})
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], "-10.41")
        spec["select"]["Card #"] = "-52015"
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["status"], "blocked")
        del spec["select"]
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["status"], "blocked")

    def test_one_mixed_original_can_supply_two_selected_card_series(self):
        original = self.text("mixed-two.csv", "Day,Posted,Line,Card #\n"
                                            "2090-04-03,10.41,Books,-56008\n"
                                            "2090-04-04,7.72,Books,-52015\n")
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "First card", "USD", "-10.41", "", "Books", "mixed-two.csv", "row:1"],
            ["B", "2090-04-04", "Second card", "USD", "-7.72", "", "Books", "mixed-two.csv", "row:2"]])
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        first = self.source(sid, series="first", amount_sign=-1, select={"Card #": "-56008"},
                            set={"account": "First card", "currency": "USD"})
        second = self.source(sid, series="second", amount_sign=-1, select={"Card #": "-52015"},
                             set={"account": "Second card", "currency": "USD"})
        coverage = {"first": {"account": "First card", "currency": "USD"},
                    "second": {"account": "Second card", "currency": "USD"}}
        out = self.report(ws, self.inventory(ws, [first, second], coverage=coverage))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual([(group["count"], group["net"]) for group in out["groups"]], [(2, "-18.13")])

    def test_opposite_sign_statement_controls_stay_in_the_original_convention(self):
        sid = self.register(ws := workspace.init(self.root / "research-archive", "research-archive"), "opposite.txt",
                            "Opening: 5.00\n2090-04-03 10.41 Books\n2090-04-04 -7.72 Transfer\n"
                            "Increases: 10.41\nDecreases: 7.72\nClosing: 7.69\nIncreases: 10.41\n")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text("working.csv", "id,date,account,currency,amount,kind,affidavit_line,source,locator\n"
                                          "A,2090-04-03,Sample,USD,-10.41,,Books,opposite.txt,l2\n"
                                          "B,2090-04-04,Sample,USD,7.72,,Transfer,opposite.txt,l3\n")
        package_tables.import_table(ws, "accounting", "transactions", working, table="book", why="example")
        layout = {"entry": r"(?P<Day>[\d-]+) (?P<Posted>[-.\d]+) (?P<Line>\w+)",
                  "ignore": [], "controls": {k: prefix + r": (?P<value>[.\d]+)" for k, prefix in
                                             (("increases", "Increases"), ("decreases", "Decreases"),
                                              ("opening", "Opening"), ("closing", "Closing"))}}
        spec = self.source(sid, layout=layout, amount_sign=-1)
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], "-10.41")
        self.assertEqual(out["reconciliation"]["statement_places"][0]["control_copies"]["increases"],
                         [sid + "#l7"])
        controls = out["reconciliation"]["statement_places"][0]["control_checks"]
        self.assertEqual(controls["increases"],
                         {"printed": "10.41", "computed": "10.41", "difference": "0.00", "places": [sid + "#l4", sid + "#l7"]})
        self.assertEqual(controls["decreases"],
                         {"printed": "7.72", "computed": "7.72", "difference": "0.00", "places": [sid + "#l5"]})
        self.assertEqual(controls["closing"]["computed"], "7.69")
        conflict = self.register(ws, "conflict.txt",
                                 "Opening: 5.00\n2090-04-03 10.41 Books\n2090-04-04 -7.72 Transfer\n"
                                 "Increases: 10.41\nDecreases: 7.72\nClosing: 7.69\nIncreases: 10.40\n")
        spec["source"] = conflict
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["status"], "blocked")

    def test_preceding_entries_and_two_digit_period_years_are_explicit(self):
        sid = self.register(ws := workspace.init(self.root / "research-archive", "research-archive"), "boundary.txt",
                            "Period: 04/01/90 - 04/30/90\n03/31 10.00 Books\n04/01 2.00 Books\n"
                            "Increases: 12.00\nDecreases: 0.00\nOpening: 0.00\nClosing: 12.00\n")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text("working.csv", "id,date,account,currency,amount,kind,affidavit_line,source,locator\n"
                                          "A,2090-04-01,Sample,USD,-2.00,,Books,boundary.txt,l3\n")
        package_tables.import_table(ws, "accounting", "transactions", working, table="book", why="example")
        layout = {"period": r"Period: (?P<since>\d{2}/\d{2}/\d{2}) - (?P<until>\d{2}/\d{2}/\d{2})",
                  "period_century": 2000, "entry": r"(?P<Day>\d{2}/\d{2}) (?P<Posted>[-.\d]+) (?P<Line>\w+)",
                  "ignore": [], "controls": {k: prefix + r": (?P<value>[.\d]+)" for k, prefix in
                                             (("increases", "Increases"), ("decreases", "Decreases"),
                                              ("opening", "Opening"), ("closing", "Closing"))}}
        spec = self.source(sid, layout=layout, amount_sign=-1, allow_preceding_entries=True)
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], "-2.00")
        self.assertEqual(statement_rows.period_day("03/31", "2090-04-01", "2090-04-30", allow_preceding=True),
                         "2090-03-31")
        spec["allow_preceding_entries"] = False
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["status"], "blocked")
        spec["allow_preceding_entries"] = True
        del spec["layout"]["period_century"]
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["status"], "blocked")

    def test_continuations_and_net_control_groups(self):
        sid = self.register(ws := workspace.init(self.root / "research-archive", "research-archive"), "continuation.txt",
                            "Apr 1 — Apr 30, 2090\n03/31/2090 FIRST 1% $0.50\nDETAILS\n$50.00\n"
                            "04/01/2090 SECOND 1% $0.25 $25.00\nPayments: -50.00\nCharges:\n$25.00\n"
                            "Increases: 75.00\nDecreases: 0.00\nOpening:\n0.00\nClosing: 75.00\nPayments: -50.00\n")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text("working.csv", "id,date,account,currency,amount,kind,description,affidavit_line,source,locator\n"
                                          "A,2090-04-01,Sample,USD,-25.00,,SECOND,,continuation.txt,l5\n")
        package_tables.import_table(ws, "accounting", "transactions", working, table="book", why="example")
        layout = {"period": r"(?P<since>[A-Za-z]+ \d{1,2}) — (?P<until>[A-Za-z]+ \d{1,2}, \d{4})",
                  "period_month_names": True,
                  "entry": r"(?P<Day>\d{2}/\d{2}/\d{4}) (?P<description>\w+)(?: \d+% \$[\d.]+)?(?: \$(?P<amount>[\d.]+))?",
                  "continuation": [r"(?P<description>DETAILS)", r"(?P<amount>\$[\d.]+)"], "ignore": [],
                  "control_continuation": [r"(?P<value>\$[-.\d]+)", r"(?P<value>[-.\d]+)"],
                  "controls": {k: prefix + r": (?P<value>[-.\d]+)" for k, prefix in
                               (("increases", "Increases"), ("decreases", "Decreases"),
                                ("opening", "Opening"), ("closing", "Closing"))},
                  "net_controls": [
                      {"name": "payments", "entries": r".*FIRST.*", "control": r"Payments: (?P<value>[-.\d]+)", "control_sign": -1},
                      {"name": "charges", "entries": r".*SECOND.*", "control": r"Charges:(?: (?P<value>[-.\d]+))?"}]}
        layout["controls"]["opening"] = r"Opening:(?: (?P<value>[-.\d]+))?"
        spec = self.source(sid, layout=layout, amount_sign=-1, allow_preceding_entries=True,
                           map={"date": "Day", "amount": "amount", "description": "description"})
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], "-25.00")
        places = out["reconciliation"]["statement_places"][0]
        self.assertEqual(places["net_controls"],
                         {"payments": [sid + "#l6", sid + "#l14"], "charges": [sid + "#l7-8"]})
        self.assertEqual(places["controls"]["opening"], sid + "#l11-12")
        self.assertEqual(places["control_checks"]["opening"],
                         {"printed": "0.00", "places": [sid + "#l11-12"]})
        self.assertEqual(places["control_checks"]["closing"],
                         {"printed": "75.00", "computed": "75.00", "difference": "0.00", "places": [sid + "#l13"]})
        self.assertEqual(places["net_control_checks"]["payments"],
                         {"printed": "-50.00", "computed": "-50.00", "difference": "0.00",
                          "places": [sid + "#l6", sid + "#l14"]})
        self.assertEqual(places["net_control_checks"]["charges"],
                         {"printed": "25.00", "computed": "25.00", "difference": "0.00", "places": [sid + "#l7-8"]})
        meta = sources.load_meta(ws, sid)
        path = next((ws.sources_dir / sid).glob("original*"))
        entries, _, _, _ = reconciliation._document_entries(meta, layout, reconciliation.native_blocks(ws, meta, path),
                                                            ("2090-04-01", "2090-04-30"), "mdy")
        self.assertEqual(entries[0][0], sid + "#l2-4")
        self.assertEqual(entries[0][1]["description"], "FIRST DETAILS")

        # A pending label gives its declared value role precedence over an ordinary amount-shaped ignore.
        ignored_values = {**layout, "ignore": [r"\$[-.\d]+", r"[-.\d]+"]}
        ignored_out = self.report(ws, self.inventory(ws, [{**spec, "layout": ignored_values}]))
        self.assertEqual(ignored_out["reconciliation"]["status"], "matched", ignored_out)
        ignored_places = ignored_out["reconciliation"]["statement_places"][0]
        self.assertEqual(ignored_places["controls"]["opening"], sid + "#l11-12")
        self.assertEqual(ignored_places["net_controls"]["charges"], [sid + "#l7-8"])
        pending_metadata = {**layout, "line_groups": {
            "metadata_continuation": [r"(?P<reward>\$[-.\d]+)", r"(?P<reward>[-.\d]+)"],
            "additional_postings": [{"name": "adjustment", "entry": r"(?P<description>Adjustment)",
                                     "continuation": [r"(?P<amount>\$[-.\d]+)", r"(?P<amount>[-.\d]+)"]}]}}
        pending_out = self.report(ws, self.inventory(ws, [{**spec, "layout": pending_metadata}]))
        self.assertEqual(pending_out["reconciliation"]["status"], "matched", pending_out)
        self.assertEqual(pending_out["reconciliation"]["statement_places"][0]["net_controls"]["charges"], [sid + "#l7-8"])

        # The pending context does not consume a real posting even when metadata and value patterns also match it.
        conflicting_value = {**layout, "control_continuation": [r"(?P<value>.+)"],
                             "line_groups": {"metadata_continuation": [r"(?P<reward>.+)"]}}
        conflict_blocks = [textfmt.Block("doc", "", ["Apr 1 — Apr 30, 2090", "Charges:",
                                                     "04/01/2090 SECOND 1% $0.25 $25.00"])]
        with self.assertRaisesRegex(reconciliation.CollatorError, "control continuation has another role"):
            reconciliation._document_entries(meta, conflicting_value, conflict_blocks,
                                             ("2090-04-01", "2090-04-30"), "mdy")

    def test_native_line_groups_keep_same_place_postings_independent(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "10.00", "", "Return", "dual.txt", "l1-2"],
            ["B", "2090-04-03", "Sample", "USD", "0.25", "", "Reward", "dual.txt", "l1"]])
        sid = self.register(ws, "dual.txt", "2090-04-03 Return 10.00 Reward 0.25\nReward rate: 2.5%\n"
                                           "Increases: 10.25\nDecreases: 0.00\nOpening: 0.00\nClosing: 10.25\nIncreases: 10.25\nCount: 2\n")
        layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return) (?P<Posted>[\d.]+) Reward [\d.]+",
                  "line_groups": {
                      "metadata_continuation": [r"Reward rate: (?P<rate>[\d.]+%)"],
                      "additional_postings": [{
                          "name": "reward", "inherits": ["Day"],
                          "entry": r"\d{4}-\d{2}-\d{2} Return [\d.]+ (?P<Line>Reward) (?P<Posted>[\d.]+)"}]},
                  "ignore": [], "controls": {k: prefix + r": (?P<value>[-.\d]+)" for k, prefix in
                                             (("increases", "Increases"), ("decreases", "Decreases"),
                                              ("opening", "Opening"), ("closing", "Closing"), ("count", "Count"))}}
        out = self.report(ws, self.inventory(ws, [self.source(sid, layout=layout)]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        rows = {row["id"]: row for group in out["groups"] for row in group["rows"]}
        self.assertEqual({row["id"]: row["original"]["at"] for row in rows.values()},
                         {"book/A": sid + "#l1-2", "book/B": sid + "#l1"})
        self.assertEqual({row["id"]: row["value"] for row in rows.values()}, {"book/A": "10.00", "book/B": "0.25"})
        self.assertEqual(out["reconciliation"]["statement_places"][0]["control_copies"]["increases"], [sid + "#l7"])
        self.assertEqual(out["reconciliation"]["statement_places"][0]["control_checks"]["count"],
                         {"printed": "2", "computed": "2", "difference": "0", "places": [sid + "#l8"]})
        meta = sources.load_meta(ws, sid)
        path = next((ws.sources_dir / sid).glob("original*"))
        blocks = reconciliation.native_blocks(ws, meta, path)
        entries, _, _, _ = reconciliation._document_entries(meta, layout, blocks, ("2090-04-01", "2090-04-30"), "iso")
        self.assertEqual([(at, raw["Posted"], raw["Line"]) for at, raw in entries],
                         [(sid + "#l1-2", "10.00", "Return"), (sid + "#l1", "0.25", "Reward")])
        self.assertEqual(entries[0][1]["rate"], "2.5%")

        # One missing or repeated row cannot be hidden by the shared public locator.
        owned.own(ws, "book", why="exercise same-place claim counts")
        owned.write(ws, "book", "add", "C", {"date": "2090-04-03", "account": "Sample", "currency": "USD",
                                              "amount": "10.00", "affidavit_line": "Return", "source": "dual.txt", "locator": "l1-2"},
                    why="duplicate one posting")
        repeated = self.report(ws, self.inventory(ws, [self.source(sid, layout=layout)]))["reconciliation"]
        self.assertEqual(repeated["status"], "blocked")
        self.assertTrue(any("used more than once" in row["reason"] for row in repeated["discrepancies"]))
        owned.write(ws, "book", "retire", "C", {}, why="remove the duplicate")
        owned.write(ws, "book", "retire", "B", {}, why="omit the additional posting")
        short = self.report(ws, self.inventory(ws, [self.source(sid, layout=layout)]))["reconciliation"]
        self.assertEqual([(row["at"], row["value"]) for row in short["missing"]], [(sid + "#l1", "0.25")])

        # A metadata conflict and a missing additional amount fail closed.
        conflict = {**layout, "line_groups": {**layout["line_groups"],
                    "metadata_continuation": [r"Reward rate: (?P<Line>.+)"]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting metadata"):
            reconciliation._document_entries(meta, conflict, blocks, ("2090-04-01", "2090-04-30"), "iso")
        mapped_amount = {**layout, "line_groups": {**layout["line_groups"],
                         "metadata_continuation": [r"Reward rate: (?P<Posted>.+)"]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "cannot capture a posting amount"):
            reconciliation._document_entries(meta, mapped_amount, blocks, ("2090-04-01", "2090-04-30"), "iso", {"Posted"})
        missing = {"entry": layout["entry"], "ignore": [], "controls": layout["controls"],
                   "line_groups": {"additional_postings": [{"name": "reward", "inherits": ["Day"],
                                   "entry": r"\d{4}-\d{2}-\d{2} Return [\d.]+ (?P<Line>Reward) [\d.]+"}]}}
        missing["line_groups"]["metadata_continuation"] = layout["line_groups"]["metadata_continuation"]
        absent = self.report(ws, self.inventory(ws, [self.source(sid, layout=missing)]))["reconciliation"]
        self.assertEqual(absent["status"], "blocked")
        self.assertIn("capture is missing", absent["problems"][0])

        # A blocked balance check still exposes exact display values and every printed control occurrence.
        mismatch_sid = self.register(ws, "control-mismatch.txt",
                                     "2090-04-03 Return 10.00 Reward 0.25\nReward rate: 2.5%\n"
                                     "Increases: 10.25\nDecreases: 0.00\nOpening: 0.00\nClosing: 10.24\nIncreases: 10.25\nCount: 2\n")
        mismatch = self.report(ws, self.inventory(ws, [self.source(mismatch_sid, layout=layout)]))["reconciliation"]
        self.assertEqual(mismatch["status"], "blocked")
        self.assertIn("Opening balance plus signed entries", mismatch["failed_sources"][0]["reason"])
        shown = mismatch["statement_places"][0]
        self.assertEqual(shown["control_checks"]["closing"],
                         {"printed": "10.24", "computed": "10.25", "difference": "0.01", "places": [mismatch_sid + "#l6"]})
        self.assertEqual(shown["control_checks"]["increases"]["places"], [mismatch_sid + "#l3", mismatch_sid + "#l7"])
        self.assertNotIn("computed", shown["control_checks"]["opening"])

    def test_native_line_groups_wrap_postings_and_check_net_controls(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-04", "Sample", "USD", "20.00", "", "Return", "wrapped.txt", "l1-2"],
            ["B", "2090-04-04", "Sample", "USD", "0.40", "", "Adjustment", "wrapped.txt", "l1-5"]])
        sid = self.register(ws, "wrapped.txt", "2090-04-04 Return\nDetails 20.00\nAdjustment\nValue 0.40\n"
                                              "Adjustment note: 0.4 percent\nIncreases: 20.40\nDecreases: 0.00\n"
                                              "Opening: 0.00\nClosing: 20.40\n")
        layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return)",
                  "continuation": [r"Details (?P<amount>[\d.]+)"],
                  "line_groups": {"additional_postings": [{
                      "name": "adjustment", "inherits": ["Day"],
                      "entry": r"(?P<Line>Adjustment)", "continuation": [r"Value (?P<amount>[\d.]+)"],
                      "metadata_continuation": [r"Adjustment note: (?P<note>.+)"]}]},
                  "ignore": [], "controls": {k: prefix + r": (?P<value>[-.\d]+)" for k, prefix in
                                             (("increases", "Increases"), ("decreases", "Decreases"),
                                              ("opening", "Opening"), ("closing", "Closing"))}}
        mapping = {"date": "Day", "amount": "amount", "affidavit_line": "Line"}
        out = self.report(ws, self.inventory(ws, [self.source(sid, layout=layout, map=mapping)]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        originals = {row["id"]: row["original"] for group in out["groups"] for row in group["rows"]}
        self.assertEqual({key: value["at"] for key, value in originals.items()},
                         {"book/A": sid + "#l1-2", "book/B": sid + "#l1-5"})
        meta = sources.load_meta(ws, sid)
        path = next((ws.sources_dir / sid).glob("original*"))
        blocks = reconciliation.native_blocks(ws, meta, path)
        entries, _, _, _ = reconciliation._document_entries(meta, layout, blocks, ("2090-04-01", "2090-04-30"), "iso")
        self.assertEqual([(at, raw["amount"], raw["Day"]) for at, raw in entries],
                         [(sid + "#l1-2", "20.00", "2090-04-04"),
                          (sid + "#l1-5", "0.40", "2090-04-04")])
        self.assertEqual(entries[1][1]["note"], "0.4 percent")

        # Both contributions belong once to the primary entry's disjoint net-control group.
        net = {"entry": layout["entry"], "continuation": layout["continuation"], "line_groups": layout["line_groups"],
               "ignore": [], "controls": {}, "net_controls": [{"name": "activity", "entries": r".*Return.*",
                                                               "control": r"Net activity: (?P<value>[-.\d]+)"}]}
        net_ws = workspace.init(self.root / "net-study", "research-archive")
        packages.install(net_ws, ROOT / "packages/accounting")
        net_working = self.text("net-working.csv", "id,date,account,currency,amount,kind,affidavit_line,source,locator\n"
                                                   "A,2090-04-04,Sample,USD,20.00,,Return,net.txt,l1-2\n"
                                                   "B,2090-04-04,Sample,USD,0.40,,Adjustment,net.txt,l1-5\n")
        package_tables.import_table(net_ws, "accounting", "transactions", net_working, table="book", why="example working ledger")
        net_sid = self.register(net_ws, "net.txt", "2090-04-04 Return\nDetails 20.00\nAdjustment\nValue 0.40\n"
                                                  "Adjustment note: 0.4 percent\nNet activity: 20.40\nNet activity: 20.40\n")
        net_out = self.report(net_ws, self.inventory(net_ws, [self.source(net_sid, layout=net, map=mapping)]))
        self.assertEqual(net_out["reconciliation"]["status"], "matched", net_out)
        self.assertEqual(net_out["reconciliation"]["statement_places"][0]["net_controls"]["activity"],
                         [net_sid + "#l6", net_sid + "#l7"])
        self.assertEqual(net_out["reconciliation"]["statement_places"][0]["net_control_checks"]["activity"],
                         {"printed": "20.40", "computed": "20.40", "difference": "0.00",
                          "places": [net_sid + "#l6", net_sid + "#l7"]})
        net_mismatch_sid = self.register(net_ws, "net-mismatch.txt",
                                         "2090-04-04 Return\nDetails 20.00\nAdjustment\nValue 0.40\n"
                                         "Adjustment note: 0.4 percent\nNet activity: 20.41\nNet activity: 20.41\n")
        net_mismatch = self.report(net_ws, self.inventory(net_ws, [self.source(net_mismatch_sid, layout=net, map=mapping)]))["reconciliation"]
        self.assertEqual(net_mismatch["status"], "blocked")
        self.assertEqual(net_mismatch["statement_places"][0]["net_control_checks"]["activity"],
                         {"printed": "20.41", "computed": "20.40", "difference": "-0.01",
                          "places": [net_mismatch_sid + "#l6", net_mismatch_sid + "#l7"]})

        # New amount continuations reject a conflict; an old layout retains its established replacement rule.
        amount_conflict = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return) (?P<amount>[\d.]+) Reward [\d.]+",
                           "continuation": [r"Reward rate: (?P<amount>[\d.]+)%"], "ignore": [], "controls": layout["controls"]}
        grouped = {**amount_conflict, "line_groups": {"metadata_continuation": [r"Unused: (?P<note>.+)"]}}
        dual_meta = sources.load_meta(ws, self.register(ws, "amount.txt", "2090-04-03 Return 10.00 Reward 0.25\nReward rate: 2.5%\n"
                                                                 "Increases: 10.25\nDecreases: 0.00\nOpening: 0.00\nClosing: 10.25\n"))
        dual_path = next((ws.sources_dir / dual_meta["id"]).glob("original*"))
        dual_blocks = reconciliation.native_blocks(ws, dual_meta, dual_path)
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting amount continuation"):
            reconciliation._document_entries(dual_meta, grouped, dual_blocks, ("2090-04-01", "2090-04-30"), "iso")
        legacy, _, _, _ = reconciliation._document_entries(dual_meta, amount_conflict, dual_blocks,
                                                           ("2090-04-01", "2090-04-30"), "iso")
        self.assertEqual(legacy[0][1]["amount"], "2.5")

        # Amount-shaped lines resolve by declared role and actual amount presence, never by choosing a value.
        overlapping = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return)(?: (?P<amount>[\d.]+))?(?: Adjustment(?: [\d.]+)?)?",
                       "continuation": [r"(?P<amount>[\d.]+)", r"(?P<amount>[\d.]+) Adjustment"],
                       "line_groups": {"metadata_continuation": [r"(?P<reward>[\d.]+)"],
                                       "additional_postings": [{
                                           "name": "adjustment", "inherits": ["Day"],
                                           "entry": r"(?:\d{4}-\d{2}-\d{2} Return(?: [\d.]+)?|[\d.]+) (?P<Line>Adjustment)(?: (?P<amount>[\d.]+))?",
                                           "continuation": [r"(?P<amount>[\d.]+)"]}]},
                       "ignore": [], "controls": layout["controls"]}

        def parse_group(text, grammar=overlapping):
            native = text + "\nIncreases: 0.00\nDecreases: 0.00\nOpening: 0.00\nClosing: 0.00\n"
            blocks = [textfmt.Block("doc", "", native.splitlines())]
            entries, _, _, _ = reconciliation._document_entries({"id": "src-000000000000"}, grammar, blocks,
                                                                   ("2090-04-01", "2090-04-30"), "iso", {"amount"})
            return entries

        # A same-line dual entry leaves the additional amount missing; the next amount belongs to it.
        entries = parse_group("2090-04-05 Return 30.00 Adjustment\n0.60")
        self.assertEqual([(at, raw["amount"], raw["Day"]) for at, raw in entries],
                         [("src-000000000000#l1", "30.00", "2090-04-05"),
                          ("src-000000000000#l1-2", "0.60", "2090-04-05")])
        self.assertNotIn("reward", entries[0][1])

        # One line completes the primary and starts the additional posting; the next completes the additional amount.
        entries = parse_group("2090-04-06 Return\n40.00 Adjustment\n0.80")
        self.assertEqual([(at, raw["amount"], raw["Line"]) for at, raw in entries],
                         [("src-000000000000#l1-2", "40.00", "Return"),
                          ("src-000000000000#l1-3", "0.80", "Adjustment")])

        # With no additional posting, the same amount-only line completes the primary.
        entries = parse_group("2090-04-07 Return\n0.50")
        self.assertEqual([(at, raw["amount"]) for at, raw in entries], [("src-000000000000#l1-2", "0.50")])
        self.assertNotIn("reward", entries[0][1])

        # Once the primary has an amount, an amount-shaped metadata line cannot replace it.
        entries = parse_group("2090-04-08 Return 12.00\n0.34")
        self.assertEqual([(at, raw["amount"], raw["reward"]) for at, raw in entries],
                         [("src-000000000000#l1-2", "12.00", "0.34")])

        # Two missing amounts remain ambiguous, and no existing amount can be replaced in either single or dual actions.
        with self.assertRaisesRegex(reconciliation.CollatorError, "ambiguous between postings"):
            parse_group("2090-04-09 Return Adjustment\n0.60")
        without_metadata = {**overlapping, "line_groups": {"additional_postings": overlapping["line_groups"]["additional_postings"]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting amount continuation"):
            parse_group("2090-04-10 Return 12.00\n0.34", without_metadata)
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting amount continuation"):
            parse_group("2090-04-10 Return 12.00\n13.00 Adjustment", without_metadata)
        additional_conflict = {**without_metadata, "continuation": [r"(?P<amount>[\d.]+) Adjustment"]}
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting amount continuation"):
            parse_group("2090-04-10 Return 12.00 Adjustment 0.25\n0.34", additional_conflict)

        # Standalone metadata requires an explicit ignore; an additional entry is never excused by one.
        standalone = {**overlapping, "line_groups": {
            "metadata_continuation": overlapping["line_groups"]["metadata_continuation"],
            "additional_postings": [{"name": "adjustment", "entry": r"(?P<Line>Adjustment)"}]}}
        ignored = {**standalone, "ignore": [r"[\d.]+", "Adjustment"]}
        self.assertEqual(parse_group("0.55", ignored), [])
        with self.assertRaisesRegex(reconciliation.CollatorError, "no unique role"):
            parse_group("0.55", standalone)
        with self.assertRaisesRegex(reconciliation.CollatorError, "no active primary entry"):
            parse_group("Adjustment", ignored)
        unattached_amount = {**standalone, "line_groups": {
            "metadata_continuation": standalone["line_groups"]["metadata_continuation"],
            "additional_postings": [{"name": "adjustment", "entry": r"(?P<Line>Adjustment)",
                                     "continuation": [r"(?P<amount>[\d.]+)"]}]}}
        # The exact metadata + additional-amount overlap is standalone metadata only with an explicit ignore.
        self.assertEqual(parse_group("0.55", {**unattached_amount, "ignore": [r"[\d.]+"]}), [])
        with self.assertRaisesRegex(reconciliation.CollatorError, "no active primary entry"):
            parse_group("0.55", unattached_amount)
        no_metadata = {**unattached_amount,
                       "line_groups": {"additional_postings": unattached_amount["line_groups"]["additional_postings"]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "no active primary entry"):
            parse_group("0.55", {**no_metadata, "ignore": [r"[\d.]+"]})
        entry_overlap = {**unattached_amount, "line_groups": {
            "metadata_continuation": unattached_amount["line_groups"]["metadata_continuation"],
            "additional_postings": [{"name": "adjustment", "entry": r"(?P<Line>[\d.]+)",
                                     "continuation": [r"(?P<amount>[\d.]+)"]}]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "no active primary entry"):
            parse_group("0.55", {**entry_overlap, "ignore": [r"[\d.]+"]})

        # Discontinuous descriptions compose exact entry captures for both primary and additional postings.
        joined_layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<description>Apple Online Store Cupertino CA) 3% \$3\.87 (?P<description_suffix>TRANSACTION #003b611ec680)",
                         "join_fields": {"description": ["description", "description_suffix"]},
                         "continuation": [r"(?P<amount>[\d.]+)", r"Suffix (?P<description_suffix>.+)"],
                         "line_groups": {"additional_postings": [{
                             "name": "adjustment", "inherits": ["Day"],
                             "entry": r"Adjustment (?P<description>Apple Online Store Cupertino CA) (?P<description_suffix>TRANSACTION #003b611ec680) (?P<amount>[\d.]+)"}]},
                         "ignore": [], "controls": layout["controls"]}
        joined = parse_group("2090-04-04 Apple Online Store Cupertino CA 3% $3.87 TRANSACTION #003b611ec680\n"
                             "129.00\nSuffix TRANSACTION #003b611ec680\n"
                             "Adjustment Apple Online Store Cupertino CA TRANSACTION #003b611ec680 3.87", joined_layout)
        expected_description = "Apple Online Store Cupertino CA TRANSACTION #003b611ec680"
        self.assertEqual([(at, raw["description"], raw["amount"]) for at, raw in joined],
                         [("src-000000000000#l1-3", expected_description, "129.00"),
                          ("src-000000000000#l1-4", expected_description, "3.87")])
        with self.assertRaisesRegex(reconciliation.CollatorError, "continuation conflicts with joined field"):
            parse_group("2090-04-04 Apple Online Store Cupertino CA 3% $3.87 TRANSACTION #003b611ec680\n"
                        "129.00\nSuffix TRANSACTION #different", joined_layout)

        # A join target accepts an ordinary exact-text append; its separate source captures remain repeat-only.
        append_layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<description>PAYPAL) (?P<description_suffix>ONLINE) (?P<amount>[\d.]+)",
                         "join_fields": {"description": ["description", "description_suffix"]},
                         "continuation": [r"Detail (?P<description>.+)", r"Suffix (?P<description_suffix>.+)"],
                         "ignore": [], "controls": layout["controls"]}
        appended = parse_group("2090-04-04 PAYPAL ONLINE 12.00\nDetail 0000000000HKGHKG", append_layout)
        self.assertEqual(appended[0][1]["description"], "PAYPAL ONLINE 0000000000HKGHKG")
        with self.assertRaisesRegex(reconciliation.CollatorError, "continuation conflicts with joined field"):
            parse_group("2090-04-04 PAYPAL ONLINE 12.00\nSuffix DIFFERENT", append_layout)

        # Only explicitly named metadata fields retain successive values, in order and without numeric conversion.
        repeated_layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return) (?P<amount>[\d.]+)",
                           "continuation": [r"(?P<amount>\$[\d.]+)"],
                           "line_groups": {"metadata_continuation": [r"(?P<reward>\$[\d.]+)"],
                                           "metadata_multiple": ["reward"]},
                           "ignore": [], "controls": layout["controls"]}
        repeated = parse_group("2090-04-04 Return 10.00\n$0.11\n$0.22", repeated_layout)
        self.assertEqual([(at, raw["amount"], raw["reward"]) for at, raw in repeated],
                         [("src-000000000000#l1-3", "10.00", "$0.11 $0.22")])
        conflicting_metadata = {**repeated_layout, "line_groups": {
            "metadata_continuation": [r"(?P<note>\$[\d.]+)"], "metadata_multiple": ["reward"]}}
        with self.assertRaisesRegex(reconciliation.CollatorError, "conflicting metadata for note"):
            parse_group("2090-04-04 Return 10.00\n$0.11\n$0.22", conflicting_metadata)

        # Same-line evidence is valid; backward, malformed, and cross-block ranges are not.
        place = "src-000000000000#l2"
        self.assertEqual(reconciliation._line_group_place(place, place), place)
        self.assertEqual(reconciliation._line_group_place(place, "src-000000000000#l3"), "src-000000000000#l2-3")
        for first, last in ((place, "src-000000000000#l1"), (place, "src-000000000000#p1:l3"),
                            ("src-000000000000#p1:l2", "src-000000000000#p2:l3"),
                            ("src-000000000000#l0", place), (place, "src-000000000000#l3-2")):
            with self.assertRaises(reconciliation.CollatorError):
                reconciliation._line_group_place(first, last)

    def test_one_identified_production_precedes_equivalent_unproduced_readings(self):
        register = object.__new__(source_documents.Register)
        register.documents = {
            "native": {"status": "source_document", "issued_identities": [], "edition_states": []},
            "produced": {"status": "source_document", "issued_identities": [["Example", "statement", "0001"]],
                         "edition_states": []},
            "second": {"status": "source_document", "issued_identities": [["Example", "statement", "0002"]],
                       "edition_states": []},
        }
        self.assertEqual(register.produced_original(["native", "produced"]), "produced")
        self.assertIsNone(register.produced_original(["native", "produced", "second"]))
        register.documents["produced"]["superseded_by"] = "newer"
        self.assertIsNone(register.produced_original(["native", "produced"]))

    def test_split_and_nonledger_original_block_partial_totals(self):
        original = self.text("voucher.csv", "Day,Posted,Stock,Delivery\n2090-04-02,-8.25,-6.75,-1.50\n")
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-02", "Sample", "USD", "-6.75", "", "Stock", "voucher.csv", "row:1/col:Stock"],
            ["B", "2090-04-02", "Sample", "USD", "-1.50", "", "Delivery", "voucher.csv", "row:1/col:Delivery"]])
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        split = self.source(sid, map={"date": "Day", "amount": "Posted"},
                            parts=[{"column": k, "set": {"affidavit_line": k}} for k in ("Stock", "Delivery")])
        good = self.report(ws, self.inventory(ws, [split]))
        self.assertEqual(sorted(g["net"] for g in good["groups"]), ["-1.50", "-6.75"], good)
        unbalanced = self.source(sid, map=split["map"], parts=split["parts"][:1])
        self.assertIn("sum exactly", self.report(ws, self.inventory(ws, [unbalanced]))["reconciliation"]["problems"][0])
        # A second original has a contribution the compilation never emitted.
        other = self.register(ws, "advice.csv", "Day,Posted,Line\n2090-04-25,4.21,Allowance\n")
        inputs = [{**split, "until": "2090-04-15"}, self.source(other, since="2090-04-16")]
        missing = self.report(ws, self.inventory(ws, inputs))
        self.assertEqual(missing["groups"], [])
        self.assertEqual(missing["reconciliation"]["missing"], [{"at": other + "#row:1", "columns": ["Posted"], "date": "2090-04-25",
                                                                  "value": "4.21", "unit": "USD"}])
        inputs[1]["use"] = "report-only"
        combined = self.report(ws, self.inventory(ws, inputs))
        check = combined["reconciliation"]
        self.assertEqual((check["status"], check["matched"], check["report_only"]), ("matched", 2, 1))
        addition, = (r for g in combined["groups"] for r in g["rows"] if r["original"].get("use") == "report-only")
        self.assertEqual((addition["value"], addition["id"]), ("4.21", other + "#row:1/col:Posted"))
        inputs[1]["since"] = "2090-04-19"
        self.assertIn("missing or overlaps", self.report(ws, self.inventory(ws, inputs))["reconciliation"]["problems"][0])
        binding = package_tables._bindings(ws, "accounting", "transactions")["book"]
        self.assertIn("bound compilation", self.report(ws, self.inventory(ws, [self.source(binding["source"])]))["reconciliation"]["problems"][0])

    def test_statement_line_controls_and_tampered_original(self):
        ws = self.setup_report("court-matter", [["A", "2090-04-02", "Sample", "USD", "-2.00", "", "Transport", "sheet.txt", "l2"]])
        sid = self.register(ws, "sheet.txt", "Entries\n2090-04-02 -2.00 Transport\nIn: 0\nOut: 2.00\nOpening: 7\nClosing: 5\n")
        layout = {"entry": r"(?P<Day>[\d-]+) (?P<Posted>[-.\d]+) (?P<Line>\w+)", "ignore": ["Entries"],
                  "controls": {k: prefix + r": (?P<value>[.\d]+)" for k, prefix in
                               [("increases", "In"), ("decreases", "Out"), ("opening", "Opening"), ("closing", "Closing")]}}
        spec = self.source(sid, layout=layout)
        inv = self.inventory(ws, [spec])
        self.assertEqual(self.report(ws, inv)["reconciliation"]["status"], "matched")
        layout["ignore"].append("Out: .*")
        self.assertIn("no unique role", self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["problems"][0])
        path = ws.sources_dir / sid / "original.txt"
        path.chmod(0o600)
        path.write_text("Tampered")
        self.assertIn("SHA-256", self.report(ws, inv)["reconciliation"]["problems"][0])

    def test_offsetting_errors_duplicates_missing_inputs_and_partial_coverage(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [
                    ["A", "2090-04-03", "Sample", "USD", "8.01", "", "Books", "source.csv", "row:1"],
                    ["B", "2090-04-03", "Sample", "USD", "3.99", "", "Books", "source.csv", "row:2"]])
                sid = self.register(ws, "source.csv", "Day,Posted,Line\n2090-04-03,8,Books\n2090-04-03,4,Books\n")
                inv = self.inventory(ws, [self.source(sid)])
                failed = self.report(ws, inv)
                self.assertEqual((failed["groups"], failed["reconciliation"]["matched"]), ([], 0))
                self.assertEqual(len(failed["reconciliation"]["missing"]), 2)
                owned.own(ws, "book", why="correct the ledger")
                owned.write(ws, "book", "set", "A", {"amount": "8"}, why="match the original")
                owned.write(ws, "book", "set", "B", {"amount": "8", "locator": "row:1"}, why="test counting the same entry twice")
                check = self.report(ws, inv)["reconciliation"]
                self.assertEqual((check["matched"], len(check["discrepancies"]), len(check["missing"])), (0, 2, 1))
                missing = self.report(ws, self.inventory(ws, [self.source("src-111111111111")]))
                self.assertEqual((missing["groups"], missing["reconciliation"]["status"]), ([], "blocked"))
                partial = sources.load_meta(ws, sid)
                partial["coverage"]["status"] = "partial"
                sources.write_meta(ws, partial, "read")
                self.assertIn("not read completely", self.report(ws, inv)["reconciliation"]["problems"][0])

    def test_compiled_assignment_has_a_separate_authority_from_the_posted_amount(self):
        ws = self.setup_report("court-matter", [["A", "2090-04-02", "Sample", "USD", "2.00", "", "Supplies", "bank.csv", "row:1"]])
        sid = self.register(ws, "bank.csv", "Day,Posted\n2090-04-02,2.00\n")
        spec = self.source(sid, map={"date": "Day", "amount": "Posted"})
        self.assertEqual(self.report(ws, self.inventory(ws, [spec]))["groups"], [])
        inv = self.inventory(ws, [spec], assign_from_table=["affidavit_line"])
        group, = self.report(ws, inv)["groups"]
        row, = group["rows"]
        self.assertEqual(row["original"]["at"], sid + "#row:1")
        self.assertEqual(row["assignments"], {"affidavit_line": row["origin"] + "/col:affidavit_line"})
        for key in ("date", "amount", "account", "currency", "transaction_id"):
            self.assertEqual(self.report(ws, self.inventory(ws, [spec], assign_from_table=[key]))["groups"], [])
        owned.own(ws, "book", why="keep a correction")
        owned.write(ws, "book", "set", "A", {"affidavit_line": "Equipment"}, why="try an unsupported reassignment")
        self.assertIn("differs from its compiled cell", self.report(ws, inv)["reconciliation"]["problems"][0])

    def test_evidence_boundary_and_a_ledger_with_every_entry_retired(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [["A", "2090-04-02", "Sample", "USD", "2", "", "Paper", "export.csv", "row:1"]])
                sid = self.register(ws, "export.csv", "Day,Posted,Line\n2090-04-02,2,Paper\n")
                src = self.source(sid)
                inv = self.inventory(ws, [src])
                sources.set_fences(ws, sid, add=["notes"], why="not an evidentiary input")
                closed = self.report(ws, inv)
                self.assertFalse(closed["groups"])
                self.assertNotIn(sid, json.dumps(closed))
                sources.set_fences(ws, sid, remove=["notes"], why="registered as evidence")
                owned.own(ws, "book", why="review the ledger")
                owned.write(ws, "book", "retire", "A", {}, why="exercise a missing ledger contribution")
                missing = self.report(ws, inv)["reconciliation"]
                self.assertEqual((missing["status"], missing["missing"]), ("blocked", [
                    {"at": sid + "#row:1", "columns": ["Posted"], "date": "2090-04-02", "value": "2", "unit": "USD"}]))
                direct = self.inventory(ws, [{**src, "use": "report-only"}])
                self.assertEqual(self.report(ws, direct)["groups"][0]["net"], "2")
                self.assertNotIn(sid, json.dumps(self.report(ws, direct, boundary="ai")))

    @unittest.skipUnless(sys.platform == "darwin", "native PDF reader needs macOS")
    def test_fresh_pdf_read_supplies_a_page_and_line_and_checks_printed_controls(self):
        ws = self.setup_report("research-archive", [["A", "2090-04-02", "Sample", "USD", "-2.00", "", "Transport", "advice.pdf", "p2:l1"]])
        original = make_pdf(self.root / "advice.pdf", [["Monthly sample statement. All figures refer to the current period."],
                                                       ["2090-04-02 -2.00 Transport", "Increases: 0.00", "Decreases: 2.00"]])
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        spec = self.source(sid, layout={"entry": r"(?P<Day>[\d-]+) (?P<Posted>[-.\d]+) (?P<Line>\w+)",
                                        "ignore": [r"Monthly sample statement\. All figures refer to the current period\."],
                                        "controls": {"increases": r"Increases: (?P<value>\S+)", "decreases": r"Decreases: (?P<value>\S+)"}})
        good = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(good["reconciliation"]["status"], "matched", good)
        self.assertEqual(good["groups"][0]["rows"][0]["original"]["at"], sid + "#p2:l1")
        spec["layout"]["controls"]["increases"], spec["layout"]["controls"]["decreases"] = (
            spec["layout"]["controls"]["decreases"], spec["layout"]["controls"]["increases"])
        self.assertIn("printed controls", self.report(ws, self.inventory(ws, [spec]))["reconciliation"]["problems"][0])

    def test_discovery_starts_with_originals_and_reports_both_directions_without_totals(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [
                    ["A", "2090-04-02", "Sample", "USD", "12.00", "", "Tools", "activity.csv", "row:9"],
                    ["B", "2090-04-03", "Sample", "USD", "-6.25", "", "Tools", "", ""],
                    ["C", "2090-04-10", "Sample", "USD", "3.00", "", "Tools", "activity.csv", "row:2"],
                    ["D", "2090-04-11", "Sample", "USD", "1", "", "Tools", "unread.csv", "row:1"]])
                sid = self.register(ws, "activity.csv", "Posting Date,Amount\n2090-04-02,12\n2090-04-10,8\n")
                other = self.register(ws, "unreferenced.txt", "2090-04-03 Equipment\n   (6.25)\n2090-04-08 Paper 4.50\n")
                self.register(ws, "unread.csv", "Name,Label\nFirst,Second\n")
                self.register(ws, "copy.csv", "Date,Amount,Source File\n2090-04-03,-6.25,unreferenced.txt\n")
                args = {"since": "2090-04-01", "until": "2090-04-30"}
                with patch.object(original_search, "_table", wraps=original_search._table) as read:
                    out = self.report(ws, **args)
                self.assertEqual((out["groups"], out["reconciliation"]["status"]), ([], "blocked"))
                found = out["reconciliation"]["discovery"]
                self.assertEqual(read.call_count, 3)
                self.assertEqual(found["rows_examined"], 4)
                rows = {row["row"]: row for row in found["rows"]}
                self.assertEqual(rows["book/A"]["status"], "pinpoint_conflict")
                self.assertEqual(rows["book/A"]["places"][0]["at"], sid + "#row:1/col:Amount")
                self.assertEqual(rows["book/B"]["places"][0]["at"], other + "#l2")
                self.assertEqual(rows["book/B"]["status"], "in_other_source")
                self.assertEqual(rows["book/C"]["status"], "date_found_without_amount")
                self.assertEqual(rows["book/D"]["status"], "date_or_measure_header_unrecognized")
                self.assertEqual(found["candidate_places_outside_selected_matches"], 2)
                with patch.object(original_search, "_table", side_effect=AssertionError("read behind fence")):
                    closed = self.report(ws, **args, boundary="ai")
                self.assertNotIn("discovery", closed["reconciliation"])
                self.assertNotIn(sid, json.dumps(closed))

    def test_two_readings_of_one_page_do_not_double_the_original_occurrences(self):
        sid = "src-0123456789ab"
        native = ["04/02 Paper 2.25", "04/02 Paper 2.25", "04/03 Ink -2.25"]
        meta = {"id": sid, "coverage": {"ocr_pages": [], "method": "mixed"}}
        for second, count in ((native, 3), (native[:-1], 5), ([*native[:-1], "04/03 Desk -2.25"], 6)):
            blocks = [textfmt.Block("page", "1", [*native, textfmt.OCR_MARK, *second])]
            hits = [hit for _, hit in original_search._printed_rows(meta, blocks, "mdy")]
            self.assertEqual(len(hits), count)
            self.assertEqual([h.at for h in hits[:3]], [sid + f"#p1:l{i}" for i in (1, 2, 3)])
            if count == 3:
                self.assertEqual([h.same_page_ocr_at for h in hits], [sid + f"#p1:l{i}" for i in (5, 6, 7)])
                for line, state in ((1, "at_citation"), (2, "conflict"), (5, "unconfirmed")):
                    self.assertEqual(original_search._at_reference({"at": sid + f"#p1:l{line}", "status": "declared"}, hits[0]), state)

    def ledger(self, profile, text, **options):
        ws = workspace.init(self.root / profile, profile)
        packages.install(ws, ROOT / "packages/accounting")
        package_tables.import_table(ws, "accounting", "transactions", self.text("book.csv", text), table="book", why="invented ledger",
                                    **options)
        return ws

    def plan(self, ws, report, inputs, name="plan.json", **more):
        body = {"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"}, "dataset": "transactions", "report": report,
                "since": "2090-04-01", "until": "2090-04-30", "coverage": {"sample": {"account": "Sample", "currency": "USD"}},
                "sources": inputs, **more}
        return self.register(ws, name, json.dumps(body))

    def run_report(self, ws, report, inventory=None, **options):
        return package_reports.query(ws, "accounting", "transactions", report, originals=inventory, **options)

    BANK = ("Date,Account,Currency,Amount,Description\n2090-04-02,Sample,USD,-12.50,Market\n2090-04-03,Sample,USD,-2.75,Transit\n"
            "2090-04-03,Sample,USD,-2.75,Transit\n2090-04-09,Sample,USD,-40.00,Utility\n")
    WHOLE = {"series": "sample", "since": "2090-04-01", "until": "2090-04-30"}

    def test_a_report_compares_what_its_original_states_and_what_the_report_uses(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                # The working table also carries a category and a payee, which this bank never prints.
                ws = self.ledger(profile, "id,date,account,currency,amount,description,category,payee,source,locator\n"
                                 "A,2090-04-02,Sample,USD,-12.50,Market,Food,Corner shop,bank.csv,row:1\n"
                                 "B,2090-04-03,Sample,USD,-2.75,Transit,Travel,,bank.csv,row:2\n"
                                 "C,2090-04-03,Sample,USD,-2.75,Transit,Travel,,bank.csv,row:3\n"
                                 "D,2090-04-09,Sample,USD,-40.00,Utility,Home,,bank.csv,row:4\n")
                bank = self.register(ws, "bank.csv", self.BANK)
                monthly = self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}])
                out = self.run_report(ws, "monthly", monthly)
                check = out["reconciliation"]
                self.assertEqual((check["status"], check["matched"], out["groups"][0]["net"]), ("matched", 4, "-58.00"), check)
                self.assertEqual(check["fields"], {"compared": ["account", "currency", "date", "description", "transaction_id"],
                                                   "measure": ["amount", "credit", "debit"], "assigned_from_table": [],
                                                   "not_compared": ["category", "payee"]})
                self.assertEqual({r["id"]: r["date"] for r in out["groups"][0]["rows"]}["book/D"], "2090-04-09")
                # A field that decides what is counted is compared: a filter on the table's own category has no original behind it.
                filtered = self.run_report(ws, "monthly", monthly, where=["category=Food"])
                self.assertEqual((filtered["groups"], filtered["reconciliation"]["status"]), ([], "blocked"))
                self.assertEqual(self.run_report(ws, "monthly", monthly, where=["description=Market"])["groups"][0]["net"], "-12.50")
                # Grouping by the category needs it delegated to the compiled table, cell by cell.
                grouped = self.plan(ws, "categories", [{"source": bank, **self.WHOLE}], name="categories.json")
                self.assertEqual(self.run_report(ws, "categories", grouped)["groups"], [])
                delegated = self.plan(ws, "categories", [{"source": bank, **self.WHOLE}], name="delegated.json", assign_from_table=["category"])
                by_category = self.run_report(ws, "categories", delegated)
                self.assertEqual({g["by"]["category"]: g["net"] for g in by_category["groups"]},
                                 {"Food": "-12.50", "Travel": "-5.50", "Home": "-40.00"})
                self.assertEqual(by_category["reconciliation"]["fields"]["assigned_from_table"], ["category"])
                # What the original states still has to agree, to the cent, the day, and the word.
                owned.own(ws, "book", why="seed one disagreement at a time")
                for field, wrong, right in (("amount", "-12.51", "-12.50"), ("date", "2090-04-01", "2090-04-02"),
                                            ("description", "Grocer", "Market"), ("account", "Other", "Sample"), ("currency", "EUR", "USD")):
                    owned.write(ws, "book", "set", "A", {field: wrong}, why="a disagreement")
                    self.assertEqual(self.run_report(ws, "monthly", monthly)["groups"], [], field)
                    owned.write(ws, "book", "set", "A", {field: right}, why="restored")
                # The table's own columns can change without touching what this report says.
                owned.write(ws, "book", "set", "A", {"category": "Household", "payee": "Another shop"}, why="reclassified")
                self.assertEqual(self.run_report(ws, "monthly", monthly)["groups"][0]["net"], "-58.00")

    def test_identical_original_entries_pair_only_when_the_counts_agree(self):
        header = "id,date,account,currency,amount,description,source,locator\n"
        rows = {"A": "A,2090-04-02,Sample,USD,-12.50,Market,,", "B": "B,2090-04-03,Sample,USD,-2.75,Transit,,",
                "C": "C,2090-04-03,Sample,USD,-2.75,Transit,,", "D": "D,2090-04-09,Sample,USD,-40.00,Utility,,"}
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.ledger(profile, header + "\n".join(rows.values()) + "\n")
                bank = self.register(ws, "bank.csv", self.BANK)
                plain = self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}], name="plain.json")
                named = self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}], identify_by=["description"])
                # Agreement on fields names an entry only where the inventory says which fields identify one.
                self.assertEqual(self.run_report(ws, "monthly", plain)["groups"], [])
                out = self.run_report(ws, "monthly", named)
                self.assertEqual((out["reconciliation"]["status"], out["groups"][0]["net"]), ("matched", "-58.00"), out["reconciliation"])
                originals = {r["id"]: r["original"] for r in out["groups"][0]["rows"]}
                twins = [bank + "#row:2", bank + "#row:3"]
                self.assertEqual(originals["book/B"], {"at": twins[0], "columns": ["Amount"], "citation": "one_of_identical_entries",
                                                       "identical_entries": twins})
                self.assertEqual(originals["book/C"]["at"], twins[1])
                self.assertEqual(originals["book/A"], {"at": bank + "#row:1", "columns": ["Amount"]})
                owned.own(ws, "book", why="exercise the counts")
                # A third row for two identical entries: none of the three is supported, and nothing is released.
                owned.write(ws, "book", "add", "E", {"date": "2090-04-03", "account": "Sample", "currency": "USD", "amount": "-2.75",
                                                     "description": "Transit"}, why="one fare too many")
                extra = self.run_report(ws, "monthly", named)["reconciliation"]
                self.assertEqual((extra["status"], extra["matched"]), ("blocked", 2))
                self.assertEqual(sorted(d["row"] for d in extra["discrepancies"]), ["book/B", "book/C", "book/E"])
                self.assertIn("3 rows share one description of 2 identical original entries", extra["discrepancies"][0]["reason"])
                owned.write(ws, "book", "retire", "E", {}, why="removed")
                # One row cites its own line; the other takes the entry that is left.
                owned.write(ws, "book", "set", "C", {"source": "bank.csv", "locator": "row:2"}, why="cited")
                cited = {r["id"]: r["original"]["at"] for r in self.run_report(ws, "monthly", named)["groups"][0]["rows"]}
                self.assertEqual((cited["book/C"], cited["book/B"]), (twins[0], twins[1]))
                # A citation to some other entry is never repaired by pairing.
                owned.write(ws, "book", "set", "C", {"locator": "row:4"}, why="a wrong line")
                self.assertEqual(self.run_report(ws, "monthly", named)["groups"], [])
                # One row fewer than the identical entries: the entry left over is missing, with its date and amount.
                owned.write(ws, "book", "retire", "C", {}, why="dropped")
                short = self.run_report(ws, "monthly", named)["reconciliation"]
                self.assertEqual(short["status"], "blocked")
                self.assertEqual([(m["date"], m["value"]) for m in short["missing"]], [("2090-04-03", "-2.75"), ("2090-04-03", "-2.75")])

    def test_provisional_breakdown_says_what_each_total_rests_on_and_is_never_a_reconciled_result(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.ledger(profile, "id,date,account,currency,amount,description\nA,2090-04-02,Sample,USD,-12.50,Market\n"
                                 "B,2090-04-03,Sample,USD,-2.75,Transit\nC,2090-04-03,Sample,USD,-2.75,Transit\n"
                                 "D,2090-04-09,Sample,USD,-45.00,Utility\nE,2090-04-11,Sample,USD,-9.99,Streaming\nF,2090-05-02,Sample,USD,-1.00,Later\n")
                bank = self.register(ws, "bank.csv", self.BANK + "2090-04-20,Sample,USD,100.00,Deposit\n")
                inv = self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}], identify_by=["description"])
                blocked = self.run_report(ws, "monthly", inv)
                self.assertEqual((blocked["groups"], blocked["reconciliation"]["status"]), ([], "blocked"))
                out = self.run_report(ws, "monthly", inv, provisional=True)
                check = out["reconciliation"]
                self.assertEqual(check["status"], "provisional")
                self.assertNotIn("matched_rows", check)
                group, = out["groups"]
                # The working table's own total, split: three rows agree with an original entry, two do not.
                self.assertEqual((group["count"], group["net"]), (5, "-72.99"))
                self.assertEqual((group["supported"], group["unsupported"]), ({"count": 3, "net": "-18.00"}, {"count": 2, "net": "-54.99"}))
                self.assertEqual({r["id"] for r in group["rows"] if "original" in r}, {"book/A", "book/B", "book/C"})
                self.assertEqual(Decimal(group["supported"]["net"]) + Decimal(group["unsupported"]["net"]), Decimal(group["net"]))
                self.assertEqual([(m["date"], m["value"], m["unit"]) for m in check["missing"]],
                                 [("2090-04-09", "-40.00", "USD"), ("2090-04-20", "100.00", "USD")])
                self.assertEqual(check["support"], [{"unit": "USD", "rows": 5, "net": "-72.99", "supported_rows": 3, "supported_net": "-18.00",
                                                     "unsupported_rows": 2, "unsupported_net": "-54.99", "originals_without_a_row": 2,
                                                     "originals_without_a_row_net": "60.00"}])
                self.assertFalse(check["inventory_designated"])
                args = ["package", "report", "accounting", "transactions", "monthly", "--originals", inv, "-w", str(ws.root)]
                with contextlib.redirect_stdout(io.StringIO()) as shown:
                    self.assertEqual(cli.main(args + ["--provisional", "--details"]), 1)  # not a reconciled result
                text = shown.getvalue()
                for words in ("Originals check: provisional.", "supported: 3 row(s), -18.00; unsupported: 2 row(s), -54.99",
                              "no original entry agrees", "One of 2 identical original entries", "Missing: 2090-04-20  100.00",
                              "named for this run"):
                    self.assertIn(words, text)
                # A breakdown needs a comparison that ran: no inventory, a withheld input, or a ledger-only request gives none.
                self.assertEqual(self.run_report(ws, "monthly", provisional=True, since="2090-04-01", until="2090-04-30")["groups"], [])
                with self.assertRaisesRegex(reconciliation.CollatorError, "provisional"):
                    self.run_report(ws, "monthly", ledger_only=True, provisional=True)
                for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
                    closed = self.run_report(ws, "monthly", inv, provisional=True, **options)
                    self.assertEqual((closed["groups"], closed["reconciliation"]["status"]), ([], "blocked"))
                    self.assertNotIn(bank, json.dumps(closed))
                # Once every row agrees, the same request is simply a reconciled report.
                owned.own(ws, "book", why="correct the working table")
                owned.write(ws, "book", "set", "D", {"amount": "-40.00"}, why="read the statement again")
                owned.write(ws, "book", "retire", "E", {}, why="another account's charge")
                owned.write(ws, "book", "add", "G", {"date": "2090-04-20", "account": "Sample", "currency": "USD", "amount": "100.00",
                                                     "description": "Deposit"}, why="the missing deposit")
                whole = self.run_report(ws, "monthly", inv, provisional=True)
                self.assertEqual((whole["reconciliation"]["status"], whole["groups"][0]["net"]), ("matched", "42.00"))
                self.assertNotIn("supported", whole["groups"][0])
                reconciliation.use_inventory(ws, "accounting", "transactions", "monthly", inv, "The bank's own export")
                self.assertTrue(self.run_report(ws, "monthly", since="2090-04-01", until="2090-04-30")["reconciliation"]["inventory_designated"])
                workspace.set_fence_policy(ws.root, "financial", [])
                remote = json.loads(mcp.call(ws, "package_report", {"package": "accounting", "dataset": "transactions", "report": "monthly",
                                                                    "since": "2090-04-01", "until": "2090-04-30", "provisional": True}))
                self.assertEqual(remote["reconciliation"]["status"], "matched")

    def test_split_components_keep_their_support_in_a_provisional_breakdown(self):
        ws = self.ledger("court-matter", "id,date,account,currency,amount,transaction_id,affidavit_line,source,locator\n"
                         "A,2090-04-02,Sample,USD,-6.75,V-1,Stock,voucher.csv,row:1/col:Stock\n"
                         "B,2090-04-02,Sample,USD,-1.50,V-1,Delivery,voucher.csv,row:1/col:Delivery\n"
                         "C,2090-04-05,Sample,USD,-3.00,V-9,Stock,,\nD,2090-04-06,Sample,USD,-4.00,V-9,Stock,,\n")
        voucher = self.register(ws, "voucher.csv", "Day,Posted,Stock,Delivery,Number\n2090-04-02,-8.25,-6.75,-1.50,V-1\n")
        split = {"source": voucher, **self.WHOLE, "map": {"date": "Day", "amount": "Posted", "transaction_id": "Number"},
                 "set": {"account": "Sample", "currency": "USD"},
                 "parts": [{"column": k, "set": {"affidavit_line": k}} for k in ("Stock", "Delivery")]}
        out = self.run_report(ws, "affidavit", self.plan(ws, "affidavit", [split]), provisional=True)
        self.assertEqual(out["reconciliation"]["status"], "provisional")
        # A and B are the two components of one posting and share its identity. C and D repeat an identity no original has.
        self.assertEqual({g["by"]["affidavit_line"]: (g["supported"], g["unsupported"]) for g in out["groups"]},
                         {"Stock": ({"count": 1, "net": "-6.75"}, {"count": 0, "net": "0"}),
                          "Delivery": ({"count": 1, "net": "-1.50"}, {"count": 0, "net": "0"})})
        self.assertEqual(sorted(i["id"] for i in out["issues"]), ["book/C", "book/D"])

    def test_a_publication_is_compared_under_the_rounding_it_declares(self):
        ws = self.ledger("research-archive", "id,date,account,currency,amount,source,locator\n"
                         "A,2090-04-02,Sample,USD,2.25,bank.csv,row:1\nB,2090-04-03,Sample,USD,0.25,bank.csv,row:2\n")
        bank = self.register(ws, "bank.csv", "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,2.25\n2090-04-03,Sample,USD,0.25\n")
        shown = {digit: self.register(ws, f"shown-{digit}.csv", f"Month,Unit,Account,Net\n2090-04,USD,Sample,{digit}\n") for digit in ("2", "3")}

        def published(digit, name, **rule):
            layout = {"source": shown[digit], "month": "Month", "unit": "Unit", "by": {"account": "Account"}, "net": "Net", **rule}
            return self.run_report(ws, "monthly", self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}], name=name, publication=layout))

        # The total is 2.50. A spreadsheet shows 3; a program that rounds half to even shows 2.
        for digit, rule, status in (("3", {"decimal_places": 0}, "reproduced"), ("3", {"decimal_places": 0, "rounding": "half-up"}, "reproduced"),
                                    ("2", {"decimal_places": 0, "rounding": "half-even"}, "reproduced"),
                                    ("2", {"decimal_places": 0, "rounding": "down"}, "reproduced"),
                                    ("3", {"decimal_places": 0, "rounding": "up"}, "reproduced"),
                                    ("2", {"decimal_places": 0}, "differs"), ("3", {"decimal_places": 0, "rounding": "half-even"}, "differs"),
                                    ("3", {}, "differs")):
            out = published(digit, f"{digit}-{len(rule)}-{rule.get('rounding', 'default')}.json", **rule)
            self.assertEqual(out["reconciliation"]["publication"]["status"], status, (digit, rule))
            self.assertEqual(bool(out["groups"]), status == "reproduced")
            if "decimal_places" in rule:
                self.assertEqual(out["reconciliation"]["publication"]["rounding"], rule.get("rounding", "half-up"))
        for rule in ({"rounding": "half-even"}, {"decimal_places": 0, "rounding": "nearest"}):
            bad = published("3", f"bad-{len(rule)}.json", **rule)
            self.assertIn("rounds half-up, half-even, down, or up", bad["reconciliation"]["problems"][0])

    def test_an_original_table_with_blank_lines_and_a_comma_after_every_row(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                # As some banks export: each entry ends with a comma, and blank lines separate and follow them.
                body = "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,-12.50,\n\n2090-04-03,Sample,USD,-2.75,\n,,,,\n\n"
                ws = self.ledger(profile, "id,date,account,currency,amount,source,locator\n"
                                 "A,2090-04-02,Sample,USD,-12.50,bank.csv,row:1\n\nB,2090-04-03,Sample,USD,-2.75,bank.csv,row:3\n")
                bank = self.register(ws, "bank.csv", body)
                out = self.run_report(ws, "monthly", self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}]))
                self.assertEqual((out["reconciliation"]["status"], out["groups"][0]["net"]), ("matched", "-15.25"), out["reconciliation"])
                # A row's place counts the blank line, in the original and in the working table alike.
                self.assertEqual({r["id"]: (r["origin"].partition("#")[2], r["original"]["at"]) for r in out["groups"][0]["rows"]},
                                 {"book/A": ("row:1", bank + "#row:1"), "book/B": ("row:3", bank + "#row:3")})
                self.assertEqual(trace.trace(ws, "book/B")["references"][0]["status"], "located")
                # A cell too many that holds something is an entry whose cells cannot be told apart.
                shifted = self.register(ws, "shifted.csv", "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,-12,50\n2090-04-03,Sample,USD,-2.75\n")
                bad = self.run_report(ws, "monthly", self.plan(ws, "monthly", [{"source": shifted, **self.WHOLE}], name="shifted.json"))
                self.assertEqual(bad["groups"], [])
                self.assertIn("#row:1: wrong number of cells", bad["reconciliation"]["failed_sources"][0]["reason"])
                unread = self.register(ws, "unread.csv", "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,12.50 CR\n")
                vague = self.run_report(ws, "monthly", self.plan(ws, "monthly", [{"source": unread, **self.WHOLE}], name="unread.json"))
                self.assertIn(unread + "#row:1", vague["reconciliation"]["failed_sources"][0]["reason"])

    def test_registered_ocr_path_cannot_serve_as_the_primary_text(self):
        with contextlib.redirect_stdout(io.StringIO()):
            ws = workspace.init(self.root / "workspace", "research-archive")
            sid = self.register(ws, "OCR/sample.txt", "A reading of another file")
            self.assertEqual(reconciliation._file(ws, sid, ())[0]["id"], sid)
            with self.assertRaisesRegex(reconciliation.CollatorError, "transcription"):
                reconciliation._file(ws, sid, (), primary=True)

    def test_document_editions_and_citations_infer_the_master_without_changing_a_wrong_pin(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [["A", "2090-04-02", "Sample", "USD", "-2", "", "Paper", "form.txt", "l6"]])
                def edition(rev, amount, day):
                    return (f"Survey\nIssuer: Paper Works\nSurvey No. S-24\nRevision: {rev}\nIssue date: {day}\n"
                            f"2090-04-02 Paper {amount}\nIn: 0\nOut: {amount.lstrip('-')}")
                newer = self.register(ws, "first/form.txt", edition(10, "-2", "2090-04-18"))
                older = self.register(ws, "second/form.txt", edition(2, "-1", "2090-04-12"))
                # This is a separate issuer document describing the same amount.
                receipt = self.register(ws, "receipt.txt", "Receipt\nIssuer: Paper Works\nReceipt # R-2\n"
                                        "Survey No. S-24\nReceipt date: 2090-04-02\n2090-04-02 Paper -2")
                check = self.report(ws)["reconciliation"]
                reg = check["document_register"]
                self.assertEqual(reg["editions"][0]["order"], [older, newer])
                self.assertEqual(reg["editions"][0]["master"], newer)
                self.assertEqual(reg["files"][receipt]["status"], "source_document")
                self.assertIsNone(check["next_confirmation"])
                row = check["discovery"]["rows"][0]
                self.assertEqual((row["unique_candidate"], row["status"]), (newer + "#l6", "at_citation"))
                dates = [g["from"] for g in reg["chronological"]]
                self.assertEqual(dates, sorted(dates))
                layout = {"entry": r"(?P<Day>[\d-]+) (?P<Line>\w+) (?P<Posted>[-\d]+)",
                          "ignore": ["Survey", r"Issuer: .+", r"Survey No\. .+", r"Revision: \d+", r"Issue date: .+"],
                          "controls": {"increases": r"In: (?P<value>\d+)", "decreases": r"Out: (?P<value>\d+)"}}
                inv = self.inventory(ws, [self.source(newer, layout=layout)])
                self.assertEqual(self.report(ws, inv)["reconciliation"]["status"], "matched")
                together = self.inventory(ws, [self.source(older, layout=layout), self.source(newer, layout=layout)])
                chosen = self.report(ws, together)
                self.assertEqual(chosen["groups"][0]["net"], "-2")
                self.assertEqual(chosen["reconciliation"]["superseded_inputs"], [{"source": older, "represented_by": newer}])
                self.assertIn("earlier edition", self.report(ws, self.inventory(ws, [self.source(older, layout=layout)]))["reconciliation"]["problems"][0])
                owned.own(ws, "book", why="test a wrong reference")
                owned.write(ws, "book", "set", "A", {"locator": "l5"}, why="use a contradictory place")
                self.assertEqual(self.report(ws, inv)["groups"], [])

    def test_one_material_edition_question_is_remembered_only_for_the_same_set(self):
        ws = self.setup_report("research-archive", [["A", "2090-04-02", "Sample", "USD", "-2", "", "", "vote.txt", "l4"]])
        def form(number, value):
            return f"Survey\nIssuer: Paper Works\nSurvey # {number}\n2090-04-02 Paper {value}"
        self.register(ws, "unused/one.txt", form("U-5", "-1"))
        self.register(ws, "unused/two.txt", form("U-5", "-2"))
        first = self.register(ws, "first/vote.txt", form("X-2", "-2"))
        second = self.register(ws, "second/vote.txt", form("X-2", "-3"))
        check = self.report(ws)["reconciliation"]
        question = check["next_confirmation"]
        self.assertEqual({c["source"] for c in question["options"]}, {first, second})
        self.assertEqual(check["document_counts"]["material_document_confirmations_remaining"], 1)
        package = {"id": "accounting", "version": "1.1.0"}
        with patch("collator.rules.assistant_mode", return_value=True), self.assertRaisesRegex(reconciliation.CollatorError, "Only the person"):
            source_documents.confirm(ws, package, "transactions", question, first)
        args = ["package", "report", "accounting", "transactions", "affidavit", "-w", str(ws.root)]
        with contextlib.redirect_stdout(io.StringIO()) as out, patch("builtins.input", side_effect=AssertionError("JSON must not prompt")):
            self.assertEqual(cli.main(args + ["--json"]), 1)
            self.assertEqual(json.loads(out.getvalue())["reconciliation"]["next_confirmation"]["key"], question["key"])
        chosen = next(i for i, o in enumerate(question["options"], 1) if o["source"] == first)
        with contextlib.redirect_stdout(io.StringIO()) as out, patch.object(out, "isatty", return_value=True), \
                patch.object(sys.stdin, "isatty", return_value=True), patch("builtins.input", return_value=str(chosen)) as prompt:
            self.assertEqual(cli.main(args), 1)  # choosing an edition cannot make up an inventory
            self.assertEqual(prompt.call_count, 1)
        check = self.report(ws)["reconciliation"]
        self.assertIsNone(check["next_confirmation"])
        self.assertEqual(check["document_counts"]["document_families_confirmed_by_owner"], 1)
        self.assertEqual(check["discovery"]["rows"][0]["unique_candidate"], first + "#l4")
        self.register(ws, "third/vote.txt", form("X-2", "-4"))
        self.assertNotEqual(self.report(ws)["reconciliation"]["next_confirmation"]["key"], question["key"])
        with self.assertRaisesRegex(reconciliation.CollatorError, "changed"):
            source_documents.confirm(ws, package, "transactions", question, second)

    def test_register_can_start_before_a_ledger_and_does_not_prompt_for_unrelated_documents(self):
        ws = workspace.init(self.root / "research-archive", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        self.register(ws, "count.txt", "Observation\nIssuer: Paper Works\nObservation # O-2\nIssue date: 2090-04-18\nSamples: 2")
        self.register(ws, "other.txt", "Observation\nIssuer: Paper Works\nObservation # O-2\nIssue date: 2090-04-18\nSamples: 3")
        check = self.report(ws)["reconciliation"]
        self.assertEqual(check["document_counts"]["numbered_documents"], 2)
        self.assertIsNone(check["next_confirmation"])
        self.assertIsNone(check["document_register"]["editions"][0]["master"])
        self.assertEqual([p["id"] for p in packages.installed(ws)], ["accounting"])

    def test_document_equivalents_preserve_order_multiplicity_and_working_sources(self):
        ws = self.setup_report("court-matter", [["A", "2090-04-02", "Sample", "USD", "2", "", "", "", ""]])
        body = "Posting Date,Amount\n2090-04-02,2\n2090-04-02,2\n"
        a = self.register(ws, "first.csv", body)
        self.assertEqual(self.register(ws, "another/name.csv", body), a)
        b = self.register(ws, "quoted.csv", '"Posting Date","Amount"\r\n"2090-04-02","2"\r\n"2090-04-02","2"\r\n')
        c = self.register(ws, "different.csv", body.replace("2090-04-02,2\n", "2090-04-03,2\n", 1))
        report = self.report(ws)
        register = report["reconciliation"]["document_register"]
        equivalent, = [r for r in register["files"].values() if r["status"] == "equivalent_file"]
        self.assertEqual({equivalent["source"], equivalent["representative"]}, {a, b})
        self.assertEqual(register["files"][c]["status"], "source_document")
        self.assertEqual(report["reconciliation"]["document_counts"]["numbered_extra_byte_identical_paths"], 1)
        self.assertEqual(report["reconciliation"]["discovery"]["rows"][0]["other_candidates"], 3)
        self.assertEqual(next(g for g in register["chronological"] if c in g["sources"])["until"], "2090-04-03")
        self.assertEqual(report["groups"], [])

    def test_equivalent_inventory_sources_supply_one_posting_not_two_months_of_coverage(self):
        ws = self.setup_report("research-archive", [["A", "2090-04-02", "Sample", "USD", "2", "", "Tools", "b.csv", "row:1"]])
        a = self.register(ws, "a.csv", "Day,Posted,Line\n2090-04-02,2,Tools\n")
        b = self.register(ws, "b.csv", '"Day","Posted","Line"\r\n"2090-04-02","2","Tools"\r\n')
        out = self.report(ws, self.inventory(ws, [self.source(a), self.source(b), self.source(a)]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], "2")
        self.assertEqual(out["reconciliation"]["documents"], 1)
        self.assertEqual(len(out["reconciliation"]["equivalent_inputs"]), 1)
        inv = self.inventory(ws, [self.source(a, until="2090-04-15"), self.source(b, since="2090-04-16")])
        self.assertIn("conflicting inventory declarations", self.report(ws, inv)["reconciliation"]["problems"][0])

    def test_package_entry_identity_separates_real_repeats_and_detects_conflicts_outside_month(self):
        ws = workspace.init(self.root / "research-archive", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text("keyed.csv", "id,date,account,currency,amount,transaction_id,source\nA,2090-04-02,Sample,USD,-2,T-3,\n")
        package_tables.import_table(ws, "accounting", "transactions", working, table="keyed", why="example")
        header = "Date,Account,Currency,Amount,Transaction ID\n"
        matching = "2090-04-02,Sample,USD,-2,T-3\n"
        a = self.register(ws, "full.csv", header + matching + matching.replace("T-3", "T-4"))
        b = self.register(ws, "short.csv", header + matching)
        options = {"since": "2090-04-01", "until": "2090-04-30"}
        found = self.report(ws, **options)["reconciliation"]["discovery"]
        row, = found["rows"]
        self.assertEqual(row["status"], "original_entry_identified_by_declared_key")
        self.assertEqual(set(row["corroborating_places"]), {sid + "#row:1/col:Amount" for sid in (a, b)})
        self.assertEqual(found["unclaimed_places"], [a + "#row:2/col:Amount"])
        owned.own(ws, "keyed", why="check two printed citations")
        for second, status in (("row:2", "pinpoint_conflict"), ("row:1", "original_entry_identified_by_declared_key")):
            owned.write(ws, "keyed", "set", "A", {"source": "full.csv#row:1 + short.csv#" + second}, why="compare the stated places")
            check = self.report(ws, **options)["reconciliation"]["discovery"]
            self.assertEqual(check["rows"][0]["status"], status)
        self.register(ws, "conflict.csv", header + matching.replace("2090-04-02", "2090-05-04"))
        check = self.report(ws, **options)["reconciliation"]
        self.assertEqual(check["discovery"]["rows"][0]["status"], "original_identity_has_conflicting_or_incomplete_fields")

    def test_uncited_key_in_competing_editions_is_an_owner_question_not_a_posting(self):
        ws = workspace.init(self.root / "research-archive", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        book = self.text("keyed.csv", "id,date,account,currency,amount,transaction_id\nA,2090-04-02,Sample,USD,-2,T-3\n")
        package_tables.import_table(ws, "accounting", "transactions", book, table="keyed", why="example")
        header = "Date,Account,Currency,Amount,Transaction ID,Document ID,Issuer,Revision\n"
        row = "2090-04-02,Sample,USD,-2,T-3,D-24,Paper Works,3\n"
        a = self.register(ws, "one.csv", header + row)
        b = self.register(ws, "two.csv", header + row.replace(",-2,", ",-3,"))
        check = self.report(ws)["reconciliation"]
        self.assertEqual(check["discovery"]["row_counts"], {"original_identity_has_competing_editions": 1})
        self.assertEqual(check["discovery"]["candidate_places_in_window"], 0)
        question = check["next_confirmation"]
        self.assertEqual({o["source"] for o in question["options"]}, {a, b})
        self.assertEqual(check["document_counts"]["material_document_confirmations_remaining"], 1)

    def test_two_cited_originals_confirm_one_inventory_posting_and_cannot_extend_coverage(self):
        ws = workspace.init(self.root / "research-archive", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        entry = "2090-04-02,Sample,USD,-2,T-3"
        bank = self.register(ws, "activity.csv", f"Date,Account,Currency,Amount,Transaction ID\n{entry}\n")
        receipt = self.register(ws, "receipt.csv", f"Date,Account,Currency,Signed amount,Transaction ID,Receipt\n{entry},R-12\n")
        cites = "activity.csv#row:1 + receipt.csv#row:1"
        book = self.text("keyed.csv", f"id,date,account,currency,amount,transaction_id,source\nA,{entry},{cites}\n")
        package_tables.import_table(ws, "accounting", "transactions", book, table="keyed", why="example")
        primary = {"source": bank, "series": "sample", "since": "2090-04-01", "until": "2090-04-30"}
        inventory = self.inventory(ws, [primary])
        out = self.report(ws, inventory)
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        group, = out["groups"]
        self.assertEqual((group["count"], group["net"]), (1, "-2"))
        self.assertEqual(group["rows"][0]["original"], {"at": bank + "#row:1", "columns": ["Amount"],
                                                        "corroborating_places": [receipt + "#row:1/col:Signed amount"]})
        gap = self.report(ws, self.inventory(ws, [{**primary, "until": "2090-04-15"}]))
        self.assertEqual(gap["groups"], [])
        self.assertTrue(gap["reconciliation"]["period_gaps"])
        owned.own(ws, "keyed", why="check a contradictory receipt citation")
        owned.write(ws, "keyed", "set", "A", {"source": cites.replace("receipt.csv#row:1", "receipt.csv#row:2")}, why="use the wrong row")
        self.assertEqual(self.report(ws, inventory)["groups"], [])

    def test_issued_after_draft_conflicting_dates_and_working_documents_with_unregistered_inputs(self):
        ws = self.setup_report("court-matter", [["A", "2090-04-02", "Sample", "USD", "-2", "", "", "survey.txt", "l6"]])
        def form(rev, status, day):
            return f"Survey\nIssuer: Paper Works\nSurvey # A-2\nStatus: {status}\nIssue date: {day}\n2090-04-02 Paper -2\n{rev}"
        draft = self.register(ws, "early/survey.txt", form("", "draft", "2090-04-05"))
        issued = self.register(ws, "final/survey.txt", form("", "issued", "2090-04-08"))
        unidentified = self.register(ws, "rough.txt", "Status: draft\n2090-04-02 Paper -2\n")
        working = self.register(ws, "working.csv", "Day,Posted,Line,source_file\n2090-04-02,-2,Tools,unregistered.txt\n")
        check = self.report(ws)["reconciliation"]
        register = check["document_register"]
        self.assertEqual(register["editions"][0]["basis"], "issued_after_draft")
        self.assertEqual(register["editions"][0]["master"], issued)
        stages = {s: stage for stage, ids in enumerate(register["dependency_order"]["stages"]) for s in ids}
        self.assertLess(stages[draft], stages[issued])
        self.assertEqual(register["files"][unidentified]["status"], "not_issued_or_withdrawn")
        self.assertEqual(register["files"][working]["status"], "working_document")
        self.assertIn("working document", self.report(ws, self.inventory(ws, [self.source(working)]))["reconciliation"]["problems"][0])
        for revision, day in ((1, "2090-04-20"), (2, "2090-04-10")):
            text = f"Survey\nIssuer: Paper Works\nSurvey # R-2\nRevision: {revision}\nIssue date: {day}\n2090-04-02 Paper -2"
            self.register(ws, f"conflict-{revision}.txt", text)
        register = self.report(ws)["reconciliation"]["document_register"]
        conflict, = [e for e in register["editions"] if e["identity"][-1] == "R-2"]
        self.assertIsNone(conflict["master"])
        self.assertEqual(conflict["basis"], "revision_and_issue_dates_conflict")

    def test_every_arrival_order_of_three_editions_and_a_copy_uses_the_same_issued_original(self):
        files = {}
        for label, rev, state, value in (("draft", 1, "draft", -1), ("issued", 2, "issued", -2),
                                          ("current", 10, "issued", -4), ("copy", 10, "issued", -4)):
            contents = f"Survey\nIssuer: Paper Works\nSurvey # F-1\nRevision: {rev}\nStatus: {state}\n2090-04-02 Paper {value}"
            files[label] = self.text(label + "/survey.txt", contents)
        book = self.text("entries.csv", "id,date,account,currency,amount,source,locator\nA,2090-04-02,Sample,USD,-4,survey.txt,l6\n")
        for profile in PROFILES:
            for i, order in enumerate(itertools.permutations(files)):
                with self.subTest(profile=profile, order=order):
                    ws = workspace.init(self.root / f"{profile}-{i}", profile)
                    packages.install(ws, ROOT / "packages/accounting")
                    package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="fictional working table")
                    ids = {}
                    for label in order:
                        added = sources.add_paths(ws, [files[label]])
                        ids[label] = (added.added or added.already)[0]["id"]
                    check = self.report(ws)["reconciliation"]
                    decision, = check["document_register"]["editions"]
                    self.assertEqual(decision["master"], ids["current"])
                    self.assertEqual(decision["order"], [ids["draft"], ids["issued"], ids["current"]])
                    self.assertEqual(ids["copy"], ids["current"])
                    self.assertIsNone(check["next_confirmation"])
                    self.assertEqual(check["discovery"]["rows"][0]["unique_candidate"], ids["current"] + "#l6")
                    self.assertEqual(check["document_counts"]["numbered_extra_byte_identical_paths"], 1)

    def test_shuffled_ledger_faults_block_only_the_affected_month_and_repair_reproduces_publication(self):
        from decimal import Decimal

        months = {"2090-04": "30", "2090-05": "31"}
        cents = (-125, 225, -125, 225, 0, 301)
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                packages.install(ws, ROOT / "packages/accounting")
                bank, totals, book = {}, {}, []
                for month in months:
                    rows = []
                    for i in range(24):
                        day, group, amount = f"{month}-02", f"Line {i % 3}", cents[i % len(cents)]
                        key = f"{month}-{i}"
                        fields = [day, "Sample", "USD", str(Decimal(amount).scaleb(-2)), key]
                        rows.append(",".join(fields))
                        totals[month, group] = totals.get((month, group), 0) + amount
                        # Half the entries are uncited; a repeated day and amount cannot disambiguate them.
                        cite = [month + ".csv", f"row:{i + 1}"] if i % 2 == 0 else ["", ""]
                        book.append([key, *fields, group, *cite])
                    bank[month] = self.register(ws, month + ".csv", "Date,Account,Currency,Amount,Transaction ID\n" + "\n".join(rows))
                random.Random(9701).shuffle(book)
                path = self.text("book.csv", "id,date,account,currency,amount,transaction_id,affidavit_line,source,locator\n" +
                                 "\n".join(",".join(row) for row in book))
                package_tables.import_table(ws, "accounting", "transactions", path, table="book", why="shuffled working records")
                printed = self.register(ws, "publication.csv", "Month,Line,Kind,Unit,Net\n" + "\n".join(
                    f"{month},{line},,USD,{Decimal(amount).scaleb(-2)}" for (month, line), amount in sorted(totals.items())))
                inventories = {}
                for month, last in months.items():
                    window = {"since": month + "-01", "until": month + "-" + last}
                    inventories[month] = self.inventory(ws, [{"source": bank[month], "series": "sample", **window}], **window,
                                                        assign_from_table=["affidavit_line"],
                                                        publication={"source": printed, "month": "Month", "net": "Net", "unit": "Unit",
                                                                     "by": {"affidavit_line": "Line", "kind": "Kind"}})

                def check_month(month):
                    result = self.report(ws, inventories[month])
                    self.assertEqual(result["reconciliation"]["status"], "matched", result["reconciliation"])
                    groups = result["groups"]
                    self.assertEqual({g["by"]["affidavit_line"]: Decimal(g["net"]) * 100 for g in groups},
                                     {k: v for (m, k), v in totals.items() if m == month})
                    originals = [row["original"]["at"] for g in groups for row in g["rows"]]
                    self.assertEqual(len(originals), 24)
                    self.assertEqual(set(originals), {bank[month] + f"#row:{i}" for i in range(1, 25)})
                    self.assertTrue(all(g["published_at"].startswith(printed + "#") for g in groups))

                check_month("2090-04")
                check_month("2090-05")
                owned.own(ws, "book", why="exercise bad inputs and recovery")
                for field, bad, restored in (("amount", "1.25", "-1.25"), ("account", "Elsewhere", "Sample"),
                                             ("transaction_id", "2090-04-2", "2090-04-0"), ("locator", "row:3", "row:1"),
                                             ("affidavit_line", "Line 1", "Line 0")):
                    with self.subTest(fault=field):
                        owned.write(ws, "book", "set", "2090-04-0", {field: bad}, why="seed a discrepancy")
                        result = self.report(ws, inventories["2090-04"])
                        self.assertEqual((result["reconciliation"]["status"], result["groups"]), ("blocked", []))
                        check_month("2090-05")
                        owned.write(ws, "book", "set", "2090-04-0", {field: restored}, why="restore the original value")
                        check_month("2090-04")

    def test_partial_pdf_retains_only_independently_addressable_pages(self):
        from types import SimpleNamespace
        sid = "src-0123456789ab"
        pages = [textfmt.Block("page", str(n), [s]) for n, s in enumerate(("Native", "OCR only", "Before", "Other native"), 1)]
        stored = self.text("registered.txt", textfmt.dumps(sid, pages))
        fresh = [pages[0], textfmt.Block("page", "2", []), textfmt.Block("page", "3", ["After"]), pages[3]]
        cov = {"units": 4, "method": "mixed", "ocr_pages": [2], "status": "partial"}
        meta = {"id": sid, "coverage": cov, "type": "pdf", "text_sha256": hashlib.sha256(stored.read_bytes()).hexdigest()}
        with patch.object(sources, "twin_file", return_value=stored), patch("extractors.extract", return_value=SimpleNamespace(
                blocks=fresh, coverage={**cov, "method": "text-layer", "ocr_pages": []})):
            verified, missing = reconciliation.registered_native_pages(None, meta, self.root / "sample.pdf")
            self.assertEqual(([b.unit for b in verified], missing), (["1", "4"], ["2", "3"]))
            with self.assertRaises(reconciliation.CollatorError):
                reconciliation.native_blocks(None, meta, self.root / "sample.pdf")

    def test_remembered_inventory_through_to_independently_published_cells(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [
                    ["A", "2090-04-02", "Sample", "USD", "2.235", "", "Tools", "bank.tsv", "row:1"],
                    ["B", "2090-04-03", "Sample", "USD", "-0.01", "", "Tools", "bank.tsv", "row:2"]])
                sid = self.register(ws, "bank.tsv", "Posting Date\tSigned Amount\n2090-04-02\t2.235\n2090-04-03\t-0.01\n")
                pub = self.register(ws, "posted.csv", "Period,Unit,Section,Kind,Displayed\n2090-04,USD,Tools,,2.23\n")
                source = self.source(sid)
                del source["map"]
                printing = {"source": pub, "month": "Period", "unit": "Unit", "by": {"affidavit_line": "Section", "kind": "Kind"},
                            "net": "Displayed", "decimal_places": 2}
                inv = self.inventory(ws, [source], assign_from_table=["affidavit_line"], publication=printing)
                args = ["package", "use-originals", "accounting", "transactions", "affidavit", inv, "--why", "Independent register", "-w", str(ws.root)]
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(args), 0)
                before = ws.records_log.read_bytes()
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(args), 0)
                self.assertEqual(before, ws.records_log.read_bytes())
                store.drop(ws)
                period = {"since": "2090-04-01", "until": "2090-04-30"}
                out = self.report(ws, **period)
                self.assertEqual(out["reconciliation"]["publication"]["status"], "reproduced", out)
                group, = out["groups"]
                self.assertEqual((group["net"], group["published_at"]), ("2.225", pub + "#row:1/col:Displayed"))
                self.assertEqual(group["rows"][0]["original"], {"at": sid + "#row:1", "columns": ["Signed Amount"]})
                self.assertTrue(group["rows"][0]["assignments"]["affidavit_line"].endswith("/col:affidavit_line"))
                self.assertNotIn(inv, json.dumps(self.report(ws, boundary="ai", **period)))
                self.assertNotIn("inventory", self.report(ws, **{**period, "until": "2090-04-28"})["reconciliation"])
                self.assertEqual(self.report(ws, where=["affidavit_line=Tools"], **period)["groups"][0]["published_at"], group["published_at"])
                self.assertNotIn("published_at", self.report(ws, where=["amount=2.235"], **period)["groups"][0])
                workspace.set_fence_policy(ws.root, "financial", [])
                remote = json.loads(mcp.call(ws, "package_report", {"package": "accounting", "dataset": "transactions", "report": "affidavit", **period}))
                self.assertEqual(remote["groups"][0]["published_at"], group["published_at"])
                wrong = self.register(ws, "incorrect.csv", "Period,Unit,Section,Kind,Displayed\n2090-04,USD,Tools,,2.22\n")
                inv = self.inventory(ws, [source], assign_from_table=["affidavit_line"], publication={**printing, "source": wrong})
                bad = self.report(ws, inv, where=["affidavit_line=Other"])
                self.assertEqual(bad["groups"], [])
                self.assertEqual(bad["reconciliation"]["publication"]["different_cells"], [wrong + "#row:1/col:Displayed"])
                # Superseding the remembered inventory must not silently select a different set of originals.
                self.register(ws, "comparison.json", '{"schema_version":1}', supersede=True)
                stale = self.report(ws, **period)
                self.assertFalse(stale["groups"])
                self.assertIn("superseded", stale["reconciliation"]["problems"][0])

    def test_unread_original_and_period_gap_keep_individual_agreements(self):
        ws = self.setup_report("court-matter", [["A", "2090-04-02", "Sample", "USD", "5", "", "Tools", "bank.csv", "row:1"]])
        sid = self.register(ws, "bank.csv", "Day,Posted,Line\n2090-04-02,5,Tools\n")
        inv = self.inventory(ws, [self.source(sid, until="2090-04-09"), self.source("src-999999999999", since="2090-04-15")])
        out = self.report(ws, inv)
        c = out["reconciliation"]
        self.assertEqual(out["groups"], [])
        self.assertEqual(c["matched_rows"]["book/A"]["at"], sid + "#row:1")
        self.assertEqual(c["period_gaps"], [{"series": "sample", "since": "2090-04-10", "until": "2090-04-14", "reason": "gap"}])
        self.assertEqual(c["failed_sources"][0]["source"], "src-999999999999")

    def test_from_statement_across_year_end_through_two_tables_to_published_cells(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                packages.install(ws, ROOT / "packages/accounting")
                bank = self.register(ws, "cycle.txt", "2090-12-12 to 2091-01-11\nAccount: Sample\n12/30 Ribbon 1.25\n"
                                     "01/04 Paper 3.75\nUp 5.00\nDown 0.00\nOpening 10\nClosing 15\n")
                header = "date,description,posted,account,currency"
                rows = ["2090-12-30,Ribbon,1.25,Sample,USD", "2091-01-04,Paper,3.75,Sample,USD"]
                master = self.register(ws, "master.csv", header + ",source,locator\n" + "\n".join(
                    f"{r},cycle.txt,l{i}" for i, r in enumerate(rows, 3)))
                working = self.text("working.csv", header + ",part,line,source,locator\n" +
                                    "\n".join(f"{r},{a},Tools,master.csv,row:{i}" for i, (r, a) in enumerate(zip(rows, ("1.25", "3.75")), 1)))
                package_tables.import_table(ws, "accounting", "transactions", working, table="book",
                                            mapping={"amount": "part", "affidavit_line": "line"}, why="compiled amounts")
                pub = self.register(ws, "printed.csv", "Month,Unit,Line,Kind,Net\n2090-12,USD,Tools,,1.25\n2091-01,USD,Tools,,3.75\n")
                limits = {"since": "2090-12-12", "until": "2091-01-11"}
                layout = {"period": r"(?P<since>[\d-]+) to (?P<until>[\d-]+)", "context": {"account": r"Account: (?P<value>.+)"},
                          "entry": r"(?P<date>[\d/]+) (?P<description>\S+) (?P<amount>[\d.]+)", "ignore": [],
                          "controls": {k: label + r" (?P<value>\S+)" for k, label in (
                              ("increases", "Up"), ("decreases", "Down"), ("opening", "Opening"), ("closing", "Closing"))}}
                original = {"source": bank, "series": "sample", **limits, "layout": layout, "set": {"currency": "USD"}}
                via = {"source": master, "map": {"amount": "posted", **{k: k for k in ("date", "description", "account", "currency")}},
                       "join": {k: k for k in header.split(",")}}
                options = {**limits, "through": via, "identify_by": ["description"], "assign_from_table": ["affidavit_line"],
                           "publication": {"source": pub, "month": "Month", "unit": "Unit", "net": "Net", "by": {"affidavit_line": "Line", "kind": "Kind"}}}
                result = self.report(ws, self.inventory(ws, [original], **options))
                self.assertEqual(result["reconciliation"]["status"], "matched", result)
                self.assertEqual(result["reconciliation"]["statement_places"][0]["context"]["account"], [bank + "#l2"])
                for n, g in enumerate(result["groups"], 1):
                    row, = g["rows"]
                    self.assertEqual(row["original"]["at"], bank + "#l" + str(n + 2))
                    self.assertEqual(row["original"]["through"]["amount_cells"], [f"{master}#row:{n}/col:posted"])
                    self.assertEqual(row["original"]["through"]["compiled_amount_cells"], [row["origin"] + "/col:part"])
                    self.assertEqual(g["published_at"], f"{pub}#row:{n}/col:Net")
                wrong = self.register(ws, "wrong.csv", header + ",source,locator\n" + rows[0].replace("1.25", "2.25") + ",cycle.txt,l3\n"
                                      + rows[1] + ",cycle.txt,l4")
                bad = self.report(ws, self.inventory(ws, [original], **{**options, "through": {**via, "source": wrong}}))
                self.assertFalse(bad["groups"])
                self.assertEqual(bad["reconciliation"]["through"]["matched"], 1)
                self.assertNotIn(bank, json.dumps(self.report(ws, self.inventory(ws, [original], **options), boundary="ai")))

    def test_physical_amount_with_reordered_native_columns_never_chooses_between_equal_places(self):
        from decimal import Decimal

        page = [("01/02", "a"), ("01/03", "b"), ("Pencils", "c"), ("Paper", "d"), ("$1.50", "e"), ("2.00", "f")]
        self.assertEqual(statement_rows.physical_amount_place("01/02 Pencils $1.50", Decimal("1.50"), page), "e")
        self.assertIsNone(statement_rows.physical_amount_place("01/02 Different $1.50", Decimal("1.50"), page))
        self.assertIsNone(statement_rows.physical_amount_place("01/02 Pencils $1.50", Decimal("1.50"), page + [("1.50", "g")]))
        for token in ("1,2.00", "-12.00-", "12.000"):
            self.assertIsNone(statement_rows.physical_amount_place("01/02 Ink " + token, Decimal("12.00"), [("01/02 Ink " + token, "a")]))
        self.assertIsNone(statement_rows.period_day("12/31", "2089-12-01", "2091-01-15"))

    def test_a_nonempty_original_establishes_zero_activity_inside_its_period(self):
        ws = workspace.init(self.root / "zero-activity", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        book = self.text("book.csv", "id,date,account,currency,amount,source,locator\n"
                         "M,2090-03-02,Sample,USD,7,quiet.csv,row:1\n"
                         "N,2090-05-02,Sample,USD,8,quiet.csv,row:2\n"
                         "A,2090-04-10,Other,USD,9,active.csv,row:1\n")
        package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="invented zero-activity check")
        quiet = self.register(ws, "quiet.csv", "Date,Account,Currency,Amount\n2090-03-02,Sample,USD,7\n2090-05-02,Sample,USD,8\n")
        active = self.register(ws, "active.csv", "Date,Account,Currency,Amount\n2090-04-10,Other,USD,9\n")
        plan = {"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"quiet": {"account": "Sample", "currency": "USD"},
                             "active": {"account": "Other", "currency": "USD"}},
                "sources": [{"source": quiet, "series": "quiet", "since": "2090-03-01", "until": "2090-05-31"},
                            {"source": active, "series": "active", "since": "2090-04-01", "until": "2090-04-30"}]}
        inventory = self.register(ws, "plan.json", json.dumps(plan))
        out = package_reports.query(ws, "accounting", "transactions", "monthly", originals=inventory)
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(len(out["groups"]), 1)
        self.assertEqual((out["groups"][0]["by"]["account"], out["groups"][0]["count"], out["groups"][0]["net"]),
                         ("Other", 1, "9"))

    def test_wrong_context_competing_claims_sign_and_unmapped_original_headers(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-02", "Sample", "USD", "5", "", "Tools", "bank.csv", "row:1"],
            ["B", "2090-04-03", "Sample", "USD", "6", "", "Tools", "bank.csv", "row:2"],
            ["C", "2090-04-04", "Sample", "USD", "7.25", "", "Tools", "", ""],
            ["D", "2090-04-04", "Sample", "USD", "7.25", "", "Tools", "", ""]])
        sid = self.register(ws, "bank.csv", "Date,Amount,Account,Line\n2090-04-02,5,Other,Tools\n2090-04-03,-6,Sample,Tools\n")
        self.register(ws, "more.tsv", "When\tReading\nApril 4, 2090\t7.25\n")
        out = self.report(ws, since="2090-04-01", until="2090-04-30")
        found = out["reconciliation"]["discovery"]
        self.assertEqual(found["row_counts"], {"fields_differ_at_candidate": 1, "sign_differs_at_candidate": 1,
                                               "place_claimed_by_several_rows": 2})
        self.assertEqual(found["rows"][0]["places"][0]["conflicting_fields"], ["account"])
        self.assertEqual(found["rows"][2]["places"][0]["reading"], "unmapped_table_cell")
        inv = self.inventory(ws, [self.source(sid, map={"date": "Date", "amount": "Amount", "affidavit_line": "Line"})])
        self.assertIn("contradicts", self.report(ws, inv)["reconciliation"]["failed_sources"][0]["reason"])

    @unittest.skipUnless(sys.platform == "darwin", "native PDF reader needs macOS")
    def test_one_bundle_read_for_two_declared_periods(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_report(profile, [
                    ["A", "2090-04-02", "Sample", "USD", "5", "", "Tools", "activity.pdf", "p1:l3"],
                    ["B", "2090-04-22", "Sample", "USD", "-4", "", "Paper", "activity.pdf", "p3:l3"]])
                footer = "A fictional statement of activity for the period shown above."
                p = make_pdf(self.root / "activity.pdf", [["2090-04-01 to 2090-04-15", footer, "2090-04-02 5 Tools", "Up 5", "Down 0", *[footer] * 4],
                             [footer] * 5, ["2090-04-16 to 2090-04-30", footer, "2090-04-22 -4 Paper", "Up 0", "Down 4", *[footer] * 4]])
                sid = sources.add_paths(ws, [p]).added[0]["id"]
                layout = {"period": r"(?P<since>[\d-]+) to (?P<until>[\d-]+)", "entry": r"(?P<Day>[\d-]+) (?P<Posted>-?\d+) (?P<Line>\w+)",
                          "ignore": [r"A fictional statement.*"], "controls": {"increases": r"Up (?P<value>\d+)", "decreases": r"Down (?P<value>\d+)"}}
                parts = [self.source(sid, layout="periods", until="2090-04-15"), self.source(sid, layout="periods", since="2090-04-16")]
                with patch.object(reconciliation, "native_blocks", wraps=reconciliation.native_blocks) as read:
                    good = self.report(ws, self.inventory(ws, parts, layouts={"periods": layout}))
                self.assertEqual(good["reconciliation"]["status"], "matched", good)
                self.assertEqual(read.call_count, 1)
                parts[0]["until"] = "2090-04-13"
                bad = self.report(ws, self.inventory(ws, parts, layouts={"periods": layout}))
                self.assertFalse(bad["groups"])
                self.assertIn("book/B", bad["reconciliation"]["matched_rows"])

    @unittest.skipUnless(sys.platform == "darwin", "native PDF reader needs macOS")
    def test_shared_layout_recovers_a_unique_entry_but_does_not_validate_the_old_pin(self):
        ws = workspace.init(self.root / "statements", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        p = make_pdf(self.root / "period.pdf", [["A printed record of supplies received in this period.",
                     "2090-04-02 Straps 2.00", "Increase: 2.00", "Decrease: 0.00"]])
        sid = sources.add_paths(ws, [p]).added[0]["id"]
        book = self.text("summary.csv", "id,date,account,currency,description,amount,affidavit_line,source,locator\n"
                         "A,2090-04-02,Sample,USD,Straps,2,Tools,period.pdf,line 503\n")
        package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="compiled assignments")
        layout = {"entry": r"(?P<date>[\d-]+) (?P<description>\w+) (?P<amount>[\d.]+)",
                  "ignore": [r"A printed record of supplies received in this period\."],
                  "controls": {"increases": r"Increase: (?P<value>\S+)", "decreases": r"Decrease: (?P<value>\S+)"}}
        src = self.source(sid, layout="supplies")
        del src["map"]
        inv = self.inventory(ws, [src], layouts={"supplies": layout}, identify_by=["description"], assign_from_table=["affidavit_line"])
        out = self.report(ws, inv)
        self.assertEqual(out["groups"][0]["rows"][0]["original"],
                          {"at": sid + "#p1:l2", "columns": ["amount"], "citation": "original_entry_recovered"}, out)
        owned.own(ws, "book", why="correct pinpoint")
        owned.write(ws, "book", "set", "A", {"locator": "p1:l1-200"}, why="test a truncated range")
        leads = self.report(ws, since="2090-04-01", until="2090-04-30")["reconciliation"]["discovery"]
        self.assertEqual(leads["rows"][0]["status"], "in_cited_source")
        self.assertEqual(self.report(ws, inv)["groups"][0]["rows"][0]["original"]["citation"], "original_entry_recovered")
        owned.write(ws, "book", "set", "A", {"locator": "p1:l3"}, why="exercise a contradictory native place")
        self.assertFalse(self.report(ws, inv)["groups"])

    def test_report_only_with_negative_amount_sign_preserves_signed_totals(self):
        # 1. Single amount column: checking -5.00 + report-only card charge 100.00 with amount_sign: -1 => -105.00.
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-02", "Checking", "USD", "-5.00", "", "Books", "checking.csv", "row:1"]])
        checking = self.register(ws, "checking.csv", "Day,Posted,Line\n2090-04-02,-5.00,Books\n")
        card = self.register(ws, "card.csv", "Day,Posted,Line\n2090-04-03,100.00,Books\n")
        coverage = {"checking": {"account": "Checking", "currency": "USD"},
                    "card": {"account": "Card", "currency": "USD"}}
        inputs = [
            self.source(checking, series="checking", set={"account": "Checking", "currency": "USD"}),
            self.source(card, series="card", use="report-only", amount_sign=-1,
                        set={"account": "Card", "currency": "USD"}),
        ]
        out = self.report(ws, self.inventory(ws, inputs, coverage=coverage))
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        group, = out["groups"]
        self.assertEqual(group["net"], "-105.00")
        direct_row, = [r for r in group["rows"] if r["original"].get("use") == "report-only"]
        self.assertEqual(direct_row["value"], "-100.00")

        # 2. Directional columns (credit/debit) on report-only with amount_sign: -1.
        dir_card = self.register(ws, "dir-card.csv",
                                 "Day,Charge,Payment,Line\n2090-04-03,100.00,,Books\n2090-04-04,,25.00,Books\n")
        dir_input = {
            "source": dir_card, "series": "card", "since": "2090-04-01", "until": "2090-04-30",
            "use": "report-only", "amount_sign": -1,
            "map": {"date": "Day", "credit": "Charge", "debit": "Payment", "affidavit_line": "Line"},
            "set": {"account": "Card", "currency": "USD"},
        }
        dir_out = self.report(ws, self.inventory(ws, [inputs[0], dir_input], coverage=coverage))
        self.assertEqual(dir_out["reconciliation"]["status"], "matched", dir_out["reconciliation"])
        self.assertEqual(dir_out["groups"][0]["net"], "-80.00")

        # 3. Dataset with directional-only sum (no 'field') and report-only amount_sign: -1.
        dir_pkg = {
            "schema_version": 2, "id": "directional-ledger", "version": "1.0.0", "fence": "restricted",
            "capabilities": {"datasets": {"flows": {
                "date": "date", "require_originals": True,
                "fields": {
                    "date": {"type": "date", "format": "iso", "required": True},
                    "account": {"type": "text", "required": True},
                    "inflow": {"type": "decimal"},
                    "outflow": {"type": "decimal"},
                },
                "reports": {"summary": {"group_by": ["account"], "sum": {"plus": "inflow", "minus": "outflow"}}},
            }}},
        }
        pkg_path = self.root / "directional.json"
        pkg_path.write_text(json.dumps(dir_pkg), encoding="utf-8")
        packages.install(ws, pkg_path)
        table_path = self.text("flows.csv", "id,date,account,inflow,outflow\nF1,2090-03-01,Card,1.00,\n")
        package_tables.import_table(ws, "directional-ledger", "flows", table_path, table="flows_tbl", why="invented flows")
        dir_src = self.register(ws, "flows-orig.csv", "Day,Charge,Payment\n2090-04-03,100.00,\n2090-04-04,,25.00\n")
        dir_plan = {
            "schema_version": 1, "package": {"id": "directional-ledger", "version": "1.0.0"},
            "dataset": "flows", "report": "summary", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {"card": {"account": "Card"}},
            "sources": [{
                "source": dir_src, "series": "card", "since": "2090-04-01", "until": "2090-04-30",
                "use": "report-only", "amount_sign": -1,
                "map": {"date": "Day", "inflow": "Charge", "outflow": "Payment"},
                "set": {"account": "Card"},
            }],
        }
        dir_inv = self.register(ws, "dir-inv.json", json.dumps(dir_plan))
        res = package_reports.query(ws, "directional-ledger", "flows", "summary", originals=dir_inv)
        self.assertEqual(res["reconciliation"]["status"], "matched", res["reconciliation"])
        self.assertEqual(res["groups"][0]["net"], "-75.00")

    def test_period_day_rejects_post_period_yearless_dates_and_caps_carry_in(self):
        self.assertIsNone(statement_rows.period_day("05/01", "2090-04-01", "2090-04-30", "mdy", allow_preceding=True))
        self.assertIsNone(statement_rows.period_day("02/01", "2090-01-01", "2090-01-31", "mdy", allow_preceding=True))
        self.assertEqual(statement_rows.period_day("02/15", "2090-04-01", "2090-04-30", "mdy", allow_preceding=True), "2090-02-15")
        self.assertIsNone(statement_rows.period_day("02/14", "2090-04-01", "2090-04-30", "mdy", allow_preceding=True))
        self.assertEqual(statement_rows.period_day("12/31", "2090-01-01", "2090-01-31", "mdy", allow_preceding=True), "2089-12-31")
        # Closer after until (10 days) than before since (38 days) must be rejected even within 45 days.
        self.assertIsNone(statement_rows.period_day("12/25", "2090-02-01", "2090-12-15", "mdy", allow_preceding=True))
        # Explicit year post-period is rejected; explicit year preceding is kept.
        self.assertIsNone(statement_rows.period_day("05/01/90", "2090-04-01", "2090-04-30", "mdy", allow_preceding=True))
        self.assertEqual(statement_rows.period_day("03/31/90", "2090-04-01", "2090-04-30", "mdy", allow_preceding=True), "2090-03-31")

        # End-to-end: April statement containing a post-period 05/01 entry must block instead of wrapping to 2089-05-01.
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-02", "Sample", "USD", "-2.00", "", "Books", "post.txt", "l2"]])
        sid = self.register(ws, "post.txt",
                            "Period: 04/01/90 - 04/30/90\n04/02 2.00 Books\n05/01 999.00 Books\n"
                            "Increases: 1001.00\nDecreases: 0.00\nOpening: 0.00\nClosing: 1001.00\n")
        layout = {"period": r"Period: (?P<since>\d{2}/\d{2}/\d{2}) - (?P<until>\d{2}/\d{2}/\d{2})",
                  "period_century": 2000, "entry": r"(?P<Day>\d{2}/\d{2}) (?P<Posted>[-.\d]+) (?P<Line>\w+)",
                  "ignore": [], "controls": {k: prefix + r": (?P<value>[.\d]+)" for k, prefix in
                                             (("increases", "Increases"), ("decreases", "Decreases"),
                                              ("opening", "Opening"), ("closing", "Closing"))}}
        spec = self.source(sid, layout=layout, amount_sign=-1, allow_preceding_entries=True)
        out = self.report(ws, self.inventory(ws, [spec]))
        self.assertEqual(out["reconciliation"]["status"], "blocked")
        self.assertEqual(out["groups"], [])

    def test_overlapping_select_declarations_and_reserved_sources_cannot_double_count(self):
        ws = self.setup_report("research-archive", [
            ["R1", "2090-04-03", "Checking", "USD", "-10.00", "", "Books", "bank.csv", "row:1"],
            ["R2", "2090-04-03", "Savings", "USD", "-10.00", "", "Books", "bank.csv", "row:1"]])
        bank = self.register(ws, "bank.csv", "Day,Posted,Line,Curr\n2090-04-03,-10.00,Books,USD\n")
        coverage = {"checking": {"account": "Checking", "currency": "USD"},
                    "savings": {"account": "Savings", "currency": "USD"}}
        first = self.source(bank, series="checking", select={"Curr": "USD"}, set={"account": "Checking", "currency": "USD"})
        second = self.source(bank, series="savings", select={"Curr": "USD"}, set={"account": "Savings", "currency": "USD"})
        blocked = self.report(ws, self.inventory(ws, [first, second], coverage=coverage))
        self.assertEqual(blocked["reconciliation"]["status"], "blocked")
        self.assertEqual(blocked["groups"], [])
        self.assertTrue(any("more than one inventory declaration" in p for p in blocked["reconciliation"]["problems"]))

        # Overlap between match and report-only is also blocked.
        direct_second = {**second, "use": "report-only"}
        blocked_direct = self.report(ws, self.inventory(ws, [first, direct_second], coverage=coverage))
        self.assertEqual(blocked_direct["reconciliation"]["status"], "blocked")
        self.assertEqual(blocked_direct["groups"], [])

        # Putting select on a bound compilation source cannot bypass the downstream exclusion.
        binding = package_tables._bindings(ws, "accounting", "transactions")["book"]
        compiled_sel = self.source(binding["source"], series="checking",
                                   map={"date": "date", "amount": "amount", "affidavit_line": "affidavit_line"},
                                   select={"currency": "USD"}, set={"account": "Checking", "currency": "USD"})
        res_compiled = self.report(ws, self.inventory(ws, [compiled_sel], coverage={"checking": coverage["checking"]}))
        self.assertEqual(res_compiled["reconciliation"]["status"], "blocked")
        self.assertIn("bound compilation", res_compiled["reconciliation"]["problems"][0])

        # Outside a line_groups pass, duplicate (at, cols) entries cannot excuse each other's shared pin.
        definition = packages.capabilities(packages.get(ws, "accounting"))["datasets"]["transactions"]
        spec = definition["reports"]["affidavit"]
        place = bank + "#row:1"
        dup_entries = [
            (place, {"date": "2090-04-03", "account": "Checking", "currency": "USD", "amount": "-10.00", "affidavit_line": "Books"},
             Decimal("-10.00"), ["Posted"]),
            (place, {"date": "2090-04-03", "account": "Savings", "currency": "USD", "amount": "-10.00", "affidavit_line": "Books"},
             Decimal("-10.00"), ["Posted"]),
        ]
        rows = [
            {"id": "book/R1", "fields": dup_entries[0][1], "references": [{"at": place, "sources": [bank]}]},
            {"id": "book/R2", "fields": dup_entries[1][1], "references": [{"at": place, "sources": [bank]}]},
        ]
        matched, _, discrepancies, problems, _ = reconciliation._compare_rows(
            {"rows": rows}, definition, spec, dup_entries, [], "2090-04-01", "2090-04-30", [], [], {})
        self.assertEqual(matched, {})
        self.assertEqual(len(discrepancies), 2)
        self.assertTrue(problems)

    def test_table_date_format_honored_in_reconciliation(self):
        # 1. DMY bank export '03/04/2090' is April 3, NOT March 4.
        ws = self.setup_report("research-archive", [
            ["A", "2090-03-04", "Sample", "USD", "100.00", "", "Rent", "dmy.csv", "row:1"]])
        dmy_pkg = {
            "schema_version": 2, "id": "dmy-bank", "version": "1.0.0", "fence": "private",
            "capabilities": {"document_formats": {"csv_v1": {
                "status": "stable",
                "table": {"map": {"date": "Day", "amount": "Posted", "affidavit_line": "Line"}, "date_format": "dmy"},
            }}},
        }
        pkg_path = self.root / "dmy-bank.json"
        pkg_path.write_text(json.dumps(dmy_pkg), encoding="utf-8")
        packages.install(ws, pkg_path)
        sid = self.register(ws, "dmy.csv", "Day,Posted,Line\n03/04/2090,100.00,Rent\n")
        march_item = {"source": sid, "series": "sample", "since": "2090-03-01", "until": "2090-03-31",
                      "format": "dmy-bank@1.0.0:csv_v1", "set": {"account": "Sample", "currency": "USD"}}
        march_inv = self.inventory(ws, [march_item], since="2090-03-01", until="2090-03-31")
        march_out = self.report(ws, march_inv, since="2090-03-01", until="2090-03-31")
        self.assertEqual(march_out["reconciliation"]["status"], "blocked")
        self.assertEqual(march_out["groups"], [])

        # When the ledger records April 3 (2090-04-03), April reconciles cleanly.
        owned.own(ws, "book", why="fix transposed date")
        owned.write(ws, "book", "set", "A", {"date": "2090-04-03"}, why="April 3 in DMY")
        april_item = {**march_item, "since": "2090-04-01", "until": "2090-04-30"}
        april_out = self.report(ws, self.inventory(ws, [april_item]))
        self.assertEqual(april_out["reconciliation"]["status"], "matched", april_out["reconciliation"])
        self.assertEqual((april_out["groups"][0]["month"], april_out["groups"][0]["net"]), ("2090-04", "100.00"))

        # 2. ISO table format rejects MDY dates even when target dataset uses mdy.
        iso_pkg = {
            "schema_version": 2, "id": "iso-bank", "version": "1.0.0", "fence": "private",
            "capabilities": {"document_formats": {"csv_v1": {
                "status": "stable",
                "table": {"map": {"date": "Day", "amount": "Posted", "affidavit_line": "Line"}, "date_format": "iso"},
            }}},
        }
        iso_path = self.root / "iso-bank.json"
        iso_path.write_text(json.dumps(iso_pkg), encoding="utf-8")
        packages.install(ws, iso_path)
        mdy_sid = self.register(ws, "mdy.csv", "Day,Posted,Line\n04/03/2090,100.00,Rent\n")
        iso_item = {"source": mdy_sid, "series": "sample", "since": "2090-04-01", "until": "2090-04-30",
                    "format": "iso-bank@1.0.0:csv_v1", "set": {"account": "Sample", "currency": "USD"}}
        iso_out = self.report(ws, self.inventory(ws, [iso_item]))
        self.assertEqual(iso_out["reconciliation"]["status"], "blocked")

        # 3. MDY table format works on an ISO dataset.
        iso_ds_pkg = {
            "schema_version": 2, "id": "iso-ledger", "version": "1.0.0", "fence": "restricted",
            "capabilities": {"datasets": {"items": {
                "date": "date", "require_originals": True,
                "fields": {"date": {"type": "date", "format": "iso", "required": True},
                           "account": {"type": "text", "required": True},
                           "amount": {"type": "decimal", "required": True}},
                "reports": {"totals": {"group_by": ["account"], "sum": {"field": "amount"}}},
            }}},
        }
        iso_ds_path = self.root / "iso-ds.json"
        iso_ds_path.write_text(json.dumps(iso_ds_pkg), encoding="utf-8")
        packages.install(ws, iso_ds_path)
        tbl = self.text("iso-items.csv", "id,date,account,amount,source,locator\nI1,2090-04-03,Sample,100.00,mdy.csv,row:1\n")
        package_tables.import_table(ws, "iso-ledger", "items", tbl, table="iso_items", why="invented iso ledger")
        plan = {
            "schema_version": 1, "package": {"id": "iso-ledger", "version": "1.0.0"},
            "dataset": "items", "report": "totals", "since": "2090-04-01", "until": "2090-04-30",
            "coverage": {"sample": {"account": "Sample"}},
            "sources": [{"source": mdy_sid, "series": "sample", "since": "2090-04-01", "until": "2090-04-30",
                         "date_format": "mdy", "map": {"date": "Day", "amount": "Posted"},
                         "set": {"account": "Sample"}}],
        }
        inv = self.register(ws, "iso-mdy.json", json.dumps(plan))
        res = package_reports.query(ws, "iso-ledger", "items", "totals", originals=inv)
        self.assertEqual(res["reconciliation"]["status"], "matched", res["reconciliation"])
        self.assertEqual(res["groups"][0]["net"], "100.00")

    def test_high_precision_decimals_zero_sign_and_publication_traps(self):
        big_exact = "1000000000000000000000000000.01"
        big_off = "1000000000000000000000000000.00"
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", big_exact, "", "Books", "big.csv", "row:1"]])
        sid = self.register(ws, "big.csv", f"Day,Posted,Line\n2090-04-03,{big_exact},Books\n")
        inv = self.inventory(ws, [self.source(sid)])
        # Must match under default prec=28 AND under reduced ambient precision!
        with decimal.localcontext() as ctx:
            ctx.prec = 6
            out = self.report(ws, inv)
        self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
        self.assertEqual(out["groups"][0]["net"], big_exact)

        # Off by 0.01 in the 30th digit must BLOCK (never false-positive round to equal).
        owned.own(ws, "book", why="test 30-digit precision")
        owned.write(ws, "book", "set", "A", {"amount": big_off}, why="off by one cent")
        bad = self.report(ws, inv)
        self.assertEqual(bad["reconciliation"]["status"], "blocked")
        self.assertEqual(bad["groups"], [])

        # Negating 0.00 with amount_sign: -1 must emit "0.00", never "-0.00".
        zero_sid = self.register(ws, "zero.csv", "Day,Posted,Line\n2090-04-03,0.00,Books\n")
        zero_out = self.report(ws, self.inventory(ws, [self.source(zero_sid, amount_sign=-1)]))
        self.assertEqual(zero_out["reconciliation"]["missing"][0]["value"], "0.00")

        # check_publication must not raise decimal.Inexact or decimal.Rounded when ambient traps are enabled.
        groups = [{"month": "2090-04", "unit": "USD", "by": {"account": "Sample"}, "net": "2.235"}]
        printed = {("2090-04", "USD", ("Sample",)): (Decimal("2.24"), "src-0123456789ab#row:1/col:Net")}
        with decimal.localcontext() as ctx:
            ctx.traps[decimal.Inexact] = True
            ctx.traps[decimal.Rounded] = True
            pub = reconciliation.check_publication(groups, printed, 2, "half-up", ("account",))
        self.assertEqual(pub["status"], "reproduced")

    def test_bounded_reconciliation_hides_existence_of_fenced_sources(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "-5.00", "", "Books", "open.csv", "row:1"]])
        workspace.set_fence_policy(ws.root, "financial", [])
        open_sid = self.register(ws, "open.csv", "Day,Posted,Line\n2090-04-03,-5.00,Books\n")
        secret_sid = self.register(ws, "secret.txt", "Confidential text", fences=["restricted"])
        missing_sid = "src-000000000000"

        # 1. Direct originals parameter via MCP and boundary="ai".
        m_secret = json.loads(mcp.call(ws, "package_report", {"package": "accounting", "dataset": "transactions",
                                                              "report": "affidavit", "originals": secret_sid}))
        m_missing = json.loads(mcp.call(ws, "package_report", {"package": "accounting", "dataset": "transactions",
                                                               "report": "affidavit", "originals": missing_sid}))
        self.assertEqual(m_secret["reconciliation"], m_missing["reconciliation"])
        self.assertNotIn(secret_sid, json.dumps(m_secret))
        self.assertNotIn(missing_sid, json.dumps(m_missing))

        # 2. Inside plan["sources"], plan["through"], and plan["publication"] with boundary="ai".
        for kind in ("sources", "through", "publication"):
            with self.subTest(kind=kind):
                results = []
                for target in (secret_sid, missing_sid):
                    if kind == "sources":
                        inv = self.inventory(ws, [self.source(target)])
                    elif kind == "through":
                        inv = self.inventory(ws, [self.source(open_sid)],
                                             through={"source": target, "map": {"date": "Day", "amount": "Posted"},
                                                      "join": {"Day": "date", "Posted": "amount"}})
                    else:
                        inv = self.inventory(ws, [self.source(open_sid)],
                                             publication={"source": target, "month": "M", "unit": "U",
                                                          "by": {"affidavit_line": "L", "kind": "K"}, "net": "N"})
                    res = self.report(ws, inv, boundary="ai")
                    self.assertEqual(res["reconciliation"]["status"], "blocked")
                    self.assertNotIn(target, json.dumps(res))
                    results.append(res["reconciliation"])
                self.assertEqual(results[0], results[1])

    def test_unstripped_inventory_dates_are_rejected(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-02", "Sample", "USD", "-5.00", "", "Books", "dates.csv", "row:2"]])
        sid = self.register(ws, "dates.csv", "Day,Posted,Line\n1999-01-01,-999.00,Books\n2090-04-02,-5.00,Books\n")
        bad_item = self.source(sid, since=" 2090-04-01")
        out = self.report(ws, self.inventory(ws, [bad_item]))
        self.assertEqual(out["reconciliation"]["status"], "blocked")
        self.assertEqual(out["groups"], [])
        bad_plan = self.inventory(ws, [self.source(sid)], since=" 2090-04-01")
        self.assertEqual(self.report(ws, bad_plan)["reconciliation"]["status"], "blocked")

    def test_line_groups_context_checks_heterogenous_captures(self):
        # 1. Primary captures account, additional omits account -> must not raise KeyError.
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "10.00", "", "Return", "ctx1.txt", "l1"],
            ["B", "2090-04-03", "Sample", "USD", "0.25", "", "Reward", "ctx1.txt", "l1"]])
        sid1 = self.register(ws, "ctx1.txt",
                             "2090-04-03 Sample Return 10.00 Reward 0.25\n"
                             "Increases: 10.25\nDecreases: 0.00\nOpening: 0.00\nClosing: 10.25\n")
        layout1 = {
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<account>\w+) (?P<Line>Return) (?P<Posted>[\d.]+) Reward [\d.]+",
            "line_groups": {"additional_postings": [{
                "name": "reward", "inherits": ["Day"],
                "entry": r"\d{4}-\d{2}-\d{2} \w+ Return [\d.]+ (?P<Line>Reward) (?P<Posted>[\d.]+)",
            }]},
            "ignore": [],
            "controls": {k: p + r": (?P<value>[-.\d]+)" for k, p in
                         (("increases", "Increases"), ("decreases", "Decreases"), ("opening", "Opening"), ("closing", "Closing"))},
        }
        out1 = self.report(ws, self.inventory(ws, [self.source(sid1, layout=layout1)]))
        self.assertEqual(out1["reconciliation"]["status"], "matched", out1["reconciliation"])

        # 2. Primary omits account, additional captures contradicting account -> must block.
        sid2 = self.register(ws, "ctx2.txt",
                             "2090-04-03 Return 10.00 WRONG Reward 0.25\n"
                             "Increases: 10.25\nDecreases: 0.00\nOpening: 0.00\nClosing: 10.25\n")
        layout2 = {
            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Line>Return) (?P<Posted>[\d.]+) \w+ Reward [\d.]+",
            "line_groups": {"additional_postings": [{
                "name": "reward", "inherits": ["Day"],
                "entry": r"\d{4}-\d{2}-\d{2} Return [\d.]+ (?P<account>\w+) (?P<Line>Reward) (?P<Posted>[\d.]+)",
            }]},
            "ignore": [], "controls": layout1["controls"],
        }
        out2 = self.report(ws, self.inventory(ws, [self.source(sid2, layout=layout2)]))
        self.assertEqual(out2["reconciliation"]["status"], "blocked")
        self.assertTrue(any("contradicts" in p for p in out2["reconciliation"]["problems"]))

    def test_unvalidated_net_controls_and_malformed_layouts_fail_closed(self):
        ws = self.setup_report("research-archive", [
            ["A", "2090-04-03", "Sample", "USD", "10.00", "", "Books", "net.txt", "l1"]])
        sid = self.register(ws, "net.txt", "2090-04-03 10.00 999.00 Books\nTotal: 999.00\n")
        base_entry = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Posted>[\d.]+) (?P<FakeAmt>[\d.]+) (?P<Line>\w+)"
        # 1. Decoy amount_field not mapped in measure must block.
        decoy_layout = {"entry": base_entry, "ignore": [], "controls": {},
                        "net_controls": [{"name": "all", "entries": ".+", "control": r"Total: (?P<value>[\d.]+)",
                                          "amount_field": "FakeAmt"}]}
        res1 = self.report(ws, self.inventory(ws, [self.source(sid, layout=decoy_layout)]))
        self.assertEqual(res1["reconciliation"]["status"], "blocked")
        # 2. Non-string amount_field must block without uncaught TypeError.
        bad_field = {**decoy_layout, "net_controls": [{**decoy_layout["net_controls"][0], "amount_field": ["bad"]}]}
        res2 = self.report(ws, self.inventory(ws, [self.source(sid, layout=bad_field)]))
        self.assertEqual(res2["reconciliation"]["status"], "blocked")
        # 3. Non-list continuation / control_continuation must block without uncaught TypeError.
        for key in ("continuation", "control_continuation"):
            bad_cont = {**decoy_layout, key: 123,
                        "net_controls": [{**decoy_layout["net_controls"][0], "amount_field": "Posted"}]}
            res = self.report(ws, self.inventory(ws, [self.source(sid, layout=bad_cont)]))
            self.assertEqual(res["reconciliation"]["status"], "blocked")
        # 4. Optional None capture in period with period_month_names=True must block cleanly.
        opt_sid = self.register(ws, "opt-period.txt", "Period:\n2090-04-03 10.00 999.00 Books\nTotal: 10.00\n")
        opt_layout = {"entry": base_entry, "ignore": [], "controls": {},
                      "period": r"Period:(?: (?P<since>.+) - (?P<until>.+))?", "period_month_names": True,
                      "net_controls": [{"name": "all", "entries": ".+", "control": r"Total: (?P<value>[\d.]+)",
                                        "amount_field": "Posted"}]}
        res4 = self.report(ws, self.inventory(ws, [self.source(opt_sid, layout=opt_layout)]))
        self.assertEqual(res4["reconciliation"]["status"], "blocked")

    def test_csv_overlapping_declarations_cannot_double_count_via_parts_or_alternate_columns(self):
        # 1. parts (Principal + Fee) on row 1 + second select declaration mapping Amount on the same CSV row.
        ws = self.setup_report("research-archive", [
            ["P1", "2090-04-03", "Checking", "USD", "-80.00", "", "Principal", "split_row.csv", "row:1/col:Principal"],
            ["P2", "2090-04-03", "Checking", "USD", "-20.00", "", "Fee", "split_row.csv", "row:1/col:Fee"],
            ["P3", "2090-04-03", "Savings", "USD", "-100.00", "", "Principal", "split_row.csv", "row:1/col:Amount"],
        ])
        csv_sid = self.register(
            ws, "split_row.csv",
            "Day,Amount,Principal,Fee,Debit,Tag,Line\n"
            "2090-04-03,-100.00,-80.00,-20.00,100.00,A,Principal\n",
        )
        coverage = {
            "checking": {"account": "Checking", "currency": "USD"},
            "savings": {"account": "Savings", "currency": "USD"},
        }
        decl_parts = self.source(
            csv_sid, series="checking",
            map={"date": "Day", "amount": "Amount"},
            parts=[{"column": "Principal", "set": {"affidavit_line": "Principal"}},
                   {"column": "Fee", "set": {"affidavit_line": "Fee"}}],
            set={"account": "Checking", "currency": "USD"},
        )
        decl_amount = self.source(
            csv_sid, series="savings",
            map={"date": "Day", "amount": "Amount", "affidavit_line": "Line"},
            select={"Tag": "A"},
            set={"account": "Savings", "currency": "USD"},
        )
        blocked_parts = self.report(ws, self.inventory(ws, [decl_parts, decl_amount], coverage=coverage))
        self.assertEqual(blocked_parts["reconciliation"]["status"], "blocked")
        self.assertEqual(blocked_parts["groups"], [])
        self.assertTrue(any("more than one inventory declaration" in p for p in blocked_parts["reconciliation"]["problems"]))

        # 2. Report-only second declaration on the same CSV row must also block.
        blocked_ro = self.report(ws, self.inventory(ws, [decl_parts, {**decl_amount, "use": "report-only"}], coverage=coverage))
        self.assertEqual(blocked_ro["reconciliation"]["status"], "blocked")
        self.assertEqual(blocked_ro["groups"], [])

        # 3. Amount (-100) + Debit (100) across two declarations on the same CSV row must block.
        ws2 = self.setup_report("court-matter", [
            ["A1", "2090-04-03", "Checking", "USD", "-100.00", "", "Principal", "alt_cols.csv", "row:1/col:Amount"],
            ["A2", "2090-04-03", "Savings", "USD", "-100.00", "", "Principal", "alt_cols.csv", "row:1/col:Debit"],
        ])
        alt_sid = self.register(
            ws2, "alt_cols.csv",
            "Day,Amount,Debit,Tag,Line\n"
            "2090-04-03,-100.00,100.00,A,Principal\n",
        )
        d_amount = self.source(
            alt_sid, series="checking",
            map={"date": "Day", "amount": "Amount", "affidavit_line": "Line"},
            set={"account": "Checking", "currency": "USD"},
        )
        d_debit = self.source(
            alt_sid, series="savings",
            map={"date": "Day", "debit": "Debit", "affidavit_line": "Line"},
            select={"Tag": "A"},
            set={"account": "Savings", "currency": "USD"},
        )
        blocked_alt = self.report(ws2, self.inventory(ws2, [d_amount, d_debit], coverage=coverage))
        self.assertEqual(blocked_alt["reconciliation"]["status"], "blocked")
        self.assertEqual(blocked_alt["groups"], [])
        self.assertTrue(any("more than one inventory declaration" in p for p in blocked_alt["reconciliation"]["problems"]))


    def test_windows_1252_original_reconciles_and_discovers_with_the_same_rows(self):
        ws = workspace.init(self.root / "cp1252", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text(
            "cp1252-book.csv",
            "id,date,account,currency,amount,kind,affidavit_line,description,source,locator\n"
            "A,2090-04-02,Sample,USD,-2.00,,Books,Café,windows.csv,row:1\n",
        )
        package_tables.import_table(ws, "accounting", "transactions", working, table="book", why="invented cp1252 ledger")
        original = self.root / "windows.csv"
        original.write_bytes("Day,Posted,Line,Memo\n2090-04-02,-2.00,Books,Café\n".encode("cp1252"))
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        discovered = self.report(ws)["reconciliation"]["discovery"]
        row = next(row for row in discovered["rows"] if row["row"] == "book/A")
        self.assertEqual(row["status"], "at_citation", row)
        self.assertEqual(row["unique_candidate"], sid + "#row:1/col:Posted")
        spec = self.source(
            sid,
            map={"date": "Day", "amount": "Posted", "affidavit_line": "Line", "description": "Memo"},
        )
        out = self.report(ws, self.inventory(ws, [spec], identify_by=["description"]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        self.assertEqual(out["groups"][0]["net"], "-2.00")
        self.assertEqual(out["reconciliation"]["matched"], 1)

    def test_identities_written_differently_are_one_identity(self):
        definition = {
            "date": "day", "unique_by": ["day", "amount"],
            "fields": {"day": {"type": "date", "format": "mdy", "required": True},
                       "amount": {"type": "decimal", "required": True}},
        }
        spec = {"sum": {"field": "amount"}}
        expected = [
            ("src-000000000000#row:1", {"day": "2090-04-02", "amount": "1.0"}, Decimal("1.0"), ["Amount"]),
            ("src-000000000000#row:2", {"day": "04/02/2090", "amount": "1.00"}, Decimal("1.00"), ["Amount"]),
        ]
        _, _, _, problems, _ = reconciliation._compare_rows(
            {"rows": []}, definition, spec, expected, [], "2090-04-01", "2090-04-30", [], [], {},
        )
        self.assertIn("A declared identity occurs more than once in the independent originals.", problems)

    def test_a_number_used_again_in_another_month_leaves_each_month_to_its_own_originals(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"reused-{profile}", profile)
                packages.install(ws, ROOT / "packages/accounting")
                book = self.text(
                    "reused-book.csv",
                    "id,date,account,currency,amount,transaction_id,affidavit_line,source,locator\n"
                    "A,2090-04-02,Sample,USD,2.00,V-1,Books,reused-april.csv,row:1\n"
                    "B,2090-05-02,Sample,USD,3.00,V-1,Books,reused-may.csv,row:1\n",
                )
                package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="invented ledger")
                header = "Date,Account,Currency,Amount,Transaction ID\n"
                months = {"2090-04": ("reused-april.csv", "2090-04-02,Sample,USD,2.00,V-1\n", "30", "2.00"),
                          "2090-05": ("reused-may.csv", "2090-05-02,Sample,USD,3.00,V-1\n", "31", "3.00")}
                mapping = {"date": "Date", "account": "Account", "currency": "Currency", "amount": "Amount", "transaction_id": "Transaction ID"}
                for month, (name, line, last, net) in months.items():
                    window = {"since": month + "-01", "until": month + "-" + last}
                    bank = self.register(ws, name, header + line)
                    spec = {"source": bank, "series": "sample", **window, "map": mapping}
                    out = self.run_report(ws, "monthly", self.plan(ws, "monthly", [spec], **window))
                    self.assertEqual((out["reconciliation"]["status"], [g["net"] for g in out["groups"]], out["issues"]),
                                     ("matched", [net], []), out["reconciliation"])

                # Without originals, a number used twice anywhere in the table is the only sign of a double entry. It is
                # named on the rows the report counts, never on another month's.
                ledger = self.run_report(ws, "monthly", since="2090-05-01", until="2090-05-31", ledger_only=True)
                self.assertEqual([(i["id"], i["reasons"]) for i in ledger["issues"]],
                                 [("book/B", ["Repeated declared key: account, currency, transaction_id."])])
                listed = package_reports.query(ws, "accounting", "transactions", since="2090-05-01", until="2090-05-31")
                self.assertEqual([i["id"] for i in listed["issues"]], ["book/B"])

    def test_one_number_on_two_rows_of_a_month_blocks_it_when_the_original_states_none(self):
        ws = self.ledger(
            "research-archive",
            "id,date,account,currency,amount,transaction_id,affidavit_line,source,locator\n"
            "A,2090-04-02,Sample,USD,2.00,V-1,Books,unnumbered.csv,row:1\n"
            "B,2090-04-03,Sample,USD,2.00,V-1,Books,unnumbered.csv,row:2\n",
        )
        bank = self.register(ws, "unnumbered.csv", "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,2.00\n2090-04-03,Sample,USD,2.00\n")
        out = self.run_report(ws, "monthly", self.plan(ws, "monthly", [{"source": bank, **self.WHOLE}]))
        self.assertEqual((out["reconciliation"]["status"], out["groups"]), ("blocked", []))
        self.assertIn("A declared identity occurs more than once in the analysis rows.", out["reconciliation"]["problems"])

    def test_a_split_payment_leaves_other_months_reports_alone(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"split-month-{profile}", profile)
                packages.install(ws, ROOT / "packages/accounting")
                book = self.text(
                    "split-month-book.csv",
                    "id,date,account,currency,amount,transaction_id,affidavit_line,source,locator\n"
                    "A,2090-04-02,Sample,USD,-6.75,V-1,Stock,split-april.csv,row:1/col:Stock\n"
                    "B,2090-04-02,Sample,USD,-1.50,V-1,Delivery,split-april.csv,row:1/col:Delivery\n"
                    "C,2090-05-02,Sample,USD,-3.00,V-2,Books,split-may.csv,row:1\n",
                )
                package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="invented ledger")
                april = self.register(ws, "split-april.csv", "Day,Posted,Stock,Delivery,Number\n2090-04-02,-8.25,-6.75,-1.50,V-1\n")
                may = self.register(ws, "split-may.csv", "Day,Posted,Line,Number\n2090-05-02,-3.00,Books,V-2\n")
                whole = {"date": "Day", "amount": "Posted", "transaction_id": "Number"}
                split = self.source(april, map=whole, parts=[{"column": "Stock", "set": {"affidavit_line": "Stock"}},
                                                             {"column": "Delivery", "set": {"affidavit_line": "Delivery"}}])
                window = {"since": "2090-05-01", "until": "2090-05-31"}
                plain = self.source(may, map={**whole, "affidavit_line": "Line"}, **window)
                for inventory, nets in ((self.inventory(ws, [split]), ["-1.50", "-6.75"]), (self.inventory(ws, [plain], **window), ["-3.00"])):
                    out = self.report(ws, inventory)
                    self.assertEqual((out["reconciliation"]["status"], sorted(g["net"] for g in out["groups"]), out["issues"]),
                                     ("matched", nets, []), out["reconciliation"])

    def test_split_components_through_a_verified_parent_posting(self):
        ws = workspace.init(self.root / "through-split", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        working = self.text(
            "split-working.csv",
            "id,Day,Number,Account,Currency,ParentPosted,Posted,Line,source,locator\n"
            "A,2090-04-02,V-1,Sample,USD,-8.25,-6.75,Stock,master.csv,row:1\n"
            "B,2090-04-02,V-1,Sample,USD,-8.25,-1.50,Delivery,master.csv,row:1\n",
        )
        package_tables.import_table(
            ws, "accounting", "transactions", working, table="book", why="invented split compilation",
            mapping={"date": "Day", "account": "Account", "currency": "Currency", "amount": "Posted",
                     "transaction_id": "Number", "affidavit_line": "Line"},
        )
        bank = self.register(
            ws, "split-parent.csv",
            "Day,Posted,Stock,Delivery,Number\n2090-04-02,-8.25,-6.75,-1.50,V-1\n",
        )
        master = self.register(
            ws, "master.csv",
            "Day,Posted,Number,Account,Currency,source,locator\n"
            "2090-04-02,-8.25,V-1,Sample,USD,split-parent.csv,row:1\n",
        )
        wrong = self.register(
            ws, "master-wrong.csv",
            "Day,Posted,Number,Account,Currency,source,locator\n"
            "2090-04-02,-8.26,V-1,Sample,USD,split-parent.csv,row:1\n",
        )
        split = self.source(
            bank,
            map={"date": "Day", "amount": "Posted", "transaction_id": "Number"},
            parts=[{"column": "Stock", "set": {"affidavit_line": "Stock"}},
                   {"column": "Delivery", "set": {"affidavit_line": "Delivery"}}],
        )
        via = {
            "source": master,
            "map": {"date": "Day", "amount": "Posted", "transaction_id": "Number",
                    "account": "Account", "currency": "Currency"},
            "join": {"Day": "Day", "Posted": "ParentPosted", "Number": "Number",
                     "Account": "Account", "Currency": "Currency"},
        }
        inv = self.inventory(ws, [split], identify_by=["transaction_id"], through=via)
        out = self.report(ws, inv)
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        rows = [row for group in out["groups"] for row in group["rows"]]
        self.assertEqual({row["original"]["at"] for row in rows}, {bank + "#row:1"})
        self.assertEqual({tuple(row["original"]["component_of"]["columns"]) for row in rows}, {("Posted",)})
        self.assertTrue(all(row["original"]["through"]["original"]["columns"] == ["Posted"] for row in rows))
        bad = self.report(ws, self.inventory(ws, [split], identify_by=["transaction_id"],
                                             through={**via, "source": wrong}))
        self.assertEqual(bad["reconciliation"]["status"], "blocked", bad)
        self.assertEqual(bad["groups"], [])

    def test_report_only_shared_native_place_has_distinct_internal_row_ids(self):
        ws = self.ledger(
            "research-archive",
            "id,date,account,currency,amount,affidavit_line,source,locator\n"
            "Z,2090-05-02,Sample,USD,1.00,Books,,\n",
        )
        sid = self.register(
            ws, "two-postings.txt",
            "2090-04-02 -8.25 Books\nIncreases: 0.00\nDecreases: 16.50\n",
        )
        entry = r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Posted>[-.\d]+) (?P<Line>\w+)"
        layout = {
            "entry": entry, "ignore": [],
            "controls": {"increases": r"Increases: (?P<value>[-.\d]+)",
                         "decreases": r"Decreases: (?P<value>[-.\d]+)"},
            "line_groups": {"additional_postings": [{"name": "second", "entry": entry}]},
        }
        source = self.source(sid, use="report-only", layout=layout)
        out = self.report(ws, self.inventory(ws, [source]))
        self.assertEqual(out["reconciliation"]["status"], "matched", out)
        rows = out["groups"][0]["rows"]
        self.assertEqual([row["id"] for row in rows], [sid + "#l1/posting:1", sid + "#l1/posting:2"])
        self.assertEqual({row["origin"] for row in rows}, {sid + "#l1"})
        self.assertTrue(all(row["original"] == {"at": sid + "#l1", "columns": ["Posted"], "use": "report-only"}
                            for row in rows))

    def test_provisional_publication_mismatch_keeps_supported_working_groups(self):
        ws = self.ledger(
            "research-archive",
            "id,date,account,currency,amount,source,locator\n"
            "A,2090-04-02,Sample,USD,2.25,bank.csv,row:1\n",
        )
        bank = self.register(ws, "bank.csv", "Date,Account,Currency,Amount\n2090-04-02,Sample,USD,2.25\n")
        printed = self.register(ws, "wrong-publication.csv", "Month,Unit,Account,Net\n2090-04,USD,Sample,9.99\n")
        publication = {"source": printed, "month": "Month", "unit": "Unit", "by": {"account": "Account"}, "net": "Net"}
        source = {"source": bank, **self.WHOLE}
        inv = self.plan(ws, "monthly", [source], publication=publication)
        blocked = self.run_report(ws, "monthly", inv)
        self.assertEqual((blocked["reconciliation"]["status"], blocked["groups"]), ("blocked", []))
        out = self.run_report(ws, "monthly", inv, provisional=True)
        self.assertEqual(out["reconciliation"]["status"], "provisional", out)
        self.assertEqual(out["reconciliation"]["publication"]["status"], "differs")
        self.assertEqual(out["groups"][0]["net"], "2.25")
        self.assertEqual(out["groups"][0]["supported"], {"count": 1, "net": "2.25"})
        self.assertEqual(out["reconciliation"]["support"][0]["supported_rows"], 1)


class MatchingOracleTests(unittest.TestCase):
    """The matcher against a second, independent statement of its rule, on thousands of invented ledgers."""

    SID = "src-0123456789ab"

    def setUp(self):
        self.definition = packages.capabilities(packages.check(ROOT / "packages/accounting"))["datasets"]["transactions"]
        self.spec = self.definition["reports"]["monthly"]

    def place(self, n):
        return f"{self.SID}#row:{n}"

    def original(self, n, day, cents, text):
        value = Decimal(cents) / 100
        fields = {"date": day, "account": "Sample", "currency": "USD", "amount": format(value, "f"), "description": text}
        return (self.place(n), fields, value, ["Amount"])

    def row(self, key, entry, pin=None, **changes):
        fields = {k: None for k in self.definition["fields"]}
        fields.update(entry[1])
        fields["category"] = changes.pop("category", None)
        fields.update(changes)
        refs = [{"column": "source", "sources": [self.SID], "at": pin, "status": "declared"}] if pin else []
        return {"id": f"book/{key}", "fields": fields, "references": refs}

    @staticmethod
    def described(fields, cents):
        return (fields["date"], fields["account"], fields["currency"], fields["description"] or "", cents)

    def oracle(self, rows, entries, named):
        """Every row in the window takes one entry that says the same thing, and every entry is taken once.
        A row that cites a line takes that line; rows that cite none share out what is left, like for like,
        and only where the inventory names the fields that identify an entry."""
        said = {at: self.described(fields, int(value * 100)) for at, fields, value, _ in entries}
        cited, uncited = {}, []
        for row in rows:
            fields = row["fields"]
            if not "2090-04-01" <= fields["date"] <= "2090-04-30":
                continue
            mine = self.described(fields, int(Decimal(fields["amount"]) * 100))
            if row["references"]:
                at = row["references"][0]["at"]
                if said.get(at) != mine or at in cited:
                    return False
                cited[at] = row["id"]
            elif not named:
                return False
            else:
                uncited.append(mine)
        return Counter(uncited) == Counter(text for at, text in said.items() if at not in cited)

    def test_matching_agrees_with_an_independent_oracle_and_never_supports_a_row_that_differs(self):
        rng = random.Random(20901130)
        days = ["2090-04-02", "2090-04-03", "2090-04-28"]
        outcomes = Counter()
        for trial in range(3000):
            entries = [self.original(n, rng.choice(days), rng.choice((-275, -275, -1250, 4000, 1)), rng.choice(("Transit", "Market")))
                       for n in range(1, rng.randrange(1, 8))]
            rows = [self.row(n, e, pin=e[0] if rng.random() < 0.4 else None, category=rng.choice(("Food", "Travel", None)))
                    for n, e in enumerate(entries, 1)]
            for _ in range(rng.choice((0, 0, 1, 1, 2))):  # nothing wrong, or one or two things
                fault = rng.choice(("cent", "sign", "day", "word", "drop", "repeat", "extra", "pin", "outside"))
                target = rng.randrange(len(rows)) if rows else None
                if fault == "extra" or target is None:
                    rows.append(self.row(f"x{len(rows)}", self.original(99, rng.choice(days), rng.choice((-275, 7)), "Transit")))
                elif fault == "drop":
                    rows.pop(target)
                elif fault == "repeat":
                    rows.append({**rows[target], "id": f"book/r{len(rows)}", "fields": dict(rows[target]["fields"])})
                elif fault == "pin":
                    rows[target]["references"] = [{"column": "source", "sources": [self.SID], "status": "declared",
                                                   "at": self.place(rng.randrange(1, len(entries) + 2))}]
                else:
                    fields = rows[target]["fields"]
                    cents = int(Decimal(fields["amount"]) * 100)
                    if fault == "cent":
                        fields["amount"] = format(Decimal(cents + rng.choice((-1, 1))) / 100, "f")
                    elif fault == "sign":
                        fields["amount"] = format(Decimal(-cents) / 100, "f")
                    elif fault == "day":
                        fields["date"] = rng.choice(days)
                    elif fault == "word":
                        fields["description"] = rng.choice(("Transit", "Market", "Grocer"))
                    else:
                        fields["date"] = "2090-05-01"
            rng.shuffle(rows)
            named = rng.random() < 0.75
            matched, missing, differing, problems, used = reconciliation._compare_rows(
                {"rows": rows}, self.definition, self.spec, entries, [], "2090-04-01", "2090-04-30", [],
                ["description"] if named else [], {})
            by_id = {row["id"]: row for row in rows}
            said = {at: self.described(fields, int(value * 100)) for at, fields, value, _ in entries}
            # A row marked as supported says what its entry says, and no entry supports two rows: this holds
            # whether or not the whole comparison passes, and it is what a provisional breakdown rests on.
            self.assertEqual(len({m["at"] for m in matched.values()}), len(matched))
            for rid, m in matched.items():
                fields = by_id[rid]["fields"]
                self.assertEqual(said[m["at"]], self.described(fields, int(Decimal(fields["amount"]) * 100)), (trial, rid))
            expected = self.oracle(rows, entries, named)
            self.assertEqual(not problems, expected, (trial, problems, differing, missing))
            carried = any(r["fields"]["category"] and "2090-04-01" <= r["fields"]["date"] <= "2090-04-30" for r in rows)
            if entries:  # the table's own category is the one field no original states
                self.assertEqual(used["not_compared"], ["category"] if carried else [])
            self.assertEqual("category" in used["not_compared"], carried)
            if expected:
                inside = [r for r in rows if "2090-04-01" <= r["fields"]["date"] <= "2090-04-30"]
                self.assertEqual((len(matched), missing, differing), (len(inside), [], []))
                self.assertEqual(sum(int(Decimal(r["fields"]["amount"]) * 100) for r in inside), sum(int(v * 100) for _, _, v, _ in entries))
            else:
                self.assertTrue(missing or differing)
            outcomes[expected] += 1
        self.assertGreater(min(outcomes.values()), 500, outcomes)  # both outcomes are well exercised
