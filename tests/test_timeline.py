import contextlib
import csv
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import owned
from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main
from outputs import timeline as T

from _helpers import PROFILES, TempCache, fence_for_index


class TimelineTests(unittest.TestCase):
    """Every test runs under both profiles: the two-profile rule."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.notes = self.base / "notes.txt"
        self.notes.write_text("First line.\nThe <hearing> was moved to March 3.\nA private line.\n", encoding="utf-8")
        self.private = self.base / "private.txt"
        self.private.write_text("Words from a fenced file.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        sid = S.add_paths(ws, [self.notes]).added[0]["id"]
        label = fence_for_index(ws.profile)
        fenced = S.add_paths(ws, [self.private], fences=[label]).added[0]["id"]
        if profile == "court-matter":
            R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"}, [("The <hearing> was moved to March 3.", f"{sid}#l2")], why="a")
            R.create(ws, "event", {"date": "2026-02", "what": "Earlier, month only"}, why="b", recalled=True)
            R.create(ws, "figure", {"label": "Deposit", "value": "4250"}, why="c", recalled=True)  # no date
            R.create(ws, "event", {"date": "2026-03-10", "what": "From the fenced file"}, [("Words from a fenced file.", fenced)], why="d")
            gone = R.create(ws, "event", {"date": "2026-01-01", "what": "Withdrawn"}, why="e", recalled=True)
        else:
            case = R.create(ws, "case", {"case_id": "C-1"}, why="a")
            R.create(ws, "statement", {"case": case["id"], "said": "Hearing moved", "recorded_on": "2026-03-03"},
                     [("The <hearing> was moved to March 3.", f"{sid}#l2")], why="b")
            R.create(ws, "statement", {"case": case["id"], "said": "Earlier, month only", "recorded_on": "2026-02"}, why="c", recalled=True)
            R.create(ws, "statement", {"case": case["id"], "said": "From the fenced file", "recorded_on": "2026-03-10"},
                     [("Words from a fenced file.", fenced)], why="d")
            gone = R.create(ws, "statement", {"case": case["id"], "said": "Withdrawn", "recorded_on": "2026-01-01"}, why="e", recalled=True)
        R.retire(ws, gone["id"], why="withdrawn")
        return ws

    def test_order_and_what_is_left_out(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                entries, left = T.build(ws, R.replay(ws))
                self.assertEqual([e["summary"] for e in entries], ["Earlier, month only", "Hearing moved"])
                self.assertEqual(left["fenced"], 1)
                self.assertEqual(left["retired"], 1)
                self.assertEqual(left["undated"], 1)  # the court figure, or the research case
                entries, _ = T.build(ws, R.replay(ws), include_fenced=True)
                self.assertEqual(entries[-1]["summary"], "From the fenced file")

    def test_files_written(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                html_path, csv_path = self.base / f"{profile}.html", self.base / f"{profile}.csv"
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["timeline", "--html", str(html_path), "--csv", str(csv_path), "-w", str(ws.root)]), 0)
                page = html_path.read_text(encoding="utf-8")
                self.assertIn("The &lt;hearing&gt; was moved to March 3.", page, "text is escaped")
                self.assertNotIn("<script", page)
                self.assertNotIn("fenced file", page)
                self.assertIn("It does not mean the source is true.", page)
                with open(csv_path, encoding="utf-8") as handle:
                    rows = list(csv.DictReader(handle))
                self.assertEqual([r["date"] for r in rows], ["2026-02", "2026-03-03"])
                self.assertEqual(rows[1]["check"], "found word for word")
                self.assertIn("Left out: 1 without a date; 1 fenced from exports; 1 retired.", out.getvalue())

    def test_table_rows_are_dated_by_their_own_columns(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fill(profile)
                rows = self.base / f"motions-{profile}.csv"
                rows.write_text("id,title,filed,last_verified,note\nm1,Motion to continue,2026-03-05,2026-11-01,\n"
                                "m2,Motion to compel,2026-01-20,2026-11-01,second\nm3,Not yet filed,,2026-11-01,\n", encoding="utf-8")
                TB.add_table(ws, rows, name="motions", why="the motions list")
                kept = self.base / f"privileged-{profile}.csv"
                kept.write_text("id,thread_date,subject\np1,2026-02-02,Advice\n", encoding="utf-8")
                TB.add_table(ws, kept, name="kept", why="a fenced log", fences=[fence_for_index(ws.profile)])
                entries, left = T.build(ws, R.replay(ws))
                self.assertEqual([e["summary"] for e in entries],
                                 ["Motion to compel", "Earlier, month only", "Hearing moved", "Motion to continue"])
                row = next(e for e in entries if e["summary"] == "Motion to continue")
                self.assertEqual((row["type"], row["date_field"]), ("motions", "filed"))  # never the day it was checked
                self.assertNotIn("note: ", "; ".join(row["details"]))  # empty cells are not details
                self.assertEqual(left["undated"], 2)  # the record without a date, and the motion not yet filed
                self.assertEqual(left["fenced"], 2)  # the fenced record, and the row of the fenced table
                self.assertEqual(T.by_type(entries)["motions"], 2)
                only, left = T.build(ws, R.replay(ws), types={"motions"})
                self.assertEqual([e["type"] for e in only], ["motions", "motions"])
                self.assertEqual(left["not chosen"], 2)

    def test_record_commands_run(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"cli-{profile}", profile)
                sid = S.add_paths(ws, [self.notes]).added[0]["id"]
                rtype, values = ("event", ["--set", "date=2026-03-03", "--set", "what=Hearing moved"]) if profile == "court-matter" \
                    else ("statement", ["--set", "said=Hearing moved", "--set", "recorded_on=2026-03-03"])
                w = ["-w", str(ws.root)]
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["record", "add", rtype, *values, "--quote", "First line.", "--at", f"{sid}#l2", "--why", "test", *w]), 0)
                    self.assertEqual(main(["record", "recheck", "rec-0001", "--fix-places", *w]), 0)
                    self.assertEqual(main(["record", "show", "rec-0001", *w]), 0)
                    self.assertEqual(main(["record", "mark", "rec-0001", "contested", "--why", "disputed", *w]), 0)
                    self.assertEqual(main(["records", "--csv", str(self.base / f"{profile}-records.csv"), *w]), 0)
                    self.assertEqual(main(["log", "--verify", *w]), 0)
                    self.assertEqual(main(["record", "add", rtype, "--quote", "x", "--why", "no place", *w]), 2)
                text = out.getvalue()
                self.assertIn("rec-0001: unverified -> verified", text)
                self.assertIn("each following from the one before", text)
                self.assertIn("Each --quote needs its own --at", text)

    def test_timeline_enforces_owned_row_references_describes_and_ai_only_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard07-{profile}", profile)
                fence = fence_for_index(ws.profile)
                ai_only_fence = next(
                    l for l, s in ws.profile.fences.items() if l != fence and "ai" in s.get("keeps_out", [])
                )
                # Make ai_only_fence keep out AI only (allowed for export) to verify assistant_mode() enforcement
                W.set_fence_policy(ws.root, ai_only_fence, ["ai"])
                ws = W.open_workspace(ws.root)

                open_src = self.base / f"open-{profile}.txt"
                open_src.write_text("Public order date line.\n", encoding="utf-8")
                priv_src = self.base / f"priv-{profile}.txt"
                priv_src.write_text("Confidential privileged memo.\n", encoding="utf-8")
                S.add_paths(ws, [open_src])
                S.add_paths(ws, [priv_src], fences=[fence])

                # 1. Fenced owned table with a newly added row (origin is None, table_source is set)
                owned_csv = self.base / f"owned-{profile}.csv"
                owned_csv.write_text("id,date,title\no1,2026-04-01,INITIAL-FENCED-ROW\n", encoding="utf-8")
                TB.add_table(ws, owned_csv, name="secret_log", why="fenced table", fences=[fence])
                owned.own(ws, "secret_log", why="take ownership")
                owned.write(ws, "secret_log", "add", "o2", {"id": "o2", "date": "2026-04-02", "title": "OWNED-NEW-ROW-CANARY"}, why="add row")

                # 2. Table row with source-only rests_on reference to a fenced source
                refs_csv = self.base / f"refs-{profile}.csv"
                refs_csv.write_text(
                    f"id,date,title,source_doc\n"
                    f"r1,2026-04-03,REFERENCES-PRIV-CANARY,{priv_src.name}\n"
                    f"r2,2026-04-04,OPEN-REF-ROW,{open_src.name}\n",
                    encoding="utf-8",
                )
                TB.add_table(ws, refs_csv, name="refs_tbl", schema={"id": "id", "rests_on": [{"source": "source_doc"}]}, why="refs table")

                # 3. Table row with describes pointing to a fenced source
                desc_csv = self.base / f"desc-{profile}.csv"
                desc_csv.write_text(
                    f"id,date,title,file\n"
                    f"d1,2026-04-05,DESCRIBES-PRIV-CANARY,{priv_src.name}\n"
                    f"d2,2026-04-06,OPEN-DESC-ROW,{open_src.name}\n",
                    encoding="utf-8",
                )
                TB.add_table(ws, desc_csv, name="desc_tbl", schema={"id": "id", "describes": "file"}, why="describes table")

                # 4. AI-only fenced record (keeps_out = ["ai"], NOT "export")
                if profile == "court-matter":
                    R.create(ws, "event", {"date": "2026-04-07", "what": "AI-ONLY-FENCE-CANARY"}, recalled=True, fences=[ai_only_fence], why="ai only")
                else:
                    case = R.create(ws, "case", {"case_id": "C-99"}, why="case")
                    R.create(ws, "statement", {"case": case["id"], "said": "AI-ONLY-FENCE-CANARY", "recorded_on": "2026-04-07"},
                             recalled=True, fences=[ai_only_fence], why="ai only")

                # Assistant mode: ALL FOUR fenced entries must be excluded from build(), HTML, and CSV
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    entries, left = T.build(ws, R.replay(ws))
                    summaries = [e["summary"] for e in entries]
                    self.assertEqual(summaries, ["OPEN-REF-ROW", "OPEN-DESC-ROW"])
                    self.assertEqual(left["fenced"], 5)  # initial + owned new + ref + describes + ai-only
                    with self.assertRaises(R.RecordError):
                        T.build(ws, R.replay(ws), include_fenced=True)

                    html_path = self.base / f"assistant-{profile}.html"
                    csv_path = self.base / f"assistant-{profile}.csv"
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["timeline", "--html", str(html_path), "--csv", str(csv_path), "-w", str(ws.root)]), 0)
                    for content in (html_path.read_text(encoding="utf-8"), csv_path.read_text(encoding="utf-8")):
                        for canary in ("INITIAL-FENCED-ROW", "OWNED-NEW-ROW-CANARY", "REFERENCES-PRIV-CANARY",
                                       "DESCRIBES-PRIV-CANARY", "AI-ONLY-FENCE-CANARY"):
                            self.assertNotIn(canary, content)
                        self.assertIn("OPEN-REF-ROW", content)
                        self.assertIn("OPEN-DESC-ROW", content)

                # Person mode: export-fenced entries stay excluded; AI-only (export-allowed) record is visible
                entries, left = T.build(ws, R.replay(ws))
                summaries = [e["summary"] for e in entries]
                self.assertEqual(summaries, ["OPEN-REF-ROW", "OPEN-DESC-ROW", "AI-ONLY-FENCE-CANARY"])
                self.assertEqual(left["fenced"], 4)

    def test_csv_formula_injection_is_neutralized(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard47-{profile}", profile)
                src = self.base / f"formula-{profile}.txt"
                src.write_text(
                    '=HYPERLINK("http://example.invalid","click")\n'
                    "+cmd|' /C calc'!A0\n"
                    "-1+1\n"
                    "@SUM(1+1)\n",
                    encoding="utf-8",
                )
                sid = S.add_paths(ws, [src]).added[0]["id"]
                payloads = [
                    ("2026-05-01", '=HYPERLINK("http://example.invalid","click")', '=HYPERLINK("http://example.invalid","click")', f"{sid}#l1"),
                    ("2026-05-02", "+cmd|' /C calc'!A0", "+cmd|' /C calc'!A0", f"{sid}#l2"),
                    ("2026-05-03", "-1+1", "-1+1", f"{sid}#l3"),
                    ("2026-05-04", "@SUM(1+1)", "@SUM(1+1)", f"{sid}#l4"),
                    ("2026-05-08", "Normal hearing note", None, None),
                ]
                case_id = R.create(ws, "case", {"case_id": "C-1"}, why="case")["id"] if profile != "court-matter" else None
                for dt, text, quote, at in payloads:
                    quotes = [(quote, at)] if quote else ()
                    recalled = not bool(quote)
                    if profile == "court-matter":
                        R.create(ws, "event", {"date": dt, "what": text}, quotes, recalled=recalled, why="formula test")
                    else:
                        R.create(ws, "statement", {"case": case_id, "said": text, "recorded_on": dt}, quotes, recalled=recalled, why="formula test")
                csv_path = self.base / f"formula-{profile}.csv"
                entries, _ = T.build(ws, R.replay(ws))
                T.write_csv(entries, csv_path)
                with open(csv_path, encoding="utf-8", newline="") as f:
                    rows = list(csv.DictReader(f))
                by_date = {r["date"]: r for r in rows}
                self.assertEqual(by_date["2026-05-01"]["summary"], '\'=HYPERLINK("http://example.invalid","click")')
                self.assertEqual(by_date["2026-05-01"]["quote"], '\'=HYPERLINK("http://example.invalid","click")')
                self.assertEqual(by_date["2026-05-02"]["summary"], "'+cmd|' /C calc'!A0")
                self.assertEqual(by_date["2026-05-02"]["quote"], "'+cmd|' /C calc'!A0")
                self.assertEqual(by_date["2026-05-03"]["summary"], "'-1+1")
                self.assertEqual(by_date["2026-05-03"]["quote"], "'-1+1")
                self.assertEqual(by_date["2026-05-04"]["summary"], "'@SUM(1+1)")
                self.assertEqual(by_date["2026-05-04"]["quote"], "'@SUM(1+1)")
                self.assertEqual(by_date["2026-05-08"]["summary"], "Normal hearing note")
                self.assertEqual(by_date["2026-05-01"]["check"], "found word for word")

        # Also test raw leading control/whitespace characters (\t, \r, spaces before =) directly in write_csv
        from collator import fields as F

        raw_entries = [
            {"date": F.parse_date("2026-05-05"), "id": "rec-01", "type": "event", "status": "recalled",
             "summary": "\t=1+1", "details": ["\r+2"], "evidence": []},
            {"date": F.parse_date("2026-05-06"), "id": "rec-02", "type": "event", "status": "recalled",
             "summary": "\r=1+1", "details": [], "evidence": []},
            {"date": F.parse_date("2026-05-07"), "id": "rec-03", "type": "event", "status": "recalled",
             "summary": "  =2+2", "details": [], "evidence": []},
        ]
        raw_csv = self.base / "formula-raw.csv"
        T.write_csv(raw_entries, raw_csv)
        with open(raw_csv, encoding="utf-8", newline="") as f:
            raw_rows = {r["date"]: r for r in csv.DictReader(f)}
        self.assertEqual(raw_rows["2026-05-05"]["summary"], "'\t=1+1")
        self.assertEqual(raw_rows["2026-05-05"]["details"], "'\r+2")
        self.assertEqual(raw_rows["2026-05-06"]["summary"], "'\r=1+1")
        self.assertEqual(raw_rows["2026-05-07"]["summary"], "'  =2+2")


if __name__ == "__main__":
    unittest.main()
