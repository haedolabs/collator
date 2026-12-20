"""The record, records, timeline, and log commands.

    collator record add <type> --set field=value ... [--quote "..." --at <locator>]... [--recalled] --why "..."
    collator record set <id> --set field=value ... [--clear field] --why "..."
    collator record quote <id> --quote "..." --at <locator> --why "..."
    collator record unquote <id> <number> --why "..."
    collator record mark <id> contested|recalled --why "..."      (and unmark)
    collator record retire <id> --why "..."
    collator record show <id>
    collator record recheck [<id>] [--fix-places] [--why "..."]
    collator records [--type T] [--status S] [--csv FILE]
    collator timeline [--type TYPE ...] [--html FILE] [--csv FILE] [--include-fenced]
    collator log [--last N] [--verify]
"""
from __future__ import annotations

import csv
import datetime as _dt
from collections import Counter
from pathlib import Path

from checks.quote import describe
from outputs import timeline as T

from . import records as R
from .sources import load_meta

PROG = "collator"


def _pairs(sets):
    values = {}
    for item in sets or []:
        name, eq, value = item.partition("=")
        if not eq or not name.strip():
            raise R.RecordError(f"--set takes field=value, not {item!r}.")
        values[name.strip()] = value
    return values


def _quotes(a):
    quotes, places = a.quote or [], a.at or []
    if len(quotes) != len(places):
        raise R.RecordError("Each --quote needs its own --at <locator>, in the same order.")
    return list(zip(quotes, places))


def _quote(ws, ev) -> str:
    """A quote as it may be shown: withheld from an assistant when its source is fenced from AI."""
    from .rules import assistant_mode, fenced_from_ai

    if assistant_mode() and fenced_from_ai(ws, load_meta(ws, ev["at"].split("#")[0])):
        return "[withheld: its source is fenced from AI]"
    return ev["quote"]


