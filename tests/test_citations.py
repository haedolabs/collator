"""Version 2, slice 2: drafts keep their own citations (keys, Bates numbers, exhibits, markers), the
citation map, and the consistency checks, on made-up files under both profiles."""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from collator import checkrun
from collator import citations as C
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, make_pdf

ON_MAC = sys.platform == "darwin" and shutil.which("swiftc") is not None


def run_cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(argv)
    return code, out.getvalue()


def by(report, check, level=None):
    return [f for f in report["findings"] if f["check"] == check and (level is None or f["level"] == level)]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def write(self, rel, text):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p


class ReaderTests(Base):
    """The readers, on their own: what counts as a citation, and what does not."""

    def test_pages_and_labels(self):
        self.assertEqual(C.parse_pages("pp. 17-18, 20-21"), [(17, 18), (20, 21)])
        self.assertEqual(C.parse_pages("Table 1 p. 28"), [(28, 28)])
        self.assertEqual(C.parse_pages("variable 120"), [])
        self.assertEqual(C._expand("A-C"), ["A", "B", "C"])
        self.assertEqual(C._expand("A, B, and D"), ["A", "B", "D"])
        self.assertEqual(C._expand("1-3"), ["1", "2", "3"])
        self.assertEqual(C._expand("12-B and 12-C"), ["12-B", "12-C"])

    def test_citation_map_csv_neutralizes_formula_cells(self):
        import csv
        from collator import citemap as CM

        dangerous = ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1+1", "\r=1+1", "  =1+1", "\n+cmd")
        report = {"passages": [], "gaps": {"in scope": [
            {"how": "not cited", "item": "documents/A", "why": payload, "name": "invented"} for payload in dangerous
        ]}}
        rows = list(csv.DictReader(io.StringIO(CM.to_csv(report))))
        self.assertEqual([row["status"] for row in rows], ["not cited"] * len(dangerous))
        self.assertEqual([row["how"] for row in rows], ["'" + payload for payload in dangerous])

    def test_keys_are_read_only_where_they_are(self):
        ws = W.init(self.base / "ws", "research-archive")
        self.write("sources.csv", "id,title\ndoe2020,A study\n")
        TB.add_table(ws, self.base / "sources.csv", why="the bibliography")
        d = self.write("d.md", "Shown before [@doe2020, p. 3]. Write to pat@example.test or @nobody. Also @doe2020 [p. 4].\n"
                       "A key not here [@ghost2021; @doe2020, ch. 2].\n")
        from collator.drafts import take_in

        _, draft = take_in(ws, d)
        cites = C.read(ws, draft)
        names = [(c.name, c.level) for c in cites]
        self.assertIn(("@doe2020", "check"), names, "a row with no file is followed in part")
        self.assertIn(("@ghost2021", "stop"), names)
        self.assertEqual(sum(1 for c in cites if c.name == "@doe2020"), 3, "two bracketed, one in the text")
        self.assertNotIn("@nobody", [c.name for c in cites], "a bare @word that names no row is not a citation")
        self.assertFalse(any("example" in c.name for c in cites), "an email address is not a citation")


