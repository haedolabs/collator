"""Commands for tables: take one in, list them, and see how a file would be read before taking it in."""
from __future__ import annotations

import json
from collections import Counter
from typing import Optional

from . import tables as TB

PROG = "collator"


def _schema_from_args(a) -> dict:
    sch = {}
    if a.id:
        sch["id"] = a.id
    if a.rests_on:
        sch["rests_on"] = []
        for spec in a.rests_on:
            parts = spec.split(":")
            sch["rests_on"].append({"source": parts[0], "quote": parts[1] if len(parts) > 1 and parts[1] else None,
                                    "locator": parts[2] if len(parts) > 2 and parts[2] else None})
    if a.describes:
        sch["describes"] = a.describes
    if a.link:
        sch["links"] = []
        for spec in a.link:
            col, rtype, table = (spec.split(":") + ["", ""])[:3]
            if table.startswith("@"):
                sch["links"].append({"column": col, "type": rtype, "table_column": table[1:]})
            else:
                sch["links"].append({"column": col, "type": rtype, "table": table})
    if a.schema:
        with open(a.schema, encoding="utf-8") as f:
            sch.update(json.load(f))
    if getattr(a, "role", None) == "never-repeat":
        sch.setdefault("never_repeat", True)
    if getattr(a, "role", None) == "issues":
        sch["issues"] = True
    return sch


def cmd_add_table(ws, a):
    if a.show:
        rows = TB.read_rows(a.file)
        sch = TB.infer(rows)
        sch.update(_schema_from_args(a))
        print(json.dumps(sch, indent=2, ensure_ascii=False))
        for note in TB.shape_notes(a.file):
            print(f"Check the file: {note}")
        print(f"{len(rows)} rows. Nothing was taken in (--show).")
        return 0
    if not a.why:
        raise TB.TableError("Give --why: every change carries a reason.")
    r = TB.add_table(ws, a.file, name=a.name, schema=_schema_from_args(a), base=a.base, why=a.why, by=a.by,
                     fences=a.fence or [])
    print(f"Table {r['table']}: {r['rows']} rows from {r['source']}.")
    if r["quotes"]:
        print(f"  Quotes checked: {r['quotes']}; found word for word: {r['found']}.")
    if r["unresolved"]:
        print(f"  Rows naming a file that is not in this workspace: {r['unresolved']}.")
    if r["describes"]:
        print(f"  Rows describing a source: {r['describes']}.")
    for note in r.get("notes", ()):
        print(f"  Check the file: {note}")
    if r["schema"].get("never_repeat"):
        cols = r["schema"]["never_repeat"]
        print(f"  A never-repeat list: patterns in {cols['pattern']}" + "".join(
            f", {role} in {cols[role]}" for role in ("instead", "exempt", "note") if cols.get(role)) + ".")
    _rules_line(ws, r["table"])
    return 0


def _rules_line(ws, table, declared_only=True):
    """One line on what a table's rules find, when it has rules declared (or always)."""
    from . import tablerules as TR

    if declared_only and table not in TR.entries(ws):
        return None
    rep = TR.check_tables(ws, [table])[0]
    print(f"  Rules: {rep['rules']} declared; {_counts(rep)}" + (f" ({PROG} tables {table})" if rep["errors"] or rep["warnings"] else "."))
    return rep


def _counts(rep) -> str:
    e, w = rep["errors"], rep["warnings"]
    if not e and not w:
        return "nothing wrong"
    return " and ".join(x for x in ((f"{e} error{'s' if e != 1 else ''}" if e else ""),
                                    (f"{w} warning{'s' if w != 1 else ''}" if w else "")) if x)


def _hidden_tables(ws) -> set:
    """For an AI assistant, the tables fenced from it as a whole: counted, never named. For the person, none."""
    from .rules import assistant_mode

    return TB.fenced_tables(ws) if assistant_mode() else set()


def refuse_fenced_table(ws, name: str, what: str) -> None:
    """An assistant names a table fenced from AI: refused, as an item fenced from AI is everywhere."""
    if name in _hidden_tables(ws):
        raise TB.TableError(f"{name} is fenced from AI; {what} not shown here.")