_CSV_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value) -> str:
    """Neutralize spreadsheet formula triggers in a CSV cell."""
    text = "" if value is None else str(value)
    if text and (text[0] in _CSV_FORMULA_STARTS or text.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@")):
        return "'" + text
    return text


def _print_checks(ws, rec, only_new=None):
    from .rules import assistant_mode, fenced_from_ai

    hide = assistant_mode()
    for n, ev in enumerate(rec["evidence"], 1):
        if only_new is not None and n not in only_new:
            continue
        meta = load_meta(ws, ev["at"].split("#")[0])
        if hide and fenced_from_ai(ws, meta):
            print(f"  quote {n}: [withheld: its source is fenced from AI]")
            continue
        name = meta["original_name"]
        print(f"  quote {n} ({name}): {describe(ev['check'], ev['at'])}")
        if ev["check"]["result"] == "found-elsewhere":
            print(f"    To correct the place: {PROG} record recheck {rec['id']} --fix-places")


def _ordered(ws, rec):
    """The record's fields in the order its profile lists them."""
    spec = ws.profile.record_types.get(rec["type"], {"fields": {}})["fields"]
    names = [n for n in spec if n in rec["fields"]] + [n for n in rec["fields"] if n not in spec]
    return [(n, rec["fields"][n]) for n in names]


def _summary_line(ws, rec, metas=None):
    shown = ", ".join(f"{k}: {v}" for k, v in _ordered(ws, rec)[:3])
    fences = R.fences_of(ws, rec, metas)
    return f"{rec['id']}  {rec['type']:<14} {rec['status']:<10} {shown}" + (f"  [fenced: {', '.join(fences)}]" if fences else "")


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def cmd_record_add(ws, a):
    from .rules import assistant_mode

    rec = R.create(ws, a.type, _pairs(a.set), _quotes(a), why=a.why, by=a.by, recalled=a.recalled, quote_field=a.field,
                   fences=a.fence or [])
    if assistant_mode() and R.kept_out(ws, rec, "ai"):
        print(f"{rec['id']}: {_article(rec['type'])} {rec['type'].replace('_', ' ')}, added.")
        return 0
    print(f"{rec['id']}: {_article(rec['type'])} {rec['type'].replace('_', ' ')}, {rec['status']}"
          + (f", fenced: {', '.join(rec['fences'])}." if rec["fences"] else "."))
    _print_checks(ws, rec)
    if rec["status"] == "recalled":
        print("  Marked as from memory. It stays recalled until a quote is added.")
    return 0


def cmd_record_set(ws, a):
    from .rules import assistant_mode

    rec = R.update(ws, a.id, _pairs(a.set), clear=a.clear or [], why=a.why, by=a.by)
    if assistant_mode() and R.kept_out(ws, rec, "ai"):
        print(f"{rec['id']} changed.")
        return 0
    print(f"{rec['id']} changed; now {rec['status']}.")
    from .derived import after_change

    note = after_change(ws, [rec["id"]])  # the derived items computed from it that now compute to another value
    if note:
        print(note)
    return 0


def cmd_record_quote(ws, a):
    from .rules import assistant_mode

    rec = R.add_evidence(ws, a.id, a.quote, a.at, why=a.why, by=a.by, quote_field=a.field)
    if assistant_mode() and R.kept_out(ws, rec, "ai"):
        print(f"{rec['id']}: quote added.")
        return 0
    print(f"{rec['id']}: quote {len(rec['evidence'])} added; the record is {rec['status']}.")
    _print_checks(ws, rec, only_new={len(rec["evidence"])})
    return 0


def cmd_record_unquote(ws, a):
    rec = R.remove_evidence(ws, a.id, a.number, why=a.why, by=a.by)
    print(f"{rec['id']}: quote {a.number} removed (it stays in the history); the record is {rec['status']}.")
    return 0


def cmd_record_mark(ws, a, value=True):
    rec = R.flag(ws, a.id, a.mark, value, why=a.why, by=a.by)
    print(f"{rec['id']} is now {rec['status']}.")
    return 0


def cmd_record_fence(ws, a):
    from .rules import assistant_mode

    rec = R.set_fences(ws, a.id, a.labels, why=a.why, by=a.by)
    if assistant_mode():
        print(f"{rec['id']}: fences updated.")
        return 0
    own = ", ".join(rec["fences"]) or "none"
    print(f"{rec['id']}: its own fences are now {own}; with its sources', {', '.join(R.fences_of(ws, rec)) or 'none'}.")
    return 0


def cmd_record_retire(ws, a):
    rec = R.retire(ws, a.id, why=a.why, by=a.by)
    print(f"{rec['id']} is retired. It stays in the log, with its history.")
    return 0


def cmd_record_show(ws, a):
    from .rules import assistant_mode

    hide = assistant_mode()
    recs = R.replay(ws)
    rec = recs.get(a.id)
    if hide:
        if rec is None or R.kept_out(ws, rec, "ai"):
            raise R.RecordError(f"{a.id} is not available (not found or fenced from AI).")
        fences = R.fences_of(ws, rec)
    else:
        if rec is None:
            raise R.RecordError(f"No record {a.id}.")
        fences = R.fences_of(ws, rec)
    print(f"{rec['id']}  {rec['type']}  {rec['status']}" + (f"  fenced: {', '.join(fences)}" if fences else ""))
    for k, v in _ordered(ws, rec):
        print(f"  {k}: {v}")
    for n, ev in enumerate(rec["evidence"], 1):
        print(f"  quote {n} ({ev['field']}): “{_quote(ws, ev)}”")
        print(f"    at {ev['at']}: {describe(ev['check'], ev['at'])}")
    flags = [k for k, v in rec["flags"].items() if v]
    if flags:
        print(f"  marked: {', '.join(flags)}")
    hist = R.history(ws, rec["id"])
    if hide and hist:
        with R.LogFences(ws, hist) as log_fences:
            hist = [e for e in hist if not log_fences.kept_out(e)]
    print("History:")
    for e in hist:
        print(f"  change {e['seq']}  {e['at']}  {e['by']}  {e['op']}: {e['why']}")
    return 0


def cmd_record_recheck(ws, a):
    changed = R.recheck(ws, a.id, fix_places=a.fix_places, why=a.why, by=a.by)
    if not changed:
        print("Every quote checks out as it did before." if not a.id else f"{a.id}: no change.")
        return 0
    for rid, before, after in changed:
        print(f"{rid}: {before} -> {after}" if before != after else f"{rid}: checks updated; still {after}")
    return 0


def cmd_records(ws, a):
    from .rules import assistant_mode

    hide = assistant_mode()
    if a.include_fenced and hide:
        raise R.RecordError("An assistant cannot include fenced material (COLLATOR_ASSISTANT is set).")
    metas = {}
    recs = [r for r in R.replay(ws).values() if (not a.type or r["type"] == a.type) and (not a.status or r["status"] == a.status)]
    if hide and a.type:
        from .tables import fenced_tables

        if a.type in fenced_tables(ws):
            recs = []
    ai_hidden, export_hidden = 0, 0
    if hide:
        kept = [r for r in recs if not R.kept_out(ws, r, "ai", metas)]
        ai_hidden, recs = len(recs) - len(kept), kept
    if a.csv and not a.include_fenced:
        kept = [r for r in recs if not R.kept_out(ws, r, "export", metas)]
        export_hidden, recs = len(recs) - len(kept), kept
    if ai_hidden:
        print(f"{ai_hidden} record(s) fenced from AI are left out.")
    if export_hidden:
        print(f"{export_hidden} record(s) fenced from exports are left out.")
    if a.csv:
        names = []
        for r in recs:
            for k in ws.profile.record_types.get(r["type"], {"fields": {}})["fields"]:
                if k not in names and ws.profile.record_types[r["type"]]["fields"][k]["type"] != "quote":
                    names.append(k)
        with open(a.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([_csv_cell(v) for v in ["record", "type", "status", *names, "quotes", "places", "checks"]])
            for r in recs:
                w.writerow([_csv_cell(v) for v in [
                    r["id"], r["type"], r["status"], *[r["fields"].get(k, "") for k in names],
                    " | ".join(_quote(ws, ev) for ev in r["evidence"]),
                    " | ".join(ev["at"] for ev in r["evidence"]),
                    " | ".join(ev["check"]["result"] for ev in r["evidence"]),
                ]])
        print(f"Wrote {len(recs)} records to {a.csv}.")
        return 0
    for r in recs:
        print(_summary_line(ws, r, metas))
    counts = Counter(r["status"] for r in recs)
    print(f"{len(recs)} records" + (": " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) if recs else "."))
    return 0


def _privacy_of(ws, entries):
    """The privacy check run over everything the timeline would carry out."""
    from checks import privacy

    chunks, owners, offset = [], [], 0
    for e in entries:
        values = [e["date"].text, e["date"].display(), e["id"], e["type"], e["status"], e["summary"], *e["details"]]
        for ev in e["evidence"]:
            values.extend([ev["quote"], ev["source"], ev["at"], describe(ev["check"], ev["at"])])
        text = "\n".join(str(v) for v in values) + "\n"
        chunks.append(text)
        owners.append((offset, e["id"]))
        offset += len(text)

    def place(pos):
        return next((rid for start, rid in reversed(owners) if start <= pos), "")

    return privacy.scan(ws, "".join(chunks), place)


def cmd_timeline(ws, a):
    from .rules import assistant_mode

    hide = assistant_mode()
    if a.include_fenced and hide:
        raise R.RecordError("An assistant cannot include fenced material (COLLATOR_ASSISTANT is set).")
    recs = R.replay(ws)
    ai_hidden = 0
    if hide:
        metas = {}
        visible = {rid: r for rid, r in recs.items() if not R.kept_out(ws, r, "ai", metas)}
        ai_hidden = len(recs) - len(visible)
        recs = visible
    stale = R.stale(ws, recs)
    entries, left_out = T.build(ws, recs, include_fenced=a.include_fenced, types=set(a.type) if a.type else None)
    private = [f for f in _privacy_of(ws, entries) if f["level"] in ("stop", "check")]
    stamp = _dt.datetime.now().strftime("%Y-%m-%d-%H%M")
    html_path = Path(a.html) if a.html else ws.root / "exports" / f"timeline-{stamp}.html"
    csv_path = Path(a.csv) if a.csv else ws.root / "exports" / f"timeline-{stamp}.csv"
    T.write_html(entries, left_out, html_path, ws, a.include_fenced, private, T.figure_of(ws, entries, a.include_fenced))
    T.write_csv(entries, csv_path)
    counts = Counter(e["status"] for e in entries)
    print(f"Timeline: {len(entries)} {'entry' if len(entries) == 1 else 'entries'}" + (" (" + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) + ")" if entries else "") + ".")
    print(f"  {html_path}")
    print(f"  {csv_path}")
    gone = [f"{n} {what}" for what, n in (
        ("without a date", left_out["undated"]),
        ("fenced from AI", ai_hidden),
        ("fenced from exports", left_out["fenced"]),
        ("retired", left_out["retired"]),
        ("of types not chosen", left_out["not chosen"]),
    ) if n]
    if gone:
        print(f"Left out: {'; '.join(gone)}.")
    if a.include_fenced and any(e["fenced"] for e in entries):
        print("This timeline includes fenced material. It is for your own use: do not share it.")
    if stale:
        print(f"{len(stale)} record(s) would check out differently now: {', '.join(stale[:10])}. Run {PROG} record recheck.")
    stops = [f for f in private if f["level"] == "stop"]
    if private:
        print(f"Privacy: {len(stops)} to fix and {len(private) - len(stops)} to look at before sharing:")
        for f in private[:20]:
            print(f"  {f['level']:<5} {f['where']}: {f['message']} (“{f['text']}”)")
    else:
        print("Privacy check: nothing found.")
    return 1 if stops else 0


