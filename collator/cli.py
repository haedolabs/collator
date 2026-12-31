"""The commands. Each does one job and prints a short summary.

    collator init <folder> --profile court-matter|research-archive|basic
    collator add <files or folders> [--fence <label>] [--note "..."]
    collator find <words> ["a phrase"] [word*]
    collator show <locator>
    collator status
    collator sources [--unread]
    collator fence <source id> --add <label> | --remove <label>
    collator reindex
    collator profiles [--check <file>]
    collator record add|set|quote|unquote|mark|unmark|retire|show|recheck ...   (see cli_records.py)
    collator records [--type T] [--status S] [--csv FILE]
    collator timeline [--type TYPE ...] [--html FILE] [--csv FILE]
    collator log [--verify]
    collator obligation|obligations|deadlines|deadline|coverage|gap|gaps|brief ...   (see cli_time.py)

Inside a workspace folder the commands find it on their own; elsewhere, give it with -w <folder>.
"""
from __future__ import annotations

import argparse
import functools
import sqlite3
import sys
from collections import Counter

from . import VERSION, CollatorError, product_name
from . import index as I
from . import locators as L
from . import profile as P
from . import program
from . import sources as S
from . import textfmt
from . import workspace as W

PROG = "collator"


def _plural(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _clip(s: str, width: int = 160) -> str:
    s = " ".join(s.split())
    return s if len(s) <= width else s[: width - 1] + "…"


def _workspace(args) -> W.Workspace:
    root = args.workspace or W.find_workspace()
    if not root:
        raise W.WorkspaceError(f"No workspace here. Give one with -w <folder>, or run {PROG} inside a workspace.")
    return W.open_workspace(root)


def cmd_init(a) -> int:
    from . import registry

    ws = W.init(a.folder, a.profile, a.name)
    try:
        registry.register(ws)
    except CollatorError as e:
        raise CollatorError(f"Workspace created at {ws.root}. {e}. Retry with {PROG} workspaces add \"{ws.root}\".") from e
    print(f"Workspace ready and listed in the picker: {ws.root}")
    print(
        f"Profile: {ws.profile.name}. Record types: {', '.join(ws.profile.record_types)}. "
        f"Fences: {', '.join(ws.profile.fences) or 'none'}."
    )
    note = W.sync_note(ws.root)
    if note:
        print(note)
    print(f"Next: {PROG} add <files or folders> -w {ws.root}")
    return 0


def cmd_workspaces(a) -> int:
    from . import registry
    from .out import emit

    if a.workspace_action == "remove":
        registry.forget(a.folder)
        if not emit(a, {"removed": a.folder}):
            print(f"Removed from the workspace picker: {a.folder}")
    elif getattr(a, "folder", None) is not None:
        ws = registry.open_folder(a.folder)
        registry.register(ws)
        if not emit(a, {"name": ws.name, "root": str(ws.root), "profile": ws.profile.name}):
            print(f"In the workspace picker: {ws.name}  ·  {ws.root}")
    else:
        rows = registry.entries()
        if not emit(a, rows):
            for row in rows:
                print(f"{row['name']}  ·  {row['profile']}  ·  {row['root']}")
            if not rows:
                print(f"No workspaces in the picker yet. Add one with {PROG} workspaces add <folder>.")
    return 0


def _counts(metas):
    c = Counter(m["coverage"]["status"] for m in metas)
    return c["read"], c["partial"], c["unread"] + c["failed"] + c["pending"] + c["integrity-failed"]


def cmd_add(a) -> int:
    ws = _workspace(a)
    if a.link or a.tag or a.table:
        return _add_more(ws, a)
    if not a.paths:
        raise W.WorkspaceError("Give files or folders to take in, or --table, --link, or --tag.")
    from .rules import assistant_mode, fenced_from_ai

    res = S.add_paths(ws, a.paths, fences=a.fence or [], note=a.note, skip_dirs=a.skip_dir or [], skip_names=a.skip_name or [],
                      supersede=a.supersede, partial=True)
    files = [m for m in res.added if not m.get("derived_from")]
    attachments = [m for m in res.added if m.get("derived_from")]
    looked_at = res.added + res.resumed
    read, partial, unread = _counts(looked_at)
    print(
        f"Added {_plural(len(files), 'file')} and {_plural(len(attachments), 'attachment')}; "
        f"{len(res.already)} already in."
    )
    if res.resumed:
        print(f"Left unread by an earlier run, and read now: {len(res.resumed)}.")
    if looked_at:
        print(f"Read: {read}. Partly read: {partial}. Not read: {unread}.")
    if res.superseded:
        print(f"Newer versions: {len(res.superseded)} replace their earlier versions, which are kept as history and no longer searched.")
    ocr_pages = sum(
        m["coverage"].get("units_with_text", 0) for m in looked_at if m["coverage"].get("method") in ("ocr", "mixed")
    )
    if ocr_pages:
        print("OCR was used on scanned pages. OCR text can hold errors: check a quote against the original before relying on it.")
    hide, hidden = assistant_mode(), 0
    for m in looked_at:
        cov = m["coverage"]
        if cov["status"] != "read" or a.verbose:
            if hide and fenced_from_ai(ws, m):
                hidden += 1
                continue
            notes = "; ".join(cov.get("notes", []))
            print(f"  {m['id']}  {cov['status']:<8} {m['original_name']}" + (f"  ({notes})" if notes else ""))
    if hidden:
        print(f"Fenced from AI, so not listed here: {hidden}.")
    shown = res.skipped if a.verbose else res.skipped[:20]
    for path, why in shown:
        print(f"  skipped: {path} ({why})")
    if len(res.skipped) > len(shown):
        print(f"  and {len(res.skipped) - len(shown)} more skipped (-v lists them).")
    if res.left_out:
        print(f"Left out by the skip rules: {res.left_out} folder(s) and file(s).")
    fenced = [m for m in res.added if m["fences"]]
    if fenced:
        labels = ", ".join(sorted({label for m in fenced for label in m["fences"]}))
        print(f"Fenced: {_plural(len(fenced), 'source')} ({labels}).")
    if res.unreadable:  # last, where it is seen
        print(S.not_taken_in(res.unreadable, len(res.unreadable) if a.verbose else 20, " (-v lists them)"))
        return 1
    return 0


def _coverage_line(cov: dict, found: bool) -> str:
    parts = [f"Searched {cov['searched']} of {_plural(cov['total'], 'source')}."]
    if cov["partial"]:
        parts.append(f"{cov['partial']} of them only partly read.")
    if cov["unreadable"]:
        parts.append(f"Not searched: {len(cov['unreadable'])} not readable ({PROG} status lists them).")
    if cov.get("skipped"):
        parts.append(f"{_plural(cov['skipped'], 'picture')} kept to look at hold no text to search.")
    if cov["fenced"]:
        parts.append(f"{_plural(cov['fenced'], 'fenced source')} kept out of search.")
    if not found:
        parts.append("An empty search is not proof that something is absent: it covers only what could be read.")
    return " ".join(parts)


def _add_more(ws, a) -> int:
    """add --table, --link, and --tag: tables, relationships, and labels, each with a reason."""
    from . import relations as RL
    from . import tables as TB

    if not a.why:
        raise W.WorkspaceError("Give --why: every change carries a reason.")
    for path in a.paths if a.table else []:
        r = TB.add_table(ws, path, base=a.base, why=a.why, fences=a.fence or [],
                         schema={"never_repeat": True} if getattr(a, "role", None) == "never-repeat" else None)
        print(f"Table {r['table']}: {r['rows']} rows" + (f"; quotes checked {r['quotes']}, found {r['found']}" if r["quotes"] else "") + ".")
    for src, rtype, dst in a.link or []:
        rel = RL.relate(ws, rtype, src, dst, why=a.why)
        print(f"{rel['id']}: {src} {rtype} {dst}.")
    for item, name in a.tag or []:
        rel = RL.relate(ws, "labeled", item, RL.label(name), why=a.why)
        print(f"{rel['id']}: {item} labeled {name}.")
    return 0


def _explore(ws, a) -> int:
    """find --label, --related, --field, --person, --between."""
    from . import explore as X
    from . import relations as RL
    from .rules import assistant_mode

    hide = assistant_mode()
    empty = []
    def _hidden_item(item: str) -> bool:
        try:
            labels = RL.fences_of(ws, item)
            return any(label not in ws.profile.fences for label in labels) or ws.profile.keeps_out(labels, "ai")
        except CollatorError:
            return True

    if a.label:
        found = X.by_label(ws, a.label, exclude_ai=hide)
        print(f"Labeled {a.label}: {len(found)}")
        empty += [] if found else [None]
        for n in found[: a.limit]:
            print(f"  {n['other']}  {RL.describe(ws, n['other'])}" + (f"  (by {n['made']})" if n["made"] not in ("person", "engine") else ""))
    if a.related:
        RL.kind_of(a.related)
        found = [] if (hide and _hidden_item(a.related)) else RL.neighbors(ws, a.related, exclude_ai=hide)
        print(f"Related to {a.related}: {len(found)}")
        empty += [] if found else [None]
        for n in found[: a.limit]:
            print(f"  {n['name']}: {n['other']}  {RL.describe(ws, n['other'])}")
    if a.person:
        RL.kind_of(a.person)
        found = [] if (hide and _hidden_item(a.person)) else X.by_person(ws, a.person, exclude_ai=hide)
        print(f"Messages {a.person} sent or received: {len(found)}")
        empty += [] if found else [None]
        for n in found[: a.limit]:
            print(f"  {n['name']}: {n['other']}  {RL.describe(ws, n['other'])}")
    if a.field:
        name, _, value = a.field.partition("=")
        found = X.by_field(ws, name.strip(), value.strip(), rtype=a.type, exclude_ai=hide)
        print(f"{name.strip()} holding {value.strip()!r}: {len(found)}")
        empty += [] if found else [None]
        for rec in found[: a.limit]:
            print(f"  {rec['id']}  {RL.main_value(ws, rec)[:90]}")
    if a.between:
        found = X.between(ws, a.between[0], a.between[1], rtype=a.type, exclude_ai=hide)
        print(f"Dated {a.between[0]} to {a.between[1]}: {len(found)}")
        for when, field, rec in found[: a.limit]:
            print(f"  {when}  {rec['id']}  {field}  {RL.main_value(ws, rec)[:80]}")
        if len(found) > a.limit:
            print(f"  and {len(found) - a.limit} more, later: raise --limit to see them")
        from .cli_time import window_note

        for line in window_note(ws, a.between[0], a.between[1]):  # a "between" answer says the window it covers
            print(line)
    elif empty:
        from .cli_time import window_note

        for line in window_note(ws):  # an empty answer says what the record on file spans, and the known gaps
            print(line)
    return 0


def cmd_find(a) -> int:
    ws = _workspace(a)
    from .rules import assistant_mode

    if a.first or a.last or a.since or a.until:
        from .cli_time import find_dated

        return find_dated(ws, a)
    if a.label or a.related or a.person or a.field or a.between:
        return _explore(ws, a)
    if not a.query:
        raise W.WorkspaceError("Give words to search for, or explore with --label, --related, --person, --field, or --between.")
    query = " ".join(a.query)
    if a.type and a.type not in ws.profile.record_types and not _is_table(ws, a.type):
        raise W.WorkspaceError(f"The {ws.profile.name} profile has no record type {a.type!r}. Its types: {', '.join(ws.profile.record_types)}.")
    rhits = I.search_records(ws, query, limit=a.limit if a.type else a.records, exclude_ai=assistant_mode(), any_words=a.any,
                             rtype=a.type) if (a.type or a.records) else []
    metas = {}  # fences_of loads only the sources a returned record rests on
    if getattr(a, "json", False):
        from . import records as R
        from . import store
        from .out import emit

        hits, cov = ([], None) if a.type else I.search(ws, query, limit=a.limit, exclude_ai=assistant_mode(), any_words=a.any,
                                                        meaning=a.any)
        recs = []
        for h in rhits:
            rec = store.get_record(ws, h.record_id)
            recs.append({"id": h.record_id, "type": h.type, "status": rec["status"] if rec else None,
                         "fences": R.fences_of(ws, rec, metas) if rec else [], "line": h.line, "by_meaning": h.by_meaning,
                         "replaced": h.replaced or None})
        out = {"query": query, "records": recs, "coverage": cov, "meaning": I.LAST_NOTE["meaning"],
               "passages": [{"locator": str(h.locator), "source": h.source_name, "line": h.line, "by_meaning": h.by_meaning,
                             "fences": h.fences, "fast_ocr": h.fast_ocr} for h in hits]}
        if not recs and not hits:
            from .cli_time import window_note

            out["window"] = window_note(ws)
        emit(a, out)
        return 0

    def marked(fences) -> str:
        return f"  [{', '.join(sorted(fences))}]" if fences else ""  # fenced material is found, and says so

    if rhits:
        from . import records as R
        from . import store

        print("Records:")
        for i, h in enumerate(rhits, 1):
            rec = store.get_record(ws, h.record_id)
            fences = R.fences_of(ws, rec, metas) if rec else []
            how = ("  (by meaning)" if h.by_meaning else "") + (f"  [{h.replaced}]" if h.replaced else "")
            print(f"{i}. {h.record_id}  {h.type}  {rec['status'] if rec else ''}{marked(fences)}{how}")
            print(f"   {_clip(h.line)}")
        if I.LAST_NOTE["meaning"]:
            print(f"   {I.LAST_NOTE['meaning']}")
    if a.type:
        if not rhits:
            print(f"No {a.type} record matches {query}.")
            from .cli_time import window_note

            for line in window_note(ws):
                print(line)
        return 0
    hits, cov = I.search(ws, query, limit=a.limit, exclude_ai=assistant_mode(), any_words=a.any, meaning=a.any)
    if rhits and hits:
        print("Passages:")
    if not hits:
        print(f"No passage matches {query}." if rhits else f"No match for {query}.")
    for i, h in enumerate(hits, 1):
        how = ("  (by meaning)" if h.by_meaning else "") + ("  (fast OCR: check the original)" if h.fast_ocr else "")
        print(f"{i}. {h.source_name}  {h.locator}{marked(h.fences)}{how}")
        print(f"   {_clip(h.line)}")
    if I.LAST_NOTE.get("passages"):
        print(f"   {I.LAST_NOTE['passages']}")
    print(_coverage_line(cov, bool(hits)))
    if not hits and not rhits:
        from .cli_time import window_note

        for line in window_note(ws):  # what the record on file spans, and the known gaps
            print(line)
    return 0


def _is_table(ws, name: str) -> bool:
    from . import store
    from .rules import assistant_mode

    if assistant_mode():
        from .tables import fenced_tables

        if name in fenced_tables(ws):
            return False
    store.sync(ws)
    con = store.connect(ws)
    try:
        return con.execute("select 1 from rows where tbl = ? and id like '%/%' limit 1", (name,)).fetchone() is not None
    finally:
        con.close()


def cmd_show(a) -> int:
    ws = _workspace(a)
    from .rules import assistant_mode, fenced_from_ai

    loc = L.parse(a.locator)
    if assistant_mode():
        try:
            meta = S.load_meta(ws, loc.source_id)
        except W.WorkspaceError:
            meta = None
        if meta is None or fenced_from_ai(ws, meta) or ws.profile.keeps_out(meta["fences"], "index"):
            raise W.WorkspaceError(f"{loc.source_id} is not available (not found or fenced from AI).")
        if meta.get("table"):
            print(f"{loc.source_id} is the table {meta['table']}; an assistant reads its rows through Collator "
                  f"({PROG} records --type {meta['table']}), each within its fences, not the file.")
            return 0
    else:
        meta = S.load_meta(ws, loc.source_id)
    if ws.profile.held_from_reading(meta["fences"]) and not a.include_fenced:
        print(f"{loc.source_id} is fenced ({', '.join(meta['fences'])}). Its text is not shown; add --include-fenced to read it yourself.")
        return 0
    from .out import emit

    if loc.visual:
        from . import media
        from .cli_media import show_rows

        view = media.place(ws, loc)
        if not emit(a, view):
            print(f"{loc}: {view['preview_path']}")
            show_rows(view["observations"])
        return 0
    meta, lines = S.read_place(ws, loc, fast=True)
    # The person's own notes are read like anything else and marked: a quote found only there verifies nothing.
    notes = [label for label in meta["fences"] if ws.profile.keeps_out([label], "evidence")]
    if emit(a, {"locator": str(loc), "name": meta["original_name"], "type": meta["type"], "status": meta["coverage"]["status"],
                "fences": meta["fences"], "never_evidence": bool(notes), "ocr": meta["coverage"].get("method") in ("ocr", "mixed"),
                "lines": [{"place": str(line_loc), "text": text, **({"fast_ocr": True} if fast else {})}
                          for line_loc, text, fast in lines]}):
        return 0
    mark = f"; {', '.join(notes)}: never evidence" if notes else ""
    print(f"{meta['original_name']}  ({meta['type']}, {meta['coverage']['status']}{mark})")
    for line_loc, text, _ in lines:
        print(f"{line_loc.place or '-':>14}  {text}")
    if meta["coverage"].get("method") in ("ocr", "mixed"):
        print("Some of this text comes from OCR, which can hold errors. The original is in sources/.")
    if any(fast for _, _, fast in lines):
        print("Some of it was read by fast OCR, which can hold more errors: check the original before relying on it.")
    if notes:
        print("Never evidence: a quote found only here does not verify a record, a row, or a draft.")
    return 0


def _ocr_fallbacks(metas) -> dict:
    """Pages read by fast OCR, and pages with no OCR reading, where the accurate pass returned none; pages where a fast
    reading is kept beside a shorter one; and the sources holding each."""
    from .textfmt import fallback_pages

    counts = dict.fromkeys(("fast_ocr_pages", "fast_ocr_sources", "no_ocr_pages", "no_ocr_sources", "fast_kept_pages",
                            "fast_kept_sources"), 0)
    for m in metas:
        fast, missed = fallback_pages(m.get("coverage"))
        kept = (m.get("coverage") or {}).get("fast_kept_pages") or ()
        counts["fast_ocr_pages"] += len(fast)
        counts["fast_ocr_sources"] += bool(fast)
        counts["no_ocr_pages"] += len(missed)
        counts["no_ocr_sources"] += bool(missed)
        counts["fast_kept_pages"] += len(kept)
        counts["fast_kept_sources"] += bool(kept)
    return counts


def cmd_status(a) -> int:
    from .rules import assistant_mode, fenced_from_ai

    ws = _workspace(a)
    metas = S.list_sources(ws)
    types = Counter(m["type"] for m in metas)
    read, partial, unread = _counts(metas)
    hide = assistant_mode()  # for an assistant, a file fenced from AI is counted with the fenced, never named

    def fenced(m) -> bool:
        return hide and fenced_from_ai(ws, m)

    skipped = sum(1 for m in metas if S.skipped(m) and not fenced(m))  # pictures a person keeps to look at: nothing failed
    needs = [m for m in metas if S.fingerprint_needed(ws, m)]
    read -= sum(m["coverage"]["status"] == "read" for m in needs)
    partial -= sum(m["coverage"]["status"] == "partial" for m in needs)
    unread += sum(m["coverage"]["status"] in ("read", "partial") for m in needs)
    not_read = [m for m in metas if m["coverage"]["status"] != "read" and not S.skipped(m)]
    already_listed = {m["id"] for m in not_read}
    not_read += [m for m in needs if m["id"] not in already_listed]
    listed = [m for m in not_read if not fenced(m)]
    withheld = len(not_read) - len(listed)
    # Counts only, for another tool: how many sources are fenced from AI, and of those how many carry each label.
    # A list made for an assistant leaves those sources out; this says how many, without a file being opened.
    def shown_label(label: str) -> str:
        return label if (not hide or label in ws.profile.fences) else "unknown"

    kept = [m for m in metas if fenced_from_ai(ws, m)]
    from_ai = {"sources": len(kept), "by_label": dict(Counter(shown_label(label) for m in kept for label in m["fences"]))}
    fallbacks = _ocr_fallbacks(metas)
    visual = types["image"] + types["video"]
    captures = taken_back = waiting = 0
    prepared = None
    if visual:
        from . import media, photo_areas

        captures, taken_back = media.registrations(ws)
        waiting = sum(photo_areas.waiting(ws)[0].values())
        if captures:
            from . import photo_auto

            prepared = photo_auto.line(ws)
    from .out import emit

    if emit(a, {"workspace": ws.name, "profile": ws.profile.name, "folder": str(ws.root), "sources": len(metas),
                "by_type": dict(types), "read": read, "partial": partial, "unread": unread, "skipped": skipped,
                "fenced": dict(Counter(shown_label(label) for m in metas for label in m["fences"])), "fenced_from_ai": from_ai,
                "unfenced": ws.profile.unfenced, **({"closed_fences": ws.profile.closed} if ws.profile.unfenced else {}),
                "needs_fingerprint": len(needs), **fallbacks,
                **({"visual": {"sources": visual, "registered": captures, "taken_back": taken_back,
                               **({"areas_waiting": waiting} if waiting else {}),
                               **({"preparing": {key: prepared[key] for key in ("running", "waiting", "frames", "lapses", "clips", "addons", "unread") if key in prepared}} if prepared else {})}} if captures or taken_back else {}),
                "not_fully_read": [{"id": m["id"], "status": m["coverage"]["status"], "name": m["original_name"],
                                    "notes": m["coverage"].get("notes", [])} for m in listed],
                **({"not_fully_read_fenced": withheld} if withheld else {})}):
        return 0
    print(f"Workspace: {ws.name}  ({ws.profile.name} profile)")
    print(f"Folder: {ws.root}")
    print(f"Sources: {len(metas)}" + (f" ({', '.join(f'{k} {v}' for k, v in sorted(types.items()))})" if metas else ""))
    if metas:
        print(f"Read: {read}. Partly read: {partial}. Not read: {unread}.")
    if skipped:
        print(f"Kept to look at: {_plural(skipped, 'picture')}, not read for text by choice ({PROG} reread --read-text reads them).")
    if captures or taken_back:
        print(f"Registered for visual review: {captures} of {_plural(visual, 'photo or video', 'photos and videos')}."
              + (f" Taken back: {taken_back}." if taken_back else ""))
    if waiting:
        print(f"Waiting for a person to choose their areas: {_plural(waiting, 'photo')}. {PROG} page, then Photos.")
    if prepared:
        print(prepared["say"] + (f". To prepare them: {PROG} media auto" if not prepared["running"] else ""))
    if needs:
        print(f"Needs a fingerprint: {len(needs)}. Run {PROG} reread --outdated.")
    ocr = [m for m in metas if m["coverage"].get("method") in ("ocr", "mixed")]
    if ocr:
        print(f"OCR: used in {_plural(len(ocr), 'source')}. OCR text can hold errors.")
    if fallbacks["fast_ocr_pages"]:
        print(f"Read by fast OCR: {_plural(fallbacks['fast_ocr_pages'], 'page')} in "
              f"{_plural(fallbacks['fast_ocr_sources'], 'source')}, where accurate OCR returned no reading.")
    if fallbacks["no_ocr_pages"]:
        print(f"No OCR reading: {_plural(fallbacks['no_ocr_pages'], 'page')} in "
              f"{_plural(fallbacks['no_ocr_sources'], 'source')}; their text layer, if any, was kept.")
    if fallbacks["fast_ocr_pages"] or fallbacks["no_ocr_pages"]:
        print(f"  {PROG} reread --fallbacks reads those sources again.")
    if fallbacks["fast_kept_pages"]:
        print(f"Fast OCR kept beside a shorter reading: {_plural(fallbacks['fast_kept_pages'], 'page')} in "
              f"{_plural(fallbacks['fast_kept_sources'], 'source')}, marked {textfmt.FAST_OCR_MARK}.")
    fence_counts = Counter(shown_label(label) for m in metas for label in m["fences"])
    if fence_counts:
        print(("Marked: " if ws.profile.unfenced else "Fenced: ")
              + ", ".join(f"{label} {n}" for label, n in sorted(fence_counts.items())) + ".")
    if ws.profile.unfenced:
        closed = "; ".join(f"{label} closed to {', '.join(BOUNDARY_NAMES[b] for b in bs)}" for label, bs in sorted(ws.profile.closed.items()))
        print("Unfenced workspace: fences mark material and keep nothing out" + (f", except {closed}" if closed else "")
              + f" ({PROG} fences --default closed restores them).")
    problems = listed
    if problems or withheld:
        print("Not fully read:")
        for m in problems[:30]:
            notes = "; ".join(m["coverage"].get("notes", []))
            print(f"  {m['id']}  {m['coverage']['status']:<8} {m['original_name']}" + (f"  ({notes})" if notes else ""))
        if len(problems) > 30:
            print(f"  and {len(problems) - 30} more ({PROG} sources --unread lists them all).")
        if withheld:
            print(f"  and {_plural(withheld, 'file')} fenced from AI, counted and not named.")
    if ws.index_path.exists():
        print("Search index: built (it rebuilds itself when the workspace changes).")
    else:
        print("Search index: not built yet; the next search builds it.")
    note = W.sync_note(ws.root)
    if note:
        print(note)
    return 0


def cmd_sources(a) -> int:
    from .rules import assistant_mode, fenced_from_ai

    ws = _workspace(a)
    metas = S.list_sources(ws)
    if a.unread:
        metas = [m for m in metas if m["coverage"]["status"] != "read"]
    hidden = [m for m in metas if fenced_from_ai(ws, m)] if assistant_mode() else []  # counted, never named
    metas = [m for m in metas if m not in hidden]
    from .out import emit

    if emit(a, [{"id": m["id"], "name": m["original_name"], "type": m["type"], "status": m["coverage"]["status"],
                 "fences": m["fences"], "table": m.get("table"), "derived_from": m.get("derived_from")} for m in metas]):
        return 0
    for m in metas:
        fences = f" [{', '.join(m['fences'])}]" if m["fences"] else ""
        origin = f"  from {m['derived_from']}" if m.get("derived_from") else ""
        print(f"{m['id']}  {m['type']:<11} {m['coverage']['status']:<8} {m['original_name']}{fences}{origin}")
    print(_plural(len(metas), "source") + (f"; {_plural(len(hidden), 'source')} fenced from AI "
                                            f"{'is' if len(hidden) == 1 else 'are'} not listed" if hidden else ""))
    return 0


def cmd_fence(a) -> int:
    from .rules import assistant_mode

    ws = _workspace(a)
    if not (a.add or a.remove):
        raise W.WorkspaceError("Say what to change: --add <label> or --remove <label>.")
    changed = S.set_fences(ws, a.source, add=a.add or [], remove=a.remove or [], why=a.why, by=a.by)  # all at once, one rebuild
    if assistant_mode():
        print("Fences updated.")
        return 0
    if not changed:
        print("No change.")
        return 0
    for m in changed:
        print(f"{m['id']}  fences now: {', '.join(m['fences']) or 'none'}  ({m['original_name']})")
    print("The search index was cleared. The next search rebuilds it from nothing, so fenced text is not left in it.")
    return 0


BOUNDARY_NAMES = {"index": "search", "local": "local models", "ai": "AI assistants", "export": "exports", "evidence": "evidence"}


def cmd_fences(a) -> int:
    """The workspace's fences and what each keeps out; with a label, --allow or --block a boundary for it."""
    from . import records as R
    from .out import emit
    from .rules import assistant_mode
    from .rules import write as write_rules

    ws = _workspace(a)
    fences = ws.profile.fences

    def stated(name):
        """What a fence keeps out under this workspace's current policy, for other tools."""
        spec = fences[name]
        out = {"keeps_out": sorted(spec.get("keeps_out", [])), "description": spec.get("description", ""),
               "allowed_to": list(spec.get("allowed_to", [])), "kept_from": list(spec.get("kept_from", []))}
        if ws.profile.unfenced:
            out["opened_by_workspace"] = ws.profile.opened_boundaries(name)
        return out

    if getattr(a, "default", None):
        if a.label or a.allow or a.block:
            raise W.WorkspaceError("Set the workspace's default (--default) apart from one fence's changes.")
        if assistant_mode():
            raise W.WorkspaceError("An assistant cannot change what the fences keep out; the person changes it.")
        return _fence_default(ws, a, R._why(a.why))
    if not a.label:
        if emit(a, {name: stated(name) for name in fences}):
            return 0
        if ws.profile.unfenced:
            print(UNFENCED_LINE)
        for name, spec in fences.items():
            print(_fence_line(ws, name, spec))
            if spec.get("description"):
                print(f"  {spec['description']}")
        return 0
    if a.label not in fences:
        raise W.WorkspaceError(f"No fence {a.label!r} in this workspace. Its fences: {', '.join(fences)}.")
    line = functools.partial(_fence_line, ws)
    moves = (getattr(a, "allow_to", None) or []) + (getattr(a, "keep_from", None) or []) + (getattr(a, "default_for", None) or [])
    if not (a.allow or a.block or moves):
        if emit(a, {a.label: stated(a.label)}):
            return 0
        print(line(a.label, fences[a.label]))
        return 0
    if assistant_mode():
        raise W.WorkspaceError("An assistant cannot change what a fence keeps out; the person changes it.")
    why = R._why(a.why)
    if moves:
        if a.allow or a.block:
            raise W.WorkspaceError("Change audiences (--allow-to, --keep-from, --default-for) apart from --allow and --block.")
        return _fence_audiences(ws, a, line, why)
    if ws.profile.unfenced:
        return _fence_closed_here(ws, a, why)
    was = set(fences[a.label].get("keeps_out", []))
    now = (was - set(a.allow or [])) | set(a.block or [])
    if now == was:
        print("No change. " + line(a.label, fences[a.label]))
        return 0
    with ws.writing():
        R._append(ws, {"op": "fence_policy", "record": "fence:" + a.label, "keeps_out": sorted(now), "was": sorted(was),
                       "why": why, "by": R.who(a.by), "at": W.now_utc()})
        W.set_fence_policy(ws.root, a.label, sorted(now))
    ws = W.open_workspace(ws.root)  # the profile as it now stands
    moved = S.relocate_twins(ws)
    write_rules(ws)
    print(line(a.label, ws.profile.fences[a.label]) + ".")
    if ("index" in was) != ("index" in now):
        print("The store rebuilds itself on its next use, so this changes search everywhere at once"
              + (f"; {moved} text copies moved to match." if moved else "."))
    return 0


UNFENCED_LINE = ("Unfenced workspace: its fences mark material and keep nothing out of search, local models, AI assistants, "
                 "or exports, except what is closed here (collator fences LABEL --block ...). Evidence rules still hold.")


def _fence_line(ws, name, spec) -> str:
    """One fence, in words: what it keeps out here, its audiences, and what the workspace being unfenced lets through."""
    out = [BOUNDARY_NAMES[b] for b in BOUNDARY_NAMES if b in spec.get("keeps_out", [])]
    shown = "kept out of " + ", ".join(out) if out else "marked only: searchable, and open to local models, AI assistants, and exports"
    if "index" not in spec.get("keeps_out", []) and out:
        shown = "searchable and marked; " + shown
    if ws.profile.unfenced and ws.profile.closed.get(name):
        shown += " (closed here)"
    if spec.get("allowed_to"):
        shown += "; allowed to " + ", ".join(spec["allowed_to"])
    if spec.get("kept_from"):
        shown += "; kept from " + ", ".join(spec["kept_from"])
    opened = ws.profile.opened_boundaries(name)
    if opened:
        shown += "; open here, though its profile keeps it out of " + ", ".join(BOUNDARY_NAMES[b] for b in opened)
    return f"{name}: {shown}"


def _fences_changed(ws, before) -> None:
    """After a change to what fences keep out: text copies moved to match, and the assistant's rules written again.
    The store notices the profile has changed and rebuilds itself on its next use."""
    from .rules import write as write_rules

    moved = S.relocate_twins(ws)
    write_rules(ws)
    if before != {name: tuple(spec.get("keeps_out", [])) for name, spec in ws.profile.fences.items()}:
        print("The store rebuilds itself on its next use, so this changes search and every reader at once"
              + (f"; {moved} text copies moved to match." if moved else "."))


def _fence_default(ws, a, why) -> int:
    """Turns the whole workspace unfenced (fences mark material only) or back, with the change in the log."""
    from . import records as R

    on = a.default == "open"
    if ws.profile.unfenced == on:
        print("No change. " + (UNFENCED_LINE if on else "This workspace's fences keep out what each says."))
        return 0
    before = {name: tuple(spec.get("keeps_out", [])) for name, spec in ws.profile.fences.items()}
    with ws.writing():
        R._append(ws, {"op": "fence_policy", "record": "fences:default", "default": a.default,
                       "was_default": "closed" if on else "open", "why": why, "by": R.who(a.by), "at": W.now_utc()})
        W.set_unfenced(ws.root, on)
    ws = W.open_workspace(ws.root)
    print(UNFENCED_LINE if on else "Fences restored: each keeps out what its profile and this workspace say.")
    for name, spec in ws.profile.fences.items():
        print("  " + _fence_line(ws, name, spec))
    _fences_changed(ws, before)
    return 0


def _fence_closed_here(ws, a, why) -> int:
    """In an unfenced workspace, closes one fence to some readers again, or opens it back, with the change in the log."""
    from . import records as R

    was = set(ws.profile.closed.get(a.label, []))
    now = (was - set(a.allow or [])) | set(a.block or [])
    if now == was:
        print("No change. " + _fence_line(ws, a.label, ws.profile.fences[a.label]))
        return 0
    before = {name: tuple(spec.get("keeps_out", [])) for name, spec in ws.profile.fences.items()}
    with ws.writing():
        R._append(ws, {"op": "fence_policy", "record": "fence:" + a.label, "closed_here": sorted(now),
                       "was_closed_here": sorted(was), "why": why, "by": R.who(a.by), "at": W.now_utc()})
        W.set_closed_fence(ws.root, a.label, sorted(now))
    ws = W.open_workspace(ws.root)
    print(_fence_line(ws, a.label, ws.profile.fences[a.label]) + ".")
    _fences_changed(ws, before)
    return 0


def _fence_audiences(ws, a, line, why) -> int:
    """Which audiences a fence's material may go to, and which it is kept from, with the change in the log."""
    from . import records as R
    from .statements import check_audiences

    spec = ws.profile.fences[a.label]
    allowed, kept = list(spec.get("allowed_to", [])), list(spec.get("kept_from", []))
    was = (list(allowed), list(kept))
    for name in check_audiences(ws, a.allow_to or []):
        kept = [x for x in kept if x != name]
        allowed += [] if name in allowed else [name]
    for name in check_audiences(ws, a.keep_from or []):
        allowed = [x for x in allowed if x != name]
        kept += [] if name in kept else [name]
    for name in check_audiences(ws, a.default_for or []):
        allowed, kept = [x for x in allowed if x != name], [x for x in kept if x != name]
    if (allowed, kept) == was:
        print("No change. " + line(a.label, spec))
        return 0
    with ws.writing():
        R._append(ws, {"op": "fence_policy", "record": "fence:" + a.label, "keeps_out": list(spec.get("keeps_out", [])),
                       "was": list(spec.get("keeps_out", [])), "allowed_to": allowed, "kept_from": kept,
                       "was_allowed_to": was[0], "was_kept_from": was[1], "why": why, "by": R.who(a.by), "at": W.now_utc()})
        W.set_fence_audiences(ws.root, a.label, allowed, kept)
    ws = W.open_workspace(ws.root)
    print(line(a.label, ws.profile.fences[a.label]) + ".")
    return 0


def cmd_reindex(a) -> int:
    ws = _workspace(a)
    moved = S.relocate_twins(ws)
    n = I.rebuild(ws)
    print(f"Search index rebuilt from nothing: {_plural(n, 'source')} searchable." + (f" {moved} twins moved to match their fences." if moved else ""))
    return 0


def cmd_reread(a) -> int:
    from .rules import assistant_mode, fenced_from_ai

    ws = _workspace(a)
    hide = assistant_mode()
    # The store is a cache: repair decisions must use the workspace's current metadata.
    metas = [S.load_meta(ws, m["id"]) for m in S.list_sources(ws)]
    if hide:
        metas = [m for m in metas if not fenced_from_ai(ws, m)]
    wanted = {i.split("#")[0] for i in a.ids}
    states = {s for s, on in (("failed", a.failed), ("pending", a.pending), ("unread", a.unread)) if on}
    from extractors import outdated

    from .textfmt import fallback_pages

    chosen = [m for m in metas if m["id"] in wanted or m["coverage"].get("status") in states
              or (a.outdated and outdated(m, ws.profile.reading)) or (a.fallbacks and any(fallback_pages(m["coverage"])))
              or (a.ocr_pages and _read_by_ocr_alone(m))]
    if a.read_text and not (wanted or states or a.outdated or a.fallbacks or a.ocr_pages):
        chosen = [m for m in metas if S.skipped(m)]  # every picture kept to look at
    missing = wanted - {m["id"] for m in metas}
    if missing:
        if hide:
            raise W.WorkspaceError(f"{', '.join(sorted(missing))} is not available (not found or fenced from AI).")
        raise W.WorkspaceError(f"No source {', '.join(sorted(missing))} in this workspace.")
    if not chosen:
        print("No picture is kept to look at: there is no skipped text to read." if a.read_text else
              "Nothing to read again: name sources, or use --failed, --pending, --unread, --outdated, --fallbacks, "
              "--ocr-pages, or --read-text.")
        return 0
    done = S.reread(ws, chosen, read_text=a.read_text)
    read, partial, unread = _counts(done)
    kept = sum(1 for m in done if S.skipped(m))
    print(f"Read again: {len(done)}. Read: {read}. Partly read: {partial}. Not read: {unread}."
          + (f" Still kept to look at, not read for text: {kept} (add --read-text to read them)." if kept else "")
          + " The originals were not touched.")
    return 0


def _read_by_ocr_alone(meta) -> bool:
    """A PDF or picture with a page read by OCR alone: a scan, or a page whose text layer was missing or short."""
    cov = meta["coverage"]
    return meta["type"] in ("pdf", "image") and bool(cov.get("ocr_pages") or cov.get("method") == "ocr")


def cmd_rules(a) -> int:
    from . import rules

    ws = _workspace(a)
    for path in rules.write(ws):
        print(f"  {path}")
    print("The rules for AI assistants are written from the profile. Claude Code reads CLAUDE.md and .claude/settings.json; other assistants read AGENTS.md.")
    return 0


def cmd_notes_left(a) -> int:
    import json as _json

    from . import notes_left as N
    from .rules import assistant_mode

    ws = _workspace(a)
    if a.action == "done":
        if not a.id:
            raise W.WorkspaceError(f"{PROG} notes-left done NOTE --why ...")
        N.close(ws, a.id, a.why, a.by)
        print(f"{a.id}: closed.")
        return 0
    notes = N.listed(ws, open_only=not a.all, for_assistant=assistant_mode())
    if a.json:
        print(_json.dumps(notes, ensure_ascii=False, indent=2))
        return 0
    for n in notes:
        state = f"  [closed: {n['done']['why']}]" if n.get("done") else ""
        print(f"{n['id']}  {n['at'][:16]}  {n['by']}{state}" + (f"  about {n['about']}" if n.get("about") else ""))
        print(f"    {n['text']}")
    print(f"{len(notes)} note(s) left by models" + ("" if a.all else ", open") + ": leads for you, not records.")
    return 0


def cmd_carry_fences(a) -> int:
    ws = _workspace(a)
    r = S.carry_fences(ws, a.why, a.by)
    print(f"Carried into the change log: {r['lines']} fence decision(s) for {r['sources']} source(s)"
          + (f"; {r['skipped']} already there" if r["skipped"] else "") + ". Each is marked as carried over, with the date it was made.")
    return 0


def cmd_item(a) -> int:
    import json as _json

    from . import items as IT
    from .rules import assistant_mode

    ws = _workspace(a)
    only = IT.sources_named(ws, a.within or [], notes=a.notes)
    found = IT.find(ws, " ".join(a.words), limit=a.limit, sources=only, exclude_ai=assistant_mode(), any_words=not a.all)
    print(_json.dumps(found, ensure_ascii=False, indent=2) if a.json else IT.as_text(found))
    return 0


def cmd_mcp(a) -> int:
    from .mcp import serve

    from .rules import assistant_mode

    if a.local and assistant_mode():
        raise W.WorkspaceError("--local serves what local models may read; an AI assistant's shell gets the AI fences. Run it from your own terminal or app.")
    serve(_workspace(a), boundary="local" if a.local else "ai")
    return 0


def cmd_suggest(a) -> int:
    from . import suggest as SG

    ws = _workspace(a)
    if a.weigh:
        items = SG.candidates(ws, a.from_ or [], a.limit)
        if not items:
            raise W.WorkspaceError("Name what to weigh with --from: items, a table, or label:NAME.")
        c = SG.suggest_weighing(ws, a.weigh, items, url=a.url, model=a.model, allow_remote=a.allow_remote)
        print(f"Asked {c['model']} about {c['asked']} item(s) for {a.weigh}: {len(c['leads'])} lead(s) recorded, "
              f"{c['none']} not bearing on it, {c['not held']} whose words were not found, "
              f"{c['fenced']} fenced from AI and not sent, {c['unreadable']} with no text to send.")
        for rid in c["leads"]:
            print(f"  {rid}: a lead until you confirm it ({PROG} confirm {rid} --why ...) or withdraw it ({PROG} unrelate {rid} --why ...)")
        return 0
    if not (a.locator and a.type):
        raise W.WorkspaceError("Give a place and --type to suggest records, or --weigh PART --from ... to suggest weighings.")
    found = SG.suggest(ws, a.locator, a.type, url=a.url, model=a.model, allow_remote=a.allow_remote)
    if not found:
        print("The model suggested nothing for that place.")
        return 0
    holds = [s for s in found if s["holds"]]
    print(f"{len(found)} suggestion(s) from {found[0]['model']}; {len(holds)} hold up. They are leads: nothing was added.")
    for n, s in enumerate(found, 1):
        state = "holds up" if s["holds"] else "does not hold up"
        print(f"{n}. {state}: " + "; ".join(f"{k}: {v}" for k, v in s["fields"].items()))
        if s["quote"]:
            from checks.quote import describe

            print(f"   quote “{s['quote']}”: {describe(s['check'], a.locator)}")
        for p in s["problems"]:
            print(f"   problem: {p}")
        if s["holds"]:
            print(f"   to add it: {SG.command_for(a.type, s, s['model'])}")
    return 0


def cmd_ask(a) -> int:
    import json as _json

    from . import ask as A

    ws = _workspace(a)
    fn = A.ask_with_tools if a.tools else A.ask
    r = fn(ws, " ".join(a.question), url=a.url, model=a.model, allow_remote=a.allow_remote, test=a.test)
    print(_json.dumps(r, ensure_ascii=False, indent=2) if a.json else A.as_text(r))
    return 0


def cmd_meaning(a) -> int:
    import json as _json

    from . import meaning as M

    ws = _workspace(a)
    if a.refresh:
        def progress(done, total):
            print(f"  {done} of {total}", flush=True)

        try:
            r = M.refresh(ws, url=a.url, allow_remote=a.allow_remote, progress=None if a.json else progress)
        except M.NoModel as e:  # nothing to refresh with: not a failure, and the vectors already kept stay as they are
            if a.json:
                print(_json.dumps({"refreshed": False, "why": str(e)}, indent=2))
            else:
                print(f"Meaning: not refreshed. {e} The vectors already kept stay as they are; "
                      f"load an embedding model and run {PROG} meaning --refresh again.")
            return 0
        if a.json:
            print(_json.dumps(r, indent=2))
        else:
            print(f"Meaning: {r['items']} records and rows; {r['sent']} sent to {r['model']}, {r['removed']} removed; "
                  f"{r['passages']} passages, {r['passages_sent']} sent, {r['passages_removed']} removed; in {r['seconds']} s.")
        return 0
    r = M.status(ws)
    if a.json:
        print(_json.dumps({**r, "on": M.enabled()}, indent=2))
        return 0
    if not r["model"]:
        print(f"Meaning search is not ready: none of {r['items']} records and rows has a vector. Run: {PROG} meaning --refresh")
    else:
        print(f"Meaning search{'' if M.enabled() else ' (turned off by COLLATOR_MEANING)'}: {r['current']} of {r['items']} records and rows "
              f"current with {r['model']}" + (f"; {r['stale']} changed and {r['missing']} new since: {PROG} meaning --refresh"
                                                 if r["stale"] or r["missing"] else "."))
    return 0


@program.running()  # a service's own command may name cli.main
def cmd_page(a) -> int:
    from .rules import assistant_mode

    if assistant_mode():
        how = "open the app yourself" if getattr(a, "until_input_closes", False) else "run it in your own terminal"
        raise W.WorkspaceError(f"Only the person can open the Collator page: {how}.")
    from .page import serve

    root = a.workspace or W.find_workspace()
    until = sys.stdin.buffer if getattr(a, "until_input_closes", False) else None
    if getattr(a, "hub_app", False):
        from . import hub as H
        from .fsutil import read_json
        from urllib.parse import urlsplit

        manifest = read_json(H.app_manifest())
        key = H._token_at(H.config_dir() / "tokens" / "app.token")
        if not key:
            raise W.WorkspaceError("Install the Collator entry first: collator hub app install")
        return serve(port=urlsplit(manifest["menu"]).port, token=key, open_browser=False, hub_app=True, until=until)
    if getattr(a, "service", False):
        from . import hub as H

        if not root:
            raise W.WorkspaceError("--service needs a workspace (-w).")
        ws = W.open_workspace(root)
        port, key = H._config(ws).get("port"), H.token(ws)
        if not port or not key:
            raise W.WorkspaceError(f"{ws.root} has not joined the Local Models Hub: {PROG} hub join -w {ws.root}")
        import threading

        from . import store

        threading.Thread(target=store.sync, args=(ws,), daemon=True).start()  # bring the store up to date before the first ask
        return serve(ws, port=port, open_browser=False, token=key, service=True, until=until)
    return serve(W.open_workspace(root) if root else None, port=a.port, open_browser=not a.no_open, until=until)


def cmd_questions(a) -> int:
    from . import questions as Q
    from .rules import assistant_mode

    ws = _workspace(a)
    results = Q.run(ws, top=a.top, exclude_ai=assistant_mode())
    if not results:
        print("No questions yet: questions.csv holds question,answer_record,note.")
        return 0
    if a.verbose:
        for row, outcome, rank in results:
            print(f"{outcome:<10} {rank or '':>3}  {row['question']}")
    s = Q.summary(results, a.top)
    from . import records as R

    recs = R.replay(ws)
    by_level = Counter(Q.level(row, recs) for row, outcome, _ in results if outcome in ("found", "missed"))
    print(f"{s['questions']} questions; {s['scored']} scored ({by_level['record']} answered by records, "
          f"{by_level['source']} by sources). The answer came first for {s['top1']}, "
          f"in the top 3 for {s['top3']}, and in the top {a.top} for {s[f'top{a.top}']}; missed: {s['missed']}.")
    left = [f"{s[k]} {label}" for k, label in (("fenced", "fenced"), ("unreadable", "not readable"), ("no_answer", "with no answer given")) if s[k]]
    if left:
        print("Not scored: " + ", ".join(left) + ".")
    return 0


def cmd_profiles(a) -> int:
    if a.check:
        P.load(a.check)
        print(f"{a.check}: a valid profile.")
        return 0
    for name in P.builtin_names():
        prof = P.load(name)
        print(f"{name}: {prof.description}")
        print(f"    records: {', '.join(prof.record_types)}; fences: {', '.join(prof.fences) or 'none'}")
    return 0


def build_parser(words=()) -> argparse.ArgumentParser:
    """Every command. `words` are those typed: an add-on's code is loaded for its own commands only."""
    parser = argparse.ArgumentParser(
        prog=PROG, description=f"{product_name()}: keep every fact with its source.",
        epilog="Most work needs a few commands: add (files, tables, relationships), find (search and explore), "
               "check (a draft, or the whole workspace), show, and trace. The others are still here for those who use them.")
    parser.add_argument("--version", action="version", version=f"{product_name()} {VERSION}")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-w", "--workspace", help="the workspace folder (found on its own when you are inside one)")
    common.add_argument("--json", action="store_true", help="print the answer as JSON, for other tools (commands that answer)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a workspace")
    p.add_argument("folder")
    p.add_argument("--profile", required=True, help="court-matter, research-archive, or basic")
    p.add_argument("--name")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("workspaces", help="manage the workspaces in the page's picker")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_workspaces)
    choices = p.add_subparsers(dest="workspace_action")
    ls = choices.add_parser("list", help="list available workspaces by name, profile, and folder")
    add = choices.add_parser("add", help="register an existing workspace without opening the page")
    add.add_argument("folder")
    remove = choices.add_parser("remove", help="remove the picker entry; keep all files")
    remove.add_argument("folder")
    for command in (ls, add, remove):
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    p = sub.add_parser("add", parents=[common], help="take in files, folders, tables, relationships, and tags")
    p.add_argument("paths", nargs="*")
    p.add_argument("--table", action="store_true", help="take in the files as tables: CSV or JSON Lines, each row an item")
    p.add_argument("--base", metavar="DIR", help="with --table: the folder the table's paths are relative to")
    p.add_argument("--role", choices=["never-repeat"], help="with --table: never-repeat, each row a pattern a draft must not say again")
    p.add_argument("--link", nargs=3, action="append", metavar=("FROM", "TYPE", "TO"), help="record a relationship")
    p.add_argument("--tag", nargs=2, action="append", metavar=("ITEM", "LABEL"), help="label an item")
    p.add_argument("--why", help="the reason, for --table, --link, and --tag")
    p.add_argument("--fence", action="append", help="a fence label from the profile; repeat for more")
    p.add_argument("--note", help="a note kept with each file, such as where it came from")
    p.add_argument("--supersede", action="store_true",
                   help="a changed file from the same place replaces its earlier version (always so for notes): the earlier one is kept as history, not searched")
    p.add_argument("--skip-dir", action="append", metavar="NAME", help="leave out folders with this name, anywhere below; repeat for more")
    p.add_argument("--skip-name", action="append", metavar="TEXT", help="leave out files whose names hold this text; repeat for more")
    p.add_argument("-v", "--verbose", action="store_true", help="list every file, not only the ones not fully read")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("find", parents=[common], help="search, and explore by label, relationship, person, field, or date")
    p.add_argument("query", nargs="*")
    p.add_argument("--label", help="items with this label")
    p.add_argument("--related", metavar="ITEM", help="an item's relationships, both ways")
    p.add_argument("--person", metavar="ITEM", help="the messages a person sent or received; with --first, --last, --since, or "
                                                     "--until, the messages a sender sent (a record or row with an email, an "
                                                     "address, or words in a name), in date order")
    p.add_argument("--field", metavar="NAME=VALUE", help="records and rows whose field holds the value")
    p.add_argument("--between", nargs=2, metavar=("FROM", "TO"), help="records and rows dated in this range, such as 2026-03 2026-04")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--any", action="store_true", help="any of the words, ranked: for a question in plain language")
    p.add_argument("--records", type=int, default=5, metavar="N", help="how many matching records to list first (0 for none)")
    p.add_argument("--type", help="search the records of this type only, such as deadline")
    p.add_argument("--first", action="store_true", help="the earliest dated mention of the words, and what the record spans "
                                                         "before it; with --person, that sender's messages, oldest first")
    p.add_argument("--last", action="store_true", help="the latest dated mention of the words, and what the record spans "
                                                        "after it; with --person, that sender's messages, newest first")
    p.add_argument("--since", metavar="DATE", help="the dated mentions (or with --person, that sender's messages) from this date "
                                                   "on, earliest first, and the window they cover")
    p.add_argument("--until", metavar="DATE", help="the dated mentions (or with --person, that sender's messages) through this date")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("show", parents=[common], help="print the text at a locator")
    p.add_argument("locator")
    p.add_argument("--include-fenced", action="store_true",
                   help="show a fenced source's text (for you, not for an assistant); a note needs no flag, and is marked never evidence")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("status", parents=[common], help="what is here and what could not be read")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("sources", parents=[common], help="list the sources")
    p.add_argument("--unread", action="store_true", help="only those not fully read")
    p.set_defaults(func=cmd_sources)

    p = sub.add_parser("fence", parents=[common], help="change the fences of one source or many (one rebuild of the search index)")
    p.add_argument("source", nargs="+", help="one or more source ids")
    p.add_argument("--add", action="append")
    p.add_argument("--remove", action="append")
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by", help="who decided (default: COLLATOR_BY, or your user name)")
    p.set_defaults(func=cmd_fence)

    p = sub.add_parser("fences", parents=[common], help="what each fence keeps out of search, local models, AI assistants, and exports; change it")
    p.add_argument("label", nargs="?", help="a fence, such as health")
    p.add_argument("--allow", action="append", choices=["index", "local", "ai", "export"],
                   help="let this fence's material into search (index), local models (local), AI assistants (ai), or exports")
    p.add_argument("--block", action="append", choices=["index", "local", "ai", "export"],
                   help="keep this fence's material out of search (index), local models (local), AI assistants (ai), or exports")
    p.add_argument("--allow-to", action="append", metavar="AUDIENCE",
                   help="let this fence's material go to an audience in a draft, though it is kept out of exports")
    p.add_argument("--keep-from", action="append", metavar="AUDIENCE", help="keep this fence's material from an audience")
    p.add_argument("--default-for", action="append", metavar="AUDIENCE",
                   help="for an audience, go back to what the fence keeps out of exports")
    p.add_argument("--default", choices=["open", "closed"],
                   help="the whole workspace: open (every fence marks only, keeping nothing out unless closed here "
                        "with LABEL --block) or closed (each keeps out what it says); the person's to change")
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by")
    p.set_defaults(func=cmd_fences)

    p = sub.add_parser("reindex", parents=[common], help="rebuild the search index from nothing")
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("reread", parents=[common], help="read sources again, such as those that failed")
    p.add_argument("ids", nargs="*", help="source ids")
    p.add_argument("--failed", action="store_true")
    p.add_argument("--pending", action="store_true", help="those whose reading never finished")
    p.add_argument("--unread", action="store_true",
                   help="those with nothing read, such as files no reader fit; after an update, one may fit now")
    p.add_argument("--outdated", action="store_true",
                   help="those read by an older reader, under other settings, or without a fingerprint for their text copy")
    p.add_argument("--fallbacks", action="store_true",
                   help="those with pages read by fast OCR, or with no OCR reading, where accurate OCR returned none")
    p.add_argument("--ocr-pages", action="store_true",
                   help="those with pages read by OCR alone, such as scans and pictures: each such page keeps a fast "
                        "reading beside its own when that holds clearly more")
    p.add_argument("--read-text", action="store_true",
                   help="read the text of pictures kept to look at (OCR skipped at intake): the ones named, or all of them")
    p.set_defaults(func=cmd_reread)

    p = sub.add_parser("questions", parents=[common], help="run the fixed question set in questions.csv")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("-v", "--verbose", action="store_true", help="each question's outcome")
    p.set_defaults(func=cmd_questions)

    p = sub.add_parser("rules", parents=[common], help="write the workspace's rules for AI assistants again")
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("carry-fences", parents=[common],
                       help="once: write the fence decisions made before they were logged into the change log, each marked as carried over")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=cmd_carry_fences)

    p = sub.add_parser("notes-left", parents=[common], help="notes a model left for you through the tool server: leads, never records")
    p.add_argument("action", nargs="?", choices=("list", "done"), default="list")
    p.add_argument("id", nargs="?")
    p.add_argument("--all", action="store_true", help="closed ones too")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=cmd_notes_left)

    p = sub.add_parser("item", parents=[common],
                       help="the list item, table row, or paragraph of a long note that holds these words, with its lines and headings")
    p.add_argument("words", nargs="+")
    p.add_argument("--in", dest="within", action="append", metavar="NAME", help="only sources whose name holds this, or this id")
    p.add_argument("--notes", action="store_true", help="only sources fenced as notes")
    p.add_argument("--all", action="store_true", help="every word must be in it (default: any, ranked)")
    p.add_argument("--limit", type=int, default=5)
    p.set_defaults(func=cmd_item)

    p = sub.add_parser("mcp", parents=[common], help="serve read-only tools to an AI assistant over MCP (stdin and stdout)")
    p.add_argument("--local", action="store_true",
                   help="for a local model's app (LM Studio, say): what the fences let local models read, rather than AI assistants")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("suggest", parents=[common],
                       help="ask a local AI model for records at a place, or for weighings on a part; each is checked, and stays a lead")
    p.add_argument("locator", nargs="?")
    p.add_argument("--type", help="the record type to look for")
    p.add_argument("--weigh", metavar="PART", help="suggest weighings on this part (or theory), as leads")
    p.add_argument("--from", dest="from_", action="append", metavar="ITEMS", help="with --weigh: items, a table, or label:NAME")
    p.add_argument("--limit", type=int, default=50, help="with --weigh: how many items to ask about at most")
    p.add_argument("--url", help="an OpenAI-compatible address (default: COLLATOR_LLM_URL, or the Local Models Hub on this computer)")
    p.add_argument("--model", help="the model's name (default: COLLATOR_LLM_MODEL, or a model the server has loaded)")
    p.add_argument("--allow-remote", action="store_true", help="allow a model that is not on this computer")
    p.set_defaults(func=cmd_suggest)

    p = sub.add_parser("ask", parents=[common],
                       help="ask a local model a question about this workspace; the answer is checked like a draft")
    p.add_argument("question", nargs="+")
    p.add_argument("--url", help="an OpenAI-compatible address (default: COLLATOR_LLM_URL, or the Local Models Hub on this computer)")
    p.add_argument("--model", help="the model's name (default: COLLATOR_LLM_MODEL, or a model the server has loaded)")
    p.add_argument("--allow-remote", action="store_true", help="allow a model that is not on this computer")
    p.add_argument("--tools", action="store_true",
                   help="let the model look things up itself with Collator's read-only tools (lookup, find, item, documents, show), inside the fences")
    p.add_argument("--test", metavar="RUN", help="this ask is part of a test run: keep it marked with the run's name (or set COLLATOR_ASK_TEST)")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("meaning", parents=[common],
                       help="meaning search: whether it is ready, or --refresh to send new and changed rows to a local embedding model")
    p.add_argument("--refresh", action="store_true", help="turn new and changed records and rows into vectors")
    p.add_argument("--url", help="an OpenAI-compatible address (default: COLLATOR_LLM_URL, or the Local Models Hub on this computer)")
    p.add_argument("--allow-remote", action="store_true", help="allow a model that is not on this computer")
    p.set_defaults(func=cmd_meaning)

    p = sub.add_parser("page", parents=[common], help="open Collator in a browser, on this computer only")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-open", action="store_true", help="print the address without opening a browser")
    p.add_argument("--service", action="store_true", help=argparse.SUPPRESS)  # run by the hub's service, with its port and key
    p.add_argument("--hub-app", action="store_true", help=argparse.SUPPRESS)  # one UI for all the user's workspaces
    p.add_argument("--until-input-closes", action="store_true", help=argparse.SUPPRESS)  # run by the Mac app: stops when its input closes, and opens again at a line "open"
    p.set_defaults(func=cmd_page)

    p = sub.add_parser("profiles", help="list the built-in profiles, or check one")
    p.add_argument("--check", metavar="FILE")
    p.set_defaults(func=cmd_profiles)

    from .cli_derived import add_parsers as add_derived_parsers
    from .cli_analytics import add_parsers as add_analytics_parsers
    from .cli_proposals import add_parsers as add_proposal_parsers
    from . import addons
    from .cli_data_sources import add_parsers as add_data_source_parsers
    from .cli_basis import add_parsers as add_basis_parsers
    from .cli_receipts import add_parsers as add_receipt_parsers
    from .cli_records import add_parsers
    from .cli_hub import add_parsers as add_hub_parsers
    from .cli_issues import add_parsers as add_issue_parsers
    from .cli_maps import add_parsers as add_map_parsers
    from .cli_media import add_parsers as add_media_parsers
    from .cli_packages import add_parsers as add_package_parsers
    from .cli_formats import add_parsers as add_format_parsers
    from .cli_originals_inventory import add_parsers as add_originals_inventory_parsers
    from .cli_leads import add_parsers as add_lead_parsers
    from .cli_relations import add_parsers as add_relation_parsers
    from .cli_tables import add_parsers as add_table_parsers
    from .cli_time import add_parsers as add_time_parsers
    from .cli_backup import add_parsers as add_backup_parsers
    from .cli_viewers import add_parsers as add_viewer_parsers
    from .cli_results import add_parsers as add_results_parsers

    add_parsers(sub, common, _workspace)
    add_data_source_parsers(sub, common, _workspace)
    add_relation_parsers(sub, common, _workspace)
    add_table_parsers(sub, common, _workspace)
    add_issue_parsers(sub, common, _workspace)
    add_map_parsers(sub, common, _workspace)
    add_media_parsers(sub, common, _workspace, words)
    add_package_parsers(sub, common, _workspace)
    add_format_parsers(sub, common, _workspace)
    add_originals_inventory_parsers(sub, common, _workspace)
    add_lead_parsers(sub, common, _workspace)
    add_backup_parsers(sub, common, _workspace)
    add_viewer_parsers(sub, common, _workspace)
    add_results_parsers(sub, common, _workspace)
    add_hub_parsers(sub, common, _workspace)
    add_time_parsers(sub, common, _workspace)
    add_derived_parsers(sub, common, _workspace)
    add_analytics_parsers(sub, common, _workspace)
    add_proposal_parsers(sub, common, _workspace)
    add_basis_parsers(sub, common, _workspace)
    add_receipt_parsers(sub, common)
    addons.add_addon_parser(sub)
    if words[:1] != ["addon"]:  # an add-on can be listed and removed whatever is wrong with it
        addons.add_parsers(sub, common, _workspace, words)
    return parser


