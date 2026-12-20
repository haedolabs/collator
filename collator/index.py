"""Search: SQLite full-text search over the twins and the records, in the store (`store.py`).

The store holds only sources and records whose fences let them in. Nothing about a fenced source is
stored, not even its name. Any change to a source's fences drops the store, and the next search
rebuilds it from nothing; otherwise it is kept current change by change.

Records are searchable too: each record's field values (dates also written out, as in "March 3,
2026") and its quotes. Retired records and records fenced from the index are left out.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from typing import List, Optional

from . import CollatorError, textfmt
from . import store
from .locators import Locator
from .store import _record_lines  # noqa: F401  (kept here for older callers)
from .workspace import Workspace

TOKEN_RE = re.compile(r'"([^"]*)"|(\S+)')
WORD_RE = re.compile(r"\w+", re.UNICODE)
READABLE = store.READABLE


class SearchError(CollatorError):
    pass


@dataclass
class Hit:
    locator: Locator
    source_name: str
    line: str
    score: float
    by_meaning: bool = False  # found by meaning search, not by the words
    fences: List[str] = field(default_factory=list)
    fast_ocr: bool = False  # the line was read by fast OCR, which can hold more errors: check the original


@dataclass
class RecordHit:
    record_id: str
    type: str
    line: str
    score: float
    by_meaning: bool = False  # found by meaning search, not by the words
    replaced: str = ""  # what the record says replaced it ("replaced by D2", "moot"), shown with it; ranking is unchanged


def searchable(ws: Workspace, meta: dict) -> bool:
    return meta["coverage"].get("status") in READABLE and not ws.profile.keeps_out(meta["fences"], "index")


def drop(ws: Workspace) -> None:
    store.drop(ws)


def ensure(ws: Workspace):
    """Brings the store up to date. Returns (None, rebuilt): sources are listed with list_sources."""
    return None, store.sync(ws)


def rebuild(ws: Workspace, metas=None) -> int:
    """Makes the store again from nothing. Returns how many sources are searchable."""
    return store.rebuild(ws)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.casefold())
    return "".join(c for c in s if not unicodedata.combining(c))


STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "at", "for", "by", "with", "from", "is", "was", "were",
    "be", "been", "are", "it", "its", "this", "that", "what", "when", "where", "who", "which", "how", "did", "does",
    "do", "has", "have", "had", "i", "my", "me", "we", "our", "you", "your", "he", "she", "his", "her", "they", "them",
}


def build_query(query: str, any_words: bool = False):
    """Words must all appear; "quoted words" must appear together; a word ending in * matches its start.
    With any_words, any of them may appear (common words like "the" and "when" are dropped), and the
    sources holding more of them, and rarer ones, come first: a question in plain language."""
    parts, terms = [], []
    for m in TOKEN_RE.finditer(query):
        phrase, word = m.group(1), m.group(2)
        text = phrase if phrase is not None else word
        words = WORD_RE.findall(text)
        if any_words and phrase is None:
            words = [w for w in words if w.lower() not in STOPWORDS]
        if not words:
            continue
        if phrase is not None or (len(words) > 1 and not any_words):
            parts.append('"' + " ".join(words) + '"')
            terms.append(("phrase", [_norm(w) for w in words]))
        elif any_words and len(words) > 1:
            for w in words:
                parts.append('"' + w + '"')
                terms.append(("word", [_norm(w)]))
        else:
            prefix = word.endswith("*")
            parts.append('"' + words[0] + '"' + ("*" if prefix else ""))
            terms.append(("prefix" if prefix else "word", [_norm(words[0])]))
    return (" OR " if any_words else " AND ").join(dict.fromkeys(parts)), terms


def _line_score(line: str, terms) -> int:
    words = WORD_RE.findall(_norm(line))
    joined = " " + " ".join(words) + " "
    score = 0
    for kind, ws_ in terms:
        if kind == "phrase":
            score += 2 if " " + " ".join(ws_) + " " in joined else (1 if ws_[0] in words else 0)
        elif kind == "prefix":
            score += 1 if any(w.startswith(ws_[0]) for w in words) else 0
        else:
            score += 1 if ws_[0] in words else 0
    return score


def search(ws: Workspace, query: str, limit: int = 20, exclude_ai: bool = False, any_words: bool = False,
           boundary: str = "ai", sources=None, meaning: bool = False):
    """Hits with their places, and what the search covered. With exclude_ai (for an assistant),
    sources fenced from AI are left out too, and counted as fenced; `boundary` "local" leaves out those
    fenced from local models instead (for a local model). With any_words, a hit needs only some of the
    words (see build_query). `sources` keeps the search to those source ids."""
    match, terms = build_query(query, any_words)
    if not match:
        raise SearchError("Nothing to search for: give at least one word.")
    store.sync(ws)
    con = store.connect(ws)
    try:
        con.execute("begin")  # ranks, labels, and coverage from the same store snapshot
        hidden_col = "local_hidden" if boundary == "local" else "ai_hidden"
        want = max(limit, 50) if meaning else limit
        only = sorted(set(sources)) if sources is not None else None
        where = " and source_id in (select value from json_each(?))" if only else ""
        if exclude_ai:
            where += f" and source_id not in (select id from sources where {hidden_col} = 1)"
        rows = con.execute(
            f"select body, source_id, kind, unit, first_line, bm25(units, 1.0, {CONTEXT_WEIGHT}) from units where units match ?" + where +
            f" order by bm25(units, 1.0, {CONTEXT_WEIGHT}) limit ?",
            (match, json.dumps(only), want) if only else (match, want),
        ).fetchall() if only is None or only else []
        LAST_NOTE["passages"] = ""
        by_meaning = set()
        if meaning:
            rows, by_meaning = _fuse_passages(ws, con, query, rows, exclude_ai and boundary == "ai", only, limit)
        rows = rows[:limit]
        wanted = sorted({r[1] for r in rows})
        labels, readings = {}, {}
        for i in range(0, len(wanted), 900):
            ids = wanted[i:i + 900]
            for sid, name, fences, status, meta in con.execute(
                    f"select id, name, fences, status, meta from sources where id in ({','.join('?' * len(ids))})", ids):
                labels[sid] = (name, json.loads(fences), status)
                readings[sid] = (json.loads(meta) if meta else {}).get("coverage") or {}
        cov = _coverage(con, ws, exclude_ai, boundary)
        rows, failures = _integrity_filter(ws, rows)
        for sid, why in failures.items():
            name, _, status = labels[sid]
            if status in READABLE:
                cov["searched"] -= 1
                if status == "partial":
                    cov["partial"] -= 1
            if not any(row[0] == sid for row in cov["unreadable"]):
                cov["unreadable"].append((sid, name, why))
            if "no fingerprint for its text copy" in why:
                cov["needs_fingerprint"] += 1
    except sqlite3.OperationalError as e:
        raise SearchError(f"The search could not run: {e}")
    finally:
        con.close()
    hits: List[Hit] = []
    for body, sid, kind, unit, first, score in rows:
        lines = body.split("\n")
        if (sid, kind, unit, first) in by_meaning:  # no word of the question picks a line: point at the passage's longest
            best = max(range(len(lines)), key=lambda i: (len(lines[i].strip()), -i))
        else:
            best = max(range(len(lines)), key=lambda i: (_line_score(lines[i], terms), -i))
        n = int(first) + best + 1
        line = lines[best]
        if kind == "page":
            loc = Locator(sid, "page", unit, n)
        elif kind == "message":
            loc = Locator(sid, "message", unit, n)
        elif kind == "doc":
            loc = Locator(sid, "lines", None, n)
        elif kind == "row":
            loc = Locator(sid, "row", unit, col=line.partition(": ")[0])
        else:
            loc = Locator(sid, "json", line.partition(" = ")[0])
        name, fences, _ = labels[sid]
        fast = kind == "page" and textfmt.fast_ocr_line(readings.get(sid), unit, lines, best)  # a page is one passage
        hits.append(Hit(loc, name, line.strip(), score, (sid, kind, unit, first) in by_meaning, fences, fast))
    return hits, cov


def _body_now(blocks, kind, unit, first):
    """The body an index row should hold now, from the verified blocks, or None if its place is gone."""
    from . import store

    for block in blocks:
        if block.kind != kind or str(block.unit) != str(unit):
            continue
        for start, end, _ in store._passages(block):
            if start == int(first):
                return "\n".join(textfmt.display(block, line) for line in block.lines[start:end])
    return None


def _integrity_filter(ws, rows):
    """Drop hits whose registered reading or current snippet fails verification, without hiding valid sources."""
    from .sources import load_meta, read_twin

    good, failures, readings = [], {}, {}
    for row in rows:
        sid = row[1]
        if sid not in readings:
            try:
                found = read_twin(ws, load_meta(ws, sid))
                if found is None:
                    raise CollatorError(f"{sid} has no registered text copy; nothing was checked against it.")
                readings[sid] = found[2]
            except (CollatorError, ValueError, UnicodeError) as e:
                readings[sid] = None
                failures[sid] = str(e)
        if readings[sid] is None:
            continue
        if row[0] != _body_now(readings[sid], row[2], row[3], row[4]):
            failures[sid] = f"{sid}'s indexed passage no longer matches the registered reading."
            continue
        good.append(row)
    return good, {sid: why for sid, why in failures.items() if why is not None}


def _fuse_passages(ws, con, query: str, rows, exclude_ai, only, limit: int):
    """The word order of passages fused with their order by meaning (collator/meaning.py), rank by rank: (rows, the
    passages found by meaning alone, as (source, kind, unit, first line))."""
    from . import meaning as M

    allowed = set(only) if only is not None else None
    order, note = M.rank_passages(ws, query, lambda sid: allowed is None or sid in allowed, depth=max(M.DEPTH, limit),
                                  con=con, exclude_ai=exclude_ai)
    LAST_NOTE["passages"] = note
    if not order:
        return rows, set()
    key = {M.passage_id(r[1], r[2], r[3], r[4]): r for r in rows}
    fused = M.fuse(list(key), order, PASSAGE_MEANING_WEIGHT, depth=max(limit, M.DEPTH))[:limit]
    out, found, by_source = [], set(), {}
    for pid in fused:
        if pid in key:
            out.append(key[pid])
            continue
        sid, kind, unit, first = pid.split("|", 3)
        if sid not in by_source:  # a source's passages through unit_map, which is indexed by source: never a scan of them all
            by_source[sid] = {M.passage_id(*row[1:5]): row for row in con.execute(
                "select u.body, u.source_id, u.kind, u.unit, u.first_line from unit_map m join units u on u.rowid = m.unit "
                "where m.source_id = ?", (sid,))}
        r = by_source[sid].get(pid)
        if r:
            out.append((*r, 0.0))
            found.add((r[1], r[2], r[3], r[4]))
    return out, found


def _kept_out(ws: Workspace, labels, boundary: str) -> bool:
    return any(label not in ws.profile.fences for label in labels) or ws.profile.keeps_out(labels, boundary)


def _coverage(con, ws, exclude_ai: bool, boundary: str = "ai") -> dict:
    """What a search covered, counted in the store."""
    total = searched = partial = fenced = skipped = 0
    unreadable = []
    for status, fences, n in con.execute("select status, fences, count from source_counts"):
        total += n
        labels = json.loads(fences)
        if labels and (ws.profile.keeps_out(labels, "index") or (exclude_ai and _kept_out(ws, labels, boundary))):
            fenced += n
        elif status in READABLE:
            searched += n
            if status == "partial":
                partial += n
        elif status == "skipped":  # pictures a person keeps to look at: counted, not listed as failures
            skipped += n
    sql = ("select id, name, status, meta from sources where current = 1 and status not in ('read', 'partial') "
           "and status <> 'skipped' and meta is not null")
    if exclude_ai:
        sql += " and local_hidden = 0" if boundary == "local" else " and ai_hidden = 0"
    needs_fingerprint = 0
    for sid, name, status, meta in con.execute(sql + " order by rowid"):
        notes = json.loads(meta)["coverage"].get("notes", [])
        unreadable.append((sid, name, "; ".join(notes) or status))
        needs_fingerprint += any("no fingerprint for its text copy" in note for note in notes)
    return {"total": total, "searched": searched, "partial": partial, "unreadable": unreadable, "fenced": fenced,
            "skipped": skipped, "needs_fingerprint": needs_fingerprint}


PASSAGE_MEANING_WEIGHT = 0.25  # the meaning order's share for passages (measured: 0.15, 0.25, 0.5, and 1 against words alone)
DEMOTE_REPLACED = False  # measured and left off: replaced items are marked, not ranked lower (see CHANGES 0.30.0)
MAIN_WEIGHT = 3.0  # a word in what a record is counts three times a word in its notes
CONTEXT_WEIGHT = 1.0  # a word in the headings above a passage counts as a word in its text (on a case's 7,624 probes:
# 0.25, 0.5, 1, and 2 put 36.1, 36.7, 37.3, and 37.9% of passages in the top 5; from 29.9% before)


LAST_NOTE = {"meaning": "", "passages": ""}  # what the last record search said about meaning search


def search_records(ws: Workspace, query: str, limit: int = 20, exclude_ai: bool = False, any_words: bool = False,
                   rtype: str = None, meaning: Optional[bool] = None, boundary: str = "ai") -> List[RecordHit]:
    """Records matching the words, best first: the same words as `search`, over each record's field
    values and quotes, a word in a record's main field (what it is) counting more than one in its other
    fields. With rtype, records of that type only. With exclude_ai, records fenced from AI are left out.
    When meaning search is ready (`collator meaning --refresh`) and not turned off, the word order is fused
    with the order by meaning (collator/meaning.py); meaning=False orders by words alone."""
    match, terms = build_query(query, any_words)
    if not match:
        raise SearchError("Nothing to search for: give at least one word.")
    store.sync(ws)
    rank = f"bm25(record_units, {MAIN_WEIGHT}, 1.0)"
    hidden_col = "local_hidden" if boundary == "local" else "ai_hidden"
    sql = f"select main, body, record_id, type, {rank}, replaced from record_units where record_units match ?"
    params = [match]
    if rtype:
        sql += " and type = ?"
        params.append(rtype)
    if exclude_ai:
        sql += f" and {hidden_col} = 0"
    sql += f" order by {rank} limit ?"
    want = limit if meaning is False else max(limit, 50)
    params.append(want)
    try:
        with closing(store.connect(ws)) as con:
            con.execute("begin")  # a hit's text, vector, and visibility all come from the same record state
            rows = con.execute(sql, params).fetchall()
            return _rank_records(ws, con, query, terms, rows, limit, meaning, rtype, exclude_ai, boundary)
    except sqlite3.OperationalError as e:
        raise SearchError(f"The search could not run: {e}")


def _rank_records(ws, con, query, terms, rows, limit, meaning, rtype, exclude_ai, boundary):
    phrase = _phrase(query)
    ranks = {r[2]: _phrase_rank(phrase, r[0], r[1]) for r in rows}
    gone = {r[2] for r in rows if r[5]} if DEMOTE_REPLACED else set()
    rows.sort(key=lambda r: (r[2] in gone, ranks[r[2]]))  # stable: among otherwise equal rows, keep the word rank
    hits = [RecordHit(rid, rt, shown_line(main, body, terms), score, replaced=str(rep or "")) for main, body, rid, rt, score, rep in rows]
    LAST_NOTE["meaning"] = ""
    if meaning is False:
        return hits[:limit]
    from . import meaning as M

    M.forget_queries()
    depth = max(limit, M.DEPTH)
    order, note = M.rank(ws, query, lambda rid, rt, hidden: (not rtype or rt == rtype) and not (exclude_ai and boundary == "ai" and hidden),
                         con=con, depth=depth, exclude_ai=exclude_ai, boundary=boundary)
    LAST_NOTE["meaning"] = note
    if not order:
        return hits[:limit]
    by_id = {h.record_id: h for h in hits}
    fused = M.fuse([h.record_id for h in hits], order, depth=depth)[:limit]
    extra = [rid for rid in fused if rid not in by_id]
    for i in range(0, len(extra), 900):
        ids = extra[i:i + 900]
        sql = ("select u.main, u.body, m.record_id, u.type, u.replaced from record_map m join record_units u on u.rowid = m.unit "
               f"where m.record_id in ({','.join('?' * len(ids))})")
        for main, body, rid, rt, rep in con.execute(sql, ids):
            by_id[rid] = RecordHit(rid, rt, shown_line(main, body, terms), 0.0, True, str(rep or ""))
            if DEMOTE_REPLACED and rep:
                gone.add(rid)
    fused.sort(key=lambda rid: ranks.get(rid, 2))  # an exact phrase in what a row is stays first, whatever meaning says
    if DEMOTE_REPLACED:
        fused.sort(key=lambda rid: rid in gone)  # stable: replaced items after the rest, by meaning too
    found = sum(1 for rid in fused if rid in by_id and by_id[rid].by_meaning)
    if found:
        LAST_NOTE["meaning"] = f"{found} found by meaning, not by the words"
    return [by_id[rid] for rid in fused if rid in by_id]


def _phrase(query: str) -> str:
    """The question's words in order, when there are at least two: a row that holds them all, in that order, is
    what was asked for."""
    words = WORD_RE.findall(_norm(query.replace('"', " ")))
    return " " + " ".join(words) + " " if len(words) >= 2 else ""


def _phrase_rank(phrase: str, main: str, body: str) -> int:
    """0 when the phrase is in what the row is (its main column), whole and in order; 2 otherwise (a note that
    repeats the words is no reason to move a row up)."""
    if phrase and phrase in " " + " ".join(WORD_RE.findall(_norm(main or ""))) + " ":
        return 0
    return 2


def shown_line(main: str, body: str, terms) -> str:
    """The line a record hit shows: its main field (what the record is) unless the words are only in another field."""
    mains = [x for x in (main or "").split("\n") if x.strip()]
    lines = [x for x in (body or "").split("\n") if x.strip()]
    best_main = max(range(len(mains)), key=lambda i: (_line_score(mains[i], terms), -i)) if mains else None
    if best_main is not None and (_line_score(mains[best_main], terms) or not lines):
        return mains[best_main].strip()
    if not lines:
        return ""
    best = max(range(len(lines)), key=lambda i: (_line_score(lines[i], terms), -i))
    if best_main is not None and not _line_score(lines[best], terms):
        return mains[best_main].strip()
    return lines[best].strip()


def search_coverage(ws: Workspace, exclude_ai: bool = True):
    """(metas, coverage) without searching: what a search would cover."""
    from .sources import list_sources

    metas = list_sources(ws)
    return metas, coverage_summary(ws, metas, exclude_ai)


def sources_with_words(ws: Workspace, words) -> Counter:
    """For each searchable source, how many of these words it holds."""
    store.sync(ws)
    found: Counter = Counter()
    con = store.connect(ws)
    try:
        for word in dict.fromkeys(w for w in words if WORD_RE.fullmatch(w)):
            for (sid,) in con.execute("select distinct source_id from units where units match ?", ('body : "' + word + '"',)):
                found[sid] += 1
    finally:
        con.close()
    return found


def sources_with_phrase(ws: Workspace, phrase: str):
    """Searchable sources holding these words together, in order."""
    words = WORD_RE.findall(phrase)
    if not words:
        return []
    store.sync(ws)
    con = store.connect(ws)
    try:
        rows = con.execute(
            "select distinct source_id from units where units match ?", ('body : "' + " ".join(words) + '"',)
        ).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


def coverage_summary(ws: Workspace, metas, exclude_ai: bool = False) -> dict:
    def kept_out(m):
        labels = m.get("fences") or ()
        return ws.profile.keeps_out(labels, "index") or (exclude_ai and _kept_out(ws, labels, "ai"))

    metas = [m for m in metas if not m.get("superseded_by")]  # earlier versions of a file are history
    fenced = [m for m in metas if kept_out(m)]
    open_ = [m for m in metas if not kept_out(m)]
    from .sources import fingerprint_needed

    needs = [m for m in open_ if fingerprint_needed(ws, m)]
    need_ids = {m["id"] for m in needs}
    unreadable = [m for m in open_ if m["coverage"].get("status") not in (*READABLE, "skipped") and m["id"] not in need_ids]
    return {
        "total": len(metas),
        "searched": sum(1 for m in open_ if m["coverage"].get("status") in READABLE)
                    - sum(m["coverage"].get("status") in READABLE for m in needs),
        "partial": sum(1 for m in open_ if m["coverage"].get("status") == "partial")
                   - sum(m["coverage"].get("status") == "partial" for m in needs),
        "unreadable": [(m["id"], m["original_name"], "; ".join(m["coverage"].get("notes", [])) or m["coverage"].get("status"))
                       for m in unreadable]
                      + [(m["id"], m["original_name"], "no fingerprint for its text copy; run collator reread --outdated")
                         for m in needs],
        "fenced": len(fenced),
        "skipped": sum(1 for m in open_ if m["coverage"].get("status") == "skipped"),
        "needs_fingerprint": len(needs),
    }
