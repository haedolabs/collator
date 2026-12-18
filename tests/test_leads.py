import contextlib
import io
import json
import os
import tempfile
from decimal import Decimal
import unittest
from pathlib import Path
from unittest import mock

from collator import leads as L
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W
from collator.cli import main as cli_main
from collator.fsutil import read_json, write_json_atomic

from _helpers import PROFILES, TempCache

PERSON = {k: v for k, v in os.environ.items()
          if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
ASSISTANT = {**PERSON, "COLLATOR_ASSISTANT": "1"}
AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}


def states(ws, kind):
    return {(t, s, d): state for _, t, s, d, state in L._links(ws, kind)}


class LeadTests(unittest.TestCase):
    """Collator's own leads: each checked before it is proposed, and confirmed only by a person or a measure."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fresh(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        d = self.base / f"in-{profile}"
        d.mkdir()
        (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\nP2,Sam Okafor,sam@example.test\n",
                                      encoding="utf-8")
        (d / "facts.csv").write_text(
            "id,statement,date,amount,source\n"
            "F1,The blue car was sold by Robin Vale to a made-up dealer,2026-02-14,4100,letter.txt\n"
            "F2,The blue car was sold by Robin Vale to a made-up dealer,2026-02-14,4100,letter.txt\n"
            "F3,Rent for the made-up flat was paid in full,2026-03-01,1850,mynotes.txt\n"
            "F4,Sam Okafor and Robin Vale met at the made-up library,,,\n", encoding="utf-8")
        (d / "ledger.csv").write_text("id,what,date,amount,category\n"
                                      "L1,Rent for the made-up flat was paid in full,2026-03-01,1850,housing\n", encoding="utf-8")
        (d / "letter.txt").write_text("Made-up letter.\n\nOn February 14, 2026 the blue car was sold for $4,100.\n"
                                      "The dealer paid by check.\n", encoding="utf-8")
        (d / "mynotes.txt").write_text("Rent for the flat was paid on March 1, 2026: $1,850.\n", encoding="utf-8")
        S.add_paths(ws, [d / "letter.txt"])
        S.add_paths(ws, [d / "mynotes.txt"], fences=["notes"])
        TB.add_table(ws, d / "people.csv", why="made-up people")
        TB.add_table(ws, d / "facts.csv", base=d, why="made-up facts")
        TB.add_table(ws, d / "ledger.csv", why="made-up ledger")
        return ws

    def test_each_kind_is_checked_first_and_proposed_as_a_lead(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                counts = L.propose(ws)
                rests = states(ws, "rests_on")
                self.assertEqual({s for _, s, _ in rests}, {"facts/F1", "facts/F2"})  # F3 is only in a note
                self.assertTrue(all(d.startswith("src-") and "#l" in d for _, _, d in rests))
                self.assertEqual(set(states(ws, "about")),
                                 {("about", "facts/F1", "people/P1"), ("about", "facts/F2", "people/P1"),
                                  ("about", "facts/F4", "people/P1"), ("about", "facts/F4", "people/P2")})
                # F1 and F2, two rows of one table, are never proposed; F3 and the ledger's row are one payment
                self.assertEqual(set(states(ws, "same_as")), {("same_as", "facts/F3", "ledger/L1")})
                self.assertEqual(counts, {"rests_on": 2, "about": 4, "same_as": 1,
                                          "transfer_same_day": 0, "transfer_1_to_7_days": 0, "item_transaction": 0})
                self.assertTrue(all(v == "lead" for k in L.KINDS for v in states(ws, k).values()))
                rel = next(r for r in store.relationships_at(ws, "facts/F4") if r["type"] == "about")
                self.assertTrue(rel["lead"])
                self.assertEqual(L.propose(ws), counts)  # a second run finds the same, and writes nothing new

    def test_same_as_needs_every_number_and_about_leaves_a_column_of_names(self):
        ws = W.init(self.base / "ws-rows", "court-matter")
        d = self.base / "rows"
        d.mkdir()
        (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
        rows = "".join(f"C{i},Robin Vale,made-up grocery store purchase on the card,2026-{i:02d},120\n" for i in range(1, 13))
        (d / "card.csv").write_text("id,holder,what,month,amount\n" + rows, encoding="utf-8")
        (d / "notes.csv").write_text("id,text\nN1,Robin Vale called the made-up school about the pickup time\n", encoding="utf-8")
        for f in ("people.csv", "card.csv", "notes.csv"):
            TB.add_table(ws, d / f, why="made up")
        with mock.patch.object(L, "COMMON_MIN", 10):  # 12 card rows name Robin in their holder column
            about = {s for _, s, _ in L.find_about(ws)}
        self.assertEqual(about, {"notes/N1"})  # the holder column names Robin on every card row
        self.assertEqual(L.find_same_as(ws), [])  # twelve months, the same amount: not one thing

    def test_same_recipients_do_not_make_two_messages_one(self):
        ws = W.init(self.base / "ws-mail", "court-matter")
        d = self.base / "mail"
        d.mkdir()
        to = ";".join(f"parent{i}@example.test" for i in range(40))
        (d / "inbox.csv").write_text(f"id,subject,date,to\nA,Made-up school luncheon this week,2026-10-22,{to}\n", encoding="utf-8")
        (d / "archive.csv").write_text(f"id,subject,date,to\nB,Made-up spirit week and parade notes,2026-10-22,{to}\n", encoding="utf-8")
        for f in ("inbox.csv", "archive.csv"):
            TB.add_table(ws, d / f, why="made up")
        self.assertEqual(L.find_same_as(ws), [])

    def test_the_place_is_the_line_that_holds_every_figure(self):
        from collator.locators import Locator

        lines = [(Locator("src-000000000001", "lines", None, n), t) for n, t in enumerate([
            "Made-up statement", "02/14/2026 Made-up dealer deposit", "Balance 9,999.00", "02/15/2026 Grocery 4,100.00"], 1)]
        self.assertIsNone(L.proving_place("blue car sold to the dealer, 2026-02-14, 4100", lines))  # date and amount apart
        lines[1] = (lines[1][0], "02/14/2026 Made-up dealer deposit 4,100.00")
        self.assertEqual(L.proving_place("blue car sold to the dealer, 2026-02-14, 4100", lines), "src-000000000001#l2")

    def test_a_place_holds_only_with_its_dates_and_figures(self):
        self.assertTrue(L.holds_at("sold on 2026-02-14 for 4100", "On February 14, 2026 it sold for $4,100."))
        self.assertFalse(L.holds_at("sold on 2026-02-14 for 4100", "On February 14, 2026 it sold for $4,200."))
        self.assertFalse(L.holds_at("the car was sold", "the car was sold"))  # nothing to check: never proposed
        self.assertFalse(L.holds_at("the blue sedan sold on 2026-02-14", "February 14, 2026: the blue sedan was sold"))  # one fact

    def test_verdicts_measure_and_confirm_only_by_a_person(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fresh(profile)
                L.propose(ws)
                about = {(s, d): lid for lid, _, s, d, _ in L._links(ws, "about")}
                with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(L.LeadError):
                        L.judge(ws, [(about[("facts/F1", "people/P1")], "yes")], why="made up")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    L.judge(ws, [(about[("facts/F1", "people/P1")], "yes"), (about[("facts/F4", "people/P2")], "no")],
                            why="checked the made-up originals")
                    s = states(ws, "about")
                    self.assertEqual(s[("about", "facts/F1", "people/P1")], "live")
                    self.assertNotIn(("about", "facts/F4", "people/P2"), s)
                    with self.assertRaises(L.LeadError):
                        L.confirm_kind(ws, "about", why="too soon")  # 1 of 2, and far fewer than 30
                    with mock.patch.object(L, "MIN_JUDGED", 2), mock.patch.object(L, "PRECISION", 0.5):
                        m = L.confirm_kind(ws, "about", why="measured")
                    self.assertEqual((m["judged"], m["right"]), (2, 1))
                    self.assertTrue(all(v == "live" for v in states(ws, "about").values()))
                    L.propose(ws, ["about"])  # a later run: the wrong one stays out, the rest stay confirmed
                    s = states(ws, "about")
                    self.assertNotIn(("about", "facts/F4", "people/P2"), s)
                    self.assertTrue(all(v == "live" for v in s.values()))
                    L.unconfirm_kind(ws, "about", why="undo")
                    s = states(ws, "about")
                    self.assertEqual(s[("about", "facts/F1", "people/P1")], "live")  # a person's yes stays
                    self.assertEqual(s[("about", "facts/F2", "people/P1")], "lead")
                    store.drop(ws)  # made again from the log: the same states
                    self.assertEqual(states(ws, "about"), s)
                    RL.confirm(ws, about[("facts/F2", "people/P1")], why="checked it")  # `collator confirm` is a yes
                    self.assertEqual(states(ws, "about")[("about", "facts/F2", "people/P1")], "live")
                    self.assertEqual(L.measure(ws, "about")["judged"], 3)

    def test_a_lead_draws_as_a_lead_on_the_map_until_confirmed(self):
        from collator import graph as GR

        ws = self.fresh("court-matter")
        L.propose(ws, ["rests_on"])
        place = next(d for _, s, d in states(ws, "rests_on") if s == "facts/F1")

        def style():
            m = GR.build(ws, ["facts/F1"])
            try:
                return next(x["style"] for x in m.links.values() if x["from"] == place and x["to"] == "facts/F1")
            finally:
                m.close()

        self.assertEqual(style(), "lead")
        lid = next(lid for lid, _, s, d, _ in L._links(ws, "rests_on") if s == "facts/F1")
        with mock.patch.dict(os.environ, PERSON, clear=True):
            L.judge(ws, [(lid, "yes")], why="checked the made-up letter")
        self.assertNotEqual(style(), "lead")


class TypedByAPersonTests(unittest.TestCase):
    """A verdict is typed at a terminal: a command an assistant starts cannot answer the question it asks."""

    setUp, tearDown, fresh = LeadTests.setUp, LeadTests.tearDown, LeadTests.fresh

    def run_cli(self, args, answers=(), tty=True):
        import contextlib
        import io

        from collator.cli import main

        out = io.StringIO()
        feed = iter(answers)
        with mock.patch.dict(os.environ, PERSON, clear=True), mock.patch("sys.stdin.isatty", return_value=tty), \
                mock.patch("builtins.input", lambda prompt="": next(feed)), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(out):
            code = main(args)
        return code, out.getvalue()

    def test_review_judge_and_their_questions(self):
        ws = self.fresh("court-matter")
        L.propose(ws, ["about"])
        w = ["-w", str(ws.root)]
        code, out = self.run_cli(["leads", "review", "about", *w], tty=False)
        self.assertNotEqual(code, 0)
        self.assertEqual(L.measure(ws, "about")["judged"], 0)
        code, out = self.run_cli(["leads", "review", "about", "--seed", "1", *w], answers=["y", "x", "n", "s", "q"])
        self.assertEqual(code, 0, out)
        self.assertEqual((L.measure(ws, "about")["judged"], L.measure(ws, "about")["right"]), (2, 1))
        lid = L.sample(ws, "about", n=1)[0]["id"]
        f = self.base / "verdicts.csv"
        f.write_text(f"link,verdict\n{lid},yes\n", encoding="utf-8")
        code, out = self.run_cli(["leads", "judge", "--file", str(f), "--why", "made up", *w], answers=["no"])
        self.assertNotEqual(code, 0)  # not typed yes: nothing recorded
        self.assertEqual(L.measure(ws, "about")["judged"], 2)
        code, out = self.run_cli(["leads", "judge", "--file", str(f), "--why", "made up", *w], answers=["yes"])
        self.assertEqual(code, 0, out)
        self.assertEqual(L.measure(ws, "about")["judged"], 3)


class SourceOfTruthTests(unittest.TestCase):
    """A row that names its file rests on that file alone; an analysis made from the rows never proves them."""

    setUp, tearDown = LeadTests.setUp, LeadTests.tearDown

    def test_the_named_file_and_never_an_analysis(self):
        ws = W.init(self.base / "ws-truth", "court-matter")
        d = self.base / "truth"
        d.mkdir()
        (d / "statement.txt").write_text("Made-up statement\n03/02/2026 Made-up grocer 161.40\n", encoding="utf-8")
        (d / "other.txt").write_text("Another made-up file\n03/02/2026 Made-up grocer 161.40\n", encoding="utf-8")
        (d / "analysis.md").write_text("| 2026-03-02 | Made-up grocer | 161.40 | 2026-03-09 | Made-up baker | 118.25 |\n", encoding="utf-8")
        (d / "ledger.csv").write_text("id,date,payee,amount,source\nL1,2026-03-02,Made-up grocer,161.40,statement.txt\n"
                                      "L2,2026-03-09,Made-up baker,118.25,\nL3,2026-03-02,Made-up grocer,161.40,missing.txt\n",
                                      encoding="utf-8")
        S.add_paths(ws, [d / "statement.txt", d / "other.txt", d / "analysis.md"])
        TB.add_table(ws, d / "ledger.csv", base=d, why="made up")
        statement = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "statement.txt")
        found = {s: dst for _, s, dst in L.find_rests_on(ws)}
        self.assertTrue(found["ledger/L1"].startswith(statement + "#"))  # the file it names, not the other copy
        self.assertNotIn("ledger/L2", found)  # names no file: no lead, wherever else it is written
        self.assertNotIn("ledger/L3", found)  # names a file that is not here: nothing stands in for it

    def test_a_text_copy_finds_its_original_without_a_base_folder(self):
        from collator.tables import SourceFinder

        ws = W.init(self.base / "ws-copy", "court-matter")
        d = self.base / "prod" / "MadeUp_Production"
        (d / "txt").mkdir(parents=True)
        (d / "MH001-MH004_Statement.txt").write_text("not this one\n", encoding="utf-8")
        (d / "MH001-MH004_Statement.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        S.add_paths(ws, [d / "MH001-MH004_Statement.csv"])
        sid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "MH001-MH004_Statement.csv")
        self.assertEqual(SourceFinder(ws).find("prod/MadeUp_Production/txt/MH001-MH004_Statement.ocr.txt"), sid)
        self.assertIsNone(SourceFinder(ws).find("prod/Other/txt/MH001-MH004_Statement.ocr.txt"))

    def test_a_copy_of_one_document_in_two_formats_and_a_table_with_no_base(self):
        from collator.tables import SourceFinder, finder_for

        ws = W.init(self.base / "ws-formats", "court-matter")
        case = self.base / "case"
        d = case / "Evidence" / "MadeUp_Insurer"
        (d / "txt").mkdir(parents=True)
        (d / "2026-09-14.Quote declined.png").write_bytes(b"\x89PNG\r\n\x1a\nnot a real picture")
        (d / "2026-09-14.Quote declined.pdf").write_bytes(b"%PDF-1.4 made up")
        (d / "2026-09-14.Export.pdf").write_bytes(b"%PDF-1.4 another made up")
        S.add_paths(ws, [d])
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        f = SourceFinder(ws)
        self.assertEqual(f.find("Evidence/MadeUp_Insurer/txt/2026-09-14.Quote declined.ocr.txt"), ids["2026-09-14.Quote declined.pdf"])
        self.assertEqual(f.find("Evidence/MadeUp_Insurer/txt/2026-09-14.Export.images.ocr.txt"), ids["2026-09-14.Export.pdf"])
        (case / "Data").mkdir()
        (case / "Data" / "docs.csv").write_text("id,title,path\nD1,Made-up export,Evidence/MadeUp_Insurer/2026-09-14.Export.pdf\n",
                                                encoding="utf-8")
        copy = self.base / "elsewhere"
        copy.mkdir()
        (copy / "2026-09-14.Export.pdf").write_bytes((d / "2026-09-14.Export.pdf").read_bytes())
        TB.add_table(ws, case / "Data" / "docs.csv", why="made up")  # no base: the folders around its own file
        from collator import store

        store.sync(ws)
        con = store.connect(ws)
        try:
            entry = store._table_entry(con, ws, "docs")
        finally:
            con.close()
        self.assertEqual(finder_for(ws, entry).find("Evidence/MadeUp_Insurer/2026-09-14.Export.pdf"), ids["2026-09-14.Export.pdf"])

    def test_an_amount_with_cents_is_a_figure(self):
        self.assertIn(Decimal("22.63"), L.facts("Pizzeria 22.63")[1])
        self.assertNotIn(Decimal("22"), L.facts("aisle 22")[1])

    def test_an_assistant_checks_only_when_the_person_lets_it(self):
        ws = LeadTests.fresh(self, "court-matter")
        L.propose(ws, ["about"])
        lid = L.sample(ws, "about", n=1)[0]["id"]
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaises(L.LeadError):
                L.judge(ws, [(lid, "yes")], why="an assistant read it")
            with self.assertRaises(L.LeadError):
                L.set_policy(ws, True, why="an assistant may not decide this")
        with mock.patch.dict(os.environ, PERSON, clear=True):
            L.set_policy(ws, True, why="the person lets the assistant check")
        with mock.patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            L.judge(ws, [(lid, "yes")], why="an assistant read the originals")
        m = L.measure(ws, "about")
        self.assertEqual((m["judged"], m["by_assistant"]), (1, 1))

    def test_an_assistant_proposes_but_confirm_and_unconfirm_kind_refuse_it(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = LeadTests.fresh(self, profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    L.propose(ws, ["about"])
                    about = [lid for lid, *_ in L._links(ws, "about")]
                    L.judge(ws, [(about[0], "yes"), (about[1], "yes")], why="person judged")
                    L.set_policy(ws, True, why="allow assistant verdicts only")
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    shown, withheld = L.propose(ws, ["about"], with_withheld=True)
                    self.assertEqual(shown["about"] + withheld["about"], len(about))
                    with mock.patch.object(L, "MIN_JUDGED", 2), mock.patch.object(L, "PRECISION", 0.5):
                        with self.assertRaises(L.LeadError) as cexc:
                            L.confirm_kind(ws, "about", why="assistant confirm")
                        self.assertEqual(cexc.exception.code, "person_only")
                with mock.patch.dict(os.environ, PERSON, clear=True), \
                        mock.patch.object(L, "MIN_JUDGED", 2), mock.patch.object(L, "PRECISION", 0.5):
                    L.confirm_kind(ws, "about", why="person confirm")
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    with self.assertRaises(L.LeadError) as uexc:
                        L.unconfirm_kind(ws, "about", why="assistant unconfirm")
                    self.assertEqual(uexc.exception.code, "person_only")
                self.assertIsNotNone(L.confirmation(ws, "about"))

    def test_sample_withholds_ai_fenced_leads_in_api_text_and_json(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"sample-sec-{profile}", profile)
                d = self.base / f"sample-in-{profile}"
                d.mkdir()
                (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
                (d / "open_notes.csv").write_text("id,text\nN1,Robin Vale visited the open library\n", encoding="utf-8")
                (d / "zinnia_secret.csv").write_text(
                    "id,text\nZ1,Robin Vale attended the secret zinnia intake\n", encoding="utf-8",
                )
                TB.add_table(ws, d / "people.csv", why="invented people")
                TB.add_table(ws, d / "open_notes.csv", why="invented open notes")
                TB.add_table(ws, d / "zinnia_secret.csv", fences=[AI_FENCE[profile]], why="invented fenced table")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    L.propose(ws, ["about"])
                    full_sample, full_withheld = L.sample(ws, "about", n=10, seed=1, with_withheld=True)
                    self.assertEqual(len(full_sample), 2)
                    self.assertEqual(full_withheld, 0)
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    ai_sample, ai_withheld = L.sample(ws, "about", n=10, seed=1, with_withheld=True)
                    self.assertEqual(len(ai_sample), 1)
                    self.assertEqual(ai_withheld, 1)
                    self.assertEqual(ai_sample[0]["from"], "open_notes/N1")
                    # CLI text and --json must never leak fenced table name, ID, or field text
                    for extra in ([], ["--json"]):
                        buf = io.StringIO()
                        with mock.patch.object(RL, "describe", wraps=RL.describe) as spy, \
                                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                            code = cli_main(["leads", "sample", "about", "--seed", "1", *extra, "-w", str(ws.root)])
                        out = buf.getvalue()
                        self.assertEqual(code, 0, out)
                        self.assertNotIn("zinnia", out.lower())
                        self.assertNotIn("Z1", out)
                        for call in spy.call_args_list:
                            self.assertNotIn("zinnia_secret", call.args[1])
                        if "--json" in extra:
                            payload = json.loads(out)
                            self.assertEqual(payload["withheld"], 1)
                            self.assertEqual([item["from"] for item in payload["sample"]], ["open_notes/N1"])
                        else:
                            self.assertIn("1 lead(s) touching material fenced from AI left out", out)

    def test_find_rests_on_respects_custom_evidence_blocking_fence_policy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"custom-ev-{profile}", profile)
                cfg_path = ws.root / W.CONFIG
                cfg = read_json(cfg_path)
                cfg.setdefault("profile_overrides", {}).setdefault("fences", {})["working_memo"] = {
                    "description": "Custom memo fence kept out of evidence",
                    "keeps_out": ["evidence"],
                }
                write_json_atomic(cfg_path, cfg)
                ws = W.open_workspace(ws.root)
                d = self.base / f"custom-in-{profile}"
                d.mkdir()
                (d / "memo.txt").write_text("On March 5, 2026 the invented rent was $1,900.\n", encoding="utf-8")
                (d / "proof.txt").write_text("On March 6, 2026 the invented utility bill was $240.\n", encoding="utf-8")
                (d / "facts.csv").write_text(
                    "id,statement,date,amount,source\n"
                    "F1,The invented rent payment was made,2026-03-05,1900,memo.txt\n"
                    "F2,The invented utility bill was paid,2026-03-06,240,proof.txt\n",
                    encoding="utf-8",
                )
                S.add_paths(ws, [d / "memo.txt"], fences=["working_memo"])
                S.add_paths(ws, [d / "proof.txt"])
                TB.add_table(ws, d / "facts.csv", base=d, why="invented facts")
                found = {src for _, src, _ in L.find_rests_on(ws)}
                self.assertEqual(found, {"facts/F2"})
                self.assertNotIn("facts/F1", found)

    def test_assistant_cannot_judge_or_lookup_ai_fenced_leads_across_kinds(self):
        from collator import ROOT, package_tables, packages

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"judge-fence-{profile}", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                d = self.base / f"judge-fence-in-{profile}"
                d.mkdir()
                (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
                (d / "zinnia_secret.csv").write_text(
                    "id,text\nZ1,Robin Vale visited the fenced clinic\n", encoding="utf-8",
                )
                (d / "txns.csv").write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-04-10,Checking,USD,-100.00,TRANSFER OUT,Aster\n"
                    "T2,2090-04-10,Savings,USD,100.00,TRANSFER IN,Aster\n"
                    "T3,2090-04-12,Checking,USD,-45.00,CHECK 104,Aster\n",
                    encoding="utf-8",
                )
                (d / "check.txt").write_text("Check 104 for $45.00 dated 2090-04-10.\n", encoding="utf-8")
                check_sid = S.add_paths(ws, [d / "check.txt"]).added[0]["id"]
                (d / "items.csv").write_text(
                    "id,item,type,number,date,amount,currency,account_number,source_place,status,payee,payor,memo\n"
                    f"I1,CHK-104,check,104,2090-04-10,45.00,USD,0001,{check_sid}#l1,reviewed,Hardware Co,Aster,Supplies\n",
                    encoding="utf-8",
                )
                TB.add_table(ws, d / "people.csv", why="invented people")
                TB.add_table(ws, d / "zinnia_secret.csv", fences=[AI_FENCE[profile]], why="invented fenced table")
                package_tables.import_table(ws, "accounting", "transactions", d / "txns.csv", table="txns", why="invented txns")
                package_tables.import_table(ws, "statement-ledger", "items", d / "items.csv", table="items", why="invented items")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    L.propose(ws, ["about", "transfer_same_day", "item_transaction"])
                    L.set_policy(ws, True, why="allow assistant on visible leads only")
                    about_lid = L._links(ws, "about")[0][0]
                    xfer_lid = L._links(ws, "transfer_same_day")[0][0]
                    item_lid = L._links(ws, "item_transaction")[0][0]

                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    for kind, lid in (
                        ("about", about_lid),
                        ("transfer_same_day", xfer_lid),
                        ("item_transaction", item_lid),
                    ):
                        sample_rows, withheld = L.sample(ws, kind, n=10, seed=1, with_withheld=True)
                        self.assertEqual((sample_rows, withheld), ([], 1))
                        with self.assertRaises(L.LeadError) as lex:
                            L.link_of(ws, lid)
                        self.assertEqual(str(lex.exception), f"No lead {lid}.")
                        for verdict in ("yes", "no"):
                            with self.assertRaises(L.LeadError) as jex:
                                L.judge(ws, [(lid, verdict)], why="assistant probe")
                            self.assertEqual(str(jex.exception), f"No lead {lid}.")
                            self.assertEqual(L.measure(ws, kind)["judged"], 0)

                # Opening only the financial fence allows assistant judging of financial leads,
                # while keeping the profile-fenced about lead blocked.
                W.set_fence_policy(ws.root, "financial", ["export"])
                ws = W.open_workspace(ws.root)
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    with self.assertRaises(L.LeadError):
                        L.judge(ws, [(about_lid, "yes")], why="still fenced")
                    res = L.judge(ws, [(xfer_lid, "yes"), (item_lid, "yes")], why="visible after override")
                    self.assertEqual(res["transfer_same_day"]["yes"], 1)
                    self.assertEqual(res["item_transaction"]["yes"], 1)
                self.assertEqual(L.measure(ws, "transfer_same_day")["by_assistant"], 1)
                self.assertEqual(L.measure(ws, "item_transaction")["by_assistant"], 1)
                self.assertEqual(L.measure(ws, "about")["judged"], 0)


if __name__ == "__main__":
    unittest.main()
