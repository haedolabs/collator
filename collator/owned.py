"""Owned tables: a table the workspace keeps, row by row, as the master copy.

A table taken in from a file is read from that file. Once owned (`collator table own NAME --why ...`),
the workspace is its master: rows are added, changed, and retired through Collator (`collator row add`,
`row set`, `row retire`, or many at once with `row apply`), each change in the change log with who, when,
and why, and the file is never read again except as where the table started. The file it came from stays
unchanged, as every original does.

- **Checked before it is written.** A change names the table's key column (an owned table needs one), only
  the table's own columns, unique keys, and values of the column's type (a number, a date). A row that
  rests on a file has its quote checked word for word, as at intake; its fences follow the table's rules by
  path, and it describes the file its describes column names.
- **One line in the log, the whole row.** Each change records the row as it stands after it, so a row kept
  out of the store (fenced from the index) is still exported, and any earlier state can be read back.
- **Exported as the file was.** `collator table export NAME` writes the table as its file was written: the
  same columns in the same order, the same delimiter, quoting, line endings, byte-order mark, and final
  newline. Rows stay in the file's order; new rows follow in the order they were added; retired rows are
  left out unless asked for. An unchanged table exports byte for byte as the file it came from, so tools
  that read the file keep working when Collator is the master.
"""
from __future__ import annotations

import csv
import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import CollatorError
from . import fields as F
from .workspace import Workspace, now_utc

ACTIONS = ("add", "set", "retire")


class OwnedError(CollatorError):
    pass


# ------------------------------------------------------------------ the file's format


def detect_format(raw: bytes, suffix: str) -> dict:
    """How a table's file is written: enough to write it again the same way."""
    from .tables import _decode

    bom = raw.startswith(b"\xef\xbb\xbf")
    try:
        text = _decode(raw)
    except (UnicodeDecodeError, CollatorError) as e:
        raise OwnedError(f"The table file is neither UTF-8 nor Windows-1252: {e}") from None
    if suffix in (".jsonl", ".ndjson") or (text.lstrip().startswith("{") and suffix not in (".csv", ".tsv")):
        return {"kind": "jsonl", "bom": bom, "newline": "\r\n" if "\r\n" in text else "\n", "final_newline": text.endswith("\n")}
    if suffix == ".json":
        return {"kind": "json"}
    first_end = text.find("\n")
    newline = "\r\n" if first_end > 0 and text[first_end - 1] == "\r" else "\n"
    delimiter = "\t" if suffix == ".tsv" else ","
    try:
        reader = csv.reader(io.StringIO(text, newline=""), dialect="excel-tab" if suffix == ".tsv" else "excel", strict=True)
        cells = next(reader, [])
        for _ in reader:
            pass
    except csv.Error as e:
        raise OwnedError(f"Not a valid delimited table: {e}") from None
    records = list(_cells(text, delimiter))
    quoted_header = bool(cells) and bool(records) and all(q for _, q in records[0])
    # columns whose values the file always quotes, and whether it quotes their empty values too
    quoted, quote_empty = [], []
    for i, col in enumerate(cells):
        seen = [(v, q) for rec in records[1:] if i < len(rec) for v, q in [rec[i]]]
        full = [q for v, q in seen if v != ""]
        if full and all(full) and any(not _needs_quotes(v, delimiter) for v, q in seen if v != ""):
            quoted.append(col)
            empties = [q for v, q in seen if v == ""]
            if empties and all(empties):
                quote_empty.append(col)
    return {"kind": "csv", "bom": bom, "newline": newline, "delimiter": delimiter, "header": cells,
            "quote_all": quoted_header and len(quoted) == len(cells), "quote_header": quoted_header,
            "quoted": quoted, "quote_empty": quote_empty, "final_newline": text.endswith("\n")}


def _needs_quotes(v: str, delimiter: str) -> bool:
    return any(c in v for c in (delimiter, '"', "\n", "\r"))