def cmd_check(ws, a):
    import shutil

    from .cli_receipts import _stamp, _summary, seal_draft
    from .out import emit

    if a.workspace_check:
        return _check_workspace(ws, a)
    if not a.draft:
        raise R.RecordError("Give a draft to check, or --all to check the whole workspace.")
    from .checkrun import run

    names = [n.strip() for n in a.checks.split(",")] if a.checks else None
    options = {"scope": a.scope or [], "exhibits": a.exhibits, "against": a.against or [], "audiences": a.to or [],
               "sent_on": a.sent_on, "cite_editions": a.cite_edition or []}
    if a.cite_edition and a.by:
        options["by"] = a.by
    if a.draft_sha256:
        options["draft_sha256"] = a.draft_sha256
    if a.sent_on:
        from .statements import _date

        if not a.seal:
            raise R.RecordError("--sent-on goes with --seal: it is the day the sealed draft left.")
        _date(a.sent_on)
    if a.second_opinion:
        options["second_opinion"] = {"url": a.url, "model": a.model, "allow_remote": a.allow_remote}
    report, path = run(ws, a.draft, names, options)
    record_report, record_path = getattr(report, "record", None) or (report, path)  # an assistant's left material out
    folder = path.parent
    html_file, csv_file = folder / report["map_files"]["html"], folder / report["map_files"]["csv"]
    for want, have in ((a.html, html_file), (a.csv, csv_file)):
        if want:
            shutil.copyfile(have, want)
    receipt = None
    if a.seal:  # the person's own check is what is sealed, and what records the statements sent
        receipt, receipt_dir = seal_draft(ws, record_report, record_path, a.by)
        if record_report is not report:
            report["statements_recorded"] = record_report.get("statements_recorded", 0)
        if a.timestamp:
            _stamp(receipt, receipt_dir, a.timestamp)
    result = {**report, "report": str(path)}
    if receipt:
        result["receipt"] = receipt_dir.name
    if emit(a, result):
        return 1 if report["counts"].get("stop") else 0
    d, c = report["draft"], report["counts"]
    print(f"Checked {d['original_name']} ({d['id']}): {', '.join(report['checks'])}."
          + (f" For: {', '.join(report['audiences'])}." if report.get("audiences") else ""))
    if d["coverage"].get("status") != "read":
        print(f"  The draft was not fully read ({d['coverage'].get('status')}); checks see only what was read.")
    for level, title in (("stop", "Fix before it leaves"), ("check", "Look at")):
        items = [f for f in report["findings"] if f["level"] == level]
        if items:
            print(f"{title} ({len(items)}):")
            for f in items[: a.limit]:
                text = " ".join(f["text"].split())
                text = text if len(text) <= 70 else text[:69] + "…"
                print(f"  {f['check']:<8} {f['where']:<10} “{text}”: {f['message']}")
            if len(items) > a.limit:
                print(f"  and {len(items) - a.limit} more in the report.")
    print(f"Matched: {c.get('ok', 0)}. Report: {path}")
    if report.get("for_assistant"):
        print("For an AI assistant: material fenced from AI was left out of this check, the same way whatever it holds. "
              "The person's own check of this draft is kept beside it as the record's.")
    so = report.get("second_opinion")
    if so:
        print(f"Second opinion ({so['model'] or 'no model'}): {so['sent']} passages read, {so['leads']} leads; a model's findings are leads, never stops."
              + (f" Not sent: {', '.join(f'{n} {k}' for k, n in so['not sent'].items())}." if so.get("not sent") else "")
              + (f" Errors: {'; '.join(so['errors'])}" if so.get("errors") else ""))
    from .citemap import summary_lines

    for line in summary_lines(report["map"]):
        print(line)
    print(f"The citation map: {html_file}")
    for want in (a.html, a.csv):
        if want:
            print(f"  copied to {want}")
    if receipt:
        _summary(receipt, receipt_dir, ws)
        sent = receipt.get("sent")
        if sent:
            print(f"  Recorded as sent to {', '.join(sent['to'])} on {sent['on']}: {report.get('statements_recorded', 0)} statements "
                  f"({PROG} said --to {sent['to'][0]} lists what each audience was told).")
    return 1 if c.get("stop") else 0


