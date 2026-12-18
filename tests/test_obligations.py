"""Obligations and deadlines: a duty's trigger and time rule, the deadline recording the trigger makes, recurring
dates, a deadlines table, the views, and the calendar file, on made-up records under both profiles."""
import contextlib
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import deadlines as D
from collator import obligations as O
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}  # kept out of AI, not out of search
# What starts a clock in each profile: a new event in a court matter, a new statement in a research archive.
TRIGGER = {
    "court-matter": ("event", "date", {"what": "Judgment entered on all counts"}, {"what": "Hearing continued"}),
    "research-archive": ("statement", "recorded_on", {"said": "The family reported an identification"},
                         {"said": "The child named a village"}),
}
# A field whose change starts a clock: a person's email in a court matter, a case's summary in research.
FIELD = {
    "court-matter": ("person", "email", {"name": "Pat Example", "email": "pat@example.test"}),
    "research-archive": ("case", "summary", {"case_id": "C-07", "summary": "First interview"}),
}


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


class RuleTests(unittest.TestCase):
    def test_rules_in_plain_words(self):
        cases = {
            "30 days after": ("offset", 30, "day", False),
            "thirty (30) days after entry of this order": ("offset", 30, "day", False),
            "Within fourteen days of service": ("offset", 14, "day", False),
            "5 business days after": ("offset", 5, "day", True),
            "7 court days after": ("offset", 7, "day", True),
            "14 days before": ("offset", -14, "day", False),
            "2 months after": ("offset", 2, "month", False),
            "1 year after": ("offset", 1, "year", False),
            "every 3 months": ("every", 3, "month", False),
            "quarterly": ("every", 3, "month", False),
            "yearly": ("every", 1, "year", False),
            "every week": ("every", 1, "week", False),
        }
        for text, (kind, n, unit, business) in cases.items():
            with self.subTest(rule=text):
                r = O.parse_rule(text)
                self.assertEqual((r.kind, r.n, r.unit, r.business), (kind, n, unit, business))
        self.assertEqual(O.parse_rule("on 2026-12-01").date, dt.date(2026, 12, 1))
        self.assertEqual(O.parse_rule("day 1 of each month").day, 1)
        self.assertEqual(O.parse_rule("the 15th of each month").day, 15)
        self.assertEqual(O.parse_rule("monthly on the 20th").day, 20)
        self.assertEqual(O.parse_rule("last day of each month").day, 0)
        for bad in ("soon", "", "30 fortnights after", "on 2026-02-30", "every 0 weeks"):
            with self.subTest(bad=bad):
                with self.assertRaises(O.ObligationError):
                    O.parse_rule(bad)

    def test_dates(self):
        fri = dt.date(2026, 3, 6)
        self.assertEqual(O.add_business_days(fri, 1), dt.date(2026, 3, 9), "a business day after a Friday is the Monday")
        self.assertEqual(O.add_business_days(dt.date(2026, 3, 9), -1), fri)
        self.assertEqual(O.add_months(dt.date(2026, 1, 31), 1), dt.date(2026, 2, 28), "the end of a shorter month")
        self.assertEqual(O.due_once(O.parse_rule("14 days before"), dt.date(2026, 3, 20)), dt.date(2026, 3, 6))
        monthly = O.parse_rule("day 1 of each month")
        self.assertEqual(O.occurrences(monthly, dt.date(2026, 1, 1), dt.date(2026, 3, 15)),
                         [dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)], "from a start date, the start counts")
        self.assertEqual(O.occurrences(monthly, dt.date(2026, 1, 1), dt.date(2026, 3, 15), from_trigger=True),
                         [dt.date(2026, 2, 1), dt.date(2026, 3, 1)], "from a trigger, the first date falls after it")
        last = O.parse_rule("last day of each month")
        self.assertEqual(O.occurrences(last, dt.date(2026, 1, 10), dt.date(2026, 3, 31))[:2], [dt.date(2026, 1, 31), dt.date(2026, 2, 28)])
        self.assertEqual(O.occurrences(O.parse_rule("every 3 months"), dt.date(2026, 1, 15), dt.date(2026, 12, 31), ends=dt.date(2026, 8, 1)),
                         [dt.date(2026, 1, 15), dt.date(2026, 4, 15), dt.date(2026, 7, 15)], "never after its end")
        self.assertEqual(O.weekend_note(dt.date(2026, 3, 29)), " (a Sunday)")

    def test_triggers(self):
        self.assertEqual(O.parse_trigger("event"), O.Trigger("new", type="event"))
        self.assertEqual(O.parse_trigger("event: Judgment Entered"), O.Trigger("new", type="event", words="judgment entered"))
        self.assertEqual(O.parse_trigger("person.address"), O.Trigger("field", type="person", field="address"))
        self.assertEqual(O.parse_trigger("rec-0012"), O.Trigger("item", item="rec-0012"))
        self.assertEqual(O.parse_trigger("facts/F3"), O.Trigger("item", item="facts/F3"))
        self.assertEqual(O.parse_trigger(""), O.Trigger("none"))
        with self.assertRaises(O.ObligationError):
            O.parse_trigger("When Pat moves")


class ObligationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text(
            "ORDER\nWithin thirty (30) days after entry of judgment, the party shall file a statement of assets.\n"
            "The party shall pay on the first day of each month.\nEach side shall give notice of a new address within 7 days.\n",
            encoding="utf-8")
        (self.base / "kid.txt").write_text("Notes about the child at school.\n", encoding="utf-8")
        self.saved_today = os.environ.get("COLLATOR_TODAY")
        os.environ["COLLATOR_TODAY"] = "2026-03-20"

    def tearDown(self):
        if self.saved_today is None:
            os.environ.pop("COLLATOR_TODAY", None)
        else:
            os.environ["COLLATOR_TODAY"] = self.saved_today
        self.cache.__exit__()
        self.tmp.cleanup()

    def ws(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        sid = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
        return ws, sid

    def trigger(self, ws, profile, day, matching=True, quotes=()):
        rtype, date_field, yes, no = TRIGGER[profile]
        values = dict(yes if matching else no)
        values[date_field] = day
        return R.create(ws, rtype, values, quotes, why="made-up")

    def test_recording_the_trigger_makes_the_deadline(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                rtype = TRIGGER[profile][0]
                words = "judgment entered" if profile == "court-matter" else "identification"
                obl, caught = O.add(ws, "File a statement of assets", "thirty (30) days after", trigger=f"{rtype}: {words}",
                                    owed_by="the party", quotes=[("Within thirty (30) days after entry of judgment, the party "
                                                                  "shall file a statement of assets.", f"{sid}#l2")], why="the order")
                self.assertEqual(obl["status"], "verified", "the duty rests on its words, checked word for word")
                self.assertEqual(caught["made"], [], "nothing recorded yet starts its clock")
                self.trigger(ws, profile, "2026-03-02", matching=False)
                self.assertEqual(O.LAST["made"], [], "an item without the trigger's words starts nothing")
                rec = self.trigger(ws, profile, "2026-03-02")
                made = O.LAST["made"]
                self.assertEqual(len(made), 1)
                d = made[0]
                self.assertEqual(d["type"], "deadline")
                roles = O._deadline_fields(ws)
                self.assertEqual(d["fields"][roles["due"]], "2026-04-01", "30 days after the item's own date")
                self.assertEqual(d["fields"][roles["who"]], "the party")
                self.assertEqual(d["fields"][roles["what"]], "File a statement of assets")
                self.assertEqual(D.state_of(d["fields"][roles["status"]]), "open")
                self.assertIn(obl["id"], d["fields"][roles["basis"]])
                ties = {(n["type"], n["other"]) for n in RL.neighbors(ws, d["id"])}
                self.assertIn(("arises_from", obl["id"]), ties)
                self.assertIn(("triggered_by", rec["id"]), ties)
                self.assertEqual(O.run(ws, why="again")["made"], [], "nothing is made twice")
                self.trigger(ws, profile, "2026-03-10")
                self.assertEqual(len(O.LAST["made"]), 1, "each trigger makes its own deadline")
                # the views
                g = D.gather(ws)
                due = [x for x in g.items if x.obligation == obl["id"]]
                self.assertEqual(sorted(x.due for x in due), ["2026-04-01", "2026-04-09"])
                self.assertEqual(D.overdue(g.items), [])
                self.assertEqual(len(D.upcoming(g.items, 30)), 2)
                self.assertEqual(len(D.upcoming(g.items, 14)), 1)

    def test_a_field_change_starts_a_clock(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                rtype, field, values = FIELD[profile]
                rec = R.create(ws, rtype, values, why="made-up")
                O.add(ws, "Give notice of the change", "7 days after", trigger=f"{rtype}.{field}", owed_by="each side",
                      why="the order")
                self.assertEqual(O.LAST["made"], [])
                R.update(ws, rec["id"], {field: "pat.new@example.test" if field == "email" else "Second interview"}, why="it changed")
                made = O.LAST["made"]
                self.assertEqual(len(made), 1, "a change to the field starts the clock")
                today = dt.datetime.now().astimezone().date()
                self.assertEqual(made[0]["fields"][O._deadline_fields(ws)["due"]], (today + dt.timedelta(days=7)).isoformat(),
                                 "counted from the day the change was recorded")
                R.update(ws, rec["id"], {field: "pat.third@example.test" if field == "email" else "Third interview"}, why="again")
                self.assertEqual(len(O.LAST["made"]), 1, "every change is its own trigger")
                other = [k for k in values if k != field][0]
                R.update(ws, rec["id"], {other: values[other] + " Jr" if other == "name" else "C-08"}, why="another field")
                self.assertEqual(O.LAST["made"], [], "a change to another field starts nothing")
                self.assertEqual(O.run(ws, why="again")["made"], [], "run makes none of those twice")

    def test_a_failed_deadline_group_changes_nothing_and_retry_does_not_duplicate(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.ws(profile)
                trigger = self.trigger(ws, profile, "2090-01-01")
                obl_rec = R.create(ws, "obligation", {"duty": "File probe", "trigger": TRIGGER[profile][0],
                                                     "rule": "30 days after", "starts": "2090-01-01"}, why="probe")
                obl = O.get(ws, obl_rec["id"])
                real = RL.relate
                calls = []

                def fail_second(*args, **kwargs):
                    calls.append(args[1])
                    if len(calls) == 2:
                        raise RL.RelationError("injected relation failure")
                    return real(*args, **kwargs)

                from unittest.mock import patch

                with patch("collator.relations.relate", side_effect=fail_second):
                    with self.assertRaisesRegex(RL.RelationError, "injected relation failure"):
                        O.make_deadline(ws, obl, dt.date(2090, 1, 31), trigger["id"])
                self.assertEqual([r for r in R.replay(ws).values() if r["type"] == "deadline"], [])
                self.assertEqual(R.verify_log(ws), [])
                made = O.make_deadline(ws, obl, dt.date(2090, 1, 31), trigger["id"])
                self.assertEqual(len([r for r in R.replay(ws).values() if r["type"] == "deadline"]), 1)
                self.assertEqual(O.make_deadline(ws, obl, dt.date(2090, 1, 31), trigger["id"])["id"], made["id"])
                self.assertEqual(len([r for r in R.replay(ws).values() if r["type"] == "deadline"]), 1)
                self.assertEqual(R.verify_log(ws), [])

    def test_triggers_recorded_before_wait_unless_one(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                rtype = TRIGGER[profile][0]
                self.trigger(ws, profile, "2026-01-05")
                self.trigger(ws, profile, "2026-02-05")
                obl, caught = O.add(ws, "Report on it", "10 days after", trigger=rtype, why="the order")
                self.assertEqual((caught["made"], caught["waiting"]), ([], 2), "two past triggers wait to be asked for")
                g = D.gather(ws)
                self.assertEqual(len(g.owed), 2, "and the views count them as owed")
                r = O.run(ws, why="make them")
                self.assertEqual(sorted(x["fields"][O._deadline_fields(ws)["due"]] for x in r["made"]), ["2026-01-15", "2026-02-15"])
                self.assertEqual(D.gather(ws).owed, [])
                self.assertEqual(len(D.overdue(D.gather(ws).items)), 2)
                later, caught = O.add(ws, "Another duty", "5 business days after", trigger=rtype, starts="2026-02-01", why="from Feb")
                self.assertEqual(len(caught["made"]), 1, "with a starts date, only triggers from then count, made at once")
                self.assertEqual(caught["made"][0]["fields"][O._deadline_fields(ws)["due"]], "2026-02-12")

    def test_one_item_and_a_date(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                rec = self.trigger(ws, profile, "2026-03-02")
                obl, caught = O.add(ws, "Answer it", "21 days after", trigger=rec["id"], why="the notice")
                self.assertEqual(len(caught["made"]), 1, "one item: the deadline is made at once")
                obl2, caught2 = O.add(ws, "File the report", "on 2026-06-30", why="the grant's terms")
                self.assertEqual(caught2["made"][0]["fields"][O._deadline_fields(ws)["due"]], "2026-06-30")
                again = O.make_deadline(ws, O.get(ws, obl2["id"]), dt.date(2026, 6, 30))
                self.assertEqual(again["id"], caught2["made"][0]["id"], "a duty on a date is idempotent too")
                self.assertEqual(O.run(ws, why="again")["made"], [])
                with self.assertRaises(O.ObligationError):
                    O.add(ws, "Pay", "day 1 of each month", why="no start")  # recurring with nothing to count from
                with self.assertRaises(O.ObligationError):
                    O.add(ws, "Pay", "30 days after", trigger="nosuchtype", why="a typo")

    def test_start_is_the_anchor_and_long_running_duties_continue(self):
        first, last = dt.date(2026, 11, 29), dt.date(2026, 12, 1)
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.ws(profile)
                _, caught = O.add(ws, "Return the form", "30 days after", starts="2026-11-01", why="posted date")
                self.assertEqual([r["fields"][O._deadline_fields(ws)["due"]] for r in caught["made"]], ["2026-12-01"])
                self.assertEqual(O.run(ws)["made"], [], "the offset starts only one clock")
                rec, _ = O.add(ws, "Read the gauge", "every day", starts="2020-01-01", ends="2026-12-01", why="daily duty")
                self.assertEqual(O.next_dates(ws, O.get(ws, rec["id"]), first, last + dt.timedelta(days=4)),
                                 [(first, ""), (dt.date(2026, 11, 30), ""), (last, "")])
                self.assertIn(f"{rec['id']}@2026-12-01", [d.id for d in D.gather(ws, today=first, horizon=3).items])

    def test_recurring_dates_are_worked_out_and_marked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                obl, caught = O.add(ws, "Pay support", "day 1 of each month", starts="2026-01-01", owed_by="the party",
                                    quotes=[("The party shall pay on the first day of each month.", f"{sid}#l3")], why="the order")
                self.assertEqual(caught["made"], [], "a recurring duty is not made in advance")
                g = D.gather(ws)
                late = D.overdue(g.items)
                self.assertEqual([d.id for d in late], [f"{obl['id']}@2026-01-01", f"{obl['id']}@2026-02-01", f"{obl['id']}@2026-03-01"])
                self.assertEqual([d.due for d in D.upcoming(g.items, 14)], ["2026-04-01"])
                r = D.set_status(ws, f"{obl['id']}@2026-02-01", "done", why="paid by check")
                self.assertTrue(r["made"])
                rec = store.get_record(ws, r["id"])
                self.assertEqual(D.state_of(rec["fields"]["status"]), "done")
                if profile == "court-matter":
                    self.assertEqual(rec["fields"]["status"], "met", "the profile's own word for done")
                done = D.close_through(ws, obl["id"], "2026-01-31", "done", why="paid")
                self.assertEqual(len(done), 1)
                self.assertEqual([d.id for d in D.overdue(D.gather(ws).items)], [f"{obl['id']}@2026-03-01"])
                with self.assertRaises(D.DeadlineError):
                    D.set_status(ws, f"{obl['id']}@2026-02-15", "done", why="not one of its dates")
                code, out = run(["deadline", "missed", f"{obl['id']}@2026-03-01", "--why", "not paid", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertEqual(D.overdue(D.gather(ws).items), [])

    def test_a_deadline_set_off_by_a_fenced_item_is_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                kid = S.add_paths(ws, [self.base / "kid.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                rtype = TRIGGER[profile][0]
                O.add(ws, "Tell the school", "3 days after", trigger=rtype, why="the order")
                self.trigger(ws, profile, "2026-03-18", quotes=[("Notes about the child at school.", f"{kid}#l1")])
                made = O.LAST["made"]
                self.assertEqual(len(made), 1)
                self.assertIn(AI_FENCE[profile], R.fences_of(ws, made[0]))
                self.assertEqual(len(D.gather(ws).items), 1, "the person sees it")
                g = D.gather(ws, exclude_ai=True)
                self.assertEqual((g.items, g.hidden), ([], 1), "an assistant is told it is there, never what it is")

    def test_a_problem_never_undoes_the_change(self):
        ws, sid = self.ws("court-matter")
        O.add(ws, "Report it", "10 days after", trigger="event", why="the order")
        real = O.make_deadline

        def broken(*a, **kw):
            raise O.ObligationError("made-up failure")

        O.make_deadline = broken
        try:
            rec = self.trigger(ws, "court-matter", "2026-03-02")
        finally:
            O.make_deadline = real
        self.assertIsNotNone(store.get_record(ws, rec["id"]), "the event is recorded")
        self.assertTrue(any("made-up failure" in p for p in O.LAST["problems"]))
        self.assertEqual(len(D.gather(ws).owed), 1, "and the deadline it owes is counted")
        self.assertEqual(len(O.run(ws, why="now")["made"]), 1)

    def test_a_deadlines_table_and_its_words(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                path = self.base / f"deadlines-{profile}.csv"
                path.write_text("id,due,what,who,status,kind\n"
                                "D1,2026-03-10,File the reply,Pat,OPEN,deadline\n"
                                "D2,2026-03-12,Serve the notice,Sam,DONE,deadline\n"
                                "D3,2026-03-15,Status hearing,court,OPEN,hearing\n"
                                "D4,2026-03-25,Exchange the reports,Pat,RUNNING,obligation\n"
                                "D5,2026-03-26,Send the list,Pat,PENDING REVIEW,deadline\n"
                                "D6,,Name an expert,Pat,OPEN,deadline\n", encoding="utf-8")
                TB.add_table(ws, path, name="deadlines", why="the hand-kept list")
                g = D.gather(ws)
                by_id = {d.id: d for d in g.items}
                self.assertEqual(by_id["deadlines/D1"].who, "Pat")
                self.assertEqual(by_id["deadlines/D3"].kind, "appointment")
                self.assertEqual(by_id["deadlines/D4"].state, "standing")
                self.assertEqual([d.id for d in D.overdue(g.items)], ["deadlines/D1"],
                                 "done, a past hearing, and a standing duty are never overdue")
                self.assertEqual([d.id for d in D.upcoming(g.items, 10)], ["deadlines/D4", "deadlines/D5"])
                self.assertEqual([d.id for d in D.undated(g.items)], ["deadlines/D6"])
                self.assertEqual(g.unknown_words, {"PENDING REVIEW": 1}, "a word Collator does not know is said, and counted as open")
                with self.assertRaises(D.DeadlineError):
                    D.set_status(ws, "deadlines/D1", "done", why="read from its file")
                run(["own-table", "deadlines", "--why", "kept here now", "-w", str(ws.root)])
                r = D.set_status(ws, "deadlines/D1", "done", why="filed")
                self.assertEqual(r["status"], "DONE", "the word as the table writes it")
                self.assertEqual(D.overdue(D.gather(ws).items), [])
                self.assertEqual([d.who for d in D.gather(ws).items if D.who_matches(d, "sam")], ["Sam"])

    def test_a_table_says_which_rows_are_open(self):
        rows = ("id,due,what,who,status,kind\n"
                "D1,2026-03-20,File the reply,Pat,OPEN,deadline\n"
                "D2,2026-03-21,Check the record,Pat,UNVERIFIED,deadline\n"
                "D3,2026-03-22,Exchange lists,Pat,RUNNING,obligation\n"
                "D4,,Name an expert,Pat,UNVERIFIED,deadline\n"
                "D5,2026-03-02,Check an old record,Pat,UNVERIFIED,deadline\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                path = self.base / f"deadlines-open-{profile}.csv"
                path.write_text(rows, encoding="utf-8")
                TB.add_table(ws, path, name="deadlines", why="the hand-kept list")
                ids = lambda items: [d.id.split("/")[1] for d in items]  # noqa: E731
                g = D.gather(ws)
                self.assertEqual(ids(D.upcoming(g.items, 10)), ["D1", "D2", "D3"], "an unknown word counts as open, the usual way")
                code, out = run(["deadlines", "--open-when", "status=OPEN,RUNNING", "--why", "only these are open", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("the rest are set aside", out)
                g = D.gather(ws)
                self.assertEqual(ids(D.upcoming(g.items, 10)), ["D1", "D3"], "UNVERIFIED is set aside, as the table says")
                self.assertEqual(ids(D.undated(g.items)), [])
                self.assertEqual(ids(D.overdue(g.items)), [], "a row set aside is never overdue")
                self.assertEqual({d.id.split("/")[1]: d.state for d in g.items}["D2"], "set aside")
                code, out = run(["deadlines", "--open-default", "--why", "back to the usual way", "-w", str(ws.root)])
                self.assertEqual(ids(D.upcoming(D.gather(ws).items, 10)), ["D1", "D2", "D3"])

    def test_a_table_says_which_rows_are_overdue(self):
        from collator import brief as B
        from collator import mcp

        rows = ("id,due,what,who,status,kind\n"
                "D1,2026-03-01,File the reply,Pat,OPEN,deadline\n"
                "D2,2026-03-02,Status hearing,court,OPEN,hearing\n"
                "D3,2026-03-03,Expect the report,Sam,OPEN,expectation\n"
                "D4,2026-03-04,Check the record,Pat,UNVERIFIED,deadline\n"
                "D5,2026-03-05,Exchange lists,Pat,RUNNING,obligation\n"
                "D6,2026-03-06,Serve notice,Pat,DONE,deadline\n"
                "D7,2026-03-25,Send the list,Pat,OPEN,deadline\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                (self.base / "notes.csv").write_text("id,date,note\nN1,2026-03-01,a made-up note\n", encoding="utf-8")
                path = self.base / f"deadlines-{profile}.csv"
                path.write_text(rows, encoding="utf-8")
                TB.add_table(ws, path, name="deadlines", why="the hand-kept list")
                TB.add_table(ws, self.base / "notes.csv", why="not deadlines")
                w = ["-w", str(ws.root)]
                ids = lambda items: [d.id.split("/")[1] for d in items]  # noqa: E731
                self.assertEqual(ids(D.overdue(D.gather(ws).items)), ["D1", "D3", "D4"],
                                 "the usual way: open tasks past their date, an unknown word counted as open")
                code, out = run(["deadlines", "--overdue-when", "status=OPEN", "--overdue-when", "kind=deadline,hearing,obligation",
                                 "--why", "the rule the old system kept"] + w)
                self.assertEqual(code, 0, out)
                self.assertIn("when status is 'OPEN' and kind is 'deadline', 'hearing', or 'obligation'", out)
                g = D.gather(ws)
                self.assertEqual(ids(D.overdue(g.items)), ["D1", "D2"], "the table's own rule: a hearing counts, the rest do not")
                self.assertEqual(ids(D.past_not_counted(g.items)), ["D3", "D4", "D5"], "and what it leaves out is counted")
                self.assertIn("deadlines", g.rules)
                code, out = run(["deadlines", "--overdue"] + w)
                self.assertIn("Overdue (2)", out)
                self.assertIn("3 more rows past their date it does not count", out)
                self.assertIn("## Overdue (2)", B.brief(ws), "the brief counts the same")
                reply = io.StringIO()
                mcp.serve(ws, io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                      "params": {"name": "deadlines", "arguments": {}}}) + "\n"), reply)
                self.assertIn("Overdue: 2", json.loads(reply.getvalue())["result"]["content"][0]["text"], "and so does the tool server")
                code, out = run(["deadlines", "--json"] + w)
                data = json.loads(out)
                self.assertEqual([d["id"] for d in data["overdue"]], ["deadlines/D1", "deadlines/D2"])
                self.assertEqual(len(data["past_not_counted"]), 3)
                code, out = run(["table-rules", "deadlines"] + w)
                self.assertIn("the rule the old system kept", out, "kept in the table's rules, with who and why")
                rules = self.base / f"rules-{profile}.json"
                rules.write_text(json.dumps({"overdue": {"stage": "OPEN"}}), encoding="utf-8")
                code, out = run(["table-rules", "deadlines", "--set", str(rules), "--why", "a column it lacks"] + w)
                self.assertEqual(code, 2, out)
                self.assertIn("overdue names 'stage', which is not a column of deadlines", out)
                rules.write_text(json.dumps({"overdue": {"status": ["OPEN", "UNVERIFIED"]}}), encoding="utf-8")
                code, out = run(["table-rules", "deadlines", "--set", str(rules), "--why", "declared as a file"] + w)
                self.assertEqual(code, 0, out)
                self.assertEqual(ids(D.overdue(D.gather(ws).items)), ["D1", "D2", "D3", "D4"])
                code, out = run(["deadlines", "--overdue-when", "kind=deadline", "--table", "notes", "--why", "x"] + w)
                self.assertEqual(code, 2)
                self.assertIn("not a deadlines table", out)
                code, out = run(["deadlines", "--overdue-default", "--why", "back to the usual way"] + w)
                self.assertEqual(code, 0, out)
                self.assertEqual(ids(D.overdue(D.gather(ws).items)), ["D1", "D3", "D4"])

    def test_the_calendar_file(self):
        ws, sid = self.ws("court-matter")
        O.add(ws, "Pay support; on time, always", "day 1 of each month", starts="2026-03-01", owed_by="the party", why="the order")
        R.create(ws, "deadline", {"due": "2026-03-27", "what": "A very long deadline description " * 4, "status": "open"}, why="made-up")
        items = [d for d in D.gather(ws, horizon=60).items if d.day]
        one = D.ics(ws, items, stamp="20260320T120000Z")
        two = D.ics(ws, items, stamp="20260321T120000Z")
        self.assertTrue(one.startswith("BEGIN:VCALENDAR\r\n") and one.endswith("END:VCALENDAR\r\n"))
        uids = [x for x in one.split("\r\n") if x.startswith("UID:")]
        self.assertEqual(len(uids), one.count("BEGIN:VEVENT"))
        self.assertEqual(uids, [x for x in two.split("\r\n") if x.startswith("UID:")], "the ids never change")
        self.assertIn("DTSTART;VALUE=DATE:20260401", one)
        self.assertIn("Pay support\\; on time\\, always", one, "text escaped as the format asks")
        self.assertTrue(all(len(x.encode("utf-8")) <= 75 for x in one.split("\r\n")), "long lines folded")
        out = self.base / "dl.ics"
        code, text = run(["deadlines", "--ics", str(out), "-w", str(ws.root)])
        self.assertEqual(code, 0, text)
        self.assertIn("BEGIN:VEVENT", out.read_text(encoding="utf-8"))

    def test_the_commands(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, sid = self.ws(profile)
                rtype, date_field, yes, _ = TRIGGER[profile]
                w = ["-w", str(ws.root)]
                code, out = run(["obligation", "add", "File a statement of assets", "--rule", "30 days after", "--trigger", rtype,
                                 "--owed-by", "the party", "--quote", "the party shall file a statement of assets", "--at", f"{sid}#l2",
                                 "--why", "the order"] + w)
                self.assertEqual(code, 0, out)
                self.assertIn("30 calendar days after a new", out)
                args = ["record", "add", rtype, "--set", f"{date_field}=2026-03-02"] + [x for k, v in yes.items() for x in ("--set", f"{k}={v}")]
                code, out = run(args + ["--why", "made-up"] + w)
                self.assertEqual(code, 0, out)
                self.assertIn("This started 1 deadline", out)
                self.assertIn("due 2026-04-01", out)
                code, out = run(["deadlines", "--json"] + w)
                data = json.loads(out)
                self.assertEqual([d["due"] for d in data["upcoming"]], ["2026-04-01"])
                code, out = run(["obligations"] + w)
                self.assertIn("next: 2026-04-01", out)
                code, out = run(["deadline", "done", data["upcoming"][0]["id"], "--why", "filed"] + w)
                self.assertEqual(code, 0, out)
                code, out = run(["deadlines"] + w)
                self.assertIn("Next 30 days (0).", out)
                code, out = run(["obligation", "add", "x", "--rule", "whenever", "--why", "bad"] + w)
                self.assertEqual(code, 2)
                self.assertIn("does not read the rule", out)


class ObligationAndDeadlineHardeningTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.saved_today = os.environ.get("COLLATOR_TODAY")
        os.environ["COLLATOR_TODAY"] = "2026-03-20"

    def tearDown(self):
        if self.saved_today is None:
            os.environ.pop("COLLATOR_TODAY", None)
        else:
            os.environ["COLLATOR_TODAY"] = self.saved_today
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_sec19_obligation_add_hides_fenced_tables_and_phrase_oracles(self):
        from unittest import mock
        from _helpers import fence_for_index

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard19-{profile}", profile)
                ai_fence = AI_FENCE[profile]
                strict_fence = fence_for_index(ws.profile)
                rtype, date_field, yes, _ = TRIGGER[profile]
                text_field = next(iter(yes))

                fenced_csv = self.base / f"fenced_tbl-{profile}.csv"
                fenced_csv.write_text("id,date,note\nF1,2026-01-01,initial fenced phrase\n", encoding="utf-8")
                TB.add_table(ws, fenced_csv, name="fenced_tbl", schema={"id": "id"}, fences=[ai_fence], why="fenced table")

                open_csv = self.base / f"open_tbl-{profile}.csv"
                open_csv.write_text("id,date,note\nO1,2026-01-05,routine entry\n", encoding="utf-8")
                TB.add_table(ws, open_csv, name="open_tbl", schema={"id": "id"}, why="open table")

                # Add AI-fenced and index-fenced trigger records holding secret phrases.
                ai_rec = R.create(ws, rtype, {date_field: "2026-01-01", text_field: "alpha fenced secret"},
                                  fences=[ai_fence], why="ai fenced")
                R.create(ws, rtype, {date_field: "2026-01-02", text_field: "beta strict secret"},
                         fences=[strict_fence], why="strict fenced")

                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(O.ObligationError) as e_unknown:
                        O.add(ws, "Probe unknown", "1 day after", trigger="nosuch", why="probe")
                    self.assertNotIn("fenced_tbl", str(e_unknown.exception))
                    self.assertIn("open_tbl", str(e_unknown.exception))

                    with self.assertRaises(O.ObligationError) as e_fenced:
                        O.add(ws, "Probe fenced tbl", "1 day after", trigger="fenced_tbl: initial fenced", why="probe")
                    self.assertNotIn("tables: fenced_tbl", str(e_fenced.exception))

                    with self.assertRaises(O.ObligationError):
                        O.add(ws, "Probe fenced field", "1 day after", trigger="fenced_tbl.note", why="probe")
                    with self.assertRaises(O.ObligationError):
                        O.add(ws, "Probe fenced row", "1 day after", trigger="fenced_tbl/F1", why="probe")
                    with self.assertRaises(O.ObligationError):
                        O.add(ws, "Probe fenced rec", "1 day after", trigger=ai_rec["id"], why="probe")

                    # Phrase/date oracle over fenced records of an open record type must return 0 made / 0 waiting.
                    _, caught_ai = O.add(ws, "Probe ai phrase", "1 day after", trigger=f"{rtype}: alpha fenced secret", why="probe")
                    _, caught_idx = O.add(ws, "Probe idx phrase", "1 day after", trigger=f"{rtype}: beta strict secret", why="probe")
                    _, caught_ctrl = O.add(ws, "Probe ctrl phrase", "1 day after", trigger=f"{rtype}: banana", why="probe")
                    for caught in (caught_ai, caught_idx, caught_ctrl):
                        self.assertEqual(caught["made"], [])
                        self.assertEqual(caught["waiting"], 0)
                        self.assertIsNone(caught["earliest"])

                    # obligations.run() under assistant mode must also withhold fenced records.
                    self.assertEqual(O.run(ws, why="assistant run")["made"], [])

    def test_sec33_and_chk32_deadlines_withhold_fenced_triggers_rules_problems_closed_and_proof_cols(self):
        from unittest import mock
        from collator import tablerules as TR

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard33-{profile}", profile)
                ai_fence = AI_FENCE[profile]
                rtype, date_field, yes, _ = TRIGGER[profile]
                text_field = next(iter(yes))

                # 1. Recurring obligation triggered by a fenced event.
                fenced_trig = R.create(ws, rtype, {date_field: "2026-01-10", text_field: "Secret milestone"},
                                       fences=[ai_fence], why="fenced trigger")
                O.add(ws, "Recurring after milestone", "monthly", trigger=rtype, why="open recurring")

                # 2. Fenced obligation with a broken rule (obl.problem).
                bad_obl = R.create(ws, "obligation", {"duty": "Hidden broken duty", "rule": "not a rule"},
                                   fences=[ai_fence], why="broken fenced obligation")

                # 3. Fenced-as-a-whole deadlines table with an overdue rule.
                dl_secret = self.base / f"deadlines_secret-{profile}.csv"
                dl_secret.write_text("id,due,what,status\nS1,2026-03-01,Secret school task,OPEN\n", encoding="utf-8")
                TB.add_table(ws, dl_secret, name="deadlines_secret", schema={"id": "id"}, fences=[ai_fence], why="secret dl")
                D.set_overdue(ws, ["status=OPEN"], table="deadlines_secret", why="secret rule")

                # 4. Open recurring obligation whose 2026-02-01 occurrence is marked done and then fenced.
                obl_closed, _ = O.add(ws, "Monthly check-in", "day 1 of each month", starts="2026-01-01", why="monthly")
                marked = D.set_status(ws, f"{obl_closed['id']}@2026-02-01", "done", why="completed")
                R.set_fences(ws, marked["id"], [ai_fence], why="fence completed deadline")

                # 5. shown_to_ai re-verified via tablerules.shown_to_ai when a column later becomes a proof column.
                dl_open = self.base / f"deadlines-{profile}.csv"
                dl_open.write_text("id,due,what,status,note\nD1,2026-03-25,Open task,OPEN,open/a.txt\n"
                                   "D2,2026-03-26,Proof-fenced task,OPEN,minor/secret_proof.pdf\n", encoding="utf-8")
                TB.add_table(ws, dl_open, name="deadlines",
                             schema={"id": "id", "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]}, why="v1")
                TR.set_shown_to_ai(ws, "deadlines", ["due", "what", "note"], why="before rests_on")
                # Now re-import declaring note as a proof column (rests_on).
                TB.add_table(ws, dl_open, name="deadlines",
                             schema={"id": "id", "rests_on": [{"source": "note"}],
                                     "fences_by_path": [{"match": "^minor/", "fence": ai_fence}]}, why="v2 rests_on")

                # Verify assistant gather() and export gather()
                for kwargs in ({"exclude_ai": True}, {"exclude_export": True}):
                    g = D.gather(ws, **kwargs)
                    self.assertFalse(any(d.trigger == fenced_trig["id"] for d in g.items), "fenced recurring trigger withheld")
                    self.assertFalse(any(bad_obl["id"] in p for p in g.problems), "fenced obl.problem withheld")
                    self.assertNotIn("deadlines_secret", g.rules, "fenced table omitted from out.rules")
                    self.assertNotIn(f"{obl_closed['id']}@2026-02-01", [d.id for d in g.items],
                                     "closed fenced occurrence must not re-open")
                # The proof column source_doc was stripped even though raw rules still listed it.
                g_ai = D.gather(ws, exclude_ai=True)
                d2 = next(d for d in g_ai.items if d.id == "deadlines/D2")
                self.assertNotIn("secret_proof.pdf", json.dumps(d2.as_dict()))
                # Verify .ics export also omits fenced recurring trigger occurrences and closed fenced occurrence.
                cal = D.ics(ws, [d for d in D.gather(ws, exclude_export=True).items if d.state not in D.CLOSED and d.day])
                self.assertNotIn("Recurring after milestone", cal)
                self.assertNotIn("20260201", cal)

                # 6. set_overdue / set_open under assistant mode hide deadlines_secret.
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(D.DeadlineError) as e_sec:
                        D.set_overdue(ws, ["status=OPEN"], table="deadlines_secret", why="probe")
                    self.assertNotIn("deadlines_secret is fenced", str(e_sec.exception))
                    self.assertNotIn("deadlines_secret.", str(e_sec.exception))
                    with self.assertRaises(D.DeadlineError) as e_bad:
                        D.set_open(ws, ["status=OPEN"], table="nosuch_dl", why="probe")
                    self.assertNotIn("deadlines_secret", str(e_bad.exception))

                # 7. Fenced obligation triggered by an open record must not expose deadline or error via O.LAST in assistant mode.
                O.add(ws, "Fenced duty on open event", "5 days after", trigger=f"{rtype}: trigger_token",
                      fences=[ai_fence], why="fenced duty")
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    R.create(ws, rtype, {date_field: "2026-03-19", text_field: "open trigger_token"}, why="open add")
                    self.assertEqual(O.LAST["made"], [], "assistant mode withholds newly triggered fenced deadline from LAST")
                    self.assertEqual(O.LAST["problems"], [], "assistant mode withholds fenced obligation error from LAST")
                # The person sees the deadline owed and can create it cleanly.
                self.assertTrue(any(p["obligation"].duty == "Fenced duty on open event" for p in D.gather(ws).owed))
                O.run(ws, why="person catches up")
                self.assertTrue(any(d.what == "Fenced duty on open event" for d in D.gather(ws).items))

    def test_sec48_retroactive_cross_firing_retired_item_day0_business_units_and_year0(self):
        # 1. parse_rule rejects day 0 and business/court/working on non-day units.
        for bad in (
            "day 0 of each month",
            "0th of each month",
            "monthly on day 0",
            "day zero of each month",
            "5 business weeks after",
            "2 court months after",
            "1 working year after",
        ):
            with self.subTest(bad_rule=bad):
                with self.assertRaises(O.ObligationError):
                    O.parse_rule(bad)
        self.assertEqual(O.parse_rule("last day of each month").day, 0)
        self.assertEqual(O.parse_rule("monthly on the last day").day, 0)
        self.assertEqual(O.parse_rule("2 calendar weeks after").business, False)

        # 2. Due year 0000 never crashes first_day()/last_day() or gather().
        for raw_due in ("0000", "0000-03", "0000-00"):
            d = D.Due(id="deadlines/Z1", what="Bad year", due=raw_due)
            self.assertIsNone(d.first_day())
            self.assertIsNone(d.last_day())

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard48-{profile}", profile)
                # Deadlines table containing 0000 date gathers cleanly as undated instead of crashing.
                bad_dl = self.base / f"bad_year-{profile}.csv"
                bad_dl.write_text("id,due,what,status\nZ1,0000,Legacy row,OPEN\n", encoding="utf-8")
                TB.add_table(ws, bad_dl, name="deadlines", why="bad year")
                g = D.gather(ws)
                self.assertEqual([x.id for x in D.undated(g.items)], ["deadlines/Z1"])

                # 3. Retroactive cross-firing in obligations.run().
                rtype, field, values = FIELD[profile]
                rec = R.create(ws, rtype, values, why="initial")
                obl_a, _ = O.add(ws, "First duty", "5 days after", trigger=f"{rtype}.{field}", why="obl A")
                R.update(ws, rec["id"], {field: "v2@example.test" if field == "email" else "Second"}, why="change before B")
                obl_b, _ = O.add(ws, "Later duty", "10 days after", trigger=f"{rtype}.{field}", why="obl B")
                res = O.run(ws, why="catch up")
                self.assertEqual(res["made"], [], "newer field obligation B must not fire retroactively on change before B")
                b_deadlines = [d for d in D.gather(ws).items if d.obligation == obl_b["id"]]
                self.assertEqual(b_deadlines, [])
                self.assertEqual(len([d for d in D.gather(ws).items if d.obligation == obl_a["id"]]), 1)

                # 4. Retired item trigger on a recurring obligation must stop recurring.
                t_type, t_date, t_yes, _ = TRIGGER[profile]
                t_rec = R.create(ws, t_type, {t_date: "2026-01-01", **t_yes}, why="trigger item")
                obl_item, _ = O.add(ws, "Monthly from item", "monthly", trigger=t_rec["id"], why="recurring item")
                self.assertTrue(O.next_dates(ws, O.get(ws, obl_item["id"]), dt.date(2026, 1, 1), dt.date(2026, 6, 1)))
                R.retire(ws, t_rec["id"], why="item retired")
                self.assertEqual(O.next_dates(ws, O.get(ws, obl_item["id"]), dt.date(2026, 1, 1), dt.date(2026, 6, 1)), [])
                self.assertFalse(any(d.obligation == obl_item["id"] for d in D.gather(ws).items))


if __name__ == "__main__":
    unittest.main()
