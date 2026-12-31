"""Single-item reads and grouped changes under both profiles."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import basis, kernel, records, sources, store, tables
from _helpers import PROFILES, TempCache
from test_kernel import AI_FENCE, Fixture


class TargetedReads(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def test_history_fences_and_search_without_full_scans(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                records.update(fx.ws, fx.record, values={"what" if profile == "court-matter" else "said": "Moved"},
                               why="See " + fx.kid)
                with patch.object(store, "all_records", side_effect=AssertionError), \
                        patch.object(records, "read_log", side_effect=AssertionError), \
                        patch.object(sources, "list_sources", side_effect=AssertionError):
                    answer = kernel.run(fx.ws, "record", {"id": fx.record})
                    self.assertEqual(answer.withheld["history"], 1)
                    self.assertNotIn(fx.kid, answer.text)
                    for boundary in ("ai", "local"):
                        found = kernel.run(fx.ws, "find", {"query": "hearing"}, boundary)
                        self.assertTrue(found.data["hits"])
                        self.assertEqual(found.withheld["sources"], 3)
                        self.assertEqual(found.coverage["total"], 7)
                        self.assertEqual(found.coverage["searched"], 4)

    def test_claim_addresses_only_look_up_supplied_records(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                with patch.object(store, "all_records", side_effect=AssertionError):
                    answer = kernel.run(fx.ws, "verify_claims", {
                        "answer": "The hearing moved.", "given": [fx.record, fx.hidden_record, "rec-missing"]})
                self.assertEqual(answer.withheld["addresses"], 2)

    def test_row_history_keeps_the_fences_of_earlier_imports(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = Fixture(self.base, profile).ws
                path = self.base / "events.csv"
                path.write_text("id,name\nA,Private\n", encoding="utf-8")
                first = tables.add_table(ws, path, why="first list")
                records.set_fences(ws, "events/A", ["notes"], why="private reason")
                path.write_text("id,name\nA,Public\n", encoding="utf-8")
                tables.add_table(ws, path, why="revised list")
                sources.set_fences(ws, first["source"], add=[AI_FENCE[profile]], why="protect the old list")
                with patch.object(records, "read_log", side_effect=AssertionError):
                    answer = kernel.run(ws, "record", {"id": "events/A"})
                self.assertEqual(answer.data["fields"]["name"], "Public")
                self.assertEqual(answer.withheld["history"], 1)
                self.assertNotIn("private reason", answer.text)

    def test_bulk_basis_uses_one_verified_batch(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                level = next(iter(basis.scale(fx.ws.profile)["levels"]))
                targets = [fx.order, fx.thread, fx.record]
                with patch.object(records, "_append_batch", wraps=records._append_batch) as append:
                    entries = basis.set_rule(fx.ws, targets, level=level, why="reviewed together")
                    append.assert_called_once()
                self.assertEqual([e["target"] for e in entries], targets)
                self.assertEqual([e["batch"]["index"] for e in entries], [0, 1, 2])
                self.assertEqual(records.verify_log(fx.ws), [])
                self.assertEqual(set(basis.rules(fx.ws)), set(targets))

    def test_a_partial_basis_write_leaves_every_rule_in_place(self):
        write = os.write

        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                targets = [fx.order, fx.thread]
                level = next(iter(basis.scale(fx.ws.profile)["levels"]))
                basis.set_rule(fx.ws, targets, level=level, why="reviewed together")
                before = fx.ws.records_log.read_bytes()

                def first_line(fd, data):
                    if os.fstat(fd).st_size > len(before):
                        raise OSError("no space left")
                    return write(fd, data[:data.index(b"\n") + 1])

                with patch.object(os, "write", side_effect=first_line), self.assertRaisesRegex(OSError, "no space left"):
                    basis.set_rule(fx.ws, targets, clear=True, why="superseded")
                self.assertEqual(fx.ws.records_log.read_bytes(), before)
                self.assertEqual(set(basis.rules(fx.ws)), set(targets))
