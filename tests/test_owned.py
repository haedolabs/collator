"""Owned tables: the workspace as the master copy of a table, row by row, and the file written back exactly."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError
from collator import index as I
from collator import owned as O
from collator import records as R
from collator import store
from collator import tables as TB
from collator import totals
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index

FORMATS = {
    "plain": b"id,statement,amount,as_of\nF1,The house was listed,1200,2026-03-01\nF2,\"Rent, then utilities\",850,\n",
    "crlf-bom": b"\xef\xbb\xbfid,statement,amount,as_of\r\nF1,The house was listed,1200,2026-03-01\r\nF2,\"He said \"\"no\"\"\",850,\r\n",
    "no-final-newline": b"id,statement,amount,as_of\nF1,The house was listed,1200,2026-03-01\nF2,Rent,850,",
    "quote-all": b'"id","statement","amount","as_of"\n"F1","The house was listed","1200","2026-03-01"\n"F2","Rent","850",""\n',
    "text-quoted": b'id,statement,amount,as_of\nF1,"The house was listed",1200,2026-03-01\nF2,"Rent",850,\n',
}


def run(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = main(argv)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


class OwnedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def table(self, name, data: bytes, **kw):
        path = self.base / f"{name}.csv"
        path.write_bytes(data)
        TB.add_table(self.ws, path, name=name, why="made-up rows", **kw)
        return path

    def test_every_format_exports_byte_for_byte(self):
        for label, data in FORMATS.items():
            with self.subTest(format=label):
                name = "t_" + label.replace("-", "_")
                self.table(name, data)
                self.assertEqual(O.export(self.ws, name), data, "an unchanged table, before it is owned")
                O.own(self.ws, name, why="the workspace keeps it now")
                self.assertEqual(O.export(self.ws, name), data, "and after")

    def test_add_set_retire_and_export(self):
        self.table("facts", FORMATS["crlf-bom"])
        with self.assertRaises(O.OwnedError):
            O.write(self.ws, "facts", "add", "F3", {"statement": "x"}, why="not owned yet")
        O.own(self.ws, "facts", why="master")
        O.write(self.ws, "facts", "add", "F3", {"statement": "The car was sold", "amount": "4,100", "as_of": "2026-04-02"}, why="new fact")
        O.write(self.ws, "facts", "set", "F1", {"amount": "1250"}, why="corrected from the listing")
        O.write(self.ws, "facts", "retire", "F2", why="superseded")
        out = O.export(self.ws, "facts")
        self.assertEqual(out, b"\xef\xbb\xbfid,statement,amount,as_of\r\nF1,The house was listed,1250,2026-03-01\r\n"
                              b"F3,The car was sold,\"4,100\",2026-04-02\r\n")
        self.assertIn(b"F2", O.export(self.ws, "facts", with_retired=True))
        hits = I.search_records(self.ws, "car sold", meaning=False)
        self.assertEqual([h.record_id for h in hits], ["facts/F3"], "a new row is searchable at once")
        self.assertEqual(I.search_records(self.ws, "utilities", meaning=False), [], "a retired row leaves search")
        rec = store.get_record(self.ws, "facts/F1")
        self.assertEqual(rec["fields"]["amount"], "1250")
        whys = [e.get("why") for e in store.history_entries(self.ws, "facts/F1")]
        self.assertIn("corrected from the listing", whys)
        before = O.export(self.ws, "facts")
        store.drop(self.ws)
        store.sync(self.ws)
        self.assertEqual(O.export(self.ws, "facts"), before)
        self.assertEqual(store.get_record(self.ws, "facts/F1")["fields"]["amount"], "1250", "the store is made again the same")

    def test_checks_before_anything_is_written(self):
        self.table("facts", FORMATS["plain"])
        O.own(self.ws, "facts", why="master")
        bad = [("add", "F1", {"statement": "again"}, "already a row"),
               ("add", "F9", {"colour": "red"}, "not a column"),
               ("add", "F9", {"amount": "twelve"}, "holds numbers"),
               ("add", "F9", {"as_of": "someday"}, "holds dates"),
               ("set", "F7", {"amount": "1"}, "no row"),
               ("set", "F1", {"id": "F8"}, "cannot be changed")]
        for action, key, values, words in bad:
            with self.subTest(action=action, key=key):
                with self.assertRaises(O.OwnedError) as cm:
                    O.write(self.ws, "facts", action, key, values, why="trying")
                self.assertIn(words, str(cm.exception))
        with self.assertRaises(O.OwnedError):
            O.write_many(self.ws, [{"table": "facts", "action": "add", "key": "F5", "values": {"statement": "fine"}, "why": "ok"},
                                   {"table": "facts", "action": "add", "key": "F5", "values": {"statement": "twice"}, "why": "dup"}])
        self.assertNotIn(b"F5", O.export(self.ws, "facts"), "all or none")
        with self.assertRaises(TB.TableError):
            TB.add_table(self.ws, self.base / "facts.csv", name="facts", why="taken in again")

    def test_mixed_fences_total_the_exported_rows_after_rebuild(self):
        path = self.base / "ledger.csv"
        path.write_text("id,source_path,amount\nA,open,125\nB,open,30\nC,private,15\n", encoding="utf-8")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                fence = fence_for_index(ws.profile)
                TB.add_table(ws, path, schema={"fences_by_path": [{"match": "private", "fence": fence}]}, why="ledger")
                O.own(ws, "ledger", why="keep the ledger")
                O.write(ws, "ledger", "set", "A", {"amount": "240"}, why="corrected entry")
                O.write(ws, "ledger", "retire", "B", why="duplicate")
                self.assertEqual(totals.total(ws, "ledger", sum_of="amount")["all"], {"count": 2, "sum": "255", "not_numbers": 0})
                O.write(ws, "ledger", "add", "D", {"source_path": "private", "amount": "4"}, why="new charge")
                O.write(ws, "ledger", "set", "D", {"amount": "8"}, why="correction")
                store.rebuild(ws)
                with patch.object(TB, "placed_rows", wraps=TB.placed_rows) as parse:
                    records = R.replay(ws)
                    self.assertEqual(parse.call_count, 1, "all index-fenced rows come from one pass over the table")
                self.assertEqual(R.fences_of(ws, records["ledger/D"]), [fence])
                self.assertEqual(records["ledger/D"], store.get_record(ws, "ledger/D"))
                self.assertEqual([r["id"] for r in store.table_rows(ws, "ledger")], ["ledger/A", "ledger/B", "ledger/C", "ledger/D"])
                self.assertEqual(O.export(ws, "ledger"), b"id,source_path,amount\nA,open,240\nC,private,15\nD,private,8\n")
                self.assertEqual(totals.total(ws, "ledger", sum_of="amount", exclude_ai=True)["all"]["sum"], "240")
                O.write(ws, "ledger", "retire", "D", why="withdrawn")
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "ledger/D")), [fence], "retired content stays fenced")

                private = self.base / "private_ledger.csv"
                private.write_text("id,amount\nP,53\n", encoding="utf-8")
                TB.add_table(ws, private, fences=[fence], why="whole table fenced")
                O.own(ws, "private_ledger", why="keep new rows too")
                O.write(ws, "private_ledger", "add", "E", {"amount": "59"}, why="new entry")
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "private_ledger/E")), [fence])
                self.assertEqual(I.search_records(ws, "59", meaning=False), [])

    def test_an_overlapping_write_is_refused_then_retried_against_the_new_row(self):
        path = self.base / "ledger.csv"
        path.write_bytes(FORMATS["plain"])
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                TB.add_table(ws, path, why="ledger")
                O.own(ws, "ledger", why="keep the ledger")
                validating, release = threading.Event(), threading.Event()
                current = O._current

                def pause(*args):
                    rows = current(*args)
                    if not validating.is_set():
                        validating.set()
                        self.assertTrue(release.wait(5))
                    return rows

                with ThreadPoolExecutor(1) as pool, patch.object(O, "_current", side_effect=pause):
                    first = pool.submit(O.write, ws, "ledger", "set", "F1", {"amount": "42"}, why="new amount")
                    try:
                        self.assertTrue(validating.wait(5))
                        with self.assertRaisesRegex(W.WorkspaceError, "Another command is writing"):
                            O.write(ws, "ledger", "set", "F1", {"statement": "New wording"}, why="new wording")
                    finally:
                        release.set()
                    first.result()
                O.write(ws, "ledger", "set", "F1", {"statement": "New wording"}, why="retry")
                rec = store.get_record(ws, "ledger/F1")
                self.assertEqual((rec["fields"]["amount"], rec["fields"]["statement"]), ("42", "New wording"))
                self.assertEqual(R.verify_log(ws), [])

    def test_rows_that_rest_on_files_and_fences_by_path(self):
        docs = self.base / "case"
        (docs / "health").mkdir(parents=True)
        (docs / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (docs / "health" / "clinic.txt").write_text("The visit was on March 9, 2026.\n", encoding="utf-8")
        from collator import sources as S

        S.add_paths(self.ws, [docs])
        self.table("facts", b"id,statement,source_path,quote\nF1,Hearing moved,order.txt,The hearing was moved to March 3, 2026.\n",
                   schema={"fences_by_path": [{"match": "health/", "fence": "health"}]}, base=docs)
        O.own(self.ws, "facts", why="master", base=docs)
        e = O.write(self.ws, "facts", "add", "F2", {"statement": "Clinic visit", "source_path": "health/clinic.txt",
                                                     "quote": "The visit was on March 9, 2026."}, why="from the clinic note")
        self.assertEqual([ev["check"]["result"] for ev in e["evidence"]], ["found"])
        self.assertEqual(e["fences"], ["health"])
        rec = store.get_record(self.ws, "facts/F2")
        self.assertEqual((rec["status"], rec["fences"]), ("verified", ["health"]))

    def test_the_commands(self):
        self.table("facts", FORMATS["plain"])
        w = ["-w", str(self.ws.root)]
        self.assertEqual(run(["own-table", "facts", "--why", "master", *w])[0], 0)
        code, out = run(["row", "add", "facts", "F3", "statement=The car was sold", "amount=4100", "--why", "new", "--no-meaning", *w])
        self.assertEqual(code, 0, out)
        self.assertIn("facts/F3: add", out)
        changes = self.base / "changes.jsonl"
        changes.write_text(json.dumps({"table": "facts", "action": "set", "key": "F3", "values": {"amount": "4200"}, "why": "fixed"}) + "\n"
                           + json.dumps({"table": "facts", "action": "retire", "key": "F2", "why": "gone"}) + "\n", encoding="utf-8")
        code, out = run(["row", "apply", str(changes), "--json", "--no-meaning", *w])
        self.assertEqual(code, 0, out)
        self.assertEqual([c["action"] for c in json.loads(out.strip().splitlines()[-1])["changes"]], ["set", "retire"])
        target = self.base / "out" / "facts.csv"
        self.assertEqual(run(["export-table", "facts", "--to", str(target), *w])[0], 0)
        self.assertEqual(target.read_bytes(), b"id,statement,amount,as_of\nF1,The house was listed,1200,2026-03-01\nF3,The car was sold,4200,\n")

    def test_manual_fences_preserved_on_set_and_assistant_mode_blocked(self):
        from collator import sources as S

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check02-{profile}", profile)
                w = ["-w", str(ws.root)]
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict_fence = "privileged" if profile == "court-matter" else "restricted"
                files = self.base / f"check02-files-{profile}"
                files.mkdir()
                (files / "secret_note.txt").write_text("The invented phrase stayed private.\n", encoding="utf-8")
                S.add_paths(ws, [files / "secret_note.txt"], fences=[strict_fence])

                facts = files / "facts.csv"
                facts.write_text("id,statement,amount,source_doc,quote\n"
                                 "F1,Confidential invented memo,1000,,\n"
                                 "F2,Open invented entry,200,,\n"
                                 "F3,Notes entry,300,notes/draft.txt,\n", encoding="utf-8")
                TB.add_table(ws, facts, name="facts",
                             schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": "quote"}],
                                     "fences_by_path": [{"match": "^notes/", "fence": "notes"}]},
                             why="invented facts")
                O.own(ws, "facts", why="keep facts")
                R.set_fences(ws, "facts/F1", [strict_fence], why="person fences F1")

                # Person updating F1 preserves its manual fence across set and store rebuild.
                e = O.write(ws, "facts", "set", "F1", {"amount": "1001"}, why="person update")
                self.assertEqual(e["fences"], [strict_fence])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "facts/F1")), [strict_fence])
                store.rebuild(ws)
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "facts/F1")), [strict_fence])

                # Path-fenced owned row in deadlines.
                deadlines = files / "deadlines.csv"
                deadlines.write_text("id,what,source_doc\nD1,Open task,open/order.txt\n"
                                     "D2,Private intake task,minor/intake.pdf\n", encoding="utf-8")
                TB.add_table(ws, deadlines, name="deadlines",
                             schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                                     "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]},
                             why="invented deadlines")
                O.own(ws, "deadlines", why="keep deadlines")

                # Whole-table AI-fenced table.
                school = files / "school_log.csv"
                school.write_text("id,date,what\nS1,2026-03-02,Invented private log\n", encoding="utf-8")
                TB.add_table(ws, school, name="school_log", schema={"id": "id"}, fences=[strict_fence], why="fenced table")

                before = ws.records_log.read_bytes()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    # Whole-table fenced own() matches nonexistent table wording uniformly.
                    with self.assertRaises(O.OwnedError) as cm_fenced:
                        O.own(ws, "school_log", why="probe")
                    with self.assertRaises(O.OwnedError) as cm_missing:
                        O.own(ws, "nosuch", why="probe")
                    self.assertEqual(str(cm_fenced.exception).replace("school_log", "X"),
                                     str(cm_missing.exception).replace("nosuch", "X"))

                    # Manually fenced row cannot be mutated or distinguished from missing rows.
                    with self.assertRaises(O.Refused) as cm_f1:
                        O.write(ws, "facts", "set", "F1", {"amount": "9999"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_no:
                        O.write(ws, "facts", "set", "NOPE", {"amount": "9999"}, why="probe")
                    self.assertEqual(str(cm_f1.exception).replace("F1", "K"),
                                     str(cm_no.exception).replace("NOPE", "K"))
                    self.assertNotIn(strict_fence, str(cm_f1.exception))

                    with self.assertRaises(O.Refused) as cm_ret_f1:
                        O.write(ws, "facts", "retire", "F1", why="probe")
                    with self.assertRaises(O.Refused) as cm_ret_no:
                        O.write(ws, "facts", "retire", "NOPE", why="probe")
                    self.assertEqual(str(cm_ret_f1.exception).replace("F1", "K"),
                                     str(cm_ret_no.exception).replace("NOPE", "K"))

                    # Path-fenced row cannot have its path cleared to lift its fence.
                    with self.assertRaises(O.Refused):
                        O.write(ws, "deadlines", "set", "D2", {"source_doc": ""}, why="lift path fence")

                    # Assistant cannot lift even a non-AI fence (notes) by clearing source_doc.
                    with self.assertRaisesRegex(O.Refused, "cannot lift a fence"):
                        O.write(ws, "facts", "set", "F3", {"source_doc": ""}, why="lift notes fence")
                    self.assertEqual(ws.records_log.read_bytes(), before)

                    # Assistant cannot probe quotes or filename existence on an AI-fenced source via row add.
                    e_true = O.write(ws, "facts", "add", "F9", {
                        "statement": "probe", "source_doc": "secret_note.txt",
                        "quote": "The invented phrase stayed private."
                    }, why="probe true quote")
                    e_false = O.write(ws, "facts", "add", "F10", {
                        "statement": "probe", "source_doc": "secret_note.txt",
                        "quote": "Different invented words."
                    }, why="probe false quote")
                    e_miss = O.write(ws, "facts", "add", "F11", {
                        "statement": "probe", "source_doc": "does_not_exist.txt",
                        "quote": "The invented phrase stayed private."
                    }, why="probe missing file")
                    for entry in (e_true, e_false, e_miss):
                        self.assertEqual(entry["evidence"], [])
                        self.assertEqual(entry["fences"], [])
                        self.assertEqual(entry["references"][0]["sources"], [])
                        self.assertEqual(entry["references"][0]["status"], "unresolved")
                        self.assertTrue(entry["references"][0].get("unchecked_quote"))

                    # Assistant CAN edit an open row (and keep non-AI fences intact).
                    O.write(ws, "facts", "set", "F2", {"amount": "205"}, why="open edit")
                    O.write(ws, "facts", "set", "F3", {"amount": "305"}, why="keep notes fence")
                    self.assertEqual(R.fences_of(ws, store.get_record(ws, "facts/F3")), ["notes"])

                # Person owns school_log; assistant still cannot probe columns or values on it.
                O.own(ws, "school_log", why="person owns fenced table")
                before_owned = ws.records_log.read_bytes()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    for argv_fenced, argv_missing in (
                        (["row", "set", "school_log", "S1", "nonexistent=1", "--no-meaning", "--why", "p", *w],
                         ["row", "set", "nosuch", "S1", "nonexistent=1", "--no-meaning", "--why", "p", *w]),
                        (["row", "set", "school_log", "S1", "date=2026-03-02", "--no-meaning", "--why", "p", *w],
                         ["row", "set", "nosuch", "S1", "date=2026-03-02", "--no-meaning", "--why", "p", *w]),
                    ):
                        code_f, out_f = run(argv_fenced)
                        code_m, out_m = run(argv_missing)
                        self.assertNotEqual(code_f, 0)
                        self.assertEqual(code_f, code_m)
                        self.assertEqual(out_f.replace("school_log", "X"), out_m.replace("nosuch", "X"))
                        self.assertNotIn("its columns", out_f)
                        self.assertNotIn("no column changed", out_f)
                self.assertEqual(ws.records_log.read_bytes(), before_owned)

                # Person can clear the manual fence, and subsequent set stays open.
                R.set_fences(ws, "facts/F1", [], why="person opens F1")
                e2 = O.write(ws, "facts", "set", "F1", {"amount": "1002"}, why="open update")
                self.assertEqual(e2["fences"], [])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "facts/F1")), [])

    def test_cp1252_csv_headers_export_and_own_without_blanking(self):
        raw = "id,date,account,currency,Crédit,Montant (€)\n1,2026-01-15,Checking,EUR,150.00,150.00\n".encode("cp1252")
        self.table("bank_fr", raw)
        before_own = O.export(self.ws, "bank_fr").decode("utf-8")
        self.assertEqual(before_own, "id,date,account,currency,Crédit,Montant (€)\n1,2026-01-15,Checking,EUR,150.00,150.00\n")
        O.own(self.ws, "bank_fr", why="keep cp1252 table")
        after_own = O.export(self.ws, "bank_fr").decode("utf-8")
        self.assertEqual(after_own, before_own)
        O.write(self.ws, "bank_fr", "set", "1", {"Crédit": "175.00"}, why="adjusted credit")
        self.assertIn("1,2026-01-15,Checking,EUR,175.00,150.00\n", O.export(self.ws, "bank_fr").decode("utf-8"))

    def test_write_many_is_atomic_batch_with_rollback_on_io_error(self):
        self.table("facts", FORMATS["plain"])
        O.own(self.ws, "facts", why="master")
        entries = O.write_many(self.ws, [
            {"table": "facts", "action": "add", "key": "F3", "values": {"statement": "Third", "amount": "10"}, "why": "batch 1"},
            {"table": "facts", "action": "add", "key": "F4", "values": {"statement": "Fourth", "amount": "20"}, "why": "batch 2"},
        ])
        self.assertEqual([e["batch"]["count"] for e in entries], [2, 2])
        self.assertEqual([e["batch"]["index"] for e in entries], [0, 1])
        self.assertEqual(R.verify_log(self.ws), [])

        before_log = self.ws.records_log.read_bytes()
        real_write = os.write
        calls = {"n": 0}

        def partial_then_fail(fd, data):
            calls["n"] += 1
            if calls["n"] == 1:
                half = max(1, len(data) // 2)
                return real_write(fd, data[:half])
            raise OSError("simulated disk error mid-batch")

        with patch("collator.records.os.write", side_effect=partial_then_fail):
            with self.assertRaises(OSError):
                O.write_many(self.ws, [
                    {"table": "facts", "action": "add", "key": "F5", "values": {"statement": "Fifth", "amount": "30"}, "why": "b1"},
                    {"table": "facts", "action": "add", "key": "F6", "values": {"statement": "Sixth", "amount": "40"}, "why": "b2"},
                ])
        self.assertEqual(self.ws.records_log.read_bytes(), before_log)
        self.assertIsNone(store.get_record(self.ws, "facts/F5"))
        self.assertIsNone(store.get_record(self.ws, "facts/F6"))
        self.assertEqual(R.verify_log(self.ws), [])

    def test_owned_verifies_original_integrity_against_tampering(self):
        self.table("facts", FORMATS["plain"])
        sid = store.history_entries(self.ws, "table:facts")[-1]["source"]
        orig = next((self.ws.sources_dir / sid).glob("original*"))
        os.chmod(orig, 0o600)
        orig.write_bytes(FORMATS["plain"] + b"F9,Tampered,999,\n")
        for fn in (lambda: O.own(self.ws, "facts", why="tampered"),
                   lambda: O.current(self.ws, "facts"),
                   lambda: O.export(self.ws, "facts")):
            with self.assertRaises(CollatorError):
                fn()

    def test_retiring_owned_row_preserves_describes_and_source_fence(self):
        from collator import sources as S

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check29-{profile}", profile)
                fence = fence_for_index(ws.profile)
                files = self.base / f"check29-files-{profile}"
                files.mkdir()
                (files / "open.txt").write_text("Invented public record.\n", encoding="utf-8")
                (files / "secret.txt").write_text("Invented confidential record.\n", encoding="utf-8")
                S.add_paths(ws, [files / "open.txt"])
                secret_sid = S.add_paths(ws, [files / "secret.txt"], fences=[fence]).added[0]["id"]

                reg = files / "reg.csv"
                reg.write_text("id,file,note\nR0,open.txt,Open summary\nR1,secret.txt,Original confidential summary\n", encoding="utf-8")
                TB.add_table(ws, reg, name="reg", schema={"id": "id", "describes": "file"}, base=files, why="registry")
                O.own(ws, "reg", why="keep registry", base=files)
                O.write(ws, "reg", "add", "R2", {"file": "secret.txt", "note": "Added confidential summary"}, why="added row")
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "reg/R1")), [fence])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "reg/R2")), [fence])

                e1 = O.write(ws, "reg", "retire", "R1", why="retire original row")
                e2 = O.write(ws, "reg", "retire", "R2", why="retire added row")
                self.assertEqual((e1["describes"], e2["describes"]), (secret_sid, secret_sid))

                for rid in ("reg/R1", "reg/R2"):
                    rec = store.get_record(ws, rid)
                    self.assertTrue(rec["retired"])
                    self.assertEqual(rec["describes"], secret_sid)
                    self.assertEqual(R.fences_of(ws, rec), [fence])
                    con = store.connect(ws)
                    try:
                        fenced_flag, data = con.execute("select fenced, data from rows where id = ?", (rid,)).fetchone()
                    finally:
                        con.close()
                    self.assertEqual((fenced_flag, data), (1, None))

                store.rebuild(ws)
                for rid in ("reg/R1", "reg/R2"):
                    rec = store.get_record(ws, rid)
                    self.assertEqual(rec["describes"], secret_sid)
                    self.assertEqual(R.fences_of(ws, rec), [fence])

    def test_owned_edge_cases_malformed_batch_jsonl_csv_export_and_relative_base(self):
        self.table("facts", FORMATS["plain"])
        O.own(self.ws, "facts", why="master")
        with self.assertRaises(O.Refused):
            O.write_many(self.ws, [["not", "a", "dict"]])
        with self.assertRaises(O.Refused):
            O.write_many(self.ws, [{"table": "facts", "action": "set", "key": "F1", "values": ["bad"], "why": "x"}])

        jsonl = self.base / "notes_tbl.jsonl"
        jsonl.write_text('{"id": "1", "val": "alpha"}\n{"id": "2", "val": "beta, two"}\n', encoding="utf-8")
        TB.add_table(self.ws, jsonl, name="notes_tbl", why="jsonl rows")
        O.own(self.ws, "notes_tbl", why="own jsonl")
        self.assertEqual(O.export(self.ws, "notes_tbl", kind="csv"), b'id,val\n1,alpha\n2,"beta, two"\n')
        with self.assertRaises(O.OwnedError):
            O.export(self.ws, "notes_tbl", kind="xml")

        docs = self.base / "rel_docs"
        docs.mkdir()
        self.table("rel_tbl", FORMATS["plain"])
        old_cwd = os.getcwd()
        try:
            os.chdir(self.base)
            O.own(self.ws, "rel_tbl", why="relative base", base="rel_docs")
        finally:
            os.chdir(old_cwd)
        self.assertEqual(O.own_entry(self.ws, "rel_tbl")["base"], str(docs.resolve()))

    def test_compound_describes_fences_and_assistant_source_finder(self):
        from collator import sources as S

        ws = W.init(self.base / "desc-fences", "court-matter")
        W.set_fence_policy(ws.root, "mediation", ["export"])
        ws = W.open_workspace(ws.root)
        files = self.base / "desc-files"
        files.mkdir()
        (files / "public.txt").write_text("Public invented filing.\n", encoding="utf-8")
        (files / "secret.txt").write_text("Private invented clinic note.\n", encoding="utf-8")
        (files / "mediation.txt").write_text("Mediation invented draft.\n", encoding="utf-8")
        pub_sid = S.add_paths(ws, [files / "public.txt"]).added[0]["id"]
        S.add_paths(ws, [files / "secret.txt"], fences=["health"])
        S.add_paths(ws, [files / "mediation.txt"], fences=["mediation"])

        reg = files / "docs.csv"
        reg.write_text("id,file,note\nD1,public.txt,Open row\n", encoding="utf-8")
        TB.add_table(ws, reg, name="docs", schema={"id": "id", "describes": "file"}, base=files, why="registry")
        O.own(ws, "docs", why="keep docs", base=files)

        # Person writing compound describes collects secondary source fences.
        e_sec = O.write(ws, "docs", "add", "D2", {"file": "public.txt + secret.txt", "note": "paired"}, why="compound")
        self.assertEqual(e_sec["describes"], pub_sid)
        self.assertEqual(e_sec["fences"], ["health"])
        self.assertEqual(R.fences_of(ws, store.get_record(ws, "docs/D2")), ["health"])

        # Assistant writing compound describes collects export-only fences (mediation), while AI-fenced files
        # are excluded from SourceFinder so secret.txt and does_not_exist.txt behave identically (no oracle).
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            e_med = O.write(ws, "docs", "add", "D3", {"file": "public.txt + mediation.txt", "note": "med"}, why="med")
            self.assertEqual(e_med["describes"], pub_sid)
            self.assertEqual(e_med["fences"], ["mediation"])

            e_probe_sec = O.write(ws, "docs", "add", "D4", {"file": "secret.txt", "note": "probe"}, why="probe")
            e_probe_miss = O.write(ws, "docs", "add", "D5", {"file": "does_not_exist.txt", "note": "probe"}, why="probe")
            e_probe_comp = O.write(ws, "docs", "add", "D6", {"file": "public.txt + secret.txt", "note": "probe"}, why="probe")
            e_probe_cmiss = O.write(ws, "docs", "add", "D7", {"file": "public.txt + does_not_exist.txt", "note": "probe"}, why="probe")
            for entry in (e_probe_sec, e_probe_miss, e_probe_comp, e_probe_cmiss):
                self.assertIsNone(entry["describes"])
                self.assertEqual(entry["fences"], [])


if __name__ == "__main__":
    unittest.main()
