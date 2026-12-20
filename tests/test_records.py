import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import fields as F
from collator import owned as O
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W

from _helpers import PROFILES, TempCache, fence_for_index

ORDER = "ORDER\nThe hearing was moved to March 3, 2026.\nPage two lists the exhibits.\nLast line.\n"


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.order = self.base / "order.txt"
        self.order.write_text(ORDER, encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def ws(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        sid = S.add_paths(ws, [self.order]).added[0]["id"]
        return ws, sid

    def test_court_matter_records(self):
        ws, sid = self.ws("court-matter")
        ev = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"},
                      [("The hearing was moved to March 3, 2026.", f"{sid}#l2")], why="from the order")
        self.assertEqual((ev["id"], ev["status"]), ("rec-0001", "verified"))
        fig = R.create(ws, "figure", {"label": "Deposit", "value": "4,250", "unit": "USD"}, why="from the ledger", recalled=True)
        self.assertEqual(fig["status"], "recalled")
        said = R.create(ws, "statement_made", {"on": "2026-03-05", "to": "the court", "said": "The deposit was 4,250.", "about": fig["id"]},
                        why="what the motion said")
        self.assertEqual(said["status"], "unverified", "a type that takes quotes is unverified until it has one")
        dl = R.create(ws, "deadline", {"due": "2026-03-09", "what": "School form", "status": "Open"}, why="from the email")
        self.assertEqual(dl["fields"]["status"], "open")
        with self.assertRaises(F.FieldError):
            R.create(ws, "statement_made", {"on": "2026-03-05", "to": "x", "said": "y", "about": ev["id"]}, why="a link to the wrong type")
        with self.assertRaises(F.FieldError):
            R.create(ws, "event", {"what": "no date"}, why="missing a required field")
        with self.assertRaises(R.RecordError):
            R.create(ws, "event", {"date": "2026-03-03", "what": "x"}, why="  ")

    def test_research_archive_records(self):
        ws, sid = self.ws("research-archive")
        case = R.create(ws, "case", {"case_id": "C-17", "summary": "made up"}, why="first case")
        self.assertEqual(case["status"], "recorded", "a case takes no quotes")
        st = R.create(ws, "statement", {"case": case["id"], "said": "the exhibits", "recorded_on": "about 1985",
                                        "relative_to_identification": "before"},
                      [("Page two lists the exhibits.", f"{sid}#l3")], why="from the notes")
        self.assertEqual(st["status"], "verified")
        cv = R.create(ws, "coded_variable", {"case": case["id"], "variable": "interval", "value": "16"},
                      [("Page two lists the exhibits.", f"{sid}#l9")], why="test a wrong place")
        self.assertEqual(cv["status"], "unverified")
        self.assertEqual(cv["evidence"][0]["check"]["result"], "found-elsewhere")
        changed = R.recheck(ws, cv["id"], fix_places=True)
        self.assertEqual(changed, [(cv["id"], "unverified", "verified")])
        self.assertEqual(R.replay(ws)[cv["id"]]["evidence"][0]["at"], f"{sid}#l3")

    def test_every_change_is_kept(self):
        ws, sid = self.ws("court-matter")
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, why="first")
        R.update(ws, rec["id"], {"what": "Hearing moved to March 3"}, why="clearer")
        R.add_evidence(ws, rec["id"], "The hearing was moved to March 3, 2026.", f"{sid}#l2", why="the order")
        R.add_evidence(ws, rec["id"], "Last line.", f"{sid}#l4", why="a second quote")
        R.remove_evidence(ws, rec["id"], 2, why="not needed")
        R.flag(ws, rec["id"], "contested", True, why="the other side disputes it")
        now = R.replay(ws)[rec["id"]]
        self.assertEqual(now["status"], "contested")
        self.assertEqual(now["fields"]["what"], "Hearing moved to March 3")
        self.assertEqual(len(now["evidence"]), 1)
        R.flag(ws, rec["id"], "contested", False, why="settled")
        self.assertEqual(R.replay(ws)[rec["id"]]["status"], "verified")
        R.retire(ws, rec["id"], why="duplicate")
        self.assertEqual(R.replay(ws)[rec["id"]]["status"], "retired")
        with self.assertRaises(R.RecordError):
            R.update(ws, rec["id"], {"what": "x"}, why="a retired record cannot change")
        ops = [e["op"] for e in R.history(ws, rec["id"])]
        self.assertEqual(ops, ["create", "update", "add_evidence", "add_evidence", "remove_evidence", "flag", "flag", "retire"])
        self.assertTrue(all(e["why"] and e["by"] and e["at"] for e in R.history(ws, rec["id"])))
        self.assertEqual(R.verify_log(ws), [])

    def test_an_edited_log_shows(self):
        ws, sid = self.ws("research-archive")
        for n in range(3):
            R.create(ws, "case", {"case_id": f"C-{n}"}, why="made up")
        lines = ws.records_log.read_text(encoding="utf-8").splitlines()
        first = json.loads(lines[0])
        first["fields"]["case_id"] = "C-changed"
        lines[0] = json.dumps(first, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        ws.records_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        problems = R.verify_log(ws)
        self.assertEqual(len(problems), 1)
        self.assertIn("line 2", problems[0])

    def test_a_source_must_be_in_the_workspace(self):
        ws, sid = self.ws("court-matter")
        with self.assertRaises(W.WorkspaceError):
            R.create(ws, "event", {"date": "2026", "what": "x"}, [("words", "src-000000000000#l1")], why="unknown source")
        with self.assertRaises(R.RecordError):
            R.create(ws, "event", {"date": "2026", "what": "x"}, [("", f"{sid}#l1")], why="empty quote")

    def test_sec04_manual_path_and_describes_fences_preserved_on_replay_and_set_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard04-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict_fence = fence_for_index(ws.profile)
                files = self.base / f"guard04-files-{profile}"
                files.mkdir()
                secret_doc = files / "private-note.txt"
                secret_doc.write_text("Invented confidential line.\n", encoding="utf-8")
                secret_sid = S.add_paths(ws, [secret_doc], fences=[strict_fence]).added[0]["id"]

                # (A) Manual per-row fence survives replay of an older-format row set with fences=[].
                tasks = files / "tasks.csv"
                tasks.write_text("id,what,note\nT1,Private invented task,initial\n", encoding="utf-8")
                TB.add_table(ws, tasks, name="tasks", schema={"id": "id"}, why="tasks")
                O.own(ws, "tasks", why="own tasks")
                R.set_fences(ws, "tasks/T1", [ai_fence], why="person fences row")
                old_rec = store.get_record(ws, "tasks/T1")
                legacy_set = {
                    "op": "row", "record": "tasks/T1", "table": "tasks", "key": "T1", "action": "set",
                    "row": {"id": "T1", "what": "Private invented task", "note": "touched"},
                    "changed": ["note"], "evidence": [], "fences": [], "describes": None, "references": [],
                    "why": "legacy row edit", "by": "person", "at": W.now_utc(), "seq": 99,
                }
                rebuilt = store.owned_row_record(legacy_set, old_rec, old_rec.get("table_source"))
                self.assertEqual(rebuilt["fences"], [ai_fence])
                self.assertEqual(R.fences_of(ws, rebuilt), [ai_fence])
                mutated = dict(old_rec, fields=dict(old_rec["fields"]), fences=list(old_rec["fences"]),
                               manual_fences=list(old_rec["manual_fences"]), path_fences=list(old_rec["path_fences"]),
                               history=list(old_rec["history"]))
                R.apply_change(mutated, legacy_set)
                self.assertEqual(mutated["fences"], [ai_fence])

                # (B) Legacy row retire with describes=None still preserves describes-inherited fence.
                reg = files / "registry.csv"
                reg.write_text("id,file,title\nR1,private-note.txt,First\n", encoding="utf-8")
                TB.add_table(ws, reg, name="registry", schema={"id": "id", "describes": "file"}, base=files, why="reg")
                O.own(ws, "registry", why="own reg", base=files)
                O.write(ws, "registry", "add", "R2", {"file": "private-note.txt", "title": "Secret added"}, why="add R2")
                r2_before = store.get_record(ws, "registry/R2")
                self.assertEqual(r2_before["describes"], secret_sid)
                legacy_retire = {
                    "op": "row", "record": "registry/R2", "table": "registry", "key": "R2", "action": "retire",
                    "row": {"id": "R2", "file": "private-note.txt", "title": "Secret added"},
                    "changed": [], "evidence": [], "fences": [], "describes": None, "references": [],
                    "why": "legacy retire", "by": "person", "at": W.now_utc(), "seq": 100,
                }
                retired_rec = store.owned_row_record(legacy_retire, r2_before, r2_before.get("table_source"))
                self.assertEqual(retired_rec["describes"], secret_sid)
                self.assertEqual(R.fences_of(ws, retired_rec), [strict_fence])
                self.assertTrue(R.kept_out(ws, retired_rec, "index"))

                # (C) Clearing manual fences on a path-fenced row never erases its path-rule fence.
                deadlines = files / "deadlines.csv"
                deadlines.write_text("id,what,source_doc\nD2,Private intake,minor/intake.pdf\n", encoding="utf-8")
                TB.add_table(ws, deadlines, name="deadlines",
                             schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                                     "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]},
                             why="deadlines")
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "deadlines/D2")), [ai_fence])
                R.set_fences(ws, "deadlines/D2", [strict_fence], why="tighten manually")
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "deadlines/D2")), sorted([ai_fence, strict_fence]))
                R.set_fences(ws, "deadlines/D2", [], why="clear manual fence only")
                after = store.get_record(ws, "deadlines/D2")
                self.assertEqual(after["fences"], [ai_fence])
                self.assertEqual(R.fences_of(ws, after), [ai_fence])
                self.assertTrue(R.kept_out(ws, after, "ai"))
                with self.assertRaisesRegex(R.RecordError, "Nothing would change"):
                    R.set_fences(ws, "deadlines/D2", [], why="already cleared")
                store.rebuild(ws)
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "deadlines/D2")), [ai_fence])

    def test_sec05_assistant_mode_record_mutations_and_oracles_blocked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard05-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict_fence = fence_for_index(ws.profile)
                files = self.base / f"guard05-files-{profile}"
                files.mkdir()
                open_doc = files / "open.txt"
                open_doc.write_text("The hearing was moved to March 3, 2026.\nSecond open line.\n", encoding="utf-8")
                kid_doc = files / "kid-notes.txt"
                kid_doc.write_text("Invented child observation line one.\n", encoding="utf-8")
                counsel_doc = files / "counsel-memo.txt"
                counsel_doc.write_text("Counsel advised settling before the invented hearing.\n", encoding="utf-8")

                open_sid = S.add_paths(ws, [open_doc]).added[0]["id"]
                kid_sid = S.add_paths(ws, [kid_doc], fences=[ai_fence]).added[0]["id"]
                counsel_sid = S.add_paths(ws, [counsel_doc], fences=[strict_fence]).added[0]["id"]

                if profile == "court-matter":
                    rtype, main_field = "event", "what"
                    mk = lambda val: {"date": "2026-03-03", "what": val}
                else:
                    rtype, main_field = "statement", "said"
                    mk = lambda val: {"recorded_on": "2026-03-03", "said": val}

                kid_rec = R.create(ws, rtype, mk("SecretFieldValue"),
                                   [("Invented child observation line one.", f"{kid_sid}#l1")], why="fenced source")["id"]
                priv_rec = R.create(ws, rtype, mk("ManualSecretValue"), recalled=True, fences=[ai_fence], why="manual fence")["id"]
                open_rec = R.create(ws, rtype, mk("Open hearing"),
                                    [("The hearing was moved to March 3, 2026.", f"{open_sid}#l2")], why="wrong line")["id"]

                log_before = ws.records_log.read_bytes()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    # remove_evidence cannot lift source-inherited fence; error matches nonexistent record.
                    with self.assertRaises(R.RecordError) as cm_unq_f:
                        R.remove_evidence(ws, kid_rec, 1, why="bypass")
                    with self.assertRaises(R.RecordError) as cm_unq_m:
                        R.remove_evidence(ws, "rec-9999", 1, why="bypass")
                    self.assertEqual(str(cm_unq_f.exception).replace(kid_rec, "RID"),
                                     str(cm_unq_m.exception).replace("rec-9999", "RID"))

                    # update cannot mutate or probe exact field values via "Nothing would change."
                    with self.assertRaises(R.RecordError) as cm_u_exact:
                        R.update(ws, kid_rec, {main_field: "SecretFieldValue"}, why="probe")
                    with self.assertRaises(R.RecordError) as cm_u_wrong:
                        R.update(ws, kid_rec, {main_field: "WrongGuess"}, why="probe")
                    with self.assertRaises(R.RecordError) as cm_u_miss:
                        R.update(ws, "rec-9999", {main_field: "WrongGuess"}, why="probe")
                    self.assertEqual(str(cm_u_exact.exception), str(cm_u_wrong.exception))
                    self.assertEqual(str(cm_u_exact.exception).replace(kid_rec, "RID"),
                                     str(cm_u_miss.exception).replace("rec-9999", "RID"))

                    # add_evidence, flag, retire, recheck(rid) all refuse uniformly.
                    for fn in (
                        lambda rid: R.add_evidence(ws, rid, "The hearing was moved", f"{open_sid}#l1", why="probe"),
                        lambda rid: R.flag(ws, rid, "contested", False, why="probe"),
                        lambda rid: R.flag(ws, rid, "contested", True, why="probe"),
                        lambda rid: R.retire(ws, rid, why="probe"),
                        lambda rid: R.recheck(ws, rid),
                    ):
                        with self.assertRaises(R.RecordError) as cm_f:
                            fn(kid_rec)
                        with self.assertRaises(R.RecordError) as cm_m:
                            fn("rec-9999")
                        self.assertEqual(str(cm_f.exception).replace(kid_rec, "RID"),
                                         str(cm_m.exception).replace("rec-9999", "RID"))

                    # _evidence rejects AI-fenced sources uniformly without calling quote_check or leaking filename/line.
                    with patch.object(R.quote_check, "check", side_effect=AssertionError("quote_check ran on fenced source")):
                        with self.assertRaises(R.RecordError) as cm_q_true:
                            R.create(ws, rtype, mk("Probe true"),
                                     [("Counsel advised settling before the invented hearing.", f"{counsel_sid}#l2")], why="probe")
                        with self.assertRaises(R.RecordError) as cm_q_false:
                            R.create(ws, rtype, mk("Probe false"), [("Unrelated words.", f"{counsel_sid}#l2")], why="probe")
                        with self.assertRaises(R.RecordError) as cm_q_miss:
                            R.create(ws, rtype, mk("Probe miss"), [("Unrelated words.", "src-000000000000#l2")], why="probe")
                    self.assertEqual(str(cm_q_true.exception), str(cm_q_false.exception))
                    self.assertEqual(str(cm_q_true.exception), str(cm_q_miss.exception))
                    self.assertNotIn("counsel-memo.txt", str(cm_q_true.exception))

                    # set_fences refuses any non-empty update on live AI-fenced records uniformly with missing ones
                    # (blocking existence, exact-label, and superset probing, and never returning fenced fields/evidence).
                    with self.assertRaises(R.RecordError) as cm_f_miss:
                        R.set_fences(ws, "rec-9999", ["notes"], why="probe miss")
                    for target_rid in (priv_rec, kid_rec):
                        for probe_fences in ([ai_fence], [strict_fence], ["notes"], [ai_fence, "notes"], [ai_fence, strict_fence]):
                            with self.assertRaises(R.RecordError) as cm_f_probe:
                                R.set_fences(ws, target_rid, probe_fences, why="probe")
                            self.assertEqual(str(cm_f_probe.exception).replace(target_rid, "RID"),
                                             str(cm_f_miss.exception).replace("rec-9999", "RID"))
                            self.assertNotIn(ai_fence, str(cm_f_probe.exception))
                            self.assertNotIn(strict_fence, str(cm_f_probe.exception))
                    # Empty fences (lifting) is refused identically regardless of target existence.
                    with self.assertRaises(R.RecordError) as cm_f_empty:
                        R.set_fences(ws, priv_rec, [], why="probe empty")
                    with self.assertRaises(R.RecordError) as cm_f_empty_miss:
                        R.set_fences(ws, "rec-9999", [], why="probe empty miss")
                    self.assertEqual(str(cm_f_empty.exception), str(cm_f_empty_miss.exception))
                    self.assertIn("An assistant cannot lift a fence", str(cm_f_empty.exception))

                    self.assertEqual(ws.records_log.read_bytes(), log_before, "none of the refused probes wrote to the log")

                    # Bulk recheck skips AI-fenced records and still rechecks open records.
                    changed = R.recheck(ws, fix_places=True)
                    self.assertEqual([rid for rid, _, _ in changed], [open_rec])
                    self.assertEqual(R.replay(ws)[open_rec]["status"], "verified")
                    # Open record mutations (including adding a fence to an open record) still succeed for assistants.
                    R.update(ws, open_rec, {main_field: "Open hearing updated"}, why="open edit")
                    self.assertEqual(R.replay(ws)[open_rec]["fields"][main_field], "Open hearing updated")
                    fenced_open = R.set_fences(ws, open_rec, ["notes"], why="mark open note")
                    self.assertEqual(fenced_open["fences"], ["notes"])
                    R.set_fences(ws, open_rec, ["notes", ai_fence], why="tighten open record")
                    # Once AI-fenced, further set_fences refuses uniformly.
                    with self.assertRaises(R.RecordError) as cm_now_fenced:
                        R.set_fences(ws, open_rec, ["notes", ai_fence, strict_fence], why="probe after close")
                    self.assertEqual(str(cm_now_fenced.exception).replace(open_rec, "RID"),
                                     str(cm_f_miss.exception).replace("rec-9999", "RID"))

                # Fenced records remained completely untouched.
                self.assertTrue(R.kept_out(ws, store.get_record(ws, kid_rec), "ai"))
                self.assertEqual(len(store.get_record(ws, kid_rec)["evidence"]), 1)

    def test_sec20_confirm_quotes_assistant_retired_and_atomic_batch(self):
        ws, sid = self.ws("court-matter")
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Two unverified"},
                       [("Not present alpha.", f"{sid}#l1"), ("Not present beta.", f"{sid}#l2")], why="two unverified")
        retired = R.create(ws, "event", {"date": "2026-03-04", "what": "Retired item"},
                           [("Not present gamma.", f"{sid}#l1")], why="retired item")
        R.retire(ws, retired["id"], why="withdrawn")

        before = ws.records_log.read_bytes()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(R.RecordError, "Only the person can confirm"):
                R.confirm_quotes(ws, rec["id"], why="assistant self-confirm")
        self.assertEqual(ws.records_log.read_bytes(), before)

        with self.assertRaisesRegex(R.RecordError, "retired"):
            R.confirm_quotes(ws, retired["id"], why="cannot confirm retired")
        self.assertEqual(ws.records_log.read_bytes(), before)

        # Mid-write failure rolls back multi-quote confirmation atomically.
        real_write = os.write
        calls = {"n": 0}

        def partial_then_fail(fd, data):
            calls["n"] += 1
            if calls["n"] == 1:
                return real_write(fd, data[: max(1, len(data) // 2)])
            raise OSError("disk error mid confirm batch")

        with patch("collator.records.os.write", side_effect=partial_then_fail):
            with self.assertRaises(OSError):
                R.confirm_quotes(ws, rec["id"], why="atomic confirm")
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.assertEqual(R.verify_log(ws), [])

        # Confirming both quotes succeeds as one batch of 2.
        done = R.confirm_quotes(ws, rec["id"], why="person verified both")
        self.assertEqual(len(done), 2)
        confirm_entries = [e for e in R.read_log(ws) if e["op"] == "confirm_quote"]
        self.assertEqual(len(confirm_entries), 2)
        self.assertEqual([e["batch"]["count"] for e in confirm_entries], [2, 2])
        self.assertEqual([e["batch"]["index"] for e in confirm_entries], [0, 1])
        self.assertEqual(store.get_record(ws, rec["id"])["status"], "verified")
        self.assertEqual(R.verify_log(ws), [])

    def test_sec24_and_sec27_log_fences_withhold_rel_evidence_rules_deleted_rows_and_history(self):
        from collator import basis as B
        from collator import linkrules as LR
        from collator import tablerules as TR

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard27-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict_fence = fence_for_index(ws.profile)
                files = self.base / f"guard27-files-{profile}"
                files.mkdir()
                priv_doc = files / "priv.txt"
                priv_doc.write_text("Zebrafinch settlement number 777.\n", encoding="utf-8")
                priv_sid = S.add_paths(ws, [priv_doc], fences=[strict_fence]).added[0]["id"]

                if profile == "court-matter":
                    r1 = R.create(ws, "event", {"date": "2026-03-01", "what": "Open alpha"}, recalled=True, why="a")["id"]
                    r2 = R.create(ws, "event", {"date": "2026-03-02", "what": "Open beta"}, recalled=True, why="b")["id"]
                else:
                    r1 = R.create(ws, "statement", {"recorded_on": "2026-03-01", "said": "Open alpha"}, recalled=True, why="a")["id"]
                    r2 = R.create(ws, "statement", {"recorded_on": "2026-03-02", "said": "Open beta"}, recalled=True, why="b")["id"]

                # open-to-open relationship carrying fenced quote + subsequent unrelate
                rel = RL.relate(ws, "same_as", r1, r2, quotes=[("Zebrafinch settlement number 777.", f"{priv_sid}#l1")],
                                why="linked by priv7")
                RL.unrelate(ws, rel["id"], why="withdrawing Zebrafinch secret link")

                # incremental rule_run with added/removed touching a path-fenced row
                dl = files / "dl.csv"
                dl.write_text("id,what,source_doc\nD1,Open task,open/a.txt\nD2,Private task,minor/b.pdf\n", encoding="utf-8")
                TB.add_table(ws, dl, name="dl",
                             schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                                     "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]}, why="dl")
                with ws.writing():
                    R._append(ws, {"op": "rule_run", "record": "rule:inc_add", "added": [["about", "dl/D2", "label:t1"]],
                                   "removed": [], "total": 1, "why": "incremental add touching fenced row", "by": "p", "at": W.now_utc()})
                    R._append(ws, {"op": "rule_run", "record": "rule:inc_rem", "added": [],
                                   "removed": [["about", "dl/D2", "label:t1"]], "total": 0,
                                   "why": "incremental remove touching fenced row", "by": "p", "at": W.now_utc()})

                # rule entries referencing a fenced table via tables/patterns/columns/when
                school1 = files / "school_v1.csv"
                school1.write_text("id,what,pat\nS1,Zinnia row one,fever\nS2,Zinnia row two,nurse\n", encoding="utf-8")
                TB.add_table(ws, school1, name="school", schema={"id": "id"}, fences=[ai_fence], why="fenced school v1")
                LR.add_pattern_rule(ws, "by_tables", "about", regex="fever", target=r1, tables=["school"], why="rule via tables")
                LR.add_pattern_rule(ws, "by_patterns", "about", patterns="school:pat", why="rule via patterns")
                LR.add_pattern_rule(ws, "by_cols", "about", regex="fever", target=r1, columns=["school:what"], why="rule via columns")
                LR.add_pattern_rule(ws, "by_when", "about", regex="fever", target=r1, when=["school:what=x"], why="rule via when")

                # basis on school/S1 before S1 is deleted by re-import
                level = "party-statement" if profile == "court-matter" else "anecdote"
                B.set_rule(ws, ["school/S1"], level=level, why="Zinnia basis on deleted S1")
                school2 = files / "school_v2.csv"
                school2.write_text("id,what,pat\nS2,Zinnia row two,nurse\n", encoding="utf-8")
                TB.add_table(ws, school2, name="school", schema={"id": "id"}, fences=[ai_fence], why="fenced school v2")

                # historical fenced import + rules + table basis before unfenced re-import
                mytbl1 = files / "mytbl_v1.csv"
                mytbl1.write_text("id,what\nM1,Secret initial row\n", encoding="utf-8")
                t1 = TB.add_table(ws, mytbl1, name="mytbl", schema={"id": "id"}, fences=[ai_fence], why="secret initial import")
                TR.declare(ws, "mytbl", {"rules": [{"name": "req-what", "require": "what"}]}, why="secret rules v1")
                B.set_rule(ws, ["table:mytbl"], level=level, why="secret table basis v1")
                S.set_fences(ws, t1["source"], remove=[ai_fence], why="lift prior source before replacement")
                mytbl2 = files / "mytbl_v2.csv"
                mytbl2.write_text("id,what\nM2,Open later row\n", encoding="utf-8")
                TB.add_table(ws, mytbl2, name="mytbl", schema={"id": "id"}, why="open later import")
                S.set_fences(ws, t1["source"], add=[ai_fence], why="keep earlier table source fenced")

                entries = R.read_log(ws)
                by_why = {e["why"]: e for e in entries}
                with R.LogFences(ws, entries) as lf:
                    self.assertIn(strict_fence, lf.of_item(rel["id"]))
                    for must_hide in (
                        "withdrawing Zebrafinch secret link",
                        "incremental add touching fenced row",
                        "incremental remove touching fenced row",
                        "rule via tables",
                        "rule via patterns",
                        "rule via columns",
                        "rule via when",
                        "Zinnia basis on deleted S1",
                        "secret initial import",
                        "secret rules v1",
                        "secret table basis v1",
                    ):
                        self.assertTrue(lf.kept_out(by_why[must_hide]), f"must withhold: {must_hide}")
                    self.assertFalse(lf.kept_out(by_why["open later import"]), "unfenced re-import stays visible")

    def test_sec35_replay_sync_batch_order_and_malformed_log(self):
        ws, sid = self.ws("court-matter")
        rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Unverified quote"},
                       [("Not in order", f"{sid}#l1")], why="create")
        R.confirm_quotes(ws, rec["id"], why="confirmed")
        tbl = self.base / "t13.csv"
        tbl.write_text("id,what\nA1,First row\nA2,Second row\n", encoding="utf-8")
        TB.add_table(ws, tbl, name="t13", schema={"id": "id"}, why="table")
        O.own(ws, "t13", why="own table")
        O.write(ws, "t13", "set", "A1", {"what": "Updated row"}, why="set row")
        O.write(ws, "t13", "add", "A3", {"what": "Added row"}, why="add row")
        R.set_fences(ws, "t13/A1", ["minor"], why="fence row")
        with ws.writing():
            R._append(ws, {"op": "lead_policy", "record": "leads:policy", "assistant_may_judge": False,
                           "why": "policy", "by": "p", "at": W.now_utc()})
            R._append(ws, {"op": "document_edition", "record": "edition:ed-1", "why": "edition", "by": "p", "at": W.now_utc()})
        self.assertEqual(R.replay(ws, R.read_log(ws)), R.replay(ws))

        # Reversed batch must be rejected by _batch_problems, verify_log, and read_log.
        ws_bad = W.init(self.base / "guard35-batch", "court-matter")
        e1 = {"op": "create", "record": "rec-0002", "seq": 2, "prev": "", "batch": {"start": 1, "count": 2, "index": 1}}
        e2 = {"op": "create", "record": "rec-0001", "seq": 1, "prev": "", "batch": {"start": 1, "count": 2, "index": 0}}
        ws_bad.records_log.write_text(json.dumps(e1) + "\n" + json.dumps(e2) + "\n", encoding="utf-8")
        self.assertTrue(R._batch_problems([(1, e1), (2, e2)]))
        self.assertTrue(R.verify_log(ws_bad))
        with self.assertRaises(R.RecordError):
            R.read_log(ws_bad)

        # Non-dict JSON line does not crash verify_log and is rejected by read_log and store.sync.
        ws_null = W.init(self.base / "guard35-null", "court-matter")
        ws_null.records_log.write_text("null\n", encoding="utf-8")
        self.assertTrue(R.verify_log(ws_null))
        with self.assertRaises(R.RecordError):
            R.read_log(ws_null)
        with self.assertRaises(R.RecordError):
            store.sync(ws_null)

        # Boolean seq (True == 1 in Python) is rejected by verify_log, read_log, and store.sync.
        ws_bool = W.init(self.base / "guard35-bool", "court-matter")
        ws_bool.records_log.write_text('{"op":"create","prev":"","seq":true}\n', encoding="utf-8")
        self.assertTrue(R.verify_log(ws_bool))
        with self.assertRaises(R.RecordError):
            R.read_log(ws_bool)
        with self.assertRaises(R.RecordError):
            store.sync(ws_bool)

    def test_fences_of_propagates_retroactive_derived_input_fences_with_cycle_guard(self):
        from collator import derived as D

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"derived-fences-{profile}", profile)
                strict = fence_for_index(ws.profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                base_rec = R.create(ws, "figure", {"label": "Annual base", "value": "50000", "unit": "USD"}, why="invented base figure")
                D.add(ws, "double_income", f"[{base_rec['id']}] * 2", "Double income", unit="USD", why="invented calc")
                D.add(ws, "quad_income", "double_income * 2", "Quad income", unit="USD", why="invented chain")
                # Also test source place and table row retroactive fencing.
                rate_file = self.base / f"rate-{profile}.txt"
                rate_file.write_text("Rate factor: 0.25\n", encoding="utf-8")
                rate_sid = S.add_paths(ws, [rate_file]).added[0]["id"]
                D.add(ws, "scaled_rate", f"0.25 [{rate_sid}#l1] * 100", "Scaled rate", why="invented rate")
                ledger_file = self.base / f"ledger-{profile}.csv"
                ledger_file.write_text("id,category,amount\nR1,open,100\nR2,private,250\n", encoding="utf-8")
                TB.add_table(ws, ledger_file, name="ledger", why="invented ledger")
                D.add(ws, "private_sum", "sum(ledger.amount, category=private)", "Private sum", why="invented sum")
                D.add(ws, "open_sum", "sum(ledger.amount, category=open)", "Open sum", why="invented open sum")

                # Initially unfenced.
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/double_income")), [])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/quad_income")), [])

                # Retroactively fence base_rec, rate_sid, and ledger/R2.
                R.set_fences(ws, base_rec["id"], [strict], why="retroactively restrict base")
                S.set_fences(ws, rate_sid, add=[ai_fence], why="retroactively fence rate source")
                R.set_fences(ws, "ledger/R2", [ai_fence], why="retroactively fence private row")

                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/double_income")), [strict])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/quad_income")), [strict])
                self.assertTrue(R.kept_out(ws, store.get_record(ws, "derived/double_income"), "ai"))
                self.assertTrue(R.kept_out(ws, store.get_record(ws, "derived/quad_income"), "index"))
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/scaled_rate")), [ai_fence])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/private_sum")), [ai_fence])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/open_sum")), [])

                # Cycle guard: crafted cyclic expressions terminate cleanly and preserve fences.
                cyc_a = {"id": "derived/cyc_a", "type": "derived", "fields": {"expression": "cyc_b + 1"},
                         "evidence": [], "fences": [ai_fence], "retired": False}
                cyc_b = {"id": "derived/cyc_b", "type": "derived", "fields": {"expression": "cyc_a + 1"},
                         "evidence": [], "fences": [], "retired": False}
                with ws.writing():
                    R._append(ws, {"op": "create", "record": "derived/cyc_a", "type": "derived",
                                   "fields": cyc_a["fields"], "evidence": [], "flags": {}, "fences": [ai_fence],
                                   "why": "cycle test a", "by": "tester", "at": W.now_utc()})
                    R._append(ws, {"op": "create", "record": "derived/cyc_b", "type": "derived",
                                   "fields": cyc_b["fields"], "evidence": [], "flags": {},
                                   "why": "cycle test b", "by": "tester", "at": W.now_utc()})
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/cyc_b")), [ai_fence])
                self.assertEqual(R.fences_of(ws, store.get_record(ws, "derived/cyc_a")), [ai_fence])


if __name__ == "__main__":
    unittest.main()
