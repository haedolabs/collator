"""A draft and its receipt use the verified wording at a dated, attached reference."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from collator import CollatorError, authority, checkrun, data_sources, receipts, sources, workspace
from collator.cli_receipts import seal_draft
from collator.page import App
from _helpers import PROFILES, TempCache


STATUTE = "990 ILCS 95/12"
COUNTY = "Cook County Rule 98.3.1"
CITY = "Chicago Municipal Code § 99-4-010"


def edition(root, date, revised=False, duplicate=False):
    folder = root / date
    folder.mkdir()
    items = []
    rule = "(a) Keep the blue sample.\n(1) Measure three rings.\n(b)(1) Keep the red sample.\n(2) Mark its label.\n"
    texts = [(STATUTE, rule.replace("blue", "green") if revised else rule), (COUNTY, "Inspect each card.\n"),
             (CITY, "Mark each sheet.\n"), (STATUTE + ".1", "A different adjacent section.\n")]
    if duplicate:
        texts.append((COUNTY, "Another printed version.\n"))
    for n, (citation, body) in enumerate(texts):
        def file(name, contents):
            (folder / name).write_bytes(contents)
            return {"path": name, "sha256": hashlib.sha256(contents).hexdigest()}
        text = file(f"{n}.txt", body.encode())
        original = file(f"{n}.html", ("<pre>" + body + "</pre>").encode())
        original["publisher_url"] = f"https://example.test/rules#{n}"
        items.append(dict(citation=citation, original=original, text=text, fragment=f"rule-{n}"))
    manifest = {"format": 1, "collection": "sample", "edition": date, "items": items}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return data_sources.register(folder)["id"]


class AuthorityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.old = edition(self.root, "one")
        self.ws = workspace.init(self.root / "matter", PROFILES[0])
        self.draft = self.root / "notice.txt"

    def check(self, text=None, choice=None):
        if text:
            self.draft.write_text(text)
        return checkrun.run(self.ws, self.draft, options={"cite_editions": [choice] if choice else []})

    def test_exact_pinpoints_same_words_and_both_profiles(self):
        for profile in PROFILES:
            self.ws = workspace.init(self.root / profile, profile)
            data_sources.select(self.ws, self.old, True)
            report, _ = self.check(f'“Keep the blue sample.” See {STATUTE}(a).\nSee {COUNTY}.\nSee {CITY}.\n')
            reviewed = list(authority.review(report))
            self.assertEqual([c["citation"] for c in reviewed], [STATUTE + "(a)", COUNTY, CITY])
            self.assertEqual([c["level"] for c in reviewed], ["ok"] * 3)
            row = reviewed[0]["editions"][0]
            self.assertEqual((row["first_line"], row["last_line"]), (1, 2))
            self.assertTrue(row["selected"])
            self.assertIn("three rings", row["passage"])
            self.assertNotIn("red", row["passage"])
            self.assertEqual([f["level"] for f in report["findings"] if f["check"] == "quote"], ["ok"])
            wrong, _ = self.check(f'“Keep the red sample.” See {STATUTE}(a).\n')
            self.assertIn("stop", [f["level"] for f in wrong["findings"] if f["check"] == "quote"])
            missing, _ = self.check(f"See {STATUTE}(a)(2). Also § 55.")
            self.assertEqual([c["level"] for c in authority.review(missing)], ["check"])
            self.assertTrue(any(f["text"] == "§ 55" for f in missing["findings"]))

    def test_conflict_choice_and_portable_receipt(self):
        second = edition(self.root, "two", revised=True)
        for ident in (self.old, second):
            data_sources.select(self.ws, ident, True)
        report, _ = self.check(f"See {STATUTE}(a).\n")
        row, = authority.review(report)
        self.assertEqual(row["level"], "check")
        self.assertFalse(any(e["selected"] for e in row["editions"]))
        report, path = self.check(choice=f"{STATUTE}(a)={self.old}:1")
        self.assertEqual(next(authority.review(report))["level"], "ok")
        receipt, folder = seal_draft(self.ws, report, path)
        self.assertNotIn(str(self.root), json.dumps(receipt))
        self.assertEqual(len(receipt["authority_citations"][0]["editions"]), 2)
        self.assertEqual({e["role"] for e in receipt["files"] if "edition" in e}, {"edition text", "edition original", "edition manifest"})
        moved = (self.root / "one").rename(self.root / "archived")
        data_sources.register(moved)
        data_sources.select(self.ws, self.old, False)
        for _ in range(2):
            missing, _ = self.check()
            self.assertEqual(next(authority.review(missing))["level"], "check")
        result = receipts.verify(receipt, folder, ws=self.ws)
        self.assertTrue(result["intact"])
        self.assertTrue(all(s == "unchanged" for _, s, _ in result["files"]))
        (moved / "0.html").write_text("Changed bytes")
        self.assertIn("changed", [s for _, s, _ in receipts.verify(receipt, folder, ws=self.ws)["files"]])
        with self.assertRaisesRegex(CollatorError, "changed"):
            seal_draft(self.ws, report, path)

    def test_only_attached_exact_entries_verified_not_fts_mentions(self):
        second = edition(self.root, "two", duplicate=True)
        data_sources.select(self.ws, second, True)
        report, _ = self.check(f"See {COUNTY}. See {STATUTE}0. See {CITY}-1.")
        row, = authority.review(report)
        self.assertEqual(row["level"], "check")
        self.assertEqual([c["source"] for c in row["editions"]], [second, second])
        self.assertGreaterEqual(report["counts"]["stop"], 2)
        with self.assertRaisesRegex(CollatorError, "did not match"):
            self.check(choice=f"{STATUTE}={second}")
        app = App(self.ws)
        result = app.check([(self.draft.name, self.draft.read_bytes())], {"cite_edition": [f"{COUNTY}={second}:5"]})
        row, = result["authority_review"]
        self.assertTrue(row["editions"][1]["selected"])
        (self.root / "two/4.html").write_text("Changed original")
        result = app.check([(self.draft.name, self.draft.read_bytes())], {})
        self.assertTrue(any(f["level"] == "stop" and "verify" in f["message"] for f in result["findings"]))

    def test_existing_workspace_citation_keeps_its_original(self):
        local = self.root / (STATUTE.replace("/", "-") + ".txt")
        local.write_text(f"{STATUTE}\n(a) Historical original.\n")
        sources.add_paths(self.ws, [local])
        before, path = self.check(f"See {STATUTE}(a).")
        old, = before["map"]["items"]
        self.assertTrue(old["item"].startswith("src-"))
        receipt, folder = seal_draft(self.ws, before, path)
        data_sources.select(self.ws, self.old, True)
        after, _ = self.check()
        self.assertEqual(after["map"]["items"], before["map"]["items"])
        self.assertTrue(all(s == "unchanged" for _, s, _ in receipts.verify(receipt, folder, ws=self.ws)["files"]))
        original, = (self.ws.sources_dir / old["item"]).glob("original*")
        original.chmod(0o600)
        original.write_text("Substituted after the historical check.")
        for _ in range(2):
            report, _ = self.check()
            self.assertEqual(next(authority.review(report))["level"], "stop")
            self.assertEqual(report["map"]["items"], [])

    def test_rejected_choice_preserves_previous_decision(self):
        second = edition(self.root, "two", revised=True)
        for key in (second, self.old):
            data_sources.select(self.ws, key, True)
        choice = f"{STATUTE}(a)={second}:1"
        report, _ = self.check(f"See {STATUTE}(a).", choice=choice)
        previous = list(authority.review(report))
        with self.assertRaisesRegex(CollatorError, "fingerprint"):
            self.check(choice=choice + "#" + "0" * 64)
        with self.assertRaisesRegex(CollatorError, "paper changed"):
            checkrun.run(self.ws, self.draft, options={"draft_sha256": "0" * 64, "cite_editions": [choice]})
        (self.root / "two/0.txt").write_text("Changed text only.")
        corrupt, _ = self.check()
        self.assertEqual(next(authority.review(corrupt))["level"], "stop")
        body = "(a) Keep the green sample.\n(1) Measure three rings.\n(b)(1) Keep the red sample.\n(2) Mark its label.\n"
        (self.root / "two/0.txt").write_text(body)
        again, _ = self.check()
        self.assertEqual(list(authority.review(again)), previous)

    def test_subsection_hierarchy_and_paragraph_numbers(self):
        text = "(a)(1) First\n(A) One\n(i) Under A\n(2) Second\n(b)(1) New parent\n(3) Under b\n(Source: Example)"
        self.assertEqual(authority.pinpoint(text, "(a)(1)(A)(i)"), (3, 3))
        self.assertIsNone(authority.pinpoint(text, "(a)(1)(i)"))
        self.assertIsNone(authority.pinpoint(text, "(a)(3)"))
        self.assertIsNone(authority.pinpoint("(a) One. (b) Next.", "(a)"))
        both = "(Text of Section before amendment)\n(a) First.\n(Text of Section after amendment)\n(b) Second."
        self.assertIsNone(authority.pinpoint(both, ""))
        self.assertIsNone(authority.pinpoint(both, "(b)"))
        self.assertEqual(authority.pinpoint("¶ 1 One\ncontinued\n¶ 10 Ten\n¶ 11 More\n", "¶ 1"), (1, 2))
        self.assertIsNone(authority.pinpoint("¶ 10 Ten", "¶ 1"))

    def test_short_rule_in_old_report_keeps_historical_target(self):
        paper = "See Rule 98.3.1."
        original = self.root / "Rule 98.txt"
        original.write_text("Rule 98. A local historical copy.")
        sources.add_paths(self.ws, [original])
        # The earlier parser matched only the integer. Reproduce its saved report for the exact paper bytes.
        from unittest.mock import patch
        with patch("collator.citations.legal_citations", return_value=[(4, 11, "rule", "Rule 98")]):
            before, _ = self.check(paper)
        data_sources.select(self.ws, self.old, True)
        after, _ = self.check()
        self.assertEqual(before["map"]["items"], after["map"]["items"])
        reviewed, = authority.review(after)
        self.assertEqual(reviewed["citation"], "Rule 98.3.1")
        self.assertEqual(reviewed["level"], "check")
        self.assertFalse(reviewed["editions"][0]["selected"])
        chosen, _ = self.check(choice="Rule 98.3.1=" + self.old)
        self.assertTrue(next(authority.review(chosen))["editions"][0]["selected"])

    def test_separate_opinion_paragraphs_and_printed_pages(self):
        folder = self.root / "opinion"
        folder.mkdir()
        body = "¶ 1 Printed first.\n¶ 2 Between the two.\n¶ 3 The third printed passage.\n"
        text = {"path": "opinion.txt", "sha256": hashlib.sha256(body.encode()).hexdigest()}
        (folder / text["path"]).write_text(body)
        item = {"citation": "2099 IL 999999", "text": text, "original": text}
        bound = dict(item, citation="499 Ill. App. 3d 998", reporter_page_lines={"998": 1, "999": 2, "1000": 3})
        (folder / "manifest.json").write_text(json.dumps({"format": 1, "collection": "opinion", "edition": "sample", "items": [item, bound]}))
        data_sources.select(self.ws, data_sources.register(folder)["id"], True)
        report, _ = self.check("“The third printed passage.” See 2099 IL 999999, ¶¶ 1, 3.\n"
                               "“Between the two.” See 2099 IL 999999, ¶¶ 1, 3.\n"
                               "See 499 Ill. App. 3d 998, 998–99.\n")
        paragraphs, _, pages = authority.review(report)
        self.assertEqual(paragraphs["editions"][0]["line_label"], "1–1, 3–3")
        self.assertNotIn("Between", paragraphs["editions"][0]["passage"])
        self.assertEqual(pages["editions"][0]["line_label"], "1–2")
        quotes = {f["text"]: f for f in report["findings"] if f["check"] == "quote"}
        self.assertEqual(quotes["The third printed passage."]["level"], "ok")
        self.assertTrue(quotes["The third printed passage."]["evidence"].endswith("#l3-3"))
        self.assertEqual(quotes["Between the two."]["level"], "stop")
        report, _ = self.check("See 499 Ill. App. 3d 998, 998–99, 2099 IL 999999, ¶¶ 1, 3, 2099 IL 999999, ¶ 2.")
        pins = list(authority.review(report))
        self.assertEqual([r["editions"][0]["line_label"] for r in pins], ["1–2", "1–1, 3–3", "2–2"])
        report, _ = self.check(choice=pins[1]["citation"] + "=opinion@sample:1")
        self.assertEqual([r["editions"][0]["chosen"] for r in authority.review(report)], [False, True, False])
