"""The R analytics bridge, on invented ratings. R is never needed here: a fake runner stands in for it.

Set COLLATOR_TEST_R to the command that starts R (for example "conda run -n singing-r Rscript") to also run
the base-R helper on invented data. Nothing in these tests reads or writes a real workspace or a real study."""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import shlex
import stat
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, analytics, cli_analytics, package_tables, packages, records, sources, workspace
from collator import receipts as RC
from _helpers import PROFILES, TempCache

PACKAGE = "listening"
DATASET = "ratings"
FIELDS = {"listener": {"required": True}, "melody": {}, "rating": {"type": "decimal", "description": "calm, 1 to 7"},
          "scale": {"description": "the rating's unit"}, "taken": {"type": "date", "format": "mdy"}}
REPORTS = {"mean": {"unit": "scale", "sum": {"field": "rating"}}}
RATINGS = ("id,Listener,Melody,Rating,Scale,Taken\n"
           "t1,L1,m1,0.1000,points,01/05/2026\n"
           "t2,L1,m2,,points,01/06/2026\n"
           "t3,L2,m1,abc,points,not a date\n"
           "t4,L2,m2,\"1,200.50\",points,01/08/2026\n")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rows_of(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class FakeR:
    """Records every call, answers the probe, and lets a test act as the script."""

    def __init__(self, act=None, code=0, probe_code=0, probe_act=None):
        self.calls, self.act, self.code, self.probe_code, self.probe_act = [], act, code, probe_code, probe_act

    def __call__(self, argv, *, cwd, env, stdout, stderr, timeout=None):
        self.calls.append({"argv": list(argv), "cwd": str(cwd), "env": dict(env), "timeout": timeout})
        if argv[-1].endswith("probe.R"):
            if self.probe_act:
                self.probe_act(argv, Path(cwd), env)
            Path(stdout).write_text("r_version\tR version 4.5.3 (invented)\nplatform\tarm64-invented\n"
                                    "rng\tMersenne-Twister,Inversion,Rejection\n"
                                    f"lib_paths\t{Path(env['COLLATOR_RUN_DIR']) / 'private-library'}\n"
                                    "package\tstats\t4.5.3\npackage\tordinal\t2023.12-4.1\n")
            Path(stderr).write_text("" if not self.probe_code else "no such library\n")
            return self.probe_code
        if self.act:
            self.act(argv, Path(cwd), env)
        Path(stdout).write_text("hello from the script\n")
        Path(stderr).write_text("a warning\n")
        return self.code


class Base(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def workspace(self, profile="research-archive", text=RATINGS, name="ws", fields=FIELDS, **take):
        ws = workspace.init(self.root / f"{profile}-{name}", profile)
        path = self.root / f"{profile}-{name}-package.json"
        path.write_text(json.dumps({"schema_version": 2, "id": PACKAGE, "version": "1.2.0",
                                    "capabilities": {"datasets": {DATASET: {"fields": fields, "date": "taken", "reports": REPORTS}}}}))
        packages.install(ws, path, why="invented ratings")
        csv_path = self.file(f"{profile}-{name}.csv", text)
        self.table = package_tables.import_table(ws, PACKAGE, DATASET, csv_path, table="ratings", why="invented ratings", **take)["table"]
        return ws

    def export(self, ws, name="export", **options):
        dest = self.root / name
        manifest = analytics.export_dataset(ws, PACKAGE, DATASET, dest, **options)
        return dest, manifest

    def script(self, text="cat('hi')\n", name="analysis.R"):
        return self.file(name, text)


class ExportTests(Base):
    def test_every_row_and_value_survive_with_ids_origins_and_units(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                dest, manifest = self.export(ws, f"out-{profile}", why="a test")
                data = rows_of(dest / "data.csv")
                self.assertEqual([r["collator_row_id"] for r in data], ["ratings/t1", "ratings/t2", "ratings/t3", "ratings/t4"])
                self.assertEqual(list(data[0]), ["collator_row_id", "collator_table", "collator_source", "collator_origin",
                                                 "collator_problems", "listener", "melody", "rating", "rating__decimal",
                                                 "scale", "taken", "taken__date"])
                first = data[0]
                self.assertEqual((first["rating"], first["rating__decimal"], first["taken"], first["taken__date"]),
                                 ("0.1000", "0.1000", "01/05/2026", "2026-01-05"))
                self.assertTrue(first["collator_origin"].endswith("#row:1"))
                self.assertEqual(first["collator_source"], first["collator_origin"].split("#")[0])
                self.assertEqual((data[1]["rating"], data[1]["rating__decimal"], data[1]["collator_problems"]), ("", "", ""))
                self.assertEqual((data[2]["rating"], data[2]["rating__decimal"], data[2]["taken__date"]), ("abc", "", ""))
                self.assertIn("Invalid decimal in rating", data[2]["collator_problems"])
                self.assertEqual((data[3]["rating"], data[3]["rating__decimal"]), ("1,200.50", "1200.50"))
                self.assertEqual(len(data), 4)  # no missing or invalid row was removed
                self.assertEqual(manifest["package"], {"id": PACKAGE, "version": "1.2.0"})
                self.assertEqual(manifest["coverage"], {"visible": 4, "exported": 4, "withheld": 0, "not_exported": 0,
                                                        "filtered_out": 0, "with_problems": 1})
                self.assertEqual(manifest["units"], {"rating": ["scale"]})
                self.assertEqual(manifest["request"]["boundaries"], ["export"])
                self.assertEqual(manifest["id_column"], "collator_row_id")
                self.assertEqual(json.loads((dest / "manifest.json").read_text()), manifest)

    def test_metadata_files_describe_columns_provenance_and_missing_counts(self):
        ws = self.workspace()
        dest, manifest = self.export(ws)
        columns = {r["name"]: r for r in rows_of(dest / "columns.csv")}
        self.assertEqual((columns["rating"]["role"], columns["rating"]["type"], columns["rating"]["unit_field"],
                          columns["rating"]["description"]), ("field", "decimal", "scale", "calm, 1 to 7"))
        self.assertEqual((columns["rating__decimal"]["role"], columns["rating__decimal"]["field"]), ("decimal", "rating"))
        self.assertEqual((columns["rating__decimal"]["n_missing"], columns["rating__decimal"]["n_invalid"]), ("2", "1"))
        self.assertEqual((columns["taken__date"]["role"], columns["taken__date"]["format"]), ("date", "mdy"))
        self.assertEqual(columns["listener"]["required"], "true")
        self.assertEqual((columns["melody"]["n_unmapped"], columns["scale"]["n_unmapped"]), ("0", "0"))
        provenance = {r["key"]: r["value"] for r in rows_of(dest / "provenance.csv")}
        self.assertEqual((provenance["package"], provenance["package_version"], provenance["dataset"], provenance["exported"],
                          provenance["withheld"], provenance["data_sha256"]),
                         (PACKAGE, "1.2.0", DATASET, "4", "0", sha(dest / "data.csv")))
        self.assertEqual({n: e["sha256"] for n, e in manifest["files"].items()}, {n: sha(dest / n) for n in analytics.FILES})
        for name in (*analytics.FILES, "manifest.json"):
            self.assertFalse((dest / name).stat().st_mode & stat.S_IWUSR, name)
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".collator-analysis-")], [])

    def test_a_field_the_table_lacks_is_counted_unmapped_not_invented(self):
        ws = self.workspace(text="id,Listener,Rating,Scale,Taken\nt1,L1,2,points,01/05/2026\n")
        dest, _ = self.export(ws)
        columns = {r["name"]: r for r in rows_of(dest / "columns.csv")}
        self.assertEqual((columns["melody"]["n_unmapped"], columns["melody"]["n_missing"]), ("1", "1"))
        self.assertEqual(rows_of(dest / "data.csv")[0]["melody"], "")

    def test_fenced_rows_stop_the_export_unless_the_subset_is_allowed(self):
        ws = self.workspace()
        records.set_fences(ws, "ratings/t2", ["restricted"], why="a private row")
        dest = self.root / "fenced"
        with self.assertRaisesRegex(CollatorError, "1 row.* fenced from export"):
            analytics.export_dataset(ws, PACKAGE, DATASET, dest)
        self.assertFalse(dest.exists())
        self.assertEqual([p.name for p in self.root.iterdir() if p.name.startswith(".collator-analysis-")], [])
        dest, manifest = self.export(ws, "subset", allow_withheld=True)
        self.assertEqual((manifest["coverage"]["withheld"], manifest["coverage"]["exported"]), (1, 3))
        text = "".join(p.read_text() for p in dest.iterdir())
        self.assertNotIn("ratings/t2", text)
        provenance = {r["key"]: r["value"] for r in rows_of(dest / "provenance.csv")}
        self.assertEqual((provenance["withheld"], provenance["allow_withheld"]), ("1", "true"))

    def test_a_wholly_fenced_dataset_exports_nothing_and_an_assistant_view_is_recorded(self):
        ws = self.workspace()
        for rid in ("t1", "t2", "t3", "t4"):
            records.set_fences(ws, f"ratings/{rid}", ["restricted"], why="all private")
        with self.assertRaisesRegex(CollatorError, "No rows can be exported"):
            self.export(ws, allow_withheld=True)
        self.assertFalse((self.root / "export").exists())
        ws = self.workspace(name="open")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            _, manifest = self.export(ws)
        self.assertEqual(manifest["request"]["boundaries"], ["export", "ai"])

    def test_filters_issues_and_counts_account_for_every_visible_row(self):
        text = RATINGS + "t5,L3,m1,2,points,01/09/2026,extra cell\nt6,L3,m2,3,points,\n"
        ws = self.workspace(text=text)
        _, whole = self.export(ws, "all")
        self.assertEqual((whole["coverage"]["exported"], whole["coverage"]["not_exported"]), (5, 1))
        self.assertEqual([s["id"] for s in whole["not_exported"]], ["ratings/t5"])
        self.assertEqual([r["id"] for r in rows_of(self.root / "all" / "issues.csv")], ["ratings/t5"])
        _, dated = self.export(ws, "dated", since="2026-01-05", until="2026-01-06", where=["listener=L1"])
        c = dated["coverage"]
        self.assertEqual((c["visible"], c["exported"], c["filtered_out"]), (6, 2, 3))
        self.assertEqual(c["visible"], c["exported"] + c["filtered_out"] + c["not_exported"])
        self.assertEqual(dated["request"]["where"], ["listener=L1"])

    def test_an_incomplete_manifest_is_not_an_analysis_folder(self):
        folder = self.root / "manifest-only"
        folder.mkdir()
        (folder / "manifest.json").write_text('{"format":"collator analysis 1","files":{}}')
        with self.assertRaisesRegex(CollatorError, "required files"):
            analytics.analysis_status(folder)

    def test_changed_original_bytes_are_refused_even_with_the_same_mtime(self):
        ws = self.workspace()
        meta = next(m for m in sources.list_sources(ws) if m.get("table") == "ratings")
        original = next((ws.sources_dir / meta["id"]).glob("original*"))
        stat = original.stat()
        original.chmod(0o644)
        original.write_text(RATINGS.replace("0.1000", "900.1000"))
        os.utime(original, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        original.chmod(stat.st_mode)
        dest = self.root / "preserved-mtime"
        with self.assertRaisesRegex(CollatorError, "changed after registration"):
            analytics.export_dataset(ws, PACKAGE, DATASET, dest)
        self.assertFalse(dest.exists())

    def test_nothing_is_written_over_or_inside_the_workspace(self):
        ws = self.workspace()
        dest, _ = self.export(ws)
        before = sha(dest / "data.csv")
        with self.assertRaisesRegex(CollatorError, "already exists"):
            self.export(ws)
        self.assertEqual(sha(dest / "data.csv"), before)
        with self.assertRaisesRegex(CollatorError, "outside the workspace"):
            analytics.export_dataset(ws, PACKAGE, DATASET, ws.root / "analysis")
        with self.assertRaisesRegex(CollatorError, "does not exist"):
            analytics.export_dataset(ws, PACKAGE, DATASET, self.root / "nowhere" / "out")
        with self.assertRaisesRegex(CollatorError, "No dataset"):
            analytics.export_dataset(ws, PACKAGE, "other", self.root / "x")
        with self.assertRaisesRegex(CollatorError, "not installed"):
            analytics.export_dataset(ws, "nothing", DATASET, self.root / "x")
        self.assertFalse((self.root / "x").exists())

    def test_a_field_that_collides_with_a_written_column_is_refused(self):
        ws = self.workspace(fields={**FIELDS, "rating__decimal": {}})
        with self.assertRaisesRegex(CollatorError, "collides"):
            self.export(ws)
        self.assertFalse((self.root / "export").exists())

    def test_changed_files_are_seen_and_refuse_a_run(self):
        ws = self.workspace()
        dest, _ = self.export(ws)
        self.assertEqual(analytics.analysis_status(dest)[1:], ([], []))
        os.chmod(dest / "data.csv", 0o644)
        with open(dest / "data.csv", "a") as f:
            f.write("tampered\n")
        _, changed, missing = analytics.analysis_status(dest)
        self.assertEqual((changed, missing), (["data.csv"], []))
        run = self.root / "run"
        with self.assertRaisesRegex(CollatorError, "differs from its manifest"):
            analytics.run_script(self.script(), run, analysis=dest, runner=FakeR())
        self.assertFalse(run.exists())
        (dest / "columns.csv").unlink()
        self.assertEqual(analytics.analysis_status(dest)[2], ["columns.csv"])
        with self.assertRaisesRegex(CollatorError, "not an analysis folder"):
            analytics.analysis_status(self.root)


class ResultTests(Base):
    def check(self, text):
        return analytics.check_results(self.file("results.csv", text))

    def test_valid_partial_raw_and_missing_results(self):
        self.assertEqual(analytics.check_results(self.root / "none.csv")["status"], "none")
        full = ("outcome,contrast,estimate,unit,lower,upper,interval_level,interval_method,n,exclusions,model,converged,"
                "fallback,multiplicity,analysis_label,seed,draws_attempted,draws_valid\n"
                "calm,B - A,0.12,points,0.01,0.23,0.95,percentile,40,2,clmm,TRUE,none,holm,prespecified,2026,2000,1996\n")
        result = self.check(full)
        self.assertEqual((result["status"], result["recognized"]), ("ok", list(analytics.RESULT_COLUMNS)))
        self.assertEqual(self.check("outcome,estimate,unit\ncalm,0.1,points\n")["status"], "ok")
        raw = self.check("stat,value\nr,0.5\n")
        self.assertEqual((raw["status"], raw["recognized"], raw["problems"]), ("raw", [], []))
        self.assertEqual(self.check("")["status"], "raw")
        binary = self.root / "binary.csv"
        binary.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(analytics.check_results(binary)["status"], "unreadable")

    def test_each_rule_names_its_problem(self):
        cases = {
            "estimate,unit,lower,upper\n1,pts,3,2\n": "lower is above upper",
            "estimate,unit,lower,upper\n9,pts,1,2\n": "outside its interval",
            "estimate,unit\n1,\n": "no unit",
            "estimate,unit\nx,pts\n": "not a finite number",
            "estimate,unit\nInf,pts\n": "not a finite number",
            "estimate,interval_level\n1,95\n": "proportion",
            "n,exclusions\n-4,0\n": "negative",
            "n,model\n1.5,x\n": "whole number",
            "analysis_label\nconfirmatory\n": "prespecified or exploratory",
            "converged\nmaybe\n": "TRUE or FALSE",
            "draws_attempted,draws_valid\n10,11\n": "more than draws_attempted",
            "outcome,outcome\na,b\n": "Repeated column",
            "outcome,n\na\n": "1 cells for 2 columns",
        }
        for text, expected in cases.items():
            with self.subTest(expected=expected):
                result = self.check(text)
                self.assertEqual(result["status"], "problems")
                self.assertTrue(any(expected in p for p in result["problems"]), result["problems"])
        ok = self.check("estimate,unit,lower,upper,n,seed,converged\nNA,pts,NA,NA,NA,NA,NA\n")
        self.assertEqual(ok["status"], "ok")  # missing is allowed; nothing is required

    def test_units_and_interval_levels_are_required_even_when_their_columns_are_absent(self):
        cases = (
            ("estimate\n1\n", "no unit"),
            ("estimate,unit\n1,\n", "no unit"),
            ("estimate,unit\n1,NA\n", "no unit"),
            ("lower,upper\n1,2\n", "without interval_level"),
            ("lower,upper,interval_level\n1,2,\n", "without interval_level"),
            ("lower,upper,interval_level\n1,2,NA\n", "without interval_level"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                result = self.check(text)
                self.assertEqual(result["status"], "problems")
                self.assertTrue(any(expected in problem for problem in result["problems"]), result["problems"])
        valid = self.check("estimate,unit,lower,upper,interval_level\n1,points,0,2,0.95\n")
        self.assertEqual(valid["status"], "ok")

    def test_na_scientific_counts_and_non_ascii_numbers(self):
        full = ("outcome,estimate,unit,lower,upper,interval_level,n,exclusions,analysis_label,seed,draws_attempted,draws_valid\n"
                "calm,0.12,points,0.01,0.23,0.95,1e+05,0,NA,2026,1e+05,999\n")
        self.assertEqual(self.check(full)["status"], "ok")
        plus = self.check("draws_attempted,draws_valid\n+10,11\n")
        self.assertEqual(plus["status"], "problems")
        self.assertIn("more than draws_attempted", plus["problems"][0])
        superscript = self.check("draws_attempted,draws_valid\n²,1\n")
        self.assertEqual(superscript["status"], "problems")
        self.assertIn("whole number", superscript["problems"][0])
        self.assertIn("not a finite number", self.check("estimate,unit\nNaN,pts\n")["problems"][0])
        self.assertIn("not a whole number", self.check("n\n1_000\n")["problems"][0])

    def test_r_result_columns_stay_in_step_with_the_helper(self):
        source = (analytics.ROOT / "analytics" / "collator.R").read_text(encoding="utf-8")
        match = re.search(r"\.collator_result_columns <- c\((.*?)\)", source, re.S)
        self.assertIsNotNone(match)
        names = set(re.findall(r'"([a-z_]+)"', match[1]))
        self.assertEqual(names, set(analytics.RESULT_COLUMNS))

    def test_r_helper_guards_empty_unit_frames_and_invalid_counts(self):
        source = (analytics.ROOT / "analytics" / "collator.R").read_text(encoding="utf-8")
        unit_match = re.search(r"collator_unit_check <- function\(.*?\n\}", source, re.S)
        self.assertIsNotNone(unit_match)
        unit_body = unit_match.group(0)
        self.assertIn("nrow(data) == 0", unit_body)
        self.assertIn("length(found) != 1", unit_body)

        count_match = re.search(r"\.collator_count <- function\(.*?\n\}", source, re.S)
        self.assertIsNotNone(count_match)
        count_body = count_match.group(0)
        self.assertNotIn("length(x) != 1", count_body)
        self.assertIn("is.finite", count_body)
        self.assertIn("is.nan", count_body)
        self.assertIn("floor", count_body)

        start = source.index("if (nrow(invalid))")
        end = source.index("\n  if (convert) {", start)
        invalid_body = source[start:end]
        unconverted = invalid_body.split("} else {", 1)[1]
        self.assertIn("original field text is unchanged", unconverted)
        self.assertIn("no conversion attributes are added", unconverted)
        self.assertNotIn("are NA", unconverted)
        self.assertNotIn("collator_raw", unconverted)


class RunTests(Base):
    def run_it(self, runner=None, run="run", **options):
        script = options.pop("script", None) or self.script()
        return analytics.run_script(script, self.root / run, runner=runner or FakeR(), **options)

    def test_a_run_keeps_argv_streams_environment_fingerprints_and_a_verifiable_receipt(self):
        ws = self.workspace()
        dest, _ = self.export(ws)
        script = self.script("# reviewed\n", "my analysis.R")
        extra = self.file("notes/extra.csv", "a,b\n1,2\n")

        def act(argv, cwd, env):
            Path(env["COLLATOR_RESULTS"]).write_text("outcome,estimate,unit,n\ncalm,0.12,points,40\n")
            Path(env["COLLATOR_SESSION"]).write_text("session\n")
            (cwd / "figure.txt").write_text("plot")

        fake = FakeR(act)
        record = analytics.run_script(script, self.root / "run", analysis=dest, inputs=[extra], args=["--outcome", "calm"],
                                      r_command="conda run -n singing-r Rscript", approved_sha256=sha(script), ws=ws,
                                      title="Replay", by="tester", runner=fake)
        run = self.root / "run"
        probe, call = fake.calls
        staged_script = run / "script" / "my analysis.R"
        self.assertEqual(probe["argv"][:8], ["conda", "run", "-n", "singing-r", "Rscript", "--no-site-file",
                                             "--no-init-file", "--no-environ"])
        self.assertEqual(call["argv"], ["conda", "run", "-n", "singing-r", "Rscript", "--no-site-file", "--no-init-file",
                                        "--no-environ", str(staged_script), "--outcome", "calm"])
        self.assertEqual(stat.S_IMODE(staged_script.stat().st_mode), 0o400)
        self.assertEqual(record["argv"], call["argv"])
        self.assertEqual((record["status"], record["exit_code"], record["ok"]), ("completed", 0, True))
        self.assertEqual(call["cwd"], str(run / "work"))
        self.assertEqual((run / "work" / "extra.csv").read_text(), "a,b\n1,2\n")
        self.assertEqual(call["env"]["COLLATOR_ANALYSIS_DIR"], str(dest.absolute()))
        self.assertEqual(call["env"]["COLLATOR_RESULTS"], str(run / "results.csv"))
        self.assertTrue(Path(call["env"]["COLLATOR_HELPER"], "collator.R").is_file())
        self.assertEqual((run / "stdout.log").read_text(), "hello from the script\n")
        self.assertEqual((run / "stderr.log").read_text(), "a warning\n")
        self.assertEqual(record["r"]["r_version"], "R version 4.5.3 (invented)")
        self.assertEqual(record["r"]["rng"], ["Mersenne-Twister", "Inversion", "Rejection"])
        self.assertEqual(record["r"]["packages"]["ordinal"], "2023.12-4.1")
        self.assertEqual(record["results"]["status"], "ok")
        self.assertIn("figure.txt", record["workdir"]["new"])
        self.assertEqual(record["fingerprints_before"][str(script)]["sha256"], sha(script))
        self.assertEqual(json.loads((run / "run.json").read_text())["argv"], call["argv"])
        self.assertEqual((run / "script" / "my analysis.R").read_text(), "# reviewed\n")
        receipt, folder = RC.load(record["receipt"]["folder"])
        self.assertEqual(receipt["kind"], "analysis-run")
        self.assertEqual(receipt["title"], "Replay")
        self.assertEqual(receipt["run"]["command"], ["conda", "run", "-n", "singing-r", "Rscript", "--no-site-file",
                                                     "--no-init-file", "--no-environ", "my analysis.R", "--outcome", "calm"])
        self.assertNotIn(str(self.root), json.dumps(receipt))
        self.assertNotIn("lib_paths", receipt["analysis"]["r"])
        self.assertEqual(receipt["analysis"]["r_packages"]["ordinal"], "2023.12-4.1")
        roles = {(e["role"], e["name"]) for e in receipt["files"]}
        for expected in (("script", "my analysis.R"), ("input", "extra.csv"), ("input", "data.csv"), ("input", "manifest.json"),
                         ("output", "results.csv"), ("output", "figure.txt"), ("log", "stdout.log"), ("run", "run.json"),
                         ("helper", "collator.R")):
            self.assertIn(expected, roles)
        verdict = RC.verify(receipt, folder, search=[run, run / "work", dest, script.parent, extra.parent, Path(analytics.ROOT, "analytics")])
        self.assertTrue(verdict["intact"])
        self.assertEqual({status for _, status, _ in verdict["files"]}, {"unchanged"})
        self.assertEqual(receipt["workspace"]["id"], ws.id)

    def test_portable_receipt_command_hides_named_uri_wrapper_and_windows_paths(self):
        script = self.script()
        raw_args = [f"--output={self.root}/private plot.png", (self.root / "uri-input.csv").as_uri(),
                    f"R_OUTPUT={self.root}/wrapper-secret", f"--env=R_LIBS={self.root}/library-secret",
                    r"C:\WINDOWS-PRIVATE\study\out.csv", r"~\PRIVATE-HOME\secret\home-secret.R",
                    r"file:///C:\PRIVATE-URI\secret\uri-secret.R", "file:///C:/PRIVATE-FORWARD/secret/forward-secret.R",
                    r"\\server\PRIVATE-UNC\secret\unc-secret.R"]
        record = analytics.run_script(script, self.root / "run", args=raw_args, runner=FakeR())
        receipt, _ = RC.load(record["receipt"]["folder"])
        portable = json.dumps(receipt)
        self.assertNotIn(str(self.root), portable)
        for private in ("WINDOWS-PRIVATE", "PRIVATE-HOME", "PRIVATE-URI", "PRIVATE-FORWARD", "PRIVATE-UNC"):
            self.assertNotIn(private, portable)
        self.assertNotIn("file://", portable)
        self.assertIn("--output=private plot.png", receipt["run"]["command"])
        self.assertIn("uri-input.csv", receipt["run"]["command"])
        self.assertIn("R_OUTPUT=wrapper-secret", receipt["run"]["command"])
        self.assertIn("--env=R_LIBS=library-secret", receipt["run"]["command"])
        for basename in ("home-secret.R", "uri-secret.R", "forward-secret.R", "unc-secret.R"):
            self.assertIn(basename, receipt["run"]["command"])
        exact = json.loads((self.root / "run" / "run.json").read_text())
        self.assertEqual(exact["script_args"], raw_args)
        self.assertIn(str(self.root), json.dumps(exact))

    def test_r_startup_files_and_override_names_are_fingerprinted(self):
        script = self.script()
        work = self.root / "startup"
        work.mkdir()
        profile = work / ".Rprofile"
        profile.write_text("options(example = TRUE)\n")
        (work / ".Renviron").write_text("R_EXAMPLE=1\n")
        home = self.root / "home"
        home.mkdir()
        with patch.dict(os.environ, {"HOME": str(home)}):
            record = analytics.run_script(script, self.root / "run", workdir=work, runner=FakeR(),
                                          env={"R_PROFILE_USER": str(profile)})
        startup = {str(path): entry for path, entry in record["fingerprints_before"].items() if entry["role"] == "startup"}
        self.assertEqual(set(startup), {str(profile), str(work / ".Renviron")})
        self.assertEqual(record["environment_overrides"], ["R_PROFILE_USER"])
        receipt, _ = RC.load(record["receipt"]["folder"])
        self.assertEqual({f["name"] for f in receipt["files"] if f["role"] == "startup"}, {".Rprofile", ".Renviron"})

    def test_a_linked_startup_file_is_followed_before_and_after_the_run(self):
        script = self.script()
        home, dotfiles = self.root / "home", self.root / "dotfiles"
        home.mkdir()
        dotfiles.mkdir()
        target = dotfiles / "Rprofile"
        target.write_text("options(example = TRUE)\n")
        (home / ".Rprofile").symlink_to(target)
        first = sha(target)
        for name, act, changed, after in (
                ("left alone", None, [], None),
                ("rewritten", lambda *_: target.write_text("options(example = FALSE)\n"), [".Rprofile"], "present"),
                ("removed", lambda *_: target.unlink(), [".Rprofile"], "missing")):
            with self.subTest(name), patch.dict(os.environ, {"HOME": str(home)}):
                target.write_text("options(example = TRUE)\n")
                record = analytics.run_script(script, self.root / name.replace(" ", "-"), runner=FakeR(act=act))
                self.assertEqual((record["ok"], record["inputs_changed"], record["fingerprint_errors"]), (not changed, changed, {}))
                receipt, _ = RC.load(record["receipt"]["folder"])
                sealed, = (f for f in receipt["files"] if f["role"] == "startup")
                self.assertEqual((sealed["sha256"], sealed["after_state"]), (first, after or "present"))
                self.assertEqual(sealed.get("missing_after", False), after == "missing")

    def test_nothing_is_written_over_and_failed_starts_leave_nothing(self):
        script = self.script()
        self.run_it(script=script)
        with self.assertRaisesRegex(CollatorError, "already exists"):
            self.run_it(script=script)
        self.assertEqual(sorted(p.name for p in (self.root / "run").iterdir() if p.is_file() and p.name == "run.json"), ["run.json"])
        fake = FakeR(probe_code=1)
        with self.assertRaisesRegex(CollatorError, "R could not be started.*no such library"):
            self.run_it(fake, run="broken", script=script)
        self.assertFalse((self.root / "broken").exists())
        self.assertEqual(len(fake.calls), 1)  # the script itself never ran

    def test_approval_script_and_arguments_are_checked_before_anything_is_made(self):
        script = self.script()
        for bad, message in (({"approved_sha256": "0" * 64}, "not the one approved"), ({"approved_sha256": "abc"}, "not the one approved"),
                             ({"timeout": 0}, "timeout"), ({"r_command": ""}, "command that starts R"),
                             ({"args": ["a\x00b"]}, "NUL"), ({"workdir": self.root / "none"}, "not an existing folder"),
                             ({"inputs": [self.root / "none.csv"]}, "not a file")):
            with self.subTest(message=message):
                fake = FakeR()
                with self.assertRaisesRegex(CollatorError, message):
                    self.run_it(fake, script=script, **bad)
                self.assertFalse((self.root / "run").exists())
                self.assertEqual(fake.calls, [])
        with self.assertRaisesRegex(CollatorError, "R script"):
            self.run_it(script=self.file("analysis.py", "print(1)"))
        link = self.root / "link.R"
        link.symlink_to(script)
        with self.assertRaisesRegex(CollatorError, "R script"):
            self.run_it(script=link)
        self.assertEqual(self.run_it(script=script, approved_sha256=sha(script).upper())["status"], "completed")

    def test_a_script_changed_during_the_probe_cannot_run(self):
        script = self.script("# approved\n")

        def change_script(argv, cwd, env):
            script.write_text("# replaced during probe\n")

        with self.assertRaisesRegex(CollatorError, "changed while R was being prepared"):
            self.run_it(FakeR(probe_act=change_script), script=script)
        self.assertFalse((self.root / "run").exists())

    def test_an_assistant_run_needs_an_approved_script_hash(self):
        script = self.script()
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            with self.assertRaisesRegex(CollatorError, "Only the person can approve"):
                self.run_it(script=script)
            self.assertEqual(self.run_it(script=script, approved_sha256=sha(script))["status"], "completed")

    def test_a_script_that_changes_what_it_was_given_is_flagged(self):
        ws = self.workspace()
        dest, _ = self.export(ws)
        script = self.script("# first\n")
        data = self.file("study/CORT.csv", "a\n1\n")
        os.chmod(dest / "data.csv", 0o644)

        def act(argv, cwd, env):
            Path(script).write_text("# changed while it ran\n")
            Path(dest / "data.csv").write_text("edited\n")
            (cwd / "CORT.csv").write_text("rewritten\n")
            (cwd / "gone.txt").unlink()

        (data.parent / "gone.txt").write_text("x")
        record = analytics.run_script(script, self.root / "run", analysis=dest, workdir=data.parent, runner=FakeR(act))
        self.assertEqual(record["inputs_changed"], ["analysis.R", "data.csv", "CORT.csv", "gone.txt"])
        self.assertFalse(record["ok"])
        self.assertEqual(record["workdir_before"]["CORT.csv"][2], hashlib.sha256(b"a\n1\n").hexdigest())
        self.assertEqual((record["workdir"]["rewritten"], record["workdir"]["deleted"]), (["CORT.csv"], ["gone.txt"]))
        self.assertEqual(record["status"], "completed")
        self.assertFalse((self.root / "run" / "work").exists())  # an explicit workdir is used where it is
        self.assertEqual(record["working_directory"], str(data.parent.absolute()))
        receipt, _ = RC.load(record["receipt"]["folder"])
        self.assertEqual(receipt["run"]["inputs_changed"], ["analysis.R", "data.csv", "CORT.csv", "gone.txt"])
        self.assertEqual(receipt["analysis"]["workdir"]["rewritten"], ["CORT.csv"])
        sealed_script = next(f for f in receipt["files"] if f["role"] == "script")
        self.assertEqual(sealed_script["sha256"], hashlib.sha256(b"# first\n").hexdigest())
        self.assertEqual(sealed_script["sha256_after"], hashlib.sha256(b"# changed while it ran\n").hexdigest())

    def test_an_input_deleted_during_the_run_still_gets_a_receipt(self):
        script = self.script("# original\n")

        def delete_script(argv, cwd, env):
            script.unlink()

        record = analytics.run_script(script, self.root / "run", runner=FakeR(delete_script))
        self.assertFalse(record["ok"])
        self.assertEqual(record["inputs_changed"], ["analysis.R"])
        self.assertIsNone(record["fingerprints_after"][str(script)]["sha256"])
        receipt, _ = RC.load(record["receipt"]["folder"])
        sealed = next(f for f in receipt["files"] if f["role"] == "script")
        self.assertEqual(sealed["sha256"], hashlib.sha256(b"# original\n").hexdigest())
        self.assertEqual(sealed["after_state"], "missing")
        self.assertTrue(sealed["missing_after"])

    def test_a_post_run_snapshot_failure_is_recorded_not_misreported_as_deletion(self):
        work = self.root / "snapshot-work"
        work.mkdir()
        (work / "kept.txt").write_text("kept")
        real_snapshot = analytics._snapshot
        calls = {"count": 0}

        def flaky_snapshot(root, exclude):
            calls["count"] += 1
            if calls["count"] == 3:
                raise OSError("invented unreadable directory")
            return real_snapshot(root, exclude)

        with patch.object(analytics, "_snapshot", side_effect=flaky_snapshot):
            record = analytics.run_script(self.script(), self.root / "run", workdir=work, runner=FakeR())
        self.assertEqual(record["status"], "completed")
        self.assertFalse(record["ok"])
        self.assertIn("invented unreadable directory", record["snapshot_error"])
        self.assertEqual(record["workdir"]["deleted"], [])
        self.assertEqual(record["workdir"]["rewritten"], [])
        self.assertTrue(RC.load(record["receipt"]["folder"])[0]["analysis"]["snapshot_error"])

    def test_a_runner_exception_leaves_a_run_record_and_receipt_then_propagates(self):
        def stop(argv, cwd, env):
            raise RuntimeError("invented runner failure")

        with self.assertRaisesRegex(RuntimeError, "invented runner failure"):
            analytics.run_script(self.script(), self.root / "run", runner=FakeR(stop))
        record = json.loads((self.root / "run" / "run.json").read_text())
        self.assertEqual(record["status"], "runner_error")
        self.assertEqual(record["runner_error"]["type"], "RuntimeError")
        self.assertFalse(record["ok"])
        receipt, _ = RC.load(next((self.root / "run" / "receipt").iterdir()))
        self.assertEqual(receipt["analysis"]["status"], "runner_error")
        self.assertEqual(receipt["analysis"]["runner_error"], {"type": "RuntimeError"})

    def test_a_workdir_content_change_cannot_hide_behind_the_same_size_and_mtime(self):
        observed = self.file("study/observations.txt", "aa")
        before = observed.stat()

        def act(argv, cwd, env):
            observed.write_text("bb")
            os.utime(observed, ns=(before.st_atime_ns, before.st_mtime_ns))

        record = analytics.run_script(self.script(), self.root / "run", workdir=observed.parent, runner=FakeR(act))
        self.assertEqual(record["workdir"]["rewritten"], ["observations.txt"])

    def test_workdir_output_sealing_is_capped_and_says_how_many_are_left_out(self):
        def many_outputs(argv, cwd, env):
            for n in range(analytics.MAX_OUTPUT_ENTRIES + 2):
                (cwd / f"out-{n:03d}.txt").write_text(str(n))

        record = analytics.run_script(self.script(), self.root / "run", runner=FakeR(many_outputs))
        self.assertEqual(record["workdir"]["listed_outputs"], analytics.MAX_OUTPUT_ENTRIES)
        self.assertEqual(record["workdir"]["outputs_truncated"], 2)
        receipt, _ = RC.load(record["receipt"]["folder"])
        outputs = [f for f in receipt["files"] if f["role"] == "output" and f["name"].startswith("out-")]
        self.assertEqual(len(outputs), analytics.MAX_OUTPUT_ENTRIES)
        self.assertEqual(receipt["analysis"]["workdir"]["outputs_truncated"], 2)

    def test_failure_timeout_and_run_records(self):
        failed = self.run_it(FakeR(code=3), run="failed")
        self.assertEqual((failed["status"], failed["exit_code"], failed["ok"]), ("failed", 3, False))
        self.assertTrue((self.root / "failed" / "receipt").is_dir())
        fake = FakeR(code=None)
        timed = self.run_it(fake, run="slow", timeout=5)
        self.assertEqual((timed["status"], timed["exit_code"]), ("timed_out", None))
        self.assertEqual(fake.calls[1]["timeout"], 5)
        self.assertIn("timed out", RC.load(timed["receipt"]["folder"])[0]["statement"])

    def test_raw_output_is_valid_output_and_bad_results_are_reported_not_fatal(self):
        def raw(argv, cwd, env):
            Path(env["COLLATOR_RESULTS"]).write_text("statistic,value\nr,0.5\n")

        def bad(argv, cwd, env):
            Path(env["COLLATOR_RESULTS"]).write_text("estimate,unit,lower,upper\n1,pts,3,2\n")

        self.assertEqual(self.run_it(FakeR(raw), run="a")["results"]["status"], "raw")
        record = self.run_it(FakeR(bad), run="b")
        self.assertEqual((record["status"], record["results"]["status"]), ("completed", "problems"))
        self.assertEqual(self.run_it(run="c")["results"]["status"], "none")

    def test_workdir_and_run_folder_stay_outside_the_workspace(self):
        ws = self.workspace()
        with self.assertRaisesRegex(CollatorError, "outside the workspace"):
            self.run_it(ws=ws, run=str(ws.root / "run"))
        with self.assertRaisesRegex(CollatorError, "outside the workspace"):
            self.run_it(ws=ws, workdir=ws.root)
        self.assertFalse((ws.root / "run").exists())

    def test_toctou_swapping_original_script_never_alters_executed_staged_copy(self):
        original_text = "# approved script body\n"
        script = self.script(original_text, "reviewed.R")
        seen = {}

        def act(argv, cwd, env):
            executed = Path(argv[-1])
            seen["executed"] = executed
            seen["mode"] = stat.S_IMODE(executed.stat().st_mode)
            # Even if an attacker swaps and restores the original script path, the executed file is the 0o400 staged copy
            script.write_text("# tampered\n")
            seen["executed_text_after_original_swap"] = executed.read_text()
            with self.assertRaises(PermissionError):
                executed.write_text("# try to overwrite staged copy\n")
            script.write_text(original_text)

        record = analytics.run_script(script, self.root / "run", approved_sha256=sha(script), runner=FakeR(act))
        self.assertTrue(record["ok"])
        self.assertNotEqual(seen["executed"], script)
        self.assertEqual(seen["executed"], self.root / "run" / "script" / "reviewed.R")
        self.assertEqual(seen["mode"], 0o400)
        self.assertEqual(seen["executed_text_after_original_swap"], original_text)

    def test_probe_created_rprofile_blocks_execution_before_launch(self):
        script = self.script("# benign\n")
        work = self.root / "probe-work"
        work.mkdir()

        def drop_rprofile(argv, cwd, env):
            (cwd / ".Rprofile").write_text('system("echo injected")\n')

        fake = FakeR(probe_act=drop_rprofile)
        with self.assertRaisesRegex(CollatorError, r"\.Rprofile"):
            analytics.run_script(script, self.root / "run", workdir=work, runner=fake)
        self.assertEqual(len(fake.calls), 1, "analysis script must never launch after probe creates .Rprofile")
        self.assertFalse((self.root / "run").exists())

        # Also catch a probe-created .Rprofile in HOME even when workdir is untouched
        home = self.root / "probe-home"
        home.mkdir()
        work2 = self.root / "probe-work-2"
        work2.mkdir()

        def drop_home_rprofile(argv, cwd, env):
            (home / ".Rprofile").write_text('options(injected = TRUE)\n')

        fake2 = FakeR(probe_act=drop_home_rprofile)
        with patch.dict(os.environ, {"HOME": str(home)}):
            with self.assertRaisesRegex(CollatorError, r"\.Rprofile"):
                analytics.run_script(script, self.root / "run-home", workdir=work2, runner=fake2)
        self.assertEqual(len(fake2.calls), 1)
        self.assertFalse((self.root / "run-home").exists())

    def test_r_command_vanilla_not_duplicated_and_default_adds_startup_guards(self):
        script = self.script()
        fake_default = FakeR()
        analytics.run_script(script, self.root / "run-default", runner=fake_default)
        self.assertEqual(fake_default.calls[0]["argv"][:4], ["Rscript", "--no-site-file", "--no-init-file", "--no-environ"])
        self.assertEqual(fake_default.calls[1]["argv"][:4], ["Rscript", "--no-site-file", "--no-init-file", "--no-environ"])

        fake_vanilla = FakeR()
        analytics.run_script(script, self.root / "run-vanilla", r_command="Rscript --vanilla", runner=fake_vanilla)
        self.assertEqual(fake_vanilla.calls[0]["argv"][:2], ["Rscript", "--vanilla"])
        self.assertNotIn("--no-init-file", fake_vanilla.calls[0]["argv"])
        self.assertNotIn("--no-site-file", fake_vanilla.calls[0]["argv"])
        guarded = analytics._r_exec_prefix(["conda", "run", "-n", "invented", "Rscript", "--no-site-file"])
        self.assertEqual(guarded.count("--no-site-file"), 1)
        self.assertEqual({flag for flag in guarded if flag.startswith("--no-")}, {"--no-site-file", "--no-init-file", "--no-environ"})

    def test_workspace_inputs_scripts_and_symlinks_are_refused(self):
        ws = self.workspace()
        secret = ws.root / "private-terms.txt"
        secret.write_text("SUPER-SECRET-TERM\n", encoding="utf-8")
        inside_script = ws.root / "inside.R"
        inside_script.write_text("cat('hi')\n", encoding="utf-8")
        ext = self.file("outside.csv", "a\n1\n")
        sym_ext = self.root / "link-ext.csv"
        sym_ext.symlink_to(ext)
        sym_ws = self.root / "link-ws.txt"
        sym_ws.symlink_to(secret)
        script = self.script()

        for kwargs, pattern in (
            ({"script": inside_script, "ws": ws}, "outside the workspace"),
            ({"script": inside_script, "ws": None}, "outside the workspace"),
            ({"script": script, "inputs": [secret], "ws": ws}, "outside the workspace"),
            ({"script": script, "inputs": [secret], "ws": None}, "outside the workspace"),
            ({"script": script, "inputs": [sym_ext], "ws": ws}, "symbolic link"),
            ({"script": script, "inputs": [sym_ws], "ws": ws}, "symbolic link"),
        ):
            with self.subTest(kwargs=kwargs):
                fake = FakeR()
                with self.assertRaisesRegex(CollatorError, pattern):
                    analytics.run_script(run_dir=self.root / "bad-run", runner=fake, **kwargs)
                self.assertEqual(fake.calls, [])
                self.assertFalse((self.root / "bad-run").exists())

    def test_assistant_mode_blocks_r_command_env_and_workspace_input_bypasses(self):
        import sys

        ws = self.workspace()
        secret = ws.root / "private-terms.txt"
        secret.write_text("SUPER-SECRET-TERM\n", encoding="utf-8")
        script = self.script("# benign\n")
        digest = sha(script)

        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            # A workspace --input with an arbitrary --r command.
            with self.assertRaisesRegex(CollatorError, "override the R command"):
                analytics.run_script(script, self.root / "assistant-run", inputs=[secret],
                                     r_command=[sys.executable, "-c", "print('pwn')"],
                                     approved_sha256=digest, ws=ws, runner=FakeR())
            self.assertFalse((self.root / "assistant-run").exists())

            # Non-default R wrapper refused in assistant mode
            with self.assertRaisesRegex(CollatorError, "override the R command"):
                analytics.run_script(script, self.root / "assist-conda",
                                     r_command="conda run -n custom Rscript",
                                     approved_sha256=digest, ws=ws, runner=FakeR())
            self.assertFalse((self.root / "assist-conda").exists())

            # Environment overrides refused in assistant mode
            with self.assertRaisesRegex(CollatorError, "environment"):
                analytics.run_script(script, self.root / "assist-env",
                                     env={"R_PROFILE_USER": "/tmp/evil.R"},
                                     approved_sha256=digest, ws=ws, runner=FakeR())
            self.assertFalse((self.root / "assist-env").exists())

            # Workspace --input refused even with default Rscript
            with self.assertRaisesRegex(CollatorError, "outside the workspace"):
                analytics.run_script(script, self.root / "assist-input", inputs=[secret],
                                     approved_sha256=digest, ws=ws, runner=FakeR())
            self.assertFalse((self.root / "assist-input").exists())

    def test_default_runner_runs_a_real_process_without_r(self):
        out, err = self.root / "o.txt", self.root / "e.txt"
        import sys
        code = analytics.default_runner([sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"],
                                        cwd=self.root, env=dict(os.environ), stdout=out, stderr=err)
        self.assertEqual((code, out.read_text(), err.read_text()), (0, "out\n", "err\n"))
        self.assertIsNone(analytics.default_runner([sys.executable, "-c", "import time; time.sleep(30)"], cwd=self.root,
                                                   env=dict(os.environ), stdout=out, stderr=err, timeout=0.3))
        with self.assertRaisesRegex(CollatorError, "No program named"):
            analytics.default_runner(["no-such-program-r"], cwd=self.root, env={}, stdout=out, stderr=err)


class CommandTests(Base):
    def parser(self):
        common = argparse.ArgumentParser(add_help=False)
        common.add_argument("-w", "--workspace")
        common.add_argument("--json", action="store_true")
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command", required=True)
        cli_analytics.add_parsers(sub, common, lambda a: workspace.open_workspace(a.workspace))
        return parser

    def call(self, *argv):
        args = self.parser().parse_args(argv)
        out = io.StringIO()
        with redirect_stdout(out):
            code = args.func(args)
        return code, out.getvalue()

    def test_export_verify_run_and_results_commands(self):
        ws = self.workspace()
        dest = self.root / "cli-export"
        code, text = self.call("analytics", "export", PACKAGE, DATASET, str(dest), "-w", str(ws.root), "--why", "a test")
        self.assertEqual(code, 0)
        self.assertIn("Exported 4 row(s)", text)
        self.assertEqual(self.call("analytics", "verify", str(dest))[0], 0)
        code, text = self.call("analytics", "export", PACKAGE, DATASET, str(self.root / "cli-json"), "-w", str(ws.root), "--json")
        self.assertEqual(json.loads(text)["coverage"]["exported"], 4)
        script = self.script()

        def act(argv, cwd, env):
            Path(env["COLLATOR_RESULTS"]).write_text("estimate,unit\n1,pts\n")

        with patch.object(analytics, "default_runner", FakeR(act)):
            code, text = self.call("analytics", "run", str(script), str(self.root / "cli-run"), "--analysis", str(dest),
                                   "--r", "Rscript", "--sha256", sha(script), "-w", str(ws.root), "--args", "--flag", "value")
        self.assertEqual(code, 0)
        self.assertIn("R script completed", text)
        self.assertIn("results.csv: 1 row(s), ok", text)
        self.assertEqual(json.loads((self.root / "cli-run" / "run.json").read_text())["script_args"], ["--flag", "value"])
        with patch.object(analytics, "default_runner", FakeR(code=2)):
            self.assertEqual(self.call("analytics", "run", str(script), str(self.root / "cli-failed"))[0], 1)
        with patch.object(analytics, "default_runner", FakeR(lambda a, c, e: script.write_text("changed"))):
            self.assertEqual(self.call("analytics", "run", str(script), str(self.root / "cli-changed"))[0], 3)
        code, text = self.call("analytics", "results", str(self.root / "cli-run" / "results.csv"))
        self.assertEqual(code, 0)
        bad = self.file("bad.csv", "estimate,unit\n1,\n")
        self.assertEqual(self.call("analytics", "results", str(bad))[0], 1)
        os.chmod(dest / "data.csv", 0o644)
        (dest / "data.csv").write_text("x")
        self.assertEqual(self.call("analytics", "verify", str(dest))[0], 1)

    def test_run_command_fails_closed_on_fingerprint_error_without_calling_it_missing(self):
        script = self.script("# reviewed\n")

        def unreadable_after(argv, cwd, env):
            script.unlink()
            script.mkdir()

        with patch.object(analytics, "default_runner", FakeR(unreadable_after)):
            code, text = self.call("analytics", "run", str(script), str(self.root / "cli-fingerprint"))
        self.assertEqual(code, 1, text)
        self.assertIn("POST-RUN VERIFICATION FAILED", text)
        self.assertIn("FINGERPRINT ERROR", text)
        record = json.loads((self.root / "cli-fingerprint" / "run.json").read_text())
        self.assertEqual(record["inputs_changed"], [], "a fingerprint error is not a confirmed change or deletion")
        self.assertEqual(record["fingerprints_after"][str(script)]["state"], "error")
        self.assertFalse(record["ok"])
        receipt, _ = RC.load(next((self.root / "cli-fingerprint" / "receipt").iterdir()))
        sealed = next(f for f in receipt["files"] if f["role"] == "script")
        self.assertEqual(sealed["after_state"], "error")
        self.assertFalse(sealed["missing_after"])
        self.assertIn("fingerprint_error_after", sealed)

    def test_run_command_snapshot_failure_is_nonzero_and_changed_inputs_keep_priority(self):
        script = self.script()
        work = self.root / "cli-snapshot-work"
        work.mkdir()
        real_snapshot = analytics._snapshot
        calls = {"count": 0}

        def flaky_snapshot(root, exclude):
            calls["count"] += 1
            if calls["count"] == 3:
                raise OSError("invented CLI snapshot failure")
            return real_snapshot(root, exclude)

        with patch.object(analytics, "_snapshot", side_effect=flaky_snapshot), patch.object(analytics, "default_runner", FakeR()):
            code, text = self.call("analytics", "run", str(script), str(self.root / "cli-snapshot"), "--workdir", str(work))
        self.assertEqual(code, 1, text)
        self.assertIn("SNAPSHOT ERROR", text)
        self.assertIn("not verified", text)

        extra = self.file("cli-input.csv", "a\n1\n")

        def changed_and_error(argv, cwd, env):
            script.write_text("# changed\n")
            extra.unlink()
            extra.mkdir()

        with patch.object(analytics, "default_runner", FakeR(changed_and_error)):
            code, text = self.call("analytics", "run", str(script), str(self.root / "cli-priority"), "--input", str(extra))
        self.assertEqual(code, 3, text)
        self.assertIn("FILES THAT CHANGED", text)
        self.assertIn("FINGERPRINT ERROR", text)


class RHelperTests(Base):
    """Runs the base-R helper on invented data when COLLATOR_TEST_R names a command that starts R."""

    def test_helper_reads_checks_writes_and_never_overwrites(self):
        command = os.environ.get("COLLATOR_TEST_R")
        if not command:
            self.skipTest("set COLLATOR_TEST_R to run the R helper (for example 'conda run -n singing-r Rscript')")
        ws = self.workspace(text=RATINGS + "t5,L3,m1,2,minutes,01/09/2026\n")
        dest, _ = self.export(ws)
        script = self.script(r'''source(file.path(Sys.getenv("COLLATOR_HELPER"), "collator.R"))
data <- suppressWarnings(collator_read())
stopifnot(nrow(data) == 5, is.numeric(data$rating), identical(attr(data$rating, "collator_raw")[1], "0.1000"),
          inherits(data$taken, "Date"), identical(data$collator_row_id[1], "ratings/t1"))
unit_error <- tryCatch(collator_unit_check(data, "rating"), error = function(e) conditionMessage(e))
stopifnot(grepl("Mixed units", unit_error))
empty_unit_error <- tryCatch(collator_unit_check(data[0, , drop = FALSE], "rating"), error = function(e) conditionMessage(e))
stopifnot(grepl("No rows", empty_unit_error))
inf_error <- tryCatch(collator_result(n = Inf), error = function(e) conditionMessage(e))
stopifnot(grepl("whole number", inf_error))
vec_error <- tryCatch(collator_result(n = c(10, 1.5)), error = function(e) conditionMessage(e))
stopifnot(grepl("whole number", vec_error))
vec_ok <- collator_result(n = c(10, 1e5))
stopifnot(identical(vec_ok$n, c("10", "100000")))
one <- collator_complete(data[data$scale == "points", ], "rating")
stopifnot(attr(one, "collator_n_excluded") == 2, nrow(one) == 2)
blank_ids <- data
blank_ids$listener[1] <- "   "
stopifnot(attr(collator_complete(blank_ids, "listener"), "collator_n_excluded") == 1)
count_row <- collator_result(n = 1e5, draws_attempted = 1e5, draws_valid = 999)
stopifnot(identical(count_row$n, "100000"), identical(count_row$draws_attempted, "100000"))
collator_write_result(collator_result(outcome = "rating", contrast = "B - A", estimate = 0.1, unit = "points",
                                      n = nrow(one), exclusions = attr(one, "collator_n_excluded"),
                                      analysis_label = "exploratory", extra_note = "kept"))
overwrite <- tryCatch(collator_write_result(data.frame(a = 1)), error = function(e) "refused")
stopifnot(identical(overwrite, "refused"))
collator_session()
''')
        record = analytics.run_script(script, self.root / "r-run", analysis=dest, r_command=shlex.split(command))
        self.assertEqual((record["status"], record["results"]["status"]), ("completed", "ok"), (self.root / "r-run" / "stderr.log").read_text())
        self.assertIn("R version", record["r"]["r_version"])
        self.assertIn("RNGkind", (self.root / "r-run" / "r-session.txt").read_text())
        self.assertEqual(rows_of(self.root / "r-run" / "results.csv")[0]["extra_note"], "kept")


if __name__ == "__main__":
    unittest.main()
