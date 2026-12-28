"""The research kernel: read-only operations with structured answers, one implementation for every binding.

    kernel.run(ws, "find", {"query": "hearing"}, boundary="ai")   -> Outcome (raises on refusal)
    kernel.execute(ws, "find", {"query": "hearing"}, "ai")        -> the versioned envelope (never raises)

Each operation is written once. It decides what a reader may see (the fences, for an assistant or a
local model), reads the record, and returns an `Outcome`: the structured answer and its provenance, what was
covered, what was withheld (counted, never named), and the plain text the tool server has always sent. The
tool server (`collator/mcp.py`) is only a binding: it sends `Outcome.text` as before and the envelope beside it.

The envelope (`SCHEMA`, "collator.kernel/1"):

    schema, operation, ok, boundary ("ai" or "local"),
    data         the answer, bounded; null for a refusal
    provenance   addresses the answer rests on, made by the operation from what it read (never read back from
                 the text): [{"kind": "place"|"source"|"record"|..., "address": "src-...#p2:l4"}]
    coverage     what a search or a check could read, where that applies; otherwise null
    withheld     what was left out for this reader, as counts
    limits       the caps that applied and whether they cut the answer
    problems     [{"code", "severity", "message"}]: things to know about a successful answer
    error        null, or {"code", "message"} for a refusal. A refusal has no data, no provenance, no coverage,
                 and no counts, and its message never names or quotes anything fenced: a source that does not
                 exist and one that is fenced get the same answer.

Every answer is bounded: lists are capped (`MAX_*`), long strings are cut, and an envelope still larger than
`MAX_BYTES` becomes a `too_large` refusal. Nothing here writes, logs, or reaches out.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from checks.quote import check as check_quote
from checks.quote import describe

from . import CollatorError
from . import index as I
from . import records as R
from . import verify as V
from .locators import LocatorError
from .locators import parse as parse_locator
from .rules import fenced_from_ai
from .sources import load_meta, read_place

SCHEMA = "collator.kernel/1"
OPERATIONS = ("find", "show", "record", "trace", "coverage", "check_quote", "status", "verify_claims")
BOUNDARIES = ("ai", "local")
WHO = {"ai": "AI", "local": "local models"}

MAX_FIND = 100
MAX_SHOW_LINES = 400
MAX_EVIDENCE = 50
MAX_HISTORY = 100
MAX_LIST = 100
MAX_WHO = 50
MAX_UNREADABLE = 50
MAX_STRING = 4000
MAX_BYTES = 262144

REFUSAL_MESSAGES = {
    "unavailable": "That is not available to this reader.",
    "unreadable": "That could not be read.",
    "refused": "That could not be done.",
    "unknown_operation": "No such operation.",
    "too_large": "The answer was larger than a structured answer may be; ask for less.",
}
SAFE_CODES = ("invalid_argument", "unsupported")  # their messages say nothing but what the caller sent or what the tool is


class Refused(CollatorError):
    """A refusal with a code. `str(e)` is the text the tool server has always sent; `public` is what a
    structured answer says, which is the same only when that text can name nothing a reader may not see."""

    def __init__(self, code: str, message: str, public: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.public = public if public is not None else (message if code in SAFE_CODES else REFUSAL_MESSAGES[code])


@dataclass
class Outcome:
    operation: str
    boundary: str
    data: Any
    text: str
    provenance: List[dict] = field(default_factory=list)
    coverage: Optional[dict] = None
    withheld: Dict[str, int] = field(default_factory=dict)
    limits: Dict[str, Any] = field(default_factory=dict)
    problems: List[dict] = field(default_factory=list)


def _problem(code: str, message: str, severity: str = "warning") -> dict:
    return {"code": code, "severity": severity, "message": message}


def _address(addr: str, kind: Optional[str] = None) -> dict:
    if kind is None:
        from . import relations as RL

        try:
            kind = RL.kind_of(addr)
        except CollatorError:
            kind = "item"
    return {"kind": kind, "address": addr}


def _addresses(addrs, limit: Optional[int] = None) -> List[dict]:
    limit = MAX_SHOW_LINES if limit is None else limit
    seen, out = set(), []
    for a in addrs:
        if a and a not in seen and len(out) < limit:
            seen.add(a)
            out.append(_address(a))
    return out


# ------------------------------------------------------------------ what a reader may see


def _boundaries(boundary) -> tuple:
    if isinstance(boundary, str):
        if boundary not in BOUNDARIES:
            raise Refused("invalid_argument", f"boundary must be one of {', '.join(BOUNDARIES)}.")
        return (boundary,)
    if (isinstance(boundary, (tuple, list, set, frozenset)) and boundary
            and all(isinstance(b, str) and b in BOUNDARIES for b in boundary)):
        return tuple(b for b in BOUNDARIES if b in boundary)
    raise Refused("invalid_argument", f"boundary must be one of {', '.join(BOUNDARIES)}.")


def _primary(bs: tuple) -> str:
    return "ai" if "ai" in bs else "local"


def _who(bs: tuple) -> str:
    return "AI and local models" if len(bs) > 1 else WHO[bs[0]]


def _labels_kept_out(ws, labels, boundary) -> bool:
    bs = _boundaries(boundary)
    return any(label not in ws.profile.fences for label in labels) or any(ws.profile.keeps_out(labels, b) for b in bs)


def _record_kept_out(ws, rec: dict, boundary, metas: Optional[dict] = None) -> bool:
    return _labels_kept_out(ws, R.fences_of(ws, rec, metas), boundary)


def fenced(ws, source_id: str, boundary="ai") -> bool:
    bs = _boundaries(boundary)
    meta = load_meta(ws, source_id)
    labels = meta["fences"]
    if any(label not in ws.profile.fences for label in labels):
        return True
    return any(fenced_from_ai(ws, meta) if b == "ai" else ws.profile.keeps_out(labels, b) for b in bs)


def _held(ws, meta: dict, boundary) -> bool:
    """Whether this reader may not read the source's text: fenced from it, kept out of search, or carrying an unknown fence."""
    bs = _boundaries(boundary)
    labels = meta["fences"]
    if any(label not in ws.profile.fences for label in labels):
        return True
    if "ai" in bs and (fenced_from_ai(ws, meta) or bool(ws.profile.held_from_reading(labels))):
        return True
    if "local" in bs and (ws.profile.keeps_out(labels, "local") or ws.profile.keeps_out(labels, "index")):
        return True
    return False