def _fenced_keys(ws, name: str, with_retired: bool = True, for_ai: Optional[bool] = None) -> list:
    """For an AI assistant (assistant mode, unless `for_ai` says), (key, fenced only through what it rests on) for each
    row of a table fenced from it (by the table's file, their paths, or the files they rest on), one per row, in the
    file's order; for the person, none."""
    from .rules import assistant_mode

    if not (assistant_mode() if for_ai is None else for_ai):
        return []
    from . import records as R
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        metas = store._Fences(con)
        return [(rec["id"].split("/", 1)[1], R.proof_only(ws, rec, "ai", metas)) for rec in store.table_rows(ws, name, con)
                if (with_retired or not rec.get("retired")) and ws.profile.keeps_out(R.fences_of(ws, rec, metas), "ai")]
    finally:
        con.close()


def _rows_fenced(ws, name: str, with_retired: bool = True) -> int:
    return len(_fenced_keys(ws, name, with_retired))


def cmd_tables(ws, a):
    from . import store
    from .rules import assistant_mode

    if getattr(a, "table", None):
        return _table_view(ws, a)
    hide_ai = assistant_mode()
    store.sync(ws)
    con = store.connect(ws)
    try:
        all_rows = con.execute("select tbl, status from rows where id like '%/%'").fetchall()
        counts = Counter(t for t, _ in all_rows)
        statuses = {t: Counter() for t in counts}
        fenced_counts = Counter()
        hidden = _hidden_tables(ws) & set(counts)
        if hide_ai:
            from . import records as R

            metas = store._Fences(con)
            for t in sorted(set(counts) - hidden):
                for rec in store.table_rows(ws, t, con):
                    if ws.profile.keeps_out(R.fences_of(ws, rec, metas), "ai"):
                        fenced_counts[t] += 1
                    else:
                        statuses[t][rec["status"]] += 1
        else:
            for t, status in all_rows:
                statuses[t][status] += 1
    finally:
        con.close()
    if not counts:
        print(f"No tables yet: {PROG} add-table FILE --why ...")
        return 0
    from . import tablerules as TR

    declared = TR.entries(ws)
    for t in sorted(set(counts) - hidden):
        parts = [f"{n} {s}" for s, n in sorted(statuses[t].items())]
        if fenced_counts[t]:
            parts.append(f"{fenced_counts[t]} fenced from AI")
        detail = ", ".join(parts)
        print(f"{t}: {counts[t]} rows ({detail})" + (" · rules declared" if t in declared else ""))
    if hidden:
        print(TB.tables_word(len(hidden)) + ".")
    print(f"Each table's rules and what they find: {PROG} tables NAME, or {PROG} check --all.")
    return 0


def _table_view(ws, a):
    """One table: its rows, its rules, and every problem they find, with counts."""
    from . import tablerules as TR
    from .out import emit

    refuse_fenced_table(ws, a.table, "its rows and rules are")
    rep = TR.check_tables(ws, [a.table])[0]
    shown = TR.shown_to_ai(ws, a.table)
    if shown:
        rep["shown_to_ai"] = shown
    if emit(a, rep):
        return 1 if rep["errors"] else 0
    kind = {"owned": "owned by this workspace", "file": "read from its file", "relationships": "read as relationships",
            "never-repeat": "a never-repeat list"}[rep["kind"]]
    rows = f"{rep['rows']} row{'s' if rep['rows'] != 1 else ''}" + (f", {rep['live']} live" if rep["live"] != rep["rows"] else "") \
        + (f", and {rep['retired']} retired" if rep["retired"] else "")
    print(f"{rep['table']}: {kind}, {rows}.")
    d = rep["declaration"]
    if rep["declared"]:
        print(f"Rules: {rep['rules']} declared" + (f", from the profile's {d['from']!r}" if d and d.get("from") else "")
              + (f", by {d['by']} on {d['at'][:10]}: {d['why']}" if d else "")
              + (f"; and {rep['built_in']} every table has." if rep["built_in"] else "."))
    else:
        print(f"Rules: none declared; {rep['built_in']} every table has (its key, and its columns' types). "
              f"Declare some: {PROG} table-rules {rep['table']} --set FILE --why ...")
    if shown:
        print(f"Shown to an AI assistant of a row fenced from AI only through what it rests on: its key and {', '.join(shown)}, "
              f"every other cell blank; the person's decision, in its rules. The files behind such a row stay closed.")
    print(f"Found: {_counts(rep)}." + (f" {rep['hidden']} more on rows kept from AI assistants." if rep["hidden"] else ""))
    if rep["by_rule"]:
        print("By rule: " + "; ".join(f"{x['rule']} {x['count']} {x['level']}{'s' if x['count'] != 1 else ''}" for x in rep["by_rule"]))
    for level, title in (("error", "Errors"), ("warning", "Warnings")):
        items = [x for x in rep["problems"] if x["level"] == level]
        if items:
            print(f"{title} ({len(items)}):")
            for x in items[: a.limit]:
                print("  " + TR.describe_problem(x))
            if len(items) > a.limit:
                print(f"  and {len(items) - a.limit} more (--limit N, or --json).")
    return 1 if rep["errors"] else 0


