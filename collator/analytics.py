"""The R analytics bridge: a permission-checked dataset out, a reviewed R script run on it, a receipt of what ran.

Collator keeps the record, the fences, and the exact accounting. A statistical analysis is the researcher's own R
script. This module hands the script one folder of rows and runs it where the researcher says, with nothing
aggregated, dropped, or filled in on the way.

`export_dataset` writes a new analysis folder from a package dataset's visible rows (export fences applied, the
withheld rows counted): `data.csv` (one line per dataset row, every value as written), `columns.csv` and
`provenance.csv` (readable by base R), `issues.csv` (rows that could not be placed in `data.csv`), and
`manifest.json` (the schema, the coverage, and each file's fingerprint).

`run_script` runs one script the person has reviewed, with a new run folder, captured output, fingerprints
before and after, and a receipt. A child process is not a sandbox: the script can do whatever the person can.
R is optional; nothing here imports or requires it, and `runner` is how tests run without it.
"""
from __future__ import annotations

import csv
import hashlib
import math
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path, PureWindowsPath
from typing import Callable, Dict, List, Optional, Sequence
from urllib.parse import unquote, urlsplit

from . import ROOT, VERSION, CollatorError, packages, product_name
from . import receipts as RC
from .fsutil import read_json, write_json_atomic, write_text_atomic
from .sources import sha256_file
from .workspace import now_utc

ANALYSIS_FORMAT = "collator analysis 1"
RUN_FORMAT = "collator analysis run 1"
MANIFEST = "manifest.json"
FILES = ("data.csv", "columns.csv", "provenance.csv", "issues.csv")
PREFIX = "collator_"
ID_COLUMNS = ("collator_row_id", "collator_table", "collator_source", "collator_origin", "collator_problems")
MAX_WORKDIR_FILES = 20000
MAX_OUTPUT_ENTRIES = 500
MAX_PROBLEMS = 50

RESULT_COLUMNS = ("outcome", "contrast", "estimate", "unit", "lower", "upper", "interval_level", "interval_method",
                  "n", "exclusions", "model", "converged", "fallback", "multiplicity", "analysis_label", "seed",
                  "draws_attempted", "draws_valid")
ANALYSIS_LABELS = ("prespecified", "exploratory")
_NUMBERS = ("estimate", "lower", "upper")
_COUNTS = ("n", "exclusions", "draws_attempted", "draws_valid")
_LOGICAL = {"true", "false", "t", "f", "yes", "no", "1", "0"}
_MISSING = {"", "na", "null"}
_NUMERIC_TEXT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")

PROBE = r'''cat("r_version\t", R.version.string, "\n", sep = "")
cat("platform\t", R.version$platform, "\n", sep = "")
cat("rng\t", paste(RNGkind(), collapse = ","), "\n", sep = "")
cat("locale\t", Sys.getlocale(), "\n", sep = "")
cat("timezone\t", Sys.timezone(), "\n", sep = "")
cat("lib_paths\t", paste(.libPaths(), collapse = ";"), "\n", sep = "")
ip <- installed.packages()[, c("Package", "Version"), drop = FALSE]
if (nrow(ip)) cat(paste0("package\t", ip[, 1], "\t", ip[, 2]), sep = "\n")
'''

Runner = Callable[..., Optional[int]]


# ---- shared checks -----------------------------------------------------------------------------------------

def _in_workspace(path: Path, ws=None) -> bool:
    from .workspace import find_workspace

    if ws is not None and ws.contains(path):
        return True
    resolved = path.resolve()
    start = resolved if resolved.is_dir() else resolved.parent
    return find_workspace(start) is not None


def _new_folder_target(path, what: str, ws=None) -> Path:
    path = Path(path).expanduser()
    if not str(path).strip() or os.path.lexists(path):
        raise CollatorError(f"The {what} {path} already exists or is not a path. Give a new folder; nothing is written over.")
    parent = path.parent
    if not parent.is_dir():
        raise CollatorError(f"The folder to put the {what} in does not exist: {parent}.")
    if _in_workspace(path, ws):
        raise CollatorError(f"Put the {what} outside the workspace: what leaves it is not part of the record.")
    return path.absolute()


def _clean(value) -> str:
    text = "" if value is None else str(value)
    if "\x00" in text:
        raise CollatorError("A value holds a NUL character, which a CSV file cannot carry faithfully.")
    return text


def _write_csv(path: Path, header: Sequence[str], rows) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())


def _entry(path: Path) -> dict:
    return {"sha256": sha256_file(path), "size": path.stat().st_size}


def _after_entry(path: Path, role: str) -> dict:
    """Present and hashed, confirmed absent, or an error: absence alone may set missing_after. A startup file may be a
    link, as dotfiles often are. R follows it, and so does its fingerprint."""
    try:
        st = os.stat(path) if role == "startup" else os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise CollatorError(f"{path} is not a regular file after the run.")
        return {"role": role, "sha256": sha256_file(path), "size": st.st_size, "state": "present"}
    except FileNotFoundError:
        return {"role": role, "sha256": None, "size": None, "state": "missing"}


