"""Coverage: channels and correspondents worked out from the record, the known gaps, and the window every empty,
first, last, since, or between answer states, on made-up files under both profiles."""
import contextlib
import hashlib
import io
import json
import mailbox
import os
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path

from collator import coverage as C
from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI, not out of search
DATED = {"court-matter": ("event", {"date": "2026-02-14", "what": "Pickup changed to Friday"}),
         "research-archive": ("statement", {"recorded_on": "2026-02-14", "said": "Pickup changed to Friday"})}


def mbox(path, messages):
    box = mailbox.mbox(str(path))
    for frm, date, body in messages:
        m = EmailMessage()
        m["From"], m["To"], m["Date"], m["Subject"] = frm, "someone@example.test", date, "made up"
        m.set_content(body)
        box.add(m)
    box.flush()
    box.close()
    return path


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


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.files = self.base / "files"
        self.files.mkdir()
        mbox(self.files / "mail.mbox", [
            ("Pat Example <pat@example.test>", "Mon, 05 Jan 2026 09:00:00 -0600", "The pickup is at 5 pm."),
            ("sam@example.test", "Tue, 10 Feb 2026 10:00:00 -0600", "Can we move the pickup to Friday?"),
            ("Pat Example <pat@example.test>", "Wed, 04 Mar 2026 11:00:00 -0600", "The school form is due."),
        ])
        (self.files / "thread.txt").write_text(
            "Saved thread: holidays\n\nFrom: Pat Example <pat@example.test>\nSent: Monday, December 1, 2025 9:15 AM\nTo: sam@example.test\n"
            "Subject: holidays\n\nThe holiday schedule starts on December 20.\n\n"
            "From: sam@example.test\nDate: 2025-12-03\nSubject: Re: holidays\n\nThat works for the holidays.\n", encoding="utf-8")
        (self.files / "letter.txt").write_text("Dear Sam,\nThe pickup will be at the school from now on.\n", encoding="utf-8")
        (self.base / "people.csv").write_text("id,name,email\nP1,Pat Example,pat@example.test\n", encoding="utf-8")
        (self.base / "ledger.csv").write_text("id,date,amount,category\nL1,2026-01-02,40.00,food\nL2,2026-02-27,12.50,school\nL3,,9.00,other\n",
                                              encoding="utf-8")
        (self.base / "calls.csv").write_text("id,when,from,note\nK1,2026-01-08,pat@example.test,about the pickup\nK2,2026-01-09,a clinic,reminder\n",
                                             encoding="utf-8")
        (self.base / "documents.csv").write_text("id,path,date,title\nDOC1,letter.txt,2026-01-20,Letter about the pickup\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.files])
        for name in ("people", "ledger", "calls"):
            TB.add_table(ws, self.base / f"{name}.csv", why="made-up")
        TB.add_table(ws, self.base / "documents.csv", base=self.files, why="the registry")
        rtype, values = DATED[profile]
        R.create(ws, rtype, values, why="made-up")
        return ws

    def channel(self, cov, name):
        return next(c for c in cov["channels"] if c["name"] == name)

    def test_channels_and_correspondents(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                cov = C.channels(ws)
                email = self.channel(cov, "email")
                self.assertEqual((email["count"], email["first"], email["last"]), (5, "2025-12-01", "2026-03-04"),
                                 "a mailbox's messages and a thread saved as text, by their Date and Sent lines")
                pat = next(w for w in email["who"] if w["who"] == "pat@example.test")
                self.assertEqual((pat["count"], pat["first"], pat["last"], pat["item"]), (3, "2025-12-01", "2026-03-04", "people/P1"),
                                 "a sender named as the person whose row carries the address")
                ledger = self.channel(cov, "ledger")
                self.assertEqual((ledger["count"], ledger["dated"], ledger["first"], ledger["last"]), (3, 2, "2026-01-02", "2026-02-27"))
                calls = self.channel(cov, "calls")
                self.assertEqual({w["who"] for w in calls["who"]}, {"pat@example.test", "a clinic"}, "a table's sender column")
                self.assertEqual(self.channel(cov, "documents")["first"], "2026-01-20")
                rtype = DATED[profile][0]
                self.assertEqual(self.channel(cov, rtype)["first"], "2026-02-14")
                self.assertNotIn("people", [c["name"] for c in cov["channels"]], "a table with no dates is no channel")
                self.assertIn("2025-12-01 to 2026-03-04 (5 messages)", C.channel_line(email))
                code, out = run(["coverage", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("pat@example.test (Pat Example), people/P1: 2025-12-01 to 2026-03-04 (3)", out)
                code, out = run(["coverage", "--json", "-w", str(ws.root)])
                self.assertEqual(json.loads(out)["channels"][0]["name"], "email")

    def test_known_gaps_and_windows(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                code, out = run(["gap", "add", "email", "--start", "2026-01-15", "--end", "2026-02-05", "--reason",
                                 "the old account was closed", "--why", "known", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                C.add_gap(ws, "phone records", "never produced", why="known")
                with self.assertRaises(R.RecordError):
                    C.add_gap(ws, "email", "backwards", start="2026-03-01", end="2026-02-01", why="bad")
                cov = C.channels(ws)
                self.assertEqual([g["missing"] for g in C.gaps_in(cov["gaps"], "2026-02-01", "2026-02-10")], ["email", "phone records"])
                self.assertEqual([g["missing"] for g in C.gaps_in(cov["gaps"], "2026-03-01", None)], ["phone records"],
                                 "a whole kind of record missing falls in every window")
                lines = C.window_lines(cov, "2026-02-01", None)
                self.assertTrue(lines[0].startswith("From 2026-02-01 on, the record on file runs: email 2026-02-01 to 2026-03-04"), lines)
                self.assertIn("Nothing on file within it in: the calls table (on file 2026-01-08 to 2026-01-09)", " ".join(lines))
                self.assertIn("the old account was closed", " ".join(lines))
                code, out = run(["gaps", "-w", str(ws.root)])
                self.assertIn("phone records: never produced", out)

    def test_empty_answers_say_their_window(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                C.add_gap(ws, "email", "the old account was closed", start="2026-01-15", end="2026-02-05", why="known")
                w = ["-w", str(ws.root)]
                code, out = run(["find", "zebra"] + w)
                self.assertIn("No match for zebra.", out)
                self.assertIn("On file: email 2025-12-01 to 2026-03-04 (5 messages)", out)
                self.assertIn("Known gaps: email 2026-01-15 to 2026-02-05", out)
                code, out = run(["find", "zebra", "--json"] + w)
                self.assertTrue(any("On file" in x for x in json.loads(out)["window"]))
                code, out = run(["find", "--between", "2026-02", "2026-02"] + w)
                self.assertIn("From 2026-02 through 2026-02, the record on file runs", out)
                self.assertIn("Known gaps in it: email", out)
                code, out = run(["find", "--label", "nothing-here"] + w)
                self.assertIn("On file:", out, "every empty answer, not only a search")

    def test_first_last_and_since(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = run(["find", "pickup", "--first"] + w)
                self.assertEqual(code, 0, out)
                self.assertIn("The first dated mention of pickup on file: 2026-01-05", out)
                self.assertIn("#m1:", out, "with its place")
                self.assertIn("The record on file starts: email 2025-12-01", out)
                code, out = run(["find", "holidays", "--first"] + w)
                self.assertIn("2025-12-01", out, "a thread saved as text, by its Sent line")
                self.assertIn("It is on the first day email on file covers", out)
                code, out = run(["find", "pickup", "--last"] + w)
                self.assertIn("The last dated mention of pickup on file: 2026-02-14", out, "a dated record counts")
                code, out = run(["find", "pickup", "--since", "2026-01-15"] + w)
                self.assertIn("Dated mentions of pickup from 2026-01-15", out)
                self.assertIn("2026-01-20", out, "a document dated by the row that describes it")
                self.assertNotIn("2026-01-05", out.split("From 2026-01-15")[0], "nothing before the date")
                code, out = run(["find", "pickup", "--since", "2026-03-05"] + w)
                self.assertIn("No dated mention of pickup from 2026-03-05", out)
                self.assertIn("Nothing on file is dated from 2026-03-05 on.", out)
                code, out = run(["find", "pickup", "--first", "--json"] + w)
                data = json.loads(out)
                self.assertEqual(data["mentions"][0]["date"], "2026-01-05")
                self.assertTrue(data["window"])

    def test_a_senders_messages_by_date(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                w = ["-w", str(ws.root)]
                code, out = run(["find", "--person", "people/P1", "--first", "--json"] + w)
                self.assertEqual(code, 0, out)
                data = json.loads(out)
                self.assertEqual([m["date"] for m in data["messages"]], ["2025-12-01", "2026-01-05", "2026-01-08", "2026-03-04"],
                                 "every message from the person, oldest first: email by its From line, and a table's sender column")
                self.assertEqual(data["order"], "oldest first")
                self.assertTrue(data["messages"][0]["where"].endswith("#l3"), "a thread saved as text, by its own header lines")
                self.assertEqual(data["messages"][0]["subject"], "holidays")
                self.assertTrue(data["messages"][1]["where"].endswith("#m1"))
                self.assertEqual(data["messages"][2]["where"], "calls/K1")
                self.assertTrue(data["window"])
                code, out = run(["find", "--person", "people/P1", "--last", "--limit", "1"] + w)
                self.assertIn("4 dated, newest first (the first 1)", out)
                self.assertIn("2026-03-04", out.splitlines()[1])
                self.assertIn("The record on file ends: email 2026-03-04", out)
                self.assertIn("A message from them after those dates would not be on file.", out)
                code, out = run(["find", "--person", "pat@example.test", "--since", "2026-01-06", "--until", "2026-02-28"] + w)
                self.assertIn("calls/K1", out)
                self.assertNotIn("#m1", out, "nothing outside the window")
                code, out = run(["find", "--person", "sam@example.test", "--first", "--json"] + w)
                self.assertEqual([m["date"] for m in json.loads(out)["messages"]], ["2025-12-03", "2026-02-10"])
                code, out = run(["find", "--person", "Pat Example", "--first", "--json"] + w)
                self.assertEqual([m["date"] for m in json.loads(out)["messages"]], ["2025-12-01", "2026-01-05", "2026-03-04"],
                                 "by words in the sender's name")
                C.add_gap(ws, "email", "the old account was closed", start="2026-01-10", end="2026-01-31", who="pat@example.test",
                          why="known")
                C.add_gap(ws, "email", "a phone was lost", start="2026-01-10", end="2026-01-31", who="sam@example.test", why="known")
                code, out = run(["find", "--person", "people/P1", "--since", "2026-01-01"] + w)
                self.assertIn("the old account was closed", out, "a gap in this sender's messages is said")
                self.assertNotIn("a phone was lost", out, "another sender's is not")
                code, out = run(["find", "--person", "calls/K2", "--first"] + w)
                self.assertEqual(code, 2)
                self.assertIn("holds no email address", out)
                code, out = run(["find", "--person", "people/P1"] + w)
                self.assertIn("Messages people/P1 sent or received", out, "without a date, --person works as before")

    def test_a_senders_fenced_messages(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-s-{profile}", profile)
                S.add_paths(ws, [self.files / "mail.mbox"])
                kid = mbox(self.base / f"kid2-{profile}.mbox", [("Pat Example <pat@example.test>", "Thu, 15 Jan 2026 08:00:00 -0600", "x")])
                S.add_paths(ws, [kid], fences=[AI_FENCE[profile]])
                counsel = mbox(self.base / f"c2-{profile}.mbox", [("pat@example.test", "Fri, 16 Jan 2026 08:00:00 -0600", "x")])
                S.add_paths(ws, [counsel], fences=[fence_for_index(ws.profile)])
                w = ["-w", str(ws.root)]
                code, out = run(["find", "--person", "pat@example.test", "--first", "--json"] + w)
                person = json.loads(out)["messages"]
                self.assertEqual([m["date"] for m in person], ["2026-01-05", "2026-01-15", "2026-01-16", "2026-03-04"],
                                 "the person sees every message on file, marked with its fences")
                self.assertEqual(person[1]["fences"], [AI_FENCE[profile]])
                code, out = run(["find", "--person", "pat@example.test", "--first", "--json"] + w, env={"COLLATOR_ASSISTANT": "1"})
                ai = json.loads(out)
                self.assertEqual([m["date"] for m in ai["messages"]], ["2026-01-05", "2026-03-04"],
                                 "an assistant never sees a message fenced from AI")
                self.assertEqual(ai["left_out"], 1, "it is counted")

    def test_fences_hold_in_coverage(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-f-{profile}", profile)
                S.add_paths(ws, [self.files / "mail.mbox"])
                hidden = mbox(self.base / f"kid-{profile}.mbox", [("teacher@school.example", "Thu, 15 Jan 2026 08:00:00 -0600", "Made-up note.")])
                S.add_paths(ws, [hidden], fences=[AI_FENCE[profile]])
                secret = mbox(self.base / f"counsel-{profile}.mbox", [("counsel@firm.example", "Fri, 16 Jan 2026 08:00:00 -0600", "Made-up advice.")])
                S.add_paths(ws, [secret], fences=[fence_for_index(ws.profile)])
                person = self.channel(C.channels(ws), "email")
                self.assertEqual(person["count"], 5, "the person's coverage holds everything")
                cache = (ws.cache_dir / "coverage.json").read_text(encoding="utf-8")
                self.assertNotIn("counsel@firm.example", cache, "nothing fenced from the index is written to the cache")
                self.assertIn("teacher@school.example", cache, "a source search may read is cached")
                ai = self.channel(C.channels(ws, exclude_ai=True), "email")
                self.assertEqual((ai["count"], ai["left_out"]), (3, 1), "an assistant's leaves out what is fenced from AI, and counts it")
                self.assertNotIn("teacher@school.example", json.dumps(ai))
                searched = self.channel(C.channels(ws, searched_only=True), "email")
                self.assertEqual(searched["count"], 4, "a search's window holds what the search reads")
                code, out = run(["coverage", "-w", str(ws.root)], env={"COLLATOR_ASSISTANT": "1"})
                self.assertNotIn("teacher@school.example", out)
                self.assertNotIn("counsel@firm.example", out)

    def test_the_cache_follows_the_text(self):
        ws = self.fill("court-matter")
        C.channels(ws)
        path = ws.cache_dir / "coverage.json"
        before = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(before["sources"])
        meta = next(m for m in S.list_sources(ws) if m["original_name"] == "mail.mbox")
        twin = S.twin_file(ws, meta)
        twin.write_text(twin.read_text(encoding="utf-8").replace("2026 11:00:00", "2026 11:00:00").replace("Wed, 04 Mar", "Thu, 05 Mar"),
                        encoding="utf-8")
        meta["text_sha256"] = hashlib.sha256(twin.read_bytes()).hexdigest()
        S.write_meta(ws, meta, "read again")
        self.assertEqual(self.channel(C.channels(ws), "email")["last"], "2026-03-05", "a text copy read again is read again here")

    def test_sec32_channels_and_dated_mentions_withhold_ai_fenced_contacts_and_registry_dates(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard32-{profile}", profile)
                ai_fence = AI_FENCE[profile]
                files = self.base / f"guard32-files-{profile}"
                files.mkdir()
                # Open email from pat@example.test (header has bare address) and open undated document mentioning "backpack".
                mail = mbox(files / "open_mail.mbox", [
                    ("pat@example.test", "Mon, 05 Jan 2026 09:00:00 -0600", "Open message body."),
                ])
                open_doc = files / "open_doc.txt"
                open_doc.write_text("The red backpack was left by the door.\n", encoding="utf-8")
                S.add_paths(ws, [mail, open_doc])

                # AI-fenced contact table mapping pat@example.test -> Zinnia Secret Contact.
                secret_people = self.base / f"secret_people-{profile}.csv"
                secret_people.write_text("id,name,email\nP1,Zinnia Secret Contact,pat@example.test\n", encoding="utf-8")
                TB.add_table(ws, secret_people, name="secret_people", fences=[ai_fence], why="fenced contacts")

                # AI-fenced document registry giving open_doc.txt a date of 2026-02-19.
                secret_reg = self.base / f"secret_registry-{profile}.csv"
                secret_reg.write_text("id,path,date,title\nR1,open_doc.txt,2026-02-19,Secret Registry Entry\n", encoding="utf-8")
                TB.add_table(ws, secret_reg, name="secret_registry", base=files, fences=[ai_fence], why="fenced registry")

                # Person sees the contact name and the registry date.
                person_cov = json.dumps(C.channels(ws, exclude_ai=False))
                self.assertIn("Zinnia Secret Contact", person_cov)
                self.assertIn("secret_people/P1", person_cov)
                person_dm = C.dated_mentions(ws, "backpack", exclude_ai=False)
                self.assertEqual([d[0] for d in person_dm["dated"]], ["2026-02-19"])

                # Assistant must NOT see the AI-fenced contact name, table ID, or registry date.
                ai_cov = json.dumps(C.channels(ws, exclude_ai=True))
                self.assertNotIn("Zinnia Secret Contact", ai_cov)
                self.assertNotIn("secret_people/P1", ai_cov)
                self.assertNotIn("secret_people", ai_cov)
                code, out = run(["coverage", "--json", "-w", str(ws.root)], env={"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 0, out)
                self.assertNotIn("Zinnia Secret Contact", out)
                self.assertNotIn("secret_people", out)

                ai_dm = C.dated_mentions(ws, "backpack", exclude_ai=True)
                self.assertEqual(ai_dm["dated"], [], "AI-fenced registry date must not leak onto open document")
                self.assertEqual(ai_dm["undated"], 1)

    def test_unknown_fence_labels_fail_closed_in_coverage_and_fenced_tables(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"unknown-fence-{profile}", profile)
                files = self.base / f"unknown-files-{profile}"
                files.mkdir()
                secret_mail = mbox(files / "secret_mail.mbox", [
                    ("hidden@example.test", "Mon, 05 Jan 2026 09:00:00 -0600", "Secret unknown-fence email."),
                ])
                S.add_paths(ws, [secret_mail])
                mail_sid = S.list_sources(ws)[0]["id"]
                mail_meta = S.load_meta(ws, mail_sid)
                mail_meta["fences"] = ["removed_plugin_fence"]
                S.write_meta(ws, mail_meta, "simulate uninstalled package fence")

                secret_tbl = self.base / f"unknown_tbl-{profile}.csv"
                secret_tbl.write_text("id,date,from,note\nU1,2026-04-04,hidden@example.test,hidden table row\n", encoding="utf-8")
                TB.add_table(ws, secret_tbl, name="unknown_tbl", why="made-up")
                tbl_sid = next(m["id"] for m in S.list_sources(ws) if m.get("table") == "unknown_tbl")
                tbl_meta = S.load_meta(ws, tbl_sid)
                tbl_meta["fences"] = ["removed_plugin_fence"]
                S.write_meta(ws, tbl_meta, "simulate uninstalled package fence")

                rtype, values = DATED[profile]
                rec = R.create(ws, rtype, {**values, ("date" if rtype == "event" else "recorded_on"): "2026-05-05"}, why="made-up")
                # Append an unknown fence label directly to the log (simulating an uninstalled plugin fence on a record).
                R._append(ws, {"op": "fence", "record": rec["id"], "fences": ["removed_plugin_fence"],
                               "why": "uninstalled plugin fence", "by": "person", "at": "2026-05-06T00:00:00Z"})

                gap = C.add_gap(ws, "unknown-fenced gap", "removed plugin reason", start="2026-06-01", end="2026-06-30", why="gap")
                R._append(ws, {"op": "fence", "record": gap["id"], "fences": ["removed_plugin_fence"],
                               "why": "uninstalled plugin fence", "by": "person", "at": "2026-06-02T00:00:00Z"})

                self.assertIn("unknown_tbl", TB.fenced_tables(ws, "ai"))

                # Person sees the sources, and unknown-fenced mail is never written to the index cache.
                person_cov = C.channels(ws)
                self.assertEqual(self.channel(person_cov, "email")["count"], 1)
                cache_path = ws.cache_dir / "coverage.json"
                if cache_path.exists():
                    self.assertNotIn("hidden@example.test", cache_path.read_text(encoding="utf-8"))

                # Assistant view fails closed on every unknown-fenced source, table, record, and gap.
                cov = C.channels(ws, exclude_ai=True)
                dumped = json.dumps(cov)
                self.assertNotIn("unknown_tbl", dumped)
                self.assertNotIn("hidden@example.test", dumped)
                self.assertNotIn("2026-05-05", dumped)
                self.assertNotIn("unknown-fenced gap", dumped)
                self.assertNotIn("email", [c["name"] for c in cov["channels"]],
                                 "unknown-fenced mail fails closed on the index boundary, never opened for an assistant")
                self.assertEqual(self.channel(cov, rtype)["count"], 0)
                self.assertEqual(self.channel(cov, rtype)["left_out"], 1)
                self.assertEqual(self.channel(cov, "fenced")["tables"], 1)
                self.assertEqual(self.channel(cov, "fenced")["left_out"], 1)
                self.assertEqual(cov["gaps"], [])

                # Search window also fails closed on unknown-fenced mail, table rows, and records.
                searched = C.channels(ws, searched_only=True)
                self.assertNotIn("email", [c["name"] for c in searched["channels"]])
                self.assertNotIn("hidden@example.test", json.dumps(searched))
                self.assertNotIn("2026-05-05", json.dumps(searched))
                self.assertEqual(self.channel(searched, rtype)["left_out"], 1)

                # Sender lookup in assistant mode returns no messages or channel names from unknown-fenced sources/tables.
                got = C.from_person(ws, C.resolve_person(ws, "hidden@example.test"), exclude_ai=True)
                self.assertEqual(got["messages"], [])
                self.assertEqual(got["channels"], [])
                self.assertEqual(got["left_out"], 1)

                code, out = run(["coverage", "--json", "-w", str(ws.root)], env={"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 0, out)
                self.assertNotIn("unknown_tbl", out)
                self.assertNotIn("hidden@example.test", out)
                self.assertNotIn("2026-05-05", out)
                self.assertNotIn("unknown-fenced gap", out)


if __name__ == "__main__":
    unittest.main()