def _say_problems(addons):
    for problem in addons.problems():
        print(f"note: {problem}", file=sys.stderr)


def _cache_unwritable(args):
    """That the cache folder of the workspace a command works in cannot be written, or None."""
    try:
        root = getattr(args, "workspace", None) or W.find_workspace()
        return W.cache_unwritable(W.open_workspace(root)) if root else None
    except (CollatorError, OSError):
        return None


def main(argv=None) -> int:
    from . import addons, obligations

    words = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser(words).parse_args(words)
    except CollatorError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except SystemExit as e:
        if e.code:  # a command no one here gives may be one of an add-on that cannot be used
            _say_problems(addons)
        raise
    if args.command in ("media", "package", "plugin"):
        _say_problems(addons)

    obligations.LAST.update(made=[], problems=[])
    try:
        code = args.func(args)
        if obligations.LAST.get("made") or obligations.LAST.get("problems"):
            from .cli_time import set_off_note

            ws_for_note = None
            try:
                root = getattr(args, "workspace", None) or W.find_workspace()
                if root:
                    ws_for_note = W.open_workspace(root)
            except CollatorError:
                ws_for_note = None
            set_off_note(getattr(args, "json", False), ws=ws_for_note)  # the deadlines a change started, from the obligations it triggers
        return code
    except CollatorError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1 if isinstance(e, W.CacheUnwritable) else 2
    except (OSError, sqlite3.OperationalError):
        problem = _cache_unwritable(args)
        if problem is None:
            raise
        print(f"error: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("stopped.", file=sys.stderr)
        return 130
