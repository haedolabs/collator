"""Audiences and statements: what each audience was told, a correction owed until it is made, and fences that
follow the audience, on made-up drafts under both profiles."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import checkrun
from collator import records as R
from collator import sources as S
from collator import statements as ST
from collator import workspace as W
from collator.cli import main
from collator.receipts import list_receipts

from _helpers import PROFILES, TempCache

AUDIENCES = {"court-matter": ("court", "opposing-counsel", "evaluator", "press"),
             "research-archive": ("journal", "registry", "funder", "press")}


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


def found(report, check, level):
    return [f for f in report["findings"] if f["check"] == check and f["level"] == level]


class AudienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        ev = self.base / "evidence"
        ev.mkdir()
        (ev / "ledger.txt").write_text("EXAMPLE LEDGER\nThe closing balance was $4,250 on March 3, 2026.\n"
                                       "The account was opened on January 5, 2020.\n", encoding="utf-8")
        self.evidence = ev

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.evidence])
        sid = S.list_sources(ws)[0]["id"]
        return ws, sid

    def draft(self, name, text):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return path

    def send(self, ws, path, to, on=None):
        """Checks a draft for these audiences and seals it as sent."""
        w = ["-w", str(ws.root)]
        code, out = run(["check", str(path), *[x for a in to for x in ("--to", a)], "--seal",
                         *(["--sent-on", on] if on else []), "--checks", "audience", *w])
        self.assertIn("Recorded as sent to", out)
        return out

    # ------------------------------------------------------------------ declaring who it is for

    def test_a_draft_says_who_it_is_for(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.fill(profile)
                first = AUDIENCES[profile][0]
                path = self.draft(f"a-{profile}.txt", f"The closing balance was $4,250 [{sid}#l2].\n")
                code, out = run(["check", str(path), "--to", "nobody-at-all", "-w", str(ws.root)])
                self.assertEqual(code, 2, out)
                self.assertIn("is not an audience here", out)
                report, _ = checkrun.run(ws, path, ["audience"], {"audiences": [first.upper()]})
                self.assertEqual(report["audiences"], [first], "named as the profile names it")
                md = self.draft(f"b-{profile}.md", f"---\ntitle: A letter\naudience: {first}, press\n---\n"
                                                   f"The closing balance was $4,250 [{sid}#l2].\n")
                report, path_md = checkrun.run(ws, md, ["audience"])
                self.assertEqual(report["audiences"], [first, "press"], "the front matter says who it is for")
                self.assertIn(f"- For: {first}, press", path_md.read_text(encoding="utf-8"))
                report, _ = checkrun.run(ws, path, ["audience"])
                self.assertEqual(found(report, "audience", "check"), [], "with no audience, nothing to compare")

    # ------------------------------------------------------------------ sent, told, owed

    def test_statements_are_recorded_when_sent_and_a_correction_is_owed_until_made(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.fill(profile)
                a, b, other, press = AUDIENCES[profile]
                w = ["-w", str(ws.root)]
                one = self.draft(f"one-{profile}.txt", f"The closing balance was $4,500 [{sid}#l2].\n"
                                                       f"The account was opened on January 5, 2020 [{sid}#l3].\n")
                self.send(ws, one, [a, b], on="2026-04-01")
                ledger = ST.Ledger(ws)
                told = ledger.told(a)
                self.assertEqual(len(told), 2)
                self.assertEqual({s["on"] for s in told}, {"2026-04-01"})
                wrong = next(s for s in told if "$4,500" in s["text"])
                self.assertEqual(wrong["values"][0]["value"], "4500")
                receipt = list_receipts(ws)[-1][0]
                self.assertEqual(receipt["sent"], {"to": [a, b], "on": "2026-04-01"})
                code, out = run(["said", "--to", a, *w])
                self.assertIn(wrong["id"], out)
                self.assertIn(f"{a}: stands", out)

                # a quiet change: the same item, a different figure, nothing marked
                two = self.draft(f"two-{profile}.txt", f"The closing balance was $4,250 [{sid}#l2].\n")
                report, _ = checkrun.run(ws, two, ["audience"], {"audiences": [a]})
                quiet = found(report, "audience", "check")
                self.assertEqual(len(quiet), 1, quiet)
                self.assertIn(f"{a} was told $4,500 on 2026-04-01", quiet[0]["message"])
                self.assertIn(f"collator said wrong {wrong['id']}", quiet[0]["message"])

                # marked wrong: a correction is owed to both audiences
                code, out = run(["said", "wrong", wrong["id"], *w])
                self.assertNotEqual(code, 0, "a reason is required")
                code, out = run(["said", "wrong", wrong["id"], "--why", "the ledger shows $4,250", *w])
                self.assertEqual(code, 0, out)
                self.assertEqual({o["audience"] for o in ST.Ledger(ws).owed()}, {a, b})
                repeat = self.draft(f"repeat-{profile}.txt", f"The closing balance was $4,500 [{sid}#l2].\n")
                report, _ = checkrun.run(ws, repeat, ["audience"], {"audiences": [a]})
                stop = found(report, "audience", "stop")
                self.assertEqual(len(stop), 1)
                self.assertIn("marked wrong", stop[0]["message"])
                self.assertIn("the ledger shows $4,250", stop[0]["message"])
                owed = [f for f in found(report, "audience", "check") if f["where"] == "the draft"]
                self.assertEqual(len(owed), 1, "the draft is told what it owes")
                report, _ = checkrun.run(ws, two, ["audience"], {"audiences": [a]})
                self.assertIn("corrects what", found(report, "audience", "ok")[0]["message"])
                self.assertEqual(found(report, "audience", "check"), [], "it makes the correction it owes")

                # sent to one audience: owed to the other until it is told too
                self.send(ws, two, [a], on="2026-04-15")
                self.assertEqual([o["audience"] for o in ST.Ledger(ws).owed()], [b])
                code, out = run(["owed", *w])
                self.assertEqual(code, 1, "something is owed")
                self.assertIn(f"Owed to {b} (1):", out)
                self.assertNotIn(f"Owed to {a}", out)
                code, out = run(["owed", "--to", a, *w])
                self.assertEqual(code, 0, out)
                self.assertIn(f"No correction is owed to {a}", out)
                code, out = run(["said", "corrected", wrong["id"], "--to", b, "--why", "told at the meeting on 20 April", *w])
                self.assertEqual(code, 0, out)
                self.assertEqual(ST.Ledger(ws).owed(), [])
                code, out = run(["said", "--to", a, *w])
                self.assertIn("corrected by stm-", out)
                self.assertEqual(R.verify_log(ws), [])

    def test_what_one_audience_hears_does_not_drift_from_another(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.fill(profile)
                a, _, other, _ = AUDIENCES[profile]
                self.send(ws, self.draft(f"to-a-{profile}.txt", f"The closing balance was $4,250 [{sid}#l2].\n"), [a])
                drift = self.draft(f"to-other-{profile}.txt", f"The closing balance was $4,800 [{sid}#l2].\n")
                report, _ = checkrun.run(ws, drift, ["audience"], {"audiences": [other]})
                msgs = [f["message"] for f in found(report, "audience", "check")]
                self.assertTrue(any(m.startswith(f"differs from what {a} was told") for m in msgs), msgs)
                same = self.draft(f"same-{profile}.txt", f"As before, the closing balance was $4,250 [{sid}#l2].\n")
                report, _ = checkrun.run(ws, same, ["audience"], {"audiences": [a]})
                self.assertEqual(found(report, "audience", "check"), [])
                self.assertIn(f"as {a} was told", found(report, "audience", "ok")[0]["message"])

    def test_a_statement_made_elsewhere_and_what_to_look_at(self):
        ws, sid = self.fill("court-matter")
        w = ["-w", str(ws.root)]
        rec = R.create(ws, "figure", {"label": "Closing balance", "value": "4250", "unit": "USD"},
                       [("The closing balance was $4,250 on March 3, 2026.", f"{sid}#l2")], why="the ledger")
        code, out = run(["said", "add", "--to", "evaluator", "--on", "2026-02-10", "--text",
                         "I told the evaluator the closing balance was $4,250.", "--about", rec["id"], *w])
        self.assertNotEqual(code, 0, "a reason is required")
        code, out = run(["said", "add", "--to", "evaluator", "--on", "2026-02-10", "--text",
                         "I told the evaluator the closing balance was $4,250.", "--about", rec["id"], "--why", "said at the interview", *w])
        self.assertEqual(code, 0, out)
        self.assertIn("told evaluator on 2026-02-10", out)
        self.assertEqual(run(["said", "add", "--to", "evaluator", "--on", "2026-02", "--text", "x y z", "--why", "w", *w])[0], 2,
                         "a statement is made on a day")
        R.update(ws, rec["id"], {"value": "4200"}, why="the ledger was misread")
        review = ST.Ledger(ws).review()
        self.assertEqual(len(review), 1)
        self.assertIn("changed after it was cited", review[0]["why"])
        code, out = run(["owed", *w])
        self.assertEqual(code, 0, "nothing is owed until a person marks it wrong")
        self.assertIn("To look at (1):", out)
        code, out = run(["said", "--about", rec["id"], "--json", *w])
        data = json.loads(out)["statements"]
        self.assertEqual(data[0]["state"], {"evaluator": "standing"})

    def test_told_otherwise_later_without_a_mark_is_listed_to_look_at(self):
        ws, sid = self.fill("research-archive")
        self.send(ws, self.draft("v1.txt", f"The closing balance was $4,250 [{sid}#l2].\n"), ["journal"], on="2026-01-02")
        self.send(ws, self.draft("v2.txt", f"The closing balance was $4,300 [{sid}#l2].\n"), ["journal"], on="2026-02-02")
        review = ST.Ledger(ws).review("journal")
        self.assertEqual(len(review), 1)
        self.assertIn("was told otherwise on 2026-02-02", review[0]["why"])

    def test_audiences_can_be_added(self):
        ws, sid = self.fill("court-matter")
        w = ["-w", str(ws.root)]
        code, out = run(["audiences", "add", "school", "--description", "The children's school.", "--why", "a letter to the school", *w])
        self.assertEqual(code, 0, out)
        code, out = run(["audiences", *w])
        self.assertIn("school: The children's school.", out)
        self.assertEqual(run(["audiences", "add", "school", "--why", "again", *w])[0], 2)
        self.send(ws, self.draft("school.txt", f"The closing balance was $4,250 [{sid}#l2].\n"), ["school"])
        code, out = run(["audiences", *w])
        self.assertIn("Told 1 statements", out)

    # ------------------------------------------------------------------ fences by audience

    def test_fences_follow_the_audience(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"fenced-{profile}", profile)
                w = ["-w", str(ws.root)]
                clinic = self.base / f"clinic-{profile}.txt"
                clinic.write_text("CLINIC NOTE\nThe patient kept every weekly appointment through June.\n", encoding="utf-8")
                S.add_paths(ws, [clinic], fences=["health"])
                sid = S.list_sources(ws)[0]["id"]
                a, _, allowed, press = AUDIENCES[profile]
                path = self.draft(f"letter-{profile}.txt",
                                  f"The clinic wrote that “The patient kept every weekly appointment through June” [{sid}#l2].\n")
                report, _ = checkrun.run(ws, path, ["quote", "audience"], {"audiences": [allowed]})
                stops = found(report, "privacy", "stop")
                self.assertEqual(len(stops), 2, "the quotation and the citation")
                self.assertTrue(any(f"from {allowed}" in f["message"] for f in stops))
                code, out = run(["fences", "health", "--allow-to", allowed, "--why", "asked for the treatment records", *w],
                                {"COLLATOR_ASSISTANT": "1"})
                self.assertNotEqual(code, 0, "an assistant cannot open a fence")
                code, out = run(["fences", "health", "--allow-to", allowed, "--why", "asked for the treatment records", *w])
                self.assertEqual(code, 0, out)
                self.assertIn(f"allowed to {allowed}", out)
                ws = W.open_workspace(ws.root)
                report, _ = checkrun.run(ws, path, ["quote", "audience"], {"audiences": [allowed]})
                self.assertEqual(found(report, "privacy", "stop"), [], "allowed to this audience")
                report, _ = checkrun.run(ws, path, ["quote", "audience"], {"audiences": [a]})
                self.assertEqual(len(found(report, "privacy", "stop")), 2, "still kept from another")
                report, _ = checkrun.run(ws, path, ["quote"])
                self.assertEqual(len(found(report, "privacy", "stop")), 1, "and from exports, with no audience named")
                entry = [e for e in R.read_log(ws) if e["op"] == "fence_policy"][-1]
                self.assertEqual((entry["allowed_to"], entry["why"]), ([allowed], "asked for the treatment records"))
                # a fence that keeps nothing out of exports, kept from one audience by name
                notes = self.base / f"notes-{profile}.txt"
                notes.write_text("My own notes on the timeline of the account.\n", encoding="utf-8")
                S.add_paths(ws, [notes], fences=["notes"])
                nid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == notes.name)
                talk = self.draft(f"talk-{profile}.txt", f"The timeline of the account is set out in my notes [{nid}#l1].\n")
                report, _ = checkrun.run(ws, talk, ["audience"], {"audiences": [press]})
                self.assertEqual(found(report, "privacy", "stop"), [])
                code, out = run(["fences", "notes", "--keep-from", press, "--why", "nothing of mine goes to reporters", *w])
                self.assertEqual(code, 0, out)
                ws = W.open_workspace(ws.root)
                report, _ = checkrun.run(ws, talk, ["audience"], {"audiences": [press]})
                self.assertEqual(len(found(report, "privacy", "stop")), 1)
                code, out = run(["fences", "notes", "--default-for", press, "--why", "back as it was", *w])
                self.assertEqual(code, 0, out)
                self.assertNotIn("kept from", out)
                self.assertEqual(R.verify_log(ws), [])

    # ------------------------------------------------------------------ the consistency check's part

    def test_said_before_leaves_sent_drafts_to_the_audience_check(self):
        ws, sid = self.fill("court-matter")
        self.send(ws, self.draft("filed.txt", "The closing balance at the bank was $4,250 in March.\n"), ["court"])
        later = self.draft("later.txt", "The closing balance at the bank was $4,800 in March.\n")
        report, _ = checkrun.run(ws, later, ["consistency", "audience"], {"audiences": ["court"]})
        self.assertEqual(found(report, "consistency", "check"), [], "not twice")
        self.assertEqual(len(found(report, "audience", "check")), 1, "named by audience instead")
        report, _ = checkrun.run(ws, later, ["consistency", "audience"])
        self.assertEqual(len(found(report, "consistency", "check")), 1, "with no audience, said before as it was")

    def test_chk49_count_units_scale_points_precision_and_cited_contradictions(self):
        from checks import consistency as CS

        ws, sid = self.fill("court-matter")
        w = ["-w", str(ws.root)]
        # (1) 6 months marked wrong -> 6 years corrects it instead of audience:stop, and consistency catches it
        d_mo = self.draft("months.txt", f"The waiting period before the closing hearing lasted 6 months [{sid}#l2].\n")
        self.send(ws, d_mo, ["court"], on="2026-04-01")
        st = ST.Ledger(ws).told("court")[0]
        code, out = run(["said", "wrong", st["id"], "--why", "it was 6 years, not 6 months", *w])
        self.assertEqual(code, 0, out)
        d_yr = self.draft("years.txt", f"The waiting period before the closing hearing lasted 6 years [{sid}#l2].\n")
        rep_aud, _ = checkrun.run(ws, d_yr, ["audience"], {"audiences": ["court"]})
        self.assertEqual(found(rep_aud, "audience", "stop"), [], rep_aud["findings"])
        self.assertTrue(any("corrects what court was told" in f["message"] for f in found(rep_aud, "audience", "ok")))
        rep_con, _ = checkrun.run(ws, d_yr, ["consistency"])
        self.assertEqual(len(found(rep_con, "consistency", "check")), 1, rep_con["findings"])

        # (2) scale_points vs percentage_points must compare as "changed", never "same"
        _, v_pp = ST._shape("The shift was +0.250 percentage points.")
        _, v_sp = ST._shape("The shift was +0.250 scale points.")
        rel = ST.relation(
            {"text": "The shift was +0.250 scale points.", "items": [], "values": v_sp},
            {"text": "The shift was +0.250 percentage points.", "items": [], "values": v_pp},
        )
        self.assertEqual(rel, "changed")

        # (3) -0 == 0 and >28-digit decimals are not truncated via normalize()
        self.assertEqual(CS._shape("$0.00")[1], CS._shape("-$0.00")[1])
        self.assertEqual(ST._shape("$0.00")[1][0]["value"], ST._shape("-$0.00")[1][0]["value"])
        self.assertNotEqual(
            CS._shape("r = 0.12345678901234567890123456789012345")[1],
            CS._shape("r = 0.12345678901234567890123456789012346")[1],
        )
        self.assertNotEqual(
            ST._shape("r = 0.12345678901234567890123456789012345")[1][0]["value"],
            ST._shape("r = 0.12345678901234567890123456789012346")[1][0]["value"],
        )

        # (4) Short cited contradiction must be detected by consistency
        d_c1 = self.draft("cited1.txt", f"The balance was $4,250 [{sid}#l2].\n")
        code, out = run(["check", str(d_c1), "--seal", "--checks", "citation", *w])
        self.assertEqual(code, 0, out)
        d_c2 = self.draft("cited2.txt", f"The balance was $9,999 [{sid}#l2].\n")
        rep_c, _ = checkrun.run(ws, d_c2, ["consistency"])
        self.assertEqual(len(found(rep_c, "consistency", "check")), 1, rep_c["findings"])

    def test_chk54_resealing_same_draft_for_second_audience_preserves_first_audience(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.fill(profile)
                a, b, _, _ = AUDIENCES[profile]
                w = ["-w", str(ws.root)]
                letter = self.draft(f"same_letter-{profile}.txt", f"The closing balance was $4,250 [{sid}#l2].\n")
                self.send(ws, letter, [a], on="2026-04-01")
                first_told = ST.Ledger(ws).told(a)
                self.assertEqual(len(first_told), 1)
                code, out = run(["said", "wrong", first_told[0]["id"], "--why", "needs update", *w])
                self.assertEqual(code, 0, out)

                self.send(ws, letter, [b], on="2026-04-08")
                ledger = ST.Ledger(ws)
                self.assertEqual(len(ledger.told(a)), 1, "first audience delivery must remain in ledger")
                self.assertEqual(len(ledger.told(b)), 1, "second audience delivery must also be in ledger")
                self.assertEqual(ledger.told(a)[0]["on"], "2026-04-01")
                self.assertEqual(ledger.told(b)[0]["on"], "2026-04-08")
                self.assertEqual([o["audience"] for o in ledger.owed()], [a], "owed correction to first audience must persist")


if __name__ == "__main__":
    unittest.main()