def cmd_table_rules(ws, a):
    """A table's rules: shown, declared from a file or an offer of the profile, or turned off."""
    from . import tablerules as TR
    from .out import emit

    offers = TR.offers(ws)
    if a.offer:
        if a.offer not in offers:
            raise TB.TableError(f"The profile ({ws.profile.name}) offers no rules named {a.offer!r}"
                                + (f"; it offers {', '.join(sorted(offers))}." if offers else "; it offers none."))
        print(json.dumps(offers[a.offer], indent=2, ensure_ascii=False))
        return 0
    if a.offers or not a.table:
        declared = TR.entries(ws)
        hidden = _hidden_tables(ws) & set(declared)
        declared = {t: e for t, e in declared.items() if t not in hidden}
        data = {"declared": {t: {k: e.get(k) for k in ("from", "by", "at", "why", "seq")} for t, e in declared.items()},
                "offers": {n: o.get("description", "") for n, o in offers.items()}}
        if hidden:
            data["fenced"] = len(hidden)
        if emit(a, data):
            return 0
        if declared and not a.offers:
            print("Tables with rules declared:")
            for t, e in sorted(declared.items()):
                print(f"  {t}: by {e.get('by')} on {str(e.get('at'))[:10]}" + (f", from the offer {e['from']!r}" if e.get("from") else "")
                      + f": {e.get('why')}")
        elif not a.offers:
            print("No table has rules declared" + (" that an assistant may see." if hidden else "."))
        if hidden and not a.offers:
            print(f"  {TB.tables_word(len(hidden))}.")
        if offers:
            print(f"The profile ({ws.profile.name}) offers rules for these tables; none applies until you adopt it:")
            for n, o in sorted(offers.items()):
                print(f"  {n}: {o.get('description', '')}")
            print(f"Adopt one: {PROG} table-rules TABLE --adopt OFFER --why ...; see one first: {PROG} table-rules --offer OFFER")
        else:
            print(f"The profile ({ws.profile.name}) offers no rules for tables.")
        return 0
    chosen = [x for x in (a.set, a.adopt, a.off) if x]
    if len(chosen) > 1 or (chosen and (a.shown_to_ai or a.shown_to_ai_none)):
        raise TB.TableError("Give one of --set FILE, --adopt OFFER, --off, or --shown-to-ai.")
    if a.shown_to_ai or a.shown_to_ai_none:  # the person's decision; the rest of the table's rules stay as they are
        if a.shown_to_ai and a.shown_to_ai_none:
            raise TB.TableError("Give --shown-to-ai COLUMN, or --shown-to-ai-none, not both.")
        cols = [c.strip() for spec in (a.shown_to_ai or []) for c in spec.split(",") if c.strip()]
        r = TR.set_shown_to_ai(ws, a.table, cols, why=a.why, by=a.by)
        if emit(a, {"table": a.table, "seq": r["seq"], "shown_to_ai": cols or None}):
            return 0
        if cols:
            print(f"{a.table}: an AI assistant is shown {', '.join(cols)} of a row fenced from AI only through what it rests on, "
                  f"and nothing else of it [change {r['seq']}]. A table fenced as a whole stays closed, as do the files the "
                  f"rows rest on.")
        else:
            print(f"{a.table}: an AI assistant is shown no column of a row fenced from AI again [change {r['seq']}].")
        return 0
    refuse_fenced_table(ws, a.table, "its rules are")
    if chosen and _rows_fenced(ws, a.table):
        raise TB.TableError(f"{a.table} has rows fenced from AI: the person declares its rules, since what a rule finds on "
                            f"rows an assistant cannot see would tell what they hold. Run it in your own terminal.")
    if not chosen:
        declared = TR.entries(ws).get(a.table)
        if emit(a, {"table": a.table, "rules": declared.get("rules") if declared else None,
                    "declaration": {k: declared.get(k) for k in ("from", "by", "at", "why", "seq")} if declared else None}):
            return 0
        if declared is None:
            print(f"{a.table}: no rules declared. Declare them: {PROG} table-rules {a.table} --set FILE --why ..."
                  + (f", or adopt an offer of the profile ({', '.join(sorted(offers))}) with --adopt OFFER." if offers else "."))
            return 0
        print(f"{a.table}: rules declared by {declared.get('by')} on {str(declared.get('at'))[:10]}"
              + (f", from the profile's offer {declared['from']!r}" if declared.get("from") else "") + f": {declared.get('why')}")
        print(json.dumps(declared["rules"], indent=2, ensure_ascii=False))
        return 0
    if a.off:
        decl, offer = None, None
    elif a.adopt:
        if a.adopt not in offers:
            raise TB.TableError(f"The profile ({ws.profile.name}) offers no rules named {a.adopt!r}"
                                + (f"; it offers {', '.join(sorted(offers))}." if offers else "; it offers none."))
        decl, offer = {k: v for k, v in offers[a.adopt].items()}, a.adopt
    else:
        with open(a.set, encoding="utf-8") as f:
            try:
                decl = json.load(f)
            except json.JSONDecodeError as e:
                raise TB.TableError(f"{a.set} is not JSON: {e}")
        offer = None
    if not a.show and not a.why:
        raise TB.TableError("Give --why: every change carries a reason.")
    r = TR.declare(ws, a.table, decl, why=a.why, by=a.by, offer=offer, dry_run=a.show)
    rep = r["report"]
    if emit(a, {"table": a.table, "seq": r["seq"], "written": not a.show, "notes": r["notes"], "report": rep}):
        return 0
    if a.show:
        print(f"{a.table}, under these rules: {_counts(rep)}. Nothing was declared (--show).")
    elif decl is None:
        print(f"{a.table}: rules turned off [change {r['seq']}]. Every table's own checks remain (its key, and its columns' types).")
    else:
        print(f"{a.table}: {rep['rules']} rules declared [change {r['seq']}]; the table now has {_counts(rep)}.")
    for note in r["notes"]:
        print("  " + note)
    for x in rep["problems"][: a.limit]:
        print(f"  {x['level']:<8}{TR.describe_problem(x)}")
    if len(rep["problems"]) > a.limit:
        print(f"  and {len(rep['problems']) - a.limit} more: {PROG} tables {a.table}")
    if not a.show and decl is not None and rep["kind"] == "owned":
        print("A change to its rows that would add an error is refused from now on; one that would add a warning says so.")
    return 0


