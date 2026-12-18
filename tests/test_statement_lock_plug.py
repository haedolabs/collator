"""Period locks and reviewed, non-evidence plugs over invented statements."""
import contextlib
import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from collator import (
    ROOT, cli, owned, package_reports, package_tables, packages, receipts, reconciliation, records, relations,
    source_documents, sources, statement_ledger, statement_register, tables, workspace,
)
from _helpers import PROFILES, TempCache


class Fixture:
    def __init__(self, base, profile):
        self.ws = workspace.init(base / profile, profile)
        packages.install(self.ws, ROOT / "packages/accounting")
        packages.install(self.ws, ROOT / "packages/statement-ledger")
        entities = base / f"entities-{profile}.csv"
        entities.write_text("entity,name,kind\naster,Aster Vale,person\n", encoding="utf-8")
        package_tables.import_table(
            self.ws, "statement-ledger", "entities", entities, table="lock_entities", why="invented lock entities",
        )
        accounts = base / f"accounts-{profile}.csv"
        accounts.write_text(
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
            "Checking,USD,Household checking,checking,1,aster,Invented Bank,x1234,,,\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "accounts", accounts, table="lock_accounts", why="invented lock accounts",
        )
        ledger = base / f"ledger-{profile}.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "A1,2090-04-15,Checking,USD,20.00,ENTRY A,Aster\n"
            "M1,2090-05-15,Checking,USD,20.00,ENTRY M,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented lock ledger",
        )
        owned.own(self.ws, "invented_ledger", why="review invented ledger rows")

        april = self.statement("2090-04-15", "20.00", "ENTRY A", "100.00", "150.00")
        may = self.statement("2090-05-15", "20.00", "ENTRY M", "200.00", "240.00")
        self.april_source = self.register(base / f"april-{profile}.txt", april)
        self.may_source = self.register(base / f"may-{profile}.txt", may)
        self.april_inventory = self.inventory(
            base / f"april-{profile}.json", "2090-04-01", "2090-04-30", self.april_source,
        )
        self.may_inventory = self.inventory(
            base / f"may-{profile}.json", "2090-05-01", "2090-05-31", self.may_source,
        )
        self.april_period = statement_register._period_id(
            "Checking", "USD", self.april_source, "2090-04-01", "2090-04-30",
        )
        self.may_period = statement_register._period_id(
            "Checking", "USD", self.may_source, "2090-05-01", "2090-05-31",
        )

        plugs = base / f"plugs-{profile}.csv"
        plugs.write_text(
            "id,plug,account_period,amount,currency,reason,reviewer\n"
            f"P1,P1,{self.april_period},30.00,USD,Unexplained April variance,Aster Reviewer\n"
            f"P2,P2,{self.may_period},5.00,USD,Partial May adjustment,Aster Reviewer\n",
            encoding="utf-8",
        )
        package_tables.import_table(
            self.ws, "statement-ledger", "plugs", plugs, table="invented_plugs", why="invented reviewed plugs",
        )
        self.head = receipts.log_head(self.ws)
        locks = base / f"locks-{profile}.csv"
        with locks.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["account_period", "locked_by", "locked_on", "record_head", "why"])
            writer.writerow([
                self.april_period, "Aster Reviewer", "04/30/2090", self.head_json(), "Reviewed invented April",
            ])
        package_tables.import_table(
            self.ws, "statement-ledger", "period_locks", locks, table="invented_locks", why="invented period lock",
        )

    def head_json(self):
        return json.dumps(self.head, sort_keys=True, separators=(",", ":"))

    def register(self, path, text):
        path.write_text(text, encoding="utf-8")
        return sources.add_paths(self.ws, [path]).added[0]["id"]

    @staticmethod
    def statement(day, amount, memo, opening, closing):
        return (
            f"Account: Checking\n{day} {amount} {memo}\n"
            f"Increases: {amount}\nDecreases: 0.00\nCount: 1\nOpening: {opening}\nClosing: {closing}\n"
        )

    def inventory(self, path, since, until, source):
        amount = r"(?P<value>[-.\d]+)"
        plan = {
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": since, "until": until,
            "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [{
                "source": source, "series": "checking", "since": since, "until": until,
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": "Checking", "currency": "USD"},
                "layout": {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                },
            }],
        }
        return self.register(path, json.dumps(plan))

    @staticmethod
    def request():
        return {"since": "2090-04-01", "until": "2090-05-31", "check": True}


class StatementLockPlugTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    @staticmethod
    def period(result, identifier):
        return next(period for period in result["periods"] if period["account_period"] == identifier)

    def test_lock_exact_plug_partial_plug_and_ledger_rows(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                before = fx.ws.records_log.read_bytes()
                result = statement_register.register(fx.ws, fx.request())
                april = self.period(result, fx.april_period)
                may = self.period(result, fx.may_period)
                self.assertEqual(april["lock"], {
                    "locked_by": "Aster Reviewer", "locked_on": "2090-04-30",
                    "record_head": fx.head, "why": "Reviewed invented April",
                })
                self.assertFalse(april["changed_since_lock"])
                self.assertIsNone(may["lock"])
                self.assertIsNone(may["changed_since_lock"])
                self.assertEqual(april["checks"]["sum"], {
                    "state": "passed_with_plug", "printed": "150.00", "computed": "120.00", "difference": "-30.00",
                    "plug": "30.00", "adjusted": "150.00", "difference_after_plug": "0.00",
                })
                self.assertEqual(may["checks"]["sum"], {
                    "state": "failed", "printed": "240.00", "computed": "220.00", "difference": "-20.00",
                    "plug": "5.00", "adjusted": "225.00", "difference_after_plug": "-15.00",
                })
                self.assertEqual(april["plug"]["amount"], "30.00")
                self.assertEqual(april["plug"]["plugs"][0]["reason"], "Unexplained April variance")
                april_cell = next(
                    cell for row in result["grid"]["rows"] if row["account"] == "Checking"
                    for cell in row["cells"] if cell["month"] == "2090-04"
                )
                self.assertEqual(april_cell["checks"], "passed")

                ledger = statement_ledger.ledger(fx.ws, {"since": "2090-04-01", "until": "2090-05-31"})
                plugs = [row for row in ledger["rows"] if row["match"] == "plug"]
                self.assertEqual(len(plugs), 2)
                self.assertEqual({row["id"] for row in plugs}, {"invented_plugs/P1", "invented_plugs/P2"})
                for row in plugs:
                    self.assertEqual(row["kind"], "plug")
                    self.assertEqual(row["statement_sign"], "1")
                    self.assertIsNone(row["place"])
                    self.assertIsNone(row["source"])
                    self.assertIsNone(row["file_name"])
                    self.assertIsNone(row["page"])
                    self.assertIsNone(row["sequence"])
                    self.assertEqual(row["amount"], row["statement_amount"])
                    self.assertEqual(row["description"], row["reason"])
                    self.assertEqual(row["reviewer"], "Aster Reviewer")
                self.assertEqual(ledger["coverage"], {
                    "visible": 4, "withheld": 0, "matched": 0, "unmatched": 2, "no_inventory": 0,
                })
                self.assertEqual(fx.ws.records_log.read_bytes(), before)

    def test_unrelated_change_does_not_mark_lock_but_an_input_row_change_does(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = Fixture(self.base, profile)
                unrelated = self.base / f"unrelated-{profile}.csv"
                unrelated.write_text("id,note\nU1,Unrelated invented note\n", encoding="utf-8")
                tables.add_table(fx.ws, unrelated, why="invented unrelated change")
                result = statement_register.register(fx.ws, fx.request())
                self.assertFalse(self.period(result, fx.april_period)["changed_since_lock"])
                owned.write(
                    fx.ws, "invented_ledger", "set", "A1", {"description": "CHANGED A"},
                    why="invented post-lock input change",
                )
                result = statement_register.register(fx.ws, fx.request())
                self.assertTrue(self.period(result, fx.april_period)["changed_since_lock"])

    def test_ledger_head_tracks_auxiliary_rereads_but_register_lock_scope_does_not_broaden(self):
        fx = Fixture(self.base, "research-archive")
        rows = {
            "items": (
                "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                "I1,item-1,check,1001,04/14/2090,Invented Market,Aster,,20.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed\n",
                "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status\n"
                "I1,item-1,check,1001,04/14/2090,Invented Market,Aster,,20.00,USD,x1234,src-aaaaaaaaaaaa#l1,reviewed\n",
            ),
            "category_taxonomy": ("main,sub\nFood,Groceries\n", "main,sub\nFood,Groceries\n"),
            "category_assignments": (
                "id,row,slot,main,sub,basis,run,reviewer\nC1,invented_ledger/A1,default,Food,Groceries,person,,Aster\n",
                "id,row,slot,main,sub,basis,run,reviewer\nC1,invented_ledger/A1,default,Food,Groceries,person,,Aster\n",
            ),
            "custom_field_definitions": ("slot,label\n1,Review slot\n", "slot,label\n1,Review slot\n"),
            "custom_field_values": ("slot,value\n1,alpha\n", "slot,value\n1,alpha\n"),
            "custom_values": (
                "id,row,slot,value,basis,run,reviewer\nV1,invented_ledger/A1,1,alpha,person,,Aster\n",
                "id,row,slot,value,basis,run,reviewer\nV1,invented_ledger/A1,1,alpha,person,,Aster\n",
            ),
            "stories": ("story,title,description,label\nreview,Review,Invented story,review\n",
                        "story,title,description,label\nreview,Review,Invented story,review\n"),
            "fx_rates": (
                "date,from,to,rate,kind,source_place\n04/15/2090,USD,EUR,0.5,official,src-bbbbbbbbbbbb#l1\n",
                "date,from,to,rate,kind,source_place\n04/15/2090,USD,EUR,0.5,official,src-bbbbbbbbbbbb#l1\n",
            ),
        }
        for name, (initial, _) in rows.items():
            path = self.base / f"aux-{name}.csv"
            path.write_text(initial, encoding="utf-8")
            package_tables.import_table(fx.ws, "statement-ledger", name, path, table="aux_" + name, why="auxiliary provenance")
        request = {"since": "2090-04-01", "until": "2090-05-31"}
        based_request = {**request, "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"}}
        register_head = statement_register.register(fx.ws, {**request, "check": True})["provenance"]["record_head"]
        plain = statement_ledger.ledger(fx.ws, request)
        based = statement_ledger.ledger(fx.ws, based_request)
        self.assertNotEqual(plain["provenance"]["record_head"], based["provenance"]["record_head"])
        provenance_ids = {row["id"] for row in based["provenance"]["sources"]}
        for name in rows:
            binding = package_tables._bindings(fx.ws, "statement-ledger", name)["aux_" + name]
            self.assertIn(binding["source"], provenance_ids, name)

        plain_head = plain["provenance"]["record_head"]
        based_head = based["provenance"]["record_head"]
        for name in ("items", "category_taxonomy", "category_assignments", "custom_field_definitions",
                     "custom_field_values", "custom_values", "stories"):
            with self.subTest(reread=name):
                binding = package_tables._bindings(fx.ws, "statement-ledger", name)["aux_" + name]
                sources.reread(fx.ws, [sources.load_meta(fx.ws, binding["source"])])
                next_plain = statement_ledger.ledger(fx.ws, request)["provenance"]["record_head"]
                next_based = statement_ledger.ledger(fx.ws, based_request)["provenance"]["record_head"]
                self.assertNotEqual(next_plain, plain_head)
                self.assertNotEqual(next_based, based_head)
                plain_head, based_head = next_plain, next_based
                current_register = statement_register.register(fx.ws, {**request, "check": True})
                self.assertEqual(current_register["provenance"]["record_head"], register_head)
                self.assertFalse(self.period(current_register, fx.april_period)["changed_since_lock"])

        binding = package_tables._bindings(fx.ws, "statement-ledger", "fx_rates")["aux_fx_rates"]
        sources.reread(fx.ws, [sources.load_meta(fx.ws, binding["source"])])
        self.assertEqual(statement_ledger.ledger(fx.ws, request)["provenance"]["record_head"], plain_head)
        self.assertNotEqual(statement_ledger.ledger(fx.ws, based_request)["provenance"]["record_head"], based_head)
        based_head = statement_ledger.ledger(fx.ws, based_request)["provenance"]["record_head"]

        unrelated = self.base / "unrelated-note.txt"
        unrelated.write_text("Unrelated invented note.\n", encoding="utf-8")
        sources.add_paths(fx.ws, [unrelated])
        self.assertEqual(statement_ledger.ledger(fx.ws, request)["provenance"]["record_head"], plain_head)
        self.assertEqual(statement_ledger.ledger(fx.ws, based_request)["provenance"]["record_head"], based_head)
        current_register = statement_register.register(fx.ws, {**request, "check": True})
        self.assertEqual(current_register["provenance"]["record_head"], register_head)
        self.assertFalse(self.period(current_register, fx.april_period)["changed_since_lock"])

    def test_a_lock_reads_the_same_whatever_dates_are_in_view(self):
        views = {"may": ("2090-05-01", "2090-05-31"), "both": ("2090-04-01", "2090-05-31"), "year": ("2090-01-01", "2090-12-31")}

        def changed(fx):
            return {name: self.period(statement_register.register(fx.ws, {"since": since, "until": until, "check": True}),
                                      fx.may_period)["changed_since_lock"] for name, (since, until) in views.items()}

        def lock_may(fx, head):
            path = self.base / f"may-lock-{fx.ws.root.parent.name}.csv"
            with path.open("w", encoding="utf-8", newline="") as handle:
                csv.writer(handle).writerows([
                    ["account_period", "locked_by", "locked_on", "record_head", "why"],
                    [fx.may_period, "Aster Reviewer", "05/31/2090", json.dumps(head, sort_keys=True), "Reviewed invented May"],
                ])
            package_tables.import_table(fx.ws, "statement-ledger", "period_locks", path, table="may_locks", why="lock May")

        for name, (since, until) in views.items():
            with self.subTest(locked_while_viewing=name):
                (self.base / name).mkdir()
                fx = Fixture(self.base / name, "research-archive")
                seen = statement_register.register(fx.ws, {"since": since, "until": until, "check": True})
                lock_may(fx, seen["provenance"]["record_head"])
                self.assertEqual(changed(fx), dict.fromkeys(views, False))
                note = self.base / f"unrelated-{name}.txt"
                note.write_text("An unrelated invented note.\n", encoding="utf-8")
                sources.add_paths(fx.ws, [note])
                self.assertEqual(changed(fx), dict.fromkeys(views, False), "an unrelated file")
                sources.reread(fx.ws, [sources.load_meta(fx.ws, fx.april_source)])
                self.assertEqual(changed(fx), dict.fromkeys(views, True), "May's opening must continue April's closing")

        # A lock made before 0.38.0 holds a fingerprint of every source that is no table, and stands until one changes.
        (self.base / "earlier").mkdir()
        fx = Fixture(self.base / "earlier", "research-archive")
        bound = {package_tables._bindings(fx.ws, package, dataset)[table]["source"] for package, dataset, table in (
            ("accounting", "transactions", "invented_ledger"), ("statement-ledger", "accounts", "lock_accounts"),
            ("statement-ledger", "entities", "lock_entities"), ("statement-ledger", "plugs", "invented_plugs"))}
        metas = [meta for meta in sources.list_sources(fx.ws) if not meta.get("table") or meta["id"] in bound]
        digest = receipts.seal_digest({"sources": sorted(metas, key=lambda meta: meta["id"])})
        lock_may(fx, {**receipts.log_head(fx.ws), "sources_sha256": digest})
        self.assertEqual(changed(fx), dict.fromkeys(views, False))
        sources.reread(fx.ws, [sources.load_meta(fx.ws, fx.may_source)])
        self.assertEqual(changed(fx), dict.fromkeys(views, True))

    def test_changed_since_lock_closes_all_reconciliation_blind_spots(self):
        """Edition, fence_policy, format package, publication/through fences, relate, reread, new inventory."""
        person_env = {k: v for k, v in os.environ.items()
                      if k not in ("CLAUDECODE", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}

        def lock_period(ws, base, tag, period_id, head):
            locks = base / f"locks-{tag}.csv"
            with locks.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["id", "account_period", "locked_by", "locked_on", "record_head", "why"])
                writer.writerow([
                    "L1", period_id, "Aster Reviewer", "04/30/2090",
                    json.dumps(head, sort_keys=True, separators=(",", ":")),
                    f"Locked {tag}",
                ])
            package_tables.import_table(
                ws, "statement-ledger", "period_locks", locks, table=f"locks_{tag}", why=f"lock {tag}",
            )

        def build_base(tag, *, with_format=False, with_pub=False, with_through=False, with_competing=False,
                       legacy_head=False):
            sub = self.base / tag
            sub.mkdir(parents=True, exist_ok=True)
            ws = workspace.init(sub / "ws", "research-archive")
            packages.install(ws, ROOT / "packages/accounting")
            packages.install(ws, ROOT / "packages/statement-ledger")
            fmt_ref = None
            amount = r"(?P<value>[-.\d]+)"
            layout = {
                "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                "ignore": [r"^Statement # .*", r"^Issuer: .*", r"^Issue date: .*"],
                "context": {"account": r"Account: (?P<value>.+)"},
                "controls": {
                    "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                    "count": "Count: " + amount, "opening": "Opening: " + amount,
                    "closing": "Closing: " + amount,
                },
            }
            if with_format:
                pkg_dir = sub / "invented-formats"
                pkg_dir.mkdir()
                (pkg_dir / "package.json").write_text(json.dumps({
                    "schema_version": 2, "id": "invented-formats", "version": "1.0.0",
                    "description": "Invented format package for lock test.",
                    "capabilities": {"document_formats": {
                        "checking_v1": {"status": "stable", "amount_sign": 1, "layout": layout},
                    }},
                }), encoding="utf-8")
                packages.install(ws, pkg_dir)
                fmt_ref = "invented-formats@1.0.0:checking_v1"

            accounts = sub / "accounts.csv"
            accounts.write_text(
                "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                "Checking,USD,Household checking,checking,1,,Invented Bank,x1234,,,\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="acct_tbl", why="accounts")

            ledger_path = sub / "ledger.csv"
            ledger_path.write_text(
                "id,date,account,currency,amount,description,owner\n"
                "A1,2090-04-15,Checking,USD,20.00,ENTRY A,Aster\n",
                encoding="utf-8",
            )
            package_tables.import_table(ws, "accounting", "transactions", ledger_path, table="txs", why="ledger")

            header = (
                "Statement # ST-2090-04\nIssuer: Invented Bank\nIssue date: 2090-04-30\n"
                if with_competing else ""
            )
            april_path = sub / "april.txt"
            april_path.write_text(
                header + Fixture.statement("2090-04-15", "20.00", "ENTRY A", "100.00", "120.00"),
                encoding="utf-8",
            )
            april_sid = sources.add_paths(ws, [april_path]).added[0]["id"]

            if with_competing:
                copy_dir = sub / "alt"
                copy_dir.mkdir()
                alt_path = copy_dir / "april.txt"
                alt_path.write_text(
                    header + Fixture.statement("2090-04-15", "25.00", "ENTRY A", "100.00", "125.00"),
                    encoding="utf-8",
                )
                sources.add_paths(ws, [alt_path])

            src_decl = {
                "source": april_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": "Checking", "currency": "USD"},
            }
            if fmt_ref:
                src_decl["format"] = fmt_ref
            else:
                src_decl["layout"] = layout
            plan = {
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"], "sources": [src_decl],
            }
            pub_sid = through_sid = None
            if with_pub:
                pub_path = sub / "pub.csv"
                pub_path.write_text("Month,Account,Currency,Net\n2090-04,Checking,USD,20.00\n", encoding="utf-8")
                pub_sid = sources.add_paths(ws, [pub_path]).added[0]["id"]
                plan["publication"] = {
                    "source": pub_sid, "month": "Month", "unit": "Currency",
                    "by": {"account": "Account"}, "net": "Net",
                }
            if with_through:
                mid_path = sub / "mid.csv"
                mid_path.write_text(
                    "date,account,currency,amount,description\n"
                    "2090-04-15,Checking,USD,20.00,ENTRY A\n",
                    encoding="utf-8",
                )
                through_sid = sources.add_paths(ws, [mid_path]).added[0]["id"]
                plan["through"] = {
                    "source": through_sid,
                    "map": {"date": "date", "account": "account", "currency": "currency",
                            "amount": "amount", "description": "description"},
                    "join": {"date": "date", "account": "account", "currency": "currency",
                             "amount": "amount", "description": "description"},
                }
            inv_path = sub / "april-inv.json"
            inv_path.write_text(json.dumps(plan), encoding="utf-8")
            inv_sid = sources.add_paths(ws, [inv_path]).added[0]["id"]
            period_id = statement_register._period_id("Checking", "USD", april_sid, "2090-04-01", "2090-04-30")
            req = {"since": "2090-04-01", "until": "2090-04-30", "check": True}
            before_reg = statement_register.register(ws, req)
            head = receipts.log_head(ws) if legacy_head else before_reg["provenance"]["record_head"]
            lock_period(ws, sub, tag, period_id, head)
            after_lock = statement_register.register(ws, req)
            self.assertFalse(self.period(after_lock, period_id)["changed_since_lock"], tag)
            return ws, sub, period_id, april_sid, inv_sid, pub_sid, through_sid

        # Unrelated table does NOT trip 3-key record_head lock
        ws, sub, pid, _, _, _, _ = build_base("unrelated_3key")
        unrelated = sub / "unrelated.csv"
        unrelated.write_text("id,note\nU1,Unrelated note\n", encoding="utf-8")
        tables.add_table(ws, unrelated, why="unrelated table")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertFalse(self.period(reg, pid)["changed_since_lock"])

        # (3a) document_edition confirmation flips changed_since_lock
        ws, sub, pid, april_sid, inv_sid, _, _ = build_base("edition", with_competing=True)
        q_report = package_reports.query(
            ws, "accounting", "transactions", "monthly", originals=inv_sid,
            since="2090-04-01", until="2090-04-30", provisional=True,
        )
        question = q_report["reconciliation"]["next_confirmation"]
        with mock.patch.dict(os.environ, person_env, clear=True):
            source_documents.confirm(
                ws, {"id": "accounting", "version": "1.1.0"}, "transactions", question, april_sid,
            )
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3b) fence_policy change flips changed_since_lock
        ws, sub, pid, _, _, _, _ = build_base("fence_policy")
        with mock.patch.dict(os.environ, person_env, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["fences", "financial", "--allow", "export", "--why", "allow export", "-w", str(ws.root)])
        self.assertEqual(code, 0)
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3c) removing a referenced third-party format package flips changed_since_lock
        ws, sub, pid, _, _, _, _ = build_base("format_pkg", with_format=True)
        packages.remove(ws, "invented-formats", why="remove format package")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3d) fencing publication source flips changed_since_lock
        ws, sub, pid, _, _, pub_sid, _ = build_base("pub_fence", with_pub=True)
        sources.set_fences(ws, pub_sid, add=["notes"], why="fence publication")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3d-ii) fencing through source flips changed_since_lock
        ws, sub, pid, _, _, _, through_sid = build_base("through_fence", with_through=True)
        sources.set_fences(ws, through_sid, add=["notes"], why="fence through")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3e) non-log sources.add_paths adding a March inventory flips changed_since_lock (both 3-key and 2-key heads)
        for legacy in (False, True):
            ws, sub, pid, april_sid, _, _, _ = build_base(
                f"add_inv_{'legacy' if legacy else 'snapshot'}", legacy_head=legacy,
            )
            mar_path = sub / "march.txt"
            mar_path.write_text(Fixture.statement("2090-03-15", "10.00", "ENTRY M", "989.00", "999.00"), encoding="utf-8")
            mar_sid = sources.add_paths(ws, [mar_path]).added[0]["id"]
            amount = r"(?P<value>[-.\d]+)"
            mar_inv = sub / "march-inv.json"
            mar_inv.write_text(json.dumps({
                "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "monthly", "since": "2090-03-01", "until": "2090-03-31",
                "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                "identify_by": ["description"],
                "sources": [{
                    "source": mar_sid, "series": "checking", "since": "2090-03-01", "until": "2090-03-31",
                    "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                    "set": {"account": "Checking", "currency": "USD"},
                    "layout": {
                        "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                        "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                        "controls": {
                            "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                            "count": "Count: " + amount, "opening": "Opening: " + amount,
                            "closing": "Closing: " + amount,
                        },
                    },
                }],
            }), encoding="utf-8")
            sources.add_paths(ws, [mar_inv])
            reg = statement_register.register(ws, {"since": "2090-03-01", "until": "2090-04-30", "check": True})
            self.assertTrue(self.period(reg, pid)["changed_since_lock"], f"legacy={legacy}")

        # (3e-ii) non-log sources.reread flips changed_since_lock
        ws, sub, pid, april_sid, _, _, _ = build_base("reread")
        sources.reread(ws, [sources.load_meta(ws, april_sid)])
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3f) relate / unrelate touching bound transaction table flips changed_since_lock
        ws, sub, pid, _, _, _, _ = build_base("relate")
        extra_path = sub / "extra.txt"
        extra_path.write_text("Restricted invented note\n", encoding="utf-8")
        extra_sid = sources.add_paths(ws, [extra_path], fences=["restricted"]).added[0]["id"]
        # Re-lock after extra_sid exists so only relate happens post-lock
        head2 = statement_register.register(
            ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True},
        )["provenance"]["record_head"]
        owned.own(ws, "locks_relate", why="own lock table")
        owned.write(
            ws, "locks_relate", "set", "L1",
            {"record_head": json.dumps(head2, sort_keys=True, separators=(",", ":"))},
            why="refresh lock head",
        )
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertFalse(self.period(reg, pid)["changed_since_lock"])
        rel = relations.relate(ws, "rests_on", "txs/A1", extra_sid, why="link restricted source")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # Refresh lock after relate, then test unrelate
        head3 = reg["provenance"]["record_head"]
        owned.write(
            ws, "locks_relate", "set", "L1",
            {"record_head": json.dumps(head3, sort_keys=True, separators=(",", ":"))},
            why="refresh lock after relate",
        )
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertFalse(self.period(reg, pid)["changed_since_lock"])
        relations.unrelate(ws, rel["id"], why="withdraw link")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

        # (3g) newly designated inventory (package_originals) flips changed_since_lock
        ws, sub, pid, _, inv_sid, _, _ = build_base("designate")
        with mock.patch.dict(os.environ, person_env, clear=True):
            reconciliation.use_inventory(ws, "accounting", "transactions", "monthly", inv_sid, why="designate")
        reg = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
        self.assertTrue(self.period(reg, pid)["changed_since_lock"])

    def test_withheld_plug_never_becomes_zero_or_flips_sum_check_to_passed_with_plug(self):
        """Withholding a plug row must keep failing sum checks failed with null plug totals."""
        for profile in PROFILES:
            with self.subTest(profile=profile):
                sub = self.base / f"withheld-plug-{profile}"
                sub.mkdir(parents=True)
                ws = workspace.init(sub / "ws", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])

                accounts = sub / "accounts.csv"
                accounts.write_text(
                    "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
                    "Checking,USD,Checking,checking,1,,Invented Bank,x1234,,,\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="wp_accounts", why="accounts")
                ledger = sub / "ledger.csv"
                ledger.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "A1,2090-04-15,Checking,USD,20.00,ENTRY A,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", ledger, table="wp_ledger", why="ledger")
                stmt_path = sub / "april.txt"
                stmt_path.write_text(Fixture.statement("2090-04-15", "20.00", "ENTRY A", "100.00", "150.00"), encoding="utf-8")
                april_sid = sources.add_paths(ws, [stmt_path]).added[0]["id"]
                amount = r"(?P<value>[-.\d]+)"
                inv_path = sub / "april.json"
                inv_path.write_text(json.dumps({
                    "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                    "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
                    "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
                    "identify_by": ["description"],
                    "sources": [{
                        "source": april_sid, "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
                        "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                        "set": {"account": "Checking", "currency": "USD"},
                        "layout": {
                            "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                            "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                            "controls": {
                                "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                                "count": "Count: " + amount, "opening": "Opening: " + amount,
                                "closing": "Closing: " + amount,
                            },
                        },
                    }],
                }), encoding="utf-8")
                sources.add_paths(ws, [inv_path])
                pid = statement_register._period_id("Checking", "USD", april_sid, "2090-04-01", "2090-04-30")

                plugs = sub / "plugs.csv"
                plugs.write_text(
                    "id,plug,account_period,amount,currency,reason,reviewer\n"
                    f"P1,P1,{pid},30.00,USD,Visible plug,Aster\n"
                    f"P2,P2,{pid},-5.00,USD,Hidden plug,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "plugs", plugs, table="wp_plugs", why="plugs")
                fence_label = "privileged" if profile == "court-matter" else "restricted"
                records.set_fences(ws, "wp_plugs/P2", [fence_label], why="fence second plug")

                person = statement_register.register(ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True})
                p_april = self.period(person, pid)
                self.assertEqual(p_april["checks"]["sum"]["state"], "failed")
                self.assertEqual(p_april["checks"]["sum"]["plug"], "25.00")
                self.assertEqual(p_april["checks"]["sum"]["adjusted"], "145.00")
                self.assertEqual(p_april["checks"]["sum"]["difference_after_plug"], "-5.00")

                exported = statement_register.register(
                    ws, {"since": "2090-04-01", "until": "2090-04-30", "check": True, "for_export": True},
                )
                e_april = self.period(exported, pid)
                self.assertGreaterEqual(exported["coverage"]["withheld"], 1)
                self.assertEqual(e_april["checks"]["sum"]["state"], "failed")
                self.assertIsNone(e_april["checks"]["sum"]["plug"])
                self.assertIsNone(e_april["checks"]["sum"]["adjusted"])
                self.assertIsNone(e_april["checks"]["sum"]["difference_after_plug"])
                self.assertIsNone(e_april["plug"]["amount"])
                april_cell = exported["grid"]["rows"][0]["cells"][0]
                self.assertEqual(april_cell["checks"], "failed")

    def test_plug_rows_preserve_currency_and_apply_statement_sign(self):
        """Wrong-currency plugs keep original currency with null amounts, and statement_sign=-1 flips Accounting sign."""
        sub = self.base / "card-plugs"
        sub.mkdir(parents=True)
        ws = workspace.init(sub / "ws", "research-archive")
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")

        accounts = sub / "accounts.csv"
        accounts.write_text(
            "account,currency,name,type,statement_sign,entity,institution,number,opened,closed,note\n"
            "Card,USD,Everyday card,credit_card,-1,,Invented Card,x9012,,,\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "statement-ledger", "accounts", accounts, table="cp_accounts", why="accounts")
        ledger = sub / "ledger.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "C1,2090-06-15,Card,USD,20.00,CARD A,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger, table="cp_ledger", why="ledger")
        stmt = (
            "Account: Card\n"
            "2090-06-15 -20.00 CARD A\n"
            "Increases: 0.00\nDecreases: 20.00\nCount: 1\nOpening: -100.00\nClosing: -125.00\n"
        )
        stmt_path = sub / "card.txt"
        stmt_path.write_text(stmt, encoding="utf-8")
        card_sid = sources.add_paths(ws, [stmt_path]).added[0]["id"]
        amount = r"(?P<value>[-.\d]+)"
        inv_path = sub / "card.json"
        inv_path.write_text(json.dumps({
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "monthly", "since": "2090-06-01", "until": "2090-06-30",
            "coverage": {"card": {"account": "Card", "currency": "USD"}},
            "identify_by": ["description"],
            "sources": [{
                "source": card_sid, "series": "card", "since": "2090-06-01", "until": "2090-06-30",
                "map": {"date": "Day", "amount": "Amount", "description": "Memo"},
                "set": {"account": "Card", "currency": "USD"}, "amount_sign": -1,
                "layout": {
                    "entry": r"(?P<Day>\d{4}-\d{2}-\d{2}) (?P<Amount>[-.\d]+) (?P<Memo>[A-Z]+ [A-Z])",
                    "ignore": [], "context": {"account": r"Account: (?P<value>.+)"},
                    "controls": {
                        "increases": "Increases: " + amount, "decreases": "Decreases: " + amount,
                        "count": "Count: " + amount, "opening": "Opening: " + amount,
                        "closing": "Closing: " + amount,
                    },
                },
            }],
        }), encoding="utf-8")
        sources.add_paths(ws, [inv_path])
        pid = statement_register._period_id("Card", "USD", card_sid, "2090-06-01", "2090-06-30")

        plugs = sub / "plugs.csv"
        plugs.write_text(
            "id,plug,account_period,amount,currency,reason,reviewer\n"
            f"P1,P1,{pid},-5.00,USD,Card fee variance,Aster\n"
            f"P2,P2,{pid},100.00,EUR,Wrong currency plug,Aster\n"
            f"P3,P3,{pid},0.00,USD,Zero adjustment,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "statement-ledger", "plugs", plugs, table="cp_plugs", why="plugs")

        result = statement_ledger.ledger(ws, {
            "since": "2090-06-01", "until": "2090-06-30",
            "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
        })
        by_id = {row["id"]: row for row in result["rows"]}

        c1 = by_id["cp_ledger/C1"]
        self.assertEqual((c1["amount"], c1["statement_amount"], c1["statement_sign"]), ("20.00", "-20.00", "-1"))

        p1 = by_id["cp_plugs/P1"]
        self.assertEqual(p1["currency"], "USD")
        self.assertEqual((p1["amount"], p1["statement_amount"], p1["statement_sign"]), ("5.00", "-5.00", "-1"))
        self.assertEqual(p1["base"]["state"], "same_currency")
        self.assertEqual(p1["base"]["calculated_amount"], "5.00")

        p2 = by_id["cp_plugs/P2"]
        self.assertEqual(p2["currency"], "EUR")
        self.assertIsNone(p2["amount"])
        self.assertIsNone(p2["statement_amount"])
        self.assertIsNone(p2["statement_sign"])
        self.assertEqual(p2["base"]["state"], "no_rate")
        self.assertIsNone(p2["base"]["calculated_amount"])
        self.assertTrue(any("currency" in msg.lower() for msg in p2["problems"]))

        p3 = by_id["cp_plugs/P3"]
        self.assertEqual((p3["amount"], p3["statement_amount"], p3["statement_sign"]), ("0.00", "0.00", "-1"))


if __name__ == "__main__":
    unittest.main()