def _meta(ws, source_id: str) -> dict:
    try:
        return load_meta(ws, source_id)
    except CollatorError as e:
        raise Refused("unavailable", str(e))


def _locator(text):
    if not isinstance(text, str):
        raise Refused("invalid_argument", "Give a locator as text.")
    try:
        return parse_locator(text)
    except LocatorError as e:
        raise Refused("invalid_argument", str(e))


def _text_arg(args: dict, name: str) -> str:
    value = args[name]
    if not isinstance(value, str):
        raise Refused("invalid_argument", f"{name} must be text.")
    return value


def _limit(args: dict, name: str, default: int, hi: int, problems: List[dict]) -> int:
    raw = args.get(name, default)
    if isinstance(raw, bool):
        raise Refused("invalid_argument", f"{name} must be a whole number.")
    try:
        n = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise Refused("invalid_argument", f"{name} must be a whole number.")
    kept = max(1, min(n, hi))
    if kept != n:
        problems.append(_problem("limit_adjusted", f"{name} was {n}; it was kept between 1 and {hi}."))
    return kept


def _boundary_ok(ws, boundary) -> None:
    """Coverage and status are counted for assistants. A local model gets them only when no fence keeps something out of
    local models alone, since they are not counted any other way."""
    bs = _boundaries(boundary)
    if "local" in bs and any("local" in spec.get("keeps_out", []) and "ai" not in spec.get("keeps_out", [])
                             for spec in ws.profile.fences.values()):
        raise Refused("unsupported", "This is not counted for local models in this workspace.")


def _coverage_view(cov: dict) -> dict:
    unreadable = [{"id": sid, "name": name, "why": why} for sid, name, why in cov["unreadable"]]
    return {"total": cov["total"], "searched": cov["searched"], "partial": cov.get("partial", 0),
            "fenced": cov["fenced"], "skipped": cov.get("skipped", 0), "needs_fingerprint": cov.get("needs_fingerprint", 0),
            "unreadable": unreadable[:MAX_UNREADABLE], "unreadable_total": len(unreadable)}