def _cells(text: str, delimiter: str):
    """Each record of a CSV as [(value, quoted)], by the same rules as Python's csv reader."""
    rec, cur, quoted, i, n = [], [], False, 0, len(text)
    at_start = True
    while i < n:
        c = text[i]
        if at_start and c == '"':
            quoted, at_start, i = True, False, i + 1
            while i < n:
                if text[i] == '"':
                    if i + 1 < n and text[i + 1] == '"':
                        cur.append('"')
                        i += 2
                        continue
                    i += 1
                    break
                cur.append(text[i])
                i += 1
            continue
        if c == delimiter:
            rec.append(("".join(cur), quoted))
            cur, quoted, at_start = [], False, True
        elif c in "\r\n":
            rec.append(("".join(cur), quoted))
            yield rec
            rec, cur, quoted, at_start = [], [], False, True
            if c == "\r" and i + 1 < n and text[i + 1] == "\n":
                i += 1
        else:
            cur.append(c)
            at_start = False
        i += 1
    if cur or rec:
        rec.append(("".join(cur), quoted))
        yield rec


def render(fmt: dict, header: List[str], rows: List[Dict[str, str]]) -> bytes:
    """The table's bytes, written in its file's format."""
    if fmt["kind"] == "json":
        raise OwnedError("A table taken in from a .json file is exported as JSON Lines: export it with --to FILE.jsonl.")
    if fmt["kind"] == "jsonl":
        lines = [json.dumps({k: r.get(k, "") for k in header}, ensure_ascii=False) for r in rows]
        text = fmt["newline"].join(lines) + (fmt["newline"] if fmt.get("final_newline", True) and lines else "")
    elif fmt.get("quoted") and not fmt.get("quote_all"):
        d, nl = fmt["delimiter"], fmt["newline"]
        quoted, empty = set(fmt["quoted"]), set(fmt.get("quote_empty") or ())

        def cell(col, v, force):
            if force or _needs_quotes(v, d) or (col in quoted and (v != "" or col in empty)):
                return '"' + v.replace('"', '""') + '"'
            return v

        lines = [d.join(('"' + c.replace('"', '""') + '"') if fmt.get("quote_header") or _needs_quotes(c, d) else c for c in header)]
        lines += [d.join(cell(c, r.get(c, ""), False) for c in header) for r in rows]
        text = nl.join(lines) + (nl if fmt.get("final_newline", True) else "")
    else:
        out = io.StringIO()
        w = csv.writer(out, delimiter=fmt["delimiter"], lineterminator=fmt["newline"],
                       quoting=csv.QUOTE_ALL if fmt.get("quote_all") else csv.QUOTE_MINIMAL)
        w.writerow(header)
        for r in rows:
            w.writerow([r.get(k, "") for k in header])
        text = out.getvalue()
        if not fmt.get("final_newline", True) and text.endswith(fmt["newline"]):
            text = text[: -len(fmt["newline"])]
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if fmt.get("bom") else data


# ------------------------------------------------------------------ reading the log


@contextmanager
def _connection(ws: Workspace, con=None):
    """The store, brought up to date and opened, unless the caller already has it open."""
    from . import store

    if con is not None:
        yield con
        return
    store.sync(ws)
    con = store.connect(ws)
    try:
        con.execute("begin")
        yield con
    finally:
        con.close()


def _log_entries(ws: Workspace, records: List[str], con=None) -> List[dict]:
    with _connection(ws, con) as c:
        marks = ",".join("?" * len(records))
        lines = c.execute(f"select seq, offset, length from log_index where record in ({marks}) order by seq", records).fetchall()
    return _read_lines(ws, lines)


def _read_lines(ws, lines) -> List[dict]:
    out = []
    if not lines:
        return out
    with open(ws.records_log, "rb") as f:
        for _, offset, length in lines:
            f.seek(offset)
            out.append(json.loads(f.read(length).rstrip(b"\n")))
    return out


def own_entry(ws: Workspace, name: str, con=None) -> Optional[dict]:
    found = _log_entries(ws, ["owned:" + name], con)
    return found[-1] if found else None


def is_owned(ws: Workspace, name: str) -> bool:
    return own_entry(ws, name) is not None


def _table_entry(ws: Workspace, name: str, con=None) -> dict:
    from . import store

    with _connection(ws, con) as c:
        e = store._table_entry(c, ws, name)
    if e is None:
        raise OwnedError(f"No table {name!r} here. Take one in with: collator add-table FILE --why ...")
    return e


