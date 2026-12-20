"""Rules that make relationships: a saved search that labels what it finds, run again as files come
in; and the contacts rule, which recognizes people in messages by email address and joins the same
person across tables. Under both profiles, on made-up files."""
import tempfile
import unittest
from pathlib import Path

from collator import addons
from collator import linkrules as LR
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import workspace as W

from _helpers import GROWTH_RINGS, PROFILES, TempCache, fence_for_index, make_eml


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\n", encoding="utf-8")
        (self.base / "people.csv").write_text(
            "id,name,email,phone\nP1,Pat Example,pat@example.test,(312) 555-0100\nP2,Sam Example,sam@example.test,\n", encoding="utf-8")
        (self.base / "contacts.csv").write_text("id,who,phone\nC1,Pat at work,312-555-0100\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_saved_search_labels_what_it_finds(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"search-{profile}", profile)
                S.add_paths(ws, [self.base / "order.txt"])
                LR.add_search_rule(ws, "schedule", "Schedule", "hearing", why="everything about the hearing")
                self.assertEqual(LR.run(ws, "schedule"), {"schedule": 1})
                found = RL.neighbors(ws, "label:schedule")
                self.assertEqual([(n["name"], n["made"]) for n in found], [("labels", "rule")])
                later = self.base / f"later-{profile}.txt"
                later.write_text("A second hearing is set for April.\n", encoding="utf-8")
                S.add_paths(ws, [later])
                self.assertEqual(LR.run(ws, "schedule"), {"schedule": 2}, "run again, the rule finds the new file")
                self.assertEqual(len(RL.neighbors(ws, "label:schedule")), 2)
                self.assertEqual([e["op"] for e in R.history(ws, "rule:schedule")], ["rule", "rule_run", "rule_run"])

    def test_contacts_recognizes_people_in_messages_and_tables(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"contacts-{profile}", profile)
                mail = S.add_paths(ws, [make_eml(self.base / f"m-{profile}.eml")]).added[0]["id"]
                TB.add_table(ws, self.base / "people.csv", why="the people")
                TB.add_table(ws, self.base / "contacts.csv", why="a phone list")
                counts = LR.run(ws, "contacts")
                self.assertEqual(counts["contacts"], 3)
                self.assertEqual({(n["name"], n["other"]) for n in RL.neighbors(ws, "people/P1")},
                                 {("sent", mail + "#m1"), ("same as", "contacts/C1")})
                self.assertIn(("received", mail + "#m1"), {(n["name"], n["other"]) for n in RL.neighbors(ws, "people/P2")})
                self.assertIn(("sent_by", "people/P1"), {(n["type"], n["other"]) for n in RL.neighbors(ws, mail)})

    def test_contacts_in_a_thread_exported_as_text(self):
        ws = W.init(self.base / "thread", "court-matter")
        thread = self.base / "thread.txt"
        thread.write_text("Thread exported 2026-03-02\n\nFrom: Pat Example <pat@example.test>\nTo: sam@example.test\n\nSee you Friday.\n",
                          encoding="utf-8")  # starts unlike an email file, so it is read as text
        sid = S.add_paths(ws, [thread]).added[0]["id"]
        TB.add_table(ws, self.base / "people.csv", why="the people")
        LR.run(ws, "contacts")
        self.assertEqual({(n["name"], n["other"]) for n in RL.neighbors(ws, "people/P1") if n["type"] == "sent_by"},
                         {("sent", sid + "#l3")})

    def test_contacts_in_a_fenced_message_stay_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"fenced-{profile}", profile)
                S.add_paths(ws, [make_eml(self.base / f"h-{profile}.eml", subject="Osprey appointment")],
                            fences=[fence_for_index(ws.profile)])
                TB.add_table(ws, self.base / "people.csv", why="the people")
                LR.run(ws, "contacts")
                self.assertEqual(len(RL.neighbors(ws, "people/P1")), 1, "the person sees it")
                self.assertEqual(RL.neighbors(ws, "people/P1", exclude_ai=True), [], "an assistant does not")
                data = b"".join(p.read_bytes() for p in ws.cache_dir.glob("index.sqlite*"))
                self.assertNotIn(b"Osprey", data)

    def test_the_rules_are_listed(self):
        ws = W.init(self.base / "list", "court-matter")
        LR.add_search_rule(ws, "support", "support", "support income", any_words=True, why="t")
        self.assertEqual(set(LR.rules_in(ws)), {"contacts", "support"})
        with self.assertRaises(LR.RuleError):
            LR.run(ws, "nonsense")


