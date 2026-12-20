"""The quote check for a draft: every quotation of three or more words must be in the record.

A quotation is text in double quotation marks, curly or straight. It is checked at the place its
citation leads to: the first citation after it in the same paragraph (before the next quotation), or
else one earlier in its sentence, of any kind the citation readers know (`[@key, p. 7]`, a Bates
number, `Ex. B at 3`, a case, `[src-…#p2:l4]`, `[rec-0003]`, `[table/key]`). A citation to a record or
row by marker is checked against its evidence. Without a citation, the whole workspace is searched,
and the finding says where the words are.

A quote found in a source fenced from exports is also a privacy finding: it would carry fenced text out. For a
draft that says who it is for (`--to`), a source's fences are weighed for those audiences: health allowed to
an evaluator does not stop a letter to the evaluator, and a fence kept from the press stops a statement to it.
A comma or period just inside the closing quotation mark is the writer's, by American style, and is not
looked for in the source: "to the pickup," matches "to the pickup." An ellipsis there is kept.

The draft's own file is never where a quote is found: a filing that is also in the workspace as a
source is left out of the search when it is the draft being checked.

For an AI assistant, sources fenced from AI are not searched, a quote cited to anything fenced from AI is not
looked for there, and a quote found nowhere an assistant may read says so in the same words whether or not
fenced material holds it: a quoted guess is never confirmed. The person's own check of the draft is the record's.

Block quotes set off by indentation alone are not seen yet.
"""
from __future__ import annotations

import re

from collator import citations as C
from collator import store
from collator.sources import load_meta

from . import finding
from .quote import check, check_places, describe, find_anywhere, in_passage

MARKS = re.compile("[“”\"]")
INCHES = re.compile(r"(?![^\W\d_])|[xX]\s?\d")  # what follows an inch mark: anything but a word, or the x of 6"x8"
LONG = 2000  # two marks farther apart than this belong together only when they face each other


def _faces(text: str, i: int) -> int:
    """Which way a straight mark faces, by what is beside it: 1 opens a quotation, -1 closes one, 0 could do either."""
    before, after = text[i - 1:i], text[i + 1:i + 2]
    closes = bool(before.strip()) and not after.isalnum()
    opens = bool(after.strip()) and not before.isalnum() and (not before or before not in ".,;:!?…)]}%")
    return opens - closes


def _quoted_spans(text: str):
    """(start, end, inner text) of each quotation in double marks, curly or straight, in order, in one pass.

    A curly mark says which way it faces. A straight one may be an inch mark, or a closing mark left over: paired with
    the next quotation's opening mark, it would leave that quotation and those after it unread.
    """
    marks = [m.start() for m in MARKS.finditer(text)]
    following, straight, opening, closing = {}, None, None, None
    for i in reversed(marks):
        following[i] = (straight, opening, closing)
        if text[i] == '"':
            straight = i
        elif text[i] == "“":
            opening = i
        else:
            closing = i
    out, at = [], 0
    for i in marks:
        straight, opening, closing = following[i]
        curly = text[i] == "“"
        end = closing if curly else straight
        if i < at or text[i] == "”" or end is None or end - i <= 3:
            continue
        if curly:
            paired = opening is None or opening > end
        else:
            here, there = _faces(text, i), _faces(text, end)
            if here < 0 < there or (text[i - 1:i].isnumeric() and INCHES.match(text, i + 1)):
                continue
            paired = here > 0 > there
        if paired or end - i - 1 <= LONG:
            out.append((i, end + 1, text[i + 1:end]))
            at = end + 1
    return out


MARKER_RE = C.MARKER_RE
WORDS = re.compile(r"\w+")
MIN_WORDS = 3
REACH = 250  # how far after a quotation its citation may be
WRITERS_STOP = re.compile(r"(?<![.…])[,.]$")  # American style puts these inside the closing mark


def _anywhere(ws, q, metas, draft):
    """find_anywhere, never in a copy of the draft (a courtesy copy, a binder's copy): such a copy is dropped and
    the search goes on."""
    if getattr(draft, "_fenced_unsearched", 0):  # an assistant's search leaves out what the person's would read
        C.note_withheld(draft, "quotes")
    for _ in range(4):
        res, meta = find_anywhere(ws, q, metas)
        if meta is None or not C.is_copy(ws, draft, meta):
            return res, meta
        metas.pop(meta["id"], None)
    return None, None


def _nowhere(draft) -> str:
    """Where a quote was looked for when it is not found: the workspace, or for an AI assistant what it may read."""
    n = getattr(draft, "_fenced_unsearched", 0)
    if not n:
        return "in this workspace"
    C.note_withheld(draft, "quotes")  # the person's search reads the fenced sources too, and may find it there
    return (f"in what an assistant may read here ({n} source{'s' if n != 1 else ''} fenced from AI {'is' if n == 1 else 'are'} "
            f"not searched; the person's own check reads {'it' if n == 1 else 'them'})")


