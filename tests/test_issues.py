"""Slice 3: issues, the theories offered on them, what must hold for each, weighing, the gaps, and the
checks, on made-up records under both profiles. Nothing is ever scored."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import checkrun
from collator import issues as IS
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index

WORD = {"court-matter": "element", "research-archive": "prediction"}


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


class IssueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "bank.txt").write_text("The account was emptied on March 3, 2026.\nThe withdrawal paid the mortgage.\n",
                                            encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.base / "bank.txt"])
        sid = S.list_sources(ws)[0]["id"]
        issue = IS.add_issue(ws, "Was the March withdrawal spent on something unrelated to the household?", why="the question")
        a = IS.add_theory(ws, issue["id"], "It was spent outside the household", offered_by="one side", why="their answer")
        b = IS.add_theory(ws, issue["id"], "It paid a household debt", offered_by="the other side", why="the other answer")
        pa = IS.add_part(ws, a["id"], "The money went to a purpose unrelated to the household", why="what must hold")
        pb = IS.add_part(ws, b["id"], "The money paid a debt the household owed", why="what must hold")
        empty = IS.add_part(ws, b["id"], "The debt was due at the time", why="what must hold")
        return ws, sid, issue["id"], a["id"], b["id"], pa["id"], pb["id"], empty["id"]

    def test_theories_parts_weighing_and_gaps(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid, issue, a, b, pa, pb, empty = self.fill(profile)
                rel = IS.weigh(ws, f"{sid}#l2", pb, "for", why="the bank memo says mortgage",
                               quotes=[("The withdrawal paid the mortgage.", f"{sid}#l2")])
                self.assertEqual((rel["value"], rel["lead"]), ("for", False))
                with self.assertRaises(IS.IssueError):
                    IS.weigh(ws, f"{sid}#l2", pb, "probably", why="t")
                with self.assertRaises(IS.IssueError):
                    IS.weigh(ws, f"{sid}#l2", issue, "for", why="an issue is not weighed, its parts are")
                memory = R.create(ws, "figure", {"label": "Mortgage", "value": "1850", "unit": "USD"}, why="from memory", recalled=True)
                IS.weigh(ws, memory["id"], pa, "against", why="I remember the payment")
                v = IS.view(ws, issue)
                self.assertEqual(v["part_word"], WORD[profile])
                self.assertEqual([t["id"] for t in v["theories"]], [a, b])
                kinds = {(g["kind"], g["where"]) for g in v["gaps"]}
                self.assertIn(("empty part", empty), kinds)
                self.assertIn(("weak part", pa), kinds, "a part resting only on a recalled record is weak")
                self.assertIn(("one-sided", f"{sid}#l2"), kinds, "weighed on one theory, not looked at for its rival")
                self.assertNotIn("no rival", {k for k, _ in kinds})
                text = IS.as_text(v)
                self.assertIn(f"{WORD[profile].capitalize()} {pb}", text)
                self.assertNotRegex(text.lower(), r"score:?\s*\d|\d+\s+(for|against)\b", "no score, and no tally")
                page = IS.as_html(v, "Collator")
                self.assertNotIn("<script", page)
                self.assertIn("Nothing is added up", page)
                self.assertTrue(IS.as_csv(v).startswith("issue,theory,part,item,weighed"))

                IS.weigh(ws, f"{sid}#l2", pa, "against", why="the memo names the mortgage")
                v = IS.view(ws, issue)
                self.assertNotIn(("one-sided", f"{sid}#l2"), {(g["kind"], g["where"]) for g in v["gaps"]})

                alone = IS.add_issue(ws, "When did the account open?", why="a question with one answer so far")
                IS.add_theory(ws, alone["id"], "In 2019", why="the statement says so")
                self.assertIn("no rival", {g["kind"] for g in IS.view(ws, alone["id"])["gaps"]})
                self.assertEqual(R.verify_log(ws), [])

    def test_commands_leads_checks_and_drafts(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid, issue, a, b, pa, pb, empty = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = run(["weigh", f"{sid}#l1", pa, "unclear", "--why", "only the date"], {"COLLATOR_ASSISTANT": "1"})
                self.assertNotEqual(code, 0, "an assistant names a workspace like anyone; without one it fails")
                code, out = run(["weigh", f"{sid}#l1", pa, "unclear", "--why", "only the date", *w], {"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 0, out)
                self.assertIn("a lead until you confirm it", out)
                lead = out.split(":", 1)[0]
                self.assertTrue(RL.get(ws, lead)["lead"])
                code, out = run(["issue", "show", issue, "--html", str(self.base / f"i-{profile}.html"), *w])
                self.assertIn("a lead, not confirmed", out)
                self.assertNotIn("<script", (self.base / f"i-{profile}.html").read_text())
                run(["confirm", lead, "--why", "I read the line myself", *w])
                self.assertFalse(RL.get(ws, lead)["lead"])

                code, out = run(["check", "--all", "--quick", *w])
                self.assertIn("Issues: 1; with gaps: 1.", out)
                draft = self.base / f"brief-{profile}.txt"
                draft.write_text(f"The money paid a household debt [{b}].\n", encoding="utf-8")
                report, _ = checkrun.run(ws, draft, ["consistency"])
                found = [f for f in report["findings"] if f["check"] == "consistency"]
                self.assertEqual(len(found), 1, found)
                self.assertIn("whose issue has gaps", found[0]["message"])
                code, out = run(["issue", "list", *w])
                self.assertIn(issue, out)

    def test_an_issue_can_be_a_row_of_a_table(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"rows-{profile}", profile)
                (self.base / "issues.csv").write_text("id,question\nI1,Was the move in the children's interest?\n", encoding="utf-8")
                (self.base / "facts.csv").write_text("id,statement,issue\nF1,The school is closer,I1\nF2,The rent is lower,I1\n",
                                                     encoding="utf-8")
                TB.add_table(ws, self.base / "issues.csv", why="my issues")
                TB.add_table(ws, self.base / "facts.csv", schema={"links": [{"column": "issue", "type": "about", "table": "issues"}]},
                             why="my facts")
                t = IS.add_theory(ws, "issues/I1", "Yes: school and cost", why="my answer")
                part = IS.add_part(ws, t["id"], "The school is better placed", why="what must hold")
                IS.weigh(ws, "facts/F1", part["id"], "for", why="closer school")
                v = IS.view(ws, "issues/I1")
                self.assertEqual(v["question"], "Was the move in the children's interest?")
                self.assertEqual([x["item"] for x in v["not_weighed"]], ["facts/F2"], "about the issue, and weighed on nothing")
                kinds = {g["kind"] for g in v["gaps"]}
                self.assertTrue({"no rival", "not weighed"} <= kinds, kinds)

    def test_theory_and_part_composition_are_atomic_with_post_commit_hooks(self):
        from unittest.mock import patch

        ws = W.init(self.base / "atomic-issues", "court-matter")
        issue = IS.add_issue(ws, "Is the invented batch complete?", why="atomic test")
        hook_calls = []

        def hook(ws_, entries, by=None):
            hook_calls.append([e["op"] for e in entries])
            self.assertEqual([e["op"] for e in entries], ["create", "relate"])
            self.assertEqual({e["batch"]["start"] for e in entries}, {entries[0]["seq"]})
            with ws_.writing():
                pass

        with patch.object(R, "after_change", side_effect=hook):
            theory = IS.add_theory(ws, issue["id"], "The whole batch is present", why="atomic theory")
            part = IS.add_part(ws, theory["id"], "The relationship is required", why="atomic part")
        self.assertEqual(hook_calls, [["create", "relate"], ["create", "relate"]])
        self.assertGreater(theory["history"][0], 0)
        self.assertEqual(part["type"], "part")
        self.assertEqual(R.verify_log(ws), [])

        for operation in (
                lambda: IS.add_theory(ws, issue["id"], "No orphan theory", why="injected failure"),
                lambda: IS.add_part(ws, theory["id"], "No orphan part", why="injected failure")):
            before = ws.records_log.read_bytes()
            ids_before = set(R.replay(ws))
            with patch.object(RL, "relate", side_effect=IS.IssueError("injected relationship failure")), \
                    patch.object(R, "after_change") as after:
                with self.assertRaises(IS.IssueError):
                    operation()
                after.assert_not_called()
            self.assertEqual(ws.records_log.read_bytes(), before)
            self.assertEqual(set(R.replay(ws)), ids_before)

        before = ws.records_log.read_bytes()
        with patch.object(R, "_append_batch", side_effect=OSError("injected append failure")):
            with self.assertRaises(OSError):
                IS.add_part(ws, theory["id"], "No append orphan", why="injected append failure")
        self.assertEqual(ws.records_log.read_bytes(), before)

        secret = IS.add_issue(ws, "Fenced atomic target", why="fenced target")
        R.set_fences(ws, secret["id"], ["minor"], why="fence target")
        before = ws.records_log.read_bytes()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaises(RL.RelationError):
                IS.add_theory(ws, secret["id"], "Refused orphan", why="fenced refusal")
        self.assertEqual(ws.records_log.read_bytes(), before)

    def test_issue_csv_neutralizes_formula_cells(self):
        import csv

        dangerous = ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1+1", "\r=1+1", "  =1+1", "\n+cmd")
        weighed = [{"item": "rec-0001", "value": "for", "status": "recorded", "lead": False,
                    "by": "invented", "why": payload} for payload in dangerous]
        view = {"issue": "issues/A", "theories": [{"id": "rec-0002", "weighed": [],
                "parts": [{"id": "rec-0003", "weighed": weighed}]}], "not_weighed": []}
        rows = list(csv.DictReader(io.StringIO(IS.as_csv(view))))
        self.assertEqual([row["why"] for row in rows], ["'" + payload for payload in dangerous])

    def test_fenced_root_issues_are_missing_to_direct_views_and_counted_in_lists(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"root-fences-{profile}", profile)
                fence = "minor" if profile == "court-matter" else "identifying"
                open_issue = IS.add_issue(ws, "Open invented question", why="open root")
                secret_issue = IS.add_issue(ws, "SecretZinniaQuestion", why="secret root", note="SecretZinniaField")
                R.set_fences(ws, secret_issue["id"], [fence], why="fence root issue")
                table = self.base / f"root-issues-{profile}.csv"
                table.write_text("id,question,status\nOPEN,Open table question,live\nSECRET,SecretZinniaTableQuestion,SecretZinniaStatus\n",
                                 encoding="utf-8")
                TB.add_table(ws, table, name="issues", why="issue table roots")
                R.set_fences(ws, "issues/SECRET", [fence], why="fence table root")
                RL.relate(ws, "about", open_issue["id"], secret_issue["id"], why="open child of hidden root")

                visible = IS.issues(ws, exclude_ai=True)
                self.assertNotIn(secret_issue["id"], visible)
                self.assertNotIn("issues/SECRET", visible)
                tree_dump = json.dumps(IS.tree(ws, exclude_ai=True))
                for secret in (secret_issue["id"], "issues/SECRET", "SecretZinniaQuestion", "SecretZinniaTableQuestion"):
                    self.assertNotIn(secret, tree_dump)
                for target in (secret_issue["id"], "issues/SECRET"):
                    with self.assertRaises(IS.IssueError) as hidden:
                        IS.view(ws, target, exclude_ai=True)
                    with self.assertRaises(IS.IssueError) as missing:
                        IS.view(ws, "rec-9999", exclude_ai=True)
                    self.assertEqual(str(hidden.exception).replace(target, "ISSUE"),
                                     str(missing.exception).replace("rec-9999", "ISSUE"))
                    self.assertEqual(IS.view(ws, target)["issue"], target)

                code, out = run(["issue", "list", "-w", str(ws.root)], {"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 0, out)
                self.assertIn("2 issues fenced from AI not shown", out)
                for secret in (secret_issue["id"], "issues/SECRET", "SecretZinniaQuestion", "SecretZinniaField",
                               "SecretZinniaTableQuestion", "SecretZinniaStatus"):
                    self.assertNotIn(secret, out)
                code, missing_out = run(["issue", "show", "rec-9999", "-w", str(ws.root)], {"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 2, missing_out)
                for target in (secret_issue["id"], "issues/SECRET"):
                    code, hidden_out = run(["issue", "show", target, "-w", str(ws.root)], {"COLLATOR_ASSISTANT": "1"})
                    self.assertEqual(code, 2, hidden_out)
                    self.assertEqual(hidden_out.replace(target, "ISSUE"), missing_out.replace("rec-9999", "ISSUE"))

    def test_fenced_items_are_kept_from_an_assistant(self):
        ws, sid, issue, a, b, pa, pb, empty = self.fill("court-matter")
        secret = self.base / "private.txt"
        secret.write_text("A privileged note about the mortgage.\n", encoding="utf-8")
        S.add_paths(ws, [secret], fences=[fence_for_index(ws.profile)])
        hidden = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "private.txt")
        IS.weigh(ws, hidden, pb, "for", why="counsel's note")
        self.assertIn(hidden, [w["item"] for w in IS.view(ws, issue)["theories"][1]["parts"][0]["weighed"]])
        shown = IS.view(ws, issue, exclude_ai=True)
        self.assertNotIn(hidden, json.dumps(shown), "an assistant sees nothing of a fenced item")


if __name__ == "__main__":
    unittest.main()


class IssueTableTests(unittest.TestCase):
    """An issues table's rows are issues before any theory, with their own fields and their sub-issues."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_rows_of_an_issues_table(self):
        ws = W.init(self.base / "ws", "court-matter")
        (self.base / "issues.csv").write_text(
            "id,title,status,forum,statute,note\n"
            "PROPERTY,How is the marital property divided?,live,circuit court,750 ILCS 5/503,lead with the house\n"
            "SUPPORT,Is support modified?,reserved,circuit court,750 ILCS 5/510,\n", encoding="utf-8")
        (self.base / "estate.csv").write_text("id,item\nE1,Who keeps the house?\nE2,Who keeps the car?\n", encoding="utf-8")
        TB.add_table(ws, self.base / "issues.csv", why="made-up issues")
        TB.add_table(ws, self.base / "estate.csv", schema={"issues": True}, why="made-up estate items")
        for e in ("estate/E1", "estate/E2"):
            RL.relate(ws, "about", e, "issues/PROPERTY", why="made-up")
        self.assertEqual(IS.tree(ws), [("issues/PROPERTY", ["estate/E1", "estate/E2"]), ("issues/SUPPORT", [])])
        v = IS.view(ws, "issues/PROPERTY")
        self.assertEqual(v["question"], "How is the marital property divided?")
        self.assertEqual(dict(v["fields"]), {"status": "live", "forum": "circuit court", "statute": "750 ILCS 5/503", "note": "lead with the house"})
        self.assertEqual([x["item"] for x in v["sub_issues"]], ["estate/E1", "estate/E2"])
        self.assertEqual(v["not_weighed"], [], "a sub-issue is listed as one, not as an item nothing weighs")
        self.assertEqual([p["item"] for p in IS.view(ws, "estate/E1")["part_of"]], ["issues/PROPERTY"])
        text = IS.as_text(v)
        self.assertIn("status: live", text)
        self.assertIn("Sub-issues (2):", text)
        code, out = run(["issue", "list", "-w", str(ws.root)])
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("issues/PROPERTY") and "[live]" in lines[0], out)
        self.assertTrue(lines[1].startswith("    estate/E1"), out)
        self.assertIn("[reserved]", lines[3])
