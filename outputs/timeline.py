"""The timeline: every dated record and table row in order, each with its proof beside it.

A record's date is its first date field that has a value, in the order the profile lists them. A table
row's is its first date column with a value (a column whose every value is a date), taking `date`,
`as_of`, `due`, `filed`, and `first_date` first, and never a column that only says when the row was
checked or entered (`last_verified`, `entered`, and the like). Records and rows with no date, retired
ones, and ones fenced from exports (by their own fences or by the sources their quotes come from) are
left out, and the timeline says how many. Given `types`, only those types and tables are kept, and the
rest are counted as not chosen. The page holds no scripts and loads nothing.
"""
from __future__ import annotations

import csv
import datetime as _dt
import html
from collections import Counter
from typing import Dict, List

from collator import VERSION, product_name
from collator import fields as F
from collator import tables as TB
from collator import theme
from collator.sources import load_meta

from checks.quote import describe

MAIN_FIELDS = ("what", "said", "label", "statement", "summary", "variable", "text", "case_id")
# A table's date columns: these first, and never those that only say when the row was checked or entered.
ROW_DATE_FIRST = ("date", "as_of", "due", "due_date", "filed", "first_date", "sent", "hearing")
ROW_DATE_NEVER = ("last_verified", "verified", "verified_on", "verified_date", "checked", "entered", "pulled",
                  "retrieved", "accessed", "created", "updated", "modified", "imported")


def _date_field(spec: dict, rec: dict):
    for name, f in spec["fields"].items():
        if f["type"] == "date" and rec["fields"].get(name):
            return name
    return None


def _row_date_column(schema: dict, rec: dict):
    cols = [c for c, v in (schema.get("columns") or {}).items()
            if v.get("type") == "date" and c.lower() not in ROW_DATE_NEVER]
    cols.sort(key=lambda c: ROW_DATE_FIRST.index(c.lower()) if c.lower() in ROW_DATE_FIRST else len(ROW_DATE_FIRST))
    return next((c for c in cols if str(rec["fields"].get(c) or "").strip()), None)


def _summary(spec: dict, rec: dict, skip: str, main_names=MAIN_FIELDS, also_skip=()):
    values = {k: v for k, v in rec["fields"].items() if k != skip and k not in also_skip and str(v).strip() != ""}
    main = next((values.pop(k) for k in main_names if k in values), None)
    if main is None and values:
        main = values.pop(next(iter(values)))
    if "value" in values:
        main = f"{main}: {values.pop('value')}" + (f" {values.pop('unit')}" if "unit" in values else "")
    details = [f"{k.replace('_', ' ')}: {v}" for k, v in values.items()]
    return main or "", details