# ------------------------------------------------------------------ operations


def _find(ws, args: dict, boundary) -> Outcome:
    from .sources import list_sources

    bs = _boundaries(boundary)
    primary = _primary(bs)
    problems: List[dict] = []
    query = _text_arg(args, "query")
    limit = _limit(args, "limit", 20, MAX_FIND, problems)
    metas = [m for m in list_sources(ws) if not m.get("superseded_by")]
    extra_hidden = [m for m in metas
                    if not ws.profile.keeps_out(m["fences"], "index")
                    and not _labels_kept_out(ws, m["fences"], primary)
                    and _labels_kept_out(ws, m["fences"], bs)]
    only = ([m["id"] for m in metas if not ws.profile.keeps_out(m["fences"], "index")
             and not _labels_kept_out(ws, m["fences"], bs)] if extra_hidden else None)
    viewer = bool(ws.profile.view_key)
    if viewer:
        # The store marks what the workspace's own fences keep from an assistant, which is not what is open to this
        # viewer: search exactly the sources this viewer may read, by words alone, and count the rest from their labels.
        only = [m["id"] for m in metas if not ws.profile.keeps_out(m["fences"], "index") and not _labels_kept_out(ws, m["fences"], bs)]
    try:
        if viewer:
            hits, _ = I.search(ws, query, limit=limit, exclude_ai=False, sources=only)
            cov = I.coverage_summary(ws, metas, exclude_ai=True)
        else:
            hits, cov = I.search(ws, query, limit=limit, exclude_ai=True, boundary=primary, sources=only, meaning=True)
    except I.SearchError as e:
        raise Refused("invalid_argument", str(e))
    hits = [h for h in hits if not ws.profile.keeps_out(h.fences, "index") and not _labels_kept_out(ws, h.fences, bs)]
    if extra_hidden:
        hidden_ids = {m["id"] for m in extra_hidden}
        cov = dict(cov)
        cov["unreadable"] = [row for row in cov["unreadable"] if row[0] not in hidden_ids]
        for m in extra_hidden:
            cov["fenced"] += 1
            st = m["coverage"].get("status")
            if st in I.READABLE:
                cov["searched"] = max(0, cov["searched"] - 1)
                if st == "partial":
                    cov["partial"] = max(0, cov["partial"] - 1)
            elif st == "skipped":
                cov["skipped"] = max(0, cov["skipped"] - 1)
    lines = [f"{h.locator}  ({h.source_name})" + ("  (by meaning)" if h.by_meaning else "")
             + ("  (fast OCR: check the original)" if h.fast_ocr else "") + f"  {h.line}" for h in hits] or ["No match."]
    lines.append(f"Searched {cov['searched']} of {cov['total']} sources; {len(cov['unreadable'])} not readable; "
                 + (f"{cov['skipped']} pictures kept to look at, with no text read; " if cov.get("skipped") else "")
                 + f"{cov['fenced']} fenced and left out. An empty search covers only what could be read.")
    shown = [{"locator": str(h.locator), "source": h.locator.source_id, "source_name": h.source_name, "line": h.line,
              "score": round(float(h.score), 4), "by_meaning": bool(h.by_meaning), "fast_ocr": bool(h.fast_ocr),
              "never_evidence": ws.profile.keeps_out(h.fences, "evidence")} for h in hits]
    if not hits:
        problems.append(_problem("no_match", "An empty search covers only what could be read, and only the dates the record spans.", "info"))
    if cov["unreadable"]:
        problems.append(_problem("unreadable_sources", f"{len(cov['unreadable'])} source(s) could not be read, so this search did not cover them."))
    return Outcome("find", primary, {"query": query, "hits": shown}, "\n".join(lines),
                   provenance=_addresses((h["locator"] for h in shown), MAX_FIND), coverage=_coverage_view(cov),
                   withheld={"sources": cov["fenced"]},
                   limits={"limit": limit, "max": MAX_FIND, "returned": len(shown), "may_have_more": len(shown) == limit},
                   problems=problems)


