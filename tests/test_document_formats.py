"""Generic, versioned document formats and candidate-only suggestions."""
import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import (CollatorError, ROOT, cli_formats, document_formats, owned, package_tables,
                      packages, records, sources, tables, workspace)
from _helpers import TempCache


class DocumentFormatTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.ws = workspace.init(self.root / "study", "research-archive")

    def install(self, package, version="1.0.0", status="stable", with_layout=True):
        spec = {"status": status,
                "signatures": [{"pattern": r"Example Document", "weight": 3},
                               {"pattern": r"Account Summary", "weight": 2}]}
        if with_layout:
            spec["layout"] = {"entry": r"(?P<date>\d{4}-\d{2}-\d{2}) (?P<amount>[-\d.]+) (?P<description>.+)",
                              "ignore": ["Example Document"],
                              "controls": {"increases": r"Up: (?P<value>\d+)", "decreases": r"Down: (?P<value>\d+)"}}
        manifest = {"schema_version": 2, "id": package, "version": version, "fence": "private",
                    "capabilities": {"document_formats": {"native_v1": spec}}}
        path = self.root / (package + "-" + version + ".json")
        path.write_text(json.dumps(manifest))
        packages.install(self.ws, path)
        return manifest

    def test_exact_reference_and_non_accounting_layout(self):
        self.install("court-orders")
        item = document_formats.apply(self.ws, {"source": "src-0123456789ab", "series": "orders",
                                                "format": "court-orders@1.0.0:native_v1"})
        self.assertIn("entry", item["layout"])
        self.assertNotIn("format", item)
        self.assertEqual(document_formats.get(self.ws, "court-orders@1.0.0:native_v1")["status"], "stable")
        with self.assertRaises(CollatorError):
            document_formats.reference("court-orders:native_v1")
        with self.assertRaises(CollatorError):
            document_formats.get(self.ws, "court-orders@2.0.0:native_v1")

    def test_candidate_suggestions_do_not_select_or_authorize_a_layout(self):
        self.install("court-orders", status="candidate", with_layout=False)
        found = document_formats.candidates(self.ws, "Example Document\nAccount Summary\n")
        self.assertEqual([(row["format"], row["status"], row["score"], row["possible"]) for row in found],
                         [("court-orders@1.0.0:native_v1", "candidate", 5, 5)])
        with self.assertRaises(CollatorError):
            document_formats.get(self.ws, "court-orders@1.0.0:native_v1")

    def test_table_maps_and_conflicts_are_explicit(self):
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/apple-card-statements")
        ver = packages.get(self.ws, "apple-card-statements")["version"]
        item = document_formats.apply(self.ws, {"source": "src-0123456789ab", "series": "apple",
                                                "format": f"apple-card-statements@{ver}:csv_v1"})
        self.assertEqual(item["amount_sign"], -1)
        self.assertEqual(item["date_format"], "mdy")
        self.assertEqual(item["map"]["date"], "Transaction Date")
        with self.assertRaises(CollatorError):
            document_formats.apply(self.ws, {"format": f"apple-card-statements@{ver}:csv_v1", "amount_sign": 1})
        with self.assertRaises(CollatorError):
            document_formats.apply(self.ws, {"format": f"apple-card-statements@{ver}:csv_v1", "date_format": "dmy"})
        with self.assertRaises(CollatorError):
            document_formats.apply(self.ws, {"format": f"apple-card-statements@{ver}:monthly_native_v1"})

    def test_proven_apple_native_variants_have_exact_stable_references(self):
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/apple-card-statements")
        ver = packages.get(self.ws, "apple-card-statements")["version"]
        for name in ("monthly_without_installments_v1", "bundled_without_installments_v1", "monthly_installments_v1"):
            spec = document_formats.get(self.ws, f"apple-card-statements@{ver}:" + name)
            self.assertEqual(spec["status"], "stable")
            self.assertEqual(spec["amount_sign"], -1)
            self.assertTrue(spec["allow_preceding_entries"])
            self.assertIn("line_groups", spec["layout"])
            self.assertEqual(spec["layout"]["join_fields"], {"description": ["description", "description_suffix"]})
        financed = document_formats.get(self.ws, f"apple-card-statements@{ver}:monthly_installments_v1")
        self.assertIn("financed", {group["name"] for group in financed["layout"]["net_controls"]})

    def test_an_earlier_definition_remains_addressable(self):
        self.install("court-orders", version="1.0.0")
        self.install("court-orders", version="2.0.0")
        self.assertEqual(document_formats.get(self.ws, "court-orders@1.0.0:native_v1")["status"], "stable")
        with self.assertRaises(CollatorError):
            document_formats.get(self.ws, "court-orders@3.0.0:native_v1")

    def test_format_suggestion_can_use_a_local_model_without_authorizing_it(self):
        self.install("court-orders", status="candidate", with_layout=False)
        path = self.root / "example.txt"
        path.write_text("Example Document\nAccount Summary\n")
        sid = sources.add_paths(self.ws, [path]).added[0]["id"]
        found = cli_formats.propose(self.ws, sid)
        self.assertEqual(found["candidates"][0]["status"], "candidate")
        self.assertIsNone(found["model_choice"])
        reply = {"choices": [{"message": {"content": '{"format":"court-orders@1.0.0:native_v1"}'}}]}
        chosen = cli_formats.propose(self.ws, sid, use_model=True, model="invented", transport=lambda *args: reply)
        self.assertEqual(chosen["model_choice"], "court-orders@1.0.0:native_v1")
        with self.assertRaises(CollatorError):
            document_formats.get(self.ws, "court-orders@1.0.0:native_v1")

    def test_bundled_format_packs_are_versioned_and_explicit(self):
        bundled = [manifest for manifest in packages.bundled() if "document_formats" in manifest["capabilities"]]
        self.assertGreaterEqual(len(bundled), 20)
        for manifest in bundled:
            self.assertTrue(manifest["version"])
            for spec in manifest["capabilities"]["document_formats"].values():
                self.assertIn(spec["status"], ("stable", "candidate"))
                if spec["status"] == "stable":
                    self.assertTrue({"table", "layout"} & spec.keys())
                    if "layout" in spec:
                        self.assertTrue(spec["layout"].get("net_controls") or {
                            "increases", "decreases",
                        } <= spec["layout"]["controls"].keys())

    def test_stable_native_layouts_require_gross_or_net_controls(self):
        entry = r"(?P<date>\d{4}-\d{2}-\d{2}) (?P<amount>[-\d.]+)"
        base = {"entry": entry, "ignore": [], "controls": {}}
        with self.assertRaisesRegex(CollatorError, "gross or net controls"):
            document_formats.validate_collection({"controlled": {"status": "stable", "layout": base}})
        document_formats.validate_collection({"controlled": {"status": "candidate", "layout": base}})
        gross = {**base, "controls": {"increases": r"Up: (?P<value>\d+)", "decreases": r"Down: (?P<value>\d+)"}}
        net = {**base, "net_controls": [{"name": "all", "entries": ".+", "control": r"Total: (?P<value>\d+)"}]}
        for layout in (gross, net):
            document_formats.validate_collection({"controlled": {"status": "stable", "layout": layout}})

    def test_amex_mixed_csv_requires_proven_card_selection(self):
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/american-express-statements")
        fmt = "american-express-statements@1.2.0:mixed_csv_v1"
        base = {"source": "src-0123456789ab", "series": "card", "format": fmt}
        for selection in (None, {}, {"Card Member": "Invented Person"},
                          {"Card Member": "Invented Person", "Account #": " "},
                          {"Card Member": "Invented Person", "Account #": "-1001"}):
            with self.subTest(selection=selection):
                item = dict(base)
                if selection is not None:
                    item["select"] = selection
                if selection == {"Card Member": "Invented Person", "Account #": "-1001"}:
                    applied = document_formats.apply(self.ws, item)
                    self.assertEqual(applied["select"], selection)
                else:
                    with self.assertRaisesRegex(CollatorError, "exact nonempty selection"):
                        document_formats.apply(self.ws, item)

    def test_amazon_successor_is_candidate_only_and_old_reference_stays_addressable(self):
        packages.install(self.ws, ROOT / "packages/accounting")
        current = packages.check(ROOT / "packages/amazon-order-records")
        self.assertEqual(current["version"], "1.1.0")
        self.assertEqual(current["capabilities"]["document_formats"]["orders_csv_v1"]["status"], "candidate")
        old = json.loads(json.dumps(current))
        old["version"] = "1.0.0"
        old["capabilities"]["document_formats"]["orders_csv_v1"]["status"] = "stable"
        old_path = self.root / "amazon-old.json"
        old_path.write_text(json.dumps(old), encoding="utf-8")
        packages.install(self.ws, old_path)
        self.assertEqual(document_formats.get(self.ws, "amazon-order-records@1.0.0:orders_csv_v1")["status"], "stable")
        packages.install(self.ws, ROOT / "packages/amazon-order-records")
        with self.assertRaisesRegex(CollatorError, "candidate"):
            document_formats.get(self.ws, "amazon-order-records@1.1.0:orders_csv_v1")
        found = document_formats.candidates(self.ws, "orderId,date,total,refundAmount\nO-1,2090-01-01,10.00,0.00\n")
        amazon = next(row for row in found if row["format"] == "amazon-order-records@1.1.0:orders_csv_v1")
        self.assertEqual(amazon["status"], "candidate")

    def test_line_group_declarations_are_validated_as_format_data(self):
        layout = {"entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<amount>[\d.]+)",
                  "continuation": [r"Total (?P<amount>[\d.]+)"], "ignore": [], "controls": {},
                  "line_groups": {"metadata_continuation": [r"Rate: (?P<rate>.+)"], "metadata_multiple": ["rate"],
                                  "additional_postings": [{"name": "adjustment", "inherits": ["Day"],
                                                           "entry": r"Adjustment (?P<amount>[\d.]+)",
                                                           "continuation": [r"Value (?P<amount>[\d.]+)"],
                                                           "metadata_continuation": [r"Note: (?P<note>.+)"]}]}}
        document_formats.validate_collection({"dual": {"status": "candidate", "layout": layout}})
        compiled = document_formats.compile_line_group(layout)
        self.assertEqual(compiled["additional_postings"][0]["inherits"], ("Day",))
        self.assertEqual(compiled["additional_postings"][0]["name"], "adjustment")
        self.assertEqual(compiled["metadata_multiple"], frozenset(["rate"]))

        invalid = []
        metadata_amount = {"entry": layout["entry"], "ignore": [], "controls": {},
                           "line_groups": {"metadata_continuation": [r"Rate: (?P<amount>.+)"]}}
        invalid.append(metadata_amount)
        unknown_inherit = {"entry": layout["entry"], "ignore": [], "controls": {},
                           "line_groups": {"additional_postings": [{"name": "adjustment", "inherits": ["Absent"],
                                                                    "entry": r"Adjustment (?P<amount>[\d.]+)"}]}}
        invalid.append(unknown_inherit)
        inherited_amount = {"entry": layout["entry"], "ignore": [], "controls": {},
                            "line_groups": {"additional_postings": [{"name": "adjustment", "inherits": ["amount"],
                                                                     "entry": r"Adjustment (?P<note>.+)"}]}}
        invalid.append(inherited_amount)
        duplicate = {"entry": layout["entry"], "ignore": [], "controls": {},
                     "line_groups": {"additional_postings": [{"name": "adjustment", "entry": r"(?P<amount>.+)"},
                                                              {"name": "adjustment", "entry": r"(?P<amount>.+)"}]}}
        invalid.append(duplicate)
        invalid.append({"entry": layout["entry"], "ignore": [], "controls": [],
                        "line_groups": {"additional_postings": {}}})
        invalid.append({"entry": layout["entry"], "ignore": [], "controls": {},
                        "line_groups": {"metadata_continuation": [], "unknown": []}})

        joined = {"entry": r"(?P<description>.+)", "ignore": [], "controls": {},
                  "join_fields": {"description": ["description", "description_suffix"]},
                  "line_groups": {"additional_postings": [{"name": "adjustment", "entry": r"(?P<description_suffix>.+)"}]}}
        document_formats.validate_collection({"joined": {"status": "candidate", "layout": joined}})
        self.assertEqual(document_formats.compile_join_fields(joined), {"description": ("description", "description_suffix")})
        invalid.extend([
            {**joined, "join_fields": {"description": ["description", "description"]}},
            {**joined, "join_fields": {"description": ["description", "absent"]}},
            {**joined, "join_fields": {"amount": ["description"]}},
            {**layout, "join_fields": {"description": ["amount"]}},
            {**joined, "join_fields": {"description": []}},
        ])
        invalid.extend([
            {**layout, "line_groups": {**layout["line_groups"], "metadata_multiple": ["not valid"]}},
            {**layout, "line_groups": {**layout["line_groups"], "metadata_multiple": ["rate", "rate"]}},
            {**layout, "line_groups": {**layout["line_groups"], "metadata_multiple": ["amount"]}},
            {**layout, "line_groups": {**layout["line_groups"], "metadata_multiple": []}},
        ])
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(CollatorError):
                document_formats.validate_collection({"dual": {"status": "candidate", "layout": candidate}})

        apple = packages.check(ROOT / "packages/apple-card-statements")
        native = apple["capabilities"]["document_formats"]
        self.assertEqual(native["monthly_native_v1"]["status"], "candidate")
        self.assertEqual(native["bundled_native_v1"]["status"], "candidate")

    def test_collection_validation_rejects_unknown_or_unstable_definitions(self):
        with self.assertRaises(CollatorError):
            document_formats.validate_collection({"bad": {"status": "stable"}})
        with self.assertRaises(CollatorError):
            document_formats.validate_collection({"bad": {"status": "candidate", "table": {}, "layout": {}}})
        with self.assertRaises(CollatorError):
            document_formats.validate_collection({"bad": {"status": "stable", "table": {"map": {}},
                                                          "signatures": [{"pattern": "x", "weight": 0}]}})

    def test_apply_propagates_table_date_format_and_rejects_conflicts(self):
        manifest = {
            "schema_version": 2, "id": "dmy-ledger-pack", "version": "1.0.0", "fence": "private",
            "capabilities": {"document_formats": {"csv_v1": {
                "status": "stable",
                "table": {"map": {"date": "Day", "amount": "Amount"}, "date_format": "dmy"},
            }}},
        }
        path = self.root / "dmy-pack.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        packages.install(self.ws, path)
        applied = document_formats.apply(self.ws, {"source": "src-0123456789ab", "series": "sample",
                                                   "format": "dmy-ledger-pack@1.0.0:csv_v1"})
        self.assertEqual(applied["date_format"], "dmy")
        same = document_formats.apply(self.ws, {"source": "src-0123456789ab", "series": "sample",
                                                "format": "dmy-ledger-pack@1.0.0:csv_v1", "date_format": "dmy"})
        self.assertEqual(same["date_format"], "dmy")
        with self.assertRaisesRegex(CollatorError, "disagree on date_format"):
            document_formats.apply(self.ws, {"source": "src-0123456789ab", "series": "sample",
                                             "format": "dmy-ledger-pack@1.0.0:csv_v1", "date_format": "mdy"})

    def test_validate_collection_catches_invalid_regexes_empty_maps_and_broken_layouts(self):
        good_entry = r"(?P<date>\d{4}-\d{2}-\d{2}) (?P<amount>[-\d.]+)"
        bad_specs = [
            {"status": "candidate", "signatures": [{"pattern": "[unclosed", "weight": 1}]},
            {"status": "stable", "table": {"map": {}}},
            {"status": "stable", "table": {"map": {" date": "Date"}}},
            {"status": "stable", "table": {"map": {"date": "   "}}},
            {"status": "stable", "layout": {"entry": "[unclosed", "ignore": [], "controls": {}}},
            {"status": "stable", "layout": {"entry": r"\d+", "ignore": [], "controls": {}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [123], "controls": {}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": ["[bad"], "controls": {}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {"opening": "[bad", "closing": r"(?P<value>\d+)"}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {"opening": r"(?P<value>\d+)"}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {"increases": r"\d+", "decreases": r"(?P<value>\d+)"}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {}, "continuation": ["[bad"]}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {}, "control_continuation": [r"\d+"]}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {}, "period": r"(?P<since>\d+)"}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {}, "context": {"account": r"Acct: .+"}}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {},
                                            "net_controls": [{"name": "a", "entries": "[bad", "control": r"(?P<value>\d+)"}]}},
            {"status": "stable", "layout": {"entry": good_entry, "ignore": [], "controls": {},
                                            "net_controls": [{"name": "a", "entries": ".+", "control": r"\d+"}]}},
        ]
        for idx, spec in enumerate(bad_specs):
            with self.subTest(idx=idx, spec=spec):
                with self.assertRaises(CollatorError):
                    document_formats.validate_collection({"bad": spec})
        # packages.check must also surface CollatorError (never uncaught re.error) on invalid signature regexes.
        broken = {"schema_version": 2, "id": "broken-regex", "version": "1.0.0", "fence": "private",
                  "capabilities": {"document_formats": {"f1": {"status": "candidate",
                                                               "signatures": [{"pattern": "[unclosed", "weight": 1}]}}}}
        path = self.root / "broken.json"
        path.write_text(json.dumps(broken), encoding="utf-8")
        with self.assertRaises(CollatorError):
            packages.check(path)

    def test_propose_enforces_table_row_and_package_binding_fences_and_unifies_assistant_refusals(self):
        self.install("court-orders", status="candidate", with_layout=False)
        packages.install(self.ws, ROOT / "packages/accounting")

        # 1. Table with row-level fences_by_path: meta['fences'] is empty, meta['table'] is set.
        tbl_path = self.root / "deadlines.csv"
        tbl_path.write_text("id,date,source,note\nD1,2090-04-03,minor/file.txt,Example Document SECRET-CANARY\n"
                            "D2,2090-04-04,open/file.txt,Account Summary\n", encoding="utf-8")
        added = tables.add_table(self.ws, tbl_path, name="deadlines",
                                 schema={"fences_by_path": [{"match": r"^minor/", "fence": "restricted"}]},
                                 why="invented fenced-row table")
        table_sid = added["source"]
        self.assertEqual(sources.load_meta(self.ws, table_sid)["fences"], [])

        # 2. Unfenced table bound to accounting/transactions with package-binding fence=['financial'].
        ledger_path = self.root / "ledger.csv"
        ledger_path.write_text("id,date,account,currency,amount,description\n"
                               "L1,2090-04-03,Sample,USD,-10.00,Example Document BANK-SECRET\n", encoding="utf-8")
        ledger_tbl = tables.add_table(self.ws, ledger_path, name="bound_ledger", why="invented unfenced table")
        ledger_sid = ledger_tbl["source"]
        package_tables.bind(self.ws, "accounting", "transactions", "bound_ledger",
                            fences=["financial"], why="bind with financial fence")
        self.assertEqual(sources.load_meta(self.ws, ledger_sid)["fences"], [])

        # 3. Direct fenced source and open source.
        fenced_path = self.root / "fenced.txt"
        fenced_path.write_text("Example Document\nAccount Summary\n", encoding="utf-8")
        fenced_sid = sources.add_paths(self.ws, [fenced_path], fences=["restricted"]).added[0]["id"]

        # Person --llm must refuse both row-fenced tables and package-binding-fenced tables before calling transport.
        def fail_transport(*args, **kwargs):
            raise AssertionError("fenced text reached model transport")

        with self.assertRaisesRegex(CollatorError, "fenced from local models"):
            cli_formats.propose(self.ws, table_sid + "#row:1", use_model=True, model="mock", transport=fail_transport)
        with self.assertRaisesRegex(CollatorError, "fenced from local models"):
            cli_formats.propose(self.ws, ledger_sid, use_model=True, model="mock", transport=fail_transport)

        # Owned row fence (even after row is retired, because raw twin still contains its bytes).
        open_tbl_path = self.root / "open_rows.csv"
        open_tbl_path.write_text("id,note\nR1,Example Document ROW-CANARY\nR2,Account Summary\n", encoding="utf-8")
        open_tbl_sid = tables.add_table(self.ws, open_tbl_path, name="open_rows", why="invented owned table")["source"]
        owned.own(self.ws, "open_rows", why="own table")
        records.set_fences(self.ws, "open_rows/R1", ["restricted"], why="fence one row")
        owned.write(self.ws, "open_rows", "retire", "R1", {}, why="retire fenced row")
        with self.assertRaisesRegex(CollatorError, "fenced from local models"):
            cli_formats.propose(self.ws, open_tbl_sid, use_model=True, model="mock", transport=fail_transport)

        # Under COLLATOR_ASSISTANT=1, missing, fenced, and table sources must raise identical refusal errors (no oracle).
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            messages = []
            for target in ("src-000000000000", fenced_sid, table_sid + "#row:1", ledger_sid):
                with self.assertRaises(CollatorError) as caught:
                    cli_formats.propose(self.ws, target)
                msg = str(caught.exception)
                self.assertNotIn(target.split("#", 1)[0], msg)
                messages.append(msg)
            self.assertEqual(len(set(messages)), 1, messages)

    def test_propose_rejects_malformed_llm_replies_and_honors_llm_model_setting(self):
        self.install("court-orders", status="candidate", with_layout=False)
        path = self.root / "sample.txt"
        path.write_text("Example Document\nAccount Summary\n", encoding="utf-8")
        sid = sources.add_paths(self.ws, [path]).added[0]["id"]

        bad_replies = [
            None,
            {},
            {"choices": []},
            {"choices": [{}]},
            {"choices": [{"message": None}]},
            {"choices": [{"message": {"content": None}}]},
            {"choices": [{"message": {"content": '{"format": ["list"]}'}}]},
            {"choices": [{"message": {"content": '{"format": 123}'}}]},
        ]
        for reply in bad_replies:
            with self.subTest(reply=reply), self.assertRaises(CollatorError):
                cli_formats.propose(self.ws, sid, use_model=True, model="mock", transport=lambda *args: reply)

        seen_payloads = []

        def fake_send(url, payload=None):
            seen_payloads.append((url, payload))
            return {"choices": [{"message": {"content": '{"format": "court-orders@1.0.0:native_v1"}'}}]}

        with patch.dict(os.environ, {"COLLATOR_LLM_MODEL": "invented-env-model"}):
            chosen = cli_formats.propose(self.ws, sid, use_model=True, transport=fake_send)
        self.assertEqual(chosen["model"], "invented-env-model")
        self.assertEqual(chosen["model_choice"], "court-orders@1.0.0:native_v1")
        self.assertEqual(len(seen_payloads), 1)
        self.assertEqual(seen_payloads[0][1]["model"], "invented-env-model")


if __name__ == "__main__":
    unittest.main()