def _check_workspace(ws, a):
    from .explore import workspace_check

    r = workspace_check(ws, quotes=not a.quick)
    from .out import emit

    table_errors = sum(t["errors"] for t in r["tables"])
    figures = r.get("stale_figures") or {}
    stale_figures = sum(figures.get(k, 0) for k in ("derived", "records", "drafts", "totals"))
    if emit(a, r):
        return 1 if (r["log"] or r["dangling"] or r["stale"] or table_errors or stale_figures or r.get("needs_fingerprint")) else 0
    problems = 0
    print("The change log: " + ("intact." if not r["log"] else f"{len(r['log'])} problem(s): " + "; ".join(r["log"][:5])))
    problems += len(r["log"])
    c = r["counts"]
    print(f"Holds {c['records and rows']} records and rows, and {c['relationships']} relationships.")
    s = r["sources"]
    print("Sources: " + ", ".join(f"{n} {k}" for k, n in sorted(s.items())) + ".")
    if r.get("needs_fingerprint"):
        problems += r["needs_fingerprint"]
        print(f"Needs a fingerprint: {r['needs_fingerprint']}. Run {PROG} reread --outdated.")
    for sid, name, why in r["unread"][: a.limit]:
        print(f"  not read: {sid} {name}" + (f" ({why})" if why else ""))
    if r.get("unread_fenced"):
        print(f"  not read, and fenced from AI: {r['unread_fenced']} (counted, not named)")
    hidden_dangling = r.get("dangling_fenced", 0)
    if r["dangling"] or hidden_dangling:
        problems += len(r["dangling"]) + hidden_dangling
        print(f"Relationships whose ends are missing: {len(r['dangling']) + hidden_dangling}"
              + (f", {hidden_dangling} of them touching material fenced from AI (counted, not named)" if hidden_dangling else ""))
        for rid, src, dst in r["dangling"][: a.limit]:
            print(f"  {rid}: {src} to {dst}")
    else:
        print("Every relationship's ends are here.")
    print(f"Leads waiting for a person to confirm: {r['leads']}.")
    if r["issues"]:
        with_gaps = [x for x in r["issues"] if x[2]]
        print(f"Issues: {len(r['issues'])}; with gaps: {len(with_gaps)}.")
        for issue, question, found in with_gaps[: a.limit]:
            print(f"  {issue}  {question[:70]}")
            for g in found[:6]:
                print(f"    - {g['text']}")
            if len(found) > 6:
                print(f"    and {len(found) - 6} more: {PROG} issue show {issue}")
    if r["disagree"]:
        print(f"Items that disagree (a date or number in a field of the same name): {len(r['disagree'])}")
        for x, y, name, vx, vy, why in r["disagree"][: a.limit]:
            print(f"  {x} and {y} ({why}): {name} is {vx} and {vy}")
    else:
        print("No two items that are one thing, or describe one file, disagree on a date or number.")
    problems += _print_tables(r["tables"], a.limit, r.get("tables_fenced", 0))
    hidden = r.get("statements_fenced") or {}
    if r.get("owed"):
        print(f"Corrections owed: {len(r['owed'])}" + " (" + ", ".join(f"{n} to {a}" for a, n in
                                                            Counter(x[1] for x in r["owed"]).items()) + f"). {PROG} owed lists them.")
    if r.get("review"):
        print(f"Statements to look at (an item changed after it was cited, or an audience was told otherwise): {len(r['review'])}.")
    if hidden.get("owed") or hidden.get("review"):
        print(f"On statements citing material fenced from AI: {hidden.get('owed', 0)} correction(s) owed and "
              f"{hidden.get('review', 0)} to look at, counted and not shown.")
    if r["stale"] is None:
        print("Quotes were not checked again (--quick).")
    elif r["stale"] or r.get("stale_fenced"):
        hidden_stale = r.get("stale_fenced", 0)
        problems += len(r["stale"]) + hidden_stale
        print(f"Records whose quotes would check out differently now: {len(r['stale']) + hidden_stale}"
              + (f": {', '.join(r['stale'][: a.limit])}" if r["stale"] else "")
              + (f" ({hidden_stale} fenced from AI, counted, not named)" if hidden_stale else "") + f". Run {PROG} record recheck.")
    else:
        print("Every quote checks out as it did.")
    if stale_figures:
        problems += stale_figures
        names = (("derived", "derived item", "derived items"), ("records", "record or row", "records and rows"),
                 ("drafts", "sealed draft", "sealed drafts"), ("totals", "sealed total", "sealed totals"))
        parts = [f"{figures[k]} {one if figures[k] == 1 else many}" for k, one, many in names if figures.get(k)]
        print(f"Resting on something changed: {', '.join(parts)}. {PROG} stale lists them, with what changed.")
    elif figures:
        print(f"No figure rests on anything changed ({figures['derived_items']} derived items).")
    return 1 if problems else 0