def _audiences(draft):
    return list((getattr(draft, "options", None) or {}).get("audiences") or [])


def _fenced(ws, meta, draft=None):
    """The source's fences that keep it from this draft: from exports, or from the audiences the draft is for."""
    return ws.profile.kept_from(meta["fences"], _audiences(draft))


def _stop_if_fenced(ws, out, where, q, place, meta, span, draft=None):
    """Stop any draft carrying text matched in a source fenced from exports or the draft's audiences."""
    labels = _fenced(ws, meta, draft)
    if labels:
        to = _audiences(draft)
        out.append(finding(
            "privacy", "stop", where, q,
            f"this quote comes from {meta['original_name']}, which is fenced ({', '.join(labels)})"
            + (f" from {', '.join(to)}; it would carry fenced text to them" if to else "; it would carry fenced text out"),
            place, span,
        ))


def _found(ws, out, where, q, res, meta, how_cited, span, draft=None):
    out.append(finding("quote", "ok", where, q, f"{describe(res)} in {meta['original_name']}{how_cited}", res["place"], span))
    _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)


def _page(place: str):
    m = re.search(r"#p(\d+)", place or "")
    return int(m.group(1)) if m else None


def _at_places(draft, ws, out, q, places, cite, where, span, metas) -> bool:
    """Checks a quote at the places a citation leads to. Returns False when none of them is a source here."""
    cited_metas, elsewhere = {}, None
    for sid in dict.fromkeys(p.split("#")[0] for p in places):
        meta = metas.get(sid)
        if meta is None:
            continue
        cited_metas[sid] = meta
        mine = [p for p in places if p.split("#")[0] == sid]
        res = check(ws, q, mine[0]) if len(mine) == 1 else check_places(ws, q, mine)
        if res["result"] == "found":
            how = "" if cite.kind == "marker" else f", where {cite.name} leads"
            _found(ws, out, where, q, res, meta, how, span, draft)
            return True
        if res["result"] == "same-words":
            out.append(finding("quote", "check", where, q, f"{describe(res)} in {meta['original_name']}", res["place"], span))
            _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
            return True
        if res["result"] == "found-elsewhere" and elsewhere is None:
            elsewhere = (res, meta)
        if res["result"] in ("no-text", "in-notes"):
            out.append(finding("quote", "check", where, q, describe(res), mine[0], span))
            if res["result"] == "in-notes":
                _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
            return True
    if elsewhere:
        res, meta = elsewhere
        cited = cite.places[0] if cite.kind == "marker" and cite.places else cite.name
        out.append(finding("quote", "check", where, q, f"in {meta['original_name']}, but at {res['place']}, not at {cited}", res["place"], span))
        _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
        return True
    if not cited_metas:
        return False
    res, meta = _anywhere(ws, q, metas, draft)
    names = ", ".join(m["original_name"] for m in cited_metas.values())
    if res:
        out.append(finding("quote", "check", where, q,
                           f"not in {names}, where {cite.name} leads; the words are in {meta['original_name']} at {res['place']}", res["place"], span))
        _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
    else:
        out.append(finding("quote", "stop", where, q, f"not in {names}, where {cite.name} leads, or anywhere else {_nowhere(draft)}",
                           places[0], span))
    return True


def _by_evidence(draft, ws, out, q, cite, rec, where, span, metas) -> None:
    """A quote cited to a record or row by its marker: checked against the record's own evidence."""
    for ev in rec.get("evidence", []):
        res = check(ws, q, ev["at"])
        if res["result"] == "same-words":
            meta = load_meta(ws, ev["at"].split("#")[0])
            out.append(finding("quote", "check", where, q, f"{describe(res)} in {meta['original_name']}", res["place"], span))
            _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
            return
        if res["result"] == "found":
            meta = load_meta(ws, ev["at"].split("#")[0])
            if rec["status"] == "verified" or not cite.item.startswith("rec-"):
                _found(ws, out, where, q, res, meta, f", as {cite.item}'s evidence", span, draft)
            else:
                out.append(finding("quote", "check", where, q,
                                   f"{describe(res)} in {meta['original_name']}, but {cite.item} is {rec['status']}", res["place"], span))
                _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
            return
    res, meta = _anywhere(ws, q, metas, draft)
    if res:
        out.append(finding("quote", "check", where, q,
                           f"the words are in {meta['original_name']} at {res['place']}, but not in {cite.item}'s evidence", res["place"], span))
        _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
    else:
        out.append(finding("quote", "stop", where, q, f"not in {cite.item}'s evidence, or anywhere else {_nowhere(draft)}", cite.item, span))


