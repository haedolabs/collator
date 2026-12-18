"""End-to-end estate path, using only invented package imports."""
import json
import unittest

from collator import financial_series, package_tables
import test_marriage_narrative as examples


class EstateHistoryTests(unittest.TestCase):
    def setUp(self):
        example = examples.MarriageNarrativeTests()
        self.addCleanup(example.doCleanups)
        example.setUp()
        self.ws, self.take, self.root = example.ws, example.take, example.root

    def _take_fenced(self, package, dataset, rows, *, table, fences=()):
        path = self.root / (table + ".json")
        path.write_text(json.dumps([{"id": "R%d" % index, **row} for index, row in enumerate(rows, 1)]), encoding="utf-8")
        package_tables.import_table(self.ws, package, dataset, path, table=table, fences=list(fences), why="invented test")

    def story(self, *, tied=False, later_review="verified", start="2089-06-01"):
        items = (("fund", "Cedar fund", "Robin"), ("reserve", "Willow reserve", "Finch"),
                 ("gift", "Garden trust", "Robin"), ("legacy", "Orchard account", "Robin"))
        self.take("financial-chronology", "items", [
            {"item": key, "kind": "asset", "title": name, "owner": owner} for key, name, owner in items])
        dates = [("first_meeting", "2089-06-01"), ("dating", "2089-06-10"), ("marriage", "2090-01-01"),
                 ("financial_separation", "2092-07-01")]
        self.take("financial-chronology", "milestones", [
            {"milestone": kind, "kind": kind, "date": day, "posture": "agreed"} for kind, day in dates])
        decisions = [
            ("fund", "2089-06-01", "nonmarital"), ("reserve", "2089-06-01", "nonmarital"),
            ("fund", "2090-03-01", "marital"), ("gift", "2091-10-10", "nonmarital"),
            ("fund", "2092-09-01", "nonmarital"), ("legacy", "2093-02-01", "nonmarital")]
        self.take("financial-chronology", "classifications", [
            {"decision": "d%d" % n, "item": key, "date": day, "component": "whole",
             "classification": label, "posture": "reviewed", "reviewer": "Example reviewer",
             "review": later_review if n == 2 else "verified"}
            for n, (key, day, label) in enumerate(decisions)])
        balances = [
            ("fund", "2089-06-30", "24000.01", "Robin"), ("reserve", "2089-06-30", "12000.00", "Finch"),
            ("fund", "2090-02-28", "24500.01", "Robin"), ("fund", "2090-03-31", "24500.01", "joint"),
            ("reserve", "2091-03-31", "14800.00", "Finch"),
            ("fund", "2091-09-30", "40210.10", "joint"), ("gift", "2091-10-31", "1500.00", "Robin"),
            ("fund", "2092-07-31", "40812.40", "joint"), ("fund", "2092-09-30", "20406.20", "Robin"),
            ("legacy", "2093-02-28", "9600.00", "Robin"), ("reserve", "2093-02-28", "17200.00", "Finch")]
        if tied:
            balances.append(("fund", "2090-03-31", "28000.00", "joint"))
        self.take("accounting", "balances", [
            {"account": key, "date": day, "balance": amount, "currency": "USD", "owner": owner, "kind": "asset"}
            for key, day, amount, owner in balances])
        self.take("financial-chronology", "transfers", [
            {"transfer": "award", "item": "fund", "component": "whole", "party": "Finch", "date": "2092-08-31",
             "kind": "payment", "review": "verified", "currency": "USD", "amount": "20406.20"}])
        self.take("accounting", "transactions", [
            {"account": k, "date": d, "currency": "USD", "amount": amount, "kind": kind, "description": "gift"}
            for k, d, amount, kind in [("gift", "2091-10-10", "1500.00", "gift"),
                                       ("legacy", "2093-02-01", "9600.00", "inheritance"),
                                       ("fund", "2090-02-06", "500.00", "income")]])
        request = {"currency": "USD", "start": start, "end": "2093-02-28", "interval": "month",
                   "selected": {"classifications": ["d%d" % i for i in range(len(decisions))],
                                "milestones": [kind for kind, _ in dates], "values": []}}
        return financial_series.series(self.ws, request)["marriage"]["history"]

    def test_full_history_is_effective_dated_and_source_linked(self):
        history = self.story()
        self.assertEqual(len(history["anchors"]), 10)
        for anchor in history["anchors"]:
            self.assertEqual(anchor["status"], "supported", anchor)
            self.assertTrue(anchor["dates"] and anchor["evidence"])
        assets = {a["item"]: a for a in history["assets"]}
        self.assertEqual(history["parties"], ["Finch", "Robin"])
        self.assertEqual([e["kind"] for e in history["milestones"]], ["first_meeting", "dating", "marriage", "financial_separation"])
        fund = assets["fund"]
        self.assertEqual([e["sharing"] for e in fund["events"] if e["kind"] == "balance"],
                         ["separate", "separate", "shared", "shared", "unresolved", "separate"])
        self.assertEqual(fund["change"], "-3593.81")
        self.assertEqual([e["amount"] for e in fund["events"] if e["kind"] == "transfer"], ["20406.20"])
        self.assertNotIn("gift", [e["kind"] for e in fund["events"]])
        self.assertEqual({e["sharing"] for e in assets["reserve"]["events"]}, {"separate"})
        for item, kind in (("gift", "gift"), ("legacy", "inheritance")):
            matching = [e for e in assets[item]["events"] if e["kind"] == kind]
            self.assertEqual(len(matching), 1)
            self.assertEqual(matching[0]["sharing"], "separate")
        for event in history["milestones"] + [e for item in assets.values() for e in item["events"]]:
            self.assertTrue(event["provenance"])
            for source in event["provenance"]:
                # Unedited package inputs are pinned by the original and row.
                self.assertRegex(source["source_sha256"], "^[a-f0-9]{64}$")
                self.assertTrue(source["origin"].startswith(source["source"] + "#row:"))
                self.assertTrue(source["id"])
                self.assertEqual(source["revision"], (source["revisions"] or [None])[-1])

    def test_rejected_decision_and_tie_never_create_known_values(self):
        history = self.story(tied=True, later_review="rejected")
        fund = next(a for a in history["assets"] if a["item"] == "fund")
        self.assertIsNone(fund["change"])
        for anchor in history["anchors"]:
            if anchor["id"] in ("commingling", "growth"):
                self.assertEqual(anchor["status"], "missing")
        self.assertTrue(all(e["sharing"] != "shared" for e in fund["events"]))
        tied = next(e for e in fund["events"] if e["date"] == "2090-03-31")
        self.assertIsNone(tied["amount"])
        self.assertEqual(sum(o["dataset"] == "balances" for o in tied["provenance"]), 2)

    def test_clipped_range_uses_prior_decision_without_a_fake_opening_balance(self):
        history = self.story(start="2091-01-01")
        fund = next(a for a in history["assets"] if a["item"] == "fund")
        self.assertEqual(fund["events"][0]["date"], "2091-09-30")
        self.assertEqual(fund["events"][0]["sharing"], "shared")
        self.assertTrue(all(e["date"] >= history["start"] for e in history["milestones"]))

    def test_reversal_transfers_and_reversed_gifts_never_satisfy_receipt_anchors(self):
        # reversal rows and reversed gift/inheritance transfers excluded from positive receipts/anchors.
        self.take("financial-chronology", "items", [
            {"item": "garden", "kind": "asset", "title": "Garden trust", "owner": "Robin"},
            {"item": "orchard", "kind": "asset", "title": "Orchard fund", "owner": "Robin"},
        ])
        self.take("financial-chronology", "milestones", [
            {"milestone": "m1", "kind": "marriage", "date": "2090-01-01", "posture": "agreed"},
            {"milestone": "s1", "kind": "financial_separation", "date": "2092-01-01", "posture": "agreed"},
        ])
        self.take("financial-chronology", "classifications", [
            {"decision": "c1", "item": "garden", "date": "2090-01-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
            {"decision": "c2", "item": "orchard", "date": "2090-01-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
        ])
        self.take("financial-chronology", "transfers", [
            {"transfer": "t_rev", "item": "garden", "component": "whole", "party": "Robin", "date": "2091-05-01",
             "kind": "gift", "review": "verified", "currency": "USD", "amount": "5000.00", "reverses": "t_orig"},
            {"transfer": "t1", "item": "garden", "component": "whole", "party": "Robin", "date": "2091-06-01",
             "kind": "gift", "review": "verified", "currency": "USD", "amount": "5000.00"},
            {"transfer": "t2", "item": "garden", "component": "whole", "party": "Robin", "date": "2091-06-02",
             "kind": "reversal", "review": "verified", "currency": "USD", "amount": "5000.00", "reverses": "t1"},
            {"transfer": "i1", "item": "orchard", "component": "whole", "party": "Robin", "date": "2092-05-01",
             "kind": "inheritance", "review": "verified", "currency": "USD", "amount": "7000.00"},
            {"transfer": "i2", "item": "orchard", "component": "whole", "party": "Robin", "date": "2092-05-02",
             "kind": "inheritance", "review": "verified", "currency": "USD", "amount": "7000.00", "reverses": "i1"},
        ])
        req = {"currency": "USD", "start": "2090-01-01", "end": "2092-12-31", "interval": "month",
               "selected": {"classifications": ["c1", "c2"], "milestones": ["m1", "s1"], "values": []}}
        history = financial_series.series(self.ws, req)["marriage"]["history"]
        anchors = {a["id"]: a["status"] for a in history["anchors"]}
        self.assertEqual(anchors["gift"], "missing")
        self.assertEqual(anchors["inheritance"], "missing")
        garden_events = next(a["events"] for a in history["assets"] if a["item"] == "garden")
        rev_events = [e for e in garden_events if e.get("is_reversal")]
        self.assertEqual(len(rev_events), 2)
        self.assertTrue(all(e["kind"] == "transfer" for e in rev_events))
        reversed_gifts = [e for e in garden_events if e["kind"] == "gift"]
        self.assertEqual(len(reversed_gifts), 1)
        self.assertTrue(reversed_gifts[0].get("reversed"))

    def reversal_history(self, reversal_changes, allocation_changes=None, position="order-a"):
        example = examples.MarriageNarrativeTests()
        self.addCleanup(example.doCleanups)
        example.setUp()
        take = example.take
        take("financial-chronology", "items", [
            {"item": "garden", "kind": "asset", "title": "Garden trust", "owner": "Robin"},
            {"item": "orchard", "kind": "asset", "title": "Orchard fund", "owner": "Robin"},
        ])
        take("financial-chronology", "milestones", [
            {"milestone": "m1", "kind": "marriage", "date": "2090-01-01", "posture": "agreed"},
            {"milestone": "s1", "kind": "financial_separation", "date": "2092-01-01", "posture": "agreed"},
        ])
        take("financial-chronology", "classifications", [
            {"decision": "c1", "item": "garden", "date": "2090-01-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
            {"decision": "c2", "item": "orchard", "date": "2090-01-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
        ])
        take("financial-chronology", "positions", [
            {"position": "order-a", "date": "2090-01-01", "kind": "order"},
            {"position": "order-b", "date": "2090-01-01", "kind": "order"},
        ])
        take("financial-chronology", "allocations", [{
            "allocation": "award-a", "position": "order-a", "item": "garden", "component": "whole",
            "party": "Robin", "review": "verified", "currency": "USD", "amount": "5000.00",
            **(allocation_changes or {}),
        }])
        original = {
            "transfer": "gift-original", "item": "garden", "component": "whole", "party": "Robin",
            "position": "order-a", "allocation": "award-a", "date": "2091-06-01", "kind": "gift",
            "review": "verified", "currency": "USD", "amount": "5000.00",
        }
        reversal = {
            "transfer": "gift-reversal", "item": "garden", "component": "whole", "party": "Robin",
            "position": "order-a", "allocation": "award-a", "date": "2091-06-02", "kind": "reversal",
            "review": "verified", "currency": "USD", "amount": "5000.00", "reverses": "gift-original",
            **reversal_changes,
        }
        take("financial-chronology", "transfers", [original, reversal])
        request = {
            "currency": "USD", "start": "2090-01-01", "end": "2092-12-31", "interval": "month",
            **({"position": position} if position else {}),
            "selected": {"classifications": ["c1", "c2"], "milestones": ["m1", "s1"], "values": []},
        }
        return financial_series.series(example.ws, request)["marriage"]["history"]

    def test_only_validated_full_reversals_suppress_original_receipt_anchors(self):
        cases = [
            ("pending", {"review": "pending"}, False),
            ("disputed", {"review": "disputed"}, False),
            ("backdated", {"date": "2091-05-31"}, False),
            ("wrong_item", {"item": "orchard"}, False),
            ("wrong_scope", {"position": "order-b"}, False),
            ("unknown_allocation", {"allocation": "award-missing"}, False),
            ("wrong_component", {"component": "part"}, False),
            ("wrong_party", {"party": "Finch"}, False),
            ("excessive", {"amount": "5000.01"}, False),
            ("valid_full", {}, True),
        ]
        for label, changes, fully_reversed in cases:
            with self.subTest(case=label):
                history = self.reversal_history(changes)
                garden = next(asset for asset in history["assets"] if asset["item"] == "garden")
                original = next(event for event in garden["events"] if event["kind"] == "gift")
                gift_anchor = next(anchor for anchor in history["anchors"] if anchor["id"] == "gift")
                self.assertEqual(bool(original.get("reversed")), fully_reversed)
                self.assertEqual(gift_anchor["status"], "missing" if fully_reversed else "supported")

        for label, allocation_changes in (
            ("allocation_item_mismatch", {"item": "orchard"}),
            ("allocation_component_mismatch", {"component": "part"}),
            ("allocation_party_mismatch", {"party": "Finch"}),
            ("allocation_position_mismatch", {"position": "order-b"}),
        ):
            with self.subTest(case=label):
                history = self.reversal_history({}, allocation_changes)
                garden = next(asset for asset in history["assets"] if asset["item"] == "garden")
                original = next(event for event in garden["events"] if event["kind"] == "gift")
                gift_anchor = next(anchor for anchor in history["anchors"] if anchor["id"] == "gift")
                self.assertFalse(bool(original.get("reversed")))
                self.assertEqual(gift_anchor["status"], "supported")

    def test_an_award_that_was_not_read_contradicts_no_reversal(self):
        """Awards are read only when an order or agreement is selected, and one may be unreadable or withheld."""
        for label, reversal, award, position, undone in (
            ("no order selected", {}, {}, None, True),
            ("no order selected, and the reversal names another award", {"allocation": "award-missing"}, {}, None, False),
            ("no order selected, and the reversal is not reviewed", {"review": "pending"}, {}, None, False),
            ("the award's amount cannot be read", {}, {"amount": "illegible"}, "order-a", True),
        ):
            with self.subTest(case=label):
                history = self.reversal_history(reversal, award, position)
                garden = next(asset for asset in history["assets"] if asset["item"] == "garden")
                gift = next(event for event in garden["events"] if event["kind"] == "gift")
                anchor = next(anchor for anchor in history["anchors"] if anchor["id"] == "gift")
                self.assertEqual((bool(gift.get("reversed")), anchor["status"]), (undone, "missing" if undone else "supported"))

    def test_unreadable_balance_date_withholds_change_warns_and_degrades_anchors(self):
        # unplaceable/misfit balance rows in dataset issues must suppress exact change and supported anchors.
        self.take("financial-chronology", "items", [
            {"item": "fund", "kind": "asset", "title": "Cedar fund", "owner": "Robin"},
            {"item": "reserve", "kind": "asset", "title": "Willow reserve", "owner": "Finch"},
        ])
        self.take("financial-chronology", "milestones", [
            {"milestone": "m1", "kind": "marriage", "date": "2090-01-01", "posture": "agreed"},
        ])
        self.take("financial-chronology", "classifications", [
            {"decision": "c1", "item": "fund", "date": "2089-06-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
            {"decision": "c2", "item": "reserve", "date": "2089-06-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
            {"decision": "c3", "item": "fund", "date": "2090-01-15", "component": "whole",
             "classification": "marital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
        ])
        self.take("accounting", "balances", [
            {"account": "fund", "date": "2089-12-01", "balance": "1000.00", "currency": "USD", "owner": "Robin", "kind": "asset"},
            {"account": "reserve", "date": "2089-12-01", "balance": "2000.00", "currency": "USD", "owner": "Finch", "kind": "asset"},
            {"account": "fund", "date": "2090-01-31", "balance": "1000.00", "currency": "USD", "owner": "joint", "kind": "asset"},
            {"account": "fund", "date": "2090-99-99", "balance": "99999.00", "currency": "USD", "owner": "joint", "kind": "asset"},
            {"account": "fund", "date": "2090-06-30", "balance": "1500.00", "currency": "USD", "owner": "joint", "kind": "asset"},
            {"account": "reserve", "date": "2090-06-30", "balance": "2100.00", "currency": "USD", "owner": "Finch", "kind": "asset"},
        ])
        req = {"currency": "USD", "start": "2089-06-01", "end": "2090-06-30", "interval": "month",
               "selected": {"classifications": ["c1", "c2", "c3"], "milestones": ["m1"], "values": []}}
        history = financial_series.series(self.ws, req)["marriage"]["history"]
        fund = next(a for a in history["assets"] if a["item"] == "fund")
        self.assertIsNone(fund["change"])
        self.assertTrue(any("balance" in w.casefold() and ("read" in w.casefold() or "placed" in w.casefold())
                            for w in history["warnings"]), history["warnings"])
        anchors = {a["id"]: a["status"] for a in history["anchors"]}
        for name in ("opening", "retained", "growth"):
            self.assertEqual(anchors[name], "partial", anchors)

    def test_milestone_conflict_propagation_and_whitespace_normalization(self):
        # decree order conflict, unaccepted asserted milestone not misflagged, whitespace stripping.
        self.take("financial-chronology", "items", [
            {"item": "fund", "kind": "asset", "title": "Cedar fund", "owner": "Robin"},
        ])
        self.take("financial-chronology", "milestones", [
            {"milestone": "m1", "kind": "marriage", "date": "2090-01-01", "posture": "agreed"},
            {"milestone": "s1", "kind": "financial_separation", "date": "2092-01-01", "posture": "agreed"},
            {"milestone": "d1", "kind": "decree", "date": "2091-01-01", "posture": "ordered"},
            {"milestone": "dt1", "kind": "dating", "date": "2091-01-01", "posture": "agreed"},
            {"milestone": "sa1", "kind": "financial_separation", "date": "2091-06-01", "posture": "asserted"},
            {"milestone": "fm1", "kind": " first_meeting ", "date": "2089-06-01", "posture": "agreed"},
        ])
        self.take("financial-chronology", "classifications", [
            {"decision": "c1", "item": "fund", "date": "2090-02-01", "component": "whole",
             "classification": " marital ", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
        ])
        # Case 1: marriage=2090, financial_separation=2092, decree=2091 -> post_decree must be in conflicts too.
        req1 = {"currency": "USD", "start": "2089-01-01", "end": "2092-12-31", "interval": "month",
                "selected": {"classifications": [], "milestones": ["m1", "s1", "d1"], "values": []}}
        h1 = financial_series.series(self.ws, req1)["marriage"]["history"]
        a1 = {a["id"]: a["status"] for a in h1["anchors"]}
        self.assertEqual((a1["marriage"], a1["financial_separation"]), ("conflict", "conflict"))

        # Case 2: dating=2091, marriage=2090, asserted financial_separation=2091-06-01 -> financial_separation stays missing.
        req2 = {"currency": "USD", "start": "2089-01-01", "end": "2092-12-31", "interval": "month",
                "selected": {"classifications": [], "milestones": ["dt1", "m1", "sa1"], "values": []}}
        h2 = financial_series.series(self.ws, req2)["marriage"]["history"]
        a2 = {a["id"]: a["status"] for a in h2["anchors"]}
        self.assertEqual((a2["dating"], a2["marriage"], a2["financial_separation"]), ("conflict", "conflict", "missing"))

        # Case 3: whitespace-padded first_meeting and classification.
        req3 = {"currency": "USD", "start": "2089-01-01", "end": "2092-12-31", "interval": "month",
                "selected": {"classifications": ["c1"], "milestones": ["fm1", "m1"], "values": []}}
        h3 = financial_series.series(self.ws, req3)["marriage"]["history"]
        self.assertIn("first_meeting", [m["kind"] for m in h3["milestones"]])
        a3 = {a["id"]: a["status"] for a in h3["anchors"]}
        self.assertEqual(a3["first_meeting"], "supported")
        fund_events = next(a["events"] for a in h3["assets"] if a["item"] == "fund")
        cls_event = next(e for e in fund_events if e["kind"] == "classification")
        self.assertEqual(cls_event["title"], "Marital classification")
        self.assertEqual(cls_event["sharing"], "shared")

    def test_out_of_scope_balance_owner_and_non_evidence_item_amounts(self):
        # out-of-scope pre-opening balance never leaks owner; non-evidence item never emits amounts or change.
        self.take("financial-chronology", "items", [
            {"item": "fund", "kind": "asset", "title": "Fund", "owner": "Robin", "opened": "2090-06-01"},
        ])
        self._take_fenced("financial-chronology", "items", [
            {"item": "notes_acct", "kind": "asset", "title": "Notes only", "owner": "Robin"},
        ], table="notes_items", fences=["notes"])
        self.take("financial-chronology", "milestones", [
            {"milestone": "m1", "kind": "marriage", "date": "2090-01-01", "posture": "agreed"},
        ])
        self.take("financial-chronology", "classifications", [
            {"decision": "c1", "item": "fund", "date": "2090-06-01", "component": "whole",
             "classification": "nonmarital", "posture": "reviewed", "reviewer": "Example reviewer", "review": "verified"},
        ])
        self.take("accounting", "balances", [
            {"account": "fund", "date": "2090-02-01", "balance": "500.00", "currency": "USD", "owner": "Finch", "kind": "asset"},
        ])
        self._take_fenced("accounting", "balances", [
            {"account": "notes_acct", "date": "2090-06-01", "balance": "100.00", "currency": "USD", "owner": "Robin", "kind": "asset"},
            {"account": "notes_acct", "date": "2090-06-30", "balance": "350.00", "currency": "USD", "owner": "Robin", "kind": "asset"},
        ], table="notes_balances", fences=["notes"])
        self.take("accounting", "transactions", [
            {"account": "fund", "date": "2090-06-15", "currency": "USD", "amount": "1000.00", "kind": "gift"},
        ])
        self._take_fenced("accounting", "transactions", [
            {"account": "notes_acct", "date": "2090-06-15", "currency": "USD", "amount": "250.00", "kind": "gift"},
        ], table="notes_tx", fences=["notes"])
        req = {"currency": "USD", "start": "2090-01-01", "end": "2090-06-30", "interval": "month",
               "selected": {"classifications": ["c1"], "milestones": ["m1"], "values": []}}
        history = financial_series.series(self.ws, req)["marriage"]["history"]
        assets = {a["item"]: a for a in history["assets"]}
        gift_event = next(e for e in assets["fund"]["events"] if e["kind"] == "gift")
        self.assertEqual(gift_event["party"], "Robin")
        gift_anchor = next(a for a in history["anchors"] if a["id"] == "gift")
        self.assertEqual(gift_anchor["status"], "supported")
        self.assertIn("Robin · Fund · 1000.00 USD on 2090-06-15", gift_anchor["reason"])

        notes_asset = assets["notes_acct"]
        self.assertIsNone(notes_asset["change"])
        self.assertTrue(all(e["amount"] is None and e["sharing"] == "unresolved" for e in notes_asset["events"]))
        self.assertFalse(any(e["kind"] == "gift" for e in notes_asset["events"]))

    def test_signed_zero_amounts_normalize_to_zero(self):
        # negative zero balances, transactions, and zero deltas normalize to "0".
        self.take("financial-chronology", "items", [
            {"item": "fund", "kind": "asset", "title": "Cedar fund", "owner": "Robin"},
        ])
        self.take("accounting", "balances", [
            {"account": "fund", "date": "2090-02-15", "balance": "-0.00", "currency": "USD", "owner": "Robin", "kind": "asset"},
            {"account": "fund", "date": "2090-03-15", "balance": "-0.00", "currency": "USD", "owner": "Robin", "kind": "asset"},
        ])
        self.take("accounting", "transactions", [
            {"account": "fund", "date": "2090-02-20", "currency": "USD", "amount": "-0.00", "kind": "contribution"},
        ])
        req = {"currency": "USD", "start": "2090-01-01", "end": "2090-03-31", "interval": "month",
               "selected": {"classifications": [], "milestones": [], "values": []}}
        history = financial_series.series(self.ws, req)["marriage"]["history"]
        fund = next(a for a in history["assets"] if a["item"] == "fund")
        self.assertEqual(fund["change"], "0")
        for ev in fund["events"]:
            self.assertEqual(ev["amount"], "0")
