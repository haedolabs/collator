"""Receipts: sealing, verifying, runs, drafts, and outside timestamps, under both profiles.

The outside timestamps here come from a made-up authority built on this computer, so no test sends
anything out.
"""
import contextlib
import hashlib
import io
import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from collator import receipts as RC
from collator import sources as S
from collator import timestamp as TS
from collator import workspace as W
from collator.cli import main
from collator.cli_receipts import _stamp

from _helpers import PROFILES, TempCache, make_test_tsa


def quiet(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(argv)
    return code, out.getvalue()


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.records = self.base / "case-17"
        self.records.mkdir()
        (self.records / "notes-1985-05-12.txt").write_text("The child said he lived near the river.\n", encoding="utf-8")
        (self.records / "interview.m4a").write_bytes(b"made-up audio bytes")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def latest(self, ws):
        return RC.list_receipts(ws)[-1]

    def test_seal_and_verify(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                code, out = quiet(["seal", str(self.records), "--add", "--title", "Records before identification", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                receipt, folder = self.latest(ws)
                self.assertEqual(receipt["kind"], "seal")
                self.assertEqual({f["role"] for f in receipt["files"]}, {"source"})
                self.assertEqual(len(receipt["files"]), 2)
                self.assertEqual(folder.name, "rct-" + receipt["seal"]["digest"][:12])
                raw = (folder / "receipt.json").read_text()
                self.assertNotIn(str(self.base), raw, "a receipt holds no absolute path")
                self.assertNotIn(str(Path.home()), raw)
                code, out = quiet(["verify", folder.name, "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                self.assertIn("2 unchanged", out)
                # the seal by hand, as receipt.md says
                body = {k: v for k, v in receipt.items() if k not in ("seal", "timestamp")}
                by_hand = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
                self.assertEqual(by_hand, receipt["seal"]["digest"])
                # a changed receipt shows
                tampered = json.loads(raw)
                tampered["title"] = "Something else"
                (folder / "receipt.json").write_text(json.dumps(tampered), encoding="utf-8")
                code, out = quiet(["verify", folder.name, "-w", str(ws.root)])
                self.assertEqual(code, 1)
                self.assertIn("changed after it was sealed", out)

    def test_seal_outside_a_workspace(self):
        out_dir = self.base / "receipts-out"
        code, out = quiet(["seal", str(self.records), "--title", "Loose files", "--out", str(out_dir)])
        self.assertEqual(code, 0, out)
        folder = next(out_dir.glob("rct-*"))
        receipt = json.loads((folder / "receipt.json").read_text())
        self.assertEqual(sorted(f["path"] for f in receipt["files"]), ["case-17/interview.m4a", "case-17/notes-1985-05-12.txt"])
        code, out = quiet(["verify", str(folder), "--in", str(self.base)])
        self.assertEqual(code, 0, out)
        (self.records / "interview.m4a").write_bytes(b"different bytes")
        code, out = quiet(["verify", str(folder), "--in", str(self.base)])
        self.assertEqual(code, 1)
        self.assertIn("changed", out)

    def test_run_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"run-{profile}", profile)
                proj = self.base / f"proj-{profile}"
                (proj / "data").mkdir(parents=True)
                (proj / "data" / "open.csv").write_text("id,interval\n1,16\n2,8\n3,30\n", encoding="utf-8")
                (proj / "analysis.py").write_text(
                    "import csv, json, sys\n"
                    "v = sorted(float(r['interval']) for r in csv.DictReader(open(sys.argv[1])))\n"
                    "json.dump({'n': len(v), 'median': v[len(v)//2]}, open(sys.argv[2], 'w'))\n"
                    "print('done')\n", encoding="utf-8")
                cmd = ["run", "--title", "Analysis", "--output", str(proj / "out.json"), "-w", str(ws.root), "--",
                       sys.executable, str(proj / "analysis.py"), str(proj / "data" / "open.csv"), str(proj / "out.json")]
                cwd = Path.cwd()
                try:
                    import os
                    os.chdir(proj)
                    code, out = quiet(cmd)
                finally:
                    os.chdir(cwd)
                self.assertEqual(code, 0, out)
                receipt, folder = self.latest(ws)
                roles = {f["role"]: f["path"] for f in receipt["files"]}
                self.assertEqual(roles["script"], "analysis.py")
                self.assertEqual(roles["input"], "data/open.csv")
                self.assertEqual(roles["output"], "out.json")
                self.assertEqual(roles["log"], "output.log")
                self.assertEqual(receipt["run"]["exit_code"], 0)
                self.assertEqual(receipt["run"]["command"][1:], ["analysis.py", "data/open.csv", "out.json"])
                self.assertEqual((folder / "output.log").read_text().strip(), "done")
                code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--in", str(proj)])
                self.assertEqual(code, 0, out)
                # a failing command keeps its exit code, and still gets its receipt
                (proj / "fail.py").write_text("import sys\nprint('failing')\nsys.exit(3)\n", encoding="utf-8")
                code, out = quiet(["run", "--title", "Fails", "-w", str(ws.root), "--", sys.executable, str(proj / "fail.py")])
                self.assertEqual(code, 3)
                self.assertEqual(self.latest(ws)[0]["run"]["exit_code"], 3)

    def test_run_receipt_marks_the_command_entry_point_not_the_first_input_as_script(self):
        ws = W.init(self.base / "entry-point", "research-archive")
        proj = self.base / "entry"
        proj.mkdir()
        (proj / "helper.py").write_text("def value():\n    return 2\n", encoding="utf-8")
        (proj / "main.py").write_text("import helper\nprint(helper.value())\n", encoding="utf-8")
        code, out = quiet(["run", "--title", "Entry point", "--input", str(proj / "helper.py"),
                           "--output", str(proj / "out.txt"), "-w", str(ws.root), "--", sys.executable, str(proj / "main.py")])
        self.assertEqual(code, 0, out)
        receipt, _ = self.latest(ws)
        roles = {f["name"]: f["role"] for f in receipt["files"]}
        self.assertEqual(roles, {"main.py": "script", "helper.py": "input", "out.txt": "output", "output.log": "log"})

    def test_run_receipt_markdown_preserves_posix_argument_boundaries(self):
        script = self.base / "count_words.py"
        script.write_text("import sys; print(len(sys.argv[1:]))\n", encoding="utf-8")

        def command(argv):
            receipt = {"title": "Replay", "kind": "run", "made": "2090-01-01T00:00:00Z", "by": "invented",
                       "engine": "Collator test", "statement": "A made-up replay.", "files": [],
                       "seal": {"digest": "a" * 64, "of": RC.SEAL_OF},
                       "run": {"command": argv, "started": "2090-01-01T00:00:00Z", "ended": "2090-01-01T00:00:01Z",
                               "seconds": 1, "exit_code": 0}}
            line = next(line for line in RC.markdown(receipt).splitlines() if line.startswith("Command: `"))
            shown = line[len("Command: `"):-1]
            self.assertEqual(shlex.split(shown), argv)
            return shown

        minimal = [sys.executable, str(script), "two words"]
        replay = subprocess.run(shlex.split(command(minimal)), capture_output=True, text=True, check=True)
        self.assertEqual(replay.stdout.strip(), "1")
        command([sys.executable, str(script), "two words", "", "apostrophe's", "semi;colon", "*"])
        through_shell = ["sh", "-c", "printf '%s' \"$1\"", "ignored-zero", "two words"]
        replay = subprocess.run(shlex.split(command(through_shell)), capture_output=True, text=True, check=True)
        self.assertEqual(replay.stdout, "two words")

    def test_draft_receipt(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"draft-{profile}", profile)
                S.add_paths(ws, [self.records])
                draft = self.base / f"letter-{profile}.txt"
                draft.write_text("The notes say “The child said he lived near the river.”\n", encoding="utf-8")
                code, out = quiet(["check", str(draft), "--seal", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                receipt, folder = self.latest(ws)
                self.assertEqual(receipt["kind"], "draft")
                roles = sorted(f["role"] for f in receipt["files"])
                self.assertEqual(roles, ["draft", "map", "map", "report", "report", "source"])
                self.assertEqual(receipt["check"]["counts"].get("ok"), 1)
                self.assertIn("last_line_sha256", receipt["records"])
                code, out = quiet(["verify", folder.name, "-w", str(ws.root)])
                self.assertEqual(code, 0, out)

    def test_completed_draft_reuse_refuses_tampered_original_or_text_twin(self):
        from collator import drafts as D

        for changed in ("original", "twin"):
            with self.subTest(changed=changed):
                ws = W.init(self.base / f"draft-integrity-{changed}", "research-archive")
                paper = self.base / f"integrity-{changed}.txt"
                paper.write_text("An invented completed draft.\n", encoding="utf-8")
                code, out = quiet(["check", str(paper), "--seal", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                did = "drf-" + S.sha256_file(paper)[:12]
                folder = ws.root / "drafts" / did
                reports_before = sorted(folder.glob("check-*.json"))
                receipts_before = RC.list_receipts(ws)
                if changed == "original":
                    original = D.kept_original(folder, D.load(ws, did).meta)
                    original.chmod(0o644)
                    original.write_text("Altered kept bytes.\n", encoding="utf-8")
                else:
                    (folder / "text.txt").write_text("altered twin\n", encoding="utf-8")
                with self.assertRaises(W.WorkspaceError):
                    D.load(ws, did)
                code, out = quiet(["check", str(paper), "--seal", "-w", str(ws.root)])
                self.assertEqual(code, 2, out)
                self.assertIn("changed", out)
                self.assertEqual(sorted(folder.glob("check-*.json")), reports_before)
                self.assertEqual(RC.list_receipts(ws), receipts_before)

    def test_seal_rechecks_draft_integrity_after_the_report(self):
        from collator import checkrun
        from collator import drafts as D
        from collator.cli_receipts import seal_draft

        ws = W.init(self.base / "draft-seal-race", "research-archive")
        paper = self.base / "seal-race.txt"
        paper.write_text("An invented report awaiting its receipt.\n", encoding="utf-8")
        report, md = checkrun.run(ws, paper, ["citation"])
        did = report["draft"]["id"]
        original = D.kept_original(ws.root / "drafts" / did, report["draft"])
        original.chmod(0o644)
        original.write_text("Changed between check and seal.\n", encoding="utf-8")
        with self.assertRaises(W.WorkspaceError):
            seal_draft(ws, report, md)
        self.assertEqual(RC.list_receipts(ws), [])

    def test_seal_requires_report_and_current_text_fingerprints_without_migration(self):
        from unittest.mock import patch
        from collator import checkrun
        from collator import drafts as D
        from collator.cli_receipts import seal_draft

        for missing in ("report", "current"):
            with self.subTest(missing=missing):
                ws = W.init(self.base / f"draft-seal-missing-{missing}", "research-archive")
                paper = self.base / f"seal-missing-{missing}.txt"
                paper.write_text("An invented fingerprint-bound draft.\n", encoding="utf-8")
                report, md = checkrun.run(ws, paper, ["citation"])
                folder = ws.root / "drafts" / report["draft"]["id"]
                meta_path, twin = folder / "meta.json", folder / "text.txt"
                if missing == "report":
                    report["draft"] = dict(report["draft"])
                    report["draft"].pop("text_sha256")
                else:
                    legacy = json.loads(meta_path.read_text())
                    legacy.pop("text_sha256")
                    meta_path.write_text(json.dumps(legacy), encoding="utf-8")
                before = (meta_path.read_bytes(), twin.read_bytes())
                with patch("extractors.extract", side_effect=AssertionError("sealing must not migrate a legacy draft")):
                    with self.assertRaisesRegex(W.WorkspaceError, "fingerprint"):
                        seal_draft(ws, report, md)
                self.assertEqual((meta_path.read_bytes(), twin.read_bytes()), before)
                self.assertEqual(RC.list_receipts(ws), [])

    def test_seal_refuses_replaced_twin_and_matching_replaced_metadata(self):
        from collator import checkrun
        from collator import drafts as D
        from collator.cli_receipts import seal_draft

        ws = W.init(self.base / "draft-seal-twin-replacement", "research-archive")
        paper = self.base / "seal-twin-replacement.txt"
        paper.write_text("An invented draft with a bound text twin.\n", encoding="utf-8")
        report, md = checkrun.run(ws, paper, ["citation"])
        folder = ws.root / "drafts" / report["draft"]["id"]
        twin = folder / "text.txt"
        replaced = twin.read_text(encoding="utf-8").replace("invented", "replacd")
        self.assertNotEqual(replaced, twin.read_text(encoding="utf-8"))
        twin.write_text(replaced, encoding="utf-8")
        meta = json.loads((folder / "meta.json").read_text())
        meta["text_sha256"] = hashlib.sha256(twin.read_bytes()).hexdigest()
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaisesRegex(W.WorkspaceError, "checked text changed"):
            seal_draft(ws, report, md)
        self.assertEqual(RC.list_receipts(ws), [])

    def test_seal_compares_the_actual_entry_after_loading_the_draft(self):
        from unittest.mock import patch
        from collator import checkrun
        from collator import drafts as D
        from collator.cli_receipts import seal_draft

        ws = W.init(self.base / "draft-seal-entry-race", "research-archive")
        paper = self.base / "seal-entry-race.txt"
        paper.write_text("An invented draft changed after validation.\n", encoding="utf-8")
        report, md = checkrun.run(ws, paper, ["citation"])
        folder = ws.root / "drafts" / report["draft"]["id"]
        original = D.kept_original(folder, report["draft"])
        real_load = D.load

        def load_then_replace(*args, **kwargs):
            checked = real_load(*args, **kwargs)
            original.chmod(0o644)
            original.write_text("Changed between loading and RC.entry.\n", encoding="utf-8")
            return checked

        with patch.object(D, "load", side_effect=load_then_replace):
            with self.assertRaisesRegex(W.WorkspaceError, "receipt was being prepared"):
                seal_draft(ws, report, md)
        self.assertEqual(RC.list_receipts(ws), [])

    def test_legacy_draft_twin_is_fingerprinted_once_then_verified(self):
        from unittest.mock import patch
        from collator import drafts as D

        ws = W.init(self.base / "draft-legacy-twin", "research-archive")
        paper = self.base / "legacy-twin.txt"
        paper.write_text("An invented draft from an older version.\n", encoding="utf-8")
        meta, _ = D.take_in(ws, paper)
        folder = ws.root / "drafts" / meta["id"]
        legacy = dict(meta)
        legacy.pop("text_sha256")
        (folder / "meta.json").write_text(json.dumps(legacy), encoding="utf-8")
        upgraded = D.load(ws, did := meta["id"])
        self.assertEqual(upgraded.meta["text_sha256"], meta["text_sha256"])
        with patch("extractors.extract", side_effect=AssertionError("a registered completed draft was read again")):
            D.load(ws, did)
            D.take_in(ws, paper)
        (folder / "text.txt").write_text("tampered after registration\n", encoding="utf-8")
        with self.assertRaises(W.WorkspaceError):
            D.load(ws, did)

    def test_verify_resolves_workspace_originals_exclusively_and_rejects_traversal(self):
        import os

        ws = W.init(self.base / "ws-guard12", "court-matter")
        work = self.base / "work-guard12"
        work.mkdir()
        contract = work / "contract.txt"
        contract.write_text("Original lease clauses.\n", encoding="utf-8")
        code, out = quiet(["seal", str(contract), "--add", "--title", "Sealed lease", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        receipt, folder = self.latest(ws)
        orig = ws.root / receipt["files"][0]["path"]
        # Tampering with workspace original must fail even when cwd and --in hold an unmodified copy.
        orig.chmod(0o644)
        orig.write_text("Tampered workspace bytes.\n", encoding="utf-8")
        saved_cwd = Path.cwd()
        try:
            os.chdir(work)
            code, out = quiet(["verify", folder.name, "-w", str(ws.root)])
            self.assertEqual(code, 1, out)
            self.assertIn("changed", out)
            code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--in", str(work)])
            self.assertEqual(code, 1, out)
            self.assertIn("changed", out)
            # Deleting workspace original must report not found, never masked by cwd copy.
            orig.unlink()
            code, out = quiet(["verify", folder.name, "-w", str(ws.root)])
            self.assertEqual(code, 1, out)
            self.assertIn("not found", out)
        finally:
            os.chdir(saved_cwd)
        # Crafted receipts with absolute or traversal paths or malformed IDs cannot probe host files.
        host_secret = self.base / "host_secret.txt"
        host_secret.write_text("Host secret content.\n", encoding="utf-8")
        host_sha = S.sha256_file(host_secret)
        empty_dir = self.base / "empty-guard12"
        empty_dir.mkdir()
        for bad_entry in (
            {"role": "file", "name": host_secret.name, "path": str(host_secret), "id": None, "sha256": host_sha, "size": 20},
            {"role": "file", "name": host_secret.name, "path": "../host_secret.txt", "id": None, "sha256": host_sha, "size": 20},
            {"role": "file", "name": "../host_secret.txt", "path": None, "id": None, "sha256": host_sha, "size": 20},
            {"role": "source", "name": "x", "path": None, "id": "../drafts/drf-0123456789ab", "sha256": host_sha, "size": 20},
        ):
            crafted = {
                "format": RC.FORMAT, "kind": "seal", "title": "Probe", "made": "2090-01-01T00:00:00Z",
                "by": "invented", "engine": "Collator test", "files": [bad_entry], "statement": "Probe",
            }
            crafted["seal"] = {"algorithm": "sha256", "of": RC.SEAL_OF, "digest": RC.seal_digest(crafted)}
            verdict = RC.verify(crafted, empty_dir, ws=ws if bad_entry["id"] else None)
            self.assertTrue(verdict["intact"])
            self.assertEqual(verdict["files"][0][1], "not found", bad_entry)
        self.assertEqual(RC.file_fences(ws, {"id": "src-../../drafts/drf-0123456789ab"}), [])
        self.assertEqual(RC.file_fences(ws, {"sha256": "../../evil"}), [])
        with self.assertRaises(RC.ReceiptError):
            RC.load("rct-../../evil", ws)

    def test_kept_out_covers_cited_records_figures_and_row_fenced_tables(self):
        import os
        from unittest.mock import patch

        from collator import derived as D
        from collator import records as R
        from collator import tables as TB
        from collator import totals as T

        ws = W.init(self.base / "ws-guard26", "court-matter")
        # 1. Draft receipt citing a fenced recalled record
        rec = R.create(ws, "event", {"date": "2026-04-01", "what": "Zinnia private clinic visit"},
                       fences=["minor"], recalled=True, why="invented recalled event")
        draft = self.base / "zinnia-motion.txt"
        draft.write_text(f"The clinic visit occurred on April 1, 2026 [{rec['id']}].\n", encoding="utf-8")
        code, out = quiet(["check", str(draft), "--seal", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        draft_receipt, draft_folder = self.latest(ws)
        self.assertIn(rec["id"], draft_receipt["cited_records"])
        self.assertTrue(RC.kept_out(ws, draft_receipt, "ai"))

        # 2. Total receipt over a row-fenced table
        bank_csv = self.base / "bank_rows.csv"
        bank_csv.write_text("id,date,memo,category,amount\nB1,2026-01-05,Groceries,food,100.00\nB2,2026-01-10,Clinic,medical,450.00\n",
                            encoding="utf-8")
        TB.add_table(ws, bank_csv, name="bank_rows", why="invented bank rows")
        R.set_fences(ws, "bank_rows/B2", ["health"], why="invented row fence")
        tot_receipt, tot_folder = T.seal(ws, T.total(ws, "bank_rows", "amount"), [])
        self.assertTrue(RC.kept_out(ws, tot_receipt, "ai"))

        # 3. Draft receipt whose sealed figures depend on a fenced derived item
        D.add(ws, "secret_total", "sum(bank_rows.amount)", "Secret total", why="invented derived sum")
        fig_draft = self.base / "zinnia-summary.txt"
        fig_draft.write_text("The Secret total is $550.00.\n", encoding="utf-8")
        code, out = quiet(["check", str(fig_draft), "--seal", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        fig_receipt, fig_folder = self.latest(ws)
        self.assertTrue(fig_receipt.get("figures"))
        self.assertTrue(RC.kept_out(ws, fig_receipt, "ai"))

        # 4. Under COLLATOR_ASSISTANT=1, none of these receipts leak via receipts, verify, or seal
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            code, out = quiet(["receipts", "-w", str(ws.root)])
            self.assertEqual(code, 0, out)
            for hidden_id in (draft_folder.name, tot_folder.name, fig_folder.name):
                self.assertNotIn(hidden_id, out)
            for secret_word in ("zinnia-motion", "bank_rows", "zinnia-summary"):
                self.assertNotIn(secret_word, out)
            self.assertIn("3 receipts sealing material fenced from AI are not shown", out)

            code, out = quiet(["verify", draft_folder.name, "-w", str(ws.root)])
            self.assertEqual(code, 0, out)
            self.assertNotIn("zinnia-motion", out)
            self.assertIn("fenced from AI", out)

            fenced_src = self.base / "zinnia-private.txt"
            fenced_src.write_text("Invented private text.\n", encoding="utf-8")
            code, out = quiet(["seal", str(fenced_src), "--add", "--fence", "minor",
                               "--title", "Zinnia secret title", "-w", str(ws.root)])
            self.assertEqual(code, 0, out)
            self.assertNotIn("Zinnia secret title", out)
            self.assertIn("fenced from AI", out)

    def test_log_head_verifies_chain_and_list_receipts_survives_missing_markdown(self):
        from collator import records as R

        ws = W.init(self.base / "ws-guard51", "court-matter")
        R.create(ws, "event", {"date": "2026-02-01", "what": "First invented event"}, recalled=True, why="one")
        R.create(ws, "event", {"date": "2026-02-02", "what": "Second invented event"}, recalled=True, why="two")
        head = RC.log_head(ws)
        self.assertEqual(head["changes"], 2)
        self.assertIsNotNone(head["last_line_sha256"])

        original_log = ws.records_log.read_bytes()
        # Blank line rejected
        ws.records_log.write_bytes(original_log + b"\n")
        with self.assertRaises(RC.ReceiptError):
            RC.log_head(ws)
        # Unterminated final line rejected
        ws.records_log.write_bytes(original_log[:-1])
        with self.assertRaises(RC.ReceiptError):
            RC.log_head(ws)
        # Tampered earlier line (breaking prev chain while keeping last line identical) rejected
        lines = original_log.splitlines(keepends=True)
        tampered_first = lines[0].replace(b"First invented event", b"Edited invented event")
        ws.records_log.write_bytes(tampered_first + lines[1])
        with self.assertRaises(RC.ReceiptError):
            RC.log_head(ws)
        ws.records_log.write_bytes(original_log)

        # Deleting receipt.md must not hide an intact receipt.json from list_receipts
        note = self.base / "plain-guard51.txt"
        note.write_text("Plain invented note.\n", encoding="utf-8")
        code, out = quiet(["seal", str(note), "--add", "--title", "Keep visible", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        _, folder = self.latest(ws)
        (folder / "receipt.md").unlink()
        listed = RC.list_receipts(ws)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0][1], folder)

    def test_seal_refuses_ai_fenced_and_unknown_fenced_source_ids_uniformly_in_assistant_mode(self):
        import os
        from unittest.mock import patch

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-seal-ai-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                open_doc = self.base / f"open-seal-{profile}.txt"
                open_doc.write_text("Open invented document.\n", encoding="utf-8")
                fenced_doc = self.base / f"counsel_strategy_memo-{profile}.txt"
                fenced_doc.write_text("Confidential invented strategy.\n", encoding="utf-8")
                unk_doc = self.base / f"legacy_plugin_memo-{profile}.txt"
                unk_doc.write_text("Unknown fence invented text.\n", encoding="utf-8")

                open_sid = S.add_paths(ws, [open_doc]).added[0]["id"]
                fenced_sid = S.add_paths(ws, [fenced_doc], fences=[ai_fence]).added[0]["id"]
                unk_sid = S.add_paths(ws, [unk_doc]).added[0]["id"]
                meta = S.load_meta(ws, unk_sid)
                meta["fences"] = ["removed_plugin_fence"]
                S.write_meta(ws, meta, "simulate removed plugin fence")

                outside = self.base / f"outside-seal-{profile}"
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    c_miss, out_miss = quiet(["seal", "src-000000000000", "--title", "Probe", "--out", str(outside), "-w", str(ws.root)])
                    self.assertEqual(c_miss, 2, out_miss)
                    norm_miss = out_miss.replace("src-000000000000", "SID")
                    for bad_sid in (fenced_sid, f"{fenced_sid}#l1", unk_sid):
                        bare = bad_sid.split("#")[0]
                        c_bad, out_bad = quiet(["seal", bad_sid, "--title", "Probe", "--out", str(outside), "-w", str(ws.root)])
                        self.assertEqual(c_bad, 2, (bad_sid, out_bad))
                        self.assertEqual(out_bad.replace(bare, "SID"), norm_miss, (bad_sid, out_bad))
                        self.assertNotIn("its title is not shown", out_bad)
                        self.assertNotIn("counsel_strategy_memo", out_bad)
                    self.assertFalse(outside.exists(), "no receipt directory may be written outside for refused source IDs")
                    self.assertEqual(RC.list_receipts(ws), [])

                    # Sealing an open source ID still succeeds in assistant mode.
                    c_ok, out_ok = quiet(["seal", open_sid, "--title", "Open seal", "-w", str(ws.root)])
                    self.assertEqual(c_ok, 0, out_ok)

                # Person can still seal an AI-fenced source ID in their own terminal.
                c_person, out_person = quiet(["seal", fenced_sid, "--title", "Person seal", "-w", str(ws.root)])
                self.assertEqual(c_person, 0, out_person)


class OpenSSLTests(unittest.TestCase):
    def test_releases_that_check_signatures(self):
        for version in ("OpenSSL 4.1.1 1 Dec 2026 (Library: OpenSSL 4.1.1 1 Dec 2026)",
                        "OpenSSL 3.6.2 7 Apr 2026 (Library: OpenSSL 3.6.2 7 Apr 2026)", "OpenSSL 1.1.1w  11 Sep 2023"):
            self.assertTrue(TS.supported_openssl(version), version)
        for version in ("LibreSSL 3.3.6", "OpenSSL 1.0.2u  20 Dec 2019", ""):
            self.assertFalse(TS.supported_openssl(version), version)


@unittest.skipUnless(TS.openssl(), "needs OpenSSL 1.1, 3, or 4 to make a test authority")
class TimestampTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.tsa = make_test_tsa(self.base / "tsa")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_the_request_is_well_formed(self):
        digest = hashlib.sha256(b"made up").hexdigest()
        tsq = self.base / "q.tsq"
        tsq.write_bytes(TS.build_request(digest))
        text = subprocess.run([TS.openssl(), "ts", "-query", "-in", str(tsq), "-text"], capture_output=True, text=True).stdout
        self.assertIn("Hash Algorithm: sha256", text)
        self.assertIn("Certificate required: yes", text)
        hexed = "".join(line.split(" - ")[1][:47].replace("-", " ").replace(" ", "") for line in text.splitlines() if " - " in line)
        self.assertEqual(hexed, digest)

    def test_timestamp_and_verify(self):
        transport, ca, tsa_cert = self.tsa
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"notes-{profile}.txt"
                f.write_text("Recorded before anyone looked.\n", encoding="utf-8")
                quiet(["seal", str(f), "--add", "--title", "Stamped", "-w", str(ws.root)])
                receipt, folder = RC.list_receipts(ws)[-1]
                info = _stamp(receipt, folder, "https://tsa.example.test", transport)
                self.assertRegex(info["gen_time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
                ok, said = TS.verify_signature(folder / "timestamp.tsr", receipt["seal"]["digest"], ca)
                self.assertTrue(ok, said)
                wrong = hashlib.sha256(b"something else").hexdigest()
                ok, _ = TS.verify_signature(folder / "timestamp.tsr", wrong, ca)
                self.assertFalse(ok)
                code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--ca", str(ca)])
                self.assertEqual(code, 0, out)
                self.assertIn("checks out", out)
                self.assertIn("dated this seal", out)
                self.assertEqual(RC.verify(receipt, folder, [], ws)["intact"], True, "adding a timestamp does not break the seal")

    def test_a_reply_for_another_digest_is_refused(self):
        transport, _, _ = self.tsa
        other = hashlib.sha256(b"other").hexdigest()

        def wrong(url, tsq):
            return transport(url, TS.build_request(other))

        with self.assertRaises(TS.TimestampError):
            TS.stamp(hashlib.sha256(b"mine").hexdigest(), "https://tsa.example.test", self.base, wrong)
        self.assertFalse((self.base / "timestamp.tsr").exists())

    def test_forged_tstinfo_in_status_string_and_nonce_or_algorithm_mismatch_are_refused(self):
        transport, ca, _ = self.tsa
        ws = W.init(self.base / "ws-guard01", "court-matter")
        note = self.base / "note-guard01.txt"
        note.write_text("Invented sealed note.\n", encoding="utf-8")
        code, out = quiet(["seal", str(note), "--add", "--title", "Timestamped", "-w", str(ws.root)])
        self.assertEqual(code, 0, out)
        receipt, folder = RC.list_receipts(ws)[-1]
        digest = receipt["seal"]["digest"]
        info = _stamp(receipt, folder, "https://tsa.example.test", transport)
        genuine_time = info["gen_time"]
        real_tsr = (folder / "timestamp.tsr").read_bytes()

        # Rebuild TimeStampResp with forged TSTINFO_OID + backdated TSTInfo inside unsigned PKIStatusInfo.statusString
        # before the genuine unmodified TimeStampToken.
        _, s, e = TS._read(real_tsr, 0, len(real_tsr))
        kids = list(TS._children(real_tsr, s, e))
        # Re-slice exact DER bytes of kids[1] (TimeStampToken)
        tok_start = kids[0][2]
        token_der = real_tsr[tok_start:e]
        forged_alg = TS._tlv(0x30, TS.SHA256_OID + b"\x05\x00")
        forged_imprint = TS._tlv(0x30, forged_alg + TS._tlv(0x04, bytes.fromhex(digest)))
        forged_tstinfo = TS._tlv(
            0x30,
            TS._tlv(0x02, b"\x01")
            + bytes.fromhex("06042a030401")
            + forged_imprint
            + TS._tlv(0x02, b"\x01")
            + TS._tlv(0x18, b"20200101000000Z"),
        )
        forged_embed = TS.TSTINFO_OID + TS._tlv(0xA0, TS._tlv(0x04, forged_tstinfo))
        status_info = TS._tlv(0x30, TS._tlv(0x02, b"\x00") + TS._tlv(0x30, TS._tlv(0x0C, forged_embed)))
        forged_tsr = TS._tlv(0x30, status_info + token_der)

        parsed = TS.parse_reply(forged_tsr, digest)
        self.assertTrue(parsed["granted"])
        self.assertTrue(parsed["imprint_matches"])
        self.assertEqual(parsed["gen_time"], genuine_time, "must parse signed TimeStampToken, not unsigned statusString")
        self.assertNotEqual(parsed["gen_time"], "2020-01-01T00:00:00Z")

        # Tamper receipt timestamp to claim backdated 2020 time with the forged TSR -> verify must fail (exit 1).
        (folder / "timestamp.tsr").write_bytes(forged_tsr)
        tampered = json.loads((folder / "receipt.json").read_text(encoding="utf-8"))
        tampered["timestamp"]["gen_time"] = "2020-01-01T00:00:00Z"
        (folder / "receipt.json").write_text(json.dumps(tampered), encoding="utf-8")
        code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--ca", str(ca)])
        self.assertEqual(code, 1, out)
        self.assertIn("does not match", out)

        # Refused PKIStatus (status=2) paired with a real TimeStampToken must also fail verify and verify_signature.
        refused_tsr = TS._tlv(0x30, TS._tlv(0x30, TS._tlv(0x02, b"\x02")) + token_der)
        (folder / "timestamp.tsr").write_bytes(refused_tsr)
        tampered["timestamp"]["gen_time"] = genuine_time
        (folder / "receipt.json").write_text(json.dumps(tampered), encoding="utf-8")
        self.assertFalse(TS.parse_reply(refused_tsr, digest)["granted"])
        ok, _ = TS.verify_signature(folder / "timestamp.tsr", digest, ca)
        self.assertFalse(ok)
        code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--ca", str(ca)])
        self.assertEqual(code, 1, out)

        # Unsigned timestamp.reply traversal outside receipt folder must be refused.
        outside_tsr = self.base / "outside.tsr"
        outside_tsr.write_bytes(real_tsr)
        (folder / "timestamp.tsr").unlink()
        tampered["timestamp"]["reply"] = str(outside_tsr)
        (folder / "receipt.json").write_text(json.dumps(tampered), encoding="utf-8")
        code, out = quiet(["verify", folder.name, "-w", str(ws.root), "--ca", str(ca)])
        self.assertEqual(code, 1, out)
        self.assertIn("missing", out)

        # Non-SHA-256 hashAlgorithm OID (SHA-1 with 32-byte digest) must fail parse_reply and verify_signature.
        sha1_oid = bytes.fromhex("06052b0e03021a")
        sha1_imprint = TS._tlv(0x30, TS._tlv(0x30, sha1_oid + b"\x05\x00") + TS._tlv(0x04, bytes.fromhex(digest)))
        sha1_tst = TS._tlv(
            0x30,
            TS._tlv(0x02, b"\x01") + bytes.fromhex("06042a030401") + sha1_imprint
            + TS._tlv(0x02, b"\x01") + TS._tlv(0x18, b"20260101000000Z"),
        )
        sha1_eci = TS._tlv(0x30, TS.TSTINFO_OID + TS._tlv(0xA0, TS._tlv(0x04, sha1_tst)))
        sha1_sd = TS._tlv(0x30, TS._tlv(0x02, b"\x03") + TS._tlv(0x31, b"") + sha1_eci + TS._tlv(0x31, b""))
        sha1_ci = TS._tlv(0x30, TS.SIGNED_DATA_OID + TS._tlv(0xA0, sha1_sd))
        sha1_tsr = TS._tlv(0x30, TS._tlv(0x30, TS._tlv(0x02, b"\x00")) + sha1_ci)
        self.assertFalse(TS.parse_reply(sha1_tsr, digest)["imprint_matches"])
        sha1_path = self.base / "sha1.tsr"
        sha1_path.write_bytes(sha1_tsr)
        self.assertFalse(TS.verify_signature(sha1_path, digest, ca)[0])

        # Nonce replay/mismatch in stamp() must be refused without writing files.
        replay_dir = self.base / "replay"
        replay_dir.mkdir()

        def wrong_nonce(url, tsq):
            return transport(url, TS.build_request(digest, nonce=b"\x01\x02\x03\x04\x05\x06\x07\x08"))

        with self.assertRaisesRegex(TS.TimestampError, "nonce"):
            TS.stamp(digest, "https://tsa.example.test", replay_dir, wrong_nonce)
        self.assertFalse((replay_dir / "timestamp.tsr").exists())
        self.assertFalse((replay_dir / "timestamp.tsq").exists())

        # Canonical DER integer encoding for leading-zero nonces works end-to-end with OpenSSL.
        lead_zero_tsq = TS.build_request(digest, nonce=b"\x00\x00\x7f\x01")
        lead_zero_tsr = transport("https://tsa.example.test", lead_zero_tsq)
        parsed_lz = TS.parse_reply(lead_zero_tsr, digest, nonce=b"\x00\x00\x7f\x01")
        self.assertTrue(parsed_lz["granted"] and parsed_lz["imprint_matches"] and parsed_lz["nonce_matches"])


if __name__ == "__main__":
    unittest.main()