def _print_tables(reports, limit: int, fenced: int = 0) -> int:
    """The tables' part of the workspace check: every table with its counts, and the problems of those that have
    any. Returns the errors, which count as problems. `fenced`: tables fenced from an assistant, counted only."""
    from .cli_tables import _counts
    from .tablerules import describe_problem
    from .tables import tables_word

    if fenced:
        print(f"Tables: {tables_word(fenced)}.")
    if not reports:
        if not fenced:
            print("Tables: none.")
        return 0
    declared = sum(1 for t in reports if t["declared"])
    errors, warnings = sum(t["errors"] for t in reports), sum(t["warnings"] for t in reports)
    print(f"Tables: {len(reports)}, rules declared on {declared}; " + _counts({"errors": errors, "warnings": warnings}) + ".")
    for t in reports:
        rules = f"{t['rules']} rules" if t["declared"] else "no rules declared"
        print(f"  {t['table']} ({t['kind']}, {t['rows']} rows, {rules}): {_counts(t)}"
              + (f", and {t['hidden']} on rows kept from AI assistants" if t["hidden"] else ""))
        shown = t["problems"][:min(limit, 10)]  # every problem: collator tables NAME
        for x in shown:
            print(f"    {x['level']:<8}{describe_problem(x)}")
        if len(t["problems"]) > len(shown):
            print(f"    and {len(t['problems']) - len(shown)} more: {PROG} tables {t['table']}")
    return errors


