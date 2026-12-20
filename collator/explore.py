"""Exploring a workspace beyond its words, and checking it whole.

`find` explores by a label, by an item's relationships, by a field's value, by the messages a person
sent or received, and by dates. `check --all` looks at everything before anything leaves: quotes
that would check out differently now, relationships whose ends are missing, leads still waiting for a
person, files not read, whether the change log is intact, items that disagree (two rows that are
one thing (same as) or describe the same file, whose fields of the same name hold different dates or
numbers), and the corrections owed to each audience, with the statements to look at.

Fences hold: an assistant is not shown anything fenced from AI, and nothing fenced from the index is
found by a field or a date (it is read through `trace` and `records` by the person).
"""
from __future__ import annotations

import itertools
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import List, Optional

from . import relations as RL
from .workspace import Workspace

DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2})?")
DRAFT_ID_RE = re.compile(r"^drf-[0-9a-f]{12}$")


def _end_kept_out(ws, items) -> bool:
    """Whether any of these items (sources, places, records, rows, relationships) is fenced from AI. An item that is
    not here carries no fences (unless its table is fenced)."""
    hidden_tables = None
    for item in items:
        try:
            if ws.profile.keeps_out(RL.fences_of(ws, item), "ai"):
                return True
        except Exception:
            pass
        if "/" in item and not item.startswith(("src-", "drf-", "rec-", "rel-", "label:", "rule:")):
            if hidden_tables is None:
                from . import tables as TB

                hidden_tables = TB.fenced_tables(ws, "ai")
            if item.split("/", 1)[0] in hidden_tables:
                return True
    return False


def _hidden(ws, rec, metas, exclude_ai: bool) -> bool:
    from . import records as R

    return exclude_ai and R.kept_out(ws, rec, "ai", metas)


def _rows(ws, rtype: Optional[str] = None):
    """Every searchable record and row, as stored: those fenced from the index are not in the store."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        sql = "select data from rows where retired = 0 and fenced = 0" + (" and tbl = ?" if rtype else "")
        for (data,) in con.execute(sql, (rtype,) if rtype else ()):
            yield json.loads(data)
    finally:
        con.close()


def by_field(ws: Workspace, name: str, value: str, rtype: Optional[str] = None, exclude_ai: bool = False) -> List[dict]:
    """Records and rows whose field `name` holds `value` (any case, anywhere in the field)."""
    want, metas, out = value.casefold(), {}, []
    for rec in _rows(ws, rtype):
        got = rec["fields"].get(name)
        if got is not None and want in str(got).casefold() and not _hidden(ws, rec, metas, exclude_ai):
            out.append(rec)
    return out


def between(ws: Workspace, start: str, end: str, rtype: Optional[str] = None, exclude_ai: bool = False) -> List[tuple]:
    """(date, field, record) for each record or row with a date in [start, end], earliest first."""
    end = end + "~"  # so 2026-03 takes in every day of March
    metas, out = {}, []
    for rec in _rows(ws, rtype):
        for name, v in rec["fields"].items():
            m = DATE_RE.match(str(v))
            if m and start <= m.group(0) <= end and not _hidden(ws, rec, metas, exclude_ai):
                out.append((m.group(0), name, rec))
    out.sort(key=lambda x: (x[0], x[2]["id"]))
    return out


def by_label(ws: Workspace, name: str, exclude_ai: bool = False) -> List[dict]:
    return [n for n in RL.neighbors(ws, RL.label(name), exclude_ai=exclude_ai) if n["type"] == "labeled"]


def by_person(ws: Workspace, item: str, exclude_ai: bool = False) -> List[dict]:
    """The messages a person sent or received, by the contacts rule's relationships."""
    return RL.neighbors(ws, item, types=["sent_by", "sent_to"], exclude_ai=exclude_ai)


NUMBER_RE = re.compile(r"^[−\-]?\$?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")


def _date(value: str):
    from . import fields as F

    m = DATE_RE.match(value)
    if not m:
        return None
    try:
        return F.parse_date(m.group(0))
    except Exception:
        return None


def _number(value: str):
    if not NUMBER_RE.match(value):
        return None
    try:
        return Decimal(value.replace("$", "").replace(",", "").replace("−", "-").replace(" ", ""))
    except InvalidOperation:
        return None