def _show(ws, args: dict, boundary) -> Outcome:
    bs = _boundaries(boundary)
    primary = _primary(bs)
    loc = _locator(args["locator"])
    meta = _meta(ws, loc.source_id)
    if _held(ws, meta, bs):
        raise Refused("unavailable", f"{loc.source_id} is fenced ({', '.join(meta['fences'])}); its text is not shown here.")
    if meta.get("table"):
        raise Refused("unsupported", f"{loc.source_id} is the table {meta['table']}; its rows are read with the records tool, each within its fences.",
                      public="This source is a table; its rows are read with the records tool, each within its fences.")
    if loc.visual:
        from . import media

        try:
            placed = media.place(ws, loc)
        except CollatorError as e:
            raise Refused("unreadable", str(e))
        return Outcome("show", primary, {"source": loc.source_id, "visual": placed}, json.dumps(placed, ensure_ascii=False),
                       provenance=[_address(str(loc), "place")] if placed is not None else [])
    try:
        meta, lines = read_place(ws, loc, fast=True)
    except CollatorError as e:
        raise Refused("unreadable", str(e), public=str(e))
    notes = [label for label in meta["fences"] if ws.profile.keeps_out([label], "evidence")]
    mark = f"; {', '.join(notes)}: never evidence" if notes else ""
    shown = lines[:MAX_SHOW_LINES]
    problems, limits = [], {"max_lines": MAX_SHOW_LINES, "lines_total": len(lines), "lines_returned": len(shown),
                            "truncated": len(shown) < len(lines), "first_omitted": None}
    if limits["truncated"]:
        limits["first_omitted"] = str(lines[len(shown)][0])
        problems.append(_problem("truncated", f"{len(lines) - len(shown)} more line(s) at this place; ask for a narrower place, "
                                              f"starting at {limits['first_omitted']}."))
    text_lines = [f"{meta['original_name']} ({meta['coverage']['status']}{mark})"]
    text_lines += [f"{l}  {t}" + ("  (fast OCR)" if fast else "") for l, t, fast in shown]
    if limits["truncated"]:
        text_lines.append(f"[truncated: lines_total={len(lines)}; lines_returned={len(shown)}; "
                          f"first_omitted={limits['first_omitted']}; max_lines={MAX_SHOW_LINES}]")
    text = "\n".join(text_lines)
    if any(fast for _, _, fast in shown):
        problems.append(_problem("fast_ocr", "Lines marked fast_ocr were read by fast OCR, which can hold more errors: check the original.",
                                 "info"))
    data = {"source": meta["id"], "name": meta["original_name"], "reading": meta["coverage"]["status"], "never_evidence": bool(notes),
            "lines": [{"locator": str(l), "text": t, **({"fast_ocr": True} if fast else {})} for l, t, fast in shown]}
    provenance = _addresses((str(l) for l, _, _ in shown)) if limits["truncated"] else [_address(str(loc), "source" if loc.kind == "source" else "place")]
    return Outcome("show", primary, data, text, provenance=provenance, limits=limits, problems=problems)


def _quote(ws, ev: dict, boundary) -> Optional[str]:
    return None if fenced(ws, ev["at"].split("#")[0], boundary) else ev["quote"]