def _one(draft, ws, out, q, cite, where, span, metas) -> None:
    if cite and (cite.editions or cite.prior_edition) and not (cite.item or "").startswith("src-"):
        entry = cite.selected_edition
        if not entry:
            out.append(finding("quote", cite.level, where, q, f"No verified passage chosen for {cite.name}: {cite.how}", None, span))
        else:
            place, match = next(((at, result) for at, text in cite.edition_passages().items()
                                 if (result := in_passage(q, text))), (cite.places[0], None))
            note = "not found within the cited passage"
            if match:
                note = "found word for word" if match[0] == "exact" else "found apart from typography"
                if match[1]:
                    note += " with " + " and ".join(match[1])
            out.append(finding("quote", "ok" if match else "stop", where, q, f"{note}: {cite.how}", place, span))
        return
    if cite is not None and cite.fenced:  # never looked for there, so a true guess reads as a false one
        out.append(finding("quote", "stop", where, q, "it cites material this assistant cannot check; the person checks it", None, span))
        C.note_withheld(draft, "quotes")
        return
    if cite is not None and cite.level == "stop" and not cite.item:
        out.append(finding("quote", "stop", where, q, f"it cites {cite.name}, which cannot be followed: {cite.how}", None, span))
        return
    if cite is not None and cite.kind == "marker" and cite.item and (cite.item.startswith("rec-") or "/" in cite.item):
        rec = store.get_record(ws, cite.item)
        if rec is not None and (rec.get("evidence") or cite.item.startswith("rec-")):
            _by_evidence(draft, ws, out, q, cite, rec, where, span, metas)
            return
    if cite is not None and cite.places and _at_places(draft, ws, out, q, cite.places, cite, where, span, metas):
        return
    res, meta = _anywhere(ws, q, metas, draft)
    if cite is not None:
        if res:
            out.append(finding("quote", "check", where, q,
                               f"{cite.name} leads to no file to check it against; the words are in {meta['original_name']} at {res['place']}",
                               res["place"], span))
            _stop_if_fenced(ws, out, where, q, res["place"], meta, span, draft)
        else:
            out.append(finding("quote", "stop", where, q,
                               f"{cite.name} leads to no file to check it against, and the words are not anywhere {_nowhere(draft)}",
                               cite.item, span))
        return
    if res:
        _found(ws, out, where, q, res, meta, "; the draft does not say where", span, draft)
    else:
        nowhere = _nowhere(draft)
        out.append(finding(
            "quote", "stop", where, q,
            ("not found in any source in this workspace. If it comes from something not added yet, add it and check again."
             if nowhere == "in this workspace" else f"not found {nowhere}."),
            None, span,
        ))


def run(ws, draft):
    from collator.sources import list_sources

    from collator.rules import fenced_from_ai

    out = []
    metas = {m["id"]: m for m in list_sources(ws) if m["id"] not in C.own_sources(ws, draft)}  # listed once for every quote
    if C.for_assistant(draft):  # nothing fenced from AI is searched, read, or named for an assistant
        fenced = [sid for sid, m in metas.items() if fenced_from_ai(ws, m)]
        for sid in fenced:
            metas.pop(sid)
        draft._fenced_unsearched = len(fenced)
    by_part, passages = {}, {}
    for c in C.of(ws, draft):
        by_part.setdefault(c.part, []).append(c)
    for p in C.passages(ws, draft):
        passages.setdefault(p.part, []).append(p)
    for part in draft.parts:
        text = part.text
        found = _quoted_spans(text)
        mine = by_part.get(part.index, [])
        for i, (start, end, inner) in enumerate(found):
            shown = " ".join(inner.split())
            q = WRITERS_STOP.sub("", shown)
            if len(WORDS.findall(q)) < MIN_WORDS:
                continue
            limit = min(found[i + 1][0] if i + 1 < len(found) else len(text), end + REACH)
            # the paragraph ends the reach: a line in a text or Word file, a blank line on a page
            stop = text.find("\n", end) if part.block.kind == "doc" else text.find("\n\n", end)
            if stop != -1:
                limit = min(limit, stop)
            after = [c for c in mine if end <= c.start < limit]
            cite = after[0] if after else None
            if cite is None:
                passage = next((p for p in passages.get(part.index, []) if p.start <= start < p.end), None)
                before = [c for c in mine if passage and passage.start <= c.start < start]
                cite = before[-1] if before else None
            first = len(out)
            _one(draft, ws, out, q, cite, part.place(start), (part.index, start, end), metas)
            for f in out[first:]:  # findings show the quote as the draft has it
                if f["text"] == q:
                    f["text"] = shown
    return out