def _original(ws: Workspace, entry: dict) -> Path:
    from .sources import load_meta, verified_original

    sid = entry["source"]
    folder = ws.sources_dir / sid
    if folder.is_symlink():
        raise OwnedError(f"The original for {sid} is a symbolic link, not a registered file.")
    if len(list(folder.glob("original*"))) > 1:
        raise OwnedError(f"More than one original file exists for {sid}.")
    meta = load_meta(ws, sid)
    if entry.get("sha256") and meta.get("sha256") != entry["sha256"]:
        raise OwnedError(f"The file table {entry['record']} came from does not match its registered fingerprint.")
    original = verified_original(ws, meta)
    if original.is_symlink():
        raise OwnedError(f"The original for {sid} is a symbolic link, not a registered file.")
    return original


def file_header(original: Path, entry: dict) -> List[str]:
    """The columns in the file's own order (the log keeps the schema's keys sorted)."""
    fmt = detect_format(original.read_bytes(), original.suffix.lower())
    if fmt.get("header"):
        return fmt["header"]
    from .tables import read_rows

    return list(dict.fromkeys(k for r in read_rows(original) for k in r)) or sorted(entry["schema"]["columns"])


def current(ws: Workspace, name: str, con=None) -> Tuple[List[str], List[Tuple[str, Dict[str, str], bool]]]:
    """(header, [(key, row, retired)]): the table as it stands, in the file's order, then added rows."""
    with _connection(ws, con) as c:
        return _current(ws, name, c)


def _current(ws: Workspace, name: str, con) -> Tuple[List[str], List[Tuple[str, Dict[str, str], bool]]]:
    from . import store
    from .tables import read_rows

    entry = _table_entry(ws, name, con)
    owned = own_entry(ws, name, con)
    original = None if (owned and owned.get("header")) else _original(ws, entry)
    header = (owned or {}).get("header") or file_header(original, entry)
    idc = entry["schema"].get("id")
    if owned:
        return header, [(rec["id"].split("/", 1)[1], {k: rec["fields"].get(k, "") for k in header}, rec["retired"])
                        for rec in store.table_rows(ws, name, con)]
    rows = []
    for i, row in enumerate(read_rows(original), 1):
        key = (row.get(idc) or "").strip() if idc else str(i)
        rows.append((key, {k: row.get(k, "") for k in header}, False))
    return header, rows


# ------------------------------------------------------------------ owning and writing


def own(ws: Workspace, name: str, why=None, by=None, base=None) -> dict:
    """Makes the workspace the master of a table taken in from a file."""
    from collections import Counter

    from . import records as R
    from . import sources as S
    from . import store
    from .rules import assistant_mode
    from .tables import read_rows

    why = R._why(why)
    assistant = assistant_mode()
    if not isinstance(name, str) or not name:
        raise OwnedError(f"Table {name!r} is not available here.")
    if assistant:
        with _connection(ws) as con:
            entry = store._table_entry(con, ws, name)
        if entry is None or ws.profile.keeps_out(S.load_meta(ws, entry["source"])["fences"], "ai"):
            raise OwnedError(f"Table {name!r} is not available here.")
    else:
        entry = _table_entry(ws, name)
    sch = entry["schema"]
    if sch.get("as_relationships") or sch.get("never_repeat"):
        raise OwnedError(f"{name} is read as relationships or as a never-repeat list; only a table of rows can be owned.")
    if not sch.get("id"):
        raise OwnedError(f"{name} has no key column (an id whose values are unique), so its rows cannot be named one by one.")
    original = _original(ws, entry)
    keys = Counter((row.get(sch["id"]) or "").strip() for row in read_rows(original))
    twice = sorted(k for k, n in keys.items() if k and n > 1)
    if keys.get("") or twice:
        if assistant:
            raise OwnedError(f"{name}'s key column {sch['id']} must name each row once. Fix the file and take it in again first.")
        raise OwnedError(f"{name}'s key column {sch['id']} must name each row once, and "
                         + "; ".join(x for x in ((f"{keys['']} row(s) have none" if keys.get("") else ""),
                                                 (f"{', '.join(twice[:5])}{' and more' if len(twice) > 5 else ''} "
                                                  f"name more than one row" if twice else "")) if x)
                         + ". Fix the file and take it in again first.")
    fmt = detect_format(original.read_bytes(), original.suffix.lower())
    header = file_header(original, entry)
    repeated = sorted({col for col in header if header.count(col) > 1})
    if repeated:  # an owned table is written out by its columns' names: two alike cannot both be written
        raise OwnedError(f"{name} has more than one column named {', '.join(repeated)}. Rename one in the file and take it in again first.")
    resolved_base = str(Path(base).expanduser().resolve()) if base else entry.get("base")
    with ws.writing():
        if assistant:
            with _connection(ws) as con:
                current_entry = store._table_entry(con, ws, name)
            if current_entry is None or ws.profile.keeps_out(S.load_meta(ws, current_entry["source"])["fences"], "ai"):
                raise OwnedError(f"Table {name!r} is not available here.")
        else:
            current_entry = _table_entry(ws, name)
        if is_owned(ws, name):
            raise OwnedError(f"{name} is already owned by this workspace.")
        if current_entry["seq"] != entry["seq"]:
            raise OwnedError(f"{name} was taken in again while its keys were being checked. Try owning the current table.")
        e = R._append(ws, {"op": "table_own", "record": "owned:" + name, "table": name, "source": entry["source"],
                           "format": fmt, "header": header, "base": resolved_base,
                           "why": why, "by": R.who(by), "at": now_utc()})
    _, rows = current(ws, name)
    return {"table": name, "rows": len(rows), "format": fmt["kind"], "seq": e["seq"]}