if __name__ == "__main__":
    unittest.main()


class PatternRuleTests(unittest.TestCase):
    """Rules by regular expression: one pattern and its target, or each row's own pattern, kept live by running."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_each_issue_by_its_own_pattern(self):
        from collator import linkrules as LR
        from collator import relations as RL
        from collator import tables as TB

        ws = W.init(self.base / "ws", "court-matter")
        issues = self.base / "issues.csv"
        issues.write_text("id,title,match\nPROPERTY,How is the property divided?,\\b(house|residence)\\b\n"
                          "SUPPORT,Is support modified?,child support|\\bsupport\\b\n", encoding="utf-8")
        (self.base / "facts.csv").write_text("id,statement\nF1,The Residence was appraised\nF2,Child support was paid\nF3,The car was sold\n",
                                             encoding="utf-8")
        TB.add_table(ws, issues, why="made-up issues")
        TB.add_table(ws, self.base / "facts.csv", why="made-up facts")
        LR.add_pattern_rule(ws, "issue-index", "about", patterns="issues:match", why="each issue's own pattern")
        self.assertEqual(LR.run(ws, "issue-index"), {"issue-index": 2})
        about = lambda item: [n["other"] for n in RL.neighbors(ws, item, types=["about"]) if n["direction"] == "out"]  # noqa: E731
        self.assertEqual(about("facts/F1"), ["issues/PROPERTY"], "patterns ignore capitals unless asked")
        self.assertEqual(about("facts/F2"), ["issues/SUPPORT"])
        self.assertEqual(about("facts/F3"), [])
        rel = RL.get(ws, RL.neighbors(ws, "facts/F1", types=["about"])[0]["id"])
        self.assertEqual((rel["made"], rel["rule"]), ("rule", "issue-index"))
        issues.write_text("id,title,match\nPROPERTY,How is the property divided?,house|residence|car\n"
                          "SUPPORT,Is support modified?,child support\n", encoding="utf-8")
        TB.add_table(ws, issues, why="the patterns changed")
        LR.run(ws, "issue-index")
        self.assertEqual(about("facts/F3"), ["issues/PROPERTY"], "a changed pattern takes effect at the next run")
        (self.base / "calls.csv").write_text("id,summary\nC1,Talked about the house\n", encoding="utf-8")
        TB.add_table(ws, self.base / "calls.csv", why="made-up calls")
        LR.run(ws, "issue-index")
        self.assertEqual(about("calls/C1"), ["issues/PROPERTY"])
        LR.add_pattern_rule(ws, "issue-index", "about", patterns="issues:match", tables=["facts"], why="facts only")
        LR.run(ws, "issue-index")
        self.assertEqual(about("calls/C1"), [], "--tables keeps the rule to the named tables")
        self.assertEqual(about("facts/F3"), ["issues/PROPERTY"])
        self.assertEqual([n for n in RL.neighbors(ws, "issues/SUPPORT", types=["about"]) if n["other"].startswith("issues/")], [],
                         "the pattern table's own rows are never matched")
        (self.base / "docs.csv").write_text("id,title,path,note\nD1,Appraisal,house_appraisal.pdf,\nD2,Letter,letter.pdf,mentions the house\n"
                                            "D3,Old appraisal,old_house.pdf,\n", encoding="utf-8")
        TB.add_table(ws, self.base / "docs.csv", why="made-up documents")
        LR.add_pattern_rule(ws, "doc-index", "about", regex=r"\bhouse appraisal\b|\bhouse\b", target="issues/PROPERTY",
                            tables=["docs"], columns=["docs:title,path"], why="titles and paths only")
        LR.run(ws, "doc-index")
        self.assertEqual(about("docs/D1"), ["issues/PROPERTY"], "house_appraisal.pdf reads as house appraisal")
        self.assertEqual(about("docs/D2"), [], "the note is not among the named columns")
        (self.base / "facts.csv").write_text("id,statement,status\nF1,The Residence was appraised,live\nF2,Child support was paid,\n"
                                             "F3,The house was sold,retired\n", encoding="utf-8")
        TB.add_table(ws, self.base / "facts.csv", why="statuses")
        LR.add_pattern_rule(ws, "live-facts", "about", regex=r"house|residence|support", target="issues/PROPERTY",
                            tables=["facts"], when=["facts:status=live,"], why="live or blank only")
        LR.run(ws, "live-facts")
        live = lambda item: [n for n in RL.neighbors(ws, item, types=["about"]) if n["direction"] == "out" and "live-facts" in n["id"]]  # noqa: E731
        self.assertTrue(live("facts/F1") and live("facts/F2"))
        self.assertEqual(live("facts/F3"), [], "a row whose status is neither live nor blank is left out")
        (self.base / "deadlines.csv").write_text("id,what,source_doc\nD1,Send the house appraisal,privileged/memo.pdf\n"
                                                 "D2,File the house motion,filings/motion.pdf\n", encoding="utf-8")
        TB.add_table(ws, self.base / "deadlines.csv", schema={"fences_by_path": [{"match": "privileged/", "fence": "privileged"}]},
                     why="one row fenced by its path")
        LR.add_pattern_rule(ws, "dl-index", "about", regex=r"house", target="issues/PROPERTY", tables=["deadlines"],
                            columns=["deadlines:what,source_doc"], why="fenced rows too")
        self.assertEqual(LR.run(ws, "dl-index"), {"dl-index": 2}, "a fenced row is matched; the store keeps the link's details out")
        LR.add_pattern_rule(ws, "sold", "about", regex=r"\bsold\b", target="issues/PROPERTY", why="one pattern")
        self.assertEqual(LR.run(ws, "sold"), {"sold": 1})
        with self.assertRaises(LR.RuleError):
            LR.add_pattern_rule(ws, "bad", "about", regex="(", target="issues/PROPERTY", why="x")


class RuleRunLogTests(unittest.TestCase):
    """A rule run logs only what it adds and withdraws, and nothing when nothing changed."""

    def test_runs_cost_the_log_only_their_changes(self):
        from collator import store

        with tempfile.TemporaryDirectory() as tmp, TempCache():
            base = Path(tmp)
            ws = W.init(base / "ws", "court-matter")
            (base / "issues.csv").write_text("id,title,match\nPROPERTY,Property?,house\n", encoding="utf-8")
            facts = base / "facts.csv"
            facts.write_text("id,statement\nF1,The house was listed\nF2,The car was sold\n", encoding="utf-8")
            TB.add_table(ws, base / "issues.csv", why="made-up")
            TB.add_table(ws, facts, why="made-up")
            LR.add_pattern_rule(ws, "idx", "about", patterns="issues:match", tables=["facts"], why="index")
            size = lambda: ws.records_log.stat().st_size  # noqa: E731
            LR.run(ws, "idx")
            first = size()
            self.assertEqual(LR.run(ws, "idx"), {"idx": 1})
            self.assertEqual(size(), first, "nothing changed: nothing written")
            facts.write_text("id,statement\nF1,The house was listed\nF2,The house was sold\n", encoding="utf-8")
            TB.add_table(ws, facts, why="a new house fact")
            before = size()
            self.assertEqual(LR.run(ws, "idx"), {"idx": 2})
            last = R.read_log(ws)[-1]
            self.assertEqual((last["added"], last["removed"], "matches" in last), ([["about", "facts/F2", "issues/PROPERTY"]], [], False))
            self.assertLess(size() - before, 600)
            about = lambda: sorted(n["other"] for n in RL.neighbors(ws, "issues/PROPERTY", types=["about"]))  # noqa: E731
            self.assertEqual(about(), ["facts/F1", "facts/F2"])
            store.drop(ws)
            store.sync(ws)
            self.assertEqual(about(), ["facts/F1", "facts/F2"], "the store is made again the same from the runs")
            facts.write_text("id,statement\nF1,The car was listed\nF2,The house was sold\n", encoding="utf-8")
            TB.add_table(ws, facts, why="F1 is about the car")
            LR.run(ws, "idx")
            self.assertEqual(R.read_log(ws)[-1]["removed"], [["about", "facts/F1", "issues/PROPERTY"]])
            self.assertEqual(about(), ["facts/F2"])


class LinkRuleHardeningTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def _open_record(self, ws, profile, text="Open alpha"):
        if profile == "court-matter":
            return R.create(ws, "event", {"date": "2090-03-01", "what": text}, recalled=True, why="invented")["id"]
        return R.create(ws, "statement", {"recorded_on": "2090-03-01", "said": text}, recalled=True, why="invented")["id"]

    def _fenced_record(self, ws, profile, fence, text="Secret fever note"):
        if profile == "court-matter":
            return R.create(ws, "event", {"date": "2090-03-02", "what": text}, recalled=True, fences=[fence], why="invented")["id"]
        return R.create(ws, "statement", {"recorded_on": "2090-03-02", "said": text}, recalled=True, fences=[fence], why="invented")["id"]

    def test_sec08_assistant_cannot_target_or_probe_fenced_tables_records_or_sources(self):
        import os
        from unittest import mock

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard08-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict_fence = fence_for_index(ws.profile)
                files = self.base / f"guard08-files-{profile}"
                files.mkdir()
                open_doc = files / "open_doc.txt"
                open_doc.write_text("Routine schedule update.\n", encoding="utf-8")
                ai_doc = files / "ai_doc.txt"
                ai_doc.write_text("Contains secret fever token in source.\n", encoding="utf-8")
                S.add_paths(ws, [open_doc])
                S.add_paths(ws, [ai_doc], fences=[ai_fence])

                school_ai = files / "school_log.csv"
                school_ai.write_text("id,what,pat\nS1,Child had fever Tuesday,fever\n", encoding="utf-8")
                TB.add_table(ws, school_ai, name="school_log", schema={"id": "id"}, fences=[ai_fence], why="fenced table")

                secret_idx = files / "secret_idx.csv"
                secret_idx.write_text("id,what,pat\nX1,Privileged fever memo,fever\n", encoding="utf-8")
                TB.add_table(ws, secret_idx, name="secret_idx", schema={"id": "id"}, fences=[strict_fence], why="index-fenced table")

                mixed = files / "mixed.csv"
                mixed.write_text("id,what,source_doc\nM1,Open row text,open/a.txt\nM2,Hidden fever row,minor/b.pdf\n", encoding="utf-8")
                TB.add_table(ws, mixed, name="mixed",
                             schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                                     "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]}, why="mixed table")

                open_rec = self._open_record(ws, profile, "Open hearing record")
                fenced_rec = self._fenced_record(ws, profile, ai_fence, "Fenced fever event")

                # Person defines a rule targeting the fenced table; assistants must not see or overwrite it.
                LR.add_pattern_rule(ws, "person_fenced", "about", regex="fever", target=open_rec,
                                    tables=["school_log"], columns=["school_log:what"], why="person rule")

                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertNotIn("person_fenced", LR.rules_in(ws))
                    with self.assertRaises(LR.RuleError):
                        LR.run(ws, "person_fenced")
                    with self.assertRaises(LR.RuleError):
                        LR.add_search_rule(ws, "person_fenced", "tag", "open", why="overwrite attempt")

                    # Targeting fenced tables via tables/patterns/columns/when raises the same error as a missing table.
                    for kwargs in (
                        {"regex": "fever", "target": open_rec, "tables": ["school_log"]},
                        {"regex": "fever", "target": open_rec, "tables": ["secret_idx"]},
                        {"regex": "fever", "target": open_rec, "tables": ["nosuch_table"]},
                        {"regex": "fever", "target": open_rec, "columns": ["school_log:what"]},
                        {"regex": "fever", "target": open_rec, "when": ["school_log:what=x"]},
                        {"patterns": "school_log:pat"},
                        {"patterns": "secret_idx:pat"},
                        {"patterns": "nosuch_table:pat"},
                    ):
                        with self.assertRaises(LR.RuleError):
                            LR.add_pattern_rule(ws, "probe_tbl", "about", why="probe", **kwargs)

                    # Targeting a fenced record or row raises the same error as a nonexistent item.
                    for bad_target in (fenced_rec, "school_log/S1", "mixed/M2", "rec-9999"):
                        with self.assertRaisesRegex(LR.RuleError, "target item is not available"):
                            LR.add_pattern_rule(ws, "probe_tgt", "about", regex="open", target=bad_target, why="probe")

                    # Unscoped pattern rule over records + sources must return 0 for fenced "fever" (same as "banana").
                    LR.add_pattern_rule(ws, "probe_all", "about", regex="fever", target=open_rec, over="both", why="probe")
                    LR.add_pattern_rule(ws, "probe_ctrl", "about", regex="banana", target=open_rec, over="both", why="ctrl")
                    LR.add_pattern_rule(ws, "probe_mixed", "about", regex="fever", target=open_rec,
                                        tables=["mixed"], columns=["mixed:what"], why="probe mixed")
                    self.assertEqual(LR.run(ws, "probe_all"), {"probe_all": 0})
                    self.assertEqual(LR.run(ws, "probe_ctrl"), {"probe_ctrl": 0})
                    self.assertEqual(LR.run(ws, "probe_mixed"), {"probe_mixed": 0})

                    # Search rule over records + sources must withhold fenced matches and counts.
                    LR.add_search_rule(ws, "search_fever", "fever", "fever", over="both", why="search probe")
                    self.assertEqual(LR.run(ws, "search_fever"), {"search_fever": 0})

                    # Open items are still matched accurately.
                    LR.add_search_rule(ws, "search_open", "schedule", "schedule", over="both", why="open search")
                    self.assertEqual(LR.run(ws, "search_open"), {"search_open": 1})

    def test_fin09_assistant_run_never_writes_destructive_removal_diffs(self):
        import os
        from unittest import mock
        from collator import store

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ledger09-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                files = self.base / f"ledger09-files-{profile}"
                files.mkdir()
                open_doc = files / "open.txt"
                open_doc.write_text("Alpha token in open file.\n", encoding="utf-8")
                fenced_doc = files / "fenced.txt"
                fenced_doc.write_text("Alpha token in fenced file.\n", encoding="utf-8")
                open_sid = S.add_paths(ws, [open_doc]).added[0]["id"]
                fenced_sid = S.add_paths(ws, [fenced_doc], fences=[ai_fence]).added[0]["id"]
                open_rec = self._open_record(ws, profile, "Alpha target")

                LR.add_search_rule(ws, "alpha_search", "alpha", "Alpha", over="sources", why="person search")
                LR.add_pattern_rule(ws, "alpha_pat", "about", regex="Alpha", target=open_rec, over="sources", why="person pat")
                self.assertEqual(LR.run(ws, "alpha_search"), {"alpha_search": 2})
                self.assertEqual(LR.run(ws, "alpha_pat"), {"alpha_pat": 2})
                log_before = ws.records_log.read_bytes()

                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    # Assistant sees only the 1 open match, writes nothing, and destroys no fenced links.
                    self.assertEqual(LR.run(ws, "alpha_search"), {"alpha_search": 1})
                    self.assertEqual(LR.run(ws, "alpha_pat"), {"alpha_pat": 1})
                    self.assertEqual(ws.records_log.read_bytes(), log_before)

                    # Adding a new open source lets assistant add the new open link with removed=[] while keeping fenced links.
                    open_doc2 = files / "open2.txt"
                    open_doc2.write_text("Alpha token in second open file.\n", encoding="utf-8")
                    open_sid2 = S.add_paths(ws, [open_doc2]).added[0]["id"]
                    self.assertEqual(LR.run(ws, "alpha_pat"), {"alpha_pat": 2})
                    last_entry = R.read_log(ws)[-1]
                    self.assertEqual(last_entry["op"], "rule_run")
                    self.assertEqual(last_entry["removed"], [])
                    self.assertEqual(last_entry["added"], [["about", open_sid2, open_rec]])

                # Rebuild the store from scratch and verify the person's fenced link survived untouched.
                store.drop(ws)
                store.sync(ws)
                person_about = {n["other"] for n in RL.neighbors(ws, open_rec, types=["about"])}
                self.assertEqual(person_about, {open_sid, fenced_sid, open_sid2})

    def test_fin24_rules_in_excludes_legacy_category_rules(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ledger24-{profile}", profile)
                with ws.writing():
                    R._append(ws, {
                        "op": "rule", "record": "rule:category:food", "kind": "category_rule",
                        "rule": {"rule": "food", "slot": "default", "main": "Food", "sub": None, "conditions": {}},
                        "why": "legacy category rule", "by": "tester", "at": W.now_utc(),
                    })
                self.assertNotIn("category:food", LR.rules_in(ws))
                counts = LR.run(ws, why="run all linkrules safely")
                self.assertIn("contacts", counts)
                self.assertNotIn("category:food", counts)

    def test_sec17_pattern_rule_rejects_checked_and_evidence_types_and_bad_endpoints(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard17-{profile}", profile)
                rec_a = self._open_record(ws, profile, "Unrelated event A")
                rec_b = self._open_record(ws, profile, "Unrelated event B")
                doc = self.base / f"guard17-doc-{profile}.txt"
                doc.write_text("Unrelated source text.\n", encoding="utf-8")
                sid = S.add_paths(ws, [doc]).added[0]["id"]

                addons.add(GROWTH_RINGS)
                for forbidden, target in (("regrown_from", rec_b), ("rests_on", sid)):
                    with self.assertRaisesRegex(LR.RuleError, "cannot make"):
                        LR.add_pattern_rule(ws, f"bad_{forbidden}", forbidden, regex="Unrelated", target=target, why="t")

                # Endpoint kind validation: describes goes record -> source (not record -> record, not source -> source).
                with self.assertRaises(LR.RuleError):
                    LR.add_pattern_rule(ws, "bad_to", "describes", regex="Unrelated", target=rec_b, why="t")
                with self.assertRaises(LR.RuleError):
                    LR.add_pattern_rule(ws, "bad_from", "describes", regex="Unrelated", target=sid, over="sources", why="t")
                # cites only starts from draft or place, never records or sources.
                with self.assertRaises(LR.RuleError):
                    LR.add_pattern_rule(ws, "bad_cites", "cites", regex="Unrelated", target=rec_b, over="both", why="t")
                # arises_from goes to record:obligation, not an event/statement.
                with self.assertRaises(LR.RuleError):
                    LR.add_pattern_rule(ws, "bad_arises", "arises_from", regex="Unrelated", target=rec_b, why="t")
                # Even a tampered pre-existing log entry for a kind an add-on checks must be rejected on run().
                with ws.writing():
                    R._append(ws, {
                        "op": "rule", "record": "rule:tampered", "kind": "pattern", "type": "regrown_from",
                        "regex": "Unrelated", "target": rec_b, "patterns": None, "over": "records",
                        "case": False, "tables": None, "columns": None, "when": None,
                        "why": "tampered", "by": "tester", "at": W.now_utc(),
                    })
                with self.assertRaisesRegex(LR.RuleError, "cannot make"):
                    LR.run(ws, "tampered")
                self.assertEqual(RL.neighbors(ws, rec_a, types=["regrown_from"]), [])

    def test_assistant_rules_in_and_run_skip_leads_rules_without_lead_error(self):
        import os
        from unittest import mock
        from collator import leads as LD

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"leads-skip-{profile}", profile)
                doc = self.base / f"leads-doc-{profile}.txt"
                doc.write_text("Alpha notice and zebra update.\n", encoding="utf-8")
                S.add_paths(ws, [doc])

                # Person creates rules sorted before AND after leads-about, plus a leads rule.
                LR.add_search_rule(ws, "alpha_rule", "alpha", "Alpha", over="sources", why="before leads")
                LR.add_search_rule(ws, "zebra_rule", "zebra", "zebra", over="sources", why="after leads")
                LD.propose(ws, ["about"], why="person proposes leads")
                lead_rule = LD.rule_name("about")
                self.assertIn(lead_rule, LR.rules_in(ws))

                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    visible = LR.rules_in(ws)
                    self.assertNotIn(lead_rule, visible)
                    self.assertIn("alpha_rule", visible)
                    self.assertIn("zebra_rule", visible)
                    # Workspace-wide run() must NOT crash with LeadError and must run rules sorted after leads-*.
                    counts = LR.run(ws, why="assistant runs all visible rules")
                    self.assertNotIn(lead_rule, counts)
                    self.assertEqual(counts["alpha_rule"], 1)
                    self.assertEqual(counts["zebra_rule"], 1)
                    self.assertIn("contacts", counts)
                    # Naming the leads rule explicitly raises RuleError (not LeadError).
                    with self.assertRaises(LR.RuleError):
                        LR.run(ws, lead_rule)

                # Person can still see and run the leads rule normally.
                person_counts = LR.run(ws, why="person runs all rules")
                self.assertIn(lead_rule, person_counts)
                self.assertEqual(person_counts["zebra_rule"], 1)