def _differ(a: str, b: str) -> bool:
    """Whether two field values state different dates or numbers (text that differs is not weighed)."""
    da, db = _date(a), _date(b)
    if da is not None and db is not None:
        return da.year != db.year or bool(da.month and db.month and da.month != db.month) or bool(
            da.day and db.day and da.day != db.day)
    na, nb = _number(a), _number(b)
    return na is not None and nb is not None and na != nb


DATE_VALUE = re.compile(r"^\d{4}-\d{2}(-\d{2})?$")


def _is_exhibit(rec: dict) -> bool:
    """A row that describes a file as an exhibit to a filing: a field that says so (type: exhibit)."""
    return any(str(v).strip().lower() == "exhibit" for v in rec["fields"].values())


def disagreements(ws: Workspace, con, limit_per_file: int = 12, exclude_ai: Optional[bool] = None) -> List[tuple]:
    """(a, b, field, a's value, b's value, why) for rows that are one thing, or describe one file, and
    state different dates or numbers in a field of the same name. Fenced rows are left out for an assistant
    (`exclude_ai`, or assistant mode when it is not given)."""
    from . import store
    from .rules import assistant_mode

    pairs = []
    for src, dst in con.execute("select src, dst from rels where type = 'same_as' and state != 'retired'"):
        if "/" in src and "/" in dst and not src.startswith(("src-", "label:")) and not dst.startswith(("src-", "label:")):
            pairs.append((src, dst, "same as"))
    groups = {}
    for src, dst in con.execute("select src, dst from rels where type = 'describes' and state != 'retired'"):
        groups.setdefault(dst, set()).add(src)
    for sid, rows in sorted(groups.items()):
        if len(rows) > 1:
            pairs += [(a, b, f"both describe {sid}") for a, b in itertools.combinations(sorted(rows)[:limit_per_file], 2)]
    hide = assistant_mode() if exclude_ai is None else exclude_ai
    cache, out = {}, []

    from . import records as R

    metas = store._Fences(con)

    def load(rid):
        if rid not in cache:
            row = con.execute("select fenced from rows where id = ?", (rid,)).fetchone()
            rec = None if (row is None or (hide and row[0])) else store._load_record(con, ws, rid)
            if rec is not None and hide and R.kept_out(ws, rec, "ai", metas):
                rec = None  # fenced from AI, though searchable by the person: left out for an assistant
            cache[rid] = rec
        return cache[rid]

    for a, b, why in pairs:
        ra, rb = load(a), load(b)
        if not ra or not rb or ra.get("retired") or rb.get("retired"):
            continue
        keys = (a.split("/", 1)[-1], b.split("/", 1)[-1])
        exhibit = why.startswith("both describe") and (_is_exhibit(ra) or _is_exhibit(rb))
        for name in sorted(set(ra["fields"]) & set(rb["fields"])):
            va, vb = str(ra["fields"][name]).strip(), str(rb["fields"][name]).strip()
            if name.lower() == "id" or va == keys[0] or vb == keys[1]:
                continue  # a row's own key is not a statement about the file
            if exhibit and DATE_VALUE.match(va) and DATE_VALUE.match(vb):
                continue  # a file filed as an exhibit is dated by the filing it is attached to, its own row by itself
            if va != vb and _differ(va, vb):
                out.append((a, b, name, va, vb, why))
    return out


def missing_ends(ws: Workspace, con) -> List[tuple]:
    """The relationships with an end that is not here: (ID, from, to). What was marked in a photo or clip is not here
    once its registration is taken back, though the file is."""
    from . import media

    unregistered = media.taken_back(ws)
    sources = {r[0] for r in con.execute("select id from sources")}
    rows = {r[0] for r in con.execute("select id from rows")}
    rels = {r[0] for r in con.execute("select id from rels")}

    def there(item: str) -> bool:
        if item.startswith("src-"):
            sid, _, place = item.partition("#")
            return sid in sources and not (sid in unregistered and place.startswith(("image", "frame:")))
        if item.startswith("drf-"):
            draft_id = item.split("#", 1)[0]
            return bool(DRAFT_ID_RE.match(draft_id)) and (ws.root / "drafts" / draft_id / "meta.json").is_file()
        if item.startswith("label:"):
            return True
        if item.startswith(("rel-", "rule:")):
            return item in rels
        return item in rows

    return [(rid, src, dst) for rid, src, dst in con.execute(
        "select id, src, dst from rels where state != 'retired'") if not (there(src) and there(dst))]


