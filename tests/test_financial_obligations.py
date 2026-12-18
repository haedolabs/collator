"""Exact obligation and claim calculations over invented equipment-cooperative rows."""
import copy
from decimal import localcontext
import json
from pathlib import Path
import runpy
import tempfile
import unittest

from collator import ROOT, financial_chronology, financial_obligations as obligations, package_tables, packages, records, workspace
from _helpers import TempCache


IDENTITY = {
    "obligation_terms": "term", "charges": "charge", "payment_allocations": "allocation",
    "credit_adjustments": "credit", "claims": "claim", "claim_amounts": "entry",
    "payments": "transaction_id",
}
COMPLETE = {name: True for name in (*obligations.DATASETS, "payments")}


def row(dataset, identity, values=None, *, origin=None, problems=()):
    fields = {IDENTITY[dataset]: identity, **dict(values or {})}
    marker = origin or (dataset + "#row:" + str(identity))
    return {
        "id": dataset + "/" + str(identity), "fields": fields,
        "table": dataset + "_table", "source": "source-" + dataset,
        "origin": marker, "source_sha256": "a" * 64,
        "revision": 3, "problems": list(problems),
    }


def term(identity="term-a", **extra):
    values = {
        "instrument": "instrument-1", "version": "1", "kind": "equipment lease",
        "payor": "North Workshop", "payee": "Tool Library", "start": "2090-01-01",
        "end": "2090-12-31", "amount": "999.00", "currency": "USD",
        "frequency": "monthly", "posture": "ordered", "note": "invented term",
    }
    values.update(extra)
    return row("obligation_terms", identity, values)


def charge(identity="charge-a", term_id="term-a", **extra):
    values = {
        "term": term_id, "period": "2090-01", "due": "2090-01-31",
        "amount": "100.00", "currency": "USD", "basis": "ordered", "note": "explicit charge",
    }
    values.update(extra)
    return row("charges", identity, values)


def application(identity, payment, charge_id, amount, **extra):
    values = {
        "payment": payment, "charge": charge_id, "amount": amount, "currency": "USD",
        "reviewer": "Reviewer A", "review": "reviewed", "note": "invented application",
    }
    values.update(extra)
    return row("payment_allocations", identity, values)


def credit(identity, term_id="term-a", **extra):
    values = {
        "term": term_id, "charge": "charge-a", "effective": "2090-02-01",
        "amount": "5.00", "currency": "USD", "posture": "ordered", "note": "signed adjustment",
    }
    values.update(extra)
    return row("credit_adjustments", identity, values)


def payment(identity, amount, **extra):
    values = {
        "transaction_id": identity, "date": "2090-02-01", "account": "Operating account",
        "currency": "USD", "amount": amount, "owner": "North Workshop",
        "kind": "expense", "description": "invented payment",
    }
    values.update(extra)
    return row("payments", identity, values)


def claim(identity="claim-a", **extra):
    values = {
        "kind": "reimbursement", "claimant": "North Workshop", "against": "Tool Library",
        "posture": "asserted", "date": "2090-03-01", "note": "invented claim",
    }
    values.update(extra)
    return row("claims", identity, values)


def claim_amount(identity, kind, amount, claim_id="claim-a", **extra):
    values = {
        "claim": claim_id, "amount_kind": kind, "amount": amount, "currency": "USD",
        "date": "2090-03-01", "basis": "recorded observation", "note": "invented amount",
    }
    values.update(extra)
    return row("claim_amounts", identity, values)


