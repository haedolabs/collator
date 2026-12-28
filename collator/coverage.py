"""Coverage: what the record holds, channel by channel and correspondent by correspondent, and what is known
to be missing.

An empty search is not a negative fact: it covers only what is on file, and only the dates the record spans.
So Collator works out, without being asked:

- **Channels.** Email (each message's Date and From lines, in mailboxes, single messages, and threads saved
  as text); every table with a date column (a ledger, a call log, a document registry), by that date; and
  every record type with a date field (events by their date). For each: how many items, the earliest and
  the latest date on file, and how many carry no date.
- **Correspondents.** For email, and for a table with a sender column, the earliest and latest message on
  file from each sender, named as the person whose record or row carries the address (the contacts rule's
  people) when there is one.
- **Known gaps.** Gap records (`collator gap add`): a stretch of time in a channel, a kind of record, or one
  correspondent's messages known to be missing, each with its reason.

Every empty search, and every first, last, since, or between answer, says the window it covered and the
known gaps that fall in it. `find --person WHO` with `--first`, `--last`, `--since`, or `--until` lists one
sender's messages in date order (email by each From line, and tables with a date and a sender column), each
with its date and place, and the gaps for everyone or for that sender. Fences hold: a search's window counts only what the search could read, an
assistant's leaves out what is fenced from AI and says how much, and nothing about a source fenced from the
index is written to the cache (its messages are read from the workspace when the person asks).
"""
from __future__ import annotations

import datetime as _dt
import email.utils
import json
import re
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from . import obligations as O
from . import textfmt
from .workspace import Workspace

CACHE_VERSION = 5  # 2: each message's subject as well; 3: a table fenced from AI is counted, never named, for an assistant; 4: AI-fenced contacts withheld; 5: unknown fences fail closed


def _kept_out(ws: Workspace, labels, boundary: str) -> bool:
    if not labels:
        return False
    if any(label not in ws.profile.fences for label in labels):
        return True
    return ws.profile.keeps_out(labels, boundary)


MESSAGE_TYPES = ("eml", "mbox", "text")
HEADER_RE = re.compile(r"^(From|To|Cc|Date|Sent|Subject):\s*(.*)$", re.I)
SENDER_NAMES = ("from", "sender", "sent_by", "from_email", "from_address", "from_name", "author")
CHANNEL_DATE_NAMES = ("date", "sent", "sent_at", "sent_on", "timestamp", "datetime", "time", "received", "created",
                      "on", "when", "filed", "entered", "occurred", "posted", "transaction_date", "as_of")
