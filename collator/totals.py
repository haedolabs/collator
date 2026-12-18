"""Totals: sums and counts of a table's rows, chosen by fields, labels, and dates, each total one click
from its rows, with a receipt when sealed.

    collator total ledger --sum amount --by category --month date --between 2025-01 2025-12

Rows are chosen by `--where FIELD=VALUE` (the same value, any case) or `FIELD~TEXT` (holding the text),
by `--label` (rows carrying it), and by `--between` on the date column. They are grouped by the `--by`
columns and by month. Amounts are read as written ("$1,234.56", "(1,234.56)" for a negative, "-12"); a
value that is not a number is counted and listed apart, never guessed. A row whose date cannot be read
is listed apart when rows are chosen by date, and so is a row whose cells do not fit the table's
columns. Every total names its rows. An assistant does not see rows fenced from AI, and a page or CSV
written out leaves out the details of rows fenced from exports, though it counts them.
"""
from __future__ import annotations

import csv
import datetime as _dt
import html
import io
import re
from decimal import Decimal, InvalidOperation
from typing import Dict, List, Optional, Sequence, Tuple

from . import CollatorError
from . import relations as RL
from . import store, theme
from .csvutil import cell as _csv_cell
from .workspace import Workspace


# A totals page's own rules; the rest is theme.py's.
CSS = """
main { max-width: 980px; }
.n { text-align: right; } .muted { font-size: 13px; } summary { cursor: pointer; color: var(--ink-2); }
"""

US_DATE = re.compile(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4})\b", re.ASCII)
ISO_DATE = re.compile(r"^\s*(\d{4})-(\d{1,2})(?:-(\d{1,2}))?", re.ASCII)
SHOWN_FIELDS = ("date", "description", "memo", "payee", "category", "statement", "title", "name")


class TotalError(CollatorError):
    pass


# One grammar for every amount Collator adds up. A number has one sign, written one way, and commas only
# between groups of three digits. Anything else ("1.234,56", "1,5", "(-5)", "12 34") is not read as a number.
_MAGNITUDE = r"((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
_AMOUNT = re.compile(
    rf"(?:[+-]?(?:\s*\$\s*|\s*){_MAGNITUDE}"       # 12.50, -12.50, - $12.50, $12.50
    rf"|\$\s*[+-]\s*{_MAGNITUDE}"                  # $-12.50
    rf"|\((?:\s*\$\s*|\s*){_MAGNITUDE}\s*\)"       # (12.50), ($12.50)
    rf"|\$\s*\(\s*{_MAGNITUDE}\s*\)"               # $(12.50)
    rf"|(?:\$\s*)?{_MAGNITUDE}-)"                  # 12.50-, as some statements write a debit
)


def amount(value) -> Optional[Decimal]:
    """A number as written in a ledger, or None. Never a guess: an ambiguous cell is not a number."""
    s = str(value if value is not None else "").strip().replace("−", "-").replace("–", "-")
    m = _AMOUNT.fullmatch(s)
    if not m:
        return None
    try:
        d = Decimal(next(g for g in m.groups() if g is not None).replace(",", ""))
    except InvalidOperation:
        return None
    # The grammar allows one sign: a minus before or after the digits, or parentheses around them.
    d = d.copy_negate() if "-" in s or "(" in s else d
    return d.copy_abs() if d.is_zero() else d


def _coefficient(parts) -> int:
    value = 0
    for digit in parts.digits:
        value = value * 10 + digit
    return value


def _digits(value: int) -> tuple:
    if not value:
        return (0,)
    chunks = []
    while value:
        value, remainder = divmod(value, 1000000000)
        chunks.append(remainder)
    text = str(chunks.pop())
    for remainder in reversed(chunks):
        text += f"{remainder:09d}"
    return tuple(int(digit) for digit in text)


def exact_sum(values) -> Decimal:
    """A finite sum with every digit, independent of the ambient decimal context."""
    values = list(values)
    if not values:
        return Decimal(0)
    if any(not isinstance(v, Decimal) or not v.is_finite() for v in values):
        raise ValueError("exact_sum accepts only finite Decimal values.")
    if len(values) == 1:
        v = values[0]
        return v.copy_abs() if v.is_zero() else v
    exponent = min(v.as_tuple().exponent for v in values)
    total = 0
    for value in values:
        parts = value.as_tuple()
        coefficient = _coefficient(parts)
        total += (-coefficient if parts.sign else coefficient) * 10 ** (parts.exponent - exponent)
    parts = (0 if total >= 0 else 1, _digits(abs(total)), exponent)
    return Decimal(parts)


