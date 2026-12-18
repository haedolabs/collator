"""Reviewed check and deposit item matching over invented records."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from collator import (
    ROOT, activity_report, cli, item_matching, leads, owned, package_tables, packages, records, relations,
    sources, statement_ledger, workspace,
)
from _helpers import PROFILES, TempCache


PERSON = {key: value for key, value in os.environ.items()
          if key not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
ASSISTANT = {**PERSON, "COLLATOR_ASSISTANT": "1"}
PRIV_FENCE = {"court-matter": "privileged", "research-archive": "restricted"}


class Fixture:
    def __init__(self, base, profile, *, real_source=False):
        self.ws = workspace.init(base / "workspace", profile)
        for package in ("accounting", "statement-ledger", "check-images"):
            packages.install(self.ws, ROOT / "packages" / package)
        ledger = base / "ledger.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-02-10,Checking,USD,-100.00,CHECK 1001,Aster\n"
            "T2,2090-02-11,Checking,USD,-200.00,CHECK 1002,Aster\n"
            "T3,2090-02-20,Checking,USD,300.00,DEPOSIT 200,Aster\n"
            "T4,2090-02-25,Checking,USD,-50.00,CHECK 1003,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented item transactions",
        )
        self.source = "src-aaaaaaaaaaaa"
        if real_source:
            proof = base / "invented-check-proof.txt"
            proof.write_text("Invented reviewed item proof.\n", encoding="utf-8")
            self.source = sources.add_paths(self.ws, [proof]).added[0]["id"]
        items = base / "items.csv"
        items.write_text(
            "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
            f"I1,item-1,check,1001,02/09/2090,Invented Market,Aster,,100.00,USD,x1234,{self.source}#image/obs:1,reviewed\n"
            "I2,item-2,check,1002,02/01/2090,Invented School,Aster,,200.00,USD,x1234,src-bbbbbbbbbbbb#image/obs:1,reviewed\n"
            "D1,deposit-1,deposit,200,02/19/2090,Invented Market,Aster,first,100.50,USD,x1234,src-cccccccccccc#image/obs:1,reviewed\n"
            "D2,deposit-2,deposit,200,02/19/2090,Invented Shop,Aster,second,199.50,USD,x1234,src-dddddddddddd#image/obs:1,reviewed\n"
            "I3,item-3,check,1003,02/20/2090,Invented Office,Aster,,50.00,USD,x1234,src-eeeeeeeeeeee#image/obs:1,candidate\n"
            f"B1,bad-amount,check,1002,02/01/2090,Invented School,Aster,,201.00,USD,x1234,{self.source}#l1,reviewed\n"
            "L1,late-item,check,1001,01/20/2090,Invented Market,Aster,,100.00,USD,x1234,src-999999999999#image/obs:1,reviewed\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "items", items, table="invented_items", why="invented reviewed items",
        )

    @staticmethod
    def rid(identifier):
        return "invented_ledger/" + identifier

    @staticmethod
    def item_id(identifier):
        return "invented_items/" + identifier

    @staticmethod
    def request(**changes):
        request = {"since": "2090-02-01", "until": "2090-02-28"}
        request.update(changes)
        return request


class ItemMatchingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def fixture(self, profile, **changes):
        base = self.base / self._testMethodName / profile
        base.mkdir(parents=True)
        return Fixture(base, profile, **changes)

    @staticmethod
    def row(result, identifier):
        return next(row for row in result["rows"] if row["id"] == "invented_ledger/" + identifier)

    def test_check_and_deposit_leads_and_ledger_item_lists(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                counts = leads.propose(fx.ws, [item_matching.KIND])
                self.assertEqual(counts, {"item_transaction": 4})
                before = fx.ws.records_log.read_bytes()
                self.assertEqual(leads.propose(fx.ws, [item_matching.KIND]), counts)
                self.assertEqual(fx.ws.records_log.read_bytes(), before)
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual([item["item"] for item in self.row(result, "T1")["items"]], ["item-1"])
                self.assertEqual(self.row(result, "T1")["items"][0]["match"], "to_approve")
                self.assertEqual(self.row(result, "T1")["check_number"], "1001")
                self.assertEqual(self.row(result, "T3")["check_number"], "200")
                detail = self.row(result, "T1")["items"][0]
                self.assertEqual((detail["payee"], detail["payor"], detail["account_number"]),
                                 ("Invented Market", "Aster", "x1234"))
                self.assertIn("file_name", detail)
                self.assertIn("page", detail)
                self.assertEqual([item["item"] for item in self.row(result, "T2")["items"]], ["item-2"])
                self.assertEqual([item["item"] for item in self.row(result, "T3")["items"]], ["deposit-1", "deposit-2"])
                self.assertEqual(self.row(result, "T4")["items"], [])
                self.assertEqual([item["item"] for item in result["unlinked_items"]], ["bad-amount", "late-item"])
                lead = next(lid for lid, _, source, target, _ in leads._links(fx.ws, item_matching.KIND)
                            if source == fx.item_id("I1") and target == fx.rid("T1"))
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.judge(fx.ws, [(lead, "yes")], why="checked invented item against its transaction")
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(result, "T1")["items"][0]["match"], "confirmed")
                self.assertEqual(self.row(result, "T1")["items"][0]["source_place"],
                                 "src-aaaaaaaaaaaa#image/obs:1")

    def test_changed_or_removed_description_invalidates_confirmed_check_and_number(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                item_matching.run_number_rule(fx.ws)
                relations.relate(
                    fx.ws, item_matching.TYPE, fx.item_id("I1"), fx.rid("T1"),
                    why="confirm an initially valid invented check",
                )
                initial = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(initial, "T1")["items"][0]["match"], "confirmed")
                self.assertEqual(self.row(initial, "T1")["check_number"], "1001")
                owned.own(fx.ws, "invented_ledger", why="edit an invented transaction description")
                for description in ("NO NUMBER", "CHECK 9999"):
                    owned.write(
                        fx.ws, "invented_ledger", "set", "T1", {"description": description},
                        why="invalidate the logged description extraction",
                    )
                    changed = statement_ledger.ledger(fx.ws, fx.request())
                    row = self.row(changed, "T1")
                    self.assertIsNone(row["check_number"])
                    self.assertEqual(row["items"], [])
                    self.assertTrue(any("Invalid item link" in problem for problem in row["problems"]), row["problems"])
                owned.write(
                    fx.ws, "invented_ledger", "set", "T1", {"description": "CHECK 1001"},
                    why="restore the reviewed description",
                )
                restored = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(restored, "T1")["check_number"], "1001")
                self.assertEqual(self.row(restored, "T1")["items"][0]["match"], "confirmed")

    def test_checked_item_relationship_rejects_bad_candidates_and_accepts_exact_match(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                item_matching.run_number_rule(fx.ws)
                for item_id, transaction_id in (
                    ("I3", "T4"), ("B1", "T2"), ("L1", "T1"),
                ):
                    with self.subTest(item=item_id), self.assertRaises(relations.RelationError):
                        relations.relate(
                            fx.ws, item_matching.TYPE, fx.item_id(item_id), fx.rid(transaction_id), why="invalid invented item",
                        )
                rel = relations.relate(
                    fx.ws, item_matching.TYPE, fx.item_id("I2"), fx.rid("T2"), why="reviewed invented check match",
                )
                self.assertEqual(relations.get(fx.ws, rel["id"])["id"], rel["id"])
                result = statement_ledger.ledger(fx.ws, fx.request())
                self.assertEqual(self.row(result, "T2")["items"][0]["match"], "confirmed")

    def test_item_details_respect_closed_and_open_export_fences(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile, real_source=True)
                leads.propose(fx.ws, [item_matching.KIND])
                person = statement_ledger.ledger(fx.ws, fx.request())
                closed = statement_ledger.ledger(fx.ws, fx.request(for_export=True))
                self.assertEqual(closed["rows"], [])
                self.assertEqual(closed["unlinked_items"], [])
                workspace.set_fence_policy(fx.ws.root, "financial", ["local", "ai"])
                opened = statement_ledger.ledger(fx.ws, fx.request(for_export=True))
                self.assertEqual(self.row(opened, "T1")["items"], self.row(person, "T1")["items"])
                self.assertEqual(opened["unlinked_items"][0], person["unlinked_items"][0])
                self.assertIsNotNone(person["unlinked_items"][1]["source_place"])
                self.assertIsNone(opened["unlinked_items"][1]["source_place"])

                fence = next(label for label, rule in fx.ws.profile.fences.items()
                             if label != "financial" and {"local", "export"} <= set(rule["keeps_out"]))
                sources.set_fences(fx.ws, fx.source, add=[fence], why="invented check proof fence")
                workspace.set_fence_policy(fx.ws.root, "financial", ["ai"])
                for changes in ({"for_export": True}, {"boundary": "local"}):
                    result = activity_report.report(fx.ws, fx.request(**changes))
                    detail = next(section["rows"] for section in result["sections"] if section["id"] == "statements_detail")
                    matched = next(row["cells"]["items"][0] for row in detail if row["cells"]["id"] == fx.rid("T1"))
                    unlinked = next(item for item in result["unlinked_items"] if item["item"] == "bad-amount")
                    for item in (matched, unlinked):
                        for field in ("source_place", "file_name", "page"):
                            self.assertIsNone(item[field])
                    self.assertNotIn(fx.source, repr(result))

    def test_assistant_propose_reads_every_row_and_number_rule_refuses_without_wiping_items(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.propose(fx.ws, [item_matching.KIND])
                    lid = next(lid for lid, _, s, t, _ in leads._links(fx.ws, item_matching.KIND)
                               if s == fx.item_id("I1") and t == fx.rid("T1"))
                    leads.judge(fx.ws, [(lid, "yes")], why="person confirmed invented check")
                    numbers_before = item_matching.logged_numbers(fx.ws)
                    self.assertEqual(numbers_before[fx.rid("T1")], "1001")
                    leads.propose(fx.ws)
                log_before = fx.ws.records_log.read_bytes()
                out = io.StringIO()
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                        code = cli.main(["leads", "propose", "-w", str(fx.ws.root)])
                    self.assertEqual(code, 0, out.getvalue())
                    with self.assertRaises(item_matching.ItemError) as exc:
                        item_matching.run_number_rule(fx.ws)
                    self.assertEqual(exc.exception.code, "person_only")
                    with self.assertRaises(item_matching.ItemError) as fexc:
                        item_matching.find(fx.ws)
                    self.assertEqual(fexc.exception.code, "person_only")
                self.assertEqual(fx.ws.records_log.read_bytes(), log_before)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    self.assertEqual(item_matching.logged_numbers(fx.ws), numbers_before)
                    live = {(s, t, st) for _, _, s, t, st in leads._links(fx.ws, item_matching.KIND)}
                    self.assertIn((fx.item_id("I1"), fx.rid("T1"), "live"), live)

    def test_reused_deposit_number_across_months_and_stale_item_unrelate(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"dep-reuse-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                for pkg in ("accounting", "statement-ledger", "check-images"):
                    packages.install(ws, ROOT / "packages" / pkg)
                ledger_csv = base / "ledger.csv"
                ledger_csv.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-02-20,Checking,USD,300.00,DEPOSIT 200,Aster\n"
                    "T2,2090-04-20,Checking,USD,50.00,DEPOSIT 200,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger_csv, table="txns", why="txns")
                items_csv = base / "items.csv"
                items_csv.write_text(
                    "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                    "D1,dep-feb,deposit,200,02/19/2090,Market,Aster,feb,300.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "items", items_csv, table="items", why="items")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    item_matching.run_number_rule(ws)
                    rel_feb = relations.relate(ws, item_matching.TYPE, "items/D1", "txns/T1", why="feb deposit")
                    # Reusing deposit slip #200 in April must NOT invalidate February's confirmed deposit
                    owned.own(ws, "items", why="add later deposit")
                    owned.write(ws, "items", "add", "D2", {
                        "id": "D2", "item": "dep-apr", "type": "deposit", "number": "200", "date": "04/19/2090",
                        "payee": "Shop", "payor": "Aster", "memo": "apr", "amount": "50.00", "currency": "USD",
                        "account_number": "x1234", "source_place": "src-bbbbbbbbbbbb#l1", "status": "reviewed",
                    }, why="april deposit reusing slip 200")
                    feb_ledger = statement_ledger.ledger(ws, {"since": "2090-02-01", "until": "2090-02-28"})
                    t1 = next(r for r in feb_ledger["rows"] if r["id"] == "txns/T1")
                    self.assertEqual([i["item"] for i in t1["items"]], ["dep-feb"])
                    self.assertEqual(t1["problems"], [])
                    rel_apr = relations.relate(ws, item_matching.TYPE, "items/D2", "txns/T2", why="apr deposit")
                    self.assertEqual(relations.get(ws, rel_apr["id"])["id"], rel_apr["id"])
                    # Editing owned item D1 to break amount match must report problem on ledger (not crash) and allow unrelate
                    owned.write(ws, "items", "set", "D1", {"amount": "295.00"}, why="typo edit")
                    stale_ledger = statement_ledger.ledger(ws, {"since": "2090-02-01", "until": "2090-02-28"})
                    t1_stale = next(r for r in stale_ledger["rows"] if r["id"] == "txns/T1")
                    self.assertEqual(t1_stale["items"], [])
                    self.assertTrue(any("Invalid item link" in p for p in t1_stale["problems"]), t1_stale["problems"])
                    withdrawn = relations.unrelate(ws, rel_feb["id"], why="withdraw stale deposit link")
                    self.assertTrue(withdrawn["retired"])

    def test_export_deposit_fails_closed_when_sibling_withheld_and_counts_withheld(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.propose(fx.ws, [item_matching.KIND])
                    # Closed financial export reports full withheld count (all 7 items)
                    _, _, closed_withheld = item_matching.for_rows(
                        fx.ws, [], for_export=True, include_withheld=True,
                    )
                    self.assertEqual(closed_withheld, 7)
                    # Open financial for export, then fence only D2 (one half of deposit #200) from export & local
                    workspace.set_fence_policy(fx.ws.root, "financial", ["ai"])
                    records.set_fences(fx.ws, fx.item_id("D2"), [PRIV_FENCE[profile]], why="fence sibling deposit item")
                    # Person view still shows both deposit items on T3
                    person_ledger = statement_ledger.ledger(fx.ws, fx.request())
                    self.assertEqual([i["item"] for i in self.row(person_ledger, "T3")["items"]], ["deposit-1", "deposit-2"])
                    # Export and local boundary views must FAIL CLOSED on T3's deposit sum (do not leak partial D1)
                    for scope in ({"for_export": True}, {"boundary": "local"}):
                        bounded = statement_ledger.ledger(fx.ws, fx.request(**scope))
                        self.assertEqual(self.row(bounded, "T3")["items"], [])
                        self.assertNotIn("deposit-1", [i["item"] for i in bounded["unlinked_items"]])
                        self.assertEqual([i["item"] for i in self.row(bounded, "T1")["items"]], ["item-1"])
                        view = item_matching.view(fx.ws, bounded["rows"], **scope)
                        self.assertEqual(view["items"][fx.rid("T3")], [])
                        self.assertEqual(view["withheld"], 2)  # D2 fenced + D1 suppressed sibling

    def test_item_check_pair_hides_ai_fenced_and_rejects_retired_and_misfit(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = self.fixture(profile)
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    item_matching.run_number_rule(fx.ws)
                with mock.patch.dict(os.environ, ASSISTANT, clear=True):
                    errs = set()
                    for pair in (
                        (fx.item_id("I1"), fx.rid("T1")),      # valid match on financial-fenced rows
                        (fx.item_id("B1"), fx.rid("T2")),      # wrong amount on financial-fenced rows
                        (fx.item_id("NOPE"), fx.rid("T1")),    # nonexistent item
                        (fx.item_id("I1"), fx.rid("NOPE")),    # nonexistent transaction
                    ):
                        with self.assertRaises(relations.RelationError) as exc:
                            item_matching.check_pair(fx.ws, *pair)
                        errs.add(str(exc.exception))
                    self.assertEqual(len(errs), 1, f"item check_pair leaked fenced info: {errs}")
                # Retired owned item & misfit item must be rejected in person mode
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    owned.own(fx.ws, "invented_items", why="retire I1")
                    owned.write(fx.ws, "invented_items", "retire", "I1", why="retired check")
                    with self.assertRaises(relations.RelationError):
                        item_matching.check_pair(fx.ws, fx.item_id("I1"), fx.rid("T1"))
                    misfit_csv = fx.ws.root.parent / "misfit_items.csv"
                    misfit_csv.write_text(
                        "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                        "M1,misfit-chk,check,1001,02/09/2090,Market,Aster,,100.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed,EXTRA\n",
                        encoding="utf-8",
                    )
                    package_tables.import_table(
                        fx.ws, "statement-ledger", "items", misfit_csv, table="misfit_items", why="misfit item",
                    )
                    with self.assertRaises(relations.RelationError):
                        item_matching.check_pair(fx.ws, "misfit_items/M1", fx.rid("T1"))

    def test_keyword_kind_sign_positive_deposit_uniqueness_and_deduplication(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"ledger55-{profile}"
                base.mkdir()
                ws = workspace.init(base / "workspace", profile)
                for pkg in ("accounting", "statement-ledger", "check-images"):
                    packages.install(ws, ROOT / "packages" / pkg)
                ledger_csv = base / "ledger.csv"
                ledger_csv.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-02-10,Checking,USD,-100.00,CHECK 1001,Aster\n"
                    "T2,2090-02-10,Savings,USD,100.00,DEPOSIT 1001,Aster\n"
                    "T3,2090-02-10,Reserve,USD,-100.00,CHECK 1001,Aster\n"
                    "T4,2090-02-10,Checking,USD,100.00,CHECK 1001,Aster\n"
                    "T5,2090-02-20,Checking,USD,300.00,DEPOSIT 500,Aster\n"
                    "T6,2090-02-20,Checking,USD,-300.00,DEPOSIT 600,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger_csv, table="txns", why="txns")
                items_csv = base / "items.csv"
                items_csv.write_text(
                    "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                    "I1,chk-1001,check,1001,02/09/2090,Market,Aster,,100.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed\n"
                    "D1,dep-pos,deposit,500,02/19/2090,Market,Aster,,400.00,USD,x1234,src-bbbbbbbbbbbb#l1,reviewed\n"
                    "D2,dep-neg,deposit,500,02/19/2090,Market,Aster,,-100.00,USD,x1234,src-cccccccccccc#l1,reviewed\n"
                    "D3,dep-600,deposit,600,02/19/2090,Market,Aster,,300.00,USD,x1234,src-dddddddddddd#l1,reviewed\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "items", items_csv, table="items", why="items")
                with mock.patch.dict(os.environ, PERSON, clear=True):
                    leads.propose(ws, [item_matching.KIND])
                    proposed = {(s, t) for _, _, s, t, _ in leads._links(ws, item_matching.KIND)}
                    # I1 matches ONLY negative CHECK transactions T1 & T3, never DEPOSIT T2 or positive CHECK T4
                    # D1+D2 (negative component) and D3 on negative DEPOSIT T6 are rejected!
                    self.assertEqual(proposed, {("items/I1", "txns/T1"), ("items/I1", "txns/T3")})
                    with self.assertRaises(relations.RelationError):
                        relations.relate(ws, item_matching.TYPE, "items/I1", "txns/T2", why="wrong keyword/sign")
                    with self.assertRaises(relations.RelationError):
                        relations.relate(ws, item_matching.TYPE, "items/I1", "txns/T4", why="wrong sign")
                    with self.assertRaises(relations.RelationError):
                        relations.relate(ws, item_matching.TYPE, "items/D1", "txns/T5", why="negative deposit component")
                    with self.assertRaises(relations.RelationError):
                        relations.relate(ws, item_matching.TYPE, "items/D3", "txns/T6", why="negative deposit txn")

                    # Confirming I1 manually on T1 enforces 1-to-1 uniqueness AND deduplicates manual + rule links in ledger
                    relations.relate(ws, item_matching.TYPE, "items/I1", "txns/T1", why="confirmed check on T1")
                    with self.assertRaisesRegex(relations.RelationError, "unique"):
                        relations.relate(ws, item_matching.TYPE, "items/I1", "txns/T3", why="second txn for same check")
                    ledger = statement_ledger.ledger(ws, {"since": "2090-02-01", "until": "2090-02-28"})
                    t1_items = next(r for r in ledger["rows"] if r["id"] == "txns/T1")["items"]
                    t3_items = next(r for r in ledger["rows"] if r["id"] == "txns/T3")["items"]
                    self.assertEqual([(i["item"], i["match"]) for i in t1_items], [("chk-1001", "confirmed")])
                    self.assertEqual(t3_items, [])  # stale lead on T3 suppressed once I1 is confirmed on T1

                    # Confirming via leads.judge withdraws competing lead and blocks judging both yes
                    lid_t3 = next(lid for lid, _, s, t, _ in leads._links(ws, item_matching.KIND)
                                  if s == "items/I1" and t == "txns/T3")
                    with self.assertRaises(leads.LeadError):
                        leads.judge(ws, [(lid_t3, "yes")], why="I1 already confirmed manually on T1")


if __name__ == "__main__":
    unittest.main()
