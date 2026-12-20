"""Basis: how strong what an item rests on is, and a draft's words weighed against it, on made-up records
under both profiles."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import basis as B
from collator import checkrun
from collator import profile as P
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

SCALES = {"court-matter": ("produced-document", "party-statement", "entered-order"),
          "research-archive": ("preprint", "anecdote", "peer-reviewed")}


def run(argv, env=None):
    out = io.StringIO()
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(argv)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue()


def basis_findings(report, level=None):
    return [f for f in report["findings"] if f["check"] == "basis" and (level is None or f["level"] == level)]


class BasisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        ev = self.base / "evidence"
        ev.mkdir()
        (ev / "email.txt").write_text("From: the other side\nI suggested that we close the joint account at the bank.\n"
                                      "I may sell the house in the spring.\nI did not agree to the new schedule.\n", encoding="utf-8")
        (ev / "statement.txt").write_text("EXAMPLE BANK\nThe Bank closed the joint account on March 3, 2026.\n"
                                          "The closing balance was $4,250.\n", encoding="utf-8")
        (ev / "note.txt").write_text("A neighbor said the family moved away in the winter.\n", encoding="utf-8")
        self.evidence = ev

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.evidence])
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        return ws, ids

    def check(self, ws, text, name="draft.txt", **options):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        report, _ = checkrun.run(ws, path, ["basis"], options)
        return report

    # ------------------------------------------------------------------ the scales

    def test_both_profiles_carry_a_scale_observers_claims_and_audiences(self):
        court, research = P.load("court-matter"), P.load("research-archive")
        self.assertEqual([x["name"] for x in court.basis["levels"]],
                         ["entered-order", "court-stated", "produced-document", "counsel-statement", "party-statement", "inferred"])
        self.assertEqual([x["name"] for x in research.basis["levels"]], ["peer-reviewed", "preprint", "secondary-report", "anecdote"])
        for prof in (court, research):
            self.assertEqual([x["name"] for x in prof.basis["observers"]], ["author", "self-report", "measurement"])
            self.assertTrue(prof.basis["claims"])
            self.assertIn("basis", prof.data["checks_before_export"])
            self.assertIn("audience", prof.data["checks_before_export"])
            self.assertIn("press", prof.audiences)
        self.assertEqual(P.load("basic").basis["levels"], [], "a profile with no scale has none")

    def test_a_profile_declares_its_scale_as_data_and_is_checked(self):
        good = {"name": "x", "basis": {"levels": [{"name": "strong"}, {"name": "weak", "must_say": "who"}],
                                       "claims": [{"name": "c", "words": ["proved"], "at_least": "strong"}]},
                "audiences": {"board": {"description": "A board."}},
                "fences": {"secret": {"keeps_out": ["export"], "allowed_to": ["board"]}}}
        P.validate(good)
        bad = [
            ({"levels": [{"name": "Strong Level"}]}, "lowercase"),
            ({"levels": [{"name": "a"}], "claims": [{"name": "c", "words": ["x"], "at_least": "z"}]}, "at_least names a level"),
            ({"levels": [{"name": "a", "must_say": "maybe"}]}, "must_say"),
            ({"levels": [{"name": "a"}], "claims": [{"name": "c", "words": ["x"]}]}, "says what it needs"),
            ({"levels": [{"name": "a"}], "rules": "if x then y"}, "unknown key"),
            ({"levels": [{"name": "a"}], "words": {"spells": ["x"]}}, "basis.words"),
        ]
        for b, expected in bad:
            with self.subTest(expected=expected):
                with self.assertRaises(P.ProfileError) as cm:
                    P.validate({"name": "x", "basis": b})
                self.assertIn(expected, str(cm.exception))
        with self.assertRaises(P.ProfileError) as cm:
            P.validate({"name": "x", "fences": {"secret": {"keeps_out": ["export"], "allowed_to": ["nobody"]}}})
        self.assertIn("allowed_to lists audiences", str(cm.exception))

    # ------------------------------------------------------------------ where a basis comes from

    def test_a_basis_is_set_with_a_reason_and_found_most_specific_first(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                doc, weak, strong = SCALES[profile]
                email, bank = ids["email.txt"], ids["statement.txt"]
                with self.assertRaises(Exception):
                    B.set_rule(ws, [bank], level=doc)  # every change carries a reason
                with self.assertRaises(B.BasisError):
                    B.set_rule(ws, [bank], level="hearsay", why="not on the scale")
                with self.assertRaises(B.BasisError):
                    B.set_rule(ws, [bank], level=doc, observed_by="oracle", why="not an observer")
                self.assertIsNone(B.of(ws, bank), "unknown until set")
                B.set_rule(ws, [bank], level=doc, observed_by="measurement", why="the bank's own statement")
                found = B.of(ws, bank + "#l2")
                self.assertEqual((found["level"], found["observed_by"]), (doc, "measurement"), "a place takes its source's basis")
                rtype = "fact" if profile == "court-matter" else "statement"
                main = {"statement": "The joint account was closed"} if profile == "court-matter" else {"said": "The joint account was closed"}
                rec = R.create(ws, rtype, main, [("The Bank closed the joint account on March 3, 2026.", f"{bank}#l2")], why="the statement")
                self.assertEqual(B.of(ws, rec["id"])["level"], doc, "a record takes the basis of the source its quote rests on")
                self.assertIn("its quote at", B.of(ws, rec["id"])["from"])
                B.set_rule(ws, [rec["id"]], level=weak, observed_by="self-report", why="it is what one side says the bank did")
                self.assertEqual(B.of(ws, rec["id"])["level"], weak, "its own basis comes first")
                RL.relate(ws, "labeled", email, RL.label("their letters"), why="tag")
                B.set_rule(ws, ["label:their letters"], level=weak, observed_by="self-report", why="their own words")
                self.assertEqual(B.of(ws, email)["level"], weak, "a label's basis reaches what it labels")
                # a table: by a column, mapped to the scale, and a registry row giving its file a basis
                reg = self.base / f"registry-{profile}.csv"
                reg.write_text("id,path,kind\nD1,evidence/note.txt,gossip\nD2,evidence/statement.txt,record\n", encoding="utf-8")
                TB.add_table(ws, reg, name="registry", base=self.base, why="the document list")
                with self.assertRaises(B.BasisError):
                    B.set_rule(ws, ["table:registry"], column="nope", why="no such column")
                B.set_rule(ws, ["table:registry"], column="kind", values={"gossip": weak, "record": strong}, why="the kinds")
                self.assertEqual(B.of(ws, "registry/D1")["level"], weak)
                self.assertEqual(B.of(ws, "registry/D2")["level"], strong)
                self.assertEqual(B.of(ws, ids["note.txt"])["level"], weak, "a source takes the basis of the row describing it")
                self.assertEqual(B.of(ws, bank)["level"], doc, "its own basis comes before the row's")
                B.set_rule(ws, [bank], clear=True, why="set by the registry instead")
                self.assertEqual(B.of(ws, bank)["level"], strong)
                with self.assertRaises(B.BasisError):
                    B.set_rule(ws, [bank], clear=True, why="again")  # nothing would change
                self.assertEqual(R.verify_log(ws), [])
                self.assertTrue(all(e["record"].startswith("basis:") for e in R.read_log(ws) if e["op"] == "basis"))
                store.rebuild(ws)  # the store is made again from the log, and the rules hold
                self.assertEqual(B.of(ws, "registry/D2")["level"], strong)
                code, out = run(["basis", "registry/D1", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("the table registry's rule", out)
                code, out = run(["basis", rec["id"], "--json", "-w", str(ws.root)])
                self.assertEqual(json.loads(out)["items"][0]["basis"]["level"], weak)
                code, out = run(["basis", "-w", str(ws.root)])
                self.assertIn("strongest first", out)

    def test_the_command_sets_and_clears_with_a_reason(self):
        ws, ids = self.fill("court-matter")
        w = ["-w", str(ws.root)]
        code, out = run(["basis", ids["email.txt"], "--set", "party-statement", *w])
        self.assertNotEqual(code, 0, "a reason is required")
        code, out = run(["basis", ids["email.txt"], "--set", "party-statement", "--observed-by", "self-report", "--why", "their email", *w])
        self.assertEqual(code, 0, out)
        self.assertIn("a party's own statement (a self-report)", out)
        code, out = run(["basis", ids["email.txt"], "--clear", "--why", "set by mistake", *w])
        self.assertEqual(code, 0, out)
        self.assertIn("basis cleared", out)
        code, out = run(["basis", ids["email.txt"], *w])
        self.assertIn("a basis not known", out)

    # ------------------------------------------------------------------ the check

    def test_wording_stronger_than_the_cited_place(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                e, b = ids["email.txt"], ids["statement.txt"]
                report = self.check(ws, "\n".join([
                    f"Respondent closed the joint account at the bank [{e}#l2].",
                    f"Respondent will sell the house in the spring [{e}#l3].",
                    f"Respondent agreed to the new schedule [{e}#l4].",
                    f"Respondent closed the joint account on March 3, 2026 [{b}#l2].",
                    f"The Bank closed the joint account on March 3, 2026 [{b}#l2].",
                    f"Respondent wrote that he “may sell the house in the spring” [{e}#l3].",
                    f"Respondent suggested closing the joint account at the bank [{e}#l2].",
                ]) + "\n")
                found = {f["where"]: f["message"] for f in basis_findings(report, "check")}
                self.assertIn("“suggested”", found["l1"])
                self.assertIn("proposed or asked reads as done", found["l1"])
                self.assertIn("“will”", found["l2"])
                self.assertIn("“may”", found["l2"])
                self.assertIn("“not”", found["l3"], "a negation dropped")
                self.assertIn("names Bank", found["l4"], "another actor at the cited place")
                for faithful in ("l5", "l6", "l7"):
                    self.assertNotIn(faithful, found, f"{faithful} keeps to what it cites")

    def test_claims_are_weighed_against_their_basis(self):
        ws, ids = self.fill("court-matter")
        e, b = ids["email.txt"], ids["statement.txt"]
        order = self.base / "order.txt"
        order.write_text("ORDER\nThe court orders that the joint account be closed.\n", encoding="utf-8")
        S.add_paths(ws, [order])
        o = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "order.txt")
        B.set_rule(ws, [e], level="party-statement", observed_by="self-report", why="their email")
        B.set_rule(ws, [b], level="produced-document", observed_by="measurement", why="the bank's statement")
        B.set_rule(ws, [o], level="entered-order", why="the entered order")
        report = self.check(ws, "\n".join([
            f"The court found that the joint account was closed [{b}#l2].",
            f"The court ordered that the joint account be closed [{o}#l2].",
            f"Counsel argued that the court found the account closed [{b}#l2].",
            f"The court held that the account was closed.",
            f"Respondent admitted that the Bank closed the joint account [{b}#l2].",
        ]) + "\n")
        checks = {f["where"]: f["message"] for f in basis_findings(report, "check")}
        oks = {f["where"]: f["message"] for f in basis_findings(report, "ok")}
        self.assertIn("a ruling, which only the court makes", checks["l1"])
        self.assertIn("a produced document", checks["l1"])
        self.assertIn("an entered order", oks["l2"])
        self.assertNotIn("l3", checks, "a claim the passage attributes to someone else is not its own")
        self.assertIn("cites nothing", checks["l4"])
        self.assertIn("an admission", checks["l5"])

    def test_a_self_report_or_an_anecdote_says_who_said_it(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                n = ids["note.txt"]
                weak = SCALES[profile][1]
                B.set_rule(ws, [n], level=weak, observed_by="self-report", why="one person's account")
                report = self.check(ws, f"The family moved away in the winter [{n}#l1].\n"
                                        f"According to a neighbor, the family moved away in the winter [{n}#l1].\n")
                checks = {f["where"]: f["message"] for f in basis_findings(report, "check")}
                self.assertIn("say who said it", checks["l1"])
                self.assertNotIn("l2", checks)

    def test_findings_and_research_measurements(self):
        ws, ids = self.fill("research-archive")
        n = ids["note.txt"]
        B.set_rule(ws, [n], level="secondary-report", why="a summary by someone who was not there")
        report = self.check(ws, f"The study found that the family moved away in the winter [{n}#l1].\n")
        msg = basis_findings(report, "check")[0]["message"]
        self.assertIn("a finding, which only a study's own report shows", msg)
        B.set_rule(ws, [n], level="peer-reviewed", observed_by="self-report", why="a published survey of what parents reported")
        report = self.check(ws, f"The study found that the family moved away in the winter [{n}#l1].\n"
                                f"The family's move was measured in the winter [{n}#l1].\n")
        checks = {f["where"]: f["message"] for f in basis_findings(report, "check")}
        self.assertIn("never a self-report", checks["l1"])
        self.assertIn("a measurement", checks["l2"])

    def test_inferred_says_so(self):
        ws, ids = self.fill("court-matter")
        rec = R.create(ws, "fact", {"statement": "The house will be sold in the spring"}, recalled=True, why="worked out")
        B.set_rule(ws, [rec["id"]], level="inferred", why="worked out from the listing and the emails")
        report = self.check(ws, f"The house will be sold in the spring [{rec['id']}].\n"
                                f"The record suggests the house will be sold in the spring [{rec['id']}].\n")
        checks = {f["where"]: f["message"] for f in basis_findings(report, "check")}
        self.assertIn("say that it is inferred", checks["l1"])
        self.assertNotIn("l2", checks)

    # ------------------------------------------------------------------ what is not a reading of the source

    def law(self, ws):
        """A made-up statute, marked by subsection at the start of its lines, and a made-up opinion."""
        statute = self.base / "statute.txt"
        statute.write_text(
            "(999 ILCS 99/5) Sec. 5. Support.\n"
            "(a) The court decides whether an account opened before the marriage is separate property.\n"
            "(1) The guidelines shall be presumed correct in every case.\n"
            "(2) The court may depart from the guidelines after a hearing.\n"
            "(3) The court shall weigh any new job of either parent and whether it was taken for a fair reason.\n"
            "(b) Income may be estimated when the guidelines cannot be applied.\n", encoding="utf-8")
        opinion = self.base / "opinion.txt"
        opinion.write_text("In re Marriage of Example\n2099 IL 123456\n"
                           "¶ 12 We hold that all income counts in setting support, as the statute says.\n", encoding="utf-8")
        S.add_paths(ws, [statute, opinion])

    def basis_of(self, ws, text):
        return {f["where"]: f["message"] for f in basis_findings(self.check(ws, text), "check")}

    def test_a_partys_own_position_is_not_a_reading_of_what_it_cites(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.fill(profile)
                self.law(ws)
                found = self.basis_of(ws,
                    "The account opened before the marriage is one Petitioner contends is separate property under 999 ILCS 99/5(a).\n"
                    "The account opened before the marriage is separate property under 999 ILCS 99/5(a).\n")
                self.assertNotIn("l1", found, "an attributed position cites the statute for where it arises")
                self.assertIn("“whether”", found["l2"], "stated as settled, it drops the statute's whether")
                found = self.basis_of(ws, "The alleged account opened before the marriage is separate property under 999 ILCS 99/5(a).\n")
                self.assertIn("“whether”", found["l1"], "after an article, alleged is not anyone's position")

    def test_quoted_words_are_kept_and_a_quotation_is_compared_where_it_is(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.fill(profile)
                self.law(ws)
                found = self.basis_of(ws,
                    "In setting support, the Court weighs “any new job of either parent and whether it was taken for a fair "
                    "reason” under 999 ILCS 99/5(a)(3).\n"
                    "In setting support, the Court weighs any new job of either parent taken for a fair reason "
                    "under 999 ILCS 99/5(a)(3).\n")
                self.assertNotIn("l1", found, "the quotation holds the whether word for word")
                self.assertIn("“whether”", found["l2"])

    def test_a_case_cited_by_its_short_name_in_the_next_sentence_is_cited(self):
        ws, _ = self.fill("court-matter")
        self.law(ws)
        path = self.base / "short.txt"
        path.write_text("The Supreme Court has held that “all income counts in setting support.” Example, 2099 IL 123456, ¶ 12.\n"
                        "The court held that every bonus counts as income.\n", encoding="utf-8")
        report, _ = checkrun.run(ws, path, ["basis"])
        found = {f["where"]: f["message"] for f in basis_findings(report, "check")}
        self.assertNotIn("l1", found, "the sentence of citations after it is its citation")
        self.assertIn("cites nothing", found["l2"], "a ruling that cites nothing is still flagged")
        from collator import citations as C
        from collator import drafts as D

        draft = D.load(ws, report["draft"]["id"])
        passages = C.passages(ws, draft)
        self.assertEqual(len(passages), 2)
        self.assertEqual([c.name for c in passages[0].citations], ["2099 IL 123456"])
        ws_r, _ = self.fill("research-archive")
        self.law(ws_r)
        report, _ = checkrun.run(ws_r, path, ["basis"])
        self.assertEqual(basis_findings(report, "check"), [], "research has no ruling to weigh")

    def test_the_cited_subsection_not_the_whole_statute(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.fill(profile)
                self.law(ws)
                found = self.basis_of(ws,
                    "The guidelines “shall be presumed correct in every case,” and the court “may depart from "
                    "the guidelines” after a hearing under 999 ILCS 99/5(a).\n"
                    "Under 999 ILCS 99/5(a)(2), the court must depart from the guidelines after a hearing.\n")
                self.assertNotIn("l1", found, "its quotations are in (a), and it keeps their may")
                self.assertIn("“may”", found["l2"], "must for may is stronger than the subsection it cites")
                self.assertIn("“must”", found["l2"])
                self.assertNotIn("estimated", found["l2"], "(b) is not the subsection cited")

    def test_a_word_that_names_a_thing_and_a_citation_no_reader_knows(self):
        ws, _ = self.fill("court-matter")
        found = self.basis_of(ws,
            "The ordered amount rests on yearly pay of $90,000 (the March 2, 2099 Order, at 3).\n"
            "The parties signed the ordered schedule in writing.\n"
            "The court ordered support of $900 a month.\n")
        self.assertNotIn("l1", found, "an order named by its date in parentheses is a citation, and the ordered amount is a thing")
        self.assertNotIn("l2", found, "after an article, ordered names a thing, not the court's act")
        self.assertIn("cites nothing", found["l3"])

    # ------------------------------------------------------------------ the second opinion

    def test_the_second_reader_gets_labeled_results_rows_and_relevant_values(self):
        ws = W.init(self.base / "second-opinion-results", "research-archive")
        path = self.base / "results.csv"
        path.write_text("id,n,comparison,interval_label,estimate_pp,lower_pp,upper_pp,high,midpoint,low,observed_percent\n"
                        "A,153,headline,Central 95% fitted-model repeat range,0.078,0.030,0.120,107,34,12,62.5\n"
                        "B,153,other,Central 95% fitted-model repeat range,0.100,0.140,0.160,1,2,3,65\n")
        TB.add_table(ws, path, why="invented competing result rows")
        sent = []

        def transport(url, payload=None):
            if payload is None:
                return {"data": [{"id": "stand-in-model"}]}
            sent.append(payload["messages"][1]["content"])
            return {"choices": [{"message": {"content": '{"stronger": false}'}}]}

        correct = self.base / "correct.md"
        correct.write_text("Observed split was 107 high, 34 midpoint, 12 low [results/A].\n"
                           "Observed 62.5% [results/A].\n"
                           "Central 95% fitted-model repeat range: +0.030 to +0.120 percentage points [results/A].\n")
        report, _ = checkrun.run(ws, correct, ["figure", "basis"], {"second_opinion": {"transport": transport, "url": "http://localhost:1/v1"}})
        prompt = "\n".join(sent)
        for labeled in ("high: 107", "midpoint: 34", "low: 12", "comparison: headline", "lower_pp: 0.030", "upper_pp: 0.120"):
            self.assertIn(labeled, prompt)
        self.assertFalse([f for f in report["findings"] if f["check"] == "figure" and f["level"] == "check"], report["findings"])

        wrong = self.base / "wrong.md"
        wrong.write_text("Observed 65% [results/A].\n"
                         "Central 95% fitted-model repeat range: +0.140 to +0.120 percentage points [results/A].\n")
        wrong_report, _ = checkrun.run(ws, wrong, ["figure"])
        self.assertEqual({f["text"] for f in wrong_report["findings"] if f["level"] == "check"},
                         {"65%", "+0.140 percentage points"})

    def test_the_second_opinion_is_a_lead_and_never_sees_fenced_material(self):
        ws, ids = self.fill("court-matter")
        clinic = self.base / "clinic.txt"
        clinic.write_text("CLINIC\nThe patient kept every weekly appointment through June.\n", encoding="utf-8")
        S.add_paths(ws, [clinic], fences=["health"])
        c = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "clinic.txt")
        e = ids["email.txt"]
        sent = []

        def transport(url, payload=None):
            if payload is None:
                return {"data": [{"id": "stand-in-model"}]}
            sent.append(json.dumps(payload))
            return {"choices": [{"message": {"content": '{"stronger": true, "words": "closed", "why": "the email only proposes it"}'}}]}

        path = self.base / "letter.txt"
        path.write_text(f"Respondent closed the joint account at the bank [{e}#l2].\n"
                        f"The patient kept every weekly appointment through June [{c}#l2].\n", encoding="utf-8")
        report, md = checkrun.run(ws, path, ["basis", "privacy"], {"second_opinion": {"transport": transport, "url": "http://localhost:1/v1"}})
        leads = [f for f in report["findings"] if f.get("lead")]
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["level"], "check", "a model's finding is never a stop")
        self.assertIn("a local model's second opinion, a lead", leads[0]["message"])
        self.assertEqual(report["second_opinion"]["sent"], 1)
        self.assertEqual(report["second_opinion"]["not sent"], {"fenced": 1})
        self.assertTrue(sent and all("weekly appointment" not in p for p in sent), "fenced text never reaches the model")
        self.assertNotIn("transport", json.dumps(report["options"]), "the report keeps only plain settings")
        self.assertIn("Second opinion: stand-in-model", md.read_text(encoding="utf-8"))
        with self.assertRaises(Exception):
            checkrun.run(ws, path, ["basis"], {"second_opinion": {"url": "http://example.com/v1"}})  # not on this computer
        report, _ = checkrun.run(ws, path, ["basis"], {"second_opinion": {"url": "http://127.0.0.1:9/v1"}})
        self.assertTrue(report["second_opinion"]["errors"], "no model there: the checks stand, and the report says so")
        self.assertTrue(basis_findings(report, "check"))

    def test_chk20_privacy_span_blocks_second_opinion_and_resolver_keeps_out_local_fenced_basis(self):
        from checks import privacy

        ws, ids = self.fill("court-matter")
        privacy.add_terms(ws, ["Robin"])
        open_sid = ids["statement.txt"]
        # Add a health-fenced describing table setting basis on open statement.txt
        fenced_reg = self.base / "health_reg.csv"
        fenced_reg.write_text("id,path,kind\nH1,evidence/statement.txt,self\n", encoding="utf-8")
        TB.add_table(ws, fenced_reg, name="health_reg", base=self.base, fences=["health"], why="invented fenced registry")
        B.set_rule(ws, ["table:health_reg"], level="party-statement", observed_by="self-report", why="invented basis")

        sent = []

        def transport(url, payload=None):
            if payload is None:
                return {"data": [{"id": "stand-in-model"}]}
            sent.append(payload["messages"][1]["content"])
            return {"choices": [{"message": {"content": '{"stronger": false}'}}]}

        draft = self.base / "check20.txt"
        draft.write_text(
            f"Robin SSN 123-45-6789 card 4111-1111-1111-1111 agreed to exchange financial records [{open_sid}#l2].\n"
            f"The Bank closed the joint account on March 3, 2026 [{open_sid}#l2].\n",
            encoding="utf-8",
        )
        report, _ = checkrun.run(ws, draft, ["privacy", "basis"],
                                 {"second_opinion": {"transport": transport, "url": "http://localhost:1/v1"}})
        priv_stops = [f for f in report["findings"] if f["check"] == "privacy" and f["level"] == "stop"]
        self.assertEqual(len(priv_stops), 3, priv_stops)
        self.assertTrue(all(f.get("span") is not None for f in priv_stops), priv_stops)
        # citemap includes privacy findings on passage 1
        p1_findings = [report["findings"][k] for k in report["map"]["passages"][0]["findings"]]
        self.assertTrue(any(f["check"] == "privacy" for f in p1_findings), p1_findings)
        # second_opinion skipped the private passage and sent only the clean passage, WITHOUT the local-fenced basis
        self.assertEqual(report["second_opinion"]["not sent"].get("private"), 1, report["second_opinion"])
        self.assertEqual(report["second_opinion"]["sent"], 1, report["second_opinion"])
        self.assertEqual(len(sent), 1)
        self.assertNotIn("123-45-6789", sent[0])
        self.assertNotIn("4111-1111-1111-1111", sent[0])
        self.assertNotIn("Robin", sent[0])
        self.assertNotIn("party's own statement", sent[0])
        self.assertIn("its basis: not known", sent[0])


if __name__ == "__main__":
    unittest.main()