def _check_values(sch: dict, header: List[str], values: Dict[str, str]) -> List[str]:
    problems = []
    for col, value in values.items():
        if col not in header:
            problems.append(f"{col!r} is not a column of this table (its columns: {', '.join(header)})")
            continue
        text = "" if value is None else str(value)
        kind = sch["columns"].get(col, {}).get("type", "text")
        if not text.strip():
            continue
        if kind == "number" and not (F.NUMBER_RE.match(text.strip()) and any(c.isdigit() for c in text)):
            problems.append(f"{col} holds numbers; {text!r} is not one")
        elif kind == "date":
            try:
                F.parse_date(text.strip())
            except F.FieldError:
                problems.append(f"{col} holds dates; {text!r} is not one")
    return problems


def _path_fences(ws: Workspace, sch: dict, row: Dict[str, str]) -> List[str]:
    import re

    from . import sources as S
    from .tables import PLUS

    rules = [(re.compile(r["match"], re.I), S.normalize_fences(ws, [r["fence"]])[0]) for r in sch.get("fences_by_path", [])]
    named = [row.get(spec["source"], "") for spec in sch.get("rests_on", [])] + ([row.get(sch["describes"], "")] if sch.get("describes") else [])
    parts = []
    for raw in named:
        if not raw:
            continue
        for part in PLUS.split(raw):
            part = part.strip()
            if not part:
                continue
            clean = part.split("#", 1)[0].split(" @", 1)[0].strip()
            if clean:
                parts.append(clean)
            if part != clean:
                parts.append(part)
    return sorted({label for rx, label in rules for path in parts if rx.search(path)})


def _derived(ws: Workspace, sch: dict, row: Dict[str, str], base=None, finders: Optional[dict] = None) -> dict:
    """What intake works out for a row: its fences by path, its quotes checked, the file it describes. `finders`
    keeps one way of finding files per folder across the rows of one change."""
    from . import sources as S
    from .rules import assistant_mode
    from .tables import PLUS, SourceFinder, row_citations

    finders = {} if finders is None else finders
    if base not in finders:
        metas = S.list_sources(ws)
        if assistant_mode():
            metas = [m for m in metas if not ws.profile.keeps_out(m["fences"], "ai")]
        finders[base] = SourceFinder(ws, base, metas=metas)
    finder = finders[base]
    fences = set(_path_fences(ws, sch, row))
    refs, evidence = row_citations(ws, row, sch, finder)
    describes = None
    if sch.get("describes"):
        raw_desc = row.get(sch["describes"], "")
        describes = finder.find(raw_desc)
        desc_parts = [p.strip() for p in PLUS.split(raw_desc or "") if p.strip()]
        if len(desc_parts) > 1:
            for dp in desc_parts:
                psid = finder._find_one(dp)
                if psid:
                    fences.update(finder.fences.get(psid, ()))
    return {"fences": sorted(fences), "evidence": evidence, "describes": describes, "references": refs}