def cmd_total(ws, a):
    from . import VERSION, product_name
    from . import totals as T
    from .rules import assistant_mode

    t = T.total(ws, a.table, a.sum, a.group or [], a.month, a.where or [], a.label or [],
                tuple(a.between) if a.between else None, a.date, exclude_ai=assistant_mode())
    from .out import emit

    if emit(a, {k: v for k, v in t.items() if k != "rows_by_id"}):
        return 0
    print(T.as_text(t))
    written = []
    if a.html:
        from . import mapdraw as MD

        figure = MD.view_figure(ws, sorted(t["rows_by_id"]), keep_out=("export",) + (("ai",) if assistant_mode() else ()),
                                fid="total", heading="The rows these totals add up, and their chains") if t["rows_by_id"] else ""
        with open(a.html, "w", encoding="utf-8") as f:
            f.write(T.as_html(t, f"{product_name()} {VERSION}", figure))
        written.append(a.html)
        print(f"The page: {a.html}")
    if a.csv:
        with open(a.csv, "w", encoding="utf-8", newline="") as f:
            f.write(T.as_csv(t))
        written.append(a.csv)
        print(f"The CSV: {a.csv}")
    if a.seal:
        receipt, folder = T.seal(ws, t, written, a.by)
        print(f"Receipt {folder.name}: the table's file, the totals, and the rows of each, sealed.")
    return 0