def month_of(value) -> Optional[str]:
    """YYYY-MM from a date as a ledger writes it, or None. A day that is not in its month is not a date."""
    s = str(value or "").strip()
    m = ISO_DATE.fullmatch(s)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), m.group(3)
    else:
        m = US_DATE.fullmatch(s)
        if not m:
            return None
        year, month, day = int(m.group(3)), int(m.group(1)), m.group(2)
    try:
        _dt.date(year, month, int(day) if day is not None else 1)
    except ValueError:
        return None
    return f"{year:04d}-{month:02d}"


def _month_bound(text, last: bool) -> str:
    """One end of --between. Rows are chosen by whole months, so a day is taken only where it changes
    nothing: the first day of the first month, or the last day of the last one."""
    import calendar

    s = str(text).strip()
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", s, re.ASCII)
    if not m or month_of(s) is None:
        raise TotalError(f"{text!r} is not a month: give --between as YYYY-MM YYYY-MM.")
    year, month = int(m.group(1)), int(m.group(2))
    if m.group(3):
        day = int(m.group(3))
        if day != (calendar.monthrange(year, month)[1] if last else 1):
            raise TotalError(f"--between chooses whole months, and {s} is inside one: give YYYY-MM, or "
                             f"{'the last day of the last month' if last else 'the first day of the first month'}.")
    return f"{year:04d}-{month:02d}"


def _parse_where(where: Sequence[str]) -> List[Tuple[str, str, str]]:
    parsed = []
    for cond in where:
        if "~" in cond and ("=" not in cond or cond.index("~") < cond.index("=")):
            name, text = cond.split("~", 1)
            parsed.append(("~", name.strip(), text.strip().casefold()))
        elif "=" in cond:
            name, value = cond.split("=", 1)
            parsed.append(("=", name.strip(), value.strip().casefold()))
        else:
            raise TotalError(f"{cond!r}: choose rows with FIELD=VALUE, or FIELD~TEXT for a field holding the text.")
    return parsed


def _wanted(rec: dict, where: Sequence[str]) -> bool:
    for op, name, want in _parse_where(where):
        cell = str(rec["fields"].get(name, ""))
        if op == "~":
            if want not in cell.casefold():
                return False
        else:
            if cell.strip().casefold() != want:
                return False
    return True