def _record(ws, args: dict, boundary) -> Outcome:
    bs = _boundaries(boundary)
    primary = _primary(bs)
    who = _who(bs)
    rid = _text_arg(args, "id")
    rec = R.replay(ws).get(rid)
    if rec is None:
        raise Refused("unavailable", f"No record {rid}.")
    if _record_kept_out(ws, rec, bs):
        raise Refused("unavailable", f"{rec['id']} is fenced from {who}; it is not shown here.")
    evidence, quotes, withheld = [], [], 0
    for n, ev in enumerate(rec["evidence"], 1):
        quote = _quote(ws, ev, bs)
        withheld += quote is None
        shown = f"[withheld: its source is fenced from {who}]" if quote is None else quote
        summary = describe(ev["check"], ev["at"])
        quotes.append(f"quote {n}: “{shown}” at {ev['at']}: {summary}")
        evidence.append({"n": n, "quote": quote, "withheld": quote is None, "at": None if quote is None else ev["at"],
                         "result": None if quote is None else ev["check"].get("result"), "summary": None if quote is None else summary})
    raw_history = R.history(ws, rec["id"])
    with R.LogFences(ws, R.read_log(ws)) as lf:
        history = [e for e in raw_history if not _labels_kept_out(ws, lf.of_entry(e), bs)]
    history_withheld = len(raw_history) - len(history)
    hist_lines = [f"change {e['seq']} {e['at']} {e['by']} {e['op']}: {e['why']}" for e in history]
    if history_withheld:
        hist_lines.append(f"{history_withheld} change(s) touching material fenced from {who} are left out.")
    data = {"id": rec["id"], "type": rec["type"], "status": rec["status"], "retired": bool(rec.get("retired")),
            "fields": rec["fields"], "evidence": evidence[:MAX_EVIDENCE],
            "history": [{"seq": e["seq"], "at": e["at"], "by": e["by"], "op": e["op"], "why": e["why"]} for e in history[:MAX_HISTORY]]}
    limits = {"max_evidence": MAX_EVIDENCE, "evidence_total": len(evidence), "evidence_returned": len(data["evidence"]),
              "max_history": MAX_HISTORY, "history_total": len(history), "history_returned": len(data["history"])}
    problems = []
    if len(evidence) > MAX_EVIDENCE or len(history) > MAX_HISTORY:
        problems.append(_problem("truncated", "The record has more quotes or changes than a structured answer carries."))
    text = "\n".join([f"{rec['id']}  {rec['type']}  {rec['status']}", json.dumps(rec["fields"], ensure_ascii=False),
                      *quotes[:MAX_EVIDENCE], *hist_lines[:MAX_HISTORY]])
    if len(evidence) > MAX_EVIDENCE or len(history) > MAX_HISTORY:
        text += (f"\n[truncated: evidence_total={len(evidence)}; evidence_returned={len(data['evidence'])}; "
                 f"history_total={len(history)}; history_returned={len(data['history'])}]")
    provenance = [_address(rec["id"], "record")] + [_address(e["at"]) for e in data["evidence"] if e["at"]]
    withheld_counts = {"quotes": withheld}
    if history_withheld:
        withheld_counts["history"] = history_withheld
    return Outcome("record", primary, data, text, provenance=provenance, withheld=withheld_counts, limits=limits, problems=problems)


def _trace(ws, args: dict, boundary) -> Outcome:
    from . import relations as RL
    from . import trace as TR

    bs = _boundaries(boundary)
    primary = _primary(bs)
    who = _who(bs)
    item = _text_arg(args, "item")
    as_of = args.get("as_of")
    if as_of is not None and not isinstance(as_of, str):
        raise Refused("invalid_argument", "as_of must be a date as text.")
    try:
        RL.kind_of(item)
    except CollatorError as e:
        raise Refused("invalid_argument", str(e))
    try:
        labels = RL.fences_of(ws, item)
    except CollatorError as e:
        raise Refused("unavailable", str(e))
    if _labels_kept_out(ws, labels, bs):
        raise Refused("unavailable", f"{item} is fenced from {who}; it is not traced here.")
    try:
        RL.item_exists(ws, item)
    except CollatorError as e:
        raise Refused("unavailable", str(e))
    try:
        t = TR.trace(ws, item, as_of=as_of, for_assistant=("ai" in bs), boundary=bs)
    except CollatorError as e:
        msg = str(e)
        if "withheld" in msg or "fenced" in msg:
            raise Refused("unavailable", msg)
        raise Refused("unreadable", msg)
    lists = ("came_from", "history", "made_from", "rests_on_it", "related", "receipts", "stale", "references")
    data = {k: v for k, v in t.items() if k not in ("receipts_withheld", "history_withheld")}
    cut = {}
    for k in lists:
        if isinstance(data.get(k), list) and len(data[k]) > MAX_LIST:
            cut[k] = len(data[k])
            data[k] = data[k][:MAX_LIST]
    problems = [_problem("truncated", f"{', '.join(sorted(cut))}: more than {MAX_LIST} entries; the rest are not in this answer.")] if cut else []
    addrs = [item] + list(data.get("made_from") or [])
    if RL.kind_of(item) == "record":
        from . import store

        rec = store.get_record(ws, item) or {}
        addrs += [ev["at"] for ev in rec.get("evidence", []) if not fenced(ws, ev["at"].split("#")[0], bs)]
    withheld_counts = {"receipts": int(t.get("receipts_withheld") or 0)}
    if t.get("history_withheld"):
        withheld_counts["history"] = int(t["history_withheld"])
    text_trace = dict(t)
    text_trace.update({k: data[k] for k in cut})
    text = TR.as_text(ws, text_trace)
    if cut:
        text += "\n[truncated: " + "; ".join(f"{k}_total={v}; {k}_returned={len(data[k])}" for k, v in sorted(cut.items())) + "]"
    return Outcome("trace", primary, data, text, provenance=_addresses(addrs, MAX_LIST),
                   withheld=withheld_counts,
                   limits={"max_list": MAX_LIST, "truncated": cut}, problems=problems)


