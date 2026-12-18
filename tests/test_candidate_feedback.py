"""Candidate-only assistance and person-recorded outcomes on invented records; no real model is used."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import candidate_feedback as feedback
from collator import (
    ROOT, candidate_categories, candidate_labels, cli_formats, document_formats, package_tables, packages, records,
    sources, tables, workspace,
)
from collator.cli import main
from _helpers import PROFILES, TempCache


class CandidateFeedbackTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(TempCache())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.ws = workspace.init(self.root / "invented-study", "research-archive")
        self.path = self.root / "statement.txt"
        self.original = "Example Document\nAccount Summary\n  Printed  ORIGINAL  \n"
        self.path.write_text(self.original, encoding="utf-8")
        self.source = sources.add_paths(self.ws, [self.path]).added[0]["id"]

    def install(self, package, version="1.0.0"):
        manifest = {
            "schema_version": 2, "id": package, "version": version, "fence": "private",
            "capabilities": {"document_formats": {"native_v1": {
                "status": "candidate",
                "signatures": [{"pattern": r"Example Document", "weight": 3},
                               {"pattern": r"Account Summary", "weight": 2}],
            }}},
        }
        path = self.root / f"{package}-{version}.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        packages.install(self.ws, path)

    def suggestion(self, **kwargs):
        return cli_formats.propose(self.ws, self.source, **kwargs)

    def review(self, proposed, candidate, outcome, **kwargs):
        options = dict(reviewer="Invented Reviewer", reason="Checked against the invented source")
        options.update(kwargs)
        return cli_formats.review(self.ws, self.source, candidate, outcome,
                                  proposed["candidate_list_sha256"], **options)

    def label_request(self, source=None, original="  Printed  ORIGINAL  "):
        return {"items": [{
            "item": "2026-01-31/invented-flow", "original_description": original,
            "working_description": "Working  Description",
            "provenance": [{"package": "accounting", "dataset": "transactions", "source": source or self.source,
                            "origin": (source or self.source) + "#l3", "source_sha256": "a" * 64, "revision": "7"}],
        }]}

    def label_response(self, label="Invented display candidate", transport=None):
        calls = []
        def invented(url, payload):
            calls.append((url, payload))
            return {"choices": [{"message": {"content": json.dumps({"labels": [{
                "item": "2026-01-31/invented-flow", "label": label,
            }]})}}]}
        result = candidate_labels.propose(self.ws, self.label_request(), model="invented-local-model",
                                          transport=transport or invented)
        return result, calls

    def test_correct_incorrect_and_corrected_format_feedback_is_measurement_only(self):
        self.install("court-orders")
        self.install("other-orders")
        proposed = self.suggestion()
        first, second = [row["format"] for row in proposed["candidates"]]
        self.assertEqual(proposed["candidate_list_sha256"],
                         feedback.fingerprint(feedback.FORMAT_KIND, proposed["candidates"]))
        correct = self.review(proposed, first, "correct", model="invented-model", model_choice=first)
        incorrect = self.review(proposed, second, "incorrect", model="invented-model", model_choice=second)
        corrected = self.review(proposed, first, "corrected", correction="Reviewer-observed alternative",
                                model="invented-model", model_choice=first)
        self.assertEqual([correct["outcome"], incorrect["outcome"], corrected["outcome"]],
                         ["correct", "incorrect", "corrected"])
        self.assertEqual(corrected["candidates"], proposed["candidates"])
        self.assertEqual(corrected["correction"], "Reviewer-observed alternative")
        self.assertEqual(corrected["basis"]["signatures"], {"score": 5, "possible": 5, "matched_signatures": 2, "matched": [
            {"pattern": "Example Document", "weight": 3, "description": None},
            {"pattern": "Account Summary", "weight": 2, "description": None},
        ]})
        self.assertEqual(records.replay(self.ws), {})
        self.assertEqual(records.replay(self.ws, records.read_log(self.ws)), {})
        self.assertEqual(records.verify_log(self.ws), [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), self.original)
        for value in (first, second):
            with self.assertRaisesRegex(Exception, "candidate, not a stable"):
                document_formats.get(self.ws, value)

        report = feedback.report(self.ws, feedback.FORMAT_KIND)
        self.assertEqual((report["observations"], report["correct"], report["incorrect"], report["corrected"],
                          report["accepted"]), (3, 1, 1, 1, 2))
        self.assertEqual(report["acceptance_rate"], 2 / 3)
        self.assertEqual(report["correction_rate"], 1 / 3)
        self.assertEqual(report["by_kind"][0]["candidate_kind"], feedback.FORMAT_KIND)
        self.assertEqual(len(report["groups"]), 2)
        first_group = next(row for row in report["groups"] if row["candidate"] == first)
        self.assertEqual((first_group["observations"], first_group["corrected"], first_group["model"]),
                         (2, 1, "invented-model"))
        self.assertEqual(first_group["signature_basis"], {"score": 5, "possible": 5, "matched_signatures": 2, "matched": [
            {"pattern": "Example Document", "weight": 3, "description": None},
            {"pattern": "Account Summary", "weight": 2, "description": None},
        ]})
        second_group = next(row for row in report["groups"] if row["candidate"] == second)
        self.assertEqual(second_group["acceptance_rate"], 0.0)
        self.assertEqual(second_group["measurement"], "observed")

    def test_format_replay_and_fingerprint_mismatch_write_nothing(self):
        self.install("court-orders")
        proposed = self.suggestion()
        candidate = proposed["candidates"][0]["format"]
        self.install("other-orders")
        with self.assertRaisesRegex(feedback.CandidateFeedbackError, "fingerprint does not match"):
            self.review(proposed, candidate, "correct")
        self.assertFalse(any(row.get("op") == "candidate_feedback" for row in records.read_log(self.ws)))
        current = self.suggestion()
        with self.assertRaisesRegex(feedback.CandidateFeedbackError, "not in the exact candidate list"):
            self.review(current, "absent@1.0.0:none", "correct")
        with self.assertRaisesRegex(feedback.CandidateFeedbackError, "fingerprint does not match"):
            cli_formats.review(self.ws, self.source, candidate, "correct", "0" * 64,
                               reviewer="Invented Reviewer", reason="Deliberately stale invented review")
        self.assertFalse(any(row.get("op") == "candidate_feedback" for row in records.read_log(self.ws)))

    def test_only_the_person_records_or_reads_feedback(self):
        self.install("court-orders")
        proposed = self.suggestion()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(feedback.CandidateFeedbackError, "Only the person"):
                self.review(proposed, proposed["candidates"][0]["format"], "correct")
            with self.assertRaisesRegex(feedback.CandidateFeedbackError, "Only the person"):
                feedback.report(self.ws)
        self.assertFalse(any(row.get("op") == "candidate_feedback" for row in records.read_log(self.ws)))

    def test_candidate_labels_preserve_text_and_native_provenance_without_writes(self):
        response, calls = self.label_response()
        self.assertEqual(len(calls), 1)
        _, payload = calls[0]
        prompt = payload["messages"][1]["content"]
        self.assertIn("  Printed  ORIGINAL  ", prompt)
        self.assertIn("Working  Description", prompt)
        self.assertNotIn("provenance", json.dumps(payload))
        for forbidden in ("owner", "payee", "classification", "signed_amount", "reconciliation"):
            self.assertNotIn(forbidden, json.dumps(payload["messages"][1]))
        candidate = response["candidates"][0]
        self.assertEqual(candidate["label"], "Invented display candidate")
        self.assertEqual(candidate["status"], "not_reviewed")
        self.assertEqual(candidate["original_description"], "  Printed  ORIGINAL  ")
        self.assertEqual(candidate["working_description"], "Working  Description")
        self.assertEqual(candidate["provenance"], self.label_request()["items"][0]["provenance"])
        self.assertEqual(response["candidate_list_sha256"],
                         feedback.fingerprint(feedback.LABEL_KIND, response["candidates"]))
        self.assertFalse(response["applied"])
        self.assertFalse(response["persisted"])
        self.assertFalse(any(row.get("op") == "candidate_feedback" for row in records.read_log(self.ws)))
        self.assertEqual(self.path.read_text(encoding="utf-8"), self.original)

        saved = self.root / "invented-label-response.json"
        saved.write_text(json.dumps(response), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["candidate", "review", str(saved), candidate["item"], "--outcome", "corrected",
                         "--fingerprint", response["candidate_list_sha256"], "--correction", "Reviewer display wording",
                         "--reviewer", "Invented Reviewer", "--why", "Checked the invented descriptions",
                         "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 0, out.getvalue())
        recorded = json.loads(out.getvalue())
        self.assertEqual(recorded["outcome"], "corrected")
        self.assertEqual(recorded["candidates"], response["candidates"])
        self.assertEqual(recorded["correction"], "Reviewer display wording")
        by_kind = feedback.report(self.ws, feedback.LABEL_KIND)["by_kind"][0]
        self.assertEqual((by_kind["observations"], by_kind["corrected"], by_kind["correction_rate"]), (1, 1, 1.0))
        self.assertEqual(self.path.read_text(encoding="utf-8"), self.original)

    def test_fenced_label_request_is_refused_before_any_model_call(self):
        fenced_path = self.root / "fenced.txt"
        fenced_path.write_text("PRIVATE-CANARY description\n", encoding="utf-8")
        fenced = sources.add_paths(self.ws, [fenced_path], fences=["identifying"]).added[0]["id"]
        called = []
        def transport(*args):
            called.append(args)
            raise AssertionError("A real or invented model must not be called")
        with self.assertRaisesRegex(Exception, "fenced from local models") as caught:
            candidate_labels.propose(self.ws, self.label_request(fenced, "PRIVATE-CANARY description"),
                                     model="invented-model", transport=transport)
        self.assertEqual(called, [])
        self.assertNotIn("PRIVATE-CANARY", str(caught.exception))
        self.assertNotIn(fenced, str(caught.exception))
        self.assertEqual(fenced_path.read_text(encoding="utf-8"), "PRIVATE-CANARY description\n")

    def test_feedback_audit_entry_inherits_fences_from_native_sources(self):
        fenced_path = self.root / "fenced-feedback.txt"
        fenced_path.write_text("FENCED-FEEDBACK-CANARY\n", encoding="utf-8")
        fenced = sources.add_paths(self.ws, [fenced_path], fences=["identifying"]).added[0]["id"]
        candidates = [{
            "item": "invented-flow", "label": "Invented candidate", "status": "not_reviewed",
            "original_description": "FENCED-FEEDBACK-CANARY", "working_description": None,
            "provenance": [{"source": fenced, "origin": fenced + "#l1"}],
        }]
        recorded = feedback.record(self.ws, feedback.LABEL_KIND, candidates, "invented-flow", "correct",
                                   feedback.fingerprint(feedback.LABEL_KIND, candidates),
                                   reviewer="Invented Reviewer", reason="Invented feedback for a fenced source",
                                   model="invented-model", sources=[fenced])
        out = io.StringIO()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), contextlib.redirect_stdout(out):
            self.assertEqual(main(["log", "-w", str(self.ws.root)]), 0)
        self.assertNotIn("FENCED-FEEDBACK-CANARY", out.getvalue())
        self.assertNotIn(recorded["id"], out.getvalue())
        self.assertIn("material fenced from AI", out.getvalue())
        self.assertEqual(records.verify_log(self.ws), [])

    def test_format_feedback_inherits_exact_row_and_binding_fences(self):
        self.install("court-orders")
        packages.install(self.ws, ROOT / "packages/accounting")
        cases = []
        row_path = self.root / "row-feedback.csv"
        row_path.write_text("id,note\nR1,Example Document Account Summary\n", encoding="utf-8")
        row_sid = tables.add_table(self.ws, row_path, name="format_rows", why="invented row-fenced format")["source"]
        records.set_fences(self.ws, "format_rows/R1", ["identifying"], why="fence the reviewed format row")
        cases.append(("row", row_sid))

        binding_path = self.root / "binding-feedback.csv"
        binding_path.write_text(
            "id,date,account,currency,amount,description\n"
            "T1,2090-04-01,Sample,USD,1.00,Example Document Account Summary\n",
            encoding="utf-8",
        )
        binding_sid = tables.add_table(self.ws, binding_path, name="format_binding", why="invented bound format")["source"]
        package_tables.bind(self.ws, "accounting", "transactions", "format_binding",
                            fences=["financial"], why="fence the format binding")
        cases.append(("binding", binding_sid))

        for tag, sid in cases:
            with self.subTest(tag=tag):
                locator = sid + "#row:1"
                proposed = cli_formats.propose(self.ws, locator)
                candidate = proposed["candidates"][0]["format"]
                reason = "REVIEWER-REASON-CANARY-" + tag
                correction = "REVIEWER-CORRECTION-CANARY-" + tag
                recorded = cli_formats.review(
                    self.ws, locator, candidate, "corrected", proposed["candidate_list_sha256"],
                    reviewer="Invented Reviewer", reason=reason, correction=correction,
                )
                self.assertEqual(recorded["candidate_list_sha256"], proposed["candidate_list_sha256"])
                self.assertEqual(cli_formats.propose(self.ws, locator)["candidate_list_sha256"],
                                 proposed["candidate_list_sha256"])
                out = io.StringIO()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), contextlib.redirect_stdout(out):
                    self.assertEqual(main(["log", "-w", str(self.ws.root)]), 0)
                rendered = out.getvalue()
                self.assertNotIn(reason, rendered)
                self.assertNotIn(correction, rendered)
                self.assertNotIn(recorded["id"], rendered)
                self.assertIn("material fenced from AI", rendered)
                self.assertEqual(records.verify_log(self.ws), [])

    def test_model_cannot_add_financial_fields_or_unknown_items(self):
        for content in (
            {"labels": [{"item": "2026-01-31/invented-flow", "label": "Candidate", "owner": "Invented Owner"}]},
            {"labels": [{"item": "not-supplied", "label": "Candidate"}]},
            {"labels": [], "owner": "Invented Owner"},
        ):
            with self.subTest(content=content):
                reply = {"choices": [{"message": {"content": json.dumps(content)}}]}
                with self.assertRaisesRegex(Exception, "only|not supplied"):
                    candidate_labels.propose(self.ws, self.label_request(), model="invented-model",
                                             transport=lambda *args: reply)
        self.assertFalse(any(row.get("op") == "candidate_feedback" for row in records.read_log(self.ws)))

    def test_zero_observations_and_an_observed_zero_rate_are_distinct(self):
        all_empty = feedback.report(self.ws)
        self.assertEqual([row["candidate_kind"] for row in all_empty["by_kind"]], list(feedback.KINDS))
        self.assertTrue(all(row["measurement"] == "no_observations" and row["acceptance_rate"] is None
                            for row in all_empty["by_kind"]))
        empty = feedback.report(self.ws, feedback.LABEL_KIND)
        self.assertEqual(empty["observations"], 0)
        self.assertIsNone(empty["acceptance_rate"])
        self.assertIsNone(empty["correction_rate"])
        self.assertEqual(empty["by_kind"][0]["measurement"], "no_observations")
        self.assertEqual(empty["groups"], [])

        response, _ = self.label_response()
        feedback.record(self.ws, feedback.LABEL_KIND, response["candidates"], response["candidates"][0]["item"],
                        "incorrect", response["candidate_list_sha256"], reviewer="Invented Reviewer",
                        reason="The invented wording did not help", model=response["model"], sources=response["sources"])
        observed = feedback.report(self.ws, feedback.LABEL_KIND)
        self.assertEqual(observed["observations"], 1)
        self.assertEqual(observed["accepted"], 0)
        self.assertEqual(observed["acceptance_rate"], 0.0)
        self.assertEqual(observed["correction_rate"], 0.0)
        self.assertEqual(observed["measurement"], "observed")

    def test_format_review_cli_reports_the_exact_fingerprint(self):
        self.install("court-orders")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["format", "suggest", self.source, "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 0)
        proposed = json.loads(out.getvalue())
        candidate = proposed["candidates"][0]["format"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["format", "review", self.source, candidate, "--outcome", "correct",
                         "--fingerprint", proposed["candidate_list_sha256"], "--reviewer", "Invented Reviewer",
                         "--why", "Checked the invented source", "--model", "invented-model",
                         "--model-choice", candidate, "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 0, out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["format", "outcomes", "--json", "-w", str(self.ws.root)])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())["correct"], 1)

    def test_whitespace_model_colliding_sort_keys_and_missing_signature_keys(self):
        self.install("court-orders")
        proposed = self.suggestion()
        candidate = proposed["candidates"][0]["format"]
        before = len(records.read_log(self.ws))

        # Whitespace-only or empty optional text fields must be rejected whenever not None.
        for bad_kwargs in (
            {"model": "   ", "model_choice": candidate},
            {"model": ""},
            {"model": "invented-model", "model_choice": "   "},
            {"model": "invented-model", "model_choice": ""},
            {"outcome": "corrected", "correction": "   "},
            {"outcome": "correct", "correction": "   "},
            {"reviewer": "   "},
        ):
            outcome = bad_kwargs.pop("outcome", "correct")
            reviewer = bad_kwargs.pop("reviewer", "Invented Reviewer")
            with self.subTest(bad_kwargs=bad_kwargs, outcome=outcome, reviewer=reviewer):
                with self.assertRaises(feedback.CandidateFeedbackError):
                    feedback.record(
                        self.ws, feedback.FORMAT_KIND, proposed["candidates"], candidate, outcome,
                        proposed["candidate_list_sha256"], reviewer=reviewer,
                        reason="Invented validation check", **bad_kwargs,
                    )
        self.assertEqual(len(records.read_log(self.ws)), before)

        # Incomplete FORMAT_KIND candidate dicts raise CandidateFeedbackError, never raw KeyError.
        for incomplete in (
            [{"format": "court-orders@1.0.0:native_v1"}],
            [{"format": "court-orders@1.0.0:native_v1", "score": 3, "possible": 5}],
            [{"format": "court-orders@1.0.0:native_v1", "score": True, "possible": 5, "matched_signatures": 1}],
            [{"format": "court-orders@1.0.0:native_v1", "score": 3, "possible": 5, "matched_signatures": 1,
              "signature_basis": "not-a-list"}],
        ):
            with self.subTest(incomplete=incomplete):
                fp = feedback.fingerprint(feedback.FORMAT_KIND, incomplete)
                with self.assertRaises(feedback.CandidateFeedbackError):
                    feedback.record(
                        self.ws, feedback.FORMAT_KIND, incomplete, "court-orders@1.0.0:native_v1", "correct", fp,
                        reviewer="Invented Reviewer", reason="Invented incomplete signature check",
                    )
        self.assertEqual(len(records.read_log(self.ws)), before)

        # Legacy logs containing both model=None and model="" sort deterministically regardless of insertion order.
        for order in ((None, "", "alpha"), ("", None, "alpha"), ("alpha", "", None)):
            with self.subTest(order=order):
                ws = workspace.init(self.root / f"sort-order-{'-'.join(str(x) for x in order)}", "research-archive")
                cands = [{"item": "flow-1", "label": "Label", "status": "not_reviewed"}]
                fp = feedback.fingerprint(feedback.LABEL_KIND, cands)
                with ws.writing():
                    for idx, model_val in enumerate(order, 1):
                        records._append(ws, {
                            "op": "candidate_feedback", "record": f"candidate-feedback-{idx:04d}",
                            "candidate_kind": feedback.LABEL_KIND, "candidate": "flow-1",
                            "candidates": cands, "candidate_list_sha256": fp,
                            "outcome": "correct", "correction": None,
                            "basis": {"model": model_val, "model_choice": None, "signatures": None},
                            "sources": [], "reviewer": "Invented Reviewer",
                            "at": "2090-01-01T00:00:00Z", "by": "Invented Reviewer", "why": "legacy order check",
                        })
                report = feedback.report(ws, feedback.LABEL_KIND)
                self.assertEqual([group["model"] for group in report["groups"]], [None, "", "alpha"])

    def test_package_binding_fences_and_reloaded_policies_block_candidate_models(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"binding-fences-{profile}", profile)
                packages.install(ws, ROOT / "packages/accounting")
                ledger = self.root / f"ledger-{profile}.csv"
                ledger.write_text(
                    "date,account,currency,amount,description\n"
                    "2090-04-01,Checking,USD,-15.00,FINANCIAL-CANARY\n",
                    encoding="utf-8",
                )
                lmeta = tables.add_table(ws, ledger, name="ledger", why="invented native ledger")
                package_tables.bind(ws, "accounting", "transactions", "ledger",
                                    fences=["financial"], why="bind invented ledger")
                self.assertEqual(sources.load_meta(ws, lmeta["source"])["fences"], [])

                called = []
                def refuse_transport(*args):
                    called.append(args)
                    raise AssertionError("fenced description reached model")

                def allow_transport(url, payload):
                    called.append(payload)
                    return {"choices": [{"message": {"content": json.dumps({"labels": [{
                        "item": "ledger/1", "label": "Invented Label",
                    }]})}}]}

                full_req = {"items": [{
                    "item": "ledger/1", "original_description": "FINANCIAL-CANARY",
                    "working_description": None,
                    "provenance": [{
                        "package": "accounting", "dataset": "transactions", "table": "ledger",
                        "record": "ledger/1", "source": lmeta["source"], "origin": lmeta["source"] + "#row:1",
                    }],
                }]}
                stripped_req = {"items": [{
                    "item": "opaque-item", "original_description": "FINANCIAL-CANARY",
                    "working_description": None,
                    "provenance": [{"source": lmeta["source"], "origin": lmeta["source"] + "#row:1"}],
                }]}
                for req in (full_req, stripped_req):
                    with self.assertRaisesRegex(Exception, "fenced from local models") as caught:
                        candidate_labels.propose(ws, req, model="invented-model", transport=refuse_transport)
                    self.assertNotIn("FINANCIAL-CANARY", str(caught.exception))
                self.assertEqual(called, [])

                # Loosening financial to ai-only on disk must be seen even with a stale ws handle,
                # while assistant mode remains blocked and tightening back blocks local again.
                workspace.set_fence_policy(ws.root, "financial", ["ai"])
                person_env = {k: v for k, v in os.environ.items()
                              if k not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
                with patch.dict(os.environ, person_env, clear=True):
                    ok = candidate_labels.propose(ws, full_req, model="invented-model", transport=allow_transport)
                self.assertEqual(ok["candidates"][0]["label"], "Invented Label")
                self.assertEqual(len(called), 1)
                with patch.dict(os.environ, {**person_env, "COLLATOR_ASSISTANT": "1"}, clear=True):
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_labels.propose(ws, full_req, model="invented-model", transport=refuse_transport)
                stale_open = workspace.open_workspace(ws.root)
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                with patch.dict(os.environ, person_env, clear=True):
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_labels.propose(stale_open, full_req, model="invented-model", transport=refuse_transport)

    def test_row_record_fences_by_path_and_fail_closed_table_sources(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"row-fences-{profile}", profile)
                fence = "minor" if profile == "court-matter" else "identifying"
                strict = "privileged" if profile == "court-matter" else "restricted"
                open_file = self.root / f"open-{profile}.txt"
                open_file.write_text("Open invented note\n", encoding="utf-8")
                open_src = sources.add_paths(ws, [open_file]).added[0]["id"]

                deadlines = self.root / f"deadlines-{profile}.csv"
                deadlines.write_text(
                    "id,due,what,source_doc\n"
                    "D1,2090-05-01,Open invented task,public/open.txt\n"
                    "D2,2090-05-02,ROW-FENCED-CANARY,sealed/private.pdf\n",
                    encoding="utf-8",
                )
                dmeta = tables.add_table(
                    ws, deadlines, name="deadlines",
                    schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": None, "locator": None}],
                            "fences_by_path": [{"match": "^sealed/", "fence": fence}]},
                    why="invented deadlines with path fence",
                )
                dsrc = dmeta["source"]

                def refuse_transport(*args):
                    raise AssertionError("fenced item reached model")

                def ok_transport(url, payload):
                    item_id = json.loads(payload["messages"][1]["content"].split("ITEMS:\n", 1)[1])[0]["item"]
                    return {"choices": [{"message": {"content": json.dumps({"labels": [{
                        "item": item_id, "label": "Open Candidate",
                    }]})}}]}

                person_env = {k: v for k, v in os.environ.items()
                              if k not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}

                # Open row D1 is proved unfenced and allowed.
                open_req = {"items": [{
                    "item": "deadlines/D1", "original_description": "Open invented task",
                    "working_description": None,
                    "provenance": [{"table": "deadlines", "record": "deadlines/D1",
                                    "source": dsrc, "origin": dsrc + "#row:1"}],
                }]}
                with patch.dict(os.environ, person_env, clear=True):
                    res = candidate_labels.propose(ws, open_req, model="invented-model", transport=ok_transport)
                self.assertEqual(res["candidates"][0]["label"], "Open Candidate")

                # Fenced row D2 must be blocked whether named via record, item, id, origin #row:2, or relative locator.
                fenced_requests = [
                    {"items": [{"item": "alias-1", "original_description": "ROW-FENCED-CANARY",
                                "working_description": None,
                                "provenance": [{"record": "deadlines/D2", "source": dsrc, "origin": dsrc + "#row:1"}]}]},
                    {"items": [{"item": "deadlines/D2", "original_description": "ROW-FENCED-CANARY",
                                "working_description": None,
                                "provenance": [{"source": open_src, "origin": open_src + "#l1"}]}]},
                    {"items": [{"item": "alias-2", "original_description": "ROW-FENCED-CANARY",
                                "working_description": None,
                                "provenance": [{"table": "deadlines", "id": "D2", "source": open_src}]}]},
                    {"items": [{"item": "alias-3", "original_description": "ROW-FENCED-CANARY",
                                "working_description": None,
                                "provenance": [{"source": dsrc, "origin": dsrc + "#row:2"}]}]},
                    {"items": [{"item": "alias-4", "original_description": "ROW-FENCED-CANARY",
                                "working_description": None,
                                "provenance": [{"source": dsrc, "locator": "row:2"}]}]},
                    # Table source without a provably unfenced row must fail closed.
                    {"items": [{"item": "alias-5", "original_description": "UNSPECIFIED-ROW",
                                "working_description": None,
                                "provenance": [{"source": dsrc}]}]},
                    {"items": [{"item": "alias-6", "original_description": "MISSING-ROW",
                                "working_description": None,
                                "provenance": [{"source": dsrc, "origin": dsrc + "#row:999"}]}]},
                ]
                for env in (person_env, {**person_env, "COLLATOR_ASSISTANT": "1"}):
                    with patch.dict(os.environ, env, clear=True):
                        for req in fenced_requests:
                            with self.assertRaisesRegex(Exception, "fenced from local models"):
                                candidate_labels.propose(ws, req, model="invented-model", transport=refuse_transport)

                # Explicit record-level fence on a standalone record is also enforced.
                rtype, fields = (("event", {"date": "2090-05-03", "what": "RECORD-CANARY"})
                                 if profile == "court-matter"
                                 else ("statement", {"said": "RECORD-CANARY", "recorded_on": "2090-05-03"}))
                rec = records.create(ws, rtype, fields, [], fences=[strict], why="invented fenced record")
                rec_req = {"items": [{
                    "item": rec["id"], "original_description": "RECORD-CANARY",
                    "working_description": None,
                    "provenance": [{"source": open_src, "record_id": rec["id"]}],
                }]}
                with patch.dict(os.environ, person_env, clear=True):
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_labels.propose(ws, rec_req, model="invented-model", transport=refuse_transport)

    def test_candidate_categories_enforces_row_level_set_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"cat-row-fence-{profile}", profile)
                strict = "privileged" if profile == "court-matter" else "restricted"
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                txns = self.root / f"txns-{profile}.csv"
                txns.write_text(
                    "id,date,account,currency,amount,description\n"
                    "T1,2090-05-01,Checking,USD,-40.00,SECRET-ROW-PAYEE\n"
                    "T2,2090-05-02,Checking,USD,-12.00,OPEN-ROW-PAYEE\n",
                    encoding="utf-8",
                )
                bound = package_tables.import_table(ws, "accounting", "transactions", txns,
                                                    table="txns", why="invented transactions")
                tax = self.root / f"tax-{profile}.csv"
                tax.write_text("main,sub\nSupplies,Paper\n", encoding="utf-8")
                package_tables.import_table(ws, "statement-ledger", "category_taxonomy", tax,
                                            table="tax", why="invented taxonomy")
                workspace.set_fence_policy(ws.root, "financial", ["ai"])
                records.set_fences(ws, "txns/T1", [strict], why="row is fenced")

                person_env = {k: v for k, v in os.environ.items()
                              if k not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
                fenced_req = {"items": [{
                    "item": "txns/T1", "description": "SECRET-ROW-PAYEE",
                    "provenance": [{"source": bound["source"], "record": "txns/T1"}],
                }]}
                open_req = {"items": [{
                    "item": "txns/T2", "description": "OPEN-ROW-PAYEE",
                    "provenance": [{"source": bound["source"], "record": "txns/T2"}],
                }]}
                with patch.dict(os.environ, person_env, clear=True):
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_categories.propose(
                            ws, fenced_req, model="invented-model",
                            transport=lambda *_: self.fail("row-fenced description reached model"),
                        )
                    ok = candidate_categories.propose(
                        ws, open_req, model="invented-model",
                        transport=lambda *_: {"choices": [{"message": {"content": json.dumps({
                            "categories": [{"item": "txns/T2", "main": "Supplies", "sub": "Paper"}],
                        })}}]},
                    )
                self.assertEqual(ok["candidates"][0]["main"], "Supplies")
                with patch.dict(os.environ, {**person_env, "COLLATOR_ASSISTANT": "1"}, clear=True):
                    with self.assertRaisesRegex(Exception, "fenced from local models"):
                        candidate_categories.propose(
                            ws, open_req, model="invented-model",
                            transport=lambda *_: self.fail("ai-fenced financial row reached model"),
                        )


if __name__ == "__main__":
    unittest.main()