def _receipt_input(path: Path, role: str, bases, before: dict, after: dict) -> dict:
    """The role and bytes the run began with, plus its explicit after-run verification state."""
    entry = {"role": role, "name": path.name, "path": RC.relative(path, bases), **before,
             "after_state": after.get("state", "present" if after.get("sha256") else "error")}
    if before.get("sha256") != after.get("sha256"):
        entry["sha256_after"] = after.get("sha256")
        entry["size_after"] = after.get("size")
        entry["missing_after"] = after.get("state") == "missing"
        if after.get("state") == "error":
            entry["fingerprint_error_after"] = after.get("error") or "The file could not be fingerprinted after the run."
    return entry


def _split(text) -> List[str]:
    return [p for p in str(text or "").split("; ") if p]


# ---- the export --------------------------------------------------------------------------------------------

def _units(definition) -> Dict[str, List[str]]:
    """Which field names the unit of each summed decimal field, from the package's own reports."""
    found: Dict[str, List[str]] = {}
    for spec in definition.get("reports", {}).values():
        unit = spec.get("unit")
        if not unit:
            continue
        for field in spec.get("sum", {}).values():
            if unit not in found.setdefault(field, []):
                found[field].append(unit)
    return found


def _layout(fields: dict) -> List[dict]:
    """The columns of data.csv, in order, with their roles."""
    columns = [{"name": n, "role": "provenance" if n != "collator_problems" else "problems"} for n in ID_COLUMNS]
    columns[0]["role"] = "id"
    taken = set(ID_COLUMNS)
    for name, spec in fields.items():
        kind = spec.get("type", "text")
        extra = {"decimal": "__decimal", "date": "__date"}.get(kind)
        names = [name] + ([name + extra] if extra else [])
        for n in names:
            if n in taken or n.startswith(PREFIX) or n in {c["name"] for c in columns}:
                raise CollatorError(f"The dataset field {n!r} collides with a column Collator writes. Rename it in the package.")
        columns.append({"name": name, "role": "field", "field": name, "type": kind, "format": spec.get("format", "iso" if kind == "date" else None)})
        if extra:
            columns.append({"name": name + extra, "role": kind, "field": name, "type": kind, "format": spec.get("format")})
    return columns