def _meaning_after(ws) -> str:
    """Brings meaning search up to date for what just changed, when it is set up and the hub answers; a note."""
    from . import meaning as M

    if not M.enabled() or not M.path(ws).exists():
        return ""
    try:
        r = M.refresh(ws)
    except Exception as e:  # the hub off: search falls back to words for the changed rows until the next refresh
        return f"meaning search not refreshed ({str(e)[:80]}): run {PROG} meaning --refresh later"
    return f"meaning search: {r['sent']} sent" if r["sent"] else ""


def cmd_own_table(ws, a):
    from . import owned as O

    r = O.own(ws, a.table, why=a.why, by=a.by, base=a.base)
    if getattr(a, "json", False):
        print(json.dumps(r))
        return 0
    print(f"{r['table']} is now owned by this workspace: {r['rows']} rows, kept in its change log. Change rows with "
          f"{PROG} row add, set, or retire; write the file with {PROG} export-table {r['table']}.")
    _rules_line(ws, r["table"])
    return 0


def cmd_export_table(ws, a):
    import sys

    from . import owned as O
    from . import tablerules as TR
    from .rules import assistant_mode

    view = bool(getattr(a, "assistant_view", False))
    if view and a.to and a.to != "-":
        raise TB.TableError(f"An assistant's view of {a.table} is for reading, never the table: it is not written to a file. "
                            f"Anything that needs the whole table is run by the person: {PROG} export-table {a.table} --to FILE")
    for_ai = assistant_mode() or view  # the person may look at what an assistant is shown, too
    if for_ai and a.table in TB.fenced_tables(ws):
        raise TB.TableError(f"{a.table} is fenced from AI; its rows are not shown here.")
    fenced = _fenced_keys(ws, a.table, with_retired=a.with_retired, for_ai=for_ai)  # (key, fenced only through its proof)
    declared = TR.shown_to_ai(ws, a.table) if fenced else None
    opened: set = set()
    n = len(fenced)
    rows = f"{n} row{'s' if n != 1 else ''} fenced from AI"
    if fenced and not view:  # the bytes would not be the table's file, and a file written from them would lose rows
        raise TB.TableError(f"{a.table}: {rows} {'is' if n == 1 else 'are'} left out, so an assistant does not export it: what it "
                            f"wrote would not be the table. Export it in your own terminal. "
                            + (f"An assistant's view of it, for reading and never the table: {PROG} export-table {a.table} "
                               f"--assistant-view" if declared else
                               f"The person can declare what an assistant is shown of a row fenced only through what it rests "
                               f"on: {PROG} table-rules {a.table} --shown-to-ai COLUMN --why ..."))
    blank = None
    if fenced and declared:  # the person's decision: a row's key and these columns, and nothing else of it
        from . import store

        store.sync(ws)
        con = store.connect(ws)
        try:
            schema = store.table_schema(con, ws, a.table) or {}
            idc = schema.get("id")
        finally:
            con.close()
        proof = set(TR.proof_columns(schema))
        opened = {k for k, proof_only in fenced if proof_only}
        keep_cols = ([idc] if idc and idc not in proof else []) + declared
        blank = (opened, list(dict.fromkeys(keep_cols)))
        if idc and idc not in proof and idc not in declared:  # its key, kept as its address, is said once
            declared = ["its key"] + declared
    left = {k for k, _ in fenced if k not in opened}
    shown_n = sum(1 for k, _ in fenced if k in opened)
    left_n = len(fenced) - shown_n
    data = O.export(ws, a.table, with_retired=a.with_retired, kind=a.format, blank=blank, drop=left)
    if view:  # for reading: what it shows, and how many rows it leaves out, in a line a script can test
        if shown_n:
            print(f"{a.table}: an assistant's view, for reading, never the table: {shown_n} row{'s' if shown_n != 1 else ''} "
                  f"resting on proof fenced from AI {'shows' if shown_n == 1 else 'show'} only {', '.join(declared)}, as the person "
                  f"declared, every other cell blank.", file=sys.stderr)
        else:
            print(f"{a.table}: an assistant's view, for reading, never the table.", file=sys.stderr)
        print(f"{left_n} {'row' if left_n == 1 else 'rows'} fenced from AI left out of this view.", file=sys.stderr)
    if not a.to or a.to == "-":
        sys.stdout.buffer.write(data)
        return 0
    from .fsutil import write_bytes_atomic

    write_bytes_atomic(a.to, data)
    print(f"{a.table}: {len(data):,} bytes written to {a.to}.", file=sys.stderr)
    return 0