def workspace_check(ws: Workspace, quotes: bool = True) -> dict:
    """Everything before anything leaves. With quotes, every quote is checked again (slow on a large
    workspace: each is read at its place)."""
    from . import records as R
    from . import store
    from .sources import list_sources

    report = {"log": R.verify_log(ws)}
    metas = list_sources(ws)
    from .sources import fingerprint_needed

    needs = [m for m in metas if fingerprint_needed(ws, m)]
    report["needs_fingerprint"] = len(needs)
    report["sources"] = Counter(m["coverage"]["status"] for m in metas)
    for m in needs:
        report["sources"][m["coverage"]["status"]] -= 1
        report["sources"]["needs-fingerprint"] += 1
    from .rules import assistant_mode

    hide = assistant_mode()  # for an AI assistant, what is fenced from it is counted, never named
    unread = [m for m in metas if m["coverage"]["status"] in ("unread", "failed", "pending", "integrity-failed")]
    unread += [m for m in needs if m["id"] not in {x["id"] for x in unread}]
    shown = [m for m in unread if not (hide and ws.profile.keeps_out(m["fences"], "ai"))]
    report["unread"] = [(m["id"], m["original_name"], "; ".join(m["coverage"].get("notes", []))
                         or ("no fingerprint for its text copy; run collator reread --outdated" if m in needs else m["coverage"]["status"]))
                        for m in shown]
    if len(shown) < len(unread):
        report["unread_fenced"] = len(unread) - len(shown)
    store.sync(ws)
    con = store.connect(ws)
    try:
        dangling = missing_ends(ws, con)
        report["dangling"] = [x for x in dangling if not (hide and _end_kept_out(ws, x[1:]))]
        if len(report["dangling"]) < len(dangling):
            report["dangling_fenced"] = len(dangling) - len(report["dangling"])
        report["leads"] = con.execute("select count(*) from rels where state = 'lead'").fetchone()[0]
        report["disagree"] = disagreements(ws, con)
        report["counts"] = {"records and rows": con.execute("select count(*) from rows").fetchone()[0], "relationships": con.execute(
            "select count(*) from rels where state != 'retired'").fetchone()[0]}
    finally:
        con.close()
    from . import issues as IS
    from .rules import assistant_mode

    report["issues"] = []
    for issue in IS.issues(ws):
        try:
            v = IS.view(ws, issue, exclude_ai=assistant_mode())
        except Exception:
            continue
        report["issues"].append((issue, v["question"], v["gaps"]))
    from . import tablerules as TR

    report["tables"] = TR.check_tables(ws)  # every table, owned or read from a file, by its rules and every table's own
    if assistant_mode():  # a table fenced from AI as a whole is counted, never named
        from .tables import fenced_tables

        hidden = fenced_tables(ws)
        report["tables"] = [t for t in report["tables"] if t["table"] not in hidden]
        report["tables_fenced"] = len(hidden)
    report["stale"] = R.stale(ws, R.replay(ws)) if quotes else None
    if hide and report["stale"]:
        shown_ids = [rid for rid in report["stale"] if not _end_kept_out(ws, [rid])]
        if len(shown_ids) < len(report["stale"]):
            report["stale_fenced"] = len(report["stale"]) - len(shown_ids)
        report["stale"] = shown_ids
    from . import derived as D

    report["stale_figures"] = D.stale(ws, exclude_ai=assistant_mode())["counts"] if D.has_any(ws) else None

    from .statements import Ledger, visible

    ledger = Ledger(ws)  # what each audience was told: corrections owed, and statements to look at
    owed, review, owed_fenced, review_fenced = visible(ledger, exclude_ai=hide)
    report["owed"] = [(o["statement"]["id"], o["audience"], o["statement"]["on"], (o["mark"] or {}).get("why")) for o in owed]
    report["review"] = [(r["statement"]["id"], r["audience"], r["why"]) for r in review]
    if owed_fenced or review_fenced:
        report["statements_fenced"] = {"owed": owed_fenced, "review": review_fenced}
    return report
