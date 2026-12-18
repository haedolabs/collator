"""Commands for the R analytics bridge.

    collator analytics export PACKAGE DATASET FOLDER [--where F=V] [--since D] [--until D] [--allow-withheld] [--why ...]
    collator analytics run SCRIPT RUN_FOLDER [--analysis FOLDER] [--workdir FOLDER] [--input FILE] [--r "conda run -n env Rscript"]
                           [--sha256 HEX] [--timeout SECONDS] [--args script arguments]
    collator analytics verify FOLDER
    collator analytics results FILE

Only a script the person has reviewed should run: a child process is not a sandbox. The parts are in collator/analytics.py,
the R helper in analytics/collator.R, and the guide in docs/ANALYTICS.md.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from . import analytics as AN
from . import workspace as W
from .out import emit


def _workspace_or_none(a):
    root = a.workspace or W.find_workspace()
    return W.open_workspace(root) if root else None


def cmd_export(ws, a) -> int:
    manifest = AN.export_dataset(ws, a.package, a.dataset, a.folder, where=a.where, since=a.since, until=a.until,
                                 allow_withheld=a.allow_withheld, why=a.why, by=getattr(a, "by", None))
    if emit(a, manifest):
        return 0
    c = manifest["coverage"]
    print(f"Exported {c['exported']} row(s) of {a.package}/{a.dataset} to {Path(a.folder).expanduser()}.")
    print(f"  Visible {c['visible']}; filtered out {c['filtered_out']}; not placed in data.csv {c['not_exported']} (issues.csv); "
          f"with problems {c['with_problems']}.")
    if c["withheld"]:
        print(f"  {c['withheld']} row(s) fenced from export are NOT in it: an analysis of this folder rests on a subset.")
    print("  Nothing was aggregated or dropped for being missing. manifest.json holds the fingerprints.")
    return 0


def cmd_run(a) -> int:
    ws = _workspace_or_none(a)
    script_args = list(a.script_args or [])
    record = AN.run_script(a.script, a.run_folder, analysis=a.analysis, workdir=a.workdir, inputs=a.input or [],
                           args=script_args, r_command=a.r if a.r is not None else "Rscript", approved_sha256=a.sha256, ws=ws, title=a.title,
                           by=a.by, timeout=a.timeout)
    if emit(a, record):
        pass
    else:
        code = "" if record["exit_code"] is None else f", exit code {record['exit_code']}"
        print(f"R script {record['status'].replace('_', ' ')}{code} in {record['seconds']} s: {a.run_folder}")
        if not record["ok"]:
            print("  POST-RUN VERIFICATION FAILED: this run is not verified.")
        if record.get("snapshot_error"):
            print(f"  SNAPSHOT ERROR: {record['snapshot_error']}")
        for path, error in (record.get("fingerprint_errors") or {}).items():
            print(f"  FINGERPRINT ERROR for {Path(path).name}: {error}")
        print(f"  R: {record['r'].get('r_version', 'version not reported')}; RNG {', '.join(record['r'].get('rng', [])) or 'not reported'}.")
        print("  Output: stdout.log, stderr.log" + (", results.csv" if record["results"]["status"] != "none" else "") + ".")
        results = record["results"]
        if results["status"] in ("ok", "problems", "raw"):
            print(f"  results.csv: {results['rows']} row(s), {results['status']}"
                  + (f" ({len(results['recognized'])} contract column(s))" if results["recognized"] else "") + ".")
        for problem in results["problems"][:10]:
            print(f"  results.csv: {problem}")
        if record["inputs_changed"]:
            print(f"  FILES THAT CHANGED WHILE IT RAN: {', '.join(record['inputs_changed'])}.")
        if record["workdir"]["rewritten"] or record["workdir"]["deleted"]:
            print(f"  It rewrote {len(record['workdir']['rewritten'])} and deleted {len(record['workdir']['deleted'])} existing file(s) "
                  "in the working directory.")
        print(f"  Receipt {record['receipt']['id']}: {record['receipt']['seal']}")
    if record["inputs_changed"]:
        return 3
    return 0 if record["ok"] else 1


def cmd_verify(a) -> int:
    manifest, changed, missing = AN.analysis_status(a.folder)
    data = {"folder": str(a.folder), "intact": not (changed or missing), "changed": changed, "missing": missing,
            "package": manifest["package"], "dataset": manifest["dataset"], "coverage": manifest["coverage"]}
    if not emit(a, data):
        print(("Unchanged since it was exported." if data["intact"] else "DIFFERS FROM ITS MANIFEST.")
              + (f" Changed: {', '.join(changed)}." if changed else "") + (f" Missing: {', '.join(missing)}." if missing else ""))
    return 0 if data["intact"] else 1


def cmd_results(a) -> int:
    result = AN.check_results(a.file)
    if not emit(a, result):
        print(f"{a.file}: {result['status']}, {result['rows']} row(s)"
              + (f"; contract columns: {', '.join(result['recognized'])}" if result["recognized"] else "") + ".")
        for problem in result["problems"]:
            print(f"  {problem}")
    return 0 if result["status"] in ("ok", "raw") else 1


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("analytics", help="hand a dataset to a reviewed R script and keep a receipt of the run")
    actions = group.add_subparsers(dest="action", required=True)

    p = actions.add_parser("export", parents=[common], help="write a new analysis folder from a package dataset's rows")
    p.add_argument("package")
    p.add_argument("dataset")
    p.add_argument("folder", help="a new folder, outside the workspace")
    p.add_argument("--where", action="append", default=[], help="FIELD=VALUE or FIELD~TEXT; repeat to combine")
    p.add_argument("--since", metavar="YYYY-MM-DD")
    p.add_argument("--until", metavar="YYYY-MM-DD")
    p.add_argument("--allow-withheld", action="store_true",
                   help="export the rows that are not fenced even though some are; the count goes in the manifest")
    p.add_argument("--why", help="why this analysis folder is made")
    p.add_argument("--by", help="who is exporting (default: COLLATOR_BY, or your user name)")
    p.set_defaults(func=lambda a: cmd_export(workspace_of(a), a))

    p = actions.add_parser("run", parents=[common], help="run a reviewed R script in a new run folder, with a receipt")
    p.add_argument("script", help="the reviewed .R script")
    p.add_argument("run_folder", help="a new folder for the logs, results, and receipt")
    p.add_argument("--analysis", metavar="FOLDER", help="an analysis folder from 'analytics export'; its fingerprints are checked first")
    p.add_argument("--workdir", metavar="FOLDER", help="an existing working directory (default: a new work folder in the run, with the --input files copied in)")
    p.add_argument("--input", action="append", metavar="FILE", help="a file the script reads; repeat for more")
    p.add_argument("--r", metavar="COMMAND", help="the command that starts R, such as 'conda run -n singing-r Rscript' (default: Rscript)")
    p.add_argument("--sha256", metavar="HEX", help="the SHA-256 of the script you reviewed; the run is refused if it differs")
    p.add_argument("--timeout", type=float, metavar="SECONDS")
    p.add_argument("--title")
    p.add_argument("--by", help="who is running it (default: COLLATOR_BY, or your user name)")
    p.add_argument("--args", dest="script_args", nargs=argparse.REMAINDER, default=[],
                   help="last: everything after it goes to the script as its arguments")
    p.set_defaults(func=cmd_run)

    p = actions.add_parser("verify", parents=[common], help="check an analysis folder against its manifest")
    p.add_argument("folder")
    p.set_defaults(func=cmd_verify)

    p = actions.add_parser("results", parents=[common], help="check a results.csv against the result contract")
    p.add_argument("file")
    p.set_defaults(func=cmd_results)