class FinancialObligationTests(unittest.TestCase):
    def calculate(self, *, terms=(), charges=(), applications=(), credits=(), claims=(), claim_amounts=(),
                  payments=None, coverage=COMPLETE):
        return obligations.calculate(
            obligation_terms=terms, charges=charges, payment_allocations=applications,
            credit_adjustments=credits, claims=claims, claim_amounts=claim_amounts,
            payments=payments, coverage=coverage,
        )

    def total(self, result, scope="obligations", **wanted):
        selected = [row for row in result["totals"][scope] if all(row.get(key) == value for key, value in wanted.items())]
        self.assertEqual(len(selected), 1, wanted)
        return selected[0]

    def payment(self, result, identity):
        return next(row for row in result["payments"] if row["payment"] == identity)

    def test_partial_many_to_many_applications_credits_and_provenance(self):
        terms = [term()]
        charges = [charge(), charge("charge-b", period="2090-02", due="2090-02-28", amount="50.00")]
        applications = [
            application("app-a", "payment-a", "charge-a", "30.00"),
            application("app-b", "payment-a", "charge-b", "30.00"),
            application("app-c", "payment-b", "charge-a", "40.00"),
            application("app-d", "payment-c", "charge-b", "10.00", review="pending"),
        ]
        credits = [
            credit("credit-ordered"),
            credit("credit-asserted", charge="", amount="7.00", posture="asserted"),
        ]
        payments = [payment("payment-a", "-80.00"), payment("payment-b", "-40.00"), payment("payment-c", "-10.00")]
        result = self.calculate(terms=terms, charges=charges, applications=applications, credits=credits, payments=payments)
        json.dumps(result, allow_nan=False)

        first = self.total(result, "charges", charge="charge-a")
        self.assertEqual((first["charged"], first["reviewed_paid"], first["difference"]), ("100.00", "70.00", "-30.00"))
        self.assertEqual((first["underpayment"], first["overpayment"], first["payment_state"]), ("30.00", "0", "underpayment"))
        second = self.total(result, "charges", charge="charge-b")
        self.assertEqual((second["charged"], second["reviewed_paid"], second["difference"]), ("50.00", "30.00", "-20.00"))
        pending = next(state for state in second["application_states"] if state["review"] == "pending")
        self.assertEqual(pending["amount"], "10.00")
        self.assertFalse(next(row for row in result["applications"] if row["allocation"] == "app-d")["counts_toward_reviewed_paid"])

        obligation = self.total(result, term="term-a", charge_basis="ordered")
        self.assertEqual((obligation["charged"], obligation["reviewed_paid"], obligation["difference"]), ("150.00", "100.00", "-50.00"))
        ordered_credit = next(state for state in obligation["credits"] if state["posture"] == "ordered")
        self.assertEqual(ordered_credit["amount"], "5.00")
        asserted_credit = self.total(result, term="term-a", charge_basis=None)
        self.assertEqual(asserted_credit["credits"][0]["amount"], "7.00")
        self.assertIsNone(asserted_credit["difference"])
        self.assertEqual(obligation["difference"], "-50.00", "credits never apply themselves")

        self.assertEqual(self.payment(result, "payment-a")["unallocated_amount"], "20.00")
        self.assertEqual(self.payment(result, "payment-b")["unallocated_amount"], "0")
        self.assertEqual(self.payment(result, "payment-c")["unallocated_amount"], "10.00")
        self.assertIsNone(self.payment(result, "payment-c")["reviewed_application"])
        self.assertEqual(len(result["totals"]["periods"]), 2, "term frequency and amount generate no periods or charges")

        charge_origin = result["charges"][0]["origin"]
        self.assertEqual(charge_origin["origin"], "charges#row:charge-a")
        self.assertEqual(charge_origin["source_sha256"], "a" * 64)
        self.assertEqual(charge_origin["revision"], 3)
        self.assertEqual(len(result["provenance"]["inputs"]), 12)
        self.assertTrue(all(total["origins"] for total in result["totals"]["charges"]))

        reversed_result = self.calculate(
            terms=list(reversed(terms)), charges=list(reversed(charges)),
            applications=list(reversed(applications)), credits=list(reversed(credits)),
            payments=list(reversed(payments)),
        )
        self.assertEqual(reversed_result, result)

    def test_exact_over_under_and_balanced_differences_ignore_decimal_context(self):
        huge = "9" * 40
        terms = [
            term("term-over"), term("term-under"), term("term-exact"),
        ]
        charges = [
            charge("charge-over", "term-over", amount="10.00"),
            charge("charge-under", "term-under", amount="10.00"),
            charge("charge-huge", "term-exact", amount=huge + ".01"),
            charge("charge-small", "term-exact", amount="0.02"),
        ]
        applications = [
            application("app-over", "payment-a", "charge-over", "12.01"),
            application("app-under", "payment-b", "charge-under", "9.99"),
            application("app-huge", "payment-c", "charge-huge", huge + ".00"),
            application("app-small", "payment-d", "charge-small", "0.03"),
        ]
        payments = [payment("payment-a", "-12.01"), payment("payment-b", "-9.99"),
                    payment("payment-c", "-" + huge + ".00"), payment("payment-d", "-0.03")]
        with localcontext() as context:
            context.prec = 5
            result = self.calculate(terms=terms, charges=charges, applications=applications, payments=payments)
        over = self.total(result, term="term-over")
        self.assertEqual((over["difference"], over["overpayment"], over["underpayment"]), ("2.01", "2.01", "0"))
        under = self.total(result, term="term-under")
        self.assertEqual((under["difference"], under["overpayment"], under["underpayment"]), ("-0.01", "0", "0.01"))
        exact = self.total(result, term="term-exact")
        self.assertEqual(exact["charged"], huge + ".03")
        self.assertEqual(exact["reviewed_paid"], huge + ".03")
        self.assertEqual((exact["difference"], exact["payment_state"]), ("0", "balanced"))
        self.assertEqual(len(result["totals"]["obligations"]), 3, "there is no cross-obligation balance")

    def test_missing_unknown_and_incomplete_coverage_never_become_zero_or_overpayment(self):
        terms = [term("term-a"), term("term-b"), term("term-c"), term("term-d")]
        charges = [
            charge("charge-a", "term-a", amount="10.00"),
            charge("charge-b", "term-b", amount="5.00"),
            charge("charge-c", "term-c", amount="not readable"),
        ]
        charges[2]["problems"] = ["Invalid decimal in amount."]
        apps = [application("app-a", "payment-a", "charge-a", "20.00")]
        incomplete = dict(COMPLETE)
        incomplete["payment_allocations"] = {"complete": False, "withheld": 1}
        payments = [payment("payment-a", "-20.00")]
        result = self.calculate(terms=terms, charges=charges, applications=apps, payments=payments, coverage=incomplete)
        partial = self.total(result, term="term-a")
        self.assertEqual(partial["difference"], "10.00")
        self.assertEqual((partial["overpayment"], partial["underpayment"]), (None, None))
        self.assertEqual((partial["coverage_complete"], partial["complete"], partial["payment_state"]),
                         (False, False, "coverage_incomplete"))
        no_applications = self.total(result, term="term-b")
        self.assertEqual((no_applications["reviewed_paid"], no_applications["known_reviewed_paid"]), (None, None))
        self.assertIsNone(no_applications["difference"])
        unreadable = self.total(result, term="term-c")
        self.assertEqual((unreadable["charged"], unreadable["known_charged"]), (None, None))
        no_charges = self.total(result, term="term-d")
        self.assertEqual((no_charges["charged"], no_charges["reviewed_paid"]), (None, None))

        unknown = self.calculate(terms=[terms[0]], charges=[charges[0]], applications=apps, payments=payments, coverage=None)
        unknown_total = self.total(unknown, term="term-a")
        self.assertEqual(unknown_total["difference"], "10.00")
        self.assertEqual((unknown_total["coverage_complete"], unknown_total["payment_state"]), (None, "coverage_unknown"))
        self.assertIsNone(unknown_total["overpayment"])

    def test_unreviewed_and_scenario_assumed_rows_stay_separate(self):
        charges = [
            charge(),
            charge("charge-assumed", amount="1000.00", basis="scenario-assumed", scenario="planning-case"),
        ]
        applications = [
            application("app-reviewed", "payment-a", "charge-a", "25.00"),
            application("app-pending", "payment-b", "charge-a", "50.00", review="pending"),
            application("app-assumed", "payment-c", "charge-a", "75.00", review="assumed", scenario="planning-case"),
            application("app-assumed-charge", "payment-a", "charge-assumed", "1000.00", review="reviewed"),
        ]
        credits = [
            credit("credit-ordered"),
            credit("credit-assumed", amount="100.00", posture="scenario-assumed", scenario="planning-case"),
        ]
        result = self.calculate(terms=[term()], charges=charges, applications=applications, credits=credits,
                                payments=[payment("payment-a", "-25.00")])
        actual = self.total(result, charge_basis="ordered", scenario_assumed=False)
        self.assertEqual(actual["reviewed_paid"], "25.00")
        states = {(state["review"], state["scenario_assumed"]): state["amount"] for state in actual["application_states"]}
        self.assertEqual(states, {("reviewed", False): "25.00", ("pending", False): "50.00", ("assumed", True): "75.00"})
        credit_states = {(state["posture"], state["scenario_assumed"]): state["amount"] for state in actual["credits"]}
        self.assertEqual(credit_states, {("ordered", False): "5.00", ("scenario-assumed", True): "100.00"})
        self.assertEqual(actual["difference"], "-75.00")
        assumed = self.total(result, charge_basis="scenario-assumed", scenario_assumed=True)
        self.assertEqual(assumed["charged"], "1000.00")
        self.assertIsNone(assumed["reviewed_paid"])
        self.assertEqual(assumed["application_states"][0]["amount"], "1000.00")
        self.assertEqual(self.payment(result, "payment-a")["reviewed_application"], "25.00")
        self.assertEqual(assumed["payment_state"], "scenario_assumed")

    def test_currencies_obligations_and_mismatches_never_net(self):
        terms = [
            term("term-usd-a"), term("term-usd-b"),
            term("term-eur", currency="EUR"), term("term-mismatch"),
        ]
        charges = [
            charge("charge-usd-a", "term-usd-a", amount="100.00"),
            charge("charge-usd-b", "term-usd-b", amount="10.00"),
            charge("charge-eur", "term-eur", amount="50.00", currency="EUR"),
            charge("charge-mismatch", "term-mismatch", amount="5.00"),
        ]
        applications = [
            application("app-usd-a", "payment-a", "charge-usd-a", "120.00"),
            application("app-usd-b", "payment-b", "charge-usd-b", "3.00"),
            application("app-eur", "payment-c", "charge-eur", "45.00", currency="EUR"),
            application("app-mismatch", "payment-d", "charge-mismatch", "6.00", currency="EUR"),
        ]
        payments = [payment("payment-a", "-120.00"), payment("payment-b", "-3.00"),
                    payment("payment-c", "-45.00", currency="EUR"), payment("payment-d", "-6.00", currency="EUR")]
        result = self.calculate(terms=terms, charges=charges, applications=applications, payments=payments)
        self.assertEqual(self.total(result, term="term-usd-a")["difference"], "20.00")
        self.assertEqual(self.total(result, term="term-usd-b")["difference"], "-7.00")
        self.assertEqual(self.total(result, term="term-eur", currency="EUR")["difference"], "-5.00")
        mismatch = self.total(result, term="term-mismatch")
        self.assertEqual((mismatch["reviewed_paid"], mismatch["known_reviewed_paid"], mismatch["difference"]), (None, None, None))
        self.assertTrue(mismatch["conflicted"])
        self.assertIn("currency_mismatch", {issue["code"] for issue in result["issues"]})
        self.assertEqual(len(result["totals"]["obligations"]), 4)
        self.assertFalse(any("net" in row for row in result["totals"]["obligations"]))

    def test_duplicate_conflicting_applications_and_unallocated_payments(self):
        charges = [charge("charge-a"), charge("charge-b"), charge("charge-c")]
        applications = [
            application("app-a", "payment-a", "charge-a", "60.00"),
            application("app-b", "payment-a", "charge-b", "60.00"),
            application("app-duplicate", "payment-b", "charge-c", "20.00", origin="duplicate#row:1"),
            application("app-duplicate", "payment-b", "charge-c", "25.00", origin="duplicate#row:2"),
        ]
        payments = [
            payment("payment-a", "-100.00"), payment("payment-b", "-20.00"), payment("payment-c", "-25.00"),
            payment("payment-d", "-5.00", origin="payment-d#row:1"),
            payment("payment-d", "-6.00", origin="payment-d#row:2"),
        ]
        result = self.calculate(terms=[term()], charges=charges, applications=applications, payments=payments)
        overallocated = self.payment(result, "payment-a")
        self.assertEqual(overallocated["reviewed_application"], "120.00")
        self.assertEqual((overallocated["allocation_difference"], overallocated["unallocated_amount"]), ("-20.00", "-20.00"))
        self.assertEqual(overallocated["state"], "overallocated")
        for charge_id in ("charge-a", "charge-b"):
            total = self.total(result, "charges", charge=charge_id)
            self.assertIsNone(total["reviewed_paid"])
            self.assertEqual(total["application_states"][0]["amount"], "60.00")
            self.assertIsNone(total["difference"])
            self.assertTrue(total["conflicted"])
        duplicate = self.total(result, "charges", charge="charge-c")
        self.assertEqual((duplicate["reviewed_paid"], duplicate["unknown_reviewed_application_count"]), (None, 2))
        duplicate_issue = next(issue for issue in result["issues"] if issue["code"] == "duplicate_identity")
        self.assertTrue(duplicate_issue["conflicting"])
        self.assertEqual(len(duplicate_issue["origins"]), 2)
        self.assertEqual(self.payment(result, "payment-c")["unallocated_amount"], "25.00")
        ambiguous = self.payment(result, "payment-d")
        self.assertTrue(ambiguous["ambiguous"])
        self.assertIsNone(ambiguous["unallocated_amount"])
        self.assertEqual(len(ambiguous["recorded_rows"]), 2)
        self.assertIn("ambiguous_payment", {issue["code"] for issue in result["issues"]})

    def test_claim_amount_kinds_remain_separate_and_outside_actual_differences(self):
        amounts = [
            claim_amount("entry-asserted", "asserted", "100.00"),
            claim_amount("entry-ordered", "ordered", "80.00"),
            claim_amount("entry-computed", "computed", "75.00"),
            claim_amount("entry-paid-a", "paid", "20.00"),
            claim_amount("entry-paid-b", "paid", "5.00"),
            claim_amount("entry-credited", "credited", "5.00"),
            claim_amount("entry-remaining", "remaining", "49.00"),
        ]
        result = self.calculate(
            terms=[term()], charges=[charge()],
            applications=[application("app-a", "payment-a", "charge-a", "80.00")],
            payments=[payment("payment-a", "-80.00")],
            claims=[claim()], claim_amounts=amounts,
        )
        totals = {row["amount_kind"]: row for row in result["totals"]["claims"]}
        self.assertEqual(set(totals), {"asserted", "ordered", "computed", "paid", "credited", "remaining"})
        self.assertEqual(totals["asserted"]["amount"], "100.00")
        self.assertEqual(totals["ordered"]["amount"], "80.00")
        self.assertEqual(totals["computed"]["amount"], "75.00")
        self.assertEqual(totals["paid"]["amount"], "25.00")
        self.assertEqual(totals["credited"]["amount"], "5.00")
        self.assertEqual(totals["remaining"]["amount"], "49.00", "remaining is observed, never recomputed")
        self.assertEqual(len(result["claims"][0]["amounts"]), 7)
        self.assertTrue(all(entry["origin"]["origin"] for entry in result["claims"][0]["amounts"]))
        self.assertEqual(self.total(result, term="term-a")["difference"], "-20.00")
        self.assertFalse(result["rules"]["claims_in_actual_net"])
        self.assertFalse(any("net" in row for row in result["totals"]["claims"]))
        json.dumps(result, allow_nan=False)

    def test_generic_query_rows_are_deterministic_and_inputs_are_not_mutated(self):
        terms = [term("term-generic", kind="shared equipment service", payor="Workshop Member", payee="Equipment Cooperative")]
        charges = [charge("charge-generic", "term-generic", amount="12.34")]
        applications = [application("app-generic", "payment-generic", "charge-generic", "12.34")]
        payments = [payment("payment-generic", "-12.34")]
        inputs = [terms, charges, applications, payments]
        before = copy.deepcopy(inputs)

        def query(rows):
            return {
                "rows": rows, "issues": [],
                "coverage": {"visible": len(rows), "withheld": 0, "selected": len(rows), "issues": 0},
            }

        queries = dict(terms=query(terms), charges=query(charges), applications=query(applications),
                       payments=query(payments), coverage=None)
        result = self.calculate(**queries)
        self.assertEqual(inputs, before)
        self.assertEqual(result["coverage"]["charges"]["state"], "complete")
        total = self.total(result, term="term-generic")
        self.assertEqual((total["charged"], total["reviewed_paid"], total["difference"]), ("12.34", "12.34", "0"))
        self.assertEqual(total["kind"], "shared equipment service")
        self.assertEqual(total["payor"], "Workshop Member")
        self.assertEqual(result["terms"][0]["origin"]["table"], "obligation_terms_table")
        self.assertFalse(result["issues"])
        self.assertEqual(result, self.calculate(**queries))

    def test_august_projection_uses_posting_and_claim_observation_dates(self):
        example = ROOT / "examples/divorce-case"
        fixture = json.loads((example / "finance_lifecycle.json").read_text(encoding="utf-8"))
        claim_entries = fixture["datasets"]["financial-chronology"]["claim_amounts"]
        for identity, day, amount in (("first", "2026-08-21", "1000"), ("second", "2026-08-29", "600")):
            claim_entries.append(claim_amount(identity, "remaining", amount, "claim-reimbursement", date=day)["fields"])
        build = runpy.run_path(str(example / "finance_check.py"))["build"]
        with tempfile.TemporaryDirectory() as directory, TempCache():
            ws = build(Path(directory), fixture)
            first, second, prior_claim, latest_claim = [
                financial_chronology.project(ws, {"as_of": day, "currency": "USD"})["obligations"]
                for day in ("2026-08-01", "2026-08-02", "2026-08-28", "2026-08-29")
            ]
        for result, paid, posted_days in ((first, "1500", ["2026-08-01"]),
                                          (second, "1700", ["2026-08-01", "2026-08-02"])):
            period = self.total(result, "periods", period="2026-08")
            expected_reviewed = None if period["unknown_reviewed_application_count"] else paid
            self.assertEqual((period["charged"], period["known_reviewed_paid"], period["reviewed_paid"]),
                             ("1500", paid, expected_reviewed))
            counted = [app for app in result["applications"] if app["period"] == "2026-08" and app["counts_toward_reviewed_paid"]]
            self.assertEqual(sorted(app["payment_date"] for app in counted), posted_days)
            self.assertTrue(all(app["payment_origin"] in period["origins"] for app in counted))
        self.assertNotIn("support-2026-08-additional", {row["payment"] for row in first["payments"]})
        self.assertIn(self.total(first, "periods", period="2026-08")["overpayment"], (None, "0"))
        august = self.total(second, "periods", period="2026-08")
        self.assertEqual((august["reviewed_paid"], august["complete"], august["overpayment"], august["payment_state"]),
                         ("1700", True, "200", "overpayment"))
        self.assertEqual(self.total(prior_claim, "claims", amount_kind="remaining")["amount"], "1000")
        self.assertEqual(self.total(latest_claim, "claims", amount_kind="remaining")["amount"], "600")

    def test_unverified_applications_preserve_review_without_implying_payment_or_arrears(self):
        apps = [application("good", "posted", "charge-a", "30.00"), application("other", "second", "charge-a", "70.00")]
        posted = payment("posted", "", credit="0.00", debit="30.00")
        for additional, verification in (
            ([], "unmatched"),
            ([payment("second", "-70.00", date="")], "unresolved"),
            ([payment("second", "-70.00", currency="EUR")], "currency_mismatch"),
            ([payment("second", None, credit="100.00", debit="0.00")], "unresolved"),
            ([payment("second", "-70.00", debit="71.00")], "unresolved"),
            ([payment("second", "-70.00", credit="unreadable")], "unresolved"),
            ([payment("second", "-69.99")], "overallocated"),
            ([payment("second", "-70"), payment("second", "-70", account="Other")], "ambiguous"),
        ):
            with self.subTest(verification=verification, additional=additional):
                result = self.calculate(terms=[term()], charges=[charge()], applications=apps, payments=[posted, *additional])
                other = next(app for app in result["applications"] if app["allocation"] == "other")
                self.assertTrue(other["reviewed"])
                self.assertEqual((other["payment_verification"], other["counts_toward_reviewed_paid"]), (verification, False))
                self.assertEqual(result["coverage"]["unresolved_rows"]["payment_allocations"], 1)
                for scope in ("charges", "periods", "obligations"):
                    total = self.total(result, scope)
                    self.assertIsNone(total["reviewed_paid"])
                    self.assertEqual((total["known_reviewed_paid"], total["unknown_reviewed_application_count"]), ("30.00", 1))
                    self.assertEqual(total["application_states"][0]["amount"], "100.00")
                    self.assertEqual((total["difference"], total["underpayment"], total["overpayment"], total["complete"]),
                                     (None, None, None, False))
        result = self.calculate(terms=[term()], charges=[charge()], applications=apps)
        total = self.total(result)
        self.assertEqual((total["reviewed_paid"], total["coverage_complete"], total["payment_state"]), (None, None, "unresolved"))
        self.assertFalse(any(app["counts_toward_reviewed_paid"] for app in result["applications"]))

    def test_negative_or_unlinked_applications_cannot_settle_a_payment(self):
        apps = [application("large", "one", "charge-a", "100.00"),
                application("negative", "one", "charge-a", "-20.00"),
                application("unlinked", "two", "unknown-charge", "50.00")]
        result = self.calculate(terms=[term()], charges=[charge()], applications=apps,
                                payments=[payment("one", "-80.00"), payment("two", "-50.00")])
        self.assertFalse(any(app["counts_toward_reviewed_paid"] for app in result["applications"]))
        self.assertEqual(self.payment(result, "one")["state"], "overallocated")
        self.assertIsNone(self.payment(result, "two")["unallocated_amount"])
        self.assertIsNone(self.total(result)["underpayment"])

    def test_payment_coverage_and_unresolved_charges_limit_arrears(self):
        apps = [application("good", "posted", "charge-a", "30.00")]
        payments = [payment("posted", "-30.00")]
        for payment_coverage, expected_state, expected_coverage in (
            (True, "underpayment", True),
            ({"complete": True, "withheld": 1}, "coverage_incomplete", False),
            ({"state": "unknown"}, "coverage_unknown", None),
        ):
            with self.subTest(coverage=payment_coverage):
                result = self.calculate(terms=[term()], charges=[charge()], applications=apps, payments=payments,
                                        coverage={**COMPLETE, "payments": payment_coverage})
                total = self.total(result)
                self.assertEqual((total["reviewed_paid"], total["coverage_complete"], total["payment_state"]),
                                 ("30.00", expected_coverage, expected_state))
                self.assertEqual(total["underpayment"], "70.00" if expected_coverage else None)
        result = self.calculate(terms=[term()], charges=[charge(), charge("other", period="2090-02")],
                                applications=apps, payments=payments)
        self.assertEqual(self.total(result, "periods", period="2090-01")["underpayment"], "70.00")
        self.assertIsNone(self.total(result, "periods", period="2090-02")["underpayment"])
        self.assertEqual((self.total(result)["reviewed_paid"], self.total(result)["difference"]), ("30.00", None))

    def test_remaining_selects_one_observation_and_retains_history_and_distinct_payments(self):
        entries = [
            claim_amount("old", "remaining", "1000.00", date="2090-08-21"),
            claim_amount("current", "remaining", "600.00", date="2090-08-29", basis="Closing statement"),
            claim_amount("eur", "remaining", "5.00", date="2090-08-30", currency="EUR"),
            claim_amount("scenario", "remaining", "75.00", date="2090-08-30", basis="scenario-assumed"),
            claim_amount("paid-a", "paid", "200.00"), claim_amount("paid-b", "paid", "200.00"),
            claim_amount("credit-a", "credited", "1.00"), claim_amount("credit-b", "credited", "2.50"),
        ]
        result = self.calculate(claims=[claim()], claim_amounts=entries)
        current = self.total(result, "claims", amount_kind="remaining", currency="USD", scenario_assumed=False)
        self.assertEqual((current["amount"], current["complete"], current["entries"], current["dates"], current["basis"]),
                         ("600.00", True, ["current"], ["2090-08-29"], ["Closing statement"]))
        self.assertEqual({origin["id"] for origin in current["origins"]}, {"claims/claim-a", "claim_amounts/current"})
        self.assertEqual(self.total(result, "claims", amount_kind="remaining", currency="EUR")["amount"], "5.00")
        self.assertEqual(self.total(result, "claims", amount_kind="remaining", scenario_assumed=True)["amount"], "75.00")
        self.assertEqual(self.total(result, "claims", amount_kind="paid")["amount"], "400.00")
        self.assertEqual(self.total(result, "claims", amount_kind="credited")["amount"], "3.50")
        self.assertEqual({entry["entry"] for entry in result["claims"][0]["amounts"]},
                         {entry["fields"]["entry"] for entry in entries})

    def test_tied_undated_or_unreadable_remaining_never_falls_back(self):
        old = claim_amount("old", "remaining", "1000.00", date="2090-08-21")
        newer = claim_amount("latest", "remaining", "600.00", date="2090-08-29")
        for date, amount, issue_code in (
            ("2090-08-29", "600.00", "tied_remaining"), ("2090-08-29", "500.00", "tied_remaining"),
            ("2090-02-30", "500.00", "undated_remaining"), (None, "500.00", "undated_remaining"),
            ("2090-08-30", None, "unknown_amount"),
        ):
            with self.subTest(date=date, amount=amount):
                entries = [old, newer, claim_amount("another", "remaining", amount, date=date)]
                result = self.calculate(claims=[claim()], claim_amounts=entries)
                total = self.total(result, "claims")
                self.assertEqual((total["amount"], total["known_amount"], total["complete"]), (None, None, False))
                self.assertIn(issue_code, {issue["code"] for issue in result["issues"]})
                self.assertEqual(len(result["claims"][0]["amounts"]), 3)
        partial = self.calculate(claims=[claim()], claim_amounts=[old, newer], coverage={**COMPLETE, "claim_amounts": False})
        total = self.total(partial, "claims")
        self.assertEqual((total["amount"], total["known_amount"], total["complete"]), (None, "600.00", False))

    def test_non_evidence_and_constant_rows_cannot_settle_obligations(self):
        for marker in ({"_non_evidence": True}, {"_constants": ("amount",)}):
            with self.subTest(payment_marker=marker):
                flagged_payment = {**payment("pay-1", "-100.00"), **marker}
                result = self.calculate(
                    terms=[term()], charges=[charge()],
                    applications=[application("app-1", "pay-1", "charge-a", "100.00")],
                    payments=[flagged_payment],
                )
                total = self.total(result)
                self.assertEqual((total["reviewed_paid"], total["known_reviewed_paid"], total["difference"],
                                  total["payment_state"], total["complete"]),
                                 (None, None, None, "unresolved", False))
                self.assertEqual(result["applications"][0]["payment_verification"], "unresolved")
                self.assertFalse(result["applications"][0]["counts_toward_reviewed_paid"])
                self.assertEqual(self.payment(result, "pay-1")["state"], "unresolved")
                self.assertIn("invalid_payment", {issue["code"] for issue in result["issues"]})

            with self.subTest(obligation_marker=marker):
                result = self.calculate(
                    terms=[{**term(), **marker}],
                    charges=[{**charge(), **marker}],
                    applications=[{**application("app-1", "pay-1", "charge-a", "100.00"), **marker}],
                    credits=[{**credit("cr-1"), **marker}],
                    claims=[{**claim(), **marker}],
                    claim_amounts=[{**claim_amount("ca-1", "asserted", "50.00"), **marker}],
                    payments=[payment("pay-1", "-100.00")],
                )
                for key in ("terms", "charges", "applications", "credits", "claims"):
                    self.assertFalse(result[key][0]["usable"])
                self.assertFalse(result["claims"][0]["amounts"][0]["usable"])
                total = self.total(result)
                self.assertEqual((total["charged"], total["reviewed_paid"], total["difference"], total["complete"]),
                                 (None, None, None, False))
                self.assertEqual(total["credits"], [])
                orphan_charge = self.total(result, "charges", charge="charge-a", term=None)
                self.assertIsNone(orphan_charge["credits"][0]["amount"])
                self.assertIsNone(orphan_charge["application_states"][0]["amount"])
                self.assertIsNone(self.total(result, "claims")["amount"])

                # A non-evidence or constant credit on a valid charge also yields an unknown credit total.
                credit_only = self.calculate(
                    terms=[term()], charges=[charge()], credits=[{**credit("cr-1"), **marker}],
                )
                self.assertFalse(credit_only["credits"][0]["usable"])
                self.assertIsNone(self.total(credit_only)["credits"][0]["amount"])

        # End-to-end chronology projection: an Accounting transaction fenced with notes cannot balance an obligation.
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "workspace", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")

            def take(package, dataset, rows):
                path = root / (dataset + ".json")
                path.write_text(json.dumps([{"id": f"R{i}", **entry} for i, entry in enumerate(rows, 1)]), encoding="utf-8")
                package_tables.import_table(ws, package, dataset, path, table=dataset + "_rows", why="invented note test")

            take("financial-chronology", "items", [
                {"item": "operating", "kind": "asset", "title": "Operating reserve", "owner": "North Workshop"},
            ])
            take("financial-chronology", "obligation_terms", [term()["fields"]])
            take("financial-chronology", "charges", [charge()["fields"]])
            take("financial-chronology", "payment_allocations", [
                application("app-1", "pay-note", "charge-a", "100.00")["fields"],
            ])
            take("accounting", "transactions", [payment("pay-note", "-100.00", account="operating")["fields"]])
            records.set_fences(ws, "transactions_rows/R1", ["notes"], why="invented non-evidence payment note")
            projected = financial_chronology.project(ws, {"as_of": "2090-02-15", "currency": "USD"})["obligations"]
            total = self.total(projected)
            self.assertEqual((total["charged"], total["reviewed_paid"], total["difference"],
                              total["payment_state"], total["complete"]),
                             ("100.00", None, None, "unresolved", False))
            self.assertIn("invalid_payment", {issue["code"] for issue in projected["issues"]})

    def test_empty_coverage_override_preserves_query_coverage_and_withheld_counts(self):
        def query(rows, *, withheld=0):
            return {
                "rows": rows, "issues": [],
                "coverage": {"visible": len(rows), "withheld": withheld, "selected": len(rows), "issues": 0},
            }

        kwargs = dict(
            terms=query([term()]),
            charges=query([charge()]),
            applications=query([application("app-a", "pay-a", "charge-a", "100.00")], withheld=2),
            payments=query([payment("pay-a", "-100.00")]),
        )
        baseline = self.calculate(**kwargs, coverage=None)
        for empty in ({}, {"datasets": {}}):
            with self.subTest(coverage=empty):
                actual = self.calculate(**kwargs, coverage=empty)
                self.assertEqual(actual, baseline)
                cov = actual["coverage"]["payment_allocations"]
                self.assertEqual((cov["withheld"], cov["complete"], cov["state"]), (2, False, "incomplete"))
                total = self.total(actual)
                self.assertEqual((total["coverage_complete"], total["payment_state"], total["complete"]),
                                 (False, "coverage_incomplete", False))
        # Non-empty global overrides still apply across datasets.
        global_override = self.calculate(**kwargs, coverage={"withheld": 1})
        self.assertEqual(global_override["coverage"]["charges"]["withheld"], 1)
        self.assertFalse(global_override["coverage"]["charges"]["complete"])

    def test_missing_currency_rejected_across_all_monetary_datasets(self):
        result = self.calculate(
            terms=[term(currency="")],
            charges=[
                charge("charge-a", amount="100.00", currency=""),
                charge("charge-b", amount="50.00", currency="   "),
            ],
            credits=[credit("credit-a", amount="25.00", currency="")],
            applications=[application("app-a", "pay-a", "charge-a", "100.00", currency="")],
            claims=[claim()],
            claim_amounts=[claim_amount("ca-a", "asserted", "10.00", currency="")],
            payments=[payment("pay-a", "-100.00", currency="")],
        )
        for key in ("terms", "charges", "credits", "applications"):
            for entry in result[key]:
                self.assertFalse(entry["usable"], (key, entry))
                self.assertEqual(entry["problems"], ["Missing currency."])
        self.assertFalse(result["claims"][0]["amounts"][0]["usable"])
        self.assertEqual(result["claims"][0]["amounts"][0]["problems"], ["Missing currency."])
        self.assertIn("Missing currency.", self.payment(result, "pay-a")["recorded_rows"][0]["problems"])
        self.assertEqual(self.payment(result, "pay-a")["state"], "unresolved")
        total = self.total(result)
        self.assertEqual((total["currency"], total["charged"], total["known_charged"],
                          total["reviewed_paid"], total["known_reviewed_paid"]),
                         (None, None, None, None, None))
        for row in result["totals"]["charges"]:
            self.assertIsNone(row["charged"])
            self.assertIsNone(row["known_charged"])
            self.assertIsNone(row["reviewed_paid"])
            self.assertTrue(all(state["amount"] is None for state in row["application_states"]))
            self.assertTrue(all(state["amount"] is None for state in row["credits"]))
        orphan = self.total(result, "charges", charge="charge-a", term=None)
        self.assertIsNone(orphan["application_states"][0]["amount"])
        self.assertIsNone(orphan["credits"][0]["amount"])
        self.assertIsNone(self.total(result, "claims")["amount"])

    def test_credits_and_claim_amounts_inherit_parent_scenario_flags(self):
        result = self.calculate(
            terms=[
                term("term-scen", posture="scenario-assumed", scenario="plan-x"),
                term("term-actual", posture="ordered"),
            ],
            charges=[
                charge("charge-under-term", "term-scen"),
                charge("charge-scen", "term-actual", basis="scenario-assumed", scenario="plan-y"),
            ],
            credits=[
                credit("cr-charge-term", "term-scen", charge="charge-under-term", posture="ordered"),
                credit("cr-term-only", "term-scen", charge="", posture="ordered"),
                credit("cr-under-charge", "term-actual", charge="charge-scen", posture="ordered"),
                credit("cr-own-scenario", "term-scen", charge="charge-under-term", posture="ordered", scenario="plan-child"),
            ],
            claims=[claim("claim-scen", posture="scenario-assumed", scenario="plan-x")],
            claim_amounts=[claim_amount("ca-1", "asserted", "50.00", claim_id="claim-scen")],
        )
        charges_by_id = {entry["charge"]: entry for entry in result["charges"]}
        self.assertEqual((charges_by_id["charge-under-term"]["scenario_assumed"],
                          charges_by_id["charge-under-term"]["scenario"]), (True, "plan-x"))
        credits_by_id = {entry["credit"]: entry for entry in result["credits"]}
        self.assertEqual((credits_by_id["cr-charge-term"]["scenario_assumed"], credits_by_id["cr-charge-term"]["scenario"]),
                         (True, "plan-x"))
        self.assertEqual((credits_by_id["cr-term-only"]["scenario_assumed"], credits_by_id["cr-term-only"]["scenario"]),
                         (True, "plan-x"))
        self.assertEqual((credits_by_id["cr-under-charge"]["scenario_assumed"], credits_by_id["cr-under-charge"]["scenario"]),
                         (True, "plan-y"))
        self.assertEqual((credits_by_id["cr-own-scenario"]["scenario_assumed"], credits_by_id["cr-own-scenario"]["scenario"]),
                         (True, "plan-child"))
        for scope in ("charges", "periods", "obligations"):
            for total in result["totals"][scope]:
                self.assertTrue(total["scenario_assumed"], (scope, total))
                for state in total["credits"]:
                    self.assertTrue(state["scenario_assumed"], (scope, state))
                    self.assertIsNotNone(state["scenario"], (scope, state))
        claim_entry = result["claims"][0]["amounts"][0]
        self.assertEqual((claim_entry["scenario_assumed"], claim_entry["scenario"]), (True, "plan-x"))
        claim_total = self.total(result, "claims")
        self.assertEqual((claim_total["scenario_assumed"], claim_total["scenario"]), (True, "plan-x"))

    def test_end_to_end_chronology_blocks_non_evidence_and_constant_obligations_and_external_payments(self):
        # (1) All 6 obligation datasets + external-account & other-currency transactions fenced ["notes"].
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "notes-ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")

            def take(package, dataset, rows, *, table=None, constants=None):
                table = table or dataset + "_rows"
                path = root / (table + ".json")
                path.write_text(json.dumps([{"id": f"R{i}", **entry} for i, entry in enumerate(rows, 1)]), encoding="utf-8")
                package_tables.import_table(
                    ws, package, dataset, path, table=table, constants=constants, why="invented obligation gate test",
                )

            take("financial-chronology", "items", [
                {"item": "house", "kind": "asset", "title": "House", "owner": "North Workshop"},
            ])
            take("financial-chronology", "obligation_terms", [term()["fields"]])
            take("financial-chronology", "charges", [charge()["fields"]])
            take("financial-chronology", "payment_allocations", [
                application("app-1", "pay-ext", "charge-a", "100.00")["fields"],
            ])
            take("financial-chronology", "credit_adjustments", [credit("cr-1")["fields"]])
            take("financial-chronology", "claims", [claim()["fields"]])
            take("financial-chronology", "claim_amounts", [claim_amount("ca-1", "asserted", "50.00")["fields"]])
            # Account "external_bank" is NOT registered in items; second payment is in EUR while request is USD.
            take("accounting", "transactions", [
                payment("pay-ext", "-100.00", account="external_bank")["fields"],
                payment("pay-eur", "-25.00", account="external_bank", currency="EUR")["fields"],
            ])
            for rid in (
                "obligation_terms_rows/R1", "charges_rows/R1", "payment_allocations_rows/R1",
                "credit_adjustments_rows/R1", "claims_rows/R1", "claim_amounts_rows/R1",
                "transactions_rows/R1", "transactions_rows/R2",
            ):
                records.set_fences(ws, rid, ["notes"], why="invented non-evidence note")

            projected = financial_chronology.project(ws, {"as_of": "2090-03-15", "currency": "USD"})["obligations"]
            for key in ("terms", "charges", "applications", "credits", "claims"):
                self.assertEqual([row["usable"] for row in projected[key]], [False], key)
            self.assertEqual([row["usable"] for row in projected["claims"][0]["amounts"]], [False])
            self.assertEqual(self.payment(projected, "pay-ext")["state"], "unresolved")
            self.assertEqual(self.payment(projected, "pay-eur")["state"], "unresolved")
            total = self.total(projected)
            self.assertEqual(
                (total["charged"], total["reviewed_paid"], total["difference"], total["payment_state"], total["complete"]),
                (None, None, None, "unresolved", False),
            )
            self.assertIsNone(self.total(projected, "claims")["amount"])

        # (2) Binding constants on all 6 obligation tables and external-account transactions cannot settle obligations.
        with tempfile.TemporaryDirectory() as directory, TempCache():
            root = Path(directory)
            ws = workspace.init(root / "const-ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/financial-chronology")

            def take_const(package, dataset, row_fields, consts):
                stripped = {k: v for k, v in row_fields.items() if k not in consts}
                path = root / (dataset + ".json")
                path.write_text(json.dumps([{"id": "R1", **stripped}]), encoding="utf-8")
                package_tables.import_table(
                    ws, package, dataset, path, table=dataset + "_rows", constants=consts,
                    why="invented constant obligation test",
                )

            take_const("financial-chronology", "items",
                       {"item": "house", "kind": "asset", "title": "House", "owner": "North Workshop"}, {})
            take_const("financial-chronology", "obligation_terms", term()["fields"], {"amount": "100.00"})
            take_const("financial-chronology", "charges", charge()["fields"], {"amount": "100.00"})
            take_const("financial-chronology", "payment_allocations",
                       application("app-1", "pay-ext", "charge-a", "100.00")["fields"], {"amount": "100.00"})
            take_const("financial-chronology", "credit_adjustments", credit("cr-1")["fields"], {"amount": "10.00"})
            take_const("financial-chronology", "claims", claim()["fields"], {"posture": "asserted"})
            take_const("financial-chronology", "claim_amounts",
                       claim_amount("ca-1", "asserted", "50.00")["fields"], {"amount": "50.00"})
            take_const("accounting", "transactions",
                       payment("pay-ext", "-100.00", account="external_bank")["fields"], {"amount": "-100.00"})

            projected = financial_chronology.project(ws, {"as_of": "2090-03-15", "currency": "USD"})["obligations"]
            for key in ("terms", "charges", "applications", "credits", "claims"):
                self.assertEqual([row["usable"] for row in projected[key]], [False], key)
            self.assertEqual([row["usable"] for row in projected["claims"][0]["amounts"]], [False])
            self.assertEqual(self.payment(projected, "pay-ext")["state"], "unresolved")
            total = self.total(projected)
            self.assertEqual(
                (total["charged"], total["reviewed_paid"], total["difference"], total["payment_state"], total["complete"]),
                (None, None, None, "unresolved", False),
            )
            self.assertIsNone(self.total(projected, "claims")["amount"])


if __name__ == "__main__":
    unittest.main()