class CourtTests(Base):
    """Bates numbers and exhibits, through a document registry and an exhibit list."""

    def setUp(self):
        super().setUp()
        ev = self.base / "evidence"
        ev.mkdir()
        if ON_MAC:
            make_pdf(ev / "statement.pdf", [["BANK STATEMENT", "Opening balance $5,000.00"],
                                            ["Closing balance $4,213.55", "As of March 3, 2026"],
                                            ["Page three has the fees."]])
            make_pdf(ev / "order.pdf", [["ORDER", "The motion is granted."], ["So ordered."]])
        self.write("documents.csv", "id,type,title,path,bates_start,bates_end\n"
                   "D1,statement,Bank statement,evidence/statement.pdf,AB00010,AB00012\n"
                   "D2,order,Order,evidence/order.pdf,AB00013,AB00014\n")
        self.write("exhibits.csv", "exhibit,path,filing\nA,evidence/statement.pdf,motion-1\nB,evidence/order.pdf,motion-1\n"
                   "A,evidence/order.pdf,motion-2\n")

    def court(self):
        ws = W.init(self.base / "court", "court-matter")
        S.add_paths(ws, [self.base / "evidence"])
        for t in ("documents.csv", "exhibits.csv"):
            TB.add_table(ws, self.base / t, base=self.base, why="the registry")
        return ws

    @unittest.skipUnless(ON_MAC, "reads PDFs, which needs macOS")
    def test_bates_exhibits_and_the_map(self):
        ws = self.court()
        d = self.write("motion-1/draft.txt",
                       "The closing balance was $4,213.55 on March 3, 2026 (Ex. A at 2).\n"
                       "The statement shows “Closing balance $4,213.55” at AB00011.\n"
                       "The order followed. See Exhibit B.\n"
                       "The balance was $9,999.00 (Ex. A at 2).\n"
                       "Nothing holds AB00099, and Exhibit Z is not listed.\n"
                       "The rent was $1,850 in 2026.\n"
                       "Pages AB00010-11 open the statement.\n")
        report, md = checkrun.run(ws, d, options={"scope": ["documents"]})
        cites = {(f["text"], f["level"]) for f in by(report, "citation")}
        self.assertIn(("Ex. A at 2", "ok"), cites)
        self.assertIn(("AB00011", "ok"), cites)
        self.assertIn(("Exhibit B", "ok"), cites)
        self.assertIn(("AB00099", "stop"), cites)
        self.assertIn(("Exhibit Z", "stop"), cites)
        a2 = next(f for f in by(report, "citation") if f["text"] == "Ex. A at 2")
        self.assertTrue(a2["evidence"].endswith("#p2"), a2)
        rng = next(f for f in by(report, "citation") if f["text"].startswith("AB00010"))
        self.assertIn("pages 1-2 of statement.pdf", rng["message"])

        quotes = by(report, "quote", "ok")
        self.assertEqual(len(quotes), 1, by(report, "quote"))
        self.assertIn("where AB00011 leads", quotes[0]["message"])
        figures = {(f["text"], f["level"]) for f in by(report, "figure")}
        self.assertIn(("$4,213.55", "ok"), figures)
        self.assertIn(("March 3, 2026", "ok"), figures)
        self.assertIn(("$9,999.00", "check"), figures)

        m = report["map"]
        uncited = [r["text"].strip() for r in m["passages"] if r["status"] == "uncited"]
        self.assertEqual(uncited, ["The rent was $1,850 in 2026."])
        scope = {x["item"]: x["how"] for x in m["gaps"]["in scope"]}
        self.assertEqual(scope, {"documents/D1": "cited", "documents/D2": "its file is cited"})
        page = (md.parent / report["map_files"]["html"]).read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertIn("Citation map", page)
        self.assertIn("documents/D1", page)
        self.assertTrue((md.parent / report["map_files"]["csv"]).read_text(encoding="utf-8").startswith("passage,where,status"))

    @unittest.skipUnless(ON_MAC, "reads PDFs, which needs macOS")
    def test_exhibit_labels_that_repeat(self):
        ws = self.court()
        elsewhere = self.write("drafts-elsewhere/note.txt", "See Exhibit A.\n")
        report, _ = checkrun.run(ws, elsewhere, ["citation"])
        f = by(report, "citation")[0]
        self.assertEqual(f["level"], "check")
        self.assertIn("--exhibits", f["message"])
        report, _ = checkrun.run(ws, elsewhere, ["citation"], {"exhibits": "motion-2"})
        f = by(report, "citation")[0]
        self.assertEqual(f["level"], "ok", f)
        self.assertIn("order.pdf", f["message"])

    @unittest.skipUnless(ON_MAC, "reads PDFs, which needs macOS")
    def test_sealing_records_what_the_draft_cites(self):
        ws = self.court()
        d = self.write("motion-1/filed.txt", "The closing balance was $4,213.55 (Ex. A at 2).\n")
        code, out = run_cli(["check", str(d), "--seal", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        self.assertIn("The citation map:", out)
        cited_by = [n for n in RL.neighbors(ws, "exhibits/1") if n["type"] == "cites"]
        self.assertEqual(len(cited_by), 1)
        self.assertTrue(cited_by[0]["other"].startswith("drf-"))
        self.assertEqual(cited_by[0]["name"], "cited by")
        code, out = run_cli(["trace", "exhibits/1", "-w", str(ws.root)])
        self.assertIn("the draft filed.txt", out)


class KeyTests(Base):
    """Pandoc keys through a table describing sources, with printed pages placed in the file."""

    @unittest.skipUnless(ON_MAC, "reads PDFs, which needs macOS")
    def test_keys_and_printed_pages(self):
        papers = self.base / "papers"
        papers.mkdir()
        make_pdf(papers / "doe2020.pdf", [["A STUDY", "Introduction.", "101"],
                                          ["The effect was r = .21 across 120 cases.", "102"],
                                          ["Discussion.", "103"]])
        self.write("papers/roe2019.txt", "Children described the house in detail.\n")
        self.write("sources.jsonl", json.dumps({"id": "doe2020", "title": "A study", "page": "101-103", "path": "papers/doe2020.pdf"})
                   + "\n" + json.dumps({"id": "roe2019", "title": "Notes", "path": "papers/roe2019.txt"})
                   + "\n" + json.dumps({"id": "nofile2018", "title": "An older study"}) + "\n")
        ws = W.init(self.base / "ws", "research-archive")
        S.add_paths(ws, [papers])
        TB.add_table(ws, self.base / "sources.jsonl", name="sources", base=self.base, why="the bibliography")
        d = self.write("manuscript.md",
                       "# A re-analysis\n\n"
                       "The effect was r = .21 [@doe2020, p. 102].\n"
                       "Roe wrote that “Children described the house in detail” [@roe2019].\n"
                       "An older study agreed [@nofile2018, p. 4].\n"
                       "A key that is not here [@ghost2021].\n"
                       "As @doe2020 [p. 103] says, more work is needed.\n"
                       "The effect was r = .12 [@doe2020, p. 102].\n")
        report, _ = checkrun.run(ws, d)
        cites = {f["text"]: f for f in by(report, "citation")}
        p102 = cites["[@doe2020, p. 102]"]
        self.assertEqual(p102["level"], "ok")
        self.assertTrue(p102["evidence"].endswith("#p2"), p102)
        self.assertIn("printed page 102 is page 2", p102["message"])
        self.assertTrue(cites["@doe2020 [p. 103]"]["evidence"].endswith("#p3"))
        self.assertEqual(cites["[@nofile2018, p. 4]"]["level"], "check")
        self.assertEqual(cites["[@ghost2021]"]["level"], "stop")
        self.assertEqual([f["level"] for f in by(report, "quote")], ["ok"])
        figures = {(f["text"], f["level"]) for f in by(report, "figure")}
        self.assertIn(("r = .21", "ok"), figures)
        self.assertIn(("r = .12", "check"), figures)


class QuickTestTests(Base):
    """The quick test before a quote is compared in full never loses a match."""

    def test_a_quote_broken_across_lines_in_a_fenced_source(self):
        from checks.quote import find_anywhere, fold

        from checks.quote import check, quick

        self.assertIn(fold("the well-known evidence"), fold("The well-known evi-\ndence was “filed”."))
        self.assertIn(fold("“filed” — late"), fold('"filed" - late'))
        self.assertIn(quick("the medi-"), quick("The medi-\ncal records"), "a quote ending where a word breaks")
        self.assertIn(quick("the medical records"), quick("The medi-\ncal records"))
        for profile in PROFILES:
            with self.subTest(profile=profile):
                from _helpers import fence_for_index

                ws = W.init(self.base / f"q-{profile}", profile)
                letter = self.write(f"letter-{profile}.txt", "Counsel said the settle-\nment offer stays open\nuntil Friday at noon.\n")
                S.add_paths(ws, [letter], fences=[fence_for_index(ws.profile)])
                res, meta = find_anywhere(ws, "Counsel said the settle-")
                self.assertEqual(res["match"], "exact", "a quote that ends at a broken word is found word for word")
                res, meta = find_anywhere(ws, "the settlement offer stays open until Friday")
                self.assertIsNotNone(res, "a fenced source is read in full when it holds the phrases")
                self.assertEqual(res["match"], "typographic")
                self.assertEqual(find_anywhere(ws, "the settlement offer closed on Friday"), (None, None))


class ConsistencyTests(Base):
    def test_never_repeat(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"nr-{profile}", profile)
                self.write("never.csv", "pattern,instead,exempt\n"
                           "\\bmoved out in 2024\\b,moved out in March 2025,\\b(not|never|wrongly)\\b\n"
                           "(unclosed,,\n")
                code, out = run_cli(["add", "--table", str(self.base / "never.csv"), "--role", "never-repeat",
                                     "--why", "what must not be said again", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                d = self.write(f"nr-{profile}.txt",
                               "He moved out in 2024 and kept the car.\n"
                               "The claim that he moved out in 2024 is not true.\n"
                               "The (unclosed bracket stays.\n")
                report, _ = checkrun.run(ws, d, ["consistency"])
                stops = by(report, "consistency", "stop")
                self.assertEqual([f["text"] for f in stops], ["moved out in 2024", "(unclosed"])
                self.assertIn("say instead: moved out in March 2025", stops[0]["message"])

    def test_said_before(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"sb-{profile}", profile)
                first = self.write(f"first-{profile}.txt", "The rent was $1,850 in March 2026.\n")
                code, out = run_cli(["check", str(first), "--seal", "-w", str(ws.root)])
                self.assertIn("Receipt", out)
                second = self.write(f"second-{profile}.txt", "The rent was $1,950 in March 2026.\nThe rent is due monthly.\n")
                report, _ = checkrun.run(ws, second, ["consistency"])
                found = by(report, "consistency", "check")
                self.assertEqual(len(found), 1, found)
                self.assertIn("$1,850", found[0]["message"])
                earlier = self.write(f"earlier-{profile}.txt", "The deposit of $4,250 was paid on May 1, 2026.\n")
                sid = S.add_paths(ws, [earlier]).added[0]["id"]
                third = self.write(f"third-{profile}.txt", "The deposit of $4,520 was paid on May 1, 2026.\n")
                report, _ = checkrun.run(ws, third, ["consistency"], {"against": [sid]})
                self.assertEqual(len(by(report, "consistency", "check")), 1)
                same = self.write(f"same-{profile}.txt", "The deposit of $4,250 was paid on May 1, 2026.\n")
                report, _ = checkrun.run(ws, same, ["consistency"], {"against": [sid]})
                self.assertEqual(by(report, "consistency"), [], "the same figure said again is consistent")

    def test_an_earlier_draft_that_cannot_be_read_is_named_and_the_rest_are_compared(self):
        import os
        from unittest.mock import patch

        from collator.fsutil import read_json, write_json_atomic

        ws = W.init(self.base / "damaged-draft", PROFILES[0])
        folders = {}
        for name, text in (("rent.txt", "The rent was $1,850 in March 2026.\n"), ("deposit.txt", "The deposit of $4,250 was paid on May 1, 2026.\n"),
                           ("parking.txt", "The parking space cost $95 in April 2026.\n"), ("heating.txt", "The heating cost $140 in January 2026.\n")):
            code, out = run_cli(["check", str(self.write(name, text)), "--seal", "-w", str(ws.root)])
            self.assertIn("Receipt", out)
        for folder in (ws.root / "drafts").iterdir():
            folders[read_json(folder / "meta.json")["original_name"]] = folder
        kept = folders["deposit.txt"] / "original.txt"
        kept.chmod(0o644)
        kept.write_text("Changed in this test.\n", encoding="utf-8")
        meta = read_json(folders["parking.txt"] / "meta.json")
        write_json_atomic(folders["parking.txt"] / "meta.json", {**meta, "coverage": {"status": "failed"}})
        (folders["heating.txt"] / "meta.json").write_text('{"id": "drf-', encoding="utf-8")
        later = self.write("later.txt", "The rent was $1,950 in March 2026.\n")

        report, _ = checkrun.run(ws, later, ["consistency"])
        found = {f["text"]: f for f in by(report, "consistency", "check")}
        self.assertEqual(found.keys(), {"deposit.txt", "parking.txt", "A draft", "March 2026, $1,950"}, report["findings"])
        self.assertIn("its own record in drafts/ is damaged", found["A draft"]["message"])
        self.assertEqual(found["A draft"]["evidence"], folders["heating.txt"].name)
        self.assertIn("not compared with this earlier draft: its kept copy is missing or changed", found["deposit.txt"]["message"])
        self.assertIn("its text could not be read", found["parking.txt"]["message"])
        self.assertEqual(found["deposit.txt"]["evidence"], folders["deposit.txt"].name)

        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            report, _ = checkrun.run(ws, later, ["consistency"])
        self.assertEqual([f["text"] for f in by(report, "consistency", "check")], ["March 2026, $1,950"], "an unread draft may rest on anything")
        self.assertIn("deposit.txt", [f["text"] for f in by(report.record[0], "consistency", "check")], "the person's own check names it")

    def test_items_that_disagree(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"dis-{profile}", profile)
                self.write("letters/letter.txt", "Dear Pat, the hearing moved.\n")
                S.add_paths(ws, [self.base / "letters"])
                self.write("docs.csv", "id,date,path\nD1,2026-03-03,letters/letter.txt\n")
                self.write("log.csv", "id,date,path,amount\n1,2026-03-04,letters/letter.txt,10\n")
                for t in ("docs.csv", "log.csv"):
                    TB.add_table(ws, self.base / t, base=self.base, why="two registries")
                code, out = run_cli(["check", "--all", "--quick", "-w", str(ws.root)])
                self.assertIn("Items that disagree (a date or number in a field of the same name): 1", out)
                self.assertIn("date is 2026-03-03 and 2026-03-04", out)


class CitationsRemediationRegressionTests(Base):

    def test_chk25_consistency_withholds_fenced_sealed_drafts_and_issue_gaps(self):
        import os
        from unittest.mock import patch
        from collator import issues as IS
        from collator import records as R

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check25-{profile}", profile)
                fence = "minor" if profile == "court-matter" else "identifying"
                audience = "court" if profile == "court-matter" else "journal"
                kid = self.write(f"kid-notes-{profile}.txt", "The zinnia child missed 14 days of school in March.\n")
                kid_sid = S.add_paths(ws, [kid], fences=[fence]).added[0]["id"]
                secret_filing = self.write(f"secret-filing-{profile}.txt",
                                           f"The zinnia child missed 14 days of school in March [{kid_sid}#l1].\n")
                code, out = run_cli(["check", str(secret_filing), "--to", audience, "--seal", "--checks", "citation",
                                     "-w", str(ws.root)])
                self.assertEqual(code, 0, out)

                probe = self.write(f"probe-{profile}.txt", "The zinnia child missed 2 days of school in March.\n")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    rep, _ = checkrun.run(ws, probe, ["consistency"])
                self.assertEqual(by(rep, "consistency", "check"), [], rep["findings"])
                self.assertNotIn("14 days", json.dumps(rep["findings"]))
                self.assertIsNotNone(rep.record)
                self.assertEqual(len(by(rep.record[0], "consistency", "check")), 1)

                # Fenced rival theory and fenced weighed fact must not leak via _theories_cited().
                issue = IS.add_issue(ws, "Which schedule applies?", why="invented issue")
                t_open = IS.add_theory(ws, issue["id"], "Shared schedule applies", why="open theory")
                t_fenced = IS.add_theory(ws, issue["id"], "Supervised schedule applies", why="fenced theory")
                R.set_fences(ws, t_fenced["id"], [fence], why="fenced rival")
                rtype = "fact" if profile == "court-matter" else "statement"
                fields = {"statement": "Secret zinnia fact"} if profile == "court-matter" else {"said": "Secret zinnia fact"}
                f_fenced = R.create(ws, rtype, fields, why="fenced evidence")
                R.set_fences(ws, f_fenced["id"], [fence], why="fenced evidence")
                IS.weigh(ws, f_fenced["id"], t_open["id"], "for", why="weighed on open theory")

                tdraft = self.write(f"theory-{profile}.txt", f"Shared schedule applies [{t_open['id']}].\n")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    trep, _ = checkrun.run(ws, tdraft, ["citation", "consistency"])
                tdump = json.dumps(trep["findings"])
                self.assertNotIn(t_fenced["id"], tdump)
                self.assertNotIn(f_fenced["id"], tdump)
                self.assertIsNotNone(trep.record)
                person_dump = json.dumps(trep.record[0]["findings"])
                self.assertIn(t_fenced["id"], person_dump)
                self.assertIn(f_fenced["id"], person_dump)

    def test_chk26_assistant_citation_no_duplicate_exhibit_leak_or_existence_oracles(self):
        import os
        from unittest.mock import patch
        from collator import records as R

        # Research-archive: keys, file_named, fenced tables
        ws_r = W.init(self.base / "check26-research", "research-archive")
        self.write("r_files/open_paper.txt", "Open paper content.\n")
        self.write("r_files/secret_intake.txt", "Secret intake content.\n")
        S.add_paths(ws_r, [self.base / "r_files/open_paper.txt"])
        S.add_paths(ws_r, [self.base / "r_files/secret_intake.txt"], fences=["identifying"])
        self.write("r_sources.csv",
                   "id,title,path\n"
                   "open2025,Open paper,r_files/open_paper.txt\n"
                   "secret2025,Secret intake,r_files/secret_intake.txt\n")
        TB.add_table(ws_r, self.base / "r_sources.csv", name="sources", base=self.base, why="keys")
        self.write("r_school_log.csv", "id,what\nS1,Secret note\n")
        TB.add_table(ws_r, self.base / "r_school_log.csv", name="school_log", fences=["identifying"], why="fenced table")

        def cite_tuples(ws, name, text):
            p = self.write(name, text)
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                rep, _ = checkrun.run(ws, p, ["citation"])
            return [(f["level"], f["message"]) for f in by(rep, "citation")]

        self.assertEqual(
            cite_tuples(ws_r, "k_sec.md", "See [@secret2025].\n"),
            cite_tuples(ws_r, "k_none.md", "See [@nonexistent2025].\n"),
        )
        f_sec = cite_tuples(ws_r, "f_sec.md", "See [@open2025, secret_intake.txt].\n")
        f_bog = cite_tuples(ws_r, "f_bog.md", "See [@open2025, bogus_file.txt].\n")
        self.assertEqual(
            [(lvl, msg.replace("secret_intake.txt", "FILE")) for lvl, msg in f_sec],
            [(lvl, msg.replace("bogus_file.txt", "FILE")) for lvl, msg in f_bog],
        )
        self.assertEqual(cite_tuples(ws_r, "t_sec.md", "See [school_log/NOPE].\n"), [])
        self.assertEqual(cite_tuples(ws_r, "t_bog.md", "See [bogus_table/NOPE].\n"), [])

        # Court-matter: duplicate fenced exhibits, exhibit oracle, Bates prefix/range oracle
        ws_c = W.init(self.base / "check26-court", "court-matter")
        self.write("c_files/open_doc.txt", "Open document.\n")
        self.write("c_files/secret_doc.txt", "Secret medical document.\n")
        S.add_paths(ws_c, [self.base / "c_files/open_doc.txt"])
        S.add_paths(ws_c, [self.base / "c_files/secret_doc.txt"], fences=["health"])
        self.write("c_documents.csv",
                   "id,title,path,bates_start,bates_end\n"
                   "M1,Medical chart,c_files/secret_doc.txt,MED00001,MED00050\n")
        TB.add_table(ws_c, self.base / "c_documents.csv", name="documents", base=self.base, why="bates")
        self.write("c_exhibits.csv",
                   "id,exhibit,path,filing\n"
                   "SECRET_EX_1,A,c_files/secret_doc.txt,filing-1\n"
                   "SECRET_EX_2,A,c_files/secret_doc.txt,filing-2\n"
                   "SECRET_EX_B,B,c_files/secret_doc.txt,filing-1\n"
                   "OPEN_EX_C,C,c_files/open_doc.txt,filing-1\n")
        TB.add_table(ws_c, self.base / "c_exhibits.csv", name="exhibits", base=self.base, why="exhibits")

        ex_a = cite_tuples(ws_c, "ex_a.txt", "See Exhibit A.\n")
        ex_b = cite_tuples(ws_c, "ex_b.txt", "See Exhibit B.\n")
        ex_z = cite_tuples(ws_c, "ex_z.txt", "See Exhibit Z.\n")
        self.assertNotIn("SECRET_EX_1", json.dumps(ex_a))
        self.assertNotIn("SECRET_EX_2", json.dumps(ex_a))
        self.assertEqual(ex_a, ex_z)
        self.assertEqual(ex_b, ex_z)
        self.assertEqual(cite_tuples(ws_c, "b_in.txt", "See MED00015.\n"), [])
        self.assertEqual(cite_tuples(ws_c, "b_out.txt", "See MED00099.\n"), [])
        self.assertEqual(cite_tuples(ws_c, "b_xyz.txt", "See XYZ00015.\n"), [])

    def test_chk27_assistant_mode_does_not_corrupt_person_record_check_or_map(self):
        import os
        from unittest.mock import patch

        ws = W.init(self.base / "check27", "court-matter")
        statute = self.write("fenced_statute.txt", "(750 ILCS 5/505) Sec. 505.\n(a) Duty of support.\n")
        med = self.write("med.txt", "Clinical visit note for invented patient.\n")
        stat_sid = S.add_paths(ws, [statute], fences=["privileged"]).added[0]["id"]
        med_sid = S.add_paths(ws, [med], fences=["health"]).added[0]["id"]
        self.assertTrue(stat_sid and med_sid)

        # (1) & (2) Draft citing only fenced statute under COLLATOR_ASSISTANT=1: person record check gets ok!
        d_stat = self.write("d_stat.txt", "Support follows 750 ILCS 5/505(a).\n")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            rep, _ = checkrun.run(ws, d_stat, ["citation"])
        self.assertIsNotNone(rep.record, "omitted fenced legal source must trigger person record check")
        person_cites = [(f["level"], f["text"], f["message"]) for f in by(rep.record[0], "citation")]
        self.assertEqual(person_cites[0][0], "ok", person_cites)
        self.assertIn("fenced_statute.txt", person_cites[0][2])

        # (3) Person's map-<mine>.html SVG includes med.txt; assistant's assistant-map-<theirs>.html omits med.txt.
        d_med = self.write("d_clinical.txt", f"Clinical note [{med_sid}#l1].\n")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            rep_m, asst_md = checkrun.run(ws, d_med, ["citation"])
        self.assertIsNotNone(rep_m.record)
        person_rec, person_md = rep_m.record
        person_map = (person_md.parent / person_rec["map_files"]["html"]).read_text(encoding="utf-8")
        asst_map = (asst_md.parent / rep_m["map_files"]["html"]).read_text(encoding="utf-8")
        self.assertIn("med.txt", person_map, "person's own map SVG must keep fenced source")
        self.assertNotIn("med.txt", asst_map, "assistant's map SVG must withhold fenced source")

    def test_chk55_huge_page_range_is_constant_time_and_bounded(self):
        import hashlib
        import time
        from collator import textfmt

        ws = W.init(self.base / "check55", "research-archive")
        src = self.write("p.txt", "placeholder\n")
        sid = S.add_paths(ws, [src]).added[0]["id"]
        meta = S.load_meta(ws, sid)
        twin = S.twin_file(ws, meta)
        serialized = textfmt.dumps(sid, [textfmt.Block("page", "1", ["Page one"]), textfmt.Block("page", "2", ["Page two"])])
        twin.write_text(serialized, encoding="utf-8")
        meta["type"] = "pdf"
        meta["text_sha256"] = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        meta["coverage"]["units"] = 2
        S.write_meta(ws, meta, "test")
        self.write("s55.csv", f"id,title,path\nk1,Paper,{sid}\n")
        TB.add_table(ws, self.base / "s55.csv", name="sources", why="keys")
        d = self.write("huge.md", "See [@k1, pp. 1-999999999].\n")
        t0 = time.monotonic()
        rep, _ = checkrun.run(ws, d, ["citation"])
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0, f"place_pages took {elapsed:.3f}s")
        c = by(rep, "citation")[0]
        self.assertEqual(c["level"], "check")
        self.assertIn("page 3, 4, 5, 6, 7 is not in", c["message"])
        self.assertIn("pages 1-2", c["message"])

    def test_chk67_never_repeat_exemption_at_pdf_page_offset_zero(self):
        from checks import consistency as CS
        from collator import drafts as DR
        from collator import textfmt

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check67-{profile}", profile)
                self.write(f"nr67-{profile}.csv", "pattern,instead,exempt\n\\bmoved out in 2024\\b,moved out in 2025,\\bnot\\b\n")
                code, out = run_cli(["add", "--table", str(self.base / f"nr67-{profile}.csv"), "--role", "never-repeat",
                                     "--why", "never repeat", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                block = textfmt.Block("page", "1", ["Not true that he moved out in 2024."])
                fake_pdf = DR.Draft({"id": "drf-000000000000", "original_name": "page.pdf"}, [block])
                findings = CS.run(ws, fake_pdf)
                self.assertEqual([f for f in findings if f["level"] == "stop"], [], findings)


if __name__ == "__main__":
    unittest.main()
