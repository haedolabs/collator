"""Property components, dated stock, and transfer legs on invented records."""
import csv
from decimal import Decimal, localcontext
import json
from pathlib import Path
import tempfile
import unittest

from collator import ROOT, financial_chronology, financial_series, package_tables, packages, property_tracing
from collator import records, relations, sources, tables, workspace
from _helpers import TempCache


FINANCE = "financial-chronology"
USD = "USD"
APRIL = "2091-04-"


class PropertyTracingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        self.root = Path(temp.name)
        self.ws = workspace.init(self.root / "archive", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)

    def take(self, dataset, rows, *, package=FINANCE):
        file = self.root / (dataset + ".csv")
        with file.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(key for row in rows for key in row)))
            writer.writeheader()
            writer.writerows(rows)
        return package_tables.import_table(self.ws, package, dataset, file, table=dataset, why="invented property record")

    def item(self, *names, **fields):
        self.take("items", [dict(id=name, item=name, kind="asset", title=name, **fields) for name in names])

    @staticmethod
    def balance(key, account, day, amount, **fields):
        return dict(id=key, account=account, date=APRIL + day, balance=amount, currency=USD, kind="asset", **fields)

    @staticmethod
    def post(key, account, day, amount, **fields):
        return dict(id=key, account=account, date=APRIL + day, amount=amount, currency=USD, **fields)

    @staticmethod
    def part(key, basis, kind, day, amount, classification, *, item="reserve", **fields):
        return {
            "id": key, "attribution": key, "item": item, "basis": basis, "kind": kind, "date": APRIL + day,
            "amount": amount, "classification": classification, "currency": USD, "review": "reviewed",
            "reviewer": "Elm", **fields,
        }

    def mixed(self, extra=()):
        self.item("reserve", opened=APRIL + "01")
        self.take("balances", [self.balance("seed", "reserve", "01", "30000")], package="accounting")
        self.take("transactions", [
            self.post("wages", "reserve", "03", "", credit="10000", debit="0"),
            self.post("cash", "reserve", "05", "-8000"),
        ], package="accounting")
        self.take("component_attributions", [
            self.part("initial", "balances/seed", "opening", "01", "30000", "premarital"),
            self.part("earnings", "transactions/wages", "contribution", "03", "10000", "wages"),
            *extra,
        ])

    def project(self, day="30", **kwargs):
        return financial_chronology.project(self.ws, {"as_of": APRIL + day, "currency": USD, **kwargs})

    def trace(self, day="30", item="reserve", **kwargs):
        return next(row for row in self.project(day, **kwargs)["property_traces"] if row["item"] == item)

    @staticmethod
    def amounts(trace):
        return {part["classification"]: part["amount"] for part in trace["components"]}

    def test_unattributed_withdrawal_loses_the_split_not_the_balance(self):
        self.mixed()
        earlier = self.trace("04")
        self.assertEqual((earlier["amount"], earlier["unresolved_amount"], earlier["state"]), ("40000", "0", "known"))
        self.assertEqual(self.amounts(earlier), {"premarital": "30000", "wages": "10000"})
        result = self.trace("05")
        self.assertEqual((result["amount"], result["unresolved_amount"], result["state"]), ("32000", "32000", "unresolved"))
        self.assertEqual(self.amounts(result), {"premarital": None, "wages": None})
        self.assertEqual(result["observation_date"], APRIL + "01")
        self.assertEqual(result["basis"], "balance_and_movements")
        self.assertEqual([m["kind"] for m in result["movements"]], ["balance", "contribution", "withdrawal"])
        self.assertTrue(all("transactions/cash" in [o["id"] for o in p["origins"]] for p in result["components"]))
        self.assertTrue(all(o["origin"] and o["source_sha256"] for o in result["origins"]))

    def test_reviewed_scenarios_are_separate_date_scoped_and_never_create_movements(self):
        self.mixed([
            self.part("spend-wages", "transactions/cash", "withdrawal", "06", "8000", "wages",
                      scenario="earnings first", until=APRIL + "12"),
            self.part("spend-seed", "transactions/cash", "withdrawal", "06", "8000", "premarital", scenario="seed first"),
            self.part("pending", "transactions/cash", "withdrawal", "06", "8000", "premarital", review="pending", scenario="draft"),
            self.part("unsigned", "transactions/cash", "withdrawal", "06", "8000", "wages", reviewer="", scenario="unsigned"),
        ])
        self.assertEqual(self.trace("05", scenario="earnings first")["unresolved_amount"], "32000")
        self.assertEqual(self.trace("12", scenario="earnings first")["unresolved_amount"], "32000")
        self.assertEqual(self.trace("06")["unresolved_amount"], "32000")
        for scenario, expected in (("earnings first", {"premarital": "30000", "wages": "2000"}),
                                   ("seed first", {"premarital": "22000", "wages": "10000"})):
            with self.subTest(scenario=scenario):
                trace = self.trace("06", scenario=scenario)
                self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("scenario", "32000", "0"))
                self.assertEqual(self.amounts(trace), expected)
                self.assertTrue(all(part["state"] == "scenario" for part in trace["components"]))
                self.assertEqual(len(trace["movements"]), 3)
                self.assertEqual(trace["movements"][-1]["attributions"][0]["scenario"], scenario)
        for scenario in ("draft", "unsigned"):
            self.assertEqual(self.trace("06", scenario=scenario)["unresolved_amount"], "32000")

    def test_known_transfer_uses_both_dated_legs_and_propagates_only_reviewed_funds(self):
        self.item("reserve", "vault")
        self.take("balances", [self.balance("a", "reserve", "01", "100")], package="accounting")
        self.take("transactions", [self.post("out", "reserve", "02", "-40"), self.post("in", "vault", "04", "40", kind="opening")],
                  package="accounting")
        self.take("component_attributions", [
            self.part("seed", "balances/a", "opening", "01", "100", "contributed"),
            self.part("part", "transactions/out", "transfer_out", "02", "40", "contributed"),
        ])
        link = relations.relate(self.ws, "transfer_pair", "transactions/out", "transactions/in", why="invented paired records",
                                lead=True)
        before = self.project("04")
        incoming = next(r for r in before["property_traces"] if r["item"] == "vault")
        self.assertEqual(incoming["unresolved_amount"], "40")
        self.assertIsNone(incoming["movements"][-1]["pair"])
        relations.confirm(self.ws, link["id"], why="checked both invented legs")
        self.assertNotIn("transactions/in", json.dumps(self.trace("03")))
        after = self.project("04")
        self.assertNotEqual(before["provenance"]["input_sha256"], after["provenance"]["input_sha256"])
        for trace, amount in zip(after["property_traces"], ("60", "40")):
            self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("known", amount, "0"))
            pair = trace["movements"][-1]["pair"]
            self.assertEqual((pair["from"]["date"], pair["to"]["date"]), (APRIL + "02", APRIL + "04"))
            self.assertEqual((pair["from"]["amount"], pair["to"]["amount"]), ("-40", "40"))
            self.assertTrue({"transactions/in", "transactions/out"} <= {row["id"] for row in trace["components"][0]["origins"]})

    def test_register_and_asset_lifetimes_exclude_inactive_stock_in_both_projections(self):
        self.item("reserve")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        self.take("accounts", [
            dict(id="usd", account="reserve", currency="USD", type="savings", statement_sign="1",
                 opened="4/3/2091", closed="4/8/2091"),
            dict(id="eur", account="reserve", currency="EUR", type="savings", statement_sign="1",
                 opened="4/1/2091", closed="4/4/2091"),
        ], package="statement-ledger")
        self.take("balances", [self.balance("old", "reserve", "01", "1000"), self.balance("new", "reserve", "04", "100")],
                  package="accounting")
        for day, state, amount in (("02", "not_yet_held", None), ("03", "unknown", None),
                                   ("07", "unresolved", "100"), ("08", "no_longer_held", None)):
            with self.subTest(day=day):
                projected = self.project(day)
                trace = projected["property_traces"][0]
                self.assertEqual((trace["state"], trace["amount"]), (state, amount))
                if state in ("not_yet_held", "no_longer_held"):
                    self.assertIsNone(projected["items"][0]["value"]["amount"])
                    self.assertEqual(projected["totals"]["values"], [])
                    self.assertEqual(projected["totals"]["net"], [])
                self.assertIn("accounts/usd", [o["id"] for o in trace["origins"]])
                self.assertNotIn("accounts/eur", json.dumps(trace))
        series = financial_series.series(self.ws, {"start": APRIL + "02", "end": APRIL + "08", "currency": USD, "interval": "day"})
        self.assertEqual([p["totals"]["assets"]["amount"] for p in series["points"]],
                         [None, None, "100", "100", "100", "100", None])
        self.assertEqual(series["points"][-1]["items"], [])
        self.assertIn("statement-ledger.accounts", series["coverage"]["datasets"])

    def test_sale_price_is_not_the_holding_or_cash_in_an_unidentified_proceeds_account(self):
        self.item("press", acquired=APRIL + "02")
        self.take("balances", [self.balance("value", "press", "02", "80")], package="accounting")
        self.take("transfers", [dict(id="sale", transfer="sold-press", item="press", component="whole", party="Pine",
                                     date=APRIL + "10", kind="sale", currency=USD, amount="95")])
        self.take("component_attributions", [
            self.part("proceeds", "transfers/sale", "sale", "10", "55", "capital", item="press")])
        self.assertEqual(self.trace("01", item="press")["state"], "not_yet_held")
        self.assertEqual(self.trace("09", item="press")["amount"], "80")
        sold = self.trace("10", item="press")
        self.assertEqual((sold["state"], sold["amount"], sold["unresolved_amount"]), ("no_longer_held", None, None))
        self.assertEqual((sold["movements"][-1]["kind"], sold["movements"][-1]["amount"]), ("sale", "95"))
        self.assertEqual(sold["movements"][-1]["attributions"][0]["amount"], "55")
        self.assertEqual(sold["movements"][-1]["unresolved_amount"], "40")
        spanning = financial_series.series(self.ws, {"start": APRIL + "09", "end": APRIL + "10", "interval": "day", "currency": USD})
        self.assertNotIn("transfers/sale", json.dumps(spanning["points"][0]))
        self.assertEqual(spanning["points"][0]["totals"]["assets"]["amount"], "80")
        series = financial_series.series(self.ws, {"start": APRIL + "11", "end": APRIL + "12", "interval": "day", "currency": USD})
        self.assertFalse(series["events"])
        self.assertIn("transfers/sale", [origin["id"] for origin in series["provenance"]["inputs"]])
        self.assertTrue(all(point["totals"]["assets"]["count"] == 0 for point in series["points"]))

    def test_appreciation_divides_the_change_not_the_entire_new_appraisal(self):
        self.item("reserve")
        self.take("balances", [self.balance("start", "reserve", "01", "800"), self.balance("appraisal", "reserve", "07", "900")],
                  package="accounting")
        self.take("component_attributions", [
            self.part("principal", "balances/start", "balance", "01", "800", "principal"),
            self.part("reviewed-gain", "balances/appraisal", "appreciation", "07", "60", "growth", scenario="growth case"),
            self.part("excess", "balances/appraisal", "appreciation", "07", "110", "growth", scenario="overlap"),
        ])
        self.assertEqual(self.trace("07")["unresolved_amount"], "900")
        growth = self.trace("07", scenario="growth case")
        self.assertEqual((growth["amount"], growth["unresolved_amount"], growth["movements"][-1]["value_change"]),
                         ("900", "40", "100"))
        self.assertEqual(self.amounts(growth), {"growth": "60", "principal": "800"})
        self.assertEqual(self.trace("07", scenario="overlap")["movements"][-1]["state"], "attribution_exceeds_change")
        self.assertEqual(growth["movements"][-1]["unresolved_amount"], "40")

    def test_opening_is_explicit_and_selected_component_decision_has_its_own_date(self):
        self.item("reserve", "other")
        self.take("transactions", [
            self.post("capital", "reserve", "01", "30000", kind="opening"),
            self.post("wages", "reserve", "01", "10000"),
            self.post("withdrawal", "reserve", "05", "-8000"),
            self.post("first-credit", "other", "01", "30000"),
        ], package="accounting")
        self.take("component_attributions", [
            self.part("seed", "transactions/capital", "opening", "01", "30000", "", component="seed"),
            self.part("job", "transactions/wages", "contribution", "01", "10000", "wages"),
        ])
        self.take("classifications", [
            dict(id="seed", decision="capital-class", item="reserve", component="seed", classification="premarital",
                 date=APRIL + "03", posture="reviewed", reviewer="Oak"),
        ])
        self.assertIsNone(self.trace("05", item="other")["amount"])
        self.assertEqual(self.trace("02")["unresolved_amount"], "30000")
        selected = {"classifications": ["capital-class"]}
        before = self.trace("04", selected=selected)
        self.assertEqual((before["observation"], before["basis"]), ("transactions/capital", "opening_and_movements"))
        self.assertEqual(self.amounts(before), {"premarital": "30000", "wages": "10000"})
        attribution = before["movements"][0]["attributions"][0]
        self.assertEqual((attribution["reviewed_on"], attribution["date"]), (APRIL + "01", APRIL + "03"))
        self.assertEqual(self.trace("05", selected=selected)["unresolved_amount"], "32000")

    def test_competing_observations_overlapping_parts_and_an_unplaceable_debit(self):
        self.item("reserve")
        self.take("balances", [self.balance("a", "reserve", "01", "100"), self.balance("b", "reserve", "01", "105")],
                  package="accounting")
        self.take("component_attributions", [
            self.part("one", "balances/a", "opening", "01", "70", "capital"),
            self.part("two", "balances/a", "opening", "01", "30", "capital", component="tranche"),
        ])
        self.assertIsNone(self.trace("01")["amount"])
        earlier = self.trace("01", selected={"values": ["balances/a"]})
        self.assertEqual((earlier["amount"], earlier["unresolved_amount"]), ("100", "100"))
        self.assertEqual(earlier["movements"][0]["state"], "conflicting_attributions")
        self.take("transactions", [dict(id="undated", account="reserve", date="not recorded", currency=USD, amount="-10")],
                  package="accounting")
        self.assertIsNone(self.trace("30", selected={"values": ["balances/a"]})["amount"])

    def test_mismatched_transfer_attribution_does_not_become_a_component_at_the_other_bank(self):
        self.item("reserve", "vault")
        self.take("balances", [self.balance("start", "reserve", "01", "100"), self.balance("zero", "vault", "01", "0")],
                  package="accounting")
        self.take("transactions", [self.post("out", "reserve", "02", "-75"), self.post("in", "vault", "02", "75")],
                  package="accounting")
        self.take("component_attributions", [
            self.part("opening", "balances/start", "opening", "01", "100", "principal"),
            self.part("wrong", "transactions/out", "transfer_out", "02", "75", "growth"),
        ])
        relations.relate(self.ws, "transfer_pair", "transactions/out", "transactions/in", why="two invented postings")
        for trace in self.project("02")["property_traces"]:
            self.assertEqual(trace["movements"][-1]["state"], "conflicting_pair_attributions")
            self.assertEqual(trace["amount"], trace["unresolved_amount"])
            self.assertTrue(all(part["amount"] is None for part in trace["components"]))

    def test_a_withheld_review_does_not_hide_an_independently_permitted_whole(self):
        self.mixed()
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "component_attributions/earnings", ["restricted"], why="private invented classification")
        trace = self.trace("05", boundary="local")
        self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("withheld", "32000", "32000"))
        self.assertEqual(trace["components"], [])
        self.assertNotIn("component_attributions/earnings", json.dumps(trace))

    def test_non_evidence_cannot_close_an_item_or_supply_its_components(self):
        self.item("reserve")
        self.take("balances", [self.balance("start", "reserve", "01", "100")], package="accounting")
        self.take("component_attributions", [self.part("annotation", "balances/start", "balance", "01", "100", "private theory")])
        self.take("transfers", [dict(id="annotation", transfer="possible-sale", item="reserve", component="whole",
                                     party="Elm", date=APRIL + "06", kind="sale", amount="120", currency=USD)])
        for rid in ("transfers/annotation", "component_attributions/annotation"):
            records.set_fences(self.ws, rid, ["notes"], why="invented notes, not evidence")
        trace = self.trace("07")
        self.assertEqual((trace["amount"], trace["unresolved_amount"]), ("100", "100"))
        self.assertNotIn("annotation", json.dumps(trace))

    def test_a_binding_constant_is_not_closure_evidence_or_a_review_of_a_withdrawal(self):
        self.mixed([self.part("decision", "transactions/cash", "withdrawal", "05", "8000", "wages", scenario="alternative")])
        package_tables.bind(self.ws, FINANCE, "component_attributions", "component_attributions",
                            constants={"reviewer": "Elm"}, why="invented column default")
        trace = self.trace("06", scenario="alternative")
        self.assertEqual(trace["unresolved_amount"], "32000")
        self.assertEqual(trace["movements"][-1]["state"], "review_required")
        package_tables.bind(self.ws, FINANCE, "items", "items", constants={"closed": APRIL + "07"},
                            why="invented unsubstantiated date")
        later = self.trace("08")
        self.assertEqual((later["state"], later["amount"], later["lifetime"]["until"]), ("unresolved_lifetime", None, None))

    def test_hidden_transfer_leg_and_pair_identity_never_enter_a_trace(self):
        self.item("reserve", "vault")
        self.take("balances", [self.balance("start", "reserve", "01", "100"), self.balance("zero", "vault", "01", "0")],
                  package="accounting")
        self.take("transactions", [self.post("out", "reserve", "02", "-40"), self.post("private-leg", "vault", "03", "40")],
                  package="accounting")
        pair = relations.relate(self.ws, "transfer_pair", "transactions/out", "transactions/private-leg", why="invented pair")
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "transactions/private-leg", ["restricted"], why="private invented posting")
        result = self.project("04", boundary="ai")
        self.assertTrue(all(trace["state"] == "withheld" for trace in result["property_traces"]))
        self.assertNotIn("private-leg", json.dumps(result))
        self.assertNotIn(pair["id"], json.dumps(result))

    def test_out_of_scope_stock_does_not_mask_other_holdings_and_conflicting_bounds_stay_unknown(self):
        self.take("items", [
            dict(id="sold", item="sold", kind="asset", title="Sold press", disposed=APRIL + "04"),
            dict(id="active", item="active", kind="asset", title="Active reserve"),
            dict(id="bad", item="bad", kind="asset", title="Conflicting record", acquired=APRIL + "05", disposed=APRIL + "02"),
        ])
        self.take("balances", [self.balance("one", "sold", "01", "30"), self.balance("two", "active", "01", "7"),
                               self.balance("three", "bad", "01", "5")], package="accounting")
        projected = self.project("10")
        self.assertEqual(next(t for t in projected["property_traces"] if t["item"] == "bad")["state"], "unresolved_lifetime")
        total = projected["totals"]["values"][0]
        self.assertEqual((total["amount"], total["known_amount"], total["unknown_count"]), (None, "7", 1))
        self.assertEqual({i["item"] for i in total["items"]}, {"active", "bad"})

    def test_fences_precede_joins_and_scenario_arithmetic(self):
        self.mixed([self.part("held-choice", "transactions/cash", "withdrawal", "05", "8000", "private classification",
                              scenario="held method")])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "transactions/cash", ["restricted"], why="private invented posting")
        records.set_fences(self.ws, "component_attributions/held-choice", ["restricted"], why="private invented decision")
        for boundary in ({"boundary": "ai"}, {"for_export": True}):
            output = self.project("05", **boundary)
            trace = output["property_traces"][0]
            self.assertEqual((trace["state"], trace["amount"], trace["components"]), ("withheld", None, []))
            for secret in ("transactions/cash", "private classification", "component_attributions/held-choice", "held method"):
                self.assertNotIn(secret, json.dumps(output))

    def test_old_manifest_missing_optional_fields_and_binding_and_exact_extremes(self):
        self.ws = workspace.init(self.root / "older", "court-matter")
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "tests/finance-0.2.0/financial-chronology.json")
        self.item("reserve")
        huge = "1" + "0" * 45
        self.take("balances", [self.balance("original", "reserve", "01", huge + ".01")], package="accounting")
        self.take("transactions", [self.post("credit", "reserve", "02", ".02")], package="accounting")
        self.take("classifications", [
            dict(id="basis", decision="class-seed", item="reserve", component="whole", classification="capital",
                 posture="reviewed", date=APRIL + "01", reviewer="Elm"),
        ])
        with localcontext() as ctx:
            ctx.prec = 3
            projected = self.project("02", selected={"classifications": ["class-seed"]})
        trace = projected["property_traces"][0]
        self.assertEqual((trace["amount"], trace["unresolved_amount"]), (huge + ".03", "0.02"))
        self.assertEqual(self.amounts(trace), {"capital": huge + ".01"})
        self.assertNotIn("financial-chronology.component_attributions", projected["coverage"]["datasets"])

    def test_binding_constants_rejected_even_when_rows_carry_references(self):
        note = self.root / "statement.txt"
        note.write_text("Invented account summary.\n", encoding="utf-8")
        sid = sources.add_paths(self.ws, [note]).added[0]["id"]

        def import_referenced(package, dataset, table, rows, *, constants):
            path = self.root / (table + ".csv")
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
                writer.writeheader()
                writer.writerows(rows)
            schema = tables.infer(rows)
            schema["rests_on"] = [{"source": "src"}]
            tables.add_table(self.ws, path, name=table, schema=schema, why="invented referenced table")
            package_tables.bind(self.ws, package, dataset, table, constants=constants, why="invented constant binding")

        import_referenced(
            FINANCE, "items", "ref_items",
            [dict(id="R1", item="reserve", kind="asset", title="Reserve", src=sid + "#l1")],
            constants={"closed": APRIL + "07"},
        )
        self.take("balances", [self.balance("b1", "reserve", "01", "8000")], package="accounting")
        import_referenced(
            FINANCE, "component_attributions", "ref_parts",
            [dict(id="P1", attribution="p1", item="reserve", basis="balances/b1", kind="opening",
                  date=APRIL + "01", amount="8000", classification="premarital", currency=USD, src=sid + "#l1")],
            constants={"review": "reviewed", "reviewer": "ForgedReviewer"},
        )
        before_closure = self.trace("06")
        self.assertEqual(before_closure["state"], "unresolved_lifetime")
        self.assertIsNone(before_closure["amount"])
        self.assertTrue(before_closure["lifetime"]["conflict"])
        self.assertIsNone(before_closure["lifetime"]["until"])

        # Clear the item closure constant so the attribution review constant is checked in isolation.
        package_tables.bind(self.ws, FINANCE, "items", "ref_items", constants={}, why="remove closure constant")
        at_six = self.trace("06")
        self.assertEqual((at_six["state"], at_six["amount"], at_six["unresolved_amount"]), ("unresolved", "8000", "8000"))
        self.assertEqual(at_six["components"], [])
        self.assertEqual(at_six["movements"][0]["state"], "review_required")

        # Referenced transfers with constant review cannot retire an item as a whole sale.
        import_referenced(
            FINANCE, "transfers", "ref_transfers",
            [dict(id="T1", transfer="sale-ref", item="reserve", component="whole", party="Cedar",
                  date=APRIL + "06", kind="sale", amount="8000", currency=USD, src=sid + "#l1")],
            constants={"review": "verified"},
        )
        after_sale = self.trace("08")
        self.assertEqual((after_sale["state"], after_sale["amount"]), ("unresolved", "8000"))
        self.assertEqual(after_sale["lifetime"]["state"], "in_scope")

        # Referenced statement-ledger.accounts with constant closure still conflict lifetime.
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        import_referenced(
            "statement-ledger", "accounts", "ref_accounts",
            [dict(id="A1", account="reserve", currency=USD, type="savings", statement_sign="1", src=sid + "#l1")],
            constants={"closed": "4/7/2091"},
        )
        after_acct = self.trace("08")
        self.assertTrue(after_acct["lifetime"]["conflict"])
        self.assertEqual(after_acct["state"], "unresolved_lifetime")

    def test_misfit_accounts_unplaceable_attributions_and_unplaceable_transfers_fail_closed(self):
        self.item("reserve")
        self.take("balances", [self.balance("b1", "reserve", "01", "10000")], package="accounting")
        self.take("classifications", [
            dict(id="c1", decision="d1", item="reserve", component="whole", classification="marital",
                 posture="ordered", date=APRIL + "01"),
        ])
        # (a) Unreadable-date component_attributions row must remain in issues and block known traces.
        self.take("component_attributions", [
            self.part("bad-date", "balances/b1", "opening", "01", "5000", "nonmarital", date="not-a-date"),
        ])
        projected = self.project("10", selected={"classifications": ["d1"]})
        self.assertEqual(projected["coverage"]["datasets"]["financial-chronology.component_attributions"]["issues"], 1)
        self.assertIn("invalid_component_attribution", {issue["code"] for issue in projected["issues"]})
        trace = projected["property_traces"][0]
        self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("unresolved", "10000", "10000"))
        self.assertEqual(trace["components"], [])

        # (b) Misfit statement-ledger.accounts row must remain in issues and make lifetimes unknown/conflicted.
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        bad_accounts = self.root / "bad_accounts.csv"
        bad_accounts.write_text(
            "id,account,currency,type,statement_sign,opened,closed\n"
            "M1,reserve,USD,savings,1,4/1/2091,4/2/2091,EXTRA_CELL\n",
            encoding="utf-8",
        )
        package_tables.import_table(self.ws, "statement-ledger", "accounts", bad_accounts,
                                    table="accounts", why="invented misfit account row")
        projected = self.project("10", selected={"classifications": ["d1"]})
        self.assertEqual(projected["coverage"]["datasets"]["statement-ledger.accounts"]["issues"], 1)
        self.assertIn("invalid_account", {issue["code"] for issue in projected["issues"]})
        self.assertTrue(projected["items"][0]["lifetime"]["conflict"])
        self.assertEqual(projected["items"][0]["lifetime"]["state"], "unresolved_lifetime")
        self.assertIsNone(projected["items"][0]["value"]["amount"])
        self.assertEqual((projected["property_traces"][0]["state"], projected["property_traces"][0]["amount"]), ("unknown", None))
        series = financial_series.series(self.ws, {"start": APRIL + "01", "end": APRIL + "10", "currency": USD, "interval": "range"})
        self.assertEqual(series["coverage"]["datasets"]["statement-ledger.accounts"]["issues"], 1)
        self.assertIsNone(series["points"][0]["totals"]["assets"]["amount"])

        # (c) Unplaceable-date whole-sale transfer in a fresh workspace must invalidate item value and stock totals.
        self.ws = workspace.init(self.root / "unplaced-transfer", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)
        self.item("press")
        self.take("balances", [self.balance("v1", "press", "01", "80")], package="accounting")
        self.take("transfers", [
            dict(id="s1", transfer="sale-bad", item="press", component="whole", party="Pine",
                 date="Spring 2091", kind="sale", currency=USD, amount="95"),
        ])
        projected = self.project("10")
        self.assertTrue(projected["items"][0]["lifetime"]["conflict"])
        self.assertEqual(projected["items"][0]["lifetime"]["state"], "unresolved_lifetime")
        self.assertIsNone(projected["items"][0]["value"]["amount"])
        self.assertIsNone(projected["totals"]["values"][0]["amount"])
        self.assertEqual((projected["property_traces"][0]["state"], projected["property_traces"][0]["amount"]), ("unknown", None))
        series = financial_series.series(self.ws, {"start": APRIL + "01", "end": APRIL + "10", "currency": USD, "interval": "range"})
        self.assertIsNone(series["points"][0]["items"][0]["value"]["amount"])
        self.assertIsNone(series["points"][0]["totals"]["assets"]["amount"])

    def test_whole_item_classification_never_fills_partial_or_overwrites_pending_components(self):
        # (1) Partial same-class attribution + whole-item classification must leave remainder unresolved.
        self.item("reserve")
        self.take("balances", [self.balance("b1", "reserve", "01", "10000")], package="accounting")
        self.take("classifications", [
            dict(id="c1", decision="d1", item="reserve", component="whole", classification="marital",
                 posture="ordered", date=APRIL + "01"),
        ])
        self.take("component_attributions", [
            self.part("p1", "balances/b1", "balance", "01", "4000", "marital"),
        ])
        trace = self.trace("01", selected={"classifications": ["d1"]})
        self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("unresolved", "10000", "6000"))
        self.assertEqual(self.amounts(trace), {"marital": "4000"})

        # (2) Pending component attribution + whole-item classification must stay unresolved.
        self.ws = workspace.init(self.root / "pending-part", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)
        self.item("reserve")
        self.take("balances", [self.balance("b1", "reserve", "01", "10000")], package="accounting")
        self.take("classifications", [
            dict(id="c1", decision="d1", item="reserve", component="whole", classification="marital",
                 posture="ordered", date=APRIL + "01"),
        ])
        self.take("component_attributions", [
            self.part("p1", "balances/b1", "balance", "01", "6000", "nonmarital", review="pending"),
        ])
        trace = self.trace("01", selected={"classifications": ["d1"]})
        self.assertEqual((trace["state"], trace["amount"], trace["unresolved_amount"]), ("unresolved", "10000", "10000"))
        self.assertEqual(trace["components"], [])
        self.assertEqual(trace["movements"][0]["state"], "review_required")

        # (3) Direct _Balance.classify guards: None entries, partial known != whole, zero whole, prior attribution.
        origin = {"package": FINANCE, "dataset": "classifications", "id": "classifications/c1"}
        obs = {"classification": "marital", "posture": "ordered", "review": "", "origin": origin}

        bal_none = property_tracing._Balance()
        bal_none.whole = Decimal("8000")
        bal_none.amounts = {"marital": None}
        bal_none.classify(obs, [])
        self.assertEqual(bal_none.amounts, {"marital": None})

        bal_partial = property_tracing._Balance()
        bal_partial.whole = Decimal("10000")
        bal_partial.amounts = {"marital": Decimal("4000")}
        bal_partial.classify(obs, [])
        self.assertEqual(bal_partial.amounts, {"marital": Decimal("4000")})

        bal_zero = property_tracing._Balance()
        bal_zero.whole = Decimal("0")
        bal_zero.classify(obs, [])
        self.assertEqual(bal_zero.amounts, {})

        bal_pending = property_tracing._Balance()
        bal_pending.whole = Decimal("10000")
        bal_pending.attributed = True
        bal_pending.classify(obs, [])
        self.assertEqual(bal_pending.amounts, {})

    def test_sale_reversals_do_not_retire_items_and_flag_reversed_sales_conflicted(self):
        # (1) Same-day sale + sale reversal must conflict instead of retiring as no_longer_held.
        self.item("press")
        self.take("balances", [self.balance("v1", "press", "01", "80")], package="accounting")
        self.take("transfers", [
            dict(id="s1", transfer="sale-1", item="press", component="whole", party="Pine",
                 date=APRIL + "05", kind="sale", currency=USD, amount="95", reverses=""),
            dict(id="r1", transfer="rev-1", item="press", component="whole", party="Pine",
                 date=APRIL + "05", kind="sale", currency=USD, amount="95", reverses="sale-1"),
        ])
        before = self.project("04")
        self.assertEqual((before["items"][0]["lifetime"]["state"], before["items"][0]["value"]["amount"]), ("in_scope", "80"))
        after = self.project("10")
        self.assertTrue(after["items"][0]["lifetime"]["conflict"])
        self.assertEqual(after["items"][0]["lifetime"]["state"], "unresolved_lifetime")
        self.assertIsNone(after["items"][0]["value"]["amount"])
        self.assertEqual(after["property_traces"][0]["state"], "unresolved_lifetime")

        # (2) Later kind="reversal" row reversing a sale also conflicts from its date onward.
        self.ws = workspace.init(self.root / "later-rev", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)
        self.item("press")
        self.take("balances", [self.balance("v1", "press", "01", "80")], package="accounting")
        self.take("transfers", [
            dict(id="s1", transfer="sale-1", item="press", component="whole", party="Pine",
                 date=APRIL + "05", kind="sale", currency=USD, amount="95", reverses=""),
            dict(id="r2", transfer="rev-2", item="press", component="whole", party="Pine",
                 date=APRIL + "07", kind="reversal", currency=USD, amount="95", reverses="sale-1"),
        ])
        after = self.project("10")
        self.assertTrue(after["items"][0]["lifetime"]["conflict"])
        self.assertEqual(after["items"][0]["lifetime"]["state"], "unresolved_lifetime")

        # (3) Standalone sale reversal (reverses != "") is never a whole_sale and flags conflict.
        self.ws = workspace.init(self.root / "standalone-rev", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)
        self.item("press")
        self.take("balances", [self.balance("v1", "press", "01", "80")], package="accounting")
        self.take("transfers", [
            dict(id="r3", transfer="rev-only", item="press", component="whole", party="Pine",
                 date=APRIL + "05", kind="sale", currency=USD, amount="95", reverses="earlier-sale"),
        ])
        after = self.project("10")
        self.assertTrue(after["items"][0]["lifetime"]["conflict"])
        self.assertEqual(after["items"][0]["lifetime"]["state"], "unresolved_lifetime")

    def test_multi_hop_transfer_pair_conflict_propagates_to_fixed_point(self):
        # Verify real end-to-end traces (no mocks) propagate multi-hop cascades A -> B -> C -> D.
        self.item("a", "b", "c", "d")
        self.take("balances", [
            self.balance("ba", "a", "01", "100"), self.balance("bb", "b", "01", "0"),
            self.balance("bc", "c", "01", "0"), self.balance("bd", "d", "01", "0"),
        ], package="accounting")
        self.take("transactions", [
            self.post("out1", "a", "02", "-100"), self.post("in1", "b", "02", "100"),
            self.post("out2", "b", "03", "-100"), self.post("in2", "c", "03", "100"),
            self.post("out3", "c", "04", "-100"), self.post("in3", "d", "04", "100"),
        ], package="accounting")
        self.take("component_attributions", [
            self.part("seed-a", "balances/ba", "opening", "01", "100", "growth", item="a"),
            self.part("leg1", "transactions/out1", "transfer_out", "02", "100", "principal", item="a"),
            self.part("leg2", "transactions/out2", "transfer_out", "03", "100", "principal", item="b"),
            self.part("leg3", "transactions/out3", "transfer_out", "04", "100", "principal", item="c"),
        ])
        relations.relate(self.ws, "transfer_pair", "transactions/out1", "transactions/in1", why="hop 1")
        relations.relate(self.ws, "transfer_pair", "transactions/out2", "transactions/in2", why="hop 2")
        relations.relate(self.ws, "transfer_pair", "transactions/out3", "transactions/in3", why="hop 3")

        traces = {row["item"]: row for row in self.project("05")["property_traces"]}

        for item, tx in (("a", "transactions/out1"), ("b", "transactions/in1"), ("b", "transactions/out2"),
                         ("c", "transactions/in2"), ("c", "transactions/out3"), ("d", "transactions/in3")):
            move = next(m for m in traces[item]["movements"] if m["id"] == tx)
            self.assertEqual(move["state"], "conflicting_pair_attributions", (item, tx))
        self.assertEqual((traces["d"]["state"], traces["d"]["amount"], traces["d"]["unresolved_amount"]),
                         ("unresolved", "100", "100"))
        self.assertEqual(traces["d"]["components"], [])

        # Mixed clean + tainted funds on B: clean portion can leave as principal, excess over clean portion conflicts.
        self.ws = workspace.init(self.root / "mixed-taint", "research-archive")
        for package in ("accounting", FINANCE):
            packages.install(self.ws, ROOT / "packages" / package)
        self.item("a", "b", "c", "e")
        self.take("balances", [
            self.balance("ba", "a", "01", "100"), self.balance("bb", "b", "01", "40"),
            self.balance("bc", "c", "01", "0"), self.balance("be", "e", "01", "0"),
        ], package="accounting")
        self.take("transactions", [
            self.post("out1", "a", "02", "-100"), self.post("in1", "b", "02", "100"),
            self.post("out-clean", "b", "03", "-40"), self.post("in-clean", "c", "03", "40"),
            self.post("out-tainted", "b", "04", "-20"), self.post("in-tainted", "e", "04", "20"),
        ], package="accounting")
        self.take("component_attributions", [
            self.part("seed-a", "balances/ba", "opening", "01", "100", "growth", item="a"),
            self.part("seed-b", "balances/bb", "opening", "01", "40", "principal", item="b"),
            self.part("leg1", "transactions/out1", "transfer_out", "02", "100", "principal", item="a"),
            self.part("leg-clean", "transactions/out-clean", "transfer_out", "03", "40", "principal", item="b"),
            self.part("leg-tainted", "transactions/out-tainted", "transfer_out", "04", "20", "principal", item="b"),
        ])
        relations.relate(self.ws, "transfer_pair", "transactions/out1", "transactions/in1", why="tainted hop")
        relations.relate(self.ws, "transfer_pair", "transactions/out-clean", "transactions/in-clean", why="clean hop")
        relations.relate(self.ws, "transfer_pair", "transactions/out-tainted", "transactions/in-tainted", why="excess hop")

        mixed = {row["item"]: row for row in self.project("05")["property_traces"]}
        self.assertEqual((mixed["c"]["state"], mixed["c"]["amount"]), ("known", "40"))
        self.assertEqual(self.amounts(mixed["c"]), {"principal": "40"})
        self.assertEqual((mixed["e"]["state"], mixed["e"]["amount"], mixed["e"]["unresolved_amount"]),
                         ("unresolved", "20", "20"))
        self.assertEqual(mixed["e"]["components"], [])
        self.assertEqual(next(m for m in mixed["e"]["movements"] if m["id"] == "transactions/in-tainted")["state"],
                         "conflicting_pair_attributions")

    def test_scope_checks_withheld_before_until_on_withheld_sale_reversal(self):
        self.item("press")
        self.take("balances", [self.balance("v1", "press", "01", "80")], package="accounting")
        self.take("transfers", [
            dict(id="s1", transfer="sale-1", item="press", component="whole", party="Pine",
                 date=APRIL + "05", kind="sale", currency=USD, amount="95", reverses=""),
            dict(id="r1", transfer="rev-1", item="press", component="whole", party="Pine",
                 date=APRIL + "07", kind="reversal", currency=USD, amount="95", reverses="sale-1"),
        ])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "transfers/r1", ["restricted"], why="withhold sale reversal")
        projected = self.project("10", boundary="ai")
        item = projected["items"][0]
        self.assertTrue(item["lifetime"]["withheld"])
        self.assertEqual(item["lifetime"]["state"], "unresolved_withheld")
        self.assertEqual(item["value"]["state"], "unresolved_withheld")
        self.assertTrue(item["value"]["withheld_coverage"])
        self.assertEqual(projected["property_traces"][0]["state"], "withheld")
        self.assertNotIn("rev-1", json.dumps(projected))


if __name__ == "__main__":
    unittest.main()
