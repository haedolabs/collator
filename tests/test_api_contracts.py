"""Public JSON contracts. A caller can ignore new fields and pass IDs between interfaces."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import cli, kernel, sources
from _helpers import PROFILES, TempCache
from test_kernel import CANARY, Fixture


class ApiContracts(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    @contextlib.contextmanager
    def case(self, profile):
        self.fx = Fixture(self.base, profile)
        with patch.dict(os.environ, COLLATOR_ASSISTANT="1"):
            yield self.fx

    def clean(self, text):
        self.assertNotIn(CANARY, text)
        for hidden in self.fx.fenced_ids:
            self.assertNotIn(hidden, text)

    def command(self, *words, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            actual = cli.main([*words, "-w", str(self.fx.ws.root), "--json"])
        self.assertEqual(actual, code, err.getvalue())
        self.clean(out.getvalue())
        if code in (2, 130):
            self.assertEqual(out.getvalue(), "")
            self.assertTrue(err.getvalue().strip())
            self.assertNotIn(CANARY, err.getvalue())
            return
        return json.loads(out.getvalue())

    def call(self, op, error=None, **args):
        raw = json.dumps(kernel.execute(self.fx.ws, op, args, "ai"), allow_nan=False)
        self.clean(raw)
        reply = json.loads(raw)
        self.assertEqual((reply["schema"], reply["operation"], reply["boundary"]), ("collator.kernel/1", op, "ai"))
        self.assertIs(reply["ok"], error is None)
        for key, kind in (("provenance", list), ("withheld", dict), ("limits", dict), ("problems", list)):
            self.assertIsInstance(reply[key], kind)
        self.assertIn("coverage", reply)
        if error:
            self.assertEqual(reply["error"]["code"], error)
            self.assertTrue(reply["error"]["message"])
            self.assertIsNone(reply["data"])
            self.assertIsNone(reply["coverage"])
            self.assertEqual(reply["provenance"], [])
        else:
            self.assertIsNone(reply["error"])
            self.assertIsInstance(reply["data"], dict)
        return reply

    def test_from_search_to_a_verified_citation(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), self.case(profile) as fx:
                listing = self.command("sources")
                source = next(row for row in listing if row["name"] == "order.txt")
                self.assertEqual((source["id"], source["status"]), (fx.order, "read"))
                found = self.command("find", "hearing")
                passage = next(row for row in found["passages"] if row["source"] == source["name"])
                place = passage["locator"]
                self.assertEqual(place, source["id"] + "#l1")
                hit = next(row for row in self.call("find", query=found["query"])["data"]["hits"] if row["locator"] == place)
                self.assertEqual((hit["source"], hit["source_name"]), (source["id"], source["name"]))
                shown = self.command("show", hit["locator"])
                line, = shown["lines"]
                self.assertEqual((shown["locator"], line["place"], line["text"]), (place, place, passage["line"]))
                text, = self.call("show", locator=line["place"])["data"]["lines"]
                self.assertEqual((text["locator"], text["text"]), (place, line["text"]))

                record = next(row for row in found["records"] if row["id"] == fx.record)
                detail = self.call("record", id=record["id"])["data"]
                self.assertEqual((detail["id"], detail["type"], detail["status"]), (record["id"], record["type"], record["status"]))
                evidence, = detail["evidence"]
                self.assertEqual((evidence["at"], evidence["quote"]), (place, text["text"]))
                trace = self.call("trace", item=detail["id"])
                self.assertEqual(trace["data"]["item"], record["id"])
                addresses = [p["address"] for p in trace["provenance"] if p["kind"] == "place"]
                self.assertIn(place, addresses)
                check = self.call("check_quote", locator=place, quote=evidence["quote"])["data"]
                self.assertEqual((check["result"], check["place"]), ("found", place))
                self.assertIs(check["evidence_eligible"], True)
                answer = f'The order says “{text["text"]}” [{place}].'
                verified = self.call("verify_claims", answer=answer, given=addresses)
                self.assertEqual(verified["data"]["marks"]["held"], 1)

    def test_empty_search_preserves_scope_and_counts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), self.case(profile) as fx:
                listed = self.command("sources")
                status = self.command("status")
                self.assertEqual(status["profile"], fx.profile)
                hidden = status["fenced_from_ai"]["sources"]
                self.assertGreater(hidden, 0)
                self.assertEqual(status["sources"], len(listed) + hidden)
                empty = self.command("find", "unmatchedword")
                self.assertEqual((empty["passages"], empty["records"]), ([], []))
                search = self.call("find", query=empty["query"])
                self.assertEqual(search["data"]["hits"], [])
                self.assertIn("no_match", [p["code"] for p in search["problems"]])
                for response in (empty, search, self.call("status")):
                    counts = response["coverage"]
                    self.assertEqual((counts["total"], counts["searched"], counts["fenced"]), (status["sources"], len(listed), hidden))
                    self.assertEqual((counts["partial"], counts["skipped"], counts["unreadable"]), (0, 0, []))
                self.assertEqual(search["withheld"]["sources"], hidden)
                coverage = self.call("coverage")
                self.assertEqual(coverage["coverage"]["channels"], len(coverage["data"]["channels"]))

    def test_refusals_and_interruptions_do_not_look_like_empty_answers(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), self.case(profile) as fx:
                hidden = self.call("show", "unavailable", locator=fx.kid)
                missing = self.call("show", "unavailable", locator="src-000000000000")
                self.assertEqual(hidden["error"]["message"], missing["error"]["message"])
                self.call("show", "invalid_argument", locator="invalid")
                self.command("show", fx.kid, code=2)
                with patch.object(sources, "list_sources", side_effect=KeyboardInterrupt):
                    self.command("sources", code=130)

    def test_a_failed_workspace_check_still_returns_a_json_report(self):
        for profile in PROFILES:
            with self.subTest(profile=profile), self.case(profile) as fx:
                self.assertEqual(self.command("check", "--all")["needs_fingerprint"], 0)
                old = sources.load_meta(fx.ws, fx.note)
                del old["text_sha256"]
                sources.write_meta(fx.ws, old, "Reading from before text fingerprints")
                report = self.command("check", "--all", code=1)
                self.assertEqual(report["needs_fingerprint"], 1)
                self.assertEqual(report["sources"]["needs-fingerprint"], 1)