def export_dataset(ws, package: str, dataset: str, dest, *, where=(), since=None, until=None, allow_withheld=False,
                   why=None, by=None) -> dict:
    """Write a new analysis folder from a package dataset's visible rows. Returns the manifest.

    Export fences apply to every row (and, for an AI assistant, the fences that keep rows from it too). Any withheld
    row stops the export unless `allow_withheld` says the analysis may rest on a subset; the count is in the manifest
    either way. No row is aggregated, filtered by validity, or filled in; a row that cannot be placed in the table
    (more cells than columns, or undated under a date filter) is listed in `issues.csv`.
    """
    from . import package_reports, totals
    from .receipts import log_head
    from .records import who
    from .rules import assistant_mode

    where = list(where or ())
    if type(allow_withheld) is not bool:
        raise CollatorError("allow_withheld is true or false.")
    dest = _new_folder_target(dest, "analysis folder", ws)
    manifest = packages.get(ws, package)
    definition = packages.capabilities(manifest).get("datasets", {}).get(dataset)
    if definition is None:
        raise CollatorError(f"No dataset {dataset!r} in package {package!r}.")
    fields = definition["fields"]
    layout = _layout(fields)
    with ws.reading():
        result = package_reports.query(ws, package, dataset, None, where=where, since=since, until=until, for_export=True)
        records_head = log_head(ws)
    if result["package"] != packages.reference(manifest):
        raise CollatorError("The installed package changed while reading its tables. Export again.")
    rows, coverage = sorted(result["rows"], key=lambda r: r["id"]), result["coverage"]
    exported = {r["id"] for r in rows}
    skipped = [{"id": i["id"], "origin": i.get("origin"), "reasons": list(i["reasons"])}
               for i in result["issues"] if i["id"] not in exported]
    withheld = coverage["withheld"]
    if withheld and not allow_withheld:
        raise CollatorError(f"{withheld} row(s) are fenced from export, so this analysis would rest on a subset. Nothing was "
                            "written. Pass allow_withheld (--allow-withheld) to analyze the rest, with the count kept in the manifest.")
    if not rows:
        raise CollatorError("No rows can be exported" + (f" ({withheld} withheld by fences)." if withheld else "."))

    boundaries = ["export"] + (["ai"] if assistant_mode() else [])
    stats = {c["name"]: {"missing": 0, "unmapped": 0, "invalid": 0} for c in layout}
    body = []
    for row in rows:
        values = row["fields"]
        line = [_clean(row["id"]), _clean(row["table"]), _clean(row["source"]), _clean(row.get("origin")),
                _clean("; ".join(row["problems"]))]
        for column in layout[len(ID_COLUMNS):]:
            raw = values.get(column["field"])
            if column["role"] == "field":
                cell = _clean(raw)
                stats[column["name"]]["missing"] += not cell.strip()
                stats[column["name"]]["unmapped"] += raw is None
            elif column["role"] == "decimal":
                amount = totals.amount(raw)
                cell = format(amount, "f") if amount is not None else ""
                stats[column["name"]]["missing"] += amount is None
                stats[column["name"]]["invalid"] += amount is None and bool(str(raw or "").strip())
            else:
                day = package_reports._day(raw, column.get("format") or "iso")
                cell = day or ""
                stats[column["name"]]["missing"] += day is None
                stats[column["name"]]["invalid"] += day is None and bool(str(raw or "").strip())
            line.append(cell)
        body.append(line)
    stats["collator_problems"]["missing"] = sum(not r["problems"] for r in rows)

    units = _units(definition)
    described = []
    for column in layout:
        spec = fields.get(column.get("field"), {})
        described.append({**column, "description": spec.get("description"), "required": bool(spec.get("required")),
                          "unit_field": "; ".join(units.get(column.get("field"), [])) if column["role"] in ("field", "decimal") else "",
                          **{"n_" + k: v for k, v in stats[column["name"]].items()}})
    filtered = coverage["visible"] - len(rows) - len(skipped)
    counts = {"visible": coverage["visible"], "exported": len(rows), "withheld": withheld, "not_exported": len(skipped),
              "filtered_out": filtered, "with_problems": sum(bool(r["problems"]) for r in rows)}
    made = now_utc()
    ref = packages.reference(manifest)
    provenance = [("format", ANALYSIS_FORMAT), ("made", made), ("package", ref["id"]), ("package_version", ref["version"]),
                  ("dataset", dataset), ("boundaries", ",".join(boundaries)), ("where", " AND ".join(where)),
                  ("require_originals", str(bool(definition.get("require_originals"))).lower()), ("reconciliation", "not checked"),
                  ("since", since or ""), ("until", until or ""), ("allow_withheld", str(allow_withheld).lower()),
                  *[(k, str(v)) for k, v in counts.items()], ("workspace_id", ws.id), ("missing_value", "")]

    tmp = Path(tempfile.mkdtemp(prefix=".collator-analysis-", dir=str(dest.parent)))
    reserved = False
    try:
        _write_csv(tmp / "data.csv", [c["name"] for c in layout], body)
        keys = ("name", "role", "field", "type", "format", "description", "required", "unit_field", "n_missing",
                "n_unmapped", "n_invalid")
        _write_csv(tmp / "columns.csv", keys, [[_clean(c.get(k)) if k != "required" else str(c[k]).lower() for k in keys]
                                              for c in described])
        provenance.append(("data_sha256", sha256_file(tmp / "data.csv")))
        _write_csv(tmp / "provenance.csv", ("key", "value"), [(k, _clean(v)) for k, v in provenance])
        _write_csv(tmp / "issues.csv", ("id", "origin", "reasons"),
                   [(_clean(s["id"]), _clean(s["origin"]), _clean("; ".join(s["reasons"]))) for s in skipped])
        body_manifest = {
            "format": ANALYSIS_FORMAT, "engine": f"{product_name()} {VERSION}", "made": made, "by": who(by),
            "workspace": {"id": ws.id, "name": ws.name, "profile": ws.profile.name, "records": records_head},
            "package": ref, "dataset": dataset,
            "request": {"where": where, "since": since, "until": until, "boundaries": boundaries,
                        "allow_withheld": allow_withheld, "why": why},
            "coverage": counts, "not_exported": skipped,
            "fields": {n: {k: v for k, v in s.items() if k != "aliases"} for n, s in fields.items()},
            "date_field": definition.get("date"), "unique_by": list(definition.get("unique_by", ())),
            "require_originals": bool(definition.get("require_originals")), "reconciliation": "not checked",
            "units": units, "columns": described, "id_column": ID_COLUMNS[0], "missing_values": [""],
            "decimal_columns": "Columns ending __decimal hold the canonical decimal of the field's own cell, as text; "
                               "an empty cell is a missing or unreadable value, never zero.",
            "files": {name: _entry(tmp / name) for name in FILES},
            "statement": "These are the rows of this dataset that were visible for export when it was written, with the "
                         "counts of those left out and why. It does not show that the rows are correct, complete, or "
                         "suited to any analysis.",
        }
        write_json_atomic(tmp / MANIFEST, body_manifest)
        for path in tmp.iterdir():
            os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
        os.mkdir(dest)  # holds the name: it fails if anyone made one meanwhile
        reserved = True
        os.rename(tmp, dest)  # replaces only the empty folder just made
        reserved = False
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        if reserved:
            try:
                os.rmdir(dest)
            except OSError:
                pass
        raise
    return body_manifest


def analysis_status(folder):
    """(manifest, changed, missing): the manifest of an analysis folder and which listed files differ from it."""
    folder = Path(folder).expanduser()
    try:
        manifest = read_json(folder / MANIFEST)
    except (OSError, ValueError):
        raise CollatorError(f"{folder} is not an analysis folder (no readable {MANIFEST}).") from None
    if not isinstance(manifest, dict) or manifest.get("format") != ANALYSIS_FORMAT or not isinstance(manifest.get("files"), dict):
        raise CollatorError(f"{folder} is not an analysis folder Collator wrote.")
    if set(manifest["files"]) != set(FILES) or not isinstance(manifest.get("package"), dict) or not isinstance(manifest.get("dataset"), str) \
            or not isinstance(manifest.get("coverage"), dict):
        raise CollatorError("The analysis manifest is missing its package, dataset, coverage, or required files.")
    for name, entry in manifest["files"].items():
        if not isinstance(entry, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))):
            raise CollatorError(f"The analysis manifest has no valid fingerprint for {name}.")
    changed, missing = [], []
    for name, entry in sorted(manifest["files"].items()):
        path = folder / name
        if Path(name).name != name or path.is_symlink() or not path.is_file():
            missing.append(name)
        elif sha256_file(path) != entry.get("sha256"):
            changed.append(name)
    return manifest, changed, missing


