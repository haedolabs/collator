"""What needs a person: one list, made from the checks Collator already runs, each entry with the item it is about and
the command that settles it.

    collator needs                    # every group, most pressing first, a few of each
    collator needs --kind missing     # one group, all of it

The groups, most pressing first:

- **wrong** quotes: not found where they are cited, found at another place, or found only in the person's own notes;
- **owed** corrections: a statement made to an audience that the record no longer bears out;
- **disagree**: two items that are one thing (or describe one file) and give different dates or numbers;
- **stale**: computed figures, records, sealed drafts, and sealed totals resting on something that changed;
- **confirm** quotes: the same words but not word for word, or a source with no text to check, for a person to read
  in the original;
- **missing** files: files the rows of a table name that are not in the workspace, each with how many rows name it;
- **tables**: what each table's own rules find wrong, errors first;
- **leads**: links a local model or Collator proposed that no one has confirmed, by kind;
- **areas**: wide photos a local model looked over, waiting for a person to choose the parts to describe, by subject;
- **pairs**: microscope images taken near a photo, waiting for a person to say whether they go with it, by subject;
- **prepare**: photos and clips the photo tabs are not ready for, while no run in the background is at them;
- **notes** a model left, **contested** records, **unread** files (by why they could not be read), and links whose
  ends are missing.

Nothing here is new judgment: each entry is a check's own finding, so the list is as true as the checks are. For an AI
assistant, whatever is fenced from AI is left out and counted. The brief's "waiting on a person" section is this list's
quote, lead, note, and contested groups.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Dict, List, Optional

from .workspace import Workspace

PROG = "collator"
ORDER = ("wrong", "owed", "disagree", "stale", "confirm", "missing", "tables", "leads", "areas", "pairs", "prepare", "notes", "contested", "unread",
         "dangling", "proposals")
TITLES = {"wrong": "Quotes that are wrong where they are cited", "owed": "Corrections owed to an audience",
          "disagree": "Items that are one thing and disagree", "stale": "Resting on something that changed",
          "confirm": "Quotes to read in the original", "missing": "Files named by rows that are not here",
          "tables": "What the tables' rules find", "leads": "Links proposed and not yet confirmed",
          "areas": "Photos whose areas wait to be chosen",
          "pairs": "Microscope images that may go with a photo",
          "prepare": "Photos the photo tabs are not ready for",
          "notes": "Notes a model left", "contested": "Contested records", "unread": "Files that could not be read",
          "dangling": "Links whose ends are missing", "proposals": "Research proposals awaiting the person"}


def _entry(item: str, what: str, how: str = "") -> dict:
    return {"item": item, "what": what, "how": how}


def quote_groups(ws: Workspace, exclude_ai: bool, withheld: Optional[Counter] = None) -> Dict[str, List[dict]]:
    """wrong, confirm, contested, leads (a model's, one by one; Collator's own, by kind), notes, and how many items
    fenced from search were not looked at (`unlooked`)."""
    from . import records as R
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    out: Dict[str, List[dict]] = defaultdict(list)
    try:
        fences = store._Fences(con)
        for rid, status, fenced, data in con.execute("select id, status, fenced, data from rows where retired = 0 order by id").fetchall():
            if data is None:
                out["unlooked"].append(_entry(rid, "fenced from search"))
                continue
            rec = json.loads(data)
            if exclude_ai and ws.profile.keeps_out(R.fences_of(ws, rec, fences), "ai"):
                continue
            if status == "contested":
                from .brief import _main

                out["contested"].append(_entry(rid, _main(ws, rec)[:80], f"{PROG} trace {rid}"))
            if rec.get("misfit"):
                out["misfit"].append(_entry(rid, rec["misfit"]))
            for n, ev in enumerate(rec.get("evidence") or [], 1):
                chk = ev.get("check") or {}
                result = chk.get("result")
                if chk.get("confirmed") or result == "found":
                    continue
                if result == "same-words":
                    out["confirm"].append(_entry(rid, f"quote {n}: the same words, not word for word, at {chk.get('place') or ev['at']}",
                                                 f"{PROG} confirm {rid} --why ..."))
                elif result == "no-text":
                    out["confirm"].append(_entry(rid, f"quote {n}: its source has no text to check ({ev['at']})",
                                                 f"{PROG} confirm {rid} --why ..."))
                elif result == "found-elsewhere":
                    out["wrong"].append(_entry(rid, f"quote {n}: found at {chk.get('place')}, not at {ev['at']}",
                                               f"{PROG} record recheck {rid} --fix-places"))
                elif result == "in-notes":
                    out["wrong"].append(_entry(rid, f"quote {n}: found only in your own notes, never evidence ({ev['at']})",
                                               f"{PROG} trace {rid}"))
                else:
                    out["wrong"].append(_entry(rid, f"quote {n}: not found at {ev['at']}", f"{PROG} trace {rid}"))
        from . import explore as E
        from . import relations as RL

        by_rule = Counter()
        for rid, rtype, src, dst, data in con.execute("select id, type, src, dst, data from rels where state = 'lead' order by id"):
            if exclude_ai:
                ends = (rid, src, dst) if rid.startswith("rel-") else (src, dst)
                pkg_hidden = (RL.undeclared(ws, rid, rtype) or RL._package_table_hidden_from_ai(ws, src, rtype)
                              or RL._package_table_hidden_from_ai(ws, dst, rtype))
                if data is None or E._end_kept_out(ws, ends) or pkg_hidden:
                    if withheld is not None:
                        withheld["leads"] += 1
                    continue
            if rid.startswith("rule:leads-"):
                by_rule[rid.split("#", 1)[0][len("rule:leads-"):]] += 1
            else:
                out["leads"].append(_entry(rid, f"{src} {rtype} {dst}, suggested by a model", f"{PROG} confirm {rid} --why ..."))
        for kind, n in sorted(by_rule.items()):
            out["leads"].insert(0, _entry(f"leads:{kind}", f"{n} {kind} lead(s) Collator proposed, each checked first",
                                          f"{PROG} leads review {kind}"))
    finally:
        con.close()
    from . import notes_left as N

    for note in N.listed(ws, for_assistant=exclude_ai):
        out["notes"].append(_entry(note["id"], (note["text"] or "")[:140] + (f" (about {note['about']})" if note.get("about") else "")
                                   + f", left by {note['by']}", f"{PROG} notes-left done {note['id']} --why ..."))
    return out


def missing_files(ws: Workspace, exclude_ai: bool, withheld: Optional[Counter] = None) -> List[dict]:
    """Each file the rows of a table name (as evidence or as what they describe) that is not in the workspace, with how
    many rows name it, most first. With `exclude_ai`, a path only rows fenced from AI name is counted in `withheld`,
    never shown: what a row names is what it holds."""
    from . import leads as L
    from . import records as R
    from . import store
    from .tables import finder_for

    store.sync(ws)
    con = store.connect(ws)
    try:
        rows = con.execute("select id, tbl, data from rows where retired = 0 and data is not null").fetchall()
        entries = {}
        for (name,) in con.execute("select distinct tbl from rows where tbl is not null").fetchall():
            entries[name] = store._table_entry(con, ws, name) or {}
    finally:
        con.close()
    finders = {}
    named = defaultdict(list)
    metas: dict = {}
    hidden = set()
    for rid, table, data in rows:
        entry = entries.get(table) or {}
        schema = entry.get("schema") or {}
        cols = [sp["source"] for sp in schema.get("rests_on") or []] + ([schema["describes"]] if schema.get("describes") else [])
        if not cols:
            continue
        rec = json.loads(data)
        if exclude_ai and R.kept_out(ws, rec, "ai", metas):
            hidden.add(rid)
        if table not in finders:
            finders[table] = finder_for(ws, entry)
        for c in cols:
            path = str(rec["fields"].get(c) or "").strip()
            if path and L.PATHLIKE.match(path) and finders[table].find(path) is None:
                named[(table, path)].append(rid)
    out = []
    for (table, path), ids in sorted(named.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        ids = [x for x in ids if x not in hidden]
        if not ids:  # named only by rows fenced from AI
            if withheld is not None:
                withheld["missing"] += 1
            continue
        out.append(_entry(path, f"named by {len(ids)} row(s) of {table}, such as {ids[0]}", f"{PROG} add PATH, then {PROG} rule run"))
    return out


def build(ws: Workspace, exclude_ai: Optional[bool] = None) -> dict:
    """{groups: [{key, title, count, entries}], total, left_out}: what needs a person, most pressing first."""
    from . import derived as D
    from . import explore as E
    from . import records as R
    from . import store
    from . import tablerules as TR
    from .rules import assistant_mode
    from .sources import list_sources
    from .statements import Ledger

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    groups: Dict[str, List[dict]] = defaultdict(list)
    withheld: Counter = Counter()  # for an assistant: what touches material fenced from AI, by group, counted only
    q = quote_groups(ws, exclude_ai, withheld)
    for key in ("wrong", "confirm", "contested", "leads", "notes"):
        groups[key] = q.get(key, [])
    if not exclude_ai:
        from . import proposals as P

        for item in P.list_proposals(ws, "pending"):
            groups["proposals"].append(_entry(item["id"], f"{item['kind']} proposal; evidence is checked again on acceptance",
                                               f"{PROG} proposals show {item['id']}"))
    from .statements import visible

    owed, _, owed_fenced, _ = visible(Ledger(ws), exclude_ai=exclude_ai)
    withheld["owed"] += owed_fenced
    for o in owed:
        sid = o["statement"]["id"]
        groups["owed"].append(_entry(sid, f"told {o['audience']} on {o['statement']['on']}: " + ((o.get("mark") or {}).get("why") or "the record changed since"),
                                     f"{PROG} owed"))
    con = store.connect(ws)
    try:
        for x, y, field, vx, vy, why in E.disagreements(ws, con, exclude_ai=exclude_ai):
            groups["disagree"].append(_entry(f"{x} {y}", f"{why}: {field} is {vx} in one and {vy} in the other", f"{PROG} trace {x}"))
    finally:
        con.close()
    if D.has_any(ws):
        for s in D._stale_entries(ws, D.stale(ws, exclude_ai=exclude_ai)):
            groups["stale"].append(_entry(s["item"], f"{s['kind']}: {s['name']}; " + "; ".join(s["why"])[:200], f"{PROG} stale"))
    recs = R.replay(ws)
    metas: dict = {}
    for rid in R.stale(ws, recs):
        if exclude_ai and R.kept_out(ws, recs[rid], "ai", metas):
            withheld["stale"] += 1
            continue
        groups["stale"].append(_entry(rid, "a quote's source changed since it was checked", f"{PROG} record recheck {rid}"))
    groups["missing"] = missing_files(ws, exclude_ai, withheld)
    misfits = defaultdict(list)
    for e in q.get("misfit", []):
        misfits[e["item"].split("/", 1)[0]].append(e["item"])
    for table, ids in sorted(misfits.items()):
        groups["tables"].append(_entry(table, f"error: {len(ids)} row(s) with more cells than the table has columns, such as "
                                              f"{ids[0]}; their values enter no total until the file is corrected and taken in again",
                                       f"{PROG} trace {ids[0]}"))
    from .tables import fenced_tables

    hidden_tables = fenced_tables(ws) if exclude_ai else set()
    for t in TR.check_tables(ws, exclude_ai=exclude_ai):
        if t["table"] in hidden_tables:
            withheld["tables"] += sum(1 for p in t["problems"] if p["level"] in ("error", "warning")) + t["hidden"]
            continue
        withheld["tables"] += t["hidden"]
        for p in t["problems"]:
            if p["level"] in ("error", "warning"):
                groups["tables"].append(_entry(p["item"], f"{p['level']}: {p['message']}", f"{PROG} tables {t['table']}"))
    from .photo_areas import waiting

    photos, withheld["areas"] = waiting(ws, exclude_ai)
    for subject, n in sorted(photos.items()):
        groups["areas"].append(_entry(subject, f"{n} photo(s) to choose the areas of, before they are described",
                                      f"{PROG} page, then Photos"))
    from . import photo_pairs

    sittings, withheld["pairs"] = photo_pairs.waiting(ws, exclude_ai)
    for subject, n in sorted(sittings.items()):
        groups["pairs"].append(_entry(subject, f"{n} set(s) of microscope images taken near a photo: say whether they go with it",
                                      f"{PROG} page, then Matches"))
    from . import media, photo_auto

    prepared = photo_auto.line(ws, "assistant" if exclude_ai else None) if media.registrations(ws)[0] else None
    if prepared and not prepared["running"]:
        groups["prepare"].append(_entry("photos", prepared["say"], f"{PROG} media auto"))
    from .sources import fingerprint_needed

    reasons = Counter()
    for m in list_sources(ws):
        status = m["coverage"]["status"]
        needs_fp = fingerprint_needed(ws, m)
        if status not in ("unread", "failed", "pending", "integrity-failed") and not needs_fp:
            continue
        if exclude_ai and ws.profile.keeps_out(m["fences"], "ai"):
            withheld["unread"] += 1
            continue
        notes = m["coverage"].get("notes") or []
        if status == "integrity-failed":
            reason = (notes[-1] if notes else "integrity check failed")[:90]
        elif notes:
            reason = notes[0][:90]
        elif needs_fp:
            reason = "no fingerprint for its text copy; run collator reread --outdated"
        else:
            reason = "nothing was read"
        reasons[reason] += 1
    for why, n in reasons.most_common():
        groups["unread"].append(_entry(f"{n} file(s)", why, f"{PROG} status"))
    con = store.connect(ws)
    try:
        for rid, src, dst in E.missing_ends(ws, con):
            if exclude_ai and E._end_kept_out(ws, (src, dst)):
                withheld["dangling"] += 1
                continue
            groups["dangling"].append(_entry(rid, f"{src} to {dst}: an end is not here", f"{PROG} unrelate {rid} --why ..."))
    finally:
        con.close()
    out = [{"key": k, "title": TITLES[k], "count": len(groups[k]), "entries": groups[k]} for k in ORDER]
    return {"groups": out, "total": sum(g["count"] for g in out),
            "left_out": len(q.get("unlooked", [])) if not exclude_ai else None,
            **({"working": prepared["say"]} if prepared and prepared["running"] else {}),
            **({"withheld": {k: n for k, n in withheld.items() if n}} if exclude_ai and +withheld else {})}


def render(n: dict, kind: Optional[str] = None, limit: int = 8) -> str:
    groups = [g for g in n["groups"] if kind in (None, g["key"])]
    lines = [f"What needs a person: {n['total']}" + (" (" + ", ".join(f"{g['count']} {g['key']}" for g in n["groups"] if g["count"]) + ")"
                                                     if n["total"] else ".")]
    for g in groups:
        if not g["count"] and kind is None:
            continue
        lines.append(f"\n{g['title']} ({g['count']}, --kind {g['key']}):")
        shown = g["entries"] if kind else g["entries"][:limit]
        for e in shown:
            lines.append(f"  {e['item']}: {e['what']}" + (f"  ({e['how']})" if e["how"] else ""))
        if len(shown) < g["count"]:
            lines.append(f"  … {g['count'] - len(shown)} more: {PROG} needs --kind {g['key']}")
        if not g["count"]:
            lines.append("  none")
    if n.get("working"):
        lines.append("\n" + n["working"])
    if n.get("left_out"):
        lines.append(f"\n{n['left_out']} record(s) and row(s) fenced from search are not looked at here.")
    if n.get("withheld"):
        lines.append("\nTouching material fenced from AI, counted and not shown: "
                     + ", ".join(f"{v} {k}" for k, v in sorted(n["withheld"].items())) + ".")
    return "\n".join(lines)
