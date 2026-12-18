"""Fictional working records. Leads do not select dates or enter the packages."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, CollatorError, estate_anchor_leads as leads, estate_intake, package_tables
from collator import packages, records, sources, tables, workspace
from _helpers import TempCache


def checked(text, **fields):
    proof = [dict(locator="src-123456789abc#l1", check="found", anchor=text)]
    return leads.discover(dict(quote=text, **fields), proof, [])


class DiscoveryTests(unittest.TestCase):
    def test_event_specific_date_and_no_authority(self):
        for phrase, kind in (("We first met", "first_meeting"), ("They began dating", "dating"), ("They married", "marriage"),
                             ("The couple moved out", "separation"), ("Marital breakdown", "marital_breakdown"),
                             ("The divorce decree was entered", "decree"), ("Gift received", "gift"),
                             ("Inheritance received", "inheritance"), ("Premarital balance", "premarital"),
                             ("Funds were commingled", "commingling"), ("The fund appreciated", "appreciation"),
                             ("The shares were transferred", "transfer")):
            with self.subTest(phrase=phrase):
                lead, = checked(phrase + " on 2090-05-06.", as_of="2090-12-30")
                self.assertEqual((lead["kind"], lead["status"], lead["date"]), (kind, "candidate", "2090-05-06"))
                self.assertNotIn("posture", lead["fields"])
                self.assertNotIn("classification", lead["fields"])
                if kind not in leads.MILESTONES and kind != "transfer":
                    self.assertFalse(lead["fields"])

    def test_language_about_agreement_must_support_the_financial_cutoff(self):
        lead, = checked("They agreed to separate finances effective 6 May 2090.")
        self.assertEqual(lead["fields"], {"kind": "financial_separation", "date": "2090-05-06"})
        lead, = checked("Financial separation on 2090-05-06.")
        self.assertEqual(lead["status"], "needs_proof")
        self.assertFalse(lead["fields"])
        lead, = checked("They agreed to sell the house. Financial separation on 2090-05-06.")
        self.assertEqual(lead["status"], "needs_proof")
        lead, = checked("They agreed to sell the house and reported financial separation on 2090-05-06.")
        self.assertEqual(lead["status"], "needs_proof")
        lead, = checked("They physically separated on 2090-03-01.")
        self.assertEqual(lead["kind"], "separation")
        lead, = checked("They signed the financial separation agreement on 2090-05-06.")
        self.assertEqual(lead["status"], "needs_date")

    def test_cutoff_can_follow_the_date_with_an_express_agreement(self):
        words = ("2093-05-22 reply: Access ended on March 17, 2092 — the day the parties "
                 "separated their finances pursuant to agreement; a debit posted on 2092-03-14.")
        lead, = checked(words)
        self.assertEqual(lead["fields"], {"kind": "financial_separation", "date": "2092-03-17"})
        self.assertEqual(lead["dates"], ["2092-03-17"])
        lead, = leads.discover({"statement": words}, [], ["Original required"])
        self.assertEqual((lead["date"], lead["status"], lead["fields"]), ("2092-03-17", "needs_proof", {}))
        lead, = checked(words.replace("pursuant to agreement", "to try a new routine"))
        self.assertEqual(lead["status"], "needs_proof")
        lead, = checked(words.replace("— the day", "and later"))
        self.assertEqual(lead["status"], "needs_date")
        self.assertFalse(checked(words.replace("parties separated", "parties never separated")))

    def test_nonfinancial_transfer_threads_cannot_suggest_asset_movements(self):
        for text in ("2091-03-14 transfer thread about pickup", "Transfer of custody on 2091-03-14"):
            self.assertFalse(checked(text))
        lead, = checked("Bank transfer on 2091-03-14.")
        self.assertEqual(lead["fields"], {"date": "2091-03-14"})

    def test_education_terms_are_not_gift_receipts(self):
        for noun in ("programming", "IEP", "support", "and talented"):
            self.assertFalse(checked(f"Gifted {noun} started on 2093-04-05."))
        lead, = checked("Shares were gifted on 2093-04-05.")
        self.assertEqual(lead["status"], "candidate")

    def test_funding_month_is_a_clue_and_never_an_exact_receipt(self):
        lead, = checked("Inherited account funded in April 2093. Distribution on 2093-06-10.")
        self.assertEqual((lead["status"], lead["dates"], lead["fields"]), ("needs_date", [], {}))
        self.assertIn("2093-04", lead["reason"])
        self.assertNotIn("2093-06", lead["reason"])
        lead, = checked("Inherited IRA x1234 'funded in April 2093 from an estate.'")
        self.assertIn("2093-04", lead["reason"])
        lead, = checked("Inherited account balance on 2093-06-10. A school was funded in May 2093.")
        self.assertEqual(lead["status"], "needs_date")
        self.assertNotIn("Funding month", lead["reason"])

    def test_negation_intent_and_incidental_dates_are_not_events(self):
        for words in ("They never married", "They would have married", "A gift was proposed",
                      "The transfer was reversed", "No inheritance was received",
                      "They did not agree to separate finances", "A wedding venue was booked",
                      "A gift card was bought", "Draft transfer", "A transfer fee was posted"):
            with self.subTest(words=words):
                self.assertFalse(checked(words + " on 2090-05-06."))
        for words in ("The transfer was reported on 2090-05-06.", "They married in May.",
                      "They married on 2090-02-30.", "They married on 05/06/2090.",
                      "Received a gift. Statement dated 2090-05-06."):
            with self.subTest(words=words):
                lead, = checked(words, date="2090-05-06", as_of="2090-05-06")
                self.assertEqual((lead["date"], lead["status"]), ("", "needs_date"))
                self.assertFalse(lead["fields"])

    def test_date_claims_need_their_own_proof_and_distinct_meanings(self):
        lead, = checked("Aster confirmed the address.", key="date_of_marriage", value="2090-01-14")
        self.assertEqual((lead["date"], lead["status"]), ("2090-01-14", "needs_proof"))
        self.assertFalse(lead["fields"])
        lead, = checked("They never married.", statement="Wedding", value="2090-01-14")
        self.assertEqual((lead["date"], lead["status"]), ("", "disputed"))
        lead, = checked("They married on May 6, 2090 or May 7, 2090.")
        self.assertEqual((lead["date"], lead["status"]), ("", "conflicting_dates"))
        self.assertEqual(lead["dates"], ["2090-05-06", "2090-05-07"])
        result = checked("They married on May 6, 2090. They moved out on 2092-04-15.")
        self.assertEqual([(r["kind"], r["date"]) for r in result],
                         [("marriage", "2090-05-06"), ("separation", "2092-04-15")])

    def test_forecast_proposal_scenario_and_projection_rows_are_blocked(self):
        # value_basis/basis/kind/status/state planning qualifiers block candidate leads.
        for extra in ({"value_basis": "forecast"}, {"basis": "forecast"}, {"kind": "proposal"},
                      {"status": "scenario"}, {"state": "projection"}, {"status": "position"}):
            with self.subTest(extra=extra):
                self.assertEqual([], checked("The shares were transferred on 2090-05-06.", **extra))

    def test_whitespace_wrapped_verified_quote_is_located(self):
        # leading/trailing whitespace in quote cell still matches stripped found anchor.
        text = "The couple married on May 6, 2090."
        proof = [dict(locator="src-123456789abc#l1", check="found", anchor=text)]
        lead, = leads.discover({"quote": f"  {text}  "}, proof, [])
        self.assertEqual((lead["kind"], lead["status"], lead["date"]), ("marriage", "candidate", "2090-05-06"))

    def test_blank_and_placeholder_date_columns_emit_no_leads(self):
        # empty, whitespace, and null placeholders in date-labeled columns produce no needs_date leads.
        self.assertEqual([], leads.discover({"item": "Checking", "marriage_date": "", "transfer_date": "  "}, [], []))
        for placeholder in ("", "   ", "N/A", "n/a", "-", "--", "none", "null"):
            with self.subTest(placeholder=placeholder):
                self.assertEqual([], leads.discover({"item": "Checking", "marriage_date": placeholder}, [], []))
        lead, = leads.discover({"item": "Checking", "marriage_date": "May 2090"}, [], [])
        self.assertEqual((lead["kind"], lead["status"]), ("marriage", "needs_date"))


class IntakeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        self.ws = workspace.init(self.path / "work", "research-archive")
        for name in ("accounting", "financial-chronology"):
            packages.install(self.ws, ROOT / "packages" / name)
        text = self.path / "account.txt"
        self.quote = "The couple married on May 6, 2090."
        text.write_text(self.quote + "\n")
        self.sid = sources.add_paths(self.ws, [text]).added[0]["id"]

    def add(self, name, rows, **kwargs):
        path = self.path / (name + ".json")
        path.write_text(json.dumps(rows))
        tables.add_table(self.ws, path, name, why="Invented example", **kwargs)

    def test_review_and_preparation_leave_the_package_empty(self):
        self.add("events", [dict(id="W1", headline="Wedding", detail=self.quote, source_path=self.sid,
                                 locator="l1", quote=self.quote)])
        before = records.fingerprint(self.ws)
        response = estate_intake.review(self.ws, anchor="marriage")
        self.assertEqual(response["anchor_kinds"]["marriage"], "Marriage")
        row, = response["rows"]
        lead, = row["anchors"]
        self.assertEqual(lead["status"], "candidate")
        self.assertEqual(lead["raw_dates"], ["May 6, 2090"])
        draft = row["drafts"]["milestones"]
        self.assertEqual(draft, {"date": "2090-05-06", "kind": "marriage"})
        prepared = estate_intake.prepare(self.ws, row_id=row["id"], fingerprint=row["fingerprint"],
                                         dataset="milestones", fields=draft)
        self.assertEqual(prepared["anchors"], row["anchors"])
        self.assertIn("Missing posture.", prepared["missing"])
        for changes in ({"kind": "financial_separation"}, {"date": "2090-05-07"}):
            altered = dict(draft, milestone="W1", posture="agreed", **changes)
            mismatch = estate_intake.prepare(self.ws, row_id=row["id"], fingerprint=row["fingerprint"],
                                             dataset="milestones", fields=altered)
            self.assertTrue(mismatch["missing"])
            self.assertNotIn("package import", mismatch["handoff"])
        self.assertEqual(records.fingerprint(self.ws), before)
        self.assertFalse(package_tables.read_rows(self.ws, "financial-chronology", "milestones")["rows"])

    def test_competitors_before_query_and_withheld_before_comparison(self):
        self.add("alpha", [dict(id="A", key="wedding_date", value="2090-01-01", basis="summary")])
        self.add("beta", [dict(id="B", statement="Marriage date", value="2090-01-02", as_of="2090-02-03")])
        workspace.set_fence_policy(self.ws.root, "excluded", ["evidence"])
        self.ws = workspace.open_workspace(self.ws.root)
        self.add("gamma", [dict(id="C", headline="Wedding", detail="Married on 2090-01-03.")], fences=["excluded"])
        self.add("other", [dict(key="Colour", value="Blue", basis="sample")])
        result = estate_intake.review(self.ws, anchor="any", query="alpha")
        self.assertEqual(result["withheld"], 1)
        row, = result["rows"]
        lead, = row["anchors"]
        self.assertEqual((lead["status"], lead["date"]), ("conflicting_dates", ""))
        self.assertEqual(lead["dates"], ["2090-01-01", "2090-01-02"])
        self.assertFalse(row["drafts"]["milestones"])
        self.assertFalse(row["drafts"]["balances"])
        self.assertNotIn("2090-01-03", json.dumps(result))
        self.assertEqual(len(estate_intake.review(self.ws)["rows"]), 2)
        self.assertFalse(estate_intake.review(self.ws, anchor="gift")["rows"])
        with self.assertRaises(CollatorError):
            estate_intake.review(self.ws, anchor="unknown_kind")
        with patch.object(leads, "discover", wraps=leads.discover) as detect:
            page = estate_intake.review(self.ws, anchor="any", limit=1)
            self.assertTrue(page["more"])
            self.assertEqual(detect.call_count, 1)

    def test_first_meeting_is_searchable_without_supplying_a_dating_date(self):
        self.add("meetings", [
            dict(headline="First meeting", detail="We first met on 2090-05-06."),
            dict(headline="Hearing", detail="We met with the mediator on 2090-06-01."),
        ])
        row, = estate_intake.review(self.ws, anchor="dating")["rows"]
        lead, = row["anchors"]
        self.assertEqual((lead["kind"], lead["title"]), ("first_meeting", "First meeting"))
        self.assertEqual(lead["date"], "2090-05-06")
        self.assertNotIn("dating", row["drafts"]["milestones"].values())

    def test_forecast_transfer_row_is_blocked_in_review_and_prepare(self):
        # End to end: a planning/forecast row with verified quote never produces transfer draft or clean handoff.
        transfer_text = self.path / "transfer.txt"
        quote = "The shares were transferred on 2090-05-06."
        transfer_text.write_text(quote + "\n")
        tsid = sources.add_paths(self.ws, [transfer_text]).added[0]["id"]
        self.add("forecasts", [dict(id="F1", item="Fund", item_id="fund", kind="asset", value_basis="forecast",
                                    status="reviewed", transfer="T1", source_path=tsid, locator="l1", quote=quote)])
        row, = estate_intake.review(self.ws)["rows"]
        self.assertEqual(row["anchors"], [])
        self.assertEqual(row["drafts"]["transfers"], {})
        self.assertEqual(row["drafts"]["balances"], {})
        prepared = estate_intake.prepare(
            self.ws, row_id=row["id"], fingerprint=row["fingerprint"], dataset="transfers",
            fields=dict(transfer="T1", item="fund", component="whole", party="Robin",
                        date="2090-05-06", kind="retitling"),
        )
        self.assertTrue(prepared["missing"])
        self.assertNotIn("package import", prepared["handoff"])

    def test_whitespace_padded_verified_quote_passes_prepare_and_blank_date_columns_stay_quiet(self):
        # Whitespace around a quote and empty date placeholders, end to end through estate_intake.review() and prepare().
        self.add("padded", [dict(id="P1", headline="Wedding", detail="  " + self.quote + "  ",
                                 source_path=self.sid, locator="l1", quote="  " + self.quote + "  ")])
        row, = estate_intake.review(self.ws, anchor="marriage")["rows"]
        lead, = row["anchors"]
        self.assertEqual((lead["kind"], lead["status"], lead["date"]), ("marriage", "candidate", "2090-05-06"))
        prepared = estate_intake.prepare(
            self.ws, row_id=row["id"], fingerprint=row["fingerprint"], dataset="milestones",
            fields=dict(milestone="W1", kind="marriage", date="2090-05-06", posture="agreed"),
        )
        self.assertEqual(prepared["missing"], [])
        self.assertIn("package import financial-chronology milestones", prepared["handoff"])

        self.add("inventory_dates", [
            dict(id="R1", item="Checking", kind="asset", marriage_date=""),
            dict(id="R2", item="Savings", kind="asset", marriage_date=" "),
            dict(id="R3", item="Brokerage", kind="asset", marriage_date="N/A"),
        ])
        marriage_rows = estate_intake.review(self.ws, anchor="marriage")["rows"]
        self.assertEqual([r["id"] for r in marriage_rows], ["padded/P1"])
