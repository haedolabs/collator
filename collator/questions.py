"""The fixed question set: questions, each with what answers it, run with no model.

A workspace keeps them in questions.csv: `question`, `answer_record`, `note`, and an optional `type`.
The answer is a source id, a locator, or a record id; several can be given, separated by `|`, and any
of them counts. A search for the question's words (any of them, ranked) is run, and:

- answered by a record, the question is scored at the row level: it passes when an answering record is
  among the top records found, of the `type` the question names if it names one (as someone asking
  about a deadline searches the deadlines);
- answered by a source or a locator, at the document level: it passes when an answering source is among
  the top sources found.

Answers that are fenced, retired, or not readable are counted apart, not scored.

It is the regression test for finding things, and the parity test when a matter moves in from another
system: the same questions, answered by both.
"""
from __future__ import annotations

import csv
from collections import Counter

from . import index as I
from . import records as R
from .sources import list_sources


def load(ws):
    path = ws.root / "questions.csv"
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [row for row in csv.DictReader(f) if (row.get("question") or "").strip()]


def _answers(raw: str, recs: dict):
    """(sources, records, unknown) named by an answer_record cell."""
    sources, records, unknown = set(), set(), []
    for part in (raw or "").split("|"):
        part = part.strip()
        if not part:
            continue
        if part.startswith("rec-") or ("/" in part and not part.startswith("src-")):
            if part in recs:
                records.add(part)
            else:
                unknown.append(part)
        elif part.startswith("src-"):
            sources.add(part.split("#")[0])
        else:
            unknown.append(part)
    return sources, records, unknown


def level(row, recs: dict) -> str:
    """'record' when the question is answered by a record, else 'source'."""
    return "record" if _answers(row.get("answer_record", ""), recs)[1] else "source"


def _by_record(ws, row, expected, recs, metas, top, exclude_ai):
    live = [recs[r] for r in expected if not recs[r]["retired"]]
    if not live:
        return "no-answer", None
    if all(R.kept_out(ws, r, "index", metas) or (exclude_ai and R.kept_out(ws, r, "ai", metas)) for r in live):
        return "fenced", None
    try:
        hits = I.search_records(ws, row["question"], limit=top, exclude_ai=exclude_ai, any_words=True,
                                rtype=(row.get("type") or "").strip() or None)
    except I.SearchError:
        return "missed", None
    for n, h in enumerate(hits, 1):
        if h.record_id in expected:
            return "found", n
    return "missed", None


def _by_source(ws, row, expected, metas, top, exclude_ai):
    known = [metas[s] for s in expected if s in metas]
    if known and all(ws.profile.keeps_out(m["fences"], "index") or (exclude_ai and ws.profile.keeps_out(m["fences"], "ai")) for m in known):
        return "fenced", None
    if known and all(m["coverage"].get("status") not in I.READABLE for m in known):
        return "unreadable", None
    try:
        hits, _ = I.search(ws, row["question"], limit=top * 20, exclude_ai=exclude_ai, any_words=True)
    except I.SearchError:
        return "missed", None
    seen = []
    for h in hits:
        if h.locator.source_id not in seen:
            seen.append(h.locator.source_id)
        if h.locator.source_id in expected:
            return "found", len(seen)
        if len(seen) >= top:
            break
    return "missed", None


def run(ws, top: int = 10, exclude_ai: bool = False):
    """One result per question: (row, outcome, rank). Outcomes: found, missed, fenced, unreadable, no-answer."""
    metas = {m["id"]: m for m in list_sources(ws)}
    recs = R.replay(ws)
    results = []
    for row in load(ws):
        sources, records, _ = _answers(row.get("answer_record", ""), recs)
        if records:
            outcome, rank = _by_record(ws, row, records, recs, metas, top, exclude_ai)
        elif sources:
            outcome, rank = _by_source(ws, row, sources, metas, top, exclude_ai)
        else:
            outcome, rank = "no-answer", None
        results.append((row, outcome, rank))
    return results


def summary(results, top: int) -> dict:
    c = Counter(outcome for _, outcome, _ in results)
    ranks = [rank for _, outcome, rank in results if outcome == "found"]
    scored = c["found"] + c["missed"]
    return {
        "questions": len(results),
        "scored": scored,
        "top1": sum(1 for r in ranks if r == 1),
        "top3": sum(1 for r in ranks if r <= 3),
        f"top{top}": len(ranks),
        "missed": c["missed"],
        "fenced": c["fenced"],
        "unreadable": c["unreadable"],
        "no_answer": c["no-answer"],
    }