def total(ws: Workspace, table: str, sum_of: Optional[str] = None, by: Sequence[str] = (), month: Optional[str] = None,
          where: Sequence[str] = (), labels: Sequence[str] = (), between: Optional[Tuple[str, str]] = None,
          date: Optional[str] = None, exclude_ai: bool = False) -> dict:
    from . import records as R
    from .sources import list_sources, load_meta, verified_original
    from .tables import fenced_tables

    store.sync(ws)
    con = store.connect(ws)
    try:
        names = store.table_names(con)
        hidden = fenced_tables(ws, "ai", con) if exclude_ai else set()
        if table not in names:
            visible = [n for n in names if n not in hidden]
            raise TotalError(f"No table {table!r} here. Tables: {', '.join(visible) or 'none yet'}.")
        if exclude_ai and table in hidden:
            raise TotalError(f"{table} is fenced from AI; its totals are not shown here.")
        entry = store._table_entry(con, ws, table)
        if entry:
            verified_original(ws, load_meta(ws, entry["source"]))
        schema = store.table_schema(con, ws, table) or {}
        rows = [r for r in store.table_rows(ws, table, con) if not r.get("retired")]
    finally:
        con.close()
    date_col = month or date
    if between and not date_col:
        raise TotalError("--between needs a date column: give --month COLUMN or --date COLUMN.")
    if between:
        between = (_month_bound(between[0], False), _month_bound(between[1], True))
        if between[0] > between[1]:
            raise TotalError("--between: the first month must not follow the last.")
    parsed_where = _parse_where(where)
    metas = {m["id"]: m for m in list_sources(ws)}
    left_out_ai = 0
    if exclude_ai:
        visible_rows = []
        for rec in rows:
            if R.kept_out(ws, rec, "ai", metas):
                left_out_ai += 1
            else:
                visible_rows.append(rec)
    else:
        visible_rows = rows
    columns = set(schema.get("columns") or {}) | {k for rec in visible_rows for k in (rec.get("fields") or {})}
    requested = ([sum_of] if sum_of else []) + list(by) + ([month] if month else []) + ([date] if date else []) + [col for _, col, _ in parsed_where]
    for col in requested:
        if col not in columns:
            raise TotalError(f"{table} has no column {col!r} (its columns: {', '.join(sorted(columns)) or 'none'}).")
    chosen_labels = None
    if labels:
        for name in labels:
            ids = {n["other"] for n in RL.neighbors(ws, RL.label(name), types=["labeled"], exclude_ai=exclude_ai)}
            chosen_labels = ids if chosen_labels is None else chosen_labels & ids
    groups: Dict[tuple, dict] = {}
    chosen_rows: Dict[str, dict] = {}
    # Rows that are chosen but cannot be placed in a total: never dropped without a word, never guessed into one.
    left_out = {"no_date": [], "misfit": [], "export_fenced": []}
    for rec in visible_rows:
        if chosen_labels is not None and rec["id"] not in chosen_labels:
            continue
        # A row with more cells than columns may be chosen or not: its cells cannot be told apart, so neither the
        # field choices nor the dates can be put to it. It is named whatever they are.
        misfit = bool(rec.get("misfit"))
        if not misfit and not _wanted(rec, where):
            continue
        when = month_of(rec["fields"].get(date_col)) if date_col and not misfit else None
        if between and when is not None and not (between[0] <= when <= between[1]):
            continue
        reason = "misfit" if misfit else ("no_date" if between and when is None else None)
        if reason:
            left_out[reason].append(rec["id"])
            if R.kept_out(ws, rec, "export", metas):
                left_out["export_fenced"].append(rec["id"])
            continue
        key = tuple(str(rec["fields"].get(col, "")).strip() or "(blank)" for col in by) + ((when or "(no date)",) if month else ())
        g = groups.setdefault(key, {"key": list(key), "count": 0, "sum": [], "rows": [], "not_numbers": [],
                                    "export_fenced": []})
        g["count"] += 1
        g["rows"].append(rec["id"])
        chosen_rows[rec["id"]] = rec
        if R.kept_out(ws, rec, "export", metas):
            g["export_fenced"].append(rec["id"])
        if sum_of:
            value = amount(rec["fields"].get(sum_of))
            if value is None:
                g["not_numbers"].append(rec["id"])
            else:
                g["sum"].append(value)
    out_groups = sorted(groups.values(), key=lambda g: g["key"])
    for g in out_groups:
        g["sum"] = format(exact_sum(g["sum"]), "f") if sum_of else None
    every = {"count": sum(g["count"] for g in out_groups),
             "sum": format(exact_sum(Decimal(g["sum"]) for g in out_groups), "f") if sum_of else None,
             "not_numbers": sum(len(g["not_numbers"]) for g in out_groups)}
    return {"table": table, "sum_of": sum_of, "by": list(by), "month": month,
            "chosen": {"where": list(where), "labels": list(labels), "between": list(between) if between else None, "date": date},
            "groups": out_groups, "all": every, "left_out": left_out, "left_out_for_ai": left_out_ai,
            "rows_by_id": chosen_rows}


LEFT_OUT = (("no_date", "no date that can be read, so the date range cannot place it"),
            ("misfit", "more cells than the table has columns, so its values cannot be told apart and no choice can be put to it"))


def _left_out_lines(t: dict, hide_export_fenced: bool = False) -> List[str]:
    """What a total leaves out and why, in words: a row is never dropped without one."""
    lines = []
    hidden = set(t["left_out"]["export_fenced"]) if hide_export_fenced else set()
    for key, why in LEFT_OUT:
        ids = t["left_out"][key]
        if ids:
            shown = [r for r in ids if r not in hidden]
            names = ", ".join(shown[:20]) + (", …" if len(shown) > 20 else "")
            lines.append((f"1 row is in no total, with {why}" if len(ids) == 1 else f"{len(ids)} rows are in no total, each with {why}")
                         + (f" ({names})." if shown else "."))
    return lines


def _shown(rec: dict) -> str:
    f = rec["fields"]
    parts = [str(f[k]) for k in SHOWN_FIELDS if f.get(k)][:3]
    return " · ".join(parts)[:120]


def as_text(t: dict) -> str:
    head = list(t["by"]) + (["month"] if t["month"] else [])
    lines = [f"{t['table']}: " + (f"sum of {t['sum_of']}, " if t["sum_of"] else "") + f"{t['all']['count']} rows"
             + (f", total {t['all']['sum']}" if t["sum_of"] else "")]
    if not t["groups"]:
        lines.append("No rows are chosen.")
    for g in t["groups"]:
        name = " · ".join(g["key"]) if g["key"] else "all"
        lines.append(f"  {name}: {g['count']} rows" + (f", {g['sum']}" if t["sum_of"] else "")
                     + (f" ({len(g['not_numbers'])} not numbers: {', '.join(g['not_numbers'][:3])})" if g["not_numbers"] else ""))
    if head:
        lines.append(f"Grouped by {', '.join(head)}.")
    lines.extend(_left_out_lines(t))
    if t["left_out_for_ai"]:
        lines.append(f"{t['left_out_for_ai']} rows fenced from AI are left out for an assistant.")
    return "\n".join(lines)


