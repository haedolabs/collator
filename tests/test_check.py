"""The checks before anything leaves, on made-up drafts, under both profiles."""
import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from checks import consistency, figure
from collator import checkrun
from collator import derived
from collator import owned as O
from collator import receipts as RC
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import statements as ST
from collator import tables as TB
from collator import totals
from collator import workspace as W
from collator.cli import main
from extractors.mac import Unavailable

from _helpers import PROFILES, TempCache, fence_for_index, make_docx, make_pdf

ALL = ["quote", "citation", "figure", "privacy"]


def by(report, check, level):
    return [f for f in report["findings"] if f["check"] == check and f["level"] == level]


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        ev = self.base / "evidence"
        ev.mkdir()
        (ev / "order.txt").write_text("ORDER\nThe hearing was moved to March 3, 2026.\nThe deposit of $4,250 stays in trust.\n", encoding="utf-8")
        (ev / "figures.csv").write_text("label,amount\nRent,1850\nDeposit,4250\n", encoding="utf-8")
        (ev / "results.json").write_text('{"main": {"r": -0.2093, "n": 1240, "share": 0.6234}, "timing": {"t": -0.04}}', encoding="utf-8")
        (ev / "505.txt").write_text("(750 ILCS 5/505) Sec. 505. Child support.\n(a) Duty of support.\n(3.2a) Unemployment.\n", encoding="utf-8")
        (ev / "doe.txt").write_text("In re Marriage of Doe\n2019 IL App (1st) 181234\nOpinion.\n", encoding="utf-8")
        (ev / "rule.txt").write_text("Rule 137. Signing of Pleadings, Motions, and Other Documents\n", encoding="utf-8")
        self.private = self.base / "private.txt"
        self.private.write_text("Counsel wrote that the settlement offer stays open until Friday.\n", encoding="utf-8")
        self.evidence = ev

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.evidence])
        S.add_paths(ws, [self.private], fences=[fence_for_index(ws.profile)])
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        dated, quote_type = ("event", "evidence") if profile == "court-matter" else ("statement", "evidence")
        if profile == "court-matter":
            R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"},
                     [("The hearing was moved to March 3, 2026.", f"{ids['order.txt']}#l2")], why="order")
        else:
            R.create(ws, "statement", {"said": "Hearing moved", "recorded_on": "2026-03-03"},
                     [("The hearing was moved to March 3, 2026.", f"{ids['order.txt']}#l2")], why="order")
        R.create(ws, "figure", {"label": "Deposit", "value": "4250", "unit": "USD"},
                 [("4250", f"{ids['figures.csv']}#row:2/col:amount")], why="ledger")
        return ws, ids

    def draft(self, name, text):
        path = self.base / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_a_draft_that_failed_to_read_is_read_again_from_its_kept_copy(self):
        line = "The registration number is 123-45-6789."
        paper = make_pdf(self.base / "notice.pdf", [[line]])
        renamed = self.base / "same bytes"
        renamed.write_bytes(paper.read_bytes())
        reading = {"page_count": 1, "pages": [{"n": 1, "method": "ocr", "confidence": 1, "text": line}]}
        for first in (RuntimeError("invented timeout"), Unavailable("invented missing compiler")):
            for profile in PROFILES:
                with self.subTest(first=type(first).__name__, profile=profile):
                    ws = W.init(self.base / f"{type(first).__name__}-{profile}", profile)
                    with patch("extractors.pdf.run", side_effect=[first, RuntimeError("invented second timeout"), reading]) as helper:
                        failed, path = checkrun.run(ws, paper, ["privacy"])
                        self.assertNotEqual(failed["draft"]["coverage"]["status"], "read")
                        self.assertIn("Checking the draft again reads it again", path.read_text(encoding="utf-8"))
                        reports = {p: p.read_bytes() for p in path.parent.glob("*") if p.name.startswith(("check-", "map-"))}
                        still, _ = checkrun.run(ws, paper, ["privacy"])
                        self.assertEqual(still["draft"]["coverage"]["status"], "failed")
                        self.assertIn("invented second timeout", still["draft"]["coverage"]["notes"][0])
                        recovered, _ = checkrun.run(ws, renamed, ["privacy"])
                        saved = path.parent / "original.pdf"
                        self.assertEqual(Path(helper.call_args.args[1]), saved)
                        self.assertEqual(recovered["draft"]["coverage"]["status"], "read")
                        self.assertTrue(by(recovered, "privacy", "stop"))
                        for field in ("id", "sha256", "original_name", "came_from", "type", "added_at"):
                            self.assertEqual(recovered["draft"][field], failed["draft"][field])
                        checkrun.run(ws, paper, ["privacy"])
                        self.assertEqual(helper.call_count, 3)  # a draft that was read is not read again
                    self.assertEqual(saved.read_bytes(), paper.read_bytes())
                    self.assertEqual(saved.stat().st_mode & 0o222, 0)
                    self.assertEqual({p: p.read_bytes() for p in reports}, reports)

    def test_a_draft_with_no_text_found_is_not_read_again(self):
        paper = make_pdf(self.base / "blank.pdf", [[]])
        ws = W.init(self.base / "blank", PROFILES[0])
        blank = {"page_count": 1, "pages": [{"n": 1, "method": "none", "text": "", "note": "no text found"}]}
        with patch("extractors.pdf.run", return_value=blank) as helper:
            for _ in range(2):
                report, path = checkrun.run(ws, paper, ["privacy"])
                self.assertEqual(report["draft"]["coverage"]["status"], "unread")
                self.assertNotIn("reads it again", path.read_text(encoding="utf-8"))
            self.assertEqual(helper.call_count, 1)

    def test_a_failed_draft_whose_kept_copy_changed_is_refused(self):
        paper = make_pdf(self.base / "trial.pdf", [["Invented register"]])
        for profile in PROFILES:
            for harm in ("changed", "missing", "linked"):
                with self.subTest(profile=profile, harm=harm):
                    ws = W.init(self.base / f"{profile}-{harm}", profile)
                    with patch("extractors.pdf.run", side_effect=RuntimeError("invented timeout")) as helper:
                        _, report = checkrun.run(ws, paper, ["privacy"])
                        saved = report.parent / "original.pdf"
                        saved.chmod(0o644)
                        if harm == "changed":
                            saved.write_bytes(b"Changed in this test")
                        else:
                            saved.unlink()
                            if harm == "linked":
                                saved.symlink_to(paper)
                        meta = (report.parent / "meta.json").read_bytes()
                        with self.assertRaisesRegex(W.WorkspaceError, "trial.pdf .*kept copy is missing or changed"):
                            checkrun.run(ws, paper, ["privacy"])
                        self.assertEqual(helper.call_count, 1)
                        self.assertEqual((report.parent / "meta.json").read_bytes(), meta)

    def test_quotes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                d = self.draft(f"q-{profile}.txt",
                               f"The order says “The hearing was moved to March 3, 2026.” [{ids['order.txt']}#l2]\n"
                               "It also says “The deposit of $4,250 stays in trust.”\n"
                               "It never says “The parties shall sell the house.”\n"
                               f"Wrong place: “The hearing was moved to March 3, 2026.” [{ids['order.txt']}#l3]\n"
                               "A letter: “the settlement offer stays open until Friday.”\n"
                               "Scare quotes are left alone: \"best interests\".\n"
                               "The record: “The hearing was moved to March 3, 2026.” [rec-0001]\n")
                report, _ = checkrun.run(ws, d, ["quote"])
                # found: at its marker, anywhere (the deposit), in the fenced letter, and as rec-0001's evidence
                self.assertEqual(len(by(report, "quote", "ok")), 4)
                self.assertEqual([f["text"] for f in by(report, "quote", "stop")], ["The parties shall sell the house."])
                self.assertEqual(len(by(report, "quote", "check")), 1)
                fenced = by(report, "privacy", "stop")
                self.assertEqual(len(fenced), 1, "a quote from a fenced source would carry fenced text out")
                self.assertIn("private.txt", fenced[0]["message"])

    def test_citations(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                d = self.draft(f"c-{profile}.txt",
                               "Under 750 ILCS 5/505(a)(3.2a) and 750 ILCS 5/505(a)(9), support follows income.\n"
                               "See In re Marriage of Doe, 2019 IL App (1st) 181234. See also Smith v. Jones, 410 U.S. 113 (1973).\n"
                               "Sanctions fall under Rule 137. Discovery falls under Rule 213.\n"
                               f"See [{ids['order.txt']}#l2] and [{ids['order.txt']}#l99] and [rec-0002] and [rec-0042].\n")
                report, _ = checkrun.run(ws, d, ["citation"])
                stops = {f["text"] for f in by(report, "citation", "stop")}
                self.assertEqual(stops, {"Smith v. Jones, 410 U.S. 113", "Rule 213", f"{ids['order.txt']}#l99", "rec-0042"})
                checks = {f["text"] for f in by(report, "citation", "check")}
                self.assertEqual(checks, {"750 ILCS 5/505(a)(9)"})
                oks = {f["text"] for f in by(report, "citation", "ok")}
                self.assertIn("750 ILCS 5/505(a)(3.2a)", oks)
                self.assertIn("In re Marriage of Doe, 2019 IL App (1st) 181234", oks)
                self.assertIn("Rule 137", oks)

    def test_figures_and_dates(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                d = self.draft(f"f-{profile}.txt",
                               "On March 4, 2026, the hearing was moved.\n"
                               "The deposit was $4,520. The deposit was $4,250.\n"
                               "We found r = −.21 and n = 1,240, and 62% were late.\n"
                               "The timing test gave t = .58.\n"
                               "The mean was M = 0.21, which only matches with the opposite sign.\n")
                report, _ = checkrun.run(ws, d, ["figure"])
                checks = {f["text"]: f["message"] for f in by(report, "figure", "check")}
                self.assertIn("March 4, 2026", checks)
                self.assertIn("$4,520", checks)
                self.assertIn("t = .58", checks)
                self.assertIn("opposite sign", checks["M = 0.21"])
                self.assertTrue({"r = −.21", "n = 1,240", "62%"} <= checks.keys(), checks)
                oks = {f["text"] for f in by(report, "figure", "ok")}
                self.assertEqual(oks, {"$4,250"}, oks)

    def test_json_statistics_keep_r_and_t_field_identity(self):
        results = self.draft("identity-results.json", '{"r_violent_age": -0.28, "welch_t": -0.31}')
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"identity-{profile}", profile)
                sid = S.add_paths(ws, [results]).added[0]["id"]
                draft = self.draft(f"identity-{profile}.md",
                                   f"Valid r: r = -.28 [{sid}].\nValid t: t = -.31 [{sid}].\n"
                                   f"Swapped r: r = -.31 [{sid}].\nSwapped t: t = -.28 [{sid}].\n")
                report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"r = -.28", "t = -.31"})
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"r = -.31", "t = -.28"})
                fields = {f["text"]: f["basis"]["field"] for f in by(report, "figure", "ok")}
                self.assertEqual(fields, {"r = -.28": "r_violent_age", "t = -.31": "welch_t"})

    def test_a_statistic_is_read_from_the_columns_results_tables_use(self):
        from checks import figure

        ws = W.init(self.base / "result-columns", PROFILES[0])
        files = {
            "tidy.csv": "term,estimate,std.error,statistic,p.value\nage,0.48,0.20,2.40,0.017\n",
            "coefficients.csv": "term,Estimate,Std. Error,t value,Pr(>|t|)\nage,0.48,0.20,2.40,0.017\n",
            "lists.json": '{"t": [2.40], "pvalue": [0.017], "r": [0.48]}',
        }
        ids = {name: S.add_paths(ws, [self.draft(name, text)]).added[0]["id"] for name, text in files.items()}
        draft = self.draft("columns.md", "".join(f"Here t = 2.40 [{sid}].\nHere p = .017 [{sid}].\nHere t = .017 [{sid}].\n"
                                                 for sid in ids.values()))
        report, _ = checkrun.run(ws, draft, ["figure"])
        self.assertEqual([f["text"] for f in by(report, "figure", "ok")], ["t = 2.40", "p = .017"] * 3, report["findings"])
        self.assertEqual([f["basis"]["field"] for f in by(report, "figure", "ok")],
                         ["statistic", "p.value", "t value", "Pr(>|t|)", "t", "pvalue"])
        self.assertEqual([f["text"] for f in by(report, "figure", "check")], ["t = .017"] * 3)

        for symbol, field, expected in (
                ("F", "F value", True), ("F", "Pr(>F)", False), ("p", "P>|t|", True), ("p", "Prob > F", True),
                ("R²", "r.squared", True), ("r", "r.squared", False), ("χ²", "X-squared", True), ("df", "df.residual", True),
                ("M", "mean_age_f", True), ("M", "income_r", True), ("M", "median_age", False), ("SD", "std", True),
                ("t", "std.error", False), ("n", "high_conflict_families", True), ("n", "mean_age", False), ("b", "estimate", True)):
            with self.subTest(symbol=symbol, field=field):
                self.assertEqual(figure._symbol_matches(symbol, field), expected)

    def test_what_a_real_filing_showed(self):
        """A filing checked side by side with another system: a comma inside the closing mark, a filing that is
        also a source, a law cited by an order, and a date near a long, unrelated record."""
        ws, ids = self.fill("court-matter")
        law = self.base / "law"
        law.mkdir()
        (law / "proposed_order.txt").write_text("750 ILCS 5/503 governs the property here.\nIT IS ORDERED.\n", encoding="utf-8")
        (law / "750 ILCS 5-503.txt").write_text("Sec. 503. Disposition of property and debts.\n(d) The court shall assign.\n", encoding="utf-8")
        S.add_paths(ws, [law])
        R.create(ws, "event", {"date": "2026-05-01", "what": "Response to the respondent's motion to compel discovery is due"},
                 [("The hearing was moved to March 3, 2026.", f"{ids['order.txt']}#l2")], why="calendar")
        filing = self.draft("filing.txt",
                            "The order said “The hearing was moved to March 3, 2026,” and nothing more.\n"
                            "Property goes by 750 ILCS 5/503(d).\n"
                            "See In re Marriage of Roe, 2020 IL App (2d) 190001, ¶ 12.\n"
                            "On April 2, 2026, the respondent filed a motion.\n")
        S.add_paths(ws, [filing])  # the filing is in the workspace as a source too
        report, _ = checkrun.run(ws, filing, ["quote", "citation", "figure"])
        self.assertEqual(by(report, "quote", "stop"), [], "a comma inside the closing mark is the writer's")
        self.assertEqual([f["text"] for f in by(report, "quote", "ok")], ["The hearing was moved to March 3, 2026,"])
        cites = {f["text"]: f for f in report["findings"] if f["check"] == "citation"}
        self.assertEqual(cites["750 ILCS 5/503(d)"]["level"], "ok")
        self.assertIn("750 ILCS 5-503.txt", cites["750 ILCS 5/503(d)"]["message"], "the law's own text, not the order")
        roe = next(f for t, f in cites.items() if t.startswith("In re Marriage of Roe"))
        self.assertEqual(roe["level"], "stop", "a filing never cites itself")
        self.assertIn("not in your record", roe["message"])
        dates = [f for f in report["findings"] if f["check"] == "figure" and "April 2, 2026" in f["text"]]
        self.assertEqual(dates, [], "two shared words are not enough to compare a date with a long record")

    def test_signed_figures_precision_and_two_dates_in_one_passage(self):
        numbers = self.draft("amounts.csv", "cost,percent,delta,p\n400,12,-7,0.12345\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, _ = self.fill(profile)
                kind, day, label = ("event", "date", "what") if profile == "court-matter" else ("statement", "recorded_on", "said")
                later = R.create(ws, kind, {day: "2026-04-02", label: "Hearing moved"}, why="another hearing")
                sid = S.add_paths(ws, [numbers]).added[0]["id"]
                d = self.draft("claims.txt", "The charge was -$400.\nThe share was −12%.\nThe balance was $-7.\n"
                               "We saw p = 0.12345, p = 0.1235, and p = 0.12346.\n"
                               "The hearing moved on March 1, 2026, March 3, 2026, and April 2, 2026.\n"
                               f"The cost was -$400 [{sid}#row:1/col:cost].\nThe cost was $400 [{sid}#row:1/col:cost].\n"
                               f"The deposit was $4,250 [{sid}#row:1/col:cost].\n")
                report, _ = checkrun.run(ws, d, ["figure"])
                oks = {f["text"] for f in by(report, "figure", "ok")}
                checks = {f["text"] for f in by(report, "figure", "check")}
                self.assertEqual(oks, {"$400", "March 3, 2026", "April 2, 2026"})
                self.assertEqual(checks, {"-$400", "−12%", "$-7", "p = 0.12345", "p = 0.1235", "p = 0.12346",
                                          "March 1, 2026", "$4,250"})
                self.assertEqual(len([f for f in by(report, "figure", "check") if f["text"] == "-$400"]), 2)
                dates = {f["text"]: f["evidence"] for f in by(report, "figure", "ok") if f["text"].endswith("2026")}
                self.assertEqual(dates, {"March 3, 2026": "rec-0001", "April 2, 2026": later["id"]})

                with patch.object(figure, "DataNumbers", side_effect=AssertionError("unneeded numeric lookup")):
                    checkrun.run(ws, self.draft("plain.txt", "The notice arrived in the mail.\n"), ["figure"])

    def test_json_table_keeps_every_digit_and_percentages_keep_their_sign(self):
        value = "0.12345678901234567890123456789012345"
        table = self.draft("assays.json", f'[{{"id":"A","p":{value},"series":[1.25,"1.25"],"share":-0.005}}]')
        self.assertEqual(TB.read_rows(table)[0]["series"], '[1.25, "1.25"]')
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = TB.add_table(ws, table, why="made-up readings")["source"]
                wrong = value[:-1] + "6"
                draft = self.draft("analysis.txt", f"We measured p = {value} and p = {wrong}.\n"
                                   "The change was − .5% [assays/A].\nThe change was +.5% [assays/A].\n"
                                   f"We found n = 0.000 [{sid}#json:/0/share].\n")
                report, _ = checkrun.run(ws, draft, ["figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"− .5%"})
                self.assertEqual({f["text"] for f in by(report, "figure", "check")},
                                 {f"p = {value}", f"p = {wrong}", "+.5%", "n = 0.000"})
                percent = next(f["basis"] for f in by(report, "figure", "ok") if "%" in f["text"])
                self.assertEqual((percent["item"], percent["field"], percent["scale"]), ("assays/A", "share", 100))

    def test_live_amounts_and_immutable_citations_are_sealed_separately(self):
        ledger = self.draft("ledger.csv", "id,amount,memo,other\nA,125,Fee was $17,99\nB,30,,\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = TB.add_table(ws, ledger, why="original ledger")["source"]
                O.own(ws, "ledger", why="keep corrections here")
                O.write(ws, "ledger", "set", "A", {"amount": "240"}, why="correction")
                O.write(ws, "ledger", "retire", "B", why="withdrawn")
                draft = self.draft("ledger-draft.txt", "Current charge: $240.\nCited charge: $240 [ledger/A].\n"
                                   "Cited fee: $17 [ledger/A].\nOld charge: $125.\nWithdrawn charge: $30.\n"
                                   f"The original shows $125 [{sid}#row:1/col:amount].\n")
                w = ["-w", str(ws.root)]
                html, csv = self.base / "copy.html", self.base / "copy.csv"
                reports, receipts = [], []
                with patch.object(checkrun, "_dt") as clock:
                    clock.datetime.now.return_value = dt.datetime(2026, 1, 2, 3, 4, 5)
                    for checks in ("figure", "citation"):
                        out = io.StringIO()
                        with contextlib.redirect_stdout(out):
                            self.assertEqual(main(["check", str(draft), "--checks", checks, "--seal", "--json",
                                                   "--html", str(html), "--csv", str(csv), *w]), 0)
                        result = json.loads(out.getvalue())
                        path = Path(result["report"])
                        reports.append(path)
                        receipts.append(ws.root / "receipts" / result["receipt"])
                        for fmt, copy in (("html", html), ("csv", csv)):
                            self.assertEqual(copy.read_bytes(), (path.parent / result["map_files"][fmt]).read_bytes())
                self.assertNotEqual(*reports)
                self.assertNotEqual(*receipts)
                for folder in receipts:
                    receipt = json.loads((folder / "receipt.json").read_text())
                    verified = RC.verify(receipt, folder, ws=ws)
                    self.assertTrue(verified["intact"])
                    self.assertEqual({status for _, status, _ in verified["files"]}, {"unchanged"})
                report = json.loads(reports[0].with_suffix(".json").read_text())
                self.assertEqual({f["text"]: f["evidence"] for f in by(report, "figure", "ok")},
                                 {"$240": "ledger/A", "$17": "ledger/A", "$125": sid + "#row:1/col:amount"})
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"$240", "$125", "$30"})
                figures = json.loads((receipts[0] / "receipt.json").read_text())["figures"]
                self.assertCountEqual([(f["said"], f["item"], f["field"]) for f in figures],
                                      [("$240", "ledger/A", "amount"), ("$17", "ledger/A", "memo")])
                self.assertFalse(derived.stale(ws)["drafts"])
                O.write(ws, "ledger", "set", "A", {"amount": "250", "other": "240"}, why="new reading")
                stale = derived.stale(ws)["drafts"]
                self.assertEqual([(f["said"], f["item"]) for d in stale for f in d["figures"]], [("$240", "ledger/A")])

    def test_financial_sign_units_and_pinpoint_scope(self):
        prose = self.draft("refund.txt", "Refund: ($20.00)\n")
        table = self.draft("financial.csv", "id,value,unit,amount\nA,46,percentage points,7.64\nB,16,years,7.64\nC,16,months,0\n")
        prose_units = self.draft("prose-units.txt", "The delay was 16 years.\nThe study included 16 cases.\nThe balance was 46 EUR.\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = S.add_paths(ws, [prose]).added[0]["id"]
                uid = S.add_paths(ws, [prose_units]).added[0]["id"]
                tid = TB.add_table(ws, table, why="invented financial units")["source"]
                derived.add(ws, "refund", f"[{sid}#l1]", "Refund", unit="USD", why="invented sign check")
                derived.add(ws, "other_cell", f"[{tid}#row:2/col:amount] + 1", "Other cell", unit="USD", why="invented scope check")
                draft = self.draft("financial.md",
                                   f"Refund: $20.00 [{sid}#l1].\nRefund: -$20.00 [{sid}#l1].\n"
                                   f"Result: $46 [{tid}#row:1/col:value].\n"
                                   f"Delay: 16 months [{tid}#row:2/col:value].\nDelay: 16 months [{tid}#row:3/col:value].\n"
                                   f"Result: $8.64 [{tid}#row:1/col:amount].\nResult: $8.64 [{tid}#row:2/col:amount].\n"
                                   f"Delay: 16 months [{uid}#l1].\nStudy: 16 months [{uid}#l2].\nBalance: $46 [{uid}#l3].\n")
                report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"-$20.00", "16 months", "$8.64"})
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"$20.00", "$46", "16 months", "$8.64"})
                self.assertEqual(derived.result(ws, "derived/refund").value, Decimal("-20.00"))

    def test_scale_point_records_headers_derived_items_and_seals(self):
        table = self.draft("scale.csv", "id,value,unit\nA,0.25,scale points\n")
        header = self.draft("header.csv", "id,change_scale_points\nA,0.25\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                TB.add_table(ws, table, why="invented scale points")
                hid = TB.add_table(ws, header, why="invented scale-point header")["source"]
                O.own(ws, "scale", why="unit-only correction")
                derived.add(ws, "scale", "0.25", "Derived scale", unit="scale points", why="invented scale")
                rec = R.create(ws, "figure", {"label": "Scale rating", "value": "0.25", "unit": "scale points"}, why="invented scale")
                draft = self.draft("scale.md", "The scale rating was 0.250 scale points.\n"
                                   "The derived scale was 0.250 scale points.\nThe cited scale was 0.250 scale points [scale/A].\n"
                                   f"The header scale was 0.250 scale points [{hid}#row:1/col:change_scale_points].\n")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["check", str(draft), "--checks", "figure", "--seal", "--json", "-w", str(ws.root)]), 0)
                report = json.loads(out.getvalue())
                self.assertEqual(len(by(report, "figure", "ok")), 4, by(report, "figure", "check"))
                O.write(ws, "scale", "set", "A", {"unit": "%"}, why="unit-only correction")
                derived.change(ws, "scale", unit="%", why="unit-only correction")
                R.update(ws, rec["id"], {"unit": "%"}, why="unit-only correction")
                changed = [f["said"] for d in derived.stale(ws)["drafts"] for f in d["figures"]]
                self.assertCountEqual(changed, ["0.250 scale points", "0.250 scale points", "0.250 scale points"])

    def test_monthly_and_yearly_dollar_units_are_still_currency(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                R.create(ws, "figure", {"label": "Monthly support", "value": "1250", "unit": "USD/month"}, why="invented monthly figure")
                R.create(ws, "figure", {"label": "Annual support", "value": "15000", "unit": "USD/year"}, why="invented yearly figure")
                draft = self.draft("currency-periods.md", "Monthly support was $1,250.\nAnnual support was $15,000.\n")
                report, _ = checkrun.run(ws, draft, ["figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"$1,250", "$15,000"})
                self.assertFalse(by(report, "figure", "check"), report["findings"])

    def test_years_confidence_levels_and_observed_percentages_are_not_result_rows(self):
        negative = self.draft("year-negative.txt", "Refund: ($20.00)\n")
        intervals = self.draft("confidence.txt", "Central 95% fitted-model repeat range: +0.040 to +1.283 percentage points. Observed 62.5%.\n")
        worksheet = self.draft("worksheet.csv", "id,n\nA,95\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                nid = S.add_paths(ws, [negative]).added[0]["id"]
                sid = S.add_paths(ws, [intervals]).added[0]["id"]
                TB.add_table(ws, worksheet, why="a worksheet row that is not a confidence level")
                draft = self.draft("confidence.md", f"(2099) Refund: ($20.00) [{nid}#l1].\n"
                                   f"Central 95% fitted-model repeat range: +0.040 to +1.283 percentage points [{sid}#l1].\n"
                                   f"Central 90% fitted-model repeat range: +0.040 to +1.283 percentage points [{sid}#l1].\n"
                                   f"Observed 62.5% [{sid}#l1].\nObserved 65% [{sid}#l1].\n")
                report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")},
                                 {"($20.00)", "95%", "+0.040 percentage points", "+1.283 percentage points", "62.5%"})
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"90%", "65%"})
                confidence = next(f for f in by(report, "figure", "ok") if f["text"] == "95%")
                self.assertNotIn("basis", confidence)
                self.assertNotEqual(confidence["evidence"], "worksheet/A")

    def test_currency_prefixes_and_suffixes_are_units(self):
        source = self.draft("currencies.txt", "The balance was 46 USD.\nThe balance was $46 USD.\nThe balance was EUR 46.\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                draft = self.draft("currencies.md", f"Balance: $46 [{sid}#l1].\nBalance: $46 [{sid}#l2].\nBalance: $46 [{sid}#l3].\n")
                report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                findings = by(report, "figure", "ok") + by(report, "figure", "check")
                self.assertEqual([(f["evidence"], f["level"]) for f in findings],
                                 [(f"{sid}#l1", "ok"), (f"{sid}#l2", "ok"), (f"{sid}#l3", "check")])

    def test_intervals_keep_order_and_identity(self):
        source = self.draft("ordered.txt",
                            "Approximate 95% centered-bootstrap interval for the expected gain: +3.1 percentage points to +17.1 percentage points.\n"
                            "Central 95% fitted-model repeat range: +0.040 percentage points to +1.283 percentage points.\n"
                            "Difference interval: +2.5 percentage points to +8.5 percentage points.\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                reversed_draft = self.draft("reversed.md", f"Difference interval: +8.5 to +2.5 percentage points [{sid}#l3].\n")
                mixed_draft = self.draft("mixed.md", "Central 95% fitted-model repeat range: +0.040 to +17.1 percentage points "
                                         f"[{sid}#l1] [{sid}#l2].\n")
                valid_draft = self.draft("valid.md", f"Amber minus blue interval: +2.5 to +8.5 percentage points [{sid}#l3].\n")
                unlabeled = self.draft("unlabeled.md", f"+0.040 to +17.1 percentage points [{sid}#l1] [{sid}#l2].\n")
                valid_unlabeled = self.draft("valid-unlabeled.md", f"+0.040 to +1.283 percentage points [{sid}#l1] [{sid}#l2].\n")
                combined_mixed = self.draft("combined-mixed.md", f"+0.040 to +17.1 percentage points [{sid}#l1-2].\n")
                combined_valid = self.draft("combined-valid.md", "Central 95% fitted-model repeat range: +0.040 to +1.283 percentage points "
                                            f"[{sid}#l1-2].\n")
                combined_wrong_method = self.draft("combined-wrong-method.md", "Approximate 95% centered-bootstrap interval for the expected gain: "
                                                   f"+0.040 to +1.283 percentage points [{sid}#l1-2].\n")
                for draft, expected in ((reversed_draft, 0), (mixed_draft, 0), (valid_draft, 2),
                                        (unlabeled, 0), (valid_unlabeled, 2), (combined_mixed, 0), (combined_valid, 2),
                                        (combined_wrong_method, 0)):
                    report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                    endpoints = [f for f in by(report, "figure", "ok") + by(report, "figure", "check")
                                 if "percentage points" in f["text"]]
                    self.assertEqual(sum(f["level"] == "ok" for f in endpoints), expected, endpoints)
                    self.assertEqual(sum(f["level"] == "check" for f in endpoints), 2 - expected, endpoints)

    def test_a_derived_item_resting_on_a_stale_sealed_total_is_not_current_support(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                path = self.draft("sealed.csv", "id,amount\nA,10\n")
                TB.add_table(ws, path, why="invented sealed total")
                O.own(ws, "sealed", why="change the underlying row")
                _, folder = totals.seal(ws, totals.total(ws, "sealed", sum_of="amount"), [], by="tester")
                derived.add(ws, "sealed_sum", f"sum({folder.name})", "Sealed sum", unit="USD", why="invented sealed sum")
                rec = R.create(ws, "figure", {"label": "Worksheet sum", "value": "10", "unit": "USD"}, why="invented worksheet")
                RL.relate(ws, "derived_from", rec["id"], "derived/sealed_sum", why="worksheet provenance")
                O.write(ws, "sealed", "set", "A", {"amount": "20"}, why="change the underlying row")
                draft = self.draft("sealed.md", "The sealed sum was $10.\nThe worksheet sum was $10.\n")
                report, _ = checkrun.run(ws, draft, ["figure"])
                self.assertFalse(by(report, "figure", "ok"), report["findings"])
                self.assertTrue(by(report, "figure", "check"), report["findings"])
                self.assertTrue(derived.stale(ws)["derived"])

    def test_count_stat_and_parenthesized_negative_matches(self):
        prose = self.draft("counts.txt", "The study included 16 cases.\nThe reported range was 5-6 percent.\nRefund: ($20.00)\n")
        stats = self.draft("stats.csv", "id,n\nA,46\n")
        duration = self.draft("duration.csv", "id,value,unit\nA,16,months\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / profile, profile)
                sid = S.add_paths(ws, [prose]).added[0]["id"]
                tid = TB.add_table(ws, stats, why="invented statistics")["source"]
                TB.add_table(ws, duration, why="invented duration")
                draft = self.draft("counts.md", f"The study included 16 cases [{sid}#l1].\n"
                                   f"The change was -5% [{sid}#l2].\nRefund: ($20.00) [{sid}#l3].\n"
                                   f"We found n = 46 [{tid}#row:1/col:n].\nThe duration was 16 months [duration/A].\n")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["check", str(draft), "--checks", "figure", "--seal", "--json", "-w", str(ws.root)]), 0)
                report = json.loads(out.getvalue())
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"-5%"})
                self.assertEqual(derived.stale(ws)["drafts"], [])

    def test_leading_n_of_m_cases_is_checked_at_the_cited_place(self):
        source = self.draft("count-construction.txt", "In the invented archive, 25 of 40 cases followed a violent death.\n")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"count-construction-{profile}", profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                valid = self.draft(f"count-valid-{profile}.md", f"The archive had 25 of 40 cases [{sid}#l1].\n")
                report, _ = checkrun.run(ws, valid, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"25 of 40 cases", "40 cases"})
                self.assertFalse(by(report, "figure", "check"), report["findings"])
                mutated = self.draft(f"count-mutated-{profile}.md", f"The archive had 24 of 40 cases [{sid}#l1].\n")
                report, _ = checkrun.run(ws, mutated, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(report, "figure", "check")}, {"24 of 40 cases"})
                self.assertEqual({f["text"] for f in by(report, "figure", "ok")}, {"40 cases"})

    def test_explicit_difference_binds_terms_direction_and_sign(self):
        source = self.draft("difference-source.txt",
                            "Selection by amber minus selection by blue: +4.0 percentage points.\n")
        claims = [
            ("Selection by amber minus selection by blue: +4.0 percentage points", "ok"),
            ("Selection by amber minus selection by blue: -4.0 percentage points", "check"),
            ("Selection by blue minus selection by amber: +4.0 percentage points", "check"),
            ("Selection by blue minus selection by amber: -4.0 percentage points", "ok"),
            ("Blue minus amber: -4.0 percentage points", "ok"),
            ("Selection by amber minus selection by blue: +4.0%", "check"),
            ("Selection by green minus selection by blue: +4.0 percentage points", "check"),
            ("Selection by amber minus: +4.0 percentage points", "check"),
            ("The result was +4.0 percentage points", "ok"),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"difference-{profile}", profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                for i, (claim, expected) in enumerate(claims):
                    with self.subTest(profile=profile, claim=claim):
                        draft = self.draft(f"difference-{profile}-{i}.md", f"{claim} [{sid}#l1].\n")
                        report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                        findings = [f for f in report["findings"] if f["check"] == "figure"]
                        self.assertEqual([f["level"] for f in findings], [expected], findings)
                        if expected == "ok":
                            self.assertEqual(findings[0]["basis"]["place"], sid + "#l1")

    def test_scale_points_keep_values_units_ranges_and_direction(self):
        source = self.draft("scale-source.txt",
                            "Difference between the two selections: +0.250 scale points.\n"
                            "Amber minus blue: +0.250 scale points.\n"
                            "Scale interval: +0.250 scale points to +0.750 scale points.\n"
                            "The proportion was 0.250.\n")
        claims = [
            (1, "Difference between the two selections: +0.250 scale points", [("+0.250 scale points", "ok")]),
            (1, "Difference between the two selections: +0.750 scale points", [("+0.750 scale points", "check")]),
            (1, "Difference between the two selections: 25.0%", [("25.0%", "check")]),
            (1, "Difference between the two selections: +0.250 percentage points", [("+0.250 percentage points", "check")]),
            (2, "Amber minus blue: +0.250 scale points", [("+0.250 scale points", "ok")]),
            (2, "Amber minus blue: +0.750 scale points", [("+0.750 scale points", "check")]),
            (2, "Blue minus amber: -0.250 scale points", [("-0.250 scale points", "ok")]),
            (2, "Blue minus amber: +0.250 scale points", [("+0.250 scale points", "check")]),
            (3, "Scale interval: +0.250 to +0.750 scale points",
             [("+0.250 scale points", "ok"), ("+0.750 scale points", "ok")]),
            (3, "Scale interval: +0.350 to +0.750 scale points",
             [("+0.350 scale points", "check"), ("+0.750 scale points", "ok")]),
            (3, "Scale interval: +0.250 to +0.850 scale points",
             [("+0.250 scale points", "ok"), ("+0.850 scale points", "check")]),
            (4, "The proportion was 25.0%", [("25.0%", "ok")]),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"scale-{profile}", profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                for i, (line, claim, expected) in enumerate(claims):
                    with self.subTest(profile=profile, claim=claim):
                        draft = self.draft(f"scale-{profile}-{i}.md", f"{claim} [{sid}#l{line}].\n")
                        report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                        findings = [f for f in report["findings"] if f["check"] == "figure"]
                        self.assertCountEqual([(f["text"], f["level"]) for f in findings], expected, findings)

    def test_an_unscoped_numeric_occurrence_is_a_candidate_not_verified_support(self):
        data = self.draft("budgets.csv", "advance_ratings_per_recording,relaxation_gain_over_uniform_pp\n6,10.789079\n")
        wrong = "When choosing seven excerpts, selection by relaxation minus selection by liking gave +10.8 percentage points."
        plausible = "A reported relaxation gain was +10.8 percentage points."
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"unscoped-{profile}", profile)
                sid = S.add_paths(ws, [data]).added[0]["id"]
                for i, claim in enumerate((wrong, plausible)):
                    draft = self.draft(f"unscoped-{profile}-{i}.md", claim + "\n")
                    report, _ = checkrun.run(ws, draft, ["figure"])
                    self.assertEqual(by(report, "figure", "ok"), [])
                    finding, = by(report, "figure", "check")
                    self.assertEqual(finding["text"], "+10.8 percentage points")
                    self.assertIn("does not establish the quantity or comparison", finding["message"])
                    self.assertNotIn("basis", finding)
                draft = self.draft(f"scoped-{profile}.md",
                                   f"The reported gain was +10.8 percentage points [{sid}#row:1/col:relaxation_gain_over_uniform_pp].\n")
                report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                self.assertEqual([f["text"] for f in by(report, "figure", "ok")], ["+10.8 percentage points"])

    def test_explicit_interval_target_conflicts_do_not_pass_on_bounds_alone(self):
        source = self.draft("interval-source.txt",
                            "Approximate 95% centered-bootstrap interval for the expected gain: +3.1 percentage points "
                            "to +17.1 percentage points.\n"
                            "Central 95% fitted-model repeat range: +0.040 percentage points to +1.283 percentage points.\n")
        claims = [
            (1, "Approximate 95% centered-bootstrap interval for the expected gain: +3.1 to +17.1 percentage points",
             [("+3.1 percentage points", "ok"), ("+17.1 percentage points", "ok")]),
            (2, "Central 95% fitted-model repeat range: +0.040 to +1.283 percentage points",
             [("+0.040 percentage points", "ok"), ("+1.283 percentage points", "ok")]),
            (2, "Approximate 95% centered-bootstrap interval for the expected gain: +0.040 to +1.283 percentage points",
             [("+0.040 percentage points", "check"), ("+1.283 percentage points", "check")]),
            (2, "Central 95% fitted-model repeat range: +0.140 to +1.283 percentage points",
             [("+0.140 percentage points", "check"), ("+1.283 percentage points", "ok")]),
            (2, "+0.040 to +1.283 percentage points",
             [("+0.040 percentage points", "ok"), ("+1.283 percentage points", "ok")]),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"interval-{profile}", profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                for i, (line, claim, expected) in enumerate(claims):
                    with self.subTest(profile=profile, claim=claim):
                        draft = self.draft(f"interval-{profile}-{i}.md", f"{claim} [{sid}#l{line}].\n")
                        report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                        wanted = {text for text, _ in expected}
                        findings = [f for f in report["findings"] if f["check"] == "figure" and f["text"] in wanted]
                        self.assertCountEqual([(f["text"], f["level"]) for f in findings], expected, findings)

    def test_shared_final_unit_checks_both_range_endpoints(self):
        source = self.draft("range-source.txt", "Difference interval: +2.5 percentage points to +8.5 percentage points.\n")
        claims = [
            ("+2.5 to +8.5 percentage points", [("+2.5 percentage points", "ok"), ("+8.5 percentage points", "ok")]),
            ("+3.5 to +8.5 percentage points", [("+3.5 percentage points", "check"), ("+8.5 percentage points", "ok")]),
            ("+2.5 to +9.5 percentage points", [("+2.5 percentage points", "ok"), ("+9.5 percentage points", "check")]),
            ("+3.5 percentage points to +8.5 percentage points",
             [("+3.5 percentage points", "check"), ("+8.5 percentage points", "ok")]),
        ]
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"range-{profile}", profile)
                sid = S.add_paths(ws, [source]).added[0]["id"]
                for i, (claim, expected) in enumerate(claims):
                    with self.subTest(profile=profile, claim=claim):
                        draft = self.draft(f"range-{profile}-{i}.md", f"Difference interval: {claim} [{sid}#l1].\n")
                        report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                        findings = [f for f in report["findings"] if f["check"] == "figure"]
                        self.assertCountEqual([(f["text"], f["level"]) for f in findings], expected, findings)
        _, _, parsed = figure.passage_figures("+2.5 to +8.5 percentage points")
        self.assertEqual([(n[1], n[2]) for n in parsed], [("+2.5", "percentage_points"), ("+8.5", "percentage_points")])

    def test_percent_and_percentage_points_at_the_cited_estimate(self):
        csv = self.draft("changes.csv", "estimate,unit,n\n7.64,percentage points,46\n7.64,percent,46\n0.0764,proportion,46\n")
        data = self.draft("estimates.json", '{"a":{"value":7.64,"unit":"pp"},"b":{"value":7.64,"unit":"%"}}')
        note = self.draft("reading.txt", "The share was 6 percent; the difference was 3 percentage\npoints.\n")
        columns = self.draft("columns.csv", "change (percentage points),change (%)\n12.5,18.2\n")
        for profile in PROFILES:
            ws = W.init(self.base / profile, profile)
            sid, jid, nid, cid = [S.add_paths(ws, [p]).added[0]["id"] for p in (csv, data, note, columns)]
            # A calculation from another cell in the same file cannot justify the wrong value at this cell.
            derived.add(ws, "unrelated", f"[{sid}#row:2/col:estimate] + 1", "Another result", unit="pp", why="invented")
            for place, correct, wrong in [
                (sid + "#row:1/col:estimate", "+7.6 percentage points", ["8.6 percentage points", "7.6%", "−7.6 pp"]),
                (sid + "#row:1", "7.6 pp", ["46 percentage points", "46%"]),
                (sid + "#row:2/col:estimate", "7.6 percent", ["7.6 percentage points", "764%"]),
                (sid + "#row:3/col:estimate", "7.6%", ["7.6 pp", "0.0764%"]),
                (jid + "#json:/a/value", "7.6 pp", ["7.6%"]),
                (jid + "#json:/b/value", "7.6%", ["7.6 pp"]),
                (nid + "#l1-2", "3 percentage points", ["6 percentage points", "3%"]),
                (cid + "#row:1", "12.5 percentage points", ["12.5%", "18.2 pp"]),
            ]:
                with self.subTest(profile=profile, place=place):
                    claims = [correct, *wrong]
                    draft = self.draft("draft.md", "\n".join(f"The result was {claim} [{place}]." for claim in claims))
                    report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                    self.assertEqual([f["text"] for f in by(report, "figure", "ok")], [correct])
                    self.assertCountEqual([f["text"] for f in by(report, "figure", "check")], wrong)
                    self.assertEqual(by(report, "figure", "ok")[0]["basis"]["place"], place)
                    self.assertCountEqual([v for p in report["map"]["passages"] for v in p["checkable"]], claims)

    def test_figure_units_in_rows_derived_items_and_sealed_drafts(self):
        table = self.draft("rates.csv", "id,value,unit\nA,-2.34,percentage points\n")
        for profile in PROFILES:
            ws = W.init(self.base / profile, profile)
            TB.add_table(ws, table, why="made-up estimates")
            O.own(ws, "rates", why="record corrections")
            derived.add(ws, "difference", "9", "Quarterly difference", unit="pp", why="an example")
            record = R.create(ws, "figure", {"label": "Annual change", "value": "1", "unit": "percentage point"},
                              why="an example")
            draft = self.draft("rates.md", "We observed −2.3 percentage points [rates/A].\n"
                               "We observed −2.3% [rates/A].\nThe difference was −2.34 pp.\nThe share was −2.34%.\n"
                               "The quarterly difference was 9 percentage points.\nThe quarterly difference was 9%.\n"
                               "The annual change was 1 percentage point.\nThe annual change was 1%.\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["check", str(draft), "--checks", "figure", "--seal", "--json", "-w", str(ws.root)])
            report = json.loads(out.getvalue())
            self.assertEqual({f["text"]: f["basis"]["item"] for f in by(report, "figure", "ok")},
                             {"−2.3 percentage points": "rates/A", "9 percentage points": "derived/difference",
                              "1 percentage point": record["id"]})
            self.assertCountEqual([f["text"] for f in by(report, "figure", "check")], ["−2.3%", "−2.34 pp", "−2.34%", "9%", "1%"])
            self.assertFalse(derived.stale(ws)["drafts"])
            O.write(ws, "rates", "set", "A", {"unit": "%"}, why="correct the unit only")
            derived.change(ws, "difference", unit="%", why="correct the unit only")
            R.update(ws, record["id"], {"unit": "%"}, why="correct the unit only")
            changed = [f["said"] for d in derived.stale(ws)["drafts"] for f in d["figures"]]
            self.assertCountEqual(changed, ["−2.3 percentage points", "9 percentage points", "1 percentage point"])

    def test_a_different_unit_changes_a_statement(self):
        def said(unit):
            text = f"The difference was 7 {unit}."
            _, values = ST._shape(text)
            return {"text": text, "items": [], "values": values}

        points, percent, equivalent = said("percentage points"), said("%"), said("pp")
        self.assertEqual(ST.relation(points, percent), "changed")
        self.assertEqual(ST.relation(points, equivalent), "same")
        self.assertEqual(consistency._shape(points["text"])[:2], consistency._shape(equivalent["text"])[:2])
        self.assertNotEqual(consistency._shape(points["text"])[1], consistency._shape(percent["text"])[1])

    def test_two_thousand_and_two_thousand_one_character_quotes_are_checked(self):
        ws = W.init(self.base / "long-quotes", PROFILES[0])
        def long_quote(n):
            text = ("alpha beta gamma delta " * (n // 20 + 1))[:n].rstrip()
            return text + "x" * (n - len(text))

        quotes = {n: long_quote(n) for n in (2000, 2001)}
        source = self.draft("long-quote-source.txt", quotes[2000] + "\n" + quotes[2001] + "\n")
        S.add_paths(ws, [source])
        valid = []
        for n, q in quotes.items():
            valid.extend([f'"{q}"', f"“{q}”"])
        fabricated = "omega" + quotes[2001][5:]
        valid.extend([f'"{fabricated}"', f"“{fabricated}”"])
        draft = self.draft("long-quotes.md", "\n".join(valid) + "\n")
        report, _ = checkrun.run(ws, draft, ["quote"])
        self.assertEqual(len(by(report, "quote", "ok")), 4, report["findings"])
        self.assertEqual(len(by(report, "quote", "stop")), 2, report["findings"])
        self.assertTrue(all(len(f["text"]) == 2001 for f in by(report, "quote", "stop")))

    def test_quote_scanner_is_linear_for_unmatched_openers_and_preserves_spans(self):
        import time
        from checks import draft_quotes

        text = 'before “three curly words” and "three straight words" after'
        spans = draft_quotes._quoted_spans(text)
        self.assertEqual([(text[start:end], inner) for start, end, inner in spans],
                         [("“three curly words”", "three curly words"), ('"three straight words"', "three straight words")])
        nested = '“unmatched opener "three valid words"'
        self.assertEqual([inner for _, _, inner in draft_quotes._quoted_spans(nested)], ["three valid words"])
        for text, expected in (('""abc"', (1, 6, "abc")), ('"a"abc"', (2, 7, "abc")), ('"ab"abc"', (3, 8, "abc"))):
            with self.subTest(adjacent=text):
                self.assertEqual(draft_quotes._quoted_spans(text), [expected])
        for text in ("“”abc”", "“a”abc”", "“ab”abc”"):
            self.assertEqual(draft_quotes._quoted_spans(text), [], "a curly closing quote never becomes the next opener")
        started = time.monotonic()
        self.assertEqual(draft_quotes._quoted_spans("“" * 100000), [])
        self.assertLess(time.monotonic() - started, 2.0, "100,000 unmatched opening quotes must not backtrack quadratically")

    def test_a_mark_that_opens_nothing_does_not_hide_the_quotations_after_it(self):
        from checks import draft_quotes

        real = ' He wrote "the pickup was at noon" and "she left by five" too.'
        both = ["the pickup was at noon", "she left by five"]
        far = "word " * 600
        for label, text, expected in (
                ("an inch mark", 'The 6" pipe froze.' + real, both),
                ("an inch mark far before", 'The 6" pipe froze. ' + far + real, both),
                ("a fraction of an inch", 'A 6½" pipe froze.' + real, both),
                ("a size", 'A 6"x8" board split.' + real, both),
                ("a closing mark left over", 'It ended there." Then' + real, both),
                ("an opening mark never closed", '"It began there. ' + far + real, both),
                ("a curly opening mark never closed", "“It began there. " + far + "He wrote “the pickup was at noon” too.", both[:1]),
                ("inches inside a quotation", '"the pipe was 6" long," she wrote.' + real, ["the pipe was 6", *both]),
                ("a space out of place", 'He wrote" the pickup was at noon" then.', [" the pickup was at noon"]),
                ("a year before a closing mark", 'He wrote "they moved in 2019" and "she left by five" too.', ["they moved in 2019", both[1]])):
            with self.subTest(label):
                self.assertEqual([inner for _, _, inner in draft_quotes._quoted_spans(text)], expected)

        ws = W.init(self.base / "inch-mark", PROFILES[0])
        S.add_paths(ws, [self.draft("inch-source.txt", "The pickup was at noon on Friday.\n")])
        report, _ = checkrun.run(ws, self.draft("inch.md", 'The 6" pipe froze. He wrote "the pickup was at midnight" that day.\n'), ["quote"])
        self.assertEqual([f["text"] for f in by(report, "quote", "stop")], ["the pickup was at midnight"], report["findings"])

    def test_adjacent_short_straight_quotes_keep_finding_spans(self):
        ws = W.init(self.base / "adjacent-short-quotes", PROFILES[0])
        source = self.draft("adjacent-short-source.txt", "alpha beta gamma\n")
        S.add_paths(ws, [source])
        inner = "alpha beta gamma"
        for prefix, start in (('""', 1), ('"a"', 2), ('"ab"', 3)):
            with self.subTest(prefix=prefix):
                draft = self.draft(f"adjacent-{start}.md", prefix + inner + '"\n')
                report, _ = checkrun.run(ws, draft, ["quote"])
                found = by(report, "quote", "ok")
                self.assertEqual(len(found), 1, report["findings"])
                self.assertEqual(found[0]["span"], [0, start, start + len(inner) + 2])

    def test_a_courtesy_copy_is_the_draft(self):
        ws, ids = self.fill("court-matter")
        body = ("The petitioner asks the court to set the matter for hearing in the spring term.\n"
                "The respondent has not answered the second set of requests for production yet.\n"
                "The parties met twice and could not agree on the schedule for the children.\n"
                "The petitioner paid every installment of support on time since the last order.\n"
                "The respondent moved out of the residence in the first week of the new year.\n"
                "The court should order the respondent to answer within twenty eight days.\n"
                "Counsel for the respondent wrote that “the answers will follow after the holidays” in her letter.\n")
        filing = self.draft("motion.txt", body)
        copies = self.base / "courtesy"
        copies.mkdir()
        (copies / "motion-courtesy-copy.txt").write_text("COURTESY COPY\n" + body + "Delivered to chambers.\n", encoding="utf-8")
        S.add_paths(ws, [copies])
        report, _ = checkrun.run(ws, filing, ["quote"])
        self.assertEqual(by(report, "quote", "ok"), [], "a quote is never found in a copy of the draft itself")
        self.assertEqual(len(by(report, "quote", "stop")), 1)

    def test_a_quote_of_common_words_on_a_long_line(self):
        ws, ids = self.fill("court-matter")
        many = self.base / "many"
        many.mkdir()
        for i in range(40):  # each holds every word of the quote, in another order, and more often
            (many / f"letter-{i:02}.txt").write_text(f"Letter {i}. Some other manner, through and through; manner other some, some other.\n", encoding="utf-8")
        long_line = ("The court may punish contempt " + "and order relief " * 80
                     + "by sequestration, through some other manner, or by any remedy the law allows.")
        (many / "zz-contempt.txt").write_text("(750 ILCS 5/505) Sec. 505.\n" + long_line + "\n", encoding="utf-8")
        S.add_paths(ws, [many])
        d = self.draft("long-line.txt", "Payment may be enforced “through some other manner,” as the statute says.\n")
        report, _ = checkrun.run(ws, d, ["quote"])
        self.assertEqual(by(report, "quote", "stop"), [])
        self.assertIn("zz-contempt.txt", by(report, "quote", "ok")[0]["message"])

    def test_a_section_is_not_the_start_of_another(self):
        ws, ids = self.fill("court-matter")
        law = self.base / "statutes"
        law.mkdir()
        (law / "750_ILCS_5_505.1_Unemployment_of_person_owing_duty_of_support.txt").write_text(
            "Sec. 505.1. Unemployment.\n(a) Whenever it is determined.\n", encoding="utf-8")
        (law / "750_ILCS_5_505_Child_support.txt").write_text("Sec. 505. Child support.\n(a) Duty of support.\n(3) Income.\n(A) Gross.\n",
                                                             encoding="utf-8")
        S.add_paths(ws, [law])
        d = self.draft("sections.txt", "Support follows 750 ILCS 5/505(a)(3)(A). Unemployment is 750 ILCS 5/505.1(a).\n")
        report, _ = checkrun.run(ws, d, ["citation"])
        cites = {f["text"]: f["message"] for f in report["findings"] if f["check"] == "citation"}
        self.assertIn("750_ILCS_5_505_Child_support.txt", cites["750 ILCS 5/505(a)(3)(A)"])
        self.assertIn("505.1_Unemployment", cites["750 ILCS 5/505.1(a)"])

    def test_contact_details_a_filing_must_carry(self):
        from checks import privacy

        ws, ids = self.fill("court-matter")
        d = self.draft("signed.txt", "Respectfully submitted,\nPat Example, 12 Elm Street, (555) 201-3344, pat@example.com\n"
                                     "CERTIFICATE OF SERVICE: served on counsel at lee@example.org and on 555-201-9999.\n"
                                     "Her number is 555-201-7777. SSN 123-45-6789.\n")
        before = {f["text"] for f in checkrun.run(ws, d, ["privacy"])[0]["findings"] if f["check"] == "privacy"}
        self.assertTrue({"(555) 201-3344", "pat@example.com", "12 Elm Street", "lee@example.org", "555-201-9999"} <= before)
        privacy.add_terms(ws, ["555.201.3344", "PAT@example.com", "12 Elm Street", "lee@example.org", "(555) 201-9999", "123-45-6789"],
                          privacy.PUBLIC_FILE)
        after = {f["text"]: f["level"] for f in checkrun.run(ws, d, ["privacy"])[0]["findings"] if f["check"] == "privacy"}
        self.assertEqual(after, {"555-201-7777": "check", "123-45-6789": "stop"}, "a listed contact is not flagged; a stop always stops")

    def test_the_copy_of_an_opinion_that_holds_the_pinpoint(self):
        ws, ids = self.fill("court-matter")
        cases = self.base / "cases"
        cases.mkdir()
        (cases / "In re Marriage of Roe 2018 IL App (2d) 171034 (scan).txt").write_text(
            "In re Marriage of Roe\n2018 IL App (2d) 171034\nAs said at ¶ 82, the court weighed the factors. It found the house\n"
            "was marital property.\n", encoding="utf-8")
        (cases / "In re Marriage of Roe 2018 IL App (2d) 171034.txt").write_text(
            "In re Marriage of Roe\n2018 IL App (2d) 171034\n¶ 81 Earlier.\n¶ 82     The court weighed the factors.\n"
            "It found the house was marital property.\n¶ 83 Later.\n", encoding="utf-8")
        S.add_paths(ws, [cases])
        d = self.draft("pin.txt", "The court “found the house was marital property.” In re Marriage of Roe, 2018 IL App (2d) 171034, ¶ 82.\n")
        report, _ = checkrun.run(ws, d, ["citation", "quote"])
        f = next(f for f in report["findings"] if f["check"] == "citation")
        self.assertEqual(f["level"], "ok", f["message"])
        self.assertIn("¶ 82 at l4-5", f["message"], "the whole paragraph, in the copy where it starts a line")
        q = [x for x in report["findings"] if x["check"] == "quote"]
        self.assertEqual([x["level"] for x in q], ["ok"], q)

    def test_law_texts_named_by_the_profile(self):
        ws, ids = self.fill("court-matter")
        (self.base / "filings").mkdir()
        (self.base / "filings" / "motion.txt").write_text("MOTION\nUnder 750 ILCS 5/510, support may change.\n", encoding="utf-8")
        S.add_paths(ws, [self.base / "filings"])
        overrides = {"citations": {"law": {"folders": ["Authorities"]}}}
        cfg = json.loads((ws.root / "workspace.json").read_text(encoding="utf-8"))
        cfg["profile_overrides"] = {**cfg.get("profile_overrides", {}), **overrides}
        (ws.root / "workspace.json").write_text(json.dumps(cfg), encoding="utf-8")
        ws = W.open_workspace(ws.root)
        d = self.draft("cites-510.txt", "Support may change under 750 ILCS 5/510.\n")
        report, _ = checkrun.run(ws, d, ["citation"])
        f = next(f for f in report["findings"] if f["text"] == "750 ILCS 5/510")
        self.assertEqual(f["level"], "check")
        self.assertIn("not among your law texts", f["message"])

    def test_own_notes_never_count_as_evidence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                notes = self.base / f"analysis-{profile}.md"
                notes.write_text("# My analysis\nThe respondent hid the second account until June.\n", encoding="utf-8")
                S.add_paths(ws, [notes], fences=["notes"])
                nid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == notes.name)
                rtype, fields = ("event", {"date": "2026-06-01", "what": "Account found"}) if profile == "court-matter" \
                    else ("statement", {"said": "Account found", "recorded_on": "2026-06-01"})
                rec = R.create(ws, rtype, fields, [("The respondent hid the second account until June.", f"{nid}#l2")], why="from my notes")
                self.assertEqual(rec["status"], "unverified", "a quote in one's own notes is not evidence")
                self.assertEqual(rec["evidence"][0]["check"]["result"], "in-notes")
                with self.assertRaises(R.RecordError):
                    R.confirm_quotes(ws, rec["id"], why="I wrote it")
                found, _ = __import__("collator.index", fromlist=["search"]).search(ws, "second account")
                self.assertEqual([str(h.locator).split("#")[0] for h in found], [nid], "notes are searched like anything else")
                d = self.draft(f"n-{profile}.txt", "He wrote “The respondent hid the second account until June.”\n"
                                                    f"Again: “The respondent hid the second account until June.” [{nid}#l2]\n")
                report, _ = checkrun.run(ws, d, ["quote"])
                self.assertEqual(by(report, "quote", "ok"), [])
                self.assertEqual(len(by(report, "quote", "stop")), 1, "found nowhere but the notes")
                cited = by(report, "quote", "check")
                self.assertEqual(len(cited), 1)
                self.assertIn("never count as evidence", cited[0]["message"])

    def test_privacy(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["private", "add", "Robin", "-w", str(ws.root)])
                d = self.draft(f"p-{profile}.txt",
                               "Robin started school. robin likes trucks. SSN 123-45-6789.\n"
                               "Card 4111 1111 1111 1111 was charged; account 000123456789.\n"
                               "Call (312) 555-1234 or write pat@example.test at 1234 N Clark Street.\n"
                               "He was born on 3/4/2018.\n"
                               "Not a card: 1234 5678 9012 3456.\n")
                report, _ = checkrun.run(ws, d, ["privacy"])
                stops = sorted(f["text"] for f in by(report, "privacy", "stop"))
                self.assertEqual(stops, ["123-45-6789", "4111 1111 1111 1111", "Robin", "robin"])
                checks = {f["message"].split(":")[0].split(",")[0] for f in by(report, "privacy", "check")}
                self.assertTrue({"a phone number", "an email address", "a street address", "a long number", "a birth date"} <= checks, checks)

    def test_digits_inside_a_fingerprint_are_neither_a_card_nor_a_long_number(self):
        from checks import privacy

        fingerprint = "e27cacaee106d3529a2046e0b89749424871919693a07b68d7110602b05703ee"
        run = "89749424871919693"
        self.assertIn(run, fingerprint)
        self.assertTrue(privacy.luhn(run))
        ws, ids = self.fill("court-matter")
        paper = make_pdf(self.base / "cashflow.pdf", [[
            "From 2090-04-01 through 2090-04-30,",
            "external outflows for the selected accounts totaled USD 755 (cash-flow proof",
            fingerprint[:32], fingerprint[32:] + ").",
            "Card 4111 1111 1111 1111 paid the rest.",
        ]])
        report, _ = checkrun.run(ws, paper, ["privacy"])
        self.assertEqual([(f["level"], f["text"]) for f in report["findings"] if f["check"] == "privacy"],
                         [("stop", "4111 1111 1111 1111")])

        def found(text):
            return [(f["level"], "".join(f["text"].split())) for f in privacy.scan(ws, text, lambda o: f"o{o}", [], part_index=0)]

        for text in (fingerprint, fingerprint.upper(), f"File SHA-256: {fingerprint}",
                     f"(cash-flow proof {fingerprint[:30]}\n{fingerprint[30:]})."):
            with self.subTest(fingerprint=text):
                self.assertEqual(found(text), [])
        for text, digits in ((f"Card {run}", run), (fingerprint + "a", run), (fingerprint[1:], run),
                             (f"{fingerprint[:32]} {fingerprint[32:]}", run),
                             (f"{fingerprint[:16]}\n{fingerprint[16:48]}\n{fingerprint[48:]}", run),
                             ("Card4111111111111111", "4111111111111111")):
            with self.subTest(not_a_fingerprint=text):
                self.assertEqual(found(text), [("stop", digits)])

    def test_a_word_draft_and_the_command(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                docx = make_docx(self.base / f"d-{profile}.docx", [
                    "The order says “The hearing was moved to March 3, 2026.”",
                    "It never says “The parties shall sell the house.”",
                ])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main(["check", str(docx), "--checks", ",".join(ALL), "-w", str(ws.root)])
                self.assertEqual(code, 1, "a stop finding fails the check")
                self.assertIn("Fix before it leaves (1)", out.getvalue())
                reports = sorted((ws.root / "drafts").glob("drf-*/check-*.json"))
                self.assertTrue(reports)
                data = json.loads(reports[-1].read_text())
                self.assertEqual(data["counts"]["stop"], 1)
                md = reports[-1].with_suffix(".md").read_text()
                self.assertIn("## Fix before it leaves", md)
                self.assertIn("What these checks do not see", md)
                clean = make_docx(self.base / f"clean-{profile}.docx", ["The order says “The hearing was moved to March 3, 2026.”"])
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["check", str(clean), "-w", str(ws.root)]), 0)

    def test_drafts_are_not_evidence(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                d = self.draft(f"n-{profile}.txt", "A unique zebra sentence in a draft only.\n")
                checkrun.run(ws, d, ["quote"])
                from collator import index as I

                self.assertEqual(I.search(ws, "zebra")[0], [], "a draft is never searched as evidence")

    def test_timeline_privacy_scans_source_locator_and_check_text(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                for term in ("order.txt", "l2", "word for word"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        main(["private", "add", term, "-w", str(ws.root)])
                out = io.StringIO()
                html = self.base / f"all-fields-{profile}.html"
                csv = self.base / f"all-fields-{profile}.csv"
                with contextlib.redirect_stdout(out):
                    code = main(["timeline", "--html", str(html), "--csv", str(csv), "-w", str(ws.root)])
                self.assertEqual(code, 1, out.getvalue())
                self.assertIn("order.txt", csv.read_text(encoding="utf-8"), "the private-only filename is serialized")
                for term in ("order.txt", "l2", "word for word"):
                    self.assertIn(term, out.getvalue())
                self.assertIn("privacy check found", html.read_text(encoding="utf-8"))

    def test_timeline_runs_the_privacy_check(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, ids = self.fill(profile)
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["private", "add", "Hearing", "-w", str(ws.root)])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = main(["timeline", "--html", str(self.base / f"t-{profile}.html"), "--csv", str(self.base / f"t-{profile}.csv"), "-w", str(ws.root)])
                self.assertEqual(code, 1)
                # "Hearing" is in the entry's summary and in its quote
                self.assertIn("Privacy: 2 to fix", out.getvalue())
                self.assertIn("privacy check found", (self.base / f"t-{profile}.html").read_text())


if __name__ == "__main__":
    unittest.main()


class ChecksRemediationRegressionTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def draft(self, name, text):
        p = self.base / name
        p.write_text(text, encoding="utf-8")
        return p

    def test_chk06_multi_sentence_difference_interval_and_confidence_checks(self):
        src = self.draft(
            "stats.txt",
            "Selection by amber minus selection by blue: +4.0 percentage points.\n"
            "Difference interval: +2.5 percentage points to +8.5 percentage points.\n"
            "Central 95% fitted-model repeat range: +0.040 percentage points to +1.283 percentage points.\n",
        )
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check06-{profile}", profile)
                sid = S.add_paths(ws, [src]).added[0]["id"]
                bad = self.draft(
                    f"bad-{profile}.md",
                    f"Selection by blue minus selection by amber: +4.0 percentage points [{sid}#l1].\n"
                    f"Difference interval: +8.5 to +2.5 percentage points [{sid}#l2].\n"
                    f"Approximate 95% centered-bootstrap interval for the expected gain: +0.040 to +1.283 percentage points [{sid}#l3].\n"
                    "Conclusion: further study is warranted.\n",
                )
                report, _ = checkrun.run(ws, bad, ["citation", "figure"])
                self.assertEqual(by(report, "figure", "ok"), [], report["findings"])
                checks = by(report, "figure", "check")
                self.assertGreaterEqual(len(checks), 5, checks)
                # Conversely, a trailing sentence containing "minus" must not corrupt an earlier valid rate figure.
                good = self.draft(
                    f"good-{profile}.md",
                    f"The headline shift was +4.0 percentage points [{sid}#l1].\n"
                    "Note: gross minus tax equals net.\n",
                )
                report2, _ = checkrun.run(ws, good, ["citation", "figure"])
                self.assertEqual([f["text"] for f in by(report2, "figure", "ok")], ["+4.0 percentage points"])
                self.assertEqual(by(report2, "figure", "check"), [])

    def test_chk09_leading_bracketed_citation_keeps_difference_and_interval_offsets(self):
        src = self.draft(
            "lead.txt",
            "Selection by amber minus selection by blue: +4.0 percentage points.\n"
            "Difference interval: +2.5 percentage points to +8.5 percentage points.\n",
        )
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check09-{profile}", profile)
                sid = S.add_paths(ws, [src]).added[0]["id"]
                d1 = self.draft(f"lead-diff-{profile}.md",
                                f"[{sid}#l1] Selection by blue minus selection by amber: +4.0 percentage points.\n")
                r1, _ = checkrun.run(ws, d1, ["citation", "figure"])
                self.assertEqual(by(r1, "figure", "ok"), [], r1["findings"])
                self.assertEqual([f["text"] for f in by(r1, "figure", "check")], ["+4.0 percentage points"])

                d2 = self.draft(f"lead-iv-{profile}.md",
                                f"Per [{sid}#l2], Difference interval: +8.5 to +2.5 percentage points.\n")
                r2, _ = checkrun.run(ws, d2, ["citation", "figure"])
                self.assertEqual(by(r2, "figure", "ok"), [], r2["findings"])
                self.assertEqual(len(by(r2, "figure", "check")), 2, r2["findings"])

    def test_chk10_explicitly_cited_stale_derived_record_and_misfit_row_are_refused(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check10-{profile}", profile)
                tbl = self.draft(f"gross-{profile}.csv", "id,amount\nA,12000\n")
                TB.add_table(ws, tbl, name="gross", why="invented gross table")
                O.own(ws, "gross", why="enable edit")
                _, folder = totals.seal(ws, totals.total(ws, "gross", sum_of="amount"), [], by="tester")
                derived.add(ws, "sealed_gross", f"sum({folder.name})", "Sealed gross", unit="USD", why="invented")
                rec = R.create(ws, "figure", {"label": "Worksheet gross", "value": "12000", "unit": "USD"}, why="invented")
                RL.relate(ws, "derived_from", rec["id"], "derived/sealed_gross", why="invented provenance")
                O.write(ws, "gross", "set", "A", {"amount": "24000"}, why="underlying changed")
                bad_csv = self.draft(f"bad-{profile}.csv", "id,amount\nR1,100,999\n")
                TB.add_table(ws, bad_csv, name="bad", why="invented misfit")

                d = self.draft(f"cited-stale-{profile}.md",
                               f"Worksheet gross was $12,000 [{rec['id']}].\n"
                               "The amount was $100 [bad/R1].\n")
                report, _ = checkrun.run(ws, d, ["citation", "figure"])
                self.assertEqual(by(report, "figure", "ok"), [], report["findings"])
                checks = {f["text"]: f["message"] for f in by(report, "figure", "check")}
                self.assertIn("$12,000", checks)
                self.assertIn("stale", checks["$12,000"])
                self.assertIn("$100", checks)
                self.assertIn("more cells", checks["$100"])

    def test_chk19_export_fence_stop_enforced_on_all_quote_match_branches(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check19-{profile}", profile)
                open_doc = self.draft(f"open-{profile}.txt", "HEADER\nThe parties met on Tuesday.\n")
                secret = self.draft(f"clinic-{profile}.txt", "CLINIC\nThe patient missed three therapy sessions in May.\n")
                open_sid = S.add_paths(ws, [open_doc]).added[0]["id"]
                sec_sid = S.add_paths(ws, [secret], fences=["health"]).added[0]["id"]
                rtype = "fact" if profile == "court-matter" else "statement"
                fields = {"statement": "Missed therapy sessions"} if profile == "court-matter" else {"said": "Missed therapy sessions"}
                rec = R.create(ws, rtype, fields, [("The patient missed three therapy sessions in May.", f"{sec_sid}#l2")],
                               why="invented clinic note")
                R.flag(ws, rec["id"], "contested", True, why="disputed")

                cases = [
                    ("wrong_source", f'They noted "The patient missed three therapy sessions in May." [{open_sid}#l2]\n'),
                    ("wrong_line", f'They noted "The patient missed three therapy sessions in May." [{sec_sid}#l1]\n'),
                    ("same_words", f'They noted "the patient missed three therapy sessions in may." [{sec_sid}#l2]\n'),
                    ("contested_rec", f'They noted "The patient missed three therapy sessions in May." [{rec["id"]}]\n'),
                ]
                for label, text in cases:
                    with self.subTest(branch=label):
                        d = self.draft(f"check19-{profile}-{label}.txt", text)
                        report, _ = checkrun.run(ws, d, ["quote", "privacy"])
                        stops = by(report, "privacy", "stop")
                        self.assertEqual(len(stops), 1, (label, report["findings"]))
                        self.assertGreaterEqual(report["counts"].get("stop", 0), 1)

    def test_chk21_privacy_unicode_apostrophe_wrap_dashes_dob_and_addresses(self):
        from checks import privacy

        ws = W.init(self.base / "check21", "court-matter")
        privacy.add_terms(ws, ["José", "O'Brien", "Pat Smith"])
        stop_cases = [
            "Jose\u0301",
            "O\u2019Brien",
            "Pat\nSmith",
            "123\u201345\u20136789",
            "123\u201145\u20116789",
            "123 45 6789",
            "4111\u20131111\u20131111\u20131111",
            "4111\u00a01111\u00a01111\u00a01111",
            "Acct-4111-1111-1111-1111",
        ]
        check_cases = [
            "D.O.B. 3/4/2018",
            "D.O.B.: 03/04/2018",
            "Child born MARCH 4, 2018",
            "Child born 4 March 2018",
            "1234 N CLARK STREET",
            "123 5th Avenue",
        ]
        for s in stop_cases:
            with self.subTest(stop_case=s):
                res = privacy.scan(ws, s, lambda o: f"o{o}", part_index=0)
                self.assertTrue(any(f["level"] == "stop" for f in res), (s, res))
                for f in res:
                    self.assertIsNotNone(f["span"])
                    self.assertEqual(s[f["span"][1]:f["span"][2]], f["text"])
        for s in check_cases:
            with self.subTest(check_case=s):
                res = privacy.scan(ws, s, lambda o: f"o{o}", part_index=0)
                self.assertTrue(any(f["level"] == "check" for f in res), (s, res))
        # Verify NFD prefix does not shift spans of later matches.
        combo = "Cafe\u0301 Jose\u0301 SSN 123\u201345\u20136789."
        res = privacy.scan(ws, combo, lambda o: f"o{o}", part_index=0)
        by_text = {f["text"]: f["span"] for f in res}
        self.assertEqual(combo[by_text["Jose\u0301"][1]:by_text["Jose\u0301"][2]], "Jose\u0301")
        self.assertEqual(combo[by_text["123\u201345\u20136789"][1]:by_text["123\u201345\u20136789"][2]], "123\u201345\u20136789")

    def test_chk24_figure_check_live_filters_fenced_derived_and_made_from(self):
        import os

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check24-{profile}", profile)
                fence = "minor" if profile == "court-matter" else "identifying"
                tbl = self.draft(f"ledger24-{profile}.csv", "id,amount\nL1,500\n")
                TB.add_table(ws, tbl, name="ledger24", why="invented ledger")
                O.own(ws, "ledger24", why="allow edits")
                derived.add(ws, "secret_calc", "sum(ledger24.amount) * 2", "Secret total", unit="USD", why="invented")
                rec = R.create(ws, "figure", {"label": "Open worksheet", "value": "1000", "unit": "USD"}, why="invented")
                RL.relate(ws, "derived_from", rec["id"], "derived/secret_calc", why="invented provenance")
                # Now change underlying value so rec is stale, AND fence the table row AFTER derived was created.
                O.write(ws, "ledger24", "set", "L1", {"amount": "700"}, why="changed amount")
                R.set_fences(ws, "ledger24/L1", [fence], why="fence added later")
                draft = self.draft(f"check24-{profile}.md", f"Open worksheet was $1,000 [{rec['id']}].\nThe secret total was $1,400.\n")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    report, _ = checkrun.run(ws, draft, ["citation", "figure"])
                asst_dump = json.dumps(report["findings"])
                self.assertNotIn("secret_calc", asst_dump)
                self.assertNotIn("1,400", [f["text"] for f in by(report, "figure", "ok")])
                self.assertIsNotNone(report.record, "withheld derived item must trigger person record check")
                person_dump = json.dumps(report.record[0]["findings"])
                self.assertIn("secret_calc", person_dump)

    def test_chk46_chk47_chk48_chk52_chk53_figure_edge_cases(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check46-{profile}", profile)
                # 90%, 80%, 50%, 100% confidence intervals
                c90 = self.draft(f"c90-{profile}.txt",
                                 "Central 90% fitted-model repeat range: +0.040 percentage points to +1.283 percentage points.\n"
                                 "Central 80% fitted-model repeat range: +0.100 percentage points to +0.900 percentage points.\n")
                # parenthesized and trailing-minus ledger negatives rounding
                p47 = self.draft(f"p47-{profile}.txt", "Refund: -20.144\nDebit: -35.678\n")
                # multi-line conflicting method + unlabeled repeated-unit reversed bounds + mixed shared/repeated
                iv = self.draft(f"iv-{profile}.txt",
                                "Central 95% fitted-model repeat range: +0.040 percentage points to +17.1 percentage points.\n"
                                "Approximate 95% centered-bootstrap interval for the expected gain: +0.040 percentage points to +1.283 percentage points.\n"
                                "Summary range: +1.0 to +2.0 percentage points.\n"
                                "Detail range: +3.0 percentage points to +4.0 percentage points.\n")
                # month-only vs day-specific date
                d52 = self.draft(f"d52-{profile}.txt", "The hearing took place in March 2026.\nThe order was signed March 19, 2026.\n")
                # ISO currencies & non-$ currency symbols
                cur = self.draft(f"cur-{profile}.txt", "The balance was 46 EUR.\nThe fee was $46.\nThe refund was £46.\n")
                sids = {m["original_name"]: m["id"] for m in S.add_paths(ws, [c90, p47, iv, d52, cur]).added}

                d_c90 = self.draft(f"d_c90-{profile}.md",
                                   f"Central 90% fitted-model repeat range: +0.040 to +1.283 percentage points [{sids[c90.name]}#l1].\n"
                                   f"Central 80% fitted-model repeat range: +0.100 to +0.900 percentage points [{sids[c90.name]}#l2].\n")
                r_c90, _ = checkrun.run(ws, d_c90, ["citation", "figure"])
                self.assertEqual({f["text"] for f in by(r_c90, "figure", "ok")} & {"90%", "80%"}, {"90%", "80%"})
                self.assertEqual(by(r_c90, "figure", "check"), [])

                d_47 = self.draft(f"d_47-{profile}.md",
                                  f"Refund: ($20.14) [{sids[p47.name]}#l1].\nDebit: 35.68- [{sids[p47.name]}#l2].\n")
                r_47, _ = checkrun.run(ws, d_47, ["citation", "figure"])
                ok47 = by(r_47, "figure", "ok")
                self.assertEqual({f["text"] for f in ok47}, {"($20.14)", "35.68-"})
                self.assertTrue(all(f["basis"]["places"] == 2 for f in ok47), ok47)

                d_48a = self.draft(f"d_48a-{profile}.md",
                                   f"Central 95% fitted-model repeat range: +0.040 to +1.283 percentage points [{sids[iv.name]}#l1-2].\n")
                r_48a, _ = checkrun.run(ws, d_48a, ["citation", "figure"])
                self.assertEqual(by(r_48a, "figure", "ok"), [], r_48a["findings"])
                self.assertEqual({f["text"] for f in by(r_48a, "figure", "check")},
                                 {"95%", "+0.040 percentage points", "+1.283 percentage points"})

                d_48b = self.draft(f"d_48b-{profile}.md",
                                   f"The interval was +1.283 percentage points to +0.040 percentage points [{sids[iv.name]}#l2].\n")
                r_48b, _ = checkrun.run(ws, d_48b, ["citation", "figure"])
                self.assertEqual(by(r_48b, "figure", "ok"), [], r_48b["findings"])
                self.assertEqual(len(by(r_48b, "figure", "check")), 2)

                d_48c = self.draft(f"d_48c-{profile}.md",
                                   f"Detail range: +4.0 percentage points to +3.0 percentage points [{sids[iv.name]}#l3-4].\n")
                r_48c, _ = checkrun.run(ws, d_48c, ["citation", "figure"])
                self.assertEqual(by(r_48c, "figure", "ok"), [], r_48c["findings"])

                d_52 = self.draft(f"d_52-{profile}.md",
                                  f"The hearing took place on March 19, 2026 [{sids[d52.name]}#l1].\n"
                                  f"The order was signed in March 2026 [{sids[d52.name]}#l2].\n")
                r_52, _ = checkrun.run(ws, d_52, ["citation", "figure"])
                self.assertEqual([f["text"] for f in by(r_52, "figure", "check")], ["March 19, 2026"])
                self.assertEqual([f["text"] for f in by(r_52, "figure", "ok")], ["March 2026"])

                R.create(ws, "figure", {"label": "Euro balance", "value": "46", "unit": "EUR"}, why="invented eur")
                d_53 = self.draft(f"d_53-{profile}.md",
                                  f"The fee was 999 EUR [{sids[cur.name]}#l1].\n"
                                  f"The fee was 999 USD [{sids[cur.name]}#l2].\n"
                                  f"The fee was 46 EUR [{sids[cur.name]}#l2].\n"
                                  f"The fee was €46 [{sids[cur.name]}#l1].\n"
                                  f"The refund was 46 GBP [{sids[cur.name]}#l3].\n"
                                  "The euro balance was 46 EUR.\n")
                r_53, _ = checkrun.run(ws, d_53, ["citation", "figure"])
                self.assertEqual([f["text"] for f in by(r_53, "figure", "check")], ["999 EUR", "999 USD", "46 EUR"])
                self.assertEqual([f["text"] for f in by(r_53, "figure", "ok")], ["€46", "46 GBP", "46 EUR"])

    def test_spaced_minus_currency_and_trailing_en_dash_negative_in_figure_check(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"spaced-neg-{profile}", profile)
                src = self.draft(
                    f"neg-{profile}.txt",
                    "Total owed: - $100 due immediately.\nAccount balance 500\u2013 net due.\n",
                )
                sid = S.add_paths(ws, [src]).added[0]["id"]
                bad = self.draft(
                    f"neg-bad-{profile}.md",
                    f"He owes $100 [{sid}#l1].\nBalance is $500 [{sid}#l2].\n",
                )
                r_bad, _ = checkrun.run(ws, bad, ["citation", "figure"])
                self.assertEqual(by(r_bad, "figure", "ok"), [], r_bad["findings"])
                good = self.draft(
                    f"neg-good-{profile}.md",
                    f"He owes -$100 [{sid}#l1].\nBalance is -$500 [{sid}#l2].\n",
                )
                r_good, _ = checkrun.run(ws, good, ["citation", "figure"])
                self.assertEqual([f["text"] for f in by(r_good, "figure", "ok")], ["-$100", "-$500"])


class PublicListTests(unittest.TestCase):
    """Only the person changes what a filing may carry."""

    def test_an_assistant_shell_cannot_change_the_list(self):
        import os

        with tempfile.TemporaryDirectory() as tmp, TempCache():
            ws = W.init(Path(tmp) / "ws", "court-matter")
            saved = {k: os.environ.get(k) for k in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "COLLATOR_ASSISTANT")}
            try:
                for k in saved:
                    os.environ.pop(k, None)
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["public", "add", "pat@example.com", "-w", str(ws.root)]), 0)
                os.environ["CLAUDECODE"] = "1"
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = main(["public", "remove", "pat@example.com", "-w", str(ws.root)])
                self.assertNotEqual(code, 0)
                self.assertIn("in their own terminal", out.getvalue())
                from checks import privacy

                self.assertEqual(privacy.terms(ws, privacy.PUBLIC_FILE), ["pat@example.com"])
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(main(["private", "add", "Robin", "-w", str(ws.root)]), 0, "adding a private term only makes it stricter")
                    self.assertNotEqual(main(["private", "remove", "Robin", "-w", str(ws.root)]), 0)
                self.assertEqual(privacy.terms(ws), ["Robin"], "only the person removes one")
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
