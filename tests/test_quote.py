import tempfile
import unittest
from pathlib import Path

from checks import quote as Q
from collator import sources as S
from collator import workspace as W

from _helpers import PROFILES, TempCache, make_eml


def sid_of(ws, name):
    return next(m["id"] for m in S.list_sources(ws) if m["original_name"] == name)


class QuoteCheckTests(unittest.TestCase):
    """Every test runs under both profiles: the two-profile rule."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        inbox = self.base / "inbox"
        inbox.mkdir()
        (inbox / "order.txt").write_text(
            "ORDER\n"
            "The hearing was moved to March 3, 2026.\n"
            "Both parties agreed to the evi-\n"
            "dence schedule, which the court’s clerk will “post” online.\n"
            "The deposit of $4,250 — paid in April — stays in trust.\n"
            "Last line.\n",
            encoding="utf-8",
        )
        (inbox / "figures.csv").write_text("label,amount\nRent,1850\nDeposit,4250\n", encoding="utf-8")
        (inbox / "results.json").write_text('{"main": {"r": -0.04, "n": 1240}}', encoding="utf-8")
        make_eml(inbox / "pickup.eml", body="Hi Sam,\nThe pickup moved to 5 pm on Friday.\nThanks")
        (inbox / "archive.zip").write_bytes(b"PK\x03\x04not really a zip")
        self.inbox = inbox

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def each(self):
        for profile in PROFILES:
            ws = W.init(self.base / f"ws-{profile}", profile)
            S.add_paths(ws, [self.inbox])
            yield profile, ws

    def test_exact_at_its_place(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = sid_of(ws, "order.txt")
                r = Q.check(ws, "The hearing was moved to March 3, 2026.", f"{sid}#l2")
                self.assertEqual((r["result"], r["match"], r["place"]), ("found", "exact", f"{sid}#l2"))

    def test_capitals_count(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = sid_of(ws, "order.txt")
                r = Q.check(ws, "the hearing was moved to march 3, 2026.", f"{sid}#l2")
                self.assertEqual(r["result"], "same-words", "not found: the same words, apart from capitals, are a lead")
                self.assertIn("not verified", Q.describe(r))

    def test_typography_and_broken_words(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = sid_of(ws, "order.txt")
                r = Q.check(ws, "agreed to the evidence schedule, which the court's clerk will \"post\" online.", sid)
                self.assertEqual((r["result"], r["match"]), ("found", "typographic"))
                self.assertEqual(r["place"], f"{sid}#l3-4")
                r = Q.check(ws, "The deposit of $4,250 - paid in April - stays in trust.", f"{sid}#l5")
                self.assertEqual((r["result"], r["match"]), ("found", "typographic"))

    def test_ellipsis_and_brackets(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = sid_of(ws, "order.txt")
                r = Q.check(ws, "The hearing was moved … 2026.", f"{sid}#l2")
                self.assertEqual((r["result"], r["omissions"]), ("found", ["ellipsis"]))
                r = Q.check(ws, "[t]he deposit of $4,250", f"{sid}#l5")
                self.assertEqual((r["result"], r["omissions"]), ("found", ["brackets"]))
                r = Q.check(ws, "[t]he deposit of $4,520", f"{sid}#l5")
                self.assertEqual(r["result"], "not-found", "the words after a bracket must still match exactly")
                r = Q.check(ws, "[The] deposit of $4,250 — paid in April", f"{sid}#l5")
                self.assertEqual((r["result"], r["omissions"]), ("found", ["brackets"]))
                r = Q.check(ws, "The hearing [was] stays in trust.", sid)
                self.assertEqual(r["result"], "not-found", "a bracket stands for a few characters, not a passage")

    def test_the_place_counts(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = sid_of(ws, "order.txt")
                r = Q.check(ws, "Last line.", f"{sid}#l2")
                self.assertEqual((r["result"], r["place"]), ("found-elsewhere", f"{sid}#l6"))
                r = Q.check(ws, "Not in the order at all.", sid)
                self.assertEqual(r["result"], "not-found")

    def test_tables_data_and_mail(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                csv_ = sid_of(ws, "figures.csv")
                r = Q.check(ws, "4250", f"{csv_}#row:2/col:amount")
                self.assertEqual((r["result"], r["place"]), ("found", f"{csv_}#row:2/col:amount"))
                r = Q.check(ws, "4250", f"{csv_}#row:1/col:amount")
                self.assertEqual(r["result"], "found-elsewhere")
                data = sid_of(ws, "results.json")
                r = Q.check(ws, "-0.04", f"{data}#json:/main/r")
                self.assertEqual(r["result"], "found")
                r = Q.check(ws, "−0.04", f"{data}#json:/main/r")
                self.assertEqual((r["result"], r["match"]), ("found", "typographic"))
                mail = sid_of(ws, "pickup.eml")
                r = Q.check(ws, "The pickup moved to 5 pm on Friday.", f"{mail}#m1")
                self.assertEqual(r["result"], "found")
                self.assertTrue(r["place"].startswith(f"{mail}#m1:l"))

    def test_a_quote_does_not_change_a_word_by_dropping_its_start_or_end(self):
        letter = self.base / "terms.txt"
        letter.write_text("Ineligible for reimbursement.\nineligible for reimbursement.\n"
                          "The reimbursement was conditional.\n", encoding="utf-8")
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                sid = S.add_paths(ws, [letter]).added[0]["id"]
                for words in ("eligible for reimbursement", "The reimbursement was condition"):
                    self.assertEqual(Q.check(ws, words, sid)["result"], "not-found")
                self.assertEqual(Q.check(ws, "ineligible for reimbursement", sid + "#l2")["result"], "found")

    def test_no_text_is_said_plainly(self):
        for profile, ws in self.each():
            with self.subTest(profile=profile):
                r = Q.check(ws, "anything", sid_of(ws, "archive.zip"))
                self.assertEqual(r["result"], "no-text")
                self.assertIn("check the original yourself", r["note"])

    def test_described_for_a_person(self):
        found = {"result": "found", "match": "exact", "omissions": [], "place": "src-0123456789ab#p2:l4", "note": None}
        self.assertEqual(Q.describe(found, "src-0123456789ab#p2:l4"), "found word for word")
        self.assertEqual(Q.describe(found, "src-0123456789ab#p2"), "found word for word at p2:l4")
        gone = {"result": "not-found", "match": None, "omissions": [], "place": None, "note": "it is not anywhere in a.pdf"}
        self.assertEqual(Q.describe(gone), "not found: it is not anywhere in a.pdf")


if __name__ == "__main__":
    unittest.main()


class RowAndOcrQuoteTests(unittest.TestCase):
    """A row quoted as a line of a CSV, a control character, and what two OCR readings mix up."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        inbox = self.base / "inbox"
        inbox.mkdir()
        (inbox / "card.csv").write_text("date,card,description,amount\n"
                                        "2026-09-06,Made-up Card x0001,MADE-UP STORE 12 N MAIN ST,79.31\n"
                                        "2026-09-07,Made-up Card x0001,MADE-UP CAFE,4.10\n", encoding="utf-8")
        (inbox / "order.txt").write_text("ORDER\nContinued for status on August 18, 2026, at 11:30 a.m. before the judge.\n"
                                         "1. Name: ____________________\n", encoding="utf-8")
        self.inbox = inbox

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_row_control_character_and_ocr_look_alikes(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                S.add_paths(ws, [self.inbox])
                card, order = sid_of(ws, "card.csv"), sid_of(ws, "order.txt")
                r = Q.check(ws, "2026-09-06,Made-up Card x0001,MADE-UP STORE 12 N", card)
                self.assertEqual((r["result"], r["match"]), ("found", "cells"))
                self.assertTrue(r["place"].endswith("#row:1"), r["place"])
                cells = "2026-09-06,Made-up Card x0001,MADE-UP STORE 12 N"
                for column in ("date", "amount"):
                    elsewhere = Q.check(ws, cells, f"{card}#row:1/col:{column}")
                    self.assertEqual((elsewhere["result"], elsewhere["place"]), ("found-elsewhere", f"{card}#row:1"))
                across = Q.check(ws, "2026-09-06 card: Made-up Card x0001", f"{card}#row:1/col:date")
                self.assertEqual((across["result"], across["place"]), ("found-elsewhere", f"{card}#row:1"))
                self.assertEqual(Q.check(ws, "2026-09-06,Made-up Card x0002,MADE-UP STORE", card)["result"], "not-found")
                self.assertEqual(Q.check(ws, "1. \x07Name: ____________________", f"{order}#l3")["result"], "found")
                r = Q.check(ws, "continued for status on August 18, 2026, at I1:30 a.m. before", f"{order}#l2")
                self.assertEqual(r["result"], "same-words")  # never found: a person reads the original


class QuoteRemediationRegressionTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_chk07_numeric_edge_guards_reject_truncation_and_dropped_signs(self):
        from collator import records as R

        src = self.base / "numbers.txt"
        src.write_text(
            "The damages totaled $1,250,000 in 2025.\n"
            "The change was -5.2 percent per year.\n"
            "The fee was $12.95 per month.\n"
            "The refund was ($20.00) on May 1.\n"
            "The debit was $20.00- on May 2.\n"
            "The fee was $1,250 dollars in fees.\n",
            encoding="utf-8",
        )
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check07-{profile}", profile)
                sid = S.add_paths(ws, [src]).added[0]["id"]
                bad_quotes = [
                    ("The damages totaled $1,250", f"{sid}#l1"),
                    ("5.2 percent per year", f"{sid}#l2"),
                    ("The fee was $12", f"{sid}#l3"),
                    ("$20.00", f"{sid}#l4"),
                    ("The refund was ($20.00", f"{sid}#l4"),
                    ("The debit was $20.00", f"{sid}#l5"),
                    ("250 dollars in fees", f"{sid}#l6"),
                ]
                for quote, loc in bad_quotes:
                    with self.subTest(quote=quote):
                        res = Q.check(ws, quote, loc)
                        self.assertEqual(res["result"], "not-found", (quote, res))
                # Creating a fact record with a truncated magnitude must NOT verify.
                rtype = "fact" if profile == "court-matter" else "statement"
                fields = {"statement": "Damages were $1,250"} if profile == "court-matter" else {"said": "Damages were $1,250"}
                rec = R.create(ws, rtype, fields, [("The damages totaled $1,250", f"{sid}#l1")], why="invented")
                self.assertNotEqual(rec["status"], "verified")
                # Complete signed/grouped numbers still verify as exact.
                for good, loc in (
                    ("The damages totaled $1,250,000", f"{sid}#l1"),
                    ("-5.2 percent per year", f"{sid}#l2"),
                    ("The fee was $12.95", f"{sid}#l3"),
                    ("($20.00)", f"{sid}#l4"),
                    ("The debit was $20.00-", f"{sid}#l5"),
                    ("$1,250 dollars in fees", f"{sid}#l6"),
                ):
                    res = Q.check(ws, good, loc)
                    self.assertEqual((res["result"], res["match"]), ("found", "exact"), (good, res))

    def test_chk50_multi_place_checks_only_cited_locators(self):
        from checks import draft_quotes as DQ
        from collator import citations as C
        from collator import textfmt

        lines_src = self.base / "multi_lines.txt"
        lines_src.write_text("Line one alpha words.\nLine two beta words.\nOnly on line three gamma words.\n", encoding="utf-8")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check50-{profile}", profile)
                msid = S.add_paths(ws, [lines_src]).added[0]["id"]
                metas = {m["id"]: m for m in S.list_sources(ws)}
                cite = C.Citation("key", "@k", 0, 0, 2, "l1", "@k", places=[f"{msid}#l1", f"{msid}#l2"])
                out = []
                DQ._at_places(None, ws, out, "Only on line three gamma words", [f"{msid}#l1", f"{msid}#l2"], cite, "l1", (0, 0, 10), metas)
                self.assertEqual([(f["level"], f["check"]) for f in out], [("check", "quote")], out)
                self.assertIn("#l3", out[0]["message"])

                # Multi-page source with a repeated phrase on pages 1, 2, and 3 cited at pages 2-3.
                import hashlib

                pdf_src = self.base / f"rep-{profile}.txt"
                pdf_src.write_text("placeholder\n", encoding="utf-8")
                psid = S.add_paths(ws, [pdf_src]).added[0]["id"]
                pmeta = S.load_meta(ws, psid)
                twin_path = S.twin_file(ws, pmeta)
                blocks = [
                    textfmt.Block("page", "1", ["Repeated header phrase here."]),
                    textfmt.Block("page", "2", ["Repeated header phrase here."]),
                    textfmt.Block("page", "3", ["Repeated header phrase here."]),
                ]
                serialized = textfmt.dumps(psid, blocks)
                twin_path.write_text(serialized, encoding="utf-8")
                pmeta["type"] = "pdf"
                pmeta["text_sha256"] = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
                pmeta["coverage"]["units"] = 3
                S.write_meta(ws, pmeta, "test")
                metas[psid] = pmeta
                out2 = []
                DQ._at_places(None, ws, out2, "Repeated header phrase here.", [f"{psid}#p2", f"{psid}#p3"], cite, "l1", (0, 0, 10), metas)
                self.assertEqual([(f["level"], f["check"]) for f in out2], [("ok", "quote")], out2)
                self.assertEqual(out2[0]["evidence"], f"{psid}#p2:l1")

    def test_chk51_exponents_not_digits_and_multiline_fast_ocr_warning_preserved(self):
        from collator import textfmt

        sup_src = self.base / "sup.txt"
        sup_src.write_text("The limit is 10\u00b2 dollars today.\nThe amount was $4,250\u00b9 yesterday.\n"
                           "The share was 1\u00bd units.\nThe \ufb01ling was accepted.\n", encoding="utf-8")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check51-{profile}", profile)
                sid = S.add_paths(ws, [sup_src]).added[0]["id"]
                self.assertEqual(Q.check(ws, "The limit is 102 dollars today.", f"{sid}#l1")["result"], "not-found")
                self.assertEqual(Q.check(ws, "The amount was $4,2501 yesterday.", f"{sid}#l2")["result"], "not-found")
                self.assertEqual(Q.check(ws, "The share was 11/2 units.", f"{sid}#l3")["result"], "not-found")
                self.assertEqual(Q.check(ws, "The limit is 10\u00b2 dollars today.", f"{sid}#l1")["result"], "found")
                self.assertEqual(Q.check(ws, "The filing was accepted.", f"{sid}#l4")["match"], "typographic")

                # Multi-line " | " quote in [fast OCR] text preserves fast_ocr and warning in describe().
                import hashlib

                ocr_src = self.base / f"ocr-{profile}.txt"
                ocr_src.write_text("placeholder\n", encoding="utf-8")
                osid = S.add_paths(ws, [ocr_src]).added[0]["id"]
                ometa = S.load_meta(ws, osid)
                twin_path = S.twin_file(ws, ometa)
                blocks = [textfmt.Block("page", "1", [textfmt.FAST_OCR_MARK, "First fast line here", "Second fast line here"])]
                serialized = textfmt.dumps(osid, blocks)
                twin_path.write_text(serialized, encoding="utf-8")
                ometa["type"] = "pdf"
                ometa["text_sha256"] = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
                ometa["coverage"].update({"method": "ocr", "units": 1, "ocr_pages": [1]})
                S.write_meta(ws, ometa, "test")
                res = Q.check(ws, "First fast line here | Second fast line here", f"{osid}#p1")
                self.assertEqual(res["result"], "found")
                self.assertTrue(res.get("fast_ocr"))
                self.assertIn("fast OCR", Q.describe(res))

    def test_chk07_spaced_signs_en_dash_and_punctuated_same_words_edges(self):
        from collator import checkrun

        src = self.base / "edges.txt"
        src.write_text(
            "Total owed: - $100 due immediately.\n"
            "Adjustment: - 100 units remaining.\n"
            "Payment: $ 100 received today.\n"
            "Account balance 500\u2013 net due.\n"
            "The loss was -1,000,000 in damages overall.\n"
            "The loss was (1,000,000) in damages overall.\n"
            "The plaintiff paid 100.99 for filing fees.\n",
            encoding="utf-8",
        )
        csv_src = self.base / "ledger_dash.csv"
        csv_src.write_text("item,amount\nFee,500\u2013\n", encoding="utf-8")

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"check07-ext-{profile}", profile)
                sid = S.add_paths(ws, [src]).added[0]["id"]
                csid = S.add_paths(ws, [csv_src]).added[0]["id"]
                bad_quotes = [
                    ("$100 due immediately", f"{sid}#l1"),
                    ("100 units remaining", f"{sid}#l2"),
                    ("100 received today", f"{sid}#l3"),
                    ("Account balance 500", f"{sid}#l4"),
                    ("Fee,500", f"{csid}#row:1"),
                    ("...1,000,000 in damages overall...", f"{sid}#l5"),
                    ("[...] 1,000,000 in damages overall...", f"{sid}#l6"),
                    ('"1,000,000 in damages overall..."', f"{sid}#l5"),
                    ("The plaintiff paid 100\u2026", f"{sid}#l7"),
                ]
                for quote, loc in bad_quotes:
                    with self.subTest(quote=quote):
                        res = Q.check(ws, quote, loc)
                        self.assertEqual(res["result"], "not-found", (quote, res))
                for good, loc in (
                    ("- $100 due immediately", f"{sid}#l1"),
                    ("Account balance 500\u2013", f"{sid}#l4"),
                    ("Fee,500\u2013", f"{csid}#row:1"),
                    ("The plaintiff paid 100.99\u2026", f"{sid}#l7"),
                ):
                    with self.subTest(good=good):
                        res = Q.check(ws, good, loc)
                        self.assertEqual(res["result"], "found", (good, res))
                # End-to-end checkrun: neither quote nor figure passes as ok for dropped spaced minus or trailing en-dash.
                draft = self.base / f"draft-{profile}.md"
                draft.write_text(
                    f'He owes "$100 due immediately" [{sid}#l1].\n'
                    f'Summary states "Account balance 500" [{sid}#l4].\n',
                    encoding="utf-8",
                )
                rep, _ = checkrun.run(ws, draft, ["citation", "quote", "figure"])
                ok_qf = [f for f in rep["findings"] if f["check"] in ("quote", "figure") and f["level"] == "ok"]
                self.assertEqual(ok_qf, [], rep["findings"])
