"""The marriage narrative of a finance series, over invented records."""
import json
from pathlib import Path
import tempfile
import unittest

from collator import ROOT, financial_series, package_tables, packages, records, sources, workspace
from _helpers import TempCache

ITEMS = [
    ("savings", "asset", "Savings", "petitioner"), ("account", "asset", "Account", "respondent"),
    ("loan", "debt", "Loan", "petitioner"), ("heirloom", "asset", "Heirloom", "petitioner"),
    ("boat", "asset", "Boat", "joint"),
]
CLASSES = {"savings": "marital", "account": "marital", "loan": "marital", "heirloom": "nonmarital"}
AMOUNTS = {"savings": "100.10", "account": "200.20", "loan": "40.0000000000000000000000000001", "heirloom": "7.00", "boat": "9"}
ALL = ("dating", "wedding", "apart")


class MarriageNarrativeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.root = Path(self.directory.name)
        self.ws = workspace.init(self.root / "workspace", "research-archive")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)

    def take(self, package, dataset, rows):
        path = self.root / (dataset + ".json")
        path.write_text(json.dumps([{"id": "R%d" % index, **row} for index, row in enumerate(rows, 1)]), encoding="utf-8")
        package_tables.import_table(self.ws, package, dataset, path, table=dataset + "_rows", why="invented narrative")

    def load(self, *, milestones=None, positions=None, allocations=None, balances=None, classes=None, transactions=()):
        chronology = "financial-chronology"
        self.take(chronology, "items", [dict(zip(("item", "kind", "title", "owner"), row)) for row in ITEMS])
        if balances is None:
            balances = [(day, item) for day in ("2090-01-31", "2090-02-28", "2090-03-31", "2090-04-30") for item in AMOUNTS]
        self.take("accounting", "balances", [
            {"date": day, "account": item, "currency": "USD", "balance": AMOUNTS[item], "kind": "asset",
             "owner": next(row[3] for row in ITEMS if row[0] == item)} for day, item in balances])
        self.take(chronology, "classifications", classes or [
            {"decision": "c-" + item, "item": item, "component": "whole", "classification": value, "posture": "reviewed",
             "reviewer": "reviewer-a", "date": "2090-01-01"} for item, value in CLASSES.items()])
        self.take(chronology, "milestones", milestones or [
            {"milestone": "dating", "date": "2089-06-01", "kind": "dating", "posture": "agreed"},
            {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
            {"milestone": "apart", "date": "2090-04-01", "kind": "financial_separation", "posture": "agreed"},
            {"milestone": "left", "date": "2090-03-10", "kind": "separation", "posture": "agreed"}])
        self.take(chronology, "positions", positions or [
            {"position": "split", "date": "2090-03-15", "effective": "2090-04-01", "kind": "agreement"}])
        self.take(chronology, "allocations", allocations or [
            {"allocation": "a1", "position": "split", "item": "savings", "component": "whole", "party": "respondent", "share": "1"},
            {"allocation": "a2", "position": "split", "item": "loan", "component": "whole", "party": "petitioner", "share": "1"},
            {"allocation": "a3", "position": "split", "item": "account", "component": "whole", "party": "respondent", "share": "0.5"},
            {"allocation": "a4", "position": "split", "item": "account", "component": "whole", "party": "petitioner", "share": "0.5"}])
        if transactions:
            self.take("accounting", "transactions", list(transactions))

    def request(self, milestones=ALL, position="split", classes=CLASSES, **extra):
        return {
            "start": "2090-01-01", "end": "2090-04-30", "currency": "USD", "interval": "month",
            "selected": {"values": [], "classifications": ["c-" + item for item in classes], "milestones": list(milestones)},
            **({"position": position} if position else {}), **extra,
        }

    def narrative(self, *args, **kwargs):
        return financial_series.series(self.ws, self.request(*args, **kwargs))["marriage"]

    def drawn(self, section, day):
        lanes = {lane["id"]: lane for lane in section["lanes"]}
        point = next(point for point in section["points"] if point["date"] == day)
        self.assertEqual(set(point["values"]), set(lanes))
        return sorted(
            (lanes[key]["sharing"], lanes[key]["metric"], lanes[key]["party"] or "", lanes[key]["position"] or "", value["amount"])
            for key, value in point["values"].items() if value["state"] == "known")

    def codes(self, section):
        return {entry["code"] for entry in section["limitations"]}

    def load_division(self, *, positions=None, allocations=None, classes=None):
        self.load(
            positions=positions or [dict(position="split", kind="order", date="2090-03-15", effective="2090-03-20")],
            classes=classes or [dict(item="account", component="whole", classification="marital",
                                     decision="c-account", posture="ordered", date="2090-03-15")],
            allocations=allocations)

    def test_division_keeps_its_stated_day_and_sources_without_moving_money(self):
        original = self.root / "terms.txt"
        original.write_text("Invented order dividing the account.\n")
        sid = sources.add_paths(self.ws, [original]).added[0]["id"]
        term = dict(position="split", item="account", component="whole", source=sid, locator=sid + "#l1")
        self.load_division(allocations=[
            dict(term, party="respondent", allocation="b", share="0.39999999999999999999999999999", review="verified"),
            dict(term, party="petitioner", allocation="a", share="0.60000000000000000000000000001")])
        self.take("financial-chronology", "transfers", [
            dict(transfer="paid", item="account", component="whole", party="respondent", position="split",
                 allocation="b", date="2090-04-21", kind="payment", amount="13.45", currency="USD")])
        before = self.ws.records_log.read_bytes()
        section = self.narrative(classes=["account"])
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        division, = section["divisions"]
        self.assertEqual({k: v for k, v in division.items() if k not in ("references", "provenance")}, {
            "item": "account", "title": "Account", "position": "split", "kind": "order",
            "entered": "2090-03-15", "effective": "2090-03-20", "until": None,
            "shares": [
                {"party": "petitioner", "share": "0.60000000000000000000000000001", "allocation": "a"},
                {"party": "respondent", "share": "0.39999999999999999999999999999", "allocation": "b"}]})
        self.assertEqual({origin["id"] for origin in division["provenance"]}, {
            "allocations_rows/R1", "allocations_rows/R2", "positions_rows/R1", "items_rows/R2",
            "milestones_rows/R2", "classifications_rows/R1"})
        self.assertEqual([ref["at"] for ref in division["references"]], [sid + "#l1"])
        self.assertEqual([(row["date"], row["amount"]) for row in section["transitions"]
                          if row["kind"] == "actual_transfer"], [("2090-04-21", "13.45")])
        unselected = self.narrative(position=None, classes=["account"])
        self.assertEqual(unselected["divisions"], [])
        for key in ("points", "lanes", "phases"):
            self.assertEqual(section[key], unselected[key])
        self.assertEqual(self.narrative(milestones=["wedding"], classes=["account"])["divisions"], [division])
        self.assertEqual(self.narrative(milestones=["apart"], classes=["account"])["divisions"], [])
        self.assertEqual(self.narrative(classes=[])["divisions"], [])

    def test_division_requires_complete_unambiguous_explicit_shares(self):
        positions, allocations = [], []
        cases = {
            "exact": {}, "almost": {"share": "0.49999999999999999999999999999"},
            "over": {"share": "0.51"}, "missing": {"share": None}, "invalid": {"share": "half"},
            "same": {"party": "PETITIONER"}, "component": {"component": "principal"},
            "amount": {"amount": "10.00"}, "fixed": {"award_basis": "fixed_amount"}, "cash": {"share": "$0.50"},
            "unreviewed": {"review": "unreviewed"}, "disputed": {"review": "disputed"},
            "pending": {"review": "pending"}, "duplicate": {"allocation": "duplicate-a"},
            "mixed": {}, "partial": {}, "other_currency": {"currency": "EUR"},
        }
        for name, change in cases.items():
            positions.append(dict(position=name, date="2090-03-16", effective="2090-04-01", kind="agreement"))
            term = dict(item="account", position=name, component="whole", share="0.50")
            allocations.append(dict(term, party="petitioner", allocation=name + "-a"))
            if name != "partial":
                allocations.append({**term, "party": "respondent", "allocation": name + "-b", **change})
            if name == "mixed":
                allocations.append(dict(term, party="third", allocation="extra", component="part", share="0"))
        self.load_division(positions=positions, allocations=allocations)
        for name in cases:
            with self.subTest(name=name):
                divisions = self.narrative(position=name, classes=["account"])["divisions"]
                self.assertEqual([row["position"] for row in divisions], ["exact"] if name == "exact" else [])

    def test_division_requires_selected_established_marital_decision_by_effective_day(self):
        base = dict(item="account", component="whole", classification="marital", posture="reviewed", date="2090-03-20")
        cases = {"named": {"reviewer": "reviewer-a"}, "unnamed": {}, "late": {"posture": "agreed", "date": "2090-03-21"},
                 "assertion": {"posture": "asserted"}, "other": {"classification": "nonmarital", "posture": "agreed"},
                 "pending": {"posture": "ordered", "review": "pending"}, "part": {"component": "part", "posture": "ordered"}}
        self.load_division(classes=[{**base, "decision": "c-" + name, **changes} for name, changes in cases.items()])
        for name in cases:
            with self.subTest(name=name):
                self.assertEqual(len(self.narrative(classes=[name])["divisions"]), int(name == "named"))
        self.assertEqual(self.narrative(classes=["named", "part"])["divisions"], [])

    def test_division_dates_and_replacement_are_exclusive(self):
        base = dict(date="2090-03-15", kind="agreement")
        self.load_division(positions=[
            dict(base, position="split", effective="2090-03-20", termination="2090-04-25"),
            dict(base, position="draft", effective="2090-03-25", supersedes="split", kind="proposal"),
            dict(base, position="new", effective="2090-04-15", supersedes="split", kind="order")])
        division, = self.narrative(classes=["account"], start="2090-04-01")["divisions"]
        self.assertEqual((division["kind"], division["effective"], division["until"]),
                         ("agreement", "2090-03-20", "2090-04-15"))
        self.assertEqual({p["id"] for p in division["provenance"] if p["dataset"] == "positions"},
                         {"positions_rows/R1", "positions_rows/R3"})
        self.assertEqual(self.narrative(classes=["account"], start="2090-04-15")["divisions"], [])
        self.assertEqual(self.narrative(classes=["account"], milestones=["wedding"], end="2090-03-19")["divisions"], [])
        self.assertEqual(self.narrative(classes=["account"], position="new")["divisions"], [])

    def test_division_with_undated_replacement_or_withheld_terms_is_suppressed(self):
        self.load_division(positions=[
            dict(position="split", date="2090-03-15", effective="2090-03-20", kind="order"),
            dict(position="new", date="2090-04-15", supersedes="split", kind="order")])
        self.assertEqual(self.narrative(classes=["account"])["divisions"], [])
        self.assertEqual(len(self.narrative(classes=["account"], end="2090-04-14")["divisions"]), 1)
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "allocations_rows/R3", ["restricted"], why="withhold one share")
        for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            section = self.narrative(classes=["account"], end="2090-04-14", **options)
            self.assertEqual(section["divisions"], [])
            self.assertNotIn("allocations_rows/R3", json.dumps(section))

    def test_division_excludes_missing_or_empty_windows_and_non_evidence(self):
        positions, allocations = [], []
        for name, fields in (("dated", {"effective": "2090-03-20", "termination": "2090-04-10"}),
                             ("missing", {}), ("empty", {"effective": "2090-03-21", "termination": "2090-03-21"}),
                             ("reversed", {"effective": "2090-03-22", "termination": "2090-03-21"})):
            positions.append(dict(position=name, date="2090-03-15", kind="order", **fields))
            for party in ("north", "south"):
                allocations.append(dict(position=name, allocation=name + party, item="account", component="whole",
                                        party=party, share="0.50"))
        self.load_division(positions=positions, allocations=allocations)
        for name in ("missing", "empty", "reversed"):
            self.assertEqual(self.narrative(position=name, classes=["account"])["divisions"], [])
        division, = self.narrative(position="dated", classes=["account"])["divisions"]
        self.assertEqual(division["until"], "2090-04-10")
        self.assertEqual(self.narrative(position="dated", classes=["account"], start="2090-04-10")["divisions"], [])
        records.set_fences(self.ws, "allocations_rows/R1", ["notes"], why="invented annotation")
        self.assertEqual(self.narrative(position="dated", classes=["account"])["divisions"], [])

    def test_division_excludes_items_already_sold(self):
        self.load_division()
        self.take("financial-chronology", "transfers", [
            dict(transfer="sale", item="account", component="whole", party="respondent", date="2090-03-18",
                 kind="sale", amount="23.45", currency="USD")])
        self.assertEqual(self.narrative(classes=["account"])["divisions"], [])

    def test_dated_entire_item_changes_only_on_its_evidence_day(self):
        common = dict(item="savings", component="whole", posture="reviewed", reviewer="Example reviewer")
        self.load(classes=[
            dict(common, decision="first", date="2090-01-01", classification="nonmarital"),
            dict(common, decision="later", date="2090-03-10", classification="marital"),
            dict(common, decision="rival", date="2090-03-10", classification="nonmarital"),
        ])
        request = self.request(classes=(), position=None)
        request["selected"]["classifications"] = ["later", "first"]
        result = financial_series.series(self.ws, request)
        decisions = [next(row for row in point["items"] if row["item"] == "savings")["classification"]
                     for point in result["points"]]
        self.assertEqual([row["decision"] for row in decisions], ["first", "first", "later", "later"])
        self.assertEqual([row["origin"]["id"] for row in decisions[:3]], ["classifications_rows/R1"] * 2 + ["classifications_rows/R2"])
        narrative = result["marriage"]
        self.assertIn(("separate", "assets", "petitioner", "", "100.10"), self.drawn(narrative, "2090-02-28"))
        self.assertIn(("shared", "assets", "", "", "100.10"), self.drawn(narrative, "2090-03-31"))
        changes = [(row["date"], row["decision"]) for row in narrative["transitions"]
                   if row["kind"] == "classification_change"]
        self.assertEqual(changes, [("2090-01-01", "first"), ("2090-03-10", "later")])
        clipped = financial_series.series(self.ws, dict(request, start="2090-02-07"))["marriage"]
        self.assertIn(("separate", "assets", "petitioner", "", "100.10"), self.drawn(clipped, "2090-02-28"))
        self.assertNotIn("first", [row.get("decision") for row in clipped["transitions"]])
        request["selected"]["classifications"].append("rival")
        with self.assertRaises(financial_series.SeriesError) as caught:
            financial_series.series(self.ws, request)
        self.assertEqual(caught.exception.code, "conflicting_classification_selection")

    def test_untrusted_classifications_do_not_assign_ownership_or_create_transitions(self):
        classes = []
        for item, status in zip(AMOUNTS, ["rejected", "pending", "unreviewed", "disputed", "assumed"]):
            classes.append(dict(item=item, component="whole", date="2090-01-01", decision="c-" + item,
                                posture="reviewed", reviewer="Example reviewer", review=status,
                                classification="nonmarital" if item == "heirloom" else "marital"))
        self.load(classes=classes)
        result = financial_series.series(self.ws, self.request(classes=AMOUNTS))
        section = result["marriage"]
        self.assertEqual({row[0] for row in self.drawn(section, "2090-02-28")}, {"unresolved"})
        self.assertFalse(any(row["kind"] == "classification_change" for row in section["transitions"]))
        self.assertTrue(all(row["classification"] is None for row in result["points"][1]["items"]))
        self.assertEqual({issue["item"] for issue in result["issues"]
                          if issue["code"] == "classification_review_required"}, set(AMOUNTS))
        self.assertEqual(result["points"][1]["totals"]["assets"]["amount"], "316.30")

    def test_safe_date_before_later_dispute_never_masks_its_review_gap(self):
        common = dict(item="savings", component="whole", posture="reviewed", classification="marital",
                      reviewer="Example reviewer")
        self.load(classes=[
            dict(common, decision="first", date="2090-01-01"),
            dict(common, decision="pending", date="2090-03-03", review="disputed"),
        ])
        request = self.request(classes=(), position=None)
        for ids in (["first"], ["first", "pending"]):
            with self.subTest(selected=ids):
                request["selected"]["classifications"] = ids
                result = financial_series.series(self.ws, request)
                section = result["marriage"]
                self.assertIn(("shared", "assets", "", "", "100.10"), self.drawn(section, "2090-02-28"))
                self.assertIn(("unresolved", "assets", "petitioner", "", "100.10"), self.drawn(section, "2090-03-31"))
                self.assertFalse(any(row.get("decision") == "pending" for row in section["transitions"]))

    def test_unconfirmed_transfer_or_sale_cannot_move_or_retire_an_item(self):
        self.load()
        common = dict(item="savings", component="whole", date="2090-03-08", party="respondent",
                      amount="10", currency="USD", kind="payment")
        self.take("financial-chronology", "transfers", [
            dict(common, transfer="pending", review="pending"),
            dict(common, transfer="denied", review="rejected", kind="sale"),
            dict(common, transfer="disputed", review="disputed"),
            dict(common, transfer="valid", review="verified"),
        ])
        result = financial_series.series(self.ws, self.request(position=None, classes=["savings"]))
        for collection in (result["events"], result["marriage"]["transitions"]):
            self.assertEqual([row["transfer"] for row in collection if row.get("transfer")], ["valid"])
        self.assertEqual(sum(issue["code"] == "transfer_review_required" for issue in result["issues"]), 3)
        self.assertIn(("shared", "assets", "", "", "100.10"), self.drawn(result["marriage"], "2090-03-31"))

    def test_lanes_converge_and_diverge_with_exact_amounts(self):
        self.load()
        section = self.narrative()
        self.assertEqual([(row["id"], row["since"], row["until"]) for row in section["phases"]], [
            ("dating", "2089-06-01", "2090-02-01"), ("marriage", "2090-02-01", "2090-04-01"),
            ("financial_separation", "2090-04-01", None)])
        separate = ("separate", "assets", "petitioner", "", "7.00")
        boat = ("unresolved", "assets", "joint", "", "9")
        loan = "40.0000000000000000000000000001"
        self.assertEqual(self.drawn(section, "2090-01-31"), sorted([
            separate, boat, ("unresolved", "assets", "petitioner", "", "100.10"),
            ("unresolved", "assets", "respondent", "", "200.20"), ("unresolved", "debts", "petitioner", "", loan)]))
        for day in ("2090-02-28", "2090-03-31"):
            self.assertEqual(self.drawn(section, day), sorted([
                separate, boat, ("shared", "assets", "", "", "300.30"), ("shared", "debts", "", "", loan)]))
        # Half shares are not apportioned: the account stays its own unresolved lane.
        self.assertEqual(self.drawn(section, "2090-04-30"), sorted([
            separate, boat, ("separate", "assets", "respondent", "split", "100.10"),
            ("separate", "debts", "petitioner", "split", loan), ("unresolved", "assets", "respondent", "", "200.20")]))
        self.assertIn("allocation_unsupported", self.codes(section))
        lanes = {lane["id"]: lane for lane in section["lanes"]}
        wedding = next(row for row in section["transitions"] if row["kind"] == "marriage")
        apart = next(row for row in section["transitions"] if row["kind"] == "financial_separation")
        self.assertEqual({lanes[lane]["sharing"] for lane in wedding["from_lanes"]}, {"unresolved"})
        self.assertEqual({lanes[lane]["sharing"] for lane in wedding["to_lanes"]}, {"shared"})
        self.assertEqual(apart["from_lanes"], wedding["to_lanes"])
        self.assertEqual({lanes[lane]["position"] for lane in apart["to_lanes"]}, {"split", None})
        heirloom = next(lane["id"] for lane in section["lanes"] if lane["classification"] == "nonmarital")
        for row in section["transitions"]:
            if row.get("decision") != "c-heirloom":
                self.assertNotIn(heirloom, row["from_lanes"] + row["to_lanes"])
        self.assertEqual({lane["role"] for lane in section["lanes"] if lane["party"] == "joint"}, {None})
        self.assertIsNone(next(lane for lane in section["lanes"] if lane["sharing"] == "shared")["role"])
        json.dumps(section, allow_nan=False)
        self.assertEqual(self.narrative(), section)

    def test_lanes_name_their_member(self):
        self.load()
        section = self.narrative()
        named = {(lane["sharing"], lane["metric"], lane["position"], lane["member"], lane["title"]) for lane in section["lanes"]}
        self.assertTrue({
            ("separate", "assets", "split", "savings", "Savings"), ("separate", "debts", "split", "loan", "Loan"),
            ("unresolved", "assets", None, "savings", "Savings"), ("shared", "assets", None, None, None),
            ("separate", "assets", None, None, None)} <= named)
        for lane in section["lanes"]:
            self.assertLessEqual({"member", "title"}, set(lane))
            if lane["position"]:
                self.assertEqual(lane["id"].rsplit("/", 1)[1], "-")

    def test_an_allocated_lane_of_several_items_names_none(self):
        self.load(allocations=[
            {"allocation": "a" + item, "position": "split", "item": item, "component": "whole", "party": "respondent", "share": "1"}
            for item in ("savings", "account")])
        section = self.narrative()
        lane, = [lane for lane in section["lanes"] if lane["position"]]
        self.assertEqual((lane["member"], lane["title"]), (None, None))
        value = section["points"][-1]["values"][lane["id"]]
        self.assertEqual((value["amount"], value["items"]), ("300.30", ["account", "savings"]))

    def test_no_event_is_inferred_from_a_related_record(self):
        self.load()
        section = self.narrative(milestones=["left"], position=None)
        self.assertEqual(section["phases"], [])
        self.assertNotIn("shared", {lane["sharing"] for lane in section["lanes"]})
        milestone, = [row for row in section["transitions"] if "milestone" in row]
        self.assertEqual((milestone["kind"], milestone["milestone_kind"]), ("other", "separation"))
        self.assertEqual(sum(row["code"] == "phase_unsupported" for row in section["limitations"]), 3)

    def test_party_assertion_conflict_and_order_establish_nothing(self):
        self.load(milestones=[
            {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
            {"milestone": "wedding-2", "date": "2090-03-01", "kind": "marriage", "posture": "agreed"},
            {"milestone": "apart", "date": "2090-04-01", "kind": "financial_separation", "posture": "asserted"},
            {"milestone": "early", "date": "2090-01-05", "kind": "financial_separation", "posture": "agreed"}])
        section = self.narrative(milestones=["wedding", "apart"])
        self.assertEqual([(row["id"], row["until"]) for row in section["phases"]], [("marriage", None)])
        self.assertTrue({"event_posture_unsupported", "allocation_without_separation"} <= self.codes(section))
        section = self.narrative(milestones=["wedding", "wedding-2"], position=None)
        self.assertEqual(section["phases"], [])
        self.assertIn("event_conflict", self.codes(section))
        section = self.narrative(milestones=["wedding", "early"])
        self.assertEqual(section["phases"], [])
        self.assertIn("event_order_conflict", self.codes(section))

    def test_recorded_and_effective_dates_stay_distinct(self):
        self.load(positions=[
            {"position": "split", "date": "2090-03-15", "effective": "2090-04-20", "kind": "order"},
            {"position": "undated", "date": "2090-03-16", "kind": "agreement"}])
        section = self.narrative()
        instruments = [(row["date"], row["kind"], row["position"], bool(row["to_lanes"]))
                       for row in section["transitions"] if "position" in row]
        self.assertEqual(instruments, [
            ("2090-03-15", "instrument_entry", "split", False), ("2090-03-16", "instrument_entry", "undated", False),
            ("2090-04-20", "instrument_effective", "split", True)])
        section = self.narrative(position="undated")
        self.assertIn("position_effective_date_missing", self.codes(section))
        self.assertEqual({lane["position"] for lane in section["lanes"]}, {None})
        self.assertNotIn("shared", {row[0] for row in self.drawn(section, "2090-04-30")})
        with self.assertRaises(financial_series.SeriesError) as caught:
            self.narrative(position="not-visible")
        self.assertEqual(caught.exception.code, "invalid_position_selection")

    def test_supersession_starts_at_the_successors_effective_date(self):
        self.load(positions=[
            {"position": "split", "date": "2090-03-15", "effective": "2090-04-01", "kind": "agreement"},
            {"position": "new", "date": "2090-04-15", "effective": "2090-05-01", "kind": "order", "supersedes": "split"},
            {"position": "draft", "date": "2090-04-03", "effective": "2090-04-05", "kind": "proposal", "supersedes": "split"},
        ], balances=[(day, item) for day in ("2090-04-30", "2090-05-01") for item in AMOUNTS])
        section = self.narrative()
        self.assertIn("position_superseded", self.codes(section))
        self.assertIn(("separate", "assets", "respondent", "split", "100.10"), self.drawn(section, "2090-04-30"))
        self.assertNotIn("instrument_termination", {row["kind"] for row in section["transitions"]})
        for position in ("split", None):
            result = financial_series.series(self.ws, self.request(start="2090-04-30", end="2090-05-01", position=position))
            self.assertEqual(result["events"], [], "neither entry occurred in these dates")
            section = result["marriage"]
            self.assertEqual({row[3] for row in self.drawn(section, "2090-05-01")}, {""})
            effective, ending = section["transitions"]
            self.assertEqual((effective["date"], effective["kind"], effective["position"]),
                             ("2090-05-01", "instrument_effective", "new"))
            self.assertEqual((ending["date"], ending["kind"], ending["position"], ending["superseded_by"]),
                             ("2090-05-01", "instrument_termination", "split", ["new"]))
            self.assertEqual((ending["entry_date"], ending["effective"], ending["termination"]),
                             ("2090-03-15", "2090-04-01", None))
            self.assertEqual({ref["id"] for ref in ending["provenance"]}, {"positions_rows/R1", "positions_rows/R2"})

    def test_stated_termination_and_undated_successor_are_different(self):
        self.load(positions=[
            {"position": "split", "date": "2090-03-15", "effective": "2090-04-01", "kind": "agreement",
             "termination": "2090-04-20"},
            {"position": "replacement", "date": "2090-04-15", "kind": "order", "supersedes": "split"},
        ], balances=[(day, "savings") for day in ("2090-04-14", "2090-04-15", "2090-04-20")])
        section = self.narrative(start="2090-04-14", end="2090-04-20")
        self.assertIn("supersession_effective_date_unknown", self.codes(section))
        self.assertIn(("separate", "assets", "respondent", "split", "100.10"), self.drawn(section, "2090-04-14"))
        self.assertEqual({row[3] for row in self.drawn(section, "2090-04-20")}, {""})
        self.assertEqual([(row["date"], row["kind"]) for row in section["transitions"]],
                         [("2090-04-15", "instrument_entry"), ("2090-04-20", "instrument_termination")])
        ending = section["transitions"][-1]
        self.assertEqual(ending["superseded_by"], [])
        self.assertEqual([origin["id"] for origin in ending["provenance"]], ["positions_rows/R1"])

    def test_classification_posture_date_and_unknown_stay_unresolved(self):
        self.load(classes=[
            {"decision": "c-savings", "item": "savings", "component": "whole", "classification": "marital",
             "posture": "asserted", "date": "2090-01-01"},
            {"decision": "c-account", "item": "account", "component": "whole", "classification": "marital",
             "posture": "reviewed", "reviewer": "reviewer-a", "date": "2090-03-05"},
            {"decision": "c-loan", "item": "loan", "component": "whole", "classification": "mixed",
             "posture": "reviewed", "reviewer": "reviewer-a", "date": "2090-01-01"}])
        section = self.narrative(classes=("savings", "account", "loan"), position=None)
        february = self.drawn(section, "2090-02-28")
        self.assertEqual({row[0] for row in february}, {"unresolved"})
        self.assertEqual(len(february), 5)
        shared = [row for row in self.drawn(section, "2090-03-31") if row[0] == "shared"]
        self.assertEqual(shared, [("shared", "assets", "", "", "200.20")])
        wedding = next(row for row in section["transitions"] if row["kind"] == "marriage")
        self.assertEqual((wedding["from_lanes"], wedding["to_lanes"]), ([], []))
        decisions = [(row["date"], row["decision"], row["posture"]) for row in section["transitions"]
                     if row["kind"] == "classification_change"]
        self.assertEqual(decisions, [("2090-01-01", "c-loan", "reviewed"), ("2090-03-05", "c-account", "reviewed")])

    def test_midmonth_phase_flows_stocks_and_exact_requests_agree(self):
        self.ws = workspace.init(self.root / "court", "court-matter")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)
        self.load(milestones=[
            {"milestone": "wedding", "date": "2090-06-07", "kind": "marriage", "posture": "agreed"},
            {"milestone": "breakdown", "date": "2090-06-20", "kind": "marital_breakdown", "posture": "reviewed"},
            {"milestone": "apart", "date": "2090-07-12", "kind": "financial_separation", "posture": "stipulated"},
            {"milestone": "final", "date": "2090-07-31", "kind": "decree", "posture": "ordered"},
        ], balances=[("2090-06-05", "savings"), ("2090-06-08", "account"), ("2090-06-24", "savings")],
           transactions=[{"date": day, "account": "operating", "currency": "USD", "kind": kind, "amount": amount,
                          "owner": "petitioner", "transaction_id": "posting-" + day}
                         for day, kind, amount in [("2090-06-05", "income", "6000"), ("2090-06-10", "expense", "-1200.01"),
                                                  ("2090-07-11", "expense", "-0.00000000000000000001"),
                                                  ("2090-07-12", "income", "19"), ("2090-07-31", "expense", "-4")]])
        chosen = ["wedding", "breakdown", "apart", "final"]
        section = self.narrative(milestones=chosen, position=None, start="2090-06-01", end="2090-07-31")
        self.assertEqual([(phase["id"], phase["since"], phase["until"]) for phase in section["phases"]],
                         [("marriage", "2090-06-07", "2090-07-12"), ("financial_separation", "2090-07-12", "2090-07-31"),
                          ("post_decree", "2090-07-31", None)])
        self.assertEqual([(p["interval"]["start"], p["interval"]["end"], p["date"]) for p in section["points"]],
                         [(start, end, end) for start, end in [("2090-06-01", "2090-06-06"), ("2090-06-07", "2090-06-30"),
                                                               ("2090-07-01", "2090-07-11"), ("2090-07-12", "2090-07-30"),
                                                               ("2090-07-31", "2090-07-31")]])
        before, june, july, separated, decree = section["points"]
        flow = {lane["metric"]: lane["id"] for lane in section["lanes"] if lane["metric"] in ("income", "spending")}
        income, spending = flow["income"], flow["spending"]
        self.assertEqual((before["values"][income]["amount"], before["values"][income]["observation_dates"]), ("6000", ["2090-06-05"]))
        for point in (june, july):
            value = point["values"][income]
            self.assertEqual((value["amount"], value["reason"], value["observation_dates"], value["provenance"]),
                             (None, "no_members", [], []))
        self.assertEqual((june["values"][spending]["amount"], june["values"][spending]["observation_dates"]),
                         ("1200.01", ["2090-06-10"]))
        self.assertEqual(july["values"][spending]["amount"], "0.00000000000000000001")
        self.assertEqual(separated["values"][income]["amount"], "19")
        self.assertEqual(decree["values"][spending]["amount"], "4")
        early = next(lane["id"] for lane in section["lanes"] if lane["member"] == "savings")
        self.assertEqual(before["values"][early]["observation_dates"], ["2090-06-05"])
        shared = next(lane["id"] for lane in section["lanes"] if lane["sharing"] == "shared" and lane["metric"] == "assets")
        value = june["values"][shared]
        self.assertEqual((value["amount"], value["observation_dates"]), ("300.30", ["2090-06-08", "2090-06-24"]))
        self.assertEqual({(r["id"], r["observation_date"]) for r in value["provenance"] if "observation_date" in r},
                         {("balances_rows/R2", "2090-06-08"), ("balances_rows/R3", "2090-06-24")})
        self.assertEqual(july["values"][shared]["observation_dates"], [])
        for start, end, amount in (("2090-06-07", "2090-07-11", "1200.01000000000000000001"),
                                   ("2090-06-10", "2090-06-10", "1200.01")):
            result = financial_series.series(self.ws, self.request(milestones=["wedding"], position=None,
                                                                    start=start, end=end, interval="range"))
            point, = result["points"]
            self.assertEqual((point["totals"]["income"]["state"], point["totals"]["spending"]["amount"]), ("no_contributors", amount))
            exact, = result["marriage"]["points"]
            self.assertEqual(exact["interval"], {"start": start, "end": end})
            self.assertEqual(exact["values"][spending]["amount"], amount)
        without_apart = self.narrative(milestones=["wedding", "breakdown", "final"], position=None,
                                       start="2090-06-01", end="2090-07-31")
        self.assertEqual([phase["id"] for phase in without_apart["phases"]], ["marriage", "post_decree"])
        self.assertEqual(without_apart["phases"][0]["until"], "2090-07-31")
        self.assertNotIn("financial_separation", [row["kind"] for row in without_apart["transitions"]])

    def test_same_day_separation_and_decree_split_an_exact_range_once(self):
        self.load(milestones=[
            {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
            {"milestone": "apart", "date": "2090-04-01", "kind": "financial_separation", "posture": "agreed"},
            {"milestone": "final", "date": "2090-04-01", "kind": "divorce_decree", "posture": "ordered"}])
        result = financial_series.series(self.ws, self.request(milestones=["wedding", "apart", "final"],
                                                               start="2090-03-31", end="2090-04-02", interval="range"))
        point, = result["points"]
        self.assertEqual((point["interval"]["start"], point["date"]), ("2090-03-31", "2090-04-02"))
        section = result["marriage"]
        self.assertEqual([p["interval"] for p in section["points"]], [
            {"start": "2090-03-31", "end": "2090-03-31"}, {"start": "2090-04-01", "end": "2090-04-02"}])
        self.assertEqual([(p["id"], p["until"]) for p in section["phases"]], [("marriage", "2090-04-01"), ("post_decree", None)])
        transitions = {row["kind"]: row for row in section["transitions"]}
        self.assertEqual(set(transitions), {"financial_separation", "instrument_effective", "post_decree"})
        self.assertTrue(transitions["financial_separation"]["to_lanes"])
        self.assertFalse(transitions["post_decree"]["to_lanes"])

    def test_unobserved_periods_and_partial_lanes_are_null(self):
        self.load(balances=[("2090-01-31", "savings"), ("2090-02-28", "account")])
        section = self.narrative()
        shared = next(lane["id"] for lane in section["lanes"] if lane["sharing"] == "shared" and lane["metric"] == "assets")
        states = [(point["values"][shared]["amount"], point["values"][shared]["state"], point["values"][shared]["reason"])
                  for point in section["points"]]
        self.assertEqual(states, [
            (None, "missing", "no_members"), (None, "partial", "unknown_members"),
            (None, "missing", "no_observation_in_period"), (None, "missing", "no_members")])

    def test_flows_keep_owner_and_native_locators(self):
        self.load(transactions=[
            {"date": "2090-01-05", "account": "wages", "currency": "USD", "amount": "10.10", "kind": "income",
             "owner": "petitioner", "transaction_id": "t1"},
            {"date": "2090-01-06", "account": "till", "currency": "USD", "amount": "-3.00", "kind": "expense",
             "owner": "", "transaction_id": "t2"},
            {"date": "2090-01-07", "account": "till", "currency": "USD", "amount": "-99", "kind": "support",
             "owner": "petitioner", "transaction_id": "t3"}])
        section = self.narrative()
        flows = [row for row in self.drawn(section, "2090-01-31") if row[1] in ("income", "spending")]
        self.assertEqual(flows, [("unresolved", "income", "petitioner", "", "10.10"), ("unresolved", "spending", "", "", "3.00")])
        for point in section["points"]:
            for value in point["values"].values():
                for origin in value["provenance"]:
                    self.assertEqual(len(origin["source_sha256"]), 64)
                    self.assertTrue(origin["origin"].startswith(origin["source"] + "#"))

    def test_event_keeps_its_original_reference(self):
        original = self.root / "note.txt"
        original.write_text("Invented agreement to separate finances.\n")
        sid = sources.add_paths(self.ws, [original]).added[0]["id"]
        self.load(milestones=[{"milestone": "apart", "date": "2090-04-01", "kind": "financial_separation",
                               "posture": "agreed", "source": sid, "locator": sid + "#l1"}])
        phase, = self.narrative(milestones=["apart"])["phases"]
        self.assertEqual([row["at"] for row in phase["references"]], [sid + "#l1"])

    def test_the_series_itself_is_unchanged(self):
        self.load()
        with_section = financial_series.series(self.ws, self.request(position=None))
        before = self.ws.records_log.read_bytes()
        with_position = financial_series.series(self.ws, self.request())
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        for key in ("points", "markers", "events", "issues", "coverage"):
            self.assertEqual(with_section[key], with_position[key], key)
        self.assertEqual(with_section["provenance"]["inputs"], with_position["provenance"]["inputs"])
        self.assertEqual(with_section["provenance"]["sources"], with_position["provenance"]["sources"])
        packages.remove(self.ws, "divorce-finance", why="generic workspace")
        generic = financial_series.series(self.ws, self.request(position=None))
        self.assertNotIn("marriage", generic)
        for key in ("points", "markers", "events", "issues", "coverage"):
            self.assertEqual(generic[key], with_section[key], key)
        with self.assertRaises(financial_series.SeriesError) as caught:
            financial_series.series(self.ws, self.request())
        self.assertEqual(caught.exception.code, "unsupported_package")

    def test_fenced_inputs_are_withheld_without_identity(self):
        self.load(positions=[
            {"position": "split", "date": "2090-03-15", "effective": "2090-04-01", "kind": "agreement"},
            {"position": "private-term", "date": "2089-10-15", "kind": "order", "effective": "2090-04-19"}])
        self.take("financial-chronology", "transfers", [
            {"transfer": "private-transfer", "item": "savings", "component": "whole", "party": "respondent",
             "date": "2090-04-21", "kind": "payment", "amount": "123.45", "currency": "USD"}])
        workspace.set_fence_policy(self.ws.root, "financial", [])
        records.set_fences(self.ws, "allocations_rows/R1", ["restricted"], why="withhold")
        records.set_fences(self.ws, "balances_rows/R1", ["restricted"], why="withhold")
        records.set_fences(self.ws, "positions_rows/R2", ["restricted"], why="withhold")
        records.set_fences(self.ws, "transfers_rows/R1", ["restricted"], why="withhold")
        for options in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            with self.subTest(options=options):
                section = self.narrative(**options)
                self.assertIn("allocation_coverage_withheld", self.codes(section))
                self.assertEqual({lane["position"] for lane in section["lanes"]}, {None})
                self.assertEqual({value["state"] for point in section["points"] for value in point["values"].values()}, {"withheld"})
                text = json.dumps(section)
                for identity in ("allocations_rows/R1", "balances_rows/R1", "positions_rows/R2", "transfers_rows/R1",
                                 "private-term", "private-transfer", "2090-04-19", "2090-04-21"):
                    self.assertNotIn(identity + '"', text)
        records.set_fences(self.ws, "milestones_rows/R3", ["restricted"], why="withhold")
        with self.assertRaises(financial_series.SeriesError) as hidden:
            self.narrative(boundary="ai")
        with self.assertRaises(financial_series.SeriesError) as absent:
            self.narrative(milestones=["absent"], boundary="ai")
        self.assertEqual(hidden.exception.code, absent.exception.code)
        self.assertEqual(len(self.narrative()["phases"]), 3)

    def test_conflicting_separation_or_decree_caps_marriage_and_routes_post_cutoff_to_unresolved(self):
        # (a) Conflicting financial_separation milestones cap marriage at the earliest cutoff and keep post-cutoff unresolved.
        self.load(
            milestones=[
                {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
                {"milestone": "apart1", "date": "2090-04-01", "kind": "financial_separation", "posture": "agreed"},
                {"milestone": "apart2", "date": "2090-05-01", "kind": "financial_separation", "posture": "stipulated"},
            ],
            balances=[(day, "savings") for day in ("2090-03-31", "2090-04-30", "2090-06-30")],
        )
        section = self.narrative(milestones=["wedding", "apart1", "apart2"], position=None,
                                 classes=["savings"], end="2090-06-30")
        self.assertEqual([(p["id"], p["since"], p["until"]) for p in section["phases"]],
                         [("marriage", "2090-02-01", "2090-04-01")])
        self.assertIn("event_conflict", self.codes(section))
        self.assertEqual(self.drawn(section, "2090-03-31"), [("shared", "assets", "", "", "100.10")])
        for day in ("2090-04-30", "2090-06-30"):
            self.assertEqual(self.drawn(section, day), [("unresolved", "assets", "petitioner", "", "100.10")])
        hist = next(a["events"] for a in section["history"]["assets"] if a["item"] == "savings")
        by_day = {e["date"]: e["sharing"] for e in hist if e["kind"] == "balance"}
        self.assertEqual(by_day, {"2090-03-31": "shared", "2090-04-30": "unresolved", "2090-06-30": "unresolved"})

        # (b) Mid-month conflicting post_decree milestones split the month at the earliest conflicting decree date.
        self.ws = workspace.init(self.root / "decree-conflict", "research-archive")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)
        self.load(
            milestones=[
                {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
                {"milestone": "decree1", "date": "2090-03-15", "kind": "decree", "posture": "ordered"},
                {"milestone": "decree2", "date": "2090-04-10", "kind": "divorce_decree", "posture": "ordered"},
            ],
            balances=[("2090-03-10", "savings"), ("2090-03-20", "savings")],
        )
        section = self.narrative(milestones=["wedding", "decree1", "decree2"], position=None, classes=["savings"])
        self.assertEqual([(p["id"], p["since"], p["until"]) for p in section["phases"]],
                         [("marriage", "2090-02-01", "2090-03-15")])
        self.assertIn(("shared", "assets", "", "", "100.10"), self.drawn(section, "2090-03-14"))
        self.assertIn(("unresolved", "assets", "petitioner", "", "100.10"), self.drawn(section, "2090-03-31"))
        hist = next(a["events"] for a in section["history"]["assets"] if a["item"] == "savings")
        by_day = {e["date"]: e["sharing"] for e in hist if e["kind"] == "balance"}
        self.assertEqual(by_day, {"2090-03-10": "shared", "2090-03-20": "unresolved"})

        # (c) Conflicting cutoff on or before marriage suppresses the marriage phase and all shared lanes.
        self.ws = workspace.init(self.root / "early-conflict", "research-archive")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)
        self.load(
            milestones=[
                {"milestone": "wedding", "date": "2090-02-01", "kind": "marriage", "posture": "agreed"},
                {"milestone": "apart1", "date": "2090-01-15", "kind": "financial_separation", "posture": "agreed"},
                {"milestone": "apart2", "date": "2090-04-01", "kind": "financial_separation", "posture": "stipulated"},
            ],
            balances=[("2090-02-28", "savings")],
        )
        section = self.narrative(milestones=["wedding", "apart1", "apart2"], position=None, classes=["savings"])
        self.assertEqual(section["phases"], [])
        self.assertEqual(self.drawn(section, "2090-02-28"), [("unresolved", "assets", "petitioner", "", "100.10")])

    def test_malformed_allocations_lacking_position_and_superseding_positions_lacking_kind_fail_closed(self):
        # (a) Malformed allocation row with blank position must block divisions and whole-item allocations.
        self.load_division(
            positions=[dict(position="split", kind="order", date="2090-03-15", effective="2090-04-01")],
            allocations=[
                dict(allocation="a1", position="split", item="account", component="whole", party="petitioner", share="0.50"),
                dict(allocation="a2", position="split", item="account", component="whole", party="respondent", share="0.50"),
                dict(allocation="a3", position="", item="account", component="whole", party="third", share="0.25"),
                dict(allocation="a4", position="split", item="savings", component="whole", party="respondent", share="1"),
            ],
            classes=[
                dict(item="account", component="whole", classification="marital", decision="c-account", posture="ordered", date="2090-03-15"),
                dict(item="savings", component="whole", classification="marital", decision="c-savings", posture="ordered", date="2090-03-15"),
            ],
        )
        section = self.narrative(classes=["account", "savings"])
        self.assertEqual(section["divisions"], [])
        self.assertIn("allocation_unsupported", self.codes(section))
        self.assertFalse(any(lane["position"] for lane in section["lanes"]))

        # (b) Superseding position row with blank kind must block divisions and whole-item allocations.
        self.ws = workspace.init(self.root / "blank-kind-successor", "research-archive")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(self.ws, ROOT / "packages" / name)
        self.load_division(
            positions=[
                dict(position="split", kind="order", date="2090-03-15", effective="2090-04-01"),
                dict(position="new-order", kind="", date="2090-04-10", effective="2090-04-15", supersedes="split"),
            ],
            allocations=[
                dict(allocation="a1", position="split", item="account", component="whole", party="petitioner", share="0.50"),
                dict(allocation="a2", position="split", item="account", component="whole", party="respondent", share="0.50"),
                dict(allocation="a4", position="split", item="savings", component="whole", party="respondent", share="1"),
            ],
            classes=[
                dict(item="account", component="whole", classification="marital", decision="c-account", posture="ordered", date="2090-03-15"),
                dict(item="savings", component="whole", classification="marital", decision="c-savings", posture="ordered", date="2090-03-15"),
            ],
        )
        section = self.narrative(classes=["account", "savings"])
        self.assertEqual(section["divisions"], [])
        self.assertIn("allocation_unsupported", self.codes(section))
        self.assertFalse(any(lane["position"] for lane in section["lanes"]))


if __name__ == "__main__":
    unittest.main()
