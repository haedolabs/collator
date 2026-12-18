"""Checked proposals: no live effect until the person accepts, under both profiles. Invented records only."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError
from collator import proposals as P
from collator import needs as N
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

OPEN = "The hearing was moved to March 3, 2026.\n"
SECRET = "A private canary sentence is here.\n"


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fixture(self, profile):
        ws = W.init(self.base / f"ws-{profile}-{len(list(self.base.glob('ws-*')))}", profile)
        (self.base / "open.txt").write_text(OPEN, encoding="utf-8")
        (self.base / "secret.txt").write_text(SECRET, encoding="utf-8")
        self.open = S.add_paths(ws, [self.base / "open.txt"]).added[0]["id"]
        fence = "minor" if profile == "court-matter" else "identifying"
        self.secret = S.add_paths(ws, [self.base / "secret.txt"], fences=[fence]).added[0]["id"]
        return ws

    @staticmethod
    def spec(profile, suffix=""):
        if profile == "court-matter":
            return "event", {"date": "2026-03-03", "what": "Hearing moved" + suffix}
        return "statement", {"recorded_on": "2026-03-03", "said": "Hearing moved" + suffix}

    def record_payload(self, profile, suffix=""):
        rtype, fields = self.spec(profile, suffix)
        return {"type": rtype, "fields": fields,
                "quotes": [{"quote": OPEN.strip(), "at": f"{self.open}#l1"}]}

    def test_record_proposal_has_no_effect_until_accepted_and_stays_chained(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                prop = P.propose(ws, "record", self.record_payload(profile), why="invented research suggestion",
                                 run={"agent": "made-up", "model": "none", "run_id": "run-1"})
                self.assertEqual(prop["state"], "pending")
                self.assertEqual(R.replay(ws), {})
                accepted = P.accept(ws, prop["id"], why="checked the source")
                rid, = accepted["effects"]
                rec = R.replay(ws)[rid]
                self.assertEqual(rec["status"], "verified")
                self.assertEqual(P._one(ws, prop["id"])[0]["state"], "accepted")
                self.assertEqual(R.verify_log(ws), [])
                self.assertEqual(R.replay(ws, R.read_log(ws)), R.replay(ws))
                with self.assertRaisesRegex(P.ProposalError, "accepted"):
                    P.accept(ws, prop["id"], why="try a second effect")
                self.assertEqual(len(R.replay(ws)), 1)

    def test_a_failed_effect_decision_write_rolls_back_the_whole_group(self):
        ws = self.fixture("court-matter")
        prop = P.propose(ws, "record", self.record_payload("court-matter"), why="suggestion")
        original = ws.records_log.read_bytes()
        effects = []
        R.create(ws, *self.spec("court-matter"), why="effect", _deferred=effects)
        decision = P._decision(ws, prop["id"], "accepted", "accept", "tester")
        calls = {"count": 0}
        def failing_write(fd, data):
            calls["count"] += 1
            if calls["count"] == 1:
                return 1
            raise OSError("invented disk full")
        with patch("collator.records.os.write", side_effect=failing_write):
            with self.assertRaisesRegex(OSError, "invented disk full"):
                R._append_batch(ws, [*effects, decision])
        self.assertEqual(ws.records_log.read_bytes(), original)
        self.assertEqual(P._one(ws, prop["id"])[0]["state"], "pending")
        self.assertEqual(R.replay(ws), {})

    def test_a_process_crash_between_batch_lines_applies_nothing_and_cannot_duplicate(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        program = r'''
import os
import sys
from collator import proposals as P, records as R, workspace as W
ws = W.open_workspace(sys.argv[1])
effects = []
R.create(ws, "statement", {"recorded_on": "2026-03-03", "said": "Hearing moved"},
         quotes=[("The hearing was moved to March 3, 2026.", sys.argv[3] + "#l1")],
         why="invented crash effect", _deferred=effects)
decision = P._decision(ws, sys.argv[2], "accepted", "accept", "tester")
real_write = R.os.write
def crash_after_effect(fd, data):
    real_write(fd, data[:data.find(b"\n") + 1])
    os._exit(0)
R.os.write = crash_after_effect
R._append_batch(ws, [*effects, decision])
'''
        crashed = subprocess.run([sys.executable, "-c", program, str(ws.root), prop["id"], self.open],
                                 capture_output=True, text=True)
        self.assertEqual(crashed.returncode, 0, crashed.stderr)
        torn = ws.records_log.read_bytes()
        self.assertIn(b'"batch"', torn)
        self.assertNotIn(b'"op":"proposal_decision"', torn)
        self.assertTrue(any("incomplete" in problem for problem in R.verify_log(ws)), R.verify_log(ws))
        with self.assertRaises(R.RecordError):
            R.read_log(ws)
        with self.assertRaises(R.RecordError):
            R.replay(ws)
        with self.assertRaisesRegex(P.ProposalError, "change log needs review"):
            P.accept(ws, prop["id"], why="retry after crash", allow_stale=True)
        self.assertEqual(ws.records_log.read_bytes(), torn)

    def test_an_unterminated_final_line_is_not_read_replayed_or_appended_to(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        P.accept(ws, prop["id"], why="checked")
        path = ws.records_log
        path.write_bytes(path.read_bytes()[:-1])  # every JSON byte survived; its final newline did not
        unterminated = path.read_bytes()
        self.assertTrue(any("newline" in problem for problem in R.verify_log(ws)), R.verify_log(ws))
        with self.assertRaisesRegex(R.RecordError, "newline"):
            R.read_log(ws)
        with self.assertRaisesRegex(R.RecordError, "newline"):
            R.replay(ws)
        with self.assertRaisesRegex(R.RecordError, "newline"):
            R.create(ws, "case", {"case_id": "must-not-append"}, why="follow-up write")
        self.assertEqual(path.read_bytes(), unterminated)

    def test_store_rejects_inconsistent_batch_counts_and_verification_bounds_declared_counts(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        P.accept(ws, prop["id"], why="checked")
        entries = [json.loads(line) for line in ws.records_log.read_text().splitlines()]
        batch_line = next(e for e in entries if "batch" in e)
        batch_line["batch"]["count"] = 3
        ws.records_log.write_text("".join(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n" for e in entries))
        self.assertTrue(any("incomplete" in problem for problem in R.verify_log(ws)), R.verify_log(ws))
        with self.assertRaises(R.RecordError):
            R.read_log(ws)
        with self.assertRaises(R.RecordError):
            store.rebuild(ws)

        batch_line["batch"]["count"] = 10 ** 100
        ws.records_log.write_text("".join(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n" for e in entries))
        self.assertTrue(R.verify_log(ws), "a huge declared count is a problem, not an allocation or overflow")
        with self.assertRaises(R.RecordError):
            R.read_log(ws)

    def test_null_duplicated_and_blank_log_records_are_refused_consistently(self):
        for mode in ("null", "duplicate", "space", "blank", "blank-space"):
            with self.subTest(mode=mode):
                ws = self.fixture("research-archive")
                prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
                P.accept(ws, prop["id"], why="checked")
                raw = ws.records_log.read_bytes()
                if mode == "null":
                    entries = [json.loads(line) for line in raw.splitlines()]
                    entries[0]["batch"] = None
                    raw = "".join(json.dumps(e, sort_keys=True, separators=(",", ":")) + "\n" for e in entries).encode()
                elif mode == "duplicate":
                    raw += raw
                else:
                    raw += {"space": b" ", "blank": b"\n", "blank-space": b" \n"}[mode]
                ws.records_log.write_bytes(raw)
                self.assertTrue(R.verify_log(ws), mode)
                with self.assertRaises(R.RecordError):
                    R.read_log(ws)
                with self.assertRaises(R.RecordError):
                    store.rebuild(ws)
                with self.assertRaises(R.RecordError):
                    R.create(ws, "case", {"case_id": "must-not-append"}, why="follow-up")
                self.assertEqual(ws.records_log.read_bytes(), raw)

    def test_a_failed_rollback_reports_an_uncertain_outcome(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        with patch("collator.records.os.fsync", side_effect=OSError("invented append fsync failure")), \
                patch("collator.records.os.ftruncate", side_effect=OSError("invented rollback failure")):
            with self.assertRaisesRegex(R.RecordError, "outcome is uncertain"):
                P.accept(ws, prop["id"], why="checked")
        self.assertEqual(R.verify_log(ws), [])
        self.assertEqual(P._one(ws, prop["id"])[0]["state"], "accepted")
        self.assertEqual(len(R.replay(ws)), 1)
        with self.assertRaisesRegex(P.ProposalError, "accepted"):
            P.accept(ws, prop["id"], why="must not duplicate")

    def test_proposal_payload_types_and_reasons_are_checked(self):
        ws = self.fixture("research-archive")
        payload = self.record_payload("research-archive")
        for change, message in (({"recalled": "false"}, "recalled"), ({"fences": "minor"}, "fences"),
                                ({"quote_field": ["said"]}, "quote_field")):
            with self.subTest(change=change):
                with self.assertRaisesRegex(P.ProposalError, message):
                    P.propose(ws, "record", {**payload, **change}, why="bad type")
        with self.assertRaisesRegex(P.ProposalError, "4,000"):
            P.propose(ws, "record", payload, why="x" * 4001)

    def test_a_wrong_quote_and_a_fenced_quote_oracle_create_nothing(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                bad = self.record_payload(profile)
                bad["quotes"] = [{"quote": "Words not in the source", "at": f"{self.open}#l1"}]
                with self.assertRaisesRegex(P.ProposalError, "found word for word"):
                    P.propose(ws, "record", bad, why="bad evidence")
                self.assertEqual(R.read_log(ws), [])
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    errors = []
                    for quote in (SECRET.strip(), "A false guess"):
                        payload = self.record_payload(profile)
                        payload["quotes"] = [{"quote": quote, "at": f"{self.secret}#l1"}]
                        with self.assertRaises(P.ProposalError) as caught:
                            P.propose(ws, "record", payload, why="guess")
                        errors.append(str(caught.exception))
                    self.assertEqual(errors[0], errors[1])
                    self.assertNotIn(SECRET, errors[0])
                    self.assertEqual(R.read_log(ws), [])

    def test_only_the_person_decides_and_rejection_has_no_effect(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(P.ProposalError, "Only the person"):
                P.accept(ws, prop["id"], why="not allowed")
            with self.assertRaisesRegex(P.ProposalError, "Only the person"):
                P.list_proposals(ws)
        rejected = P.reject(ws, prop["id"], why="not needed")
        self.assertEqual(rejected["state"], "rejected")
        self.assertEqual(R.replay(ws), {})

    def test_proposal_reasons_and_nested_relationships_stay_out_of_assistant_log(self):
        ws = self.fixture("research-archive")
        secret_record = R.create(ws, "case", {"case_id": "invented-fenced", "summary": "invented private"},
                                 fences=["identifying"], why="invented fenced record")
        open_record = R.create(ws, "case", {"case_id": "invented-open"}, why="invented open record")
        rejected = P.propose(ws, "record", {"type": "statement", "fields": {"said": "invented"},
                                           "quotes": [{"quote": SECRET.strip(), "at": f"{self.secret}#l1"}]},
                             why="pending record reason")
        P.reject(ws, rejected["id"], why="REJECTED-RECORD-CANARY")
        direct = P.propose(ws, "relation", {"type": "part_of", "from": open_record["id"], "to": secret_record["id"]},
                           why="direct relation proposal")
        inner_id, = P.accept(ws, direct["id"], why="ACCEPTED-RELATION-CANARY")["effects"]
        nested = P.propose(ws, "relation", {"type": "part_of", "from": open_record["id"], "to": inner_id},
                           why="NESTED-PENDING-CANARY")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["log", "-w", str(ws.root)]), 0)
            text = out.getvalue()
        for private in ("REJECTED-RECORD-CANARY", "ACCEPTED-RELATION-CANARY", "NESTED-PENDING-CANARY",
                        rejected["id"], direct["id"], nested["id"]):
            self.assertNotIn(private, text)
        self.assertIn("about material fenced from AI", text)

    def test_proposal_fences_are_canonical_in_the_payload_and_log_filter(self):
        ws = self.fixture("research-archive")
        payload = self.record_payload("research-archive")
        payload["fences"] = [" Identifying "]
        prop = P.propose(ws, "record", payload, why="OWN-FENCE-CANARY")
        self.assertEqual(prop["payload"]["fences"], ["identifying"])
        rid, = P.accept(ws, prop["id"], why="OWN-FENCE-DECISION-CANARY")["effects"]
        self.assertEqual(R.replay(ws)[rid]["fences"], ["identifying"])
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["log", "-w", str(ws.root)])
            text = out.getvalue()
        self.assertNotIn(prop["id"], text)
        self.assertNotIn("OWN-FENCE-CANARY", text)
        self.assertNotIn("OWN-FENCE-DECISION-CANARY", text)

    def test_pending_proposals_are_needs_for_the_person_not_assistant_data(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        groups = {g["key"]: g for g in N.build(ws)["groups"]}
        self.assertEqual(groups["proposals"]["count"], 1)
        self.assertEqual(groups["proposals"]["entries"][0]["item"], prop["id"])
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            groups = {g["key"]: g for g in N.build(ws, True)["groups"]}
            self.assertEqual(groups["proposals"]["count"], 0)
            self.assertNotIn(prop["id"], json.dumps(groups))

    def test_relation_acceptance_is_a_person_made_non_lead(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                rtype, fields = self.spec(profile, " one")
                a = R.create(ws, rtype, fields, why="first")
                _, fields = self.spec(profile, " two")
                b = R.create(ws, rtype, fields, why="second")
                prop = P.propose(ws, "relation", {"type": "same_as", "from": a["id"], "to": b["id"]}, why="possible duplicate")
                rel_id, = P.accept(ws, prop["id"], why="confirmed the join")["effects"]
                rel = RL.get(ws, rel_id)
                self.assertEqual((rel["made"], rel["lead"]), ("person", False))

    def test_independent_pending_proposals_accept_in_sequence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                first = P.propose(ws, "record", self.record_payload(profile, " one"), why="first suggestion")
                second = P.propose(ws, "record", self.record_payload(profile, " two"), why="second suggestion")
                self.assertEqual(R.replay(ws), {})
                P.accept(ws, first["id"], why="checked first")
                P.accept(ws, second["id"], why="checked second")
                self.assertEqual(len(R.replay(ws)), 2)
                self.assertEqual(R.verify_log(ws), [])

    def test_a_torn_log_is_refused_without_another_append(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        torn = ws.records_log.read_bytes() + b'{"op":'
        ws.records_log.write_bytes(torn)
        with self.assertRaises(CollatorError):
            P.accept(ws, prop["id"], why="must not apply", allow_stale=True)
        self.assertEqual(ws.records_log.read_bytes(), torn)

    def test_a_malformed_decision_cannot_exempt_an_unrelated_write_from_staleness(self):
        ws = self.fixture("research-archive")
        first = P.propose(ws, "record", self.record_payload("research-archive", " one"), why="first")
        second = P.propose(ws, "record", self.record_payload("research-archive", " two"), why="second")
        unrelated = R.create(ws, "case", {"case_id": "invented-unrelated"}, why="later unrelated write")
        decision = P._decision(ws, second["id"], "rejected", "malformed decision", "tester")
        decision["effects"] = [unrelated["id"]]
        with ws.writing():
            R._append(ws, decision)
        with self.assertRaisesRegex(P.ProposalError, "changed after"):
            P.accept(ws, first["id"], why="must remain stale")
        self.assertEqual(P._one(ws, first["id"])[0]["state"], "pending")
        self.assertNotIn(first["id"], json.dumps(R.replay(ws)))

    def test_a_malformed_pending_decision_cannot_resurrect_acceptance(self):
        ws = self.fixture("research-archive")
        prop = P.propose(ws, "record", self.record_payload("research-archive"), why="suggestion")
        P.accept(ws, prop["id"], why="first acceptance")
        with ws.writing():
            R._append(ws, P._decision(ws, prop["id"], "pending", "malformed resurrection", "tester"))
        with self.assertRaisesRegex(P.ProposalError, "invalid decision history"):
            P._one(ws, prop["id"])
        with self.assertRaisesRegex(P.ProposalError, "invalid decision history"):
            P.accept(ws, prop["id"], why="must not duplicate")
        self.assertEqual(len(R.replay(ws)), 1)

    def test_a_structurally_valid_batch_cannot_claim_an_unrelated_proposal_effect(self):
        ws = self.fixture("research-archive")
        first = P.propose(ws, "record", self.record_payload("research-archive", " one"), why="first")
        second = P.propose(ws, "record", self.record_payload("research-archive", " two"), why="second")
        effects = []
        R.create(ws, "case", {"case_id": "not-the-proposed-statement"}, why="unrelated effect", _deferred=effects)
        decision = {**P._decision(ws, second["id"], "accepted", "malformed acceptance", "tester"),
                    "effects": [effects[0]["record"]], "revision": P._revision(ws)}
        with ws.writing():
            R._append_batch(ws, [*effects, decision])
        with self.assertRaisesRegex(P.ProposalError, "do not match its payload"):
            P._one(ws, second["id"])
        with self.assertRaisesRegex(P.ProposalError, "changed after"):
            P.accept(ws, first["id"], why="must remain stale")
        self.assertEqual(P._one(ws, first["id"])[0]["state"], "pending")

    def test_a_later_change_requires_review_and_acceptance_rechecks_evidence(self):
        ws = self.fixture("court-matter")
        prop = P.propose(ws, "record", self.record_payload("court-matter"), why="suggestion")
        rtype, fields = self.spec("court-matter", " unrelated")
        R.create(ws, rtype, fields, why="a later change")
        with self.assertRaisesRegex(P.ProposalError, "changed after"):
            P.accept(ws, prop["id"], why="stale")
        self.assertEqual(len(R.replay(ws)), 1)
        accepted = P.accept(ws, prop["id"], why="reviewed after the change", allow_stale=True)
        self.assertEqual(len(accepted["effects"]), 1)

        second = P.propose(ws, "record", self.record_payload("court-matter", " second"), why="another suggestion")
        twin = S.twin_file(ws, S.load_meta(ws, self.open))
        os.chmod(twin, 0o644)
        twin.write_text(twin.read_text().replace("hearing", "heating"))
        with self.assertRaises(Exception):
            P.accept(ws, second["id"], why="changed reading", allow_stale=True)
        self.assertEqual(P._one(ws, second["id"])[0]["state"], "pending")
        self.assertNotIn(second["id"], json.dumps(R.replay(ws)))
    def test_record_cli_proposes_shows_and_accepts_without_an_mcp_write_tool(self):
        ws = self.fixture("research-archive")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["proposals", "record", "--type", "statement", "--set", "said=Hearing moved",
                         "--quote", OPEN.strip(), "--at", f"{self.open}#l1", "--why", "invented CLI suggestion",
                         "--agent", "made-up", "--run-id", "cli-1", "--json", "-w", str(ws.root)])
        self.assertEqual(code, 0, out.getvalue())
        prop = json.loads(out.getvalue())
        self.assertEqual(R.replay(ws), {})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["proposals", "show", prop["id"], "--json", "-w", str(ws.root)])
        self.assertEqual(code, 0)
        shown = json.loads(out.getvalue())
        self.assertEqual(shown["state"], "pending")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["proposals", "accept", prop["id"], "--why", "checked", "--json", "-w", str(ws.root)])
        self.assertEqual(code, 0, out.getvalue())
        accepted = json.loads(out.getvalue())
        self.assertEqual(len(accepted["effects"]), 1)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["proposals", "list", "--state", "accepted", "--json", "-w", str(ws.root)])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out.getvalue())), 1)
        self.assertEqual(R.verify_log(ws), [])

    def test_assistant_propose_unifies_fenced_and_missing_refusals_and_blocks_fenced_links(self):
        ws = self.fixture("research-archive")
        fenced_case = R.create(ws, "case", {"case_id": "invented-fenced-case"}, fences=["identifying"], why="invented")
        open_case = R.create(ws, "case", {"case_id": "invented-open-case"}, why="invented")

        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            # (a) quote source oracle: fenced source vs nonexistent source -> identical ProposalError
            q_errs = []
            for sid in (self.secret, "src-000000000000"):
                payload = {"type": "statement", "fields": {"said": "probe"},
                           "quotes": [{"quote": "probe", "at": f"{sid}#l1"}]}
                with self.assertRaises(P.ProposalError) as caught:
                    P.propose(ws, "record", payload, why="probe")
                q_errs.append(str(caught.exception))
            self.assertEqual(q_errs[0], q_errs[1])

            # (b) relation endpoint oracle: fenced record vs nonexistent record -> identical ProposalError
            r_errs = []
            for target in (fenced_case["id"], "rec-9999"):
                with self.assertRaises(P.ProposalError) as caught:
                    P.propose(ws, "relation", {"type": "same_as", "from": open_case["id"], "to": target}, why="probe")
                r_errs.append(str(caught.exception))
            self.assertEqual(r_errs[0], r_errs[1])

            # (c) record link field: fenced link vs nonexistent link -> identical ProposalError (never creates proposal)
            l_errs = []
            for target in (fenced_case["id"], "rec-9999"):
                with self.assertRaises(P.ProposalError) as caught:
                    P.propose(ws, "record", {"type": "statement", "fields": {"case": target, "said": "probe"}}, why="probe")
                l_errs.append(str(caught.exception))
            self.assertEqual(l_errs[0], l_errs[1])

            # bare label name in `labeled` relation works for assistant
            labeled = P.propose(ws, "relation", {"type": "labeled", "from": open_case["id"], "to": "schedule"}, why="tag")
            self.assertEqual(labeled["payload"]["to"], "label:schedule")

        # (d) person creates a record proposal linking a fenced record and rejects it; LogFences hides rejection why
        prop = P.propose(ws, "record", {"type": "statement", "fields": {"case": fenced_case["id"], "said": "person probe"}},
                         why="PERSON-FENCED-LINK-PROPOSAL")
        P.reject(ws, prop["id"], why="REJECTED-FENCED-LINK-CANARY")
        # Also test retroactive fencing of a linked record after rejection
        retro = P.propose(ws, "record", {"type": "statement", "fields": {"case": open_case["id"], "said": "later fenced"}},
                          why="RETRO-LINK-PROPOSAL")
        P.reject(ws, retro["id"], why="RETRO-REJECTED-CANARY")
        R.set_fences(ws, open_case["id"], ["identifying"], why="fenced later")

        with R.LogFences(ws, R.read_log(ws)) as lf:
            visible = [e for e in R.read_log(ws) if not lf.kept_out(e, "ai")]
        blob = json.dumps(visible)
        self.assertNotIn("REJECTED-FENCED-LINK-CANARY", blob)
        self.assertNotIn("PERSON-FENCED-LINK-PROPOSAL", blob)
        self.assertNotIn("RETRO-REJECTED-CANARY", blob)

    def test_non_dict_proposal_payload_raises_proposal_error(self):
        ws = self.fixture("research-archive")
        for bad in (None, ["not", "a", "dict"], "text", 42):
            with self.subTest(payload=bad):
                with self.assertRaises(P.ProposalError):
                    P.propose(ws, "record", bad, why="malformed")
                with self.assertRaises(P.ProposalError):
                    P.propose(ws, "relation", bad, why="malformed")


if __name__ == "__main__":
    unittest.main()
