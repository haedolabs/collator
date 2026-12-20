"""The brief: where things stand, made from the record, within a size limit, most important first, each line with
where it comes from, for a person or an assistant, on made-up records under both profiles."""
import contextlib
import io
import json
import mailbox
import os
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

from checks import privacy

from collator import brief as B
from collator import mcp
from collator import obligations as O
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI, not out of search
NOTE = {"court-matter": ("event", "what", "date"), "research-archive": ("statement", "said", "recorded_on")}
TITLES = ["## Overdue", "## Next 14 days", "## Handling rules", "## Core", "## Waiting on a person", "## Coverage"]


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


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("ORDER\nThe pickup, moved to Friday at five.\nThe party shall file the report.\n",
                                             encoding="utf-8")
        (self.base / "kid.txt").write_text("Notes about the child at school.\n", encoding="utf-8")
        (self.base / "never-repeat.csv").write_text("pattern,instead\nnever paid,paid late twice\n", encoding="utf-8")
        box = mailbox.mbox(str(self.base / "mail.mbox"))
        m = EmailMessage()
        m["From"], m["To"], m["Date"], m["Subject"] = "pat@example.test", "sam@example.test", "Mon, 02 Mar 2026 09:00:00 -0600", "x"
        m.set_content("A made-up message.")
        box.add(m)
        box.flush()
        box.close()
        self.saved_today = os.environ.get("COLLATOR_TODAY")
        os.environ["COLLATOR_TODAY"] = "2026-03-20"

    def tearDown(self):
        if self.saved_today is None:
            os.environ.pop("COLLATOR_TODAY", None)
        else:
            os.environ["COLLATOR_TODAY"] = self.saved_today
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
        kid = S.add_paths(ws, [self.base / "kid.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
        S.add_paths(ws, [self.base / "mail.mbox"])
        TB.add_table(ws, self.base / "never-repeat.csv", schema={"never_repeat": True}, why="what not to say again")
        privacy.add_terms(ws, ["Robin Example"])
        rtype, main_field, date_field = NOTE[profile]
        O.add(ws, "File the report", "on 2026-03-10", owed_by="the party",
              quotes=[("The party shall file the report.", f"{order}#l3")], why="the order")  # overdue
        R.create(ws, "deadline", {O._deadline_fields(ws)["due"]: "2026-03-25", "what": "Send the list"}, why="made-up")
        same = R.create(ws, rtype, {main_field: "Pickup moved", date_field: "2026-03-02"},
                        [("the pickup moved to Friday at five", f"{order}#l2")], why="same words")
        missing = R.create(ws, rtype, {main_field: "A quote not there", date_field: "2026-03-03"},
                           [("words that are not in the order", f"{order}#l2")], why="not found")
        R.flag(ws, missing["id"], "contested", True, why="disputed")
        child = R.create(ws, rtype, {main_field: "Child at school", date_field: "2026-03-04"},
                         [("Notes about the child at school.", f"{kid}#l1")], why="fenced")
        RL.relate(ws, "labeled", same["id"], RL.label("core"), why="it matters most")
        RL.relate(ws, "labeled", child["id"], RL.label("core"), why="it matters too")
        RL.relate(ws, "about", same["id"], missing["id"], why="a model thought so", made="model")
        return ws, {"same": same["id"], "missing": missing["id"], "child": child["id"]}

    def test_the_brief_for_a_person(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                text = B.brief(ws)
                at = [text.index(t) for t in TITLES]
                self.assertEqual(at, sorted(at), "most important first, every section in its place")
                self.assertIn("2026-03-10 Tue (10 days ago): File the report, the party", text)
                self.assertIn("2026-03-25 Wed (in 5 days): Send the list", text)
                self.assertIn(f"— {ids['same']}", text, "each line ends with where it comes from")
                self.assertIn("never repeat “never paid”; say instead “paid late twice” — never-repeat/1", text)
                self.assertIn("1 private term(s)", text)
                self.assertNotIn("Robin Example", text, "a private term is counted, never shown")
                self.assertIn(f"confirm quote 1: the same words, not word for word", text)
                self.assertIn(f"correct quote 1: not found at", text)
                self.assertIn(f"contested: A quote not there — {ids['missing']}", text)
                self.assertIn("suggested by a model", text)
                self.assertIn("Child at school", text, "the person sees what is fenced from AI")
                self.assertIn(f"fence {AI_FENCE[profile]} (1 source(s))", text)
                self.assertIn("email 2026-03-02 to 2026-03-02 (1 message)", text)
                self.assertIn("no gaps are recorded", text)
                self.assertLessEqual(len(text), B.DEFAULT_LIMIT)

    def test_the_brief_for_an_assistant(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                text = B.brief(ws, "assistant")
                self.assertIn("For an AI assistant", text)
                self.assertNotIn("Child at school", text, "what is fenced from AI is left out")
                self.assertNotIn(ids["child"], text)
                code, out = run(["brief", "-w", str(ws.root)], env={"COLLATOR_ASSISTANT": "1"})
                self.assertIn("For an AI assistant", out, "assistant mode always gets the assistant's brief")
                self.assertNotIn("Child at school", out)

                def call(i, name, args):
                    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}

                out = io.StringIO()
                mcp.serve(ws, io.StringIO("\n".join(json.dumps(m) for m in [call(1, "brief", {}), call(2, "coverage", {})]) + "\n"), out)
                replies = {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}
                brief_text = replies[1]["result"]["content"][0]["text"]
                self.assertIn("# Collator brief", brief_text)
                self.assertNotIn("Child at school", brief_text)
                self.assertIn("email 2026-03-02 to 2026-03-02", replies[2]["result"]["content"][0]["text"])

    def test_the_limit_keeps_every_section(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.fill(profile)
                text = B.brief(ws, limit=1400)
                self.assertLessEqual(len(text), 1400)
                for t in TITLES:
                    self.assertIn(t, text, "a brief cut at its limit still says every section is there")
                self.assertIn("… and", text, "what did not fit is counted")
                tiny = B.brief(ws, limit=300)
                self.assertLessEqual(len(tiny), 300)
                self.assertIn("cut at 300 characters", tiny)

    def test_from_the_first_day(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"new-{profile}", profile)
                agents = (ws.root / "AGENTS.md").read_text(encoding="utf-8")
                self.assertIn("collator brief", agents)
                self.assertIn("collator coverage", agents)
                settings = json.loads((ws.root / ".claude" / "settings.json").read_text(encoding="utf-8"))
                hook = settings["hooks"]["SessionStart"][0]["hooks"][0]
                self.assertIn("brief --for assistant", hook["command"])
                self.assertIn(str(ws.root), hook["command"])
                text = B.brief(ws)
                for t in TITLES:
                    self.assertIn(t, text, "an empty workspace has its brief too")
                self.assertIn("nothing is marked core", text)
                code, out = run(["brief", "--to", str(self.base / f"brief-{profile}.md"), "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertTrue((self.base / f"brief-{profile}.md").read_text(encoding="utf-8").startswith("# Collator brief"))
                code, out = run(["brief", "--json", "-w", str(ws.root)])
                self.assertEqual([s["key"] for s in json.loads(out)["sections"]],
                                 ["overdue", "upcoming", "rules", "core", "waiting", "coverage"])

    def test_a_failing_section_says_so(self):
        ws, _ = self.fill("court-matter")
        real = B._core_section

        def broken(*a, **kw):
            raise RuntimeError("made-up failure")

        B._core_section = broken
        try:
            text = B.brief(ws)
        finally:
            B._core_section = real
        self.assertIn("A section could not be made", text)
        self.assertIn("made-up failure", text)
        self.assertIn("## Coverage", text, "the other sections are still there")

    def test_assistant_brief_withholds_fenced_leads_contacts_and_deadline_rules(self):
        from collator import deadlines as D

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                ai_fence = AI_FENCE[profile]

                # AI-fenced searchable table linked by a model lead.
                school = self.base / f"school_log-{profile}.csv"
                school.write_text("id,what\nS1,Nurse note about child\n", encoding="utf-8")
                TB.add_table(ws, school, name="school_log", schema={"id": "id"}, fences=[ai_fence], why="fenced table")
                lead = RL.relate(ws, "same_as", "school_log/S1", ids["same"], made="model", why="model lead")

                # AI-fenced contact table matching pat@example.test in mail.mbox.
                secret_people = self.base / f"secret_people-{profile}.csv"
                secret_people.write_text("id,name,email\nP1,Zinnia Secret Contact,pat@example.test\n", encoding="utf-8")
                TB.add_table(ws, secret_people, name="secret_people", fences=[ai_fence], why="fenced contacts")

                # Fenced deadlines table with overdue rule.
                dl_secret = self.base / f"deadlines_secret-{profile}.csv"
                dl_secret.write_text("id,due,what,status\nS1,2026-03-01,Secret deadline,OPEN\n", encoding="utf-8")
                TB.add_table(ws, dl_secret, name="deadlines_secret", schema={"id": "id"}, fences=[ai_fence], why="fenced dl")
                D.set_overdue(ws, ["status=OPEN"], table="deadlines_secret", why="secret rule")

                for text in (B.brief(ws, "assistant"), mcp.call(ws, "brief", {})):
                    self.assertNotIn("school_log", text)
                    self.assertNotIn(lead["id"], text)
                    self.assertNotIn("Zinnia Secret Contact", text)
                    self.assertNotIn("secret_people", text)
                    self.assertNotIn("deadlines_secret", text)


if __name__ == "__main__":
    unittest.main()
