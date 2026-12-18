"""Assignment, dated classification and allocation of invented balances."""
import json
import unittest

from collator import owned, records, relations, workspace
import test_marriage_narrative as fixtures


class MarriageEligibilityTests(unittest.TestCase):
    setUp = fixtures.MarriageNarrativeTests.setUp
    take = fixtures.MarriageNarrativeTests.take
    load = fixtures.MarriageNarrativeTests.load
    narrative = fixtures.MarriageNarrativeTests.narrative
    request = fixtures.MarriageNarrativeTests.request
    drawn = fixtures.MarriageNarrativeTests.drawn
    codes = fixtures.MarriageNarrativeTests.codes

    @staticmethod
    def history(section):
        return next(asset["events"] for asset in section["history"]["assets"] if asset["item"] == "savings")

    def test_unusable_terms_never_move_a_whole_balance(self):
        cases = {
            "valid": {"share": "1.000", "review": "verified"},
            "disputed": {"review": " Disputed "}, "rejected": {"review": "rejected"},
            "unreviewed": {"review": "unreviewed"}, "pending": {"review": "PENDING"},
            "unknown_review": {"review": "tentative"}, "fixed": {"award_basis": "fixed_amount"},
            "amount": {"amount": "100.10"}, "currency": {"currency": "EUR"},
            "cash": {"share": "$1"}, "part": {"component": "principal"},
            "payment": {"performance_kind": "cash"}, "joint": {"party": "joint"},
            "small": {"share": "0.99999999999999999999999999999999"},
        }
        self.load(positions=[dict(position=key, kind="order", date="2090-03-15", effective="2090-04-01")
                             for key in cases], allocations=[
            {**dict(position=key, allocation="term-" + key, item="savings", party="respondent",
                    component="whole", share="1"), **override} for key, override in cases.items()])
        for key in cases:
            with self.subTest(term=key):
                section = self.narrative(classes=["savings"], position=key)
                assigned = [row for row in self.drawn(section, "2090-04-30") if row[3]]
                self.assertEqual(assigned, [("separate", "assets", "respondent", key, "100.10")]
                                 if key == "valid" else [])
                self.assertEqual("allocation_unsupported" in self.codes(section), key != "valid")
                self.assertEqual(section["divisions"], [])
        records.set_fences(self.ws, "allocations_rows/R1", ["notes"], why="invented annotation")
        section = self.narrative(classes=["savings"], position="valid")
        self.assertFalse(any(lane["position"] for lane in section["lanes"]))

    def test_review_required_for_the_whole_class_and_later_selection_stops_the_old_one(self):
        base = dict(item="savings", component="whole", classification="marital", posture="ordered")
        self.load(classes=[
            dict(base, decision="c-first", date="2090-02-04"),
            dict(base, decision="c-hold", date="2090-03-08", review="disputed"),
            dict(base, decision="c-unsigned", date="2090-03-15", posture="reviewed"),
            dict(base, decision="c-later", date="2090-04-12", posture="reviewed", reviewer="Reed")],
            balances=[(day, "savings") for day in ("2090-02-28", "2090-03-10", "2090-04-03", "2090-04-30")])
        section = self.narrative(classes=["later", "first", "unsigned", "hold"], interval="range")
        self.assertEqual([event["decision"] for event in section["transitions"]
                          if event["kind"] == "classification_change"], ["c-first", "c-later"])
        self.assertIn("classification_unsupported", self.codes(section))
        self.assertIn(("shared", "assets", "", "", "100.10"), self.drawn(section, "2090-03-07"))
        for day in ("2090-03-14", "2090-04-11", "2090-04-30"):
            self.assertIn(("unresolved", "assets", "petitioner", "", "100.10"), self.drawn(section, day))
        # The April 12 review cannot establish the status on the April 1 award date.
        self.assertFalse(any(lane["position"] for lane in section["lanes"]))

    def test_division_uses_classification_in_force_on_effective_date(self):
        base = dict(item="account", posture="ordered", component="whole")
        self.load(classes=[dict(base, decision="c-original", date="2090-03-20", classification="marital"),
                           dict(base, decision="c-next", date="2090-04-10", classification="nonmarital")])
        section = self.narrative(classes=["next", "original"])
        division, = section["divisions"]
        self.assertEqual([row["id"] for row in division["provenance"] if row["dataset"] == "classifications"],
                         ["classifications_rows/R1"])
        self.assertIn(("separate", "assets", "respondent", "", "200.20"), self.drawn(section, "2090-04-30"))

    def test_mixed_interests_expire_without_reclassifying_a_remainder(self):
        self.load(balances=[(day, "savings") for day in ("2090-02-28", "2090-03-31", "2090-04-30")])
        base = dict(item="savings", currency="USD", basis="balances_rows/R1", kind="balance",
                    date="2090-02-28", until="2090-04-01", review="reviewed", reviewer="Reed")
        self.take("financial-chronology", "component_attributions", [
            dict(base, attribution="seed", component="principal", classification="nonmarital", amount="50.03"),
            dict(base, attribution="earnings", component="growth", classification="marital", amount="20.07")])
        section = self.narrative(classes=["savings"])
        first, second, third = [event for event in self.history(section) if event["kind"] == "balance"]
        for event in (first, second):
            self.assertEqual({p["classification"]: p["amount"] for p in event["components"]},
                             {"nonmarital": "50.03", "marital": "20.07", "unresolved": "30.00"})
            self.assertEqual(event["amount"], "100.10")
            self.assertEqual(event["sharing"], "mixed")
            self.assertIn(("unresolved", "assets", "petitioner", "", "100.10"), self.drawn(section, event["date"]))
        self.assertEqual(third["components"], [])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "component_attributions_rows/R1", ["restricted"], why="invented private interest")
        limited = self.narrative(classes=["savings"], boundary="ai")
        self.assertNotIn("component_attributions_rows/R1", json.dumps(limited))
        self.assertNotIn("50.03", json.dumps(limited))
        self.assertIn("components_withheld", self.codes(limited))
        self.assertFalse(any(lane["position"] for lane in limited["lanes"]))

    def test_pre_range_opening_and_tied_balances(self):
        self.load(balances=[(day, "savings") for day in ("2090-02-28", "2090-03-31", "2090-03-31")],
                  transactions=[dict(date="2090-01-31", account="savings", amount="100.10", currency="USD",
                                     kind="opening", transaction_id="start")])
        self.take("financial-chronology", "component_attributions", [
            dict(item="savings", currency="USD", basis="transactions_rows/R1", kind="opening",
                 date="2090-01-31", review="reviewed", reviewer="Reed", attribution="principal",
                 classification="nonmarital", amount="70.00")])
        section = self.narrative(classes=[], start="2090-02-01")
        first, tied = self.history(section)
        self.assertEqual(first["components"][0]["amount"], "70.00")
        self.assertEqual(first["components"][1]["amount"], "30.10")
        self.assertTrue({"transactions_rows/R1", "balances_rows/R1"} <= {o["id"] for o in first["provenance"]})
        self.assertIsNone(tied["amount"])
        self.assertEqual(tied["components"], [])
        self.assertTrue({"balances_rows/R2", "balances_rows/R3"} <= {o["id"] for o in tied["provenance"]})

    def test_transfer_paired_components_and_unsourced_items_stay_unresolved_in_lanes(self):
        self.take("financial-chronology", "items", [
            dict(item="reserve", kind="asset", title="Reserve", owner="petitioner"),
            dict(item="vault", kind="asset", title="Vault", owner="respondent"),
        ])
        owned.own(self.ws, "items_rows", why="Add an invented unsourced item row")
        owned.write(self.ws, "items_rows", "add", "U1",
                    {"item": "unsourced", "kind": "asset", "title": "Unsourced", "owner": "petitioner"},
                    why="Invented item with no original source")
        self.take("accounting", "balances", [
            dict(date="2090-02-28", account="reserve", currency="USD", balance="100", kind="asset", owner="petitioner"),
            dict(date="2090-02-28", account="vault", currency="USD", balance="40", kind="asset", owner="respondent"),
            dict(date="2090-03-31", account="vault", currency="USD", balance="40", kind="asset", owner="respondent"),
            dict(date="2090-03-31", account="unsourced", currency="USD", balance="77", kind="asset", owner="petitioner"),
        ])
        self.take("accounting", "transactions", [
            dict(date="2090-03-10", account="reserve", currency="USD", amount="-40", kind="transfer", transaction_id="out1"),
            dict(date="2090-03-12", account="vault", currency="USD", amount="40", kind="transfer", transaction_id="in1"),
        ])
        self.take("financial-chronology", "milestones", [
            dict(milestone="wedding", date="2090-02-01", kind="marriage", posture="agreed"),
        ])
        self.take("financial-chronology", "classifications", [
            dict(decision="c-vault", item="vault", component="whole", classification="marital",
                 posture="ordered", date="2090-02-01"),
            dict(decision="c-unsourced", item="unsourced", component="whole", classification="marital",
                 posture="ordered", date="2090-02-01"),
        ])
        self.take("financial-chronology", "component_attributions", [
            dict(attribution="a1", item="reserve", basis="transactions_rows/R1", kind="transfer_out",
                 date="2090-03-10", amount="40", classification="nonmarital", currency="USD",
                 review="reviewed", reviewer="Reed"),
        ])
        link = relations.relate(self.ws, "transfer_pair", "transactions_rows/R1", "transactions_rows/R2",
                                why="Invented paired legs", lead=True)
        relations.confirm(self.ws, link["id"], why="Confirmed invented pair")

        section = self.narrative(milestones=["wedding"], position=None, classes=["vault", "unsourced"],
                                 start="2090-02-01", end="2090-03-31")
        # Before the paired transfer reaches vault on 2090-03-12, vault is shared.
        self.assertIn(("shared", "assets", "", "", "40"), self.drawn(section, "2090-02-28"))
        # Once the paired nonmarital component arrives on 2090-03-12, neither vault nor unsourced enters shared.
        march = self.drawn(section, "2090-03-31")
        self.assertFalse(any(row[0] == "shared" for row in march), march)
        self.assertEqual(march, sorted([
            ("unresolved", "assets", "respondent", "", "40"),
            ("unresolved", "assets", "petitioner", "", "77"),
        ]))

    def test_unplaceable_component_attributions_block_shared_lanes(self):
        self.load(balances=[("2090-02-28", "savings")])
        self.take("financial-chronology", "component_attributions", [
            dict(attribution="bad", item="savings", basis="balances_rows/R1", kind="balance",
                 date="not-a-date", amount="50", classification="nonmarital", currency="USD",
                 review="reviewed", reviewer="Reed"),
        ])
        section = self.narrative(milestones=["wedding"], position=None, classes=["savings"],
                                 start="2090-02-01", end="2090-02-28")
        self.assertIn("components_unresolved", self.codes(section))
        self.assertEqual(self.drawn(section, "2090-02-28"), [("unresolved", "assets", "petitioner", "", "100.10")])


if __name__ == "__main__":
    unittest.main()
