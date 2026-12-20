"""The store: kept current change by change, equal to a replay of the log, rebuilt when the log was
edited, holding nothing fenced, and fast. Under both profiles, on made-up files."""
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import index as I
from collator import linkrules
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W

from _helpers import PROFILES, TempCache, fence_for_index


def make(profile):
    if profile == "court-matter":
        return "event", lambda what, when: {"date": when, "what": what}
    return "statement", lambda what, when: {"said": what, "recorded_on": when}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "clinic-zebrafinch.txt").write_text("The clinic visit was quixotic on March 9, 2026.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_the_store_equals_a_replay_of_the_log(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"eq-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype, values = make(profile)
                a = R.create(ws, rtype, values("Hearing moved", "2026-03-03"), [("The hearing was moved", order)], why="t")
                b = R.create(ws, rtype, values("Hearing on the motion", "2026-04-01"), recalled=True, why="t")
                R.add_evidence(ws, b["id"], "moved to March 3", order, why="t")
                R.flag(ws, a["id"], "contested", True, why="t")
                R.retire(ws, b["id"], why="t")
                from_store = R.replay(ws)
                from_log = R.replay(ws, R.read_log(ws))
                self.assertEqual(from_store, from_log)
                self.assertEqual([e["op"] for e in R.history(ws, b["id"])], ["create", "add_evidence", "retire"])

    def test_kept_current_without_a_rebuild(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"inc-{profile}", profile)
                S.add_paths(ws, [self.base / "order.txt"])
                self.assertTrue(I.search(ws, "hearing")[0])
                self.assertFalse(store.sync(ws), "nothing changed: nothing to do")
                later = self.base / f"later-{profile}.txt"
                later.write_text("Pickup moves to Friday.\n", encoding="utf-8")
                S.add_paths(ws, [later])
                rtype, values = make(profile)
                R.create(ws, rtype, values("Pickup moved", "2026-03-06"), recalled=True, why="t")
                self.assertFalse(store.sync(ws), "a new source and a new record are taken in place")
                self.assertTrue(I.search(ws, "pickup")[0])
                self.assertEqual(len(I.search_records(ws, "pickup")), 1)

    def test_an_edited_log_is_refused_not_replayed(self):
        ws = W.init(self.base / "edit", "court-matter")
        R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, recalled=True, why="t")
        R.create(ws, "event", {"date": "2026-03-04", "what": "Second entry"}, recalled=True, why="t")
        store.sync(ws)
        lines = ws.records_log.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["fields"]["what"] = "Hearing cancelled"
        lines[0] = json.dumps(first, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        ws.records_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(R.RecordError):
            R.create(ws, "event", {"date": "2026-03-05", "what": "Third entry"}, recalled=True, why="t")
        self.assertTrue(R.verify_log(ws), "the log check reports the edit")

    def test_a_same_length_earlier_edit_cannot_leave_the_live_store_stale(self):
        ws = W.init(self.base / "edit-same-length", "court-matter")
        R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, recalled=True, why="t")
        R.create(ws, "event", {"date": "2026-03-04", "what": "Second entry"}, recalled=True, why="t")
        store.sync(ws)
        lines = ws.records_log.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["fields"]["what"] = "Hearing ended"
        self.assertEqual(len(first["fields"]["what"]), len("Hearing moved"))
        lines[0] = json.dumps(first, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        edited = ("\n".join(lines) + "\n").encode()
        ws.records_log.write_bytes(edited)
        with self.assertRaises(R.RecordError):
            linkrules.add_search_rule(ws, "checkup", "Checkup", "words", False, why="checkup")
        self.assertEqual(ws.records_log.read_bytes(), edited, "a public writer cannot append to the broken chain")
        with self.assertRaises(R.RecordError):
            R.replay(ws)
        self.assertTrue(R.verify_log(ws))

    def test_nothing_fenced_is_kept_in_the_store(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"fence-{profile}", profile)
                health = fence_for_index(ws.profile)
                S.add_paths(ws, [self.base / "order.txt"])
                clinic = S.add_paths(ws, [self.base / "clinic-zebrafinch.txt"], fences=[health]).added[0]["id"]
                rtype, values = make(profile)
                R.create(ws, rtype, values("Visit noted as marmalade", "2026-03-09"), [("clinic visit was quixotic", clinic)], why="t")
                R.create(ws, rtype, values("Recalled visit, saffron", "2026-03-10"), recalled=True, fences=[health], why="t")
                self.assertTrue(I.search(ws, "hearing")[0])
                for suffix in ("", "-wal"):
                    f = ws.index_path.with_name(ws.index_path.name + suffix)
                    if f.exists():
                        data = f.read_bytes()
                        for word in (b"zebrafinch", b"quixotic", b"marmalade", b"saffron"):
                            self.assertNotIn(word, data, f"{word!r} must not be stored")
                recs = R.replay(ws)
                self.assertEqual(len(recs), 2, "fenced records are still read, from the log")
                self.assertTrue(all(r["status"] for r in recs.values()))

    def test_a_long_log_line_and_the_last_line(self):
        ws = W.init(self.base / "long", "court-matter")
        long_text = "word " * 30000  # a line longer than the window read from the end
        R.create(ws, "event", {"date": "2026-03-03", "what": long_text.strip()}, recalled=True, why="t")
        R.create(ws, "event", {"date": "2026-03-04", "what": "after"}, recalled=True, why="t")
        last = json.loads(R._last_line(ws.records_log))
        self.assertEqual(last["seq"], 2)
        self.assertEqual(R.verify_log(ws), [])

    def test_a_confirmation_is_specific_to_its_place(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"confirmation-place-{profile}", profile)
                path = self.base / f"confirmation-place-{profile}.txt"
                path.write_text("Repeated words here.\nRepeated words here.\nUnrelated line.\n", encoding="utf-8")
                sid = S.add_paths(ws, [path]).added[0]["id"]
                rtype, values = make(profile)
                rec = R.create(ws, rtype, values("Two citations", "2026-03-03"),
                               [("Repeated words here.", sid + "#l1"), ("Repeated words here.", sid + "#l3")], why="probe")
                self.assertEqual([ev["check"]["result"] for ev in rec["evidence"]], ["found", "found-elsewhere"])
                R.confirm_quotes(ws, rec["id"], index=2, why="checked only the second citation")
                rec = store.get_record(ws, rec["id"])
                self.assertEqual([bool(ev["check"].get("confirmed")) for ev in rec["evidence"]], [False, True])
                self.assertEqual(rec["status"], "verified", "one was found and only the other needed confirmation")
                store.rebuild(ws)
                rec = store.get_record(ws, rec["id"])
                self.assertEqual([bool(ev["check"].get("confirmed")) for ev in rec["evidence"]], [False, True])

    def test_confirmed_quote_survives_source_restriction_and_rebuild(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                source = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype, values = make(profile)
                quote = "The hearing was moved"
                rec = R.create(ws, rtype, values("Rescheduled", "2026-03-03"), [(quote, source)], why="Invented notice")
                reason = "Compared the invented page with the citation"
                R.confirm_quotes(ws, rec["id"], 1, by="Example reviewer", why=reason)
                S.set_fences(ws, source, add=[fence_for_index(ws.profile)], why="Restrict the original")
                before = ws.records_log.read_bytes()
                store.rebuild(ws)
                self.assertEqual(ws.records_log.read_bytes(), before)
                self.assertEqual(R.verify_log(ws), [])
                current = R.replay(ws)[rec["id"]]
                self.assertTrue(R.kept_out(ws, current, "index"))
                approval = current["evidence"][0]["check"]["confirmed"]
                self.assertEqual((approval["by"], approval["why"]), ("Example reviewer", reason))
                self.assertFalse(I.search(ws, "hearing")[0])
                for suffix in ("", "-wal"):
                    db = ws.index_path.with_name(ws.index_path.name + suffix)
                    if db.exists():
                        data = db.read_bytes()
                        for phrase in (quote, reason):
                            self.assertFalse(phrase.encode() in data, "Restricted citation text entered the search cache")

    def test_sec11_same_length_earlier_edit_followed_by_append_is_detected(self):
        ws = W.init(self.base / "guard11-tamper", "court-matter")
        R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, recalled=True, why="t")
        R.create(ws, "event", {"date": "2026-03-04", "what": "Second entry"}, recalled=True, why="t")
        store.sync(ws)

        # Edit line 1 with the exact same byte length AND append a valid line 3 chained off unchanged line 2.
        lines = ws.records_log.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["fields"]["what"] = "Hearing ended"
        self.assertEqual(len(first["fields"]["what"]), len("Hearing moved"))
        lines[0] = json.dumps(first, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        prev_hash = hashlib.sha256(lines[1].encode("utf-8")).hexdigest()
        line3 = json.dumps({
            "at": W.now_utc(), "by": "person", "evidence": [], "fields": {"date": "2026-03-05", "what": "Third entry"},
            "flags": {"recalled": True}, "op": "create", "prev": prev_hash, "record": "rec-0003", "seq": 3,
            "type": "event", "why": "appended after edit",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        tampered = ("\n".join([lines[0], lines[1], line3]) + "\n").encode("utf-8")
        ws.records_log.write_bytes(tampered)

        self.assertTrue(R.verify_log(ws))
        with self.assertRaises(R.RecordError):
            store.sync(ws)
        with self.assertRaises(R.RecordError):
            R.create(ws, "event", {"date": "2026-03-06", "what": "Fourth entry"}, recalled=True, why="must fail")
        self.assertEqual(ws.records_log.read_bytes(), tampered, "writer must not append onto a broken chain")

        # Also catch same-length edit when mtime_ns is restored back to the synced timestamp before writing.
        ws2 = W.init(self.base / "guard11-utime", "court-matter")
        R.create(ws2, "event", {"date": "2026-03-03", "what": "Hearing moved"}, recalled=True, why="t")
        R.create(ws2, "event", {"date": "2026-03-04", "what": "Second entry"}, recalled=True, why="t")
        store.sync(ws2)
        st = ws2.records_log.stat()
        lines2 = ws2.records_log.read_text(encoding="utf-8").splitlines()
        e0 = json.loads(lines2[0])
        e0["fields"]["what"] = "Hearing ended"
        lines2[0] = json.dumps(e0, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        edited2 = ("\n".join(lines2) + "\n").encode("utf-8")
        ws2.records_log.write_bytes(edited2)
        os.utime(ws2.records_log, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(R.RecordError):
            R.create(ws2, "event", {"date": "2026-03-05", "what": "Third"}, recalled=True, why="must fail")
        self.assertEqual(ws2.records_log.read_bytes(), edited2)

    def test_sec13_concurrent_drop_between_stale_and_begin_immediate_rebuilds_cleanly(self):
        ws = W.init(self.base / "guard13-race", "court-matter")
        sid = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "First"}, [("Unmatched quote", f"{sid}#l1")], why="t")
        R.confirm_quotes(ws, rec["id"], why="confirmed")
        store.sync(ws)

        # Append a second record directly to the log so lsize > loff before store.sync() runs.
        last = R._last_line(ws.records_log)
        last_entry = json.loads(last)
        extra = json.dumps({
            "at": W.now_utc(), "by": "person", "evidence": [], "fields": {"date": "2026-03-04", "what": "Second"},
            "flags": {"recalled": True}, "op": "create", "prev": hashlib.sha256(last).hexdigest(),
            "record": "rec-0002", "seq": last_entry["seq"] + 1, "type": "event", "why": "second",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        with open(ws.records_log, "ab") as f:
            f.write(extra.encode("utf-8"))

        # Simulate store.drop(ws) racing right after the outer _stale() returns False and before begin immediate.
        real_stale = store._stale
        dropped = {"done": False}

        def stale_then_drop(*args, **kwargs):
            res = real_stale(*args, **kwargs)
            if not res and not dropped["done"]:
                dropped["done"] = True
                store.drop(ws)
            return res

        with patch.object(store, "_stale", side_effect=stale_then_drop):
            rebuilt = store.sync(ws)
        self.assertTrue(rebuilt)
        self.assertTrue(dropped["done"])
        con = store.connect(ws)
        try:
            info = store._info(con)
        finally:
            con.close()
        self.assertEqual(info.get("schema"), store.SCHEMA)
        self.assertEqual(info.get("workspace"), ws.id)
        self.assertTrue(info.get("log_prefix_sha256"))
        self.assertEqual(sorted(R.replay(ws)), ["rec-0001", "rec-0002"])
        self.assertEqual(store.get_record(ws, "rec-0001")["status"], "verified")

    def test_sec24_index_fenced_rel_evidence_and_lead_judge_stay_out_of_store(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard24-{profile}", profile)
                strict = fence_for_index(ws.profile)
                priv_doc = self.base / f"priv-{profile}.txt"
                priv_doc.write_text("Zebrafinch settlement number 777.\n", encoding="utf-8")
                priv_sid = S.add_paths(ws, [priv_doc], fences=[strict]).added[0]["id"]
                rtype, values = make(profile)
                r1 = R.create(ws, rtype, values("Open one", "2026-03-01"), recalled=True, why="a")
                r2 = R.create(ws, rtype, values("Open two", "2026-03-02"), recalled=True, why="b")
                r_priv = R.create(ws, rtype, values("Private target", "2026-03-03"), recalled=True, fences=[strict], why="c")

                # (A) Open-to-open relationship carrying a quote from an index-fenced source.
                rel = RL.relate(ws, "same_as", r1["id"], r2["id"],
                                quotes=[("Zebrafinch settlement number 777.", f"{priv_sid}#l1")],
                                why="linked by priv7")
                # (B) lead_judge verdict touching an index-fenced record, plus subsequent rule_run.
                with ws.writing():
                    R._append(ws, {"op": "lead_judge", "record": "rule:leads-same_as",
                                   "verdicts": [{"link": ["same_as", r1["id"], r_priv["id"]], "verdict": "yes"}],
                                   "why": "ZebrafinchJudgedReason", "by": "person", "at": W.now_utc()})
                    R._append(ws, {"op": "rule_run", "record": "rule:leads-same_as", "lead": True,
                                   "matches": [["same_as", r1["id"], r_priv["id"]]],
                                   "why": "run with fenced judged link", "by": "person", "at": W.now_utc()})
                store.sync(ws)
                for suffix in ("", "-wal"):
                    db = ws.index_path.with_name(ws.index_path.name + suffix)
                    if db.exists():
                        raw = db.read_bytes()
                        for secret in (b"Zebrafinch", b"priv7", b"ZebrafinchJudgedReason"):
                            self.assertNotIn(secret, raw, f"{secret!r} leaked into {db.name}")

                # Full relationship is still reconstructed from the log when asked for.
                loaded = store.get_relationship(ws, rel["id"])
                self.assertEqual(loaded["evidence"][0]["quote"], "Zebrafinch settlement number 777.")
                con = store.connect(ws)
                try:
                    judged_row = con.execute(
                        "select verdict, data from judged where rule = 'rule:leads-same_as' and dst = ?",
                        (r_priv["id"],),
                    ).fetchone()
                finally:
                    con.close()
                self.assertEqual(judged_row, ("yes", None))

                # Unfencing the record and running the rule again recovers confirmation metadata from log_index.
                R.set_fences(ws, r_priv["id"], [], why="unfence for recovery test")
                with ws.writing():
                    R._append(ws, {"op": "rule_run", "record": "rule:leads-same_as", "lead": True,
                                   "matches": [["same_as", r1["id"], r_priv["id"]]],
                                   "why": "re-run after unfence", "by": "person", "at": W.now_utc()})
                store.sync(ws)
                con = store.connect(ws)
                try:
                    rel_data = con.execute(
                        "select data from rels where src = ? and dst = ? and id like 'rule:leads-same_as#%'",
                        (r1["id"], r_priv["id"]),
                    ).fetchone()
                finally:
                    con.close()
                self.assertIsNotNone(rel_data[0])
                self.assertEqual(json.loads(rel_data[0])["confirmed"]["why"], "ZebrafinchJudgedReason")

    def test_sec39_wal_checkpoint_clears_newly_fenced_record_while_idle_reader_open(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard39-{profile}", profile)
                strict = fence_for_index(ws.profile)
                rtype, values = make(profile)
                rec = R.create(ws, rtype, values("SaffronWalSecretWord", "2026-03-09"), recalled=True, why="open")
                store.sync(ws)
                reader = store.connect(ws)
                try:
                    self.assertEqual(reader.execute("select count(*) from rows").fetchone()[0], 1)
                    R.set_fences(ws, rec["id"], [strict], why="restrict while reader is open")
                    store.sync(ws)
                    for suffix in ("", "-wal"):
                        db = ws.index_path.with_name(ws.index_path.name + suffix)
                        if db.exists():
                            self.assertNotIn(
                                b"SaffronWalSecretWord", db.read_bytes(),
                                f"newly fenced plaintext persisted in {db.name} while an idle reader stayed open",
                            )
                finally:
                    reader.close()

    def test_retroactively_fenced_derived_inputs_purge_store_and_block_all_surfaces(self):
        import contextlib
        import io
        from collator import ask as A
        from collator import derived as D
        from collator import mcp
        from collator.cli import main

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"retro-derived-{profile}", profile)
                strict = fence_for_index(ws.profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                rec_strict = R.create(ws, "figure", {"label": "Saffron salary", "value": "81943", "unit": "USD"}, why="invented base A")
                rec_ai = R.create(ws, "figure", {"label": "Clover stipend", "value": "41257", "unit": "USD"}, why="invented base B")
                D.add(ws, "double_saffron", f"[{rec_strict['id']}] * 2", "Double saffron total", unit="USD", why="invented calc A")
                D.add(ws, "quad_saffron", "double_saffron * 2", "Quad saffron total", unit="USD", why="invented chain A")
                D.add(ws, "double_clover", f"[{rec_ai['id']}] * 2", "Double clover total", unit="USD", why="invented calc B")
                store.sync(ws)

                # Retroactively fence inputs: one index-fenced, one AI-only fenced.
                R.set_fences(ws, rec_strict["id"], [strict], why="retroactively restrict A")
                R.set_fences(ws, rec_ai["id"], [ai_fence], why="retroactively AI-fence B")
                store.sync(ws)

                for pass_name in ("after_sync", "after_rebuild"):
                    if pass_name == "after_rebuild":
                        store.rebuild(ws)
                    con = store.connect(ws)
                    try:
                        for did in ("derived/double_saffron", "derived/quad_saffron"):
                            row = con.execute("select fenced, data from rows where id = ?", (did,)).fetchone()
                            self.assertEqual(row, (1, None), (pass_name, did, row))
                            unit = con.execute("select ai_hidden, local_hidden from record_units where record_id = ?", (did,)).fetchone()
                            self.assertIsNone(unit, (pass_name, did, unit))
                        clover_unit = con.execute(
                            "select ai_hidden, local_hidden from record_units where record_id = ?",
                            ("derived/double_clover",),
                        ).fetchone()
                        self.assertEqual(clover_unit, (1, 1), (pass_name, clover_unit))
                    finally:
                        con.close()

                    # No index-fenced raw input value or computed total persists in SQLite or WAL.
                    for suffix in ("", "-wal"):
                        db = ws.index_path.with_name(ws.index_path.name + suffix)
                        if db.exists():
                            raw = db.read_bytes()
                            for secret in (b"81943", b"163886", b"327772", b"Double saffron total", b"Quad saffron total"):
                                self.assertNotIn(secret, raw, (pass_name, db.name, secret))

                # MCP, Ask, and CLI all withhold both retroactively fenced derived items under AI boundary.
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    for did in ("derived/double_saffron", "derived/quad_saffron", "derived/double_clover"):
                        with self.assertRaises(Exception):
                            mcp.call(ws, "record", {"id": did})
                    all_recs = mcp.call(ws, "records", {})
                    for secret in ("81943", "163886", "327772", "41257", "82514", "saffron", "clover"):
                        self.assertNotIn(secret, all_recs.lower())
                        self.assertNotIn(secret, mcp.call(ws, "lookup", {"query": secret}).lower())
                    self.assertEqual(A.gather(ws, "saffron clover 81943 163886 41257 82514"), [])
                    miss_buf = io.StringIO()
                    with contextlib.redirect_stdout(miss_buf), contextlib.redirect_stderr(miss_buf):
                        miss_code = main(["record", "show", "derived/nosuch", "-w", str(ws.root)])
                    self.assertEqual(miss_code, 2, miss_buf.getvalue())
                    for did in ("derived/double_saffron", "derived/double_clover"):
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                            code = main(["record", "show", did, "-w", str(ws.root)])
                        self.assertEqual(code, 2, buf.getvalue())
                        self.assertEqual(buf.getvalue().replace(did, "DID"), miss_buf.getvalue().replace("derived/nosuch", "DID"))
                        for secret in ("81943", "163886", "41257", "82514", "double saffron total", "double clover total"):
                            self.assertNotIn(secret, buf.getvalue().lower())
                    buf = io.StringIO()
                    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                        code = main(["records", "-w", str(ws.root)])
                    self.assertEqual(code, 0, buf.getvalue())
                    for secret in ("81943", "163886", "327772", "41257", "82514", "saffron", "clover"):
                        self.assertNotIn(secret, buf.getvalue().lower())

    def test_source_journal_handles_short_writes(self):
        ws = W.init(self.base / "journal-short-write", "research-archive")
        real_write = os.write

        def short_write(fd, data):
            return real_write(fd, data[:5])

        with patch.object(store.os, "write", side_effect=short_write):
            store.note_source(ws, "src-000000000000", "invented short write")
        lines = store.journal_path(ws).read_bytes().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"id": "src-000000000000", "why": "invented short write"})
        self.assertTrue(store.journal_path(ws).read_bytes().endswith(b"\n"))

    def test_an_index_made_before_row_fences_survived_a_new_import_is_made_again(self):
        ws = W.init(self.base / "older-index", "research-archive")
        strict = fence_for_index(ws.profile)
        table = self.base / "marbles.csv"
        for count in (3, 4):
            table.write_text(f"id,color,count\nA,red,{count}\nB,blue,5\n", encoding="utf-8")
            TB.add_table(ws, table, why="an export")
            if count == 3:
                R.set_fences(ws, "marbles/A", [strict], why="by hand")
        row = store.get_record(ws, "marbles/A")
        self.assertEqual((row["manual_fences"], row["fields"]["count"]), ([strict], "4"))

        def as_before(schema):
            con = store.connect(ws)
            try:
                con.execute("update rows set fenced = 0, data = ? where id = 'marbles/A'",
                            (json.dumps({**row, "fences": [], "manual_fences": []}),))
                con.execute("update meta set value = ? where key = 'schema'", (schema,))
                con.commit()
            finally:
                con.close()
            return store.get_record(ws, "marbles/A")["manual_fences"]

        self.assertEqual(as_before(store.SCHEMA), [], "an index of this format is taken at its word")
        self.assertEqual(as_before("16-derived-and-unknown-fences"), [strict])

    def test_torn_source_journal_rebuilds_from_source_metadata(self):
        for kind in ("malformed", "unterminated"):
            with self.subTest(kind=kind):
                ws = W.init(self.base / f"journal-recovery-{kind}", "research-archive")
                first = self.base / f"journal-first-{kind}.txt"
                first.write_text("The first invented source is already indexed.\n", encoding="utf-8")
                S.add_paths(ws, [first])
                self.assertTrue(I.search(ws, "already indexed")[0])
                second = self.base / f"journal-second-{kind}.txt"
                second.write_text("Quixotic pomegranate appears only in the recovered source.\n", encoding="utf-8")
                sid = S.add_paths(ws, [second]).added[0]["id"]
                journal = store.journal_path(ws)
                raw = journal.read_bytes()
                if kind == "malformed":
                    lines = raw.splitlines(keepends=True)
                    lines[-1] = b'{"id":\n'
                    journal.write_bytes(b"".join(lines))
                else:
                    journal.write_bytes(raw[:-1])

                self.assertTrue(store.sync(ws), "a bad new journal line forces recovery")
                self.assertTrue(I.search(ws, "Quixotic pomegranate")[0])
                self.assertIn(sid, {m["id"] for m in store.list_metas(ws)})
                info_offset = None
                con = store.connect(ws)
                try:
                    info_offset = int(store._info(con)["journal_offset"])
                finally:
                    con.close()
                repaired = journal.read_bytes()
                self.assertEqual(info_offset, len(repaired))
                self.assertFalse(store.sync(ws), "the repaired journal needs no further rebuild")
                for line in repaired.splitlines():
                    self.assertTrue(json.loads(line)["id"])


class SpeedTests(unittest.TestCase):
    """Collator's speed targets, on a made-up workspace big enough to show a slow path. The targets
    for the real size are measured on a large private workspace; these bounds are looser, for any Mac."""

    def test_search_and_changes_stay_fast(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            base = Path(tmp)
            inbox = base / "inbox"
            inbox.mkdir()
            for i in range(600):
                (inbox / f"note-{i:04d}.txt").write_text(f"Note {i}: the deposit of {1000 + i} was paid on day {i % 28 + 1}.\n",
                                                         encoding="utf-8")
            ws = W.init(base / "ws", "court-matter")
            S.add_paths(ws, [inbox])
            for i in range(300):
                R.create(ws, "event", {"date": f"2026-03-{i % 28 + 1:02d}", "what": f"Payment {i} made"}, recalled=True, why="t")
            I.search(ws, "deposit")  # the store is current
            t = time.perf_counter()
            for _ in range(20):
                I.search(ws, "deposit paid", any_words=True)
            per_search = (time.perf_counter() - t) / 20
            t = time.perf_counter()
            for i in range(20):
                R.create(ws, "event", {"date": "2026-04-01", "what": f"Later payment {i}"}, recalled=True, why="t")
            per_change = (time.perf_counter() - t) / 20
            t = time.perf_counter()
            for _ in range(20):
                I.search_records(ws, "payment", any_words=True)
            per_record_search = (time.perf_counter() - t) / 20
            self.assertLess(per_search, 0.1, f"a search took {per_search:.3f} s")
            self.assertLess(per_record_search, 0.1, f"a record search took {per_record_search:.3f} s")
            self.assertLess(per_change, 0.05, f"a change took {per_change:.3f} s")


if __name__ == "__main__":
    unittest.main()