def cmd_private(ws, a):
    from checks import privacy

    if a.action == "add":
        added = privacy.add_terms(ws, a.terms)
        print(f"Added {len(added)} private term(s)." if added else "Already listed.")
    elif a.action == "remove":
        from .rules import ai_shell

        if ai_shell():
            raise R.RecordError(f"Only the person removes a private term, in their own terminal: an AI assistant cannot "
                                f"(this runs in an AI assistant's shell). Run it yourself: {PROG} private remove ...")
        removed = privacy.remove_terms(ws, a.terms)
        print(f"Removed {len(removed)} private term(s).")
    else:
        from .rules import assistant_mode

        listed = privacy.terms(ws)
        if assistant_mode():
            print(f"{len(listed)} private term(s). They are not shown to an assistant; the privacy check uses them.")
            return 0
        for t in listed:
            print(t)
        print(f"{len(listed)} private term(s), kept in {privacy.TERMS_FILE}.")
    return 0


def cmd_public(ws, a):
    from checks import privacy

    from .rules import ai_shell

    name = privacy.PUBLIC_FILE
    if a.action in ("add", "remove") and ai_shell():
        raise R.RecordError(f"Only the person changes what a filing may carry, in their own terminal: an AI assistant cannot "
                            f"(this runs in an AI assistant's shell). Run it yourself: {PROG} public {a.action} ...")
    if a.action == "add":
        added = privacy.add_terms(ws, a.terms, name)
        print(f"Added {len(added)} contact detail(s) a filing may carry." if added else "Already listed.")
    elif a.action == "remove":
        print(f"Removed {len(privacy.remove_terms(ws, a.terms, name))} contact detail(s).")
    else:
        listed = privacy.terms(ws, name)
        for t in listed:
            print(t)
        print(f"{len(listed)} contact detail(s) a filing may carry, kept in {name}; the privacy check does not flag them.")
    return 0