def _coverage(ws, args: dict, boundary) -> Outcome:
    from . import coverage as C

    bs = _boundaries(boundary)
    primary = _primary(bs)
    _boundary_ok(ws, bs)
    channel = args.get("channel")
    if channel is not None and not isinstance(channel, str):
        raise Refused("invalid_argument", "channel must be text.")
    cov = C.channels(ws, exclude_ai=True)
    chans = [c for c in cov["channels"] if not channel or c["name"] == channel]
    left = sum(c["left_out"] for c in cov["channels"])
    channels, cut = [], {}
    for c in chans:
        who = list(c["who"])
        if len(who) > MAX_WHO:
            cut[c["name"]] = len(who)
        channels.append({**{k: v for k, v in c.items() if k != "who"}, "line": C.channel_line(c), "who_total": len(who),
                         "who": [dict(w) for w in who[:MAX_WHO]]})
    gaps = [dict(g) for g in cov["gaps"]]
    problems = []
    if cut:
        problems.append(_problem("truncated", f"A channel lists its first {MAX_WHO} correspondents; {len(cut)} have more."))
    if len(gaps) > MAX_LIST:
        problems.append(_problem("truncated", f"Only the first {MAX_LIST} known gaps are listed."))
    problems.append(_problem("coverage_scope", "An empty search covers only what is on file and the dates it spans; the known gaps are listed.", "info"))
    data = {"today": cov.get("today"), "channels": channels, "gaps": gaps[:MAX_LIST], "gaps_total": len(gaps)}
    lines = []
    for c in channels:
        lines.append(c["line"])
        lines += [f"  {w['who'] or w['item']}" + (f" ({w['name']})" if w["name"] and w["name"] != w["who"] else "")
                  + f": {w['first'] or 'undated'} to {w['last'] or ''} ({w['count']})" for w in c["who"]]
    lines += ["known gap: " + C.gap_line(g) for g in data["gaps"]] or ["No gaps are recorded."]
    if left:
        lines.append(f"{left} item(s) fenced from AI are left out.")
    if cut or len(gaps) > MAX_LIST:
        lines.append(f"[truncated: channels_with_omitted_who={len(cut)}; gaps_total={len(gaps)}; gaps_returned={len(data['gaps'])}]")
    provenance = _addresses([g["id"] for g in data["gaps"]] + [w["item"] for c in channels for w in c["who"] if w.get("item")], MAX_LIST)
    return Outcome("coverage", primary, data, "\n".join(lines) or "Nothing dated is on file.", provenance=provenance,
                   coverage={"channels": len(chans), "gaps": len(gaps)}, withheld={"items": left},
                   limits={"max_who": MAX_WHO, "max_gaps": MAX_LIST, "who_truncated": cut}, problems=problems)


