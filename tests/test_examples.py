"""The two examples, end to end: each runs as a person would run it, and does what its guide says.
A divorce and a re-analysis of a reincarnation case archive, with every name, date, amount, case, and
number made up; Ask is pointed at a model that is not there, so no test ever reaches a real one.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from collator import ROOT

ON_MAC = sys.platform == "darwin" and shutil.which("swiftc") is not None


def section(out: str, step: int) -> str:
    """The output of one step, up to the next."""
    return out.split(f"== {step}.")[1].split(f"== {step + 1}.")[0]


class ExampleWorkflowRegressionTests(unittest.TestCase):
    def test_notes_sealed_before_memo_and_paths_resolved_before_cd(self):
        script = (ROOT / "examples" / "reincarnation-research" / "demo.sh").read_text(encoding="utf-8")
        notes = script.index('add case-C-07/notes-1987-03-02.png')
        seal = script.index('seal "$NOTES"')
        memo = script.index('add case-C-07/memo-identification.txt')
        self.assertLess(notes, seal)
        self.assertLess(seal, memo)
        resolve = script.index("expanduser().resolve()")
        self.assertLess(resolve, script.index('cd "$WORK"'))
        self.assertIn('if marker not in text:', script)
        self.assertIn('raise SystemExit("manuscript-2.md has no @analysis2096 citation to replace")', script)

    def test_regenerated_manuscript_has_all_three_analysis_citations(self):
        path = ROOT / "examples" / "make_inputs.py"
        spec = importlib.util.spec_from_file_location("invented_example_inputs", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        results = {"violent_count": 25, "n": 40, "violent_share": 0.625, "r_violent_age": -0.28,
                   "verified_share_before": 0.58, "verified_share_after": 0.59, "welch_t": -0.31}
        regenerated = module.corrected_manuscript(results)
        self.assertEqual(regenerated.count("[@analysis2096]"), 3)
        fixture = (ROOT / "examples" / "reincarnation-research" / "inputs" / "manuscript-2.md").read_text(encoding="utf-8")
        self.assertEqual(regenerated, fixture)
        self.assertIn("25 of 40 cases", regenerated)
        self.assertIn("r = −0.28", regenerated)
        self.assertIn("t = −0.31", regenerated)


@unittest.skipUnless(ON_MAC and shutil.which("bash"), "the examples read PDFs and a scan, which needs macOS")
class ExampleTests(unittest.TestCase):
    def run_example(self, name, relative=False, assistant=False):
        tmp = tempfile.mkdtemp(prefix="collator-example-")
        self.addCleanup(shutil.rmtree, tmp, True)
        env = dict(os.environ)
        env["COLLATOR_CACHE_DIR"] = str(Path(tmp) / "cache")
        env["COLLATOR_CONFIG_DIR"] = str(Path(tmp) / "config")
        env["COLLATOR_LLM_URL"] = "http://127.0.0.1:9/v1"  # no model there: Ask is skipped, never sent
        env.setdefault("COLLATOR_HELPER_DIR", str(Path.home() / "Library" / "Caches" / "collator" / "bin"))
        env.pop("COLLATOR_ASSISTANT", None)
        for trigger in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID"):
            env.pop(trigger, None)  # this example runs as the person, not under the harness's assistant boundary
        if assistant:
            env["CLAUDECODE"] = "1"
        workspace = Path(tmp) / "ws"
        argument = os.path.relpath(workspace, ROOT) if relative else str(workspace)
        proc = subprocess.run(["bash", str(ROOT / "examples" / name / "demo.sh"), argument],
                              capture_output=True, text=True, env=env, timeout=600, cwd=ROOT)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        changed = subprocess.run(["git", "status", "--porcelain", "examples"], cwd=ROOT, capture_output=True, text=True).stdout
        self.assertNotIn("results.json", changed, "an example writes nothing into the repository")
        for page in ("issue.html",):
            self.assertTrue(any(Path(tmp).glob(f"*-pages/{page}")), page)
        return proc.stdout

    def test_divorce_case(self):
        out = self.run_example("divorce-case")
        self.assertIn("[health]", section(out, 4), "the clinic's note is found, and marked")
        self.assertEqual(section(out, 5).count(", verified."), 5, "five records, each verified word for word")
        self.assertIn("Income · 2026-02: 2 rows, 1488.00", section(out, 7))
        self.assertIn("Gaps:", section(out, 8))
        first = section(out, 10)
        self.assertIn("Fix before it leaves (7):", first)
        self.assertIn("Look at (7):", first)
        for expected in ("EX000099 is in no document's Bates range", "no exhibit D is listed", "Doe v. Roe", "marked never to repeat",
                         "fenced (minor)", "listed as private", "where Exhibit C leads", "(c) does not appear",
                         "said before with $1,240, 40 hours", "“$714”: not in what the passage cites"):
            self.assertIn(expected, first)
        corrected = section(out, 11)
        self.assertNotIn("Fix before it leaves", corrected)
        self.assertNotIn("Look at", corrected)
        self.assertIn("To a place: 6", corrected)
        self.assertIn("skipped", section(out, 12))
        self.assertEqual(out.count("The receipt is intact"), 3, "the totals, the affidavit, and the corrected draft")
        brief = section(out, 14)
        self.assertIn("2026-03-01 Sun (in 4 days): Financial affidavits exchanged", brief, "what is due, from the record")
        self.assertIn("## Core (1)", brief)
        self.assertIn("known gap: texts through 2026-02-26", brief)
        self.assertIn("1 private term(s)", brief)
        self.assertNotIn("Robin", brief, "a private term is counted, never shown")

    def test_divorce_case_stops_before_it_starts_for_an_assistant(self):
        for mark in ("COLLATOR_ASSISTANT", "CLAUDECODE", "OPENCODE_SESSION_ID"):
            with self.subTest(mark), tempfile.TemporaryDirectory() as tmp:
                proc = subprocess.run(["bash", str(ROOT / "examples" / "divorce-case" / "demo.sh"), str(Path(tmp) / "made" / "ws")],
                                      capture_output=True, text=True, env={**os.environ, mark: "1"}, timeout=60)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(proc.stdout, "")
                self.assertIn("A person must run this example", proc.stderr)
                self.assertEqual(list(Path(tmp).iterdir()), [], "nothing is made")

    def test_reincarnation_research_runs_for_an_assistant(self):
        self.run_example("reincarnation-research", assistant=True)

    def test_reincarnation_research(self):
        out = self.run_example("reincarnation-research", relative=True)
        self.assertIn("a statement, verified", section(out, 6))
        self.assertIn("read by OCR", section(out, 6))
        self.assertIn("1: 25 rows", section(out, 8))
        self.assertIn("weighed against", section(out, 9))
        first = section(out, 10)
        self.assertIn("Fix before it leaves (4):", first)
        self.assertIn("Look at (4):", first)
        for expected in ("@ghost2096 is not a key", "“Ash”", "where @example2099 leads", "sister called Ash", "“65%”",
                         "it is in example2099.pdf, page 2", "“r = −.41”", "“t = 2.95”"):
            self.assertIn(expected, first)
        corrected = section(out, 11)
        self.assertNotIn("Fix before it leaves", corrected)
        self.assertNotIn("Look at", corrected)
        self.assertIn("To a place: 7", corrected)
        self.assertEqual(out.count("The receipt is intact"), 4, "the preregistration, the notes, the analysis, the manuscript")
        self.assertNotIn("not found", out.split("== 13.")[1].split("== 14.")[0])
        brief = section(out, 14)
        self.assertIn("fence identifying (1 source(s))", brief)
        self.assertIn("known gap: interview recordings: the archive kept notes", brief)


if __name__ == "__main__":
    unittest.main()