def build(ws, recs: Dict[str, dict], include_fenced: bool = False, types=None):
    from collator import records as R
    from collator.rules import assistant_mode

    assistant = assistant_mode()
    if include_fenced and assistant:
        raise R.RecordError("An assistant cannot include fenced material (COLLATOR_ASSISTANT is set).")
    entries, left_out = [], Counter()
    names, ocr, metas = {}, set(), {}
    schemas = _schemas(ws) if any(r.get("table") for r in recs.values()) else {}
    for rec in recs.values():
        if rec["retired"]:
            left_out["retired"] += 1
            continue
        spec = ws.profile.record_types.get(rec["type"])
        schema = schemas.get(rec.get("table")) if rec.get("table") else None
        if schema is not None:
            dname = _row_date_column(schema, rec)
            main = schema.get("main") or TB.main_columns(list(rec["fields"]))
            main_names = ([main] if isinstance(main, str) else list(main)) + list(MAIN_FIELDS)
            also_skip = (schema["id"],) if schema.get("id") else ()  # the row's key is already its address
        else:
            dname = _date_field(spec, rec) if spec else None
            main_names, also_skip = MAIN_FIELDS, ()
        if not dname:
            left_out["undated"] += 1
            continue
        try:
            when = F.parse_date(str(rec["fields"][dname]))
        except F.FieldError:
            left_out["undated"] += 1
            continue
        all_fences = R.fences_of(ws, rec, metas)
        export_fenced = [label for label in all_fences if ws.profile.keeps_out([label], "export")]
        ai_fenced = [label for label in all_fences if ws.profile.keeps_out([label], "ai")] if assistant else []
        if ai_fenced or (export_fenced and not include_fenced):
            left_out["fenced"] += 1
            continue
        if types is not None and rec["type"] not in types:
            left_out["not chosen"] += 1
            continue
        evidence = []
        for ev in rec["evidence"]:
            sid = ev["at"].split("#")[0]
            if sid not in names:
                meta = metas.get(sid)
                if meta is None:
                    meta = load_meta(ws, sid)
                    metas[sid] = meta
                names[sid] = meta["original_name"]
                if meta["coverage"].get("method") in ("ocr", "mixed"):
                    ocr.add(sid)
            evidence.append({"quote": ev["quote"], "at": ev["at"], "source": names[sid], "check": ev["check"], "ocr": sid in ocr})
        main, details = _summary(spec, rec, dname, main_names, also_skip)
        entries.append({
            "date": when,
            "date_field": dname,
            "id": rec["id"],
            "type": rec["type"],
            "status": rec["status"],
            "summary": main,
            "details": details,
            "evidence": evidence,
            "fenced": sorted(export_fenced),
        })
    entries.sort(key=lambda e: (e["date"].sort_key(), e["id"]))
    return entries, left_out


def _schemas(ws) -> dict:
    from collator import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        return {t: store.table_schema(con, ws, t) or {} for t in store.table_names(con)}
    finally:
        con.close()


def by_type(entries) -> Dict[str, int]:
    """How many entries each type or table gives, for choosing which to show."""
    return dict(sorted(Counter(e["type"] for e in entries).items()))


def _counts(entries) -> str:
    c = Counter(e["status"] for e in entries)
    return ", ".join(f"{n} {s}" for s, n in sorted(c.items()))


def figure_of(ws, entries, include_fenced: bool) -> str:
    """The chains of the timeline's entries, for its page: fenced ones counted unless the page includes them."""
    from collator import mapdraw as MD
    from collator.rules import assistant_mode

    if not entries:
        return ""
    keep = (() if include_fenced else ("export",)) + (("ai",) if assistant_mode() else ())
    return MD.view_figure(ws, [en["id"] for en in entries], keep_out=keep, fid="timeline", heading="The timeline's chains")