def _check_quote(ws, args: dict, boundary) -> Outcome:
    bs = _boundaries(boundary)
    primary = _primary(bs)
    who = _who(bs)
    quote = _text_arg(args, "quote")
    loc = _locator(args["locator"])
    meta = _meta(ws, loc.source_id)
    if _held(ws, meta, bs):
        raise Refused("unavailable", f"{loc.source_id} is fenced from {who}; quotes are not checked against it here.")
    try:
        res = check_quote(ws, quote, str(loc))
    except CollatorError as e:
        raise Refused("unreadable", str(e), public=str(e))
    summary = describe(res, str(loc))
    data = {"result": res["result"], "match": res.get("match"), "omissions": list(res.get("omissions") or []),
            "place": res.get("place"), "note": res.get("note"), "summary": summary,
            "evidence_eligible": res["result"] == "found"}
    provenance = [_address(res["place"])] if res.get("place") and res["result"] in ("found", "found-elsewhere", "same-words", "in-notes") else []
    reading = meta["coverage"]
    coverage = {"source": meta["id"], "reading": reading.get("status"), "method": reading.get("method"), "partial": reading.get("status") == "partial"}
    problems = []
    if res["result"] == "not-found":
        problems.append(_problem("not_found_scope", "Not found covers only the text that could be read from this source.", "info"))
    return Outcome("check_quote", primary, data, summary, provenance=provenance, coverage=coverage, problems=problems)


def _status(ws, args: dict, boundary) -> Outcome:
    bs = _boundaries(boundary)
    primary = _primary(bs)
    _boundary_ok(ws, bs)
    _, cov = I.search_coverage(ws)
    lines = [f"{cov['total']} sources; {cov['searched']} searchable; {cov['fenced']} fenced and left out."]
    if cov.get("skipped"):
        lines.append(f"{cov['skipped']} picture(s) are kept to look at: their text was not read, by the person's choice.")
    if cov.get("needs_fingerprint"):
        lines.append(f"{cov['needs_fingerprint']} source(s) need a fingerprint: run collator reread --outdated.")
    lines += [f"not readable: {sid} {name_} ({why})" for sid, name_, why in cov["unreadable"][:MAX_UNREADABLE]]
    if len(cov["unreadable"]) > MAX_UNREADABLE:
        lines.append(f"[truncated: unreadable_total={len(cov['unreadable'])}; unreadable_returned={MAX_UNREADABLE}; "
                     f"max_unreadable={MAX_UNREADABLE}]")
    view = _coverage_view(cov)
    problems = [_problem("unreadable_sources", f"{view['unreadable_total']} source(s) could not be read.")] if view["unreadable_total"] else []
    return Outcome("status", primary, {"not_readable": view["unreadable"]}, "\n".join(lines), coverage=view,
                   withheld={"sources": cov["fenced"]}, limits={"max_unreadable": MAX_UNREADABLE}, problems=problems)


def _verify_claims(ws, args: dict, boundary) -> Outcome:
    """Check an answer without creating a draft, report, receipt, or ask."""
    bs = _boundaries(boundary)
    if bs != ("ai",):
        raise Refused("unsupported", "Structured answer verification currently supports the AI boundary only; local answer checking stays in Ask.")
    boundary = "ai"
    answer = _text_arg(args, "answer")
    if not answer.strip():
        raise Refused("invalid_argument", "answer must not be empty.")
    if len(answer) > 60000:
        raise Refused("invalid_argument", "answer must be at most 60,000 characters.")
    given = args.get("given", [])
    if not isinstance(given, list) or len(given) > 200 or not all(isinstance(a, str) and len(a) <= 4000 for a in given):
        raise Refused("invalid_argument", "given must be a list of at most 200 address strings.")
    sentences = V.answer(ws, answer, given, for_assistant=True)
    marks = {k: sum(s["mark"] == k for s in sentences) for k in V.MARKS}
    records = None
    given_visible = []
    for address in given:
        base = address.partition("#")[0]
        if base.startswith("src-"):
            try:
                _locator(address)
                meta = load_meta(ws, base)
            except CollatorError:
                continue
            if not _held(ws, meta, boundary):
                given_visible.append(address)
            continue
        if records is None:
            records = R.replay(ws)
        rec = records.get(address)
        if rec is not None and not R.kept_out(ws, rec, boundary):
            given_visible.append(address)
    provenance = []
    for sentence in sentences:
        for citation in sentence["cites"]:
            for address in citation["places"]:
                base = address.partition("#")[0]
                if base.startswith("src-"):
                    try:
                        _locator(address)
                        meta = load_meta(ws, base)
                    except CollatorError:
                        continue
                    if not _held(ws, meta, boundary):
                        provenance.append(address)
                else:
                    if records is None:
                        records = R.replay(ws)
                    rec = records.get(citation["item"])
                    if rec is not None and not R.kept_out(ws, rec, boundary):
                        provenance.append(address)
    lines = []
    for sentence in sentences:
        lines.append(f"{sentence['mark']}: {sentence['text']}")
        lines += ["  " + note for note in sentence["notes"]]
    problems = [] if sentences else [_problem("no_claims", "No prose sentences were found to check.", "info")]
    return Outcome("verify_claims", boundary, {"sentences": sentences, "marks": marks}, "\n".join(lines) or "No sentences to check.",
                   provenance=_addresses(provenance, 200), withheld={"addresses": len(given) - len(given_visible)}, problems=problems)


