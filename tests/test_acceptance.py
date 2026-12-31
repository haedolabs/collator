"""From invented originals to a verified draft receipt, using the public commands."""
import csv
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from _helpers import TempCache
from collator.cli import main


class FirstSteps(unittest.TestCase):
    def setUp(self):
        for context in (TempCache(), tempfile.TemporaryDirectory()):
            folder = context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        self.root = Path(folder)
        self.ws = self.root / "workspace"

    def command(self, *args, status=0):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            result = main(list(map(str, args)) + ([] if args[0] == "init" else ["-w", str(self.ws)]))
        self.assertEqual(result, status, output.getvalue())
        return output.getvalue()

    def check_and_verify(self, source, draft, error, correction, check, evidence, level):
        page = self.root / "draft.txt"
        page.write_text(draft, encoding="utf-8")
        bad = json.loads(self.command("check", page, "--json", status=int(level == "stop")))
        self.assertIn((check, level, error, evidence),
                      [(f["check"], f["level"], f["text"], f.get("evidence")) for f in bad["findings"]])
        page.write_text(draft.replace(error, correction), encoding="utf-8")
        good = json.loads(self.command("check", page, "--json", "--seal"))
        self.assertEqual(set(good["counts"]), {"ok"})
        self.assertIn((check, correction, evidence),
                      [(f["check"], f["text"], f.get("evidence")) for f in good["findings"]])
        receipt = good["receipt"]
        roles = {f["role"] for f in json.loads((self.ws / "receipts" / receipt / "receipt.json").read_text())["files"]}
        self.assertTrue({"draft", "report", "map"} <= roles)
        if check == "quote":
            self.assertIn("source", roles)
        page.unlink()
        source.unlink()
        self.assertIn("unchanged", self.command("verify", receipt))

    def test_court_notice_to_filing(self):
        self.command("init", self.ws, "--profile", "court-matter")
        notice = self.root / "notice.txt"
        quote = "The hearing moved to March 3, 2026."
        notice.write_text("Notice\n" + quote + "\n", encoding="utf-8")
        self.command("add", notice)
        at = "src-" + hashlib.sha256(notice.read_bytes()).hexdigest()[:12] + "#l2"
        self.command("record", "add", "event", "--set", "date=2026-03-03", "--set", "what=Hearing moved",
                     "--quote", quote, "--at", at, "--why", "Date on the notice")
        timeline = self.root / "events.csv"
        self.command("timeline", "--csv", timeline)
        with timeline.open(encoding="utf-8", newline="") as handle:
            row, = csv.DictReader(handle)
        self.assertEqual((row["date"], row["status"], row["quote"], row["locator"]),
                         ("2026-03-03", "verified", quote, at))
        wrong = quote.replace("moved", "returned")
        self.check_and_verify(notice, f"The notice says “{wrong}” [{at}].\n", wrong, quote, "quote", at, "stop")

    def test_research_counts_to_manuscript(self):
        self.command("init", self.ws, "--profile", "research-archive")
        table = self.root / "counts.csv"
        table.write_text("id,participants\nA,37\nB,38\n", encoding="utf-8")
        self.command("seal", table, "--add", "--title", "Enrollment before analysis")
        intake, = (self.ws / "receipts").glob("rct-*")
        self.command("add-table", table, "--why", "Enrollment by study")
        self.check_and_verify(table, "The study enrolled 38 participants [counts/A].\n",
                              "38 participants", "37 participants", "figure", "counts/A", "check")
        self.assertIn("unchanged", self.command("verify", intake.name))
