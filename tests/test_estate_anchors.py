"""Fast negative checks against invented paths. No workspace or OCR needed."""
from copy import deepcopy
import unittest

from collator import estate_anchors


def event(day, kind, amount=None, *, sharing="separate", party="Elm"):
    return {"date": day, "kind": kind, "amount": amount, "party": party, "sharing": sharing,
            "provenance": [{"id": day + kind, "source_sha256": "a"*64, "origin": "fictional#row:1"}]}


class EstateAnchorTests(unittest.TestCase):
    def setUp(self):
        self.history = {
            "currency": "USD",
            "milestones": [event("2100-01-01", "marriage"), event("2101-01-01", "financial_separation")],
            "assets": [
                {"title": "First", "kind": "asset", "events": [
                    event("2099-12-01", "balance", "20.01"),
                    event("2100-01-02", "classification", sharing="shared"),
                    event("2100-01-31", "balance", "22.02", sharing="shared"),
                    event("2100-02-28", "balance", "23.03", sharing="shared")]},
                {"title": "Second", "kind": "asset", "events": [
                    event("2099-12-15", "balance", "35", party="Ash"),
                    event("2100-06-30", "balance", "36", party="Ash")]},
                {"title": "Third", "kind": "asset", "events": [
                    event("2100-12-17", "gift", "50"),
                    event("2101-02-15", "inheritance", "50")]}]}

    def statuses(self, **options):
        return {row["id"]: row["status"] for row in estate_anchors.assess(self.history, **options)}

    def test_explicit_first_meeting_never_becomes_a_dating_date(self):
        self.history["milestones"].insert(0, event("2098-10-01", "first_meeting"))
        flags = self.statuses()
        self.assertEqual(flags["first_meeting"], "supported")
        self.assertNotIn("dating", flags)
        self.history["milestones"].insert(1, event("2099-01-01", "dating"))
        self.assertEqual(self.statuses()["dating"], "supported")

    def test_dating_is_never_a_first_meeting(self):
        self.history["milestones"].insert(0, event("2098-10-01", "dating"))
        flags = self.statuses()
        self.assertEqual(flags["first_meeting"], "missing")
        self.assertEqual(flags["dating"], "supported")

    def test_cutoff_disagreement_leaves_window_dependent_results_open(self):
        self.history["milestones"].append(event("2100-03-01", "financial_separation"))
        flags = self.statuses()
        self.assertEqual(flags["financial_separation"], "conflict")
        self.assertEqual(flags["inheritance"], "missing")
        for key in ("commingling", "retained", "growth", "gift"):
            self.assertEqual(flags[key], "partial")
        self.assertEqual(flags["opening"], "supported")

    def test_decree_ends_window_and_does_not_supply_agreed_cutoff(self):
        self.history["milestones"][1] = event("2100-08-01", "post_decree")
        flags = self.statuses()
        self.assertEqual(flags["gift"], "missing")
        self.assertEqual(flags["financial_separation"], "missing")
        self.assertEqual(flags["inheritance"], "missing")

    def test_openings_and_receipts_show_observed_amounts_by_party_and_day(self):
        reasons = {r["id"]: r["reason"] for r in estate_anchors.assess(self.history)}
        self.assertIn("Elm · First · 20.01 USD on 2099-12-01", reasons["opening"])
        self.assertIn("Ash · Second · 35 USD on 2099-12-15", reasons["opening"])
        self.assertIn("Elm · Third · 50 USD on 2100-12-17", reasons["gift"])
        self.assertIn("Elm · Third · 50 USD on 2101-02-15", reasons["inheritance"])

    def test_owner_spelling_variation_cannot_supply_another_party(self):
        self.history["assets"][1]["events"][0]["party"] = " ELM  "
        self.assertEqual(self.statuses()["opening"], "partial")

    def test_physical_separation_never_establishes_a_financial_split(self):
        self.history["milestones"][1]["kind"] = "separation"
        flags = self.statuses()
        self.assertEqual(flags["financial_separation"], "missing")
        self.assertEqual(flags["inheritance"], "missing")

    def test_no_inevitable_convergence_or_continuity(self):
        self.history["assets"][0]["events"].pop(1)
        self.history["assets"][1]["events"].insert(1, event("2100-04-01", "balance", None, party="Ash"))
        flags = self.statuses()
        self.assertEqual(flags["commingling"], "missing")
        self.assertEqual(flags["retained"], "missing")

    def test_no_interpolation_for_incomplete_shared_amount(self):
        self.assertEqual(self.statuses()["growth"], "supported")
        self.history["assets"][0]["events"].insert(3, event("2100-02-09", "balance", None, sharing="shared"))
        self.assertEqual(self.statuses()["growth"], "missing")

    def test_receipt_requires_a_source_positive_amount_classification_and_compatible_recipient(self):
        original = deepcopy(self.history["assets"][2]["events"][0])
        for edit in ({"amount": "-5"}, {"amount": None}, {"kind": "deposit"}, {"provenance": []},
                     {"sharing": "shared"}, {"recipient": "Ash"}, {"party": None}):
            with self.subTest(edit=edit):
                self.history["assets"][2]["events"][0] = {**original, **edit}
                self.assertEqual(self.statuses()["gift"], "missing")

    def test_no_implied_order_for_same_day_receipts(self):
        self.history["assets"][2]["events"][1]["date"] = self.history["milestones"][1]["date"]
        self.assertEqual(self.statuses()["inheritance"], "missing")

    def test_no_claim_of_complete_opening_with_one_person_or_withheld_balances(self):
        self.assertEqual(self.statuses(withheld={"balances"})["opening"], "partial")
        self.history["assets"][1]["events"][0]["party"] = "Elm"
        self.assertEqual(self.statuses()["opening"], "partial")

    def test_contradictory_milestones_block_dependent_checks(self):
        flags = self.statuses(conflicts={"marriage"})
        self.assertEqual(flags["marriage"], "conflict")
        self.assertEqual(flags["commingling"], "missing")
        self.assertEqual(flags["growth"], "missing")
        flags = self.statuses(conflicts={"financial_separation"})
        self.assertEqual(flags["financial_separation"], "conflict")
        self.assertEqual(flags["inheritance"], "missing")

    def test_competing_post_decree_is_order_independent_and_retains_conflict_evidence(self):
        # competing post_decree cleared deterministically, pre-marriage decree flagged, conflict evidence retained.
        base = deepcopy(self.history)
        base["milestones"] = [event("2100-01-01", "marriage"), event("2100-09-01", "financial_separation")]
        first = deepcopy(base)
        first["milestones"].extend([event("2100-06-01", "post_decree"), event("2101-06-01", "post_decree")])
        second = deepcopy(base)
        second["milestones"].extend([event("2101-06-01", "post_decree"), event("2100-06-01", "post_decree")])
        res1 = estate_anchors.assess(first)
        res2 = estate_anchors.assess(second)
        self.assertEqual(res1, res2)
        flags = {row["id"]: row["status"] for row in res1}
        self.assertEqual(flags["financial_separation"], "supported")
        for key in ("commingling", "retained", "growth", "inheritance"):
            self.assertEqual(flags[key], "partial")

        pre_marriage = deepcopy(self.history)
        pre_marriage["milestones"] = [event("2100-01-01", "marriage"), event("2099-06-01", "post_decree")]
        pre_flags = {row["id"]: row["status"] for row in estate_anchors.assess(pre_marriage)}
        self.assertEqual(pre_flags["marriage"], "conflict")
        self.assertEqual(pre_flags["opening"], "missing")

        two_splits = deepcopy(self.history)
        two_splits["milestones"].append(event("2100-03-01", "financial_separation"))
        split_anchor = next(row for row in estate_anchors.assess(two_splits) if row["id"] == "financial_separation")
        self.assertEqual(split_anchor["status"], "conflict")
        self.assertEqual(split_anchor["dates"], ["2100-03-01", "2101-01-01"])
        self.assertEqual(len(split_anchor["evidence"]), 2)

    def test_chronological_inversion_invalidates_earlier_milestone_too(self):
        # out-of-order first_meeting postdating marriage invalidates first_meeting, marriage, and split.
        inverted = deepcopy(self.history)
        inverted["milestones"] = [
            event("2102-01-01", "first_meeting"),
            event("2100-01-01", "marriage"),
            event("2101-01-01", "financial_separation"),
        ]
        flags = {row["id"]: row["status"] for row in estate_anchors.assess(inverted)}
        self.assertEqual((flags["first_meeting"], flags["marriage"], flags["financial_separation"]),
                         ("conflict", "conflict", "conflict"))

    def test_opening_retained_and_growth_reject_closed_negative_transferred_and_unproven_events(self):
        # closed/conflicted pre-marriage assets, non-positive openings, other-party transfers, unproven balances.
        bad_history = {
            "currency": "USD",
            "milestones": [event("2100-01-01", "marriage"), event("2101-01-01", "financial_separation")],
            "assets": [
                {"title": "ClosedBeforeMarriage", "kind": "asset", "events": [
                    event("2099-06-01", "balance", "500.00"),
                    event("2099-11-01", "closed"),
                    event("2099-12-01", "balance", None)]},
                {"title": "NegativeZeroAsset", "kind": "asset", "events": [
                    event("2099-12-15", "balance", "-100.00", party="Ash"),
                    {**event("2100-05-01", "transfer", "100.00", party="Ash"), "recipient": "Elm"},
                    event("2100-06-30", "balance", "0.00", party="Ash")]},
                {"title": "TransferredHolding", "kind": "asset", "events": [
                    event("2099-12-15", "balance", "100.00", party="Ash"),
                    {**event("2100-05-01", "transfer", "100.00", party="Ash"), "recipient": "Elm"},
                    event("2100-06-30", "balance", "100.00", party="Ash")]},
                {"title": "UnprovenIntervening", "kind": "asset", "events": [
                    event("2099-12-15", "balance", "100.00", party="Elm"),
                    {**event("2100-04-01", "transfer", "10.00", party="Elm"), "provenance": []},
                    event("2100-06-30", "balance", "90.00", party="Elm")]},
                {"title": "UnprovenMiddle", "kind": "asset", "events": [
                    event("2100-01-31", "balance", "100.00", sharing="shared"),
                    {**event("2100-02-15", "balance", "9999.00", sharing="shared"), "provenance": []},
                    event("2100-02-28", "balance", "200.00", sharing="shared")]},
            ],
        }
        anchors = {row["id"]: row for row in estate_anchors.assess(bad_history)}
        self.assertNotIn("ClosedBeforeMarriage", anchors["opening"]["reason"])
        self.assertNotIn("NegativeZeroAsset", anchors["opening"]["reason"])
        self.assertEqual(anchors["retained"]["status"], "missing")
        self.assertEqual(anchors["growth"]["status"], "missing")

    def test_reversed_or_reversal_receipts_never_satisfy_gift_or_inheritance_anchors(self):
        # direct estate_anchors safeguard against reversal/reversed receipt events.
        for extra in ({"is_reversal": True}, {"reversed": True}, {"reverses": "t0"}):
            with self.subTest(extra=extra):
                h = deepcopy(self.history)
                h["assets"][2]["events"] = [
                    {**event("2100-12-17", "gift", "50"), **extra},
                    {**event("2101-02-15", "inheritance", "50"), **extra},
                ]
                flags = {row["id"]: row["status"] for row in estate_anchors.assess(h)}
                self.assertEqual((flags["gift"], flags["inheritance"]), ("missing", "missing"))