_OPERATIONS: Dict[str, Callable[[Any, dict, str], Outcome]] = {
    "find": _find, "show": _show, "record": _record, "trace": _trace, "coverage": _coverage, "check_quote": _check_quote,
    "status": _status, "verify_claims": _verify_claims,
}


# ------------------------------------------------------------------ running and the envelope


def run(ws, name: str, args: Optional[dict], boundary="ai") -> Outcome:
    """One operation's answer. Raises `Refused` (a CollatorError), KeyError for a missing argument, or another
    CollatorError; `execute` turns every one of those into an envelope."""
    bs = _boundaries(boundary)
    operation = _OPERATIONS.get(name) if isinstance(name, str) else None
    if operation is None:
        raise Refused("unknown_operation", f"No tool named {name}.")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise Refused("invalid_argument", "Arguments must be an object.")
    return operation(ws, args, bs)


def _bound(value: Any, cut: List[int]) -> Any:
    if isinstance(value, str):
        if len(value) > MAX_STRING:
            cut[0] += 1
            return value[:MAX_STRING] + "…"
        return value
    if isinstance(value, dict):
        return {str(k): _bound(v, cut) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_bound(v, cut) for v in value]
    return value


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def error_envelope(name: Any, boundary: str, code: str, message: str) -> dict:
    return {"schema": SCHEMA, "operation": name if isinstance(name, str) else None, "ok": False, "boundary": boundary, "data": None,
            "provenance": [], "coverage": None, "withheld": {}, "limits": {}, "problems": [], "error": {"code": code, "message": message}}


def refusal(name: Any, boundary: str, exc: BaseException) -> dict:
    """The envelope for an exception from `run`, saying nothing the reader may not see."""
    if isinstance(exc, Refused):
        return error_envelope(name, boundary, exc.code, exc.public)
    if isinstance(exc, KeyError):
        return error_envelope(name, boundary, "invalid_argument", f"Missing argument: {exc}")
    if isinstance(exc, ValueError):
        return error_envelope(name, boundary, "invalid_argument", "An argument has the wrong form.")
    return error_envelope(name, boundary, "refused", REFUSAL_MESSAGES["refused"])


def envelope(out: Outcome) -> dict:
    """The versioned envelope for a successful outcome, bounded."""
    cut = [0]
    data, coverage = _bound(_plain(out.data), cut), _bound(_plain(out.coverage), cut)
    problems = [_plain(p) for p in out.problems]
    if cut[0]:
        problems.append(_problem("text_truncated", f"{cut[0]} long text value(s) were cut to {MAX_STRING} characters."))
    body = {"schema": SCHEMA, "operation": out.operation, "ok": True, "boundary": out.boundary, "data": data,
            "provenance": _plain(out.provenance), "coverage": coverage, "withheld": _plain(out.withheld),
            "limits": _plain(out.limits), "problems": problems, "error": None}
    if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
        return error_envelope(out.operation, out.boundary, "too_large", REFUSAL_MESSAGES["too_large"])
    return body


def execute(ws, name: str, args: Optional[dict] = None, boundary="ai") -> dict:
    """The envelope for one operation, for a refusal as well as an answer. Never raises for a refusal."""
    try:
        return envelope(run(ws, name, args, boundary))
    except (CollatorError, KeyError, ValueError, OSError, OverflowError) as e:
        try:
            shown_boundary = _primary(_boundaries(boundary))
        except Refused:
            shown_boundary = "ai"
        return refusal(name, shown_boundary, e)