def _manual_fences(ws: Workspace, con, rid: str, table_seq: int, old_rec: dict, sch: dict) -> set:
    """Manual per-row fences: from the latest explicit `fence` log entry and any non-path fences on `old_rec`."""
    lines = con.execute(
        "select seq, offset, length from log_index where record = ? and seq > ? order by seq",
        (rid, table_seq),
    ).fetchall()
    fence_entries = [e for e in _read_lines(ws, lines) if e.get("op") == "fence"]
    from_fence_op = set(fence_entries[-1].get("fences") or []) if fence_entries else set()
    old_path = set(_path_fences(ws, sch, old_rec.get("fields") or {}))
    non_path = set(old_rec.get("fences") or []) - old_path
    return from_fence_op | non_path


def _record_describes(old_rec: Optional[dict], table_entry: dict) -> Optional[str]:
    if old_rec is None:
        return None
    if old_rec.get("describes"):
        return old_rec["describes"]
    if old_rec.get("row") is not None:
        return table_entry.get("describes", {}).get(str(old_rec["row"]))
    return None


def write(ws: Workspace, name: str, action: str, key: str, values: Optional[Dict[str, str]] = None,
          why=None, by=None, _state=None, report: Optional[dict] = None) -> dict:
    """One row added, changed, or retired. Returns the log entry."""
    return write_many(ws, [{"table": name, "action": action, "key": key, "values": values or {}, "why": why}], by=by,
                      report=report)[0]


class Refused(OwnedError):
    """A change refused, with every problem found: `problems` (each a line), `rule_problems` (the rules' own)."""

    def __init__(self, problems: List[str], rule_problems: Optional[List[dict]] = None, hidden: int = 0,
                 warnings: Optional[List[str]] = None):
        self.problems, self.rule_problems, self.hidden = list(problems), list(rule_problems or []), hidden
        self.warnings = list(warnings or [])
        lines = list(self.problems) + ([f"and {hidden} on rows kept from AI assistants"] if hidden else [])
        n = len(self.problems) + hidden
        text = ("Nothing was written: " + lines[0] if n == 1 and lines else
                f"Nothing was written ({n} problems):\n" + "\n".join("  - " + x for x in lines))
        if self.warnings:
            text += "\nAlso to look at (warnings, which alone would not stop it):\n" + "\n".join("  - " + x for x in self.warnings)
        super().__init__(text)


def write_many(ws: Workspace, changes: List[dict], by=None, report: Optional[dict] = None) -> List[dict]:
    """Many row changes, each checked against the table as the ones before it left it, all or none: if any
    fails a check, none is written, and every problem found is listed at once. Each change is {table, action,
    key, values, why}. Then the tables' rules (collator table-rules): a change that would add an error is
    refused. Given `report`, it is filled with the warnings the change adds and the errors already on the
    rows it touches, which do not stop it."""
    from . import records as R

    with ws.writing():
        out = _write_locked(ws, changes, by, report)
    R.after_change(ws, out, by)  # the deadlines a new or changed row starts, after letting go of the lock
    return out