def load_analysis(folder) -> dict:
    manifest, changed, missing = analysis_status(folder)
    if changed or missing:
        raise CollatorError("The analysis folder differs from its manifest: "
                            + "; ".join(x for x in (changed and "changed " + ", ".join(changed), missing and "missing " + ", ".join(missing)) if x)
                            + ". Export it again; nothing was run.")
    return manifest


# ---- the result contract -----------------------------------------------------------------------------------

def _decimal(text) -> Optional[Decimal]:
    if not isinstance(text, str) or not _NUMERIC_TEXT.fullmatch(text.strip()):
        return None
    try:
        value = Decimal(text.strip())
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _whole(text) -> Optional[Decimal]:
    value = _decimal(text)
    return value if value is not None and value == value.to_integral_value() else None


def check_results(path) -> dict:
    """What a script's results.csv says, against the contract. Every column is optional and extras are kept: a file
    with none of the contract's columns is raw output, and raw output is valid."""
    path = Path(path)
    if not path.is_file():
        return {"status": "none", "rows": 0, "recognized": [], "problems": []}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            table = list(csv.reader(f))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        return {"status": "unreadable", "rows": 0, "recognized": [], "problems": [f"Not a readable CSV file: {e}"]}
    if not table:
        return {"status": "raw", "rows": 0, "recognized": [], "problems": []}
    header, body = table[0], table[1:]
    recognized = [c for c in header if c in RESULT_COLUMNS]
    problems: List[str] = []
    if len(set(header)) != len(header):
        problems.append("Repeated column names.")
    if not recognized:
        return {"status": "raw", "rows": len(body), "recognized": [], "problems": problems}
    where = {c: i for i, c in enumerate(header) if c in RESULT_COLUMNS}
    for number, line in enumerate(body, 2):
        if len(line) != len(header):
            problems.append(f"line {number}: {len(line)} cells for {len(header)} columns.")
            continue
        cell = {c: line[i].strip() for c, i in where.items()}
        value = {c: _decimal(cell[c]) for c in (*_NUMBERS, "interval_level") if c in cell}
        whole = {c: _whole(cell[c]) for c in (*_COUNTS, "seed") if c in cell}

        def bad(message, number=number):
            problems.append(f"line {number}: {message}")

        for c in (*_NUMBERS, "interval_level"):
            if c in cell and cell[c].lower() not in _MISSING and value[c] is None:
                bad(f"{c} is not a finite number ({cell[c]!r}).")
        for c in (*_COUNTS, "seed"):
            if c in cell and cell[c].lower() not in _MISSING:
                if whole[c] is None:
                    bad(f"{c} is not a whole number ({cell[c]!r}).")
                elif c != "seed" and whole[c] < 0:
                    bad(f"{c} is negative.")
        level = value.get("interval_level")
        if level is not None and not Decimal(0) < level < Decimal(1):
            bad("interval_level is a proportion between 0 and 1, such as 0.95.")
        low, high, est = value.get("lower"), value.get("upper"), value.get("estimate")
        if low is not None and high is not None and low > high:
            bad("lower is above upper.")
        elif est is not None and ((low is not None and est < low) or (high is not None and est > high)):
            bad("the estimate lies outside its interval.")
        if (low is not None or high is not None) and level is None:
            bad("an interval without interval_level.")
        if est is not None and cell.get("unit", "").lower() in _MISSING:
            bad("an estimate with no unit.")
        label = cell.get("analysis_label", "")
        if label.lower() not in _MISSING and label.lower() not in ANALYSIS_LABELS:
            bad(f"analysis_label is prespecified or exploratory ({label!r}).")
        if cell.get("converged") and cell["converged"].lower() not in _LOGICAL | _MISSING:
            bad(f"converged is TRUE or FALSE ({cell['converged']!r}).")
        attempted, valid = whole.get("draws_attempted"), whole.get("draws_valid")
        if attempted is not None and valid is not None and valid > attempted:
            bad("draws_valid is more than draws_attempted.")
    return {"status": "problems" if problems else "ok", "rows": len(body), "recognized": recognized,
            "problems": problems[:MAX_PROBLEMS], "problem_count": len(problems)}


# ---- running a script --------------------------------------------------------------------------------------

def default_runner(argv, *, cwd, env, stdout, stderr, timeout=None) -> Optional[int]:
    """Run argv in its own process group, output to the two files. The exit code, or None if it timed out."""
    with open(stdout, "wb") as out, open(stderr, "wb") as err:
        try:
            proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=True)
        except FileNotFoundError:
            raise CollatorError(f"No program named {argv[0]}. Install R, or give the command that starts it (for example "
                                "'conda run -n NAME Rscript').") from None
        except OSError as e:
            raise CollatorError(f"Could not start {argv[0]}: {e}") from None
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
            return None
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            proc.wait()
            raise


