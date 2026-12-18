"""Regression tests for source_documents edition resolution, CSV source heuristics, and original_search."""
import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from collator import (
    ROOT, CollatorError, candidate_categories, candidate_labels, original_search, package_reports, package_tables,
    packages, source_documents, sources, textfmt, workspace,
)
from collator.cli import main as cli_main
from collator.workspace import WorkspaceError
from _helpers import PROFILES, TempCache


class EditionsAndSearchAuditTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))

    def write(self, relpath, content):
        path = self.root / "inputs" / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def register(self, ws, relpath, content, **kwargs):
        taken = sources.add_paths(ws, [self.write(relpath, content)], **kwargs)
        return (taken.added + taken.already)[0]["id"]

    def setup_accounting(self, name, profile, rows):
        ws = workspace.init(self.root / f"{name}-{profile}", profile)
        packages.install(ws, ROOT / "packages/accounting")
        book = self.root / f"{name}-{profile}-book.csv"
        with book.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["id", "date", "account", "currency", "amount", "affidavit_line", "source", "locator"])
            writer.writerows(rows)
        package_tables.import_table(ws, "accounting", "transactions", book, table="book", why="invented working ledger")
        return ws

    def accounting_definition(self, ws):
        manifest = packages.get(ws, "accounting")
        return packages.reference(manifest), packages.capabilities(manifest)["datasets"]["transactions"]

    def test_fin20_resolved_edition_master_with_reflowed_same_reading_copy_does_not_deadlock(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_accounting("ledger20-prod", profile, [
                    ["A", "2090-04-02", "Sample", "USD", "-20.00", "Supplies", "stmt-rev2.txt", "l5"],
                ])
                rev1 = (
                    "Statement\nIssuer: Northside Bank\nStatement No. ST-100\nRevision: 1\n"
                    "2090-04-02 Supplies -10.00\nIn: 0.00\nOut: 10.00\n"
                )
                rev2 = (
                    "Statement\nIssuer: Northside Bank\nStatement No. ST-100\nRevision: 2\n"
                    "2090-04-02 Supplies -20.00\nIn: 0.00\nOut: 20.00\n"
                )
                # Identical whitespace-normalized reading to rev2, single-line reflowed so payload differs
                # and issued_identities is empty.
                reflowed = " ".join(rev2.split()) + "\n"
                s1 = self.register(ws, f"{profile}/stmt-rev1.txt", rev1)
                s2 = self.register(ws, f"{profile}/stmt-rev2.txt", rev2)
                s3 = self.register(ws, f"{profile}/stmt-rev2-reflowed.txt", reflowed)

                pkg, definition = self.accounting_definition(ws)
                compiled = {b["source"] for b in package_tables._bindings(ws, "accounting", "transactions").values()}
                reg = source_documents.for_report(ws, pkg, "transactions", definition, compiled)

                self.assertEqual(reg.documents[s1]["status"], "earlier_edition")
                self.assertEqual(reg.documents[s1]["current_edition"], s2)
                self.assertEqual(reg.documents[s2]["status"], "source_document")
                self.assertEqual(reg.documents[s3]["status"], "not_selected_as_primary")
                self.assertEqual(reg.documents[s3]["confirmed_primary"], s2)
                self.assertEqual(reg.possible_sets, [])
                self.assertIsNone(reg.next_confirmation({s2}))
                self.assertIsNone(reg.next_confirmation({s1, s2, s3}))
                self.assertEqual(reg.current_candidates([s1, s2, s3]), [s2])

                layout = {
                    "entry": r"(?P<Day>[\d-]+) (?P<Line>\w+) (?P<Posted>[-\d.]+)",
                    "ignore": ["Statement", r"Issuer: .+", r"Statement No\. .+", r"Revision: \d+"],
                    "controls": {"increases": r"In: (?P<value>[\d.]+)", "decreases": r"Out: (?P<value>[\d.]+)"},
                }
                plan = {
                    "schema_version": 1, "package": pkg, "dataset": "transactions", "report": "affidavit",
                    "since": "2090-04-01", "until": "2090-04-30",
                    "coverage": {"sample": {"account": "Sample", "currency": "USD"}},
                    "sources": [{"source": s2, "series": "sample", "since": "2090-04-01", "until": "2090-04-30",
                                 "layout": layout, "map": {"date": "Day", "amount": "Posted", "affidavit_line": "Line"},
                                 "set": {"account": "Sample", "currency": "USD"}}],
                }
                inv = self.register(ws, f"{profile}/plan.json", json.dumps(plan))
                out = package_reports.query(ws, "accounting", "transactions", "affidavit", originals=inv)
                self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
                self.assertEqual(out["groups"][0]["net"], "-20.00")

    def test_fin20_unresolved_edition_still_defers_and_owner_can_resolve_both_stages(self):
        ws = self.setup_accounting("ledger20-defer", "research-archive", [
            ["A", "2090-04-02", "Sample", "USD", "-20.00", "Supplies", "v2.txt", "l4"],
        ])
        # Two competing editions without revision numbers -> unresolved master=None.
        s1 = self.register(ws, "defer/v1.txt", "Statement\nIssuer: Northside Bank\nStatement No. ST-200\n2090-04-02 Supplies -10.00\n")
        s2 = self.register(ws, "defer/v2.txt", "Statement\nIssuer: Northside Bank\nStatement No. ST-200\n2090-04-02 Supplies -20.00\n")
        s3 = self.register(ws, "defer/v2-copy.txt", "Statement Issuer: Northside Bank Statement No. ST-200 2090-04-02 Supplies -20.00\n")

        pkg, definition = self.accounting_definition(ws)
        compiled = {b["source"] for b in package_tables._bindings(ws, "accounting", "transactions").values()}
        reg = source_documents.for_report(ws, pkg, "transactions", definition, compiled)

        # Unresolved [s1, s2] defers same_complete_reading for [s2, s3] and prompts for [s1, s2] first.
        question = reg.next_confirmation({s1, s2, s3})
        self.assertIsNotNone(question)
        self.assertEqual({o["source"] for o in question["options"]}, {s1, s2})
        source_documents.confirm(ws, pkg, "transactions", question, s2)

        # Once s2 is confirmed as current edition, [s2, s3] resolves via produced_original with no deadlock.
        reg2 = source_documents.for_report(ws, pkg, "transactions", definition, compiled)
        self.assertEqual(reg2.documents[s1]["status"], "earlier_edition")
        self.assertEqual(reg2.documents[s2]["status"], "source_document")
        self.assertEqual(reg2.documents[s3]["status"], "not_selected_as_primary")
        self.assertIsNone(reg2.next_confirmation({s1, s2, s3}))

    def test_fin20_resolved_edition_with_competing_same_reading_identity_offers_owner_confirmation(self):
        # s1 and s2 share identity ("northside bank", "statement", "ST-300") and resolve to s2.
        # s3 has the exact same token reading as s2, while its line breaks produce a distinct issued identity
        # ("northside bank", "document", "D-9"), so produced_original returns None and the owner confirms.
        ws = self.setup_accounting("ledger20-owner", "court-matter", [
            ["A", "2090-04-02", "Sample", "USD", "-20.00", "Supplies", "s2.txt", "l6"],
        ])
        s1 = self.register(ws, "owner/s1.txt",
                           "Statement\nIssuer: Northside Bank\nStatement No. ST-300\nRevision: 1\n"
                           "2090-04-02 Supplies -10.00\n")
        s2 = self.register(ws, "owner/s2.txt",
                           "Statement\nIssuer: Northside Bank\nStatement No. ST-300\nRevision: 2\n"
                           "Note Document ID: D-9\n2090-04-02 Supplies -20.00\n")
        s3 = self.register(ws, "owner/s3.txt",
                           "Statement\nIssuer: Northside Bank\nStatement No. ST-300 Revision: 2 Note\n"
                           "Document ID: D-9\n2090-04-02 Supplies -20.00\n")

        pkg, definition = self.accounting_definition(ws)
        compiled = {b["source"] for b in package_tables._bindings(ws, "accounting", "transactions").values()}
        reg = source_documents.for_report(ws, pkg, "transactions", definition, compiled)

        self.assertEqual(reg.documents[s1]["status"], "earlier_edition")
        self.assertEqual(reg.documents[s2]["status"], "possible_copy_or_revision")
        self.assertEqual(reg.documents[s3]["status"], "possible_copy_or_revision")
        question = reg.next_confirmation({s2})
        self.assertIsNotNone(question)
        self.assertEqual({o["source"] for o in question["options"]}, {s2, s3})
        source_documents.confirm(ws, pkg, "transactions", question, s3)

        reg2 = source_documents.for_report(ws, pkg, "transactions", definition, compiled)
        self.assertEqual(reg2.documents[s3]["status"], "source_document")
        self.assertEqual(reg2.documents[s2]["status"], "not_selected_as_primary")
        self.assertEqual(reg2.documents[s2]["confirmed_primary"], s3)
        self.assertEqual(reg2.documents[s1]["current_edition"], s3)
        self.assertIsNone(reg2.next_confirmation({s1, s2, s3}))

    def test_fin46_conflicting_revisions_or_replaces_refuse_automatic_resolution(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_accounting("ledger46", profile, [
                    ["A", "2090-04-02", "Sample", "USD", "-5.00", "Supplies", "doc2.txt", "l6"],
                ])
                pkg, definition = self.accounting_definition(ws)
                compiled = {b["source"] for b in package_tables._bindings(ws, "accounting", "transactions").values()}

                # Case 1: doc2 prints conflicting Revision 1 and Revision 2 with Replaces: Revision 1.
                d1 = self.register(ws, f"ledger46-{profile}/c1-doc1.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-1\nRevision: 1\n2090-04-02 Paper -1.00\n")
                d2 = self.register(ws, f"ledger46-{profile}/c1-doc2.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-1\nRevision: 1\nRevision: 2\n"
                                   "Replaces: Revision 1\n2090-04-02 Paper -5.00\n")

                # Case 2: final v1 vs draft printing conflicting Revision 2 and Revision 3.
                f1 = self.register(ws, f"ledger46-{profile}/c2-final.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-2\nStatus: Final\nRevision: 1\n"
                                   "2090-04-02 Paper -2.00\n")
                dr = self.register(ws, f"ledger46-{profile}/c2-draft.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-2\nStatus: Draft\nRevision: 2\nRevision: 3\n"
                                   "2090-04-02 Paper -3.00\n")

                # Case 3: doc prints multiple conflicting Replaces targets.
                r1 = self.register(ws, f"ledger46-{profile}/c3-r1.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-3\nRevision: 1\n2090-04-02 Paper -4.00\n")
                r2 = self.register(ws, f"ledger46-{profile}/c3-r2.txt",
                                   "Survey\nIssuer: Cedar Press\nSurvey No. S-3\nRevision: 2\n"
                                   "Replaces: Revision 1\nReplaces: Revision 0\n2090-04-02 Paper -6.00\n")

                # Case 4: clean printed_supersession_chain still resolves automatically.
                ok1 = self.register(ws, f"ledger46-{profile}/c4-ok1.txt",
                                    "Survey\nIssuer: Cedar Press\nSurvey No. S-4\nRevision: 1\n2090-04-02 Paper -7.00\n")
                ok2 = self.register(ws, f"ledger46-{profile}/c4-ok2.txt",
                                    "Survey\nIssuer: Cedar Press\nSurvey No. S-4\nRevision: 2\n"
                                    "Replaces: Revision 1\n2090-04-02 Paper -8.00\n")

                reg = source_documents.for_report(ws, pkg, "transactions", definition, compiled)
                by_id = {tuple(e["identity"]): e for e in reg.editions}

                e1 = by_id[("cedar press", "survey", "S-1")]
                self.assertIsNone(e1["master"])
                self.assertEqual(e1["basis"], "competing_editions")
                self.assertEqual(set(e1["eligible"]), {d1, d2})

                e2 = by_id[("cedar press", "survey", "S-2")]
                self.assertIsNone(e2["master"])
                self.assertEqual(e2["basis"], "competing_editions")
                self.assertEqual(reg.documents[f1]["status"], "possible_copy_or_revision")
                self.assertEqual(reg.documents[dr]["status"], "possible_copy_or_revision")

                e3 = by_id[("cedar press", "survey", "S-3")]
                self.assertIsNone(e3["master"])
                self.assertEqual(e3["basis"], "competing_editions")
                self.assertEqual(set(e3["eligible"]), {r1, r2})

                e4 = by_id[("cedar press", "survey", "S-4")]
                self.assertEqual(e4["master"], ok2)
                self.assertEqual(e4["basis"], "printed_supersession_chain")
                self.assertEqual(reg.documents[ok1]["status"], "earlier_edition")

                # Owner can still confirm eligible conflicting editions (e1 and e3).
                q1 = reg.next_confirmation({d1, d2})
                self.assertIsNotNone(q1)
                self.assertEqual(q1["key"], e1["key"])
                source_documents.confirm(ws, pkg, "transactions", q1, d2)
                reg_after = source_documents.for_report(ws, pkg, "transactions", definition, compiled)
                self.assertEqual(reg_after.documents[d2]["status"], "source_document")
                self.assertEqual(reg_after.documents[d1]["status"], "earlier_edition")

    def test_fin47_plain_source_csv_column_only_flags_real_file_citations(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_accounting("ledger47", profile, [
                    ["A", "2090-04-15", "Sample", "USD", "-25.00", "Supplies", "bank-export.csv", "row:1"],
                    ["B", "2090-04-16", "Sample", "USD", "-10.00", "Supplies", "bank-export.csv", "row:2"],
                    ["C", "2090-04-17", "Sample", "USD", "-5.00", "Supplies", "bank-export.csv", "row:3"],
                ])
                pkg, definition = self.accounting_definition(ws)
                compiled = {b["source"] for b in package_tables._bindings(ws, "accounting", "transactions").values()}

                # Original bank CSV with a 'Source' column containing slashes, TLDs, '#' numbers, and abbreviations.
                bank_csv = self.register(
                    ws, f"ledger47-{profile}/bank-export.csv",
                    "Date,Source,Amount,Line\n"
                    "2090-04-15,Checking/Debit,-25.00,Supplies\n"
                    "2090-04-16,ExampleShop.com,-10.00,Supplies\n"
                    "2090-04-17,Check #101,-5.00,Supplies\n",
                )
                extra_clean = self.register(
                    ws, f"ledger47-{profile}/channels.csv",
                    "Date,Source,Amount\n"
                    "2090-04-18,ACH/Wire,-1.00\n"
                    "2090-04-19,Acme Inc.,-2.00\n"
                    "2090-04-20,Dr. Smith,-3.00\n",
                )
                # Real citations in a plain 'Source' column still classify as working_document.
                cited_ext = self.register(
                    ws, f"ledger47-{profile}/cites-ext.csv",
                    "Date,Source,Amount\n2090-04-15,folder/unregistered.pdf,-25.00\n",
                )
                cited_loc = self.register(
                    ws, f"ledger47-{profile}/cites-loc.csv",
                    "Date,Source,Amount\n2090-04-15,statement#p2:l5,-25.00\n",
                )
                cited_id = self.register(
                    ws, f"ledger47-{profile}/cites-id.csv",
                    "Date,Source,Amount\n2090-04-15,src-0123456789ab,-25.00\n",
                )
                plain_registered = self.register(ws, f"ledger47-{profile}/raw-feed", "2090-04-15 Entry -25.00\n")
                cited_match = self.register(
                    ws, f"ledger47-{profile}/cites-match.csv",
                    "Date,Source,Amount\n2090-04-15,raw-feed,-25.00\n",
                )
                explicit_col = self.register(
                    ws, f"ledger47-{profile}/source-file-col.csv",
                    "Date,Source File,Amount\n2090-04-15,Checking/Debit,-25.00\n",
                )

                reg = source_documents.for_report(ws, pkg, "transactions", definition, compiled)
                self.assertEqual(reg.documents[bank_csv]["status"], "source_document")
                self.assertFalse(reg.documents[bank_csv]["cites_files"])
                self.assertEqual(reg.documents[extra_clean]["status"], "source_document")
                self.assertFalse(reg.documents[extra_clean]["cites_files"])
                self.assertEqual(reg.documents[plain_registered]["status"], "source_document")

                for working_sid in (cited_ext, cited_loc, cited_id, cited_match, explicit_col):
                    self.assertEqual(reg.documents[working_sid]["status"], "working_document", working_sid)

                # End-to-end reconciliation succeeds against bank_csv instead of blocking as working_document.
                plan = {
                    "schema_version": 1, "package": pkg, "dataset": "transactions", "report": "affidavit",
                    "since": "2090-04-01", "until": "2090-04-30",
                    "coverage": {"sample": {"account": "Sample", "currency": "USD"}},
                    "sources": [{"source": bank_csv, "series": "sample", "since": "2090-04-01", "until": "2090-04-30",
                                 "map": {"date": "Date", "amount": "Amount", "affidavit_line": "Line"},
                                 "set": {"account": "Sample", "currency": "USD"}}],
                }
                inv = self.register(ws, f"ledger47-{profile}/plan.json", json.dumps(plan))
                out = package_reports.query(ws, "accounting", "transactions", "affidavit", originals=inv)
                self.assertEqual(out["reconciliation"]["status"], "matched", out["reconciliation"])
                self.assertEqual(out["groups"][0]["net"], "-40.00")

    def test_fin45_colinear_hits_are_preserved_and_spaced_negative_amounts_keep_sign(self):
        sid = "src-0123456789ab"
        meta = {"id": sid, "coverage": {"ocr_pages": [], "method": "text"}}
        lines = [
            "01/15/2090 ENTRY 50.00 -50.00",
            "01/16/2090 SPLIT 25.00 25.00",
            "01/17/2090 REFUND - $12.50",
            "01/18/2090 CREDIT $-13.75",
            "01/19/2090 CHARGE $(14.25)",
            "01/20/2090 PAREN ($ 15.50)",
            "01/21/2090 SPACED - 16.00",
            "01/22/2090 TRAIL $ 17.25-",
            "01/23/2090 PLUS + $18.00",
            "01/24/2090 BAD -5-",
            "01/25/2090 BAD2 (-5)",
        ]
        blocks = [textfmt.Block("doc", "", lines)]
        by_day = {}
        for day, hit in original_search._printed_rows(meta, blocks, "mdy"):
            by_day.setdefault(day, []).append((hit.at, hit.value))

        self.assertEqual(sorted(v for _, v in by_day["2090-01-15"]), [Decimal("-50.00"), Decimal("50.00")])
        self.assertEqual([v for _, v in by_day["2090-01-16"]], [Decimal("25.00"), Decimal("25.00")])
        self.assertEqual(by_day["2090-01-17"], [(sid + "#l3", Decimal("-12.50"))])
        self.assertEqual(by_day["2090-01-18"], [(sid + "#l4", Decimal("-13.75"))])
        self.assertEqual(by_day["2090-01-19"], [(sid + "#l5", Decimal("-14.25"))])
        self.assertEqual(by_day["2090-01-20"], [(sid + "#l6", Decimal("-15.50"))])
        self.assertEqual(by_day["2090-01-21"], [(sid + "#l7", Decimal("-16.00"))])
        self.assertEqual(by_day["2090-01-22"], [(sid + "#l8", Decimal("-17.25"))])
        self.assertEqual(by_day["2090-01-23"], [(sid + "#l9", Decimal("18.00"))])
        self.assertNotIn("2090-01-24", by_day)
        self.assertNotIn("2090-01-25", by_day)

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_accounting("ledger45", profile, [
                    ["A", "2090-01-15", "Sample", "USD", "-50.00", "Supplies", "stmt.txt", "l1"],
                    ["B", "2090-01-16", "Sample", "USD", "25.00", "Supplies", "stmt.txt", "l2"],
                    ["C", "2090-01-17", "Sample", "USD", "-12.50", "Supplies", "stmt.txt", "l3"],
                ])
                stmt = self.register(
                    ws, f"ledger45-{profile}/stmt.txt",
                    "01/15/2090 ENTRY 50.00 -50.00\n"
                    "01/16/2090 SPLIT 25.00 25.00\n"
                    "01/17/2090 REFUND - $12.50\n",
                )
                out = package_reports.query(ws, "accounting", "transactions", "affidavit",
                                            since="2090-01-01", until="2090-01-31")
                discovery = out["reconciliation"]["discovery"]
                rows = {row["row"]: row for row in discovery["rows"]}

                # Line 1 has both 50.00 and -50.00 -> never clobbered into false sign_differs_at_candidate.
                self.assertEqual(rows["book/A"]["status"], "several_possible_places")
                self.assertEqual(rows["book/A"]["cited_candidates"], 2)
                self.assertEqual(sorted(p["signed_values_agree"] for p in rows["book/A"]["places"]), [False, True])
                self.assertNotIn("unique_candidate", rows["book/A"])

                # Line 2 has two 25.00 cells -> never collapsed into a false unique_candidate.
                self.assertEqual(rows["book/B"]["status"], "several_possible_places")
                self.assertEqual(rows["book/B"]["cited_candidates"], 2)
                self.assertNotIn("unique_candidate", rows["book/B"])

                # Line 3 has '- $12.50' -> parsed as negative -12.50 and matches at_citation.
                self.assertEqual(rows["book/C"]["status"], "at_citation")
                self.assertEqual(rows["book/C"]["unique_candidate"], stmt + "#l3")
                self.assertTrue(rows["book/C"]["places"][0]["signed_values_agree"])

    def test_fin36_candidate_labels_and_categories_unify_missing_and_fenced_assistant_refusals(self):
        person_env = {
            k: v for k, v in os.environ.items()
            if k not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")
        }
        assistant_env = {**person_env, "COLLATOR_ASSISTANT": "1"}
        missing_sid = "src-000000000000"

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.setup_accounting("ledger36", profile, [
                    ["A", "2090-04-02", "Sample", "USD", "-10.00", "Supplies", "open.txt", "l1"],
                ])
                packages.install(ws, ROOT / "packages/statement-ledger")
                tax = self.write(f"ledger36-{profile}/tax.csv", "main,sub\nSupplies,Paper\n")
                package_tables.import_table(ws, "statement-ledger", "category_taxonomy", tax,
                                            table="tax", why="invented taxonomy")

                strict_fence = "privileged" if profile == "court-matter" else "restricted"
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                open_sid = self.register(ws, f"ledger36-{profile}/open.txt", "Open invented description\n")
                strict_sid = self.register(ws, f"ledger36-{profile}/strict.txt", "STRICT-CANARY\n", fences=[strict_fence])
                ai_sid = self.register(ws, f"ledger36-{profile}/ai.txt", "AI-CANARY\n", fences=[ai_fence])
                book_sid = package_tables._bindings(ws, "accounting", "transactions")["book"]["source"]

                def fail_transport(*args, **kwargs):
                    raise AssertionError("Refused candidate request reached model transport")

                label_requests = [
                    {"items": [{"item": "probe-missing", "original_description": "Invented", "working_description": None,
                                "provenance": [{"source": missing_sid, "origin": missing_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-strict", "original_description": "STRICT-CANARY", "working_description": None,
                                "provenance": [{"source": strict_sid, "origin": strict_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-ai", "original_description": "AI-CANARY", "working_description": None,
                                "provenance": [{"source": ai_sid, "origin": ai_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-table", "original_description": "Invented", "working_description": None,
                                "provenance": [{"source": book_sid, "origin": book_sid + "#row:1"}]}]},
                    {"items": [{"item": "probe-missing-rec", "original_description": "Invented", "working_description": None,
                                "provenance": [{"source": open_sid, "record": "rec-000000000000"}]}]},
                    {"items": [{"item": "probe-missing-tbl", "original_description": "Invented", "working_description": None,
                                "provenance": [{"source": open_sid, "table": "no_such_table"}]}]},
                ]
                category_requests = [
                    {"items": [{"item": "probe-missing", "description": "Invented",
                                "provenance": [{"source": missing_sid, "origin": missing_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-strict", "description": "STRICT-CANARY",
                                "provenance": [{"source": strict_sid, "origin": strict_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-ai", "description": "AI-CANARY",
                                "provenance": [{"source": ai_sid, "origin": ai_sid + "#l1"}]}]},
                    {"items": [{"item": "probe-table", "description": "Invented",
                                "provenance": [{"source": book_sid, "origin": book_sid + "#row:1"}]}]},
                ]

                with patch.dict(os.environ, assistant_env, clear=True):
                    label_results = []
                    for req in label_requests:
                        with self.assertRaises(CollatorError) as caught:
                            candidate_labels.propose(ws, req, model="invented-model", transport=fail_transport)
                        exc = caught.exception
                        self.assertIs(type(exc), CollatorError)
                        msg = str(exc)
                        self.assertEqual(msg, candidate_labels.ASSISTANT_REFUSAL)
                        self.assertIn("fenced from local models", msg)
                        for secret in (missing_sid, strict_sid, ai_sid, book_sid, strict_fence, ai_fence,
                                       "STRICT-CANARY", "AI-CANARY"):
                            self.assertNotIn(secret, msg)
                        label_results.append((type(exc), msg))
                    self.assertEqual(len(set(label_results)), 1, label_results)

                    cat_results = []
                    for req in category_requests:
                        with self.assertRaises(CollatorError) as caught:
                            candidate_categories.propose(ws, req, model="invented-model", transport=fail_transport)
                        exc = caught.exception
                        self.assertIs(type(exc), CollatorError)
                        msg = str(exc)
                        self.assertEqual(msg, candidate_labels.ASSISTANT_REFUSAL)
                        for secret in (missing_sid, strict_sid, ai_sid, book_sid, strict_fence, ai_fence,
                                       "STRICT-CANARY", "AI-CANARY"):
                            self.assertNotIn(secret, msg)
                        cat_results.append((type(exc), msg))
                    self.assertEqual(len(set(cat_results)), 1, cat_results)

                    # CLI also produces identical exit code and output for missing vs AI-fenced sources.
                    for subcmd, req_pair in (
                        ("labels", (label_requests[0], label_requests[1])),
                        ("categories", (category_requests[0], category_requests[1])),
                    ):
                        cli_outputs = []
                        for req in req_pair:
                            buf = io.StringIO()
                            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                                code = cli_main(["candidate", subcmd, json.dumps(req), "--model", "invented-model",
                                                 "--json", "-w", str(ws.root)])
                            self.assertNotEqual(code, 0)
                            cli_outputs.append((code, buf.getvalue()))
                        self.assertEqual(cli_outputs[0], cli_outputs[1], subcmd)

                # Person mode keeps distinct WorkspaceError for nonexistent sources vs FENCED_ERROR for fenced sources.
                with patch.dict(os.environ, person_env, clear=True):
                    with self.assertRaises(WorkspaceError) as missing_lbl:
                        candidate_labels.propose(ws, label_requests[0], model="invented-model", transport=fail_transport)
                    self.assertIn(missing_sid, str(missing_lbl.exception))

                    with self.assertRaises(CollatorError) as missing_cat:
                        candidate_categories.propose(ws, category_requests[0], model="invented-model", transport=fail_transport)
                    self.assertEqual(str(missing_cat.exception), candidate_labels.FENCED_ERROR)

                    with self.assertRaises(CollatorError) as fenced_lbl:
                        candidate_labels.propose(ws, label_requests[1], model="invented-model", transport=fail_transport)
                    self.assertIs(type(fenced_lbl.exception), CollatorError)
                    self.assertEqual(str(fenced_lbl.exception), candidate_labels.FENCED_ERROR)


if __name__ == "__main__":
    unittest.main()