def _write_locked(ws, changes, by, report):
    from . import records as R
    from . import sources as S
    from . import store
    from . import tablerules as TR
    from .rules import assistant_mode

    assistant = assistant_mode()
    tables: Dict[str, Optional[dict]] = {}
    planned, problems = [], []
    finders: dict = {}
    store.sync(ws)
    con = store.connect(ws)
    metas = store._Fences(con)
    try:
        for n, ch in enumerate(changes, 1):
            if not isinstance(ch, dict):
                problems.append(f"change {n}: each change must be an object with table, action, key, and why.")
                continue
            name, action = ch.get("table"), ch.get("action")
            raw_key = ch.get("key")
            key = (raw_key.strip() if isinstance(raw_key, str)
                   else (str(raw_key).strip() if isinstance(raw_key, int) and not isinstance(raw_key, bool) else ""))
            where = f"change {n} ({action} {name}/{key})" if len(changes) > 1 else f"{action} {name}/{key}"
            if action not in ACTIONS:
                problems.append(f"{where}: the action is add, set, or retire.")
                continue
            if not key or "/" in key or "#" in key or "\n" in key:
                problems.append(f"{where}: a row's key is its id, with no / or # in it.")
                continue
            raw_why = ch.get("why")
            why = raw_why.strip() if isinstance(raw_why, str) else ""
            if not why:
                problems.append(f"{where}: every change carries a reason: add --why \"...\".")
                continue
            raw_values = ch.get("values")
            if raw_values is not None and (not isinstance(raw_values, dict) or not all(isinstance(k, str) for k in raw_values)):
                problems.append(f"{where}: values must be an object mapping column names to values.")
                continue
            if name not in tables:
                table_entry = store._table_entry(con, ws, name) if isinstance(name, str) and name else None
                owned = own_entry(ws, name, con) if table_entry is not None else None
                table_fenced = (table_entry is not None
                                and ws.profile.keeps_out(S.load_meta(ws, table_entry["source"])["fences"], "ai"))
                if owned is None or (assistant and table_fenced):
                    tables[name] = None
                    if assistant:
                        problems.append(f"{where}: {name} is not available for row changes here.")
                    else:
                        problems.append(f"{where}: {name} is not owned by this workspace. Own it first: collator own-table {name} --why ...")
                    continue
                header, rows = _current(ws, name, con)
                tables[name] = {"entry": table_entry, "sch": table_entry["schema"], "header": header, "owned": owned,
                                "rows": {k: (r, retired) for k, r, retired in rows}, "before": rows, "changed": {},
                                "recs": {}, "manual": {}}
            t = tables[name]
            if t is None:
                continue  # its table was refused above, once
            sch, header, rows = t["sch"], t["header"], t["rows"]
            old_rec = t["recs"].get(key)
            if old_rec is None and key in rows:
                rid = f"{name}/{key}"
                old_rec = store._load_record(con, ws, rid)
                t["recs"][key] = old_rec
                t["manual"][key] = (_manual_fences(ws, con, rid, t["entry"]["seq"], old_rec, sch)
                                    if old_rec is not None else set())
            old_fences = set(R.fences_of(ws, old_rec, metas)) if old_rec is not None else set()
            old_ai_fenced = bool(old_rec is not None and ws.profile.keeps_out(sorted(old_fences), "ai"))
            if assistant:
                if action == "add" and key in rows and old_ai_fenced:
                    problems.append(f"{where}: {name}/{key} is not available here.")
                    continue
                if action in ("set", "retire") and (key not in rows or old_ai_fenced):
                    problems.append(f"{where}: {name}/{key} is not available here.")
                    continue
            values = {k: ("" if v is None else str(v)) for k, v in (raw_values or {}).items()}
            found = _check_values(sch, header, values)
            idc = sch["id"]
            if values.get(idc, key) != key:
                found.append(f"the key column {idc} cannot be changed; retire the row and add another.")
            if action == "add":
                if key in rows:
                    found.append(f"{name}/{key} is already a row" + (" (retired)" if rows[key][1] else "") + ".")
            elif key not in rows:
                found.append(f"no row {name}/{key}.")
            elif rows[key][1]:
                found.append(f"{name}/{key} is retired.")
            elif action == "set" and not values:
                found.append("name the columns to set, as COLUMN=VALUE.")
            if found:
                problems += [f"{where}: {x}" for x in found]
                continue
            if action == "add":
                row = {k: "" for k in header}
                row.update(values)
                row[idc] = key
                changed = sorted(k for k, v in row.items() if v)
                written = set(header)
            else:
                row = dict(rows[key][0])
                if action == "set":
                    changed = sorted(k for k, v in values.items() if row.get(k, "") != v)
                    row.update(values)
                else:
                    changed = []
                written = set(changed)
            manual = t["manual"].get(key, set())
            if action == "retire":
                prev_describes = _record_describes(old_rec, t["entry"])
                prev_fences = sorted(set((old_rec or {}).get("fences") or []) | manual)
                d = {
                    "fences": prev_fences,
                    "evidence": [dict(x) for x in (old_rec or {}).get("evidence", [])],
                    "describes": prev_describes,
                    "references": list((old_rec or {}).get("references", [])),
                }
            else:
                d = _derived(ws, sch, row, t["owned"].get("base"), finders)
                if action == "set":
                    d["fences"] = sorted(set(d["fences"]) | manual)
                    if d["describes"] is None and sch.get("describes") and sch["describes"] not in changed:
                        d["describes"] = _record_describes(old_rec, t["entry"])
            new_rec = {
                "id": f"{name}/{key}", "type": name, "table": name,
                "fields": {k: v for k, v in row.items() if v != ""},
                "evidence": d["evidence"], "references": d.get("references", []),
                "fences": d["fences"], "retired": action == "retire",
                "origin": (old_rec or {}).get("origin"),
                "row": (old_rec or {}).get("row"),
                "table_source": t["entry"]["source"],
                "describes": d["describes"],
            }
            if assistant:
                new_fences = set(R.fences_of(ws, new_rec, metas))
                if old_rec is not None and not old_fences.issubset(new_fences):
                    problems.append(f"{where}: an assistant cannot lift a fence from a row; the person does, in their own terminal.")
                    continue
                if ws.profile.keeps_out(sorted(new_fences), "ai"):
                    problems.append(f"{where}: {name}/{key} is not available here.")
                    continue
            planned.append((name, action, key, row, changed, why, d))
            rows[key] = (row, action == "retire")
            t["recs"][key] = new_rec
            t["manual"].setdefault(key, set())
            t["changed"].setdefault(key, set()).update(written)
        if problems:
            raise Refused(problems)
        touched = {name: {"rows": [(k, r, retired) for k, (r, retired) in t["rows"].items()], "changed": t["changed"],
                          "before": t["before"], "header": t["header"]} for name, t in tables.items() if t is not None}
        verdict = TR.check_write(ws, con, touched, finders)
    finally:
        con.close()
    if verdict["errors"]:
        shown = [p for p in verdict["errors"] if not p.get("_hidden")]
        warned = [p for p in verdict["warnings"] if not p.get("_hidden")]
        raise Refused([TR.describe_problem(p) for p in shown], [TR.plain(p) for p in shown + warned],
                      len(verdict["errors"]) - len(shown), [TR.describe_problem(p) for p in warned])
    if report is not None:
        report["warnings"] = [TR.plain(p) for p in verdict["warnings"] if not p.get("_hidden")]
        report["kept"] = [TR.plain(p) for p in verdict["kept"] if not p.get("_hidden")]
        report["hidden"] = sum(1 for p in verdict["warnings"] + verdict["kept"] if p.get("_hidden"))
    entries = []
    for name, action, key, row, changed, why, d in planned:
        entries.append({"op": "row", "record": f"{name}/{key}", "table": name, "key": key, "action": action,
                        "row": row, "changed": changed, "evidence": d["evidence"], "fences": d["fences"],
                        "describes": d["describes"], "references": d.get("references", []),
                        "why": why, "by": R.who(by), "at": now_utc()})
    return R._append_batch(ws, entries)