def _export_groups(t: dict) -> Tuple[List[dict], int, Optional[str]]:
    """Groups for export (CSV/HTML): exclude every export-fenced row from visible group counts, sums,
    not-numbers, and the overall total so partially fenced groups cannot leak fenced amounts by subtraction."""
    rows_by_id = t.get("rows_by_id") or {}
    sum_of = t.get("sum_of")
    visible: List[dict] = []
    fenced_count = 0
    open_sums: List[Decimal] = []
    sum_redacted = False
    for g in t["groups"]:
        fenced_ids = set(g.get("export_fenced") or ())
        shown = [r for r in g["rows"] if r not in fenced_ids]
        hidden_n = len(g["rows"]) - len(shown)
        fenced_count += hidden_n
        if not shown:
            continue
        if hidden_n == 0:
            g_sum = g["sum"]
            g_not_numbers = list(g["not_numbers"])
        else:
            g_not_numbers = [r for r in g["not_numbers"] if r not in fenced_ids]
            if sum_of:
                if all(r in rows_by_id for r in shown):
                    vals = [v for r in shown if (v := amount(rows_by_id[r]["fields"].get(sum_of))) is not None]
                    g_sum = format(exact_sum(vals), "f")
                else:
                    g_sum = None
                    sum_redacted = True
            else:
                g_sum = None
        if sum_of and g_sum is not None:
            open_sums.append(Decimal(g_sum))
        visible.append({
            "key": g["key"],
            "count": len(shown),
            "sum": g_sum,
            "rows": shown,
            "not_numbers": g_not_numbers,
        })
    open_total = format(exact_sum(open_sums), "f") if (sum_of and not sum_redacted) else None
    return visible, fenced_count, open_total