def _pairs(items):
    values = {}
    for item in items or []:
        col, eq, value = item.partition("=")
        if not eq:
            raise TB.TableError(f"{item!r}: write a value as COLUMN=VALUE.")
        values[col.strip()] = value
    return values


def cmd_row(ws, a):
    from . import owned as O

    from . import tablerules as TR

    if a.action == "apply":
        src = a.table
        import sys

        text = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
        changes = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        if not a.key:
            raise TB.TableError(f"{PROG} row {a.action} TABLE KEY [COLUMN=VALUE ...] --why ...")
        changes = [{"table": a.table, "action": a.action, "key": a.key, "values": _pairs(a.values), "why": a.why}]
    found = {}
    try:
        done = O.write_many(ws, changes, by=a.by, report=found)
    except O.Refused as e:
        if getattr(a, "json", False):
            print(json.dumps({"written": False, "problems": e.problems, "rules": e.rule_problems, "hidden": e.hidden}, ensure_ascii=False))
            return 2
        raise
    note = "" if a.no_meaning else _meaning_after(ws)
    from .derived import after_change

    moved = after_change(ws, [e["record"] for e in done])  # the derived items computed from these rows that moved
    if getattr(a, "json", False):
        print(json.dumps({"changes": [{"row": e["record"], "action": e["action"], "changed": e["changed"], "seq": e["seq"],
                                       "quotes": [ev["check"]["result"] for ev in e["evidence"]]} for e in done], "meaning": note,
                          "warnings": found.get("warnings", []), "kept": found.get("kept", [])}, ensure_ascii=False))
        return 0
    for e in done:
        what = ", ".join(e["changed"]) if e["changed"] else ("retired" if e["action"] == "retire" else "no column changed")
        quotes = [ev["check"]["result"] for ev in e["evidence"]]
        print(f"{e['record']}: {e['action']} ({what})" + (f"; quotes: {', '.join(quotes)}" if quotes else "") + f"  [change {e['seq']}]")
    if found.get("warnings"):
        print(f"Look at ({len(found['warnings'])} warning{'s' if len(found['warnings']) != 1 else ''} the rules found in this change):")
        for x in found["warnings"]:
            print("  " + TR.describe_problem(x))
    if found.get("kept"):
        print(f"Already there before this change, and still to fix ({len(found['kept'])}):")
        for x in found["kept"][:10]:
            print("  " + TR.describe_problem(x))
    if note:
        print(note)
    if moved:
        print(moved)
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    p = sub.add_parser("add-table", parents=[common], help="take in a CSV or JSON Lines table, each row traced to its line")
    p.add_argument("file")
    p.add_argument("--name", help="the table's name (default: the file's name)")
    p.add_argument("--base", metavar="DIR", help="the folder the table's paths are relative to, to find files by content")
    p.add_argument("--id", metavar="COLUMN", help="the column holding each row's key")
    p.add_argument("--rests-on", action="append", metavar="SOURCE[:QUOTE[:LOCATOR]]",
                   help="columns naming a document and the words quoted from it")
    p.add_argument("--describes", metavar="COLUMN", help="a column naming the file each row is about")
    p.add_argument("--link", action="append", metavar="COLUMN:TYPE:TABLE",
                   help="a column naming rows of another table (TABLE, or @COLUMN for a column holding the table's name)")
    p.add_argument("--schema", metavar="FILE", help="a JSON file with the schema, as --show prints it")
    p.add_argument("--fence", action="append", metavar="LABEL", help="fence the table's file, and so its rows")
    p.add_argument("--role", choices=TB.ROLES, help="never-repeat: each row a pattern a draft must not say again; issues: each row an issue")
    p.add_argument("--show", action="store_true", help="print how the file would be read, and take nothing in")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_add_table))

    p = sub.add_parser("own-table", parents=[common],
                       help="make this workspace the master of a table: its rows change through Collator from now on")
    p.add_argument("table")
    p.add_argument("--base", metavar="DIR", help="the folder the table's paths are relative to, for rows added later")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_own_table))

    p = sub.add_parser("export-table", parents=[common],
                       help="write a table as its file was written (columns, quoting, line endings), with every change since")
    p.add_argument("table")
    p.add_argument("--to", metavar="FILE", help="the file to write (default: standard output)")
    p.add_argument("--with-retired", action="store_true", help="keep retired rows")
    p.add_argument("--format", choices=("csv", "jsonl"), help="for a table from a .json file: jsonl")
    p.add_argument("--assistant-view", action="store_true",
                   help="what an AI assistant may see of the table, for reading, never the table itself: rows not fenced in "
                        "full; a row fenced only through what it rests on with its key and the columns the person declared "
                        "(table-rules --shown-to-ai), every other cell blank; other fenced rows left out and counted. It is "
                        "never written to a file: anything that needs the whole table is run by the person")
    p.set_defaults(func=run(cmd_export_table))

    p = sub.add_parser("table-rules", parents=[common],
                       help="a table's rules, checked by Collator: show them, declare them (--set FILE or --adopt OFFER), or turn them off")
    p.add_argument("table", nargs="?", help="the table (none: the tables with rules, and what the profile offers)")
    p.add_argument("--set", metavar="FILE", help="a JSON file declaring the rules (docs/TABLE-RULES.md)")
    p.add_argument("--adopt", metavar="OFFER", help="the rules the profile offers under this name")
    p.add_argument("--off", action="store_true", help="turn the table's rules off (the log keeps them)")
    p.add_argument("--shown-to-ai", action="append", metavar="COLUMN",
                   help="the person's decision: a column an AI assistant is shown of a row fenced only through what it rests "
                        "on (repeat, or COLUMN,COLUMN); the rest of such a row stays blank for it")
    p.add_argument("--shown-to-ai-none", action="store_true", help="take that decision away: such rows are left out again")
    p.add_argument("--offers", action="store_true", help="list what the profile offers")
    p.add_argument("--offer", metavar="OFFER", help="print an offer's rules as JSON, to adopt or to start a file from")
    p.add_argument("--show", action="store_true", help="with --set or --adopt: say what the rules would find, and declare nothing")
    p.add_argument("--limit", type=int, default=20, help="how many problems to print")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_table_rules))

    p = sub.add_parser("row", parents=[common], help="add, set, or retire a row of an owned table, with why; or apply many from JSON Lines")
    p.add_argument("action", choices=("add", "set", "retire", "apply"))
    p.add_argument("table", help="the table (with apply: a JSON Lines file of changes, or - for standard input)")
    p.add_argument("key", nargs="?", help="the row's key")
    p.add_argument("values", nargs="*", metavar="COLUMN=VALUE")
    p.add_argument("--no-meaning", action="store_true", help="do not send the changed rows to the embedding model now")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_row))

    p = sub.add_parser("total", parents=[common], help="sums and counts of a table's rows, chosen and grouped, each total naming its rows")
    p.add_argument("table")
    p.add_argument("--sum", metavar="COLUMN", help="the column to add up (default: count only)")
    p.add_argument("--group", action="append", metavar="COLUMN", help="group by this column; repeat for more")
    p.add_argument("--month", metavar="DATE_COLUMN", help="group by the month of this date column")
    p.add_argument("--where", action="append", metavar="FIELD=VALUE", help="only rows with this value (FIELD~TEXT: holding the text)")
    p.add_argument("--label", action="append", help="only rows carrying this label")
    p.add_argument("--between", nargs=2, metavar=("FROM", "TO"), help="only rows dated in these months (YYYY-MM)")
    p.add_argument("--date", metavar="DATE_COLUMN", help="the date column for --between, when not grouping by month")
    p.add_argument("--html", metavar="FILE", help="also save the totals as a plain page, each with its rows")
    p.add_argument("--csv", metavar="FILE")
    p.add_argument("--seal", action="store_true", help="keep a receipt: the table's file, the totals, and the rows of each")
    p.add_argument("--by", help="who is making the receipt (default: COLLATOR_BY, or your user name)")
    p.set_defaults(func=run(cmd_total))

    p = sub.add_parser("tables", parents=[common], help="the tables taken in, with their rows' statuses; with NAME, one table, "
                                                         "its rules, and every problem they find")
    p.add_argument("table", nargs="?", help="one table: its rows, its rules, and their problems, with counts")
    p.add_argument("--limit", type=int, default=40, help="with NAME: how many problems of each level to print")
    p.set_defaults(func=run(cmd_tables))