def _argv_prefix(r_command) -> List[str]:
    import shlex

    try:
        parts = shlex.split(r_command) if isinstance(r_command, str) else list(r_command or ())
    except ValueError as e:
        raise CollatorError(f"The R command could not be read: {e}") from None
    if not parts or not all(isinstance(p, str) and p and "\x00" not in p for p in parts):
        raise CollatorError("Give the command that starts R as a list or a string, such as 'Rscript'.")
    return parts


def _shown_basename(value: str) -> str:
    """Basename across POSIX, Windows drives, UNC paths, and mixed separators on any host."""
    return PureWindowsPath(value).name or Path(value).name


def _shown_arg(value):
    """A display-only argument with no absolute path; run.json alone keeps the exact argv."""
    value = str(value)
    if "=" in value:
        flag, _, rest = value.partition("=")
        if flag.startswith("-") or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", flag):
            # Named options and wrapper environment assignments may themselves hold another assignment.
            return f"{flag}={_shown_arg(rest)}"
    if value.lower().startswith("file://"):
        parsed = urlsplit(value)
        return _shown_basename(unquote(parsed.path)) or "file"
    if value.startswith(("~/", "~\\")):
        return _shown_basename(value) or value
    if Path(value).is_absolute() or PureWindowsPath(value).is_absolute():
        return _shown_basename(value)
    return value


def _snapshot(root: Path, exclude: Sequence[Path]) -> Dict[str, tuple]:
    seen: Dict[str, tuple] = {}
    skip = {Path(p).resolve() for p in exclude}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if (here / d).resolve() not in skip)
        for name in filenames:
            path = here / name
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode):
                seen[path.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns, sha256_file(path))
                if len(seen) > MAX_WORKDIR_FILES:
                    raise CollatorError(f"The working directory holds more than {MAX_WORKDIR_FILES} files. Use a smaller one.")
    return seen


def _read_probe(path: Path) -> dict:
    info: dict = {"packages": {}}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return info
    for line in text.splitlines():
        parts = line.split("\t")
        if parts[0] == "package" and len(parts) == 3 and parts[1] not in info["packages"]:
            info["packages"][parts[1]] = parts[2]
        elif len(parts) == 2 and parts[0] in ("r_version", "platform", "rng", "locale", "timezone", "lib_paths"):
            info[parts[0]] = parts[1]
    if "rng" in info:
        info["rng"] = info["rng"].split(",")
    return info


def _r_exec_prefix(prefix: List[str]) -> List[str]:
    """Ensure Rscript skips site and user startup files unless --vanilla is already given."""
    idx = next((i for i, part in enumerate(prefix) if Path(part).name.lower() in ("rscript", "rscript.exe")), None)
    if idx is None:
        return list(prefix)
    tail = prefix[idx + 1:]
    if "--vanilla" in tail:
        return list(prefix)
    extra = [flag for flag in ("--no-site-file", "--no-init-file", "--no-environ") if flag not in tail]
    return [*prefix[:idx + 1], *extra, *tail]


def _startup_files(workdir: Path, environment: dict) -> List[Path]:
    found: List[Path] = []
    for base in (workdir, Path.home()):
        for name in (".Rprofile", ".Renviron"):
            candidate = base / name
            if candidate.is_file():
                found.append(candidate)
    for name in ("R_PROFILE", "R_ENVIRON", "R_PROFILE_USER", "R_ENVIRON_USER"):
        value = environment.get(name)
        candidate = Path(value).expanduser() if value else None
        if candidate is not None and not candidate.is_absolute():
            candidate = workdir / candidate
        if candidate is not None and candidate.is_file():
            found.append(candidate)
    return list(dict.fromkeys(found))