NOT_CHANNELS = ("deadline", "obligation", "gap", "issue", "theory", "part")
MONTHS = {m.lower(): i for i, m in enumerate(("January", "February", "March", "April", "May", "June", "July", "August",
                                              "September", "October", "November", "December"), 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
LONG_DATE_RE = re.compile(r"\b(?P<mon>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2}),?\s+(?P<y>\d{4})\b")
DMY_RE = re.compile(r"\b(?P<d>\d{1,2})\s+(?P<mon>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})\b")
ISO_RE = re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b")
US_RE = re.compile(r"\b(?P<m>\d{1,2})/(?P<d>\d{1,2})/(?P<y>\d{4})\b")


def loose_date(value: str) -> Optional[str]:
    """The day a header or a cell gives (RFC 2822, ISO, March 2, 2026, 2 March 2026, or 3/2/2026, month
    first), as YYYY-MM-DD, or None."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
        if d is not None:
            return d.date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    for rx in (ISO_RE, LONG_DATE_RE, DMY_RE, US_RE):
        m = rx.search(value)
        if not m:
            continue
        g = m.groupdict()
        month = MONTHS.get(g["mon"].lower()) if g.get("mon") else int(g["m"])
        try:
            return _dt.date(int(g["y"]), int(month or 0), int(g["d"])).isoformat()
        except (TypeError, ValueError):
            continue
    return None


# ------------------------------------------------------------------ messages in sources


def _messages_of_twin(text: str) -> List[list]:
    """[unit, line, date, address, name, subject] for each message in a text twin: a message block's own
    headers, or each group of header lines in a thread saved as text (unit "" and the group's first line)."""
    _, blocks = textfmt.loads(text)
    out = []
    for block in blocks:
        if block.kind == "message":
            date = sender = subject = None
            for line in block.lines[:40]:
                if not line.strip():
                    break
                m = HEADER_RE.match(line)
                if not m:
                    continue
                key = m.group(1).lower()
                if key in ("date", "sent") and date is None:
                    date = loose_date(m.group(2))
                elif key == "from" and sender is None:
                    sender = email.utils.parseaddr(m.group(2))
                elif key == "subject" and subject is None:
                    subject = m.group(2).strip()
            name, addr = sender or ("", "")
            out.append([block.unit, 1, date, (addr or "").lower(), name or "", subject or ""])
        elif block.kind == "doc":
            group_start, date, sender, subject, in_group = 0, None, None, None, False
            for n, line in enumerate(block.lines + [""], 1):
                m = HEADER_RE.match(line)
                if m:
                    if not in_group:
                        group_start, date, sender, subject, in_group = n, None, None, None, True
                    key = m.group(1).lower()
                    if key in ("date", "sent") and date is None:
                        date = loose_date(m.group(2))
                    elif key == "from" and sender is None:
                        sender = email.utils.parseaddr(m.group(2))
                    elif key == "subject" and subject is None:
                        subject = m.group(2).strip()
                    continue
                if in_group:
                    if sender is not None or date is not None:
                        name, addr = sender or ("", "")
                        if addr or date:
                            out.append(["", group_start, date, (addr or "").lower(), name or "", subject or ""])
                    in_group = False
    return out


def _cache_path(ws: Workspace):
    return ws.cache_dir / "coverage.json"


def _load_cache(ws: Workspace) -> dict:
    try:
        data = json.loads(_cache_path(ws).read_text(encoding="utf-8"))
        return data if data.get("version") == CACHE_VERSION and data.get("workspace") == ws.id else {}
    except (OSError, ValueError):
        return {}


def _save_cache(ws: Workspace, data: dict) -> None:
    from .fsutil import write_text_atomic

    try:
        ws.cache_dir.mkdir(parents=True, exist_ok=True)
        write_text_atomic(_cache_path(ws), json.dumps(data, separators=(",", ":")))
    except OSError:
        pass  # the cache is only a shortcut


def messages(ws: Workspace, metas: List[dict], include_index_fenced: bool = False) -> Dict[str, List[list]]:
    """{source id: [unit, line, date, address, name, subject], ...} for every source that holds messages. Sources the
    index may hold are read once and kept in the cache, by their text copy's size and time; a source fenced from
    the index is read from the workspace each time, only when asked for, and never cached."""
    from .sources import twin_file

    cache = _load_cache(ws)
    known = cache.get("sources") or {}
    out, fresh, changed = {}, {}, False
    for meta in metas:
        if meta.get("type") not in MESSAGE_TYPES or meta.get("table"):
            continue
        fenced = _kept_out(ws, meta.get("fences") or [], "index")
        if fenced and not include_index_fenced:
            continue
        twin = twin_file(ws, meta)
        if twin is None:
            continue
        try:
            st = twin.stat()
        except OSError:
            continue
        sig = [st.st_size, st.st_mtime_ns]
        entry = known.get(meta["id"]) if not fenced else None
        if entry is None or entry.get("sig") != sig:
            try:
                from .sources import read_twin

                found = _messages_of_twin(read_twin(ws, meta)[1])
            except (OSError, ValueError):
                continue
            entry = {"sig": sig, "messages": found}
            changed = changed or not fenced
        if not fenced:
            fresh[meta["id"]] = entry
        if entry["messages"]:
            out[meta["id"]] = entry["messages"]
    if changed or set(fresh) != set(known):
        _save_cache(ws, {"version": CACHE_VERSION, "workspace": ws.id, "sources": fresh})
    return out


def _people_by_address(ws: Workspace, con, exclude_ai: bool = False, fences=None) -> Dict[str, str]:
    """{email address: person item}, from every record and row with an email field (as the contacts rule reads them)."""
    from . import records as R
    from .linkrules import CONTACT_FIELDS, EMAIL_RE

    out = {}
    for rid, data in con.execute("select id, data from rows where retired = 0 and fenced = 0"):
        if data is None or "@" not in data:
            continue
        rec = json.loads(data)
        if exclude_ai and R.kept_out(ws, rec, "ai", fences):
            continue
        for name, value in rec.get("fields", {}).items():
            if name.lower() in CONTACT_FIELDS and value:
                for addr in EMAIL_RE.findall(str(value)):
                    out.setdefault(addr.lower(), rid)
    return out


# ------------------------------------------------------------------ channels


def _blank_channel(name: str, kind: str, label: str = "") -> dict:
    return {"name": name, "kind": kind, "label": label or name, "count": 0, "dated": 0, "first": None, "last": None,
            "left_out": 0, "who": {}}


def _add(ch: dict, date: Optional[str], who: str = "", who_item: str = "", who_name: str = "") -> None:
    ch["count"] += 1
    if date:
        ch["dated"] += 1
        ch["first"] = date if ch["first"] is None or date < ch["first"] else ch["first"]
        ch["last"] = date if ch["last"] is None or date > ch["last"] else ch["last"]
    if who or who_item:
        key = who_item or who
        w = ch["who"].setdefault(key, {"who": who, "item": who_item, "name": who_name, "count": 0, "dated": 0,
                                       "first": None, "last": None})
        w["count"] += 1
        if date:
            w["dated"] += 1
            w["first"] = date if w["first"] is None or date < w["first"] else w["first"]
            w["last"] = date if w["last"] is None or date > w["last"] else w["last"]


def _date_column(schema: dict, columns) -> str:
    lower = {c.lower(): c for c in columns}
    for n in CHANNEL_DATE_NAMES:
        if n in lower:
            return lower[n]
    cols = schema.get("columns") or {}
    return next((c for c in columns if cols.get(c, {}).get("type") == "date"), "")


def channels(ws: Workspace, exclude_ai: bool = False, searched_only: bool = False, metas: Optional[List[dict]] = None) -> dict:
    """Coverage by channel and correspondent, with the known gaps. `searched_only` counts only what a search
    reads (no source fenced from the index); `exclude_ai`, nothing fenced from AI (for an assistant)."""
    from . import records as R
    from . import relations as RL
    from . import store
    from .deadlines import deadline_tables
    from .issues import issue_tables
    from .sources import list_sources

    metas = metas if metas is not None else list_sources(ws)
    by_id = {m["id"]: m for m in metas}
    person_view = not exclude_ai and not searched_only
    store.sync(ws)
    key = None if person_view or ws.profile.view_key else _state_key(ws, exclude_ai, searched_only)  # one viewer's summary is never kept
    if key:
        kept = _load_summary(ws).get(key)
        if kept:
            return {**kept, "today": O.today().isoformat()}
    con = store.connect(ws)
    try:
        fences = store._Fences(con)
        people = _people_by_address(ws, con, exclude_ai=exclude_ai, fences=fences)
        names: Dict[str, str] = {}

        def name_of(item: str) -> str:
            if item not in names:
                try:
                    names[item] = RL.describe(ws, item).split(": ", 1)[-1]
                except Exception:
                    names[item] = item
            return names[item]

        found: List[dict] = []
        email_ch = _blank_channel("email", "email")
        sources_with = 0
        for sid, msgs in messages(ws, metas, include_index_fenced=person_view).items():
            meta = by_id.get(sid) or {}
            labels = meta.get("fences") or []
            if (exclude_ai and _kept_out(ws, labels, "ai")) or (searched_only and _kept_out(ws, labels, "index")):
                email_ch["left_out"] += len(msgs)
                continue
            sources_with += 1
            for unit, line, date, addr, name, *_ in msgs:
                item = people.get(addr, "")
                _add(email_ch, date, addr, item, name_of(item) if item else name)
        if email_ch["count"] or email_ch["left_out"]:
            email_ch["sources"] = sources_with
            found.append(email_ch)
        skip = set(deadline_tables(ws, con)) | set(issue_tables(ws, con))
        from .tables import fenced_tables

        hidden = fenced_tables(ws, con=con) if exclude_ai else set()  # for an assistant: counted together, never named
        fenced_ch = _blank_channel("fenced", "fenced")
        for t in store.table_names(con):
            schema = store.table_schema(con, ws, t) or {}
            if t in skip or schema.get("as_relationships") or schema.get("never_repeat"):
                continue
            rows = store.table_rows(ws, t, con)
            if not rows:
                continue
            cols = list(dict.fromkeys(c for r in rows[:200] for c in r["fields"])) + list(schema.get("columns") or {})
            dcol = _date_column(schema, cols)
            if not dcol:
                continue
            if t in hidden:
                fenced_ch["tables"] = fenced_ch.get("tables", 0) + 1
                fenced_ch["left_out"] += sum(1 for row in rows if not row.get("retired"))
                continue
            scol = next((c for c in cols if c.lower() in SENDER_NAMES), "")
            ch = _blank_channel(t, "table", f"the {t} table")
            ch["date_column"] = dcol
            for row in rows:
                if row.get("retired"):
                    continue
                labels = R.fences_of(ws, row, fences)
                if (exclude_ai and _kept_out(ws, labels, "ai")) or (searched_only and _kept_out(ws, labels, "index")):
                    ch["left_out"] += 1
                    continue
                day = O.as_day(row["fields"].get(dcol))
                sender = str(row["fields"].get(scol) or "").strip() if scol else ""
                from .linkrules import EMAIL_RE

                addrs = EMAIL_RE.findall(sender)
                item = people.get(addrs[0].lower(), "") if addrs else ""
                _add(ch, day.isoformat() if day else None, sender, item, name_of(item) if item else sender)
            found.append(ch)
        if fenced_ch.get("tables"):
            n = fenced_ch["tables"]
            fenced_ch["label"] = f"{n} table{'s' if n != 1 else ''} fenced from AI"
            found.append(fenced_ch)
        for rtype, spec in ws.profile.record_types.items():
            if rtype in NOT_CHANNELS or not any(f["type"] == "date" for f in spec["fields"].values()):
                continue
            ch = _blank_channel(rtype, "records", f"{rtype} records")
            for rid, fenced_flag, data in con.execute(
                    "select id, fenced, data from rows where tbl = ? and retired = 0 and id like 'rec-%'", (rtype,)).fetchall():
                rec = json.loads(data) if data is not None else (store._load_record(con, ws, rid) if person_view else None)
                if rec is None:
                    ch["left_out"] += 1
                    continue
                labels = R.fences_of(ws, rec, fences)
                if (exclude_ai and _kept_out(ws, labels, "ai")) or (searched_only and _kept_out(ws, labels, "index")):
                    ch["left_out"] += 1
                    continue
                day, _ = O.item_date(ws, rec)
                _add(ch, day.isoformat() if day else None)
            if ch["count"] or ch["left_out"]:
                found.append(ch)
        gaps = known_gaps(ws, con, exclude_ai=exclude_ai)
    finally:
        con.close()
    docs = defaultdict(int)
    for m in metas:
        if m.get("table") or m.get("type") in MESSAGE_TYPES[:2]:
            continue
        if (exclude_ai and _kept_out(ws, m.get("fences") or [], "ai")) or (searched_only and _kept_out(ws, m.get("fences") or [], "index")):
            continue
        docs[m.get("type") or "other"] += 1
    for ch in found:
        ch["who"] = sorted(ch["who"].values(), key=lambda w: (-w["count"], w["who"] or w["item"]))
    result = {"channels": found, "gaps": gaps, "documents": dict(docs), "today": O.today().isoformat()}
    if key:
        _save_summary(ws, key, result)
    return result


def _state_key(ws: Workspace, exclude_ai: bool, searched_only: bool) -> str:
    """What a summary was made from: the sources journal and the change log as they stood, the profile, and the view.
    A summary made for search or for an assistant holds nothing fenced from the index, so it can be kept."""
    from . import store

    sizes = [store._size(store.journal_path(ws)), store._size(ws.records_log)]
    return f"{CACHE_VERSION}:{sizes[0]}:{sizes[1]}:{store._profile_fingerprint(ws)}:{int(exclude_ai)}:{int(searched_only)}"


def _summary_path(ws: Workspace):
    return ws.cache_dir / "coverage-summary.json"


def _load_summary(ws: Workspace) -> dict:
    try:
        data = json.loads(_summary_path(ws).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_summary(ws: Workspace, key: str, result: dict) -> None:
    from .fsutil import write_text_atomic

    views = key.rsplit(":", 2)[-2:]
    kept = {k: v for k, v in _load_summary(ws).items() if k.rsplit(":", 2)[-2:] != views}  # one per view, the latest
    kept[key] = result
    try:
        ws.cache_dir.mkdir(parents=True, exist_ok=True)
        write_text_atomic(_summary_path(ws), json.dumps(kept, separators=(",", ":")))
    except OSError:
        pass


def known_gaps(ws: Workspace, con=None, exclude_ai: bool = False) -> List[dict]:
    """Every gap record not retired: {id, missing, start, end, who, reason, note}."""
    from . import records as R
    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        fences = store._Fences(con)
        out = []
        for rid, data in con.execute("select id, data from rows where tbl = 'gap' and retired = 0 and id like 'rec-%' order by id").fetchall():
            rec = json.loads(data) if data is not None else store._load_record(con, ws, rid)
            if rec is None or rec.get("retired"):
                continue
            if exclude_ai and _kept_out(ws, R.fences_of(ws, rec, fences), "ai"):
                continue
            f = rec["fields"]
            out.append({"id": rid, "missing": str(f.get("missing") or ""), "start": str(f.get("start") or ""),
                        "end": str(f.get("end") or ""), "who": str(f.get("who") or ""), "reason": str(f.get("reason") or ""),
                        "note": str(f.get("note") or "")})
        return out
    finally:
        if own:
            con.close()


def add_gap(ws: Workspace, missing: str, reason: str, start: str = "", end: str = "", who: str = "", note: str = "",
            why=None, by=None) -> dict:
    from . import records as R

    values = {"missing": missing, "reason": reason}
    for k, v in (("start", start), ("end", end), ("who", who), ("note", note)):
        if v and str(v).strip():
            values[k] = v
    if start and end and str(start) > str(end):
        raise R.RecordError(f"A gap starts before it ends: {start} is after {end}.")
    return R.create(ws, "gap", values, why=why, by=by)


# ------------------------------------------------------------------ windows


def and_list(items) -> str:
    """a, b, and c: the Oxford comma, always."""
    items = [str(x) for x in items]
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def _gap_span(g: dict) -> Tuple[str, str]:
    return (g["start"] or "0000"), (g["end"] or "9999")


def gap_line(g: dict) -> str:
    when = (f"{g['start']} to {g['end']}" if g["start"] and g["end"] else f"from {g['start']} on" if g["start"]
            else f"through {g['end']}" if g["end"] else "")
    who = f", from {g['who']}" if g["who"] else ""
    return f"{g['missing']}{' ' + when if when else ''}{who}: {g['reason']} ({g['id']})"


def gaps_in(gaps: List[dict], start: Optional[str] = None, end: Optional[str] = None) -> List[dict]:
    """The gaps that fall in a window (undated gaps, a whole kind of record missing, always do)."""
    lo, hi = start or "0000", (end or "9999") + "~"
    out = []
    for g in gaps:
        gs, ge = _gap_span(g)
        if gs <= hi and ge + "~" >= lo:
            out.append(g)
    return out


def channel_line(ch: dict) -> str:
    if ch["kind"] == "fenced":  # tables fenced from AI, for an assistant: their rows are counted, never shown
        return f"{ch['label']}: {ch['left_out']} row{'' if ch['left_out'] == 1 else 's'}, counted and not shown"
    unit = {"email": "message", "table": "row", "records": "record"}[ch["kind"]]
    n = ch["count"]
    count = f"{n} {unit}{'' if n == 1 else 's'}"
    if not ch["dated"]:
        return f"{ch['label']}: {count}, none dated"
    undated = n - ch["dated"]
    return (f"{ch['label']} {ch['first']} to {ch['last']} ({count}" + (f", {undated} undated" if undated else "") + ")")


def _gap_lines(cov: dict, start: Optional[str], end: Optional[str], where: str) -> List[str]:
    gaps = gaps_in(cov["gaps"], start, end)
    if gaps:
        return [f"Known gaps{where}: " + "; ".join(gap_line(g) for g in gaps) + "."]
    if cov["gaps"]:
        return [f"No known gap falls{where or ' in it'}."]
    return ["No gaps are recorded; a gap no one recorded can still be there (collator gap add)."]


def _left_line(cov: dict) -> List[str]:
    left = sum(c["left_out"] for c in cov["channels"])
    return [f"Not counted: {left} fenced item(s)."] if left else []


def window_lines(cov: dict, start: Optional[str] = None, end: Optional[str] = None) -> List[str]:
    """What the record on file spans, within a window when one is given (each channel's part of it, and the
    channels with nothing in it), and the known gaps that fall in it."""
    chans = [c for c in cov["channels"] if c["count"]]
    lines = []
    if not (start or end):
        if chans:
            lines.append("On file: " + "; ".join(channel_line(c) for c in chans) + ".")
        else:
            lines.append("Nothing dated is on file.")
        return lines + _left_line(cov) + _gap_lines(cov, None, None, "")
    lo, hi = start or "0000", (end or "9999") + "~"
    where = f"from {start} on" if start and not end else (f"through {end}" if end and not start else f"from {start} through {end}")
    inside, outside = [], []
    for c in chans:
        if not c["dated"]:
            continue
        if c["first"] <= hi and c["last"] + "~" >= lo:
            a = max(c["first"], start) if start else c["first"]
            b = min(c["last"], end) if end and c["last"] > end else c["last"]
            inside.append(f"{c['label']} {a} to {b}" + (" (all of it)" if (a, b) == (c["first"], c["last"]) else ""))
        else:
            outside.append(f"{c['label']} (on file {c['first']} to {c['last']})")
    if inside:
        lines.append(f"{where[0].upper() + where[1:]}, the record on file runs: " + "; ".join(inside) + ".")
    else:
        lines.append(f"Nothing on file is dated {where}.")
    if outside:
        lines.append("Nothing on file within it in: " + "; ".join(outside) + ".")
    return lines + _left_line(cov) + _gap_lines(cov, start, end, " in it")


def first_last_lines(cov: dict, which: str, day: Optional[str], noun: str = "mention") -> List[str]:
    """For the first (or last) dated mention: where each channel on file starts (or ends), so it is plain what an
    earlier (or later) mention would need, and the known gaps before (or after) it."""
    chans = [c for c in cov["channels"] if c["dated"]]
    if which == "first":
        bounds = "; ".join(f"{c['label']} {c['first']}" for c in chans)
        lines = [f"The record on file starts: {bounds}. A {noun} before those dates would not be on file."] if chans else []
        at_edge = [c["label"] for c in chans if day and c["first"] == day]
        if at_edge:
            lines.append(f"It is on the first day {and_list(at_edge)} on file cover{'s' if len(at_edge) == 1 else ''}, "
                         "so an earlier one may exist off the record.")
        return lines + _left_line(cov) + _gap_lines(cov, None, day, " before it")
    bounds = "; ".join(f"{c['label']} {c['last']}" for c in chans)
    lines = [f"The record on file ends: {bounds}. A {noun} after those dates would not be on file."] if chans else []
    at_edge = [c["label"] for c in chans if day and c["last"] == day]
    if at_edge:
        lines.append(f"It is on the last day {and_list(at_edge)} on file cover{'s' if len(at_edge) == 1 else ''}, "
                     "so a later one may exist off the record.")
    return lines + _left_line(cov) + _gap_lines(cov, day, None, " after it")


# ------------------------------------------------------------------ dated mentions


def _described_dates(ws: Workspace, con, exclude_ai: bool = False, fences=None) -> Dict[str, str]:
    """{source id: its date}, from the rows that describe sources (a document registry's date column)."""
    from . import records as R
    from . import store

    out, schemas = {}, {}
    for src, dst in con.execute("select src, dst from rels where type = 'describes' and state != 'retired'").fetchall():
        row = con.execute("select data from rows where id = ?", (src,)).fetchone()
        if not row or row[0] is None:
            continue
        rec = json.loads(row[0])
        if rec.get("retired"):
            continue
        if exclude_ai and R.kept_out(ws, rec, "ai", fences):
            continue
        t = rec.get("table") or ""
        if t not in schemas:
            schemas[t] = store.table_schema(con, ws, t) or {}
        day, _ = O.item_date(ws, rec, schemas[t])
        if day and (dst not in out or day.isoformat() < out[dst]):
            out[dst] = day.isoformat()
    return out


def by_id_meta(metas: List[dict], sid: str) -> dict:
    return next((m for m in metas if m["id"] == sid), {"id": sid, "fences": [], "type": "text"})


def _doc_lines(ws: Workspace, meta: dict) -> List[str]:
    """The lines of a text source's one block, as a search numbers them."""
    from .sources import read_twin

    found = read_twin(ws, meta) if meta.get("coverage") else None
    if found is None:
        return []
    _, _, blocks = found
    doc = next((b for b in blocks if b.kind == "doc"), None)
    return [textfmt.display(doc, line) for line in doc.lines] if doc else []


def dated_mentions(ws: Workspace, query: str, any_words: bool = False, exclude_ai: bool = False, metas=None) -> dict:
    """Every mention of the words with its date: a message by its Date line, a document by the row that describes
    it, a record or row by its own date. Returns {"dated": [(date, where, what, line)], "undated": n, "searched": coverage}."""
    from . import index as I
    from . import records as R
    from . import store
    from .sources import list_sources

    metas = metas if metas is not None else list_sources(ws)
    hits, cov = I.search(ws, query, limit=100000, exclude_ai=exclude_ai, any_words=any_words)
    rhits = I.search_records(ws, query, limit=100000, exclude_ai=exclude_ai, any_words=any_words, meaning=False)
    msgs = messages(ws, metas)
    by_unit = {sid: {str(m[0]): m[2] for m in rows if m[0]} for sid, rows in msgs.items()}
    by_line = {sid: sorted((m[1], m[2]) for m in rows if not m[0]) for sid, rows in msgs.items()}
    names = {m["id"]: m["original_name"] for m in metas}
    store.sync(ws)
    con = store.connect(ws)
    try:
        fences = store._Fences(con)
        described = _described_dates(ws, con, exclude_ai=exclude_ai, fences=fences)
        schemas = {t: (store.table_schema(con, ws, t) or {}) for t in store.table_names(con)}
        _, terms = I.build_query(query, any_words)
        threads: Dict[str, List[str]] = {}
        dated, undated = [], 0
        for h in hits:
            sid = h.locator.source_id
            if h.locator.kind == "lines" and by_line.get(sid):
                # a thread saved as text: a hit is one chunk of lines, so each matching line in it is dated by the
                # message it sits in (a line before the first message, such as a title, has no date of its own)
                if sid not in threads:
                    threads[sid] = _doc_lines(ws, by_id_meta(metas, sid))
                lines = threads[sid]
                n = h.locator.line_start or 1
                start = ((n - 1) // store.CHUNK["doc"]) * store.CHUNK["doc"] + 1
                for k in range(start, min(start + store.CHUNK["doc"], len(lines) + 1)):
                    text = lines[k - 1]
                    if not I._line_score(text, terms):
                        continue
                    before = [d for ln, d in by_line[sid] if ln <= k]
                    day = before[-1] if before else None
                    day = day or described.get(sid)
                    if day:
                        dated.append((day, f"{sid}#l{k}", names.get(sid, sid), text))
                    else:
                        undated += 1
                continue
            day = by_unit.get(sid, {}).get(str(h.locator.unit)) if h.locator.kind == "message" else None
            day = day or described.get(sid)
            if day:
                dated.append((day, str(h.locator), names.get(sid, sid), h.line))
            else:
                undated += 1
        for h in rhits:
            row = con.execute("select data from rows where id = ?", (h.record_id,)).fetchone()
            rec = json.loads(row[0]) if row and row[0] else store._load_record(con, ws, h.record_id)
            if rec is None:
                continue
            if exclude_ai and R.kept_out(ws, rec, "ai", fences):
                continue
            d, field = O.item_date(ws, rec, schemas.get(rec.get("table") or ""))
            if d:
                dated.append((d.isoformat(), h.record_id, f"{h.type} ({field})", h.line))
            else:
                undated += 1
    finally:
        con.close()
    dated.sort(key=lambda x: (x[0], x[1]))
    return {"dated": dated, "undated": undated, "searched": cov}


# ------------------------------------------------------------------ one sender's messages, by date


def resolve_person(ws: Workspace, who: str) -> dict:
    """Whom `find --person` means: a record or row (its email fields say which messages are theirs), an email
    address, or words in senders' names. Returns {label, item, addresses, name}."""
    from . import CollatorError
    from . import relations as RL
    from . import store
    from .linkrules import CONTACT_FIELDS, EMAIL_RE

    who = " ".join(str(who or "").split())
    if not who:
        raise CollatorError("Name the person: a record or row (people/P1), an email address, or words in a sender's name.")
    if RL.ITEM_RE.match(who) and RL.kind_of(who) == "record":
        rec = store.get_record(ws, who)
        if rec is None:
            raise CollatorError(f"No record or row {who}.")
        addrs = sorted({a.lower() for k, v in rec["fields"].items() if k.lower() in CONTACT_FIELDS
                        for a in EMAIL_RE.findall(str(v or ""))})
        if not addrs:
            raise CollatorError(f"{who} holds no email address ({', '.join(CONTACT_FIELDS)}), so which messages are theirs "
                                "cannot be told: give an address, or words in the sender's name.")
        name = RL.describe(ws, who).split(": ", 1)[-1]
        return {"label": f"{name} ({who})", "item": who, "addresses": addrs, "name": ""}
    if "@" in who:
        return {"label": who, "item": "", "addresses": [who.lower()], "name": ""}
    return {"label": f"senders named \u201c{who}\u201d", "item": "", "addresses": [], "name": who.casefold()}


def _is_theirs(person: dict, addr: str, name: str) -> bool:
    if person["addresses"]:
        return (addr or "").lower() in person["addresses"]
    return bool(person["name"]) and person["name"] in (name or "").casefold()


def from_person(ws: Workspace, person: dict, exclude_ai: bool = False, metas: Optional[List[dict]] = None) -> dict:
    """Every message on file from one sender, with its date and place: email (each message's From line) and the
    rows of tables with a date and a sender column. Fences hold: for an assistant, what is fenced from AI is
    left out and counted; for the person, a message in a fenced source is listed with its fences."""
    from . import records as R
    from . import store
    from .deadlines import deadline_tables
    from .issues import issue_tables
    from .linkrules import EMAIL_RE
    from .sources import list_sources

    metas = metas if metas is not None else list_sources(ws)
    by_id = {m["id"]: m for m in metas}
    found, undated, left = [], 0, 0
    channels_used = set()
    for sid, msgs in messages(ws, metas, include_index_fenced=not exclude_ai).items():
        meta = by_id.get(sid) or {}
        fences = list(meta.get("fences") or [])
        for unit, line, date, addr, name, *rest in msgs:
            if not _is_theirs(person, addr, name):
                continue
            if exclude_ai and _kept_out(ws, fences, "ai"):
                left += 1
                continue
            channels_used.add("email")
            if not date:
                undated += 1
                continue
            found.append({"date": date, "where": f"{sid}#m{unit}" if unit else f"{sid}#l{line}", "channel": "email",
                          "in": meta.get("original_name") or sid, "subject": (rest[0] if rest else "") or "", "fences": fences})
    store.sync(ws)
    con = store.connect(ws)
    try:
        fence_of = store._Fences(con)
        skip = set(deadline_tables(ws, con)) | set(issue_tables(ws, con))
        for t in store.table_names(con):
            schema = store.table_schema(con, ws, t) or {}
            if t in skip or schema.get("as_relationships") or schema.get("never_repeat"):
                continue
            rows = store.table_rows(ws, t, con)
            cols = list(dict.fromkeys(c for r in rows[:200] for c in r["fields"])) + list(schema.get("columns") or {})
            dcol, scol = _date_column(schema, cols), next((c for c in cols if c.lower() in SENDER_NAMES), "")
            if not (dcol and scol):
                continue
            for row in rows:
                if row.get("retired"):
                    continue
                sender = str(row["fields"].get(scol) or "").strip()
                addrs = [a.lower() for a in EMAIL_RE.findall(sender)]
                if not _is_theirs(person, addrs[0] if addrs else "", sender):
                    continue
                labels = R.fences_of(ws, row, fence_of)
                if exclude_ai and _kept_out(ws, labels, "ai"):
                    left += 1
                    continue
                channels_used.add(t)
                day = O.as_day(row["fields"].get(dcol))
                if not day:
                    undated += 1
                    continue
                found.append({"date": day.isoformat(), "where": row["id"], "channel": t, "in": f"the {t} table",
                              "subject": "", "fences": labels})
    finally:
        con.close()
    found.sort(key=lambda m: (m["date"], m["where"]))
    return {"messages": found, "undated": undated, "left_out": left, "channels": sorted(channels_used)}


def person_view(cov: dict, person: dict, channels_used: List[str]) -> dict:
    """The coverage that bears on one sender: the channels their messages come in (email when none), and the
    gaps for everyone or for them."""
    names = set(channels_used or ["email"])
    marks = [x for x in [person.get("item"), *person.get("addresses", []), person.get("name")] if x]

    def theirs(g: dict) -> bool:
        who = (g.get("who") or "").casefold()
        return not who or any(m.casefold() in who or who in m.casefold() for m in marks)

    return {**cov, "channels": [c for c in cov["channels"] if c["name"] in names], "gaps": [g for g in cov["gaps"] if theirs(g)]}