def export(ws: Workspace, name: str, with_retired: bool = False, kind: Optional[str] = None,
           blank: Optional[Tuple[set, List[str]]] = None, drop=()) -> bytes:
    """The table's bytes, written as its file was: rows in the file's order, then added ones. For an AI assistant's
    view, which is not the table's file: `blank` is (keys, columns), rows that keep only those columns' values, every
    other cell empty; `drop` the keys of rows left out. The header and its order stay as they are."""
    if kind not in (None, "csv", "jsonl"):
        raise OwnedError(f"Unsupported export format {kind!r}; choose 'csv' or 'jsonl'.")
    owned = own_entry(ws, name)
    entry = _table_entry(ws, name)
    original = _original(ws, entry)
    fmt = dict(owned["format"]) if owned else detect_format(original.read_bytes(), original.suffix.lower())
    if kind == "jsonl":
        fmt = {"kind": "jsonl", "bom": False, "newline": "\n", "final_newline": True}
    elif kind == "csv":
        if fmt["kind"] != "csv":
            fmt = {"kind": "csv", "bom": False, "newline": "\n", "delimiter": ",",
                   "quote_all": False, "quote_header": False, "quoted": [], "quote_empty": [], "final_newline": True}
    elif fmt["kind"] == "json":
        fmt = {"kind": "jsonl", "bom": False, "newline": "\n", "final_newline": True}
    header, rows = current(ws, name)
    keys, shown = blank if blank else (set(), [])
    drop = set(drop)
    return render(fmt, header, [{k: (v if k in shown else "") for k, v in r.items()} if key in keys else r
                                for key, r, retired in rows if (with_retired or not retired) and key not in drop])