def _read_regular_bytes(path: Path) -> bytes:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), os.O_RDONLY | nofollow)
    except OSError as exc:
        raise CollatorError(f"Cannot read {path}: {exc}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CollatorError(f"{path} is not a regular file.")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            return f.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _write_readonly_new(target: Path, data: bytes, mode: int = 0o400) -> None:
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.fchmod(f.fileno(), mode)
    finally:
        if fd >= 0:
            os.close(fd)


def _stage(source: Path, target: Path, mode: int = 0o400) -> str:
    data = _read_regular_bytes(source)
    _write_readonly_new(target, data, mode=mode)
    return hashlib.sha256(data).hexdigest()


def run_script(script, run_dir, *, analysis=None, workdir=None, inputs=(), args=(), r_command="Rscript",
               approved_sha256=None, ws=None, title=None, by=None, timeout=None, runner: Optional[Runner] = None,
               env=None) -> dict:
    """Run one reviewed R script. Returns the run record (also saved as run.json), with the receipt's folder.

    `run_dir` must not exist. The script runs with `workdir` as its working directory (an existing folder; by default
    a new `work` folder in the run, into which `inputs` are copied). Its standard output and error are kept. These
    environment variables name the places it may use: COLLATOR_RUN_DIR, COLLATOR_ANALYSIS_DIR (when an analysis folder
    is given), COLLATOR_RESULTS (a new results.csv), and COLLATOR_SESSION (a new r-session.txt). `approved_sha256` binds the
    run to the exact script bytes the person reviewed.

    The run is `completed` (exit 0), `failed`, or `timed_out`; `inputs_changed` lists any file that differed after
    the run from before it. Nothing is installed or fetched by Collator.
    """
    from .records import who

    runner = runner or default_runner
    from .rules import assistant_mode

    assistant = assistant_mode()
    if assistant and approved_sha256 is None:
        raise CollatorError("Only the person can approve an R script by SHA-256. Give --sha256 for the reviewed script; nothing was run.")
    prefix = _argv_prefix(r_command)
    if assistant and prefix != ["Rscript"]:
        raise CollatorError("An assistant cannot override the R command (--r); only default Rscript is allowed in assistant mode.")
    if assistant and env:
        raise CollatorError("An assistant cannot override environment variables for an analytics run.")
    exec_prefix = _r_exec_prefix(prefix)
    script = Path(script).expanduser()
    if script.is_symlink() or not script.is_file() or script.suffix not in (".R", ".r"):
        raise CollatorError("Give a regular R script file (.R), not a link or a directory.")
    if _in_workspace(script, ws):
        raise CollatorError("Keep the R script outside the workspace.")
    script = script.absolute()
    digest = hashlib.sha256(_read_regular_bytes(script)).hexdigest()
    if approved_sha256 is not None and (not re.fullmatch(r"[0-9a-fA-F]{64}", str(approved_sha256)) or digest != str(approved_sha256).lower()):
        raise CollatorError("The script's SHA-256 is not the one approved. Review the script that is here, then approve its fingerprint. Nothing was run.")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                                or not math.isfinite(timeout) or timeout <= 0):
        raise CollatorError("Give a finite timeout in seconds, greater than zero.")
    args = [str(a) for a in args]
    if any("\x00" in a for a in args):
        raise CollatorError("A script argument holds a NUL character.")

    analysis_dir, analysis_manifest = None, None
    if analysis is not None:
        raw_analysis = Path(analysis).expanduser()
        if raw_analysis.is_symlink():
            raise CollatorError("Give a regular analysis folder, not a symbolic link.")
        if _in_workspace(raw_analysis, ws):
            raise CollatorError("Keep the analysis folder outside the workspace.")
        analysis_dir = raw_analysis.absolute()
        analysis_manifest = load_analysis(analysis_dir)
    run_dir = _new_folder_target(run_dir, "run folder", ws)
    extra_inputs = []
    for item in inputs:
        p = Path(item).expanduser()
        if p.is_symlink():
            raise CollatorError(f"The input {p} is a symbolic link; give a regular file.")
        if not p.is_file():
            raise CollatorError(f"The input {p} is not a file.")
        if _in_workspace(p, ws):
            raise CollatorError("Keep inputs outside the workspace: export datasets through analytics export instead.")
        extra_inputs.append(p.absolute())
    if len({p.name for p in extra_inputs}) != len(extra_inputs):
        raise CollatorError("Two inputs share a file name.")
    if workdir is not None:
        raw_workdir = Path(workdir).expanduser()
        if raw_workdir.is_symlink() or not raw_workdir.is_dir():
            raise CollatorError(f"The working directory {raw_workdir} is not an existing folder.")
        if _in_workspace(raw_workdir, ws):
            raise CollatorError("Run the script outside the workspace: it could change the originals.")
        workdir = raw_workdir.absolute()

    os.mkdir(run_dir)
    launched: List[bool] = []
    try:
        return _run(exec_prefix, script, digest, run_dir, analysis_dir, analysis_manifest, workdir, extra_inputs, args, ws,
                    title, who(by), timeout, runner, env, launched, approved_sha256 is not None)
    except BaseException:
        if not launched:
            shutil.rmtree(run_dir, ignore_errors=True)  # the script never started: leave nothing half-made
        raise


