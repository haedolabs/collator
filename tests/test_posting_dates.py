"""Separately recorded transaction and posting dates on invented Accounting rows."""
import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import ROOT, CollatorError, financial_estate, financial_series, owned, package_tables
from collator import packages, receipts, records, sources, workspace
from _helpers import PROFILES, TempCache


WEDDING, APART, DECREE, POSTED = "2090-06-07", "2090-07-12", "2090-12-31", "2091-01-05"
WINDOW = {"start": WEDDING, "end": POSTED, "currency": "USD"}
CHECKPOINTS = {**WINDOW, "before_since": "2090-06-05", "after_since": DECREE}
DAY_FIELDS = {"transaction_date", "transaction_date_column", "transaction_date_at"}


class PostingDateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def matter(self, profile="research-archive", version="0.3.0"):
        ws = workspace.init(self.root / (profile + "-" + version), profile)
        packages.install(ws, ROOT / "packages/accounting")
        for name in ("financial-chronology", "divorce-finance"):
            path = ROOT / "tests/finance-0.2.0" / (name + ".json") if version == "0.2.0" else ROOT / "packages" / name
            packages.install(ws, path)
        workspace.set_fence_policy(ws.root, "financial", [])
        return ws

    def ledger(self, ws, table, headers, rows, **options):
        path = self.root / (table + ".csv")
        with path.open("w", newline="", encoding="utf-8") as out:
            writer = csv.writer(out)
            writer.writerow(["id", *headers, "account", "currency", "kind", "amount", "transaction_id"])
            for key, days, kind, amount in rows:
                writer.writerow([key, *days, "Reserve", "USD", kind, amount, table + "-" + key])
        return package_tables.import_table(ws, "accounting", "transactions", path, table=table, why="Invented ledger", **options)

    def test_independent_days_across_wedding_and_decree(self):
        rows = [
            ("P1", ("2090-06-05", "2090-06-04"), "income", "610.01"),
            ("P2", (WEDDING, "2090-06-06"), "expense", "-12.02"),
            ("P3", (APART, "2090-07-11"), "income", "19.03"),
            ("P4", (POSTED, "2090-12-30"), "expense", "-4.04"),
            ("T", (POSTED, "2090-12-29"), "transfer", "100.00000000000000000001"),
            ("J", (DECREE, "2090-12-30"), "income", "0.00000000000000000001"),
        ]
        milestone_path = self.root / "milestones.json"
        milestone_path.write_text(json.dumps([
            {"id": key, "milestone": key, "kind": kind, "posture": posture, "date": day}
            for key, kind, posture, day in (("D", "dating", "agreed", "2089-01-01"), ("M", "marriage", "agreed", WEDDING),
                                            ("S", "financial_separation", "agreed", APART), ("J", "decree", "ordered", DECREE))
        ]))
        selected = {"milestones": ["D", "M", "S", "J"]}
        for profile in PROFILES:
            for version in ("0.2.0", "0.3.0"):
                with self.subTest(profile=profile, version=version):
                    ws = self.matter(profile, version)
                    binding = self.ledger(ws, "postings", ["date", "transaction_date"], rows)
                    package_tables.import_table(ws, "financial-chronology", "milestones", milestone_path,
                                                table="milestones", why="Invented dated phases")
                    head = ws.records_log.read_bytes()
                    series = financial_series.series(ws, {**WINDOW, "start": "2090-06-05", "interval": "range", "selected": selected})
                    self.assertEqual(series["accounting"], {"id": "accounting", "version": "1.1.0"})
                    self.assertEqual(series["marriage"]["package"]["version"], version)
                    point, = series["points"]
                    section = series["marriage"]
                    self.assertEqual([(p["id"], p["until"]) for p in section["phases"]],
                                     [("dating", WEDDING), ("marriage", APART), ("financial_separation", DECREE), ("post_decree", None)])
                    lanes = {lane["metric"]: lane["id"] for lane in section["lanes"]}
                    self.assertEqual([(p["interval"]["start"], p["values"][lanes["spending"]]["amount"],
                                       p["values"][lanes["spending"]]["observation_dates"]) for p in section["points"]],
                                     [("2090-06-05", None, []), (WEDDING, "12.02", [WEDDING]), (APART, None, []),
                                      (DECREE, "4.04", [POSTED])])
                    self.assertEqual([p["values"][lanes["income"]]["amount"] for p in section["points"]],
                                     ["610.01", None, "19.03", "0.00000000000000000001"])

                    request = {**CHECKPOINTS, "selected": selected}
                    estate = financial_estate.compare(ws, request)
                    digest = estate["provenance"]["input_sha256"]
                    exported = financial_estate.compare(ws, {**request, "for_export": True}, expected_input_sha256=digest)
                    self.assertEqual(estate["provenance"]["inputs"], exported["provenance"]["inputs"])
                    self.assertEqual(exported["provenance"]["input_sha256"], digest)
                    for postings, ids in ((point["flows"], ["P1", "P2", "P3", "J", "P4"]),
                                          (estate["flows"], ["P2", "P3", "J", "P4", "T"]),
                                          (estate["before_flow"]["flows"], ["P1", "P2"]), (estate["after_flow"]["flows"], ["J", "P4"])):
                        self.assertEqual([r["id"] for r in postings], ["postings/" + key for key in ids])
                        for row in postings:
                            index = next(i for i, spec in enumerate(rows) if "postings/" + spec[0] == row["id"])
                            _, (posting, transacted), _, amount = rows[index]
                            self.assertEqual((row["date"], row["transaction_date"], row["signed_amount"]), (posting, transacted, amount))
                            self.assertEqual(row["transaction_date_column"], "transaction_date")
                            self.assertEqual(row["transaction_date_at"], f"{binding['source']}#row:{index + 1}/col:transaction_date")
                            self.assertEqual(row["origin"]["id"], row["id"])
                    self.assertEqual(estate["after_flow"]["totals"]["spending"]["amount"], "4.04")
                    self.assertEqual(ws.records_log.read_bytes(), head)

    def test_bank_headers_and_saved_primary_mapping(self):
        ws = self.matter()
        headers = ["Transaction Date", "Post Date"]
        self.ledger(ws, "bank", headers, [("A", ("12/30/2090", "1/5/2091"), "expense", "-4.04")])
        self.ledger(ws, "selected", headers, [("B", ("12/30/2090", "1/5/2091"), "expense", "-1")],
                    mapping={"date": "Transaction Date"})
        self.ledger(ws, "custom", ["Book day", "Txn Date", "Posted Date"],
                    [("C", (POSTED, "2090-12-29", "2090-01-01"), "income", "2")], mapping={"date": "Book day"})
        self.ledger(ws, "role", ["date", "Transaction Date"], [("D", (POSTED, DECREE), "expense", "-1")],
                    mapping={"description": "Transaction Date"})
        self.ledger(ws, "spaced", ["Posting Date", "Transaction Date"], [("E", (POSTED, DECREE), "income", "3")])
        self.ledger(ws, "reserved", headers, [("F", (DECREE, POSTED), "income", "4")], mapping={"description": "Post Date"})
        before = ws.records_log.read_bytes()
        package_tables.import_table(ws, "accounting", "transactions", self.root / "selected.csv",
                                    table="selected", why="Retry the original intake")
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.assertNotIn("transaction_date", packages.capabilities(packages.get(ws, "accounting"))["datasets"]["transactions"]["fields"])
        series = financial_series.series(ws, {**WINDOW, "interval": "range"})
        rows = {row["id"]: row for row in series["points"][0]["flows"]}
        self.assertEqual((rows["bank/A"]["date"], rows["bank/A"]["transaction_date"]), (POSTED, "2090-12-30"))
        self.assertTrue(rows["bank/A"]["transaction_date_at"].endswith("/col:Transaction Date"))
        self.assertEqual(rows["selected/B"]["date"], "2090-12-30")
        self.assertFalse(DAY_FIELDS & rows["selected/B"].keys())
        self.assertEqual((rows["custom/C"]["date"], rows["custom/C"]["transaction_date_column"]), (POSTED, "Txn Date"))
        self.assertFalse(DAY_FIELDS & rows["role/D"].keys())
        self.assertEqual((rows["spaced/E"]["date"], rows["spaced/E"]["transaction_date"]), (POSTED, DECREE))
        self.assertEqual((rows["reserved/F"]["date"], rows["reserved/F"]["description"]), (DECREE, POSTED))
        self.assertFalse(DAY_FIELDS & rows["reserved/F"].keys())
        with self.assertRaisesRegex(CollatorError, "Ambiguous headers for 'date'"):
            self.ledger(ws, "conflict", ["Post Date", "Posting Date", "Trans Date"],
                        [("E", (WEDDING, POSTED, DECREE), "expense", "-3")])

    def test_ambiguous_invalid_or_missing_cells_never_replace_a_date(self):
        ws = self.matter()
        self.ledger(ws, "invalid", ["posted_date", "Trans. Date"], [
            ("blank", (POSTED, ""), "income", "1"), ("invalid", (POSTED, "02/30/2090"), "income", "2"),
            ("year", (POSTED, "12/30/90"), "income", "3"), ("same", (POSTED, POSTED), "income", "4"),
            ("undated", ("", DECREE), "income", "128"),
        ])
        self.ledger(ws, "two", ["date", "Transaction Date", "transaction_date"],
                    [("A", (POSTED, DECREE, ""), "income", "5")])
        self.ledger(ws, "duplicate", ["date", "transaction_date", "transaction_date"],
                    [("B", (POSTED, WEDDING, DECREE), "income", "6")])
        self.ledger(ws, "legacy", ["Transaction Date"], [("C", (POSTED,), "income", "7")])
        point, = financial_series.series(ws, {**WINDOW, "interval": "range"})["points"]
        self.assertEqual(point["totals"]["income"]["known_amount"], "28")
        self.assertIsNone(point["totals"]["income"]["amount"])
        self.assertFalse(point["totals"]["income"]["complete"])
        self.assertNotIn("invalid/undated", [row["id"] for row in point["flows"]])
        for row in point["flows"]:
            with self.subTest(row=row["id"]):
                self.assertEqual(row["date"], POSTED)
                if row["id"] == "invalid/same":
                    self.assertEqual(row["transaction_date"], POSTED)
                else:
                    self.assertFalse(DAY_FIELDS & row.keys())

    def test_owned_revision_changes_replay_without_claiming_an_original_cell(self):
        ws = self.matter()
        binding = self.ledger(ws, "ledger", ["date", "transaction_date"], [("A", (POSTED, DECREE), "expense", "-4.04")])
        owned.own(ws, "ledger", why="Maintain the invented ledger")
        request = {**CHECKPOINTS, "start": POSTED}
        initial = financial_estate.compare(ws, request)
        frozen = initial["provenance"]["input_sha256"]
        first, = initial["flows"]
        self.assertEqual(first["transaction_date_at"], binding["source"] + "#row:1/col:transaction_date")
        change = owned.write(ws, "ledger", "set", "A", {"transaction_date": "2090-12-30"}, why="Correct the transaction day")
        with self.assertRaises(financial_estate.EstateError) as stale:
            financial_estate.compare(ws, {**request, "for_export": True}, expected_input_sha256=frozen)
        self.assertEqual(stale.exception.code, "stale_comparison")
        result = financial_estate.compare(ws, {**request, "for_export": True})
        for postings in (result["flows"], result["before_flow"]["flows"], result["after_flow"]["flows"]):
            corrected, = postings
            self.assertEqual((corrected["date"], corrected["transaction_date"], corrected["signed_amount"]), (POSTED, "2090-12-30", "-4.04"))
            self.assertEqual(corrected["origin"]["revision"], change["seq"])
            self.assertEqual(corrected["origin"]["source_sha256"], first["origin"]["source_sha256"])
            self.assertNotEqual(corrected["origin"]["row_sha256"], first["origin"]["row_sha256"])
            self.assertNotIn("transaction_date_at", corrected)
        owned.write(ws, "ledger", "set", "A", {"transaction_date": ""}, why="Withdraw the undocumented day")
        owned.write(ws, "ledger", "add", "B", {"date": POSTED, "transaction_date": WEDDING, "currency": "USD", "account": "Reserve",
                                                "kind": "income", "amount": "2", "transaction_id": "later"}, why="Later ledger entry")
        cleared, added = financial_estate.compare(ws, request)["flows"]
        self.assertFalse(DAY_FIELDS & cleared.keys())
        self.assertEqual(added["transaction_date"], WEDDING)
        self.assertIsNone(added["origin"]["origin"])
        self.assertNotIn("transaction_date_at", added)
        owned.write(ws, "ledger", "retire", "B", why="Withdraw the later entry")
        self.assertEqual([row["id"] for row in financial_estate.compare(ws, request)["flows"]], ["ledger/A"])

    def test_fences_precede_secondary_day_disclosure(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.matter(profile)
                self.ledger(ws, "ledger", ["date", "transaction_date"], [
                    ("public", (POSTED, DECREE), "income", "1"), ("private", (POSTED, "2087-03-13"), "income", "2")])
                fence = "privileged" if profile == "court-matter" else "restricted"
                workspace.set_fence_policy(ws.root, fence, ["local", "ai", "export"])
                records.set_fences(ws, "ledger/private", [fence], why="Restricted fictional posting")
                request = {**WINDOW, "interval": "range"}
                self.assertEqual(len(financial_series.series(ws, request)["points"][0]["flows"]), 2)
                reads = [financial_series.series(ws, {**request, **opts}) for opts in
                         ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True})]
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    reads.append(financial_series.series(ws, request))
                exported = financial_estate.compare(ws, {**CHECKPOINTS, "start": POSTED, "for_export": True})
                for result in [*reads, exported]:
                    self.assertNotIn("2087-03-13", json.dumps(result))
                    self.assertNotIn("ledger/private", json.dumps(result))
                for postings in [*(result["points"][0]["flows"] for result in reads), exported["flows"],
                                 exported["before_flow"]["flows"], exported["after_flow"]["flows"]]:
                    row, = postings
                    self.assertEqual((row["id"], row["transaction_date"]), ("ledger/public", DECREE))

    def test_single_date_row_shape_and_input_fingerprints(self):
        ws = self.matter()
        path = self.root / "legacy.csv"
        path.write_bytes(b"id,date,account,currency,kind,amount,transaction_id\r\n"
                         b"L1,2091-01-05,Reserve,USD,expense,-4.04,ordinary\r\n")
        package_tables.import_table(ws, "accounting", "transactions", path, table="ledger", why="Invented single-date ledger")
        workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
        period = {"start": POSTED, "end": POSTED, "currency": "USD"}
        checkpoints = {**period, "before_since": POSTED, "after_since": POSTED}
        # The saved comparison includes the workspace identity and the timestamped log head.
        head = {"changes": 5, "last_line_sha256": "bc83edad4aac0e964723a0e445d95f98f611b642832f5be55414db1ec5ff610d"}
        # Frozen by financial-series 0.2.0 and marriage-narrative 0.1.0.
        frozen = "7805987bd4365ddcd643f872d26592b76f6ce0faa39cbd9dfd6725c0bfc3e0b7"
        with patch.object(workspace.Workspace, "id", "f61576e70a894179aff6a23d0ea33cd8"), patch.object(receipts, "log_head", return_value=head):
            series = financial_series.series(ws, {**period, "interval": "range"})
            estate = financial_estate.compare(ws, checkpoints)
            exported = financial_estate.compare(ws, {**checkpoints, "for_export": True}, expected_input_sha256=frozen)
            other = workspace.init(self.root / "one-cent", "research-archive")
            for name in ("accounting", "financial-chronology", "divorce-finance"):
                packages.install(other, ROOT / "packages" / name)
            workspace.set_fence_policy(other.root, "financial", ["local", "ai"])
            path.write_bytes(path.read_bytes().replace(b"-4.04", b"-4.05"))
            package_tables.import_table(other, "accounting", "transactions", path, table="ledger", why="One cent changed")
            with self.assertRaises(financial_estate.EstateError) as caught:
                financial_estate.compare(other, {**checkpoints, "for_export": True}, expected_input_sha256=frozen)
            self.assertEqual(caught.exception.code, "stale_comparison")
        flow, = series["points"][0]["flows"]
        self.assertEqual(flow.keys(), {"id", "transaction", "date", "kind", "owner", "account", "category", "signed_amount",
                                       "currency", "description", "origin"})
        native, = package_tables.read_rows(ws, "accounting", "transactions", for_evidence=True)["rows"]
        for rows in (estate["before_flow"]["flows"], estate["after_flow"]["flows"], estate["flows"]):
            posting, = rows
            self.assertEqual(posting.keys(), flow.keys() | {"state", "included_in_flow_totals", "payee"})
            self.assertEqual(posting["origin"]["row_sha256"], receipts.seal_digest(native))
        self.assertEqual(estate["provenance"]["input_sha256"],
                         "63b2f73394e6ddbf77b4ac891bbe0a03c5410d5e427a2b184a22106d78e335af")
        self.assertEqual(receipts.seal_digest({"series": series, "estate": estate}), "005fa78ae59cf052299a4e633d979d493fdde8818e357cc8250785520d2424e4")
        # The replay reproduces the earlier export whole, under the calculators that made it.
        self.assertEqual(exported["provenance"]["input_sha256"], frozen)
        self.assertEqual(exported["phase_calculator"], {"id": "marriage-narrative", "version": "0.1.0"})
        self.assertEqual(receipts.seal_digest(exported), "78d0ea13a726bffbbccb44f1c65006cfb6fbc1f3520b996c977aa03b690a303b")

    def test_archive_replays_the_four_frozen_comparisons(self):
        ws = self.matter("court-matter")
        workspace.set_fence_policy(ws.root, "financial", ["ai", "local"])
        for package, dataset, csv_text in (
            ("financial-chronology", "milestones",
             "id,milestone,kind,date,posture,title\n"
             "M,wedding,marriage,2090-06-07,agreed,Recorded wedding\n"
             "S,apart,financial_separation,2090-07-12,stipulated,Financial separation\n"
             "D,decree,decree,2090-12-31,ordered,Entered decree\n"),
            ("accounting", "transactions",
             "id,date,transaction_date,account,currency,amount,kind,owner,transaction_id\n"
             "P1,2090-06-05,2090-06-04,Checking,USD,610.01,income,Aster,income-1\n"
             "P2,2090-06-07,2090-06-06,Checking,USD,-12.02,expense,Aster,expense-2\n"
             "P3,2090-07-12,2090-07-11,Checking,USD,19.03,income,Aster,income-3\n"
             "P4,2091-01-05,2090-12-30,Checking,USD,-4.04,expense,Aster,expense-4\n"),
        ):
            path = self.root / (dataset + ".csv")
            path.write_text(csv_text, encoding="utf-8")
            package_tables.import_table(ws, package, dataset, path, table=dataset, why="Invented four-phase register")
        # The archived hashes include this invented workspace's identity and timestamped log head.
        head = {"changes": 8, "last_line_sha256": "5fc221d364cc804c73cdcb94d79bf122968d0741e4e57d086d7c5e8ccc93557d"}
        phases = [
            ("2090-06-05", "2090-06-06", [], "0450a84d1d18bcdf33d5af2c4a94278d561f7f2e44b63013c10c7ddb5008e188",
             "b8d813746f300cb33c0d11de7e8c15709997256d1471e7f197be35df8af1ac8d"),
            (WEDDING, "2090-07-11", ["wedding"], "873cbfc7ad00065463bbb0d19c62535a09dd963f2a6b82240e69829940eebf48",
             "69f6a6c33e9187667f22424d0cf86393b4d02e2b1265690756430268f07a85b5"),
            (APART, "2090-12-30", ["apart", "wedding"], "32505d1544d34bfec09c8c139fe8c030b48d587f7ce2d2a37a25f11a43a581c6",
             "e14708c20c0c89290c373af223edf8668e661da1d79524d40018968d0d6b1b37"),
            (DECREE, POSTED, ["apart", "decree", "wedding"], "fc6010f39b8c1596fcd6c860a2bde0fcb4ab29760d86a591aaed09da950b4169",
             "d241bbce92800fd20b31a0865e117261c722aa1d36eafe78eaa0fadd539346ca"),
        ]
        log = ws.records_log.read_bytes()
        with patch.object(workspace.Workspace, "id", "7c0e7495fca24c838f337e05a4c9fd45"), patch.object(receipts, "log_head", return_value=head):
            for start, end, milestones, frozen, comparison_sha in phases:
                with self.subTest(start=start):
                    request = dict(start=start, end=end, before_since=start, after_since=start, currency="USD",
                                   selected={"milestones": milestones}, for_export=True)
                    archived = financial_estate.compare_before_transaction_dates(ws, request, expected_input_sha256=frozen)
                    self.assertEqual(archived["provenance"]["input_sha256"], frozen)
                    self.assertEqual(receipts.seal_digest(archived), comparison_sha)
                    current = financial_estate.compare(ws, request)
                    self.assertIn("transaction_date", current["flows"][0])
                    for reader, wrong in ((financial_estate.compare, frozen),
                                          (financial_estate.compare_before_transaction_dates, current["provenance"]["input_sha256"])):
                        with self.assertRaises(financial_estate.EstateError) as caught:
                            reader(ws, request, expected_input_sha256=wrong)
                        self.assertEqual(caught.exception.code, "stale_comparison")
        self.assertEqual(ws.records_log.read_bytes(), log)

    def test_archive_requires_a_frozen_export_and_an_unambiguous_selection(self):
        ws = self.matter()
        request = {**CHECKPOINTS, "for_export": True}
        replay = financial_estate.compare_before_transaction_dates
        with self.assertRaises(TypeError):
            replay(ws, request)
        for digest in (None, "", "fc6010f39b", "z" * 64):
            with self.subTest(digest=digest), self.assertRaisesRegex(financial_estate.EstateError, "full input SHA-256"):
                replay(ws, request, expected_input_sha256=digest)
        with self.assertRaisesRegex(financial_estate.EstateError, "export request"):
            replay(ws, CHECKPOINTS, expected_input_sha256="0" * 64)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaisesRegex(financial_estate.EstateError, "person"):
            replay(ws, request, expected_input_sha256="0" * 64)
        for reader in (replay, financial_estate.compare):
            with self.assertRaisesRegex(financial_estate.EstateError, "supported fields"):
                reader(ws, {**request, "transaction_dates": False}, expected_input_sha256="0" * 64)

        path = self.root / "milestones.csv"
        path.write_text("id,milestone,kind,date,posture\nM1,wedding,marriage,2090-06-07,agreed\n"
                        "M2,wedding,marriage,2090-06-08,agreed\n", encoding="utf-8")
        package_tables.import_table(ws, "financial-chronology", "milestones", path, table="milestones", why="Competing recorded dates")
        frozen = financial_estate.compare(ws, request)["provenance"]["input_sha256"]
        with self.assertRaises(financial_estate.EstateError) as caught:
            replay(ws, {**request, "selected": {"milestones": ["wedding"]}}, expected_input_sha256=frozen)
        self.assertEqual(caught.exception.code, "invalid_milestone_selection")

    def test_archive_rechecks_current_handling_and_owned_revisions(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.matter(profile)
                self.ledger(ws, "ledger", ["date", "transaction_date"], [("A", (POSTED, ""), "expense", "-4.04")])
                owned.own(ws, "ledger", why="Maintain the invented ledger")
                request = {**CHECKPOINTS, "for_export": True}
                current = financial_estate.compare(ws, request)
                frozen = current["provenance"]["input_sha256"]
                replay = financial_estate.compare_before_transaction_dates
                self.assertEqual(replay(ws, request, expected_input_sha256=frozen), current)
                workspace.set_fence_policy(ws.root, "financial", ["export"])
                with self.assertRaisesRegex(financial_estate.EstateError, "inputs changed"):
                    replay(ws, request, expected_input_sha256=frozen)
                workspace.set_fence_policy(ws.root, "financial", [])
                if profile == "court-matter":
                    workspace.set_fence_audiences(ws.root, "financial", [], ["court"])
                    with self.assertRaisesRegex(financial_estate.EstateError, "Current handling"):
                        replay(ws, request, expected_input_sha256=frozen)
                    workspace.set_fence_audiences(ws.root, "financial", [], [])
                self.assertEqual(replay(ws, request, expected_input_sha256=frozen), current)
                owned.write(ws, "ledger", "set", "A", {"transaction_date": DECREE}, why="Record the separate transaction day")
                with self.assertRaisesRegex(financial_estate.EstateError, "inputs changed"):
                    replay(ws, request, expected_input_sha256=frozen)
                label = "privileged" if profile == "court-matter" else "restricted"
                workspace.set_fence_policy(ws.root, label, ["evidence"])
                records.set_fences(ws, "ledger/A", [label], why="Restrict the invented evidence")
                with self.assertRaises(financial_estate.EstateError) as caught:
                    replay(ws, request, expected_input_sha256=frozen)
                self.assertEqual(caught.exception.code, "ineligible_input")
                self.assertNotIn("ledger/A", str(caught.exception))

    def test_archive_checks_ambiguous_columns_and_the_registered_original(self):
        ws = self.matter()
        binding = self.ledger(ws, "ledger", ["date", "Trans Date", "transaction_date"],
                              [("A", (POSTED, WEDDING, DECREE), "expense", "-4.04")])
        request = {**CHECKPOINTS, "for_export": True}
        current = financial_estate.compare(ws, request)
        frozen = current["provenance"]["input_sha256"]
        replay = financial_estate.compare_before_transaction_dates
        self.assertFalse(DAY_FIELDS & current["flows"][0].keys())
        self.assertEqual(replay(ws, request, expected_input_sha256=frozen), current)
        path = self.root / "ledger.csv"
        path.write_bytes(path.read_bytes().replace(b"-4.04", b"-5.05"))
        sources.add_paths(ws, [path], supersede=True)
        with self.assertRaisesRegex(financial_estate.EstateError, "superseded"):
            replay(ws, request, expected_input_sha256=frozen)
        original = ws.sources_dir / binding["source"] / "original.csv"
        original.chmod(0o600)
        original.write_bytes(path.read_bytes())
        with self.assertRaisesRegex(CollatorError, "changed after registration"):
            replay(ws, request, expected_input_sha256=frozen)