def cmd_log(ws, a):
    if a.verify:
        problems = R.verify_log(ws)
        if problems:
            print(f"The change log has {len(problems)} problem(s):")
            for p in problems:
                print(f"  {p}")
            return 1
        n = len(R.read_log(ws))
        print(f"The change log holds {n} change(s), each following from the one before.")
        return 0
    if a.last < 1:
        raise R.RecordError("--last must be at least 1.")
    from .rules import assistant_mode

    entries = R.read_log(ws)
    shown, withheld = entries[-a.last:], 0
    if assistant_mode():  # a change touching anything fenced from AI is counted, never shown
        with R.LogFences(ws, entries) as fences:
            visible = [e for e in shown if not fences.kept_out(e)]
        withheld, shown = len(shown) - len(visible), visible
    for e in shown:
        done = " ".join(filter(None, (e["op"], e.get("action"), e.get("record", ""))))
        print(f"change {e['seq']}  {e['at']}  {e['by']}  {done}: {e['why']}")
    note = ""
    if withheld:
        note = (f"; {'' if len(entries) <= a.last else f'of the last {a.last}, '}{withheld} about material fenced from AI "
                f"{'is' if withheld == 1 else 'are'} not shown")
    print(f"{len(entries)} change(s) in all{note}.")
    return 0


