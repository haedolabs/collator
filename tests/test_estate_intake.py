"""Invented working papers. Review and mapping leave the record unchanged."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, CollatorError, estate_intake, package_tables, packages, records, sources, store, tables, workspace
from _helpers import PROFILES, TempCache, fence_for_index


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.init(PROFILES[0])

    def init(self, profile):
        self.ws = workspace.init(self.path / profile, profile)
        for name in ("accounting", "financial-chronology"):
            packages.install(self.ws, ROOT / "packages" / name)
        path = self.path / "sample.txt"
        path.write_text("Closing value 18.00\n")
        self.sid = sources.add_paths(self.ws, [path]).added[0]["id"]
        self.row = dict(id="K1", item="Fictional fund", kind="asset", holder="Aster", value="18.00",
                        as_of="2090-01-01", value_basis="stated", source_path=self.sid, locator="l1",
                        anchor="Closing value 18.00", status="reviewed", tax_class="example",
                        party_position="requested", party_forecast="25.00")

    def take(self, name, rows, **kwargs):
        path = self.path / (name + ".json")
        path.write_text(json.dumps(rows))
        return tables.add_table(self.ws, path, name, why="Invented working table", **kwargs)

    def prepare(self, row, dataset="balances", **changes):
        return estate_intake.prepare(self.ws, row_id=row["id"], fingerprint=row["fingerprint"], dataset=dataset,
                                     fields={**row["drafts"][dataset], **changes})

    def test_read_only_mapping_and_native_sources_on_both_profiles(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                if profile != PROFILES[0]:
                    self.init(profile)
                source = self.take("inventory", [self.row])["source"]
                before = records.fingerprint(self.ws)
                review = estate_intake.review(self.ws)
                row, = review["rows"]
                self.assertEqual(row["id"], "inventory/K1")
                self.assertEqual(row["origin"], source + "#row:1")
                self.assertEqual(row["sources"], [dict(source=self.sid, locator=self.sid + "#l1",
                                                        anchor=self.row["anchor"], check="found")])
                self.assertEqual(row["fields"]["party_forecast"], "25.00")
                self.assertEqual(row["drafts"]["balances"], dict(date="2090-01-01", kind="asset", balance="18.00"))
                self.assertEqual(row["drafts"]["items"], dict(title="Fictional fund", kind="asset"))
                for name in ("milestones", "transfers", "classifications", "positions", "allocations"):
                    self.assertEqual(row["drafts"][name], {})
                self.assertIn("Missing currency.", self.prepare(row)["missing"])
                draft = self.prepare(row, account="fund", currency="USD")
                self.assertEqual(draft["missing"], [])
                self.assertEqual(draft["status"], "review_required")
                self.assertIn("package import accounting balances", draft["handoff"])
                self.assertEqual(draft["sources"], row["sources"])
                self.assertEqual(records.fingerprint(self.ws), before)
                self.assertFalse(package_tables.read_rows(self.ws, "accounting", "balances")["rows"])

    def test_bounded_filtering_and_bound_ids(self):
        self.take("inventory", [dict(self.row, id=str(i), item=str(i)) for i in range(9)])
        self.take("other", [dict(title="Unrelated", date="2090-01-01")])
        self.take("catalog", [dict(item="fund", kind="asset", title="Fund")])
        package_tables.bind(self.ws, "financial-chronology", "items", "catalog", why="Invented inventory")
        with patch.object(store, "table_rows", side_effect=AssertionError("No full table materialization")):
            first = estate_intake.review(self.ws, query="inventory/2", limit=2)
            self.assertEqual(first["rows"], [])
            self.assertTrue(first["more"])
            page = estate_intake.review(self.ws, query="Inventory/2", limit=2, offset=first["next_offset"])
            self.assertEqual([row["id"] for row in page["rows"]], ["inventory/2"])
            self.assertEqual(page["items"], ["fund"])
            self.assertFalse(page["items_more"])
            self.assertEqual(len(estate_intake.review(self.ws)["rows"]), 9)

    def test_refuses_assistant_and_hides_fenced_references_before_search(self):
        self.take("inventory", [self.row])
        row, = estate_intake.review(self.ws)["rows"]
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(CollatorError, "person"):
                estate_intake.review(self.ws)
            with self.assertRaisesRegex(CollatorError, "person"):
                self.prepare(row)
        workspace.set_fence_policy(self.ws.root, "excluded", ["evidence"])
        self.ws = workspace.open_workspace(self.ws.root)
        sources.set_fences(self.ws, self.sid, add=["excluded"], why="Invented restriction")
        result = estate_intake.review(self.ws, query="fictional")
        self.assertEqual(result["withheld"], 1)
        self.assertNotIn("Fictional", json.dumps(result))
        self.assertNotIn(self.sid, json.dumps(result))
        with self.assertRaisesRegex(CollatorError, "unavailable"):
            self.prepare(row)

    def test_missing_or_disputed_proof_and_index_fence(self):
        self.take("private_rows", [self.row], fences=[fence_for_index(self.ws.profile)])
        self.take("inventory", [dict(self.row, source_path="unregistered.txt"),
                                dict(self.row, id="K2", anchor="Unstated words"),
                                dict(self.row, id="K3", locator="")])
        result = estate_intake.review(self.ws)
        self.assertEqual(result["withheld"], 1)
        self.assertNotIn("private_rows", json.dumps(result))
        self.assertEqual(len(result["rows"]), 3)
        for row in result["rows"]:
            self.assertTrue(row["missing"])
            draft = self.prepare(row, currency="USD", account="fund")
            self.assertNotIn("package import", draft["handoff"])

    def test_stale_rows_unsupported_fields_and_invalid_amounts(self):
        self.take("inventory", [self.row])
        row, = estate_intake.review(self.ws)["rows"]
        draft = self.prepare(row, date="2090-02-31", balance="1,2")
        self.assertIn("Invalid date in date.", draft["missing"])
        self.assertIn("Invalid decimal in balance.", draft["missing"])
        for raw in (dict(unknown="yes"), dict(balance=18.0)):
            with self.assertRaises(CollatorError):
                self.prepare(row, **raw)
        self.take("inventory", [dict(self.row, value="22")])
        with self.assertRaisesRegex(CollatorError, "changed"):
            self.prepare(row)
        for raw in (dict(offset=-1), dict(limit=0), dict(limit=True), dict(limit=10001), dict(query=None)):
            with self.assertRaises(CollatorError):
                estate_intake.review(self.ws, **raw)

    def test_no_transfer_or_balance_read_from_a_party_forecast(self):
        self.take("planning", [dict(self.row, position="Draft", party="Birch", amount="17",
                                    currency="USD", share="0.9", value_basis="forecast")])
        row, = estate_intake.review(self.ws)["rows"]
        self.assertEqual(row["drafts"]["positions"], {"position": "Draft", "party": "Birch"})
        for target in ("balances", "allocations", "transfers"):
            self.assertEqual(row["drafts"][target], {})
        self.assertIn("Check the documented fraction of the item.", self.prepare(row, "allocations", share="50")["missing"])

    def test_changed_original_stops_the_handoff(self):
        self.take("inventory", [self.row])
        row, = estate_intake.review(self.ws)["rows"]
        original = sources.verified_original(self.ws, sources.load_meta(self.ws, self.sid))
        original.chmod(0o600)
        original.write_text("A different text")
        with self.assertRaisesRegex(CollatorError, "changed"):
            self.prepare(row, account="fund", currency="USD")

    def test_tampered_derived_from_ancestor_original_stops_handoff(self):
        # prepare() must verify every derived_from ancestor original on disk.
        grandparent = self.path / "grandparent.txt"
        grandparent.write_text("Grandparent statement 18.00\n")
        gp_sid = sources.add_paths(self.ws, [grandparent]).added[0]["id"]
        parent = self.path / "parent.txt"
        parent.write_text("Parent extract 18.00\n")
        child = self.path / "child.txt"
        child.write_text("Closing value 18.00\nDerived child record\n")
        with self.ws.writing():
            parent_sid = sources._add(self.ws, sources.AddResult(), [], None, path=parent,
                                      derived_from=gp_sid + "#l1")["id"]
            child_sid = sources._add(self.ws, sources.AddResult(), [], None, path=child,
                                     derived_from=parent_sid + "#l1")["id"]
        self.assertEqual(sources.load_meta(self.ws, child_sid)["derived_from"], parent_sid + "#l1")
        self.assertEqual(sources.load_meta(self.ws, parent_sid)["derived_from"], gp_sid + "#l1")
        self.take("derived_inventory", [dict(self.row, source_path=child_sid)])
        row, = estate_intake.review(self.ws)["rows"]
        gp_orig = sources.verified_original(self.ws, sources.load_meta(self.ws, gp_sid))
        gp_orig.chmod(0o600)
        gp_orig.write_text("Tampered grandparent text\n")
        with self.assertRaisesRegex(CollatorError, "changed"):
            self.prepare(row, account="fund", currency="USD")

    def test_planning_qualifiers_block_actual_balance_milestone_and_transfer_handoffs(self):
        # forecast/proposal/scenario/projection rows cannot produce clean handoffs for actual datasets.
        self.take("scenarios", [dict(self.row, id="S1", item_id="fund", milestone="M1", date="2090-01-01",
                                     value_basis="projection", status="scenario")])
        row, = estate_intake.review(self.ws)["rows"]
        for target in ("balances", "transfers", "milestones"):
            self.assertEqual(row["drafts"][target], {})
        bal = self.prepare(row, "balances", account="fund", kind="asset", date="2090-01-01",
                           balance="18.00", currency="USD")
        self.assertTrue(bal["missing"])
        self.assertNotIn("package import", bal["handoff"])
