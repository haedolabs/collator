"""The consistency check: a draft against what must not be said again, and against what was said before.

- **Never repeat.** A table taken in as a never-repeat list (`add --table F --role never-repeat`) holds
  one pattern per row, with what to say instead and the words that exempt a match, if any (such as a
  quotation of an error in order to correct it). A pattern is a regular expression matched without
  regard to case, or plain words when it is not a valid one. An exemption counts only within 120
  characters of the match and inside its paragraph (a line of a text, Markdown, or Word file; on a
  page, text between blank lines), and the match itself is left out, so a pattern cannot exempt
  itself. Each match is a `stop`.
- **A theory with gaps.** A passage citing a theory, or a part of one, whose issue has gaps (no rival
  theory, a part with nothing weighed or only weak items, an item weighed on it and not on its rivals)
  is a `check`, with the gaps.
- **Said before.** A passage that says nearly the same thing as one said before, with a different
  figure or date, is a `check`. What was said before: the drafts sealed with `check --seal` (a sealed
  draft has left), and what `--against` names (a source, a label on sources, or a sealed draft); for a
  draft that says who it is for, drafts sent to audiences are left to the audience check, which names who
  was told. Two passages are nearly the same when, with their figures and dates set aside, at least four in five of
  their words agree, in order.

Both are leads for a person: a match says the words are there, not what they mean.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from typing import List

from collator import citations as C
from collator import derived as DR
from collator import store

from . import finding
from .figure import STOPWORDS, _decimal, _show, canonical_count_unit, currency_of, passage_figures

WINDOW = 120
NEAR = 0.8
MIN_SHARED = 3
CANDIDATES = 30


def _compile(pattern: str):
    try:
        return re.compile(pattern, re.I)
    except re.error:
        return re.compile(re.escape(pattern), re.I)


def never_repeat_lists(ws):
    """(table, its never-repeat columns, its rows) for each table taken in as a never-repeat list."""
    store.sync(ws)
    con = store.connect(ws)
    try:
        out = []
        for name in store.table_names(con):
            role = (store.table_schema(con, ws, name) or {}).get("never_repeat")
            if role:
                out.append((name, role, store.table_rows(ws, name, con)))
        return out
    finally:
        con.close()


def _never_repeat(ws, draft, out) -> None:
    from collator import records as R

    rules = []
    metas: dict = {}
    for _, role, rows in never_repeat_lists(ws):
        for rec in rows:
            f = rec["fields"]
            pattern = str(f.get(role["pattern"]) or "").strip()
            if rec.get("retired") or not pattern:
                continue
            if C.for_assistant(draft) and R.kept_out(ws, rec, "ai", metas):  # its words are what it holds
                C.note_withheld(draft, "never repeat")
                continue
            exempt = str(f.get(role.get("exempt") or "") or "").strip()
            instead = str(f.get(role.get("instead") or "") or "").strip()
            rules.append((rec["id"], _compile(pattern), _compile(exempt) if exempt else None, instead))
    for part in draft.parts:
        text = part.text
        breaks = "\n" if part.block.kind == "doc" else "\n\n"
        for rid, rx, exempt, instead in rules:
            for m in rx.finditer(text):
                if not m.group(0).strip():
                    continue
                if exempt is not None:
                    cut = text.rfind(breaks, 0, m.start())
                    para_start = cut + len(breaks) if cut >= 0 else 0
                    lo = max(para_start, m.start() - WINDOW, 0)
                    hi = text.find(breaks, m.end())
                    hi = min(len(text) if hi == -1 else hi, m.end() + WINDOW)
                    if exempt.search(text[lo:m.start()] + " … " + text[m.end():hi]):
                        continue
                message = f"marked never to repeat ({rid})" + (f"; say instead: {instead}" if instead else "")
                out.append(finding("consistency", "stop", part.place(m.start()), m.group(0), message, rid,
                                   (part.index, m.start(), m.end())))


def _number_key(n):
    _, raw, kind, symbol, shown = n
    v = _decimal(raw)
    if v is None:
        return None
    val = DR.text_of(v)
    if kind == "count":
        unit = canonical_count_unit(shown)
        return f"count:{unit}:{val}" if unit else f"count:{val}"
    if kind == "amount":
        cur = currency_of(shown)
        return f"amount:{cur}:{val}" if cur and cur != "usd" else f"amount:{val}"
    if symbol:
        return f"{kind}:{symbol}:{val}"
    return f"{kind}:{val}"


def _shape(text: str):
    """The words of a passage with its figures and dates set aside, and its figures and dates."""
    words, dates, numbers = passage_figures(text)
    values = sorted([f"{_show(d)}" for d in dates] + [k for n in numbers if (k := _number_key(n)) is not None])
    shown = [_show(d) for d in dates] + [n[4] for n in numbers]
    return words, values, shown


def _content(words) -> set:
    return {w for w in words if len(w) >= 4 and w not in STOPWORDS}


def _said_before(ws, draft, findings) -> List[tuple]:
    """(place, text, blanked, name) for each sentence said before: in sealed drafts, and in what --against names.

    An earlier draft that cannot be read is named in the findings, and the rest are still compared."""
    from collator import drafts as D
    from collator import receipts as RC
    from collator import relations as RL
    from collator import statements as ST
    from collator.citations import own_sources
    from collator.rules import fenced_from_ai
    from collator.sources import list_sources

    options = getattr(draft, "options", None) or {}
    assistant = C.for_assistant(draft)
    fence_cache: dict = {}
    fenced_drafts = set()
    drafts, sources = [], []
    for r, _ in RC.list_receipts(ws):
        if r.get("kind") == "draft":
            dids = [f["id"] for f in r.get("files", []) if f.get("role") == "draft" and str(f.get("id") or "").startswith("drf-")]
            if assistant and (RC.kept_out(ws, r, "ai")
                              or any(fig.get("item") and C.fenced_item(ws, fig["item"], fence_cache)
                                     for fig in (r.get("figures") or []))):
                fenced_drafts.update(dids)
                C.note_withheld(draft, "said before")
                continue
            drafts += dids
    if options.get("audiences"):  # drafts sent to audiences are compared by the audience check, which says who was told
        sent = ST.sent_drafts(ws)
        drafts = [d for d in drafts if d not in sent]
    metas = None
    for item in options.get("against") or []:
        item = item.strip()
        if item.startswith("drf-"):
            drafts.append(item.split("#")[0])
        elif item.startswith("src-"):
            sources.append(item.split("#")[0])
        else:
            lbl = RL.label(item[len("label:"):] if item.startswith("label:") else item)
            neighbors = RL.neighbors(ws, lbl, types=["labeled"], exclude_ai=assistant)
            if assistant and len(neighbors) < len(RL.neighbors(ws, lbl, types=["labeled"], exclude_ai=False)):
                C.note_withheld(draft, "said before")
            for n in neighbors:
                if n["other"].startswith("src-"):
                    sources.append(n["other"].split("#")[0])
                elif n["other"].startswith("drf-"):
                    drafts.append(n["other"].split("#")[0])
    withheld_stmt_drafts = set()
    if assistant and drafts:
        ledger = ST.Ledger(ws)
        withheld_stmt_drafts = {ledger.statements[sid].get("draft") for sid in ledger.withheld("ai")
                                if ledger.statements[sid].get("draft")}
    out = []
    for did in dict.fromkeys(drafts):
        if did == draft.meta["id"]:
            continue
        if assistant and (did in fenced_drafts or did in withheld_stmt_drafts or C.fenced_item(ws, did, fence_cache)):
            C.note_withheld(draft, "said before")
            continue
        name, problem = did, None
        try:
            old = D.load(ws, did)
        except D.DraftError as e:
            old, name, problem = None, e.name, e.problem
        if old is not None and D.unfinished(old.meta):
            name, problem = old.name, "its text could not be read."
        if problem and assistant:  # only its text would say whether it rests on anything fenced
            C.note_withheld(draft, "said before")
        elif problem:
            findings.append(finding("consistency", "check", "the draft", name, f"not compared with this earlier draft: {problem}", did))
        if old is None or problem:
            continue
        old_cites = C.read(ws, old)
        if assistant:
            cited_fenced = any(
                (c.item and C.fenced_item(ws, c.item, fence_cache))
                or any(C.fenced_item(ws, p, fence_cache) for p in c.places)
                for c in old_cites
            )
            rel_fenced = any(
                C.fenced_item(ws, n["other"], fence_cache)
                for n in RL.neighbors(ws, did, types=["cites"])
            )
            if cited_fenced or rel_fenced:
                C.note_withheld(draft, "said before")
                continue
        by_part = {}
        for c in old_cites:
            by_part.setdefault(c.part, []).append(c)
        for part, s, e, text in old.sentences():
            mine = [c for c in by_part.get(part.index, []) if s <= c.start < e]
            blanked = ST.CITED_RE.sub(" ", C.blank(text, s, mine))
            out.append((f"{did}#{part.place(s)}", text, blanked, old.name))
    if sources:
        metas = {m["id"]: m for m in list_sources(ws)}
    for sid in dict.fromkeys(sources):
        if sid in own_sources(ws, draft):
            continue  # the draft itself, taken in as a source: not something said before
        if assistant and sid in (metas or {}) and fenced_from_ai(ws, metas[sid]):
            C.note_withheld(draft, "said before")  # never read for an assistant
            continue
        old = D.from_source(ws, metas[sid]) if sid in (metas or {}) else None
        if old is not None:
            out += [(f"{sid}#{part.place(s)}", text, ST.CITED_RE.sub(" ", text), old.name) for part, s, _, text in old.sentences()]
    return out


def _consistent(ws, draft, out) -> None:
    from collator import statements as ST

    before = _said_before(ws, draft, out)
    if not before:
        return
    shapes, index = [], {}
    for i, (_, _, blanked, _) in enumerate(before):
        words, values, _ = _shape(blanked)
        shapes.append((words, values))
        for w in _content(words):
            index.setdefault(w, []).append(i)
    common = max(50, len(before) // 20)  # a word in more sentences than this does not tell them apart
    for p in C.passages(ws, draft):
        text = ST.CITED_RE.sub(" ", C.blank(p.text, p.start, p.citations))
        words, values, shown = _shape(text)
        if not values:
            continue
        counts = Counter()
        content = _content(words)
        for w in content:
            postings = index.get(w, ())
            if len(postings) <= common:
                counts.update(postings)
        needed = max(1, min(MIN_SHARED, len(content)))  # a short sentence has few words to share
        best = None
        for j, shared in counts.most_common(CANDIDATES):
            if shared < needed:
                break
            ratio = SequenceMatcher(None, words, shapes[j][0], autojunk=False).ratio()
            if ratio >= NEAR and (best is None or ratio > best[0]):
                best = (ratio, j)
        if best is None:
            continue
        place, said, said_blanked, name = before[best[1]]
        if shapes[best[1]][1] == values:
            continue
        then = ", ".join(_shape(said_blanked)[2]) or "no figure"
        clipped = " ".join(said.split())
        clipped = clipped if len(clipped) <= 160 else clipped[:159] + "…"
        out.append(finding("consistency", "check", p.where, ", ".join(shown),
                           f"said before with {then}: “{clipped}” ({name}, {place.split('#', 1)[1]})", place,
                           (p.part, p.start, p.end)))


def _theories_cited(ws, draft, out) -> None:
    from collator import issues as IS

    assistant = C.for_assistant(draft)
    seen = {}
    for c in C.of(ws, draft):
        item = c.item or ""
        if not (item.startswith("rec-") or "/" in item):
            continue
        if item not in seen:
            rec = store.get_record(ws, item)
            if rec and rec["type"] in ("theory", "part"):
                shown = IS.theory_gaps(ws, item, exclude_ai=assistant)
                if assistant and shown != IS.theory_gaps(ws, item, exclude_ai=False):
                    C.note_withheld(draft, "issues")
                seen[item] = shown
            else:
                seen[item] = []
        if seen[item]:
            out.append(finding("consistency", "check", c.where, c.name,
                               f"cites {item}, whose issue has gaps: " + "; ".join(g["text"] for g in seen[item][:4]),
                               item, (c.part, c.start, c.end)))


def run(ws, draft):
    out = []
    _never_repeat(ws, draft, out)
    _theories_cited(ws, draft, out)
    _consistent(ws, draft, out)
    return out