def add_parsers(sub, common, workspace_of):
    """Registers the commands. `workspace_of(args)` opens the workspace."""

    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    by = {"help": "who is making the change (default: COLLATOR_BY, or your user name)"}
    rec = sub.add_parser("record", help="add, change, check, or read one record")
    rsub = rec.add_subparsers(dest="record_command", required=True)

    p = rsub.add_parser("add", parents=[common], help="add a record")
    p.add_argument("type")
    p.add_argument("--set", action="append", metavar="FIELD=VALUE")
    p.add_argument("--quote", action="append", help="the exact words, as the source has them")
    p.add_argument("--at", action="append", metavar="LOCATOR", help="where the quote is, such as src-...#p2:l4-6")
    p.add_argument("--field", help="which quote field, when the type has more than one")
    p.add_argument("--recalled", action="store_true", help="from memory, with no quote yet")
    p.add_argument("--fence", action="append", metavar="LABEL", help="fence the record itself, as a source is fenced")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_add))

    p = rsub.add_parser("fence", parents=[common], help="set a record's own fences (none clears them)")
    p.add_argument("id")
    p.add_argument("labels", nargs="*", metavar="LABEL")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_fence))

    p = rsub.add_parser("set", parents=[common], help="change fields")
    p.add_argument("id")
    p.add_argument("--set", action="append", metavar="FIELD=VALUE")
    p.add_argument("--clear", action="append", metavar="FIELD")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_set))

    p = rsub.add_parser("quote", parents=[common], help="add a quote")
    p.add_argument("id")
    p.add_argument("--quote", required=True)
    p.add_argument("--at", required=True, metavar="LOCATOR")
    p.add_argument("--field")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_quote))

    p = rsub.add_parser("unquote", parents=[common], help="remove a quote (it stays in the history)")
    p.add_argument("id")
    p.add_argument("number", type=int)
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_unquote))

    for name, value in (("mark", True), ("unmark", False)):
        p = rsub.add_parser(name, parents=[common], help=f"{name} a record as contested or recalled")
        p.add_argument("id")
        p.add_argument("mark", choices=R.FLAGS)
        p.add_argument("--why", required=True)
        p.add_argument("--by", **by)
        p.set_defaults(func=run(lambda ws, a, v=value: cmd_record_mark(ws, a, v)))

    p = rsub.add_parser("retire", parents=[common], help="withdraw a record (it stays in the history)")
    p.add_argument("id")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_retire))

    p = rsub.add_parser("show", parents=[common], help="a record, its quotes and checks, and its history")
    p.add_argument("id")
    p.set_defaults(func=run(cmd_record_show))

    p = rsub.add_parser("recheck", parents=[common], help="check quotes again")
    p.add_argument("id", nargs="?")
    p.add_argument("--fix-places", action="store_true", help="move a quote's place to where it was found")
    p.add_argument("--why")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_record_recheck))

    p = sub.add_parser("records", parents=[common], help="list the records")
    p.add_argument("--type")
    p.add_argument("--status", choices=R.STATUSES)
    p.add_argument("--csv", metavar="FILE", help="write them to a CSV file, one column per field")
    p.add_argument("--include-fenced", action="store_true", help="with --csv, keep records fenced from exports, for your own use only")
    p.set_defaults(func=run(cmd_records))

    p = sub.add_parser("timeline", parents=[common], help="the dated records and table rows in order, with their proof")
    p.add_argument("--type", action="append", metavar="TYPE", help="only this record type or table (again for more)")
    p.add_argument("--html", metavar="FILE")
    p.add_argument("--csv", metavar="FILE")
    p.add_argument("--include-fenced", action="store_true", help="for your own use only")
    p.set_defaults(func=run(cmd_timeline))

    p = sub.add_parser("check", parents=[common], help="check a draft before it leaves, or the whole workspace")
    p.add_argument("draft", nargs="?")
    p.add_argument("--all", dest="workspace_check", action="store_true",
                   help="check the whole workspace: quotes, relationships, leads, unread files, and the log")
    p.add_argument("--quick", action="store_true", help="with --all: skip checking every quote again")
    p.add_argument("--checks", help="a comma-separated list; the default is the profile's checks_before_export")
    p.add_argument("--limit", type=int, default=40, help="how many findings of each level to print")
    p.add_argument("--scope", action="append", metavar="ITEM",
                   help="what the draft should cover, for the map's gaps: a label, a table, or an item and what is related to it")
    p.add_argument("--exhibits", metavar="FILING", help="the filing whose exhibits the draft cites, when its own folder does not say")
    p.add_argument("--cite-edition", action="append", metavar="CITATION=EDITION[:ENTRY]",
                   help="use a specific attached collection@edition for this citation (repeatable)")
    p.add_argument("--draft-sha256", metavar="HASH", help="require these exact draft bytes before applying a reviewed edition choice")
    p.add_argument("--against", action="append", metavar="ITEM",
                   help="what was said before, for the consistency check: a source, a label, or a sealed draft (drf-…)")
    p.add_argument("--html", metavar="FILE", help="also save the citation map, a plain page, here")
    p.add_argument("--csv", metavar="FILE", help="also save the citation map as CSV here")
    p.add_argument("--to", action="append", metavar="AUDIENCE",
                   help="who it is for, such as court or journal; repeat for each (a filing goes to the court and the other side)")
    p.add_argument("--seal", action="store_true",
                   help="keep a receipt of the draft, the report, the map, and the sources it rests on; with --to, it is recorded as sent")
    p.add_argument("--sent-on", metavar="DATE", help="with --seal: the day it was sent, when not today (YYYY-MM-DD)")
    p.add_argument("--timestamp", metavar="URL", help="with --seal: an RFC 3161 time-stamping authority")
    p.add_argument("--second-opinion", action="store_true",
                   help="also ask a local model whether each passage claims more than it cites; its findings are leads, never stops")
    p.add_argument("--url", help="with --second-opinion: an OpenAI-compatible address (default: the Local Models Hub on this computer)")
    p.add_argument("--model", help="with --second-opinion: the model's name (default: a model the server has loaded)")
    p.add_argument("--allow-remote", action="store_true", help="with --second-opinion: allow a model that is not on this computer")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_check))

    p = sub.add_parser("private", parents=[common], help="names and terms that must never leave")
    p.add_argument("action", choices=("add", "remove", "list"))
    p.add_argument("terms", nargs="*")
    p.set_defaults(func=run(cmd_private))

    p = sub.add_parser("public", parents=[common],
                       help="contact details a filing must carry (your signature block, the service list): not flagged by the privacy check")
    p.add_argument("action", choices=("add", "remove", "list"))
    p.add_argument("terms", nargs="*")
    p.set_defaults(func=run(cmd_public))

    p = sub.add_parser("log", parents=[common], help="the change log")
    p.add_argument("--last", type=int, default=20)
    p.add_argument("--verify", action="store_true", help="check that no earlier line was changed or removed")
    p.set_defaults(func=run(cmd_log))