def _run(prefix, script, digest, run_dir, analysis_dir, manifest, workdir, extra_inputs, args, ws, title, by, timeout, runner, env, launched,
         approved):
    staged = workdir is None
    if staged:
        workdir = run_dir / "work"
        workdir.mkdir()
        for p in extra_inputs:
            _stage(p, workdir / p.name, mode=0o400)
    kept = run_dir / "script"
    kept.mkdir(mode=0o700)
    staged_script = kept / script.name
    staged_digest = _stage(script, staged_script, mode=0o400)
    if staged_digest != digest or sha256_file(staged_script) != digest:
        raise CollatorError("The script changed while R was being prepared. Review the new bytes and approve them again; nothing was run.")

    environment = {**os.environ, **(env or {})}
    mine = {"COLLATOR_RUN_DIR": str(run_dir), "COLLATOR_RESULTS": str(run_dir / "results.csv"),
            "COLLATOR_SESSION": str(run_dir / "r-session.txt")}
    helper = ROOT / "analytics" / "collator.R"
    if helper.is_file():
        mine["COLLATOR_HELPER"] = str(helper.parent)
    if analysis_dir:
        mine["COLLATOR_ANALYSIS_DIR"] = str(analysis_dir)
    else:
        environment.pop("COLLATOR_ANALYSIS_DIR", None)
    environment.update(mine)

    watched = [("script", script), *[("input", p) for p in extra_inputs]]
    if helper.is_file():
        watched.append(("helper", helper))
    startup_before = _startup_files(workdir, environment)
    watched.extend(("startup", candidate) for candidate in startup_before)
    watched = list(dict.fromkeys(watched))
    if analysis_dir:
        watched += [("input", analysis_dir / n) for n in sorted(manifest["files"])] + [("input", analysis_dir / MANIFEST)]
    watched = list(dict.fromkeys(watched))
    before = {str(p): RC.entry(p, role) for role, p in watched}
    work_before = _snapshot(workdir, [run_dir])
    if before[str(script)]["sha256"] != digest or sha256_file(staged_script) != digest:
        raise CollatorError("The script changed while R was being prepared. Review the new bytes and approve them again; nothing was run.")
    if analysis_dir:
        for name, entry in manifest["files"].items():
            if before[str(analysis_dir / name)]["sha256"] != entry.get("sha256"):
                raise CollatorError(f"The analysis file {name} changed while R was being prepared. Export it again; nothing was run.")
    if staged:
        for path in extra_inputs:
            if before[str(path)]["sha256"] != sha256_file(workdir / path.name):
                raise CollatorError(f"Input {path.name} changed while it was being staged. Check it and run again.")

    probe = run_dir / "probe.R"
    write_text_atomic(probe, PROBE)
    code = runner([*prefix, str(probe)], cwd=workdir, env=environment, stdout=run_dir / "r-probe.txt",
                  stderr=run_dir / "r-probe.err", timeout=120)
    if code != 0:
        tail = ""
        try:
            tail = (run_dir / "r-probe.err").read_text(errors="replace").strip()[-400:]
        except OSError:
            pass
        raise CollatorError("R could not be started with that command" + (f" (exit {code})" if code else " (timed out)")
                            + (f": {tail}" if tail else ".") + " Nothing was run.")
    if (run_dir / "r-probe.err").exists() and not (run_dir / "r-probe.err").stat().st_size:
        (run_dir / "r-probe.err").unlink()
    r_info = _read_probe(run_dir / "r-probe.txt")

    at_launch = {}
    changed_during_probe = []
    for role, p in watched:
        try:
            at_launch[str(p)] = RC.entry(p, role)
        except (OSError, CollatorError):
            changed_during_probe.append(p.name)
            continue
        if before[str(p)]["sha256"] != at_launch[str(p)]["sha256"]:
            changed_during_probe.append(p.name)
    if staged_script.is_symlink() or not staged_script.is_file() or sha256_file(staged_script) != digest:
        changed_during_probe.append(staged_script.name)
    startup_after_probe = _startup_files(workdir, environment)
    for p in sorted(set(startup_after_probe) ^ set(startup_before), key=str):
        changed_during_probe.append(p.name)
    work_at_launch = _snapshot(workdir, [run_dir])
    for rel in sorted(set(work_at_launch) ^ set(work_before)):
        changed_during_probe.append(rel)
    for rel in sorted(n for n in work_before if n in work_at_launch and work_before[n] != work_at_launch[n]):
        changed_during_probe.append(rel)
    changed_during_probe = sorted(set(changed_during_probe))
    if changed_during_probe:
        raise CollatorError("These files changed while R was being prepared: " + ", ".join(changed_during_probe)
                            + ". Review them and run again; the analysis script was not run.")

    argv = [*prefix, str(staged_script), *args]
    started, t0 = now_utc(), time.time()
    launched.append(True)
    runner_exception = None
    try:
        code = runner(argv, cwd=workdir, env=environment, stdout=run_dir / "stdout.log", stderr=run_dir / "stderr.log",
                      timeout=timeout)
    except BaseException as err:
        runner_exception = err
        code = None
    ended, seconds = now_utc(), round(time.time() - t0, 3)

    after, fingerprint_errors = {}, {}
    for role, path in watched:
        try:
            after[str(path)] = _after_entry(path, role)
        except (OSError, CollatorError) as err:
            after[str(path)] = {"role": role, "sha256": None, "size": None, "state": "error", "error": str(err)}
            fingerprint_errors[str(path)] = str(err)
    changed_paths = sorted(str(p) for _, p in watched
                           if after[str(p)]["state"] != "error" and before[str(p)]["sha256"] != after[str(p)]["sha256"])
    changed = sorted(p.name for _, p in watched
                     if after[str(p)]["state"] != "error" and before[str(p)]["sha256"] != after[str(p)]["sha256"])
    try:
        staged_after = _after_entry(staged_script, "script")
        if staged_after["sha256"] != digest:
            if str(staged_script) not in changed_paths:
                changed_paths.append(str(staged_script))
            if staged_script.name not in changed:
                changed.append(staged_script.name)
    except (OSError, CollatorError) as err:
        fingerprint_errors[str(staged_script)] = str(err)
    snapshot_error = None
    try:
        work_after = _snapshot(workdir, [run_dir])
    except (OSError, CollatorError) as err:
        snapshot_error = str(err)
        work_after = {}
    new = sorted(set(work_after) - set(work_before)) if snapshot_error is None else []
    rewritten = sorted(n for n in work_before if n in work_after and work_before[n] != work_after[n]) if snapshot_error is None else []
    deleted = sorted(set(work_before) - set(work_after)) if snapshot_error is None else []
    changed += [n for n in rewritten + deleted if n not in changed]
    status = ("interrupted" if isinstance(runner_exception, KeyboardInterrupt) else "runner_error" if runner_exception
              else "timed_out" if code is None else "completed" if code == 0 else "failed")
    try:
        results = check_results(run_dir / "results.csv")
    except (OSError, ValueError, TypeError, AttributeError, CollatorError) as err:
        results = {"status": "unreadable", "rows": 0, "recognized": [], "problems": [f"Results could not be checked: {err}"]}

    for name in ("stdout.log", "stderr.log"):
        (run_dir / name).touch()
    outputs = [run_dir / n for n in ("results.csv", "r-session.txt", "r-probe.txt") if (run_dir / n).is_file()]
    output_files = [("output", run_dir, p) for p in outputs] + [("output", workdir, workdir / n) for n in (new + rewritten)[:MAX_OUTPUT_ENTRIES]]
    record = {
        "format": RUN_FORMAT, "engine": f"{product_name()} {VERSION}", "status": status, "exit_code": code,
        "ok": status == "completed" and not changed and not rewritten and not deleted and snapshot_error is None and not fingerprint_errors,
        "snapshot_error": snapshot_error, "fingerprint_errors": fingerprint_errors,
        "runner_error": ({"type": type(runner_exception).__name__, "message": str(runner_exception)} if runner_exception else None),
        "started": started, "ended": ended, "seconds": seconds, "argv": argv, "argv_prefix": prefix, "script_args": args,
        "working_directory": str(workdir), "working_directory_made_for_run": staged,
        "environment_set": mine, "environment_overrides": sorted((env or {}).keys()), "script_sha256": digest, "approved": approved,
        "authority": "statistical analysis, not an accounting total; exact accounting and reconciliation stay in Collator",
        "inputs_changed": changed, "input_change_paths": changed_paths,
        "fingerprints_before": before, "fingerprints_after": after, "workdir_before": work_before,
        "workdir": {"new": new, "rewritten": rewritten, "deleted": deleted,
                    "listed_outputs": len(output_files) - len(outputs),
                    "outputs_truncated": max(0, len(new + rewritten) - MAX_OUTPUT_ENTRIES)},
        "results": results, "r": r_info, "host": {"platform": platform.platform(), "python": platform.python_version()},
        "analysis": ({"folder": analysis_dir.name, "package": manifest["package"], "dataset": manifest["dataset"], "coverage": manifest["coverage"]}
                     if analysis_dir else None),
    }
    write_json_atomic(run_dir / "run.json", record)

    files = [_receipt_input(path, role, [path.parent], before[str(path)], after[str(path)]) for role, path in watched]
    for role, base, p in output_files:
        files.append(RC.entry(p, role, bases=[base]))
    for name in ("run.json", "stdout.log", "stderr.log"):
        files.append(RC.entry(run_dir / name, "log" if name != "run.json" else "run", bases=[run_dir]))
    shown = [_shown_arg(x) for x in [*prefix, script.name, *args]]
    extra = {"run": {"command": shown, "exit_code": code, "started": started, "ended": ended, "seconds": seconds,
                     "platform": platform.platform(terse=True), "python": platform.python_version(), "inputs_changed": changed,
                      "approved": approved},
             "analysis": {"status": status, "r": {k: v for k, v in r_info.items() if k not in ("packages", "lib_paths")},
                          "r_packages": r_info["packages"], "r_package_count": len(r_info["packages"]),
                          "authority": record["authority"],
                          "runner_error": ({"type": type(runner_exception).__name__} if runner_exception else None),
                          "snapshot_error": snapshot_error is not None,
                          "fingerprint_errors": sorted(Path(path).name for path in fingerprint_errors),
                          "results": {k: v for k, v in results.items() if k != "problems"},
                          "workdir": {"new": len(new), "rewritten": rewritten, "deleted": deleted,
                                      "before_sha256": RC.seal_digest(work_before),
                                      "outputs_truncated": max(0, len(new + rewritten) - MAX_OUTPUT_ENTRIES)},
                          "export": ({"package": manifest["package"], "dataset": manifest["dataset"], "coverage": manifest["coverage"]}
                                     if manifest else None)},
             }
    if ws is not None:
        extra["records"] = RC.log_head(ws)
    statement = (f"This R script ran from {started} to {ended} and ended {status.replace('_', ' ')}"
                 + (f" with exit code {code}" if code is not None else "") + ". The script and inputs had the fingerprints "
                 "below before it ran, and the outputs had theirs after. That shows which files went in and which came out. "
                 "It does not show that the inputs are correct, that the method is right, or what the script did beyond "
                 "its recorded output: a child process is not a sandbox.")
    receipt, folder = RC.make(run_dir / "receipt", "analysis-run", title or f"R analysis: {script.name}", files, statement, by, ws, extra)
    record["receipt"] = {"id": folder.name, "folder": str(folder), "seal": receipt["seal"]["digest"]}
    if runner_exception is not None:
        raise runner_exception
    return record