CSV_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value) -> str:
    text = "" if value is None else str(value)
    if text and (text[0] in CSV_FORMULA_LEAD or text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@"))):
        return "'" + text
    return text


def write_csv(entries, path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["date", "record", "type", "status", "summary", "details", "quote", "source", "locator", "check"])
        for e in entries:
            base = [_csv_cell(x) for x in (e["date"].text, e["id"], e["type"], e["status"], e["summary"], "; ".join(e["details"]))]
            if not e["evidence"]:
                w.writerow(base + ["", "", "", ""])
            for ev in e["evidence"]:
                w.writerow(base + [_csv_cell(x) for x in (ev["quote"], ev["source"], ev["at"], describe(ev["check"], ev["at"]))])


CSS = """
main { max-width: 880px; }
.meta, .note { color: var(--muted); font-size: 13px; margin: 4px 0; }
.warning { box-shadow: inset 0 0 0 1px var(--critical); padding: 8px 12px; border-radius: 8px; margin: 16px 0; }
.entry { display: grid; grid-template-columns: 150px 1fr; gap: 16px; padding: 18px 0; border-top: 1px solid var(--grid); }
.date { font-weight: 500; }
.type { color: var(--muted); font-size: 10px; font-weight: 500; text-transform: uppercase; letter-spacing: .16em; }
.summary { margin: 2px 0 6px; font-size: 16px; }
.details { color: var(--ink-2); font-size: 13.5px; margin: 0 0 8px; }
.status { font-size: 12px; font-weight: 500; }
.status.verified { color: var(--brand-text); } .status.unverified, .status.contested, .status.recalled { color: var(--warning); }
.status.recorded { color: var(--ink-2); }
.source { font-size: 12px; color: var(--muted); margin: 0 0 8px; }
@media (max-width: 640px) { .entry { grid-template-columns: 1fr; gap: 4px; } }
@media print { .entry { break-inside: avoid; } }
"""


def write_html(entries, left_out, path, ws, include_fenced: bool, private=(), figure: str = "") -> None:
    """The timeline as a plain page; `figure` is the chains of its entries, drawn (collator/mapdraw.py)."""
    from collator.mapdraw import PAGE_CSS

    e = html.escape
    out = [
        theme.open_doc(f"Timeline: {ws.name}", CSS + (PAGE_CSS if figure else "")),
        f"<h1>Timeline: {e(ws.name)}</h1>",
    ]
    span = f", {entries[0]['date'].display()} to {entries[-1]['date'].display()}" if entries else ""
    out.append(f'<p class="meta">{len(entries)} entries{e(span)}. {e(_counts(entries))}.</p>')
    made = _dt.datetime.now(_dt.timezone.utc)
    made_text = f"{F.MONTHS[made.month - 1]} {made.day}, {made.year}, {made:%H:%M} UTC"
    out.append(f'<p class="meta">Made {e(made_text)} by {e(product_name())} {e(VERSION)}, {e(ws.profile.name)} profile.</p>')
    out.append(
        '<p class="note">Verified means every quote was found word for word at its place in the source. '
        "It does not mean the source is true.</p>"
    )
    gone = [f"{n} {what}" for what, n in (("without a date", left_out["undated"]), ("with fenced evidence", left_out["fenced"]), ("retired", left_out["retired"]), ("of types not chosen", left_out["not chosen"])) if n]
    if gone:
        out.append(f'<p class="note">Left out: {e("; ".join(gone))}.</p>')
    if any(ev["ocr"] for en in entries for ev in en["evidence"]):
        out.append('<p class="note">Some quotes come from text read by OCR, which can hold errors. Check those against the original.</p>')
    if include_fenced and any(en["fenced"] for en in entries):
        out.append('<p class="warning">This page includes fenced material. It is for your own use: do not share it.</p>')
    stops = [f for f in private if f["level"] == "stop"]
    if private:
        where = ", ".join(sorted({f["where"] for f in private}))
        out.append(
            f'<p class="warning">The privacy check found {len(stops)} detail(s) to fix and {len(private) - len(stops)} to look at '
            f"before this page is shared, in {e(where)}.</p>"
        )
    if figure:
        out.append(figure)
    for en in entries:
        out.append('<article class="entry">')
        out.append(f'<div><div class="date">{e(en["date"].display())}</div>')
        out.append(f'<div class="status {e(en["status"])}">{e(en["status"])}</div></div>')
        out.append(f'<div><div class="type">{e(en["type"].replace("_", " "))} · {e(en["id"])}</div>')
        out.append(f'<p class="summary">{e(en["summary"])}</p>')
        if en["details"]:
            out.append(f'<p class="details">{e("; ".join(en["details"]))}</p>')
        for ev in en["evidence"]:
            out.append(f"<blockquote>“{e(ev['quote'])}”</blockquote>")
            out.append(f'<p class="source">{e(ev["source"])} · <code>{e(ev["at"])}</code> · {e(describe(ev["check"], ev["at"]))}</p>')
        if not en["evidence"] and en["status"] != "recorded":
            out.append('<p class="source">No quote yet.</p>')
        out.append("</div></article>")
    out.append("</main></body></html>")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