def as_csv(t: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    head = list(t["by"]) + (["month"] if t["month"] else [])
    w.writerow([_csv_cell(v) for v in head + ["rows", "sum" if t["sum_of"] else "", "not numbers", "row ids (fenced from exports left out)", "note"]])
    visible, fenced_count, _ = _export_groups(t)
    for g in visible:
        w.writerow([_csv_cell(v) for v in g["key"]]
                   + [g["count"], g["sum"] or "", len(g["not_numbers"]), _csv_cell(" ".join(g["rows"])), ""])
    if fenced_count:
        key_cols = (["(fenced)"] + [""] * (len(head) - 1)) if head else []
        w.writerow([_csv_cell(v) for v in key_cols]
                   + [fenced_count, "", "", "", _csv_cell(f"{fenced_count} row(s) fenced from exports are counted and not shown")])
    for key, why in LEFT_OUT:  # chosen rows in no total: counted on their own line, never added to a sum
        ids = t["left_out"][key]
        if ids:
            shown = [r for r in ids if r not in t["left_out"]["export_fenced"]]
            w.writerow([""] * len(head) + [len(ids), "", "", _csv_cell(" ".join(shown)), _csv_cell(f"in no total: {why}")])
    return buf.getvalue()


def as_html(t: dict, made_by: str, figure: str = "") -> str:
    """The totals as a plain page; `figure` is the chains of the rows they add up, drawn (collator/mapdraw.py)."""
    from .mapdraw import PAGE_CSS

    e = html.escape
    head = list(t["by"]) + (["month"] if t["month"] else [])
    chosen = t["chosen"]
    how = [f"where {x}" for x in chosen["where"]] + [f"labeled {x}" for x in chosen["labels"]]
    if chosen["between"]:
        how.append(f"from {chosen['between'][0]} to {chosen['between'][1]}")
    visible_groups, fenced_count, open_total = _export_groups(t)
    if fenced_count:
        open_part = f"; open total {e(open_total)}" if (t["sum_of"] and visible_groups and open_total is not None) else ""
        summary_tail = f" ({fenced_count} fenced from exports counted and not summed{open_part})"
    else:
        summary_tail = f", total {e(t['all']['sum'])}" if t["sum_of"] else ""
    out = [theme.open_doc(f"Totals: {t['table']}", CSS + (PAGE_CSS if figure else "")),
           f"<h1>Totals: {e(t['table'])}</h1><p class=\"muted\">" + (f"Sum of {e(t['sum_of'])}; " if t["sum_of"] else "")
           + f"{t['all']['count']} rows" + summary_tail
           + (f"; chosen {e(', '.join(how))}" if how else "") + (f"; grouped by {e(', '.join(head))}" if head else "") + ".</p>",
           figure,
           "<table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "<th class=\"n\">Rows</th>"
           + ("<th class=\"n\">Sum</th>" if t["sum_of"] else "") + "<th>The rows</th></tr>"]
    rows_by_id = t["rows_by_id"]
    for g in visible_groups:
        shown = g["rows"]
        items = "".join(f"<li><code>{e(r)}</code> {e(_shown(rows_by_id[r]))}"
                        + (f" <span class=\"muted\">{e(str(rows_by_id[r]['fields'].get(t['sum_of'], '')))}</span>" if t["sum_of"] else "")
                        + (" <span class=\"muted\">(not a number)</span>" if r in g["not_numbers"] else "") + "</li>" for r in shown)
        out.append("<tr>" + "".join(f"<td>{e(k)}</td>" for k in g["key"]) + f"<td class=\"n\">{g['count']}</td>"
                   + (f"<td class=\"n\">{e(g['sum']) if g['sum'] is not None else '—'}</td>" if t["sum_of"] else "")
                   + f"<td><details><summary>{len(shown)} rows</summary><ul>{items}</ul></details></td></tr>")
    if fenced_count:
        key_cells = ("<td>(fenced)</td>" + "<td></td>" * (len(head) - 1)) if head else ""
        out.append("<tr>" + key_cells + f"<td class=\"n\">{fenced_count}</td>"
                   + ("<td class=\"n\">—</td>" if t["sum_of"] else "")
                   + f"<td><span class=\"muted\">{fenced_count} fenced rows are counted and not listed.</span></td></tr>")
    out.append("</table>")
    out.extend(f"<p>{e(line)}</p>" for line in _left_out_lines(t, hide_export_fenced=True))
    out.append(f"<p class=\"muted\">Made by {e(made_by)}. Each total names its rows; a value that is not a number is listed, never guessed. "
               "A plain page with no scripts.</p></main></body></html>")
    return "\n".join(out)


def seal(ws: Workspace, t: dict, written: List[str], by=None):
    """A receipt of a total: the table's file, the files written, the rows of each group, and the log's head."""
    from . import receipts as RC
    from .cli_receipts import source_entry
    from .records import who
    from .sources import list_sources

    import datetime as _dt
    import secrets
    import shutil
    from pathlib import Path

    meta = next((m for m in reversed(list_sources(ws)) if m.get("table") == t["table"]), None)
    files = [source_entry(ws, meta)] if meta else []
    if written:  # copies kept in the workspace, so the receipt can be checked wherever the originals go
        outputs_dir = ws.root / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)
        while True:
            stamp = _dt.datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")
            keep = outputs_dir / f"total-{stamp}-{secrets.token_hex(4)}"
            try:
                keep.mkdir(parents=False, exist_ok=False)
                break
            except FileExistsError:
                continue
        used_names: Dict[str, int] = {}
        for p in written:
            src = Path(p)
            name = src.name
            count = used_names.get(name, 0) + 1
            used_names[name] = count
            if count > 1:
                stem, suffix = src.stem, src.suffix
                dest_name = f"{stem}-{count}{suffix}"
                while dest_name in used_names:
                    count += 1
                    used_names[name] = count
                    dest_name = f"{stem}-{count}{suffix}"
                used_names[dest_name] = 1
            else:
                dest_name = name
            dest = keep / dest_name
            shutil.copyfile(src, dest)
            files.append(RC.entry(dest, "output", bases=[ws.root]))
    what = (f"the sum of {t['sum_of']} over" if t["sum_of"] else "a count of") + f" {t['all']['count']} rows of {t['table']}"
    apart = len(t["left_out"]["no_date"]) + len(t["left_out"]["misfit"])
    statement = (f"This receipt records {what}" + (f", {t['all']['sum']} in all" if t["sum_of"] else "")
                 + f", in {len(t['groups'])} group(s), each naming its rows, from the table's file with this fingerprint."
                 + (f" {apart} chosen row(s) could not be placed and are in no total; the receipt names them." if apart else ""))
    extra = {"total": {k: v for k, v in t.items() if k != "rows_by_id"}, "records": RC.log_head(ws)}
    return RC.make(ws.root / "receipts", "total", f"Totals of {t['table']}", files, statement, who(by), ws, extra)
